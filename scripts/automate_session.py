#!/usr/bin/env python3
"""
Session Automation Script for Docusaurus D&D Campaign

This script automates the workflow of creating session notes from transcript files:
1. Finds the latest transcript in docs/transcripts/
2. Creates a comprehensive session note using Claude Sonnet, written from the
   whole transcript (falling back to chunk-by-chunk Haiku summaries only for
   a transcript too large to send, or when the API refuses the full prompt)
4. Merges the new session's updates into the campaign-state.md running memory
5. Adds the session to the Session History of every NPC, location,
   organization and item page the recap involves (scripts/wiki_update.py)
6. Updates the session-stats dataset (personality analysis + stats extraction)

Usage:
    python automate_session.py [--session-number N] [--interlude] [--no-clean] [--no-generate] [--timeout MIN] [--local]
    python automate_session.py --dry-run --session-number N [--label NAME] [--out-dir DIR]
                               [--model ID] [--turns | --no-turns] [--context-root DIR]

Arguments:
    --session-number N : Specify session number (default: auto-detect next number)
    --interlude        : Create an interlude instead of a regular session
    --no-clean         : Skip transcript cleaning (use existing transcript)
    --no-generate      : Don't call the API (just save the prompt)
    --timeout MIN      : Timeout in minutes for API calls (default: 10)
    --dry-run          : Regenerate --session-number into --out-dir (default
                          dry-runs/) and change nothing else. See
                          scripts/recap_dry_run.py for running several at once
                          from a request file, which is what CI does.
    --model ID         : Recap model to use instead of the default
    --turns/--no-turns : Give the recap model speaker turns rebuilt from the
                          captions (scripts/speaker_turns.py), or the published
                          transcript as it is
    --context-root DIR : Read the campaign context for the prompt from another
                          checkout of this repository
    --local            : Route model calls through the local `claude` CLI, billed
                          against your Claude subscription (Pro/Max/Team), instead
                          of the metered Anthropic API. Intended for local runs;
                          GitHub Actions always uses the direct API regardless of
                          this flag, since CI has no interactive subscription login.
"""

import os
import sys
import subprocess
import argparse
import json
import shutil
import tempfile
import time
from pathlib import Path
from datetime import datetime
import re

# Local module; resolve it relative to this file so the script works from any cwd.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from recap_postprocess import (  # noqa: E402  (local module)
    get_frontmatter_value,
    postprocess_recap,
    space_masthead,
)
import campaign_memory
from claude_client import make_client  # noqa: E402  (local module)
import quote_check  # noqa: E402  (local module)
import recap_check  # noqa: E402  (local module)
import speaker_turns  # noqa: E402  (local module)
import wiki_update  # noqa: E402  (local module)

try:
    import anthropic
except ImportError:
    print("Error: anthropic package not installed. Run: pip install anthropic")
    sys.exit(1)


class CLIError(Exception):
    """Raised when the local `claude` CLI backend (--local) fails."""


class EmptyResponseError(Exception):
    """Raised when a model returns no usable text (e.g. a refusal, or a
    response that is thinking blocks only)."""


# Both the direct-API and local-CLI backends accept these same model strings.
# --- Model configuration ---
# Haiku for cheap summarisation; Sonnet for creative recap generation.
SUMMARIZATION_MODEL = "claude-haiku-4-5-20251001"
GENERATION_MODEL = "claude-sonnet-5"

# Transcript size thresholds.
CHUNK_SIZE = 55_000        # Each chunk sent for summarisation (fallback path only).
# Transcripts up to this size are sent whole. The recap used to be written from
# Haiku bullet summaries whenever a transcript passed 60k chars, which by 2026
# was every session (115k-290k chars), so quotes and attributions came from
# lossy summaries rather than the dialogue, and most recaps from 58 on needed a
# /fix-notes correction. 450k chars is ~115k tokens: with the ~50k-token system
# prompt that stays well inside the generation model's context window, and
# above the largest transcript on record (290k).
MAX_DIRECT_CHARS = 450_000

# Returned by run_automation() when no new .srt is waiting to be processed.
# This is a no-op, not a failure: the generator takes each SRT it processes out
# of the queue (it is kept under data/captions/), so an empty transcripts_raw/
# is the normal resting state. A re-run
# in that state has nothing to generate but must still exit 0, so the workflow
# goes on to build and deploy whatever is already committed.
NOTHING_TO_DO = "nothing-to-do"

# Give the recap model whole speaker turns rebuilt from the caption cues
# (scripts/speaker_turns.py) instead of the published transcript, which Meet's
# caption track leaves as alternating half-sentences. Only what the model
# reads changes: the published transcript and the stats inputs do not.
REBUILD_SPEAKER_TURNS = True

# After the recap is drafted, a second model reads it against the transcript
# and returns corrections (scripts/recap_check.py). Opus is the stronger
# reader and this is the call where that matters; "high" because Opus 5.5
# defaults to "medium" and a fact-check is not the place to save effort.
CHECK_RECAP = True
CHECK_MODEL = "claude-opus-5-5"
CHECK_EFFORT = "high"

# Give the writer the tighter accuracy rules (recap_check.WRITING_RULES) and
# the lessons of past corrections in place of the correction log's prose.
TIGHT_WRITING_RULES = True

# The campaign memory and the wiki's Session History lines are written from
# the published recap by this model. Every later recap reads the memory, so a
# mistake here is repeated: it is not the place for the cheapest model.
MEMORY_MODEL = "claude-sonnet-5-5"
MEMORY_EFFORT = "medium"

# Models that can decline a request outright (stop_reason "refusal"). For
# these the API is asked to retry a declined request on its default fallback
# model inside the same call, so a false positive does not cost a recap.
REFUSAL_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# List price in dollars per million tokens, (input, output). Used only to put
# an estimated cost on a dry run; update it when a model here changes.
MODEL_PRICES = {
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}

# The transcript cleaner's label for Google Meet cues with no speaker name.
UNIDENTIFIED_SPEAKER_LABEL = "**Unidentified Speaker:**"
UNIDENTIFIED_SPEAKER_NOTE = (
    "Lines labelled \"Unidentified Speaker\" are real dialogue whose speaker the "
    "captions did not record — often most of the players. Attribute them to a "
    "character only when the context makes the speaker clear (an in-character "
    "name, a reply addressed to them, the DM calling on them); otherwise describe "
    "the action without naming who said it."
)


# How the transcript is laid out, for the writer.
TRANSCRIPT_READING_NOTE = (
    "HOW TO READ THE TRANSCRIPT: it comes from automatic captions of the call. Each "
    "paragraph is one speaker's turn, labelled with the player's name as it appears in "
    "the call, not their character's; the Knowledge Base says who plays whom, and whoever "
    "is running the game speaks for every NPC. People talk over each other, so a turn "
    "may be printed just after one it overlapped. Lines of the form ### [HH:MM:SS] mark "
    "the time. Words are sometimes misheard, names most of all; who spoke, the order, "
    "and the numbers are reliable."
)


def unidentified_speaker_note(transcript_text):
    """The prompt note for transcripts with unnamed speakers, else ''."""
    if UNIDENTIFIED_SPEAKER_LABEL in transcript_text:
        return f"\n{UNIDENTIFIED_SPEAKER_NOTE}\n"
    return ""


class SessionAutomation:
    def __init__(self, project_root, use_local_cli=False, context_root=None):
        self.project_root = Path(project_root)
        # Where the campaign context that goes into the prompt is read from:
        # the knowledge base, the running memory, the recent recaps, the wiki
        # listing and the publication arc. It is the project itself except in
        # a dry run that regenerates an old session, which points this at a
        # checkout of the repository as it stood before that session was
        # written, so the model is not handed the answers.
        self.context_root = Path(context_root) if context_root else self.project_root
        self.raw_dir = self.project_root / "transcripts_raw"
        self.captions_dir = self.project_root / "data" / "captions"
        self.transcripts_dir = self.project_root / "docs" / "transcripts"
        self.sessions_dir = self.project_root / "docs" / "sessions"
        self.generation_model = GENERATION_MODEL
        self.rebuild_speaker_turns = REBUILD_SPEAKER_TURNS
        self.check_recap = CHECK_RECAP
        self.check_model = CHECK_MODEL
        self.check_effort = CHECK_EFFORT
        self.memory_model = MEMORY_MODEL
        self.tight_writing_rules = TIGHT_WRITING_RULES
        # One entry per API call made, for the dry run's cost report.
        self.usage = []
        self.plugins_dir = self.project_root / "plugins"
        self.cleaner_script = self.plugins_dir / "transcript_cleaner_ai_optimized.py"
        self.use_local_cli = use_local_cli
        # Federation in GitHub Actions when configured, else ANTHROPIC_API_KEY (see claude_client.py)
        self.client = make_client(quiet=use_local_cli)
        if self.use_local_cli:
            print("  Backend: local `claude` CLI — billed against your Claude subscription, not the API")
        else:
            print("  Backend: direct Anthropic API — billed per-token to the API account (federation rule or ANTHROPIC_API_KEY)")

    def find_latest_srt(self):
        """Find the most recent .srt file in transcripts_raw/.

        Returns None when nothing is waiting — either because the directory is
        absent or because it holds no .srt files. Neither is an error: the
        generator moves each SRT to data/captions/ once processed, so both
        states just mean there is no new transcript to turn into a recap.
        """
        if not self.raw_dir.exists():
            print(f"  No transcripts_raw directory at {self.raw_dir}")
            return None
        srt_files = list(self.raw_dir.glob("*.srt"))
        if not srt_files:
            print(f"  No .srt files waiting in {self.raw_dir}")
            return None
        srt_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        return srt_files[0]

    def run_transcript_cleaner(self, srt_file):
        """Run the transcript cleaner script on the SRT file"""
        print(f"Processing transcript: {srt_file.name}")
        print("Running transcript cleaner...")
        try:
            result = subprocess.run(
                ["python3", str(self.cleaner_script), str(srt_file)],
                capture_output=True, text=True, check=True
            )
            print(result.stdout)
            print("Transcript cleaned successfully")
            return True
        except subprocess.CalledProcessError as e:
            print(f"Error running transcript cleaner: {e}")
            print(e.stderr)
            return False

    def find_captions(self, transcript_date):
        """The kept caption file for a session date, or None."""
        path = self.captions_dir / f"{transcript_date}.srt"
        return path if path.exists() else None

    def archive_captions(self, srt_file, transcript_date):
        """Keep a processed caption file as data/captions/<date>.srt.

        It used to be deleted, which left the published transcript as the
        only record of a session, and that cannot be turned back into speaker
        turns: it does not say which caption cue each fragment came from. So
        a recap could never be regenerated or checked from the same input the
        first run had.

        The file must leave transcripts_raw/ whatever happens here, or the
        next run would write the same session up again.
        """
        target = self.captions_dir / f"{transcript_date}.srt"
        try:
            self.captions_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(srt_file), str(target))
            print(f"\n  Kept the captions as {target.relative_to(self.project_root)}")
            return target
        except OSError as e:
            print(f"  Could not keep {srt_file.name} ({e}); removing it from the queue instead")
            try:
                Path(srt_file).unlink()
            except OSError as e2:
                print(f"  Could not delete {srt_file.name}: {e2}")
            return None

    def load_recap_source(self, transcript_path, captions_path=None):
        """The transcript text the recap model reads, and where it came from.

        Whole speaker turns rebuilt from the caption cues when there is a
        caption track to rebuild them from; otherwise the published
        transcript, exactly as before. Returns (text, description).
        """
        published = self._load_file(transcript_path)
        if not self.rebuild_speaker_turns:
            return published, "published transcript (speaker-turn rebuild is off)"
        if not captions_path or not Path(captions_path).exists():
            return published, "published transcript (no caption file to rebuild turns from)"
        try:
            srt_text = Path(captions_path).read_text(encoding="utf-8")
            turns_text, info = speaker_turns.turns_from_srt(srt_text)
        except Exception as e:  # an optional step must never cost a recap
            print(f"  Warning: could not rebuild speaker turns ({e}); using the published transcript")
            return published, "published transcript (speaker-turn rebuild failed)"
        if turns_text is None:
            return published, f"published transcript ({info['reason']})"
        return turns_text, (f"speaker turns rebuilt from captions "
                            f"({info['cue_parts']:,} caption fragments -> {info['turns']:,} turns)")

    def run_stats_extractor(self, transcript_date, include_llm=True):
        """Update the session-stats dataset for this session (non-fatal).

        Runs the LLM personality analyzer for the new session's date, then
        rebuilds data/session-stats.json + static/data/session-stats.csv.
        Failures are warnings only — stats should never block recap creation.
        Pass include_llm=False to skip the model call (e.g. --no-generate runs).
        """
        print("\nUpdating session stats dataset...")
        scripts_dir = self.project_root / "scripts"
        steps = []
        if include_llm:
            analyzer_cmd = ["python3", str(scripts_dir / "analyze_session_personality.py"),
                            "--date", transcript_date]
            if self.use_local_cli:
                analyzer_cmd.append("--local")
            steps.append(("personality analysis", analyzer_cmd))
        steps.append(
            ("stats extraction", ["python3", str(scripts_dir / "extract_session_stats.py"),
                                  "--date", transcript_date]))
        for name, cmd in steps:
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                if result.returncode != 0:
                    print(f"  Warning: {name} failed (non-fatal):")
                    print((result.stderr or result.stdout or "").strip()[:500])
                else:
                    print(f"  {name} complete")
            except (subprocess.TimeoutExpired, OSError) as e:
                print(f"  Warning: {name} failed (non-fatal): {e}")

    def find_latest_transcript(self):
        """Find the most recently created transcript in docs/transcripts/"""
        if not self.transcripts_dir.exists():
            print(f"Error: transcripts directory not found at {self.transcripts_dir}")
            return None
        transcript_files = list(self.transcripts_dir.glob("*.md"))
        if not transcript_files:
            print(f"Error: No transcript files found in {self.transcripts_dir}")
            return None
        transcript_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        return transcript_files[0]

    @staticmethod
    def date_from_transcript(transcript_path):
        """Session date from the transcript filename (YYYY-MM-DD.md).

        This is the only trustworthy record of when a session happened, and
        extract_session_stats.py joins recaps to transcripts on it. Falls back
        to today only when a transcript is named something unexpected.
        """
        stem = Path(transcript_path).stem
        try:
            datetime.strptime(stem, "%Y-%m-%d")
            return stem
        except ValueError:
            today = datetime.now().strftime("%Y-%m-%d")
            print(f"  Could not parse date from filename {stem!r}, using today: {today}")
            return today

    def get_next_session_number(self, is_interlude=False):
        """Determine the next session or interlude number"""
        if not self.sessions_dir.exists():
            return 1
        pattern = "interlude-*.md" if is_interlude else "session-*.md"
        prefix = "interlude" if is_interlude else "session"
        session_files = list(self.sessions_dir.glob(pattern))
        if not session_files:
            return 1
        numbers = []
        for f in session_files:
            match = re.search(rf"{prefix}-(\d+)\.md", f.name)
            if match:
                numbers.append(int(match.group(1)))
        return max(numbers) + 1 if numbers else 1

    def get_recent_sessions(self, count=5, exclude_filename=None):
        """Get the most recent session files for context.

        *exclude_filename* should be the filename of the session currently
        being generated. run_automation() writes a placeholder template for
        it before generation runs, which makes it the newest file by mtime —
        without excluding it here, it would displace a real prior session as
        a "recent session" style reference with its own empty scaffold.

        "Most recent" means the latest by session date. It used to mean the
        newest file by modification time, which says nothing on a fresh clone
        such as a GitHub Actions run: a checkout writes nearly every recap in
        the same instant (85 files shared 3 distinct times in one check), so
        which two reached the model as its structure reference came down to
        directory order rather than to which sessions were last week's.
        """
        sessions_dir = self.context_root / "docs" / "sessions"
        if not sessions_dir.exists():
            return []
        session_files = list(sessions_dir.glob("session-*.md"))
        session_files.extend(list(sessions_dir.glob("interlude-*.md")))
        if exclude_filename:
            session_files = [f for f in session_files if f.name != exclude_filename]
        session_files.sort(key=self._session_recency, reverse=True)
        return session_files[:count]

    @staticmethod
    def _session_recency(path):
        """Sort key that orders recap files oldest to newest.

        The frontmatter date decides; the number in the filename breaks a tie
        and stands in for a recap that has no readable date.
        """
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        date = (get_frontmatter_value(text, "date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            date = ""
        match = re.search(r"-(\d+)\.md$", Path(path).name)
        return (date, int(match.group(1)) if match else 0)

    def read_existing_podcast_link(self, filename):
        """Return the podcastlink already on this session's page, if any.

        New recaps have none — the campaign stopped publishing a podcast, so
        the template below no longer writes the key and the guardrails strip
        any the model invents. This exists for the older recaps that still
        carry a real episode URL: run_automation() overwrites the page with a
        fresh template before generating, so regenerating one of those would
        otherwise destroy its link.
        """
        path = self.sessions_dir / filename
        if not path.exists():
            return ""
        return get_frontmatter_value(path.read_text(encoding="utf-8"), "podcastlink") or ""

    def create_session_template(self, session_number, is_interlude, transcript_date,
                                podcast_link=""):
        """Create a basic session template"""
        prefix = "Interlude" if is_interlude else ""
        title = f"{prefix}{' ' if prefix else ''}{session_number}"
        filename = f"{'interlude' if is_interlude else 'session'}-{session_number}.md"
        # Only the older recaps that predate the podcast ending carry a link.
        podcast_line = f'\npodcastlink: "{podcast_link}"' if podcast_link else ""
        template = f"""---
title: "{title}: [Title To Be Generated]"
date: {transcript_date}
description: "[Description to be generated]"
summary: "[Summary to be generated]"{podcast_line}
---

***{transcript_date}***

## Players Present

[To be generated]

---

## Plot Events

[Content to be generated]

---
"""
        return filename, template

    # ------------------------------------------------------------------ #
    #  API helpers                                                         #
    # ------------------------------------------------------------------ #

    def _call_api(self, model, system, messages, max_tokens=4096, timeout=None,
                  effort=None, json_schema=None):
        """Make a single Anthropic Messages API call.

        Note: we deliberately do NOT use prompt caching (cache_control)
        here. No two calls in a run share a prefix: the writer and the
        checker use different models, and a cache is per model. If a future
        batch mode processes multiple sessions in one process (reusing the
        same system prompt across calls), caching would be worth
        reintroducing.

        *effort* sets output_config.effort (left to the model's default when
        None). *json_schema* constrains the reply to JSON matching it.
        """
        kwargs = {}
        if timeout is not None:
            kwargs["timeout"] = timeout
        output_config = {}
        if effort:
            output_config["effort"] = effort
        if json_schema:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        if output_config:
            kwargs["output_config"] = output_config
        stream = self.client.messages.stream
        if model in REFUSAL_FALLBACK_MODELS:
            stream = self.client.beta.messages.stream
            kwargs["betas"] = [REFUSAL_FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        # Streamed so the recap call can ask for a max_tokens large enough to
        # hold the model's thinking and the recap together: the SDK refuses a
        # non-streaming request with a cap that size. get_final_message()
        # returns the same Message that messages.create() would have.
        with stream(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            **kwargs,
        ) as response_stream:
            response = response_stream.get_final_message()
        self._record_usage(model, response)
        if getattr(response, "stop_reason", None) == "refusal":
            raise EmptyResponseError(f"{model} declined the request (stop_reason=refusal)")
        return self._extract_text(response, model)

    def _record_usage(self, model, response):
        """Note what a call used. Never lets bookkeeping fail a run."""
        usage = getattr(response, "usage", None)
        entry = {"model": model, "stop_reason": getattr(response, "stop_reason", None)}
        for key in ("input_tokens", "output_tokens",
                    "cache_creation_input_tokens", "cache_read_input_tokens"):
            value = getattr(usage, key, None)
            entry[key] = value if isinstance(value, int) else 0
        self.usage.append(entry)

    def usage_cost(self, entries=None):
        """Estimated dollars for the calls recorded so far, at list price.

        Returns None when a call used a model MODEL_PRICES does not list.
        """
        total = 0.0
        for entry in (self.usage if entries is None else entries):
            price = MODEL_PRICES.get(entry["model"])
            if price is None:
                return None
            total += (entry["input_tokens"] + entry["cache_creation_input_tokens"]
                      + entry["cache_read_input_tokens"]) * price[0] / 1_000_000
            total += entry["output_tokens"] * price[1] / 1_000_000
        return round(total, 4)

    @staticmethod
    def _extract_text(response, model):
        """Pull the assistant's text out of a Messages API response.

        `response.content` is a list of blocks, and text is not guaranteed to
        be first: models with adaptive thinking on by default (Sonnet 5 and
        the rest of the 5 family) put a thinking block at index 0, so
        `content[0].text` raises AttributeError. Concatenate every text block
        instead and ignore the rest.
        """
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text.strip():
            raise EmptyResponseError(
                f"{model} returned no text (stop_reason={response.stop_reason}, "
                f"blocks={[b.type for b in response.content]})"
            )
        if response.stop_reason == "max_tokens":
            print(f"  Warning: {model} hit max_tokens — output is truncated")
        return text

    def _call_cli(self, model, system, messages, timeout=None):
        """Run the prompt through the local `claude` CLI instead of the
        direct API, so usage is billed against a Claude subscription
        (Pro/Max/Team) rather than metered API tokens.

        Two things this depends on to actually bill the subscription
        instead of silently falling back to metered API pricing:
          - ANTHROPIC_API_KEY must be absent from the subprocess env — the
            CLI prefers it over a logged-in session whenever it's set.
          - We do NOT pass --bare: bare mode only supports API-key auth,
            not the OAuth/keychain session `claude login` sets up.
        Tool use is disabled (--tools "") so this behaves as a plain
        text-completion call, not an agentic coding session, and the
        subprocess cwd is a scratch temp dir (not the repo) so it doesn't
        pick up this project's CLAUDE.md as extra, uncounted context.
        """
        user_content = messages[0]["content"]

        env = os.environ.copy()
        if env.pop("ANTHROPIC_API_KEY", None):
            print("  (--local: ignoring ANTHROPIC_API_KEY for this call so it bills your subscription, not the API)")

        # `claude --help` (v2.1.217) only exposes --system-prompt <text>, not
        # a --system-prompt-file variant — pass it inline. Safe here: our
        # system prompts run tens of KB, well under the ~1MB ARG_MAX on this
        # machine (`getconf ARG_MAX`); re-check that if this ever runs on a
        # platform with a much lower argv limit (e.g. Windows' ~32K).
        cmd = [
            "claude", "-p",
            "--output-format", "text",
            "--model", model,
            "--tools", "",
            "--system-prompt", system,
        ]
        try:
            result = subprocess.run(
                cmd,
                input=user_content,
                capture_output=True,
                text=True,
                env=env,
                cwd=tempfile.gettempdir(),
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise CLIError(f"claude CLI timed out after {timeout}s")
        except FileNotFoundError:
            raise CLIError("`claude` CLI not found on PATH — install with: npm install -g @anthropic-ai/claude-code")

        if result.returncode != 0:
            raise CLIError(f"claude CLI exited {result.returncode}: {(result.stderr or '').strip()[:500]}")

        return result.stdout.strip()

    def _call_model(self, model, system, messages, max_tokens=4096, timeout=None,
                    effort=None, json_schema=None):
        """Dispatch to the local CLI or the direct API depending on --local.

        All call sites should go through this rather than calling
        _call_api/_call_cli directly. *effort* and *json_schema* are passed
        only when set, and only the API backend honours them: the CLI is
        asked for JSON in the prompt alone.
        """
        if self.use_local_cli:
            return self._call_cli(model, system, messages, timeout=timeout)
        extra = {}
        if effort:
            extra["effort"] = effort
        if json_schema:
            extra["json_schema"] = json_schema
        return self._call_api(model, system, messages, max_tokens=max_tokens, timeout=timeout, **extra)

    def _summarize_chunk(self, chunk_text, chunk_num, total_chunks):
        """Summarise a single transcript chunk via Haiku."""
        prompt = f"""You are summarising chunk {chunk_num} of {total_chunks} from a D&D session transcript.

Extract and list in bullet-point form:
- Key plot events and story developments
- Important character actions and decisions
- Significant dialogue and memorable quotes
- New information, revelations, or lore
- Combat encounters and their outcomes

Be concise but thorough — every meaningful event should appear.
Do NOT invent anything not present in the transcript.
{unidentified_speaker_note(chunk_text)}
TRANSCRIPT CHUNK:
{chunk_text}"""
        return self._call_model(
            model=SUMMARIZATION_MODEL,
            system="You are a precise transcript summariser. Output only bullet points.",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=4096,
            timeout=180,
        )

    def _summarize_long_transcript(self, text):
        """Split a large transcript into chunks and summarise each via Haiku."""
        chunks = [text[i:i + CHUNK_SIZE] for i in range(0, len(text), CHUNK_SIZE)]
        print(f"  Transcript is {len(text):,} chars — summarising {len(chunks)} chunks via Haiku...")
        summaries = []
        for i, chunk in enumerate(chunks, 1):
            print(f"  Summarising chunk {i}/{len(chunks)} ({len(chunk):,} chars)...")
            try:
                summary = self._summarize_chunk(chunk, i, len(chunks))
            except (anthropic.APIError, CLIError, EmptyResponseError) as e:
                print(f"  Warning: chunk {i} summarisation failed ({e}); using a placeholder so later chunks aren't lost")
                summary = f"[Chunk {i} summarisation failed: {e}]"
            if summary:
                summaries.append(f"--- CHUNK {i}/{len(chunks)} SUMMARY ---\n{summary}")
            # Small pause between chunks to avoid rate limits.
            if i < len(chunks):
                time.sleep(2)
        combined = "\n\n".join(summaries)
        print(f"  Combined summaries: {len(combined):,} chars (down from {len(text):,})")
        return combined

    # ------------------------------------------------------------------ #
    #  Prompt construction                                                 #
    # ------------------------------------------------------------------ #

    def _load_file(self, path):
        """Read a file and return its contents, or empty string on error."""
        try:
            return Path(path).read_text(encoding="utf-8")
        except Exception as e:
            print(f"  Warning: could not read {path}: {e}")
            return ""

    def resolve_publication_context(self, session_number, is_interlude=False):
        """Resolve the publication meta-narrative context for a session.

        Reads data/publication-arc.json and returns a dict describing the
        authoring persona, storyline beat, and voice directives for this
        session — or None when the config is missing/invalid or the
        session predates the first beat, in which case generation behaves
        exactly as it did before the persona layer existed.

        Interludes have their own numbering sequence, so they inherit the
        beat of the campaign's latest real session and always use the
        beat's primary author (they never advance a rotation).
        """
        arc_path = self.context_root / "data" / "publication-arc.json"
        try:
            arc = json.loads(arc_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"  Warning: could not load {arc_path.name} ({e}); persona layer disabled")
            return None

        personas = arc.get("personas", {})
        dm_notes = (arc.get("notes") or "").strip()

        def _ctx(beat_id, author_id, co_author_id, directive, editorial_notes,
                 crush_level=None, anonymous=False):
            author = personas.get(author_id or "")
            if not author:
                print(f"  Warning: persona '{author_id}' not found in publication-arc.json; persona layer disabled")
                return None
            co_author = personas.get(co_author_id or "") if co_author_id else None
            crush_text = ""
            if crush_level is not None:
                crush_text = (author.get("quirks", {})
                              .get("silasCrush", {})
                              .get(str(crush_level), ""))
            byline = author.get("byline", author.get("name", ""))
            if anonymous:
                byline = "The masthead declines to state who compiled this account."
            return {
                "beat_id": beat_id,
                "publication": arc.get("publication", {}).get("name", "the publication"),
                "author_name": author.get("name", ""),
                "author_voice": author.get("voice", ""),
                "byline": byline,
                "signature": author.get("signature", ""),
                "co_author_name": co_author.get("name", "") if co_author else "",
                "co_author_voice": co_author.get("voice", "") if co_author else "",
                "co_signature": co_author.get("signature", "") if co_author else "",
                "directive": directive,
                "editorial_notes": editorial_notes,
                "crush_text": crush_text,
                "dm_notes": dm_notes,
            }

        finale = arc.get("finale", {})
        if finale.get("active"):
            directive = finale.get("directive", "")
            finale_notes = (finale.get("notes") or "").strip()
            if finale_notes:
                directive = f"{directive}\n\nDM NOTES ON THE RESOLUTION: {finale_notes}"
            return _ctx("finale", finale.get("author"), None, directive, "")

        # Beats auto-advance by session count: active beat = last beat whose
        # startSession has been reached. The final beat has no end — only
        # finale.active (flipped manually by the DM) ever supersedes it.
        beat_session = session_number
        if is_interlude:
            beat_session = self.get_next_session_number(False) - 1
        active = None
        for beat in sorted(arc.get("beats", []), key=lambda b: b.get("startSession", 0)):
            if beat_session >= beat.get("startSession", 0):
                active = beat
        if active is None:
            return None  # Pre-arc session: persona layer off.

        directive = active.get("directive", "")
        author_id = active.get("author")
        co_author_id = active.get("coAuthor")
        anonymous = False
        if active.get("authorRule") == "rotation":
            rotation = active.get("rotation", [])
            if not rotation:
                print("  Warning: rotation beat has no rotation entries; persona layer disabled")
                return None
            if is_interlude:
                entry = rotation[0]
            else:
                entry = rotation[(beat_session - active.get("startSession", 0)) % len(rotation)]
            author_id = entry.get("author")
            co_author_id = entry.get("coAuthor")
            anonymous = bool(entry.get("anonymous"))
            if entry.get("directive"):
                directive = f"{directive}\n\nTHIS SESSION'S CONTROL STATE: {entry['directive']}"

        return _ctx(active.get("id", "?"), author_id, co_author_id, directive,
                    active.get("editorialNotes", ""),
                    crush_level=active.get("crushLevel"), anonymous=anonymous)

    @staticmethod
    def kb_for_prompt(kb_text):
        """The Knowledge Base as a model should read it: lessons, not the log.

        The Session Correction Log is well over half the file, and nearly all
        of it is an account of what earlier recaps got wrong, session by
        session. A writer needs the canonical names and rulings (the other
        sections, kept whole) and the general lessons, which every log entry
        states on its `**Pattern:**` lines. So the log's entries are dropped
        and its Pattern lines kept, under their own heading. A correction
        made with /fix-notes therefore still teaches every later recap.
        """
        match = re.search(r"^## Session Correction Log[^\n]*\n", kb_text, re.M)
        if not match:
            return kb_text
        following = re.search(r"^## ", kb_text[match.end():], re.M)
        end = match.end() + following.start() if following else len(kb_text)
        log = kb_text[match.end():end]
        lessons = []
        for line in re.findall(r"^\*\*Pattern:\*\*\s*(.+)$", log, re.M):
            if line.strip() and line.strip() not in lessons:
                lessons.append(line.strip())
        section = ""
        if lessons:
            section = ("## Lessons from Past Corrections\n"
                       "What earlier recaps got wrong, and how to avoid it:\n\n"
                       + "\n".join(f"- {lesson}" for lesson in lessons) + "\n\n")
        return kb_text[:match.start()] + section + kb_text[end:]

    def build_system_prompt(self, exclude_filename=None, persona_ctx=None):
        """Build the system prompt."""
        kb_content = self._load_file(self.context_root / "data" / "campaign-kb.md")
        state_content = self._load_file(self.context_root / "data" / "campaign-state.md")
        if self.tight_writing_rules:
            kb_content = self.kb_for_prompt(kb_content)
            guidelines = f"""## Writing Guidelines:
- Tell the session as a story for readers who know the campaign and want to relive it: what happened, who did it, and how it felt at the table.
- Highlight character growth and relationship moments
- Include a few well-chosen quotations in blockquote format (> "quote" — Speaker). Fewer and exact is better than many and approximate.
- Make callbacks to previous sessions where the transcript references them
- End with a Session MVP choice

## Accuracy Rules (these come first: no voice, joke or flourish is worth an error)
{recap_check.WRITING_RULES}"""
        else:
            guidelines = """## Writing Guidelines:
- Use concrete details from the transcript only. Do NOT invent events, characters, or locations.
- Include memorable quotes in blockquote format (> "quote" — Speaker)
- Capture combat mechanics (rolls, damage) when they add drama
- Highlight character growth and relationship moments
- End with a Session MVP choice
- Make callbacks to previous sessions where the transcript references them
- Write for readers who know the campaign but want to relive the session"""

        # Load 1-2 recent sessions as style reference (full text).
        recent = self.get_recent_sessions(2, exclude_filename=exclude_filename)
        style_refs = []
        for s in recent:
            content = self._load_file(s)
            if content:
                style_refs.append(f"### {s.name}\n\n{content[:8000]}")  # First 8K chars for style

        style_section = "\n\n---\n\n".join(style_refs) if style_refs else "(no previous sessions available)"

        # The wiki pages that exist, so the recap links them instead of
        # guessing slugs (a link to a missing page is unwrapped by the
        # guardrails, and a missing link leaves the page undiscoverable).
        wiki_pages = wiki_update.load_wiki_entities(self.context_root / "docs")
        wiki_listing = "\n".join(f"- [{e.title}]({e.url})" for e in wiki_pages) or "(none)"

        # Persona layer (publication meta-narrative). When active, the recap
        # is written in-character by a fictional staff writer, the recent
        # sessions become structure-only references (their voice may belong
        # to a different author), and the byline/editorial-note conventions
        # are added to the format contract.
        if persona_ctx:
            style_heading = "## Structure Reference (from recent sessions)"
            style_caveat = ("\nThese show structure, section order, and factual style ONLY. "
                            "Their narrative voice may belong to a different author — the "
                            "Author Persona section below OVERRIDES the exemplar voice.\n")
            byline_format_item = "3. Byline on a line of its own, with a blank line between it and the date header (exact text given in the Author Persona section)\n"
            format_offset = 1
            editorial_format_item = "\n9. Editorial notes as specified in the Author Persona section"
            persona_section = self._build_persona_section(persona_ctx)
        else:
            style_heading = "## Style Reference (from recent sessions):"
            style_caveat = ""
            byline_format_item = ""
            format_offset = 0
            editorial_format_item = ""
            persona_section = ""

        return f"""You are an expert D&D session recap writer. You create engaging, detailed session notes for a campaign called "Moonfall Sessions."

## Your Task
Write a comprehensive session recap based on a transcript of the session. The recap should be written in third person, past tense, capturing the narrative flow, character development, and key plot points.

## Format
Follow this exact structure:
1. YAML frontmatter with title, date, description, summary (no other keys)
2. Date header (e.g. ***July 17, 2026***)
{byline_format_item}{3 + format_offset}. Players Present section: one bullet for each player who took part, written "- Player Name as Character Name", and one for whoever ran the game, written "- Player Name (DM)". Anything else about attendance (an absence, a guest DM, an NPC riding along) goes in one italic line under the list. Formatting, links and classes are added afterwards
{4 + format_offset}. Plot Events section with ### subheadings
{5 + format_offset}. Notable Character Moments section
{6 + format_offset}. Themes section
{7 + format_offset}. Session MVP section{editorial_format_item}

## Campaign Knowledge Base (CRITICAL - use these names):
{kb_content}

## Campaign State & Running Memory:
{state_content}

## Wiki Pages (link the first mention of each in Plot Events, using exactly these paths):
{wiki_listing}

{style_heading}
{style_caveat}{style_section}

## Character Name Rules (MUST follow):
- Bru is ALWAYS "Bru", NEVER "Brew"
- Elspeth is ALWAYS "Elspeth", NEVER "Ellsworth" or "Elizabeth"
- Leliana is ALWAYS "Leliana", NEVER "Liliana"
- Eldoran is ALWAYS "Eldoran", NEVER "Elderan"
- Greyport is ALWAYS "Greyport", NEVER "Grayport"
- Astro is ALWAYS "Astro", NEVER "Astra"
- Leliana and Helisanna are ONE woman with two personas, both played by Luke Neverisky (see "Leliana and Helisanna" in the Knowledge Base). Name whichever persona is acting; never treat Helisanna as departed, as an NPC, or as Leliana's patron

{guidelines}{persona_section}"""

    @staticmethod
    def _build_persona_section(ctx):
        """Render the Author Persona prompt section from a resolved context."""
        co_author_block = ""
        if ctx["co_author_name"]:
            co_author_block = (f"\nCO-PERSONA: {ctx['co_author_name']} (signature {ctx['co_signature']})\n"
                               f"Voice: {ctx['co_author_voice']}\n")
        crush_block = ""
        if ctx["crush_text"]:
            crush_block = f"\nQUIRK — the Archive's coverage of Silas Fairbanks: {ctx['crush_text']}\n"
        dm_block = ""
        if ctx["dm_notes"]:
            dm_block = f"\nDM DIRECTIVE FOR THIS SESSION (one-off, follow it): {ctx['dm_notes']}\n"
        return f"""

## Author Persona & Publication Storyline (CRITICAL)
This recap appears in "{ctx['publication']}", the in-world publication behind these
session notes. It is written in-character by a fictional staff writer. The persona
layer affects VOICE, the byline, and editorial notes ONLY — never invent, omit, or
distort actual session events, and never let the meta-narrative displace the recap
itself. The session's story always comes first; the publication's story lives in the
margins.

CURRENT AUTHOR: {ctx['author_name']} (signature {ctx['signature']})
Voice: {ctx['author_voice']}
{co_author_block}
STORYLINE BEAT ({ctx['beat_id']}): {ctx['directive']}
{crush_block}
BYLINE: after the ***Date*** line leave a blank line, then a line that is exactly:
*{ctx['byline']}*

EDITORIAL NOTES CONVENTION: {ctx['editorial_notes'] or 'None this session.'}
Editorial notes are italic blockquotes placed between narrative sections, each ending
with the writer's signature, e.g.:
> *One notes the author's fondness for cataloguing what could simply be felt. — P.A.*
Notes comment on the WRITING and on each other — they never contradict or alter the
recorded events themselves.{dm_block}"""

    def build_generation_prompt(self, transcript_content, session_number, is_interlude, dry_run=False,
                                force_summary=False):
        """Build the user-facing prompt for recap generation.

        The whole transcript goes in unless it is over MAX_DIRECT_CHARS, or
        *force_summary* is set (generate_recap's fallback when the API refuses
        the full-transcript request); only then is it condensed into Haiku
        chunk summaries first.

        *dry_run* skips the Haiku summarisation call (which costs real
        money) and substitutes a truncated preview instead — used by
        --no-generate, which is documented/advertised as a free, no-API-call
        path and should stay that way regardless of transcript size.
        """
        prefix = "interlude" if is_interlude else "session"
        session_type = "interlude" if is_interlude else "session"
        speaker_note = unidentified_speaker_note(transcript_content)
        if self.tight_writing_rules:
            speaker_note = f"\n{TRANSCRIPT_READING_NOTE}\n{speaker_note}"

        # If transcript is too large (or the full one was refused), summarise first.
        if force_summary or len(transcript_content) > MAX_DIRECT_CHARS:
            if dry_run:
                transcript_content = (
                    f"[DRY RUN: transcript is {len(transcript_content):,} chars — "
                    f"would be summarised via Haiku in a real run. Showing first "
                    f"{MAX_DIRECT_CHARS:,} chars as a preview.]\n\n"
                    + transcript_content[:MAX_DIRECT_CHARS]
                )
            else:
                transcript_content = self._summarize_long_transcript(transcript_content)
            transcript_label = "TRANSCRIPT SUMMARY (condensed from full transcript):"
        else:
            transcript_label = "TRANSCRIPT CONTENT:"

        return f"""Create a detailed {session_type} note for {session_type} {session_number}.

Write the file to: docs/sessions/{prefix}-{session_number}.md
{speaker_note}
{transcript_label}

{transcript_content}"""

    # ------------------------------------------------------------------ #
    #  Campaign state updater                                              #
    # ------------------------------------------------------------------ #

    def draft_memory_update(self, label, recap_text, state_text, kb_text):
        """Ask the memory model what *recap_text* adds to the running memory.

        Returns (update, names), or None when the call fails or its answer
        cannot be used. *update* is campaign_memory.parse_update's dict;
        *names* are the names in the recap that the Knowledge Base does not
        hold yet. Writes nothing.
        """
        prompt = campaign_memory.build_prompt(label, recap_text, state_text, self.kb_for_prompt(kb_text))
        print(f"  Memory update: {self.memory_model} reads the whole recap "
              f"({len(recap_text):,} chars) and the whole memory file ({len(state_text):,} chars)")
        try:
            result = self._call_model(
                model=self.memory_model,
                system=campaign_memory.SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                # Room for the model's thinking as well as its answer.
                max_tokens=16000,
                timeout=300,
                effort=MEMORY_EFFORT,
                json_schema=campaign_memory.UPDATE_SCHEMA,
            )
            update = campaign_memory.parse_update(result)
        except (anthropic.APIError, CLIError, EmptyResponseError, ValueError) as e:
            print(f"  Warning: campaign state update failed ({e}); state left unchanged")
            return None
        wiki_titles = [e.title for e in wiki_update.load_wiki_entities(self.context_root / "docs")]
        names = campaign_memory.unknown_names(update, recap_text, kb_text, also_known=wiki_titles)
        return update, names

    def update_campaign_state(self, session_number, recap_text, is_interlude=False):
        """Merge a new session's updates into data/campaign-state.md.

        The model is given the whole recap and the whole memory file and
        answers in JSON; scripts/campaign_memory.py puts each part into the
        section it belongs to and can bring a thread's Status line up to date.
        Names the recap uses that the Knowledge Base does not hold are added
        to the Knowledge Base as unconfirmed spellings and listed for the DM.
        A failure leaves both files as they were: a published recap never
        waits on the memory.

        Returns the list of new names (possibly empty), or None on failure.
        """
        label = f"{'Interlude' if is_interlude else 'Session'} {session_number}"
        state_path = self.project_root / "data" / "campaign-state.md"
        kb_path = self.project_root / "data" / "campaign-kb.md"
        current = self._load_file(state_path)
        kb_text = self._load_file(kb_path)

        drafted = self.draft_memory_update(label, recap_text, current, kb_text)
        if drafted is None:
            return None
        update, names = drafted

        updated, notes = campaign_memory.apply_update(current, label, update)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(updated, encoding="utf-8")
        print(f"  Campaign state updated with {label.lower()}")
        for note in notes:
            print(f"    Note: {note}")

        if names:
            kb_path.write_text(campaign_memory.add_names_to_kb(kb_text, label, names), encoding="utf-8")
            print(f"  {len(names)} new name(s) added to the Knowledge Base as unconfirmed spellings: "
                  + ", ".join(n["name"] for n in names))
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary_path:
                with open(summary_path, "a", encoding="utf-8") as f:
                    f.write(campaign_memory.format_names(names, label) + "\n")
        return names

    def update_wiki_pages(self, session_number, recap_text, is_interlude=False):
        """Add this session to the Session History of each page it involves.

        Without this step the NPC, location, organization and item pages
        were written once and never touched again. Failures only warn, like the
        campaign-state update: a published recap never waits on the wiki.
        """
        docs_dir = self.project_root / "docs"
        entities = wiki_update.load_wiki_entities(docs_dir)
        mentioned = wiki_update.find_mentioned_entities(recap_text, entities)
        if not mentioned:
            print("  No wiki pages involved in this recap")
            return []

        label, _ = wiki_update.session_label(session_number, is_interlude)
        prompt = wiki_update.build_prompt(label, recap_text, mentioned,
                                          [e.title for e in entities])
        try:
            result = self._call_model(
                model=self.memory_model,
                system="You are a precise campaign wiki editor. Output only the requested JSON.",
                messages=[{"role": "user", "content": prompt}],
                # Room for the model's thinking as well as its answer.
                max_tokens=16000,
                timeout=300,
                effort=MEMORY_EFFORT,
            )
        except (anthropic.APIError, CLIError, EmptyResponseError) as e:
            print(f"  Warning: wiki update call failed ({e}); pages left unchanged")
            return []

        parsed = wiki_update.parse_response(result)
        written = wiki_update.apply_updates(mentioned, parsed["updates"], session_number, is_interlude)
        print(f"  Wiki pages updated: {', '.join(written) if written else 'none'}")

        new_lines = wiki_update.format_new_entities(parsed["new_entities"])
        if new_lines:
            # Left untracked in wiki-stubs/; the workflow offers them as a
            # draft pull request.
            stubs = wiki_update.write_stub_pages(parsed["new_entities"], docs_dir,
                                                 self.project_root / "wiki-stubs", session_number, is_interlude)
            print(f"  Stub pages written for a draft pull request: {len(stubs)}")
            print("  Recurring entities with no wiki page yet (not created automatically):")
            for line in new_lines:
                print(f"    {line}")
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary_path:
                with open(summary_path, "a", encoding="utf-8") as f:
                    f.write(f"### Wiki pages to consider ({label})\n\n"
                            "These play a part in the recap but have no page yet:\n\n"
                            + "\n".join(new_lines) + "\n\n")
        return written

    # ------------------------------------------------------------------ #
    #  Main generation flow                                                #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _strip_code_fence(text):
        """Unwrap model output enclosed in a markdown code fence.

        A model sometimes wraps the entire recap in ```markdown ... ```,
        which would ship a broken page and defeats frontmatter detection.
        The fence is not always closed: one draft in eight of the first dry
        runs opened with ```markdown and never closed it, which failed
        validation ("no YAML frontmatter block") and would have failed a
        publishing run. So an opening fence line is dropped whether or not a
        closing one follows, and a closing fence at the very end goes too.
        """
        opened = re.match(r"^\s*```[\w-]*[ \t]*\n", text)
        if not opened:
            return text
        body = re.sub(r"\n```[ \t]*\s*$", "", text[opened.end():])
        return body.rstrip("\n") + "\n"

    def _apply_publication_metadata(self, recap_text, persona_ctx):
        """Deterministically stamp persona metadata onto a generated recap.

        The model writes the whole file, frontmatter included, and cannot be
        trusted to emit every requested key — session 57 dropped one it was
        explicitly asked for. So the prompt *asks* for the byline and this
        post-processor *guarantees* it, along with `author:`/`beat:`
        frontmatter keys. No-op when the persona layer is off.
        """
        if not persona_ctx:
            return recap_text

        # Frontmatter: replace any model-emitted author/beat keys with the
        # authoritative values from the resolved context.
        fm_match = re.match(r"^---\n(.*?\n)---", recap_text, re.S)
        if fm_match:
            fm = fm_match.group(1)
            fm = re.sub(r"^(author|beat):.*\n", "", fm, flags=re.M)
            fm += f'author: "{persona_ctx["author_name"]}"\nbeat: "{persona_ctx["beat_id"]}"\n'
            recap_text = f"---\n{fm}---" + recap_text[fm_match.end():]
        else:
            print("  Warning: no frontmatter block found; author/beat keys not injected")

        # Byline: if the line after the first ***date*** line isn't the
        # expected byline, insert it.
        byline_line = f"*{persona_ctx['byline']}*"
        if byline_line not in recap_text:
            lines = recap_text.split("\n")
            for i, line in enumerate(lines):
                if re.match(r"^\*\*\*.+\*\*\*\s*$", line):
                    lines.insert(i + 1, f"\n{byline_line}")
                    recap_text = "\n".join(lines)
                    print(f"  Byline inserted after date header ({persona_ctx['author_name']})")
                    break
            else:
                print("  Warning: no ***date*** line found; byline not inserted")

        return recap_text

    def _apply_generation_guardrails(self, recap_text, transcript_date, podcast_link,
                                     is_interlude=False):
        """Repair what the model cannot know, then validate what it wrote.

        The model authors the whole file, frontmatter included, so it has been
        filling in facts it has no access to: sessions 58 and 59 both dated
        themselves wrongly and both invented a Spotify episode URL, and 59
        printed "Brew" and a Google Meet handle despite the prompt's name
        rules. Each one shipped and needed a hand-written repair commit.

        So the date, the display date header, the canonical names, and
        internal links are all fixed here instead of asked for, and
        `podcastlink` is stripped outright now that there is no podcast —
        and anything structural that cannot be repaired (missing frontmatter,
        no Players Present section, leftover template placeholders) is returned
        for the caller to fail the run on. Returns (recap_text, problems).
        """
        recap_text, notes, problems = postprocess_recap(
            recap_text,
            transcript_date=transcript_date,
            podcast_link=podcast_link,
            kb_path=self.context_root / "data" / "campaign-kb.md",
            docs_dir=self.context_root / "docs",
            is_interlude=is_interlude,
        )
        if notes:
            print("  Guardrails applied:")
            for note in notes:
                print(f"    - {note}")
        else:
            print("  Guardrails: nothing to correct")
        return recap_text, problems

    def _generate(self, system_prompt, user_prompt, timeout_minutes):
        """The recap call itself."""
        return self._call_model(
            model=self.generation_model,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
            # Headroom: max_tokens caps thinking + response text together,
            # and Sonnet 5 thinks by default. 16000 was not enough: on
            # Session 64 thinking used ~14k of it and the recap stopped
            # after ~1,750 tokens (Session 62 failed the same way).
            max_tokens=64000,
            timeout=timeout_minutes * 60,
        )

    @staticmethod
    def _is_size_refusal(error):
        """Whether an API error means the request was too big to accept.

        Any 429 counts: per-minute input-token limits are what a whole
        transcript is most likely to hit. A 400 counts only when it says the
        prompt is too long, so a genuinely malformed request still fails.
        """
        if isinstance(error, anthropic.RateLimitError):
            return True
        text = str(error).lower()
        return any(k in text for k in ("too long", "context window", "too many tokens", "maximum context"))

    def _check_inputs(self, transcript_path, captions_path):
        """What the checker reads and what the quotation check searches.

        Returns (transcript_text, turns). With a caption track both come from
        the rebuilt speaker turns, each stamped with its own time so the
        checker can say where its evidence is; otherwise from the published
        transcript. This does not depend on what the writer was given.
        """
        published = self._load_file(transcript_path)
        transcript_text, turns = published, quote_check.turns_from_published(published)
        if captions_path and Path(captions_path).exists():
            try:
                srt_text = Path(captions_path).read_text(encoding="utf-8")
                stamped, _ = speaker_turns.turns_from_srt(srt_text, stamp_each_turn=True)
                caption_turns = quote_check.turns_from_captions(srt_text)
                if stamped and caption_turns:
                    transcript_text, turns = stamped, caption_turns
            except Exception as e:
                print(f"  Warning: could not read the captions for checking ({e}); "
                      "using the published transcript")
        return transcript_text, turns

    def check_quotes(self, recap_text, transcript_path, captions_path, stem):
        """Run the deterministic quotation check on a recap. Returns findings."""
        _, turns = self._check_inputs(transcript_path, captions_path)
        speakers = list(dict.fromkeys(turn.speaker for turn in turns))
        characters, dm_speakers = quote_check.build_cast(self.project_root, recap_text, stem, speakers)
        return quote_check.check_quotes(recap_text, turns, characters, dm_speakers)

    def check_draft(self, draft, transcript_path, captions_path, stem, timeout_minutes=15):
        """Have a second model correct *draft* against the transcript.

        Returns a recap_check.CheckResult. It never raises: if the checker
        cannot be reached or its answer cannot be used, the result carries the
        draft unchanged and says why, and the recap is published as written.
        """
        print(f"\n  Checking the draft against the transcript ({self.check_model}, "
              f"effort {self.check_effort})...")
        start_time = time.time()
        try:
            transcript_text, turns = self._check_inputs(transcript_path, captions_path)
            speakers = list(dict.fromkeys(turn.speaker for turn in turns))
            cast = quote_check.build_cast(self.project_root, draft, stem, speakers)
            names = self.kb_for_prompt(self._load_file(self.context_root / "data" / "campaign-kb.md"))

            def call_model(system, user, repair):
                return self._call_model(
                    model=self.check_model,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    max_tokens=48000,
                    timeout=timeout_minutes * 60,
                    # The repair call is small and mechanical.
                    effort="medium" if repair else self.check_effort,
                    json_schema=recap_check.EDITS_SCHEMA,
                )

            result = recap_check.run_check(draft, transcript_text, turns, cast, names, call_model)
        except Exception as e:  # never let the check cost the recap
            result = recap_check.CheckResult(draft)
            result.error = f"{type(e).__name__}: {e}"
        print(f"  Checking pass ({time.time() - start_time:.1f}s): {recap_check.summary_line(result)}")
        return result

    def draft_recap(self, transcript_path, session_number, is_interlude, timeout_minutes=10,
                    transcript_date=None, podcast_link="", captions_path=None, save_prompt=True):
        """Write a session's recap text, without saving or publishing it.

        Everything up to and including the guardrails and the persona stamp.
        Returns (recap_text, problems, details), or None when the transcript
        could not be read or the model call failed; *problems* is what
        validation found, and *details* describes the run for the log.
        """
        # The transcript filename is the authoritative session date; fall back
        # to it when the caller did not pass one through.
        if transcript_date is None:
            transcript_date = self.date_from_transcript(Path(transcript_path))

        # Load transcript.
        print(f"Reading transcript from {transcript_path}...")
        transcript_content, source = self.load_recap_source(transcript_path, captions_path)
        if not transcript_content:
            print("Error: could not read transcript")
            return None
        print(f"  Transcript loaded ({len(transcript_content):,} chars)")
        print(f"  Reading from: {source}")

        # Build prompts. Exclude this session's own (still-placeholder) file
        # from the style-reference lookup — see get_recent_sessions().
        own_filename = f"{'interlude' if is_interlude else 'session'}-{session_number}.md"
        persona_ctx = self.resolve_publication_context(session_number, is_interlude)
        if persona_ctx:
            print(f"  Publication beat: {persona_ctx['beat_id']} — author: {persona_ctx['author_name']}")
        system_prompt = self.build_system_prompt(exclude_filename=own_filename, persona_ctx=persona_ctx)
        user_prompt = self.build_generation_prompt(transcript_content, session_number, is_interlude)

        print(f"  System prompt: {len(system_prompt):,} chars")
        print(f"  User prompt: {len(user_prompt):,} chars")

        # Save prompt for debugging.
        prompt_file = self.project_root / "scripts" / "last_claude_prompt.txt"
        if save_prompt:
            prompt_file.write_text(f"SYSTEM:\n{system_prompt}\n\nUSER:\n{user_prompt}", encoding="utf-8")
            print(f"  Prompt saved to {prompt_file}")

        backend = "local claude CLI" if self.use_local_cli else self.generation_model
        summarised = len(transcript_content) > MAX_DIRECT_CHARS
        print(f"  Source: {'Haiku chunk summaries' if summarised else 'full transcript'}")
        print(f"\n  Calling {backend} (timeout {timeout_minutes} min)...")
        start_time = time.time()
        try:
            try:
                recap_text = self._generate(system_prompt, user_prompt, timeout_minutes)
            except (anthropic.RateLimitError, anthropic.BadRequestError) as e:
                # The full transcript is the one large request this script
                # makes, so a rate limit or a too-long prompt here is most
                # likely its size. Retry once from chunk summaries rather than
                # failing the run: a recap from summaries beats no recap.
                if summarised or not self._is_size_refusal(e):
                    raise
                print(f"  The full-transcript request was refused ({e}).")
                print("  Falling back to Haiku chunk summaries and retrying once...")
                summarised = True
                user_prompt = self.build_generation_prompt(
                    transcript_content, session_number, is_interlude, force_summary=True)
                if save_prompt:
                    prompt_file.write_text(f"SYSTEM:\n{system_prompt}\n\nUSER:\n{user_prompt}", encoding="utf-8")
                recap_text = self._generate(system_prompt, user_prompt, timeout_minutes)
            elapsed = time.time() - start_time
            print(f"  Generation complete ({elapsed:.1f}s, {len(recap_text):,} chars)")
        except anthropic.APITimeoutError:
            print(f"  Error: API call timed out after {timeout_minutes} minutes")
            return None
        except (anthropic.APIError, CLIError, EmptyResponseError) as e:
            print(f"  Error: generation call failed: {e}")
            return None

        # Unwrap any code fence, repair the fields the model cannot know, then
        # stamp persona metadata (author/beat frontmatter, byline fallback).
        # Guardrails run first: they guarantee the ***date*** header the byline
        # is inserted after.
        recap_text = self._strip_code_fence(recap_text)

        # The checking pass corrects the draft against the transcript. It runs
        # before the guardrails so the deterministic repairs have the last
        # word over anything the checker wrote.
        check = None
        unchecked = recap_text
        if self.check_recap:
            check = self.check_draft(recap_text, transcript_path, captions_path, own_filename[:-3],
                                     timeout_minutes=max(timeout_minutes, 15))
            recap_text = check.text

        recap_text, problems = self._apply_generation_guardrails(
            recap_text, transcript_date, podcast_link, is_interlude=is_interlude)
        recap_text = self._apply_publication_metadata(recap_text, persona_ctx)
        # The byline may only just have been stamped in: Markdown would join
        # it to an italic line directly under it.
        recap_text, _ = space_masthead(recap_text)

        details = {
            "check": None if check is None else {
                "ran": check.ran,
                "error": check.error,
                "applied": len(check.applied),
                "could_not_apply": len(check.rejected),
                "repaired": check.repaired,
                "by_kind": {kind: sum(1 for e in check.applied if e["category"] == kind)
                            for kind in sorted({e["category"] for e in check.applied})},
                "quotes_flagged_before": sum(1 for f in check.quotes_before if f.is_problem),
                "quotes_flagged_after": len(check.quote_problems),
            },
            # The writer's draft as it stood before the check (dry runs keep it).
            "unchecked_draft": unchecked if check is not None else None,
            "check_record": None if check is None else recap_check.format_record(
                own_filename[:-3], check),
            "source": source,
            "source_chars": len(transcript_content),
            "summarised": summarised,
            "system_prompt_chars": len(system_prompt),
            "user_prompt_chars": len(user_prompt),
            "seconds": round(elapsed, 1),
            "author": persona_ctx["author_name"] if persona_ctx else None,
            "beat": persona_ctx["beat_id"] if persona_ctx else None,
        }
        return recap_text, problems, details

    def generate_recap(self, transcript_path, session_number, is_interlude, timeout_minutes=10,
                       transcript_date=None, podcast_link="", captions_path=None):
        """Generate the session recap using the Anthropic API."""
        print("\n" + "=" * 60)
        print("GENERATING SESSION RECAP")
        print("=" * 60)

        draft = self.draft_recap(transcript_path, session_number, is_interlude, timeout_minutes,
                                 transcript_date=transcript_date, podcast_link=podcast_link,
                                 captions_path=captions_path)
        if draft is None:
            return False
        recap_text, problems, details = draft

        # Write the recap file (even when invalid, so the output can be read).
        filename = f"{'interlude' if is_interlude else 'session'}-{session_number}.md"
        session_path = self.sessions_dir / filename
        session_path.write_text(recap_text, encoding="utf-8")
        print(f"  Recap written to {session_path}")
        self.save_check_record(filename[:-3], details)

        if problems:
            print("\n  ERROR: the generated recap failed validation:")
            for problem in problems:
                print(f"    - {problem}")
            print(f"  {session_path.name} was written for inspection, but the run is "
                  "failing rather than publishing it — the transcript stays queued "
                  "so a re-run picks it up.")
            return False

        # Update campaign state.
        print("\n  Updating campaign state...")
        self.update_campaign_state(session_number, recap_text, is_interlude)

        print("\n  Updating wiki pages...")
        self.update_wiki_pages(session_number, recap_text, is_interlude)

        return True

    def save_check_record(self, stem, details):
        """Save what the checking pass changed, for the DM to read.

        Goes to data/recap-checks/<stem>.md (committed with the recap, not
        published on the site) and, in GitHub Actions, onto the run's summary
        page. Never fails a run.
        """
        record = details.get("check_record")
        if not record:
            return None
        try:
            checks_dir = self.project_root / "data" / "recap-checks"
            checks_dir.mkdir(parents=True, exist_ok=True)
            path = checks_dir / f"{stem}.md"
            path.write_text(record, encoding="utf-8")
            print(f"  Checking record written to {path}")
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary_path:
                with open(summary_path, "a", encoding="utf-8") as f:
                    f.write(record.replace("# Checking pass:", "### Checking pass:", 1) + "\n")
            return path
        except OSError as e:
            print(f"  Warning: could not save the checking record ({e})")
            return None

    def dry_run_memory(self, session_number, is_interlude=False, out_dir=None, label="memory",
                       recap_path=None):
        """Draft the memory update for a recap and write it out; change nothing.

        Reads *recap_path* (default: the published recap) and the memory file
        and Knowledge Base of the context root, and writes
        `<out_dir>/<session>.<label>.memory.md`. Returns a dict for the run's
        details, with "error" set when the update could not be drafted.
        """
        stem = f"{'interlude' if is_interlude else 'session'}-{session_number}"
        name = f"{'Interlude' if is_interlude else 'Session'} {session_number}"
        recap_text = self._load_file(Path(recap_path) if recap_path else self.sessions_dir / f"{stem}.md")
        info = {"model": self.memory_model,
                "recap": "the draft" if recap_path else "the published recap"}
        if not recap_text.strip():
            info["error"] = f"no recap to read for {stem}"
            return info
        state_text = self._load_file(self.context_root / "data" / "campaign-state.md")
        kb_text = self._load_file(self.context_root / "data" / "campaign-kb.md")
        drafted = self.draft_memory_update(name, recap_text, state_text, kb_text)
        if drafted is None:
            info["error"] = "the memory update could not be drafted"
            return info
        update, names = drafted
        _, notes = campaign_memory.apply_update(state_text, name, update)
        out_dir = Path(out_dir) if out_dir else self.project_root / "dry-runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{stem}.{label}.memory.md"
        path.write_text(campaign_memory.format_update(name, update, names, notes), encoding="utf-8")
        print(f"  Memory update written to {path}")
        info.update({"entries": sum(len(update[key]) for key, _ in campaign_memory.SECTIONS),
                     "status_changes": len(update["status_changes"]),
                     "new_names": [n["name"] for n in names], "notes": notes})
        return info

    def dry_run(self, session_number, is_interlude=False, transcript_date=None,
                out_dir=None, label="dry-run", timeout_minutes=10, memory=False):
        """Regenerate one session into *out_dir* and change nothing else.

        For trying a change to the generator on a session whose mistakes are
        already known. It reads the published transcript (and the kept
        captions) for the session's date, writes the recap it would have
        published to `<out_dir>/<session>.<label>.md` with a `.json` beside
        it describing the run, and stops. The published recap, the campaign
        memory, the wiki, the stats and the queue are not touched, and
        nothing is posted anywhere.

        With *memory*, also drafts the update the run would have made to
        the campaign memory, from the draft, into `.memory.md` beside it.

        Returns the path of the recap written, or None on failure.
        """
        print("\n" + "=" * 60)
        print(f"DRY RUN: {'interlude' if is_interlude else 'session'} {session_number} ({label})")
        print("=" * 60)

        stem = f"{'interlude' if is_interlude else 'session'}-{session_number}"
        if transcript_date is None:
            published = self._load_file(self.sessions_dir / f"{stem}.md")
            transcript_date = (get_frontmatter_value(published, "date") or "").strip()
        transcript_path = self.transcripts_dir / f"{transcript_date}.md"
        if not transcript_date or not transcript_path.exists():
            print(f"  Error: no transcript for {stem} (looked for {transcript_path})")
            return None

        out_dir = Path(out_dir) if out_dir else self.project_root / "dry-runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        recap_path = out_dir / f"{stem}.{label}.md"
        meta_path = out_dir / f"{stem}.{label}.json"

        meta = {
            "session": stem,
            "label": label,
            "transcript_date": transcript_date,
            "generation_model": self.generation_model,
            "rebuild_speaker_turns": self.rebuild_speaker_turns,
            "tight_writing_rules": self.tight_writing_rules,
            "check_model": self.check_model if self.check_recap else None,
            "check_effort": self.check_effort if self.check_recap else None,
            "context_root": ("the project as it is now" if self.context_root == self.project_root
                             else str(self.context_root)),
            "ok": False,
        }
        calls_before = len(self.usage)
        captions_path = self.find_captions(transcript_date)
        draft = self.draft_recap(transcript_path, session_number, is_interlude, timeout_minutes,
                                 transcript_date=transcript_date,
                                 captions_path=captions_path,
                                 save_prompt=False)
        if draft is not None:
            recap_text, problems, details = draft
            recap_path.write_text(recap_text, encoding="utf-8")
            record = details.pop("check_record", None)
            if record:
                (out_dir / f"{stem}.{label}.check.md").write_text(record, encoding="utf-8")
            # Kept so the writer and the checker can be judged separately.
            unchecked = details.pop("unchecked_draft", None)
            if unchecked:
                (out_dir / f"{stem}.{label}.unchecked.md").write_text(unchecked, encoding="utf-8")
            # The quotation check costs nothing, so every draft gets one,
            # checked or not: it is how one setup is compared with another.
            try:
                findings = self.check_quotes(recap_text, transcript_path, captions_path, stem)
                meta["quotes"] = quote_check.summarize(findings)
                meta["quote_problems"] = quote_check.format_findings(findings, only_problems=True)
            except Exception as e:
                meta["quotes"] = {"error": f"{type(e).__name__}: {e}"}
            meta.update(details)
            meta.update({"ok": not problems, "problems": problems, "recap_chars": len(recap_text)})
            print(f"  Draft written to {recap_path}")
            for problem in problems:
                print(f"    - failed validation: {problem}")
            if memory:
                meta["memory"] = self.dry_run_memory(session_number, is_interlude, out_dir, label,
                                                     recap_path=recap_path)
        meta["usage"] = self.usage[calls_before:]
        meta["estimated_cost_usd"] = self.usage_cost(meta["usage"])
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(f"  Run details written to {meta_path}")
        return recap_path if draft is not None else None

    # ------------------------------------------------------------------ #
    #  Orchestration                                                       #
    # ------------------------------------------------------------------ #

    def run_automation(self, session_number=None, is_interlude=False,
                       skip_cleaning=False, invoke_api=True, timeout_minutes=10):
        """Run the full automation workflow."""
        print("=" * 60)
        print("Session Automation Workflow")
        print("=" * 60)

        srt_file = None
        if not skip_cleaning:
            print("\n[Step 1/3] Finding and cleaning transcript...")
            srt_file = self.find_latest_srt()
            if not srt_file:
                print("\nNothing to generate: no new .srt transcript is waiting.")
                print("  Drop one in transcripts_raw/ to create a recap, or pass "
                      "--no-clean to regenerate from the existing cleaned transcript.")
                return NOTHING_TO_DO
            if not self.run_transcript_cleaner(srt_file):
                return False
        else:
            print("\n[Step 1/3] Skipping transcript cleaning...")

        print("\n[Step 2/3] Finding latest transcript...")
        latest_transcript = self.find_latest_transcript()
        if not latest_transcript:
            return False
        print(f"  Found transcript: {latest_transcript.name}")

        transcript_date = self.date_from_transcript(latest_transcript)

        if session_number is None:
            session_number = self.get_next_session_number(is_interlude)

        print(f"\n[Step 3/3] Creating {'interlude' if is_interlude else 'session'} {session_number}...")

        # Create template file, carrying over any podcast link already on the
        # page so a regeneration does not drop one a human pasted in.
        preset_filename = f"{'interlude' if is_interlude else 'session'}-{session_number}.md"
        podcast_link = self.read_existing_podcast_link(preset_filename)
        filename, template = self.create_session_template(
            session_number, is_interlude, transcript_date, podcast_link=podcast_link)
        session_path = self.sessions_dir / filename
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        session_path.write_text(template, encoding="utf-8")

        if invoke_api:
            # The captions just cleaned, or the ones kept from this session's
            # first run when regenerating with --no-clean.
            captions = srt_file if srt_file and srt_file.exists() else self.find_captions(transcript_date)
            success = self.generate_recap(latest_transcript, session_number, is_interlude,
                                          timeout_minutes, transcript_date=transcript_date,
                                          podcast_link=podcast_link, captions_path=captions)
            if success and srt_file and srt_file.exists():
                self.archive_captions(srt_file, transcript_date)
            if success:
                self.run_stats_extractor(transcript_date)
            return success
        else:
            # Just save the prompt without calling API.
            transcript_content = self._load_file(latest_transcript)
            user_prompt = self.build_generation_prompt(transcript_content, session_number, is_interlude, dry_run=True)
            persona_ctx = self.resolve_publication_context(session_number, is_interlude)
            if persona_ctx:
                print(f"  Publication beat: {persona_ctx['beat_id']} — author: {persona_ctx['author_name']}")
            system_prompt = self.build_system_prompt(exclude_filename=filename, persona_ctx=persona_ctx)
            prompt_file = self.project_root / "scripts" / "last_claude_prompt.txt"
            prompt_file.write_text(f"SYSTEM:\n{system_prompt}\n\nUSER:\n{user_prompt}", encoding="utf-8")
            print(f"\n  Prompt saved to {prompt_file}")
            print("  Skipping API call (use without --no-generate to auto-generate)")
            self.run_stats_extractor(transcript_date, include_llm=False)
            return True


def main():
    parser = argparse.ArgumentParser(
        description="Automate D&D session note creation from transcripts"
    )
    parser.add_argument("--session-number", type=int, help="Session number (default: auto-detect)")
    parser.add_argument("--interlude", action="store_true", help="Create an interlude instead")
    parser.add_argument("--no-clean", action="store_true", help="Skip transcript cleaning")
    parser.add_argument("--no-generate", action="store_true", help="Don't call API (just save prompt)")
    parser.add_argument("--timeout", type=int, default=10, help="API timeout in minutes (default: 10)")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Regenerate --session-number into --out-dir and change nothing else: the "
             "published recap, campaign memory, wiki, stats and queue are left alone."
    )
    parser.add_argument("--transcript-date", metavar="YYYY-MM-DD",
                        help="(dry run) session date; default: the published recap's date")
    parser.add_argument("--out-dir", help="(dry run) where the draft goes (default: dry-runs/)")
    parser.add_argument("--label", default="dry-run",
                        help="(dry run) name for this attempt, used in the output filenames")
    parser.add_argument(
        "--context-root", metavar="DIR",
        help="Read the campaign context for the prompt (knowledge base, running memory, "
             "recent recaps, wiki, publication arc) from another checkout of this "
             "repository, e.g. one from before the session was first written."
    )
    parser.add_argument("--model", help=f"Recap model (default: {GENERATION_MODEL})")
    parser.add_argument("--no-check", action="store_true",
                        help="Skip the checking pass that corrects the draft against the transcript")
    parser.add_argument("--check-model", help=f"Model for the checking pass (default: {CHECK_MODEL})")
    turns = parser.add_mutually_exclusive_group()
    turns.add_argument("--turns", dest="turns", action="store_true", default=None,
                       help="Rebuild speaker turns from the captions for the recap model")
    turns.add_argument("--no-turns", dest="turns", action="store_false",
                       help="Give the recap model the published transcript as it is")
    parser.add_argument(
        "--local", action="store_true",
        help="Route model calls through the local `claude` CLI (billed against your "
             "Claude subscription) instead of the metered Anthropic API. For local runs "
             "only — the GitHub Actions workflow always uses the direct API."
    )
    args = parser.parse_args()

    script_dir = Path(__file__).parent
    project_root = script_dir.parent

    automation = SessionAutomation(project_root, use_local_cli=args.local,
                                   context_root=args.context_root)
    if args.model:
        automation.generation_model = args.model
    if args.turns is not None:
        automation.rebuild_speaker_turns = args.turns
    if args.no_check:
        automation.check_recap = False
    if args.check_model:
        automation.check_model = args.check_model

    if args.dry_run:
        if args.session_number is None:
            parser.error("--dry-run needs --session-number")
        written = automation.dry_run(
            args.session_number, is_interlude=args.interlude,
            transcript_date=args.transcript_date, out_dir=args.out_dir,
            label=args.label, timeout_minutes=args.timeout)
        sys.exit(0 if written else 1)

    result = automation.run_automation(
        session_number=args.session_number,
        is_interlude=args.interlude,
        skip_cleaning=args.no_clean,
        invoke_api=not args.no_generate,
        timeout_minutes=args.timeout,
    )
    # "Nothing to do" exits 0 so a re-run with no waiting transcript still lets
    # the workflow build and deploy; only real failures exit non-zero.
    if result == NOTHING_TO_DO:
        sys.exit(0)
    sys.exit(0 if result else 1)


if __name__ == "__main__":
    main()
