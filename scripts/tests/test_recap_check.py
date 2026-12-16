"""Unit tests for the checking pass.

Run with:  python -m pytest scripts/tests/ -q

A second model reads the draft against the transcript and returns exact
replacements; this code applies them. The tests pin the promises that makes
possible: nothing the checker did not flag changes, a correction that does
not match exactly once is never applied, the parts of a recap that are not
the checker's to change survive it, and a checker that fails costs nothing.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import quote_check  # noqa: E402
import recap_check as rc  # noqa: E402

DRAFT = """---
title: "70: Sheep Thrills"
date: 2026-12-04
description: "Tex lands five blows for 60 damage."
summary: "A fight."
author: "Vellum"
beat: "contested-masthead"
---

***December 4, 2026***
*Compiled by Vellum, Archival Construct of the Moonfall Chronicle*

## Players Present
- Christopher Hooper as Tex
- Luke Neverisky as Ward

## Plot Events

### The Farm
Tex's first blow did 23 damage and his second did 36. Ward's two hits did 60 between them.

> "It's our time to shine." — Ward

> *One admires the thoroughness, if not the seasoning. — P.A.*

The old man revealed that Billy, his missing son, was being compelled by magic.

## Notable Character Moments
- Ward's 60 damage carried the fight.

## Session MVP
Ward.
"""


def edit(find, replace, category="number", reason="wrong", evidence="[00:41:12] Tyram: so that's 23"):
    return {"find": find, "replace": replace, "category": category, "reason": reason, "evidence": evidence}


# --------------------------------------------------------------------------- #
#  Applying edits                                                              #
# --------------------------------------------------------------------------- #

def test_an_exact_replacement_changes_that_text_and_nothing_else():
    text, applied, rejected = rc.apply_edits(DRAFT, [
        edit("Tex's first blow did 23 damage and his second did 36.",
             "Tex's five blows did 11, 12, 13, 11 and 20: 67 in all."),
    ])
    assert rejected == []
    assert applied[0]["was"] == "Tex's first blow did 23 damage and his second did 36."
    assert "67 in all." in text
    # Everything else is byte for byte what the writer wrote.
    assert text.replace("Tex's five blows did 11, 12, 13, 11 and 20: 67 in all.",
                        "Tex's first blow did 23 damage and his second did 36.") == DRAFT


def test_a_replacement_that_does_not_match_exactly_once_is_not_applied():
    text, applied, rejected = rc.apply_edits(DRAFT, [
        edit("60", "36"),                                   # appears three times
        edit("Shade's blow did 18 damage.", "Shade's blow did 19 damage."),  # not there
        edit("Ward.", "Ward."),                             # changes nothing
        edit("   ", "x"),
    ])
    assert text == DRAFT and applied == []
    assert [r["problem"] for r in rejected] == [
        "find text occurs 3 times", "find text is not in the recap", "changes nothing", "empty find"]


def test_typographic_differences_in_the_find_text_are_forgiven():
    draft = DRAFT.replace('> "It\'s our time to shine." — Ward', '> “It’s our time to shine.” — Ward')
    text, applied, rejected = rc.apply_edits(draft, [
        # Straight quotes, a hyphen for the dash, and a reflowed line.
        edit('> "It\'s our time\n  to shine." - Ward', '> “It’s our time to shine.” — Tex', "quote"),
    ])
    assert rejected == [] and '> “It’s our time to shine.” — Tex' in text
    assert applied[0]["was"] == '> “It’s our time to shine.” — Ward'


def test_edits_apply_in_order_and_a_later_one_sees_the_earlier_ones():
    text, applied, rejected = rc.apply_edits(DRAFT, [
        edit("Ward's two hits did 60 between them.", "Ward's two hits did 24 and 12."),
        edit("- Ward's 60 damage carried the fight.", "- Ward's 36 damage opened the fight.", "consistency"),
        edit("Ward's two hits did 60 between them.", "again"),  # already gone
    ])
    assert len(applied) == 2 and "36 damage opened" in text
    assert rejected[0]["problem"] == "find text is not in the recap"


def test_a_removal_leaves_no_gap_behind():
    text, applied, _ = rc.apply_edits(DRAFT, [
        edit("The old man revealed that Billy, his missing son, was being compelled by magic.\n", "",
             "table-talk"),
    ])
    assert len(applied) == 1 and "Billy" not in text
    assert "\n\n\n" not in text
    assert "## Notable Character Moments" in text


def test_protected_parts_of_the_recap_cannot_be_edited():
    attempts = [
        edit('title: "70: Sheep Thrills"', 'title: "70: Better Title"', "other"),
        edit("date: 2026-12-04", "date: 2026-12-05", "other"),
        edit('author: "Vellum"', 'author: "Peregrine"', "other"),
        edit("***December 4, 2026***", "***December 5, 2026***", "other"),
        edit("## Players Present", "## Attendance", "other"),
        edit("### The Farm\n", "", "other"),
        edit("## Session MVP\nWard.", "", "other"),
        edit("---\ntitle:", "title:", "other"),
    ]
    text, applied, rejected = rc.apply_edits(DRAFT, attempts)
    assert text == DRAFT and applied == []
    assert all(r["problem"].startswith("would alter protected text") for r in rejected)


def test_the_byline_cannot_be_edited():
    for find, replace in (("Compiled by Vellum", "Compiled by Pemberton Ashgrove"),
                          ("*Compiled by Vellum, Archival Construct of the Moonfall Chronicle*\n", "")):
        text, applied, rejected = rc.apply_edits(DRAFT, [edit(find, replace, category="other")])
        assert text == DRAFT and not applied
        assert "byline" in rejected[0]["problem"]


def test_a_recap_with_no_date_line_can_still_be_corrected():
    draft = DRAFT.replace("***December 4, 2026***\n", "")
    text, applied, rejected = rc.apply_edits(draft, [edit("his second did 36", "his second did 37")])
    assert "his second did 37" in text and applied and not rejected


def test_a_scene_heading_that_states_something_false_may_be_reworded():
    text, applied, rejected = rc.apply_edits(DRAFT, [edit("### The Farm", "### The Farmhouse", "name")])
    assert rejected == [] and "### The Farmhouse" in text


def test_the_description_and_summary_may_be_corrected():
    text, applied, rejected = rc.apply_edits(DRAFT, [
        edit('description: "Tex lands five blows for 60 damage."',
             'description: "Tex lands five blows for 67 damage."', "consistency"),
    ])
    assert rejected == [] and 'description: "Tex lands five blows for 67 damage."' in text


def test_an_editorial_note_keeps_its_signature():
    kept, _, rejected_kept = rc.apply_edits(DRAFT, [
        edit("> *One admires the thoroughness, if not the seasoning. — P.A.*",
             "> *One admires the arithmetic, if not the seasoning. — P.A.*", "consistency")])
    assert rejected_kept == [] and "the arithmetic" in kept

    text, applied, rejected = rc.apply_edits(DRAFT, [
        edit("> *One admires the thoroughness, if not the seasoning. — P.A.*", "", "other")])
    assert text == DRAFT and applied == []
    assert "signed_notes" in rejected[0]["problem"]


# --------------------------------------------------------------------------- #
#  Reading the checker's answer                                                #
# --------------------------------------------------------------------------- #

def test_the_answer_is_read_with_or_without_wrapping():
    payload = {"edits": [edit("a", "b")], "notes": ["Win or Wynn: spelling not settled."]}
    plain = json.dumps(payload)
    for answer in (plain, f"```json\n{plain}\n```", f"Here are the corrections:\n{plain}\nThat is all."):
        edits, notes = rc.parse_edits(answer)
        assert edits == [edit("a", "b")] and notes == ["Win or Wynn: spelling not settled."]


def test_a_malformed_answer_is_an_error_and_odd_entries_are_dropped():
    import pytest
    with pytest.raises(ValueError):
        rc.parse_edits("I could not find anything wrong.")
    with pytest.raises(ValueError):
        rc.parse_edits('{"edits": "none"}')
    edits, notes = rc.parse_edits(json.dumps({
        "edits": [{"find": "a"}, "nonsense", {"find": "a", "replace": "b", "category": "vibes"}],
        "notes": "not a list"}))
    assert edits == [{"find": "a", "replace": "b", "category": "other", "reason": "", "evidence": ""}]
    assert notes == []


def test_the_schema_names_every_field_the_parser_reads():
    item = rc.EDITS_SCHEMA["properties"]["edits"]["items"]
    assert set(item["required"]) == {"find", "replace", "category", "reason", "evidence"}
    assert item["properties"]["category"]["enum"] == list(rc.CATEGORIES)
    assert item["additionalProperties"] is False and rc.EDITS_SCHEMA["additionalProperties"] is False


# --------------------------------------------------------------------------- #
#  The pass                                                                    #
# --------------------------------------------------------------------------- #

TURNS = [
    quote_check.Turn("Tyram", 2400, "So that's 11, 12, 13, 11 and 17 plus 3. 67 total."),
    quote_check.Turn("Christopher Hooper", 2460, "It's our time to shine."),
    quote_check.Turn("Luke Neverisky", 2500, "24 and then 12 on the second one."),
]
CAST = ({"tex": "Christopher Hooper", "ward": "Luke Neverisky"}, {"Tyram"})
TRANSCRIPT = "\n\n".join(f"[00:{t.start_seconds // 60}:00] **{t.speaker}:** {t.text}" for t in TURNS)


class FakeChecker:
    """Answers the check call, then the repair call, from scripted replies."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, system, user, repair):
        self.calls.append({"system": system, "user": user, "repair": repair})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer) if not isinstance(answer, str) else answer


def test_the_checker_sees_the_transcript_the_draft_and_the_quotation_findings():
    checker = FakeChecker({"edits": [], "notes": []})
    result = rc.run_check(DRAFT, TRANSCRIPT, TURNS, CAST, "| Tex | Topher |", checker, repair=False)

    call = checker.calls[0]
    assert call["system"] == rc.CHECK_SYSTEM and call["repair"] is False
    assert TRANSCRIPT in call["user"] and DRAFT in call["user"] and "| Tex | Topher |" in call["user"]
    # The quotation check ran first and its finding was handed over.
    assert "**wrong speaker**" in call["user"] and "said by Christopher Hooper" in call["user"]
    # So is who plays whom, which the transcript's speaker labels do not say.
    assert "- Christopher Hooper plays Tex" in call["user"]
    assert "- Tyram is running the game" in call["user"]
    assert result.ran and result.text == DRAFT and result.applied == []
    assert [f.status for f in result.quote_problems] == ["wrong_speaker"]


def test_a_character_is_listed_once_under_their_fullest_name():
    cast = ({"tex": "Christopher Hooper", "texas instrument 87": "Christopher Hooper",
             "texas": "Christopher Hooper", "bru": "Justin Hale", "felonias bru": "Justin Hale",
             "felonias": "Justin Hale"}, {"Tyram", "Taylor Ramsey"})
    assert rc.cast_lines(cast).splitlines() == [
        "- Christopher Hooper plays Texas Instrument 87 / Tex",
        "- Justin Hale plays Felonias Bru / Bru",
        "- Taylor Ramsey / Tyram is running the game: the DM's narration and every NPC's lines "
        "are under this name",
    ]
    assert rc.cast_lines(({}, set())) == "" and rc.cast_lines(None) == ""
    assert "Who is who" not in rc.build_check_prompt("T", "D", "N", "", ({}, set()))


def test_corrections_are_applied_and_the_quotations_rechecked():
    checker = FakeChecker({"edits": [
        edit("Ward's two hits did 60 between them.", "Ward's two hits did 24 and 12."),
        edit('> "It\'s our time to shine." — Ward', '> "It\'s our time to shine." — Tex', "quote"),
    ], "notes": ["Billy is a bluff; see 02:08:12."]})

    result = rc.run_check(DRAFT, TRANSCRIPT, TURNS, CAST, "", checker)

    assert len(checker.calls) == 1            # nothing left to repair
    assert len(result.applied) == 2 and result.rejected == [] and not result.repaired
    assert "— Tex" in result.text and result.quote_problems == []
    assert result.notes == ["Billy is a bluff; see 02:08:12."]


def test_what_the_first_pass_leaves_gets_one_repair_call():
    checker = FakeChecker(
        {"edits": [edit("Ward's two hits did sixty between them.", "Ward's two hits did 24 and 12.")],
         "notes": []},
        {"edits": [
            edit("Ward's two hits did 60 between them.", "Ward's two hits did 24 and 12."),
            edit('> "It\'s our time to shine." — Ward', '> "It\'s our time to shine." — Tex', "quote")],
         "notes": []},
    )

    result = rc.run_check(DRAFT, TRANSCRIPT, TURNS, CAST, "", checker)

    assert [c["repair"] for c in checker.calls] == [False, True]
    repair = checker.calls[1]
    assert repair["system"] == rc.REPAIR_SYSTEM
    # The repair call gets the failed correction and the quotation with its transcript excerpt,
    # not the whole transcript again.
    assert "find text is not in the recap" in repair["user"]
    assert 'transcript: It\'s our time to shine.' in repair["user"]
    assert TRANSCRIPT not in repair["user"]
    assert result.repaired and len(result.applied) == 2 and result.rejected == []
    assert result.quote_problems == []


def test_a_checker_that_fails_costs_nothing():
    for failure in (RuntimeError("overloaded"), "this is not JSON"):
        result = rc.run_check(DRAFT, TRANSCRIPT, TURNS, CAST, "", FakeChecker(failure))
        assert result.text == DRAFT and not result.ran and result.error
        assert "did not run" in rc.summary_line(result)
        assert "published as first written" in rc.format_record("session-70", result)


def test_a_failed_repair_keeps_the_first_pass():
    checker = FakeChecker(
        {"edits": [edit("Ward's two hits did 60 between them.", "Ward's two hits did 24 and 12.")], "notes": []},
        RuntimeError("timeout"),
    )
    result = rc.run_check(DRAFT, TRANSCRIPT, TURNS, CAST, "", checker)
    assert result.ran and len(result.applied) == 1 and "24 and 12" in result.text
    assert not result.repaired and any("repair call failed" in note for note in result.notes)
    assert len(result.quote_problems) == 1


def test_the_pass_works_without_a_quotation_check():
    checker = FakeChecker({"edits": [], "notes": []})
    result = rc.run_check(DRAFT, TRANSCRIPT, [], CAST, "", checker)
    assert result.ran and result.quotes_before == [] and result.quotes_after == []
    assert "found nothing wrong" in checker.calls[0]["user"]


# --------------------------------------------------------------------------- #
#  The saved record                                                            #
# --------------------------------------------------------------------------- #

def test_the_record_lists_every_change_with_its_evidence():
    checker = FakeChecker({"edits": [
        edit("Ward's two hits did 60 between them.", "Ward's two hits did 24 and 12.",
             reason="60 was Tex's running total.", evidence="[00:41:40] Luke Neverisky: 24 and then 12"),
        edit("The old man revealed that Billy, his missing son, was being compelled by magic.\n", "",
             "table-talk", "Tex's bluff, not a fact.", "[02:08:12] Christopher Hooper: I'm Billy"),
        edit("Shade's blow did 18.", "Shade's blow did 19."),
    ], "notes": ["Win or Wynn: spelling not settled."]})
    result = rc.run_check(DRAFT, TRANSCRIPT, TURNS, CAST, "", checker, repair=False)

    record = rc.format_record("session-70", result)

    assert record.startswith("# Checking pass: session-70\n")
    assert "made **2** correction(s)" in record and "By kind: 1 number, 1 table-talk" in record
    assert "- **Was:** Ward's two hits did 60 between them." in record
    assert "- **Now:** Ward's two hits did 24 and 12." in record
    assert "- **Why:** 60 was Tex's running total." in record
    assert "- **Evidence:** [00:41:40] Luke Neverisky: 24 and then 12" in record
    assert "- **Now:** (removed)" in record
    assert "could not be applied" in record and "wanted to replace: Shade's blow did 18." in record
    assert "- Win or Wynn: spelling not settled." in record
    assert "**1 quotation(s) still need a look**" in record and "**wrong speaker**" in record
    assert "1 quotation(s) in the published recap; 0 found" in record
    assert rc.summary_line(result) == (
        "2 correction(s) applied, 1 could not be applied, 1 quotation(s) still flagged")


def test_the_checker_is_told_to_leave_callbacks_to_earlier_sessions():
    # The first real run removed a true callback ("the same god whose sigil
    # marked Ketus's clinic") because this session's transcript did not say it.
    assert "running memory, which you do not have" in rc.CHECK_SYSTEM
    assert "Leave it, unless this transcript contradicts it" in rc.CHECK_SYSTEM


def test_the_writers_rules_are_the_checkers_rules():
    assert rc.WRITING_RULES in rc.CHECK_SYSTEM
    for rule in ("NUMBERS.", "QUOTATIONS.", "WHO DID WHAT.", "ORDER.", "TABLE TALK IS NOT STORY.",
                 "NAMES.", "NOTHING THAT IS NOT IN THE TRANSCRIPT.", "CLOSING SECTIONS."):
        assert rule in rc.WRITING_RULES


def test_feedback_on_earlier_notes_gets_a_heading_of_its_own():
    result = rc.CheckResult("text")
    result.ran = True
    result.notes = [rc.FEEDBACK_PREFIX + " Tyram at 00:02:10 said the Elder was the girl, not the boy.",
                    "A spelling could not be settled."]
    record = rc.format_record("Session 72", result)
    assert "## Feedback on earlier notes" in record
    assert "- Tyram at 00:02:10 said the Elder was the girl, not the boy." in record
    assert "FEEDBACK ON EARLIER NOTES" not in record
    assert "- A spelling could not be settled." in record
