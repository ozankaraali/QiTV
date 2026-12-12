"""The Turkish word list of the captions' second reading (services/captions/known_words.py).

    uv run python scripts/build_tr_words.py tr.txt.gz [more.txt ...] [--out FILE]
        [--min-count 2] [--common-count 10]

reads text, one line of speech a line (plain or .gz), counts its word forms folded as the
captions fold them (lower case, no marks: `known_words.fold`), and writes to
services/captions/data/tr_words.bloom the forms made of the Turkish alphabet's letters (and q,
w, x) that the text has `--min-count` times or more (a word outside them is doubtful: a form
met once is as often a typing slip as a word), and after them those it has `--common-count`
times or more (only such a word takes a doubtful word's place).

The shipped list was built with this script from the Turkish text of OPUS OpenSubtitles v2024
(https://object.pouta.csc.fi/OPUS-OpenSubtitles/v2024/mono/tr.txt.gz, 2.3 GB): 247,623,973
lines, 1,026,860,343 words, 3,883,756 forms; 2,615,217 of them twice or more, 947,780 ten times
or more; 3.86 MB; six minutes on one core.
THIRD-PARTY-NOTICES.md credits it. Any large Turkish text gives a list; one of speech (subtitles,
transcripts) has the forms people say.

The counting keeps every distinct written token in memory (some 2 GB for that text).
"""

from __future__ import annotations

import argparse
from collections import Counter
import gzip
from pathlib import Path
import sys
import time
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.captions import known_words  # noqa: E402

LETTERS = frozenset("abcçdefgğhıijklmnoöprsştuüvyzqwx")
OUT = ROOT / "services" / "captions" / "data" / known_words.FILE


def lines(path: Path) -> Iterator[str]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as packed:
            yield from packed
    else:
        with open(path, encoding="utf-8", errors="replace") as text:
            yield from text


def counted(paths: list[Path], report: float = 30.0) -> tuple[Counter[str], int, int]:
    """The folded word forms of these texts with how often each comes, the lines read and the
    written words counted."""
    written: Counter[str] = Counter()
    read, last = 0, time.monotonic()
    for path in paths:
        for line in lines(path):
            written.update(line.split())
            read += 1
            if read % 1_000_000 == 0 and time.monotonic() - last >= report:
                last = time.monotonic()
                print(f"{read:,} lines, {len(written):,} distinct written words", flush=True)
    forms: Counter[str] = Counter()
    for word, count in written.items():
        folded = known_words.fold(word)
        if folded and LETTERS.issuperset(folded):
            forms[folded] += count
    return forms, read, sum(written.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("texts", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--min-count", type=int, default=2)
    parser.add_argument("--common-count", type=int, default=10)
    args = parser.parse_args()
    forms, read, words = counted(args.texts)
    listed = [word for word, count in forms.items() if count >= args.min_count]
    usual = [word for word, count in forms.items() if count >= args.common_count]
    data = known_words.build(listed, usual)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(data)
    print(
        f"{read:,} lines, {words:,} words, {len(forms):,} forms; {len(listed):,} of them "
        f"{args.min_count} times or more, {len(usual):,} {args.common_count} times or more "
        f"-> {args.out} ({len(data) / 1e6:.2f} MB)"
    )


if __name__ == "__main__":
    main()
