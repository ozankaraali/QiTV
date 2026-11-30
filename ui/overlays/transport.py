"""Transport overlay: title row on top, seek line and buttons at the bottom.

Modes: VOD, plain live (direct play) and time-shift (live through the pipeline). Time-shift shows
the bar over the buffered range from the session's first state on, at the live edge too: the
row is the one behind live, with the LIVE badge (not a button) where Go live sits behind it, and
10▶, 60▶ and the speed chip dim and doing nothing there (nothing is ahead of live, and stay-live
chooses no speed: [ and ] do nothing either). The knob sits on the live dot. While the session's
stay-live mode is LIVE the times row's right text, where "−1:09 behind live" reads behind it, is
the stay-live latency indicator (it reads "catching up" while stay-live nudges the rate up,
"adding buffer" while it nudges it down, "Waiting for the channel…" while the source has
stalled, and "Reconnecting…" once the helper opens a new connection to it); a drag there reads
where it would go, as behind live. It shows the settled lag (2.1: in half seconds, changed only
once the lag moved for a few seconds): "≈ 2.5 s behind source"; under Auto latency "≈ 7 s
behind", with "adjusted" while trouble holds the channel's learned target up (its starvation
prior's margin; not what its arrivals need). Its dot is green while stay-live plays at 1x and
amber whenever the rate is another (0.95x included) or the source stalled. Before the first
state the row is the live edge's own: play, ■, ◀15 and the LIVE badge.

Left of fullscreen sit the mini player (the whole window small in a corner, Alt+P), on live
TV while the window offers picture in picture the second channel (P) and the multiview (V;
while its grid shows it shows the way back, one picture, as fullscreen's does, and the
second channel's button is dim: it keeps its place, so the multiview's stays under the
pointer), then "Open in external player" (the shell's VLC/MPV menu for what plays now).
Hovering those names them and their keys. While the grid shows, the layout chip
sits just left of the multiview's button: the layout's picture, its name ("2×2") and ⌄, drawn
as a button (a click opens the layouts to pick from: the shell's; lit while they show). While
the last grid's channels can come back, a "Last grid" chip left of the other buttons brings
them. In a narrow window "Last grid" gives way first, then the layout's name, then (a mini
player's width) the chip.
Left of the sound (♫) a speaker opens the volume mixer on the large picture's row; it shows
whether that picture is muted, and else its volume (a wave per third). ♫ opens the Sound panel
above it and the subtitles button the Subtitles panel (ui/track_controls.py), and the Picture
button beside them the Picture panel (ui/picture_controls.py): the controls stay up while one
shows (`hold`).
Without a keyboard every key of the player has a control here too: left of the speaker sit
Search, and on live TV the Library, the guide and the previous channel; a time-shifted channel
has ◀15 at its live edge too (after ⏮, beside play before its first state); on live TV the
channel's name (and logo) shows its info,
and a star after the name adds or removes it from the favorites. Each names its key when
hovered. A movie or an episode played from the Library has "‹ Library" at the left of the
right-hand buttons: back to where it came from, as Esc. 2.9.3: a movie or an episode has a
TV button too: live TV again (the channel that was on before), as Ctrl/⌘+1; the phone
remote's TV button does the same. 2.11.2: live TV has a Library button (the clapper, as the
channel bar's) in that very place: the Library at the section used last, as Ctrl/⌘+2.
The buttons keep their places (2.8.12), so a second click on the same spot does the same thing:
play comes first in every mode, and what the time-shift bar adds comes after the first
state's buttons (▶ ■ ◀15 before it; ▶ ⏮ ◀15 ▶10 +60 ■ from it on, at the live edge and
behind it alike: ◀15 stays put); the right-hand buttons keep one order. A channel that failed
to open (`show_failed`) keeps live TV's controls: ▶ tries it again, with no LIVE badge, and the
record button says nothing plays.
The indicator says whether live is healthy, so the text at the times row's left gives way to
it first (the owner's ruling): its programme's name cut short, then its time alone ("18:22"),
then nothing. With less room still (a small width, a longer language) the indicator leaves out
"adjusted", then its name (the LIVE badge says live), then its text is cut short, or it is left
out; after the scale chip, where even its shortest cut cannot follow the chip, the chip is left
out at the live edge. A row whose LIVE, Go live or ‹ Library chip would still run into the
buttons at its left sets its icons closer together; 2.11.2: where they still would, live TV's
Library button gives way first (the channel bar's reaches the Library).
Catch-up (2.2): on a channel whose provider keeps an archive the time-shift bar reaches
further back than the buffer (`buffer_start` in the state: where the buffer starts); that
part of the line is dashed. While the archive plays (`archive` in the state) the whole line
is dashed, its left end reads "Archive from 18:44", and the bubble over the knob names the
day too when the moment playing is not today.
On live TV a record button (a red dot in a ring, R) follows the star (2.2), a control of the
channel's as the star is: it records a time-shifted channel from where it plays, and while it
records it is lit and a "● REC 01:23" chip after it counts the time; a channel played directly
shows it dimmed, and hovering it says why it cannot record (a press asks anyway: the shell
says why too). It sits up there because the bottom row has no room to spare for it in longer
languages.
Kept buffers (2.6): a channel the user left and came back to has parts (`parts` in the state):
each runs as long as its seconds on the bar, and between two of them, where nothing was kept,
the line breaks for `GAP_PX`; a click there goes to the next part. Its times are the real
ones: "Buffer from" the oldest part's, the bubble the moment watched, and "behind live" counts
the time away (`behind`).
Scales: the time-shift bar spans the programme watched (the guide's, `spans`), the last 3 hours
or all it reaches (ui/overlays/seek_scale.py says which a timeline offers and what each spans).
Where it offers two or more, a chip in the times row under the bar, centred on it, names them
("Programme | 3 h | All"), the one shown filled with the accent; its top a little under the
row's (`_CHIP_DROP_U`: clear of the knob's foot, All's upright one too, and of the bar's press
area); a click on a segment picks it, and Z (`step_scale`) the next. Where the guide knows
nothing at the position it reads "3 h | All" (centred on the bar, a narrower chip moves no
button). The texts under the bar
end 1u short of the chip, cut short where they would not; the small windows have none (the
mini window mode: the mini player, the desktop picture
in picture's controls; and a bar under 560 px), and their bar shows the default scale (the
choice waits). The programme's part past live is drawn faint, and
a click or a drag there goes no further than live; under the bar its left end reads the
programme's start and name, the 3 h's its start, All's as before. Its ticks are the programmes
starting inside what it spans, else round times of the clock ("17:30"). All chosen on the
chip with a guide (the approved mockup's Day frame; All alone, a short timeline, and the small
windows without the chip keep the line and those ticks) is a taller strip of the guide's
programmes as blocks (`blocks`), named inside where they fit, the one playing in the accent
and outlined, the plain line where the guide has none, QiTV's own buffer a band under them,
the knob an upright bar, the clock's round times above it; a click on a block plays it from
its start (from what the bar reaches of it), a drag goes to the point (in a kept buffer's
break, the next part's start), a press on the knob holds it. A drag keeps what the
bar spans, and so does a pause while the position stays (a seek or a step while paused moves
it); another channel starts at the default scale. ⏮ and a click on a block open a few seconds
short of the programme's start (a clean start in the one before): told the point asked
(`note_seek_target`), the bar shows that programme until the position reaches it.
Hovering the time-shift bar (its press area: never the times row, the chip or the buttons), or
dragging on it, shows a card over the point (the approved mockup's, `hover_card`): the moment's
picture where the source has one at hand (`set_picture_source`; once the pointer rested
`PICTURE_REST_MS` on the bar, it is asked to make that second's, and resting on, as a sliding bar
brings a second further than `PICTURE_NEAR_S` from it under the pointer, that one's, for
`PICTURE_REST_S` (the last asked stands in while that near); `picture_ready` shows it), its time
in bold, where it comes from ("in your buffer", "from the channel's server", "from the
provider's archive") and the guide's programme there; over a block of All's strip, the block's
name, its times and that a click plays it from its start (the block lighter). QiTV's own words
are never cut short (in a small window they widen it). The knob's bubble gives way to it. It is
painted with the bottom band (a move lays nothing out again), and while it shows the host's mask
reaches as high as the tallest card (`mask_region`) and a picture in picture does not cut it
(`hole_claims`). It goes as the pointer leaves, at a press off the bar, and with the bar.
Audio (Plan 4, `show_audio`): over the audio screen (ui/overlays/audio_screen.py) it is the
screen's dock, as the approved mockup draws it, in the screen's unit: the scrub across the whole
width (the time played at its left, the song's length at its right), then shuffle, the previous
track, play (an accent circle), the next track and repeat in the middle, the volume at the
right (its speaker opens the mixer, its bar is a slider), and "⋯" at the left; Words is the
screen's own pill. The rest of the player's controls are in the "⋯" menu
(ui/overlays/more_menu.py): their panels open above "⋯" (`button_rect`), which is lit while one
shows. It never fades, it is only its own band (the screen's top bar, its album rows and the
page under it take their clicks), and it draws no title row: the screen shows the song. Without
an album list shuffle and the next track are dim and do nothing. A quick second press on the
previous or the next track counts (restart, then the song before; two songs on). Any other
mode ends it, and `end_audio` ends it and hides it. A radio channel keeps live TV's controls
over the audio screen (no dock): there they leave the screen's own controls (its top bar, below
the title row) their clicks with a widget mask, and shade only the title row's band, lighter,
above them (`leave_to_screen`, 2.13.3: they took every click on the screen).
A second Transport can show what this one does over another window (`add_mirror`, 2.13.5: the
desktop picture in picture's own controls, ui/float_controls.py): each state setter
(`_mirrored`: the modes, the timeline, the buttons' states) tells it too, and one added later
takes the last call of each, in the order they came. Whether it shows is its own (its hover,
`hover_at`), and so is what belongs to one window (`OWN_SETTERS`).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import functools
import itertools
import math
import re
import time
from typing import Any, Callable, Optional, Sequence, TypeVar, cast

from PySide6.QtCore import (
    QDate,
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QHideEvent,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from services import i18n
from services.i18n import N_, tr, translate
from services.live.parts import Part, from_state as parts_from_state, junctions, wall_at
from services.live.stay_live import TARGETS, Mode, SettledLag
from services.recording import elapsed_text
from ui.keymap import key_hint
from ui.overlays.audio_screen import MOCK_W, screen_units
from ui.overlays.base import Overlay
from ui.overlays.painting import (
    Units,
    draw_icon,
    draw_logo,
    draw_progress,
    elided,
    fill_round,
    fmt_clock,
    fmt_duration,
    ui_units,
    volume_icon,
)
from ui.overlays.seek_scale import Frame, Scale, ScaleState, Span, round_ticks, tick_step
from ui.pointer import NAV_BUTTONS, PointerHider
from ui.theme import FOCUS_FILL_ALPHA, PALETTE, qcolor

SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0)  # − and + step through these
TOP_FRACTION = 0.22
BOTTOM_FRACTION = 0.42
TICK_LABEL_MAX_U = 25.0
GAP_PX = 14.0  # 2.6: the break in the bar where nothing was kept between two parts
_FUTURE_ALPHA = 0.1  # the line past live in the Programme scale: drawn faint, not seekable
# A seek opens at a clean start up to this far before the point asked (the live session's
# reach: 10 s back for a clean start, 2 s more for a keyframe's): until the position reaches
# that point, the bar's programme is the one there (⏮ and a block's click land a few seconds
# into the programme before, and paused they stay there).
_ASKED_REACH_S = 12.0
# All with a guide (the approved mockup's Day frame): the bar is a strip of the guide's
# programmes this tall (u), its blocks this round (u), a name inside one at least this wide (u);
# QiTV's own buffer a band this tall (px) under them; the knob an upright bar this wide (px),
# reaching this far (u) over and under the strip. A press let go this near (u) on a block plays
# it from its start.
_STRIP_U = 2.6
_BLOCK_RADIUS_U = 0.35
_BLOCK_NAME_U = 6.0
_BAND_PX = 3.0
_UPRIGHT_KNOB_PX = 4.0
_UPRIGHT_OVER_U = 0.45
_CLICK_SLOP_U = 0.6
# The card over the bar (the approved mockup's, at its scale): the moment's picture this big (u:
# its 176×99 px), the card's padding and corners, the picture's corners and the gap under it,
# its texts (the time or a block's name bold) and, with no picture, this wide at most; the time
# and where it comes from this far apart on one line; its pin down to the bar (2 px wide) this
# tall and this far under the card, its foot this far over the line (over All's strip).
PICTURE_REST_MS = 150  # resting this long on the bar, the card asks for its moment's picture
# Resting on while the bar slides under the pointer (it trails live): the picture asked for last
# stands in while its second is this near the card's (a picture is a segment's, a few seconds),
# and a second further away is asked for, until the rest is this old (a move rests anew): each
# picture is a segment read and a frame decoded.
PICTURE_NEAR_S = 10.0
PICTURE_REST_S = 120.0
_CARD_PICTURE_U = (14.6, 8.2)
_CARD_PAD_U = 0.5
_CARD_RADIUS_U = 0.65
_CARD_PICTURE_RADIUS_U = 0.4
_CARD_PICTURE_GAP_U = 0.4
_CARD_TEXT_U, _CARD_BOLD_U = 1.05, 1.15
_CARD_TEXT_MAX_U = 25.0
_CARD_GAP_U = 0.5
_CARD_PIN_PX = 2.0
_CARD_PIN_U, _CARD_PIN_GAP_U = 1.15, 0.15
_CARD_OVER_LINE_U, _CARD_OVER_STRIP_U = 0.65, 0.5
_CARD_FILL = "rgba(16,18,24,0.92)"
_CARD_RING = "rgba(255,255,255,0.16)"
_CARD_MUTED = 0.65  # where it comes from, and a block's click: lighter
_HOVERED_BLOCK = 0.34  # the strip's block under the pointer, lighter than the others' 0.16
_ICON_GAP_U = 1.8  # between the icon buttons
# 2.8.12: an icon button takes clicks over this square where its neighbours leave room (half
# the gap to each), and at least this tall: the 28 px icons (11 px in a mini player) were small
# targets. Only the hit area grows; the icon is drawn as before.
_HIT_PX = 44.0
_HIT_FLOOR_PX = 28.0
# 2.8.12: the top shade, deeper and flat over the title row's half (the name read 2.8:1, the
# programme 2.2:1 over a white picture; now about 11:1 and 7:1), then fading out.
_TOP_SHADE = 0.8
# 2.13.3: over the audio screen (a radio channel), which has its own shade, a lighter one over
# the title row's band, eased out above the screen's top bar: (where in the band, its alpha).
_SCREEN_TOP_SHADE = ((0.0, 0.6), (0.55, 0.42), (1.0, 0.0))
_TIGHT_GAP_U = 1.0  # in a crowded row
MINUS = "−"
# The source stalled, its connection still open (the texts are shown with translate()).
# i18n: the Stay live indicator on the player bar: the channel sends nothing for now
WAITING = N_("Waiting for the channel…")
# i18n: the Stay live indicator: a new connection to the channel is being opened
RECONNECTING = N_("Reconnecting…")
# The card over the time-shift bar: where the moment under the pointer comes from (after its
# time, "19:55:12 in your buffer"), and over a programme of the bar's day a click's way.
# i18n: the seek bar's hover card, after the time: this moment is in QiTV's own buffer
IN_BUFFER = N_("in your buffer")
# i18n: the seek bar's hover card, after the time: this moment comes from the channel's server
FROM_SERVER = N_("from the channel's server")
# i18n: the seek bar's hover card, after the time: this moment comes from the provider's archive
FROM_ARCHIVE = N_("from the provider's archive")
# i18n: the seek bar's hover card over a programme of the day's strip; {time}: its start, 17:30
PLAY_FROM = N_("Click: play it from {time}")
# 2.9: the picture waits once for the AI captions' distance behind live.
from ui.captions_texts import STARTING as CAPTIONS_WAIT  # noqa: E402

TOOLTIPS = {
    "quality": N_("Quality"),  # i18n: tooltip of the ⚙: a title's versions and conversions (2.8)
    "pip": N_("Second channel (P)"),  # i18n: tooltip; P is the key (picture in picture)
    "layout": N_("Tiles: 2, 4, 6 or 9"),  # i18n: tooltip of the multiview's layout chip
    "restore": N_("The channels of the last grid"),  # i18n: tooltip of the "Last grid" chip
    "mini": N_("Mini player (Alt+P)"),  # i18n: tooltip; the whole window small in a corner
    "fullscreen": N_("Fullscreen (F)"),  # i18n: tooltip; F is the key
    "mini_back": N_("Back to the full window (Alt+P)"),  # i18n: tooltip in the mini player
    "fullscreen_back": N_("Exit fullscreen (F)"),  # i18n: tooltip; F is the key
    "external": N_("Open in external player"),  # i18n: tooltip; VLC or MPV
    "cast": N_("Cast to a TV"),  # i18n: tooltip (2.8): send the picture to a Chromecast
    "volume": N_("Volume (+/−, M)"),  # i18n: tooltip; +, − and M are its keys
    "speed": N_("Normal speed"),  # i18n: tooltip of the playback speed chip (back to 1x)
    # i18n: tooltip of ⏮ on the time-shift bar: back to the start of the programme on now
    "start": N_("Programme start"),
    "fwd60": N_("Forward 60 seconds"),  # i18n: tooltip of the time-shift bar's +60 button
    # The audio screen's dock (Plan 4).
    # i18n: tooltip of the music player's shuffle button: the album's songs in a random order
    "shuffle": N_("Shuffle"),
    # i18n: tooltip of the music player's repeat button while it repeats the song playing
    "repeat_one": N_("Repeat one"),
    "prev_track": N_("Previous track"),  # i18n: tooltip: the album's song before (music player)
    "next_track": N_("Next track"),  # i18n: tooltip: the album's next song (music player)
    "more": N_("More"),  # i18n: tooltip of the music player's ⋯ button: a menu of more controls
}
# The controls the audio dock keeps in its "⋯" menu, in the menu's order: their panels open
# above "⋯" (button_rect), and it is lit while one shows.
MENU_CONTROLS = ("stop", "audio", "subtitles", "picture", "fullscreen", "mini", "library", "search")
REPEAT_MODES = ("off", "all", "one")  # the dock's repeat: none, the album, the song playing
# i18n: tooltip of the second channel's button, dim while the multiview's grid shows (V: key)
PIP_IN_GRID = N_("Leave the multiview first (V)")
# A live channel that failed to open (`show_failed`): play tries it again, nothing records.
# i18n: tooltip of the play button over a channel that failed to open: open it again
TRY_AGAIN = N_("Try again")
# i18n: tooltip of the record button (and a toast) while nothing plays (it failed to open)
NOTHING_PLAYING = N_("Nothing playing")
LIBRARY_LABEL = N_("‹ Library")  # i18n: chip on the player bar: back to the Library; short
# The multiview's chip: the last grid's channels again.
RESTORE_LABEL = N_("Last grid")  # i18n: chip on the player bar (multiview); short
# Controls for a key of the player's (ui.keymap.SHORTCUTS): what they do (translated when
# shown), and that key.
KEY_HINTS = {
    "play": (N_("Play / pause"), "Space"),  # i18n: tooltip of the play button
    # i18n: tooltip of the stop button (2.6): every picture stops, nothing streams
    "stop": (N_("Stop"), "X"),
    "back15": (N_("Back 15 seconds"), "Left"),
    "fwd10": (N_("Forward 10 seconds"), "Right"),
    "golive": (N_("Go live"), "L"),  # i18n: button: jump to the channel's live point
    "previous": (N_("Previous channel"), "Backspace"),
    "guide": (N_("Guide"), "G"),  # i18n: tooltip; the programme guide (EPG)
    "search": (N_("Search"), "Ctrl+F"),  # i18n: tooltip of the search button (verb)
    "title": (N_("Channel info"), "I"),  # i18n: tooltip of the channel's name and logo
    "library": (N_("Back to the Library"), "Esc"),
    "live_tv": (N_("Live TV"), "Ctrl+1"),  # 2.9.3: a movie's way back to live TV
    # 2.11.2: live TV's way to the Library, in the channel bar's own words and key
    "open_library": (N_("Movies and series"), "Ctrl+2"),
    # 2.2: each opens a panel whose − and + are these keys.
    "audio": (N_("Sound: track and sync"), "J, K"),  # i18n: tooltip of the sound button
    # i18n: tooltip of the subtitles button
    "subtitles": (N_("Subtitles: track, file and sync"), "Shift+J, Shift+K"),
    # i18n: tooltip of the Picture button (its panel: aspect ratio, sleep timer
    # and statistics)
    "picture": (N_("Picture, sleep timer and statistics"), "A"),
    "slower": (N_("Slower"), "["),  # i18n: tooltip of the playback speed's − button
    "faster": (N_("Faster"), "]"),  # i18n: tooltip of the playback speed's + button
    # The seek bar's scale chip: what each segment makes the bar span.
    # i18n: tooltip of the seek bar's scale chip's Programme segment
    "scale:programme": (N_("The bar spans the programme"), "Z"),
    # i18n: tooltip of the seek bar's scale chip's 3 h segment
    "scale:hours": (N_("The bar spans the last 3 hours"), "Z"),
    # i18n: tooltip of the seek bar's scale chip's All segment (buffer, server, archive)
    "scale:all": (N_("The bar spans everything you can go back to"), "Z"),
}
# The scale chip's segments (shown with translate(), in their own context: never the channel
# group's "All").
SCALE_CTX = "seek bar scale"
SCALE_LABELS = {
    # i18n: a segment of the seek bar's scale chip: the bar spans the programme on (short)
    Scale.PROGRAMME: N_("Programme", ctx="seek bar scale"),
    # i18n: a segment of the seek bar's scale chip: the bar spans the last 3 hours (short)
    Scale.HOURS: N_("3 h", ctx="seek bar scale"),
    # i18n: a segment of the seek bar's scale chip: the bar spans all it reaches (short)
    Scale.ALL: N_("All", ctx="seek bar scale"),
}
_SCALE = "scale:"  # the chip's segments' names: "scale:programme", "scale:hours", "scale:all"
_SCALE_MIN_BAR_PX = 560.0  # a narrower seek bar has no scale chip (nor the mini window's)
# The scale chip's top this far (u) under the times row's: clear of the knob's foot (All's
# upright knob reaches `_UPRIGHT_OVER_U` under the strip) and of the bar's press area.
_CHIP_DROP_U = 0.4


def _scale_label(scale: Scale) -> str:
    return translate(SCALE_LABELS[scale], ctx=SCALE_CTX)


FAVORITE_KEY = "Ctrl+D"
GRID_KEY = "V"  # the multiview: its grid, or back to one picture
RECORD_KEY = "R"  # record the channel, or stop recording (2.2)
# i18n: tooltip of the record button (and a toast) on a channel played without time-shift
NO_RECORDING = N_("Can't record: this channel plays without time-shift")
# button name -> painting icon, if they differ
_ICONS = {
    "mini": "mini_player",
    "pip": "pip",
    "previous": "recent",
    "quality": "gear",
    "live_tv": "tv",
    "open_library": "clapper",
}
_LABELS = ("live", "indicator", "times")  # shown, not clicked: over the PiP, clicks go on
# A quick second click (a double-click) repeats these steps; on any other control it counts
# once: a toggle (★, ⛶, ▶) would undo itself, a jump (⟲, Next) go one further. The audio dock's
# previous and next tracks count twice (Plan 4): restart, then the song before; two songs on.
# A quick second press on these is another click, never a fullscreen toggle: they open or close
# something, and a second press closes what the first opened.
_AGAIN = (
    "audio",
    "subtitles",
    "picture",
    "quality",
    "volume",
    "layout",
    "external",
    "cast",
    "more",
)
_REPEATS = ("back15", "fwd10", "fwd60", "slower", "faster", "prev_track", "next_track")
# At a time-shifted channel's live edge these are dim and do nothing: nothing is ahead of live,
# and stay-live's rate is no chosen speed.
_INERT_AT_EDGE = ("fwd10", "fwd60", "slower", "speed", "faster")
# The audio dock's (Plan 4): its buttons take clicks past their icons as the icon buttons do.
_DOCK_BUTTONS = ("shuffle", "prev_track", "next_track", "repeat", "more", "level")
# Its sizes are the approved mockup's px at its 920 px wide page (the audio screen's unit).
_DOCK_TOP, _DOCK_SIDE, _DOCK_BOTTOM = 14.0, 26.0, 18.0  # its padding
_DOCK_GAP = 18.0  # between the scrub's row and the buttons'
_DOCK_TIMES_PX = 11.5  # the times' text, in a 1.5 line
_DOCK_SCRUB_GAP = 10.0  # between a time and the line
_DOCK_LINE, _DOCK_KNOB, _DOCK_HALO = 4.0, 12.0, 3.0  # the line, its knob and the knob's halo
_DOCK_SEEK_H = 14.0  # the scrub's box (a press takes as much again above and below)
# Play's circle, and its glyph's box: the mockup's pause is 14 px tall (in its 24 px box),
# painting's fills 0.7 of its box.
_DOCK_PLAY, _DOCK_GLYPH = 54.0, 20.0
_DOCK_ICON, _DOCK_DIM_ICON = 22.0, 18.0  # previous and next; shuffle and repeat
_DOCK_CTL_GAP = 22.0  # between the middle buttons
_DOCK_VOL_ICON, _DOCK_VOL_GAP, _DOCK_VOL_BAR = 18.0, 8.0, 90.0  # the speaker, then its level
_DOCK_MORE = 30.0  # ⋯: a pill as the screen's (its back button's size)
_DOCK_SHADOW_Y, _DOCK_SHADOW_BLUR = 10.0, 30.0  # play's glow: 0 10px 30px
_DOCK_SHADE_AT = 0.4  # the dock's shade is whole 40% down its box, as the mockup's
_DOCK_TEXT = "#e6ebf0"  # previous and next
_DOCK_DIM = "#8d98a4"  # shuffle and repeat while off
_DOCK_TIMES = "#aab4be"  # the times and the speaker
_DOCK_LEVEL = "#cfd6dd"  # the volume's level
_DOCK_PLAY_GLYPH = "#1a0f0a"
_DOCK_SHADE = "#080b0f"  # rgba(8,11,15,.85)
_DOCK_SHADE_ALPHA = 0.85
_DOCK_TRACK = "rgba(255,255,255,0.14)"
_DOCK_GLOW_ALPHA = 0.35  # the knob's halo and play's glow, in the accent
_DOCK_INERT_ALPHA = 0.35  # shuffle, the next track with no album list; a mixed list's repeat
_PILL_FILL = "rgba(255,255,255,0.08)"  # the audio screen's pills (⋯ is one), lit or not
_PILL_ON_FILL = "rgba(224,138,95,0.22)"
_PILL_ON_RING = "rgba(224,138,95,0.55)"
_ICON_BUTTONS = (  # painted as icons
    "previous",
    "guide",
    "live_tv",
    "open_library",
    "search",
    "quality",
    "subtitles",
    "picture",
    "audio",
    "volume",
    "external",
    "cast",
    "pip",
    "grid",
    "mini",
    "fullscreen",
)


def _speed_label(rate: float) -> str:
    return tr(
        "{rate}x", rate=i18n.decimal(f"{rate:g}")
    )  # i18n: playback speed on the player bar ("1.25x")


def _live_label() -> str:
    return tr("LIVE")  # i18n: red badge on the player bar (live TV), in capitals; max ~6 letters


def _go_live_label() -> str:
    return tr("Go live")  # i18n: chip on the time-shift bar: jump to the channel's live point


def _seconds(value: float) -> float:
    """A lag or age in seconds; a negative or non-finite value reads as zero."""
    return value if math.isfinite(value) and value > 0 else 0.0


def fmt_behind(seconds: float) -> str:
    """'−MM:SS' behind live ('−H:MM:SS' from an hour); a negative or non-finite lag reads as 0."""
    total = int(_seconds(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{MINUS}{hours}:{minutes:02d}:{secs:02d}"
    return f"{MINUS}{minutes:02d}:{secs:02d}"


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _optional(value: object) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) else None


# What a mirror (`Transport.add_mirror`) is not told: what belongs to the window it shows over
# (its small picture, a radio's screen under it, the window's mode: its own way back) and whether
# it shows (`poke`, `hold`, `dismiss`: its own hover).
OWN_SETTERS = ("set_pip_rect", "follow_pip", "leave_to_screen", "set_window_mode")
_ORDER = itertools.count()  # the order the mirrored setters were called in
_Setter = TypeVar("_Setter", bound=Callable[..., None])


def _mirrored(setter: _Setter) -> _Setter:
    """What the controls show, not whether they show: each mirror (`Transport.add_mirror`) is
    told each call too, and one added later the last call of each, in the order they came."""
    name = setter.__name__

    @functools.wraps(setter)
    def tell(self: "Transport", *args: Any, **kwargs: Any) -> None:
        setter(self, *args, **kwargs)
        self._told[name] = (next(_ORDER), args, kwargs)
        for mirror in tuple(self._mirrors):
            if isValid(mirror):
                getattr(mirror, name)(*args, **kwargs)
            else:
                self._mirrors.remove(mirror)  # (its window went)

    tell.mirrored = True
    return cast(_Setter, tell)


class _BarMap:
    """Timeline seconds to fractions of the bar and back (2.6): each part in proportion to its
    seconds, each junction between two parts a gap of `gap` (a fraction of the bar; the gaps
    take half the bar at most). A fraction in a gap is the next part's start."""

    def __init__(self, start: float, end: float, cuts: list[float], gap: float) -> None:
        self.start, self.end = start, end
        self.cuts = [cut for cut in cuts if start < cut < end]
        n = len(self.cuts)
        self.gap = min(gap, 0.5 / n) if n else 0.0
        span = end - start
        self.scale = (1.0 - self.gap * n) / span if span > 0 else 0.0

    def frac(self, t: float) -> float:
        if self.scale <= 0:
            return 1.0
        t = min(max(t, self.start), self.end)
        crossed = sum(1 for cut in self.cuts if cut <= t)
        return min(1.0, (t - self.start) * self.scale + crossed * self.gap)

    def t(self, frac: float) -> float:
        if self.scale <= 0:
            return self.end
        used, previous = 0.0, self.start
        for cut in self.cuts:
            width = (cut - previous) * self.scale
            if frac < used + width:
                return previous + (frac - used) / self.scale
            used += width
            if frac < used + self.gap:
                return cut  # in the gap: where the next part begins
            used += self.gap
            previous = cut
        return min(self.end, previous + max(0.0, frac - used) / self.scale)


def _pieces(rect: QRectF, breaks: Sequence[QRectF]) -> list[QRectF]:
    """`rect` without the x ranges of `breaks` (All's strip: a block either side of a kept
    buffer's break)."""
    pieces = [rect]
    for gap in breaks:
        cut: list[QRectF] = []
        for r in pieces:
            if gap.right() <= r.left() or gap.left() >= r.right():
                cut.append(r)
                continue
            if gap.left() > r.left():
                cut.append(QRectF(r.left(), r.top(), gap.left() - r.left(), r.height()))
            if gap.right() < r.right():
                cut.append(QRectF(gap.right(), r.top(), r.right() - gap.right(), r.height()))
        pieces = cut
    return pieces


@dataclass(frozen=True)
class _TitleRow:
    """The top row: the channel's (or title's) name, on live TV a star after it, the clock."""

    name: str  # elided to its room
    name_rect: QRectF
    star: QRectF  # empty but on live TV
    record: QRectF  # the record button (2.2): empty but on live TV
    rec: QRectF  # the REC chip: empty but while it records
    subtitle_x: float
    clock: str
    clock_rect: QRectF


@dataclass(frozen=True)
class _Timeline:
    """One `LiveSession.timelineChanged` state, in timeline seconds."""

    start: float
    end: float
    position: float
    live_edge: float
    lag: float
    shown: float  # the lag as the Stay live indicator shows it (settled, in half seconds)
    mode: Mode
    rate: float
    nudge: float  # the rate stay-live's nudge ramps to (1.0: none)
    paused: bool
    target: float
    stalled: bool
    reconnecting: bool  # the helper opens a new connection (raw TS)
    captions_wait: bool  # 2.9: it waits once to get the AI captions' distance behind live
    auto: bool  # Auto latency
    adjusted: bool  # the channel's Auto target moved from where Auto starts
    archive: bool = False  # the provider's archive plays (catch-up)
    buffer_start: Optional[float] = None  # the bar reaches into an archive: the buffer's start
    # 2.15: where a site's recording reaches yet, before the buffer (past it: not there yet)
    window_end: Optional[float] = None
    # 2.7: the bar reaches the channel's server window (or a server part) from here ...
    window_start: Optional[float] = None
    archive_part: bool = False  # ... or (also) a provider's archive played through the session
    server_start: Optional[float] = None  # 2.16: with both, where the channel's own begins
    parts: tuple[Part, ...] = ()  # 2.6: a kept buffer's runs, each with its time of day
    behind: Optional[float] = None  # 2.6: seconds behind now in the day, the time away included

    @classmethod
    def from_state(cls, state: dict) -> "_Timeline":
        return cls(
            start=float(state["start"]),
            end=float(state["end"]),
            position=float(state["position"]),
            live_edge=float(state["live_edge"]),
            lag=_seconds(float(state["lag"])),
            shown=SettledLag.rounded(_seconds(float(state.get("shown", state["lag"])))),
            mode=Mode(state["mode"]),
            rate=float(state["rate"]),
            nudge=float(state.get("nudge", 1.0)),
            paused=bool(state["paused"]),
            target=float(state.get("target", TARGETS["normal"])),
            stalled=bool(state.get("stalled", False)),
            reconnecting=bool(state.get("reconnecting", False)),
            captions_wait=bool(state.get("captions_wait", False)),
            auto=bool(state.get("auto", False)),
            adjusted=bool(state.get("adjusted", False)),
            archive=bool(state.get("archive", False)),
            buffer_start=_optional(state.get("buffer_start")),
            window_end=_optional(state.get("window_end")),
            window_start=_optional(state.get("window_start")),
            archive_part=bool(state.get("archive_part", False)),
            server_start=_optional(state.get("server_start")),
            parts=tuple(parts_from_state(state.get("parts"))),
            behind=_optional(state.get("behind")),
        )


@dataclass(frozen=True)
class HoverCard:
    """What the card over the time-shift bar says (`Transport.hover_card`): timeline second
    `t`, its time as the knob's bubble names it ("19:55:12"), where it comes from (in your
    buffer, from the channel's server, from the provider's archive) and the guide's programme
    there ("": none). Over a block of All's strip it names the block: `title`, its times as
    `time` ("17:30 – 18:40"), and `where` says a click plays it from `t` (its start on the bar)."""

    t: float
    time: str
    where: str
    title: str


@dataclass(frozen=True, eq=False)  # (compared by its `look`)
class _Card:
    """The hover card as drawn: what it says, the strip's block it names (None: a moment),
    its box, its pin down to the bar, the picture's box and image (empty, None: no picture),
    and its lines: (text, bold, muted, box)."""

    card: HoverCard
    span: Optional[Span]
    box: QRectF
    pin: QRectF
    picture: QRectF
    image: Optional[QImage]
    lines: tuple[tuple[str, bool, bool, QRectF], ...]

    def look(self) -> tuple:
        """What a repaint compares: what it says, where it is, and its picture (another one
        repaints it too)."""
        box = self.box.toAlignedRect().getRect()
        picture = self.image.cacheKey() if self.image is not None else None
        return (self.card, self.span, box, round(self.pin.center().x()), picture)

    def area(self) -> QRectF:
        """What it covers: the box and the pin."""
        return self.box.united(self.pin)


def _crop(image: QImage, target: QRectF) -> QRectF:
    """The middle of `image` with `target`'s proportions (a picture fills its box)."""
    w, h = float(image.width()), float(image.height())
    if target.height() <= 0 or h <= 0:
        return QRectF(0, 0, w, h)
    aspect = target.width() / target.height()
    if w / h > aspect:
        cut = h * aspect
        return QRectF((w - cut) / 2, 0, cut, h)
    cut = w / aspect
    return QRectF(0, (h - cut) / 2, w, cut)


class Transport(Overlay):
    # i18n: what a screen reader calls the player controls (seek bar and buttons on the video)
    accessible_name = N_("Player controls")
    pass_empty_tooltip = True  # off its controls, the parent's tooltip shows

    playPauseRequested = Signal()
    stopRequested = Signal()  # 2.6: ■, every picture stops and nothing streams
    seekRequested = Signal(int)
    seekRelativeRequested = Signal(int)
    speedRequested = Signal(float, str)  # the rate, and the control it came from (2.15: logged)
    fullscreenRequested = Signal()
    audioRequested = Signal()
    subtitleRequested = Signal()
    pictureRequested = Signal()  # the Picture panel: aspect, sleep timer, stats
    nextRequested = Signal()
    goLiveRequested = Signal()
    programmeStartRequested = Signal()
    seekToRequested = Signal(float)
    pipRequested = Signal()  # the second channel: open picture in picture, or close it
    gridRequested = Signal()  # the multiview: its grid, or back to one picture
    layoutRequested = Signal()  # the grid's layout chip: the layouts to pick from
    restoreRequested = Signal()  # the grid's "Last grid" chip: the last grid's channels
    miniPlayerRequested = Signal()
    # "Open in external player": the shell's menu opens from this point (the button's
    # top-left, global coordinates).
    externalRequested = Signal(QPoint)
    # Cast (2.8): the devices' menu opens from this point (the button's top-left, global).
    castRequested = Signal(QPoint)
    volumeRequested = Signal()  # the speaker: the mixer, on the large picture's row
    searchRequested = Signal()
    guideRequested = Signal()
    previousRequested = Signal()  # the channel before
    infoRequested = Signal()  # the channel's name: its info (the banner)
    favoriteRequested = Signal()  # the star after the name: add or remove the channel
    libraryRequested = Signal()  # ‹ Library: back to the Library the title came from (Esc)
    liveTvRequested = Signal()  # 2.9.3: a movie's TV button: live TV again (Ctrl/⌘+1)
    openLibraryRequested = Signal()  # 2.11.2: live TV's Library button (Ctrl/⌘+2)
    qualityRequested = Signal()  # 2.8: the ⚙ quality menu
    recordRequested = Signal()  # the record button: record the channel, or stop (2.2)
    bandChanged = Signal()  # its controls changed (a mode, the bar): controls_top() moved
    # The audio dock's (Plan 4); a film's Next stays nextRequested.
    prevTrackRequested = Signal()  # the album's song before (or this one from its start)
    nextTrackRequested = Signal()  # the album's next song
    shuffleRequested = Signal()
    repeatRequested = Signal()  # the next of off, the album, the song
    # ⋯: its menu opens from this point (the button's top-left, global coordinates).
    moreRequested = Signal(QPoint)
    volumeSetRequested = Signal(int)  # the volume's bar, pressed or dragged: this level (0-100)

    def __init__(
        self,
        parent: QWidget | None = None,
        idle_ms: int = 3000,
        now: Callable[[], datetime] = _local_now,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`clock`: what a recording's start (`set_recording`) and a rest on the bar
        (`PICTURE_REST_S`) are measured on."""
        super().__init__(parent)
        self._mirrors: list[Transport] = []  # what shows what this one does (`add_mirror`)
        self._told: dict[str, tuple[int, tuple, dict]] = {}  # each mirrored setter's last call
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._now = now
        self._rec_clock = clock
        self._rest_clock = clock
        self._rec_since: Optional[float] = None  # recording since (the clock's), else None
        self._rec_timer = QTimer(self)  # the REC chip counts the seconds while shown
        self._rec_timer.setInterval(1000)
        self._rec_timer.timeout.connect(self._tick_rec)
        self._live = False
        self._timeshift = False
        self._audio = False  # the audio screen's dock (show_audio)
        self._shuffle = False
        self._repeat = "off"  # REPEAT_MODES
        self._has_list = False  # an album list: shuffle and the next track act
        self._has_next = False  # something follows: the next track acts (set_audio_state)
        self._has_repeat = True  # repeat acts (a mixed playlist's entry: it has none)
        self._level_drag = False  # the volume's bar is being pressed or dragged
        self._title = ""
        self._logo: QPixmap | None = None
        self._subtitle = ""
        self._position = 0
        self._length = 0
        self._paused = False
        self._speed = 1.0
        self._next_available = False
        self._pip_available = False  # the window can open a second channel
        self._pip_open = False
        self._grid_available = False  # the window can show the multiview's grid
        self._grid_shown = False
        self._grid_layout = ""  # the grid's layout, as its chip names it ("2×2")
        self._grid_cells = 0  # its tiles: the chip's picture (painting's "layout_4")
        self._grid_restorable = False  # the last grid can come back: its chip shows
        self._grid_big = False  # a tile is big: the grid's button brings the grid back
        self._pip_rect = QRect()  # the small picture: the shades leave it alone
        # 2.13.3: the audio screen's own controls under it, a radio channel's (leave_to_screen)
        self._screen_controls = QRegion()
        self._muted = False  # the large picture's mute: the speaker shows it
        self._level = 100  # and its volume (libVLC's default until the mixer says)
        self._mini = self._fullscreen = False  # their buttons then show the way back
        self._cast_available = False  # 2.8: QiTV can cast (its button shows) ...
        self._casting = False  # ... and casts now (the button is lit)
        self._favorite = False  # the live channel is a favorite: its star is lit
        self._library = False  # the title came from the Library: ‹ Library shows
        self._failed = False  # a live channel that failed to open (show_failed)
        self._quality = False  # 2.8: its server offers versions or conversions: ⚙ shows
        self._held = ""  # the button whose panel is open: no fade meanwhile, and it is lit
        self._stay = False  # no fade meanwhile either (`stay_up`)
        self._hand = False  # the pointer is over the title row's controls
        self._timeline: _Timeline | None = None
        self._claimed: tuple[object, ...] = ()  # what hole_claims() covered last
        self._ticks: list[tuple[float, str]] = []
        self._spans: tuple[Span, ...] = ()
        self._scale = ScaleState()  # what the bar spans: its own, a mirror's is the mirror's
        self._framed_at: Optional[float] = None  # the position the bar was last drawn for
        self._asked: Optional[float] = None  # the point a seek was asked for (`note_seek_target`)
        self._asked_seen = False  # a state's position was up to _ASKED_REACH_S short of it
        # 2.16: worked out once for what they depend on (a move laid the guide over the bar out
        # some 30 times, and built the card twice): each memo is (its key, its value).
        self._offered_memo: Optional[tuple[tuple, tuple[Scale, ...]]] = None
        self._frame_memo: Optional[tuple[tuple, Frame]] = None
        self._guide_memo: Optional[tuple[tuple, bool]] = None
        self._card_memo: Optional[tuple[tuple, Optional[_Card]]] = None
        self._pictures_made = 0  # picture_ready()s: a picture at hand may have come
        self._edge_lag: float | None = None
        self._catching_up = False
        self._stalled = False  # the source stalled at the live edge: `WAITING` ...
        self._captions_wait = False  # 2.9: it waits for the AI captions' distance
        self._reconnecting = False  # ... and a new connection is being opened: `RECONNECTING`
        self._auto: bool | None = None  # Auto latency: whether its target moved (else None)
        self._rate = 1.0
        # A bar fraction, not a time: the knob stays under the cursor while the buffer slides.
        self._drag: float | None = None
        self._pressed_knob: Optional[QPointF] = None  # the knob's centre a press on it took
        self._pressed_at: Optional[QPointF] = None  # where the bar was pressed
        self._pressed_block: Optional[Span] = None  # the strip's block pressed (All, a guide)
        self._last_move = QPointF(-1, -1)
        self._poked_at: Optional[QPointF] = None  # where the last real move poked
        self._pointer: QPointF | None = None  # where the pointer rests over it (None: away)
        # The card over the bar: where the pointer is for it (None: away, or a press elsewhere),
        # where its pictures come from, where it was last painted and what was repainted for
        # it last, and whether the host's mask reaches over it (told to the host).
        self._hover_pos: Optional[QPointF] = None
        self._source: Optional[Callable[[float, bool], Optional[QImage]]] = None
        self._card_drawn = QRectF()
        self._card_seen: Optional[tuple] = None
        self._lifted = False
        # Resting on the bar, the second its picture was last asked to be made for (None: the
        # pointer moved since, or has not rested), and when the rest began (`_rest_clock`): a
        # bar sliding under it asks again past PICTURE_NEAR_S, for PICTURE_REST_S.
        self._fetched: Optional[float] = None
        self._rest_since = 0.0
        self._rest = QTimer(self)  # the pointer rests on the bar: the picture is asked for
        self._rest.setSingleShot(True)
        self._rest.setInterval(PICTURE_REST_MS)
        self._rest.timeout.connect(self._rested)
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(idle_ms)
        self._idle.timeout.connect(self._on_idle)
        self._clock = QTimer(self)  # repaint so the clock stays current while shown
        self._clock.setInterval(30_000)
        self._clock.timeout.connect(self._tick)
        self._clock.start()
        # 2.12: kept until what they were measured for changes (`_layout_key`, the title row's
        # texts, the width and language): a tick laid the row out again 4 times a second.
        self._layout_cache: Optional[tuple[tuple, dict[str, QRectF]]] = None
        self._title_cache: Optional[tuple[tuple, _TitleRow]] = None
        self._fitted = ("", "")  # the Stay live indicator's (name, text) as the layout fit it
        self._band_stale = False  # hidden, its controls changed: told as it shows
        self._look: Optional[tuple] = None  # the last tick's (`_tick_look`); None: hidden
        if parent is not None:
            parent.installEventFilter(self)
        self._fit()
        self.hide()

    # ---- public API ---------------------------------------------------------------------------

    @_mirrored
    def show_vod(self, title: str, subtitle: str) -> None:
        self._set_mode(False, title, subtitle)

    @_mirrored
    def show_live(self, title: str, subtitle: str, logo: QPixmap | None = None) -> None:
        """Live channels show a badge before the name: the logo, else the name's initials."""
        self._set_mode(True, title, subtitle, logo=logo)

    @_mirrored
    def show_timeshift(self, title: str, subtitle: str, logo: QPixmap | None = None) -> None:
        """Show a pipeline live channel. A different title (a zap) forgets the old timeline."""
        self._set_mode(True, title, subtitle, timeshift=True, logo=logo)

    @_mirrored
    def show_failed(self, title: str, subtitle: str, logo: QPixmap | None = None) -> None:
        """A live channel that failed to open (2.8.12): live TV's controls, so a mouse reaches
        the guide, the previous channel and Search; play (▶) tries it again, the LIVE badge
        stays away and the record button says nothing plays. Any other mode ends it."""
        self._set_mode(True, title, subtitle, logo=logo)
        self._failed = True
        self._paused = True  # ▶: nothing plays
        self.update()
        self._controls_changed()

    def failed(self) -> bool:
        """It shows a channel that failed to open (`show_failed`)."""
        return self._failed

    @_mirrored
    def show_audio(self, title: str, subtitle: str) -> None:
        """Be the audio screen's dock for a song (`title`, `subtitle`: what plays; the screen
        shows them, the dock draws none). It stays up until another mode or end_audio()."""
        self._set_mode(False, title, subtitle, audio=True)

    @_mirrored
    def set_audio_state(
        self,
        shuffle: bool,
        repeat: str,
        has_list: bool,
        has_next: Optional[bool] = None,
        *,
        has_repeat: bool = True,
    ) -> None:
        """The dock's toggles: shuffle on, `repeat` one of REPEAT_MODES, and whether there is
        an album list (without one shuffle and the next track are dim and do nothing).
        `has_next`: whether something follows all the same (default: the list's; with no
        list, an audio-only episode's next one in its folder, a playlist's next entry).
        `has_repeat`: whether repeat acts (False: a mixed playlist's entry, which its list's
        next follows: dim, it does nothing)."""
        if repeat not in REPEAT_MODES:
            raise ValueError(f"Unknown repeat: {repeat!r}")
        following = bool(has_list) if has_next is None else bool(has_next)
        state = (bool(shuffle), repeat, bool(has_list), following, bool(has_repeat))
        now = (self._shuffle, self._repeat, self._has_list, self._has_next, self._has_repeat)
        if state != now:
            self._shuffle, self._repeat, self._has_list, self._has_next, self._has_repeat = state
            self.update()
            self._controls_changed()

    def audio(self) -> bool:
        """It is the audio screen's dock (show_audio)."""
        return self._audio

    @_mirrored
    def end_audio(self) -> None:
        """The song's screen went (a stop, a picture showed): the dock ends and hides. The next
        show_vod/show_live/… shows that mode's controls; poke() alone shows a film's."""
        if not self._audio:
            return
        self._audio = False
        self._sync_mask()
        self._idle.stop()
        self.hide()
        self.update()
        self._controls_changed()

    def leave_to_screen(self, controls: QRegion) -> None:
        """The audio screen's own controls under it (this widget's coordinates; empty: none),
        over which live TV's controls show for a radio channel (2.13.3): they take their own
        clicks (a widget mask leaves them out), and nothing is drawn over them (the top shade
        stays within the title row's band, above the screen's top bar). The dock has its own
        mask: there they are left out already."""
        if controls == self._screen_controls:
            return
        self._screen_controls = QRegion(controls)
        self._sync_mask()
        self.update()

    def control_text(self, name: str) -> str:
        """What a control says (its tooltip: what it does, and its key), as hovering it does;
        the "⋯" menu names its items with it."""
        return self._tooltip(name)

    @_mirrored
    def set_logo(self, logo: QPixmap | None) -> None:
        """The channel's logo arrived after the channel was shown."""
        self._logo = logo
        self.update()

    def badge_rect(self) -> QRectF:
        """The title row's logo/initials badge (empty for VOD)."""
        if not self._live:
            return QRectF()
        un = ui_units(self.width())
        size = QFontMetricsF(un.font(1.8, QFont.Weight.Bold)).height() * 1.9
        y = un.px(2.4) + (un.px(2.6) - size) / 2
        return QRectF(un.px(3), y, size, size)

    @_mirrored
    def update_timeline(
        self, state: dict, ticks: list[tuple[float, str]], spans: Sequence[Span] = ()
    ) -> None:
        """Take a `LiveSession.timelineChanged` state; never changes visibility.

        `ticks` are programme starts in timeline seconds with their labels; `spans` the guide's
        programmes in timeline seconds (kept for the bar's scales). An optional
        `target` key is the session's effective stay-live target (default: Normal), an optional
        `stalled` key says the source stalled (at the live edge the indicator reads "Waiting for
        the channel…"), and `reconnecting` that a new connection is being opened ("Reconnecting…").
        Optional `auto` and `adjusted` keys: Auto latency, and its target for the channel moved.
        Catch-up: `buffer_start`, where the buffer starts on a bar that reaches into the
        provider's archive; `archive`, the archive plays (the bar is its own).
        2.12: hidden, it only keeps the state (it is laid out as it shows); shown, it repaints
        only what changed since the last tick (`_repaint_tick`).
        """
        tl = _Timeline.from_state(state)
        self._timeline = tl
        asked = self._asked
        if asked is not None:
            short = asked - tl.position
            if 0.0 <= short <= _ASKED_REACH_S:
                self._asked_seen = True  # it landed short of the point (or waits at it)
            elif short > _ASKED_REACH_S or self._asked_seen:
                self._asked = None  # landed elsewhere, or reached: the position's own again
        self._ticks = [(float(t), str(label)) for t, label in ticks]
        self._spans = tuple(spans)
        live = tl.mode is Mode.LIVE
        self._edge_lag = tl.shown
        self._auto = tl.adjusted if tl.auto else None
        self._stalled = live and tl.stalled
        self._reconnecting = self._stalled and tl.reconnecting
        self._captions_wait = live and tl.captions_wait and not self._stalled
        # Steering: any rate but 1x (a nudge's ramp included), slower ones too.
        self._catching_up = live and (tl.rate != 1.0 or tl.nudge != 1.0) and not self._stalled
        self._rate = tl.nudge if tl.nudge != 1.0 else tl.rate  # the nudge's, not the ramp's
        self._speed = 1.0 if live else tl.rate  # stay-live's nudges are not a chosen speed
        self._paused = tl.paused
        if self.isVisible():
            self._repaint_tick()
        self._controls_changed()
        if self._hover_pos is not None or self._drag is not None or self._lifted:
            self._hover_changed()  # (the bar may have gone from under the card)

    @_mirrored
    def note_seek_target(self, t: Optional[float]) -> None:
        """A seek to timeline second `t` is asked (⏮ to a programme's start; a block of All's
        strip clicked; None: a seek or a step elsewhere), told before it is: it opens up to
        `_ASKED_REACH_S` before `t`, in the programme before, and until the position reaches
        `t` the bar's programme is the one at `t` (paused there, it stays so). Forgotten once
        a state's position is further back than that, or past `t` after one was short of it
        (a state from before the seek, past `t`, keeps it), and with the channel."""
        self._asked = None if t is None else float(t)
        self._asked_seen = False

    @_mirrored
    def update_position(self, position_ms: int, length_ms: int) -> None:
        self._position = max(0, position_ms)
        self._length = max(0, length_ms)
        if self.isVisible():
            self._repaint_tick()

    def hover_card(self) -> Optional[HoverCard]:
        """What the card over the time-shift bar says, else None: the pointer over the bar's
        press area with no press (never the times row, the scale chip or the buttons), or a
        drag's point."""
        card = self._card()
        return card.card if card is not None else None

    def hover_rect(self) -> QRectF:
        """The card's box (its pin hangs under it, down to the bar); empty without a card."""
        card = self._card()
        return QRectF(card.box) if card is not None else QRectF()

    @_mirrored
    def set_picture_source(
        self, source: Optional[Callable[[float, bool], Optional[QImage]]]
    ) -> None:
        """Where the card's pictures come from: `source(t, fetch)` is the picture of timeline
        second `t` if one is at hand, else None; `fetch` True may start making it (asked once
        for the second the pointer rested on for PICTURE_REST_MS: painting never does). None:
        no pictures (a channel played directly, a film)."""
        if source == self._source:
            return
        self._source = source
        self._hover_changed()

    def picture_ready(self) -> None:
        """A picture the source was asked for is at hand: the card shows it (a mirror's too,
        which has the same source)."""
        for mirror in tuple(self._mirrors):
            if isValid(mirror):
                mirror.picture_ready()
        self._pictures_made += 1
        self._hover_changed()

    @_mirrored
    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.update()

    @_mirrored
    def set_speed(self, rate: float) -> None:
        self._speed = rate
        self.update()

    @_mirrored
    def set_next_available(self, available: bool) -> None:
        self._next_available = available
        self.update()
        self._controls_changed()

    def set_pip_rect(self, rect: QRect) -> None:
        """Where the small picture is (this widget's coordinates; empty: no PiP). The shades
        leave it alone: cut by the host's mask to the PiP label's row, the bottom shade showed
        as a dark rectangle behind the label."""
        if rect != self._pip_rect:
            self._pip_rect = QRect(rect)
            self.update()

    def follow_pip(self, rect: QRect) -> None:
        """`set_pip_rect` for a rect in the host's coordinates (the PiP frame reports those).

        A slot of this widget, so a report that comes after it was deleted (the window
        closing) is dropped instead of reaching a deleted object."""
        self.set_pip_rect(rect.translated(-self.pos()))

    @_mirrored
    def set_cast_state(self, available: bool, casting: bool) -> None:
        """The cast button (2.8): shown when QiTV can cast, lit while it casts."""
        if (available, casting) != (self._cast_available, self._casting):
            self._cast_available, self._casting = available, casting
            self.update()
            self._controls_changed()

    @_mirrored
    def set_pip_state(self, available: bool, open_: bool) -> None:
        """The second channel's button: shown on live TV when `available`; lit while open."""
        if (available, open_) != (self._pip_available, self._pip_open):
            self._pip_available, self._pip_open = available, open_
            self.update()
            self._controls_changed()

    @_mirrored
    def set_grid_state(
        self,
        available: bool,
        shown: bool,
        layout: str = "",
        restorable: bool = False,
        cells: int = 0,
        big: bool = False,
    ) -> None:
        """The multiview's button: shown on live TV when `available`; while its grid shows it
        shows the way back (one picture; while a tile is big, `big`, the grid), with the layout
        chip beside it: the picture of `cells` tiles and `layout`'s name ("2×2"); and while
        the last grid's channels can come back (`restorable`), a "Last grid" chip."""
        state = (
            available,
            shown,
            layout if shown else "",
            restorable and shown,
            cells if shown else 0,
            big and shown,
        )
        current = (
            self._grid_available,
            self._grid_shown,
            self._grid_layout,
            self._grid_restorable,
            self._grid_cells,
            self._grid_big,
        )
        if state != current:
            (
                self._grid_available,
                self._grid_shown,
                self._grid_layout,
                self._grid_restorable,
                self._grid_cells,
                self._grid_big,
            ) = state
            self.update()
            self._controls_changed()

    def idle_ms(self) -> int:
        """How long it stays up after the last touch (the multiview's tile controls too)."""
        return self._idle.interval()

    @_mirrored
    def set_muted(self, muted: bool) -> None:
        """Whether the large picture is muted: its speaker shows it."""
        if muted != self._muted:
            self._muted = muted
            self.update()

    @_mirrored
    def set_level(self, level: int) -> None:
        """The large picture's volume (0-100): its speaker's waves show it."""
        if level != self._level:
            self._level = level
            self.update()

    def set_window_mode(self, *, mini: bool, fullscreen: bool) -> None:
        """In the mini player or fullscreen, its button shows the way back."""
        if (mini, fullscreen) != (self._mini, self._fullscreen):
            self._mini, self._fullscreen = mini, fullscreen
            self.update()
            self._controls_changed()  # (the mini window has no scale chip)

    def icon(self, name: str) -> str:
        """The icon a button paints now (ui.overlays.painting.draw_icon's name)."""
        if name == "volume":
            return volume_icon(self._level, self._muted)
        if name == "mini" and self._mini:
            return "full_window"
        if name == "fullscreen" and self._fullscreen:
            return "exit_fullscreen"
        if name == "grid" and self._grid_shown and not self._grid_big:
            return "single"  # the way back, as fullscreen's (a big tile's: the grid)
        if name == "repeat" and self._repeat == "one":
            return "repeat_one"
        if name in ("prev_track", "next_track"):
            return name[: -len("_track")]
        return _ICONS.get(name, name)

    @_mirrored
    def set_library_available(self, available: bool) -> None:
        """The "‹ Library" button: shown during a movie or an episode when `available` (it was
        played from the Library); never on live TV."""
        if available != self._library:
            self._library = available
            self.update()
            self._controls_changed()

    @_mirrored
    def set_quality_available(self, available: bool) -> None:
        """The ⚙ quality menu's button (2.8): shown during a film or an episode whose server
        offers versions or conversions, and on a channel whose stream comes in several picture
        sizes (the controller says which)."""
        if available != self._quality:
            self._quality = available
            self.update()
            self._controls_changed()

    @_mirrored
    def set_recording(self, since: Optional[float]) -> None:
        """The channel records since `since` (the clock's): the record button is lit and the
        "● REC 01:23" chip shows; None: it does not."""
        if since == self._rec_since:
            return
        self._rec_since = since
        if since is None:
            self._rec_timer.stop()
        else:
            self._rec_timer.start()
        self.update()
        self._controls_changed()

    def recording(self) -> bool:
        return self._rec_since is not None

    def rec_text(self) -> str:
        """What the REC chip says ("REC 01:23"); "" while nothing records."""
        if self._rec_since is None:
            return ""
        return elapsed_text(self._rec_clock() - self._rec_since)

    @_mirrored
    def set_favorite(self, favorite: bool) -> None:
        """Whether the live channel is a favorite: its star is lit."""
        if favorite != self._favorite:
            self._favorite = favorite
            self.update()

    def title_rects(self) -> dict[str, QRectF]:
        """On live TV the title row's controls: "title" (the logo and the name: the channel's
        info), "favorite" (the star after the name) and "record" (the red dot after it);
        nothing otherwise."""
        if not self._live:
            return {}
        row = self._title_row()
        title = row.name_rect
        badge = self.badge_rect()
        if not badge.isEmpty():
            title = title.united(badge)
        return {"title": title, "favorite": row.star, "record": row.record}

    def rec_rect(self) -> QRectF:
        """The REC chip (empty while nothing records): it only says."""
        return self._title_row().rec if self._live else QRectF()

    def hole_claims(self) -> QRegion:
        """Over the PiP, the clicks this keeps (host coordinates): its buttons and its bar, and
        on live TV the channel's name and star; while the card over the bar shows, the band it
        reaches (`_card_reach`), so the PiP does not cut it. Over the multiview's grid (the
        whole picture) also what it only says (LIVE, the times, the subtitle, the clock), so it
        shows whole."""
        region = QRegion()
        layout = self._layout()
        for name, rect in self._hits(layout).items():
            if name in _LABELS and not self._grid_shown:
                continue
            if name == "seek":
                rect = self._seek_hit(layout)  # its hit area
            region = region.united(QRegion(rect.toAlignedRect()))
        for rect in self.title_rects().values():
            region = region.united(QRegion(rect.toAlignedRect()))
        if self._lifted:  # the card over the bar, wherever it is on it (told as it comes and goes)
            region = region.united(QRegion(self._card_reach()))
        if self._grid_shown:  # over the multiview's grid what it says shows whole too
            row = self._title_row()
            region = region.united(QRegion(row.clock_rect.toAlignedRect()))
            if not row.rec.isEmpty():
                region = region.united(QRegion(row.rec.toAlignedRect()))
            if self._subtitle:
                width = row.clock_rect.left() - ui_units(self.width()).px(2) - row.subtitle_x
                subtitle = QRectF(row.subtitle_x, row.name_rect.y(), width, row.name_rect.height())
                region = region.united(QRegion(subtitle.toAlignedRect()))
        return region.translated(self.geometry().topLeft())

    def controls_top(self) -> int:
        """Where its controls start (host coordinates): the bar's time bubble, else the row.

        The PiP rises above it and the mixer sits on it while the transport shows. The audio
        dock's: its band's top (the scrub's row).
        """
        if self._audio:
            return self.geometry().top() + self._dock_band().top()
        rects = self._layout()
        top = min(rect.top() for rect in rects.values())
        seek = rects.get("seek")
        if seek is not None:  # the wall-clock bubble over the knob, and the ticks' labels
            un = ui_units(self.width())
            bubble = max(
                float(un.px(2.1)), QFontMetricsF(un.font(1.05, QFont.Weight.Bold)).height()
            )
            top = min(top, self._bar_middle(un, seek) - un.px(2.7) - bubble)
        return self.geometry().top() + math.floor(top)

    def top_band_bottom(self) -> int:
        """Where live TV's top band ends (host coordinates): its title row (the logo, the name,
        the star, the record button, REC) and the clock, with the gap hovers_controls() keeps
        under them; 0 for a film's controls and the audio dock, which have no title row. The
        audio screen lays its top bar out below it over a radio channel."""
        if self._audio or not self._live:
            return 0
        un = ui_units(self.width())
        rows = [r.bottom() for r in self.title_rects().values() if not r.isEmpty()]
        bottom = max([*rows, self._title_row().clock_rect.bottom(), float(un.px(5.7))])
        return self.geometry().top() + math.ceil(bottom + un.px(1.0))

    def _controls_changed(self) -> None:
        """The host masks the PiP anew when this shows other controls (a mode, the bar).
        2.12: hidden, nothing is laid out for it: it runs as the controls show (showEvent)."""
        if self.isHidden():
            self._band_stale = True
            return
        self._band_stale = False
        layout = self._layout()
        grid = self._grid_shown  # over the grid its labels and subtitle are claimed too
        seek = layout.get("seek")
        claimed = (
            self.size(),
            tuple(sorted(n for n in layout if n not in _LABELS)),
            seek.getRect() if seek is not None else (),  # All's strip is taller than the line
            tuple((n, r.getRect()) for n, r in self.title_rects().items()),  # moves with the name
            self.rec_rect().getRect() if grid else (),
            grid,
            (
                tuple((n, r.toAlignedRect().getRect()) for n, r in layout.items() if n in _LABELS)
                if grid
                else ()
            ),
            self._subtitle if grid else "",
        )
        if claimed == self._claimed:
            return
        self._claimed = claimed
        host = self.parentWidget()
        if not self.isHidden() and host is not None and hasattr(host, "overlay_changed"):
            host.overlay_changed()
        self.bandChanged.emit()

    def tooltip_at(self, pos: QPointF) -> str:
        """What hovering `pos` says: a control's name and key, or nothing."""
        for name, rect in (*self.title_rects().items(), *self._hits(self._layout()).items()):
            text = self._tooltip(name)
            if text and rect.contains(pos):
                return text
        return ""

    def _tooltip(self, name: str) -> str:
        if name == "record":
            if self._rec_since is not None:
                return key_hint(tr("Stop recording"), RECORD_KEY)  # i18n: tooltip (verb)
            if self._failed:
                return translate(NOTHING_PLAYING)
            if not self._timeshift:
                return translate(NO_RECORDING)
            # i18n: tooltip of the record button: record the channel being watched (verb)
            return key_hint(tr("Record"), RECORD_KEY)
        if name == "play" and self._failed:
            return key_hint(translate(TRY_AGAIN), KEY_HINTS["play"][1])
        if name == "pip" and self._grid_shown:
            return translate(PIP_IN_GRID)
        if name == "grid":
            if self._grid_shown and not self._grid_big:
                what = tr("Back to one picture")  # i18n: tooltip: leave the multiview's grid
            else:
                what = tr("Multiview")  # i18n: tooltip: several channels at once, in a grid
            return key_hint(what, GRID_KEY)
        if name == "favorite":
            if self._favorite:
                what = tr("Remove from favorites")  # i18n: tooltip of the star after the name
            else:
                what = tr("Add to favorites")  # i18n: tooltip of the star after the name
            return key_hint(what, FAVORITE_KEY)
        if name in _INERT_AT_EDGE and name in KEY_HINTS and self._at_live_edge():
            return translate(KEY_HINTS[name][0])  # dim: its key does nothing there either
        if name in KEY_HINTS:
            what, key = KEY_HINTS[name]
            return key_hint(translate(what), key)
        if (name == "mini" and self._mini) or (name == "fullscreen" and self._fullscreen):
            return translate(TOOLTIPS[f"{name}_back"])
        if name == "repeat":
            if self._repeat == "one":
                return translate(TOOLTIPS["repeat_one"])
            # i18n: tooltip of the music player's repeat button (verb: play again, round)
            return tr("Repeat", ctx="music player")
        if name == "level":
            name = "volume"  # the volume's bar: the speaker's keys
        text = TOOLTIPS.get(name, "")
        return translate(text) if text else ""

    def poke(self) -> None:
        """Show (fade later); already shown, only restart the fade: no repaint, no mask. The
        audio dock never fades."""
        if self.isHidden():
            self._fit()
            self.show()  # paints, and the host takes the new mask
        self._fade_later()

    def hold(self, button: str) -> None:
        """Stay up while `button`'s panel is open, the button lit (no fade); "": let go, the
        fade starts again. On the audio dock a control in its "⋯" menu lights "⋯"."""
        if button != self._held:
            self._held = button
            self.update()
        if button:
            self._idle.stop()
        elif self.isVisible() and not self._audio:
            self._idle.start()

    def held(self) -> str:
        """The button whose panel is open ("": none)."""
        return self._held

    def stay_up(self, on: bool) -> None:
        """No fade while `on`: a resize of the small window it is over, begun on its edge
        (ui/small_window.py); off, the fade starts again. Hidden, it stays hidden."""
        self._stay = on
        if on:
            self._idle.stop()
        elif self.isVisible():
            self._fade_later()

    def add_mirror(self, mirror: "Transport") -> None:
        """`mirror` (the player controls over another window: the desktop picture in picture's,
        ui/float_controls.py) shows what this one does from now on: what was said so far (each
        mirrored setter's last call, in the order they came), then each change. Whether it
        shows stays its own (its hover), and so does OWN_SETTERS' part."""
        if mirror is self or mirror in self._mirrors:
            return
        for _order, name, args, kwargs in sorted(
            (order, name, args, kwargs) for name, (order, args, kwargs) in self._told.items()
        ):
            getattr(mirror, name)(*args, **kwargs)
        self._mirrors.append(mirror)

    def hover_at(self, pos: Optional[QPointF]) -> None:
        """The pointer at `pos` over it (this widget's coordinates; None: it left), told by
        what asks the pointer's place while Qt says nothing (QiTV is not the active app: the
        desktop picture in picture's controls): as a move over it, it shows past the jitter,
        resting on its controls keeps it up (`_on_idle`), and over the bar the card follows."""
        if pos is None:
            self._pointer = None
            self._hover_to(None)
            return
        self._pointer = QPointF(pos)
        self._poke_past_jitter(self._pointer)
        if self._hover_pos is None or pos != self._hover_pos:  # (asked again where it rests)
            self._hover_to(self._pointer)

    def _poke_past_jitter(self, pos: QPointF) -> None:
        # 2.8.12: a pointer trembling by a pixel or two keeps nothing up (as PointerHider).
        poked = self._poked_at
        if poked is None or (pos - poked).manhattanLength() >= PointerHider.JITTER_PX:
            self._poked_at = QPointF(pos)
            self.poke()

    def _fade_later(self) -> None:
        if not self._held and not self._audio and not self._stay:
            self._idle.start()

    def dismiss(self) -> None:
        """Hide (a click on the picture, a list or the Library opening); the audio dock stays:
        it ends with end_audio() or another mode."""
        if self._drag is not None or self._audio:
            return  # a drag in progress keeps the bar until release
        self._idle.stop()
        self.hide()

    def _on_idle(self) -> None:
        """The idle time is up: the controls go, unless the pointer rests on them (2.8.12: they
        went from under a resting pointer, though they stay while hovered): the wait starts
        again then."""
        if self._audio:
            return
        if self._pointer is not None and self.hovers_controls(self._pointer):
            self._idle.start()
            return
        self.dismiss()

    def hovers_controls(self, pos: QPointF) -> bool:
        """`pos` (this widget's coordinates) is on the controls: the bottom band from the bar's
        time bubble (or the row) down, or the title row's band. Not the rest of the shades
        (the bottom one reaches 42% up the picture: a pointer left there keeps nothing up)."""
        un = ui_units(self.width())
        top = self.controls_top() - self.geometry().top()
        if self._audio:
            return pos.y() >= top
        title_bottom = max(
            (r.bottom() for r in self.title_rects().values()),
            default=float(un.px(5.7)),
        )
        return pos.y() >= top or pos.y() <= max(title_bottom, float(un.px(5.7))) + un.px(1.0)

    def _tick(self) -> None:
        if self.isVisible():
            self.update()

    def _tick_rec(self) -> None:
        """A second more on the REC chip (it widens at the hour: the controls move then)."""
        if self.isVisible():
            self.update()
            self._controls_changed()

    def texts(self) -> tuple[str, str]:
        if self._audio:  # the dock: the time played, and the song's length (the mockup's)
            return (fmt_duration(self._shown_ms()), fmt_duration(self._length))
        if self._timeshift:
            if not self._shows_bar():
                return (_live_label(), self.indicator_text())
            left = self._left_text(self._frame())
            if self._reads_indicator():
                return (left, self.indicator_text())
            # i18n: under the time-shift bar, right: how far behind live it plays ("−00:38")
            return (left, tr("{behind} behind live", behind=fmt_behind(self._shown_lag())))
        if self._live:
            return (_live_label(), "")
        shown = self._shown_ms()
        return (fmt_duration(shown), "-" + fmt_duration(max(0, self._length - shown)))

    def _left_text(self, frame: Frame) -> str:
        """The time-shift bar's left end as the text under it reads it for `frame`: its time (and
        in the Programme scale the programme's name), All's where the buffer or archive starts."""
        return self._left_parts(frame)[0]

    def _left_parts(self, frame: Frame) -> tuple[str, str]:
        """The bar's left text for `frame` (`_left_text`) and its time alone ("18:22")."""
        tl = self._timeline
        assert tl is not None
        if frame.scale is not Scale.ALL:
            clock = self._clock_text(self._wall_of(frame.view.start))
            if frame.scale is Scale.PROGRAMME and frame.programme is not None:
                return f"{clock} · {frame.programme.title}", clock
            return clock, clock
        if tl.archive:
            archive_from = fmt_clock(self._wall_of(tl.start))
            left = tr(
                "Archive from {time}",  # i18n: under the bar while the provider's archive plays
                time=archive_from,
            )
            return left, archive_from
        buffered = tl.start if tl.buffer_start is None else tl.buffer_start
        buffer_from = fmt_clock(self._wall_of(buffered))
        # i18n: under the time-shift bar, left: the oldest buffered time ("18:44")
        return tr("Buffer from {time}", time=buffer_from), buffer_from

    def _left_fit(self, fm: QFontMetricsF, room: float) -> str:
        """At the live edge, the bar's left text in `room` (the Stay live indicator goes after
        it: the owner's ruling): whole, else its programme's name cut short, else its time
        alone, else nothing."""
        whole, clock = self._left_parts(self._frame())
        if fm.horizontalAdvance(whole) <= room:
            return whole
        named = f"{clock} · "
        if whole.startswith(named):
            cut = fm.elidedText(whole, Qt.ElideRight, room)
            if cut.startswith(named) and len(cut) > len(named) + 1:  # a letter of it at least
                return cut
        return clock if fm.horizontalAdvance(clock) <= room else ""

    def indicator_text(self) -> str:
        """The Stay live indicator as it reads at this size ("" when it is not shown): with
        less room without "adjusted", then without its name."""
        box = self._layout().get("indicator") if self._timeshift else None
        head, tail = self._indicator_parts() if box is None else self._fitted
        if not tail:
            return ""
        return f"{head} ● {tail}" if head else f"● {tail}"

    def mask_region(self) -> QRegion:
        """Where it shows over the host: the title row's band and the bottom shade's, and while
        the card over the bar shows, as high as the tallest card reaches (`_card_reach`)."""
        if self._audio:  # the dock's band: the screen above takes its own clicks
            return QRegion(self._dock_band()).translated(self.geometry().topLeft())
        top_h = round(self.height() * TOP_FRACTION)
        bottom_h = round(self.height() * BOTTOM_FRACTION)
        region = QRegion(QRect(0, 0, self.width(), top_h))
        region += QRegion(QRect(0, self.height() - bottom_h, self.width(), bottom_h))
        if self._lifted:
            region += QRegion(self._card_reach())
        return region.translated(self.geometry().topLeft())

    # ---- state helpers ------------------------------------------------------------------------

    def _shows_bar(self) -> bool:
        if not self._timeshift:
            return not self._live
        return self._timeline is not None  # from the session's first state on, live or not

    def _behind(self) -> bool:
        tl = self._timeline
        return tl is not None and tl.mode is not Mode.LIVE

    def _at_live_edge(self) -> bool:
        """The bar's row at a time-shifted channel's live edge: LIVE in Go live's place, the
        steps forward and the speed dim, the Stay live indicator under the bar."""
        return self._timeshift and self._timeline is not None and not self._behind()

    def _reads_indicator(self) -> bool:
        """The times row's right text is the Stay live indicator (at the live edge; a drag
        there reads where it would go)."""
        return self._at_live_edge() and self._drag is None

    def _seekable(self) -> bool:
        if self._timeshift:
            return self._timeline is not None and self._timeline.end > self._timeline.start
        return self._length > 0

    def _shown_ms(self) -> int:
        return self._position if self._drag is None else round(self._drag * self._length)

    def _shown_t(self) -> float:
        """The moment the knob shows: a drag's within what the bar reaches, never past live."""
        tl = self._timeline
        assert tl is not None
        if self._drag is None:
            return tl.position
        view = self._frame().view
        return min(max(self._bar().t(self._drag), view.start), view.seek_end)

    def _frozen(self) -> bool:
        """A drag, or a pause with the position where the bar was last drawn for: the bar
        keeps what it spans (a seek, a step or ⏮ while paused moves it as when playing; the
        guide changing while paused never does)."""
        tl = self._timeline
        still = tl is not None and tl.position == self._framed_at
        return self._drag is not None or (self._paused and still)

    def _offered(self) -> tuple[Scale, ...]:
        """The scales the timeline offers (All alone but on a time-shifted channel)."""
        tl = self._timeline
        if tl is None or not self._timeshift:
            return (Scale.ALL,)
        frozen = self._frozen()
        key = (tl, self._spans, frozen, self._asked, self._scale.revision)
        memo = self._offered_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        offered = self._scale.offers(
            tl.start, tl.end, tl.position, self._spans, frozen=frozen, at=self._programme_point()
        )
        self._offered_memo = (key, offered)
        return offered

    def _programme_point(self) -> float:
        """Where the bar's programme is looked up: the position, else the point a seek was
        asked for while it opened up to `_ASKED_REACH_S` short of it (`note_seek_target`)."""
        tl = self._timeline
        assert tl is not None
        asked = self._asked
        if asked is not None and 0.0 < asked - tl.position <= _ASKED_REACH_S:
            return asked
        return tl.position

    def _frame(self) -> Frame:
        """What the bar spans now: the chosen scale where the chip shows, else the default
        one (the choice is kept for when the chip shows again). Worked out once per state
        (the timeline, the guide, a drag or a pause, the point asked, the chip, the choice):
        asked again for them, the scale model gives the same."""
        tl = self._timeline
        assert tl is not None
        chip = any(name.startswith(_SCALE) for name in self._layout())
        key = (
            tl,
            self._spans,
            self._drag is not None,
            self._paused,
            self._asked,
            chip,
            self._scale.revision,
        )
        memo = self._frame_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        frame = self._scale.frame(
            tl.start,
            tl.end,
            tl.position,
            self._spans,
            frozen=self._frozen(),
            default=not chip,
            at=self._programme_point(),
        )
        self._framed_at = tl.position
        self._frame_memo = (key, frame)
        return frame

    def _shown_lag(self) -> float:
        """How far behind now the shown position is: the time away too once there are parts
        (2.6), else the lag."""
        tl = self._timeline
        assert tl is not None
        if len(tl.parts) > 1:
            if self._drag is None and tl.behind is not None:
                return _seconds(tl.behind)
            return _seconds((self._wall(0.0) - self._wall_of(self._shown_t())).total_seconds())
        return tl.lag if self._drag is None else _seconds(tl.live_edge - self._shown_t())

    def _bar(self) -> _BarMap:
        """The bar's seconds and fractions now, over what its scale spans (its gaps are
        `GAP_PX` at its width)."""
        tl = self._timeline
        assert tl is not None
        view = self._frame().view
        width = self.seek_rect().width() if len(tl.parts) > 1 else 0.0
        gap = GAP_PX / width if width > 0 else 0.0
        return _BarMap(view.start, view.end, junctions(tl.parts), gap)

    def fraction_of(self, t: float) -> float:
        """Where timeline second `t` is on the time-shift bar, 0 to 1 from its left."""
        if self._timeline is None:
            return 0.0
        return self._bar().frac(t)

    def _wall_of(self, t: float) -> datetime:
        """The local time of day of timeline second `t` (2.6: by its part's time once there
        are parts; else the live edge is now)."""
        tl = self._timeline
        assert tl is not None
        if len(tl.parts) < 2:
            return self._wall(tl.live_edge - t)
        now = self._wall(0.0)
        moment = wall_at(tl.parts, t, live_edge=tl.live_edge, now=now.timestamp())
        return datetime.fromtimestamp(moment, timezone.utc).astimezone()

    def _shown_frac(self) -> float:
        """Where the knob is drawn (and the line played up to), 0 to 1. At the live edge it sits
        on the live dot: stay-live keeps a few seconds behind, which on a short buffer would
        leave it short of the dot and trembling (the bubble still reads the moment playing)."""
        if self._timeshift:
            tl = self._timeline
            assert tl is not None
            frac = self._bar().frac(tl.end if self._reads_indicator() else self._shown_t())
        else:
            frac = self._shown_ms() / self._length if self._length else 0.0
        return min(1.0, max(0.0, frac))

    def _wall(self, seconds_ago: float) -> datetime:
        """Local wall-clock time `seconds_ago` before now, always timezone-aware."""
        now = self._now()
        if now.tzinfo is None:
            now = now.astimezone()  # a naive clock reads local time
        then = now.astimezone(timezone.utc) - timedelta(seconds=_seconds(seconds_ago))
        return then.astimezone()

    def _indicator_parts(self) -> tuple[str, str]:
        """The whole indicator: its name and its text."""
        variants = self._indicator_variants()
        return variants[0] if variants else ("", "")

    def _indicator_variants(self) -> list[tuple[str, str]]:
        """The indicator's (name, text), the whole first, then shorter ones for less room:
        without "adjusted", then without the name (the LIVE badge says live)."""
        if self._edge_lag is None:
            return []
        # The mode that keeps a channel near its live point.
        head = tr("Stay live")  # i18n: the latency indicator's name on the player bar; short
        if self._stalled:
            tail = translate(RECONNECTING if self._reconnecting else WAITING)
            return [(head, tail), ("", tail)]
        if self._captions_wait:
            tail = translate(CAPTIONS_WAIT)
            return [(head, tail), ("", tail)]
        seconds = i18n.decimal(f"{self._edge_lag:g}")
        adjusted = ""
        if self._auto is not None:
            # i18n: Stay live indicator (Auto latency): how far behind live it plays; s = seconds
            lag = tr("≈ {seconds} s behind", seconds=seconds)
            if self._auto:
                # i18n: the Stay live indicator: Auto latency raised this channel's delay
                adjusted = tr("adjusted")
        else:
            # i18n: Stay live indicator: how far behind the channel's source it plays; s = seconds
            lag = tr("≈ {seconds} s behind source", seconds=seconds)
        rate = ""
        if self._catching_up:
            speed = i18n.decimal(f"{self._rate:g}")
            if self._rate < 1.0:
                # i18n: the Stay live indicator: it plays slower to build a buffer ("0.95×")
                rate = tr("adding buffer {rate}×", rate=speed)
            elif self._rate > 1.0:
                # i18n: the Stay live indicator: it plays faster to get nearer live ("1.05×")
                rate = tr("catching up {rate}×", rate=speed)
            else:
                rate = tr("catching up")  # i18n: the Stay live indicator
        whole = " · ".join(part for part in (lag, adjusted, rate) if part)
        short = " · ".join(part for part in (lag, rate) if part)
        variants = [(head, whole)]
        if short != whole:
            variants.append((head, short))
        variants.append(("", short))
        return variants

    def _indicator_fit(self, un: Units, room: float) -> tuple[str, str, float]:
        """The indicator's (name, text) for `room` and its width: the first variant that fits
        whole, else the shortest one painted elided in the room, else none (width 0)."""
        variants = self._indicator_variants()
        if not variants:
            return ("", "", 0.0)
        fm = QFontMetricsF(self._indicator_font(un))
        for head, tail in variants:
            width = self._indicator_bare(un, head) + fm.horizontalAdvance(tail)
            if width <= room:
                return (head, tail, width)
        head, tail = variants[-1]
        if room >= self._indicator_least(un):
            return (head, tail, room)
        return (head, tail, 0.0)

    @classmethod
    def _indicator_bare(cls, un: Units, head: str) -> float:
        """The indicator's width without its text: the name (in its own weight) and the dot."""
        named = QFontMetricsF(cls._indicator_head_font(un)).horizontalAdvance(head) if head else 0.0
        return (named + un.px(0.6) if head else 0.0) + un.px(0.8) + un.px(0.6)

    @classmethod
    def _indicator_least(cls, un: Units) -> float:
        """The indicator at its shortest: the dot and "…" (its text cut, without the name)."""
        return cls._indicator_bare(un, "") + QFontMetricsF(
            cls._indicator_font(un)
        ).horizontalAdvance("…")

    # ---- geometry -----------------------------------------------------------------------------

    def _fit(self) -> None:
        """Cover the whole host, as the banner and toast lay themselves out from it."""
        parent = self.parentWidget()
        if parent is not None and self.geometry() != parent.rect():
            self.setGeometry(parent.rect())

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        # Even while hidden (2.12: noted then, and laid out as it shows).
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._fit()
            self._controls_changed()
        return False

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_mask()

    def _sync_mask(self) -> None:
        """The audio dock is its band alone (a widget mask): it covers the host over the audio
        screen, whose controls and page take the clicks above it. Live TV's controls over a
        radio channel's screen are all but the screen's own controls (leave_to_screen). Other
        modes have no mask."""
        if self._audio:
            mask = QRegion(self._dock_band())
        elif not self._screen_controls.isEmpty():
            mask = QRegion(self.rect()).subtracted(self._screen_controls)
        else:
            if not self.mask().isEmpty():
                self.clearMask()
            return
        if self.mask() != mask:
            self.setMask(mask)

    @staticmethod
    def _chip_font(un: Units) -> QFont:
        return un.font(1.2, QFont.Weight.DemiBold)

    @classmethod
    def _chip_h(cls, un: Units) -> float:
        """A chip's height: 2.2u, or its text's at the font's floor (a small window)."""
        return max(float(un.px(2.2)), QFontMetricsF(cls._chip_font(un)).height() + un.px(0.4))

    @staticmethod
    def _times_font(un: Units) -> QFont:
        return un.font(1.25)

    @classmethod
    def _indicator_font(cls, un: Units) -> QFont:
        """The Stay live indicator's text: the times row's (it is that row's right text)."""
        return cls._times_font(un)

    @staticmethod
    def _indicator_head_font(un: Units) -> QFont:
        """Its name: as large, in the weight it had on its own pill."""
        return un.font(1.25, QFont.Weight.DemiBold)

    @staticmethod
    def _rec_font(un: Units) -> QFont:
        """The title row's REC chip."""
        return un.font(1.1, QFont.Weight.DemiBold)

    @staticmethod
    def _live_font(un: Units) -> QFont:
        return un.font(1.15, QFont.Weight.Bold)

    def _title_row(self) -> _TitleRow:
        clock = fmt_clock(self._wall(0.0))
        text = self.rec_text() if self._live else ""
        key = (self.width(), self._title, self._live, clock, text)  # (2.12: kept for these)
        if self._title_cache is not None and self._title_cache[0] == key:
            return self._title_cache[1]
        un = ui_units(self.width())
        left, right = float(un.px(3)), float(self.width() - un.px(3))
        y, row_h = float(un.px(2.4)), float(un.px(2.6))
        clock_w = QFontMetrics(un.font(1.8, QFont.Weight.DemiBold)).horizontalAdvance(clock)
        clock_rect = QRectF(right - clock_w, y, clock_w, row_h)
        badge = self.badge_rect()
        if not badge.isEmpty():
            left = badge.right() + un.px(1.2)
        gap = un.px(0.6)
        room = right - left - clock_w - un.px(4)
        rec_w = 0.0
        if text:
            fm = QFontMetricsF(self._rec_font(un))
            rec_w = 2 * un.px(1.0) + un.px(0.8) + un.px(0.6) + fm.horizontalAdvance(text)
        if self._live:
            # The star, the record button and the REC chip keep their room: the name gives way.
            room -= 2 * (gap + row_h) + (gap + rec_w if text else 0.0)
        names = QFontMetrics(un.font(1.8, QFont.Weight.Bold))
        name = names.elidedText(self._title, Qt.ElideRight, max(0, int(room)))
        name_w = names.horizontalAdvance(name)
        name_rect = QRectF(left, y, name_w + 2, row_h)
        star = record = rec = QRectF()
        subtitle_x = left + name_w + un.px(1.2)
        if self._live:
            star = QRectF(left + name_w + gap, y, row_h, row_h)
            record = QRectF(star.right() + gap, y, row_h, row_h)
            subtitle_x = record.right() + gap
            if text:
                h = self._chip_h(un)
                rec = QRectF(subtitle_x, y + (row_h - h) / 2, rec_w, h)
                subtitle_x = rec.right() + un.px(1.2)
        row = _TitleRow(name, name_rect, star, record, rec, subtitle_x, clock, clock_rect)
        self._title_cache = (key, row)
        return row

    def _layout(self) -> dict[str, QRectF]:
        """The controls' rects (`_layout_now`), kept while what they are measured for stays
        (2.12: `_layout_key`; a tick measured some 30 texts again 4 times a second)."""
        key = self._layout_key()
        cached = self._layout_cache
        if cached is None or cached[0] != key:
            cached = self._layout_cache = (key, self._layout_now())
        return cached[1]

    def _layout_key(self) -> tuple:
        """What the controls' rects depend on: the size, the language, the mode, the row that
        shows and what it holds, the right-hand buttons, and at a time-shifted channel's live
        edge the Stay live indicator's text. The audio dock's: the size and how many digits its
        times have."""
        size = (self.width(), self.height())
        if self._audio:
            return (size, tuple(re.sub(r"\d", "0", text) for text in self.texts()))
        bar = self._shows_bar()
        indicator: tuple = ()
        if self._at_live_edge():
            indicator = (
                self._edge_lag,
                self._stalled,
                self._reconnecting,
                self._captions_wait,
                self._auto,
                self._catching_up,
                self._rate,
            )
        offered = self._offered()
        return (
            size,
            i18n.language(),
            self._live,
            self._timeshift,
            self._failed,
            bar,
            self._timeline is None,
            self._behind(),
            indicator,
            self._next_available,
            self._library,
            self._quality,
            self._cast_available,
            self._pip_available,
            self._grid_available,
            self._grid_shown,
            self._grid_layout,
            self._grid_restorable,
            offered,  # the scale chip's segments
            self._scale.shown_for(offered),  # the chosen scale: All chosen with a guide on
            self._guide_on_bar(),  # the timeline is the strip, taller (`_strip_for`)
            self._mini,  # (none in the mini window)
        )

    def _tick_look(self) -> tuple:
        """What a tick may change on screen: the controls' places, the bottom band, and the
        clock at the top right (its minute: the audio dock shows none)."""
        clock = "" if self._audio else fmt_clock(self._wall(0.0))
        return (self._layout_key(), self._band_look(), clock)

    def _band_look(self) -> tuple:
        """What the bottom band shows that a tick changes without moving a control: play or
        pause, the speed, and on the bar the knob's pixel, the times, the bubble, the ticks,
        the archive's part, the breaks and the card over it (the indicator's text is the
        layout's)."""
        seek = self._layout().get("seek")
        if seek is None:
            return (self._paused, self._speed)
        width = seek.width()
        look: list = [self._paused, self._speed, round(width * self._shown_frac()), self.texts()]
        tl = self._timeline
        if self._timeshift and tl is not None:
            bar = self._bar()
            view = self._frame().view
            look += [
                self.bubble_text(),
                tuple((round(width * bar.frac(t)), label) for t, label in self._tick_times()),
                round(width * self.archive_fraction()),
                tuple(round(width * bar.frac(cut)) for cut in bar.cuts),
                self.scale(),  # the chip's lit segment
                round(width * bar.frac(view.seek_end)),  # where the faint future starts
                view.end >= tl.end,  # the live dot is on the bar
                self._card_look(self._card()),  # (the bubble gives way to it)
            ]
            blocks = self.blocks()  # All's strip: its blocks, their names, the one playing
            if blocks:
                watched = self._watched(blocks)
                look.append(
                    tuple(
                        (round(r.left()), round(r.right()), s.title, s is watched)
                        for r, s in blocks
                    )
                )
        return tuple(look)

    def _repaint_tick(self) -> None:
        """Repaint what changed since the last tick (its `_tick_look`, the clock's seconds in
        the bubble among it): everything when a control moved, the bottom band when only what
        it shows did, else nothing (2.12: the whole window-sized overlay was painted again 4
        times a second)."""
        look, last = self._tick_look(), self._look
        self._look = look
        if last is not None and look[0] != last[0]:
            self.update()
            self._card_seen = self._card_look(self._card())
            return
        if last is None or look[1] != last[1]:
            self._repaint_band(self._card())
        if last is not None and look[2] != last[2]:  # a new minute: the title row's clock
            self.update(QRect(0, 0, self.width(), math.ceil(self._title_bottom()) + 2))

    def _repaint_band(self, card: Optional[_Card]) -> None:
        """Repaint the bottom band, and the card over the bar where it was painted last and
        where it is now (it reaches above the band)."""
        top = max(0, self.controls_top() - self.geometry().top() - 3)  # (the bubble's ring)
        self.update(QRect(0, top, self.width(), self.height() - top))
        for area in (self._card_drawn, card.area() if card is not None else QRectF()):
            if not area.isEmpty():
                self.update(area.toAlignedRect().adjusted(-2, -2, 2, 2))
        self._card_seen = self._card_look(card)

    def _title_bottom(self) -> float:
        """Where the title row ends (the name, the clock, the logo)."""
        row = self._title_row()
        return max(row.name_rect.bottom(), row.clock_rect.bottom(), self.badge_rect().bottom())

    def _layout_now(self) -> dict[str, QRectF]:
        """The controls' rects (`_spaced`), and at a time-shifted channel's live edge the Stay
        live indicator in the times row (`_put_indicator`); in All with a guide the bar's rect
        is the strip's (`_strip_rect`), once the chip is known to show or not. The audio dock
        lays out its own (`_dock_layout`)."""
        if self._audio:
            return self._dock_layout()
        rects = self._spaced()
        if self._at_live_edge():
            self._put_indicator(rects)
        seek = rects.get("seek")
        if seek is not None and self._strip_for(any(n.startswith(_SCALE) for n in rects)):
            rects["seek"] = self._strip_rect(seek, rects["times"])
        return rects

    def _strip_rect(self, line: QRectF, times: QRectF) -> QRectF:
        """All with a guide: the bar's rect is the strip's, `_STRIP_U` tall where the line's
        was, its bottom over the times row by half what a chip outgrows the row and 0.3u (the
        band under the blocks clear of the times; the upright knob's foot clear of the chip,
        `_CHIP_DROP_U` under the row's top). The times, the chip and the buttons keep their
        places; the controls reach higher (`controls_top`)."""
        un = ui_units(self.width())
        h = float(un.px(_STRIP_U))
        clear = max(0.0, (self._chip_h(un) - times.height()) / 2) + un.px(0.3)
        bottom = times.top() - clear
        return QRectF(line.x(), bottom - h, line.width(), h)

    def _guide_on_bar(self) -> bool:
        """The guide has a programme over the timeline wide enough to be a block of All's strip
        at this width (`_guide_extents`, as All's bar maps it). Pure: the layout asks it."""
        tl = self._timeline
        if tl is None or tl.end <= tl.start or not self._spans:
            return False
        key = (tl.start, tl.end, tl.parts, self._spans, self.width())
        memo = self._guide_memo
        if memo is not None and memo[0] == key:
            return memo[1]  # (each `_layout` asks it: once per state)
        un = ui_units(self.width())
        x, width = float(un.px(3)), float(self.width() - 2 * un.px(3))  # the bar's (`_layout_at`)
        on = False
        if width > 0:
            gap = GAP_PX / width if len(tl.parts) > 1 else 0.0
            bar = _BarMap(tl.start, tl.end, junctions(tl.parts), gap)
            on = bool(self._guide_extents(bar, x, width, tl.start, tl.end))
        self._guide_memo = (key, on)
        return on

    def _guide_extents(
        self, bar: _BarMap, x: float, width: float, start: float, end: float
    ) -> list[tuple[float, float, Span]]:
        """The guide's programmes over [`start`, `end`] as the strip draws them, in time order:
        (left, right, programme), the bar `width` wide from `x`. Where two entries overlap the
        earlier keeps its part; one under 2 px wide is not drawn (the line shows there)."""
        extents: list[tuple[float, float, Span]] = []
        taken = x
        for span in sorted(self._spans, key=lambda s: (s.start, s.end)):
            if span.end <= span.start or span.end <= start or span.start >= end:
                continue
            left = max(taken, x + width * bar.frac(span.start))
            right = x + width * bar.frac(span.end)
            if right - left < 2.0:
                continue
            taken = right
            extents.append((left, right, span))
        return extents

    def _strip_for(self, chip: bool) -> bool:
        """The bar is All's strip of the guide's programmes (`blocks`): All chosen on the chip
        (`chip`: it shows) as the zoom-out, on a time-shifted channel's timeline with a guide
        over it (a block of it drawable: `_guide_on_bar`). All alone (no chip: a short
        timeline) and the small windows without the chip (a mirror, the mini player, a narrow
        bar) keep the line as without a strip: its ticks the programmes starting inside what it
        spans, labelled with their names, else the clock's round times; a click there goes to
        the point. Pure: the layout asks it before the bar's frame (which reads the layout)
        can be taken."""
        tl = self._timeline
        if not chip or not self._timeshift or self._audio or tl is None or tl.end <= tl.start:
            return False
        return self._scale.shown_for(self._offered()) is Scale.ALL and self._guide_on_bar()

    def _strip(self) -> bool:
        """The bar is All's strip of the guide's programmes now (as laid out)."""
        layout = self._layout()
        return "seek" in layout and self._strip_for(any(n.startswith(_SCALE) for n in layout))

    def _put_indicator(self, rects: dict[str, QRectF]) -> None:
        """The Stay live indicator as the times row's right text, at its right end: after the
        scale chip (1u from it), else in the whole row: the text at the row's left gives way
        first (`_left_fit`: the owner's ruling, the indicator says whether live is healthy).
        With less room it leaves out "adjusted", then its name, then its text is cut short, or
        it is left out (`_indicator_fit`); where even its shortest cut cannot follow the chip,
        the chip is left out instead."""
        un = ui_units(self.width())
        times = rects["times"]
        pill = self._scale_pill(rects)
        room = times.right() - pill.right() - un.px(1.0) if pill is not None else 0.0
        if pill is not None and room < self._indicator_least(un):
            for name in [name for name in rects if name.startswith(_SCALE)]:
                del rects[name]
            pill = None
        if pill is None:
            room = times.width()
        head, tail, width = self._indicator_fit(un, room)
        self._fitted = (head, tail)
        if width > 0:
            rects["indicator"] = QRectF(times.right() - width, times.y(), width, times.height())

    def _spaced(self) -> dict[str, QRectF]:
        """The controls' rects; in a row too crowded for them (a small window, a longer
        language, every button of the multiview and the second channel), the icons sit closer
        before a text gives way: the multiview's chips or the speed chip's − and +. A
        time-shifted channel spaces them for both its rows, the one before its first state and
        the bar's (2.8.12): the icons keep their places when the bar comes."""
        rows: tuple[Optional[bool], ...] = (False, True) if self._timeshift else (None,)
        if all(self._fits(_ICON_GAP_U, True, row) for row in rows):
            return self._layout_at(_ICON_GAP_U)[0]
        # 2.11.2: live TV's Library button gives way first (the channel bar's reaches the
        # Library): where the row still has no room for its chips and texts with the icons
        # closest (`_fits`), it lays out again without it, before the ⚙ or any text gives way.
        library = all(self._fits(_TIGHT_GAP_U, True, row) for row in rows)
        rects = self._layout_at(_TIGHT_GAP_U, library=library)[0]
        if "quality" in rects and not all(
            self._fits(_TIGHT_GAP_U, True, row, library) for row in rows
        ):
            # 2.8: the ⚙ gives way first (the speed and the other buttons keep their room).
            return self._layout_at(_TIGHT_GAP_U, extras=False, library=library)[0]
        return rects

    def _fits(
        self, icon_gap: float, extras: bool, row: Optional[bool], library: bool = True
    ) -> bool:
        """The row (`_layout_at`'s) has room for its chips and texts with `icon_gap`."""
        rects, crowded = self._layout_at(icon_gap, extras, row, library)
        return not (crowded or self._grid_chips_short(rects) or self._squeezed(rects, row))

    def _squeezed(self, rects: dict[str, QRectF], row: Optional[bool] = None) -> bool:
        """The speed chip went without its − and + (or altogether, under the bar: 2.8, the ⚙
        gives way). `row`: the bar's (True) or the one before a time-shifted channel's first
        state (False), whichever shows now, as `_layout_at`. The Stay live indicator takes no
        room from the icons: it is the times row's (2.8.2: they kept their places while
        "Reconnecting…", "adjusted" or a rate came and went; under the bar nothing else moves)."""
        bar = self._shows_bar() if row is None else row
        return ("speed" in rects or bar) and "slower" not in rects

    def _grid_chips_short(self, rects: dict[str, QRectF]) -> bool:
        """While the grid shows: its layout chip went without its name, or left out, or
        "Last grid" did (closer icons may make room for them)."""
        if not (self._grid_shown and self._grid_layout):
            return False
        chip = rects.get("layout")
        if (
            chip is None
            or chip.width() < self._layout_chip_width(ui_units(self.width()), True) - 0.5
        ):
            return True
        return self._grid_restorable and "restore" not in rects

    def _layout_at(
        self,
        icon_gap: float,
        extras: bool = True,
        row: Optional[bool] = None,
        library: bool = True,
    ) -> tuple[dict[str, QRectF], bool]:
        """The rects with `icon_gap` (u) between the icons (without the ⚙ unless `extras`), and
        whether the chips at their left (LIVE, Go live, ‹ Library) run into the buttons at the
        row's left. `row`: the bar's row (True, with Go live on a time-shifted channel) or the
        one before a time-shifted channel's first state (False), whichever shows now; None:
        the one that shows. `library`: live TV's Library button (2.11.2) is laid out."""
        un = ui_units(self.width())
        left, right = un.px(3), self.width() - un.px(3)
        bottom = self.height() - un.px(3)
        icon = un.px(2.2)
        big = un.px(4.6)
        row_top = bottom - big
        rects: dict[str, QRectF] = {}
        bar = self._shows_bar() if row is None else row
        shifted = bar and self._timeshift
        if bar:
            seek_h = un.px(1.9)
            # As tall as its text: in the mini player the font floor outgrows 1.6u.
            times_h = max(float(un.px(1.6)), QFontMetricsF(self._times_font(un)).height())
            seek_y = row_top - un.px(1.2) - times_h - seek_h
            rects["seek"] = QRectF(left, seek_y, right - left, seek_h)
            rects["times"] = QRectF(left, seek_y + seek_h, right - left, times_h)
            if self._timeshift:  # the scale chip, under the bar's middle
                rects.update(self._scale_rects(un, rects["seek"], rects["times"]))
        cy = row_top + big / 2
        x = float(left)

        def put(name: str, size: float, gap: float) -> None:
            nonlocal x
            rects[name] = QRectF(x, cy - size / 2, size, size)
            x += size + gap

        skip = icon + un.px(1.6)
        if not bar:
            put("play", big, un.px(0.6))
            if self._timeshift:  # before the first state: ← goes back into the buffer
                put("stop", skip, un.px(0.6))
                put("back15", skip, un.px(1.5))
            else:
                put("stop", skip, un.px(1.5))
            left_end = x  # the left buttons and their gap
            buttons = self._right_buttons(extras=extras, library=library)
            if self._failed:  # nothing plays: no LIVE badge (2.8.12)
                x = self._put_right(rects, un, buttons, cy, left_end, icon_gap)
                return rects, x < left_end
            pill_w = self._badge_width(un)
            floor = left_end + pill_w + un.px(0.4)  # the LIVE badge keeps its room
            x = self._put_right(rects, un, buttons, cy, floor, icon_gap)
            rects["live"] = QRectF(x - pill_w - un.px(0.4), cy - un.px(1.1), pill_w, un.px(2.2))
            crowded = rects["live"].left() < left_end
        else:
            # Play first, as before a time-shifted channel's first state (2.8.12): it keeps its
            # place when the bar comes, ⏮ takes ■'s and ◀15 keeps its own; the steps forward
            # follow, ■ after them.
            put("play", big, un.px(0.6))
            if shifted:
                put("start", skip, un.px(0.6))
            put("back15", skip, un.px(0.6))
            ahead = "fwd60" if shifted else "next" if self._next_available else ""
            put("fwd10", skip, un.px(0.6) if ahead else un.px(1.0))
            if ahead:
                put(ahead, skip, un.px(1.0))
            put("stop", skip, un.px(1.0))
            speed_x = x  # the chip goes in once the right side has taken its room
            side = self._side_chip(un, None if row is None else shifted)
            chip_w = side[1] if side is not None else 0.0
            if shifted:  # LIVE at the edge, Go live behind it: the wider one's room either way
                chip_w = max(self._go_live_width(un), self._badge_width(un))
            room = speed_x + chip_w + un.px(0.8)
            buttons = self._right_buttons(extras=extras, library=library)
            x = self._put_right(rects, un, buttons, cy, room, icon_gap)
            if side is not None:
                h = self._chip_h(un)
                rects[side[0]] = QRectF(x - side[1], cy - h / 2, side[1], h)
            end = x - chip_w - un.px(0.8) if side is not None else x  # where the speed ends
            crowded = end < speed_x
            rects.update(self._speed_rects(un, speed_x, cy, end))
        return rects, crowded

    # ---- the audio dock -----------------------------------------------------------------------

    def _dock_unit(self) -> float:
        """A mockup px at this size: the audio screen's (1/920 of its 16:9 page)."""
        return screen_units(self.width(), self.height()).u * 100.0 / MOCK_W

    def _dock_font(self, px: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        """A font of the mockup's `px` (never under the overlays' readable minimum)."""
        return screen_units(self.width(), self.height()).font(px * 100.0 / MOCK_W, weight)

    def _times_font_dock(self) -> QFont:
        font = self._dock_font(_DOCK_TIMES_PX)
        if hasattr(QFont, "Tag"):  # tabular figures, as the mockup's (Qt 6.7)
            font.setFeature(QFont.Tag("tnum"), 1)
        return font

    def _dock_layout(self) -> dict[str, QRectF]:
        """The mockup's dock from the bottom up: the buttons' row 18 px over the bottom (play's
        circle its height), the scrub's 18 px above it, both 26 px in from the sides. The middle
        five centred, 22 px apart; the volume at the right (the speaker, "volume", then its
        bar, "level"); ⋯ at the left."""
        w, h = float(self.width()), float(self.height())
        k = self._dock_unit()
        side, play = _DOCK_SIDE * k, _DOCK_PLAY * k
        cy = h - _DOCK_BOTTOM * k - play / 2
        fm = QFontMetricsF(self._times_font_dock())
        # The mockup's line box at every size, so the band clears the album list's last row:
        # in a small window the text held at the readable minimum runs past it, its digits not.
        times_h = _DOCK_TIMES_PX * 1.5 * k
        scrub_cy = cy - play / 2 - _DOCK_GAP * k - times_h / 2
        rects: dict[str, QRectF] = {
            "times": QRectF(side, scrub_cy - times_h / 2, w - 2 * side, times_h)
        }
        # Each time keeps the room of its widest reading, so the line holds still as they count.
        label = max(fm.horizontalAdvance(re.sub(r"\d", "0", text)) for text in self.texts())
        inset = side + label + _DOCK_SCRUB_GAP * k
        seek_h = _DOCK_SEEK_H * k
        rects["seek"] = QRectF(inset, scrub_cy - seek_h / 2, max(1.0, w - 2 * inset), seek_h)
        middle = (
            ("shuffle", _DOCK_DIM_ICON),
            ("prev_track", _DOCK_ICON),
            ("play", _DOCK_PLAY),
            ("next_track", _DOCK_ICON),
            ("repeat", _DOCK_DIM_ICON),
        )
        gap = _DOCK_CTL_GAP * k
        x = (w - sum(size for _, size in middle) * k - gap * (len(middle) - 1)) / 2
        for name, size in middle:
            rects[name] = QRectF(x, cy - size * k / 2, size * k, size * k)
            x += size * k + gap
        speaker = _DOCK_VOL_ICON * k
        bar = QRectF(w - side - _DOCK_VOL_BAR * k, cy - speaker / 2, _DOCK_VOL_BAR * k, speaker)
        rects["level"] = bar  # the slider: its line runs through the middle of this box
        left = bar.left() - _DOCK_VOL_GAP * k - speaker
        rects["volume"] = QRectF(left, cy - speaker / 2, speaker, speaker)
        more = _DOCK_MORE * k
        rects["more"] = QRectF(side, cy - more / 2, more, more)
        return rects

    def _dock_band(self) -> QRect:
        """The audio dock's band (this widget's coordinates): from its scrub's row (the times,
        or the knob's halo when taller) down. The mockup's box starts 14 px higher, over the
        album list's last row: that part is only its shade's clear start, so it takes none of
        the row's clicks."""
        rects = self._layout() if self._audio else self._dock_layout()
        seek = rects["seek"]
        knob = (_DOCK_KNOB / 2 + _DOCK_HALO) * self._dock_unit()
        top = math.floor(min(rects["times"].top(), seek.center().y() - knob))
        return QRect(0, top, self.width(), max(0, self.height() - top))

    def _side_chip(self, un: Units, behind: Optional[bool] = None) -> Optional[tuple[str, float]]:
        """The chip left of the right-hand buttons under the bar, and its width: on a
        time-shifted channel Go live while it plays behind live (`behind`: as if it did, or
        not), else the LIVE badge in its place; ‹ Library for a title from the Library."""
        if self._timeshift:
            if self._behind() if behind is None else behind:
                return "golive", self._go_live_width(un)
            return "live", self._badge_width(un)
        if self._library and not self._live:
            fm = QFontMetricsF(self._chip_font(un))
            return "library", 2 * un.px(1.0) + fm.horizontalAdvance(translate(LIBRARY_LABEL))
        return None

    def _go_live_width(self, un: Units) -> float:
        """The Go live chip's: its pads, the dot and the label."""
        label = QFontMetricsF(self._chip_font(un)).horizontalAdvance(_go_live_label())
        return 2 * un.px(1.0) + un.px(0.7) + un.px(0.5) + label

    def _badge_width(self, un: Units) -> float:
        """The LIVE badge's: as wide as its word in a longer language ("EN VIVO"), never
        narrower than LIVE's."""
        badge = QFontMetricsF(self._live_font(un)).horizontalAdvance(_live_label())
        return max(float(un.px(5.2)), badge + un.px(1.6))

    @staticmethod
    def _scale_font(un: Units, on: bool = True) -> QFont:
        """The scale chip's: the shown segment's bold (each is measured so, holding still)."""
        return un.font(1.2, QFont.Weight.Bold if on else QFont.Weight.DemiBold)

    def _scale_rects(self, un: Units, seek: QRectF, times: QRectF) -> dict[str, QRectF]:
        """The scale chip in the times row under the bar, centred on the bar's middle, its top
        `_CHIP_DROP_U` under the row's (taller than the times, it reaches into the gap above
        the buttons, never up to the knob's foot): a
        segment per offered scale ("scale:programme" …), each as wide as its label, when the
        timeline offers two or more ("3 h | All" where the guide knows nothing at the
        position: centred, the narrower chip moves no button). None in the small windows: the
        mini window mode (the mini player, the desktop picture in picture's controls) and a
        bar narrower than `_SCALE_MIN_BAR_PX`."""
        offered = self._offered()
        if len(offered) < 2 or self._mini or seek.width() < _SCALE_MIN_BAR_PX:
            return {}
        fm = QFontMetricsF(self._scale_font(un))
        pad = un.px(1.0)
        widths = [2 * pad + fm.horizontalAdvance(_scale_label(s)) for s in offered]
        h = self._chip_h(un)
        x, top = seek.center().x() - sum(widths) / 2, times.top() + un.px(_CHIP_DROP_U)
        rects: dict[str, QRectF] = {}
        for s, w in zip(offered, widths):
            rects[_SCALE + s.value] = QRectF(x, top, w, h)
            x += w
        return rects

    def _scale_pill(self, rects: dict[str, QRectF]) -> Optional[QRectF]:
        """The scale chip's pill (its segments together), None without it."""
        segments = [r for name, r in rects.items() if name.startswith(_SCALE)]
        if not segments:
            return None
        return segments[0].united(segments[-1])

    def _chip_at(self, rects: dict[str, QRectF], pos: QPointF) -> Optional[str]:
        """The scale chip's segment under `pos` (under the bar's press area, which ends at the
        times row)."""
        for name, rect in rects.items():
            if name.startswith(_SCALE) and rect.contains(pos):
                return name
        return None

    def _speed_rects(self, un: Units, x: float, cy: float, room: float) -> dict[str, QRectF]:
        """− 1.25x + from `x`: as wide and tall as their text, whose font stops at a floor
        while u shrinks with the window (in a small one, "1.25x" was cut off). Short of
        `room` (a mini player's), the number alone (it goes back to 1x), else nothing."""
        fm = QFontMetricsF(self._chip_font(un))
        h = self._chip_h(un)
        step = max(float(un.px(2.2)), fm.horizontalAdvance("+") + 2 * un.px(0.6))
        widest = max(fm.horizontalAdvance(_speed_label(rate)) for rate in SPEEDS)
        label = max(float(un.px(3.6)), widest + 2 * un.px(0.4))
        top = cy - h / 2
        if x + 2 * step + label <= room:
            return {
                "slower": QRectF(x, top, step, h),
                "speed": QRectF(x + step, top, label, h),
                "faster": QRectF(x + step + label, top, step, h),
            }
        return {"speed": QRectF(x, top, label, h)} if x + label <= room else {}

    def _put_right(
        self,
        rects: dict[str, QRectF],
        un: Units,
        buttons: tuple[str, ...],
        cy: float,
        floor: float,
        icon_gap: float = _ICON_GAP_U,
    ) -> float:
        """The icon buttons from the right edge inwards, `icon_gap` (u) apart, the layout
        chip just left of the multiview's button, then "Last grid": the chips keep to the right
        of `floor` (what the left side and the row's chip need), "Last grid" giving way first,
        then the layout's name. Where the next control ends."""
        icon = un.px(2.2)
        step = icon + un.px(icon_gap)
        x = float(self.width() - un.px(3))
        chip, named, restore = self._grid_chips(un, x - len(buttons) * step - floor)
        h = self._chip_h(un)
        for name in buttons:
            x -= icon
            rects[name] = QRectF(x, cy - icon / 2, icon, icon)
            x -= un.px(icon_gap)
            if name == "grid" and chip:
                rects["layout"] = QRectF(x - chip, cy - h / 2, chip, h)
                x -= chip + un.px(1.8)
        if chip and "layout" not in rects:  # never: the chip shows with the grid's button
            rects["layout"] = QRectF(x - chip, cy - h / 2, chip, h)
            x -= chip + un.px(1.8)
        if restore:
            rects["restore"] = QRectF(x - restore, cy - h / 2, restore, h)
            x -= restore + un.px(1.2)
        return x

    def _grid_chips(self, un: Units, room: float) -> tuple[float, bool, float]:
        """While the grid shows: the layout chip's width (0: no room for it), whether it names
        the layout, and the "Last grid" chip's width (0: left out), within `room`."""
        if not (self._grid_shown and self._grid_layout):
            return 0.0, False, 0.0
        gap = un.px(1.8)
        full, short = self._layout_chip_width(un, True), self._layout_chip_width(un, False)
        restore = 0.0
        if self._grid_restorable:
            fm = QFontMetricsF(self._chip_font(un))
            restore = 2 * un.px(1.0) + fm.horizontalAdvance(translate(RESTORE_LABEL))
        if restore and full + gap + restore + un.px(1.2) <= room:
            return full, True, restore
        if full + gap <= room:
            return full, True, 0.0
        if short + gap <= room:
            return short, False, 0.0
        return 0.0, False, 0.0  # a mini player's: the layouts wait for a larger window

    def _layout_chip_parts(self, un: Units, named: bool) -> tuple[float, float, float, float]:
        """The layout chip's inner sizes: its pad, the picture's width, the name's (0 without
        it) and ⌄'s."""
        h = self._chip_h(un)
        name = QFontMetricsF(self._chip_font(un)).horizontalAdvance(self._grid_layout)
        return float(un.px(0.8)), h * 0.95, name if named else 0.0, h * 0.5

    def _layout_chip_width(self, un: Units, named: bool) -> float:
        pad, picture, name, caret = self._layout_chip_parts(un, named)
        gap = un.px(0.4)
        return 2 * pad + picture + (gap + name if name else 0.0) + gap + caret

    def layout_chip_named(self) -> bool:
        """The layout chip names the layout (a narrow window shows its picture and ⌄ only)."""
        chip = self._layout().get("layout")
        if chip is None:
            return False
        return chip.width() >= self._layout_chip_width(ui_units(self.width()), True) - 0.5

    def _right_buttons(self, extras: bool = True, library: bool = True) -> tuple[str, ...]:
        """The icon buttons from the right edge inwards: the window's and the picture's, the
        Picture panel's, the subtitles', the sound's (♫ and the speaker: one order in every
        mode, 2.8.12), the ⚙ quality menu (2.8, with `extras`), then Search and, on live TV,
        the Library (2.11.2), the guide and the previous channel; during a movie or an episode
        the way back to live TV (2.9.3) where the Library is. The second channel's stays (dim)
        while the grid shows: the multiview's own keeps its place. 2.11.2: a row with no room
        for its chips and texts, even with the icons closest, lays out again without the Library
        (`library` False), before the ⚙ or any text gives way; the channel bar's still reaches
        the Library."""
        grid = ("grid",) if self._grid_available and self._live else ()
        pip = ("pip",) if self._pip_available and self._live else ()
        if self._live:
            tv = ("search", *(("open_library",) if library else ()), "guide", "previous")
        else:
            tv = ("search", "live_tv")
        cast = ("cast",) if self._cast_available else ()
        quality = ("quality",) if self._quality and extras else ()
        sound = ("picture", "subtitles", "audio", "volume")
        return ("fullscreen", "mini", *pip, *grid, *cast, "external", *sound, *quality, *tv)

    def seek_rect(self) -> QRectF:
        return self._layout()["seek"]

    def button_rect(self, name: str) -> QRectF:
        """A control's rect (KeyError: not shown). On the audio dock a control of its "⋯"
        menu (MENU_CONTROLS) is "⋯"'s: its panel opens above it."""
        rects = self._layout()
        if self._audio and name not in rects and name in MENU_CONTROLS and "more" in rects:
            return rects["more"]
        return rects[name]

    def tick_marks(self) -> list[tuple[float, str, QRectF | None]]:
        """The bar's ticks, the programmes' starts or else the clock's round times (as
        `_tick_times`): (x, shown label, label box or None when dropped)."""
        seek = self._layout().get("seek")
        if seek is None or not self._timeshift:
            return []
        return self._tick_marks(ui_units(self.width()), seek)

    def blocks(self) -> list[tuple[QRectF, Span]]:
        """All with a guide: the strip's blocks as drawn, in time order, each with its
        programme (the guide's whole: a block is cut to what the bar spans); [] without the
        strip."""
        if not self._strip():
            return []
        return self._blocks(ui_units(self.width()), self.seek_rect())

    def watched_block(self) -> Optional[Span]:
        """The strip's block of the programme playing (outlined in the accent), else None."""
        return self._watched(self.blocks())

    def _blocks(self, un: Units, seek: QRectF) -> list[tuple[QRectF, Span]]:
        """The guide's programmes over the strip in time order (`_guide_extents`), 1 px apart,
        over its height but the band under them (QiTV's own buffer). A block across a kept
        buffer's break is one rect here, drawn as its pieces either side (`_paint_strip`)."""
        view = self._frame().view
        h = seek.height() - _BAND_PX - un.px(0.15)
        extents = self._guide_extents(self._bar(), seek.x(), seek.width(), view.start, view.end)
        return [
            (QRectF(left + 0.5, seek.top(), right - left - 1.0, h), span)
            for left, right, span in extents
        ]

    def _watched(self, blocks: list[tuple[QRectF, Span]]) -> Optional[Span]:
        """Of `blocks`, the programme playing (at the position: at the live edge too, where
        the knob sits on live a few seconds after it; a block just clicked, opened a few
        seconds short of its start, is it: `_programme_point`)."""
        if self._timeline is None:
            return None
        at = self._programme_point()
        return next((s for _r, s in blocks if s.start <= at < s.end), None)

    def _block_at(self, pos: QPointF) -> Optional[Span]:
        """The strip's block under `pos` (its band too, and the pixel between two blocks);
        None off the strip (the press area above it seeks to the point), in a kept buffer's
        break (the next part's start, as on the line), or without one."""
        seek = self.seek_rect()
        if not seek.top() <= pos.y() <= seek.bottom():
            return None
        if any(gap.left() <= pos.x() < gap.right() for gap in self._breaks(seek)):
            return None
        for rect, span in self.blocks():
            if rect.left() - 0.5 <= pos.x() <= rect.right() + 0.5:
                return span
        return None

    def _breaks(self, seek: QRectF) -> list[QRectF]:
        """Where nothing was kept between two parts (2.6): the bar's gaps, its height."""
        tl = self._timeline
        if tl is None or len(tl.parts) < 2:
            return []
        bar = self._bar()
        breaks: list[QRectF] = []
        for cut in bar.cuts:
            right = seek.x() + seek.width() * bar.frac(cut)
            left = right - seek.width() * bar.gap
            breaks.append(QRectF(left, seek.top(), right - left, seek.height()))
        return breaks

    def _bar_middle(self, un: Units, seek: QRectF) -> float:
        """Where the bubble over the knob and the ticks' labels hang from (`controls_top`
        too): the line's middle; over All's strip as though its top were a tick's, so they go
        above it, as far over the upright knob's top as over the round knob's."""
        if self._strip():
            return seek.top() + un.px(1.5) / 2
        return seek.center().y()

    @staticmethod
    def _tick_font(un: Units) -> QFont:
        return un.font(1.05)

    def _tick_times(self) -> list[tuple[float, str]]:
        """The bar's ticks in time order, (timeline second, label): the guide's programmes
        (`spans`) starting inside what it spans, named, else (the guide has none there) round
        times of the clock at `tick_step`'s step, "HH:MM" (each part's by its own time: 2.6),
        wherever the view is on the bar. Without spans, the `ticks` given (programme starts).
        All's strip names its programmes in its blocks: the clock's round times label it."""
        tl = self._timeline
        if tl is None:
            return []
        view = self._frame().view
        if view.end <= view.start:
            return []
        starts = [(s.start, s.title) for s in self._spans] if self._spans else self._ticks
        inside = sorted({(t, label) for t, label in starts if view.start < t < view.end})
        if inside and not self._strip():
            return inside
        step = tick_step(view.end - view.start)
        cuts = [cut for cut in junctions(tl.parts) if view.start < cut < view.end]
        ticks: list[tuple[float, str]] = []
        for start, end in zip([view.start, *cuts], [*cuts, view.end]):
            wall = self._wall_of(start)
            offset = wall.utcoffset()  # local round times, in the zone of the part's start
            local = wall.timestamp() + (offset.total_seconds() if offset else 0.0)
            for t in round_ticks(start, end, local, step):  # (past live too: the future's)
                ticks.append((t, fmt_clock(wall + timedelta(seconds=t - start))))
        return ticks

    def _tick_marks(self, un: Units, seek: QRectF) -> list[tuple[float, str, QRectF | None]]:
        """Ticks inside what the bar spans, in time order (`_tick_times`). Each label is elided
        to TICK_LABEL_MAX_U; a label that would overlap the previous one is dropped, but its
        tick stays."""
        tl = self._timeline
        span = tl.end - tl.start if tl is not None else 0.0
        if tl is None or span <= 0:
            return []
        bar = self._bar()
        fm = QFontMetricsF(self._tick_font(un))
        label_h = max(float(un.px(1.5)), fm.height())
        top = self._bar_middle(un, seek) - un.px(1.5) / 2 - un.px(0.3) - label_h
        gap = un.px(0.8)
        taken = -math.inf  # right edge of the last label drawn
        marks: list[tuple[float, str, QRectF | None]] = []
        for t, label in self._tick_times():
            x = seek.x() + seek.width() * bar.frac(t)
            text = fm.elidedText(label, Qt.ElideRight, un.px(TICK_LABEL_MAX_U))
            w = fm.horizontalAdvance(text)
            lx = min(max(x - w / 2, seek.x()), seek.right() - w)
            if not text or lx < taken + gap:
                marks.append((x, "", None))
                continue
            taken = lx + w
            marks.append((x, text, QRectF(lx, top, w + 1, label_h)))
        return marks

    # ---- the card over the bar ----------------------------------------------------------------

    def _card(self) -> Optional[_Card]:
        """The card over the time-shift bar now, as drawn (None: none): built once for what it
        depends on (`_card_key`), so a move or a tick asks the source once."""
        key = self._card_key()
        memo = self._card_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        what = self._card_what()
        card = None if what is None else self._card_layout(*what)
        self._card_memo = (key, card)
        return card

    def _card_key(self) -> tuple:
        """What the card depends on: the timeline and the guide, the controls' places, what the
        bar spans, the pointer, a press and a drag, the picture asked last and the pictures
        made, and the clock's second (its time of day)."""
        tl = self._timeline
        if not self._timeshift or self._audio or tl is None or not self.isVisible():
            return ()
        hover, at = self._hover_pos, self._pressed_at
        return (
            tl,
            self._spans,
            self._layout(),
            self._frame(),
            self._drag,
            None if hover is None else (hover.x(), hover.y()),
            None if at is None else (at.x(), at.y()),
            self._pressed_block,
            self._fetched,
            self._source,
            self._pictures_made,
            math.floor(self._now().timestamp()),
        )

    def _card_what(self) -> Optional[tuple[HoverCard, Optional[Span], float]]:
        """What the card says, the strip's block it names (None: a moment) and the x its pin
        points at. During a drag, the drag's point (a press on a block, still a click, names
        the block); else the pointer over the bar's press area (the knob as drawn too, where
        it passes over the chip), never the times row, the chip or the buttons. Over a block
        of All's strip it names the block, elsewhere the moment there (no further than live,
        as a click goes). On a time-shift bar shown only."""
        tl = self._timeline
        if not self._timeshift or self._audio or tl is None or not self.isVisible():
            return None
        rects = self._layout()
        seek = rects.get("seek")
        if seek is None or not self._seekable():
            return None
        if self._drag is not None:
            block, at = self._pressed_block, self._pressed_at
            if block is not None and at is not None:
                return self._block_card(block), block, self._on_bar(seek, at.x())
            x = seek.x() + seek.width() * self._shown_frac()
            return self._moment_card(self._shown_t()), None, x
        pos = self._hover_pos
        if pos is None:
            return None
        knob = self._on_knob(rects, pos)
        if not knob and (
            self._chip_at(rects, pos) is not None or not self._seek_hit(rects).contains(pos)
        ):
            return None
        block = None if knob else self._block_at(pos)
        if block is not None:
            return self._block_card(block), block, self._on_bar(seek, pos.x())
        view, bar = self._frame().view, self._bar()
        t = min(max(bar.t(self._frac_at(pos.x())), view.start), view.seek_end)
        return self._moment_card(t), None, seek.x() + seek.width() * bar.frac(t)

    @staticmethod
    def _on_bar(seek: QRectF, x: float) -> float:
        return min(max(x, seek.left()), seek.right())

    def _moment_card(self, t: float) -> HoverCard:
        """The card of timeline second `t`: its time, where it comes from, and its programme
        (any guide entry holding it, the earlier where two do, as the strip draws them)."""
        held = [s for s in self._spans if s.start <= t < s.end]
        span = min(held, key=lambda s: (s.start, s.end), default=None)
        return HoverCard(
            t,
            self._clock_text(self._moment(t), seconds=True),
            translate(self._where(t)),
            span.title if span is not None else "",
        )

    def _block_card(self, span: Span) -> HoverCard:
        """The card of a block of All's strip: its programme, its times ("17:30 – 18:40"), and
        that a click plays it from its start (from what the bar reaches of it, as a click
        does)."""
        start = max(span.start, self._frame().view.start)
        begins, ends = self._moment(span.start), self._moment(span.end)
        end = fmt_clock(ends) if ends.date() == begins.date() else self._clock_text(ends)
        return HoverCard(
            start,
            f"{self._clock_text(begins)} – {end}",
            translate(PLAY_FROM, time=self._clock_text(self._moment(start))),
            span.title,
        )

    def _where(self, t: float) -> str:
        """Where timeline second `t` comes from (untranslated): all of a provider's archive's
        bar is its archive; else QiTV's own buffer from where it starts, before it the
        channel's server (its window, a server part, a site's recording) or, on a bar that
        reaches into a provider's archive, that archive (one played through the session past
        the channel's own window: the window's from `server_start`, the archive before it)."""
        tl = self._timeline
        assert tl is not None
        if tl.archive:
            return FROM_ARCHIVE
        if t >= (tl.buffer_start if tl.buffer_start is not None else tl.start):
            return IN_BUFFER
        if tl.window_start is not None and not tl.archive_part:
            return FROM_SERVER
        if tl.server_start is not None and t >= tl.server_start:
            return FROM_SERVER  # (the channel's own window, before it the archive's part)
        return FROM_ARCHIVE

    def _moment(self, t: float) -> datetime:
        """The local time of day of timeline second `t` (by its part's time once there are
        parts, 2.6), past live too: a programme's end (`_wall` reads no further than now). Up
        to live it is the bubble's own reading of that second."""
        tl = self._timeline
        assert tl is not None
        if len(tl.parts) > 1:
            return self._wall_of(t)  # (`wall_at`: past live as well)
        now = self._wall(0.0).astimezone(timezone.utc)
        return (now + timedelta(seconds=t - tl.live_edge)).astimezone()

    @staticmethod
    def _card_fonts(un: Units) -> tuple[QFont, QFont]:
        """The card's bold text (the time, a block's name) and its other text."""
        return un.font(_CARD_BOLD_U, QFont.Weight.Bold), un.font(_CARD_TEXT_U)

    def _pin_bottom(self, un: Units, seek: QRectF) -> float:
        """Where the card's pin ends: just over the line (over All's strip, its top)."""
        if self._strip():
            return seek.top() - un.px(_CARD_OVER_STRIP_U)
        return seek.center().y() - un.px(0.55) / 2 - un.px(_CARD_OVER_LINE_U)  # (the line's)

    def _card_layout(self, card: HoverCard, span: Optional[Span], x: float) -> _Card:
        """The card over `x` on the bar (its box inside the bar's ends), its pin down to the bar,
        and its lines. A moment's: its picture when the source has one at hand, the time in
        bold and where it comes from after it (under it where both do not fit), then the
        programme. A block's: its name in bold, its times, then a click's way. With a picture
        the card is as wide as it; with none, as wide as its text, `_CARD_TEXT_MAX_U` at most
        (the programme's name is cut short past it). QiTV's own words (the time, where it comes
        from, a click's way) are never cut short: they widen the card as far as the bar (a long
        language, a small window's font floor), the picture with them up to `_CARD_TEXT_MAX_U`
        (16:9), centred past it."""
        un = ui_units(self.width())
        seek = self.seek_rect()
        pad, gap = float(un.px(_CARD_PAD_U)), float(un.px(_CARD_GAP_U))
        bold, plain = self._card_fonts(un)
        fb, fp = QFontMetricsF(bold), QFontMetricsF(plain)
        image = self._picture_at_hand(card.t) if span is None else None
        rows: list[list[tuple[str, bool, bool]]]  # each row's (text, bold, muted)
        if span is not None:
            rows = [[(card.title, True, False)], [(card.time, False, False)]]
            rows.append([(card.where, False, True)])
        else:
            rows = [[(card.time, True, False), (card.where, False, True)]]
            if card.title:
                rows.append([(card.title, False, False)])

        def row_width(row: list[tuple[str, bool, bool]]) -> float:
            texts = sum((fb if heavy else fp).horizontalAdvance(text) for text, heavy, _m in row)
            return texts + gap * (len(row) - 1)

        def widest() -> float:
            return max(row_width(row) for row in rows)

        room = max(1.0, seek.width() - 2 * pad)
        cap = min(float(un.px(_CARD_TEXT_MAX_U)), room)
        # QiTV's own words, each whole on its line (a block's name is the guide's)
        timed = fb if span is None else fp  # (a moment's time is bold, a block's times not)
        own = max(timed.horizontalAdvance(card.time), fp.horizontalAdvance(card.where))

        def fit() -> float:
            base = float(un.px(_CARD_PICTURE_U[0])) if image is not None else min(widest(), cap)
            return min(max(base, own), room)

        inner = fit()
        first = rows[0]
        if len(first) == 2 and row_width(first) > inner + 0.5:
            rows = [[first[0]], [first[1]], *rows[1:]]  # where it comes from under the time
            inner = fit()
        ratio = _CARD_PICTURE_U[1] / _CARD_PICTURE_U[0]
        pic_w = min(inner, cap) if image is not None else 0.0
        pic_h = float(round(pic_w * ratio))
        pic_gap = float(un.px(_CARD_PICTURE_GAP_U)) if image is not None else 0.0
        heights = [max((fb if heavy else fp).height() for _t, heavy, _m in row) for row in rows]
        w, h = inner + 2 * pad, 2 * pad + pic_h + pic_gap + sum(heights)
        pin_h = float(un.px(_CARD_PIN_U))
        pin = QRectF(x - _CARD_PIN_PX / 2, self._pin_bottom(un, seek) - pin_h, _CARD_PIN_PX, pin_h)
        left = min(max(x - w / 2, seek.x()), seek.right() - w)
        box = QRectF(left, pin.top() - un.px(_CARD_PIN_GAP_U) - h, w, h)
        pic_x = left + pad + (inner - pic_w) / 2  # (centred where the words widen the card)
        picture = QRectF(pic_x, box.top() + pad, pic_w, pic_h) if pic_h else QRectF()
        lines: list[tuple[str, bool, bool, QRectF]] = []
        y = box.top() + pad + pic_h + pic_gap
        right = left + pad + inner
        for row, row_h in zip(rows, heights):
            baseline = y + max((fb if heavy else fp).ascent() for _t, heavy, _m in row)
            lx = left + pad
            for text, heavy, muted in row:
                fm = fb if heavy else fp
                # (half a pixel over: a text exactly as wide as its room stays whole)
                shown = fm.elidedText(text, Qt.ElideRight, max(0.0, right - lx) + 0.5)
                advance = fm.horizontalAdvance(shown)
                if shown:  # (a pixel to spare: never clipped)
                    rect = QRectF(lx, baseline - fm.ascent(), advance + 1.0, fm.height())
                    lines.append((shown, heavy, muted, rect))
                lx += advance + gap
            y += row_h
        return _Card(card, span, box, pin, picture, image, tuple(lines))

    def _card_reach(self) -> QRect:
        """What the tallest card reaches (the widest picture and three lines), from its top down
        to the bar, the window's width: wherever the card is on the bar, the host's mask takes
        it in while a card shows, and over a picture in picture it keeps its clicks."""
        seek = self._layout().get("seek")
        if seek is None or self._audio:
            return QRect()
        un = ui_units(self.width())
        bold, plain = self._card_fonts(un)
        widest = un.px(_CARD_TEXT_MAX_U)
        tallest = (
            un.px(_CARD_PIN_U)
            + un.px(_CARD_PIN_GAP_U)
            + 2 * un.px(_CARD_PAD_U)
            + round(widest * _CARD_PICTURE_U[1] / _CARD_PICTURE_U[0])
            + un.px(_CARD_PICTURE_GAP_U)
            + QFontMetricsF(bold).height()
            + 2 * QFontMetricsF(plain).height()
        )
        foot = self._pin_bottom(un, seek)
        top = max(0, math.floor(foot - tallest) - 2)
        return QRect(0, top, self.width(), max(0, math.ceil(foot) + 2 - top))

    @staticmethod
    def _card_look(card: Optional[_Card]) -> Optional[tuple]:
        return card.look() if card is not None else None

    def _hover_to(self, pos: Optional[QPointF]) -> None:
        """The pointer moved to `pos` (None: away, or a press off the bar): the card follows,
        and the wait before its picture is asked for starts again."""
        self._hover_pos = QPointF(pos) if pos is not None else None
        self._fetched = None  # (a move: no longer resting)
        card = self._hover_changed()
        if card is not None and card.span is None and self._source is not None:
            self._rest.start()
        else:
            self._rest.stop()

    def _hover_changed(self) -> Optional[_Card]:
        """The card may have moved, changed or gone (the pointer, a press, the bar, a picture
        at hand): it is repainted with the bottom band, where it was and where it is, never
        the whole overlay (nothing is laid out again); the host's mask reaches over it while
        it shows. Once the pointer rested, a moment that moved under it (the bar slid, the
        scale changed) more than PICTURE_NEAR_S from the second asked last has its picture
        asked for too, for PICTURE_REST_S into the rest. Returns it."""
        card = self._card()
        if self.isVisible() and self._card_look(card) != self._card_seen:
            self._repaint_band(card)
        self._lift(card is not None)
        asked = self._fetched
        if asked is not None and self._drag is None and card is not None and card.span is None:
            t = card.card.t
            resting = self._rest_clock() - self._rest_since < PICTURE_REST_S
            if resting and abs(t - asked) > PICTURE_NEAR_S:
                self._fetch(t)
        return card

    def _picture_at_hand(self, t: float) -> Optional[QImage]:
        """The picture the source has at hand for second `t` (painting fetches none), else,
        resting on, the one asked for last while its second is within PICTURE_NEAR_S of `t`
        (a sliding bar's next segment is not asked for each time)."""
        source = self._source
        if source is None:
            return None
        image = source(t, False)
        asked = self._fetched
        if (image is None or image.isNull()) and asked is not None:
            if abs(t - asked) <= PICTURE_NEAR_S:
                image = source(asked, False)
        return None if image is None or image.isNull() else image

    def _lift(self, on: bool) -> None:
        """The host's mask takes in the card's reach (`mask_region`) while it shows: told as it
        comes and goes, never at a move."""
        if on == self._lifted:
            return
        self._lifted = on
        host = self.parentWidget()
        if self.isVisible() and host is not None and hasattr(host, "overlay_changed"):
            host.overlay_changed()

    def _rested(self) -> None:
        """The pointer rested on the bar: the source may make the picture of its second (once;
        resting on, a second the bar slides under it past PICTURE_NEAR_S, for PICTURE_REST_S;
        the next move waits again)."""
        what = self._card_what()
        if what is not None and what[1] is None:
            self._rest_since = self._rest_clock()
            self._fetch(what[0].t)

    def _fetch(self, t: float) -> None:
        """Ask the source to make the picture of second `t` (it keeps one per segment)."""
        if self._source is not None:
            self._fetched = t
            self._source(t, True)

    # ---- painting -----------------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        if self._audio:
            self._paint_dock(p, self._layout())
            p.end()
            return
        un = ui_units(self.width())
        self._paint_scrims(p)
        if event.rect().top() <= self._title_bottom() + 1:  # (a tick may repaint the band alone)
            self._paint_title(p, un)
        rects = self._layout()
        text = qcolor(PALETTE.text)
        self._card_drawn = QRectF()  # (the time-shift bar's card sets it)
        if "seek" not in rects:
            self._paint_live(p, un, rects, text)
        elif self._timeshift:
            self._paint_timeshift(p, un, rects, text)
        else:
            self._paint_vod(p, un, rects, text)
        for name in _ICON_BUTTONS:
            if name in rects:
                lit = (
                    (name == "pip" and self._pip_open)
                    or (name == "cast" and self._casting)
                    or name == self._held
                )
                color = qcolor(PALETTE.accent) if lit else text
                if name == "pip" and self._grid_shown:
                    color = qcolor(PALETTE.text, 0.35)  # the grid's tiles are the pictures
                draw_icon(p, self.icon(name), rects[name], color)
        chip = rects.get("layout")
        if chip is not None:
            self._paint_layout_chip(p, un, chip, text)
        chip = rects.get("restore")
        if chip is not None:
            fill_round(p, chip, qcolor(PALETTE.text, 0.14), chip.height() / 2)
            p.setFont(self._chip_font(un))
            p.setPen(text)
            p.drawText(chip, Qt.AlignCenter, translate(RESTORE_LABEL))
        p.end()

    def _paint_layout_chip(self, p: QPainter, un: Units, chip: QRectF, text: QColor) -> None:
        """The layout's picture, its name and ⌄, on a chip drawn as a button: outlined, lit
        while the layouts show (`hold("layout")`)."""
        lit = self._held == "layout"
        color = qcolor(PALETTE.accent) if lit else text
        radius = chip.height() / 2
        fill_round(
            p,
            chip,
            qcolor(PALETTE.accent, FOCUS_FILL_ALPHA) if lit else qcolor(PALETTE.text, 0.2),
            radius,
        )
        p.save()
        p.setPen(QPen(qcolor(PALETTE.accent) if lit else qcolor(PALETTE.text, 0.5), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(chip.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        p.restore()
        pad, picture, name, caret = self._layout_chip_parts(un, self.layout_chip_named())
        gap = un.px(0.4)
        x = chip.left() + pad
        cy = chip.center().y()
        icon = f"layout_{self._grid_cells}" if self._grid_cells in (2, 4, 6, 9) else "grid"
        draw_icon(p, icon, QRectF(x, cy - picture / 2, picture, picture), color)
        x += picture + gap
        if name:
            p.setFont(self._chip_font(un))
            p.setPen(color)
            p.drawText(
                QRectF(x, chip.top(), name + 1, chip.height()),
                Qt.AlignLeft | Qt.AlignVCenter,
                self._grid_layout,
            )
            x += name + gap
        draw_icon(p, "chevron_down", QRectF(x, cy - caret / 2, caret, caret), color)

    def _paint_dock(self, p: QPainter, rects: dict[str, QRectF]) -> None:
        """The audio dock, as the mockup draws it (its colours and sizes, in its px)."""
        k = self._dock_unit()
        band = QRectF(self._dock_band())
        # The shade: clear at the band's top, whole where the mockup's (40% down its box).
        box_top = rects["times"].top() - _DOCK_TOP * k
        whole = box_top + _DOCK_SHADE_AT * (self.height() - box_top)
        shade = QLinearGradient(0, band.top(), 0, max(band.top() + 1.0, whole))
        shade.setColorAt(0, qcolor(_DOCK_SHADE, 0.0))
        shade.setColorAt(1, qcolor(_DOCK_SHADE, _DOCK_SHADE_ALPHA))
        p.save()
        if not self._pip_rect.isEmpty():
            p.setClipRegion(QRegion(self.rect()).subtracted(QRegion(self._pip_rect)))
        p.fillRect(band, shade)
        p.restore()
        # The scrub: the time played, the line with its knob, the song's length.
        first, second = self.texts()
        p.setFont(self._times_font_dock())
        p.setPen(qcolor(_DOCK_TIMES))
        p.drawText(rects["times"], Qt.AlignVCenter | Qt.AlignLeft, first)
        p.drawText(rects["times"], Qt.AlignVCenter | Qt.AlignRight, second)
        seek = rects["seek"]
        line = _DOCK_LINE * k
        track = QRectF(seek.left(), seek.center().y() - line / 2, seek.width(), line)
        fill_round(p, track, qcolor(_DOCK_TRACK), line / 2)
        frac = self._shown_frac()
        if frac > 0:
            done = QRectF(track.left(), track.top(), track.width() * frac, line)
            fill_round(p, done, qcolor(PALETTE.accent), line / 2)
        knob = QPointF(track.left() + track.width() * frac, track.center().y())
        for diameter, color in (
            ((_DOCK_KNOB + 2 * _DOCK_HALO) * k, qcolor(PALETTE.accent, _DOCK_GLOW_ALPHA)),
            (_DOCK_KNOB * k, qcolor("#ffffff")),
        ):
            disc = QRectF(knob.x() - diameter / 2, knob.y() - diameter / 2, diameter, diameter)
            fill_round(p, disc, color, diameter / 2)
        # The middle five.
        for name in ("shuffle", "repeat"):
            on = self._shuffle if name == "shuffle" else self._repeat != "off"
            color = qcolor(PALETTE.accent) if on else qcolor(_DOCK_DIM)
            if not (self._has_list if name == "shuffle" else self._has_repeat):
                color = qcolor(_DOCK_DIM, _DOCK_INERT_ALPHA)
            draw_icon(p, self.icon(name), rects[name], color)
        draw_icon(p, "prev", rects["prev_track"], qcolor(_DOCK_TEXT))
        inert = qcolor(_DOCK_TEXT, _DOCK_INERT_ALPHA)
        draw_icon(p, "next", rects["next_track"], qcolor(_DOCK_TEXT) if self._has_next else inert)
        self._paint_dock_play(p, rects["play"], k)
        # The volume: the speaker (lit while the mixer shows, as a film's), then its level.
        held = self._held == "volume"
        color = qcolor(PALETTE.accent if held else _DOCK_TIMES)
        draw_icon(p, self.icon("volume"), rects["volume"], color)
        bar = rects["level"]
        level = QRectF(bar.left(), bar.center().y() - line / 2, bar.width(), line)
        fill_round(p, level, qcolor(_DOCK_TRACK), line / 2)
        muted = self._muted and not self._level_drag  # a drag shows the level it sets
        shown = 0.0 if muted else min(1.0, max(0.0, self._level / 100.0))
        if shown > 0:
            done = QRectF(level.left(), level.top(), level.width() * shown, line)
            fill_round(p, done, qcolor(_DOCK_LEVEL), line / 2)
        # ⋯: a pill as the screen's, lit while its menu or one of its panels shows.
        more = rects["more"]
        lit = self._held == "more" or self._held in MENU_CONTROLS
        self._paint_pill(p, more, lit)
        side = _DOCK_DIM_ICON * k
        dots = QRectF(more.center().x() - side / 2, more.center().y() - side / 2, side, side)
        draw_icon(p, "more", dots, qcolor(PALETTE.accent) if lit else qcolor(_DOCK_TEXT))

    @staticmethod
    def _paint_pill(p: QPainter, rect: QRectF, lit: bool) -> None:
        radius = rect.height() / 2
        fill_round(p, rect, qcolor(_PILL_ON_FILL if lit else _PILL_FILL), radius)
        if lit:  # the inset ring
            p.save()
            p.setPen(QPen(qcolor(_PILL_ON_RING), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius - 0.5, radius - 0.5)
            p.restore()

    def _paint_dock_play(self, p: QPainter, rect: QRectF, k: float) -> None:
        """Play: the accent circle over its glow (0 10px 30px), the glyph dark in it."""
        radius = rect.width() / 2
        reach = radius + _DOCK_SHADOW_BLUR * k
        centre = QPointF(rect.center().x(), rect.center().y() + _DOCK_SHADOW_Y * k)
        glow = QRadialGradient(centre, reach)
        # A disc blurred by σ = 15 px: its middle near .8 of the colour, its edge half, then out.
        for at, strength in ((0.0, 0.8), (radius / reach, 0.5), (0.75, 0.12), (1.0, 0.0)):
            glow.setColorAt(at, qcolor(PALETTE.accent, _DOCK_GLOW_ALPHA * strength))
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(centre, reach, reach)
        p.restore()
        fill_round(p, rect, qcolor(PALETTE.accent), radius)
        glyph = _DOCK_GLYPH * k
        nudge = glyph * 0.06 if self._paused else 0.0  # ▶ looks centred a little right
        box = QRectF(
            rect.center().x() - glyph / 2 + nudge, rect.center().y() - glyph / 2, glyph, glyph
        )
        draw_icon(p, "play" if self._paused else "pause", box, qcolor(_DOCK_PLAY_GLYPH))

    def _paint_record(self, p: QPainter, un: Units, row: _TitleRow) -> None:
        """The record button (red; dim without time-shift; lit while it records) and the REC
        chip."""
        if not row.record.isEmpty():
            side = un.px(1.9)  # as the star
            c = row.record.center()
            icon = QRectF(c.x() - side / 2, c.y() - side / 2, side, side)
            if self._rec_since is not None:
                halo = icon.adjusted(-un.px(0.4), -un.px(0.4), un.px(0.4), un.px(0.4))
                fill_round(p, halo, qcolor(PALETTE.live, 0.3), halo.width() / 2)
            color = qcolor(PALETTE.live) if self._timeshift else qcolor(PALETTE.text, 0.35)
            draw_icon(p, "record", icon, color)
        chip = row.rec
        if chip.isEmpty():
            return
        fill_round(p, chip, qcolor(PALETTE.panel), chip.height() / 2)
        d = un.px(0.8)
        x = chip.x() + un.px(1.0)
        fill_round(p, QRectF(x, chip.center().y() - d / 2, d, d), qcolor(PALETTE.live), d / 2)
        x += d + un.px(0.6)
        p.setFont(self._rec_font(un))
        p.setPen(qcolor(PALETTE.text))
        p.drawText(
            QRectF(x, chip.y(), chip.right() - x, chip.height()), Qt.AlignVCenter, self.rec_text()
        )

    def _paint_scrims(self, p: QPainter) -> None:
        p.save()
        if not self._pip_rect.isEmpty():
            p.setClipRegion(QRegion(self.rect()).subtracted(QRegion(self._pip_rect)))
        self._paint_scrim_bands(p)
        p.restore()

    def _paint_scrim_bands(self, p: QPainter) -> None:
        top_h = self.height() * TOP_FRACTION
        grad = QLinearGradient(0, 0, 0, top_h)
        if self._screen_controls.isEmpty():
            # Flat behind the title row (its logo ends near 5.7u, wider windows run lower in
            # the band), then fading out.
            flat = min(0.85, max(0.5, ui_units(self.width()).px(6.2) / top_h)) if top_h else 0.5
            for at, alpha in ((0.0, _TOP_SHADE), (flat, _TOP_SHADE), (1.0, 0.0)):
                grad.setColorAt(at, qcolor("#000000", alpha))
        else:  # over a radio channel's screen, which shades itself: gone above its top bar
            top_h = min(top_h, float(self._screen_controls.boundingRect().top()))
            grad.setFinalStop(0, top_h)
            for at, alpha in _SCREEN_TOP_SHADE:
                grad.setColorAt(at, qcolor("#000000", alpha))
        p.fillRect(QRectF(0, 0, self.width(), top_h), grad)
        bottom_h = self.height() * BOTTOM_FRACTION
        y = self.height() - bottom_h
        grad = QLinearGradient(0, self.height(), 0, y)
        grad.setColorAt(0, qcolor("#000000", 0.78))
        grad.setColorAt(1, qcolor("#000000", 0.0))
        p.fillRect(QRectF(0, y, self.width(), bottom_h), grad)

    def _paint_title(self, p: QPainter, un: Units) -> None:
        row = self._title_row()
        right = self.width() - un.px(3)
        p.setFont(un.font(1.8, QFont.Weight.DemiBold))
        p.setPen(qcolor(PALETTE.text))
        p.drawText(row.clock_rect, Qt.AlignVCenter | Qt.AlignRight, row.clock)
        p.setFont(un.font(1.8, QFont.Weight.Bold))
        badge = self.badge_rect()
        if not badge.isEmpty():
            draw_logo(p, badge, self._title, self._logo, un.px(0.5))
            p.setPen(qcolor(PALETTE.text))
        p.drawText(row.name_rect, Qt.AlignVCenter | Qt.AlignLeft, row.name)
        if not row.star.isEmpty():
            size = un.px(1.9)
            c = row.star.center()
            lit = qcolor(PALETTE.accent) if self._favorite else qcolor(PALETTE.text, 0.75)
            draw_icon(p, "star", QRectF(c.x() - size / 2, c.y() - size / 2, size, size), lit)
        self._paint_record(p, un, row)
        if self._subtitle:
            p.setFont(un.font(1.5))
            p.setPen(qcolor(PALETTE.text, 0.75))
            sx, y, row_h = row.subtitle_x, row.name_rect.y(), row.name_rect.height()
            sub = elided(p, self._subtitle, row.clock_rect.left() - un.px(2) - sx)
            p.drawText(QRectF(sx, y, right - sx, row_h), Qt.AlignVCenter | Qt.AlignLeft, sub)

    def _paint_track(
        self, p: QPainter, un: Units, seek: QRectF, track_alpha: float, future: float = 1.0
    ) -> QPointF:
        """Draw the line, played up to the shown position, and faint from `future` (a fraction
        of the bar: past live, not seekable); return where the knob goes."""
        frac = self._shown_frac()
        track = QRectF(seek.x(), seek.center().y() - un.px(0.55) / 2, seek.width(), un.px(0.55))
        if future >= 1.0:
            draw_progress(p, track, frac, track_alpha=track_alpha)
        else:
            split = track.x() + track.width() * future
            band = track.adjusted(-1, -1, 1, 1)
            p.save()
            p.setClipRect(QRectF(split, band.y(), band.right() - split, band.height()))
            fill_round(p, track, qcolor(PALETTE.text, _FUTURE_ALPHA), track.height() / 2)
            p.setClipRect(QRectF(band.x(), band.y(), split - band.x(), band.height()))
            draw_progress(p, track, frac, track_alpha=track_alpha)
            p.restore()
        return QPointF(seek.x() + seek.width() * frac, seek.center().y())

    @staticmethod
    def _knob_ring(un: Units) -> float:
        """The knob's diameter with its ring."""
        return un.px(1.7) + 2 * un.px(0.35)

    def _on_knob(self, rects: dict[str, QRectF], pos: QPointF) -> bool:
        """`pos` is on the knob as drawn (its ring too): a press there holds it, even where
        it passes over the scale chip."""
        centre = self._knob_centre(rects)
        return centre is not None and self._knob_near(centre, pos)

    def _knob_centre(self, rects: dict[str, QRectF]) -> Optional[QPointF]:
        """The knob's centre as drawn (None without the bar; the audio dock's is its own)."""
        seek = rects.get("seek")
        if seek is None or self._audio:
            return None
        return QPointF(seek.x() + seek.width() * self._shown_frac(), seek.center().y())

    def _knob_near(self, centre: QPointF, pos: QPointF) -> bool:
        """`pos` is within the knob's ring around `centre`; on All's strip within the upright
        knob, a few pixels to its sides (a narrow block beside it keeps its clicks)."""
        un = ui_units(self.width())
        if self._strip():
            reach = self.seek_rect().height() / 2 + un.px(_UPRIGHT_OVER_U)
            side = max(6.0, float(un.px(0.6)))
            return abs(pos.x() - centre.x()) <= side and abs(pos.y() - centre.y()) <= reach
        radius = self._knob_ring(un) / 2
        return math.hypot(pos.x() - centre.x(), pos.y() - centre.y()) <= radius

    def _paint_knob(self, p: QPainter, un: Units, kc: QPointF) -> None:
        knob_d = un.px(1.7)
        ring_d = self._knob_ring(un)
        fill_round(
            p,
            QRectF(kc.x() - ring_d / 2, kc.y() - ring_d / 2, ring_d, ring_d),
            qcolor(PALETTE.accent, 0.45),
            ring_d / 2,
        )
        fill_round(
            p,
            QRectF(kc.x() - knob_d / 2, kc.y() - knob_d / 2, knob_d, knob_d),
            qcolor("#ffffff"),
            knob_d / 2,
        )

    def _paint_times(self, p: QPainter, un: Units, rects: dict[str, QRectF]) -> None:
        """The texts under the bar, at its ends; with the scale chip between them each ends
        1u short of it, cut short where it would not. At the live edge the right one is the
        Stay live indicator, painted on its own, and the left one gives way to it (and to the
        chip) as `_left_fit` does: 1.5u short of the indicator, 1u of the chip."""
        first, second = self.texts()
        p.setFont(self._times_font(un))
        p.setPen(qcolor(PALETTE.text, 0.8))
        times = rects["times"]
        pill = self._scale_pill(rects)
        if self._reads_indicator():
            box = rects.get("indicator")
            end = times.right()
            if pill is not None:
                end = pill.left() - un.px(1.0)
            elif box is not None:
                end = box.left() - un.px(1.5)
            room = QRectF(times.left(), times.top(), max(0.0, end - times.left()), times.height())
            shown = self._left_fit(QFontMetricsF(p.font()), room.width())
            if shown:
                p.drawText(room, Qt.AlignVCenter | Qt.AlignLeft, shown)
            return
        if pill is None:
            p.drawText(times, Qt.AlignVCenter | Qt.AlignLeft, first)
            p.drawText(times, Qt.AlignVCenter | Qt.AlignRight, second)
            return
        fm = QFontMetricsF(p.font())
        gap = un.px(1.0)
        left = QRectF(times.left(), times.top(), pill.left() - gap - times.left(), times.height())
        right_x = pill.right() + gap
        right = QRectF(right_x, times.top(), times.right() - right_x, times.height())
        for box, text, align in ((left, first, Qt.AlignLeft), (right, second, Qt.AlignRight)):
            if box.width() > 0:
                shown = fm.elidedText(text, Qt.ElideRight, box.width())
                p.drawText(box, Qt.AlignVCenter | align, shown)

    def _paint_skips(
        self,
        p: QPainter,
        un: Units,
        rects: dict[str, QRectF],
        text: QColor,
        dim: tuple[str, ...] = (),
    ) -> None:
        """The step buttons; those in `dim` as the dock's inert buttons are."""
        inert = QColor(text)
        inert.setAlphaF(text.alphaF() * _DOCK_INERT_ALPHA)
        for name, icon, side in (
            ("start", "prev", un.px(2.4)),
            ("back15", "back15", un.px(3.0)),
            ("fwd10", "fwd10", un.px(3.0)),
            ("fwd60", "fwd60", un.px(3.0)),  # ⟳ with 60 in it (2.8.12; it drew Next's ⏭)
            ("next", "next", un.px(2.4)),
            ("stop", "stop", un.px(2.0)),
        ):
            if name not in rects:
                continue
            r = rects[name]
            draw_icon(
                p,
                icon,
                QRectF(r.center().x() - side / 2, r.center().y() - side / 2, side, side),
                inert if name in dim else text,
            )

    def _paint_speed(self, p: QPainter, un: Units, rects: dict[str, QRectF], text: QColor) -> None:
        if "speed" not in rects:
            return  # no room (see _speed_rects)
        steps = "slower" in rects
        chip = rects["slower"].united(rects["faster"]) if steps else rects["speed"]
        fill_round(p, chip, qcolor(PALETTE.text, 0.14), chip.height() / 2)
        p.setFont(self._chip_font(un))
        p.setPen(text)
        p.drawText(rects["speed"], Qt.AlignCenter, _speed_label(self._speed))
        if not steps:
            return
        dim = QColor(text)
        dim.setAlphaF(text.alphaF() * 0.35)  # nothing slower or faster to go to
        index = self._nearest_speed()
        p.setPen(text if index > 0 else dim)
        p.drawText(rects["slower"], Qt.AlignCenter, MINUS)
        p.setPen(text if index < len(SPEEDS) - 1 else dim)
        p.drawText(rects["faster"], Qt.AlignCenter, "+")

    def _paint_vod(self, p: QPainter, un: Units, rects: dict[str, QRectF], text: QColor) -> None:
        kc = self._paint_track(p, un, rects["seek"], 0.14)
        self._paint_knob(p, un, kc)
        self._paint_times(p, un, rects)
        self._paint_skips(p, un, rects, text)
        self._paint_play(p, rects["play"], qcolor(PALETTE.canvas))
        self._paint_speed(p, un, rects, text)
        chip = rects.get("library")
        if chip is not None:
            fill_round(p, chip, qcolor(PALETTE.text, 0.14), chip.height() / 2)
            p.setFont(self._chip_font(un))
            p.setPen(text)
            p.drawText(chip, Qt.AlignCenter, translate(LIBRARY_LABEL))

    def _paint_timeshift(
        self, p: QPainter, un: Units, rects: dict[str, QRectF], text: QColor
    ) -> None:
        tl = self._timeline
        assert tl is not None
        seek = rects["seek"]
        cy = seek.center().y()
        bar, view = self._bar(), self._frame().view
        future = bar.frac(view.seek_end) if view.end > view.seek_end else 1.0
        blocks = self._blocks(un, seek) if self._strip() else None
        card = self._card()
        if blocks is None:
            kc = self._paint_track(p, un, seek, 0.3, future)
            self._paint_archive(p, un, seek)
            self._paint_gaps(p, un, seek)
        else:
            kc = self._paint_strip(p, un, seek, blocks, card.span if card is not None else None)
        covered = [(r.left() - 0.5, r.right() + 0.5) for r, _span in blocks or []]
        p.setFont(self._tick_font(un))
        p.setPen(qcolor(PALETTE.text, 0.75))
        tick_h = un.px(1.5)
        for x, label, box in self._tick_marks(un, seek):
            if not any(a <= x <= b for a, b in covered):  # over a block its label alone
                p.fillRect(QRectF(x - 1, cy - tick_h / 2, 2, tick_h), qcolor("#ffffff", 0.55))
            if box is not None:
                p.drawText(box, Qt.AlignHCenter | Qt.AlignBottom, label)
        if view.end >= tl.end:  # live is on the bar: its end, or (the faint future) inside
            dot_d = un.px(1.1)
            x = min(seek.x() + seek.width() * bar.frac(tl.end), seek.right() - dot_d / 2)
            fill_round(
                p,
                QRectF(x - dot_d / 2, cy - dot_d / 2, dot_d, dot_d),
                qcolor(PALETTE.live),
                dot_d / 2,
            )
        self._paint_scales(p, un, rects, text)  # (under the knob, which may pass over it)
        if blocks is None:
            self._paint_knob(p, un, kc)
        else:
            self._paint_upright_knob(p, un, seek, kc)
        if card is None:  # the card over the bar says the moment: the bubble gives way to it
            self._paint_bubble(p, un, seek, kc)
        self._paint_times(p, un, rects)
        box = rects.get("indicator")
        if box is not None and self._reads_indicator():
            self._paint_indicator(p, un, box)
        edge = self._at_live_edge()  # nothing ahead of live, no chosen speed: dim
        self._paint_skips(p, un, rects, text, dim=("fwd10", "fwd60") if edge else ())
        dark = qcolor(PALETTE.canvas)
        self._paint_play(p, rects["play"], dark)
        p.save()
        if edge:
            p.setOpacity(_DOCK_INERT_ALPHA)
        self._paint_speed(p, un, rects, text)
        p.restore()
        self._paint_badge(p, un, rects)
        chip = rects.get("golive")
        if chip is not None:
            fill_round(p, chip, qcolor(PALETTE.accent), chip.height() / 2)
            d = un.px(0.7)
            fill_round(
                p, QRectF(chip.x() + un.px(1.0), chip.center().y() - d / 2, d, d), dark, d / 2
            )
            p.setFont(self._chip_font(un))
            p.setPen(dark)
            tx = chip.x() + un.px(1.0) + d + un.px(0.5)
            p.drawText(
                QRectF(tx, chip.y(), chip.right() - tx, chip.height()),
                Qt.AlignVCenter | Qt.AlignLeft,
                _go_live_label(),
            )
        if card is not None:
            self._paint_card(p, un, card)
            self._card_drawn = card.area()

    def _paint_card(self, p: QPainter, un: Units, card: _Card) -> None:
        """The card over the bar, as the approved mockup's: dark, rounded, a thin light ring;
        the picture at its top (rounded too), its lines (where it comes from and a block's
        click lighter), and the pin down to the bar."""
        p.save()
        radius = float(un.px(_CARD_RADIUS_U))
        p.setPen(QPen(qcolor(_CARD_RING), 1.0))
        p.setBrush(qcolor(_CARD_FILL))
        p.drawRoundedRect(card.box.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        if card.image is not None and not card.picture.isEmpty():
            p.save()
            corner = float(un.px(_CARD_PICTURE_RADIUS_U))
            clip = QPainterPath()
            clip.addRoundedRect(card.picture, corner, corner)
            p.setClipPath(clip, Qt.IntersectClip)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(card.picture, card.image, _crop(card.image, card.picture))
            p.restore()
        bold, plain = self._card_fonts(un)
        for text, heavy, muted, box in card.lines:
            p.setFont(bold if heavy else plain)
            p.setPen(qcolor(PALETTE.text, _CARD_MUTED if muted else 1.0))
            p.drawText(box, Qt.AlignLeft | Qt.AlignTop, text)
        p.restore()
        fill_round(p, card.pin, qcolor("#ffffff", 0.85), card.pin.width() / 2)

    def _paint_scales(self, p: QPainter, un: Units, rects: dict[str, QRectF], text: QColor) -> None:
        """The scale chip, as the mockup's: a pill with a thin light ring, a segment per scale
        offered, the shown one filled with the accent, its name dark and bold."""
        segments = [(s, rects[_SCALE + s.value]) for s in Scale if _SCALE + s.value in rects]
        if not segments:
            return
        pill = segments[0][1].united(segments[-1][1])
        radius = pill.height() / 2
        shown = self.scale()
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(pill, radius, radius)
        p.setClipPath(clip)
        for scale, rect in segments:
            on = scale is shown
            if on:
                p.fillRect(rect, qcolor(PALETTE.accent))
            p.setFont(self._scale_font(un, on))
            p.setPen(qcolor(PALETTE.canvas) if on else text)
            p.drawText(rect, Qt.AlignCenter, _scale_label(scale))
        p.restore()
        p.save()
        p.setPen(QPen(qcolor(PALETTE.text, 0.28), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(pill.adjusted(0.5, 0.5, -0.5, -0.5), radius - 0.5, radius - 0.5)
        p.restore()

    def archive_fraction(self) -> float:
        """How much of the bar, from its left, is the provider's archive (0: none)."""
        tl = self._timeline
        if tl is None or not self._timeshift or tl.end <= tl.start:
            return 0.0
        if tl.archive:
            return 1.0
        if tl.buffer_start is None:
            return 0.0
        return self._bar().frac(tl.buffer_start)

    def _paint_archive(self, p: QPainter, un: Units, seek: QRectF) -> None:
        """The archive's part of the line, dashed (QiTV's own buffer is a solid line)."""
        fraction = self.archive_fraction()
        if fraction <= 0.0:
            return
        h = un.px(0.55)
        part = QRectF(seek.x(), seek.center().y() - h / 2 - 1, seek.width() * fraction, h + 2)
        step, gap = max(4.0, un.px(1.0)), max(1.5, un.px(0.35))
        p.save()
        p.setClipRect(part, Qt.ClipOperation.IntersectClip)  # (All's strip: the line's gaps)
        x = part.left() + step - gap
        while x < part.right():
            p.fillRect(QRectF(x, part.top(), gap, part.height()), qcolor(PALETTE.canvas, 0.9))
            x += step
        p.restore()
        tl = self._timeline
        if tl is not None and tl.window_end is not None and not tl.archive:
            # 2.15: past where a site's recording reaches yet, the line breaks: not there yet
            left = seek.x() + seek.width() * self._bar().frac(tl.window_end)
            if part.right() > left:
                p.fillRect(
                    QRectF(left, part.top(), part.right() - left, part.height()),
                    qcolor(PALETTE.canvas),
                )

    def _paint_gaps(self, p: QPainter, un: Units, seek: QRectF) -> None:
        """Where nothing was kept between two parts (2.6): the line breaks, a short upright
        stroke closing each side."""
        tl = self._timeline
        if tl is None or len(tl.parts) < 2:
            return
        bar = self._bar()
        h = un.px(0.55)
        cy = seek.center().y()
        cap = un.px(1.1)
        for cut in bar.cuts:
            right = seek.x() + seek.width() * bar.frac(cut)
            left = right - seek.width() * bar.gap
            p.fillRect(QRectF(left, cy - h / 2 - 1, right - left, h + 2), qcolor(PALETTE.canvas))
            for x in (left, right - 1):
                p.fillRect(QRectF(x, cy - cap / 2, 1.0, cap), qcolor("#ffffff", 0.55))

    def _paint_strip(
        self,
        p: QPainter,
        un: Units,
        seek: QRectF,
        blocks: list[tuple[QRectF, Span]],
        hovered: Optional[Span] = None,
    ) -> QPointF:
        """All with a guide, as the approved mockup's Day frame: the guide's programmes as
        blocks (faint white, the one the card names lighter; the one playing in the accent,
        outlined), each named inside where it is `_BLOCK_NAME_U` wide and as tall as its name;
        the plain line where the guide has none (played in the accent, the archive's part
        dashed, as ever); QiTV's own buffer a band under the blocks, from where it starts (none
        while the archive plays); where nothing was kept between two parts (2.6) the strip
        breaks, a stroke closing each side. Returns where the knob goes. A block across a break
        is drawn as its pieces either side, named in the wider one."""
        breaks = self._breaks(seek)
        keep = QPainterPath()
        keep.addRect(seek.adjusted(-2, -2, 2, 2))
        cut = QPainterPath()
        for gap in breaks:
            cut.addRect(gap.adjusted(0, -2, 0, 2))
        keep = keep.subtracted(cut)
        covered = QPainterPath()
        for rect, _span in blocks:
            covered.addRect(
                QRectF(rect.left() - 0.5, seek.top() - 2, rect.width() + 1, seek.height() + 4)
            )
        p.save()
        p.setClipPath(keep.subtracted(covered))
        kc = self._paint_track(p, un, seek, 0.3)
        self._paint_archive(p, un, seek)
        p.setClipPath(keep)
        radius = float(un.px(_BLOCK_RADIUS_U))
        watched = self._watched(blocks)
        font = self._tick_font(un)
        fm = QFontMetricsF(font)
        p.setFont(font)
        pad = un.px(0.4)
        for rect, span in blocks:
            on = span is watched
            light = _HOVERED_BLOCK if span == hovered else 0.16
            pieces = _pieces(rect, breaks)  # either side of a kept buffer's break
            for piece in pieces:
                fill_round(
                    p,
                    piece,
                    qcolor(PALETTE.accent, 0.38) if on else qcolor("#ffffff", light),
                    radius,
                )
                if on:  # its outline inside it
                    inner = max(0.0, radius - 1.0)
                    p.setPen(QPen(qcolor(PALETTE.accent), 2.0))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(piece.adjusted(1, 1, -1, -1), inner, inner)
            widest = max(pieces, key=lambda r: r.width(), default=None)
            if widest is None or widest.width() < un.px(_BLOCK_NAME_U):
                continue
            if fm.height() > widest.height():
                continue
            room = widest.adjusted(pad, 0, -pad, 0)
            name = fm.elidedText(span.title, Qt.ElideRight, room.width())
            if name:
                p.setPen(qcolor(PALETTE.text, 0.92))
                p.drawText(room, Qt.AlignVCenter | Qt.AlignLeft, name)
        band_x = seek.x() + seek.width() * self.archive_fraction()
        if band_x < seek.right():
            band = QRectF(band_x, seek.bottom() - _BAND_PX, seek.right() - band_x, _BAND_PX)
            fill_round(p, band, qcolor("#ffffff", 0.9), _BAND_PX / 2)
        p.restore()
        for gap in breaks:
            for x in (gap.left(), gap.right() - 1):
                p.fillRect(QRectF(x, seek.top(), 1.0, seek.height()), qcolor("#ffffff", 0.55))
        return kc

    def _paint_upright_knob(self, p: QPainter, un: Units, seek: QRectF, kc: QPointF) -> None:
        """All's strip: the knob an upright bar over it and past it, ringed in the accent."""
        over = un.px(_UPRIGHT_OVER_U)
        w = _UPRIGHT_KNOB_PX
        knob = QRectF(kc.x() - w / 2, seek.top() - over, w, seek.height() + 2 * over)
        fill_round(p, knob.adjusted(-2, -2, 2, 2), qcolor(PALETTE.accent, 0.6), w / 2 + 2)
        fill_round(p, knob, qcolor("#ffffff"), w / 2)

    def bubble_text(self) -> str:
        """The moment the knob shows ("14:32:05"; another day's with the day: "Sat 14:32:05")."""
        return self._clock_text(self._wall(self._shown_lag()), seconds=True)

    def _clock_text(self, moment: datetime, seconds: bool = False) -> str:
        """A moment as the bubble names it, "14:32" (`seconds`: "14:32:05"), another day's
        with the day: "Sat 14:32"."""
        label = moment.strftime("%H:%M:%S" if seconds else "%H:%M")
        if moment.date() != self._wall(0.0).date():
            day = QDate(moment.year, moment.month, moment.day).dayOfWeek()
            name = i18n.app_locale().dayName(day, QLocale.FormatType.ShortFormat)
            label = f"{name} {label}"
        return label

    def _paint_bubble(self, p: QPainter, un: Units, seek: QRectF, kc: QPointF) -> None:
        """Wall-clock time of the shown position, above the knob."""
        label = self.bubble_text()
        p.setFont(un.font(1.05, QFont.Weight.Bold))
        w = p.fontMetrics().horizontalAdvance(label) + 2 * un.px(0.6)
        h = max(float(un.px(2.1)), p.fontMetrics().height())
        x = min(max(kc.x() - w / 2, seek.x()), seek.right() - w)
        bubble = QRectF(x, self._bar_middle(un, seek) - un.px(2.7) - h, w, h)
        p.save()
        p.setPen(QPen(qcolor(PALETTE.accent, 0.8), max(1.0, un.u * 0.1)))
        p.setBrush(qcolor(PALETTE.canvas, 0.92))
        p.drawRoundedRect(bubble, un.px(0.35), un.px(0.35))
        p.restore()
        p.setPen(qcolor(PALETTE.text))
        p.drawText(bubble, Qt.AlignCenter, label)

    def _paint_play(self, p: QPainter, rect: QRectF, dark: QColor) -> None:
        fill_round(p, rect, qcolor(PALETTE.text), rect.width() / 2)
        inner = rect.width() * 0.5
        draw_icon(
            p,
            "play" if self._paused else "pause",
            QRectF(
                rect.center().x() - inner / 2 + (rect.width() * 0.03 if self._paused else 0),
                rect.center().y() - inner / 2,
                inner,
                inner,
            ),
            dark,
        )

    def _paint_live(self, p: QPainter, un: Units, rects: dict[str, QRectF], text: QColor) -> None:
        self._paint_play(p, rects["play"], qcolor(PALETTE.canvas))
        self._paint_skips(p, un, rects, text)  # ◀15 before a time-shifted channel's first state
        self._paint_badge(p, un, rects)

    def _paint_badge(self, p: QPainter, un: Units, rects: dict[str, QRectF]) -> None:
        """The red LIVE badge (it only says: not a button)."""
        pill = rects.get("live")
        if pill is None:
            return  # a channel that failed to open: nothing is live
        fill_round(p, pill, qcolor(PALETTE.live), pill.height() / 2)
        p.setFont(self._live_font(un))
        p.setPen(qcolor("#ffffff"))
        p.drawText(pill, Qt.AlignCenter, _live_label())

    def _paint_indicator(self, p: QPainter, un: Units, box: QRectF) -> None:
        """The Stay live indicator as the times row's right text, in its look: its name, a dot
        (green only at 1x: amber while stay-live steers the rate either way, the source stalls
        or the captions wait), then its text, cut short to the room laid out."""
        head, tail = self._fitted  # as laid out
        p.setPen(qcolor(PALETTE.text, 0.8))
        x = box.x()
        if head:
            p.setFont(self._indicator_head_font(un))
            p.drawText(QRectF(x, box.y(), box.right() - x, box.height()), Qt.AlignVCenter, head)
            x += QFontMetricsF(p.font()).horizontalAdvance(head) + un.px(0.6)
        d = un.px(0.8)
        dot = qcolor(
            PALETTE.warn
            if self._catching_up or self._stalled or self._captions_wait
            else PALETTE.ok
        )
        fill_round(p, QRectF(x, box.center().y() - d / 2, d, d), dot, d / 2)
        x += d + un.px(0.6)
        p.setFont(self._indicator_font(un))
        fm = QFontMetricsF(p.font())  # as the layout measured it: whole pixels cut the tail
        tail = fm.elidedText(tail, Qt.ElideRight, max(0.0, box.right() - x + 0.5))
        p.drawText(QRectF(x, box.y(), box.right() - x + 1, box.height()), Qt.AlignVCenter, tail)

    # ---- input --------------------------------------------------------------------------------

    def _frac_at(self, x: float) -> float:
        seek = self.seek_rect()
        return min(1.0, max(0.0, (x - seek.x()) / max(1.0, seek.width())))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() in NAV_BUTTONS:
            event.ignore()  # Back/Forward go on to the host: the shell's drawer layers
            return
        event.accept()  # the overlay host behind would open the drawer
        self.poke()
        if event.button() != Qt.LeftButton:
            return
        pos = event.position()
        rects = self._layout()
        if self._audio and self._hits(rects)["level"].contains(pos):
            self._level_drag = True  # the volume's bar: this level, and on with a drag
            self._set_level_at(pos.x(), always=True)
            return
        seek = rects.get("seek")
        if seek is not None and self._seekable():
            knob = self._knob_centre(rects) if self._on_knob(rects, pos) else None
            if knob is not None or (
                self._chip_at(rects, pos) is None and self._seek_hit(rects).contains(pos)
            ):
                self._pressed_knob = knob
                self._pressed_at = QPointF(pos)
                # All's strip: a block pressed and let go there plays from its start
                self._pressed_block = self._block_at(pos) if knob is None else None
                self._drag = self._frac_at(pos.x())
                self._idle.stop()
                self.update()
                self._hover_to(pos)  # the card at the drag's point
                return
        self._hover_to(None)  # a press elsewhere: no card until the pointer moves again
        self._click(rects, pos)

    def _seek_hit(self, rects: dict[str, QRectF]) -> QRectF:
        """Where a press takes the bar: its box and as much again above and below. Under the
        time-shift bar the texts (the times, the Stay live indicator, the scale chip) only say,
        so a stray press there goes nowhere: its area ends at the bar's box (the knob as drawn
        takes its own, `_on_knob`). The audio dock's never reaches down into the buttons' hit
        areas (a small window brings them close)."""
        seek = rects["seek"]
        hit = seek.adjusted(0, -seek.height(), 0, seek.height())
        if self._timeshift and not self._audio:
            hit.setBottom(seek.bottom())
        elif self._audio:
            tops = [r.top() for n, r in self._hits(rects).items() if n not in ("seek", "times")]
            hit.setBottom(min([hit.bottom(), *tops]))
        return hit

    def _set_level_at(self, x: float, always: bool) -> None:
        """The volume's bar pressed or dragged at `x`: that level (0-100) shows and is asked
        for (`always`: even when it is the level already, as a press)."""
        bar = self._layout()["level"]
        level = round(100 * min(1.0, max(0.0, (x - bar.left()) / max(1.0, bar.width()))))
        if level == self._level and not always:
            return
        self._level = level
        self.update()
        self.volumeSetRequested.emit(level)

    def _end_level_drag(self) -> None:
        if self._level_drag:
            self._level_drag = False
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """The second press of a quick double-click: a step again, or a button that opens or closes
        something pressed again, else nothing more."""
        if event.button() == Qt.LeftButton and self._control_at(event.position()) not in (
            *_REPEATS,
            *_AGAIN,
            "seek",
            "level",
        ):
            event.accept()  # never the video's fullscreen toggle either
            self.poke()
            return
        self.mousePressEvent(event)  # as Qt's own: one more press

    def control_at(self, pos: QPointF) -> str | None:
        """The control under `pos` (this widget's coordinates), as `_control_at`: a press there
        acts (an open Sound or Subtitles panel lets it through)."""
        return self._control_at(pos)

    def _control_at(self, pos: QPointF) -> str | None:
        """The control under `pos`: a title row's, a button's, or None (the bar by its hit area)."""
        for name, rect in self.title_rects().items():
            if rect.contains(pos):
                return name
        layout = self._layout()
        if self._on_knob(layout, pos):
            return "seek"  # the knob, over the chip too
        chip = self._chip_at(layout, pos)
        if chip is not None:
            return chip
        for name, rect in self._hits(layout).items():
            if name == "seek":
                rect = self._seek_hit(layout)
            if name not in _LABELS and rect.contains(pos):
                return name
        return None

    def _hits(self, rects: dict[str, QRectF]) -> dict[str, QRectF]:
        """Where the controls take clicks (2.8.12): each icon button grows towards a _HIT_PX
        square, sideways no further than half the gap to its neighbours in the row (the
        window's edge for the last), and at least _HIT_FLOOR_PX tall; the rest as laid out.
        Only the hit area grows: the icons are drawn as before."""
        hits = dict(rects)
        row = [(n, r) for n, r in rects.items() if n not in ("seek", "times")]
        for name in (*_ICON_BUTTONS, *_DOCK_BUTTONS):
            rect = rects.get(name)
            if rect is None:
                continue
            beside = [
                r
                for n, r in row
                if n != name and r.bottom() > rect.top() and r.top() < rect.bottom()
            ]
            lefts = [rect.left() - r.right() for r in beside if r.right() <= rect.left()]
            rights = [r.left() - rect.right() for r in beside if r.left() >= rect.right()]
            want = max(0.0, (_HIT_PX - rect.width()) / 2)
            left = min([want, *(gap / 2 for gap in lefts)]) if lefts else min(want, rect.left())
            room = self.width() - rect.right()
            right = min([want, *(gap / 2 for gap in rights)]) if rights else min(want, room)
            tall = max(_HIT_FLOOR_PX, min(_HIT_PX, rect.height() * 2))
            grow = max(0.0, (tall - rect.height()) / 2)
            hits[name] = rect.adjusted(-max(0.0, left), -grow, max(0.0, right), grow)
        return hits

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        self._pointer = QPointF(pos)
        moved = pos != self._last_move
        if moved:  # ignore synthetic moves from layout changes
            self._last_move = pos
            self._poke_past_jitter(pos)
            self._point_at(pos)
        if self._level_drag:
            if not event.buttons() & Qt.LeftButton:
                self._end_level_drag()  # its release went elsewhere
                return
            self._set_level_at(pos.x(), always=False)
        if self._drag is not None:
            if not event.buttons() & Qt.LeftButton:
                self._end_drag()  # its release went elsewhere (a focus switch, a lost grab)
            else:
                if self._pressed_block is not None and not self._near_press(pos):
                    self._pressed_block = None  # a drag from a block: to the point
                self._drag = self._frac_at(event.position().x())
                self.update()
        if moved:
            self._hover_to(pos)  # the card follows the pointer (a drag's point)

    def _near_press(self, pos: QPointF) -> bool:
        """`pos` is within `_CLICK_SLOP_U` of where the bar was pressed (a click, not a drag)."""
        at = self._pressed_at
        if at is None:
            return False
        slop = ui_units(self.width()).px(_CLICK_SLOP_U)
        return math.hypot(pos.x() - at.x(), pos.y() - at.y()) <= slop

    def _point_at(self, pos: QPointF) -> None:
        """A pointing hand over the title row's controls: they are not drawn as buttons."""
        hand = any(rect.contains(pos) for rect in self.title_rects().values())
        if hand != self._hand:
            self._hand = hand
            if hand:
                self.setCursor(Qt.PointingHandCursor)
            else:
                self.unsetCursor()

    def leaveEvent(self, event: QEvent) -> None:
        self._pointer = None  # it left (onto the picture, the PiP, another window)
        self._hover_to(None)  # the card goes
        super().leaveEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        # The card goes with it (shown again, it comes back at the pointer's next move).
        self._hover_pos = None
        self._rest.stop()
        self._fetched = None
        self._lifted = False
        self._card_seen = None
        # Hidden mid-drag (the host hides with a minimized window): no release will come.
        self._end_drag()
        self._end_level_drag()
        self._look = None  # (shown again, it is painted whole)
        super().hideEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._band_stale:  # what changed while it was hidden: the band, the PiP's mask
            self._controls_changed()
        if self._hover_pos is not None:  # shown under the pointer resting on the bar
            self._hover_changed()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.FontChange:  # (the application's font: measured anew)
            self._layout_cache = self._title_cache = None
        super().changeEvent(event)

    def _end_drag(self) -> None:
        """Drop a drag whose release was lost, without seeking; the idle fade runs again."""
        if self._drag is None:
            return
        self._drag = None
        self._pressed_knob = self._pressed_at = self._pressed_block = None
        self.update()
        self._fade_later()
        self._controls_changed()
        self._hover_changed()  # the card under the pointer again, if it is over the bar

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._level_drag:
            self._set_level_at(event.position().x(), always=False)
            self._end_level_drag()
            return
        if event.button() == Qt.LeftButton and self._drag is not None:
            pos = event.position()
            self._drag = self._frac_at(pos.x())
            timeshift = self._timeshift
            target_t = self._shown_t() if timeshift else 0.0
            target_ms = 0 if timeshift else self._shown_ms()
            block, self._pressed_block = self._pressed_block, None
            clicked = timeshift and block is not None and self._near_press(pos)
            if clicked:
                # A click on a block of All's strip: that programme from its start (from what
                # the bar reaches of it), as ⏮ for the one on now.
                assert block is not None
                target_t = max(block.start, self._frame().view.start)
            knob, self._pressed_knob = self._pressed_knob, None
            self._pressed_at = None
            tl = self._timeline
            # At the live edge nothing is ahead and the knob is on live: a press let go at or
            # after what plays, or on the knob it took, goes nowhere (the stream is not opened
            # again); a drag back seeks.
            inert = (
                timeshift
                and self._at_live_edge()
                and tl is not None
                and (target_t >= tl.position or (knob is not None and self._knob_near(knob, pos)))
            )
            self._drag = None
            self.update()
            self._fade_later()
            self._controls_changed()  # the bar may go with the drag
            self._hover_to(pos)  # the card under the pointer, where it was let go
            if inert:
                return
            if timeshift:
                # (told before the seek: its new state comes at once)
                self.note_seek_target(target_t if clicked else None)
                self.seekToRequested.emit(target_t)
            else:
                self.seekRequested.emit(target_ms)

    def _click(self, rects: dict[str, QRectF], pos: QPointF) -> None:
        """A press at `pos` on a control (by its hit area, `_hits`); `rects` as laid out (a
        menu opens from the button as drawn)."""
        title_signals = {
            "title": self.infoRequested,
            "favorite": self.favoriteRequested,
            "record": self.recordRequested,
        }
        for name, rect in self.title_rects().items():
            if rect.contains(pos):
                title_signals[name].emit()
                return
        chip = self._chip_at(rects, pos)
        if chip is not None:  # (above the line the bar's press area reaches over its top)
            scale = Scale(chip[len(_SCALE) :])
            if scale in self._offered():  # (as laid out: offered)
                self._scale.choose(scale)
                self.update()
                self._controls_changed()  # (All's strip is taller than the line)
            return
        for name, hit in self._hits(rects).items():
            if not hit.contains(pos):
                continue
            rect = rects[name]
            if name in _INERT_AT_EDGE and self._at_live_edge():
                return  # dim: nothing is ahead of live, and stay-live chooses no speed
            if name == "play":
                self.playPauseRequested.emit()
            elif name == "stop":
                self.stopRequested.emit()
            elif name == "back15":
                self.seekRelativeRequested.emit(-15_000)
            elif name == "fwd10":
                self.seekRelativeRequested.emit(10_000)
            elif name == "fwd60":
                self.seekRelativeRequested.emit(60_000)
            elif name == "start":
                self.programmeStartRequested.emit()
            elif name == "golive":
                self.goLiveRequested.emit()
            elif name == "next":
                self.nextRequested.emit()
            elif name in ("slower", "faster"):
                self.step_speed(1 if name == "faster" else -1, "the chip's " + name)
            elif name == "speed":
                if self._speed != 1.0:
                    self._choose_speed(1.0, "the chip's 1x")
            elif name == "fullscreen":
                self.fullscreenRequested.emit()
            elif name == "audio":
                self.audioRequested.emit()
            elif name == "volume":
                self.volumeRequested.emit()
            elif name == "subtitles":
                self.subtitleRequested.emit()
            elif name == "picture":
                self.pictureRequested.emit()
            elif name == "pip":
                if not self._grid_shown:  # dim over the grid: its tooltip says why
                    self.pipRequested.emit()
            elif name == "grid":
                self.gridRequested.emit()
            elif name == "layout":
                self.layoutRequested.emit()
            elif name == "restore":
                self.restoreRequested.emit()
            elif name == "mini":
                self.miniPlayerRequested.emit()
            elif name == "external":
                self.externalRequested.emit(self.mapToGlobal(rect.topLeft().toPoint()))
            elif name == "cast":
                self.castRequested.emit(self.mapToGlobal(rect.topLeft().toPoint()))
            elif name == "search":
                self.searchRequested.emit()
            elif name == "quality":
                self.qualityRequested.emit()
            elif name == "guide":
                self.guideRequested.emit()
            elif name == "previous":
                self.previousRequested.emit()
            elif name == "library":
                self.libraryRequested.emit()
            elif name == "live_tv":
                self.liveTvRequested.emit()
            elif name == "open_library":
                self.openLibraryRequested.emit()
            elif name == "prev_track":
                self.prevTrackRequested.emit()
            elif name == "next_track":
                if self._has_next:  # dim when nothing follows (no list, no next episode)
                    self.nextTrackRequested.emit()
            elif name == "shuffle":
                if self._has_list:
                    self.shuffleRequested.emit()
            elif name == "repeat":
                if self._has_repeat:  # dim on a mixed playlist's entry
                    self.repeatRequested.emit()
            elif name == "more":
                self.moreRequested.emit(self.mapToGlobal(rect.topLeft().toPoint()))
            return

    def speed_steps(self) -> bool:
        """What plays has a chosen speed: the bar's row, whose speed chip has its − and +
        where they fit (a film, a channel behind live); not the live edge (its chip is dim),
        live TV without time-shift or the audio dock. Whatever the width: in a row too small
        for − and + (the mini player's) [ and ] still step it, and the chip reads it where it
        shows."""
        return not self._audio and self._shows_bar() and not self._at_live_edge()

    def step_speed(self, step: int, control: str = "") -> bool:
        """The speed chip's − (`step` -1) or + (1), clicked or [ and ] pressed: the next of
        SPEEDS, nothing past either end; `control` names what asked (logged). False, and
        nothing changes, without a chosen speed (`speed_steps`)."""
        if not self.speed_steps():
            return False
        index = self._nearest_speed() + (1 if step > 0 else -1)
        if 0 <= index < len(SPEEDS):
            self._choose_speed(SPEEDS[index], control)
        return True

    def _choose_speed(self, rate: float, control: str) -> None:
        self._speed = rate
        self.update()
        self.speedRequested.emit(rate, control)

    def _nearest_speed(self) -> int:
        return min(range(len(SPEEDS)), key=lambda i: abs(SPEEDS[i] - self._speed))

    def scale(self) -> Scale:
        """What the time-shift bar spans now (All without one: a film's bar, live TV's)."""
        if not self._timeshift or self._timeline is None:
            return Scale.ALL
        return self._frame().scale

    def scales(self) -> tuple[Scale, ...]:
        """The scales its chip offers, in its order; () while no chip shows (the timeline
        offers one, the mini window or a bar under 560 px, or no bar shows)."""
        rects = self._layout()
        return tuple(s for s in self._offered() if _SCALE + s.value in rects)

    def step_scale(self) -> bool:
        """Z: the chip's next scale (after the last, the first again), as a click on it. False,
        and nothing changes, while no chip shows (`scales`)."""
        if not self.scales():
            return False
        self._frame()  # from the scale shown now (hidden, the position may have moved since)
        offered = self.scales()
        if not offered:
            return False
        self._scale.step(offered)
        self.update()
        self._controls_changed()  # (All's strip is taller than the line)
        if self._hover_pos is not None:
            self._hover_changed()  # (another moment under a resting pointer)
        return True

    def _set_mode(
        self,
        live: bool,
        title: str,
        subtitle: str,
        timeshift: bool = False,
        logo: QPixmap | None = None,
        audio: bool = False,
    ) -> None:
        if not (timeshift and self._timeshift and title == self._title):
            self._clear_timeline()
        self._failed = False
        self._live = live
        self._timeshift = timeshift
        if audio != self._audio:
            self._audio = audio
            self._sync_mask()
        if audio:
            self._idle.stop()  # the dock never fades
        self._title = title
        self._logo = logo
        self._subtitle = subtitle
        self._drag = None
        if live:
            self._position = self._length = 0
        self.update()  # already shown, the new mode needs a repaint
        self.poke()
        self._controls_changed()
        self._hover_changed()  # (no card where the bar went)

    def _clear_timeline(self) -> None:
        self._timeline = None
        self._hover_pos = None  # another channel's bar: its card waits for a move
        self._rest.stop()
        self._fetched = None
        self._ticks = []
        self._spans = ()
        self._scale.reset()  # another channel starts at the default scale
        self._framed_at = None
        self._asked = None
        self._asked_seen = False
        self._edge_lag = None
        self._auto = None
        self._catching_up = False
        self._stalled = self._reconnecting = self._captions_wait = False
        self._rate = 1.0
