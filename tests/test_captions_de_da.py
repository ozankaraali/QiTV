"""2.17.7: services.captions.de_da: a "de/da" the Turkish model wrote onto the word before it
is written apart where the spelling model reads the line better that way."""

from array import array
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from services.captions import de_da
from services.captions.de_da import DeDa


class _Words:
    """A tokenizer whose pieces are the line's words: [CLS] is 0, [SEP] is 1."""

    mask = 2

    def __init__(self):
        self.seen = ["[CLS]", "[SEP]", "[MASK]"]

    def ids(self, word):
        if word not in self.seen:
            self.seen.append(word)
        return [self.seen.index(word)]

    def line(self, words):
        ids = [piece for word in words for piece in self.ids(word)]
        return [0, *ids, 1], [-1, *range(len(words)), -1]


class _Scores:
    """A scorer that gives each line the score the test names (0 for any other). A line read
    after the line before it is named "the line before | the line"."""

    def __init__(self, tokenizer, table):
        self.tokenizer = tokenizer
        self.table = table
        self.asked = []

    def __call__(self, pieces, places):
        places = list(places)
        lead = places[0] - 1  # the line before's words are read, never masked
        assert places == list(range(1 + lead, len(pieces) - 1)), places
        words = [self.tokenizer.seen[i] for i in pieces[1:-1]]
        text = " ".join(words[lead:])
        if lead:
            text = " ".join(words[:lead]) + " | " + text
        self.asked.append(text)
        return self.table.get(text, 0.0)


def reader(table=None, keep=frozenset(), common=None, **margins):
    tokenizer = _Words()
    scores = _Scores(tokenizer, table or {})
    return DeDa(tokenizer, scores, keep, common, **margins), scores


class EndingTests(unittest.TestCase):
    def test_the_ending_follows_the_stem_s_last_vowel_and_last_sound(self):
        for stem, ending in (
            ("ev", "de"),
            ("okul", "da"),
            ("kitap", "ta"),
            ("ahmet", "te"),
            ("muhtaç", "ta"),
            ("usulsüzlük", "te"),
            ("göl", "de"),
            ("kış", "ta"),
        ):
            self.assertEqual(de_da.ending(stem), ending, stem)
        self.assertEqual(de_da.ending("brr"), "")  # no vowel: no ending
        self.assertEqual(de_da.ending(""), "")

    def test_a_stem_only_where_the_word_ends_as_its_ending_would(self):
        for form, stem in (
            ("evde", "ev"),
            ("okulda", "okul"),
            ("kitapta", "kitap"),
            ("muhtaçta", "muhtaç"),
            ("kardeşimde", "kardeşim"),
        ):
            self.assertEqual(de_da.stem_of(form), stem, form)
        # not the vowel the stem asks for, or d after a voiceless sound, or t after a voiced one
        for form in ("evda", "okulde", "kitapda", "evte", "okulta"):
            self.assertEqual(de_da.stem_of(form), "", form)
        # too short to be a word and its ending, or no such ending at all
        for form in ("de", "ade", "evden", "geldi", ""):
            self.assertEqual(de_da.stem_of(form), "", form)

    def test_a_word_folds_to_turkish_lower_case_and_only_if_it_is_letters(self):
        self.assertEqual(de_da.fold("Evde"), "evde")
        self.assertEqual(de_da.fold("IŞIKTA"), "ışıkta")
        self.assertEqual(de_da.fold("İşte"), "işte")
        self.assertEqual(de_da.fold("hâlde"), "halde")
        for word in ("Sivas'ta", "Sivas’ta", "1928de", "alt-üstte", ""):
            self.assertEqual(de_da.fold(word), "", word)

    def test_the_marks_around_a_word(self):
        self.assertEqual(de_da.edges('"muhtaçta."'), ('"', "muhtaçta", '."'))
        self.assertEqual(de_da.edges("evde"), ("", "evde", ""))
        self.assertEqual(de_da.edges("…"), ("…", "", ""))

    def test_the_two_words_keep_the_marks_and_the_case(self):
        self.assertEqual(de_da.apart("muhtaçta."), ("muhtaç", "da."))  # (the word has d, never t)
        self.assertEqual(de_da.apart("Babamda,"), ("Babam", "da,"))
        self.assertEqual(de_da.apart("“Kitapta"), ("“Kitap", "da"))
        self.assertEqual(de_da.apart("EVDE!"), ("EV", "DE!"))
        self.assertEqual(de_da.apart("usulsüzlükte"), ("usulsüzlük", "de"))


class CandidateTests(unittest.TestCase):
    def test_a_word_that_ends_as_the_ending_would_is_looked_at(self):
        fixer, _scores = reader()
        for word in ("muhtaçta", "Babamda,", "kitapta.", '"Evde'):
            self.assertTrue(fixer.candidate(word), word)

    def test_an_apostrophe_a_digit_or_no_ending_is_not(self):
        fixer, _scores = reader()
        for word in ("Sivas'ta", "Ahmet’te", "1928de", "geldi", "de", "da.", "evda", ""):
            self.assertFalse(fixer.candidate(word), word)

    def test_a_form_that_is_kept_is_not_looked_at(self):
        fixer, _scores = reader(keep=frozenset({"evde", "üzerinde"}))
        self.assertFalse(fixer.candidate("Evde"))
        self.assertFalse(fixer.candidate("üzerinde,"))
        self.assertTrue(fixer.candidate("muhtaçta"))

    def test_only_a_stem_that_is_a_common_word_of_its_own(self):
        asked = []

        def common(word):
            asked.append(word)
            return word == "muhtaç"

        fixer, _scores = reader(common=common)
        self.assertTrue(fixer.candidate("Muhtaçta."))
        self.assertFalse(fixer.candidate("şeklinde"))  # ("şeklin" is no word said alone)
        self.assertEqual(asked, ["muhtaç", "şeklin"])


class FixTests(unittest.TestCase):
    LINE = "Kimseye de muhtaçta değildik."
    APART = "Kimseye de muhtaç da değildik."

    def test_a_line_that_reads_better_apart_is_written_apart(self):
        fixer, scores = reader({self.LINE: -30.0, self.APART: -25.0})
        self.assertEqual(fixer.fix(self.LINE), self.APART)
        self.assertEqual(scores.asked, [self.LINE, self.APART])
        self.assertEqual((fixer.checked, fixer.split), (1, 1))

    def test_alone_a_lead_of_no_more_than_its_margin_leaves_the_line(self):
        self.assertEqual((de_da.MARGIN, de_da.ALONE_MARGIN), (3.5, 4.5))
        fixer, _scores = reader({self.LINE: -30.0, self.APART: -25.5})  # (4.5: not more)
        self.assertIs(fixer.fix(self.LINE), self.LINE)
        self.assertEqual((fixer.checked, fixer.split), (1, 0))
        fixer, _scores = reader({self.LINE: -30.0, self.APART: -25.5}, alone_margin=4.0)
        self.assertEqual(fixer.fix(self.LINE), self.APART)

    def test_a_line_that_reads_better_as_written_stays(self):
        line = "Kitap bende kaldı."
        fixer, _scores = reader({line: -20.0, "Kitap ben de kaldı.": -29.0})
        self.assertIs(fixer.fix(line), line)

    def test_a_separate_one_is_never_attached(self):
        # one way only: nothing is read where no word has the ending on it
        fixer, scores = reader()
        line = "Ben de geldim, o da geldi."
        self.assertIs(fixer.fix(line), line)
        self.assertEqual((scores.asked, fixer.checked), ([], 0))

    def test_a_line_without_such_a_word_costs_nothing(self):
        fixer, scores = reader(keep=frozenset({"evde"}))
        line = "Evde kimse yok."
        self.assertIs(fixer.fix(line), line)
        self.assertEqual((scores.asked, fixer.seconds), ([], 0.0))

    def test_marks_and_capitals_stay_where_they_were(self):
        line = "“Babamda, annemde geldi.”"
        table = {
            line: -40.0,
            "“Babam da, annemde geldi.”": -30.0,
            "“Babam da, annem de geldi.”": -20.0,
        }
        fixer, _scores = reader(table)
        self.assertEqual(fixer.fix(line), "“Babam da, annem de geldi.”")
        self.assertEqual((fixer.checked, fixer.split), (2, 2))

    def test_the_second_word_is_read_in_the_line_as_the_first_left_it(self):
        line = "Babamda annemde geldi."
        first, both = "Babam da annemde geldi.", "Babam da annem de geldi."
        fixer, scores = reader({line: -40.0, first: -30.0, both: -29.0})
        # the second leads the changed line by 1 only: it stays attached
        self.assertEqual(fixer.fix(line), first)
        self.assertEqual(scores.asked, [line, first, first, both])
        self.assertEqual((fixer.checked, fixer.split), (2, 1))

    def test_a_first_word_that_stays_and_a_second_that_goes_apart(self):
        line = "Kitapta yazıyor, defterde yazıyor."
        first, second = "Kitap da yazıyor, defterde yazıyor.", "Kitapta yazıyor, defter de yazıyor."
        fixer, scores = reader({line: -40.0, first: -45.0, second: -31.0})
        self.assertEqual(fixer.fix(line), second)
        self.assertEqual(scores.asked, [line, first, line, second])
        self.assertEqual((fixer.checked, fixer.split), (2, 1))

    def test_the_words_spacing_is_kept_when_nothing_changes(self):
        line = "Kimseye  de muhtaçta  değildik."
        fixer, _scores = reader()
        self.assertIs(fixer.fix(line), line)

    # ---- read after the line before it: the form must lead there too ----------------------
    BEFORE = "Evet."

    def after(self, text):
        return f"{self.BEFORE} | {text}"

    def test_with_a_line_before_it_must_lead_alone_and_after_that_line(self):
        table = {
            self.LINE: -30.0,
            self.APART: -26.0,  # by 4.0 alone
            self.after(self.LINE): -31.0,
            self.after(self.APART): -27.0,  # and by 4.0 after the line before
        }
        fixer, scores = reader(table)
        self.assertEqual(fixer.fix(self.LINE, before=self.BEFORE), self.APART)
        self.assertEqual(
            scores.asked,
            [self.LINE, self.APART, self.after(self.LINE), self.after(self.APART)],
        )
        self.assertEqual((fixer.checked, fixer.split), (1, 1))
        # (alone, without a line before, 4.0 is not enough)
        fixer, _scores = reader(table)
        self.assertIs(fixer.fix(self.LINE), self.LINE)

    def test_a_short_line_that_leads_alone_and_not_after_the_line_before_stays(self):
        # the owner's recordings: "Bu soruda tütsülenmiş." alone read better apart (by 4.0),
        # after the line before it did not: a short line alone says too little
        line, apart = "Bu soruda tütsülenmiş.", "Bu soru da tütsülenmiş."
        before = "Sosis."
        table = {
            line: -20.0,
            apart: -10.0,
            f"{before} | {line}": -21.0,
            f"{before} | {apart}": -21.1,
        }
        fixer, scores = reader(table)
        self.assertIs(fixer.fix(line, before=before), line)
        self.assertEqual(len(scores.asked), 4)
        self.assertEqual((fixer.checked, fixer.split), (1, 0))

    def test_one_that_does_not_lead_alone_is_not_read_a_second_time(self):
        table = {self.LINE: -30.0, self.APART: -26.5, self.after(self.APART): 0.0}
        fixer, scores = reader(table)  # (3.5 alone: not more; after the line before it would)
        self.assertIs(fixer.fix(self.LINE, before=self.BEFORE), self.LINE)
        self.assertEqual(scores.asked, [self.LINE, self.APART])

    def test_a_lead_after_the_line_before_of_no_more_than_the_margin_stays(self):
        table = {
            self.LINE: -30.0,
            self.APART: -20.0,
            self.after(self.LINE): -30.0,
            self.after(self.APART): -26.5,  # (3.5: not more)
        }
        fixer, _scores = reader(table)
        self.assertIs(fixer.fix(self.LINE, before=self.BEFORE), self.LINE)
        fixer, _scores = reader(table, margin=3.0)
        self.assertEqual(fixer.fix(self.LINE, before=self.BEFORE), self.APART)

    def test_of_a_long_line_before_the_last_words_that_fit_are_read(self):
        before = " ".join(f"söz{n}" for n in range(200))
        fixer, scores = reader()
        fixer._score = lambda pieces, places: seen.append((len(pieces), list(places))) or 0.0
        seen: list = []
        fixer.margin = fixer.alone_margin = -1.0  # (every reading is taken: both are made)
        self.assertEqual(fixer.fix(self.LINE, before=before), self.APART)
        alone, with_before = seen[:2], seen[2:]
        self.assertEqual([n for n, _places in alone], [6, 7])  # the line, then with "da" apart
        # after the line before: as many of its last words as fit, the same for both readings
        self.assertEqual([n for n, _places in with_before], [de_da.LONGEST - 1, de_da.LONGEST])
        lead = de_da.LONGEST - 7
        self.assertEqual(with_before[1][1], list(range(1 + lead, de_da.LONGEST - 1)))
        self.assertEqual(with_before[0][1], list(range(1 + lead, de_da.LONGEST - 2)))

    def test_a_line_that_leaves_no_room_for_the_line_before_is_read_alone(self):
        words = ["kelime"] * (de_da.LONGEST - 4) + ["muhtaçta."]  # (with "da" apart: LONGEST)
        line = " ".join(words)
        apart = " ".join(words[:-1] + ["muhtaç", "da."])
        fixer, scores = reader({line: -30.0, apart: -26.0})  # (by 4.0: alone it is not enough)
        self.assertIs(fixer.fix(line, before="Evet."), line)
        self.assertEqual(scores.asked, [line, apart])
        fixer, scores = reader({line: -30.0, apart: -25.0})
        self.assertEqual(fixer.fix(line, before="Evet."), apart)

    # ---- its time -----------------------------------------------------------------------
    def test_a_line_whose_time_is_up_is_left_as_written(self):
        fixer, scores = reader({self.LINE: -30.0, self.APART: -20.0})
        self.assertIs(fixer.fix(self.LINE, until=time.monotonic() - 0.1), self.LINE)
        self.assertEqual((scores.asked, fixer.checked), ([], 0))
        self.assertEqual(fixer.fix(self.LINE, until=time.monotonic() + 60.0), self.APART)

    def test_a_word_is_read_only_if_it_would_be_done_in_time(self):
        fixer, scores = reader({self.LINE: -30.0, self.APART: -20.0})
        fixer.each = 5.0  # what a word has taken so far
        self.assertIs(fixer.fix(self.LINE, until=time.monotonic() + 1.0), self.LINE)
        self.assertEqual(scores.asked, [])
        self.assertEqual(fixer.fix(self.LINE, until=time.monotonic() + 60.0), self.APART)
        self.assertLess(fixer.each, 5.0)  # (it follows what a word takes)

    def test_the_time_stops_the_second_word_and_keeps_the_first(self):
        line = "Babamda annemde geldi."
        first = "Babam da annemde geldi."
        fixer, scores = reader({line: -40.0, first: -30.0, "Babam da annem de geldi.": -20.0})
        real = fixer._score

        def slow(pieces, places):
            fixer.each = 100.0  # (the first word took long)
            return real(pieces, places)

        fixer._score = slow
        with mock.patch.object(time, "perf_counter", side_effect=[0.0, 0.0, 100.0, 100.0]):
            self.assertEqual(fixer.fix(line, until=time.monotonic() + 50.0), first)
        self.assertEqual(fixer.checked, 1)

    def test_a_very_long_line_is_left_as_written(self):
        line = " ".join(["kelime"] * de_da.LONGEST) + " muhtaçta."
        fixer, scores = reader()
        self.assertIs(fixer.fix(line), line)
        self.assertEqual((scores.asked, fixer.checked), ([], 0))

    def test_what_it_did_is_counted(self):
        fixer, _scores = reader({self.LINE: -30.0, self.APART: -20.0})
        fixer.fix(self.LINE)
        fixer.fix("Kitapta yazıyor.")
        self.assertEqual((fixer.checked, fixer.split), (2, 1))
        self.assertGreaterEqual(fixer.seconds, 0.0)


class _Value:
    def __init__(self, data, shape=(), kind=0):
        self.data, self.shape, self.kind = array(data.typecode, data), tuple(shape), kind
        self.released = False

    def floats(self):
        return self.data

    def release(self):
        self.released = True


class _Api:
    def __init__(self):
        self.made = []

    def tensor(self, data, shape, kind):
        value = _Value(data, shape, kind)
        self.made.append(value)
        return value


class _Session:
    inputs = ["input_ids", "positions", "targets"]
    outputs = ["logp"]

    def __init__(self, api, path, threads):
        self.args = (api, path, threads)
        self.ran = []
        self.out = None
        self.closed = False

    def run(self, inputs):
        self.ran.append(inputs)
        self.out = _Value(array("f", [-1.0, -2.5, -0.5][: inputs[1].shape[0]]))
        return [self.out]

    def close(self):
        self.closed = True


class OnnxScorerTests(unittest.TestCase):
    def scorer(self, session=_Session):
        from services.captions import onnx_c

        api = _Api()
        with mock.patch.object(onnx_c, "Session", session):
            return de_da.OnnxScorer(api, Path("model.int8.onnx"), mask=4, threads=2), api

    def test_each_place_is_masked_in_a_row_of_its_own(self):
        from services.captions import onnx_c

        scorer, api = self.scorer()
        self.assertEqual(scorer._session.args, (api, Path("model.int8.onnx"), 2))
        total = scorer([2, 10, 11, 12, 3], range(1, 4))
        ids, positions, targets = api.made
        self.assertEqual((ids.shape, ids.kind), ((3, 5), onnx_c.INT64))
        self.assertEqual(
            list(ids.data), [2, 4, 11, 12, 3, 2, 10, 4, 12, 3, 2, 10, 11, 4, 3]
        )  # the line three times, the mask (4) at place 1, 2 and 3
        self.assertEqual((list(positions.data), positions.shape), ([1, 2, 3], (3,)))
        self.assertEqual((list(targets.data), targets.shape), ([10, 11, 12], (3,)))
        self.assertAlmostEqual(total, -4.0)  # the three log-probabilities added up
        # nothing of the run is left with the runtime
        self.assertTrue(all(value.released for value in api.made))
        self.assertTrue(scorer._session.out.released)

    def test_no_places_no_run(self):
        scorer, api = self.scorer()
        self.assertEqual(scorer([2, 3], range(1, 1)), 0.0)
        self.assertEqual((api.made, scorer._session.ran), ([], []))

    def test_a_run_that_fails_still_gives_its_inputs_back(self):
        scorer, api = self.scorer()
        scorer._session.run = mock.Mock(side_effect=RuntimeError("no"))
        with self.assertRaises(RuntimeError):
            scorer([2, 10, 3], range(1, 2))
        self.assertTrue(all(value.released for value in api.made))

    def test_another_model_s_graph_is_refused(self):
        class Other(_Session):
            inputs = ["input_ids", "attention_mask"]
            outputs = ["logits"]

        with self.assertRaises(ValueError):
            self.scorer(Other)

    def test_close_closes_the_session(self):
        scorer, _api = self.scorer()
        scorer.close()
        self.assertTrue(scorer._session.closed)


class LoadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(de_da.SWITCH, None)

    def files(self, names=(de_da.MODEL_FILE, de_da.VOCAB_FILE, de_da.KEEP_FILE)):
        texts = {
            de_da.MODEL_FILE: "onnx",
            de_da.VOCAB_FILE: "[PAD]\n[UNK]\n[CLS]\n[SEP]\n[MASK]\nde\nda\n",
            de_da.KEEP_FILE: "evde\n\nüzerinde\n",
        }
        for name in names:
            (self.folder / name).write_text(texts[name], encoding="utf-8")

    def loaded(self, common=None):
        from services.captions import onnx_c

        with (
            mock.patch.object(onnx_c, "find_library", return_value=Path("lib")) as find,
            mock.patch.object(onnx_c, "Api", return_value=_Api()),
            mock.patch.object(onnx_c, "Session", _Session),
        ):
            fixer = de_da.load(self.folder, common, library="/runtime/lib", threads=1)
        find.assert_called_once_with("/runtime/lib")
        return fixer

    def test_the_folder_s_three_files_make_a_reader(self):
        self.files()
        with self.assertLogs("services.captions.de_da", "INFO") as logs:
            fixer = self.loaded()
        self.assertIn("spelling model reads", logs.output[-1])
        self.assertIsInstance(fixer, DeDa)
        self.assertEqual((fixer.margin, fixer.alone_margin), (de_da.MARGIN, de_da.ALONE_MARGIN))
        self.assertFalse(fixer.candidate("Evde"))  # keep.txt, its empty line skipped
        self.assertFalse(fixer.candidate("üzerinde"))
        self.assertTrue(fixer.candidate("muhtaçta"))
        # the first run that read the model in is not counted as work
        self.assertEqual((fixer.checked, fixer.split, fixer.seconds), (0, 0, 0.0))
        self.assertEqual(fixer._score._session.args[2], 1)

    def test_the_word_list_says_which_stems_are_words(self):
        self.files()
        fixer = self.loaded(common=lambda word: word == "muhtaç")
        self.assertTrue(fixer.candidate("muhtaçta"))
        self.assertFalse(fixer.candidate("şeklinde"))

    def test_a_folder_without_one_of_its_files_gives_none_and_says_nothing(self):
        for missing in (de_da.MODEL_FILE, de_da.VOCAB_FILE, de_da.KEEP_FILE):
            for path in self.folder.iterdir():
                path.unlink()
            self.files(
                [n for n in (de_da.MODEL_FILE, de_da.VOCAB_FILE, de_da.KEEP_FILE) if n != missing]
            )
            with self.assertNoLogs("services.captions.de_da", "INFO"):
                self.assertIsNone(self.loaded_or_none())
        self.assertIsNone(de_da.load(self.folder / "nowhere"))

    def loaded_or_none(self):
        from services.captions import onnx_c

        with (
            mock.patch.object(onnx_c, "find_library", side_effect=AssertionError("looked")),
            mock.patch.object(onnx_c, "Api", side_effect=AssertionError("loaded")),
        ):
            return de_da.load(self.folder)

    def test_switched_off_nothing_is_loaded(self):
        self.files()
        for value in ("off", "OFF", "0", "no", "false"):
            os.environ[de_da.SWITCH] = value
            with self.assertLogs("services.captions.de_da", "INFO") as logs:
                self.assertIsNone(self.loaded_or_none())
            self.assertIn(de_da.SWITCH, logs.output[0])
        os.environ[de_da.SWITCH] = "on"
        self.assertIsInstance(self.loaded(), DeDa)

    def test_a_model_that_does_not_load_is_logged_and_lines_stay_as_written(self):
        from services.captions import onnx_c

        self.files()
        with (
            mock.patch.object(onnx_c, "find_library", return_value=Path("lib")),
            mock.patch.object(onnx_c, "Api", side_effect=OSError("no such library")),
            self.assertLogs("services.captions.de_da", "WARNING") as logs,
        ):
            self.assertIsNone(de_da.load(self.folder))
        self.assertIn("did not load (OSError: no such library)", logs.output[0])

    def test_a_vocabulary_that_is_not_one_is_logged_too(self):
        self.files()
        (self.folder / de_da.VOCAB_FILE).write_text("a\nb\n", encoding="utf-8")
        with self.assertLogs("services.captions.de_da", "WARNING"):
            self.assertIsNone(self.loaded_or_none())


if __name__ == "__main__":
    unittest.main()
