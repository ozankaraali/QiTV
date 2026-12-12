import gc
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Optional
import unittest
from unittest import mock
from urllib.parse import urlsplit
import weakref

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")

from PySide6.QtCore import (
    QEvent,
    QEventLoop,
    QLoggingCategory,
    QMargins,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QTimer,
    QUrl,
    qInstallMessageHandler,
)
from PySide6.QtGui import (
    QContextMenuEvent,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QKeySequence,
    QWindow,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget
from gc_fixtures import collect_on_the_gui_thread
from timer_fixtures import elapse, pause, wait_until

import main as qitv_main
from services import update_checker
from services.catalog import ALL_GROUP_ID
from services.config_manager import ConfigManager, get_app_version
from services.epg_manager import EpgManager
from services.i18n import translate
from services.image_manager import ImageManager
from services.playback import NO_VLC_MESSAGE, PlaybackState, create_instance
from services.provider_ids import ALL_PROVIDERS, ALL_PROVIDERS_TITLE
from services.provider_manager import ProviderManager
from services.settings_model import ABOUT, KEYS
from services.thread_cleanup import has_pending_threads
from services.vlc_profile import PlayKind
from tests.fixtures import local_xtream
from tests.fixtures.local_provider import (
    PROVIDER_NAME,
    channel_urls,
    seed_channels,
    write_local_provider,
)
from tests.fixtures.local_xtream import XtreamFixture
from tests.http_fixtures import LocalSource, live_body
from tests.process_fixtures import still_running, terminate
from tests.test_keymap import resolve_text
from tests.ts_fixtures import make_stream
from ui.brand import logo_aspect
from ui.export_flow import MAY_HOLD_SIGN_IN
from ui.keymap import SHORTCUT_TITLES, SHORTCUTS, Action, shortcut_keys
from ui.overlay_host import OverlayHost
from ui.overlays.drawer import ERROR_TEXT, LIBRARY_ACTION
from ui.overlays.zap_banner import BannerInfo
from ui.page_stack import PageStack
from ui.settings_about import HOME_URL, NOTICES_URL
from ui.tv_menus import ISSUES_URL
from ui.tv_window import (
    ABANDONED_EXIT_CODE,
    CLOSE_RETRY_MS,
    CLOSING_NOTICE_AFTER,
    CLOSING_TEXT,
    SAVE_FAILED_TEXT,
    WATCH_SAVE_DELAY_MS,
    TVWindow,
    _exit_now,
    fit_to_area,
    frame_margins as frame_margins_of,
)

INSTANCE = create_instance(["--vout=dummy", "--aout=dummy", "--quiet"])
HOST_METHODS = ("save_config", "set_provider", "reload_epg")
HOST_ATTRIBUTES = ("config_manager", "provider_manager", "epg_manager", "image_manager")
_OFFSCREEN_NOISE = "This plugin does not support"


def drag_and_drop(target, paths):
    """Drag `paths` (local files) over `target` and drop them there: (entered, dropped)."""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    copy, left = Qt.DropAction.CopyAction, Qt.MouseButton.LeftButton
    point = QPoint(20, 20)
    enter = QDragEnterEvent(point, copy, mime, left, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(target, enter)
    drop = QDropEvent(QPointF(point), copy, mime, left, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(target, drop)
    return enter.isAccepted(), drop.isAccepted()


def subtitle_file(test) -> Path:
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    path = Path(directory.name) / "Channel.en.srt"
    path.write_text("1\n00:00:00,000 --> 00:00:30,000\nHello\n", encoding="utf-8")
    return path


class WindowCase(unittest.TestCase):
    """A TVWindow over the local fixture provider in a temporary QITV_CONFIG_DIR.

    Without libVLC (NullSession) unless a subclass passes a real instance.
    """

    vlc_instance = None
    seed_fixture = False  # seed the local fixture's channels for a custom provider list

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        collect_on_the_gui_thread(cls)  # as main() does: the engine's supervisor never collects
        QLoggingCategory.setFilterRules("qt.qpa.*=false")
        previous = None

        def quiet(mode, context, message):  # the offscreen platform's unsupported features
            if message.startswith(_OFFSCREEN_NOISE):
                return
            if previous is not None:
                previous(mode, context, message)
            else:
                sys.stderr.write(f"{message}\n")

        previous = qInstallMessageHandler(quiet)
        cls.addClassCleanup(qInstallMessageHandler, previous)

    def provider_list(self) -> Optional[list[dict]]:
        return None  # the fixture provider

    def make_window(self) -> TVWindow:
        args = (self.app, self.config, self.provider_manager, self.image_manager, self.epg_manager)
        if self.vlc_instance is not None:
            return TVWindow(*args, vlc_instance=self.vlc_instance)
        with (
            mock.patch("ui.tv_window.create_instance", return_value=None),
            self.assertLogs("ui.tv_window", "WARNING"),
        ):
            return TVWindow(*args)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.config_dir = directory.name
        env = mock.patch.dict(os.environ, {"QITV_CONFIG_DIR": self.config_dir})
        env.start()
        self.addCleanup(env.stop)
        providers = self.provider_list()
        provider = write_local_provider(self.config_dir, providers)
        self.config = ConfigManager()
        self.prepare_config()
        self.provider_manager = ProviderManager(self.config)
        self.addCleanup(self.provider_manager._cache_writer.shutdown, wait=True)
        if providers is None or self.seed_fixture:
            self.seed(provider)
        self.image_manager = ImageManager(self.config, 10 * 1024 * 1024)
        self.epg_manager = EpgManager(self.config, self.provider_manager)
        self.window = self.make_window()
        if self.vlc_instance is None:
            # Without libVLC the close's steps wait for nothing but the event loop's next
            # turn: CLOSE_RETRY_MS (50) apart in the app, 5 ms here, and its notice comes
            # after ten times as many (half a second still).
            self.window.close_retry.setInterval(5)
            after = CLOSING_NOTICE_AFTER * CLOSE_RETRY_MS // 5
            self.enterContext(mock.patch("ui.tv_window.CLOSING_NOTICE_AFTER", after))
        self.toasts: list[tuple[str, str]] = []
        toast = self.window.overlays.toast
        show_message = toast.show_message

        def spy(text, kind="info", ms=3000, **button):
            self.toasts.append((text, kind))
            show_message(text, kind, ms, **button)

        toast.show_message = spy
        self.addCleanup(self.close_window)

    def app_close_steps(self) -> None:
        """The close's steps at the app's pace (a test of its retries and its notice)."""
        self.window.close_retry.setInterval(CLOSE_RETRY_MS)
        self.enterContext(mock.patch("ui.tv_window.CLOSING_NOTICE_AFTER", CLOSING_NOTICE_AFTER))

    def prepare_config(self) -> None:
        """Change the configuration before the window is built."""

    def seed(self, provider: dict) -> None:
        """Store the fixture provider's channels before the window is built."""
        seed_channels(self.provider_manager, provider)

    def tv_catalog(self):
        """The CatalogService behind the TV page (the window's catalog is a browsed view)."""
        return self.window.catalogs.catalog(self.window.catalog.source())

    def close_window(self):
        # One close(); the window's retry timer runs the steps (stop, threads, release). The
        # timer check also covers windows that were never shown.
        self.window.close()
        self.assertTrue(
            wait_until(
                lambda: not self.window.isVisible() and not self.window.close_retry.isActive()
            )
        )
        self.assertFalse(has_pending_threads())

    def show(self):
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        self.window.activateWindow()
        self.assertTrue(QTest.qWaitForWindowActive(self.window))

    def wait_for_drawer(self):
        drawer = self.window.overlays.drawer
        self.assertTrue(wait_until(drawer.isVisible))
        return drawer

    def open_first_channel(self):
        self.show()
        drawer = self.wait_for_drawer()  # no last channel: the drawer opens on the groups
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # into the highlighted group (All)

        def on_an_item():
            node = drawer.highlighted()
            return node is not None and node.layer == "item"

        self.assertTrue(wait_until(on_an_item))
        self.assertEqual(drawer.highlighted().title, "Channel 1")
        QTest.keyClick(self.window, Qt.Key.Key_Return)

    def menu_actions(self):
        """Every menu entry by its text, submenus' entries included."""
        found = {}

        def walk(menu):
            for action in menu.actions():
                if action.menu() is not None:
                    walk(action.menu())
                elif action.text():
                    found[action.text()] = action

        for top in self.window.menuBar().actions():
            walk(top.menu())
        return found

    def mini(self):
        QTest.keyClick(self.window, Qt.Key.Key_P, Qt.KeyboardModifier.AltModifier)


class TVWindowTests(WindowCase):
    def test_a_rows_menu_is_painted_and_the_keys_and_the_phone_reach_it(self):  # 2.13.1
        from services import favorites

        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # into the highlighted group (All)
        self.assertTrue(wait_until(lambda: getattr(drawer.highlighted(), "layer", "") == "item"))
        node = drawer.highlighted()
        menu = self.window.popup_menu
        self.assertIn(menu, self.window.host.findChildren(type(menu)))  # on the player's host
        controller = self.window.controller
        with mock.patch.object(controller, "pointer_may_hide", return_value=True):
            self.assertTrue(self.window.pointer._may_hide())
            drawer.contextRequested.emit(node, drawer.mapToGlobal(QPoint(200, 150)))
            self.assertFalse(self.window.pointer._may_hide())  # the pointer is the menu's
        self.assertTrue(menu.isVisible())
        self.assertEqual(menu.menu().texts()[0], "Add to favorites")
        QTest.keyClick(self.window, Qt.Key.Key_Down)  # the menu's, not the channel list's
        self.assertIs(drawer.highlighted(), node)
        self.assertEqual(menu.current().text, menu.menu().texts()[1])
        QTest.keyClick(self.window, Qt.Key.Key_Home)
        QTest.keyClick(self.window, Qt.Key.Key_P)  # a letter: Play in VLC, typed into nothing
        self.assertEqual(menu.current().text, "Play in VLC")
        self.assertEqual(drawer.find_text, "")
        self.window.remote_key(Qt.Key.Key_Escape.value)  # the phone's Back closes the menu
        self.assertFalse(menu.shown())
        self.assertTrue(drawer.isVisible())  # and only it
        drawer.contextRequested.emit(node, drawer.mapToGlobal(QPoint(200, 150)))
        self.window.remote_key(Qt.Key.Key_Return.value)  # the phone's OK: Add to favorites
        self.assertFalse(menu.shown())
        self.assertTrue(favorites.is_favorite(self.config, node.payload))
        # 2.13.1: the menu key and Shift+F10 open the highlighted row's menu beside the row;
        # the menu key again closes it.
        col = drawer._columns[drawer.focus_side]
        rect = col.view.visualRect(col.model.index(col.rows[drawer.highlighted()], 0))
        row = QRect(col.view.viewport().mapTo(self.window.host, rect.topLeft()), rect.size())
        for key, mods in (
            (Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier),
        ):
            with self.subTest(key=key):
                QTest.keyClick(self.window, key, mods)
                self.assertTrue(menu.shown())
                self.assertEqual(menu.menu().texts()[0], "Remove from favorites")
                self.assertFalse(menu.panel().intersects(row))  # beside it
                QTest.keyClick(self.window, Qt.Key.Key_Menu)
                self.assertFalse(menu.shown())

    def test_esc_and_the_phones_back_close_the_left_off_pill_after_whats_over_it(self):
        # 2.13.3: the Resume pill of a channel come back to closes on Esc and the phone's Back
        # once nothing over it has the keys (the channel list open at the start has them).
        window = self.window
        self.show()
        drawer = self.wait_for_drawer()
        notice, live = window.back_notice, window.controller._live_controls
        left_at = time.time() - 600
        live._on_back_offered(30.0, left_at)
        self.assertTrue(notice.isVisible())
        QTest.keyClick(window, Qt.Key.Key_Escape)  # the channel list's
        self.assertFalse(drawer.isVisible())
        self.assertTrue(notice.isVisible())
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertFalse(notice.isVisible())
        self.assertIsNone(window.controller.back_label())
        live._on_back_offered(30.0, left_at)
        self.assertTrue(notice.isVisible())
        window.remote.fire("back")
        self.assertFalse(notice.isVisible())
        self.assertIsNone(window.controller.back_label())

    def test_a_card_or_settings_over_a_menu_closes_it_and_has_the_keys(self):  # 2.13.1
        from ui import window_cards
        from ui.overlays.popup_menu import Menu
        from ui.overlays.settings_card import OK

        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # into the highlighted group (All)
        self.assertTrue(wait_until(lambda: getattr(drawer.highlighted(), "layer", "") == "item"))
        menu = self.window.popup_menu
        drawer.contextRequested.emit(drawer.highlighted(), drawer.mapToGlobal(QPoint(200, 150)))
        self.assertTrue(menu.shown())
        read: list[str] = []
        window_cards.tell("Up to date", "QiTV is up to date.", read.append)  # (an update's)
        self.assertTrue(self.window.window_cards.shown())
        self.assertFalse(menu.shown())  # it closed for the card, which has the keys
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertEqual(read, [OK])  # the card's Back, not the menu's
        self.assertFalse(self.window.window_cards.shown())
        chosen: list[str] = []
        entries = Menu()
        entries.add("Entry", lambda: chosen.append("entry"))
        menu.open(entries, at=self.window.host.mapToGlobal(QPoint(200, 150)))
        self.assertTrue(menu.shown())
        self.menu_actions()["Keyboard Shortcuts…"].trigger()  # the menu bar's, while it shows
        self.assertFalse(menu.shown())
        self.assertEqual(chosen, [])  # closed, not chosen
        self.assertTrue(self.window.settings.visible())
        self.assertEqual(self.window.settings_drawer.path(), (KEYS,))
        QTest.keyClick(self.window, Qt.Key.Key_Menu)  # passed on by Settings: no list under it
        self.assertFalse(menu.shown())
        self.assertTrue(self.window.settings.visible())
        # A menu over Settings (the picture's, beside it), then Help → About QiTV: Settings
        # moves to About, showing already, and the menu goes
        menu.open(entries, at=self.window.host.mapToGlobal(QPoint(200, 150)))
        self.assertTrue(menu.shown())
        self.menu_actions()["About QiTV"].trigger()
        self.assertEqual(self.window.settings_drawer.path(), (ABOUT,))
        self.assertFalse(menu.shown())
        self.assertEqual(chosen, [])

    def test_what_takes_the_keys_closes_a_menu_as_it_comes_a_toast_does_not(self):  # 2.13.1
        from ui.overlays.popup_menu import Menu

        self.show()
        self.wait_for_drawer()
        menu, window = self.window.popup_menu, self.window
        entries = Menu()
        entries.add("Entry")
        at = window.host.mapToGlobal(QPoint(200, 150))
        menu.open(entries, at=at)
        window.screens.notify("A toast", "info", 2000)  # says something, takes no key
        self.assertTrue(window.overlays.toast.isVisible())
        self.assertTrue(menu.shown())
        # The controller's own questions (2.6's, 2.8's, 2.9's), each as it is asked
        for card in (window.question_card, window.quality_card, window.captions_card):
            with self.subTest(card=card):
                menu.open(entries, at=at)
                self.assertTrue(menu.shown())
                card.ask("A question?", "Yes", "No")
                self.assertFalse(menu.shown())
                card.withdraw()
        menu.open(entries, at=at)
        window.sound_panel.show()  # a panel too
        self.assertFalse(menu.shown())

    def test_constructs_and_shows_with_the_overlay_host(self):
        self.show()
        window = self.window
        self.assertIsInstance(window.host, OverlayHost)
        self.assertIs(window.centralWidget(), window.pages)
        self.assertIsInstance(window.pages, PageStack)
        self.assertIs(window.player_page.parentWidget(), window.pages)
        self.assertIs(window.library_page.parentWidget(), window.pages)
        self.assertEqual(window.pages.mode(), PageStack.PLAYER)
        self.assertIs(window.pages.currentWidget(), window.player_page)
        # The video container a second (PiP) surface can join: the surface fills it.
        self.assertIs(window.surface.parentWidget(), window.player_page)
        self.assertEqual(window.surface.geometry(), window.player_page.rect())

    def test_the_player_page_and_its_overlays_reach_the_windows_edges_under_the_theme(self):
        # The dark theme gave the old QStackedWidget a 1-px border: the page and the overlay host
        # sat 1 px inside it, and the guide's dimming left the outer pixel line undimmed.
        previous = self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet, previous)
        self.app.setStyleSheet("QStackedWidget { border: 1px solid #3f4042; }")
        self.show()
        window = self.window
        window.host.sync_geometry()
        self.assertEqual(window.player_page.geometry(), window.pages.rect())
        whole = QRect(window.pages.mapToGlobal(QPoint(0, 0)), window.pages.size())
        self.assertEqual(window.host.geometry(), whole)

    def test_the_deferred_libraries_load_after_the_first_frame(self):
        with (
            mock.patch("ui.tv_window.deferred_modules", return_value=["a", "b"]),
            mock.patch("ui.tv_window.load_module") as load,
        ):
            self.window.player_page.update()
            QApplication.processEvents()
            load.assert_not_called()  # not before the window shows
            self.show()
            self.assertTrue(wait_until(lambda: load.call_count == 2))
            self.window.player_page.repaint()
            elapse(20)
        self.assertEqual(load.call_args_list, [mock.call("a"), mock.call("b")])

    def test_the_deferred_libraries_wait_for_the_starts_tune(self):
        # 2026-12-06: loaded at the first frame, their imports held the start's tune back on
        # the GUI thread (0.13 s on a 4-core ARM box). They load once its channel has gone
        # to the player.
        with (
            mock.patch("ui.tv_window.deferred_modules", return_value=["a", "b"]),
            mock.patch("ui.tv_window.load_module") as load,
            mock.patch.object(TVWindow, "_tunes_at_start", return_value=True, create=True),
        ):
            self.show()
            self.window.player_page.repaint()
            elapse(50)
            load.assert_not_called()  # the first frame is shown: the tune has not gone yet
            self.window.session.stateChanged.emit("idle")
            elapse(20)
            load.assert_not_called()  # nothing went to the player
            self.window.session.stateChanged.emit("opening")
            self.assertTrue(wait_until(lambda: load.call_count == 2))
            self.window.session.stateChanged.emit("playing")
            elapse(20)
        self.assertEqual(load.call_args_list, [mock.call("a"), mock.call("b")])

    def test_the_deferred_libraries_load_when_the_starts_tune_does_not_go(self):
        # a hidden channel, a provider that fails: no state comes from the player
        with (
            mock.patch("ui.tv_window.deferred_modules", return_value=["a"]),
            mock.patch("ui.tv_window.load_module") as load,
            mock.patch("ui.tv_window.DEFERRED_WAIT_MS", 60, create=True),
            mock.patch.object(TVWindow, "_tunes_at_start", return_value=True, create=True),
        ):
            self.show()
            self.window.player_page.repaint()
            self.assertTrue(wait_until(lambda: load.call_count == 1))
            elapse(20)
        self.assertEqual(load.call_args_list, [mock.call("a")])

    def test_a_start_tunes_with_the_setting_on_and_a_last_channel_kept(self):
        window, config = self.window, self.config
        config.start_with_last_channel = True
        config.last_live_channel = None
        self.assertFalse(window._tunes_at_start())
        config.last_live_channel = {"provider_name": "Demo", "item": {"name": "One"}}
        self.assertTrue(window._tunes_at_start())
        config.start_with_last_channel = False
        self.assertFalse(window._tunes_at_start())

    def test_the_player_page_paints_the_black_behind_the_video(self):
        # macOS never repaints under an opaque native view: after the Library page, its last
        # pixels stayed where the video goes (seen on screen with QScreen.grabWindow). The
        # surface lets Qt paint the page's black under it instead.
        window, surface = self.window, self.window.surface
        self.assertTrue(window.player_page.autoFillBackground())
        self.assertEqual(window.player_page.palette().window().color().name(), "#000000")
        self.assertFalse(surface.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent))
        self.assertFalse(surface.autoFillBackground())
        self.assertTrue(surface.testAttribute(Qt.WidgetAttribute.WA_NativeWindow))
        self.show()
        window.screens.open_library("movies")
        window.screens.back_to_tv()
        elapse(50)
        middle = surface.mapTo(window, surface.rect().center())
        self.assertEqual(window.grab().toImage().pixelColor(middle).name(), "#000000")

    def test_a_bottom_corner_pip_rises_above_the_zap_banner(self):
        # F1: the banner's clock and Now/Next text ran under the PiP in the corner.
        self.show()
        frame, banner = self.window.pip_frame, self.window.overlays.banner
        frame.show_pip()
        corner = frame.small_rect()
        banner.show_info(BannerInfo("1", "Channel 1", None, None, None))
        self.assertTrue(wait_until(lambda: frame.small_rect().bottom() < banner.content_top()))
        self.assertTrue(wait_until(lambda: not frame.lifting()))
        self.assertLess(frame.small_rect().bottom(), banner.content_top())
        banner.dismiss()
        self.assertTrue(wait_until(lambda: frame.small_rect() == corner))

    def test_hosts_what_settings_and_its_providers_use(self):
        for name in HOST_METHODS + HOST_ATTRIBUTES:
            self.assertTrue(hasattr(self.window, name), name)

    def test_close_cancels_the_catalogs_and_the_librarys_running_jobs(self):
        # An XMLTV download or an STB crawl held the close for up to 30 s.
        window = self.window
        with (
            mock.patch.object(self.tv_catalog().runner, "cancel_all", create=True) as catalog,
            mock.patch.object(window.jobs, "cancel_all", create=True) as library,
        ):
            self.close_window()
        catalog.assert_called_once_with()
        library.assert_called_once_with()

    def test_quitting_while_recording_asks_in_front(self):  # Stage C review M6
        window = self.window
        self.show()
        window.showMinimized()
        with mock.patch.object(window.controller, "asks_before_quit", return_value=True) as asks:
            window.close()
        asks.assert_called_once()
        self.assertFalse(window.isMinimized())  # the question shows where it can be answered
        self.assertFalse(window._closing)

    def test_cancelling_quit_while_recording_clears_the_quit_reason(self):
        from ui import quit_reason

        window = self.window
        self.show()
        saved = []
        with mock.patch.object(
            window.controller,
            "asks_before_quit",
            side_effect=lambda then: (saved.append(then), True)[1],
        ):
            window.quit_chosen(quit_reason.PHONE)
        self.assertIsNone(window._quit_asked)  # Keep recording: later closes are not this Quit
        # Confirming the question restores the original quit reason before closing.
        with mock.patch.object(window, "close") as close:
            saved[0]()
        self.assertEqual(window._quit_asked, quit_reason.PHONE)
        close.assert_called_once_with()
        window._quit_asked = None

    def test_close_saves_the_window_geometry(self):
        self.show()
        self.window.setGeometry(150, 120, 960, 540)
        self.assertTrue(wait_until(lambda: self.window.geometry().width() == 960))
        self.close_window()
        saved = ConfigManager().config["window_positions"]["tv_window"]
        self.assertEqual(saved, {"x": 150, "y": 120, "width": 960, "height": 540})

    def test_the_close_answers_no_other_start_from_its_first_step(self):
        # Review M4: the close lasts seconds, and a start meanwhile (the next episode
        # double-clicked) was handed to the window that was going. Its first step stops the
        # instance server (its lock stays: main() lets go last) and takes Windows' DDE back.
        window, order = self.window, []
        window.instance = mock.Mock(spec=["stop_listening", "close"])
        window.instance.stop_listening.side_effect = lambda: order.append("instance")
        window.dde = mock.Mock(spec=["close", "follow"])
        window.dde.close.side_effect = lambda: order.append("dde")
        shutdown = window.screens.shutdown
        with mock.patch.object(
            window.screens, "shutdown", side_effect=lambda: (order.append("screens"), shutdown())
        ):
            self.close_window()
        self.assertEqual(order[:3], ["instance", "dde", "screens"])
        window.instance.stop_listening.assert_called_once_with()
        window.instance.close.assert_not_called()  # the lock is main()'s to let go, last
        window.dde.close.assert_called_once_with()

    def test_without_libvlc_playing_explains_why(self):
        self.open_first_channel()
        self.assertTrue(
            wait_until(
                lambda: any(
                    kind == "error" and NO_VLC_MESSAGE in text for text, kind in self.toasts
                )
            )
        )

    def test_a_loading_hint_shows_from_startup_until_the_channels_arrive(self):
        toast, hints = self.window.overlays.toast, []
        set_hint = toast.set_hint

        def spy(text, **how):
            hints.append(text)
            set_hint(text, **how)

        toast.set_hint = spy
        self.show()
        self.wait_for_drawer()
        self.assertTrue(wait_until(lambda: hints[-1:] == [None]))
        name = self.provider_manager.providers[0]["name"]
        self.assertEqual(hints, [f"Loading {name}…", None])

    def test_notices_are_toasted_once_by_the_started_controller(self):
        self.show()
        self.wait_for_drawer()
        text = "Couldn't refresh Live TV; showing saved channels"
        self.window.nav.notice.emit(text)
        self.assertEqual(self.toasts.count((text, "info")), 1)

    def test_settings_that_could_not_be_saved_at_start_are_toasted(self):
        with mock.patch.object(self.config, "save_failed", return_value=True):
            self.show()
            self.assertTrue(wait_until(lambda: (SAVE_FAILED_TEXT, "error") in self.toasts))

    def test_watch_state_is_saved_off_the_tune_path(self):
        self.assertEqual(self.window.watch.save_delay_ms, WATCH_SAVE_DELAY_MS)
        self.assertGreater(WATCH_SAVE_DELAY_MS, 0)

    def test_the_guide_is_refreshed_every_two_hours(self):
        timer = self.window.epg_refresh
        self.assertEqual(timer.interval(), 2 * 60 * 60 * 1000)
        self.show()
        self.assertTrue(wait_until(timer.isActive))
        with mock.patch.object(self.window.catalog, "refresh_epg") as refresh_epg:
            timer.timeout.emit()
        refresh_epg.assert_called_once_with()
        self.close_window()
        self.assertFalse(timer.isActive())

    def test_a_subtitle_file_is_refused_while_nothing_plays(self):
        window = self.window
        self.assertTrue(window.acceptDrops() and window.host.acceptDrops())
        srt = subtitle_file(self)
        for target in (window, window.host):
            self.assertEqual(drag_and_drop(target, [srt]), (False, False))
        self.assertEqual(self.toasts, [])

    def test_the_sound_and_subtitles_panels_sit_over_the_mixer_under_the_drawer(self):
        window, host = self.window, self.window.host
        order = [w for w in host.children() if isinstance(w, QWidget) and w in host._overlays]
        mixer, drawer = order.index(window.mixer), order.index(window.overlays.drawer)
        sound, subtitles = order.index(window.sound_panel), order.index(window.subtitle_panel)
        self.assertLess(mixer, sound)
        self.assertLess(sound, subtitles)
        self.assertLess(subtitles, drawer)

    def test_the_audio_screen_sits_over_the_tiles_under_the_captions_and_controls(self):
        # Words show over a song's screen (Cover, Album) and the dock over all of it.
        window, host = self.window, self.window.host
        order = [w for w in host.children() if isinstance(w, QWidget) and w in host._overlays]
        screen = order.index(window.audio_screen)
        self.assertLess(order.index(window.grid_tiles), screen)
        self.assertLess(screen, order.index(window.captions_overlay))
        self.assertLess(screen, order.index(window.overlays.transport))
        self.assertTrue(window.audio_screen.isHidden())  # until something plays sound only

    def test_the_transport_covers_the_overlay_host(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertFalse(drawer.isVisible())
        host, transport = self.window.host, self.window.overlays.transport
        transport.show_vod("Film", "")
        self.assertTrue(wait_until(host.isVisible))
        self.assertEqual(host.size(), self.window.surface.size())
        self.assertEqual(transport.geometry(), host.rect())
        self.window.resize(self.window.width() - 120, self.window.height() - 80)
        self.assertTrue(wait_until(lambda: host.size() == self.window.surface.size()))
        self.assertEqual(transport.geometry(), host.rect())

    def test_a_click_on_the_video_gives_the_keys_back_to_the_window(self):
        # macOS: libVLC's view inside the clicked surface took the keys, and the next arrow
        # key beeped on its way on to Qt (ui/macos_window.py).
        self.show()
        surface = self.window.surface
        with mock.patch("ui.tv_window.reclaim_first_responder") as reclaim:
            QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
            reclaim.assert_called_once_with(self.window)
            QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
            self.assertEqual(reclaim.call_count, 2)
            QTest.mouseMove(surface, QPoint(60, 60))
            self.assertEqual(reclaim.call_count, 2)  # a move takes no keys

    def test_mouse_back_and_forward_step_through_the_drawer_layers(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertFalse(drawer.isVisible())
        back, forward = Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton
        QTest.mouseClick(self.window.surface, back, pos=QPoint(40, 40))
        self.assertTrue(drawer.isVisible())  # closed, Back opens it (as v1.13.8 showed the list)
        self.assertEqual(drawer.focus_side, "right")
        over_rows = drawer._columns["right"].view.geometry().center()
        handle = self.window.host.windowHandle()
        QTest.mouseClick(handle, back, pos=over_rows)  # over the drawer: a layer up
        self.assertEqual(drawer.focus_side, "left")
        QTest.mouseClick(handle, forward, pos=over_rows)  # and down again
        self.assertEqual(drawer.focus_side, "right")
        self.assertTrue(drawer.isVisible())

    def test_video_is_not_bound_without_native_window_ids(self):
        # libVLC crashes drawing into the offscreen platform's fake window ids.
        with mock.patch.object(self.window.session, "set_window") as set_window:
            self.show()
            self.wait_for_drawer()
        set_window.assert_not_called()

    # ---- menus and keys -----------------------------------------------------------------------

    def test_menus_list_the_tv_actions_with_their_shortcuts(self):
        menus = {action.text(): action.menu() for action in self.window.menuBar().actions()}
        self.assertEqual(list(menus), ["QiTV", "File", "View", "Playback", "Providers", "Help"])

        def shortcuts(menu):
            return [(a.text(), a.shortcut().toString()) for a in menu.actions()]

        self.assertEqual(
            shortcuts(menus["QiTV"]),
            [
                ("About QiTV", ""),
                ("Check for Updates…", ""),
                ("Settings…", "Ctrl+,"),
                ("Phone Remote…", ""),
                ("Quit", "Ctrl+Q"),
            ],
        )
        self.assertEqual(
            shortcuts(menus["File"]),
            [
                ("Open File…", "Ctrl+O"),
                ("Open Link…", "Ctrl+N"),  # plan 4: a stream plays, a provider is added
                ("Open Folder…", "Ctrl+Shift+O"),  # Plan 4: plays it, on the Folders tab
                ("Export", ""),
                ("Open Recordings Folder", ""),
            ],
        )
        export = menus["File"].actions()[3].menu()
        self.assertEqual(
            [a.text() for a in export.actions()],
            ["Cached Content…", "All Live Channels…", "Complete Series (Fetch All)…"],
        )
        self.assertEqual(
            shortcuts(menus["View"]),
            [
                ("Live TV", "Ctrl+1"),
                ("Movies", "Ctrl+2"),
                ("Series", "Ctrl+3"),
                ("Multiview", "Ctrl+4"),
                ("Restore Last Multiview", ""),
                ("Recordings", "Ctrl+5"),  # 2.9.7: the Library's Recordings page
                ("Search", "Ctrl+F"),
                ("Refresh Channels and Guide", "Ctrl+R"),
                ("Refresh Films and Series", "Ctrl+Shift+R"),  # 2.8: the Library's
                ("Guide", "G"),
                ("Channel List", "Return"),
                ("Fullscreen", "F"),
                ("Mini Player", "Alt+P"),
                ("Keep on Top", ""),  # 2.8.5: checkable
            ],
        )
        self.assertEqual(
            shortcuts(menus["Playback"]),
            [
                ("Play/Pause", "Space"),
                ("Stop", "X"),  # 2.6
                ("Mute", "M"),
                ("Previous Channel", "Backspace"),
                ("Go Live", "L"),
                ("Record", "R"),
            ],
        )
        self.assertEqual(
            shortcuts(menus["Help"]),
            [("Keyboard Shortcuts…", ""), ("Report an Issue…", ""), ("Show the Log File…", "")],
        )
        # Only modifier combinations are live shortcuts; single keys are hints in the menu.
        actions = self.menu_actions()
        live = {
            "Settings…",
            "Quit",
            "Open File…",
            "Open Folder…",  # Plan 4
            "Open Link…",  # Ctrl+N
            "Live TV",
            "Movies",
            "Series",
            "Multiview",
            "Recordings",  # 2.9.7
            "Search",
            "Refresh Channels and Guide",
            "Refresh Films and Series",
            "Mini Player",
        }
        for text, action in actions.items():
            if action.shortcut().isEmpty():
                continue
            expected = (
                Qt.ShortcutContext.ApplicationShortcut
                if text in live
                else Qt.ShortcutContext.WidgetShortcut
            )
            self.assertEqual(action.shortcutContext(), expected, text)

    def test_keys_reach_the_open_drawer_and_never_trigger_menu_actions(self):
        triggered = []
        for text, action in self.menu_actions().items():
            action.triggered.connect(lambda _checked=False, t=text: triggered.append(t))
        self.show()
        drawer = self.wait_for_drawer()
        self.assertEqual(drawer.highlighted().layer, "group")
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # activates: into the group
        self.assertTrue(wait_until(lambda: drawer.highlighted().layer == "item"))
        self.assertEqual(triggered, [])  # not "Channel list" re-opening the drawer
        for key in (Qt.Key.Key_F, Qt.Key.Key_M, Qt.Key.Key_Space):
            QTest.keyClick(self.window, key)
        self.assertEqual(drawer.find_text, "fm ")
        QTest.keyClick(self.window, Qt.Key.Key_Backspace)  # edits the find: not "previous"
        self.assertEqual(drawer.find_text, "fm")
        self.assertTrue(drawer.isVisible())
        self.assertFalse(self.window.isFullScreen())
        self.assertEqual(triggered, [])

    def test_g_opens_the_guide_which_takes_the_keys_until_g_closes_it(self):
        self.open_first_channel()
        guide, zap = self.window.overlays.guide, self.window.zap
        self.assertTrue(wait_until(lambda: zap.context.current() is not None))  # tuned
        QTest.keyClick(self.window, Qt.Key.Key_G)
        self.assertTrue(guide.isVisible())
        self.assertEqual(guide.current_channel()["name"], "Channel 1")
        QTest.keyClick(self.window, Qt.Key.Key_Down)  # moves in the guide: no zap
        self.assertEqual(guide.current_channel()["name"], "Channel 2")
        self.assertEqual(zap.context.current()["name"], "Channel 1")
        QTest.keyClick(self.window, Qt.Key.Key_G)
        self.assertFalse(guide.isVisible())
        card = self.window.overlays.next_card
        self.assertIs(card.parentWidget(), self.window.host)  # hosted over the video
        self.assertIs(card.parentWidget(), guide.parentWidget())

    def test_f_and_the_menu_toggle_fullscreen_and_escape_leaves_it(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertFalse(drawer.isVisible())
        QTest.keyClick(self.window, Qt.Key.Key_F)
        self.assertTrue(wait_until(self.window.isFullScreen))
        QTest.keyClick(self.window, Qt.Key.Key_Escape)  # nothing open: leaves fullscreen
        self.assertTrue(wait_until(lambda: not self.window.isFullScreen()))
        actions = self.menu_actions()
        actions["Fullscreen"].trigger()
        self.assertTrue(wait_until(self.window.isFullScreen))
        actions["Channel List"].trigger()
        self.assertTrue(drawer.isVisible())

    def test_ctrl_f_opens_the_search_from_the_player_the_drawer_and_the_guide(self):
        self.show()
        drawer = self.wait_for_drawer()
        window, ctrl = self.window, Qt.KeyboardModifier.ControlModifier
        for setup in (lambda: None, lambda: QTest.keyClick(window, Qt.Key.Key_Escape)):
            window.screens.back_to_tv()
            if not drawer.isVisible():
                drawer.open_drawer()
            setup()  # the drawer open, then closed (the player)
            QTest.keyClick(window, Qt.Key.Key_F, ctrl)
            self.assertTrue(window.screens.library_shown())
            self.assertEqual(window.library_controller.mode, "search")
            self.assertFalse(window.isFullScreen())
        window.screens.back_to_tv()
        drawer.close_drawer()
        window.controller.tune_live(window.catalog.items("live", "*")[0])
        QTest.keyClick(window, Qt.Key.Key_G)
        self.assertTrue(window.overlays.guide.isVisible())
        QTest.keyClick(window, Qt.Key.Key_F, ctrl)
        self.assertTrue(window.screens.library_shown())
        self.assertFalse(window.overlays.guide.isVisible())

    def found(self, text):
        """Type `text` in the open channel list; its find's rows once the channels came."""
        drawer = self.window.overlays.drawer
        QTest.keyClicks(self.window, text)
        self.assertEqual(drawer.find_text, text)
        right = drawer._columns["right"]
        self.assertTrue(wait_until(lambda: any(n.layer == "item" for n in right.nodes)))
        return drawer, right

    def test_a_channel_the_find_found_plays_and_the_list_closes(self):
        self.show()
        self.wait_for_drawer()
        drawer, right = self.found("channel 2")
        row = next(r for r, n in enumerate(right.nodes) if n.title == "Channel 2")
        drawer.move_by(row - right.nodes.index(drawer.highlighted()))
        QTest.keyClick(self.window, Qt.Key.Key_Return)
        zap = self.window.zap
        self.assertTrue(
            wait_until(lambda: (zap.context.current() or {}).get("name") == "Channel 2")
        )
        self.assertFalse(drawer.isVisible())

    def test_the_finds_last_row_searches_the_library_with_its_words(self):
        self.show()
        self.wait_for_drawer()
        drawer, right = self.found("channel")
        drawer.move_by(len(right.nodes))  # the last row
        self.assertEqual(drawer.highlighted().layer, "found_library")
        QTest.keyClick(self.window, Qt.Key.Key_Return)
        window = self.window
        self.assertTrue(window.screens.library_shown())
        self.assertEqual(window.library_controller.mode, "search")
        self.assertEqual(window.library_controller.query, "channel")

    def test_the_librarys_fullscreen_button_toggles_fullscreen(self):
        # Windows and Linux hide the menu bar in fullscreen: the Library has a button for it.
        self.show()
        self.wait_for_drawer()
        window = self.window
        window.screens.open_search()
        self.assertTrue(window.screens.library_shown())
        nav = window.library_page.nav
        button = nav._item_rects()["fullscreen"].center().toPoint()
        QTest.mouseClick(nav, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, button)
        self.assertTrue(wait_until(window.isFullScreen))
        QTest.mouseClick(nav, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, button)
        self.assertTrue(wait_until(lambda: not window.isFullScreen()))
        self.assertTrue(window.screens.library_shown())

    def test_the_guides_search_button_opens_the_search(self):
        self.show()
        drawer = self.wait_for_drawer()
        drawer.close_drawer()
        window = self.window
        window.controller.tune_live(window.catalog.items("live", "*")[0])
        QTest.keyClick(window, Qt.Key.Key_G)
        guide = window.overlays.guide
        self.assertTrue(guide.isVisible())
        QTest.mouseClick(
            guide,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            guide.header_buttons()["search"].center().toPoint(),
        )
        self.assertTrue(window.screens.library_shown())
        self.assertEqual(window.library_controller.mode, "search")
        self.assertFalse(guide.isVisible())

    def test_the_player_controls_search_button_opens_the_search(self):
        # Every key has a control on screen (2.0.1): Ctrl/⌘+F has a button on the player too.
        self.show()
        drawer = self.wait_for_drawer()
        drawer.close_drawer()
        transport = self.window.overlays.transport
        transport.show_live("Channel 1", "")
        QTest.mouseClick(
            transport,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            transport.button_rect("search").center().toPoint(),
        )
        self.assertTrue(self.window.screens.library_shown())
        self.assertEqual(self.window.library_controller.mode, "search")

    def test_f11_toggles_fullscreen_in_the_library(self):
        self.show()
        self.wait_for_drawer()
        self.window.screens.open_library("movies")
        QTest.keyClick(self.window, Qt.Key.Key_F11)
        self.assertTrue(wait_until(self.window.isFullScreen))
        self.assertTrue(self.window.screens.library_shown())

    # ---- mini player --------------------------------------------------------------------------

    def assert_mini(self):
        flags = self.window.windowFlags()
        self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
        screen = self.window.screen()
        available = screen.availableGeometry()
        mini = self.window.geometry()
        self.assertEqual(mini.width(), round(screen.geometry().width() * 0.25))
        self.assertAlmostEqual(mini.height(), mini.width() * 9 / 16, delta=1)
        self.assertTrue(available.contains(mini))
        self.assertLessEqual(available.right() - mini.right(), 20)
        self.assertLessEqual(available.bottom() - mini.bottom(), 20)

    def assert_not_mini(self):
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

    def test_mini_player_shrinks_to_the_corner_and_restores(self):
        self.show()
        self.window.setGeometry(100, 100, 960, 540)
        self.assertTrue(wait_until(lambda: self.window.geometry().width() == 960))
        before = self.window.geometry()
        transport = self.window.overlays.transport
        self.mini()
        self.assert_mini()
        self.assertEqual(transport.icon("mini"), "full_window")  # its button goes back
        self.mini()
        self.assert_not_mini()
        self.assertEqual(transport.icon("mini"), "mini_player")
        self.assertTrue(wait_until(lambda: self.window.geometry() == before))

    def test_mini_player_from_fullscreen_waits_for_the_fullscreen_exit(self):
        self.show()
        self.window.setGeometry(100, 100, 960, 540)
        self.assertTrue(wait_until(lambda: self.window.geometry().width() == 960))
        QTest.keyClick(self.window, Qt.Key.Key_F)
        self.assertTrue(wait_until(self.window.isFullScreen))
        self.assertEqual(self.window.overlays.transport.icon("fullscreen"), "exit_fullscreen")
        self.mini()
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(
            wait_until(lambda: self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        )
        self.assertFalse(self.window.isFullScreen())
        self.assert_mini()
        self.mini()
        self.assert_not_mini()
        self.assertTrue(wait_until(lambda: self.window.geometry().width() == 960))

    def on_top(self) -> bool:
        return bool(self.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

    def test_keep_on_top_stays_above_other_windows_and_is_saved(self):
        self.show()
        action = self.window.menus.keep_on_top
        self.assertTrue(action.isCheckable())
        self.assertFalse(action.isChecked())
        action.trigger()
        self.assertTrue(self.on_top())
        self.assertTrue(self.window.isVisible())
        self.assertIs(self.window.config_manager.keep_on_top, True)
        action.trigger()
        self.assertFalse(self.on_top())
        self.assertIs(self.window.config_manager.keep_on_top, False)

    def test_the_mini_player_leaves_keep_on_top_as_chosen(self):
        self.show()
        action = self.window.menus.keep_on_top
        action.trigger()
        self.mini()
        self.assert_mini()
        self.mini()
        self.assertTrue(self.on_top())
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        # Turned off while the mini player shows: the mini player stays on top until it ends.
        self.mini()
        action.trigger()
        self.assert_mini()
        self.mini()
        self.assert_not_mini()

    def test_keep_on_top_chosen_in_fullscreen_applies_once_it_ends(self):
        self.show()
        QTest.keyClick(self.window, Qt.Key.Key_F)
        self.assertTrue(wait_until(self.window.isFullScreen))
        self.window.menus.keep_on_top.trigger()
        self.assertTrue(self.window.isFullScreen())
        self.assertFalse(self.on_top())
        QTest.keyClick(self.window, Qt.Key.Key_F)
        self.assertTrue(wait_until(lambda: not self.window.isFullScreen()))
        self.assertTrue(wait_until(self.on_top))

    def test_keep_on_top_chosen_while_minimized_leaves_it_minimized_until_it_is_back(self):
        self.show()
        self.window.showMinimized()
        self.assertTrue(wait_until(self.window.isMinimized))
        self.window.menus.keep_on_top.trigger()
        self.assertTrue(self.window.isMinimized())
        self.assertFalse(self.on_top())
        self.window.showNormal()
        self.assertTrue(wait_until(self.on_top))

    def test_mini_player_gives_a_maximized_window_back_maximized(self):
        self.show()
        self.window.showMaximized()
        self.assertTrue(wait_until(self.window.isMaximized))
        self.mini()
        self.assertFalse(self.window.isMaximized())
        self.assert_mini()
        self.mini()
        self.assertTrue(wait_until(self.window.isMaximized))
        self.assert_not_mini()

    def test_mini_player_moves_when_the_video_is_dragged(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.mini()
        self.assert_mini()
        start = self.window.pos()
        surface = self.window.surface
        QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
        QTest.mouseMove(surface, QPoint(10, 20))
        QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=QPoint(10, 20))
        self.assertEqual(self.window.pos(), start + QPoint(-30, -20))
        elapse(QApplication.doubleClickInterval() + 100)
        self.assertFalse(drawer.isVisible())  # the drag is not a click on the video

    def drag_video_on(self, platform):
        """A drag on the mini player's video as Qt platform `platform` has it: how far the
        window moved, and whether the window manager was asked to move it."""
        self.show()
        self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.mini()
        self.assert_mini()
        start = self.window.pos()
        surface = self.window.surface
        with (
            mock.patch("ui.tv_window.QGuiApplication.platformName", return_value=platform),
            mock.patch.object(QWindow, "startSystemMove", return_value=True) as asked,
        ):
            QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
            QTest.mouseMove(surface, QPoint(10, 20))
            QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=QPoint(10, 20))
        return self.window.pos() - start, asked.called

    def test_on_x11_the_mini_player_moves_itself_when_the_video_is_dragged(self):
        # 2.16.6 handed this drag to the window manager on X11 too (startSystemMove). The press
        # is on the video surface, a native child window, and KWin (XWayland) then puts the
        # window's corner at the pointer and keeps it there ("pip player drag is broken"); a
        # window it holds as maximized one way it also gives that size back.
        moved, asked = self.drag_video_on("xcb")
        self.assertEqual(moved, QPoint(-30, -20))
        self.assertFalse(asked)

    def test_on_wayland_the_window_manager_moves_the_mini_player(self):
        # A Wayland client cannot place its own window: only the compositor moves it.
        _moved, asked = self.drag_video_on("wayland")
        self.assertTrue(asked)

    def press_and_hold(self):
        """Press on the video and hold past the double-click interval (the click is due)."""
        QTest.mousePress(self.window.surface, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
        elapse(QApplication.doubleClickInterval() + 100)

    def test_mini_player_drag_after_a_long_hold_is_not_a_click(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.mini()
        start = self.window.pos()
        self.press_and_hold()
        QTest.mouseMove(self.window.surface, QPoint(10, 20))
        QTest.mouseRelease(self.window.surface, Qt.MouseButton.LeftButton, pos=QPoint(10, 20))
        self.assertEqual(self.window.pos(), start + QPoint(-30, -20))
        elapse(100)
        self.assertFalse(drawer.isVisible())

    def test_mini_player_long_press_without_a_drag_is_a_click(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.mini()
        self.press_and_hold()
        self.assertFalse(drawer.isVisible())  # not while the button is still down
        QTest.mouseRelease(self.window.surface, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
        self.assertTrue(wait_until(drawer.isVisible))

    def test_the_first_click_after_the_mini_player_is_not_swallowed(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.mini()
        self.press_and_hold()
        QTest.mouseMove(self.window.surface, QPoint(10, 20))
        QTest.mouseRelease(self.window.surface, Qt.MouseButton.LeftButton, pos=QPoint(10, 20))
        self.mini()  # back to the normal window
        self.assert_not_mini()
        drawer.close_drawer()
        self.window.host.clicked.emit()  # a click on the video around an overlay
        self.assertTrue(drawer.isVisible())

    # ---- closing ------------------------------------------------------------------------------

    def test_close_stops_the_catalog_before_new_jobs_can_start(self):
        # A provider setup still running when the close begins must not start an EPG load.
        catalog = self.tv_catalog()
        gate = threading.Event()
        self.addCleanup(gate.set)
        create_setup = catalog.factory.provider_setup

        def held_setup(*args):
            worker = create_setup(*args)
            run = worker.run
            worker.run = lambda: (gate.wait(5), run())
            return worker

        started = []
        run_worker = catalog.runner.run_worker

        def record(*args, **kwargs):
            started.append(self.window.isVisible() and closing)
            return run_worker(*args, **kwargs)

        closing = False
        with (
            mock.patch.object(catalog.factory, "provider_setup", side_effect=held_setup),
            mock.patch.object(catalog.runner, "run_worker", side_effect=record),
        ):
            self.show()
            self.assertTrue(wait_until(lambda: len(started) == 1))  # the setup
            closing = True
            self.assertFalse(self.window.close())
            gate.set()
            self.close_window()
        self.assertEqual(started, [False])

    def test_close_stops_then_saves_and_releases_vlc_while_still_visible(self):
        # On macOS libVLC removes its video view on the run loop after a stop; closing the
        # window in the same call crashed. The indexes are saved after the thread wait.
        self.show()
        self.wait_for_drawer()
        window, calls = self.window, []
        waits = iter([True, True, False])

        def pending():
            calls.append("wait")
            return next(waits, False)

        with (
            mock.patch.object(window.catalogs, "shutdown", side_effect=lambda: calls.append("x")),
            mock.patch.object(window.session, "stop", side_effect=lambda: calls.append("stop")),
            mock.patch.object(
                window.session,
                "release",
                side_effect=lambda: calls.append(("release", window.isVisible())),
            ),
            mock.patch.object(
                self.image_manager, "save_index", side_effect=lambda: calls.append("images")
            ),
            mock.patch.object(
                window.catalogs, "save_epg_indexes", side_effect=lambda: calls.append("epg")
            ),
            mock.patch("ui.tv_window.has_pending_threads", side_effect=pending),
        ):
            self.assertFalse(window.close())
            self.assertEqual(calls, ["x", "stop"])
            self.assertTrue(window.isVisible())
            self.assertTrue(wait_until(lambda: not window.isVisible()))
        self.assertEqual(
            calls,
            ["x", "stop", "wait", "wait", "wait", "images", "epg", ("release", True), "wait"],
        )  # the last check is the final step's, just before the window closes

    def visible_when_shown(self):
        """Record, for each toast shown, whether one was already visible."""
        toast, seen = self.window.overlays.toast, []
        show_message = toast.show_message

        def record(text, kind="info", ms=3000):
            seen.append(toast.isVisible())
            show_message(text, kind, ms)

        toast.show_message = record
        return seen

    def test_closing_notice_stays_visible_for_the_whole_wait(self):
        self.app_close_steps()
        self.show()
        self.wait_for_drawer()
        toast = self.window.overlays.toast
        waiting = [True]
        with mock.patch("ui.tv_window.has_pending_threads", side_effect=lambda: waiting[0]):
            self.assertFalse(self.window.close())
            self.assertTrue(wait_until(lambda: (CLOSING_TEXT, "info") in self.toasts))
            for _ in range(3):  # stays up while the wait lasts
                elapse(400)
                self.assertTrue(toast.isVisible())
                self.assertEqual(self.toasts[-1], (CLOSING_TEXT, "info"))
            self.assertEqual(self.toasts.count((CLOSING_TEXT, "info")), 1)  # not laid out again
            waiting[0] = False
            self.assertTrue(wait_until(lambda: not self.window.isVisible()))

    def test_closing_notice_is_shown_again_only_after_it_hid(self):
        self.app_close_steps()
        self.show()
        self.wait_for_drawer()
        shown_over = self.visible_when_shown()
        waiting = [True]
        with (
            mock.patch("ui.tv_window.has_pending_threads", side_effect=lambda: waiting[0]),
            mock.patch("ui.tv_window.CLOSING_NOTICE_MS", 200),
        ):
            self.assertFalse(self.window.close())
            self.assertTrue(wait_until(lambda: self.toasts.count((CLOSING_TEXT, "info")) >= 3))
            waiting[0] = False
            self.assertTrue(wait_until(lambda: not self.window.isVisible()))
        self.assertNotIn(True, shown_over)

    def test_repeated_close_keeps_a_single_retry_timer(self):
        # Quit pressed again and again while a worker is pending must not multiply retries.
        self.app_close_steps()
        self.show()
        self.wait_for_drawer()
        checks, waiting = [], [True]

        def pending():
            checks.append(time.monotonic())
            return waiting[0]

        with mock.patch("ui.tv_window.has_pending_threads", side_effect=pending):
            for _ in range(20):
                self.assertFalse(self.window.close())
            retries = [
                t
                for t in self.window.findChildren(QTimer)
                if t.isActive() and t.isSingleShot() and t.interval() == CLOSE_RETRY_MS
            ]
            self.assertEqual(retries, [self.window.close_retry])
            started = time.monotonic()
            elapse(500)
            waited_ms = (time.monotonic() - started) * 1000  # more on a stalled runner
            in_window = [c for c in checks if c >= started]
            self.assertLessEqual(len(in_window), waited_ms // CLOSE_RETRY_MS + 2)  # one chain
            waiting[0] = False
            self.assertTrue(wait_until(lambda: not self.window.isVisible()))

    def test_the_wait_for_background_work_is_bounded(self):
        self.show()
        self.wait_for_drawer()
        with (
            mock.patch("ui.tv_window.has_pending_threads", return_value=True),
            mock.patch("ui.tv_window.CLOSE_THREAD_WAIT_MS", 300),
            mock.patch("ui.tv_window._pending_thread_names", return_value=["EpgLoadWorker"]),
            mock.patch("ui.tv_window.atexit") as at_exit,
            self.assertLogs("ui.tv_window", "WARNING") as logs,
        ):
            self.assertFalse(self.window.close())
            self.assertTrue(wait_until(lambda: not self.window.isVisible()))
        self.assertIn("EpgLoadWorker", "\n".join(logs.output))
        at_exit.register.assert_called_once_with(_exit_now)  # leaves without destroying it

    def test_a_late_close_retry_after_closing_does_nothing(self):
        self.show()
        self.close_window()
        with mock.patch("ui.tv_window.has_pending_threads") as pending:
            self.assertTrue(self.window.close())
        pending.assert_not_called()

    def test_input_is_ignored_while_closing(self):
        self.show()
        drawer = self.wait_for_drawer()
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertFalse(drawer.isVisible())
        waiting = [True]
        with mock.patch("ui.tv_window.has_pending_threads", side_effect=lambda: waiting[0]):
            self.assertFalse(self.window.close())
            self.menu_actions()["Settings…"].trigger()
            QTest.keyClick(self.window, Qt.Key.Key_F)
            QTest.keyClick(self.window, Qt.Key.Key_Return)
            self.window.toggle_fullscreen()
            self.window.toggle_mini_player()
            elapse(50)
            self.assertFalse(self.window.settings.visible())
            self.assertFalse(self.window.isFullScreen())
            self.assert_not_mini()
            self.assertFalse(drawer.isVisible())
            waiting[0] = False
            self.assertTrue(wait_until(lambda: not self.window.isVisible()))


STUCK_WORKER_SCRIPT = r"""
import os, sys, tempfile, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QITV_CONFIG_DIR"] = tempfile.mkdtemp(prefix="qitv-stuck-")
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication
from services.config_manager import ConfigManager
from services.epg_manager import EpgManager
from services.image_manager import ImageManager
from services.provider_manager import ProviderManager
from tests.fixtures.local_provider import seed_channels, write_local_provider
import ui.tv_window as tw

app = QApplication([])
tw.CLOSE_THREAD_WAIT_MS = 300
tw.create_instance = lambda *args: None
provider = write_local_provider(os.environ["QITV_CONFIG_DIR"])
config = ConfigManager()
providers = ProviderManager(config)
seed_channels(providers, provider)
images = ImageManager(config, 1 << 20)
window = tw.TVWindow(app, config, providers, images, EpgManager(config, providers))


class StuckWorker(QObject):
    finished = Signal(object)
    error = Signal(str)

    def run(self):
        time.sleep(30)


runner = window.catalogs.catalog(window.catalog.source()).runner
runner.run_worker(StuckWorker(), lambda *a: None, lambda *a: None)
window.show()
QTimer.singleShot(300, window.close)
print("exec returned", app.exec(), flush=True)
"""


HELPER_CHILD_EXIT_SCRIPT = r"""
import multiprocessing, time
import ui.tv_window as tw

if __name__ == "__main__":
    child = multiprocessing.get_context("spawn").Process(target=time.sleep, args=(60,), daemon=True)
    child.start()
    print("child", child.pid, flush=True)
    tw._exit_now()
"""


class StuckWorkerExitTests(unittest.TestCase):
    def test_the_abandoning_exit_ends_the_helper_processes(self):
        # os._exit skips multiprocessing's own exit handler, which ends daemon children:
        # the time-shift helper (with its provider connections) must not outlive QiTV.
        repo = Path(__file__).resolve().parent.parent
        directory = tempfile.TemporaryDirectory(prefix="qitv-exit-")
        self.addCleanup(directory.cleanup)
        out_path = Path(directory.name) / "out.txt"
        # Files, not pipes: a child left running would hold a pipe open until it ends.
        with open(out_path, "w") as out:
            process = subprocess.Popen(
                [sys.executable, "-c", HELPER_CHILD_EXIT_SCRIPT],
                cwd=repo,
                env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                stdout=out,
                stderr=subprocess.STDOUT,
            )
            returncode = process.wait(timeout=60)
        output = out_path.read_text()
        self.assertEqual(returncode, ABANDONED_EXIT_CODE, output[-2000:])
        pid = int(output.split("child", 1)[1].split()[0])
        running = still_running([pid], 5)
        self.addCleanup(terminate, running)
        self.assertEqual(running, [])

    def test_quits_cleanly_when_a_worker_never_finishes(self):
        # Qt aborts the process if a QThread that still runs is destroyed at exit.
        repo = Path(__file__).resolve().parent.parent
        env = {**os.environ, "QT_LOGGING_RULES": "qt.qpa.*=false"}
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-c", STUCK_WORKER_SCRIPT],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        # Abandoned work is a failure for whoever ran QiTV (not 0), but no abort.
        self.assertEqual(result.returncode, ABANDONED_EXIT_CODE, result.stderr[-2000:])
        self.assertNotEqual(ABANDONED_EXIT_CODE, 0)
        self.assertIn("exec returned 0", result.stdout)
        self.assertIn("StuckWorker", result.stderr)  # the WARNING names it
        self.assertNotIn("Destroyed while thread", result.stderr)
        self.assertLess(time.monotonic() - started, 25)  # not waiting for the worker


FAR_LIST = 11_000  # one provider's live channels, numbered 1 to 11,000


class RecordingsIndexWindowTests(WindowCase):  # 2.9.7
    def test_a_recording_started_with_r_is_noted_in_the_index(self):
        channel = {"name": "Northwind News", "id": "7", "logo": "http://logos.test/7.png"}
        self.window.controller.note_recording("/r/x.ts", channel, "Evening News", 1_000.0)
        entry = self.window.recordings_index.get("/r/x.ts")
        self.assertEqual((entry["title"], entry["channel"]), ("Evening News", "Northwind News"))
        self.assertEqual(
            (entry["logo"], entry["start"], entry["stop"]), (channel["logo"], 1_000.0, None)
        )
        self.assertIs(self.window.screens.recordings._index, self.window.recordings_index)
        self.window.controller.note_recording_end("/r/x.ts")  # R again: it stops now
        self.assertGreater(self.window.recordings_index.get("/r/x.ts")["stop"], 1_000.0)


class SkipAiringWindowTests(WindowCase):  # 2.9.7
    def test_the_guide_cancel_on_a_series_airing_skips_it_and_the_series_stays(self):
        from datetime import datetime, timedelta

        from services.epg_view import Programme

        channel = {"name": "Northwind News", "id": "7", "_provider": "P"}
        start = datetime.now().astimezone() + timedelta(hours=2)
        airing = Programme("Evening News", start, start + timedelta(hours=1), "", None)
        schedule = self.window.recording_schedule
        item = schedule.add_series(channel, "Evening News")
        self.window.cancel_programme(channel, airing)
        self.assertEqual([i["id"] for i in schedule.items()], [item["id"]])
        self.assertTrue(schedule.is_skipped(item["id"], start.timestamp()))

    def test_the_guide_cancel_on_a_series_airing_goes_through_the_scheduler(self):
        from datetime import datetime, timedelta
        from types import SimpleNamespace

        from services.epg_view import Programme

        channel = {"name": "Northwind News", "id": "7", "_provider": "P"}
        start = datetime.now().astimezone() - timedelta(minutes=5)
        airing = Programme("Evening News", start, start + timedelta(hours=1), "", None)
        item = self.window.recording_schedule.add_series(channel, "Evening News")
        asked = []
        self.window.scheduler = SimpleNamespace(
            skip_airing=lambda item_id, at: asked.append((item_id, at)) or "stopped"
        )
        self.addCleanup(setattr, self.window, "scheduler", None)
        notes = []
        self.window.screens.notify = lambda text, *a, **k: notes.append(text)
        self.window.cancel_programme(channel, airing)
        self.assertEqual(asked, [(item["id"], start.timestamp())])
        self.assertIn("stopped recording", notes[-1])  # it was recording: said so

    def test_record_series_on_a_skipped_airing_brings_it_back(self):  # review
        from datetime import datetime, timedelta

        from services.epg_view import Programme

        channel = {"name": "Northwind News", "id": "7", "_provider": "P"}
        start = datetime.now().astimezone() + timedelta(hours=2)
        airing = Programme("Evening News", start, start + timedelta(hours=1), "", None)
        schedule = self.window.recording_schedule
        item = schedule.add_series(channel, "Evening News")
        schedule.skip(item["id"], start.timestamp())
        self.window.schedule_programme(channel, airing, True)
        self.assertFalse(schedule.is_skipped(item["id"], start.timestamp()))
        self.assertTrue(schedule.is_scheduled(channel, airing))

    def test_the_guide_cancel_on_a_one_time_recording_cancels_it(self):
        from datetime import datetime, timedelta

        from services.epg_view import Programme

        channel = {"name": "Northwind News", "id": "7", "_provider": "P"}
        start = datetime.now().astimezone() + timedelta(hours=2)
        once = Programme("Evening News", start, start + timedelta(hours=1), "", None)
        schedule = self.window.recording_schedule
        schedule.add_once(channel, once)
        self.window.cancel_programme(channel, once)
        self.assertEqual(schedule.items(), [])


class RecorderHomeWindowTests(WindowCase):  # 2.9.7: the Recordings tab's home, wired
    def channel_and_airing(self, hours=2):
        from datetime import datetime, timedelta

        from services.epg_view import Programme

        channel = {"name": "Northwind News", "id": "7", "_provider": "P"}
        start = datetime.now().astimezone() + timedelta(hours=hours)
        return channel, Programme("Evening News", start, start + timedelta(hours=1), "", None)

    def test_the_homes_guide_records_and_cancels_through_the_window(self):
        guide = self.window.library_page.home.guide
        channel, airing = self.channel_and_airing()
        guide.recordRequested.emit(channel, airing, True)
        schedule = self.window.recording_schedule
        (item,) = schedule.items()
        self.assertEqual(item["kind"], "series")
        self.assertEqual(guide._mark(channel, airing), "series")
        guide.skipRequested.emit(channel, airing)
        self.assertTrue(schedule.is_skipped(item["id"], airing.start.timestamp()))
        guide.cancelSeriesRequested.emit(channel, airing)
        self.assertEqual(schedule.items(), [])

    def test_record_at_a_time_is_a_card_on_the_library_page(self):  # 2.13.1: no window
        window = self.window
        self.show()
        self.wait_for_drawer()
        self.assertTrue(wait_until(lambda: window.catalog.items("live", ALL_GROUP_ID)))
        window.record_at(window.catalog.items("live", ALL_GROUP_ID)[0])  # a channel's own
        self.assertTrue(window.record_card.isVisible())  # over the picture, its host shown
        self.assertIn(window.record_card, window.host.visible_overlays())
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertTrue(window.record_card.isHidden())
        window.screens.open_recordings()
        self.assertTrue(window.screens.library_shown())
        desk = window.screens.recordings_desk
        desk.record_at()  # its Record at a time…
        card = desk.card()
        self.assertTrue(card.isVisible())
        self.assertIs(card.parentWidget(), window.library_page)
        self.assertEqual(card.focus(), ("field", "channel"))
        QTest.keyClick(window, Qt.Key.Key_Down)  # the window's keys, in the Library's context
        self.assertEqual(card.focus(), ("field", "name"))
        for key in (Qt.Key.Key_A, Qt.Key.Key_Space, Qt.Key.Key_1, Qt.Key.Key_Slash):
            QTest.keyClick(window, key, Qt.KeyboardModifier.NoModifier)
        # Letters, a space, digits and "/" (the Library's search key elsewhere) type
        self.assertEqual(card.values()["name"], "a 1/")
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertTrue(card.isHidden())
        self.assertTrue(window.screens.library_shown())  # Esc closed the card alone
        desk.record_at()
        window.screens.open_library("movies")  # Ctrl+2: the Recordings tab left, the card too
        self.assertTrue(card.isHidden())
        window.screens.open_recordings()
        desk.record_at()
        window.screens.back_to_tv()  # the Library left: the card goes with it
        self.assertTrue(card.isHidden())

    def test_record_at_a_time_from_the_mini_player_is_asked_in_the_window(self):  # 2.13.1
        window = self.window
        self.show()
        self.wait_for_drawer()
        self.assertTrue(wait_until(lambda: window.catalog.items("live", ALL_GROUP_ID)))
        self.mini()
        self.assertTrue(window.mini_player_active())
        window.record_at(window.catalog.items("live", ALL_GROUP_ID)[0])  # asked: it makes way
        self.assertFalse(window.mini_player_active())
        self.assertTrue(window.record_card.isVisible())

    def test_a_timer_shows_as_a_band_on_its_channel(self):
        channel, _airing = self.channel_and_airing()
        self.window.recording_schedule.add_timer(channel, begin=21 * 60, minutes=90, days=range(7))
        bands = self.window.library_page.home.guide._bands(channel)
        self.assertTrue(bands)
        start, stop, _name = bands[0]
        self.assertEqual(stop - start, 90 * 60)

    def test_the_home_follows_the_desk(self):
        home = self.window.library_page.home
        channel, airing = self.channel_and_airing(hours=1)
        self.window.recording_schedule.add_once(channel, airing)
        self.window.screens.recordings_desk.refresh()
        self.assertEqual(home._hero.next.title, "Evening News")

    def test_the_guide_follows_lists_that_load_later_unless_a_source_was_chosen(self):
        pages = self.window.screens
        guide = self.window.library_page.home.guide
        loaded = [{"id": "1", "name": "Northwind News"}]
        self.window.nav.all_live_items = lambda: loaded
        self.window.nav.favorite_items = lambda: []
        self.window.nav.recent_items = lambda: []
        self.window.nav.live_version = lambda: ("loaded",)  # the lists loaded
        pages.recordings_desk.refresh()
        self.assertEqual([c["name"] for c in guide.channels()], ["Northwind News"])
        pages._choose_guide_source("@favorites")
        pages.recordings_desk.refresh()
        self.assertEqual(guide.channels(), [])  # the viewer's choice stays

    def test_the_guides_channels_are_rebuilt_only_when_the_lists_change(self):  # review 7
        pages = self.window.screens
        nav = self.window.nav
        walks, version = [], ["one"]
        nav.favorite_items = lambda: []
        nav.recent_items = lambda: []
        nav.all_live_items = lambda: walks.append(True) or [{"id": "1", "name": "One"}]
        nav.live_version = lambda: tuple(version)
        pages.recordings_desk.refresh()
        walks.clear()
        for _ in range(3):  # the desk's two-second refreshes
            pages.recordings_desk.refresh()
        self.assertEqual(walks, [])
        version[0] = "two"  # a list loaded
        pages.recordings_desk.refresh()
        self.assertEqual(len(walks), 1)

    def test_the_homes_guide_reads_a_guide_that_loads_and_follows_the_clock(self):
        pages = self.window.screens
        guide = self.window.library_page.home.guide
        guide._cache[("P", "7", 0.0)] = ["stale"]
        self.window.catalog.epgReady.emit()
        self.assertEqual(guide._cache, {})
        followed = []
        guide.follow_now = lambda: followed.append(True)
        pages.recordings_desk.refresh()
        self.assertTrue(followed)

    def test_the_home_names_providers_only_with_two_and_avoids_the_corner_player(self):
        pages = self.window.screens
        home = self.window.library_page.home
        catalog = self.window.library_catalog
        catalog.provider_names = lambda: ["Demo TV"]
        pages.recordings_desk.refresh()
        self.assertFalse(home._name_providers)
        catalog.provider_names = lambda: ["Demo TV", "Harbor IPTV"]
        pages.recordings_desk.refresh()
        self.assertTrue(home._name_providers)
        self.assertIs(home._avoid, self.window.player_page)

    def test_back_from_a_recording_the_tab_follows_again(self):  # review 5
        pages = self.window.screens
        pages.open_recordings()
        self.assertTrue(pages.recordings_desk.shown())
        pages._show_page(self.window.player_page)  # a recording plays
        self.assertFalse(pages.recordings_desk.shown())
        pages._show_page(self.window.library_page)  # ‹ Library, Esc
        self.assertTrue(pages.recordings_desk.shown())

    def test_the_homes_guide_reaches_as_far_as_the_guide_list(self):  # final review 2
        self.window.config_manager.epg_list_window_hours = 24
        self.window.screens.recordings_desk.refresh()
        guide = self.window.library_page.home.guide
        self.assertEqual(guide._reach, 24.0)
        self.window.config_manager.epg_list_window_hours = 0
        self.window.screens.recordings_desk.refresh()
        self.assertEqual(guide._reach, 0.0)

    def test_the_rails_find_reads_the_guides_channels_first_then_every_channel(self):
        pages = self.window.screens
        ctl = pages.library_controller
        near = [{"id": "1", "name": "Northwind News"}]
        wide = [{"id": "1", "name": "Northwind News"}, {"id": "2", "name": "Harbor Sports"}]
        self.window.library_page.home.guide.set_channels(near)
        self.window.nav.all_live_items = lambda: wide
        self.assertEqual(ctl.find_sources()[:2], [near, wide])
        self.assertEqual(list(ctl.find_sources()[2]), [])  # one provider: no wider reach
        channel, airing = self.channel_and_airing()
        ctl.record_found(channel, airing, False)
        self.assertEqual([i["kind"] for i in self.window.recording_schedule.items()], ["once"])

    def two_providers(self):
        """A second provider, ready, with one live channel."""
        from types import SimpleNamespace

        other = {"id": "9", "name": "Southgate One", "_provider": "Harbor IPTV"}
        group = SimpleNamespace(id="g", title="News", header=False)
        catalog = SimpleNamespace(
            groups=lambda section: [group], items=lambda section, gid: [other]
        )
        catalogs = self.window.catalogs
        names = [self.window.library_catalog.provider_names()[0], "Harbor IPTV"]
        self.window.library_catalog.provider_names = lambda: names
        catalogs.names = lambda: names
        catalogs.is_ready = lambda name: name == "Harbor IPTV"
        real = catalogs.catalog
        catalogs.catalog = lambda name: catalog if name == "Harbor IPTV" else real(name)
        return other

    def test_with_two_providers_the_find_reaches_every_providers_channels(self):  # review 4
        other = self.two_providers()
        sources = self.window.screens.library_controller.find_sources()
        self.assertIn(other, [c for source in sources for c in source])

    def test_another_providers_hidden_channels_stay_hidden_while_locked(self):  # review 4
        from types import SimpleNamespace

        from services import parental

        other = self.two_providers()
        guard = parental.Parental(SimpleNamespace(parental=None, save_config=lambda: None))
        guard.set_pin("1234")
        guard.hide_item("live", dict(other))
        previous = parental.installed()
        parental.install(guard)
        self.addCleanup(parental.install, previous)
        sources = self.window.screens.library_controller.find_sources()
        self.assertNotIn(other, [c for source in sources for c in source])
        pages = self.window.screens
        pages._choose_guide_source(dict(pages.guide_sources())["Harbor IPTV"])
        self.assertEqual(self.window.library_page.home.guide.channels(), [])

    def test_with_two_providers_the_guide_can_show_another_providers_channels(self):
        other = self.two_providers()
        pages = self.window.screens
        labels = dict(pages.guide_sources())
        self.assertIn("Harbor IPTV", labels)
        pages._choose_guide_source(labels["Harbor IPTV"])
        self.assertEqual(self.window.library_page.home.guide.channels(), [other])
        pages.recordings_desk._shown = True  # the tab shows: its guide's providers are read
        self.assertIn("Harbor IPTV", self.window.controller.guides_in_use())

    def test_the_guides_source_menu_lists_favorites_recent_and_all(self):
        labels = [label for label, _key in self.window.screens.guide_sources()]
        self.assertEqual(labels[:3], ["★ Favorites", "Recent", "All channels"])
        pages = self.window.screens
        pages._guide_source_menu(self.window.library_page.mapToGlobal(QPoint(20, 20)))
        menu = self.window.library_menu.menu()  # 2.13.1: painted on the Library's page
        self.assertEqual(menu.texts(), labels)
        keys = [key for _label, key in pages.guide_sources()]
        ticked = [entry.checked for entry in menu.entries]
        self.assertEqual(ticked, [key == pages._guide_source for key in keys])
        self.window.library_menu.handle(Action.NAV_HOME)
        self.window.library_menu.handle(Action.NAV_ACTIVATE)  # ★ Favorites
        self.assertEqual(pages._guide_source, keys[0])


class FarChannelWindowTests(WindowCase):
    """Channel 9594 of a provider's 11,000, typed while another plays: the channel list and
    the fast-zap column rest on it through the guide's and the logos' updates (reported on
    2.3.0: "currently i am watching channel 9594 but my list shows and flick-refreshes towards
    995-ish not thousands")."""

    def seed(self, provider):
        url = channel_urls()[0]
        contents = [
            {
                "id": n,
                "group": "Fixture",
                "name": f"Channel {n}",
                "logo": None,
                "cmd": f"{url}?{n}",
                "tv_genre_id": "Fixture",
                "number": str(n),
            }
            for n in range(1, FAR_LIST + 1)
        ]
        manager = self.provider_manager
        manager.current_provider = provider
        manager.current_provider_content = {
            "itv": {
                "categories": [{"id": "*", "title": "All"}, {"id": "Fixture", "title": "Fixture"}],
                "contents": contents,
                "sorted_channels": {"Fixture": list(range(len(contents)))},
            }
        }
        manager.mark_content_fresh("itv")
        manager.save_provider()

    def rests_on(self, view, row):
        """Whether the list's layout is done and the row is in sight."""
        model = view.model()
        last, rect = view.visualRect(model.index(model.rowCount() - 1)), view.visualRect(
            model.index(row)
        )
        return last.isValid() and rect.isValid() and view.viewport().rect().contains(rect)

    def refresh_while_watching(self, view):
        """A guide loads and a logo arrives: the list does not move, not even for a moment."""
        moves = []
        view.verticalScrollBar().valueChanged.connect(moves.append)
        self.window.controller.guides_changed()
        view.model()._logos.logoReady.emit("http://127.0.0.1:9/logo.png")
        elapse(50)
        self.assertEqual(moves, [])

    def test_the_lists_rest_on_a_channel_typed_far_down_the_list(self):
        self.open_first_channel()
        window, drawer, column = (
            self.window,
            self.window.overlays.drawer,
            self.window.overlays.column,
        )
        self.assertTrue(wait_until(lambda: not drawer.isVisible()))
        for key in (Qt.Key.Key_9, Qt.Key.Key_5, Qt.Key.Key_9, Qt.Key.Key_4):
            QTest.keyClick(window, key)
        current = lambda: window.controller._current  # noqa: E731
        self.assertTrue(wait_until(lambda: current() and current().item["number"] == "9594"))
        QTest.keyClick(window, Qt.Key.Key_Return)  # the channel list
        self.assertTrue(wait_until(drawer.isVisible))
        self.assertEqual(drawer.highlighted().title, "Channel 9594")
        view = drawer._columns["right"].view
        self.assertTrue(wait_until(lambda: self.rests_on(view, 9593)))
        self.refresh_while_watching(view)
        self.assertTrue(self.rests_on(view, 9593))
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertTrue(wait_until(lambda: not drawer.isVisible()))
        QTest.keyClick(window, Qt.Key.Key_Down)  # two steps at once: the fast-zap column
        QTest.keyClick(window, Qt.Key.Key_Down)
        self.assertTrue(wait_until(column.isVisible))
        view = column._view
        self.assertEqual(view.currentIndex().row(), 9595)  # Channel 9596
        self.assertTrue(wait_until(lambda: self.rests_on(view, 9595)))
        self.refresh_while_watching(view)
        self.assertTrue(self.rests_on(view, 9595))


class GeometryRestoreTests(WindowCase):
    def prepare_config(self):
        positions = self.config.config["window_positions"]
        positions["tv_window"] = {"x": 140, "y": 90, "width": 1024, "height": 576}

    def test_restores_the_saved_geometry_at_construction(self):
        geometry = self.window.geometry()
        self.assertEqual(geometry.getRect(), (140, 90, 1024, 576))


class OffScreenRestoreTests(WindowCase):
    """A geometry saved on a monitor that is gone."""

    def prepare_config(self):
        positions = self.config.config["window_positions"]
        positions["tv_window"] = {"x": 5000, "y": 4000, "width": 640, "height": 400}

    def test_the_restored_window_is_moved_onto_the_screen_at_startup(self):
        self.show()
        window = self.window
        area = window.screen().availableGeometry()
        self.assertTrue(
            wait_until(lambda: area.contains(window.frameGeometry())), f"{window.geometry()}"
        )
        self.assertEqual(window.size().toTuple(), (640, 400))


class FitToAreaTests(unittest.TestCase):
    AREA = QRect(0, 25, 1024, 743)  # a 1024×768 display below the macOS menu bar
    TITLE = QMargins(0, 28, 0, 0)

    def test_a_window_that_fits_stays_put(self):
        rect = QRect(60, 103, 800, 450)
        self.assertEqual(fit_to_area(rect, self.TITLE, self.AREA), rect)

    def test_a_window_wider_than_the_screen_is_narrowed_and_moved_on(self):
        # CI macOS ARM: [60, 103, 1100, 620] came back from fullscreen at x = -256.
        fitted = fit_to_area(QRect(60, 103, 1100, 620), self.TITLE, self.AREA)
        self.assertEqual(fitted.getRect(), (0, 103, 1024, 620))

    def test_the_frame_stays_inside_on_every_edge(self):
        margins = QMargins(4, 30, 4, 4)
        for rect in (QRect(-300, 50, 500, 300), QRect(900, 600, 500, 300), QRect(10, 0, 400, 300)):
            fitted = fit_to_area(rect, margins, self.AREA)
            self.assertTrue(self.AREA.contains(fitted.marginsAdded(margins)), fitted)
            self.assertEqual(fitted.size(), rect.size())

    def test_a_window_taller_than_the_area_is_shortened(self):
        fitted = fit_to_area(QRect(0, 40, 600, 900), self.TITLE, self.AREA)
        self.assertEqual(fitted.getRect(), (0, 53, 600, 715))


class FullscreenExitTests(WindowCase):
    def test_a_change_asked_while_the_last_one_animates_waits_for_it(self):
        # AppKit drops a fullscreen change made while the previous one still animates: on
        # CI's macOS 15 a leave right after the entry left the window in fullscreen (macOS 13
        # too, within ~0.6 s). The second request waits for the platform to report the first.
        self.show()
        window, asked = self.window, []
        set_state = window.setWindowState

        def spy(state):
            asked.append(bool(state & Qt.WindowState.WindowFullScreen))
            set_state(state)

        with (
            mock.patch.object(window, "setWindowState", side_effect=spy),
            mock.patch.object(type(window), "_animates_fullscreen", return_value=True),
        ):
            window.toggle_fullscreen()
            window.toggle_fullscreen()  # at once: the entry has not been reported yet
            self.assertEqual(asked, [True])
            self.assertTrue(
                wait_until(lambda: asked == [True, False] and not window.isFullScreen()),
                f"{asked}",
            )
            window.toggle_fullscreen()
            window.leave_fullscreen()  # Esc right after F: the entry is undone once reported
            self.assertTrue(wait_until(lambda: asked[-1] is False and len(asked) == 4))
            self.assertTrue(wait_until(lambda: not window.isFullScreen()))

    def test_leaving_fullscreen_returns_inside_the_screen(self):
        # A display smaller than the window from before fullscreen (macOS put it off screen).
        self.show()
        window = self.window
        area = window.screen().availableGeometry()
        window.setGeometry(area.x() + 60, area.y() + 40, area.width() + 76, area.height() // 2)
        before = window.geometry()
        window.toggle_fullscreen()
        self.assertTrue(wait_until(window.isFullScreen))
        window.toggle_fullscreen()
        margins = frame_margins_of(window)
        expected = fit_to_area(before, margins, area)
        self.assertTrue(
            wait_until(lambda: not window.isFullScreen() and window.geometry() == expected),
            f"{window.geometry()} != {expected}",
        )
        self.assertTrue(area.contains(window.frameGeometry()), window.frameGeometry())

    def test_an_exit_the_window_did_not_ask_for_returns_to_the_geometry_from_before(self):
        # The green button: the platform leaves fullscreen itself and may restore another
        # frame (macOS 26 restored the size first asked for).
        self.show()
        window = self.window
        area = window.screen().availableGeometry()
        window.setGeometry(area.x() + 40, area.y() + 40, area.width() // 2, area.height() // 2)
        before = window.geometry()
        window.toggle_fullscreen()
        self.assertTrue(wait_until(window.isFullScreen))
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowFullScreen)
        window.setGeometry(area.x(), area.y(), area.width() // 3, area.height() // 3)
        self.assertTrue(wait_until(lambda: window.geometry() == before), f"{window.geometry()}")

    def test_a_window_that_fits_comes_back_unchanged(self):
        self.show()
        window = self.window
        area = window.screen().availableGeometry()
        window.setGeometry(area.x() + 40, area.y() + 40, area.width() // 2, area.height() // 2)
        before = window.geometry()
        window.toggle_fullscreen()
        self.assertTrue(wait_until(window.isFullScreen))
        window.leave_fullscreen()
        self.assertTrue(wait_until(lambda: not window.isFullScreen()))
        elapse(100)
        self.assertEqual(window.geometry(), before)


@unittest.skipIf(INSTANCE is None, "libVLC is not available")
class VlcWindowTests(WindowCase):
    vlc_instance = INSTANCE

    def session_on(self, url, states=(PlaybackState.OPENING, PlaybackState.PLAYING)):
        session = self.window.session
        return lambda: session.url == url and session.state() in states

    def test_drawer_opens_and_enter_starts_the_first_channel(self):
        self.open_first_channel()
        self.assertTrue(wait_until(self.session_on(channel_urls()[0])))
        overlays = self.window.overlays
        self.assertFalse(overlays.drawer.isVisible())
        self.assertTrue(overlays.banner.isVisible())
        self.assertEqual(overlays.banner.info.name, "Channel 1")
        self.assertTrue(self.window.host.isVisible())

    def test_both_players_keep_what_channels_taught_beside_the_config(self):
        window = self.window
        tuning = window.live_tuning
        self.assertIs(window.live_session._tuning, tuning)
        self.assertIs(window.pip_live._tuning, tuning)
        self.assertEqual(tuning._path, os.path.join(self.config_dir, "live_tuning.json"))

    def test_k_and_j_move_the_channels_sound_and_the_panel_shows_it(self):
        # 2.2: on the large picture's player, kept for the channel in sound_sync.json.
        window = self.window
        self.assertEqual(window.sound_sync._path, os.path.join(self.config_dir, "sound_sync.json"))
        self.open_first_channel()
        self.assertTrue(wait_until(self.session_on(channel_urls()[0])))
        for key in (Qt.Key.Key_K, Qt.Key.Key_K, Qt.Key.Key_K, Qt.Key.Key_J):
            QTest.keyClick(window, key)
        self.assertEqual(window.session.audio_delay(), 100)
        self.assertIn(("Sound 100 ms later", "info"), self.toasts)
        channel = window.controller._current.item
        self.assertEqual(window.sound_sync.audio_ms(window.controller._sync_key(channel)), 100)
        window.controller.mouse_moved()  # the player controls, then ♫
        transport = window.overlays.transport
        self.assertTrue(transport.isVisible())
        transport.audioRequested.emit()
        panel = window.sound_panel
        self.assertTrue(panel.isVisible())
        self.assertIn(panel, window.host.visible_overlays())
        self.assertEqual(panel.model().sync.text, "Sound 100 ms later")
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertFalse(panel.isVisible())
        self.assertTrue(transport.isVisible())  # Esc closed the panel only

    def test_a_subtitle_file_dropped_on_the_window_or_its_overlays_shows(self):
        # 2.2: libVLC adds it to the stream that plays; its track is named after the file.
        window = self.window
        srt = subtitle_file(self)
        self.open_first_channel()
        self.assertTrue(wait_until(self.session_on(channel_urls()[0], (PlaybackState.PLAYING,))))
        # No subtitle file: taken all the same, as it may be a folder only the disk tells (Task
        # 11); it is none (gone), and says so. The channel plays on.
        notes = srt.with_suffix(".txt")
        self.assertEqual(drag_and_drop(window, [notes]), (True, True))
        text = f"Couldn't open “{notes.name}”"
        self.assertTrue(wait_until(lambda: (text, "error") in self.toasts), self.toasts)
        self.assertEqual(window.session.state(), PlaybackState.PLAYING)
        self.assertEqual(drag_and_drop(window.host, [srt]), (True, True))  # over the overlays
        session = window.session

        def shown():
            return dict(session.subtitle_tracks()).get(session.subtitle_track()) == srt.name

        self.assertTrue(wait_until(shown))
        self.assertIn((f"Subtitles: {srt.name}", "info"), self.toasts)
        self.assertEqual(drag_and_drop(window, [srt]), (True, True))  # on the video
        window.controller.mouse_moved()
        window.overlays.transport.subtitleRequested.emit()
        panel = window.subtitle_panel
        self.assertTrue(panel.isVisible())
        self.assertIn(srt.name, [row.text for row in panel.model().rows])
        QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(session.subtitle_delay(), 50)
        self.assertEqual(panel.model().sync.text, "Subtitles 50 ms later")

    def test_down_tunes_the_second_channel(self):
        self.open_first_channel()
        self.assertTrue(wait_until(self.session_on(channel_urls()[0])))
        QTest.keyClick(self.window, Qt.Key.Key_Down)
        self.assertTrue(wait_until(self.session_on(channel_urls()[1])))
        self.assertEqual(self.window.zap.context.current()["name"], "Channel 2")


class LivePipelineWindowTests(WindowCase):
    """A live channel on a local HTTP source plays through the time-shift pipeline."""

    vlc_instance = INSTANCE

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.payload = make_stream(60)  # 60 s of H.264 and AAC in MPEG-TS, about 2 MB

    def setUp(self):
        stop = threading.Event()
        paced = live_body(self.payload, stop)  # a live channel's: its backlog, then live
        route = lambda _request, _count: (200, {"Content-Type": "video/mp2t"}, paced)  # noqa: E731
        self.source = LocalSource({"/live/1.ts": route, "/live/2.ts": route})
        self.addCleanup(self.source.close)  # after the window closed (cleanups run last first)
        self.addCleanup(stop.set)
        urls = [f"{self.source.url}/live/1.ts", f"{self.source.url}/live/2.ts"]
        patcher = mock.patch("tests.fixtures.local_provider.channel_urls", return_value=urls)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def test_a_tuned_channel_plays_from_the_loopback_buffer(self):
        window = self.window
        modes = []
        window.live_session.modeChanged.connect(
            lambda mode: modes.append((mode, window.session.url, window.session.kind))
        )
        self.open_first_channel()
        self.assertTrue(wait_until(lambda: modes))
        mode, url, kind = modes[0]
        self.assertEqual(mode, "pipeline")
        self.assertTrue(url.startswith("http://127.0.0.1:"), url)
        self.assertNotEqual(urlsplit(url).port, self.source.server.server_port)
        # /<server token>/<session>/stream/<segment>.ts
        self.assertRegex(urlsplit(url).path, r"^/[0-9a-f]+/[0-9a-f]+/stream/\d+\.ts$")
        self.assertEqual(kind, PlayKind.LIVE_PIPELINE)
        self.assertEqual(window.budget.holders(PROVIDER_NAME), ["main"])
        self.assertEqual(window.engine.root_dir, Path(self.config_dir) / "timeshift")

    def test_close_parks_the_live_session_then_stops_the_engine_then_the_rest(self):
        # 2.6: the channel's buffer is kept (parked) for the next helper once something is
        # buffered (a stop before then: `keepable`); either way before the engine goes.
        window, order = self.window, []

        def spy(name, method):
            def call(*args, **kwargs):
                order.append(name)
                return method(*args, **kwargs)

            return call

        live, engine, catalog = window.live_session, window.engine, window.catalogs
        spied = ((live, "stop"), (live, "park"), (engine, "shutdown"), (catalog, "shutdown"))
        for obj, name in spied:
            patcher = mock.patch.object(
                obj, name, spy(f"{type(obj).__name__}.{name}", getattr(obj, name))
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        self.open_first_channel()
        self.assertTrue(wait_until(lambda: live.is_pipeline()))
        # Something buffered: the buffer is kept (on a fast helper this came before the close,
        # on a slower one after it, and the close stopped instead).
        self.assertTrue(wait_until(lambda: live.keepable()))
        order.clear()  # LiveSession.start() stops first too
        with self.assertNoLogs("services.live.live_session", "WARNING"):  # no close-cap warning
            self.close_window()  # it also checks that no background thread is left
        self.assertEqual(
            order[:3], ["LiveSession.park", "LiveEngine.shutdown", "Catalogs.shutdown"]
        )

    def test_a_windows_self_update_stops_the_pipeline_before_waiting_for_threads(self):
        self.show()
        self.assertTrue(wait_until(self.window.engine.is_available))
        with (
            mock.patch("services.update_checker.subprocess") as process,
            mock.patch.object(self.app, "closeAllWindows") as close_all,
        ):
            update_checker._perform_windows_update("C:/Downloads/qitv.exe", "https://release")
            self.assertTrue(wait_until(lambda: process.Popen.called))
        self.assertFalse(self.window.engine.is_available())
        self.assertEqual(process.Popen.call_args[0][0][:2], ["C:/Downloads/qitv.exe", "--replace"])
        close_all.assert_called_once_with()

    def test_a_self_update_that_cannot_launch_brings_time_shift_back(self):
        window = self.window
        modes = []
        window.live_session.modeChanged.connect(modes.append)
        self.open_first_channel()
        self.assertTrue(wait_until(lambda: modes == ["pipeline"]))
        first = window.engine
        with (
            mock.patch("services.update_checker.subprocess") as process,
            mock.patch.object(self.app, "closeAllWindows") as close_all,
        ):
            process.Popen.side_effect = OSError("not a valid application")
            update_checker._perform_windows_update("C:/Downloads/qitv.exe", "https://release")
            # Retried every 25 ms while VLC's stop job runs: wait inside the patches.
            self.assertTrue(wait_until(lambda: process.Popen.called and window.engine is not first))
        close_all.assert_not_called()
        self.assertIsNot(window.engine, first)
        self.assertFalse(first.is_available())
        self.assertTrue(wait_until(window.engine.is_available))
        hooks = [stop() for stop, _undo in update_checker._before_update]
        self.assertIn(window.stop_live, hooks)  # a later update stops it again
        # The channel plays again, time-shifted, on the new helper.
        self.assertTrue(wait_until(lambda: modes[-1:] == ["pipeline"] and len(modes) == 2))
        self.assertEqual(window.zap.context.current()["name"], "Channel 1")

    def test_pip_plays_two_channels_at_once_and_a_swap_restarts_neither(self):
        """Picture in picture: the fixture's two local channels in both pictures, then a swap."""
        window = self.window
        main, pip = window.session, window.pip_session
        live, pip_live = window.live_session, window.pip_live
        plays = {}
        for name, session in (("main", main), ("pip", pip)):
            patcher = mock.patch.object(session, "play", wraps=session.play)
            plays[name] = patcher.start()
            self.addCleanup(patcher.stop)

        def playing(session, live_session):
            return lambda: (live_session.is_pipeline() and session.state() is PlaybackState.PLAYING)

        self.open_first_channel()
        self.assertTrue(wait_until(playing(main, live)))
        QTest.keyClick(self.window, Qt.Key.Key_Down)  # Channel 2: Channel 1 is the previous
        self.assertTrue(wait_until(lambda: window.zap.context.current()["name"] == "Channel 2"))
        self.assertTrue(wait_until(lambda: plays["main"].call_count == 2))
        self.assertTrue(wait_until(playing(main, live)))
        QTest.keyClick(self.window, Qt.Key.Key_P)  # Channel 1, small
        sessions = window.sessions
        self.assertTrue(wait_until(sessions.pip_open))
        self.assertTrue(wait_until(playing(pip, pip_live)))
        self.assertTrue(playing(main, live)())
        self.assertEqual(sorted(window.budget.holders(PROVIDER_NAME)), ["main", "pip"])
        frame, label = window.pip_frame, window.pip_label
        transport, banner = window.overlays.transport, window.overlays.banner
        # The tune showed the controls and the zap banner: the PiP rests in its corner once
        # both go (a swap announces its channel again). At the live edge the controls hold the
        # time-shift bar now, taller than the banner's row.
        transport.dismiss()
        banner.dismiss()
        self.assertTrue(
            wait_until(lambda: not (transport.isVisible() or banner.isVisible() or frame.lifting()))
        )
        page = window.player_page.rect()
        small = frame.small_rect()
        self.assertEqual(small, window.pip_surface.geometry())
        self.assertEqual(window.surface.geometry(), page)
        self.assertEqual(small.width(), round(page.width() * 0.25))
        self.assertEqual(label.geometry(), small)  # host coordinates: the host covers the page
        self.assertTrue(label.isVisible())
        self.assertEqual(label.info()[0], "Channel 1")
        window.controller.mouse_moved()  # the transport shows: the PiP rises above it
        self.assertTrue(transport.isVisible())
        self.assertTrue(wait_until(lambda: frame.small_rect().bottom() < transport.controls_top()))
        raised = frame.small_rect()
        self.assertEqual(label.geometry(), raised)
        self.assertFalse(window.host.mask().contains(raised.center()))  # clicks reach it
        transport.dismiss()
        self.assertTrue(wait_until(lambda: frame.small_rect() == small))
        mixer = window.mixer
        QTest.keyClick(self.window, Qt.Key.Key_Minus)  # the mixer: a row per picture
        self.assertTrue(mixer.isVisible())
        self.assertEqual([row.title for row in mixer.rows()], ["Main", "PiP"])
        self.assertEqual(mixer.rows()[1].channel, "Channel 1")
        self.assertFalse(mixer.geometry().intersects(small))
        QTest.keyClick(self.window, Qt.Key.Key_Tab)  # the PiP's row
        self.assertEqual(mixer.selected(), 1)
        QTest.keyClick(self.window, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(mixer.selected(), 0)  # 2.14: Shift+Tab, back a row (not Qt's focus)
        QTest.keyClick(self.window, Qt.Key.Key_Tab)
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertFalse(mixer.isVisible())
        self.assertTrue(wait_until(lambda: frame.small_rect() == small))
        counts = (plays["main"].call_count, plays["pip"].call_count)

        QTest.keyClick(self.window, Qt.Key.Key_S)
        self.assertIs(sessions.large().playback, pip)
        elapse(300)
        self.assertTrue(playing(main, live)())
        self.assertTrue(playing(pip, pip_live)())
        self.assertEqual((plays["main"].call_count, plays["pip"].call_count), counts)
        self.assertEqual(window.pip_surface.geometry(), page)
        self.assertEqual(window.surface.geometry(), frame.small_rect())
        self.assertEqual(label.info()[0], "Channel 2")
        self.assertEqual(window.overlays.banner.info.name, "Channel 1")
        self.assertEqual(sorted(window.budget.holders(PROVIDER_NAME)), ["main", "pip"])

        QTest.keyClick(self.window, Qt.Key.Key_P)  # closes the small picture: Channel 2
        self.assertFalse(sessions.pip_open())
        # Channel 1's stream, large on the "pip" player, carries that player's name.
        self.assertTrue(wait_until(lambda: window.budget.holders(PROVIDER_NAME) == ["pip"]))
        self.assertTrue(playing(pip, pip_live)())  # Channel 1 plays on, large
        self.assertEqual(window.pip_surface.geometry(), page)
        self.assertTrue(window.pip_surface.isVisible())  # on screen, not black
        self.assertFalse(window.surface.isVisible())
        self.assertFalse(label.isVisible())


# ---- the Library, menus, exports -------------------------------------------------------------

XTREAM = local_xtream.PROVIDER_NAME
LIBRARY_WAIT_MS = 15000  # a provider setup and a section over the local HTTP fixture


class _Held(dict):
    """Put into a list to see, by a weak reference, when the list goes (a dict: it is saved
    like the rest)."""


def library_button(window):
    """The player controls' ‹ Library, when they lay it out (else None)."""
    return window.overlays.transport._layout().get("library")


def click_library_button(case, window):
    """Move the pointer (the player controls show), then click ‹ Library as a mouse does;
    return where (global)."""
    transport = window.overlays.transport
    # Like a person: once the title is on its way and the controls show it (not the live
    # channel before it), with the button laid out (a slow Linux runner was still between).
    case.assertTrue(
        wait_until(
            lambda: library_button(window) is not None
            and not transport.title_rects()
            and window.controller.vod_chosen(),
            LIBRARY_WAIT_MS,
        )
    )
    window.controller.mouse_moved()
    case.assertTrue(transport.isVisible())
    host = transport.window()
    centre = library_button(window).center()
    point = transport.mapTo(host, centre.toPoint())
    hit = [n for n, r in transport._layout().items() if r.contains(centre)]
    titles = [n for n, r in transport.title_rects().items() if r.contains(centre)]
    under = host.childAt(point)
    QTest.mouseClick(host.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
    case.library_click_state = (
        f"hit={hit} titles={titles} under={type(under).__name__ if under else None} "
        f"can_return={window.screens._can_return()} "
        f"page={type(window.pages.currentWidget()).__name__}"
    )
    return host.mapToGlobal(point)


class MouseHeard(QObject):
    """The mouse presses, double-clicks and releases that reach `widget`."""

    KINDS = (
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonDblClick,
        QEvent.Type.MouseButtonRelease,
    )

    def __init__(self, widget):
        super().__init__(widget)
        self.events = []
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() in self.KINDS:
            self.events.append(event.type())
        return False


class TwoProviderCase(WindowCase):
    """The local M3U fixture and a fake Xtream provider served on 127.0.0.1 (no network).

    With libVLC when it is available: playback is checked through the session's play calls,
    which both sessions receive, and through its state when it really plays.
    """

    vlc_instance = INSTANCE
    seed_fixture = True
    selected = PROVIDER_NAME  # the provider QiTV starts on

    def setUp(self):
        self.xtream = XtreamFixture()
        self.addCleanup(self.xtream.close)  # after the window closed (cleanups run last first)
        super().setUp()

    def provider_list(self):
        fixture = {
            "type": "M3UPLAYLIST",
            "name": PROVIDER_NAME,
            "url": str(Path(self.config_dir) / "fixture.m3u"),
        }
        return [fixture, self.xtream.provider()]

    def prepare_config(self):
        self.config.selected_provider_name = self.selected

    def assert_a_reload_frees(self, section):
        """The provider's `section`, loaded again, lets the list before go. 2026-12-06: the heap
        is frozen with each provider's list (Catalogs._freeze_heap), and whatever is frozen is
        never collected: nothing frozen may hold a list that was loaded again (a setup's
        worker in a cycle would keep tens of MB each time)."""
        self.addCleanup(gc.unfreeze)

        def listed():
            return self.tv_catalog().provider_manager.current_provider_content.get(section)

        first = listed()
        self.assertIsInstance(first, dict)
        first["_held"] = _Held()  # lives as long as the list does
        gone = weakref.ref(first["_held"])
        self.window.controller.select_provider(force_refresh=True)  # its lists load again
        self.assertTrue(
            wait_until(lambda: listed() is not None and listed() is not first, LIBRARY_WAIT_MS)
        )
        first = None  # the test's own hold on it goes

        def freed():
            gc.collect()
            return gone() is None

        self.assertTrue(wait_until(freed, LIBRARY_WAIT_MS))

    def wait_ready(self, name):
        catalog = self.window.catalog
        self.assertTrue(
            wait_until(
                lambda: catalog.current_provider_name() == name and not catalog.is_loading(),
                LIBRARY_WAIT_MS,
            ),
            catalog.current_provider_name(),
        )

    def play_spy(self):
        """The URLs the player is asked to play, in order."""
        urls, session = [], self.window.session
        play = session.play

        def spy(url, **kwargs):
            urls.append(url)
            return play(url, **kwargs)

        patcher = mock.patch.object(session, "play", side_effect=spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return urls

    def grid(self):
        return self.window.library_page.grid

    def wait_for_titles(self):
        grid = self.grid()
        self.assertTrue(wait_until(lambda: grid.current_index() >= 0, LIBRARY_WAIT_MS))
        return grid

    def wait_idle(self):
        """libVLC stops on a worker: the state follows (NullSession is always idle)."""
        session = self.window.session
        self.assertTrue(wait_until(lambda: session.state() == PlaybackState.IDLE))

    def stop_corner_player(self):
        """Back in the Library, a movie plays on in the corner: × stops it, then it is idle."""
        if self.window.pages.mode() == PageStack.CORNER:
            self.window.screens.stop_corner()
        self.wait_idle()


class LibraryWindowTests(TwoProviderCase):
    def test_a_playlist_loaded_again_frees_the_channels_before(self):
        self.show()
        self.wait_ready(PROVIDER_NAME)
        self.assert_a_reload_frees("itv")

    def test_view_movies_opens_the_library_and_the_channel_plays_on_in_a_corner(self):
        plays = self.play_spy()
        self.open_first_channel()
        window = self.window
        self.assertTrue(wait_until(lambda: plays[-1:] == [channel_urls()[0]]))
        if INSTANCE is not None:
            playing = (PlaybackState.OPENING, PlaybackState.PLAYING)
            self.assertTrue(wait_until(lambda: window.session.state() in playing))
        window.screens.notify("Keeps the overlay host up")
        self.assertTrue(wait_until(window.host.isVisible))
        actions = self.menu_actions()
        actions["Movies"].trigger()
        self.assertIs(window.pages.currentWidget(), window.library_page)
        self.assertEqual(window.pages.mode(), PageStack.CORNER)
        if INSTANCE is not None:
            self.assertIn(window.session.state(), (PlaybackState.OPENING, PlaybackState.PLAYING))
        # Only the corner player's controls stay on the host; the stream keeps its slot.
        self.assertEqual(window.host.visible_overlays(), [window.corner_controls])
        self.assertEqual(plays, [channel_urls()[0]])
        self.assertTrue(window.library_toast.isVisible())  # messages show on the Library
        for text in ("Guide", "Channel List", "Play/Pause", "Mute", "Previous Channel"):
            self.assertFalse(actions[text].isEnabled(), text)  # the player's keys
        self.assertTrue(actions["Fullscreen"].isEnabled())
        window.screens.stop_corner()  # ×: it stops, the Library stays
        self.wait_idle()
        self.assertEqual(window.pages.mode(), PageStack.LIBRARY)
        self.assertFalse(window.host.isVisible())
        self.assertTrue(wait_until(lambda: window.budget.holders(PROVIDER_NAME) == []))

    def test_live_tv_tunes_the_last_channel_again(self):
        plays = self.play_spy()
        self.open_first_channel()
        first = channel_urls()[0]
        self.assertTrue(wait_until(lambda: plays == [first]))
        actions = self.menu_actions()
        actions["Movies"].trigger()
        self.window.screens.stop_corner()  # it would play on in the corner otherwise
        self.wait_idle()
        actions["Live TV"].trigger()
        self.assertIs(self.window.pages.currentWidget(), self.window.player_page)
        self.assertTrue(wait_until(lambda: plays == [first, first]))
        self.assertEqual(self.window.zap.context.current()["name"], "Channel 1")
        self.assertTrue(self.window.host.isVisible())  # the banner names it
        self.assertTrue(actions["Play/Pause"].isEnabled())

    def test_export_cached_content_writes_the_file_and_says_so(self):
        self.show()
        self.wait_for_drawer()
        target = Path(self.config_dir) / "exports" / "channels.m3u"
        target.parent.mkdir()
        answer = (str(target), "M3U files (*.m3u)")
        with mock.patch("ui.export_flow.QFileDialog.getSaveFileName", return_value=answer) as ask:
            self.menu_actions()["Cached Content…"].trigger()
        default = Path.home() / "Downloads" / f"{PROVIDER_NAME}-cached.m3u"
        self.assertEqual(ask.call_args[0][1:], ("Export", str(default), "M3U files (*.m3u)"))
        done = (f"Exported 2 items to channels.m3u {MAY_HOLD_SIGN_IN}", "info")
        self.assertTrue(wait_until(lambda: done in self.toasts), self.toasts)
        text = target.read_text(encoding="utf-8")
        self.assertEqual(text.count("#EXTINF"), 2)
        self.assertIn(channel_urls()[0], text)

    def test_an_export_the_section_cannot_make_says_why_and_asks_nothing(self):
        self.show()
        self.wait_for_drawer()
        with mock.patch("ui.export_flow.QFileDialog.getSaveFileName") as ask:
            self.menu_actions()["Complete Series (Fetch All)…"].trigger()
        ask.assert_not_called()
        self.assertIn("Complete export is only available for STB series", self.toasts[-1][0])

    def test_the_providers_menu_lists_both_and_switches(self):
        self.show()
        self.wait_for_drawer()
        menu = self.window.menus.providers_menu

        def entries():  # the providers (Add provider and Free channels follow them)
            return [(a.text(), a.isChecked()) for a in menu.actions() if a.isCheckable()]

        self.assertEqual(
            entries(), [(ALL_PROVIDERS_TITLE, False), (PROVIDER_NAME, True), (XTREAM, False)]
        )
        group = menu.actions()[0].actionGroup()
        self.assertTrue(group is not None and group.isExclusive())
        menu.actions()[2].trigger()
        self.wait_ready(XTREAM)
        self.assertTrue(
            wait_until(
                lambda: entries()
                == [(ALL_PROVIDERS_TITLE, False), (PROVIDER_NAME, False), (XTREAM, True)]
            )
        )

    def test_the_providers_menu_chooses_all_providers_and_a_provider_from_there(self):
        # The browsed source is checked (never a provider that loads), and a
        # provider can be chosen from All providers.
        self.show()
        self.wait_for_drawer()
        menu = self.window.menus.providers_menu
        catalog = self.window.catalog

        def checked():
            return [a.text() for a in menu.actions() if a.isChecked()]

        menu.actions()[0].trigger()
        self.assertTrue(wait_until(lambda: catalog.source() == ALL_PROVIDERS))
        self.assertTrue(wait_until(lambda: checked() == [ALL_PROVIDERS_TITLE]))
        menu.actions()[2].trigger()
        self.assertTrue(wait_until(lambda: catalog.source() == XTREAM))
        self.wait_ready(XTREAM)
        self.assertTrue(wait_until(lambda: checked() == [XTREAM]))

    def test_esc_while_exporting_cancels_the_export_only(self):
        self.show()
        drawer = self.wait_for_drawer()
        with mock.patch.object(self.window.exports, "cancel", return_value=True) as cancel:
            QTest.keyClick(self.window, Qt.Key.Key_Escape)
        cancel.assert_called_once_with()
        self.assertTrue(drawer.isVisible())  # the Esc went to the export


class XtreamLibraryTests(TwoProviderCase):
    selected = XTREAM

    def test_a_movie_plays_and_esc_returns_to_the_library_where_it_was(self):
        plays = self.play_spy()
        self.show()
        self.wait_ready(XTREAM)
        window = self.window
        self.menu_actions()["Movies"].trigger()
        grid = self.wait_for_titles()
        QTest.keyClick(window, Qt.Key.Key_Right)
        current = grid.item(grid.current_index())
        self.assertIn(current["name"], local_xtream.movie_titles())
        self.assertEqual(grid.current_index(), 1)
        QTest.keyClick(window, Qt.Key.Key_Return)
        self.assertIs(window.pages.currentWidget(), window.player_page)
        self.assertTrue(wait_until(lambda: plays == [current["cmd"]]))
        self.assertTrue(current["cmd"].startswith(self.xtream.url))
        if INSTANCE is not None:
            playing = (PlaybackState.OPENING, PlaybackState.PLAYING, PlaybackState.BUFFERING)
            self.assertTrue(wait_until(lambda: window.session.state() in playing))
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertIs(window.pages.currentWidget(), window.library_page)
        self.assertEqual(grid.current_index(), 1)
        self.assertIs(grid.item(1), current)  # the same title, not a reloaded list
        self.stop_corner_player()

    def test_a_film_chosen_while_its_provider_sets_up_again_plays_and_the_library_stays(self):
        # Reported in 2.2.0: a film chosen in a genre down the list while its provider was set up
        # again; the Library went back to its first genre, at the top. The film plays once its
        # provider is ready, and Esc finds the Library on that genre and title.
        plays = self.play_spy()
        self.show()
        self.wait_ready(XTREAM)
        window = self.window
        self.menu_actions()["Movies"].trigger()
        grid = self.wait_for_titles()
        genres, model = window.library_page.genres, window.screens.library_model
        for key in (Qt.Key.Key_Left, Qt.Key.Key_Down, Qt.Key.Key_Down, Qt.Key.Key_Return):
            QTest.keyClick(window, key)  # the last genre, then its titles
        last = model.genres()[-1].id
        self.assertEqual((genres.current_id(), model.genre_id), (last, last))
        QTest.keyClick(window, Qt.Key.Key_Right)
        current = grid.item(grid.current_index())
        window.controller.select_provider(force_refresh=True)  # its lists load again
        self.assertFalse(window.catalogs.is_ready(XTREAM))
        QTest.keyClick(window, Qt.Key.Key_Return)
        self.assertTrue(wait_until(lambda: plays == [current["cmd"]], LIBRARY_WAIT_MS), plays)
        self.assertIs(window.pages.currentWidget(), window.player_page)

        def reloaded():  # the Library's list came again (new dicts), on the same title
            shown = grid.item(1)
            return shown is not None and shown is not current and shown["name"] == current["name"]

        self.assertTrue(wait_until(reloaded, LIBRARY_WAIT_MS))
        QTest.keyClick(window, Qt.Key.Key_Escape)
        self.assertIs(window.pages.currentWidget(), window.library_page)
        self.assertEqual((genres.current_id(), model.genre_id), (last, last))
        self.assertEqual(grid.current_index(), 1)
        elapse(300)
        self.assertEqual(plays, [current["cmd"]])  # once
        self.stop_corner_player()

    def test_films_loaded_again_free_the_ones_before(self):
        self.show()
        self.wait_ready(XTREAM)
        self.menu_actions()["Movies"].trigger()
        self.wait_for_titles()
        self.assert_a_reload_frees("vod")

    def test_the_library_button_returns_to_the_library_where_it_was(self):
        # 2.0.1: ‹ Library on the player controls does what Esc does after a movie.
        plays = self.play_spy()
        self.show()
        self.wait_ready(XTREAM)
        window = self.window
        self.menu_actions()["Movies"].trigger()
        grid = self.wait_for_titles()
        QTest.keyClick(window, Qt.Key.Key_Right)
        current = grid.item(grid.current_index())
        QTest.keyClick(window, Qt.Key.Key_Return)
        self.assertTrue(wait_until(lambda: plays == [current["cmd"]]))
        click_library_button(self, window)
        self.assertIs(window.pages.currentWidget(), window.library_page)
        self.assertEqual(grid.current_index(), 1)
        self.assertIs(grid.item(1), current)  # the same title, not a reloaded list
        self.stop_corner_player()

    def test_the_library_button_returns_to_the_series_on_its_episode(self):
        plays = self.play_spy()
        self.show()
        self.wait_ready(XTREAM)
        window = self.window
        self.menu_actions()["Series"].trigger()
        self.wait_for_titles()
        QTest.keyClick(window, Qt.Key.Key_Return)  # the series
        series = window.library_page.series
        self.assertTrue(wait_until(lambda: series.current_episode() is not None, LIBRARY_WAIT_MS))
        for key in (Qt.Key.Key_Down, Qt.Key.Key_Down):  # the episodes, then the second one
            QTest.keyClick(window, key)
        episode, season = series.current_episode(), series.current_season()
        self.assertEqual(episode["name"], "Low Tide")
        QTest.keyClick(window, Qt.Key.Key_Return)
        self.assertTrue(wait_until(lambda: len(plays) == 1, LIBRARY_WAIT_MS))
        at = click_library_button(self, window)
        self.assertIs(window.pages.currentWidget(), window.library_page, self.library_click_state)
        self.assertEqual(window.library_controller.mode, "series")
        self.assertIs(series.current_season(), season)
        self.assertIs(series.current_episode(), episode)
        # A double-click's second click lands on the Library under the pointer (an episode
        # there would play): it reaches nothing (2.0.1).
        point = window.mapFromGlobal(at)
        heard = MouseHeard(window.childAt(point) or window.library_page)
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(heard.events, [])
        self.assertEqual(len(plays), 1)
        self.stop_corner_player()

    def test_a_posters_right_click_menu_copies_its_link_and_says_so_on_the_library(self):
        # A Library title offers the channels' Play in VLC/MPV and link.
        self.show()
        self.wait_ready(XTREAM)
        window = self.window
        self.menu_actions()["Movies"].trigger()
        grid = self.wait_for_titles()
        item, point = grid.item(1), grid.item_rect(1).center()
        event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, point, grid.viewport().mapToGlobal(point)
        )
        QApplication.sendEvent(grid.viewport(), event)
        shown = window.library_menu  # 2.13.1: painted on the Library's page, at the pointer
        self.assertTrue(shown.isVisible())
        self.assertEqual(shown.menu().texts(), ["Play in VLC", "Play in MPV", "Copy stream link"])
        at = grid.viewport().mapTo(window.library_page, point)
        self.assertTrue(shown.panel().adjusted(-1, -1, 1, 1).contains(at))  # a corner there
        QGuiApplication.clipboard().setText("")
        QTest.keyClick(window, Qt.Key.Key_End)  # the window's keys reach it, not the Library
        QTest.keyClick(window, Qt.Key.Key_Return)
        self.assertFalse(shown.shown())
        clipboard = QGuiApplication.clipboard()
        self.assertTrue(wait_until(lambda: clipboard.text() == item["cmd"]), clipboard.text())
        self.assertEqual(window.library_toast.text(), "Link copied")
        self.assertIs(window.pages.currentWidget(), window.library_page)

    def test_choosing_movies_in_the_drawer_opens_the_library(self):
        self.show()
        self.wait_ready(XTREAM)
        # No live channels here: no "Live TV" either, and the drawer opens on the sections.
        drawer = self.wait_for_drawer()
        self.assertEqual(drawer.highlighted().layer, "section")
        self.assertEqual(drawer.highlighted().title, "Movies")
        QTest.keyClick(self.window, Qt.Key.Key_Return)
        self.assertIs(self.window.pages.currentWidget(), self.window.library_page)
        self.assertFalse(drawer.isVisible())
        self.assertEqual(self.window.library_controller.section, "movies")
        self.wait_for_titles()

    def test_a_search_hit_on_another_provider_plays_once_it_is_ready(self):
        # The play waits for its provider (set up beside the shown one in 2.1,
        # no provider change), and an older request being dropped never drops it.
        plays = self.play_spy()
        self.show()
        self.wait_ready(XTREAM)
        window = self.window
        actions = self.menu_actions()
        actions["Movies"].trigger()
        self.wait_for_titles()  # cached: the search reads every provider's saved catalog
        self.provider_manager._cache_writer.submit(lambda: None).result(timeout=5)
        window.menus.providers_menu.actions()[1].trigger()  # after All providers
        self.wait_ready(PROVIDER_NAME)
        actions["Search"].trigger()
        self.assertEqual(window.library_controller.mode, "search")
        for letter in "quiet":
            QTest.keyClick(window, letter)
        grid = self.grid()
        self.assertTrue(
            wait_until(
                lambda: grid.current_index() >= 0 and grid.item(0)["name"] == "Quiet Pier",
                LIBRARY_WAIT_MS,
            )
        )
        QTest.keyClick(window, Qt.Key.Key_Down)  # from the field to the results
        QTest.keyClick(window, Qt.Key.Key_Return)
        # 2.1: the hit's own provider is set up beside the shown one (the TV page stays on
        # PROVIDER_NAME) and the play runs once that provider is ready.
        self.assertTrue(wait_until(lambda: len(plays) == 1, LIBRARY_WAIT_MS))
        self.assertTrue(plays[0].endswith("/102.mp4"), plays)
        elapse(300)
        self.assertEqual(len(plays), 1)  # nothing plays twice, no channel after it
        self.assertIs(window.pages.currentWidget(), window.player_page)
        self.assertTrue(window.controller.vod_current())


class LibraryOnAnotherProviderTests(TwoProviderCase):
    """The TV page on the playlist, the Library on the Xtream provider (chosen in an earlier
    session): nothing sets that one up until the Library asks for its films."""

    def prepare_config(self):
        super().prepare_config()
        self.config.library_provider_name = XTREAM

    def test_its_films_list_once_it_is_set_up_and_a_film_plays(self):
        plays = self.play_spy()
        self.show()
        self.wait_for_drawer()
        window = self.window
        self.assertFalse(window.catalogs.is_ready(XTREAM))
        self.menu_actions()["Movies"].trigger()  # said "has no movies", and stayed so
        grid = self.wait_for_titles()
        self.assertEqual(window.library_catalog.current_provider_name(), XTREAM)
        current = grid.item(grid.current_index())
        QTest.keyClick(window, Qt.Key.Key_Return)
        self.assertTrue(wait_until(lambda: plays == [current["cmd"]], LIBRARY_WAIT_MS), plays)
        self.assertEqual(window.catalog.current_provider_name(), PROVIDER_NAME)  # not moved


class LibraryReturnTests(WindowCase):
    """Esc back to the Library and the mini player."""

    MOVIE = {"id": "m1", "name": "Quiet Pier", "cmd": "http://127.0.0.1:9/movie/1.mp4"}

    def held_links(self):
        """The catalog keeps every link request open: the test settles them."""
        ids = []

        def request_link(item, *, section, is_episode=False):
            ids.append(len(ids) + 1000)
            return ids[-1]

        patcher = mock.patch.object(self.window.catalog, "request_link", side_effect=request_link)
        patcher.start()
        self.addCleanup(patcher.stop)
        return ids

    def play_from_the_library(self):
        self.show()
        self.wait_for_drawer()
        screens = self.window.screens
        screens.open_library("movies")
        screens.play(self.MOVIE, "movie", {})
        self.assertFalse(screens.library_shown())

    def test_esc_while_the_link_is_pending_returns_and_drops_it(self):
        ids = self.held_links()
        plays = []
        self.window.session.play = lambda url, **kwargs: plays.append(url)
        self.play_from_the_library()
        self.assertEqual(len(ids), 1)  # asked for, not answered yet
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertTrue(self.window.screens.library_shown())
        self.window.catalog.linkReady.emit(ids[0], self.MOVIE["cmd"])
        elapse(20)
        self.assertEqual(plays, [])  # the link came too late: dropped, never opened

    def test_esc_after_the_link_failed_returns(self):
        ids = self.held_links()
        self.play_from_the_library()
        self.window.catalog.linkFailed.emit(ids[0], "Couldn't reach the provider")
        self.assertTrue(any(kind == "error" for _text, kind in self.toasts))
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertTrue(self.window.screens.library_shown())

    def test_a_live_channel_chosen_after_the_movie_keeps_esc(self):
        self.held_links()
        self.play_from_the_library()
        channel = self.window.catalog.items("live", "*")[0]
        self.window.controller.tune(channel, group_key="*", channels=[channel])
        self.window.overlays.banner.dismiss()  # Esc closes what is open first
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertFalse(self.window.screens.library_shown())  # live TV now: no way back
        self.assertFalse(self.window.controller.overlay_open())

    def test_the_player_controls_offer_the_way_back_only_for_the_librarys_titles(self):
        # 2.0.1: ‹ Library on the player controls, as Esc after a movie.
        ids = self.held_links()
        self.play_from_the_library()
        self.window.catalog.linkReady.emit(ids[0], self.MOVIE["cmd"])
        self.assertTrue(wait_until(lambda: library_button(self.window) is not None))
        channel = self.window.catalog.items("live", "*")[0]
        self.window.controller.tune(channel, group_key="*", channels=[channel])
        # The controls show the channel once it plays (no ‹ Library on live TV); a click
        # while it opens, as Esc then, stays on live TV.
        self.window.overlays.transport.libraryRequested.emit()
        self.assertFalse(self.window.screens.library_shown())
        path = Path(self.config_dir) / "home video.mp4"
        path.write_bytes(b"film")
        with mock.patch("ui.tv_pages.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            self.window.screens.open_file()  # a local file, once found there (off this thread)

        def opened():
            return getattr(self.window.controller.now_playing(), "local", False)

        self.assertTrue(wait_until(opened))
        self.assertTrue(self.window.controller.vod_current())
        self.assertIsNone(library_button(self.window))

    def test_the_library_leaves_the_mini_player_first(self):
        self.show()
        self.wait_for_drawer()
        self.mini()
        self.assertTrue(self.window.mini_player_active())
        QTest.keyClick(self.window, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(self.window.screens.library_shown())
        self.assertFalse(self.window.mini_player_active())
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)


class LibraryButtonTests(WindowCase):  # 2.8: the Library in one click from the TV
    def test_the_channel_list_opens_the_library_at_the_section_used_last(self):
        self.show()
        drawer = self.wait_for_drawer()
        screens = self.window.screens
        drawer.actionRequested.emit(LIBRARY_ACTION)  # its header's Library button
        self.assertTrue(screens.library_shown())
        self.assertEqual(screens.library_controller.section, "movies")
        screens.open_library("series")
        screens.back_to_tv()
        self.assertFalse(screens.library_shown())
        drawer.actionRequested.emit(LIBRARY_ACTION)
        self.assertTrue(screens.library_shown())
        self.assertEqual(screens.library_controller.section, "series")

    def test_the_player_bars_library_button_opens_it_at_the_section_used_last(self):  # 2.11.2
        self.show()
        self.wait_for_drawer()
        screens = self.window.screens
        bar = self.window.overlays.transport
        bar.openLibraryRequested.emit()
        self.assertTrue(screens.library_shown())
        self.assertEqual(screens.library_controller.section, "movies")
        screens.open_library("series")
        screens.back_to_tv()
        self.assertFalse(screens.library_shown())
        bar.openLibraryRequested.emit()
        self.assertTrue(screens.library_shown())
        self.assertEqual(screens.library_controller.section, "series")

    def test_the_channel_lists_movies_row_opens_the_library_on_its_provider(self):
        self.show()
        drawer = self.wait_for_drawer()
        screens = self.window.screens
        with mock.patch.object(screens.library_controller, "open_on") as open_on:
            drawer.libraryRequested.emit("movies")
        open_on.assert_called_once_with(self.window.catalog.source(), "movies")
        self.assertTrue(screens.library_shown())


SERVER = {"type": "JELLYFIN", "name": "Home", "url": "http://127.0.0.1:8096", "user_id": "u1"}


class MediaServerWindowTests(WindowCase):  # 2.8.1: a server's title played in the window
    def make_window(self) -> TVWindow:
        servers = mock.patch.object(TVWindow, "_media_servers", return_value=[dict(SERVER)])
        servers.start()
        self.addCleanup(servers.stop)
        return super().make_window()

    def test_a_servers_title_is_told_to_it_with_the_settings_certificate_check(self):
        self.config.ssl_verify = False
        sent = []
        url = "http://127.0.0.1:8096/Videos/abc/stream?MediaSourceId=abc&api_key=t"
        with mock.patch(
            "services.media_reporter._send_over_http", side_effect=lambda *a: sent.append(a)
        ):
            self.window.controller._media.playing(url)  # what opening the title tells first
            wait_until(lambda: bool(sent))
        self.assertEqual(
            [(a[1], a[2].item_id, a[0]["ssl_verify"]) for a in sent], [("start", "abc", False)]
        )


class ControlCommandsTests(WindowCase):  # 2.8.3: the control port's commands
    def commands(self, python=True):
        from ui.control_commands import WindowControl

        return WindowControl(self.window, python=python)

    def test_status_says_what_plays(self):
        commands = self.commands()
        status = commands.handle("status", {})
        self.assertIsNone(status["playing"])
        self.assertEqual(status["providers"], [PROVIDER_NAME])
        self.open_first_channel()
        self.assertTrue(wait_until(lambda: commands.handle("status", {})["playing"] is not None))
        playing = commands.handle("status", {})["playing"]
        self.assertEqual((playing["title"], playing["live"]), ("Channel 1", True))

    def test_a_channel_tunes_by_its_name(self):
        commands = self.commands()
        self.show()
        self.wait_for_drawer()
        answer = commands.handle("tune", {"name": "channel 2"})
        self.assertEqual(answer["tuned"], "Channel 2")
        current = self.window.controller.now_playing
        self.assertTrue(
            wait_until(lambda: current() is not None and current().title == "Channel 2")
        )
        self.assertIn("error", commands.handle("tune", {"name": "no such channel"}))

    def test_an_action_runs_as_its_key_does(self):
        commands = self.commands()
        with mock.patch.object(self.window.controller, "handle") as handle:
            self.assertEqual(commands.handle("action", {"name": "GO_LIVE"}), {"done": "go_live"})
        handle.assert_called_once_with(Action.GO_LIVE, "")
        self.assertIn("error", commands.handle("action", {"name": "fly"}))
        self.assertIn("go_live", commands.handle("actions", {})["actions"])

    def test_python_runs_from_source_only(self):
        self.assertEqual(
            self.commands().handle("python", {"code": "window.controller.now_playing()"})["value"],
            "None",
        )
        commands = self.commands()
        commands.handle("python", {"code": "x = 41\nprint('set')"})
        self.assertEqual(commands.handle("python", {"code": "x + 1"})["value"], "42")
        self.assertIn("error", self.commands(python=False).handle("python", {"code": "1"}))

    def test_quit_closes_the_window_after_answering(self):
        commands = self.commands()
        with mock.patch.object(self.window, "close") as close:
            self.assertEqual(commands.handle("quit", {}), {"quitting": True})
            close.assert_not_called()
            self.assertTrue(wait_until(lambda: close.called))


class DrawerSettingsTests(WindowCase):
    def test_the_drawer_reaches_settings_and_add_provider_with_arrows_and_enter(self):
        self.show()
        drawer = self.wait_for_drawer()  # on the sections and the groups
        for key in (Qt.Key.Key_Left, Qt.Key.Key_Left, Qt.Key.Key_Down):
            QTest.keyClick(self.window, key)  # the sources column, then ⚙ Settings
        self.assertEqual(drawer.highlighted().title, "Settings")
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # Settings in the drawer
        self.assertTrue(self.window.settings.visible())
        QTest.keyClick(self.window, Qt.Key.Key_Escape)  # out of it: the list, on its row
        self.assertTrue(drawer.isVisible())
        self.assertEqual(drawer.highlighted().title, "Settings")
        QTest.keyClick(self.window, Qt.Key.Key_Down)
        self.assertEqual(drawer.highlighted().title, "Add provider")
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # Settings, with the Add card
        form = self.window.provider_cards.form
        self.assertTrue(form.isVisible())
        self.assertEqual(self.window.settings_drawer.path(), ("providers",))
        QTest.keyClick(self.window, Qt.Key.Key_Escape)  # the card's Cancel
        self.assertFalse(form.isVisible())
        QTest.keyClick(self.window, Qt.Key.Key_Escape)  # out of Settings: the list
        self.assertTrue(drawer.isVisible())
        self.assertEqual(drawer.highlighted().title, "Add provider")

    def test_the_drawers_search_button_opens_the_search(self):
        # Every key has a control on screen (2.0.1): Ctrl/⌘+F has a button in the channel list.
        self.show()
        drawer = self.wait_for_drawer()
        QTest.mouseClick(
            drawer,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            drawer.search_rect().center().toPoint(),
        )
        self.assertTrue(self.window.screens.library_shown())
        self.assertEqual(self.window.library_controller.mode, "search")
        self.assertFalse(drawer.isVisible())

    def test_a_double_clicks_second_click_on_search_reaches_nothing_in_the_library(self):
        # ⌕ shows the Library at once: the second click would land on it (2.0.1).
        self.show()
        drawer = self.wait_for_drawer()
        host = drawer.window()
        point = drawer.mapTo(host, drawer.search_rect().center().toPoint())
        at = host.mapToGlobal(point)
        QTest.mouseClick(host.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
        self.assertTrue(self.window.screens.library_shown())
        inside = self.window.mapFromGlobal(at)
        under = self.window.childAt(inside)
        self.assertIsNotNone(under)
        heard = MouseHeard(under)
        QTest.mouseClick(self.window.windowHandle(), Qt.MouseButton.LeftButton, pos=inside)
        self.assertEqual(heard.events, [])
        self.assertEqual(self.window.library_controller.mode, "search")

    def click_where_search_was(self, open_search):
        """`open_search()`, then at once a click where the drawer's ⌕ was; the mouse events the
        Library's widget there heard."""
        self.show()
        drawer = self.wait_for_drawer()
        host = drawer.window()
        at = host.mapToGlobal(drawer.mapTo(host, drawer.search_rect().center().toPoint()))
        open_search()
        self.assertTrue(self.window.screens.library_shown())
        inside = self.window.mapFromGlobal(at)
        under = self.window.childAt(inside)
        self.assertIsNotNone(under)
        heard = MouseHeard(under)
        QTest.mouseClick(self.window.windowHandle(), Qt.MouseButton.LeftButton, pos=inside)
        self.assertEqual(self.window.library_controller.mode, "search")
        return heard.events

    def test_a_click_right_after_a_key_opened_the_search_reaches_the_library(self):
        # A key makes no double-click: the next click is aimed at the Library (only the second
        # click of a click that showed it, as on ⌕ above, reaches nothing).
        ctrl_f = (self.window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        events = self.click_where_search_was(lambda: QTest.keyClick(*ctrl_f))
        self.assertEqual(events, [QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease])

    def test_a_click_right_after_the_menu_opened_the_search_reaches_the_library(self):
        events = self.click_where_search_was(self.menu_actions()["Search"].trigger)
        self.assertEqual(events, [QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease])

    def test_a_click_on_the_menus_entry_keeps_its_second_click_off_the_library(self):
        # On Windows and Linux the menu drops down over the page: a double-click on its Search
        # entry put the second click on the Library it shows. Only its shortcut (above) and
        # the menu's own keys are keys.
        action = self.menu_actions()["Search"]

        def click_the_entry():
            menu = next(o for o in action.associatedObjects() if isinstance(o, QMenu))
            menu.popup(self.window.mapToGlobal(QPoint(40, 40)))
            self.assertTrue(QTest.qWaitForWindowExposed(menu))
            QTest.mouseClick(
                menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center()
            )

        self.assertEqual(self.click_where_search_was(click_the_entry), [])
        pause(1)  # the click was handled: the next entry chosen by its keys is a key
        self.assertFalse(self.window.menus._clicked)

    def test_a_dialogs_own_loop_inside_a_menu_entry_guards_its_clicks(self):
        # A menu entry (or a key) that opens a modal dialog: a click in the dialog's own event
        # loop that shows a page is a click, whose second click is guarded.
        self.show()
        self.wait_for_drawer()
        screens = self.window.screens
        armed = []
        with mock.patch.object(screens._second_click, "arm", lambda: armed.append(True)):
            with screens.from_keys():
                screens.open_library("movies")  # the key's own move: not guarded
                self.assertEqual(armed, [])
                loop = QEventLoop()

                def clicked_in_the_dialog():
                    screens.open_search()  # what a click in the dialog does meanwhile
                    loop.quit()

                QTimer.singleShot(0, clicked_in_the_dialog)
                loop.exec()  # as a modal dialog's exec
                screens.open_library("series")  # the key's again, once the dialog closed
        self.assertEqual(armed, [True])

    def test_a_closing_window_arms_no_guard(self):
        self.show()
        self.wait_for_drawer()
        screens = self.window.screens
        with (
            mock.patch.object(screens._second_click, "arm") as arm,
            mock.patch.object(self.window, "closing", return_value=True),
        ):
            screens._guard_second_click()
        arm.assert_not_called()

    def test_a_closing_window_keeps_no_click_off_another_window(self):
        # The second-click guard filters the whole application. A window closed within the
        # double-click interval of its last page move swallowed the first click on the next
        # window (a test's last move, the next test's ‹ Library: CI, a fast runner).
        other = QWidget()
        self.addCleanup(other.deleteLater)
        self.addCleanup(other.close)
        other.resize(200, 200)
        other.show()
        self.assertTrue(QTest.qWaitForWindowExposed(other))
        heard = MouseHeard(other)
        self.show()
        self.wait_for_drawer()
        self.window.screens.open_library("movies")  # as the drawer's Movies row: armed
        self.window.close()  # its first step lets go of the second click
        QTest.mouseClick(other.windowHandle(), Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
        self.assertEqual(
            heard.events, [QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease]
        )

    def test_the_drawers_open_file_row_opens_a_file(self):
        # Ctrl/⌘+O without the menu bar (hidden in fullscreen on Windows and Linux).
        self.show()
        drawer = self.wait_for_drawer()
        with mock.patch("ui.tv_pages.QFileDialog.getOpenFileName", return_value=("", "")) as dialog:
            for key in (Qt.Key.Key_Left, Qt.Key.Key_Left):
                QTest.keyClick(self.window, key)  # the sources column
            for _ in range(5):  # ⚙, ＋, ＋ free channels, ＋ free radio, Open file
                QTest.keyClick(self.window, Qt.Key.Key_Down)
            self.assertEqual(drawer.highlighted().title, "Open file")
            QTest.keyClick(self.window, Qt.Key.Key_Return)
        dialog.assert_called_once()
        self.assertIs(dialog.call_args[0][0], self.window)

    def test_the_drawers_refresh_button_reloads_the_channels_and_the_guide(self):
        self.show()
        drawer = self.wait_for_drawer()
        with (
            mock.patch.object(self.window, "set_provider") as set_provider,
            mock.patch.object(self.window, "reload_epg") as reload_epg,
        ):
            point = drawer.refresh_rect().center().toPoint()
            QTest.mouseClick(
                drawer, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point
            )
            set_provider.assert_called_once_with(force_update=True)
            # The forced provider setup loads the guide with force itself.
            reload_epg.assert_not_called()
            self.assertEqual(self.toasts[-1], ("Refreshing channels and guide…", "info"))
            refresh = self.menu_actions()["Refresh Channels and Guide"]
            self.assertEqual(refresh.shortcut(), QKeySequence("Ctrl+R"))
            refresh.trigger()
            self.assertEqual(set_provider.call_count, 2)


class HelpAndAboutTests(WindowCase):
    def test_help_shows_the_log_file(self):  # 2.8.2: no folder to know by heart
        from services import log_file

        with mock.patch("ui.tv_menus.open_folder", return_value=True) as opened:
            self.menu_actions()["Show the Log File…"].trigger()
        opened.assert_called_once_with(str(log_file.log_dir()))

    def test_every_key_in_the_shortcuts_table_works_in_its_screen(self):
        menu_keys = {
            action.shortcut().toString()
            for action in self.menu_actions().values()
            if not action.shortcut().isEmpty()
        }
        for context, rows in SHORTCUTS.items():
            for keys, what in rows:
                for key in shortcut_keys(keys):
                    with self.subTest(context=context, key=key, what=what):
                        if context == "menu":
                            self.assertIn(QKeySequence(key).toString(), menu_keys)
                            continue
                        self.assertIsNotNone(resolve_text(key, context))

    def no_window_shows(self):
        """2.13.1: Keyboard Shortcuts and About are Settings' sections: no window of their own."""
        shown = [
            w for w in QApplication.topLevelWidgets() if w.isVisible() and w is not self.window
        ]
        self.assertEqual([w for w in shown if isinstance(w, QDialog)], [])

    def test_help_lists_the_table(self):
        self.show()
        self.menu_actions()["Keyboard Shortcuts…"].trigger()
        settings, drawer = self.window.settings, self.window.settings_drawer
        self.assertTrue(settings.visible())
        self.assertEqual(drawer.path(), (KEYS,))  # Settings at Keys
        rows = drawer._right_rows()
        self.assertEqual([r.text for r in rows], [SHORTCUT_TITLES[c] for c in SHORTCUTS])
        self.assertEqual(
            sum(len(r.section.rows) for r in rows), sum(len(e) for e in SHORTCUTS.values())
        )
        self.assertEqual(translate(rows[0].text), "Watching TV")
        self.no_window_shows()
        # The keys alone read the longest screen's to its end, and go back out
        QTest.keyClick(self.window, Qt.Key.Key_Right)
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # Watching TV
        self.assertEqual(drawer.path(), (KEYS, rows[0].key))
        last = len(rows[0].section.rows) - 1
        for _ in range(last):
            QTest.keyClick(self.window, Qt.Key.Key_Down)
        drawer.grab()
        self.assertFalse(drawer.row_rect("right", last).isEmpty())
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertEqual(drawer.path(), (KEYS,))
        self.assertTrue(settings.visible())

    def test_about_names_the_version_and_the_links(self):
        self.show()
        self.menu_actions()["About QiTV"].trigger()
        settings, drawer = self.window.settings, self.window.settings_drawer
        self.assertTrue(settings.visible())
        self.assertEqual(drawer.path(), (ABOUT,))
        self.no_window_shows()
        rows = drawer._right_rows()
        self.assertIn(get_app_version(), [r.note for r in rows])
        drawer.grab()
        # QiTV's cropped logo, above its version, 5 u tall (64 px at 1280)
        logo = next(i for i, r in enumerate(rows) if r.image == "qitv")
        box = drawer._box("right", logo)
        self.assertAlmostEqual(box.image.width() / box.image.height(), logo_aspect(), delta=0.05)
        self.assertLess(logo, next(i for i, r in enumerate(rows) if r.note == get_app_version()))
        # The keys go to its links, each opened in the browser, the texts above them in sight
        QTest.keyClick(self.window, Qt.Key.Key_Right)
        opened = []
        with mock.patch(
            "services.system_open.QDesktopServices.openUrl",
            side_effect=lambda url: opened.append(url.toString()) or True,
        ):
            for _ in range(3):
                QTest.keyClick(self.window, Qt.Key.Key_Return)
                QTest.keyClick(self.window, Qt.Key.Key_Down)
        self.assertEqual(opened, [NOTICES_URL, HOME_URL, ISSUES_URL])
        self.assertTrue(settings.visible())

    def test_check_for_updates_and_report_an_issue(self):
        with (
            mock.patch("ui.tv_menus.check_for_updates") as check,
            mock.patch("services.system_open.QDesktopServices.openUrl") as open_url,
        ):
            actions = self.menu_actions()
            actions["Check for Updates…"].trigger()
            actions["Report an Issue…"].trigger()
        check.assert_called_once_with(self.config, manual=True)
        self.assertEqual(open_url.call_args[0][0].toString(), ISSUES_URL)


class NoProviderTests(WindowCase):
    def provider_list(self):
        return []

    def test_first_launch_without_providers_shows_the_welcome_card(self):
        self.show()
        card, host = self.window.overlays.welcome, self.window.host
        self.assertTrue(wait_until(card.isVisible))
        self.assertTrue(host.isVisible())
        self.assertFalse(self.window.overlays.toast.isVisible())  # no hint under it
        # Laid out for the host's real size, though the host was hidden when it showed.
        self.assertEqual(host.size(), self.window.surface.size())
        self.assertAlmostEqual(card.geometry().center().x(), host.width() / 2, delta=2)
        self.assertAlmostEqual(card.geometry().center().y(), host.height() / 2, delta=2)

    def test_its_button_and_enter_open_the_add_card(self):
        self.show()
        card = self.window.overlays.welcome
        self.assertTrue(wait_until(card.isVisible))
        added = []
        card.addRequested.connect(lambda: added.append(True))
        form = self.window.provider_cards.form
        QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=card.button_rect().center().toPoint())
        self.assertEqual(added, [True])
        self.assertTrue(form.isVisible())  # in Settings (tests/test_welcome.py)
        QTest.keyClick(self.window, Qt.Key.Key_Escape)  # its Cancel: the card again
        self.assertTrue(card.isVisible())
        QTest.keyClick(self.window, Qt.Key.Key_Return)  # OK on a remote
        self.assertTrue(form.isVisible())
        self.assertEqual(added, [True, True])
        self.assertFalse(self.window.overlays.drawer.isVisible())
        elapse(QApplication.doubleClickInterval() + 80)  # no second-click guard left armed

    def test_the_card_hides_once_a_provider_is_saved(self):
        self.show()
        card = self.window.overlays.welcome
        self.assertTrue(wait_until(card.isVisible))
        write_local_provider(self.config_dir)  # what Settings would save
        self.provider_manager.providers = [
            {"type": "M3UPLAYLIST", "name": PROVIDER_NAME, "url": "missing.m3u"}
        ]
        self.window.set_provider(force_update=True)
        self.assertFalse(card.isVisible())


class FailingProviderTests(WindowCase):
    def provider_list(self):
        missing = Path(self.config_dir) / "missing.m3u"
        return [{"type": "M3UPLAYLIST", "name": "Broken", "url": str(missing)}]

    def test_a_failing_provider_shows_an_error_and_the_retry_row(self):
        self.show()
        self.assertTrue(wait_until(lambda: any(kind == "error" for _, kind in self.toasts)))
        errors = [text for text, kind in self.toasts if kind == "error"]
        self.assertTrue(errors[0].startswith("Live TV: "), errors)
        drawer = self.wait_for_drawer()
        self.assertEqual(drawer.message_for("right"), ERROR_TEXT)
        stack = self.window.host.children()  # bottom to top
        toast = self.window.overlays.toast
        self.assertGreater(stack.index(toast), stack.index(drawer))  # the error stays readable


class PipShadeWiringTests(WindowCase):
    def test_the_transport_hears_where_the_small_picture_is(self):
        transport = self.window.overlays.transport
        rect = QRect(880, 400, 360, 200)
        self.window.pip_frame.smallRectChanged.emit(rect)
        self.assertEqual(transport._pip_rect, rect.translated(-transport.pos()))


class SaveConfigTests(WindowCase):
    def test_a_locked_config_is_said_and_the_settings_still_apply(self):
        # A provider change saves through TVWindow.save_config (ui.provider_actions, Free
        # channels): a config.json that cannot be written is said, its path stays out of the
        # log, and what changed applies until QiTV closes.
        self.config.live_latency = "stable"

        def locked(**_kwargs):
            raise PermissionError(13, "Access is denied", os.path.join(self.config_dir, "c"))

        with (
            mock.patch.object(self.config, "save_config", side_effect=locked),
            mock.patch.object(self.window.controller, "settings_saved") as applied,
            self.assertLogs("ui.tv_window", "WARNING") as logs,
        ):
            self.window.save_config()  # (once it raised into Qt)
        self.assertIn((SAVE_FAILED_TEXT, "error"), self.toasts)
        self.assertNotIn(self.config_dir, "\n".join(logs.output))
        applied.assert_called_once_with()  # the player follows all the same
        self.assertEqual(self.config.live_latency, "stable")  # kept until QiTV closes


class DiskAmountSettingTests(unittest.TestCase):
    def window(self, enabled):
        self.amounts, self.dropped, self.secure = [], [], []
        config = SimpleNamespace(
            save_config=lambda **_options: None,
            timeshift_enabled=enabled,
            timeshift_max_mib=512,
            detailed_log=False,
        )
        engine = SimpleNamespace(
            set_disk_amount=self.amounts.append,
            drop_kept=lambda: self.dropped.append(True),
            set_detailed_log=lambda on: None,  # 2.8.2
            set_secure_dns=self.secure.append,  # 2.9.1
        )
        return SimpleNamespace(
            config_manager=config,
            controller=SimpleNamespace(settings_saved=lambda: None),
            kept=None,
            engine=engine,
            remote=SimpleNamespace(apply_config=lambda: None),
        )

    def test_a_saved_disk_amount_reaches_the_helper_at_once(self):
        # 2.8 (review of 2.6): a lowered amount applied only at the next disk open.
        TVWindow.save_config(self.window(enabled=True))
        self.assertEqual(self.amounts, [512 * 1024 * 1024])
        self.assertEqual(self.secure, [False])  # 2.9.1: the helper hears Secure DNS too

    def test_with_the_disk_buffer_off_no_amount_is_sent(self):
        TVWindow.save_config(self.window(enabled=False))
        self.assertEqual(self.amounts, [])


class QtPlatformTests(unittest.TestCase):
    def test_linux_with_an_x_display_prefers_xwayland(self):
        override = qitv_main.qt_platform_override
        for environ in (
            {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
            {"DISPLAY": ":0", "QT_QPA_PLATFORM": "wayland"},
            {"DISPLAY": ":0", "QT_QPA_PLATFORM": "wayland;xcb"},
            {"DISPLAY": ":0", "QT_QPA_PLATFORM": "wayland-egl"},
        ):
            with self.subTest(environ=environ):
                self.assertEqual(override("Linux", environ), "xcb;wayland")

    def test_non_wayland_choice_qitv_override_or_no_x_display(self):
        override = qitv_main.qt_platform_override
        self.assertIsNone(override("Linux", {"DISPLAY": ":0", "QT_QPA_PLATFORM": "offscreen"}))
        self.assertIsNone(override("Linux", {"DISPLAY": ":0", "QT_QPA_PLATFORM": "minimal"}))
        self.assertIsNone(override("Linux", {"DISPLAY": ":0", "QT_QPA_PLATFORM": "xcb"}))
        self.assertEqual(
            override("Linux", {"DISPLAY": ":0", "QITV_QT_PLATFORM": "wayland"}), "wayland"
        )
        self.assertIsNone(override("Linux", {"WAYLAND_DISPLAY": "wayland-0"}))
        self.assertIsNone(override("Darwin", {"DISPLAY": ":0"}))
        self.assertIsNone(override("Windows", {}))


class X11RebindVideoTests(unittest.TestCase):
    def _stub_window(self, handle=200, bound=100, *, seekable=False, time_ms=0, live_reopen=False):
        window = SimpleNamespace()
        window.surface = mock.Mock()
        window.surface.native_handle.return_value = handle
        window._bound_handle = bound
        window._bound = {}
        window.surfaces = {"main": window.surface}
        window.session = mock.Mock()
        window.session.casting.return_value = False
        window.session.state.return_value = PlaybackState.PLAYING
        window.session.is_seekable.return_value = seekable
        window.session.time_ms.return_value = time_ms
        live = mock.Mock()
        live.reopen_player.return_value = live_reopen
        slot = SimpleNamespace(name="main", playback=window.session, live=live)
        window.sessions = mock.Mock()
        window.sessions.slots.return_value = [slot]
        window._players = lambda: [("main", window.session)]
        window._reopen_x11_output = lambda name, player: TVWindow._reopen_x11_output(
            window, name, player
        )
        return window, live

    def test_xcb_rebind_reopens_time_shift_buffer_locally(self):
        window, live = self._stub_window(handle=200, bound=100, live_reopen=True)
        with (
            mock.patch("ui.tv_window._native_video_handles", return_value=True),
            mock.patch("ui.tv_window.QGuiApplication.platformName", return_value="xcb"),
        ):
            TVWindow._bind_video(window, recreated=True)
        window.session.set_window.assert_called_once_with(200)
        live.reopen_player.assert_called_once_with(reset_vout=True)
        window.session.reopen.assert_not_called()

    def test_xcb_rebind_reopens_vod_at_current_position_even_if_xid_reused(self):
        window, live = self._stub_window(
            handle=100, bound=100, seekable=True, time_ms=42_000, live_reopen=False
        )
        with (
            mock.patch("ui.tv_window._native_video_handles", return_value=True),
            mock.patch("ui.tv_window.QGuiApplication.platformName", return_value="xcb"),
        ):
            TVWindow._bind_video(window, recreated=True)
        window.session.set_window.assert_called_once_with(100)
        window.session.reopen.assert_called_once_with(42_000, reset_vout=True, keep_paused=True)

    def test_xcb_initial_bind_and_casting_do_not_reopen(self):
        # First bind (bound=None): nothing to reopen.
        window, _live = self._stub_window(handle=100, bound=None)
        with (
            mock.patch("ui.tv_window._native_video_handles", return_value=True),
            mock.patch("ui.tv_window.QGuiApplication.platformName", return_value="xcb"),
        ):
            TVWindow._bind_video(window, recreated=True)
        window.session.set_window.assert_called_once_with(100)
        window.session.reopen.assert_not_called()
        # Casting: skip reopen even when recreated.
        window, live = self._stub_window(handle=200, bound=100, live_reopen=True)
        window.session.casting.return_value = True
        with (
            mock.patch("ui.tv_window._native_video_handles", return_value=True),
            mock.patch("ui.tv_window.QGuiApplication.platformName", return_value="xcb"),
        ):
            TVWindow._bind_video(window, recreated=True)
        live.reopen_player.assert_not_called()
        window.session.reopen.assert_not_called()


class X11InPlaceHintsTests(unittest.TestCase):
    def test_set_window_hints_sends_motif_and_ewmh_state_and_closes_display(self):
        from ui import x11_window

        fake_x11 = mock.MagicMock()
        fake_x11.XOpenDisplay.return_value = 0x1234
        fake_x11.XDefaultRootWindow.return_value = 0x99
        fake_x11.XInternAtom.side_effect = lambda _dpy, name, _only: {
            b"_MOTIF_WM_HINTS": 101,
            b"_NET_WM_STATE": 102,
            b"_NET_WM_STATE_ABOVE": 103,
        }[name]
        widget = mock.Mock()
        widget.isVisible.return_value = True
        widget.winId.return_value = 0x4400010

        with (
            mock.patch.object(x11_window, "is_xcb", return_value=True),
            mock.patch.object(x11_window, "_load_x11", return_value=fake_x11),
        ):
            ok = x11_window.set_window_hints(widget, frameless=True, on_top=True)
        self.assertTrue(ok)
        fake_x11.XChangeProperty.assert_called_once()
        prop_args = fake_x11.XChangeProperty.call_args[0]
        self.assertEqual(prop_args[:6], (0x1234, 0x4400010, 101, 101, 32, 0))
        self.assertEqual(prop_args[7], 5)
        fake_x11.XSendEvent.assert_called_once()
        send_args = fake_x11.XSendEvent.call_args[0]
        self.assertEqual(send_args[:4], (0x1234, 0x99, 0, (1 << 20) | (1 << 19)))
        fake_x11.XSync.assert_called_once_with(0x1234, 0)
        fake_x11.XCloseDisplay.assert_called_once_with(0x1234)

    def test_skip_window_lists_sets_the_states_on_a_window_not_yet_on_screen(self):
        # The overlay window in a KDE Wayland session (ui/overlay_host.py): a window of its
        # own for the window manager, kept out of the task bar, the pager and the switcher.
        from ui import x11_window

        atoms = {
            b"_NET_WM_STATE": 201,
            b"_NET_WM_STATE_SKIP_TASKBAR": 202,
            b"_NET_WM_STATE_SKIP_PAGER": 203,
            b"_KDE_NET_WM_STATE_SKIP_SWITCHER": 204,
        }
        written = []
        fake_x11 = mock.MagicMock()
        fake_x11.XOpenDisplay.return_value = 0x1234
        fake_x11.XInternAtom.side_effect = lambda _dpy, name, _only: atoms[name]
        fake_x11.XChangeProperty.side_effect = lambda *args: written.append(
            (args[:6], list(args[6]._obj), args[7])
        )
        widget = mock.Mock()
        widget.isVisible.return_value = False
        widget.winId.return_value = 0x4400020

        with (
            mock.patch.object(x11_window, "is_xcb", return_value=True),
            mock.patch.object(x11_window, "_load_x11", return_value=fake_x11),
        ):
            self.assertTrue(x11_window.skip_window_lists(widget))
        # property _NET_WM_STATE, of type ATOM (4), 32 bits, replaced: the three states
        self.assertEqual(written, [((0x1234, 0x4400020, 201, 4, 32, 0), [202, 203, 204], 3)])
        fake_x11.XSync.assert_called_once_with(0x1234, 0)
        fake_x11.XCloseDisplay.assert_called_once_with(0x1234)

    def test_move_resize_asks_the_window_manager_with_the_message_meant_for_it(self):
        # The overlay window in a KDE Wayland session (ui/overlay_host.py): KWin leaves a
        # splash window where it is when the window itself asks (ConfigureWindow, Qt's
        # setGeometry), and moves it for _NET_MOVERESIZE_WINDOW, wherever it is asked to.
        from ui import x11_window

        sent = []
        fake_x11 = mock.MagicMock()
        fake_x11.XOpenDisplay.return_value = 0x1234
        fake_x11.XDefaultRootWindow.return_value = 0x99
        fake_x11.XInternAtom.side_effect = lambda _dpy, name, _only: {
            b"_NET_MOVERESIZE_WINDOW": 301
        }[name]

        def send(dpy, to, propagate, mask, event):
            message = event._obj.xclient
            sent.append(
                (
                    (dpy, to, propagate, mask),
                    (message.type, message.window, message.message_type, message.format),
                    list(message.data.l),
                )
            )

        fake_x11.XSendEvent.side_effect = send
        widget = mock.Mock()
        widget.winId.return_value = 0x4400020

        with (
            mock.patch.object(x11_window, "is_xcb", return_value=True),
            mock.patch.object(x11_window, "_load_x11", return_value=fake_x11),
        ):
            self.assertTrue(x11_window.move_resize(widget, 300, -22, 900, 578))
        # to the root window, for the window manager; a client message (33) about the window;
        # StaticGravity (10) with x, y, width and height given (bits 8 to 11), from an
        # application (bit 12)
        self.assertEqual(
            sent,
            [
                (
                    (0x1234, 0x99, 0, (1 << 20) | (1 << 19)),
                    (33, 0x4400020, 301, 32),
                    [10 | 0xF00 | 0x1000, 300, -22, 900, 578],
                )
            ],
        )
        fake_x11.XSync.assert_called_once_with(0x1234, 0)
        fake_x11.XCloseDisplay.assert_called_once_with(0x1234)

    def test_move_resize_does_nothing_off_xcb_or_without_a_window(self):
        from ui import x11_window

        fake_x11 = mock.MagicMock()
        widget = mock.Mock()
        widget.winId.return_value = 0x4400020
        with mock.patch.object(x11_window, "_load_x11", return_value=fake_x11):
            with mock.patch.object(x11_window, "is_xcb", return_value=False):
                self.assertFalse(x11_window.move_resize(widget, 0, 0, 10, 10))
            widget.winId.return_value = 0
            with mock.patch.object(x11_window, "is_xcb", return_value=True):
                self.assertFalse(x11_window.move_resize(widget, 0, 0, 10, 10))
        fake_x11.XOpenDisplay.assert_not_called()

    def test_skip_window_lists_leaves_a_window_on_screen_and_other_platforms_alone(self):
        # Once it is on screen its states are the window manager's to change.
        from ui import x11_window

        fake_x11 = mock.MagicMock()
        widget = mock.Mock()
        widget.winId.return_value = 0x4400020
        with mock.patch.object(x11_window, "_load_x11", return_value=fake_x11):
            widget.isVisible.return_value = True
            with mock.patch.object(x11_window, "is_xcb", return_value=True):
                self.assertFalse(x11_window.skip_window_lists(widget))
            widget.isVisible.return_value = False
            with mock.patch.object(x11_window, "is_xcb", return_value=False):
                self.assertFalse(x11_window.skip_window_lists(widget))
        fake_x11.XOpenDisplay.assert_not_called()

    def test_set_window_hints_returns_false_off_xcb(self):
        from ui import x11_window

        widget = mock.Mock()
        widget.isVisible.return_value = True
        with mock.patch.object(x11_window, "is_xcb", return_value=False):
            self.assertFalse(x11_window.set_window_hints(widget, frameless=True, on_top=True))

    def test_enter_and_leave_mini_use_in_place_x11_without_set_window_flags(self):
        from PySide6.QtCore import QRect

        win = SimpleNamespace()
        win.isMaximized = lambda: False
        win.normalGeometry = lambda: QRect(50, 50, 1280, 720)
        win.geometry = lambda: QRect(50, 50, 1280, 720)
        win.windowFlags = lambda: Qt.WindowType.Window
        win._x11_on_top = None
        win.stays_on_top = lambda: TVWindow.stays_on_top(win)
        win._mini_restore = None
        win._mini_rect = lambda: QRect(1400, 760, 480, 270)
        win._update_menu_bar = mock.Mock()
        win.setGeometry = mock.Mock()
        win.setWindowFlags = mock.Mock()
        win._show_again = mock.Mock()
        win.raise_ = mock.Mock()
        win.activateWindow = mock.Mock()
        win.host = mock.Mock()
        win.window_cards = mock.Mock()

        with (
            mock.patch("ui.tv_window._macos_desktops", return_value=False),
            mock.patch("ui.tv_window.x11_window.set_window_hints", return_value=True) as hints,
        ):
            TVWindow._enter_mini(win)
            self.assertTrue(win.stays_on_top())
            win.setWindowFlags.assert_not_called()
            win._show_again.assert_not_called()
            hints.assert_called_once_with(win, frameless=True, on_top=True)
            TVWindow._leave_mini(win)
            self.assertFalse(win.stays_on_top())
            win.setWindowFlags.assert_not_called()
            win._show_again.assert_not_called()
            self.assertEqual(
                hints.call_args_list[-1], mock.call(win, frameless=False, on_top=False)
            )


if __name__ == "__main__":
    unittest.main()
