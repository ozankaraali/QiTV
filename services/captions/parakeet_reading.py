"""Parakeet TDT reader with native word-level timestamps (services.captions).

Wraps sherpa-onnx's OfflineRecognizer.from_transducer(..., model_type="nemo_transducer") so both
the Turkish Parakeet TDT model and the European specialist share one clean loader, and exposes
per-word acoustic timestamps reconstructed from TDT's `tokens`, `timestamps`, and `durations`.
"""

from __future__ import annotations

from array import array
import logging
from pathlib import Path
import re
from typing import Any, Optional, Sequence

from services.captions import guards
from services.captions.streaming import Word

logger = logging.getLogger(__name__)

FRAME_S = 0.08  # Parakeet FastConformer 8x subsampling on 10 ms mel frames
EMISSION_OFFSET_S = 0.16  # 2-frame FastConformer-TDT emission latency back to acoustic onset
_INTERRUPTION = re.compile(r"\s*--\s*")


def load_transducer(
    sherpa_onnx: Any,
    folder: Path,
    *,
    threads: int = 2,
    decoding_method: str = "greedy_search",
    files: Optional[dict[str, str | Path]] = None,
) -> Any:
    """Load an int8 NeMo Parakeet TDT transducer from `folder` (with optional Hub overrides)."""
    overrides = files or {}
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(overrides.get("encoder") or folder / "encoder.int8.onnx"),
        decoder=str(overrides.get("decoder") or folder / "decoder.int8.onnx"),
        joiner=str(overrides.get("joiner") or folder / "joiner.int8.onnx"),
        tokens=str(overrides.get("tokens") or folder / "tokens.txt"),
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


class ParakeetReader:
    """Offline NeMo Parakeet TDT reader exposing both text and native word-timestamp decoding."""

    def __init__(
        self,
        sherpa_onnx: Any,
        folder: Path,
        *,
        threads: int = 2,
        decoding_method: str = "greedy_search",
        files: Optional[dict[str, str | Path]] = None,
    ) -> None:
        self._rec = load_transducer(
            sherpa_onnx, folder, threads=threads, decoding_method=decoding_method, files=files
        )
        # 2026-12-11: readings with words in them that the guards dropped whole (a credit, a
        # loop nobody spoke): the run's log says how many, Settings' detailed log each one
        self.guarded = 0

    def warm(self) -> None:
        stream = self._rec.create_stream()
        stream.accept_waveform(16000, array("f", bytes(16000 * 4)))
        self._rec.decode_stream(stream)

    def _decode_result(self, samples: array) -> Any:
        stream = self._rec.create_stream()
        stream.accept_waveform(16000, samples)
        self._rec.decode_stream(stream)
        return stream.result

    def transcribe(self, samples: array, width: Optional[int] = None) -> str:
        res = self._decode_result(samples)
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

    def _guarded(self, raw: str) -> None:
        """A reading that gave no words: counted when the model had written some."""
        if not guards.blank(raw):
            self.guarded += 1
            logger.debug("AI captions: the guards dropped a reading: %r", " ".join(raw.split()))
