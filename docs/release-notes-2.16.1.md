# QiTV 2.16.1

QiTV 2.16.1 fixes fullscreen AI captions shrinking to the middle of the screen on macOS until
the controls show, along with a few edge-case fixes for the 2.16.0 seek bar, server-window
rewinding, and the phone remote. 2.16.1 also brings 2.16.0 (the seek bar's three scales,
programme blocks, hover pictures, ← stepping 15 seconds, the Turkish caption model updating
itself, and the phone Library's provider picker, Stop and Quit QiTV).

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.16.1

### AI captions on macOS fullscreen
- **Captions stay full-size at the bottom in fullscreen.** After entering fullscreen and letting
  the controls fade out, showing the next caption could reset the overlay window back to Qt's
  initial 100×30 size in the centre of the screen, shrinking captions to tiny 11 px text until
  moving the mouse brought the controls back. The overlay host now snaps back to the video
  surface immediately on show and recovers from platform geometry drift.

### Time-shift and rewinding
- **The 3 h seek bar stays still while paused or dragging near live.** Pausing or dragging
  within three hours of live previously let the 3 h window keep sliding with the live edge;
  it now stays fixed until playback resumes or the drag ends.
- **Rewinding near the fetched edge of a channel's server window keeps its last five minutes.**
  When playback reached the segment still being fetched, the five-minute keep mark behind the
  player was skipped, letting a full buffer evict what had just been watched.

### Phone remote and quitting
- **The phone Library clears a provider failure once a later load succeeds.** A section that
  failed and later loaded no longer keeps a stale failure state.
- **Cancelling Quit during a recording clears the recorded quit reason.** Choosing **Keep
  recording** no longer leaves the cancelled Quit action attached to a later close in the log.
