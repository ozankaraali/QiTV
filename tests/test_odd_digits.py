"""A provider's "number" that is none: "²" and "①" pass `str.isdigit`, and `int` refuses them.

2026-12-06: fixed for the third time (an STB portal's episode string, a file name's place in
its folder, and here a TMDB id, a channel's number and a season's key, each of which failed
its whole list). Product code asks `str.isdecimal`, which says yes only to what `int` reads;
the audit keeps `isdigit` out.
"""

from functools import partial
from pathlib import Path
import re
import unittest

from services import film_relay, tmdb, workers
from services.captions.streaming import translate_times
from services.catalog import format_xtream_episodes, normalize_seasons
from services.provider_api import xtream_stream_url
from ui.library.series_view import episode_duration

ROOT = Path(__file__).resolve().parent.parent
ODD = "²"  # a digit to `str.isdigit`, no number to `int`


class AuditTests(unittest.TestCase):
    def test_product_code_never_asks_isdigit(self):
        asked = []
        product = [
            ROOT / "main.py",
            *(ROOT / "services").rglob("*.py"),
            *(ROOT / "ui").rglob("*.py"),
        ]
        for path in product:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"\.isdigit\(", line):
                    asked.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(asked, [], "str.isdigit accepts '²', which int refuses: ask isdecimal")


class OddDigitTests(unittest.TestCase):
    def test_a_tmdb_id_that_is_no_number_is_none(self):
        self.assertEqual(workers._tmdb_of({"tmdb": ODD}), "")
        self.assertEqual(workers._tmdb_of({"tmdb_id": "12"}), "12")

    def test_a_film_with_odd_numbers_is_still_listed(self):
        address = partial(xtream_stream_url, "http://p:8", "movie", "u", "pw")
        film = {"stream_id": 8, "name": "Film", "tmdb": ODD, "added": ODD}
        item = workers._xtream_item(film, "vod", address, "ts", 1)
        self.assertEqual(item["name"], "Film")
        self.assertNotIn("tmdb", item)
        self.assertNotIn("added", item)

    def test_a_season_with_an_odd_id_takes_its_names_number(self):
        [season] = normalize_seasons("Show", [{"id": ODD, "name": "Season 4"}])
        self.assertEqual(season["number"], "4")

    def test_an_episode_with_an_odd_number_takes_its_titles(self):
        season = {"episodes": [{"id": 5, "episode_num": ODD, "title": "Episode 3"}]}
        [episode] = format_xtream_episodes(season, "http://p:8", "mkv", "u", "pw")
        self.assertEqual(episode["number"], "3")

    def test_a_content_range_with_odd_digits_names_no_span(self):
        self.assertEqual(film_relay._content_range(f"bytes {ODD}-5/10"), (None, None, 10))
        self.assertEqual(film_relay._content_range(f"bytes 0-5/{ODD}"), (0, 6, None))

    def test_an_odd_duration_is_unknown(self):
        self.assertEqual(episode_duration({"duration": ODD}), "")
        self.assertEqual(episode_duration({"info": {"duration_secs": ODD}}), "")
        self.assertEqual(episode_duration({"duration": f"{ODD}:10"}), "")

    def test_an_odd_year_is_unknown(self):
        self.assertIsNone(tmdb._year_of({"release_date": f"{ODD * 4}-01-01"}))
        self.assertEqual(tmdb._year_of({"release_date": "2026-01-01"}), 2026)

    def test_an_odd_thread_count_is_dropped(self):
        self.assertEqual(translate_times({ODD: 1.0, "4": 2.0}), {"4": 2.0})


if __name__ == "__main__":
    unittest.main()
