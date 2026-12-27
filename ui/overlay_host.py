"""Translucent window glued over the video surface; parent of every overlay (spec §5.7)."""

import logging
import math
import os

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QRegion, QWindow
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from ui import x11_window
from ui.macos_window import animates_restore, attach_child_window
from ui.overlays.base import Overlay
from ui.pointer import PointerInput

logger = logging.getLogger(__name__)

_TRACKED = {
    QEvent.Type.Move,
    QEvent.Type.Resize,
    QEvent.Type.Show,
    QEvent.Type.Hide,
    QEvent.Type.WindowStateChange,
}
# macOS reports a restore once the window has flown out of the Dock (about half a second).
# Should that report never come, the overlays return after this long anyway.
RESTORE_REPORT_MS = 2000
SETTLE_CHECK_MS = 150  # after a window state change, visibility is checked once more
# X11: the window changes size with its state (fullscreen, maximized) in steps, and the host
# follows each. Its overlays show again once the window has been still for this long (_hold).
CHANGE_QUIET_MS = 150
_SIZE_STATES = Qt.WindowState.WindowFullScreen | Qt.WindowState.WindowMaximized
# The X11 overlay window, whatever the session: "managed" or "bypass" (_x11_managed_platform).
OVERLAY_WINDOW_ENV = "QITV_OVERLAY_WINDOW"
_IDLE_MASK = QRect(0, 0, 1, 1)  # a managed host with nothing to show: a mask is never empty


def _x11_pixels(rect: QRect, origin: QPoint, ratio: float) -> tuple[int, int, int, int]:
    """`rect`, in Qt's coordinates on a screen whose corner is `origin`, in the X server's
    pixels: Qt scales what is on a screen by `ratio` from that corner, which is the same in
    both, and rounds a half up."""

    def scaled(length: int) -> int:
        return math.floor(length * ratio + 0.5)

    return (
        origin.x() + scaled(rect.x() - origin.x()),
        origin.y() + scaled(rect.y() - origin.y()),
        scaled(rect.width()),
        scaled(rect.height()),
    )


def _x11_region(region: QRegion, ratio: float) -> QRegion:
    """`region` of a window, in Qt's coordinates from the window's corner, in the X server's
    pixels: every pixel it touches, so that parts side by side leave no gap between them."""
    if ratio == 1.0:
        return region
    scaled = QRegion()
    for rect in region:
        left, top = math.floor(rect.x() * ratio), math.floor(rect.y() * ratio)
        right = math.ceil((rect.x() + rect.width()) * ratio)
        bottom = math.ceil((rect.y() + rect.height()) * ratio)
        scaled = scaled.united(QRect(left, top, right - left, bottom - top))
    return scaled


def _embedded_platform() -> bool:
    """Wayland does not let top-level Tool windows position themselves over the player, and
    libVLC cannot embed a native video window over Qt widgets there anyway: host overlays as
    a child of the surface so they stay glued as the window moves."""
    return QGuiApplication.platformName().startswith("wayland")


def _x11_bypass_platform() -> bool:
    """On X11/XWayland, window managers such as KWin clamp managed Tool/Utility windows back
    inside the screen work area when the player is dragged partially off-screen or goes
    fullscreen (snapping overlays away and flickering on fullscreen transitions). Using an
    override-redirect window keeps exact pixel alignment everywhere; visibility follows the
    followed window's activation so overlays never float over other apps. (Not in a KDE
    Wayland session: _x11_managed_platform.)"""
    return QGuiApplication.platformName() == "xcb"


def _x11_managed_platform() -> bool:
    """Under XWayland in a KDE Wayland session the host is a window KWin manages.

    KWin stacks an override-redirect X11 window above every Wayland popup: over the menu a
    right-click on a panel item opens (which does not deactivate the player, so the host
    stayed), whose clicks the host then took. A managed window that is transient for the
    app's windows is kept just above the player in whatever layer that is (fullscreen, Keep
    on Top) and under all that is above the player: one window with it, also while another
    app is active.

    It is a splash by type: the managed type KWin neither clamps into the work area (why
    2.16.6 left the Tool window) nor resizes, animates or lists in its switcher. KWin places
    a splash itself as it shows it and leaves it there whatever the window asks: its place
    is asked of the window manager as such (OverlayHost._place), and nothing of it shows
    until it is over the video. It is transient for the group, not for the player's window:
    the task bar activates a window's child in its place, and a child that takes no focus is
    not activated at all.

    QITV_OVERLAY_WINDOW=managed or =bypass chooses, on any X11 desktop."""
    if QGuiApplication.platformName() != "xcb":
        return False
    choice = os.environ.get(OVERLAY_WINDOW_ENV, "").strip().lower()
    if choice in ("managed", "bypass"):
        return choice == "managed"
    session = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    wayland = session == "wayland" or (not session and bool(os.environ.get("WAYLAND_DISPLAY")))
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    kde = "KDE" in desktops or os.environ.get("KDE_FULL_SESSION", "").strip().lower() == "true"
    return wayland and kde


def _xwayland_input_shape_platform() -> bool:
    """Hyprland ignores an XWayland window's ShapeBounding region but honors ShapeInput.

    Qt's QWidget.setMask() sets only ShapeBounding on X11. Keeping the overlay host unshaped
    lets its transparent ARGB pixels show the video instead of stale pixels outside the mask;
    set_input_shape() clips only the clicks to the visible controls.
    """
    if QGuiApplication.platformName() != "xcb":
        return False
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    return "HYPRLAND" in desktops or bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip())


def _windows_platform() -> bool:
    """On Windows a click on a window that takes no focus leaves the active app as it was: with
    the address copied in another app, a click on a new provider's address field left the
    keys (Ctrl+V) with that app. The host activates the player on a press itself there."""
    return QGuiApplication.platformName() == "windows"


class OverlayHost(QWidget):
    clicked = Signal()
    doubleClicked = Signal()
    mouseMoved = Signal()
    wheelSteps = Signal(int, object)  # steps, Qt.KeyboardModifier
    backPressed = Signal()  # the mouse's Back and Forward buttons, over the video or overlays
    forwardPressed = Signal()
    contextRequested = Signal(QPoint)  # 2.9.3: a right-click that reaches the host itself

    def __init__(self, window: QWidget, surface: QWidget):
        self._embedded = _embedded_platform() and window is not surface
        self._managed = not self._embedded and _x11_managed_platform()
        self._bypass_wm = not self._embedded and not self._managed and _x11_bypass_platform()
        self._x11 = self._managed or self._bypass_wm
        self._input_only_shape = _xwayland_input_shape_platform()
        self._shape_region = QRegion()  # the input shape, in Qt's coordinates (_apply_shape)
        self._shape_on: tuple[int, float] | None = None  # the X11 window and scale it is set for
        # A press on the host while another app is active leaves the player inactive there.
        self._activates = self._managed or (not self._embedded and _windows_platform())
        if self._embedded:
            super().__init__(surface)
        else:
            flags = (
                (Qt.WindowType.SplashScreen if self._managed else Qt.WindowType.Tool)
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
                | Qt.WindowType.WindowDoesNotAcceptFocus
            )
            if self._bypass_wm:
                flags |= Qt.WindowType.X11BypassWindowManagerHint
            super().__init__(window, flags)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        # It never takes the focus: its buttons' tooltips show anyway.
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)
        self.setMouseTracking(True)
        self._window = window
        self._surface = surface
        self._overlays: list[QWidget] = []
        # 2.14: overlays lent to another page (lend_overlay), each with the one over it then
        self._lent: dict[QWidget, QWidget | None] = {}
        self._hole = QRect()  # the PiP (see set_hole)
        self._cover = False  # the hole is the multiview's grid (see set_hole)
        self._only: QWidget | None = None  # see show_only
        self._also: tuple[QWidget, ...] = ()  # the others that may show then (see show_only)
        # macOS: from a minimize until the platform reports the window restored, the window
        # counts as in the Dock here, whatever Qt's state says (see _update_visibility).
        self._in_dock = False
        self._platform: QWindow | None = None  # the window's QWindow: it gets the report
        self._handle: QWindow | None = None  # its own QWindow, for the presses (_watch_presses)
        # Managed: False from a show until the window manager has it over the video (_arrived)
        self._placed = True
        self._report_wait = QTimer(self)
        self._report_wait.setSingleShot(True)
        self._report_wait.setInterval(RESTORE_REPORT_MS)
        self._report_wait.timeout.connect(self._left_dock)
        self._settle_check = QTimer(self)
        self._settle_check.setSingleShot(True)
        self._settle_check.setInterval(SETTLE_CHECK_MS)
        self._settle_check.timeout.connect(self._settled)
        self._move_settle = QTimer(self)
        self._move_settle.setSingleShot(True)
        self._move_settle.setInterval(SETTLE_CHECK_MS)
        self._move_settle.timeout.connect(self._settled_geometry)
        # X11: True from a window state change that changes the window's size until the window
        # has been still for CHANGE_QUIET_MS: only the clear pixel shows (_hold).
        self._changing = False
        self._quiet = QTimer(self)
        self._quiet.setSingleShot(True)
        self._quiet.setInterval(CHANGE_QUIET_MS)
        self._quiet.timeout.connect(self._change_over)
        # macOS (Qt 6.11): showing a hidden Tool panel over a fullscreen Space can reset its
        # NSWindow back to its creation frame (e.g. Qt's initial 100×30 centred on the screen).
        # _syncing distinguishes our own setGeometry from platform drift; _resync snaps back on
        # async platform resize/move events (capped per target rect so a clamping WM never loops).
        self._syncing = False
        self._drift_target: QRect | None = None
        self._resync = QTimer(self)
        self._resync.setSingleShot(True)
        self._resync.setInterval(0)
        self._resync.timeout.connect(self._resync_geometry)
        self._pointer = PointerInput(self)
        self._pointer.clicked.connect(self.clicked)
        self._pointer.doubleClicked.connect(self.doubleClicked)
        self._pointer.wheelSteps.connect(self.wheelSteps)
        self._pointer.backPressed.connect(self.backPressed)
        self._pointer.forwardPressed.connect(self.forwardPressed)
        window.installEventFilter(self)
        surface.installEventFilter(self)
        if self._embedded:
            for sibling in surface.children():
                if isinstance(sibling, QWidget) and sibling is not self:
                    sibling.installEventFilter(self)
        self._watch_platform()

    def add_overlay(self, widget: QWidget) -> None:
        """Host an overlay above those added before it; one with `stays_on_top` (the toast)
        stays above the others.

        Raised here too: one built with the host as its parent already (the PiP label) would
        otherwise stay under every overlay added later, and the full-size transport took the
        clicks on its buttons. One added again (a card that joined as it was made, 2.14) is
        only raised and hidden again."""
        if widget not in self._overlays:
            self._overlays.append(widget)
            widget.installEventFilter(self)
            widget.destroyed.connect(lambda _=None, w=widget: self._forget(w))
        if widget.parentWidget() is not self:
            widget.setParent(self)
        widget.raise_()
        widget.hide()
        self._raise_on_top()

    def remove_overlay(self, widget: QWidget) -> None:
        self._forget(widget)
        if isValid(widget):
            widget.removeEventFilter(self)
        self.overlay_changed()

    def lend_overlay(self, widget: Overlay, parent: QWidget) -> None:
        """`widget` shows over `parent` for a while (2.14: Settings over the Library's page): no
        overlay of the host meanwhile (its visibility, the mask, show_only are not the host's),
        its place among them kept for `take_back_overlay`."""
        if widget not in self._overlays:
            return
        index = self._overlays.index(widget)
        above = self._overlays[index + 1] if index + 1 < len(self._overlays) else None
        self._lent[widget] = above
        self._forget(widget)
        widget.removeEventFilter(self)
        widget.move_to(parent)
        self.overlay_changed()

    def take_back_overlay(self, widget: Overlay) -> None:
        """A lent overlay is the host's again, in its place: under the one that was over it
        (when that is still an overlay), else on top."""
        if widget not in self._lent:
            return
        above = self._lent.pop(widget)
        widget.move_to(self)
        if above is not None and above in self._overlays:
            self._overlays.insert(self._overlays.index(above), widget)
            widget.stackUnder(above)
        else:
            self._overlays.append(widget)
            widget.raise_()
            self._raise_on_top()
        widget.installEventFilter(self)
        if not widget.isHidden() and self._not_shown_now(widget):
            widget.hide()
        self.overlay_changed()

    def _forget(self, widget) -> None:
        if widget in self._overlays:
            self._overlays.remove(widget)

    def _raise_on_top(self) -> None:
        for widget in self._overlays:
            if isValid(widget) and getattr(widget, "stays_on_top", False):
                widget.raise_()

    def overlay_changed(self) -> None:
        self._update_mask()
        self._update_visibility()

    def show_only(self, widget: QWidget | None, also: tuple[QWidget, ...] = ()) -> None:
        """Hide every overlay but `widget`, and keep them hidden whenever they ask to show
        (the corner player: only its controls over the small video). None: all as before.
        What was hidden stays hidden; each overlay shows again when it is next wanted.
        `also`: overlays under `widget` that stay as they are and may show meanwhile (the
        corner player's song: its audio screen, small)."""
        self._only = widget
        self._also = tuple(also) if widget is not None else ()
        if widget is not None:
            for overlay in self._overlays:
                if overlay is not widget and overlay not in self._also and isValid(overlay):
                    overlay.hide()

    def visible_overlays(self) -> list[QWidget]:
        return [w for w in self._overlays if isValid(w) and w.isVisibleTo(self)]

    def set_hole(self, rect: QRect, *, cover: bool = False) -> None:
        """Where the picture-in-picture surface is (host coordinates; empty: nowhere).

        Clicks there reach the small picture below, except where an overlay claims them:
        an overlay's `hole_claims()` (a transport's buttons), else its whole mask (a panel, the
        PiP label's pill); an overlay transparent for the mouse (the banner) claims nothing.
        `cover`: the hole is the whole picture (the multiview's tiles), and the overlays
        transparent for the mouse (the banner, the toast) still show over it, taking its
        clicks there (on to the host).
        """
        if rect != self._hole or cover != self._cover:
            self._hole = QRect(rect)
            self._cover = cover
            self._update_mask()

    def followed(self) -> QWidget:
        """The window the overlays show over now (`follow_window`)."""
        return self._window

    def follow_window(self, window: QWidget) -> None:
        """The overlays show over `window` from now on: the TV window, or the macOS mini
        player's small window while it holds the player page they are glued to
        (ui/mini_player.py). It is the window whose moves, state and visibility they follow,
        and on macOS the one they are attached to as a child window (on the next show: ordered
        out from the old one now)."""
        if window is self._window or not isValid(window):
            return
        if isValid(self._window):
            self._window.removeEventFilter(self)
        if self._platform is not None and isValid(self._platform):
            self._platform.removeEventFilter(self)
        self._platform = None
        self._window = window
        window.installEventFilter(self)
        self._watch_platform()
        self._report_wait.stop()
        self._resync.stop()
        self._drift_target = None
        self._in_dock = False
        if self.isVisible() and not self._embedded:
            self.hide()  # macOS drops it from its old parent window; shown again on the new one
        self._update_visibility()

    def _surface_rect(self) -> QRect:
        if self._embedded:
            return QRect(QPoint(0, 0), self._surface.size())
        return QRect(self._surface.mapToGlobal(QPoint(0, 0)), self._surface.size())

    def sync_geometry(self) -> None:
        self._resync.stop()
        rect = self._surface_rect()
        if not self._embedded:
            win_handle = self._window.windowHandle()
            host_handle = self.windowHandle()
            if (
                win_handle is not None
                and host_handle is not None
                and win_handle.screen() is not None
                and host_handle.screen() is not win_handle.screen()
            ):
                host_handle.setScreen(win_handle.screen())
        resized = rect.size() != self.size()
        asked = False
        if rect != self.geometry():
            self._syncing = True
            try:
                asked = self._place(rect)
            finally:
                self._syncing = False
        if self.geometry() == rect:
            self._drift_target = None
        self._update_mask(repaint=resized and not asked)  # asked: painted once it is there

    def _place(self, rect: QRect) -> bool:
        """Put the host at `rect`. True if the window manager was asked to: the host is there
        once that has moved it (resizeEvent, moveEvent).

        Managed and on screen, its place is asked of the window manager as such
        (x11_window.move_resize). KWin answers the request Qt's setGeometry sends for a
        splash window with the place the window has, and Qt takes that answer for a new
        place: 2.17.1's host stayed where KWin had put it as it showed it, its overlays laid
        out for the video's size, then for its own, at every change (the owner: "ui is
        detached and flickers")."""
        if self._managed and self.isVisible():
            handle = self._window.windowHandle()
            screen = handle.screen() if handle is not None else None
            if screen is None:
                screen = self.screen()
            pixels = _x11_pixels(rect, screen.geometry().topLeft(), screen.devicePixelRatio())
            if x11_window.move_resize(self, *pixels):
                return True
        self.setGeometry(rect)
        return False

    def _shown_region(self) -> QRegion:
        """What the visible overlays cover, less the hole wherever no overlay claims it."""
        region, claims = QRegion(), QRegion()
        for widget in self.visible_overlays():
            part = (
                widget.mask_region()
                if hasattr(widget, "mask_region")
                else QRegion(widget.geometry())
            )
            region = region.united(part)
            if self._hole.isEmpty():
                continue
            if hasattr(widget, "hole_claims"):
                claims = claims.united(widget.hole_claims())
            elif self._cover or not widget.testAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            ):
                claims = claims.united(part)
        if not self._hole.isEmpty():
            region = region.subtracted(QRegion(self._hole).subtracted(claims))
        return region

    def _current_shape(self) -> QRegion:
        """The mask, or the input shape in its place; empty when none is set."""
        if not self._input_only_shape:
            return self.mask()
        if self._shape_on is not None and self._shape_on != self._shape_target():
            # Qt gives a mask to the window again when it makes a new one or its screen's scale
            # changes; it knows nothing of the input shape.
            return QRegion()
        return self._shape_region

    def _shape_target(self) -> tuple[int, float]:
        return int(self.winId()), self.devicePixelRatioF()

    def _apply_shape(self, region: QRegion) -> None:
        if self._input_only_shape:
            target = self._shape_target()
            if x11_window.set_input_shape(self, _x11_region(region, target[1])):
                self._shape_region, self._shape_on = region, target
                return
            self._input_only_shape = False
            logger.debug("X11 input-only shape unavailable; falling back to the window mask")
        self.setMask(region)

    def _update_mask(self, repaint: bool = False) -> None:
        # Nothing of it shows before it is over the video (_show_over_video, _hold).
        region = self._shown_region() if self._placed and not self._changing else QRegion()
        # Qt repaints nothing when a window's mask changes (only a child widget's): what an
        # overlay that hid painted would stay in the window's buffers outside the mask, and
        # show again wherever the mask grows next (2.9: the download question came back over
        # the film for a moment at each hover). What leaves the mask is cleared while it still
        # shows; once it changed, all it shows is painted at once, in the same frame as the
        # mask (2.9: painted later, the owner saw a caption, then stretched leftovers of older
        # ones and flicker, after a window size change most), and after a resize all of it.
        # 2.9.3: the last overlay to hide is cleared too (the owner: as a caption went at a
        # silence, the controls showed "for a snap second", and old captions now and then):
        # before, nothing was, and a cleared mask then showed the window's whole buffers for a
        # frame before it hid, with every older overlay still in them. With nothing to show,
        # the mask stays as it was, all of it cleared, and the window hides.
        current_shape = self._current_shape()
        old = current_shape if not current_shape.isEmpty() else QRegion(self.rect())
        leaving = old.subtracted(region)
        if not leaving.isEmpty() and self.isVisible():
            self.repaint(leaving)
        if region.isEmpty():
            if not (self._managed or self._changing):
                return
            region = QRegion(_IDLE_MASK)  # it stays on screen: a pixel, with nothing painted
        changed = region != current_shape
        if changed:
            self._apply_shape(region)
        if (changed or repaint) and self.isVisible():
            self.repaint(region)

    def _window_shown(self) -> bool:
        if not (
            isValid(self._window) and self._window.isVisible() and not self._window.isMinimized()
        ):
            return False
        if self._managed:
            # Away while a dialog of the app is up (a file dialog): see _managed_event.
            return QApplication.activeModalWidget() is None
        if self._bypass_wm:
            # Never float an override-redirect host above a modal QFileDialog or native QMenu.
            if (
                QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None
            ):
                return False
            stays_on_top = getattr(self._window, "stays_on_top", None)
            pinned = (
                bool(stays_on_top())
                if callable(stays_on_top)
                else bool(self._window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            )
            if not self._window.isActiveWindow() and not pinned:
                return False
        return True

    def _surface_shown(self) -> bool:
        """The video is on screen: not on another page of the window (the Library)."""
        return isValid(self._surface) and self._surface.isVisible()

    def _watch_platform(self) -> None:
        """Filter the window's QWindow (created on show): only it gets the platform's report
        of a restore that Qt asked for, the widget's state having changed already."""
        handle = self._window.windowHandle()
        if handle is not None and handle is not self._platform:
            handle.installEventFilter(self)
            self._platform = handle

    def _settled_geometry(self) -> None:
        """Re-check geometry once an X11/XWayland WM settles after map or drag, without ever
        re-showing a host that was hidden meanwhile."""
        if (
            isValid(self)
            and isValid(self._window)
            and isValid(self._surface)
            and self.isVisible()
            and self._window_shown()
            and self._surface_shown()
        ):
            if self._managed and self.isMinimized():
                # KWin minimizes it with the player. Qt hears of that once the host has hidden
                # with the player, and would show it minimized from then on.
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            target = self._surface_rect()
            if self._drift_target is None or target != self._drift_target:
                self.sync_geometry()
            self._arrived()  # a window manager that left it where it showed, or never answers

    def _arrived(self) -> None:
        """Managed: the host is over the video, and shows its overlays from now on."""
        if not self._placed:
            self._placed = True
            self._update_mask(repaint=True)

    def _changes_size(self, event) -> bool:
        """The window state change `event` reports is one the window changes size with."""
        old_state = getattr(event, "oldState", None)
        if old_state is None:
            return False
        return bool((old_state() ^ self._window.windowState()) & _SIZE_STATES)

    def _note_change(self, obj, event) -> None:
        """X11: a tracked event of the window or the video is the start of a change of the
        window's size with its state (_hold), or a further step of one."""
        kind = event.type()
        if (
            self._x11
            and obj is self._window
            and kind == QEvent.Type.WindowStateChange
            and self._changes_size(event)
        ):
            self._hold()
        elif self._changing and kind in (QEvent.Type.Move, QEvent.Type.Resize):
            self._quiet.start()

    def _hold(self) -> None:
        """X11: the window goes fullscreen or leaves it (or is maximized, or restored).

        That comes in steps: the state, the menu bar, the window manager's resize and move.
        The host follows each, and its overlays lay over the new window where the old one had
        them, then stretched over it half painted (the owner, of 2.17.2: "a small flicker
        when going to fullscreen"; the override-redirect window does the same). Only the
        clear pixel shows until the window has been still for CHANGE_QUIET_MS."""
        self._changing = True
        self._quiet.start()
        if self.isVisible():
            self._update_mask()

    def _change_over(self) -> None:
        """The window is still: the overlays show again, over the video."""
        if not self._changing:
            return
        self._changing = False
        if not (isValid(self._window) and isValid(self._surface) and self.isVisible()):
            return  # hidden meanwhile: the next show lays the mask out
        target = self._surface_rect()
        if self._managed and self.geometry() != target:
            # The window manager has not brought it there: asked once more, and nothing shows
            # until it is (_check_drift), or after a while all the same (_settled_geometry).
            self._placed = False
            self._drift_target = None
            self.sync_geometry()
            self._move_settle.start()
            return
        if self.geometry() != target:
            self.sync_geometry()
        self._update_mask(repaint=True)

    def _unlist(self) -> None:
        """Managed, before each show: the host is no child of the player's window to the
        window manager (Qt names the app's group instead: see _x11_managed_platform), and asks
        to be in no window list."""
        self.winId()  # its X11 window, if it had none yet
        handle = self.windowHandle()
        if handle is None:
            return
        if handle.transientParent() is not None:
            handle.setTransientParent(None)  # type: ignore[arg-type]  # Qt's "none"
        x11_window.skip_window_lists(self)

    def _watch_presses(self) -> None:
        """Filter the host's own QWindow, on each show (Qt may have made a new one). Every press
        comes through it: an overlay never hears of one on a list inside it, nor of one it lets
        through."""
        handle = self.windowHandle()
        if handle is not None and handle is not self._handle:
            handle.installEventFilter(self)
            self._handle = handle

    def _settled(self) -> None:
        if isValid(self) and isValid(self._window) and isValid(self._surface):
            if self.isVisible():
                target = self._surface_rect()
                if self._drift_target is None or target != self._drift_target:
                    self.sync_geometry()
            self._update_visibility()

    def _left_dock(self) -> None:
        self._report_wait.stop()
        if self._in_dock:
            self._in_dock = False
            self._update_visibility()

    def _update_visibility(self, *, synced: bool = False) -> None:
        # Managed, it stays on screen with nothing to show (_IDLE_MASK): each time it shows,
        # KWin places it anew (over the middle of the player) before it can be moved back.
        wanted = (
            (self._managed or bool(self.visible_overlays()))
            and self._window_shown()
            and self._surface_shown()
        )
        # Qt says restored, macOS has not: it reports a restore once the window has landed,
        # but Qt reports one it asked for (showNormal()) at once. Shown now, the overlays sat
        # in their final place while the window still flew out of the Dock.
        waiting = wanted and self._in_dock
        if not waiting:
            self._report_wait.stop()
        elif not self._report_wait.isActive():
            self._report_wait.start()
        if wanted and not waiting:
            if not synced and not (self._x11 and self.isVisible() and self._resync.isActive()):
                self.sync_geometry()
            if not self.isVisible():
                self._show_over_video()
        elif self.isVisible():
            self._resync.stop()
            self._move_settle.stop()
            self.hide()

    def _show_over_video(self) -> None:
        """Show the host, hidden until now, where sync_geometry has put it."""
        if self._managed:
            self._unlist()
            # KWin places it as it shows it (in the middle of the screen, or of the player's
            # frame), and the overlays would show there for a moment: only the clear pixel
            # shows until the host is over the video (_arrived).
            self._placed = False
            self._update_mask()
        self.show()
        if self._activates:
            self._watch_presses()
        if self._embedded:
            self.raise_()
            return
        # macOS (Qt 6.11): showing a hidden Tool panel over a fullscreen Space can
        # synchronously shrink/move its NSWindow back to its creation frame (100×30 centred
        # on the screen). Snap back before attaching and before painting.
        if self.geometry() != self._surface_rect():
            self.sync_geometry()
        if self._managed:
            # No raise: KWin keeps it over the player, and a raise an application asks for
            # can end as a window that demands attention. KWin places it as it maps it:
            # re-check once that has settled.
            self._move_settle.start()
        elif not attach_child_window(self._window, self):
            # On every show: macOS drops a child window from its parent when the child is
            # ordered out. A child is ordered above its parent: no raise there, since on
            # macOS raise_() activates QiTV, and an overlay shown over the inactive window
            # (a wheel zap's banner) must not take the focus from another app.
            self.raise_()
            # X11/XWayland window managers (e.g. KWin) can apply initial placement
            # asynchronously right after map: re-check once the WM has settled.
            self._move_settle.start()
        if self.geometry() != self._surface_rect():
            self.sync_geometry()

    def _managed_event(self, obj, kind) -> bool:
        """Managed: the player's window blocked or freed by a dialog of the app. True if the
        event was of that object and those kinds."""
        if obj is not self._window:
            return False
        if kind == QEvent.Type.WindowBlocked:
            # A dialog of the app opens (Qt tells the window before the dialog's own window
            # shows): the host leaves first. On screen together, KWin ties the host to the
            # dialog and no longer to the player, and a caption would lie over the dialog.
            self._update_visibility()
            return True
        if kind == QEvent.Type.WindowUnblocked:
            self._settle_check.start()  # back once the dialog's window has gone
            return True
        return False

    def eventFilter(self, obj, event):
        if not (isValid(self) and isValid(self._window) and isValid(self._surface)):
            return False
        kind = event.type()
        if obj is self._handle:
            # KWin and Windows give a click on a window that takes no focus to nobody, so a
            # press on an overlay while another app is active left the player inactive.
            if kind == QEvent.Type.MouseButtonPress and not self._window.isActiveWindow():
                self._window.activateWindow()
        elif self._managed and self._managed_event(obj, kind):
            pass
        elif obj is self._platform and kind == QEvent.Type.WindowStateChange:
            # The platform's report (spontaneous): the window has left the Dock.
            if event.spontaneous() and not (obj.windowStates() & Qt.WindowState.WindowMinimized):
                self._left_dock()
        elif (
            self._bypass_wm
            and obj is self._window
            and kind in (QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate)
        ):
            self._update_visibility()
        elif obj in (self._window, self._surface) and kind in _TRACKED:
            if obj is self._window:
                self._watch_platform()
                if self._window.isMinimized() and animates_restore():
                    self._in_dock = True
            # Hidden too while the player shows (2.9: the channel list opened as a small
            # square, a caption tiny, once the window had changed size with no overlay up: an
            # overlay lays itself out against the host as it opens, before the host shows).
            self._drift_target = None
            self._note_change(obj, event)
            synced = False
            if (
                self._x11
                and self.isVisible()
                and (
                    (obj is self._window and kind == QEvent.Type.WindowStateChange)
                    or self._resync.isActive()
                )
            ):
                # Coalesce WindowStateChange with the menu bar hide/show and WM resize on X11
                # so fullscreen transitions do not repaint at intermediate sizes.
                self._resync.start()
            elif self.isVisible() or (self._window_shown() and self._surface_shown()):
                self.sync_geometry()
                synced = True
            self._update_visibility(synced=synced)
            if (
                not self._embedded
                and obj is self._window
                and kind in (QEvent.Type.WindowStateChange, QEvent.Type.Show)
            ):
                # X11 window managers can report a restore before the window's state settles:
                # look once more when the events are through (the Linux smoke's restore check).
                self._settle_check.start()
            elif not self._embedded and obj is self._window and kind == QEvent.Type.Move:
                # X11/XWayland window managers (e.g. KWin) can finish placing a Tool window
                # asynchronously after a drag: re-check geometry only if still visible.
                if self.isVisible():
                    self._move_settle.start()
        elif self._embedded and obj is self._surface and kind == QEvent.Type.ChildAdded:
            child = getattr(event, "child", lambda: None)()
            if isinstance(child, QWidget) and child is not self:
                child.installEventFilter(self)
            if self.isVisible():
                self.raise_()
        elif (
            self._embedded
            and isinstance(obj, QWidget)
            and obj is not self
            and obj.parentWidget() is self._surface
            and kind == QEvent.Type.ZOrderChange
        ):
            if self.isVisible():
                self.raise_()
        elif obj in self._overlays and kind == QEvent.Type.Show and self._not_shown_now(obj):
            obj.hide()
        elif obj in self._overlays and kind in (QEvent.Type.Resize, QEvent.Type.Move):
            if not self._syncing:
                self._update_mask()
        elif (
            obj in self._overlays
            and kind == QEvent.Type.ZOrderChange
            and not getattr(obj, "stays_on_top", False)
        ):
            self._raise_on_top()  # an overlay raised itself over the toast
        return False

    def _not_shown_now(self, widget: QWidget) -> bool:
        return self._only is not None and widget is not self._only and widget not in self._also

    def hideEvent(self, event) -> None:
        self._resync.stop()
        self._move_settle.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._check_drift()
        if self._managed and not self._syncing:
            self._update_mask(repaint=True)  # the window manager's doing (_place): all of it

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._check_drift()

    def _check_drift(self) -> None:
        """Snap back if the platform resized or moved the host away from the video surface."""
        if (
            self._syncing
            or not self.isVisible()
            or not (isValid(self._window) and isValid(self._surface))
            or not (self._window_shown() and self._surface_shown())
        ):
            return
        target = self._surface_rect()
        if self.geometry() == target:
            self._drift_target = None
            self._arrived()
            return
        if target == self._drift_target:
            return  # already tried to restore this exact rect (e.g. WM clamped it)
        self._drift_target = QRect(target)
        if not self._resync.isActive():
            self._resync.start()

    def _resync_geometry(self) -> None:
        if (
            isValid(self)
            and isValid(self._window)
            and isValid(self._surface)
            and self.isVisible()
            and self._window_shown()
            and self._surface_shown()
        ):
            self.sync_geometry()

    # Clicks that reach the host itself (on transparent parts of overlays that let them through,
    # and the Back/Forward buttons, which the overlays pass on).
    def mousePressEvent(self, event):
        self._pointer.press(event.button())
        if event.button() == Qt.MouseButton.RightButton:  # 2.9.3: what plays, its menu
            self.contextRequested.emit(event.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, event):
        self._pointer.double_click(event.button())

    def mouseMoveEvent(self, event):
        self.mouseMoved.emit()

    def wheelEvent(self, event):
        self._pointer.wheel_event(event)
        event.accept()
