#!/usr/bin/env python3
"""Run the recap dry runs asked for in data/dry-run-request.json.

A dry run regenerates a published session's recap into `dry-runs/` and
changes nothing else (see `SessionAutomation.dry_run`). It exists to try a
change to the generator, a prompt or a model on a session whose mistakes are
already known, before the change goes anywhere near a real recap.

By default each session is regenerated from the campaign context **as it
stood just before that session was first written**: the knowledge base, the
running memory, the recent recaps, the wiki listing and the publication arc
are read from the parent of the commit that added the recap. Today's copies
would hand the model the answers, because the correction log and the running
memory now describe exactly what the first attempt got wrong.

The request file
----------------
    {
      "name": "turns-vs-baseline",
      "note": "why these runs were asked for",
      "runs": [
        {"session": 70, "label": "baseline", "rebuild_speaker_turns": false},
        {"session": 70, "label": "turns"},
        {"session": 71, "label": "sonnet-5-5", "model": "claude-sonnet-5-5"}
      ]
    }

Each run takes `session` and `label`, and optionally:

    interlude              true for an interlude
    model                  the recap (writer) model
    rebuild_speaker_turns  give the writer rebuilt speaker turns (true/false)
    tight_writing_rules    give the writer the tighter accuracy rules (true/false)
    check                  run the checking pass on the draft (true/false)
    check_model            the checking model
    check_effort           its effort: low, medium, high, xhigh or max
    context                "as-of" (the default) or "current"

Anything left out takes the generator's current default. Results go to `dry-runs/<name>/`: one `.md` and one `.json` per
run, a `summary.md` table, and `run.log`. A run whose `.md` is already there
is skipped, so adding runs to a request does not pay for the earlier ones
again.

In GitHub Actions the **Recap Dry Run** workflow runs this on any branch
other than main when the request file changes, and commits the results back
to that branch. Every run is a real, billed model call.

Usage
-----
    python scripts/recap_dry_run.py [path/to/request.json]
"""

import json
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import automate_session as auto  # noqa: E402  (local module)

# One request may not ask for more than this many model runs.
MAX_RUNS = 12
SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,60}$")
RUN_OPTIONS = {"session", "label", "interlude", "context", "model", "rebuild_speaker_turns",
               "tight_writing_rules", "check", "check_model", "check_effort",
               "memory", "memory_only", "memory_model"}
TIMEOUT_MINUTES = 15


class RequestError(Exception):
    """The request file asks for something this script will not do."""


class Tee:
    """Write to several streams at once (the console and the run log)."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def _git(project_root, *args):
    result = subprocess.run(["git", "-C", str(project_root), *args],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise RequestError(f"git {' '.join(args)} failed: {result.stderr.strip()[:300]}")
    return result.stdout.strip()


def commit_before_session(project_root, stem):
    """The commit just before `docs/sessions/<stem>.md` first existed."""
    added = _git(project_root, "log", "--diff-filter=A", "--format=%H", "--",
                 f"docs/sessions/{stem}.md").split()
    if not added:
        raise RequestError(f"{stem}.md has never been committed, so there is no 'before' to read from")
    return _git(project_root, "rev-parse", f"{added[-1]}^")


def checkout_context(project_root, commit, workdir):
    """A read-only checkout of *commit* to read the campaign context from."""
    target = Path(workdir) / f"as-of-{commit[:12]}"
    if not target.exists():
        _git(project_root, "worktree", "add", "--detach", str(target), commit)
    return target


def validate_request(request):
    """Return (name, runs) or raise RequestError."""
    if not isinstance(request, dict):
        raise RequestError("the request must be a JSON object")
    runs = request.get("runs") or []
    if not isinstance(runs, list):
        raise RequestError('"runs" must be a list')
    if not runs:
        return None, []
    name = request.get("name")
    if not isinstance(name, str) or not SAFE_NAME_RE.match(name):
        raise RequestError('"name" must be lowercase letters, digits, dots, dashes or underscores')
    if len(runs) > MAX_RUNS:
        raise RequestError(f"{len(runs)} runs requested; at most {MAX_RUNS} are allowed in one request")
    seen = set()
    for run in runs:
        if not isinstance(run, dict):
            raise RequestError("each run must be a JSON object")
        if not isinstance(run.get("session"), int) or isinstance(run.get("session"), bool):
            raise RequestError(f'a run needs a whole-number "session": {run}')
        label = run.get("label")
        if not isinstance(label, str) or not SAFE_NAME_RE.match(label):
            raise RequestError(f'a run needs a simple "label": {run}')
        if run.get("context", "as-of") not in ("as-of", "current"):
            raise RequestError(f'"context" must be "as-of" or "current": {run}')
        if run.get("check_effort", "high") not in ("low", "medium", "high", "xhigh", "max"):
            raise RequestError(f'"check_effort" must be low, medium, high, xhigh or max: {run}')
        unknown = set(run) - RUN_OPTIONS
        if unknown:
            raise RequestError(f"unknown option(s) {sorted(unknown)} in {run}")
        key = (bool(run.get("interlude")), run["session"], label)
        if key in seen:
            raise RequestError(f"two runs share the session and label {run['session']} / {label}")
        seen.add(key)
    return name, runs


def stem_of(run):
    return f"{'interlude' if run.get('interlude') else 'session'}-{run['session']}"


def execute_run(project_root, run, out_dir, workdir):
    """Carry out one run. Returns the run's metadata dict (read back from disk)."""
    stem = stem_of(run)
    context_root = None
    context_note = "the project as it is now"
    if run.get("context", "as-of") == "as-of":
        commit = commit_before_session(project_root, stem)
        context_root = checkout_context(project_root, commit, workdir)
        context_note = f"as of commit {commit[:12]}, before {stem} was written"
    print(f"\nCampaign context: {context_note}")

    automation = auto.SessionAutomation(project_root, context_root=context_root)
    if run.get("model"):
        automation.generation_model = run["model"]
    if "rebuild_speaker_turns" in run:
        automation.rebuild_speaker_turns = bool(run["rebuild_speaker_turns"])
    if "tight_writing_rules" in run:
        automation.tight_writing_rules = bool(run["tight_writing_rules"])
    if "check" in run:
        automation.check_recap = bool(run["check"])
    if run.get("check_model"):
        automation.check_model = run["check_model"]
    if run.get("check_effort"):
        automation.check_effort = run["check_effort"]
    if run.get("memory_model"):
        automation.memory_model = run["memory_model"]
    meta_path = out_dir / f"{stem}.{run['label']}.json"
    if run.get("memory_only"):
        # No recap is written: only what the published recap would add to
        # the memory as it stood before the session.
        calls_before = len(automation.usage)
        info = automation.dry_run_memory(run["session"], is_interlude=bool(run.get("interlude")),
                                         out_dir=out_dir, label=run["label"])
        usage = automation.usage[calls_before:]
        meta = {"session": stem, "label": run["label"], "memory_only": True, "memory": info,
                "ok": "error" not in info, "usage": usage,
                "estimated_cost_usd": automation.usage_cost(usage)}
        if "error" in info:
            meta["error"] = info["error"]
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    else:
        automation.dry_run(run["session"], is_interlude=bool(run.get("interlude")),
                           out_dir=out_dir, label=run["label"], timeout_minutes=TIMEOUT_MINUTES,
                           memory=bool(run.get("memory")))

    if not meta_path.exists():
        return {"session": stem, "label": run["label"], "ok": False, "error": "no output written"}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    # A temp path means nothing to a reader of the results; say what it was.
    meta["context_root"] = context_note
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def write_summary(out_dir, request):
    """Rebuild summary.md from every run's .json in *out_dir*."""
    rows = []
    for path in sorted(out_dir.glob("*.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if "label" not in meta:
            continue
        usage = meta.get("usage") or []
        tokens_in = sum(u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                        + u.get("cache_read_input_tokens", 0) for u in usage)
        tokens_out = sum(u.get("output_tokens", 0) for u in usage)
        cost = meta.get("estimated_cost_usd")
        if meta.get("error"):
            result = f"failed: {meta['error']}"
        elif meta.get("problems"):
            result = "failed validation: " + "; ".join(meta["problems"])
        elif meta.get("ok"):
            result = "ok"
        else:
            result = "no recap (the model call failed; see run.log)"
        check = meta.get("check") or {}
        if not meta.get("check_model"):
            checked = "no"
        elif check.get("ran"):
            checked = (f"{meta['check_model']} ({meta.get('check_effort')}): "
                       f"{check.get('applied', 0)} fixed, {check.get('could_not_apply', 0)} not applied")
        else:
            checked = f"{meta['check_model']}: did not run"
        quotes = meta.get("quotes") or {}
        flagged = sum(count for kind, count in quotes.items()
                      if kind in ("wrong_speaker", "stitched", "paraphrased", "not_found", "out_of_order"))
        quote_cell = f"{flagged} of {sum(v for k, v in quotes.items() if k != 'out_of_order')}" \
            if "error" not in quotes else "n/a"
        memory = meta.get("memory")
        if not memory:
            memory_cell = "no"
        elif memory.get("error"):
            memory_cell = f"{memory.get('model')}: failed"
        else:
            memory_cell = (f"{memory.get('model')}: {memory.get('entries', 0)} entries, "
                           f"{len(memory.get('new_names') or [])} new names")
        if meta.get("memory_only"):
            # Nothing was written: the published recap was read as it is.
            rows.append(
                f"| {meta.get('session', '?')} | {meta['label']} | (published recap) | | | | "
                f"| {memory_cell} | {tokens_in:,} | {tokens_out:,} "
                f"| {'$%.2f' % cost if cost is not None else 'n/a'} | | {result} |")
            continue
        rows.append(
            f"| {meta.get('session', '?')} | {meta['label']} | {meta.get('generation_model', '')} "
            f"| {'yes' if meta.get('rebuild_speaker_turns') else 'no'} "
            f"| {'yes' if meta.get('tight_writing_rules') else 'no'} | {checked} | {quote_cell} "
            f"| {memory_cell} | {tokens_in:,} | {tokens_out:,} "
            f"| {'$%.2f' % cost if cost is not None else 'n/a'} "
            f"| {meta.get('seconds', '')} | {result} |")
    lines = [
        f"# Recap dry runs: {request.get('name', '')}",
        "",
        (request.get("note") or "").strip(),
        "",
        "| Session | Label | Recap model | Rebuilt turns | Tight rules | Checking pass "
        "| Quotations flagged | Memory update | Tokens in | Tokens out | Est. cost | Writer seconds | Result |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "Costs are estimates at list price from the token counts each call reported.",
        "",
    ]
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv=None, project_root=None):
    argv = sys.argv[1:] if argv is None else argv
    project_root = Path(project_root) if project_root else Path(__file__).resolve().parent.parent
    request_path = Path(argv[0]) if argv else project_root / "data" / "dry-run-request.json"

    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        name, runs = validate_request(request)
    except (OSError, json.JSONDecodeError, RequestError) as e:
        print(f"Cannot use {request_path}: {e}")
        return 1
    if not runs:
        print("No dry runs requested: nothing to do, and nothing was spent.")
        return 0

    out_dir = project_root / "dry-runs" / name
    out_dir.mkdir(parents=True, exist_ok=True)
    failures = 0
    console = sys.stdout
    try:
        with open(out_dir / "run.log", "a", encoding="utf-8") as log, \
                tempfile.TemporaryDirectory(prefix="recap-dry-run-") as workdir:
            sys.stdout = Tee(console, log)
            print(f"\n===== Request '{name}': {len(runs)} run(s) =====")
            for run in runs:
                stem = stem_of(run)
                done = f"{stem}.{run['label']}" + (".memory.md" if run.get("memory_only") else ".md")
                if (out_dir / done).exists():
                    print(f"\nSkipping {stem} / {run['label']}: already in {out_dir.name}/")
                    continue
                try:
                    meta = execute_run(project_root, run, out_dir, workdir)
                    if not meta.get("ok"):
                        failures += 1
                except Exception as e:  # one bad run must not lose the others
                    failures += 1
                    print(f"\nRun {stem} / {run['label']} failed: {e}")
                    traceback.print_exc(file=sys.stdout)
                    (out_dir / f"{stem}.{run['label']}.json").write_text(json.dumps({
                        "session": stem, "label": run["label"], "ok": False,
                        "error": f"{type(e).__name__}: {e}"}, indent=2) + "\n", encoding="utf-8")
            write_summary(out_dir, request)
            print(f"\nDone: {len(runs)} run(s) requested, {failures} without a usable recap.")
    finally:
        sys.stdout = console
        # The context checkouts lived in the temp dir that has just gone;
        # drop git's record of them.
        subprocess.run(["git", "-C", str(project_root), "worktree", "prune"],
                       capture_output=True, text=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
