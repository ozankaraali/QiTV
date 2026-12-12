"""2026-12-12: the Turkish model reads a word nobody has a second time
(services.captions.known_words, services.captions.parakeet_reading)."""

from __future__ import annotations

from array import array
import logging
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any, Optional
import unittest
from unittest import mock

from services.captions import known_words
from services.captions.known_words import KnownWords, fold
from services.captions.parakeet_reading import (
    AGAIN_AROUND_S,
    AGAIN_LEADS_S,
    AGAIN_MOST,
    EMISSION_OFFSET_S,
    ParakeetReader,
    proposals,
)
from services.captions.streaming import Word

ROOT = Path(__file__).resolve().parents[1]
RATE = 16000
LISTED = (
    "ne arızası varsa siz onu anlatırsınız tek suç benim abla seks ağır rızası evet hayır "
    "bugün hava çok güzel"
).split()
# 64 more words, each once: a long reading of them is no loop to the guards
FILL = [a + b + "l" for a in "bcdfghkm" for b in "aeıioöuü"]


def listed(*more: str) -> KnownWords:
    return KnownWords.of(known_words.build([fold(w) for w in (*LISTED, *FILL, *more)]))


def reading(text: str, start: float = 0.4, step: float = 0.4) -> SimpleNamespace:
    """What the runtime gives for `text`: a word a token, `step` apart, the first at `start`."""
    words = text.split()
    return SimpleNamespace(
        text=text,
        tokens=[" " + w for w in words],
        timestamps=[start + i * step for i in range(len(words))],
        durations=[step] * len(words),
    )


class Runtime:
    """sherpa-onnx as the reader asks it, reading what the script says: `readings` in turn (a
    callable is asked with the samples), the last one again after that; `heard` keeps how many
    samples each reading got."""

    def __init__(self, *readings: Any) -> None:
        self.readings = list(readings)
        self.heard: list[int] = []
        self.kwargs: dict = {}
        runtime = self

        class Stream:
            def __init__(self) -> None:
                self.samples: Optional[array] = None
                self.result: Any = None

            def accept_waveform(self, rate: int, samples: array) -> None:
                assert rate == RATE
                self.samples = samples

        class Recognizer:
            def create_stream(self) -> Stream:
                return Stream()

            def decode_stream(self, stream: Stream) -> None:
                assert stream.samples is not None
                runtime.heard.append(len(stream.samples))
                at = min(len(runtime.heard), len(runtime.readings)) - 1
                given = runtime.readings[at]
                stream.result = given(stream.samples) if callable(given) else given

        self.OfflineRecognizer = SimpleNamespace(
            from_transducer=lambda **kwargs: (self.kwargs.update(kwargs), Recognizer())[1]
        )


def reader(runtime: Runtime, known: Optional[KnownWords]) -> ParakeetReader:
    return ParakeetReader(runtime, Path("/models/tr"), known=known)


def sound(seconds: float) -> array:
    return array("f", bytes(4 * round(seconds * RATE)))


def texts(words: list[Word]) -> str:
    return " ".join(w.text for w in words)


class KnownWordsTest(unittest.TestCase):
    def test_a_word_is_folded_as_turkish_writes_it(self) -> None:
        for written, folded in (
            ("Ali'nin,", "alinin"),
            ("IŞIK", "ışık"),
            ("İyi.", "iyi"),
            ("kâğıt", "kağıt"),
            ("17'de", "17de"),
            ("—", ""),
            ("\"Evet!\"", "evet"),
        ):
            self.assertEqual(fold(written), folded, written)

    def test_a_list_has_its_words_and_tells_a_word_it_does_not_have(self) -> None:
        known = listed()
        for word in LISTED:
            self.assertIn(word, known)
            self.assertFalse(known.doubtful(word.capitalize() + "."), word)
        self.assertEqual(known.words, len(set(LISTED)) + len(FILL))
        self.assertTrue(known.doubtful("ağrızası"))
        self.assertTrue(known.doubtful("Nehim,"))

    def test_a_number_a_mark_and_a_word_with_a_digit_are_never_doubtful(self) -> None:
        known = listed()
        for written in ("17", "1200.", "17'de", "—", "...", "", "%5"):
            self.assertFalse(known.doubtful(written), written)

    def test_a_list_of_many_words_misses_none_and_takes_few_others_for_its_own(self) -> None:
        words = [f"kelime{i}" for i in range(20000)]
        known = KnownWords.of(known_words.build(words))
        self.assertTrue(all(w in known for w in words))
        others = sum(f"başka{i}" in known for i in range(20000))
        self.assertLess(others, 20000 * 2 * known_words.FALSE_SHARE)

    def test_only_a_common_word_may_take_a_doubtful_words_place(self) -> None:
        # the list's second part: the forms the text has often
        known = KnownWords.of(known_words.build(["evet", "benim", "pette"], ["evet", "benim"]))
        self.assertEqual((known.words, known.usual), (3, 2))
        self.assertFalse(known.doubtful("Pette"))
        self.assertFalse(known.common("Pette"))
        self.assertTrue(known.common("Benim,"))
        self.assertFalse(known.common("nehim"))
        self.assertTrue(known.common("17"))  # a number may
        self.assertFalse(known.common("—"))  # a mark alone never

    def test_in_a_list_of_one_part_every_word_is_common(self) -> None:
        known = listed()
        self.assertEqual(known.usual, known.words)
        self.assertTrue(known.common("Arızası."))

    def test_another_kind_of_file_is_not_a_list(self) -> None:
        one = known_words.build(LISTED)
        two = known_words.build(LISTED, LISTED[:5])
        for raw in (b"", b"QKW1", b"nope" + bytes(40), one[:-1], one + b"x", two[:-1], two + one):
            with self.assertRaises(ValueError):
                KnownWords.of(raw)

    def test_the_list_is_beside_the_sources_or_in_the_bundle(self) -> None:
        self.assertEqual(
            known_words.path(), ROOT / "services" / "captions" / "data" / known_words.FILE
        )
        with mock.patch("sys._MEIPASS", "/bundle", create=True):
            self.assertEqual(
                known_words.path(), Path("/bundle") / "captions_data" / known_words.FILE
            )

    def test_every_packaged_app_carries_the_list(self) -> None:
        for name in ("qitv-macos.spec", "qitv-windows.spec", "qitv-linux.spec"):
            spec = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn(
                f"('services/captions/data/{known_words.FILE}', '{known_words.BUNDLE_FOLDER}')",
                spec,
                name,
            )

    def test_without_its_file_there_is_no_list_and_the_log_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / known_words.FILE
            with mock.patch.object(known_words, "path", return_value=missing):
                with self.assertLogs("services.captions.known_words", logging.WARNING):
                    self.assertIsNone(known_words.load())
                missing.write_bytes(b"something else")
                with self.assertLogs("services.captions.known_words", logging.WARNING):
                    self.assertIsNone(known_words.load())
                missing.write_bytes(known_words.build(LISTED))
                loaded = known_words.load()
                self.assertIsNotNone(loaded)
                assert loaded is not None
                self.assertIn("arızası", loaded)

    def test_the_switch_turns_it_off(self) -> None:
        with mock.patch.dict(os.environ, {known_words.SWITCH: "off"}):
            with self.assertLogs("services.captions.known_words", logging.INFO):
                self.assertIsNone(known_words.load())

    def test_the_shipped_list_knows_words_and_not_what_the_model_made_up(self) -> None:
        known = known_words.load()
        self.assertIsNotNone(known)
        assert known is not None
        self.assertGreater(known.words, 2_000_000)
        self.assertGreater(known.usual, 500_000)
        self.assertLess(known.usual, known.words)
        self.assertLess(known_words.path().stat().st_size, 5_000_000)
        for word in ("arızası", "anlatırsınız", "benim", "Ali'nin", "neydi"):
            self.assertFalse(known.doubtful(word), word)
            self.assertTrue(known.common(word), word)
        # (forms the text has under ten times: a rare form of a word, and its own slips)
        for word in ("değerlerimde", "pette", "malez"):
            self.assertFalse(known.doubtful(word), word)
            self.assertFalse(known.common(word), word)
        # (what the model wrote on 2026-12-12's recordings)
        for word in ("ağrızası", "anladırsınız", "nehim", "niyedi", "Seksuç", "yükçeğin"):
            self.assertTrue(known.doubtful(word), word)


class SecondReadingTest(unittest.TestCase):
    def test_a_reading_of_listed_words_is_read_once(self) -> None:
        runtime = Runtime(reading("Ne arızası varsa siz onu anlatırsınız."))
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(4), offset=10.0)
        self.assertEqual(texts(words), "Ne arızası varsa siz onu anlatırsınız.")
        self.assertEqual((len(runtime.heard), read.again, read.replaced), (1, 0, 0))

    def test_a_word_nobody_has_gives_way_to_the_second_readings_listed_word(self) -> None:
        runtime = Runtime(
            reading("Ne ağrızası varsa siz onu anladırsınız."),
            reading("Ne arızası varsa siz onu anlatırsınız", start=0.4 + AGAIN_LEADS_S[0]),
        )
        read = reader(runtime, listed())
        with self.assertLogs("services.captions.parakeet_reading", logging.DEBUG) as logs:
            words = read.transcribe_words(sound(4), offset=10.0)
        self.assertEqual(texts(words), "Ne arızası varsa siz onu anlatırsınız.")  # its own mark
        self.assertEqual((read.again, read.replaced), (1, 2))
        # the same sound again, with the first silence before it
        self.assertEqual(runtime.heard, [4 * RATE, 4 * RATE + round(AGAIN_LEADS_S[0] * RATE)])
        # each word where the first reading heard it
        self.assertAlmostEqual(words[1].start, 10.0 + 0.8 - EMISSION_OFFSET_S, places=3)
        self.assertAlmostEqual(words[5].start, 10.0 + 2.4 - EMISSION_OFFSET_S, places=3)
        said = [r.getMessage() for r in logs.records]
        self.assertIn("AI captions: read again: 'arızası' for 'ağrızası'", said)

    def test_the_first_readings_capital_and_marks_stay(self) -> None:
        runtime = Runtime(reading("Evet. Nehim, abla?"), reading("evet benim. Abla"))
        words = reader(runtime, listed()).transcribe_words(sound(2), offset=0.0)
        self.assertEqual(texts(words), "Evet. Benim, abla?")

    def test_only_the_doubtful_word_gives_way(self) -> None:
        # the second reading has other listed words beside it: the first reading's stay
        runtime = Runtime(reading("Bugün nehim çok güzel."), reading("Hava benim çok güzel."))
        words = reader(runtime, listed()).transcribe_words(sound(3), offset=0.0)
        self.assertEqual(texts(words), "Bugün benim çok güzel.")

    def test_a_word_written_as_two_takes_the_place_of_one(self) -> None:
        runtime = Runtime(reading("Evet. Seksuç benim abla."), reading("Evet. Tek suç benim abla."))
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(3), offset=0.0)
        self.assertEqual(texts(words), "Evet. Tek suç benim abla.")
        first = 0.8 - EMISSION_OFFSET_S
        self.assertAlmostEqual(words[1].start, first, places=3)
        self.assertAlmostEqual(words[1].end, words[2].start, places=3)
        self.assertLess(words[2].end, words[3].end)
        self.assertEqual(read.replaced, 1)

    def test_a_listed_word_the_text_seldom_has_takes_no_ones_place(self) -> None:
        words = [fold(w) for w in (*LISTED, "pette")]
        known = KnownWords.of(known_words.build(words, words[:-1]))
        runtime = Runtime(reading("Evet. Nehim abla."), reading("evet pette abla"))
        read = reader(runtime, known)
        self.assertEqual(texts(read.transcribe_words(sound(3), offset=0.0)), "Evet. Nehim abla.")
        self.assertEqual(read.replaced, 0)

    def test_a_second_reading_with_no_listed_word_there_changes_nothing(self) -> None:
        runtime = Runtime(reading("Evet. Nehim abla."), reading("Evet. Mehim abla."))
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(3), offset=0.0)
        self.assertEqual(texts(words), "Evet. Nehim abla.")
        # every silence was tried, each once
        self.assertEqual((len(runtime.heard), read.again, read.replaced), (3, 2, 0))
        self.assertEqual(
            runtime.heard[1:], [3 * RATE + round(lead * RATE) for lead in AGAIN_LEADS_S]
        )

    def test_the_second_silence_is_tried_when_the_first_gives_nothing(self) -> None:
        runtime = Runtime(
            reading("Evet. Nehim abla."), reading("Evet. Mehim abla."), reading("Evet benim abla")
        )
        read = reader(runtime, listed())
        self.assertEqual(texts(read.transcribe_words(sound(3), offset=0.0)), "Evet. Benim abla.")
        self.assertEqual((read.again, read.replaced), (2, 1))

    def test_readings_that_heard_different_things_change_nothing(self) -> None:
        # four words differ where the doubtful one is: no telling which stands for which
        runtime = Runtime(
            reading("Evet nehim çok güzel hava hayır."), reading("Evet abla benim bugün suç hayır.")
        )
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(4), offset=0.0)
        self.assertEqual(texts(words), "Evet nehim çok güzel hava hayır.")

    def test_only_the_sound_around_the_word_is_read_again(self) -> None:
        said = [*FILL[:20], "nehim", *FILL[20:40]]  # 41 words 0.4 s apart: 16.8 s
        runtime = Runtime(
            reading(" ".join(said)), reading(" ".join([*FILL[16:20], "benim", *FILL[20:23]]))
        )
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(17), offset=100.0)
        self.assertEqual(words[20].text, "benim")
        self.assertEqual([w.text for w in words[:20]], FILL[:20])
        self.assertEqual(len(words), 41)
        doubtful = (0.4 + 20 * 0.4 - EMISSION_OFFSET_S, 0.4 + 21 * 0.4 - 0.08)  # its start, end
        length = doubtful[1] - doubtful[0] + 2 * AGAIN_AROUND_S + AGAIN_LEADS_S[0]
        self.assertAlmostEqual(runtime.heard[1] / RATE, length, delta=0.01)

    def test_at_the_readings_own_end_the_last_word_may_give_way(self) -> None:
        runtime = Runtime(reading("Evet abla nehim"), reading("evet abla benim"))
        words = reader(runtime, listed()).transcribe_words(sound(2), offset=0.0)
        self.assertEqual(texts(words), "Evet abla benim")

    def test_doubtful_words_near_each_other_are_read_again_together(self) -> None:
        runtime = Runtime(
            reading("Ne ağrızası varsa siz onu anladırsınız."),
            reading("ne arızası varsa siz onu anlatırsınız"),
        )
        read = reader(runtime, listed())
        read.transcribe_words(sound(4), offset=0.0)
        self.assertEqual((len(runtime.heard), read.again, read.replaced), (2, 1, 2))

    def test_a_reading_takes_so_many_second_readings_at_most(self) -> None:
        # four doubtful words 6.4 s from each other, and no second reading helps
        said: list[str] = []
        for part in range(4):
            said += ["nehim", *FILL[part * 15 : part * 15 + 15]]
        runtime = Runtime(reading(" ".join(said)), reading("evet hayır"))
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(26), offset=0.0)
        self.assertEqual(len(words), 64)
        self.assertEqual(read.again, AGAIN_MOST)
        self.assertEqual(len(runtime.heard), 1 + AGAIN_MOST)

    def test_the_same_sound_is_read_again_once(self) -> None:
        # a growing utterance: the same sound and more of it, read again and again
        first, second = reading("Evet. Nehim abla."), reading("evet benim abla")
        runtime = Runtime(lambda samples: first if len(samples) % RATE == 0 else second)
        read = reader(runtime, listed())
        samples = sound(3)
        for _ in range(3):
            words = read.transcribe_words(samples, offset=50.0)
            self.assertEqual(texts(words), "Evet. Benim abla.")
        # (read again once, and the word counted once)
        self.assertEqual((len(runtime.heard), read.again, read.replaced), (4, 1, 1))

    def test_a_picture_playing_fast_gets_one_reading(self) -> None:
        runtime = Runtime(reading("Evet. Nehim abla."), reading("evet benim abla"))
        read = reader(runtime, listed())
        words = read.transcribe_words(sound(3), offset=0.0, width=1)
        self.assertEqual(texts(words), "Evet. Nehim abla.")
        self.assertEqual(len(runtime.heard), 1)

    def test_without_the_list_everything_is_read_once(self) -> None:
        runtime = Runtime(reading("Evet. Nehim abla."), reading("evet benim abla"))
        read = reader(runtime, None)
        self.assertEqual(texts(read.transcribe_words(sound(3), offset=0.0)), "Evet. Nehim abla.")
        self.assertEqual(len(runtime.heard), 1)

    def test_a_second_reading_that_fails_leaves_the_first(self) -> None:
        def fails(samples: array) -> Any:
            raise RuntimeError("the runtime")

        first = reading("Evet. Nehim abla.")
        runtime = Runtime(lambda samples: first if len(samples) == 3 * RATE else fails(samples))
        read = reader(runtime, listed())
        with self.assertLogs("services.captions.parakeet_reading", logging.DEBUG) as logs:
            for _ in range(3):
                words = read.transcribe_words(sound(3), offset=0.0)
                self.assertEqual(texts(words), "Evet. Nehim abla.")
        # the log says it once aloud, then in the detailed log
        failed = [r.levelno for r in logs.records if "failed" in r.getMessage()]
        self.assertEqual(failed, [logging.WARNING, logging.DEBUG, logging.DEBUG])
        self.assertEqual(
            logs.records[0].getMessage(), "AI captions: a second reading failed: RuntimeError"
        )

    def test_a_second_reading_the_guards_drop_changes_nothing(self) -> None:
        runtime = Runtime(reading("Evet. Nehim abla."), reading("Abone ol."))
        read = reader(runtime, listed("abone", "ol"))
        self.assertEqual(texts(read.transcribe_words(sound(3), offset=0.0)), "Evet. Nehim abla.")


class RunLogTest(unittest.TestCase):
    """The run's line in the log says how many second readings the run took and how many words
    they replaced."""

    def run_with(self, counts: dict) -> Any:
        from services.captions import worker

        model: Any = SimpleNamespace(
            is_speech=lambda window: False,
            is_voiced=lambda window: False,
            prepare=lambda language: None,
            forgot=lambda: 0,
            guarded=lambda: 0,
            again=lambda: counts["again"],
            replaced=lambda: counts["replaced"],
        )
        link: Any = SimpleNamespace(send=lambda message: None)
        run: Any = object.__new__(worker._Run)
        with mock.patch("services.captions.decoder.AudioDecoder"):
            worker._Run.__init__(run, link, model, 3, "", 0.0, None, "", [0.0])
        return run

    def said(self, run: Any) -> str:
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        return str(logs.records[0].getMessage())

    def test_the_runs_own_second_readings_are_counted(self) -> None:
        # (the Turkish model is the process's: it counts across its runs)
        counts = {"again": 5, "replaced": 2}
        run = self.run_with(counts)
        run._take(0.0, sound(30))
        run._write("QiTV ASR Turkish", "eve", "Eve.", 10.0, 11.0)
        counts.update(again=12, replaced=5)
        self.assertEqual(
            self.said(run),
            "AI captions: run 3, 30 s of sound: 1 line; 7 second readings, 3 words replaced",
        )

    def test_one_second_reading_that_replaced_nothing(self) -> None:
        counts = {"again": 0, "replaced": 0}
        run = self.run_with(counts)
        run._take(0.0, sound(30))
        counts.update(again=1)
        self.assertEqual(
            self.said(run),
            "AI captions: run 3, 30 s of sound: 0 lines; 1 second reading, 0 words replaced",
        )

    def test_a_run_without_second_readings_says_nothing_of_them(self) -> None:
        run = self.run_with({"again": 4, "replaced": 1})
        run._take(0.0, sound(30))
        self.assertEqual(self.said(run), "AI captions: run 3, 30 s of sound: 0 lines")

    def test_a_model_that_counts_none_is_asked_for_none(self) -> None:
        from services.captions import worker

        model: Any = object.__new__(worker._Model)
        model.beam = None
        self.assertEqual((model.again(), model.replaced()), (0, 0))
        model.beam = SimpleNamespace(again=3, replaced=2)
        self.assertEqual((model.again(), model.replaced()), (3, 2))


class ProposalsTest(unittest.TestCase):
    def words(self, text: str, start: float = 0.0) -> list[Word]:
        return [
            Word(w, i, i, start + 0.4 * i, start + 0.4 * i + 0.3)
            for i, w in enumerate(text.split())
        ]

    def test_only_words_inside_the_sound_read_again_are_matched(self) -> None:
        first = self.words("nehim evet evet evet evet evet nehim evet")
        again = self.words("evet benim evet")
        found = proposals(first, again, 2.0, 3.0, listed())  # (the words 5 to 7)
        self.assertEqual([(a, b, texts(new)) for a, b, new in found], [(6, 7, "benim")])

    def test_two_words_for_one_take_its_time_between_them(self) -> None:
        first = self.words("evet seksuç abla")
        found = proposals(first, self.words("evet tek suç abla"), 0.0, 9.0, listed())
        self.assertEqual(len(found), 1)
        at, to, new = found[0]
        self.assertEqual((at, to, texts(new)), (1, 2, "tek suç"))
        self.assertAlmostEqual(new[0].start, first[1].start)
        self.assertAlmostEqual(new[1].end, first[1].end)
        self.assertAlmostEqual(new[0].end, new[1].start)

    def test_what_differs_where_the_sound_was_cut_is_not_taken(self) -> None:
        # the second reading's last word differs too, and the first reading goes on after it:
        # the sound read again ended in the middle of something
        first = self.words("evet nehim abla hayır bugün")
        again = self.words("evet benim hava")
        self.assertEqual(proposals(first, again, 0.0, 1.0, listed()), [])  # (the words 0 to 2)
        # the same at its start
        first = self.words("bugün hayır abla nehim evet")
        again = self.words("hava benim evet")
        self.assertEqual(proposals(first, again, 0.9, 9.0, listed()), [])  # (the words 2 to 4)

    def test_where_the_first_reading_ends_too_nothing_was_cut(self) -> None:
        first = self.words("evet nehim abla")
        found = proposals(first, self.words("evet benim hava"), 0.0, 9.0, listed())
        self.assertEqual([(a, b, texts(new)) for a, b, new in found], [(1, 2, "benim")])

    def test_nothing_read_gives_nothing(self) -> None:
        first = self.words("evet nehim abla")
        self.assertEqual(proposals(first, [], 0.0, 9.0, listed()), [])
        self.assertEqual(proposals(first, self.words("evet"), 5.0, 9.0, listed()), [])


if __name__ == "__main__":
    unittest.main()
