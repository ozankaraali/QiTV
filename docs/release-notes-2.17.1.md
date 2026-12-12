# QiTV 2.17.1

QiTV 2.17.1 writes the AI caption lines 2.17.0 skipped (quiet lines after loud ones, and one-word
lines such as "Peki." and "Tamam."), unpacks the Turkish speech model in under a minute instead
of up to ten, and on KDE Plasma (Wayland) draws the controls and captions in a window that KWin
stacks with the player.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.1

### AI captions
- **Quiet lines after loud ones are no longer skipped.** The voice detector kept the level of the
  voice it had last heard, so a quiet line right after a loud one was no speech to it and never
  became a caption. It now starts over at each pause.
- **One-word lines are written (Turkish model).** A very short voice used to start no line at
  all. A line whose voice is 1.5 s or shorter is now read twice, from two starting points a tenth
  of a second apart, and written when both readings agree (one reading alone writes words nobody
  said). On the test recordings, one-word lines said alone went from 25 to 73 shown
  of 78, those under a second apart from 18 to 41 of 52, and two- and three-word lines from 66 to
  78 of 80. In 76 minutes of music and effects it wrote two lines nobody said, as before. What it
  costs: of 68 quiet short answers right after loud lines, 49 are shown where 53 were.
- **The log says what a run left out.** Every five minutes and when captions stop, the log has
  the run's counts: lines written, and what each stage dropped and why. The counts of a run that
  was still on when QiTV closed are no longer lost.
- **The speech model unpacks in under a minute.** Unpacking the Turkish model's 880 MB archive
  could take about ten minutes while QiTV was playing (measured on an arm64 Mac: 1.5 MB/s); it
  now takes about 47 s there. A cancel stops it within a file instead of after one (the decoder
  alone is 756 MB), the archive is kept so the next start unpacks it without downloading it
  again, and the log says how far a long unpacking is.

### Linux: KDE Plasma (Wayland)
- **The controls and captions are a window KWin stacks with the player.** Since 2.16.6 they were
  drawn in an override-redirect window, which KWin puts above every menu: the menu a right-click
  on a panel or tray item opens was covered where QiTV's controls or captions showed, and its
  items could not be clicked there. In a KDE Plasma Wayland session the overlay is now a managed
  window kept just above the player (also in fullscreen and in the pinned Mini Player) and under
  everything that is above the player, so that such menus open over it. Captions and controls now
  stay on the player while another app is active, a click on a control activates QiTV, and the
  overlay leaves while a file dialog is open.
- **A switch back.** If the controls or captions sit in the wrong place, start QiTV with
  `QITV_OVERLAY_WINDOW=bypass` to get the previous window, and please report it.
  `QITV_OVERLAY_WINDOW=managed` tries the new window on another X11 or XWayland desktop. Other
  desktops and X11 sessions are unchanged.
