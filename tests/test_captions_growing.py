from array import array
from typing import Any
import unittest

from services.captions import growing, numbers_tr
from services.captions.growing import (
    JOIN_FITS,
    JOIN_PAUSE_S,
    GrowingWriter,
    agreed,
    continues,
    ends_sentence,
    joined_rest,
    place,
    words_of,
)
from services.captions.pieces import RATE, WINDOW
from services.captions.streaming import FIRST_WORD_S, MAX_LINE_CHARS, TRANSLATE_LEAD_S, Word

STEP = 0.1  # the test's blocks of sound


class Script:
    """What is said, word by word on the timeline, and a model that reads it: a stretch of sound
    is written as the words inside it; a word the stretch's end cuts comes out cut ("gü"); a word
    its start cuts is not heard at all (the model needs a word's beginning). Each sample of the
    test's sound holds its own timeline second, so the model and the detector know where they
    are."""

    def __init__(
        self,
        words: list[tuple[str, float, float]],
        cost: float = 0.0,
        stop: bool = False,
        hushed: tuple[tuple[float, float], ...] = (),
        unsure: bool = False,
        joins: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self.words = words
        self.cost = cost  # seconds a reading takes per second of sound
        self.stop = stop  # each reading ends with a full stop, as Moonshine's do
        self.hushed = hushed  # stretches inside words the detector hears no voice in
        self.unsure = unsure  # each reading writes its later words a little differently
        self.joins = joins  # two words a reading writes run together when it has both whole
        self.readings: list[tuple[float, float]] = []
        self.clock = [0.0]

    def voiced(self, t: float) -> bool:
        if any(a <= t < b for a, b in self.hushed):
            return False
        return any(start <= t < end + 0.05 for _, start, end in self.words)

    def decode(self, samples: array) -> str:
        first, last = float(samples[0]), float(samples[-1]) + 1.0 / RATE
        self.readings.append((first, last))
        self.clock[0] += self.cost * (last - first)
        out: list[str] = []
        for text, start, end in self.words:
            if start >= first and end <= last:
                if out and (out[-1], text) in self.joins:
                    out[-1] += text  # "kara kedi" heard as "karakedi"
                else:
                    out.append(text)
            elif start >= first and start < last:
                out.append(text[: max(1, len(text) // 2)])  # cut by the end: garbled
        if self.unsure:  # a shouted scene: two readings agree on little
            out = out[:2] + [w + "ı" * (len(self.readings) % 3) for w in out[2:]]
        if self.stop and out and not out[-1].endswith((".", "?", "!")):
            out[-1] += "."
        return " ".join(out)

    def decode_words(self, samples: array, offset: float) -> list[Word]:
        """The same reading with each word's own times, as a model that gives them does."""
        first, last = float(samples[0]), float(samples[-1]) + 1.0 / RATE
        said = [w for w in self.words if first <= w[1] < last]
        return [
            Word(text, i, i, start, min(end, last))
            for i, (text, (_, start, end)) in enumerate(zip(self.decode(samples).split(), said))
        ]


class Run:
    """A writer fed the script's sound in real time, the picture `lead` seconds behind it (or
    waiting where it is, `held`)."""

    def __init__(
        self,
        script: Script,
        lead: float,
        held: bool = False,
        late: float = 0.4,
        timed: bool = False,
        groups: Any = None,
        fuller: bool = False,
    ):
        self.script = script
        self.lead = lead
        self.held = held
        self.viewer = [0.0]
        self.late = late  # the detector says speech this long after the voice starts
        # `timed`: a model that gives each word's time, set up as the worker sets up the
        # Turkish Parakeet's writer (services.captions.worker._Run._maybe_stream)
        how: dict[str, Any] = (
            {"decode_words": script.decode_words, "min_speech_share": 0.05, "margin_s": 2.5}
            if timed
            else {}
        )
        if groups is not None:
            how["groups"] = groups  # the words written as one (the worker: numbers_tr.groups)
        if fuller:
            how["fuller_lines"] = True  # (the worker, for the Turkish Parakeet's writer)
        self.writer = GrowingWriter(
            script.decode,
            lambda window: script.voiced(float(window[0]) - self.late),
            lambda window: script.voiced(float(window[0])),
            self.viewer,
            clock=lambda: script.clock[0],
            **how,
        )
        self.lines: list[tuple[str, float, float, float]] = []  # text, start, end, when out
        self.t = 0.0

    def play(self, until: float) -> "Run":
        clock = self.script.clock
        while self.t < until - 1e-9:
            n = round(STEP * RATE)
            samples = array("f", (self.t + i / RATE for i in range(n)))
            clock[0] = max(clock[0], self.t + STEP)  # the block has come (readings take time)
            if not self.held:
                self.viewer[0] = max(0.0, clock[0] - self.lead)
            for text, start, end in self.writer.feed(self.t, samples):
                self.lines.append((text, start, end, clock[0]))
            self.t += STEP
        return self

    def play_segments(self, until: float, segment: float) -> "Run":
        """The sound comes a segment at a time, each once it is whole (an HLS channel's), the
        picture `lead` behind the moment: a word has from `lead - segment` to `lead` seconds
        before the picture gets to it. Between two segments the writer looks at the picture
        with no new sound, as the worker's thread does."""
        clock = self.script.clock
        n = round(STEP * RATE)
        now = 0.0
        while now < until - 1e-9:
            now += STEP
            clock[0] = max(clock[0], now)
            self.viewer[0] = max(0.0, clock[0] - self.lead)
            whole = int(now / segment + 1e-9) * segment  # the segments that have ended
            while self.t < whole - 1e-9:
                self.writer.push(self.t, array("f", (self.t + i / RATE for i in range(n))))
                self.t += STEP
            for text, start, end in self.writer.work():
                self.lines.append((text, start, end, clock[0]))
        return self

    def end(self) -> "Run":
        for text, start, end in self.writer.flush():
            self.lines.append((text, start, end, self.script.clock[0]))
        return self

    def words(self) -> list[str]:
        return [growing.norm(w) for text, *_ in self.lines for w in text.split()]

    def full_stops(self) -> list[str]:
        """The words a line ends with a full stop after."""
        return [text.split()[-1] for text, *_ in self.lines if text.endswith(".")]

    def on_time(self) -> bool:
        """Every line was out before the picture got to it (the picture `lead` behind)."""
        return all(out <= start + self.lead for _, start, _, out in self.lines)


def sentence(text: str, start: float, word_s: float = 0.4, gap: float = 0.12):
    words, t = [], start
    for w in text.split():
        words.append((w, t, t + word_s))
        t += word_s + gap
    return words


# distinct words for long synthetic speech (a model's words are seldom alike side by side)
LEXICON = (
    "araba bahçe çiçek deniz elma fener gemi halı ışık iğne jilet kalem lamba masa nehir "
    "orman pencere radyo saat tahta uçak vapur yastık zeytin anahtar bulut cadde dolap ekmek "
    "fincan gazete harita insan kapı limon mektup nokta okul pazar resim sokak tabak ufuk "
    "yaprak zaman ayna balık cami davul eldiven fırın gitar hamak ipek kilit"
).split()


def sentences(*texts: str, start: float = 1.0, pause: float = 0.25):
    """Sentences said one after the other, `pause` between them."""
    words: list[tuple[str, float, float]] = []
    t = start
    for text in texts:
        words += sentence(text, t)
        t = words[-1][2] + pause
    return words


def as_shown(run: Run) -> list[str]:
    """A run's lines as the captions show them (ui.captions_controller, 2.9.5): a line joins
    the one before when it starts within 0.3 s of that one's end, is said in 3.5 s at most,
    the two fit their two rows, and the one before is not on screen yet (the picture
    `lead` behind the moment the line came out)."""
    cues: list[list[Any]] = []
    for text, start, end, out in run.lines:
        if cues:
            first, last_end, shown = cues[-1]
            not_on_yet = first + FIRST_WORD_S > out - run.lead
            fits = len(shown) + 1 + len(text) <= JOIN_FITS
            if not_on_yet and fits and 0.0 <= start - last_end <= 0.3 and end - start <= 3.5:
                cues[-1] = [first, end, f"{shown} {text}"]
                continue
        cues.append([start, end, text])
    return [text for _first, _end, text in cues]


class FullerLinesTest(unittest.TestCase):
    """2026-12-14, the owner, 2.16.7's captions beside today's: "M feels easier to read with
    overall sentences". The captions join a short line to the one before that it follows
    closely; a model with word times started each line before the end of the one it follows,
    which they took for no line to join. Now such a line starts where that one ended."""

    BEFORE = ("Bugün hava çok güzel.",)  # (by the next one a reading's time is measured)
    SAID = ("Sadece dinledim.", "Ve beşinci sorudayız.", "Değeri yirmi bin lira.")

    def run_of(self, said: Any, fuller: bool, lead: float = 10.0) -> Run:
        run = Run(Script(said, cost=0.05), lead=lead, timed=True, fuller=fuller)
        return run.play(said[-1][2] + lead + 2.0).end()

    def said(self, pause: float = 0.25) -> Any:
        return sentences(*self.BEFORE) + sentences(*self.SAID, start=30.0, pause=pause)

    def test_short_sentences_that_follow_each_other_show_as_one(self) -> None:
        for lead in (8.0, 10.0):  # (at 8 s the utterance is written in two parts)
            with self.subTest(lead=lead):
                said = self.said()
                before = self.run_of(said, fuller=False, lead=lead)
                now = self.run_of(said, fuller=True, lead=lead)
                # the same lines of the same words ...
                self.assertEqual([text for text, *_ in now.lines], [*self.BEFORE, *self.SAID])
                self.assertEqual([text for text, *_ in now.lines], [t for t, *_ in before.lines])
                # ... that the captions took for three, and now show as one
                self.assertEqual(as_shown(before), [*self.BEFORE, *self.SAID])
                self.assertEqual(as_shown(now), [*self.BEFORE, " ".join(self.SAID)])
                self.assertTrue(now.on_time())
                # the first of them starts at its word as before, and they end where they did
                self.assertAlmostEqual(now.lines[1][1], 30.0 - FIRST_WORD_S)
                self.assertEqual(
                    [end for _t, _s, end, _o in now.lines], [e[2] for e in before.lines]
                )

    def test_what_was_said_after_a_pause_starts_at_its_word(self) -> None:
        said = self.said(pause=1.2)
        now = self.run_of(said, fuller=True)
        self.assertEqual(as_shown(now), [*self.BEFORE, *self.SAID])
        firsts = [
            start for word, start, _end in said if word in ("Bugün", "Sadece", "Ve", "Değeri")
        ]
        self.assertEqual(
            [round(start, 2) for _t, start, *_ in now.lines],
            [round(first - FIRST_WORD_S, 2) for first in firsts],
        )

    def test_lines_shown_as_one_stay_within_two_rows(self) -> None:
        texts = [f"{a.capitalize()} {b} {c}." for a, b, c in zip(*[iter(LEXICON[:48])] * 3)]
        said = sentences(*self.BEFORE) + sentences(*texts, start=30.0, pause=0.15)
        before, now = self.run_of(said, fuller=False), self.run_of(said, fuller=True)
        self.assertEqual(now.words(), before.words())  # 16 sentences, 26 s with no pause
        shown = as_shown(now)
        self.assertLess(len(shown), len(now.lines) / 2)
        self.assertTrue(all(len(text) <= JOIN_FITS for text in shown))
        self.assertTrue(now.on_time())
        # a line that begins what shows next starts at its own word, as every line did
        firsts = {round(start, 2) for _w, start, _end in said}
        begins = {text.split(". ")[0] for text in shown}
        for text, start, _end, _out in now.lines:
            if text.rstrip(".") in {b.rstrip(".") for b in begins}:
                self.assertIn(round(start + FIRST_WORD_S, 2), firsts)

    def writer_at(self, position: float, cut: bool = False) -> GrowingWriter:
        """A writer of a model with word times, the picture at `position`, its last line
        "Sadece dinledim." said from 30.0 to 31.0 (`cut`: "Sadece", the line cut there)."""
        writer = GrowingWriter(
            lambda samples: "",
            lambda window: False,
            lambda window: False,
            [position],
            clock=lambda: 100.0,
            decode_words=lambda samples, offset: [],
            fuller_lines=True,
        )
        writer.newest = position + 10.0
        writer._seen = (position - 1.0, 99.0)  # (the picture moves)
        writer._last = (29.7, 31.0)
        writer._block = (29.7, len("Sadece dinledim."))
        writer._cut = cut
        return writer

    def beside(self, writer: GrowingWriter, text: str, first: float, word_s: float = 0.4) -> float:
        words = [
            Word(word, i, i, first + i * word_s, first + (i + 1) * word_s)
            for i, word in enumerate(text.split())
        ]
        return writer._beside(words, text, first - FIRST_WORD_S)

    def test_where_a_line_that_begins_a_sentence_starts(self) -> None:
        text = "Ve beşinci sorudayız."
        # it follows closely: at the end of the line before, where the captions join it
        self.assertEqual(self.beside(self.writer_at(20.0), text, 31.1), 31.0)
        # a pause of FIRST_WORD_S and more: its own start is where they join it already
        self.assertAlmostEqual(self.beside(self.writer_at(20.0), text, 31.5), 31.2)
        # after a longer pause it is a line of its own
        writer = self.writer_at(20.0)
        self.assertAlmostEqual(self.beside(writer, text, 31.0 + JOIN_PAUSE_S + 0.1), 31.4)
        self.assertEqual(writer._block, (31.0 + JOIN_PAUSE_S + 0.1 - FIRST_WORD_S, len(text)))
        # the line before is on screen, or about to be: not joined, at its word
        self.assertAlmostEqual(self.beside(self.writer_at(30.5), text, 31.1), 30.8)
        self.assertAlmostEqual(self.beside(self.writer_at(29.8), text, 31.1), 30.8)
        # a long line is none to join
        self.assertAlmostEqual(self.beside(self.writer_at(20.0), text, 31.1, word_s=1.3), 30.8)
        # nor one that would make more than the captions' two rows hold of what shows
        writer = self.writer_at(20.0)
        writer._block = (29.7, JOIN_FITS - len(text))
        self.assertAlmostEqual(self.beside(writer, text, 31.1), 30.8)
        # (the owner, of a last short sentence one character over 84 with the two before it:
        # "why not in the first line"; the rows hold more at their smallest size)
        writer = self.writer_at(20.0)
        writer._block = (29.7, MAX_LINE_CHARS - len(text))
        self.assertEqual(self.beside(writer, text, 31.1), 31.0)
        self.assertEqual(writer._block, (29.7, MAX_LINE_CHARS + 1))
        # each line joined counts toward the two rows
        writer = self.writer_at(20.0)
        self.beside(writer, text, 31.1)
        self.assertEqual(writer._block, (29.7, len("Sadece dinledim.") + 1 + len(text)))

    def test_where_the_rest_of_a_sentence_starts(self) -> None:
        # the owner's log, 2026-12-14: "... hemen ihbarda" and then "bulundu." alone, and the
        # rest of a line cut at 84 characters alone, where the captions had room for both
        rest = "dinledim."
        # the picture just got to the line before: the captions may still be reading the one
        # before that, so it is theirs to say
        self.assertEqual(self.beside(self.writer_at(30.5, cut=True), rest, 31.1), 31.0)
        # how much their rows hold is theirs to say too
        writer = self.writer_at(20.0, cut=True)
        writer._block = (29.7, JOIN_FITS)
        self.assertEqual(self.beside(writer, rest, 31.1), 31.0)
        # the line before has been on screen for a while: not joined, at its word
        self.assertAlmostEqual(self.beside(self.writer_at(31.2, cut=True), rest, 31.3), 31.0)
        self.assertAlmostEqual(self.beside(self.writer_at(31.2, cut=True), rest, 31.2), 30.9)
        # after a pause, or long, it is a line of its own as any other
        writer = self.writer_at(20.0, cut=True)
        self.assertAlmostEqual(self.beside(writer, rest, 31.0 + JOIN_PAUSE_S + 0.1), 31.4)
        self.assertAlmostEqual(
            self.beside(self.writer_at(20.0, cut=True), "bir iki üç dört", 31.1, word_s=1.0), 30.8
        )

    def test_the_writer_knows_a_line_cut_inside_a_sentence(self) -> None:
        said = sentences(*self.BEFORE) + sentence(
            "Bu görüntülerde bir trafoda aşırı yüklenme nedeniyle büyük bir gürültüyle art arda"
            " patlama oldu.",
            30.0,
            word_s=0.25,
            gap=0.05,
        )
        now = self.run_of(said, fuller=True)
        cut, rest = now.lines[-2], now.lines[-1]
        self.assertFalse(ends_sentence(cut[0]))  # (a line too long for line_end's two rows)
        self.assertGreater(len(cut[0]) + 1 + len(rest[0]), MAX_LINE_CHARS)
        self.assertGreaterEqual(rest[1], cut[2])  # no sooner than the end of the line before
        self.assertLessEqual(rest[1] - cut[2], 0.3)
        self.assertFalse(now.writer._cut)  # (the last line ended the sentence)

    def test_a_model_without_word_times_writes_as_before(self) -> None:
        said = self.said()
        asked = Run(Script(said, cost=0.05), lead=10.0, fuller=True)
        plain = Run(Script(said, cost=0.05), lead=10.0)
        for run in (asked, plain):
            run.play(said[-1][2] + 12.0).end()
        self.assertEqual(asked.lines, plain.lines)


class HelpersTest(unittest.TestCase):
    def test_a_word_said_again_that_the_written_words_hold_once_writes_nothing_twice(self) -> None:
        # An eval drama clip at an 8 s lead: a partial reading wrote "... barış da yeter. Kardeşim"
        # (it heard "yeter" once); the next reading heard "yeter yeter. Kardeşim çok severdi ...".
        # After "yeter" and after "Kardeşim" were equally near; the earlier was taken and the line
        # read "... yeter. Kardeşim yeter. Kardeşim çok severdi ...".
        held = (
            "yapabildim ama yeter umarım. Yani yeter bence de ya. Bir sürü barış da yeter. Kardeşim"
        ).split()
        heard = (
            "Bir sürü barıştı, yeter yeter. Kardeşim çok severdi bunları, özellikle çikolatalısını."
        ).split()
        self.assertEqual(heard[continues(held, heard, 5) :][0], "çok")

    def test_a_reading_goes_on_past_the_words_written_from_it(self) -> None:
        self.assertEqual(continues(["Burada", "her"], ["Burada", "her", "gün", "yeni"]), 2)
        # written a little differently the second time: still past them
        self.assertEqual(continues(["Burada", "her"], ["burada", "her,", "gün"]), 2)
        self.assertEqual(continues(["Burada", "hep"], ["Burada", "her", "gün"]), 2)
        # a word the reading added before them
        self.assertEqual(continues(["her", "gün"], ["Burada", "her", "gün", "yeni"]), 3)
        self.assertEqual(continues([], ["Burada"]), 0)
        # a reading that begins before the words it was expected to hold (the words' times are
        # guesses): the written ones it has again are not new (2026-11-07, the owner: "Sen de
        # iletişime geç, riske atmayalım." and then "de iletişime geç, riske atmayalım.")
        written = ["Sen", "de", "iletişime", "geç,", "riske", "atmayalım."]
        heard = ["de", "iletişime", "geç,", "riske", "atmayalım.", "Tabii", "Doktor"]
        self.assertEqual(continues(written, heard), 5)
        self.assertEqual(continues(written, ["Tabii", "Doktor"]), 0)
        self.assertEqual(continues(written, ["atmayalım.", "Tabii"]), 1)
        # a written word the reading left out costs it no new word...
        self.assertEqual(continues(["bir", "hafta", "sonu"], ["bir", "hafta", "geçirmenizi"]), 2)
        # ... and one it read a little differently is still that word
        self.assertEqual(continues(["bir", "hafta", "sonu"], ["bir", "hafta", "sonun", "iyi"]), 3)
        # a written word read again in two, or two read again run together (2026-11-08)
        self.assertEqual(continues(["oraya", "Karakedi"], ["oraya", "Kara", "kedi", "yolunu"]), 3)
        written = ["oraya", "Karakedi", "yolunu"]
        self.assertEqual(continues(written, ["oraya", "Kara", "kedi", "yolunu", "kesti"]), 4)
        self.assertEqual(continues(["Kara", "kedi"], ["Karakedi", "yolunu"]), 1)

    def test_a_word_read_again_run_together_with_the_next_gives_the_next_back(self) -> None:
        # the owner, 2026-11-08: "Kara" written, a later reading had "Karakedi"
        self.assertEqual(joined_rest("Kara", "Karakedi,", ["kedi"]), "kedi,")
        self.assertEqual(joined_rest("Kara", "Karakedi", ["ke"]), "kedi")  # its end cut
        self.assertEqual(joined_rest("ben", "Bende", ["de"]), "de")
        # the same word read a little differently: nothing new in it
        self.assertIsNone(joined_rest("seviyor", "seviyorum", ["çünkü"]))
        self.assertIsNone(joined_rest("bahanemiz", "bahanemizi", ["istiyoruz"]))
        self.assertIsNone(joined_rest("gel", "geliyorum", ["iyi"]))
        self.assertIsNone(joined_rest("Kara", "Karakedi", []))  # nothing heard after it
        self.assertIsNone(joined_rest("Kara", "Karam", ["kedi"]))

    def test_two_readings_agree_without_case_or_marks(self) -> None:
        self.assertEqual(agreed(["Burada", "her", "gü"], ["burada", "her,", "gün"]), 2)
        self.assertEqual(agreed(["İyi", "akşamlar."], ["iyi", "akşamlar"]), 2)

    def test_a_mark_on_its_own_goes_with_the_word_before(self) -> None:
        self.assertEqual(words_of("geldik . ''Evet'' ,"), ["geldik.", "''Evet'',"])
        self.assertEqual(words_of(" . "), [])

    def test_a_sentence_ends_before_its_closing_quotes(self) -> None:
        self.assertTrue(ends_sentence("''Köşesindesin.''"))
        self.assertFalse(ends_sentence("köşesindesin"))

    def test_words_spread_over_the_voiced_windows_by_their_letters(self) -> None:
        step = WINDOW / RATE
        voiced = [False] * 10 + [True] * 20 + [False] * 5 + [True] * 10
        words = place(["Bir", "mücadele"], 100.0, voiced)
        self.assertAlmostEqual(words[0].start, 100.0 + 10 * step)  # not in the silence before
        self.assertLess(words[0].end, words[1].start + 1e-9)
        self.assertAlmostEqual(words[1].end, 100.0 + 45 * step)
        # nothing voiced: over all of it
        self.assertEqual(place(["a"], 5.0, [False] * 4)[0].start, 5.0)


class GrowingWriterTest(unittest.TestCase):
    def test_an_utterance_the_lead_covers_is_read_once_whole(self) -> None:
        script = Script(sentence("Tek ihtimalin kazanmak olduğu bir mücadele", 2.0))
        run = Run(script, lead=8.0).play(10.0).end()
        self.assertEqual(len(script.readings), 1)  # at its pause, never cut
        self.assertEqual(
            [t for t, *_ in run.lines], ["Tek ihtimalin kazanmak olduğu bir mücadele."]
        )
        start = run.lines[0][1]
        self.assertAlmostEqual(start, 2.0 - growing.FIRST_WORD_S, delta=0.1)  # at its first word
        self.assertTrue(run.on_time())

    def test_with_the_picture_close_no_word_is_lost_or_written_twice(self) -> None:
        # one long utterance, the picture 3 s behind: it can't wait for the pause
        text = (
            "Burada her gün yeni bir mücadele var tek ihtimalin kazanmak olduğu bir mücadele "
            "ağırlığı ölçü birimleriyle ifade edilemeyecek sorumluluklar"
        )
        script = Script(sentence(text, 1.0), cost=0.05)
        run = Run(script, lead=3.0).play(16.0).end()
        self.assertGreater(len(script.readings), 2)  # read again as it grew
        self.assertEqual(run.words(), [growing.norm(w) for w in text.split()])
        self.assertTrue(run.on_time())

    def test_what_is_read_past_the_lines_given_is_known_ahead(self) -> None:
        # 2.17.8: the spelling model reads a line with what follows it
        text = (
            "Burada her gün yeni bir mücadele var tek ihtimalin kazanmak olduğu bir mücadele "
            "ağırlığı ölçü birimleriyle ifade edilemeyecek sorumluluklar"
        )
        said = [growing.norm(w) for w in text.split()]
        run = Run(Script(sentence(text, 1.0), cost=0.05), lead=3.0)
        most = 0
        while run.t < 16.0:
            run.play(run.t + STEP)
            done = len(run.words())
            ahead = [growing.norm(w) for w in run.writer.ahead()]
            # the words after the lines so far, in order (the last may be one the sound cut)
            self.assertEqual(ahead[:-1], said[done : done + len(ahead)][:-1], (run.t, ahead))
            self.assertEqual(run.writer.ahead(most=1), run.writer.ahead()[:1])
            most = max(most, len(ahead))
        self.assertGreaterEqual(most, 2)
        run.end()
        self.assertEqual(run.writer.ahead(), [])  # everything said is in a line

    def test_no_line_ends_inside_a_number(self) -> None:
        # the owner's log, 2026-12-12: "... ve ardından 1950" / "yedide yapılan" (1957'de);
        # one utterance with no pause: lines are cut as it goes on
        text = (
            "Bu yolun üzerindeki yapılar bin altı yüz kırk tarihli bir külliye ve ardından bin "
            "dokuz yüz elli yedide yapılan yol genişletme çalışmalarında bin dokuz yüz otuz "
            "yedideki düzenlemelerle birlikte tamamen ortadan kaldırıldı"
        )
        whole = numbers_tr.written(text)

        def shown(run: Run) -> str:
            return " ".join(numbers_tr.written(t) for t, *_ in run.lines).rstrip(".")

        def play(lead: float, timed: bool, groups: Any) -> Run:
            run = Run(Script(sentence(text, 1.0), cost=0.05), lead=lead, timed=timed, groups=groups)
            return run.play(30.0).end()

        cut_in_two = 0
        for timed in (False, True):
            # the captions' distance behind live and more (10 s; 8 s before speaker marks)
            for lead in (8.0, 10.0, 12.0):
                with self.subTest(timed=timed, lead=lead):
                    cut_in_two += shown(play(lead, timed, None)) != whole
                    run = play(lead, timed, numbers_tr.groups)
                    self.assertGreater(len(run.lines), 1)
                    self.assertEqual(shown(run), whole)
                    self.assertEqual(run.words(), [growing.norm(w) for w in text.split()])
                    self.assertTrue(run.on_time())
            # the picture close: a line or two words at a time. A number that begins such a
            # line is written as far as it is clear (it may still be cut); no word is lost
            # and no line comes later for the rule
            for lead in (2.0, 3.0, 4.0, 5.0, 6.0):
                with self.subTest(timed=timed, lead=lead):
                    plain, run = play(lead, timed, None), play(lead, timed, numbers_tr.groups)
                    self.assertEqual(run.words(), [growing.norm(w) for w in text.split()])
                    self.assertEqual(run.on_time(), plain.on_time())
                    self.assertLessEqual(
                        max(out - start for _, start, _, out in run.lines),
                        max(out - start for _, start, _, out in plain.lines) + 1e-6,
                    )
        self.assertGreaterEqual(cut_in_two, 3)  # (without the rule those leads cut one)

    def test_a_waiting_picture_lets_the_utterance_end_first(self) -> None:
        # right after a tune: the picture waits until it is the captions' distance behind
        script = Script(sentence("İyi bir hafta sonu geçirmenizi diliyorum", 1.0))
        run = Run(script, lead=0.0, held=True).play(8.0).end()
        self.assertEqual(len(script.readings), 1)
        self.assertEqual(run.lines[0][0], "İyi bir hafta sonu geçirmenizi diliyorum.")

    def test_the_first_word_after_a_silence_is_heard(self) -> None:
        # the detector says speech 0.4 s late: the utterance's sound still begins before it
        script = Script([("İhtiyar", 12.0, 12.5)] + sentence("hayırlı akşamlar", 12.6))
        run = Run(script, lead=8.0, late=0.4).play(18.0).end()
        self.assertEqual(run.lines[0][0], "İhtiyar hayırlı akşamlar.")

    def test_a_very_long_utterance_ends_at_a_pause_after_its_written_words(self) -> None:
        # some 21 s without a pause that ends an utterance; a short one after every 6th word
        words, t = [], 1.0
        for i, word in enumerate(LEXICON[:40]):
            words.append((word, t, t + 0.4))
            t += 0.4 + (0.3 if i % 6 == 5 else 0.05)
        for lead in (4.0, 30.0):
            script = Script(words, cost=0.02, stop=True)
            run = Run(script, lead=lead).play(t + 2.0).end()
            self.assertEqual(run.words(), LEXICON[:40], lead)
            longest = max(last - first for first, last in script.readings)
            self.assertLessEqual(longest, growing.LONG_S + 0.5, lead)

    def test_while_translating_a_line_is_out_the_translators_time_sooner(self) -> None:
        # 2.10: a line's translation takes its time before the picture gets to it; the picture
        # is held that much further back (ui.captions_controller), which then buys it back
        words = LEXICON[:40]

        def played(lead: float, reserve: float) -> Run:
            # (said once the picture plays at either lead: the test's picture waits at 0 till then)
            script = Script(sentence(" ".join(words), 12.0, gap=0.0), cost=0.02)
            run = Run(script, lead=lead)
            run.writer.reserve = reserve
            return run.play(36.0).end()

        def before(run: Run, seconds: float) -> bool:
            return all(out <= start + seconds for _, start, _, out in run.lines)

        plain, translating = played(8.0, 0.0), played(8.0, TRANSLATE_LEAD_S)
        self.assertEqual(translating.words(), words)
        self.assertTrue(before(translating, 8.0 - TRANSLATE_LEAD_S))  # the translator's time
        self.assertFalse(before(plain, 8.0 - TRANSLATE_LEAD_S))  # at the last moment
        held = played(8.0 + TRANSLATE_LEAD_S, TRANSLATE_LEAD_S)
        self.assertEqual(held.lines, plain.lines)  # the same lines, at the same moments

    def test_readings_that_agree_on_little_still_keep_up_with_the_picture(self) -> None:
        # 2026-11-07, a shouted drama scene: readings agreed on a word at a time, a line came
        # after the picture passed it
        text = " ".join(LEXICON[:30])
        for lead in (3.0, 5.0):
            script = Script(sentence(text, 1.0, gap=0.0), cost=0.08, unsure=True)
            run = Run(script, lead=lead).play(16.0).end()
            self.assertTrue(run.on_time(), lead)
            self.assertEqual(len(run.words()), 30, lead)

    def test_a_word_said_again_and_again_is_written_as_often(self) -> None:
        text = "Kalk kalk kalk hadi kalk ayağa kalk kalk dedim sana"
        for lead in (3.0, 5.0, 8.0):
            script = Script(sentence(text, 1.0, gap=0.0), cost=0.05, stop=True)
            run = Run(script, lead=lead).play(10.0).end()
            self.assertEqual(run.words(), [growing.norm(w) for w in text.split()], lead)

    def test_speech_with_no_pause_at_all_loses_no_word_and_writes_none_twice(self) -> None:
        # music under the words holds both detectors: 24 s with no pause between words
        words = LEXICON[:60]
        for lead in (3.0, 8.0, 30.0):
            script = Script(sentence(" ".join(words), 1.0, gap=0.0), cost=0.02)
            run = Run(script, lead=lead).play(30.0).end()
            self.assertEqual(run.words(), words, lead)
            self.assertTrue(run.on_time(), lead)

    def test_sound_that_comes_a_segment_at_a_time_gets_each_line_out_in_time(self) -> None:
        # 2026-12-12, a drama's quarrel on an HLS channel (6 s segments, no pause between the
        # words): a reading's first line went out and the rest of what it had heard waited for
        # the next reading, which waits for new sound, which came a segment later, after the
        # picture had passed those words. Of 158 lines 15 came after they were said.
        words = LEXICON[:60]
        for timed in (False, True):
            for lead, segment in ((10.0, 6.0), (8.0, 6.0), (10.0, 2.0), (10.0, 4.0)):
                script = Script(sentence(" ".join(words), 1.0, gap=0.0), cost=0.05)
                run = Run(script, lead=lead, timed=timed).play_segments(42.0, segment).end()
                self.assertEqual(run.words(), words, (timed, lead, segment))
                late = [
                    (text, start, out - lead)
                    for text, start, _, out in run.lines
                    if out > start + lead
                ]
                self.assertEqual(late, [], (timed, lead, segment))

    def test_words_whose_times_were_guessed_wrong_are_still_written_once(self) -> None:
        # The words' times are spread by their letters: here they are spoken at uneven speeds,
        # so the guesses are off by up to a second (a reading's start held more written words
        # than guessed: the owner's live log, 2026-11-07, wrote a line again without its first
        # word).
        lengths = [0.9, 0.15, 0.6, 0.2, 0.8, 0.15, 0.25, 0.9, 0.3, 0.2, 0.7, 0.15]
        words, t = [], 1.0
        for i in range(48):
            length = lengths[i % len(lengths)]
            words.append((LEXICON[i], t, t + length))
            t += length + (0.12 if i % 5 == 4 else 0.02)
        names = [w for w, _, _ in words]
        for lead in (3.0, 5.0, 8.0):
            script = Script(words, cost=0.05, stop=True)
            run = Run(script, lead=lead).play(t + 2.0).end()
            self.assertEqual(run.words(), names, lead)
            self.assertTrue(run.on_time(), lead)

    def test_words_placed_a_second_early_are_not_written_again(self) -> None:
        # the same, made sure of: every word's time guessed a second early
        from unittest import mock

        place = growing.place

        def early(words, start, voiced):
            out = place(words, start, voiced)
            for w in out:
                w.start, w.end = w.start - 1.0, w.end - 1.0
            return out

        text = " ".join(LEXICON[:40])
        with mock.patch.object(growing, "place", early):
            for lead in (3.0, 5.0):
                script = Script(sentence(text, 1.0, gap=0.0), cost=0.05, stop=True)
                run = Run(script, lead=lead).play(25.0).end()
                self.assertEqual(run.words(), text.split(), lead)

    def test_a_hush_inside_a_word_is_no_place_to_cut_it(self) -> None:
        # The detector hears no voice for 0.12 s inside "bunu" (the owner's live log,
        # 2026-11-07: "Yani bütün hemşireler odada bu." then "konuşuyorlar."): nothing is
        # lost there and no full stop comes before the sentence ends.
        text = "Yani bütün hemşireler odada bunu konuşuyorlar artık her gün"
        words = sentence(text, 1.0, word_s=0.45, gap=0.03)
        bunu = next((start, end) for w, start, end in words if w == "bunu")
        middle = (bunu[0] + bunu[1]) / 2
        for lead in (3.0, 4.0, 5.0):
            script = Script(words, cost=0.05, stop=True, hushed=((middle - 0.06, middle + 0.06),))
            run = Run(script, lead=lead).play(10.0).end()
            self.assertEqual(run.words(), [growing.norm(w) for w in text.split()], lead)
            self.assertEqual(run.full_stops(), ["gün."], lead)

    def test_a_word_a_later_reading_runs_into_the_one_before_is_not_lost(self) -> None:
        # The owner's live log, 2026-11-08: a phrase like "kara kedi yolunu kesti" came as
        # "Kara" and "yolunu kesti.": a reading wrote "Kara" (its end cut "kedi"), a later one
        # ran the two together ("Karakedi") and that was taken for the written word. The other
        # way round ("Karakedi" written, read again as "Kara kedi"), "kedi" came twice.
        head = "Hediye değil mi evet söylemiyorum hazır mısın hazırım bak oraya Kara"
        tail = "yolunu kesti dedi annem ben de güldüm sonra çok güzel teşekkür ediyorum"
        words = sentence(head, 1.0, gap=0.03)
        t = words[-1][2] + 0.03
        words.append(("kedi", t, t + 1.0))  # drawn out: a reading can end inside it
        words += sentence(tail, t + 1.03, gap=0.03)
        said = [growing.norm(w) for w, _, _ in words]

        class Once(Script):  # runs the two together in one reading only
            def decode(self, samples: array) -> str:
                text = super().decode(samples)
                if "Karakedi" in text:
                    self.joins = ()
                return text

        cases = ((Script, 0.03, 2.5), (Script, 0.06, 4.0), (Once, 0.03, 3.0), (Once, 0.1, 3.0))
        for kind, cost, lead in cases:
            script = kind(words, cost=cost, stop=True, joins=(("Kara", "kedi"),))
            run = Run(script, lead=lead).play(16.0).end()
            heard = " ".join(run.words()).replace("karakedi", "kara kedi").split()
            self.assertEqual(heard, said, (kind.__name__, cost, lead))

    def test_an_utterance_the_picture_passed_is_not_read(self) -> None:
        script = Script(sentence("Geç kaldım", 1.0))
        run = Run(script, lead=0.0, held=True)
        run.viewer[0] = 50.0  # the picture is far past it
        run.play(4.0).end()
        self.assertEqual(script.readings, [])
        self.assertEqual(run.lines, [])

    def test_two_lines_never_start_or_end_alike(self) -> None:
        script = Script(sentence("Geldi. Gitti. Kaldı. Döndü.", 1.0, word_s=0.2, gap=0.05))
        run = Run(script, lead=8.0).play(6.0).end()
        starts = [s for _, s, _, _ in run.lines]
        ends = [e for _, _, e, _ in run.lines]
        self.assertEqual(len(set(starts)), len(starts))
        self.assertEqual(len(set(ends)), len(ends))
        self.assertEqual(starts, sorted(starts))

    def test_what_is_still_to_come_starts_at_the_first_word_not_out(self) -> None:
        script = Script(sentence("Burada her gün yeni bir mücadele var", 2.0))
        run = Run(script, lead=8.0).play(4.0)
        self.assertLessEqual(run.writer.frontier(), 2.0)  # going on: none of it is out
        run.play(10.0)
        self.assertAlmostEqual(run.writer.frontier(), run.writer.newest)  # all of it is out


if __name__ == "__main__":
    unittest.main()


class WorkerTest(unittest.TestCase):
    def run_of(self, script: Script, cls: Any = None):
        import queue
        import threading

        from services.captions.worker import TURKISH, _Run

        sent: list[tuple] = []
        run = object.__new__(cls or _Run)
        run.stopped, run.blocks, run.rtf, run.run = threading.Event(), queue.Queue(), 0.5, 7
        run.link = type("Link", (), {"send": staticmethod(sent.append)})()
        run._said, run.language, run.viewer = None, TURKISH, [0.0]
        run.writer = GrowingWriter(
            script.decode,
            lambda window: script.voiced(float(window[0]) - 0.3),
            lambda window: script.voiced(float(window[0])),
            run.viewer,
            clock=lambda: script.clock[0],
        )
        return run, sent

    def test_turkish_lines_reach_the_captions_capitalised_with_numbers_as_digits(self) -> None:
        script = Script(sentence("tam yirmi sekiz yıllık bir mücadele", 1.0))
        run, sent = self.run_of(script)
        t = 0.0
        while t < 6.0:
            run.blocks.put((t, array("f", (t + i / RATE for i in range(1600)))))
            t += STEP
        run.blocks.put(None)
        run._stream()
        captions = [m for m in sent if m[0] == "caption"]
        self.assertEqual([m[4] for m in captions], ["Tam 28 yıllık bir mücadele."])
        self.assertEqual(captions[0][1:3], (7, run.writer._last[0]))

    def test_a_failing_turkish_model_hands_turkish_to_qwen(self) -> None:
        # the final review: the stream's thread ended, the writer stayed, and every block piled
        # up where nothing read it (no captions, "Can't keep up", no "ended")
        import queue
        from types import SimpleNamespace

        from services.captions import worker

        run, sent = self.run_of(Script(sentence("tam yirmi sekiz yıllık bir mücadele", 1.0)))

        def broken() -> list:
            raise RuntimeError("bad allocation")

        run.writer.work = broken
        model: Any = object.__new__(worker._Model)
        model.beam = model.turkish = object()
        model.moonshine, model._folders = True, {}
        run.model = model
        run.blocks.put((0.0, array("f", bytes(4 * 1600))))
        with self.assertLogs("services.captions.worker", "WARNING") as logs:
            run._stream()
        self.assertIsNone(run.writer)  # pieces again
        self.assertIn("RuntimeError: bad allocation", logs.records[0].getMessage())
        self.assertEqual((model.beam, model.turkish, model.moonshine), (None, None, False))
        self.assertTrue(run.qwen_writes())  # Qwen writes Turkish now
        pushed: list = []

        def push(at: float, floats: Any) -> list:
            pushed.append(at)
            return []

        run.cutter = SimpleNamespace(set_max=lambda seconds: None, push=push)
        run.pieces, run.newest = queue.Queue(), 0.0
        run._take(1.0, array("f", bytes(4 * 1600)))
        self.assertEqual(pushed, [1.0])  # cut into pieces, not left in the blocks
        self.assertTrue(run.blocks.empty())
        run._maybe_stream()  # ("language", "Turkish") again: no growing writer
        self.assertIsNone(run.writer)

    def test_another_language_mid_run_hands_the_sound_back_to_pieces(self) -> None:
        # 2.13.4 (bug scan #6): ("language", name) away from Turkish kept the growing writer:
        # our Turkish Moonshine read the other language's sound (garbage, or nothing shown)
        import queue
        from types import SimpleNamespace
        from unittest import mock

        from services.captions import worker

        made: list = []
        pushed: list = []
        real = worker._Run

        def run(link, model, number, *rest, **kwargs):
            made_run, _sent = self.run_of(Script(sentence("tam yirmi sekiz yıllık", 1.0)), real)
            made_run.model, made_run.run = model, number
            made_run.start, made_run.stop = (lambda: None), made_run.stopped.set
            made_run.cutter = SimpleNamespace(
                set_max=lambda seconds: None, push=lambda at, floats: pushed.append(at) or []
            )
            made_run.pieces, made_run.newest = queue.Queue(), 0.0
            made_run._reserve = lambda: 0.0
            made_run.viewer = [0.0, 1.0]
            made.append(made_run)
            return made_run

        def model(spec):
            return SimpleNamespace(
                moonshine=True, is_speech=lambda window: False, is_voiced=lambda window: False
            )

        sound = array("f", bytes(4 * 1600))
        seen: dict = {}

        def started() -> None:
            seen["started"] = made[0].writer
            made[0]._take(0.5, sound)  # Turkish sound, for the writer

        def english() -> None:
            seen["english"] = made[0].writer
            made[0]._take(1.0, sound)  # the English sound: to pieces, not the Turkish model
            seen["english_blocks"] = [b[0] for b in made[0].blocks.queue if b is not None]

        def turkish_again() -> None:
            seen["turkish"] = made[0].writer
            seen["turkish_blocks"] = made[0].blocks.qsize()  # none of the sound before it

        def automatic() -> None:
            seen["automatic"] = made[0].writer

        messages = iter(
            [
                ("load", {}),
                ("start", 7, "http://127.0.0.1/side", 0.0, None, worker.TURKISH),
                started,
                ("language", "English"),
                english,
                ("language", worker.TURKISH),
                turkish_again,
                ("language", ""),
                automatic,
                ("quit",),
            ]
        )

        def recv():
            step = next(messages)
            while callable(step):
                step()
                step = next(messages)
            return step

        link = SimpleNamespace(conn=SimpleNamespace(recv=recv), send=lambda message: None)
        with (
            mock.patch.object(worker, "_Model", model),
            mock.patch.object(worker, "_Run", run),
            mock.patch.object(worker.threading, "Thread"),
        ):
            worker._serve(link)
        self.assertIsInstance(seen["started"], GrowingWriter)
        self.assertIsNone(seen["english"])  # pieces again
        self.assertEqual(pushed, [1.0])
        self.assertEqual(seen["english_blocks"], [0.5])  # (the Turkish sound only)
        self.assertIsInstance(seen["turkish"], GrowingWriter)  # Turkish again: a writer anew
        self.assertIsNot(seen["turkish"], seen["started"])
        self.assertEqual(seen["turkish_blocks"], 0)
        self.assertIsNone(seen["automatic"])  # none known: Qwen tells it from pieces

    def test_a_writer_that_went_while_it_read_writes_nothing_more(self) -> None:
        # 2.13.4 (bug scan #6): its thread wrote the batch it read after the writer went
        script = Script(sentence("tam yirmi sekiz yıllık bir mücadele", 1.0))
        run, sent = self.run_of(script)
        writer = run.writer
        t = 0.0
        while t < 6.0:
            run.blocks.put((t, array("f", (t + i / RATE for i in range(1600)))))
            t += STEP
        work = writer.work

        def went() -> list:
            lines = work()
            run.writer = None  # another language while it read (as `_check_guess` does too)
            return lines

        writer.work = went
        run.blocks.put(None)
        run._stream()
        self.assertEqual([m for m in sent if m[0] == "caption"], [])

    def test_a_reading_keeps_nothing_nobody_said(self) -> None:
        from types import SimpleNamespace

        from services.captions.worker import _Run

        run: Any = object.__new__(_Run)
        for text, kept in (
            ("Bu, iki bin on yedide, iki bin on yedide, iki bin on yedide!", ""),
            ("Тот самый день", ""),  # another language's letters
            ("Sevgi, iyilik ve umutla.", "Sevgi, iyilik ve umutla."),
        ):
            run.model = SimpleNamespace(
                decode=lambda samples, language, text=text, fast=False: text
            )
            self.assertEqual(run._moon_reading(array("f")), kept)


class LookbackTest(unittest.TestCase):
    def test_a_piece_leads_in_from_the_voice_the_held_detector_heard_late(self) -> None:
        from services.captions.pieces import Cutter

        def cutter(lookback: float) -> Cutter:
            return Cutter(
                lambda window: 2.5 <= float(window[0]) < 4.0,  # says speech half a second late
                lambda window: 2.0 <= float(window[0]) < 3.5,  # the voice itself
                lookback=lookback,
            )

        for lookback, start in ((0.0, 2.2), (0.6, 1.7)):
            c = cutter(lookback)
            pieces = []
            t = 0.0
            while t < 6.0:
                pieces += c.push(t, array("f", (t + i / RATE for i in range(1600))))
                t += STEP
            self.assertAlmostEqual(pieces[0].start, start, delta=0.05)


class ModelLoadTest(unittest.TestCase):
    """The captions process loads Qwen at once and, with its files given, our Turkish Parakeet
    TDT reader; the log names the model each language is written by."""

    def load(self, reader_cls: Any, loaded: list, **extra: Any) -> Any:
        """worker._Model with a fake sherpa-onnx (Qwen says "Good evening.") and `reader_cls` for
        ParakeetReader; the Turkish model's folder is named as its own."""
        import os
        import shutil
        import sys
        import tempfile
        from types import SimpleNamespace
        from unittest import mock

        from services.captions import worker

        class Recognizer:
            def create_stream(self):
                class Stream:
                    result = SimpleNamespace(text="Good evening.")

                    def set_option(self, key, value):
                        pass

                    def accept_waveform(self, rate, samples):
                        pass

                return Stream()

            def decode_stream(self, stream):
                pass

        def qwen(**_):
            loaded.append("qwen")
            return Recognizer()

        fake = SimpleNamespace(
            OfflineRecognizer=SimpleNamespace(from_qwen3_asr=qwen),
            VadModelConfig=lambda: SimpleNamespace(silero_vad=SimpleNamespace()),
            VadModel=SimpleNamespace(create=lambda config: SimpleNamespace(is_speech=bool)),
        )
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        spec = {"model": dict.fromkeys(("conv_frontend", "encoder", "decoder", "tokenizer"), "x")}
        spec.update(vad="vad.onnx", turkish=folder, **extra)
        with (
            mock.patch.dict(os.environ, {"QITV_TURKISH_PARAKEET_DIR": ""}),
            mock.patch.dict(sys.modules, {"sherpa_onnx": fake}),
            mock.patch.object(worker, "ParakeetReader", reader_cls),
        ):
            return worker._Model(spec)

    class _Parakeet:
        """Fake ParakeetReader capturing folder and Hub file overrides."""

        def __init__(self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None):
            self.folder = folder
            self.threads = threads
            self.files = files or {}
            self.known = known

        def warm(self):
            pass

        def transcribe(self, samples, width=None):
            return " iyi akşamlar "

    def test_the_encoder_decoder_and_joiner_the_load_names_are_read(self) -> None:
        # 2.16: the Hub's newer files of the model, in hub/ beside its pinned ones
        model = self.load(
            self._Parakeet,
            [],
            turkish_encoder="hub/a/e.onnx",
            turkish_decoder="hub/b/d.onnx",
            turkish_joiner="hub/c/j.onnx",
        )
        self.assertEqual(
            model.beam.files,
            {"encoder": "hub/a/e.onnx", "decoder": "hub/b/d.onnx", "joiner": "hub/c/j.onnx"},
        )
        model = self.load(self._Parakeet, [])  # no overrides: the folder's own
        self.assertEqual(model.beam.files, {})

    def test_the_turkish_model_gets_the_word_list_of_its_second_reading(self) -> None:
        # 2026-12-12 (services.captions.known_words): the list QiTV ships; none when switched off
        import os
        from unittest import mock

        from services.captions import known_words

        model = self.load(self._Parakeet, [])
        self.assertIsInstance(model.beam.known, known_words.KnownWords)
        self.assertTrue(model.beam.known.doubtful("ağrızası"))
        with mock.patch.dict(os.environ, {known_words.SWITCH: "off"}):
            model = self.load(self._Parakeet, [])
        self.assertIsNone(model.beam.known)

    def test_a_turkish_model_that_does_not_load_leaves_turkish_to_qwen(self) -> None:
        # the final review: it made the whole process fail ("Couldn't start AI captions"), in
        # every language, for good
        from services.captions import worker

        class Fails:
            def __init__(
                self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None
            ):
                raise OSError("model.onnx is damaged")

        class WarmFails:
            def __init__(
                self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None
            ):
                pass

            def warm(self):
                raise RuntimeError("bad allocation")

        for reader_cls, said in (
            (Fails, "OSError: model.onnx"),
            (WarmFails, "RuntimeError: bad"),
        ):
            with self.subTest(reader=reader_cls.__name__):
                loaded: list = []
                with self.assertLogs("services.captions.worker", "WARNING") as logs:
                    model = self.load(reader_cls, loaded)
                self.assertIn(said, logs.records[0].getMessage())
                self.assertEqual((model.beam, model.turkish, model.moonshine), (None, None, False))
                turkish = model.decode(array("f", bytes(4 * 1600)), worker.TURKISH)
                self.assertEqual(turkish, "Good evening.")  # Qwen's
                self.assertEqual(model.writes(worker.TURKISH), "Qwen3-ASR")

    def test_qwen_and_the_turkish_parakeet_load_at_once(self) -> None:
        from services.captions import worker

        loaded: list = []

        class Reader(self._Parakeet):
            def __init__(
                self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None
            ):
                super().__init__(sherpa_onnx, folder, threads=threads, files=files)
                loaded.append(("parakeet", folder.name))

        model = self.load(Reader, loaded)
        name = model.beam.folder.name
        self.assertEqual(loaded, ["qwen", ("parakeet", name)])
        self.assertIsNotNone(model.recognizer)
        self.assertEqual(model.decode(array("f", bytes(4 * 1600)), worker.TURKISH), "iyi akşamlar")
        self.assertEqual(model.wrote(), name)
        self.assertEqual(model.decode(array("f", bytes(4 * 1600)), "English"), "Good evening.")
        self.assertEqual(model.writes(worker.TURKISH), name)
        self.assertEqual(model.writes("English"), "Qwen3-ASR")

    def test_specialist_only_load_without_qwen_paths(self) -> None:
        from services.captions import worker

        loaded: list = []

        class Reader(self._Parakeet):
            def __init__(
                self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None
            ):
                super().__init__(sherpa_onnx, folder, threads=threads, files=files)
                loaded.append("parakeet")

        model = self.load(Reader, loaded, model=None, active="turkish", lazy_qwen=True)
        self.assertEqual(loaded, ["parakeet"])
        self.assertTrue(model.has_model)
        self.assertFalse(model.has_qwen())
        self.assertIsNone(model.recognizer)
        self.assertIsNotNone(model.beam)
        self.assertEqual(model.decode(array("f", bytes(4 * 1600)), worker.TURKISH), "iyi akşamlar")

    def test_lazy_qwen_and_single_model_in_ram_on_language_switch(self) -> None:
        from unittest import mock

        from services.captions import worker

        loaded: list = []

        class Reader(self._Parakeet):
            def __init__(
                self, sherpa_onnx, folder, threads=2, files=None, known=None, attention=None
            ):
                super().__init__(sherpa_onnx, folder, threads=threads, files=files)
                loaded.append("parakeet")

        model = self.load(Reader, loaded, active="turkish", lazy_qwen=True)
        self.assertEqual(loaded, ["parakeet"])
        self.assertIsNone(model.recognizer)
        self.assertIsNotNone(model.beam)
        # Switch to a Qwen-only language: Qwen loads on demand and Turkish is released.
        self.assertEqual(model.decode(array("f", bytes(4 * 1600)), "Indonesian"), "Good evening.")
        self.assertEqual(loaded, ["parakeet", "qwen"])
        self.assertIsNotNone(model.recognizer)
        self.assertIsNone(model.beam)
        self.assertIsNone(model.turkish)
        # Switch back to Turkish: Turkish reloads on demand and Qwen is released.
        with mock.patch.object(worker, "ParakeetReader", Reader):
            decoded = model.decode(array("f", bytes(4 * 1600)), worker.TURKISH)
        self.assertEqual(decoded, "iyi akşamlar")
        self.assertEqual(loaded, ["parakeet", "qwen", "parakeet"])
        self.assertIsNotNone(model.beam)
        self.assertIsNone(model.recognizer)


class TitlePrefixTest(unittest.TestCase):
    """2026-11-07, the owner: playlists name a channel after its country ("TR: …", "TR| …"): a
    channel whose captions language is not known yet takes it from there (made-up titles)."""

    def test_a_clear_prefix_names_the_language(self) -> None:
        from services.captions.languages import language_from_title as language

        self.assertEqual(language("TR: Channel One"), "Turkish")
        self.assertEqual(language("TR| Channel One"), "Turkish")
        self.assertEqual(language("TR | Channel One"), "Turkish")
        self.assertEqual(language("DE - Sport Eins"), "German")
        self.assertEqual(language("UK| News Channel"), "English")  # the United Kingdom's
        self.assertEqual(language("AR: Channel Two"), "Arabic")
        self.assertEqual(language("FR - Film Channel"), "French")
        self.assertEqual(language("TUR: Channel One"), "Turkish")
        self.assertEqual(language("Channel One", "TR | News"), "Turkish")  # its group's

    def test_anything_unclear_names_none(self) -> None:
        from services.captions.languages import language_from_title as language

        for title in (
            "Channel One",
            "HD: Channel One",
            "4K| Channel One",
            "Tr: Channel One",
            "TR Channel One",
            "TR-Channel One",
            "BE: Channel One",  # Dutch or French
            "IND: Channel One",  # a country, not a language
            "",
        ):
            self.assertEqual(language(title), "", title)

    def controller(self, title: str, group: str = ""):
        from types import SimpleNamespace

        from PySide6.QtWidgets import QApplication, QWidget

        from ui.captions_controller import CaptionsController

        QApplication.instance() or QApplication([])
        window = QWidget()
        target = SimpleNamespace(title=title, source="p", item={"group": group}, live=True)
        window.controller = SimpleNamespace(now_playing=lambda: target, live=None)
        captions = CaptionsController(window)
        captions._config_get = lambda key, default=None: default
        captions._track_language = lambda: ""
        return captions

    def test_the_controller_starts_a_guessed_language_and_says_so(self) -> None:
        captions = self.controller("TR: Channel One")
        captions._resolve_language()
        self.assertEqual(captions._language[0], "Turkish")
        self.assertTrue(captions._guessed)
        captions = self.controller("Channel One", "DE | Sport")
        captions._resolve_language()
        self.assertEqual(captions._language[0], "German")

    def test_a_language_the_viewer_chose_stays_theirs(self) -> None:
        captions = self.controller("TR: Channel One")
        captions._config_get = lambda key, default=None: (
            {captions._pick_key(): "English"} if key == "ai_captions_picks" else default
        )
        captions._resolve_language()
        self.assertEqual(captions._language[0], "English")
        self.assertFalse(captions._guessed)

    def guessed_run(self, said: list[str], language: str = "Turkish"):
        from types import SimpleNamespace
        from unittest import mock

        from services.captions.worker import _Run

        sent: list[tuple] = []
        texts = iter(said)
        model = SimpleNamespace(
            moonshine=True,
            turkish=object(),
            prepare=lambda language: None,
            is_speech=lambda window: False,
            is_voiced=lambda window: False,
            decode=lambda samples, language, fast=False: next(texts),
        )
        run = object.__new__(_Run)
        with mock.patch("services.captions.decoder.AudioDecoder"):
            _Run.__init__(
                run,
                SimpleNamespace(send=sent.append),
                model,
                4,
                "",
                0.0,
                None,
                language,
                [0.0],
                True,
            )
        with mock.patch("services.captions.worker.threading.Thread"):
            run._maybe_stream()
        return run, model, sent

    def test_a_guess_the_readings_bear_out_stands(self) -> None:
        from services.captions.growing import GrowingWriter

        said = ["Bu akşam tarih konuşacağız.", "Osmanlı devleti çok büyük bir devletti."] * 2
        run, model, sent = self.guessed_run(said)
        self.assertIsInstance(run.writer, GrowingWriter)  # Moonshine writes at once
        for _ in said:
            run._moon_reading(array("f", bytes(4 * 1600)))
        self.assertIn(("detected", 4, "Turkish"), sent)

    def test_a_guess_the_readings_belie_hands_over_to_detection(self) -> None:
        said = ["The weather is good today and we will go there."] * 4
        run, model, sent = self.guessed_run(said)
        for _ in said:
            run._moon_reading(array("f", bytes(4 * 1600)))
        self.assertEqual(run.language, "")  # not known: Qwen tells it, as without a prefix
        self.assertIsNone(run.writer)
        self.assertFalse([m for m in sent if m[0] == "detected"])

    def test_turkish_heard_on_a_file_goes_to_our_turkish_model_as_on_a_channel(self) -> None:
        # 2.11.1: a file's run (a song, a video file) starts with no language unless the viewer
        # or its audio track named one. Its pieces vote as a channel's do: Turkish locked, our
        # Turkish Moonshine takes the sound over (the growing writer) and the controller hears
        # it (which asks for that model when it isn't here: _offer_specialist).
        from types import SimpleNamespace
        from unittest import mock

        from services.captions.worker import TURKISH, _FilmRun, _Run

        said = "Bu akşam tarih konuşacağız ve Osmanlı devletini anlatacağız."
        for kind in (_Run, _FilmRun):
            with self.subTest(run=kind.__name__):
                sent: list[tuple] = []
                prepared: list[str] = []
                model = SimpleNamespace(
                    moonshine=True,
                    turkish=object(),
                    prepare=prepared.append,
                    is_speech=lambda window: False,
                    is_voiced=lambda window: False,
                )
                link = SimpleNamespace(send=sent.append)
                with (
                    mock.patch("services.captions.decoder.AudioDecoder"),
                    mock.patch("services.captions.film.FilmReader") as reader,
                    mock.patch("services.captions.worker.threading.Thread"),
                ):
                    if kind is _FilmRun:  # a file's run, as the process starts one
                        run = _FilmRun(link, model, 7, "file:///m/Şarkı.mp3", 0.0, None, "", [0.0])
                        run.start()
                        reader.return_value.start.assert_called_once()
                    else:
                        run = _Run(link, model, 7, "", 0.0, None, "", [0.0])
                    self.assertIsNone(run.writer)  # no language: Qwen's pieces first
                    for _ in range(3):
                        run._heard(said, 3.0)
                self.assertEqual(run.language, TURKISH)
                self.assertIn(TURKISH, prepared)
                self.assertIsInstance(run.writer, GrowingWriter)
                self.assertIn(("detected", 7, TURKISH), sent)
