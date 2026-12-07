# QiTV 2.16.4

QiTV 2.16.4 speeds up the live time-shift pipeline, hardens stream-limit accounting and live
playback against edge-case stalls, and bundles fixes for the programme guide, parental controls,
playlist recordings, startup speed, and Windows icons. 2.16.4 also brings 2.16.3 (Kick videos
and running recordings, Xtream first on the Add provider card), 2.16.2 (hovering the floating
picture-in-picture window on macOS staying on your desktop), 2.16.1 (fullscreen AI captions
staying full-size at the bottom on macOS, the 3 h seek bar staying fixed while paused or dragging
near live, keeping the last five minutes at a server window's fetched edge, and phone Library and
Quit fixes) and 2.16.0 (the seek bar's three scales, programme blocks, hover pictures, ← stepping
15 seconds, automatic Turkish caption model updates, and the phone Library's provider picker, Stop
and Quit QiTV).

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Faster in 2.16.4

### Live time-shift pipeline
- **Lower CPU use while watching live TV and multiview.** The live MPEG-TS scanner, codec
  relabeler, audio clock, clock joiner, repeat and loop trimmers, fMP4 remuxer, MPEG-2 CRC
  checks, and RAM ring reads now skip plain payload packets in C-backed passes and avoid repeated
  per-packet copying and table reparsing (up to 6–15× faster across individual stages and ~7×
  faster through the full 6-stage high-bitrate TS chain).
- **Faster startup, search, and channel-list memory handling.** Startup sends the initial tune to
  the player before deferred libraries finish loading, find/search waits less before filtering,
  and every provider's channel list is frozen out of Python's cyclic garbage collector.

## Fixed in 2.16.4

### Live playback and time-shift
- **Low-latency live channels no longer get stuck at 1×.** When held close to live with a tight
  target, a nudge that reached its target before leaving 1× could leave an unfinished nudge
  active and stop stay-live from speeding up or jumping back to live.
- **Radio and raw audio streams cannot be silenced by bogus ID3 headers.** Sync discovery now
  validates ID3v2 version and 7-bit syncsafe size bytes instead of skipping hundreds of megabytes
  when random stream bytes happen to spell `ID3`.
- **Fragmented MP4 (CMAF) parsing stays strictly inside each box.** Truncated child boxes no
  longer overread into neighbouring boxes, zero-length NAL units are not mistaken for keyframes,
  and streaming multi-fragment pieces drain completed fragments before switching to a new `moov`.
- **Stream breaks, long runs, and buffer eviction edge cases.**
  - A reported stream break or clock restart no longer pollutes VLC's learned cadence step.
  - Uninterrupted runs past 13 h 15 m no longer wrap their duration negative in the repeat
    trimmer.
  - Leading unaligned bytes before TS sync are no longer rewritten by the clock joiner and no
    longer blind the non-live clip guard.
  - Auto-completed ring segments now record their completion time, protected segments cannot be
    evicted under a concurrent race, disk-budget trimming keeps trimming other rings if one
    becomes unretirable, and corrupt `NaN`/out-of-bounds index entries are ignored.
  - Learned channel targets above 60 s clamp instead of being dropped on save, `extra=0.0`
    entries keep their lesson priority during tuning-store trims, single-tick burst spikes do not
    permanently latch a channel's burst floor, and kept-buffer key collisions close displaced
    sessions cleanly.

### Provider stream limits
- **Superseded requests and provider merges stay leak-free.** A request granted immediately now
  clears any older queued request for the same purpose, a cancelled or replaced head waiter hands
  its turn to the next waiter, merging renamed providers keeps one queued request per purpose,
  and Library films count and return their provider's stream slot cleanly alongside kept channels.

### Programme guide, lists, parental controls, and Windows
- **Guide and channel lists.** Programmes landing on the calendar's last day no longer fail the
  guide, and a provider channel with a `None` number no longer breaks loading its list.
- **Playlist channels in Recent, recordings, and parental controls.** Scheduled playlist
  recordings match by address, hidden playlist channels stay hidden across list reloads, Recent
  keeps a playlist channel when another shares its number, and a parental unlock expires on time
  across system sleep.
- **Windows app icon.** The Windows icon now includes each display size drawn at that size.
