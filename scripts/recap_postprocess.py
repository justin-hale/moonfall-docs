#!/usr/bin/env python3
"""Deterministic post-processing and validation for generated session recaps.

The generator hands the model an empty file and asks it to write the whole
thing, frontmatter included. That works for prose, but the model has also been
authoring fields it cannot possibly know, and the results shipped:

  * Session 57 replaced "Players Present" with a "Setting" section, so the
    stats extractor found no attendance for it.
  * Session 58 dated itself 2026-06-26 — Session 56's date — and invented a
    Spotify episode URL.
  * Session 59 dated itself 2026-08-28, three weeks after the session it was
    recapping, invented another episode URL, printed "Brew" for Bru, and
    credited a quote to "Tyram" (a Google Meet handle).

Every one of those needed a hand-written repair commit, and a wrong date is
worse than it looks: extract_session_stats.py joins a recap to its transcript
on that date, so a hallucinated one silently drops the session out of the
stats dataset entirely.

So this module takes the knowable fields away from the model. The prompt still
asks; these functions guarantee — the same division of labour
_apply_publication_metadata() already uses for the byline. Anything that
cannot be repaired deterministically is caught by validate_recap() and fails
the run, which leaves the SRT in place for a re-run instead of publishing a
malformed recap.

The name corrections are read from data/campaign-kb.md rather than hardcoded,
so every row `/fix-notes` adds to the Known Transcription Errors table
immunises future recaps against that mistake automatically.
"""

import json
import re
from datetime import datetime
from pathlib import Path

# Frontmatter keys every recap must carry. `author`/`beat` are stamped
# separately by the persona layer and are absent on pre-arc sessions.
# `podcastlink` is deliberately not here: the campaign stopped publishing a
# podcast, so new recaps carry no such key at all (see apply_podcast_link).
REQUIRED_FRONTMATTER = ("title", "date", "description", "summary")

# Headings extract_session_stats.py accepts for the attendance list
# (see its ATTENDANCE heading pattern) — a recap without one is invisible
# to the stats dataset.
# Trailing whitespace is matched as [ \t]* rather than \s* throughout: \s
# swallows newlines even before a multiline $, which would let the date-header
# rewrite below eat the blank line separating it from the next section.
ATTENDANCE_HEADING_RE = re.compile(
    r"^#{2,3} (Players Present|Party Members Present|Party Members)[ \t]*$", re.M)

PLOT_HEADING_RE = re.compile(r"^#{2,3} Plot Events[ \t]*$", re.M)

FRONTMATTER_RE = re.compile(r"\A---\n(.*?\n)---\n?", re.S)

# The ***Month D, YYYY*** line under the frontmatter.
DATE_HEADER_RE = re.compile(r"^\*\*\*.+\*\*\*[ \t]*$", re.M)

# Placeholder text from create_session_template() that must never survive.
PLACEHOLDER_RE = re.compile(r"\[(?:Title|Description|Summary|Content)[^\]]*[Gg]enerated\]|\[To be generated\]")

# Internal doc link: [label](/dir/page) — optional trailing slash and anchor.
# The lookbehind skips images, whose target lives in static/ rather than docs/.
INTERNAL_LINK_RE = re.compile(
    r"(?<!!)\[([^\]\n]+)\]\((/[A-Za-z0-9._/-]*?)/?(#[A-Za-z0-9._-]+)?\)")


# --------------------------------------------------------------------------- #
#  Frontmatter helpers                                                         #
# --------------------------------------------------------------------------- #

def split_frontmatter(text):
    """Return (frontmatter_block, body) or (None, text) when there is none."""
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text
    return match.group(1), text[match.end():]


def join_frontmatter(frontmatter, body):
    return f"---\n{frontmatter}---\n{body}"


def get_frontmatter_value(text, key):
    """Read a scalar frontmatter value, with surrounding quotes stripped.

    Returns None when there is no frontmatter or the key is absent.
    """
    frontmatter, _ = split_frontmatter(text)
    if frontmatter is None:
        return None
    match = re.search(rf"^{re.escape(key)}:[ \t]*(.*)$", frontmatter, re.M)
    if not match:
        return None
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def set_frontmatter_value(frontmatter, key, rendered_value):
    """Replace `key:` in *frontmatter*, appending it if it is missing.

    *rendered_value* is written verbatim, so callers control quoting.
    """
    pattern = re.compile(rf"^{re.escape(key)}:.*$", re.M)
    line = f"{key}: {rendered_value}"
    if pattern.search(frontmatter):
        return pattern.sub(lambda _: line, frontmatter, count=1)
    return frontmatter + line + "\n"


def remove_frontmatter_value(frontmatter, key):
    """Drop `key:` from *frontmatter* entirely. No-op when it is absent."""
    return re.sub(rf"^{re.escape(key)}:.*\n?", "", frontmatter, flags=re.M)


def display_date(date_str):
    """2026-08-14 -> 'August 14, 2026' (no platform-specific strftime flags)."""
    parsed = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{parsed.strftime('%B')} {parsed.day}, {parsed.year}"


# --------------------------------------------------------------------------- #
#  Repairs                                                                     #
# --------------------------------------------------------------------------- #

def stamp_session_date(text, transcript_date):
    """Force the recap's date to the transcript's date, in both places.

    The transcript filename is the authoritative record of when the session
    happened; the model only ever guesses. Rewrites the `date:` frontmatter
    key and the ***Month D, YYYY*** display header, inserting the header when
    the model omitted it (it is also the anchor the byline is inserted after).
    """
    notes = []
    header = f"***{display_date(transcript_date)}***"

    frontmatter, body = split_frontmatter(text)
    if frontmatter is None:
        return text, notes  # validate_recap() reports the missing frontmatter.

    existing = get_frontmatter_value(text, "date")
    if existing != transcript_date:
        notes.append(f"date: {existing or '(missing)'} -> {transcript_date}")
    frontmatter = set_frontmatter_value(frontmatter, "date", transcript_date)

    match = DATE_HEADER_RE.search(body)
    if match:
        if match.group(0).strip() != header:
            notes.append(f"date header: {match.group(0).strip()} -> {header}")
        body = body[:match.start()] + header + body[match.end():]
    else:
        notes.append(f"date header inserted: {header}")
        body = f"\n{header}\n{body.lstrip(chr(10))}"

    return join_frontmatter(frontmatter, body), notes


def apply_podcast_link(text, known_link):
    """Drop `podcastlink`, unless the page already carried a real one.

    The campaign no longer publishes a podcast, so a new recap has no episode
    to link and the key is removed outright. The model will still write one —
    it is asked for nothing of the sort, but the recent sessions it reads for
    style all carry the key, and it has form for inventing plausible URLs
    (sessions 58 and 59 both shipped fabricated Spotify links it had no way to
    know).

    *known_link* is whatever the file carried before generation. For a new
    session that is always empty, because the template no longer writes the
    key. It is non-empty only when regenerating one of the older recaps that
    still has a real episode URL, and that link is kept rather than destroyed.
    """
    notes = []
    frontmatter, body = split_frontmatter(text)
    if frontmatter is None:
        return text, notes

    known_link = known_link or ""
    existing = get_frontmatter_value(text, "podcastlink")

    if known_link:
        if existing != known_link:
            notes.append(f"podcastlink: {existing or '(missing)'!r} -> {known_link!r} "
                         "(restored the page's own link)")
        frontmatter = set_frontmatter_value(frontmatter, "podcastlink", f'"{known_link}"')
    else:
        if existing is not None:
            notes.append(f"podcastlink removed: {existing!r} "
                         "(the campaign no longer publishes a podcast)")
        frontmatter = remove_frontmatter_value(frontmatter, "podcastlink")

    return join_frontmatter(frontmatter, body), notes


def _table_rows(kb_text, heading):
    """Yield the data rows (as cell lists) of the table under *heading*.

    The first non-separator row is the column header and is skipped — without
    that, "Transcript Aliases" would be learned as an alias of "Correct
    Spelling".
    """
    section = re.search(rf"^#{{2,3}} {re.escape(heading)}\s*$(.*?)(?=^#{{2,3}} |\Z)",
                        kb_text, re.M | re.S)
    if not section:
        return
    seen_header = False
    for line in section.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not cells or set("".join(cells)) <= set("-: "):
            continue  # separator row
        if not seen_header:
            seen_header = True
            continue
        yield cells


def _clean_alias(raw):
    return raw.strip().strip('"').strip("'").strip()


def _canonical_from(name, first_word_only=False):
    """Strip a parenthetical, optionally keep only the leading name.

    Roster entries read "Bru (Felonias Bru)" and "Silas Fairbanks"; recaps
    refer to those characters as "Bru" and "Silas".
    """
    name = re.sub(r"\s*\([^)]*\)", "", name).strip()
    if first_word_only:
        name = name.split(" ")[0]
    return name


def load_name_corrections(kb_path):
    """Build {wrong form: canonical form} from data/campaign-kb.md.

    Reads the curated Known Transcription Errors table plus the alias columns
    of the roster, NPC, and location tables. Rows where the two sides agree
    (the table's "Scarlet -> Scarlet: not an error" entry) and aliases that
    collide with a real canonical name are skipped, so this can never rename
    an actual character.
    """
    try:
        kb_text = Path(kb_path).read_text(encoding="utf-8")
    except OSError:
        return {}

    corrections = {}

    def add(wrong, right):
        wrong, right = _clean_alias(wrong), _clean_alias(right)
        if not wrong or not right or wrong.lower() == right.lower():
            return
        corrections.setdefault(wrong, right)

    # Curated error table: "Bin Bullage / Bim Bulage" lists variants of one name.
    for cells in _table_rows(kb_text, "Known Transcription Errors"):
        if len(cells) < 2:
            continue
        for variant in cells[0].split("/"):
            add(variant, cells[1])

    # Alias columns elsewhere in the KB.
    alias_tables = [
        ("Player Characters (Active)", 0, 3, True),
        ("NPCs (Recurring)", 0, 3, False),
        ("Locations", 1, 2, False),
    ]
    for heading, canon_col, alias_col, first_word in alias_tables:
        for cells in _table_rows(kb_text, heading):
            if len(cells) <= max(canon_col, alias_col):
                continue
            canonical = _canonical_from(cells[canon_col], first_word_only=first_word)
            if not canonical:
                continue
            for alias in cells[alias_col].split(","):
                add(alias, canonical)

    # Never rewrite a name that is itself canonical somewhere in the KB
    # (Red's roster note warns against "Scarlet", but Scarlet is a real NPC).
    canonical_names = {v.lower() for v in corrections.values()}
    return {k: v for k, v in corrections.items() if k.lower() not in canonical_names}


def apply_name_corrections(text, corrections):
    """Replace known-wrong names with their canonical spelling.

    Case-sensitive and word-bounded: the aliases are all capitalised, so
    lowercase link paths like /player-characters/bru are untouched. Longer
    aliases are applied first so "Bin Bullage" is not half-matched by "Bin".
    """
    notes = []
    for wrong in sorted(corrections, key=len, reverse=True):
        right = corrections[wrong]
        pattern = re.compile(rf"(?<![\w-]){re.escape(wrong)}(?![\w-])")
        text, count = pattern.subn(right, text)
        if count:
            notes.append(f'"{wrong}" -> "{right}" ({count}x)')
    return text, notes


def repair_internal_links(text, docs_dir):
    """Unwrap links whose target page does not exist, keeping the label.

    A generated recap linking to a page nobody has written broke the deploy
    once already (Session 58's /npcs/scarlet/ failed `npm run build`, which is
    why the site now only warns on broken links). Dropping the link keeps the
    prose intact and the site clean.
    """
    notes = []
    docs_dir = Path(docs_dir)

    def is_doc_page(target):
        """True when *target* addresses a page inside the docs tree.

        Anything else — /img/ assets, the /stats React page under src/pages —
        is none of this function's business, so an unrecognised first segment
        is left alone rather than unwrapped.
        """
        rel = target.strip("/")
        if not rel or "/" not in rel:
            return False
        return (docs_dir / rel.split("/")[0]).is_dir()

    def resolve(target):
        rel = target.strip("/")
        return (docs_dir / f"{rel}.md").exists() or (docs_dir / rel / "index.md").exists()

    def replace(match):
        label, target, anchor = match.group(1), match.group(2), match.group(3)
        if not is_doc_page(target) or resolve(target):
            return match.group(0)
        notes.append(f'dropped dead link {target}{anchor or ""} (kept text "{label}")')
        return label

    return INTERNAL_LINK_RE.sub(replace, text), notes


# --------------------------------------------------------------------------- #
#  Layout                                                                      #
# --------------------------------------------------------------------------- #

# A whole line in italics (not bold, not bold-italic): the byline, and the
# line a persona sometimes adds under it.
ITALIC_LINE_RE = re.compile(r"^\*(?!\*)[^\n]*[^*\n]\*[ \t]*$")

# A blockquote line that opens a quotation.
QUOTE_START_RE = re.compile(r'^>[ \t]*["“]')


def space_masthead(text):
    """Put a blank line between the date line, the byline and any italic
    line under it.

    Markdown joins consecutive lines into one paragraph, so a recap whose
    byline sat directly under the date printed both on one line: "December 11,
    2026 The masthead declines to state who compiled this account. No
    signature graces this page."
    """
    match = DATE_HEADER_RE.search(text)
    if not match or not text.startswith("\n", match.end()):
        return text, []
    rest = text[match.end() + 1:]
    heading = re.search(r"^#{1,6} ", rest, re.M)
    if not heading:
        return text, []
    out, previous, added = [], "date", 0
    for line in rest[:heading.start()].split("\n"):
        if ITALIC_LINE_RE.match(line):
            if previous in ("date", "italic"):
                out.append("")
                added += 1
            previous = "italic"
        elif line.strip():
            previous = "other"
        else:
            previous = None
        out.append(line)
    if not added:
        return text, []
    return (text[:match.end() + 1] + "\n".join(out) + rest[heading.start():],
            ["date line and byline given their own lines"])


def separate_quotations(text):
    """Give each quotation in a run of blockquote lines its own paragraph.

    Two quotations on consecutive "> " lines are one paragraph to Markdown
    and print run together on one line. A bare ">" between them keeps them in
    the same block as separate paragraphs.
    """
    out, added = [], 0
    for line in text.split("\n"):
        if out and QUOTE_START_RE.match(line) and out[-1].startswith(">") and out[-1].strip() != ">":
            out.append(">")
            added += 1
        out.append(line)
    if not added:
        return text, []
    return "\n".join(out), [f"{added} quotation(s) given a paragraph of their own"]


_SMALL_WORDS = {"of", "the", "and", "a", "an", "in"}
_DM_RE = re.compile(r"^(?:the\s+|guest\s+)*(?:dm|gm|dungeon master|game master)$", re.I)


def _class_text(notes):
    """The class a roster row gives, in the form the recaps print it.

    The Notes cell begins with it: "Goblin artificer. ALWAYS "Bru", NEVER
    "Brew"" gives "Goblin Artificer", and "Halfling rogue/sorcerer, band
    manager" gives "Halfling Rogue/Sorcerer, band manager".
    """
    about = re.split(r"\.(?:\s|$)", notes.strip(), maxsplit=1)[0].strip()
    if not about:
        return None
    head, comma, rest = about.partition(",")
    head = re.sub(r"[A-Za-z']+",
                  lambda m: m.group(0) if m.group(0) in _SMALL_WORDS
                  else m.group(0)[:1].upper() + m.group(0)[1:], head)
    return head + comma + rest


def _roster(kb_path, docs_dir):
    """{lower-case character name: (link or None, class or None)} for the
    regular player characters and the cast of every side arc."""
    roster = {}
    kb_path, docs_dir = Path(kb_path), Path(docs_dir)
    try:
        kb_text = kb_path.read_text(encoding="utf-8")
    except OSError:
        kb_text = ""
    for cells in _table_rows(kb_text, "Player Characters (Active)"):
        if len(cells) < 6 or not cells[0]:
            continue
        stem = cells[4].strip().removesuffix(".md")
        page = docs_dir / "player-characters" / f"{stem}.md"
        link = f"/player-characters/{stem}" if stem and page.exists() else None
        about = _class_text(cells[5])
        # "Bru (Felonias Bru)" answers to "Bru", "Felonias Bru" and "Felonias".
        for part in re.split(r"[()]", cells[0]):
            part = part.strip()
            if part:
                roster.setdefault(part.lower(), (link, about))
                roster.setdefault(part.split()[0].lower(), (link, about))
    try:
        arcs = json.loads((kb_path.parent / "side-arcs.json").read_text(encoding="utf-8")).get("arcs", [])
    except (OSError, json.JSONDecodeError):
        arcs = []
    for arc in arcs:
        for member in arc.get("cast", []):
            name = str(member.get("character") or "").strip()
            if not name:
                continue
            # A side-arc character's page: the one the cast names, or a page
            # of their own among the player characters once one exists.
            link = str(member.get("page") or f"/player-characters/{name.lower().replace(' ', '-')}")
            if not (docs_dir / f"{link.strip('/')}.md").exists():
                link = None
            roster.setdefault(name.lower(), (link, member.get("class") or None))
    return roster


def _plain(text):
    """Drop bold and italic markers; keep links."""
    return re.sub(r"\*+", "", text).strip()


# "Taylor Ramsey (Silas Fairbanks)": one item of an attendance list written
# as a sentence.
_PAIR = r"[A-Z][^(),.;:\n]*?\s*\([^()\n]+\)"
_PAIR_LIST_RE = re.compile(rf"^({_PAIR}(?:(?:,\s*(?:and\s+)?|\s+and\s+){_PAIR})*)\.(?:[ \t]+|$)")


def _attendance_line(body, roster):
    """One "who played whom" line in the standard form, or None when *body*
    (a bullet's text) is something else."""
    as_form = re.match(r"^(?P<player>.+?)\s+as\s+(?P<rest>.+)$", body)
    paren_form = re.match(r"^(?P<player>[^()]+?)\s*\((?P<character>[^()]+)\)\s*$", body)
    if as_form:
        player, rest = _plain(as_form.group("player")), as_form.group("rest").strip()
        # The character's name runs to the first dash, comma or bracket that
        # is not part of a link.
        name = re.match(r"^(\*{0,2}\[[^\]]+\]\([^)]*\)\*{0,2}|[^—–(,]+?)(?=\s+[—–-]\s+|\s*\(|,|$)", rest)
        if not name:
            return None
        character, tail = _plain(name.group(1)), rest[name.end():].strip()
    elif paren_form:
        player, character, tail = _plain(paren_form.group("player")), _plain(paren_form.group("character")), ""
    else:
        return None
    bare = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", character)
    # The DM's line, and anything where the "player" is a clause, not a name.
    if not player or not bare or _DM_RE.match(bare) \
            or len(player.split()) > 5 or re.search(r"[,.;:]", player):
        return None
    link, about = roster.get(bare.lower(), (None, None))
    shown = f"[{bare}]({link})" if link and "](" not in character else character
    note = ""
    aside = re.match(r"^(\([^()]*\))\s*(.*)$", tail)
    if aside:
        note, tail = f" {aside.group(1)}", aside.group(2).strip()
    tail = re.sub(r"^[—–,-]\s*", "", tail).strip() or about or ""
    return f"- **{player}** as **{shown}**{note}" + (f" — {tail}" if tail else "")


def format_players_present(text, kb_path, docs_dir):
    """Write each "who played whom" line of Players Present one way:

        - **Player** as **Character** — Class

    The model decides who attended; this decides the form, which was written
    five different ways between Sessions 58 and 71. A character is linked to
    their page and, when the line says nothing after the name, given the
    class the Knowledge Base (or the side arc's cast) records. A list written
    as a sentence ("Taylor Ramsey (Silas Fairbanks), Justin Hale (Bru).") is
    made into bullets, and whatever followed it stays as a paragraph below.
    A line that is not "player as character" (the DM's line, an absence, a
    remark) is left as written.
    """
    heading = ATTENDANCE_HEADING_RE.search(text)
    if not heading:
        return text, []
    lines = text[heading.end():].split("\n")
    stop = next((i for i, line in enumerate(lines)
                 if i and (line.strip().startswith("#") or line.strip() == "---")), len(lines))
    roster = _roster(kb_path, docs_dir)
    changed = 0

    if not any(line.strip().startswith("- ") for line in lines[:stop]):
        # No bullets: is the first paragraph a list written as a sentence?
        first = next((i for i in range(1, stop) if lines[i].strip()), None)
        listed = _PAIR_LIST_RE.match(lines[first].strip()) if first is not None else None
        if listed:
            bullets = []
            for pair in re.findall(_PAIR, listed.group(1)):
                player, character = re.match(r"^(.*?)\s*\(([^()]+)\)$", pair.strip()).groups()
                player = re.sub(r"^and\s+", "", _plain(player))
                bullets.append(f"- **{player}** (DM)" if _DM_RE.match(_plain(character))
                               else _attendance_line(f"{player} ({character})", roster)
                               or f"- {pair.strip()}")
            rest = lines[first].strip()[listed.end():].strip()
            lines[first:first + 1] = bullets + (["", rest] if rest else [])
            changed = len(bullets)
    else:
        for index in range(stop):
            stripped = lines[index].strip()
            if not stripped.startswith("- "):
                continue
            rendered = _attendance_line(stripped[2:].strip(), roster)
            if rendered and rendered != stripped:
                lines[index] = rendered
                changed += 1
    if not changed:
        return text, []
    return (text[:heading.end()] + "\n".join(lines),
            [f"Players Present: {changed} line(s) put in the standard form"])


# --------------------------------------------------------------------------- #
#  Validation                                                                  #
# --------------------------------------------------------------------------- #

def validate_recap(text, expected_date=None, is_interlude=False):
    """Return a list of problems that post-processing could not repair.

    A non-empty list means the recap should not be published: the caller fails
    the run, which leaves the SRT in transcripts_raw/ so a re-run picks it up.

    Interludes are exempt from the section checks — they are flashbacks and
    side stories with their own shape (none of the sixteen published ones has
    a Players Present or Plot Events section), so requiring the session format
    of them would fail every `--interlude` run.
    """
    problems = []

    frontmatter, body = split_frontmatter(text)
    if frontmatter is None:
        problems.append("no YAML frontmatter block at the top of the file")
        return problems

    for key in REQUIRED_FRONTMATTER:
        if get_frontmatter_value(text, key) is None:
            problems.append(f"frontmatter is missing `{key}`")

    title = get_frontmatter_value(text, "title") or ""
    if not title.strip():
        problems.append("frontmatter `title` is empty")

    if expected_date is not None:
        actual = get_frontmatter_value(text, "date")
        if actual != expected_date:
            problems.append(
                f"frontmatter date {actual!r} does not match the transcript date "
                f"{expected_date!r} (the stats extractor joins on this)")

    placeholder = PLACEHOLDER_RE.search(text)
    if placeholder:
        problems.append(f"unfilled template placeholder left in the recap: {placeholder.group(0)}")

    if not is_interlude:
        if not ATTENDANCE_HEADING_RE.search(body):
            problems.append('no "## Players Present" section (attendance stats are parsed from it)')

        if not PLOT_HEADING_RE.search(body):
            problems.append('no "## Plot Events" section')

    if len(body.strip()) < 500:
        problems.append(f"recap body is only {len(body.strip())} chars — generation looks truncated")

    return problems


# --------------------------------------------------------------------------- #
#  Entry point                                                                 #
# --------------------------------------------------------------------------- #

def postprocess_recap(text, transcript_date, podcast_link, kb_path, docs_dir,
                      is_interlude=False):
    """Apply every deterministic repair, then validate.

    Returns (repaired_text, notes, problems).
    """
    notes = []
    text, step_notes = stamp_session_date(text, transcript_date)
    notes.extend(step_notes)
    text, step_notes = apply_podcast_link(text, podcast_link)
    notes.extend(step_notes)
    text, step_notes = apply_name_corrections(text, load_name_corrections(kb_path))
    notes.extend(step_notes)
    text, step_notes = format_players_present(text, kb_path, docs_dir)
    notes.extend(step_notes)
    text, step_notes = repair_internal_links(text, docs_dir)
    notes.extend(step_notes)
    text, step_notes = space_masthead(text)
    notes.extend(step_notes)
    text, step_notes = separate_quotations(text)
    notes.extend(step_notes)
    problems = validate_recap(text, expected_date=transcript_date, is_interlude=is_interlude)
    return text, notes, problems
