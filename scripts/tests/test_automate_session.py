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

    def call_model(model, system, messages, max_tokens=4096, timeout=None, **kwargs):
        automation.usage.append({"model": model, "stop_reason": "end_turn",
                                 "input_tokens": 100_000, "output_tokens": 20_000,
                                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
        if system == auto.recap_check.CHECK_SYSTEM:
            prompts["check_model"] = model
            prompts["check_user"] = messages[0]["content"]
            prompts["check_kwargs"] = kwargs
            return prompts.get("check_answer", '{"edits": [], "notes": []}')
        prompts["model"] = model
        prompts["system"] = system
        prompts["user"] = messages[0]["content"]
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
    automation.check_recap = False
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
    assert meta["check_model"] is None and meta["check"] is None
    assert meta["quotes"] == {"out_of_order": 0}
    assert "hits for twenty-two." in dry_run_project["user"]


def test_a_stamped_byline_is_kept_apart_from_the_line_under_it(automation, dry_run_project, monkeypatch):
    """The writer left the byline out and put an italic line of its own under
    the date. The generator stamps the byline in above that line, and Markdown
    would print the two as one paragraph."""
    automation.check_recap = False
    persona = {"author_name": "Vellum", "beat_id": "arrival", "byline": "Compiled by Vellum"}
    monkeypatch.setattr(automation, "resolve_publication_context", lambda *a, **k: persona)
    monkeypatch.setattr(automation, "_build_persona_section", lambda ctx: "")
    answer = automation._call_model
    monkeypatch.setattr(automation, "_call_model", lambda *a, **k: answer(*a, **k).replace(
        "***December 11, 2026***\n", "***December 11, 2026***\n*A line the writer added.*\n"))

    written = automation.dry_run(71, label="byline", out_dir=automation.project_root / "dry-runs")

    text = written.read_text(encoding="utf-8")
    assert ("***December 11, 2026***\n\n*Compiled by Vellum*\n\n*A line the writer added.*\n\n"
            "## Players Present") in text
    assert 'author: "Vellum"' in text


def test_a_dry_run_can_use_another_model_and_the_published_transcript(automation, dry_run_project):
    import json
    automation.generation_model = "claude-opus-5-5"
    automation.rebuild_speaker_turns = False
    automation.check_recap = False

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


# --------------------------------------------------------------------------- #
#  What the writer is told: accuracy rules and lessons, not the correction log #
# --------------------------------------------------------------------------- #

KB_WITH_LOG = """# Campaign Knowledge Base

## NPCs
| Name | Notes |
|---|---|
| Bru | never Brew |

## Session Correction Log

### Session 70 (corrected 2026-12-16)
- The recap said the bolt did 8 damage. It did 22.

**Pattern:** A number in the recap must be the number said at the table.

### Session 71 (corrected 2026-12-16)
- A quotation was credited to Ward. Taylor said it.

**Pattern:** Credit a quotation to the person who said it.

**Pattern:** A number in the recap must be the number said at the table.

## Open Questions
- Is it Rem or Rim?
"""


def test_the_writer_gets_the_lessons_of_the_correction_log_not_its_entries():
    text = auto.SessionAutomation.kb_for_prompt(KB_WITH_LOG)

    assert "| Bru | never Brew |" in text
    assert "## Lessons from Past Corrections" in text
    assert "- Credit a quotation to the person who said it." in text
    # Each lesson once, however many entries state it.
    assert text.count("A number in the recap must be the number said at the table.") == 1
    # The account of what an old recap got wrong is what misleads a writer.
    assert "the bolt did 8 damage" not in text and "Session Correction Log" not in text
    # Whatever follows the log is kept.
    assert "## Open Questions\n- Is it Rem or Rim?" in text


def test_a_knowledge_base_with_no_correction_log_is_passed_as_it_is():
    kb = "# KB\n\n## NPCs\n| Bru | never Brew |\n"
    assert auto.SessionAutomation.kb_for_prompt(kb) == kb


def test_a_correction_log_with_no_lessons_is_simply_dropped():
    kb = "# KB\n\n## Session Correction Log\n\n### Session 9\n- Something was wrong.\n"
    assert auto.SessionAutomation.kb_for_prompt(kb) == "# KB\n\n"


@pytest.fixture
def prompt_project(automation):
    data = automation.project_root / "data"
    data.mkdir()
    (data / "campaign-kb.md").write_text(KB_WITH_LOG, encoding="utf-8")
    (data / "campaign-state.md").write_text("# State\n", encoding="utf-8")
    return automation


def test_the_system_prompt_states_the_accuracy_rules(prompt_project):
    system = prompt_project.build_system_prompt()

    assert auto.recap_check.WRITING_RULES in system
    assert "## Lessons from Past Corrections" in system
    assert "the bolt did 8 damage" not in system
    # The old guideline that asked for rolls and damage is what produced
    # confident wrong numbers.
    assert "Capture combat mechanics" not in system


def test_the_earlier_prompt_is_still_available_for_comparison(prompt_project):
    prompt_project.tight_writing_rules = False
    system = prompt_project.build_system_prompt()

    assert "Capture combat mechanics (rolls, damage) when they add drama" in system
    assert auto.recap_check.WRITING_RULES not in system
    assert "the bolt did 8 damage" in system  # the whole knowledge base, log and all


def test_the_writer_is_told_how_to_read_the_transcript(automation):
    prompt = automation.build_generation_prompt("**Christopher Hooper:** Roll.\n", 71, False)
    assert auto.TRANSCRIPT_READING_NOTE in prompt

    automation.tight_writing_rules = False
    prompt = automation.build_generation_prompt("**Christopher Hooper:** Roll.\n", 71, False)
    assert auto.TRANSCRIPT_READING_NOTE not in prompt


# --------------------------------------------------------------------------- #
#  The checking pass                                                           #
# --------------------------------------------------------------------------- #

def _edit(find, replace, category="number", reason="The table said otherwise.",
          evidence="[00:00:08] Taylor Ramsey: hits for twenty-two."):
    import json
    return json.dumps({"edits": [{"find": find, "replace": replace, "category": category,
                                  "reason": reason, "evidence": evidence}], "notes": []})


def test_the_checker_reads_the_draft_and_whole_stamped_turns(automation, dry_run_project):
    automation.dry_run(71, label="checked", out_dir=automation.project_root / "out")

    assert dry_run_project["check_model"] == auto.CHECK_MODEL
    assert dry_run_project["check_kwargs"] == {
        "effort": auto.CHECK_EFFORT, "json_schema": auto.recap_check.EDITS_SCHEMA}
    asked = dry_run_project["check_user"]
    # Each turn carries its own time, so the checker can cite where it looked.
    assert "[00:00:04] **Taylor Ramsey:** He swings the halberd and hits for twenty-two." in asked
    assert "It went well." in asked


def test_the_checker_reads_whole_turns_even_when_the_writer_did_not(automation, dry_run_project):
    automation.rebuild_speaker_turns = False

    automation.dry_run(71, label="checked", out_dir=automation.project_root / "out")

    assert PUBLISHED in dry_run_project["user"]
    assert "He swings the halberd and hits for twenty-two." in dry_run_project["check_user"]


def test_the_checkers_corrections_are_applied_and_recorded(automation, dry_run_project):
    import json
    dry_run_project["check_answer"] = _edit("It went well.", "It went badly.")
    out = automation.project_root / "out"

    written = automation.dry_run(71, label="checked", out_dir=out)

    recap = written.read_text(encoding="utf-8")
    assert "It went badly." in recap and "It went well." not in recap
    meta = json.loads((out / "session-71.checked.json").read_text(encoding="utf-8"))
    assert meta["check_model"] == auto.CHECK_MODEL and meta["check_effort"] == auto.CHECK_EFFORT
    assert meta["check"] == {"ran": True, "error": "", "applied": 1, "could_not_apply": 0,
                             "repaired": False, "by_kind": {"number": 1},
                             "quotes_flagged_before": 0, "quotes_flagged_after": 0}
    # The record and the writer's own draft are files of their own.
    assert "check_record" not in meta and "unchecked_draft" not in meta
    assert "It went well." in (out / "session-71.checked.unchecked.md").read_text(encoding="utf-8")
    record = (out / "session-71.checked.check.md").read_text(encoding="utf-8")
    assert "**Was:** It went well." in record and "**Now:** It went badly." in record
    assert "hits for twenty-two." in record
    # Writer on Sonnet 5 ($0.40) and checker on Opus 5.5 (100k in, 20k out: $0.80).
    assert meta["estimated_cost_usd"] == pytest.approx(1.20)


def test_a_correction_cannot_touch_the_frontmatter_or_headings(automation, dry_run_project):
    import json
    dry_run_project["check_answer"] = _edit('title: "71: Meaty Chunks"', 'title: "71: Something Else"',
                                            category="other")
    out = automation.project_root / "out"

    written = automation.dry_run(71, label="checked", out_dir=out)

    assert 'title: "71: Meaty Chunks"' in written.read_text(encoding="utf-8")
    meta = json.loads((out / "session-71.checked.json").read_text(encoding="utf-8"))
    assert meta["check"]["applied"] == 0 and meta["check"]["could_not_apply"] == 1


@pytest.mark.parametrize("answer", ["not json at all", "RAISE"])
def test_a_checker_that_fails_never_costs_the_recap(automation, dry_run_project, monkeypatch, answer):
    import json
    stub = automation._call_model

    def call_model(model, system, messages, **kwargs):
        if system == auto.recap_check.CHECK_SYSTEM and answer == "RAISE":
            raise auto.EmptyResponseError("the checker declined")
        return stub(model, system, messages, **kwargs)

    dry_run_project["check_answer"] = answer
    monkeypatch.setattr(automation, "_call_model", call_model)
    out = automation.project_root / "out"

    written = automation.dry_run(71, label="checked", out_dir=out)

    assert "It went well." in written.read_text(encoding="utf-8")
    meta = json.loads((out / "session-71.checked.json").read_text(encoding="utf-8"))
    assert meta["ok"] is True
    assert meta["check"]["ran"] is False and meta["check"]["error"]
    assert "did not run" in (out / "session-71.checked.check.md").read_text(encoding="utf-8")


def test_the_guardrails_have_the_last_word_over_the_checker(automation, dry_run_project):
    # A checker that writes a retired spelling into the recap is repaired by
    # the same deterministic pass as the writer.
    kb = automation.project_root / "data" / "campaign-kb.md"
    kb.write_text("# KB\n\n## Known Transcription Errors\n\n| Transcript Says | Correct Form | Notes |\n"
                  "|---|---|---|\n| Brew | Bru | Character name |\n", encoding="utf-8")
    dry_run_project["check_answer"] = _edit("It went well.", "Brew said it went well.", category="attribution")

    written = automation.dry_run(71, label="checked", out_dir=automation.project_root / "out")

    recap = written.read_text(encoding="utf-8")
    assert "Bru said it went well." in recap and "Brew" not in recap


def test_a_published_recap_keeps_a_record_of_what_the_checker_changed(automation, monkeypatch, recap_harness,
                                                                      tmp_path):
    summary = tmp_path / "step-summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    def call_model(model, system, messages, **kwargs):
        if system == auto.recap_check.CHECK_SYSTEM:
            return _edit("It went well.", "It went badly.")
        return DRY_RUN_RECAP

    monkeypatch.setattr(automation, "_call_model", call_model)

    assert automation.generate_recap(recap_harness, 71, False, transcript_date="2026-11-20") is True

    assert "It went badly." in (automation.sessions_dir / "session-71.md").read_text(encoding="utf-8")
    record = (automation.project_root / "data" / "recap-checks" / "session-71.md").read_text(encoding="utf-8")
    assert record.startswith("# Checking pass: session-71")
    assert "**Now:** It went badly." in record
    # The same record is on the workflow run's summary page.
    assert "### Checking pass: session-71" in summary.read_text(encoding="utf-8")


def test_the_campaign_memory_is_updated_from_the_checked_recap(automation, monkeypatch, recap_harness):
    seen = {}

    def call_model(model, system, messages, **kwargs):
        if system == auto.recap_check.CHECK_SYSTEM:
            return _edit("It went well.", "It went badly.")
        return DRY_RUN_RECAP

    monkeypatch.setattr(automation, "_call_model", call_model)
    monkeypatch.setattr(automation, "update_campaign_state",
                        lambda number, recap, interlude: seen.setdefault("state", recap))
    monkeypatch.setattr(automation, "update_wiki_pages",
                        lambda number, recap, interlude: seen.setdefault("wiki", recap) and [])

    assert automation.generate_recap(recap_harness, 71, False, transcript_date="2026-11-20") is True

    assert "It went badly." in seen["state"] and "It went badly." in seen["wiki"]


def test_no_record_is_written_when_the_check_is_off(automation, monkeypatch, recap_harness):
    automation.check_recap = False
    monkeypatch.setattr(automation, "_call_model", lambda **kw: DRY_RUN_RECAP)

    assert automation.generate_recap(recap_harness, 71, False, transcript_date="2026-11-20") is True

    assert not (automation.project_root / "data" / "recap-checks").exists()


def test_main_can_turn_the_check_off_or_change_its_model(monkeypatch):
    seen = {}

    class StubAutomation:
        def __init__(self, *args, **kwargs):
            self.check_recap = True
            self.check_model = auto.CHECK_MODEL
            self.generation_model = None
            self.rebuild_speaker_turns = None

        def dry_run(self, session_number, **kwargs):
            seen["settings"] = (self.check_recap, self.check_model)
            return Path("draft.md")

    monkeypatch.setattr(auto, "SessionAutomation", StubAutomation)
    for flags, expected in ((["--no-check"], (False, auto.CHECK_MODEL)),
                            (["--check-model", "claude-sonnet-5-5"], (True, "claude-sonnet-5-5"))):
        monkeypatch.setattr(sys, "argv", ["automate_session.py", "--dry-run", "--session-number", "70"] + flags)
        with pytest.raises(SystemExit):
            auto.main()
        assert seen["settings"] == expected


# --------------------------------------------------------------------------- #
#  The API call                                                                #
# --------------------------------------------------------------------------- #

class _Block:
    def __init__(self, type_, text=""):
        self.type, self.text = type_, text


class _Message:
    def __init__(self, text="ok", stop_reason="end_turn"):
        self.content = [_Block("thinking"), _Block("text", text)] if text else []
        self.stop_reason = stop_reason
        self.usage = type("Usage", (), {"input_tokens": 10, "output_tokens": 5,
                                        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})()


class _Stream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class _Endpoint:
    def __init__(self, name, calls, message):
        self.name, self.calls, self.message = name, calls, message

    def stream(self, **kwargs):
        self.calls.append((self.name, kwargs))
        return _Stream(self.message)


class _Client:
    def __init__(self, message=None):
        self.calls = []
        message = message or _Message()
        self.messages = _Endpoint("messages", self.calls, message)
        self.beta = type("Beta", (), {})()
        self.beta.messages = _Endpoint("beta.messages", self.calls, message)


def test_the_writer_call_is_a_plain_streamed_request(automation):
    automation.client = _Client()

    text = automation._call_api("claude-sonnet-5", "SYSTEM", [{"role": "user", "content": "hi"}],
                                max_tokens=100)

    assert text == "ok"
    (endpoint, kwargs), = automation.client.calls
    assert endpoint == "messages"
    assert kwargs == {"model": "claude-sonnet-5", "max_tokens": 100, "system": "SYSTEM",
                      "messages": [{"role": "user", "content": "hi"}]}


def test_the_checker_call_sets_effort_a_schema_and_the_refusal_fallback(automation):
    automation.client = _Client()
    schema = {"type": "object"}

    automation._call_api("claude-opus-5-5", "SYSTEM", [{"role": "user", "content": "hi"}],
                         effort="high", json_schema=schema, timeout=30)

    (endpoint, kwargs), = automation.client.calls
    assert endpoint == "beta.messages"
    assert kwargs["output_config"] == {"effort": "high",
                                       "format": {"type": "json_schema", "schema": schema}}
    assert kwargs["betas"] == [auto.REFUSAL_FALLBACK_BETA] and kwargs["fallbacks"] == "default"
    assert kwargs["timeout"] == 30
    # These models reject sampling settings and a fixed thinking budget.
    assert not {"temperature", "top_p", "top_k", "thinking"} & set(kwargs)


def test_a_declined_request_is_an_error_not_an_empty_recap(automation):
    automation.client = _Client(_Message(text="", stop_reason="refusal"))

    with pytest.raises(auto.EmptyResponseError, match="declined"):
        automation._call_api("claude-opus-5-5", "SYSTEM", [{"role": "user", "content": "hi"}])
    # The call is still counted: a declined request can be billed.
    assert automation.usage[-1]["stop_reason"] == "refusal"


def test_the_local_cli_is_not_given_api_only_settings(automation, monkeypatch):
    automation.use_local_cli = True
    seen = {}
    monkeypatch.setattr(automation, "_call_cli",
                        lambda model, system, messages, timeout=None: seen.setdefault("args", (model, timeout)) and "ok")

    assert automation._call_model("claude-opus-5-5", "S", [], effort="high", json_schema={"type": "object"},
                                  timeout=5) == "ok"
    assert seen["args"] == ("claude-opus-5-5", 5)


# --------------------------------------------------------------------------- #
#  A recap wrapped in a code fence                                             #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("wrapped", [
    "```markdown\n---\ntitle: x\n---\n\nBody.\n```",
    "```markdown\n---\ntitle: x\n---\n\nBody.\n```\n",
    "```\n---\ntitle: x\n---\n\nBody.\n```",
    # Opened and never closed: one draft in eight of the first dry runs.
    "```markdown\n---\ntitle: x\n---\n\nBody.\n",
    "\n```markdown\n---\ntitle: x\n---\n\nBody.",
])
def test_a_code_fence_around_the_recap_is_removed(wrapped):
    assert auto.SessionAutomation._strip_code_fence(wrapped) == "---\ntitle: x\n---\n\nBody.\n"


def test_a_recap_with_no_fence_is_left_alone():
    recap = "---\ntitle: x\n---\n\nBody with a block:\n\n```\ncode\n```\n"
    assert auto.SessionAutomation._strip_code_fence(recap) == recap


# --------------------------------------------------------------------------- #
#  The campaign memory update                                                  #
# --------------------------------------------------------------------------- #

MEMORY_STATE = """# Campaign State

## Session Event Index

**Session 70** – Whammed in Moon Tear
H.I.D.E. arrives in Moon Tear.

## Active Plot Threads

### 1. The Stolen Sun
**Status:** Held in Scarlet's Secret Chest (Session 63)

## Character Status

## Key Callbacks & Unresolved Hooks
"""
MEMORY_KB = """# KB

## NPCs
| Name | Notes |
|------|-------|
| Ketus | healer |

## Session Correction Log

### Session 70
- Fixed: the bolt did 22, not 8.

**Pattern:** A number in the recap must be the number said at the table.
"""
MEMORY_RECAP = ("## Plot Events\nRava and Ketus met the party. " + "The party pressed on. " * 900
                + "At the very end, the Elder waved goodbye.\n")


def _memory_answer(**changes):
    import json
    return json.dumps({
        "title": "Spine Rip", "summary": "They closed the portal.",
        "plot_threads": ["**Portal** – Closed."], "characters": [], "hooks": [],
        "status_changes": [{"thread": "1. The Stolen Sun", "status": "Traded away (Session 71)"}],
        "new_names": [{"name": "Rava", "kind": "npc", "what": "elven woman of Moon Tear"},
                      {"name": "Ketus", "kind": "npc", "what": "healer"},
                      {"name": "Thyra", "kind": "npc", "what": "not in this recap"}],
        **changes})


@pytest.fixture
def memory_project(automation, monkeypatch, tmp_path):
    data = automation.project_root / "data"
    data.mkdir()
    (data / "campaign-state.md").write_text(MEMORY_STATE, encoding="utf-8")
    (data / "campaign-kb.md").write_text(MEMORY_KB, encoding="utf-8")
    class Calls(list):
        """The calls made, and the answer the stand-in model gives."""
        answer = _memory_answer()

    calls = Calls()

    def call_model(**kwargs):
        calls.append(kwargs)
        return calls.answer

    monkeypatch.setattr(automation, "_call_model", call_model)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    return calls


def test_the_memory_model_reads_the_whole_recap_and_the_whole_memory(automation, memory_project):
    assert len(MEMORY_RECAP) > 12_000  # the old updater stopped reading here

    automation.update_campaign_state(71, MEMORY_RECAP)

    call, = memory_project
    assert call["model"] == auto.MEMORY_MODEL and call["effort"] == auto.MEMORY_EFFORT
    assert call["json_schema"] == auto.campaign_memory.UPDATE_SCHEMA
    assert call["system"] == auto.campaign_memory.SYSTEM
    # Thinking counts against the cap, so it has to be far above the answer's size.
    assert call["max_tokens"] >= 8000
    prompt = call["messages"][0]["content"]
    assert "At the very end, the Elder waved goodbye." in prompt
    assert "## Session Event Index" in prompt and "## Key Callbacks & Unresolved Hooks" in prompt
    # Names come from the Knowledge Base without the correction log's entries.
    assert "| Ketus | healer |" in prompt and "the bolt did 22, not 8" not in prompt


def test_the_update_is_filed_and_new_names_reach_the_knowledge_base(automation, memory_project, tmp_path):
    names = automation.update_campaign_state(71, MEMORY_RECAP)

    state = (automation.project_root / "data" / "campaign-state.md").read_text(encoding="utf-8")
    assert "**Session 71** – Spine Rip\nThey closed the portal." in state
    assert "#### Session 71 Updates\n- **Portal** – Closed." in state
    assert "**Status:** Traded away (Session 71)" in state
    # Rava is new. Ketus is already known, and Thyra is not in the recap.
    assert [n["name"] for n in names] == ["Rava"]
    kb = (automation.project_root / "data" / "campaign-kb.md").read_text(encoding="utf-8")
    assert "## Names Awaiting Confirmation" in kb
    assert "| Rava | NPC | Session 71 | elven woman of Moon Tear |" in kb
    assert "Thyra" not in kb
    assert "**Rava** (npc)" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_an_interlude_is_filed_under_its_own_name(automation, memory_project):
    automation.update_campaign_state(17, MEMORY_RECAP, is_interlude=True)
    state = (automation.project_root / "data" / "campaign-state.md").read_text(encoding="utf-8")
    assert "**Interlude 17** – Spine Rip" in state and "**Session 17**" not in state
    assert "Interlude 17" in memory_project[0]["messages"][0]["content"]


@pytest.mark.parametrize("answer", ["not json", '{"summary": ""}', "RAISE"])
def test_a_failed_memory_update_leaves_both_files_alone(automation, memory_project, monkeypatch, answer):
    if answer == "RAISE":
        def boom(**kwargs):
            raise auto.EmptyResponseError("declined")
        monkeypatch.setattr(automation, "_call_model", boom)
    else:
        memory_project.answer = answer

    assert automation.update_campaign_state(71, MEMORY_RECAP) is None

    data = automation.project_root / "data"
    assert (data / "campaign-state.md").read_text(encoding="utf-8") == MEMORY_STATE
    assert (data / "campaign-kb.md").read_text(encoding="utf-8") == MEMORY_KB


def test_no_new_names_leaves_the_knowledge_base_untouched(automation, memory_project):
    memory_project.answer = _memory_answer(new_names=[])
    assert automation.update_campaign_state(71, MEMORY_RECAP) == []
    assert (automation.project_root / "data" / "campaign-kb.md").read_text(encoding="utf-8") == MEMORY_KB


def test_a_memory_dry_run_writes_its_update_and_changes_nothing(automation, memory_project):
    automation.sessions_dir.mkdir(parents=True)
    (automation.sessions_dir / "session-71.md").write_text(MEMORY_RECAP, encoding="utf-8")
    before = _snapshot(automation.project_root)

    info = automation.dry_run_memory(71, out_dir=automation.project_root / "out", label="memory")

    assert info["recap"] == "the published recap" and info["new_names"] == ["Rava"]
    assert info["entries"] == 1 and info["status_changes"] == 1
    after = _snapshot(automation.project_root)
    assert sorted(set(after) - set(before)) == ["out/session-71.memory.memory.md"]
    assert {k: after[k] for k in before} == before
    written = after["out/session-71.memory.memory.md"].decode("utf-8")
    assert "# Memory update: Session 71" in written and "- **Rava** (npc)" in written
    assert "1. The Stolen Sun: Traded away (Session 71)" in written


def test_a_memory_dry_run_with_no_recap_says_so(automation, memory_project):
    info = automation.dry_run_memory(99, out_dir=automation.project_root / "out")
    assert "no recap" in info["error"] and memory_project == []


def test_the_wiki_update_reads_the_whole_recap(automation, monkeypatch, tmp_path):
    npcs = automation.project_root / "docs" / "npcs"
    npcs.mkdir(parents=True)
    (npcs / "iro.md").write_text("---\ntitle: Iro\n---\n\n# Iro\n\n## Session History\n", encoding="utf-8")
    seen = {}

    def call_model(**kwargs):
        seen.update(kwargs)
        return '{"updates": {}, "new_entities": []}'

    monkeypatch.setattr(automation, "_call_model", call_model)
    recap = "## Plot Events\nIro fixed things. " + "The party pressed on. " * 900 + "Iro said goodbye at the very end.\n"

    automation.update_wiki_pages(64, recap)

    assert len(recap) > 14_000  # the old prompt stopped reading here
    assert "Iro said goodbye at the very end." in seen["messages"][0]["content"]
    assert seen["model"] == auto.MEMORY_MODEL and seen["max_tokens"] >= 8000
