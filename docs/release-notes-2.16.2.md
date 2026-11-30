# QiTV 2.16.2

QiTV 2.16.2 fixes hovering over the floating picture-in-picture window on macOS jumping back to
the fullscreen desktop. 2.16.2 also brings 2.16.1 (fullscreen AI captions staying full-size at
the bottom on macOS, the 3 h seek bar staying fixed while paused or dragging near live, keeping
the last five minutes at a server window's fetched edge, and phone Library and Quit fixes) and
2.16.0 (the seek bar's three scales, programme blocks, hover pictures, ← stepping 15 seconds,
automatic Turkish caption model updates, and the phone Library's provider picker, Stop and Quit
QiTV).

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.16.2

### Desktop picture-in-picture on macOS
- **Hovering the floating picture stays on your desktop.** While the fullscreen player floated
  on another desktop (or over a covered window), moving the pointer over the floating picture
  to show its controls—or showing AI captions over it—attached the overlay panel as an AppKit
  child window, which caused macOS to activate QiTV and immediately switch back to the
  fullscreen desktop. Floating overlays now sit one window level above the floating picture
  without attaching as a child window, keeping controls and captions on top without stealing
  focus or switching desktops.
