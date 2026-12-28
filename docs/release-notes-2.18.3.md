# QiTV 2.18.3

QiTV 2.18.3 covers the whole screen in fullscreen on Windows 11, corners included.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.18.3

### Windows 11
- **Fullscreen reaches into the corners.** The window kept its rounded corners in fullscreen, and
  the desktop showed through them. That was a fault in Qt, the toolkit QiTV's windows are made
  with ([QTBUG-147453](https://bugreports.qt.io/browse/QTBUG-147453)), and its version 6.11.3
  ends it. QiTV now ships that version, on every system.

Reported by [@ByteNard](https://github.com/ByteNard) in
[#54](https://github.com/ozankaraali/QiTV/pull/54). Thank you!

## Also new in 2.18.3
- **The libraries QiTV brings are up to date:** the ones for connections (urllib3, certifi, idna,
  charset-normalizer, multidict), version numbers (packaging) and time zones on Windows (tzdata).
  Small fixes, nothing that looks or works differently.

## How it was checked
- Qt's own code: 6.11.2 rounds every window with a frame as it shows, 6.11.3 leaves out a window
  in fullscreen and looks again each time the window enters or leaves it.
- The whole test suite and the playback smoke test on a Mac, with the new Qt and libraries
  (10,523 tests). What fails there failed with 2.18.2 too: a click in the audio screen's corner,
  the visualizer's samples, which need an ffmpeg with libvorbis, and the smoke test's look at the
  system's media panel.

## Not checked
- By eye on Windows 11: there is none here. If you still see the desktop in a corner, please say
  so in an [issue](https://github.com/ozankaraali/QiTV/issues).
