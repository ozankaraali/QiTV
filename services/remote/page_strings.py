"""The phone remote page's words, translated here and sent with QiTV's hello, so the phone
speaks the TV's language. The page keeps the same English as its fallback (tests check both
stay alike). Plain dict lookups: safe on the remote's network thread."""

from __future__ import annotations

from services.i18n import N_, language, translate

PAGE_STRINGS: dict[str, str] = {
    # i18n: the phone remote page (in the phone's browser) while it connects
    "connecting": N_("Connecting to QiTV…"),
    # i18n: the phone remote page before it is paired: its title
    "scan_title": N_("Scan the code on the TV"),
    # i18n: the phone remote page before it is paired; "Phone Remote…" is QiTV's menu entry
    "scan_hint": N_(
        "On the computer, open QiTV's menu → Phone Remote…, then scan the code with your "
        "phone's camera."
    ),
    # i18n: a button on the phone remote page: read the TV's QR with the phone's camera
    "scan_camera": N_("Scan with the camera"),
    # i18n: the phone remote: the badge of a channel playing live (short, capitals)
    "live": N_("LIVE"),
    # i18n: the phone remote's now-playing card when nothing plays
    "nothing_playing": N_("Nothing playing"),
    # i18n: the phone remote's now-playing banner: the programme on now (as the TV's banner)
    "now": N_("Now"),
    # i18n: the phone remote: the button that goes back to live TV (short)
    "tv": N_("TV"),
    "movies": N_("Movies"),  # i18n: the phone remote: a section button
    "series": N_("Series"),  # i18n: the phone remote: a section button
    "recordings": N_("Recordings"),  # i18n: the phone remote: a section button (2.9.7)
    # i18n: the phone remote's Recordings: the latest recordings' heading (2.9.7)
    "recently_recorded": N_("Recently recorded"),
    # i18n: the phone remote's Recordings: the link to every recording (2.9.7)
    "all_recordings": N_("All recordings ›"),
    # i18n: the phone remote's Recordings: the airings to come (2.9.7)
    "coming_up": N_("Coming up"),
    "guide": N_("Guide"),  # i18n: the phone remote: a section button and a tab
    "ok": N_("OK"),  # i18n: the phone remote: the middle of the arrows (Enter)
    # i18n: the phone remote's touchpad, small, under it
    "touchpad_hint": N_("Swipe to move · tap for OK"),
    "back": N_("Back"),  # i18n: the phone remote: a button (Esc)
    "search": N_("Search"),  # i18n: the phone remote: a button
    "more": N_("More"),  # i18n: the phone remote: a button opening more keys
    "vol": N_("Vol"),  # i18n: the phone remote: the volume rocker's label (very short)
    "go_live": N_("Go live"),  # i18n: the phone remote: a button
    # i18n: the phone remote: a button while the TV offers where a channel was left; {time}
    # is when ("Resume · 20:10")
    "back_to": N_("Resume · {time}"),
    # i18n: the phone remote: a button (2.6): nothing plays on the TV, nothing streams
    "stop": N_("Stop"),
    # i18n: the phone remote: what records in the background, before the channel's name
    "rec": N_("REC"),
    # i18n: the phone remote's REC line menu: play the channel that records again
    "go_back": N_("Go back to {channel}"),
    "stop_recording": N_("Stop recording"),  # i18n: the phone remote's REC line menu
    # i18n: the phone remote: the phone's Watch was answered Keep recording
    "recording_kept": N_("The recording goes on: nothing opened on this phone"),
    "ch": N_("Ch"),  # i18n: the phone remote: the channel rocker's label (very short)
    "done": N_("Done"),  # i18n: the phone remote: closes the search or the numbers
    # i18n: the phone remote's search: the TV's own search shows it too (else the phone's alone)
    "show_on_tv": N_("Show on TV"),
    "library": N_("Library"),  # i18n: the phone remote: a tab
    # i18n: the phone remote: plays what the TV plays in the phone's own player instead
    "watch_here": N_("Watch on this phone"),
    "opening_here": N_("Opening on this phone…"),  # i18n: the phone remote, while it waits
    # i18n: the phone remote's channel list: where a tap plays, on the TV or on the phone
    "phone": N_("Phone"),
    # i18n: the phone remote, watching on the phone, when nothing plays there yet
    "pick_here": N_("Pick a channel below to watch it here"),
    # i18n: the phone remote, when the TV took over what the phone played
    "now_on_tv": N_("Now playing on the TV"),
    # i18n: the phone remote: a stream its page can't play opens in the phone's own player
    "open_player": N_("Open in the phone's player"),
    # i18n: the phone remote, where a film would play on the phone; TV: the TV | Phone switch
    "film_format": N_("This film doesn't play on a phone. Tap TV to watch it there."),
    # i18n: the phone remote, where a film would play on the phone (its sound: DTS and the like)
    "film_sound": N_("This film's sound doesn't play on a phone. Tap TV to watch it there."),
    # i18n: the phone remote through the relay (QiTV's server on the internet): films of
    # this kind come from QiTV itself, at home; a guest network or a VPN can't reach it
    "film_relay": N_(
        "The relay can't carry films. To watch this one on the phone, be at home on QiTV's "
        "network (not a guest network or a VPN)."
    ),
    # i18n: the phone remote: the provider didn't hand QiTV the film for the phone
    "film_provider": N_("The film didn't open. Tap TV to watch it there."),
    # i18n: the phone remote, where a recording (of a TV channel, by QiTV) would play on the
    # phone; TV: the TV | Phone switch
    "rec_format": N_("This recording doesn't play on a phone. Tap TV to watch it there."),
    # i18n: the phone remote, where a recording would play on the phone (its sound: MPEG audio)
    "rec_sound": N_("This recording's sound doesn't play on a phone. Tap TV to watch it there."),
    # i18n: the phone remote through the relay (QiTV's server on the internet): recordings come
    # from QiTV itself, at home; a guest network or a VPN can't reach it
    "rec_relay": N_(
        "The relay can't carry recordings. To watch this one on the phone, be at home on "
        "QiTV's network (not a guest network or a VPN)."
    ),
    # i18n: the phone remote: QiTV couldn't read the recording for the phone (deleted, say)
    "rec_open": N_("The recording didn't open. Tap TV to watch it there."),
    # i18n: the phone remote: its Watch's question gave way to a newer one (the TV's, another's)
    "asked_elsewhere": N_(
        "QiTV asked about the recording on another screen: nothing opened on this phone"
    ),
    "remote": N_("Remote"),  # i18n: the phone remote: the tab with the buttons
    "channel_number": N_("Channel number"),  # i18n: the phone remote: the numpad's heading
    "previous": N_("Previous"),  # i18n: the phone remote's numpad: the previous channel
    "record": N_("Record"),  # i18n: the phone remote: a button (verb)
    # 2.8: casting and scheduled recordings
    "cast_to": N_("Cast to a TV"),  # i18n: the phone remote: a button: QiTV sends it to a TV
    "stop_casting": N_("Stop casting"),  # i18n: the phone remote: the picture back on QiTV
    # i18n: the phone remote: no device to cast to was found yet
    "looking_devices": N_("Looking for devices…"),
    # i18n: the phone remote's Library: a chip that loads the films and series again (short)
    "refresh": N_("Refresh"),
    # i18n: the phone remote: the Library's films and series load again
    "refreshing": N_("Refreshing films and series…"),
    # i18n: the phone remote: QiTV's computer cannot cast (its VLC has no casting)
    "no_casting": N_("Casting isn't available on this computer"),
    # i18n: the phone remote's guide: record every airing of this programme (a short chip)
    "record_series": N_("Series"),
    # i18n: the phone remote's guide: a scheduled programme's chip: it will not be recorded
    "cancel_recording": N_("Cancel recording"),
    # i18n: the phone remote's timetable: record the channel at a time of one's choosing (no
    # guide needed), once or on chosen days
    "record_at": N_("Record at a time"),
    # i18n: the phone remote's "Record at a time": its name field's placeholder
    "timer_name": N_("Name (optional)"),
    "once": N_("Once"),  # i18n: a timer recording's repeat: one time, on the day chosen
    "daily": N_("Every day"),  # i18n: a timer recording's repeat
    "weekdays": N_("Monday to Friday"),  # i18n: a timer recording's repeat
    "on_days": N_("On these days"),  # i18n: a timer recording's repeat: the days ticked
    "day": N_("Day"),  # i18n: a field's label: the date it records on
    "from": N_("From"),  # i18n: a field's label: the time it starts
    "to": N_("To"),  # i18n: a field's label: the time it stops
    "cancel": N_("Cancel"),  # i18n: a button
    # i18n: the button of "Record at a time" that adds the recording to the schedule
    "schedule": N_("Schedule"),
    # i18n: a hint in "Record at a time": the end time is earlier than the start
    "next_day": N_("Ends the next day."),
    # i18n: a hint in "Record at a time": a one-time recording whose time is over
    "passed": N_("That time has passed."),
    # i18n: a hint in "Record at a time": "On these days" with no day ticked
    "no_day": N_("Choose at least one day."),
    # i18n: a hint in "Record at a time": the start and end times are the same
    "no_length": N_("From and To are the same."),
    # i18n: the phone remote: QiTV could not add the recording at a time
    "timer_failed": N_("Couldn't schedule that recording"),
    # i18n: the phone remote's "Record at a time", when the phone's clock is another than the
    # computer's (another time zone): the times are the computer's ({time}: its time now)
    "tv_clock": N_("Times are QiTV's clock: {time} there now."),
    "pip": N_("Picture in picture"),  # i18n: the phone remote: a button
    # i18n: the phone remote: the same button while the TV shows a small picture
    "close_pip": N_("Close picture in picture"),
    "swap": N_("Swap pictures"),  # i18n: the phone remote: a button
    "multiview": N_("Multiview"),  # i18n: the phone remote: a button
    "picture": N_("Picture"),  # i18n: the phone remote: a button (aspect, sleep timer)
    # 2.9: the TV's subtitles and sound, as its Subtitles and Sound panels list them (the same
    # words: the desktop's translations).
    # i18n: the phone remote: a button, and its sheet's title (the TV's subtitles, AI captions)
    "subtitles": N_("Subtitles"),
    # i18n: the phone remote: a button, and its sheet's title (the TV's audio tracks)
    "sound": N_("Sound"),
    "subtitles_off": N_("Off"),  # i18n: the phone remote's Subtitles: the row that shows none
    "ai_captions": N_("AI captions"),  # i18n: the phone remote's Subtitles: a row
    # i18n: the phone remote's Subtitles: the row naming the language AI captions hear
    "language": N_("Language"),
    # i18n: the phone remote's Subtitles (2.10): the row opening the languages AI captions can
    # be translated into; that list's title too
    "translate_to": N_("Translate to"),
    "no_audio": N_("No audio tracks"),  # i18n: the phone remote's Sound, when there are none
    "no_subtitles": N_("No subtitles"),  # i18n: the phone remote's Subtitles, with none to show
    # 2.15: the TV's Open Link card from the phone, and its Watch of a channel not live yet.
    # i18n: the phone remote: a button: the TV's Open Link card opens, typed into from the phone
    "open_link": N_("Open a link"),
    # i18n: the phone remote, where a Kick or Twitch channel would play on the phone: it isn't
    # streaming now (followed by "It plays as soon as it's live")
    "not_live": N_("This channel isn't live now"),
    # i18n: the phone remote, after "This channel isn't live now ·": it plays once it streams
    "plays_when_live": N_("It plays as soon as it's live"),
    "fullscreen": N_("Full screen"),  # i18n: the phone remote: a button
    "this_phone": N_("This phone"),  # i18n: the phone remote: its menu's title
    "guide_find": N_("Find a channel"),  # i18n: the phone remote's guide field
    "search_hint": N_("Search channels, movies and series"),  # i18n: the search field
    # i18n: the phone remote: the pairing code shown on the TV changed meanwhile
    "code_expired": N_("The code expired. Scan the new code on the TV."),
    # i18n: the phone remote: this phone was removed in QiTV's Settings
    "removed": N_("This phone was removed in QiTV. Scan the code on the TV to pair again."),
    "reconnecting": N_("Reconnecting…"),  # i18n: the phone remote: the connection dropped
    # i18n: the phone remote: QiTV can't be reached
    "offline": N_("Can't reach QiTV. Is it open on the computer?"),
    # i18n: the phone remote: after "Can't reach QiTV…", once it stopped trying by itself
    "tap_retry": N_("Tap here to try again."),
    # QiTV said goodbye; the phone tries again by itself, slowly.
    # i18n: the phone remote: QiTV quit, or its phone remote was switched off in its Settings
    "stopped": N_("QiTV was closed on the computer, or its phone remote was turned off."),
    "forget": N_("Forget this TV"),  # i18n: the phone remote's menu: unpair this phone
    # i18n: the phone remote asks before Forget this TV; {tv}: the TV's name ("Living room")
    "forget_ask": N_("Forget {tv}? To use it again, scan the code on the TV."),
    # 2.16: QiTV quits from the phone, as its own Quit, once the phone asked.
    # i18n: the phone remote's More: a button quitting QiTV on the computer; its question's title
    "quit_qitv": N_("Quit QiTV"),
    # i18n: the phone remote asks before Quit QiTV; "there": on the computer
    "quit_ask": N_("Quit QiTV on the computer? To use it again, open it there."),
    "quit": N_("Quit"),  # i18n: the phone remote's Quit QiTV question: its button (QiTV quits)
    "pair_another": N_("Pair another TV"),  # i18n: the phone remote's menu
    "choose_tv": N_("Choose a TV"),  # i18n: the phone remote: the list of paired TVs
    # i18n: the phone remote through the relay: QiTV isn't connected to it
    "tv_offline": N_("QiTV isn't reachable. Is it open on the computer?"),
    # i18n: the phone remote: the TV already has its 8 phones connected
    "full": N_("Too many phones are connected to this TV."),
    # i18n: the phone remote's menu: skip the relay, talk to QiTV over the home Wi-Fi
    "connect_directly": N_("Connect directly"),
    # i18n: the phone remote's menu: keep the remote as an app on the phone's Home Screen (as
    # iOS names it); also the title of the steps that follow
    "add_home": N_("Add to Home Screen"),
    # i18n: the phone remote's Add to Home Screen, step 1 (iPhone): a page opened from the camera
    # shows in a browser view whose compass button opens it in Safari
    "add_home_safari": N_("Open this page in Safari (from a scanned code: tap the compass)."),
    # i18n: the phone remote's Add to Home Screen, step 2 (iPhone): Share and Add to Home Screen
    # as Safari names them; "⋯" is Safari's menu button
    "add_home_share": N_("Tap Share (under ⋯ if you don't see it), then Add to Home Screen."),
    # i18n: the phone remote's Add to Home Screen, step 3 (iPhone): the Home Screen copy pairs
    # anew
    "add_home_pair": N_("Open QiTV from your Home Screen and scan the code on the TV once more."),
    # i18n: the phone remote's Add to Home Screen on other phones: as their browsers name it
    "add_home_menu": N_("Open your browser's menu, then Add to Home screen or Install app."),
    "watching": N_("Watching"),  # i18n: the phone remote's guide: the channel on the TV now
    "watch": N_("Watch"),  # i18n: the phone remote's timetable: tune this channel (a verb)
    "on_now": N_("Now"),  # i18n: the phone remote's timetable: the programme on now (short)
    # i18n: the phone remote's timetable: a past programme, from the provider's archive
    "from_start": N_("Watch from the start"),
    # i18n: the phone remote's timetable when the channel has no programme guide
    "no_programmes": N_("No programme guide for this channel"),
    "groups": N_("Groups"),  # i18n: the phone remote's guide: back to the channel list's groups
    "genres": N_("Genres"),  # i18n: the phone remote's Library: back to a section's genres
    # i18n: the phone remote's guide field, over its groups: finds groups and channels
    "find_group": N_("Find a group or channel"),
    # i18n: the phone remote's channel list: back to the providers, above their groups
    "providers": N_("Providers"),
    # i18n: the phone remote's Library field: finds genres and the section's films or series
    "find_genre": N_("Find a genre or title"),
    "find_title": N_("Find a title"),  # i18n: the phone remote's Library field, over a genre
    # i18n: the phone remote's Library: a list that failed to arrive
    "load_failed": N_("Couldn't load this list"),
    "try_again": N_("Try again"),  # i18n: the phone remote: a button under a failed list
    # i18n: the phone remote: a group of search results, and the button showing the channel list
    "channels": N_("Channels"),
    "no_results": N_("Nothing found"),  # i18n: the phone remote's search found nothing
    # i18n: the phone remote's find while QiTV still searches its other providers
    "searching": N_("Searching…"),
    "nothing_here": N_("Nothing here yet"),  # i18n: an empty list on the phone remote
    "loading": N_("Loading…"),  # i18n: the phone remote: a list on its way
    "use_touchpad": N_("Use a touchpad"),  # i18n: the phone remote's menu: the d-pad's style
    "use_buttons": N_("Use buttons"),  # i18n: the phone remote's menu: the d-pad's style
    # The phone remote's icon buttons, as a screen reader names them (they show no words).
    "menu": N_("Menu"),  # i18n: the phone remote: the ⋯ button opening its menu (screen reader)
    "up": N_("Up"),  # i18n: the phone remote: an arrow button (screen reader)
    "right": N_("Right"),  # i18n: the phone remote: an arrow button (screen reader)
    "down": N_("Down"),  # i18n: the phone remote: an arrow button (screen reader)
    "left": N_("Left"),  # i18n: the phone remote: an arrow button (screen reader)
    "volume_up": N_("Volume up"),  # i18n: the phone remote: a button (screen reader)
    "volume_down": N_("Volume down"),  # i18n: the phone remote: a button (screen reader)
    "back_15": N_("Back 15 seconds"),  # i18n: the phone remote: a button (screen reader)
    "play_pause": N_("Play or pause"),  # i18n: the phone remote: a button (screen reader)
    "forward_10": N_("Forward 10 seconds"),  # i18n: the phone remote: a button (screen reader)
    "mute": N_("Mute"),  # i18n: the phone remote: a button, pressed while muted (screen reader)
    "channel_up": N_("Channel up"),  # i18n: the phone remote: a button (screen reader)
    "channel_down": N_("Channel down"),  # i18n: the phone remote: a button (screen reader)
}


def page_strings() -> dict[str, str]:
    return {key: translate(text) for key, text in PAGE_STRINGS.items()}


def page_hello() -> dict:
    """What QiTV's hello adds for the page: its language and its words."""
    return {"lang": language(), "strings": page_strings()}
