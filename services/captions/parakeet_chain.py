"""The Turkish Parakeet read by QiTV's own chain of ONNX graphs, its attention decoder writing
the words (services.captions; optional: without the decoder's files the model reads through
sherpa-onnx as before).

2.17.10, the owner: "I dont want rules, i want generalization, to develop an ai model that
covers correct turkish words." The transducer writes with a small memory of what it wrote (one
LSTM layer over 2,048 pieces) and no grammar, so now and then a word nobody has, or a "mi" or
"de" on the wrong side of a space. A second writer was trained on the same model's encoder,
which stays as it is: a Transformer decoder (6 layers of 768, 66 M weights) that attends to the
encoder's frames and writes in 10,623 Turkish and English pieces. On the test sets it writes
fewer words wrong than the transducer on every Turkish one (TV drama 10.2 % against 11.75 %,
parliament 5.5 % against 6.9 %, read sentences 5.1 % against 6.0 %) and about half as many
words that are not Turkish words. It has no times for its words; the transducer has.

So with the decoder's files here (`folder_for`), a stretch of sound is read like this (`Chain`):

    features.onnx        the sound as 128 mel bands a 10 ms, as the model was trained on them
    encoder.int8.onnx    the model's own encoder, once: a frame of 1,024 numbers per 80 ms
    decoder + joiner     the model's own transducer, greedy, written out here: its pieces and
                         the frame each was written at (the words' times)
    frames + step        the attention decoder: the frames once, then a piece at a time

and the decoder's words take the transducer's places (`rewritten`): the two are matched word by
word, a word that differs gets the time of the word it stands for. The decoder is free to write
anything, and on TV it does at times: in 41 minutes of recordings it went round in a loop once
("ileri gidiyorsun abla bak ileri gidiyorsun abla bak", 28 words nobody said after the ones
that were). The transducer cannot: each of its pieces is tied to a frame. So the decoder
respells what the transducer heard and no more: a stretch where the two differ is the decoder's
when it is short (STRETCH of the transducer's words) and of about as many words (UNEVEN); a
longer or more uneven one stays the transducer's, and a reading in which the decoder goes round
(`loops`) and the transducer does not is left as it was heard. On the seven test lists together
that rule writes 9.71 % of the words wrong and 612 words that are no Turkish words (the
decoder as it wrote 9.84 % and 607, the transducer 10.91 % and 920), and it is better than
either alone where clips are long (FLEURS 6.9 %, the decoder 7.5 %, the transducer 8.2 %).
Measured and left out: asking that the two share most of their letters in a stretch (a little
worse on six lists of seven); leaving a whole reading to the transducer where the two disagree
on most of it (9.73 % and 627 on the lists, no better on TV, and in a song the owner watched it
left out words the decoder had right); taking the decoder's longer stretches where it has more
words than the transducer, for the words the transducer drops under music (more words nobody
said on TV than words got back: 26.0 % against 25.7 %). sherpa-onnx is not asked: it gives no
frames, and a second encoder beside its own would cost the memory and the time twice.

In the caption process itself (six TV recordings, 41 minutes, Whisper large-v3 as the referee)
the gain is smaller than on the test lists: 25.8 % of the referee's words differ with the
decoder, 26.2 % with the chain's transducer alone, 26.5 % through sherpa-onnx (and 30.9 % with
2.16.7's Moonshine and its language model). In real time (three of them, 6 s segments) the
median line came within 0.05 s of when it did before and the process took no more processor
time (0.18-0.22 CPU-seconds per second of sound, before 0.19-0.23).

The owner then listened to the 200 stretches of those recordings where this and 2.16.7 wrote
different words, not told which was which (scripts/captions_marks.py): this was right in 64,
2.16.7 in 37, both in 4, neither in 85. Of the 520 words they typed as really said there, this
has 57 %, 2.16.7 47 %, the released transducer without the decoder 56 %, and Whisper, the
referee of the figures above, 58 %: on the hardest stretches the referee is no better than
what it judges, and the decoder's own part of the gain is small.

The decoder reads one encoder only, the one it was trained on (`attention.json` names it by size
and sha256): beside another, the model reads as before.

No numpy here: ONNX Runtime's C API (services.captions.onnx_c) on the library sherpa-onnx
carries; a graph's output goes into the next graph as it is. Measured on an Apple M3 Pro, 1,497
read sentences (73 minutes): the encoder 0.073 CPU-seconds per second of sound, the transducer
0.003, the decoder 0.013.
"""

from __future__ import annotations

from array import array
import ctypes
from dataclasses import dataclass
from difflib import SequenceMatcher
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, Optional, Sequence

from services.captions.known_words import fold
from services.captions.streaming import Word

logger = logging.getLogger(__name__)

FOLDER = "attention"  # in the Turkish model's folder
MANIFEST = "attention.json"
PIECES = "pieces.txt"  # the decoder's pieces, one a line, by id
VERSION = 1
SWITCH = "QITV_TURKISH_DECODER"  # off, 0, no, false: the transducer writes alone, as before
FOLDER_ENV = "QITV_TURKISH_DECODER_DIR"  # a developer's: the decoder's files elsewhere

RATE = 16000
FRAME_S = 0.08
DURATIONS = (0, 1, 2, 3, 4)  # the frames a TDT step moves on, as the model was trained
MOST_AT_A_FRAME = 10  # pieces written at one frame before the reading moves on
SHORTEST = RATE // 10  # less sound than this is not read
WORD_MARK = "▁"  # SentencePiece's: a piece that starts a word
# The decoder writes until it writes its end piece: at most this many pieces a second of sound
# and this many more, or twice the transducer's count and this many more, or its last place.
PIECES_A_SECOND = 8
PIECES_MORE = 16
LAST_PLACE = 447
# `rewritten`: a stretch where the two differ is the decoder's when it has at most STRETCH of the
# transducer's words and the two differ by at most UNEVEN words there
STRETCH = 3
UNEVEN = 1
LOOP = 6  # a run of 2 to this many words written again right after itself: the decoder loops
INSERT_S = 0.4  # a word the transducer has none for takes at most this long of a pause
_INTERRUPTED = re.compile(r"\s*--\s*")


def switched_off() -> bool:
    return os.environ.get(SWITCH, "").strip().lower() in ("off", "0", "no", "false")


def folder_for(turkish: Path) -> Optional[Path]:
    """Where the attention decoder of the Turkish model in `turkish` is: its folder there, when
    its manifest is, else None (and None when it is switched off)."""
    if switched_off():
        return None
    elsewhere = os.environ.get(FOLDER_ENV, "").strip()
    folder = Path(elsewhere) if elsewhere else Path(turkish) / FOLDER
    return folder if (folder / MANIFEST).is_file() else None


@dataclass(frozen=True)
class Manifest:
    """attention.json: the decoder's files and the encoder it reads."""

    encoder_size: int
    encoder_sha256: str
    features: str
    frames: str
    step: str
    start: int
    end: int

    @staticmethod
    def read(folder: Path) -> Manifest:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != VERSION:
            raise ValueError("not an attention decoder this QiTV reads")
        names = [data.get(key) for key in ("features", "frames", "step")]
        if not all(isinstance(name, str) and name and Path(name).name == name for name in names):
            raise ValueError("the attention decoder's manifest names no files")
        return Manifest(
            int(data["encoder_size"]),
            str(data["encoder_sha256"]),
            str(names[0]),
            str(names[1]),
            str(names[2]),
            int(data.get("start", 1)),
            int(data.get("end", 2)),
        )

    def reads(self, encoder: Path) -> bool:
        """`encoder` is the file the decoder was trained on: of its size, and when it is one
        of the Hub's newer files (kept in hub/<its sha256's first 16>/), of its sha256."""
        try:
            if encoder.stat().st_size != self.encoder_size:
                return False
        except OSError:
            return False
        if encoder.parent.parent.name == "hub":
            return encoder.parent.name == self.encoder_sha256[:16]
        return True


@dataclass
class Reading:
    """A stretch of sound as read: the transducer's pieces as sherpa-onnx gives them (each
    with the second it was written at and how long it stands for) and its text, and what the
    attention decoder wrote of the same sound ("" when it wrote nothing, or was not asked)."""

    tokens: list[str]
    timestamps: list[float]
    durations: list[float]
    text: str = ""
    written: str = ""


def text_of(pieces: Sequence[str], ids: Sequence[int], specials: int = 3) -> str:
    """The text of the pieces `ids` name (SentencePiece's own decoding: joined, each word
    mark a space), the ids up to `specials` (padding, start, end, unknown) left out."""
    joined = "".join(pieces[i] for i in ids if specials < i < len(pieces))
    return " ".join(joined.replace(WORD_MARK, " ").split())


def _spread(texts: Sequence[str], lo: float, hi: float, first: int, last: int) -> list[Word]:
    """`texts` over the time from `lo` to `hi`, each by its letters."""
    letters = [max(1, len(fold(text))) for text in texts]
    total, done, placed = sum(letters), 0, []
    for text, weight in zip(texts, letters):
        start = lo + (hi - lo) * done / total
        done += weight
        placed.append(Word(text, first, last, start, lo + (hi - lo) * done / total))
    return placed


def loops(words: Sequence[str]) -> bool:
    """`words` go round: one three times running, or a run of 2 to LOOP of them again right
    after itself."""
    count = len(words)
    for i in range(count - 2):
        if words[i] and words[i] == words[i + 1] == words[i + 2]:
            return True
    for size in range(2, LOOP + 1):
        for i in range(count - 2 * size + 1):
            if words[i : i + size] == words[i + size : i + 2 * size]:
                return True
    return False


def rewritten(heard: list[Word], written: Sequence[str]) -> Optional[list[Word]]:
    """`heard` (the transducer's words of a stretch of sound, with their times) as the
    attention decoder wrote that sound (`written`, its words): the decoder's words, each at
    the time of the word it stands for. The two are matched word by word (folded: no capitals,
    no marks). A word both have keeps its time and is written the decoder's way; where they
    differ, the decoder's words share the time of the transducer's there (one for one, else by
    their letters); a word only the transducer has
    goes; a word only the decoder has takes the pause it falls in, up to INSERT_S, or shares
    the time of the word before it (after it, at the start). A stretch where they differ by
    more than the decoder may respell (`_respelt`) stays the transducer's. None when the
    decoder goes round in a loop the transducer has not (`loops`): the caller keeps what it
    has."""
    written = [text for text in written if text]
    if not heard or not written:
        return None
    a = [fold(word.text) for word in heard]
    b = [fold(text) for text in written]
    if loops(b) and not loops(a):
        return None
    out: list[Word] = []
    carried: list[str] = []  # words before the first one placed: they share the next one's time
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        old, new = heard[i1:i2], list(written[j1:j2])
        if tag != "equal" and not _respelt(old, new):
            out += old  # (words carried to here wait for the next stretch, or go with the reading)
            continue
        if not old:
            # words the transducer has none for, between heard[i1 - 1] and heard[i1]
            if not out:
                carried += new
                continue
            lo = out[-1].end
            hi = heard[i1].start if i1 < len(heard) else lo
            room = min(hi - lo, INSERT_S * len(new))
            if room >= FRAME_S * len(new):
                out += _spread(new, lo, lo + room, out[-1].last, out[-1].last)
            else:
                last = out.pop()
                out += _spread([last.text] + new, last.start, last.end, last.first, last.last)
            continue
        if carried and new:
            if len(old) == len(new):  # one for one: the first shares its time with them
                first = old[0]
                out += _spread(carried + new[:1], first.start, first.end, first.first, first.last)
                old, new = old[1:], new[1:]
            else:
                new = carried + new
            carried = []
        if not new:
            continue  # words the decoder did not write
        if len(old) == len(new):
            out += [Word(text, w.first, w.last, w.start, w.end) for w, text in zip(old, new)]
        else:
            out += _spread(new, old[0].start, old[-1].end, old[0].first, old[-1].last)
    if carried:  # (nothing of `heard` came after them)
        return None
    return out


def _respelt(old: Sequence[Any], new: Sequence[Any]) -> bool:
    """A stretch where the two readings differ (`old`: the transducer's words there, `new`: the
    decoder's) is one the decoder may write: short, and of about as many words."""
    return len(old) <= STRETCH and abs(len(old) - len(new)) <= UNEVEN


def interruptions(text: str) -> str:
    """The decoder's text with a speaker's break ("--") as the captions write it: a dash on
    the word before it (services.captions.parakeet_reading does the same to the transducer's)."""
    return _INTERRUPTED.sub("— ", text).strip()


class _Held:
    """ONNX Runtime values to release when a reading is done, whatever happens."""

    def __init__(self) -> None:
        self._values: list[Any] = []

    def __call__(self, value: Any) -> Any:
        self._values.append(value)
        return value

    def all(self, values: Sequence[Any]) -> Sequence[Any]:
        self._values.extend(values)
        return values

    def __enter__(self) -> _Held:
        return self

    def __exit__(self, *_exc: object) -> None:
        for value in reversed(self._values):
            value.release()
        self._values.clear()


class Chain:
    """The Turkish model's graphs and its attention decoder's, loaded; `read` reads a stretch
    of sound through them (one reading at a time: a lock). Raises (ValueError, OSError, the
    binding's OrtError) when a file is missing, is not what it should be, or the decoder was
    trained on another encoder."""

    def __init__(
        self,
        folder: Path,
        *,
        encoder: Path,
        predictor: Path,
        joiner: Path,
        tokens: Path,
        threads: int = 2,
        library: Optional[str] = None,
    ) -> None:
        from services.captions import onnx_c

        manifest = Manifest.read(folder)
        if not manifest.reads(Path(encoder)):
            raise ValueError("the attention decoder was trained on another encoder")
        with open(tokens, encoding="utf-8") as lines:
            self._tokens = [line.rstrip("\n").rsplit(" ", 1)[0] for line in lines if line.strip()]
        with open(folder / PIECES, encoding="utf-8") as lines:
            self._pieces = [line.rstrip("\n") for line in lines]
        self._blank = len(self._tokens) - 1  # NeMo's: the last
        self._start, self._end = manifest.start, manifest.end
        self._onnx = onnx_c
        api = self._api = onnx_c.Api(onnx_c.find_library(library))
        session = onnx_c.Session
        # A graph's second thread does not spin while it waits for work: spinning, it took as
        # much processor time again as the decoder's steps (which run on one thread) between
        # two encoder runs (80 sentences: 0.079 CPU-seconds per second of sound with, 0.075
        # without; sherpa-onnx on the same 0.073).
        calm = {"session.intra_op.allow_spinning": "0"}
        self._features = session(api, folder / manifest.features, 1)
        self._encoder = session(api, encoder, threads, config=calm)
        self._predictor = session(api, predictor, 1)
        self._joiner = session(api, joiner, 1)
        self._frames = session(api, folder / manifest.frames, threads, config=calm)
        self._step = session(api, folder / manifest.step, 1)
        self._expect(self._features, ["samples"], 2)
        self._expect(self._encoder, ["audio_signal", "length"], 2)
        self._expect(self._predictor, ["targets", "target_length", None, None], 4)
        self._expect(self._joiner, ["encoder_outputs", "decoder_outputs"], 1)
        self._expect(self._frames, ["encoded"], 2)
        self._expect(self._step, ["token", "at", "own_k", "own_v", "mem_k", "mem_v"], 4)
        self._encoded = self._encoder.select(self._encoder.outputs[:1])
        outputs = self._predictor.outputs
        self._predicted = self._predictor.select([outputs[0], outputs[2], outputs[3]])
        self._stepped = self._step.select(["best", "new_own_k", "new_own_v"])
        (_, width, _), _ = self._joiner.input_shape(0)
        own, _ = self._step.input_shape(2)
        state, _ = self._predictor.input_shape(2)
        if (
            width <= 0
            or own[0] <= 0
            or own[1] <= 0
            or own[3] <= 0
            or state[0] <= 0
            or state[2] <= 0
        ):
            raise ValueError("the Turkish model's graphs give no sizes")
        # tensors over buffers of this object's own, written before each run
        self._frame = array("f", bytes(4 * width))
        self._frame_value = api.tensor(self._frame, (1, width, 1), onnx_c.FLOAT)
        self._target = array("i", [0])
        self._target_value = api.tensor(self._target, (1, 1), onnx_c.INT32)
        self._one = api.tensor(array("i", [1]), (1,), onnx_c.INT32)
        zeros = (state[0], 1, state[2])
        self._zeros = [
            api.tensor(array("f", bytes(4 * state[0] * state[2])), zeros, onnx_c.FLOAT)
            for _ in range(2)
        ]
        self._at = array("q", [0])
        self._at_value = api.tensor(self._at, (1,), onnx_c.INT64)
        self._first = api.tensor(array("q", [self._start]), (1,), onnx_c.INT64)
        self._none_yet = (own[0], own[1], 0, own[3])
        self._lock = threading.Lock()
        self.name = folder.name

    @staticmethod
    def _expect(session: Any, inputs: Sequence[Optional[str]], outputs: int) -> None:
        names = list(session.inputs)
        fits = len(names) == len(inputs) and all(
            want is None or want == name for want, name in zip(inputs, names)
        )
        if not fits or len(session.outputs) != outputs:
            raise ValueError(f"not the graph it should be: {names} -> {list(session.outputs)}")

    def warm(self) -> None:
        """A first reading, the decoder's graphs too (silence gives it nothing to write)."""
        self.read(array("f", bytes(4 * RATE)), warm=True)

    def read(self, samples: array, *, write: bool = True, warm: bool = False) -> Reading:
        """`samples` (16 kHz mono floats) as the transducer reads them and, with `write` and
        when the transducer wrote something, as the attention decoder writes them."""
        if len(samples) < SHORTEST:
            return Reading([], [], [])
        sound = array("f", samples)  # this reading's own: a tensor lies over it meanwhile
        with self._lock, _Held() as held:
            onnx, api = self._onnx, self._api
            given = held(api.tensor(sound, (1, len(sound)), onnx.FLOAT))
            features, length = held.all(self._features.run([given]))
            (encoded,) = held.all(self._encoder.run([features, length], self._encoded))
            ids, at, moved = self._heard(encoded)
            tokens = [self._tokens[i] for i in ids]
            reading = Reading(
                tokens,
                [frame * FRAME_S for frame in at],
                [frames * FRAME_S for frames in moved],
                " ".join("".join(tokens).replace(WORD_MARK, " ").split()),
            )
            if warm or (write and ids):
                seconds = len(sound) / RATE
                most = min(
                    LAST_PLACE,
                    int(seconds * PIECES_A_SECOND) + PIECES_MORE,
                    2 * len(ids) + PIECES_MORE,
                )
                pieces = self._written(encoded, 2 if warm else most)
                if pieces is not None and not warm:
                    reading.written = interruptions(text_of(self._pieces, pieces))
            return reading

    def _heard(self, encoded: Any) -> tuple[list[int], list[int], list[int]]:
        """The transducer's greedy reading of the encoder's frames ([1, width, frames]): each
        piece, the frame it was written at, and how many frames the model moved on with it
        (NeMo's TDT greedy decoding, as sherpa-onnx does it)."""
        _, width, total = encoded.shape
        flat = encoded.floats()
        blank, vocabulary = self._blank, self._blank + 1
        frame, frame_value = self._frame, self._frame_value
        joiner, predictor, chosen = self._joiner, self._predictor, self._predicted
        target, inputs = self._target, [self._target_value, self._one, *self._zeros]
        ids: list[int] = []
        at: list[int] = []
        moved: list[int] = []
        target[0] = blank
        said, h, c = predictor.run(inputs, chosen)
        try:
            t = here = 0
            while t < total:
                frame[:] = flat[t::total]  # frame t: one of each of the `width` rows
                (out,) = joiner.run([frame_value, said])
                try:
                    scores = out.floats()
                finally:
                    out.release()
                piece = scores.index(max(scores[:vocabulary]))
                steps = scores[vocabulary:]
                skip = DURATIONS[steps.index(max(steps))]
                if piece != blank:
                    ids.append(piece)
                    at.append(t)
                    moved.append(skip)
                    target[0] = piece
                    before = (said, h, c)
                    said, h, c = predictor.run([self._target_value, self._one, h, c], chosen)
                    for value in before:
                        value.release()
                    here += 1
                if skip == 0 and (piece == blank or here >= MOST_AT_A_FRAME):
                    skip = 1
                if skip:
                    here = 0
                t += skip
        finally:
            for value in (said, h, c):
                value.release()
        return ids, at, moved

    def _written(self, encoded: Any, most: int) -> Optional[list[int]]:
        """The attention decoder's pieces for the encoder's frames, greedy: one a step, each
        step's choice the next step's piece, until its end piece. None when it had not ended
        after `most` pieces (it lost its place)."""
        onnx, api = self._onnx, self._api
        with _Held() as held:
            mem_k, mem_v = held.all(self._frames.run([encoded]))
            empty = array("f")
            own_k = api.tensor(empty, self._none_yet, onnx.FLOAT)
            own_v = api.tensor(empty, self._none_yet, onnx.FLOAT)
            token = self._first
            ids: list[int] = []
            ended = False
            try:
                for place in range(most):
                    self._at[0] = place
                    best, new_k, new_v = self._step.run(
                        [token, self._at_value, own_k, own_v, mem_k, mem_v], self._stepped
                    )
                    own_k.release()
                    own_v.release()
                    if token is not self._first:
                        token.release()
                    token, own_k, own_v = best, new_k, new_v
                    piece = int(ctypes.c_int64.from_address(best.address()).value)
                    if piece == self._end:
                        ended = True
                        break
                    ids.append(piece)
            finally:
                own_k.release()
                own_v.release()
                if token is not self._first:
                    token.release()
        return ids if ended else None
