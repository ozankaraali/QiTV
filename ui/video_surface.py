"""Native child widget libVLC draws into; reports mouse input to the shell.

It paints nothing itself: its parent paints the black behind the video (the TV window's player
page). macOS never repaints under an opaque native view, so an opaque surface would keep
showing whatever the window drew there last (the Library page) until libVLC draws. On Linux
it paints black: there the page behind it is the dark theme's grey.
"""

import sys

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

from ui.pointer import PointerInput


class VideoSurface(QWidget):
    clicked = Signal()
    doubleClicked = Signal()
    mouseMoved = Signal()
    wheelSteps = Signal(int, object)  # steps, Qt.KeyboardModifier
    backPressed = Signal()  # the mouse's Back and Forward buttons
    forwardPressed = Signal()
    contextRequested = Signal(QPoint)  # 2.9.3: a right-click (global position): its menu

    def __init__(self, parent=None):
        super().__init__(parent)
        # Wayland has no native libVLC window handle; setting WA_NativeWindow there creates a
        # wl_subsurface stacked above the non-native embedded OverlayHost (covering all overlays).
        if not QGuiApplication.platformName().startswith("wayland"):
            self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
            self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        if sys.platform.startswith("linux"):
            # Black where libVLC has drawn nothing: the dark theme's style sheet paints the
            # page behind it grey, whatever its palette. A subclass of QWidget paints a style
            # sheet's background only with WA_StyledBackground: without it (2.16.5 to 2.17.2)
            # the video area was grey with nothing playing, and blinked grey at each change of
            # the window's size until libVLC had drawn again (a fullscreen switch).
            self.setStyleSheet("background-color: #000000;")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setMouseTracking(True)
        self._pointer = PointerInput(self)
        self._pointer.clicked.connect(self.clicked)
        self._pointer.doubleClicked.connect(self.doubleClicked)
        self._pointer.wheelSteps.connect(self.wheelSteps)
        self._pointer.backPressed.connect(self.backPressed)
        self._pointer.forwardPressed.connect(self.forwardPressed)

    def native_handle(self) -> int:
        return int(self.winId())

    def recreate_native(self) -> int:
        """Force Qt to allocate a fresh native child window handle after an ancestor
        `setWindowFlags()` destroyed its X11 parent (prevents returning a stale dead XID)."""
        handle = self.windowHandle()
        if handle is not None:
            handle.destroy()
        return int(self.winId())

    def mousePressEvent(self, event):
        self._pointer.press(event.button())
        if event.button() == Qt.MouseButton.RightButton:
            self.contextRequested.emit(event.globalPosition().toPoint())
            # The menu's press, kept here as the overlay host keeps it: passed on to the page
            # under, the menu just opened took it for a click elsewhere and closed (issue 53).
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._pointer.double_click(event.button())

    def mouseMoveEvent(self, event):
        self.mouseMoved.emit()
        super().mouseMoveEvent(event)

    def wheelEvent(self, event):
        self._pointer.wheel_event(event)
        event.accept()
