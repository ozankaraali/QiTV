"""Scheduled recordings (2.8): what is to be recorded, when each is due, and what became of it."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services import recording_schedule as rs
from services.epg_view import Programme
from services.provider_ids import id_is_place
from tests.test_parental import AFTER, BEFORE, playlist

T0 = datetime(2026, 10, 26, 20, 0, tzinfo=timezone.utc)
CHANNEL = {
    "id": "7",
    "name": "News One",
    "cmd": "http://panel.test/live/u/p/7.ts",
    "_provider": "P",
}


def local(day, hour, minute=0, second=0):
    """A moment of this computer's clock (timers keep its times), in Unix seconds."""
    return datetime(2026, 10, day, hour, minute, second).astimezone().timestamp()


def at(when):
    """`when` (local Unix seconds) as a clock that returns it."""
    return lambda: when


def programme(title, start_min, length_min=30):
    start = T0 + timedelta(minutes=start_min)
    return Programme(title, start, start + timedelta(minutes=length_min), "", None)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="qitv-schedule-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.schedule = rs.Schedule(
            str(self.folder / rs.FILE_NAME), write=rs.write_now, clock=lambda: T0.timestamp()
        )

    def test_a_programme_is_recorded_from_a_minute_before_to_three_after(self):
        item = self.schedule.add_once(CHANNEL, programme("The News", 30))
        start, stop = rs.window(item)
        self.assertEqual(start, (T0 + timedelta(minutes=29)).timestamp())
        self.assertEqual(stop, (T0 + timedelta(minutes=63)).timestamp())
        self.assertEqual(item["provider"], "P")
        self.assertEqual(item["channel"]["name"], "News One")

    def test_it_is_due_in_its_window_only(self):
        self.schedule.add_once(CHANNEL, programme("The News", 30))
        guide = lambda channel, since: []  # noqa: E731
        self.assertEqual(self.schedule.due((T0 + timedelta(minutes=28)).timestamp(), guide), [])
        (job,) = self.schedule.due((T0 + timedelta(minutes=29)).timestamp(), guide)
        self.assertEqual(job.title, "The News")
        self.assertEqual(self.schedule.due((T0 + timedelta(minutes=64)).timestamp(), guide), [])

    def test_a_started_job_is_not_due_again(self):
        self.schedule.add_once(CHANNEL, programme("The News", 30))
        now = (T0 + timedelta(minutes=30)).timestamp()
        (job,) = self.schedule.due(now, lambda c, s: [])
        self.schedule.started(job)
        self.assertEqual(self.schedule.due(now, lambda c, s: []), [])

    def test_a_series_records_every_airing_of_its_title_on_its_channel(self):
        self.schedule.add_series(CHANNEL, "The News")
        airings = [programme("The News", 30), programme("Weather", 60), programme("the news", 120)]
        guide = lambda channel, since: airings  # noqa: E731
        (first,) = self.schedule.due((T0 + timedelta(minutes=30)).timestamp(), guide)
        self.assertEqual((first.title, first.start), ("The News", airings[0].start.timestamp()))
        self.schedule.started(first)
        self.assertEqual(self.schedule.due((T0 + timedelta(minutes=31)).timestamp(), guide), [])
        (second,) = self.schedule.due((T0 + timedelta(minutes=121)).timestamp(), guide)
        self.assertEqual(second.start, airings[2].start.timestamp())

    def test_a_skipped_series_airing_is_not_due_and_the_series_stays(self):  # 2.9.7
        item = self.schedule.add_series(CHANNEL, "The News")
        airings = [programme("The News", 30), programme("The News", 120)]
        guide = lambda channel, since: airings  # noqa: E731
        self.schedule.skip(item["id"], airings[0].start.timestamp())
        self.assertTrue(self.schedule.is_skipped(item["id"], airings[0].start.timestamp()))
        self.assertEqual(self.schedule.due((T0 + timedelta(minutes=30)).timestamp(), guide), [])
        self.assertFalse(self.schedule.is_scheduled(CHANNEL, airings[0]))
        self.assertTrue(self.schedule.is_scheduled(CHANNEL, airings[1]))
        (later,) = self.schedule.due((T0 + timedelta(minutes=121)).timestamp(), guide)
        self.assertEqual(later.start, airings[1].start.timestamp())
        self.assertEqual([i["id"] for i in self.schedule.items()], [item["id"]])
        self.schedule.unskip(item["id"], airings[0].start.timestamp())
        self.assertTrue(self.schedule.is_scheduled(CHANNEL, airings[0]))

    def test_skip_is_kept_in_the_file_an_older_build_reads(self):  # 2.9.7
        item = self.schedule.add_series(CHANNEL, "The News")
        start = programme("The News", 30).start.timestamp()
        self.schedule.skip(item["id"], start)
        data = json.loads((self.folder / rs.FILE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertIn(f"{item['id']}@{int(start)}", data["done"])
        again = rs.Schedule(str(self.folder / rs.FILE_NAME), write=rs.write_now)
        self.assertTrue(again.is_skipped(item["id"], start))

    def test_skipping_an_airing_under_way_does_not_unstart_it(self):  # 2.9.7
        item = self.schedule.add_series(CHANNEL, "The News")
        airing = programme("The News", 30)
        guide = lambda channel, since: [airing]  # noqa: E731
        (job,) = self.schedule.due((T0 + timedelta(minutes=30)).timestamp(), guide)
        self.schedule.started(job)
        self.schedule.skip(item["id"], airing.start.timestamp())
        self.schedule.unskip(item["id"], airing.start.timestamp())  # never undoes a start
        self.assertEqual(self.schedule.due((T0 + timedelta(minutes=31)).timestamp(), guide), [])

    def test_a_series_is_found_among_short_programmes(self):  # 2.8 review M6
        # Five-minute programmes all day: the guide lists 48 at a time from the moment asked;
        # asked six hours back, the airing now was never among them.
        self.schedule.add_series(CHANNEL, "Bulletin")
        day = [programme("Filler", k * 5, 5) for k in range(-12 * 12, 12 * 12)]
        day[12 * 12] = programme("Bulletin", 0, 5)  # at T0

        def guide(channel, since):
            return [p for p in day if p.stop.timestamp() > since][:48]

        (job,) = self.schedule.due(T0.timestamp() + 30, guide)
        self.assertEqual(job.title, "Bulletin")

    def test_a_once_recording_leaves_the_list_when_it_ended_and_its_outcome_stays(self):
        item = self.schedule.add_once(CHANNEL, programme("The News", 30))
        (job,) = self.schedule.due((T0 + timedelta(minutes=30)).timestamp(), lambda c, s: [])
        self.schedule.started(job)
        self.schedule.finished(job, rs.RECORDED, path="/rec/News One 2026-10-26 20.29.ts")
        self.assertEqual(self.schedule.items(), [])
        (outcome,) = self.schedule.outcomes()
        self.assertEqual((outcome["state"], outcome["title"]), (rs.RECORDED, "The News"))
        self.assertEqual(self.schedule.title_of("/rec/News One 2026-10-26 20.29.ts"), "The News")
        self.assertNotIn(item["id"], [i["id"] for i in self.schedule.items()])

    def test_what_was_missed_while_qitv_was_closed_is_noted_once(self):
        self.schedule.add_once(CHANNEL, programme("The News", 30))
        missed = self.schedule.missed_before((T0 + timedelta(hours=3)).timestamp())
        self.assertEqual([m["title"] for m in missed], ["The News"])
        self.assertEqual(self.schedule.items(), [])
        self.assertEqual(self.schedule.outcomes()[0]["state"], rs.MISSED)
        self.assertEqual(self.schedule.missed_before((T0 + timedelta(hours=4)).timestamp()), [])

    def test_one_recorded_in_part_before_quitting_is_not_missed(self):  # audit: quit mid-way
        self.schedule.add_once(CHANNEL, programme("Film", 30, 60))
        (job,) = self.schedule.due((T0 + timedelta(minutes=40)).timestamp(), lambda c, s: [])
        self.schedule.started(job)
        # QiTV closes while it records (RecordingScheduler.shutdown): its file is noted, and
        # the rest may follow should QiTV open again while it airs.
        self.schedule.noted(job, rs.RECORDED, path="/rec/film.ts")
        self.schedule.unstarted(job)
        reopened = rs.Schedule(
            str(self.folder / rs.FILE_NAME), write=rs.write_now, clock=lambda: T0.timestamp()
        )
        self.assertEqual(reopened.missed_before((T0 + timedelta(days=1)).timestamp()), [])
        self.assertEqual(reopened.items(), [])  # its time is over: off the schedule
        states = [(o["state"], o.get("path", "")) for o in reopened.outcomes()]
        self.assertEqual(states, [(rs.RECORDED, "/rec/film.ts")])

    def test_one_slept_through_while_qitv_ran_says_so(self):
        self.schedule.add_once(CHANNEL, programme("The News", 30))
        self.schedule.add_once(dict(CHANNEL, id="8"), programme("Quiz", 30))
        due = self.schedule.due((T0 + timedelta(minutes=31)).timestamp(), lambda c, s: [])
        busy = [job.key for job in due if job.title == "Quiz"]  # the scheduler still on it
        later = (T0 + timedelta(minutes=70)).timestamp()
        missed = self.schedule.missed_before(later, why="asleep", busy=busy)
        self.assertEqual([m["title"] for m in missed], ["The News"])
        self.assertEqual(self.schedule.outcomes()[0]["why"], "asleep")
        self.assertEqual([i["title"] for i in self.schedule.items()], ["Quiz"])  # still handled

    def test_the_schedule_is_kept_on_disk_and_read_back(self):
        self.schedule.add_once(CHANNEL, programme("The News", 30))
        self.schedule.add_series(CHANNEL, "Weather")
        again = rs.Schedule(str(self.folder / rs.FILE_NAME), write=rs.write_now)
        self.assertEqual([i["title"] for i in again.items()], ["The News", "Weather"])

    def test_a_file_of_another_version_or_broken_reads_as_empty(self):
        path = self.folder / rs.FILE_NAME
        path.write_text('{"version": 99, "items": [{"title": "x"}]}')
        self.assertEqual(rs.Schedule(str(path), write=rs.write_now).items(), [])
        path.write_text("not json")
        self.assertEqual(rs.Schedule(str(path), write=rs.write_now).items(), [])

    def test_saves_land_in_order_the_newest_last(self):  # 2.8 review M2
        written = []
        slow = [0.2]  # the first write takes longest

        def write_now(path, data):
            time.sleep(slow.pop() if slow else 0)
            written.append(len(data["items"]))

        with mock.patch.object(rs, "write_now", write_now):
            schedule = rs.Schedule(
                str(self.folder / "other.json"),
                write=rs.write_later,
                clock=lambda: T0.timestamp(),  # the shows have not ended, whatever today is
            )
            for minutes in range(5):
                schedule.add_once(CHANNEL, programme(f"Show {minutes}", 60 * minutes))
            rs.flush_writes(5)
        self.assertEqual(written[-1], 5)

    def test_a_save_as_the_writer_ends_is_still_written(self):  # 2.12
        # The writer found nothing left, let the lock go, and only then said it had ended: a
        # save in that moment saw it still running, started none, and was never written (a
        # timer, a cancel or an outcome lost when QiTV quit next).
        rs.flush_writes(5)
        path = str(self.folder / "moment.json")
        state = {"wrote": False, "done": False}
        landed = threading.Event()
        write_now = rs.write_now

        def wrote(target, data):
            write_now(target, data)
            state["wrote"] = True

        class Moment(threading.Condition):
            """A save lands just after the writer let the lock go with nothing left."""

            def __exit__(self, *exc):
                result = super().__exit__(*exc)
                if (
                    threading.current_thread().name == "schedule-save"
                    and state["wrote"]
                    and not state["done"]
                    and not rs._pending
                ):
                    state["done"] = True
                    save = threading.Thread(
                        target=rs.write_later, args=(path, {"items": ["SECOND"]})
                    )
                    save.start()
                    save.join()
                    landed.set()
                return result

        self.addCleanup(rs._pending.clear)
        with mock.patch.object(rs, "write_now", wrote), mock.patch.object(rs, "_writing", Moment()):
            rs.write_later(path, {"items": ["FIRST"]})
            self.assertTrue(landed.wait(5))
            rs.flush_writes(5)
        self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8")), {"items": ["SECOND"]})
        self.assertEqual(rs._pending, {})

    def test_a_programme_that_ended_is_not_scheduled(self):  # 2.8 review M7
        ended = programme("Old News", -60)  # an hour before T0, half an hour long
        self.assertIsNone(self.schedule.add_once(CHANNEL, ended))
        self.assertEqual(self.schedule.items(), [])

    def test_the_file_keeps_no_xtream_account(self):  # 2.8 review M15
        account = {"username": "u", "password": "p"}
        self.schedule.add_once(CHANNEL, programme("The News", 30), account=account)
        self.schedule.add_series(CHANNEL, "Weather", account=account)
        text = (self.folder / rs.FILE_NAME).read_text()
        self.assertNotIn("/u/p/", text)
        for item in rs.Schedule(str(self.folder / rs.FILE_NAME)).items():
            self.assertEqual(rs.with_account(item["channel"], account)["cmd"], CHANNEL["cmd"])
        # a new password since: the address uses the one the provider has now
        changed = rs.with_account(item["channel"], {"username": "u", "password": "q"})
        self.assertEqual(changed["cmd"], "http://panel.test/live/u/q/7.ts")

    def test_hand_edited_items_of_a_wrong_shape_are_left_out(self):  # 2.8 review M8
        path = self.folder / rs.FILE_NAME
        good = {
            "id": "a1",
            "kind": "once",
            "channel": CHANNEL,
            "title": "T",
            "start": 1.0,
            "stop": 2.0,
        }
        bad = [
            {"id": "b1", "kind": "once", "channel": CHANNEL, "title": "T", "start": "x"},
            {"id": "b2", "kind": "series", "channel": "not a channel", "title": "T"},
            {"id": "b3", "kind": "sometimes", "channel": CHANNEL, "title": "T"},
            {"kind": "series", "channel": CHANNEL, "title": "T"},
        ]
        import json

        path.write_text(json.dumps({"version": 1, "items": [good, *bad], "done": 5, "outcomes": 3}))
        schedule = rs.Schedule(str(path))
        self.assertEqual([i["id"] for i in schedule.items()], ["a1"])
        self.assertEqual(schedule.outcomes(), [])

    def test_a_longer_slot_at_the_same_start_extends_the_one_scheduled(self):  # review 2
        # "Record at a time" opened on a programme, its end made later: one recording, to the
        # later end (a shorter one asked again leaves it as long).
        news = programme("The News", 30)
        first = self.schedule.add_once(CHANNEL, news)
        longer = Programme("20:30–22:00", news.start, news.stop + timedelta(minutes=60))
        again = self.schedule.add_once(CHANNEL, longer)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(again["stop"], longer.stop.timestamp())
        self.schedule.add_once(CHANNEL, news)
        (kept,) = self.schedule.items()
        self.assertEqual(kept["stop"], longer.stop.timestamp())

    def test_cancelling_removes_it(self):
        item = self.schedule.add_once(CHANNEL, programme("The News", 30))
        self.schedule.cancel(item["id"])
        self.assertEqual(self.schedule.items(), [])

    def test_a_programme_is_known_as_scheduled(self):
        news = programme("The News", 30)
        self.schedule.add_once(CHANNEL, news)
        self.assertTrue(self.schedule.is_scheduled(CHANNEL, news))
        self.assertFalse(self.schedule.is_scheduled(CHANNEL, programme("Weather", 60)))
        self.schedule.add_series(CHANNEL, "Weather")
        self.assertTrue(self.schedule.is_scheduled(CHANNEL, programme("weather", 600)))


class TimerTests(unittest.TestCase):  # 2.8 (owner): a time on chosen days, no guide needed
    # 2026-10-26 is a Monday (weekday 0).
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="qitv-timers-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = str(self.folder / rs.FILE_NAME)
        self.schedule = rs.Schedule(self.path, write=rs.write_now, clock=at(local(26, 12)))

    def due(self, when):
        return self.schedule.due(when, lambda channel, since: [])  # no guide at all

    def test_a_timer_records_its_time_on_its_days(self):
        self.schedule.add_timer(CHANNEL, begin=21 * 60, minutes=90, days=[0, 2])  # Mon, Wed
        (job,) = self.due(local(26, 21, 30))
        self.assertEqual((job.start, job.stop), (local(26, 21), local(26, 22, 30)))
        self.assertEqual(job.title, "21:00–22:30")  # no name: its time
        self.assertEqual(job.channel["name"], "News One")
        self.assertEqual(self.due(local(27, 21, 30)), [])  # Tuesday
        (wednesday,) = self.due(local(28, 21, 0))
        self.assertEqual(wednesday.start, local(28, 21))
        self.assertEqual(self.due(local(28, 20, 50)), [])  # not yet (a minute early only)

    def test_a_timer_past_midnight_is_its_first_day_s(self):
        self.schedule.add_timer(CHANNEL, begin=23 * 60 + 30, minutes=90, days=[0])
        (job,) = self.due(local(27, 0, 30))  # Tuesday night, the Monday slot
        self.assertEqual((job.start, job.stop), (local(26, 23, 30), local(27, 1)))

    def test_a_skipped_timer_day_is_not_due_and_the_next_one_is(self):  # 2.9.7
        item = self.schedule.add_timer(CHANNEL, begin=21 * 60, minutes=90, days=[0, 2])
        self.schedule.skip(item["id"], local(26, 21))
        self.assertEqual(self.due(local(26, 21, 30)), [])  # Monday's skipped
        (wednesday,) = self.due(local(28, 21, 0))
        self.assertEqual(wednesday.start, local(28, 21))

    def test_a_timer_stays_after_it_records_and_records_each_time_once(self):
        item = self.schedule.add_timer(
            CHANNEL, begin=21 * 60, minutes=60, days=range(7), title="Late film"
        )
        (job,) = self.due(local(26, 21, 5))
        self.assertEqual(job.title, "Late film")
        self.schedule.started(job)
        self.assertEqual(self.due(local(26, 21, 6)), [])
        self.schedule.finished(job, rs.RECORDED, path="/r/a.ts")
        self.assertEqual([i["id"] for i in self.schedule.items()], [item["id"]])
        (tomorrow,) = self.due(local(27, 21, 5))
        self.assertEqual(tomorrow.start, local(27, 21))

    def test_the_same_timer_twice_is_one(self):
        first = self.schedule.add_timer(CHANNEL, begin=60, minutes=30, days=[4, 1])
        again = self.schedule.add_timer(CHANNEL, begin=60, minutes=30, days=[1, 4, 4])
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(first["days"], [1, 4])

    def test_a_timer_is_kept_in_the_file_and_a_wrong_one_left_out(self):
        self.schedule.add_timer(CHANNEL, begin=21 * 60, minutes=90, days=[0])
        good = rs.Schedule(self.path).items()
        self.assertEqual(
            [(i["kind"], i["begin"], i["minutes"], i["days"]) for i in good],
            [("timer", 1260, 90, [0])],
        )
        import json

        base = {"kind": "timer", "channel": CHANNEL, "title": "", "begin": 60, "minutes": 30}
        bad = [
            dict(base, id="b1", days=[]),
            dict(base, id="b2", days=[7]),
            dict(base, id="b3", days=[0], begin=24 * 60),
            dict(base, id="b4", days=[0], minutes=0),
            dict(base, id="b5", days=[0], minutes=24 * 60 + 1),
            dict(base, id="b6", days=[True]),
            dict(base, id="b7", days="0"),
        ]
        data = json.loads(Path(self.path).read_text())
        data["items"] += bad
        Path(self.path).write_text(json.dumps(data))
        self.assertEqual(len(rs.Schedule(self.path).items()), 1)

    def test_a_timer_is_never_noted_missed(self):
        # QiTV was closed through Monday's slot: the next one records as usual.
        self.schedule.add_timer(CHANNEL, begin=21 * 60, minutes=60, days=[0])
        self.assertEqual(self.schedule.missed_before(local(27, 9)), [])
        self.assertEqual(len(self.schedule.items()), 1)

    def test_a_midnight_slot_starts_a_minute_early(self):  # review 6
        self.schedule.add_timer(CHANNEL, begin=0, minutes=60, days=[1])  # Tuesday 00:00
        (job,) = self.due(local(26, 23, 59, 30))  # Monday night
        self.assertEqual(job.start, local(27, 0))

    def test_a_timer_ends_at_its_clock_time_across_a_clock_change(self):  # review 5
        # The clocks go back an hour on 2026-10-25 (a Sunday) at 03:00 in Berlin: 01:00–04:00
        # is four hours that night, and ends at 04:00 by the clock.
        try:
            berlin = ZoneInfo("Europe/Berlin")
        except ZoneInfoNotFoundError:
            self.skipTest("no time zone database")
        schedule = rs.Schedule(
            str(self.folder / "berlin.json"), write=rs.write_now, clock=at(0), zone=berlin
        )
        schedule.add_timer(CHANNEL, begin=60, minutes=180, days=[6])
        now = datetime(2026, 10, 25, 1, 30, tzinfo=berlin).timestamp()
        (job,) = schedule.due(now, lambda channel, since: [])
        self.assertEqual(job.stop - job.start, 4 * 3600)
        self.assertEqual(datetime.fromtimestamp(job.stop, berlin).hour, 4)

    def test_the_time_of_a_slot(self):
        self.assertEqual(rs.slot_text(21 * 60, 90), "21:00–22:30")
        self.assertEqual(rs.slot_text(23 * 60 + 30, 90), "23:30–01:00")
        self.assertEqual(rs.slot_text(5, 24 * 60), "00:05–00:05")


class EditTests(unittest.TestCase):  # 2.9.7: the Recordings page's Edit… and Dismiss
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="qitv-edits-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = str(self.folder / rs.FILE_NAME)
        self.schedule = rs.Schedule(self.path, write=rs.write_now, clock=at(local(26, 12)))

    def test_a_once_recording_moves_and_keeps_its_id_and_channel(self):
        item = self.schedule.add_once(
            CHANNEL,
            Programme(
                "Film",
                datetime.fromtimestamp(local(26, 20)).astimezone(),
                datetime.fromtimestamp(local(26, 22)).astimezone(),
                "",
                None,
            ),
        )
        edited = self.schedule.edit(
            item["id"], title="Late film", start=local(26, 21), stop=local(26, 23)
        )
        self.assertEqual(edited["id"], item["id"])
        self.assertEqual(edited["channel"], item["channel"])
        self.assertEqual((edited["title"], edited["start"]), ("Late film", local(26, 21)))
        reread = rs.Schedule(self.path, write=rs.write_now, clock=at(local(26, 12)))
        self.assertEqual(reread.item(item["id"])["stop"], local(26, 23))

    def test_a_once_recording_becomes_a_timer_and_back(self):
        item = self.schedule.add_timer(CHANNEL, begin=21 * 60, minutes=60, days=[0])
        edited = self.schedule.edit(item["id"], title="", begin=20 * 60, minutes=30, days=[4, 0])
        self.assertEqual(
            (edited["kind"], edited["days"], edited["begin"]), (rs.TIMER, [0, 4], 1200)
        )
        once = self.schedule.edit(item["id"], title="Once", start=local(27, 9), stop=local(27, 10))
        self.assertEqual(once["kind"], rs.ONCE)
        self.assertNotIn("days", once)
        self.assertEqual(len(self.schedule.items()), 1)

    def test_an_edit_into_the_past_or_of_a_series_changes_nothing(self):
        item = self.schedule.add_timer(CHANNEL, begin=21 * 60, minutes=60, days=[0])
        self.assertIsNone(
            self.schedule.edit(item["id"], title="", start=local(26, 9), stop=local(26, 10))
        )
        self.assertEqual(self.schedule.item(item["id"])["kind"], rs.TIMER)
        series = self.schedule.add_series(CHANNEL, "News")
        self.assertIsNone(self.schedule.edit(series["id"], title="x", begin=0, minutes=5, days=[1]))
        self.assertIsNone(self.schedule.edit("gone", title="x", begin=0, minutes=5, days=[1]))

    def test_a_problem_dismissed_is_kept_marked_and_an_older_build_reads_the_file(self):
        job = rs.Job("a", "News", CHANNEL, "P", local(26, 9), local(26, 10))
        self.schedule.finished(job, rs.MISSED, why="closed")
        self.schedule.finished(job, rs.FAILED, why="link")
        first, second = self.schedule.outcomes()
        self.schedule.dismiss(first["at"])
        self.assertEqual([bool(o.get("seen")) for o in self.schedule.outcomes()], [True, False])
        self.schedule.dismiss_all()
        reread = rs.Schedule(self.path, write=rs.write_now, clock=at(local(26, 12)))
        self.assertTrue(all(o.get("seen") for o in reread.outcomes()))
        self.assertEqual(len(reread.outcomes()), 2)  # kept: the Library names files by them


class PlaylistChannelTests(unittest.TestCase):
    """A playlist's channel has its place in the list for an id: the schedule tells it by its
    address, so it stays the scheduled one when the provider adds a line above it."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="qitv-schedule-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = str(self.folder / rs.FILE_NAME)
        self.schedule = rs.Schedule(self.path, write=rs.write_now, clock=lambda: T0.timestamp())
        self.before, self.after = playlist(*BEFORE), playlist(*AFTER)

    def test_a_channel_is_itself_in_its_list_read_again(self):
        self.assertTrue(rs.same_channel(self.before["charlie"], self.after["charlie"]))

    def test_it_is_not_the_channel_that_took_its_place(self):
        self.assertFalse(rs.same_channel(self.before["charlie"], self.after["bravo"]))

    def test_its_programme_is_still_the_scheduled_one(self):
        self.schedule.add_once(self.before["charlie"], programme("Film", 30))
        self.assertTrue(self.schedule.is_scheduled(self.after["charlie"], programme("Film", 30)))

    def test_the_channel_at_its_old_place_has_nothing_scheduled(self):
        self.schedule.add_once(self.before["charlie"], programme("Film", 30))
        self.assertFalse(self.schedule.is_scheduled(self.after["bravo"], programme("Film", 30)))

    def test_two_kept_before_and_after_the_change_are_two_channels(self):
        first = self.schedule.add_once(self.before["charlie"], programme("Film", 30))
        second = self.schedule.add_once(self.after["bravo"], programme("Quiz", 60))
        self.assertFalse(rs.same_channel(first["channel"], second["channel"]))

    def test_one_kept_before_and_after_the_change_is_one_channel(self):
        first = self.schedule.add_once(self.before["charlie"], programme("Film", 30))
        second = self.schedule.add_once(self.after["charlie"], programme("Quiz", 60))
        self.assertTrue(rs.same_channel(first["channel"], second["channel"]))

    def test_a_series_on_the_channel_at_its_old_place_is_a_rule_of_its_own(self):
        first = self.schedule.add_series(self.before["charlie"], "Show")
        second = self.schedule.add_series(self.after["bravo"], "Show")
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["channel"]["name"], "bravo")

    def test_its_series_asked_again_after_the_change_is_the_one_kept(self):
        first = self.schedule.add_series(self.before["charlie"], "Show")
        again = self.schedule.add_series(self.after["charlie"], "Show")
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(len(self.schedule.items()), 1)

    def test_a_timer_on_the_channel_at_its_old_place_is_a_timer_of_its_own(self):
        first = self.schedule.add_timer(self.before["charlie"], begin=60, minutes=30, days=[1])
        second = self.schedule.add_timer(self.after["bravo"], begin=60, minutes=30, days=[1])
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["channel"]["name"], "bravo")

    def test_its_timer_asked_again_after_the_change_is_the_one_kept(self):
        first = self.schedule.add_timer(self.before["charlie"], begin=60, minutes=30, days=[1])
        again = self.schedule.add_timer(self.after["charlie"], begin=60, minutes=30, days=[1])
        self.assertEqual(again["id"], first["id"])

    def test_new_links_at_its_place_under_its_name_are_the_same_channel(self):
        # A new account in every link of the playlist: the list itself is as it was.
        moved = playlist(*BEFORE, host="other.test")
        self.assertTrue(rs.same_channel(self.before["charlie"], moved["charlie"]))

    def test_new_links_at_its_place_under_another_name_are_another_channel(self):
        moved = playlist(*AFTER, host="other.test")
        self.assertFalse(rs.same_channel(self.before["charlie"], moved["bravo"]))

    def test_the_kept_copy_says_its_id_is_a_place_as_the_lists_channel_does(self):
        self.schedule.add_once(self.before["charlie"], programme("Film", 30))
        reread = rs.Schedule(self.path, write=rs.write_now, clock=lambda: T0.timestamp())
        (item,) = reread.items()
        self.assertTrue(id_is_place(item["channel"]))

    def test_a_kept_address_without_its_account_is_the_lists(self):
        address = "http://list.test/u/p/charlie.ts"
        item = self.schedule.add_once(
            dict(self.before["charlie"], cmd=address),
            programme("Film", 30),
            account={"username": "u", "password": "p"},
        )
        kept, listed = item["channel"], dict(self.after["charlie"], cmd=address)
        self.assertIn("{username}", kept["cmd"])
        self.assertTrue(rs.same_channel(kept, listed))
        self.assertTrue(rs.same_channel(listed, kept))

    def test_an_apis_channel_with_a_new_address_is_the_same_by_its_id(self):
        # Its id is the provider's own (a whole number too); its address changes with the
        # account or the server.
        news = {"id": 7, "name": "News", "cmd": "http://p.test/live/u/p/7.ts", "_provider": "P"}
        self.assertTrue(rs.same_channel(news, dict(news, cmd="http://q.test/live/v/w/7.m3u8")))

    def test_an_apis_kept_copy_is_as_it_was(self):
        news = {"id": 7, "name": "News", "cmd": "http://p.test/live/u/p/7.ts", "_provider": "P"}
        item = self.schedule.add_once(news, programme("Film", 30))
        self.assertEqual(item["channel"], news)


class OlderFileTests(unittest.TestCase):
    """What an older QiTV scheduled on a playlist's channels: copies that do not say their ids
    are places. They are told by their addresses once their provider's list says so."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="qitv-schedule-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = str(self.folder / rs.FILE_NAME)
        self.before, self.after = playlist(*BEFORE), playlist(*AFTER)
        kept = ("id", "name", "number", "cmd", "_provider")  # what that QiTV kept of them
        self.charlie = {key: self.before["charlie"][key] for key in kept}  # the third then
        self.bravo = {key: self.after["bravo"][key] for key in kept}  # the third later
        news = {"id": 3, "name": "News", "cmd": "http://p.test/live/u/p/3.ts", "_provider": "P"}
        items = [
            {"id": "a", "kind": rs.SERIES, "provider": "List", "channel": self.charlie},
            {"id": "b", "kind": rs.SERIES, "provider": "List", "channel": self.bravo},
            {"id": "c", "kind": rs.SERIES, "provider": "P", "channel": news},
        ]
        for item in items:
            item["title"] = "Show"
        rs.write_now(self.path, {"version": 1, "items": items, "done": [], "outcomes": []})
        self.schedule = rs.Schedule(self.path, write=rs.write_now, clock=lambda: T0.timestamp())

    def kept(self, schedule=None):
        return {item["id"]: item["channel"] for item in (schedule or self.schedule).items()}

    def test_a_copy_is_told_from_the_lists_channels_by_its_address(self):
        self.assertTrue(rs.same_channel(self.charlie, self.after["charlie"]))
        self.assertFalse(rs.same_channel(self.charlie, self.after["bravo"]))

    def test_its_series_is_found_for_its_channel_in_the_changed_list(self):
        found = self.schedule.scheduled_item(self.after["charlie"], programme("Show", 30))
        self.assertEqual(found["id"], "a")

    def test_two_copies_are_compared_by_their_ids_until_their_list_is_seen(self):
        self.assertTrue(rs.same_channel(self.charlie, self.bravo))  # as that QiTV did

    def test_two_copies_are_two_channels_once_their_list_was_seen(self):
        self.schedule.is_scheduled(self.after["delta"], programme("Show", 30))
        kept = self.kept()
        self.assertFalse(rs.same_channel(kept["a"], kept["b"]))

    def test_what_the_list_told_is_in_the_file(self):
        self.schedule.is_scheduled(self.after["delta"], programme("Show", 30))
        reread = rs.Schedule(self.path, write=rs.write_now, clock=lambda: T0.timestamp())
        kept = self.kept(reread)
        self.assertTrue(id_is_place(kept["a"]) and id_is_place(kept["b"]))

    def test_another_providers_copies_are_left_as_they_are(self):
        self.schedule.is_scheduled(self.after["delta"], programme("Show", 30))
        self.assertNotIn("group", self.kept()["c"])

    def test_a_list_seen_again_writes_nothing_more(self):
        writes = []
        schedule = rs.Schedule(
            self.path, write=lambda path, data: writes.append(data), clock=lambda: T0.timestamp()
        )
        for _ in range(3):
            schedule.is_scheduled(self.after["delta"], programme("Show", 30))
        self.assertEqual(len(writes), 1)


if __name__ == "__main__":
    unittest.main()


class ListedMatcherTests(unittest.TestCase):  # 2.9.7 review: Go back over 50,000 channels
    def test_a_kept_channel_is_matched_with_one_pattern_for_the_whole_list(self):
        kept = {"cmd": "https://panel.test/live/{username}/{password}/7.ts", "id": "7"}
        listed = rs.listed_matcher(kept)
        self.assertTrue(listed({"cmd": "http://panel.test/live/u/p/7.ts"}))
        self.assertFalse(listed({"cmd": "http://panel.test/live/u/p/8.ts"}))
        by_id = rs.listed_matcher({"id": "7", "name": "News One"})
        self.assertTrue(by_id({"id": "7"}))
        by_name = rs.listed_matcher({"name": "News One"})
        self.assertTrue(by_name({"name": "News One"}))
        self.assertFalse(by_name({"name": "News Two"}))
        with mock.patch.object(rs.re, "escape", wraps=rs.re.escape) as escaped:
            listed = rs.listed_matcher(kept)
            for n in range(1000):
                listed({"cmd": f"http://panel.test/live/u/p/{n}.ts"})
        self.assertLess(escaped.call_count, 10)  # built once, not once per channel
