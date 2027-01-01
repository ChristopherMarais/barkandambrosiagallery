"""Small faults that somebody ran into, repaired one by one: each class says what went wrong."""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import (
    fact_game, game_scoring, game_views, home_numbers, morph_game, orient_game, review_coverage, scoped_access,
)
from beetlesgallery.beetles_app.models import DownloadJob, GameAnswer, GameRound, OrientGameAnswer, PlayerScore
from beetlesgallery.beetles_app.test_fact_game import ReadingCase
from beetlesgallery.beetles_app.test_game import GameCase
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase
from beetlesgallery.beetles_app.test_orient_game import OrientGameBaseCase
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"
STATIC = Path(settings.BASE_DIR) / "beetlesgallery" / "static"


def read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


class LateSkipTests(GameCase):
    """
    On a slow server a skip, or the goodbye of a page that goes, can come in when the player has loaded the page again
    and has the same beetle on screen. Their answer to it was refused, and the game went on without a word.
    """

    def batch(self, mode="classify", n=2):
        first, *rest = [self.roi(t) for t in (self.t_affinis, self.t_ferr, self.t_plat, self.t_affinis)]
        item = {"check": True, "mode": mode, "a": str(first.id), "b": str(rest[0].id) if mode == "pair" else None}
        if mode in ("odd", "select"):   # select: the two Xyleborus affinis; odd: the Platypus
            item.update(tiles=[str(r.id) for r in (first, *rest)], rank="species" if mode == "select" else "subfamily",
                        group={"subfamily": "Scolytinae", "tribe": "Xyleborini", "genus": "Xyleborus", "species": "affinis"})
            if mode == "odd":
                item.update(a=str(rest[1].id), group={"subfamily": "Scolytinae"})
        self.client.force_login(self.user)
        return GameRound.objects.create(player=self.user, mode=mode, items=[item] * n)

    ANSWERS = {"classify": {"subfamily": "Scolytinae"}, "pair": {"pair_answer": "genus"}, "odd": {"picks": [2]}, "select": {"picks": [0, 3]}}

    def answer(self, rnd, index=0, **body):
        return self.post("game_answer", dict(body or self.ANSWERS[rnd.mode], index=index, item_later=True), rnd.id)

    def skip(self, rnd, index=0):   # as the page sends it
        return self.post("game_answer", {"index": index, **({"pair_answer": "unsure"} if rnd.mode == "pair" else {"skipped": True})}, rnd.id)

    def test_the_answer_takes_the_place_of_a_skip_saved_late(self):
        for mode in self.ANSWERS:
            with self.subTest(mode=mode):
                GameRound.objects.all().delete()
                PlayerScore.objects.all().delete()
                rnd = self.batch(mode)
                PlayerScore.objects.create(player=self.user, score=9)
                self.assertEqual(self.skip(rnd).status_code, 200)
                res = self.answer(rnd)
                self.assertEqual(res.status_code, 200, res.content)
                self.assertFalse(res.json()["review"]["skipped"])
                self.assertEqual(res.json()["next"], 1)
                kept = GameAnswer.objects.get(round=rnd)
                self.assertEqual((kept.index, kept.skipped, kept.seen_before), (0, False, False))
                self.assertNotEqual(kept.pair_answer, "unsure")
                total = PlayerScore.objects.get(player=self.user)   # as if there had been no skip
                self.assertEqual((total.viewed, total.labelled), (1, 1))
                self.assertAlmostEqual(total.score, 9 + kept.points.points, places=1)

    def test_also_when_the_skip_is_saved_at_that_very_moment(self):
        rnd = self.batch("pair")
        with mock.patch.object(game_scoring, "note_difficulty", side_effect=lambda record: GameAnswer.objects.create(
                round=rnd, player=self.user, mode="pair", index=0, roi=record.roi, roi_b=record.roi_b, pair_answer="unsure")):
            self.assertEqual(self.answer(rnd).status_code, 200)
        self.assertEqual(GameAnswer.objects.get(round=rnd).pair_answer, "genus")

    def test_also_on_the_last_beetle_of_a_batch_whose_skip_closed_it(self):
        rnd = self.batch()
        self.answer(rnd, 0)
        self.skip(rnd, 1)
        rnd.refresh_from_db()
        self.assertIsNotNone(rnd.finished_at)
        res = self.answer(rnd, 1)
        self.assertEqual((res.status_code, res.json().get("next")), (200, 2), res.content)
        self.assertEqual(list(rnd.answers.order_by("index").values_list("index", "skipped")), [(0, False), (1, False)])
        self.assertEqual(self.client.get(reverse("game_item", args=[rnd.id, 2])).status_code, 200)   # and the feed goes on
        rnd.refresh_from_db()
        self.assertIsNotNone(rnd.finished_at)

    def test_a_goodbye_that_comes_in_late_does_not_cost_the_next_answer(self):
        rnd = self.batch(n=3)
        self.answer(rnd, 0)
        self.assertEqual(self.client.post(reverse("game_exit"), {"beacon": "1", "round": str(rnd.id)}).status_code, 204)
        res = self.answer(rnd, 1)
        self.assertEqual((res.status_code, res.json().get("next")), (200, 2), res.content)
        rnd.refresh_from_db()
        self.assertIsNone(rnd.finished_at)   # the batch goes on

    def test_an_answer_is_never_replaced_and_the_player_is_told(self):
        rnd = self.batch()
        self.answer(rnd)
        for late in (self.answer(rnd, subfamily="Platypodinae"), self.skip(rnd)):
            self.assertEqual((late.status_code, late.json()["error"]), (409, game_views.ANSWERED_BEFORE))
        self.assertEqual(GameAnswer.objects.get().subfamily, "Scolytinae")
        self.answer(rnd, 1)
        self.assertEqual(self.answer(rnd, 0).json().get("done"), True)   # all answered: the end, as before

    def test_a_flagged_beetle_and_an_earlier_skip_stay(self):
        rnd = self.batch(n=3)
        self.post("game_answer", {"index": 0, "skipped": True, "reported": True}, rnd.id)
        self.assertEqual(self.answer(rnd, 0).status_code, 409)
        self.skip(rnd, 1)
        self.answer(rnd, 2)
        self.assertNotEqual(self.answer(rnd, 1).json().get("next"), 2)
        self.assertEqual(rnd.answers.filter(skipped=True).count(), 2)

    def test_the_page_says_why_it_goes_on(self):
        page = read("beetles/game_play.html")
        send = page[page.index("  async function send("):page.index("  // Next, on the review")]
        refused = send[send.index("e.status === 409"):]
        self.assertLess(refused.index("await startFeed();"), refused.index("title: e.message"))


class LateSkipAspectTests(OrientGameBaseCase):
    """The same in Aspect, Morphology and Fact Check: the question comes back after a reload, and a late skip took it."""

    def test_an_answer_after_a_skip_counts_and_then_stands(self):
        row = OrientGameAnswer.objects.create(player=self.player, beetle=self.make_roi(aspect="lateral", validated=True),
                                              kind="check", expected="lateral")
        self.assertEqual(orient_game.answer(self.player, row.pk, "skip")[0].choice, "skip")
        saved, fresh = orient_game.answer(self.player, row.pk, "lateral")
        self.assertEqual((saved.choice, saved.correct, saved.points, fresh), ("lateral", True, 2.0, True))
        saved, fresh = orient_game.answer(self.player, row.pk, "dorsal")
        self.assertEqual((saved.choice, fresh), ("lateral", False))


class LateSkipMorphologyTests(MorphGameBase):
    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_an_answer_after_a_skip_counts_and_then_stands(self):
        self._seed_four_species()
        row = morph_game.next_question(self.player, submode="locate", region="thorax")
        morph_game.answer(self.player, row.pk, "skip")
        saved, fresh = morph_game.answer(self.player, row.pk, "none", pin_x=0.5, pin_y=0.4)
        self.assertEqual((saved.choice, fresh), ("mismatch", True))
        saved, fresh = morph_game.answer(self.player, row.pk, "skip")
        self.assertEqual((saved.choice, fresh), ("mismatch", False))


class LateSkipFactTests(ReadingCase):
    def test_an_answer_after_a_skip_counts_and_then_stands(self):
        for skipped in ("skip", "no_access"):
            with self.subTest(skipped=skipped):
                row = self.hand(self.anna, fact_id={"skip": "h1", "no_access": "h2"}[skipped])
                self.say(row, skipped)
                saved, fresh = fact_game.answer(self.anna, row.pk, "yes")
                self.assertEqual((saved.choice, fresh), ("yes", True))
                saved, fresh = fact_game.answer(self.anna, row.pk, "skip")
                self.assertEqual((saved.choice, fresh), ("yes", False))

    def test_the_source_has_to_be_opened_first_all_the_same(self):
        get_user_model().objects.filter(pk=self.anna.pk).update(is_superuser=True)
        self.client.force_login(self.anna)
        row = self.hand(self.anna)
        self.say(row, "skip")
        with mock.patch("beetlesgallery.beetles_app.fact_game_views._fact_check_locked", return_value=False):
            res = self.client.post(reverse("fact_game_answer"), {"id": row.pk, "pick": "yes", "source_opened": "0"})
        self.assertEqual((res.status_code, res.json().get("requires_source")), (400, True))


class NoSuchSpeciesTests(PageBehaviourCase):
    """A link to a species that is not in the list showed "Loading" for ever."""

    def test_the_page_knows_it_from_the_start(self):
        make_taxon("T-IPS", scientific_name="Ips typographus", genus="Ips")
        make_taxon("T-NO-NAME", scientific_name="")
        self.client.force_login(self.user)
        for asked in ({"species": "999999"}, {"species": "T-IPS"}, {"species": "T-NO-NAME"}, {"genus": "Ips"}, {}):
            with self.subTest(asked=asked):
                page = self.client.get(reverse("taxonomy_browser"), asked).content.decode()
                self.assertEqual('data-no-such-species="999999"' in page, asked == {"species": "999999"})
                self.assertEqual("data-no-such-species=" in page, asked == {"species": "999999"})

    def test_it_says_so_and_asks_for_nothing_more(self):
        page = read("beetles/taxonomy_browser.html")
        show = page[page.index("  function showSpeciesDetail(node) {"):page.index("  function showGroupDetail(node, li) {")]
        told = show[show.index("if (missing) {"):]
        self.assertLess(told.index("There is no such species."), told.index("return;"))
        self.assertLess(told.index("return;"), told.index("Loading"))
        self.assertLess(told.index("return;"), told.index("loadTaxonFacts("))


class HomeAndCoverageTests(TestCase):
    """The home page counted a few more species with images than Images -> Coverage: every subspecies as one more."""

    def test_both_count_the_same_species_and_genera(self):
        def beetle(genus, species, subspecies=None, **fields):
            return make_beetle(taxon=make_taxon(subfamily="Scolytinae", tribe="Ipini", genus=genus, species=species, subspecies=subspecies), **fields)

        beetle("Ips", "typographus")
        beetle("Ips", "typographus", "japonicus")
        beetle("Ips", "sp. undetermined")
        beetle("Pityogenes", "sp. undetermined")
        beetle("Ipini", "sp. undetermined")   # the tribe stands in the column of the genus
        beetle("Orthotomicus", "erosus", aspect="label")
        beetle("Pityokteines", "curvidens").delete()
        beetle("Acanthotomicus", "suncei").image_asset.delete()

        with self.assertNumQueries(1):
            self.assertEqual(home_numbers._count_names(), (1, 2))
        on_coverage = review_coverage.groups_in_use()
        self.assertEqual((len(on_coverage["species"]), len(on_coverage["genus"])), (1, 2))


class OneOfThemTests(PageBehaviourCase):
    """Permissions said "1 accounts" and "1 image(s)", My data "1 Record(s)"."""

    def test_permissions(self):
        self.client.force_login(self.superuser)
        scoped_access.assign_images(self.superuser, self.user, [make_image().pk])
        scoped_access.assign_images(self.superuser, self.user, [make_image().pk, make_image().pk])
        scoped_access.revoke_images(self.superuser, self.user, [self.user.image_assignments.first().image_asset_id])
        response = self.client.get(reverse("access_switches"))
        page = response.content.decode()
        for said in ("Assigned 1 image to", "Assigned 2 images to", "Revoked 1 image from"):
            self.assertIn(said, page)
        for n in {section["accounts_count"] for section in response.context["switch_sections"]} - {0}:
            self.assertIn(f">{n} account{'' if n == 1 else 's'}<", page)
        self.assertNotRegex(page, r"\b1(</span>)? accounts|\(s\)")

    def test_my_data(self):
        for n in (1, 2):
            DownloadJob.objects.create(requested_by=self.user, selection_mode="ids", total_requested=n)
        self.client.force_login(self.user)
        page = self.client.get(reverse("data_management")).content.decode()
        self.assertIn(">1</span> record<", page)
        self.assertIn(">2</span> records<", page)


class PageTests(SimpleTestCase):
    """What the pages do, read from the templates."""

    def test_annotate_writes_player_or_players(self):
        self.assertNotRegex(read("beetles/tool_annotate.html"), r"\} [A-Za-z ]+\(s\)")

    def test_a_thumb_can_clear_all_filters(self):
        for name in ("beetles/includes/_bulk_validate_active_pills.html", "beetles/image_browser.html"):
            with self.subTest(name):   # the words are 16 px high, .hit-area makes it 44
                self.assertRegex(read(name), r'<a [^>]*class="[^"]*\bhit-area\b[^"]*">&times; Clear all</a>')

    def test_the_home_page_has_no_heavy_pictures(self):
        names = set(re.findall(r"img/[\w.-]+", read("base.html") + read("landing.html")))
        self.assertIn("img/NSF_4-Color_bitmap_Logo_RGB.png", names)
        for name in names:
            with self.subTest(name):   # one logo had 1.4 MB, shown 64 px high
                self.assertLess((STATIC / name).stat().st_size, 200_000)

    def test_a_thumb_reaches_the_small_buttons_of_images(self):
        words = re.findall(r'<button [^>]*class="show-all-fields ([^"]*)"', read("beetles/detail.html"))
        self.assertEqual(len(words), 5)
        self.assertTrue(all("hit-area" in w.split() for w in words), words)   # "Show all 11 fields" is 16 px high
        for name, tag in (("beetles/includes/bulk_validate_results.html", r'<label class="hit-area [^>]*>\s*<input type="checkbox" id="select-page"'),
                          ("beetles/tool_annotate.html", r'<summary class="hit-area [^>]*>\s*<span [^>]*>\s*<span>Advanced filters<'),
                          ("accounts/my_account.html", r'class="btn-secondary hit-area text-xs" data-testid="sign-out-devices-btn"')):
            with self.subTest(name):
                self.assertRegex(read(name), tag)

    def test_a_link_into_the_taxonomy_browser_moves_the_tree_and_not_the_window(self):
        page = read("beetles/taxonomy_browser.html")
        self.assertIn("rootEl.scrollTop += row.getBoundingClientRect().top", page)
        self.assertNotIn('block: "center"', page)   # the window moved too, and hid half of the section's tabs
