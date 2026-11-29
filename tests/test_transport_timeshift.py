from datetime import datetime, timezone
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QWidget
from timer_fixtures import elapse

from ui.keymap import key_hint
from ui.overlays.painting import ui_units
from ui.overlays.seek_scale import Span
from ui.overlays.transport import GAP_PX, Transport, fmt_behind
from ui.theme import PALETTE

# 19:42 local time, as an aware datetime: the buffer below starts 58 minutes earlier (18:44).
NOW = datetime(2026, 10, 15, 19, 42).astimezone()
PROGRAMME = [(960.0, "19:00 Wild Coasts")]


def timeline(**changes):
    state = {
        "start": 0.0,
        "end": 3480.0,
        "position": 3442.0,
        "live_edge": 3480.0,
        "lag": 38.0,
        "mode": "shifted",
        "rate": 1.0,
        "paused": False,
        "ended": False,
    }
    state.update(changes)
    return state


def at_edge(lag=0.9, rate=1.0):
    return timeline(position=3480.0 - lag, lag=lag, mode="live", rate=rate)


class Recorder(QWidget):
    """Stands in for the OverlayHost: records every press that falls through an overlay."""

    def __init__(self):
        super().__init__()
        self.presses = 0

    def mousePressEvent(self, event):
        self.presses += 1


class TimeShiftCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make(self, idle_ms=3000, now=lambda: NOW, parent=None):
        t = Transport(parent, idle_ms=idle_ms, now=now)
        t.setGeometry(0, 0, 1280, 720)
        t.show()
        t.grab()  # warm up font loading so timer tests are not skewed by first paint
        self.addCleanup(t.close)
        return t

    def shifted(self, **kw):
        t = self.make(**kw)
        t.show_timeshift("104 · Nature One HD", "Wild Coasts")
        t.update_timeline(timeline(), PROGRAMME)
        return t

    def click(self, t, point):
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, point)

    # ---- texts --------------------------------------------------------------------------------

    def test_behind_live_format(self):
        self.assertEqual(fmt_behind(38), "−00:38")
        self.assertEqual(fmt_behind(38.9), "−00:38")
        self.assertEqual(fmt_behind(0), "−00:00")
        self.assertEqual(fmt_behind(-2.5), "−00:00")
        self.assertEqual(fmt_behind(605), "−10:05")
        self.assertEqual(fmt_behind(3725), "−1:02:05")

    def test_shifted_texts(self):
        t = self.shifted()
        self.assertEqual(t.texts(), ("Buffer from 18:44", "−00:38 behind live"))

    def test_buffer_start_is_local_wall_clock(self):
        for now in (NOW.astimezone(timezone.utc), datetime(2026, 10, 15, 19, 42)):
            t = self.make(now=lambda now=now: now)
            t.show_timeshift("104", "Nature")
            t.update_timeline(timeline(), [])
            self.assertEqual(t.texts()[0], "Buffer from 18:44", now)

    # ---- seeking ------------------------------------------------------------------------------

    def test_click_at_buffer_midpoint_seeks_there(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(
            timeline(start=100.0, end=400.0, live_edge=400.0, position=350.0, lag=50.0), []
        )
        to = QSignalSpy(t.seekToRequested)
        ms = QSignalSpy(t.seekRequested)
        r = t.seek_rect()
        self.click(t, QPoint(round(r.center().x()), round(r.center().y())))
        self.assertEqual(to.count(), 1)
        self.assertAlmostEqual(to.at(0)[0], 250.0, delta=1.0)
        self.assertEqual(ms.count(), 0)

    def test_drag_previews_lag_and_survives_idle(self):
        t = self.shifted(idle_ms=60)
        spy = QSignalSpy(t.seekToRequested)
        r = t.seek_rect()
        y = round(r.center().y())
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(r.right() - 2), y))
        QTest.mouseMove(t, QPoint(round(r.center().x()), y))
        self.assertEqual(t.texts()[1], "−29:00 behind live")
        elapse(250)
        self.assertTrue(t.isVisible())
        t.update_timeline(at_edge(), PROGRAMME)  # caught up mid-drag: it still reads where it goes
        self.assertIn("seek", t._layout())
        self.assertEqual(t.texts()[1], "−29:00 behind live")
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(r.center().x()), y))
        self.assertEqual(spy.count(), 1)
        self.assertAlmostEqual(spy.at(0)[0], 1740.0, delta=6.0)
        self.assertTrue(t.isVisible())
        elapse(250)
        self.assertTrue(t.isVisible())  # the pointer rests on the bar (it shows at live too)
        QApplication.sendEvent(t, QEvent(QEvent.Type.Leave))  # onto the picture
        elapse(250)
        self.assertFalse(t.isVisible())

    def test_drag_anchors_on_the_bar_while_the_buffer_slides(self):
        t = self.shifted()
        spy = QSignalSpy(t.seekToRequested)
        r = t.seek_rect()
        x, y = round(r.center().x()), round(r.center().y())
        frac = (x - r.x()) / r.width()
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
        # The ring evicts and grows by 120 s while the button is held.
        t.update_timeline(
            timeline(start=120.0, end=3600.0, live_edge=3600.0, position=3562.0), PROGRAMME
        )
        target = 120.0 + frac * 3480.0  # the same spot on the bar, not the same moment
        self.assertEqual(t.texts()[1], f"{fmt_behind(3600.0 - target)} behind live")
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
        self.assertEqual(spy.count(), 1)
        self.assertAlmostEqual(spy.at(0)[0], target, places=6)

    # ---- buttons ------------------------------------------------------------------------------

    def test_go_live_chip_only_when_behind(self):
        t = self.shifted()
        spy = QSignalSpy(t.goLiveRequested)
        self.click(t, t.button_rect("golive").center().toPoint())
        self.assertEqual(spy.count(), 1)
        self.assertGreater(t.button_rect("subtitles").x(), t.button_rect("golive").right())
        # Shifted or catching up (a chosen speed) always shows the chip, close to live or not.
        t.update_timeline(timeline(position=3477.0, lag=3.0), PROGRAMME)
        self.assertIn("seek", t._layout())
        self.assertIn("golive", t._layout())
        t.update_timeline(timeline(position=3479.0, lag=1.0, mode="catching_up"), PROGRAMME)
        self.assertIn("golive", t._layout())
        # Stay-live far behind the target is still live: the bar with LIVE in Go live's place.
        t.update_timeline(at_edge(lag=5.0, rate=1.10), PROGRAMME)
        self.assertIn("seek", t._layout())
        self.assertNotIn("golive", t._layout())
        self.assertIn("live", t._layout())
        t.update_timeline(at_edge(), PROGRAMME)
        self.assertNotIn("golive", t._layout())
        self.assertIn("live", t._layout())
        self.assertIsNone(t.control_at(t.button_rect("live").center()))  # a badge, no button
        self.click(t, t.button_rect("live").center().toPoint())
        self.assertEqual(spy.count(), 1)  # (the first click's, behind live)

    def test_back_button_steps_fifteen_seconds(self):
        t = self.shifted()
        spy = QSignalSpy(t.seekRelativeRequested)
        self.click(t, t.button_rect("back15").center().toPoint())
        self.assertEqual(spy.at(0)[0], -15_000)
        self.assertIn("15", t.tooltip_at(t.button_rect("back15").center()))

    def test_timeshift_buttons_emit(self):
        t = self.shifted()
        start = QSignalSpy(t.programmeStartRequested)
        self.click(t, t.button_rect("start").center().toPoint())
        self.assertEqual(start.count(), 1)
        rel = QSignalSpy(t.seekRelativeRequested)
        for name in ("back15", "fwd10", "fwd60"):
            self.click(t, t.button_rect(name).center().toPoint())
        self.assertEqual([rel.at(i)[0] for i in range(3)], [-15_000, 10_000, 60_000])
        speed = QSignalSpy(t.speedRequested)
        self.click(t, t.button_rect("faster").center().toPoint())
        self.click(t, t.button_rect("slower").center().toPoint())
        self.assertEqual([speed.at(0)[0], speed.at(1)[0]], [1.25, 1.0])
        play = QSignalSpy(t.playPauseRequested)
        self.click(t, t.button_rect("play").center().toPoint())
        self.assertEqual(play.count(), 1)
        left_to_right = [
            "play",
            "start",
            "back15",
            "fwd10",
            "fwd60",
            "stop",
            "slower",
            "speed",
            "faster",
        ]
        xs = [t.button_rect(name).x() for name in left_to_right]
        self.assertEqual(xs, sorted(xs))

    def test_the_buttons_keep_their_places_when_the_bar_comes(self):
        # The bar comes with the session's first state: a second click on the same spot
        # resumes (⏮ takes ■'s place, not play's), ◀15 steps back again, and the right-hand
        # buttons keep one order (2.8.12). From then on the live edge's row is the one behind
        # live: a pause there moves nothing, every button (and the chip, LIVE or Go live, in
        # one place) stays under the pointer.
        for width in (800, 1024, 1280, 1600, 1920):
            t = self.make()
            t.setGeometry(0, 0, width, width * 9 // 16)
            t.show_timeshift("104 · Nature One HD", "Wild Coasts")
            t.set_pip_state(True, False)
            t.set_grid_state(True, False)
            first = t._layout()  # before the first state
            self.assertNotIn("seek", first)
            t.update_timeline(at_edge(), PROGRAMME)
            edge = t._layout()
            t.update_timeline(timeline(paused=True), PROGRAMME)
            behind = t._layout()
            self.assertIn("seek", edge)
            for name in ("play", "back15", "previous", "guide", "search", "volume", "audio"):
                self.assertEqual(first[name], behind[name], (width, name))
            for name in ("subtitles", "picture", "external", "grid", "pip", "fullscreen"):
                self.assertEqual(first[name], behind[name], (width, name))
            buttons = set(behind) - {"golive", "times", "seek"}
            self.assertEqual(buttons, set(edge) - {"live", "indicator", "times", "seek"}, width)
            for name in buttons:
                self.assertEqual(edge[name], behind[name], (width, name))
            self.assertEqual(edge["live"].right(), behind["golive"].right(), width)
            spy = QSignalSpy(t.playPauseRequested)
            self.click(t, first["play"].center().toPoint())
            self.assertEqual(spy.count(), 1)

    def test_the_bar_buttons_name_themselves(self):
        t = self.shifted()
        tips = {n: t.tooltip_at(t.button_rect(n).center()) for n in ("start", "fwd60")}
        self.assertEqual(tips, {"start": "Programme start", "fwd60": "Forward 60 seconds"})

    def test_speed_chip_follows_the_session_rate(self):
        t = self.shifted()
        t.update_timeline(timeline(mode="catching_up", rate=1.5), PROGRAMME)
        speed = QSignalSpy(t.speedRequested)
        self.click(t, t.button_rect("faster").center().toPoint())
        self.assertEqual(speed.at(0)[0], 1.75)  # 2.15: 1.75x comes after 1.5x
        t.update_timeline(at_edge(lag=4.0, rate=1.05), PROGRAMME)  # stay-live's nudge, not a choice
        self.assertEqual(t._speed, 1.0)  # the edge's dim chip reads 1x, and does nothing
        self.click(t, t.button_rect("faster").center().toPoint())
        self.assertEqual(speed.count(), 1)
        t.update_timeline(timeline(position=3476.0, lag=4.0), PROGRAMME)  # the nudge is not kept
        self.click(t, t.button_rect("faster").center().toPoint())
        self.assertEqual(speed.at(1)[0], 1.25)

    def test_the_speed_keys_do_nothing_at_the_live_edge(self):
        # [ and ]: at the live edge the speed chip is dim, its − and + do nothing, nor do these
        # (stay-live's nudges are not a chosen speed); behind live they step as the buttons do.
        t = self.shifted()
        speed = QSignalSpy(t.speedRequested)
        t.update_timeline(at_edge(lag=4.0, rate=1.05), PROGRAMME)
        self.assertEqual((t.step_speed(1), t.step_speed(-1)), (False, False))
        self.assertEqual(speed.count(), 0)
        t.update_timeline(timeline(), PROGRAMME)
        self.assertEqual((t.step_speed(1), t.step_speed(1)), (True, True))
        self.assertEqual([speed.at(i)[0] for i in range(speed.count())], [1.25, 1.5])

    def test_clicks_on_the_bar_and_chips_do_not_fall_through(self):
        host = Recorder()
        host.resize(1280, 720)
        host.show()
        self.addCleanup(host.close)
        t = self.make(parent=host)
        t.show_timeshift("104", "Nature")
        t.update_timeline(timeline(), PROGRAMME)
        for point in (
            t.seek_rect().center().toPoint(),
            t.button_rect("golive").center().toPoint(),
            t.button_rect("slower").center().toPoint(),
            t.button_rect("speed").center().toPoint(),
            t.button_rect("faster").center().toPoint(),
            t.button_rect("start").center().toPoint(),
        ):
            self.click(t, point)
        self.assertEqual(host.presses, 0)

    # ---- live edge ----------------------------------------------------------------------------

    def test_the_bar_shows_at_the_live_edge(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        layout = t._layout()
        self.assertIn("seek", layout)
        self.assertIn("live", layout)  # the LIVE badge, in Go live's place
        self.assertNotIn("golive", layout)
        self.assertAlmostEqual(t.fraction_of(3479.1), 1.0, delta=0.001)  # the knob on live

    def test_the_row_keeps_its_buttons_from_live_to_behind(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        edge = {n: t.button_rect(n) for n in ("play", "back15", "start", "fwd10", "fwd60")}
        t.update_timeline(timeline(), PROGRAMME)  # one ← later: behind live
        for name, rect in edge.items():
            self.assertEqual(t.button_rect(name), rect, name)

    def test_forward_steps_do_nothing_at_the_edge(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        rel = QSignalSpy(t.seekRelativeRequested)
        speed = QSignalSpy(t.speedRequested)
        for name in ("fwd10", "fwd60", "faster", "slower", "speed"):
            self.click(t, t.button_rect(name).center().toPoint())
        self.assertEqual((rel.count(), speed.count()), (0, 0))
        self.click(t, t.button_rect("back15").center().toPoint())  # back acts
        self.assertEqual([rel.at(i)[0] for i in range(rel.count())], [-15_000])

    def test_the_indicator_reads_under_the_bar(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        self.assertTrue(t.texts()[1].startswith("Stay live"), t.texts())
        layout = t._layout()
        self.assertTrue(layout["times"].contains(layout["indicator"]))
        self.assertAlmostEqual(layout["indicator"].right(), layout["times"].right(), delta=0.5)

    def lit(self, t, name):
        """How many pixels of a control's rect are painted near white (the dim ones are not)."""
        image = t.grab().toImage()
        rect = t.button_rect(name).toAlignedRect()
        return sum(
            image.pixelColor(x, y).lightness() > 200
            for x in range(rect.left(), rect.right())
            for y in range(rect.top(), rect.bottom())
        )

    def test_the_steps_forward_and_the_speed_are_dim_at_the_edge_and_live_a_badge(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(timeline(), PROGRAMME)
        names = ("fwd10", "fwd60", "speed", "back15")
        behind = {name: self.lit(t, name) for name in names}
        t.update_timeline(at_edge(), PROGRAMME)
        edge = {name: self.lit(t, name) for name in names}
        for name in ("fwd10", "fwd60", "speed"):
            self.assertGreater(behind[name], 20, name)
            self.assertEqual(edge[name], 0, name)
        self.assertEqual(edge["back15"], behind["back15"])  # ◀15 acts there
        live = t.button_rect("live")
        image = t.grab().toImage()
        fill = image.pixelColor(round(live.left() + live.height() / 3), round(live.center().y()))
        self.assertEqual(fill.name(), PALETTE.live.lower())  # the red badge
        self.assertEqual(t.tooltip_at(live.center()), "")

    def test_the_dim_steps_and_speed_name_no_key_at_the_edge(self):
        # Their keys do nothing there either (as the buttons): the tooltip says what they do.
        t = self.make()
        t.show_timeshift("104", "Nature")
        hints = {"fwd10": ("Forward 10 seconds", "Right"), "slower": ("Slower", "[")}
        hints["faster"] = ("Faster", "]")
        t.update_timeline(timeline(), PROGRAMME)
        for name, (what, key) in hints.items():
            tip = t.tooltip_at(t.button_rect(name).center())
            self.assertEqual(tip, key_hint(what, key), name)  # behind live: with its key
        t.update_timeline(at_edge(), PROGRAMME)
        for name, (what, _key) in hints.items():
            self.assertEqual(t.tooltip_at(t.button_rect(name).center()), what, name)
        self.assertEqual(
            t.tooltip_at(t.button_rect("back15").center()), key_hint("Back 15 seconds", "Left")
        )  # ◀15 acts there

    def test_at_the_live_edge_the_knob_sits_on_the_live_dot_on_a_short_buffer(self):
        # A tune's first seconds: stay-live plays 3 s behind a 20 s buffer. The knob and the
        # played line are on live, not 15% short of it; the bubble reads the moment playing.
        t = self.make()
        t.show_timeshift("104", "Nature")
        short = dict(start=0.0, end=20.0, live_edge=20.0, position=17.0, lag=3.0)
        t.update_timeline(timeline(mode="live", **short), [])
        self.assertAlmostEqual(t._shown_frac(), t.fraction_of(20.0), delta=0.01)
        self.assertEqual(t.bubble_text(), "19:41:57")
        self.assertFalse(t.grab().isNull())
        t.update_timeline(timeline(**short), [])  # behind live: where it plays
        self.assertAlmostEqual(t._shown_frac(), 17.0 / 20.0, delta=0.01)

    def knob(self, t):
        """The knob's centre as drawn, and its ring's radius."""
        seek = t.seek_rect()
        centre = QPointF(seek.x() + seek.width() * t._shown_frac(), seek.center().y())
        return centre, (ui_units(t.width()).px(1.7) + 2 * ui_units(t.width()).px(0.35)) / 2

    def test_at_the_live_edge_a_click_on_the_knob_opens_nothing(self):
        # Nothing is ahead of live: a press let go on the knob (or at or after what plays)
        # asks no seek, so the stream is not opened again; a drag back seeks.
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        to = QSignalSpy(t.seekToRequested)
        centre, radius = self.knob(t)
        for dx in (0.0, -radius * 0.6):  # its centre, and its left part (a moment back)
            self.click(t, QPointF(centre.x() + dx, centre.y()).toPoint())
        self.assertEqual(to.count(), 0)
        seek = t.seek_rect()
        middle = QPoint(round(seek.center().x()), round(seek.center().y()))
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, centre.toPoint())
        QTest.mouseMove(t, middle)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, middle)
        self.assertEqual(to.count(), 1)
        self.assertAlmostEqual(to.at(0)[0], 1740.0, delta=6.0)

    def test_the_texts_under_the_bar_take_no_press(self):
        # The left text and the Stay live indicator only say: a stray press there seeks
        # nowhere (it jumped back tens of minutes). Just above the line the bar still takes it.
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        to = QSignalSpy(t.seekToRequested)
        layout = t._layout()
        times, box = layout["times"], layout["indicator"]
        for point in (box.center(), QPointF(times.left() + 20, times.center().y())):
            QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
            self.assertIsNone(t._drag)
            QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, point.toPoint())
        self.assertEqual(to.count(), 0)
        seek = t.seek_rect()
        above = QPoint(round(seek.x() + seek.width() * 0.3), round(seek.top() - seek.height() / 2))
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, above)
        self.assertIsNotNone(t._drag)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, above)
        self.assertEqual(to.count(), 1)

    def test_a_films_bar_takes_a_press_just_under_it(self):
        # Only the time-shift bar's texts under it are inert: a film's bar takes a press as
        # much again under it as over it, as before.
        t = self.make()
        t.show_vod("Film", "")
        t.update_position(30_000, 120_000)
        seek = t.seek_rect()
        to = QSignalSpy(t.seekRequested)
        under = QPoint(round(seek.center().x()), round(seek.bottom() + seek.height() / 2))
        QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, under)
        self.assertIsNotNone(t._drag)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, under)
        self.assertEqual(to.count(), 1)

    def test_no_timeline_keeps_todays_row(self):
        t = self.make()
        t.show_timeshift("104", "Nature")  # no state from the session yet
        layout = t._layout()
        self.assertNotIn("seek", layout)
        self.assertNotIn("indicator", layout)
        self.assertEqual(t.texts(), ("LIVE", ""))
        xs = [layout[n].x() for n in ("play", "stop", "back15", "live")]
        self.assertEqual(xs, sorted(xs))

    def test_the_first_state_at_the_edge_shows_the_bar(self):
        # Every tune begins so: nothing buffered yet, at live; the bar is there from it on.
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(
            timeline(start=0.0, end=0.0, live_edge=0.0, position=0.0, lag=0.0, mode="live"), []
        )
        layout = t._layout()
        for name in ("seek", "times", "live", "indicator", "start", "fwd10"):
            self.assertIn(name, layout)
        self.assertEqual(t.texts(), ("Buffer from 19:42", "Stay live ● ≈ 0 s behind source"))
        self.assertFalse(t.grab().isNull())

    def test_live_edge_shows_the_indicator_under_the_bar(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(), PROGRAMME)
        self.assertEqual(t.texts(), ("Buffer from 18:44", "Stay live ● ≈ 1 s behind source"))
        layout = t._layout()
        self.assertIn("seek", layout)
        self.assertNotIn("golive", layout)
        self.assertTrue(layout["times"].contains(layout["indicator"]))
        play = QSignalSpy(t.playPauseRequested)
        self.click(t, t.button_rect("play").center().toPoint())
        self.assertEqual(play.count(), 1)

    def test_indicator_shows_catching_up_while_rate_above_one(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(lag=3.2, rate=1.05), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 3 s behind source · catching up 1.05×")
        t.update_timeline(at_edge(lag=2.6, rate=1.0), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 2.5 s behind source")

    def test_the_indicator_shows_the_settled_lag_and_the_nudge_not_its_ramp(self):
        # 2.1: the session's "shown" lag (settled, in half seconds) is what the row reads, and
        # a nudge reads as the rate it ramps to while the rate steps there and back.
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(dict(at_edge(lag=7.3), shown=7.0), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 7 s behind source")
        for rate in (1.01, 1.02, 1.03, 1.02, 1.01):
            t.update_timeline(dict(at_edge(lag=8.6, rate=rate), shown=8.5, nudge=1.03), PROGRAMME)
            self.assertEqual(t.texts()[1], "Stay live ● ≈ 8.5 s behind source · catching up 1.03×")
        t.update_timeline(dict(at_edge(lag=3.1, rate=0.98), shown=3.0, nudge=0.95), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 3 s behind source · adding buffer 0.95×")
        t.update_timeline(dict(at_edge(lag=7.3, rate=1.0), shown=7.5, nudge=1.0), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 7.5 s behind source")

    def test_the_dot_is_green_only_at_normal_speed(self):
        # 2.1: amber whenever stay-live's rate is not 1x, a slower one (0.95x) included.
        t = self.make()
        t.show_timeshift("104", "Nature")
        for rate, nudge, colour in (
            (1.0, 1.0, PALETTE.ok),
            (0.95, 0.95, PALETTE.warn),
            (0.99, 0.95, PALETTE.warn),  # ramping out of a nudge: still amber
            (1.03, 1.03, PALETTE.warn),
            (1.0, 1.0, PALETTE.ok),
        ):
            with self.subTest(rate=rate, nudge=nudge):
                t.update_timeline(dict(at_edge(lag=6.0, rate=rate), nudge=nudge), PROGRAMME)
                colors = self.dot_colors(t)
                self.assertIn(colour.lower(), colors)
                other = PALETTE.warn if colour == PALETTE.ok else PALETTE.ok
                self.assertNotIn(other.lower(), colors)

    def test_auto_shows_the_lag_and_says_when_its_target_was_adjusted(self):
        # 2.0.2: under Auto latency the row shows the measured lag, and "adjusted" once the
        # channel's Auto target moved from where Auto starts it.
        t = self.make()
        t.show_timeshift("104", "Nature")
        auto = {"auto": True, "target": 2.5, "adjusted": False}
        t.update_timeline(dict(at_edge(lag=2.6), **auto), PROGRAMME)
        self.assertEqual(t.texts(), ("Buffer from 18:44", "Stay live ● ≈ 2.5 s behind"))
        auto = {"auto": True, "target": 4.5, "adjusted": True}
        t.update_timeline(dict(at_edge(lag=7.2), **auto), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 7 s behind · adjusted")
        t.update_timeline(dict(at_edge(lag=7.0, rate=1.05), **auto), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 7 s behind · adjusted · catching up 1.05×")
        t.update_timeline(dict(at_edge(lag=4.9), stalled=True, **auto), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● Waiting for the channel…")
        t.update_timeline(dict(at_edge(lag=4.9), stalled=True, reconnecting=True), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● Reconnecting…")
        t.update_timeline(dict(at_edge(lag=2.6), target=2.5), PROGRAMME)  # a fixed latency
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 2.5 s behind source")

    def painted(self, t):
        """The texts painted on `t` (QPainter.drawText into a rect): (rect, text)."""
        drawn: list = []
        original = QPainter.drawText

        def record(painter, *args):
            if isinstance(args[0], QRectF) and isinstance(args[-1], str):
                drawn.append((QRectF(args[0]), args[-1]))
            return original(painter, *args)

        QPainter.drawText = record
        try:
            t.grab()
        finally:
            QPainter.drawText = original
        return drawn

    def test_at_the_edge_the_indicator_wins_over_the_text_at_its_left(self):
        # The owner's ruling: the bar's left text (time · programme) is cut short first, then
        # reads its time alone, then nothing, before the indicator drops anything. Small
        # windows (no chip) with a very long programme's name: the indicator reads whole.
        long_name = Span(
            1680.0, 4080.0, "A Very Long Documentary About the Northern Coastlines at Dawn"
        )
        for state, tail in (
            (at_edge(lag=3.0), "≈ 3 s behind source"),
            (dict(at_edge(lag=3.0), stalled=True, reconnecting=True), "Reconnecting…"),
        ):
            forms = set()
            for width in (540, 480, 360, 300):
                t = self.make()
                t.setGeometry(0, 0, width, width * 9 // 16)
                t.show_timeshift("104", "Nature")
                t.update_timeline(state, PROGRAMME, [long_name])
                with self.subTest(tail=tail, width=width):
                    layout = t._layout()
                    self.assertEqual(t.scales(), ())  # no chip
                    self.assertEqual(t.indicator_text(), f"Stay live ● {tail}")  # whole
                    whole, box = t.texts()[0], layout["indicator"]
                    clock = whole.split(" · ")[0]
                    self.assertTrue(whole.endswith(long_name.title), whole)
                    drawn = self.painted(t)
                    self.assertIn(tail, [text for _r, text in drawn])  # its text, not cut
                    left = [(r, x) for r, x in drawn if x.startswith(clock)]
                    gap = ui_units(width).px(1.5)
                    for rect, text in left:  # never under the indicator
                        self.assertNotEqual(text, whole)
                        self.assertLessEqual(rect.right(), box.left() - gap + 0.5)
                        fm = QFontMetricsF(t._times_font(ui_units(width)))
                        self.assertLessEqual(fm.horizontalAdvance(text), rect.width() + 0.5)
                    shown = left[0][1] if left else ""
                    if shown and shown != clock:  # the programme's name cut short
                        self.assertTrue(shown.startswith(f"{clock} · ") and shown.endswith("…"))
                    forms.add("cut" if shown not in (clock, "") else shown or "nothing")
            self.assertIn("cut", forms, tail)

    def test_a_narrow_transport_shortens_the_auto_text_as_the_others(self):
        # Auto's "adjusted" gives way first, as the other texts: wherever the indicator first
        # reads shorter, it reads without it. Without the chip that is where the whole times
        # row gets too narrow (the text at its left went first); with it, after the chip.
        # Measured with the font in use: the width depends on it.
        busiest = dict(at_edge(lag=4.9, rate=0.95), nudge=0.95, auto=True, target=4.5)
        busiest["adjusted"] = True
        guided = dict(busiest, start=0.0, end=86_400.0, live_edge=86_400.0, position=86_395.1)
        film = Span(81_600.0, 89_700.0, "Wild Coasts")  # three segments in the chip
        for state, spans, chip in ((busiest, [], False), (guided, [film], True)):
            t = self.make()
            t.setGeometry(0, 0, 2400, 1350)  # room for its whole text
            t.show_timeshift("104", "Nature")
            t.update_timeline(state, PROGRAMME, spans)
            whole = t.indicator_text()
            self.assertIn("adjusted", whole)
            for width in range(2400, 148, -4):
                t.setGeometry(0, 0, width, width * 9 // 16)
                if t.indicator_text() != whole:
                    break
            with self.subTest(chip=chip, width=width):
                self.assertEqual(t.indicator_text(), whole.replace(" · adjusted", ""))
                self.assertEqual(bool(t.scales()), chip)
                layout = t._layout()
                box = layout["indicator"]
                self.assertTrue(layout["times"].contains(box))
                if chip:
                    pill = layout["scale:all"].united(layout["scale:programme"])
                    self.assertGreaterEqual(
                        box.left(), pill.right() + ui_units(width).px(1.0) - 0.5
                    )
                else:  # the text at its left went first
                    painted = [x for _r, x in self.painted(t) if x.startswith("Buffer")]
                    self.assertEqual(painted, [])

    def dot_colors(self, t):
        """Colours along the middle of the indicator, as painted."""
        box = t._layout()["indicator"]
        image = t.grab().toImage()
        y = round(box.center().y() * image.devicePixelRatio())
        xs = range(
            round(box.left() * image.devicePixelRatio()),
            round(box.right() * image.devicePixelRatio()),
        )
        return {image.pixelColor(x, y).name() for x in xs}

    def test_a_stall_at_the_edge_reads_waiting_without_the_on_target_dot(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(lag=2.6), PROGRAMME)
        self.assertIn(PALETTE.ok.lower(), self.dot_colors(t))
        t.update_timeline(dict(at_edge(lag=2.6, rate=1.05), stalled=True), PROGRAMME)
        self.assertEqual(t.texts(), ("Buffer from 18:44", "Stay live ● Waiting for the channel…"))
        colors = self.dot_colors(t)
        self.assertNotIn(PALETTE.ok.lower(), colors)
        self.assertIn(PALETTE.warn.lower(), colors)
        t.update_timeline(dict(at_edge(lag=2.6), stalled=False), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 2.5 s behind source")

    def test_the_ai_captions_wait_reads_starting_captions_with_the_amber_dot(self):
        # 2.9: the picture waits once for the captions' distance behind live.
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(dict(at_edge(lag=4.0), captions_wait=True), PROGRAMME)
        self.assertEqual(t.texts(), ("Buffer from 18:44", "Stay live ● Starting captions…"))
        self.assertIn(PALETTE.warn.lower(), self.dot_colors(t))
        t.update_timeline(dict(at_edge(lag=8.0), captions_wait=False), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 8 s behind source")

    def test_a_stall_while_shifted_keeps_the_bar(self):
        t = self.shifted()
        t.update_timeline(timeline(stalled=True), PROGRAMME)
        self.assertEqual(t.texts(), ("Buffer from 18:44", "−00:38 behind live"))

    def test_live_mode_shows_the_edge_row_whatever_the_lag(self):
        # After Go live on a long-GOP source the lag sits above the target while stay-live closes
        # it.
        t = self.shifted()
        t.update_timeline(at_edge(lag=20.0, rate=1.10), PROGRAMME)
        layout = t._layout()
        self.assertIn("live", layout)
        self.assertNotIn("golive", layout)
        self.assertEqual(
            t.texts(), ("Buffer from 18:44", "Stay live ● ≈ 20 s behind source · catching up 1.1×")
        )
        t.update_timeline(at_edge(lag=20.0), PROGRAMME)
        self.assertIn("live", t._layout())
        self.assertNotIn("catching up", t.texts()[1])

    def test_shifted_mode_shows_the_bar_even_when_close_to_live(self):
        t = self.shifted()
        for mode in ("shifted", "catching_up"):
            t.update_timeline(timeline(position=3479.0, lag=1.0, mode=mode), PROGRAMME)
            self.assertIn("seek", t._layout(), mode)
            self.assertIn("golive", t._layout(), mode)

    def test_a_drag_at_the_live_edge_reads_where_it_would_go(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(at_edge(lag=1.0), PROGRAMME)
        layout = t._layout()
        t._drag = 0.5
        t.update_timeline(at_edge(lag=1.0), PROGRAMME)
        self.assertIs(t._layout(), layout)  # nothing moves
        self.assertEqual(t.texts()[1], "−29:00 behind live")
        self.assertFalse(t.grab().isNull())
        t._drag = None
        t.update_timeline(at_edge(lag=1.0), PROGRAMME)
        self.assertEqual(t.texts()[1], "Stay live ● ≈ 1 s behind source")

    def test_non_finite_or_negative_lag_reads_as_zero(self):
        for bad in (float("inf"), float("-inf"), float("nan"), -4.0):
            self.assertEqual(fmt_behind(bad), "−00:00", bad)
        t = self.shifted()
        for bad in (float("inf"), float("nan"), -4.0):
            t.update_timeline(at_edge(lag=bad), PROGRAMME)
            self.assertEqual(t.texts()[1], "Stay live ● ≈ 0 s behind source", bad)
            self.assertFalse(t.grab().isNull())
            t.update_timeline(timeline(lag=bad), PROGRAMME)
            self.assertEqual(t.texts()[1], "−00:00 behind live", bad)
            self.assertFalse(t.grab().isNull())

    def test_tick_labels_elide_and_never_overlap(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        long_title = "19:00 " + "A Very Long Documentary About Coastlines " * 4
        ticks = [
            (960.0, long_title),
            (1000.0, "19:01 Short Break"),  # 40 s later: a few pixels to the right
            (2760.0, "19:30 News"),
        ]
        t.update_timeline(timeline(), ticks)
        marks = t.tick_marks()
        self.assertEqual(len(marks), 3)  # every programme keeps its tick
        (x0, text0, box0), (x1, text1, box1), (x2, text2, box2) = marks
        self.assertLess(x0, x1)
        self.assertTrue(text0.startswith("19:00 A Very") and text0.endswith("…"), text0)
        self.assertLessEqual(box0.width(), round(1280 * 0.25) + 1)
        self.assertIsNone(box1)  # the later of two overlapping labels is dropped
        self.assertEqual(text1, "")
        self.assertEqual(text2, "19:30 News")
        self.assertGreater(box2.x(), box0.right())
        self.assertFalse(t.grab().isNull())

    def test_new_channel_forgets_the_old_timeline(self):
        t = self.shifted()
        t.show_timeshift("104 · Nature One HD", "Coasts at night")
        self.assertEqual(t.texts()[0], "Buffer from 18:44")  # same channel, new programme
        t.show_timeshift("105 · Science", "Stars")
        self.assertEqual(t.texts(), ("LIVE", ""))  # nothing measured yet on this channel
        self.assertNotIn("indicator", t._layout())

    def test_plain_modes_leave_timeshift(self):
        t = self.shifted()
        t.show_live("104", "Nature")
        self.assertEqual(t.texts(), ("LIVE", ""))
        self.assertNotIn("start", t._layout())
        self.assertNotIn("indicator", t._layout())
        t.show_vod("A", "b")
        t.update_position(30_000, 120_000)
        self.assertEqual(t.texts(), ("0:30", "-1:30"))
        self.assertNotIn("golive", t._layout())

    def test_grab_renders_both_states(self):
        t = self.shifted()
        self.assertFalse(t.grab().isNull())
        t.update_timeline(at_edge(), PROGRAMME)
        self.assertFalse(t.grab().isNull())
        t.update_timeline(at_edge(lag=3.2, rate=1.05), PROGRAMME)
        self.assertFalse(t.grab().isNull())
        t.update_timeline(timeline(start=0.0, end=0.0, live_edge=0.0, position=0.0, lag=0.0), [])
        self.assertFalse(t.grab().isNull())  # nothing buffered yet

    # ---- catch-up (2.2) -----------------------------------------------------------------------

    def test_a_bar_into_the_archive_keeps_the_buffers_start_and_dashes_the_archive(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        # The buffer starts at 1740 (18:44 + 29 min); 29 min of archive before it.
        t.update_timeline(timeline(buffer_start=1740.0), PROGRAMME)
        self.assertEqual(t.texts(), ("Buffer from 19:13", "−00:38 behind live"))
        self.assertAlmostEqual(t.archive_fraction(), 0.5)
        self.assertFalse(t.grab().isNull())
        t.update_timeline(timeline(), PROGRAMME)
        self.assertEqual(t.archive_fraction(), 0.0)

    def test_the_archive_playing_reads_from_when_and_its_bubble_names_another_day(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(timeline(archive=True), PROGRAMME)
        self.assertEqual(t.texts(), ("Archive from 18:44", "−00:38 behind live"))
        self.assertEqual(t.archive_fraction(), 1.0)
        self.assertEqual(t.bubble_text(), "19:41:22")
        self.assertIn("golive", t._layout())  # Go live leads back
        two_days = 2 * 86400.0
        t.update_timeline(
            timeline(
                archive=True,
                start=0.0,
                position=100.0,
                lag=two_days,
                end=two_days + 100,
                live_edge=two_days + 100,
            ),
            [],
        )
        self.assertTrue(t.bubble_text().endswith("19:42:00"))
        self.assertGreater(len(t.bubble_text()), len("19:42:00"))  # the day's name before it
        self.assertFalse(t.grab().isNull())


if __name__ == "__main__":
    unittest.main()


# 2.6: a kept buffer of two parts: 30 s kept at 16:42, then 90 s since 19:40 (now 19:42).
W0 = NOW.timestamp() - 3 * 3600
W1 = NOW.timestamp() - 90
PARTED = timeline(
    start=0.0,
    end=120.0,
    live_edge=120.0,
    position=10.0,
    lag=110.0,
    parts=[[0, 0.0, W0], [15, 30.0, W1]],
    behind=NOW.timestamp() - (W0 + 10.0),
)


class GapTests(TimeShiftCase):
    """2.6: the bar shows where nothing was kept, and the real times on either side."""

    def parted(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(PARTED, [])
        return t

    def test_buffer_from_is_the_oldest_parts_time(self):
        self.assertEqual(self.parted().texts()[0], "Buffer from 16:42")

    def test_behind_live_counts_the_time_away(self):
        self.assertEqual(self.parted().texts()[1], "−2:59:50 behind live")

    def test_the_bubble_shows_the_moment_watched(self):
        self.assertEqual(self.parted().bubble_text(), "16:42:10")

    def test_the_gap_has_its_room_on_the_bar(self):
        t = self.parted()
        width = t.seek_rect().width()
        jump = t.fraction_of(30.0) - t.fraction_of(29.999)
        self.assertAlmostEqual(jump * width, GAP_PX, delta=0.5)
        self.assertAlmostEqual(t.fraction_of(0.0), 0.0)
        self.assertAlmostEqual(t.fraction_of(120.0), 1.0)

    def test_a_click_in_the_gap_seeks_to_the_next_part(self):
        t = self.parted()
        to = QSignalSpy(t.seekToRequested)
        r = t.seek_rect()
        x = r.x() + r.width() * t.fraction_of(30.0) - GAP_PX / 2
        self.click(t, QPoint(round(x), round(r.center().y())))
        self.assertEqual(to.count(), 1)
        self.assertEqual(to.at(0)[0], 30.0)

    def test_a_click_either_side_maps_within_its_part(self):
        t = self.parted()
        to = QSignalSpy(t.seekToRequested)
        r = t.seek_rect()
        x = r.x() + r.width() * t.fraction_of(75.0)
        self.click(t, QPoint(round(x), round(r.center().y())))
        self.assertAlmostEqual(to.at(0)[0], 75.0, delta=0.5)

    def test_one_part_is_the_bar_as_before(self):
        t = self.make()
        t.show_timeshift("104", "Nature")
        t.update_timeline(timeline(parts=[[0, 0.0, W0]], behind=12345.0), [])
        self.assertEqual(t.texts(), ("Buffer from 18:44", "−00:38 behind live"))
        self.assertAlmostEqual(t.fraction_of(1740.0), 0.5)
