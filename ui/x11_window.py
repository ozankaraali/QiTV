"""In-place X11 window hints on Linux (`xcb` / XWayland).

`QWidget.setWindowFlags()` destroys and recreates the top-level X11 window on `xcb`, which
causes the X server to recursively destroy child `VideoSurface` XIDs while Qt's cached
`winId()` stays stale and libVLC's video output detaches into a standalone VLC window.

Updating `_MOTIF_WM_HINTS` (frameless borderless toggle) and `_NET_WM_STATE_ABOVE` (Keep on
Top) directly on the existing X11 window via libX11 keeps every XID and libVLC video output
intact with zero interruption on KDE KWin, GNOME Mutter, Openbox, and other EWMH WMs.
"""

from __future__ import annotations

import ctypes
import logging
from typing import Any, Optional

from PySide6.QtGui import QGuiApplication, QRegion
from PySide6.QtWidgets import QWidget

logger = logging.getLogger(__name__)

_PROP_MODE_REPLACE = 0
_MWM_HINTS_DECORATIONS = 1 << 1
_MWM_DECOR_ALL = 1
_CLIENT_MESSAGE = 33
_NET_WM_STATE_REMOVE = 0
_NET_WM_STATE_ADD = 1
_SOURCE_APPLICATION = 1
_ROOT_EVENT_MASK = (1 << 20) | (1 << 19)  # SubstructureRedirectMask | SubstructureNotifyMask
_XA_ATOM = 4  # the predefined atom ATOM: the type of a list of atoms
# _NET_MOVERESIZE_WINDOW's first value: the gravity (static: the place is the window's own),
# which of x, y, width and height are given (bits 8 to 11: all), and who asks (bit 12).
_STATIC_GRAVITY = 10
_MOVERESIZE_ALL = 0xF << 8
_MOVERESIZE_FROM_APPLICATION = 1 << 12
_LIST_STATES = (
    b"_NET_WM_STATE_SKIP_TASKBAR",
    b"_NET_WM_STATE_SKIP_PAGER",
    b"_KDE_NET_WM_STATE_SKIP_SWITCHER",
)
# X11/extensions/shapeconst.h. (1 is ShapeClip: what may be painted, not what takes clicks.)
_SHAPE_BOUNDING = 0
_SHAPE_INPUT = 2
_SHAPE_SET = 0
_SHAPE_UNSORTED = 0


class _XClientMessageData(ctypes.Union):
    _fields_ = [("l", ctypes.c_long * 5)]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", _XClientMessageData),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("xclient", _XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


class _XRectangle(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
    ]


_X11: Any = None
_X11_TRIED = False
_XEXT: Any = None
_XEXT_TRIED = False


def _load_x11() -> Any:
    """Load libX11.so.6 once with explicit 64-bit-safe ctypes signatures, or None."""
    global _X11, _X11_TRIED
    if _X11_TRIED:
        return _X11
    _X11_TRIED = True
    try:
        lib = ctypes.CDLL("libX11.so.6")
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XCloseDisplay.restype = ctypes.c_int
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XInternAtom.restype = ctypes.c_ulong
        lib.XChangeProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.XChangeProperty.restype = ctypes.c_int
        lib.XSendEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        lib.XSendEvent.restype = ctypes.c_int
        lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XSync.restype = ctypes.c_int
        _X11 = lib
    except OSError, AttributeError:
        _X11 = None
    return _X11


def _load_xext() -> Any:
    """Load libXext.so.6 once for the XShape calls, or None."""
    global _XEXT, _XEXT_TRIED
    if _XEXT_TRIED:
        return _XEXT
    _XEXT_TRIED = True
    try:
        lib = ctypes.CDLL("libXext.so.6")
        lib.XShapeCombineMask.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.c_int,
        ]
        lib.XShapeCombineMask.restype = None
        lib.XShapeCombineRectangles.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(_XRectangle),
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.XShapeCombineRectangles.restype = None
        _XEXT = lib
    except OSError, AttributeError:
        _XEXT = None
    return _XEXT


def is_xcb() -> bool:
    return QGuiApplication.platformName() == "xcb"


def set_window_hints(
    widget: QWidget,
    *,
    frameless: Optional[bool] = None,
    on_top: Optional[bool] = None,
) -> bool:
    """Update `_MOTIF_WM_HINTS` and/or `_NET_WM_STATE_ABOVE` live on an X11 window.

    Returns True if applied in place (no `setWindowFlags` teardown needed), False otherwise.
    """
    if not is_xcb() or not widget.isVisible():
        return False
    win_id = int(widget.winId())
    if win_id <= 0:
        return False
    x11 = _load_x11()
    if x11 is None:
        return False
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        if frameless is not None:
            atom_motif = x11.XInternAtom(dpy, b"_MOTIF_WM_HINTS", 0)
            if not atom_motif:
                return False
            # Xlib format=32 always expects an array of C unsigned longs (8 bytes on x86_64).
            hints = (ctypes.c_ulong * 5)(
                _MWM_HINTS_DECORATIONS,
                0,
                0 if frameless else _MWM_DECOR_ALL,
                0,
                0,
            )
            x11.XChangeProperty(
                dpy,
                win_id,
                atom_motif,
                atom_motif,
                32,
                _PROP_MODE_REPLACE,
                ctypes.byref(hints),
                5,
            )
        if on_top is not None:
            atom_state = x11.XInternAtom(dpy, b"_NET_WM_STATE", 0)
            atom_above = x11.XInternAtom(dpy, b"_NET_WM_STATE_ABOVE", 0)
            if not atom_state or not atom_above:
                return False
            root = x11.XDefaultRootWindow(dpy)
            ev = _XEvent()
            ev.xclient.type = _CLIENT_MESSAGE
            ev.xclient.send_event = 1
            ev.xclient.display = dpy
            ev.xclient.window = win_id
            ev.xclient.message_type = atom_state
            ev.xclient.format = 32
            ev.xclient.data.l[0] = _NET_WM_STATE_ADD if on_top else _NET_WM_STATE_REMOVE
            ev.xclient.data.l[1] = atom_above
            ev.xclient.data.l[2] = 0
            ev.xclient.data.l[3] = _SOURCE_APPLICATION
            ev.xclient.data.l[4] = 0
            x11.XSendEvent(dpy, root, 0, _ROOT_EVENT_MASK, ctypes.byref(ev))
        x11.XSync(dpy, 0)
        return True
    except Exception as e:
        logger.debug("In-place X11 window hints failed: %s", type(e).__name__)
        return False
    finally:
        x11.XCloseDisplay(dpy)


def skip_window_lists(widget: QWidget) -> bool:
    """`widget`'s X11 window, before it is mapped, asks to be left out of the task bar, the
    pager and the window switcher (ui/overlay_host.py: the overlay window a window manager
    manages). `_NET_WM_STATE` is read as the window is mapped and removed as it is withdrawn,
    so this is for every show; Qt keeps what is there as it adds its own states.

    True if the states were set; a window on screen is left alone (its states are the window
    manager's to change then).
    """
    if not is_xcb() or widget.isVisible():
        return False
    win_id = int(widget.winId())
    if win_id <= 0:
        return False
    x11 = _load_x11()
    if x11 is None:
        return False
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        atom_state = x11.XInternAtom(dpy, b"_NET_WM_STATE", 0)
        states = [x11.XInternAtom(dpy, name, 0) for name in _LIST_STATES]
        if not atom_state or not all(states):
            return False
        data = (ctypes.c_ulong * len(states))(*states)
        x11.XChangeProperty(
            dpy,
            win_id,
            atom_state,
            _XA_ATOM,
            32,
            _PROP_MODE_REPLACE,
            ctypes.byref(data),
            len(states),
        )
        x11.XSync(dpy, 0)
        return True
    except Exception as e:
        logger.debug("X11 window list states failed: %s", type(e).__name__)
        return False
    finally:
        x11.XCloseDisplay(dpy)


def move_resize(widget: QWidget, x: int, y: int, width: int, height: int) -> bool:
    """Ask the window manager to put `widget`'s X11 window at (`x`, `y`), `width` by `height`
    (the X server's pixels, the place of the window itself), with `_NET_MOVERESIZE_WINDOW`.

    For the overlay window a window manager manages (ui/overlay_host.py): KWin answers a
    splash window's own request (ConfigureWindow, which is what Qt's setGeometry sends) with
    the place the window has, and moves it for this message, past a screen's edge too.

    True if the message was sent: the window is where it was until the window manager has
    moved it.
    """
    if not is_xcb():
        return False
    win_id = int(widget.winId())
    if win_id <= 0:
        return False
    x11 = _load_x11()
    if x11 is None:
        return False
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        atom = x11.XInternAtom(dpy, b"_NET_MOVERESIZE_WINDOW", 0)
        if not atom:
            return False
        ev = _XEvent()
        ev.xclient.type = _CLIENT_MESSAGE
        ev.xclient.send_event = 1
        ev.xclient.display = dpy
        ev.xclient.window = win_id
        ev.xclient.message_type = atom
        ev.xclient.format = 32
        ev.xclient.data.l[0] = _STATIC_GRAVITY | _MOVERESIZE_ALL | _MOVERESIZE_FROM_APPLICATION
        ev.xclient.data.l[1] = x
        ev.xclient.data.l[2] = y
        ev.xclient.data.l[3] = width
        ev.xclient.data.l[4] = height
        x11.XSendEvent(dpy, x11.XDefaultRootWindow(dpy), 0, _ROOT_EVENT_MASK, ctypes.byref(ev))
        x11.XSync(dpy, 0)
        return True
    except Exception as e:
        logger.debug("X11 move and resize failed: %s", type(e).__name__)
        return False
    finally:
        x11.XCloseDisplay(dpy)


def set_input_shape(widget: QWidget, region: QRegion) -> bool:
    """Set only `widget`'s X11 input shape to `region` (the X server's pixels, from the window's
    corner), leaving its bounding shape unset.

    Hyprland composites an XWayland window's whole ARGB buffer and ignores its ShapeBounding
    region, while honoring ShapeInput. The overlay host therefore stays unshaped (its transparent
    pixels show the video) and only its clicks are clipped to the visible controls.
    """
    if not is_xcb():
        return False
    win_id = int(widget.winId())
    if win_id <= 0:
        return False
    x11 = _load_x11()
    xext = _load_xext()
    if x11 is None or xext is None:
        return False
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        parts = list(region)
        rects = (_XRectangle * max(len(parts), 1))()
        for i, rect in enumerate(parts):
            rects[i] = _XRectangle(rect.x(), rect.y(), rect.width(), rect.height())
        xext.XShapeCombineMask(dpy, win_id, _SHAPE_BOUNDING, 0, 0, 0, _SHAPE_SET)
        xext.XShapeCombineRectangles(
            dpy,
            win_id,
            _SHAPE_INPUT,
            0,
            0,
            rects if parts else None,
            len(parts),
            _SHAPE_SET,
            _SHAPE_UNSORTED,
        )
        x11.XSync(dpy, 0)
        return True
    except Exception as e:
        logger.debug("X11 input shape failed: %s", type(e).__name__)
        return False
    finally:
        x11.XCloseDisplay(dpy)
