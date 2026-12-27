# QiTV 2.18.2

QiTV 2.18.2 shows the picture again around its controls, cards and captions on Hyprland.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.18.2

### Linux: Hyprland
- **What lies over the picture no longer covers the rest of it.** QiTV draws its controls, cards
  and captions in a window over the video and cuts that window to their shape. Hyprland does not
  cut windows to a shape, so old or grey content could show around them. There, the window is now
  clear wherever nothing is drawn, and only its clicks are cut to the controls. This also holds
  with display scaling, after a resize and in fullscreen. Other desktops work as before.

Found and first fixed by [@valonmulolli](https://github.com/valonmulolli) in
[#55](https://github.com/ozankaraali/QiTV/pull/55). Thank you!

## How it was checked
- valonmulolli tried their fix on Hyprland 0.57.2, with a video file.
- QiTV then changed three things in it, found on a real X server: clicks beside a control went to
  the overlay window and not to what is under it, old content came back after a resize or in
  fullscreen, and with display scaling the place for clicks was off.
- On that X server, the overlay window's whole content was read after each of 13 steps (cards that
  show, move, shrink and hide, a resize, fullscreen and back), at a scale of 1 and 1.5. 2.18.1
  leaves old content around the cards in every step that shows one, this version in none. Real
  clicks on a card, beside it and after a resize arrive where they should at both scales.
- The whole test suite on a Mac (10,522 tests). The same two files fail on that Mac as with
  2.18.1, with and without this change: a click in the audio screen's corner, and the
  visualizer's samples, which need an ffmpeg with libvorbis.

## Not checked
- On Hyprland itself with this build: the X server above stands in for it.
- While the controls show on Hyprland, their shade also lies over the picture-in-picture's small
  picture. On other desktops it is cut out there.
