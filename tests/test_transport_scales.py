"""The seek bar's scales on the player controls: the programme, the last 3 hours or all of it,
picked on the chip after the speed chip or with Z."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from test_transport_timeshift import NOW, timeline

from ui.overlays.seek_scale import Scale, Span
from ui.overlays.transport import Transport

DAY = 86_400.0  # a channel's 24 h server window, its live edge at DAY (19:42)
BEHIND = DAY - 3_600.0  # an hour behind live (18:42)
FILM = Span(DAY - 4_800.0, DAY + 3_300.0, "The Long Harbour")  # 18:22 to 20:37
ALL_THREE = (Scale.PROGRAMME, Scale.HOURS, Scale.ALL)


def day(**changes):
    state = timeline(
        start=0.0, end=DAY, live_edge=DAY, position=BEHIND, lag=3_600.0, window_start=0.0
    )
    state.update(changes)
    return state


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

    def test_narrow_bar_has_no_chip_and_z_does_nothing(self):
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

    def test_a_short_timeline_has_no_chip(self):
        t = self.make()
        t.show_timeshift("Harbour TV", "")
        t.update_timeline(timeline(), [], [FILM])  # 58 min: All alone
        self.assertEqual(t.scales(), ())
        self.assertIs(t.scale(), Scale.ALL)
        self.assertFalse(t.step_scale())


if __name__ == "__main__":
    unittest.main()
