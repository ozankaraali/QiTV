import unittest

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from ui.keymap import (
    CONTEXTS,
    SHORTCUT_TITLES,
    SHORTCUTS,
    Action,
    as_int,
    key_hint,
    resolve,
    shortcut_keys,
)

NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier
ALT = Qt.KeyboardModifier.AltModifier
KEYPAD = Qt.KeyboardModifier.KeypadModifier
K = Qt.Key


def closed(key, text="", mods=NONE):
    return resolve(int(key), mods, text, drawer_open=False)


def opened(key, text="", mods=NONE):
    return resolve(int(key), mods, text, drawer_open=True)


def library(key, text="", mods=NONE):
    return resolve(int(key), mods, text, context="library")


def guide(key, text="", mods=NONE):
    return resolve(int(key), mods, text, context="guide")


META = Qt.KeyboardModifier.MetaModifier


def resolve_text(key_text, context):
    """resolve() for a QKeySequence text such as "Ctrl+F" or "a", with the text it types."""
    combo = QKeySequence(key_text)[0]
    key, mods = combo.key().value, combo.keyboardModifiers()
    held = mods & (CTRL | ALT | META)
    text = chr(key).lower() if not held and 0x20 <= key < 0x7F else ""
    return resolve(key, mods, text, context=context)


class ClosedKeymapTests(unittest.TestCase):
    """One assertion per row of the spec §5.3 table (no overlay open)."""

    def test_channel_keys(self):
        self.assertEqual(closed(K.Key_Up), (Action.CH_PREV, ""))
        self.assertEqual(closed(K.Key_Down), (Action.CH_NEXT, ""))
        self.assertEqual(closed(K.Key_PageUp), (Action.CH_PREV, ""))
        self.assertEqual(closed(K.Key_PageDown), (Action.CH_NEXT, ""))

    def test_macos_arrows_carry_the_keypad_modifier(self):
        self.assertEqual(closed(K.Key_Down, mods=KEYPAD), (Action.CH_NEXT, ""))

    def test_digits(self):
        self.assertEqual(closed(K.Key_7, "7"), (Action.DIGIT, "7"))
        self.assertEqual(closed(K.Key_0, "0", KEYPAD), (Action.DIGIT, "0"))
        self.assertIsNone(closed(K.Key_7, "7", CTRL))

    def test_backspace_is_previous_channel(self):
        self.assertEqual(closed(K.Key_Backspace), (Action.PREVIOUS, ""))

    def test_enter_and_return_are_ok(self):
        # OK opens the drawer, or tunes the fast-zap column's highlight while it is open
        self.assertEqual(closed(K.Key_Return, "\r"), (Action.OK, ""))
        self.assertEqual(closed(K.Key_Enter, "\r", KEYPAD), (Action.OK, ""))

    def test_left_right_seek(self):
        self.assertEqual(closed(K.Key_Left), (Action.SEEK_BACK, ""))
        self.assertEqual(closed(K.Key_Right), (Action.SEEK_FWD, ""))

    def test_space_pauses(self):
        self.assertEqual(closed(K.Key_Space, " "), (Action.PLAY_PAUSE, ""))

    def test_l_goes_live(self):
        self.assertEqual(closed(K.Key_L, "l"), (Action.GO_LIVE, ""))

    def test_g_guide(self):
        self.assertEqual(closed(K.Key_G, "g"), (Action.GUIDE, ""))

    def test_i_info(self):
        self.assertEqual(closed(K.Key_I, "i"), (Action.INFO, ""))

    def test_shift_i_shows_the_statistics_and_a_the_picture_panel(self):
        # Shift+I toggles the statistics, as in mpv (2.3); A is VLC's aspect key: the panel.
        self.assertEqual(closed(K.Key_I, "I", SHIFT), (Action.STATS, ""))
        self.assertEqual(closed(K.Key_A, "a"), (Action.PICTURE, ""))
        self.assertIsNone(resolve(K.Key_A, NONE, "a", context="guide"))

    def test_f_fullscreen(self):
        self.assertEqual(closed(K.Key_F, "f"), (Action.FULLSCREEN, ""))

    def test_m_mute(self):
        self.assertEqual(closed(K.Key_M, "m"), (Action.MUTE, ""))
        self.assertIsNone(closed(K.Key_M, "m", CTRL))

    def test_plus_minus_volume(self):
        self.assertEqual(closed(K.Key_Plus, "+", SHIFT), (Action.VOL_UP, ""))
        self.assertEqual(closed(K.Key_Equal, "="), (Action.VOL_UP, ""))
        self.assertEqual(closed(K.Key_Minus, "-"), (Action.VOL_DOWN, ""))
        self.assertEqual(closed(K.Key_Minus, "-", KEYPAD), (Action.VOL_DOWN, ""))

    def test_escape(self):
        self.assertEqual(closed(K.Key_Escape, "\x1b"), (Action.ESCAPE, ""))

    def test_alt_p_mini_player(self):
        self.assertEqual(closed(K.Key_P, "π", ALT), (Action.MINI_PLAYER, ""))
        self.assertEqual(closed(K.Key_P, "p"), (Action.PIP, ""))  # plain P: picture in picture

    def test_p_picture_in_picture_and_s_swap(self):
        self.assertEqual(closed(K.Key_P, "p"), (Action.PIP, ""))
        self.assertEqual(closed(K.Key_P, "P", SHIFT), (Action.PIP, ""))
        self.assertEqual(closed(K.Key_S, "s"), (Action.SWAP, ""))
        self.assertEqual(closed(K.Key_P, "p", CTRL), (Action.PIP, ""))
        self.assertIsNone(closed(K.Key_S, "s", CTRL))

    def test_tab_switches_the_mixers_rows(self):
        self.assertEqual(closed(K.Key_Tab, "\t"), (Action.TAB, ""))

    def test_shift_tab_steps_back(self):
        # 2.14: the multiview's previous tile (the mixer's other row too). Qt names it Backtab.
        self.assertEqual(closed(K.Key_Backtab, "", SHIFT), (Action.BACK_TAB, ""))
        self.assertEqual(closed(K.Key_Tab, "", SHIFT), (Action.BACK_TAB, ""))
        self.assertIsNone(opened(K.Key_Backtab, "", SHIFT))  # the channel list's own keys

    def test_j_and_k_move_the_sound_and_with_shift_the_subtitles(self):
        # 2.2, VLC's J and K; its G and H are the subtitles' there, but G is the guide here.
        self.assertEqual(closed(K.Key_J, "j"), (Action.SOUND_EARLIER, ""))
        self.assertEqual(closed(K.Key_K, "k"), (Action.SOUND_LATER, ""))
        self.assertEqual(closed(K.Key_J, "J", SHIFT), (Action.SUBTITLES_EARLIER, ""))
        self.assertEqual(closed(K.Key_K, "K", SHIFT), (Action.SUBTITLES_LATER, ""))
        self.assertIsNone(closed(K.Key_J, "j", CTRL))
        self.assertIsNone(closed(K.Key_K, "˚", ALT))

    def test_j_and_k_are_free_everywhere_else(self):
        # The channel list and the Library type them; the guide does nothing with them.
        for mods, text in ((NONE, "j"), (SHIFT, "J")):
            self.assertEqual(opened(K.Key_J, text, mods), (Action.NAV_TEXT, text))
            self.assertEqual(library(K.Key_J, text, mods), (Action.NAV_TEXT, text))
            self.assertIsNone(guide(K.Key_J, text, mods))
            self.assertIsNone(guide(K.Key_K, text.replace("j", "k").replace("J", "K"), mods))
        claimed = {  # the screens that act on letters (the others type them)
            key
            for context in ("player", "guide")
            for keys, _what in SHORTCUTS[context]
            for key in shortcut_keys(keys)
            if key in ("J", "K", "H", "Shift+J", "Shift+K")
        }
        self.assertEqual(claimed, {"J", "K", "Shift+J", "Shift+K"})

    def test_other_shifted_letters_still_act_as_their_letters(self):
        self.assertEqual(closed(K.Key_L, "L", SHIFT), (Action.GO_LIVE, ""))
        self.assertEqual(closed(K.Key_M, "M", SHIFT), (Action.MUTE, ""))

    def test_media_volume_keys(self):
        self.assertEqual(closed(K.Key_VolumeUp), (Action.VOL_UP, ""))
        self.assertEqual(closed(K.Key_VolumeDown), (Action.VOL_DOWN, ""))
        self.assertEqual(closed(K.Key_VolumeMute), (Action.MUTE, ""))
        self.assertEqual(opened(K.Key_VolumeUp), (Action.VOL_UP, ""))  # they never type

    def test_unmapped_key(self):
        self.assertIsNone(closed(K.Key_Q, "q"))

    def test_remote_channel_keys(self):
        self.assertEqual(closed(K.Key_ChannelUp), (Action.CH_NEXT, ""))
        self.assertEqual(closed(K.Key_ChannelDown), (Action.CH_PREV, ""))

    def test_media_keys(self):
        for key in (K.Key_MediaTogglePlayPause, K.Key_MediaPlay, K.Key_MediaPause):
            self.assertEqual(closed(key), (Action.PLAY_PAUSE, ""))
        self.assertEqual(closed(K.Key_MediaNext), (Action.MEDIA_NEXT, ""))
        self.assertEqual(closed(K.Key_MediaPrevious), (Action.MEDIA_PREV, ""))
        self.assertEqual(closed(K.Key_MediaStop), (Action.STOP, ""))

    def test_x_stops(self):  # 2.6: nothing plays, nothing streams
        self.assertEqual(closed(K.Key_X, "x"), (Action.STOP, ""))
        self.assertEqual(guide(K.Key_X, "x"), (Action.STOP, ""))

    def test_z_steps_the_seek_bars_scale_on_the_player_only(self):
        self.assertEqual(closed(K.Key_Z, "z"), (Action.SCALE, ""))
        self.assertEqual(closed(K.Key_Z, "Z", SHIFT), (Action.SCALE, ""))
        self.assertIsNone(guide(K.Key_Z, "z"))
        self.assertEqual(opened(K.Key_Z, "z"), (Action.NAV_TEXT, "z"))  # the find types it

    def test_brackets_step_the_speed_on_the_player_and_in_the_guide(self):
        # [ and ] are the speed chip's − and + (VLC's and mpv's keys); the lists type them.
        for context in ("player", "guide"):
            for key, text, action in (
                (K.Key_BracketLeft, "[", Action.SLOWER),
                (K.Key_BracketRight, "]", Action.FASTER),
            ):
                with self.subTest(context=context, text=text):
                    self.assertEqual(resolve(key.value, NONE, text, context=context), (action, ""))
                    self.assertEqual(resolve(key.value, NONE, "", context=context), (action, ""))
        for context in ("drawer", "library", "subtitles"):
            self.assertEqual(
                resolve(K.Key_BracketLeft.value, NONE, "[", context=context), (Action.NAV_TEXT, "[")
            )

    def test_brackets_typed_with_option_or_altgr_step_the_speed(self):
        # The owner's Turkish keyboard: on a Mac [ and ] are ⌥8 and ⌥9 (Qt may name the key
        # 8 or [), on Windows AltGr+8 and AltGr+9 (Ctrl+Alt there); the text is what counts.
        for platform, mods in (("darwin", ALT), ("win32", CTRL | ALT), ("linux", ALT)):
            for key, text, action in (
                (K.Key_8, "[", Action.SLOWER),
                (K.Key_9, "]", Action.FASTER),
                (K.Key_BracketLeft, "[", Action.SLOWER),
                (K.Key_BracketRight, "]", Action.FASTER),
            ):
                with self.subTest(platform=platform, key=key, text=text):
                    self.assertEqual(
                        resolve(key.value, mods, text, context="player", platform=platform),
                        (action, ""),
                    )
        self.assertEqual(  # ⌥8 is not the digit 8
            resolve(K.Key_8.value, ALT, "[", context="guide", platform="darwin"),
            (Action.SLOWER, ""),
        )

    def test_cmd_and_ctrl_brackets_stay_shortcuts(self):
        # ⌘[ and ⌘] (Ctrl elsewhere), ⌘⌥ and Ctrl+Alt outside Windows, the Mac's Control: never
        # the speed, whatever text the platform gives them.
        cases = [
            (platform, mods, key, text)
            for platform in ("darwin", "win32", "linux")
            for mods in (CTRL, META, CTRL | SHIFT)
            for key, text in ((K.Key_BracketLeft, "["), (K.Key_BracketRight, "]"))
        ]
        cases += [(p, CTRL | ALT, K.Key_8, "[") for p in ("darwin", "linux")]
        cases += [
            ("win32", CTRL, K.Key_BracketLeft, "\x1b"),
            ("win32", CTRL | ALT | META, K.Key_8, "["),
        ]
        for platform, mods, key, text in cases:
            with self.subTest(platform=platform, mods=mods, key=key, text=text):
                self.assertIsNone(
                    resolve(key.value, mods, text, context="player", platform=platform)
                )
                self.assertIsNone(resolve(key.value, mods, "", context="player", platform=platform))

    def test_the_keys_where_the_brackets_sit_step_the_speed(self):
        # The owner's Turkish keyboard has ğ and ü where an English one has [ and ]: the key's
        # place counts too (a Mac's key code, the scan code elsewhere), after what its letter
        # means, so a German keyboard's + there stays the volume.
        gbreve, udiaeresis = 0x011E, K.Key_Udiaeresis.value  # Qt names ğ by its capital
        for platform, left, right in (
            ("darwin", 0x21, 0x1E),
            ("win32", 0x1A, 0x1B),
            ("linux", 34, 35),
        ):
            for context in ("player", "guide"):
                with self.subTest(platform=platform, context=context):
                    for key, mods, text, place, action in (
                        (gbreve, NONE, "ğ", left, Action.SLOWER),
                        (udiaeresis, NONE, "ü", right, Action.FASTER),
                        (udiaeresis, SHIFT, "Ü", right, Action.FASTER),
                    ):
                        found = resolve(
                            key, mods, text, context=context, platform=platform, place=place
                        )
                        self.assertEqual(found, (action, ""))
                    plus = resolve(
                        K.Key_Plus.value, NONE, "+", context=context, platform=platform, place=right
                    )
                    self.assertEqual(plus, (Action.VOL_UP, ""))
            with self.subTest(platform=platform, what="not ours"):
                for mods in (CTRL, ALT, META, CTRL | ALT):
                    self.assertIsNone(
                        resolve(gbreve, mods, "ğ", context="player", platform=platform, place=left)
                    )
                self.assertEqual(  # the lists type the letter
                    resolve(gbreve, NONE, "ğ", context="drawer", platform=platform, place=left),
                    (Action.NAV_TEXT, "ğ"),
                )
        # Another platform's code is no place, and neither is none (the phone remote's keys).
        elsewhere = resolve(gbreve, NONE, "ğ", context="player", platform="darwin", place=0x1A)
        self.assertIsNone(elsewhere)
        self.assertIsNone(resolve(gbreve, NONE, "ğ", context="player", platform="darwin"))


class AsIntTests(unittest.TestCase):
    def test_accepts_enums_ints_and_none(self):
        self.assertEqual(as_int(K.Key_A), 0x41)
        self.assertEqual(as_int(CTRL | SHIFT), (CTRL | SHIFT).value)
        self.assertEqual(as_int(7), 7)
        self.assertEqual(as_int(None), 0)


class OpenKeymapTests(unittest.TestCase):
    def test_arrows_page_enter_backspace(self):
        self.assertEqual(opened(K.Key_Up), (Action.NAV_UP, ""))
        self.assertEqual(opened(K.Key_Down, mods=KEYPAD), (Action.NAV_DOWN, ""))
        self.assertEqual(opened(K.Key_PageUp), (Action.NAV_PAGE_UP, ""))
        self.assertEqual(opened(K.Key_PageDown), (Action.NAV_PAGE_DOWN, ""))
        self.assertEqual(opened(K.Key_Left), (Action.NAV_LEFT, ""))
        self.assertEqual(opened(K.Key_Right), (Action.NAV_RIGHT, ""))
        self.assertEqual(opened(K.Key_Return, "\r"), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(opened(K.Key_Enter, "\r", KEYPAD), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(opened(K.Key_Backspace, "\x08"), (Action.NAV_BACKSPACE, ""))

    def test_escape(self):
        self.assertEqual(opened(K.Key_Escape, "\x1b"), (Action.ESCAPE, ""))

    def test_text_filters(self):
        self.assertEqual(opened(K.Key_A, "a"), (Action.NAV_TEXT, "a"))
        self.assertEqual(opened(K.Key_A, "A", SHIFT), (Action.NAV_TEXT, "A"))
        self.assertEqual(opened(K.Key_7, "7"), (Action.NAV_TEXT, "7"))
        self.assertEqual(opened(K.Key_M, "m"), (Action.NAV_TEXT, "m"))
        self.assertEqual(opened(K.Key_Space, " "), (Action.NAV_TEXT, " "))

    def test_non_ascii_letters_are_text(self):
        for letter in "çğıöşüİ":
            self.assertEqual(opened(0, letter), (Action.NAV_TEXT, letter))
        # macOS Option composes letters on non-Turkish layouts
        self.assertEqual(opened(K.Key_C, "ç", ALT), (Action.NAV_TEXT, "ç"))

    def test_modifiers_other_than_shift_do_not_type(self):
        self.assertIsNone(opened(K.Key_B, "b", CTRL))
        self.assertIsNone(opened(K.Key_7, "7", ALT))
        self.assertIsNone(opened(K.Key_Tab, "\t"))

    def test_windows_altgr_types(self):
        altgr = CTRL | ALT  # Windows reports AltGr as Ctrl+Alt
        for key, text in ((K.Key_L, "ł"), (K.Key_Q, "@"), (K.Key_E, "€")):
            self.assertEqual(
                resolve(key.value, altgr, text, drawer_open=True, platform="win32"),
                (Action.NAV_TEXT, text),
            )
        self.assertIsNone(opened(K.Key_B, "\x02", CTRL))  # Ctrl+B is a control character

    def test_ctrl_alt_is_a_shortcut_outside_windows(self):
        for platform in ("darwin", "linux"):  # ⌘⌥ on macOS; Linux reports AltGr otherwise
            self.assertIsNone(
                resolve(K.Key_E.value, CTRL | ALT, "e", drawer_open=True, platform=platform)
            )

    def test_p_types_and_ctrl_p_opens_the_highlighted_channel_in_the_pip(self):
        # The drawer types to filter ("Premier…"): Ctrl/⌘+P is its PiP key, as Ctrl+D its
        # favorite one.
        self.assertEqual(opened(K.Key_P, "p"), (Action.NAV_TEXT, "p"))
        self.assertEqual(opened(K.Key_S, "s"), (Action.NAV_TEXT, "s"))
        self.assertEqual(opened(K.Key_P, "p", CTRL), (Action.PIP, ""))

    def test_delete_takes_the_highlighted_channel_out_of_recent_in_the_list_only(self):
        self.assertEqual(opened(K.Key_Delete, "\x7f"), (Action.FORGET, ""))
        self.assertEqual(opened(K.Key_Delete, "", SHIFT | KEYPAD), (Action.FORGET, ""))
        self.assertIsNone(opened(K.Key_Delete, "", CTRL))  # a shortcut, never ours
        self.assertEqual(opened(K.Key_Backspace), (Action.NAV_BACKSPACE, ""))  # the find's
        for context in ("player", "guide", "library", "subtitles"):
            self.assertNotEqual(
                resolve(K.Key_Delete.value, NONE, "\x7f", context=context),
                (Action.FORGET, ""),
                context,
            )

    def test_media_keys_work_with_the_drawer_open(self):
        self.assertEqual(opened(K.Key_MediaTogglePlayPause), (Action.PLAY_PAUSE, ""))
        self.assertEqual(opened(K.Key_MediaNext), (Action.MEDIA_NEXT, ""))

    def test_space_needs_ctrl_and_f_types(self):
        self.assertEqual(opened(K.Key_Space, " ", CTRL), (Action.PLAY_PAUSE, ""))
        self.assertEqual(opened(K.Key_F, "f"), (Action.NAV_TEXT, "f"))


class LibraryKeymapTests(unittest.TestCase):
    def test_navigation_keys(self):
        self.assertEqual(library(K.Key_Up), (Action.NAV_UP, ""))
        self.assertEqual(library(K.Key_Down, mods=KEYPAD), (Action.NAV_DOWN, ""))
        self.assertEqual(library(K.Key_Left), (Action.NAV_LEFT, ""))
        self.assertEqual(library(K.Key_Right), (Action.NAV_RIGHT, ""))
        self.assertEqual(library(K.Key_PageUp), (Action.NAV_PAGE_UP, ""))
        self.assertEqual(library(K.Key_PageDown), (Action.NAV_PAGE_DOWN, ""))
        self.assertEqual(library(K.Key_Home), (Action.NAV_HOME, ""))
        self.assertEqual(library(K.Key_End), (Action.NAV_END, ""))
        self.assertEqual(library(K.Key_Return, "\r"), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(library(K.Key_Enter, "\r", KEYPAD), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(library(K.Key_Escape, "\x1b"), (Action.ESCAPE, ""))
        self.assertEqual(library(K.Key_Backspace, "\x08"), (Action.NAV_BACKSPACE, ""))

    def test_text_types(self):
        self.assertEqual(library(K.Key_A, "a"), (Action.NAV_TEXT, "a"))
        self.assertEqual(library(K.Key_S, "S", SHIFT), (Action.NAV_TEXT, "S"))
        self.assertEqual(library(K.Key_Space, " "), (Action.NAV_TEXT, " "))
        self.assertEqual(library(K.Key_F, "f"), (Action.NAV_TEXT, "f"))
        self.assertEqual(library(K.Key_D, "d"), (Action.NAV_TEXT, "d"))

    def test_slash_and_ctrl_f_search(self):
        # "/" carries its text: a zone that takes text (search, genre filter) types it
        self.assertEqual(library(K.Key_Slash, "/"), (Action.SEARCH, "/"))
        self.assertEqual(library(K.Key_7, "/", SHIFT), (Action.SEARCH, "/"))  # Shift+7 layouts
        self.assertEqual(library(K.Key_F, "f", CTRL), (Action.SEARCH, ""))

    def test_ctrl_d_favorite(self):
        self.assertEqual(library(K.Key_D, "d", CTRL), (Action.FAVORITE, ""))

    def test_fullscreen_keeps_a_key(self):
        # Ctrl+F searches here, so fullscreen takes Ctrl+Meta+F (macOS ⌃⌘F) and F11
        self.assertEqual(library(K.Key_F, "f", CTRL | META), (Action.FULLSCREEN, ""))
        self.assertEqual(library(K.Key_F11), (Action.FULLSCREEN, ""))

    def test_shared_shortcuts(self):
        self.assertEqual(library(K.Key_MediaTogglePlayPause), (Action.PLAY_PAUSE, ""))
        self.assertEqual(library(K.Key_P, "π", ALT), (Action.MINI_PLAYER, ""))
        self.assertEqual(library(K.Key_Space, " ", CTRL), (Action.PLAY_PAUSE, ""))


class GuideKeymapTests(unittest.TestCase):
    def test_navigation_keys(self):
        self.assertEqual(guide(K.Key_Up), (Action.NAV_UP, ""))
        self.assertEqual(guide(K.Key_Down, mods=KEYPAD), (Action.NAV_DOWN, ""))
        self.assertEqual(guide(K.Key_PageUp), (Action.NAV_PAGE_UP, ""))
        self.assertEqual(guide(K.Key_PageDown), (Action.NAV_PAGE_DOWN, ""))
        self.assertEqual(guide(K.Key_Left), (Action.NAV_LEFT, ""))
        self.assertEqual(guide(K.Key_Right), (Action.NAV_RIGHT, ""))
        self.assertEqual(guide(K.Key_Return, "\r"), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(guide(K.Key_Enter, "\r", KEYPAD), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(guide(K.Key_Escape, "\x1b"), (Action.ESCAPE, ""))

    def test_g_closes_and_playback_keys_still_work(self):
        self.assertEqual(guide(K.Key_G, "g"), (Action.GUIDE, ""))
        self.assertEqual(guide(K.Key_G, "G", SHIFT), (Action.GUIDE, ""))
        self.assertEqual(guide(K.Key_Space, " "), (Action.PLAY_PAUSE, ""))
        self.assertEqual(guide(K.Key_M, "m"), (Action.MUTE, ""))
        self.assertEqual(guide(K.Key_F, "f"), (Action.FULLSCREEN, ""))
        self.assertEqual(guide(K.Key_Minus, "-"), (Action.VOL_DOWN, ""))
        self.assertEqual(guide(K.Key_MediaTogglePlayPause), (Action.PLAY_PAUSE, ""))

    def test_digits_and_channel_keys_reach_the_guide(self):
        # digits jump to a channel number; Ch± move the highlight (the guide routes them)
        self.assertEqual(guide(K.Key_7, "7"), (Action.DIGIT, "7"))
        self.assertEqual(guide(K.Key_0, "0", KEYPAD), (Action.DIGIT, "0"))
        self.assertEqual(guide(K.Key_ChannelUp), (Action.CH_NEXT, ""))
        self.assertEqual(guide(K.Key_ChannelDown), (Action.CH_PREV, ""))

    def test_nothing_types_or_goes_back(self):
        self.assertIsNone(guide(K.Key_A, "a"))
        self.assertIsNone(guide(K.Key_Backspace, "\x08"))
        self.assertIsNone(guide(K.Key_G, "g", CTRL))
        self.assertIsNone(guide(K.Key_7, "7", CTRL))


class ContextTests(unittest.TestCase):
    def test_drawer_open_is_an_alias_of_the_context(self):
        for key, text, mods in (
            (K.Key_Up, "", NONE),
            (K.Key_Return, "\r", NONE),
            (K.Key_A, "a", NONE),
            (K.Key_F, "f", CTRL),
            (K.Key_Backspace, "\x08", NONE),
        ):
            self.assertEqual(
                resolve(key.value, mods, text, context="drawer"),
                resolve(key.value, mods, text, drawer_open=True),
            )
            self.assertEqual(
                resolve(key.value, mods, text, context="player"),
                resolve(key.value, mods, text, drawer_open=False),
            )

    def test_player_is_the_default_context(self):
        self.assertEqual(resolve(K.Key_Up.value, NONE, ""), (Action.CH_PREV, ""))

    def test_library_keys_stay_in_the_library(self):
        self.assertIsNone(closed(K.Key_Slash, "/"))
        self.assertEqual(opened(K.Key_Slash, "/"), (Action.NAV_TEXT, "/"))

    def test_ctrl_f_searches_and_f11_or_ctrl_meta_f_toggle_fullscreen_everywhere(self):
        # Ctrl/⌘+F is the quick search in every context; plain F stays the
        # player's fullscreen, and F11 and ⌃⌘F (Ctrl+Meta+F) toggle it from anywhere.
        for context in ("player", "drawer", "guide", "library"):
            with self.subTest(context=context):
                search = resolve(K.Key_F.value, CTRL, "f", context=context)
                self.assertEqual(search, (Action.SEARCH, ""))
                for key, mods in ((K.Key_F11, NONE), (K.Key_F, CTRL | META)):
                    self.assertEqual(
                        resolve(key.value, mods, "", context=context), (Action.FULLSCREEN, "")
                    )
        self.assertEqual(closed(K.Key_F, "f"), (Action.FULLSCREEN, ""))

    def test_ctrl_d_is_favorite_everywhere(self):
        for context in ("player", "drawer", "guide", "library"):
            self.assertEqual(
                resolve(K.Key_D.value, CTRL, "d", context=context), (Action.FAVORITE, "")
            )

    def test_the_menu_key_and_shift_f10_open_the_highlighted_rows_menu(self):  # 2.13.1
        for context in ("drawer", "guide", "library"):
            with self.subTest(context=context):
                for key, mods in ((K.Key_Menu, NONE), (K.Key_F10, SHIFT)):
                    self.assertEqual(
                        resolve(key.value, mods, "", context=context), (Action.CONTEXT_MENU, "")
                    )
                self.assertIsNone(resolve(K.Key_F10.value, NONE, "", context=context))
                self.assertIsNone(resolve(K.Key_F10.value, SHIFT | CTRL, "", context=context))
        # The player has no highlighted row (the picture's menu is its right-click).
        self.assertIsNone(closed(K.Key_Menu))
        self.assertIsNone(closed(K.Key_F10, mods=SHIFT))

    def test_unknown_context(self):
        with self.assertRaises(ValueError):
            resolve(K.Key_Up.value, NONE, "", context="menu")

    def test_ctrl_p_is_only_the_players_and_the_drawers(self):
        for context in ("guide", "library"):
            self.assertIsNone(resolve(K.Key_P.value, CTRL, "p", context=context), context)

    def test_new_actions_exist(self):
        for name in ("SEARCH", "FAVORITE", "NAV_HOME", "NAV_END", "LIBRARY", "GUIDE"):
            self.assertIn(name, Action.__members__)


class KeyHintTests(unittest.TestCase):
    """On-screen controls name their key in their tooltip (2.0.1)."""

    def test_a_hint_names_the_key_as_this_computer_does(self):
        native = QKeySequence.SequenceFormat.NativeText
        self.assertEqual(key_hint("Guide", "G"), "Guide (G)")
        self.assertEqual(
            key_hint("Search", "Ctrl+F"), f"Search ({QKeySequence('Ctrl+F').toString(native)})"
        )
        self.assertEqual(
            key_hint("Previous channel", "Backspace"),
            f"Previous channel ({QKeySequence('Backspace').toString(native)})",
        )

    def test_arrows_read_as_arrows_everywhere(self):
        self.assertEqual(key_hint("Earlier", "Left"), "Earlier (←)")
        self.assertEqual(key_hint("Later", "Right"), "Later (→)")


if __name__ == "__main__":
    unittest.main()


def subtitles(key, text="", mods=NONE):
    return resolve(int(key), mods, text, context="subtitles")


class SubtitleSearchKeymapTests(unittest.TestCase):
    """The OpenSubtitles search (2.2): it types like the channel list, and Ctrl/⌘+V pastes."""

    def test_it_types_and_moves_like_the_channel_list(self):
        self.assertEqual(subtitles(K.Key_A, "a"), (Action.NAV_TEXT, "a"))
        self.assertEqual(subtitles(K.Key_L, "L", SHIFT), (Action.NAV_TEXT, "L"))  # not Go live
        self.assertEqual(subtitles(K.Key_J, "j"), (Action.NAV_TEXT, "j"))  # not the sync
        self.assertEqual(subtitles(K.Key_7, "7"), (Action.NAV_TEXT, "7"))  # not a channel
        self.assertEqual(subtitles(K.Key_Up), (Action.NAV_UP, ""))
        self.assertEqual(subtitles(K.Key_PageDown), (Action.NAV_PAGE_DOWN, ""))
        self.assertEqual(subtitles(K.Key_Left), (Action.NAV_LEFT, ""))
        self.assertEqual(subtitles(K.Key_Return, "\r"), (Action.NAV_ACTIVATE, ""))
        self.assertEqual(subtitles(K.Key_Backspace, "\x08"), (Action.NAV_BACKSPACE, ""))
        self.assertEqual(subtitles(K.Key_Escape, "\x1b"), (Action.ESCAPE, ""))

    def test_ctrl_v_pastes_where_text_is_typed(self):
        # 2.9.3: the channel list's find and the Library's fields paste too.
        self.assertEqual(subtitles(K.Key_V, "\x16", CTRL), (Action.PASTE, ""))
        self.assertEqual(opened(K.Key_V, "\x16", CTRL), (Action.PASTE, ""))
        self.assertEqual(library(K.Key_V, "\x16", CTRL), (Action.PASTE, ""))
        self.assertIsNone(closed(K.Key_V, "\x16", CTRL))
        self.assertIsNone(resolve(K.Key_V.value, CTRL, "\x16", context="guide"))


class FieldKeymapTests(unittest.TestCase):
    """2.9.3 (the owner: "ctrl a and click to change cursor place do not work"): where text is
    typed, ⌘/Ctrl+A, C and X are the field's, and an arrow says how it moves a caret."""

    def test_select_all_copy_and_cut_where_text_is_typed(self):
        for resolve_in in (opened, library, subtitles):
            self.assertEqual(resolve_in(K.Key_A, "\x01", CTRL), (Action.SELECT_ALL, ""))
            self.assertEqual(resolve_in(K.Key_C, "\x03", CTRL), (Action.COPY, ""))
            self.assertEqual(resolve_in(K.Key_X, "\x18", CTRL), (Action.CUT, ""))
        self.assertIsNone(closed(K.Key_C, "\x03", CTRL))  # the player types nothing
        self.assertEqual(closed(K.Key_A, "a"), (Action.PICTURE, ""))  # A still the picture's

    def test_an_arrow_says_how_it_moves_the_caret(self):
        def mac(key, mods):
            return resolve(int(key), mods, "", context="drawer", platform="darwin")

        def other(key, mods):
            return resolve(int(key), mods, "", context="library", platform="win32")

        self.assertEqual(mac(K.Key_Left, SHIFT | KEYPAD), (Action.NAV_LEFT, "select"))
        self.assertEqual(mac(K.Key_Left, ALT), (Action.NAV_LEFT, "word"))
        self.assertEqual(mac(K.Key_Right, CTRL | SHIFT), (Action.NAV_RIGHT, "select line"))
        self.assertEqual(other(K.Key_Right, CTRL), (Action.NAV_RIGHT, "word"))
        self.assertEqual(other(K.Key_End, SHIFT), (Action.NAV_END, "select"))
        self.assertEqual(subtitles(K.Key_Home), (Action.NAV_HOME, ""))
        self.assertEqual(opened(K.Key_End), (Action.NAV_END, ""))

    def test_delete_deletes_forward_where_it_isnt_the_lists(self):
        self.assertEqual(library(K.Key_Delete, "\x7f"), (Action.NAV_DELETE, ""))
        self.assertEqual(subtitles(K.Key_Delete, "\x7f"), (Action.NAV_DELETE, ""))
        self.assertEqual(opened(K.Key_Delete, "\x7f"), (Action.FORGET, ""))  # the list's

    def test_the_shortcuts_every_screen_has_still_work(self):
        self.assertEqual(subtitles(K.Key_F, "", CTRL), (Action.SEARCH, ""))
        self.assertEqual(subtitles(K.Key_F11), (Action.FULLSCREEN, ""))
        self.assertEqual(subtitles(K.Key_MediaTogglePlayPause), (Action.PLAY_PAUSE, ""))
        self.assertIsNone(subtitles(K.Key_P, "", CTRL))  # no picture-in-picture from here


class ShortcutTableTests(unittest.TestCase):
    """Help → Keyboard Shortcuts lists SHORTCUTS: every key there resolves in its context."""

    def test_alternatives_and_ranges_expand_to_single_keys(self):
        self.assertEqual(shortcut_keys("Up, Down"), ["Up", "Down"])
        self.assertEqual(shortcut_keys("/, Ctrl+F"), ["/", "Ctrl+F"])
        self.assertEqual(shortcut_keys("Ctrl+,"), ["Ctrl+,"])
        self.assertEqual(shortcut_keys("0…9"), [str(d) for d in range(10)])
        self.assertEqual(len(shortcut_keys("A…Z")), 26)

    def test_the_table_has_a_titled_section_per_context(self):
        self.assertEqual(list(SHORTCUTS), list(SHORTCUT_TITLES))
        self.assertEqual(set(SHORTCUTS) - {"menu"}, set(CONTEXTS))
        for rows in SHORTCUTS.values():
            self.assertTrue(rows)
            for keys, what in rows:
                self.assertTrue(keys and what)

    def test_every_listed_key_resolves_in_its_context(self):
        # The menu's keys are checked against the window's menus (test_tv_window).
        for context, rows in SHORTCUTS.items():
            if context == "menu":
                continue
            for keys, what in rows:
                for key in shortcut_keys(keys):
                    with self.subTest(context=context, key=key, what=what):
                        self.assertIsNotNone(resolve_text(key, context))

    def test_menu_keys_are_never_claimed_by_a_screen(self):
        # resolve() claims a key before any menu shortcut (ShortcutOverride): a menu row the
        # keymap also resolves would never reach its menu entry (the Ctrl+F clash).
        for keys, what in SHORTCUTS["menu"]:
            for key in shortcut_keys(keys):
                for context in CONTEXTS:
                    with self.subTest(key=key, what=what, context=context):
                        self.assertIsNone(resolve_text(key, context))

    def test_search_is_ctrl_f_everywhere_and_fullscreen_lists_its_three_keys(self):
        rows = {
            (context, what): keys
            for context, entries in SHORTCUTS.items()
            for keys, what in entries
        }
        for context in ("player", "drawer", "guide", "library"):
            self.assertEqual(rows[(context, "Search")], "Ctrl+F", context)
        self.assertEqual(rows[("player", "Fullscreen")], "F, F11, Ctrl+Meta+F")
