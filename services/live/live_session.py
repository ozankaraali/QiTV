"""Play one live channel through the time-shift pipeline, or directly when it cannot.

`LiveSession` lives on the GUI thread. `start()` opens a `LiveEngine` session (also before
the helper's first hello: the engine queues it; an HLS source is told the target, Auto's
learned extra included, so it fetches far enough back for a start there) and waits for its
`sessionReady`; then VLC plays the loopback stream with the pipeline profile from the start
Go live would pick (2.1; before, the oldest segment: one provider sends a 20 s
backlog at connect, and a sparse-PCR channel's one fetched segment ran VLC dry). The start
waits for the backlog the source sends at connect (`_play_first`): an HLS source says how
much listed media is still to come, so the starts are judged on the edge it will reach and
one is taken once nothing still to come can bring a nearer one (or every listed segment
came); any other is held until its live edge grows at about real time, at most 1.5 s after
ready. With nothing that far back, a steady source
starts at the oldest segment within a second; a bursty or HLS one (and Stable, the cushion
for jittery providers) waits for one, saying "Still loading…" after a second; if that takes
longer than `ready_timeout_ms` from the start, it plays from the oldest segment then.
Stay-live hears where each such start (and each Go live) landed (`StayLive.landed`): a
keyframe interval above the target is nudged gently, a shortfall built briefly. A source
held close to live (a live site's pieces as made, one keyframe a piece) times its start
instead (2026-11-25, `_timed_start`): a tune, Go live and stay-live's reopen at live open the
newest start once it lands at the target (VLC's measured time to its picture counted), or
wait a piece at most for the next keyframe, the picture playing on meanwhile; a tune first
lets what the piece being made held land. Where the next keyframe's time is not known or too
far, and while the source sends nothing, the start is today's, at once.

Falling back (spec §9) never overlaps two upstream connections: the session is closed and
the provider URL plays directly (`PlayKind.LIVE`) once the engine confirms the close, or
after `_CLOSE_CAP_MS`. A direct play after a session was open that fails at once (within
`_DIRECT_QUICK_S` of its play call) is tried again up to three times, `retry_ms` apart (3, 5
and 10 s; a provider allowing one stream may still count the buffer's connection a while),
with "Reconnecting…" each time, and only then reported; a later failure (VLC timed out
opening it: the provider does not answer) and, once it played, any error are reported at
once (a tune that played comes back by itself instead: below). Only `available(False)` plays
directly at once: no helper, so no upstream and no buffer, is left (also for a session whose
input had ended). Unsupported sources, failures before ready and a ready that does not come
within `ready_timeout_ms` fall back with "Time-shift isn't available for this channel"; after
`available(False)` every start plays directly for the rest of the run. A source that
sent bytes by then without anything playable (no keyframe yet: an on-demand restream
starting up, say), or a raw-TS one that answered and holds its body back (2.1: headers at
once, the body seconds later; an HLS channel only once segment bytes flow), gets until
`ready_max_ms` from the start, with "Still loading…" at `ready_timeout_ms`; one that did not
answer (or an HLS one without segment bytes) falls back at `ready_timeout_ms`. Each such
fallback logs why (no URL; the engine logs an HTTP status). A raw-TS channel that answered
with a recording, not the channel (2.8.11: `not_live` in the helper's state, a provider's
"connection limit" clip, say), says so (`NOT_LIVE`, at each such answer, also while playing)
and is waited for while the helper asks again: played directly, it would answer the same. It
plays once an answer is live, or is refused once the helper gives up (`STREAM_LIMIT`).

A channel that played in this tune is never given up on while it stays chosen
(`services.revive`, `start(revive=True)`, the default): a direct play that ends or fails after
that (and after the fallback's quick tries above) opens again in the same player, so in the
same budget slot, after the next wait of `REVIVE_S` (1 s, 3 s, 10 s … then every 5 minutes),
until it plays (`HEALTHY_S` of play starts the waits anew), the tune ends, or an address no
player is handed comes (`NO_STREAM_MESSAGE`); nothing is reported meanwhile, and the UI leaves
such an end to it (`revives()`). Through the pipeline the helper itself never gives up on a
live channel's stream (`services.live.source`): past its quick reconnects its state names when
the next try is due (`retry_at`), and the buffer plays on. Either way `retrying(seconds)` says
when the next try comes (0.0: one opens now; -1.0: none is waited for any more), `retry_in()`
reads it, and `retry_now()` tries at once (the picture's Try now). While the helper waits for
the channel so, VLC's interruptions never fall back to a direct play (`_gave_up`): it would
come no sooner, and the buffer would go.

Position (spec §6.3; 2.1): the start of the opened segment plus VLC's clock as
`VlcClock` follows its `get_time()` readings: a clock at the rate set while VLC plays,
corrected towards each new reading, with the readings' steps learned (a sparse-PCR channel's
get_time steps by 2 s every 2 s; a steady one's every tick or so). A jump of VLC's clock is
taken once the next reading agrees with it, unless it lands past the live edge or matches a
timestamp jump the helper reports having left out of its timeline (`breaks` in its state: an
HLS discontinuity or a reconnect whose timestamps jumped 3 s or more; the position goes on
at the rate); it never runs backwards. Seeking
reopens the stream at a segment (about 2 s granularity) where playback starts cleanly (2.1,
`_seek_start`: a keyframe, else an intra picture, at or within 10 s before the point
asked, or within 2 s after it; a start without either only when none is that near; a step
back or on opens before or after where it plays) and keeps the pause intent: a
reopened stream is paused again as soon as it plays (port map §8.19). A seek to within the
target of the live edge goes live instead, still keeping the pause; only `go_live()` (the
Go live button) unpauses. A pause, from any mode (a catch-up included), sets 1x and makes
the session time-shifted (StayLive SHIFTED), whatever reopens it later, and stay-live
leaves it alone: no rate changes, no reopen at live. After the pause it plays on from
there at 1x, without catching up, until Go live; only a speed the user chooses while
paused applies on resume (CATCHING_UP). A pause, resume or Go live pressed before the
stream plays (a zap waiting for the old close, before ready, while recovering) is
remembered: the stream that opens next follows it.

Every `tick_ms` the lag behind the live edge feeds `StayLive`, whose target is the latency
setting's or the source's burst (`burst_s`), whichever is larger: segments that arrive whole
would make a smaller target underrun at every segment. The burst is an HLS source's target
duration, or what the helper measured on a raw TS source that arrives in bursts (some
providers' restreams send ~10 s at once every ~10 s); 0.0 for a steady source, and for a raw
TS one until its first clear burst was followed by the next (from the second burst on;
`services.live.worker.BurstMeter`). With bursts the lag is a sawtooth as tall as a burst, so
the lag used (and reported) is its mean (2.1, `LagFilter`): per tick in closed form, the
current lag plus the time since the edge last moved, less half a burst (see `_lag`),
averaged over a dozen bursts of the live edge's own history, so arrivals that are late,
early or unlike (a public HLS channel measured in 2.1: 6 s segments every 7 s, every sixth
one 12 s) do not move it; the position (VLC's side) is never averaged. The burst stay-live
steers by has hysteresis (a burst the helper measures for a moment is none:
`LagFilter.burst`); the timeline's target, the stall bound and Go live follow the helper's
at once. Held against the instantaneous peak, the rate would change at every burst. A burst
the filter took in after the start is kept for the tune (`LagFilter.kept`; seen live: a raw TS
channel sent ~10 s bursts for one to three minutes at a time, steadily between, and each time
they stopped the target fell 6-8 s at once and stay-live jumped to live, each time they came
back it built the room again at 0.95x): the steering target, the timeline's, Go live's, the
stall bound and the closed form keep its room through the steady minutes too (`_burst`), at
the cost of that burst's latency for the tune; the filter's window and its steps follow the
burst the source has now (`LagFilter.rhythm`), and under Auto a lag short of the target by up
to half the kept burst is VLC's room still (`StayLive.spare`): built only for too little room
or after trouble. A source
that sends nothing for a burst plus 2 s (a steady one: 2 s) has stalled: the timeline says
so (`stalled`; the transport reads "Waiting for the channel…", or "Reconnecting…" once the
helper opens a new connection: `reconnecting`), the lag is the closed form with the
time since the edge moved counted up to there only, and StayLive takes it as buffering, as
it does a VLC whose clock stood still while it reports Playing (libVLC 3 does when starved)
clearly longer than it steps (1.5 learned intervals plus a quarter second, at least 0.5 s):
no rate change, no reopen, and the filter starts afresh once the edge moves again.
Once VLC ran dry within five minutes (2.8.8: a source restarting every minute or two, its
repeats dropped, ran it dry at each restart, and libVLC 3 drops pictures and sound when media
comes late), a source silent beyond its bursts holds VLC before it runs dry again (the first
time too where VLC had room and the silence lasted 5 s beyond them by the time it reaches the
edge: 2026-11-22; its bursts as it sends now, not one stay-live keeps)
(`PlaybackSession.hold`: paused, saying buffering; "Waiting for the channel…"), a source sending
under half of real time as good as a quiet one, until 70% of the target is ahead and the source
sends at about real time again (or 30 s held, the cushion back); a sound lost while the
picture plays, after its track was cycled (`PlaybackSession.soundLost`), opens the stream
again where it plays.
StayLive changes the rate only for a lag outside its dead band for 15 s, by one gentle nudge
(1.03x or 0.97x, ramped in three steps, sized to end at the target; one per 5 minutes),
sooner and beyond that budget only far behind (1.10x), with under half a second of room when
a burst lands (0.95x, 2.0.1's case) and once after trouble (a starvation or a stall that ran
out the cushion: 0.95x back to the target, once VLC played a second short of it); not
while paused, time-shifted or at a chosen speed. Far behind, a jump to live replaces
the 1.10x catch-up (2.1) when the clean start Go live would pick (`_jump_lag`) lands
within stay-live's band or 5 s nearer and nothing jumped within a minute (a tune, Go live, a
reopen: see `StayLive`). Its reopen at live (such a jump, or beyond the target plus 20 s)
waits until a stream opened (Go live, a seek, a reopen) has played and `_REOPEN_HOLD_S`
passed, and a Go live right after stay-live's reopen (also one the tick made after it could
not open at once) opens nothing more: never two opens in a row. The timeline's `shown` is the lag as
the indicator shows it (`SettledLag`: half seconds, changed after 3 s), `nudge` the rate a nudge
ramps to. On some channels VLC cannot play at any rate but 1x: its position crawls. While
stay-live's rate is not 1x, VLC's progress is checked against rate x wall time (`RateHealth`),
counted only while VLC plays and at least `_MEASURE_AHEAD_S` of media is ahead at both ends of a
tick, and from `_RATE_GRACE_S` after an opened stream plays or after VLC was at the live edge
(within `_EDGE_S`, BUFFERING, or the source stalled): a starved VLC, and its restart once data comes
again (it refills its caching while its clock stands still), are not taken for a slow one. The
progress is VLC's own clock's, in its steps, never the position (whose clock runs at the rate by
design): a stretch runs from VLC's first step once counting starts to a later step (a step only late
or missing counts at its end), or holds nothing played once VLC's clock stood still a whole window
and two of its holds. Under 70% of it over 3 s (at least two such stretches), the rate goes back to
1x at once and stay-live changes it no more on that channel (`StayLive.lock_rate`). On some HLS
channels VLC crawls through the pipeline even at 1x (measured, 2.0.2), while its own HLS plays them
smoothly: counted the same way at 1x, under 70% progress in `_CRAWL_WINDOWS` windows of
`_CRAWL_WINDOW_S` in a row makes the channel play directly ("Plays without rewind for smoother
playback", `CRAWLING`), and the channel's next tune plays directly at once (for a day: see
`services.live.tuning`). A raw TS channel never does.

With hardware decoding (Settings), a picture that stands still while the sound plays
(`PlaybackSession.pictureFroze`, `services.picture_watch`) makes the channel decode in
software from then on: a time-shift stream opens again where it plays (as after an
interruption, on a clean start), a direct play has opened itself again; every later open of
the tune, and the channel's tunes for a day (`LiveTuning`), ask for software decoding.

"Auto" latency (2.1) steers by the channel's learned target
(`services.live.learned_target.LearnedTarget`, one per tune from what the channel taught, a
2.0.2 `extra` read as its prior, on Normal's floor): what its arrivals need (the live edge,
every tick) plus the margin its starvation prior believes in. It hears (`_feed_learned`, the
learned target's integration contract) each stall once as it begins (the bound passed:
silence beyond the helper's burst plus `STALL_S`, with that burst; noted, trouble only if VLC
then runs dry), VLC running dry at the live edge (BUFFERING, or its clock standing still while
Playing, within `_EDGE_S`) once per dry run (a refill's flicker within `_CALM_S` is the same
one; inside a stall told while it counted too), a near-miss (VLC's headroom before a batch,
less its caching; not the batch that ends a dry run), a stall VLC got through (its least
headroom), and the time played at the live edge; trouble only while stay-live is LIVE and
once it ran out a cushion (`_ran_out`: the lag had reached the target, less stay-live's band,
since the tune; the tune started at a pick chosen for the target; or stay-live
accepted the start's shortfall), judged before the target rises with it. What it learned
moves the target stay-live steers by (`SteeredTarget`): a rise in a step of half a second or
more once it held 10 s, at once with trouble (and its owed slow-down); a fall of what trouble
raised at most Auto's quiet pace (half a second per 5 minutes), of what the arrivals alone
raised half a second a minute; what the source's burst (as the lag filter has it, with its
hysteresis) moves in it, at once either way, and so does the burst's stand-in for the need
going once the need is measured. The steering target reads the lag filter's burst (never the
helper's own, whose one-off backlog "burst" would lift it); the timeline's, Go live's, the
start's and the cushion's add what the helper's burst changes in the learned target, at once,
as under any latency, so stay-live never speeds up towards a target the burst is about to
raise (stay-live's `slack`). The start fetches for the learned target itself (no extra: it
holds the segments). A move of half a second or more is said at INFO (trouble, the source's
burst, arrivals or quiet moved it) and saved. What a channel taught (the learned target,
a locked rate) is kept per channel (`start(channel=...)`, in the `LiveTuning` given; the
learned target on trouble, on a move worth saying and when the tune ends, without a 2.0.2
`extra` then, and leaving the lock and direct play as the store has them): its next tune
starts there, a locked rate under any latency (for a day: then the store reads it as none,
so a tune tries other rates again). The burst floor (`SEGMENT_FLOOR`) is on
unless QITV_SEGMENT_FLOOR=0 is set for the run (`segment_floor_from`).

Under any latency, a backlog step (or a backlog streamed at network speed) within `_REPICK_S`
of the tune's first open that leaves the mean lag more than a burst (at least
`_REPICK_GAIN_S`) beyond the target picks the start again as the arrivals settle, as Go live
would, once a tune (its one skip: `StayLive.picked_again`), when the clean start it picks
gains at least that much: the 1-stream raw-TS provider sent 2 s, then 18-22 s a moment after
the open, and a public HLS channel's next reload brought 12 s two seconds after its start, so
the viewer sat 16-23 s behind for a minute (the jumps' cooldown counts from the tune). A
later one within `_RELAND_S` is still part of the landing. Go live
picks among every segment start, the open one included, by the lag it would give once VLC
plays it (VLC's open time, play() to Playing, is a moving average seeded at 0.5 s; for a
bursty source the mean; while playing, from the lag filter's mean edge, as stay-live then
measures it; see `_live_start`): never below the target less a quarter second,
since stay-live wins buffer back only that slowly, and only for a bursty source; the nearest
the target within stay-live's band; else the nearest above it ("behind live" for a moment
while stay-live catches up). Every such open (a tune, Go live, stay-live's reopen) starts
cleanly where it can (2.1): a keyframe, else an intra picture, a start without either
(its picture breaks until the next keyframe) only when nothing else is far enough back, which
a debug log says on a stream with video; a keyframe over an intra picture within that band.

Interruptions while playing from the pipeline:
- VLC's clock lost: it moved since the open, then stood still for `_CLOCK_LOST_S` all while VLC
  played with media ahead and the source sending (libVLC 3 reads 0 after a stream's clock
  stepped back below where it opened, while the picture plays on; a stall's time and VLC's
  refill after it do not count). It opens again: at live in LIVE, else where VLC got to.
- VLC ended or failed: reopen at the position, or 30 s past the oldest buffered point (half
  way into a shorter buffer) with "Rewound past the buffer" (once until VLC plays again) when
  the ring evicted it (after a long pause, say). Resuming from a pause checks for that eviction
  first. Nothing is reopened once the session ended: playback runs to the end of the buffer.
  Interruptions that do not reach playing again within `ready_timeout_ms` fall back.
- `sessionFailed("disk")`: the helper went on in RAM without the history: a notice, then go
  live on the RAM ring's first state (`sessionUpdated`), not on the old ring's spans. A
  seek, Go live or resume meanwhile waits for that state too. Fall back when it does not
  come within `ready_timeout_ms` or `burst_s` + 2 s, whichever is longer.
- `sessionFailed("internal")` means a helper death: wait for the engine's reopen of the
  session, then go live (a viewer who was time-shifted or paused hears "Lost the time-shift
  buffer; playing live" at once; a pause is kept); after `_RECOVERY_MS` without it, fall
  back. (Before ready, the
  ready timeout bounds the same wait.)
- Any other kind is final (the source gave up, the helper's session "crashed", or a kind
  this code does not know): at the live edge, fall back with "Lost the time-shift buffer;
  playing live". Time-shifted behind the target, keep playing the buffer ("Lost the
  connection; playing what's buffered", timeline `ended`), and fall back when it runs out
  or on Go live. Before ready, fall back with "Time-shift isn't available…".

A source that the provider refused for its connection limit (`STREAM_LIMIT`, spec §6.9), or
with a plain 403 that may mean the same (`STREAM_REFUSED`), is not played directly, which
would be refused too: once the buffer (if time-shifted) has played, the session closes,
`modeChanged("")` follows if it played, and `failed(<that message>)` reports it.

Engine signals for any session but the current one are ignored, and so are failures after
`sessionEnded` (only `sessionClosed` follows those). `released()` follows `stop()` once no
session this object opened is still open (or after `_CLOSE_CAP_MS`) and, after direct play,
once libVLC let go of the provider's stream (`inputEnded`, or after `_CLOSE_CAP_MS`). A
`start()` during that wait opens its session only after `released()`. After
`engine_shut_down()` nothing the engine held counts as open, and starts play directly until
`use_engine()` hands over a restarted engine.
`failed(message)` reports a playback error in direct mode, or the provider's refusal for its
connection limit; pipeline playback errors are recovered here and never reported.

Recording (2.2): while it plays from the buffer, `start_recording(path)` has the helper write
the buffer to a file from the clean start at or before where it plays (rewound or not), then
on with the live edge, opening no connection (`LiveEngine.start_recording`). It stops with
`stop_recording()`, `stop()` (a channel change), a fallback or a refusal (the file is kept),
or by itself (the input's end, a limit, a failure, the helper's death). `recordingChanged`
says when it records and no longer; each recording's end comes as `recordingEnded(reason,
path, written)`, also after the session closed.

Kept buffers (2.6): `park()` leaves a channel as `stop()` does, but the helper keeps its
buffer (`LiveEngine.park_session`) and the caller gets a `KeptRing` saying where the user was
(live, or a position, paused or not); `released()` follows once its upstream is closed.
`start(kept=...)` takes it back (`LiveEngine.resume_session`): from a position, playback
starts at once from the buffer, paused if it was; from live, once the new run's first segment
came. The buffer's older parts are never live: Go live, the tune's start and stay-live's
reopen pick within the newest run, and a seek near an older part's end is no Go live. When
the channel's stream does not open again (or its disk fails), what was kept plays on
(`KEPT_ONLY`, at its end `KEPT_END`), nothing falls back to direct play, and Go live tries the
channel again. `timelineChanged` carries the parts and `behind`, the seconds between the
position's time of day and now (the time away included).

Borrowed sessions (2.9.7): `start(borrowed=...)` plays a session another opened (a scheduled
recording's, `ui.recording_scheduler`) instead of opening one: the channel's provider sees no
second stream. It starts as at a ready, seeks, pauses and goes live in that buffer, but never
closes, parks, resizes, reopens or records on it, and asks its restarts nothing; a stop gives
it back (`Borrowed.give_back`) with nothing to wait for. Should it fail or close, the picture
fails (`LENT_ENDED`): played directly it would be the second stream it avoids.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
import dataclasses
from dataclasses import dataclass, field
from enum import Enum
import logging
import math
import os
from statistics import median
import time
from typing import TYPE_CHECKING, Any, NamedTuple, Optional, cast

from PySide6.QtCore import QObject, QTimer, Signal

from services.i18n import N_
from services.live import parts as live_parts
from services.live.kept import KeptRing, Where, where_dict
from services.live.learned_target import LearnedTarget, learned_target
from services.live.raw_audio import decoded
from services.live.recorder import MAX_SECONDS, MIN_FREE_BYTES
from services.live.refusals import REFUSALS, STREAM_LIMIT
from services.live.server_part import (
    RECORDING_RELOAD_S,
    ArchiveRoute,
    RecordingRoute,
    ServerPart,
    back_for,
    buffer_first_media,
    hop_seq,
)
from services.live.stay_live import (
    AUTO,
    LATENCIES,
    STALL_S,
    Decision,
    LagFilter,
    Mode,
    RateHealth,
    SettledLag,
    StayLive,
    SteeredTarget,
    start_target,
)
from services.live.timeline import Span
from services.live.tuning import LiveTuning, Tuning
from services.live.vlc_clock import ClockMark, VlcClock
from services.playback import PlaybackState, Session
from services.revive import Revive
from services.stream_address import NO_STREAM_MESSAGE
from services.vlc_profile import PlayKind

if TYPE_CHECKING:
    from services.live.engine import LiveEngine

_LOG = logging.getLogger(__name__)

# How far behind the provider's live point an HLS source starts, per latency.
LIVE_DELAY = {"low": 3.0, "normal": 6.0, "stable": 12.0, AUTO: 6.0}
# The notices (`notice`, `no_rewind_reason`) stay English: the shell compares them, and
# shows them with services.i18n.translate.
UNAVAILABLE = N_("Time-shift isn't available for this channel")  # i18n: toast
# i18n: a picture's failure: the recording it showed (on schedule) stopped its stream
LENT_ENDED = N_("The recording's stream ended")
LOST = N_("Lost the time-shift buffer; playing live")  # i18n: toast
BUFFERED = N_("Lost the connection; playing what's buffered")  # i18n: toast
# i18n: toast: the time-shift buffer could not be kept on disk; it is kept in memory
DISK = N_("Disk time-shift isn't available; using memory")
# i18n: toast: the point rewound to is no longer buffered (it plays from the oldest one)
REWOUND = N_("Rewound past the buffer")
# i18n: toast and rewind hint: this channel plays without time-shift (rewind)
CRAWLING = N_("Plays without rewind for smoother playback")
RECONNECTING = N_("Reconnecting…")  # i18n: toast: the channel's stream is opened again
# i18n: toast: a channel's kept time-shift buffer plays; the channel itself cannot open now
KEPT_ONLY = N_("This channel can't open right now. Playing what was kept.")
# i18n: toast: playback reached the end of a channel's kept buffer; the channel cannot open
KEPT_END = N_("That's all that was kept. The channel can't open right now.")
# i18n: toast: rewinding past QiTV's buffer into what the channel's server keeps failed
PART_FAILED = N_("The channel's server didn't send that part")
# i18n: toast: ← past QiTV's buffer while it records, on a provider that allows one stream
PART_RECORDING = N_("Can't go further back while recording: the provider allows one stream")
# i18n: toast: R while the channel plays from its server's part (or its provider's archive)
# past QiTV's buffer on a provider that limits streams: the live stream is paused meanwhile
PART_NOT_RECORDED = N_("Can't record here: go back into the buffer or live to record")
# i18n: toast: the disk under a channel's kept buffer failed; what was kept plays, Go live
# plays the channel live again
KEPT_DISK = N_("The disk buffer failed. Playing what was kept; Go live plays the channel again.")
_DIRECT_RETRIES_MS = (3000, 5000, 10000)  # a fallback's direct play, failing at once ...
_DIRECT_QUICK_S = 5.0  # ... within this of its play call (a timeout is reported at once)
_GONE_STATUS = (404, 410)  # 2.8.12: a helper failure with these is not tried again directly
LOADING = N_("Still loading…")  # i18n: toast: a channel takes long to start
# i18n: toast: the provider answered with a recording (its connection limit, say), not live TV
NOT_LIVE = N_("The provider sent a recording, not the channel. Trying again…")
# i18n: a live channel's ad break is skipped; the picture waits for the stream
AD_BREAK = N_("Ad break skipped")
# After a live site's ad break (the helper skips its pieces) VLC, held or dry at the edge,
# fills up again for at most this long before it counts as any wait for the channel.
_AD_AFTER_S = 10.0
# Breaks run 30-180 s: one the helper says goes on longer than this (a channel gone off, or a
# stuck edge, mid-break) is waited for as any silence of the channel, its fallbacks included
# (mirrors services.live.source's own bound: a test keeps them equal).
_AD_MAX_S = 300.0
# 2026-11-25 (the owner: "when the stream comes back, play from the latest"): a live site's
# stream that was away while VLC waited at live (an ad break skipped, or its source silent
# this long: a drop, a restart) opens at its newest start once it comes back, through the
# start Go live takes (timed under Low and Auto), from what came after it only, never where
# VLC waited (`_comes_back`); VLC is held meanwhile, its last picture on. A start of what
# came after it is waited for at most `_BACK_WAIT_S`, then VLC plays on as ever.
_AWAY_S = 3.0
_BACK_WAIT_S = 10.0
_CLOSE_CAP_MS = 2000  # a close not confirmed by then counts as done
_RECOVERY_MS = 10_000  # a helper restart must bring the session back by then
_EXPIRED_S = 0.5  # a position this far before the oldest buffered point is gone
# An evicted position reopens this far past the oldest point, at most half the buffer: the
# ring holds bytes, so a rising bitrate or a wait moves its oldest point on faster than 1x.
_REWIND_MARGIN_S = 30.0
_BELOW_TARGET_S = 0.25  # Go live never lands a mean lag further below the target
_CUSHION_BAND_SHARE = 0.5  # the band takes at most this share of the target off the cushion
_LAND_ABOVE_S = 0.75  # Go live lands at most this far above the target (when a start is there)
_OPEN_SEED_S = 0.5  # VLC's open time (play() to Playing) before any was measured
_OPEN_MAX_S = 2.0  # a longer open (a stalled source, say) counts as this long
_OPEN_WEIGHT = 0.3  # of each new measurement in the open time's moving average
# The timed start (2026-11-25, `_timed_start`): a source held close to live (a live site's
# pieces as made, `_close_to_live`) has one keyframe a piece (Kick's and Twitch's 2 s), so the
# start it picks settles its landing only to a piece; when it opens settles it to the moment.
# Measured on Kick (hel, Auto): tunes landed at what the piece being made already held
# (0.6-2.0 s, read before it had all come) plus VLC's 0.3 s; Go live 1.2-2.7 s (the newest
# keyframe, or the one a piece older when the newest was under the band). A tune and Go live
# open the newest start once it lands at the aim: `_AIM_ABOVE_S` above the target, where
# stay-live's own landing catch-up ends (`stay_live._CLOSE_LAND_S`: a test keeps them equal;
# under it VLC's 0.3 s waits between pieces left Low too little room once, and it built that
# at 0.97x), or VLC's open (play() to its clock's first step, the median of the last
# `_PICTURE_N`) where that is longer, as nothing lands nearer. Within `_AIM_SHORT_S` short of
# it to `_AIM_OVER_S` beyond it the start opens at once; short, it waits until it is there;
# further beyond, for the next keyframe, decided at the first look: only when the keyframes'
# spacing is known (the last two keyframes, else the piece length the helper says) and the
# next one's moment comes within `_AIM_WAIT_S`; one not there `_AIM_LATE_S` after it was due
# gives way (a second: on a Twitch channel of 1 s pieces and keyframes 3 s apart the session
# saw each keyframe up to 0.9 s after it was due). A start never waits while the source sends
# nothing for `_AIM_QUIET_S` (the old picture plays what it has: today's start, further back,
# keeps it from running dry, and the session goes on watching it). Giving way is today's pick
# (`_live_start`), at once; so is a wait past `_AIM_WAIT_S` and `_AIM_LATE_S` (review I1, I2: a
# 1.5 s silence ran the waiting picture dry, and a bound waited out opened the first look's
# start, then 2.5 s older).
_AIM_ABOVE_S = 0.1
_AIM_SHORT_S = 0.125
_AIM_OVER_S = 0.4
_AIM_WAIT_S = 3.0
_AIM_LATE_S = 1.0
_AIM_QUIET_S = 0.6
_PIECE_KEY_S = 0.1  # a tune's keyframe this much older than a piece at its first byte: none each
_PICTURE_N = 5
# VLC's clock reads in steps, each behind it by up to a step (libVLC 3.0.23 on Kick: 25 ms from
# its start, then 283 ms 0.3 s later), and the session looks each tick: where its clock started
# is the earliest one of its readings over this long after the first gives (review M1: the
# first reading alone, up to a step and a tick late, read 0.42-0.51 s for a 0.28-0.31 s open).
_PICTURE_LOOK_S = 1.5
# A tune's first piece, read as it is made, sends what was made of it at once (up to a piece):
# its start's age is known once the live edge moved at about real time (`_FLOW_RATES`)
# between two states `_FLOW_S` or more apart; from then on the edge moves on at real time
# from the newest state, `_FLOW_AHEAD_S` at most: about one state interval (the helper says
# where it is every 0.25 s while media comes; a source that stands still says nothing, and
# more would count media that never came: review M2). A tune not seen flowing so within
# `_STEADY_WAIT_S` of ready (a source that trickles or stands still: nothing to time) starts as
# any other.
_FLOW_S = 0.2
_FLOW_RATES = (0.5, 1.5)
_FLOW_AHEAD_S = 0.3
_EDGE_S = 1.0  # VLC this close to the live edge is at it (a starvation, and its restart after)
# 2.9, AI captions: a picture this far short of their floor waits once to get there (closer, it
# is stay-live's to steer), and plays on once this close to it.
_CAPTION_SHORT_S = 1.0
_CAPTION_REACHED_S = 0.1
_CAPTION_BACK_S = 3.0  # time-shifted this near their floor when they come on: live again
# 2.17.6: a clock lead (`LiveSession.clock_lead`) beyond this is no encoder's delay (a stream
# whose clock and pictures are on different lines): it counts for nothing
_CLOCK_LEAD_MAX_S = 5.0
# 2.7: a channel's own server window (a long HLS playlist) is offered past the buffer when it
# keeps at least this much more (the bar then shows all of it); a part played without one (a
# provider archive's) has the bar reach this far past where it plays (as catch-up's).
WINDOW_MIN_S = 300.0
WINDOW_BAR_S = 30 * 60.0
WINDOW_AHEAD_S = 60.0  # a server part fetches this far ahead of the player
# 2.15, AI captions (the owner: "it is decided video, just fetch further"): a site's recording,
# which has no stream limit, is fetched this far ahead, on its one connection, so the captions'
# side reader (at most 60 s of media past the picture, services.captions.worker) always finds
# its sound written, even at 3x (3 x (a 10 s lead + 7 s for translation) = 51 s) with two
# minutes to spare. In memory no more than `_AHEAD_SHARE` of the ring at the stream's bitrate
# (the buffer's own, else `_ASSUMED_BYTES_S`), never under `WINDOW_AHEAD_S`: what a part holds
# ahead is never evicted, and the rest keeps what plays behind the picture (review: 180 s at 6
# Mbit/s is over a 128 MiB ring). From its stop on it keeps `WINDOW_AHEAD_S`: its join's room
# in the buffer (`_JOIN_INSIDE_S`, 70 s) stays more than what it fetches ahead there.
RECORDING_AHEAD_S = 180.0
_AHEAD_SHARE = 0.6
_ASSUMED_BYTES_S = 1_000_000.0  # 8 Mbit/s: a site's best (its bitrate not measured yet)
_MEASURED_S = 10.0  # the buffer's bitrate, once it holds this much
_ARCHIVE_JOIN_S = 2.0  # an archive part ending this near the buffer's start hops into it
_PART_SLACK_S = 10.0  # a point this far before a part's start is still played from it
# 2.15.2 (review): a point waiting for the playing part to fetch it opens a part after this
# (its upstream stalled or reconnects; a site's recording may list it only 30-60 s later).
_PART_AHEAD_WAIT_S = 8.0
_PART_STEP_S = 6.0  # a part that broke off having brought less than this has nothing more
# 2.15: a site's recording reaching at least this far past the buffer is offered on the bar,
# and its stream joins the buffer's segment that begins this near where it stops (else VLC
# opens the buffer there, as a part's end does)
_RECORDING_MIN_S = 1.0
_JOIN_SLACK_S = 1.0
_HOLE_BACK_S = 2.0  # a seek into where it does not reach yet goes back this far before it
# ... a part of it reads on this far past the buffer's start while it is listed, so its join
# lies inside the buffer by that much (the buffer's start moves on as it evicts: 2.15 review),
# and its stop follows the buffer's start once that moved this much
_JOIN_INSIDE_S = 70.0
_JOIN_AGAIN_INTO = 2  # a join asked again lands this many segments past the buffer's first
_BACKFILL_MIN_S = 4.0  # a live playlist listing this much more than the buffer is fetched
_BACKFILL_TRIES = 40  # ... asked again on the buffer's states until it is known (a few seconds)
_BACKFILL_AHEAD_S = 600.0  # (all of it at once: it is never played on its own)
# ... joined at the buffer's segment whose first picture follows the recording's last by its
# timestamps when they run on one line (within this of a frame), and that segment lies within
# this much of where the recording ends by its dates (Twitch's are its start, to the second:
# live, an fMP4 channel's recording lay 4-5 s off by them, 2026-11-25)
_PTS_MATCH_TICKS = 9_000
_JOIN_PTS_S = 12.0
_STOP_STEP_S = 2.0
# ... and what is known of where it reaches grows with the clock past its longest step (Kick's
# lists in steps of 30-60 s; Twitch's grows as it goes)
_REACH_STEP_S = 60.0
_REACH_LAG_S = 15.0
_ARCHIVE_STEP_S = 30.0  # one that brought less than this past its point has nothing more
# VLC's clock, which moved since the open, standing still this long while VLC plays with media
# ahead and the source sending is lost (`_clock_lost`): it opens again.
_CLOCK_LOST_S = 10.0
_MEASURE_AHEAD_S = 3.0  # rate health counts only ticks with this much ahead at both ends
_RATE_GRACE_S = 2.0  # and only from this long after an open plays or VLC was at the edge
# ... or after VLC met a timestamp jump the helper left out of its timeline (2.8.8): it may wait
# the jump out, its clock standing still with media ahead. Met: within this of its position.
_BREAK_NEAR_S = 2.0
# Hold at the edge (2.8.8): VLC run dry drops pictures and sound when media comes again (and
# once lost its sound for good), and a source sending less than real time (one restarting every
# minute or two, its repeats dropped: 92% of real time) ran it dry at every restart. Once VLC
# ran dry within _HOLD_AFTER_S (a one-off hiccup stays as it was: a hold waits longer than VLC
# would), with this little ahead while the source has sent nothing for this long beyond its own
# bursts (a bursty source's wait for its next one stays as it was), VLC is paused instead,
# reported as buffering, and plays again once the source sends and that much of stay-live's
# target is ahead (at least _HOLD_MIN_S): a wait that builds the cushion, not one at each gap.
# 2026-11-22: the first time too, a silence beyond its bursts (as it sends now, not a burst
# stay-live keeps) by _HOLD_QUIET_S, that VLC had room for (_HOLD_ROOM_S, and its bursts, this
# and a second more: no hiccup at the edge), holds it once under _HOLD_EARLY_S is ahead: the
# source cannot plausibly send in time (raw TS). Seen live: the edge stood still 15 s on 10 s
# bursts with VLC 15-18 s behind; VLC ran dry and dropped sound.
_HOLD_AFTER_S = 300.0
_HOLD_AT_S = 0.6
_HOLD_QUIET_S = 1.0
_HOLD_BURSTS = 1.5  # ... beyond this many of its bursts (one still measured may be short)
_HOLD_ROOM_S = 5.0
_HOLD_EARLY_S = 2.0
_HOLD_MIN_S = 2.0
_HOLD_SHARE = 0.7  # ... of the target (a wait no longer than it must be)
# 2026-11-22 (the "scratched CD" sound, at last): after a stall the source trickled (0.2-0.5x
# real time); the hold played again at its cushion, VLC ate it and then played in fits at the
# edge, dropping sound at each restart (16, then 24 buffers). Over _HOLD_RATE_S (two of its
# bursts at least) a source sending under _HOLD_TRICKLE of real time is as good as quiet for a
# hold, and a hold plays again only once the source sends at _HOLD_FLOWING of real time, or
# _HOLD_MAX_S after it began with the cushion back (a held picture beats choppy sound, not for
# ever: then VLC plays its cushion, and is held again at the edge). After such a silence, or a
# reconnect, the source trickles until it shows real time over that window (seen live: VLC
# played the first 18 s of a reconnect's trickle in fits while the window filled).
_HOLD_RATE_S = 4.0
_HOLD_PROVE_S = 1.0  # real time is proven by what came since it sent again, over this at least
_HOLD_TRICKLE = 0.5
_HOLD_FLOWING = 0.9
_HOLD_MAX_S = 30.0
_CALM_S = 1.0  # Auto: trouble again within this is the same starvation (VLC refills, starves)
_REOPEN_HOLD_S = 5.0  # no reopen at live within this of an open (and before VLC played it)
# The tune's start (2.1, `_play_first`). A source other than HLS is held until the
# backlog it sends at connect landed: its live edge grew by at most _SETTLE_GROWTH_S over the
# last _SETTLE_S, or _SETTLE_MAX_S passed since ready.
_SETTLE_S = 1.0
_SETTLE_GROWTH_S = 2.0
_SETTLE_MAX_S = 1.5
# With nothing far enough back, a steady source starts at the oldest after this long.
_STEADY_WAIT_S = 1.0
# A start held longer than this says "Still loading…" (a bursty or HLS source, Stable).
_LOADING_AFTER_S = 1.0
# Within this long after a tune's start, a backlog step that raises the lag is part of the
# landing (raw TS whose backlog came after the hold).
_RELAND_S = 10.0
# The re-pick (2.1): within `_REPICK_S` of a tune's first
# open a dump (the edge `_REPICK_DUMP_S` up in a tick), or a backlog streamed at network speed
# (`StayLive.flooding`, 2026-11-22: 3-6x with no tick a dump), then the source flowing on at
# about real time for `_REPICK_FLOW_S` from where the arrivals peaked (a dump's fast tail is
# no flow) (`_REPICK_RATE` of it, never standing still `_REPICK_GAP_S`),
# that leaves the lag far above the target picks the start again once, as Go live would: the
# 1-stream raw-TS provider's random channel sent 2 s, then 18-22 s a moment after the open,
# then 2 s every 2 s, and the viewer sat 23 s behind for a minute (the jumps' cooldown counts
# from the tune). A burst flows at 3x and more, then stands still for most of its period: it
# never qualifies, whatever the tick it lands on or how it is spread (an unmeasured burst read
# as a backlog ran VLC dry 4-7 s). Only while VLC's clock moved within
# `_REPICK_PLAY_S` of its playing (a sparse-PCR channel's first reading comes ~2 s after it),
# with the dump's window open at least `_REPICK_S` past that playing (a
# slow open), and never later than `_REPICK_DEADLINE_S` after the open. By design it moves the
# chosen latency's exposure to a stalling source forward: the start it picks again is nearer
# the edge.
REPICK = True
_REPICK_S = 5.0
_REPICK_DUMP_S = 4.0
_REPICK_FLOW_S = 6.0
_REPICK_RATE = (0.6, 1.6)
_REPICK_GAP_S = 3.0
_REPICK_PLAY_S = 3.0
_REPICK_DEADLINE_S = 20.0
_REPICK_GAIN_S = 1.0  # (stay-live's band) the least the new start must gain, and exceed by
# The re-pick as the arrivals settle (2026-11-22, the owner's call: the picture at once, one
# skip at most, the sooner the better): settled (`StayLive.flooding` off), and since the
# arrivals' level last rose more than `_REPICK_RISE_S` (a burst's tail, a slow burst behind
# the dump) the edge moved at about real time (`_REPICK_RATE`) for the flood detector's
# window at least, never standing still more than `_REPICK_SMOOTH_S` (a burst stands still for
# most of its period). A flow in chunks (2 s every 2 s) is judged by `_REPICK_FLOW_S` as ever.
_REPICK_RISE_S = 0.5
_REPICK_SMOOTH_S = 1.0
_CRAWL_WINDOW_S = 8.0  # an HLS channel crawling at 1x for this long (counted) ...
_CRAWL_WINDOWS = 2  # ... this many times in a row plays directly (one freeze is not enough)
_FROZEN_HOLDS = 2.0  # VLC's clock still for a window and this many holds has played nothing
_ARRIVAL_S = 0.1  # the live edge moving less is no arrival (a closing segment's last frame)
# Seeks (2.1): a start without a keyframe gives way to a clean one this near the point
# asked (a forced cut's length) ...
_SEEK_REACH_S = 10.0
# ... and an intra picture's to a keyframe's at most this much further (a common keyframe
# interval).
_KEY_REACH_S = 2.0
# What a pick misses its landing by, learned per tune (2.1: a sparse-PCR channel's landings
# were each 0.1-0.7 s short; never kept with the channel): a Go
# live or a jump picked from a settled lag filter's mean is measured once VLC played it this
# long at 1x, untroubled ...
_LAND_CHECK_S = 8.0
_LAND_WEIGHT = 0.5  # ... and this share of what it missed by is learned ...
_LAND_OFFSET_MAX_S = 1.5  # ... up to this much either way
# Auto's learned target (2.1). The pipeline's VLC holds this much ahead of what it
# plays (its 300 ms of network caching, `services.vlc_profile`): VLC's headroom is less that.
_CACHING_S = 0.3
_PLAYED_MAX_S = 1.0  # a longer gap between two ticks counts as this much playing
_LOG_STEP_S = 0.5  # a learned target that moved this much since it was last said is said
# 2.13.4: stay-live's rate in the log (its nudges at INFO, each rate VLC is set to with the
# detailed log), at most this many lines a minute, then one note.
_RATE_LINES = 30
_RATE_CUT = "More of stay-live's rate lines this minute were left out."
_BURST_STEP_S = 0.5  # the helper's burst measure said as it moves this much (as LagFilter's)
# 2026-11-22: the live edge, less real time (its level), still rising over the last
# _FLOOD_WINDOW_S by more than _FLOOD_EXTRA_S (a burst at least: 2.5x real time and more), and
# that far above the highest it was in the _FLOOD_HISTORY_S before, is a connection's backlog
# still arriving (one provider hands each new connection its old buffer at network speed, 3-6x
# real time). A backlog that came at once has arrived; a source back from a stall (at live, or
# with all it owed) is only back where it was. Stay-live judges the distance once arrivals
# settle (`StayLive.flooding`).
_FLOOD_WINDOW_S = 2.0
_FLOOD_EXTRA_S = 3.0
_FLOOD_HISTORY_S = 60.0
# 2.8.5: a raw TS source that restarted within this long is steered at its restarts
# (`StayLive.junctions`, the helper's `RepeatTrimmer.extra`), what it is asked in steps of this.
_JUNCTION_RECENT_S = 180.0
_JUNCTION_STEP_S = 0.5
_JUNCTION_CHANGE_S = 1.0  # an ask moves by this much at least (or to 0): no chatter
# 2026-11-25 (ruling R21): a source that reads its prefetch pieces as they are made is held close
# to live (`StayLive.close`, `LearnedTarget.close`) at a target in force up to this, no more.
_CLOSE_MAX_S = 1.5
# 2026-11-25 (ruling R30): the statistics' "Behind the broadcaster" says nothing while the newest
# piece's date is further than this off this computer's clock (an encoder's start time, a clock
# set wrong: a figure of hours would be no latency).
_BROADCASTER_CLOCK_S = 30.0


def segment_floor_from(value: str) -> bool:
    """The burst floor switch from the environment's QITV_SEGMENT_FLOOR: off for 0, off,
    false or no (any case, spaces ignored), else on."""
    return value.strip().lower() not in ("0", "off", "false", "no")


# The burst floor (`learned_target.SEGMENT_FLOOR`, provisional): a segmented
# source never goes under its burst. QITV_SEGMENT_FLOOR=0 (or off, false, no) in the
# environment turns it off for the whole run (read once, here: an A/B switch; keep each
# channel in one arm, as a target learned without it reads high with it for hours).
SEGMENT_FLOOR = segment_floor_from(os.environ.get("QITV_SEGMENT_FLOOR", ""))
_PLAYING = PlaybackState.PLAYING.value
_PAUSED = PlaybackState.PAUSED.value


def _failure_text(kind: str, message: str) -> str:
    """A helper failure for the log (2.8.2): its kind and its fixed text, which names no URL."""
    text = str(message or "").strip().rstrip(".")
    return f"{kind}: {text[:160]}" if text else kind


class _Phase(Enum):
    IDLE = "idle"
    STARTING = "starting"  # start() waits for an earlier session to close
    WAITING = "waiting"  # the pipeline session is opening; nothing plays yet
    PIPELINE = "pipeline"  # VLC plays the loopback stream
    RECOVERING = "recovering"  # the helper died: waiting for the engine's reopen
    FALLING_BACK = "falling_back"  # direct play waits for the session to close
    DIRECT = "direct"  # VLC plays the provider URL
    REFUSED = "refused"  # the provider refused for its connection limit: nothing plays


# Phases with a stream still to open: a pause, resume or Go live is remembered for it.
_BEFORE_PLAY = (_Phase.STARTING, _Phase.WAITING, _Phase.RECOVERING)


class _Progress(NamedTuple):
    """A stretch of VLC's progress for rate health: from `start` (its counters; None until
    VLC's clock steps), at 1x or not, while VLC's clock had stepped `changes` times since the
    open."""

    at_1x: bool
    changes: int
    start: Optional[ClockMark]


class _Retry(Enum):
    LIVE = "live"  # a recovery's or the RAM ring's go live (a short landing is built)
    GO_LIVE = "go_live"  # the Go live button's, a seek to the edge (nothing is built)
    REOPEN = "reopen"  # stay-live's own reopen at live (a Go live right after it is merged)
    RESUME = "resume"
    FIRST = "first"  # the tune's first open: its start is picked again


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


# How cleanly playback starts at a segment (`Span.start_quality`), best first; a start whose
# quality is not known counts as a key.
_QUALITY_RANK = {"key": 0, "open": 1, "none": 2}

# How far back from a segment that starts without a keyframe the bar's card looks for one.
PICTURE_BACK_S = 10.0
# 2.17.11: the buffer's newest segment that starts with a picture is looked for this many
# segments back at most (`LiveSession.picture_newest`: asked every couple of seconds).
PICTURE_NEWEST_SPANS = 8


def _locate(spans: Sequence[Span], t: float) -> Optional[Span]:
    """The closed span holding `t`, clamped to the closed spans; None when there is none."""
    if not spans:
        return None
    for span in spans:
        if t < span.end:
            return span
    return spans[-1]


@dataclass(frozen=True)
class Borrowed:
    """2.9.7: a helper session another opened (a scheduled recording's), played with no
    upstream of its own: the player never closes, parks, resizes or reopens it, and calls
    `give_back()` once it lets go of it. `recording()`: its owner still records on it."""

    sid: str
    give_back: Callable[[], None]
    recording: Callable[[], bool] = field(default=lambda: False)


def _part_end_pts(own: Sequence[Span]) -> Optional[int]:
    """2.15: where a part's last segment ends by its timestamps (its first PTS on by its
    length); None when not known."""
    last = own[-1] if own else None
    if last is None or last.first_pts is None:
        return None
    return (last.first_pts + round((last.end - last.start) * 90_000)) % (1 << 33)


def _pts_step(a: int, b: int) -> int:
    step = (b - a) % (1 << 33)
    return step - (1 << 33) if step >= 1 << 32 else step


def _by_timestamps(own: Sequence[Span], live: Sequence[Span]) -> Optional[Span]:
    """2.15: the buffer's segment whose first picture comes right after a recording part's
    last by their timestamps (the same encoder's line), or None (other lines)."""
    end = _part_end_pts(own)
    if end is None:
        return None
    found = [(abs(_pts_step(end, s.first_pts)), s) for s in live if s.first_pts is not None]
    best = min(found, key=lambda pair: pair[0], default=None)
    return best[1] if best is not None and best[0] <= _PTS_MATCH_TICKS else None


def _pts_note(own: Sequence[Span], joined: Span) -> str:
    """For the log: how the two lines' timestamps lie at the join (one line, or not)."""
    end = _part_end_pts(own)
    if end is None or joined.first_pts is None:
        return ""
    return ", its timestamps %+.3f s on from the recording's" % (
        _pts_step(end, joined.first_pts) / 90_000
    )


class LiveSession(QObject):
    modeChanged = Signal(str)  # "pipeline" or "direct"; "" once a refusal stopped it
    timelineChanged = Signal(dict)
    notice = Signal(str)
    failed = Signal(str)
    released = Signal()
    recordingChanged = Signal(bool)  # 2.2: it records now, or no longer
    # (reason, path, written): a recording it started ended (LiveEngine.recordingEnded)
    recordingEnded = Signal(str, str, int)
    # 2.6: coming back to a kept buffer, it plays live; where the user was is offered:
    # (timeline second, its Unix time of day). `go_back_to` goes there.
    backOffered = Signal(float, float)
    # The channel's stream is down and opens again by itself (`services.revive`): the seconds
    # until its next try (0.0: one opens now); -1.0 once none is waited for any more.
    retrying = Signal(float)

    def __init__(
        self,
        engine: LiveEngine,
        playback: Session,
        *,
        tick_ms: int = 250,
        ready_timeout_ms: int = 6000,
        ready_max_ms: int = 15_000,
        clock: Callable[[], float] = time.monotonic,
        tuning: Optional[LiveTuning] = None,
        retry_ms: Sequence[int] = _DIRECT_RETRIES_MS,
    ) -> None:
        """`tuning`: what channels taught, shared by the players (None: nothing is kept).
        `retry_ms`: after a fallback, the waits before the direct play is tried again when it
        fails at once (a provider may count the connection just closed a while longer)."""
        super().__init__()
        self._engine = engine
        self._playback = playback
        self._clock = clock
        self._tuning = tuning
        self._channel = ""  # the current channel's key in `tuning` ("": none)
        self._memory = Tuning()  # what it taught so far
        self._ready_timeout_ms = ready_timeout_ms
        self._ready_timeout_s = ready_timeout_ms / 1000.0
        self._ready_more_ms = max(0, ready_max_ms - ready_timeout_ms)
        self._ready_timer = QTimer(self, singleShot=True)
        self._ready_timer.timeout.connect(self._on_ready_timeout)
        self._loading = False  # bytes flowed but nothing was playable: the wait was extended
        self._tick_timer = QTimer(self, interval=tick_ms)
        self._tick_timer.timeout.connect(self._tick)
        self._recovery_timer = QTimer(self, singleShot=True)
        self._recovery_timer.timeout.connect(self._on_recovery_timeout)
        self._close_timer = QTimer(self, singleShot=True)
        self._close_timer.timeout.connect(self._on_close_cap)
        self._input_timer = QTimer(self, singleShot=True)
        self._input_timer.timeout.connect(self._on_input_cap)
        self._input_open = False  # stopped direct play: libVLC may still hold the stream
        self._direct_waits = tuple(retry_ms)
        self._direct_timer = QTimer(self, singleShot=True)
        self._direct_timer.timeout.connect(self._retry_direct)
        self._direct_retries = 0  # tries a fallback's direct play has left (0: report errors)
        self._direct_at = -math.inf  # when the direct play() was last made
        # A channel that played in this tune comes back by itself (`services.revive`): whether
        # it played, whether its start allows it, a direct play's tries, one on its way, the
        # helper's `retry_at` seen last, and when the next try is due (`clock`; None: none).
        self._played = False
        self._revive_on = True
        self._revive = Revive(clock)
        self._reviving = False
        self._retry_at_seen: Optional[float] = None
        self._retry_due: Optional[float] = None
        self._limited: Optional[str] = None  # the provider's refusal (one of REFUSALS)
        # Plan 4: the tune is a link's (`start(once=True)`), and how its buffer's input failed
        # (the helper's kind, its HTTP status) for the words its failure is said in.
        self._once = False
        self._failure: tuple[str, Optional[int]] = ("", None)
        self._software = False  # hardware decoding froze this channel's picture
        self._phase = _Phase.IDLE
        self._mode = ""
        self._dead = False  # available(False): direct play for the rest of the run
        self._sid: Optional[str] = None
        self._unclosed: set[str] = set()  # closed here, not yet confirmed by the engine
        self._release_owed = False  # stop() was called: released() once nothing is open
        self._fallback_notice = ""
        self._url = ""
        self._latency = "normal"
        self._user_agent: Optional[str] = None
        self._referrer: Optional[str] = None
        self._open_args: dict[str, Any] = {}
        self._back_paused = False  # the place offered last was left paused (2.8)
        self._stay = StayLive()
        self._background = False  # a multiview tile without the focus (set_background)
        self._shrink_to: Optional[int] = None  # a smaller buffer, once it is back at live
        self._snapshot_cache: dict[str, Any] = {}
        self._ended = False  # the session's input is over: no reopen, no stay-live
        self._source_lost = False  # ended by a source failure: fall back when it runs out
        self._deferred: Optional[float] = None  # since a disk failure: act on the next state
        self._after_update: Optional[float] = None  # then seek here; None: go live
        self._paused = False
        self._rate = 1.0
        # Position: _base (the opened segment's start) + _elapsed, VLC's clock (2.1).
        self._base = 0.0
        self._elapsed = 0.0
        # 2.17.6: the buffer's segment VLC opened (None: a server part's, or none), and how far
        # its time runs ahead of its picture from there (`clock_lead`; None: not known yet)
        self._opened_seq: Optional[int] = None
        self._clock_lead: Optional[float] = None
        self._vlc = VlcClock()
        self._last_ms = 0  # VLC's last reading (0: the opened stream's clock has not moved)
        self._retry: Optional[_Retry] = None  # a reopen that could not be made yet
        self._failing_since: Optional[float] = None  # first interruption since VLC played
        self._opening = False  # inside playback.play(): its errors are retried on a tick
        self._held: Optional[float] = None  # VLC held at the edge since (`_hold_at_edge`)
        # The source reads its playlist's prefetch pieces as they are made (the helper's
        # `prefetching`, as its HLS states last said: `_follow_prefetch`).
        self._prefetching = False
        # A live site's ad break (the helper's `ad_break`): it goes on, when it ended while VLC
        # fills up again after it (None: none), and whether the hold is the break's.
        self._ad_break = False
        self._ad_over: Optional[float] = None
        self._ad_held = False
        self._froze_owed = self._sound_owed = False  # the watches' verdicts in it, owed
        self._ad_began = 0.0  # when it began
        self._ad_spent = False  # it outlasted `_AD_MAX_S`: not waited for until it ends
        # A live site's stream that was away (`_comes_back`): where its live edge stood (the
        # next start is from there on), and when it first sent again since (None: not yet).
        self._back_from: Optional[float] = None
        self._back_since: Optional[float] = None
        self._starts_from: Optional[float] = None  # the starts picked from (`_start_lags`)
        # When VLC's last two dry runs at the edge began (a hold counts as one), and whether
        # it is dry now.
        self._dry_before = self._dry_seen = -math.inf
        self._dry_now = False
        self._edge_seen: Optional[float] = None  # the live edge last seen
        self._lost_since: Optional[float] = None  # VLC's clock suspected lost since (`_clock_lost`)
        self._edge_moved = 0.0  # when it last moved (for bursts: when the last one landed)
        self._last_open = -math.inf  # when the last pipeline play() was made
        self._reopened_at = -math.inf  # when stay-live last reopened at live
        self._open_s = _OPEN_SEED_S  # VLC's open time, averaged over this object's opens
        # VLC's time to its picture (play() to its clock's start) over this object's last
        # opens, and the open still to measure (its play() time); the timed start's aim. While
        # it is measured: (when VLC's first reading was seen, the earliest start its readings
        # give so far)
        self._pictures: deque[float] = deque(maxlen=_PICTURE_N)
        self._picture_due: Optional[float] = None
        self._picture_seen: Optional[tuple[float, float]] = None
        self._aim_since: Optional[float] = None  # a timed start waits since (`_timed_start`)
        # ... for the next keyframe after this start (seq), due by then; whether VLC played at
        # live when it began; and it gave way
        self._aim_next: Optional[tuple[int, float]] = None
        self._aim_live = False
        self._aim_off = False
        # (when, VLC's media ahead) as a timed start gave way to a silence (`_note_quiet_room`),
        # and that until the open it gave way to
        self._quiet_room: Optional[tuple[float, float]] = None
        self._aim_quiet: Optional[tuple[float, float]] = None
        self._land_offset = 0.0  # what this tune's picks missed by (see _learn_landing)
        # (opened, lag predicted, the lag filter's level and marks then) of a landing measured
        self._land_check: Optional[tuple[float, float, float, tuple[int, int]]] = None
        self._opened_at: Optional[float] = None  # a pipeline play() not yet Playing
        self._ready_seen = False  # the session is ready: the start may still be held
        self._ready_at = 0.0  # when it was
        self._edges: list[tuple[float, float]] = []  # (when, live edge) while the start waits
        self._held_said = False  # "Still loading…" was said while the start waited
        self._not_live_said = 0  # 2.8.11: the answers dropped as recordings said so far
        self._reland_until = -math.inf  # a backlog step before this is part of the landing
        self._reland_edge = 0.0  # the live edge at the last tick, meanwhile
        self._repick_until = -math.inf  # a backlog step before this re-picks the tune's start
        self._repick_step: Optional[float] = None  # when the step to re-pick for began ...
        self._repick_moved = 0.0  # ... and when the edge last moved since ...
        self._repick_seen = 0.0  # ... and the last tick it was looked at
        # Where the arrivals' level (the edge less the clock) peaked since the step, (when,
        # edge), and whether the edge moved at least every `_REPICK_SMOOTH_S` since.
        self._repick_peak = (0.0, 0.0)
        self._repick_smooth = False
        self._repick_opened = -math.inf  # the tune's first open
        self._repick_playing: Optional[float] = None  # ... and when VLC first played it
        self._rewound = False  # "Rewound past the buffer" was said; VLC has not played since
        # The mean lag over the source's arrival rhythm, and the lag as shown (2.1).
        self._filter = LagFilter()
        self._settled = SettledLag()
        self._forget_restarts()  # 2.8.5: the source's restarts, what its helper was asked
        self._was_stalled = False  # the source had stalled at the last tick
        # Rate health: VLC's progress at stay-live's rates other than 1x (see _check_rate).
        self._health = RateHealth()
        self._crawl = RateHealth(_CRAWL_WINDOW_S, windows=_CRAWL_WINDOWS)  # HLS at 1x
        # (wall, media ahead, position) at the last tick
        self._rate_mark: Optional[tuple[float, float, float]] = None
        self._progress: Optional[_Progress] = None  # VLC's progress counted since
        self._rate_from: Optional[float] = None  # counted from here (after an open plays)
        # Auto latency (2.1): the channel's learned target, as stay-live steers by it
        # (`SteeredTarget`), and what is fed to it (see `_feed_learned`).
        self._learned: Optional[LearnedTarget] = None
        self._steered = SteeredTarget()
        self._steer_burst: Optional[float] = None  # the burst it was last steered for
        self._stall_on = False  # the stall bound passed: a stall is in progress ...
        self._stall_counted = False  # ... told to the learned target (`stalled()`) ...
        self._stall_low = math.inf  # ... the least headroom VLC had since it began ...
        self._stall_dry = False  # ... and whether VLC ran dry meanwhile
        self._dry_at: Optional[float] = None  # when VLC was last seen dry at the live edge
        self._headroom: Optional[float] = None  # VLC's headroom on the last tick
        self._fed_at: Optional[float] = None  # the last tick fed to the learned target
        # (target, need, burst) last said at INFO
        self._said: Optional[tuple[float, float, float]] = None
        # 2.13.4: stay-live's nudge as last said ((its peak, since when): `_say_nudge`), the
        # burst it counts and the one the helper measures as last said (`_say_burst`), and
        # this minute's rate lines.
        self._nudge_said: Optional[tuple[float, float]] = None
        self._burst_said: Optional[float] = None
        self._measured_said: Optional[float] = None
        # The live edge's level as it arrived, (when, edge less when), for `_flooding`; and
        # when the source last sent again after a silence, and the last tick's quiet, for the
        # hold's trickle (`_hold_at_edge`).
        self._arrived: deque[tuple[float, float]] = deque()
        self._forget_holds()
        self._rate_minute, self._rate_lines = -1, 0
        self._troubled_at: Optional[float] = None
        self._cushion = 0.0  # the largest lag at the live edge since the tune (or the target)
        self._cushion_room = 0.0  # and the most media VLC had ahead of it there (`_ran_out`)
        # 2.2: the recording under way (its id at the engine) and since when (the clock's);
        # every recording started whose end the engine has not told yet.
        self._recording: Optional[str] = None
        self._recording_since: Optional[float] = None
        self._recording_path: Optional[str] = None  # 2.9.7: its file
        self._recordings: set[str] = set()
        # 2.6, kept buffers: a parked session to take back at the next begin (`start(kept=)`),
        # its resume on its way, what was kept playing without its stream (the resume
        # failed), Go live waiting for a resume, and this tune took a kept buffer back.
        self._kept: Optional[KeptRing] = None
        self._borrowed: Optional[Borrowed] = None  # 2.9.7: a session another opened (`start`)
        self._resuming = False
        self._kept_only = False
        self._live_after_resume = False
        self._back: Optional[Where] = None  # where the user was in a kept buffer taken back
        # A resume that did not come in time (what was kept plays): should its run come
        # after all, it plays live and where the user was is offered, unless they moved.
        self._late: Optional[Where] = None
        self._aside: Optional[Where] = None  # where the user was when its player was set aside
        # 2.7: the server part (the channel's own server window, before the buffer), whether
        # its helper said ready, and whether VLC plays it.
        self._part: Optional[ServerPart] = None
        # 2.9: AI captions read ahead of the picture; while they are on, stay-live holds the
        # picture at least this far behind the live edge (`set_caption_floor`), and the
        # picture waits once to get there (`_caption_wait`: armed at the floor's rise and at
        # each landing, held since then).
        self._caption_floor = 0.0
        self._caption_armed = False
        self._caption_held: Optional[float] = None
        # 2.13.1: the armed wait is for the floor whole (a raise asked so: `set_caption_floor`)
        self._caption_whole = False
        self._part_ready = False
        self._in_part = False  # also while a new part is on its way to replace one VLC played
        self._part_playing = False  # VLC plays `_part` itself
        # On a provider with one stream, the live upstream parks for the part (`one_stream`):
        # parked for it, and the point a part waits to open at until the park is confirmed.
        self._one_stream = False
        self._live_parked = False
        self._part_pending: Optional[float] = None
        # The newest point asked while a part is on its way (it opens one part at a time), and
        # a closed part whose connection a provider with a limit must see closed first.
        self._part_next: Optional[float] = None
        # 2.15.2: a point a step asked that the playing part does not hold that way yet, within
        # what it fetches ahead, and the step's [lo, hi): played once it came (`_play_ahead`),
        # never a part anew.
        self._part_ahead: Optional[tuple[float, float, float]] = None
        self._ahead_until = 0.0  # (review) when such a wait opens a part instead (`_ahead_late`)
        # 2.8.12, one stream: a closed part whose close is not confirmed yet; the parked live
        # upstream resumes only then (`_resume_owed`), as a new part opens only then.
        self._resume_held: Optional[str] = None
        self._resume_owed = False
        self._part_closing: Optional[str] = None
        self._resume_retried = False  # a refused resume after a part was tried again
        self._part_retry_ms = 3000  # a refused part is tried once more after this (tests: 0)
        self._part_tries = 0  # opens of the server part the user asked for (a retry counts)
        self._part_again: Optional[float] = None  # a refused part's point, opened again soon
        self._part_resuming = False  # the live upstream parked for a part is opening again
        self._archive: Optional[ArchiveRoute] = None  # the parts are a provider archive's
        # 2.15: the site's recording of the running broadcast (Kick, Twitch), while the channel
        # plays, and where a recording part's stream goes on into the buffer (timeline s)
        self._site_rec: Optional[RecordingRoute] = None
        self._starts = 0  # tunes so far (2.15: a restart asks the site's recording afresh)
        self._join_at: Optional[float] = None
        self._site_reach: Optional[float] = None  # the Unix second its listing reaches, as known
        self._joined: Optional[tuple[str, int]] = None  # the join asked: (its part, the segment)
        # ... and how far that segment begins from where the part ends (its picture is there
        # as the stream's clock runs on from the part's end: the flip moves the position by it)
        self._join_shift = 0.0
        self._reach_at = 0.0  # when `_site_reach` was learned (Unix s: it grows from there)
        self._stop_sent = 0.0  # the stop a recording part was given last (the buffer's start)
        # where the recording's timestamps put it against its dates (`_place_recording`)
        self._rec_shift = 0.0
        # 2.15 (Kick): what the live playlist still listed from before the buffer's start at
        # the tune, fetched in the background (a server part never played on its own): the
        # recording joins it where it ends, and it joins the buffer; its own join, as asked.
        self._backfill: Optional[ServerPart] = None
        self._bf_join: Optional[tuple[int, float, float]] = None  # (seq, shift, its end)
        self._join_backfill = False  # the recording part joins the backfill, not the buffer
        self._bf_tries = 0  # states left in which the backfill may still open (`_open_backfill`)
        self._said_scheme: Optional[str] = None  # 2.7.1: the session whose scheme the log said
        self._from_kept = False
        self._disk_failures = 0  # of the kept buffer taken back, this tune: a second starts afresh
        # Where a session with kept history goes when it is let go otherwise than by `park`
        # (a fallback, a refusal): the players' registry (`set_keeper`); None: it closes.
        self._keeper: Optional[Callable[[KeptRing], None]] = None
        self._on_disk = False  # the buffer is on disk (not moved to memory by a disk failure)
        self._wall: Callable[[], float] = time.time  # the time of day the parts are placed by
        self._wire_engine(engine, connect=True)
        playback.stateChanged.connect(self._on_state)
        playback.ended.connect(self._on_interrupted)
        playback.errorOccurred.connect(self._on_error)
        playback.inputEnded.connect(self._on_input_ended)
        playback.pictureFroze.connect(self._on_picture_froze)
        playback.soundLost.connect(self._on_sound_lost)

    def _wire_engine(self, engine: LiveEngine, *, connect: bool) -> None:
        for signal, slot in (
            (engine.available, self._on_available),
            (engine.sessionReady, self._on_ready),
            (engine.sessionUpdated, self._on_updated),
            (engine.sessionFailed, self._on_failed),
            (engine.sessionEnded, self._on_ended),
            (engine.sessionClosed, self._on_closed),
            (engine.recordingEnded, self._on_recording_ended),
            (engine.sessionParked, self._on_closed),  # its upstream closed: as a close is
            (engine.sessionResumed, self._on_resumed),
        ):
            if connect:
                signal.connect(slot)
            else:
                signal.disconnect(slot)

    # ---- public ------------------------------------------------------------------------
    @property
    def mode(self) -> str:
        """The current channel's mode once it plays, "pipeline" or "direct"; else ""."""
        return self._mode

    def is_pipeline(self) -> bool:
        return self._mode == "pipeline"

    def source_kind(self) -> str:
        """What the helper reads for the channel playing through it (2.3, the statistics):
        "ts", "hls" or "fmp4" (HLS of fragmented MP4, remuxed to TS); "" while it plays
        directly or has not answered."""
        if self._mode != "pipeline":
            return ""
        snapshot = self._snapshot()
        if snapshot.get("fmp4") is True:
            return "fmp4"
        if snapshot.get("hls") is True:
            return "hls"
        return "ts" if snapshot.get("answered") is True else ""

    @property
    def no_rewind_reason(self) -> str:
        """What a rewind says while the channel plays directly: `CRAWLING` when VLC crawled
        through the time-shift buffer on it (now, or within the day), else `UNAVAILABLE`."""
        return CRAWLING if self._memory.direct else UNAVAILABLE

    def engine_shut_down(self) -> None:
        """The engine was shut down, which no signal tells: count it gone for this run.

        Nothing it held is open any more, so a stop's wait for its close ends now (without
        the close-cap warning); later starts play directly until `use_engine()`. A recording
        ended with it (the helper's shutdown closed its file), unannounced.
        """
        self._recordings.clear()
        self._on_available(False)

    def use_engine(self, engine: LiveEngine) -> None:
        """Drive `engine` (a restart after a shutdown) from the next start; before its start()."""
        if engine is not self._engine:
            self._wire_engine(self._engine, connect=False)
            self._engine = engine
            self._wire_engine(engine, connect=True)
        self._dead = False

    def start(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        verify_ssl: bool,
        latency: str,
        user_agent: Optional[str],
        disk: bool,
        max_bytes: int,
        ram_bytes: Optional[int] = None,
        channel: str = "",
        referrer: Optional[str] = None,
        kept: Optional[KeptRing] = None,
        one_stream: bool = False,
        https_first: bool = False,
        max_height: Optional[int] = None,
        borrowed: Optional[Borrowed] = None,
        revive: bool = True,
        once: bool = False,
        radio: bool = False,
    ) -> None:
        """`ram_bytes`: the memory a disk buffer that fails goes on in (the helper's default
        when None). `channel`: the channel's key in the tuning store ("": nothing kept).
        `referrer`: the channel's M3U http-referrer, for a direct play (`headers` carry it to
        the helper as Referer). `kept` (2.6): the channel's parked session, taken back where
        the user was (`_resume_kept`) instead of a new one; one with nothing left starts
        afresh. `one_stream` (2.7): the provider leaves no second stream, so the live
        upstream parks while a server part plays and resumes after it. `https_first` (2.7.1):
        every stream the helper opens for it, a server part's
        and a resume's too, is asked over HTTPS first (a direct play stays as given).
        `max_height` (2.8, the live ⚙): every stream the helper opens for it plays an HLS
        master's best variant of at most that many lines, and the channel keeps it (0: the
        best again); None: the cap the channel kept, if any. `borrowed` (2.9.7): another's
        session that already reads the channel (a scheduled recording's) plays instead of a
        new one: no upstream opens; should it fail, the picture fails (`LENT_ENDED`), never
        plays the channel directly (that would be a second stream). `revive` False: a direct
        play that ends or fails is the caller's, as before (an STB portal's channel, whose link
        is made again instead). `once` (plan 4, a link of Network streams that no configured
        provider owns): its direct play after its buffer is tried once, never again after a
        quick failure, and its source asks a refused reconnect no more: no closed connection
        of a provider is waited out there. `radio` (2.14): a radio list's station: every
        stream the helper opens for it reads its sound and names its songs (`stream_title`)."""
        self.stop()
        self._site_rec = None  # (2.15: the new channel's is asked of its site as it plays)
        self._starts += 1
        self._played, self._revive_on, self._once = False, revive, once
        self._failure = ("", None)
        self._revive.reset()
        self._kept = kept
        self._borrowed = borrowed
        self._one_stream = one_stream and borrowed is None  # never parks another's upstream
        self._resuming = self._kept_only = self._live_after_resume = self._from_kept = False
        # 2.8.12: an earlier channel's part resuming (a refusal of this tune was taken for its)
        # and its dry runs at the edge (this one's first gap was held) are not this one's.
        self._part_resuming = False
        self._resume_held, self._resume_owed = None, False
        self._dry_before = self._dry_seen = -math.inf
        self._dry_now = False
        self._forget_holds()
        self._back = self._late = None
        self._disk_failures = 0
        self._on_disk = disk
        self._url, self._user_agent, self._referrer = url, user_agent, referrer
        self._channel = channel
        memory = self._tuning.get(channel) if self._tuning is not None else None
        self._memory = memory or Tuning()
        if max_height is not None and max(0, max_height) != self._memory.max_height:
            self._memory = dataclasses.replace(self._memory, max_height=max(0, max_height))
            if self._tuning is not None:
                self._tuning.remember(channel, self._memory)
        self._software = self._memory.software
        self._latency = latency if latency in LATENCIES else "normal"
        self._prefetching = False  # the tune's source says so in its states
        self._learned = self._new_learned() if self._latency == AUTO else None
        self._steered, self._steer_burst = SteeredTarget(), None
        self._troubled_at = None
        self._forget_feed()
        self._said = None
        self._cushion = self._cushion_room = 0.0
        self._repick_until, self._repick_step = -math.inf, None
        self._land_offset, self._land_check = 0.0, None  # each tune's own, never the channel's
        self._shrink_to = None
        self._open_args = {
            "headers": dict(headers),
            "verify_ssl": verify_ssl,
            "disk": disk,
            "max_bytes": max_bytes,
        }
        if ram_bytes is not None:
            self._open_args["ram_bytes"] = ram_bytes
        if https_first:
            self._open_args["https_first"] = True
        if once:
            self._open_args["once"] = True  # its source asks a refused reconnect no more
        if radio:
            self._open_args["radio"] = True  # 2.14: a station's sound, and its songs
        if self._memory.max_height > 0:
            self._open_args["max_height"] = self._memory.max_height
        self._stay = StayLive(self._latency)
        self._nudge_said = None  # a nudge of the tune before ended with it
        self._stay.set_background(self._background)  # a multiview tile without the focus
        self._stay.jump_lag = self._jump_lag  # where a jump to live would land
        if self._memory.rate_locked:
            self._stay.lock_rate()  # VLC could not play it at another rate before
        self._health = RateHealth()
        self._crawl = RateHealth(_CRAWL_WINDOW_S, windows=_CRAWL_WINDOWS)
        self._snapshot_cache = {}
        self._ended = self._source_lost = self._paused = False
        self._limited = None
        self._deferred = None
        self._after_update = self._retry = self._failing_since = None
        self._end_aim()
        self._picture_due = self._quiet_room = self._aim_quiet = self._picture_seen = None
        self._edge_seen = None
        self._reopened_at = -math.inf
        self._filter = LagFilter()  # a new source: its burst too is known afresh
        self._burst_said = self._measured_said = None
        self._arrived.clear()
        self._forget_restarts()
        self._settled.reset()
        self._was_stalled = False
        self._rewound = False
        self._base = self._elapsed = 0.0
        self._opened_seq = self._clock_lead = None
        self._last_ms = 0
        self._vlc = VlcClock()  # a new channel: its clock's cadence is learned afresh
        self._vlc.restart(self._clock())
        self._set_rate(1.0)  # every channel starts at normal speed
        if self._unclosed or self._input_open:
            self._phase = _Phase.STARTING  # after the earlier upstream closed (released)
            return
        self._begin()

    def stop(self) -> None:
        """Stop playback and close the session; `released()` follows (see the docstring). A
        recording stops and keeps its file (`recordingEnded` follows)."""
        self._halt(park=False)

    def set_keeper(self, keeper: Optional[Callable[[KeptRing], None]]) -> None:
        """Where a buffer with kept history goes when the session lets go of it otherwise than
        by `park()`: a fallback to direct play or a refusal after a resume (2.6). None (the
        default): it closes, as any session does."""
        self._keeper = keeper

    def keepable(self) -> bool:
        """It plays a channel with a key from its time-shift buffer (or takes a kept one back,
        still waiting for its new run), something is buffered and nothing records: leaving it
        can keep the buffer (2.6, `park`)."""
        taking_back = self._phase is _Phase.WAITING and self._from_kept
        return (
            (self._phase is _Phase.PIPELINE or taking_back)
            and self._sid is not None
            and bool(self._channel)
            and self._recording is None
            and self._borrowed is None  # 2.9.7: another's goes back, never kept
            and bool(self._engine.spans(self._sid))
        )

    def park(self) -> Optional[KeptRing]:
        """Leave the channel, keeping its buffer (2.6): the helper closes its upstream and
        keeps the session; `released()` follows once that upstream is closed (as a stop's
        close). Returns what to take it back with (`start(kept=...)`), where the user was in
        it included; when it is not `keepable()`, it stops as `stop()` and returns None. A
        kept buffer still waiting to be taken back (an earlier stream still closing) comes
        back as it was."""
        pending, self._kept = self._kept, None
        if pending is not None:
            self.stop()
            return pending
        if not self.keepable():
            self.stop()
            return None
        assert self._sid is not None
        kept = KeptRing(self._sid, self._channel, self._on_disk, self._where())
        if kept.disk:  # 2.6: a later helper takes it back there too
            self._engine.note_where(self._sid, where_dict(kept.where))
        self._halt(park=True)
        return kept

    def _where(self) -> Where:
        """Where the user is: at the live edge (playing, stay-live there), else a position,
        paused or not."""
        if not self._paused and self._stay.mode is Mode.LIVE:
            return Where(None, False)
        return Where(self._advance(), self._paused)

    def _halt(self, *, park: bool) -> None:
        """Stop playback; the session closes, or parks (2.6); a server part closes."""
        self._forget_retry()
        self._caption_held, self._caption_armed = None, False
        self._end_recording()
        self._close_part(resume=False)
        self._close_backfill()
        self._live_parked = False
        pending, self._kept = self._kept, None
        if pending is not None:
            self._engine.close_session(pending.sid)  # never taken back: it goes
        if self._phase is _Phase.IDLE:
            self._give_back()  # 2.9.7: one still to play goes back too
            return
        if self._learned is not None:
            self._learn(learned_only=True)  # what the tune learned, for the next one
        direct = self._phase is _Phase.DIRECT
        self._stop_timers()
        self._phase = _Phase.IDLE
        self._mode = ""
        sid, self._sid = self._sid, None
        self._resuming = self._kept_only = self._live_after_resume = False
        self._late = None
        self._playback.stop()
        if self._borrowed is not None:
            self._give_back()  # 2.9.7: another's session: it stays open, nothing to wait for
        elif sid is not None:
            if park:
                self._engine.park_session(sid)
                self._await_close(sid)  # "parked" answers as "closed" does
            else:
                self._close(sid)
        if direct and self._playback.holds_input():
            # libVLC ends its input on a worker: the provider connection may outlive stop().
            self._input_open = True
            self._input_timer.start(_CLOSE_CAP_MS)
        self._release_owed = True
        if not self._unclosed:
            self._all_closed()

    def toggle_pause(self) -> None:
        self._late = None  # the user picked where to be
        if self._phase is _Phase.DIRECT:
            self._playback.toggle_pause()
            return
        playing = self._phase is _Phase.PIPELINE
        if not playing and self._phase not in _BEFORE_PLAY:
            return
        self._held, self._ad_held = None, False  # the viewer's pause or play from here
        self._caption_held = None  # (the AI captions' wait too: PlaybackSession's pause is it)
        if not self._paused:
            # From any mode, stay-live's own nudge or catch-up included: paused at 1x,
            # time-shifted; 2.15: at a speed the viewer chose, at that speed (it plays on so,
            # in the buffer and in a server part). Before ready or while recovering it is
            # remembered: the stream that opens next is paused.
            self._paused = True
            self._end_picture()  # a pause ends the look (an open paused before it played: none)
            if self._aim_since is not None and self._retry in (_Retry.GO_LIVE, _Retry.REOPEN):
                # A Go live waiting for its moment: the pause holds the picture the viewer saw
                # (review M4: the wait went on and opened at live under the pause).
                self._retry = None
                self._end_aim()
            self._stay.user_paused()
            self._set_rate(self._stay.chosen_rate)
            _LOG.info("Paused (%gx).", self._rate)  # (2.15: which speed a pause keeps)
            if playing:
                self._playback.set_paused(True)
            return
        self._paused = False
        if self._phase in (_Phase.STARTING, _Phase.WAITING):
            self._stay.user_go_live()  # nothing played yet, so nothing was time-shifted
        _LOG.info("Playing on (%gx).", self._stay.chosen_rate)
        if not playing or self._deferred is not None:
            return  # the stream that opens next plays
        position = self._advance()
        if not self._in_part and position < self._buffer_start() - _EXPIRED_S:
            self._reopen_at_position()  # the ring evicted it during the pause
        else:
            self._playback.set_paused(False)

    def seek_to(self, t: float) -> None:
        self._seek(t)
        self._said_where()

    def _said_where(self) -> None:
        """A seek's new position goes to the bar at once: else it draws the old one until
        the next tick (the knob jumped back and forth)."""
        if self._phase is _Phase.PIPELINE:
            self._emit_timeline()

    def _seek(self, t: float, *, lo: float = -math.inf, hi: float = math.inf) -> None:
        """Seek to `t`, opening a segment that starts in [`lo`, `hi`) (a step's direction)."""
        self._late = None
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return
        snapshot = self._snapshot()
        t = self._past_hole(snapshot, t)
        before = t < self._buffer_start(snapshot)
        offered = self._part is not None or self._archive is not None or self.server_window() > 0.0
        if before and offered and self._one_stream and self._recording is not None:
            self.notice.emit(PART_RECORDING)  # 2.7: its one stream records: no part
        elif before and offered:
            self._seek_part(t, lo=lo, hi=hi)  # 2.7: what the channel's server keeps
            return
        self._leave_part()  # within the buffer: never the server's again
        parts = live_parts.from_state(snapshot.get("parts"))
        # Only the newest part ends at the edge (2.6): an older one's end is not live.
        newest = not parts or live_parts.index_of(parts, t) == len(parts) - 1
        if newest and t >= self._live_edge(snapshot) - self._target(snapshot):
            # At the edge: not a segment back, and back to LIVE.
            self._go_live(unpause=False, merge=True)
            return
        if self._deferred is not None:
            self._after_update = t  # the spans still describe the lost disk ring
            return
        span = self._seek_start(t, lo=lo, hi=hi)
        if span is None:  # nothing buffered yet (or nothing that way)
            return
        self._stay.user_seeked_back()
        self._open_at(span.seq)

    def seek_relative(self, dt: float) -> None:
        """A step back or on (←/→): it opens a segment starting before where it plays, or
        after it (a keyframe after the point asked could take a step back to where it played,
        again and again)."""
        position = self._asked_point()
        if dt < 0:
            self._seek(position + dt, hi=position)
        elif dt > 0:
            self._seek(position + dt, lo=position + 1e-6)
        self._said_where()

    def _asked_point(self) -> float:
        """Where a step counts from: the point a server part on its way (or waiting) was
        asked for (2.7: a held ← goes on back from there), else the position."""
        point = self._part_point()
        return point if point is not None else self.position()

    def _part_point(self) -> Optional[float]:
        """The point a server part on its way (or waiting to open) was asked for (2.7; 2.15.2:
        or the playing part is to fetch, `_part_ahead`); None without one."""
        part = self._part
        for point in (
            self._part_ahead[0] if self._part_ahead is not None else None,
            self._part_next,
            part.asked if part is not None and not part.played else None,
            self._part_pending,
            self._part_again,
        ):
            if point is not None:
                return point
        return None

    def go_live(self) -> None:
        """The Go live button: back to the live edge at 1x, playing (not paused). While a
        kept buffer plays without its stream (2.6), the channel is tried again first; after
        its disk failed twice, it starts afresh (the helper's own memory fallback). One played
        before its channel came back goes live once the new run comes (2.8)."""
        if self._live_parked and self._sid is not None and self._phase is _Phase.PIPELINE:
            # 2.7: a live upstream parked for a server part opens again; live once its new
            # run comes (as a kept buffer's), not at the parked ring's stale edge.
            self._close_part(resume=False)
            self._resuming = self._live_after_resume = True
            self._resume_parked()
            return
        self._close_part()  # 2.7: the server part goes
        if (
            self._resuming
            and self._from_kept
            and self._sid is not None
            and self._phase is _Phase.PIPELINE
        ):
            # 2.8: a kept buffer played from where it was (`go_back_to`) before its channel
            # came back: live once the new run comes, not at the old run's stale edge.
            self._live_after_resume = True
            self._late = None
            return
        if self._kept_only and self._sid is not None and self._phase is _Phase.PIPELINE:
            if self._disk_failures >= 2:
                self._start_afresh()
                return
            self._kept_only = False
            self._resuming = self._live_after_resume = True
            self._late = None
            self._send_resume(self._sid)
            return
        self._go_live(unpause=True, merge=True)

    def _go_live(
        self,
        *,
        unpause: bool,
        reopen: bool = False,
        merge: bool = False,
        build: Optional[bool] = None,
    ) -> None:
        """Reopen at the live target behind the edge, at 1x; a paused one stays paused.
        `reopen`: stay-live's own, far behind. `merge` (the Go live button, a seek to the
        edge): within `_REOPEN_HOLD_S` of stay-live's reopen nothing more opens (it is at
        live already: one open, not two). A recovery or the RAM ring's reopen always opens.
        Stay-live hears where an open landed (`StayLive.landed`); `build` (default: neither
        `reopen` nor `merge`) whether a shortfall then is missing room, built once: a
        recovery's or the RAM ring's fresh buffer may hold little, while Go live and a jump
        pick at the target in a full one. On a source held close to live Go live and a jump
        time their start (`_timed_start`, 2026-11-25): one that waits for its moment is
        looked at again on each tick and state, the picture playing on meanwhile."""
        build = not (reopen or merge) if build is None else build
        landing: Optional[float] = None
        merged = False
        try:
            if unpause and self._phase in _BEFORE_PLAY:
                self._paused = False  # remembered: the stream that opens next plays, live
            if self._phase is _Phase.PIPELINE:
                if unpause:
                    self._paused = False
                if self._deferred is not None:  # stale spans: the RAM ring's next state does
                    self._after_update = None
                    return
                if self._source_lost:
                    self._fall_back(LOST)  # nothing newer is buffered: play the channel
                    return
                self._advance()
                self._set_rate(1.0)
                if (
                    merge
                    and not self._paused
                    and self._stay.mode is Mode.LIVE
                    and self._retry is None
                    and self._clock() - self._reopened_at < _REOPEN_HOLD_S
                ):
                    merged = True
                    return  # stay-live reopened at live a moment ago
                # A pick from a lag filter that settled since it last started afresh misses by
                # its own error only: what it misses is learned.
                filtered = not self._was_stalled and self._filter.settled(self._clock())
                if self._aiming(build=build):  # a source held close to live: when, not which
                    pick = self._timed_start(self._snapshot())
                    if pick is None and self._aim_off:
                        pick = self._live_start()  # the wait gave way: today's pick, now
                else:
                    pick = self._live_start()
                if pick is None or not self._open_at(pick[0]):
                    # The tick tries again, as the same kind of open.
                    retry = _Retry.LIVE if build else _Retry.GO_LIVE
                    self._retry = _Retry.REOPEN if reopen else retry
                else:
                    landing = pick[1] - self._aim(self._snapshot())
                    if reopen:
                        self._reopened_at = self._clock()
                    if filtered:
                        marks = self._filter_marks()
                        level = self._filter.level()
                        self._land_check = (self._clock(), pick[1], level, marks)
        finally:
            # Always, so StayLive's edge-triggered reopen re-arms; but a pause that was kept
            # stays time-shifted: only the Go live button (it unpaused) returns to LIVE. At live
            # a chosen speed ends (2.15: a paused seek to the edge, a part's fallback, ...).
            if self._paused:
                self._stay.user_paused(keep_speed=False)
            else:
                self._stay.user_go_live(keep_landing=merged)  # nothing opened: it stays
                if landing is not None:
                    self._stay.landed(landing, build=build)
                    self._arm_caption_wait()

    def set_speed(self, rate: float) -> None:
        if self._phase is not _Phase.PIPELINE or rate <= 0 or self._stay.mode is Mode.LIVE:
            return  # at the edge, stay-live owns the rate
        self._advance()  # the time so far counts at the old rate
        self._set_rate(rate)
        self._stay.user_speed(rate)

    def set_latency(self, name: str) -> None:
        if name not in LATENCIES:
            return
        self._latency = name
        self._stay.set_latency(name)
        self._hold_close()
        if name != AUTO:
            if self._learned is not None:
                self._learn(learned_only=True)  # what it learned so far stays the channel's
            self._learned = None
        elif self._learned is None:
            self._learned = self._new_learned()  # where the channel left it
            self._steered, self._steer_burst = SteeredTarget(), None
            self._forget_feed()

    def set_background(self, background: bool) -> None:
        """A multiview tile without the focus (2.2): muted and small, it plays at 1x and
        stay-live only goes live far behind (a rate it had is set back to 1x at once); with
        the focus it steers again. It holds for the tunes that follow, until changed. A
        speed the user chose (time-shifted, catching up) is left alone."""
        self._background = background
        self._stay.set_background(background)
        if background and self._rate != 1.0 and self._stay.mode is Mode.LIVE:
            self._set_rate(1.0)

    def resize(self, max_bytes: int) -> None:
        """A memory buffer's size from now on (2.2, the multiview: the focused tile's grows to
        the memory per stream, the others' shrink): the running session's at once (a smaller
        one lets its oldest minutes go), and a session reopened later. A disk buffer keeps
        the user's size. A smaller buffer waits while it plays behind live (paused, rewound
        or catching up): what it plays stays until it is back at live (`_tick`)."""
        if max_bytes <= 0 or self._open_args.get("disk"):
            return
        size = int(max_bytes)
        current = self._open_args.get("max_bytes")
        if self._sid is not None and isinstance(current, int) and size < current:
            if self._away_from_live():
                self._shrink_to = size
                return
        self._shrink_to = None
        self._open_args["max_bytes"] = size
        if self._sid is not None and self._borrowed is None:  # 2.9.7: never another's
            self._engine.resize_session(self._sid, size)

    def _away_from_live(self) -> bool:
        """It plays away from the live edge by the user's choice: paused, or time-shifted."""
        return self._paused or self._stay.mode is not Mode.LIVE

    def buffered_range(self) -> tuple[float, float]:
        """The buffered timeline seconds, from the oldest point to the live edge."""
        if self._phase is not _Phase.PIPELINE:
            return (0.0, 0.0)
        snapshot = self._snapshot()
        return (self._buffer_start(snapshot), self._live_edge(snapshot))

    def _keep_heights(self, snapshot: Mapping[str, Any]) -> None:
        """The channel's picture sizes (2.8), kept with what it taught when they change: the
        ⚙ lists them where no helper state names them (`known_sizes`)."""
        heights = snapshot.get("heights")
        if not isinstance(heights, list) or len(heights) < 2:
            return
        found = tuple(int(h) for h in heights if type(h) is int)
        if found == self._memory.heights:
            return
        self._memory = dataclasses.replace(self._memory, heights=found)
        if self._tuning is not None and self._channel:
            self._tuning.remember(self._channel, self._memory)

    def channel_key(self) -> str:
        """The key of the channel it plays (its tuning store's; "": none)."""
        return self._channel

    def known_sizes(self) -> Optional[dict]:
        """The channel's picture sizes as it kept them (2.8: two or more), and the cap its
        streams open with; the playing one is not known here. None: none kept."""
        heights = list(self._memory.heights)
        if len(heights) < 2:
            return None
        return {"heights": heights, "height": 0, "max_height": self.max_height()}

    def max_height(self) -> int:
        """The size cap the channel's streams open with (2.8, the live ⚙; 0: their best)."""
        return int(self._open_args.get("max_height", 0)) if self._open_args else 0

    def server_window(self) -> float:
        """How many seconds the channel's own server keeps beyond the buffer (2.7): its HLS
        playlist's window back from now, less the time since the buffer's start (a kept
        buffer's gaps included: they have no width on the timeline), when that is
        `WINDOW_MIN_S` or more; else 0.0. 2.9.7: 0.0 on a borrowed session: a part would be a
        stream of the channel beside the recording's, which no budget slot counts. 2.15: a
        site's recording of the running broadcast (`set_site_recording`) reaches back to the
        broadcast's start: from the buffer's start, by its dates, to the recording's."""
        if self._phase is not _Phase.PIPELINE or self._borrowed is not None:
            return 0.0
        snapshot = self._snapshot()
        route = self._site_rec
        if route is not None:
            begins = self._date_at(snapshot, self._buffer_start(snapshot))
            beyond = begins - route.start if begins is not None else 0.0
            return beyond if beyond >= _RECORDING_MIN_S else 0.0
        window = _number(snapshot.get("window_s"))
        if snapshot.get("hls") is not True or window <= 0.0:
            return 0.0
        parts = live_parts.from_state(snapshot.get("parts"))
        now = self._wall()
        start = live_parts.wall_at(
            parts, self._buffer_start(snapshot), live_edge=self._live_edge(snapshot), now=now
        )
        beyond = window - (now - start)
        return beyond if beyond >= WINDOW_MIN_S else 0.0

    def in_server_part(self) -> bool:
        """VLC plays the server part, before the buffer (2.7)."""
        return self._in_part

    def starts(self) -> int:
        """2.15: how many times it started a channel (each start forgets the site's recording:
        a reopen asks it afresh)."""
        return self._starts

    def set_site_recording(self, route: Optional[RecordingRoute]) -> None:
        """2.15: the channel's site keeps the running broadcast's recording (`route`; None:
        it keeps none): a rewind past the buffer plays it (the bar reaches the broadcast's
        start), placed by its pieces' dates on the buffer's, and playing forward goes on from
        it into the buffer as one stream. It stands while this channel plays (a new tune
        forgets it); a provider's archive or the channel's own server window give way."""
        self._site_rec = route
        self._site_reach = route.until if route is not None else None
        self._reach_at = self._wall()
        self._rec_shift = 0.0
        if route is not None:
            _LOG.info("The site keeps the running broadcast: rewind reaches its start.")
            self._bf_tries = _BACKFILL_TRIES
            self._open_backfill(route)
        if self._phase is _Phase.PIPELINE:
            self._emit_timeline()

    def _past_hole(self, snapshot: Mapping[str, Any], t: float) -> float:
        """2.15: a seek to where the site's recording does not reach yet (right after a tune,
        before the buffer) lands where something is: going back, just inside the recording's
        newest piece; going on, at the buffer's start. Nothing waits in that stretch."""
        reach = self._recording_reach(snapshot)
        start = self._join_target()
        if reach is None or not reach <= t < start:
            return t
        return reach - _HOLE_BACK_S if t < self.position() else start

    def _recording_reach(self, snapshot: Mapping[str, Any]) -> Optional[float]:
        """2.15: where the site's recording reaches on the timeline (None: not known): as
        last known, growing with the clock past the longest step its site lists in
        (`_REACH_STEP_S`; Kick's grows in steps of up to a minute)."""
        route = self._site_rec
        if route is None or self._site_reach is None:
            return None
        step = _REACH_STEP_S if route.steps else _REACH_LAG_S
        grown = max(0.0, self._wall() - self._reach_at - step)
        return self._t_of_date(snapshot, self._site_reach + grown)

    def _date_offset(self, snapshot: Mapping[str, Any]) -> Optional[float]:
        """2.15: a dated buffer's date less timeline second at its start (its first dated
        run's: a second before the buffer is placed by it); None for an undated one."""
        dates = snapshot.get("dates")
        for entry in dates if isinstance(dates, list) else ():
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                offset = entry[1]
                if isinstance(offset, (int, float)) and not isinstance(offset, bool):
                    return float(offset)
        return None

    def _date_at(self, snapshot: Mapping[str, Any], t: float) -> Optional[float]:
        """2.15: live timeline second `t`'s date (Unix seconds): by the buffer's pieces'
        PROGRAM-DATE-TIME, else by its parts' time of day."""
        offset = self._date_offset(snapshot)
        if offset is not None:
            return t + offset
        parts = live_parts.from_state(snapshot.get("parts"))
        return live_parts.wall_at(parts, t, live_edge=self._live_edge(snapshot), now=self._wall())

    def _t_of_date(self, snapshot: Mapping[str, Any], date: float) -> Optional[float]:
        """2.15: where date `date` (Unix seconds) lies on the live timeline (`_date_at`'s
        inverse; None where nothing was kept)."""
        offset = self._date_offset(snapshot)
        if offset is not None:
            return date - offset
        parts = live_parts.from_state(snapshot.get("parts"))
        return live_parts.t_at(parts, date, live_edge=self._live_edge(snapshot), now=self._wall())

    def play_archive(
        self,
        moment: float,
        build: Callable[[float], Optional[tuple[str, float]]],
        fallback: Callable[[str], bool],
    ) -> bool:
        """The provider's archive past the buffer plays through it (2.7), from Unix second
        `moment`: server parts of the addresses `build` makes for a moment ((its URL, the
        Unix second it starts at); `ArchiveRoute`), each placed on the timeline by its
        start, its input ending where the buffer begins, by time of day; the last hops into
        the buffer by time of day, one ending before it goes on with the next address. On a
        provider with one stream the live upstream parks first. A first part that does not
        play has `fallback(kind)` play the address directly (catch-up, as before). False,
        doing nothing, when the buffer does not play, the moment is not before it, or its
        one stream records (2.9.7: or it plays a recording's borrowed session: its parts would
        be streams no budget slot counts)."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return False
        if self._one_stream and self._recording is not None or self._borrowed is not None:
            return False
        snapshot = self._snapshot()
        parts = live_parts.from_state(snapshot.get("parts"))
        t = live_parts.t_at(parts, moment, live_edge=self._live_edge(snapshot), now=self._wall())
        if t is None or t >= self._buffer_start(snapshot):
            return False
        self._late = None
        self._stay.user_seeked_back()
        self._archive = ArchiveRoute(build, fallback)
        self._open_part(t)
        return True

    def set_caption_floor(self, seconds: float, *, shift: bool = True, whole: bool = False) -> None:
        """AI captions (2.9): hold the picture at least `seconds` behind the live edge while
        they are on (0: off). Raised, the picture waits once where it is ("Starting
        captions…") until it is that far behind, then plays on at 1x (`_caption_wait`);
        stay-live steers to it from there; time-shifted about there already (captions turned
        off and on again), it is live again there. Dropped, it stays where it is, time-shifted
        as after a pause, the bar and Go live showing: nothing catches up by itself; without
        `shift` (a picture no longer large) stay-live steers it back. 2.11.2: lowered but still
        on (a zap from a translated channel to one without: its tune aimed at the higher floor
        and landed short), a wait still to come or going on is kept and ends at the lower one;
        only off (0) ends it at once. 2.13.1: raised `whole` (the captions' translation lead
        grown by a second), the picture waits for all of it however little it is short: a
        second short is within stay-live's band, and it would never get there."""
        seconds = max(0.0, float(seconds))
        if abs(seconds - self._caption_floor) < 1e-6:
            return
        raised = seconds > self._caption_floor
        self._caption_floor = seconds
        self._hold_close()  # (ruling R21: the captions' floor is never held close)
        playing = self._phase is _Phase.PIPELINE and not self._paused
        if raised:
            self._caption_armed = True
            self._caption_whole = whole
            # (a lead grown mid-playback, `whole`, is not captions coming on: a time-shifted
            # picture stays where the viewer put it)
            if playing and not whole and self._stay.mode is Mode.SHIFTED and self._part is None:
                lag = self._mean_lag(self._snapshot(), self._advance())
                if lag <= seconds + _CAPTION_BACK_S:
                    self._stay.user_go_live(keep_landing=True)  # live again, where it is
                    self._emit_timeline()
            return
        if seconds > 0 and (self._caption_armed or self._caption_held is not None):
            return  # 2.11.2: short of the floor: `_caption_wait` waits for the lower one
        self._caption_armed = False
        self._release_caption_wait()
        if not shift or not playing or self._stay.mode is not Mode.LIVE:
            return
        snapshot = self._snapshot()
        lag = self._mean_lag(snapshot, self._advance())
        if lag > self._control_target() + _CAPTION_SHORT_S:
            self._set_rate(1.0)
            self._stay.user_seeked_back()  # time-shifted where it is, at 1x
        self._emit_timeline()

    def caption_floor(self) -> float:
        return self._caption_floor

    def caption_waiting(self) -> bool:
        """The picture waits for the AI captions' distance behind live (`_caption_wait`)."""
        return self._caption_held is not None

    def reach_caption_floor(self) -> None:
        """2.13.1: the picture waits for the whole of the AI captions' floor once more (a raise
        of their translation lead it fell short of: a landing in stay-live's band, a picture
        swapped in); nothing while they are off or a wait goes on."""
        if self._caption_floor > 0 and self._caption_held is None:
            self._caption_armed = True
            self._caption_whole = True

    def caption_lag(self) -> Optional[float]:
        """2.13.1: the picture's mean lag behind the live edge (what stay-live steers by) while
        it plays from the buffer; None otherwise (AI captions' translation lead follows it)."""
        if self._phase is not _Phase.PIPELINE:
            return None
        return self._reported_lag(self._snapshot(), self._advance())

    def _arm_caption_wait(self) -> None:
        """A landing (a tune, Go live, a jump) lands at the floor when the buffer holds it
        (`_aim`); short of it, the picture waits once to get there."""
        if self._caption_floor > 0:
            self._caption_armed = True
            self._caption_whole = False

    def _caption_wait(self, snapshot: Mapping[str, Any], lag: float) -> bool:
        """AI captions (2.9): the picture short of the floor by more than `_CAPTION_SHORT_S`
        after the floor rose or a landing waits (VLC held, as at the edge, saying "Starting
        captions…") until its lag reaches the floor, then plays at 1x; one at the floor or
        further back already waits for nothing. Never for their models (2.10.1, the owner:
        2.10.0 waited on past the floor while they loaded, and stay-live kept the lag it left,
        "suddenly we are too behind"): they join where the picture is once ready. A drift later
        is stay-live's to steer, gently; a time-shifted picture stays where the viewer put it.
        True while it waits: stay-live is not consulted (no rate, no trouble, no landing
        measured)."""
        if self._caption_held is not None:
            if lag >= self._caption_floor - _CAPTION_REACHED_S:
                self._release_caption_wait()
                return False
            self._reland_edge = self._live_edge(snapshot)  # the wait's growth, no backlog's
            return True
        if not self._caption_armed or self._caption_floor <= 0:
            return False
        if self._held is not None or self._playback.state() is not PlaybackState.PLAYING:
            return False  # held at the edge, or not playing yet: once it plays
        self._caption_armed = False
        short = _CAPTION_REACHED_S if self._caption_whole else _CAPTION_SHORT_S
        self._caption_whole = False
        if lag >= self._caption_floor - short:
            return False
        _LOG.info("AI captions: waiting %.1f s behind live until %.1f s.", lag, self._caption_floor)
        self._caption_held = self._clock()
        self._land_check = None  # a wait is no landing's error
        self._ask_junction(0.0)  # a restart meanwhile takes nothing of what the wait builds
        self._set_rate(1.0)
        self._playback.hold(True)
        return True

    def _release_caption_wait(self) -> None:
        held, self._caption_held = self._caption_held, None
        if held is None:
            return
        _LOG.info("AI captions: waited %.1f s; playing on.", self._clock() - held)
        self._stay.absorb()  # the lag stepped up on purpose: counted afresh from here
        self._playback.hold(False)

    def caption_source(self, after: Optional[float] = None) -> Optional[tuple[str, int, float]]:
        """Where AI captions read the stream (2.9): the helper's side URL from the segment
        before the one that holds the picture's position (2026-11-07: a sentence going on where
        the picture is was read from mid-word, "O beslediği takdirde" lost; from the segment
        before, it is read whole and shows for what is left of it), that segment's seq and its
        start on the timeline; with `after`, from the first segment that starts there or later
        (past a jump the reader stopped at). 2.15 (the owner: "why i cannot use subs in kick
        streams?"): while the picture plays a server part (a site's recording, the channel's
        server window, a provider archive), from the part's own helper session, its segments
        placed on the timeline (`ServerPart.offset`): the side reader reads only what the part
        fetched, never a second connection. None when no pipeline stream plays (a direct play,
        or nothing yet), while a part is on its way, or with no such segment."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return None
        part = self._part if self._part_playing else None
        if part is not None:
            if part.offset is None:
                return None
            sid, spans = part.sid, part.spans(self._engine.spans(part.sid))
        elif self._in_part:
            return None  # a part on its way (the next archive address too)
        else:
            sid, spans = self._sid, self._engine.spans(self._sid)
        if not spans:
            return None
        if after is not None:
            found = next((s for s in spans if s.start >= after - 0.05), None)
            if found is None:
                return None
            span = found
        else:
            position = self.position()
            holds = next(
                (i for i in range(len(spans) - 1, -1, -1) if spans[i].start <= position), 0
            )
            span = spans[max(0, holds - 1)]
        url = self._engine.stream_url(sid, span.seq, side=True)
        if not url:
            return None
        return url, int(span.seq), float(span.start)

    def picture_source(self, t: float) -> Optional[tuple[tuple[str, int], str]]:
        """Task 8: where the seek bar's card takes its picture for timeline second `t`:
        `((sid, seq), side_url)` of the closed segment QiTV holds there (the live buffer's,
        else the server part's or the backfill's, placed on the timeline); a segment that
        starts without a keyframe gives way to the nearest earlier one that starts with one
        (or an open one) within PICTURE_BACK_S. Memory only (the spans the GUI has), always the
        `side` URL (it never moves what a server part fetches). None when nothing held covers
        `t` (the open, newest segment is not closed yet), without video, or with no helper."""
        held = self.picture_held(t)
        return None if held is None else (held[0], held[1])

    def picture_held(self, t: float) -> Optional[tuple[tuple[str, int], str, Optional[float]]]:
        """2.17.11: `picture_source(t)` with the timeline second its segment starts at when it
        is the live buffer's own: a picture made of it is kept and stands in for the seconds
        around it (`SeekPictures.picture`). None there for a server part's or the backfill's
        (theirs are the moment's only)."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return None
        if self._snapshot().get("video") is False:
            return None
        sources: list[tuple[str, list[Span]]] = [(self._sid, self._engine.spans(self._sid))]
        seen = set()
        for part in (self._part, self._backfill):
            if part is None or part.sid in seen or part.offset is None:
                continue
            seen.add(part.sid)
            sources.append((part.sid, part.spans(self._engine.spans(part.sid))))
        for sid, spans in sources:
            index = next((i for i, s in enumerate(spans) if s.start <= t < s.end), None)
            if index is None:
                continue
            held = spans[index]
            chosen: Optional[Span] = held
            if held.start_quality == "none":
                chosen = next(
                    (
                        s
                        for s in reversed(spans[:index])
                        if s.start_quality != "none" and held.start - s.start <= PICTURE_BACK_S
                    ),
                    None,
                )
            if chosen is None:
                return None
            url = self._engine.stream_url(sid, chosen.seq, side=True)
            start = float(chosen.start) if sid == self._sid else None
            return ((sid, int(chosen.seq)), url, start) if url else None
        return None

    def picture_newest(self) -> Optional[tuple[tuple[str, int], str, float]]:
        """2.17.11 (the owner: "we can periodically take some frames"): the live buffer's
        newest closed segment that starts with a picture, as `((sid, seq), side_url, start)`
        (`start`: the timeline second it starts at). As the buffer grows a picture of it is
        kept every so often (`SeekPictures.keep`), so the bar's card has one at once for any
        second of the buffer. Memory only. None when no pipeline stream plays, without video,
        with no helper, or when none of the newest PICTURE_NEWEST_SPANS segments starts with
        a picture."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return None
        if self._snapshot().get("video") is False:
            return None
        spans = self._engine.spans(self._sid)
        for span in reversed(spans[-PICTURE_NEWEST_SPANS:]):
            if span.start_quality != "none":
                url = self._engine.stream_url(self._sid, span.seq, side=True)
                return ((self._sid, int(span.seq)), url, float(span.start)) if url else None
        return None

    def picture_buffer(self, t: float) -> Optional[str]:
        """2.17.11: the live buffer's helper session when timeline second `t` lies in what the
        buffer spans (from its oldest segment on, the open newest one too): there a picture
        kept of the buffer may stand in for the second's own (`SeekPictures.near`). None
        before the buffer (a server part's or an archive's, which have their own only), when
        no pipeline stream plays, and without video."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return None
        if self._snapshot().get("video") is False:
            return None
        spans = self._engine.spans(self._sid)
        return self._sid if spans and t >= spans[0].start else None

    def caption_end(self) -> Optional[float]:
        """2.15: where what AI captions read ends for good on the timeline: the end of the
        server part the picture plays once its input ended (its side stream ends there; the
        next part or the buffer is read next, `caption_source`); None otherwise."""
        part = self._part if self._part_playing else None
        if self._phase is not _Phase.PIPELINE or part is None or not part.ended:
            return None
        if part.offset is None:
            return None
        return part.offset + _number(self._engine.snapshot(part.sid).get("end"))

    def position(self) -> float:
        if self._phase is _Phase.PIPELINE:
            return self._advance()
        return self._base + self._elapsed

    def clock_lead(self) -> float:
        """2.17.6: how far `position()` runs ahead of what VLC shows and plays, in seconds.

        VLC 3 counts its time from the first clock reference (PCR) it reads; the timeline
        counts a segment from its first picture, which the stream stamps later than that clock
        by the encoder's delay. So the picture and its sound are that delay behind the
        position: 0.70 s on a stream ffmpeg muxed and 1.50 s on one muxed with that delay,
        measured against the sound VLC was due to play; 0.9 to 1.5 s from segment to segment
        on a public channel. It is the opened segment's first picture time less its first
        clock reference (`Span.first_pts`, `Span.first_pcr`): 0 while that is not known (the
        segment still open, a kept buffer's, a server part, no buffer)."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return 0.0
        lead, seq = self._clock_lead, self._opened_seq
        if lead is not None or seq is None:
            return lead or 0.0
        for span in self._engine.spans(self._sid):
            if span.seq < seq:
                continue
            if span.seq == seq:
                pts, pcr = span.first_pts, getattr(span, "first_pcr", None)
                lead = _pts_step(pcr, pts) / 90_000 if pts is not None and pcr is not None else 0.0
                self._clock_lead = lead if 0.0 <= lead <= _CLOCK_LEAD_MAX_S else 0.0
            else:
                self._clock_lead = 0.0  # the buffer let go of it before it was known
            return self._clock_lead
        return 0.0  # still open: its span comes when it closes

    def shown_position(self) -> float:
        """2.17.6: where the picture VLC shows and the sound it plays are on the timeline:
        `position()` less `clock_lead()`. AI captions show by it (the owner, 2.17.5: "the
        subtitle sync is not correct, I feel like it runs faster": every line came that lead
        before its words)."""
        return self.position() - self.clock_lead()

    def stream_title(self, codepage: str = "cp1252") -> str:
        """The song a radio station's stream names where it plays (2.14: the helper reads the
        station's own metadata, which VLC never sees through the buffer: the helper state's
        `titles`, each from its place on the timeline); "" when it names none, or the stream
        does not play from the buffer. Text that is no UTF-8 reads in `codepage` (the
        station's language's, `services.free_radio.codepage`)."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return ""
        titles = self._snapshot().get("titles")
        if not isinstance(titles, list):
            return ""
        position, playing, legacy = self.position(), "", False
        for entry in titles:
            if not isinstance(entry, (list, tuple)) or len(entry) not in (2, 3):
                continue
            at, text = entry[0], entry[1]
            if isinstance(at, (int, float)) and at > position:
                break
            playing, legacy = str(text), len(entry) == 3 and entry[2] is True
        return decoded(playing, legacy, codepage)

    # ---- recording (2.2) ---------------------------------------------------------------
    def recordable(self) -> bool:
        """It plays from the time-shift buffer: a recording can start (2.9.7: not on a
        borrowed session: its owner records it)."""
        return self._phase is _Phase.PIPELINE and self._sid is not None and self._borrowed is None

    def reopen_player(self, *, reset_vout: bool = False) -> bool:
        """VLC opens the channel again from the buffer where it played (2.8: a cast begins or
        ends, or X11 recreated the native window, so the picture goes to its new output); False
        when it plays without the buffer (the caller reopens the stream itself). Works on
        borrowed time-shift slots too so PiP/multiview never opens an extra provider stream."""
        if self._phase is not _Phase.PIPELINE or self._sid is None:
            return False
        if reset_vout and hasattr(self._playback, "request_vout_reset"):
            self._playback.request_vout_reset()
        self._reopen_at_position()
        return True

    def recording(self) -> bool:
        return self._recording is not None

    def recording_since(self) -> Optional[float]:
        """When the recording under way started (this object's clock); None without one."""
        return self._recording_since if self._recording is not None else None

    def recording_path(self) -> Optional[str]:
        """2.9.7: the file the recording under way writes; None without one (at QiTV's quit,
        its end is noted from here: the helper's own word may come too late)."""
        return self._recording_path if self._recording is not None else None

    def recording_id(self) -> Optional[str]:
        """2.9.7: the helper's id of the recording under way (its `recordingEnded` names it);
        None without one."""
        return self._recording

    def start_recording(
        self,
        path: str,
        *,
        max_s: float = MAX_SECONDS,
        min_free: int = MIN_FREE_BYTES,
        since: Optional[float] = None,
    ) -> bool:
        """Record the channel to a new file at `path` from where it plays (rewound or not:
        the clean start a seek there would open) on, following the live edge, until
        `stop_recording()`, a channel change, a fallback, its input's end or a limit; the
        helper writes it from the buffer, opening no connection. 2.9.7: `since` (a Unix
        second: a scheduled programme's start) records from the clean start at that time of
        day instead, as far back as the buffer goes. False when it cannot start (not
        `recordable()`, or it records already)."""
        if not self.recordable() or self._recording is not None:
            return False
        if self._live_parked:
            self.notice.emit(PART_NOT_RECORDED)  # 2.7: its stream is parked for a part
            return False
        assert self._sid is not None
        seq = self._record_from() if since is None else self._record_since(since)
        if seq is None:
            return False
        rid = self._engine.start_recording(self._sid, path, seq, max_s=max_s, min_free=min_free)
        if not rid:
            return False
        self._recording, self._recording_since = rid, self._clock()
        self._recording_path = path
        self._recordings.add(rid)
        self.recordingChanged.emit(True)
        return True

    def stop_recording(self) -> None:
        """Stop recording at the live edge; `recordingEnded` follows once the file is closed."""
        self._end_recording()

    def _end_recording(self) -> None:
        if self._recording is None:
            return
        self._recording = self._recording_since = None
        if self._sid is not None:
            self._engine.stop_recording(self._sid)
        self.recordingChanged.emit(False)

    def _record_from(self) -> Optional[int]:
        """The segment a recording starts at: the clean start at or before where it plays
        (as a seek there opens), the open segment while it plays that, else the oldest."""
        assert self._sid is not None
        spans = self._engine.spans(self._sid)
        position = self._advance()
        if spans and position < spans[-1].end:
            span = self._seek_start(position, hi=position + 1e-6)
            if span is not None:
                return span.seq
        open_seq = self._snapshot().get("open")
        if isinstance(open_seq, int):
            return open_seq
        return spans[-1].seq if spans else self._oldest_seq()

    def _record_since(self, since: float) -> Optional[int]:
        """2.9.7: the segment a recording from `since` (a Unix second) starts at: the clean
        start at or before that time of day in the buffer, its oldest segment when the buffer
        begins later, the open segment when that time is still to come."""
        assert self._sid is not None
        spans = self._engine.spans(self._sid)
        if not spans:
            return self._record_from()
        snapshot = self._snapshot()
        parts = live_parts.from_state(snapshot.get("parts"))
        now = self._wall()
        t = live_parts.t_at(parts, since, live_edge=self._live_edge(snapshot), now=now)
        if t is None:  # no time of day on the buffer: the newest segment ends about now
            t = spans[-1].end - max(0.0, now - since)
        if t <= spans[0].start:
            return spans[0].seq
        if t >= spans[-1].end:
            open_seq = snapshot.get("open")
            return open_seq if isinstance(open_seq, int) else spans[-1].seq
        span = self._seek_start(t, hi=t + 1e-6)
        return span.seq if span is not None else spans[0].seq

    def _on_recording_ended(self, rid: str, reason: str, path: str, written: int) -> None:
        if rid not in self._recordings:
            return  # another player's
        self._recordings.discard(rid)
        if rid == self._recording:  # it ended by itself: a limit, the end, a failure
            self._recording = self._recording_since = None
            self.recordingChanged.emit(False)
        self.recordingEnded.emit(reason, path, written)

    # ---- sessions ----------------------------------------------------------------------
    def _begin(self) -> None:
        """Open the pipeline session for the channel `start()` stored; play directly at once
        without the helper, or a channel that crawled through the pipeline (`CRAWLING`). A
        kept buffer with something left is taken back instead (2.6); a borrowed session plays
        as it is (2.9.7)."""
        if self._borrowed is not None:
            self._join(self._borrowed)
            return
        kept, self._kept = self._kept, None
        if kept is not None:
            holds = getattr(self._engine, "holds", None)  # spans on their way (a take-back)
            known = self._engine.spans(kept.sid) or (holds is not None and holds(kept.sid))
            if not self._dead and not self._memory.direct and known:
                self._resume_kept(kept)
                return
            self._engine.close_session(kept.sid)  # nothing of it is left to play
        if self._dead or self._memory.direct:
            self._fall_back(UNAVAILABLE)
            return
        learned = self._learned
        self._sid = self._engine.open_session(
            self._url,
            **self._open_args,
            live_delay=LIVE_DELAY[self._latency],
            # An HLS source starts far enough back for a start at the target (2.1),
            # under Auto the learned one: it holds the source's segments already (the helper
            # adds its own segment and a half of room to whichever is larger).
            target=max(
                start_target(self._latency) if learned is None else learned.target(0.0),
                self._caption_floor,  # (AI captions' floor: the start lands no nearer, Task 9 M6)
            ),
            extra=0.0,
        )
        if self._open_args.get("disk") and self._channel:
            self._engine.keep_session(self._sid, {"channel": self._channel})  # 2.6: whose
        self._phase = _Phase.WAITING
        self._ready_seen = self._loading = self._held_said = False
        self._not_live_said = 0
        self._edges = []
        self._ready_timer.start(self._ready_timeout_ms)

    def _resume_kept(self, kept: KeptRing) -> None:
        """Take a parked session back (2.6): its new upstream opens and it plays live once
        the new run's first segment came, on that run only (`_start_lags`); where the user
        was, if not live, is offered then (`backOffered`; the owner: live first, where it
        was a click away). Should the channel not open, what was kept plays from there."""
        self._sid = kept.sid
        self._from_kept = self._resuming = True
        self._on_disk = kept.disk  # it stays the kind it is, whatever this tune asked for
        self._back = kept.where if kept.where.position is not None else None
        # 2.8: a rewound viewer plays on into the new run: it goes on after the old one.
        self._send_resume(kept.sid, join=self._back is not None)
        self._phase = _Phase.WAITING
        self._ready_seen = self._loading = self._held_said = False
        self._not_live_said = 0
        self._edges = []
        self._ready_timer.start(self._ready_timeout_ms)

    def _join(self, borrowed: Borrowed) -> None:
        """2.9.7: play another's open session: it is ready and buffered, so the start is
        picked as at a ready (`_play_first`)."""
        if self._dead:
            self._lose_borrowed(UNAVAILABLE)
            return
        self._sid = borrowed.sid
        self._phase = _Phase.WAITING
        self._ready_seen = self._loading = self._held_said = False
        self._not_live_said = 0
        self._edges = []
        self._ready_timer.start(self._ready_timeout_ms)
        self._on_ready(borrowed.sid)

    def borrowed(self) -> bool:
        """2.9.7: it plays another's session (`start(borrowed=...)`)."""
        return self._borrowed is not None

    def lender_records(self) -> bool:
        """2.9.7: the session it borrowed is still recorded by its owner."""
        borrowed = self._borrowed
        return borrowed is not None and self._sid == borrowed.sid and borrowed.recording()

    def _give_back(self) -> None:
        borrowed, self._borrowed = self._borrowed, None
        if borrowed is not None:
            try:
                borrowed.give_back()
            except Exception as e:  # its owner's bookkeeping never stops this player
                _LOG.warning("A borrowed session could not be given back: %s", type(e).__name__)

    def _lose_borrowed(self, message: str) -> None:
        """2.9.7: the borrowed session failed or went: nothing plays, and the picture says so
        (its owner's recording, if any, is its own to end)."""
        self._close_part(resume=False)
        self._live_parked = False
        self._stop_timers()
        self._sid = None
        self._give_back()
        self._phase = _Phase.REFUSED
        played, self._mode = self._mode, ""
        self._paused = self._source_lost = False
        self._deferred = None
        self._after_update = self._retry = self._failing_since = None
        self._end_aim()
        self._playback.stop()
        if played:
            self.modeChanged.emit(self._mode)
        self.failed.emit(message)

    def set_aside(self) -> None:
        """2.6: its channel was left while it records: the player pauses (the helper records
        on) and where the user was is kept for `bring_back`; a server part goes (2.7: a live
        upstream parked for it records again)."""
        self._aside = self._where()
        self._close_part()
        if self._phase is _Phase.PIPELINE and not self._paused:
            self.toggle_pause()

    def bring_back(self) -> None:
        """2.6: its channel is watched again: live, and where the user was is offered
        (`backOffered`), as a kept buffer taken back does."""
        aside, self._aside = self._aside, None
        self.go_live()
        if aside is not None and aside.position is not None and self._sid is not None:
            self._offer_back(aside.position, aside.paused)

    def go_back_to(self, t: float) -> None:
        """Play on from timeline second `t` (2.6: where the user was before leaving), also
        before live started."""
        if self._sid is None:
            return
        self._back = self._late = None
        self._paused = False
        if self._phase is _Phase.WAITING and self._from_kept:
            span = self._seek_start(t)
            if span is not None:
                self._stay.user_seeked_back()
                self._first_open(span.seq, None)
            return
        if self._phase is _Phase.PIPELINE:
            self._seek(t)

    def _send_resume(self, sid: str, *, join: bool = False) -> None:
        learned = self._learned
        self._engine.resume_session(
            sid,
            self._url,
            headers=self._open_args["headers"],
            verify_ssl=self._open_args["verify_ssl"],
            live_delay=LIVE_DELAY[self._latency],
            target=max(
                start_target(self._latency) if learned is None else learned.target(0.0),
                self._caption_floor,  # (AI captions' floor: the start lands no nearer, Task 9 M6)
            ),
            extra=0.0,
            https_first=bool(self._open_args.get("https_first")),
            max_height=int(self._open_args.get("max_height", 0)),
            **({"join": True} if join else {}),
            **({"once": True} if self._open_args.get("once") else {}),
            **({"radio": True} if self._open_args.get("radio") else {}),
        )

    def _on_resumed(self, sid: str) -> None:
        """The resumed run's first segment came (2.6): live again."""
        if sid == self._sid:
            self._part_resuming = False  # 2.7: a live upstream parked for a part is back
        if sid != self._sid or not (self._resuming or self._kept_only):
            return
        self._resuming = self._kept_only = False
        self._ended = False
        late, self._late = self._late, None
        if self._phase is _Phase.WAITING:
            self._on_ready(sid)  # a tune's start, on the new run
            back, self._back = self._back, None
            if back is not None and back.position is not None:
                self._offer_back(back.position, back.paused)
        elif self._phase is _Phase.PIPELINE and self._live_after_resume:
            self._live_after_resume = False
            self._go_live(unpause=True, merge=False)
        elif self._phase is _Phase.PIPELINE and late is not None:
            # It came after "can't open", the user still where that put them: as in time.
            self._go_live(unpause=True, merge=False)
            if late.position is not None:
                self._offer_back(late.position, late.paused)

    def back_paused(self) -> bool:
        """Where the place offered last was left, playback was paused (2.8: a new size of
        the channel plays on there at once, paused as it was)."""
        return self._back_paused

    def _offer_back(self, position: float, paused: bool = False) -> None:
        """Offer timeline second `position`, where the user was, with its time of day."""
        self._back_paused = paused
        snapshot = self._snapshot()
        parts = live_parts.from_state(snapshot.get("parts"))
        edge = self._live_edge(snapshot)
        wall = live_parts.wall_at(parts, position, live_edge=edge, now=self._wall())
        self.backOffered.emit(position, wall)

    def _start_afresh(self) -> None:
        """Let the kept buffer go and open the channel anew, once it closed (2.6); a server
        part goes with it (2.13.4: its connection closed first, never beside the new one)."""
        if self._borrowed is not None:
            self._lose_borrowed(LENT_ENDED)  # 2.9.7: another's is never opened anew
            return
        self._close_part(resume=False)  # `_begin` waits for its close too (`_unclosed`)
        self._close_backfill()
        self._live_parked = self._part_resuming = self._resume_owed = False
        self._resume_held = None  # nothing parked is asked back: the new session is live
        sid, self._sid = self._sid, None
        self._stop_timers()
        self._playback.stop()
        self._phase = _Phase.STARTING
        self._kept_only = self._resuming = self._live_after_resume = self._from_kept = False
        self._late = None
        self._ended = self._paused = False
        self._disk_failures = 0
        self._stay.user_go_live()
        if sid is not None:
            self._close(sid)
        if not self._unclosed:
            self._begin()

    def _keeps_history(self) -> bool:
        """The session holds a kept buffer's older parts (2.6): letting it go keeps them."""
        if self._keeper is None or self._sid is None or not self._channel:
            return False
        return len(live_parts.from_state(self._snapshot().get("parts"))) > 1

    def _let_go(self, sid: str, keep: bool) -> None:
        """Close the session, or (`keep`) park it and hand its buffer to the keeper."""
        if self._borrowed is not None and sid == self._borrowed.sid:
            self._give_back()  # 2.9.7: another's: it stays open
            return
        if not keep or self._keeper is None:
            self._close(sid)
            return
        self._engine.park_session(sid)
        self._await_close(sid)
        self._keeper(KeptRing(sid, self._channel, self._on_disk, Where(None, False)))

    def _kept_fallback(self, notice: str = KEPT_ONLY, *, late: bool = False, why: str = "") -> None:
        """The channel's stream could not open again (2.6): what was kept plays on, from its
        newest point when nothing plays yet, and Go live tries the channel again. Nothing
        newer comes meanwhile: no reopen at live, no stay-live (`_ended`). `late`: it did not
        come in time, and may still (`_late`). `why` (2.8.2) goes to the log."""
        _LOG.info("What was kept plays on: %s.", why or "its channel did not open again")
        self._resuming = self._live_after_resume = False
        if self._sid is not None and not self._engine.spans(self._sid):
            self._start_afresh()  # nothing of it is left to play (it was not taken back)
            return
        self._kept_only = self._ended = True
        self.notice.emit(notice)
        if self._phase is _Phase.WAITING:
            back, self._back = self._back, None
            if late:
                self._late = back if back is not None else Where(None, False)
            span = None
            if back is not None and back.position is not None:  # where it was: no live to play
                self._paused = back.paused
                if self._paused:
                    self._stay.user_paused()
                else:
                    self._stay.user_seeked_back()
                span = self._seek_start(back.position)
            if span is not None:
                self._first_open(span.seq, None)
                return
            pick = self._live_start()
            seq = pick[0] if pick is not None else self._oldest_seq()
            if seq is not None:
                self._first_open(seq, None)
        else:
            self._emit_timeline()

    def _close(self, sid: str) -> None:
        self._engine.close_session(sid)
        self._await_close(sid)

    def _await_close(self, sid: str) -> None:
        if not self._dead:  # without a helper no upstream is left to wait for
            self._unclosed.add(sid)
            self._close_timer.start(_CLOSE_CAP_MS)

    def _all_closed(self) -> None:
        """No session this object opened is open: run what waited for that."""
        if self._input_open:
            return  # libVLC still ends the provider stream it played directly
        if self._release_owed:
            self._release_owed = False
            self.released.emit()
        if self._unclosed:
            return  # a released() handler started and stopped another channel
        if self._phase is _Phase.FALLING_BACK:
            self._play_direct()
        elif self._phase is _Phase.STARTING:
            self._begin()

    def _fall_back(self, message: str) -> None:
        """Close the session, then play directly once its upstream is closed (spec §9)."""
        if self._borrowed is not None:
            self._lose_borrowed(LENT_ENDED)  # 2.9.7: never a second stream of the channel
            return
        if self._limited:
            self._refuse()
            return
        self._close_part(resume=False)  # 2.7: a server part goes with it
        self._close_backfill()
        self._live_parked = False
        self._forget_retry()  # the helper's wait goes with its session
        phase = self._phase
        self._end_recording()  # a direct play has no buffer to record from
        if phase is not _Phase.IDLE and self._phase is _Phase.IDLE:
            return  # its end's handler stopped the session meanwhile (one in the background)
        self._stop_timers()
        keep = self._keeps_history()
        sid, self._sid = self._sid, None
        self._phase = _Phase.FALLING_BACK
        self._fallback_notice = message
        # A buffer that was open may still count with the provider a while (one stream); a
        # link of no provider's (plan 4: `once`) is tried directly once, now or later (its
        # buffer played on what it had first): nothing counts it anywhere.
        retried = sid is not None and not self._once
        self._direct_retries = len(self._direct_waits) if retried else 0
        self._paused = self._source_lost = False
        self._deferred = None
        self._after_update = self._retry = self._failing_since = None
        self._end_aim()
        if sid is not None:
            self._let_go(sid, keep)  # 2.6: a kept buffer's history is kept
        if not self._unclosed:
            self._play_direct()

    def _refuse(self) -> None:
        """The provider refused for its connection limit: close it all, play nothing."""
        if self._borrowed is not None:
            self._lose_borrowed(LENT_ENDED)  # 2.9.7: its owner's stream was refused
            return
        phase = self._phase
        self._forget_retry()  # a refusal is never asked again
        self._end_recording()
        self._close_part(resume=False)
        self._close_backfill()
        self._live_parked = False
        if phase is not _Phase.IDLE and self._phase is _Phase.IDLE:
            return  # its end's handler stopped the session meanwhile (one in the background)
        self._stop_timers()
        keep = self._keeps_history()
        sid, self._sid = self._sid, None
        self._phase = _Phase.REFUSED
        played, self._mode = self._mode, ""
        self._paused = self._source_lost = False
        self._deferred = None
        self._after_update = self._retry = self._failing_since = None
        self._end_aim()
        self._playback.stop()
        if sid is not None:
            self._let_go(sid, keep)  # 2.6: a kept buffer's history is kept
        if played:
            self.modeChanged.emit(self._mode)
        self.failed.emit(self._limited or STREAM_LIMIT)

    def _play_direct(self) -> None:
        self._phase = _Phase.DIRECT
        self._mode = "direct"
        self._direct_at = self._clock()
        self._play_provider()
        self._set_rate(1.0)
        self.notice.emit(self._fallback_notice)
        self.modeChanged.emit(self._mode)

    def _recover(self) -> None:
        self._phase = _Phase.RECOVERING
        # 2.8: the helper reopens it afresh (its buffer went with the helper): nothing of a
        # kept buffer's take-back is pending, and its failures are any session's again.
        self._from_kept = self._resuming = self._kept_only = self._live_after_resume = False
        # 2.13.4: nor a live upstream's asked back after a server part (the reopen answers
        # ready, never resumed): a refusal then is not taken for that resume's.
        self._part_resuming = False
        self._late = None
        self._tick_timer.stop()
        self._after_update = self._retry = self._failing_since = None
        self._end_aim()
        self._deferred = None
        self._snapshot_cache = {}
        self._edge_seen = None  # the reopened session starts afresh
        self._filter = LagFilter()
        self._burst_said = self._measured_said = None
        self._arrived.clear()
        self._forget_holds()
        if self._learned is not None:  # another stream from the helper: no batch, no gap
            self._learned.arrivals.reset()
        self._forget_feed()
        self._land_check = None  # a landing measured on the old filter measures nothing
        self._settled.reset()
        self._was_stalled = False
        self._not_live_said = 0  # the reopened session counts its own (`_say_not_live`)
        self._recovery_timer.start(_RECOVERY_MS)

    def _stop_timers(self) -> None:
        self._ready_timer.stop()
        self._tick_timer.stop()
        self._recovery_timer.stop()
        self._direct_timer.stop()

    # ---- engine ------------------------------------------------------------------------
    def _on_available(self, available: bool) -> None:
        if available:
            return  # a recovering session goes on with its own sessionReady
        self._dead = True
        waited = bool(self._unclosed)
        self._unclosed.clear()  # no helper: no upstream is left
        self._close_timer.stop()
        phase = self._phase
        if phase is _Phase.WAITING:
            self._fall_back(UNAVAILABLE)
        elif phase in (_Phase.RECOVERING, _Phase.PIPELINE):
            self._fall_back(LOST)  # an ended buffer went with the helper too
        elif waited:
            self._all_closed()

    def _say_scheme(self, snapshot: Mapping[str, Any]) -> None:
        """Once per session that asked HTTPS first (2.7.1), the log says how its stream came:
        the helper's own lines do not reach QiTV's log."""
        secure = snapshot.get("secure")
        if not self._open_args.get("https_first") or not isinstance(secure, bool):
            return
        if self._said_scheme == self._sid:
            return
        self._said_scheme = self._sid
        _LOG.info("The channel's stream comes over %s.", "HTTPS" if secure else "HTTP")

    def _say_not_live(self, snapshot: Mapping[str, Any]) -> None:
        """2.8.11: each answer the helper dropped as a recording, not the channel (a
        provider's "connection limit" clip, say), is said; the helper asks again meanwhile."""
        count = snapshot.get("not_live")
        count = count if type(count) is int else 0
        if count > self._not_live_said:
            self.notice.emit(NOT_LIVE)
        self._not_live_said = count

    def _follow_ad_break(self, snapshot: Mapping[str, Any]) -> None:
        """A live site's ad break, its pieces skipped by the helper (`ad_break`): said once as
        it begins. As it ends while the pipeline plays, VLC fills up again before anything of
        it counts (`_sits_out`). One that outlasted `_AD_MAX_S` (`_ad_bound`) is no longer
        followed until the helper says it ended."""
        on = snapshot.get("ad_break") is True
        if self._ad_spent:
            self._ad_spent = on
            return
        if on == self._ad_break:
            return
        if on:
            self._ad_break, self._ad_over, self._ad_began = True, None, self._clock()
            _LOG.info("An ad break: the channel's ad pieces are skipped; the picture waits.")
            self.notice.emit(AD_BREAK)
        else:
            _LOG.info("The ad break is over: the channel's pieces come again.")
            self._break_over()

    def _ad_bound(self) -> None:
        """An ad break that goes on beyond `_AD_MAX_S`: waited for as any silence of the
        channel from now (stay-live's stall bound and trouble, the deferred reopen, the start's
        fallbacks), said once."""
        if not self._ad_break or self._clock() - self._ad_began < _AD_MAX_S:
            return
        _LOG.warning(
            "The ad break went on %.0f s: the channel is waited for as any silence.", _AD_MAX_S
        )
        self._ad_spent = True
        self._back_from = self._back_since = None  # (a silence now: as any)
        self._break_over()

    def _break_over(self) -> None:
        """The ad break is over (or outlasted `_AD_MAX_S`): while the pipeline plays VLC fills
        up again first (`_sits_out`), and the watches' verdicts owed are acted on."""
        self._ad_break = False
        froze, sound = self._froze_owed, self._sound_owed
        self._froze_owed = self._sound_owed = False  # they go with the break, whatever plays
        if self._phase is _Phase.PIPELINE:
            self._ad_over = self._clock()
            if self._back_from is not None:
                # VLC waited at live: its come-back is a new stream (Task 4 M3: reopened at
                # once, it ran dry on what little came), opened in software if the picture
                # froze
                if froze:
                    self._software = True
                    self._learn(software=True)
            elif froze:
                self._on_picture_froze()  # (its stream opens again: the sound's too)
            elif sound:
                self._on_sound_lost()

    def _on_ready(self, sid: str) -> None:
        if self._part is not None and sid == self._part.sid:
            self._part_ready = True
            self._play_part()
            return
        if sid != self._sid:
            return
        if self._phase is _Phase.WAITING:
            self._ready_seen = True
            self._ready_at = self._clock()
            self._tick_timer.start()  # the held start is looked at again on each tick
            self._play_first()
        elif self._phase is _Phase.RECOVERING:
            self._recovery_timer.stop()
            self._phase = _Phase.PIPELINE
            self._tick_timer.start()
            self._go_live(unpause=False)
            if not self._paused:  # the new session's backlog may land after it: the landing
                self._reland_until = self._clock() + _RELAND_S
                self._reland_edge = self._live_edge(self._snapshot())

    def _on_updated(self, sid: str, snapshot: dict) -> None:
        part = self._part
        if part is not None and sid == part.sid:
            self._on_part_updated(part, snapshot)
            if part is self._backfill:
                self._backfill_updated(part, snapshot)
            return
        backfill = self._backfill
        if backfill is not None and sid == backfill.sid:
            self._backfill_updated(backfill, snapshot)
            return
        if sid != self._sid:
            return
        self._say_scheme(snapshot)
        self._say_not_live(snapshot)
        if self._site_rec is not None and self._backfill is None and self._bf_tries:
            self._open_backfill(self._site_rec)  # 2.15: once the buffer's first piece is known
        self._follow_backfill()
        self._follow_ad_break(snapshot)
        self._keep_heights(snapshot)
        self._follow_prefetch(snapshot)
        self._follow_retry(snapshot)
        if part is not None:
            self._follow_buffer_start(part)
        self._since_edge_moved(snapshot)  # when a burst lands, to the update
        if self._phase is _Phase.WAITING:
            self._edges.append((self._clock(), self._live_edge(snapshot)))
            if self._ready_seen:
                self._play_first()  # the backlog may have landed, the cushion be there
            return
        if self._deferred is not None and self._phase is _Phase.PIPELINE:
            self._deferred = None  # the spans now describe the RAM ring
            seek, self._after_update = self._after_update, None
            if seek is None:
                self._go_live(unpause=False)
            else:
                self.seek_to(seek)
        elif (
            self._phase is _Phase.PIPELINE
            and self._back_since is not None
            and self._retry is None
            and not self._ad_break
        ):
            # A stream that came back waits for its newest start (`_comes_back`): each state
            # is a look, as each tick is (as a timed start's).
            self._comes_back(snapshot, self._advance())
        elif (
            self._phase is _Phase.PIPELINE
            and self._aim_since is not None
            and self._retry in (_Retry.GO_LIVE, _Retry.REOPEN)
        ):
            # A timed start waits for its moment: each state is a look as each tick is (the
            # next keyframe is seen first here).
            self._go_live(unpause=False, reopen=self._retry is _Retry.REOPEN, build=False)

    def _on_ready_timeout(self) -> None:
        if self._phase is not _Phase.WAITING:
            return
        self._ad_bound()  # (a pre-roll that outlasted it is waited for as ever)
        if self._ready_seen and self._oldest_seq() is not None:
            self._play_first(waited=True)  # held for a start that did not come in time
        elif not self._ready_seen and not self._resuming and self._not_live_said > 0:
            # 2.8.11: the channel answered with a recording (`NOT_LIVE`) and the helper asks
            # again; played directly, it would answer the same. It plays once an answer is
            # live, or the helper gives up (`STREAM_LIMIT`).
            self._ready_timer.start(self._ready_timeout_ms)
        elif not self._ready_seen and self._ad_break:
            # A tune into a live site's ad break (its pieces skipped: nothing arrives): played
            # directly, it would show the ads. It plays once the channel's first piece comes,
            # or is waited for as ever once the break outlasted `_AD_MAX_S`.
            self._ready_timer.start(self._ready_timeout_ms)
        elif not self._ready_seen and not self._loading and self._receiving():
            # Bytes flow but nothing is playable yet (an on-demand restream starting up,
            # say): wait up to `ready_max_ms` in all before playing directly (2.6: or what
            # was kept, for a channel coming back).
            self._loading = True
            self._ready_timer.start(self._ready_more_ms)
            self.notice.emit(LOADING)
        elif self._resuming and not self._ready_seen:
            # 2.6: the channel did not come back in time
            self._kept_fallback(late=True, why=self._unready_reason())
        else:
            _LOG.info("Playing the channel directly: %s.", self._unready_reason())
            snapshot = self._snapshot()
            silent = not _number(snapshot.get("received")) and snapshot.get("answered") is not True
            if not self._ready_seen and silent and not self._failure[0]:
                self._failure = ("timeout", None)  # nothing answered in time (plan 4's words)
            self._fall_back(UNAVAILABLE)

    def _receiving(self) -> bool:
        """The source sent bytes (the helper's state before ready says how many), or, raw TS
        only, answered and holds its body back (2.1: an on-demand restream that starts its body
        seconds after its headers; VLC's second request then found it warm)."""
        if self._ready_more_ms <= 0:
            return False
        snapshot = self._snapshot()
        if _number(snapshot.get("received")) > 0:
            return True
        # Raw TS only: an HLS playlist that answered waits longer once segment bytes flow.
        return snapshot.get("answered") is True and snapshot.get("hls") is not True

    def _unready_reason(self) -> str:
        """Why nothing could start from the buffer in time, for the log: no URL, no name."""
        snapshot = self._snapshot()
        received = int(_number(snapshot.get("received")))
        waited = (self._ready_timeout_ms + (self._ready_more_ms if self._loading else 0)) / 1000
        if self._ready_seen:
            return "the time-shift buffer held nothing to start from"
        if received > 0:
            return f"nothing playable came within {waited:.0f} s ({received} bytes)"
        if snapshot.get("answered") is True and snapshot.get("hls") is True:
            return f"its playlist answered but no segment byte came within {waited:.0f} s"
        if snapshot.get("answered") is True:
            return f"the channel answered but sent nothing within {waited:.0f} s"
        return f"the channel did not answer within {waited:.0f} s"

    def _play_first(self, *, waited: bool = False) -> None:
        """The tune's first play (2.1), at the start Go live would pick: the nearest
        the target from above (a keyframe start before any other, `_live_start`), never the
        oldest backlog when a start nearer it exists.

        A finished playlist (ENDLIST), or a session whose input already ended, plays from its
        oldest segment at once: a clip from its beginning. An HLS source says how much listed
        media is still to come (`backlog_s`, its EXTINF scaled by the media measured): the
        starts are judged against the live edge it will reach (`_hls_ready`). Any other
        source is held, on each state and tick, until the backlog it sent at connect landed
        (`_landed`), at most `_SETTLE_MAX_S` after ready (2.8.11: a raw TS tune the helper
        held until its arrival settled, `settled_s`, has landed, and that hold counts as
        waited). With nothing far enough back, a
        steady source starts at the oldest after `_STEADY_WAIT_S`; a bursty or HLS source (or
        Stable, the cushion for jittery providers) waits for one. A start held longer than
        `_LOADING_AFTER_S` (but a raw TS backlog's) says "Still loading…". `waited`: the ready
        timeout ran out: the best start there is now. Stay-live hears where it landed
        (`StayLive.landed`).

        A source held close to live (2026-11-25) times its start instead (`_timed_start`),
        once what was made of the piece being made has landed and the rest comes at real
        time (`_flowing`) and its playlist's backlog came (`caught_up`), and says nothing
        meanwhile (a piece and a bit at most, `_AIM_WAIT_S`; then as above); one not seen
        flowing within `_STEADY_WAIT_S` of ready starts as above.
        """
        snapshot = self._snapshot()
        if self._ended or snapshot.get("ended") is True or snapshot.get("finite") is True:
            oldest = self._oldest_seq()
            if oldest is not None:
                self._first_open(oldest, None)  # nothing live to land near
            return
        self._follow_prefetch(snapshot)  # before the target places the start
        if not waited and self._aiming():
            if snapshot.get("caught_up") is True and self._flowing():
                # The edge now: the newest state's, moved on at real time since it came.
                since = self._clock() - self._edges[-1][0]
                timed = self._timed_start(snapshot, ahead=min(max(since, 0.0), _FLOW_AHEAD_S))
                if timed is not None:
                    self._first_open(*timed, aimed=True)
                if timed is not None or not self._aim_off:
                    return  # (it gave way: today's start, below)
            else:
                ready = self._clock() - self._ready_at
                if self._aim_since is not None or ready < _STEADY_WAIT_S - 1e-9:
                    return  # what the piece being made held still lands (or the flow hitched)
        hls = snapshot.get("hls") is True
        ahead = self._ahead(snapshot)
        pick = self._live_start(cushion=True, ahead=ahead)
        if not waited:
            # 2.8.11: the helper held a raw TS tune's bytes until their arrival settled (its
            # backlog landed): that wait counts as this one's.
            held = self._clock() - self._ready_at + _number(snapshot.get("settled_s"))
            if pick is None:
                if self._waits_for_cushion(snapshot):
                    self._say_loading(held)
                    return  # the ready timeout bounds it
                if held < _STEADY_WAIT_S - 1e-9:
                    return
            elif hls and not self._hls_ready(snapshot, pick[1], ahead):
                self._say_loading(held)
                return  # bounded by the ready timeout
            elif not hls and not self._landed(snapshot) and held < _SETTLE_MAX_S - 1e-9:
                return
        aimed = pick is not None  # chosen for the target, not the most there is
        if pick is None:
            pick = self._live_start(ahead=ahead)  # the most buffer there is
        if pick is not None:
            self._first_open(*pick, aimed=aimed)

    def _first_open(self, seq: int, lag: Optional[float], *, aimed: bool = False) -> None:
        """Play the tune from `seq`, its lag once playing `lag` (None: a finished playlist's
        beginning, no landing); a failed open picks again on the tick (`_Retry.FIRST`)."""
        self._ready_timer.stop()
        self._phase = _Phase.PIPELINE
        self._mode = "pipeline"
        self._edges = []
        self._tick_timer.start()
        self._open_first(seq, lag, aimed=aimed)
        self.modeChanged.emit(self._mode)

    def _open_first(self, seq: int, lag: Optional[float], *, aimed: bool = False) -> None:
        """Open the tune at `seq`. `aimed`: the start was chosen for the target, so its
        cushion counts as reached: its lag may read a little short of it once
        the source's rhythm is learned, and VLC running dry then is trouble all the same.
        A start that took less on purpose (the oldest segment, nothing further back) has
        none."""
        if not self._open_at(seq):
            self._retry = _Retry.FIRST
            return
        if lag is None:
            return
        snapshot = self._snapshot()
        target = self._target(snapshot)
        self._stay.landed(lag - self._aim(snapshot))
        self._arm_caption_wait()
        if aimed:
            self._cushion = max(self._cushion, target)
            self._cushion_room = max(self._cushion_room, target)
        self._reland_until = self._clock() + _RELAND_S
        self._reland_edge = self._live_edge(snapshot)
        self._repick_until, self._repick_step = self._clock() + _REPICK_S, None
        self._repick_opened = self._clock()
        self._repick_playing = None

    def _open_first_again(self) -> None:
        """The tune's first open failed (no helper served it): pick its start again."""
        snapshot = self._snapshot()
        if self._ended or snapshot.get("ended") is True or snapshot.get("finite") is True:
            oldest = self._oldest_seq()
            if oldest is not None:
                self._open_first(oldest, None)
            return
        ahead = self._ahead(snapshot)
        pick = self._live_start(cushion=True, ahead=ahead)
        aimed = pick is not None
        pick = pick or self._live_start(ahead=ahead)
        if pick is not None:
            self._open_first(*pick, aimed=aimed)

    def _ahead(self, snapshot: Mapping[str, Any]) -> float:
        """The media an HLS tune's backlog still brings (0.0 once every listed segment came,
        and while that is not known)."""
        backlog = snapshot.get("backlog_s")
        if snapshot.get("caught_up") is True or not isinstance(backlog, (int, float)):
            return 0.0
        return max(0.0, float(backlog))

    def _say_loading(self, held: float) -> None:
        if held >= _LOADING_AFTER_S - 1e-9 and not self._held_said:
            self._held_said = True
            self.notice.emit(LOADING)

    def _waits_for_cushion(self, snapshot: Mapping[str, Any]) -> bool:
        """A tune with nothing far enough back waits for it: a bursty or HLS source (each
        arrival brings a burst's worth) and Stable; a steady one has it within a second, as
        an HLS source that reads its playlist's prefetch pieces as they are made has
        (`prefetching`: they come at real time, no piece at a time)."""
        piecewise = snapshot.get("hls") is True and snapshot.get("prefetching") is not True
        bursty = piecewise or _number(snapshot.get("burst_s")) > 0
        return bursty or self._latency == "stable"

    def _hls_ready(self, snapshot: Mapping[str, Any], lag: float, ahead: float) -> bool:
        """An HLS tune's start (its lag `lag` on the edge `ahead` seconds further) can be
        taken: every listed segment came (`caught_up`); or, the media still to come known
        (`backlog_s`) and more than a segment of it, the start is already within stay-live's
        band, or the newest start is short of the target there, so nothing still to come can
        bring a nearer one. With a segment or less to come it waits for it: a wrong EXTINF or
        a missing segment cannot move the start then. A source that reads its playlist's
        prefetch pieces (`prefetching`) is caught up before the first of them (what follows
        comes as it is made): its start is taken as a steady source's, its listed pieces
        never waited for."""
        if snapshot.get("caught_up") is True:
            return True
        if not isinstance(snapshot.get("backlog_s"), (int, float)):
            return False  # not measured yet: all of it, then
        if ahead <= _number(snapshot.get("burst_s")) + 1e-9:
            return False
        target = self._target(snapshot)
        if target - _BELOW_TARGET_S <= lag <= target + _LAND_ABOVE_S:
            return True
        means = self._start_lags(snapshot, ahead)
        return bool(means) and means[0][0] < target - _BELOW_TARGET_S

    def _landed(self, snapshot: Mapping[str, Any]) -> bool:
        """A source other than HLS: the backlog it sent at connect has landed, its live edge
        grew by at most `_SETTLE_GROWTH_S` over the last `_SETTLE_S` (about real time; one
        provider's 20 s came as two keyframe intervals a second apart)."""
        if _number(snapshot.get("settled_s")) > 0:
            return True  # 2.8.11: the helper let the tune's bytes go once they had (`settled`)
        edge, since = self._live_edge(snapshot), self._clock() - _SETTLE_S
        past = self._edges[0][1] if self._edges else edge
        for at, seen in self._edges:
            if at > since:
                break
            past = seen
        return edge - past <= _SETTLE_GROWTH_S + 1e-9

    def _on_recovery_timeout(self) -> None:
        if self._phase is not _Phase.RECOVERING:
            return
        if self._not_live_said > 0:
            # 2.8.12: the reopened session's channel answered with a recording (`NOT_LIVE`)
            # and the helper asks again; played directly, it would answer the same. It plays
            # once an answer is live, or is refused once the helper gives up (`STREAM_LIMIT`).
            self._recovery_timer.start(_RECOVERY_MS)
            return
        self._fall_back(LOST)

    def _on_failed(self, sid: str, kind: str, message: str) -> None:
        part = self._part
        if part is not None and sid == part.sid:
            refused = "refused" if message in REFUSALS else kind
            if part.played and not part.ended:
                # What it fetched plays on; at its end a new part goes on from there
                # (`_part_goes_on`), not from the point first asked.
                _LOG.info("The server part broke off (%s); playing what came, then on.", refused)
                part.ended = part.failed = True
                self._play_ahead(part)  # 2.15.2: a point waiting for it opens a part there
            elif message in REFUSALS and self._part_tries < 2:
                _LOG.info("The server part was refused; asking once more.")
                self._retry_part(part)  # a stream just closed may still count: once more
            elif self._archive is not None and not self._archive.played:
                self._archive_failed(kind)
            else:
                self._part_failed()
            return
        if sid != self._sid:
            return
        if self._part_resuming and kind != "internal":
            # 2.7: the live upstream parked for a server part did not open again: refused
            # (the part's connection may still count), it is asked once more; then what was
            # kept plays on (its newest point after Go live), and Go live tries again.
            if message in REFUSALS and not self._resume_retried:
                self._resume_retried = True
                QTimer.singleShot(self._part_retry_ms, self._resume_again)
                return
            self._part_resuming = False
            live = self._live_after_resume
            failure = _failure_text(kind, message)
            why = f"the channel did not open again after a server part ({failure})"
            self._kept_fallback(KEPT_ONLY, why=why)
            if live and self._sid is not None:
                pick = self._live_start()
                seq = pick[0] if pick is not None else self._oldest_seq()
                if seq is not None:
                    self._open_at(seq)
            return
        if self._from_kept and (self._resuming or kind == "disk") and kind != "internal":
            # 2.6: the kept buffer's channel did not open again, or its disk failed (the
            # helper parked it as it stands): what was kept plays on.
            if kind == "disk":
                self._disk_failures += 1
            if kind == "disk":
                self._kept_fallback(KEPT_DISK, why="its disk buffer failed")
            else:
                why = f"its channel did not open again ({_failure_text(kind, message)})"
                self._kept_fallback(KEPT_ONLY, why=why)
            return
        if self._ended:
            return
        if message in REFUSALS:
            self._limited = message  # final like any "http" failure, but nothing plays directly
        if kind == "disk":  # not final: the helper went on in RAM
            self._on_disk = False
            self.notice.emit(DISK)
            if self._phase is _Phase.PIPELINE:
                # The history went with the disk ring; the spans still describe it.
                self._deferred = self._clock()
                self._after_update = None
            return
        if kind == "internal":
            # A helper death: the engine reopens the session on available(True), or
            # reports available(False). Waiting is bounded by the ready timeout before
            # ready, and by the recovery cap after (also when the restarted helper dies).
            if self._phase is _Phase.PIPELINE:
                shifted = self._paused or self._stay.mode is not Mode.LIVE
                self._recover()
                if shifted:  # the time-shifted position went with the helper's buffer
                    self.notice.emit(LOST)
            return
        # Every other kind is final: the session's input is over.
        status = getattr(self._engine, "failure_status", lambda _sid: None)(sid)
        self._failure = (kind, status)  # read once its failure is reported (`failure`)
        if self._phase is _Phase.WAITING:
            if not self._limited:  # a refusal plays nothing (`_refuse`)
                # The engine logged its HTTP status, if it had one.
                _LOG.info("Playing the channel directly: its time-shift input failed (%s).", kind)
            self._fall_back(UNAVAILABLE)
        elif (
            self._phase is _Phase.PIPELINE
            and self._deferred is None  # else the history went with the disk ring
            and self._behind_live()
        ):
            self._ended = self._source_lost = True  # the buffer still plays
            self.notice.emit(BUFFERED)
            self._emit_timeline()
        else:  # at the live edge, or recovering: nothing buffered is worth keeping
            self._fall_back(LOST)
        if status in _GONE_STATUS:
            # 2.8.12: the address is not there: its direct play is tried once, not again and
            # again after "Reconnecting…" (a closed connection still counted is no 404).
            self._direct_retries = 0

    def _on_ended(self, sid: str) -> None:
        backfill = self._backfill
        if backfill is not None and sid == backfill.sid:
            backfill.ended = True
            self._backfill_updated(backfill, self._engine.snapshot(sid))
            if self._part is not backfill:
                return
        if self._part is not None and sid == self._part.sid:
            part = self._part
            part.ended = True  # 2.7: it reached the buffer (VLC's end hops)
            if part.recording:
                self._arm_join(part)  # 2.15: one stream on into the buffer
            self._play_ahead(part)  # 2.15.2: a point waiting for it
        elif sid == self._sid:
            self._ended = True

    def _on_closed(self, sid: str) -> None:
        if sid == self._resume_held:
            self._release_resume()
        if sid == self._part_closing:
            self._part_closing = None  # 2.7: the old part's connection closed
            self._open_pending_part()
        elif sid == self._sid and self._part_pending is not None and self._live_parked:
            self._open_pending_part()  # 2.7: its upstream closed: the part's may open
            return
        if self._borrowed is not None and sid == self._borrowed.sid and sid == self._sid:
            self._lose_borrowed(LENT_ENDED)  # 2.9.7: its owner closed it (QiTV closing)
            return
        if sid not in self._unclosed:
            return
        self._unclosed.discard(sid)
        if not self._unclosed:
            self._close_timer.stop()
            self._all_closed()

    def _release_resume(self) -> None:
        """The part a resume waited for closed (or its close cap passed): resume now, or open
        the part asked meanwhile (the live upstream stayed parked for it)."""
        self._resume_held = None
        if self._resume_owed:
            self._resume_owed = False
            self._resume_parked()
        else:
            self._open_pending_part()

    def _on_close_cap(self) -> None:
        if not self._unclosed:
            return
        _LOG.warning("The live buffer did not confirm a close in time; going on without it.")
        self._unclosed.clear()
        if self._resume_held is not None:
            self._release_resume()
        if self._part_closing is not None:
            self._part_closing = None
            self._open_pending_part()
        self._all_closed()

    def _on_input_ended(self) -> None:
        if self._input_open:
            self._input_open = False
            self._input_timer.stop()
            if not self._unclosed:
                self._all_closed()

    def _on_input_cap(self) -> None:
        if self._input_open:
            _LOG.warning("VLC did not let go of the channel in time; going on without it.")
            self._on_input_ended()

    # ---- playback ----------------------------------------------------------------------
    def _on_state(self, state: str) -> None:
        if state == _PLAYING and self._phase in (_Phase.PIPELINE, _Phase.DIRECT):
            self._played = True  # from now on it comes back by itself (`revives`)
        if self._phase is _Phase.DIRECT and state == _PLAYING:
            self._direct_retries = 0  # it played: a later error is reported at once
            self._revive.playing()
            if self._reviving:
                self._reviving = False
                _LOG.info("The channel plays again.")
                self._set_retry(None)
        if self._phase is not _Phase.PIPELINE:
            return
        if state == _PLAYING and self._opened_at is not None:
            took = min(self._clock() - self._opened_at, _OPEN_MAX_S)
            self._open_s += _OPEN_WEIGHT * (took - self._open_s)
            self._opened_at = None
            self._rate_from = self._clock() + _RATE_GRACE_S
        if state == _PLAYING:
            self._rewound = False
        if state in (_PLAYING, _PAUSED):
            self._failing_since = None
        if state == _PLAYING and self._paused:
            self._playback.set_paused(True)  # a reopened stream keeps the pause

    def _on_error(self, message: str) -> None:
        if self._phase is _Phase.DIRECT:
            quick = self._clock() - self._direct_at <= _DIRECT_QUICK_S
            if message == NO_STREAM_MESSAGE:
                self._direct_retries = 0  # 2.8.12: an address no player is handed: final
            if self._direct_retries > 0 and quick:
                # Right after a fallback the provider may still count the connection the
                # buffer closed (one allowed stream): tried again after a while. A provider
                # that does not answer at all times out, and is reported at once.
                wait = self._direct_waits[len(self._direct_waits) - self._direct_retries]
                self._direct_retries -= 1
                _LOG.info("The channel did not open directly; trying again in %d ms.", wait)
                self.notice.emit(RECONNECTING)
                self._direct_timer.start(wait)
                return
            self._direct_retries = 0
            if message != NO_STREAM_MESSAGE and self.revives():
                self._revive_direct("it failed")  # it played in this tune: never given up
                return
            self.failed.emit(message)
        else:
            self._on_interrupted(message or "an error")

    def _retry_direct(self) -> None:
        if self._phase is _Phase.DIRECT:
            self._direct_at = self._clock()
            if self._reviving:
                self._set_retry(0.0)  # a try opens now
            self._play_provider()

    def failure(self) -> tuple[str, Optional[int]]:
        """How this tune's buffer input last failed for good: the helper's kind ("http",
        "timeout", "network", "tls" …) and its HTTP status (None: none); ("", None) while it has
        not. A new tune forgets it."""
        return self._failure

    # ---- coming back by itself (`services.revive`) ---------------------------------------
    def in_ad_break(self) -> bool:
        """A live site's ad break is skipped now (the helper's `ad_break`)."""
        return self._ad_break and self._phase is _Phase.PIPELINE

    def revives(self) -> bool:
        """Its direct play of the channel opens again by itself once it ends or fails: it
        plays directly, it played in this tune, and its start allows it (`revive`); a
        borrowed session's never does (that would be a second stream)."""
        return (
            self._phase is _Phase.DIRECT
            and self._played
            and self._revive_on
            and self._borrowed is None
        )

    def retry_in(self) -> Optional[float]:
        """The seconds until the channel's next try while its stream is down (0.0: one opens
        now); None while nothing is waited for."""
        due = self._retry_due
        return None if due is None else max(0.0, due - self._clock())

    def retry_now(self) -> bool:
        """Try the channel's stream again now while it is waited for (the picture's Try
        now): a direct play opens at once, the helper asks its source at once. False when
        nothing is waited for."""
        if self._retry_due is None:
            return False
        if self._phase is _Phase.DIRECT and self._reviving:
            _LOG.info("Opening the channel again now (asked).")
            self._direct_timer.stop()
            self._retry_direct()
            return True
        if self._sid is not None and self._retry_at_seen is not None:
            retry = getattr(self._engine, "retry_now", None)
            if callable(retry):
                _LOG.info("Asking the time-shift helper for the channel again now.")
                retry(self._sid)
                return True
        return False

    def _revive_direct(self, why: str) -> None:
        """The channel's direct play ended or failed after the tune played: it opens again in
        the same player, so in its budget slot, after the next wait (`REVIVE_S`)."""
        self._revive.stopped()
        wait = self._revive.next_wait()
        _LOG.info(
            "The channel's stream stopped (%s); opening it again in %.0f s (try %d).",
            why,
            wait,
            self._revive.tries,
        )
        self._reviving = True
        self._direct_timer.start(round(wait * 1000))
        self._set_retry(wait)

    def _follow_retry(self, snapshot: Mapping[str, Any]) -> None:
        """The helper's state names when the next try for the channel is due (`retry_at`, a
        time of day), or no longer: `retrying` says so."""
        at = snapshot.get("retry_at")
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            if at != self._retry_at_seen:
                self._retry_at_seen = float(at)
                self._set_retry(max(0.0, float(at) - self._wall()))
        elif self._retry_at_seen is not None:
            self._retry_at_seen = None
            self._set_retry(None)

    def _set_retry(self, seconds: Optional[float]) -> None:
        if seconds is None:
            if self._retry_due is None:
                return
            self._retry_due = None
            self.retrying.emit(-1.0)
            return
        self._retry_due = self._clock() + seconds
        self.retrying.emit(float(seconds))

    def _forget_retry(self) -> None:
        """The tune ended, fell back or was refused: nothing is waited for any more."""
        self._reviving = False
        self._retry_at_seen = None
        self._set_retry(None)

    def _play_provider(self) -> None:
        """The provider's stream in VLC itself, with the channel's agent and, when its M3U
        names one, its referrer (2.1; the loopback stream needs neither), and its size cap
        (2.8, the live ⚙: VLC's own HLS plays no taller variant)."""
        extra: dict[str, Any] = {"referrer": self._referrer} if self._referrer else {}
        if self._memory.max_height > 0:
            extra["max_height"] = self._memory.max_height
        self._playback.play(
            self._url,
            kind=PlayKind.LIVE,
            latency=self._latency,
            user_agent=self._user_agent,
            software=self._software,
            **extra,
        )

    def _on_picture_froze(self) -> None:
        """Hardware decoding froze the picture while the sound played: the channel decodes
        in software from now, and for a day; a time-shift stream opens again where it plays
        (a direct play opened itself again)."""
        if self._phase not in (_Phase.PIPELINE, _Phase.DIRECT):
            return  # nothing of this tune plays yet
        if self._phase is _Phase.PIPELINE and self._ad_break:
            # (Held in one, VLC shows no picture: this came as it played out its cushion.)
            _LOG.info("The picture stood still as an ad break began: acted on after it.")
            self._froze_owed = True
            return
        self._software = True
        self._learn(software=True)
        if self._phase is _Phase.PIPELINE and self._back_from is not None:
            return  # the stream away opens anew once it comes back (`_comes_back`), in software
        if self._phase is _Phase.DIRECT:
            # It closed the stream before opening it again: a provider allowing one stream
            # may still count it, so a refusal at once is tried again, as after a fallback.
            self._direct_at = self._clock()
            self._direct_retries = len(self._direct_waits)
        elif self._retry is None and self._deferred is None:
            # (A reopen still to be made, or the RAM ring's next state, opens in software.)
            self._reopen_at_position()

    def _on_sound_lost(self) -> None:
        """VLC played no sound while the picture played, even after its audio track was
        cycled (2.8.8, `services.sound_watch`): the time-shift stream opens again where it
        plays."""
        if self._phase is _Phase.PIPELINE and self._ad_break:
            _LOG.info("The sound stopped as an ad break began: acted on after it.")
            self._sound_owed = True
            return
        if self._phase is _Phase.PIPELINE and self._back_from is not None:
            return  # the stream away opens anew once it comes back (`_comes_back`)
        if self._phase is _Phase.PIPELINE and self._retry is None and self._deferred is None:
            self._reopen_at_position()

    def _on_interrupted(self, why: str = "it ended") -> None:
        if self._phase is _Phase.DIRECT and self.revives():
            self._revive_direct(why)  # VLC's own stream of the channel ended
            return
        if self._phase is not _Phase.PIPELINE:
            return
        _LOG.debug("VLC's time-shift stream stopped (%s).", why)
        if self._opening:
            self._retry = _Retry.RESUME  # failed inside play(): handled on the next tick
            return
        if self._ad_break or self._back_from is not None:
            # Nothing comes in a live site's ad break: opened again (and given up on) only
            # once the channel's pieces come again (played directly it would show the ads),
            # at the newest when VLC waited at live (`_comes_back`), as a stream away is.
            _LOG.info("VLC's time-shift stream stopped while the channel's was away; opened after.")
            self._retry = _Retry.RESUME
            if self._back_from is None and self._at_live():
                self._back_from = self._live_edge(self._snapshot())
            return
        self._resume()
        if self._phase is _Phase.PIPELINE and self._ended:
            self._emit_timeline()  # it ran to the end of the buffer

    def _resume(self) -> None:
        """Get playing again after an interruption, or fall back once nothing more can."""
        self._retry = None
        self._end_aim()
        if self._part_resuming and self._live_after_resume:
            return  # 2.7: Go live after a server part waits for the resumed run
        if self._in_part:
            part = self._part
            if part is None or not self._part_playing:
                return  # a server part on its way plays once ready
            if part.ended:
                if not self._part_goes_on(part):
                    if part.failed:
                        self.notice.emit(PART_FAILED)  # it broke off with nothing to go on from
                    if part.recording:  # 2.15: its stream did not go on: the buffer opens there
                        self._hop(at=self._join_at if self._join_at is not None else None)
                    else:
                        self._hop()  # 2.7: the server part ran into the buffer
            else:
                position = self._advance()
                _LOG.info(
                    "VLC's stream of the server part ended %.0f s before the buffer; again there.",
                    -self._before(position),
                )
                self._seek(position)
            return
        if self._kept_only:
            self.notice.emit(KEPT_END)  # 2.6: Go live tries the channel again
            return
        if self._source_lost:
            self._fall_back(LOST)  # the buffer ran out: play the channel live
        elif self._ended or self._deferred is not None:
            return  # the end of the buffer, or the RAM ring's next state reopens (bounded)
        elif not self._gave_up():
            self._reopen_at_position()

    # ---- ticks -------------------------------------------------------------------------
    def _tick(self) -> None:
        if self._phase is _Phase.WAITING and self._ready_seen:
            self._play_first()  # a held start: the backlog may have landed by now
            return
        if self._phase is not _Phase.PIPELINE:
            return
        self._ad_bound()
        if self._retry is not None:
            if self._retry is _Retry.RESUME and (self._ad_break or self._back_from is not None):
                # VLC's stream stopped in an ad break, or while the channel's was away: opened
                # again after it, at its newest when VLC waited at live (`_comes_back`)
                if self._ad_break or self._comes_back(self._snapshot(), self._advance()):
                    self._emit_timeline()
                    return
            if self._retry is _Retry.RESUME:
                self._resume()
            elif self._retry is _Retry.FIRST:
                if not self._gave_up():
                    self._open_first_again()
            elif self._aim_since is not None or not self._gave_up():
                # (a timed start's wait is no failing open: it counts nothing against the next
                # open's budget, review M5)
                retry = self._retry
                self._go_live(
                    unpause=False, reopen=retry is _Retry.REOPEN, build=retry is _Retry.LIVE
                )
                if self._retry is not None and self._aim_since is not None:
                    # A timed start still waits, VLC playing: the tick takes the source in as
                    # ever (an open now leaves that to the tick below, once).
                    self._follow_arrivals(self._snapshot())
            if self._phase is not _Phase.PIPELINE:
                return  # it fell back
            if self._retry is not None:
                self._emit_timeline()
                return
        self._ahead_late()  # 2.15.2: a point waiting for the part, too long
        part = self._part
        if part is not None and part.recording and not part.ended:
            self._follow_stop(part)  # 2.15: the buffer's start may have moved on
        if self._part_playing and part is not None and part.recording:
            position = self._advance()
            joined = self._joined
            if part.ended and (joined is None or joined[0] != part.sid):
                self._arm_join(part)  # (the buffer may hold its segment by now)
                joined = self._joined
            elif part.ended and joined is not None and joined[1] >= 0:
                self._join_again(part, joined[1])  # (its segment may have been evicted)
                joined = self._joined
            if self._join_at is not None and position >= self._join_at:
                if joined is None or joined[1] < 0:
                    self._hop(at=position)  # 2.15: no join was made: the buffer opens there
                    return
                if self._join_backfill:
                    # 2.15: on into what the channel listed before the buffer, nothing opened
                    _LOG.info("The site's recording ran into what was listed before the buffer.")
                    if self._play_backfill(position, shift=self._join_shift):
                        return
                # 2.15: the recording's stream went on into the buffer: one stream, playing on
                # (VLC opens nothing); should it have ended there, its end opens the buffer.
                _LOG.info("The site's recording ran into the buffer; playing on there.")
                self._base += self._join_shift  # (the picture is at that segment's start)
                self._leave_part()
        elif self._part_playing and part is not None and part.until is None:
            position = self._advance()
            if position >= self._buffer_start():
                self._hop(at=position)  # 2.7: a part without a stop played into the buffer
                return
        if self._deferred is not None:  # waiting for the RAM ring's first state
            # An HLS source may send it only with its next burst. Counted from the disk
            # failure: neither a pause nor an interruption moves the bound; a live site's ad
            # break sends nothing, so it is counted from the break's end (Task 4 M6).
            if self._ad_break:
                self._deferred = self._clock()
            burst = _number(self._snapshot().get("burst_s"))
            if self._clock() - self._deferred > max(self._ready_timeout_s, burst + 2.0):
                _LOG.warning(
                    "The live buffer sent nothing after its disk failed; playing directly."
                )
                self._fall_back(LOST)
            else:
                self._emit_timeline()
            return
        if self._shrink_to is not None and not self._away_from_live():
            self.resize(self._shrink_to)  # back at live: the smaller buffer now
        snapshot = self._snapshot()
        position = self._advance()
        self._check_rate(snapshot, position)
        if self._phase is not _Phase.PIPELINE:
            return  # it crawled at 1x: it plays directly now
        stalled = self._stalled(snapshot)
        self._observe(snapshot, stalled)
        self._say_burst(snapshot)
        lag = max(0.0, self._mean_lag(snapshot, position))
        self._settled.update(self._clock(), lag)
        # An ended source, and a finished playlist (a clip, while it still downloads), have
        # no live edge to stay near: no catch-up, no reopen, and 1x if stay-live had set
        # another rate. A paused player stays where the pause leaves it (StayLive is SHIFTED
        # then, or CATCHING_UP at a speed the user chose while paused, which applies on
        # resume). A stalled source and a starved VLC (libVLC 3 still says Playing then)
        # count as buffering: no rate change and no reopen while nothing arrives.
        live = not self._ended and snapshot.get("finite") is not True
        if live and not self._paused and self._stay.mode is Mode.LIVE:
            self._cushion = max(self._cushion, lag)  # the largest lag at the edge so far
            room = self._live_edge(snapshot) - position
            self._cushion_room = max(self._cushion_room, room)
        # Whether trouble now runs out a cushion, judged before it raises the target.
        cushioned = self._ran_out(snapshot)
        breaking = self._sits_out(snapshot, position)
        if not breaking:
            self._steer_learned(snapshot, position, stalled, cushioned)
        if live and not self._paused:
            if self._comes_back(snapshot, position):
                self._emit_timeline()
                return  # a stream away: VLC waits for its newest start, nothing steers
            if breaking:
                self._sit_out_break(snapshot, position)
                self._emit_timeline()
                return  # nothing steers, reopens or counts trouble in an ad break
            if self._clock_lost(snapshot, position, stalled):
                self._open_again(position)
                if self._phase is _Phase.PIPELINE:
                    self._emit_timeline()
                return
            if self._caption_wait(snapshot, lag):
                self._emit_timeline()
                return  # waiting for the AI captions' distance: nothing to steer
            self._back_off(snapshot, position, stalled, cushioned)
            self._stay.target = self._control_target()
            self._stay.slack = self._target(snapshot) - self._stay.target
            self._stay.hold_reopen = self._just_opened()
            self._stay.burst = self._filter.burst
            self._stay.spare = self._spare()
            self._stay.steady = self._filter.kept <= 0  # no kept burst: the calm band
            self._hold_close()  # a live site's pieces as made, Low or Auto, about a second
            self._stay.caption_floor = self._caption_floor
            self._stay.edge = self._filter.edge(self._clock())  # what a backlog pushes ahead
            self._stay.flooding = self._flooding(snapshot)
            self._stay.spread = self._filter.spread()
            if self._reland(snapshot, lag, position):
                self._emit_timeline()
                return  # the start was picked again
            buffering = (
                stalled or self._playback.state() is PlaybackState.BUFFERING or self._clock_frozen()
            )
            self._learn_landing(lag, disturbed=buffering)
            self._follow_restarts(snapshot)
            decision = self._stay.update(lag, buffering, now=self._clock())
            if self._stay.mode is not Mode.LIVE:
                self._ask_junction(0.0)
            elif not buffering and not self._was_stalled:
                self._ask_junction(decision.junction)
            self._say_nudge(lag, decision)
            self._set_rate(decision.rate)
            self._hold_at_edge(snapshot, position)
            if decision.reopen_live:
                _LOG.debug(
                    "Stay-live reopens at live %.1f s behind (target %.1f s)%s.",
                    lag,
                    self._stay.target,
                    ": a jump instead of a catch-up" if decision.jump else "",
                )
                self._go_live(unpause=False, reopen=True)
                if self._phase is not _Phase.PIPELINE:
                    return
        else:
            self._land_check = None
            self._lost_since = None
            self._ask_junction(0.0)
            self._say_nudge(lag)  # a pause ended it, say
            if not live:
                self._release_caption_wait()  # an ended source: nothing to wait for
            if self._held is not None and not self._paused:
                self._release_hold(snapshot, position)  # an ended source: nothing to wait for
            if not live and not self._paused:
                self._no_live_edge(snapshot, position)
        self._emit_timeline()

    def _say_rate(self, level: int, text: str, *args: Any) -> None:
        """A line about stay-live's rate (2.13.4), at most `_RATE_LINES` a minute, then one
        note (`_RATE_CUT`)."""
        if not _LOG.isEnabledFor(level):
            return
        minute = int(self._clock() // 60)
        if minute != self._rate_minute:
            self._rate_minute, self._rate_lines = minute, 0
        self._rate_lines += 1
        if self._rate_lines <= _RATE_LINES:
            _LOG.log(level, text, *args)
        elif self._rate_lines == _RATE_LINES + 1:
            _LOG.info(_RATE_CUT)

    def _say_nudge(self, lag: float, decision: Optional[Decision] = None) -> None:
        """2.13.4: stay-live's nudge as it starts, turns to another rate and ends (back at
        1x), with its rate, why, the lag and the target, at INFO, so a moment the viewer names
        lines up with the rate VLC played at then (each rate it is set to, a ramp's steps a
        second apart, is said with the detailed log: `_set_rate`)."""
        stay, said = self._stay, self._nudge_said
        peak = stay.nudge
        if said is None and peak == 1.0 or said is not None and peak == said[0]:
            return
        if peak != 1.0:
            self._say_rate(
                logging.INFO,
                "Stay-live%s %.2fx %.1f s behind (target %.1f s): %s.",
                " nudges the rate to" if said is None else "'s nudge turns to",
                peak,
                lag,
                stay.target,
                stay.nudge_reason,
            )
            self._nudge_said = (peak, self._clock() if said is None else said[1])
            return
        assert said is not None
        how = ""
        if decision is not None and decision.reopen_live:
            how = ", for a jump to live" if decision.jump else ", for a reopen at live"
        self._say_rate(
            logging.INFO,
            "Stay-live's %.2fx nudge ends %.1f s behind (target %.1f s) after %.0f s%s.",
            said[0],
            lag,
            stay.target,
            self._clock() - said[1],
            how,
        )
        self._nudge_said = None

    def _flooding(self, snapshot: Mapping[str, Any]) -> bool:
        """The live edge still running ahead of real time, above where it was (see
        `_FLOOD_WINDOW_S`): a connection's backlog still arriving at network speed (a tune's,
        a reopen's, a reconnect's). Said as it starts and ends."""
        now = self._clock()
        level = self._live_edge(snapshot) - now
        rhythm = self._filter.rhythm_for(_number(snapshot.get("burst_s")))
        window, extra = _FLOOD_WINDOW_S, max(_FLOOD_EXTRA_S, rhythm)
        arrived = self._arrived
        arrived.append((now, level))
        while arrived[0][0] < now - window - _FLOOD_HISTORY_S:
            arrived.popleft()
        recent = [mark for when, mark in arrived if when >= now - window]
        before = [mark for when, mark in arrived if when < now - window]
        rising = level - recent[0] > extra
        # Raw TS: an HLS channel's batches (its start's next reload 12 s) are its rhythm.
        hls = snapshot.get("hls") is True
        flooding = rising and not hls and (not before or level - max(before) > extra)
        if self._stay.flooding and not flooding:
            # Settled: the flood was a step of the level, its mean is the window's of before
            # (a pick from it landed 4.5 s above the target): the filter starts afresh.
            self._filter.reset()
        if flooding != self._stay.flooding:
            self._say_rate(
                logging.INFO,
                "The source sends %s real time%s.",
                "far faster than" if flooding else "at about",
                ": stay-live waits for its backlog before judging the lag" if flooding else "",
            )
        return flooding

    def _say_burst(self, snapshot: Mapping[str, Any]) -> None:
        """2.13.4: the source's burst as stay-live counts it (the lag filter's, with its
        hysteresis), at INFO when it changes, with what the helper measures now (the target
        it moves is said only under Auto, and only as the target); and with the detailed log
        what the helper measures, as it moves by `_BURST_STEP_S` or more (it may come and go
        many times a minute)."""
        reported = _number(snapshot.get("burst_s"))
        measured = self._measured_said
        if measured is None:
            self._measured_said = reported
        elif abs(reported - measured) >= _BURST_STEP_S - 1e-9:
            self._measured_said = reported
            self._say_rate(
                logging.DEBUG,
                "The helper measures the source's burst as %.1f s now (was %.1f s).",
                reported,
                measured,
            )
        burst, said = self._filter.burst_for(reported), self._burst_said
        self._burst_said = burst
        if said is None or abs(burst - said) < 1e-9:
            return  # the first is the source's at once (an HLS target duration, say)
        self._say_rate(
            logging.INFO,
            "Stay-live counts the source's burst as %.1f s now (was %.1f s; the helper "
            "measures %.1f s).",
            burst,
            said,
            reported,
        )

    def _forget_restarts(self) -> None:
        """A new source (2.8.5): its restarts and what its helper session was asked start
        afresh."""
        self._junction_sid: Optional[str] = None
        self._restarts = self._steered_cuts = 0  # the helper's counts as last seen
        self._restart_at = -math.inf  # when the source last restarted, by this clock
        self._junction_asked = 0.0  # what the helper was last asked (`set_junction`)

    def _follow_restarts(self, snapshot: Mapping[str, Any]) -> None:
        """2.8.5: the raw TS source's restarts, as the helper counts them. While one came
        within `_JUNCTION_RECENT_S` (and one before it), stay-live takes its lag back at the
        next (`StayLive.junctions`): a quick one takes it, and far behind a slower one too
        (the helper's fallback; on a tune the first quick ones came minutes apart, and a
        target the burst lowered jumped meanwhile). One that took what it was asked stepped
        the lag down: the lag filter starts afresh, and what was asked was taken: the helper
        is told 0 (an ask that came while that restart was held would otherwise stay for the
        next)."""
        if self._sid != self._junction_sid:  # another helper session: its own counts
            self._junction_sid, self._restarts, self._steered_cuts = self._sid, 0, 0
            self._junction_asked, self._restart_at = 0.0, -math.inf
        restarts = int(_number(snapshot.get("restarts")))
        steered = int(_number(snapshot.get("steered")))
        now = self._clock()
        if restarts > self._restarts:
            self._restart_at = now
        if steered > self._steered_cuts:
            self._filter.reset()
            self._stay.absorb()
            if self._sid is not None and self._borrowed is None:  # withdrawn too (not another's)
                self._engine.set_junction(self._sid, 0.0)
            self._junction_asked = 0.0
        self._restarts, self._steered_cuts = restarts, steered
        self._stay.junctions = (
            snapshot.get("hls") is not True
            and restarts >= 2
            and now - self._restart_at <= _JUNCTION_RECENT_S
        )

    def _ask_junction(self, seconds: float) -> None:
        """Ask the helper's next restart to take `seconds` back (2.8.5), in steps of
        `_JUNCTION_STEP_S`, a move of `_JUNCTION_CHANGE_S` at least (or to 0). The caller
        asks only while VLC plays and the source sends: this provider falls silent before
        each restart, and what was asked stands through it (a wait would have taken it back
        at the very restart meant to take it). Nothing new while the lag filter has not
        settled (right after a step its mean still moves: what it reads would be asked
        twice); 0 (leaving live, the lag back in the band) goes at once."""
        if seconds and not self._filter.settled(self._clock()):
            return
        seconds = math.floor(max(0.0, seconds) / _JUNCTION_STEP_S) * _JUNCTION_STEP_S
        sid = self._sid
        if sid is None or self._borrowed is not None or abs(seconds - self._junction_asked) < 1e-9:
            return  # 2.9.7: another's session's restarts are its owner's
        if seconds and abs(seconds - self._junction_asked) < _JUNCTION_CHANGE_S - 1e-9:
            return
        self._junction_asked = seconds
        _LOG.debug("Stay-live asks the stream's next quick restart to take %.1f s back.", seconds)
        self._engine.set_junction(sid, seconds)

    def _learn_landing(self, lag: float, *, disturbed: bool) -> None:
        """A Go live or a jump picked from a settled lag filter's mean (`_start_lags`,
        `LagFilter.settled`), once VLC played it `_LAND_CHECK_S` at 1x in LIVE without a
        wait, a stall, the filter starting afresh (a step, a burst reclassified) or an
        arrival moving its level more than a step (a backlog under a bursty source's burst):
        `_LAND_WEIGHT` of what its landing missed by (the mean lag now less the one
        predicted, less what the filter's mean edge moved meanwhile: the source's doing, not
        the pick's) is added to this tune's offset, up to `_LAND_OFFSET_MAX_S` either way, so
        the next pick lands where it aims (VLC's clock started a little ahead on a sparse-PCR
        channel). Anything else meanwhile measures nothing (a 5 s backlog inside the check
        taught the cap). Kept for the tune only, never with the channel."""
        check = self._land_check
        if check is None:
            return
        opened, predicted, level, marks = check
        if (
            disturbed
            or self._rate != 1.0
            or self._stay.mode is not Mode.LIVE
            or self._filter_marks() != marks
        ):
            self._land_check = None
            return
        if self._clock() - opened < _LAND_CHECK_S - 1e-9:
            return
        self._land_check = None
        # What the pick missed by: the lag now less the one predicted, less what the filter's
        # mean edge moved meanwhile (the source's doing: a backlog, its rhythm's wander).
        missed = lag - predicted - (self._filter.level() - level)
        offset = self._land_offset + _LAND_WEIGHT * missed
        self._land_offset = max(-_LAND_OFFSET_MAX_S, min(_LAND_OFFSET_MAX_S, offset))
        _LOG.debug(
            "A landing missed its pick by %+.2f s; this tune's picks now add %+.2f s.",
            missed,
            self._land_offset,
        )

    def _filter_marks(self) -> tuple[int, int]:
        """How often the lag filter started afresh, and how many arrivals moved its level more
        than a step (`LagFilter.restarts`, `.steps`): a landing measured across either is not
        the pick's error."""
        return self._filter.restarts, self._filter.steps

    def _no_live_edge(self, snapshot: Mapping[str, Any], position: float) -> None:
        """The input ended, or the stream is a finished playlist (a clip): stay-live is not
        consulted. A catch-up it was making stops at 1x (`StayLive.stop`: no nudge left to
        show). A clip still downloading that plays at a speed the user chose comes back to
        1x within the target of its download edge, as a video player does near its
        download, and is live again: it would run dry on a slow one."""
        stay = self._stay
        if stay.mode is Mode.LIVE:
            if self._rate != 1.0 or stay.nudge != 1.0:
                stay.stop()
                self._set_rate(1.0)
            return
        downloading = snapshot.get("finite") is True and not self._ended
        near = self._live_edge(snapshot) - position <= self._target(snapshot)
        if downloading and self._rate > 1.0 and near:
            stay.user_go_live()
            stay.stop()
            self._set_rate(1.0)

    def _reland(self, snapshot: Mapping[str, Any], lag: float, position: float) -> bool:
        """Within `_RELAND_S` of a tune's start, a backlog step (the live edge grew by more
        than `_SETTLE_GROWTH_S` in a tick) that took the lag further above the target is part
        of the landing (`StayLive.landed_further`): raw TS whose backlog came after the hold.
        A dump or a streamed backlog within `_REPICK_S` of the tune's open, after which the
        source flowed on at about real time, that leaves the lag far above the target re-picks
        the start once, as the arrivals settle (`_REPICK_SMOOTH_S`), as Go live would (see
        `REPICK`; no jump's cooldown; a Go live right after it is merged): True then."""
        now = self._clock()
        if now >= self._reland_until and self._repick_step is None:
            return False
        edge = self._live_edge(snapshot)
        grown, self._reland_edge = edge - self._reland_edge, edge
        if grown > _SETTLE_GROWTH_S and now < self._reland_until:
            self._stay.landed_further(lag - self._stay.target)
        if not REPICK or self._repick_until == -math.inf:
            return False
        if snapshot.get("hls") is True:
            # HLS never: its batches (a 12 s one, then the next 3 s later) read as a dump
            # and a flow, and a start picked again ran VLC dry.
            self._repick_until, self._repick_step = -math.inf, None
            return False
        tick, self._repick_seen = max(0.0, now - self._repick_seen), now
        if self._opened_at is None and self._repick_playing is None:
            # VLC plays: a slow open may have outlasted the dump's window, which counts from
            # here then (within the deadline), and its clock has `_REPICK_PLAY_S` to move.
            self._repick_playing = now
            deadline = self._repick_opened + _REPICK_DEADLINE_S
            self._repick_until = min(max(self._repick_until, now + _REPICK_S), deadline)
        played = self._opened_at is None and self._last_ms != 0
        since = now - self._repick_opened
        playing = self._repick_playing
        late = playing is not None and now - playing > _REPICK_PLAY_S
        if since > _REPICK_DEADLINE_S or (not played and late):
            self._repick_until, self._repick_step = -math.inf, None  # never, this tune
            return False
        dump = grown > _REPICK_DUMP_S
        streamed = self._stay.flooding and self._repick_step is None
        if (dump or streamed) and now < self._repick_until:
            # A dump, or a further piece of it, or a backlog streamed at network speed with no
            # tick of it a dump (review N1): the source's own flow is judged from here.
            self._repick_step, self._repick_moved = now, now
            self._repick_peak, self._repick_smooth = (now, edge), True
            return False
        if self._repick_step is None:
            return False
        still = now - self._repick_moved + tick  # since the tick before it last moved
        if still >= _REPICK_GAP_S - 1e-9:
            # It stood still (at the most, ticks work against qualifying; and the tick that
            # ends it reads the same: batches 2.95 s apart were a flow at some phases): a
            # burst, the source's rhythm.
            self._repick_step = None
            return False
        if still > _REPICK_SMOOTH_S + 1e-9:
            self._repick_smooth = False
        if grown >= _ARRIVAL_S:
            self._repick_moved = now
        peak_at, peak_edge = self._repick_peak
        if edge - now > peak_edge - peak_at + _REPICK_RISE_S:
            self._repick_peak, self._repick_smooth = (now, edge), True  # still arriving fast
        if not played or self._just_opened():
            # (Within the reopen hold of another open, a reopen in software say: never two
            # opens in a row. The step stays to be judged once the hold is over.)
            return False
        low, high = _REPICK_RATE
        peak_at, peak_edge = self._repick_peak
        after = now - peak_at
        flowing = (  # as the arrivals settle (see `_REPICK_SMOOTH_S`)
            not self._stay.flooding
            and self._repick_smooth
            and after >= _FLOOD_WINDOW_S - 1e-9
            and low * after <= edge - peak_edge <= high * after
        )
        if after >= _REPICK_FLOW_S - 1e-9:
            # Judged now at the latest, counted from the peak (a fast tail of the dump, or a
            # backlog streamed, is no flow): a steady flow since.
            self._repick_step = None
            flowing = flowing or low * after <= edge - peak_edge <= high * after
        if not flowing:
            return False
        if self._stay.mode is not Mode.LIVE or self._paused:
            return False
        # The mean lag the step leaves (the edge less the position, less half a burst: the
        # mean over one) beyond the target by more than a burst (an uneven batch the rhythm
        # brings is no backlog), and a clean start Go live would pick that gains on it.
        burst = _number(snapshot.get("burst_s"))
        now_lag = edge - position - burst / 2
        if now_lag - self._stay.target <= max(burst, _REPICK_GAIN_S):
            return False
        landing = self._jump_lag()
        if landing is None or now_lag - landing < max(_REPICK_GAIN_S, burst / 2):
            return False
        _LOG.debug("A backlog %.1f s behind right after the start: picked again.", now_lag)
        self._repick_until, self._repick_step = -math.inf, None  # once a tune
        # The step is taken in at once: the pick reads the edge now, not the lag filter's
        # mean from before it (which arrived over several ticks, none a step on its own).
        self._filter.reset()
        self._go_live(unpause=False, build=False)
        self._reopened_at = self._clock()  # a Go live right after it opens nothing more
        self._stay.picked_again()  # the tune's one skip: what comes after is caught up
        return True

    def _back_off(
        self, snapshot: Mapping[str, Any], position: float, stalled: bool, cushioned: bool
    ) -> None:
        """Trouble: a starvation or a stall that ran out the cushion. Under any latency
        stay-live owes a slow-down back to the target (`StayLive.trouble`: once VLC played a
        second short of it, beyond its budget); under Auto the learned target heard of it
        already (`_feed_learned`), and its rise comes with it.

        Counted only while stay-live is LIVE (the caller skips paused and ended sessions),
        and trouble only once it ran out a cushion (`cushioned`: `_ran_out`, judged before
        the learned target rose with it).
        """
        now = self._clock()
        if self._stay.mode is not Mode.LIVE:
            return
        if stalled or self._starved(snapshot, position):
            fresh = self._troubled_at is None or now - self._troubled_at > _CALM_S
            self._troubled_at = now
            if fresh and cushioned:
                self._stay.trouble()

    def _ran_out(self, snapshot: Mapping[str, Any]) -> bool:
        """VLC running dry (or a stall) now runs out a cushion: the lag, and the media VLC had
        ahead of it, had reached the target since the tune (less `_BELOW_TARGET_S`; under
        Auto, less stay-live's band as wide as the estimate's wander, not the budget's
        widening: a learned rise within it is drift, built by nothing, so the lag in the band
        is at the target; at most `_CUSHION_BAND_SHARE` of the target),
        or the tune started at a pick chosen for it, or stay-live accepted the start's
        shortfall (nothing further back was buffered: it never had the cushion, so running
        dry is trouble all the same). A lag within a steady source's calm band
        (`StayLive.calm`) is at the target too: a start that landed short inside it is never
        built, nor its shortfall accepted (review R1)."""
        target = self._target(snapshot)
        below = max(_BELOW_TARGET_S, self._stay.calm(-1))
        if self._learned is not None:
            # At most half the target: a band as wide as a one-second target, or widened by the
            # wander a dry run itself made, would read any lag as the cushion.
            band = min(self._stay.dead_band(), _CUSHION_BAND_SHARE * target)
            below = max(below, band)
        # The media VLC had ahead of it reached it too: the mean lag also counts how late the
        # source is (carried on at real time through a silence, it read 0.9 s after a dry run
        # while VLC held 0.2 s), which is no cushion.
        cushion = min(self._cushion, self._cushion_room)
        return cushion >= target - below or self._stay.shortfall_accepted

    def _learn(
        self, *, direct: bool = False, learned_only: bool = False, software: bool = False
    ) -> None:
        """Keep what the channel taught (Auto's learned target, a locked rate, playing
        directly, decoding in software) for its next tune. Under Auto the learned target,
        and no 2.0.2 `extra` (it was read as the prior: left, it would be read so again);
        under another latency what Auto learned before stays as it was. `learned_only` (the learned
        target's own saves: trouble, a move worth saying, the tune's end): the lock, direct play and
        software decoding as the store has them now, so a lock restored at the tune and expired
        since is not set again."""
        learned = self._learned
        if learned_only:
            if learned is None:
                return
            stored = self._memory
            if self._tuning is not None and self._channel:
                stored = self._tuning.get(self._channel)  # (an expired lock reads as none)
            self._memory = Tuning(
                None,
                stored.rate_locked,
                stored.direct,
                learned.learned(),
                software=stored.software,
                max_height=stored.max_height,
                heights=stored.heights,
            )
            if self._tuning is not None:
                self._tuning.remember(self._channel, self._memory)
            return
        locked, direct = self._stay.rate_locked, self._memory.direct or direct
        software = self._memory.software or software
        cap, heights = self._memory.max_height, self._memory.heights
        if learned is not None:
            self._memory = Tuning(
                None,
                locked,
                direct,
                learned.learned(),
                software=software,
                max_height=cap,
                heights=heights,
            )
        else:
            self._memory = Tuning(
                self._memory.extra,
                locked,
                direct,
                self._memory.learned,
                software=software,
                max_height=cap,
                heights=heights,
            )
        if self._tuning is not None:
            self._tuning.remember(self._channel, self._memory)

    def _new_learned(self) -> LearnedTarget:
        """The channel's learned target for this tune: from what it taught (or a 2.0.2
        `extra`, read as a prior), on Normal's floor, with the run's burst floor switch; on a
        source that reads its prefetch pieces as they are made, as `_follow_prefetch` set it."""
        memory = self._memory
        learned = LearnedTarget(
            memory.learned,
            memory.extra,
            floor=start_target(AUTO),
            segment_floor=SEGMENT_FLOOR,
        )
        if self._prefetching:
            learned.streams()
        return learned

    def _follow_prefetch(self, snapshot: Mapping[str, Any]) -> None:
        """Whether the source reads its playlist's prefetch pieces as they are made (2026-11-25:
        `prefetching`, as an HLS source's states say; a state before one is known says
        nothing). While it does, Low's and Stable's targets are their own
        (`PREFETCH_TARGETS`), Low and Auto are held close (`_close_to_live`), and under Auto
        the learned target streams (`LearnedTarget.streams`: its floor a second, and the need
        an earlier tune of the channel remembered, one learned from whole pieces that held a
        live site's start ~6 s back, no longer standing in for this tune's own); the steered
        target follows at once, either way. The channel's next save keeps what this tune
        learned."""
        if snapshot.get("hls") is not True:
            return
        prefetching = snapshot.get("prefetching") is True
        if prefetching == self._prefetching:
            return
        self._prefetching = prefetching
        learned = self._learned
        if learned is not None:
            burst = self._filter.burst_for(_number(snapshot.get("burst_s")))
            before, remembered = learned.target(burst), learned.arrivals.remembered
            learned.streams(prefetching)
            self._steered.shift(learned.target(burst) - before)
            if prefetching and remembered is not None:
                _LOG.info(
                    "The channel's pieces come as they are made: its remembered need is set aside."
                )
        self._hold_close()  # (at the target the floor now gives)

    def _spare(self) -> float:
        """Under Auto, a kept burst's target holds the burst's room and its own margin: a lag
        under it by half that burst still leaves VLC the margin (`StayLive.spare`). Only the
        part of the target in force the burst holds (review I4): not what a learned need above
        the burst, or the AI captions' floor, set (under a 13 s floor the captions were 6 s
        short of their lead before anything built it back)."""
        learned, kept = self._learned, self._filter.kept
        if learned is None or kept <= 0:
            return 0.0
        held = learned.target(kept) - learned.target(0.0)
        return max(0.0, min(kept / 2, held, self._stay.target - self._caption_floor))

    def _forget_holds(self) -> None:
        """The hold's view of the source's silences starts afresh (a tune, a new helper
        session): when it last sent again after one, the last tick's quiet, whether that was
        one VLC had room for, a trickle to prove, a reconnect, and VLC's room as it began; and
        no ad break is known (the new session's state says if one goes on)."""
        self._sending_since = -math.inf
        self._quiet_before = 0.0
        self._was_abnormal = self._unproven = self._reconnect_seen = False
        self._room_before = 0.0
        self._ad_break, self._ad_over, self._ad_held = False, None, False
        self._froze_owed = self._sound_owed = False  # the watches' verdicts in a break
        self._ad_began, self._ad_spent = 0.0, False
        self._back_from = self._back_since = None  # nor a stream away

    def _forget_feed(self) -> None:
        """What `_feed_learned` keeps between ticks starts afresh (a tune, a new stream)."""
        self._stall_on = self._stall_counted = self._stall_dry = False
        self._stall_low = math.inf
        self._dry_at = self._headroom = self._fed_at = None

    def _steer_learned(
        self, snapshot: Mapping[str, Any], position: float, stalled: bool, cushioned: bool
    ) -> None:
        """Each tick under Auto: feed the learned target (`_feed_learned`), then move the
        target stay-live steers by (`SteeredTarget`) towards it, for the source's burst as
        the lag filter has it (with hysteresis: never the helper's own, whose one-off
        backlog "burst" would lift the target), and say a move of `_LOG_STEP_S` or more."""
        learned = self._learned
        if learned is None:
            return
        now = self._clock()
        dt = 0.0 if self._fed_at is None else min(max(0.0, now - self._fed_at), _PLAYED_MAX_S)
        burst = self._filter.burst_for(_number(snapshot.get("burst_s")))
        last, self._steer_burst = self._steer_burst, burst
        moved = last is not None and abs(burst - last) > 1e-9
        if moved:  # what the source's burst moves (the filter's hysteresis held it) at once
            assert last is not None
            self._steered.shift(learned.target(burst) - learned.target(last))
        warm, before = learned.arrivals.warm, learned.target(burst)
        trouble = self._feed_learned(snapshot, position, stalled, cushioned, dt)
        self._fed_at = now
        raw = learned.target(burst)
        if learned.arrivals.warm and not warm and learned.arrivals.remembered is None:
            # Measured now: the burst no longer stands in for the need, what it held goes
            # at once, as the burst's own moves do (a one-off first "burst", learned only).
            self._steered.shift(min(0.0, raw - before))
        # A rise trouble made comes at once, with its owed slow-down (`StayLive.trouble`).
        target = self._steered.update(raw, dt, trouble=trouble and raw > before + 1e-9)
        need = learned.need(burst)
        said = self._said
        if said is None:
            self._said = (target, need, burst)
        elif abs(target - said[0]) >= _LOG_STEP_S - 1e-9:
            if trouble:
                why = "trouble"
            elif abs(burst - said[2]) > 1e-9:
                why = "the source's burst"
            elif abs(need - said[1]) > 1e-9:
                why = "arrivals"
            else:
                why = "quiet"
            _LOG.info(
                "The learned live target is now %.1f s (was %.1f s): %s.", target, said[0], why
            )
            self._said = (target, need, burst)
            self._learn(learned_only=True)

    def _feed_learned(
        self,
        snapshot: Mapping[str, Any],
        position: float,
        stalled: bool,
        cushioned: bool,
        dt: float,
    ) -> bool:
        """Tell the learned target this tick (its integration contract):

        - the live edge, every tick the pipeline plays on (`arrivals.add`; not while the
          session waits for the helper, retries an open or defers one: no edge then, but for
          a timed start's wait, `_follow_arrivals`); a VLC reopen restarts nothing there, only
          another stream from the helper does (`_recover`);
        - a stall once when it begins (the bound passed: silence beyond the helper's burst
          plus `STALL_S`), with that burst (0 for a stall the 2 s bound found), only while
          stay-live is live and after the cushion (`_ran_out`): `stalled()`, which notes it
          (trouble only once VLC runs dry: a stall the target covered is none); and, should it
          end without VLC running dry, the least headroom VLC had meanwhile: `absorbed()`;
        - VLC running dry while live, once per dry run (a refill's flicker within `_CALM_S` is
          the same one), under the same conditions or inside a counted stall: `starved()`;
        - when a batch begins, VLC's headroom on the tick before less its caching, if VLC is
          not dry and was not within `_CALM_S` (the batch that ends a dry run is none), under
          the same conditions: `near_miss()`;
        - `dt` of playing at the live edge (not paused, not time-shifted, not dry): `played()`.

        True when trouble was told (the steered target follows at once). What it learned is
        then kept for the channel (`_learn`)."""
        learned = self._learned
        assert learned is not None
        now = self._clock()
        edge = self._live_edge(snapshot)
        began = learned.arrivals.add(now, edge)
        learned.reported(_number(snapshot.get("burst_s")), now)
        headroom = edge - position
        dry = self._starved(snapshot, position)
        burst = self._filter.burst_for(_number(snapshot.get("burst_s")))
        live = (
            self._stay.mode is Mode.LIVE
            and not self._paused
            and not self._ended
            and snapshot.get("finite") is not True
        )
        counts = live and cushioned
        trouble = False
        before, self._headroom = self._headroom, headroom
        was_dry = self._dry_at is not None and now - self._dry_at <= _CALM_S
        quiet = self._quiet_room
        if quiet is not None and (dry or not live):
            self._quiet_room = quiet = None  # VLC ran dry itself (counted below), or left live
        if began and quiet is not None:
            # A timed start gave way to this silence while VLC played at live: what that
            # picture would have had left now, had it played on (`_note_quiet_room`).
            self._quiet_room = None
            left = quiet[1] - (now - quiet[0])
            if left > 0:
                learned.near_miss(left - _CACHING_S, burst)
            else:
                learned.starved(burst)  # it would have run dry
                trouble = True
        elif began and counts and not dry and not was_dry and before is not None:
            learned.near_miss(before - _CACHING_S, burst)
        if stalled and not self._stall_on:
            self._stall_on, self._stall_counted = True, counts
            self._stall_low, self._stall_dry = headroom, dry
            if counts:
                learned.stalled(self._burst(snapshot))  # the bound's own burst
        elif stalled:
            self._stall_low = min(self._stall_low, headroom)
            self._stall_dry = self._stall_dry or dry
        elif self._stall_on:
            if self._stall_counted and not self._stall_dry:
                learned.absorbed(self._stall_low, burst)
            self._stall_on = self._stall_counted = False
        if dry and live:
            fresh = self._dry_at is None or now - self._dry_at > _CALM_S
            self._dry_at = now
            # Inside a stall told while it counted: the target it raised (none now, but a
            # cushion judged against it) does not hide VLC running dry.
            if fresh and (cushioned or (self._stall_on and self._stall_counted)):
                learned.starved(burst)
                trouble = True
        elif live and not dry and dt > 0:
            learned.played(dt)
        if trouble:
            self._learn(learned_only=True)
        return trouble

    def _clock_lost(self, snapshot: Mapping[str, Any], position: float, stalled: bool) -> bool:
        """VLC plays with media ahead and the source sending, but its clock, which moved since
        the open, stood still (`VlcClock.frozen`) all along for `_CLOCK_LOST_S`: libVLC 3
        reads 0 after a stream's clock stepped back below where it opened, as long as hours,
        while the picture plays on (measured). As a starved VLC (`_clock_frozen`) the position
        would stand still, stay-live wait and the lag grow a second a second. Counted from
        when all of that holds: a stall's or a starvation's own time counts for nothing (VLC
        says Playing then, and refills after it with its clock standing still). In a server
        part (2.7) VLC waiting at what the part fetched so far is starved, not lost."""
        suspect = (
            self._playback.state() is PlaybackState.PLAYING
            and self._vlc.changes > 0
            and self._vlc.frozen()
            and not stalled
            and self._playing_edge(snapshot) - position > _EDGE_S
        )
        if not suspect:
            self._lost_since = None
            return False
        now = self._clock()
        if self._lost_since is None:
            self._lost_since = now
        return now - self._lost_since >= _CLOCK_LOST_S - 1e-9

    def _playing_edge(self, snapshot: Mapping[str, Any]) -> float:
        """The most VLC can have played: the live edge, or in a server part (2.7) what the
        part has fetched so far."""
        part = self._part
        if self._part_playing and part is not None and part.offset is not None:
            return part.offset + self._live_edge(self._engine.snapshot(part.sid))
        return self._live_edge(snapshot)

    def _open_again(self, position: float) -> None:
        """VLC's clock is lost (`_clock_lost`): open again, at live when stay-live is there,
        else where VLC got to: the position its clock stood at and what it played since."""
        _LOG.warning(
            "VLC's clock stood still %.0f s while it played; opening the stream again.",
            self._vlc.still,
        )
        self._lost_since = None  # once more after as long, should nothing open
        if self._stay.mode is Mode.LIVE:
            self._go_live(unpause=False, reopen=True)
        else:
            self._seek(position + self._vlc.still * self._rate)

    def _starved(self, snapshot: Mapping[str, Any], position: float) -> bool:
        """VLC met the live edge and waits there (libVLC 3 says Playing, its clock stands still),
        or is held before it would (`_hold_at_edge`: as good as dry, wherever it was held)."""
        if self._caption_held is not None:
            return False  # the AI captions' wait (2.9), VLC held on purpose
        if self._held is not None:
            return True
        waiting = self._playback.state() is PlaybackState.BUFFERING or self._clock_frozen()
        return waiting and self._live_edge(snapshot) - position <= _EDGE_S

    def _check_rate(self, snapshot: Mapping[str, Any], position: float) -> None:
        """Rate health: did VLC play at the rate set? Judged on VLC's own clock, in its steps.

        Counted only while stay-live is LIVE (not paused), VLC plays, at least
        `_MEASURE_AHEAD_S` is ahead at both ends of each tick, and from `_RATE_GRACE_S` after
        an opened stream plays or VLC was at the live edge (its restart after running dry is
        no crawl). VLC's progress over a counted stretch is what its clock stepped (2.1: a
        sparse-PCR channel's reading steps by 2 s every 2 s, so a tick says nothing),
        against what the rates asked meanwhile. A stretch starts at VLC's first step once
        counting starts (never a whole step against part of its time) and ends at a later
        step; a step that is late or missing (twice as long) counts at its end, and only a
        clock that stood still a whole window and two holds counts as nothing played.
        `RateHealth` judges windows of at least two stretches, so they close at a step. At a
        rate other than 1x that stay-live set, a crawl locks the rate at 1x at once for the
        channel. At 1x, an HLS channel that still crawls plays directly (`CRAWLING`). The
        caller returns if it fell back.
        """
        now = self._clock()
        ahead = self._live_edge(snapshot) - position
        state = self._playback.state()
        at_edge = ahead <= _EDGE_S or state is PlaybackState.BUFFERING
        if self._rate_from is not None and (at_edge or self._stalled(snapshot)):
            self._rate_from = max(self._rate_from, now + _RATE_GRACE_S)
        mark, self._rate_mark = self._rate_mark, (now, ahead, position)
        if self._rate_from is not None and mark is not None:
            wait = self._break_wait(snapshot, mark[2], position)
            if wait > 0:
                self._rate_from = max(self._rate_from, now + wait + _RATE_GRACE_S)
        counted = (
            mark is not None
            and self._stay.mode is Mode.LIVE
            and not self._paused
            and not self._ended
            and self._rate_from is not None
            and mark[0] >= self._rate_from
            and state is PlaybackState.PLAYING
            and min(mark[1], ahead) >= _MEASURE_AHEAD_S
        )
        vlc, at_1x, stretch = self._vlc, self._rate == 1.0, self._progress
        if not counted:
            self._progress = None
            return
        if stretch is None or stretch.at_1x != at_1x:
            # Counting starts (again): a stretch starts at VLC's next step, so it never books
            # a whole step against part of its time.
            self._progress = _Progress(at_1x, vlc.changes, None)
            return
        health = self._crawl if at_1x else self._health
        if vlc.changes != stretch.changes:
            end = vlc.at_change  # up to VLC's last step
            if stretch.start is None:
                self._progress = _Progress(at_1x, vlc.changes, end)
                return
        elif stretch.start is not None and min(vlc.still, vlc.played - stretch.start.played) >= max(
            health.window, _FROZEN_HOLDS * vlc.hold(), vlc.changed_hold(self._rate)
        ):
            # VLC's clock really stood still a whole window: that much was played of nothing.
            # A step that is only late (or missing: twice as long) counts at its end, and so
            # does the first of a cadence that just turned coarse (`VlcClock.changed_hold`).
            end = vlc.mark()
        else:
            return
        self._progress = _Progress(at_1x, vlc.changes, end)
        wall = end.played - stretch.start.played
        if wall <= 0:
            return
        played = end.progress - stretch.start.progress
        rate = (end.asked - stretch.start.asked) / wall
        if not at_1x:
            if self._stay.rate_locked:
                return
            if self._health.add(wall, played, rate):
                self._stay.lock_rate()
                self._set_rate(1.0)
                _LOG.info(
                    "VLC played this channel at %.0f%% of the speed asked: staying at 1x on it",
                    100 * self._health.share,
                )
                self._learn()
        elif snapshot.get("hls") is True:
            if self._crawl.add(wall, played, 1.0):
                _LOG.info(
                    "VLC played this HLS channel at %.0f%% speed through the time-shift buffer "
                    "even at 1x: playing it directly",
                    100 * self._crawl.share,
                )
                self._learn(direct=True)
                self._fall_back(CRAWLING)

    def _hold_at_edge(self, snapshot: Mapping[str, Any], position: float) -> None:
        """Hold VLC before it runs dry, and play it again once the cushion is back (2.8.8,
        `_HOLD_AT_S`). Held, VLC reports BUFFERING: a starvation to the learned target and
        to stay-live's trouble, as VLC run dry was (no rate change, no reopen meanwhile)."""
        now = self._clock()
        edge = self._live_edge(snapshot)
        ahead = edge - position
        quiet = now - self._edge_moved
        reported = _number(snapshot.get("burst_s"))
        rhythm = max(self._filter.rhythm_for(reported), reported)
        beyond = quiet - _HOLD_BURSTS * rhythm
        if quiet < _HOLD_QUIET_S:
            self._room_before = ahead + quiet  # VLC's cushion as a silence would begin
        # A silence past its bursts that VLC had room for (its usual gap and some): no hiccup
        # at the edge, nor the shortfall before each burst stay-live builds away (2.0.1). It
        # holds VLC early only for a source that showed bursts this tune: a steady one's
        # hiccup VLC has room for (Stable, a radio station, Auto at 5 s and more) plays
        # through as in 2.8.8, its trickle after it still to prove.
        bursty = max(rhythm, self._filter.kept) > 0
        room = max(_HOLD_ROOM_S, rhythm + _HOLD_EARLY_S + _HOLD_QUIET_S)
        abnormal = quiet > rhythm + _HOLD_QUIET_S and self._room_before >= room - 1e-9
        reconnecting = snapshot.get("reconnecting") is True
        if quiet < self._quiet_before:  # it sends again
            if self._quiet_before >= _HOLD_BURSTS * rhythm + 1.0:
                # ... after a silence: what came since counts from the level before it (the
                # burst that ended it too: VLC was held a burst longer without it) ...
                self._sending_since = next(
                    (when for when, _ in reversed(self._arrived) if when < now - 1e-9), now
                )
                # ... and after one VLC had room for, or a reconnect, it trickles until it
                # proves it does not (its first seconds at the edge played in fits)
                self._unproven = self._unproven or self._was_abnormal or self._reconnect_seen
            self._reconnect_seen = False  # a reconnect is the silence it ends, or none
        self._reconnect_seen = self._reconnect_seen or reconnecting
        self._quiet_before, self._was_abnormal = quiet, abnormal
        # Judged over sending time only: right after a silence the window holds the silence.
        window = max(_HOLD_RATE_S, 2 * rhythm)
        sending = now - self._sending_since
        rate = self._arrival_rate(window) if sending >= window else None
        # Real time proven: what came since it sent again (a burst's landing at once).
        since = self._arrival_rate(sending) if sending >= _HOLD_PROVE_S else None
        if since is not None and since >= _HOLD_FLOWING:
            self._unproven = False
        trickle = rate < _HOLD_TRICKLE if rate is not None else self._unproven
        if self._held is None:
            dry = self._starved(snapshot, position)
            if dry and not self._dry_now:
                self._dry_before, self._dry_seen = self._dry_seen, now
            self._dry_now = dry
            # Run dry already (libVLC 3 says Playing, its clock standing still): held all the
            # same, so it plays again from a pause, its clock started afresh. Only an earlier
            # dry run counts, not this one.
            earlier = self._dry_before if dry else self._dry_seen
            armed = now - earlier <= _HOLD_AFTER_S
            # (the first time too, for a bursty source; raw TS: an HLS source's late segment
            # stays as it was)
            soon = bursty and abnormal and not dry and ahead <= _HOLD_EARLY_S
            soon = soon and not snapshot.get("hls")
            if (
                self._playback.state() in (PlaybackState.PLAYING, PlaybackState.BUFFERING)
                and not self._just_opened()
                and (soon or armed and ahead <= _HOLD_AT_S and (beyond >= _HOLD_QUIET_S or trickle))
            ):
                _LOG.debug(
                    "Held at the edge: %.1f s ahead, the source quiet %.1f s%s.",
                    ahead,
                    quiet,
                    "" if rate is None else f", sending at {100 * rate:.0f}% of real time",
                )
                if not dry:
                    self._dry_before, self._dry_seen = self._dry_seen, now
                self._held = now
                self._playback.hold(True)
            return
        cushion = ahead >= self._hold_cushion()
        proven = rate >= _HOLD_FLOWING if rate is not None else not self._unproven
        flowing = proven or now - self._held >= _HOLD_MAX_S
        if quiet < _HOLD_QUIET_S and cushion and flowing:
            self._release_hold(snapshot, position)

    def _hold_cushion(self) -> float:
        """What a hold at the edge (`_hold_at_edge`, an ad break's) plays again with: that share
        of stay-live's target, at least `_HOLD_MIN_S`; held close to live (`_close_to_live`),
        never more than the target (`_HOLD_MIN_S` is four times Low's: caught up after)."""
        target = self._stay.target
        cushion = max(_HOLD_MIN_S, _HOLD_SHARE * target)
        return min(cushion, target) if self._close_to_live() else cushion

    def _sits_out(self, snapshot: Mapping[str, Any], position: float) -> bool:
        """A live site's ad break goes on (the helper skips its pieces: `ad_break`), or VLC
        waits for the channel's first bytes after it, or, held or dry at the edge, fills up
        again with them: none of it is the channel's rhythm or trouble. Nothing tells the
        learned target (no starvation, near-miss, stall or time played), stay-live steers
        nothing, and nothing opens the stream again. Once VLC plays with media ahead again
        (or `_AD_AFTER_S` after the break), the source's rhythm is measured afresh, as after
        a stall: its standing edge was no gap, its first arrival after it no batch."""
        if self._ad_break:
            return True
        over = self._ad_over
        if over is None:
            return False
        held = self._held is not None and self._ad_held
        # (Until the channel's first bytes after it came, VLC may run dry any moment; the start
        # of what came after it, opened at its newest, still opens: `_comes_back`.)
        opening = self._playback.state() is not PlaybackState.PLAYING
        waiting = held or self._edge_moved <= over or opening or self._starved(snapshot, position)
        if waiting and self._clock() - over < _AD_AFTER_S:
            return True
        self._ad_over, self._ad_held = None, False
        if self._learned is not None:
            self._learned.arrivals.reset()
        self._forget_feed()
        self._filter.reset()
        self._stay.source_stepped()
        return False

    def _at_live(self) -> bool:
        """The viewer plays at the live edge (not paused, not time-shifted)."""
        return self._stay.mode is Mode.LIVE and not self._paused

    def _comes_back(self, snapshot: Mapping[str, Any], position: float) -> bool:
        """2026-11-25 (the owner): a live site's stream that was away while VLC waited at live
        (held, or dry at the edge: an ad break skipped, or its source silent `_AWAY_S`, a drop
        or a restart) plays from its newest once it comes back. Its live edge then is kept
        (`_back_from`); VLC is held, its last picture on, never played on from where it waited;
        once the channel sends again, the start Go live takes (timed under Low and Auto, today's
        otherwise, `_back_pick`) of what came after it opens, as soon as one lands at the
        target; with none in `_BACK_WAIT_S`, VLC plays on as ever. A viewer who paused or
        went back meanwhile stays where they are. True while it waits or as it opened (the
        tick does nothing more); during an ad break the break's own hold goes on (False)."""
        if self._back_from is None:
            silent = self._prefetching and self._since_edge_moved(snapshot) >= _AWAY_S
            waited = self._held is not None or self._starved(snapshot, position)
            if self._ended or not self._at_live() or not (self._ad_break or silent) or not waited:
                return False
            self._back_from = self._live_edge(snapshot)
            _LOG.info("The channel's stream is away; once it comes back it plays from its newest.")
        if not self._at_live() or self._ended:
            self._back_from = self._back_since = None  # (the viewer left live: as ever)
            return False
        if self._ad_break:
            self._back_from = max(self._back_from, self._live_edge(snapshot))
            return False  # (its hold is the break's: `_sit_out_break`)
        now, edge = self._clock(), self._live_edge(snapshot)
        if (
            self._held is None
            and self._retry is None
            and self._playback.state() in (PlaybackState.PLAYING, PlaybackState.BUFFERING)
        ):
            self._held = now  # its last picture stays; run dry, it would play on from there
            self._playback.hold(True)
        if edge <= self._back_from + 1e-6:
            return True  # nothing came since
        if self._back_since is None:
            # It sends again: what comes first after it is no batch of the channel's rhythm,
            # and the lag filter's edge is the one before it (as after a break, `_sits_out`).
            self._back_since = now
            if self._learned is not None:
                self._learned.arrivals.reset()
            self._forget_feed()
            self._filter.reset()
            self._stay.source_stepped()
        pick = self._back_pick(snapshot)
        if pick is None:
            if now - self._back_since < _BACK_WAIT_S - 1e-9:
                return True
            _LOG.info(
                "The channel's stream came back, with no start of it in %.0f s: playing on.",
                _BACK_WAIT_S,
            )
            self._end_aim()
            self._back_from = self._back_since = None
            return False
        _LOG.info(
            "The channel's stream came back: playing its newest, %.1f s behind (aim %.1f s).",
            pick[1],
            self._aim(snapshot),
        )
        # (After a break, `_sits_out` goes on sitting out until VLC plays with media ahead.)
        if not self._open_at(pick[0]):
            self._retry = _Retry.REOPEN  # (the tick tries again, as stay-live's reopen)
            return True
        self._reopened_at = self._clock()
        self._stay.user_go_live()
        self._stay.landed(pick[1] - self._aim(snapshot), build=False)
        self._arm_caption_wait()
        return True

    def _back_pick(self, snapshot: Mapping[str, Any]) -> Optional[tuple[int, float]]:
        """The start a stream that came back opens at now (`_comes_back`), of what came after
        it only, and the lag it gives: Go live's (timed where starts are, `_timed_start`, else
        today's `_live_start`), None while none lands at the target yet."""
        self._starts_from = self._back_from
        try:
            if self._aiming():
                pick = self._timed_start(snapshot)
                if pick is None and self._aim_off:
                    pick = self._live_start(cushion=True)
            else:
                pick = self._live_start(cushion=True)
        finally:
            self._starts_from = None
        self._aim_quiet = None  # (the silence it came back from was counted as it came)
        return pick

    def _sit_out_break(self, snapshot: Mapping[str, Any], position: float) -> None:
        """In a live site's ad break VLC is held at the edge before it runs dry (its last
        picture stays; run dry, libVLC 3 drops pictures and sound when media comes again), a
        hold made before the break waits for its end too; once it ended, VLC plays again as
        soon as the channel's pieces gave it a cushion (as `_hold_at_edge`'s does)."""
        self._lost_since = self._land_check = None  # (the break's still clock is neither)
        now, ahead = self._clock(), self._live_edge(snapshot) - position
        if self._held is not None:
            if self._ad_break:
                self._ad_held = True
            elif self._ad_held:
                cushion = ahead >= self._hold_cushion()
                if now - self._edge_moved < _HOLD_QUIET_S and cushion:
                    self._release_hold(snapshot, position)
            return
        if (
            self._ad_break
            and self._playback.state() in (PlaybackState.PLAYING, PlaybackState.BUFFERING)
            and not self._just_opened()
            and ahead <= _HOLD_AT_S
        ):
            _LOG.debug("Held at the edge for an ad break: %.1f s ahead.", ahead)
            self._held, self._ad_held = now, True
            self._playback.hold(True)

    def _arrival_rate(self, seconds: float) -> Optional[float]:
        """What the live edge advanced over the last `seconds`, against real time (1.0: as
        it plays); None before that long was seen (`_flooding` keeps the arrivals)."""
        arrived = self._arrived
        if not arrived:
            return None
        now, level = arrived[-1]
        then = next((mark for mark in reversed(arrived) if mark[0] <= now - seconds + 1e-9), None)
        if then is None:
            return None
        return (level + now - then[1] - then[0]) / (now - then[0])

    def _release_hold(self, snapshot: Mapping[str, Any], position: float) -> None:
        held, self._held = self._held, None
        self._ad_held = False
        if held is None:
            return
        _LOG.info(
            "VLC waited %.1f s for the channel, held before it ran dry; %.1f s ahead again.",
            self._clock() - held,
            self._live_edge(snapshot) - position,
        )
        self._playback.hold(False)

    @staticmethod
    def _break_wait(snapshot: Mapping[str, Any], before: float, position: float) -> float:
        """The largest timestamp jump the helper left out of its timeline (`breaks`) that VLC
        met since it was at `before`, or meets next (within `_BREAK_NEAR_S`); 0.0: none. VLC
        may wait such a jump out, its clock standing still with media ahead (2.8.8: read as
        a crawl to 21%, which kept a channel at 1x for a day)."""
        return max(
            (
                _number(seconds)
                for where, seconds in snapshot.get("breaks") or ()
                if before - _BREAK_NEAR_S < _number(where) <= position + _BREAK_NEAR_S
            ),
            default=0.0,
        )

    def _lag(self, snapshot: Mapping[str, Any], position: float) -> float:
        """Seconds behind the live edge; for a bursty source, the mean over a burst.

        Between bursts the edge stands still while the position moves on, so the lag is a
        sawtooth falling from its peak when a burst lands. Its mean over a burst is the
        current lag plus the time since the edge last moved, less half a burst: known from
        the first sample, with no window to fill after a (re)open (see `_burst_shift`).
        """
        return self._live_edge(snapshot) - position + self._burst_shift(snapshot)

    def _burst_shift(self, snapshot: Mapping[str, Any]) -> float:
        """What a bursty source adds to the current lag for its mean: since the edge moved,
        less half a burst; 0 for a steady source. A burst later than `STALL_S` is a stall,
        not the sawtooth: the time since the edge moved counts up to there only.
        """
        burst = self._burst(snapshot)
        if burst <= 0:
            return 0.0
        return min(self._since_edge_moved(snapshot), burst + STALL_S) - burst / 2

    def _stalled(self, snapshot: Mapping[str, Any]) -> bool:
        """The source sent nothing for a burst plus `STALL_S` (a steady one: `STALL_S`; one
        whose burst the lag filter keeps: that burst's, as it may come again any moment)."""
        if self._ended:
            return False  # its input is over: nothing more is expected
        limit = self._burst(snapshot) + STALL_S
        return self._since_edge_moved(snapshot) > limit

    def _clock_frozen(self) -> bool:
        """VLC reports Playing but its clock stood still clearly longer than it steps (it is
        starved): past `VlcClock.hold()`, 1.5 learned intervals plus a quarter second."""
        playing = self._playback.state() is PlaybackState.PLAYING
        return playing and self._vlc.frozen()

    def _follow_arrivals(self, snapshot: Mapping[str, Any]) -> None:
        """While a timed start waits for its moment (`_timed_start`, up to `_AIM_WAIT_S`) the
        source's arrivals are taken in as on any tick: the lag filter's edge (`_observe`),
        which places the start, and the learned target's (`arrivals.add`). VLC plays on
        meanwhile, so nothing else is judged; a gap in them would read as a wait of the
        source's (in a simulated 1.5 s wait, Auto's need rose from 1.15 to 1.85 s)."""
        self._observe(snapshot, self._stalled(snapshot))
        if self._learned is not None:
            self._learned.arrivals.add(self._clock(), self._live_edge(snapshot))

    def _observe(self, snapshot: Mapping[str, Any], stalled: bool) -> None:
        """Give the lag filter this tick's live edge. A stalled source adds nothing (its
        standing edge is no rhythm), and the filter starts afresh once it sends again: it may
        come back ahead or behind where it was, a step taken in at once, not as a drift
        (and no landing's: stay-live steers what it left as ever, `source_stepped`)."""
        if stalled:
            self._was_stalled = True
            return
        if self._was_stalled:
            self._was_stalled = False
            self._filter.reset()
            self._stay.source_stepped()
        self._filter.add(
            self._clock(),
            self._live_edge(snapshot),
            _number(snapshot.get("burst_s")),
            self._since_edge_moved(snapshot),
        )

    def _mean_lag(self, snapshot: Mapping[str, Any], position: float) -> float:
        """The mean lag behind the live edge (`LagFilter`); before its first edge, and while
        the source stalls (its edge stands; the filter would carry it on at real time), the
        lag in closed form (`_lag`)."""
        lag = None if self._was_stalled else self._filter.lag(self._clock(), position)
        return self._lag(snapshot, position) if lag is None else lag

    def _since_edge_moved(self, snapshot: Mapping[str, Any]) -> float:
        """Seconds since media last arrived: the live edge moved by `_ARRIVAL_S` or more since
        the last arrival. Less is the frame a segment adds as it closes (the helper reports a
        batch's end at once, and the next batch's first state is its last segment closing:
        taken for the batch, it dropped a bursty source's mean lag by a burst)."""
        edge, now = self._live_edge(snapshot), self._clock()
        seen = self._edge_seen
        if seen is None or edge >= seen + _ARRIVAL_S or edge < seen:
            self._edge_seen, self._edge_moved = edge, now
        return now - self._edge_moved

    def _reported_lag(self, snapshot: Mapping[str, Any], position: float) -> float:
        """The mean lag now: what StayLive acts on."""
        return max(0.0, self._mean_lag(snapshot, position))

    def _emit_timeline(self) -> None:
        """The timeline's state. Under Auto latency `auto` is True and `adjusted` says trouble
        raised the channel's learned target (its starvation prior holds a margin: not what
        its arrivals need, which a burst sets under any latency too)."""
        snapshot = self._snapshot()
        edge = self._live_edge(snapshot)
        asked = self._part_point()  # 2.7: the knob goes where it was asked at once
        position = asked if asked is not None else min(self._base + self._elapsed, edge)
        learned = self._learned
        lag = self._reported_lag(snapshot, position)
        shown = self._settled.value
        state: dict[str, Any] = {
            "start": self._buffer_start(snapshot),
            "end": _number(snapshot.get("end")),
            "position": position,
            "live_edge": edge,
            "lag": lag,
            # A dated source's: how far the picture plays behind the broadcaster (None: not
            # known), a yardstick of its own (the edge sits behind the broadcaster too).
            "behind_broadcaster": self._behind_broadcaster(snapshot, position),
            # The lag as the Stay live indicator shows it: settled, in half seconds.
            "shown": shown if shown is not None else SettledLag.rounded(lag),
            "mode": self._stay.mode.value,
            "rate": self._rate,
            "nudge": self._stay.nudge,  # the rate a nudge ramps to (1.0: none)
            "paused": self._paused,
            "ended": self._ended,
            "target": self._target(snapshot),
            # Held at the edge (2.8.8) it waits for the channel too.
            "stalled": self._stalled(snapshot) or self._held is not None,
            # 2.9: it waits to get the AI captions' distance behind live.
            "captions_wait": self._caption_held is not None,
            # A live site's ad break: its pieces are skipped, the picture waits for the channel.
            "ad_break": self._ad_break,
            # The helper is opening a new connection (raw TS), not waiting on this one.
            "reconnecting": bool(snapshot.get("reconnecting", False)),
            "auto": learned is not None,
            "adjusted": learned is not None and learned.prior.margin() > 0.0,
            # 2.6: the buffer's parts ([first_seq, start, wall] each) and how far behind
            # the time of day the position is (the time away included).
            "parts": [list(part) for part in snapshot.get("parts") or ()],
            "behind": self._behind(snapshot, position, edge),
        }
        heights = snapshot.get("heights")
        if isinstance(heights, list) and heights:
            # 2.8, the live ⚙: the channel's picture sizes, the playing one's and the cap.
            state["heights"] = [int(h) for h in heights if type(h) is int]
            state["height"] = int(_number(snapshot.get("height")))
            state["max_height"] = self.max_height()
        beyond = self.server_window()
        archive = self._archive is not None
        if beyond > 0.0 or self._part is not None or archive:
            # 2.7: drawn as catch-up draws an archive past the buffer (dashed): the whole
            # window the channel's server keeps; else half an hour past where a part plays.
            start = float(state["start"])
            if beyond > 0.0:
                reach = window_start = start - beyond
            else:
                reach = start if position >= start else position - WINDOW_BAR_S
                window_start = min(reach, position)
            reach_t = self._recording_reach(snapshot)
            if reach_t is not None and reach_t < self._join_target() - _RECORDING_MIN_S:
                # 2.15: where the site's recording reaches yet: past it, before the buffer, is
                # not there yet (the bar shows a hole there, filled as the recording grows)
                state["window_end"] = max(window_start, reach_t)
            if archive:  # a provider archive's: half an hour past it, beyond any window too
                reach = min(start, position) - WINDOW_BAR_S
                window_start = min(window_start, reach)
                state["archive_part"] = True  # not the channel's own window
                if beyond > 0.0:
                    # 2.16: where the channel's own window begins all the same (the seek bar's
                    # card says its server's from here, the archive's before it)
                    state["server_start"] = start - beyond
            state["buffer_start"] = start
            state["window_start"] = window_start
            state["start"] = max(reach, window_start)
        self.timelineChanged.emit(state)

    # ---- 2.7: the server part ------------------------------------------------------------
    def _seek_part(self, t: float, *, lo: float = -math.inf, hi: float = math.inf) -> None:
        """A seek before the buffer: within what the server part holds, locally; else a
        server part opens there. 2.15: within the backfill (what the channel listed before
        the buffer), from it. 2.15.2: a point the playing part does not hold that way yet,
        within what it surely fetches ahead (`_part_coming`), waits for it: a part a second
        old holds a segment or two (or none closed), and a step on opened a part anew."""
        self._stay.user_seeked_back()
        waited, self._part_ahead = self._part_ahead, None  # the newest point asked counts
        if self._part is not self._backfill and self._play_backfill(t):
            return
        part = self._part
        if part is not None:
            placed = part.spans(self._engine.spans(part.sid))
            if self._play_held(part, placed, t, lo, hi):
                return
            if self._part_coming(part, placed, t):
                if waited is None:
                    _LOG.info(
                        "Waiting for the server part to fetch %.0f s before the buffer.",
                        -self._before(t),
                    )
                    self._ahead_until = self._clock() + _PART_AHEAD_WAIT_S  # (`_ahead_late`)
                self._part_ahead = (t, lo, hi)  # VLC plays on meanwhile (`_play_ahead`)
                return
        self._open_part(t)

    def _ahead_late(self) -> None:
        """2.15.2 (review): a point waiting for the playing part `_PART_AHEAD_WAIT_S` (its
        upstream stalled, or reconnects) opens a part there, as a step past what a part held
        did before (the tick asks)."""
        ahead = self._part_ahead
        if ahead is None or self._clock() < self._ahead_until:
            return
        self._part_ahead = None
        _LOG.info("The server part did not fetch the point asked in time; opening a part there.")
        self._open_part(ahead[0])

    def _play_held(
        self, part: ServerPart, placed: Sequence[Span], t: float, lo: float, hi: float
    ) -> bool:
        """Play the server part from its segment holding `t` among those starting in [`lo`,
        `hi`) (a step's direction), else the first of them after it; False when it holds
        `t` or such a segment not yet."""
        inside = [span for span in placed if lo <= span.start < hi]
        if not (placed and placed[0].start <= t < placed[-1].end and inside):
            return False
        before = [span for span in inside if span.start <= t]
        self._open_at((before[-1] if before else inside[0]).seq, part)
        return True

    def _part_coming(self, part: ServerPart, placed: Sequence[Span], t: float) -> bool:
        """2.15.2: the part VLC plays, its input running, fetches `t` within a second or so:
        from its start on, short of a minute (`WINDOW_AHEAD_S`, less `_PART_SLACK_S`) past
        the start of the segment VLC plays (it fetches that far past the one the player
        reads, which is never an earlier one)."""
        if not self._part_playing or part.ended or part.offset is None:
            return False
        where = self._base + self._elapsed
        playing = [span.start for span in placed if span.start <= where]
        reach = (playing[-1] if playing else self._base) + WINDOW_AHEAD_S - _PART_SLACK_S
        return (placed[0].start if placed else part.offset) <= t < reach

    def _play_ahead(self, part: ServerPart) -> None:
        """2.15.2: the point waiting for the playing part (`_part_ahead`) plays once the part
        holds it that way (`_play_held`). The part let go of the segments before it meanwhile
        (the disk amount): a point within `_PART_SLACK_S` of what it holds plays from there,
        one further back opens a part there; so does one the part will no longer fetch: its
        input broke off (review: whatever its state's end says) or ended, all of it placed,
        or the point is out of its reach (`_part_coming`)."""
        ahead = self._part_ahead
        if ahead is None or part is not self._part or not self._part_playing:
            return
        t, lo, hi = ahead
        placed = part.spans(self._engine.spans(part.sid))
        self._part_ahead = None
        inside = [span for span in placed if lo <= span.start < hi]
        if self._play_held(part, placed, t, lo, hi):
            pass
        elif placed and inside and 0.0 < placed[0].start - t <= _PART_SLACK_S:
            self._open_at(inside[0].seq, part)  # (as a point this near a part's start)
        elif self._ahead_lost(part, placed, t):
            self._open_part(t)
            return
        else:
            self._part_ahead = ahead  # on its way still (or an ended part's last state)
            return
        _LOG.info(
            "Playing the server part from %.0f s before the buffer.", -self._before(self._base)
        )

    def _ahead_lost(self, part: ServerPart, placed: Sequence[Span], t: float) -> bool:
        """2.15.2: the playing part will not bring the point waiting for it (`_play_ahead`)."""
        if placed and t < placed[0].start:
            return True  # it let go of where it held it
        if part.ended:
            return part.failed or self._fetched_all(part, placed)
        return not self._part_coming(part, placed, t)

    def _fetched_all(self, part: ServerPart, placed: Sequence[Span]) -> bool:
        """The spans of a part whose input ended hold all it fetched (2.15, live: a recording
        part's end came before the state with its last segments)."""
        end = _number(self._engine.snapshot(part.sid).get("end"))
        return not placed or placed[-1].end + 0.5 >= (part.offset or 0.0) + end

    def _open_part(self, t: float) -> None:
        """A server part from live timeline second `t`, stopping before the media sequence
        the buffer begins with; it plays once its helper says ready and its state placed it.
        One at a time: while a part is on its way (or waits to open), the newest point waits
        for it (`_play_part`), so a held ← opens no part per step."""
        part = self._part
        if self._part_pending is not None:
            self._part_pending = t  # still parking, or an old part's close is awaited
        elif part is not None and not part.played:
            self._part_next = t
        else:
            self._replace_part(t)

    def _replace_part(self, t: float) -> None:
        """The part goes (one on its way too) and one from `t` opens: on a provider with a
        limit once the live upstream parked and the old part's connection closed."""
        assert self._sid is not None
        old = self._part
        playing = self._in_part
        self._close_part(resume=False, replacing=True)
        self._in_part = playing  # VLC's end of the old part waits for this one (`_resume`)
        self._part_tries = 0
        if self._one_stream:
            if old is not None:
                self._part_closing = old.sid  # `_on_closed` opens the new one then
            # 2.8.12: a resume still owed (the user left a part, then went back before the
            # buffer) is not made: the live upstream stays parked for this part.
            self._resume_owed = False
            self._part_pending = t
            if not self._live_parked:
                self._live_parked = True
                self._engine.park_session(self._sid)
            else:
                self._open_pending_part()
            return
        self._open_part_now(t)

    def _open_pending_part(self) -> None:
        """The point waiting opens, once the live upstream parked and no old part's
        connection is still closing (2.8.12: one closed as the user left it, too)."""
        t = self._part_pending
        if t is None or not self._live_parked or self._part_closing is not None:
            return
        if self._resume_held is not None:
            return  # `_release_resume` opens it once that part's close is confirmed
        self._part_pending = None
        self._open_part_now(t)

    def _open_part_now(self, t: float) -> None:
        assert self._sid is not None
        if self._site_rec is not None:
            self._open_recording_now(t, self._site_rec)
            return
        if self._archive is not None and t < self._buffer_start() - self.server_window():
            self._open_archive_now(t, self._archive)
            return
        self._archive = None  # within the channel's own window: its server's, not an archive
        snapshot = self._snapshot()
        parts = live_parts.from_state(snapshot.get("parts"))
        back = back_for(t, parts, live_edge=self._live_edge(snapshot), now=self._wall())
        live = self._engine.spans(self._sid)
        until = buffer_first_media(live)
        window: dict[str, Any] = {"back_s": back, "until_seq": until, "ahead_s": WINDOW_AHEAD_S}
        stop = next((span.start for span in live if span.media_seq == until), None)
        if until is not None and stop is not None:
            window["before_s"] = max(0.0, stop - t)  # counted back from the stop (the helper)
        sid = self._engine.open_session(self._url, **self._open_args, window=window)
        self._part = ServerPart(sid, t, until, stop_t=stop if until is not None else None)
        self._part_tries += 1
        _LOG.info("Opening the channel's server part %.0f s before the buffer.", -self._before(t))

    def _open_archive_now(self, t: float, route: ArchiveRoute) -> None:
        """A provider archive's part from live timeline second `t`: its address for that
        moment, placed by the address's start, its input ending where the buffer begins."""
        snapshot = self._snapshot()
        parts = live_parts.from_state(snapshot.get("parts"))
        edge, now = self._live_edge(snapshot), self._wall()
        built = route.build(live_parts.wall_at(parts, t, live_edge=edge, now=now))
        stop = live_parts.wall_at(parts, self._buffer_start(snapshot), live_edge=edge, now=now)
        if built is None or built[1] >= stop:
            self._part_failed()  # no address there (past the archive's depth)
            return
        url, begins = built
        window = {"until_s": stop - begins, "ahead_s": WINDOW_AHEAD_S}
        sid = self._engine.open_session(url, **self._open_args, window=window)
        self._part = ServerPart(sid, t, None)
        self._part.place(begins, parts, live_edge=edge, now=now)
        self._part_tries += 1
        _LOG.info("Opening the provider's archive %.0f s before the buffer.", -self._before(t))

    def _open_recording_now(self, t: float, route: RecordingRoute) -> None:
        """2.15: a part of the site's recording from live timeline second `t`: its listing from
        the piece holding that moment, its input ending at the piece edge where the buffer
        begins (by date), placed once its helper says where its first piece lies
        (`_on_part_updated`)."""
        snapshot = self._snapshot()
        begin = self._date_at(snapshot, t)
        stop = self._date_at(snapshot, self._join_target())
        if begin is None or stop is None:
            self._part_failed()
            return
        # (its dates, as its timestamps put them against the buffer's: `_place_recording`)
        begin, stop = begin - self._rec_shift, stop - self._rec_shift
        window: dict[str, Any] = {
            "from_s": max(0.0, begin - route.start),
            "stop_s": max(0.0, stop - route.start),
            "stop_date": stop,
            "late_s": _JOIN_INSIDE_S,
            "grows": True,
            "ahead_s": self._recording_ahead(snapshot),
            "stop_ahead_s": WINDOW_AHEAD_S,
        }
        if route.steps:
            window["reload_s"] = RECORDING_RELOAD_S
        sid = self._engine.open_session(route.url, **self._open_args, window=window)
        self._part = ServerPart(sid, t, None, recording=True)
        self._join_at = self._joined = None
        self._stop_sent = stop
        self._part_tries += 1
        _LOG.info("Opening the site's recording %.0f s before the buffer.", -self._before(t))

    def _recording_ahead(self, snapshot: Mapping[str, Any]) -> float:
        """How far a recording part fetches ahead (`RECORDING_AHEAD_S`): on disk all of it; in
        memory as much as `_AHEAD_SHARE` of its ring holds at the buffer's bitrate (else
        `_ASSUMED_BYTES_S`), never under `WINDOW_AHEAD_S`."""
        if self._open_args.get("disk"):
            return RECORDING_AHEAD_S
        held = _number(snapshot.get("end")) - _number(snapshot.get("start"))
        size = _number(snapshot.get("bytes"))
        rate = size / held if held >= _MEASURED_S and size > 0 else _ASSUMED_BYTES_S
        room = _AHEAD_SHARE * _number(self._open_args.get("max_bytes")) / rate
        return max(WINDOW_AHEAD_S, min(RECORDING_AHEAD_S, room))

    def _place_recording(self, part: ServerPart, snapshot: Mapping[str, Any]) -> None:
        """2.15: a recording part goes where its first piece's date lies on the buffer's
        timeline: its PROGRAM-DATE-TIME, else the recording's start and the lengths before it.
        Where its timestamps and the buffer's run on one line (within `_JOIN_PTS_S` of that,
        live: Twitch fMP4's lay 3-5 s off by its date), by them: its join then lands where
        its position says, with no step (placed once its first segment closed)."""
        route = self._site_rec
        if part.offset is not None or route is None or self._sid is None:
            return
        first = snapshot.get("part_date")
        if not isinstance(first, (int, float)):
            at = snapshot.get("part_start_s")
            first = route.start + float(at) if isinstance(at, (int, float)) else None
        if first is None:
            return
        by_date = self._t_of_date(self._snapshot(), float(first))
        own = self._engine.spans(part.sid)
        if by_date is None or not own:
            return  # (its first segment's timestamps tell where it lies more exactly)
        by_pts = self._t_by_timestamps(own[0])
        if by_pts is not None and abs(by_pts - by_date) <= _JOIN_PTS_S:
            shift = by_pts - by_date
            if abs(shift) > 0.5:
                _LOG.info(
                    "The site's recording lies %+.2f s off its date, by its timestamps.", shift
                )
            part.offset = by_pts
            if abs(shift - self._rec_shift) > 0.5:
                # Live, Twitch fMP4: its stop, set by its dates, lay 3 s before the buffer's
                # start by its timestamps, and it ended short of the buffer: set it again.
                self._rec_shift, self._stop_sent = shift, -math.inf
                if not part.ended:
                    self._follow_stop(part)
            return
        part.offset = by_date
        if self._rec_shift:
            # (third review: placed by its date, its stop is by its date: no earlier shift)
            self._rec_shift, self._stop_sent = 0.0, -math.inf
            if not part.ended:
                self._follow_stop(part)

    def _t_by_timestamps(self, first: Span) -> Optional[float]:
        """2.15: where a part's own second 0 lies on the buffer's timeline by its first
        segment's PTS against the buffer's (its newest segment's: one encoder's line runs at
        90 kHz); None when either is not known."""
        if first.first_pts is None or self._sid is None:
            return None
        live = [span for span in self._engine.spans(self._sid) if span.first_pts is not None]
        if not live:
            return None
        ref, ref_pts = live[-1], cast(int, live[-1].first_pts)
        return ref.start + _pts_step(ref_pts, first.first_pts) / 90_000 - first.start

    # ---- 2.15: the backfill (Kick) ------------------------------------------------------
    def _open_backfill(self, route: RecordingRoute) -> None:
        """Kick's recording lags live by 10-70 s, in steps: right after a tune it may not reach
        the buffer's start. What the live playlist still lists from before the buffer (about
        28 s) is fetched now, in the background (a server part of the channel's own playlist,
        never played on its own: the timed start waits for nothing), so the recording joins it
        where it ends and it joins the buffer, by media sequence, as one stream."""
        if (
            not route.steps
            or self._backfill is not None
            or self._phase is not _Phase.PIPELINE
            or self._sid is None
            or self._one_stream
            or self._borrowed is not None
        ):
            return
        self._bf_tries -= 1  # (live 2026-11-25: asked before the buffer's first piece closed)
        snapshot = self._snapshot()
        live = self._engine.spans(self._sid)
        until = buffer_first_media(live)
        listed = _number(snapshot.get("window_s"))
        held = self._live_edge(snapshot) - self._buffer_start(snapshot)
        if until is None or listed <= held + _BACKFILL_MIN_S:
            return
        self._bf_tries = 0
        stop = next((span.start for span in live if span.media_seq == until), None)
        window = {"back_s": listed, "until_seq": until, "ahead_s": _BACKFILL_AHEAD_S, "joins": True}
        sid = self._engine.open_session(self._url, **self._open_args, window=window)
        start = self._buffer_start(snapshot) - (listed - held)
        self._backfill = ServerPart(sid, start, until, stop_t=stop, recording=True)
        self._bf_join = None
        _LOG.info("Fetching what the channel lists from before the buffer (%.0f s).", listed - held)

    def _backfill_updated(self, part: ServerPart, snapshot: Mapping[str, Any]) -> None:
        """The backfill's state: placed flush against the buffer's segment beginning its stop
        (as a server part); once whole, its stream's join into the buffer is asked."""
        if part.offset is None and self._sid is not None:
            wall = snapshot.get("part_wall")
            media = snapshot.get("part_media_s")
            live = self._snapshot()
            part.place(
                float(wall) if isinstance(wall, (int, float)) else self._wall(),
                live_parts.from_state(live.get("parts")),
                live_edge=self._live_edge(live),
                now=self._wall(),
                media_before=float(media) if isinstance(media, (int, float)) else None,
                live=self._engine.spans(self._sid),
            )
        if not part.ended or self._bf_join is not None or part.offset is None or not self._sid:
            return
        end = part.offset + _number(snapshot.get("end"))
        joined = next((s for s in self._engine.spans(self._sid) if s.media_seq == part.until), None)
        if joined is not None:
            self._bf_join = (joined.seq, joined.start - end, end)
            self._engine.join(part.sid, self._sid, joined.seq)
            _LOG.info(
                "What the channel listed before the buffer joins it (%.2f s).", joined.start - end
            )

    def _backfill_gone(self, part: ServerPart) -> bool:
        """The buffer let go of the piece the backfill joins (review: its join, and so a
        recording part's into it, would land on nothing)."""
        if part.until is None or self._sid is None:
            return False
        first = buffer_first_media(self._engine.spans(self._sid))
        return first is not None and first > part.until

    def _follow_backfill(self) -> None:
        """2.15: once the buffer evicted the piece the backfill joins, the backfill goes (a
        recording part stops at the buffer's start again: `_join_target`), unless it plays
        now (its end opens the buffer there, `_hop`)."""
        part = self._backfill
        if part is None or self._part is part or not self._backfill_gone(part):
            return
        _LOG.info("The buffer let go of where the backfill joined it: the backfill goes.")
        self._close_backfill()

    def _backfill_start(self) -> Optional[float]:
        """Where the backfill begins on the timeline once it is whole, placed and joined to
        the buffer (None before, without one, or once the buffer let go of its join)."""
        part = self._backfill
        if part is None or not part.ended or part.offset is None or self._bf_join is None:
            return None
        if self._backfill_gone(part):
            return None
        own = self._engine.spans(part.sid)
        return part.offset + own[0].start if own else None

    def _close_backfill(self) -> None:
        part, self._backfill, self._bf_join = self._backfill, None, None
        self._bf_tries = 0
        if part is not None:
            if self._part is part:
                self._part = None
                self._in_part = self._part_playing = False
            self._close(part.sid)

    def _play_backfill(self, t: float, *, shift: Optional[float] = None) -> bool:
        """Play the backfill from where it holds `t` (a seek there); with `shift` (a
        recording part's stream just went on into it, by that much), on with nothing opened.
        False: it holds nothing there."""
        part = self._backfill
        if part is None or self._bf_join is None or part.offset is None:
            return False
        placed = part.spans(self._engine.spans(part.sid))
        holding = [span for span in placed if span.start <= t]
        if not placed or t >= placed[-1].end or (shift is None and not holding):
            return False
        recording = self._part
        if shift is not None:
            self._base += shift  # (the picture is at that segment's start)
            self._part = None
            if recording is not None and recording is not part:
                self._close(recording.sid)  # (its stream went on in the backfill's)
        else:
            self._close_part(resume=False, replacing=True)
        self._part = part
        self._part_ready = self._in_part = self._part_playing = True
        seq, join_shift, end = self._bf_join
        self._join_at, self._joined, self._join_shift = end, (part.sid, seq), join_shift
        self._join_backfill = False
        if shift is None:
            self._open_at((holding[-1] if holding else placed[0]).seq, part)
        return True

    def _join_target(self) -> float:
        """2.15: where a recording part's input stops, on the timeline: the backfill's start
        once it is there (it fills what the recording does not reach yet), else the buffer's."""
        start = self._backfill_start()
        return start if start is not None else self._buffer_start()

    def _join_again(self, part: ServerPart, seq: int) -> None:
        """2.15 (review): the buffer's segment a part's stream joins was evicted meanwhile (a
        pause longer than the part reads into the buffer), or the backfill it joins went:
        it joins the buffer's first segment instead, so play still runs on with no stop (it
        skips what the buffer let go of)."""
        if self._sid is None or self._join_at is None:
            return
        spans = self._engine.spans(self._sid)
        if self._join_backfill:
            if self._backfill is not None:
                return
        elif not spans or any(span.seq == seq for span in spans) or spans[0].seq < seq:
            return
        if not spans:
            return
        # (third review: a couple of segments past the first, the next to go: a long pause
        # asks again only now and then, never onto a segment going as the server reads it)
        first = spans[min(_JOIN_AGAIN_INTO, len(spans) - 1)]
        self._join_backfill = False
        self._joined, self._join_shift = (part.sid, first.seq), first.start - self._join_at
        self._engine.join(part.sid, self._sid, first.seq)
        _LOG.info(
            "Where the recording joined the buffer was let go of: it joins its start (%.1f s on).",
            first.start - self._join_at,
        )

    def _arm_backfill_join(self, part: ServerPart, backfill: ServerPart, end: float) -> None:
        """2.15: a recording part ending before the buffer joins the backfill's segment that
        begins where it ends (its timestamps', else the nearest by date)."""
        own = self._engine.spans(backfill.sid)
        placed = backfill.spans(own)
        nearest = min(placed, key=lambda span: abs(span.start - end), default=None)
        by_pts = _by_timestamps(self._engine.spans(part.sid), own)
        if by_pts is not None:
            nearest = next((s for s in placed if s.seq == by_pts.seq), nearest)
        if nearest is None or abs(nearest.start - end) > _JOIN_SLACK_S:
            return
        if self._joined == (part.sid, nearest.seq):
            return
        self._joined, self._join_shift = (part.sid, nearest.seq), nearest.start - end
        self._join_backfill = True
        self._engine.join(part.sid, backfill.sid, nearest.seq)
        _LOG.info(
            "The site's recording joins what the channel listed before the buffer (%.2f s).",
            nearest.start - end,
        )

    def _follow_stop(self, part: ServerPart) -> None:
        """2.15 (review): a recording part's stop follows the buffer's start as the buffer
        evicts (as a server part's `set_until`), so its join never lands where the buffer let
        go of its segment."""
        route = self._site_rec
        if route is None or self._sid is None:
            return
        stop = self._date_at(self._snapshot(), self._join_target())
        if stop is None:
            return
        stop -= self._rec_shift  # (its own dates: `_place_recording`)
        if abs(stop - self._stop_sent) < _STOP_STEP_S:
            return
        self._stop_sent = stop
        self._engine.set_stop(part.sid, stop, max(0.0, stop - route.start))

    def _arm_join(self, part: ServerPart) -> None:
        """2.15: a recording part's input reached its stop: its viewer's stream goes on into
        the buffer's segment that begins where it ends (the stream server's join), and the
        session plays on in the buffer from there (`_tick`). Where the buffer holds nothing
        yet (live, Twitch: its last piece ended 9 s past the buffer's start, 2 s after the
        tune), it is asked again as the buffer grows (`_tick`); without a segment beginning that
        near, the buffer opens there as the picture reaches it."""
        if part.offset is None or part.failed or self._sid is None or part is self._backfill:
            return  # (the backfill's own join is asked as it ends: `_backfill_updated`)
        end = part.offset + _number(self._engine.snapshot(part.sid).get("end"))
        self._join_at = end
        backfill = self._backfill
        if (
            part is not backfill
            and backfill is not None
            and self._backfill_start() is not None
            and end < self._buffer_start() - _JOIN_SLACK_S
        ):
            self._arm_backfill_join(part, backfill, end)
            return
        spans = self._engine.spans(self._sid)
        nearest = min(spans, key=lambda span: abs(span.start - end), default=None)
        by_pts = _by_timestamps(self._engine.spans(part.sid), spans)
        if by_pts is not None and abs(by_pts.start - end) <= _JOIN_PTS_S:
            nearest = by_pts  # 2.15: the same encoder's timestamps: the picture that follows
        slack = _JOIN_PTS_S if nearest is not None and nearest is by_pts else _JOIN_SLACK_S
        if nearest is None or abs(nearest.start - end) > slack:
            if spans and spans[-1].end > end + _JOIN_SLACK_S and self._joined is None:
                self._joined = (part.sid, -1)  # none there: never asked again
                self._engine.join(part.sid, "", -1)  # (its stream ends there at once)
                _LOG.info("The site's recording ends where the buffer has no segment beginning.")
            return
        if self._joined == (part.sid, nearest.seq):
            return  # asked already
        self._joined = (part.sid, nearest.seq)
        self._join_shift = nearest.start - end
        self._engine.join(part.sid, self._sid, nearest.seq)
        _LOG.info(
            "The site's recording joins the buffer (%.2f s from its end%s).",
            nearest.start - end,
            (
                ", by their timestamps"
                if nearest is by_pts
                else _pts_note(self._engine.spans(part.sid), nearest)
            ),
        )

    def _before(self, t: float) -> float:
        """Live timeline second `t` from the buffer's start (negative before it), for logs."""
        return t - self._buffer_start()

    def _part_goes_on(self, part: ServerPart) -> bool:
        """A part ended before the buffer: an archive's (its address covers a stretch, or its
        connection broke) or one that broke off after it played; a new part opens where it
        ended (True), unless it brought too little to go on from."""
        if (self._archive is None and not part.failed) or part.offset is None:
            return False
        end = part.offset + _number(self._engine.snapshot(part.sid).get("end"))
        step = _ARCHIVE_STEP_S if self._archive is not None else _PART_STEP_S
        if end >= self._buffer_start() - _ARCHIVE_JOIN_S or end < part.asked + step:
            return False
        _LOG.info(
            "The server part ended %.0f s before the buffer; on from there.", -self._before(end)
        )
        self._open_part(end)
        return True

    def _archive_failed(self, kind: str) -> None:
        """An archive's first part did not play: catch-up plays the address directly (VLC
        may read what the helper does not), else the buffer plays on, saying so."""
        route = self._archive
        assert route is not None
        _LOG.info("The archive's part did not play (%s); opening the archive directly.", kind)
        self._close_part(resume=False)  # a parked upstream stays parked: the archive opens
        if not route.fallback(kind):
            self.notice.emit(PART_FAILED)
            self._close_part()  # nothing more to close: a parked upstream opens again

    def _on_part_updated(self, part: ServerPart, snapshot: Mapping[str, Any]) -> None:
        if snapshot.get("until_dropped") is True:
            part.until = None  # another encoding persisted: its numbers are not the buffer's
        wall = snapshot.get("part_wall")
        if part.recording:
            self._place_recording(part, snapshot)  # 2.15: by its dates, never its arrival
            listed = snapshot.get("listed_s")
            if self._site_rec is not None and isinstance(listed, (int, float)):
                self._site_reach = self._site_rec.start + float(listed)  # (it grows)
                self._reach_at = self._wall()
            if part.ended:
                self._arm_join(part)  # (its last state after its end: where it ends now)
        elif part.offset is None and isinstance(wall, (int, float)) and self._sid is not None:
            live = self._snapshot()
            parts = live_parts.from_state(live.get("parts"))
            media = snapshot.get("part_media_s")
            part.place(
                float(wall),
                parts,
                live_edge=self._live_edge(live),
                now=self._wall(),
                media_before=float(media) if isinstance(media, (int, float)) else None,
                live=self._engine.spans(self._sid),
            )
        if self._part_ready and not self._part_playing:
            self._play_part()
        self._play_ahead(part)

    def _play_part(self) -> None:
        """Play the server part once it is ready and placed: from the segment holding the
        point asked (the newest asked while it was on its way: one it starts after opens a
        part anew; 2.15.2: by its own start too while no segment of it closed, else it
        played from there, 18 s after the point asked, and the next ← counted from there;
        review: only a point asked meanwhile, as one opened for the point it was asked for
        would open the same again and again), once that came within what it fetches ahead
        (an archive's address starts on the minute), else from its first. The log says where
        it plays from."""
        part = self._part
        if part is None or not self._part_ready or part.offset is None or part.played:
            return
        moved = self._part_next is not None and self._part_next != part.asked
        if self._part_next is not None:
            part.asked, self._part_next = self._part_next, None
        placed = part.spans(self._engine.spans(part.sid))
        begins = placed[0].start if placed else part.offset
        if moved and part.asked < begins - _PART_SLACK_S:
            self._replace_part(part.asked)  # a step back went past where it starts
            return
        holding = [span for span in placed if span.start <= part.asked]
        coming = placed and part.asked < placed[0].start + WINDOW_AHEAD_S - _PART_SLACK_S
        whole = part.ended and self._fetched_all(part, placed)
        if coming and not whole and part.asked >= placed[-1].end:
            return  # what holds it is on its way (`_on_part_updated` asks again)
        if holding:
            seq = holding[-1].seq
        else:
            oldest = self._engine.snapshot(part.sid).get("oldest")
            if not isinstance(oldest, int):
                return
            seq = placed[0].seq if placed else oldest
        if not self._open_at(seq, part):
            self._part_failed()
            return
        _LOG.info(
            "Playing the server part from %.0f s before the buffer.", -self._before(self._base)
        )

    def _part_start_of(self, part: ServerPart, seq: int) -> float:
        """Where segment `seq` of the server part starts on the live timeline."""
        for span in part.spans(self._engine.spans(part.sid)):
            if span.seq == seq:
                return span.start
        # The open segment starts where the closed ones end (0.0 for the very first).
        return (part.offset or 0.0) + _number(self._engine.snapshot(part.sid).get("end"))

    def _follow_buffer_start(self, part: ServerPart) -> None:
        """The buffer's start moved on (eviction): the server part's stop follows it."""
        assert self._sid is not None
        first = buffer_first_media(self._engine.spans(self._sid))
        if part.until is not None and first is not None and first > part.until:
            part.until = first
            self._engine.set_until(part.sid, first)

    def _hop(self, at: Optional[float] = None) -> None:
        """The server part ran into the buffer: playback goes on there (a local seek), at the
        segment beginning its stop, or at live timeline second `at` (a part without one)."""
        assert self._sid is not None
        part = self._part
        until = part.until if part is not None else None
        _LOG.info("The server part ran into the buffer; playing on there.")
        self._leave_part()
        if at is not None:
            self._seek(at)
            return
        seq = hop_seq(self._engine.spans(self._sid), until)
        if seq is None or not self._open_at(seq):
            self._go_live(unpause=False)

    def _retry_part(self, part: ServerPart) -> None:
        """The provider refused the part (a stream just closed may still count for it): it
        opens once more after `_part_retry_ms`, unless the user moved meanwhile."""
        playing, asked = self._in_part, part.asked
        self._close_part(resume=False, replacing=True)
        self._in_part = playing
        self._part_again = asked

        def again() -> None:
            if self._part_again == asked and self._phase is _Phase.PIPELINE and self._sid:
                self._part_again = None
                self._open_part_now(asked)

        QTimer.singleShot(self._part_retry_ms, again)

    def _part_failed(self) -> None:
        """The server part did not open, or broke: back into the buffer, saying so."""
        playing = self._in_part
        _LOG.info("The server part did not open or broke off; back to the buffer.")
        self._close_part()
        self.notice.emit(PART_FAILED)
        if playing and self._sid is not None:
            seq = hop_seq(self._engine.spans(self._sid), None)
            if seq is None or not self._open_at(seq):
                self._go_live(unpause=False)

    def _close_part(self, *, resume: bool = True, replacing: bool = False) -> None:
        """The server part goes (never labelled, parked or kept); with `resume`, a live
        upstream parked for it opens again (`one_stream`); unless `replacing` (another part
        opens), a provider archive's route goes with it."""
        part, self._part = self._part, None
        self._join_at = self._joined = None
        self._join_backfill = False
        if part is not None and part is self._backfill:
            part = None  # (it stays: `_close_backfill`)
        if not replacing:
            self._archive = None
        self._part_ready = self._in_part = self._part_playing = False
        self._part_pending = self._part_again = self._part_next = self._part_ahead = None
        if part is not None:
            self._close(part.sid)
            if self._one_stream and not self._dead:
                self._resume_held = part.sid  # 2.8.12: a resume waits for its close
        if resume:
            self._resume_parked()

    def _leave_part(self) -> None:
        """Playback goes on in the buffer: a part whose input ended stays (what came from the
        server plays again locally, until Go live, leaving or another part); one still
        fetching closes. A live upstream parked for it opens again."""
        part = self._part
        if part is None or not part.ended:
            self._close_part()
            return
        self._in_part = self._part_playing = False
        self._part_pending = self._part_again = self._part_next = self._part_ahead = None
        self._resume_parked()

    def _resume_parked(self) -> None:
        if self._live_parked and self._sid is not None:
            if self._resume_held is not None:
                # 2.8.12, one stream: the part's connection may still be open (the helper says
                # "closed" once it let go): resumed then (`_on_closed`), or at the close cap.
                self._resume_owed = True
                return
            self._live_parked = False
            self._part_resuming = True
            self._resume_retried = False
            self._send_resume(self._sid)  # a new run after the gap, as a kept buffer's

    def _resume_again(self) -> None:
        """A refused resume after a server part, asked once more."""
        if self._part_resuming and self._sid is not None and self._phase is _Phase.PIPELINE:
            self._send_resume(self._sid)

    def _behind(self, snapshot: Mapping[str, Any], position: float, edge: float) -> float:
        parts = live_parts.from_state(snapshot.get("parts"))
        now = self._wall()
        return max(0.0, now - live_parts.wall_at(parts, position, live_edge=edge, now=now))

    def _behind_broadcaster(self, snapshot: Mapping[str, Any], position: float) -> Optional[float]:
        """How far the picture at `position` plays behind the broadcaster, by this computer's
        clock (2026-11-25, the statistics' row): the time of day less the date the site
        stamped on the piece playing (its PROGRAM-DATE-TIME; a piece being made, the one
        reckoned for it), plus how far into the piece the position is. The helper places the
        dates on the timeline (`dates`: [timeline second, a piece's date less it] from there
        on). None: an undated source, or a position it placed no date at (a run's first
        piece, an undated one, before the buffer: a server part or an archive). None too while
        the newest piece's date (the last run's, at the helper's live edge) is more than
        `_BROADCASTER_CLOCK_S` off the clock (ruling R30): judged by the source, not the
        position, so a picture paused or rewound keeps its figure however far back it is; a
        source stalled longer than that loses it until its pieces come again."""
        dates = snapshot.get("dates")
        if not isinstance(dates, list) or not dates:
            return None
        if position < _number(snapshot.get("start")):
            return None
        for entry in dates:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                return None
            if not isinstance(entry[0], (int, float)):
                return None
        now = self._wall()
        newest = dates[-1][1]
        if not isinstance(newest, (int, float)):
            return None  # the newest piece is undated: nothing tells the clock is right
        if not abs(now - (newest + _number(snapshot.get("live_edge")))) <= _BROADCASTER_CLOCK_S:
            return None
        offset = None
        for at, value in dates:
            if at > position:
                break
            offset = value
        if not isinstance(offset, (int, float)):
            return None
        behind = now - (offset + position)
        return behind if math.isfinite(behind) else None

    # ---- helpers -----------------------------------------------------------------------
    def _snapshot(self) -> dict[str, Any]:
        """The session's latest state; the last known one once the engine dropped it."""
        if self._sid is not None:
            snapshot = self._engine.snapshot(self._sid)
            if snapshot:
                self._snapshot_cache = snapshot
        return self._snapshot_cache

    def _burst(self, snapshot: Mapping[str, Any]) -> float:
        """The source's burst as the timeline's target, Go live, the start, the stall bound
        and the mean lag before the lag filter has an edge take it: the helper's at once, and
        never under the one the filter keeps for the tune (`LagFilter.kept`: a burst that
        came after the start and may come again, though the helper measures none now)."""
        return max(_number(snapshot.get("burst_s")), self._filter.kept)

    def _target(self, snapshot: Mapping[str, Any]) -> float:
        """The latency's target, or the burst when that is larger; under Auto the learned one
        as stay-live steers by it (the timeline's, Go live's and the start's too)."""
        burst = self._burst(snapshot)
        if self._learned is not None:
            return self._auto_target(burst)
        return max(self._latency_target(), burst)

    def _latency_target(self) -> float:
        """The chosen latency's own target (not Auto): `TARGETS`, its own on a source that
        reads its prefetch pieces as they are made (`PREFETCH_TARGETS`: Low half a second)."""
        return start_target(self._latency, prefetching=self._prefetching)

    def _close_to_live(self) -> bool:
        """A source that reads its prefetch pieces as they are made, under Low or Auto, at a
        target in force of `_CLOSE_MAX_S` or less and no AI captions' floor: held within a
        second of live (`StayLive.close`, `LearnedTarget.close`). Ruling R21: a target that
        trouble raised (Auto's 1.0 s to 2.6 s) means the source struggles, when fewer nudges
        are wanted, not more; and the captions hold the picture back on purpose. Then today's
        bands, cushion allowance and near-misses apply at that target."""
        if not self._prefetching or self._latency not in ("low", AUTO) or self._caption_floor > 0:
            return False
        return self._control_target() <= _CLOSE_MAX_S + 1e-9

    def _hold_close(self) -> None:
        """Say whether the source is held close to live (`_close_to_live`) to stay-live and
        the learned target."""
        close = self._close_to_live()
        self._stay.close = close
        if self._learned is not None:
            self._learned.close = close

    def _aim(self, snapshot: Mapping[str, Any]) -> float:
        """Where a start lands (a tune, Go live, a jump): the target, and while AI captions
        are on never under their floor (2.9; short of it, the picture waits once)."""
        return max(self._target(snapshot), self._caption_floor)

    def _auto_target(self, reported: float) -> float:
        """Auto's target for a source reporting the burst `reported`: the steered learned
        target (`_steer_learned`, for the burst as the lag filter has it), moved by what
        `reported` changes in the learned target, so the helper's burst counts at once, as
        under any latency (for the lag filter's own burst: no change, the steering target);
        before the first tick fed it (the tune's start), the learned target for the burst
        the source reports, as the lag filter takes its first report."""
        learned = self._learned
        assert learned is not None
        steering = self._filter.burst_for(reported)
        value = self._steered.value
        if value is None:
            value = learned.target(steering)
        else:
            value += learned.target(reported) - learned.target(steering)
        # Never under the burst floor for the burst reported (the steered target lagging a
        # learned rise left a reopen 4.7 s behind a measured 10 s burst).
        return max(value, learned_target(0.0, 0.0, learned.floor, reported, learned.segment_floor))

    def _just_opened(self) -> bool:
        """A pipeline stream opened a moment ago: VLC has not played it yet (a fresh clock),
        or it is within `_REOPEN_HOLD_S` of the open. Its lag is not known yet, so stay-live
        does not reopen at live: a user's Go live and stay-live's reopen are never two opens
        in a row (a backlog landing just after Go live made them so, on one provider)."""
        if self._opened_at is not None or self._last_ms == 0:
            return True
        return self._clock() - self._last_open < _REOPEN_HOLD_S

    def _control_target(self) -> float:
        """The target stay-live steers to: as `_target`, for the source's burst as the lag
        filter classifies it (a burst the helper measures for a moment and drops is none),
        and never under the AI captions' floor while they are on (`_aim`, `_caption_wait`)."""
        burst = self._filter.burst
        if self._learned is not None:
            return max(self._auto_target(burst), self._caption_floor)
        return max(self._latency_target(), burst, self._caption_floor)

    @staticmethod
    def _live_edge(snapshot: Mapping[str, Any]) -> float:
        return _number(snapshot.get("live_edge", snapshot.get("end")))

    def _buffer_start(self, snapshot: Optional[Mapping[str, Any]] = None) -> float:
        return _number((self._snapshot() if snapshot is None else snapshot).get("start"))

    def _behind_live(self) -> bool:
        """Time-shifted by the user and further back than the target."""
        if self._stay.mode is Mode.LIVE:
            return False
        snapshot = self._snapshot()
        return self._reported_lag(snapshot, self._advance()) > self._target(snapshot)

    def _oldest_seq(self) -> Optional[int]:
        """The oldest buffered segment, which may be the open one."""
        assert self._sid is not None
        oldest = self._snapshot().get("oldest")
        if isinstance(oldest, int):
            return oldest
        spans = self._engine.spans(self._sid)
        return spans[0].seq if spans else None

    def _start_of(self, seq: int) -> float:
        assert self._sid is not None
        for span in self._engine.spans(self._sid):
            if span.seq == seq:
                return span.start
        # The open segment starts where the closed ones end (0.0 for the very first).
        return _number(self._snapshot().get("end"))

    def _qualities(self, snapshot: Mapping[str, Any]) -> dict[int, int]:
        """Each start's `_QUALITY_RANK`: the closed spans' `start_quality`, the open segment's
        as the helper knows it so far (`open_quality`)."""
        assert self._sid is not None
        ranks = {
            span.seq: _QUALITY_RANK.get(str(getattr(span, "start_quality", "key")), 0)
            for span in self._engine.spans(self._sid)
        }
        open_seq = snapshot.get("open")
        if isinstance(open_seq, int):
            ranks[open_seq] = _QUALITY_RANK.get(str(snapshot.get("open_quality") or "key"), 0)
        return ranks

    def _start_lags(
        self, snapshot: Mapping[str, Any], ahead: float = 0.0
    ) -> list[tuple[float, int]]:
        """(lag, seq) of every start, the newest first: the lag each gives once VLC plays it,
        `ahead` seconds of media still to come.

        Every start, the open segment's too (where the closed ones end; on a bursty source
        the newest GOP stays open until the next burst), by the lag it would give once VLC
        plays it (the edge moves on while VLC opens): for a bursty source the mean over a
        burst (`_lag`), for a steady source the lag itself. While playing, from where the lag
        filter has the live edge on average (2.1): the mean stay-live then
        measures the landing with. Taken from the arrival now, a batch earlier or later than
        its rhythm (a sparse-PCR channel's 10 s batches, some 6 s apart, under a 12 s target
        duration) moved landings 1.7-2.3 s off either way."""
        assert self._sid is not None
        starts = [(span.start, span.seq) for span in self._engine.spans(self._sid)]
        open_seq = snapshot.get("open")
        if isinstance(open_seq, int):
            starts.append((_number(snapshot.get("end")), open_seq))
        # A kept buffer's older parts (2.6) are no live: its newest run only.
        first = live_parts.newest_first_seq(live_parts.from_state(snapshot.get("parts")))
        if first is not None:
            starts = [(start, seq) for start, seq in starts if seq >= first]
        since = self._starts_from
        if since is not None:  # a stream that came back: from what came after it only
            starts = [(start, seq) for start, seq in starts if start >= since - 1e-6]
        mean = None
        if ahead <= 0 and not self._was_stalled and self._phase is _Phase.PIPELINE:
            mean = self._filter.edge(self._clock())  # None before its first edge
        if mean is None:
            mean = self._live_edge(snapshot) + ahead + self._burst_shift(snapshot)
        edge = mean + self._open_time() + self._land_offset  # what this tune's picks missed by
        return sorted((edge - start, seq) for start, seq in starts)

    def _live_start(
        self, *, cushion: bool = False, ahead: float = 0.0
    ) -> Optional[tuple[int, float]]:
        """The start Go live picks (a tune, Go live, stay-live's reopen at live) and the lag
        it gives once VLC plays it, on a live edge `ahead` seconds further (a tune's HLS
        backlog still to come); with `cushion`, None while none is far enough behind. A start
        without a keyframe or an intra picture (5a's `start_quality` "none": its picture
        breaks until the next keyframe) only when nothing else is far enough behind (or, in a
        short buffer, there at all); and a keyframe start over an intra picture's within
        stay-live's band (the target, a quarter second short to `_LAND_ABOVE_S` beyond),
        where it costs no steering, never further back (one IDR in a backlog of intra
        pictures started a tune 18 s above its target; an HEVC BLA, "open" too, starts as
        cleanly as an IDR)."""
        assert self._sid is not None
        snapshot = self._snapshot()
        target = self._aim(snapshot)
        means = self._start_lags(snapshot, ahead)
        if not means:
            parts = live_parts.from_state(snapshot.get("parts"))
            if len(parts) > 1:
                return None  # the newest run has nothing yet (2.6)
            oldest = None if cushion else self._oldest_seq()
            if oldest is None:
                return None
            edge = self._live_edge(snapshot) + ahead
            return (
                oldest,
                edge - self._start_of(oldest) + self._burst_shift(snapshot) + self._open_time(),
            )
        ranks = self._qualities(snapshot)
        # Stay-live slows down only to build room, gently and briefly, so a landing below the
        # target would keep its smaller buffer for a long while: none below a quarter second
        # short of it. Then the nearest the target (ties: the newer start) within stay-live's
        # band, else the nearest above.
        safe = [mean for mean in means if mean[0] >= target - _BELOW_TARGET_S]
        if not safe:
            if cushion:
                return None
            clean = [mean for mean in means if ranks.get(mean[1], 0) < _QUALITY_RANK["none"]]
            lag, seq = (clean or means)[-1]  # a short buffer: all of it there is
            return seq, lag
        clean = [mean for mean in safe if ranks.get(mean[1], 0) < _QUALITY_RANK["none"]]
        safe = clean or safe
        band = [mean for mean in safe if mean[0] <= target + _LAND_ABOVE_S]
        if band:
            keys = [mean for mean in band if ranks.get(mean[1], 0) == _QUALITY_RANK["key"]]
            band = keys or band
        if band:
            lag, seq = min(band, key=lambda mean: (abs(mean[0] - target), mean[0]))
        else:
            lag, seq = safe[0]
        return seq, lag

    def _times_start(self) -> bool:
        """Its starts are timed (`_timed_start`): a live site's pieces as made, one keyframe
        to a piece or a few, under Low or Auto, with no AI captions' floor; at any target in
        force (batch 2: close mode ends past `_CLOSE_MAX_S`, and with it today's pick came
        back, a keyframe off the target: 4.55 s on a Twitch channel whose arrivals made Auto
        1.6 s, keyframes 3 s apart)."""
        return self._prefetching and self._latency in ("low", AUTO) and self._caption_floor <= 0

    def _open_time(self) -> float:
        """How long VLC takes to play a start it opens, as the picks count it (the edge moves
        on meanwhile): where starts are timed (`_times_start`) its time to its picture
        (`_picture_s`), else its open time as ever (`_open_s`, play() to Playing)."""
        return self._picture_s() if self._times_start() else self._open_s

    def _picture_s(self) -> float:
        """VLC's time to its picture: from play() to its clock's start (`_measure_picture`:
        the earliest its readings give), the median of this object's last `_PICTURE_N` opens
        on a source held close to live. Measured on hel's libVLC 3.0.23, Kick 1080p60:
        0.29-0.34 s, its 300 ms caching (`_CACHING_S`), which stands in before any was
        measured: VLC plays nothing sooner, so a first start lands no shorter of its aim
        than a VLC faster than its caching allows, above it by what a slower VLC takes more.
        Read high, the picks open early and land short by as much (review M1: the first
        reading alone read 0.15-0.2 s high live). The median sets a slow open aside (the
        poll of VLC's Playing quantises `_open_s` to a quarter second)."""
        return median(self._pictures) if self._pictures else _CACHING_S

    def _aiming(self, *, build: bool = False) -> bool:
        """A start is timed (`_timed_start`): a live site's source under Low or Auto
        (`_times_start`), it plays
        (a pause kept, or VLC paused when Go live was pressed, opens at once, as a
        recovery's or the RAM ring's fresh buffer does: `build`), and the timed start has
        neither given way nor waited `_AIM_WAIT_S` and `_AIM_LATE_S` (then today's pick)."""
        if build or self._paused or self._aim_off or not self._times_start():
            return False
        if self._phase is _Phase.PIPELINE and self._playback.state() is PlaybackState.PAUSED:
            return False
        since = self._aim_since
        return since is None or self._clock() - since < _AIM_WAIT_S + _AIM_LATE_S - 1e-9

    def _timed_start(
        self, snapshot: Mapping[str, Any], *, ahead: float = 0.0
    ) -> Optional[tuple[int, float]]:
        """The start a source held close to live opens at now (a tune, Go live, stay-live's
        reopen at live: `_aiming`), and the lag it gives once VLC plays it; None while it
        waits for its moment, or once it gave way (`_aim_off`: today's pick, `_live_start`,
        opens at once instead). 2026-11-25, see `_AIM_SHORT_S`.

        Among the clean starts (keyframes first, as `_live_start`), the one landing nearest
        the aim, `_AIM_ABOVE_S` above the target or VLC's time to its picture where that is
        longer, within `_AIM_SHORT_S` short of it to `_AIM_OVER_S` beyond. Without one, the
        newest lands short and waits as it ages; or every start lands further beyond, and
        the next keyframe is waited for and then its moment, when the first look finds its
        moment within `_AIM_WAIT_S` (`_aim_next`), until it is `_AIM_LATE_S` overdue. It
        gives way, with no start at its moment, when the source sent nothing for
        `_AIM_QUIET_S`, when the keyframes' spacing is not known, and when the next one would
        come too late or is late (one due already waits `_AIM_LATE_S` for it). `ahead`: how
        far the live edge is past the state's (a tune's, between its states)."""
        now = self._clock()
        if self._aim_since is None:
            self._aim_since = now
            self._aim_live = (
                self._phase is _Phase.PIPELINE and self._stay.mode is Mode.LIVE and not self._paused
            )
        means = self._start_lags(snapshot, ahead)
        ranks = self._qualities(snapshot)
        clean = [mean for mean in means if ranks.get(mean[1], 0) < _QUALITY_RANK["none"]]
        keys = [mean for mean in clean if ranks.get(mean[1], 0) == _QUALITY_RANK["key"]]
        keys = keys or clean
        if not keys:
            return None  # nothing starts cleanly yet: a keyframe is on its way
        picture = self._picture_s()
        aim = max(self._aim(snapshot) + _AIM_ABOVE_S, picture)
        near = [mean for mean in keys if aim - _AIM_SHORT_S <= mean[0] <= aim + _AIM_OVER_S]
        if near:
            lag, seq = min(near, key=lambda mean: (abs(mean[0] - aim), mean[0]))
            return seq, lag
        if self._since_edge_moved(snapshot) > _AIM_QUIET_S:
            # The source is silent, and no start is at its moment: nothing comes to time
            # (one in the band opens all the same, above: review round 1).
            self._note_quiet_room(snapshot)
            return self._give_way("the source sends nothing")
        lag, seq = keys[0]  # the newest
        if lag < aim - _AIM_SHORT_S:
            return None  # it lands there as it ages (at most the aim less VLC's picture time)
        awaited = self._aim_next
        if awaited is not None:
            if seq != awaited[0] or now > awaited[1] + 1e-9:
                return self._give_way("its keyframe came beyond the band, or is late")
            return None
        # The first look: the next keyframe comes once the newest is the keyframes' spacing
        # old, and lands at the aim's band then or a moment later (what comes at once with
        # it only brings that sooner).
        age = lag - picture - self._land_offset
        spacing = keys[1][0] - keys[0][0] if len(keys) > 1 else self._piece_spacing(snapshot, age)
        if spacing <= 0:
            return self._give_way("when the next keyframe comes is not known")
        # (one already due waits `_AIM_LATE_S` for it: a piece late, or seen late, as a live
        # site's piece of keyframes 3 s apart often was; hel, Kick: one 0.5 s overdue at a
        # press opened today's start 3 s back)
        due = max(0.0, spacing - age) + max(0.0, aim - _AIM_SHORT_S - picture)
        if due > _AIM_WAIT_S + 1e-9:
            return self._give_way("the next keyframe comes too late")
        self._aim_next = (seq, now + max(0.0, spacing - age) + _AIM_LATE_S)
        return None

    def _note_quiet_room(self, snapshot: Mapping[str, Any]) -> None:
        """A timed start that waited while VLC played at live gives way to the source's
        silence (`_AIM_QUIET_S`): today's start, opened at once, lands further back, so the
        batch after the silence would find room the picture at live did not have. What VLC
        had ahead then is kept (`_quiet_room`, under Auto with the cushion reached, as a
        tick's trouble counts) for that batch to tell the learned target what the picture
        would have had left (`_feed_learned`). Review I1: unwatched, the waiting picture ran
        dry 0.7 s and Auto's target stayed at 1.0 s, where today's start told a near-miss and
        it rose to 3 s."""
        if self._learned is None or not self._aim_live or not self._ran_out(snapshot):
            return
        # kept by the open it gives way to (`_open_at`), for that start's batch only
        self._aim_quiet = (self._clock(), self._live_edge(snapshot) - self._advance())

    def _piece_spacing(self, snapshot: Mapping[str, Any], age: float) -> float:
        """The keyframes' spacing before a second one came: the piece length the helper says
        (`piece_s`), when the keyframe began within the tune's first piece (its age at the
        first byte no more than a piece, `_PIECE_KEY_S` to spare), as each of Kick's and
        Twitch's 2 s pieces begins with one; else 0.0, not known (batch 2: a Twitch channel's
        1 s pieces with keyframes 3 s apart: the tune waited a second for a keyframe "due" a
        piece on, then took today's start a second further back)."""
        piece = _number(snapshot.get("piece_s"))
        first = next((at for at, edge in self._edges if edge > 0), None)
        if piece <= 0 or self._phase is not _Phase.WAITING or first is None:
            return piece
        return piece if age - (self._clock() - first) <= piece + _PIECE_KEY_S else 0.0

    def _end_aim(self) -> None:
        """A timed start's wait ends with what it belongs to (an open, a pause of a waiting Go
        live, a recovery's or a resume's retry: review M3), and so does the silence it gave
        way to (`_aim_quiet`): kept for that open alone, never for a later one (review 2)."""
        self._aim_since = self._aim_next = self._aim_quiet = None
        self._aim_live = self._aim_off = False

    def _give_way(self, why: str) -> Optional[tuple[int, float]]:
        """A timed start gives way (`_timed_start`): today's pick opens at once instead (the
        caller's `_live_start`); None, the timed start's answer then."""
        _LOG.debug("The timed start gives way to today's (%s).", why)
        self._aim_off = True
        return None

    def _flowing(self) -> bool:
        """A tune's first piece, read as it is made: what was made of it came at once and the
        rest comes at real time (`_FLOW_S`): the live edge grew by `_FLOW_RATES` times the
        time between the newest state and the latest one `_FLOW_S` or more before it
        (`_edges`, the states while the start waits)."""
        if not self._edges:
            return False
        at, edge = self._edges[-1]
        low, high = _FLOW_RATES
        for then, seen in reversed(self._edges[:-1]):
            if at - then >= _FLOW_S - 1e-9:
                return low * (at - then) - 1e-9 <= edge - seen <= high * (at - then) + 1e-9
        return False

    def _jump_lag(self) -> Optional[float]:
        """Where a jump to live (stay-live's reopen, 2.1) would land now: the mean lag
        once VLC plays the start Go live would pick, when it starts cleanly (a keyframe or an
        intra picture); None otherwise, and while none is far enough behind."""
        if self._sid is None or self._phase is not _Phase.PIPELINE:
            return None
        pick = self._live_start(cushion=True)
        if pick is None:
            return None
        seq, lag = pick
        snapshot = self._snapshot()
        audio_only = snapshot.get("video") is False  # every start is "none", and clean
        if not audio_only and self._qualities(snapshot).get(seq, 0) >= _QUALITY_RANK["none"]:
            return None  # only starts that break the picture are far enough behind
        return lag

    def _seek_start(
        self, t: float, *, lo: float = -math.inf, hi: float = math.inf
    ) -> Optional[Span]:
        """Where a seek to `t` opens (2.1), among segments starting in [`lo`, `hi`):
        the clean start (a keyframe, or an intra picture) latest at or before `t` within
        `_SEEK_REACH_S`, a keyframe's if one is at most `_KEY_REACH_S` further back; without
        one, a clean start after `t` within `_KEY_REACH_S` (a keyframe's first); without
        either, the segment holding `t` (or, out of bounds, the first in them after `t`).
        None while nothing is closed (or nothing is in bounds)."""
        assert self._sid is not None
        spans = self._engine.spans(self._sid)
        if not spans:
            return None
        t = min(max(t, spans[0].start), spans[-1].end)
        inside = [span for span in spans if lo <= span.start < hi]
        ranks = self._qualities(self._snapshot())
        key, none = _QUALITY_RANK["key"], _QUALITY_RANK["none"]
        clean = [span for span in inside if ranks.get(span.seq, 0) < none]
        before = [span for span in clean if t - _SEEK_REACH_S <= span.start <= t]
        if before:
            latest = max(span.start for span in before)
            keys = [
                span
                for span in before
                if ranks.get(span.seq, 0) == key and span.start >= latest - _KEY_REACH_S
            ]
            return max(keys or before, key=lambda span: span.start)
        after = [span for span in clean if t < span.start <= t + _KEY_REACH_S]
        if after:
            keys = [span for span in after if ranks.get(span.seq, 0) == key]
            return min(keys or after, key=lambda span: span.start)
        holding = _locate(spans, t)
        if holding is not None and lo <= holding.start < hi:
            return holding
        later = [span for span in inside if span.start > t]
        if later:
            return min(later, key=lambda span: span.start)
        return max(inside, key=lambda span: span.start) if inside else None

    def _say_unclean(self, seq: int) -> None:
        """Opening at `seq`, a start without a keyframe or an intra picture: the pickers take
        one only when nothing else is in reach. Said for debugging (an audio-only stream has
        no other start, so nothing is said there)."""
        snapshot = self._snapshot()
        if snapshot.get("video") is False:
            return
        if self._qualities(snapshot).get(seq, 0) < _QUALITY_RANK["none"]:
            return
        _LOG.debug(
            "Segment %d starts without a keyframe, and none is in reach: its picture may "
            "break until the next one.",
            seq,
        )

    def _advance(self) -> float:
        """VLC's position (spec §6.3; 2.1): the opened segment's start plus VLC's
        clock as `VlcClock` follows its readings."""
        ms = self._playback.time_ms()
        playing = self._playback.state() is PlaybackState.PLAYING
        edge = self._live_edge(self._snapshot_cache)  # the most VLC can have played
        limit = edge - self._base if edge > self._base else math.inf
        # The timestamp jumps the helper left out of its timeline while its ring holds them,
        # as positions since the open (those before it negative, never reached).
        breaks = [
            (_number(where) - self._base, _number(seconds))
            for where, seconds in self._snapshot_cache.get("breaks") or ()
        ]
        self._elapsed = self._vlc.update(
            self._clock(), ms, playing, self._rate, limit=limit, breaks=breaks
        )
        self._last_ms = ms
        self._measure_picture(ms, playing)
        return self._base + self._elapsed

    def _measure_picture(self, ms: int, playing: bool) -> None:
        """VLC's time to its picture for this open (`_picture_s`): each reading of its clock,
        playing at 1x, says it started no later than now less the reading, and so does each
        of libVLC's clock steps (`clock_step`: when it stepped, and to what); the earliest such
        start over `_PICTURE_LOOK_S` from the first reading is taken (a reading only ever lags
        VLC's clock, and the look it is seen at only comes later). A pause, another rate or
        the next open ends the look with what it has."""
        due = self._picture_due
        if due is None:
            return
        now, seen = self._clock(), self._picture_seen
        if ms > 0 and playing and self._rate == 1.0:
            start = now - ms / 1000
            step = getattr(self._playback, "clock_step", None)
            stepped = step() if callable(step) else None
            if stepped is not None and stepped[1] > 0 and stepped[0] >= due:
                # When libVLC stepped its clock, and to what: a fresh reading (its get_time()
                # steps each quarter second, in step with the tick that reads it, so the
                # reading alone stayed 0.2 s stale on every look; hel, Kick: 0.48 s against
                # 0.29 s).
                start = min(start, stepped[0] - stepped[1] / 1000)
            first, earliest = seen if seen is not None else (now, start)
            seen = self._picture_seen = (first, min(earliest, start))
            if now - first < _PICTURE_LOOK_S - 1e-9:
                return
        elif seen is None:
            return  # VLC's clock has not started yet
        self._end_picture()

    def _end_picture(self) -> None:
        """The open's look at VLC's picture time ends: what it found is kept (`_pictures`)."""
        due, seen = self._picture_due, self._picture_seen
        self._picture_due = self._picture_seen = None
        if due is not None and seen is not None:
            self._pictures.append(min(max(seen[1] - due, 0.0), _OPEN_MAX_S))

    def _set_rate(self, rate: float) -> None:
        if rate != self._rate:
            self._say_rate(logging.DEBUG, "VLC's rate is now %gx (was %gx).", rate, self._rate)
            self._rate = rate
            self._playback.set_rate(rate)

    def _open_at(self, seq: int, part: Optional[ServerPart] = None) -> bool:
        """Play the loopback stream from segment `seq` (of the server `part`, 2.7); False
        while no helper serves it."""
        assert self._sid is not None
        url = self._engine.stream_url(self._sid if part is None else part.sid, seq)
        if not url:
            return False
        self._opened_seq, self._clock_lead = (seq if part is None else None), None
        if part is None:
            self._say_unclean(seq)
            self._base = self._start_of(seq)
        else:
            self._base = self._part_start_of(part, seq)
            part.played = True  # however VLC came to play it (a seek too): no longer on its way
            if self._archive is not None:
                self._archive.played = True
        self._in_part = self._part_playing = part is not None
        self._part_ahead = None  # (a point waiting for the part gives way to what plays now)
        self._elapsed = 0.0
        self._last_ms = 0
        self._opened_at = self._last_open = self._clock()
        # VLC's time to its picture, measured where a start is timed with it (a source held
        # close to live; a paused open plays when the viewer says)
        self._end_picture()  # the last open's look ends with what it found
        self._picture_due = self._opened_at if self._times_start() and not self._paused else None
        self._quiet_room = self._aim_quiet  # (a silence it gave way to), before the wait ends
        self._end_aim()  # a timed start that waited opened, or something else did
        self._vlc.restart(self._last_open)  # VLC's clock starts at the segment's start
        self._stay.absorb()  # the position starts afresh: a step, not a drift
        self._settled.reset()  # and the lag shows where it landed at once
        self._rate_mark = self._rate_from = None  # rate health counts once this one plays
        self._progress = None
        self._health.reset()
        self._crawl.reset()
        self._retry = None
        self._land_check = None  # a landing still measured is no longer playing
        self._held, self._ad_held = None, False  # a new play is not held
        self._froze_owed = self._sound_owed = False  # a new stream: the old one's verdicts go
        self._back_from = self._back_since = None  # and what a stream away waited for
        if self._caption_held is not None:
            self._caption_armed = True  # it waits again once the new play plays ...
            self._caption_whole = True  # ... for all of its floor, as this wait did (2.13.1)
        self._caption_held = None  # (PlaybackSession.play opens it unheld)
        self._opening = True
        try:
            self._playback.play(
                url,
                kind=PlayKind.LIVE_PIPELINE,
                latency=self._latency,
                user_agent=self._user_agent,
                software=self._software,
            )
            if self._rate != 1.0:
                self._playback.set_rate(self._rate)  # for the new media too
        finally:
            self._opening = False
        return True

    def _reopen_at_position(self) -> None:
        """Reopen where playback was; when the ring evicted that, `_REWIND_MARGIN_S` past its
        oldest point, or half way into a shorter ring (the next eviction would soon beat a
        nearer start), with "Rewound past the buffer" once until VLC plays again.
        """
        assert self._sid is not None
        if self._in_part:
            self._seek(self._advance())  # 2.7: where the server part plays
            return
        position = self._advance()
        snapshot = self._snapshot()
        start = self._buffer_start(snapshot)
        expired = position < start - _EXPIRED_S
        margin = min(_REWIND_MARGIN_S, max(0.0, self._live_edge(snapshot) - start) / 2)
        at = start + margin if expired else max(position, start)
        # Where playback starts cleanly, as a seek there; past the ring, never before the
        # segment the margin reaches (an earlier keyframe would give the margin back).
        holding = _locate(self._engine.spans(self._sid), at) if expired else None
        lo = holding.start if holding is not None else -math.inf
        span = self._seek_start(at, lo=lo)
        seq = span.seq if span is not None else self._oldest_seq()
        if seq is None or not self._open_at(seq):
            self._retry = _Retry.RESUME
            return
        if expired and not self._rewound:
            self._rewound = True
            self.notice.emit(REWOUND)

    def _gave_up(self) -> bool:
        """After `ready_timeout_ms` of interruptions without VLC playing, fall back; never
        while the helper waits for the channel's stream itself (reconnecting, or a long wait
        before its next try): played directly it would come no sooner, and the buffer would go."""
        now = self._clock()
        if self._failing_since is None:
            self._failing_since = now
            return False
        if now - self._failing_since <= self._ready_timeout_s:
            return False
        snapshot = self._snapshot()
        if snapshot.get("reconnecting") is True or self._retry_at_seen is not None:
            return False
        _LOG.warning("The time-shift stream kept failing; playing the channel directly.")
        self._fall_back(LOST)
        return True
