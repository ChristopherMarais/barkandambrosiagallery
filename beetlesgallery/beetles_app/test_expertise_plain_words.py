"""
The expertise tree in plain words (#539): telling apart is a triangle, the counts read "Naming: 7 of 10 correct" and
"covered 2 of 3 genera", a "What it takes" box states the expert rule with the live settings, the colour key has no
sentences, and the intro is short.
"""
import html
import re

from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import game_tuning
from beetlesgallery.beetles_app.game_trust import recompute_skills
from beetlesgallery.beetles_app.test_game import AFFINIS
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase
from beetlesgallery.beetles_app.testing import make_taxon


def text_of(page):
    """A page's words, tags and extra spaces gone, entities decoded."""
    return " ".join(html.unescape(strip_tags(page)).split())


class PlainWordsCase(ScoringCase):
    def setUp(self):
        super().setUp()
        game_tuning.forget()
        self.p = self.player("p")
        self.client.force_login(self.p)

    def page(self):
        recompute_skills(self.p)
        return self.client.get(f"{reverse('game_expertise')}?panel=1").content.decode()

    def words(self, page):
        """What the panel says below its styles."""
        return text_of(page[page.index("</style>") + len("</style>"):])

    def section(self, page, testid):
        """The text of the element with this data-testid, up to its closing tag."""
        found = re.search(rf'data-testid="{testid}"[^>]*>(.*?)</(section|div|p)>', page, re.S)
        self.assertIsNotNone(found, testid)
        return text_of(found.group(1))


class CountWordsTests(PlainWordsCase):
    def test_naming_counts_say_how_many_were_correct_and_how_many_members_are_covered(self):
        wrong = dict(AFFINIS, species="Xyleborus ferrugineus")
        for _ in range(7):
            self.answer(self.p, self.roi(self.t_affinis), AFFINIS)
        for _ in range(3):
            self.answer(self.p, self.roi(self.t_affinis), wrong)
        text = self.words(self.page())
        self.assertIn("Xyleborus genus 7/10 correct · 1 of 1 species", text)
        tree = text[text.index("Subfamilies"):]
        self.assertNotRegex(tree, r"\bnames \d|\bapart \d")   # no more "names 7/10"

    def test_it_says_how_many_are_needed_when_not_all_are(self):
        for genus in ("Xylosandrus", "Euwallacea", "Ambrosiodmus"):
            self.roi(make_taxon(subfamily="Scolytinae", tribe="Xyleborini", genus=genus, species="sp",
                                scientific_name=f"{genus} sp"))
        for _ in range(6):
            self.answer(self.p, self.roi(self.t_affinis), AFFINIS)
        self.assertIn("1 of 4 genera (3 needed)", self.words(self.page()))

    def test_telling_apart_counts_in_the_same_words(self):
        for _ in range(2):
            self.answer(self.p, self.roi(self.t_affinis), mode="pair", roi_b=self.roi(self.t_ferr), pair="genus")
        self.answer(self.p, self.roi(self.t_affinis), mode="pair", roi_b=self.roi(self.t_ferr), pair="species")
        with override_settings(GAME_REPORT_MIN_JUDGED=1):
            text = self.words(self.page())
        self.assertIn("Xyleborus genus 2/3 correct · 2 of 2 species", text)


class RuleBoxTests(PlainWordsCase):
    def test_expertise_keeps_only_the_three_role_explanations_and_moves_details_to_info_modal(self):
        page = self.page()
        self.assertNotIn('data-testid="expertise-rule"', page)
        self.assertNotIn('data-testid="expertise-why"', page)
        text = self.words(page)
        self.assertNotIn("What it takes", text)
        self.assertNotIn("Complete expert:", text)
        self.assertNotIn("Naming or Distinction expert, in a taxon:", text)
        self.assertNotIn("Literature expert, in a taxon:", text)
        self.assertNotIn("What being a Naming expert means", text)
        legend = text_of(page[page.index('data-testid="expertise-legend"'):page.index('data-testid="expertise-key"')])
        # Find Them All counts as naming since #543
        self.assertIn("Naming expert: names a taxon’s beetles in Naming and Find Them All.", legend)
        self.assertIn("Distinction expert: tells them apart in Similarity and Odd One Out.", legend)
        self.assertIn("Literature expert: checks sources accurately in Fact Check.", legend)

        home = self.client.get(reverse("game_home")).content.decode()
        modal = text_of(home[home.index('id="game-info-dialog"'):home.index("</dialog>")])
        self.assertIn("Naming or Distinction expert, in a taxon: at least 90% correct over 10 or more checked answers, covering 75% of "
                      "its members (a tribe’s genera, a genus’s species) with at least 5 answers each.", modal)

    @override_settings(GAME_TRUST_MIN_ACCURACY=0.85, GAME_TRUST_MIN_JUDGED=20, GAME_TRUST_CHILDREN_SHARE=0.6,
                       GAME_TRUST_IMAGES_PER_SPECIES=3)
    def test_it_shows_the_live_settings(self):
        for url in (reverse("game_how"), reverse("game_home"), reverse("game_leaderboard")):
            with self.subTest(url=url):
                html_doc = self.client.get(url).content.decode()
                target = html_doc[html_doc.index('id="game-info-dialog"'):html_doc.index("</dialog>")] if 'id="game-info-dialog"' in html_doc else html_doc
                box = text_of(target)
                self.assertIn("at least 85% correct over 20 or more checked answers, covering 60% of its members", box)
                self.assertIn("with at least 3 answers each", box)

    def test_each_kind_shows_its_own_marker_in_the_legend(self):
        page = self.page()
        legend = page[page.index('data-testid="expertise-legend"'):page.index('data-testid="expertise-key"')]
        self.assertIn('<span class="tree-dot mark-shape" aria-hidden="true"></span>', legend)
        self.assertIn('<span class="tree-tri mark-shape" aria-hidden="true"></span>', legend)
        self.assertIn('<span class="tree-lit mark-shape" aria-hidden="true"></span>', legend)


class KeyAndIntroTests(PlainWordsCase):
    def test_the_colour_key_has_no_sentences(self):
        page = self.page()
        text = self.words(page)
        for gone in ("Gold: Distinction expert; it unlocks nothing.", "Gold and glowing", "unlocks nothing"):
            self.assertNotIn(gone, text)
        legend_html = page[page.index('data-testid="expertise-legend"'):page.index('id="tree"')]
        self.assertNotIn("<details", legend_html)   # always shown (r7 D3)
        key_text = text_of(page[page.index('data-testid="expertise-key"'):page.index('id="tree"')])
        self.assertIn("Not yet: fewer than 5 answers Fair under 50%", key_text)   # words of the scale (#572)
        self.assertNotIn(".", key_text)   # colour gradient key has labels only, no sentences
        self.assertIn('data-testid="legend-expert"><span class="tree-dot mark-expert"></span>'
                      '<span class="tree-tri mark-expert"></span><span class="tree-lit mark-expert"></span>Expert</span>', page)
        self.assertIn('<span class="tree-lit mark-unknown"></span>Not yet: fewer than 5 answers', page)

    def test_expertise_intro_removed_and_explained_in_game_home_info_modal(self):
        page = self.page()
        self.assertNotIn('data-testid="expertise-intro"', page)
        self.assertNotIn("whose names curators have checked", page)

        home = self.client.get(reverse("game_home")).content.decode()
        modal = home[home.index('id="game-info-dialog"'):home.index("</dialog>")]
        self.assertIn("Your answers on validated beetles count toward every taxon the beetle belongs to", modal)
        self.assertIn("focus", modal)
        self.assertIn('id="labels"', modal)
        self.assertIn('id="scoring"', modal)
        self.assertIn('id="faq"', modal)

    def test_someone_elses_page_has_no_cluttering_intro(self):
        other = self.player("other")
        page = self.client.get(reverse("game_player_expertise", args=[other.id])).content.decode()
        self.assertNotIn('data-testid="expertise-intro"', page)
        self.assertIn(f"{other.username}&rsquo;s expertise", page)


class TriangleMarkerTests(PlainWordsCase):
    def test_a_distinction_expert_triangle_is_labelled_for_screen_readers(self):
        for _ in range(12):
            self.answer(self.p, self.roi(self.t_affinis), mode="pair", roi_b=self.roi(self.t_ferr), pair="genus")
        page = self.page()
        self.assertIn('<span class="tree-tri mark-expert" title="Distinction expert" role="img" '
                      'aria-label="Distinction expert"></span>', page)
        self.assertNotIn("tree-square", page)

    def test_other_triangles_are_titled_and_hidden_from_screen_readers(self):
        page = self.page()
        self.assertIn('<span class="tree-tri mark-unknown" title="Telling apart" aria-hidden="true"></span>', page)
        self.assertIn('<span class="tree-dot mark-unknown" title="Naming" aria-hidden="true"></span>', page)
        self.assertIn('<span class="tree-lit mark-unknown" title="Literature" aria-hidden="true"></span>', page)
