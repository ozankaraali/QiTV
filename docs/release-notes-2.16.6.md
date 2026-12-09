# QiTV 2.16.6

QiTV 2.16.6 follows up 2.16.5 with a full Linux / Wayland / XWayland hardening pass across
window management, libVLC video outputs, overlays, splash screen, icons, self-updates, and
packaging.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.16.6 (Linux / Wayland / XWayland)

### Overlays, fullscreen, and multi-monitor
- **Overlays stay glued even when part of the window is off-screen or fullscreen.** On Linux
  X11/XWayland (`xcb`), the overlay host now uses an override-redirect window so KWin and other
  window managers no longer clamp or snap overlays away near screen edges or over the taskbar in
  fullscreen. Visibility follows window activation and hides whenever a modal file dialog or
  native menu bar dropdown opens, so overlays never float over other apps or dialogs.
- **No more overlay flicker on fullscreen transitions or drags.** Fullscreen `WindowStateChange`
  and menu-bar visibility updates coalesce cleanly on `xcb`, nested overlay resizes no longer
  trigger extra intermediate mask repaints, `setMask()` is skipped when the region is unchanged,
  and the overlay host tracks screen changes on mixed-DPI multi-monitor setups.
- **Native file dialogs always parent to the main window.** Provider M3U and guide file pickers
  now pass the TV window instead of the overlay host, and Settings refreshes cleanly after a file
  dialog closes. Dropping files or links onto an unfocused QiTV window activates it so cards and
  toasts show immediately.

### Video playback, mini player, and X11 stability
- **Mini player and Keep on Top no longer lose video on Linux.** Re-creating native X11 windows
  during `setWindowFlags()` now stops and rebuilds libVLC's X11 video output onto the new window
  handle (locally from the time-shift buffer for live channels including borrowed PiP/multiview
  slots, and preserving pause state and timestamp for VOD/local files). Mini player dragging on
  Linux now uses native `startSystemMove()`, and initial mini-player placement re-applies cleanly
  on KWin.
- **Multi-threaded X11 safety.** QiTV calls `XInitThreads()` before Qt or libVLC opens X11,
  preventing concurrent Xlib crashes during PiP, multiview, and fast zapping.

### Taskbar icon, splash screen, and desktop integration
- **Taskbar and panel icon matching.** On Linux, QiTV sets `applicationName("qitv")`,
  `desktopFileName("qitv")`, and `TVWindow`'s window icon so `WM_CLASS` matches
  `StartupWMClass=qitv` on both XWayland and Wayland, and `install-linux.sh` refreshes KDE's
  `kbuildsycoca6` cache and removes orphaned `qitv-open.desktop` on `--uninstall`.
- **Splash screen on KDE/XWayland and Wayland.** The splash window bypasses X11 WM placement on
  `xcb` so it stays centered over the bootloader still without jumping, and sets `qitv` as its
  desktop ID on Wayland.
- **Pure Wayland fallback polish.** When running without XWayland, `VideoSurface` no longer
  creates a black `wl_subsurface` over embedded overlays, `PageStack` lets Corner Player controls
  receive clicks, embedded `OverlayHost` stays raised above PiP sibling raises, `PointerHider`
  tracks `QMouseEvent` positions instead of Wayland's `(0, 0)` `QCursor.pos()`, and MPRIS
  recognizes `wayland-egl`.

### Self-update, environment hygiene, sleep inhibition, and packaging
- **PyInstaller 6 Linux self-update fix.** Relaunching after an in-app Linux update now sets
  `PYINSTALLER_RESET_ENVIRONMENT=1` and strips PyInstaller 6 parent-process variables plus
  bundled `SSL_CERT_FILE`, so the new binary unpacks fresh instead of reusing the exiting
  process's temp directory.
- **No leaked `QT_QPA_PLATFORM` or CA paths.** Opening links/folders (`xdg-open`) or external
  players restores the original `QT_QPA_PLATFORM` and strips QiTV's temporary `SSL_CERT_FILE`.
- **Sleep inhibition fix.** `services/sleep_manager.py` fixes cookie tracking (`global`, cookie
  `0`, and duplicate-inhibit prevention).
- **Cleaner Linux bundle (`qitv-linux.spec`).** Deterministically selects SONAME `libvlc`/`libvlccore`,
  scans `libxcb-cursor` transitive dependencies through PyInstaller `Analysis`, and excludes
  VLC's Qt 5 GUI plugin (`gui/libqt_plugin.so`).
