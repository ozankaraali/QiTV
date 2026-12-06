"""2.6, Record as a PVR: a recording keeps its player when its channel is left."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QWidget
from test_catchup_playback import ARCHIVED, STATE as ARCHIVED_STATE
from test_multiview import MIB, MultiviewCase
from test_tv_controller import (
    BACKUP_TWO,
    CHANNELS,
    SEASON_1,
    SERIES,
    FakeLiveSession,
    FakeSession,
    episode,
    play_context,
)
from test_tv_pip import MOVIE, PipCase
from timer_fixtures import wait_until

from services.connection_budget import DENIED
from services.live.live_session import Borrowed
from services.sessions import Slot
from services.vlc_profile import PlayKind
from ui.keymap import Action
from ui.live_tuner import LiveTuner
from ui.overlays.question_card import QuestionCard
from ui.overlays.rec_sign import RecSign
from ui.overlays.stopped_notice import StoppedNotice

QUESTION = "No stream is free: One is recording. Stop the recording?"


class _RecordCase(PipCase):
    def setUp(self):
        super().setUp()

        def make_slot(name):
            session = FakeSession()
            live = FakeLiveSession(session)
            tuner = LiveTuner(session, self.config, live, self.budget, purpose=name)
            slot = Slot(name, session, live, tuner=tuner)
            self.sessions.add_slot(slot)
            self.controller.slot_added(slot)
            self.addCleanup(live.released.emit)
            return slot

        self.sessions.set_slot_factory(make_slot)

    def record_large(self, index=0):
        self.start_large(index)
        recording = self.controller.live
        self.assertTrue(recording.start_recording("/tmp/x.ts"))
        return recording

    def leave_for(self, index):
        """Tune channel `index` while the large picture records: another player opens it."""
        self.play(index)
        stand_in = self.controller.live
        self.assertTrue(wait_until(lambda: len(stand_in.named("start")) == 1))
        stand_in.play_pipeline()
        return stand_in

    def since_recording(self, live):
        return live.calls[live.calls.index(("start_recording", "/tmp/x.ts")) :]


class RecordingNotedTests(_RecordCase):  # 2.9.7: the recordings index
    def test_r_notes_what_the_recording_holds(self):
        self.start_large(0)
        noted = []
        self.controller.note_recording = lambda path, item, title, start: noted.append(
            (path, item["name"], title, start)
        )
        self.controller.handle(Action.RECORD)
        live = self.controller.live
        (path,) = [call[1] for call in live.calls if call[0] == "start_recording"]
        ((noted_path, channel, title, start),) = noted
        self.assertEqual((noted_path, channel), (path, CHANNELS[0]["name"]))
        self.assertIsInstance(title, str)
        self.assertGreater(start, 0)


class RecordingEndNotedTests(_RecordCase):  # final review 5: its length is the file's
    def test_an_r_recordings_end_is_noted(self):
        self.start_large(0)
        ended = []
        self.controller.note_recording_end = ended.append
        self.controller.handle(Action.RECORD)
        live = self.controller.live
        (path,) = [call[1] for call in live.calls if call[0] == "start_recording"]
        live.recordingEnded.emit("stopped", path, 1_000)
        self.assertEqual(ended, [path])


class UserStopTests(_RecordCase):  # review 1: a scheduled one hosted there is the user's stop
    def test_every_stop_of_a_background_recording_says_it_is_the_users(self):
        told = []
        self.controller.recording_user_stop = told.append
        recording = self.record_large(0)
        self.leave_for(1)
        self.controller.stop_background_recording("main")
        self.assertEqual(told, [recording])
        self.assertIn(("stop_recording",), recording.calls)
        told.clear()
        self.controller.stop_player_recording(recording)  # the Recordings page's Stop
        self.assertEqual(told, [recording])


class WatchHostedTests(_RecordCase):  # review 3: Watch on a scheduled one a player hosts
    def test_go_back_finds_the_player_a_scheduled_recording_records_on(self):
        from unittest import mock

        self.record_large(0)
        self.leave_for(1)  # the player recording channel 0 goes to the background
        self.controller.scheduled_host = lambda name: "main" if name == "sched:x@1" else None
        with mock.patch.object(self.controller, "tune_live") as tune:
            self.controller.go_back_to_recording("sched:x@1")
        self.assertEqual(tune.call_args.args[0]["name"], CHANNELS[0]["name"])

    def test_watch_on_one_the_small_picture_records_brings_it_large(self):
        # 2.9.7 release review M2: Watch showed the player page and changed nothing.
        self.start_large(0)
        self.session.stateChanged.emit("playing")
        self.open_small(CHANNELS[1])
        self.pip_session.stateChanged.emit("playing")
        small = self.sessions.small()
        self.assertIsNotNone(small)
        self.controller.scheduled_host = lambda name: small.name if name == "sched:x@1" else None
        self.controller.go_back_to_recording("sched:x@1")
        self.assertIs(self.sessions.large(), small)


class RecordingAsideTests(_RecordCase):
    def test_a_change_of_the_schedule_lets_go_of_one_kept_for_nothing(self):
        # 2.9.7 release review M4: kept for the next programme, which never started on it.
        recording = self.record_large(0)
        self.leave_for(1)
        wanted = [True]
        self.sessions.wanted = lambda live: wanted[0] and live is recording
        recording.stop_recording()
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])
        wanted[0] = False  # the next airing was skipped, or refused on that player
        self.controller.scheduled_changed()
        self.assertEqual(self.sessions.background(), [])
        self.assertEqual(recording.calls[-1], ("stop",))

    def test_a_zap_away_from_a_recording_keeps_it(self):
        recording = self.record_large(0)
        self.leave_for(1)
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.assertIn(("set_aside",), recording.calls)
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])
        self.assertEqual(self.sessions.large().name, "b1")
        self.assertIn(("set_roles", "b1", "pip"), self.frame.calls)
        self.assertEqual(self.controller.live.named("start")[-1][0], "http://stream/2")
        self.assertEqual(sorted(self.budget.holders("Home")), ["b1", "main"])

    def test_tuning_the_recording_channel_brings_it_back(self):
        recording = self.record_large(0)
        stand_in = self.leave_for(1)
        self.controller.tune(CHANNELS[0], group_key="10", channels=CHANNELS)
        self.assertIs(self.controller.live, recording)
        self.assertEqual(recording.calls[-1], ("bring_back",))
        self.assertEqual(self.sessions.background(), [])
        self.assertIn(("stop",), stand_in.calls)  # the channel it showed is left
        self.assertEqual(self.controller._channel, CHANNELS[0])

    def test_going_back_keeps_the_other_recording(self):  # Stage C review C1
        self.record_large(0)
        stand_in = self.leave_for(1)
        self.assertTrue(stand_in.start_recording("/tmp/y.ts"))
        self.controller.tune(CHANNELS[0], group_key="10", channels=CHANNELS)
        self.assertEqual(self.sessions.large().name, "main")
        self.assertTrue(stand_in.recording())
        self.assertNotIn(
            ("stop",), stand_in.calls[stand_in.calls.index(("start_recording", "/tmp/y.ts")) :]
        )
        self.assertEqual([s.name for s in self.sessions.background()], ["b1"])
        self.assertEqual(stand_in.calls[-1], ("set_aside",))
        self.controller.tune(CHANNELS[1], group_key="10", channels=CHANNELS)  # and back again
        self.assertEqual(self.sessions.large().name, "b1")
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])

    def test_the_signs_go_back_keeps_the_other_recording(self):  # Stage C review C1
        self.record_large(0)
        stand_in = self.leave_for(1)
        self.assertTrue(stand_in.start_recording("/tmp/y.ts"))
        self.controller.go_back_to_recording("main")
        self.assertTrue(stand_in.recording())
        self.assertEqual([s.name for s in self.sessions.background()], ["b1"])

    def test_an_unknown_player_is_ignored(self):  # Stage C review M5: a stale phone's
        self.controller.go_back_to_recording("b9")
        self.controller.stop_background_recording("b9")

    def test_a_film_while_recording_keeps_it(self):
        recording = self.record_large(0)
        self.controller.play_vod(MOVIE, "movie", play_context())
        self.ready("http://vod/heat.mkv")
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])
        stand_in = self.sessions.large()
        self.assertEqual(stand_in.name, "b1")
        self.assertEqual([url for url, _ in stand_in.playback.plays], ["http://vod/heat.mkv"])

    def test_the_library_keeps_a_recording(self):
        recording = self.record_large(0)
        self.controller.stop_for_library()
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])

    def test_closing_a_recording_pip_keeps_it(self):
        self.start_large(0)
        small = self.open_small(CHANNELS[1])
        self.assertTrue(small.live.start_recording("/tmp/x.ts"))
        self.controller._pip.close()
        self.assertFalse(self.sessions.pip_open())
        self.assertNotIn(("stop",), self.since_recording(small.live))
        self.assertEqual([s.name for s in self.sessions.background()], ["pip"])
        self.assertEqual(small.live.calls[-1], ("set_aside",))
        self.assertIn(("set_roles", "main", "b1"), self.frame.calls)

    def test_the_recording_channel_opens_small_without_a_stream(self):
        recording = self.record_large(0)
        self.leave_for(1)
        links = len(self.catalog.links)
        self.controller.open_pip(CHANNELS[0], group_key="10", channels=CHANNELS)
        self.assertEqual(len(self.catalog.links), links)
        self.assertEqual(self.sessions.small().name, "main")
        self.assertEqual(recording.calls[-1], ("bring_back",))
        self.assertIn(("set_roles", "b1", "main"), self.frame.calls)
        self.assertEqual(self.sessions.background(), [])

    def test_a_stop_for_an_update_ends_the_recordings_before_their_players_stop(self):
        # 2.8 (review of 2.6): a self-update closed a recording's buffer; ended first (saved),
        # its player parks as any other and its disk buffer is kept, as Quit's question does.
        recording = self.record_large(0)
        self.leave_for(1)
        seen = []
        stop_background = self.sessions.stop_background

        def stopping():
            seen.append(recording.recording())
            stop_background()

        self.sessions.stop_background = stopping
        self.controller.stop_live()
        self.assertEqual(seen, [False])
        self.assertIn(("stop_recording",), self.since_recording(recording))

    def test_quitting_notes_where_each_recording_ends(self):  # release review: its length
        ended = []
        self.controller.note_recording_end = ended.append
        recording = self.record_large(0)
        self.leave_for(1)
        self.controller.stop_live()  # its end (recordingEnded) may come after QiTV is gone
        (path,) = [call[1] for call in recording.calls if call[0] == "start_recording"]
        self.assertEqual(ended, [path])

    def test_quitting_stops_the_recordings_in_the_background(self):
        recording = self.record_large(0)
        self.leave_for(1)
        self.controller.stop_live()
        self.assertIn(("stop",), self.since_recording(recording))
        self.assertEqual(self.sessions.background(), [])


class StreamQuestionTests(_RecordCase):
    """Task 12: with no stream free at a recording's provider, QiTV asks before it stops it."""

    def overlays(self, column):
        overlays = super().overlays(column)
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.question = QuestionCard(self.host)
        overlays.question = self.question
        return overlays

    def one_stream(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 1}

    def test_no_free_stream_asks_and_tunes_nothing(self):
        self.one_stream()
        recording = self.record_large(0)
        links = len(self.catalog.links)
        self.tune(1)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(self.question.question(), QUESTION)
        self.assertEqual(len(self.catalog.links), links)
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.assertEqual(self.sessions.large().name, "main")

    def test_stop_recording_stops_it_and_tunes(self):
        self.one_stream()
        recording = self.record_large(0)
        self.tune(1)
        self.controller.handle(Action.SEEK_FWD)  # to Stop recording
        self.controller.handle(Action.OK)
        self.assertIn(("stop_recording",), recording.calls)
        self.assertEqual(self.requested()[-1], "Two")
        self.ready("http://stream/2")
        self.assertEqual(recording.calls[-1], ("stop",))  # a zap, as before 2.6
        recording.released.emit()
        self.assertTrue(wait_until(lambda: recording.named("start")[-1][0] == "http://stream/2"))
        self.assertEqual(self.sessions.background(), [])

    def test_keep_recording_leaves_everything(self):
        self.one_stream()
        recording = self.record_large(0)
        links = len(self.catalog.links)
        self.tune(1)
        self.controller.handle(Action.OK)  # Keep recording, focused first
        self.assertEqual(len(self.catalog.links), links)
        self.assertTrue(recording.recording())
        self.assertEqual(self.controller._channel, CHANNELS[0])

    def test_another_providers_channel_asks_nothing(self):
        self.one_stream()
        self.record_large(0)
        self.controller.tune(BACKUP_TWO, group_key="10", channels=[BACKUP_TWO])
        self.assertTrue(self.question.isHidden())
        self.assertEqual(self.requested()[-1], "Two")

    def test_a_film_asks_too(self):
        self.one_stream()
        self.record_large(0)
        links = len(self.catalog.links)
        self.controller.play_vod(MOVIE, "movie", play_context())
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(len(self.catalog.links), links)

    def test_an_outside_player_asks_too(self):
        self.one_stream()
        recording = self.record_large(0)
        self.leave_for_backup()
        launched = []
        self.assertTrue(
            self.controller.play_elsewhere(
                lambda target, url: launched.append(url) or (True, ""), self.target(1)
            )
        )
        self.ready("http://stream/2")
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(launched, [])
        self.controller.handle(Action.SEEK_FWD)
        self.controller.handle(Action.OK)
        self.assertIn(("stop_recording",), recording.calls)
        recording.released.emit()  # the background player let its stream go
        self.assertTrue(wait_until(lambda: launched == ["http://stream/2"]))

    def test_the_phones_watch_asks_on_the_phone(self):
        self.one_stream()
        recording = self.record_large(0)
        self.leave_for_backup()
        asked, settled, launched = [], [], []
        self.controller.phoneAsked.connect(lambda *a: asked.append(a))
        self.controller.phoneSettled.connect(settled.append)

        def launch(target, url):
            launched.append(url)
            return True, ""

        self.controller.play_elsewhere(launch, self.target(1), ask_on="s8")
        self.ready("http://stream/2")
        self.assertEqual(asked, [("s8", QUESTION, "Stop recording", "Keep recording")])
        self.assertTrue(self.question.isHidden())  # the phone asked: the TV shows nothing
        self.controller.answer_phone(True)
        self.assertEqual(settled, ["s8"])
        self.assertFalse(recording.recording())
        recording.released.emit()
        self.assertTrue(wait_until(lambda: launched == ["http://stream/2"]))

    def test_a_phones_question_takes_the_tvs_card_down(self):
        """The phone's Watch asks while the TV's card asks: the phone's question stands for
        it, the card goes, and the TV's keys answer nothing (not the phone's question)."""
        self.one_stream()
        self.record_large(0)
        self.leave_for_backup()
        launch = lambda target, url: (True, "")  # noqa: E731
        self.controller.play_elsewhere(launch, self.target(1))  # an outside player's ask
        self.ready("http://stream/2")
        self.assertTrue(self.question.isVisibleTo(self.host))
        asked = []
        self.controller.phoneAsked.connect(lambda *a: asked.append(a))
        self.controller.play_elsewhere(launch, self.target(2), ask_on="s8")
        self.ready("http://stream/3")
        self.assertEqual(len(asked), 1)
        self.assertTrue(self.question.isHidden())
        self.assertFalse(self.controller.answer_key(Action.OK))
        self.assertTrue(self.controller._question.asking())  # the phone's, still

    def test_a_phone_asked_again_is_not_told_its_question_went(self):
        """A phone's newer question replaces its own sheet: only another's says it went."""
        self.one_stream()
        self.record_large(0)
        self.leave_for_backup()
        settled = []
        self.controller.phoneSettled.connect(settled.append)
        launch = lambda target, url: (True, "")  # noqa: E731
        for index, sid in ((1, "s8"), (2, "s8"), (1, "s9")):
            self.controller.play_elsewhere(launch, self.target(index), ask_on=sid)
            self.ready(f"http://stream/{index + 1}")
        self.assertEqual(settled, ["s8"])  # when s9's came

    def test_a_page_change_takes_the_question_along(self):  # Stage C review I3
        self.one_stream()
        self.record_large(0)
        page = QWidget()
        page.resize(1280, 720)
        library_card = QuestionCard(page)
        self.controller.overlays.library_question = library_card
        self.tune(1)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.controller.page_changed("library")
        self.assertTrue(self.question.isHidden())
        self.assertTrue(library_card.isVisibleTo(page))
        self.assertEqual(library_card.question(), QUESTION)
        self.controller.page_changed("corner")  # the Library, with the player in a corner
        self.assertTrue(library_card.isVisibleTo(page))
        self.controller.page_changed("player")
        self.assertTrue(library_card.isHidden())
        self.assertEqual(self.question.question(), QUESTION)

    def test_from_the_library_the_librarys_card_asks(self):
        self.one_stream()
        self.record_large(0)
        page = QWidget()
        page.resize(1280, 720)
        library_card = QuestionCard(page)
        self.controller.overlays.library_question = library_card
        self.controller._flow.enter_library()
        self.controller.play_vod(MOVIE, "movie", play_context())
        self.assertTrue(library_card.isVisibleTo(page))
        self.assertTrue(self.question.isHidden())
        self.assertTrue(self.controller.answer_key(Action.NAV_RIGHT))
        self.assertEqual(library_card.focused(), "yes")
        self.assertFalse(self.controller.answer_key(Action.MUTE))

    def leave_for_backup(self):
        """The recording goes on in the background; another provider's channel plays large."""
        self.controller.tune(BACKUP_TWO, group_key="10", channels=[BACKUP_TWO])
        self.ready("http://backup/2")
        stand_in = self.controller.live
        self.assertTrue(wait_until(lambda: len(stand_in.named("start")) == 1))
        stand_in.play_pipeline()

    def target(self, index):
        from ui.link_lanes import Target

        channel = CHANNELS[index]
        return Target(channel, "live", channel["name"], group_key="10")

    def test_a_pip_asks_too(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 2}
        self.start_large(0)
        small = self.open_small(CHANNELS[1])
        self.assertTrue(small.live.start_recording("/tmp/x.ts"))
        links = len(self.catalog.links)
        self.controller.open_pip(CHANNELS[2], group_key="10", channels=CHANNELS)
        self.assertEqual(len(self.catalog.links), links)  # both streams held, one records
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(self.question.question(), QUESTION.replace("One", "Two"))
        self.controller.handle(Action.SEEK_FWD)
        self.controller.handle(Action.OK)
        self.assertFalse(small.live.recording())
        self.assertEqual(self.requested()[-1], "Three")  # it opens over Two's stream


class RecSignAndQuitTests(_RecordCase):
    """Task 13: the REC sign of background recordings, and quitting asks first."""

    def overlays(self, column):
        overlays = super().overlays(column)
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.question = QuestionCard(self.host)
        self.sign = RecSign(self.host)
        overlays.question, overlays.rec_sign = self.question, self.sign
        return overlays

    def test_the_sign_shows_a_background_recording(self):
        self.record_large(0)
        self.assertTrue(self.sign.isHidden())  # the large picture's own chip says it
        self.leave_for(1)
        self.assertTrue(self.sign.isVisibleTo(self.host))
        self.assertTrue(self.sign.text().startswith("REC One"))

    def test_go_back_from_the_sign(self):
        recording = self.record_large(0)
        self.leave_for(1)
        self.sign.goBack.emit("main")
        self.assertIs(self.controller.live, recording)
        self.assertEqual(recording.calls[-1], ("bring_back",))
        self.assertTrue(self.sign.isHidden())

    def test_stop_from_the_sign(self):
        recording = self.record_large(0)
        self.leave_for(1)
        self.sign.stop.emit("main")
        self.assertIn(("stop_recording",), recording.calls)
        self.assertEqual(recording.calls[-1], ("stop",))  # its channel is left
        self.assertEqual(self.sessions.background(), [])
        self.assertTrue(self.sign.isHidden())

    def test_quitting_asks_while_recording(self):
        recording = self.record_large(0)
        self.leave_for(1)
        quits = []
        self.assertTrue(self.controller.asks_before_quit(lambda: quits.append(True)))
        self.assertEqual(self.question.question(), "One is recording. Quit and stop the recording?")
        self.controller.handle(Action.OK)  # Keep recording
        self.assertEqual(quits, [])
        self.assertTrue(recording.recording())
        self.controller.asks_before_quit(lambda: quits.append(True))
        self.controller.handle(Action.SEEK_FWD)
        self.controller.handle(Action.OK)
        self.assertFalse(recording.recording())
        self.assertEqual(quits, [True])

    def test_quitting_counts_several(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 3}
        self.record_large(0)
        stand_in = self.leave_for(1)
        self.assertTrue(stand_in.start_recording("/tmp/y.ts"))
        self.controller.asks_before_quit(lambda: None)
        self.assertEqual(
            self.question.question(), "2 channels are recording. Quit and stop the recordings?"
        )

    def test_quitting_without_a_recording_asks_nothing(self):
        self.start_large(0)
        self.assertFalse(self.controller.asks_before_quit(lambda: None))
        self.assertEqual(self.controller.quit_note(), "")


class RewindBesideRecordingTests(_RecordCase):
    """A rewind past the buffer (←, ⏮, the bar's dashed part) into the archive of the channel
    that records large opens it as the guide's "Watch from the start" does: the recording
    goes on in the background, or QiTV asks first when no stream is free; never stopped
    unasked (the archive plays directly: one-stream accounts never play it through the
    buffer while it records)."""

    def overlays(self, column):
        overlays = super().overlays(column)
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.question = QuestionCard(self.host)
        overlays.question = self.question
        return overlays

    def setUp(self):
        super().setUp()
        self.channels = [ARCHIVED, *CHANNELS[1:]]
        self.catalog.live["10"] = self.channels

    def record_archived(self):
        self.controller.tune(ARCHIVED, group_key="10", channels=self.channels)
        self.ready(ARCHIVED["cmd"])
        live = self.controller.live
        self.assertTrue(wait_until(lambda: len(live.named("start")) == 1))
        live.play_pipeline()
        live.timelineChanged.emit(dict(ARCHIVED_STATE))
        self.assertTrue(live.start_recording("/tmp/x.ts"))
        return live

    @staticmethod
    def archive_plays(slot):
        return [url for url, kw in slot.playback.plays if kw.get("kind") is PlayKind.VOD_STREAM]

    def test_it_records_on_in_the_background(self):
        recording = self.record_archived()
        links = len(self.catalog.links)
        self.controller.handle(Action.SEEK_BACK)  # 15 s back from 5 s after the buffer's start
        self.assertEqual(len(self.catalog.links), links + 1)  # its link, as the guide's start
        self.ready(ARCHIVED["cmd"])
        self.assertTrue(recording.recording())
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])
        stand_in = self.sessions.large()
        self.assertEqual(stand_in.name, "b1")
        [url] = self.archive_plays(stand_in)
        self.assertIn("/timeshift/viewer/secret/", url)
        self.assertEqual(sorted(self.budget.holders("Home")), ["b1", "main"])

    def test_with_no_stream_free_it_asks_first(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 1}
        recording = self.record_archived()
        links = len(self.catalog.links)
        self.controller.handle(Action.SEEK_BACK)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(
            self.question.question(),
            "No stream is free: Harbour News is recording. Stop the recording?",
        )
        self.assertEqual(len(self.catalog.links), links)
        self.assertTrue(recording.recording())
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.controller.handle(Action.SEEK_FWD)  # to Stop recording
        self.controller.handle(Action.OK)
        self.assertIn(("stop_recording",), recording.calls)
        self.assertEqual(recording.calls[-1], ("stop",))  # then the archive takes its stream
        recording.released.emit()
        [url] = self.archive_plays(self.sessions.large())
        self.assertIn("/timeshift/viewer/secret/", url)
        self.assertEqual(self.budget.holders("Home"), ["main"])


SCHEDULED = "sched:a@1"  # a scheduled recording's REC sign name, its stream's budget purpose
SCHEDULED_CHANNEL = {**CHANNELS[2], "_provider": "Home"}
BACKUP_FOUR = {**CHANNELS[3], "_provider": "Backup"}  # another provider's (none records there)
BACKUP_ONE = {**CHANNELS[0], "_provider": "Backup"}
BACKUP_FILM = {**MOVIE, "_provider": "Backup"}  # a second stream there beside a channel


class ScheduledRecordingQuestionTests(_RecordCase):
    """Audit 1b, 1d: a recording on schedule (no player: a stream of its own) is asked about as
    a player's is: before a tune needs its stream, before Go back to its channel, at Quit."""

    def overlays(self, column):
        overlays = super().overlays(column)
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.question = QuestionCard(self.host)
        overlays.question = self.question
        return overlays

    def setUp(self):
        super().setUp()
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 1}
        # As RecordingScheduler holds it: under its REC sign name, no player of its own.
        self.ticket = self.budget.request("Home", 1, purpose=SCHEDULED, queue=False)
        self.stopped = []
        self.controller.scheduled_now = lambda: (
            [(SCHEDULED, "Three", 5.0, SCHEDULED_CHANNEL)] if self.ticket is not None else []
        )
        self.controller.stop_scheduled = self.stopped.append

    def scheduler_lets_go(self):
        """Its airing stopped: its session closed, its stream goes back (sessionClosed)."""
        ticket, self.ticket = self.ticket, None
        self.budget.release(ticket)

    def test_a_tune_asks_to_stop_it_and_tunes_once_its_stream_is_back(self):
        links = len(self.catalog.links)
        self.tune(1)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(
            self.question.question(), "No stream is free: Three is recording. Stop the recording?"
        )
        self.assertEqual(len(self.catalog.links), links)  # nothing asked of the provider yet
        self.controller.handle(Action.SEEK_FWD)  # to Stop recording
        self.controller.handle(Action.OK)
        self.assertEqual(self.stopped, [SCHEDULED])
        self.assertEqual(len(self.catalog.links), links)  # its stream is not back yet
        self.scheduler_lets_go()
        self.assertEqual(self.requested()[-1], "Two")

    def stop_it_for_a_tune(self):
        """Tune Two, Stop recording: the tune waits for the recording's stream."""
        self.tune(1)
        self.controller.handle(Action.SEEK_FWD)  # to Stop recording
        self.controller.handle(Action.OK)
        self.assertEqual(self.stopped, [SCHEDULED])

    def test_a_newer_choice_asking_nothing_drops_the_tune_that_waits(self):
        # 2.13.4: the waiting tune ran once the stream was back, over what was chosen since
        self.stop_it_for_a_tune()
        self.controller.tune(BACKUP_TWO, group_key="10", channels=[BACKUP_TWO])  # asks nothing
        self.assertTrue(self.question.isHidden())
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.ready("http://backup/2")
        self.assertEqual(len(self.catalog.links), links)  # the older tune never runs
        self.assertEqual(self.controller._channel.get("_provider"), "Backup")

    def test_a_file_opened_since_drops_the_tune_that_waits(self):
        self.stop_it_for_a_tune()
        self.controller.play_file("/videos/clip.mp4")
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)

    def test_a_stop_drops_the_tune_that_waits(self):
        self.stop_it_for_a_tune()
        self.controller.stop()
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)

    def start_backup_large(self):
        """Another provider's Four plays large (Home's stream stays the recording's)."""
        live = self.controller.live
        count = len(live.named("start"))
        self.controller.tune(BACKUP_FOUR, group_key="10", channels=[BACKUP_FOUR])
        self.ready("http://backup/4")
        self.assertTrue(wait_until(lambda: len(live.named("start")) == count + 1))
        live.play_pipeline()

    def test_the_channel_playing_chosen_again_drops_the_tune_that_waits(self):
        # 2.13.4 (final review M1): the stay path returned before anything dropped it
        self.start_backup_large()
        self.stop_it_for_a_tune()
        self.controller.tune(BACKUP_FOUR, group_key="10", channels=[BACKUP_FOUR])  # it stays
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)
        self.assertEqual(self.controller._channel.get("_provider"), "Backup")

    def test_the_small_pictures_channel_swapped_in_drops_the_tune_that_waits(self):
        # 2.13.4 (final review M1): a swap returned before anything dropped it
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 2}
        self.start_backup_large()
        self.open_small(CHANNELS[0])
        self.stop_it_for_a_tune()  # the small picture's and the recording's: none free
        self.tune(0)  # One, small: swapped in
        self.assertEqual(self.controller._channel, CHANNELS[0])
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)
        self.assertEqual(self.controller._channel, CHANNELS[0])

    def stop_it_for_a_small_two(self):
        """Open Two small, Stop recording: it waits for the recording's stream."""
        self.controller.open_pip(CHANNELS[1], group_key="10", channels=CHANNELS)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.controller.handle(Action.SEEK_FWD)  # to Stop recording
        self.controller.handle(Action.OK)
        self.assertEqual(self.stopped, [SCHEDULED])

    def test_a_stop_drops_the_small_picture_that_waits(self):
        # 2.13.4 (final review M1): it opened once the stream was back, after Stop
        self.start_backup_large()
        self.stop_it_for_a_small_two()
        self.controller.stop()
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)
        self.assertFalse(self.sessions.pip_open() or self.sessions.pip_opening())

    def test_the_small_pictures_close_drops_what_waits_to_open_there(self):
        # 2.13.4 (re-review I1): its ✕ left the open waiting; it opened a new small picture
        self.start_backup_large()
        self.open_small(BACKUP_ONE)
        self.stop_it_for_a_small_two()
        self.label.closeRequested.emit()  # the small picture's ✕
        self.assertFalse(self.sessions.pip_open())
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)
        self.assertFalse(self.sessions.pip_open() or self.sessions.pip_opening())

    def play_backup_film_from_the_library(self):
        """Four plays large; a film of its provider from the Library: Four goes small."""
        self.controller.play_vod(BACKUP_FILM, "movie", play_context(), from_library=True)
        self.ready("http://vod/heat.mkv")
        self.assertIs(self.sessions.large(), self.pip_slot)  # the film large, Four small

    def test_a_film_from_the_library_drops_the_tune_that_waits(self):
        # 2.13.4 (re-review I2): the drop came after Four went small, for the film's picture
        self.start_backup_large()
        self.stop_it_for_a_tune()
        self.play_backup_film_from_the_library()
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)
        self.assertIs(self.sessions.large(), self.pip_slot)  # the film stays large

    def test_the_films_next_drops_the_tune_that_waits(self):
        # 2.13.4 (re-review I3): the film's Next went on as autoplay's own, and the tune that
        # waited then replaced the next film
        ferry = {**BACKUP_FILM, "id": "m8", "name": "Night Ferry", "cmd": "http://vod/ferry"}
        films = [BACKUP_FILM, ferry]
        self.controller.play_vod(BACKUP_FILM, "movie", play_context(genre_items=films))
        self.ready("http://vod/heat.mkv")
        self.stop_it_for_a_tune()
        self.transport.nextRequested.emit()  # the film's Next
        self.assertEqual(self.requested()[-1], "Night Ferry")
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.ready("http://vod/ferry")
        self.assertEqual(len(self.catalog.links), links)
        self.assertNotEqual(self.controller._channel, CHANNELS[1])  # Two never tunes

    def test_a_cast_drops_what_waits_to_open_small(self):
        # 2.13.4 (re-review I3): the small picture closing for a cast dropped nothing, and
        # the channel opened small on the TV while it cast
        self.start_backup_large()
        self.stop_it_for_a_small_two()
        self.controller._one_picture_for_cast()  # a cast starts (CastControls' one picture)
        links = len(self.catalog.links)
        self.scheduler_lets_go()
        self.assertEqual(len(self.catalog.links), links)
        self.assertFalse(self.sessions.pip_open() or self.sessions.pip_opening())

    def test_qitvs_own_swap_leaves_the_tune_that_waits(self):
        # 2.13.4 (re-review M3): the film failing gives Four the big picture back; the tune
        # chosen meanwhile is still the viewer's newest choice
        self.start_backup_large()
        self.play_backup_film_from_the_library()
        self.stop_it_for_a_tune()
        self.pip_session.errorOccurred.emit("The stream could not be opened")  # the film
        self.assertIs(self.sessions.large(), self.main_slot)  # Four large again
        self.scheduler_lets_go()
        self.assertEqual(self.requested()[-1], "Two")

    def test_keep_recording_tunes_nothing(self):
        links = len(self.catalog.links)
        self.tune(1)
        self.controller.handle(Action.OK)  # Keep recording, focused first
        self.assertEqual(self.stopped, [])
        self.assertEqual(len(self.catalog.links), links)
        self.assertNotIn(
            ("Your provider allows 1 stream at a time", "error"), self.toast.messages()
        )

    def test_go_back_to_its_channel_asks_too(self):
        self.controller.go_back_to_recording(SCHEDULED)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.controller.handle(Action.SEEK_FWD)
        self.controller.handle(Action.OK)
        self.scheduler_lets_go()
        self.assertEqual(self.requested()[-1], "Three")

    def test_go_back_to_it_watches_its_recordings_session_asking_nothing(self):  # 2.9.7
        lent = []
        self.controller.lendable_scheduled = lambda channel, provider: True
        self.controller.lend_scheduled = lambda channel, provider, purpose: lent.append(
            purpose
        ) or Borrowed("lent1", lambda: None)
        self.controller.go_back_to_recording(SCHEDULED)
        self.assertFalse(self.question.isVisibleTo(self.host))
        self.assertEqual(self.stopped, [])
        self.assertEqual(self.requested()[-1], "Three")
        self.assertEqual(self.catalog.links[-1][1], CHANNELS[2])  # the list's, not the kept copy
        self.ready("http://stream/3")
        self.assertEqual(lent, ["main"])

    def test_quit_asks_and_leaves_it_to_the_scheduler(self):
        quits = []
        self.assertEqual(
            self.controller.quit_note(), "Three is recording. Quit and stop the recording?"
        )
        self.assertTrue(self.controller.asks_before_quit(lambda: quits.append(True)))
        self.assertEqual(
            self.question.question(), "Three is recording. Quit and stop the recording?"
        )
        self.controller.handle(Action.SEEK_FWD)  # to Quit
        self.controller.handle(Action.OK)
        self.assertEqual(quits, [True])
        # Its shutdown keeps what it recorded and the rest for a QiTV opened while it airs.
        self.assertEqual(self.stopped, [])

    def test_quit_counts_it_with_a_players_recording(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 3}
        self.record_large(0)
        self.assertEqual(
            self.controller.quit_note(), "2 channels are recording. Quit and stop the recordings?"
        )


FERRY = {"id": "m8", "name": "Night Ferry", "cmd": "http://vod/night-ferry.mkv"}
FILM_URL = "http://vod/heat.mkv"


class TitleBesideRecordingTests(_RecordCase):
    """A title of the channel's provider (two streams) while a recording holds one of them:
    the channel playing large is kept small beside the title only when the provider has a
    stream for each; else it closes for the title, as said, and nothing is asked (the title
    takes the channel's stream)."""

    def overlays(self, column):
        overlays = super().overlays(column)
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.question = QuestionCard(self.host)
        overlays.question = self.question
        return overlays

    def scheduled_records(self, limit=2):
        """A recording on schedule holds one of Home's streams (no player of its own)."""
        self.budget.request("Home", limit, purpose=SCHEDULED, queue=False)
        self.controller.scheduled_now = lambda: [(SCHEDULED, "Three", 5.0, SCHEDULED_CHANNEL)]

    def from_library(self, item=MOVIE, kind="movie", context=None):
        self.controller.enter_library_playing()
        self.controller.play_vod(item, kind, context or play_context())
        self.assertTrue(self.question.isHidden())

    def closed_for_heat(self, channel):
        return (f"Closed {channel} to play Heat: Home allows 2 streams", "info")

    def test_beside_a_recording_on_schedule_the_channel_closes_for_the_film(self):
        self.start_large(0)
        self.scheduled_records()
        self.from_library()
        self.ready(FILM_URL)
        self.assertEqual(self.toast.messages()[-1], self.closed_for_heat("One"))
        self.assertFalse(self.sessions.pip_open())
        self.assertEqual(self.live.calls[-1], ("stop",))  # One gives the film its stream
        self.live.released.emit()
        self.assertEqual(self.session.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", SCHEDULED])

    def test_beside_a_recording_in_the_background_the_channel_closes_for_the_film(self):
        self.record_large(0)
        two = self.leave_for(1)  # One records on in the background; Two plays large
        self.from_library()
        self.ready(FILM_URL)
        self.assertEqual(self.toast.messages()[-1], self.closed_for_heat("Two"))
        self.assertFalse(self.sessions.pip_open())
        self.assertEqual(two.calls[-1], ("stop",))
        two.released.emit()
        self.assertEqual(self.sessions.large().playback.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["b1", "main"])

    def test_beside_a_small_picture_that_records_the_channel_closes_for_the_film(self):
        self.start_large(0)
        small = self.open_small(CHANNELS[1])
        self.assertTrue(small.live.start_recording("/tmp/x.ts"))
        self.from_library()
        self.ready(FILM_URL)
        self.assertEqual(self.toast.messages()[-1], self.closed_for_heat("One"))
        self.assertNotIn(("stop",), self.since_recording(small.live))  # Two records on, small
        self.assertTrue(self.sessions.pip_open())
        self.live.released.emit()
        self.assertEqual(self.session.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", "pip"])

    def test_with_a_stream_for_each_the_channel_stays_small_beside_the_film(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 3}
        self.start_large(0)
        self.scheduled_records(3)
        self.from_library()
        self.ready(FILM_URL)
        self.assertTrue(self.sessions.pip_open())
        self.assertNotIn(("stop",), self.live.calls)  # One plays on, small
        self.assertEqual(self.pip_session.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", "pip", SCHEDULED])

    def test_a_small_picture_that_closes_for_the_film_leaves_it_its_stream(self):
        # Three streams: the recording's, One's and the film's; Two, small, closes as ever.
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 3}
        self.start_large(0)
        small = self.open_small(CHANNELS[1])
        self.scheduled_records(3)
        self.from_library()
        self.ready(FILM_URL)
        self.assertEqual(small.live.calls[-1], ("stop",))
        self.assertNotIn(("stop",), self.live.calls)  # One plays on, small
        small.live.released.emit()
        self.assertEqual(self.pip_session.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", "pip", SCHEDULED])

    def test_a_recording_stopped_just_now_leaves_the_film_its_stream(self):
        # Its stream is being let go of (the film's open waits for it): it does not count.
        recording = self.record_large(0)
        two = self.leave_for(1)  # One records on in the background; Two plays large
        self.controller.stop_background_recording("main")
        self.assertEqual(recording.calls[-1], ("stop",))
        self.assertEqual(sorted(self.budget.holders("Home")), ["b1", "main"])  # not back yet
        self.from_library()
        self.ready(FILM_URL)
        self.assertTrue(self.sessions.pip_open())
        self.assertNotIn(("stop",), two.calls)  # Two plays on, small
        self.assertEqual(self.pip_session.plays, [])
        recording.released.emit()
        self.assertEqual(self.pip_session.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["b1", "pip"])

    def test_an_episode_from_the_library_closes_the_channel_too(self):
        self.start_large(0)
        self.scheduled_records()
        first = episode(SEASON_1, 1)
        self.from_library(first, "episode", play_context(series=SERIES, season=SEASON_1))
        self.ready("http://vod/e11.mkv")
        self.assertFalse(self.sessions.pip_open())
        self.live.released.emit()
        self.assertEqual(self.session.plays[-1][0], "http://vod/e11.mkv")
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", SCHEDULED])

    def test_a_title_a_phone_hands_back_takes_the_channels_stream(self):
        # (RemoteController._to_tv: the player's page shows, so no channel is kept small)
        self.start_large(0)
        self.scheduled_records()
        self.controller.play_vod(MOVIE, "movie", play_context())
        self.assertTrue(self.question.isHidden())
        self.ready(FILM_URL)
        self.live.released.emit()
        self.assertEqual(self.session.plays[-1][0], FILM_URL)
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", SCHEDULED])

    def test_a_film_whose_stream_a_recording_took_meanwhile_is_refused(self):
        self.start_large(0)
        self.from_library()  # One goes small for it: Home has a stream for each
        self.assertIs(self.sessions.large(), self.pip_slot)
        self.scheduled_records()  # it comes due before the film's link
        self.ready(FILM_URL)
        self.assertEqual(self.pip_session.plays, [])
        self.assertEqual(
            self.toast.messages()[-1], ("Your provider allows 2 streams at a time", "error")
        )
        self.assertEqual(sorted(self.budget.holders("Home")), ["main", SCHEDULED])
        self.assertIs(self.sessions.large(), self.main_slot)  # One has the big picture back
        self.assertFalse(self.sessions.pip_open())
        self.assertNotIn(("stop",), self.live.calls)
        self.assertEqual(self.controller._channel, CHANNELS[0])

    def test_a_refused_film_leaves_the_channel_it_would_replace_playing(self):
        # Home allows one stream; another provider's channel plays large when Home's film is
        # chosen in the list, and a recording takes Home's stream before the film's link.
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 1}
        live = self.controller.live
        self.controller.tune(BACKUP_FOUR, group_key="10", channels=[BACKUP_FOUR])
        self.ready("http://backup/4")
        self.assertTrue(wait_until(lambda: live.named("start")))
        live.play_pipeline()
        self.controller.play_vod(MOVIE, "movie", play_context())
        self.scheduled_records(1)
        self.ready(FILM_URL)
        self.assertNotIn(FILM_URL, [url for url, _ in self.session.plays])
        self.assertEqual(
            self.toast.messages()[-1], ("Your provider allows 1 stream at a time", "error")
        )
        self.assertEqual(self.budget.holders("Home"), [SCHEDULED])
        self.assertNotIn(("stop",), live.calls)  # Four plays on
        self.assertEqual(self.controller._channel, BACKUP_FOUR)


class TitleAfterTitleBesideRecordingTests(_RecordCase):
    """Another title while one plays large and a channel small (kept small for a title from
    the Library): the channel plays on beside it only when its provider has a stream for
    both, every other stream there counted (here with no card to ask on about the
    recording: the count decides)."""

    def setUp(self):
        super().setUp()
        self.start_large(0)  # One, Home's (two streams)
        self.controller.enter_library_playing()
        self.controller.play_vod(BACKUP_FILM, "movie", play_context())  # another provider's
        self.ready(FILM_URL)
        self.assertIs(self.sessions.large(), self.pip_slot)  # the film large, One small
        self.budget.request("Home", 2, purpose=SCHEDULED, queue=False)  # Home's second stream
        self.controller.scheduled_now = lambda: [(SCHEDULED, "Three", 5.0, SCHEDULED_CHANNEL)]

    def test_a_title_of_the_channels_provider_closes_it_when_a_recording_holds_the_rest(self):
        self.controller.play_vod(FERRY, "movie", play_context())  # Home's, as One
        self.assertTrue(self.sessions.pip_open())  # until its link comes
        self.ready(FERRY["cmd"])
        self.assertEqual(
            self.toast.messages()[-1],
            ("Closed One to play Night Ferry: Home allows 2 streams", "info"),
        )
        self.assertFalse(self.sessions.pip_open())
        self.live.released.emit()  # One let go: the film opens
        self.assertEqual(self.pip_session.plays[-1][0], FERRY["cmd"])
        self.assertEqual(sorted(self.budget.holders("Home")), ["pip", SCHEDULED])

    def test_the_films_next_closes_it_too(self):
        films = [BACKUP_FILM, FERRY]
        self.controller.play_vod(BACKUP_FILM, "movie", play_context(genre_items=films))
        self.ready(FILM_URL)
        self.transport.nextRequested.emit()  # Night Ferry, Home's
        self.assertEqual(self.requested()[-1], "Night Ferry")
        self.ready(FERRY["cmd"])
        self.assertFalse(self.sessions.pip_open())
        self.live.released.emit()
        self.assertEqual(sorted(self.budget.holders("Home")), ["pip", SCHEDULED])


class PhoneStreamTests(_RecordCase):
    """2.8.12: what a phone's Watch plays holds one of its provider's streams, as the large
    picture's own play does, until the TV plays again: a scheduled recording coming due
    meanwhile finds none free. A player outside QiTV (VLC) holds none: QiTV can't tell what it
    does (the owner)."""

    def setUp(self):
        super().setUp()
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 1}
        self.launched = []

    def launch(self, target, url):
        self.launched.append(url)
        return True, ""

    def target(self, index):
        from ui.link_lanes import Target

        channel = CHANNELS[index]
        return Target(channel, "live", channel["name"], group_key="10")

    def watch_on_phone(self, index, launch=None):
        """Channel `index` handed to a phone (nothing plays here before)."""
        self.controller.play_elsewhere(launch or self.launch, self.target(index))
        self.ready(f"http://stream/{CHANNELS[index]['id']}")

    def scheduled_due(self):
        """RecordingScheduler._attempt's ask: never queued."""
        return self.budget.request("Home", 1, purpose="sched:a@1", queue=False)

    def test_a_scheduled_recording_finds_no_stream_while_a_phone_watches(self):
        self.watch_on_phone(1)
        self.assertEqual(self.launched, ["http://stream/2"])
        self.assertEqual(self.budget.holders("Home"), ["main"])
        self.assertEqual(self.scheduled_due(), DENIED)

    def test_the_tv_playing_again_takes_that_stream_over(self):
        self.watch_on_phone(1)
        self.start_large(2)
        self.assertEqual(self.budget.holders("Home"), ["main"])  # one stream, the TV's
        self.assertEqual(self.controller.live.named("start")[-1][0], "http://stream/3")

    def test_a_newer_phone_watch_holds_one_in_its_place(self):
        self.watch_on_phone(1)
        self.watch_on_phone(2)
        self.assertEqual(self.launched, ["http://stream/2", "http://stream/3"])
        self.assertEqual(self.budget.holders("Home"), ["main"])

    def test_one_that_failed_to_start_holds_none(self):
        self.watch_on_phone(1, launch=lambda target, url: (False, "The phone left."))
        self.assertEqual(self.budget.holders("Home"), [])

    def test_a_player_outside_qitv_holds_none(self):
        self.watch_on_phone(1)
        self.controller._play_external(
            self.target(2), "http://stream/3", lambda url, **_: (True, "")
        )
        self.ready("http://stream/3")
        self.assertEqual(self.budget.holders("Home"), [])  # VLC: what it does is its own

    def test_a_recordings_file_holds_none(self):
        from ui.link_lanes import Target

        recording = {"path": "/rec/a.ts", "_recording": True, "name": "A"}
        target = Target(recording, "movies", "A", local=True)
        self.controller.play_elsewhere(self.launch, target, recordings=True)
        self.assertEqual(self.launched[-1], "file:///rec/a.ts")
        self.assertEqual(self.budget.holders("Home"), [])


class RecordGuardWiringTests(_RecordCase):
    """Task 14: a provider with no known limit that closes the recording's stream as
    another opens: the other stops, and the provider allows one for the run."""

    def test_the_stand_in_stops_when_the_recording_breaks(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "M3U"}
        recording = self.record_large(0)
        stand_in = self.leave_for(1)
        recording.timelineChanged.emit({"reconnecting": True})
        self.assertEqual(stand_in.calls[-1], ("stop",))
        self.assertEqual(self.budget.cap("Home", None), 1)
        self.assertIn(
            ("Your provider allows no other stream while One records", "error"),
            self.toast.messages(),
        )
        self.assertTrue(recording.recording())


class StopTests(_RecordCase):
    """2.6: Stop (■, X, the phone's): every picture stops and nothing streams; a recording goes
    on in the background; Play plays what was stopped again."""

    def overlays(self, column):
        overlays = super().overlays(column)
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.notice = StoppedNotice(self.host)
        overlays.stopped_notice = self.notice
        return overlays

    def test_stop_stops_both_pictures_and_says_so(self):
        self.start_large(0)
        small = self.open_small(CHANNELS[1])
        self.controller.handle(Action.STOP)
        self.assertEqual(self.live.calls[-1], ("stop",))
        self.assertEqual(small.live.calls[-1], ("stop",))
        self.assertFalse(self.sessions.pip_open())
        self.assertTrue(self.notice.isVisibleTo(self.host))
        self.assertEqual(self.notice.text(), "Stopped")

    def test_play_plays_the_channel_again(self):
        self.start_large(0)
        self.controller.handle(Action.STOP)
        self.live.released.emit()
        links = len(self.catalog.links)
        self.controller.handle(Action.PLAY_PAUSE)
        self.assertEqual(len(self.catalog.links), links + 1)
        self.assertEqual(self.requested()[-1], "One")
        self.assertTrue(self.notice.isHidden())

    def test_the_pills_button_plays_again(self):
        self.start_large(0)
        self.controller.handle(Action.STOP)
        self.notice.keepWatching.emit()
        self.assertEqual(self.requested()[-1], "One")

    def test_a_film_plays_again_too(self):
        self.controller.play_vod(MOVIE, "movie", play_context())
        self.ready("http://vod/heat.mkv")
        self.controller.handle(Action.STOP)
        self.controller.handle(Action.PLAY_PAUSE)
        self.assertEqual(self.requested()[-1], "Heat")

    def test_a_recording_goes_on_in_the_background(self):
        recording = self.record_large(0)
        self.controller.handle(Action.STOP)
        self.assertNotIn(("stop",), self.since_recording(recording))
        self.assertEqual([s.name for s in self.sessions.background()], ["main"])

    def test_with_only_the_small_picture_play_plays_its_channel_again(self):
        self.open_small(CHANNELS[1])
        self.controller.handle(Action.STOP)
        self.assertFalse(self.sessions.pip_open())
        self.assertTrue(self.notice.isVisibleTo(self.host))
        links = len(self.catalog.links)
        self.controller.handle(Action.PLAY_PAUSE)
        self.assertEqual(len(self.catalog.links), links + 1)
        self.assertEqual(self.requested()[-1], "Two")
        self.assertTrue(self.notice.isHidden())

    def test_with_nothing_playing_stop_does_nothing(self):
        self.controller.handle(Action.STOP)
        self.assertTrue(self.notice.isHidden())

    def test_another_choice_takes_the_pill_away(self):
        self.start_large(0)
        self.controller.handle(Action.STOP)
        self.tune(1)
        self.assertTrue(self.notice.isHidden())


class StopTileTests(MultiviewCase):
    def test_stop_on_an_empty_grid_offers_nothing_to_play_again(self):
        host = QWidget()
        host.resize(1280, 720)
        notice = StoppedNotice(host)
        self.controller.overlays.stopped_notice = notice
        self.v()
        self.assertTrue(self.controller.multiview_shown())
        self.controller.handle(Action.STOP)
        self.assertFalse(self.controller.multiview_shown())
        self.assertTrue(notice.isHidden())


class RecordingTileTests(MultiviewCase):
    def setUp(self):
        super().setUp()
        self.sessions.set_slot_factory(self.make_slot)

    def test_leaving_the_grid_keeps_a_recording_tile(self):
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 4}
        self.start_large(0)
        self.v()
        t2 = self.pick_in("t2", CHANNELS[2], "http://stream/3")
        t3 = self.pick_in("t3", CHANNELS[3], "http://stream/4")
        self.assertTrue(t2.live.start_recording("/tmp/x.ts"))
        self.grid_frame.focusRequested.emit("main")
        self.v()
        self.assertIs(self.sessions.small(), t3)  # focused just before
        self.assertNotIn(
            ("stop",), t2.live.calls[t2.live.calls.index(("start_recording", "/tmp/x.ts")) :]
        )
        self.assertEqual([s.name for s in self.sessions.background()], ["t2"])
        self.assertTrue(self.sessions.muted("t2"))

    def test_a_recording_tile_left_in_the_background_takes_the_full_buffer(self):
        # 2.8 (review of 2.6): it kept its small tile buffer, also once brought back large.
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 4}
        self.start_large(0)
        self.v()
        t2 = self.pick_in("t2", CHANNELS[2], "http://stream/3")
        self.pick_in("t3", CHANNELS[3], "http://stream/4")
        self.assertTrue(t2.live.start_recording("/tmp/x.ts"))
        self.grid_frame.focusRequested.emit("main")
        self.assertEqual(t2.live.resizes[-1], 64 * MIB)
        self.v()
        self.assertEqual([s.name for s in self.sessions.background()], ["t2"])
        self.assertEqual(t2.live.resizes[-1], 256 * MIB)

    def with_question(self):
        self.host = QWidget()
        self.host.resize(1280, 720)
        self.question = QuestionCard(self.host)
        self.controller.overlays.question = self.question

    def test_a_tile_onto_a_channel_recording_on_schedule_asks_for_its_stream(self):
        # 2.9.7 release review M1: a tile never plays a recording's session, so it needs a
        # stream of its own: asked, as in 2.9.6, not "no stream to spare".
        self.with_question()
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 1}
        ticket = self.budget.request("Home", 1, purpose=SCHEDULED, queue=False)
        self.assertIsNotNone(ticket)
        self.controller.scheduled_now = lambda: [(SCHEDULED, "Three", 5.0, SCHEDULED_CHANNEL)]
        self.controller.stop_scheduled = lambda name: None
        self.controller.lendable_scheduled = lambda channel, provider: True
        self.v()
        links = len(self.catalog.links)
        self.tune(2)
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertEqual(
            self.question.question(), "No stream is free: Three is recording. Stop the recording?"
        )
        self.assertEqual(len(self.catalog.links), links)
        self.budget.release(ticket)

    def test_watch_on_one_a_tile_records_gives_that_tile_the_focus(self):
        # 2.9.7 release review M2: Watch showed the player page and changed nothing.
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 4}
        self.start_large(0)
        self.v()
        self.pick_in("t2", CHANNELS[2], "http://stream/3")
        self.grid_frame.focusRequested.emit("main")
        self.assertEqual(self.sessions.large().name, "main")
        self.controller.scheduled_host = lambda name: "t2" if name == "sched:x@1" else None
        self.controller.go_back_to_recording("sched:x@1")
        self.assertTrue(self.controller.multiview_shown())
        self.assertEqual(self.sessions.large().name, "t2")

    def test_the_small_role_tiles_recording_survives_leaving(self):  # Stage C review I1
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 4}
        self.start_large(0)
        self.v()
        self.pick_in("t2", CHANNELS[2], "http://stream/3")
        self.pick_in("pip", CHANNELS[3], "http://stream/4")
        self.grid_frame.focusRequested.emit("main")
        small = self.sessions.other()
        self.assertTrue(small.live.start_recording("/tmp/x.ts"))
        self.controller.stop_for_library()  # leave_multiview(keep_pip=False)
        tail = small.live.calls[small.live.calls.index(("start_recording", "/tmp/x.ts")) :]
        self.assertNotIn(("stop",), tail)
        self.assertIn(small, self.sessions.background())
        self.assertNotIn(self.sessions.other(), self.sessions.background())
        self.assertIsNot(self.sessions.other(), self.sessions.large())

    def test_a_recording_tiles_channel_change_asks_first(self):
        self.with_question()
        self.start_large(0)
        recording = self.controller.live
        self.assertTrue(recording.start_recording("/tmp/x.ts"))
        self.v()
        links = len(self.catalog.links)
        self.tune(1)
        self.assertEqual(
            self.question.question(), "One is recording in this tile. Stop the recording?"
        )
        self.assertEqual(len(self.catalog.links), links)
        self.controller.handle(Action.SEEK_FWD)
        self.controller.handle(Action.OK)
        self.assertFalse(recording.recording())
        self.assertEqual(self.requested()[-1], "Two")

    def test_a_recording_tiles_close_asks_first(self):
        self.with_question()
        self.catalog.current_provider = lambda: {"name": "Home", "type": "STB", "max_streams": 4}
        self.start_large(0)
        self.v()
        t2 = self.pick_in("t2", CHANNELS[2], "http://stream/3")
        self.assertTrue(t2.live.start_recording("/tmp/x.ts"))
        self.grid_frame.focusRequested.emit("main")
        self.grid.close_tile("t2")
        self.assertTrue(self.question.isVisibleTo(self.host))
        self.assertTrue(t2.live.running)
        self.controller.handle(Action.ESCAPE)  # keep recording
        self.assertTrue(t2.live.recording())
        self.grid.close_tile("t2")
        self.controller.handle(Action.SEEK_FWD)
        self.controller.handle(Action.OK)
        self.assertEqual(t2.live.calls[-1], ("stop",))

    def test_a_background_player_is_no_tile(self):
        self.start_large(0)
        self.assertTrue(self.controller.live.start_recording("/tmp/x.ts"))
        self.play(1)
        stand_in = self.controller.live
        self.assertTrue(wait_until(lambda: len(stand_in.named("start")) == 1))
        stand_in.play_pipeline()
        self.v()
        self.assertEqual(self.grid.names(), ["b1", "pip", "t2", "t3"])


if __name__ == "__main__":
    unittest.main()
