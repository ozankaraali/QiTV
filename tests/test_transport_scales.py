"""The seek bar's scales on the player controls: the programme, the last 3 hours or all of it,
picked on the chip under the bar or with Z."""

import json
import os
from pathlib import Path
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from test_transport_timeshift import NOW, timeline

from ui.overlays.painting import ui_units
from ui.overlays.seek_scale import Scale, Span
from ui.overlays.transport import GAP_PX, Transport
from ui.theme import PALETTE

DAY = 86_400.0  # a channel's 24 h server window, its live edge at DAY (19:42)
BEHIND = DAY - 3_600.0  # an hour behind live (18:42)
FILM = Span(DAY - 4_800.0, DAY + 3_300.0, "The Long Harbour")  # 18:22 to 20:37
QUIZ = Span(DAY - 16_200.0, DAY - 9_000.0, "Quay Quiz")  # 15:12 to 17:12
NEWS = Span(DAY - 9_000.0, DAY - 4_800.0, "Evening News")  # 17:12 to 18:22
GUIDE = [FILM, QUIZ, NEWS]  # (not in time order) and nothing before 15:12
ALL_THREE = (Scale.PROGRAMME, Scale.HOURS, Scale.ALL)
SEGMENTS = {s: f"scale:{s.value}" for s in ALL_THREE}
DAY_HOURS = ["21:00", "00:00", "03:00", "06:00", "09:00", "12:00", "15:00", "18:00"]


def day(**changes):
    state = timeline(
        start=0.0, end=DAY, live_edge=DAY, position=BEHIND, lag=3_600.0, window_start=0.0
    )
    state.update(changes)
    return state


def at_live(**changes):
    """The same day at its live edge (stay-live's LIVE mode, a second behind)."""
    return day(position=DAY - 1.0, lag=1.0, mode="live", **changes)


class ScaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make(self, width=1280, height=720):
        t = Transport(None, idle_ms=3000, now=lambda: NOW)
        t.setGeometry(0, 0, width, height)
        t.show()
        t.grab()
        self.addCleanup(t.close)
        return t

    def guided(self, **kw):
        """Harbour TV an hour behind live, in the middle of a film the guide knows."""
        t = self.make(**kw)
        t.show_timeshift("Harbour TV", "The Long Harbour")
        t.update_timeline(day(), [], [FILM])
        return t

    def click(self, t, name):
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, t.button_rect(name).center().toPoint())

    def test_default_is_the_programme_with_a_guide(self):
        t = self.guided()
        self.assertIs(t.scale(), Scale.PROGRAMME)
        self.assertEqual(t.scales(), ALL_THREE)
        frac = (BEHIND - FILM.start) / (FILM.end - FILM.start)
        self.assertAlmostEqual(t.fraction_of(BEHIND), frac, delta=0.002)
        self.assertEqual(t.texts(), ("18:22 · The Long Harbour", "−1:00:00 behind live"))
        # Live lies inside the bar: the rest of the film is its faint future.
        self.assertAlmostEqual(t.fraction_of(DAY), 4_800.0 / 8_100.0, delta=0.002)
        labels = [label for _x, label, _box in t.tick_marks()]  # the film's half hours
        self.assertEqual(labels, ["18:30", "19:00", "19:30", "20:00", "20:30"])
        self.assertFalse(t.grab().isNull())

    def test_chip_click_and_z_switch_scales(self):
        t = self.guided()
        to = QSignalSpy(t.seekToRequested)
        self.click(t, "scale:all")
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(to.count(), 0)  # a click on the chip seeks nowhere
        self.assertAlmostEqual(t.fraction_of(DAY / 2), 0.5, delta=0.002)
        self.assertEqual(t.texts()[0], "Buffer from 19:42")  # All reads as before
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.PROGRAMME)
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.HOURS)
        self.assertEqual(t.texts()[0], "16:42")  # the last 3 h, up to live
        self.assertFalse(t.grab().isNull())

    def test_each_segment_names_itself_and_z(self):
        t = self.guided()
        names = {
            "scale:programme": "The bar spans the programme (Z)",
            "scale:hours": "The bar spans the last 3 hours (Z)",
            "scale:all": "The bar spans everything you can go back to (Z)",
        }
        for name, text in names.items():
            self.assertEqual(t.tooltip_at(t.button_rect(name).center()), text)

    def test_click_in_hours_view_with_parts_lands_in_its_part(self):
        # A kept buffer: 20 000 s kept two days ago, then 10 000 s up to now.
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(
            timeline(
                start=0.0,
                end=30_000.0,
                live_edge=30_000.0,
                position=29_000.0,
                lag=1_000.0,
                parts=[[0, 0.0, NOW.timestamp() - 2 * DAY], [500, 20_000.0, NOW.timestamp() - 1e4]],
                behind=1_000.0,
            ),
            [],
        )
        self.assertIs(t.scale(), Scale.HOURS)  # no guide: the last 3 h by default
        to = QSignalSpy(t.seekToRequested)
        r = t.seek_rect()
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, r.center().toPoint())
        self.assertEqual(to.count(), 1)
        target = to.at(0)[0]
        self.assertTrue(20_000.0 <= target <= 30_000.0, target)  # the newer part's
        self.assertAlmostEqual(t.fraction_of(target), 0.5, delta=0.005)

    def test_drag_into_the_future_seeks_live_at_most(self):
        t = self.guided()
        self.assertIs(t.scale(), Scale.PROGRAMME)
        self.assertLess(t.fraction_of(DAY), 0.7)  # live is inside the bar, the future after it
        spy = QSignalSpy(t.seekToRequested)
        r = t.seek_rect()
        y = round(r.center().y())
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(r.center().x()), y))
        QTest.mouseMove(t, QPoint(round(r.right()), y))
        self.assertEqual(t.texts()[1], "−00:00 behind live")  # the knob stops at live
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(r.right()), y))
        self.assertEqual(spy.count(), 1)
        self.assertEqual(spy.at(0)[0], DAY)

    def test_a_new_channel_starts_at_the_default_scale(self):
        t = self.guided()
        mirror = self.make()
        t.add_mirror(mirror)
        for each in (t, mirror):  # each holds its own
            self.click(each, "scale:all")
            self.assertIs(each.scale(), Scale.ALL)
        t.show_timeshift("Harbour TV", "Evening News")  # the same channel: the choice stays
        t.update_timeline(day(), [], [FILM])
        self.assertIs(t.scale(), Scale.ALL)
        t.show_timeshift("Other", "Quay Nights")
        t.update_timeline(day(), [], [FILM])
        for each in (t, mirror):
            self.assertIs(each.scale(), Scale.PROGRAMME)

    def test_without_a_guide_hour_ticks_label_the_bar(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(day(), [])
        self.assertIs(t.scale(), Scale.HOURS)
        self.assertEqual(t.scales(), (Scale.HOURS, Scale.ALL))
        labels = [label for _x, label, _box in t.tick_marks()]
        self.assertEqual(labels, ["17:00", "17:30", "18:00", "18:30", "19:00", "19:30"])
        self.assertEqual(t.texts()[0], "16:42")
        self.assertFalse(t.grab().isNull())

    def chip(self, t):
        """The chip's pill: its segments' rects together (None without it)."""
        rects = [r for n, r in t._layout().items() if n.startswith("scale:")]
        if not rects:
            return None
        pill = rects[0]
        for r in rects[1:]:
            pill = pill.united(r)
        return pill

    def row(self, t):
        """The controls row's rects (all but the bar, its times and the chip)."""
        return {
            n: r.getRect()
            for n, r in t._layout().items()
            if n not in ("seek", "times") and not n.startswith("scale:")
        }

    def test_the_chip_sits_under_the_bar_and_the_row_is_as_before(self):
        t = self.guided()
        pill, seek, times = self.chip(t), t.seek_rect(), t._layout()["times"]
        self.assertAlmostEqual(pill.center().x(), seek.center().x(), delta=1.0)
        self.assertAlmostEqual(pill.center().y(), times.center().y(), delta=1.0)
        self.assertGreater(pill.top(), seek.center().y() + 4)  # never on the line
        self.assertLess(pill.bottom(), t.button_rect("play").top())
        short = self.make()  # under an hour: no chip, the row as it ever was
        short.show_timeshift("Harbour TV", "The Long Harbour")
        short.update_timeline(timeline(), [], [FILM])
        self.assertIsNone(self.chip(short))
        self.assertEqual(self.row(t), self.row(short))
        self.assertIn("open_library", self.row(t))  # the Library button stays
        crowded = self.guided()
        crowded.set_pip_state(True, False)
        crowded.set_grid_state(True, False)
        self.assertEqual(crowded.scales(), ALL_THREE)  # every button and the whole chip

    def test_a_click_on_each_segment_chooses_it_and_never_seeks(self):
        t = self.guided()
        to = QSignalSpy(t.seekToRequested)
        for scale in (Scale.ALL, Scale.HOURS, Scale.PROGRAMME, Scale.ALL):
            rect = t.button_rect(SEGMENTS[scale])
            for point in (rect.center(), QPointF(rect.center().x(), rect.top() + 1)):
                with self.subTest(scale=scale, y=point.y()):
                    self.assertEqual(t.control_at(point), SEGMENTS[scale])
                    if point.y() < rect.center().y():  # where a press also reaches the line's
                        # bar (All's strip, taller, keeps clear of the chip: its band would
                        # run under it)
                        hit = t._seek_hit(t._layout()).contains(point)
                        self.assertEqual(hit, not t.blocks())
                    t.step_scale()  # (another scale first)
                    QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                    self.assertIs(t.scale(), scale)
                    self.assertIsNone(t._drag)
        self.assertEqual(to.count(), 0)

    def test_a_programme_the_guide_does_not_know_keeps_its_place_dim(self):
        # Ten hours back nothing in the guide: Programme's segment stays, dim, and does nothing.
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(day(position=DAY - 36_000.0, lag=36_000.0), [], [FILM])
        self.assertEqual(t.scales(), (Scale.HOURS, Scale.ALL))
        self.assertIn("scale:programme", t._layout())
        dim = t.button_rect("scale:programme").center()
        self.assertEqual(t.tooltip_at(dim), "The bar spans the programme")  # no key: Z skips it
        self.click(t, "scale:programme")
        self.assertIs(t.scale(), Scale.HOURS)
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.ALL)
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.HOURS)  # Z passes over it
        self.assertFalse(t.grab().isNull())

    def test_the_labels_under_the_bar_leave_the_chip_its_room(self):
        long_title = "The Long Harbour and the Lighthouse Keepers of the Northern Isles at Dawn"
        for width, height in ((1280, 720), (640, 360)):
            t = self.make(width, height)
            t.show_timeshift("Harbour TV", long_title)
            t.update_timeline(day(), [], [Span(FILM.start, FILM.end, long_title)])
            drawn: list = []
            original = QPainter.drawText

            def record(painter, *args, _drawn=drawn, _original=original):
                if isinstance(args[0], QRectF) and isinstance(args[-1], str):
                    _drawn.append((QRectF(args[0]), args[-1]))
                return _original(painter, *args)

            QPainter.drawText = record
            try:
                t.grab()
            finally:
                QPainter.drawText = original
            gap = ui_units(width).px(1.0)
            pill = self.chip(t)
            left = [(r, x) for r, x in drawn if x.startswith("18:22")]
            right = [(r, x) for r, x in drawn if x.startswith("−1:")]  # behind live
            with self.subTest(width=width):
                self.assertEqual(len(left), 1, drawn)
                rect, text = left[0]
                self.assertTrue(text.endswith("…"), text)
                self.assertLessEqual(rect.right(), pill.left() - gap + 0.5)
                rect, text = right[-1]
                self.assertGreaterEqual(rect.left(), pill.right() + gap - 0.5)
                font = t._times_font(ui_units(width))
                self.assertLessEqual(QFontMetricsF(font).horizontalAdvance(text), rect.width() + 1)

    def test_a_seek_while_paused_moves_the_view_and_a_pause_alone_never_does(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        far = DAY - 30_000.0
        t.update_timeline(day(position=far, lag=30_000.0, paused=True), [])
        self.assertIs(t.scale(), Scale.HOURS)
        self.assertAlmostEqual(t.fraction_of(far), 0.5, delta=0.002)  # the 3 h around it
        seek = far - 18_000.0  # a seek 5 h back while paused: the 3 h move to it
        t.update_timeline(day(position=seek, lag=48_000.0, paused=True), [])
        self.assertAlmostEqual(t.fraction_of(seek), 0.5, delta=0.002)
        for grown in (60.0, 3_600.0):  # paused: the live edge moves on, the position stays
            t.update_timeline(
                day(
                    position=seek,
                    end=DAY + grown,
                    live_edge=DAY + grown,
                    lag=48_000.0 + grown,
                    paused=True,
                ),
                [],
            )
            self.assertAlmostEqual(t.fraction_of(seek), 0.5, delta=0.002)
            self.assertAlmostEqual(t.fraction_of(seek - 5_400.0), 0.0, delta=0.002)

    def test_a_pause_in_the_trailing_three_hours_keeps_the_knob_where_it_was(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        behind = DAY - 10_020.0  # 2 h 47 min behind live: inside the last 3 h
        t.update_timeline(day(position=behind, lag=10_020.0, paused=True), [])
        knob = t.fraction_of(behind)
        self.assertAlmostEqual(knob, 780.0 / 10_800.0, delta=0.002)
        t.update_timeline(  # live moves on 30 min while paused
            day(position=behind, end=DAY + 1_800.0, live_edge=DAY + 1_800.0, paused=True), []
        )
        self.assertAlmostEqual(t.fraction_of(behind), knob, delta=0.002)
        self.assertAlmostEqual(t.fraction_of(DAY - 10_800.0), 0.0, delta=0.002)

    def test_a_press_on_the_knob_over_the_chip_grabs_the_knob(self):
        # All, half the day back: the knob sits in the bar's middle, over the chip ("3 h").
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        middle = DAY / 2
        t.update_timeline(day(position=middle, lag=middle), [])
        self.click(t, "scale:all")
        seek = t.seek_rect()
        un = ui_units(1280)
        radius = (un.px(1.7) + 2 * un.px(0.35)) / 2
        centre = QPointF(seek.x() + seek.width() * t.fraction_of(middle), seek.center().y())
        under = [n for n in t._layout() if n.startswith("scale:")]
        segment = next(
            t.button_rect(n)
            for n in under
            if t.button_rect(n).left() <= centre.x() <= t.button_rect(n).right()
        )
        below = QPointF(centre.x(), (segment.top() + centre.y() + radius) / 2)
        self.assertTrue(segment.contains(below))  # (both the knob's and the chip's)
        self.assertLess(below.y() - centre.y(), radius)
        to = QSignalSpy(t.seekToRequested)
        for point in (centre, below):
            with self.subTest(y=point.y()):
                self.assertEqual(t.control_at(point), "seek")
                QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                self.assertIsNotNone(t._drag)  # the knob is held
                QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(to.count(), 2)  # each a seek where it was let go

    def test_z_steps_from_the_scale_shown_now(self):
        # Programme shown, the controls hidden, a seek 10 h back where the guide knows nothing:
        # the bar there is 3 h, and the first Z goes on to All.
        t = self.guided()
        self.assertIs(t.scale(), Scale.PROGRAMME)
        t.hide()
        t.update_timeline(day(position=DAY - 36_000.0, lag=36_000.0), [], [FILM])
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.ALL)

    def test_a_guide_change_while_paused_moves_nothing(self):
        t = self.guided()
        t.update_timeline(day(paused=True), [], [FILM])
        moved = Span(FILM.start - 1_800.0, FILM.end, FILM.title)  # the guide moved its start
        t.update_timeline(day(paused=True), [], [moved])
        self.assertEqual(t.texts()[0], "18:22 · The Long Harbour")
        t.update_timeline(day(), [], [moved])  # playing again: the guide's
        self.assertEqual(t.texts()[0], "17:52 · The Long Harbour")

    def test_the_chip_labels_have_their_own_context(self):
        # Never the channel group's "All" (a plural in many languages).
        path = Path(__file__).resolve().parents[1] / "i18n" / "template.json"
        template = json.loads(path.read_text(encoding="utf-8"))
        for text in ("Programme", "3 h", "All"):
            self.assertIn(f"seek bar scale|{text}", template)
        self.assertNotIn("seek bar", template["@context"].get("All", ""))

    def test_the_mini_window_has_no_chip_and_z_does_nothing(self):
        # The desktop picture in picture's controls (a mirror in the mini window mode) and the
        # mini player: the default scale, whatever their width.
        t = self.guided()
        self.assertEqual(t.scales(), ALL_THREE)  # the main window's, at 1280
        mirror = self.make(480, 270)
        t.add_mirror(mirror)
        mirror.set_window_mode(mini=True, fullscreen=False)
        self.assertEqual([n for n in mirror._layout() if n.startswith("scale:")], [])
        self.assertFalse(mirror.step_scale())
        self.assertIs(mirror.scale(), Scale.PROGRAMME)
        self.click(t, "scale:all")
        t.set_window_mode(mini=True, fullscreen=False)  # a mini player as wide as this
        self.assertEqual(t.scales(), ())
        self.assertFalse(t.step_scale())
        self.assertIs(t.scale(), Scale.PROGRAMME)
        t.set_window_mode(mini=False, fullscreen=False)
        self.assertEqual(t.scales(), ALL_THREE)
        self.assertIs(t.scale(), Scale.ALL)  # the choice was kept

    def test_narrow_bar_has_no_chip_and_z_does_nothing(self):
        # A seek bar under 560 px: none (nor in the way of the texts under it).
        t = self.guided()
        self.click(t, "scale:all")
        t.setGeometry(0, 0, 480, 270)
        self.assertEqual([n for n in t._layout() if n.startswith("scale:")], [])
        self.assertEqual(t.scales(), ())
        self.assertFalse(t.step_scale())
        self.assertIs(t.scale(), Scale.PROGRAMME)  # the default shows
        self.assertFalse(t.grab().isNull())
        t.setGeometry(0, 0, 1280, 720)
        self.assertIs(t.scale(), Scale.ALL)  # the choice was kept

    def test_at_the_live_edge_the_knob_sits_on_the_live_dot(self):
        # Programme: the film from its start, live inside it and the rest of it faint after
        # the knob; 3 h: the last three hours, the knob at the bar's right end.
        t = self.make()
        t.show_timeshift("Harbour TV", "The Long Harbour")
        t.update_timeline(at_live(), [], [FILM])
        self.assertIs(t.scale(), Scale.PROGRAMME)
        live = 4_800.0 / 8_100.0
        self.assertAlmostEqual(t.fraction_of(DAY - 1.0), live, delta=0.002)  # the knob
        self.assertAlmostEqual(t.fraction_of(DAY), live, delta=0.002)  # the live dot
        self.assertEqual(t.texts()[0], "18:22 · The Long Harbour")
        self.assertTrue(t.texts()[1].startswith("Stay live"), t.texts())
        self.click(t, "scale:hours")
        self.assertAlmostEqual(t.fraction_of(DAY - 1.0), 1.0, delta=0.001)
        self.assertEqual(t.texts()[0], "16:42")
        self.assertFalse(t.grab().isNull())

    def test_at_the_live_edge_the_indicator_follows_the_chip(self):
        t = self.guided()
        behind = self.chip(t)
        t.update_timeline(at_live(), [], [FILM])
        layout = t._layout()
        pill, box = self.chip(t), layout["indicator"]
        self.assertEqual(pill, behind)  # the chip keeps its place
        self.assertEqual(t.scales(), ALL_THREE)
        self.assertGreaterEqual(box.left(), pill.right() + ui_units(1280).px(1.0) - 0.5)
        self.assertAlmostEqual(box.right(), layout["times"].right(), delta=0.5)
        self.assertEqual(t.indicator_text(), "Stay live ● ≈ 1 s behind source")  # whole

    def test_at_the_live_edge_a_click_on_the_faint_future_opens_nothing(self):
        # Programme at live: the rest of the film is faint after the knob; a click there goes
        # no further than live, so it asks nothing (the stream is not opened again).
        t = self.make()
        t.show_timeshift("Harbour TV", "The Long Harbour")
        t.update_timeline(at_live(), [], [FILM])
        self.assertIs(t.scale(), Scale.PROGRAMME)
        to = QSignalSpy(t.seekToRequested)
        seek = t.seek_rect()
        future = QPoint(round(seek.x() + seek.width() * 0.85), round(seek.center().y()))
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, future)
        self.assertEqual(to.count(), 0)
        middle = QPoint(round(seek.x() + seek.width() * 0.3), round(seek.center().y()))
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, middle)  # back into the film: seeks
        self.assertEqual(to.count(), 1)
        self.assertLess(to.at(0)[0], DAY - 1.0)

    def test_where_the_indicator_cannot_follow_the_chip_the_chip_goes_at_the_live_edge(self):
        # The indicator says whether live is healthy: where even its shortest cut has no room
        # after the chip, the chip is left out at the live edge (the default scale shows).
        t = self.guided()
        self.click(t, "scale:all")
        layout = t._layout()
        after = layout["times"].right() - self.chip(t).right() - ui_units(1280).px(1.0)
        least = classmethod(lambda cls, un: after + 1.0)
        with mock.patch.object(Transport, "_indicator_least", least):
            t.update_timeline(at_live(), [], [FILM])
            self.assertIsNone(self.chip(t))
            self.assertEqual(t.scales(), ())
            self.assertFalse(t.step_scale())
            self.assertIs(t.scale(), Scale.PROGRAMME)
            self.assertIn("indicator", t._layout())
            t.update_timeline(day(), [], [FILM])  # behind live it is back, the choice kept
            self.assertEqual(t.scales(), ALL_THREE)
            self.assertIs(t.scale(), Scale.ALL)

    def test_the_small_windows_at_the_live_edge_show_the_bar_and_the_indicator(self):
        # The mini player and the desktop picture in picture's controls (a mirror): the bar at
        # live too, the default scale, no chip; the indicator under the bar, in the whole times
        # row (the text at its left gives way to it). Laid out once, the layout holds.
        t = self.make()
        t.show_timeshift("Harbour TV", "The Long Harbour")
        t.update_timeline(at_live(), [], [FILM])
        self.assertEqual(t.scales(), ALL_THREE)  # the main window's, at 1280
        mirror = self.make(480, 270)
        t.add_mirror(mirror)
        mirror.set_window_mode(mini=True, fullscreen=False)
        t.set_window_mode(mini=True, fullscreen=False)  # a mini player as wide as the window
        for each in (t, mirror):
            first = each._layout()
            each._layout()
            settled = each._layout()
            self.assertIs(each._layout(), settled)
            self.assertEqual(first, settled)
            for name in ("seek", "live", "indicator"):
                self.assertIn(name, settled)
            self.assertNotIn("golive", settled)
            self.assertTrue(settled["times"].contains(settled["indicator"]))
            self.assertEqual([n for n in settled if n.startswith("scale:")], [])
            self.assertIs(each.scale(), Scale.PROGRAMME)
            self.assertTrue(each.texts()[1].startswith("Stay live"), each.texts())
            self.assertFalse(each.grab().isNull())

    def test_a_short_timeline_has_no_chip(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(timeline(), [], [FILM])  # 58 min: All alone
        self.assertEqual(t.scales(), ())
        self.assertIs(t.scale(), Scale.ALL)
        self.assertFalse(t.step_scale())

    # ---- All with a guide: the programme strip (the approved mockup's Day frame) ----------

    def strip_day(self, state=None):
        """Harbour TV an hour behind live in the film, All chosen: the guide's strip."""
        t = self.make()
        t.show_timeshift("Harbour TV", "The Long Harbour")
        starts = [(s.start, f"{s.title}") for s in GUIDE]  # (the programmes' ticks)
        t.update_timeline(state or day(), starts, GUIDE)
        self.click(t, "scale:all")
        self.assertIs(t.scale(), Scale.ALL)
        return t

    def block(self, t, span):
        return next(rect for rect, s in t.blocks() if s == span)

    def test_all_with_a_guide_draws_blocks(self):
        t = self.strip_day()
        blocks = t.blocks()
        self.assertEqual([s for _r, s in blocks], [QUIZ, NEWS, FILM])  # in time order
        self.assertEqual(t.watched_block(), FILM)  # the one playing, outlined
        seek = t.seek_rect()
        un = ui_units(1280)
        self.assertEqual(seek.height(), un.px(2.6))  # the strip: taller than the line
        for rect, span in blocks:
            with self.subTest(span=span.title):
                self.assertTrue(seek.contains(rect), (rect, seek))
                left = seek.x() + seek.width() * t.fraction_of(span.start)
                self.assertAlmostEqual(rect.left(), left, delta=1.0)
                self.assertLess(rect.bottom(), seek.bottom() - 3)  # the band under them
        self.assertAlmostEqual(self.block(t, FILM).right(), seek.right(), delta=1.0)  # (cut)
        self.assertAlmostEqual(  # 1 px apart
            self.block(t, NEWS).left() - self.block(t, QUIZ).right(), 1.0, delta=0.01
        )
        # The clock's round times label it, above the strip (the blocks name the programmes).
        marks = t.tick_marks()
        self.assertEqual([label for _x, label, _box in marks], DAY_HOURS)
        for _x, _label, box in marks:
            self.assertLessEqual(box.bottom(), seek.top())
        # Where the guide has nothing (before 15:12) the plain line shows, played in the
        # accent; under a block it does not: there the line's middle is as the block a few
        # pixels above it (but for the shade's gradient over those pixels).
        image = t.grab().toImage()
        ratio = image.devicePixelRatio()
        y = round(seek.center().y() * ratio)
        gap_x = round((seek.x() + seek.width() * 0.4) * ratio)
        self.assertEqual(image.pixelColor(gap_x, y).name(), PALETTE.accent.lower())
        quiz_x = round((self.block(t, QUIZ).right() - 3) * ratio)
        off = round((seek.center().y() - un.px(0.55) / 2 - 3) * ratio)  # above the line
        self.assertGreater(off, round(seek.top() * ratio))  # (still in the block)
        under, beside = image.pixelColor(quiz_x, y), image.pixelColor(quiz_x, off)
        channels = ("red", "green", "blue", "alpha")
        diff = max(abs(getattr(under, c)() - getattr(beside, c)()) for c in channels)
        self.assertLessEqual(diff, 8, (under.name(), beside.name()))

    def test_click_on_a_block_plays_it_from_its_start(self):
        early = Span(-1_800.0, 3_600.0, "Night Owls")  # began before the bar reaches
        t = self.strip_day()
        t.update_timeline(day(), [], [*GUIDE, early])
        self.assertEqual(t.blocks()[0][1], early)
        to = QSignalSpy(t.seekToRequested)
        for span, start in ((NEWS, NEWS.start), (QUIZ, QUIZ.start), (early, 0.0)):
            with self.subTest(span=span.title):
                QTest.mouseClick(
                    t, Qt.LeftButton, Qt.NoModifier, self.block(t, span).center().toPoint()
                )
                self.assertEqual(to.at(to.count() - 1)[0], start)
        self.assertEqual(to.count(), 3)
        # A press let go within 0.6u counts as a click.
        news = self.block(t, NEWS).center().toPoint()
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, news)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, news + QPoint(5, 0))
        self.assertEqual(to.count(), 4)
        self.assertEqual(to.at(3)[0], NEWS.start)
        # Above the strip (the bar's press area) a click goes to the point.
        seek = t.seek_rect()
        above = QPoint(news.x(), round(seek.top() - seek.height() / 2))
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, above)
        self.assertEqual(to.count(), 5)
        point = DAY * (above.x() - seek.x()) / seek.width()
        self.assertAlmostEqual(to.at(4)[0], point, delta=1.0)

    def test_drag_on_the_strip_seeks_to_the_point(self):
        t = self.strip_day()
        to = QSignalSpy(t.seekToRequested)
        seek = t.seek_rect()
        news = self.block(t, NEWS).center().toPoint()
        quiz = self.block(t, QUIZ).center().toPoint()
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, news)
        QTest.mouseMove(t, QPoint(quiz.x(), news.y()))
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, QPoint(quiz.x(), news.y()))
        self.assertEqual(to.count(), 1)
        point = DAY * (quiz.x() - seek.x()) / seek.width()
        self.assertAlmostEqual(to.at(0)[0], point, delta=1.0)
        self.assertNotEqual(to.at(0)[0], QUIZ.start)
        # Back to where it was pressed after a drag: still the point, not the block's start.
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, news)
        QTest.mouseMove(t, quiz)
        QTest.mouseMove(t, news)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, news)
        self.assertEqual(to.count(), 2)
        self.assertAlmostEqual(to.at(1)[0], DAY * (news.x() - seek.x()) / seek.width(), delta=1.0)

    def test_all_without_a_guide_keeps_the_line(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(day(), [])
        line = t.seek_rect()
        self.click(t, "scale:all")
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(t.blocks(), [])
        self.assertIsNone(t.watched_block())
        self.assertEqual(t.seek_rect(), line)  # the line's, as tall as ever
        self.assertEqual([label for _x, label, _box in t.tick_marks()], DAY_HOURS)
        # A guide that knows nothing of what the bar reaches (tomorrow's): the line too.
        t.update_timeline(day(), [], [Span(DAY + 7_200.0, DAY + 9_000.0, "Tomorrow's Quiz")])
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(t.blocks(), [])
        self.assertEqual(t.seek_rect(), line)
        self.assertFalse(t.grab().isNull())

    def test_a_press_on_the_knob_over_a_block_grabs_the_knob(self):
        t = self.strip_day()
        self.assertEqual(t.watched_block(), FILM)  # the knob is over the film's block
        seek = t.seek_rect()
        knob = QPointF(seek.x() + seek.width() * t.fraction_of(BEHIND), seek.center().y())
        top = QPointF(knob.x(), seek.top() - 3)  # the upright knob reaches over the strip
        to = QSignalSpy(t.seekToRequested)
        for point in (knob, top):
            with self.subTest(y=point.y()):
                self.assertEqual(t.control_at(point), "seek")
                QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                self.assertIsNotNone(t._drag)  # the knob is held, not the film's block
                self.assertIsNone(t._pressed_block)
                QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
        self.assertEqual(to.count(), 2)
        for i in range(2):  # each a seek where it was let go, never the film's start
            self.assertAlmostEqual(to.at(i)[0], BEHIND, delta=2 * DAY / seek.width())
        # A few pixels beside it the film's block takes the click.
        beside = QPointF(knob.x() - 12, knob.y())
        self.assertEqual(t.control_at(beside), "seek")
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, beside.toPoint())
        self.assertEqual(to.at(2)[0], FILM.start)

    def test_at_the_live_edge_a_click_on_the_playing_block_seeks_once(self):
        t = self.strip_day(at_live())
        self.assertEqual(t.watched_block(), FILM)
        self.assertTrue(t.texts()[1].startswith("Stay live"), t.texts())
        to = QSignalSpy(t.seekToRequested)
        film = self.block(t, FILM)
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, film.center().toPoint())
        self.assertEqual(to.count(), 1)  # its start is before the position: it seeks, once
        self.assertEqual(to.at(0)[0], FILM.start)
        seek = t.seek_rect()
        live = QPoint(round(seek.right()) - 1, round(seek.center().y()))  # the knob, on live
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, live)
        self.assertEqual(to.count(), 1)  # the knob let go where it was: nothing
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, self.block(t, NEWS).center().toPoint())
        self.assertEqual(to.count(), 2)
        self.assertEqual(to.at(1)[0], NEWS.start)

    def test_switching_to_all_with_a_guide_moves_the_band(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "The Long Harbour")
        t.update_timeline(day(), [], GUIDE)
        self.assertIs(t.scale(), Scale.PROGRAMME)
        top, line = t.controls_top(), t.seek_rect()
        band = QSignalSpy(t.bandChanged)
        self.click(t, "scale:all")
        self.assertGreater(band.count(), 0)
        strip = t.seek_rect()
        self.assertLess(strip.top(), line.top())  # taller, upwards: the row keeps its place
        self.assertLess(strip.bottom(), t._layout()["times"].top())
        self.assertLess(t.controls_top(), top)
        changed = band.count()
        self.assertTrue(t.step_scale())  # Z: Programme again, the line
        self.assertIs(t.scale(), Scale.PROGRAMME)
        self.assertGreater(band.count(), changed)
        self.assertEqual(t.controls_top(), top)
        self.assertEqual(t.seek_rect(), line)

    def test_all_alone_keeps_the_line_and_a_click_goes_to_the_point(self):
        # A short timeline with a guide, one programme spanning it: All is the only scale and
        # no chip shows, so no zoom-out was chosen: the line (no programme starts given here:
        # the clock's round times).
        t = self.make()
        t.show_timeshift("Harbour TV", "Tides")
        t.update_timeline(timeline(), [], [Span(-600.0, 5_000.0, "Tides")])  # 58 min
        self.assertEqual(t.scales(), ())
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(t.blocks(), [])
        self.assertIsNone(t.watched_block())
        seek = t.seek_rect()
        self.assertEqual(seek.height(), ui_units(1280).px(1.9))  # the line's
        labels = [label for _x, label, _box in t.tick_marks()]
        self.assertEqual(labels, ["18:45", "19:00", "19:15", "19:30"])
        to = QSignalSpy(t.seekToRequested)
        x = seek.x() + seek.width() * 2 / 3
        QTest.mouseClick(
            t, Qt.LeftButton, Qt.NoModifier, QPoint(round(x), round(seek.center().y()))
        )
        self.assertEqual(to.count(), 1)  # the point, not the programme's start
        self.assertAlmostEqual(to.at(0)[0], 3_480.0 * 2 / 3, delta=2 * 3_480.0 / seek.width())

    def test_all_alone_ticks_the_programmes_starting_in_it(self):
        # All alone keeps the line as before the strip: a programme starting inside what it
        # spans is a tick labelled with its name.
        t = self.make()
        t.show_timeshift("Harbour TV", "Tides")
        t.update_timeline(timeline(), [(300.0, "Tides")], [Span(300.0, 6_000.0, "Tides")])
        self.assertEqual(t.scales(), ())
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(t.blocks(), [])
        self.assertIn("Tides", [label for _x, label, _box in t.tick_marks()])

    def test_a_guide_too_fine_for_the_strip_keeps_the_line(self):
        # Over a day each of these entries is under 2 px wide: no block to draw, so All keeps
        # the line (never a strip with nothing on it).
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        bumpers = [
            Span(DAY - 7_200.0 + i * 600.0, DAY - 7_080.0 + i * 600.0, f"Bumper {i}")
            for i in range(4)
        ]
        t.update_timeline(day(), [], bumpers)
        line = t.seek_rect()
        self.click(t, "scale:all")
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(t.blocks(), [])
        self.assertEqual(t.seek_rect(), line)
        self.assertFalse(t.grab().isNull())
        weather = Span(DAY - 1_800.0, DAY - 1_200.0, "Weather")  # 10 min: 8 px, a block
        t.update_timeline(day(), [], [*bumpers, weather])
        self.assertEqual([s for _r, s in t.blocks()], [weather])
        self.assertEqual(t.seek_rect().height(), ui_units(1280).px(2.6))

    def test_a_click_in_a_kept_buffers_break_goes_to_the_next_part(self):
        # A kept buffer: 20 000 s kept two days ago, then 10 000 s up to now, and a programme
        # the guide has across the break (17 000 to 22 000 s).
        t = self.make()
        t.show_timeshift("Quay TV", "")
        harbour = Span(17_000.0, 22_000.0, "Harbour Lights")
        t.update_timeline(
            timeline(
                start=0.0,
                end=30_000.0,
                live_edge=30_000.0,
                position=29_000.0,
                lag=1_000.0,
                parts=[[0, 0.0, NOW.timestamp() - 2 * DAY], [500, 20_000.0, NOW.timestamp() - 1e4]],
                behind=1_000.0,
            ),
            [],
            [harbour],
        )
        self.click(t, "scale:all")
        self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual([s for _r, s in t.blocks()], [harbour])
        seek = t.seek_rect()
        y = round(seek.center().y())
        right = seek.x() + seek.width() * t.fraction_of(20_000.0)  # the break's right end
        to = QSignalSpy(t.seekToRequested)
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(right - GAP_PX / 2), y))
        self.assertEqual(to.count(), 1)
        self.assertEqual(to.at(0)[0], 20_000.0)  # the next part's start, as on the line
        before = seek.x() + seek.width() * t.fraction_of(19_000.0)
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(before), y))
        self.assertEqual(to.count(), 2)
        self.assertEqual(to.at(1)[0], harbour.start)  # the block either side of it
        # Its name is drawn in its wider piece (before the break), never across it.
        drawn: list = []
        original = QPainter.drawText

        def record(painter, *args, _drawn=drawn, _original=original):
            if isinstance(args[0], QRectF) and isinstance(args[-1], str):
                _drawn.append((QRectF(args[0]), args[-1]))
            return _original(painter, *args)

        QPainter.drawText = record
        try:
            t.grab()
        finally:
            QPainter.drawText = original
        names = [r for r, text in drawn if text.startswith("Harbour")]
        self.assertEqual(len(names), 1, drawn)
        self.assertLessEqual(names[0].right(), right - GAP_PX + 0.5)

    def test_the_small_windows_keep_the_line(self):
        # The mirror in the mini window mode has no chip: the line, whether the main window
        # chose All or All is the only scale.
        t = self.make()
        t.show_timeshift("Harbour TV", "Tides")
        mirror = self.make(480, 270)
        t.add_mirror(mirror)
        mirror.set_window_mode(mini=True, fullscreen=False)
        t.update_timeline(day(), [], GUIDE)
        self.click(t, "scale:all")
        self.assertEqual(len(t.blocks()), 3)
        self.assertIs(mirror.scale(), Scale.PROGRAMME)
        self.assertEqual(mirror.blocks(), [])
        t.update_timeline(timeline(), [], [Span(-600.0, 5_000.0, "Tides")])  # All alone
        for each in (t, mirror):
            with self.subTest(mirror=each is mirror):
                self.assertEqual(each.scales(), ())
                self.assertIs(each.scale(), Scale.ALL)
                self.assertEqual(each.blocks(), [])
                self.assertFalse(each.grab().isNull())


if __name__ == "__main__":
    unittest.main()
