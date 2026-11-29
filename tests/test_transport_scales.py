"""The seek bar's scales on the player controls: the programme, the last 3 hours or all of it,
picked on the chip under the bar or with Z."""

from datetime import timedelta
import json
import math
import os
from pathlib import Path
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QMouseEvent, QPainter, QRegion
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QWidget
from test_transport_timeshift import NOW, timeline
from timer_fixtures import elapse

from ui.overlays.painting import ui_units
from ui.overlays.seek_scale import Scale, Span
from ui.overlays.transport import (
    GAP_PX,
    PICTURE_NEAR_S,
    PICTURE_REST_MS,
    PICTURE_REST_S,
    HoverCard,
    Transport,
)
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


# The hover card: QiTV's own buffer the last 2 h, the channel's server window before it, and an
# hour behind live the start of a programme that runs on past live (18:42 to 20:12).
WILD = Span(DAY - 3_600.0, DAY + 1_800.0, "Wild Coasts")
OWN = DAY - 7_200.0  # where QiTV's own buffer starts (17:42)
CARD_FRAME = (14.6, 8.2, 0.5)  # the picture's width and height, the card's padding (u)


def hover(t, point):
    """The pointer moves to `point` over `t`, no button down (as Qt tells a move)."""
    point = QPointF(point)
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        point,
        QPointF(t.mapToGlobal(point.toPoint())),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(t, move)


def leave(t):
    QApplication.sendEvent(t, QEvent(QEvent.Type.Leave))  # onto the picture


def press_at(t, point):
    """A left press at `point` on `t`, nothing else (no move before it, no release)."""
    point = QPointF(point)
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        point,
        QPointF(t.mapToGlobal(point.toPoint())),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(t, press)


def live_day(shift=0.0):
    """`day` at its live edge, `shift` seconds later (the 3 h bar trails live), no guide."""
    edge = DAY + shift
    return day(
        end=edge, live_edge=edge, position=edge - 1.0, lag=1.0, mode="live", buffer_start=OWN
    )


class _CountingHost(QWidget):
    """Stands in for the OverlayHost: counts what it is told (it masks anew each time)."""

    changes = 0

    def overlay_changed(self):
        self.changes += 1


def clock_of(t: float) -> str:
    """Timeline second `t` of the day's states as the bubble reads it (live is 19:42)."""
    return (NOW - timedelta(seconds=DAY - t)).strftime("%H:%M:%S")


def covers(region: QRegion, rect: QRectF) -> bool:
    return QRegion(rect.toAlignedRect()).subtracted(region).isEmpty()


def solid(w: int, h: int) -> QImage:
    image = QImage(w, h, QImage.Format.Format_RGB32)
    image.fill(QColor("#3a6ea5"))
    return image


class _Painted(QObject):
    """What `widget` painted from now on (its paint events' regions, united)."""

    def __init__(self, widget):
        super().__init__(widget)
        self.region = QRegion()
        widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Paint:
            self.region = self.region.united(event.region())
        return False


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
        un = ui_units(t.width())
        self.assertAlmostEqual(pill.top(), times.top() + un.px(0.4), delta=1.0)  # a bit down
        self.assertGreater(pill.top(), seek.bottom())  # never on the line nor the knob's foot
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
                    # the bar's press area ends over the chip's top
                    self.assertFalse(t._seek_hit(t._layout()).contains(point))
                    t.step_scale()  # (another scale first)
                    QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                    self.assertIs(t.scale(), scale)
                    self.assertIsNone(t._drag)
        self.assertEqual(to.count(), 0)

    def test_where_the_guide_knows_nothing_the_chip_reads_3_h_and_all(self):
        # Ten hours back nothing in the guide: the chip shows only what is offered ("3 h |
        # All", its first label what is shown), centred under the bar, so no button moves.
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(day(), [], [FILM])  # in the film: all three
        self.assertEqual(t.scales(), ALL_THREE)
        row = self.row(t)
        t.update_timeline(day(position=DAY - 36_000.0, lag=36_000.0), [], [FILM])
        self.assertEqual(t.scales(), (Scale.HOURS, Scale.ALL))
        self.assertNotIn("scale:programme", t._layout())
        self.assertIs(t.scale(), Scale.HOURS)
        pill, seek = self.chip(t), t.seek_rect()
        self.assertAlmostEqual(pill.center().x(), seek.center().x(), delta=1.0)
        self.assertEqual(self.row(t), row)  # (the chip is narrower: no button moved)
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.ALL)
        self.assertTrue(t.step_scale())
        self.assertIs(t.scale(), Scale.HOURS)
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

    def test_a_programme_start_landing_short_of_it_shows_that_programme(self):
        # ⏮ to the film's start opens 8 s short of it (a clean start in the news before it):
        # the bar shows the film asked for, not the news' end, and paused there it stays so,
        # on the mirror's bar too. Once the position is past the point (or a seek lands
        # elsewhere) the programme is the position's again.
        landed = FILM.start - 8.0
        states = (day(paused=True), day(position=landed, lag=DAY - landed, paused=True))
        plain = self.make()  # (never told the point: the news)
        plain.show_timeshift("Harbour TV", "")
        for state in states:
            plain.update_timeline(state, [], GUIDE)
        self.assertEqual(plain._frame().programme, NEWS)
        self.assertEqual(plain.texts()[0], "17:12 · Evening News")
        t = self.make()
        mirror = self.make(480, 270)  # (no chip: its default scale)
        t.add_mirror(mirror)
        t.show_timeshift("Harbour TV", "The Long Harbour")
        t.update_timeline(states[0], [], GUIDE)
        t.note_seek_target(FILM.start)  # (told before the seek, as LiveControls does)
        t.update_timeline(states[0], [], GUIDE)  # a state from before the seek: kept
        self.assertEqual(t._asked, FILM.start)
        for tick in ("the seek's state", "paused on"):
            t.update_timeline(states[1], [], GUIDE)
            for each in (t, mirror):
                with self.subTest(tick=tick, window=each.width()):
                    self.assertIs(each.scale(), Scale.PROGRAMME)
                    self.assertEqual(each._frame().programme, FILM)
            self.assertEqual(t.texts()[0], "18:22 · The Long Harbour")
            self.assertAlmostEqual(t.fraction_of(landed), 0.0, delta=0.002)  # its left end
        t.update_timeline(day(position=FILM.start + 1.0, lag=4_799.0), [], GUIDE)  # played on
        self.assertIsNone(t._asked)
        self.assertEqual(t._frame().programme, FILM)
        t.note_seek_target(FILM.start)
        t.update_timeline(day(position=FILM.start - 300.0, lag=5_100.0), [], GUIDE)  # elsewhere
        self.assertIsNone(t._asked)
        self.assertEqual(t._frame().programme, NEWS)
        t.note_seek_target(FILM.start)
        t.show_timeshift("Quay TV", "")  # another channel
        self.assertIsNone(t._asked)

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

    def test_the_knob_over_the_chip_keeps_clear_of_it(self):
        # All, half the day back: the knob sits in the bar's middle, over the chip ("3 h"),
        # its foot clear of the chip's top (the owner, 2.16: "a bit more down"). A press on
        # the knob's foot holds the knob; one on the chip's top picks its segment.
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
        name = next(
            n for n in under if t.button_rect(n).left() <= centre.x() <= t.button_rect(n).right()
        )
        segment = t.button_rect(name)
        self.assertGreater(segment.top(), centre.y() + radius + 1)  # the knob's foot clear
        foot = QPointF(centre.x(), centre.y() + radius - 1)
        to = QSignalSpy(t.seekToRequested)
        for point in (centre, foot):
            with self.subTest(y=point.y()):
                self.assertEqual(t.control_at(point), "seek")
                QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                self.assertIsNotNone(t._drag)  # the knob is held
                QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
                self.assertIs(t.scale(), Scale.ALL)
        self.assertEqual(to.count(), 2)  # each a seek where it was let go
        self.assertEqual(t.control_at(QPointF(centre.x(), segment.top() + 1)), name)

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

    def test_a_block_click_landing_short_of_it_outlines_that_block(self):
        # Paused, a click on the news' block opens 8 s short of its start, in the quiz: the
        # outline is on the news, also paused there. A click elsewhere on the bar forgets it.
        t = self.strip_day(day(paused=True))
        starts = [(s.start, s.title) for s in GUIDE]
        to = QSignalSpy(t.seekToRequested)
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, self.block(t, NEWS).center().toPoint())
        self.assertEqual(to.at(0)[0], NEWS.start)
        landed = NEWS.start - 8.0
        for tick in ("the seek's state", "paused on"):
            t.update_timeline(day(position=landed, lag=DAY - landed, paused=True), starts, GUIDE)
            with self.subTest(tick=tick):
                self.assertIs(t.scale(), Scale.ALL)
                self.assertEqual(t.watched_block(), NEWS)
                self.assertEqual(t._frame().programme, NEWS)
        seek = t.seek_rect()
        above = QPoint(round(seek.center().x()), round(seek.top() - seek.height() / 2))
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, above)  # (to the point)
        self.assertEqual(to.count(), 2)
        self.assertIsNone(t._asked)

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

    def test_ticks_name_the_guides_programmes_wherever_the_view_is(self):
        # The controls' ticks are the first programmes from the bar's oldest moment; the bar's
        # are the guide's programmes inside what it spans, wherever on the bar that is.
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        oldest = [(QUIZ.start, QUIZ.title)]  # (the oldest programme's tick alone)
        t.update_timeline(day(position=DAY - 6_000.0, lag=6_000.0), oldest, GUIDE)
        self.click(t, "scale:hours")  # the last 3 h: the news' and the film's starts
        self.assertIs(t.scale(), Scale.HOURS)
        labels = [label for _x, label, _box in t.tick_marks()]
        self.assertEqual(labels, [NEWS.title, FILM.title])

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
        # Its name is drawn in its wider piece (before the break), never across it (the
        # pointer gone: the card over the block would name it too).
        leave(t)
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

    # ---- the hover card ----------------------------------------------------------------------

    def wild(self, **kw):
        """Harbour TV an hour behind live, at the start of Wild Coasts (the Programme scale)."""
        t = self.make(**kw)
        t.show_timeshift("Harbour TV", "Wild Coasts")
        t.update_timeline(day(buffer_start=OWN), [], [WILD])
        self.assertIs(t.scale(), Scale.PROGRAMME)
        return t

    def on_bar(self, t, second):
        """The point on the bar's line at timeline second `second`."""
        seek = t.seek_rect()
        return QPointF(seek.x() + seek.width() * t.fraction_of(second), seek.center().y())

    def drawn(self, t):
        """The texts `t` paints."""
        texts: list = []
        original = QPainter.drawText

        def record(painter, *args, _texts=texts, _original=original):
            if args and isinstance(args[-1], str):
                _texts.append(args[-1])
            return _original(painter, *args)

        QPainter.drawText = record
        try:
            t.grab()
        finally:
            QPainter.drawText = original
        return texts

    def test_hover_card_says_where_and_what(self):
        t = self.wild()
        self.assertIsNone(t.hover_card())
        self.assertTrue(t.hover_rect().isEmpty())
        point = self.on_bar(t, DAY - 1_800.0)  # half an hour behind live
        hover(t, point)
        card = t.hover_card()
        self.assertIsNotNone(card)
        seek = t.seek_rect()
        pixel = (WILD.end - WILD.start) / seek.width()
        self.assertAlmostEqual(card.t, DAY - 1_800.0, delta=2 * pixel)
        self.assertEqual(card.time, clock_of(card.t))  # as the bubble reads it: 19:12:00
        self.assertEqual(card.where, "in your buffer")
        self.assertEqual(card.title, "Wild Coasts")
        # Over the pointer, above the bar, within its ends.
        box = t.hover_rect()
        self.assertLess(box.bottom(), seek.top())
        self.assertAlmostEqual(box.center().x(), point.x(), delta=1.0)
        self.assertGreaterEqual(box.left(), seek.left())
        self.assertLessEqual(box.right(), seek.right())
        self.assertFalse(t.grab().isNull())
        # Past live (the programme's faint future) it says live, as a click goes no further.
        hover(t, self.on_bar(t, DAY + 900.0))
        self.assertEqual(t.hover_card().t, DAY)
        # All: 5 h behind live, where the guide knows nothing, comes from the channel's server.
        self.click(t, "scale:all")
        self.assertEqual([s for _r, s in t.blocks()], [WILD])
        seek = t.seek_rect()
        hover(t, self.on_bar(t, DAY - 18_000.0))
        card = t.hover_card()
        self.assertAlmostEqual(card.t, DAY - 18_000.0, delta=2 * DAY / seek.width())
        self.assertEqual(card.where, "from the channel's server")
        self.assertEqual(card.title, "")
        # Over the programme's block the card names it, and a click's way (it ends past live).
        block = self.block(t, WILD)
        hover(t, block.center())
        self.assertEqual(
            t.hover_card(),
            HoverCard(WILD.start, "18:42 – 20:12", "Click: play it from 18:42", "Wild Coasts"),
        )
        self.assertLess(t.hover_rect().bottom(), seek.top())
        self.assertFalse(t.grab().isNull())
        # Above the strip (the bar's press area, a click goes to the point): the moment there.
        hover(t, QPointF(block.center().x(), seek.top() - seek.height() / 2))
        card = t.hover_card()
        self.assertEqual((card.where, card.title), ("in your buffer", "Wild Coasts"))
        self.assertEqual(card.time, clock_of(card.t))

    def test_archive_bar_says_archive(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(timeline(archive=True), [])  # catch-up: the provider's archive plays
        seek = t.seek_rect()
        y = seek.center().y()
        hover(t, QPointF(seek.x() + seek.width() * 0.75, y))
        self.assertEqual(t.hover_card().where, "from the provider's archive")
        # A live bar that reaches into the provider's archive: before the buffer, its archive.
        t.update_timeline(timeline(buffer_start=1_740.0), [])
        hover(t, QPointF(seek.x() + seek.width() * 0.25, y))
        self.assertEqual(t.hover_card().where, "from the provider's archive")
        hover(t, QPointF(seek.x() + seek.width() * 0.75 + 1, y))
        self.assertEqual(t.hover_card().where, "in your buffer")
        # One whose provider's archive plays through the session (2.7): before it, its archive.
        t.update_timeline(timeline(buffer_start=1_740.0, window_start=0.0, archive_part=True), [])
        hover(t, QPointF(seek.x() + seek.width() * 0.25 + 1, y))
        self.assertEqual(t.hover_card().where, "from the provider's archive")
        # ... past the channel's own window (from 900 s): the window is its server's.
        both = timeline(buffer_start=1_740.0, window_start=0.0, archive_part=True)
        t.update_timeline(dict(both, server_start=900.0), [])
        hover(t, QPointF(seek.x() + seek.width() * 0.2, y))  # 696 s
        self.assertEqual(t.hover_card().where, "from the provider's archive")
        hover(t, QPointF(seek.x() + seek.width() * 0.4, y))  # 1,392 s
        self.assertEqual(t.hover_card().where, "from the channel's server")
        # A site's recording (2.15): the channel's server.
        t.update_timeline(timeline(buffer_start=1_740.0, window_start=0.0, window_end=900.0), [])
        hover(t, QPointF(seek.x() + seek.width() * 0.25, y))
        self.assertEqual(t.hover_card().where, "from the channel's server")

    def test_card_goes_on_leave(self):
        t = self.wild()
        point = self.on_bar(t, DAY - 1_800.0)
        hover(t, point)
        self.assertIsNotNone(t.hover_card())
        self.assertFalse(t.hover_rect().isEmpty())
        leave(t)
        self.assertIsNone(t.hover_card())
        self.assertTrue(t.hover_rect().isEmpty())
        # A press off the bar (a button) takes it away too, until the pointer moves again.
        hover(t, point + QPointF(6, 0))
        self.assertIsNotNone(t.hover_card())
        press_at(t, t.button_rect("play").center())
        self.assertIsNone(t.hover_card())
        # And with the bar: another mode, or the controls hiding.
        hover(t, point)
        self.assertIsNotNone(t.hover_card())
        t.show_vod("Salt Roads", "2024")
        t.update_position(60_000, 7_200_000)
        hover(t, point + QPointF(6, 0))
        self.assertIsNone(t.hover_card())  # (a film's bar has none)
        t = self.wild()
        hover(t, point)
        self.assertIsNotNone(t.hover_card())
        t.dismiss()
        t.show()
        self.assertIsNone(t.hover_card())

    def test_card_asks_the_picture_source_for_its_second(self):
        t = self.wild()
        calls = []

        def source(second, fetch):
            calls.append((second, fetch))
            return solid(16, 9)

        t.set_picture_source(source)
        self.assertEqual(calls, [])  # nothing hovered: nothing asked
        for dx in (0, 7, 14):
            hover(t, self.on_bar(t, DAY - 1_800.0) + QPointF(dx, 0))
        t.grab()  # painted: what is at hand only
        self.assertTrue(calls)
        self.assertEqual([c for c in calls if c[1]], [])
        card = t.hover_card()
        un = ui_units(1280)
        width, _height, pad = CARD_FRAME
        self.assertEqual(t.hover_rect().width(), un.px(width) + 2 * un.px(pad))  # the picture's
        elapse(PICTURE_REST_MS + 50)  # rested: the source may make that second's
        self.assertEqual([c for c in calls if c[1]], [(card.t, True)])
        elapse(PICTURE_REST_MS + 50)  # resting on asks no more
        self.assertEqual(len([c for c in calls if c[1]]), 1)
        hover(t, self.on_bar(t, DAY - 1_200.0))  # a move waits again, for its own second
        elapse(PICTURE_REST_MS + 50)
        fetched = [second for second, fetch in calls if fetch]
        self.assertEqual(fetched, [card.t, t.hover_card().t])
        self.assertNotEqual(fetched[0], fetched[1])
        # Over a block of All's strip the card names the programme: no picture is asked.
        self.click(t, "scale:all")
        count = len(calls)
        hover(t, self.block(t, WILD).center())
        t.grab()
        elapse(PICTURE_REST_MS + 50)
        self.assertEqual(calls[count:], [])
        # No source: no picture, the card as wide as its text.
        t.set_picture_source(None)
        hover(t, self.on_bar(t, DAY - 18_000.0))
        self.assertLess(t.hover_rect().height(), un.px(CARD_FRAME[1]))

    def test_a_picture_at_hand_repaints_the_card(self):
        t = self.wild()
        mirror = self.make(480, 270)
        t.add_mirror(mirror)  # (the desktop picture in picture's controls: the same source)
        made: list = []
        picture = solid(384, 216)

        def source(second, fetch):
            return picture if made else None

        t.set_picture_source(source)
        hover(t, self.on_bar(t, DAY - 1_800.0))
        t.grab()
        plain = t.hover_rect()
        # The windows' first paints, whole, pending since they showed (grab() paints a pixmap,
        # not the window): delivered now, before what the picture repaints is recorded.
        elapse(50)
        painted = _Painted(t)
        made.append(True)  # the picture was made
        with (
            mock.patch.object(mirror, "picture_ready", wraps=mirror.picture_ready) as told,
            mock.patch.object(t, "update", wraps=t.update) as updates,
        ):
            t.picture_ready()
        self.assertEqual(told.call_count, 1)
        self.assertTrue(updates.call_args_list)
        for call in updates.call_args_list:
            self.assertEqual(len(call.args), 1, call)  # a rect each: never the whole overlay
        elapse(50)  # (the repaint asked for)
        card = t.hover_rect()
        un = ui_units(1280)
        self.assertGreaterEqual(card.height(), plain.height() + un.px(CARD_FRAME[1]))
        self.assertTrue(covers(painted.region, card))
        self.assertFalse(painted.region.contains(QPoint(640, 100)))  # never the whole overlay
        # The mirror shows the same picture over its own bar (as wide as its texts at the
        # small window's font floor, at least the picture's).
        hover(mirror, self.on_bar(mirror, DAY - 1_800.0))
        self.assertIs(mirror._card().image, picture)
        small = ui_units(480)
        self.assertGreaterEqual(mirror.hover_rect().width(), small.px(CARD_FRAME[0]))

    def test_no_card_over_the_chip_the_times_or_the_buttons(self):
        t = self.wild()
        layout = t._layout()
        times = layout["times"]
        hover(t, QPointF(times.left() + 20, times.center().y()))
        self.assertIsNone(t.hover_card())
        chip = t.button_rect("scale:hours")
        top = QPointF(chip.center().x(), chip.top() + 1)
        self.assertFalse(t._seek_hit(layout).contains(top))  # under the bar's press area
        for point in (chip.center(), top, t.button_rect("play").center()):
            with self.subTest(point=point):
                hover(t, point)
                self.assertIsNone(t.hover_card())
        seek = t.seek_rect()
        hover(t, QPointF(seek.center().x() + 40, seek.top() - seek.height() / 2))
        self.assertIsNotNone(t.hover_card())  # the press area above the line

    def test_the_bubble_gives_way_to_the_card(self):
        t = self.guided()
        bubble = t.bubble_text()
        self.assertIn(bubble, self.drawn(t))
        seek = t.seek_rect()
        hover(t, QPointF(seek.x() + seek.width() * 0.5, seek.center().y()))  # away from the knob
        card = t.hover_card()
        self.assertNotEqual(card.time, bubble)
        texts = self.drawn(t)
        self.assertNotIn(bubble, texts)
        for text in (card.time, card.where, card.title):  # QiTV's own words whole
            self.assertIn(text, texts)
        leave(t)
        self.assertIn(bubble, self.drawn(t))

    def test_during_a_drag_the_card_follows_the_drag_point(self):
        t = self.guided()
        seek = t.seek_rect()
        y = round(seek.center().y())
        start = QPoint(round(seek.x() + seek.width() * 0.3), y)
        to = QPoint(round(seek.x() + seek.width() * 0.45), y)
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, start)
        self.assertIsNotNone(t.hover_card())  # at the press
        QTest.mouseMove(t, to)
        card = t.hover_card()
        self.assertEqual(card.t, t._shown_t())
        self.assertEqual(card.time, t.bubble_text())  # what the bubble would say there
        self.assertAlmostEqual(t.hover_rect().center().x(), to.x(), delta=1.5)
        self.assertEqual(self.drawn(t).count(card.time), 1)  # the card's: no bubble with it
        spy = QSignalSpy(t.seekToRequested)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, to)
        self.assertEqual(spy.count(), 1)
        self.assertAlmostEqual(spy.at(0)[0], card.t, delta=1.0)
        self.assertIsNotNone(t.hover_card())  # let go on the bar: the pointer's card again
        # A press on a block (a click) names the block; dragged off it, the point.
        strip = self.strip_day()
        news = self.block(strip, NEWS).center().toPoint()
        QTest.mousePress(strip, Qt.LeftButton, Qt.NoModifier, news)
        self.assertEqual(strip.hover_card().title, "Evening News")
        self.assertTrue(strip.hover_card().where.startswith("Click: play it from"))
        quiz = self.block(strip, QUIZ).center().toPoint()
        QTest.mouseMove(strip, quiz)
        card = strip.hover_card()
        self.assertEqual(card.t, strip._shown_t())
        self.assertEqual(card.title, "Quay Quiz")  # the moment there, in its programme
        self.assertEqual(len(card.time), 8)  # "16:12:00": a moment, not a block's times
        QTest.mouseRelease(strip, Qt.LeftButton, Qt.NoModifier, quiz)

    def test_a_hover_repaints_the_band_and_the_card_alone(self):
        t = self.wild()
        point = self.on_bar(t, DAY - 1_800.0)
        hover(t, point)
        t.grab()
        old = t.hover_rect()
        with (
            mock.patch.object(t, "_layout_now", wraps=t._layout_now) as laid_out,
            mock.patch.object(t, "update", wraps=t.update) as updates,
        ):
            hover(t, point + QPointF(30, 0))
        self.assertEqual(laid_out.call_count, 0)  # nothing laid out again
        self.assertTrue(updates.call_args_list)
        region = QRegion()
        for call in updates.call_args_list:
            [rect] = call.args  # never the whole overlay
            region = region.united(QRegion(rect))
        for box in (old, t.hover_rect()):
            self.assertTrue(covers(region, box), (box, region.boundingRect()))
        self.assertFalse(region.contains(QPoint(640, 100)))
        # A move that changes nothing on it repaints nothing.
        with mock.patch.object(t, "update", wraps=t.update) as again:
            hover(t, point + QPointF(30, 0.4))
        again.assert_not_called()

    def hosted(self, source=None):
        """`wild`'s state over a host that counts what it is told."""
        host = _CountingHost()
        host.resize(1280, 720)
        self.addCleanup(host.close)
        t = Transport(host, idle_ms=3000, now=lambda: NOW)
        host.show()
        t.show_timeshift("Harbour TV", "Wild Coasts")
        t.update_timeline(day(buffer_start=OWN), [], [WILD])
        if source is not None:
            t.set_picture_source(source)
        t.grab()
        self.assertTrue(t.isVisible())
        return host, t

    def test_the_mask_takes_the_card_in_while_it_shows(self):
        host, t = self.hosted(lambda second, fetch: solid(384, 216))
        before = host.changes
        point = self.on_bar(t, DAY - 1_800.0)
        hover(t, point)
        self.assertEqual(host.changes, before + 1)  # told as it came
        card = t.hover_rect()
        shade_top = 720 - round(720 * 0.42)
        self.assertLess(card.top(), shade_top)  # (at this size it reaches over the shade)
        self.assertTrue(covers(t.mask_region(), card))
        for dx in (6, 12, -30):
            hover(t, point + QPointF(dx, 0))
            self.assertTrue(covers(t.mask_region(), t.hover_rect()))
        self.assertEqual(host.changes, before + 1)  # never at a move
        leave(t)
        self.assertEqual(host.changes, before + 2)  # and as it went
        self.assertFalse(t.mask_region().contains(QPoint(640, round(card.top()) + 2)))

    def test_a_resting_pointer_asks_again_as_the_bar_slides(self):
        # The 3 h bar trails live: the second under a resting pointer moves on with it. The
        # picture asked last stands in while its second is within 10 s of the card's; further
        # on, the card's own second is asked for.
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(live_day(), [])
        self.assertIs(t.scale(), Scale.HOURS)
        asked: list = []
        picture = solid(16, 9)

        def source(second, fetch):
            if fetch:
                asked.append(second)
            return picture if asked and second == asked[0] else None  # the first one's only

        t.set_picture_source(source)
        hover(t, self.on_bar(t, DAY - 1_800.0))
        elapse(PICTURE_REST_MS + 50)
        first = t.hover_card().t
        self.assertEqual(asked, [first])
        self.assertIs(t._card().image, picture)
        t.update_timeline(live_day(5.0), [])  # five seconds on, the pointer still
        self.assertAlmostEqual(t.hover_card().t, first + 5.0, delta=0.01)
        self.assertEqual(asked, [first])
        self.assertIs(t._card().image, picture)  # the picture at hand stands in
        t.update_timeline(live_day(11.0), [])  # eleven: the card's own second is asked for
        second = t.hover_card().t
        self.assertAlmostEqual(second, first + 11.0, delta=0.01)
        self.assertEqual(asked, [first, second])
        self.assertIsNone(t._card().image)  # (not made yet, and the first is too far)
        t.update_timeline(live_day(11.0), [])  # the same second: nothing more
        self.assertEqual(asked, [first, second])
        hover(t, self.on_bar(t, DAY - 1_200.0))  # a move: it waits to rest again
        t.update_timeline(live_day(30.0), [])
        self.assertEqual(len(asked), 2)
        elapse(PICTURE_REST_MS + 50)
        self.assertEqual(asked[-1], t.hover_card().t)

    def test_a_move_builds_the_card_once_and_asks_the_source_once(self):
        # The card is built for what it depends on: the move's own update and the repaint it
        # asks for share it, so the source (a scan of the buffer's segments) is asked once.
        t = self.wild()
        t._rest.setInterval(3_600_000)  # (moves only: no rest asks for a picture here)
        calls: list = []

        def source(second, fetch):
            calls.append(fetch)
            return solid(16, 9)

        t.set_picture_source(source)
        point = self.on_bar(t, DAY - 1_800.0)
        hover(t, point)
        QApplication.processEvents()
        for dx in (5.0, 10.0, 15.0):
            calls.clear()
            hover(t, point + QPointF(dx, 0))
            QApplication.processEvents()  # (the repaint it asked for)
            t.grab()
            with self.subTest(dx=dx):
                self.assertEqual(calls, [False])
                self.assertIsNotNone(t.hover_card())  # (and asking it again builds nothing)
                self.assertEqual(calls, [False])

    def test_the_guide_over_the_bar_is_worked_out_once_per_state(self):
        # Each `_layout` asks whether the guide's programmes make All's strip (a move asks it
        # some 30 times): worked out once for what it depends on, kept while that stays.
        t = self.strip_day()
        starts = [(s.start, s.title) for s in GUIDE]
        t.hide()  # (hidden, a state is only kept: nothing else lays the guide out meanwhile)

        def later(shift, **changes):
            edge = DAY + shift
            return day(end=edge, live_edge=edge, **changes)

        with mock.patch.object(t, "_guide_extents", wraps=t._guide_extents) as extents:
            t.update_timeline(later(1.0), starts, GUIDE)  # the timeline slid on
            self.assertEqual(extents.call_count, 0)
            for _ in range(30):
                t._layout()
            self.assertEqual(extents.call_count, 1)
            t.update_timeline(later(1.0, position=BEHIND + 1.0), starts, GUIDE)  # played on
            for _ in range(30):
                t._layout()
            self.assertEqual(extents.call_count, 1)  # (the position is not what it reads)
            t.update_timeline(later(2.0), starts, GUIDE)
            for _ in range(30):
                t._layout()
            self.assertEqual(extents.call_count, 2)

    def test_a_pointer_resting_on_a_sliding_bar_stops_asking_after_two_minutes(self):
        # Each picture is a segment read and a frame decoded: resting on a bar that slides for
        # five minutes asks one at the rest, then one each time the card's second is over 10 s
        # from the one asked last, for two minutes; a move rests anew.
        clock = [1_000.0]
        t = Transport(None, idle_ms=3000, now=lambda: NOW, clock=lambda: clock[0])
        t.setGeometry(0, 0, 1280, 720)
        t.show()
        t.grab()
        self.addCleanup(t.close)
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(live_day(), [])
        asked: list = []

        def source(second, fetch):
            if fetch:
                asked.append(second)
            return None

        t.set_picture_source(source)
        hover(t, self.on_bar(t, DAY - 1_800.0))
        elapse(PICTURE_REST_MS + 50)
        self.assertEqual(len(asked), 1)
        for second in range(1, 301):  # five minutes of ticks, a second each
            clock[0] += 1.0
            t.update_timeline(live_day(float(second)), [])
        self.assertGreater(len(asked), 1)  # it asked again as the bar slid ...
        bound = math.ceil(PICTURE_REST_S / PICTURE_NEAR_S) + 1
        self.assertLessEqual(len(asked), bound)  # ... and stopped
        self.assertLess(asked[-1] - asked[0], PICTURE_REST_S + PICTURE_NEAR_S)
        count = len(asked)
        hover(t, self.on_bar(t, DAY - 900.0))  # a move: a new rest
        elapse(PICTURE_REST_MS + 50)
        self.assertEqual(len(asked), count + 1)
        clock[0] += 11.0
        t.update_timeline(live_day(311.0), [])
        self.assertEqual(len(asked), count + 2)  # and it asks again as the bar slides

    def test_no_picture_is_asked_once_the_card_went_before_the_rest(self):
        for end in ("leave", "press", "hide"):
            with self.subTest(end=end):
                t = self.wild()
                asked: list = []

                def source(second, fetch, _asked=asked):
                    _asked.append(fetch)
                    return solid(16, 9)

                t.set_picture_source(source)
                hover(t, self.on_bar(t, DAY - 1_800.0))
                if end == "leave":
                    leave(t)
                elif end == "press":
                    press_at(t, t.button_rect("play").center())  # off the bar
                else:
                    t.dismiss()
                elapse(PICTURE_REST_MS + 50)
                self.assertNotIn(True, asked)

    def test_over_a_picture_in_picture_the_card_keeps_its_clicks(self):
        # The host cuts the PiP's hole out of the overlays but what they claim: the card's
        # band is claimed while it shows, so the small picture does not cut it.
        t = self.wild()
        self.click(t, "scale:hours")
        seek = t.seek_rect()
        pip = QRect(round(seek.right()) - 420, round(seek.top()) - 280, 420, 240)
        t.set_pip_rect(pip)
        hover(t, self.on_bar(t, DAY - 600.0))  # near the bar's right end, under the PiP
        card = t.hover_rect()
        self.assertTrue(QRectF(pip).intersects(card))
        self.assertTrue(covers(t.hole_claims(), card))
        leave(t)
        self.assertFalse(covers(t.hole_claims(), card))

    def test_a_small_window_keeps_qitvs_own_words_whole(self):
        # 480 px wide, the texts at the font floor (11 px): wider than the card's 25u.
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        mirror = self.make(480, 270)
        t.add_mirror(mirror)
        t.update_timeline(day(buffer_start=OWN), [])  # no guide: the last 3 h
        self.assertIs(mirror.scale(), Scale.HOURS)
        hover(mirror, self.on_bar(mirror, DAY - 9_000.0))  # before the buffer
        card = mirror.hover_card()
        self.assertEqual(card.where, "from the channel's server")
        self.assertIn("from the channel's server", self.drawn(mirror))  # whole
        box, seek = mirror.hover_rect(), mirror.seek_rect()
        self.assertGreater(box.width(), ui_units(480).px(25.0))
        self.assertGreaterEqual(box.left(), seek.left())
        self.assertLessEqual(box.right(), seek.right())

    def test_a_picture_at_hand_tells_the_host_nothing(self):
        made: list = []
        picture = solid(384, 216)
        host, t = self.hosted(lambda second, fetch: picture if made else None)
        hover(t, self.on_bar(t, DAY - 1_800.0))
        plain = t.hover_rect()
        before = host.changes
        made.append(True)
        t.picture_ready()
        self.assertEqual(host.changes, before)  # the mask already reaches the tallest card
        card = t.hover_rect()
        self.assertGreater(card.height(), plain.height())
        self.assertTrue(covers(t.mask_region(), card))

    def test_the_mask_lets_go_with_the_bar(self):
        for end in ("vod", "dismiss"):
            with self.subTest(end=end):
                host, t = self.hosted()
                hover(t, self.on_bar(t, DAY - 1_800.0))
                top = t._card_reach().top() + 2
                self.assertLess(top, 720 - round(720 * 0.42))  # over the shade: the lift's alone
                self.assertTrue(t.mask_region().contains(QPoint(640, top)))
                before = host.changes
                if end == "vod":
                    t.show_vod("Salt Roads", "2024")
                else:
                    t.dismiss()
                self.assertGreater(host.changes, before)
                self.assertFalse(t.mask_region().contains(QPoint(640, top)))

    def test_a_drag_at_the_live_edge_shows_its_point_and_seeks_only_back(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(at_live(), [])
        self.assertTrue(t.texts()[1].startswith("Stay live"), t.texts())
        seek = t.seek_rect()
        y = round(seek.center().y())
        live = QPoint(round(seek.right()) - 1, y)  # the knob, on live
        to = QSignalSpy(t.seekToRequested)
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, live)
        card = t.hover_card()
        self.assertEqual(card.t, t._shown_t())
        self.assertEqual(card.where, "in your buffer")
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, live)
        self.assertEqual(to.count(), 0)  # at or after what plays: the stream is not opened again
        back = QPoint(round(seek.x() + seek.width() * 0.9), y)
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, live)
        QTest.mouseMove(t, back)
        card = t.hover_card()
        self.assertEqual(card.t, t._shown_t())
        self.assertAlmostEqual(t.hover_rect().center().x(), back.x(), delta=1.5)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, back)
        self.assertEqual(to.count(), 1)
        self.assertAlmostEqual(to.at(0)[0], card.t, delta=1.0)

    def test_each_window_has_its_own_card(self):
        t = self.wild()
        mirror = self.make(480, 270)
        t.add_mirror(mirror)
        hover(t, self.on_bar(t, DAY - 1_800.0))
        self.assertIsNotNone(t.hover_card())
        self.assertIsNone(mirror.hover_card())
        leave(t)
        hover(mirror, self.on_bar(mirror, DAY - 1_800.0))
        self.assertIsNotNone(mirror.hover_card())
        self.assertIsNone(t.hover_card())


if __name__ == "__main__":
    unittest.main()
