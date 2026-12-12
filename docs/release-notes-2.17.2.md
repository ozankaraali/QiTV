# QiTV 2.17.2

QiTV 2.17.2 fixes 2.17.1's controls and captions on KDE Plasma (Wayland): they sat in the middle
of the screen, away from the player, and flickered.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.2

### Linux: KDE Plasma (Wayland)
- **The controls and captions stay on the player.** 2.17.1 made them a window that KWin manages
  and stacks with the player. KWin places a window of that type itself as it shows it (in the
  middle of the screen at first) and leaves it there whatever the window asks for afterwards:
  the overlay stayed in that place, and its contents were laid out for the video's size, then for
  its own, at every change, which flickered. QiTV now asks KWin for the overlay's place with the
  request meant for window managers (`_NET_MOVERESIZE_WINDOW`), which KWin follows, also past a
  screen's edge and in fullscreen, and nothing of the overlay shows until it is over the video.
- **Checked against KWin itself this time** (KWin 6.7.6 with XWayland on a virtual screen, in a
  container): the overlay follows the player when it is moved, resized, dragged partly off the
  screen, made fullscreen, minimized and restored, and after a dialog; it is stacked right above
  the player, also when the player is kept on top or fullscreen, and under another app's window
  that is over the player; a Wayland popup, as a panel's menu is, is above it (the window before
  2.17.1 was above such a popup); a screen scaled 2x places it exactly. Not checked there: mouse
  clicks on the controls, a real panel, and more than one screen.
- **The switch back stays.** `QITV_OVERLAY_WINDOW=bypass` starts QiTV with the window of 2.16.7.
