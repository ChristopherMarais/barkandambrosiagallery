"""
Comprehensive tests for History (/game/history/) across all 8 game modes and the Today (default),
This month, This year, and All time period filters without the Streak button.
"""
import zoneinfo
from datetime import date, datetime, time, timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import game_levels
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.middleware import TIMEZONE_COOKIE
from beetlesgallery.beetles_app.models import GameRound
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.orient_game_models import OrientGameAnswer
from beetlesgallery.beetles_app.test_game_history_filters import HistoryFilterCase
from beetlesgallery.beetles_app.test_game_history_round_wording import words
from beetlesgallery.beetles_app.test_game_visual_ux_polish import _SummaryInteractiveFinder


class AllModesHistoryCase(HistoryFilterCase):
    def setUp(self):
        super().setUp()
        timezone.deactivate()
        self.addCleanup(timezone.deactivate)
        self._seq = 0

    def _next_seq(self):
        self._seq += 1
        return self._seq

    def orient_answer(
        self,
        *,
        choice="dorsal",
        expected="dorsal",
        kind=OrientGameAnswer.Kind.CHECK,
        correct=True,
        points=2.0,
        when=None,
        beetle=None,
    ):
        return OrientGameAnswer.objects.create(
            player=self.user,
            beetle=beetle or self.roi(self.t_affinis),
            kind=kind,
            expected=expected,
            choice=choice,
            correct=correct,
            points=points,
            answered_at=when or timezone.now(),
        )

    def morph_locate_answer(
        self,
        *,
        body_part="pronotum",
        choice=MorphGameAnswer.Choice.MATCH,
        right=True,
        pin_hit=True,
        points=5.0,
        when=None,
        shown=None,
    ):
        seq = self._next_seq()
        return MorphGameAnswer.objects.create(
            player=self.user,
            question=f"ml-{seq}",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.SETTLED if right is not None else MorphGameAnswer.Kind.REAL,
            subject="species:1",
            body_part=body_part,
            beetle_id=str(self.a.id),
            shown=shown if shown is not None else {"body_part_display": body_part},
            choice=choice,
            right=right,
            pin_hit=pin_hit,
            points=points,
            answered_at=when or timezone.now(),
        )

    def morph_pair_answer(
        self,
        *,
        body_part="pronotum",
        char_label="shape",
        recorded_state="quadrate",
        choice=MorphGameAnswer.Choice.MATCH,
        right=True,
        points=20.0,
        when=None,
    ):
        seq = self._next_seq()
        return MorphGameAnswer.objects.create(
            player=self.user,
            question=f"mp-{seq}",
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            kind=MorphGameAnswer.Kind.SURE,
            subject="species:1",
            body_part=body_part,
            shown={
                "body_part_display": body_part,
                "character_label": char_label,
                "recorded_state": recorded_state,
            },
            choice=choice,
            right=right,
            points=points,
            answered_at=when or timezone.now(),
        )

    def fact_answer(
        self,
        *,
        section="hosts",
        source_shown=True,
        choice=FactGameAnswer.Choice.YES,
        proof=True,
        right=True,
        points=45.0,
        when=None,
    ):
        seq = self._next_seq()
        return FactGameAnswer.objects.create(
            player=self.user,
            question=f"fq-{seq}",
            round=1 if source_shown else 2,
            source_shown=source_shown,
            kind=FactGameAnswer.Kind.SETTLED if proof is not None else FactGameAnswer.Kind.REAL,
            subject="species:1",
            section=section,
            predicate="has_host",
            source_id="src:1",
            choice=choice,
            proof=proof,
            right=right,
            points=points,
            answered_at=when or timezone.now(),
        )


class TimePeriodFilterTests(AllModesHistoryCase):
    def test_default_is_today_and_excludes_older_sessions(self):
        now = timezone.now()
        today_rnd = self.session(["classify"], when=now)
        self.session(["classify"], when=now - timedelta(days=5))

        res = self.history()
        self.assertEqual(res.context["window"]["key"], "today")
        self.assertEqual([r.id for r in res.context["sessions"]], [today_rnd.id])
        page = res.content.decode()
        self.assertIn(">Today</h2>", page)

    def test_period_filters_today_month_year_all_time_boundaries(self):
        # Pin local date to mid-year (2026-06-15) so Today / This month / This year / Last year are all distinct
        pinned = date(2026, 6, 15)
        tz = timezone.get_current_timezone()

        def at(y, m, d, hour=12):
            return timezone.make_aware(datetime(y, m, d, hour, 0), tz)

        s_today = self.session(["classify"], when=at(2026, 6, 15))
        s_month = self.session(["classify"], when=at(2026, 6, 2))
        s_year = self.session(["classify"], when=at(2026, 2, 10))
        s_old = self.session(["classify"], when=at(2025, 11, 20))

        with mock.patch("beetlesgallery.beetles_app.game_history_filters.timezone.localdate", return_value=pinned):
            res_today = self.history()
            self.assertEqual([r.id for r in res_today.context["sessions"]], [s_today.id])

            res_month = self.history("?day=month")
            self.assertEqual([r.id for r in res_month.context["sessions"]], [s_today.id, s_month.id])
            self.assertIn(">This month</h2>", res_month.content.decode())

            res_year = self.history("?day=year")
            self.assertEqual([r.id for r in res_year.context["sessions"]], [s_today.id, s_month.id, s_year.id])
            self.assertIn(">This year</h2>", res_year.content.decode())

            res_all = self.history("?day=all")
            self.assertEqual([r.id for r in res_all.context["sessions"]], [s_today.id, s_month.id, s_year.id, s_old.id])
            self.assertIsNone(res_all.context["window"])
            self.assertIsNone(res_all.context["summary"])

    def test_timezone_awareness_for_default_today_and_month_filters(self):
        tz = zoneinfo.ZoneInfo("Pacific/Kiritimati")  # UTC+14
        self.client.cookies[TIMEZONE_COOKIE] = "Pacific/Kiritimati"
        local_today = timezone.now().astimezone(tz).date()
        midnight = datetime.combine(local_today, time.min, tzinfo=tz)
        before_midnight = self.session(["pair"], when=midnight - timedelta(minutes=2))
        after_midnight = self.session(["pair"], when=midnight + timedelta(minutes=2))

        res = self.history()
        self.assertEqual([r.id for r in res.context["sessions"]], [after_midnight.id])
        self.assertNotIn(before_midnight.id, [r.id for r in res.context["sessions"]])

    def test_streak_button_removed_from_desktop_and_mobile_controls(self):
        for query in ("", "?day=month", "?day=year", "?day=all", "?day=streak"):
            with self.subTest(query=query):
                html = self.history(query).content.decode()
                day_nav = html[html.index('data-testid="day-filter"'):html.index("</nav>", html.index('data-testid="day-filter"'))]
                day_sel = html[html.index('data-testid="day-filter-select"'):html.index("</select>", html.index('data-testid="day-filter-select"'))]
                self.assertNotIn("Streak", day_nav)
                self.assertNotIn("Streak", day_sel)
                self.assertNotIn("day=streak", day_nav)
                self.assertNotIn("day=streak", day_sel)
                # Exact four options in canonical order
                labels = ["Today", "This month", "This year", "All time"]
                nav_positions = [day_nav.index(label) for label in labels]
                sel_positions = [day_sel.index(label) for label in labels]
                self.assertEqual(nav_positions, sorted(nav_positions))
                self.assertEqual(sel_positions, sorted(sel_positions))

    def test_empty_state_wording_for_every_time_period(self):
        day = (timezone.localdate() - timedelta(days=2)).isoformat()
        cases = [
            ("", "Nothing here yet today. Rounds you play will appear here."),
            ("?day=month", "Nothing here yet this month. Rounds you play will appear here."),
            ("?day=year", "Nothing here yet this year. Rounds you play will appear here."),
            (f"?day={day}", "Nothing here yet on this day. Rounds you play will appear here."),
            ("?day=all", "No sessions yet. Each round you play will appear here."),
            ("?game=orient&day=all", "Nothing here yet for Aspect. Rounds you play will appear here."),
            ("?game=orient&day=month", "Nothing here yet for Aspect this month. Rounds you play will appear here."),
        ]
        for query, expected_copy in cases:
            with self.subTest(query=query):
                html = self.history(query).content.decode()
                self.assertIn(expected_copy, html)

    def test_pager_preserves_month_year_and_all_time_filters(self):
        pinned = date(2026, 6, 25)
        tz = timezone.get_current_timezone()
        base = timezone.make_aware(datetime(2026, 6, 25, 18, 0), tz)
        # 21 distinct sessions spaced 2 hours apart inside June 2026
        for i in range(21):
            self.orient_answer(when=base - timedelta(hours=i * 2))

        with mock.patch("beetlesgallery.beetles_app.game_history_filters.timezone.localdate", return_value=pinned):
            for day_q in ("month", "year", "all"):
                with self.subTest(day=day_q):
                    html = self.history(f"?game=orient&day={day_q}").content.decode()
                    self.assertIn(f"game=orient&amp;day={day_q}&amp;page=2", html)
                    page2 = self.history(f"?game=orient&day={day_q}&page=2")
                    self.assertEqual(len(page2.context["sessions"]), 1)
                    self.assertIn(f"game=orient&amp;day={day_q}&amp;page=1", page2.content.decode())


class AllEightModesFilterTests(AllModesHistoryCase):
    def test_all_eight_modes_appear_in_desktop_and_mobile_filters_in_canonical_order(self):
        html = self.history().content.decode()
        nav = html[html.index('data-testid="game-filter"'):html.index("</nav>", html.index('data-testid="game-filter"'))]
        sel = html[html.index('data-testid="game-filter-select"'):html.index("</select>", html.index('data-testid="game-filter-select"'))]
        expected_names = ["All", *[name for _, name, *_ in game_levels.ALL_GAME_MODES]]
        self.assertEqual([nav.index(name) for name in expected_names], sorted(nav.index(name) for name in expected_names))
        self.assertEqual([sel.index(name) for name in expected_names], sorted(sel.index(name) for name in expected_names))

    def test_orientation_filter_verdicts_points_skips_and_summary(self):
        base = timezone.now().replace(microsecond=0)
        first = self.orient_answer(choice="dorsal", expected="dorsal", correct=True, points=2.0, when=base)
        self.orient_answer(choice="lateral", expected="dorsal", correct=False, points=-4.5, when=base + timedelta(seconds=10))
        self.orient_answer(choice="ventral", expected="", kind=OrientGameAnswer.Kind.OPEN, correct=None, points=1.0, when=base + timedelta(seconds=20))
        self.orient_answer(choice="unclear", expected="", kind=OrientGameAnswer.Kind.OPEN, correct=None, points=0.0, when=base + timedelta(seconds=30))
        self.orient_answer(choice="skip", expected="", kind=OrientGameAnswer.Kind.OPEN, correct=None, points=0.0, when=base + timedelta(seconds=40))

        res = self.history("?game=orient")
        sessions = list(res.context["sessions"])
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual(s.labelled, 4)  # skip excluded
        self.assertAlmostEqual(s.points, -1.5)
        self.assertEqual(s.games_label, "Aspect")
        expected_review_url = reverse("game_sitting_review", args=["orient", first.pk]) + "?game=orient"
        self.assertEqual(s.review_url, expected_review_url)
        self.assertEqual(
            [(r["verdict"], r["headline"]) for r in s.review_rows],
            [
                ("right", "Dorsal · +2 pts"),
                ("wrong", "Lateral (expected Dorsal) · −4.5 pts"),
                ("none", "Ventral · +1 pt so far"),
                ("none", "Unclear · Not checked yet"),
                ("none", "Skipped · 0 pts"),
            ],
        )
        html = res.content.decode()
        self.assertNotIn('data-testid="session-header-static"', html)
        self.assertIn(f'href="{expected_review_url}"', html)
        self.assertIn('data-testid="game-summary"', html)
        self.assertIn("Aspect all time: 50% accuracy", html)
        self.assertNotIn("rv-pill", html)  # single-mode filter hides pill

    def test_all_skip_non_classic_sitting_is_hidden(self):
        self.orient_answer(choice="skip", expected="", kind=OrientGameAnswer.Kind.OPEN, correct=None, points=0.0)
        res = self.history("?game=orient")
        self.assertEqual(len(res.context["sessions"]), 0)

    def test_morph_locate_filter_and_isolation_from_morph_pair(self):
        base = timezone.now().replace(microsecond=0)
        self.morph_locate_answer(body_part="pronotum", right=True, pin_hit=True, points=5.0, when=base)
        self.morph_locate_answer(body_part="scutellum", right=False, pin_hit=False, points=-5.0, when=base + timedelta(seconds=5))
        self.morph_locate_answer(
            body_part="antennal club",
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            right=True,
            pin_hit=None,
            points=0.5,
            when=base + timedelta(seconds=10),
        )
        self.morph_locate_answer(
            body_part="elytral declivity",
            choice=MorphGameAnswer.Choice.MATCH,
            right=None,
            pin_hit=None,
            points=3.0,
            when=base + timedelta(seconds=15),
        )
        self.morph_locate_answer(
            body_part="head",
            choice=MorphGameAnswer.Choice.SKIP,
            right=None,
            pin_hit=None,
            points=0.0,
            when=base + timedelta(seconds=20),
        )
        # Should NOT leak into morph_locate filter
        self.morph_pair_answer(body_part="frons", right=True, points=20.0, when=base + timedelta(seconds=25))

        res = self.history("?game=morph_locate")
        sessions = list(res.context["sessions"])
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual(s.labelled, 4)
        self.assertEqual(s.games_label, "Morphology Map")
        self.assertEqual(
            [(r["verdict"], r["headline"]) for r in s.review_rows],
            [
                ("right", "Pronotum · +5 pts"),
                ("wrong", "Scutellum · −5 pts"),
                ("right", "Antennal club not visible · +0.5 pts"),
                ("none", "Elytral declivity pin · +3 pts so far"),
                ("none", "Skipped · 0 pts"),
            ],
        )
        html = res.content.decode()
        self.assertIn("Morphology Map all time: 67% accuracy", html)

    def test_morph_pair_filter_and_summary(self):
        base = timezone.now().replace(microsecond=0)
        self.morph_pair_answer(body_part="pronotum", char_label="shape", recorded_state="quadrate", right=True, points=20.0, when=base)
        self.morph_pair_answer(body_part="frons", char_label="surface", recorded_state="concave", right=False, points=-5.0, when=base + timedelta(seconds=10))
        self.morph_pair_answer(body_part="elytra", char_label="", recorded_state="", right=None, points=0.0, when=base + timedelta(seconds=20))
        self.morph_locate_answer(body_part="head", right=True, points=5.0, when=base + timedelta(seconds=30))

        res = self.history("?game=morph_pair")
        sessions = list(res.context["sessions"])
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual(s.labelled, 3)
        self.assertAlmostEqual(s.points, 15.0)
        self.assertEqual(s.games_label, "Morphology Picker")
        self.assertEqual(
            [(r["verdict"], r["headline"]) for r in s.review_rows],
            [
                ("right", "Pronotum shape: quadrate · +20 pts"),
                ("wrong", "Frons surface: concave · −5 pts"),
                ("none", "Elytra · Not checked yet"),
            ],
        )
        html = res.content.decode()
        self.assertIn("Morphology Picker all time: 50% accuracy", html)

    def test_fact_check_filter_reading_recall_no_access_skip_and_summary(self):
        base = timezone.now().replace(microsecond=0)
        self.fact_answer(section="hosts", source_shown=True, proof=True, right=True, points=45.0, when=base)
        self.fact_answer(section="places", source_shown=True, proof=False, right=False, points=-45.0, when=base + timedelta(seconds=5))
        self.fact_answer(section="hosts", source_shown=False, proof=None, right=True, points=12.0, when=base + timedelta(seconds=10))
        self.fact_answer(section="fungi", source_shown=True, proof=None, right=None, points=45.0, when=base + timedelta(seconds=15))
        self.fact_answer(section="size", source_shown=True, choice=FactGameAnswer.Choice.NO_ACCESS, proof=None, right=None, points=0.0, when=base + timedelta(seconds=20))
        self.fact_answer(section="size", source_shown=True, choice=FactGameAnswer.Choice.SKIP, proof=None, right=None, points=0.0, when=base + timedelta(seconds=25))

        res = self.history("?game=source")
        sessions = list(res.context["sessions"])
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual(s.labelled, 4)  # skip and no_access excluded
        self.assertAlmostEqual(s.points, 57.0)
        self.assertEqual(s.games_label, "Fact Check")
        self.assertEqual(
            [(r["verdict"], r["headline"]) for r in s.review_rows],
            [
                ("right", "Host plants · +45 pts"),
                ("wrong", "Distribution · −45 pts"),
                ("right", "Recall (Host plants) · +12 pts"),
                ("none", "Fungi · +45 pts so far"),
                ("none", "Could not open source · 0 pts"),
                ("none", "Skipped · 0 pts"),
            ],
        )
        html = res.content.decode()
        self.assertIn("Fact Check all time: 50% accuracy", html)


class UnifiedGroupingAndInterleavingTests(AllModesHistoryCase):
    def test_mixed_sitting_interleaves_classic_and_all_four_new_modes_chronologically(self):
        # Pin a past mid-day date in default timezone so timestamps are always in the past and never cross midnight
        pinned = date(2025, 6, 15)
        tz = timezone.get_default_timezone()
        base = timezone.make_aware(datetime.combine(pinned, time(12, 0)), tz)

        # Classic round finished at 12:00:00, with 1 Naming answer at 12:00:00
        rnd = self.session(["classify"], when=base, points=10.0)
        GameRound.objects.filter(pk=rnd.pk).update(started_at=base - timedelta(seconds=45))
        # Interleave all 4 new modes inside [base - 1 min, base + 2 min]
        self.orient_answer(choice="dorsal", expected="dorsal", correct=True, points=2.0, when=base - timedelta(seconds=30))
        self.morph_locate_answer(body_part="pronotum", right=True, pin_hit=True, points=5.0, when=base + timedelta(seconds=15))
        self.morph_pair_answer(body_part="frons", char_label="", recorded_state="flat", right=True, points=20.0, when=base + timedelta(seconds=45))
        self.fact_answer(section="hosts", proof=True, right=True, points=45.0, when=base + timedelta(seconds=75))

        with mock.patch("beetlesgallery.beetles_app.game_history_filters.timezone.localdate", return_value=pinned):
            res = self.history()
        sessions = list(res.context["sessions"])
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual(s.id, rnd.id)
        self.assertEqual(s.review_url, reverse("game_round_review", args=[rnd.id]))
        self.assertEqual(s.labelled, 5)
        self.assertAlmostEqual(s.points, 82.0)
        self.assertEqual(s.games_label, "5 game types")
        # Interleaved chronologically: Aspect (-30s), Naming (0s), Morphology Map (+15s), Morphology Picker (+45s), Fact Check (+75s)
        self.assertEqual(
            [r["game"] for r in s.review_rows],
            ["Aspect", "Naming", "Morphology Map", "Morphology Picker", "Fact Check"],
        )
        # Today summary reflects all 5 rounds and 82 pts across all modes
        self.assertEqual(res.context["summary"]["beetles"], 5)
        self.assertAlmostEqual(res.context["summary"]["points"], 82.0)
        html = res.content.decode()
        for pill in ("Aspect", "Naming", "Morphology Map", "Morphology Picker", "Fact Check"):
            self.assertIn(f'<span class="rv-pill">{pill}</span>', html)

    def test_standalone_sittings_group_by_30_minute_gap_and_calendar_day(self):
        tz = timezone.get_current_timezone()
        today = timezone.localdate()
        # Sitting 1 (today 10:00 + 10:15 -> same sitting, 2 game types)
        self.orient_answer(when=timezone.make_aware(datetime.combine(today, time(10, 0)), tz), points=2.0)
        self.morph_locate_answer(when=timezone.make_aware(datetime.combine(today, time(10, 15)), tz), points=5.0)
        # Sitting 2 (today 11:00 -> > 30 min gap -> separate sitting)
        self.fact_answer(when=timezone.make_aware(datetime.combine(today, time(11, 0)), tz), points=45.0)
        # Sitting 3 (yesterday 23:55 -> different calendar day even if <= 30 min from 00:05)
        yesterday = today - timedelta(days=1)
        self.orient_answer(when=timezone.make_aware(datetime.combine(yesterday, time(23, 55)), tz), points=2.0)
        self.orient_answer(when=timezone.make_aware(datetime.combine(today, time(0, 5)), tz), points=2.0)

        res_all = self.history("?day=all")
        sessions = list(res_all.context["sessions"])
        self.assertEqual(len(sessions), 4)
        self.assertEqual(
            [(s.labelled, s.games_label) for s in sessions],
            [
                (1, "Fact Check"),
                (2, "2 game types"),
                (1, "Aspect"),
                (1, "Aspect"),
            ],
        )

    def test_standalone_session_over_ten_rounds_expands_cleanly_with_details(self):
        pinned = date(2025, 6, 15)
        tz = timezone.get_current_timezone()
        base = timezone.make_aware(datetime.combine(pinned, time(14, 0)), tz)
        for i in range(12):
            self.orient_answer(choice="dorsal", expected="dorsal", correct=True, points=2.0, when=base + timedelta(seconds=i * 5))

        with mock.patch("beetlesgallery.beetles_app.game_history_filters.timezone.localdate", return_value=pinned):
            res = self.history("?game=orient")
        sessions = list(res.context["sessions"])
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual(len(s.review_rows), 10)
        self.assertEqual(len(s.extra_rows), 2)
        self.assertEqual(s.more_rounds, 2)

        html = res.content.decode()
        self.assertEqual(html.count('data-testid="round-row"'), 10)
        self.assertEqual(html.count('data-testid="extra-round-row"'), 2)
        self.assertIn('data-testid="more-rounds-details"', html)
        self.assertIn("Show +2 more rounds in this session", words(html).replace("+ ", "+"))
        # Accessibility guard: zero interactive children inside <summary>
        finder = _SummaryInteractiveFinder()
        finder.feed(html)
        self.assertEqual(finder.violations, [])

    def test_rendered_history_has_zero_prose_dashes(self):
        pinned = date(2025, 6, 15)
        tz = timezone.get_current_timezone()
        base = timezone.make_aware(datetime.combine(pinned, time(13, 0)), tz)
        rnd = self.session(["classify"], when=base, points=10.0)
        GameRound.objects.filter(pk=rnd.pk).update(started_at=base - timedelta(seconds=30))
        self.orient_answer(choice="lateral", expected="dorsal", correct=False, points=-4.5, when=base + timedelta(seconds=10))
        self.morph_locate_answer(body_part="pronotum", right=True, points=5.0, when=base + timedelta(seconds=20))
        self.morph_pair_answer(body_part="frons", right=False, points=-5.0, when=base + timedelta(seconds=30))
        self.fact_answer(section="hosts", proof=True, right=True, points=45.0, when=base + timedelta(seconds=40))

        with mock.patch("beetlesgallery.beetles_app.game_history_filters.timezone.localdate", return_value=pinned):
            for query in ("", "?day=month", "?day=year", "?day=all", "?game=orient", "?game=morph_locate", "?game=morph_pair", "?game=source"):
                with self.subTest(query=query):
                    html = self.history(query).content.decode()
                    main = html[html.index('<div id="game-history"'):html.index("</main>") if "</main>" in html else len(html)]
                    self.assertNotIn("\u2014", main)
                    self.assertNotIn("&mdash;", main)
                    self.assertNotIn("\u2013", main)
                    self.assertNotIn("&ndash;", main)
                    self.assertNotRegex(main, r">\s*[^<]* - [^<]*<")

    def test_tilted_orientation_partial_credit_and_morph_pin_review_in_history(self):
        base = timezone.now().replace(microsecond=0)
        # Exact compound tilted match, 50% partial credit (correct=True), 33% partial credit (correct=None), open tilted
        self.orient_answer(choice="dorsal+lateral", expected="dorsal+lateral", correct=True, points=2.0, when=base)
        self.orient_answer(choice="dorsal+lateral", expected="dorsal", correct=True, points=1.0, when=base + timedelta(seconds=5))
        self.orient_answer(choice="dorsal", expected="dorsal+lateral+posterior", correct=None, points=0.67, when=base + timedelta(seconds=10))
        self.orient_answer(choice="dorsal+lateral+posterior", expected="", kind=OrientGameAnswer.Kind.OPEN, correct=None, points=1.0, when=base + timedelta(seconds=15))

        res_orient = self.history("?game=orient")
        orient_rows = list(res_orient.context["sessions"])[0].review_rows
        self.assertEqual(
            [(r["verdict"], r["headline"]) for r in orient_rows],
            [
                ("right", "Tilted: Dorsal + Lateral · +2 pts"),
                ("partly", "Tilted: Dorsal + Lateral (partial · Dorsal) · +1 pt"),
                ("partly", "Dorsal (partial · Tilted: Dorsal + Lateral + Posterior) · +0.7 pts"),
                ("none", "Tilted: Dorsal + Lateral + Posterior · +1 pt so far"),
            ],
        )

        # Morphology Map pin_review answers (checked right, checked wrong, open review)
        self.morph_locate_answer(
            body_part="pronotum",
            right=True,
            pin_hit=True,
            points=5.0,
            when=base + timedelta(seconds=20),
            shown={"mode": "pin_review", "body_part_display": "pronotum", "chosen_slot": 0},
        )
        self.morph_locate_answer(
            body_part="scutellum",
            right=False,
            pin_hit=False,
            points=-5.0,
            when=base + timedelta(seconds=25),
            shown={"mode": "pin_review", "body_part_display": "scutellum", "chosen_slot": 1},
        )
        self.morph_locate_answer(
            body_part="frons",
            right=None,
            pin_hit=None,
            points=3.0,
            when=base + timedelta(seconds=30),
            shown={"mode": "pin_review", "body_part_display": "frons", "chosen_slot": 2},
        )

        res_morph = self.history("?game=morph_locate")
        morph_rows = list(res_morph.context["sessions"])[0].review_rows
        self.assertEqual(
            [(r["verdict"], r["headline"]) for r in morph_rows],
            [
                ("right", "Pronotum pin review · +5 pts"),
                ("wrong", "Scutellum pin review · −5 pts"),
                ("none", "Frons pin review · +3 pts so far"),
            ],
        )
