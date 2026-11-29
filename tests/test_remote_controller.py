import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtTest import QTest
from test_tv_window import WindowCase, wait_until
from timer_fixtures import pause

from services.navigation import SETTINGS_ROW
from services.remote.protocol import (
    Answered,
    CaptionsLanguage,
    CaptionsModel,
    CaptionsSwitch,
    CaptionsTranslate,
    CastTo,
    Closed,
    CloseSearch,
    Code,
    Get,
    Held,
    Opened,
    OpenItem,
    Paired,
    Position,
    Press,
    Query,
    QuitQiTV,
    RecAct,
    RefreshLists,
    Status,
    StoreSaved,
    ToTv,
    TrackPick,
    WatchHere,
)
from services.search import Hit
from ui import quit_reason, remote_controller
from ui.keymap import Action
from ui.library.search_session import SearchSession
from ui.link_lanes import Target
from ui.remote_controller import PHONE_GONE_TEXT
from ui.stream_question import ScheduledRecording


class RemoteDispatchTests(WindowCase):
    def remote(self):
        return self.window.remote

    def test_arrow_moves_like_keyboard_in_drawer(self):
        self.show()
        drawer = self.wait_for_drawer()  # no last channel: the drawer opens on the groups
        self.remote().fire("ok")  # into the highlighted group, as Enter does

        def on_an_item():
            node = drawer.highlighted()
            return node is not None and node.layer == "item"

        self.assertTrue(wait_until(on_an_item))
        self.assertEqual(drawer.highlighted().title, "Channel 1")
        self.remote().fire("down")
        self.assertTrue(wait_until(lambda: drawer.highlighted().title == "Channel 2"))
        QTest.keyClick(self.window, Qt.Key.Key_Up)  # the keyboard agrees on where it is
        self.assertTrue(wait_until(lambda: drawer.highlighted().title == "Channel 1"))

    def test_volume_in_library_stays_in_library(self):
        self.show()
        self.window.screens.open_library("movies")
        self.assertTrue(wait_until(self.window.screens.library_shown))
        controller = self.window.controller
        with mock.patch.object(controller, "handle", wraps=controller.handle) as handle:
            self.remote().fire("volup")
        handle.assert_called_once_with(Action.VOL_UP, "")
        self.assertTrue(self.window.screens.library_shown())

    def test_channel_in_library_returns_to_tv(self):
        self.show()
        self.window.screens.open_library("movies")
        self.assertTrue(wait_until(self.window.screens.library_shown))
        self.remote().fire("chdown")
        self.assertTrue(wait_until(lambda: not self.window.screens.library_shown()))

    def test_an_open_menu_takes_the_buttons_and_a_screen_closes_it_first(self):  # 2.13.1
        from ui.overlays.popup_menu import Menu

        self.show()
        self.wait_for_drawer()
        menu, chosen = self.window.popup_menu, []
        entries = Menu()
        entries.add("First", lambda: chosen.append("first"))
        entries.add("Second", lambda: chosen.append("second"))
        menu.open(entries, at=self.window.host.mapToGlobal(QPoint(200, 150)))
        controller = self.window.controller
        with mock.patch.object(controller, "handle", wraps=controller.handle) as handle:
            self.remote().fire("chdown")  # the menu's: its next entry, no zap under it
            self.assertEqual(menu.current().text, "Second")
            self.remote().fire("volup")  # the sound's goes on
        handle.assert_called_once_with(Action.VOL_UP, "")
        self.assertTrue(menu.shown())
        self.remote().fire("movies")  # a screen: the menu goes first, nothing chosen
        self.assertFalse(menu.shown())
        self.assertEqual(chosen, [])
        self.assertTrue(wait_until(self.window.screens.library_shown))

    def test_pip_closes_the_small_picture_whatever_the_tv_shows(self):
        self.show()
        self.wait_for_drawer()  # the channel list is open: P there opens its highlighted channel
        controller = self.window.controller
        with (
            mock.patch.object(controller, "pip_shown", return_value=True),
            mock.patch.object(controller, "close_pip") as close,
            mock.patch.object(controller, "handle") as handle,
        ):
            self.remote().fire("pip")
        close.assert_called_once_with()
        handle.assert_not_called()

    def test_pip_opens_as_the_p_key_while_none_is_open(self):
        self.show()
        controller = self.window.controller
        with mock.patch.object(controller, "handle") as handle:
            self.remote().fire("pip")
        handle.assert_called_once_with(Action.PIP, "")

    def test_fullscreen_brings_qitv_forward_first_from_the_background(self):
        """macOS ignores a fullscreen change asked of a window in the background (the phone's
        button while another app is in front): QiTV comes forward, then changes."""
        window = self.window
        active = [False]
        with (
            mock.patch("ui.tv_window.app_active", side_effect=lambda: active[0]),
            mock.patch.object(window, "activateWindow") as activate,
            mock.patch.object(window, "toggle_fullscreen") as toggle,
        ):
            self.remote().fire("fullscreen")
            activate.assert_called_once()
            toggle.assert_not_called()  # not yet: macOS would drop it
            active[0] = True
            self.assertTrue(wait_until(lambda: toggle.called))
        toggle.assert_called_once()

    def test_fullscreen_from_the_background_changes_even_if_qitv_stays_behind(self):
        window = self.window
        with (
            mock.patch("ui.tv_window.app_active", return_value=False),
            mock.patch.object(window, "activateWindow"),
            mock.patch.object(window, "toggle_fullscreen") as toggle,
        ):
            self.remote().fire("fullscreen")
            self.assertTrue(wait_until(lambda: toggle.called, timeout_ms=3000))
        toggle.assert_called_once()

    def test_fullscreen_in_front_changes_at_once(self):
        window = self.window
        with (
            mock.patch("ui.tv_window.app_active", return_value=True),
            mock.patch.object(window, "activateWindow") as activate,
            mock.patch.object(window, "toggle_fullscreen") as toggle,
        ):
            self.remote().fire("fullscreen")
        toggle.assert_called_once()
        activate.assert_not_called()

    def test_movies_and_tv_screens(self):
        self.show()
        self.remote().fire("movies")
        self.assertTrue(wait_until(self.window.screens.library_shown))
        self.assertEqual(self.window.library_controller.section, "movies")
        self.remote().fire("tv")
        self.assertTrue(wait_until(lambda: not self.window.screens.library_shown()))

    def test_tv_leaves_the_guide_for_the_picture(self):
        """The phone's TV from the TV's guide (or its channel list): back to the picture, as
        Back does; it only left the Library before."""
        self.open_first_channel()
        controller = self.window.controller
        self.remote().fire("guide")
        self.assertTrue(wait_until(lambda: controller.key_context() == "guide"))
        self.remote().fire("tv")
        self.assertTrue(wait_until(lambda: controller.key_context() == "player"))

    def test_tv_closes_settings_from_any_of_its_layers(self):
        """The phone's TV over Settings opened from the channel list, in a layer of it with the
        keys on its rows: Settings goes at once (its Esc goes one layer up), the list does
        not come back, the picture shows."""
        self.show()
        drawer = self.wait_for_drawer()
        controller = self.window.controller
        self.window.menus.on_drawer_action(SETTINGS_ROW)
        settings = self.window.settings_drawer
        for key in (Qt.Key.Key_Down, Qt.Key.Key_Down, Qt.Key.Key_Right):  # Playback's rows
            QTest.keyClick(self.window, key)
        for _ in range(len(settings._right_rows())):
            if settings.focused_row().key == "autoplay":
                break
            QTest.keyClick(self.window, Qt.Key.Key_Down)
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # its layer
        self.assertEqual(settings.path(), ("playback", "autoplay"))
        self.assertEqual(settings.focus_side(), "right")
        self.remote().fire("tv")
        self.assertFalse(self.window.settings.visible())
        self.assertFalse(drawer.isVisible())
        self.assertEqual(controller.key_context(), "player")

    def test_a_press_from_another_thread_reaches_the_gui(self):
        self.show()
        self.wait_for_drawer()
        fired = []
        self.remote().fire = fired.append  # what a press turns into
        bridge = self.remote().bridge
        thread = threading.Thread(target=bridge.post, args=(Press("s1", "ok", True, 1),))
        thread.start()
        thread.join()
        self.assertTrue(wait_until(lambda: fired == ["ok"]))


class RemoteEventTests(WindowCase):
    def deliver(self, event):
        self.window.remote.bridge.post(event)
        pause(10)

    def test_remote_off_by_default_starts_nothing(self):
        self.window.remote.apply_config()
        self.assertIsNone(self.window.remote.hub)

    def test_store_saved_persists_config(self):
        data = {"version": 1, "enabled": False, "devices": [], "relay": True}
        self.deliver(StoreSaved(data))
        self.assertEqual(self.window.config_manager.remote, data)
        saved = json.loads(Path(self.window.config_manager.config_path).read_text())
        self.assertEqual(saved["remote"], data)

    def test_devices_and_code_and_status_signals(self):
        got = {}
        remote = self.window.remote
        remote.devicesChanged.connect(lambda devices: got.setdefault("devices", devices))
        remote.codeChanged.connect(lambda url: got.setdefault("code", url))
        remote.statusChanged.connect(lambda status: got.setdefault("status", status))
        device = {"id": "d1", "name": "Phone A", "paired_at": 1.0, "last_used": 2.0, "keys": []}
        self.deliver(StoreSaved({"version": 1, "devices": [device]}))
        self.deliver(Code("http://192.168.1.20:5384/#1.-.a.b"))
        self.deliver(Status("http://192.168.1.20:5384/", "off"))
        self.assertEqual(got["devices"], [{"id": "d1", "name": "Phone A", "last_used": 2.0}])
        self.assertEqual(got["code"], "http://192.168.1.20:5384/#1.-.a.b")
        self.assertEqual(got["status"], {"home_url": "http://192.168.1.20:5384/", "relay": "off"})

    def test_paired_toast(self):
        self.deliver(Paired("s1", "d1", "Phone A"))
        self.assertIn(("Phone A can now control QiTV", "info"), self.toasts)

    def test_closed_drops_the_hold(self):
        fired = []
        remote = self.window.remote
        remote.fire = fired.append
        self.deliver(Press("s1", "down", True, 1))
        self.deliver(Closed("s1", "d1"))
        pause(700)
        self.assertEqual(fired, ["down"])

    def test_hold_repeats_on_the_gui_thread(self):
        fired = []
        remote = self.window.remote
        remote.fire = fired.append
        alive = QTimer()  # the phone's keep-alive while the button is down
        alive.setInterval(100)
        alive.timeout.connect(lambda: remote.bridge.post(Held("s1")))
        self.deliver(Press("s1", "down", True, 1))
        alive.start()
        pause(530)  # one press, then from 400 ms one every 40 ms
        alive.stop()
        remote.bridge.post(Press("s1", "down", False, 5))
        self.assertTrue(wait_until(lambda: len(fired) >= 5))
        pause(200)
        # Where the phone let go, however late this machine's timers ran: overshoot steps back.
        self.assertEqual(fired.count("down") - fired.count("up"), 5)
        self.assertTrue(set(fired) <= {"down", "up"})


class ReviewFixControllerTests(WindowCase):
    def deliver(self, event):
        self.window.remote.bridge.post(event)
        pause(10)

    def test_store_saved_keeps_the_settings_switches(self):
        device = {"id": "d1", "name": "Phone A", "paired_at": 1.0, "last_used": 2.0, "keys": []}
        self.window.config_manager.remote = {
            "version": 1,
            "enabled": True,
            "relay": False,
            "relay_url": "https://relay.example",
        }
        self.deliver(
            StoreSaved(
                {
                    "version": 1,
                    "enabled": False,
                    "relay": True,
                    "relay_url": "https://remote.qitv.app",
                    "devices": [device],
                }
            )
        )
        saved = self.window.config_manager.remote
        self.assertEqual((saved["enabled"], saved["relay"]), (True, False))
        self.assertEqual(saved["relay_url"], "https://relay.example")
        self.assertEqual(saved["devices"], [device])

    def test_turning_it_off_never_waits_for_its_close_but_quitting_does_briefly(self):
        # Settings or Quit froze the window for up to 4 s while a phone was sent a film.
        remote, hub = self.window.remote, mock.Mock()
        remote.hub = hub
        remote.shutdown()
        hub.stop_soon.assert_called_once_with()
        hub.stop.assert_not_called()  # stop() waits for the close
        self.assertIsNone(remote.hub)
        remote.wait_stopped(4.0)  # the window's close, step 3
        hub.stop_soon.return_value.join.assert_called_once_with(4.0)
        remote.wait_stopped(4.0)  # once
        hub.stop_soon.return_value.join.assert_called_once_with(4.0)

    def test_removal_toast_waits_for_the_hub(self):
        from unittest import mock as _mock

        device = {"id": "d1", "name": "Phone A", "paired_at": 1.0, "last_used": 2.0, "keys": []}
        self.window.config_manager.remote = {"version": 1, "devices": [device]}
        self.window.remote.apply_config = lambda: None
        self.window.remote._names_from(self.window.config_manager.remote)
        self.window.remote.hub = _mock.Mock()
        self.addCleanup(setattr, self.window.remote, "hub", None)
        self.window.remote.remove_device("d1")
        self.assertNotIn(("Phone A can no longer control QiTV", "info"), self.toasts)
        self.deliver(StoreSaved({"version": 1, "devices": []}))
        self.assertIn(("Phone A can no longer control QiTV", "info"), self.toasts)


if __name__ == "__main__":
    unittest.main()


class FailedStartTests(WindowCase):
    """A remote whose start failed (its port taken, say): its hub was kept, so every change
    went to a hub with no thread and was lost."""

    DEVICE = {"id": "d1", "name": "Phone A", "paired_at": 1.0, "last_used": 2.0, "keys": []}

    def failed_hub(self):
        remote, config = self.window.remote, self.window.config_manager
        config.remote = {"version": 1, "enabled": True, "relay": False, "devices": [self.DEVICE]}
        self.addCleanup(setattr, remote, "hub", None)
        taken = OSError(98, "Address already in use")
        with mock.patch("services.remote.server.start_home_door", side_effect=taken):
            remote.apply_config()
            hub = remote.hub
            self.assertTrue(hub.ready.wait(5))
            self.assertTrue(wait_until(lambda: not hub.running))
        return hub

    def test_a_change_after_a_failed_start_starts_the_remote_again(self):
        failed = self.failed_hub()
        remote = self.window.remote
        self.window.config_manager.remote = {**self.window.config_manager.remote, "relay": True}
        with mock.patch("services.remote.hub.RemoteHub") as hub:
            remote.apply_config()  # Settings' relay switch
        self.assertIsNot(remote.hub, failed)
        hub.return_value.start.assert_called_once()
        self.assertIs(hub.return_value.start.call_args.args[0]["relay"], True)

    def test_a_phone_removed_after_a_failed_start_goes_from_the_settings(self):
        self.failed_hub()
        remote = self.window.remote
        remote._names_from(self.window.config_manager.remote)
        remote.remove_device("d1")
        self.assertEqual(self.window.config_manager.remote["devices"], [])
        self.assertIn(("Phone A can no longer control QiTV", "info"), self.toasts)

    def test_phone_remote_in_the_menu_tries_a_failed_remote_again(self):
        failed = self.failed_hub()
        with (
            mock.patch("services.remote.hub.RemoteHub") as hub,
            mock.patch.object(self.window.pair_overlay, "open") as pairing,
        ):
            self.window.open_phone_remote()
        self.assertIsNot(self.window.remote.hub, failed)
        hub.return_value.start.assert_called_once()
        pairing.assert_called_once()


class PhoneQuestionTests(WindowCase):
    """2.6: the phone's Watch with no stream free asks on that phone (QiTV's words); its
    answer reaches the TV, a stale or a gone phone's answers keep the recording."""

    def connect(self):
        remote = self.window.remote
        self.hub = mock.Mock()
        remote.hub = self.hub
        self.addCleanup(setattr, remote, "hub", None)
        remote._phones.add("s8")
        self.addCleanup(remote._phones.discard, "s8")

    def sent(self, kind):
        calls = self.hub.send.call_args_list
        return [c.args[1] for c in calls if c.args[0] == "s8" and c.args[1]["t"] == kind]

    def ask(self):
        self.connect()
        self.window.controller.phoneAsked.emit("s8", "Q?", "Stop recording", "Keep recording")
        [ask] = self.sent("ask")
        return ask

    def test_a_question_goes_to_the_phone_that_asked(self):
        ask = self.ask()
        self.assertEqual(
            (ask["text"], ask["yes"], ask["no"]), ("Q?", "Stop recording", "Keep recording")
        )
        self.assertIsInstance(ask["id"], int)

    def test_its_answer_reaches_the_tv_once(self):
        ask = self.ask()
        controller = self.window.controller
        with mock.patch.object(controller, "answer_phone") as answer:
            self.window.remote.bridge.post(Answered("s8", ask["id"] + 1, True))  # stale
            self.window.remote.bridge.post(Answered("s8", ask["id"], True))
            self.window.remote.bridge.post(Answered("s8", ask["id"], False))  # once
            self.assertTrue(wait_until(lambda: answer.called))
            pause(50)
        answer.assert_called_once_with(True)

    def test_keep_recording_tells_the_phone_nothing_opened(self):
        ask = self.ask()
        with mock.patch.object(self.window.controller, "answer_phone"):
            self.window.remote.bridge.post(Answered("s8", ask["id"], False))
            self.assertTrue(wait_until(lambda: self.sent("play")))
        self.assertEqual(self.sent("play"), [{"t": "play", "failed": True, "why": "recording"}])

    def test_a_phone_that_leaves_keeps_the_recording(self):
        self.ask()
        with mock.patch.object(self.window.controller, "answer_phone") as answer:
            self.window.remote.bridge.post(Closed("s8", None))
            self.assertTrue(wait_until(lambda: answer.called))
        answer.assert_called_once_with(False)

    def test_a_question_settled_on_the_tv_closes_on_the_phone(self):
        ask = self.ask()
        self.window.controller.phoneSettled.emit("s8")
        self.assertEqual(self.sent("unask"), [{"t": "unask", "id": ask["id"]}])
        # A newer question (the TV's, another phone's) stands for it: nothing opens there,
        # and the phone says so instead of "Opening on this phone…".
        self.assertEqual(self.sent("play"), [{"t": "play", "failed": True, "why": "elsewhere"}])

    def test_an_answered_question_closes_without_more(self):
        ask = self.ask()
        with mock.patch.object(self.window.controller, "answer_phone") as answer:
            answer.side_effect = lambda yes: self.window.controller.phoneSettled.emit("s8")
            self.window.remote.bridge.post(Answered("s8", ask["id"], True))
            self.assertTrue(wait_until(lambda: answer.called))
        self.assertEqual((self.sent("unask"), self.sent("play")), ([], []))

    def test_the_rec_line_goes_back_or_stops(self):
        self.connect()
        controller = self.window.controller
        with (
            mock.patch.object(controller, "go_back_to_recording") as back,
            mock.patch.object(controller, "stop_background_recording") as stop,
        ):
            self.window.remote.bridge.post(RecAct("s8", "b1", "back"))
            self.window.remote.bridge.post(RecAct("s8", "b2", "stop"))
            self.assertTrue(wait_until(lambda: stop.called))
        back.assert_called_once_with("b1")
        stop.assert_called_once_with("b2")

    def cast_controls(self):  # 2.8: one device found, nothing cast yet
        controls = mock.Mock()
        controls.menu_entries.return_value = [("This computer", "", True), ("Den", "Den", False)]
        controls.device.return_value = None
        return controls

    def test_the_phone_lists_the_devices_to_cast_to(self):  # 2.8
        self.connect()
        controls = self.cast_controls()
        with mock.patch.object(self.window.controller, "cast_controls", return_value=controls):
            self.window.remote.bridge.post(Get("s8", "cast", "", 0))
            self.assertTrue(wait_until(lambda: self.sent("cast")))
        self.assertEqual(
            self.sent("cast"), [{"t": "cast", "devices": [{"name": "Den", "on": False}], "on": ""}]
        )

    def test_the_phone_hears_when_casting_is_not_available(self):  # 2.8
        self.connect()
        controls = mock.Mock()
        controls.menu_entries.return_value = [("Casting isn't available", None, False)]
        controls.device.return_value = None
        controls.available.return_value = False
        with mock.patch.object(self.window.controller, "cast_controls", return_value=controls):
            self.window.remote.bridge.post(Get("s8", "cast", "", 0))
            self.assertTrue(wait_until(lambda: self.sent("cast")))
        self.assertEqual(self.sent("cast"), [{"t": "cast", "devices": [], "on": "", "off": True}])

    def test_the_phone_casts_and_stops_casting(self):  # 2.8
        self.connect()
        controls = self.cast_controls()
        with mock.patch.object(self.window.controller, "cast_controls", return_value=controls):
            self.window.remote.bridge.post(CastTo("s8", "Den"))
            self.window.remote.bridge.post(CastTo("s8", ""))
            self.assertTrue(wait_until(lambda: controls.stop.called))
        controls.cast_to.assert_called_once_with("Den")
        self.assertEqual(self.hub.broadcast.call_count, 2)  # every phone's list follows

    def test_casting_that_fails_leaves_qitv_running(self):  # 2.8
        self.connect()
        controls = self.cast_controls()
        controls.cast_to.side_effect = RuntimeError("no renderer")
        with (
            mock.patch.object(self.window.controller, "cast_controls", return_value=controls),
            self.assertLogs("ui.remote_controller", "ERROR"),
        ):
            self.window.remote.bridge.post(CastTo("s8", "Den"))
            self.assertTrue(wait_until(lambda: self.hub.broadcast.called))

    def test_watch_asks_on_that_phone(self):
        self.connect()
        asked_on = []

        def play_elsewhere(launch, chosen=None, *, ask_on=None, recordings=False, **_kwargs):
            asked_on.append(ask_on)
            self.assertTrue(recordings)  # 2.8: the TV's recording goes to the phone too
            return True

        with mock.patch.object(
            self.window.controller, "play_elsewhere", side_effect=play_elsewhere
        ):
            self.window.remote.bridge.post(WatchHere("s8"))
            self.assertTrue(wait_until(lambda: asked_on))
        self.assertEqual(asked_on, ["s8"])


class PhoneQuitTests(WindowCase):
    """2.16: the phone's Quit QiTV (its page asked first) quits as QiTV's own Quit does
    (TVWindow.quit_chosen, stubbed here); while channels record, the desktop's question comes
    first, on that phone: Quit stops them and quits, Keep recording keeps QiTV open."""

    def connect(self):
        remote = self.window.remote
        self.hub = mock.Mock()
        remote.hub = self.hub
        self.addCleanup(setattr, remote, "hub", None)
        remote._phones.add("s8")
        self.addCleanup(remote._phones.discard, "s8")
        quitting = mock.patch.object(self.window, "quit_chosen")
        self.quit_chosen = quitting.start()
        self.addCleanup(quitting.stop)

    def sent(self, kind):
        calls = self.hub.send.call_args_list
        return [c.args[1] for c in calls if c.args[0] == "s8" and c.args[1]["t"] == kind]

    def recording(self):
        """A channel recording on schedule (it has no player of its own to stop)."""
        question = self.window.controller._question
        recordings = question._recordings
        scheduled = ScheduledRecording("sched", {"name": "Quayside"}, 1.0)
        question._recordings = lambda: [scheduled]
        self.addCleanup(setattr, question, "_recordings", recordings)

    def quit(self):
        self.window.remote.bridge.post(QuitQiTV("s8"))
        pause(30)

    def test_nothing_recording_quits_as_qitvs_own_quit(self):
        self.connect()
        self.quit()
        self.assertTrue(wait_until(lambda: self.quit_chosen.called))
        self.quit_chosen.assert_called_once_with(quit_reason.PHONE)  # its log says the phone
        self.assertEqual(self.sent("ask"), [])

    def test_while_recording_the_phone_is_asked_first_and_quit_quits(self):
        self.connect()
        self.recording()
        self.quit()
        [ask] = self.sent("ask")
        self.assertEqual((ask["yes"], ask["no"]), ("Quit", "Keep recording"))
        self.assertIn("Quayside", ask["text"])
        self.assertFalse(self.quit_chosen.called)
        self.window.remote.bridge.post(Answered("s8", ask["id"], True))
        self.assertTrue(wait_until(lambda: self.quit_chosen.called))
        self.quit_chosen.assert_called_once_with(quit_reason.PHONE)
        self.assertEqual(self.sent("play"), [])

    def test_keep_recording_keeps_qitv_open_and_says_nothing_more(self):
        self.connect()
        self.recording()
        self.quit()
        [ask] = self.sent("ask")
        self.window.remote.bridge.post(Answered("s8", ask["id"], False))
        pause(50)
        self.assertFalse(self.quit_chosen.called)
        self.assertEqual((self.sent("play"), self.sent("unask")), ([], []))  # not a Watch's

    def test_a_newer_question_closes_it_and_a_phone_that_leaves_keeps_qitv_open(self):
        self.connect()
        self.recording()
        self.quit()
        [ask] = self.sent("ask")
        self.window.controller.phoneSettled.emit("s8")  # the TV's question stands for it
        self.assertEqual(self.sent("unask"), [{"t": "unask", "id": ask["id"]}])
        self.assertEqual(self.sent("play"), [])
        self.quit()
        with mock.patch.object(self.window.controller, "answer_phone") as answer:
            self.window.remote.bridge.post(Closed("s8", None))
            self.assertTrue(wait_until(lambda: answer.called))
        answer.assert_called_once_with(False)
        self.assertFalse(self.quit_chosen.called)


class PhoneTracksTests(WindowCase):
    """2.9: the phone's Subtitles and Sound sheets: the list when one opens and each change
    after it, a pick acting on what plays large only, and AI captions' download question on
    that phone as on the TV (either answer goes for both)."""

    def setUp(self):
        super().setUp()
        remote = self.window.remote
        self.hub = mock.Mock()
        remote.hub = self.hub
        self.addCleanup(setattr, remote, "hub", None)
        remote.apply_config = lambda: None
        self.controls = mock.Mock()
        self.controls.offers.return_value = True
        self.controls.sound_choices.return_value = [(1, "English", True), (2, "Deutsch", False)]
        self.controls.subtitle_choices.return_value = [(3, "English", False)]
        self.controls.captions_choice.return_value = None
        controller = self.window.controller
        patch = mock.patch.object(controller, "track_controls", return_value=self.controls)
        patch.start()
        self.addCleanup(patch.stop)
        remote.bridge.post(Opened("s8", "d8", "home"))
        remote.bridge.post(Opened("s9", "d9", "home"))  # another phone, its sheets closed
        self.addCleanup(remote.bridge.post, Closed("s9", "d9"))
        self.addCleanup(remote.bridge.post, Closed("s8", "d8"))

    def sent(self, kind, sid="s8"):
        calls = self.hub.send.call_args_list
        return [c.args[1] for c in calls if c.args[0] == sid and c.args[1]["t"] == kind]

    def opened(self):
        self.window.remote.bridge.post(Get("s8", "tracks", "", 0))
        self.assertTrue(wait_until(lambda: self.sent("tracks")))
        return self.sent("tracks")[-1]

    def test_a_sheet_gets_the_list_and_each_change_after_it(self):
        message = self.opened()
        self.assertEqual(
            message["sound"],
            [{"id": 1, "name": "English", "on": True}, {"id": 2, "name": "Deutsch", "on": False}],
        )
        self.assertEqual(message["subs"], [{"id": 3, "name": "English", "on": False}])
        self.assertIsInstance(message["of"], int)
        self.controls.sound_choices.return_value = [(1, "English", False), (2, "Deutsch", True)]
        self.assertTrue(wait_until(lambda: len(self.sent("tracks")) == 2))  # the next look
        self.assertEqual(
            self.sent("tracks")[-1]["sound"][1], {"id": 2, "name": "Deutsch", "on": True}
        )
        pause(600)  # nothing changed since: nothing more
        self.assertEqual(len(self.sent("tracks")), 2)
        self.assertEqual(self.sent("tracks", "s9"), [])  # a phone that never asked

    def test_a_closed_sheet_hears_no_more_changes(self):
        self.opened()
        self.window.remote.bridge.post(Get("s8", "tracks_closed", "", 0))
        pause(50)
        self.controls.sound_choices.return_value = [(1, "English", False), (2, "Deutsch", True)]
        pause(700)  # a look came: nothing goes to a phone whose sheet closed
        self.assertEqual(len(self.sent("tracks")), 1)
        self.opened()  # opened again: the list as it is now
        self.assertEqual(self.sent("tracks")[-1]["sound"][1]["on"], True)

    def test_a_pick_acts_on_what_plays_large_and_never_on_what_played_before(self):
        of = self.opened()["of"]
        remote = self.window.remote
        remote.bridge.post(TrackPick("s8", "sound", 2, of))
        remote.bridge.post(TrackPick("s8", "sub", -1, of))
        remote.bridge.post(CaptionsLanguage("s8", "Turkish", of))
        remote.bridge.post(TrackPick("s8", "sound", 1, of + 1))  # a list QiTV never sent
        self.assertTrue(wait_until(lambda: self.controls.choose_caption_language.called))
        self.controls.choose_sound.assert_called_once_with(2)
        self.controls.choose_subtitles.assert_called_once_with(-1)
        self.controls.choose_caption_language.assert_called_once_with("Turkish")
        with mock.patch.object(self.window.controller, "now_playing", return_value=object()):
            remote.bridge.post(TrackPick("s8", "sound", 1, of))  # a zap came meanwhile
            pause(50)
            self.controls.choose_sound.assert_called_once_with(2)
            self.assertNotEqual(self.sent("tracks")[-1]["of"], of)  # the new list went to it

    def test_a_pick_that_fails_leaves_qitv_running(self):
        of = self.opened()["of"]
        self.controls.choose_sound.side_effect = RuntimeError("libVLC")
        with self.assertLogs("ui.remote_controller", "ERROR"):
            self.window.remote.bridge.post(TrackPick("s8", "sound", 2, of))
            self.assertTrue(wait_until(lambda: self.controls.choose_sound.called))

    def captions(self, asking=True):
        captions = self.window.captions
        for name, value in (
            ("asking", asking),
            ("question", ("Download the speech model?", "Download", "Not now")),
        ):
            patch = mock.patch.object(captions, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        answer = mock.patch.object(captions, "answer")
        self.addCleanup(answer.stop)
        return captions, answer.start()

    def test_their_question_asks_on_that_phone_and_its_answer_goes_to_the_tv(self):
        of = self.opened()["of"]
        captions, answer = self.captions()
        self.window.remote.bridge.post(CaptionsSwitch("s8", True, of))
        self.assertTrue(wait_until(lambda: self.sent("ask")))
        self.controls.set_captions.assert_called_once_with(True)
        [ask] = self.sent("ask")
        self.assertEqual(
            (ask["text"], ask["yes"], ask["no"]),
            ("Download the speech model?", "Download", "Not now"),
        )
        self.assertEqual(self.sent("ask", "s9"), [])
        self.window.remote.bridge.post(Answered("s8", ask["id"] + 1, True))  # not this one
        self.window.remote.bridge.post(Answered("s8", ask["id"], True))
        self.assertTrue(wait_until(lambda: answer.called))
        answer.assert_called_once_with(True)
        self.window.remote.bridge.post(Answered("s8", ask["id"], False))  # answered once
        pause(50)
        answer.assert_called_once_with(True)
        self.assertEqual(self.sent("unask"), [])  # it closed its own

    def test_a_speech_model_picked_on_the_phone_asks_its_download_there_too(self):
        of = self.opened()["of"]
        captions, _answer = self.captions()
        self.controls.choose_caption_model.return_value = True
        self.window.remote.bridge.post(CaptionsModel("s8", "large", of))
        self.assertTrue(wait_until(lambda: self.sent("ask")))
        self.controls.choose_caption_model.assert_called_once_with("large")
        self.window.remote.bridge.post(CaptionsModel("s8", "large", of + 1))  # an older list
        pause(50)
        self.controls.choose_caption_model.assert_called_once_with("large")

    def test_a_translation_picked_on_the_phone_is_the_tvs_and_its_question_every_phones(self):
        # 2.10: the translation model's question is QiTV's own (as a language's speech model's):
        # every phone hears it as the TV's state changes, the picking phone once
        of = self.opened()["of"]
        captions, _answer = self.captions()
        self.controls.choose_caption_translation.return_value = True
        with mock.patch.object(captions, "asked_unprompted", return_value=True):
            self.window.remote.bridge.post(CaptionsTranslate("s8", "Turkish", of))
            self.assertTrue(wait_until(lambda: self.controls.choose_caption_translation.called))
            self.controls.choose_caption_translation.assert_called_once_with("Turkish")
            pause(50)
            self.assertEqual(self.sent("ask"), [])  # asked when the TV's state says so
            captions.changed.emit()
            self.assertEqual(len(self.sent("ask")), 1)
            self.assertEqual(len(self.sent("ask", "s9")), 1)
        self.window.remote.bridge.post(CaptionsTranslate("s8", "German", of + 1))  # older
        pause(50)
        self.controls.choose_caption_translation.assert_called_once_with("Turkish")

    def test_answered_on_the_tv_it_closes_on_the_phones(self):
        of = self.opened()["of"]
        captions, answer = self.captions()
        remote = self.window.remote
        remote.bridge.post(CaptionsSwitch("s8", True, of))
        remote.bridge.post(Get("s9", "tracks", "", 0))
        remote.bridge.post(CaptionsSwitch("s9", True, of))  # another phone, while it asks
        self.assertTrue(wait_until(lambda: self.sent("ask", "s9")))
        mine, theirs = self.sent("ask")[0], self.sent("ask", "s9")[0]
        with mock.patch.object(captions, "asking", return_value=False):
            captions.changed.emit()  # answered on the TV's card
        self.assertEqual(self.sent("unask"), [{"t": "unask", "id": mine["id"]}])
        self.assertEqual(self.sent("unask", "s9"), [{"t": "unask", "id": theirs["id"]}])
        answer.assert_not_called()

    def test_a_phone_that_leaves_leaves_the_question_to_the_tv(self):
        of = self.opened()["of"]
        captions, answer = self.captions()
        self.window.remote.bridge.post(CaptionsSwitch("s8", True, of))
        self.assertTrue(wait_until(lambda: self.sent("ask")))
        self.window.remote.bridge.post(Closed("s8", "d8"))
        pause(50)
        answer.assert_not_called()  # the TV's card still asks
        self.assertEqual(self.window.remote._caption_asks, {})

    def test_qitvs_own_question_asks_every_phone_and_one_answer_closes_the_others(self):
        # 2.9: Automatic's 1.7B can't keep up and the 0.6B isn't here: no phone turned
        # anything on, so each one hears the question, its sheets open or not.
        self.opened()
        captions, answer = self.captions()
        with mock.patch.object(captions, "asked_unprompted", return_value=True):
            captions.changed.emit()
            captions.changed.emit()  # asked once
        [mine], [theirs] = self.sent("ask"), self.sent("ask", "s9")
        self.window.remote.bridge.post(Answered("s9", theirs["id"], False))
        self.assertTrue(wait_until(lambda: answer.called))
        answer.assert_called_once_with(False)
        self.assertEqual(self.sent("unask"), [{"t": "unask", "id": mine["id"]}])

    def test_turned_off_or_on_with_the_model_there_nothing_asks(self):
        of = self.opened()["of"]
        self.captions(asking=False)
        self.window.remote.bridge.post(CaptionsSwitch("s8", False, of))
        self.assertTrue(wait_until(lambda: self.controls.set_captions.called))
        self.controls.set_captions.assert_called_once_with(False)
        self.assertEqual(self.sent("ask"), [])


class FakeSearcher(QObject):
    """The remote's SearchSession as the phones' own Search uses it."""

    changed = Signal()

    def __init__(self):
        super().__init__()
        self.query, self.hits, self.searching, self.asked = "", None, False, []

    def set_query(self, text):
        self.query, self.searching = text, True
        self.asked.append(text)

    def land(self, hits):
        self.hits, self.searching = hits, False
        self.changed.emit()

    def clear(self):
        self.query, self.hits, self.searching = "", None, False


class QuietSearchTests(WindowCase):
    """A phone's own Search (the TV's picture stays) answers that phone: two phones searching
    at once each get what their own text finds, one after the other."""

    def setUp(self):
        super().setUp()
        remote = self.window.remote
        self.hub = mock.Mock()
        remote.hub = self.hub
        self.addCleanup(setattr, remote, "hub", None)
        for sid in ("s1", "s2"):
            remote._phones.add(sid)
            self.addCleanup(remote._phones.discard, sid)
        self.searcher = FakeSearcher()
        self.searcher.changed.connect(remote._push_quiet_results)
        remote._title_searcher = self.searcher
        self.addCleanup(setattr, remote, "_title_searcher", None)

    def answers(self, sid):
        """The texts of the results `sid` received, and the titles of the last."""
        sent = [c.args[1] for c in self.hub.send.call_args_list if c.args[0] == sid]
        sent += [c.args[0] for c in self.hub.broadcast.call_args_list]
        found = [m for m in sent if m["t"] == "results"]
        titles = [i["title"] for g in found[-1]["groups"] for i in g["items"]] if found else []
        return [m["q"] for m in found], titles

    def hit(self, title):
        return Hit("P", "movies", title, {"id": title, "name": title})

    def test_two_phones_searching_at_once_each_get_their_own(self):
        remote = self.window.remote
        remote.bridge.post(Query("s1", "dune"))
        remote.bridge.post(Query("s2", "alien"))
        self.assertEqual(self.searcher.asked, ["dune", "alien"])
        self.searcher.land([self.hit("Alien")])
        self.assertEqual(self.answers("s2"), (["alien"], ["Alien"]))
        self.assertEqual(self.answers("s1"), ([], []))  # not another phone's text
        self.assertEqual(self.searcher.asked[-1], "dune")  # its turn now
        self.searcher.land([self.hit("Dune")])
        self.assertEqual(self.answers("s1"), (["dune"], ["Dune"]))
        self.assertEqual(self.answers("s2"), (["alien"], ["Alien"]))

    def test_a_phone_clearing_its_text_leaves_the_others_search(self):
        remote = self.window.remote
        remote.bridge.post(Query("s1", "dune"))
        remote.bridge.post(Query("s2", ""))
        self.assertEqual(self.answers("s2"), ([""], []))
        self.assertEqual(self.answers("s1"), ([], []))
        self.assertEqual(self.searcher.query, "dune")  # still searched for
        self.searcher.land([self.hit("Dune")])
        self.assertEqual(self.answers("s1"), (["dune"], ["Dune"]))

    def test_a_phone_gone_is_searched_for_no_more(self):
        remote = self.window.remote
        remote.bridge.post(Query("s1", "dune"))
        remote.bridge.post(Query("s2", "alien"))
        remote.bridge.post(Closed("s1", "d1"))
        self.searcher.land([self.hit("Alien")])
        self.assertEqual(self.searcher.asked, ["dune", "alien"])


class WatchHereTests(WindowCase):
    """The phone's Watch on this phone: QiTV hands it the link of what the TV plays, or of a
    channel of its own list, as Play in VLC hands one; the TV's stream closed first, so the
    provider counts one. One screen at a time: the TV playing again stops the phone."""

    def connect(self):
        remote = self.window.remote
        self.hub = mock.Mock()
        remote.hub = self.hub
        self.addCleanup(setattr, remote, "hub", None)
        remote._phones.add("s8")
        self.addCleanup(remote._phones.discard, "s8")

    def sent(self, kind):
        calls = self.hub.send.call_args_list
        return [c.args[1] for c in calls if c.args[0] == "s8" and c.args[1]["t"] == kind]

    def plays(self):
        return self.sent("play")

    def hand_off(self, url, gone=False, handle=""):
        """The TV's controller handing `url` on at once, as it does once the link is in."""
        target = Target({"name": "News", "cmd": url}, "live", "News")
        results = []

        def play_elsewhere(launch, chosen=None, **_kwargs):
            if gone:
                self.window.remote._phones.discard("s8")
            results.append(launch(chosen or target, url))
            return True

        controller = self.window.controller
        with (
            mock.patch.object(controller, "play_elsewhere", side_effect=play_elsewhere),
            mock.patch.object(self.window.screens, "notify") as notify,
        ):
            self.window.remote.bridge.post(WatchHere("s8", handle))
            self.assertTrue(wait_until(lambda: results))
        return results[0], notify

    def test_hands_the_phone_the_link_and_the_tv_says_so(self):
        self.connect()
        result, notify = self.hand_off("http://p.test/news.m3u8")
        self.assertEqual(result, (True, ""))
        [play] = self.plays()
        self.assertEqual((play["url"], play["name"]), ("http://p.test/news.m3u8", "News"))
        notify.assert_called_once_with("Playing on the phone")

    def test_a_phone_gone_before_its_link_came(self):
        self.connect()
        result, notify = self.hand_off("http://p.test/news.m3u8", gone=True)
        self.assertEqual(result, (False, PHONE_GONE_TEXT))
        self.assertEqual(self.plays(), [])
        notify.assert_not_called()

    def test_nothing_playing_tells_the_phone(self):
        self.connect()
        self.window.remote.bridge.post(WatchHere("s8"))
        self.assertTrue(wait_until(self.plays))
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True})

    def listed_row(self, index):
        self.open_first_channel()
        self.connect()
        listed = self.window.remote._channel_list("s8")
        listed.channels("", 0, "")
        self.assertTrue(
            wait_until(lambda: self.sent("channels") and self.sent("channels")[-1]["rows"])
        )
        return self.sent("channels")[-1]["rows"][index]

    def test_a_channel_of_the_phones_list_plays_there(self):
        row = self.listed_row(1)
        self.hand_off("http://p.test/two.m3u8", handle=row["id"])
        play = self.plays()[-1]
        self.assertEqual((play["url"], play["name"]), ("http://p.test/two.m3u8", "Channel 2"))

    def test_a_handle_the_phone_never_had(self):
        self.connect()
        self.window.remote.bridge.post(WatchHere("s8", "nope"))
        self.assertTrue(wait_until(self.plays))
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True})

    def test_the_phones_refresh_loads_the_librarys_lists_again(self):  # 2.8
        self.connect()
        controller = self.window.screens.library_controller
        with mock.patch.object(controller, "refresh_lists") as refresh:
            self.window.remote.bridge.post(RefreshLists("s8"))
            self.assertTrue(wait_until(lambda: refresh.called))

    def test_the_librarys_providers_are_asked_and_one_chosen(self):  # 2.16
        self.connect()
        library = self.window.remote._library("s8")
        with (
            mock.patch.object(library, "sources") as sources,
            mock.patch.object(library, "genres") as genres,
        ):
            self.window.remote.bridge.post(Get("s8", "libsources", "", 0, n=2))
            self.window.remote.bridge.post(
                Get("s8", "genres", "", 1, "series", "", "x", "", 4, "gkey")
            )
            self.assertTrue(wait_until(lambda: genres.called))
        sources.assert_called_once_with(2)
        genres.assert_called_once_with("series", 1, "x", 4, "gkey")

    def test_a_phone_that_chose_comes_back_to_its_own_choice(self):  # 2.16
        remote, window = self.window.remote, self.window
        for sid in ("s5", "s6"):
            remote._devices[sid] = "d5"
            self.addCleanup(remote._devices.pop, sid, None)
            self.addCleanup(lambda sid=sid: remote._libraries.pop(sid).deleteLater())
        first = remote._library("s5")
        self.assertIs(first.catalog, window.library_catalog)  # the TV Library's, until it chose
        self.assertFalse(first.mine)
        window.config_manager.library_provider_name = "Somewhere"
        own = remote._library_catalog("d5")
        self.assertIsNot(own, window.library_catalog)
        self.assertEqual(own.config.phone_provider_name, "Somewhere")  # from where the TV's is
        self.assertIs(remote._library_catalog("d5"), own)
        again = remote._library("s6")  # the phone slept: another session, the same device
        self.assertIs(again.catalog, own)
        self.assertTrue(again.mine)
        own.config.phone_provider_name = "Elsewhere"  # its choice is never the TV's setting
        self.assertEqual(window.config_manager.library_provider_name, "Somewhere")
        renames = SimpleNamespace(names={"Elsewhere": "Far away"}, of=lambda name: name)
        remote.rename_providers(renames)
        self.assertEqual(own.config.phone_provider_name, "Far away")

    def test_a_title_of_a_provider_the_tvs_library_doesnt_show_opens_at_its_own(self):  # 2.16
        """The phone's Library may show another provider than the TV's: a tap on one of its
        films or series opens it at the provider it came from."""
        from services.provider_ids import with_provider

        self.connect()
        remote = self.window.remote
        library = remote._library("s8")
        controller = self.window.library_controller
        with mock.patch.object(controller, "_activate_item") as activate:
            for kind in ("movie", "series"):
                item = with_provider({"id": f"{kind}9", "name": "Far Away"}, "Elsewhere")
                handle = library.handles.issue("title", (item, kind, None))
                remote.bridge.post(OpenItem("s8", handle))
            self.assertTrue(wait_until(lambda: activate.call_count == 2))
        self.assertEqual(
            [(c.args[1], c.args[2]) for c in activate.call_args_list],
            [("Elsewhere", "movie"), ("Elsewhere", "series")],
        )

    def test_the_phones_refresh_reloads_its_own_choice(self):  # 2.16
        self.connect()
        remote = self.window.remote
        remote._devices["s8"] = "d8"
        self.addCleanup(remote._devices.pop, "s8", None)
        library = remote._library("s8")
        library._browse(remote._library_catalog("d8"))
        controller = self.window.screens.library_controller
        with (
            mock.patch.object(library.catalog, "refresh_sections") as own,
            mock.patch.object(controller, "refresh_lists") as tv,
        ):
            self.window.remote.bridge.post(RefreshLists("s8"))
            self.assertTrue(wait_until(lambda: own.called))
        tv.assert_not_called()

    def test_the_phones_search_done_closes_the_tvs_search(self):
        self.connect()
        screens = self.window.screens
        controller = screens.library_controller
        with (
            mock.patch.object(controller, "close_search") as close,
            mock.patch.object(controller, "refresh_lists") as refresh,
        ):
            with mock.patch.object(screens, "library_shown", return_value=False):
                self.window.remote.bridge.post(CloseSearch("s8"))
                self.window.remote.bridge.post(RefreshLists("s8"))  # after it: it was handled
                self.assertTrue(wait_until(lambda: refresh.called))
            self.assertFalse(close.called)  # no Library on the TV: nothing to close
            with mock.patch.object(screens, "library_shown", return_value=True):
                self.window.remote.bridge.post(CloseSearch("s8"))
                self.assertTrue(wait_until(lambda: close.called))

    def test_back_to_the_tv_tunes_what_the_phone_played(self):
        row = self.listed_row(1)
        self.hand_off("http://p.test/two.m3u8", handle=row["id"])
        with mock.patch.object(self.window.screens, "tune_live") as tune:
            self.window.remote.bridge.post(ToTv("s8"))
            self.assertTrue(wait_until(lambda: tune.called))
        channel = tune.call_args.args[0]
        self.assertEqual(channel["name"], "Channel 2")
        self.assertEqual(self.sent("stop"), [])  # the phone let go itself

    def watch(self, sid, url):
        """Phone `sid`'s Watch of what the TV plays, handed on as the controller's _launch
        hands it: the link to the phone, then `handedOn` once it took it."""
        target = Target({"name": "News", "cmd": url}, "live", "News")
        controller, results = self.window.controller, []

        def play_elsewhere(launch, chosen=None, **_kwargs):
            results.append(launch(chosen or target, url))
            if results[-1][0]:
                controller.handedOn.emit()
            return True

        with (
            mock.patch.object(controller, "play_elsewhere", side_effect=play_elsewhere),
            mock.patch.object(self.window.screens, "notify"),
        ):
            self.window.remote.bridge.post(WatchHere(sid, ""))
            self.assertTrue(wait_until(lambda: results))

    def stops_to(self, sid):
        calls = self.hub.send.call_args_list
        return [c.args[1] for c in calls if c.args[0] == sid and c.args[1]["t"] == "stop"]

    def test_another_phones_watch_stops_this_one(self):  # audit 2: one screen at a time
        self.connect()
        remote = self.window.remote
        remote._phones.add("s9")
        self.addCleanup(remote._phones.discard, "s9")
        self.watch("s8", "http://p.test/news.m3u8")
        self.assertEqual(self.stops_to("s8"), [])
        self.watch("s9", "http://p.test/two.m3u8")
        self.assertEqual(self.stops_to("s8"), [{"t": "stop"}])  # as when the TV plays again
        self.assertEqual(self.stops_to("s9"), [])
        self.assertEqual(list(remote._watching), ["s9"])
        self.hub.forget_film.assert_any_call("s8")
        self.watch("s9", "http://p.test/three.m3u8")  # a zap on the same phone stops nothing
        self.assertEqual(self.stops_to("s9"), [])

    def test_a_watching_phone_gone_a_while_gives_its_stream_back(self):  # 2.8.12
        self.connect()
        remote, controller = self.window.remote, self.window.controller
        self.watch("s8", "http://p.test/news.m3u8")
        with (
            mock.patch.object(remote_controller, "PHONE_GONE_S", 0.05),
            mock.patch.object(controller, "phone_stopped") as stopped,
        ):
            remote._on_event(Closed("s8", None))
            self.assertTrue(wait_until(lambda: stopped.called))
        self.assertEqual(remote._watching, {})

    def test_a_watching_phone_back_in_time_keeps_its_stream(self):  # 2.8.12
        self.connect()
        remote, controller = self.window.remote, self.window.controller
        self.watch("s8", "http://p.test/news.m3u8")
        device = remote._device("s8")
        with (
            mock.patch.object(remote_controller, "PHONE_GONE_S", 0.2),
            mock.patch.object(controller, "phone_stopped") as stopped,
        ):
            remote._on_event(Closed("s8", None))
            remote._on_event(Opened("s10", device, "home"))  # a reload: the same phone
            self.addCleanup(remote._phones.discard, "s10")
            pause(400)
        self.assertFalse(stopped.called)
        self.assertIn(device, remote._watching)

    def test_play_in_vlc_stops_the_phone(self):  # audit 2: the TV's own outside player
        self.connect()
        self.watch("s8", "http://p.test/news.m3u8")
        self.window.controller.handedOn.emit()  # Play in VLC took over
        self.assertEqual(self.stops_to("s8"), [{"t": "stop"}])
        self.assertEqual(self.window.remote._watching, {})

    def test_the_tv_playing_again_stops_the_phone(self):
        self.connect()
        self.hand_off("http://p.test/news.m3u8")
        remote = self.window.remote
        with mock.patch.object(self.window.controller, "showing_here", return_value=True):
            remote._push_state()
            remote._push_state()  # once
        self.assertEqual(self.sent("stop"), [{"t": "stop"}])

    def test_a_phone_that_slept_hands_back_from_its_new_session(self):
        row = self.listed_row(1)
        remote = self.window.remote
        remote._devices["s8"] = "d1"
        self.hand_off("http://p.test/two.m3u8", handle=row["id"])
        remote._devices["s9"] = "d1"  # the same phone, connected again
        remote._phones.add("s9")
        self.addCleanup(remote._phones.discard, "s9")
        with mock.patch.object(self.window.screens, "tune_live") as tune:
            remote.bridge.post(ToTv("s9"))
            self.assertTrue(wait_until(lambda: tune.called))
        self.assertEqual(tune.call_args.args[0]["name"], "Channel 2")

    def test_a_film_of_the_phones_library_plays_there_and_goes_back(self):
        self.connect()
        remote = self.window.remote
        film = {"id": 7, "name": "Harbour Lights", "cmd": "http://p.test/movie/u/p/7.mp4"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        self.hand_off("http://p.test/movie/u/p/7.mp4", handle=handle)
        play = self.plays()[-1]
        self.assertEqual((play["name"], "num" in play), ("Harbour Lights", False))
        with mock.patch.object(self.window.controller, "play_vod") as play_vod:
            remote.bridge.post(ToTv("s8"))
            self.assertTrue(wait_until(lambda: play_vod.called))
        item, kind = play_vod.call_args.args[:2]
        self.assertEqual((item["name"], kind), ("Harbour Lights", "movie"))

    def test_a_film_starts_on_the_phone_where_it_stopped(self):
        """A film half watched goes on from there on the phone (its saved place travels with
        the link), not from the start, where the phone's first report would lose it."""
        self.connect()
        remote = self.window.remote
        film = {"id": 7, "name": "Harbour Lights", "cmd": "http://p.test/movie/u/p/7.mp4"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        with mock.patch.object(self.window.watch, "resume_position", return_value=4_320_000):
            self.hand_off("http://p.test/movie/u/p/7.mp4", handle=handle)
        self.assertEqual(self.plays()[-1]["start"], 4320)

    def test_a_failed_hand_off_tells_the_phone(self):
        self.connect()
        with mock.patch.object(self.window.controller, "play_elsewhere", side_effect=RuntimeError):
            self.window.remote.bridge.post(WatchHere("s8"))
            self.assertTrue(wait_until(self.plays))
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True})

    def test_the_finds_let_go_when_nobody_finds(self):
        """As the desktop's find does once it ends: no phone's list finds anything, the shared
        find lets its text (and its index, in a while) go."""
        self.connect()
        remote = self.window.remote
        remote.bridge.post(Get("s8", "chgroups", "", 0, find="channel"))
        self.assertTrue(wait_until(lambda: remote._finder().query == "channel"))
        remote.bridge.post(Get("s8", "chgroups", "", 0, find=""))
        self.assertTrue(wait_until(lambda: remote._finder().query == ""))

    def test_how_far_the_phone_got_in_a_film_is_kept_as_the_tvs(self):
        self.connect()
        remote = self.window.remote
        film = {"id": 7, "name": "Harbour Lights", "cmd": "http://p.test/movie/u/p/7.mp4"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        self.hand_off("http://p.test/movie/u/p/7.mp4", handle=handle)
        key = self.window.controller.resume_key(self.window.controller.title_target(film, "movie"))
        with (
            mock.patch.object(self.window.watch, "update_position") as update,
            mock.patch.object(self.window.controller, "phone_position") as told,
        ):
            remote.bridge.post(Position("s8", 61000, 5400000, self.plays()[-1]["p"]))
            self.assertTrue(wait_until(lambda: update.called))
        update.assert_called_once_with(key, 61000, 5400000)
        # 2.8 review: its media server hears it too (the reporter takes only the stream it
        # heard start, the link handed to this phone)
        told.assert_called_once_with("http://p.test/movie/u/p/7.mp4", 61000)

    def test_a_report_made_for_the_title_before_is_not_the_new_ones(self):
        """The phone zapped to another film: a report of the first still on its way when the
        second was handed over is the first one's (each play has its number), not kept."""
        self.connect()
        remote, controller = self.window.remote, self.window.controller
        films = [
            {"id": n, "name": f"Harbour {n}", "cmd": f"http://p.test/movie/u/p/{n}.mp4"}
            for n in (7, 8)
        ]
        plays = []
        for film in films:
            handle = remote._library("s8").handles.issue("title", (film, "movie", None))
            self.hand_off(film["cmd"], handle=handle)
            plays.append(self.plays()[-1]["p"])
        self.assertNotEqual(plays[0], plays[1])
        second = controller.resume_key(controller.title_target(films[1], "movie"))
        with mock.patch.object(self.window.watch, "update_position") as update:
            remote.bridge.post(Position("s8", 61000, 5400000, plays[0]))
            remote.bridge.post(Position("s8", 2000, 3600000, plays[1]))
            self.assertTrue(wait_until(lambda: update.called))
        update.assert_called_once_with(second, 2000, 3600000)

    def test_a_page_from_before_play_numbers_keeps_its_positions(self):  # 2.8 review M6
        """A page loaded before QiTV was updated says no play number: its reports are kept as
        2.7 kept them (what plays now is the one it reports on)."""
        self.connect()
        remote, controller = self.window.remote, self.window.controller
        film = {"id": 7, "name": "Harbour Lights", "cmd": "http://p.test/movie/u/p/7.mp4"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        self.hand_off(film["cmd"], handle=handle)
        key = controller.resume_key(controller.title_target(film, "movie"))
        with mock.patch.object(self.window.watch, "update_position") as update:
            remote.bridge.post(Position("s8", 1000, 3600000))
            self.assertTrue(wait_until(lambda: update.called))
        update.assert_called_once_with(key, 1000, 3600000)

    def test_a_channel_on_the_phone_keeps_no_position(self):
        self.connect()
        self.hand_off("http://p.test/news.m3u8")
        play = self.plays()[-1]["p"]
        with mock.patch.object(self.window.watch, "update_position") as update:
            self.window.remote.bridge.post(Position("s8", 61000, 5400000, play))
            pause(200)
        update.assert_not_called()

    def test_the_phones_library_searches_with_the_desktops_search(self):
        remote = self.window.remote
        library = remote._library("s3")
        self.addCleanup(remote._libraries.pop, "s3", None)
        self.assertIs(library._searcher, remote._searcher())
        self.assertIsInstance(remote._searcher(), SearchSession)

    def test_an_airings_action_from_the_phone_reaches_the_recordings_page(self):  # 2.9.7
        from services.remote.protocol import DeskAct

        remote = self.window.remote
        library = remote._library("s3")
        self.addCleanup(remote._libraries.pop, "s3", None)
        pressed = []
        desk = self.window.screens.recordings_desk
        with mock.patch.object(desk, "press", side_effect=lambda k, n: pressed.append((k, n))):
            handle = library.handles.issue("desk", ("airing:x@1", ("skip",)))
            remote.bridge.post(DeskAct("s3", handle, "cancel"))  # not offered for it
            remote.bridge.post(DeskAct("s3", handle, "skip"))
            self.assertTrue(wait_until(lambda: pressed))
        self.assertEqual(pressed, [("airing:x@1", "skip")])
        self.assertIs(library._rec_library, self.window.screens.recordings_library)

    def test_the_phones_recordings_follow_the_schedule_with_the_page_hidden(self):  # release
        remote = self.window.remote
        library = remote._library("s3")
        self.addCleanup(remote._libraries.pop, "s3", None)
        library.genres("recordings", 0, "")  # the phone shows its Recordings
        library._settle.stop()
        self.window._schedule_changed()  # a recording started, waits or failed
        self.assertTrue(library._settle.isActive())  # it comes again, as the TV's page would

    def test_a_search_result_plays_on_the_phone(self):
        self.connect()
        remote = self.window.remote
        film = {"id": 7, "name": "Harbour Lights", "_provider": "P"}
        handle = remote.result_handles.issue("hit", Hit("P", "movies", "Harbour Lights", film))
        self.hand_off("http://p.test/movie/7.mp4", handle=handle)
        self.assertEqual(self.plays()[-1]["name"], "Harbour Lights")

    def test_a_series_does_not_play_on_the_phone(self):
        self.connect()
        remote = self.window.remote
        show = {"id": "s1", "name": "Harbour Watch"}
        handle = remote._library("s8").handles.issue("title", (show, "series", None))
        remote.bridge.post(WatchHere("s8", handle))
        self.assertTrue(wait_until(self.plays))
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True})

    def test_an_mkv_film_goes_through_qitvs_home_door(self):
        """Safari plays no MKV: QiTV's home door hands it to the phone as HLS, reading it from
        its provider (services/remote/films.py); the phone gets its address from there."""
        self.connect()
        remote = self.window.remote
        film = {"id": 7, "name": "Harbour Lights", "container_extension": "mkv"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        with mock.patch.object(self.window.watch, "resume_position", return_value=61_000):
            self.hand_off("http://p.test/movie/u/p/7.mkv", handle=handle)
        self.assertEqual(self.plays(), [])
        self.hub.open_film.assert_called_once()
        sid, device, url, headers, verify, message = self.hub.open_film.call_args.args
        self.assertEqual((sid, device, url), ("s8", "s8", "http://p.test/movie/u/p/7.mkv"))
        self.assertTrue(headers["User-Agent"])
        self.assertIs(verify, True)
        self.assertIsInstance(message.pop("p"), int)  # its reports carry it back
        self.assertEqual(message, {"t": "play", "name": "Harbour Lights", "start": 61})

    def test_an_mkv_film_for_a_phone_through_the_relay(self):
        """The relay carries no film: the phone is told to be on QiTV's home network."""
        self.connect()
        remote = self.window.remote
        remote.bridge.post(Opened("s8", "d1", "relay"))
        self.assertTrue(wait_until(lambda: "s8" in remote._relayed))
        film = {"id": 7, "name": "Harbour Lights", "container_extension": "mkv"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        self.hand_off("http://p.test/movie/u/p/7.mkv", handle=handle)
        self.hub.open_film.assert_not_called()
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True, "why": "relay"})

    PLEX = {"type": "PLEX", "name": "Home Media", "url": "https://h.example.plex.direct:32400"}
    PLEX_URL = (
        "https://h.example.plex.direct:32400/library/parts/9/17/file.mp4"
        "?X-Plex-Token=server-token&X-Plex-Session-Identifier=7-abc"
    )

    def test_a_plex_film_never_hands_its_address_to_the_phone(self):  # review I4
        """Its address holds the token: the phone plays it through QiTV's home door, the file
        as it is (an MKV as HLS, as any provider's)."""
        self.connect()
        remote = self.window.remote
        film = {"id": "7", "name": "Harbour Lights", "container_extension": "mov"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        catalog = self.window.catalog
        with mock.patch.object(catalog, "provider_entry", return_value=dict(self.PLEX)):
            self.hand_off(self.PLEX_URL, handle=handle)
        self.assertEqual(self.plays(), [])  # nothing with the address
        self.hub.open_passed.assert_called_once()
        sid, device, url, headers, verify, message, name = self.hub.open_passed.call_args.args
        self.assertEqual((sid, device, url, name), ("s8", "s8", self.PLEX_URL, "file.mp4"))
        self.assertIs(verify, True)
        self.assertEqual(message["name"], "Harbour Lights")
        for call in self.hub.send.call_args_list:
            self.assertNotIn("server-token", repr(call))

    def test_a_plex_film_for_a_phone_through_the_relay(self):
        self.connect()
        remote = self.window.remote
        remote.bridge.post(Opened("s8", "d1", "relay"))
        self.assertTrue(wait_until(lambda: "s8" in remote._relayed))
        film = {"id": "7", "name": "Harbour Lights", "container_extension": "mov"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        catalog = self.window.catalog
        with mock.patch.object(catalog, "provider_entry", return_value=dict(self.PLEX)):
            self.hand_off(self.PLEX_URL, handle=handle)
        self.hub.open_passed.assert_not_called()
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True, "why": "relay"})

    RECORDING = {
        "id": "recording:Harbour News 2026-10-26 20.00.ts",
        "name": "Harbour News",
        "path": "/r/Harbour News 2026-10-26 20.00.ts",
        "_recording": True,
    }

    def hand_recording(self):
        remote = self.window.remote
        item = dict(self.RECORDING)
        handle = remote._library("s8").handles.issue("title", (item, "recording", None))
        self.hand_off(Path(item["path"]).as_uri(), handle=handle)
        return item

    def test_a_recording_goes_through_qitvs_home_door(self):
        """2.8: Safari plays a recording's MPEG-TS as HLS: QiTV's home door hands it to the
        phone from the disk (services/remote/recorded.py), from where it stopped."""
        self.connect()
        watch = self.window.watch
        with mock.patch.object(watch, "resume_position", return_value=61_000) as resume:
            item = self.hand_recording()
        resume.assert_called_with(item["id"])
        self.assertEqual(self.plays(), [])
        message = self.hub.open_recording.call_args.args[3]
        self.assertIsInstance(message.pop("p"), int)
        self.hub.open_recording.assert_called_once_with(
            "s8",
            "s8",
            item["path"],
            {"t": "play", "name": "Harbour News", "start": 61},
            writing=mock.ANY,
        )
        writing = self.hub.open_recording.call_args.kwargs["writing"]
        self.assertFalse(writing())  # 2.8 final review 8: the TV says whether it is written
        engine = mock.Mock(writing=frozenset({item["path"]}))
        with mock.patch.object(self.window, "engine", engine):
            self.assertTrue(writing())

    def test_a_recording_for_a_phone_through_the_relay(self):
        self.connect()
        remote = self.window.remote
        remote.bridge.post(Opened("s8", "d1", "relay"))
        self.assertTrue(wait_until(lambda: "s8" in remote._relayed))
        self.hand_recording()
        self.hub.open_recording.assert_not_called()
        self.assertEqual(self.plays()[-1], {"t": "play", "failed": True, "why": "rec_relay"})

    def test_how_far_the_phone_got_in_a_recording_is_kept_for_the_tv(self):
        self.connect()
        item = self.hand_recording()
        play = self.hub.open_recording.call_args.args[3]["p"]
        with mock.patch.object(self.window.watch, "update_position") as update:
            self.window.remote.bridge.post(Position("s8", 61000, 5400000, play))
            self.assertTrue(wait_until(lambda: update.called))
        update.assert_called_once_with(item["id"], 61000, 5400000)

    def test_a_recording_handed_back_plays_on_the_tv(self):
        self.connect()
        item = self.hand_recording()
        with mock.patch.object(self.window.controller, "play_recording") as play_recording:
            self.window.remote.bridge.post(ToTv("s8"))
            self.assertTrue(wait_until(lambda: play_recording.called))
        play_recording.assert_called_once_with(item)
        self.hub.forget_film.assert_called_with("s8")

    def test_a_phone_at_the_home_door_gets_its_films_there(self):
        self.connect()
        remote = self.window.remote
        remote.bridge.post(Opened("s8", "d1", "home"))
        self.assertTrue(wait_until(lambda: remote._devices.get("s8") == "d1"))
        self.assertNotIn("s8", remote._relayed)

    def test_handing_a_film_back_to_the_tv_lets_the_phones_film_go(self):
        self.connect()
        remote = self.window.remote
        film = {"id": 7, "name": "Harbour Lights", "container_extension": "mkv"}
        handle = remote._library("s8").handles.issue("title", (film, "movie", None))
        self.hand_off("http://p.test/movie/u/p/7.mkv", handle=handle)
        with mock.patch.object(self.window.controller, "play_vod") as play_vod:
            remote.bridge.post(ToTv("s8"))
            self.assertTrue(wait_until(lambda: play_vod.called))
        self.hub.forget_film.assert_called_once_with("s8")

    def test_something_else_on_the_phone_calls_off_its_film(self):
        """A channel (or an MP4) after an MKV still opening: the film comes no more."""
        self.connect()
        self.hand_off("http://p.test/news.m3u8")
        self.hub.forget_film.assert_called_once_with("s8")
        self.assertEqual(self.plays()[-1]["url"], "http://p.test/news.m3u8")

    def test_the_tv_playing_again_ends_the_phones_films(self):
        self.connect()
        self.hand_off("http://p.test/news.m3u8")
        with mock.patch.object(self.window.controller, "showing_here", return_value=True):
            self.window.remote._push_state()
        self.hub.drop_films.assert_called_once_with()

    def test_an_xtream_channel_goes_as_hls(self):
        remote = self.window.remote
        entry = {"type": "XTREAM", "username": "u", "password": "p"}
        with mock.patch.object(self.window.catalog, "provider_entry", return_value=entry):
            link = remote._phone_link({"name": "News"}, "http://p.test/live/u/p/7.ts")
        self.assertEqual(link, "http://p.test/live/u/p/7.m3u8")
