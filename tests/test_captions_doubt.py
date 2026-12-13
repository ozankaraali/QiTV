"""2.17.8: a real word the Turkish spelling model doubts is listened to again
(services.captions.doubt): which words are doubted, what a second listening may put in their
place, the run's sound it is read from, and the line that comes of it. The worker's side:
tests/test_captions_listening.py."""

from array import array
import time
from typing import Any, Optional
import unittest

from services.captions import doubt

RATE = 16000


class _Known:
    """A word list: `listed` are its words, `usual` the common ones."""

    def __init__(self, listed: str, usual: Optional[str] = None) -> None:
        self.listed = set(listed.split())
        self.usual = set((usual if usual is not None else listed).split())

    def doubtful(self, word: str) -> bool:
        folded = doubt.fold(word)
        return bool(folded) and folded.isalpha() and folded not in self.listed

    def common(self, word: str) -> bool:
        folded = doubt.fold(word)
        return bool(folded) and (not folded.isalpha() or folded in self.usual)


class _Words:
    """A tokenizer of whole words: a word is one piece, a mark after it another."""

    def __init__(self) -> None:
        self.names: list[str] = ["[CLS]", "[SEP]"]

    def _id(self, piece: str) -> int:
        if piece not in self.names:
            self.names.append(piece)
        return self.names.index(piece)

    def ids(self, word: str) -> list[int]:
        head, core, tail = doubt.de_da.edges(word)
        return [self._id(piece) for piece in (*head, core, *tail) if piece]

    def line(self, words):
        pieces, owner = [0], [-1]
        for index, word in enumerate(words):
            for piece in self.ids(word):
                pieces.append(piece)
                owner.append(index)
        return [*pieces, 1], [*owner, -1]


class _Scores:
    """A scorer by a table: a piece's score is its word's in `table` (else -1), and `calls`
    keeps what was asked: the words of each line, and the pieces masked."""

    def __init__(self, tokenizer: _Words, table: dict[str, float]) -> None:
        self.tokenizer, self.table = tokenizer, table
        self.calls: list[tuple[list[str], list[str]]] = []

    def each(self, pieces, places) -> list[float]:
        names = [self.tokenizer.names[piece] for piece in pieces]
        self.calls.append((names[1:-1], [names[place] for place in places]))
        return [self.table.get(names[place], -1.0) for place in places]


def reader(table: dict[str, float], known: _Known, **how: Any) -> Any:
    tokenizer = _Words()
    scores = _Scores(tokenizer, table)
    made: Any = doubt.Doubt(tokenizer, scores.each, known, **how)  # type: ignore[arg-type]
    made.scores = scores
    return made


def heard(*words: str, start: float = 10.0, each: float = 0.5):
    """A second listening's words, said one after the other from `start`."""
    return [(word, start + n * each, start + (n + 1) * each) for n, word in enumerate(words)]


class PlainTests(unittest.TestCase):
    def test_a_word_of_small_letters_may_be_doubted(self):
        for word in ("mutsuz", "mutsuz.", "“birbirinden,", "çağırmış"):
            self.assertTrue(doubt.plain(word), word)

    def test_a_capital_an_apostrophe_a_digit_or_a_hyphen_leaves_it(self):
        for word in ("Zeynep", "İstanbul", "EFT", "Sivas'ta", "28", "e-posta", "3'ü", ".", ""):
            self.assertFalse(doubt.plain(word), word)

    def test_a_new_word_takes_the_marks_of_the_one_it_replaces(self):
        self.assertEqual(doubt.dressed("mutsuz,", "mutlu"), "mutlu,")
        self.assertEqual(doubt.dressed("“mutsuz", "mutlu."), "“mutlu")
        self.assertEqual(doubt.dressed("amet", "Ahmet"), "Ahmet")  # (the listening's capital)


class SpansTests(unittest.TestCase):
    def test_a_word_s_time_is_its_share_of_the_line_s_letters(self):
        got = doubt.spans(["ben", "geliyorum.", "sen"], 10.0, 18.0)
        self.assertEqual(got, [(10.0, 11.6), (11.6, 16.4), (16.4, 18.0)])

    def test_a_mark_alone_counts_as_a_letter(self):
        self.assertEqual(doubt.spans(["a", "-"], 0.0, 2.0), [(0.0, 1.0), (1.0, 2.0)])


class ProposalsTests(unittest.TestCase):
    known = _Known("o çok mutsuz mutlu oldu biz geldik gittik ev eve")

    def test_a_doubted_word_gives_way_to_the_common_word_heard_in_its_place(self):
        got = doubt.proposals(
            "o çok mutsuz, oldu".split(), "o çok mutlu oldu".split(), [2], self.known
        )
        self.assertEqual(got, [(2, "mutlu,")])

    def test_a_word_that_was_not_doubted_stays(self):
        got = doubt.proposals(
            "o çok mutsuz oldu".split(), "o çok mutlu oldu".split(), [1], self.known
        )
        self.assertEqual(got, [])

    def test_the_same_word_heard_again_changes_nothing(self):
        got = doubt.proposals(
            "o çok mutsuz oldu".split(), "O çok mutsuz oldu.".split(), [2], self.known
        )
        self.assertEqual(got, [])

    def test_a_word_the_list_does_not_have_as_common_is_not_taken(self):
        known = _Known("o çok mutsuz mutlu oldu", usual="o çok mutsuz oldu")
        got = doubt.proposals("o çok mutsuz oldu".split(), "o çok mutlu oldu".split(), [2], known)
        self.assertEqual(got, [])
        got = doubt.proposals("o çok mutsuz oldu".split(), "o çok mutlan oldu".split(), [2], known)
        self.assertEqual(got, [])

    def test_a_number_is_not_taken(self):
        got = doubt.proposals("o çok mutsuz oldu".split(), "o çok 3 oldu".split(), [2], self.known)
        self.assertEqual(got, [])

    def test_at_the_line_s_start_the_word_after_it_holds_it(self):
        got = doubt.proposals("gittik eve".split(), "geldik eve".split(), [0], self.known)
        self.assertEqual(got, [(0, "geldik")])

    def test_at_the_line_s_end_the_word_before_it_holds_it(self):
        got = doubt.proposals("biz gittik".split(), "biz geldik".split(), [1], self.known)
        self.assertEqual(got, [(1, "geldik")])

    def test_with_no_word_both_readings_have_beside_it_nothing_is_taken(self):
        got = doubt.proposals("biz gittik".split(), "o geldik".split(), [0, 1], self.known)
        self.assertEqual(got, [])

    def test_more_heard_before_the_line_s_first_word_than_it_has_is_not_its_start(self):
        # (the listening's words of the line's sound begin with another word: the line's first
        # word is not what stands first there)
        got = doubt.proposals("gittik eve".split(), "biz geldik eve".split(), [0], self.known)
        self.assertEqual(got, [])

    def test_a_word_heard_as_two_or_two_as_one_is_left(self):
        got = doubt.proposals(
            "o çok mutsuz oldu".split(), "o çok mut suz oldu".split(), [2], self.known
        )
        self.assertEqual(got, [])

    def test_in_a_stretch_that_differs_only_the_doubted_words_give_way(self):
        first, second = "o gittik mutsuz oldu".split(), "o geldik mutlu oldu".split()
        self.assertEqual(doubt.proposals(first, second, [2], self.known), [(2, "mutlu")])
        self.assertEqual(
            doubt.proposals(first, second, [1, 2], self.known), [(1, "geldik"), (2, "mutlu")]
        )

    def test_a_stretch_of_more_than_three_words_is_two_different_readings(self):
        first = "o gittik mutsuz ev eve oldu".split()
        second = "o geldik mutlu eve ev oldu".split()
        self.assertEqual(doubt.STRETCH, 3)
        self.assertEqual(doubt.proposals(first, second, [1, 2, 3, 4], self.known), [])


class SoundTests(unittest.TestCase):
    def ramp(self, at: float, seconds: float) -> array:
        """Samples whose value is their own place on the timeline, in seconds."""
        first = round(at * RATE)
        return array("f", [n / RATE for n in range(first, first + round(seconds * RATE))])

    def test_a_stretch_inside_one_block(self):
        sound = doubt.Sound()
        sound.add(10.0, self.ramp(10.0, 4.0))
        begin, samples = sound.between(11.0, 12.5)
        self.assertEqual((begin, len(samples)), (11.0, round(1.5 * RATE)))
        self.assertAlmostEqual(samples[0], 11.0, places=4)
        self.assertAlmostEqual(samples[-1], 12.5 - 1 / RATE, places=4)

    def test_a_stretch_over_blocks_that_follow_one_another(self):
        sound = doubt.Sound()
        for at in (10.0, 12.0, 14.0):
            sound.add(at, self.ramp(at, 2.0))
        begin, samples = sound.between(11.5, 14.5)
        self.assertEqual((begin, len(samples)), (11.5, 3 * RATE))
        self.assertAlmostEqual(samples[RATE], 12.5, places=4)

    def test_what_is_not_here_yet_or_no_more_is_left_out(self):
        sound = doubt.Sound()
        sound.add(10.0, self.ramp(10.0, 2.0))
        self.assertEqual(sound.between(8.0, 11.0)[0], 10.0)  # (from where it begins)
        self.assertEqual(len(sound.between(11.0, 20.0)[1]), RATE)  # (to where it ends)
        self.assertIsNone(sound.between(12.0, 14.0))
        self.assertIsNone(sound.between(2.0, 9.0))

    def test_less_than_a_quarter_of_a_second_is_nothing_to_read(self):
        sound = doubt.Sound()
        sound.add(10.0, self.ramp(10.0, 2.0))
        self.assertIsNone(sound.between(11.9, 14.0))
        self.assertIsNotNone(sound.between(11.7, 14.0))

    def test_sound_with_a_gap_in_it_is_not_one_stretch(self):
        sound = doubt.Sound()
        sound.add(10.0, self.ramp(10.0, 2.0))
        sound.add(13.0, self.ramp(13.0, 2.0))  # (the stream jumped a second)
        self.assertIsNone(sound.between(11.0, 14.0))
        self.assertIsNotNone(sound.between(13.2, 14.0))

    def test_only_the_latest_sound_is_kept(self):
        sound = doubt.Sound(keep_s=4.0)
        for at in range(10):
            sound.add(float(at), self.ramp(float(at), 1.0))
        self.assertIsNone(sound.between(0.0, 5.0))
        self.assertEqual(sound.between(0.0, 10.0)[0], 6.0)
        self.assertEqual(doubt.KEEP_S, 40.0)

    def test_a_piece_s_own_sound(self):
        sound = doubt.Sound.of(30.0, self.ramp(30.0, 3.0))
        self.assertEqual(sound.between(0.0, 100.0)[0], 30.0)


class FixTests(unittest.TestCase):
    known = _Known("o çok mutsuz mutlu oldu ama biz geldik gittik sonra eve ev bugün")
    line = "o çok mutsuz oldu."

    def asked(self, got: Any, calls: list):
        def listen(lo: float, hi: float):
            calls.append((round(lo, 2), round(hi, 2)))
            return got

        return listen

    def test_a_doubted_word_heard_otherwise_that_reads_better_is_written(self):
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        calls: list = []
        again = heard("o", "çok", "mutlu", "oldu")
        got = check.fix(self.line, 10.0, 12.0, self.asked(again, calls))
        self.assertEqual(got, "o çok mutlu oldu.")
        self.assertEqual(
            (check.looked, check.doubted, check.listened, check.replaced), (1, 1, 1, 1)
        )
        # the sound from 2 s before the doubted word to 2 s after it (by the line's letters)
        self.assertEqual(
            calls, [(round(10.0 + 2.0 * 4 / 14 - 2.0, 2), round(10.0 + 2.0 * 10 / 14 + 2.0, 2))]
        )
        self.assertEqual(doubt.AROUND_S, 2.0)

    def test_a_line_whose_words_all_fit_is_not_listened_to_again(self):
        check = reader({"mutsuz": -9.9}, self.known)
        calls: list = []
        self.assertEqual(check.fix(self.line, 10.0, 12.0, self.asked([], calls)), self.line)
        self.assertEqual((check.looked, check.doubted, check.listened, calls), (1, 0, 0, []))
        self.assertEqual(doubt.SCORE, -10.0)

    def test_the_same_words_heard_again_leave_the_line(self):
        check = reader({"mutsuz": -12.0}, self.known)
        again = heard("o", "çok", "mutsuz", "oldu")
        self.assertEqual(check.fix(self.line, 10.0, 12.0, self.asked(again, [])), self.line)
        self.assertEqual((check.doubted, check.listened, check.replaced), (1, 1, 0))

    def test_a_word_heard_otherwise_that_does_not_read_better_enough_stays(self):
        check = reader({"mutsuz": -12.0, "mutlu": -7.0}, self.known)  # (better by 5, not more)
        again = heard("o", "çok", "mutlu", "oldu")
        self.assertEqual(check.fix(self.line, 10.0, 12.0, self.asked(again, [])), self.line)
        self.assertEqual(doubt.MARGIN, 5.0)
        check = reader({"mutsuz": -12.0, "mutlu": -6.9}, self.known)
        self.assertEqual(
            check.fix(self.line, 10.0, 12.0, self.asked(again, [])), "o çok mutlu oldu."
        )

    def test_a_capitalised_word_and_one_the_list_lacks_are_not_scored(self):
        check = reader({"Zeynep": -30.0, "hehe": -30.0}, self.known)
        calls: list = []
        got = check.fix("Zeynep hehe çok mutsuz", 10.0, 12.0, self.asked([], calls))
        self.assertEqual(got, "Zeynep hehe çok mutsuz")
        self.assertEqual(calls, [])
        # (their pieces are not masked: only the two words that may be doubted)
        self.assertEqual(
            check.scores.calls, [(["Zeynep", "hehe", "çok", "mutsuz"], ["çok", "mutsuz"])]
        )

    def test_a_line_with_no_word_to_doubt_or_of_one_word_costs_nothing(self):
        check = reader({}, self.known)
        for text in ("Zeynep Nazım!", "mutsuz", "28 3'ü"):
            self.assertEqual(check.fix(text, 10.0, 12.0, self.asked([], [])), text)
        self.assertEqual((check.looked, check.scores.calls), (0, []))

    def test_the_line_before_is_read_with_it_and_never_masked(self):
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        again = heard("o", "çok", "mutlu", "oldu")
        check.fix(self.line, 10.0, 12.0, self.asked(again, []), None, "Bugün eve geldik.")
        lines = [words for words, _masked in check.scores.calls]
        self.assertTrue(all(words[:4] == ["Bugün", "eve", "geldik", "."] for words in lines), lines)
        masked = [name for _words, places in check.scores.calls for name in places]
        self.assertNotIn("Bugün", masked)
        self.assertNotIn("geldik", masked)

    def test_the_words_after_the_line_are_read_with_it_and_never_masked(self):
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        again = heard("o", "çok", "mutlu", "oldu")
        got = check.fix(
            self.line, 10.0, 12.0, self.asked(again, []), None, "Bugün eve geldik.", "sonra gittik"
        )
        self.assertEqual(got, "o çok mutlu oldu.")
        for words, masked in check.scores.calls:
            self.assertEqual(words[:4], ["Bugün", "eve", "geldik", "."])
            self.assertEqual(words[-2:], ["sonra", "gittik"])
            self.assertFalse({"sonra", "gittik", "Bugün", "geldik"} & set(masked), masked)

    def test_no_more_than_twelve_words_after_the_line_are_read(self):
        check = reader({"mutsuz": -12.0}, self.known)
        after = " ".join(["ama"] * 20)
        check.fix(self.line, 10.0, 12.0, self.asked([], []), None, "", after)
        words, _masked = check.scores.calls[0]
        self.assertEqual(words.count("ama"), doubt.AFTER)
        self.assertEqual(doubt.AFTER, 12)

    def test_the_line_before_and_the_words_after_share_the_room_the_line_leaves(self):
        check = reader({"mutsuz": -12.0}, self.known)
        room = doubt.de_da.LONGEST - 2 - 5  # (the model's two marks, and the line's five pieces)
        before = " ".join(["biz"] * 80)
        after = " ".join(["ama"] * 12)
        check.fix(self.line, 10.0, 12.0, self.asked([], []), None, before, after)
        words, _masked = check.scores.calls[0]
        self.assertEqual(len(words) + 2, doubt.de_da.LONGEST)
        self.assertEqual(words.count("ama"), 12)  # (they fit in their half)
        self.assertEqual(words.count("biz"), room - 12)  # (the line before has the rest)
        # with little before the line, what follows it has what that leaves
        check = reader({"mutsuz": -12.0}, self.known)
        check.fix(self.line, 10.0, 12.0, self.asked([], []), None, "biz", after)
        words, _masked = check.scores.calls[0]
        self.assertEqual((words.count("biz"), words.count("ama")), (1, 12))

    def test_the_second_listening_s_words_outside_the_line_are_not_the_line_s(self):
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        # the listening began 2 s earlier: "biz geldik" before the line, "sonra" after it
        again = [
            ("biz", 8.6, 9.0), ("geldik", 9.0, 9.6), ("o", 10.0, 10.2), ("çok", 10.2, 10.7),
            ("mutlu", 10.7, 11.5), ("oldu", 11.5, 12.0), ("sonra", 12.4, 12.9),
        ]  # fmt: skip
        got = check.fix(self.line, 10.0, 12.0, self.asked(again, []))
        self.assertEqual(got, "o çok mutlu oldu.")

    def test_a_word_of_the_line_before_heard_a_moment_late_is_not_the_line_s_first(self):
        # "... derin ve" / "materyal de düşük ...": the listening heard "ve materyalde", its
        # "ve" inside the line's time
        known = _Known("derin ve materyal de düşük oldu materyalde")
        check = reader({"materyal": -12.0, "ve": -1.0}, known)
        again = [
            ("derin", 9.3, 9.7), ("ve", 9.8, 10.0), ("materyalde", 10.0, 10.9),
            ("düşük", 10.9, 11.4), ("oldu", 11.4, 12.0),
        ]  # fmt: skip
        text = "materyal de düşük oldu"
        got = check.fix(text, 10.0, 12.0, self.asked(again, []), None, "yeterince derin ve")
        self.assertEqual(got, text)
        self.assertEqual((check.listened, check.replaced), (1, 0))

    def test_the_words_after_the_line_hold_its_last_word(self):
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        # "oldu" begins before the line's last word is over: by the times alone it is the line's
        again = [
            ("o", 10.0, 10.4), ("çok", 10.4, 11.0), ("mutlu", 11.0, 11.8),
            ("oldu", 11.9, 12.2), ("sonra", 12.4, 12.9),
        ]  # fmt: skip
        got = check.fix("o çok mutsuz", 10.0, 12.0, self.asked(again, []), None, "", "oldu sonra")
        self.assertEqual(got, "o çok mutlu")
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        got = check.fix("o çok mutsuz", 10.0, 12.0, self.asked(again, []))
        self.assertEqual(got, "o çok mutsuz")  # (nothing known after it: two words for one)

    def test_after_a_pause_the_line_s_own_start_holds_its_first_word(self):
        check = reader({"gittik": -12.0, "geldik": -2.0}, self.known)
        again = heard("geldik", "eve", "sonra", start=10.0)  # (nothing heard before the line)
        got = check.fix(
            "gittik eve", 10.0, 11.0, self.asked(again, []), None, "Bugün o çok mutlu.", "sonra"
        )
        self.assertEqual(got, "geldik eve")

    def test_sound_that_is_not_here_leaves_the_line(self):
        check = reader({"mutsuz": -12.0}, self.known)
        self.assertEqual(check.fix(self.line, 10.0, 12.0, lambda lo, hi: None), self.line)
        self.assertEqual((check.doubted, check.listened), (1, 0))

    def test_two_doubted_words_are_heard_in_one_listening(self):
        check = reader(
            {"mutsuz": -12.0, "mutlu": -2.0, "gittik": -11.0, "geldik": -1.0}, self.known
        )
        calls: list = []
        again = heard("biz", "geldik", "ama", "o", "mutlu", "oldu")
        got = check.fix("biz gittik ama o mutsuz oldu", 10.0, 13.0, self.asked(again, calls))
        self.assertEqual(got, "biz geldik ama o mutlu oldu")
        self.assertEqual((check.doubted, check.listened, check.replaced, len(calls)), (2, 1, 2, 1))

    def test_doubted_words_far_apart_have_only_the_most_doubted_one_listened_to(self):
        check = reader({"mutsuz": -12.0, "gittik": -11.0, "mutlu": -2.0}, self.known)
        calls: list = []
        text = "gittik " + "ama " * 12 + "mutsuz oldu"
        again = [("mutlu", 28.2, 28.9)]
        check.fix(text, 10.0, 30.0, self.asked(again, calls))
        ((lo, hi),) = calls
        self.assertLessEqual(hi - lo, doubt.LONGEST_S)
        self.assertGreater(lo, 20.0)  # (around "mutsuz", the lower score)

    def test_with_no_time_to_score_the_line_nothing_is_done(self):
        check = reader({"mutsuz": -12.0}, self.known)
        calls: list = []
        soon = time.monotonic() + check.score_s / 2
        self.assertEqual(check.fix(self.line, 10.0, 12.0, self.asked([], calls), soon), self.line)
        self.assertEqual((check.looked, check.scores.calls, calls), (0, [], []))

    def test_with_time_to_score_but_none_to_listen_the_line_stays(self):
        check = reader({"mutsuz": -12.0}, self.known)
        calls: list = []
        soon = time.monotonic() + check.score_s + check.listen_s / 2
        self.assertEqual(check.fix(self.line, 10.0, 12.0, self.asked([], calls), soon), self.line)
        self.assertEqual((check.looked, check.doubted, check.listened, calls), (1, 1, 0, []))

    def test_what_a_scoring_and_a_listening_take_is_kept(self):
        check = reader({"mutsuz": -12.0, "mutlu": -2.0}, self.known)
        self.assertEqual((check.score_s, check.listen_s), (doubt.SCORE_S, doubt.LISTEN_S))

        def slow(lo: float, hi: float):
            time.sleep(0.05)
            return heard("o", "çok", "mutlu", "oldu")

        check.fix(self.line, 10.0, 12.0, slow)
        self.assertLess(check.score_s, doubt.SCORE_S)  # (the table answers at once)
        self.assertLess(check.listen_s, doubt.LISTEN_S)
        self.assertGreater(check.listen_s, 0.8 * doubt.LISTEN_S)
        self.assertGreaterEqual(check.seconds, 0.05)

    def test_a_line_too_long_for_the_model_stays(self):
        check = reader({"mutsuz": -12.0}, self.known)
        text = " ".join(["mutsuz"] * (doubt.de_da.LONGEST + 1))
        self.assertEqual(check.fix(text, 10.0, 40.0, self.asked([], [])), text)
        self.assertEqual(check.looked, 0)

    def test_the_switch(self):
        import os
        from unittest import mock

        for value, off in (("off", True), ("0", True), ("no", True), ("", False), ("on", False)):
            with mock.patch.dict(os.environ, {doubt.SWITCH: value}):
                self.assertEqual(doubt.switched_off(), off, value)
        self.assertEqual(doubt.SWITCH, "QITV_TURKISH_LISTEN_AGAIN")


if __name__ == "__main__":
    unittest.main()
