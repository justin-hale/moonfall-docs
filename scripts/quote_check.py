#!/usr/bin/env python3
"""Check a recap's quotations against the transcript, without a model.

Why this exists
---------------
A quotation is the one thing in a recap that claims to be exactly what was
said, and it is the easiest thing to check. The first Session 71 recap had
six at fault: two printed under the wrong name, two in the wrong scene, one of
those assembled from two speakers, one that was never a sentence at all. A
model wrote them and a model can miss them again, so this check is plain
code: every quotation must be found in the transcript as one person's words
from one turn, and that person must be who the recap says it was.

For each quotation it reports one of:

    ok              found in one turn (or one speaker's consecutive turns)
                    by the speaker the recap names
    wrong_speaker   found, but in someone else's turn
    stitched        only found by joining turns of two or more speakers
    paraphrased     something close was said, but not these words
    not_found       nothing like it is in the transcript
    too_short       under four words: cannot be told apart from coincidence

and, for the quotations in Plot Events, whether one sits far out of the order
in which things were said.

The transcript is read as speaker turns rebuilt from the kept captions
(`scripts/speaker_turns.py`) when there are any, and otherwise as the
published transcript's blocks.

Usage
-----
    python scripts/quote_check.py docs/sessions/session-71.md
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))

import speaker_turns  # noqa: E402  (local module)
from transcript_cleaner_ai_optimized import (  # noqa: E402  (local module)
    UNIDENTIFIED_SPEAKER,
    format_time,
    load_campaign_kb_mappings,
    parse_srt_cues,
)

# Share of a quotation's words that must be found, in order and close
# together, for it to count as said. Recaps tidy speech (a dropped "um", a
# false start), so this is not 1.0; a paraphrase scores well under it.
FOUND = 0.85
# A quotation woven into a sentence of prose is trimmed harder to fit it, so
# it is held to a lower bar; a blockquote stands alone and claims exactness.
FOUND_INLINE = 0.75
# Below this nothing like the quotation was said.
LOOSE = 0.60
MIN_WORDS = 4
# Sounds the captions write down and a recap rightly leaves out.
FILLERS = {"uh", "um", "er", "ah", "hmm", "mm", "mhm", "uhhuh"}
# A quotation placed this far before something said earlier is out of order.
ORDER_SLACK_SECONDS = 300

# > "words" — Speaker, optional context      (asterisks: optional emphasis)
QUOTE_LINE_RE = re.compile(
    r'^>\s*\*{0,2}["“](?P<quote>.+)["”]\*{0,2}\s*(?:(?:[—–]|--?)\s*(?P<who>[^*].*?))?\s*$')
QUOTE_MARK_RE = re.compile(r'["“”]')
PLAYERS_HEADING_RE = re.compile(r"^#{2,3} (Players Present|Party Members Present|Party Members)\s*$")
MD_BLOCK_RE = re.compile(r"^\*\*(.+?):\*\* ?(.*)$")
MD_MARKER_RE = re.compile(r"^### \[(\d{2}):(\d{2}):(\d{2})\]")


class Turn:
    __slots__ = ("speaker", "start_seconds", "text", "tokens")

    def __init__(self, speaker, start_seconds, text):
        self.speaker = speaker
        self.start_seconds = start_seconds
        self.text = text
        self.tokens = tokenize(text)


class Finding:
    """What the check concluded about one quotation."""

    __slots__ = ("line", "quote", "who", "inline", "status", "detail",
                 "said_by", "said_at", "said_text", "out_of_order")

    def __init__(self, line, quote, who, inline=False):
        self.line = line
        self.quote = quote
        self.who = who
        self.inline = inline
        self.status = None
        self.detail = ""
        self.said_by = None      # transcript speaker label(s)
        self.said_at = None      # seconds into the recording
        self.said_text = ""      # the turn(s) it was matched in
        self.out_of_order = ""

    @property
    def is_problem(self):
        return self.status in ("wrong_speaker", "stitched", "paraphrased", "not_found") \
            or bool(self.out_of_order)

    def as_dict(self):
        return {name: getattr(self, name) for name in self.__slots__}


# --------------------------------------------------------------------------- #
#  Text                                                                        #
# --------------------------------------------------------------------------- #

def tokenize(text):
    text = text.lower().replace("’", "'").replace("‘", "'")
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text)
    return [w for w in words if w not in FILLERS]


def _lcs(a, b):
    """Length of the longest common subsequence of two token lists."""
    if not a or not b:
        return 0
    previous = [0] * (len(b) + 1)
    for token in a:
        current = [0]
        for j, other in enumerate(b, start=1):
            current.append(previous[j - 1] + 1 if token == other
                           else max(previous[j], current[j - 1]))
        previous = current
    return previous[-1]


def _best_window(quote_tokens, tokens):
    """Most quote words found in order within a stretch about the quote's length.

    A plain LCS against a long turn would find most common words somewhere in
    it; the window keeps the match local.
    """
    n = len(quote_tokens)
    window = 2 * n + 20
    if len(tokens) <= window:
        return _lcs(quote_tokens, tokens)
    step = max(1, n // 2)
    best = 0
    for start in range(0, len(tokens) - window + step, step):
        best = max(best, _lcs(quote_tokens, tokens[start:start + window]))
        if best == n:
            break
    return best


# --------------------------------------------------------------------------- #
#  Reading the transcript and the recap                                        #
# --------------------------------------------------------------------------- #

def turns_from_captions(srt_text):
    cues = parse_srt_cues(srt_text)
    if speaker_turns.is_caption_track(cues):
        rebuilt = speaker_turns.rebuild_turns(cues)
        return [Turn(t.speaker, t.start_seconds, t.text) for t in rebuilt]
    return [Turn(speaker, start, text) for start, parts in cues for speaker, text in parts]


def turns_from_published(markdown):
    """The published transcript's blocks; time is the last marker passed."""
    turns = []
    seconds = 0
    for line in markdown.splitlines():
        marker = MD_MARKER_RE.match(line)
        if marker:
            h, m, s = (int(x) for x in marker.groups())
            seconds = h * 3600 + m * 60 + s
            continue
        block = MD_BLOCK_RE.match(line)
        if block:
            turns.append(Turn(block.group(1), seconds, block.group(2)))
    return turns


def load_turns(project_root, transcript_date):
    """Turns for a session date, from the kept captions if there are any."""
    project_root = Path(project_root)
    captions = project_root / "data" / "captions" / f"{transcript_date}.srt"
    if captions.exists():
        return turns_from_captions(captions.read_text(encoding="utf-8"))
    published = project_root / "docs" / "transcripts" / f"{transcript_date}.md"
    if published.exists():
        return turns_from_published(published.read_text(encoding="utf-8"))
    return []


def _body_start(lines):
    """Index of the first line after the frontmatter."""
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return i + 1
    return 0


def _quoted_spans(line):
    """The quoted stretches of a prose line: marks are paired off in order,
    so the words between one quotation and the next are never taken for one."""
    marks = [m.start() for m in QUOTE_MARK_RE.finditer(line)]
    return [line[a + 1:b].strip() for a, b in zip(marks[0::2], marks[1::2])]


def extract_quotes(recap_text):
    """Every quotation in a recap: blockquote lines, and long ones in prose.

    Returns (findings, plot_range): findings carry no verdict yet, and
    *plot_range* is the (first, last) line number of the Plot Events section.
    """
    lines = recap_text.splitlines()
    findings = []
    plot_start = plot_end = None
    for number, line in enumerate(lines[_body_start(lines):], start=_body_start(lines) + 1):
        stripped = line.strip()
        heading = re.match(r"^(#{2})\s+(.*)$", stripped)
        if heading:
            if heading.group(2).strip().lower().startswith("plot events"):
                plot_start, plot_end = number, len(lines)
            elif plot_start is not None and plot_end == len(lines):
                plot_end = number
        if stripped.startswith(">"):
            match = QUOTE_LINE_RE.match(stripped)
            if match:
                findings.append(Finding(number, match.group("quote").strip(),
                                        (match.group("who") or "").strip() or None))
            continue  # anything else in a blockquote is an editorial note
        if stripped.startswith("#"):
            continue
        for quoted in _quoted_spans(stripped):
            if len(tokenize(quoted)) >= 6:
                findings.append(Finding(number, quoted, None, inline=True))
    return findings, (plot_start, plot_end)


# --------------------------------------------------------------------------- #
#  Who is who                                                                  #
# --------------------------------------------------------------------------- #

def attendance(recap_text):
    """[(player, character)] from the Players Present list.

    Reads the shapes the recaps have used: "- **Player** as **Character** —
    Class", "- Player as Character (note)" and "- Player (Character)". Any
    other line (a DM line, an absence, an NPC along for the ride) is skipped.
    """
    pairs = []
    started = False
    for line in recap_text.splitlines():
        stripped = line.strip()
        if not started:
            started = bool(PLAYERS_HEADING_RE.match(stripped))
            continue
        if stripped.startswith("#") or stripped == "---":
            break
        if not stripped.startswith("-"):
            continue
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", stripped.lstrip("- ").strip())
        cleaned = cleaned.replace("*", "")
        if " as " in cleaned:
            player, character = cleaned.split(" as ", 1)
        else:
            # "- Player (Character)"
            match = re.match(r"^([^()]+?)\s*\(([^()]+)\)\s*$", cleaned)
            if not match or match.group(2).strip().upper() in ("DM", "GM"):
                continue
            player, character = match.groups()
        character = re.split(r"\s+[—–-]\s+|\s*\(|,", character)[0].strip()
        if player.strip() and character:
            pairs.append((player.strip(), character))
    return pairs


def _name_keys(name):
    """Lower-case forms a character may be quoted under: 'Bru (Felonias Bru)'."""
    keys = set()
    for part in re.split(r"[()/]", name):
        part = part.strip().strip('"')
        if part:
            keys.add(part.lower())
            keys.add(part.split()[0].lower())
    return keys


def build_cast(project_root, recap_text, session_id, speakers):
    """Which transcript speaker each character is, and who is running the game.

    Returns (characters, dm_speakers): *characters* maps a lower-case name a
    quotation may be attributed to onto the transcript speaker label who plays
    them; *dm_speakers* is the set of labels that speak for every NPC.
    Follows data/side-arcs.json for a guest DM, as the stats extractor does.
    """
    project_root = Path(project_root)
    alias_to_canonical, replacements = load_campaign_kb_mappings(project_root / "data" / "campaign-kb.md")
    # The KB's own DM: the Meet name mapped to the DM's short name.
    kb_text = ""
    try:
        kb_text = (project_root / "data" / "campaign-kb.md").read_text(encoding="utf-8")
    except OSError:
        pass
    dm_meet = re.search(r"### DM.*?Google Meet:\s*([^)\n]+)\)", kb_text, re.S)
    dm_speakers = {dm_meet.group(1).strip()} if dm_meet else set()

    def canonical_of(label):
        normalized = label
        for wrong, right in replacements.items():
            if label == wrong:
                normalized = right
        return alias_to_canonical.get(normalized) or alias_to_canonical.get(label)

    characters = {}
    for label in speakers:
        if label in dm_speakers or label == UNIDENTIFIED_SPEAKER:
            continue
        canonical = canonical_of(label)
        if canonical:
            for key in _name_keys(canonical):
                characters[key] = label

    # A side arc changes seats: another player runs the game, and the usual
    # DM (and anyone else it names) plays a different character.
    arcs_path = project_root / "data" / "side-arcs.json"
    arc = None
    if arcs_path.exists():
        try:
            arcs = json.loads(arcs_path.read_text(encoding="utf-8")).get("arcs", [])
        except (OSError, json.JSONDecodeError):
            arcs = []
        listed = {character.lower() for _, character in attendance(recap_text)}
        for candidate in arcs:
            if "sessions" in candidate:
                if session_id in candidate["sessions"]:
                    arc = candidate
                    break
            elif any(member["character"].lower() in listed for member in candidate.get("cast", [])):
                arc = candidate
                break
    if arc:
        dm_speakers = set(arc["dm"].get("meet_names", []))
        characters = {key: label for key, label in characters.items() if label not in dm_speakers}
        for member in arc.get("cast", []):
            for label in member.get("meet_names", []):
                if label in speakers:
                    characters = {k: v for k, v in characters.items() if v != label}
                    for key in _name_keys(member["character"]):
                        characters[key] = label

    # One player may hold two personas (Leliana and Helisanna are both Luke):
    # a persona named in the attendance line belongs to that line's player.
    for player, character in attendance(recap_text):
        owner = None
        for key in _name_keys(character):
            if key in characters:
                owner = characters[key]
        if owner is None:
            first = player.split()[0].lower()
            owner = next((label for label in speakers if label.split()[0].lower() == first), None)
        if owner and owner not in dm_speakers:
            for key in _name_keys(character):
                characters.setdefault(key, owner)
    return characters, dm_speakers


def expected_speaker(who, characters, dm_speakers):
    """The transcript speaker(s) a quotation credited to *who* should be.

    A named player character is that player. Anyone else (an NPC, "the DM",
    "the boss") is voiced by whoever is running the game. Returns (set, kind)
    with kind "pc", "dm" or "unknown".
    """
    if not who:
        return set(), "unknown"
    head = re.split(r"[,(;:]", who)[0]
    head = re.sub(r"[*_\[\]\"“”]", "", head).strip().lower()
    head = re.sub(r"^(the|a|an)\s+", "", head)
    if not head:
        return set(), "unknown"
    # "Prince Ward", "a raging Shade": a title or a description in front of
    # the name. Cut "Ward to the old man" down to who is speaking first.
    head = re.split(r"\s+(?:to|at|on|about|after|before|when|while|as)\s+", head)[0]
    words = head.split()
    for candidate in (head, words[0], words[-1]):
        if candidate in characters:
            return {characters[candidate]}, "pc"
    if head in ("party", "table", "everyone", "all", "group", "players"):
        return set(), "unknown"
    if not dm_speakers:
        return set(), "unknown"
    return set(dm_speakers), "dm"


# --------------------------------------------------------------------------- #
#  The check                                                                   #
# --------------------------------------------------------------------------- #

# One speaker's turns this close together may be one sentence that someone
# talked over: the captions drop a speaker for a cue or two when others speak.
SAME_SPEAKER_GAP_SECONDS = 45


def _locate(quote_tokens, turns, found=FOUND):
    """Find where a quotation was said.

    Returns (single, own, mixed, best):
      single  [(score, turn_index)] for every turn holding it on its own
      own     (score, [turn indexes]) for the best run of one speaker's own
              consecutive turns, when no single turn holds it
      mixed   (score, [turn indexes]) for the best run of neighbouring turns
              whoever spoke them, when neither of the above holds it
      best    the highest score seen anywhere, for the report
    """
    n = len(quote_tokens)
    distinct = set(quote_tokens)
    scores = {}
    for index, turn in enumerate(turns):
        if len(distinct & set(turn.tokens)) < max(2, len(distinct) * 0.25):
            continue
        scores[index] = _best_window(quote_tokens, turn.tokens)
    single = sorted(((score, index) for index, score in scores.items() if score / n >= found),
                    key=lambda item: (-item[0], item[1]))
    best = max(scores.values(), default=0)
    if single:
        return single, None, None, best

    seeds = [index for index, score in scores.items() if score >= max(2, n * 0.25)]

    def contributing(indexes):
        parts = [i for i in indexes
                 if _best_window(quote_tokens, turns[i].tokens) >= max(2, n * 0.15)]
        return parts or list(indexes)

    # One speaker's own turns, skipping whoever spoke in between.
    own = None
    by_speaker = {}
    for index, turn in enumerate(turns):
        by_speaker.setdefault(turn.speaker, []).append(index)
    for seed in seeds:
        mine = by_speaker[turns[seed].speaker]
        at = mine.index(seed)
        for first in range(max(0, at - 2), at + 1):
            for last in range(at, min(len(mine), first + 3)):
                run = mine[first:last + 1]
                if len(run) < 2 or any(
                        turns[b].start_seconds - turns[a].start_seconds > SAME_SPEAKER_GAP_SECONDS
                        for a, b in zip(run, run[1:])):
                    continue
                tokens = [tok for i in run for tok in turns[i].tokens]
                score = _best_window(quote_tokens, tokens)
                if own is None or score > own[0] or (score == own[0] and len(run) < len(own[1])):
                    own = (score, run)
    best = max(best, own[0] if own else 0)
    if own and own[0] / n >= found:
        return [], (own[0], contributing(own[1])), None, best

    # Neighbouring turns, whoever spoke them.
    mixed = None
    tried = set()
    for seed in seeds:
        for first in range(max(0, seed - 5), seed + 1):
            for last in range(seed, min(len(turns), first + 6)):
                if last <= first or (first, last) in tried:
                    continue
                tried.add((first, last))
                tokens = [tok for turn in turns[first:last + 1] for tok in turn.tokens]
                score = _best_window(quote_tokens, tokens)
                if mixed is None or score > mixed[0] or (
                        score == mixed[0] and last - first < mixed[1][-1] - mixed[1][0]):
                    mixed = (score, list(range(first, last + 1)))
    if mixed:
        mixed = (mixed[0], contributing(mixed[1]))
        best = max(best, mixed[0])
    return [], None, mixed, best


def check_quotes(recap_text, turns, characters=None, dm_speakers=None):
    """Judge every quotation in *recap_text* against *turns*. Returns [Finding]."""
    characters = characters or {}
    dm_speakers = dm_speakers or set()
    findings, (plot_start, plot_end) = extract_quotes(recap_text)

    for finding in findings:
        quote_tokens = tokenize(finding.quote)
        n = len(quote_tokens)
        if n < MIN_WORDS:
            finding.status = "too_short"
            finding.detail = "under four words, not checked"
            continue
        expected, kind = expected_speaker(finding.who, characters, dm_speakers)
        found = FOUND_INLINE if finding.inline else FOUND
        single, own, mixed, best = _locate(quote_tokens, turns, found)

        def credited_to(speaker):
            return not expected or speaker in expected or speaker == UNIDENTIFIED_SPEAKER

        def wrong_speaker(speaker):
            finding.status = "wrong_speaker"
            wanted = "the DM" if kind == "dm" else ", ".join(sorted(expected))
            finding.detail = f"credited to {finding.who} ({wanted}), but said by {speaker}"

        def record(indexes):
            speakers = list(dict.fromkeys(turns[i].speaker for i in indexes))
            finding.said_by = " + ".join(speakers)
            finding.said_at = turns[indexes[0]].start_seconds
            if len(indexes) == 1:
                finding.said_text = turns[indexes[0]].text
            else:
                finding.said_text = " / ".join(f"{turns[i].speaker}: {turns[i].text}" for i in indexes)
            return speakers

        if single:
            # The same words may have been said more than once; prefer the
            # turn by the speaker the recap names.
            chosen = next((index for _, index in single if turns[index].speaker in expected),
                          single[0][1])
            speaker = record([chosen])[0]
            if credited_to(speaker):
                finding.status = "ok"
            else:
                wrong_speaker(speaker)
        elif own:
            speaker = record(own[1])[0]
            if credited_to(speaker):
                finding.status = "ok"
                finding.detail = "one speaker, across an interruption"
            else:
                wrong_speaker(speaker)
        elif mixed and mixed[0] / n >= found and len({turns[i].speaker for i in mixed[1]}) > 1:
            speakers = record(mixed[1])
            finding.status = "stitched"
            finding.detail = "joined from the words of " + " and ".join(speakers)
        else:
            score = best / n
            finding.status = "paraphrased" if score >= LOOSE else "not_found"
            finding.detail = (f"closest passage holds {score:.0%} of its words" if score >= LOOSE
                              else "nothing like it in the transcript")
            if score >= LOOSE and mixed:
                record(mixed[1])

    _flag_out_of_order(findings, plot_start, plot_end)
    return findings


def _flag_out_of_order(findings, plot_start, plot_end):
    """Mark Plot Events quotations that sit far out of the order things were said.

    Plot Events tells the session in order, so the times its quotations were
    said should rise down the page. A quotation is flagged when it disagrees
    (by more than ORDER_SLACK_SECONDS) with more of the others than any
    quotation it disagrees with does; the worst is flagged first and the
    count repeated, so one misplaced line does not indict its neighbours.
    """
    if plot_start is None:
        return
    placed = [f for f in findings
              if plot_start <= f.line < plot_end and not f.inline
              and f.status in ("ok", "wrong_speaker") and f.said_at is not None]

    def conflicts(position, pool):
        mine = pool[position]
        return [other for at, other in enumerate(pool)
                if (at > position and other.said_at + ORDER_SLACK_SECONDS < mine.said_at)
                or (at < position and other.said_at > mine.said_at + ORDER_SLACK_SECONDS)]

    pool = list(placed)
    while True:
        counts = [len(conflicts(position, pool)) for position in range(len(pool))]
        if not counts or max(counts) == 0:
            break
        worst = counts.index(max(counts))
        culprit = pool[worst]
        against = conflicts(worst, pool)[0]
        side = "after" if pool.index(against) < worst else "before"
        culprit.out_of_order = (f"said at {format_time(culprit.said_at)}, but placed {side} "
                                f"a line said at {format_time(against.said_at)}")
        pool.pop(worst)


def check_recap(project_root, recap_text, transcript_date, session_id=None):
    """Check a recap's quotations for a session date. Returns [Finding]."""
    turns = load_turns(project_root, transcript_date)
    if not turns:
        return []
    speakers = []
    for turn in turns:
        if turn.speaker not in speakers:
            speakers.append(turn.speaker)
    characters, dm_speakers = build_cast(project_root, recap_text, session_id, speakers)
    return check_quotes(recap_text, turns, characters, dm_speakers)


def format_findings(findings, only_problems=False):
    """A markdown list of the findings, for the run log and the change list."""
    lines = []
    for finding in findings:
        if only_problems and not finding.is_problem:
            continue
        where = f" at {format_time(finding.said_at)}" if finding.said_at is not None else ""
        credit = f" — {finding.who}" if finding.who else (" (in the prose)" if finding.inline else "")
        status = finding.status.replace("_", " ")
        note = "; ".join(x for x in (finding.detail, finding.out_of_order) if x)
        lines.append(f"- line {finding.line}: **{status}**{where}: \"{finding.quote}\"{credit}"
                     + (f"\n  - {note}" if note else ""))
    return "\n".join(lines)


def summarize(findings):
    counts = {}
    for finding in findings:
        counts[finding.status] = counts.get(finding.status, 0) + 1
    counts["out_of_order"] = sum(1 for f in findings if f.out_of_order)
    return counts


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (1, 2):
        print("usage: quote_check.py <recap.md> [YYYY-MM-DD]", file=sys.stderr)
        return 2
    recap_path = Path(argv[0])
    recap_text = recap_path.read_text(encoding="utf-8")
    project_root = Path(__file__).resolve().parent.parent
    date = argv[1] if len(argv) == 2 else None
    if date is None:
        match = re.search(r"^date:\s*[\"']?(\d{4}-\d{2}-\d{2})", recap_text, re.M)
        date = match.group(1) if match else ""
    session_id = recap_path.name.split(".")[0]
    findings = check_recap(project_root, recap_text, date, session_id)
    print(format_findings(findings))
    print()
    print(summarize(findings))
    return 1 if any(f.is_problem for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
