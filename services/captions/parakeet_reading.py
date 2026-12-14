"""Parakeet TDT reader with native word-level timestamps (services.captions).

Wraps sherpa-onnx's OfflineRecognizer.from_transducer(..., model_type="nemo_transducer") so both
the Turkish Parakeet TDT model and the European specialist share one clean loader, and exposes
per-word acoustic timestamps reconstructed from TDT's `tokens`, `timestamps`, and `durations`.

2026-12-12, the second reading (`ParakeetReader._second_opinion`, the Turkish model only). The
model writes what it hears piece by piece, and now and then a word nobody has ("ağrızası" for
arızası, "niyedi" for neydi). It is sure of such a word (its own scores do not tell it), a
language model in its decoding does not repair it (measured in NeMo: a 6-gram over its pieces
fused into greedy or beam search trades right words for frequent ones or drops words, and the
best pick among a beam's 32 readings has a tenth of the errors to gain), but what it writes
there changes with where its 80 ms frames fall. So where a reading has a word the word list
does not have (services.captions.known_words), the sound around that word is read again with a
little silence before it, which moves the frames, and where that reading has common words in
the doubtful word's place, they are taken.

Measured with the caption process's own code on six recordings (41 minutes: dramas, talk, an
elderly speaker, a quiz show, commercials), Whisper large-v3 as the referee: 28 words replaced;
the referee has the new word in 12 places, the old one in 1, neither in 15 (in unclear speech
the second reading guesses too: a word, not always the one said). Words not on the list: 79
before, 51 after. Words that differ from the referee's: the same or fewer on each recording.
In real time (6 s segments, the picture 10 s behind live, four of the recordings): no line came
after its words had ended, with or without; 117 second readings took 16 s in 25 minutes of sound.

2.17.10, the attention decoder (`ParakeetReader`'s `attention`, the Turkish model only): with
its files here the model is read by QiTV's own chain of graphs instead of sherpa-onnx, and the
decoder's words take the transducer's places (services.captions.parakeet_chain says why and
how). Everything after that is as before: the same words with times, the second reading.
"""

from __future__ import annotations

from array import array
from collections import OrderedDict
from difflib import SequenceMatcher
import hashlib
import logging
from pathlib import Path
import re
from typing import Any, Optional, Sequence

from services.captions import guards, parakeet_chain
from services.captions.known_words import KnownWords, fold
from services.captions.streaming import Word

logger = logging.getLogger(__name__)

RATE = 16000
FRAME_S = 0.08  # Parakeet FastConformer 8x subsampling on 10 ms mel frames
EMISSION_OFFSET_S = 0.16  # 2-frame FastConformer-TDT emission latency back to acoustic onset
_INTERRUPTION = re.compile(r"\s*--\s*")
# The second reading (2026-12-12)
AGAIN_AROUND_S = 2.0  # the sound read again: from this long before the doubtful word to after
AGAIN_LEADS_S = (0.04, 0.6)  # the silence before it: half a frame, then seven and a half
AGAIN_MOST = 2  # second readings one reading may take
AGAIN_WORDS = 3  # the words of the first reading one replacement may cover
AGAIN_KEPT = 64  # second readings kept by their sound (a growing utterance is read many times)
_MARKS_AFTER = re.compile(r"[^\w]+$")


def transducer_files(folder: Path, files: Optional[dict[str, str | Path]] = None) -> dict[str, str]:
    """An int8 NeMo Parakeet TDT transducer's files in `folder` (with optional Hub overrides)."""
    overrides = files or {}
    return {
        "encoder": str(overrides.get("encoder") or folder / "encoder.int8.onnx"),
        "decoder": str(overrides.get("decoder") or folder / "decoder.int8.onnx"),
        "joiner": str(overrides.get("joiner") or folder / "joiner.int8.onnx"),
        "tokens": str(overrides.get("tokens") or folder / "tokens.txt"),
    }


def load_transducer(
    sherpa_onnx: Any,
    folder: Path,
    *,
    threads: int = 2,
    decoding_method: str = "greedy_search",
    files: Optional[dict[str, str | Path]] = None,
) -> Any:
    """Load an int8 NeMo Parakeet TDT transducer from `folder` (with optional Hub overrides)."""
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        **transducer_files(folder, files),
        num_threads=threads,
        model_type="nemo_transducer",
        decoding_method=decoding_method,
    )


def clean_parakeet_text(text: str) -> str:
    """Normalize Parakeet subtitle quirks (e.g. speaker-break '--') and apply caption guards."""
    normalized = _INTERRUPTION.sub(" — ", text)
    return guards.clean(normalized)


def words_from_tokens(
    tokens: Sequence[str],
    timestamps: Sequence[float],
    durations: Sequence[float] = (),
    *,
    offset: float = 0.0,
) -> list[Word]:
    """Merge SentencePiece subword tokens and frame timestamps into acoustic `Word` items.

    sherpa-onnx decodes SentencePiece word-start markers (`▁`) to a leading space (`' '`), while
    continuation subwords and trailing punctuation have no leading space. Each word's `start` is
    its first token's timestamp and `end` is its last token's timestamp + duration (at least one
    80 ms frame).
    """
    words: list[Word] = []
    n_ts = len(timestamps)
    n_dur = len(durations)
    next_starts_word = True
    for i, raw in enumerate(tokens):
        if not raw:
            continue
        ts = float(timestamps[i]) if i < n_ts else (words[-1].end - offset if words else 0.0)
        dur = float(durations[i]) if i < n_dur and float(durations[i]) > 0 else FRAME_S
        starts_word = next_starts_word or raw[0] in (" ", "▁")
        piece = raw.lstrip(" ▁")
        if not piece:
            # Standalone SentencePiece space token ("▁" / " "): next token begins a new word.
            next_starts_word = True
            continue
        next_starts_word = raw[-1] in (" ", "▁")
        onset = max(0.0, ts - EMISSION_OFFSET_S)
        start = offset + onset
        end = offset + max(onset + FRAME_S, ts + dur - FRAME_S)
        if starts_word or not words:
            words.append(Word(piece, i, i, start, end))
        else:
            prev = words[-1]
            prev.text += piece
            prev.last = i
            prev.end = max(prev.end, end)

    # Normalize "--" interruptions (e.g. "ettiyse--" -> "ettiyse—" or split "a--b") and guard-check
    out: list[Word] = []
    for word in words:
        if "--" in word.text:
            parts = [p for p in _INTERRUPTION.split(word.text) if p]
            if not parts:
                continue
            if len(parts) == 1:
                suffix = "—" if word.text.rstrip().endswith("--") else ""
                word.text = parts[0] + suffix
                out.append(word)
            else:
                span = max(FRAME_S, word.end - word.start) / len(parts)
                for k, part in enumerate(parts):
                    t0 = word.start + k * span
                    t1 = word.start + (k + 1) * span
                    out.append(Word(part + ("—" if k == 0 else ""), word.first, word.last, t0, t1))
        else:
            out.append(word)

    joined = " ".join(w.text for w in out)
    if not guards.clean(joined):
        return []
    return out


def _upper_tr(letter: str) -> str:
    return {"i": "İ", "ı": "I"}.get(letter, letter.upper())


def _dressed(old: str, new: str, *, first: bool = True, last: bool = True) -> str:
    """`new` in the place of `old` in the first reading's sentence: that reading's marks after
    the word (`last`) and its capital (`first`) stay, since the words around it are its own."""
    if last:
        marks = _MARKS_AFTER.search(old)
        new = _MARKS_AFTER.sub("", new) + (marks.group(0) if marks else "")
    if first and old[:1].isupper() and new[:1].islower():
        new = _upper_tr(new[0]) + new[1:]
    return new


def proposals(
    words: list[Word], again: list[Word], lo: float, hi: float, known: KnownWords
) -> list[tuple[int, int, list[Word]]]:
    """What `again` (a second reading of the sound from `lo` to `hi`) would put in the place of
    the doubtful words of `words` (the first reading) there: (from which word, to before which,
    the words instead), where the second reading has common words in a doubtful word's place.
    The two are matched word by word (folded). Where they differ by as many words on both
    sides, a doubtful word gives way to the common word in its place and the others stay; by
    one word more or fewer (a word written as two, two as one), the stretch gives way whole
    when all of the second reading's words there are common. A stretch of more than AGAIN_WORDS
    words stays (the two readings heard different things), and so does one at an end where the
    sound was cut (nothing matches beyond it), unless the first reading ends there too."""
    inside = [i for i, w in enumerate(words) if w.end > lo and w.start < hi]
    if not inside or not again:
        return []
    i_lo, i_hi = inside[0], inside[-1] + 1
    first = words[i_lo:i_hi]
    matcher = SequenceMatcher(
        None, [fold(w.text) for w in first], [fold(w.text) for w in again], autojunk=False
    )
    codes = matcher.get_opcodes()
    found: list[tuple[int, int, list[Word]]] = []
    for n, (tag, i1, i2, j1, j2) in enumerate(codes):
        old, new = first[i1:i2], again[j1:j2]
        before = (n > 0 and codes[n - 1][0] == "equal") or i_lo + i1 == 0
        after = (n + 1 < len(codes) and codes[n + 1][0] == "equal") or i_lo + i2 == len(words)
        if tag != "replace" or not before or not after or len(old) > AGAIN_WORDS:
            continue
        if len(old) == len(new):
            for k, (was, now) in enumerate(zip(old, new)):
                if known.doubtful(was.text) and known.common(now.text):
                    text = _dressed(was.text, now.text)
                    at = i_lo + i1 + k
                    found.append(
                        (at, at + 1, [Word(text, was.first, was.last, was.start, was.end)])
                    )
        elif (
            abs(len(old) - len(new)) == 1
            and any(known.doubtful(w.text) for w in old)
            and all(known.common(w.text) for w in new)
        ):
            start, end = old[0].start, old[-1].end
            letters = [max(1, len(fold(w.text))) for w in new]
            total, done, placed = sum(letters), 0, []
            for k, (now, weight) in enumerate(zip(new, letters)):
                text = now.text
                if k == 0:
                    text = _dressed(old[0].text, text, last=False)
                if k == len(new) - 1:
                    text = _dressed(old[-1].text, text, first=False)
                t0 = start + (end - start) * done / total
                done += weight
                t1 = start + (end - start) * done / total
                placed.append(Word(text, old[0].first, old[-1].last, t0, t1))
            found.append((i_lo + i1, i_lo + i2, placed))
    return found


def _named(word: str) -> bool:
    """A word written as a name with its ending ("Ali'nin", "Ayşe'yim.")."""
    return any(mark in word.strip("'’\".,!?…") for mark in "'’")


class ParakeetReader:
    """Offline NeMo Parakeet TDT reader exposing both text and native word-timestamp decoding.
    With `known` (the Turkish word list), a doubtful word's sound is read a second time
    (`_second_opinion`). With `attention` (the folder of the model's attention decoder,
    services.captions.parakeet_chain), QiTV's own chain reads instead of sherpa-onnx and the
    decoder's words take the transducer's places; a decoder that does not load, or fails
    later, leaves the model reading through sherpa-onnx as without it."""

    def __init__(
        self,
        sherpa_onnx: Any,
        folder: Path,
        *,
        threads: int = 2,
        decoding_method: str = "greedy_search",
        files: Optional[dict[str, str | Path]] = None,
        known: Optional[KnownWords] = None,
        attention: Optional[Path] = None,
    ) -> None:
        self._sherpa = (sherpa_onnx, folder, threads, decoding_method, files)
        # 2.17.10: the attention decoder: how many readings it wrote, and how many of those
        # stayed the transducer's (the two disagreed on most words); the run's log says both
        self.decoded = 0
        self.refused = 0
        self._chain: Any = None
        if attention is not None:
            try:
                parts = transducer_files(folder, files)
                self._chain = parakeet_chain.Chain(
                    attention,
                    encoder=Path(parts["encoder"]),
                    predictor=Path(parts["decoder"]),
                    joiner=Path(parts["joiner"]),
                    tokens=Path(parts["tokens"]),
                    threads=threads,
                )
                logger.info(
                    "AI captions: the Turkish model's attention decoder writes its words (%s)",
                    attention.name,
                )
            except Exception as error:
                logger.warning(
                    "AI captions: the Turkish model's attention decoder did not load (%s: %s); "
                    "the model writes as without it",
                    type(error).__name__,
                    error,
                )
        self._rec: Any = None if self._chain is not None else self._load_sherpa()
        # 2026-12-11: readings with words in them that the guards dropped whole (a credit, a
        # loop nobody spoke): the run's log says how many, Settings' detailed log each one
        self.guarded = 0
        # 2026-12-12: the second reading: how many it made and how many words it replaced
        # (the run's log says both), and what it read lately, by the sound
        self._known = known
        self.again = 0
        self.replaced = 0
        self.failed = 0
        self._kept: OrderedDict[tuple[bytes, float], list[Word]] = OrderedDict()

    def _load_sherpa(self) -> Any:
        sherpa_onnx, folder, threads, decoding_method, files = self._sherpa
        return load_transducer(
            sherpa_onnx, folder, threads=threads, decoding_method=decoding_method, files=files
        )

    @property
    def attention(self) -> bool:
        """The attention decoder writes this model's words."""
        return self._chain is not None

    def warm(self) -> None:
        if self._chain is not None:
            try:
                self._chain.warm()
                return
            except Exception as error:
                self._without_attention(error)
        stream = self._rec.create_stream()
        stream.accept_waveform(16000, array("f", bytes(16000 * 4)))
        self._rec.decode_stream(stream)

    def _without_attention(self, error: BaseException) -> None:
        """The chain failed: from now on the model reads through sherpa-onnx (loaded now)."""
        logger.warning(
            "AI captions: the Turkish model's attention decoder failed (%s: %s); the model "
            "writes as without it",
            type(error).__name__,
            error,
        )
        self._chain = None
        if self._rec is None:
            self._rec = self._load_sherpa()

    def _decode_result(self, samples: array) -> Any:
        """The transducer's reading of `samples` (tokens, timestamps, durations, text), and
        with the attention decoder what it wrote of them (`written`)."""
        chain = self._chain
        if chain is not None:
            try:
                return chain.read(samples)
            except Exception as error:
                self._without_attention(error)
        stream = self._rec.create_stream()
        stream.accept_waveform(16000, samples)
        self._rec.decode_stream(stream)
        return stream.result

    def _rewritten(self, words: list[Word], res: Any) -> list[Word]:
        """`words` (a reading's, with their times) as the attention decoder wrote the same
        sound, where it did (parakeet_chain.rewritten); else as they are."""
        written = getattr(res, "written", "")
        if not isinstance(written, str) or not written or not words:
            return words
        self.decoded += 1
        new = parakeet_chain.rewritten(words, written.split())
        if new is None or not guards.clean(" ".join(w.text for w in new)):
            self.refused += 1
            logger.debug(
                "AI captions: the attention decoder's reading was left: %r for %r",
                written,
                " ".join(w.text for w in words),
            )
            return words
        return new

    def transcribe(self, samples: array, width: Optional[int] = None) -> str:
        res = self._decode_result(samples)
        if isinstance(res, parakeet_chain.Reading) and res.written:
            words = words_from_tokens(res.tokens, res.timestamps, res.durations)
            if words:
                return clean_parakeet_text(" ".join(w.text for w in self._rewritten(words, res)))
        return clean_parakeet_text(str(res.text))

    def transcribe_words(
        self, samples: array, offset: float = 0.0, width: Optional[int] = None
    ) -> list[Word]:
        res = self._decode_result(samples)
        tokens = getattr(res, "tokens", None) or ()
        timestamps = getattr(res, "timestamps", None) or ()
        durations = getattr(res, "durations", None) or ()
        if tokens and timestamps:
            words = words_from_tokens(tokens, timestamps, durations, offset=offset)
            if not words:
                self._guarded("".join(tokens))
                return words
            words = self._rewritten(words, res)  # 2.17.10: as the attention decoder wrote
            if self._known is not None and width != 1:  # (1: the picture plays fast)
                try:
                    words = self._second_opinion(samples, offset, words, self._known)
                except Exception as error:  # the first reading stands
                    self.failed += 1
                    logger.log(  # (said once: a reading comes several times a second)
                        logging.WARNING if self.failed == 1 else logging.DEBUG,
                        "AI captions: a second reading failed: %s",
                        type(error).__name__,
                    )
            return words
        raw = str(getattr(res, "text", ""))
        text = clean_parakeet_text(raw)
        if not text:
            self._guarded(raw)
            return []
        end = offset + max(FRAME_S, len(samples) / 16000.0)
        pieces = text.split()
        span = (end - offset) / len(pieces)
        return [
            Word(w, i, i, offset + i * span, offset + (i + 1) * span) for i, w in enumerate(pieces)
        ]

    def read_after(self, window: array, lead: float) -> list[Word]:
        """`window` read with `lead` seconds of silence before it (the model decides again:
        its frames fall elsewhere); the words' times count from the window's start."""
        silence = array("f", bytes(4 * round(lead * RATE)))
        res = self._decode_result(silence + window)
        words = words_from_tokens(
            getattr(res, "tokens", None) or (),
            getattr(res, "timestamps", None) or (),
            getattr(res, "durations", None) or (),
            offset=-lead,
        )
        return self._rewritten(words, res)

    def _second_opinion(
        self, samples: array, offset: float, words: list[Word], known: KnownWords
    ) -> list[Word]:
        """`words` (this sound's reading) with its doubtful words read again. Doubtful words
        with less than AGAIN_AROUND_S between them are read together: the sound from
        AGAIN_AROUND_S before the first to as long after the last, with AGAIN_LEADS_S of
        silence before it, one after the other until each has common words in its place
        (`proposals`). At most AGAIN_MOST second readings a reading; one of the same sound with
        the same silence is read once and kept (a growing utterance is read again every time
        more of it has come: it gets the rest of its doubtful words read then, and `replaced`
        counts a word the first time)."""
        # 2.17.10, the owner watching: a name written right, with its ending after an
        # apostrophe, was read again and came out as another name. The list has no names, so
        # each of them is doubtful, and read again a name comes out as another name or a
        # common word. The owner then marked by ear what the second reading changed in six TV
        # recordings: of the names, the first writing was right twice and the second reading
        # once; of 13 other words, the second reading was right 3 times and the first writing
        # never (neither 8 times). So names are left as written and the rest is read again.
        doubtful = [i for i, w in enumerate(words) if known.doubtful(w.text) and not _named(w.text)]
        if not doubtful:
            return words
        groups: list[list[int]] = []
        for i in doubtful:
            if groups and words[i].start - words[groups[-1][-1]].end < AGAIN_AROUND_S:
                groups[-1].append(i)
            else:
                groups.append([i])
        made = 0
        taken: list[tuple[int, int, list[Word]]] = []
        fresh = 0  # doubtful words replaced by a second reading made now (the log's count)
        for group in groups:
            lo = words[group[0]].start - AGAIN_AROUND_S
            hi = words[group[-1]].end + AGAIN_AROUND_S
            a = max(0, round((lo - offset) * RATE))
            b = min(len(samples), round((hi - offset) * RATE))
            if b - a < RATE // 4:
                continue
            window = samples[a:b]
            print_of = hashlib.blake2b(window.tobytes(), digest_size=8).digest()
            left = set(group)
            for lead in AGAIN_LEADS_S:
                if not left:
                    break
                again = self._kept.get((print_of, lead))
                read_now = again is None
                if again is None:
                    if made >= AGAIN_MOST:
                        break
                    made += 1
                    self.again += 1
                    again = self.read_after(window, lead)
                    self._kept[(print_of, lead)] = again
                    while len(self._kept) > AGAIN_KEPT:
                        self._kept.popitem(last=False)
                else:
                    self._kept.move_to_end((print_of, lead))
                for i1, i2, new in proposals(words, again, lo, hi, known):
                    place = set(range(i1, i2))
                    if place & left and not any(place & set(range(t1, t2)) for t1, t2, _ in taken):
                        taken.append((i1, i2, new))
                        fresh += len(place & left) if read_now else 0
                        left -= place
        if not taken:
            return words
        self.replaced += fresh
        out = list(words)
        for i1, i2, new in sorted(taken, key=lambda item: item[0], reverse=True):
            logger.debug(
                "AI captions: read again: %r for %r",
                " ".join(w.text for w in new),
                " ".join(w.text for w in out[i1:i2]),
            )
            out[i1:i2] = new
        return out

    def _guarded(self, raw: str) -> None:
        """A reading that gave no words: counted when the model had written some."""
        if not guards.blank(raw):
            self.guarded += 1
            logger.debug("AI captions: the guards dropped a reading: %r", " ".join(raw.split()))
