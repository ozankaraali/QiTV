import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (
    QContextMenuEvent,
    QHelpEvent,
    QRegion,
    QWheelEvent,
    QWindowStateChangeEvent,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QListWidget,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid
from timer_fixtures import elapse, pause, timeline, wait_until

from ui import overlay_host, splash_helper
from ui.overlay_host import CHANGE_QUIET_MS, RESTORE_REPORT_MS, SETTLE_CHECK_MS, OverlayHost
from ui.overlays import popup_menu
from ui.overlays.base import Overlay, TooltipWidget
from ui.overlays.captions import CaptionsOverlay
from ui.overlays.popup_menu import Menu
from ui.video_surface import VideoSurface


def surface_rect(surface):
    return QRect(surface.mapToGlobal(QPoint(0, 0)), surface.size())


def goes_fullscreen(host, window, was=Qt.WindowState.WindowNoState):
    """The window's report that its state changed from `was` to fullscreen, as the host's
    filter gets it (the window manager's resizes follow in their own time)."""
    with mock.patch.object(window, "windowState", return_value=Qt.WindowState.WindowFullScreen):
        host.eventFilter(window, QWindowStateChangeEvent(was))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QMainWindow()
        self.surface = VideoSurface()
        self.window.setCentralWidget(self.surface)
        self.window.setGeometry(100, 100, 800, 450)
        self.window.show()
        pause(20)
        self.host = OverlayHost(self.window, self.surface)
        self.panel = Overlay()
        self.host.add_overlay(self.panel)
        self.panel.setGeometry(0, 0, 200, 100)
        self.addCleanup(lambda: isValid(self.window) and self.window.close())


class OverlayHostTests(HostCase):
    def test_a_restore_reported_before_the_state_settles_still_shows_the_overlays(self):
        # X11: the restore's last event came while the window still said minimized, and no
        # event followed (the Linux smoke's "host covers the video surface after a restore").
        self.panel.show()
        pause(20)
        self.assertTrue(self.host.isVisible())
        with mock.patch.object(self.window, "isMinimized", return_value=True):
            self.host.eventFilter(self.window, QEvent(QEvent.Type.WindowStateChange))
            self.assertFalse(self.host.isVisible())
        self.assertTrue(wait_until(self.host.isVisible, 2000))

    def test_overlays_stack_in_the_order_they_are_added(self):
        # One built with the host as its parent already (the PiP label) sat under every overlay
        # added after it: the transport, full-size, then took the clicks on its buttons.
        early = Overlay(self.host)
        later = Overlay()
        self.host.add_overlay(later)
        self.host.add_overlay(early)
        stack = [c for c in self.host.children() if c in (self.panel, later, early)]
        self.assertEqual(stack, [self.panel, later, early])
        for overlay in (self.panel, later, early):
            overlay.setGeometry(0, 0, 200, 100)
            overlay.show()
        self.assertIs(self.host.childAt(50, 50), early)

    def test_hidden_until_an_overlay_is_visible(self):
        self.assertFalse(self.host.isVisible())
        self.panel.show()
        pause(20)
        self.assertTrue(self.host.isVisible())
        self.panel.hide()
        pause(20)
        self.assertFalse(self.host.isVisible())

    def test_glued_to_surface_through_move_and_resize(self):
        self.panel.show()
        pause(20)
        self.assertEqual(self.host.geometry(), surface_rect(self.surface))
        self.window.move(160, 140)
        pause(30)
        self.assertEqual(self.host.geometry(), surface_rect(self.surface))
        self.window.resize(1000, 560)
        pause(30)
        self.assertEqual(self.host.geometry(), surface_rect(self.surface))

    def test_hidden_it_follows_the_window_so_an_overlay_opens_at_the_size_it_shows(self):
        # 2.9, the owner: the channel list sometimes opened as a small square (fine when
        # opened again), a caption tiny: the window changed size while no overlay showed, and
        # the next one laid itself out against the host's old size as it opened.
        self.assertFalse(self.host.isVisible())
        self.window.resize(1200, 675)
        pause(30)
        self.assertEqual(self.host.size(), self.surface.size())
        sizes = []

        class Sized(Overlay):
            def showEvent(inner, event):
                sizes.append(inner.parentWidget().size())
                super().showEvent(event)

        drawer = Sized()
        self.host.add_overlay(drawer)
        drawer.setGeometry(0, 0, self.host.width() // 3, self.host.height())  # as it opens
        drawer.show()
        pause(20)
        self.assertEqual(drawer.height(), self.surface.height())
        self.assertEqual(sizes[0], self.surface.size())

    def test_mask_is_union_of_visible_overlays(self):
        self.panel.show()
        pause(20)
        self.assertEqual(self.host.mask().boundingRect(), QRect(0, 0, 200, 100))

    def test_what_leaves_the_mask_is_cleared_first_and_what_joins_it_is_painted(self):
        # 2.9, macOS: Qt repaints nothing when a window's mask changes. The download question,
        # answered, stayed in the window's buffers outside the mask and came back over the film
        # each time the mask grew there (a hover).
        card = Overlay()
        self.host.add_overlay(card)
        card.setGeometry(300, 50, 300, 120)
        self.panel.show()
        card.show()
        pause(20)
        calls = []
        real_repaint, real_update = self.host.repaint, self.host.update

        def repaint(*args):
            calls.append(("repaint", QRegion(args[0]), QRegion(self.host.mask())))
            real_repaint(*args)

        def update(*args):
            calls.append(("update", QRegion(args[0]), QRegion(self.host.mask())))
            real_update(*args)

        with (
            mock.patch.object(self.host, "repaint", side_effect=repaint),
            mock.patch.object(self.host, "update", side_effect=update),
        ):
            card.hide()
            # Cleared while still inside the mask: the card's place, with the old mask.
            name, region, mask_then = calls[0]
            self.assertEqual(name, "repaint")
            self.assertEqual(region.boundingRect(), QRect(300, 50, 300, 120))
            self.assertTrue(mask_then.contains(QRect(300, 50, 300, 120)))
            self.assertEqual(self.host.mask().boundingRect(), QRect(0, 0, 200, 100))
            calls.clear()
            card.show()  # the mask grows over a place it left: painted at once, all it shows
            name, region, mask_then = calls[-1]
            self.assertEqual(name, "repaint")
            self.assertTrue(region.contains(QRect(300, 50, 300, 120)))
            self.assertTrue(mask_then.contains(QRect(300, 50, 300, 120)))  # once it shows there
            self.assertNotIn("update", [n for n, _r, _m in calls])  # never a frame later

    def test_the_last_overlay_to_hide_is_cleared_and_never_shows_the_whole_window(self):
        # 2.9.3, the owner: when a caption went at a silence, the controls flashed "for a snap
        # second", and old captions now and then. The last overlay to hide was never cleared,
        # and the mask was cleared: the window's whole buffers showed for a frame.
        self.panel.show()
        pause(20)
        calls = []
        real_repaint = self.host.repaint

        def repaint(*args):
            calls.append((QRegion(args[0]) if args else None, QRegion(self.host.mask())))
            real_repaint(*args)

        with mock.patch.object(self.host, "repaint", side_effect=repaint):
            self.panel.hide()
        region, mask_then = calls[0]
        self.assertEqual(region.boundingRect(), QRect(0, 0, 200, 100))  # cleared ...
        self.assertTrue(mask_then.contains(QRect(0, 0, 200, 100)))  # ... while it showed
        self.assertFalse(self.host.mask().isEmpty())  # never the whole window, unmasked

    def test_a_resize_paints_all_it_shows_at_once(self):
        # 2.9: the owner's window left fullscreen; leftovers of older captions showed stretched.
        self.panel.show()
        pause(20)
        painted = []
        real_repaint = self.host.repaint
        with mock.patch.object(
            self.host,
            "repaint",
            side_effect=lambda *a: (painted.append(a), real_repaint(*a)),
        ):
            self.host.sync_geometry()  # nothing moved: nothing painted
            self.assertEqual(painted, [])
            self.surface.resize(self.surface.width() + 40, self.surface.height())
            pause(20)
            self.host.sync_geometry()
        self.assertTrue(painted)

    def test_clicks_on_the_pip_reach_it_unless_an_overlay_claims_them(self):
        # A PiP under the host's overlays takes the clicks no overlay claims there.
        class Buttons(Overlay):  # a bar with one button inside the hole
            def hole_claims(self):
                return QRegion(QRect(500, 300, 30, 30))

        through = Overlay()
        through.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # the banner
        bar = Buttons()
        for overlay, rect in ((through, QRect(0, 250, 800, 200)), (bar, QRect(0, 280, 800, 170))):
            self.host.add_overlay(overlay)
            overlay.setGeometry(rect)
            overlay.show()
        self.panel.setGeometry(360, 240, 100, 100)  # a panel over the PiP keeps its area
        self.panel.show()
        self.host.set_hole(QRect(400, 260, 200, 112))
        mask = self.host.mask()
        self.assertFalse(mask.contains(QPoint(560, 350)))  # the PiP's own
        self.assertTrue(mask.contains(QPoint(510, 310)))  # the bar's button over it
        self.assertTrue(mask.contains(QPoint(420, 300)))  # the panel over it
        self.assertTrue(mask.contains(QPoint(100, 300)))  # beside it: the overlays'
        self.host.set_hole(QRect())
        self.assertTrue(self.host.mask().contains(QPoint(560, 350)))

    def test_hidden_with_window(self):
        self.panel.show()
        pause(20)
        self.window.hide()
        pause(30)
        self.assertFalse(self.host.isVisible())
        self.window.show()
        pause(30)
        self.assertTrue(self.host.isVisible())

    def test_hidden_while_another_page_hides_the_surface(self):
        # The TV window's Library page replaces the player page (and its surface).
        pages = QStackedWidget()
        player = QWidget()
        self.surface.setParent(player)
        player_layout = QVBoxLayout(player)
        player_layout.addWidget(self.surface)
        library = QWidget()
        pages.addWidget(player)
        pages.addWidget(library)
        self.window.setCentralWidget(pages)
        pause(20)
        self.panel.show()
        self.assertTrue(wait_until(self.host.isVisible))
        pages.setCurrentWidget(library)
        pause(20)
        self.assertFalse(self.host.isVisible())
        self.panel.update()  # an overlay still shown changes nothing while the page is away
        self.host.overlay_changed()
        self.assertFalse(self.host.isVisible())
        pages.setCurrentWidget(player)
        self.assertTrue(wait_until(self.host.isVisible))
        self.assertEqual(self.host.geometry(), surface_rect(self.surface))

    def test_a_lent_overlay_shows_elsewhere_and_comes_back_in_its_place(self):
        # 2.14: Settings over the Library's page, then over the picture again, under what was
        # over it before (the guide), over what was under it.
        later, top = Overlay(), Overlay()
        self.host.add_overlay(later)
        self.host.add_overlay(top)
        elsewhere = QWidget()
        elsewhere.resize(300, 200)
        self.addCleanup(elsewhere.deleteLater)
        self.host.show_only(top)  # (the corner player's: it hid any other overlay that showed)
        self.host.lend_overlay(later, elsewhere)
        self.assertIs(later.parentWidget(), elsewhere)
        self.assertNotIn(later, self.host._overlays)
        later.show()
        self.assertFalse(later.isHidden())  # the host's show_only no longer reaches it
        self.host.show_only(None)
        later.hide()
        self.host.take_back_overlay(later)
        self.assertIs(later.parentWidget(), self.host)
        self.assertEqual(self.host._overlays, [self.panel, later, top])
        stack = [c for c in self.host.children() if c in (self.panel, later, top)]
        self.assertEqual(stack, [self.panel, later, top])
        for overlay in (self.panel, later, top):
            overlay.setGeometry(0, 0, 200, 100)
        later.show()
        pause(20)
        self.assertTrue(self.host.isVisible())  # in the mask again
        self.assertTrue(self.host.mask().contains(QPoint(50, 50)))
        self.host.take_back_overlay(later)  # not lent: nothing changes
        self.assertEqual(self.host._overlays, [self.panel, later, top])

    def test_video_surface_is_native(self):
        self.assertGreater(self.surface.native_handle(), 0)

    def test_a_platform_shrink_during_show_snaps_back_and_lays_out_captions_full_size(self):
        # macOS (Qt 6.11): showing a hidden Tool panel over a fullscreen Space synchronously
        # shrank OverlayHost back to its creation frame (100×30 centred on screen), leaving AI
        # captions tiny (11 px) in the middle until another overlay synced geometry.
        captions = CaptionsOverlay(self.host)
        self.host.add_overlay(captions)
        self.host.sync_geometry()
        expected = surface_rect(self.surface)
        real_show = OverlayHost.show

        def shrinking_show(widget):
            real_show(widget)
            widget.setGeometry(QRect(910, 510, 100, 30))

        with mock.patch.object(OverlayHost, "show", shrinking_show):
            captions.show_text("Short sample caption.")
        self.assertEqual(self.host.geometry(), expected)
        self.assertGreater(captions.font_px(), 11)
        self.assertEqual(captions.pages("Short sample caption."), ["Short sample caption."])
        self.assertEqual(self.host.mask().boundingRect(), captions.geometry())

    def test_an_async_platform_resize_snaps_back_without_looping_when_clamped(self):
        self.panel.show()
        pause(20)
        expected = surface_rect(self.surface)
        self.assertEqual(self.host.geometry(), expected)
        # An unrequested platform resize/move while visible snaps back asynchronously.
        self.host.setGeometry(QRect(910, 510, 100, 30))
        self.assertTrue(wait_until(lambda: self.host.geometry() == expected))
        # If a WM clamps setGeometry to another rect, resync tries once per target rect.
        syncs = 0
        real_set = OverlayHost.setGeometry

        def clamped_set(widget, rect):
            nonlocal syncs
            syncs += 1
            real_set(widget, QRect(rect.x(), rect.y(), 600, 300))

        with mock.patch.object(OverlayHost, "setGeometry", clamped_set):
            real_set(self.host, QRect(910, 510, 100, 30))
            pause(50)
        self.assertEqual(syncs, 1)
        # Once the window itself resizes to a new target, drift recovery is armed again.
        self.window.resize(900, 500)
        pause(30)
        self.assertEqual(self.host.geometry(), surface_rect(self.surface))

    def test_wayland_embeds_overlay_host_as_a_child_of_the_surface(self):
        # On Wayland, top-level Tool windows cannot position themselves over the player and
        # stick at (0, 0) when the window moves: embed OverlayHost inside the surface instead.
        with mock.patch("ui.overlay_host._embedded_platform", return_value=True):
            host = OverlayHost(self.window, self.surface)
        self.addCleanup(lambda: isValid(host) and host.deleteLater())
        self.assertFalse(host.isWindow())
        self.assertIs(host.parentWidget(), self.surface)
        panel = Overlay()
        host.add_overlay(panel)
        panel.setGeometry(0, 0, 200, 100)
        panel.show()
        pause(20)
        self.assertTrue(host.isVisible())
        self.assertEqual(host.geometry(), QRect(QPoint(0, 0), self.surface.size()))
        self.window.move(260, 220)
        self.window.resize(960, 540)
        pause(30)
        self.assertEqual(host.geometry(), QRect(QPoint(0, 0), self.surface.size()))
        # A new sibling added to the surface (or raising itself) never covers the embedded host.
        sibling = QWidget(self.surface)
        sibling.setGeometry(0, 0, 200, 100)
        sibling.show()
        pause(20)
        self.assertIs(self.surface.children()[-1], host)
        sibling.raise_()
        pause(20)
        self.assertIs(self.surface.children()[-1], host)

    def test_xcb_bypasses_wm_clamping_and_hides_when_window_is_inactive(self):
        # On X11/XWayland, override-redirect stops KWin from snapping the overlay back into the
        # work area when the player moves partially off-screen or goes fullscreen, while hiding
        # on deactivation prevents the overlay from floating over other apps.
        with mock.patch("ui.overlay_host._x11_bypass_platform", return_value=True):
            host = OverlayHost(self.window, self.surface)
        self.addCleanup(lambda: isValid(host) and host.deleteLater())
        self.assertTrue(bool(host.windowFlags() & Qt.WindowType.X11BypassWindowManagerHint))
        panel = Overlay()
        host.add_overlay(panel)
        panel.setGeometry(0, 0, 200, 100)
        active = [True]
        with mock.patch.object(self.window, "isActiveWindow", side_effect=lambda: active[0]):
            panel.show()
            pause(20)
            self.assertTrue(host.isVisible())
            active[0] = False
            host.eventFilter(self.window, QEvent(QEvent.Type.WindowDeactivate))
            self.assertFalse(host.isVisible())
            active[0] = True
            host.eventFilter(self.window, QEvent(QEvent.Type.WindowActivate))
            self.assertTrue(host.isVisible())
            # Keep-on-top windows (mini player / pinned window) keep overlays when unfocused,
            # unless a modal dialog (QFileDialog) or native popup menu is open.
            active[0] = False
            with mock.patch.object(
                self.window,
                "windowFlags",
                return_value=self.window.windowFlags() | Qt.WindowType.WindowStaysOnTopHint,
            ):
                host.eventFilter(self.window, QEvent(QEvent.Type.WindowDeactivate))
                self.assertTrue(host.isVisible())
                with mock.patch.object(QApplication, "activeModalWidget", return_value=QWidget()):
                    host.eventFilter(self.window, QEvent(QEvent.Type.WindowDeactivate))
                    self.assertFalse(host.isVisible())
        from ui.overlays.base import dialog_parent

        self.assertIs(dialog_parent(panel), self.window)

    def bypassing(self):
        """An override-redirect host (X11 but KDE's Wayland session) with a panel showing; the
        window counts as the active one while `active[0]`."""
        with mock.patch("ui.overlay_host._x11_bypass_platform", return_value=True):
            host = OverlayHost(self.window, self.surface)
        self.addCleanup(lambda: isValid(host) and host.deleteLater())
        panel = Overlay()
        host.add_overlay(panel)
        panel.setGeometry(0, 0, 200, 100)
        active = [True]
        patch_active = mock.patch.object(
            self.window, "isActiveWindow", side_effect=lambda: active[0]
        )
        patch_active.start()
        self.addCleanup(patch_active.stop)
        panel.show()
        pause(20)
        self.assertEqual(host.mask(), QRegion(0, 0, 200, 100))
        return host, active

    def test_an_override_redirect_host_shows_nothing_through_a_fullscreen_change(self):
        # 2.16's window flickers the same way: the hold is X11's, not the managed window's.
        host, _active = self.bypassing()
        goes_fullscreen(host, self.window)
        self.assertEqual(host.mask(), QRegion(0, 0, 1, 1))
        self.assertTrue(host.isVisible())
        self.assertTrue(
            wait_until(lambda: host.mask() == QRegion(0, 0, 200, 100), CHANGE_QUIET_MS + 500)
        )

    def test_one_hidden_during_the_change_shows_its_overlays_as_it_comes_back(self):
        host, active = self.bypassing()
        goes_fullscreen(host, self.window)
        active[0] = False
        host.eventFilter(self.window, QEvent(QEvent.Type.WindowDeactivate))
        self.assertFalse(host.isVisible())
        elapse(CHANGE_QUIET_MS + 20)
        active[0] = True
        host.eventFilter(self.window, QEvent(QEvent.Type.WindowActivate))
        self.assertTrue(host.isVisible())
        self.assertEqual(host.mask(), QRegion(0, 0, 200, 100))

    def test_elsewhere_a_fullscreen_change_leaves_the_overlays_showing(self):
        # macOS and Windows move the host with the window: nothing to wait for.
        self.panel.show()
        pause(20)
        self.assertEqual(self.host.mask(), QRegion(0, 0, 200, 100))
        goes_fullscreen(self.host, self.window)
        self.assertEqual(self.host.mask(), QRegion(0, 0, 200, 100))
        elapse(CHANGE_QUIET_MS + 20)
        self.assertEqual(self.host.mask(), QRegion(0, 0, 200, 100))

    def test_sync_geometry_coalesces_overlay_resize_mask_updates(self):
        # Overlays that resize themselves inside host resizeEvent should not trigger extra
        # mid-resize setMask/repaint cycles before sync_geometry's single final mask update.
        class Following(Overlay):
            def eventFilter(inner, obj, event):
                if obj is inner.parentWidget() and event.type() == QEvent.Type.Resize:
                    inner.setGeometry(0, 0, obj.width(), 120)
                return False

        bar = Following()
        self.host.add_overlay(bar)
        self.host.installEventFilter(bar)
        bar.setGeometry(0, 0, self.host.width(), 120)
        bar.show()
        pause(20)
        mask_calls = 0
        real_update = self.host._update_mask

        def count_mask(*args, **kwargs):
            nonlocal mask_calls
            mask_calls += 1
            return real_update(*args, **kwargs)

        with mock.patch.object(self.host, "_update_mask", side_effect=count_mask):
            self.surface.resize(self.surface.width() + 120, self.surface.height() + 80)
            pause(20)
        self.assertEqual(mask_calls, 1)


class WindowsHostTests(HostCase):
    """On Windows a click on a window that takes no focus leaves the active app as it was: a
    press on what lies over the video activates the player (pull request 54)."""

    def setUp(self):
        super().setUp()
        windows = mock.patch("ui.overlay_host._windows_platform", return_value=True)
        windows.start()
        self.addCleanup(windows.stop)
        self.over = OverlayHost(self.window, self.surface)
        self.addCleanup(lambda: isValid(self.over) and self.over.deleteLater())
        self.card = Overlay()
        self.over.add_overlay(self.card)
        self.card.setGeometry(0, 0, 200, 100)

    def activations(self, active=False):
        """How often a click at (20, 20), as the platform delivers it, activates the player."""
        with (
            mock.patch.object(self.window, "isActiveWindow", return_value=active),
            mock.patch.object(self.window, "activateWindow") as activate,
        ):
            QTest.mouseClick(
                self.over.windowHandle(),
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(20, 20),
            )
            return activate.call_count

    def test_a_press_on_an_overlay_activates_the_player_unless_it_is_active(self):
        self.card.show()
        self.assertTrue(wait_until(self.over.isVisible))
        self.assertEqual(self.activations(), 1)
        self.assertEqual(self.activations(active=True), 0)

    def test_so_does_one_on_a_list_inside_an_overlay(self):
        # The list takes the press: the overlay it is in never hears of it.
        rows = QListWidget(self.card)
        rows.setGeometry(0, 0, 200, 100)
        self.card.show()
        self.assertTrue(wait_until(self.over.isVisible))
        self.assertIsNot(self.over.childAt(20, 20), self.card)
        self.assertEqual(self.activations(), 1)

    def test_so_does_one_where_the_overlay_lets_the_mouse_through(self):
        self.card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.card.show()
        self.assertTrue(wait_until(self.over.isVisible))
        self.assertIsNone(self.over.childAt(20, 20))
        self.assertEqual(self.activations(), 1)

    def test_it_still_does_after_the_host_hid_and_showed_again(self):
        self.card.show()
        self.assertTrue(wait_until(self.over.isVisible))
        self.card.hide()
        self.assertTrue(wait_until(lambda: not self.over.isVisible()))
        self.card.show()
        self.assertTrue(wait_until(self.over.isVisible))
        self.assertEqual(self.activations(), 1)

    def test_elsewhere_a_press_leaves_the_activation_to_the_system(self):
        self.panel.show()  # self.host: made and shown as on this platform
        with mock.patch("ui.overlay_host._windows_platform", return_value=False):
            other = OverlayHost(self.window, self.surface)
        self.addCleanup(lambda: isValid(other) and other.deleteLater())
        self.over = other
        self.card = Overlay()
        other.add_overlay(self.card)
        self.card.setGeometry(0, 0, 200, 100)
        self.card.show()
        self.assertTrue(wait_until(other.isVisible))
        self.assertEqual(self.activations(), 0)


class ManagedHostCase(HostCase):
    """The overlay window as it is under XWayland in a KDE Wayland session: one the window
    manager manages and stacks with the player (ui/overlay_host.py, _x11_managed_platform).
    An override-redirect one is above every menu of the panel there, and takes its clicks."""

    def setUp(self):
        super().setUp()
        self.listed = []  # whether the host showed, each time it was kept out of the lists
        skip = mock.patch(
            "ui.overlay_host.x11_window.skip_window_lists",
            side_effect=lambda widget: self.listed.append(widget.isVisible()) or True,
        )
        skip.start()
        self.addCleanup(skip.stop)
        # The window manager, asked for a place (x11_window.move_resize): it moves the host
        # there in its own time, as KWin does, unless the test has it not answer.
        self.asked = []
        self.obeys = True
        self.can_ask = True
        move = mock.patch("ui.overlay_host.x11_window.move_resize", side_effect=self.move_resize)
        move.start()
        self.addCleanup(move.stop)
        with (
            mock.patch("ui.overlay_host._x11_managed_platform", return_value=True),
            mock.patch("ui.overlay_host._x11_bypass_platform", return_value=True),
        ):
            self.managed = OverlayHost(self.window, self.surface)
        self.addCleanup(lambda: isValid(self.managed) and self.managed.deleteLater())
        self.card = Overlay()
        self.managed.add_overlay(self.card)
        self.card.setGeometry(0, 0, 200, 100)

    def move_resize(self, widget, x, y, width, height):
        if not self.can_ask:
            return False
        self.asked.append((x, y, width, height))
        if self.obeys:
            QTimer.singleShot(
                0, lambda: isValid(widget) and widget.setGeometry(x, y, width, height)
            )
        return True

    def follow(self):
        """The host has seen the window that was on screen before it was made, and the window
        manager has placed it as it shows it and moved it back over the video when asked."""
        self.managed.overlay_changed()
        pause(20)
        self.placed()

    def placed(self):
        expected = surface_rect(self.surface)
        self.managed.setGeometry(expected.translated(0, -14))  # centred on the player's frame
        self.assertTrue(wait_until(lambda: self.managed.geometry() == expected))

    def press(self):
        QTest.mouseClick(
            self.managed.windowHandle(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            QPoint(20, 20),
        )


class ManagedHostTests(ManagedHostCase):
    def test_it_is_a_window_the_window_manager_stacks_and_never_focuses(self):
        flags = self.managed.windowFlags()
        self.assertEqual(self.managed.windowType(), Qt.WindowType.SplashScreen)
        self.assertFalse(bool(flags & Qt.WindowType.X11BypassWindowManagerHint))
        self.assertTrue(bool(flags & Qt.WindowType.FramelessWindowHint))
        self.assertTrue(bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus))
        self.assertTrue(self.managed.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        # Untied from the player (below), it must not count as a window that keeps the app open.
        self.assertFalse(self.managed.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose))

    def test_it_stays_on_screen_with_nothing_to_show_as_one_clear_pixel(self):
        # Shown again for every caption, the window manager would place it anew each time
        # (over the middle of the player) before it could be moved back over the video.
        self.follow()
        self.assertTrue(self.managed.isVisible())
        self.assertEqual(self.managed.geometry(), surface_rect(self.surface))
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))
        self.card.show()
        pause(20)
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 200, 100))
        self.card.hide()
        pause(20)
        self.assertTrue(self.managed.isVisible())
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))

    def test_what_the_last_overlay_painted_is_cleared_before_only_the_pixel_shows(self):
        self.card.show()
        self.follow()
        calls = []
        real_repaint = self.managed.repaint

        def repaint(*args):
            calls.append((QRegion(args[0]) if args else None, QRegion(self.managed.mask())))
            real_repaint(*args)

        with mock.patch.object(self.managed, "repaint", side_effect=repaint):
            self.card.hide()
        self.assertTrue(calls)
        region, mask_then = calls[0]
        self.assertEqual(region, QRegion(0, 0, 200, 100))  # all of it, the pixel's place too
        self.assertEqual(mask_then, QRegion(0, 0, 200, 100))  # ... while it still showed

    def test_it_stays_while_another_window_is_the_active_one_or_a_menu_is_open(self):
        self.card.show()
        self.follow()
        with mock.patch.object(self.window, "isActiveWindow", return_value=False):
            self.managed.eventFilter(self.window, QEvent(QEvent.Type.WindowDeactivate))
            self.assertTrue(self.managed.isVisible())
            with mock.patch.object(QApplication, "activePopupWidget", return_value=QWidget()):
                self.managed.overlay_changed()
                self.assertTrue(self.managed.isVisible())

    def test_it_leaves_as_a_dialog_of_the_app_opens_and_returns_once_that_has_gone(self):
        # While both are on screen the window manager ties the host to the dialog and no
        # longer to the player; and a caption would lie over the dialog.
        self.card.show()
        pause(20)
        dialog = QDialog(self.window)
        self.addCleanup(dialog.deleteLater)
        dialog.open()
        self.assertFalse(self.managed.isVisible())  # at once: the dialog's window shows next
        self.managed.overlay_changed()  # a caption changes meanwhile
        self.assertFalse(self.managed.isVisible())
        dialog.close()
        self.assertFalse(self.managed.isVisible())  # the dialog's window goes first
        self.assertTrue(wait_until(self.managed.isVisible))
        self.assertEqual(self.managed.geometry(), surface_rect(self.surface))

    def test_it_leaves_with_the_window_and_while_another_page_hides_the_video(self):
        pages = QStackedWidget()
        player = QWidget()
        self.surface.setParent(player)
        QVBoxLayout(player).addWidget(self.surface)
        library = QWidget()
        pages.addWidget(player)
        pages.addWidget(library)
        self.window.setCentralWidget(pages)
        pause(20)
        self.follow()
        self.assertTrue(self.managed.isVisible())
        pages.setCurrentWidget(library)
        pause(20)
        self.assertFalse(self.managed.isVisible())
        pages.setCurrentWidget(player)
        self.assertTrue(wait_until(self.managed.isVisible))
        self.window.showMinimized()
        pause(30)
        self.assertFalse(self.managed.isVisible())
        self.window.showNormal()
        self.assertTrue(wait_until(self.managed.isVisible))
        self.window.hide()
        pause(30)
        self.assertFalse(self.managed.isVisible())

    def test_showing_it_asks_the_window_manager_for_no_raise(self):
        # A raise an application asks for can end as the window "demanding attention".
        self.window.hide()
        pause(30)
        self.assertFalse(self.managed.isVisible())
        with mock.patch.object(self.managed, "raise_") as raised:
            self.window.show()
            self.assertTrue(wait_until(self.managed.isVisible))
            pause(SETTLE_CHECK_MS + 50)
        raised.assert_not_called()

    def test_before_each_show_it_is_untied_from_the_player_and_kept_out_of_window_lists(self):
        # Tied to the player's window, the task bar would activate the host for the player's
        # entry: a window that takes no focus, so the click would do nothing.
        self.follow()
        self.assertIsNone(self.managed.windowHandle().transientParent())
        self.assertEqual(self.listed, [False])  # asked while it was not on screen yet
        self.window.hide()
        pause(30)
        self.window.show()
        self.assertTrue(wait_until(self.managed.isVisible))
        self.assertIsNone(self.managed.windowHandle().transientParent())
        self.assertEqual(self.listed, [False, False])

    def test_a_press_on_it_while_another_window_is_active_activates_the_player(self):
        # The window manager gives a click on a window that takes no focus to nobody.
        self.card.show()
        self.follow()
        with (
            mock.patch.object(self.window, "isActiveWindow", return_value=False),
            mock.patch.object(self.window, "activateWindow") as activate,
        ):
            self.press()
            activate.assert_called_once_with()
        with (
            mock.patch.object(self.window, "isActiveWindow", return_value=True),
            mock.patch.object(self.window, "activateWindow") as activate,
        ):
            self.press()
            activate.assert_not_called()

    def test_one_minimized_with_the_player_comes_back_restored(self):
        # The window manager minimizes it with the player; Qt hears of that once the host has
        # hidden, and would show it minimized from then on.
        self.follow()
        self.window.hide()
        pause(30)
        self.managed.setWindowState(Qt.WindowState.WindowMinimized)
        self.window.show()
        self.assertTrue(wait_until(self.managed.isVisible))
        self.assertTrue(self.managed.isMinimized())
        self.assertTrue(wait_until(lambda: not self.managed.isMinimized()))
        self.assertTrue(self.managed.isVisible())

    def test_a_window_state_change_moves_it_once_when_the_events_are_through(self):
        # Going fullscreen: the state, then the menu bar and the window manager's resizes.
        self.card.show()
        self.follow()
        syncs = []
        real_sync = self.managed.sync_geometry
        with mock.patch.object(
            self.managed, "sync_geometry", side_effect=lambda: syncs.append(1) or real_sync()
        ):
            self.managed.eventFilter(self.window, QEvent(QEvent.Type.WindowStateChange))
            self.managed.eventFilter(self.window, QEvent(QEvent.Type.Resize))
            self.managed.eventFilter(self.surface, QEvent(QEvent.Type.Resize))
            self.assertEqual(syncs, [])
            pause(20)
            self.assertEqual(syncs, [1])

    def test_through_a_fullscreen_change_only_the_clear_pixel_shows_until_the_window_is_still(
        self,
    ):
        # The menu bar goes, then the window manager resizes the window, and the host follows
        # each step: its overlays lay over the new window where the old one had them, then half
        # drawn (the owner, of 2.17.2: "a small flicker when going to fullscreen").
        self.card.show()
        self.follow()
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 200, 100))
        goes_fullscreen(self.managed, self.window)
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))
        self.window.setGeometry(40, 30, 1000, 600)  # the window manager's resize
        # Over the video again, but a step on the way could look the same: not yet.
        place, mask = elapse(20, lambda: (self.managed.geometry(), self.managed.mask()))
        self.assertEqual(place, surface_rect(self.surface))
        self.assertEqual(mask, QRegion(0, 0, 1, 1))
        self.assertTrue(
            wait_until(
                lambda: self.managed.mask() == QRegion(0, 0, 200, 100), CHANGE_QUIET_MS + 500
            )
        )

    def test_each_further_step_of_the_change_restarts_the_wait(self):
        self.card.show()
        self.follow()
        goes_fullscreen(self.managed, self.window)
        half = CHANGE_QUIET_MS // 2
        # A further step half the wait on; a look a quarter of the wait after the first wait
        # would have ended, which is before the wait from that step ends.
        _moved, mask = timeline(
            (half, lambda: self.window.setGeometry(40, 30, 1000, 600)),
            (CHANGE_QUIET_MS + half // 2, self.managed.mask),
        )
        self.assertEqual(mask, QRegion(0, 0, 1, 1))
        self.assertTrue(
            wait_until(
                lambda: self.managed.mask() == QRegion(0, 0, 200, 100), CHANGE_QUIET_MS + 500
            )
        )

    def test_a_host_not_over_the_video_once_the_window_is_still_shows_nothing_yet(self):
        self.card.show()
        self.follow()
        goes_fullscreen(self.managed, self.window)
        self.obeys = False  # the window manager leaves it where it is
        self.window.setGeometry(40, 30, 1000, 600)
        expected = surface_rect(self.surface)
        wanted = (expected.x(), expected.y(), expected.width(), expected.height())
        asked = elapse(20, lambda: self.asked.count(wanted))
        self.assertGreaterEqual(asked, 1)
        # The window is still and the host is not there: asked once more, nothing shows.
        again, mask = elapse(
            CHANGE_QUIET_MS + 40, lambda: (self.asked.count(wanted), self.managed.mask())
        )
        self.assertGreater(again, asked)
        self.assertEqual(mask, QRegion(0, 0, 1, 1))
        # It never comes: the overlays show after a while all the same.
        self.assertTrue(
            wait_until(
                lambda: self.managed.mask() == QRegion(0, 0, 200, 100), SETTLE_CHECK_MS + 500
            )
        )

    def test_a_state_change_that_leaves_the_windows_size_alone_holds_nothing(self):
        self.card.show()
        self.follow()
        with mock.patch.object(
            self.window, "windowState", return_value=Qt.WindowState.WindowNoState
        ):
            self.managed.eventFilter(
                self.window, QWindowStateChangeEvent(Qt.WindowState.WindowActive)
            )
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 200, 100))
        # Maximized is a change of size as fullscreen is.
        with mock.patch.object(
            self.window, "windowState", return_value=Qt.WindowState.WindowMaximized
        ):
            self.managed.eventFilter(
                self.window, QWindowStateChangeEvent(Qt.WindowState.WindowNoState)
            )
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))

    def test_where_the_window_manager_puts_it_as_it_shows_it_moves_back_over_the_video(self):
        self.follow()
        expected = surface_rect(self.surface)
        self.managed.setGeometry(expected.translated(0, -14))  # centred on the player's frame
        self.assertTrue(wait_until(lambda: self.managed.geometry() == expected))

    def test_on_screen_its_place_is_asked_of_the_window_manager_and_not_set_by_qt(self):
        # 2.17.1, the owner: "ui is detached and flickers". KWin answers a splash window's own
        # request for a place (Qt's setGeometry) with the place it has, which Qt takes for a
        # new one: the host stayed where KWin had put it, its overlays laid out for the
        # video's size and then for its own, at every change. KWin does move it for the
        # message meant for window managers (x11_window.move_resize).
        self.follow()
        self.obeys = False
        del self.asked[:]
        before = self.managed.geometry()
        with mock.patch.object(self.managed, "setGeometry") as set_geometry:
            self.window.setGeometry(160, 140, 900, 500)
            pause(30)
        expected = surface_rect(self.surface)
        self.assertNotEqual(expected, before)
        self.assertTrue(self.asked)
        self.assertEqual(
            self.asked[-1], (expected.x(), expected.y(), expected.width(), expected.height())
        )
        set_geometry.assert_not_called()
        self.assertEqual(self.managed.geometry(), before)  # until the window manager moves it

    def test_once_the_window_manager_has_moved_it_all_it_shows_is_painted_at_its_new_size(self):
        self.card.show()
        self.follow()
        self.obeys = False
        self.window.setGeometry(160, 140, 900, 500)
        pause(30)
        expected = surface_rect(self.surface)
        painted = []
        with mock.patch.object(
            self.managed, "repaint", side_effect=lambda *args: painted.append(args)
        ):
            self.managed.setGeometry(expected)  # the window manager's answer
        self.assertEqual(self.managed.geometry(), expected)
        self.assertIn((QRegion(0, 0, 200, 100),), painted)

    def test_not_on_screen_its_place_is_set_at_once(self):
        # An overlay lays itself out against the host as it opens, before the host shows; and
        # a window not on screen yet is not the window manager's.
        self.follow()
        self.window.hide()
        pause(30)
        del self.asked[:]
        self.window.resize(900, 500)
        seen = []
        real_show = self.managed.show

        def show():
            seen.append((self.managed.size(), list(self.asked)))
            real_show()

        with mock.patch.object(self.managed, "show", side_effect=show):
            self.window.show()
            self.assertTrue(wait_until(self.managed.isVisible))
        self.assertEqual(seen, [(self.surface.size(), [])])
        self.assertEqual(self.surface.size(), QSize(900, 500))

    def test_a_window_manager_that_cannot_be_asked_gets_qts_own_request(self):
        self.follow()
        self.can_ask = False
        self.window.setGeometry(160, 140, 900, 500)
        pause(30)
        self.assertEqual(self.managed.geometry(), surface_rect(self.surface))

    def test_as_it_shows_only_the_clear_pixel_shows_until_it_is_over_the_video(self):
        # KWin places it as it shows it (in the middle of the screen at first, then centred on
        # the player's frame): the overlays would show there for a moment.
        self.card.show()
        self.follow()
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 200, 100))
        self.window.hide()
        pause(30)
        self.window.show()
        self.assertTrue(wait_until(self.managed.isVisible))
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))
        expected = surface_rect(self.surface)
        self.obeys = False
        self.managed.setGeometry(expected.translated(0, -14))  # where KWin puts it
        pause(20)
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))
        self.assertEqual(self.asked[-1][:2], (expected.x(), expected.y()))
        self.managed.setGeometry(expected)  # moved back
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 200, 100))

    def test_a_window_manager_that_leaves_it_where_it_showed_delays_the_overlays_briefly(self):
        self.card.show()
        self.managed.overlay_changed()
        pause(20)
        self.assertTrue(self.managed.isVisible())
        self.assertEqual(self.managed.mask(), QRegion(0, 0, 1, 1))
        self.assertTrue(
            wait_until(
                lambda: self.managed.mask() == QRegion(0, 0, 200, 100), SETTLE_CHECK_MS + 500
            )
        )

    def test_the_x_servers_pixels_for_a_place_on_a_scaled_screen(self):
        # Qt scales what is on a screen from the screen's corner, which is the same for both.
        pixels = overlay_host._x11_pixels
        self.assertEqual(pixels(QRect(300, 222, 900, 578), QPoint(0, 0), 1.0), (300, 222, 900, 578))
        self.assertEqual(pixels(QRect(150, 111, 450, 289), QPoint(0, 0), 2.0), (300, 222, 900, 578))
        self.assertEqual(
            pixels(QRect(3840 + 100, 50, 201, 101), QPoint(3840, 0), 1.5), (3990, 75, 302, 152)
        )

    def test_the_startup_fade_takes_it_along(self):
        self.assertIn(self.managed, splash_helper.glued_layers(self.window))
        self.assertIn(self.host, splash_helper.glued_layers(self.window))


class ManagedPlatformTests(unittest.TestCase):
    """Where the overlay window is a managed one: under XWayland, in a KDE Wayland session."""

    KDE_WAYLAND = {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"}

    def managed(self, platform, env):
        cleared = {
            name: ""
            for name in (
                "QITV_OVERLAY_WINDOW",
                "XDG_SESSION_TYPE",
                "WAYLAND_DISPLAY",
                "XDG_CURRENT_DESKTOP",
                "KDE_FULL_SESSION",
            )
        }
        with (
            mock.patch.dict(os.environ, {**cleared, **env}),
            mock.patch.object(overlay_host.QGuiApplication, "platformName", return_value=platform),
        ):
            return overlay_host._x11_managed_platform()

    def test_under_xwayland_in_a_kde_wayland_session(self):
        self.assertTrue(self.managed("xcb", self.KDE_WAYLAND))
        self.assertTrue(
            self.managed("xcb", {"WAYLAND_DISPLAY": "wayland-0", "KDE_FULL_SESSION": "true"})
        )
        self.assertTrue(
            self.managed(
                "xcb", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "ubuntu:kde"}
            )
        )

    def test_not_on_other_desktops_nor_in_an_x11_session_nor_on_other_platforms(self):
        self.assertFalse(
            self.managed("xcb", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"})
        )
        self.assertFalse(
            self.managed("xcb", {"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "KDE"})
        )
        self.assertFalse(self.managed("wayland", self.KDE_WAYLAND))
        self.assertFalse(self.managed("offscreen", self.KDE_WAYLAND))

    def test_the_environment_can_choose_either_window(self):
        self.assertFalse(self.managed("xcb", {**self.KDE_WAYLAND, "QITV_OVERLAY_WINDOW": "bypass"}))
        self.assertTrue(self.managed("xcb", {"QITV_OVERLAY_WINDOW": "managed"}))
        self.assertFalse(self.managed("offscreen", {"QITV_OVERLAY_WINDOW": "managed"}))
        self.assertTrue(self.managed("xcb", {**self.KDE_WAYLAND, "QITV_OVERLAY_WINDOW": "other"}))


class InputShapePlatformTests(unittest.TestCase):
    """Hyprland ignores XWayland ShapeBounding, so the host must clip only clicks, not pixels."""

    def input_only(self, platform, env):
        cleared = {name: "" for name in ("XDG_CURRENT_DESKTOP", "HYPRLAND_INSTANCE_SIGNATURE")}
        with (
            mock.patch.dict(os.environ, {**cleared, **env}),
            mock.patch.object(overlay_host.QGuiApplication, "platformName", return_value=platform),
        ):
            return overlay_host._xwayland_input_shape_platform()

    def test_hyprland_on_xwayland(self):
        self.assertTrue(self.input_only("xcb", {"XDG_CURRENT_DESKTOP": "Hyprland"}))
        self.assertTrue(self.input_only("xcb", {"HYPRLAND_INSTANCE_SIGNATURE": "signature"}))
        self.assertTrue(self.input_only("xcb", {"XDG_CURRENT_DESKTOP": "ubuntu:HYPRLAND"}))

    def test_other_platforms_and_desktops_keep_their_window_mask(self):
        self.assertFalse(self.input_only("xcb", {"XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertFalse(self.input_only("xcb", {"XDG_CURRENT_DESKTOP": "GNOME"}))
        self.assertFalse(self.input_only("wayland", {"XDG_CURRENT_DESKTOP": "Hyprland"}))
        self.assertFalse(self.input_only("offscreen", {"HYPRLAND_INSTANCE_SIGNATURE": "signature"}))


class InputShapeHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_host(self):
        window = QMainWindow()
        surface = VideoSurface()
        window.setCentralWidget(surface)
        window.setGeometry(100, 100, 800, 450)
        window.show()
        pause(20)
        self.addCleanup(window.close)
        with mock.patch.object(overlay_host, "_xwayland_input_shape_platform", return_value=True):
            return OverlayHost(window, surface)

    def test_the_host_stays_unshaped_and_only_its_input_shape_follows_the_overlays(self):
        host = self.make_host()
        card = Overlay()
        host.add_overlay(card)
        card.setGeometry(300, 50, 300, 120)
        with mock.patch.object(
            overlay_host.x11_window, "set_input_shape", return_value=True
        ) as shape:
            card.show()
            pause(20)
            self.assertEqual(shape.call_args.args[1], QRegion(300, 50, 300, 120))
            self.assertTrue(host.mask().isEmpty())
            self.assertEqual(host._shape_region, QRegion(300, 50, 300, 120))
            card.hide()
            pause(20)
            self.assertFalse(host.isVisible())

    def test_a_missing_input_shape_falls_back_to_the_window_mask(self):
        host = self.make_host()
        card = Overlay()
        host.add_overlay(card)
        card.setGeometry(300, 50, 300, 120)
        with mock.patch.object(overlay_host.x11_window, "set_input_shape", return_value=False):
            card.show()
            pause(20)
        self.assertFalse(host._input_only_shape)
        self.assertEqual(host.mask().boundingRect(), QRect(300, 50, 300, 120))

    def test_the_input_shape_is_in_the_x_servers_pixels(self):
        # Qt scales a mask itself; the input shape goes to the X server past Qt.
        scaled = overlay_host._x11_region
        card = QRegion(150, 200, 180, 41)
        self.assertEqual(scaled(card, 1.0), card)
        self.assertEqual(scaled(card, 2.0), QRegion(300, 400, 360, 82))
        self.assertEqual(
            scaled(card, 1.5), QRegion(225, 300, 270, 62)
        )  # 61.5: the pixel it touches
        beside = QRegion(0, 0, 33, 10).united(QRegion(33, 5, 20, 10))
        self.assertEqual(scaled(beside, 1.25).boundingRect(), QRect(0, 0, 67, 19))
        self.assertTrue(scaled(beside, 1.25).contains(QRect(40, 7, 3, 5)))  # no gap at the seam

    def test_the_x_server_is_told_where_clicks_go_and_not_where_to_paint(self):
        # Shape kind 1 is ShapeClip: Qt's painting was cut to the overlays (after a resize the
        # rest of the window kept what had been under it) and every click stayed with the host.
        x11, xext, widget = mock.MagicMock(), mock.MagicMock(), mock.Mock()
        x11.XOpenDisplay.return_value = 0x1234
        widget.winId.return_value = 0x4400030
        told = []
        xext.XShapeCombineRectangles.side_effect = lambda *args: told.append(
            (args[:5], [(r.x, r.y, r.width, r.height) for r in args[5]], args[6:])
        )
        with (
            mock.patch.object(overlay_host.x11_window, "is_xcb", return_value=True),
            mock.patch.object(overlay_host.x11_window, "_load_x11", return_value=x11),
            mock.patch.object(overlay_host.x11_window, "_load_xext", return_value=xext),
        ):
            self.assertTrue(
                overlay_host.x11_window.set_input_shape(widget, QRegion(300, 50, 300, 120))
            )
        shape_input, shape_bounding, shape_set, unsorted = 2, 0, 0, 0  # shapeconst.h, shape.h
        self.assertEqual(
            told,
            [
                (
                    (0x1234, 0x4400030, shape_input, 0, 0),
                    [(300, 50, 300, 120)],
                    (1, shape_set, unsorted),
                )
            ],
        )
        xext.XShapeCombineMask.assert_called_once_with(
            0x1234, 0x4400030, shape_bounding, 0, 0, 0, shape_set
        )
        x11.XCloseDisplay.assert_called_once_with(0x1234)

    def test_a_new_scale_or_x11_window_gets_the_input_shape_again(self):
        host = self.make_host()
        card = Overlay()
        host.add_overlay(card)
        card.setGeometry(300, 50, 300, 120)
        with mock.patch.object(
            overlay_host.x11_window, "set_input_shape", return_value=True
        ) as shape:
            card.show()
            pause(20)
            shape.reset_mock()
            host.overlay_changed()
            shape.assert_not_called()  # nothing changed
            with mock.patch.object(host, "devicePixelRatioF", return_value=2.0):
                host.overlay_changed()
                self.assertEqual(shape.call_args.args[1], QRegion(600, 100, 600, 240))
                shape.reset_mock()
                host.overlay_changed()
                shape.assert_not_called()
                with mock.patch.object(host, "winId", return_value=int(host.winId()) + 1):
                    host.overlay_changed()
                    self.assertEqual(shape.call_args.args[1], QRegion(600, 100, 600, 240))


class PlatformReports(QObject):
    """Swallows the platform's reports of window state changes (spontaneous events)."""

    def eventFilter(self, obj, event):
        return event.type() == QEvent.Type.WindowStateChange and event.spontaneous()


class RestoreFromDockTests(HostCase):
    """macOS animates a restore out of the Dock and reports it once the window has landed,
    while Qt reports a restore it asked for itself (showNormal()) at once. A host shown on
    Qt's word sat in its final place before the window had flown in."""

    def setUp(self):
        super().setUp()
        animated = patch("ui.overlay_host.animates_restore", return_value=True)
        animated.start()
        self.addCleanup(animated.stop)
        self.panel.show()
        pause(20)

    def minimize(self):
        self.window.showMinimized()
        self.assertTrue(wait_until(lambda: not self.host.isVisible()))
        pause(20)  # and the platform's report of it

    def test_overlays_wait_for_the_platform_to_report_the_restore(self):
        self.minimize()
        self.window.showNormal()  # the offscreen platform reports it on the next event loop pass
        self.assertFalse(self.window.isMinimized())
        self.assertFalse(self.host.isVisible())
        self.assertTrue(wait_until(self.host.isVisible, RESTORE_REPORT_MS // 2))  # not the fallback
        self.assertEqual(self.host.geometry(), surface_rect(self.surface))

    def test_overlays_return_after_a_while_without_the_platform_report(self):
        self.minimize()
        reports = PlatformReports()
        self.window.windowHandle().installEventFilter(reports)  # runs before the host's filter
        self.window.showNormal()
        elapse(RESTORE_REPORT_MS // 2)
        self.assertFalse(self.host.isVisible())
        elapse(RESTORE_REPORT_MS // 2 + 200)
        self.assertTrue(self.host.isVisible())

    def test_elsewhere_overlays_return_with_the_window(self):
        with patch("ui.overlay_host.animates_restore", return_value=False):
            self.minimize()
            self.window.showNormal()
            self.assertTrue(self.host.isVisible())


def wheel(widget, dy, modifiers=Qt.KeyboardModifier.NoModifier):
    event = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, dy),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


class PointerBehaviourMixin:
    """Run against both VideoSurface and OverlayHost: they must debounce identically."""

    def target(self):
        raise NotImplementedError

    def collect(self):
        got = {"clicked": 0, "doubleClicked": 0, "steps": []}
        t = self.target()
        t.clicked.connect(lambda: got.__setitem__("clicked", got["clicked"] + 1))
        t.doubleClicked.connect(lambda: got.__setitem__("doubleClicked", got["doubleClicked"] + 1))
        t.wheelSteps.connect(lambda n, m: got["steps"].append(n))
        return got

    def test_press_fires_one_click_after_the_interval(self):
        got = self.collect()
        QTest.mouseClick(self.target(), Qt.MouseButton.LeftButton)
        self.assertEqual(got["clicked"], 0)
        elapse(QApplication.doubleClickInterval() + 100)
        self.assertEqual(got["clicked"], 1)

    def test_double_click_cancels_the_click(self):
        got = self.collect()
        QTest.mouseClick(self.target(), Qt.MouseButton.LeftButton)
        QTest.mouseDClick(self.target(), Qt.MouseButton.LeftButton)
        elapse(QApplication.doubleClickInterval() + 100)
        self.assertEqual(got["doubleClicked"], 1)
        self.assertEqual(got["clicked"], 0)

    def test_small_wheel_deltas_accumulate(self):
        got = self.collect()
        for _ in range(12):
            wheel(self.target(), 10)
        self.assertEqual(got["steps"], [-1])  # scroll up (positive delta) = previous

    def test_the_menu_a_right_press_opens_stays_open(self):
        """Issue 53: the menu of what plays opens at a right press on the picture, and stays
        through that press, its release and the context-menu event Windows sends after the
        release. The press went on to the surface's parent, where the menu's filter took it for
        a click elsewhere and closed it at once (on Windows it showed for two frames)."""
        menu = Menu()
        menu.add("Add to favorites", lambda: None)
        shown = []

        def asked(pos):
            shown.append(popup_menu.popup(menu, self.panel, at=pos, follow=False))

        target = self.target()
        target.contextRequested.connect(asked)
        where = QPoint(300, 200)
        QTest.mousePress(target, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, where)
        self.assertEqual(len(shown), 1)
        overlay = shown[0]
        self.assertTrue(overlay.shown())
        QTest.mouseRelease(
            target, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, where
        )
        context = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, where, target.mapToGlobal(where)
        )
        QApplication.sendEvent(target, context)
        pause(20)
        self.assertTrue(overlay.shown())


class VideoSurfacePointerTests(PointerBehaviourMixin, HostCase):
    def target(self):
        return self.surface


class OverlayHostPointerTests(PointerBehaviourMixin, HostCase):
    def setUp(self):
        super().setUp()
        self.panel.show()
        pause(20)

    def target(self):
        return self.host


class LifetimeTests(HostCase):
    def test_remove_overlay_and_destroyed_overlay(self):
        self.panel.show()
        pause(20)
        self.host.remove_overlay(self.panel)
        self.assertEqual(self.host.visible_overlays(), [])
        other = Overlay()
        self.host.add_overlay(other)
        other.setGeometry(0, 0, 10, 10)
        other.show()
        other.deleteLater()
        pause(30)
        self.assertEqual(self.host.visible_overlays(), [])

    def test_filters_survive_window_destruction(self):
        self.panel.show()
        pause(20)
        self.window.deleteLater()
        pause(50)
        self.host.eventFilter(self.window, QEvent(QEvent.Type.Move))  # must not raise

    def test_reattaches_when_native_window_changes(self):
        calls = []
        with patch(
            "ui.overlay_host.attach_child_window", lambda p, c: calls.append(int(c.winId())) or True
        ):
            self.panel.show()
            pause(20)
            self.panel.hide()
            pause(20)
            self.host.winId()
            self.host.destroy()  # drops the native window; show() recreates a new one
            self.host.create()
            self.panel.show()
            pause(20)
        self.assertGreaterEqual(len(calls), 1)

    def test_attaches_again_after_every_show(self):
        # macOS drops a child window from its parent when the child is ordered out.
        calls = []
        with patch("ui.overlay_host.attach_child_window", lambda p, c: calls.append(c) or True):
            self.panel.show()
            pause(20)
            self.panel.hide()
            pause(20)
            self.panel.show()
            pause(20)
        self.assertEqual(calls, [self.host, self.host])

    def test_stays_on_top_overlays_stay_above_raised_overlays(self):
        top = Overlay()
        top.stays_on_top = True
        self.host.add_overlay(top)
        later = Overlay()  # created and added after: would cover the top overlay
        self.host.add_overlay(later)
        stack = self.host.children()
        self.assertGreater(stack.index(top), stack.index(later))
        top.show()
        self.panel.show()
        self.panel.raise_()
        stack = self.host.children()
        self.assertGreater(stack.index(top), stack.index(self.panel))


class _Tips(TooltipWidget):
    def tooltip_at(self, pos):
        return "Close" if pos.x() < 10 else ""


class _Parent(QWidget):
    def __init__(self):
        super().__init__()
        self.tips = 0

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            self.tips += 1
        return super().event(event)


class TooltipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def hover(self, widget, x):
        point = QPoint(x, 5)
        QApplication.sendEvent(widget, QHelpEvent(QEvent.Type.ToolTip, point, point))

    def test_hovering_shows_the_text_at_that_point(self):
        tips = _Tips()
        with patch("ui.overlays.base.QToolTip.showText") as show:
            self.hover(tips, 5)
        show.assert_called_once()
        self.assertEqual(show.call_args[0][1], "Close")

    def test_an_empty_spot_passes_the_tooltip_to_the_parent_only_when_flagged(self):
        for flagged, parent_tips in ((False, 0), (True, 1)):
            parent = _Parent()
            tips = _Tips(parent)
            tips.pass_empty_tooltip = flagged
            with patch("ui.overlays.base.QToolTip.hideText") as hide:
                self.hover(tips, 50)
            hide.assert_called_once()
            self.assertEqual(parent.tips, parent_tips)


class ConfigDirOverrideTests(unittest.TestCase):
    def test_env_override(self):
        from services.config_manager import ConfigManager

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"QITV_CONFIG_DIR": directory}),
        ):
            path = ConfigManager._get_config_path(ConfigManager.__new__(ConfigManager))
        self.assertEqual(path, os.path.join(directory, "config.json"))

    def test_unset_or_empty_override_is_ignored(self):
        from services.config_manager import ConfigManager

        for value in (None, ""):
            env = {} if value is None else {"QITV_CONFIG_DIR": value}
            with patch.dict(os.environ, env):
                if value is None:
                    os.environ.pop("QITV_CONFIG_DIR", None)
                path = ConfigManager._get_config_path(ConfigManager.__new__(ConfigManager))
            self.assertTrue(path.endswith("config.json"))
            self.assertNotEqual(os.path.dirname(path), "")

    def test_a_config_json_in_the_current_directory_stays_put(self):
        # Pre-1.0 QiTV kept config.json in the current directory, and later versions moved
        # one found there into the config directory: whatever file sat where QiTV started.
        from services.config_manager import ConfigManager

        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as directory:
            decoy = os.path.join(cwd, "config.json")
            with open(decoy, "w", encoding="utf-8") as f:
                f.write('{"favorites": ["Decoy"]}')
            config_path = os.path.join(directory, "config.json")
            old = os.getcwd()
            os.chdir(cwd)
            try:
                with (
                    patch.dict(os.environ),
                    patch.object(ConfigManager, "_get_config_path", return_value=config_path),
                ):
                    os.environ.pop("QITV_CONFIG_DIR", None)
                    manager = ConfigManager()
            finally:
                os.chdir(old)
            with open(decoy, encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"favorites": ["Decoy"]}')
            self.assertNotIn("Decoy", manager.favorites or [])


if __name__ == "__main__":
    unittest.main()
