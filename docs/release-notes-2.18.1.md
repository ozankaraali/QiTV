# QiTV 2.18.1

QiTV 2.18.1 takes the keyboard again on Windows when you click its controls, cards or lists
after using another app.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.18.1

### Windows
- **A click on what lies over the picture makes QiTV the active app.** Copy a provider's address
  in your browser, come back with a click on the address field, press Ctrl+V: the click left the
  browser active, so nothing was pasted into QiTV. The same went for the player's controls, the
  cards, Settings and the channel lists. Now the click brings the keyboard to QiTV, as a click
  on any window does. What shows by itself (a banner, a message, a caption) still never takes
  the keyboard from the app you are in.

Found and fixed by [@ByteNard](https://github.com/ByteNard) in
[#54](https://github.com/ozankaraali/QiTV/pull/54). Thank you!

## How it was checked
- ByteNard tried their fix on Windows: after switching from another app, a click on the address
  field of Add Provider and Ctrl+V pastes the copied address.
- QiTV then moved the fix to where every click on these windows arrives, so that it also covers
  the lists and the picture under a caption, which the first version missed. New tests cover a
  card, a list inside a card, a place that lets the click through, and a card shown again.
- The whole test suite on a Mac (10,516 tests). The same two files fail on that Mac as with
  2.18.0, with and without this change: a click in the audio screen's corner, and the
  visualizer's samples, which need an ffmpeg with libvorbis.

## Not checked
- By hand on Windows with this build: the tests say that QiTV asks to become the active app at
  the click, not that Windows grants it.
