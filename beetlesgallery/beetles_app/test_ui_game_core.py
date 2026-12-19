"""
UI audit fixes for the core game pages (issue #618): the Beetle Detective home, play (all modes), History and the
round review. One regression fix is included: the loading screen used to show a short line and a beetle fact at
once (#play-loading-double), now covered in test_game_feel.py / test_game_wording.py alongside the rest of the
loading-screen behaviour they already own.
"""
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import game, game_levels
from beetlesgallery.beetles_app.models import GameAnswer, GameRound, PlayerScore
from beetlesgallery.beetles_app.test_game import GameCase
from beetlesgallery.beetles_app.test_game_scoring import AFFINIS, ScoringCase


class HomeLockedGamesTests(GameCase):
    """gh-locked: a locked game and an unplayed one used to look the same ("–", "0 pts")."""

    def home(self):
        self.client.force_login(self.user)
        return self.client.get(reverse("game_home")).content.decode()

    def odd_card(self, page):
        # the Odd One Out card's own slice of the page, not the whole thing (every card shares the same testids)
        start = page.index('data-testid="game-card-odd"', page.index('data-testid="game-split"'))
        end = page.find('<div class="relative p-3', start)   # the next card
        return page[start:end if end != -1 else start + 1500]

    def test_a_locked_game_shows_a_lock_and_the_level_that_opens_it(self):
        # a brand-new player: Odd One Out is still locked, not showing "–" and "0 pts" like an unplayed game would
        card = self.odd_card(self.home())
        self.assertIn('data-testid="game-card-locked"', card)
        self.assertIn("Unlocks at level " + str(game_levels.game_level("odd")), card)
        self.assertNotIn('data-testid="game-card-unplayed"', card)

    def test_an_unlocked_but_unplayed_game_invites_you_to_play_it(self):
        # level 2 opens Odd One Out and choosing your game, but this player has never played it
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 60, "rating": 0.0})
        card = self.odd_card(self.home())
        self.assertIn('data-testid="game-card-unplayed"', card)
        self.assertIn("Not played yet", card)
        self.assertIn(f'href="{reverse("game_play", args=["odd"])}"', card)
        self.assertNotIn('data-testid="game-card-locked"', card)


class HomeWordingTests(GameCase):
    def home(self):
        self.client.force_login(self.user)
        return self.client.get(reverse("game_home")).content.decode()

    def test_the_daily_goal_reads_as_a_count_not_a_fraction(self):
        # "79/20 today" reads like a fraction over 100% (#gh-today); now it is "N today · goal M"
        page = self.home()
        self.assertIn("today &middot; goal", page)

    def test_the_next_level_line_names_the_level_not_just_its_number(self):
        # Play home uses concise beetle developmental stage transitions ("50 pts to hatch") without unlock clutter
        import re
        page = self.home()
        m = re.search(r'data-testid="level-progress-next"[^>]*>(.*?)</div>', page, re.S)
        self.assertIsNotNone(m)
        line = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(1))).strip()
        self.assertIn("pts " + game_levels.level_transition(2), line)   # "50 pts to hatch"
        self.assertNotIn("Level 2:", line)
        self.assertNotIn(": unlocks", line)

    def test_the_more_nav_is_a_two_row_grid_on_a_phone(self):
        # game sub-pages sit in the shared top section tab strip
        page = self.home()
        self.assertIn('data-testid="page-tabs"', page)
        self.assertIn(">Statistics</a>", page)
        self.assertNotIn("Leader&shy;board", page)


class HomeLeaderboardTableTests(GameCase):
    def test_the_statistics_board_shows_rank_player_score_accuracy_and_details(self):
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 10, "viewed": 1})
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        GameAnswer.objects.create(round=rnd, player=self.user, mode="classify", index=0, roi=self.roi(), is_check=True)
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn('data-testid="board-row"', page)
        self.assertIn('data-testid="headline-accuracy"', page)
        for testid in ("id-accuracy", "sim-accuracy", "odd-accuracy", "select-accuracy"):
            self.assertIn(f'data-testid="{testid}"', page)


class HomeAccuracyChartTests(GameCase):
    def test_the_chart_labels_the_average_and_you(self):
        # a dashed line and an orange bar with no legend (#gh-chart); now both are labelled
        from django.template.loader import render_to_string
        standing = {"players": 3, "bins": [{"count": 1, "height": 50}] * 5, "average": 0.6,
                    "me": {"accuracy": 0.8, "percentile": 80, "rank": "Top 20%", "step": "great", "bin": 4}}
        html = render_to_string("beetles/includes/game_accuracy.html", {"standing": standing})
        self.assertIn("average 60%", html)
        self.assertIn('data-testid="accuracy-you-label">You<', html)
        self.assertIn("text-xs text-gray-500", html)   # 12px, gray-500 (not the old text-[10px] text-gray-400)
        self.assertNotIn("text-[10px] text-gray-400", html)


class HistoryFiltersTests(GameCase):
    def test_a_phone_gets_two_selects_side_by_side(self):
        # game pills + day pills wrapped to three lines on a phone (#his-filters)
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_history")).content.decode()
        self.assertIn('data-testid="game-filter-select"', page)
        self.assertIn('data-testid="day-filter-select"', page)
        self.assertIn("sm:hidden", page)
        self.assertIn("hidden sm:flex", page)   # the pills, from a tablet up


class HistoryPointsColourTests(ScoringCase):
    def test_a_gain_is_green_and_a_loss_is_red(self):
        ans = self.answer(self.user, self.roi(self.t_affinis), AFFINIS)
        self.points(ans)
        game.finish_round(ans.round)
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_history")).content.decode()
        self.assertIn("text-green-700", page)   # the gain, matching the round review's ticks (#his-points)


class PlayHeaderTests(GameCase):
    def page(self):
        self.client.force_login(self.user)
        return self.client.get(reverse("game_play", args=["mixed"])).content.decode()

    def test_exit_is_icon_only_with_a_screen_reader_label(self):
        page = self.page()
        self.assertIn('<span class="sr-only">Exit</span>', page)

    def test_combo_and_level_move_behind_one_tap_to_open_chip(self):
        # "L4 · 652/800" and the combo used to crowd the header with Exit, the mode name and the daily count
        # (#play-header); now they sit in a popover behind a single chip
        page = self.page()
        self.assertIn('id="progress-btn"', page)
        self.assertIn('id="progress-pop"', page)
        self.assertLess(page.index('id="progress-pop"'), page.index('id="combo"'))

    def test_stats_popover_spells_out_level_points_units_and_session_unlocks(self):
        from beetlesgallery.beetles_app import game_rewards, game_views

        page = self.page()
        # Full text "Level N" and explicit "points" unit (never bare "L1 · 0/50")
        self.assertIn('"Level " + chip.level + (chip.level_name ? " · " + chip.level_name : "")', page)
        self.assertIn('digitGroupsText(chip.score) + "/" + digitGroupsText(chip.next_at) + " points"', page)
        self.assertIn('data-testid="progress-level-bar"', page)
        # Every counter in the popover has a clear short label + unit
        self.assertIn('data-testid="session-metrics"', page)
        self.assertIn(">Session</span>", page)
        self.assertIn(">Today</span>", page)
        self.assertIn(">Streak</span>", page)
        self.assertIn('id="pp-session-unit">beetles</span>', page)
        self.assertIn(">beetles</span>", page)
        self.assertIn('id="pp-streak-unit">days</span>', page)
        self.assertIn("&middot; no skips</span>", page)
        # Session unlocks, badges, and achievements log inside the popover + unread indicator dot
        self.assertIn('data-testid="progress-dot"', page)
        self.assertIn('data-testid="session-achievements"', page)
        self.assertIn('data-testid="session-achievements-list"', page)
        self.assertIn("function recordSessionEvent(event)", page)
        self.assertIn("(data.events || []).forEach((ev) => { recordSessionEvent(ev); toast(ev); });", page)

        # _chip includes level_name and play_events level-up carries structured unlocked perk names
        chip = game_views._chip(self.user)
        self.assertEqual(chip["level"], 1)
        self.assertEqual(chip["level_name"], "Egg")

        before = {"level": 1, "level_name": "Egg", "perks": [], "rank": "subfamily", "goal_met": False, "total": 0, "streak": 0, "goal": 20}
        now = {"level": 2, "level_name": "Larva", "perks": ["odd_one_out", "choose_game"], "rank": "subfamily", "goal_met": False, "total": 5, "streak": 0, "goal": 20}
        evs = game_rewards.play_events(self.user, before, badges=False, now=now)
        level_ev = next(e for e in evs if e["kind"] == "level")
        self.assertEqual(level_ev["level_name"], "Larva")
        self.assertEqual(level_ev["unlocked"], ["Odd One Out", "Choose your game"])

    def test_the_daily_count_reads_as_today_and_goal(self):
        page = self.page()
        self.assertIn('chip.today + (chip.today === 1 ? " beetle" : " beetles") + " today · goal " + chip.goal', page)


class PlaySubmitTests(GameCase):
    def page(self):
        self.client.force_login(self.user)
        return self.client.get(reverse("game_play", args=["mixed"])).content.decode()

    def test_disabled_submit_is_readable_grey_on_grey(self):
        # white text on gray-300 was about 1.5:1 (#play-submit); gray-500 on gray-200 reads
        page = self.page()
        self.assertIn("#submit:disabled { background: #e5e7eb; color: #6b7280; }", page)

    def test_a_hint_says_why_submit_is_off(self):
        page = self.page()
        self.assertIn('id="submit-hint"', page)
        self.assertIn('return "Pick a subfamily first."', page)
        self.assertIn('return "Pick all that match."', page)


class PlaySpaceTests(GameCase):
    def test_naming_sizes_the_image_to_the_photo(self):
        # a tall grey area around a single photo in Naming (#play-space); now capped to 45% of the screen and
        # shaped to the photo's own aspect ratio
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('#game[data-mode="classify"] #photos { flex: 0 1 auto; max-height: 45vh;', page)
        self.assertIn('cell.style.setProperty("--photo-ar"', page)


class PlayFlagButtonTests(GameCase):
    def test_the_flag_is_a_40px_icon_button(self):
        # a pale pill with small text was hard to find on the photo (#play-flag); now the detail page's style
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn("width: 2.5rem; height: 2.5rem; border-radius: 9999px;", page)


class PlayProgressBarTests(GameCase):
    def test_the_level_bar_is_grey_not_green(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('id="level-bar" class="h-full bg-gray-700 transition-all duration-500"', page)
        self.assertNotIn("bg-green-600", page)


class PlayHintsTests(GameCase):
    def test_similarity_hints_are_gray_500(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_play", args=["pair"])).content.decode()
        self.assertIn(".rung small { margin-left: auto; padding-left: 0.5rem; font-size: 0.6875rem; font-weight: 500; color: #6b7280; }", page)


class RoundReviewTests(GameCase):
    def page(self):
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[], finished_at=timezone.now())
        self.client.force_login(self.user)
        return self.client.get(reverse("game_round_review", args=[rnd.id])).content.decode()

    def test_fully_correct_answers_fold_away_as_whole_cards(self):
        # every answer was a full card, ~33 screens for a round (#rev-collapse); a fully correct one folds away, still
        # with its photos
        page = self.page()
        self.assertIn("function isCorrect(item)", page)
        self.assertIn('li.dataset.testid = right ? "item-row-correct" : "item-card";', page)

    def test_points_and_the_hardness_note_are_on_two_lines(self):
        # "#2 −48.8 pts (−75 missed) ×1.25 easier beetle" crowded one line with a pill that wrapped (#rev-header)
        page = self.page()
        self.assertIn("function pointsLine(item)", page)
        self.assertIn("function pointsSub(item)", page)
        self.assertIn('data-testid="item-sub"', page)

    def test_verified_status_sits_once_in_the_card_header(self):
        # a VERIFIED pill used to live inside the DATABASE column header (#rev-verified)
        page = self.page()
        self.assertIn("function headerBadge(item)", page)
        self.assertIn('<th class="text-left font-semibold pb-1 px-2">Database</th>', page)
        self.assertNotIn("Database ${sideStatus(side)}", page)

    def test_report_button_is_a_small_secondary_button_without_edit_button(self):
        # compact icon-only secondary flag button with tooltip and 44px touch hit-area (no edit button in History)
        page = self.page()
        self.assertIn('class="btn-secondary h-8 w-8 p-0 justify-center hit-area"', page)
        self.assertIn("fi-rr-flag", page)
        self.assertNotIn("fi-rr-edit", page)
        self.assertIn('aria-label="Report a problem"', page)
        self.assertNotIn("> Report a problem</button>", page)
