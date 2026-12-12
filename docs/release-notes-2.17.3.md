# QiTV 2.17.3

QiTV 2.17.3 is for Linux: the controls no longer flicker as the player goes fullscreen, the
video area is black where nothing is drawn, QiTV no longer closes at the first picture in a
Wayland session without XWayland, and the tile shown while the app starts has its rounded
corners.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.3

### Linux
- **The controls no longer flicker as the player goes fullscreen or leaves it.** The window
  changes in steps (its state, the menu bar, the window manager's resize and move), and the
  overlay followed each: for a frame the controls lay over the fullscreen window where the
  small one had them, then stretched over it half painted. Nothing of the overlay shows now
  from the change until the window has been still for 150 ms; then it shows complete, over
  the video. The same when the window is maximized or restored, and for both overlay windows
  (KDE Plasma on Wayland, and the one of every other X11 desktop, which flickered the same
  way).
- **The video area is black where nothing is drawn.** It was the theme's dark grey: with
  nothing playing, and for a blink at each change of the window's size until the picture was
  drawn again, which was the grey frame of a fullscreen switch. 2.16.5 meant it to be black;
  the style it set for that was never painted.
- **What remains of the switch**: the picture itself takes a frame or two to be drawn at its
  new size, with black around it meanwhile. That is VLC's video output redrawing.
- **Checked with QiTV itself against KWin** (run from source with VLC 3.0.24 under KWin 6.7.6
  with XWayland, in a container, playing a local test picture muted): each picture the screen
  showed through the switch, there and back, before and after the change (before: the
  misplaced and the half-painted controls and the grey frame; after: none of them, with
  either overlay window). With a real pointer there: the controls show on a move, a click on
  a control and a double click on the video switch fullscreen both ways, a right click opens
  the menu; the Mini Player, Keep on Top, maximized, minimized and restored, and Settings
  show as they should. QiTV's playback smoke passes there with either overlay window (60
  checks each), and the checks of 2.17.2 (18 steps) pass as before. Not checked: a desktop
  with a graphics card (the container draws in software, so its timings are not a
  desktop's), other window managers, more than one screen.
- **QiTV no longer closes at the first picture in a Wayland session without XWayland.** With
  no X display QiTV runs as a Wayland app and has no window to give VLC, which then chooses
  a video output itself. Its Wayland windows fail on today's compositors, its X outputs have
  no display, and next in its order was the terminal: that output's start-up ended the whole
  app ("Error opening terminal: unknown." on its output, nothing in QiTV's log). VLC is now
  told which outputs it may open, and none after them: QiTV keeps running and the sound
  plays. Such a session still has no picture, as the log says at the start: the video is
  drawn through XWayland. Checked in the same container with the X display taken away:
  before, QiTV was gone as playback began; now it answers all through it, and VLC's log
  shows it settle on no output. Where there is an X display that Qt could not use, VLC opens
  its own window as before (the playback smoke run that way gives the same result as
  before), and where QiTV has a window for VLC, its choice of output is untouched.
- **The tile shown at the start is rounded from its first moment.** While the one-file app
  unpacks, before QiTV itself runs, the build shows a still of QiTV's mark (its outline, not yet
  filled) through Tk, which has no transparency on X11: the tile was a square until QiTV's own
  splash took over, and only then were its corners rounded. The build's script now shows the
  still through 14 plain windows that together are the tile's rounded shape, the same pixels
  as the Windows build shows. The still itself is as it was: the outline, which QiTV's splash
  fills and lights as it takes over.
- **No grey flash before it.** The still's first frame is the tile in its own colour; it was a
  square of Tk's grey for a moment.
- **Checked on a real build of that kind** (a one-file app with the Linux build's Python, Tk
  9.0 and PyInstaller, in a container) on a plain X server and under KWin 6.7.6 with XWayland,
  also with the screen scaled 1.5x and 2x: from its first complete frame until the app closes
  it, the picture on the screen is the rounded tile, pixel for pixel, and nothing of it is left
  afterwards. Not checked: QiTV's own Linux build on a desktop, and other compositors (one that
  draws a shadow around windows of this kind would draw it around each of the 14).
- If Tk refuses one of the windows, the square still shows, as before.

### Also
- 2.17.2's overlay window is confirmed on a KDE Plasma (Wayland) desktop: the controls stay on
  the player, the Mini Player and a tray item's menu work, and captions show. The short flicker
  it had when the player went fullscreen is the one fixed above.
