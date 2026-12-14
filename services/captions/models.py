"""What AI captions download, where it goes, and whether it's in place. No Qt.

Nothing ships with QiTV: the first time AI captions are turned on, the viewer downloads a
speech model tier, the Silero VAD, the Turkish model (QiTV's own Turkish Parakeet TDT 0.6B,
647 MB int8; 2.10 to 2.16 used qitv-asr-tr-moonshine-mid; 2.9.2 to 2.9.10 used ufakzeka-kulak)
and (unless this Python already has it) the sherpa-onnx runtime, all pinned
below by size and sha256. They live in `captions_root()`:

    ai-captions/
        runtime-2.0.1-cp314/   the sherpa-onnx and sherpa-onnx-core wheels, as pip lays them
                               out in site-packages (put on the captions process's sys.path)
        qwen3-asr-0.6b/        conv_frontend.onnx, encoder.int8.onnx, decoder.int8.onnx,
        qwen3-asr-1.7b/        tokenizer/ (both tiers alike)
        qitv-asr-tr-parakeet/  encoder.int8.onnx, decoder.int8.onnx, joiner.int8.onnx,
                               tokens.txt, config.json (NeMo Parakeet TDT int8 files)
            hub/<sha256's first 16>/<name>  (2.16) a newer file of it, from the Hub's latest commit
            attention/         (2.17.10) its attention decoder: features.onnx, frames.int8.onnx,
                               step.int8.onnx, pieces.txt, attention.json
                               (TURKISH_ATTENTION_FILES)
        qitv-mlm-tr-berturk/   model.int8.onnx, vocab.txt, keep.txt (2.17.7: the Turkish spelling
                               model, TURKISH_SPELLING_FILES)
        qitv-mt-milmmt-46-1b/  model.onnx, model.onnx.data, tokenizer.json, config.json
                               (2.10: translation)
            site/              the tokenizers wheel, unpacked (put on sys.path by the translator)
        silero_vad.onnx
        verified.json          what was downloaded whole and checked (sha256), by path
        hub.json               (2.16) our own models' latest commits on the Hub, their files

A download is checked once, when it arrives; `installed()` then trusts verified.json and the
files' sizes. The functions here read the disk a little (a few stats and one small file).
"""

from __future__ import annotations

from dataclasses import dataclass
import functools
import importlib.util
import json
import logging
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import sys
import threading
from typing import Optional

from services.atomic_write import atomic_write

logger = logging.getLogger(__name__)

FOLDER = "ai-captions"
VERIFIED_FILE = "verified.json"
VERIFIED_VERSION = 1

SHERPA_VERSION = "2.0.1"  # the Qwen3-ASR tiers were tested on it
PYTHON_TAG = f"cp{sys.version_info.major}{sys.version_info.minor}"

EXTRACT_TAR_BZ2 = "tar.bz2"  # into the folder, without the archive's top folder
EXTRACT_WHEEL = "wheel"  # a zip, into the runtime folder as pip would install it


class Unsupported(Exception):
    """No sherpa-onnx runtime is pinned for this system, processor or Python."""


@dataclass(frozen=True)
class RemoteFile:
    """One download. `path` is where it goes, relative to its target folder (an archive's
    name while it is downloaded; it's removed once extracted)."""

    url: str
    path: str
    size: int
    sha256: str
    extract: str = ""  # "", EXTRACT_TAR_BZ2 or EXTRACT_WHEEL


@dataclass(frozen=True)
class Tier:
    """A speech model size. `contents` is what an installed tier holds: (path in `folder`,
    size). `label` is the model's size, the same in every language ("0.6B")."""

    name: str
    folder: str
    files: tuple[RemoteFile, ...]
    contents: tuple[tuple[str, int], ...]
    label: str

    @property
    def download_bytes(self) -> int:
        return sum(file.size for file in self.files)


@dataclass(frozen=True)
class Download:
    """A file to fetch into `folder`, and what must be there once it's in place (path in
    `folder`, size or None for any size)."""

    folder: Path
    file: RemoteFile
    contents: tuple[tuple[str, Optional[int]], ...] = ()

    @property
    def target(self) -> Path:
        return self.folder / self.file.path

    def key(self, root: Path) -> str:
        """Its name in verified.json: the target's path under the captions folder."""
        return self.target.relative_to(root).as_posix()


@dataclass(frozen=True)
class ModelPaths:
    """What the captions process loads (sherpa-onnx's OfflineQwen3ASRModelConfig and the
    VAD's model)."""

    conv_frontend: Path
    encoder: Path
    decoder: Path
    tokenizer: Path  # a folder
    vad: Path
    turkish: Path  # the Turkish Parakeet's folder (TURKISH_FILES)
    european: Path  # 2.9.3: Parakeet TDT 0.6B v3's folder (EUROPEAN_FILES)
    cohere: Path  # 2.9.3: Cohere Transcribe's folder (COHERE_FILE, unpacked)
    translation: Path  # 2.10: the translator's folder (TRANSLATION_FILES, and site/)
    # 2.16: the Turkish model's ONNX files as read (the Hub's newer ones: HUB_FILES)
    turkish_encoder: Path
    turkish_decoder: Path
    turkish_joiner: Path
    # 2.17.7: the Turkish spelling model's folder (TURKISH_SPELLING_FILES)
    turkish_spelling: Path = Path()


# ---- what is downloaded -------------------------------------------------------------------

_SHERPA_RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
_MODELSCOPE = "https://modelscope.cn/models/zengshuishui/Qwen3-ASR-onnx/resolve/master/"
_PYPI_FILES = "https://files.pythonhosted.org/packages/"

_SMALL_ARCHIVE = "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2"
SKIPPED_IN_ARCHIVE = ("test_wavs",)  # the release's sample recordings: not needed

SMALL = Tier(
    name="small",
    folder="qwen3-asr-0.6b",
    files=(
        RemoteFile(
            _SHERPA_RELEASE + _SMALL_ARCHIVE,
            _SMALL_ARCHIVE,
            878702423,
            "393f8a14e2f5fb96746aaab342997a40641001fbd5bf9592a080a8329178ee96",
            EXTRACT_TAR_BZ2,
        ),
    ),
    # As the archive above unpacks (measured 2026-11-02).
    contents=(
        ("conv_frontend.onnx", 44148281),
        ("encoder.int8.onnx", 182491662),
        ("decoder.int8.onnx", 755914231),
        ("tokenizer/merges.txt", 1671853),
        ("tokenizer/tokenizer_config.json", 12487),
        ("tokenizer/vocab.json", 2776833),
    ),
    label="0.6B",
)


def _modelscope(path: str, size: int, sha256: str) -> RemoteFile:
    """A file of the ModelScope repository; model_1.7B/x lands as x, tokenizer/ as itself."""
    return RemoteFile(_MODELSCOPE + path, path.removeprefix("model_1.7B/"), size, sha256)


# Sizes and sha256 from ModelScope's API (repo/files?Recursive=true), 2026-11-03.
_LARGE_FILES = (
    _modelscope(
        "model_1.7B/conv_frontend.onnx",
        48080441,
        "fa894a4ba53da6a4238f2a6ca0b09362e505d39cecbd646051b033e2e8d7e2fb",
    ),
    _modelscope(
        "model_1.7B/encoder.int8.onnx",
        314222162,
        "436fbd910a0c8914851e5ac1354e807be9f283d08a5da728adaa609731c41469",
    ),
    _modelscope(
        "model_1.7B/decoder.int8.onnx",
        2037458645,
        "c43c853fa6e97d08365cb8a5502b360b595cd43c00dc60e4d8ca7cc18cad460b",
    ),
    _modelscope(
        "tokenizer/chat_template.json",
        1161,
        "75a8cfca24f00de72d796fbfed6858fc9614ef3dabd8696684cc3bc03a9c58ff",
    ),
    _modelscope(
        "tokenizer/config.json",
        6193,
        "76d3ae4601ce939830b2517f4a6cadb86cc51316c3900af6b020b051c21a478c",
    ),
    _modelscope(
        "tokenizer/merges.txt",
        1671853,
        "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
    ),
    _modelscope(
        "tokenizer/preprocessor_config.json",
        330,
        "45e120a4eda2c20c5d7f2ea9354e63536bf35e27aa573fb7cdf78017b378770d",
    ),
    _modelscope(
        "tokenizer/tokenizer_config.json",
        12487,
        "4942d005604266809309cabc9f4e9cb89ce855d59b14681fdc0e1cc62ea26c4c",
    ),
    _modelscope(
        "tokenizer/vocab.json",
        2776833,
        "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
    ),
)

LARGE = Tier(
    name="large",
    folder="qwen3-asr-1.7b",
    files=_LARGE_FILES,
    contents=tuple((file.path, file.size) for file in _LARGE_FILES),
    label="1.7B",
)

TIERS: dict[str, Tier] = {SMALL.name: SMALL, LARGE.name: LARGE}

VAD = RemoteFile(
    _SHERPA_RELEASE + "silero_vad.onnx",
    "silero_vad.onnx",
    643854,
    "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
)

# QiTV's own Turkish model, qitv-asr-tr-parakeet (CC BY 4.0; NVIDIA Parakeet TDT 0.6B v3
# trained further on Turkish + English speech), its 8-bit sherpa-onnx NeMo TDT files with
# unsigned QUInt8 weights and fp32 depthwise convolutions for non-VNNI x86 parity. Its top-level
# config.json comes too (414 B, unused here): the Hub counts a model's downloads by that file.
_TURKISH_REVISION = (
    "https://huggingface.co/ozankaraali/qitv-asr-tr-parakeet/resolve/"
    "a7b708b9776dad18bb00ada4b087a243e99b9544/"
)
_TURKISH_REPO = _TURKISH_REVISION + "onnx/"
TURKISH_FOLDER = "qitv-asr-tr-parakeet"
TURKISH_FILES = (
    RemoteFile(
        _TURKISH_REPO + "encoder.int8.onnx",
        "encoder.int8.onnx",
        667923028,
        "c497a03ee7b54470abc69f09b4885292a6dde2d16f2b887fc7219166f496367b",
    ),
    RemoteFile(
        _TURKISH_REPO + "decoder.int8.onnx",
        "decoder.int8.onnx",
        7913112,
        "732acc29c3b08860e0f1487da8f85fa28cf09f6166033d980cb26d16a309b369",
    ),
    RemoteFile(
        _TURKISH_REPO + "joiner.int8.onnx",
        "joiner.int8.onnx",
        2418000,
        "80669894f8de7957dc1cba8542e7cc68a94b2fee0e9c3f9587a5a933a34370f8",
    ),
    RemoteFile(
        _TURKISH_REPO + "tokens.txt",
        "tokens.txt",
        24800,
        "726bb9cd3a5ee313d4c6386900655bb5e8441a90cd245a138c5ddbc89c8c49d0",
    ),
    RemoteFile(
        _TURKISH_REVISION + "config.json",
        "config.json",
        414,
        "e8194df793edfd8e90557a28d9750ad1ad789fc33bc078d4c79644866dd514b3",
    ),
)

# 2.17.7: the Turkish spelling model: BERTurk (dbmdz/bert-base-turkish-cased, MIT), a masked
# language model, as an 8-bit ONNX graph that scores a line's pieces
# (scripts/export_tr_spelling.py), with its vocabulary and the attached forms that are never
# split (keep.txt, from the subtitles text the word list is from). services.captions.de_da reads
# with it whether a "de/da" the Turkish model wrote onto a word was said as a word of its own.
# It downloads with the Turkish model (last, and counted in what the question says), but the
# model runs without it: installed() doesn't wait for it, and an install from before it gets it
# alone (TURKISH_SPELLING_KEY).
_TURKISH_SPELLING_REVISION = (
    "https://huggingface.co/ozankaraali/qitv-mlm-tr-berturk/resolve/"
    "31a3ea03d9adebc17063d283063acedaa97db5a7/"
)
TURKISH_SPELLING_FOLDER = "qitv-mlm-tr-berturk"
TURKISH_SPELLING_FILES = (
    RemoteFile(
        _TURKISH_SPELLING_REVISION + "model.int8.onnx",
        "model.int8.onnx",
        136129518,
        "78e237d6ece5bb523af0707b4281ca4a7f77f1d5c620d42e83834b7e828a5757",
    ),
    RemoteFile(
        _TURKISH_SPELLING_REVISION + "vocab.txt",
        "vocab.txt",
        251003,
        "ca72d2012b1e46ed42f5df2dc9675f9da0b37a481601785cb4dff91f67fcca65",
    ),
    RemoteFile(
        _TURKISH_SPELLING_REVISION + "keep.txt",
        "keep.txt",
        96677,
        "539644eca5ec4b0e9eb6a2e194e65b2894d0f5dd911b7881c50ecf61d4e20d5c",
    ),
)

# 2.17.10: the Turkish model's attention decoder (services.captions.parakeet_chain), a second
# writer trained on the same encoder: the sound's features, the decoder in two graphs, its
# pieces and a manifest naming the encoder it reads, 82 MB, from the model's own repository
# into `attention` in the model's folder, the manifest last (the model reads with the decoder
# once that is there). It downloads with the Turkish model, after the spelling model and counted
# in what the question says, and the model runs without it: installed() doesn't wait for it, and
# an install from before it fetches it unasked, with the model's newer files
# (TURKISH_UPDATE_KEY). Pinned, not read from the Hub's latest commit: the decoder reads one
# encoder, the one pinned above, and beside a newer one the model reads as before until a
# release pins a decoder trained on that.
_TURKISH_ATTENTION_REVISION = (
    "https://huggingface.co/ozankaraali/qitv-asr-tr-parakeet/resolve/"
    "5f2c263bbf0305e900204fe1e903884edf8c9913/onnx/attention/"
)
TURKISH_ATTENTION_FOLDER = "attention"
TURKISH_ATTENTION_FILES = (
    RemoteFile(
        _TURKISH_ATTENTION_REVISION + "features.onnx",
        "attention/features.onnx",
        1193219,
        "09fe6db757c7cf7c092149bf38691d583afb42362d397b8c2ff0344998758b45",
    ),
    RemoteFile(
        _TURKISH_ATTENTION_REVISION + "frames.int8.onnx",
        "attention/frames.int8.onnx",
        14257959,
        "64e6b8efa9ce561378058c1605169e6c82b52073a04ff389276bdbfb9475ba79",
    ),
    RemoteFile(
        _TURKISH_ATTENTION_REVISION + "step.int8.onnx",
        "attention/step.int8.onnx",
        66684040,
        "9ebeb90a9dbd0cd27bbc7619c3f2795a25bf107395d6fb0555a5e8f7ba3a58e7",
    ),
    RemoteFile(
        _TURKISH_ATTENTION_REVISION + "pieces.txt",
        "attention/pieces.txt",
        105447,
        "49ff244f3d703c2bd62b238af45b01b0d10b1a75ee66397980fcc03e5db84958",
    ),
    RemoteFile(
        _TURKISH_ATTENTION_REVISION + "attention.json",
        "attention/attention.json",
        263,
        "950f654ccdfdc552016e52dc6c0d8cdaa93c2de7e19c24a2011480600c83040a",
    ),
)


# 2.9.3: NVIDIA's Parakeet TDT 0.6B v3 (CC-BY-4.0), 25 European languages, sherpa-onnx's int8
# export. Sizes and sha256 as Hugging Face served them on 2026-11-04 (revision 2bda32ec, the
# files of sherpa-onnx's asr-models release).
_PARAKEET = (
    "https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/resolve/"
    "2bda32ec70b097a55adaa07d9a7173915b43cc78/"
)
EUROPEAN_FOLDER = "parakeet-tdt-0.6b-v3"
EUROPEAN_FILES = (
    RemoteFile(
        _PARAKEET + "encoder.int8.onnx",
        "encoder.int8.onnx",
        652184281,
        "acfc2b4456377e15d04f0243af540b7fe7c992f8d898d751cf134c3a55fd2247",
    ),
    RemoteFile(
        _PARAKEET + "decoder.int8.onnx",
        "decoder.int8.onnx",
        11845275,
        "179e50c43d1a9de79c8a24149a2f9bac6eb5981823f2a2ed88d655b24248db4e",
    ),
    RemoteFile(
        _PARAKEET + "joiner.int8.onnx",
        "joiner.int8.onnx",
        6355277,
        "3164c13fc2821009440d20fcb5fdc78bff28b4db2f8d0f0b329101719c0948b3",
    ),
    RemoteFile(
        _PARAKEET + "tokens.txt",
        "tokens.txt",
        93939,
        "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
    ),
)


# 2.9.3: Cohere Labs' Cohere Transcribe (Apache-2.0), 14 languages, sherpa-onnx's int8 export,
# one archive of its asr-models release. Size and sha256 as GitHub gives them (2026-11-04).
_COHERE_ARCHIVE = "sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01.tar.bz2"
COHERE_FOLDER = "cohere-transcribe"
COHERE_FILE = RemoteFile(
    _SHERPA_RELEASE + _COHERE_ARCHIVE,
    _COHERE_ARCHIVE,
    1699791751,
    "bd582588d50685a795dcd2807ab77e11361b8312d96c53884682def45ab4206d",
    EXTRACT_TAR_BZ2,
)
# As the archive above unpacks (measured 2026-11-04).
COHERE_CONTENTS: tuple[tuple[str, Optional[int]], ...] = (
    ("encoder.int8.onnx", 3090822),
    ("encoder.int8.onnx.data", 2731503072),
    ("decoder.int8.onnx", 153250705),
    ("tokens.txt", 207437),
)


# 2.10: caption translation, MiLMMT-46-1B (Xiaomi) as an int4 ONNX export with the greedy pick
# inside the graph. Sizes and sha256 as Hugging Face serves them: the weights, the tokenizer and
# config.json at revision 73356cb2 (2.10's, unchanged since), model.onnx at revision 9ce2d29e
# (2.13.2: the lm head runs on the last position only, scripts/edit_translation_graph.py; the
# same tokens, the prompt sooner). Its top-level config.json comes too (1.5 KB, unused here): the
# Hub counts a model's downloads by that file.
_TRANSLATION_REPO = (
    "https://huggingface.co/ozankaraali/qitv-mt-milmmt-46-1b/resolve/"
    "73356cb2ee11aeb7be2b2bbe14e37126612bc66b/"
)
_TRANSLATION_GRAPH_REPO = (
    "https://huggingface.co/ozankaraali/qitv-mt-milmmt-46-1b/resolve/"
    "9ce2d29ea7a806c86200b0c2c1eb6cd93a5585e5/"
)
TRANSLATION_FOLDER = "qitv-mt-milmmt-46-1b"
TRANSLATION_FILES = (
    RemoteFile(
        _TRANSLATION_GRAPH_REPO + "model.onnx",
        "model.onnx",
        295408,
        "40285a45ea7569cbce83217e79d51f3a5c75afb1fac8bcc0ed2193d5f3b32a5f",
    ),
    RemoteFile(
        _TRANSLATION_REPO + "model.onnx.data",
        "model.onnx.data",
        692490752,
        "48ed68e06bc41cd138e7bc5d513b33c1461d735e1dcd5a50d58d057d0eaa6f3d",
    ),
    RemoteFile(
        _TRANSLATION_REPO + "tokenizer.json",
        "tokenizer.json",
        33384567,
        "daab2354f8a74e70d70b4d1f804939b68a8c9624dd06cb7858e52dd8970e9726",
    ),
    RemoteFile(
        _TRANSLATION_REPO + "config.json",
        "config.json",
        1538,
        "221aeaf24f0e52f590f1fa5555366edd78906c75ef79b8bddd2fa192d358f904",
    ),
)
# 2.13.2: files a newer pin replaced that their model still runs with, by their name in
# verified.json: the sha256 and size each had. installed() takes one recorded so as in place,
# missing() still lists it, and its model's key in UPDATES fetches the new one alone, unasked.
SUPERSEDED: dict[str, tuple[str, int]] = {
    # 2.10's graph (revision 73356cb2), whose lm head ran on every position of the prompt
    f"{TRANSLATION_FOLDER}/model.onnx": (
        "e8652dbcd810fb2026255996547c64a2e872f32dcdc290f2f478e3806a4eae30",
        295402,
    ),
}


def _wheel(folder: str, name: str, size: int, sha256: str) -> RemoteFile:
    return RemoteFile(f"{_PYPI_FILES}{folder}/{name}", name, size, sha256, EXTRACT_WHEEL)


# The sherpa-onnx and sherpa-onnx-core 2.0.1 wheels for CPython 3.14, from PyPI's JSON API
# (pypi.org/pypi/<name>/2.0.1/json: urls[].url, size, digests.sha256), 2026-11-03.
_WHEELS: dict[tuple[str, str], tuple[RemoteFile, RemoteFile]] = {
    ("darwin", "x86_64"): (
        _wheel(
            "22/d2/a143da440aed17c3199b41f8eb6290c0f4e883d3a7bfdfd174be529c8950",
            "sherpa_onnx-2.0.1-cp314-cp314-macosx_10_15_x86_64.whl",
            2285637,
            "fa39b674e9c4b8de4a04a12de7e5119fe378f5a3abb76cfd897bc35288a08366",
        ),
        _wheel(
            "6d/69/5e25f0c3aa933d679b0e377516bf9b5649cbc892d688a504096cd68963e6",
            "sherpa_onnx_core-2.0.1-py3-none-macosx_10_15_x86_64.whl",
            10842438,
            "fe43986eff8ccdfbb7fc851ee1b40e6df9869ff14da2de6b70302872e555480d",
        ),
    ),
    ("darwin", "arm64"): (
        _wheel(
            "29/e8/fbaffc8f1965e68812137c9ddade41ee9951c1547d21b3084b42d46da822",
            "sherpa_onnx-2.0.1-cp314-cp314-macosx_11_0_arm64.whl",
            2087413,
            "26ba1d3e9ddd43853fb021999fe83648358fc6d61cd48f8150beb8c3bbc0ed10",
        ),
        _wheel(
            "ec/81/5d7f89b4c3dc64e9100590609d5c168448fc379d89a08c6498aad46b6feb",
            "sherpa_onnx_core-2.0.1-py3-none-macosx_11_0_arm64.whl",
            9518462,
            "82ab505a835e616f568ba6804555969e1b5699341d2b18eb27f0083b068b61ff",
        ),
    ),
    ("win32", "x86_64"): (
        _wheel(
            "26/b0/0d0609ef69dfd690b9b470024eedf0b418262b0d0ef465b98504854e4316",
            "sherpa_onnx-2.0.1-cp314-cp314-win_amd64.whl",
            2241664,
            "4aa2668fa24aa3223bae9d1363aa3274ef2201f2f1560542b6d3c282130a3831",
        ),
        _wheel(
            "68/ea/8f02cc34c19d956697dda2f2c470c14cd6b7af77f3ae855c514a86039b68",
            "sherpa_onnx_core-2.0.1-py3-none-win_amd64.whl",
            16663244,
            "08890e9ea23ed2f59f81d5840c63b6b5cc8674d0f6e48d9069126a848aa0e022",
        ),
    ),
    ("linux", "x86_64"): (
        _wheel(
            "f1/cd/b4b4acf8dec04661bd616f430d76a4043734dc6acf1888be354d1ced58d3",
            "sherpa_onnx-2.0.1-cp314-cp314-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
            4256828,
            "634b9dbdc7f789efa4a3273f8fb94ab0480c9cd5e5be0ca2d9a7f0f090c7da3d",
        ),
        _wheel(
            "9a/4e/d946cc081864c8c242e787a73dd2ea61f861445f3d4207787d873e4dc65d",
            "sherpa_onnx_core-2.0.1-py3-none-manylinux2014_x86_64.whl",
            10544878,
            "f4ee0ab91c4ae596e0e49d7de32522a946295e038a652f1c1884d89014ee4ec2",
        ),
    ),
}
_WHEEL_PYTHON_TAG = "cp314"
# The tokenizers 0.23.3 wheels the translator imports: abi3 (cp310 and later, so any Python that
# runs QiTV), one per system `_WHEELS` covers, from PyPI's JSON API
# (pypi.org/pypi/tokenizers/0.23.3/json: urls[].url, size, digests.sha256), 2026-11-15.
_TOKENIZERS_WHEELS: dict[tuple[str, str], RemoteFile] = {
    ("darwin", "x86_64"): _wheel(
        "aa/2e/4ce5b9716f26e526eff6b0502ebed4ea8d7161f03b3c77617c9f25528e97",
        "tokenizers-0.23.3-cp310-abi3-macosx_10_12_x86_64.whl",
        3148800,
        "9d2b5c97daf61688c2ad1803ca851800feaba50fb68d5821779e9ea5880d968c",
    ),
    ("darwin", "arm64"): _wheel(
        "b2/72/01e49f032bb346e5aaf06c10c74fe8aeec847173adbadd66eb7c53054bf2",
        "tokenizers-0.23.3-cp310-abi3-macosx_11_0_arm64.whl",
        3101381,
        "68649e97d5b43c44c031d8d848874a6eecae8f8fe40ea989aa777a5a83aca716",
    ),
    ("win32", "x86_64"): _wheel(
        "d1/6c/24f074c9a0efb98e61b20aafe6b2641922d5db24e447d5d6daffd9e17555",
        "tokenizers-0.23.3-cp310-abi3-win_amd64.whl",
        2872101,
        "1f0823bb00c5fdc98e487354d54dd55a03848d61a1a0bf29a68c77f24f3b26c3",
    ),
    ("linux", "x86_64"): _wheel(
        "3a/40/6706b82693715581457c6d5423eaa7faae576bb0526c5738a57085eb4449",
        "tokenizers-0.23.3-cp310-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        3396193,
        "376851d22bcf9d650a5c3090bb83e6cf9e895fbf0595369fa4cd43c1f69b5f87",
    ),
}
_TOKENIZERS_CONTENTS: tuple[tuple[str, Optional[int]], ...] = (("tokenizers/__init__.py", None),)
_MACHINES = {"x86_64": "x86_64", "amd64": "x86_64", "x64": "x86_64", "arm64": "arm64"}
# What the main wheel holds once extracted (the core wheel's libraries differ by system).
_RUNTIME_CONTENTS: tuple[tuple[str, Optional[int]], ...] = (("sherpa_onnx/__init__.py", None),)


def runtime_files(
    sys_platform: str = sys.platform,
    machine: str = platform.machine(),
    python_tag: str = PYTHON_TAG,
) -> tuple[RemoteFile, ...]:
    """The sherpa-onnx wheels for a system (`sys.platform`), a processor
    (`platform.machine()`) and a Python ("cp314"); Unsupported when none is pinned."""
    system = "linux" if sys_platform.startswith("linux") else sys_platform
    wheels = _WHEELS.get((system, _MACHINES.get(machine.lower(), machine.lower())))
    if wheels is None or python_tag != _WHEEL_PYTHON_TAG:
        raise Unsupported(f"no sherpa-onnx runtime for {sys_platform} {machine} {python_tag}")
    return wheels


def tokenizers_file(
    sys_platform: str = sys.platform, machine: str = platform.machine()
) -> RemoteFile:
    """The tokenizers wheel for a system and a processor; Unsupported when none is pinned."""
    system = "linux" if sys_platform.startswith("linux") else sys_platform
    wheel = _TOKENIZERS_WHEELS.get((system, _MACHINES.get(machine.lower(), machine.lower())))
    if wheel is None:
        raise Unsupported(f"no tokenizers wheel for {sys_platform} {machine}")
    return wheel


def runtime_folder_name(python_tag: str = PYTHON_TAG) -> str:
    """The runtime's folder, named for its version and Python: another QiTV Python, or a later
    sherpa-onnx, downloads its own beside it."""
    return f"runtime-{SHERPA_VERSION}-{python_tag}"


# ---- where ------------------------------------------------------------------------------


def captions_root() -> Path:
    """`<config dir>/ai-captions` (QITV_CONFIG_DIR, the portable folder or the system's), or
    QITV_CAPTIONS_DIR: AI captions' files kept elsewhere (a check that reuses a download)."""
    elsewhere = os.environ.get("QITV_CAPTIONS_DIR", "")
    if elsewhere:
        return Path(elsewhere)
    from services.config_manager import ConfigManager

    # Where config.json goes depends on nothing a ConfigManager loads: no config is read.
    config_path = ConfigManager.__new__(ConfigManager)._get_config_path()
    return Path(config_path).parent / FOLDER


def _root(root: Optional[Path]) -> Path:
    return captions_root() if root is None else Path(root)


@functools.cache
def sherpa_importable() -> bool:
    """This Python imports sherpa_onnx already (a source run with it installed)."""
    try:
        return importlib.util.find_spec("sherpa_onnx") is not None
    except ImportError, ValueError:
        return False


@functools.cache
def tokenizers_importable() -> bool:
    """This Python imports `tokenizers` already (a source run with it installed)."""
    try:
        return importlib.util.find_spec("tokenizers") is not None
    except ImportError, ValueError:
        return False


def runtime_dir(root: Optional[Path] = None) -> Optional[Path]:
    """The folder to put on the captions process's sys.path; None when this Python imports
    sherpa_onnx already."""
    if sherpa_importable():
        return None
    return _root(root) / runtime_folder_name()


def available() -> bool:
    """AI captions can run here: a runtime is pinned for this computer, or Python has one."""
    if sherpa_importable():
        return True
    try:
        runtime_files()
    except Unsupported:
        return False
    return True


def model_paths(tier: str, root: Optional[Path] = None) -> ModelPaths:
    base = _root(root)
    folder = base / TIERS[tier].folder
    turkish = _read(TURKISH_KEY, base)  # 2.16: its encoder and decoder as read
    folder_tr = base / TURKISH_FOLDER
    return ModelPaths(
        conv_frontend=folder / "conv_frontend.onnx",
        encoder=folder / "encoder.int8.onnx",
        decoder=folder / "decoder.int8.onnx",
        tokenizer=folder / "tokenizer",
        vad=base / VAD.path,
        turkish=base / TURKISH_FOLDER,
        european=base / EUROPEAN_FOLDER,
        cohere=base / COHERE_FOLDER,
        translation=base / TRANSLATION_FOLDER,
        turkish_encoder=turkish.get(TURKISH_ENCODER, folder_tr / TURKISH_ENCODER),
        turkish_decoder=turkish.get(TURKISH_DECODER, folder_tr / TURKISH_DECODER),
        turkish_joiner=turkish.get(TURKISH_JOINER, folder_tr / TURKISH_JOINER),
        turkish_spelling=base / TURKISH_SPELLING_FOLDER,
    )


def _read(key: str, base: Path) -> dict[str, Path]:
    """2.16: where each file of a HUB_FILES key is read from, by its pin's path: the set in
    place (`in_place`), else where its pins go (nothing here yet)."""
    used = in_place(key, base) or _hub_set(key, base, {})
    return {pin.path: d.target for pin, d in zip(_pins(key), used)}


# ---- what is in place -------------------------------------------------------------------

_verified_lock = threading.Lock()


def read_verified(root: Optional[Path] = None) -> dict[str, str]:
    """verified.json's records: a download's key → the sha256 it was checked against."""
    path = _root(root) / VERIFIED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning("The AI captions record could not be read: %s", e)
        return {}
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return {}
    return {str(key): str(value) for key, value in files.items()}


def mark_verified(root: Path, key: str, sha256: str) -> None:
    """Record a download as whole and checked (written whole, never half)."""
    with _verified_lock:
        files = read_verified(root)
        files[key] = sha256
        _write_verified(root, files)


def forget_verified(root: Path, keys: list[str]) -> None:
    """2.16: the records of files removed (hub/'s older ones)."""
    with _verified_lock:
        files = read_verified(root)
        if not any(key in files for key in keys):
            return
        for key in keys:
            files.pop(key, None)
        _write_verified(root, files)


def _write_verified(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"version": VERIFIED_VERSION, "files": files}, indent=1, sort_keys=True)
    with atomic_write(str(root / VERIFIED_FILE)) as f:
        f.write(body.encode("utf-8"))


def has_contents(folder: Path, contents: tuple[tuple[str, Optional[int]], ...]) -> bool:
    """Each (path, size) is in `folder`, at that size (None: any)."""
    for path, size in contents:
        try:
            found = (folder / path).stat()
        except OSError:
            return False
        if size is not None and found.st_size != size:
            return False
    return True


# 2.9.6: the specialists, each downloaded once a language it writes is wanted (the owner: the
# question said 43 MB, 832 MB or 2.3 GB, and all 3.3-4.8 GB came at once, whatever was watched)
TURKISH_KEY, EUROPEAN_KEY, COHERE_KEY = "turkish", "european", "cohere"
SPECIALISTS = (TURKISH_KEY, EUROPEAN_KEY, COHERE_KEY)
# 2.10: caption translation, downloaded once translating is wanted (not a speech specialist:
# `full_size` leaves it out)
TRANSLATION_KEY = "translation"
# 2.17.7: the Turkish spelling model alone (TURKISH_SPELLING_FILES: an install from before it)
TURKISH_SPELLING_KEY = "turkish_spelling"
# 2.12.1: what a specialist's download brings beside its model, which the model runs without:
# `needed` lists it after the model's files, `installed` doesn't wait for it
EXTRAS = {TURKISH_KEY: TURKISH_SPELLING_KEY}
# 2.13.2: the translation model's model.onnx alone (an install from before 2.13.2 has 2.10's:
# SUPERSEDED)
TRANSLATION_UPDATE_KEY = "translation_update"
# 2.16: the newer files of our own models that the Hub's latest commit has (HUB_FILES) and an
# install with older ones (the pins, or an earlier commit's) fetches unasked; 2.17.10: and the
# Turkish model's attention decoder, which an install from before it lacks
# (TURKISH_ATTENTION_FILES)
TURKISH_UPDATE_KEY = "turkish_update"
# 2.13.2: a model's key → the key that fetches the new pins of its SUPERSEDED files; 2.16: or
# the Hub's newer files of it
UPDATES = {TRANSLATION_KEY: TRANSLATION_UPDATE_KEY, TURKISH_KEY: TURKISH_UPDATE_KEY}


# ---- 2.16: our own models' newest files, from the Hub's latest commit -------------------------
#
# The pins above are what a QiTV release was tested with. Our own repositories can be newer:
# services.captions.hub looks up a repository's latest commit (at most once a day, while AI
# captions are used) and records, in hub.json, the size and sha256 the Hub gives each file QiTV
# reads from it (HUB_FILES; only files kept in LFS, whose sha256 the Hub states). A key's files
# are then those, where they differ from its pins: a fresh download fetches them instead, an
# install with the pins (or an earlier commit's) keeps reading what it has until all of the
# key's newer files are here and checked (TURKISH_UPDATE_KEY fetches them unasked), and from its
# next load reads them. They land in the model's folder, in hub/<sha256's first 16>/<name>: the
# pinned files stay where they are, so an older QiTV on the same computer (a release beside a
# source run) reads its own as before, never downloading them again. hub/ keeps only the files
# in use and the newest (settle_hub). A file at a path QiTV reads stays a drop-in for every QiTV
# that reads it (the LM's λ and β are in its output); a change needing new code goes elsewhere.

HUB_FILE = "hub.json"
HUB_VERSION = 1
HUB_FOLDER = "hub"
HUB_SITE = "https://huggingface.co/"
TURKISH_REPO_ID = "ozankaraali/qitv-asr-tr-parakeet"


@dataclass(frozen=True)
class HubFile:
    """A file QiTV reads from one of our repositories: its path there, and its pin's path in
    the model's folder."""

    repo: str
    path: str
    local: str


TURKISH_ENCODER = "encoder.int8.onnx"
TURKISH_DECODER = "decoder.int8.onnx"
TURKISH_JOINER = "joiner.int8.onnx"
# By download key; a key's files change together (Parakeet's encoder, decoder and joiner are read
# as one model).
HUB_FILES: dict[str, tuple[HubFile, ...]] = {
    TURKISH_KEY: (
        HubFile(TURKISH_REPO_ID, "onnx/" + TURKISH_ENCODER, TURKISH_ENCODER),
        HubFile(TURKISH_REPO_ID, "onnx/" + TURKISH_DECODER, TURKISH_DECODER),
        HubFile(TURKISH_REPO_ID, "onnx/" + TURKISH_JOINER, TURKISH_JOINER),
    ),
}
HUB_UPDATES = {TURKISH_UPDATE_KEY: (TURKISH_KEY,)}  # what each update key fetches
_HUB_FOLDERS = {TURKISH_KEY: TURKISH_FOLDER}


def _pins(key: str) -> tuple[RemoteFile, ...]:
    """Every file of a HUB_FILES key, as pinned."""
    return TURKISH_FILES if key == TURKISH_KEY else ()


def hub_repos() -> tuple[str, ...]:
    """The repositories services.captions.hub looks up."""
    return tuple(dict.fromkeys(f.repo for files in HUB_FILES.values() for f in files))


def hub_paths(repo: str) -> tuple[str, ...]:
    """The files QiTV reads from `repo`, by their path there."""
    return tuple(f.path for files in HUB_FILES.values() for f in files if f.repo == repo)


_SHA256 = frozenset("0123456789abcdef")
_hub_lock = threading.Lock()  # hub.json's writers: the check and a download's end


def is_sha256(text: object) -> bool:
    return isinstance(text, str) and len(text) == 64 and set(text) <= _SHA256


def is_commit(text: object) -> bool:
    return isinstance(text, str) and len(text) == 40 and set(text) <= _SHA256


def _entry(raw: object) -> Optional[dict]:
    """A repository's record ({"commit", "files": {path: (size, sha256)}}), checked; None if it
    isn't one."""
    if not isinstance(raw, dict) or not is_commit(raw.get("commit")):
        return None
    files = {}
    listed = raw.get("files")
    for name, value in listed.items() if isinstance(listed, dict) else ():
        if (
            isinstance(value, (list, tuple))
            and len(value) == 2
            and type(value[0]) is int
            and value[0] > 0
            and is_sha256(value[1])
        ):
            files[str(name)] = (value[0], value[1])
    return {"commit": raw["commit"], "files": files}


def read_hub(root: Optional[Path] = None) -> dict:
    """hub.json, checked: {"checked": when the Hub was asked (s), "repos": {repo: the latest
    commit's record}, "kept": {key: the record of the commit whose files of the key are here,
    the last that came whole}}; what isn't well formed is left out (all empty without the file)."""
    empty: dict = {"checked": 0, "repos": {}, "kept": {}}
    path = _root(root) / HUB_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    except (OSError, ValueError) as e:
        logger.warning("AI captions: the record of the models' newest files is unreadable: %s", e)
        return empty
    if not isinstance(data, dict) or data.get("version") != HUB_VERSION:
        return empty
    hub: dict = {"checked": data.get("checked"), "repos": {}, "kept": {}}
    if not isinstance(hub["checked"], (int, float)):
        hub["checked"] = 0
    for part, known in (("repos", hub_repos()), ("kept", tuple(HUB_FILES))):
        raw = data.get(part)
        for name, value in raw.items() if isinstance(raw, dict) else ():
            entry = _entry(value)
            if entry is not None and name in known:
                hub[part][name] = entry
    return hub


def _write_hub(root: Path, hub: dict) -> None:
    def plain(entry: dict) -> dict:
        files = {name: [size, sha] for name, (size, sha) in entry["files"].items()}
        return {"commit": entry["commit"], "files": files}

    body = {
        "version": HUB_VERSION,
        "checked": int(hub["checked"]),
        "repos": {name: plain(entry) for name, entry in hub["repos"].items()},
        "kept": {name: plain(entry) for name, entry in hub["kept"].items()},
    }
    root.mkdir(parents=True, exist_ok=True)
    with atomic_write(str(root / HUB_FILE)) as f:
        f.write(json.dumps(body, indent=1, sort_keys=True).encode("utf-8"))


def record_hub(root: Path, checked: float, repos: dict[str, dict]) -> bool:
    """The Hub's answer (services.captions.hub): each repository's latest record, the time
    asked. A model whose files of the commit it replaces are all here is kept by that commit
    first (a download that ended before it could say so). True when a commit's files differ
    from what was recorded."""
    with _hub_lock:
        hub = read_hub(root)
        hub["kept"] = _kept_now(root, hub, read_verified(root))
        changed = any(
            hub["repos"].get(name, {}).get("files") != entry["files"]
            for name, entry in repos.items()
        )
        hub["repos"].update(repos)
        hub["checked"] = checked
        _write_hub(root, hub)
    return changed


def _kept_now(base: Path, hub: dict, verified: dict[str, str]) -> dict:
    """hub's kept records, with each model whose latest commit's files are all here kept by
    that commit (none for a commit whose files are the pins: nothing of hub/ is read then)."""
    kept = dict(hub["kept"])
    for key in HUB_FILES:
        record = _records(key, hub)[0]
        if not record or not _whole(_hub_set(key, base, record), base, verified):
            continue
        entry = record[_key_repo(key)]
        pins = {pin.path: pin for pin in _pins(key)}
        pinned = {
            f.path: (pins[f.local].size, pins[f.local].sha256)
            for f in HUB_FILES[key]
            if f.local in pins
        }
        mine = {path: value for path, value in entry["files"].items() if path in pinned}
        if all(mine.get(path, pin) == pin for path, pin in pinned.items()):
            kept.pop(key, None)
        else:
            kept[key] = {"commit": entry["commit"], "files": mine}
    return kept


def keep_hub(root: Optional[Path] = None) -> None:
    """A model whose latest commit's files are all here is kept by that commit (the download
    worker says so as its files land, even when a later one fails)."""
    base = _root(root)
    with _hub_lock:
        hub = read_hub(base)
        kept = _kept_now(base, hub, read_verified(base))
        if kept != hub["kept"]:
            hub["kept"] = kept
            _write_hub(base, hub)


def _key_repo(key: str) -> str:
    return HUB_FILES[key][0].repo


def _records(key: str, hub: dict) -> list[dict]:
    """The records `key`'s files may be read by, newest first: the latest commit's, the kept
    commit's, the pins (an empty record)."""
    repo = _key_repo(key)
    records = [{repo: hub["repos"][repo]}] if repo in hub["repos"] else []
    if key in hub["kept"]:
        records.append({repo: hub["kept"][key]})
    return records + [{}]


def _hub_file(record: dict, file: HubFile, pinned: RemoteFile) -> RemoteFile:
    """`file` as `record` (repo → its record) has it: its pin where the record has nothing
    else."""
    entry = record.get(file.repo)
    found = entry["files"].get(file.path) if entry else None
    if entry is None or found is None or found == (pinned.size, pinned.sha256):
        return pinned
    size, sha = found
    name = PurePosixPath(pinned.path).name
    return RemoteFile(
        f"{HUB_SITE}{file.repo}/resolve/{entry['commit']}/{file.path}",
        f"{HUB_FOLDER}/{sha[:16]}/{name}",
        size,
        sha,
    )


def _hub_set(key: str, base: Path, record: dict) -> list[Download]:
    """All of `key`'s files as `record` has them (the pins for {}), as downloads into its
    folder."""
    folder = base / _HUB_FOLDERS[key]
    by_local = {f.local: f for f in HUB_FILES[key]}
    downloads = []
    for pin in _pins(key):
        hubbed = by_local.get(pin.path)
        file = _hub_file(record, hubbed, pin) if hubbed is not None else pin
        downloads.append(Download(folder, file, ((file.path, file.size),)))
    return downloads


def _latest(key: str, base: Path, hub: dict) -> list[Download]:
    return _hub_set(key, base, _records(key, hub)[0])


def _whole(downloads: list[Download], base: Path, verified: dict[str, str]) -> bool:
    return all(
        verified.get(d.key(base)) == d.file.sha256 and has_contents(d.folder, d.contents)
        for d in downloads
    )


def _in_place(key: str, base: Path, hub: dict, verified: dict[str, str]) -> Optional[list]:
    for record in _records(key, hub):
        downloads = _hub_set(key, base, record)
        if _whole(downloads, base, verified):
            return downloads
    return None


def in_place(key: str, root: Optional[Path] = None) -> Optional[list[Download]]:
    """The files of a HUB_FILES key that are read: the latest commit's when all are here and
    checked, else the kept commit's, else the pins' (an update waits); None when none are."""
    base = _root(root)
    return _in_place(key, base, read_hub(base), read_verified(base))


def _hub_update(key: str, base: Path) -> list[Download]:
    """What an update key fetches: for each model it covers that's here with older files, the
    latest commit's it lacks (nothing for one that isn't here: its own download brings them).
    2.17.10: and what the model reads beside its own files that isn't here (`_beside`)."""
    hub, verified = read_hub(base), read_verified(base)
    downloads: list[Download] = []
    for model in HUB_UPDATES[key]:
        if _in_place(model, base, hub, verified) is None:
            continue
        latest = _latest(model, base, hub)
        wanted = ([] if _whole(latest, base, verified) else latest) + _beside(model, base)
        downloads += [
            d
            for d in wanted
            if verified.get(d.key(base)) != d.file.sha256 or not has_contents(d.folder, d.contents)
        ]
    return downloads


def _beside(key: str, base: Path) -> list[Download]:
    """2.17.10: what a model reads from its own folder beside its files, and runs without: the
    Turkish model's attention decoder."""
    if key != TURKISH_KEY:
        return []
    folder = base / TURKISH_FOLDER
    return [Download(folder, file, ((file.path, file.size),)) for file in TURKISH_ATTENTION_FILES]


def hub_in_use(root: Optional[Path] = None) -> frozenset[Path]:
    """The hub/ folders the models read now (a download spares them: `settle_hub`)."""
    base = _root(root)
    hub, verified = read_hub(base), read_verified(base)
    used = (_in_place(key, base, hub, verified) or [] for key in HUB_FILES)
    return frozenset(d.target.parent for downloads in used for d in downloads)


def settle_hub(root: Optional[Path] = None, spare: frozenset[Path] = frozenset()) -> None:
    """After a download: each model whose latest commit's files all came is kept by that commit
    (read by it even once a newer one is recorded, until that one's files come too); then hub/'s
    files that no model reads, no latest commit has (in place or on their way: a ".part"
    resumes) and `spare` doesn't name (what was read as the download began: a captions process
    may be starting with it; a later download removes it) go, with their records (one in use, as
    a running model's on Windows, stays till a later time)."""
    base = _root(root)
    with _hub_lock:
        hub, verified = read_hub(base), read_verified(base)
        kept = _kept_now(base, hub, verified)
        if kept != hub["kept"]:
            hub["kept"] = kept
            _write_hub(base, hub)
        keep: set[Path] = set(spare)
        folders: set[Path] = set()
        for key in HUB_FILES:
            folders.add(base / _HUB_FOLDERS[key] / HUB_FOLDER)
            for downloads in (_latest(key, base, hub), _in_place(key, base, hub, verified) or []):
                keep.update(d.target.parent for d in downloads)
    gone: list[str] = []
    for folder in folders:
        try:
            versions = [p for p in folder.iterdir() if p.is_dir() and p not in keep]
        except OSError:
            continue
        for version in versions:
            files = [p.relative_to(base).as_posix() for p in version.rglob("*") if p.is_file()]
            try:
                shutil.rmtree(version)
            except OSError as e:
                logger.info("AI captions: an older model file stays for now: %s", e)
                continue
            gone += files
    if gone:
        forget_verified(base, gone)


def needed(key: str, root: Optional[Path] = None) -> list[Download]:
    """What `key` needs to run, in download order. A tier ("small", "large"): the runtime
    (unless this Python has one), the VAD and Qwen's files, what captions need to start. A
    specialist (`SPECIALISTS`): its own files, then its `EXTRAS`' and what it reads beside them
    (`_beside`: 2.17.10, the Turkish model's attention decoder). Unsupported without a runtime
    for this computer. 2.16: our own models' files as the Hub's latest commit has them (HUB_FILES);
    an update key (HUB_UPDATES), the newer files an install with older ones lacks."""
    base = _root(root)
    if key == TRANSLATION_KEY:
        return _translation(base)
    if key == TRANSLATION_UPDATE_KEY:
        return [d for d in _translation_files(base) if d.key(base) in SUPERSEDED]
    if key in HUB_UPDATES:
        return _hub_update(key, base)
    if key == TURKISH_SPELLING_KEY:
        folder = base / TURKISH_SPELLING_FOLDER
        return [
            Download(folder, file, ((file.path, file.size),)) for file in TURKISH_SPELLING_FILES
        ]
    if key in SPECIALISTS:
        extra = EXTRAS.get(key)
        beside = (needed(extra, base) if extra else []) + _beside(key, base)
        return _specialist(key, base) + beside
    downloads: list[Download] = []
    runtime = runtime_dir(base)
    if runtime is not None:
        main, core = runtime_files()
        downloads.append(Download(runtime, main, _RUNTIME_CONTENTS))
        downloads.append(Download(runtime, core))
    downloads.append(Download(base, VAD, ((VAD.path, VAD.size),)))
    info = TIERS[key]
    folder = base / info.folder
    for file in info.files:
        if file.extract == EXTRACT_TAR_BZ2:
            downloads.append(Download(folder, file, info.contents))
        else:
            downloads.append(Download(folder, file, ((file.path, file.size),)))
    return downloads


def full_size(tier: str, root: Optional[Path] = None) -> int:
    """Bytes the tier and every language's own model take in all, here or not (what the first
    question says AI captions may come to). Unsupported as `needed`."""
    keys = (tier, *SPECIALISTS)
    return sum(d.file.size for key in keys for d in needed(key, root))


def _specialist(key: str, base: Path) -> list[Download]:
    if key == COHERE_KEY:
        return [Download(base / COHERE_FOLDER, COHERE_FILE, COHERE_CONTENTS)]
    if key == TURKISH_KEY:
        return _latest(TURKISH_KEY, base, read_hub(base))
    return [
        Download(base / EUROPEAN_FOLDER, file, ((file.path, file.size),)) for file in EUROPEAN_FILES
    ]


def _translation(base: Path) -> list[Download]:
    """The model's files and, unless this Python imports tokenizers, its wheel unpacked into
    the model's `site` folder (the translator puts that on sys.path); Unsupported when no wheel
    suits this computer."""
    downloads = _translation_files(base)
    if not tokenizers_importable():
        folder = base / TRANSLATION_FOLDER
        downloads.append(Download(folder / "site", tokenizers_file(), _TOKENIZERS_CONTENTS))
    return downloads


def _translation_files(base: Path) -> list[Download]:
    folder = base / TRANSLATION_FOLDER
    return [Download(folder, file, ((file.path, file.size),)) for file in TRANSLATION_FILES]


def missing(tier: str, root: Optional[Path] = None) -> list[Download]:
    """What a download of the tier must still fetch (nothing once `installed`); Unsupported
    as `needed`."""
    base = _root(root)
    verified = read_verified(base)
    return [
        download
        for download in needed(tier, base)
        if verified.get(download.key(base)) != download.file.sha256
        or not has_contents(download.folder, download.contents)
    ]


def installed(tier: str, root: Optional[Path] = None) -> bool:
    """The tier, the VAD and the runtime are in place: each downloaded whole, checked, and
    each file present at its size. False where no runtime suits this computer. A specialist
    is in place without its `EXTRAS` (2.17.7: the Turkish model without its spelling model).
    2.13.2: a model is in place with a file a newer pin replaced, as it was (SUPERSEDED: 2.10's
    translation graph translates until the new one is here); its UPDATES key is not. 2.16: a
    HUB_FILES key is in place with the latest commit's files or with its pins (`in_place`)."""
    try:
        base = _root(root)
        if tier in HUB_FILES:
            return in_place(tier, base) is not None
        left = missing(tier, base)
        extra = EXTRAS.get(tier)
        if left and extra is not None:
            beside = needed(extra, base)
            left = [download for download in left if download not in beside]
        if left and tier not in UPDATES.values():
            verified = read_verified(base)
            left = [download for download in left if not _as_it_was(download, base, verified)]
        return not left
    except Unsupported:
        return False


def _as_it_was(download: Download, base: Path, verified: dict[str, str]) -> bool:
    """`download`'s file is the one its pin replaced (SUPERSEDED): recorded as checked, and at
    its size, or at the new one's (the moment between the new file's swap and its record)."""
    key = download.key(base)
    old = SUPERSEDED.get(key)
    if old is None or verified.get(key) != old[0]:
        return False
    return _file_size(download.target) in (old[1], download.file.size)


def download_size(tier: str, root: Optional[Path] = None) -> int:
    """Bytes the tier's download still fetches (what the question card says): a file already
    here whole (an archive a cancel left before it was unpacked) or in part (its ".part", which
    resumes) isn't fetched again. 0 says nothing is fetched, not that the tier is `installed`.
    Unsupported as `needed`."""
    total = 0
    for download in missing(tier, root):
        size, target = download.file.size, download.target
        have = _file_size(target)
        if have != size:
            have = min(size, _file_size(target.with_name(target.name + ".part")))
        total += size - have
    return total


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def space_used(root: Optional[Path] = None) -> int:
    """Bytes AI captions take on disk, unfinished downloads included (not the CPU score the
    tier keeps there: nothing downloaded, nothing for Settings to tell or delete)."""
    total = 0
    base = _root(root)
    for folder, _dirs, files in os.walk(base):
        for name in files:
            if name in ("speed.json", HUB_FILE) and Path(folder) == base:
                continue  # (2.16: nor what the Hub said: nothing downloaded)
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def delete_all(root: Optional[Path] = None) -> None:
    """Remove everything AI captions downloaded (call it while nothing downloads or runs)."""
    base = _root(root)
    with _hub_lock, _verified_lock:
        shutil.rmtree(base, ignore_errors=True)
    if base.exists():
        logger.warning("Some AI captions files could not be deleted")
