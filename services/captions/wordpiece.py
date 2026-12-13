"""BERT's WordPiece tokenizer in plain Python, as the cased models use it (no lower-casing, no
accent stripping): the captions runtime has no tokenizers library unless translation was
installed, and the Turkish spelling model (services.captions.de_da) needs only this.

A word (what stands between spaces) is cleaned of control characters, split at punctuation, each
mark a piece of its own, and each part is cut greedily into the longest pieces the vocabulary
has; a part's pieces after the first carry "##". A part with a stretch no piece covers is the
unknown piece as a whole. It writes what transformers' BertTokenizer writes for the same word
(compared on the texts the model was chosen with: tests keep a few).
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence
import unicodedata

CLS, SEP, MASK, UNK = "[CLS]", "[SEP]", "[MASK]", "[UNK]"
_CONTINUES = "##"
_LONGEST_WORD = 100  # (BERT's: a longer part is the unknown piece)


def _is_space(char: str) -> bool:
    return char in " \t\n\r" or unicodedata.category(char) == "Zs"


def _is_control(char: str) -> bool:
    return char not in "\t\n\r" and unicodedata.category(char).startswith("C")


def _is_mark(char: str) -> bool:
    """Punctuation as BERT has it: every ASCII character that is no letter, digit or space,
    and Unicode's punctuation."""
    code = ord(char)
    if 33 <= code <= 47 or 58 <= code <= 64 or 91 <= code <= 96 or 123 <= code <= 126:
        return True
    return unicodedata.category(char).startswith("P")


def _is_cjk(code: int) -> bool:
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x20000 <= code <= 0x2A6DF
        or 0x2A700 <= code <= 0x2B73F
        or 0x2B740 <= code <= 0x2B81F
        or 0x2B820 <= code <= 0x2CEAF
        or 0xF900 <= code <= 0xFAFF
        or 0x2F800 <= code <= 0x2FA1F
    )


def parts(word: str) -> list[str]:
    """`word` as BERT's first step leaves it: cleaned, and split at spaces and at each mark."""
    out: list[str] = []
    current: list[str] = []

    def end() -> None:
        if current:
            out.append("".join(current))
            current.clear()

    for char in unicodedata.normalize("NFC", word):
        code = ord(char)
        if code == 0 or code == 0xFFFD or _is_control(char):
            continue
        if _is_space(char):
            end()
        elif _is_mark(char) or _is_cjk(code):
            end()
            out.append(char)
        else:
            current.append(char)
    end()
    return out


class WordPiece:
    """A vocabulary (a piece's id is its line in vocab.txt) and the cutting of words into it."""

    def __init__(self, pieces: Iterable[str]) -> None:
        self._ids = {piece: n for n, piece in enumerate(pieces)}
        missing = [name for name in (CLS, SEP, MASK, UNK) if name not in self._ids]
        if missing:
            raise ValueError(f"the vocabulary has no {', '.join(missing)}")
        self.cls, self.sep = self._ids[CLS], self._ids[SEP]
        self.mask, self.unk = self._ids[MASK], self._ids[UNK]

    @classmethod
    def load(cls, path: Path) -> "WordPiece":
        with open(path, encoding="utf-8") as lines:
            return cls(line.rstrip("\n") for line in lines)

    def __len__(self) -> int:
        return len(self._ids)

    def _cut(self, part: str) -> list[int]:
        if len(part) > _LONGEST_WORD:
            return [self.unk]
        ids, out, start = self._ids, [], 0
        while start < len(part):
            end = len(part)
            while end > start:
                piece = part[start:end] if start == 0 else _CONTINUES + part[start:end]
                found = ids.get(piece)
                if found is not None:
                    out.append(found)
                    break
                end -= 1
            else:
                return [self.unk]
            start = end
        return out

    def ids(self, word: str) -> list[int]:
        """The pieces of one word (what stands between spaces), marks and all."""
        return [piece for part in parts(word) for piece in self._cut(part)]

    def line(self, words: Sequence[str]) -> tuple[list[int], list[int]]:
        """A line as the model reads it, [CLS] first and [SEP] last, and for each of its places
        the word it belongs to (-1 for those two)."""
        pieces, owner = [self.cls], [-1]
        for n, word in enumerate(words):
            for piece in self.ids(word):
                pieces.append(piece)
                owner.append(n)
        pieces.append(self.sep)
        owner.append(-1)
        return pieces, owner
