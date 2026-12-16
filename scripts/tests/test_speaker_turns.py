"""Unit tests for rebuilding speaker turns from Meet's caption cues.

Run with:  python -m pytest scripts/tests/ -q

Meet's caption track is cut into 4-second cues that each name everyone heard
in the window, so the published transcript alternates half-sentences between
speakers. The recaps of Sessions 70 and 71 were written from that and each
needed about two dozen corrections: numbers attached to the wrong blow, quotes
assembled from two speakers. These tests pin the rebuild that gives the recap
model whole turns instead, and above all that it never adds, drops or reorders
a speaker's words.
"""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import speaker_turns as st  # noqa: E402


def srt(*cues):
    """Build a Meet-shaped SRT. Each cue is a list of (speaker, text)."""
    out = []
    for n, parts in enumerate(cues, start=1):
        start = n * 4
        stamp = lambda s: f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d},000"  # noqa: E731
        body = "\n-\n\n".join(f"({speaker})\n{text}" for speaker, text in parts)
        out.append(f"{n}\n{stamp(start)} --> {stamp(start + 4)}\n{body}\n")
    return "\n".join(out)


def turns_of(*cues, **kwargs):
    return [(t.speaker, t.text) for t in st.rebuild_turns(st.parse_srt_cues(srt(*cues)), **kwargs)]


# --------------------------------------------------------------------------- #
#  The rebuild                                                                 #
# --------------------------------------------------------------------------- #

def test_overlapping_speakers_each_get_their_whole_sentence():
    # The published transcript reads this as four alternating fragments.
    assert turns_of(
        [("Taylor", "He swings the halberd and"), ("Luke", "Wait, do I")],
        [("Taylor", "hits for twenty-two."), ("Luke", "get advantage?")],
    ) == [
        ("Taylor", "He swings the halberd and hits for twenty-two."),
        ("Luke", "Wait, do I get advantage?"),
    ]


def test_turns_come_out_in_the_order_they_began():
    assert [s for s, _ in turns_of(
        [("Justin", "I rolled a")],
        [("Justin", "nineteen"), ("Topher", "Nice.")],
        [("Justin", "to hit.")],
    )] == ["Justin", "Topher"]


def test_a_one_cue_gap_is_bridged_only_mid_sentence():
    # Mid-sentence: the cue in between went to someone talking over them.
    assert turns_of(
        [("Taylor", "The demon turns and")],
        [("Luke", "Oh no.")],
        [("Taylor", "looks straight at you.")],
    ) == [("Taylor", "The demon turns and looks straight at you."), ("Luke", "Oh no.")]
    # After a finished sentence the same gap starts a new turn.
    assert turns_of(
        [("Taylor", "The demon turns.")],
        [("Luke", "Oh no.")],
        [("Taylor", "Roll initiative.")],
    ) == [("Taylor", "The demon turns."), ("Luke", "Oh no."), ("Taylor", "Roll initiative.")]


def test_a_longer_gap_always_starts_a_new_turn():
    assert turns_of(
        [("Taylor", "The demon turns and")],
        [("Luke", "Oh no.")],
        [("Luke", "Oh no no no.")],
        [("Taylor", "looks straight at you.")],
    ) == [
        ("Taylor", "The demon turns and"),
        ("Luke", "Oh no. Oh no no no."),
        ("Taylor", "looks straight at you."),
    ]


def test_a_long_turn_closes_at_a_sentence_end():
    # Three cues is "long" here; the turn runs on until a sentence finishes.
    assert turns_of(
        [("Taylor", "One")], [("Taylor", "two")], [("Taylor", "three")],
        [("Taylor", "four.")], [("Taylor", "Five")], [("Taylor", "six.")],
        max_turn_cues=3,
    ) == [("Taylor", "One two three four."), ("Taylor", "Five six.")]


def test_closing_quotes_do_not_hide_a_sentence_end():
    assert turns_of(
        [("Taylor", 'He says, "Leave."')],
        [("Luke", "Rude.")],
        [("Taylor", "Then he leaves.")],
    )[0] == ("Taylor", 'He says, "Leave."')


def test_a_speaker_named_twice_in_one_cue_stays_one_turn():
    assert turns_of(
        [("Unidentified Speaker", "Hello."), ("Unidentified Speaker", "Hi there.")],
    ) == [("Unidentified Speaker", "Hello. Hi there.")]


def test_rebuild_keeps_every_word_in_each_speakers_order():
    rng = random.Random(70_71)
    speakers = ["Taylor", "Luke", "Justin", "Topher"]
    vocabulary = ["roll", "nineteen.", "wait", "the", "demon", "falls!", "okay", "and", "so?"]
    for _ in range(200):
        cues = []
        for _ in range(rng.randint(1, 40)):
            present = rng.sample(speakers, rng.randint(0, 3))
            cues.append([(s, " ".join(rng.choices(vocabulary, k=rng.randint(1, 6)))) for s in present])
        parsed = st.parse_srt_cues(srt(*cues))
        flat = [(s, t) for _, parts in parsed for s, t in parts]
        turns = st.rebuild_turns(parsed)
        assert st.word_sequences(flat) == st.word_sequences((t.speaker, t.text) for t in turns)
        assert [t.start_seconds for t in turns] == sorted(t.start_seconds for t in turns)


# --------------------------------------------------------------------------- #
#  Which transcripts are rebuilt                                               #
# --------------------------------------------------------------------------- #

def test_a_transcript_document_srt_is_left_alone():
    # scripts/meet_transcript.py writes one whole utterance per cue.
    text = srt(
        [("Taylor", "The demon turns and looks straight at you.")],
        [("Luke", "Oh no.")],
        [("Taylor", "Roll initiative.")],
    )
    markdown, info = st.turns_from_srt(text)
    assert markdown is None
    assert "not a caption track" in info["reason"]


def test_an_srt_with_no_dialogue_is_left_alone():
    markdown, info = st.turns_from_srt("1\n00:00:04,000 --> 00:00:08,000\n\n")
    assert markdown is None
    assert "no dialogue" in info["reason"]


def test_a_rebuild_that_loses_a_word_is_never_used(monkeypatch):
    real = st.rebuild_turns

    def lossy(cues, **kwargs):
        turns = real(cues, **kwargs)
        turns[0].text = turns[0].text.rsplit(" ", 1)[0]
        return turns

    monkeypatch.setattr(st, "rebuild_turns", lossy)
    markdown, info = st.turns_from_srt(srt(
        [("Taylor", "He swings the halberd and"), ("Luke", "Wait, do I")],
        [("Taylor", "hits for twenty-two."), ("Luke", "get advantage?")],
    ))
    assert markdown is None
    assert "word for word" in info["reason"]


# --------------------------------------------------------------------------- #
#  The text the recap model reads                                              #
# --------------------------------------------------------------------------- #

CAPTIONS = srt(
    [("Taylor", "He swings the halberd and"), ("", "Wait, do I")],
    [("Taylor", "hits for twenty-two."), ("", "get advantage?")],
)


def test_output_has_the_published_transcripts_shape():
    markdown, info = st.turns_from_srt(CAPTIONS)
    assert info["turns"] == 2 and info["cue_parts"] == 4
    assert markdown == (
        "### [00:00:00]\n\n"
        "**Taylor:** He swings the halberd and hits for twenty-two.\n\n"
        # The cleaner's label for a cue Meet could not name, which the
        # generator's prompt note looks for.
        "**Unidentified Speaker:** Wait, do I get advantage?\n"
    )


def test_a_marker_is_written_when_five_minutes_have_passed():
    turns = [st.Turn("Taylor", 10, "One.", 0), st.Turn("Luke", 290, "Two.", 1),
             st.Turn("Taylor", 301, "Three.", 2), st.Turn("Luke", 3725, "Four.", 3)]
    assert st.format_turns(turns).split("\n\n") == [
        "### [00:00:00]", "**Taylor:** One.", "**Luke:** Two.",
        "### [00:05:00]", "**Taylor:** Three.",
        "### [01:00:00]", "**Luke:** Four.\n",
    ]


def test_each_turn_can_carry_its_own_time():
    markdown, _ = st.turns_from_srt(CAPTIONS, stamp_each_turn=True)
    assert markdown.split("\n\n") == [
        "[00:00:04] **Taylor:** He swings the halberd and hits for twenty-two.",
        "[00:00:04] **Unidentified Speaker:** Wait, do I get advantage?\n",
    ]
