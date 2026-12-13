"""2.17.8: listening again at doubted words in the captions process (services.captions.worker
and the Turkish reader): the rule is made beside the spelling model, every Turkish line passes
it while there is time, with the run's sound, and the run's log line says what it did. The rule
itself: tests/test_captions_doubt.py."""

from array import array
import logging
import os
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

from test_captions_second_reading import Runtime, listed, reader as turkish_reader, reading
from test_captions_skipped import bare_run, sound

from services.captions import doubt, worker
from services.captions.parakeet_reading import EMISSION_OFFSET_S
from services.captions.streaming import FIRST_WORD_S, Word

RATE = 16000


class _Check:
    """The rule as the worker asks it: writes "mutlu" for "mutsuz", counts as doubt.Doubt."""

    def __init__(self) -> None:
        self.asked: list = []
        self.afters: list = []
        self.listened = self.replaced = 0

    def fix(self, text, first, end, listen, until=None, before="", after=""):
        self.asked.append((text, first, end, until, before))
        self.afters.append(after)
        self.listen = listen
        if "mutsuz" not in text:
            return text
        self.listened += 1
        self.replaced += 1
        return text.replace("mutsuz", "mutlu")


def model_with(check: Any = None, turkish: Any = True) -> Any:
    """worker._Model without its speech models: only what listening again takes."""
    model: Any = object.__new__(worker._Model)
    model.turkish = object() if turkish is True else turkish
    model.spelling = None
    model.doubt = check
    model._known = listed()
    return model


class ReadAfterTests(unittest.TestCase):
    def test_the_window_is_read_after_silence_and_its_words_count_from_its_start(self):
        runtime = Runtime(reading("bugün hava güzel", start=1.0, step=0.5))
        reader = turkish_reader(runtime, None)
        window = array("f", [0.5]) * (2 * RATE)
        words = reader.read_after(window, 0.6)
        self.assertEqual(runtime.heard, [round(0.6 * RATE) + 2 * RATE])  # (silence, then it)
        self.assertEqual([w.text for w in words], ["bugün", "hava", "güzel"])
        # said 1.0 s into what was read: 0.4 s into the window (less the model's own lateness)
        self.assertAlmostEqual(words[0].start, 1.0 - 0.6 - EMISSION_OFFSET_S, places=3)

    def test_the_second_reading_of_a_word_nobody_has_reads_the_same_way(self):
        runtime = Runtime(reading("bugün hava çük güzel"), reading("bugün hava çok güzel"))
        reader = turkish_reader(runtime, listed())
        with mock.patch.object(
            type(reader), "read_after", autospec=True, side_effect=type(reader).read_after
        ) as read_after:
            words = reader.transcribe_words(sound(4), 0.0)
        self.assertEqual(" ".join(w.text for w in words), "bugün hava çok güzel")
        self.assertEqual(read_after.call_count, 1)


class ModelTests(unittest.TestCase):
    def spelling(self, each: Any = lambda pieces, places: []) -> Any:
        return SimpleNamespace(tokenizer="its tokenizer", scorer=SimpleNamespace(each=each))

    def test_the_rule_is_made_beside_the_spelling_model(self):
        model = model_with()
        spelling = self.spelling()
        with mock.patch.object(worker.de_da, "load", return_value=spelling):
            model.use_spelling("/models/spelling")
        self.assertIsInstance(model.doubt, doubt.Doubt)
        self.assertEqual(model.doubt._tokenizer, "its tokenizer")
        self.assertIs(model.doubt._each, spelling.scorer.each)
        self.assertIs(model.doubt._known, model._known)

    def test_no_rule_without_the_word_list_a_scorer_of_pieces_or_with_the_switch_off(self):
        model = model_with()
        model._known = None
        with mock.patch.object(worker.de_da, "load", return_value=self.spelling()):
            model.use_spelling("/models/spelling")
        self.assertIsNone(model.doubt)
        model = model_with()
        plain = SimpleNamespace(tokenizer="t", scorer=lambda pieces, places: 0.0)
        with mock.patch.object(worker.de_da, "load", return_value=plain):
            model.use_spelling("/models/spelling")
        self.assertIsNone(model.doubt)
        model = model_with()
        with mock.patch.object(worker.de_da, "load", return_value=None):  # (it did not load)
            model.use_spelling("/models/spelling")
        self.assertIsNone(model.doubt)
        model = model_with()
        with mock.patch.dict(os.environ, {doubt.SWITCH: "off"}):
            with mock.patch.object(worker.de_da, "load", return_value=self.spelling()):
                model.use_spelling("/models/spelling")
        self.assertIsNone(model.doubt)
        self.assertIsNotNone(model.spelling)  # ("de/da" is read all the same)

    def test_a_line_passes_the_rule_with_its_times_and_the_line_before(self):
        check = _Check()
        reader = SimpleNamespace(read_after=lambda samples, lead: [])
        model = model_with(check, reader)
        got = model.listened(
            "o çok mutsuz oldu", 10.3, 12.0, lambda lo, hi: None, 99.0, "Evet.", "sonra gittik"
        )
        self.assertEqual(got, "o çok mutlu oldu")
        self.assertEqual(check.asked, [("o çok mutsuz oldu", 10.3, 12.0, 99.0, "Evet.")])
        self.assertEqual(check.afters, ["sonra gittik"])
        self.assertEqual((model.relistened(), model.reheard()), (1, 1))

    def test_listening_reads_the_run_s_sound_after_silence_and_places_its_words(self):
        check = _Check()
        read: list = []

        def read_after(samples, lead):
            read.append((len(samples), lead))
            return [Word("çok", 0, 0, 0.5, 0.9), Word("mutlu", 1, 1, 0.9, 1.6)]

        wanted: list = []

        def run_sound(lo, hi):
            wanted.append((lo, hi))
            return 8.25, sound(3)  # (it begins a little later than asked)

        model = model_with(check, SimpleNamespace(read_after=read_after))
        model.listened("o çok mutsuz oldu", 10.3, 12.0, run_sound, None)
        words = check.listen(8.0, 13.0)
        self.assertEqual(wanted, [(8.0, 13.0)])
        self.assertEqual(read, [(3 * RATE, doubt.LEAD_S)])
        self.assertEqual(words, [("çok", 8.75, 9.15), ("mutlu", 9.15, 9.85)])

    def test_sound_that_is_not_here_is_nothing_to_listen_to(self):
        check = _Check()
        model = model_with(check, SimpleNamespace(read_after=lambda samples, lead: 1 / 0))
        model.listened("o çok mutsuz oldu", 10.3, 12.0, lambda lo, hi: None, None)
        self.assertIsNone(check.listen(8.0, 13.0))

    def test_without_the_rule_or_a_reader_that_reads_again_the_line_is_as_written(self):
        model = model_with(None, SimpleNamespace(read_after=lambda samples, lead: []))
        self.assertEqual(model.listened("mutsuz oldu", 1.0, 2.0, None, None), "mutsuz oldu")
        check = _Check()
        model = model_with(check, object())  # (Moonshine: it has no second reading)
        self.assertEqual(model.listened("mutsuz oldu", 1.0, 2.0, None, None), "mutsuz oldu")
        self.assertEqual(check.asked, [])

    def test_a_rule_that_fails_is_dropped_and_the_line_stays_as_first_heard(self):
        check = SimpleNamespace(fix=mock.Mock(side_effect=RuntimeError("no session")))
        model = model_with(check, SimpleNamespace(read_after=lambda samples, lead: []))
        with self.assertLogs("services.captions.worker", logging.WARNING) as logs:
            got = model.listened("o çok mutsuz oldu", 1.0, 2.0, None, None)
        self.assertEqual(got, "o çok mutsuz oldu")
        self.assertIsNone(model.doubt)
        self.assertIn("listening again at doubted words failed", logs.output[0])
        self.assertIn("RuntimeError: no session", logs.output[0])
        self.assertEqual((model.relistened(), model.reheard()), (0, 0))


class RunTests(unittest.TestCase):
    def run_with(self, check: Any, position: float = 0.0) -> Any:
        run = bare_run()
        run.model.doubt = check
        run.model.listened = check.fix
        run.model.relistened = lambda: check.listened
        run.model.reheard = lambda: check.replaced
        run.viewer = [position]
        return run

    def test_a_line_has_until_shortly_before_the_picture_gets_to_its_first_word(self):
        check = _Check()
        run = self.run_with(check, position=100.0)
        with mock.patch.object(worker.time, "monotonic", return_value=5000.0):
            got = run._listened("o çok mutsuz oldu", 104.0, 104.3, 106.0, "the sound")
        self.assertEqual(got, "o çok mutlu oldu")
        ((text, first, end, until, before),) = check.asked
        self.assertEqual((text, first, end, before), ("o çok mutsuz oldu", 104.3, 106.0, ""))
        # (as the "de/da" reading's, less what that reading is left)
        self.assertAlmostEqual(
            until,
            5000.0 + 4.0 + FIRST_WORD_S - worker.SPELLING_MARGIN_S - worker.LISTENING_LEAVES_S,
        )
        self.assertEqual(check.listen, "the sound")

    def test_the_line_shown_before_is_read_with_it(self):
        check = _Check()
        run = self.run_with(check)
        run._shown = ("Bugün eve geldik.", 9.0)
        run._listened("o çok mutsuz oldu", 10.0, 10.3, 12.0, None)
        run._listened("sonra gittik", 9.1 + worker.SPELLING_CONTEXT_S, 20.0, 21.0, None)
        self.assertEqual([asked[4] for asked in check.asked], ["Bugün eve geldik.", ""])

    def test_without_the_rule_the_line_is_as_written(self):
        run = bare_run()
        self.assertEqual(
            run._listened("o çok mutsuz oldu", 1.0, 1.3, 2.0, None), "o çok mutsuz oldu"
        )
        run = object.__new__(worker._Run)  # (a run built without its model)
        self.assertEqual(
            run._listened("o çok mutsuz oldu", 1.0, 1.3, 2.0, None), "o çok mutsuz oldu"
        )

    def test_the_turkish_writer_s_lines_are_listened_to_before_they_are_dressed(self):
        check = _Check()
        run = self.run_with(check)
        sent: list = []
        run.link = SimpleNamespace(send=sent.append)
        lines = [("o çok mutsuz oldu.", 1.0, 3.0), ("yirmi sekiz kişi evde.", 5.0, 7.0)]
        run.writer = SimpleNamespace(
            push=lambda at, floats: None,
            work=lambda: lines,
            ahead=lambda: ["sonra", "biz"],
            reserve=0.0,
            cutter=SimpleNamespace(brief=0),
        )
        run.blocks.put((0.0, sound(4)))
        run.blocks.put((4.0, sound(4)))
        run.blocks.put(None)
        with self.assertLogs("services.captions.worker", logging.DEBUG):
            run._stream()
        captions = [m for m in sent if m[0] == "caption"]
        self.assertEqual([m[4] for m in captions], ["O çok mutlu oldu.", "28 kişi evde."])
        # as the model wrote them (no capital, no figures yet), their words said from
        # FIRST_WORD_S after the line's start
        self.assertEqual(
            [asked[:3] for asked in check.asked],
            [
                ("o çok mutsuz oldu.", 1.0 + FIRST_WORD_S, 3.0),
                ("yirmi sekiz kişi evde.", 5.0 + FIRST_WORD_S, 7.0),
            ],
        )
        # each is read with what follows it: the next line, and after the last one what the
        # writer has read past it
        self.assertEqual(check.afters, ["yirmi sekiz kişi evde.", "sonra biz"])
        # and the sound the writer got is there to listen to
        begin, samples = check.listen(0.5, 6.0)
        self.assertEqual((begin, len(samples)), (0.5, round(5.5 * RATE)))

    def test_a_writer_that_does_not_say_what_is_ahead_gives_nothing_after_the_last_line(self):
        check = _Check()
        run = self.run_with(check)
        run.link = SimpleNamespace(send=lambda message: None)
        run.writer = SimpleNamespace(
            push=lambda at, floats: None,
            work=lambda: [("o çok mutsuz oldu.", 1.0, 3.0)],
            reserve=0.0,
            cutter=SimpleNamespace(brief=0),
        )
        run.blocks.put((0.0, sound(4)))
        run.blocks.put(None)
        with self.assertLogs("services.captions.worker", logging.DEBUG):
            run._stream()
        self.assertEqual(check.afters, [""])

    def test_a_piece_s_line_is_listened_to_in_the_piece_s_own_sound(self):
        # (the Turkish model reading pieces: after its growing writer failed)
        from services.captions.pieces import Piece

        check = _Check()
        run = self.run_with(check)
        sent: list = []
        run.link = SimpleNamespace(send=sent.append)

        texts = ["o çok mutsuz oldu", ""]

        def decode(samples: array, language: str, fast: bool = False) -> str:
            if len(texts) == 1:
                run.stopped.set()  # (the piece after it ends the test)
            return texts.pop(0)

        run.model.has_model, run.model.recognizer = True, object()
        run.model.decode, run.model.wrote = decode, lambda: "Parakeet"
        run.model.turkish = object()
        run.language = worker.TURKISH
        run.pieces.put(Piece(20.0, 23.0, sound(3), 0.9))
        run.pieces.put(Piece(30.0, 32.0, sound(2), 0.9))
        run._recognize()
        self.assertEqual([m[4] for m in sent if m[0] == "caption"], ["O çok mutlu oldu"])
        self.assertEqual([asked[:3] for asked in check.asked], [("o çok mutsuz oldu", 20.0, 23.0)])
        begin, samples = check.listen(19.0, 22.0)  # (only what the piece has)
        self.assertEqual((begin, len(samples)), (20.0, 2 * RATE))

    def test_the_run_s_log_line_says_how_often_it_listened_again(self):
        check = _Check()
        check.listened, check.replaced = 5, 2  # (an earlier run's: the model is the process's)
        run = self.run_with(check)
        run._before.update(relistened=5, reheard=2)
        run._take(0.0, sound(30))
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        self.assertEqual(logs.records[0].getMessage(), "AI captions: run 3, 30 s of sound: 0 lines")
        check.listened, check.replaced = 9, 3
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        self.assertEqual(
            logs.records[0].getMessage(),
            "AI captions: run 3, 30 s of sound: 0 lines; listened again at doubted words 4 times, "
            "1 word replaced",
        )


if __name__ == "__main__":
    unittest.main()
