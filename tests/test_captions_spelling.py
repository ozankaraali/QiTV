"""2.17.7: the Turkish spelling model in the captions process (services.captions.worker): it is
loaded beside the Turkish model, every Turkish line passes it while there is time, and the run's
log line says what it did. The reading itself: tests/test_captions_de_da.py."""

import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

from test_captions_skipped import bare_run, sound

from services.captions import worker
from services.captions.streaming import FIRST_WORD_S


class _Reader:
    """A spelling model that writes "muhtaçta" apart and counts as services.captions.de_da's."""

    def __init__(self):
        self.asked = []
        self.befores = []
        self.checked = self.split = 0

    def fix(self, text, until=None, before=""):
        self.asked.append((text, until))
        self.befores.append(before)
        self.checked += 1
        if "muhtaçta" not in text:
            return text
        self.split += 1
        return text.replace("muhtaçta", "muhtaç da")


def model_with(spelling: Any = None, turkish: Any = True) -> Any:
    """worker._Model without its speech models: only what the spelling takes."""
    model: Any = object.__new__(worker._Model)
    model.turkish = object() if turkish else None
    model.spelling = spelling
    model._known = SimpleNamespace(common=lambda word: word == "muhtaç")
    return model


class ModelTests(unittest.TestCase):
    def test_the_folder_is_loaded_with_the_word_list_s_common_words(self):
        model = model_with()
        reader = _Reader()
        with mock.patch.object(worker.de_da, "load", return_value=reader) as load:
            model.use_spelling("/models/qitv-mlm-tr-berturk")
        load.assert_called_once_with(Path("/models/qitv-mlm-tr-berturk"), model._known.common)
        self.assertIs(model.spelling, reader)

    def test_without_the_word_list_every_stem_is_taken_for_a_word(self):
        model = model_with()
        model._known = None
        with mock.patch.object(worker.de_da, "load", return_value=_Reader()) as load:
            model.use_spelling("/models/spelling")
        load.assert_called_once_with(Path("/models/spelling"), None)

    def test_nothing_is_loaded_without_a_folder_or_without_the_turkish_model(self):
        with mock.patch.object(worker.de_da, "load", side_effect=AssertionError("loaded")):
            for folder in (None, ""):
                model = model_with()
                model.use_spelling(folder)
                self.assertIsNone(model.spelling)
            model = model_with(turkish=False)  # (Qwen writes Turkish: its lines are its own)
            model.use_spelling("/models/spelling")
            self.assertIsNone(model.spelling)

    def test_one_that_is_loaded_is_not_loaded_again(self):
        reader = _Reader()
        model = model_with(reader)
        with mock.patch.object(worker.de_da, "load", side_effect=AssertionError("loaded")):
            model.use_spelling("/models/spelling")
        self.assertIs(model.spelling, reader)

    def test_a_folder_that_gives_no_reader_leaves_lines_as_written(self):
        model = model_with()
        with mock.patch.object(worker.de_da, "load", return_value=None):
            model.use_spelling("/models/spelling")
        self.assertIsNone(model.spelling)
        self.assertEqual(
            model.spelled("Kimseye de muhtaçta değildik.", None), "Kimseye de muhtaçta değildik."
        )
        self.assertEqual((model.weighed(), model.apart()), (0, 0))

    def test_a_line_passes_the_reader_with_its_time(self):
        reader = _Reader()
        model = model_with(reader)
        self.assertEqual(
            model.spelled("Kimseye de muhtaçta değildik.", 12.5), "Kimseye de muhtaç da değildik."
        )
        self.assertEqual(model.spelled("Evde kimse yok.", None, "Evet."), "Evde kimse yok.")
        self.assertEqual(reader.befores, ["", "Evet."])  # the line said before it, if any
        self.assertEqual(
            reader.asked, [("Kimseye de muhtaçta değildik.", 12.5), ("Evde kimse yok.", None)]
        )
        self.assertEqual((model.weighed(), model.apart()), (2, 1))

    def test_a_reader_that_fails_is_dropped_and_the_line_stays_as_written(self):
        reader = _Reader()
        reader.fix = mock.Mock(side_effect=RuntimeError("bad allocation"))
        model = model_with(reader)
        with self.assertLogs("services.captions.worker", "WARNING") as logs:
            self.assertEqual(model.spelled("Babamda geldi.", None), "Babamda geldi.")
        self.assertIn("RuntimeError: bad allocation", logs.records[0].getMessage())
        self.assertIsNone(model.spelling)
        with self.assertNoLogs("services.captions.worker", "WARNING"):
            self.assertEqual(model.spelled("Babamda geldi.", None), "Babamda geldi.")
        reader.fix.assert_called_once()


class LoadTests(unittest.TestCase):
    """The load's spec names the spelling model's folder once it is here."""

    def load(self, reader_cls: Any = None, **extra: Any) -> Any:
        stream = SimpleNamespace(
            result=SimpleNamespace(text="Good evening."),
            set_option=lambda key, value: None,
            accept_waveform=lambda rate, samples: None,
        )
        qwen = SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda stream: None)
        fake = SimpleNamespace(
            OfflineRecognizer=SimpleNamespace(from_qwen3_asr=lambda **_: qwen),
            VadModelConfig=lambda: SimpleNamespace(silero_vad=SimpleNamespace()),
            VadModel=SimpleNamespace(create=lambda config: SimpleNamespace(is_speech=bool)),
        )
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        spec = {"model": dict.fromkeys(("conv_frontend", "encoder", "decoder", "tokenizer"), "x")}
        spec.update(vad="vad.onnx", turkish=folder, **extra)

        class Parakeet:
            def __init__(
                self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None
            ):
                self.known = known

            def warm(self):
                pass

        self.known = SimpleNamespace(common=lambda word: True)
        with (
            mock.patch.dict(os.environ, {"QITV_TURKISH_PARAKEET_DIR": ""}),
            mock.patch.dict(sys.modules, {"sherpa_onnx": fake}),
            mock.patch.object(worker, "ParakeetReader", reader_cls or Parakeet),
            mock.patch.object(worker.known_words, "load", return_value=self.known),
        ):
            return worker._Model(spec)

    def test_the_spelling_model_is_loaded_beside_the_turkish_model(self):
        reader = _Reader()
        with mock.patch.object(worker.de_da, "load", return_value=reader) as load:
            model = self.load(turkish_spelling="/models/qitv-mlm-tr-berturk")
        load.assert_called_once_with(Path("/models/qitv-mlm-tr-berturk"), self.known.common)
        self.assertIs(model.spelling, reader)
        self.assertIsNotNone(model.turkish)

    def test_a_load_without_it_reads_turkish_as_before(self):
        with mock.patch.object(worker.de_da, "load", side_effect=AssertionError("loaded")):
            for extra in ({}, {"turkish_spelling": None}):
                model = self.load(**extra)
                self.assertIsNone(model.spelling)
                self.assertIsNotNone(model.turkish)

    def test_a_turkish_model_that_does_not_load_has_no_spelling_model_either(self):
        class Broken:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("no such file")

        with (
            mock.patch.object(worker.de_da, "load", side_effect=AssertionError("loaded")),
            self.assertLogs("services.captions.worker", "WARNING"),
        ):
            model = self.load(Broken, turkish_spelling="/models/spelling")
        self.assertIsNone(model.turkish)
        self.assertIsNone(model.spelling)


class RunTests(unittest.TestCase):
    def run_with(self, reader: Any, position: float = 0.0, rate: Any = None) -> Any:
        run = bare_run()
        run.model.spelling = reader
        run.model.spelled = lambda text, until, before="": reader.fix(text, until, before)
        run.model.weighed = lambda: reader.checked
        run.model.apart = lambda: reader.split
        run.viewer = [position] if rate is None else [position, rate]
        return run

    def test_a_line_has_until_shortly_before_the_picture_gets_to_its_first_word(self):
        reader = _Reader()
        run = self.run_with(reader, position=100.0)
        before = time.monotonic()
        self.assertEqual(run._spelled("Babam da muhtaçta.", 104.0, 106.0), "Babam da muhtaç da.")
        after = time.monotonic()
        [(text, until)] = reader.asked
        self.assertEqual(text, "Babam da muhtaçta.")
        left = 104.0 + FIRST_WORD_S - 100.0 - worker.SPELLING_MARGIN_S
        self.assertGreaterEqual(until, before + left)
        self.assertLessEqual(until, after + left)

    def test_a_picture_that_plays_faster_leaves_less_time(self):
        reader = _Reader()
        run = self.run_with(reader, position=100.0, rate=2.0)
        before = time.monotonic()
        run._spelled("Evde.", 104.0, 106.0)
        after = time.monotonic()
        left = (104.0 + FIRST_WORD_S - 100.0) / 2.0 - worker.SPELLING_MARGIN_S
        self.assertGreaterEqual(reader.asked[0][1], before + left)
        self.assertLessEqual(reader.asked[0][1], after + left)
        # (slower than 1x is counted as 1x: the line may be wanted sooner than it seems)
        run.viewer[1] = 0.5
        run._spelled("Evde.", 104.0, 106.0)
        self.assertLessEqual(reader.asked[1][1], time.monotonic() + 4.0)

    def test_a_line_the_picture_is_at_already_gets_a_time_that_is_up(self):
        reader = _Reader()
        run = self.run_with(reader, position=110.0)
        run._spelled("Evde.", 104.0, 106.0)
        self.assertLess(reader.asked[0][1], time.monotonic())  # (the reader then reads nothing)

    def test_the_line_before_as_it_showed_is_read_with_a_line_that_follows_it(self):
        reader = _Reader()
        run = self.run_with(reader)
        run._spelled("Kimseye de muhtaçta değildik.", 10.0, 12.0)
        run._spelled("Evde kimse yok.", 12.4, 14.0)  # 0.4 s after it
        run._spelled("Babam geldi.", 14.0 + worker.SPELLING_CONTEXT_S, 26.0)  # just in time
        run._spelled("Sonra evde.", 26.1 + worker.SPELLING_CONTEXT_S, 40.0)  # long after
        self.assertEqual(worker.SPELLING_CONTEXT_S, 10.0)
        self.assertEqual(
            reader.befores,
            ["", "Kimseye de muhtaç da değildik.", "Evde kimse yok.", ""],  # (as it showed)
        )

    def test_without_a_spelling_model_the_line_is_as_written(self):
        run = bare_run()  # (its model has none)
        self.assertEqual(run._spelled("Babamda geldi.", 1.0, 2.0), "Babamda geldi.")
        run.model.spelling = None
        run.model.spelled = mock.Mock(side_effect=AssertionError("asked"))
        self.assertEqual(run._spelled("Babamda geldi.", 1.0, 2.0), "Babamda geldi.")
        bare: Any = object.__new__(worker._Run)  # (a run without a model: a test's)
        self.assertEqual(bare._spelled("Babamda geldi.", 1.0, 2.0), "Babamda geldi.")

    def test_the_turkish_writer_s_lines_pass_the_spelling_model(self):
        reader = _Reader()
        run = self.run_with(reader)
        sent: list = []
        run.link = SimpleNamespace(send=sent.append)
        lines = [("kimseye de muhtaçta değildik.", 1.0, 3.0), ("yirmi sekiz kişi evde.", 5.0, 7.0)]
        run.writer = SimpleNamespace(
            push=lambda at, floats: None,
            work=lambda: lines,
            reserve=0.0,
            cutter=SimpleNamespace(brief=0),
        )
        run.blocks.put((0.0, sound(1)))
        run.blocks.put(None)
        with self.assertLogs("services.captions.worker", logging.DEBUG):
            run._stream()
        captions = [m for m in sent if m[0] == "caption"]
        self.assertEqual(
            [m[4] for m in captions], ["Kimseye de muhtaç da değildik.", "28 kişi evde."]
        )
        # after the capital and the numbers: the line as it would have shown
        self.assertEqual(
            [text for text, _until in reader.asked],
            ["Kimseye de muhtaçta değildik.", "28 kişi evde."],
        )
        self.assertEqual(reader.befores, ["", "Kimseye de muhtaç da değildik."])

    def test_the_run_s_log_line_says_what_the_spelling_model_did(self):
        reader = _Reader()
        reader.checked, reader.split = 4, 1  # (an earlier run's: the model is the process's)
        run = self.run_with(reader)
        run._before.update(weighed=4, apart=1)
        run._take(0.0, sound(30))
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        self.assertEqual(logs.records[0].getMessage(), "AI captions: run 3, 30 s of sound: 0 lines")
        reader.checked, reader.split = 7, 2
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        self.assertEqual(
            logs.records[0].getMessage(),
            "AI captions: run 3, 30 s of sound: 0 lines; “de/da” read on 3 words, 1 written apart",
        )

    def test_a_model_that_came_during_the_run_counts_from_nothing(self):
        run = bare_run()  # (no spelling model as the run began)
        self.assertEqual((run._before["weighed"], run._before["apart"]), (0, 0))
        reader = _Reader()
        reader.checked = 1
        run.model.weighed = lambda: reader.checked
        run.model.apart = lambda: reader.split
        run._take(0.0, sound(30))
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        self.assertIn("“de/da” read on 1 word, 0 written apart", logs.records[0].getMessage())


class CommandTests(unittest.TestCase):
    def test_a_spelling_model_that_came_since_the_load_is_loaded_beside_the_commands(self):
        used: list = []
        threads: list = []

        class Model:
            def __init__(self, spec):
                pass

            def use_spelling(self, folder):
                used.append(folder)

        class Thread:
            def __init__(self, target=None, args=(), name="", daemon=False):
                self.target, self.args, self.name, self.daemon = target, args, name, daemon
                threads.append(self)

            def start(self):
                self.target(*self.args)

        messages = iter(
            [
                ("turkish_spelling", "/models/early"),  # (before a model: nothing to tell)
                ("load", {}),
                ("turkish_spelling", "/models/qitv-mlm-tr-berturk"),
                ("quit",),
            ]
        )
        link = SimpleNamespace(
            conn=SimpleNamespace(recv=lambda: next(messages)), send=lambda message: None
        )
        with (
            mock.patch.object(worker, "_Model", Model),
            mock.patch.object(worker.threading, "Thread", Thread),
        ):
            worker._serve(link)
        self.assertEqual(used, ["/models/qitv-mlm-tr-berturk"])
        [thread] = [t for t in threads if t.name == "qitv-captions-spelling"]
        self.assertTrue(thread.daemon)


if __name__ == "__main__":
    unittest.main()
