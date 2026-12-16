#!/usr/bin/env python3
"""The checking pass: a second read of a recap draft against the transcript.

Why this exists
---------------
The recap used to be written in one pass and published as written. The first
recaps of Sessions 70 and 71 each needed about two dozen corrections: damage
credited to the wrong blow, one character's deed entered under another's
name, quotations under the wrong speaker, a player's bluff recorded as plot.
Every one of them was checkable against the transcript; nothing checked.

Now a second model call reads the transcript and the draft side by side and
returns corrections. It does not rewrite the recap. It returns a list of exact
replacements, each with the transcript evidence for it, and this module
applies them. So:

- text the checker did not flag stays byte for byte as the writer wrote it
  (the persona's voice, the byline and the editorial notes included);
- every change is on record with its reason and where in the recording the
  evidence is, and that record is saved beside the recap for the DM;
- a replacement that does not match the draft exactly once is not applied
  and is reported instead.

`scripts/quote_check.py` runs before the pass (its findings are handed to the
checker) and again after it; quotations still at fault get one short repair
call. Whatever is left is listed in the saved record.

A failure anywhere in here must never cost a recap: the caller publishes the
unchecked draft and says so.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import quote_check  # noqa: E402  (local module)
from recap_postprocess import (  # noqa: E402  (local module)
    ATTENDANCE_HEADING_RE,
    PLOT_HEADING_RE,
    split_frontmatter,
)

CATEGORIES = ("number", "attribution", "quote", "order", "name", "table-talk",
              "invention", "consistency", "other")

EDITS_SCHEMA = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "find": {"type": "string"},
                    "replace": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "reason": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["find", "replace", "category", "reason", "evidence"],
                "additionalProperties": False,
            },
        },
        "notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["edits", "notes"],
    "additionalProperties": False,
}

# How the checker marks a remark about an earlier session's notes (see
# CHECK_SYSTEM); format_record lists those under a heading of their own.
FEEDBACK_PREFIX = "FEEDBACK ON EARLIER NOTES:"

# The rules the writer is given, and the checker holds the draft to. One
# text, so the two can never drift apart.
WRITING_RULES = """\
- NUMBERS. Print a roll, a damage figure, a DC or a hit-point total only for a moment that stands out (a critical, a natural 1, the blow that ends a fight, a save that decides a scene), and only when the transcript ties that number to that action: the same speaker's turn, or the DM confirming it straight after. Never print a running total as if it were one blow, and never pair one attack's to-hit with another attack's damage. If you cannot tell whose number it is or what it was for, tell the outcome and leave the number out. A recap with five numbers that are right is better than one with thirty of which six are wrong.
- QUOTATIONS. A quotation is one person's words from one turn of the transcript. You may drop filler ("um", a false start, a repeated word) and fix punctuation; you may not join two turns, join two speakers, complete a sentence the speaker left unfinished, or change what was meant. Credit it to who said it: the character for a player's line, the NPC for a line the DM spoke as that NPC, "the DM" for the DM's own narration or table remarks. Place it in the scene where it was said. If a good line does not survive these rules, describe it in prose without quotation marks.
- WHO DID WHAT. Before crediting an action, a kill, a spell, a skill check or a decision to a character, find the turn where that player says they do it or the DM says it happens. Players talk over each other and finish each other's sentences; the character named nearest to an event is not necessarily the one who did it.
- ORDER. Tell events in the order they happened at the table. Do not move a line, a roll or a discovery to a scene where it fits the story better.
- TABLE TALK IS NOT STORY. Jokes between players, rules questions, the DM thinking aloud, and banter before the game starts are not events in the world. When the DM changes a ruling mid-sentence, the last version stated is what happened. When a character is plainly bluffing, improvising or joking, report it as a bluff or a joke; never record its content as fact, and never open a plot thread on it.
- NAMES. Use the Knowledge Base spelling for anything it lists. For a new name, use the spelling the DM gives if they spell it aloud; use the official spelling for D&D monsters, spells and gods (the captions mangle them); otherwise choose the plainest spelling and use the same one throughout. Do not invent a name for a place, a person or a thing the table never named: describe it instead. People misspeak: if a name turns up once in a role that the rest of the session gives to someone else (the DM calling one villager by another's name for a line), it is a slip, and the name the rest of the session uses is the right one.
- NOTHING THAT IS NOT IN THE TRANSCRIPT. No invented motives, scenery, reactions or connecting events, however plausible. A session that stops mid-scene ends mid-scene.
- CLOSING SECTIONS. Notable Character Moments, Themes, Session MVP, the description and summary, and any editorial note may refer only to events told in Plot Events, and must agree with how Plot Events tells them."""

CHECK_SYSTEM = f"""You are the fact-checker for the session recaps of a tabletop role-playing campaign, "Moonfall Sessions". A writer has drafted a recap from the transcript of a session. You are given the transcript and the draft. Find every place where the draft disagrees with the transcript and return the corrections.

The transcript is the only source of truth. It comes from automatic captions, so individual words are sometimes misheard (names of monsters, spells and people above all), but who spoke, in what order, and the numbers they said are reliable. Each paragraph is one speaker's turn, labelled with the player's name as it appears in the call and, where available, the time it began.

## What the draft must satisfy

{WRITING_RULES}

## How to check

Go through the draft's Plot Events passage by passage, in order, and for each passage find the stretch of transcript it describes. Check, against the words in the transcript:
1. every number, and that it belongs to the action it is printed with;
2. every credit: who acted, who rolled, who struck the killing blow, who cast, who carried, who said;
3. every quotation: the words, the speaker, and that it is placed in the scene where it was said;
4. the order of events within the scene and between scenes;
5. every name and identity (which NPC is which, who holds a title or nickname);
6. that nothing is reported as an in-world fact that was a joke, a bluff, table talk or a ruling the DM then revised;
7. that nothing was invented.
Then check the Players Present list against who actually speaks in the transcript, and check that the closing sections, the description and summary, and any editorial note agree with the corrected Plot Events.

Before you conclude that something was not said or did not happen, search the whole transcript for it, not only the scene where the draft puts it: the draft may have the right event in the wrong place.

The draft was written with the campaign's running memory, which you do not have. A reference to an earlier session (who someone is, what happened before, where a symbol or a name was last seen) is not an invention just because this transcript does not contain it. Leave it, unless this transcript contradicts it. What you are checking is the account of this session.

You are also given the result of an automatic check of the draft's quotations. Every quotation it flags must be dealt with: fix the words, fix the credit, move it, or remove it.

## What to return

Return corrections as exact text replacements.
- "find" is copied character for character from the draft. Make it long enough to occur exactly once in the draft: a whole sentence, or a whole paragraph when several things in it are wrong. Do not let two edits overlap.
- "replace" is what should stand there instead, written in the draft's own voice and style so it reads as part of the same piece. To remove something, give an empty string, and include in "find" any lead-in that would be left dangling.
- "category" is the kind of error. "reason" says in one sentence what was wrong. "evidence" gives the time and the transcript words that settle it.
- Change only what is wrong. Do not improve style, shorten, reorder for effect or adjust tone. The draft is written in character by a fictional staff writer of an in-world publication: keep that voice in anything you rewrite. Editorial notes (italic blockquotes signed with a sigil such as "— V." or "— P.A.") comment on the writing; change one only if it refers to an event the draft got wrong, and keep its voice and its signature.
- Do not touch the frontmatter keys title, date, author or beat, the date line, the byline, or any "##" section heading. A "###" scene heading may be reworded only if it states something false; do not add or remove scenes.
- If the transcript neither confirms nor contradicts a claim, leave it and say so in "notes". Use "notes" also for anything the DM should look at: a name whose spelling you could not settle, a passage the captions garbled.
- The table sometimes opens a session by pointing out mistakes in the notes of an earlier one. If anyone does so in roughly the first ten minutes of this transcript, add one entry to "notes" for each remark, beginning with the words "FEEDBACK ON EARLIER NOTES:" and giving who said it, the time, which session it is about if they say, and what they said was wrong. Report it only; it is not a correction to this draft.
- If the draft is right, return no edits. An honest "nothing to correct" is a good answer; an invented correction is worse than a missed one."""

REPAIR_SYSTEM = """You are finishing the fact-check of a session recap for a tabletop role-playing campaign. A first pass has already corrected the draft against the transcript. Two kinds of item are left, listed below the recap: quotations that an automatic check still cannot find in the transcript as one person's words under the credited name, and corrections from the first pass that could not be applied because their "find" text did not match the recap exactly once.

Return exact text replacements, as before: "find" copied character for character from the recap as it stands now and occurring exactly once, "replace" in the recap's own voice.
- For a quotation: use the transcript excerpt given with it. If the words are there under another speaker, fix the credit. If they can be made exact from one speaker's turn, make them exact. Otherwise remove the quotation marks and tell it in prose, or remove the line together with any lead-in that would dangle. Never keep a quotation you cannot make exact.
- For a correction that did not apply: find the passage it meant in the recap as it stands and re-issue it, if it is still needed.
Change nothing else. If nothing needs changing, return no edits."""


# --------------------------------------------------------------------------- #
#  Applying edits                                                              #
# --------------------------------------------------------------------------- #

_SIGNED_NOTE_RE = re.compile(r"^>\s*\*.*[—–-]\s*[A-Z][A-Za-z.]*\.?\*\s*$", re.M)
_PROTECTED_LINE_RE = re.compile(r"^(?:(?:title|date|author|beat):.*|\*\*\*.+\*\*\*\s*|#{1,2} .*)$", re.M)
_SUBHEADING_RE = re.compile(r"^#{3,6} .*$", re.M)
# Everything between the date line and the first section: the byline and any
# line the persona adds under it. No fact of the session lives there.
_MASTHEAD_RE = re.compile(r"^\*\*\*.+\*\*\*[ \t]*\n(.*?)(?=^## )", re.M | re.S)


def _loose_pattern(find):
    """A regex for *find* that forgives whitespace and typographic variants.

    Models copy text faithfully but will straighten a curly quote or reflow
    a line; none of that changes which passage was meant.
    """
    out = []
    for token in re.findall(r"\s+|[\"“”]|['‘’]|[—–-]|…|\.\.\.|.", find, re.S):
        if token.isspace():
            out.append(r"\s+")
        elif token in "\"“”":
            out.append("[\"“”]")
        elif token in "'‘’":
            out.append("['‘’]")
        elif token in "—–-":
            out.append("[—–-]")
        elif token in ("…", "..."):
            out.append(r"(?:…|\.\.\.)")
        else:
            out.append(re.escape(token))
    return "".join(out)


def _structure(text):
    """The parts of a recap no edit may remove or damage."""
    frontmatter, body = split_frontmatter(text)
    return {
        "frontmatter": frontmatter is not None,
        "protected": tuple(m.group(0).strip() for m in _PROTECTED_LINE_RE.finditer(text)),
        "byline": (_MASTHEAD_RE.search(text) or [None, ""])[1].strip(),
        # A scene heading may be reworded (it can state something false), but
        # scenes may not be added or dropped.
        "subheadings": len(_SUBHEADING_RE.findall(text)),
        "signed_notes": len(_SIGNED_NOTE_RE.findall(text)),
        "attendance": bool(ATTENDANCE_HEADING_RE.search(body or "")),
        "plot": bool(PLOT_HEADING_RE.search(body or "")),
    }


def apply_edits(text, edits):
    """Apply *edits* in order. Returns (new_text, applied, rejected).

    Each applied entry is the edit plus "was" (the exact text replaced);
    each rejected entry is the edit plus "problem". An edit is rejected,
    and the text left as it was, when its "find" does not occur exactly
    once, when it changes nothing, or when applying it would damage the
    recap's structure (the title, date, author and beat keys, the date line,
    the byline under it, a section heading, the number of scenes, an
    editorial note's signature).
    """
    applied, rejected = [], []
    for edit in edits:
        find = (edit.get("find") or "")
        replace = edit.get("replace") or ""
        if not find.strip():
            rejected.append({**edit, "problem": "empty find"})
            continue
        count = text.count(find)
        span = None
        if count == 1:
            start = text.index(find)
            span = (start, start + len(find))
        elif count == 0:
            matches = list(re.finditer(_loose_pattern(find.strip()), text))
            if len(matches) == 1:
                span = matches[0].span()
            else:
                rejected.append({**edit, "problem": (
                    "find text is not in the recap" if not matches
                    else f"find text matches {len(matches)} places")})
                continue
        else:
            rejected.append({**edit, "problem": f"find text occurs {count} times"})
            continue

        was = text[span[0]:span[1]]
        if was == replace:
            rejected.append({**edit, "problem": "changes nothing"})
            continue
        candidate = text[:span[0]] + replace + text[span[1]:]
        # Removing a whole line leaves a blank one; tidy what the edit made.
        candidate = re.sub(r"\n{3,}", "\n\n", candidate)
        before, after = _structure(text), _structure(candidate)
        if after != before:
            damaged = [key for key in before if before[key] != after[key]]
            rejected.append({**edit, "problem": "would alter protected text (" + ", ".join(damaged) + ")"})
            continue
        text = candidate
        applied.append({**edit, "was": was})
    return text, applied, rejected


def parse_edits(response_text):
    """The checker's JSON, tolerating a code fence or stray prose around it."""
    text = response_text.strip()
    fence = re.match(r"^```[\w-]*\n(.*?)\n?```\s*$", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("the checker did not return JSON")
        data = json.loads(text[start:end + 1])
    if not isinstance(data, dict) or not isinstance(data.get("edits", []), list):
        raise ValueError("the checker's JSON has no list of edits")
    edits = []
    for edit in data.get("edits", []):
        if isinstance(edit, dict) and isinstance(edit.get("find"), str) and isinstance(edit.get("replace"), str):
            edits.append({
                "find": edit["find"], "replace": edit["replace"],
                "category": edit.get("category") if edit.get("category") in CATEGORIES else "other",
                "reason": str(edit.get("reason", "")).strip(),
                "evidence": str(edit.get("evidence", "")).strip(),
            })
    notes = [str(n).strip() for n in data.get("notes", []) if str(n).strip()] \
        if isinstance(data.get("notes", []), list) else []
    return edits, notes


# --------------------------------------------------------------------------- #
#  Prompts                                                                     #
# --------------------------------------------------------------------------- #

def cast_lines(cast):
    """Who plays whom, as a list for the checker. Empty when nothing is known."""
    characters, dm_speakers = cast or ({}, set())
    by_label = {}
    for name, label in characters.items():
        by_label.setdefault(label, []).append(name)
    lines = []
    for label in sorted(by_label):
        # The longest form of each name says the most ("texas instrument 87").
        names = sorted(by_label[label], key=lambda n: (-len(n), n))
        full = [n for n in names if not any(n != other and other.startswith(n + " ") for other in names)]
        lines.append(f"- {label} plays {' / '.join(n.title() for n in full)}")
    if dm_speakers:
        lines.append(f"- {' / '.join(sorted(dm_speakers))} is running the game: the DM's narration "
                     "and every NPC's lines are under this name")
    return "\n".join(lines)


def build_check_prompt(transcript_text, draft, names_reference, quote_report, cast=None):
    quotes = quote_report.strip() or "The automatic check found nothing wrong with the draft's quotations."
    who = cast_lines(cast)
    who_section = "" if not who else f"""## Who is who in the transcript

Worked out from the draft's Players Present list and the campaign's records. If the transcript shows otherwise, trust the transcript and correct the draft.

{who}

"""
    return f"""## Names (from the campaign Knowledge Base)

{names_reference.strip() or "(none available)"}

{who_section}## Transcript

{transcript_text.strip()}

## Automatic quotation check of the draft

{quotes}

## The draft recap

{draft}"""


def build_repair_prompt(recap, quote_problems, rejected):
    parts = ["## The recap as it stands", "", recap, "", "## Quotations still at fault", ""]
    if quote_problems:
        for finding in quote_problems:
            credit = f" — {finding.who}" if finding.who else ""
            parts.append(f"- line {finding.line}: \"{finding.quote}\"{credit}")
            parts.append(f"  - problem: {finding.status.replace('_', ' ')}"
                         + (f" ({finding.detail})" if finding.detail else "")
                         + (f"; {finding.out_of_order}" if finding.out_of_order else ""))
            if finding.said_text:
                parts.append(f"  - transcript: {finding.said_text[:1200]}")
            else:
                parts.append("  - transcript: nothing like it was found")
    else:
        parts.append("(none)")
    parts += ["", "## Corrections that could not be applied", ""]
    if rejected:
        for edit in rejected:
            parts.append(f"- problem: {edit['problem']}")
            parts.append(f"  - find: {json.dumps(edit['find'], ensure_ascii=False)}")
            parts.append(f"  - replace: {json.dumps(edit['replace'], ensure_ascii=False)}")
            parts.append(f"  - reason: {edit.get('reason', '')}")
    else:
        parts.append("(none)")
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
#  The pass                                                                    #
# --------------------------------------------------------------------------- #

class CheckResult:
    """Everything the pass did, for the log and the saved record."""

    def __init__(self, text):
        self.text = text            # the recap after the pass
        self.ran = False            # the checker answered and its edits were read
        self.error = ""             # why it did not, if it did not
        self.applied = []
        self.rejected = []
        self.notes = []
        self.quotes_before = []
        self.quotes_after = []
        self.repaired = False

    @property
    def quote_problems(self):
        return [f for f in self.quotes_after if f.is_problem]


def _quote_findings(recap_text, turns, cast):
    if not turns:
        return []
    characters, dm_speakers = cast
    return quote_check.check_quotes(recap_text, turns, characters, dm_speakers)


def run_check(draft, transcript_text, turns, cast, names_reference, call_model, repair=True):
    """Check *draft* against the transcript and return a CheckResult.

    *call_model(system, user, repair)* makes the model call and returns its
    text; it is the caller's, so this module knows nothing about models,
    keys or retries. *turns* and *cast* feed the quotation check (pass an
    empty list to skip it). Exceptions from *call_model* are caught: the
    result then carries the unchanged draft and the error.
    """
    result = CheckResult(draft)
    result.quotes_before = _quote_findings(draft, turns, cast)
    report = quote_check.format_findings(result.quotes_before, only_problems=True)

    try:
        answer = call_model(
            CHECK_SYSTEM, build_check_prompt(transcript_text, draft, names_reference, report, cast), False)
        edits, notes = parse_edits(answer)
    except Exception as e:  # the checked recap is a bonus; the draft still publishes
        result.error = f"{type(e).__name__}: {e}"
        result.quotes_after = result.quotes_before
        return result

    result.ran = True
    result.notes = notes
    result.text, result.applied, result.rejected = apply_edits(draft, edits)
    result.quotes_after = _quote_findings(result.text, turns, cast)

    hard = [f for f in result.quote_problems if not f.inline]
    if repair and (hard or result.rejected):
        try:
            answer = call_model(REPAIR_SYSTEM, build_repair_prompt(result.text, hard, result.rejected), True)
            edits, notes = parse_edits(answer)
            result.repaired = True
            result.text, applied, rejected = apply_edits(result.text, edits)
            result.applied += applied
            # What the first pass could not apply has had its second chance.
            result.rejected = rejected
            result.notes += notes
            result.quotes_after = _quote_findings(result.text, turns, cast)
        except Exception as e:
            result.notes.append(f"The repair call failed ({type(e).__name__}: {e}); "
                                "the items it was for are listed below as they stood.")
    return result


# --------------------------------------------------------------------------- #
#  The saved record                                                            #
# --------------------------------------------------------------------------- #

def _quoted(text, limit=700):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + " […]"


def format_record(title, result):
    """The markdown record of a checking pass, saved beside the recap."""
    lines = [f"# Checking pass: {title}", ""]
    if not result.ran:
        lines += ["The checking pass did not run, so the recap was published as first written.",
                  "", f"Reason: {result.error}", ""]
    else:
        lines += [f"The checker made **{len(result.applied)}** correction(s) to the draft before it was "
                  "published. Each is listed with the reason and the place in the recording that settles it. "
                  "Everything not listed here is as the writer wrote it.", ""]
    problems = result.quote_problems
    if problems:
        lines += [f"**{len(problems)} quotation(s) still need a look** (see the end).", ""]
    feedback = [n[len(FEEDBACK_PREFIX):].strip() for n in result.notes if n.startswith(FEEDBACK_PREFIX)]
    if feedback:
        lines += ["## Feedback on earlier notes, heard at the start of this recording", "",
                  "Someone at the table pointed out a mistake in an earlier recap. Nothing has been changed: "
                  "check each one and run `/fix-notes` on the session it is about.", ""]
        lines += [f"- {item}" for item in feedback] + [""]

    if result.applied:
        counts = {}
        for edit in result.applied:
            counts[edit["category"]] = counts.get(edit["category"], 0) + 1
        lines += ["By kind: " + ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items(), key=lambda kv: -kv[1])),
                  "", "## Corrections", ""]
        for number, edit in enumerate(result.applied, start=1):
            lines += [f"### {number}. {edit['category']}", "",
                      f"- **Was:** {_quoted(edit['was'])}",
                      f"- **Now:** {_quoted(edit['replace']) if edit['replace'].strip() else '(removed)'}",
                      f"- **Why:** {edit['reason']}",
                      f"- **Evidence:** {_quoted(edit['evidence'], 500)}", ""]

    if result.rejected:
        lines += ["## Corrections the checker asked for that could not be applied", "",
                  "The text it wanted to replace was not found exactly once in the recap, so nothing was "
                  "changed. These may still be real errors.", ""]
        for edit in result.rejected:
            lines += [f"- **{edit['category']}** ({edit['problem']}): {edit['reason']}",
                      f"  - wanted to replace: {_quoted(edit['find'], 300)}",
                      f"  - with: {_quoted(edit['replace'], 300) if edit['replace'].strip() else '(nothing)'}",
                      f"  - evidence: {_quoted(edit['evidence'], 300)}"]
        lines.append("")

    other_notes = [n for n in result.notes if not n.startswith(FEEDBACK_PREFIX)]
    if other_notes:
        lines += ["## Checker's notes", ""] + [f"- {note}" for note in other_notes] + [""]

    if result.quotes_after:
        counts = quote_check.summarize(result.quotes_after)
        ok = counts.get("ok", 0)
        lines += ["## Quotation check", "",
                  f"{len(result.quotes_after)} quotation(s) in the published recap; {ok} found in the "
                  "transcript as one person's words under the credited name.", ""]
        if problems:
            lines += [quote_check.format_findings(problems), ""]
    return "\n".join(lines).rstrip() + "\n"


def summary_line(result):
    """One line for the run log."""
    if not result.ran:
        return f"checking pass did not run ({result.error})"
    return (f"{len(result.applied)} correction(s) applied, {len(result.rejected)} could not be applied, "
            f"{len(result.quote_problems)} quotation(s) still flagged"
            + (" (after a repair call)" if result.repaired else ""))
