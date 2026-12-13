"""The files of the Turkish spelling model (services/captions/de_da.py reads "de/da" with them;
services.captions.models.TURKISH_SPELLING_FILES pins them): model.int8.onnx, vocab.txt, keep.txt.

    uv run --no-project --python 3.12 --with torch --with transformers --with onnx \
        --with onnxruntime python scripts/export_tr_spelling.py model OUT_DIR

writes BERTurk (dbmdz/bert-base-turkish-cased, MIT, revision MODEL_REVISION) as one ONNX graph
that scores pieces, with 8-bit weights, and its vocabulary beside it:

    input_ids [n, length] int64   n copies of a line's pieces, each with one place masked
    positions [n] int64           that place in each copy
    targets   [n] int64           the piece that was there
    logp      [n] float32         its log-probability at that place

    uv run python scripts/export_tr_spelling.py keep tr.txt.gz OUT_DIR

reads text, one line of speech a line (plain or .gz), and writes keep.txt: the attached forms
("evde", "üzerinde") that the text has KEEP_COUNT times or more and KEEP_TIMES as often as their
stem is followed by a separate "de/da" (plus one), where the stem is a word of its own
(STEM_COUNT times or more). The spelling model never splits these. Every 50th line (number % 50
== 7) is left out, as when the list was first made (those lines were what it was tried on).

The shipped keep.txt is from the Turkish text of OPUS OpenSubtitles v2024 (the word list's text,
scripts/build_tr_words.py): 8,266 forms. The shipped model.int8.onnx was exported with torch
2.15.0, transformers 5.27.1, onnx 1.23.2 and onnxruntime 1.32.0; other versions may write other
bytes of the same graph. THIRD-PARTY-NOTICES.md credits both.
"""

from __future__ import annotations

import argparse
from collections import Counter
import gzip
from pathlib import Path
import shutil
import sys
import time
from typing import Iterator

MODEL = "dbmdz/bert-base-turkish-cased"
MODEL_REVISION = "b6e1de16c983e0f2c70664591ea3f22810072608"
EXAMPLE = "Kimseye de muhtaç da değildik."
KEEP_COUNT = 50  # an attached form that the text has this often,
KEEP_TIMES = 10  # this many times as often as its stem comes before a separate de/da (plus one),
STEM_COUNT = 10  # where the stem is a word the text has this often
RARE = 2  # (a count under this is no count: one line's typing slip)

_LOWER = str.maketrans("İIÂÎÛâîû", "iıaiuaiu")
_LETTERS = frozenset("abcçdefgğhıijklmnoöprsştuüvyzqwx")
_BACK, _FRONT = frozenset("aıou"), frozenset("eiöü")
_VOICELESS = frozenset("fstkçşhp")
_EDGE = "\"'“”‘’«».,!?;:()[]{}…-–—*#/\\<>|~`^+="


def fold(token: str) -> str:
    """A written token as it is counted: its marks off, lower case as Turkish has it, the
    apostrophe gone ("Sivas'ta" is "sivasta"); "" unless it is letters."""
    folded = token.strip(_EDGE).translate(_LOWER).lower().replace("'", "").replace("’", "")
    return folded if folded and all(c in _LETTERS for c in folded) else ""


def ending(stem: str) -> str:
    for char in reversed(stem):
        if char in _BACK:
            return ("t" if stem[-1] in _VOICELESS else "d") + "a"
        if char in _FRONT:
            return ("t" if stem[-1] in _VOICELESS else "d") + "e"
    return ""


def stem_of(form: str) -> str:
    if len(form) < 4 or form[-2:] not in ("de", "da", "te", "ta"):
        return ""
    stem = form[:-2]
    return stem if ending(stem) == form[-2:] else ""


def lines(path: Path) -> Iterator[str]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as packed:
            yield from packed
    else:
        with open(path, encoding="utf-8", errors="replace") as text:
            yield from text


def counted(paths: list[Path]) -> tuple[Counter[str], Counter[str], Counter[str], int]:
    """Of these texts: how often each word comes, each stem before a separate "de/da" (the one
    its vowels ask for) and each attached form; and the lines read."""
    words: Counter[str] = Counter()
    apart: Counter[str] = Counter()
    attached: Counter[str] = Counter()
    read, last = 0, time.monotonic()
    for path in paths:
        for line in lines(path):
            read += 1
            if read % 50 == 7:
                continue
            tokens = [fold(token) for token in line.split()]
            if len(tokens) < 2:
                continue
            words.update(token for token in tokens if token)
            for i, token in enumerate(tokens):
                if not token:
                    continue
                if token in ("de", "da") and i > 0 and tokens[i - 1]:
                    wanted = ending(tokens[i - 1])
                    if wanted and wanted[1] == token[1]:
                        apart[tokens[i - 1]] += 1
                elif stem_of(token):
                    attached[token] += 1
            if time.monotonic() - last > 30.0:
                last = time.monotonic()
                print(f"{read:,} lines", file=sys.stderr, flush=True)
    return words, apart, attached, read


def kept(words: Counter[str], apart: Counter[str], attached: Counter[str]) -> list[str]:
    """The attached forms that are never split, sorted."""
    out = []
    for form, count in attached.items():
        stem = stem_of(form)
        separate = apart.get(stem, 0)
        if separate < RARE:
            separate = 0
        if (
            count >= KEEP_COUNT
            and count >= KEEP_TIMES * (separate + 1)
            and words.get(stem, 0) >= STEM_COUNT
        ):
            out.append(form)
    return sorted(out)


def write_keep(texts: list[Path], out: Path) -> None:
    words, apart, attached, read = counted(texts)
    forms = kept(words, apart, attached)
    out.mkdir(parents=True, exist_ok=True)
    (out / "keep.txt").write_text("\n".join(forms) + "\n", encoding="utf-8")
    covered = sum(attached[form] for form in forms)
    total = sum(n for form, n in attached.items() if words.get(stem_of(form), 0) >= STEM_COUNT)
    print(
        f"{read:,} lines; {len(forms):,} forms kept, {100 * covered / max(1, total):.1f}% of "
        "the attached forms' uses"
    )


def write_model(out: Path) -> None:
    import numpy
    import onnxruntime
    from onnxruntime.quantization import QuantType, quantize_dynamic
    import torch
    from transformers import AutoModelForMaskedLM, AutoTokenizer

    out.mkdir(parents=True, exist_ok=True)
    mlm = AutoModelForMaskedLM.from_pretrained(MODEL, revision=MODEL_REVISION).eval()
    tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=MODEL_REVISION)

    class Scorer(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.mlm = mlm

        def forward(self, input_ids, positions, targets):
            hidden = self.mlm.bert(input_ids=input_ids).last_hidden_state
            index = positions.view(-1, 1, 1).expand(-1, 1, hidden.shape[-1])
            at = hidden.gather(1, index).squeeze(1)
            logp = torch.log_softmax(self.mlm.cls(at), dim=-1)
            return logp.gather(1, targets.view(-1, 1)).squeeze(1)

    scorer = Scorer().eval()
    ids = tokenizer(EXAMPLE, return_tensors="pt")["input_ids"][0]
    n = len(ids) - 2
    batch = ids.repeat(n, 1)
    rows = torch.arange(n)
    batch[rows, rows + 1] = tokenizer.mask_token_id
    example = (batch, rows + 1, ids[1:-1])
    with torch.no_grad():
        want = scorer(*example).numpy()
    full = out / "model.fp32.onnx"
    torch.onnx.export(
        scorer,
        example,
        str(full),
        input_names=["input_ids", "positions", "targets"],
        output_names=["logp"],
        dynamic_axes={
            "input_ids": {0: "n", 1: "length"},
            "positions": {0: "n"},
            "targets": {0: "n"},
            "logp": {0: "n"},
        },
        opset_version=17,
        dynamo=False,
    )
    small = out / "model.int8.onnx"
    quantize_dynamic(str(full), str(small), weight_type=QuantType.QUInt8)
    feeds = {
        "input_ids": batch.numpy(),
        "positions": (rows + 1).numpy(),
        "targets": ids[1:-1].numpy(),
    }
    for path in (full, small):
        session = onnxruntime.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        got = session.run(None, feeds)[0]
        print(
            f"{path.name}: {path.stat().st_size / 1e6:.1f} MB, a piece's log-probability at most "
            f"{float(numpy.abs(got - want).max()):.2f} from the model's"
        )
    full.unlink()
    vocabulary = Path(tokenizer.vocab_file)
    shutil.copyfile(vocabulary, out / "vocab.txt")
    special = (tokenizer.unk_token_id, tokenizer.cls_token_id, tokenizer.sep_token_id)
    print(f"vocab.txt: {len(tokenizer):,} pieces; [UNK] [CLS] [SEP] [MASK] are {special}", end=" ")
    print(tokenizer.mask_token_id)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    what = parser.add_subparsers(dest="what", required=True)
    model = what.add_parser("model", help="model.int8.onnx and vocab.txt")
    model.add_argument("out", type=Path)
    keep = what.add_parser("keep", help="keep.txt, from text")
    keep.add_argument("texts", type=Path, nargs="+")
    keep.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.what == "model":
        write_model(args.out)
    else:
        write_keep(args.texts, args.out)


if __name__ == "__main__":
    main()
