"""Tests for Parakeet TDT reader and native-timestamp live captioning."""

from __future__ import annotations

from array import array
from pathlib import Path
from types import SimpleNamespace
import unittest

from services.captions.growing import GrowingWriter
from services.captions.parakeet_reading import (
    EMISSION_OFFSET_S,
    ParakeetReader,
    clean_parakeet_text,
    words_from_tokens,
)
from services.captions.pieces import RATE, WINDOW
from services.captions.streaming import FIRST_WORD_S, Word


class _FakeStream:
    def __init__(self, result: object) -> None:
        self.result = result
        self.samples: list[float] = []

    def accept_waveform(self, sr: int, samples: object) -> None:
        assert sr == 16000
        self.samples = list(samples)  # type: ignore[arg-type]


class _FakeRecognizer:
    def __init__(self, result: object) -> None:
        self._result = result
        self.calls = 0

    def create_stream(self) -> _FakeStream:
        return _FakeStream(self._result)

    def decode_stream(self, stream: _FakeStream) -> None:
        self.calls += 1


class _FakeSherpa:
    def __init__(self, result: object) -> None:
        self.recognizer = _FakeRecognizer(result)
        self.kwargs: dict = {}

    @property
    def OfflineRecognizer(self) -> object:
        parent = self

        class _OR:
            @staticmethod
            def from_transducer(**kwargs: object) -> _FakeRecognizer:
                parent.kwargs = dict(kwargs)
                return parent.recognizer

        return _OR


class ParakeetTokensTests(unittest.TestCase):
    def test_merges_subwords_and_punctuation_with_offset(self) -> None:
        tokens = [" Vallahi", " bil", "la", "hi", " bak", ","]
        timestamps = [0.08, 0.56, 0.72, 0.80, 0.96, 1.12]
        durations = [0.16, 0.16, 0.08, 0.08, 0.16, 0.08]
        words = words_from_tokens(tokens, timestamps, durations, offset=10.0)
        self.assertEqual([w.text for w in words], ["Vallahi", "billahi", "bak,"])
        self.assertAlmostEqual(words[0].start, 10.0, places=3)
        self.assertAlmostEqual(words[0].end, 10.16, places=3)
        self.assertAlmostEqual(words[1].start, 10.56 - EMISSION_OFFSET_S, places=3)
        self.assertAlmostEqual(words[1].end, 10.80, places=3)
        self.assertAlmostEqual(words[2].start, 10.96 - EMISSION_OFFSET_S, places=3)
        self.assertAlmostEqual(words[2].end, 11.12, places=3)

    def test_standalone_space_token_starts_new_word(self) -> None:
        # SentencePiece token 13 ("▁" -> " ") between words must not glue them together.
        tokens = [" iyi", " ", "gün", "ler", "▁", "Hyundai"]
        timestamps = [0.2, 0.4, 0.48, 0.64, 0.8, 0.88]
        words = words_from_tokens(tokens, timestamps)
        self.assertEqual([w.text for w in words], ["iyi", "günler", "Hyundai"])

    def test_normalizes_double_hyphen_interruption(self) -> None:
        tokens = [" Koku", " et", "tiy", "se", "--", " Hayır."]
        timestamps = [0.1, 0.4, 0.5, 0.6, 0.7, 1.0]
        words = words_from_tokens(tokens, timestamps)
        self.assertEqual([w.text for w in words], ["Koku", "ettiyse—", "Hayır."])
        self.assertEqual(clean_parakeet_text("ettiyse-- Hayır."), "ettiyse — Hayır.")

    def test_missing_durations_use_one_frame_floor(self) -> None:
        words = words_from_tokens([" Merhaba"], [0.5], [])
        self.assertEqual(len(words), 1)
        self.assertAlmostEqual(words[0].start, 0.5 - EMISSION_OFFSET_S, places=3)
        self.assertAlmostEqual(words[0].end, 0.5, places=3)

    def test_guards_drop_false_captions_and_loops(self) -> None:
        self.assertEqual(words_from_tokens([" Abone", " ol", "."], [0.1, 0.3, 0.4]), [])
        loop_toks = [" evet"] * 12
        self.assertEqual(words_from_tokens(loop_toks, [i * 0.1 for i in range(12)]), [])


class ParakeetReaderTests(unittest.TestCase):
    def test_reader_passes_expected_transducer_args_and_decodes_words(self) -> None:
        res = SimpleNamespace(
            text="Merhaba dünya.",
            tokens=[" Merhaba", " dünya", "."],
            timestamps=[0.2, 0.6, 0.9],
            durations=[0.24, 0.24, 0.08],
        )
        sherpa = _FakeSherpa(res)
        reader = ParakeetReader(sherpa, Path("/tmp/pk"), threads=2)
        self.assertEqual(sherpa.kwargs["model_type"], "nemo_transducer")
        self.assertEqual(sherpa.kwargs["num_threads"], 2)
        self.assertTrue(str(sherpa.kwargs["encoder"]).endswith("/tmp/pk/encoder.int8.onnx"))
        reader.warm()
        words = reader.transcribe_words(array("f", [0.0] * 16000), offset=5.0)
        self.assertEqual([w.text for w in words], ["Merhaba", "dünya."])
        self.assertAlmostEqual(words[0].start, 5.2 - EMISSION_OFFSET_S, places=3)
        self.assertAlmostEqual(words[1].end, 5.90, places=3)
        self.assertEqual(reader.transcribe(array("f", [0.0] * 16000)), "Merhaba dünya.")


class TimedGrowingWriterTests(unittest.TestCase):
    def test_uses_native_word_timestamps_instead_of_lookback_start(self) -> None:
        # 2 s of "speech" (windows 0..62) followed by 1.5 s of silence to finish the piece.
        # Actual speech onset reported by Parakeet is 1.1 s into the clip (not 0.0 s).
        step_s = WINDOW / RATE
        speech_windows = int(2.0 / step_s)
        silence_windows = int(1.5 / step_s)
        flags = [True] * speech_windows + [False] * silence_windows
        idx = [0]

        def is_speech(_w: array) -> bool:
            i = idx[0]
            idx[0] += 1
            return flags[i] if i < len(flags) else False

        def decode_words(_samples: array, offset: float) -> list[Word]:
            return [
                Word("Selam,", 0, 0, offset + 1.1, offset + 1.4),
                Word("nasılsın?", 1, 1, offset + 1.45, offset + 1.9),
            ]

        viewer = [0.0]
        now = [100.0]
        writer = GrowingWriter(
            lambda _s: "",
            is_speech,
            lambda _w: True,
            viewer,
            clock=lambda: now[0],
            decode_words=decode_words,
            min_speech_share=0.05,
        )
        chunk = array("f", [0.0] * (len(flags) * WINDOW))
        lines = writer.feed(10.0, chunk)
        self.assertEqual(len(lines), 1)
        text, start, end = lines[0]
        self.assertEqual(text, "Selam, nasılsın?")
        # Native onset 11.1 s minus FIRST_WORD_S (0.3 s) = 10.8 s (not 9.7 s from piece start!)
        self.assertAlmostEqual(start, 11.1 - FIRST_WORD_S, places=2)
        self.assertAlmostEqual(end, 11.9, places=2)

    def test_back_to_back_timed_sentences_lead_by_first_word_s(self) -> None:
        step_s = WINDOW / RATE
        flags = [True] * int(2.5 / step_s) + [False] * int(1.5 / step_s)
        idx = [0]

        def is_speech(_w: array) -> bool:
            i = idx[0]
            idx[0] += 1
            return flags[i] if i < len(flags) else False

        def decode_words(_samples: array, offset: float) -> list[Word]:
            return [
                Word("Merhaba.", 0, 0, offset + 0.5, offset + 1.0),
                Word("Nasılsın?", 1, 1, offset + 1.1, offset + 1.8),
            ]

        writer = GrowingWriter(
            lambda _s: "",
            is_speech,
            lambda _w: True,
            [0.0],
            clock=lambda: 100.0,
            decode_words=decode_words,
            min_speech_share=0.05,
        )
        lines = writer.feed(10.0, array("f", [0.0] * (len(flags) * WINDOW)))
        self.assertEqual([t for t, _, _ in lines], ["Merhaba.", "Nasılsın?"])
        # Second line shows at cue.start + FIRST_WORD_S == 11.1 s (not delayed to 11.4 s).
        self.assertAlmostEqual(lines[1][1], 11.1 - FIRST_WORD_S, places=2)

    def test_larger_margin_emits_ongoing_utterance_well_ahead_of_picture(self) -> None:
        # Continuous speech (no pause): with margin_s=2.5, ready words are emitted when the
        # picture is still ~2 s away rather than waiting until ~0.8 s before display.
        step_s = WINDOW / RATE
        viewer = [7.5]
        now = [100.0]

        def decode_words(_samples: array, offset: float) -> list[Word]:
            return [
                Word("İlk", 0, 0, offset + 0.1, offset + 0.4),
                Word("cümle.", 1, 1, offset + 0.45, offset + 0.9),
                Word("devam", 2, 2, offset + 1.2, offset + 1.6),
                Word("ediyor", 3, 3, offset + 1.7, offset + 2.2),
            ]

        writer = GrowingWriter(
            lambda _s: "",
            lambda _w: True,
            lambda _w: True,
            viewer,
            clock=lambda: now[0],
            decode_words=decode_words,
            min_speech_share=0.05,
            margin_s=2.5,
        )
        # Picture moving normally at t=7.5 -> 7.6, ~2.1 s before shows (9.7): reads and emits early.
        lines = writer.feed(10.0, array("f", [0.0] * int(2.0 / step_s) * WINDOW))
        viewer[0] = 7.6
        lines += writer.feed(12.0, array("f", [0.0] * int(1.0 / step_s) * WINDOW))
        self.assertEqual([t for t, _, _ in lines], ["İlk cümle."])
        self.assertLess(viewer[0], lines[0][1] + FIRST_WORD_S - 1.5)

    def test_low_speech_share_whispered_line_is_kept_for_parakeet(self) -> None:
        # 20% speech windows across one utterance (< default 0.30, >= Parakeet 0.05): kept for
        # Parakeet, dropped for Moonshine's default threshold.
        step_s = WINDOW / RATE
        flags = [True] * 2 + [False] * 16 + [True] * 2 + [False] * int(1.5 / step_s)
        for min_share, expected in ((0.30, 0), (0.05, 1)):
            idx = [0]

            def is_speech(_w: array, _idx: list[int] = idx) -> bool:
                i = _idx[0]
                _idx[0] += 1
                return flags[i] if i < len(flags) else False

            writer = GrowingWriter(
                lambda _s: "Fısıltı.",
                is_speech,
                lambda _w: True,
                [0.0],
                clock=lambda: 100.0,
                decode_words=(
                    (lambda _s, off: [Word("Fısıltı.", 0, 0, off + 0.05, off + 0.4)])
                    if min_share == 0.05
                    else None
                ),
                min_speech_share=min_share,
            )
            lines = writer.feed(0.0, array("f", [0.0] * (len(flags) * WINDOW)))
            self.assertEqual(len(lines), expected, f"min_share={min_share}")

    def test_load_transducer_honors_hub_file_overrides(self) -> None:
        from pathlib import Path
        from types import SimpleNamespace

        from services.captions.parakeet_reading import load_transducer

        seen: dict = {}

        def fake_from_transducer(**kwargs: object) -> str:
            seen.update(kwargs)
            return "rec"

        fake = SimpleNamespace(
            OfflineRecognizer=SimpleNamespace(from_transducer=fake_from_transducer)
        )
        rec = load_transducer(
            fake,
            Path("/models/tr"),
            threads=3,
            files={
                "encoder": "/models/tr/hub/abc/encoder.int8.onnx",
                "joiner": "/models/tr/hub/def/joiner.int8.onnx",
            },
        )
        self.assertEqual(rec, "rec")
        self.assertEqual(seen["encoder"], "/models/tr/hub/abc/encoder.int8.onnx")
        self.assertEqual(seen["decoder"], str(Path("/models/tr/decoder.int8.onnx")))
        self.assertEqual(seen["joiner"], "/models/tr/hub/def/joiner.int8.onnx")
        self.assertEqual(seen["tokens"], str(Path("/models/tr/tokens.txt")))
        self.assertEqual(seen["num_threads"], 3)
        self.assertEqual(seen["model_type"], "nemo_transducer")


if __name__ == "__main__":
    unittest.main()
