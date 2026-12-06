from datetime import datetime, timedelta, timezone
import os
import tempfile
from types import SimpleNamespace
import unittest

from services.epg_manager import EpgManager, normalize_programme_stop
from services.epg_time import parse_xmltv_local
from services.epg_view import programmes_for_channel
from services.multikeydict import MultiKeyDict

XMLTV = """<?xml version="1.0" encoding="UTF-8"?>
<tv>
  <channel id="news.test"><display-name>News</display-name></channel>
  <programme channel="news.test" start="20261015233000 +0200" stop="20261015003000 +0200">
    <title>Late News</title>
  </programme>
</tv>
"""


class NormalizeProgrammeStopTests(unittest.TestCase):
    def test_overnight_stop_moves_to_next_day(self):
        self.assertEqual(
            normalize_programme_stop("20261015233000 +0200", "20261015003000 +0200"),
            "20261016003000 +0200",
        )

    def test_regular_programme_is_unchanged(self):
        self.assertEqual(
            normalize_programme_stop("20261015200000 +0200", "20261015210000 +0200"),
            "20261015210000 +0200",
        )

    def test_different_offsets_are_compared_as_instants(self):
        # 23:30 +0200 == 21:30 UTC; 22:15 +0000 is later, so not overnight.
        self.assertEqual(
            normalize_programme_stop("20261015233000 +0200", "20261015221500 +0000"),
            "20261015221500 +0000",
        )

    def test_times_without_timezone(self):
        self.assertEqual(
            normalize_programme_stop("20261015233000", "20261015003000"), "20261016003000"
        )

    def test_unparseable_values_are_returned_unchanged(self):
        self.assertEqual(normalize_programme_stop("garbage", "20261015003000"), "20261015003000")

    def test_a_stop_on_the_calendars_last_day_is_returned_unchanged(self):
        # no next day to move it to (2026-12-06: OverflowError, and the whole guide failed)
        self.assertEqual(
            normalize_programme_stop("99991231230000 +0000", "99991231010000 +0000"),
            "99991231010000 +0000",
        )


class IndexProgrammesTests(unittest.TestCase):
    def test_indexed_programme_carries_corrected_stop(self):
        manager = EpgManager.__new__(EpgManager)
        manager.config_manager = SimpleNamespace(
            xmltv_channel_map=SimpleNamespace(get_keys=lambda key: None)
        )
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "guide.xml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(XMLTV)
            programs = manager._index_programs(path)
        [programme] = programs["news.test"]
        self.assertEqual(programme["@stop"], "20261016003000 +0200")

    def test_a_programme_at_the_calendars_end_leaves_the_others(self):
        manager = EpgManager.__new__(EpgManager)
        manager.config_manager = SimpleNamespace(
            xmltv_channel_map=SimpleNamespace(get_keys=lambda key: None)
        )
        last_day = (
            '  <programme channel="news.test" start="99991231230000 +0000"'
            ' stop="99991231010000 +0000">\n    <title>The End</title>\n  </programme>\n</tv>'
        )
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "guide.xml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(XMLTV.replace("</tv>", last_day))
            programs = manager._index_programs(path)
        stops = [programme["@stop"] for programme in programs["news.test"]]
        self.assertEqual(stops, ["20261016003000 +0200", "99991231010000 +0000"])


class OffsetLessGuideTests(unittest.TestCase):
    """A guide whose times carry no UTC offset ("20261101200000") is read as local
    wall-clock time everywhere: the lookup window as the guide's own view does."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = SimpleNamespace(
            epg_source="URL",
            epg_list_window_hours=24,
            xmltv_channel_map=MultiKeyDict(),
            get_config_dir=lambda: directory.name,
        )
        provider = SimpleNamespace(current_provider={"type": "M3UPLAYLIST", "name": "P"})
        self.manager = EpgManager(self.config, provider)
        self.manager._epg_source = "guide"
        now = datetime.now().replace(microsecond=0)  # local wall-clock time, as the guide
        local = "%Y%m%d%H%M%S"
        guide = MultiKeyDict()
        guide[("ch1",)] = [
            {
                "@start": (now - start).strftime(local),
                "@stop": (now - stop).strftime(local),
                "title": title,
            }
            for title, start, stop in (
                ("Ended", timedelta(hours=3), timedelta(hours=1)),
                ("On now", timedelta(minutes=30), timedelta(minutes=-30)),
                ("Later", timedelta(hours=-23), timedelta(hours=-24)),
                ("Beyond", timedelta(hours=-25), timedelta(hours=-26)),
            )
        ]
        self.manager.epg = guide

    def test_the_lookup_window_reads_them_as_local_time(self):
        with self.assertLogs("services.epg_manager", "INFO") as logs:
            titles = [p["title"] for p in self.manager.get_programs_for_channel(CHANNEL)]
            self.manager.get_programs_for_channel(CHANNEL)  # noted once per guide
        self.assertEqual(titles, ["On now", "Later"])
        self.assertEqual(len([line for line in logs.output if "UTC offset" in line]), 1)

    def test_the_guide_shows_what_is_on_now(self):
        now = datetime.now().astimezone()
        shown = programmes_for_channel(self.manager, CHANNEL, now)
        self.assertEqual([p.title for p in shown][:2], ["On now", "Later"])
        self.assertTrue(shown[0].is_on(now))

    def test_both_forms_parse_alike(self):
        self.assertEqual(
            parse_xmltv_local(" 20261101200000 "), datetime(2026, 11, 1, 20).astimezone()
        )
        self.assertEqual(
            parse_xmltv_local("20261101200000 +0100"),
            datetime(2026, 11, 1, 19, tzinfo=timezone.utc),
        )
        with self.assertRaises(ValueError):
            parse_xmltv_local("soon")


CHANNEL = {"name": "x", "xmltv_id": "ch1"}


class PastWindowTests(unittest.TestCase):
    """The guide moved back over an archive (catch-up) on an XMLTV guide: with the default
    24 h list window, the programmes from the window's start are looked up, not from now
    (before 2.8.12 they were cut at now: a provider's or a URL guide had no past to play)."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = SimpleNamespace(
            epg_source="STB",  # the provider's own guide: an Xtream panel's xmltv.php
            epg_list_window_hours=24,
            xmltv_channel_map=MultiKeyDict(),
            get_config_dir=lambda: directory.name,
        )
        provider = {"type": "XTREAM", "name": "X", "url": "http://panel.test", "username": "u"}
        self.manager = EpgManager(self.config, SimpleNamespace(current_provider=provider))
        self.now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        written = "%Y%m%d%H%M%S +0000"
        guide = MultiKeyDict()
        guide[("ch1",)] = [
            {
                "@start": (self.now - timedelta(hours=h + 1)).strftime(written),
                "@stop": (self.now - timedelta(hours=h)).strftime(written),
                "title": f"{h}h ago",
            }
            for h in range(24, 0, -1)
        ] + [
            {
                "@start": (self.now - timedelta(minutes=10)).strftime(written),
                "@stop": (self.now + timedelta(minutes=50)).strftime(written),
                "title": "On now",
            },
            {
                "@start": (self.now + timedelta(hours=30)).strftime(written),
                "@stop": (self.now + timedelta(hours=31)).strftime(written),
                "title": "Beyond the window",
            },
        ]
        self.manager.epg = guide

    def test_the_guide_moved_back_lists_the_past_from_its_window(self):
        window_start = self.now - timedelta(hours=6)
        found = programmes_for_channel(self.manager, CHANNEL, window_start, 12)
        titles = [p.title for p in found]
        past = ["5h ago", "4h ago", "3h ago", "2h ago", "1h ago"]
        self.assertEqual(titles, [*past, "On now"])

    def test_now_still_starts_at_now_and_the_window_still_ends(self):
        titles = [p.title for p in programmes_for_channel(self.manager, CHANNEL, self.now, 50)]
        self.assertEqual(titles, ["On now"])
        raw = self.manager.get_programs_for_channel(CHANNEL, since=self.now - timedelta(hours=2))
        self.assertEqual([p["title"] for p in raw], ["1h ago", "On now"])


class UnreadableTimeTests(unittest.TestCase):
    """2.12: a programme whose time can't be read is left out of its channel's guide; before,
    one such entry emptied the whole guide (now and next, the banner, catch-up, and the
    airings a series recording is due by). And one written to the minute reads as written."""

    def manager(self, source, kind, guide):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = SimpleNamespace(
            epg_source=source,
            epg_list_window_hours=24,
            xmltv_channel_map=MultiKeyDict(),
            get_config_dir=lambda: directory.name,
        )
        provider = {"type": kind, "name": "P", "url": "http://panel.test", "username": "u"}
        manager = EpgManager(config, SimpleNamespace(current_provider=provider))
        manager.epg = guide
        return manager

    def xmltv_titles(self, at, start):
        """The guide's titles with programme `at`'s start written as `start`."""
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        written = "%Y%m%d%H%M%S +0000"
        entries = [
            {
                "@start": (now + timedelta(hours=h)).strftime(written),
                "@stop": (now + timedelta(hours=h + 1)).strftime(written),
                "title": f"P{h}",
            }
            for h in range(4)
        ]
        entries[at] = dict(entries[at], **{"@start": start})
        guide = MultiKeyDict()
        guide[("ch1",)] = entries
        found = programmes_for_channel(self.manager("URL", "M3UPLAYLIST", guide), CHANNEL, now)
        return [p.title for p in found]

    def test_an_xmltv_time_it_cant_read_leaves_that_programme_out(self):
        self.assertEqual(self.xmltv_titles(2, "2026-11-20T10:30:00Z"), ["P0", "P1", "P3"])
        self.assertEqual(self.xmltv_titles(0, "garbage"), ["P1", "P2", "P3"])
        self.assertEqual(self.xmltv_titles(3, "garbage"), ["P0", "P1", "P2"])
        self.assertEqual(self.xmltv_titles(0, "2026-11-20 10:30:00"), ["P1", "P2", "P3"])

    def test_a_portal_time_it_cant_read_leaves_that_programme_out(self):
        now = datetime.now().astimezone().replace(second=0, microsecond=0)
        written = "%Y-%m-%d %H:%M:%S"
        entries = [
            {
                "time": (now + timedelta(hours=h)).strftime(written),
                "time_to": (now + timedelta(hours=h + 1)).strftime(written),
                "name": f"S{h}",
            }
            for h in range(3)
        ]
        broken = {"time": "0000-00-00 00:00:00", "time_to": "0000-00-00 00:00:00", "name": "X"}
        guide = MultiKeyDict()
        guide[("7",)] = [entries[2], broken, entries[0], {"name": "No time"}, entries[1]]
        manager = self.manager("STB", "STB", guide)
        found = programmes_for_channel(manager, {"id": "7"}, now)
        self.assertEqual([p.title for p in found], ["S0", "S1", "S2"])

    def test_a_guide_written_to_the_minute_shows_its_minutes(self):  # 2.12
        # "…2030 +0000" (the XMLTV DTD allows it) showed as 20:03: 27 minutes early.
        now = datetime.now(timezone.utc)
        start = (now - timedelta(hours=1)).replace(minute=30, second=0, microsecond=0)
        written = "%Y%m%d%H%M +0000"
        guide = MultiKeyDict()
        guide[("ch1",)] = [
            {
                "@start": start.strftime(written),
                "@stop": (start + timedelta(hours=2)).strftime(written),
                "title": "On now",
            }
        ]
        manager = self.manager("URL", "M3UPLAYLIST", guide)
        [shown] = programmes_for_channel(manager, CHANNEL, now)
        self.assertEqual((shown.start, shown.stop), (start, start + timedelta(hours=2)))


if __name__ == "__main__":
    unittest.main()
