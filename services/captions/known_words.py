"""2026-12-12: the Turkish word forms a large text has, for services.captions.parakeet_reading.

The Turkish model writes what it hears piece by piece and has no dictionary: now and then it
writes a word nobody has ("ağrızası" for arızası, "nehim" for benim). `KnownWords` tells such a
word, and the reader then reads that stretch of sound a second time (its `_second_opinion`).

The list is data/tr_words.bloom beside this module (in a packaged app: the bundle's
captions_data), built by scripts/build_tr_words.py from the Turkish text of OPUS OpenSubtitles
v2024, its word forms folded (`fold`). It has two parts:

- the forms that its 1.03 billion words have twice or more (2,615,217): a word that is not
  among them is doubtful. A form met once is as often a typing slip as a word, and what a
  billion words never have twice is rare enough that reading it again costs little;
- the forms they have ten times or more (947,780): only such a word takes a doubtful word's
  place. The text has its own slips several times over ("pette", "malez"), and a second reading
  that writes one of those has heard no better than the first.

Each part is a Bloom filter: the standard library reads it, it is small (about a byte a word),
and it errs one way only. A word of the part is always found; of the words not in it under one
in fifty is taken for one (FALSE_SHARE), which leaves a made-up word as the model wrote it.

    b"QKW1", the number of hash positions (uint32), of bits (uint64) and of words (uint64),
    little-endian, then the bits (bit p is byte p >> 3, bit p & 7); the second part follows
    the first, written the same way. A file with one part: every listed word is common.

A word's positions: BLAKE2b-128 of its UTF-8 bytes as two 64-bit numbers a and b (b made odd),
(a + i * b) mod bits for i = 0 .. hashes - 1. No Qt.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
from pathlib import Path
import struct
import sys
from typing import Iterable, Iterator, Optional

logger = logging.getLogger(__name__)

MAGIC = b"QKW1"
FILE = "tr_words.bloom"
BUNDLE_FOLDER = "captions_data"  # where the PyInstaller specs put it
FALSE_SHARE = 0.02  # of the words not in a part, how many its filter takes for its own
# QITV_TURKISH_SECOND_READING=off: the Turkish model reads everything once, as before 2.17.5
SWITCH = "QITV_TURKISH_SECOND_READING"
_HEAD = struct.Struct("<4sIQQ")
_FOLD = str.maketrans(
    {"İ": "i", "I": "ı", "Â": "a", "â": "a", "Î": "i", "î": "i", "Û": "u", "û": "u"}
)


def fold(word: str) -> str:
    """A written word as the list keeps it: lower case as Turkish has it (I is ı, İ is i), the
    circumflex off, and nothing but its letters and digits ("Ali'nin," is "alinin")."""
    return "".join(c for c in word.translate(_FOLD).lower() if c.isalnum())


def _positions(folded: str, bits: int, hashes: int) -> Iterator[int]:
    digest = hashlib.blake2b(folded.encode("utf-8"), digest_size=16).digest()
    a = int.from_bytes(digest[:8], "little")
    b = int.from_bytes(digest[8:], "little") | 1
    return ((a + i * b) % bits for i in range(hashes))


class _Part:
    """One Bloom filter of folded words."""

    def __init__(self, data: bytes, bits: int, hashes: int, words: int) -> None:
        if bits <= 0 or hashes <= 0 or len(data) != (bits + 7) // 8:
            raise ValueError("not a word list")
        self._data = data
        self._bits = bits
        self._hashes = hashes
        self.words = words  # how many it was built from

    @classmethod
    def at(cls, raw: bytes, start: int) -> tuple[_Part, int]:
        """The part that begins at `start` of a list file's bytes, and where it ends."""
        if len(raw) < start + _HEAD.size:
            raise ValueError("not a word list")
        magic, hashes, bits, words = _HEAD.unpack_from(raw, start)
        if magic != MAGIC or bits <= 0:
            raise ValueError("not a word list")
        begin = start + _HEAD.size
        end = begin + (bits + 7) // 8
        return cls(raw[begin:end], bits, hashes, words), end

    def __contains__(self, folded: str) -> bool:
        data = self._data
        return all(
            data[p >> 3] >> (p & 7) & 1 for p in _positions(folded, self._bits, self._hashes)
        )


class KnownWords:
    """The word list: `doubtful(word)` and `common(word)` for a word as written, and
    `folded in words` for a folded one."""

    def __init__(self, listed: _Part, usual: Optional[_Part] = None) -> None:
        self._listed = listed
        self._usual = usual if usual is not None else listed
        self.words = listed.words  # how many forms the list has
        self.usual = self._usual.words  # and how many of them are common

    @classmethod
    def of(cls, raw: bytes) -> KnownWords:
        """The list in a list file's bytes (ValueError for another kind of file)."""
        listed, end = _Part.at(raw, 0)
        if end == len(raw):
            return cls(listed)
        usual, end = _Part.at(raw, end)
        if end != len(raw):
            raise ValueError("not a word list")
        return cls(listed, usual)

    @classmethod
    def load(cls, path: Path) -> KnownWords:
        """The list in the file at `path` (ValueError for another kind of file)."""
        return cls.of(Path(path).read_bytes())

    def __contains__(self, folded: object) -> bool:
        return isinstance(folded, str) and folded in self._listed

    def doubtful(self, word: str) -> bool:
        """A written word made of letters that the list does not have (a number, a mark alone
        and a word with a digit in it are never doubtful)."""
        folded = fold(word)
        return bool(folded) and folded.isalpha() and folded not in self._listed

    def common(self, word: str) -> bool:
        """A written word that may take a doubtful word's place: one of the common forms (or
        a number; never a mark alone)."""
        folded = fold(word)
        return bool(folded) and (not folded.isalpha() or folded in self._usual)


def _part(words: Iterable[str], false_share: float) -> bytes:
    listed = sorted(set(words))
    count = max(1, len(listed))
    hashes = max(1, round(-math.log2(false_share)))
    bits = max(64, math.ceil(count * hashes / math.log(2)))
    data = bytearray((bits + 7) // 8)
    for word in listed:
        for p in _positions(word, bits, hashes):
            data[p >> 3] |= 1 << (p & 7)
    return _HEAD.pack(MAGIC, hashes, bits, len(listed)) + bytes(data)


def build(
    words: Iterable[str],
    usual: Optional[Iterable[str]] = None,
    false_share: float = FALSE_SHARE,
) -> bytes:
    """A list file's bytes for these folded words, and for those of them that are common
    (`usual`; without it every word is). scripts/build_tr_words.py writes them."""
    data = _part(words, false_share)
    return data if usual is None else data + _part(usual, false_share)


def path() -> Path:
    """The list's file: beside the sources, or in a PyInstaller bundle's data."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / BUNDLE_FOLDER / FILE
    return Path(__file__).resolve().parent / "data" / FILE


def load() -> Optional[KnownWords]:
    """The list, or None (the model then reads everything once): switched off (SWITCH), or
    its file is missing or not one. Never raises."""
    if os.environ.get(SWITCH, "").strip().lower() in ("off", "0", "no"):
        logger.info("AI captions: the Turkish model's second reading is switched off")
        return None
    try:
        return KnownWords.load(path())
    except (OSError, ValueError, struct.error) as error:
        logger.warning(
            "AI captions: no Turkish word list (%s): the Turkish model reads everything once",
            type(error).__name__,
        )
        return None
