# QiTV 2.16.5

QiTV 2.16.5 polishes the Linux desktop experience: better Wayland/XWayland handling so embedded
video and overlays stay glued to the window on KDE Plasma and GNOME, in-app self-updates on Linux,
and a one-line `curl` installer that sets up `qitv` and the application menu without cloning the
repository.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Linux polish in 2.16.5

- **Wayland and XWayland video & overlay reliability.** QiTV now prefers XWayland (`xcb`) whenever
  an X display is available, even when the desktop session exports `QT_QPA_PLATFORM=wayland` or
  `wayland;xcb` (set `QITV_QT_PLATFORM=wayland` if you specifically want to test without XWayland).
  On pure Wayland without XWayland, overlays embed inside the player surface instead of detaching
  to the top-left corner when the window moves, and on X11/XWayland the overlay host re-settles
  after window moves and maps.
- **Black video surface and launcher matching.** The Linux video surface stays pure black instead
  of showing dark grey when libVLC is not painting, startup logs the active Qt platform,
  `setDesktopFileName("qitv")` matches the desktop entry cleanly, and `qitv.desktop` passes `%F`
  so file managers can open files directly with QiTV.
- **In-app self-update on Linux.** When running a packaged build from a user-writable folder such
  as `~/.local/bin`, **Help → Check for Updates** now atomically replaces the binary in place off
  the GUI thread and relaunches QiTV cleanly (read-only installs keep the manual prompt).
- **One-line `curl` installer.** `scripts/install-linux.sh` now works directly via
  `curl -fsSL https://raw.githubusercontent.com/ozankaraali/QiTV/main/scripts/install-linux.sh | bash`
  — downloading the latest release, validating the binary, installing `~/.local/bin/qitv-linux`
  with a `qitv` symlink, fetching the icon, writing the desktop entry, and supporting
  `--version <tag>` and `--uninstall` (while keeping `~/.config/qitv`).
