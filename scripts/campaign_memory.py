#!/usr/bin/env python3
"""Keeping the campaign's running memory after a recap is published.

Why this was rebuilt
--------------------
`data/campaign-state.md` is read by the writer of every later recap, so an
error in it is repeated for months. The updater that used to write it

- read only the first 12,000 characters of the recap, so the last third of a
  long session never reached the memory;
- was shown only the last 20,000 characters of the memory file, so it could
  not see the plot threads and character entries it was meant to update, and
  recorded as "new" what the file already held;
- recorded a player's bluff as a plot thread (Session 70's "Billy");
- copied dice rolls and damage figures into the memory, where they are no use
  for a callback and were sometimes wrong.

Now the updater reads the whole recap (after the checking pass) and the whole
memory file, returns its update as JSON, and this module puts each part where
it belongs. It can change the `**Status:**` line of an existing thread, which
the old one could not. It also lists the names in the recap that the Knowledge
Base does not hold yet: those go into the Knowledge Base under "Names Awaiting
Confirmation", marked as unconfirmed spellings, and onto the run's summary for
the DM.

Nothing here calls a model. The caller makes the call and hands over the text.
"""

import json
import re

KINDS = ("npc", "location", "organization", "item", "other")

UPDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "plot_threads": {"type": "array", "items": {"type": "string"}},
        "characters": {"type": "array", "items": {"type": "string"}},
        "hooks": {"type": "array", "items": {"type": "string"}},
        "status_changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"thread": {"type": "string"}, "status": {"type": "string"}},
                "required": ["thread", "status"],
                "additionalProperties": False,
            },
        },
        "new_names": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "what": {"type": "string"},
                },
                "required": ["name", "kind", "what"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "summary", "plot_threads", "characters", "hooks", "status_changes", "new_names"],
    "additionalProperties": False,
}

# Which part of the update goes under which "## " section of the memory file.
SECTIONS = (
    ("plot_threads", "Active Plot Threads"),
    ("characters", "Character Status"),
    ("hooks", "Key Callbacks & Unresolved Hooks"),
)
INDEX_SECTION = "Session Event Index"
NAMES_HEADING = "## Names Awaiting Confirmation"
NAMES_INTRO = (
    "Names that recaps have used and this file did not yet list, spelled as the recap spelled them. "
    "Every spelling here is **unconfirmed**: the captions guess at names. Recaps keep to the spelling "
    "in this table so that it at least stays the same from week to week. When the DM confirms or "
    "corrects one, move it to the table above that fits it (with the wrong spellings as aliases) and "
    "delete its row here.")
NAMES_HEADER = ("| Name | Kind | First seen | What the recap says |\n"
                "|------|------|------------|---------------------|")

SYSTEM = """You keep the running memory of a tabletop role-playing campaign, "Moonfall Sessions". After each session you are given the published recap and the whole memory file, and you return what should be added to the memory.

The memory is read by the writer of every later recap, so an error here is repeated for months. Record only what the recap states happened in the world of the game.

Rules:
- Use only facts the recap states. Do not infer, speculate or tidy up.
- The recap is framed as an in-world publication. Ignore its byline, its editorial notes (italic blockquotes signed with a sigil) and any Corrections section: they are commentary on the writing, not events.
- Read the whole memory file before you write. Do not repeat what it already records. If the session moves on a thread the memory already has, name that thread as the memory names it and say what changed; do not present it as new. If the session contradicts an earlier entry, say so plainly ("supersedes the Session 70 entry: ...").
- Table talk is not story. A bluff, a joke, a rules discussion or an improvised bit is not a plot thread and not a fact about a character. Leave it out. If the table is likely to call back to it, put it under hooks and label it as what it is ("Running joke: ...", "Bluff: ..."), saying whose it was and that it is not true in the world.
- Do not record dice rolls, DCs, hit points or damage figures. Record what happened as a result.
- The campaign has a main party and side arcs with other characters and another DM. Make clear which group an entry is about, as the recap does.
- Write each entry so that it can be understood on its own months later: name people and places in full, and give the session.

What to return (JSON):
- "title": the recap's title, without its number.
- "summary": 2 to 4 sentences for the Session Event Index: what happened, in order, and how the session ended.
- "plot_threads": one string per thread that moved, in the form "**Thread name** – what changed and where it stands now." Empty if nothing moved.
- "characters": one string per character whose situation changed (a player character or a named NPC), in the form "**Name** – what changed." Lasting changes only: where they are, what they hold, what they know, who they are bound to, whether they live. Empty if none.
- "hooks": unresolved questions and callback opportunities this session opened, one string each. Empty if none.
- "status_changes": for a numbered thread under "## Active Plot Threads" whose "**Status:**" line this session makes out of date, give "thread" (the thread's heading exactly as the memory file has it, without the "###") and "status" (the new status line: a short phrase ending with the session in parentheses). Empty if none.
- "new_names": every proper name in the recap for a person, a place, a group or a named item that is in neither the Knowledge Base names you are given nor its "Names Awaiting Confirmation" table. Spell each exactly as the recap spells it. "kind" is npc, location, organization, item or other. "what" is 5 to 12 words on who or what it is. Leave out the players' own names, rules terms (spells, classes, kinds of monster), real-world references, and names that only exist inside a joke or a bluff."""


def build_prompt(label, recap_text, state_text, names_reference):
    """The user prompt: the names already known, the whole memory, the whole recap."""
    return f"""## Knowledge Base names

{names_reference.strip() or "(none available)"}

## The memory file as it stands (whole)

{state_text.strip() or "(empty)"}

## Published recap of {label}

{recap_text.strip()}"""


def _strings(value):
    if not isinstance(value, list):
        return []
    return [" ".join(str(item).split()) for item in value if isinstance(item, str) and item.strip()]


def parse_update(response_text):
    """The updater's JSON, tolerating a code fence or stray prose around it.

    Raises ValueError when there is no usable update (no summary).
    """
    text = (response_text or "").strip()
    fence = re.match(r"^```[\w-]*\n(.*?)\n?```\s*$", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("the memory update is not JSON")
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise ValueError(f"the memory update is not JSON ({e})")
    if not isinstance(data, dict):
        raise ValueError("the memory update is not a JSON object")
    summary = " ".join(str(data.get("summary") or "").split())
    if not summary:
        raise ValueError("the memory update has no summary")
    status_changes = []
    for change in data.get("status_changes") or []:
        if isinstance(change, dict) and str(change.get("thread") or "").strip() \
                and str(change.get("status") or "").strip():
            status_changes.append({"thread": " ".join(str(change["thread"]).split()),
                                   "status": " ".join(str(change["status"]).split())})
    names = []
    for item in data.get("new_names") or []:
        if isinstance(item, dict) and str(item.get("name") or "").strip():
            kind = item.get("kind") if item.get("kind") in KINDS else "other"
            names.append({"name": " ".join(str(item["name"]).split()), "kind": kind,
                          "what": " ".join(str(item.get("what") or "").split())})
    return {
        "title": " ".join(str(data.get("title") or "").split()).strip('"'),
        "summary": summary,
        "plot_threads": _strings(data.get("plot_threads")),
        "characters": _strings(data.get("characters")),
        "hooks": _strings(data.get("hooks")),
        "status_changes": status_changes,
        "new_names": names,
    }


# --------------------------------------------------------------------------- #
#  Writing the update into the memory file                                     #
# --------------------------------------------------------------------------- #

def _section_span(lines, heading):
    """(start, end) line indexes of the "## heading" section, or None."""
    start = next((i for i, line in enumerate(lines) if line.strip() == f"## {heading}"), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def _drop_block(lines, start, end, is_first, is_boundary):
    """Remove, within lines[start:end], a block that begins at the line
    *is_first* accepts and runs until the next line *is_boundary* accepts.
    Returns the new list and the new end."""
    first = next((i for i in range(start + 1, end) if is_first(lines[i])), None)
    if first is None:
        return lines, end
    last = next((i for i in range(first + 1, end) if is_boundary(lines[i])), end)
    # Take the blank lines before the block with it, so none pile up.
    while first - 1 > start and not lines[first - 1].strip():
        first -= 1
    return lines[:first] + lines[last:], end - (last - first)


def _append_to_section(lines, heading, block):
    """Add *block* (a list of lines) at the end of the "## heading" section,
    creating the section at the end of the file if it is missing."""
    span = _section_span(lines, heading)
    if span is None:
        while lines and not lines[-1].strip():
            lines = lines[:-1]
        return lines + ["", f"## {heading}", ""] + block + [""]
    start, end = span
    body_end = end
    while body_end - 1 > start and not lines[body_end - 1].strip():
        body_end -= 1
    return lines[:body_end] + ["", ""] + block + [""] + lines[end:]


def _normal(heading):
    return re.sub(r"[^a-z0-9]+", " ", heading.lower()).strip()


def apply_update(state_text, label, update):
    """Put *update* (from parse_update) into the memory file's text.

    Returns (new_text, notes). *label* is "Session 71" or "Interlude 17".
    Applying the same session twice replaces its entries, so a re-run does
    not leave two copies. *notes* lists what could not be applied.
    """
    notes = []
    lines = state_text.rstrip("\n").split("\n") if state_text.strip() else ["# Campaign State"]
    entry_start = re.compile(rf"^\*\*{re.escape(label)}\*\*(?!\w)")
    updates_heading = f"#### {label} Updates"

    # Session Event Index: one paragraph per session.
    span = _section_span(lines, INDEX_SECTION)
    if span:
        lines, _ = _drop_block(lines, span[0], span[1], lambda l: bool(entry_start.match(l)),
                               lambda l: not l.strip() or l.startswith("#"))
    title = f" – {update['title']}" if update.get("title") else ""
    lines = _append_to_section(lines, INDEX_SECTION, [f"**{label}**{title}", update["summary"]])

    for key, heading in SECTIONS:
        span = _section_span(lines, heading)
        if span:
            lines, _ = _drop_block(lines, span[0], span[1], lambda l: l.strip() == updates_heading,
                                   lambda l: l.startswith("#"))
        items = update.get(key) or []
        if items:
            lines = _append_to_section(lines, heading, [updates_heading] + [f"- {item}" for item in items])

    # Status lines of the numbered threads.
    for change in update.get("status_changes") or []:
        span = _section_span(lines, "Active Plot Threads")
        wanted = _normal(change["thread"])
        found = None
        if span:
            for i in range(span[0] + 1, span[1]):
                if not lines[i].startswith("### "):
                    continue
                heading = _normal(lines[i][4:])
                # "6 the stolen sun", with or without its number.
                if heading == wanted or re.sub(r"^\d+ ", "", heading) == re.sub(r"^\d+ ", "", wanted):
                    found = i
                    break
        status_at = None
        if found is not None:
            for i in range(found + 1, min(found + 4, len(lines))):
                if lines[i].startswith("**Status:**"):
                    status_at = i
                    break
                if lines[i].strip():
                    break
        if status_at is None:
            notes.append(f"status change for \"{change['thread']}\" was not applied: "
                         "no such thread with a Status line")
            continue
        lines[status_at] = f"**Status:** {change['status']}"

    return "\n".join(lines).rstrip("\n") + "\n", notes


# --------------------------------------------------------------------------- #
#  New names                                                                   #
# --------------------------------------------------------------------------- #

def _mentions(text, name):
    return re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text, re.I) is not None


def unknown_names(update, recap_text, kb_text, also_known=()):
    """The updater's new names, kept only if they are really in the recap and
    really absent from the Knowledge Base (and from *also_known*, e.g. the
    titles of the wiki pages). One entry per name."""
    kept, seen = [], set()
    for item in update.get("new_names") or []:
        name = item["name"].strip().strip("*\"'")
        key = name.lower()
        if len(name) < 2 or key in seen:
            continue
        if not _mentions(recap_text, name):
            continue  # not a name the recap uses
        if _mentions(kb_text, name) or any(key == str(k).lower() for k in also_known):
            continue
        seen.add(key)
        kept.append({"name": name, "kind": item["kind"], "what": item["what"]})
    return kept


def _cell(text):
    return " ".join(str(text).split()).replace("|", "/")


def add_names_to_kb(kb_text, label, names):
    """Add *names* to the Knowledge Base's "Names Awaiting Confirmation"
    table, creating the section (before the Session Correction Log, or at the
    end) the first time. Returns the new text; unchanged when *names* is
    empty."""
    if not names:
        return kb_text
    kind_label = {"npc": "NPC", "location": "Location", "organization": "Organization",
                  "item": "Item", "other": "Other"}
    rows = [f"| {_cell(n['name'])} | {kind_label[n['kind']]} | {label} | {_cell(n['what'])} |" for n in names]
    lines = kb_text.rstrip("\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip() == NAMES_HEADING), None)
    if start is None:
        section = [NAMES_HEADING, "", NAMES_INTRO, "", *NAMES_HEADER.split("\n"), *rows, ""]
        log = next((i for i, line in enumerate(lines) if line.startswith("## Session Correction Log")), None)
        if log is None:
            return "\n".join(lines + [""] + section)
        return "\n".join(lines[:log] + section + lines[log:]) + "\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    last_row = max((i for i in range(start, end) if lines[i].lstrip().startswith("|")), default=None)
    if last_row is None:  # the section lost its table: put one back
        insert_at = end
        while insert_at - 1 > start and not lines[insert_at - 1].strip():
            insert_at -= 1
        new = ["", *NAMES_HEADER.split("\n"), *rows]
        return "\n".join(lines[:insert_at] + new + lines[insert_at:]) + "\n"
    return "\n".join(lines[:last_row + 1] + rows + lines[last_row + 1:]) + "\n"


def format_names(names, label):
    """The week's new names as a short markdown list for the DM."""
    if not names:
        return ""
    lines = [f"### New names to confirm ({label})", "",
             "The recap uses these names and the Knowledge Base did not have them. They are spelled as "
             "the captions gave them. Confirm or correct each one; they are in "
             "`data/campaign-kb.md` under \"Names Awaiting Confirmation\".", ""]
    lines += [f"- **{n['name']}** ({n['kind']}): {n['what']}" for n in names]
    return "\n".join(lines) + "\n"


def format_update(label, update, names, notes=()):
    """A readable account of an update, for a dry run's output."""
    lines = [f"# Memory update: {label}", "",
             f"**{label}**" + (f" – {update['title']}" if update.get("title") else ""), update["summary"], ""]
    for key, heading in SECTIONS:
        lines += [f"## {heading}", ""]
        lines += [f"- {item}" for item in update.get(key) or []] or ["(nothing)"]
        lines.append("")
    lines += ["## Status lines changed", ""]
    lines += [f"- {c['thread']}: {c['status']}" for c in update.get("status_changes") or []] or ["(none)"]
    lines += ["", "## New names (not in the Knowledge Base)", ""]
    lines += [f"- **{n['name']}** ({n['kind']}): {n['what']}" for n in names] or ["(none)"]
    if notes:
        lines += ["", "## Could not be applied", ""] + [f"- {note}" for note in notes]
    return "\n".join(lines).rstrip() + "\n"
