# QiTV 2.16.0

QiTV 2.16.0 makes the time-shift bar fine enough to aim at a scene and still one press from the
whole day. The bar now has three scales (the programme, the last 3 hours, everything), it shows
at the live edge too, a card over it tells you what is under the pointer, and ← steps back 15
seconds. 2.16.0 also brings 2.15.2 (rewinding in a channel's server window keeps the last five
minutes), 2.15.1 (the speed keys, a speed through a pause, captions past the buffer, Network
streams' menu, picture in picture's edges) and 2.15.0 (Kick and Twitch, their videos, clips and
rewind, typing and opening links from the phone, 1.75× and 3×).

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## New in 2.16.0

### Three scales for the time-shift bar
- **Programme, 3 h or All.** A day on one bar was about a minute and a half to a pixel: you
  could reach any moment, but not aim at a scene in a film. The bar now spans the programme
  you are watching, 3 hours, or everything you can go back to (your buffer, the channel's
  server window and a provider's archive). A chip centred under the bar shows which one is on
  and switches with a click, and **Z** steps to the next. While it shows, the chip names the
  scale that is on, so you always see which one you are in, and it never moves a button.
- **Programme where the guide knows it.** Where the guide has the programme on, the bar runs
  from its start to its end, and the part still to come is drawn faint: a click or a drag
  there goes no further than live. In a buffer kept while you were away, a programme that
  began or ended in the time away runs from or to what was kept.
- **3 h elsewhere.** Where the guide does not know the channel, or knows nothing at that
  moment, the chip reads **3 h | All**: the bar spans the last 3 hours, or, further back, the
  3 hours around where you watch.
- **All, as the day's programmes.** Chosen on the chip on a channel with a guide, **All** draws
  the programmes as named blocks, the one you watch outlined, with the time of day above
  them. Hover a block for its name and times; a click plays it from its start, and a drag goes
  to any moment. Where the guide has nothing, the plain bar shows. When **All** is the only
  scale (a channel with little to go back to) and in the small windows, the bar stays a line.
- **The bar follows you, not the clock.** The scale's range moves when playback crosses its end
  into the next programme, when a seek or a step lands outside it, and at ⏮ past a
  programme's start. It never moves during a drag, and a pause alone never moves it.
- **Only the scales that help.** A scale is offered when **All** reaches at least one and a
  half times as far as it does. A channel just tuned, with little to go back to, has no chip
  and **Z** does nothing; a scale you chose that stops being offered shows as the next wider
  one, and returns when it is offered again.
- **Everywhere the bar is.** Live TV, free channels, network streams, radio time-shift, Kick
  and Twitch live with the site's recording, and a provider's archive. The mini player,
  picture in picture and a window too narrow for the chip (a bar under 560 pixels) have no
  chip: their bar keeps the default scale, and **Z** does nothing there.

### The bar at the live edge
- **The bar shows at live too.** A time-shifted channel now has its bar from the start, with
  the knob on the live dot, so the row never changes under your pointer when you step back.
  In the Programme scale it reads as the programme's progress; in 3 h, as the last 3 hours. A
  click on the bar at or after live does nothing (the channel is not opened again); a drag
  back goes there.
- **A LIVE badge, and Stay live under the bar.** At the live edge **LIVE** stands where **Go
  live** is, and the Stay live text (how far behind the source, the rate, "Reconnecting…")
  reads under the bar's right end. **10▶**, **60▶** and the speed chip are dim there and name
  no key, as there is nothing ahead of live. A channel played without time-shift keeps its row
  as before.
- **The texts under the bar only say.** The times under the bar and the Stay live text no
  longer take a click: a stray click there jumped back tens of minutes.

### A card over the bar
- **Hover for the moment.** The card shows the time under the pointer in bold, where it comes
  from (**in your buffer**, **from the channel's server** or **from the provider's archive**),
  the programme's name when the guide knows it, and a picture of that moment.
- **Pictures from what QiTV holds.** A picture is one frame of a piece QiTV already holds (its
  buffer, and what it fetched from the channel's server), taken once the pointer rests and
  kept for the next time, near live too. QiTV never opens a new connection for a picture, so
  it counts against no provider's limit, and a moment QiTV holds no piece of shows the card
  without one. Resting on a bar that moves on with live, the card takes a new picture at most
  every 10 seconds, and for two minutes.

### Stepping
- **← steps back 15 seconds.** Ten seconds was too short to seek back. **←** now goes back 15
  seconds, **→** forward 10 and **60▶** a minute, in every scale and wherever the arrow keys
  seek: live, archives, Kick and Twitch recordings, films and episodes, and the media keys. The
  back button reads **◀15**, and the phone remote's back button steps 15 seconds too.
- **⏮ goes to the programme before.** At a programme's start, ⏮ goes to the start of the one
  before it (live channels too, as it did for an archive), and the bar moves with it. The
  picture can open a few seconds before a programme's start; the bar shows the programme you
  went to all the same, paused too, and so does a click on a block of **All**.

### AI captions
- **QiTV's own Turkish model keeps itself up to date.** While AI captions are on, QiTV looks at
  the model's repository on Hugging Face once a day. When newer files are there, it downloads
  them quietly, checks each one, and reads Turkish with them from the next time captions start.
  Until all of them have arrived, the files you have keep working, and the files an older QiTV
  on the same computer reads stay as they are.
- **The first update is already there: fewer Turkish mistakes.** A new language model takes
  out what the speech model already knows about Turkish before adding its own, and the model's
  files were quantized again, closer to the full model. On our test sets, words wrong fall
  from 8.3 to 7.9 in every 100 on read speech (Common Voice), and on TV drama from 10.8 to 10.4,
  13.5 to 13.1 and 17.7 to 17.2. It costs about 12 % more processor time than before. The download is
  334 MB, once.

### On the phone
- **The Library chooses its provider.** With two providers or more that have films or series,
  the providers are above the genres, as in the channel list, and the phone's choice never moves
  the TV's Library; a provider that can't be reached says so, and why, instead of loading for
  ever.
- **Stop on the remote.** **Stop** sits under the arrows, between Search and More, no longer at
  the bottom of More.
- **Quit QiTV from the phone.** **More → Quit QiTV** asks first, then quits QiTV on the
  computer as its own Quit does; while channels record, the phone is asked whether to stop them.

### In your language
- The new words are in all 46 languages.

## New in 2.15.2

### Rewinding in a channel's server window
- **← plays what you just watched at once.** Gone back past the buffer (an hour back, say) and
  watching there, a step back loaded again for a moment, as if from the channel: when the disk
  amount for buffers was full, the minutes you had just watched were the first to go. They now
  stay: the last five minutes behind where you watch are kept, as far as the disk amount
  allows, and what goes first is what is furthest behind.
- **A step just ahead waits for it.** A step forward just past what has been fetched waits a
  moment for it (up to 8 seconds) instead of opening the channel again from there.
- **Quick steps back land where you stepped.** Several ← presses while a jump back was still
  loading could play from up to 20 seconds later than the point stepped to, and the next ←
  then counted from there and opened the channel again; it now plays from the point stepped
  to.

## New in 2.15.1

### Playback speed
- **<kbd>[</kbd> slower, <kbd>]</kbd> faster.** The keys step the speed as the speed chip's
  **−** and **+** do, from 0.5× to 3×, for a film or a live channel you've rewound, even in a
  window too small to show **−** and **+**. At the live edge they do nothing, as the buttons.
  On any keyboard the two keys where an English one has [ and ] work the same: **ğ** and
  **ü** on a Turkish keyboard, for example (a key there that means something else in QiTV,
  such as a German keyboard's **+**, keeps it). Brackets typed with ⌥8 and ⌥9 on a Mac or with
  AltGr on Windows and Linux work too; ⌘[ and ⌘] stay free for what they mean. The buttons'
  tooltips name the keys.
- **A speed you chose holds through a pause.** Play after a pause came back at 1×. It now goes
  on at your speed, in the buffer and in a recording you rewound into, and reaching live still
  eases you into it and ends the speed, as before.
- **The log says what set the speed:** each speed you choose and the control you chose it with,
  and each pause and play with the speed kept.

### AI captions past the buffer
- **Captions on a Kick or Twitch recording, a channel's server window and a provider's
  archive.** Rewound past QiTV's own buffer, captions said "Not available for this stream".
  They now read what plays there, over the connection already open (never a second one to the
  site or the provider), and go on when the picture comes back into the buffer, after a short
  gap.
- **A Kick or Twitch recording is fetched further ahead:** up to three minutes instead of one,
  as far as the buffer's memory allows, so the captions have its sound in time, even at 3× with
  translation.

### Network streams
- **A right-click menu on Network streams' rows,** as on Recent's: a live link offers **Open
  in picture-in-picture**, **Hide** (once parental controls have a PIN), **Play in VLC** /
  **MPV** and **Copy stream link**; a film the same without picture in picture. The menu key and
  Shift+F10 open it too, and the find's rows have it.
- **A live link drags onto a multiview tile,** and Ctrl/⌘+P opens it in picture in picture. A
  film the find shows no longer opens small as a live stream.

### Picture in picture
- **Edges easier to catch.** With the controls showing, they took the clicks near the edges:
  the mini player's top and bottom edges and its corners never resized it, and neither small
  window showed the resize pointer over its controls. Near an edge a press now always resizes,
  whatever is under it, and the controls stay up while you resize. The band follows the
  window's width, up to 14 points, and a corner reaches 24 points along each of its edges, so
  the buttons stay clickable.

### In your language
- The new words are in all 46 languages.

## Kick and Twitch

- **Paste a channel's page.** In **File → Open Link…** (or the channel list's **Open a link**),
  paste `kick.com/<channel>` or `twitch.tv/<channel>`, with or without `https://` or `www.`.
  QiTV says "A live stream" and plays it. No stream link to hunt for in the page.
- **The best quality the channel offers.** QiTV picks the tallest picture, then the higher frame
  rate, and a kind of video it can play; it passes over AV1, which the player inside QiTV
  cannot play from these streams.
- **About a second behind the broadcaster.** With **Live latency** at Auto, a Kick or Twitch
  channel usually plays about a second behind; Low takes it closer, under a second, and Stable keeps
  about six seconds in hand for a picture that never waits. A channel and **Go live** start
  there, timed to the channel's newest keyframe, so they rarely need to catch up afterwards. Twitch's pieces play as they arrive, not once they are complete.
- **How far behind, in the statistics.** <kbd>Shift+I</kbd> (or the Picture panel's
  **Statistics**) shows **Behind the broadcaster**: the seconds between the moment the site
  stamped on the picture and now.
- **Twitch's ad breaks are skipped,** by the markers Twitch puts in the stream: QiTV leaves the
  marked pieces out and shows "Ad break skipped", then plays the channel from its newest moment.
- **Back at the newest moment.** When the stream comes back after a drop, a restart or an ad
  break, the channel plays from its newest moment, not from where the picture stopped.
- **A channel that isn't live waits for it.** Opened while the streamer is off, or when the
  stream ends while you watch, the channel waits on screen: "channel isn't live now · It plays
  as soon as it's live". QiTV asks the site again about every half a minute, and the channel
  plays as soon as it's live. **Try now** asks at once. A multiview tile waits the same way, and
  so does picture-in-picture (it says so once and opens when the channel is live).
- **Asked afresh each time.** A page's stream address changes, so QiTV asks the site again
  whenever you play the channel, and again each time the stream drops or its address runs out,
  without a message, waiting a little longer each time it keeps failing, in picture-in-picture
  and multiview too.
  When QiTV asks again after a drop, the pause and rewind buffer starts over. Nothing the site
  gives QiTV is kept or written to the log: only the site, the channel and what happened.
- **In Network streams** the page is kept, named "channel · Kick" or "channel · Twitch", and
  channel up and down step through it like any link. A channel saved more than once, written
  differently (with `www.`, other capitals, or a `?` part), is one row again.
- **When it doesn't play, it says why:** "No channel named channel on Kick", or "Kick refused
  QiTV's request: try again later, or paste the stream link".
- **In your language.** The new words are in all 46 languages.

## Videos, clips and rewind

- **A video or clip plays as a film.** Paste a video's link (`twitch.tv/videos/…`,
  `kick.com/<channel>/videos/…`, `kick.com/video/…`) or a clip's (`clips.twitch.tv/…`,
  `twitch.tv/<channel>/clip/…`, `kick.com/<channel>/clips/…`, or a channel page with
  `?clip=…`): QiTV says "A film" and plays it at its source quality. You can seek anywhere,
  and it resumes where you stopped. It's kept in Network streams under its title, as
  "title · Twitch". A video still being recorded plays as far as the site lists it when you open
  it. A video that's gone says "This video is gone from Twitch"; one that's private or for
  subscribers only says so too.
- **Rewind back to the start of the broadcast.** When a Kick or Twitch channel keeps its past
  broadcasts, the time-shift bar reaches back to the start of the one running now. Rewind past
  what QiTV buffered and you watch the site's own recording of it. Play forward (at 2× too) and
  it runs on into QiTV's buffer and up to live as one stream, with nothing reloading at the join:
  QiTV joins the two by their own timestamps, so the next picture follows. A faster speed eases
  back to normal over the last few seconds, so the picture arrives at live without a stop. **Go live**
  (<kbd>L</kbd>) comes back to live as usual. A channel that keeps no past broadcasts rewinds as
  far as QiTV's buffer, as before.
- **Right after you tune in.** Kick's recording can trail live by up to a minute or so. QiTV
  fetches what the channel still lists from just before your buffer to bridge part of that gap.
  If playing forward reaches a stretch the recording doesn't hold yet, the picture waits there
  a moment, as when it buffers, and goes on as soon as the recording grows.

## On the phone

- **Type into QiTV's text boxes from the phone.** When a text box on the TV has the keys (Open
  Link's field, a provider's address and login, a setting edited in place, the Library's search
  and genre filter, the OpenSubtitles search), the phone remote shows a field with the box's
  name and its text. What you type or paste goes into the box as you type, the keyboard's Go is
  Enter on the TV, and **Done** closes it. A password box stays masked on the phone, and its
  text never goes to the phone. Where typing on the TV would start a find (the channel list,
  Settings, the Library), a keyboard button at the top of the phone opens the field, so it never
  covers the remote's buttons; it also opens a box again after **Done**.
- **Open a link from the phone.** **More → Open a link** opens QiTV's Open Link card with the
  phone's keyboard up: paste a Kick or Twitch channel, a video, a clip or any stream's link,
  press Go, and it plays on the TV.
- **Watch on this phone waits for a channel that isn't live.** A Kick or Twitch channel that is
  off says "This channel isn't live now · It plays as soon as it's live". QiTV asks the site
  again about every half a minute (never while the phone is away) and hands the phone the
  stream once the channel is live; the phone holds no stream meanwhile. Two phones waiting for
  the same channel share its asks, and it plays on the one that asked last. Choosing another
  channel, switching back to the TV, leaving, or the TV playing something else ends the wait.

## Also in 2.15.0

- **Ctrl/⌘+N opens File → Open Link…**, the card that plays a stream's link or a channel's
  page.
- **The picture's right-click menu stays open on Windows.** It closed again as soon as it
  opened.
- **1.75× and 3× playback speeds.** The speed's **−** and **+** now step 0.5×, 0.75×, 1×,
  1.25×, 1.5×, 1.75×, 2× and 3×, for live channels you've rewound and for films alike.
