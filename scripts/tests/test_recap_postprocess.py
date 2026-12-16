"""Unit tests for the generated-recap guardrails.

Run with:  python -m pytest scripts/tests/ -q

These pin the rule that the model does not get to author facts it cannot
know. Sessions 57, 58 and 59 each shipped with something invented — a date
copied from another session, a fabricated Spotify URL, a future date, "Brew"
for Bru, a Google Meet handle in a quote attribution — and each needed a
hand-written repair commit afterwards. Every case below is drawn from one of
those.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import recap_postprocess as rp  # noqa: E402


SESSION_59_HEAD = '''---
title: "59: The Hairy Monkey Gambit"
date: 2026-08-28
description: "Disguised as fast food royalty."
summary: "The party dons disguises."
podcastlink: "https://creators.spotify.com/pod/show/topher-hooper/episodes/C4-E59-The-Hairy-Monkey-Gambit"
---

***August 28, 2026***

## Players Present
- **Taylor Ramsey** as Silas Fairbanks

## Plot Events

### The Toothy's Morning Briefing
'''


def _recap(head=SESSION_59_HEAD, body="Narrative filler. " * 40):
    return head + "\n" + body + "\n"


KB = """# Campaign Knowledge Base

## Character Roster

### Player Characters (Active)
| Character | Player | Google Meet Name | Transcript Aliases | File | Notes |
|-----------|--------|------------------|--------------------|------|-------|
| Silas Fairbanks | Taylor Ramsey | Tyram | "Silus", "Cyrus" | silas.md | Rogue |
| Bru (Felonias Bru) | Justin Hale | Justin Hale | "Brew", "Bruce" | bru.md | Artificer |

### NPCs (Recurring)
| NPC | Role | File | Transcript Aliases |
|-----|------|------|--------------------|
| Iro | Workshop keeper | iro.md | "Ero" |
| Scarlet | Keeper of the capsule | — | |
| Ben Boulage | Private detective | — | "Bin Bullage", "Ben Bulage" |

## Locations
| Location | Correct Spelling | Transcript Aliases | Notes |
|----------|-----------------|-------------------|-------|
| High Forge | High Forge | "Highforge" | Primary city |

## Known Transcription Errors

| Transcript Says | Should Be | Context |
|----------------|-----------|---------|
| Brew | Bru | Character name |
| Scarlet | Scarlet | NPC — not a transcription error. |
| Bon Bonner / Pon Poty | Bon Bonnery | NPC actor |
| Tyram | Taylor Ramsey | Google Meet name |

## Active Plot Threads
- Nothing here should be parsed.
"""


@pytest.fixture
def kb_path(tmp_path):
    path = tmp_path / "campaign-kb.md"
    path.write_text(KB, encoding="utf-8")
    return path


@pytest.fixture
def docs_dir(tmp_path):
    docs = tmp_path / "docs"
    (docs / "player-characters").mkdir(parents=True)
    (docs / "player-characters" / "bru.md").write_text("# Bru\n", encoding="utf-8")
    (docs / "npcs").mkdir()
    return docs


# --------------------------------------------------------------------------- #
#  Frontmatter helpers                                                         #
# --------------------------------------------------------------------------- #

def test_get_frontmatter_value_strips_quotes():
    assert rp.get_frontmatter_value(_recap(), "title") == "59: The Hairy Monkey Gambit"
    assert rp.get_frontmatter_value(_recap(), "date") == "2026-08-28"


def test_get_frontmatter_value_missing_key_and_missing_block():
    assert rp.get_frontmatter_value(_recap(), "author") is None
    assert rp.get_frontmatter_value("no frontmatter here", "date") is None


def test_set_frontmatter_value_appends_when_absent():
    frontmatter = 'title: "x"\n'
    assert rp.set_frontmatter_value(frontmatter, "podcastlink", '""') == 'title: "x"\npodcastlink: ""\n'


def test_display_date_has_no_leading_zero():
    assert rp.display_date("2026-08-04") == "August 4, 2026"


# --------------------------------------------------------------------------- #
#  Date stamping — session 58 dated itself 2026-06-26, session 59 2026-08-28   #
# --------------------------------------------------------------------------- #

def test_stamp_session_date_overrides_both_places():
    fixed, notes = rp.stamp_session_date(_recap(), "2026-08-14")
    assert rp.get_frontmatter_value(fixed, "date") == "2026-08-14"
    assert "***August 14, 2026***" in fixed
    assert "***August 28, 2026***" not in fixed
    assert len(notes) == 2


def test_stamp_session_date_is_quiet_when_already_correct():
    fixed, notes = rp.stamp_session_date(_recap(), "2026-08-14")
    _, notes_again = rp.stamp_session_date(fixed, "2026-08-14")
    assert notes_again == []


def test_stamp_session_date_inserts_a_missing_header():
    head = SESSION_59_HEAD.replace("***August 28, 2026***\n", "")
    fixed, notes = rp.stamp_session_date(_recap(head), "2026-08-14")
    assert "***August 14, 2026***" in fixed
    assert any("inserted" in n for n in notes)


def test_stamp_session_date_keeps_the_blank_line_after_the_header():
    """The byline is inserted after this line; eating the blank line below it
    would run the byline straight into the next heading."""
    fixed, _ = rp.stamp_session_date(_recap(), "2026-08-14")
    assert "***August 14, 2026***\n\n## Players Present" in fixed


def test_stamp_session_date_without_frontmatter_is_a_noop():
    fixed, notes = rp.stamp_session_date("just prose", "2026-08-14")
    assert fixed == "just prose" and notes == []


# --------------------------------------------------------------------------- #
#  Podcast link — the campaign stopped publishing one                          #
# --------------------------------------------------------------------------- #

def test_apply_podcast_link_removes_the_key_from_a_new_recap():
    """The model still writes one: every style-reference session has the key."""
    fixed, notes = rp.apply_podcast_link(_recap(), "")
    assert rp.get_frontmatter_value(fixed, "podcastlink") is None
    assert "podcastlink" not in fixed
    assert notes and "no longer publishes a podcast" in notes[0]


def test_apply_podcast_link_leaves_the_rest_of_the_frontmatter_intact():
    fixed, _ = rp.apply_podcast_link(_recap(), "")
    for key in ("title", "date", "description", "summary"):
        assert rp.get_frontmatter_value(fixed, key) is not None


def test_apply_podcast_link_keeps_a_real_link_on_an_older_recap():
    """Regenerating a pre-podcast-shutdown session must not destroy its URL."""
    real = "https://creators.spotify.com/pod/show/topher-hooper/episodes/real-e123"
    fixed, _ = rp.apply_podcast_link(_recap(), real)
    assert rp.get_frontmatter_value(fixed, "podcastlink") == real


def test_apply_podcast_link_is_quiet_when_there_is_nothing_to_remove():
    head = SESSION_59_HEAD.replace(
        'podcastlink: "https://creators.spotify.com/pod/show/topher-hooper/'
        'episodes/C4-E59-The-Hairy-Monkey-Gambit"\n', "")
    fixed, notes = rp.apply_podcast_link(_recap(head), "")
    assert notes == []
    assert "podcastlink" not in fixed


def test_remove_frontmatter_value_is_a_noop_when_absent():
    assert rp.remove_frontmatter_value('title: "x"\n', "podcastlink") == 'title: "x"\n'


# --------------------------------------------------------------------------- #
#  Name corrections, learned from the knowledge base                           #
# --------------------------------------------------------------------------- #

def test_load_name_corrections_reads_every_table(kb_path):
    corrections = rp.load_name_corrections(kb_path)
    assert corrections["Brew"] == "Bru"          # curated error table
    assert corrections["Silus"] == "Silas"       # roster alias, first name only
    assert corrections["Ero"] == "Iro"           # NPC alias
    assert corrections["Highforge"] == "High Forge"  # location alias
    assert corrections["Tyram"] == "Taylor Ramsey"


def test_load_name_corrections_splits_slash_separated_variants(kb_path):
    corrections = rp.load_name_corrections(kb_path)
    assert corrections["Bon Bonner"] == "Bon Bonnery"
    assert corrections["Pon Poty"] == "Bon Bonnery"


def test_load_name_corrections_skips_header_rows(kb_path):
    corrections = rp.load_name_corrections(kb_path)
    assert "Transcript Aliases" not in corrections
    assert "Transcript Says" not in corrections


def test_load_name_corrections_never_renames_a_real_character(kb_path):
    """The KB's `Scarlet | Scarlet` row marks a real NPC, not an error."""
    assert "Scarlet" not in rp.load_name_corrections(kb_path)


def test_load_name_corrections_survives_a_missing_kb(tmp_path):
    assert rp.load_name_corrections(tmp_path / "nope.md") == {}


def test_apply_name_corrections_is_word_bounded_and_case_sensitive(kb_path):
    corrections = rp.load_name_corrections(kb_path)
    text = "Brew grinned. Brewery stock rose. See /player-characters/bru for more."
    fixed, notes = rp.apply_name_corrections(text, corrections)
    assert fixed == "Bru grinned. Brewery stock rose. See /player-characters/bru for more."
    assert notes == ['"Brew" -> "Bru" (1x)']


def test_apply_name_corrections_prefers_the_longest_alias(kb_path):
    fixed, _ = rp.apply_name_corrections("Bin Bullage tipped his hat.",
                                         rp.load_name_corrections(kb_path))
    assert fixed == "Ben Boulage tipped his hat."


def test_apply_name_corrections_reports_nothing_on_clean_text(kb_path):
    _, notes = rp.apply_name_corrections("Bru and Silas walked to High Forge.",
                                         rp.load_name_corrections(kb_path))
    assert notes == []


# --------------------------------------------------------------------------- #
#  Internal links — /npcs/scarlet/ once failed the whole deploy                #
# --------------------------------------------------------------------------- #

def test_repair_internal_links_unwraps_a_dead_link(docs_dir):
    fixed, notes = rp.repair_internal_links("[Scarlet](/npcs/scarlet/) waited.", docs_dir)
    assert fixed == "Scarlet waited."
    assert notes and "/npcs/scarlet" in notes[0]


def test_repair_internal_links_keeps_a_live_link(docs_dir):
    text = "[Bru](/player-characters/bru) grinned."
    fixed, notes = rp.repair_internal_links(text, docs_dir)
    assert fixed == text and notes == []


def test_repair_internal_links_leaves_external_urls_alone(docs_dir):
    text = "[the show](https://example.com/episode)"
    assert rp.repair_internal_links(text, docs_dir)[0] == text


# --------------------------------------------------------------------------- #
#  Validation                                                                  #
# --------------------------------------------------------------------------- #

def test_validate_recap_accepts_a_well_formed_session():
    assert rp.validate_recap(_recap(), expected_date="2026-08-28") == []


def test_validate_recap_flags_a_date_that_lost_its_transcript():
    problems = rp.validate_recap(_recap(), expected_date="2026-08-14")
    assert any("does not match the transcript date" in p for p in problems)


def test_validate_recap_flags_missing_frontmatter():
    problems = rp.validate_recap("## Plot Events\n" + "x" * 600)
    assert problems == ["no YAML frontmatter block at the top of the file"]


def test_validate_recap_flags_missing_keys():
    head = SESSION_59_HEAD.replace('summary: "The party dons disguises."\n', "")
    problems = rp.validate_recap(_recap(head))
    assert any("missing `summary`" in p for p in problems)


def test_validate_recap_does_not_require_a_podcast_link():
    head = SESSION_59_HEAD.replace(
        'podcastlink: "https://creators.spotify.com/pod/show/topher-hooper/'
        'episodes/C4-E59-The-Hairy-Monkey-Gambit"\n', "")
    assert rp.validate_recap(_recap(head)) == []


def test_validate_recap_flags_unfilled_template_placeholders():
    head = SESSION_59_HEAD.replace('"59: The Hairy Monkey Gambit"',
                                   '"59: [Title To Be Generated]"')
    problems = rp.validate_recap(_recap(head))
    assert any("placeholder" in p for p in problems)


def test_validate_recap_flags_a_missing_players_present_section():
    head = SESSION_59_HEAD.replace("## Players Present", "## Setting")
    problems = rp.validate_recap(_recap(head))
    assert any("Players Present" in p for p in problems)


def test_validate_recap_accepts_alternative_attendance_headings():
    head = SESSION_59_HEAD.replace("## Players Present", "## Party Members Present")
    assert rp.validate_recap(_recap(head)) == []


def test_validate_recap_flags_a_truncated_body():
    problems = rp.validate_recap(_recap(body="short"))
    assert any("truncated" in p for p in problems)


def test_validate_recap_exempts_interludes_from_the_section_rules():
    """None of the sixteen published interludes uses the session format."""
    head = SESSION_59_HEAD.replace("## Players Present", "## Session Overview")
    head = head.replace("## Plot Events", "## The Oracle's Quest")
    assert rp.validate_recap(_recap(head), is_interlude=True) == []
    assert rp.validate_recap(_recap(head), is_interlude=False) != []


# --------------------------------------------------------------------------- #
#  End to end                                                                  #
# --------------------------------------------------------------------------- #

def test_postprocess_recap_repairs_the_session_59_failures(kb_path, docs_dir):
    raw = _recap(body='> "Fine," said Brew, credited to Tyram. ' * 20
                      + "[Scarlet](/npcs/scarlet/) watched. ")
    fixed, notes, problems = rp.postprocess_recap(
        raw, transcript_date="2026-08-14", podcast_link="",
        kb_path=kb_path, docs_dir=docs_dir)

    assert problems == []
    assert rp.get_frontmatter_value(fixed, "date") == "2026-08-14"
    assert "podcastlink" not in fixed
    assert "***August 14, 2026***" in fixed
    assert "Brew" not in fixed and "Tyram" not in fixed
    assert "](/npcs/scarlet" not in fixed and "Scarlet watched." in fixed
    assert "- **Taylor Ramsey** as **Silas Fairbanks** — Rogue" in fixed
    assert "Players Present: 1 line(s) put in the standard form" in notes
    assert len(notes) == 7


def test_postprocess_recap_is_idempotent(kb_path, docs_dir):
    args = dict(transcript_date="2026-08-14", podcast_link="",
                kb_path=kb_path, docs_dir=docs_dir)
    once, _, _ = rp.postprocess_recap(_recap(), **args)
    twice, notes, problems = rp.postprocess_recap(once, **args)
    assert twice == once and notes == [] and problems == []


def test_repair_internal_links_leaves_images_alone(docs_dir):
    text = "![a map](/img/map.webp)"
    assert rp.repair_internal_links(text, docs_dir)[0] == text


def test_repair_internal_links_leaves_non_docs_pages_alone(docs_dir):
    """/stats is a React page under src/pages, not a doc."""
    text = "[the dashboard](/stats)"
    assert rp.repair_internal_links(text, docs_dir)[0] == text


# --------------------------------------------------------------------------- #
#  Layout                                                                      #
# --------------------------------------------------------------------------- #

def _page(masthead, attendance="- **Taylor Ramsey** as **Silas Fairbanks** — Rogue"):
    return ("---\ntitle: \"71: Spine Rip\"\ndate: 2026-12-11\ndescription: \"A fight.\"\nsummary: \"A fight.\"\n---\n\n"
            f"{masthead}\n\n## Players Present\n{attendance}\n\n## Plot Events\n\n### One\nText.\n")


def test_the_byline_gets_a_line_of_its_own():
    """Markdown joins adjacent lines, so the date and the byline printed as
    one run-on line on every recap from Session 58 on."""
    text = _page("***December 11, 2026***\n*Compiled by Vellum, Archival Construct*")
    fixed, notes = rp.space_masthead(text)
    assert "***December 11, 2026***\n\n*Compiled by Vellum, Archival Construct*\n\n## Players" in fixed
    assert notes == ["date line and byline given their own lines"]


def test_a_second_italic_line_under_the_byline_is_separated_too():
    text = _page("***December 11, 2026***\n*The masthead declines to state who compiled this account.*\n"
                 "*No signature graces this page.*")
    fixed, _ = rp.space_masthead(text)
    assert ("***December 11, 2026***\n\n*The masthead declines to state who compiled this account.*\n\n"
            "*No signature graces this page.*\n\n## Players") in fixed


def test_a_byline_stamped_above_an_italic_line_is_separated_from_it():
    """The generator inserts a missing byline with a blank line above it and
    nothing below."""
    text = _page("***December 11, 2026***\n\n*Compiled by Vellum*\n*A line the writer added.*")
    fixed, _ = rp.space_masthead(text)
    assert "*Compiled by Vellum*\n\n*A line the writer added.*" in fixed


@pytest.mark.parametrize("masthead", [
    "***December 11, 2026***",
    "***December 11, 2026***\n\n*Compiled by Vellum*",
    "***December 11, 2026***\n\n*Compiled by Vellum*\n\n*A second line.*",
    "***December 11, 2026***\n**A bold line is not a byline.**",
    "***December 11, 2026***\nPlain text under the date.",
])
def test_a_masthead_that_needs_nothing_is_left_alone(masthead):
    text = _page(masthead)
    assert rp.space_masthead(text) == (text, [])


def test_space_masthead_needs_a_date_line_and_a_heading():
    assert rp.space_masthead("*Just a line.*\n*And another.*\n") == ("*Just a line.*\n*And another.*\n", [])
    no_heading = "***December 11, 2026***\n*Byline*\n"
    assert rp.space_masthead(no_heading) == (no_heading, [])


def test_space_masthead_touches_nothing_below_the_first_heading():
    text = _page("***December 11, 2026***\n\n*Byline*") + "\n*An italic line.*\n*Another.*\n"
    assert rp.space_masthead(text) == (text, [])


def test_quotations_on_adjacent_lines_get_a_paragraph_each():
    text = ('### A Scene\n\n> "It\'s our time to shine." — Tex\n> "Maybe something\'s been awakened." — the DM\n'
            '> “Too late.” — Ward\n\nAfterwards.\n')
    fixed, notes = rp.separate_quotations(text)
    assert ('> "It\'s our time to shine." — Tex\n>\n> "Maybe something\'s been awakened." — the DM\n>\n'
            '> “Too late.” — Ward\n\nAfterwards.') in fixed
    assert notes == ["2 quotation(s) given a paragraph of their own"]
    assert rp.separate_quotations(fixed) == (fixed, [])


def test_a_quotation_that_runs_over_two_lines_is_not_split():
    text = '> "A long quotation that the writer broke\n> across two lines." — Tex\n'
    assert rp.separate_quotations(text) == (text, [])


def test_an_editorial_note_is_never_split():
    text = ('> *One notes the fondness for cataloguing.*\n> *It is noted without comment. — V.*\n\n'
            '> "A quotation." — Tex\n> *A note directly under it. — P.A.*\n')
    assert rp.separate_quotations(text) == (text, [])


@pytest.fixture
def cast_path(kb_path, docs_dir):
    """A side arc beside the Knowledge Base, and a page for one of its cast."""
    (kb_path.parent / "side-arcs.json").write_text(json.dumps({"arcs": [
        {"id": "hide", "cast": [
            {"character": "Tex", "player": "Topher", "class": "Peace Forged Monk (Open Hand)"},
            {"character": "Shade", "player": "Justin Hale"},
        ]},
        {"id": "toyota-works", "sessions": ["session-67"], "cast": [
            {"character": "Scarlet", "player": "Topher", "page": "/npcs/scarlet"},
            {"character": "Ghost", "player": "Nobody", "page": "/npcs/no-such-page"},
        ]},
    ]}), encoding="utf-8")
    (docs_dir / "npcs" / "scarlet.md").write_text("# Scarlet\n", encoding="utf-8")
    return kb_path


def _present(text):
    return text.split("## Players Present\n", 1)[1].split("\n\n## Plot Events", 1)[0].split("\n")


@pytest.mark.parametrize("written,expected", [
    # The five ways the list was written between Sessions 58 and 71.
    ("- **Justin Hale** as Bru (Felonias Bru)", "- **Justin Hale** as **[Bru](/player-characters/bru)** (Felonias Bru) — Artificer"),
    ("- Justin Hale as Bru", "- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer"),
    ("- Justin Hale (Bru)", "- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer"),
    ("- **Justin Hale** as [Bru](/player-characters/bru) (undercover as \"Kid Sour Patch\")",
     "- **Justin Hale** as **[Bru](/player-characters/bru)** (undercover as \"Kid Sour Patch\") — Artificer"),
    ("- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer, bomb maker",
     "- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer, bomb maker"),
    # What the line says after the name is kept, not replaced by the class.
    ("- Justin Hale as Bru — walking his own trials", "- **Justin Hale** as **[Bru](/player-characters/bru)** — walking his own trials"),
    ("- Justin Hale as Bru, the bomb maker", "- **Justin Hale** as **[Bru](/player-characters/bru)** — the bomb maker"),
    # A character with no page is not linked; one with no class gets none.
    ("- Taylor Ramsey as Silas Fairbanks", "- **Taylor Ramsey** as **Silas Fairbanks** — Rogue"),
    ("- Taylor Ramsey as Silas", "- **Taylor Ramsey** as **Silas** — Rogue"),
    ("- Somebody New as Zed", "- **Somebody New** as **Zed**"),
    # The cast of a side arc.
    ("- Christopher \"Topher\" Hooper as Tex (Texas Instrument 87)",
     "- **Christopher \"Topher\" Hooper** as **Tex** (Texas Instrument 87) — Peace Forged Monk (Open Hand)"),
    ("- Justin Hale as Shade", "- **Justin Hale** as **Shade**"),
    ("- Christopher Hooper as Scarlet", "- **Christopher Hooper** as **[Scarlet](/npcs/scarlet)**"),
    ("- Nobody as Ghost", "- **Nobody** as **Ghost**"),
])
def test_an_attendance_line_is_written_one_way(cast_path, docs_dir, written, expected):
    fixed, notes = rp.format_players_present(_page("***December 11, 2026***", written), cast_path, docs_dir)
    assert _present(fixed) == [expected]
    assert notes == ([] if written == expected else ["Players Present: 1 line(s) put in the standard form"])
    assert rp.format_players_present(fixed, cast_path, docs_dir) == (fixed, [])


@pytest.mark.parametrize("line", [
    "- **Christopher Hooper** (DM)",
    "- Christopher \"Topher\" Hooper as Dungeon Master (voicing Scarlet and additional NPCs)",
    "- Taylor Ramsey as the DM",
    "- **Ohma Kapua** absent this session",
    "- **Ellis Taylor** (Olivia Cooper) absent this session — Olivia rides along in the background",
    "- Scarlet and Finnegan travelled with the party, each as an extra pair of hands.",
    "*(Justin and Ali are away.)*",
])
def test_a_line_that_is_not_player_as_character_is_left_as_written(cast_path, docs_dir, line):
    text = _page("***December 11, 2026***", "- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer\n" + line)
    assert rp.format_players_present(text, cast_path, docs_dir) == (text, [])


def test_a_list_written_as_a_sentence_becomes_bullets(cast_path, docs_dir):
    """Sessions 60 and 62 gave attendance as prose, which the stats page
    cannot read."""
    text = _page("***December 11, 2026***",
                 "Taylor Ramsey (Silas Fairbanks), Justin Hale (Bru), and Topher (DM). "
                 "Ellis Taylor (Olivia Cooper) was absent; Scarlet rode along.")
    fixed, notes = rp.format_players_present(text, cast_path, docs_dir)
    assert _present(fixed) == [
        "- **Taylor Ramsey** as **Silas Fairbanks** — Rogue",
        "- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer",
        "- **Topher** (DM)",
        "",
        "Ellis Taylor (Olivia Cooper) was absent; Scarlet rode along.",
    ]
    assert notes == ["Players Present: 3 line(s) put in the standard form"]
    assert rp.format_players_present(fixed, cast_path, docs_dir) == (fixed, [])


@pytest.mark.parametrize("prose", [
    "The whole table was present, and Scarlet rode along.",
    "Taylor Ramsey (Silas Fairbanks) and Justin Hale (Bru) were present.",
    "Taylor Ramsey (Silas Fairbanks), Justin Hale as Bru.",
])
def test_prose_that_is_not_a_plain_list_is_left_alone(cast_path, docs_dir, prose):
    text = _page("***December 11, 2026***", prose)
    assert rp.format_players_present(text, cast_path, docs_dir) == (text, [])


def test_format_players_present_needs_the_section_and_stops_at_its_end(cast_path, docs_dir):
    assert rp.format_players_present("No such section.\n", cast_path, docs_dir) == ("No such section.\n", [])
    text = _page("***December 11, 2026***") + "\n- Justin Hale as Bru\n"
    assert rp.format_players_present(text, cast_path, docs_dir) == (text, [])


def test_format_players_present_works_without_a_knowledge_base_or_a_cast(tmp_path, docs_dir):
    text = _page("***December 11, 2026***", "- Justin Hale as Bru")
    fixed, _ = rp.format_players_present(text, tmp_path / "missing.md", docs_dir)
    assert _present(fixed) == ["- **Justin Hale** as **Bru**"]


@pytest.mark.parametrize("notes,expected", [
    ('Goblin artificer. ALWAYS "Bru", NEVER "Brew"', "Goblin Artificer"),
    ("Halfling rogue/sorcerer, band manager", "Halfling Rogue/Sorcerer, band manager"),
    ("Bard (College of Glamour). ALWAYS \"Leliana\"", "Bard (College of Glamour)"),
    ("Tortle monk. Joined Session 26", "Tortle Monk"),
    ("", None),
])
def test_the_class_comes_from_the_start_of_the_roster_note(notes, expected):
    assert rp._class_text(notes) == expected


def test_the_guardrails_fix_the_layout_and_are_idempotent(cast_path, docs_dir):
    raw = _page("***December 11, 2026***\n*Compiled by Vellum*", "- Justin Hale (Bru)").replace(
        "Text.", '> "One." — Bru\n> "Two." — Bru\n\n' + "Narrative filler. " * 40)
    args = dict(transcript_date="2026-12-11", podcast_link="", kb_path=cast_path, docs_dir=docs_dir)
    fixed, notes, problems = rp.postprocess_recap(raw, **args)
    assert problems == []
    assert "***December 11, 2026***\n\n*Compiled by Vellum*" in fixed
    assert "- **Justin Hale** as **[Bru](/player-characters/bru)** — Artificer" in fixed
    assert '> "One." — Bru\n>\n> "Two." — Bru' in fixed
    assert len(notes) == 3
    assert rp.postprocess_recap(fixed, **args) == (fixed, [], [])
