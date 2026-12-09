# QiTV 2.16.7

QiTV 2.16.7 fixes Linux X11/XWayland Mini Player and Keep on Top splitting video into a separate
standalone VLC window, and includes all Linux / Wayland / XWayland hardening from 2.16.6 and
2.16.5.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.16.7

- **Seamless Mini Player and Keep on Top on Linux (no detached VLC window).** Previously, toggling
  Mini Player or Keep on Top called `QWidget.setWindowFlags()`, which destroyed the top-level X11
  window and recursively invalidated child `VideoSurface` XIDs while Qt cached the stale XID —
  causing libVLC to fail `embed-xid` (`BadWindow`) and fall back to opening a standalone VLC
  window. QiTV now toggles `_MOTIF_WM_HINTS` (frameless borders) and `_NET_WM_STATE_ABOVE` (Keep
  on Top) live in place on the existing X11 window (`ui/x11_window.py`) so the video never
  detaches, stops, or drops a frame. As a fallback if `libX11` is unavailable, child native
  surfaces are recreated and XCB is synced before rebinding libVLC.
