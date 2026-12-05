# QiTV 2.16.3

QiTV 2.16.3 opens Kick videos again after Kick changed how they are served, and puts Xtream back
in sight on the Add provider card. 2.16.3 also brings 2.16.2 (hovering the floating
picture-in-picture window on macOS staying on your desktop), 2.16.1 (fullscreen AI captions
staying full-size at the bottom on macOS, the 3 h seek bar staying fixed while paused or dragging
near live, keeping the last five minutes at a server window's fetched edge, and phone Library and
Quit fixes) and 2.16.0 (the seek bar's three scales, programme blocks, hover pictures, ← stepping
15 seconds, automatic Turkish caption model updates, and the phone Library's provider picker, Stop
and Quit QiTV).

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.16.3

### Kick
- **Kick videos open again.** Kick moved its videos to a new system: video links now carry a new
  kind of id, and the address QiTV asked for a video's details no longer answers. Every Kick
  video link failed with "The link could not be opened", which read like a network problem. QiTV
  now asks Kick's current web service for the video through its channel, and plays it in its
  best quality with its title. Clips were not affected.
- **Rewinding into a live Kick channel's own recording works again.** The same change left QiTV
  unable to find the recording of the broadcast in progress, so ← past the buffer had nothing to
  reach.
- **A Kick video kept in Network streams before 2.16.3 needs its link opened once more.** Kick
  now finds a video only through its channel, so a kept address without one
  (`kick.com/video/…`) now says "This video is gone from Kick". Opening the full link
  (`kick.com/<channel>/videos/…`) again replaces the kept one.

### Adding a provider
- **Xtream is first among the Add provider card's other ways.** The card showed Username and
  Password only after a server address was typed, and Xtream wasn't among the kinds to pick under
  the address field, so an Xtream account had no visible way in. Xtream now leads that row;
  picking it shows the server address, username and password fields at once.
