"""2.17.7: a "de/da" that the Turkish model wrote onto the word before it is written apart.

The word de/da (too, also: "Ahmet de geliyor") is written apart; the ending (at, in: "kalemim
Ahmet'te") is written on its word, with t after a voiceless consonant. Said, the two sound alike,
and the Turkish model writes what it hears: now and then the word comes out as the ending
("Kimseye de muhtaçta değildik" for *muhtaç da*). The owner, 2026-12-13: "i see lots of de da
issues which is hard but annoying typo".

Which one was said takes reading the sentence, so a masked language model reads it: BERTurk
(dbmdz/bert-base-turkish-cased, MIT), its 8-bit ONNX export with its vocabulary, downloaded
beside the Turkish model (services.captions.models.TURKISH_SPELLING_FILES;
scripts/export_tr_spelling.py makes them). `DeDa.fix` looks at each word of a line that

- ends as the ending would on its stem (`stem_of`), where the stem is a common word of its own
  (services.captions.known_words), with no apostrophe ("Sivas'ta" is the ending),
- and is not one of KEEP (keep.txt, from the same subtitles text as the word list: 8,266 forms
  that come attached 50 times or more and ten times as often as their stem is followed by a
  separate de/da: "evde", "üzerinde", "sonrasında"; nine in ten attached forms that are said).

One attached form in eight is such a word. For it the model scores the line twice, as written
and with the form apart: every piece is masked in turn and the log-probabilities of the pieces
that were there are added up. The form is written apart where apart leads by more than MARGIN
both when the line is read alone and when it is read after the line said before it (the
worker gives it: the one that ended at most 10 s earlier); with no line before, where it leads
by more than ALONE_MARGIN. A short line alone says too little: "Bu soruda tütsülenmiş." read
better apart by 4.0 and after its line before by nothing.

One way only: a separate de/da is never attached (measured: the model's score is no guide
there, and the speech model made that mistake once in 131).

Measured (2026-12-13) with this code and the 8-bit model on what the caption pipeline itself
wrote, each line after the one before it, where the answer is known: six TV recordings (a
larger speech model as the referee, three of its own slips put right by hand) and 13 hours of
read speech with its text (FLEURS Turkish; 4 hours the rule was made with, 9 hours seen
afterwards), 62,000 words. Of the words it looks at, the Turkish model had attached a said
"de/da" in 13: 7 are written apart (1 of 3 on TV, 3 of 5 and 3 of 5 read). Of the 322 that
were right, and of 39 the referee does not settle, none is split. Read alone at one margin the
same model wrote 8 apart and split a right one; the two margins were chosen on all of this,
there is no set they were not seen on. On written text (subtitle lines kept out of keep.txt's
counts, read alone): of 800 attached forms 3 are split, each the writer's own slip ("annemde
... Dekanı"); of 800 separate ones attached on purpose 56 % come back. The 8-bit weights move
a line's lead by 1.4 on average against the full model, one reason for the care. Without KEEP
the full model split 14 of 797 right forms of the read speech ("sonrasında", "üzerinde");
smaller models (DistilBERT, the ELECTRA generators) put fewer right at the same care.

It costs 130 MB of download, some 330 MB of memory, 0.4 s to load and 0.14 s on average for a
word it looks at (two threads of an Apple M3 Pro), about one word in 170 said.

No Qt; the model runs through services.captions.onnx_c (the onnxruntime the speech models'
runtime carries).
"""

from __future__ import annotations

from array import array
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, Optional, Sequence

from services.captions.wordpiece import WordPiece

logger = logging.getLogger(__name__)

MODEL_FILE = "model.int8.onnx"
VOCAB_FILE = "vocab.txt"
KEEP_FILE = "keep.txt"
MARGIN = 3.5  # apart must lead by more than this (natural log), alone and after the line before
ALONE_MARGIN = 4.5  # with no line before to read it after: by more than this
LONGEST = 64  # pieces: a longer line is left as written (none of the app's lines is)
# QITV_TURKISH_DE_DA=off: lines stay as the speech model wrote them
SWITCH = "QITV_TURKISH_DE_DA"

_FOLD = str.maketrans("İIÂÎÛâîû", "iıaiuaiu")
_LETTERS = frozenset("abcçdefgğhıijklmnoöprsştuüvyzqwx")
_BACK, _FRONT = frozenset("aıou"), frozenset("eiöü")
_VOICELESS = frozenset("fstkçşhp")
_EDGE = "\"'“”‘’«».,!?;:()[]{}…-–—*#/\\<>|~`^+="

# (pieces, places) -> the sum, over the places, of the log-probability of the piece that is
# there when that place alone is masked
Scorer = Callable[[Sequence[int], Sequence[int]], float]


def fold(word: str) -> str:
    """A written word in lower case as Turkish has it, or "" unless it is letters only."""
    folded = word.translate(_FOLD).lower()
    return folded if folded and all(c in _LETTERS for c in folded) else ""


def ending(stem: str) -> str:
    """The ending as it is written on `stem`: "de", "da", "te" or "ta" ("" without a vowel)."""
    for char in reversed(stem):
        if char in _BACK:
            return ("t" if stem[-1] in _VOICELESS else "d") + "a"
        if char in _FRONT:
            return ("t" if stem[-1] in _VOICELESS else "d") + "e"
    return ""


def stem_of(form: str) -> str:
    """A folded word's stem if it ends as the ending would on that stem, else ""."""
    if len(form) < 4 or form[-2:] not in ("de", "da", "te", "ta"):
        return ""
    stem = form[:-2]
    return stem if ending(stem) == form[-2:] else ""


def edges(word: str) -> tuple[str, str, str]:
    """The marks before a written word, the word, the marks after it."""
    first, last = 0, len(word)
    while first < last and word[first] in _EDGE:
        first += 1
    while last > first and word[last - 1] in _EDGE:
        last -= 1
    return word[:first], word[first:last], word[last:]


def apart(word: str) -> tuple[str, str]:
    """A written attached form as its two words: ("muhtaç", "da.") for "muhtaçta."."""
    head, core, tail = edges(word)
    d = "D" if core[-2].isupper() else "d"
    return head + core[:-2], d + core[-1] + tail


class DeDa:
    """Looks at a line's words and writes apart the "de/da" that was said as a word.

    `common(word)` tells a stem that is a word (None: every stem is taken for one); `keep` are
    the folded forms never split. `checked`, `split` and `seconds` count what it did; `each` is
    what one word has taken so far (seconds), which `fix` leaves room for before `until`."""

    def __init__(
        self,
        tokenizer: WordPiece,
        score: Scorer,
        keep: frozenset[str] = frozenset(),
        common: Optional[Callable[[str], bool]] = None,
        margin: float = MARGIN,
        alone_margin: float = ALONE_MARGIN,
    ) -> None:
        self._tokenizer = tokenizer
        self._score = score
        self._keep = keep
        self._common = common
        self.margin = margin
        self.alone_margin = alone_margin
        self.checked = 0
        self.split = 0
        self.seconds = 0.0
        self.each = 0.0

    @property
    def tokenizer(self) -> WordPiece:
        return self._tokenizer

    @property
    def scorer(self) -> Scorer:
        """The model's scorer (an OnnxScorer has `each` too: services.captions.doubt)."""
        return self._score

    def candidate(self, word: str) -> bool:
        """A written word that may be a stem with "de/da" said after it."""
        _head, core, _tail = edges(word)
        form = fold(core)  # ("" with an apostrophe, a digit or a hyphen in it)
        stem = stem_of(form) if form else ""
        if not stem or form in self._keep:
            return False
        return self._common is None or bool(self._common(stem))

    def _line(self, words: Sequence[str], lead: Sequence[str] = ()) -> Optional[float]:
        """The line's score: its pieces masked one at a time, read after `lead` (whose pieces
        are only read, never masked). None for one longer than LONGEST."""
        pieces, owner = self._tokenizer.line([*lead, *words])
        if len(pieces) > LONGEST:
            return None
        places = [place for place, word in enumerate(owner) if word >= len(lead)]
        return float(self._score(pieces, places))

    def _fitting(self, before: Sequence[str], words: Sequence[str]) -> list[str]:
        """The last words of the line before that fit in front of `words`."""
        room = LONGEST - len(self._tokenizer.line(words)[0])
        fits: list[str] = []
        for word in reversed(before):
            room -= len(self._tokenizer.ids(word))
            if room < 0:
                break
            fits.insert(0, word)
        return fits

    def _leads(self, words: list[str], other: list[str], before: Sequence[str]) -> Optional[float]:
        """By how much `other` (a form apart) leads `words` where it leads enough to be
        written, else None: read alone, and where a line came before, read after it too."""
        written = self._line(words)
        apart_ = self._line(other)
        if written is None or apart_ is None:
            return None
        lead = self._fitting(before, other)
        alone = apart_ - written
        if alone <= (self.margin if lead else self.alone_margin):
            return None  # (most words: the second reading is not needed)
        if not lead:
            return alone
        written, apart_ = self._line(words, lead), self._line(other, lead)
        if written is None or apart_ is None or apart_ - written <= self.margin:
            return None
        return min(alone, apart_ - written)

    def fix(self, text: str, until: Optional[float] = None, before: str = "") -> str:
        """`text` with each attached form that reads better apart written apart; as it is when
        nothing changes. `before` is the line said just before it (context: the form must read
        better apart after it too). A word is looked at only while it would be done by `until`
        (time.monotonic), at what a word has taken so far."""
        words = text.split()
        if not any(self.candidate(word) for word in words):
            return text
        if len(self._tokenizer.line(words)[0]) >= LONGEST:
            return text  # (with a form apart it is longer still)
        started = time.perf_counter()
        changed = False
        context = before.split()
        i = 0
        try:
            while i < len(words):
                if not self.candidate(words[i]):
                    i += 1
                    continue
                if until is not None and time.monotonic() + self.each >= until:
                    break
                once = time.perf_counter()
                other = [*words[:i], *apart(words[i]), *words[i + 1 :]]
                leads = self._leads(words, other, context)
                self.checked += 1
                took = time.perf_counter() - once
                self.each = took if not self.each else 0.8 * self.each + 0.2 * took
                if leads is not None:
                    logger.debug("AI captions: “%s” written apart (by %.1f)", words[i], leads)
                    words, changed = other, True
                    self.split += 1
                    i += 1  # (past the stem; the "de/da" is no candidate)
                i += 1
        finally:
            self.seconds += time.perf_counter() - started
        return " ".join(words) if changed else text


class OnnxScorer:
    """The exported model (scripts/export_tr_spelling.py): input_ids [n, length], each row the line
    with one place masked; positions [n], that place; targets [n], the piece that was there;
    logp [n], its log-probability."""

    def __init__(self, api: Any, path: Path, mask: int, threads: int = 2) -> None:
        from services.captions import onnx_c

        self._onnx = onnx_c
        self._api = api
        self._mask = mask
        self._session = onnx_c.Session(api, path, threads)
        wanted = ["input_ids", "positions", "targets"]
        if list(self._session.inputs) != wanted or list(self._session.outputs) != ["logp"]:
            raise ValueError(
                f"not the spelling model: {self._session.inputs} -> {self._session.outputs}"
            )

    def __call__(self, pieces: Sequence[int], places: Sequence[int]) -> float:
        return float(sum(self.each(pieces, places)))

    def each(self, pieces: Sequence[int], places: Sequence[int]) -> list[float]:
        """The log-probability of the piece at each of `places` when that place alone is masked
        (2.17.8: services.captions.doubt scores a line's words one by one with it)."""
        rows, length = len(places), len(pieces)
        if not rows:
            return []
        ids = array("q", list(pieces) * rows)
        for row, place in enumerate(places):
            ids[row * length + place] = self._mask
        positions = array("q", places)
        targets = array("q", [pieces[place] for place in places])
        api, onnx = self._api, self._onnx
        inputs = [
            api.tensor(ids, (rows, length), onnx.INT64),
            api.tensor(positions, (rows,), onnx.INT64),
            api.tensor(targets, (rows,), onnx.INT64),
        ]
        try:
            (out,) = self._session.run(inputs)
            try:
                return [float(value) for value in out.floats()]
            finally:
                out.release()
        finally:
            for value in inputs:
                value.release()

    def close(self) -> None:
        self._session.close()


def switched_off() -> bool:
    return os.environ.get(SWITCH, "").strip().lower() in ("off", "0", "no", "false")


def load(
    folder: Path,
    common: Optional[Callable[[str], bool]] = None,
    library: Optional[str] = None,
    threads: int = 2,
) -> Optional[DeDa]:
    """The spelling model in `folder` (MODEL_FILE, VOCAB_FILE, KEEP_FILE), or None when it is
    switched off, not all there, or will not load (the log says why; lines stay as written)."""
    if switched_off():
        logger.info("AI captions: “de/da” is left as the Turkish model writes it (%s)", SWITCH)
        return None
    try:
        if not all((folder / name).is_file() for name in (MODEL_FILE, VOCAB_FILE, KEEP_FILE)):
            return None
        from services.captions import onnx_c

        tokenizer = WordPiece.load(folder / VOCAB_FILE)
        with open(folder / KEEP_FILE, encoding="utf-8") as lines:
            keep = frozenset(line.strip() for line in lines if line.strip())
        api = onnx_c.Api(onnx_c.find_library(library))
        scorer = OnnxScorer(api, folder / MODEL_FILE, tokenizer.mask, threads)
        fixer = DeDa(tokenizer, scorer, keep, common)
        fixer.fix("Kimseye de muhtaçta değildik.")  # (a first run: the model is read in)
        fixer.fix("Kimseye de muhtaçta değildik.")  # (and what a word takes: `each`)
        fixer.checked = fixer.split = 0
        fixer.seconds = 0.0
        logger.info("AI captions: the Turkish spelling model reads “de/da” (%s)", folder.name)
        return fixer
    except Exception as error:
        logger.warning(
            "AI captions: the Turkish spelling model did not load (%s: %s); “de/da” stays as "
            "written",
            type(error).__name__,
            error,
        )
        return None
