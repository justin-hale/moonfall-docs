"""Unit tests for the request-file runner behind the Recap Dry Run workflow.

Run with:  python -m pytest scripts/tests/ -q

A dry run regenerates a published session to try a change on it. Two things
matter most and are pinned here: a session is regenerated from the campaign
context as it stood *before* that session was written (today's knowledge base
and memory describe its mistakes, which would hand the model the answers),
and a request can never spend more than it says or write outside dry-runs/.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("anthropic")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import recap_dry_run as runner  # noqa: E402


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A tiny repository with one session written after the knowledge base changed."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    root = tmp_path / "repo"
    (root / "data").mkdir(parents=True)
    (root / "docs" / "sessions").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")

    (root / "data" / "campaign-kb.md").write_text("knowledge base before session 70\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "before")

    (root / "docs" / "sessions" / "session-70.md").write_text(
        '---\ntitle: "70: x"\ndate: 2026-12-04\n---\n', encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Generate session notes [automated]")

    (root / "data" / "campaign-kb.md").write_text(
        "knowledge base with the correction log for session 70\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "corrections")
    return root


def write_request(root, request):
    path = root / "data" / "dry-run-request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
#  The context a session is regenerated from                                   #
# --------------------------------------------------------------------------- #

def test_context_is_the_project_before_the_session_was_written(repo, tmp_path):
    commit = runner.commit_before_session(repo, "session-70")
    context = runner.checkout_context(repo, commit, tmp_path)

    assert (context / "data" / "campaign-kb.md").read_text(encoding="utf-8") == \
        "knowledge base before session 70\n"
    assert not (context / "docs" / "sessions" / "session-70.md").exists()
    # The working copy itself is untouched.
    assert "correction log" in (repo / "data" / "campaign-kb.md").read_text(encoding="utf-8")
    # Asking twice reuses the same checkout.
    assert runner.checkout_context(repo, commit, tmp_path) == context


def test_a_session_never_committed_has_no_before(repo):
    with pytest.raises(runner.RequestError, match="never been committed"):
        runner.commit_before_session(repo, "session-99")


# --------------------------------------------------------------------------- #
#  What a request may ask for                                                  #
# --------------------------------------------------------------------------- #

def test_an_empty_request_is_nothing_to_do():
    assert runner.validate_request({"note": "idle", "runs": []}) == (None, [])
    assert runner.validate_request({}) == (None, [])


@pytest.mark.parametrize("request_body,message", [
    ({"name": "../escape", "runs": [{"session": 70, "label": "a"}]}, '"name"'),
    ({"runs": [{"session": 70, "label": "a"}]}, '"name"'),
    ({"name": "t", "runs": [{"session": "70", "label": "a"}]}, "whole-number"),
    ({"name": "t", "runs": [{"session": 70, "label": "../a"}]}, '"label"'),
    ({"name": "t", "runs": [{"session": 70, "label": "a", "context": "future"}]}, '"context"'),
    ({"name": "t", "runs": [{"session": 70, "label": "a", "publish": True}]}, "unknown option"),
    ({"name": "t", "runs": [{"session": 70, "label": "a", "check_effort": "extreme"}]}, "check_effort"),
    ({"name": "t", "runs": [{"session": 70, "label": "a"}, {"session": 70, "label": "a"}]}, "share"),
    ({"name": "t", "runs": [{"session": 70, "label": f"r{i}"} for i in range(runner.MAX_RUNS + 1)]},
     "at most"),
])
def test_a_bad_request_is_refused_before_anything_runs(request_body, message):
    with pytest.raises(runner.RequestError, match=message):
        runner.validate_request(request_body)


def test_main_refuses_a_bad_request_without_running(repo, monkeypatch):
    write_request(repo, {"name": "t", "runs": [{"session": 70, "label": "a", "publish": True}]})
    monkeypatch.setattr(runner, "execute_run", lambda *a, **kw: pytest.fail("must not run"))
    assert runner.main([], project_root=repo) == 1
    assert not (repo / "dry-runs").exists()


def test_main_with_no_runs_spends_nothing(repo, monkeypatch):
    write_request(repo, {"note": "idle", "runs": []})
    monkeypatch.setattr(runner, "execute_run", lambda *a, **kw: pytest.fail("must not run"))
    assert runner.main([], project_root=repo) == 0
    assert not (repo / "dry-runs").exists()


# --------------------------------------------------------------------------- #
#  Running a request                                                           #
# --------------------------------------------------------------------------- #

@pytest.fixture
def fake_generator(monkeypatch):
    """Stand in for the model: record how each run was set up, write a draft."""
    made = []

    class FakeAutomation:
        def __init__(self, project_root, context_root=None, **kwargs):
            self.project_root = Path(project_root)
            self.context_root = Path(context_root) if context_root else self.project_root
            self.generation_model = "claude-sonnet-5"
            self.rebuild_speaker_turns = True
            self.tight_writing_rules = True
            self.check_recap = True
            self.check_model = "claude-opus-5-5"
            self.check_effort = "high"
            self.memory_model = "claude-sonnet-5-5"
            self.usage = []

        def usage_cost(self, entries=None):
            return 0.05

        def dry_run_memory(self, session_number, is_interlude=False, out_dir=None, label="memory",
                           recap_path=None):
            kb = (self.context_root / "data" / "campaign-kb.md").read_text(encoding="utf-8")
            made.append({"session": session_number, "label": label, "kb": kb, "memory_only": True,
                         "memory_model": self.memory_model})
            self.usage.append({"model": self.memory_model, "input_tokens": 30_000, "output_tokens": 2_000,
                               "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
            if label == "no-recap":
                return {"model": self.memory_model, "error": "no recap to read for session-70"}
            (out_dir / f"session-{session_number}.{label}.memory.md").write_text("update\n", encoding="utf-8")
            return {"model": self.memory_model, "recap": "the published recap", "entries": 7,
                    "status_changes": 1, "new_names": ["Rava", "Elar"], "notes": []}

        def dry_run(self, session_number, is_interlude=False, out_dir=None, label="dry-run",
                    timeout_minutes=10, memory=False, **kwargs):
            kb = (self.context_root / "data" / "campaign-kb.md").read_text(encoding="utf-8")
            made.append({"session": session_number, "label": label, "kb": kb,
                         "model": self.generation_model, "turns": self.rebuild_speaker_turns,
                         "rules": self.tight_writing_rules, "check": self.check_recap,
                         "check_model": self.check_model, "check_effort": self.check_effort,
                         "memory": memory})
            if label == "explodes":
                raise RuntimeError("the model call blew up")
            stem = f"session-{session_number}"
            (out_dir / f"{stem}.{label}.md").write_text("draft\n", encoding="utf-8")
            (out_dir / f"{stem}.{label}.json").write_text(json.dumps({
                "session": stem, "label": label, "ok": True, "problems": [],
                "generation_model": self.generation_model,
                "rebuild_speaker_turns": self.rebuild_speaker_turns,
                "tight_writing_rules": self.tight_writing_rules,
                "check_model": self.check_model if self.check_recap else None,
                "check_effort": self.check_effort if self.check_recap else None,
                "check": {"ran": True, "applied": 7, "could_not_apply": 1} if self.check_recap else None,
                "quotes": {"ok": 9, "wrong_speaker": 1, "out_of_order": 1},
                "context_root": str(self.context_root), "source_chars": 1234, "seconds": 1.5,
                "usage": [{"input_tokens": 1000, "output_tokens": 200}],
                "estimated_cost_usd": 0.004}), encoding="utf-8")
            return out_dir / f"{stem}.{label}.md"

    monkeypatch.setattr(runner.auto, "SessionAutomation", FakeAutomation)
    return made


def test_runs_use_their_own_settings_and_the_earlier_context(repo, fake_generator):
    write_request(repo, {"name": "turns-vs-baseline", "note": "Does rebuilding turns help?", "runs": [
        {"session": 70, "label": "baseline", "rebuild_speaker_turns": False, "tight_writing_rules": False,
         "check": False},
        {"session": 70, "label": "sonnet-5-5", "model": "claude-sonnet-5-5",
         "check_model": "claude-sonnet-5-5", "check_effort": "xhigh"},
        {"session": 70, "label": "current", "context": "current"},
    ]})

    assert runner.main([], project_root=repo) == 0

    baseline, newer, current = fake_generator
    assert (baseline["turns"], baseline["model"]) == (False, "claude-sonnet-5")
    assert (baseline["rules"], baseline["check"]) == (False, False)
    assert (newer["turns"], newer["model"]) == (True, "claude-sonnet-5-5")
    assert (newer["rules"], newer["check"], newer["check_model"], newer["check_effort"]) == (
        True, True, "claude-sonnet-5-5", "xhigh")
    assert baseline["kb"] == newer["kb"] == "knowledge base before session 70\n"
    assert "correction log" in current["kb"]

    out = repo / "dry-runs" / "turns-vs-baseline"
    assert sorted(p.name for p in out.iterdir()) == [
        "run.log", "session-70.baseline.json", "session-70.baseline.md",
        "session-70.current.json", "session-70.current.md",
        "session-70.sonnet-5-5.json", "session-70.sonnet-5-5.md", "summary.md"]
    meta = json.loads((out / "session-70.baseline.json").read_text(encoding="utf-8"))
    assert meta["context_root"].startswith("as of commit ")
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "Does rebuilding turns help?" in summary
    assert ("| session-70 | baseline | claude-sonnet-5 | no | no | no | 2 of 10 | no "
            "| 1,000 | 200 | $0.00 | 1.5 | ok |") in summary
    assert ("| session-70 | sonnet-5-5 | claude-sonnet-5-5 | yes | yes "
            "| claude-sonnet-5-5 (xhigh): 7 fixed, 1 not applied | 2 of 10 |") in summary
    assert "Campaign context: as of commit" in (out / "run.log").read_text(encoding="utf-8")
    # No context checkout is left registered against the repository.
    listed = subprocess.run(["git", "-C", str(repo), "worktree", "list"],
                            capture_output=True, text=True).stdout.strip().splitlines()
    assert len(listed) == 1


def test_a_finished_run_is_not_paid_for_twice(repo, fake_generator):
    request = {"name": "t", "runs": [{"session": 70, "label": "baseline"}]}
    write_request(repo, request)
    assert runner.main([], project_root=repo) == 0

    request["runs"].append({"session": 70, "label": "turns"})
    write_request(repo, request)
    assert runner.main([], project_root=repo) == 0

    assert [m["label"] for m in fake_generator] == ["baseline", "turns"]


def test_one_failed_run_does_not_lose_the_others(repo, fake_generator):
    write_request(repo, {"name": "t", "runs": [
        {"session": 70, "label": "explodes"},
        {"session": 99, "label": "no-such-session"},
        {"session": 70, "label": "fine"},
    ]})

    assert runner.main([], project_root=repo) == 1

    out = repo / "dry-runs" / "t"
    assert (out / "session-70.fine.md").exists()
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "failed: RuntimeError: the model call blew up" in summary
    assert "never been committed" in summary
    assert "| session-70 | fine |" in summary


def test_a_memory_only_run_reads_the_published_recap_and_writes_no_draft(repo, fake_generator):
    write_request(repo, {"name": "memory", "note": "Does the new updater get it right?", "runs": [
        {"session": 70, "label": "memory", "memory_only": True, "memory_model": "claude-haiku-5-5"},
        {"session": 70, "label": "no-recap", "memory_only": True},
        {"session": 70, "label": "with-draft", "memory": True},
    ]})

    assert runner.main([], project_root=repo) == 1  # one run had nothing to read

    only, failed, with_draft = fake_generator
    assert only["memory_only"] and only["memory_model"] == "claude-haiku-5-5"
    # The memory as it stood before the session, like any other run.
    assert only["kb"] == "knowledge base before session 70\n"
    assert with_draft["memory"] is True and "memory_only" not in with_draft

    out = repo / "dry-runs" / "memory"
    assert (out / "session-70.memory.memory.md").exists()
    assert not (out / "session-70.memory.md").exists()
    meta = json.loads((out / "session-70.memory.json").read_text(encoding="utf-8"))
    assert meta["ok"] is True and meta["memory"]["new_names"] == ["Rava", "Elar"]
    assert meta["estimated_cost_usd"] == 0.05 and meta["usage"][0]["input_tokens"] == 30_000
    assert json.loads((out / "session-70.no-recap.json").read_text(encoding="utf-8"))["ok"] is False
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert ("| session-70 | memory | (published recap) | | | | | claude-haiku-5-5: 7 entries, 2 new names "
            "| 30,000 | 2,000 | $0.05 | | ok |") in summary
    assert "failed: no recap to read for session-70" in summary


def test_a_finished_memory_only_run_is_not_paid_for_twice(repo, fake_generator):
    request = {"name": "memory", "runs": [{"session": 70, "label": "memory", "memory_only": True}]}
    write_request(repo, request)
    assert runner.main([], project_root=repo) == 0
    assert runner.main([], project_root=repo) == 0
    assert len(fake_generator) == 1
