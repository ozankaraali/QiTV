"""An offline speech model on live sound with no forced cuts (our Turkish Moonshine, which reads
whole pieces only and gives no word times).

Pieces cut to the captions' lead lost words at the cuts (the owner, 2026-11-07: right after a
tune, "Burada her | yeni bir mücadele var" lost "gün"; "geldik | bir hafta sonu" lost "iyi"):
read with the whole sentence, both words come out right. So here a piece is an utterance, from
the voice detector's speech to a pause (pieces.Cutter, long enough for any sentence), read whole
once it ends. Only when the picture is about to reach its words and it has not ended does
anything else happen: it ends at its longest pause between words of SPLIT_PAUSE_S or more (read
whole up to there); with none (music under the words holds the detectors), it is read again as
it grows and the line two readings in a row agree on (LocalAgreement) is written at the last
moment, never a reading's last word nor the words of its last half second: the word cut in two
at the end of what was heard so far is never written. Once words are written, a reading begins
CONTEXT_S before their end, at a pause between words, so what is read stays short however long
the utterance runs; its words continue the written ones (`continues`: the model may write those
a little differently, only what follows is new). They are matched against the written words
from well before where the reading begins (HELD_S), the words' guessed times being no more than
guesses, and the same word said again is told apart by where they put it.

2026-11-07, the owner's first live test: a line came again without its first word (a reading
held more written words than their guessed times said, and those were taken for new), and
"odada bunu konuşuyorlar" came as "odada bu." and "konuşuyorlar." (a cut at an 80 ms hush inside
"bunu", the pause it was cut at being any of 80 ms or more). 2026-11-08, a drama: a phrase came
as its first word and its third ("Kara", then "yolunu kesti." for "kara kedi yolunu kesti"): the
last written word, read again run together with the next one ("Karakedi"), was taken for itself.
Now what follows it in such a word is new when an earlier reading heard it apart
(`joined_rest`), and a written word read again in two (or two run together) is no new word.

Measured (2026-11-07, held-out drama and read speech joined into live-like streams, the
captions' 8 s distance, a tune at each start): 24.8 % of words wrong against 26.5 % for pieces
of up to 6 s and 35 % for the 2 s pieces right after a tune; under a music bed 25.6 % against
28.6 % and 39.6 %; about 1.7 times the reading of 6 s pieces.

Without word times, the words are spread over the voiced windows of the sound they came from,
by their letters (`place`). Lines follow services.captions.streaming's `line_end` (a sentence's
end, two rows at most, six seconds at most).

- An utterance leads in from the first voiced window up to LOOKBACK_S before the detector's
  first speech window (the detector says speech late, and the word that started the sound was
  lost; the owner, 2026-11-07: "İhtiyar, hayırlı akşamlar" shown as "Hayırlı akşamlar"), not
  from further back: sound before the voice changed the first words (0.8 s more before each
  utterance: 3 words in 100 more wrong on a drama stream).
- One that runs very long ends at a pause between words after its written words (`LONG_S`);
  with none, at its quietest window (`LONGEST_HELD_S`), the next part reading its last
  OVERLAP_S again (the word cut there is left to it, the words it reads again are not new).
- The picture's pace (`time_left`): a picture that has not moved for a moment waits for the
  captions' distance (the live picture's "Starting captions…") and plays on at 1x from there.
- 2026-12-11: a word or two said alone ("Peki.", "Tamam.") is read without the silence after
  it, twice, and written when the readings agree (`short_lines`, with a model that gives word
  times; the measurements are at SHORT_LEADS_S).
- 2026-12-12: an utterance going on is read again only when new sound has come, and an HLS
  channel's comes a segment at a time. What a reading heard clear after the line it wrote is
  the next line, written when its time comes if no reading came in between (`_grow`). Measured
  on a drama's quarrel, 6 s segments, the picture 10 s behind: of 158 lines 15 came after
  their words had ended, none after the change; with sound that comes all the time, none either
  way.
- 2.17.10: with a model that gives word times, a short line that follows the one before
  closely starts where that one ended, so that the captions show the two as one
  (`fuller_lines`, JOIN_PAUSE_S).
"""

from __future__ import annotations

from array import array
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import logging
import time
from typing import Optional
import unicodedata

from services.captions.pieces import (
    BRIEF_WINDOWS,
    END_PAUSE_S,
    RATE,
    SHORT_VOICE_S,
    WINDOW,
    Cutter,
    Piece,
)
from services.captions.streaming import (  # where a line ends, and the picture's pace
    FIRST_WORD_S,
    HELD_AFTER_S,
    HOLDBACK_S,
    MARGIN_S,
    MAX_LINE_CHARS,
    SENTENCE_ENDS,
    Word,
    line_end,
    time_left,
)

logger = logging.getLogger(__name__)

LOOKBACK_S = 0.6  # an utterance leads in from the first voiced window this long before speech
LONGEST_S = 30.0  # the cutter's own length: never reached, LONGEST_HELD_S ends one first
LONG_S = 14.0  # an utterance this long ends at a pause between words after its written words
LONGEST_HELD_S = 24.0  # ... and at this length with none: at its quietest, read again past it
FIRST_READ_S = 1.0  # an utterance is read again only once it is this long
CONTEXT_S = 2.0  # a reading past written words begins about this long before their end
STEP_S = 0.8  # the least sound between two readings of an utterance going on...
STEP_SHARE = 1.5  # ... and at least this many times the last reading's time
MIN_SPEECH_SHARE = 0.3  # less of an utterance was speech: music the detector caught
PASSED_S = 1.0  # an utterance the picture passed by this much is not read
JOIN_GAP_S = 0.3  # a line this near the one before goes on from it (ui.captions_controller)
_COST_START = 0.15  # seconds a reading takes per second of sound, until measured
SPLIT_PAUSE_S = 0.2  # a pause between words an utterance going on may end at (a word's own
# stops and hushes are shorter: the owner, 2026-11-07, "odada bu|nu konuşuyorlar" at 80 ms)
SPLIT_SLACK_S = 0.3  # it ends this much (and a reading) before its first words would be late
# 2.17.10. The owner, 2.16.7's captions beside today's: "M feels easier to read with overall
# sentences". The captions join a short line to the one before when it starts within 0.3 s of
# that one's end (2.9.5): 2.16.7's lines did, and two or three sentences showed as one, 43 % of
# what showed in six minutes of a recording (median 42 characters, 3.2 s on screen). A writer with
# the model's own word times starts each line FIRST_WORD_S before its first word, which after a
# pause under 0.3 s is before the end of the line it follows: the captions took those for no
# lines to join, 4 % of what showed had two sentences (median 23 characters, 1.9 s on screen)
# and each sentence took the one before off the screen. Such a line now starts at that line's
# end when the captions can join the two (`_beside`). The same evening, the owner's log of a
# news programme: "bulundu went to another line idk why". The writer judged for the captions
# whether two lines fit their two rows (84 characters) and whether the line before was on screen
# yet; their rows held 102 characters, and they show a line up to a second after its word
# while the one before is read. So a sentence's last word ("... hemen ihbarda" / "bulundu.")
# and the rest of one cut at 84 characters came alone, where 2.16.7's showed with the line
# before. For the rest of a sentence it is now theirs to say. For a line that begins a
# sentence the writer still judges: moved for nothing it comes up to 0.3 s after its word, and
# leaving that to them for every line moved a fifth of the lines for a tenth more joins. It
# judges by what their rows do hold, though (JOIN_FITS), the owner again, of a last short
# sentence that came alone, one character over 84 with the two before it: "why not in the first
# line". The captions show as one what fits two rows at their smallest size, eight tenths of
# the usual: of the stored lines put together nothing under 113 characters failed to fit, at
# any size of the window (the text grows with it), and nothing under 100 in a wide font.
JOIN_PAUSE_S = FIRST_WORD_S + JOIN_GAP_S  # the pause such a line follows the one before by
JOIN_FITS = MAX_LINE_CHARS * 5 // 4  # characters the captions show as one (two rows, smaller)
JOIN_LONGEST_S = 3.5  # a line said in this long at most joins (the captions' own limit)
JOIN_AHEAD_S = 0.5  # the picture this far or more from the line before: it is not on screen yet
JOIN_LAG_S = 1.0  # the captions show a line up to this long after its word (their LAG_S)
OVERLAP_S = 1.5  # the next part reads this much of a part again: its last word comes whole there
HELD_S = 3.0  # a reading's words are matched against the written words up to this much before
# where it begins as their guessed times tell (the guesses can be a second or two off)
CARRIED_WORDS = 12  # the words of a split part the next part's readings are matched against
# 2026-12-11, the owner: "still some lines are skipping idk if there's a ai writing, or ui, or
# silero vad issue". Nothing said where a line was lost: an utterance that gives no line is now
# told to `dropped` with why (the captions process counts them in its log)
LITTLE_SPEECH = "too little speech"
PASSED = "behind the picture"
NOTHING_WRITTEN = "nothing written"
DIFFER = "two readings differ"
# 2026-12-11, the owner: "but we have one word sentences like peki, tamam". A line whose voice
# is no longer than pieces.SHORT_VOICE_S is read twice (`short_lines`), the sound ending
# SHORT_TAIL_S after the voice and beginning each of SHORT_LEADS_S before it, and written when
# both readings wrote the same letters. When they differ the piece is read whole as before, and
# its words are written when it wrote what one of the two did. Measured that day with the
# Turkish Parakeet, a synthetic voice:
# - The silence after the voice is what loses a word said alone (26 words at three speeds, 78
#   lines). The 35 the held detector never took for speech, read once with 0.2 s before the
#   voice: 30 right with 0.1 s after it, 21 with 0.25 s, 7 with 0.4 s, 9 with 0.6 s. The 43 it
#   took, read whole as before (the detector's hold and the piece's tail follow the voice, 0.6
#   s and more): 27 right; with 0.1 s after: 42. Whole sentences do not care (a script of 40
#   lines: 7 words of 169 wrong with 0.1 s, 6 with 0.25 s).
# - One reading alone writes words nobody said: for the 116 short voices in 8 minutes of alert
#   sounds and 68 minutes of instrument loops, a reading with 0.2 s before the voice wrote 19
#   words, the two that must agree one ("Bu."), with the whole reading to side with one, two.
#   The model's own sureness did not tell them apart.
# - A quiet line after a loud one: the detector hears its voice late, and the shorter lead
#   cuts into its first sound ("Buraya gel." read "oraya gel.", "Dur bir dakika." read "Bir
#   dakika."): of 8 such lines 5 right by the two readings alone, 8 with the whole one.
# - Short voices 0.6 s and more apart in one utterance (the held detector's hold joins what
#   comes within about a second: "Gel!", "Anne!", "Hayır." 0.8 s apart) are each read so, on
#   their own: read together the model wrote one of them or none. An utterance with a longer
#   voice in it is read whole as before: a word between two sentences came out right 30 times
#   of 31.
# - Through the whole writer, before and now: the 78 words said alone 25 and 73 shown (16
#   wrong words and none); 52 said 0.7 to 1.1 s apart 18 and 41; 80 lines of two and three
#   words 66 and 78; the script of 40 lines 38 and 39; over music 32 and 33. Nobody speaking,
#   76 minutes: two one-word lines before and now.
# - With sound under the voice the model loses fewer words said alone to begin with (digital
#   silence after one is its worst case): the same 78 over a noise floor 30 dB under the voice
#   57 and 72 shown, over music 20 dB under it 54 and 70, 10 dB under it 56 and 64. Lines of
#   two and three words over that music: 72 of 80 and 71, three lines nobody said and one.
# - What it costs: quiet short answers right after loud lines, 53 of 68 shown before and 49
#   now. The readings begin and end by the detector's voice, and a quiet first or last word
#   is not always part of it ("Çok teşekkürler." read "Teşekkürler.", twice).
SHORT_LEADS_S = (0.2, 0.1)
SHORT_TAIL_S = 0.1


def norm(word: str) -> str:
    """A word as two readings are compared: no case, no marks, Turkish's dotted and dotless i."""
    word = unicodedata.normalize("NFKC", word).replace("İ", "i").replace("I", "ı").casefold()
    return "".join(c for c in word if unicodedata.category(c)[0] not in "PS")


def continues(written: Sequence[str], heard: Sequence[str], expect: Optional[int] = None) -> int:
    """Where the words `heard` (a reading of the sound the words `written` came from, and more)
    go on past them: the j for which heard[:j] is nearest `written`. A word changed costs less
    the more alike the two are (a word read a little differently is the same word), two words
    not alike as much as one missed and one added (a reading that holds none of the written
    words never takes its new words for them); a word read again in two ("Karakedi", "Kara
    kedi"), or two read again run together, costs nothing; of two
    places as near, the one nearest `expect` (how many written words the reading should hold,
    by their guessed times: the same word said again is told apart by where it is), else the
    earlier, so that a written word the reading left out costs it no new word."""
    a = [norm(w) for w in written]
    b = [norm(w) for w in heard]
    if not a:
        return 0
    previous = [float(j) for j in range(len(b) + 1)]  # distances of a[:0] to b[:j]
    before = previous  # (of a[:i - 2])
    for i in range(1, len(a) + 1):
        row = [float(i)] + [0.0] * len(b)
        for j in range(1, len(b) + 1):
            x, y = a[i - 1], b[j - 1]
            alike = 1.0 if x == y else SequenceMatcher(None, x, y).ratio()
            # a word read a little differently costs less the more alike; two words that are
            # not alike are no change of one word but two (one gone, one come)
            change = 2.0 * (1.0 - alike) if alike >= 0.6 else 2.0
            row[j] = min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + change)
            if j >= 2 and x == b[j - 2] + y:
                row[j] = min(row[j], previous[j - 2])  # the written word read in two
            if i >= 2 and y == a[i - 2] + x:
                row[j] = min(row[j], before[j - 1])  # two written words read as one
        before, previous = previous, row
    best = min(previous)
    near = [j for j, d in enumerate(previous) if d <= best + 1e-9]
    # Of places as near and as far from `expect`, one that ends on the last written word: a word
    # said again that the written words hold once ("yeter yeter") made the earlier place as near,
    # and the words after it were written again (2026-11-08, an eval drama clip).
    return min(
        near,
        key=lambda j: (0 if expect is None else abs(j - expect), not (j and b[j - 1] == a[-1]), j),
    )


def joined_rest(written: str, heard: str, said_next: Sequence[str]) -> Optional[str]:
    """The word after `written` when a reading wrote the two run together (`heard`, the word
    `continues` matched to `written`, "Karakedi" for "Kara"): what follows `written` in it,
    but only when an earlier reading heard that word on its own right after `written`
    (`said_next`, its words past the written ones: "kedi", or the "ke" its end cut). Else None:
    `heard` is `written` read a little differently ("seviyor", "seviyorum")."""
    a, b = norm(written), norm(heard)
    rest = b[len(a) :]
    nxt = norm(said_next[0]) if said_next else ""
    if not a or not b.startswith(a) or len(rest) < 2 or not nxt:
        return None
    short = min(len(rest), len(nxt))
    if rest != nxt and (len(rest) < 3 or short < 2 or rest[:short] != nxt[:short]):
        return None
    count = 0
    for i, letter in enumerate(heard):  # `heard` past the letters of `written`
        count += len(norm(letter))
        if count >= len(a):
            tail = heard[i + 1 :]
            while tail and not tail[0].isalnum():
                tail = tail[1:]
            return tail or None
    return None


def _letters(words: Sequence[Word]) -> str:
    """What a reading wrote, as two readings of a short line are compared: its letters (the
    same words cut otherwise, "Hiç bir yere" and "Hiçbir yere", are the same)."""
    return "".join(norm(word.text) for word in words)


def words_of(text: str) -> list[str]:
    """A reading's words; a mark on its own (" .", " ''") goes with the word before it."""
    out: list[str] = []
    for token in text.split():
        if out and not any(c.isalnum() for c in token):
            out[-1] += token
        elif any(c.isalnum() for c in token):
            out.append(token)
    return out


def ends_sentence(text: str) -> bool:
    """A line that ends with a sentence's mark or a comma (before closing quotes)."""
    return text.rstrip("'\"”’»)").endswith(SENTENCE_ENDS + (",",))


def agreed(first: Sequence[str], second: Sequence[str]) -> int:
    """How many words two readings begin with alike."""
    n = 0
    for x, y in zip(first, second):
        if norm(x) != norm(y):
            break
        n += 1
    return n


def pause_in(voiced: Sequence[bool], lo: int, hi: int) -> int:
    """The window inside the longest run of unvoiced windows in [lo, hi), else `hi`."""
    best, longest, run = hi, 0, 0
    for i in range(max(0, lo), min(hi, len(voiced))):
        run = 0 if voiced[i] else run + 1
        if run and run >= longest:
            best, longest = i - run // 2, run
    return best


def place(words: Sequence[str], start: float, voiced: Sequence[bool]) -> list[Word]:
    """`words` spread over the voiced windows from timeline second `start` (`voiced`: per
    window from there), each by its letters; over all of it when none is voiced."""
    step = WINDOW / RATE
    spans = [i for i, v in enumerate(voiced) if v] or list(range(len(voiced)))
    if not words:
        return []
    if not spans:
        return [Word(w, 0, 0, start, start) for w in words]
    weights = [len(w) + 1 for w in words]
    total = float(sum(weights))
    out, done = [], 0.0
    for text, weight in zip(words, weights):
        first = spans[min(len(spans) - 1, int(done / total * len(spans)))]
        done += weight
        last = spans[max(0, min(len(spans) - 1, int(done / total * len(spans)) - 1))]
        out.append(Word(text, 0, 0, start + first * step, start + (last + 1) * step))
    return out


@dataclass
class _Utterance:
    start: float  # timeline, the piece's (with its lead-in)
    # what of the part before it reads again (a split: OVERLAP_S): those words, and where the
    # words not told yet begin (the word left to it)
    carried: list[Word] = field(default_factory=list)
    told_to: float = float("-inf")
    left: list[str] = field(default_factory=list)  # the word left to it, as that part heard it
    written: list[Word] = field(default_factory=list)  # its words written so far
    heard: list[str] = field(default_factory=list)  # the last reading's words past them
    read_to: float = float("-inf")  # the end of the sound the last reading had
    ready: list[Word] = field(default_factory=list)  # the line to write when its time comes
    sure: bool = False  # two readings agree on `ready` (else one alone, its end held back)
    clear: list[Word] = field(default_factory=list)  # the last reading's words but its end

    def unwritten(self, piece: Piece) -> tuple[float, list[bool]]:
        """Where its words not written yet begin, and the voiced windows from there."""
        at = self.written[-1].end if self.written else max(piece.start, self.told_to)
        skip = max(0, round((at - piece.start) * RATE / WINDOW))
        return piece.start + skip * WINDOW / RATE, piece.voiced[skip:]


class GrowingWriter:
    """One run's utterances: `push` placed sound in (the voice detector only), `work` reads
    what is due and gives back the lines it completes (text, start, end on the timeline)."""

    def __init__(
        self,
        decode: Callable[[array], str],
        is_speech: Callable[[array], bool],
        is_voiced: Callable[[array], bool],
        viewer: list,
        *,
        clock: Callable[[], float] = time.monotonic,
        decode_words: Optional[Callable[[array, float], list[Word]]] = None,
        min_speech_share: float = MIN_SPEECH_SHARE,
        margin_s: float = MARGIN_S,
        dropped: Optional[Callable[[str, float, float], None]] = None,
        short_lines: bool = False,
        groups: Optional[Callable[[Sequence[str], bool], list[tuple[int, int]]]] = None,
        fuller_lines: bool = False,
    ) -> None:
        self.decode = decode  # whole sound -> the model's text, already cleaned (guards)
        # 2026-12-12: the words that are written as one (a number of several words: the
        # language's own rule, services.captions.numbers_tr.groups); no line ends inside
        self._groups = groups
        # 2.17.10: a short line that follows the one before closely is given to the captions
        # so that they show the two as one (JOIN_PAUSE_S, `_beside`); with a model that gives
        # word times (another's lines are, as they are)
        self._fuller = fuller_lines and decode_words is not None
        # the lines the captions show as one so far: the first one's start, their characters
        self._block: tuple[float, int] = (float("-inf"), 0)
        self._cut = False  # the last line ended inside a sentence
        # an utterance that gave no line: why (LITTLE_SPEECH, ...), its start and its end
        self._dropped = dropped
        self.ended = 0  # utterances (and their parts) that ended
        self._decode_words = decode_words  # optional: whole sound + offset -> native timed Words
        self._min_speech_share = min_speech_share
        self._margin_s = margin_s
        # short lines read twice, and a short voice the held detector never took for speech
        # read at all (SHORT_LEADS_S); the readings are told where they begin (`decode_words`)
        self.short_lines = short_lines and decode_words is not None
        self.cutter = Cutter(
            is_speech,
            is_voiced,
            longest=LONGEST_S,
            lookback=LOOKBACK_S,
            short_voices=self.short_lines,
        )
        self.viewer = viewer  # [position], the picture's timeline second
        self.clock = clock
        # a split part's end read again by the next part: where that begins, where its words
        # not told yet begin, the words told so far, the word left to it (as heard)
        self._carry: tuple[float, float, list[Word], list[str]] = (
            float("nan"),
            float("-inf"),
            [],
            [],
        )
        self.newest = float("-inf")
        self.cost = _COST_START
        self.readings = 0
        self.partial_readings = 0
        self.read_s = 0.0  # seconds of sound read, all readings
        self._ended: deque[Piece] = deque()
        self._utterance: Optional[_Utterance] = None
        self._pending: list[Word] = []  # written, not yet in a line
        self._pending_final = False  # they end an utterance: the last line takes a full stop
        # where the picture was, when it last moved: waiting until it is seen to move (a run
        # starts with it waiting for the captions' distance, or there already)
        self._seen = (float(viewer[0]), clock() - HELD_AFTER_S)
        # 2.10: seconds before the picture gets to a line that it must be out by (the run sets
        # it: TRANSLATE_LEAD_S while translating, its translator's time; else 0)
        self.reserve = 0.0
        self._last = (float("-inf"), float("-inf"))  # the last line's start and end

    # ---- in ------------------------------------------------------------------------------
    def push(self, at: float, samples: array) -> None:
        self.newest = at + len(samples) / RATE
        self._ended.extend(self.cutter.push(at, samples))

    def feed(self, at: float, samples: array) -> list[tuple[str, float, float]]:
        self.push(at, samples)
        return self.work()

    def flush(self) -> list[tuple[str, float, float]]:
        """The end of the sound: what is going on is read whole."""
        self._ended.extend(self.cutter.flush())
        lines = self.work()
        return lines + self._lines(everything=True)

    # ---- the picture ---------------------------------------------------------------------
    def time_left(self, t: float) -> float:
        """Seconds until the picture gets to timeline second `t`, `reserve` sooner: what a line
        there has left to be out by."""
        now, position = self.clock(), float(self.viewer[0])
        if position != self._seen[0]:
            self._seen = (position, now)
        return time_left(t - self.reserve, position, now - self._seen[1], self.newest)

    def frontier(self) -> float:
        """The timeline second up to which lines are out (what is not, is still to come)."""
        if self._pending:
            return self._pending[0].start
        if self._ended:
            return self._ended[0].start
        piece = self.cutter.open_piece()
        if piece is not None:
            utterance = self._utterance
            if utterance is not None and utterance.start == piece.start and utterance.written:
                return utterance.written[-1].end
            return piece.start
        return self.newest

    # ---- reading -------------------------------------------------------------------------
    def ahead(self, most: int = 12) -> list[str]:
        """The words read past the lines given out so far, as far as they are known: those
        written and not yet in a line, then the utterance's last reading past them (these may
        still change). 2.17.8: what follows a line, for the spelling model to read it with
        (services.captions.doubt)."""
        words = [word.text for word in self._pending]
        if self._utterance is not None:
            words += self._utterance.heard
        return words[:most]

    def work(self) -> list[tuple[str, float, float]]:
        lines: list[tuple[str, float, float]] = []
        while self._ended:
            lines += self._finish(self._ended.popleft())
        return lines + self._grow()

    def _read(self, samples: array) -> list[str]:
        started = self.clock()
        try:
            text = self.decode(samples)
        except Exception as error:
            logger.warning("AI captions: a reading failed: %s", type(error).__name__)
            text = ""
        took = self.clock() - started
        length = max(1.0, len(samples) / RATE)
        self.cost = 0.7 * self.cost + 0.3 * (took / length)
        self.readings += 1
        self.read_s += len(samples) / RATE
        return words_of(text)

    def _read_timed(self, samples: array, offset: float) -> list[Word]:
        assert self._decode_words is not None
        started = self.clock()
        try:
            words = self._decode_words(samples, offset)
        except Exception as error:
            logger.warning("AI captions: a reading failed: %s", type(error).__name__)
            words = []
        took = self.clock() - started
        length = max(1.0, len(samples) / RATE)
        self.cost = 0.7 * self.cost + 0.3 * (took / length)
        self.readings += 1
        self.read_s += len(samples) / RATE
        return words

    def _estimate(self, seconds: float) -> float:
        return self.cost * max(1.0, seconds)

    def _finish(self, piece: Piece) -> list[tuple[str, float, float]]:
        """An utterance ended (a pause, or cut long): read whole, its words past the written."""
        utterance = self._utterance
        if utterance is None or utterance.start != piece.start:
            utterance = self._new_utterance(piece)
        self._utterance = None
        self.ended += 1
        passed = piece.end + PASSED_S < float(self.viewer[0])
        if piece.speech_share < self._min_speech_share or passed:
            self._drop(LITTLE_SPEECH if not passed else PASSED, piece)
            return self._close(final=not piece.split)
        voices = self._short_voices(utterance, piece)
        if voices:
            placed, differed = self._read_voices(piece, voices)
            if differed and not placed:
                return self._close(final=True)  # (told already: not "nothing written")
        elif self._decode_words is not None:
            placed = self._new_timed_words(utterance, piece)
        else:
            new = self._new_words(utterance, piece)
            at, voiced = utterance.unwritten(piece)
            placed = place(new, at, voiced)
        if not placed and not utterance.written and not utterance.carried:
            self._drop(NOTHING_WRITTEN, piece)  # (no words of it before this reading either)
        if piece.overlap:
            # Split with no pause between words: its last word may be the one cut in two, so it
            # is left to the next part, which reads OVERLAP_S of this one again; the words it
            # has again are not new to it.
            again = piece.end - piece.overlap
            left_over = placed.pop() if placed else None
            told = utterance.carried + utterance.written + placed
            if left_over is not None:
                told_to = left_over.start
            else:
                told_to = utterance.written[-1].end if utterance.written else utterance.told_to
            left = [left_over.text] if left_over is not None else []
            self._carry = (again, max(told_to, utterance.told_to), told[-CARRIED_WORDS:], left)
        self._pending += placed
        return self._close(final=not piece.split)

    def _short_voices(self, utterance: _Utterance, piece: Piece) -> list[tuple[int, int]]:
        """The voices of an utterance of short lines, each as its first voiced window in the
        piece and the one after its last: END_PAUSE_S and more of no voice between two of them
        (a window or two of voice alone is none). None when it is not one: not asked for, a
        part of an utterance cut long, words of it written already, or a voice longer than
        SHORT_VOICE_S in it (read whole)."""
        if not self.short_lines or piece.split or utterance.written or utterance.carried:
            return []
        pause = round(END_PAUSE_S * RATE / WINDOW)
        voices: list[list[int]] = []  # first window, the one after the last, voiced windows
        for i, voiced in enumerate(piece.voiced):
            if not voiced:
                continue
            if voices and i - voices[-1][1] < pause:
                voices[-1][1:] = [i + 1, voices[-1][2] + 1]
            else:
                voices.append([i, i + 1, 1])
        if any((end - first) * WINDOW > SHORT_VOICE_S * RATE for first, end, _count in voices):
            return []
        return [(first, end) for first, end, count in voices if count >= BRIEF_WINDOWS]

    def _read_voices(self, piece: Piece, voices: list[tuple[int, int]]) -> tuple[list[Word], int]:
        """The words of an utterance of short lines, each voice read on its own, and how many
        of them were read two ways (told to `dropped`, each with its own time)."""
        placed: list[Word] = []
        differed = 0
        for first, end in voices:
            # (the piece whole holds every voice of it: it can side with a reading of its only one)
            words = self._read_short(piece, first, end, whole=len(voices) == 1)
            if words is None:
                differed += 1
                self._tell(
                    DIFFER, piece.start + first * WINDOW / RATE, piece.start + end * WINDOW / RATE
                )
            else:
                placed += words
        return placed, differed

    def _read_short(self, piece: Piece, first: int, end: int, whole: bool) -> Optional[list[Word]]:
        """A short line read twice, from each of SHORT_LEADS_S before its voice (the piece's
        windows `first` to `end`) to SHORT_TAIL_S after it: the first reading's words when both
        wrote the same letters (none when neither wrote any). When they differ, and `whole`,
        the piece read whole: its words when it wrote what one of the two did. Else None."""
        to = min(len(piece.samples), end * WINDOW + round(SHORT_TAIL_S * RATE))
        readings: list[list[Word]] = []
        for lead in SHORT_LEADS_S:
            begin = max(0, first * WINDOW - round(lead * RATE))
            readings.append(self._timed(piece, begin, to))
        once, again = (_letters(words) for words in readings)
        if once == again:
            return readings[0]
        third = self._timed(piece, 0, len(piece.samples)) if whole else []
        return third if third and _letters(third) in (once, again) else None

    def _timed(self, piece: Piece, begin: int, to: int) -> list[Word]:
        """A reading of the piece's samples from `begin` to `to`, its words inside the piece."""
        begins = piece.start + begin / RATE
        words = self._read_timed(piece.samples[begin:to], begins)
        for word in words:
            word.start = max(begins, min(piece.end, word.start))
            word.end = max(word.start, min(piece.end, word.end))
        return words

    def _tell(self, why: str, start: float, end: float) -> None:
        if self._dropped is not None:
            self._dropped(why, start, end)

    def _drop(self, why: str, piece: Piece) -> None:
        self._tell(why, piece.start, piece.end)

    def _close(self, final: bool) -> list[tuple[str, float, float]]:
        self._pending_final = final
        return self._lines(everything=True)

    def _grow(self) -> list[tuple[str, float, float]]:
        """The utterance going on: read again as the picture nears its words not written yet,
        and the line two readings agree on written once the picture is about to get there (if
        the utterance has not ended by then: it is read whole)."""
        piece = self.cutter.open_piece()
        if piece is None:
            return []
        utterance = self._utterance
        if utterance is None or utterance.start != piece.start:
            utterance = self._utterance = self._new_utterance(piece)
        length = piece.end - piece.start
        if length >= LONG_S:
            ended = self._split(utterance, piece, length >= LONGEST_HELD_S)
            if ended is not None:
                return ended
        if piece.end + PASSED_S < float(self.viewer[0]):
            return []  # the picture is past it (a seek): the time goes to what comes next
        at, voiced = utterance.unwritten(piece)
        # where the line of the first word not written yet shows
        shows = at + next((i for i, v in enumerate(voiced) if v), 0) * WINDOW / RATE - FIRST_WORD_S
        # what a reading takes: of the whole so far, or from CONTEXT_S before the written words
        reading = self._estimate(min(length, piece.end - at + CONTEXT_S + 0.6))
        step = max(STEP_S, STEP_SHARE * reading)
        left = self.time_left(shows)
        margin = self._margin_s
        last = left <= reading + margin  # no time for another reading after the next
        # two readings a step apart before that (unless the utterance ends first: read whole)
        due = left <= 2 * reading + step + margin
        fresh = piece.end - utterance.read_to >= (STEP_S / 2 if last else step)
        pause = None
        if due:
            # the longest pause between words long enough to be one (a sentence's end, more
            # often than a comma's), past its first second and the written words: it ends there
            # once its first words would otherwise come late
            lo = max(at, piece.start) + FIRST_READ_S
            pause = self.cutter.pause_between(lo, piece.end - 0.2, SPLIT_PAUSE_S)
            # (a reading's time more: one going on when the time comes delays it that much)
            if pause is not None and left <= 2 * reading + margin + SPLIT_SLACK_S:
                part = self.cutter.split_at(pause)
                return [] if part is None else self._finish(part)
        if length >= FIRST_READ_S and fresh and due and pause is None:
            if not utterance.sure or not last:
                self._read_again(utterance, piece, at, voiced)
        if utterance.ready and self.time_left(shows) <= reading + margin:
            taken, utterance.ready, utterance.sure = utterance.ready, [], False
            # and the last reading's words after it that would come late by the next time
            # (readings that agree on a word at a time fell behind the picture on a shouted
            # drama scene): never past its end, which `clear` leaves out
            for word in utterance.clear[len(taken) :]:
                if self.time_left(word.start - FIRST_WORD_S) > reading + step + MARGIN_S:
                    break
                taken.append(word)
            taken = utterance.clear[: self._whole(utterance.clear, len(taken), going_on=True)]
            # 2026-12-12: what that reading heard clear after them is the next line, written
            # when its time comes if no reading has come since. A reading waits for new sound,
            # and an HLS channel's comes a segment at a time: a quarrel with no pause between
            # the words, 6 s segments, and the lines after a reading's first came once the
            # picture had passed them (of 158 lines 15 never showed).
            rest = utterance.clear[len(taken) :]
            cut = line_end(rest, True) if rest else None
            ready = self._whole(rest, len(rest) if cut is None else cut + 1, going_on=True)
            utterance.ready = rest[:ready]
            utterance.clear = rest
            utterance.written += taken
            utterance.heard = utterance.heard[len(taken) :]
            self._pending += taken
            return self._lines()
        return []

    def _read_again(
        self, utterance: _Utterance, piece: Piece, at: float, voiced: list[bool]
    ) -> None:
        """A reading of the utterance so far: the first line of what it agrees on with the
        reading before is ready to write (or, alone, of what it heard but its last half second)."""
        self.partial_readings += 1
        if self._decode_words is not None:
            placed = self._new_timed_words(utterance, piece)
            new = [w.text for w in placed]
        else:
            new = self._new_words(utterance, piece)
            placed = place(new, at, voiced)
        before, utterance.heard, utterance.read_to = utterance.heard, new, piece.end
        same = agreed(before, new)
        utterance.sure = same > 0
        # never a reading's last word, nor the words of its last half second (as far as their
        # guessed times tell), agreed on or not: a word both readings' ends cut in two comes out
        # alike in both ("geçirmeniz", "geçirmenizi diliyorum")
        timed = len([w for w in placed if w.end <= piece.end - HOLDBACK_S])
        clear = max(0, min(len(new) - 1, timed))
        same = min(same, clear) if same else clear
        # the first line of it: the words after it may still be read whole
        cut = line_end(placed[:same], True) if same else None
        ready = self._whole(placed[:clear], same if cut is None else cut + 1, going_on=True)
        utterance.ready = placed[:ready]
        utterance.clear = placed[:clear]
        if utterance.ready and len(utterance.ready) == len(placed):
            # its last word: a full stop there is where the reading ended
            utterance.ready[-1].text = utterance.ready[-1].text.rstrip(".")

    def _new_words(self, utterance: _Utterance, piece: Piece) -> list[str]:
        """A reading of the utterance's sound so far, its words past the ones written. Once some
        are written it begins CONTEXT_S before their end (at a pause between words there): what
        is read stays short however long the utterance runs, and the model still hears the
        words that lead to the new ones."""
        skip = 0
        if utterance.written:
            step = WINDOW / RATE
            aim = round((utterance.written[-1].end - CONTEXT_S - piece.start) / step)
            if aim > round(1.0 / step):
                skip = pause_in(piece.voiced, aim - round(0.6 / step), aim + round(0.4 / step))
        begins = piece.start + skip * WINDOW / RATE
        heard = self._read(piece.samples[skip * WINDOW :])
        # Matched against the written words from HELD_S before where it begins, not only the
        # ones their guessed times put in it: the guesses can be a second off, and a written
        # word the reading had again was then new (the owner, 2026-11-07: a line written again
        # without its first word).
        told = utterance.carried + utterance.written
        held = [w.text for w in utterance.carried] + [
            w.text for w in utterance.written if w.end > begins - HELD_S
        ]
        expect = len([w for w in told if w.end > begins + 0.15])
        j = continues(held, heard, expect)
        new = heard[j:]
        if held and j:
            # The last written word read again run together with the next one: "Kara" was
            # written and this reading has "Karakedi" (the owner, 2026-11-08: the phrase came
            # as "Kara" and "yolunu kesti.").
            rest = joined_rest(held[-1], heard[j - 1], utterance.heard or utterance.left)
            if rest is not None:
                new = [rest] + new
        return new

    def _new_timed_words(self, utterance: _Utterance, piece: Piece) -> list[Word]:
        """Like `_new_words`, keeping native acoustic word timestamps from `decode_words`."""
        skip = 0
        if utterance.written:
            step = WINDOW / RATE
            aim = round((utterance.written[-1].end - CONTEXT_S - piece.start) / step)
            if aim > round(1.0 / step):
                skip = pause_in(piece.voiced, aim - round(0.6 / step), aim + round(0.4 / step))
        begins = piece.start + skip * WINDOW / RATE
        heard_words = self._read_timed(piece.samples[skip * WINDOW :], begins)
        for word in heard_words:
            word.start = max(begins, min(piece.end, word.start))
            word.end = max(word.start, min(piece.end, word.end))
        heard = [w.text for w in heard_words]
        told = utterance.carried + utterance.written
        held = [w.text for w in utterance.carried] + [
            w.text for w in utterance.written if w.end > begins - HELD_S
        ]
        expect = len([w for w in told if w.end > begins + 0.15])
        j = continues(held, heard, expect)
        new_words = heard_words[j:]
        if held and j:
            rest = joined_rest(held[-1], heard[j - 1], utterance.heard or utterance.left)
            if rest is not None:
                prev = heard_words[j - 1]
                new_words = [Word(rest, prev.first, prev.last, prev.start, prev.end)] + new_words
        return new_words

    def _new_utterance(self, piece: Piece) -> _Utterance:
        """The utterance of a piece that has begun; one that reads the end of a split part
        again carries that part's words."""
        again, told_to, words, left = self._carry
        if abs(again - piece.start) < 1e-3:
            return _Utterance(piece.start, carried=words, told_to=told_to, left=list(left))
        return _Utterance(piece.start)

    def _split(
        self, utterance: _Utterance, piece: Piece, anyway: bool
    ) -> Optional[list[tuple[str, float, float]]]:
        """A long utterance ends at its longest pause between words after its written words
        (they stay in it), read whole as one that ended; with no such pause it goes on
        (`anyway`: it ends at its quietest window there, and the next part reads OVERLAP_S of
        it again, so a word cut in two comes whole). None: it goes on."""
        lo = (utterance.written[-1].end if utterance.written else piece.start + LONG_S / 2) + 0.1
        at = self.cutter.pause_between(lo, piece.end - 0.3, SPLIT_PAUSE_S)
        back = 0.0
        if at is None and anyway:
            at, back = self.cutter.quietest_between(lo, piece.end - 0.3), OVERLAP_S
        part = None if at is None else self.cutter.split_at(at, back=back)
        return None if part is None else self._finish(part)

    # ---- lines ---------------------------------------------------------------------------
    def _whole(self, words: Sequence[Word], count: int, going_on: bool = False) -> int:
        """How many of `words` a line takes where `count` would end it inside words written
        as one (`groups`: "... ve ardından bin dokuz yüz elli" / "yedide yapılan" showed as
        1950 and "yedide", the owner's log, 2026-12-12): it ends before them, and they come
        whole with the next line; where they begin the line, it ends after them. `going_on`:
        `words` are what is clear of an utterance going on; a number they end with may go on
        in what comes, so no line ends with it either. One that would be nothing else takes
        all of the number that is clear (a line has to be ready when its time comes: the
        writer reads no more once it is sure of one)."""
        if self._groups is None or not 0 < count <= len(words):
            return count
        for first, end in self._groups([w.text for w in words], going_on):
            if first < count < end:
                return first if first > 0 else min(end, len(words))
        return count

    def _beside(self, line: Sequence[Word], text: str, start: float) -> float:
        """Where a line (its words, its `text`) of a model with word times starts: at `start`,
        FIRST_WORD_S before its first word; or, when the captions can show it with the line
        before, no sooner than that one's end, which is what they ask of a line they join
        (ui.captions_controller, 2.9.5: one that starts within 0.3 s of the end of the line
        before, said in 3.5 s at most, the two within their two rows, the one before not on
        screen yet). A line they then show alone comes up to FIRST_WORD_S after its word, so:
        - a line that begins a sentence starts there when they surely can: its first word
          comes JOIN_PAUSE_S at most after that line's last, it is said in JOIN_LONGEST_S at
          most, the lines shown as one stay within JOIN_FITS with it (`_block`), and the
          picture is JOIN_AHEAD_S or more from the first of them;
        - the rest of a sentence the line before was cut in starts there when they may: how
          much their rows hold is theirs to say, and so is whether the line before is on
          screen, until the picture got to it JOIN_LAG_S ago."""
        shown_from, characters = self._block
        previous_end = self._last[1]
        together = characters + 1 + len(text)
        left = self.time_left(shown_from + FIRST_WORD_S)
        follows = (
            line[0].start - previous_end <= JOIN_PAUSE_S
            and line[-1].end - max(start, previous_end) <= JOIN_LONGEST_S
        )
        surely = together <= JOIN_FITS and left > JOIN_AHEAD_S
        if follows and (surely or (self._cut and left > -JOIN_LAG_S)):
            self._block = (shown_from, together)
            return max(start, previous_end)
        self._block = (start, len(text))
        return start

    def _lines(self, everything: bool = False) -> list[tuple[str, float, float]]:
        """Lines out of the written words (they are written once their time has come, or the
        utterance ended: `everything`)."""
        out: list[tuple[str, float, float]] = []
        while self._pending:
            words = self._pending
            cut = line_end(words, True)
            if cut is None:
                break
            count = self._whole(words, cut + 1)
            line = words[:count]
            del words[:count]
            text = " ".join(w.text for w in line)
            if not words and everything and self._pending_final:
                if not ends_sentence(text):
                    text += "."  # a pause ended what was said: its line ends a sentence
            # The captions show a line from FIRST_WORD_S past its start: one that begins after
            # a pause starts that much before its first word; one that goes on from the line
            # before starts at its word, right after that line, so the captions may join them
            # (a short end, cut off on its own). Two lines never start or end alike (the
            # captions take a line with another's start or end for the same line again).
            first, previous_end = line[0].start, self._last[1]
            if self._decode_words is not None:
                # Native acoustic word onsets: always lead by FIRST_WORD_S so captions_controller
                # (which displays at cue.start + FIRST_WORD_S) lands right on the spoken word.
                start = max(first - FIRST_WORD_S, self._last[0] + 0.05)
                if self._fuller:
                    start = self._beside(line, text, start)
                end = max(line[-1].end, start + FIRST_WORD_S + 0.2, previous_end + 0.05)
            else:
                goes_on = first - previous_end <= JOIN_GAP_S
                start = max(first if goes_on else first - FIRST_WORD_S, previous_end)
                start = max(start, self._last[0] + 0.05)
                end = max(line[-1].end, start + 0.5, previous_end + 0.05)
            self._last = (start, end)
            self._cut = not ends_sentence(text)
            out.append((text, start, end))
        if not self._pending:
            self._pending_final = False
        return out
