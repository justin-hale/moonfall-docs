"""Unit tests for the session generator's "nothing to do" path.

Run with:  python -m pytest scripts/tests/ -q

The generator moves each .srt out once it has been processed, so an empty (or
absent) transcripts_raw/ is the normal resting state between sessions. These
tests pin the rule that this state is a no-op that exits 0 rather than a
failure — a re-run in that state used to abort the whole workflow before it
could build and deploy.
"""

import sys
from pathlib import Path

import pytest

# The generator imports the anthropic SDK at module scope and exits if it is
# missing; skip cleanly rather than blowing up collection when it is absent.
pytest.importorskip("anthropic")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import automate_session as auto  # noqa: E402


@pytest.fixture
def automation(tmp_path, monkeypatch):
    """A SessionAutomation rooted at an empty temp project."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    return auto.SessionAutomation(tmp_path)


# --------------------------------------------------------------------------- #
#  find_latest_srt                                                             #
# --------------------------------------------------------------------------- #

def test_find_latest_srt_missing_directory(automation):
    assert not automation.raw_dir.exists()
    assert automation.find_latest_srt() is None


def test_find_latest_srt_empty_directory(automation):
    automation.raw_dir.mkdir()
    assert automation.find_latest_srt() is None


def test_find_latest_srt_returns_newest(automation):
    automation.raw_dir.mkdir()
    older = automation.raw_dir / "DnD_2026-07-17.srt"
    newer = automation.raw_dir / "DnD_2026-07-24.srt"
    older.write_text("1\n", encoding="utf-8")
    newer.write_text("1\n", encoding="utf-8")
    import os
    os.utime(older, (1_000_000, 1_000_000))
    os.utime(newer, (2_000_000, 2_000_000))
    assert automation.find_latest_srt() == newer


# --------------------------------------------------------------------------- #
#  run_automation with no transcript waiting                                   #
# --------------------------------------------------------------------------- #

def test_run_automation_with_no_srt_is_a_no_op(automation, monkeypatch):
    """No SRT waiting must not look like a failure, and must not call the API."""
    def fail(*args, **kwargs):
        raise AssertionError("generation must not run without a transcript")

    monkeypatch.setattr(automation, "generate_recap", fail)
    monkeypatch.setattr(automation, "run_transcript_cleaner", fail)

    assert automation.run_automation() == auto.NOTHING_TO_DO


def test_nothing_to_do_is_distinct_from_failure():
    assert auto.NOTHING_TO_DO is not False
    assert auto.NOTHING_TO_DO != False  # noqa: E712 — the sentinel must not compare equal to a failure


# --------------------------------------------------------------------------- #
#  Exit codes                                                                  #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("result,expected_code", [
    (auto.NOTHING_TO_DO, 0),
    (True, 0),
    (False, 1),
])
def test_main_exit_code(monkeypatch, result, expected_code):
    class StubAutomation:
        def __init__(self, *args, **kwargs):
            pass

        def run_automation(self, **kwargs):
            return result

    monkeypatch.setattr(auto, "SessionAutomation", StubAutomation)
    monkeypatch.setattr(sys, "argv", ["automate_session.py"])

    with pytest.raises(SystemExit) as excinfo:
        auto.main()
    assert excinfo.value.code == expected_code


# --------------------------------------------------------------------------- #
#  Generation guardrails                                                       #
# --------------------------------------------------------------------------- #

GOOD_RECAP = '''---
title: "59: The Hairy Monkey Gambit"
date: 2026-08-28
description: "A description."
summary: "A summary."
podcastlink: "https://creators.spotify.com/pod/show/topher-hooper/episodes/invented"
---

***August 28, 2026***

## Players Present
- **Taylor Ramsey** as Silas Fairbanks

## Plot Events

### Into the Furnace Factory
''' + "Narrative filler. " * 40


def test_date_from_transcript_uses_the_filename(automation):
    assert automation.date_from_transcript(Path("docs/transcripts/2026-08-14.md")) == "2026-08-14"


def test_date_from_transcript_falls_back_to_today(automation):
    import datetime
    assert (automation.date_from_transcript(Path("docs/transcripts/notes.md"))
            == datetime.datetime.now().strftime("%Y-%m-%d"))


def test_read_existing_podcast_link_when_there_is_no_page(automation):
    assert automation.read_existing_podcast_link("session-99.md") == ""


def test_read_existing_podcast_link_round_trips_through_the_template(automation):
    """Regenerating an older recap must not destroy the episode URL it carries."""
    automation.sessions_dir.mkdir(parents=True)
    (automation.sessions_dir / "session-59.md").write_text(
        '---\ntitle: "59: x"\npodcastlink: "https://example.com/e59"\n---\n', encoding="utf-8")

    link = automation.read_existing_podcast_link("session-59.md")
    assert link == "https://example.com/e59"

    _, template = automation.create_session_template(59, False, "2026-08-14", podcast_link=link)
    assert 'podcastlink: "https://example.com/e59"' in template


def test_guardrails_repair_the_date_and_strip_the_podcast_link(automation):
    (automation.project_root / "data").mkdir()
    (automation.project_root / "data" / "campaign-kb.md").write_text("# empty\n", encoding="utf-8")

    fixed, problems = automation._apply_generation_guardrails(GOOD_RECAP, "2026-08-14", "")

    assert problems == []
    assert "date: 2026-08-14" in fixed
    assert "***August 14, 2026***" in fixed
    assert "podcastlink" not in fixed


def test_new_session_template_has_no_podcast_link(automation):
    _, template = automation.create_session_template(60, False, "2026-08-21")
    assert "podcastlink" not in template


def test_guardrails_reject_a_recap_with_no_players_present(automation):
    _, problems = automation._apply_generation_guardrails(
        GOOD_RECAP.replace("## Players Present", "## Setting"), "2026-08-14", "")
    assert any("Players Present" in p for p in problems)


def test_guardrails_exempt_interludes_from_the_section_rules(automation):
    _, problems = automation._apply_generation_guardrails(
        GOOD_RECAP.replace("## Players Present", "## Session Overview")
                  .replace("## Plot Events", "## The Oracle's Quest"),
        "2026-08-14", "", is_interlude=True)
    assert problems == []


# --------------------------------------------------------------------------- #
#  update_wiki_pages                                                           #
# --------------------------------------------------------------------------- #

def test_update_wiki_pages_writes_history_and_reports_new_entities(automation, monkeypatch, tmp_path):
    npcs = automation.project_root / "docs" / "npcs"
    npcs.mkdir(parents=True)
    (npcs / "iro.md").write_text("---\ntitle: Iro\n---\n\n# Iro\n", encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(automation, "_call_model", lambda **kw: (
        '{"updates": {"npcs/iro": "Iro repaired the van."},'
        ' "new_entities": [{"type": "npc", "name": "Toothy", "why": "runs the safehouse"}]}'))

    written = automation.update_wiki_pages(64, "## Plot Events\nIro fixed things.\n")

    assert written == ["npcs/iro"]
    assert "- **[Session 64](/sessions/session-64)** — Iro repaired the van." in (npcs / "iro.md").read_text()
    assert "**Toothy** (npc) — runs the safehouse" in summary.read_text()


def test_update_wiki_pages_survives_a_failed_call(automation, monkeypatch):
    npcs = automation.project_root / "docs" / "npcs"
    npcs.mkdir(parents=True)
    (npcs / "iro.md").write_text("---\ntitle: Iro\n---\n\n# Iro\n", encoding="utf-8")

    def boom(**kw):
        raise auto.EmptyResponseError("nothing")
    monkeypatch.setattr(automation, "_call_model", boom)

    assert automation.update_wiki_pages(64, "Iro fixed things.") == []
    assert "Session History" not in (npcs / "iro.md").read_text()


# --------------------------------------------------------------------------- #
#  Transcripts with unnamed speakers                                           #
# --------------------------------------------------------------------------- #

def test_generation_prompt_explains_unidentified_speakers(automation):
    transcript = "**Christopher Hooper:** Roll.\n\n**Unidentified Speaker:** Nineteen."
    prompt = automation.build_generation_prompt(transcript, 62, False)
    assert auto.UNIDENTIFIED_SPEAKER_NOTE in prompt


def test_generation_prompt_omits_the_note_when_every_speaker_is_named(automation):
    transcript = "**Christopher Hooper:** Roll.\n\n**Ali Leonard:** Nineteen."
    prompt = automation.build_generation_prompt(transcript, 62, False)
    assert auto.UNIDENTIFIED_SPEAKER_NOTE not in prompt


# --------------------------------------------------------------------------- #
#  Recaps are written from the full transcript                                 #
# --------------------------------------------------------------------------- #

def _no_summaries(*a, **kw):
    raise AssertionError("summarised a transcript that should have been sent whole")


def test_a_session_sized_transcript_is_sent_whole(automation, monkeypatch):
    # The largest transcript on record is ~290k chars; it used to be cut into
    # Haiku summaries at 60k, so every recap was written second-hand.
    monkeypatch.setattr(automation, "_summarize_long_transcript", _no_summaries)
    transcript = "**Christopher Hooper:** Roll for it, Bru.\n" * 7_000  # ~290k chars
    prompt = automation.build_generation_prompt(transcript, 70, False)
    assert "TRANSCRIPT CONTENT:" in prompt
    assert transcript in prompt


def test_an_oversized_transcript_is_still_summarised(automation, monkeypatch):
    monkeypatch.setattr(automation, "_summarize_long_transcript", lambda t: "- bullet")
    prompt = automation.build_generation_prompt("x" * (auto.MAX_DIRECT_CHARS + 1), 70, False)
    assert "TRANSCRIPT SUMMARY" in prompt
    assert "- bullet" in prompt


def test_force_summary_summarises_a_small_transcript(automation, monkeypatch):
    monkeypatch.setattr(automation, "_summarize_long_transcript", lambda t: "- bullet")
    prompt = automation.build_generation_prompt("short", 70, False, force_summary=True)
    assert "TRANSCRIPT SUMMARY" in prompt


def _api_error(cls, message):
    """An SDK error instance without building an HTTP response, whose class
    lives in a different HTTP library depending on the SDK version."""
    error = cls.__new__(cls)
    Exception.__init__(error, message)
    return error


@pytest.fixture
def recap_harness(automation, monkeypatch):
    """generate_recap with everything but the model call stubbed out."""
    (automation.project_root / "scripts").mkdir()
    automation.sessions_dir.mkdir(parents=True)
    transcript = automation.project_root / "2026-11-20.md"
    transcript.write_text("**Christopher Hooper:** Roll.\n", encoding="utf-8")
    monkeypatch.setattr(automation, "resolve_publication_context", lambda *a, **kw: None)
    monkeypatch.setattr(automation, "build_system_prompt", lambda **kw: "SYSTEM")
    monkeypatch.setattr(automation, "_apply_generation_guardrails",
                        lambda text, *a, **kw: (text, []))
    monkeypatch.setattr(automation, "update_campaign_state", lambda *a: None)
    monkeypatch.setattr(automation, "update_wiki_pages", lambda *a: [])
    monkeypatch.setattr(automation, "_summarize_long_transcript", lambda t: "- bullet")
    return transcript


def test_a_refused_full_transcript_falls_back_to_summaries(automation, monkeypatch, recap_harness):
    prompts = []

    def generate(system, user, timeout):
        prompts.append(user)
        if len(prompts) == 1:
            raise _api_error(auto.anthropic.RateLimitError, "input tokens per minute exceeded")
        return "recap"
    monkeypatch.setattr(automation, "_generate", generate)

    assert automation.generate_recap(recap_harness, 70, False) is True
    assert "TRANSCRIPT CONTENT:" in prompts[0]
    assert "TRANSCRIPT SUMMARY" in prompts[1]


def test_an_unrelated_bad_request_is_not_retried(automation, monkeypatch, recap_harness):
    calls = []

    def generate(system, user, timeout):
        calls.append(user)
        raise _api_error(auto.anthropic.BadRequestError, "max_tokens: invalid value")
    monkeypatch.setattr(automation, "_generate", generate)

    assert automation.generate_recap(recap_harness, 70, False) is False
    assert len(calls) == 1


def test_a_too_long_prompt_is_a_size_refusal():
    error = _api_error(auto.anthropic.BadRequestError, "prompt is too long: 210000 tokens > 200000 maximum")
    assert auto.SessionAutomation._is_size_refusal(error)


# --------------------------------------------------------------------------- #
#  Which recaps are "recent"                                                   #
# --------------------------------------------------------------------------- #

def _recap(directory, name, date, mtime):
    import os
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f'---\ntitle: "x"\ndate: {date}\n---\n\nbody of {name}\n', encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def test_recent_sessions_are_the_latest_by_date_not_by_file_time(automation):
    # A fresh checkout gives every file the same time; here it is even wrong.
    d = automation.sessions_dir
    _recap(d, "session-9.md", "2025-03-07", mtime=9_000_000)
    _recap(d, "session-69.md", "2026-11-20", mtime=1_000_000)
    _recap(d, "session-70.md", "2026-12-04", mtime=1_000_000)
    _recap(d, "interlude-16.md", "2026-11-27", mtime=1_000_000)
    _recap(d, "session-71.md", "2026-12-11", mtime=1_000_000)

    recent = automation.get_recent_sessions(3, exclude_filename="session-71.md")
    assert [p.name for p in recent] == ["session-70.md", "interlude-16.md", "session-69.md"]


def test_a_recap_without_a_date_ranks_below_dated_ones(automation):
    d = automation.sessions_dir
    _recap(d, "session-70.md", "2026-12-04", mtime=1)
    (d / "session-99.md").write_text("no frontmatter here\n", encoding="utf-8")
    assert [p.name for p in automation.get_recent_sessions(2)] == ["session-70.md", "session-99.md"]


# --------------------------------------------------------------------------- #
#  What the recap model reads                                                  #
# --------------------------------------------------------------------------- #

# Two people talking over each other, as Meet's caption track records it.
CAPTION_SRT = (
    "1\n00:00:04,000 --> 00:00:08,000\n"
    "(Taylor Ramsey)\nHe swings the halberd and\n-\n\n(Luke Neverisky)\nWait, do I\n\n"
    "2\n00:00:08,000 --> 00:00:12,000\n"
    "(Taylor Ramsey)\nhits for twenty-two.\n-\n\n(Luke Neverisky)\nget advantage?\n\n"
)
# The same exchange as scripts/meet_transcript.py writes it from Meet's
# Transcript document: one whole utterance per cue.
DOCUMENT_SRT = (
    "1\n00:00:04,000 --> 00:00:08,000\n(Taylor Ramsey)\nHe swings the halberd and hits for twenty-two.\n\n"
    "2\n00:00:08,000 --> 00:00:12,000\n(Luke Neverisky)\nWait, do I get advantage?\n\n"
)
PUBLISHED = (
    "**Taylor Ramsey:** He swings the halberd and\n\n**Luke Neverisky:** Wait, do I\n\n"
    "**Taylor Ramsey:** hits for twenty-two.\n\n**Luke Neverisky:** get advantage?\n"
)


@pytest.fixture
def transcript_files(automation):
    automation.transcripts_dir.mkdir(parents=True)
    automation.captions_dir.mkdir(parents=True)
    transcript = automation.transcripts_dir / "2026-12-11.md"
    transcript.write_text(PUBLISHED, encoding="utf-8")
    captions = automation.captions_dir / "2026-12-11.srt"
    captions.write_text(CAPTION_SRT, encoding="utf-8")
    return transcript, captions


def test_the_model_reads_whole_turns_when_there_is_a_caption_track(automation, transcript_files):
    transcript, captions = transcript_files
    text, source = automation.load_recap_source(transcript, captions)
    assert "**Taylor Ramsey:** He swings the halberd and hits for twenty-two." in text
    assert "**Luke Neverisky:** Wait, do I get advantage?" in text
    assert "4 caption fragments -> 2 turns" in source


def test_the_published_transcript_is_used_when_turns_cannot_be_rebuilt(automation, transcript_files):
    transcript, captions = transcript_files

    text, source = automation.load_recap_source(transcript, None)
    assert text == PUBLISHED and "no caption file" in source

    captions.write_text(DOCUMENT_SRT, encoding="utf-8")
    text, source = automation.load_recap_source(transcript, captions)
    assert text == PUBLISHED and "not a caption track" in source

    captions.write_text(CAPTION_SRT, encoding="utf-8")
    automation.rebuild_speaker_turns = False
    text, source = automation.load_recap_source(transcript, captions)
    assert text == PUBLISHED and "rebuild is off" in source


def test_a_failed_rebuild_never_costs_the_recap(automation, transcript_files, monkeypatch):
    transcript, captions = transcript_files

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected caption format")
    monkeypatch.setattr(auto.speaker_turns, "turns_from_srt", boom)

    text, source = automation.load_recap_source(transcript, captions)
    assert text == PUBLISHED and "rebuild failed" in source


def test_find_captions_goes_by_session_date(automation, transcript_files):
    _, captions = transcript_files
    assert automation.find_captions("2026-12-11") == captions
    assert automation.find_captions("2026-12-04") is None


# --------------------------------------------------------------------------- #
#  The captions are kept after a run                                           #
# --------------------------------------------------------------------------- #

def test_a_processed_caption_file_is_kept_and_leaves_the_queue(automation, monkeypatch):
    automation.raw_dir.mkdir()
    srt = automation.raw_dir / "DnD_2026-12-11.srt"
    srt.write_text(CAPTION_SRT, encoding="utf-8")
    automation.transcripts_dir.mkdir(parents=True)
    transcript = automation.transcripts_dir / "2026-12-11.md"
    seen = {}

    def clean(srt_file):
        transcript.write_text(PUBLISHED, encoding="utf-8")
        return True

    def generate(transcript_path, number, is_interlude, timeout, **kwargs):
        seen["captions"] = kwargs["captions_path"]
        return True

    monkeypatch.setattr(automation, "run_transcript_cleaner", clean)
    monkeypatch.setattr(automation, "generate_recap", generate)
    monkeypatch.setattr(automation, "run_stats_extractor", lambda *a, **kw: None)

    assert automation.run_automation(session_number=71) is True
    # The recap was written from the captions still in the queue...
    assert seen["captions"] == srt
    # ...which were then kept, and no longer wait to be processed.
    assert not srt.exists()
    assert (automation.captions_dir / "2026-12-11.srt").read_text(encoding="utf-8") == CAPTION_SRT
    assert automation.find_latest_srt() is None


def test_a_failed_run_leaves_the_captions_queued(automation, monkeypatch):
    automation.raw_dir.mkdir()
    srt = automation.raw_dir / "DnD_2026-12-11.srt"
    srt.write_text(CAPTION_SRT, encoding="utf-8")
    automation.transcripts_dir.mkdir(parents=True)

    def clean(srt_file):
        (automation.transcripts_dir / "2026-12-11.md").write_text(PUBLISHED, encoding="utf-8")
        return True

    monkeypatch.setattr(automation, "run_transcript_cleaner", clean)
    monkeypatch.setattr(automation, "generate_recap", lambda *a, **kw: False)

    assert automation.run_automation(session_number=71) is False
    assert srt.exists()
    assert not automation.captions_dir.exists()


def test_captions_that_cannot_be_kept_still_leave_the_queue(automation, monkeypatch):
    automation.raw_dir.mkdir()
    srt = automation.raw_dir / "DnD_2026-12-11.srt"
    srt.write_text(CAPTION_SRT, encoding="utf-8")

    def refuse(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(auto.shutil, "move", refuse)

    assert automation.archive_captions(srt, "2026-12-11") is None
    assert not srt.exists()


# --------------------------------------------------------------------------- #
#  Dry run                                                                     #
# --------------------------------------------------------------------------- #

DRY_RUN_RECAP = '''---
title: "71: Meaty Chunks"
date: 2026-12-11
description: "A fight."
summary: "A fight."
---

***December 11, 2026***

## Players Present
- **Luke** as **Shade** — Fighter

## Plot Events
### The Fight
It went well.

''' + ("The party pressed on through the woods, one careful step at a time. " * 12) + '''

---
'''


@pytest.fixture
def dry_run_project(automation, transcript_files, monkeypatch):
    """A project with one published session and a model that answers at once."""
    root = automation.project_root
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "campaign-kb.md").write_text("# KB\ncurrent knowledge base\n", encoding="utf-8")
    (root / "data" / "campaign-state.md").write_text("# State\ncurrent memory\n", encoding="utf-8")
    automation.sessions_dir.mkdir(parents=True)
    (automation.sessions_dir / "session-71.md").write_text(
        DRY_RUN_RECAP.replace("It went well.", "The published account."), encoding="utf-8")
    prompts = {}

    def call_model(model, system, messages, max_tokens=4096, timeout=None):
        prompts["model"] = model
        prompts["system"] = system
        prompts["user"] = messages[0]["content"]
        automation.usage.append({"model": model, "stop_reason": "end_turn",
                                 "input_tokens": 100_000, "output_tokens": 20_000,
                                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
        return DRY_RUN_RECAP

    def must_not_run(*args, **kwargs):
        raise AssertionError("a dry run must not update anything")

    monkeypatch.setattr(automation, "_call_model", call_model)
    monkeypatch.setattr(automation, "update_campaign_state", must_not_run)
    monkeypatch.setattr(automation, "update_wiki_pages", must_not_run)
    monkeypatch.setattr(automation, "run_stats_extractor", must_not_run)
    monkeypatch.setattr(automation, "archive_captions", must_not_run)
    return prompts


def _snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_a_dry_run_writes_a_draft_and_changes_nothing_else(automation, dry_run_project):
    import json
    root = automation.project_root
    before = _snapshot(root)

    written = automation.dry_run(71, label="turns", out_dir=root / "dry-runs")

    assert written == root / "dry-runs" / "session-71.turns.md"
    assert "It went well." in written.read_text(encoding="utf-8")
    after = _snapshot(root)
    added = sorted(set(after) - set(before))
    assert added == ["dry-runs/session-71.turns.json", "dry-runs/session-71.turns.md"]
    assert {k: after[k] for k in before} == before

    meta = json.loads((root / "dry-runs" / "session-71.turns.json").read_text(encoding="utf-8"))
    assert meta["ok"] is True and meta["problems"] == []
    assert meta["transcript_date"] == "2026-12-11"
    assert meta["generation_model"] == auto.GENERATION_MODEL
    assert "4 caption fragments -> 2 turns" in meta["source"]
    # 100k in and 20k out on Sonnet 5 at $2 / $10 per million tokens.
    assert meta["estimated_cost_usd"] == pytest.approx(0.40)
    assert "hits for twenty-two." in dry_run_project["user"]


def test_a_dry_run_can_use_another_model_and_the_published_transcript(automation, dry_run_project):
    import json
    automation.generation_model = "claude-opus-5-5"
    automation.rebuild_speaker_turns = False

    automation.dry_run(71, label="opus", out_dir=automation.project_root / "out")

    assert dry_run_project["model"] == "claude-opus-5-5"
    assert PUBLISHED in dry_run_project["user"]
    meta = json.loads((automation.project_root / "out" / "session-71.opus.json").read_text(encoding="utf-8"))
    assert meta["rebuild_speaker_turns"] is False
    assert meta["estimated_cost_usd"] == pytest.approx(0.80)


def test_a_dry_run_reads_campaign_context_from_the_context_root(tmp_path, monkeypatch, transcript_files,
                                                                automation, dry_run_project):
    # The project as it stood before the session was written: an older
    # knowledge base and memory, and no recap for the session yet.
    past = tmp_path / "as-of"
    (past / "data").mkdir(parents=True)
    (past / "data" / "campaign-kb.md").write_text("# KB\nknowledge base as it was\n", encoding="utf-8")
    (past / "data" / "campaign-state.md").write_text("# State\nmemory as it was\n", encoding="utf-8")
    _recap(past / "docs" / "sessions", "session-70.md", "2026-12-04", mtime=1)
    automation.context_root = past

    assert automation.dry_run(71, label="as-of", out_dir=tmp_path / "out") is not None

    system = dry_run_project["system"]
    assert "knowledge base as it was" in system and "memory as it was" in system
    assert "current knowledge base" not in system and "current memory" not in system
    assert "body of session-70.md" in system
    assert "The published account." not in system


def test_a_dry_run_without_a_transcript_fails_cleanly(automation, dry_run_project):
    assert automation.dry_run(70, out_dir=automation.project_root / "out") is None
    assert not (automation.project_root / "out").exists()


def test_a_dry_run_reports_a_recap_that_fails_validation(automation, dry_run_project, monkeypatch):
    import json
    monkeypatch.setattr(automation, "_call_model", lambda **kw: "no frontmatter at all")

    written = automation.dry_run(71, label="bad", out_dir=automation.project_root / "out")

    assert written is not None  # kept so it can be read
    meta = json.loads((automation.project_root / "out" / "session-71.bad.json").read_text(encoding="utf-8"))
    assert meta["ok"] is False and meta["problems"]


def test_cost_is_unknown_for_a_model_with_no_listed_price(automation):
    automation.usage.append({"model": "some-future-model", "input_tokens": 1, "output_tokens": 1,
                             "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
    assert automation.usage_cost() is None


def test_main_runs_a_dry_run_and_nothing_else(monkeypatch):
    calls = {}

    class StubAutomation:
        def __init__(self, *args, **kwargs):
            calls["context_root"] = kwargs.get("context_root")
            self.generation_model = None
            self.rebuild_speaker_turns = None

        def run_automation(self, **kwargs):
            raise AssertionError("a dry run must not start the publishing workflow")

        def dry_run(self, session_number, **kwargs):
            calls["dry_run"] = (session_number, kwargs, self.generation_model, self.rebuild_speaker_turns)
            return Path("draft.md")

    monkeypatch.setattr(auto, "SessionAutomation", StubAutomation)
    monkeypatch.setattr(sys, "argv", [
        "automate_session.py", "--dry-run", "--session-number", "70", "--label", "baseline",
        "--no-turns", "--model", "claude-sonnet-5-5", "--context-root", "/tmp/as-of"])

    with pytest.raises(SystemExit) as excinfo:
        auto.main()
    assert excinfo.value.code == 0
    number, kwargs, model, turns = calls["dry_run"]
    assert (number, kwargs["label"], model, turns) == (70, "baseline", "claude-sonnet-5-5", False)
    assert calls["context_root"] == "/tmp/as-of"
