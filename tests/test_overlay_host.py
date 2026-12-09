import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QContextMenuEvent, QHelpEvent, QRegion, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QStackedWidget, QVBoxLayout, QWidget
from shiboken6 import isValid
from timer_fixtures import elapse, pause, wait_until

from ui.overlay_host import RESTORE_REPORT_MS, OverlayHost
from ui.overlays import popup_menu
from ui.overlays.base import Overlay, TooltipWidget
from ui.overlays.captions import CaptionsOverlay
from ui.overlays.popup_menu import Menu
from ui.video_surface import VideoSurface


def surface_rect(surface):
    return QRect(surface.mapToGlobal(QPoint(0, 0)), surface.size())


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
