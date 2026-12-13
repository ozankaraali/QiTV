"""Speech cut into pieces for the speech model (2.9, AI captions).

A voice detector (Silero, through sherpa-onnx's `VadModel.is_speech`) says per 32 ms window
whether someone speaks. A piece starts a little before the first speech, ends a little after
it once a pause of `END_PAUSE_S` follows, and is cut sooner once it reaches `max_s`: at the
longest pause between words (`WORD_PAUSE_S` at least) in its second half, else at its
quietest window. `max_s` follows the lead the captions have over the picture (the caller sets
it): a small lead right after a tune wants short pieces that are ready in time; a large one
gives the model more to hear at once, and more accuracy.

2.9.5: that detector says "speech" until half a second of silence has passed (sherpa-onnx's
hold), so the pauses between words and phrases never showed: a piece that reached its length
was cut at its quietest window, often inside a phrase, and a sentence's last words came alone
("ötesine geçiyor", the owner). A second detector without the hold (`is_voiced`) finds them:
the cut goes to the longest of them, and a piece past `EARLY_SHARE` of its length ends at the
first pause of `PHRASE_PAUSE_S` (where a phrase ends) instead of running on to be cut.

Each piece says how much of it was speech: a piece that was mostly not (music the detector
caught now and then) is where models write what nobody said. Times are seconds on the
time-shift timeline; samples are 16 kHz mono floats in an `array("f")`. Only the standard
library is used (no numpy in the captions runtime).

2026-11-07, for a model that reads an utterance again as it grows (services.captions.growing):
a cutter may run longer than these defaults and lead in from the first voiced window before the
held detector's first speech (`lookback`), its pieces carry their voiced windows, and the piece
going on can be read (`open_piece`) or ended at a pause (`split_at`, `pause_between`).

2026-12-11, the owner: "still some lines are skipping". The detector kept the level of the voice
it had heard: a quiet line after a loud one was no speech to it (`Detectors` has it start over
at each pause). And a voice too short for the held detector starts no piece: `Cutter.brief`
counts those, or, asked to (`short_voices`: "but we have one word sentences like peki, tamam"),
the cutter gives each as a piece of its own.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

RATE = 16_000
WINDOW = 512  # Silero's window at 16 kHz: 32 ms
# 2.9.3: pieces were cut too short, and the models wrote them worse than whole sentences
# (FLEURS, joined into a stream: ufakzeka-kulak's Turkish 15.5 % of words wrong in QiTV's
# pieces, 8.5 % in whole sentences; Parakeet's French 26.5 %, Qwen's Russian 37 %). A pause of
# 0.6 s ends a piece (sherpa-onnx's detector: 0.5 s; faster-whisper: 2 s), 0.3 s of sound
# before the speech and 0.25 s after it go with it (faster-whisper: 0.4 s), and a piece may
# be 10 s long when the lead allows: Turkish 8.5 %, French 10.2 %, Russian 14.5 %.
END_PAUSE_S = 0.6
WORD_PAUSE_S = 0.08
LEAD_IN_S = 0.3
TAIL_S = 0.25
MIN_PIECE_S = 0.4
MAX_PIECE_S = 10.0  # the longest a piece may ever be (the models' token caps follow its length)
MIN_MAX_S = 2.0
# 2.9.5, with `is_voiced`: past this share of its length a piece ends at a pause this long
EARLY_SHARE = 0.6
PHRASE_PAUSE_S = 0.3
BRIEF_WINDOWS = 3  # a voice of this many windows that no piece took in is counted (`brief`)
# ... or, from its first voiced window to its last no longer than this, a piece of its own
# (`Cutter.short_voices`); a line whose voice is this short is read as services.captions.growing
# reads short lines
SHORT_VOICE_S = 1.5
# 2026-12-11: a voice the detector without the hold has followed for this many windows in a row
# (0.64 s) is speech, whether the held one said so or not, until SUSTAINED_HOLD windows (half a
# second, the held detector's own hold) have passed without it (`Detectors`)
SUSTAINED_WINDOWS = 20
SUSTAINED_HOLD = 16
# 2026-12-12: once the detectors let go of a voice, sound that stays loud is still taken for
# speech this long (`Detectors`: a voice under a trailer's music): within BRIDGE_DROP_DB of the
# level the voice had; QUIET_WINDOWS in a row under it are a pause, which ends it at once
BRIDGE_S = 3.0
BRIDGE_DROP_DB = 15.0
QUIET_WINDOWS = 19  # END_PAUSE_S
_BRIDGE_WINDOWS = round(BRIDGE_S * RATE / WINDOW)
_BRIDGE_SHARE = 10.0 ** (-BRIDGE_DROP_DB / 10.0)  # of the voice's power
_BRIDGE_MIN_POWER = 1e-7  # (-70 dB of full scale: under it nothing is loud)
_LEVEL_STEP = 0.05  # the voice's level follows its last second or so


class Detectors:
    """The voice detector twice (sherpa-onnx's `VadModel`): with its hold (`is_speech`) and
    without (`is_voiced`), each window given to both, in that order.

    Silero remembers how loud the voice it heard was. Measured 2026-12-11 (a Turkish voice, the
    same four lines after one loud line): at a tenth of its level the held detector heard 3 of
    them, at 0.07 one, at 0.04 none, whether they came 0.8 s or 10 s after it (30 s of silence
    brought them back); the same lines alone, or after the detector was reset: all four, at
    each level. A known script of 40 lines lost its six quiet ones that way. So once the held
    detector lets go (no speech after speech: half a second of silence has passed, and neither
    holds anything), both start over (`reset`): what comes next is heard as a run's first words
    are.

    And the held detector says speech only after a quarter second with no window under its
    threshold: a quiet answer of 1.25 s, half a second after a loud line, never was speech to
    it while the one without the hold followed it all the way (it starts after three windows
    and keeps on a little under the threshold). So a voice that one has followed for
    SUSTAINED_WINDOWS in a row is speech as well, and stays so over the pauses between words
    (SUSTAINED_HOLD). Voices it followed that the held one never took for speech, the same
    day: the quiet answer 39 windows, words said alone 3 to 15, sound effects (8 minutes) 14 at
    most, instrument loops (68 minutes) 20 or more four times.

    With both, through the Turkish model: the script's lines shown 38 of 40 (33 before), quiet
    answers right after loud lines 5 of 6 (2), words said alone as before (a quarter of them:
    too short for either rule; `Cutter.short_voices` and services.captions.growing's short
    lines are for those). Nobody speaking: 68 minutes of instrument loops gave 92 pieces to
    read (71) and no word either way; 8 minutes of alert sounds one after another 19 pieces
    (12) and two one-word lines (one).

    `bridge` (2026-12-12, the owner: a trailer's line, "… kanının döküldüğü yerde", never
    showed): under loud music the detector lets go of a voice in the middle of a sentence. On
    that scene it heard nothing for 2.2 s while the sound stayed within 3 dB (the words went
    on under the music), and the sentence's second half began a new utterance with no first
    half. So once they let go, sound that stays loud is still speech: within BRIDGE_DROP_DB
    of the level the voice had, for at most BRIDGE_S; QUIET_WINDOWS in a row under that are a
    pause, which ends it at once, and what follows needs a voice of its own. Measured with it
    through the Turkish model: the scene's line is written; six recordings (2,872 words by a
    referee) 26.6 % of words wrong (26.8 % without: 131 words missing for 151, 294 extra for
    286), 7 % more sound read; 20 minutes of instrument loops with nobody speaking: no line
    either way (70 s read for 65 s). Opening the detector instead (its threshold at 0.2 for
    0.5) wrote the line too, but read a quarter more sound for 27.2 %; at 0.1, 29.2 %."""

    def __init__(self, held: Any, voiced: Any, bridge: bool = False) -> None:
        self._held = held
        self._voiced = voiced
        self._spoke = False
        self.forgot = 0  # how often they started over
        self._heard: Optional[bool] = None  # the voiced answer for the window `is_speech` had
        self._run = 0  # voiced windows in a row
        self._quiet = 0  # windows since the last voiced one
        self._sustained = False
        self.bridge = bridge
        self.bridged = 0  # windows taken for speech because the sound stayed loud
        self._level: Optional[float] = None  # the power of the voice they follow or followed
        self._since = 0  # windows since they last heard it
        self._low = 0  # ... and how many in a row were quiet

    def is_speech(self, window: array) -> bool:
        speech = bool(self._held.is_speech(window))
        if self._spoke and not speech:
            self._held.reset()
            self._voiced.reset()
            self.forgot += 1
        self._spoke = speech
        self._heard = self._hear(window)
        heard = speech or self._sustained
        if not self.bridge or (not heard and self._level is None):
            return heard
        power = float(sum(x * x for x in window)) / max(1, len(window))
        if heard:
            level = self._level
            self._level = power if level is None else level + _LEVEL_STEP * (power - level)
            self._since = self._low = 0
            return True
        assert self._level is not None
        self._since += 1
        loud = bool(power >= max(self._level * _BRIDGE_SHARE, _BRIDGE_MIN_POWER))
        self._low = 0 if loud else self._low + 1
        if self._since > _BRIDGE_WINDOWS or self._low >= QUIET_WINDOWS:
            self._level = None  # it is over: what comes next needs a voice of its own
            return False
        if loud:
            self.bridged += 1
        return loud

    def is_voiced(self, window: array) -> bool:
        """The detector without the hold, for the window `is_speech` was just asked about (each
        hears a window once); asked alone, it hears the window now."""
        heard, self._heard = self._heard, None
        return self._hear(window) if heard is None else heard

    def _hear(self, window: array) -> bool:
        voiced = bool(self._voiced.is_speech(window))
        if voiced:
            self._run, self._quiet = self._run + 1, 0
            self._sustained = self._sustained or self._run >= SUSTAINED_WINDOWS
        else:
            self._run, self._quiet = 0, self._quiet + 1
            self._sustained = self._sustained and self._quiet < SUSTAINED_HOLD
        return voiced


@dataclass
class Piece:
    start: float
    end: float
    samples: array
    speech_share: float
    split: bool = False  # 2.9.4: cut mid-speech (it reached its length), not at a pause
    voiced: list[bool] = field(default_factory=list)  # per window, the detector without its hold
    overlap: float = 0.0  # seconds of its end the next piece reads again (cut with no pause)


class Cutter:
    """Push placed sound in order (`push`); take the pieces it gives back."""

    def __init__(
        self,
        is_speech: Callable[[array], bool],
        is_voiced: Optional[Callable[[array], bool]] = None,
        *,
        lead_in: float = LEAD_IN_S,
        longest: float = MAX_PIECE_S,
        lookback: float = 0.0,
        short_voices: bool = False,
    ) -> None:
        self._is_speech = is_speech
        self._is_voiced = is_voiced  # the detector without its hold (2.9.5)
        self._lead_in = _windows(lead_in)
        # a piece leads in from the first voiced window this long before the held detector's
        # first speech window, when there is one (it says speech late; 2026-11-07)
        self._lookback = _windows(lookback) if lookback > 0 else 0
        self.longest = longest
        self.max_s = longest
        # 2026-12-11: voices the held detector never took for speech (it wants a quarter second
        # of it without a gap: "Dur!", "Yok.", "Ne?" said alone), BRIEF_WINDOWS long at least,
        # that no piece took in. `short_voices`: one no longer than SHORT_VOICE_S is a piece of
        # its own once END_PAUSE_S has passed after it (its speech share: of its voiced
        # windows). The others are not read: `brief` counts them for the run's log.
        self.short_voices = short_voices
        self.brief = 0
        self.reset()

    def reset(self) -> None:
        self._buf = array("f")
        self._buf_start: Optional[float] = None  # the timeline second of _buf[0]
        self._flags: list[bool] = []  # per window of _buf, from its start
        self._voiced: list[bool] = []  # the same without the detector's hold
        self._loud: list[float] = []
        self._piece: Optional[int] = None  # the window the open piece starts at
        self._last_speech = -1
        self._pause = 0
        self._last_voiced = -1
        self._quiet = 0  # windows since the last voiced one
        self._floor = 0  # the earliest window the next piece may start at (the last one's end)
        self._await_voice = False  # ended at a phrase's pause: the next starts with a voice
        self._voice = 0  # voiced windows since the last piece that none has taken in yet
        self._voice_from = 0  # ... and the first of them

    def set_max(self, seconds: float) -> None:
        self.max_s = min(self.longest, max(MIN_MAX_S, seconds))

    # ---- in --------------------------------------------------------------------------
    def push(self, start: float, samples: array) -> list[Piece]:
        out: list[Piece] = []
        if self._buf_start is not None:
            expected = self._buf_start + len(self._buf) / RATE
            if abs(start - expected) > 0.05:  # a gap or an overlap: a new run of sound
                out += self.flush()
        if self._buf_start is None:
            self._buf_start = start
        self._buf.extend(samples)
        while (len(self._flags) + 1) * WINDOW <= len(self._buf):
            i = len(self._flags)
            window = self._buf[i * WINDOW : (i + 1) * WINDOW]
            flag = bool(self._is_speech(window))
            self._flags.append(flag)
            self._voiced.append(flag if self._is_voiced is None else bool(self._is_voiced(window)))
            self._loud.append(sum(v * v for v in window[::8]) / (WINDOW // 8))
            piece = self._step(i)
            if piece is not None:
                out.append(piece)
        self._trim()
        return out

    def flush(self) -> list[Piece]:
        """The open piece, if long enough, and a fresh start."""
        out: list[Piece] = []
        if self._piece is not None and self._last_speech >= self._piece:
            piece = self._cut(self._piece, self._last_speech + 1 + _windows(TAIL_S))
            if piece is not None:
                out.append(piece)
        self.reset()
        return out

    # ---- the state machine, per window -------------------------------------------------
    def _step(self, i: int) -> Optional[Piece]:
        speech, voiced = self._flags[i], self._voiced[i]
        if voiced:
            self._last_voiced, self._quiet = i, 0
        else:
            self._quiet += 1
        if self._piece is None:
            if not speech:
                self._await_voice = False  # a real pause: the next starts as any
                return self._unheard(i, voiced)
            if voiced or not self._await_voice:
                self._await_voice = False
                self._voice = 0  # (the piece leads in from it)
                onset = i
                for j in range(max(self._floor, i - self._lookback), i):
                    if self._voiced[j]:
                        onset = j
                        break
                self._piece = max(self._floor, onset - self._lead_in)
                self._last_speech = i
                self._pause = 0
            return None
        if speech:
            self._last_speech = i
            self._pause = 0
        else:
            self._pause += 1
            if self._pause >= _windows(END_PAUSE_S):
                start = self._piece
                self._piece = None
                return self._end(start, self._last_speech + 1 + _windows(TAIL_S))
        length = i + 1 - self._piece
        if (
            self._is_voiced is not None
            and self._last_voiced >= self._piece
            and self._quiet >= _windows(PHRASE_PAUSE_S)
            and length >= EARLY_SHARE * _windows(self.max_s)
        ):
            # A phrase's pause, most of the length gone: it ends here, not cut later.
            start = self._piece
            self._piece = None
            self._await_voice = True  # (the held detector still says speech)
            return self._end(start, self._last_voiced + 1 + _windows(TAIL_S))
        if length >= _windows(self.max_s):
            start = self._piece
            at = self._cut_point(start, i + 1)
            self._piece = self._floor = at
            return self._cut(start, at, split=True)
        return None

    def _unheard(self, i: int, voiced: bool) -> Optional[Piece]:
        """No piece going on, and no speech at window `i`. The voice heard meanwhile, once a
        pause has ended it and no piece came of it: a short one is a piece of its own when
        asked for (`short_voices`), any other is counted (`brief`)."""
        if voiced:
            if not self._voice:
                self._voice_from = i
            self._voice += 1
            return None
        if not self._voice or self._quiet < _windows(END_PAUSE_S):
            return None
        count, self._voice = self._voice, 0
        if count < BRIEF_WINDOWS:
            return None
        first, end = self._voice_from, self._last_voiced + 1
        if self.short_voices and end - first <= _windows(SHORT_VOICE_S):
            start = max(self._floor, first - self._lead_in)
            piece = self._cut(start, end + _windows(TAIL_S), by_voice=True)
            if piece is not None:
                self._floor = min(end + _windows(TAIL_S), len(self._flags))
                return piece
        self.brief += 1
        return None

    def _end(self, start: int, end: int) -> Optional[Piece]:
        """The piece from `start` ends at a pause, at `end` (the next starts after it)."""
        self._floor = min(end, len(self._flags))
        return self._cut(start, end)

    def _cut_point(self, start: int, end: int) -> int:
        """Where to cut a piece that reached its length: the longest pause between words in
        its second half (the later of two as long), else its quietest window there."""
        return self._pause_in(start + (end - start) // 2, end)

    def _pause_in(self, lo: int, end: int) -> int:
        """The window after the longest pause between words in [lo, end), else after the
        quietest window there."""
        at = self._longest_pause(lo, end)
        if at is not None:
            return at
        quietest = min(range(lo, end), key=lambda i: self._loud[i])
        return quietest + 1

    def _longest_pause(
        self, lo: int, end: int, shortest: float = WORD_PAUSE_S, latest: bool = False
    ) -> Optional[int]:
        """The window after the middle of the longest pause between words in [lo, end) (the
        later of two as long; `latest`: the last one) at least `shortest` long, None when there
        is none."""
        run, best, longest = 0, None, 0
        for i in range(lo, end):
            if not self._voiced[i]:
                run += 1
                if run >= _windows(shortest) and (latest or run >= longest):
                    best, longest = i - run // 2, run  # inside the pause
            else:
                run = 0
        return None if best is None else best + 1

    def _cut(
        self, start: int, end: int, *, split: bool = False, by_voice: bool = False
    ) -> Optional[Piece]:
        end = min(end, len(self._flags))
        if end - start < _windows(MIN_PIECE_S) or self._buf_start is None:
            return None
        samples = self._buf[start * WINDOW : end * WINDOW]
        # (`by_voice`: a voice the held detector never took for speech)
        speech = sum((self._voiced if by_voice else self._flags)[start:end])
        return Piece(
            start=self._buf_start + start * WINDOW / RATE,
            end=self._buf_start + end * WINDOW / RATE,
            samples=samples,
            speech_share=speech / max(1, end - start),
            split=split,
            voiced=self._voiced[start:end],
        )

    # ---- the piece going on (services.captions.growing) --------------------------------
    def open_piece(self) -> Optional[Piece]:
        """The piece going on, as heard so far (it has not ended), or None."""
        if self._piece is None or self._buf_start is None:
            return None
        start, end = self._piece, len(self._flags)
        if end <= start:
            return None
        return Piece(
            start=self._buf_start + start * WINDOW / RATE,
            end=self._buf_start + end * WINDOW / RATE,
            samples=self._buf[start * WINDOW : end * WINDOW],
            speech_share=sum(self._flags[start:end]) / (end - start),
            split=True,
            voiced=self._voiced[start:end],
        )

    def pause_between(
        self, lo: float, hi: float, shortest: float = WORD_PAUSE_S, latest: bool = False
    ) -> Optional[float]:
        """The timeline second inside the longest pause between words (`latest`: the last one)
        at least `shortest` long, of the piece going on from `lo` to `hi`; None when none."""
        first, last = self._span(lo, hi)
        at = self._longest_pause(first, last, shortest, latest) if last > first else None
        return None if at is None or self._buf_start is None else self._at(at)

    def quietest_between(self, lo: float, hi: float) -> Optional[float]:
        """The timeline second after the quietest window of the piece going on from `lo` to
        `hi`; None when there is no window there."""
        first, last = self._span(lo, hi)
        if last <= first:
            return None
        return self._at(min(range(first, last), key=lambda i: self._loud[i]) + 1)

    def split_at(self, at: float, back: float = 0.0) -> Optional[Piece]:
        """The piece going on ends at timeline second `at`, as a split; the next starts `back`
        seconds before that (it reads that much of this one again: a word cut in two, or left
        to it, comes whole there)."""
        if self._piece is None or self._buf_start is None:
            return None
        start = self._piece
        cut = round((at - self._buf_start) * RATE / WINDOW)
        if not start < cut <= len(self._flags):
            return None
        overlap = min(_windows(back), cut - start - 1) if back > 0 else 0
        self._piece = self._floor = cut - overlap
        piece = self._cut(start, cut, split=True)
        if piece is not None:
            piece.overlap = overlap * WINDOW / RATE
        return piece

    def _span(self, lo: float, hi: float) -> tuple[int, int]:
        """The windows of the piece going on from timeline second `lo` to `hi`."""
        if self._piece is None or self._buf_start is None:
            return 0, 0
        first = max(self._piece + 1, round((lo - self._buf_start) * RATE / WINDOW))
        last = min(len(self._flags), round((hi - self._buf_start) * RATE / WINDOW))
        return first, last

    def _at(self, window: int) -> float:
        assert self._buf_start is not None
        return self._buf_start + window * WINDOW / RATE

    def _trim(self) -> None:
        """Forget what no piece can still need."""
        keep = self._piece if self._piece is not None else len(self._flags) - self._lead_in
        if self._piece is None and self.short_voices:
            # (a short voice that has not ended yet, and the pause that ends it)
            keep -= _windows(SHORT_VOICE_S) + _windows(END_PAUSE_S)
        keep = max(0, min(keep, len(self._flags)))
        if keep < _windows(10.0) or self._buf_start is None:
            return  # trim in steps, not per window
        del self._buf[: keep * WINDOW]
        del self._flags[:keep]
        del self._voiced[:keep]
        del self._loud[:keep]
        self._buf_start += keep * WINDOW / RATE
        if self._piece is not None:
            self._piece -= keep
        self._last_speech -= keep
        self._last_voiced -= keep
        self._voice_from -= keep
        self._floor = max(0, self._floor - keep)


def _windows(seconds: float) -> int:
    return max(1, round(seconds * RATE / WINDOW))
