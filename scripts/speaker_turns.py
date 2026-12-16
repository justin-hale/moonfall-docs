#!/usr/bin/env python3
"""Rebuild speaker turns from Google Meet's caption cues, for the recap model.

Why this exists
---------------
Meet's caption track is cut into fixed 4-second cues, and each cue names
everyone heard in that window. One sentence is therefore spread over several
cues, and when two people talk at once their halves alternate:

    cue 12  (Taylor) He swings the halberd and     (Luke) Wait, do I
    cue 13  (Taylor) hits for twenty-two.          (Luke) get advantage?

The cleaner (`plugins/transcript_cleaner_ai_optimized.py`) emits cue by cue,
so the published transcript reads "Taylor: He swings the halberd and / Luke:
Wait, do I / Taylor: hits for twenty-two. / Luke: get advantage?". In Sessions
70 and 71, 48% and 46% of the published blocks were three words or fewer,
against 27% for the last session transcribed from Meet's own Transcript
document. A recap written from that had numbers detached from the blows they
belonged to and quotes stitched from two mouths; both recaps needed about two
dozen corrections each.

This module puts each speaker's sentences back together: a speaker's turn
runs on across consecutive cues. Nothing is added, dropped or reworded, so the
result holds exactly the words of the captions, in each speaker's own order.

It is used only to build what the recap model reads. The published transcript
and the stats inputs (`docs/transcripts/*.md` and `*.json`) are still written
by the cleaner and are not affected.

Usage
-----
    python scripts/speaker_turns.py data/captions/2026-12-11.srt > turns.md
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))

from transcript_cleaner_ai_optimized import (  # noqa: E402  (local module)
    format_time,
    parse_srt_cues,
)

# A turn whose text so far ends a sentence. Closing quotes and brackets may
# follow the mark.
SENTENCE_END_RE = re.compile(r"[.?!…][\"'”’)\]]*$")

# A turn may be closed at a sentence end once it has run this many cues, so a
# long stretch of narration becomes several paragraphs, each with a time of
# its own, instead of one block several minutes long.
MAX_TURN_CUES = 10

# A time marker is written at least this often.
MARKER_SECONDS = 300

# Share of cues naming more than one speaker above which an SRT is treated as
# a caption track. An SRT converted from Meet's Transcript document
# (`scripts/meet_transcript.py`) has one whole utterance per cue and never
# more than one speaker, so it needs no rebuilding and is left alone.
CAPTION_TRACK_MIN_SHARED = 0.05


class Turn:
    """One speaker's uninterrupted stretch of speech."""

    __slots__ = ("speaker", "start_seconds", "text", "first_cue", "last_cue")

    def __init__(self, speaker, start_seconds, text, cue_index):
        self.speaker = speaker
        self.start_seconds = start_seconds
        self.text = text
        self.first_cue = cue_index
        self.last_cue = cue_index

    def __repr__(self):
        return f"Turn({self.speaker!r}, {self.start_seconds}, {self.text!r})"


def is_caption_track(cues):
    """Whether these cues come from Meet's caption track (see above)."""
    spoken = [parts for _, parts in cues if parts]
    if not spoken:
        return False
    shared = sum(1 for parts in spoken if len({speaker for speaker, _ in parts}) > 1)
    return shared / len(spoken) >= CAPTION_TRACK_MIN_SHARED


def rebuild_turns(cues, max_turn_cues=MAX_TURN_CUES):
    """Join each speaker's text across consecutive cues into turns.

    *cues* is `parse_srt_cues()` output. A speaker's open turn continues when
    they are heard again in the same cue or the very next one; or one cue
    later still, if what they have said so far does not end a sentence (a
    breath, or a cue the captions gave to someone talking over them). A turn
    that has run *max_turn_cues* cues ends at its next sentence end.

    Turns are returned in the order they began, so two people talking over
    each other come out as two whole turns, the earlier one first.
    """
    turns = []
    open_turn = {}  # speaker -> index into turns
    for index, (start_seconds, parts) in enumerate(cues):
        for speaker, text in parts:
            turn = turns[open_turn[speaker]] if speaker in open_turn else None
            continues = False
            if turn is not None:
                gap = index - turn.last_cue
                ended = bool(SENTENCE_END_RE.search(turn.text))
                long_enough = index - turn.first_cue >= max_turn_cues
                if gap == 0:
                    continues = True
                elif gap == 1:
                    continues = not (long_enough and ended)
                elif gap == 2:
                    continues = not ended
            if continues:
                turn.text += " " + text
                turn.last_cue = index
            else:
                turns.append(Turn(speaker, start_seconds, text, index))
                open_turn[speaker] = len(turns) - 1
    return turns


def format_turns(turns, marker_seconds=MARKER_SECONDS, stamp_each_turn=False):
    """Render turns in the published transcript's own markdown shape.

    `**Speaker:** text` paragraphs separated by blank lines, with a
    `### [HH:MM:SS]` marker whenever *marker_seconds* have passed. With
    *stamp_each_turn* every paragraph is prefixed with its own start time
    instead, for a reader that has to cite where something was said.
    """
    out = []
    last_marker = None
    for turn in turns:
        if stamp_each_turn:
            out.append(f"[{format_time(turn.start_seconds)}] **{turn.speaker}:** {turn.text}")
        else:
            bucket = turn.start_seconds // marker_seconds
            if bucket != last_marker:
                out.append(f"### [{format_time(bucket * marker_seconds)}]")
                last_marker = bucket
            out.append(f"**{turn.speaker}:** {turn.text}")
    return "\n\n".join(out) + ("\n" if out else "")


def word_sequences(items):
    """Each speaker's words, in order: the invariant the rebuild must keep.

    *items* is an iterable of (speaker, text). Used by the tests and by
    `turns_from_srt` to prove nothing was lost.
    """
    words = {}
    for speaker, text in items:
        words.setdefault(speaker, []).extend(text.split())
    return words


def turns_from_srt(srt_text, stamp_each_turn=False):
    """The recap model's view of an SRT, or None when it needs no rebuilding.

    Returns (markdown, info). *markdown* is None when the SRT is not a caption
    track, or when the rebuilt turns do not hold exactly the captions' words
    (which would be a bug here, and must never reach a recap); *info* says
    which, and carries the counts that go in the run log.
    """
    cues = parse_srt_cues(srt_text)
    cue_parts = [(speaker, text) for _, parts in cues for speaker, text in parts]
    info = {"cues": len(cues), "cue_parts": len(cue_parts)}
    if not cue_parts:
        info["reason"] = "no dialogue in the captions"
        return None, info
    if not is_caption_track(cues):
        info["reason"] = "not a caption track (one speaker per cue)"
        return None, info

    turns = rebuild_turns(cues)
    info["turns"] = len(turns)
    if word_sequences(cue_parts) != word_sequences((t.speaker, t.text) for t in turns):
        info["reason"] = "rebuilt turns do not match the captions word for word"
        return None, info
    info["reason"] = "rebuilt from caption cues"
    return format_turns(turns, stamp_each_turn=stamp_each_turn), info


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.strip().split("Usage")[-1].strip("- \n"), file=sys.stderr)
        return 2
    srt_text = Path(argv[0]).read_text(encoding="utf-8")
    markdown, info = turns_from_srt(srt_text)
    print(f"{info}", file=sys.stderr)
    if markdown is None:
        return 1
    sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
