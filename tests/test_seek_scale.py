"""The seek bar's scale model: which scales are offered and what range each draws."""

import unittest

from ui.overlays.seek_scale import (
    Scale,
    ScaleState,
    Span,
    View,
    programme_at,
    round_ticks,
    tick_step,
)

FILM = Span(-4_800.0, 3_300.0, "The Long Harbour")  # 2 h 15 m, ends 55 min past live
DAY = (0.0 - 86_400.0, 0.0)  # a 24 h server window, live edge at 0


class SeekScaleTests(unittest.TestCase):
    def test_offers_programme_hours_and_all_with_a_guide(self):
        f = ScaleState().frame(*DAY, -4_140.0, [FILM], frozen=False)
        self.assertEqual(f.offered, (Scale.PROGRAMME, Scale.HOURS, Scale.ALL))
        self.assertEqual(f.scale, Scale.PROGRAMME)
        self.assertEqual(f.view, View(-4_800.0, 3_300.0, 0.0))

    def test_without_a_guide_three_hours_is_the_default(self):
        f = ScaleState().frame(*DAY, -4_140.0, [], frozen=False)
        self.assertEqual(f.offered, (Scale.HOURS, Scale.ALL))
        self.assertEqual(f.view, View(-10_800.0, 0.0, 0.0))

    def test_a_short_timeline_offers_all_alone(self):  # 1 h buffer, no window
        f = ScaleState().frame(-3_600.0, 0.0, -60.0, [FILM], frozen=False)
        self.assertEqual(f.offered, (Scale.ALL,))

    def test_fillers_and_placeholders_are_no_programme(self):  # 5 min and 6 h entries
        spans = [Span(-4_300.0, -4_000.0, "Trailer"), Span(-20_000.0, 1_600.0, "Morning Quay")]
        self.assertIsNone(programme_at(spans, -4_140.0))

    def test_three_hours_moves_to_where_a_seek_lands_and_not_while_frozen(self):
        s = ScaleState()
        s.choose(Scale.HOURS)
        moved = View(-45_400.0, -34_600.0, -34_600.0)
        self.assertEqual(s.frame(*DAY, -40_000.0, [], frozen=False).view, moved)
        self.assertEqual(s.frame(*DAY, -20_000.0, [], frozen=True).view, moved)
        again = View(-25_400.0, -14_600.0, -14_600.0)
        self.assertEqual(s.frame(*DAY, -20_000.0, [], frozen=False).view, again)

    def test_three_hours_clips_to_the_timeline(self):
        s = ScaleState()
        s.choose(Scale.HOURS)
        f = s.frame(*DAY, -86_000.0, [], frozen=False)
        self.assertEqual(f.view, View(-86_400.0, -75_600.0, -75_600.0))

    def test_a_chosen_programme_without_a_guide_shows_three_hours_and_comes_back(self):
        s = ScaleState()
        s.choose(Scale.PROGRAMME)
        self.assertEqual(s.frame(*DAY, -60_000.0, [FILM], frozen=False).scale, Scale.HOURS)
        self.assertEqual(s.frame(*DAY, -4_000.0, [FILM], frozen=False).scale, Scale.PROGRAMME)

    def test_step_cycles_through_what_is_offered(self):
        s = ScaleState()
        offered = (Scale.PROGRAMME, Scale.HOURS, Scale.ALL)
        self.assertEqual(
            [s.step(offered) for _ in range(3)], [Scale.HOURS, Scale.ALL, Scale.PROGRAMME]
        )

    def test_reset_forgets_the_choice(self):
        s = ScaleState()
        s.choose(Scale.ALL)
        s.reset()
        self.assertEqual(s.frame(*DAY, -4_140.0, [FILM], frozen=False).scale, Scale.PROGRAMME)

    def test_hours_view_with_parts_stays_inside_the_timeline(self):  # a 2 h kept buffer
        f = ScaleState().frame(-7_200.0, 0.0, -7_000.0, [], frozen=False)
        self.assertEqual(f.offered, (Scale.ALL,))
        self.assertGreater(f.view.end, f.view.start)

    def test_unix_second_timelines_work_the_same(self):
        base = 1_764_000_000.0
        spans = [Span(base - 4_800, base + 3_300, "x")]
        f = ScaleState().frame(base - 86_400, base, base - 4_140, spans, frozen=False)
        self.assertEqual(f.view, View(base - 4_800, base + 3_300, base))

    def test_round_ticks_and_step(self):
        self.assertEqual(tick_step(10_800.0), 1_800.0)
        self.assertEqual(tick_step(86_400.0), 10_800.0)
        self.assertEqual(
            round_ticks(0.0, 3_600.0, 1_000.0, 900.0), [800.0, 1_700.0, 2_600.0, 3_500.0]
        )

    def test_frozen_programme_keeps_the_last_span(self):
        s = ScaleState()
        s.frame(*DAY, -4_140.0, [FILM], frozen=False)
        f = s.frame(*DAY, -50_000.0, [FILM], frozen=True)
        self.assertEqual(f.scale, Scale.PROGRAMME)
        self.assertEqual(f.view, View(-4_800.0, 3_300.0, 0.0))

    def test_following_live_keeps_no_anchor(self):
        s = ScaleState()
        s.choose(Scale.HOURS)
        s.frame(*DAY, -40_000.0, [], frozen=False)
        self.assertEqual(s.frame(*DAY, -100.0, [], frozen=False).view, View(-10_800.0, 0.0, 0.0))
        self.assertEqual(s.frame(*DAY, -20_000.0, [], frozen=True).view, View(-10_800.0, 0.0, 0.0))

    def test_a_frozen_programme_the_timeline_slid_past_is_dropped(self):
        # Paused while the buffer evicted its oldest: the timeline starts after the film ended.
        s = ScaleState()
        s.frame(*DAY, -4_140.0, [FILM], frozen=False)
        f = s.frame(4_000.0, 90_400.0, 5_000.0, [FILM], frozen=True)
        self.assertIsNone(f.programme)
        self.assertEqual(f.offered, (Scale.HOURS, Scale.ALL))
        self.assertEqual(f.view, View(4_000.0, 14_800.0, 14_800.0))

    def test_a_frozen_anchor_the_timeline_slid_past_is_dropped(self):
        s = ScaleState()
        s.choose(Scale.HOURS)
        s.frame(*DAY, -40_000.0, [], frozen=False)  # placed at -45 400 … -34 600
        f = s.frame(-30_000.0, 56_400.0, -20_000.0, [], frozen=True)
        self.assertLessEqual(f.view.start, f.view.end)
        self.assertEqual(f.view, View(-25_400.0, -14_600.0, -14_600.0))

    def test_offers_says_what_frame_offers_and_changes_nothing(self):
        s = ScaleState()
        s.choose(Scale.HOURS)
        offers = s.offers(*DAY, -40_000.0, [FILM], frozen=False)
        self.assertEqual(offers, (Scale.HOURS, Scale.ALL))  # no programme at -40 000
        self.assertEqual(
            s.frame(*DAY, -4_140.0, [FILM], frozen=False).offered,
            s.offers(*DAY, -4_140.0, [FILM], frozen=False),
        )
        # It placed no 3 h window: the frame still places it where the position is.
        f = s.frame(*DAY, -40_000.0, [], frozen=False)
        self.assertEqual(f.view, View(-45_400.0, -34_600.0, -34_600.0))

    def test_a_scale_chosen_while_paused_is_placed_where_the_position_is(self):
        s = ScaleState()
        s.frame(*DAY, -40_000.0, [], frozen=True)  # paused far back, in the default 3 h
        s.choose(Scale.ALL)
        s.frame(*DAY, -40_000.0, [], frozen=True)
        s.choose(Scale.HOURS)  # nothing of this scale to keep yet: placed at the position
        f = s.frame(*DAY, -40_000.0, [], frozen=True)
        self.assertEqual(f.view, View(-45_400.0, -34_600.0, -34_600.0))
        self.assertEqual(s.frame(*DAY, -20_000.0, [], frozen=True).view, f.view)  # then kept

    def test_a_pause_while_following_live_keeps_the_window(self):
        # 2 h 47 min behind live in the trailing 3 h, paused while live moves on 30 min.
        s = ScaleState()
        s.choose(Scale.HOURS)
        drawn = s.frame(*DAY, -10_020.0, [], frozen=False).view
        self.assertEqual(drawn, View(-10_800.0, 0.0, 0.0))
        later = s.frame(-86_400.0 + 1_800.0, 1_800.0, -10_020.0, [], frozen=True).view
        self.assertEqual(later, drawn)

    def test_a_pause_or_drag_near_live_still_keeps_the_trailing_three_hours_fixed(self):
        # 10 min behind live: live moves on 30 min while paused/dragging (position is still
        # within 3 h of the new live edge), yet the frozen view must stay where it was drawn.
        s = ScaleState()
        s.choose(Scale.HOURS)
        drawn = s.frame(*DAY, -600.0, [], frozen=False).view
        self.assertEqual(drawn, View(-10_800.0, 0.0, 0.0))
        later = s.frame(-86_400.0 + 1_800.0, 1_800.0, -600.0, [], frozen=True).view
        self.assertEqual(later, drawn)
        # Once unpaused/released, it resumes trailing live.
        resumed = s.frame(-86_400.0 + 1_800.0, 1_800.0, -600.0, [], frozen=False).view
        self.assertEqual(resumed, View(-9_000.0, 1_800.0, 1_800.0))

    def test_the_default_frame_keeps_the_choice(self):
        s = ScaleState()
        s.choose(Scale.ALL)
        f = s.frame(*DAY, -4_140.0, [FILM], frozen=False, default=True)
        self.assertEqual(f.scale, Scale.PROGRAMME)
        self.assertEqual(f.view, View(-4_800.0, 3_300.0, 0.0))
        self.assertEqual(s.frame(*DAY, -4_140.0, [FILM], frozen=False).scale, Scale.ALL)

    def test_the_programme_is_looked_up_where_asked(self):
        # A seek to the film's start opened 8 s short of it, in the news before: `at` is the
        # point asked; the position stays the position (the 3 h place by it).
        news = Span(-9_000.0, -4_800.0, "Evening News")
        s = ScaleState()
        f = s.frame(*DAY, -4_808.0, [news, FILM], frozen=False, at=-4_800.0)
        self.assertEqual(f.programme, FILM)
        self.assertEqual(f.view, View(-4_800.0, 3_300.0, 0.0))
        offers = s.offers(*DAY, -4_808.0, [news, FILM], frozen=False, at=-4_800.0)
        self.assertEqual(offers, f.offered)
        self.assertEqual(s.frame(*DAY, -4_808.0, [news, FILM], frozen=False).programme, news)


if __name__ == "__main__":
    unittest.main()
