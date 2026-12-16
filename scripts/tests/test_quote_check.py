"""Unit tests for the deterministic quotation check.

Run with:  python -m pytest scripts/tests/ -q

The first Session 71 recap printed six quotations that were at fault: two
under the wrong name, one assembled from two speakers' words. A model wrote
them and nothing checked them. These tests pin the check that now does: a
quotation must be one person's words, and that person must be who the recap
says.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import quote_check as qc  # noqa: E402

DM = "Tyram"
CAST = {"tex": "Christopher Hooper", "shade": "Justin Hale", "ward": "Luke Neverisky"}


def turns(*items):
    """Turns four seconds apart unless a time is given: (speaker, text[, seconds])."""
    out = []
    for position, item in enumerate(items):
        speaker, text = item[0], item[1]
        seconds = item[2] if len(item) > 2 else 60 + position * 4
        out.append(qc.Turn(speaker, seconds, text))
    return out


def recap(*plot_lines, closing=()):
    lines = ["---", 'title: "71: x"', "date: 2026-12-11", "---", "", "## Players Present",
             "- Luke Neverisky as Ward", "", "## Plot Events", "### The Fight", *plot_lines,
             "", "## Notable Character Moments", *closing, ""]
    return "\n".join(lines)


def check(recap_text, transcript):
    return qc.check_quotes(recap_text, transcript, CAST, {DM})


TABLE = turns(
    (DM, "Some say he's still being carried by that bolt, careening through the forest even to this day."),
    ("Luke Neverisky", "Uh, we really should have killed him. Um, hide protocol gets an extra step. Kill witnesses."),
    ("Christopher Hooper", "It's our time to shine."),
    ("Justin Hale", "I sure hope this doesn't awaken anything in me."),
    (DM, "You shall not stop the coming of the glory."),
)


# --------------------------------------------------------------------------- #
#  Verdicts                                                                    #
# --------------------------------------------------------------------------- #

def test_a_quotation_by_the_named_speaker_is_ok():
    (finding,) = check(recap('> "It\'s our time to shine." — Tex'), TABLE)
    assert finding.status == "ok" and not finding.is_problem
    assert finding.said_by == "Christopher Hooper"


def test_tidied_speech_still_counts_as_said():
    # The recap drops the "uh" and "um" and repunctuates.
    (finding,) = check(recap(
        '> "We really should have killed him. Hide protocol gets an extra step: kill witnesses." — Ward'), TABLE)
    assert finding.status == "ok"


def test_a_quotation_under_the_wrong_name_is_caught():
    (finding,) = check(recap('> "It\'s our time to shine." — Shade'), TABLE)
    assert finding.status == "wrong_speaker" and finding.is_problem
    assert "said by Christopher Hooper" in finding.detail


def test_an_npc_or_the_dm_is_whoever_runs_the_game():
    npc, narrator, misfiled = check(recap(
        '> "You shall not stop the coming of the glory." — the boss, to Shade',
        '> "Some say he\'s still being carried by that bolt, careening through the forest even to this day." — the DM',
        '> "I sure hope this doesn\'t awaken anything in me." — the old woman',
    ), TABLE)
    assert npc.status == "ok" and narrator.status == "ok"
    # A player's line handed to an NPC: the first Session 70 recap's "Billy".
    assert misfiled.status == "wrong_speaker"
    assert "said by Justin Hale" in misfiled.detail


def test_a_quotation_joined_from_two_speakers_is_caught():
    transcript = turns(
        ("Luke Neverisky", "We really should have killed him."),
        ("Christopher Hooper", "In hindsight, yes, and that's the last one we leave alive."),
    )
    (finding,) = check(recap(
        '> "We really should have killed him in hindsight, and that\'s the last one we leave alive." — Tex'),
        transcript)
    assert finding.status == "stitched"
    assert "Luke Neverisky and Christopher Hooper" in finding.detail


def test_one_speaker_talked_over_mid_sentence_is_still_one_quotation():
    # The captions dropped Tex for two cues while the others spoke.
    transcript = turns(
        ("Christopher Hooper", "Oh, okay. I can't believe we didn't let him kill himself in", 100),
        ("Luke Neverisky", "So, three simps.", 108),
        (DM, "Well, then these guys would never have got a chance to ambush you.", 112),
        ("Christopher Hooper", "hindsight. And that's the last NPC we leave alive.", 116),
    )
    (finding,) = check(recap(
        '> "I can\'t believe we didn\'t let him kill himself, in hindsight. '
        'And that\'s the last NPC we leave alive." — Tex'), transcript)
    assert finding.status == "ok"
    assert "across an interruption" in finding.detail


def test_two_remarks_far_apart_are_not_joined_into_one():
    transcript = turns(
        ("Christopher Hooper", "I can't believe we didn't let him kill himself in", 100),
        ("Christopher Hooper", "hindsight. And that's the last NPC we leave alive.", 100 + 600),
    )
    (finding,) = check(recap(
        '> "I can\'t believe we didn\'t let him kill himself, in hindsight. '
        'And that\'s the last NPC we leave alive." — Tex'), transcript)
    assert finding.status in ("paraphrased", "not_found")


def test_a_paraphrase_and_an_invention_are_told_apart():
    loose, invented = check(recap(
        '> "We really should have killed him. Hide protocol needs another step about witnesses." — Ward',
        '> "By the nine hells, the moon itself shall answer for this outrage." — Ward',
    ), TABLE)
    assert loose.status == "paraphrased" and loose.is_problem
    assert invented.status == "not_found" and "nothing like it" in invented.detail


def test_a_long_turn_does_not_vouch_for_words_scattered_through_it():
    filler = " ".join(f"word{i}" for i in range(80))
    transcript = turns((DM, f"The demon turns {filler} and looks {filler} straight at {filler} you now."))
    (finding,) = check(recap('> "The demon turns and looks straight at you now." — the DM'), transcript)
    assert finding.status != "ok"


def test_words_said_twice_are_credited_to_the_named_speaker():
    transcript = turns(("Justin Hale", "All of it. Everything must be captured."),
                       ("Christopher Hooper", "All of it. Everything must be captured."))
    (finding,) = check(recap('> "All of it. Everything must be captured." — Tex'), transcript)
    assert finding.status == "ok" and finding.said_by == "Christopher Hooper"


def test_a_very_short_quotation_is_not_judged():
    (finding,) = check(recap('> "Oh no." — Ward'), TABLE)
    assert finding.status == "too_short" and not finding.is_problem


def test_a_speaker_the_captions_could_not_name_is_not_called_wrong():
    transcript = turns((qc.UNIDENTIFIED_SPEAKER, "It's our time to shine."))
    (finding,) = check(recap('> "It\'s our time to shine." — Tex'), transcript)
    assert finding.status == "ok"


# --------------------------------------------------------------------------- #
#  What counts as a quotation                                                  #
# --------------------------------------------------------------------------- #

def test_editorial_notes_are_not_quotations():
    findings = check(recap(
        '> *Only Vellum would reduce a fight to tidy arithmetic and call it rigor. — P.A.*',
        '> "It\'s our time to shine." — Tex',
    ), TABLE)
    assert [f.quote for f in findings] == ["It's our time to shine."]


def test_long_quotations_in_the_prose_are_checked_for_existence_only():
    said, invented = check(recap(
        'The DM summed it up: "Some say he\'s still being carried by that bolt, careening through the forest."',
        'Ward then swore that "the moon itself shall answer for this outrage against us all."',
    ), TABLE)
    assert said.inline and said.status == "ok"
    assert invented.inline and invented.status == "not_found"


def test_words_between_two_quotations_are_not_taken_for_one():
    findings, _ = qc.extract_quotes(recap(
        'He sneered at the "automaton" who could not possibly understand a civilization ruined by dwarves, '
        'then called himself a martyr for "the restoration of the elves and all their works."'))
    assert [f.quote for f in findings] == ["the restoration of the elves and all their works."]


def test_frontmatter_is_not_searched_for_quotations():
    text = recap().replace('title: "71: x"',
                           'title: "71: x"\ndescription: "A fight in which Ward says a great many long things"')
    assert qc.extract_quotes(text)[0] == []


# --------------------------------------------------------------------------- #
#  Order                                                                       #
# --------------------------------------------------------------------------- #

SESSION = turns(
    (DM, "The train pulls into the station at Moon Tear right on time.", 600),
    ("Christopher Hooper", "We're from corporate and we have questions for you.", 1500),
    ("Luke Neverisky", "About a mile north we got ourselves a portal.", 4000),
    (DM, "This thing's just turned to bloody icy paste all over the field.", 8000),
)


def test_quotations_in_the_order_they_were_said_pass():
    findings = check(recap(
        '> "The train pulls into the station at Moon Tear right on time." — the DM',
        '> "We\'re from corporate and we have questions for you." — Tex',
        '> "About a mile north we got ourselves a portal." — Ward',
    ), SESSION)
    assert not any(f.out_of_order for f in findings)


def test_one_misplaced_quotation_is_flagged_and_its_neighbours_are_not():
    findings = check(recap(
        '> "The train pulls into the station at Moon Tear right on time." — the DM',
        '> "This thing\'s just turned to bloody icy paste all over the field." — the DM',
        '> "We\'re from corporate and we have questions for you." — Tex',
        '> "About a mile north we got ourselves a portal." — Ward',
    ), SESSION)
    flagged = [f for f in findings if f.out_of_order]
    assert [f.quote for f in flagged] == ["This thing's just turned to bloody icy paste all over the field."]
    assert flagged[0].is_problem and "placed before" in flagged[0].out_of_order


def test_closing_sections_may_quote_in_any_order():
    findings = check(recap(
        '> "The train pulls into the station at Moon Tear right on time." — the DM',
        closing=['> "This thing\'s just turned to bloody icy paste all over the field." — the DM',
                 '> "We\'re from corporate and we have questions for you." — Tex'],
    ), SESSION)
    assert not any(f.out_of_order for f in findings)


# --------------------------------------------------------------------------- #
#  Who is who                                                                  #
# --------------------------------------------------------------------------- #

KB = """# Campaign Knowledge Base

### DM
Christopher "Topher" Hooper (Google Meet: Christopher Hooper). Sometimes players sub in.

### Player Characters (Active)
| Character | Player | Google Meet Name | Transcript Aliases | File | Notes |
|-----------|--------|------------------|--------------------|------|-------|
| Silas Fairbanks | Taylor Ramsey | Tyram | "Silus" | silas.md | Halfling |
| Bru (Felonias Bru) | Justin Hale | Justin Hale | "Brew" | bru.md | Goblin |
| Leliana Goldspring | Luke Neverisky | Luke Neverisky | "Liliana" | leliana.md | Bard |

### Player Characters (Departed/Inactive)

## Known Transcription Errors
| Transcript Says | Should Be | Notes |
|---|---|---|

## Active Plot Threads
"""
ARCS = {"arcs": [{
    "id": "hide", "name": "H.I.D.E.",
    "dm": {"name": "Taylor", "player": "Taylor Ramsey", "meet_names": ["Tyram", "Taylor Ramsey"]},
    "cast": [
        {"character": "Tex", "player": "Topher", "meet_names": ["Christopher Hooper"]},
        {"character": "Shade", "player": "Justin Hale", "meet_names": ["Justin Hale"]},
        {"character": "Ward", "player": "Luke Neverisky", "meet_names": ["Luke Neverisky"]},
    ]}]}
SPEAKERS = ["Tyram", "Luke Neverisky", "Christopher Hooper", "Justin Hale"]


def project(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "campaign-kb.md").write_text(KB, encoding="utf-8")
    (tmp_path / "data" / "side-arcs.json").write_text(json.dumps(ARCS), encoding="utf-8")
    return tmp_path


def test_the_usual_table_follows_the_knowledge_base(tmp_path):
    text = "## Players Present\n- Taylor Ramsey (Silas Fairbanks)\n- Justin Hale (Bru)\n\n## Plot Events\n"
    characters, dm = qc.build_cast(project(tmp_path), text, "session-66", SPEAKERS)
    assert dm == {"Christopher Hooper"}
    assert characters["silas"] == "Tyram" and characters["bru"] == "Justin Hale"
    assert characters["leliana"] == "Luke Neverisky"
    assert qc.expected_speaker("Bru, under his breath", characters, dm) == ({"Justin Hale"}, "pc")
    assert qc.expected_speaker("the bartender", characters, dm) == ({"Christopher Hooper"}, "dm")


def test_a_side_arc_changes_who_runs_the_game(tmp_path):
    text = ('## Players Present\n- Christopher "Topher" Hooper as Tex (Texas Instrument 87)\n'
            "- Justin Hale as Shade\n- Luke Neverisky as Ward\n\n## Plot Events\n")
    characters, dm = qc.build_cast(project(tmp_path), text, "session-71", SPEAKERS)
    assert dm == {"Tyram", "Taylor Ramsey"}
    assert characters == {"tex": "Christopher Hooper", "shade": "Justin Hale", "ward": "Luke Neverisky"}
    # The usual DM is a player here, and the usual Silas is the DM.
    assert qc.expected_speaker("the DM", characters, dm)[0] == {"Tyram", "Taylor Ramsey"}


def test_attendance_is_read_in_every_shape_the_recaps_have_used():
    text = ("## Players Present\n"
            "- **Taylor Ramsey** as **[Silas Fairbanks](/player-characters/silas)** — Halfling Rogue\n"
            '- Luke Neverisky as Leliana Goldspring (undercover as "Lily")\n'
            "- Justin Hale (Bru)\n"
            "- **Christopher Hooper** (DM)\n"
            "- **Ohma Kapua** absent this session\n\n## Plot Events\n")
    assert qc.attendance(text) == [("Taylor Ramsey", "Silas Fairbanks"),
                                   ("Luke Neverisky", "Leliana Goldspring"),
                                   ("Justin Hale", "Bru")]


def test_a_second_persona_belongs_to_the_player_on_its_attendance_line(tmp_path):
    text = "## Players Present\n- Luke Neverisky as Helisanna Doomfall\n\n## Plot Events\n"
    characters, _ = qc.build_cast(project(tmp_path), text, "session-60", SPEAKERS)
    assert characters["helisanna"] == "Luke Neverisky"
    assert characters["leliana"] == "Luke Neverisky"


# --------------------------------------------------------------------------- #
#  Reading transcripts, and the report                                         #
# --------------------------------------------------------------------------- #

def test_turns_come_from_kept_captions_when_there_are_any(tmp_path):
    (tmp_path / "data" / "captions").mkdir(parents=True)
    (tmp_path / "docs" / "transcripts").mkdir(parents=True)
    (tmp_path / "data" / "captions" / "2026-12-11.srt").write_text(
        "1\n00:00:04,000 --> 00:00:08,000\n(Tyram)\nHe swings the halberd and\n-\n\n(Luke Neverisky)\nWait, do I\n\n"
        "2\n00:00:08,000 --> 00:00:12,000\n(Tyram)\nhits for twenty-two.\n-\n\n(Luke Neverisky)\nget advantage?\n\n",
        encoding="utf-8")
    (tmp_path / "docs" / "transcripts" / "2026-12-04.md").write_text(
        "**Tyram:** The train arrives.\n\n### [00:10:00]\n\n**Luke Neverisky:** We get off.\n", encoding="utf-8")

    rebuilt = qc.load_turns(tmp_path, "2026-12-11")
    assert [(t.speaker, t.text) for t in rebuilt] == [
        ("Tyram", "He swings the halberd and hits for twenty-two."),
        ("Luke Neverisky", "Wait, do I get advantage?")]
    published = qc.load_turns(tmp_path, "2026-12-04")
    assert [(t.speaker, t.start_seconds) for t in published] == [("Tyram", 0), ("Luke Neverisky", 600)]
    assert qc.load_turns(tmp_path, "2026-01-01") == []


def test_the_report_lists_problems_with_where_the_words_were_said():
    findings = check(recap('> "It\'s our time to shine." — Shade', '> "It\'s our time to shine." — Tex'), TABLE)
    report = qc.format_findings(findings, only_problems=True)
    assert report.count("- line") == 1
    assert "**wrong speaker** at 00:01:08" in report and "said by Christopher Hooper" in report
    assert qc.summarize(findings) == {"wrong_speaker": 1, "ok": 1, "out_of_order": 0}


def test_a_title_or_description_before_a_name_still_names_the_character():
    characters = {"ward": "Luke Neverisky", "shade": "Justin Hale", "tex": "Christopher Hooper"}
    dm = {"Tyram"}
    # The first dry runs credited a line to "Prince Ward"; it was read as an
    # NPC, and the player's own line was flagged as the wrong speaker.
    assert qc.expected_speaker("Prince Ward, knighting an eight-year-old", characters, dm) == (
        {"Luke Neverisky"}, "pc")
    assert qc.expected_speaker("a raging Shade", characters, dm) == ({"Justin Hale"}, "pc")
    assert qc.expected_speaker("Tex to the old man", characters, dm) == ({"Christopher Hooper"}, "pc")
    # An NPC is still the DM's, whoever they are talking to.
    assert qc.expected_speaker("the old man to Tex", characters, dm) == ({"Tyram"}, "dm")
    assert qc.expected_speaker("Rava", characters, dm) == ({"Tyram"}, "dm")
