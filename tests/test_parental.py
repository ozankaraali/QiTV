"""Parental controls (2.8): a PIN, hidden groups and channels, locked by default, unlocked for a
while with the PIN; what they protect never reaches the history."""

import unittest

from services.m3u import parse_m3u
from services.parental import Parental, looks_adult
from services.provider_ids import stamp


class FakeConfig:
    def __init__(self):
        self.parental = None
        self.saves = 0

    def save_config(self):
        self.saves += 1


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


NEWS = {"id": "1", "name": "News", "tv_genre_id": "10", "_provider": "P"}
ADULT = {"id": "2", "name": "Late", "tv_genre_id": "66", "_provider": "P"}


class HandEditedTests(unittest.TestCase):  # 2.8 review M8
    def test_wrong_shapes_in_the_settings_are_left_out(self):
        for hidden in (5, "text", [{"kind": "group"}, {"kind": "item", "key": 7}, "x", None]):
            with self.subTest(hidden=hidden):
                config = FakeConfig()
                config.parental = {"version": 1, "hidden": hidden}
                guard = Parental(config)  # no error
                self.assertFalse(guard.protects("live", NEWS))


class ParentalTests(unittest.TestCase):
    def setUp(self):
        self.config, self.clock = FakeConfig(), FakeClock()
        self.guard = Parental(self.config, clock=self.clock)

    def test_without_a_pin_nothing_is_hidden_or_protected(self):
        self.assertFalse(self.guard.has_pin())
        self.assertFalse(self.guard.hide_group("live", "P", "66"))  # a PIN comes first
        self.assertFalse(self.guard.active())
        self.assertFalse(self.guard.protects("live", ADULT))

    def test_a_pin_is_kept_hashed_and_checked(self):
        self.guard.set_pin("1234")
        stored = self.config.parental
        self.assertEqual(stored["version"], 1)
        self.assertNotIn("1234", str(stored))
        self.assertTrue(self.guard.check("1234"))
        self.assertFalse(self.guard.check("4321"))
        self.assertTrue(Parental(self.config, clock=self.clock).check("1234"))  # read back

    def test_a_hidden_group_hides_its_channels_while_locked(self):
        self.guard.set_pin("1234")
        self.assertTrue(self.guard.hide_group("live", "P", "66"))
        self.assertTrue(self.guard.active())
        self.assertTrue(self.guard.hides_group("live", "P", "66"))
        self.assertFalse(self.guard.hides_group("live", "P", "10"))
        self.assertTrue(self.guard.hides_item("live", ADULT))
        self.assertFalse(self.guard.hides_item("live", NEWS))
        self.assertEqual(self.guard.visible("live", [NEWS, ADULT]), [NEWS])

    def test_a_long_list_reads_the_rules_once_and_each_group_once(self):  # 2.8.2
        # All providers froze for 22 s: every channel of every list re-read the settings
        # (the PIN, the hidden entries) and asked its group again.
        self.guard.set_pin("1234")
        self.guard.hide_group("live", "P", "66")
        self.config.parental = dict(self.config.parental, adult=True)
        self.guard._load()
        asked = []
        self.guard.group_title = lambda *key: asked.append(key) or "News"
        reads = []
        data = self.guard._data
        self.guard._data = lambda: reads.append(1) or data()
        many = [dict(NEWS, id=str(i)) for i in range(2000)] + [ADULT]
        self.assertEqual(self.guard.visible("live", many), many[:-1])
        self.assertLessEqual(len(reads), 3)  # not once a channel
        self.assertEqual(asked, [("live", "P", "10")])  # each group's name once

    def test_a_hidden_channel_is_hidden_alone(self):
        self.guard.set_pin("1234")
        self.guard.hide_item("live", NEWS)
        self.assertEqual(self.guard.visible("live", [NEWS, ADULT]), [ADULT])

    def test_unlocked_with_the_pin_everything_shows_for_an_hour(self):
        self.guard.set_pin("1234")
        self.guard.hide_group("live", "P", "66")
        version = self.guard.version
        self.assertFalse(self.guard.unlock("0000"))
        self.assertTrue(self.guard.unlock("1234"))
        self.assertGreater(self.guard.version, version)
        self.assertFalse(self.guard.active())
        self.assertEqual(self.guard.visible("live", [NEWS, ADULT]), [NEWS, ADULT])
        self.assertTrue(self.guard.protects("live", ADULT))  # still kept out of the history
        self.clock.now += 3601
        self.assertTrue(self.guard.active())  # locked again by itself

    def test_lock_now(self):
        self.guard.set_pin("1234")
        self.guard.hide_group("live", "P", "66")
        self.guard.unlock("1234")
        self.guard.lock()
        self.assertTrue(self.guard.active())

    def test_showing_again_and_removing_the_pin(self):
        self.guard.set_pin("1234")
        self.guard.hide_group("live", "P", "66")
        self.assertEqual(len(self.guard.hidden()), 1)
        self.guard.unlock("1234")
        self.assertTrue(self.guard.show_again(self.guard.hidden()[0]["key"]))
        self.assertEqual(self.guard.hidden(), [])
        self.guard.lock()
        self.guard.hide_group("live", "P", "66")
        self.assertFalse(self.guard.clear_pin("0000"))
        self.assertTrue(self.guard.clear_pin("1234"))
        self.assertFalse(self.guard.has_pin())
        self.assertFalse(self.guard.active())

    def test_showing_again_needs_the_pin(self):  # review C1: a child can't undo it
        self.guard.set_pin("1234")
        self.guard.hide_group("live", "P", "66")
        key = self.guard.hidden()[0]["key"]
        self.assertFalse(self.guard.show_again(key))  # locked
        self.assertTrue(self.guard.hides_item("live", ADULT))
        self.guard.unlock("1234")
        self.assertTrue(self.guard.show_again(key))
        self.assertEqual(self.guard.hidden(), [])

    def test_a_title_in_a_group_named_adult_is_told_with_no_pin_or_rule(self):  # 2.8: TMDB
        titles = {"66": "XXX Late", "10": "News"}
        self.guard.group_title = lambda section, provider, gid: titles.get(gid, "")
        self.assertFalse(self.guard.has_pin())
        self.assertTrue(self.guard.in_adult_group("movies", ADULT))
        self.assertFalse(self.guard.in_adult_group("movies", NEWS))
        later = {"id": "3", "name": "Night", "category_id": "88", "_provider": "P"}
        self.assertFalse(self.guard.in_adult_group("movies", later))  # its group not known yet
        titles["88"] = "18+ Films"
        self.assertTrue(self.guard.in_adult_group("movies", later))  # asked again once known
        self.assertFalse(Parental(self.config).in_adult_group("movies", ADULT))  # no names

    def test_the_adult_rule_hides_groups_as_they_come(self):  # review I8
        titles = {"66": "XXX Late", "10": "News"}
        self.guard.group_title = lambda section, provider, gid: titles.get(gid, "")
        self.assertFalse(self.guard.set_adult_rule(True))  # a PIN comes first
        self.guard.set_pin("1234")
        self.assertTrue(self.guard.set_adult_rule(True))
        self.assertTrue(self.guard.active())
        self.assertTrue(self.guard.hides_group("live", "P", "66", title="XXX Late"))
        self.assertFalse(self.guard.hides_group("live", "P", "10", title="News"))
        self.assertEqual(self.guard.visible("live", [NEWS, ADULT]), [NEWS])
        titles["77"] = "Adults only"  # a group the provider adds later
        later = {"id": "3", "name": "Night", "category_id": "77", "_provider": "P"}
        self.assertTrue(self.guard.hides_item("live", later))
        self.assertTrue(self.guard.protects("live", ADULT))  # kept out of the history too
        self.assertFalse(self.guard.set_adult_rule(False))  # locked: only with the PIN
        again = Parental(self.config, clock=self.clock)
        self.assertTrue(again.adult_rule())
        self.guard.unlock("1234")
        self.assertFalse(self.guard.hides_item("live", ADULT))
        self.assertTrue(self.guard.set_adult_rule(False))
        self.assertFalse(self.guard.protects("live", ADULT))

    def test_an_episode_of_a_hidden_series_genre_is_protected(self):  # review I6
        show = {"series_id": "s1", "name": "Show", "category_id": "5", "_provider": "P"}
        episode = {"id": "e1", "name": "Episode 1", "_provider": "P"}
        self.guard.set_pin("1234")
        self.guard.hide_group("series", "P", "5")
        self.assertFalse(self.guard.protects("series", episode))
        self.assertTrue(self.guard.protects_play("series", episode, {"series": show}))
        self.assertFalse(self.guard.protects_play("series", episode, {"series": NEWS}))
        self.assertFalse(self.guard.protects_play("live", ADULT, None))  # nothing live hidden

    def test_groups_that_look_adult(self):
        for title in ("XXX", "Adult Movies", "18+ Channels", "TR: +18", "Erotic"):
            self.assertTrue(looks_adult(title), title)
        for title in ("News", "Sports 18", "Kids", "Documentary"):
            self.assertFalse(looks_adult(title), title)

    def test_adult_in_an_everyday_phrase_is_not(self):  # a cartoon block, a school, a genre
        for title in (
            "Adult swim lessons",
            "US: ADULT SWIM HD",
            "Adult education",
            "Adult learning",
            "Young adult",
            "Young Adult Films",
        ):
            self.assertFalse(looks_adult(title), title)
        for title in ("Adult", "ADULTS ONLY", "TR: ADULT", "Adult | VIP", "For adults"):
            self.assertTrue(looks_adult(title), title)


def playlist(*names, host="list.test"):
    """A playlist's channels named `names`, as its reader makes them (each numbered by its
    place), of the provider "List": by name."""
    lines = ["#EXTM3U"]
    for name in names:
        lines += [f'#EXTINF:-1 group-title="News",{name}', f"http://{host}/{name}.ts"]
    items = parse_m3u("\n".join(lines), categorize=True)["contents"]
    stamp(items, "List")
    return {item["name"]: item for item in items}


BEFORE = ("alpha", "bravo", "charlie", "delta")
AFTER = ("aardvark", *BEFORE)  # the provider added a line above them
OLD_RULE = {  # "charlie" hidden by a QiTV that knew a playlist's channel by its place alone
    "key": "item\x1flive\x1fList\x1f3",
    "kind": "item",
    "section": "live",
    "provider": "List",
    "title": "charlie",
}


class PlaylistChannelTests(unittest.TestCase):
    """A playlist's channel hidden alone stays the hidden one when its list changes: its id is
    its place in the list, so it is known by its address."""

    def setUp(self):
        self.config, self.clock = FakeConfig(), FakeClock()
        self.guard = Parental(self.config, clock=self.clock)
        self.guard.set_pin("1234")

    def restarted(self):
        return Parental(self.config, clock=self.clock)  # the rules read from the config

    def hidden_in(self, channels, guard=None):
        guard = guard or self.guard
        return [name for name, item in channels.items() if guard.hides_item("live", item)]

    def test_it_stays_hidden_when_the_provider_adds_a_line_above_it(self):
        self.assertTrue(self.guard.hide_item("live", playlist(*BEFORE)["charlie"]))
        self.assertEqual(self.hidden_in(playlist(*BEFORE)), ["charlie"])
        self.assertEqual(self.hidden_in(playlist(*AFTER), self.restarted()), ["charlie"])

    def test_it_stays_hidden_when_the_provider_removes_a_line_above_it(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.assertEqual(self.hidden_in(playlist("alpha", "charlie", "delta")), ["charlie"])

    def test_it_is_protected_unlocked_too(self):  # out of the history, locked or not
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.guard.unlock("1234")
        after = playlist(*AFTER)
        self.assertTrue(self.guard.protects("live", after["charlie"]))
        self.assertFalse(self.guard.protects("live", after["bravo"]))

    def test_its_rule_keeps_the_key_an_older_build_hides_by(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        (rule,) = self.config.parental["hidden"]
        self.assertEqual(rule, {**OLD_RULE, "cmd": "http://list.test/charlie.ts"})

    def test_it_shows_again_from_the_list_of_what_is_hidden(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.guard.unlock("1234")
        self.assertTrue(self.guard.show_again(self.guard.hidden()[0]["key"]))
        self.guard.lock()
        self.assertEqual(self.hidden_in(playlist(*AFTER)), [])

    def test_new_links_at_its_place_under_its_name_stay_hidden(self):
        # A new account in every link: no address is the one kept, the list is as it was.
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.assertEqual(self.hidden_in(playlist(*BEFORE, host="other.test")), ["charlie"])

    def test_another_channel_at_its_place_is_not_hidden_for_new_links(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.assertEqual(self.hidden_in(playlist(*AFTER, host="other.test")), [])

    def test_two_names_of_one_stream_are_hidden_together(self):
        channels = playlist(*BEFORE)
        twin = dict(channels["charlie"], id=9, name="charlie HD")
        self.guard.hide_item("live", channels["charlie"])
        self.assertTrue(self.guard.hides_item("live", twin))

    def test_the_same_address_at_another_provider_is_not_hidden(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        other = dict(playlist(*BEFORE)["charlie"], _provider="Other")
        self.assertFalse(self.guard.hides_item("live", other))

    def test_a_second_channel_hidden_at_the_place_of_the_first_keeps_both(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])  # the third
        self.guard.hide_item("live", playlist(*AFTER)["bravo"])  # the third now
        self.assertEqual(self.hidden_in(playlist(*AFTER), self.restarted()), ["bravo", "charlie"])

    def test_each_of_the_two_shows_again_alone(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.guard.hide_item("live", playlist(*AFTER)["bravo"])
        keys = {rule["title"]: rule["key"] for rule in self.guard.hidden()}
        self.assertEqual(len(set(keys.values())), 2)  # Settings lists and removes by them
        self.guard.unlock("1234")
        self.guard.show_again(keys["bravo"])
        self.guard.lock()
        self.assertEqual(self.hidden_in(playlist(*AFTER)), ["charlie"])

    def test_hidden_again_where_it_moved_to_it_is_one_rule(self):
        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.guard.hide_item("live", playlist(*AFTER)["charlie"])
        self.assertEqual([rule["title"] for rule in self.guard.hidden()], ["charlie"])

    def test_a_renamed_provider_keeps_it_hidden(self):
        from services.provider_rename import Renames

        self.guard.hide_item("live", playlist(*BEFORE)["charlie"])
        self.assertTrue(self.guard.rename_providers(Renames({"List": "Lists"})))
        moved = {name: dict(item, _provider="Lists") for name, item in playlist(*AFTER).items()}
        self.assertEqual(self.hidden_in(moved), ["charlie"])

    def test_an_apis_channel_is_hidden_by_its_id_as_before(self):
        # Its address changes with the account; its id is the provider's own.
        news = {"id": 7, "name": "News", "cmd": "http://p.test/live/u/p/7.ts", "_provider": "P"}
        self.guard.hide_item("live", news)
        (rule,) = self.config.parental["hidden"]
        self.assertEqual(
            rule,
            {
                "key": "item\x1flive\x1fP\x1f7",
                "kind": "item",
                "section": "live",
                "provider": "P",
                "title": "News",
            },
        )
        self.assertTrue(
            self.guard.hides_item("live", dict(news, cmd="http://p.test/live/v/q/7.ts"))
        )


class OlderRuleTests(unittest.TestCase):
    """A rule an older QiTV wrote for a playlist's channel, by its place alone: it hides as it
    did until its provider's list is read, and follows the channel it hides in it from then on."""

    def setUp(self):
        self.config, self.clock = FakeConfig(), FakeClock()
        guard = Parental(self.config, clock=self.clock)
        guard.set_pin("1234")
        self.config.parental = dict(self.config.parental, hidden=[dict(OLD_RULE)])
        self.guard = Parental(self.config, clock=self.clock)
        self.config.saves = 0

    def hidden_in(self, channels):
        return [name for name, item in channels.items() if self.guard.hides_item("live", item)]

    def listed(self, channels):
        """The provider's list read while locked, as a browsed catalog does."""
        shown = self.guard.visible("live", list(channels.values()), listed=True)
        return [item["name"] for item in shown]

    def test_it_hides_the_channel_at_its_place(self):
        self.assertEqual(self.hidden_in(playlist(*BEFORE)), ["charlie"])

    def test_it_is_left_out_of_its_list(self):
        self.assertEqual(self.listed(playlist(*BEFORE)), ["alpha", "bravo", "delta"])

    def test_it_follows_its_channel_once_its_list_was_read(self):
        self.listed(playlist(*BEFORE))
        self.assertEqual(self.hidden_in(playlist(*AFTER)), ["charlie"])

    def test_the_rule_keeps_its_key_and_gains_the_address(self):
        self.listed(playlist(*BEFORE))
        self.assertEqual(
            self.config.parental["hidden"], [{**OLD_RULE, "cmd": "http://list.test/charlie.ts"}]
        )

    def test_it_is_saved_once_and_the_lists_read_again(self):
        version = self.guard.version
        self.listed(playlist(*BEFORE))
        self.listed(playlist(*BEFORE))
        self.assertEqual(self.config.saves, 1)
        self.assertGreater(self.guard.version, version)

    def test_a_list_changed_before_it_was_read_keeps_what_the_rule_hides_now(self):
        # The address the rule meant is not known: the channel at its place stays hidden.
        self.listed(playlist(*AFTER))
        self.assertEqual(self.hidden_in(playlist(*AFTER)), ["bravo"])
        self.assertEqual(self.hidden_in(playlist("zulu", *AFTER)), ["bravo"])

    def test_a_copy_kept_in_the_history_gives_it_no_address(self):
        # Kept when the list was another: its place may be another channel's by now.
        stale = dict(playlist(*AFTER)["bravo"])  # the third of a list read before
        self.assertEqual(self.guard.visible("live", [stale]), [])
        self.assertTrue(self.guard.protects("live", stale))
        self.assertEqual(self.config.parental["hidden"], [OLD_RULE])
        self.assertEqual(self.hidden_in(playlist(*BEFORE)), ["charlie"])

    def test_an_apis_channel_at_that_key_gives_it_no_address(self):
        news = {"id": 3, "name": "News", "cmd": "http://p.test/live/u/p/3.ts", "_provider": "List"}
        self.assertEqual(self.guard.visible("live", [news], listed=True), [])
        self.assertEqual(self.config.parental["hidden"], [OLD_RULE])

    def test_nothing_is_read_again_for_each_channel_of_a_long_list(self):
        reads = []
        data = self.guard._data
        self.guard._data = lambda: reads.append(1) or data()
        many = playlist(*(f"c{n}" for n in range(1, 2001)))
        self.assertEqual(len(self.listed(many)), 1999)
        self.assertLessEqual(len(reads), 8)  # the rules and one save, not once a channel


class UnlockAcrossSleepTests(unittest.TestCase):
    """An unlock's hour is over by the time of day too: the clock that measures it stands still
    while the computer sleeps."""

    def setUp(self):
        self.config, self.clock, self.wall = FakeConfig(), FakeClock(), FakeClock()
        self.wall.now = 1_800_000_000.0
        self.guard = Parental(self.config, clock=self.clock, wall=self.wall)
        self.guard.set_pin("1234")
        self.guard.hide_group("live", "P", "66")
        self.guard.unlock("1234")

    def test_it_is_locked_after_a_sleep_longer_than_the_hour(self):
        self.wall.now += 2 * 3600  # asleep: the measuring clock stood still
        self.assertTrue(self.guard.locked())
        self.assertTrue(self.guard.hides_item("live", ADULT))

    def test_nothing_is_left_of_the_unlock_after_that_sleep(self):  # the window's timer asks
        self.wall.now += 2 * 3600
        self.assertEqual(self.guard.unlocked_for(), 0.0)

    def test_a_time_of_day_set_back_never_extends_the_unlock(self):
        self.wall.now -= 5 * 3600
        self.clock.now += 3601  # the hour, awake
        self.assertTrue(self.guard.locked())

    def test_the_unlock_runs_out_at_the_nearer_of_the_two_ends(self):
        self.clock.now += 600
        self.wall.now += 1800  # twenty minutes of them asleep
        self.assertFalse(self.guard.locked())
        self.assertEqual(self.guard.unlocked_for(), 1800.0)

    def test_locking_now_leaves_nothing_of_either(self):
        self.guard.lock()
        self.wall.now -= 5 * 3600  # (a time of day set back unlocks nothing)
        self.assertTrue(self.guard.locked())
        self.assertEqual(self.guard.unlocked_for(), 0.0)

    def test_a_new_pin_locks_whatever_the_time_of_day(self):
        self.guard.set_pin("4321")
        self.wall.now -= 5 * 3600
        self.assertTrue(self.guard.locked())


if __name__ == "__main__":
    unittest.main()
