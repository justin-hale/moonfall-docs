"""Unit tests for the campaign memory update.

Run with:  python -m pytest scripts/tests/ -q

The memory file is read by the writer of every later recap. These tests pin
how an update is written into it: each part under its own section, a thread's
status line brought up to date, a re-run replacing rather than repeating, and
new names going to the Knowledge Base as unconfirmed spellings exactly once.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import campaign_memory as cm  # noqa: E402

STATE = """# Campaign State

## Session Event Index

### Sessions 53+

**Session 69** – The H.I.D.E. Protocol
Session zero for a side arc.


**Session 70** – Whammed in Moon Tear
H.I.D.E. arrives in Moon Tear.

## Active Plot Threads

### 1. The Stolen Sun
**Status:** Held in Scarlet's Secret Chest (Session 63)
The furnace was a miniature sun.

### 2. Captain Steel
**Status:** Alive (Session 63)
He murdered Leliana's brother.

#### Session 70 Updates
- **Moon Tear investigation** – Active.

## Character Status

### Party Members (Current)

**Bru**: Goblin artificer.

## Key Callbacks & Unresolved Hooks

### Unresolved Plot Threads
1. **George's fate** (Session 63).
"""

UPDATE = {
    "title": "Spine Rip and Soft Shoe",
    "summary": "H.I.D.E. ran down the cultist. They closed the portal with a dance.",
    "plot_threads": ["**Moon Tear investigation** – Completed; the portal is closed."],
    "characters": ["**Shade** – Carried the prisoner in his hollow trunk."],
    "hooks": ["Running joke: Tex's bluff as \"Billy\" at the farm door. Billy is the couple's real son."],
    "status_changes": [{"thread": "1. The Stolen Sun", "status": "Traded to Toyota (Session 71)"}],
    "new_names": [{"name": "Rava", "kind": "npc", "what": "Elven woman of Moon Tear, Elar's wife"}],
}


def answer(**changes):
    return json.dumps({**UPDATE, **changes})


# --------------------------------------------------------------------------- #
#  Reading the model's answer                                                  #
# --------------------------------------------------------------------------- #

def test_the_answer_is_read_with_or_without_wrapping():
    for text in (answer(), "```json\n" + answer() + "\n```", "Here you go:\n" + answer() + "\nDone."):
        assert cm.parse_update(text) == UPDATE


@pytest.mark.parametrize("text", ["", "no json here", "[1, 2]", '{"summary": "  "}', '{"summary": "x", '])
def test_an_answer_with_no_usable_summary_is_an_error(text):
    with pytest.raises(ValueError):
        cm.parse_update(text)


def test_odd_entries_are_dropped_not_trusted():
    update = cm.parse_update(json.dumps({
        "title": '"Quoted"', "summary": "Line one.\nLine two.",
        "plot_threads": ["ok", 7, "", None], "characters": "not a list", "hooks": None,
        "status_changes": [{"thread": "1. The Stolen Sun"}, "x", {"thread": "t", "status": "s"}],
        "new_names": [{"name": "Rava", "kind": "wizard", "what": "x"}, {"kind": "npc"}, "Elar"],
    }))
    assert update["title"] == "Quoted" and update["summary"] == "Line one. Line two."
    assert update["plot_threads"] == ["ok"] and update["characters"] == [] and update["hooks"] == []
    assert update["status_changes"] == [{"thread": "t", "status": "s"}]
    assert update["new_names"] == [{"name": "Rava", "kind": "other", "what": "x"}]


def test_the_schema_names_every_field_the_parser_reads():
    assert set(cm.UPDATE_SCHEMA["required"]) == set(UPDATE)
    assert cm.UPDATE_SCHEMA["additionalProperties"] is False


# --------------------------------------------------------------------------- #
#  Writing it into the memory file                                             #
# --------------------------------------------------------------------------- #

def section(text, heading):
    start = text.index(f"## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else len(text)]


def test_each_part_goes_under_its_own_section():
    new, notes = cm.apply_update(STATE, "Session 71", UPDATE)

    assert notes == []
    index = section(new, "Session Event Index")
    assert index.rstrip().endswith("**Session 71** – Spine Rip and Soft Shoe\n"
                                   "H.I.D.E. ran down the cultist. They closed the portal with a dance.")
    threads = section(new, "Active Plot Threads")
    assert "#### Session 71 Updates\n- **Moon Tear investigation** – Completed; the portal is closed." in threads
    assert "#### Session 71 Updates\n- **Shade** – Carried" in section(new, "Character Status")
    assert "#### Session 71 Updates\n- Running joke: Tex's bluff" in section(new, "Key Callbacks & Unresolved Hooks")
    # Everything that was there is still there.
    for line in STATE.splitlines():
        if line.strip() and not line.startswith("**Status:** Held"):
            assert line in new


def test_a_threads_status_line_is_brought_up_to_date():
    new, _ = cm.apply_update(STATE, "Session 71", UPDATE)
    assert "### 1. The Stolen Sun\n**Status:** Traded to Toyota (Session 71)\nThe furnace" in new
    assert "Held in Scarlet's Secret Chest" not in new
    assert "### 2. Captain Steel\n**Status:** Alive (Session 63)" in new


def test_a_thread_can_be_named_without_its_number_or_exact_case():
    update = {**UPDATE, "status_changes": [{"thread": "captain steel", "status": "Dead (Session 71)"}]}
    new, notes = cm.apply_update(STATE, "Session 71", update)
    assert "### 2. Captain Steel\n**Status:** Dead (Session 71)" in new and notes == []


def test_a_status_change_for_an_unknown_thread_is_reported_not_guessed():
    update = {**UPDATE, "status_changes": [{"thread": "The Missing Moon", "status": "Found (Session 71)"}]}
    new, notes = cm.apply_update(STATE, "Session 71", update)
    assert "Found (Session 71)" not in new
    assert len(notes) == 1 and "The Missing Moon" in notes[0]


def test_empty_parts_add_nothing():
    update = {**UPDATE, "plot_threads": [], "characters": [], "hooks": [], "status_changes": []}
    new, _ = cm.apply_update(STATE, "Session 71", update)
    assert "#### Session 71 Updates" not in new
    assert "**Session 71** – Spine Rip and Soft Shoe" in new


def test_running_the_same_session_again_replaces_its_entries():
    once, _ = cm.apply_update(STATE, "Session 71", UPDATE)
    changed = {**UPDATE, "summary": "A corrected summary.", "characters": []}
    twice, _ = cm.apply_update(once, "Session 71", changed)

    assert twice.count("**Session 71**") == 1 and "A corrected summary." in twice
    assert "They closed the portal with a dance." not in twice
    assert twice.count("#### Session 71 Updates") == 2  # plot threads and hooks; no character entry now
    assert "Carried the prisoner" not in twice
    # Another session's entries are not touched, including one whose number begins the same.
    assert "**Session 70** – Whammed in Moon Tear\nH.I.D.E. arrives in Moon Tear." in twice
    assert "#### Session 70 Updates\n- **Moon Tear investigation** – Active." in twice
    again, _ = cm.apply_update(twice, "Session 71", changed)
    assert again == twice


def test_session_7_does_not_replace_session_70():
    new, _ = cm.apply_update(STATE, "Session 7", {**UPDATE, "status_changes": []})
    assert "**Session 70** – Whammed in Moon Tear" in new and "#### Session 70 Updates" in new


def test_an_interlude_is_filed_as_an_interlude():
    new, _ = cm.apply_update(STATE, "Interlude 17", UPDATE)
    assert "**Interlude 17** – Spine Rip and Soft Shoe" in new and "#### Interlude 17 Updates" in new
    assert "**Session 17**" not in new


def test_a_missing_section_is_created_and_an_empty_file_is_started():
    new, _ = cm.apply_update("# Campaign State\n\n## Session Event Index\n", "Session 1", UPDATE)
    for heading in ("Session Event Index", "Active Plot Threads", "Character Status",
                    "Key Callbacks & Unresolved Hooks"):
        assert f"## {heading}\n" in new
    started, _ = cm.apply_update("", "Session 1", UPDATE)
    assert started.startswith("# Campaign State\n") and "**Session 1** –" in started


# --------------------------------------------------------------------------- #
#  New names                                                                   #
# --------------------------------------------------------------------------- #

RECAP = "Rava met the party. Her husband Elar was vacant. Dr. Ketus was poisoned at Willow Branch farm."
KB = """# Campaign Knowledge Base

## NPCs
| Name | Notes |
|------|-------|
| Ketus | Moon Tear's healer |

## Session Correction Log

### Session 70
- Fixed: something.
"""


def names(*pairs):
    return {"new_names": [{"name": n, "kind": k, "what": f"what {n} is"} for n, k in pairs]}


def test_only_names_the_recap_uses_and_the_knowledge_base_lacks_are_kept():
    update = names(("Rava", "npc"), ("Elar", "npc"), ("Ketus", "npc"), ("Thyra", "npc"),
                   ("rava", "npc"), ("Willow Branch farm", "location"), ("Moon Reach", "location"))
    kept = cm.unknown_names(update, RECAP, KB, also_known=["Willow Branch Farm"])
    # Ketus is in the Knowledge Base, Thyra and Moon Reach are not in the recap,
    # the farm has a wiki page, and "rava" is Rava again.
    assert [n["name"] for n in kept] == ["Rava", "Elar"]


def test_a_name_inside_another_word_is_not_a_mention():
    update = names(("Rem", "npc"))
    assert cm.unknown_names(update, "Rem woke up.", "| Remy | a cat |") != []
    assert cm.unknown_names(update, "They remembered nothing.", "") == []


def test_new_names_go_into_the_knowledge_base_before_the_correction_log():
    kept = cm.unknown_names(names(("Rava", "npc"), ("Elar", "npc")), RECAP, KB)
    new = cm.add_names_to_kb(KB, "Session 70", kept)

    assert new.index(cm.NAMES_HEADING) < new.index("## Session Correction Log")
    assert "**unconfirmed**" in new
    assert "| Rava | NPC | Session 70 | what Rava is |\n| Elar | NPC | Session 70 | what Elar is |" in new
    assert new.endswith("### Session 70\n- Fixed: something.\n")
    # Once listed, a name is known: it is not listed a second time.
    assert cm.unknown_names(names(("Rava", "npc")), RECAP, new) == []


def test_later_names_join_the_same_table():
    first = cm.add_names_to_kb(KB, "Session 70", [{"name": "Rava", "kind": "npc", "what": "a | b"}])
    second = cm.add_names_to_kb(first, "Session 71",
                                [{"name": "Moon Tear", "kind": "location", "what": "farming town"}])
    assert second.count(cm.NAMES_HEADING) == 1 and second.count("| Name | Kind |") == 1
    assert "| Rava | NPC | Session 70 | a / b |\n| Moon Tear | Location | Session 71 | farming town |" in second
    assert second.index("| Moon Tear |") < second.index("## Session Correction Log")


def test_a_knowledge_base_with_no_correction_log_gets_the_section_at_the_end():
    new = cm.add_names_to_kb("# KB\n\n## NPCs\n", "Session 70", [{"name": "Rava", "kind": "npc", "what": "x"}])
    assert new.startswith("# KB\n\n## NPCs\n\n## Names Awaiting Confirmation\n")
    assert new.rstrip().endswith("| Rava | NPC | Session 70 | x |")


def test_no_names_changes_nothing():
    assert cm.add_names_to_kb(KB, "Session 70", []) == KB
    assert cm.format_names([], "Session 70") == ""


def test_the_list_for_the_dm_names_each_one():
    text = cm.format_names([{"name": "Rava", "kind": "npc", "what": "Elar's wife"}], "Session 70")
    assert "New names to confirm (Session 70)" in text and "- **Rava** (npc): Elar's wife" in text


def test_the_prompt_carries_the_whole_recap_and_the_whole_memory():
    recap = "start " + "x" * 30_000 + " the very end of the recap"
    state = "top of the memory " + "y" * 60_000 + " bottom of the memory"
    prompt = cm.build_prompt("Session 71", recap, state, "| Ketus |")
    assert "the very end of the recap" in prompt and "top of the memory" in prompt
    assert "bottom of the memory" in prompt and "| Ketus |" in prompt and "Session 71" in prompt


def test_the_rules_cover_what_the_old_updater_got_wrong():
    for phrase in ("Table talk is not story", "Do not record dice rolls", "Read the whole memory file",
                   "Corrections section"):
        assert phrase in cm.SYSTEM
