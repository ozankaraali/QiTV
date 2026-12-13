"""Lines that were said and never shown (2026-12-11, the owner: "still some lines are skipping").

The voice detector kept the level of the voice it last heard: a quiet line after a loud one was
no speech to it. And nothing said where a line was lost: now each utterance that gives no line
is reported with its reason, and the run's log counts them.

The same day: "but we have one word sentences like peki, tamam". A word said alone was too
short for the detector, and the model wrote nothing for it with the silence that followed it:
a short voice is a piece of its own, and a short line is read twice without that silence.
"""

from __future__ import annotations

from array import array
import logging
import os
import sys
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

from services.captions import growing, pieces
from services.captions.growing import GrowingWriter
from services.captions.pieces import RATE, WINDOW, Cutter, Detectors
from services.captions.streaming import Word

STEP_S = WINDOW / RATE


class _Vad:
    """sherpa-onnx's VadModel as far as the captions use it: its answers scripted, each call
    and each `reset` written down in `calls`, in order."""

    def __init__(self, name: str, answers: list[bool], calls: list[tuple[str, str]]) -> None:
        self.name, self.answers, self.calls = name, list(answers), calls

    def is_speech(self, window: array) -> bool:
        self.calls.append((self.name, "hears"))
        return self.answers.pop(0)

    def reset(self) -> None:
        self.calls.append((self.name, "reset"))


def windows(n: int) -> array:
    return array("f", bytes(4 * WINDOW * n))


def tone(level: float) -> array:
    """A window of sound at `level` (of full scale)."""
    return array("f", [level] * WINDOW)


class DetectorsLoudSoundTest(unittest.TestCase):
    """2026-12-12, the owner: a trailer's line never showed. Under its music the detector let
    go of the voice in the middle of the sentence while the sound stayed as loud."""

    BRIDGE = round(pieces.BRIDGE_S * RATE / WINDOW)

    def speech(self, held: list[bool], levels: list[float], bridge: bool = True) -> list[bool]:
        calls: list[tuple[str, str]] = []
        self.detectors = Detectors(
            _Vad("held", held, calls), _Vad("voiced", [False] * len(held), calls), bridge=bridge
        )
        said = []
        for level in levels:
            said.append(self.detectors.is_speech(tone(level)))
            self.detectors.is_voiced(tone(level))
        return said

    def test_sound_that_stays_loud_after_a_voice_is_still_speech(self) -> None:
        held = [True] * 30 + [False] * 60 + [True] * 10
        self.assertEqual(self.speech(held, [0.1] * 100), [True] * 100)
        self.assertEqual(self.detectors.bridged, 60)
        # without the rule the sentence is cut in two
        self.assertEqual(self.speech(held, [0.1] * 100, bridge=False), held)

    def test_a_pause_ends_it_and_what_follows_needs_a_voice_of_its_own(self) -> None:
        held = [True] * 30 + [False] * 70
        levels = [0.1] * 30 + [0.001] * pieces.QUIET_WINDOWS + [0.1] * (70 - pieces.QUIET_WINDOWS)
        self.assertEqual(self.speech(held, levels), [True] * 30 + [False] * 70)

    def test_a_dip_shorter_than_a_pause_does_not_end_it(self) -> None:
        held = [True] * 30 + [False] * 30
        levels = [0.1] * 30 + [0.001] * 10 + [0.1] * 20
        self.assertEqual(self.speech(held, levels), [True] * 30 + [False] * 10 + [True] * 20)

    def test_never_for_longer_than_the_limit(self) -> None:
        held = [True] * 30 + [False] * (self.BRIDGE + 50)
        said = self.speech(held, [0.1] * len(held))
        self.assertEqual(said, [True] * (30 + self.BRIDGE) + [False] * 50)

    def test_loud_is_within_15_db_of_the_voice(self) -> None:
        held = [True] * 30 + [False] * 10
        # 15 dB under 0.1 is 0.0178
        self.assertEqual(self.speech(held, [0.1] * 30 + [0.02] * 10)[30:], [True] * 10)
        self.assertEqual(self.speech(held, [0.1] * 30 + [0.015] * 10)[30:], [False] * 10)

    def test_loud_sound_alone_is_no_speech(self) -> None:
        self.assertEqual(self.speech([False] * 40, [0.5] * 40), [False] * 40)
        self.assertEqual(self.detectors.bridged, 0)

    def test_digital_silence_is_never_loud(self) -> None:
        # a "voice" of no sound at all (a scripted detector's, a muted stream's)
        held = [True] * 10 + [False] * 10
        self.assertEqual(self.speech(held, [0.0] * 20), held)


class DetectorsForgetTest(unittest.TestCase):
    def heard(self, held: list[bool]) -> list[tuple[str, str]]:
        calls: list[tuple[str, str]] = []
        detectors = Detectors(_Vad("held", held, calls), _Vad("voiced", [False] * len(held), calls))
        for _ in held:
            detectors.is_speech(windows(1))
            detectors.is_voiced(windows(1))
        return calls

    def test_both_start_over_when_the_held_one_lets_go(self) -> None:
        calls = self.heard([False, True, True, False, False])
        # once, at the window the held detector says no speech after speech: before the
        # detector without the hold hears that window
        self.assertEqual(calls.count(("held", "reset")), 1)
        self.assertEqual(calls.count(("voiced", "reset")), 1)
        fourth = calls[6:]  # (three windows heard by both before it)
        self.assertEqual(fourth[0], ("held", "hears"))
        self.assertEqual(set(fourth[1:3]), {("held", "reset"), ("voiced", "reset")})
        self.assertEqual(fourth[3], ("voiced", "hears"))

    def test_they_start_over_after_each_stretch_of_speech(self) -> None:
        calls = self.heard([True, False, True, True, False, False, True, False])
        self.assertEqual(calls.count(("held", "reset")), 3)
        self.assertEqual(calls.count(("voiced", "reset")), 3)

    def test_never_while_the_speech_goes_on_nor_in_silence(self) -> None:
        for held in ([True] * 6, [False] * 6, [False, False, True, True]):
            calls = self.heard(held)
            self.assertNotIn(("held", "reset"), calls, held)
            self.assertNotIn(("voiced", "reset"), calls, held)

    def test_it_counts_how_often(self) -> None:
        detectors = Detectors(
            _Vad("held", [True, False, True, False], []), _Vad("voiced", [False] * 4, [])
        )
        for _ in range(4):
            detectors.is_speech(windows(1))
        self.assertEqual(detectors.forgot, 2)

    def test_the_captions_process_hears_through_them(self) -> None:
        from services.captions import worker

        calls: list[tuple[str, str]] = []
        made = [_Vad("held", [True, False], calls), _Vad("voiced", [True, False], calls)]
        fake = SimpleNamespace(
            VadModelConfig=lambda: SimpleNamespace(silero_vad=SimpleNamespace()),
            VadModel=SimpleNamespace(create=lambda config: made.pop(0)),
        )
        with (
            mock.patch.dict(os.environ, {"QITV_TURKISH_PARAKEET_DIR": ""}),
            mock.patch.dict(sys.modules, {"sherpa_onnx": fake}),
        ):
            model = worker._Model({"vad": "silero_vad.onnx"})
        self.assertIs(model.is_speech(windows(1)), True)
        self.assertIs(model.is_voiced(windows(1)), True)
        self.assertIs(model.is_speech(windows(1)), False)
        self.assertIs(model.is_voiced(windows(1)), False)
        self.assertEqual(calls.count(("held", "reset")), 1)
        self.assertEqual(calls.count(("voiced", "reset")), 1)


class SustainedVoiceTest(unittest.TestCase):
    """A quiet line may never be speech to the held detector (it wants a quarter second with no
    dip) while the one without the hold follows it: a voice that one has followed long enough
    is speech too."""

    def speech(self, voiced: list[bool], held: Any = None) -> list[bool]:
        self.calls: list[tuple[str, str]] = []
        detectors = Detectors(
            _Vad("held", held or [False] * len(voiced), self.calls),
            _Vad("voiced", voiced, self.calls),
        )
        out = []
        self.voiced = []
        for _ in voiced:
            out.append(detectors.is_speech(windows(1)))
            self.voiced.append(detectors.is_voiced(windows(1)))
        return out

    def test_a_voice_followed_long_enough_is_speech(self) -> None:
        n, hold = pieces.SUSTAINED_WINDOWS, pieces.SUSTAINED_HOLD
        voiced = [False] * 3 + [True] * (n + 10) + [False] * (hold + 5)
        speech = self.speech(voiced)
        # from its window n on, while it goes on, and for the hold after it
        self.assertEqual(speech[: 3 + n - 1], [False] * (3 + n - 1))
        self.assertEqual(speech[3 + n - 1 : 3 + n + 10 + hold - 1], [True] * (11 + hold - 1))
        self.assertEqual(speech[3 + n + 10 + hold - 1 :], [False] * 6)

    def test_a_shorter_voice_is_not(self) -> None:
        n = pieces.SUSTAINED_WINDOWS
        voiced = ([True] * (n - 1) + [False] * 2) * 3
        self.assertEqual(self.speech(voiced), [False] * len(voiced))

    def test_it_goes_on_over_the_pauses_between_words(self) -> None:
        n, hold = pieces.SUSTAINED_WINDOWS, pieces.SUSTAINED_HOLD
        voiced = [True] * n + ([False] * (hold - 1) + [True] * 2) * 3 + [False] * hold
        speech = self.speech(voiced)
        self.assertEqual(speech[n - 1 : -1], [True] * (len(voiced) - n))
        self.assertIs(speech[-1], False)

    def test_each_detector_hears_each_window_once_and_voiced_is_its_own_answer(self) -> None:
        voiced = [False, True, True, False, True] * 6
        self.speech(voiced, held=[False, True, True, True, False] * 6)
        self.assertEqual(self.voiced, voiced)
        self.assertEqual(self.calls.count(("held", "hears")), 30)
        self.assertEqual(self.calls.count(("voiced", "hears")), 30)

    def test_voiced_asked_alone_still_hears_its_window(self) -> None:
        calls: list[tuple[str, str]] = []
        detectors = Detectors(_Vad("held", [], calls), _Vad("voiced", [True, False], calls))
        self.assertEqual([detectors.is_voiced(windows(1)) for _ in range(2)], [True, False])


class BriefVoiceTest(unittest.TestCase):
    """A voice the held detector never took for speech (a word of a quarter second) starts no
    utterance: the cutter counts them."""

    def cutter(self, voiced_at: list[tuple[float, float]]) -> Cutter:
        def voiced(window: array) -> bool:
            t = float(window[0])
            return any(lo <= t < hi for lo, hi in voiced_at)

        def speech(window: array) -> bool:
            return 5.0 <= float(window[0]) < 6.0  # the held detector: one utterance, later

        cutter = Cutter(speech, voiced, lookback=0.6)
        t = 0.0
        while t < 8.0:
            cutter.push(t, array("f", (t + i / RATE for i in range(1600))))
            t += 0.1
        return cutter

    def pieces(self, voiced_at: list[tuple[float, float]], **options: Any) -> list[Any]:
        def voiced(window: array) -> bool:
            t = float(window[0])
            return any(lo <= t < hi for lo, hi in voiced_at)

        def speech(window: array) -> bool:
            return 5.0 <= float(window[0]) < 6.0  # the held detector: one utterance, later

        self.made = Cutter(speech, voiced, lookback=0.6, **options)
        out: list[Any] = []
        t = 0.0
        while t < 8.0:
            out += self.made.push(t, array("f", (t + i / RATE for i in range(1600))))
            t += 0.1
        return out

    def test_asked_to_it_gives_a_short_voice_as_a_piece_of_its_own(self) -> None:
        brief, utterance = self.pieces([(1.0, 1.2), (5.0, 6.0)], short_voices=True)
        # from its lead-in (0.3 s before the voice) to its tail (0.25 s after it)
        self.assertAlmostEqual(brief.start, 1.024 - 0.288, delta=0.01)
        self.assertAlmostEqual(brief.end, 1.216 + 0.256, delta=0.01)
        self.assertEqual(sum(brief.voiced), 6)
        self.assertAlmostEqual(brief.speech_share, 6 / len(brief.voiced), places=3)
        self.assertFalse(brief.split)
        self.assertAlmostEqual(utterance.start, 5.0 - 0.3, delta=0.05)
        self.assertEqual(self.made.brief, 0)  # (read, not lost)

    def test_not_asked_it_gives_none(self) -> None:
        self.assertEqual(len(self.pieces([(1.0, 1.2), (5.0, 6.0)])), 1)
        self.assertEqual(self.made.brief, 1)

    def test_a_window_or_two_is_no_piece_either(self) -> None:
        only = self.pieces([(1.0, 1.0 + 2 * STEP_S), (5.0, 6.0)], short_voices=True)
        self.assertEqual(len(only), 1)

    def test_two_short_voices_two_pieces_the_second_after_the_first(self) -> None:
        first, second, _utterance = self.pieces(
            [(1.0, 1.2), (2.0, 2.3), (5.0, 6.0)], short_voices=True
        )
        self.assertLess(first.end, second.start)

    def test_a_short_voice_is_cut_right_however_long_the_sound_has_run(self) -> None:
        # (the cutter forgets old sound in steps: never a short voice that has not ended)
        voices = [(1.0 + 3.7 * k, 1.2 + 3.7 * k) for k in range(16)]
        made = Cutter(
            lambda window: False,
            lambda window: any(lo <= float(window[0]) % 1000 < hi for lo, hi in voices),
            lookback=0.6,
            short_voices=True,
        )
        out: list[Any] = []
        for step in range(620):
            # (a sample says its own time, to the hundredth of a millisecond)
            t = step / 10
            out += made.push(t, array("f", (t + i / RATE for i in range(1600))))
        self.assertEqual(len(out), 16)
        for piece, (lo, _hi) in zip(out, voices):
            # nine windows of lead-in, then the first window that begins in the voice
            self.assertAlmostEqual(
                piece.start + 9 * STEP_S, lo + STEP_S / 2, delta=STEP_S / 2 + 0.001
            )
            self.assertAlmostEqual(piece.samples[0], piece.start, delta=0.001)
            self.assertEqual(len(piece.samples), len(piece.voiced) * WINDOW)
            self.assertEqual(piece.voiced.index(True), 9)

    def test_a_voice_that_goes_on_unconfirmed_is_no_short_voice(self) -> None:
        # (now and then for three seconds: music the detector without the hold half follows)
        blips = [(1.0 + 0.4 * i, 1.15 + 0.4 * i) for i in range(8)]
        only = self.pieces(blips + [(5.0, 6.0)], short_voices=True)
        self.assertEqual(len(only), 1)
        self.assertAlmostEqual(only[0].start, 5.0 - 0.3, delta=0.05)

    def test_a_short_voice_no_utterance_took_in_is_counted(self) -> None:
        self.assertEqual(self.cutter([(1.0, 1.2)]).brief, 1)
        self.assertEqual(self.cutter([(1.0, 1.2), (3.0, 3.3)]).brief, 2)

    def test_a_window_or_two_is_no_voice(self) -> None:
        self.assertEqual(self.cutter([(1.0, 1.0 + 2 * STEP_S)]).brief, 0)

    def test_the_voice_an_utterance_leads_in_from_is_not_counted(self) -> None:
        # (the held detector says speech late: the utterance takes in the voice before it)
        self.assertEqual(self.cutter([(4.6, 6.0)]).brief, 0)
        self.assertEqual(self.cutter([]).brief, 0)


class ShortLineTest(unittest.TestCase):
    """A word or two said alone ("Peki.", "Tamam."): the model writes it when the sound ends
    right after the voice, and nothing when half a second of silence follows. A short line is
    read twice that way, a little more and a little less sound before it, and written when
    both readings say the same; when they differ, the whole piece is read as before and sides
    with one of them, or the line is not written."""

    def lines_of(
        self,
        speech: tuple[int, int],
        voiced: Any,
        said: list[str],
        *,
        short_lines: bool = True,
    ) -> list[tuple[str, float, float]]:
        """Sound from second 10: the held detector says speech for the windows `speech` (first,
        one past the last), the one without the hold for `voiced` (or each of several such
        spans); each reading answers with the next of `said`. The readings (samples, offset)
        are in `self.readings`."""
        heard = [0, 0]
        spans = [voiced] if isinstance(voiced, tuple) else list(voiced)

        def is_speech(_window: array) -> bool:
            heard[0] += 1
            return speech[0] <= heard[0] - 1 < speech[1]

        def is_voiced(_window: array) -> bool:
            heard[1] += 1
            return any(first <= heard[1] - 1 < end for first, end in spans)

        self.readings: list[tuple[int, float]] = []
        answers = list(said)

        def decode_words(samples: array, offset: float) -> list[Word]:
            self.readings.append((len(samples), offset))
            text = answers.pop(0)
            return [
                Word(word, i, i, offset + 0.25 + 0.2 * i, offset + 0.4 + 0.2 * i)
                for i, word in enumerate(text.split())
            ]

        self.dropped: list[str] = []
        writer = GrowingWriter(
            lambda _samples: "",
            is_speech,
            is_voiced,
            [0.0],
            clock=lambda: 100.0,
            decode_words=decode_words,
            min_speech_share=0.05,
            short_lines=short_lines,
            dropped=lambda why, start, end: self.dropped.append(why),
        )
        return writer.feed(10.0, windows(max(speech[1], spans[-1][1]) + 60))

    def test_a_short_line_is_read_twice_without_the_silence_after_its_voice(self) -> None:
        # the voice: windows 10 to 25 (half a second); its piece starts at window 1
        lines = self.lines_of((10, 26), (10, 26), ["Tamam.", "Tamam."])
        self.assertEqual([line[0] for line in lines], ["Tamam."])
        # 0.2 s and 0.1 s of sound before the voice, 0.1 s after it
        voice = 16 * WINDOW
        self.assertEqual(
            [length for length, _offset in self.readings],
            [3200 + voice + 1600, 1600 + voice + 1600],
        )
        self.assertAlmostEqual(self.readings[0][1], 10.0 + 10 * STEP_S - 0.2, places=3)
        self.assertAlmostEqual(self.readings[1][1], 10.0 + 10 * STEP_S - 0.1, places=3)
        self.assertEqual(self.dropped, [])

    def test_two_readings_that_differ_and_a_whole_one_that_is_neither_give_no_line(self) -> None:
        lines = self.lines_of((10, 26), (10, 26), ["Vay.", "Yok.", "Bu."])
        self.assertEqual(lines, [])
        self.assertEqual(self.dropped, [growing.DIFFER])
        # the third reading: the piece whole, as it was read before (windows 1 to 33)
        self.assertEqual(self.readings[2], (33 * WINDOW, 10.0 + STEP_S))

    def test_the_whole_reading_sides_with_one_of_two_that_differ(self) -> None:
        # (a quiet line: the shorter lead cut into its first sound)
        lines = self.lines_of((10, 26), (10, 26), ["Buraya gel.", "oraya gel.", "Buraya gel."])
        self.assertEqual([line[0] for line in lines], ["Buraya gel."])
        self.assertEqual(self.dropped, [])
        lines = self.lines_of((10, 26), (10, 26), ["Oraya gel.", "Buraya gel.", "buraya gel"])
        self.assertEqual([line[0] for line in lines], ["buraya gel."])

    def test_a_whole_reading_that_wrote_nothing_sides_with_neither(self) -> None:
        self.assertEqual(self.lines_of((10, 26), (10, 26), ["Vay.", "", ""]), [])
        self.assertEqual(self.dropped, [growing.DIFFER])
        self.assertEqual(len(self.readings), 3)

    def test_two_readings_alike_need_no_third(self) -> None:
        self.lines_of((10, 26), (10, 26), ["Tamam.", "tamam"])
        self.assertEqual(len(self.readings), 2)

    def test_neither_writing_anything_is_nothing_written(self) -> None:
        self.assertEqual(self.lines_of((10, 26), (10, 26), ["", ""]), [])
        self.assertEqual(self.dropped, [growing.NOTHING_WRITTEN])

    def test_the_same_letters_cut_into_words_otherwise_are_the_same(self) -> None:
        lines = self.lines_of((10, 30), (10, 30), ["Hiç bir yere.", "Hiçbir yere!"])
        self.assertEqual([line[0] for line in lines], ["Hiç bir yere."])

    def test_a_voice_the_held_detector_never_took_is_read_the_same_way(self) -> None:
        lines = self.lines_of((0, 0), (10, 18), ["Peki.", "Peki."])
        self.assertEqual([line[0] for line in lines], ["Peki."])
        self.assertEqual(len(self.readings), 2)

    def test_short_voices_far_apart_in_one_utterance_are_each_read_on_their_own(self) -> None:
        # ("Peki." and, 0.8 s later, "Tamam.": the held detector's hold joins them, and the
        # model, given both with the silence between them, wrote one of them or neither)
        lines = self.lines_of(
            (10, 70), [(10, 20), (45, 58)], ["Peki.", "Peki.", "Tamam.", "Tamam."]
        )
        self.assertEqual(" ".join(line[0] for line in lines), "Peki. Tamam.")
        self.assertEqual(
            [length for length, _offset in self.readings],
            [
                3200 + 10 * WINDOW + 1600,
                1600 + 10 * WINDOW + 1600,
                3200 + 13 * WINDOW + 1600,
                1600 + 13 * WINDOW + 1600,
            ],
        )
        self.assertAlmostEqual(self.readings[2][1], 10.0 + 45 * STEP_S - 0.2, places=3)
        self.assertEqual(self.dropped, [])

    def test_of_several_short_voices_the_one_read_two_ways_is_left_out(self) -> None:
        lines = self.lines_of((10, 70), [(10, 20), (45, 58)], ["Peki.", "Peki.", "Vay.", "Yok."])
        self.assertEqual([line[0] for line in lines], ["Peki."])
        self.assertEqual(len(self.readings), 4)  # (no whole reading: it has both voices)
        self.assertEqual(self.dropped, [growing.DIFFER])

    def test_several_short_voices_all_read_two_ways_give_no_line(self) -> None:
        lines = self.lines_of((10, 70), [(10, 20), (45, 58)], ["Bu.", "Yo.", "Vay.", "Yok."])
        self.assertEqual(lines, [])
        self.assertEqual(self.dropped, [growing.DIFFER, growing.DIFFER])

    def test_voices_less_than_a_pause_apart_are_one_voice(self) -> None:
        # (0.3 s between them: words of one line)
        lines = self.lines_of((10, 50), [(10, 20), (30, 40)], ["Tamam, geldim.", "Tamam geldim."])
        self.assertEqual([line[0] for line in lines], ["Tamam, geldim."])
        self.assertEqual(self.readings[0][0], 3200 + 30 * WINDOW + 1600)

    def test_a_long_voice_among_them_and_the_utterance_is_read_whole(self) -> None:
        # (a one-word line between sentences came out right read whole: 30 of 31)
        lines = self.lines_of((10, 110), [(10, 20), (45, 100)], ["Peki. Ben de seninle geliyorum."])
        self.assertEqual(" ".join(line[0] for line in lines), "Peki. Ben de seninle geliyorum.")
        self.assertEqual(len(self.readings), 1)

    def test_a_window_or_two_of_voice_in_an_utterance_is_not_read(self) -> None:
        lines = self.lines_of((10, 70), [(10, 26), (50, 52)], ["Tamam.", "Tamam."])
        self.assertEqual([line[0] for line in lines], ["Tamam."])
        self.assertEqual(len(self.readings), 2)
        self.assertEqual(self.readings[0][0], 3200 + 16 * WINDOW + 1600)  # the first voice's

    def test_a_longer_line_is_read_once_and_whole(self) -> None:
        # (a voice of 1.6 s)
        lines = self.lines_of((10, 60), (10, 60), ["Bugün size önemli bir haberim var."])
        self.assertEqual([line[0] for line in lines], ["Bugün size önemli bir haberim var."])
        self.assertEqual(self.readings, [((9 + 50 + 8) * WINDOW, 10.0 + STEP_S)])  # its piece

    def test_not_asked_a_short_line_is_read_once_and_whole_as_before(self) -> None:
        lines = self.lines_of((10, 26), (10, 26), ["Tamam."], short_lines=False)
        self.assertEqual([line[0] for line in lines], ["Tamam."])
        self.assertEqual(len(self.readings), 1)
        self.assertEqual(self.lines_of((0, 0), (10, 18), [], short_lines=False), [])

    def test_a_part_of_an_utterance_cut_long_is_no_short_line(self) -> None:
        # (its first words were written while it went on: what follows continues them)
        writer = GrowingWriter(
            lambda _samples: "",
            lambda _window: False,
            lambda _window: False,
            [0.0],
            decode_words=lambda samples, offset: [],
            short_lines=True,
        )
        voiced = [False] * 9 + [True] * 16 + [False] * 8
        piece = pieces.Piece(10.0, 10.0 + 33 * STEP_S, windows(33), 0.5, voiced=voiced)
        utterance = growing._Utterance(10.0)
        self.assertEqual(writer._short_voices(utterance, piece), [(9, 25)])
        piece.split = True
        self.assertEqual(writer._short_voices(utterance, piece), [])
        piece.split = False
        utterance.written = [Word("Peki", 0, 0, 10.3, 10.5)]
        self.assertEqual(writer._short_voices(utterance, piece), [])

    def test_without_word_times_lines_are_read_as_before(self) -> None:
        writer = GrowingWriter(
            lambda _samples: "",
            lambda _window: False,
            lambda _window: False,
            [0.0],
            short_lines=True,
        )
        self.assertFalse(writer.short_lines)
        self.assertFalse(writer.cutter.short_voices)

    def test_the_turkish_model_reads_short_lines_so(self) -> None:
        from services.captions import worker

        run = bare_run()
        run.language = worker.TURKISH
        run.model.moonshine = True
        run.model.beam = SimpleNamespace(transcribe_words=lambda samples, offset=0.0: [])
        with mock.patch("services.captions.worker.threading.Thread"):
            run._maybe_stream()
        self.assertTrue(run.writer.short_lines)
        self.assertTrue(run.writer.cutter.short_voices)


class DroppedUtteranceTest(unittest.TestCase):
    """The growing writer says which utterance gave no line, and why."""

    def dropped_of(
        self,
        speech_s: float,
        words: list[tuple[str, float, float]],
        *,
        min_speech_share: float = 0.05,
        viewer_at: float = 0.0,
    ) -> list[tuple[str, float, float]]:
        """An utterance of `speech_s` of speech from second 10, read as `words` (text, start
        and end in it): what the writer reports as dropped (its lines in `self.lines`)."""
        speech = round(speech_s / STEP_S)
        heard = [0]

        def is_speech(_window: array) -> bool:
            heard[0] += 1
            return heard[0] <= speech

        def decode_words(_samples: array, offset: float) -> list[Word]:
            return [
                Word(text, i, i, offset + a, offset + b) for i, (text, a, b) in enumerate(words)
            ]

        dropped: list[tuple[str, float, float]] = []
        writer = GrowingWriter(
            lambda _samples: "",
            is_speech,
            lambda _window: True,
            [viewer_at],
            clock=lambda: 100.0,
            decode_words=decode_words,
            min_speech_share=min_speech_share,
            dropped=lambda why, start, end: dropped.append((why, start, end)),
        )
        self.lines = writer.feed(10.0, windows(speech + round(1.5 / STEP_S)))
        self.ended = writer.ended
        return dropped

    def test_an_utterance_that_gives_a_line_is_not_reported(self) -> None:
        dropped = self.dropped_of(2.0, [("Selam,", 0.4, 0.7), ("nasılsın?", 0.8, 1.3)])
        self.assertEqual([line[0] for line in self.lines], ["Selam, nasılsın?"])
        self.assertEqual(dropped, [])
        self.assertEqual(self.ended, 1)

    def test_one_the_model_wrote_nothing_for(self) -> None:
        dropped = self.dropped_of(2.0, [])
        self.assertEqual(self.lines, [])
        self.assertEqual([why for why, _start, _end in dropped], [growing.NOTHING_WRITTEN])
        _why, start, end = dropped[0]
        self.assertAlmostEqual(start, 10.0, delta=0.05)
        self.assertGreater(end, 12.0)
        self.assertEqual(self.ended, 1)

    def test_one_with_too_little_speech(self) -> None:
        # (five windows of speech in a piece of thirteen, with its tail)
        dropped = self.dropped_of(5 * STEP_S, [("Selam.", 0.1, 0.3)], min_speech_share=0.5)
        self.assertEqual(self.lines, [])
        self.assertEqual([why for why, _start, _end in dropped], [growing.LITTLE_SPEECH])

    def test_one_the_picture_was_past(self) -> None:
        dropped = self.dropped_of(2.0, [("Selam.", 0.4, 0.9)], viewer_at=60.0)
        self.assertEqual(self.lines, [])
        self.assertEqual([why for why, _start, _end in dropped], [growing.PASSED])


class GuardedReadingTest(unittest.TestCase):
    """A reading the guards drop whole (a credit, a loop nobody spoke) is counted, and named in
    Settings' detailed log."""

    def reader(self, tokens: list[str]) -> Any:
        from pathlib import Path

        from services.captions.parakeet_reading import ParakeetReader

        result = SimpleNamespace(
            text="".join(tokens).strip(),
            tokens=tokens,
            timestamps=[0.1 * (i + 1) for i in range(len(tokens))],
            durations=[0.08] * len(tokens),
        )
        stream = SimpleNamespace(result=result, accept_waveform=lambda rate, samples: None)
        recognizer = SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda s: None)
        sherpa = SimpleNamespace(
            OfflineRecognizer=SimpleNamespace(from_transducer=lambda **kwargs: recognizer)
        )
        return ParakeetReader(sherpa, Path("/tmp/pk"))

    def test_a_dropped_reading_is_counted_and_named(self) -> None:
        reader = self.reader([" Abone", " ol", "."])
        with self.assertLogs("services.captions.parakeet_reading", logging.DEBUG) as logs:
            self.assertEqual(reader.transcribe_words(windows(30)), [])
        self.assertEqual(reader.guarded, 1)
        self.assertEqual(
            [(r.levelno, r.getMessage()) for r in logs.records],
            [(logging.DEBUG, "AI captions: the guards dropped a reading: 'Abone ol.'")],
        )

    def test_no_words_is_told_from_words_the_guards_drop(self) -> None:
        from services.captions import guards

        for text in ("", " . ", "language Turkish<asr_text>", "system."):
            self.assertTrue(guards.blank(text), text)
            self.assertEqual(guards.clean(text), "")
        for text in ("Altyazı M.K.", "Abone ol.", "language Turkish<asr_text> Abone ol."):
            self.assertFalse(guards.blank(text), text)
            self.assertEqual(guards.clean(text), "")
        self.assertFalse(guards.blank("language Turkish<asr_text> Merhaba."))
        self.assertEqual(guards.clean("language Turkish<asr_text> Merhaba."), "Merhaba.")

    def test_a_reading_of_nothing_and_one_that_shows_are_not(self) -> None:
        for tokens in ([], [" ."], [" Merhaba", " dünya", "."]):
            reader = self.reader(tokens)
            with self.assertNoLogs("services.captions.parakeet_reading", logging.DEBUG):
                reader.transcribe_words(windows(30))
            self.assertEqual(reader.guarded, 0, tokens)


def bare_run() -> Any:
    """A captions run without its stream, its sound or its threads; `run.counts` is what its
    model says the voice detector and the guards did so far."""
    from services.captions import worker

    counts = {"forgot": 0, "guarded": 0}
    model = SimpleNamespace(
        is_speech=lambda window: False,
        is_voiced=lambda window: False,
        prepare=lambda language: None,
        forgot=lambda: counts["forgot"],
        guarded=lambda: counts["guarded"],
    )
    run: Any = object.__new__(worker._Run)
    with mock.patch("services.captions.decoder.AudioDecoder"):
        worker._Run.__init__(
            run, SimpleNamespace(send=lambda message: None), model, 3, "", 0.0, None, "", [0.0]
        )
    run.counts = counts
    return run


def sound(seconds: int) -> array:
    return array("f", bytes(4 * 16000 * seconds))


class TallyTest(unittest.TestCase):
    """The run's log: what became of its sound, in counts (each loss named in Settings'
    detailed log)."""

    def tally(self, run: Any) -> str:
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run._tally()
        self.assertEqual([r.levelno for r in logs.records], [logging.INFO])
        return str(logs.records[0].getMessage())

    def test_a_lost_utterance_is_counted_and_named_in_the_detailed_log(self) -> None:
        run = bare_run()
        with self.assertLogs("services.captions.worker", logging.DEBUG) as logs:
            run._dropped(growing.LITTLE_SPEECH, 12.0, 13.5)
            run._dropped(growing.LITTLE_SPEECH, 20.0, 21.0)
            run._dropped(growing.NOTHING_WRITTEN, 30.0, 31.0)
        self.assertEqual(run.tally[growing.LITTLE_SPEECH], 2)
        self.assertEqual(run.tally[growing.NOTHING_WRITTEN], 1)
        self.assertEqual({r.levelno for r in logs.records}, {logging.DEBUG})
        self.assertEqual(
            logs.records[0].getMessage(),
            "AI captions: run 3: no line for 12.0-13.5 s: " + growing.LITTLE_SPEECH,
        )

    def test_the_log_says_what_became_of_the_sound(self) -> None:
        run = bare_run()
        run._take(0.0, sound(90))
        for start in (10.0, 20.0, 30.0):
            run._write("Qwen3-ASR", "eve", "Eve.", start, start + 1.0)
        run._dropped(growing.LITTLE_SPEECH, 40.0, 41.0)
        run._dropped(growing.NOTHING_WRITTEN, 50.0, 51.0)
        run._dropped(growing.NOTHING_WRITTEN, 60.0, 61.0)
        run.counts.update(forgot=4, guarded=1)
        self.assertEqual(
            self.tally(run),
            "AI captions: run 3, 90 s of sound: 3 lines; no line for 3 utterances "
            f"(2 {growing.NOTHING_WRITTEN}, 1 {growing.LITTLE_SPEECH}); "
            "the guards dropped 1 reading; the voice detector: started over 4 times",
        )

    def test_only_what_the_run_itself_did_is_counted(self) -> None:
        # (the detector and the Turkish model are the process's: they count across its runs)
        counts = {"forgot": 7, "guarded": 2}
        from services.captions import worker

        run: Any = object.__new__(worker._Run)
        model = SimpleNamespace(
            is_speech=lambda window: False,
            is_voiced=lambda window: False,
            prepare=lambda language: None,
            forgot=lambda: counts["forgot"],
            guarded=lambda: counts["guarded"],
        )
        with mock.patch("services.captions.decoder.AudioDecoder"):
            worker._Run.__init__(
                run, SimpleNamespace(send=lambda message: None), model, 3, "", 0.0, None, "", [0.0]
            )
        run._take(0.0, sound(30))
        counts.update(forgot=9)
        self.assertEqual(
            self.tally(run),
            "AI captions: run 3, 30 s of sound: 0 lines; the voice detector: started over 2 times",
        )

    def test_a_run_that_lost_nothing_says_so_in_one_short_line(self) -> None:
        run = bare_run()
        run._take(0.0, sound(30))
        run._write("Qwen3-ASR", "eve", "Eve.", 10.0, 11.0)
        self.assertEqual(self.tally(run), "AI captions: run 3, 30 s of sound: 1 line")

    def test_a_run_with_no_sound_says_nothing(self) -> None:
        run = bare_run()
        with self.assertNoLogs("services.captions.worker", logging.INFO):
            run._tally()

    def test_a_line_written_after_the_picture_got_to_it_is_counted(self) -> None:
        from services.captions import worker

        run = bare_run()
        run._take(0.0, sound(30))
        run.viewer[0] = 10.0
        run._write("Qwen3-ASR", "eve", "Eve.", 12.0, 13.0)  # in time
        run._write("Qwen3-ASR", "eve", "Eve.", 9.0, 11.0)  # its words are being said
        run._write("Qwen3-ASR", "eve", "Eve.", 5.0, 6.0)  # past: it never shows
        self.assertEqual(run.tally[worker.LATE], 2)
        self.assertEqual(run.tally[worker.TOO_LATE], 1)
        self.assertIn("3 lines (2 late, 1 of them never shown)", self.tally(run))

    def test_the_voices_too_short_for_the_detector_are_in_it(self) -> None:
        run = bare_run()
        run._take(0.0, sound(30))
        run.cutter.brief = 5
        self.assertEqual(
            self.tally(run),
            "AI captions: run 3, 30 s of sound: 0 lines; "
            "the voice detector: 5 voices never read",
        )

    def test_stopping_the_run_writes_it_once(self) -> None:
        run = bare_run()
        run._take(0.0, sound(30))
        with self.assertLogs("services.captions.worker", logging.INFO) as logs:
            run.stop()
            run.stop()
        self.assertEqual(len([r for r in logs.records if "of sound" in r.getMessage()]), 1)

    def test_a_long_run_writes_it_now_and_then(self) -> None:
        from services.captions import worker

        run = bare_run()
        run._take(0.0, sound(30))
        now = [1000.0]
        with mock.patch.object(worker.time, "monotonic", lambda: now[0]):
            run._tallied = now[0]
            with self.assertNoLogs("services.captions.worker", logging.INFO):
                run._tally_due()
            now[0] += worker.TALLY_S + 1.0
            with self.assertLogs("services.captions.worker", logging.INFO) as logs:
                run._tally_due()
                run._tally_due()
        self.assertEqual(len(logs.records), 1)

    def test_a_turkish_line_the_guards_drop_is_reported(self) -> None:
        from services.captions import worker

        run = bare_run()
        lines = [("Abone ol.", 1.0, 2.0), ("Тот самый день", 3.0, 4.0), ("Merhaba.", 5.0, 6.0)]
        run.writer = SimpleNamespace(
            push=lambda at, floats: None,
            work=lambda: lines,
            reserve=0.0,
            cutter=SimpleNamespace(brief=0),
        )
        run.blocks.put((0.0, sound(1)))
        run.blocks.put(None)
        run._stream()
        self.assertEqual(run.tally[worker.GUARDED], 1)
        self.assertEqual(run.tally[worker.OTHER_LETTERS], 1)
        self.assertEqual(run.tally[worker._LINES], 1)

    def test_a_piece_that_gives_no_line_is_reported_too(self) -> None:
        # (the other languages' path: pieces, each read once)
        from services.captions.pieces import Piece

        run = bare_run()
        texts = ["", "Altyazı M.K.", "last"]

        def decode(samples: array, language: str, fast: bool = False) -> str:
            text = texts.pop(0)
            if text == "last":
                run.stopped.set()
            return text

        run.model = SimpleNamespace(
            has_model=True, recognizer=object(), decode=decode, wrote=lambda: "Qwen3-ASR"
        )
        run.language = "English"
        run.pieces.put(Piece(10.0, 12.0, sound(2), 0.1))  # music the detector caught
        for start in (20.0, 30.0, 40.0):
            run.pieces.put(Piece(start, start + 2.0, sound(2), 0.9))
        run._recognize()
        self.assertEqual(run.tally[growing.LITTLE_SPEECH], 1)
        self.assertEqual(run.tally[growing.NOTHING_WRITTEN], 1)
        self.assertEqual(run.tally[worker_guarded()], 1)


def worker_guarded() -> str:
    from services.captions import worker

    return str(worker.GUARDED)


class _Child:
    """The captions process as its supervisor sees it: a thread at the other end of a real
    Pipe that waits for ("quit",), says `last` (its messages) and ends, or with `hangs` stays."""

    def __init__(self, last: list[tuple], *, hangs: bool = False) -> None:
        import multiprocessing
        import threading

        self.conn, self._end = multiprocessing.Pipe(duplex=True)
        self._last, self._hangs = last, hangs
        self.got: list[tuple] = []
        self.joins: list[Any] = []  # how long it was waited for, each time
        self.killed = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            message = self._end.recv()
            self.got.append(message)
            if message[0] == "quit":
                break
        for message in self._last:
            self._end.send(message)
        if self._hangs:
            self.killed.wait(10.0)
        self._end.close()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: Any = None) -> None:
        self.joins.append(timeout)
        self._thread.join(timeout)

    def kill(self) -> None:
        self.killed.set()


class LastWordsTest(unittest.TestCase):
    """2026-12-12, the first run of the app with the counts: closed after three minutes, and its
    log had none. A run writes its counts as it stops, the process stops as it is told to quit,
    and its supervisor had stopped listening by then."""

    def quit(self, child: _Child, *before: tuple) -> list[tuple]:
        """The supervisor's whole life with `child`, told to quit after sending `before`; what
        it passed on to the GUI."""
        import queue

        from PySide6.QtWidgets import QApplication

        from services.captions import process

        QApplication.instance() or QApplication([])
        outbox: "queue.Queue[Any]" = queue.Queue()
        for message in before:
            outbox.put(message)
        outbox.put(None)
        supervisor = process._Supervisor(child.conn, child, outbox, 1)
        passed: list[tuple] = []
        supervisor.message.connect(lambda _serial, message: passed.append(message))
        with (
            mock.patch.object(process, "_POLL_S", 0.02),
            mock.patch.object(process, "_QUIT_GRACE_S", 0.4),
        ):
            supervisor.run()  # (here, not on its thread: it ends when the child has)
        return passed

    def test_what_the_process_logs_as_it_quits_is_in_the_log(self) -> None:
        tally = "AI captions: run 1, 150 s of sound: 31 lines"
        child = _Child([("log", logging.INFO, tally)])
        with self.assertLogs("services.captions.process", level="INFO") as log:
            self.quit(child, ("stop",))
        self.assertEqual(child.got, [("stop",), ("quit",)])
        self.assertEqual(log.output, [f"INFO:services.captions.process:captions: {tally}"])

    def test_only_its_log_lines_are_taken_from_a_process_that_is_quitting(self) -> None:
        # (run 40: read as a log line, its number would be a level the log shows)
        last = [("caption", 40, 11.0, 12.0, "Evet."), ("log", logging.WARNING, "the last one")]
        child = _Child(last)
        with self.assertLogs("services.captions.process", level="INFO") as log:
            passed = self.quit(child)
        self.assertEqual(passed, [])  # (the GUI may be closing: nothing more is its to hear)
        self.assertEqual(log.output, ["WARNING:services.captions.process:captions: the last one"])

    def test_one_that_says_nothing_more_ends_as_before(self) -> None:
        child = _Child([])
        with self.assertNoLogs("services.captions.process", level="INFO"):
            self.assertEqual(self.quit(child), [])
        self.assertFalse(child.is_alive())
        self.assertFalse(child.killed.is_set())

    def test_one_that_does_not_end_is_killed_after_the_same_wait(self) -> None:
        child = _Child([("log", logging.INFO, "still here")], hangs=True)
        with self.assertLogs("services.captions.process", level="INFO") as log:
            self.quit(child)
        self.assertTrue(child.killed.is_set())
        # listened to for the whole grace: no second one to wait for it, then the kill's
        self.assertEqual(child.joins, [0.0, 1.0])
        self.assertEqual(len(log.output), 1)


if __name__ == "__main__":
    unittest.main()
