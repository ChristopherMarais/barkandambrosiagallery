"""
UI audit (issue #618), the Home page batch: the three actions above the fold, a left-aligned institutions list
with "Show all", a compact team grid with real icon buttons, no duplicate ways in, a "Team" heading that matches
the rest of the site, a working lab link, clickable stat counts and sponsor logos visible without a hover.
"""
import re

from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase


def opening_tag(html, marker):
    start = html.rfind("<", 0, html.index(marker))
    return html[start:html.index(">", start) + 1]


class HomeTestCase(PageBehaviourCase):
    def page(self):
        return self.client.get(reverse("image_browser")).content.decode()

    def team_page(self):
        """The team, institutions and Discussions link moved to their own page (#618 home-team)."""
        return self.client.get(reverse("team")).content.decode()


class AboveTheFoldTests(HomeTestCase):
    """home-actions: title, one sentence, the beetle, then the three cards; attribution moves to the footer."""

    def test_attribution_and_maintained_by_are_in_the_footer_not_the_header(self):
        page = self.page()
        header = page[page.index("<header"):page.index("</header>")]
        self.assertNotIn("Image Attribution", header)
        self.assertNotIn("Maintained by", header)
        footer = page[page.index("<footer"):page.index("</footer>")]
        self.assertIn("Image Attribution", footer)
        self.assertIn("Maintained by", footer)

    def test_the_three_cards_come_right_after_the_header(self):
        page = self.page()
        header_end = page.index("</header>")
        # The cards carry the sidebar's labels, so look for the hero's own copy (the first one after the header).
        browse_at = page.index(">Images</h2>", header_end)
        ai_at = page.index(">AI identification</h2>", header_end)
        self.assertLess(header_end, browse_at)
        self.assertLess(browse_at, ai_at)
        # Nothing else (no attribution block, no team section) sits between the header and the first card.
        self.assertNotIn("Image Attribution", page[header_end:browse_at])


class NoDuplicateButtonsTests(HomeTestCase):
    """home-dup-buttons: the three cards are the only way in, no separate hero button row repeats them."""

    def test_each_card_appears_once_in_the_hero(self):
        page = self.page()
        hero = page[page.index("<header"):page.index("border-t border-b border-gray-100")]
        self.assertEqual(hero.count(">Images</h2>"), 1)
        self.assertEqual(hero.count(">AI identification</h2>"), 1)


class StatsLinkTests(HomeTestCase):
    """home-stats-link: Images/Genera/Species/Cited Records/Scientific Sources are live links."""

    @staticmethod
    def stat_anchor(html, label):
        """The <a ...> that wraps the number + ``label`` spans for one stat."""
        idx = html.index(f">{label}</span>")
        start = html.rfind("<a ", 0, idx)
        return html[start:html.index(">", start) + 1]

    @staticmethod
    def stat_block(html, label):
        """The full <a ...>...</a> element for one stat."""
        idx = html.index(f">{label}</span>")
        start = html.rfind("<a ", 0, idx)
        end = html.index("</a>", idx) + len("</a>")
        return html[start:end]

    def test_images_links_to_the_browser(self):
        page = self.page()
        tag = self.stat_anchor(page, "Images")
        self.assertIn(f'href="{reverse("beetles_image_browser")}"', tag)

    def test_genera_and_species_link_to_the_taxonomy_browser(self):
        page = self.page()
        for label in ("Genera", "Species"):
            with self.subTest(label=label):
                tag = self.stat_anchor(page, label)
                self.assertIn(f'href="{reverse("taxonomy_browser")}"', tag)

    def test_type_specimens_stat_is_removed(self):
        page = self.page()
        stats_start = page.index("border-t border-b border-gray-100 bg-gray-50/50 py-5 w-full")
        stats_bar = page[stats_start:page.index('data-testid="who-built-this"', stats_start)]
        self.assertNotIn("Type Specimens", stats_bar)
        self.assertNotIn("has_type_status=Yes", stats_bar)

    def test_cited_records_and_scientific_sources_render_with_theme_tooltips_and_taxonomy_links(self):
        page = self.page()
        stats_start = page.index("border-t border-b border-gray-100 bg-gray-50/50 py-5 w-full")
        stats_bar = page[stats_start:page.index('data-testid="who-built-this"', stats_start)]
        self.assertIn("grid-cols-2 sm:grid-cols-3 lg:grid-cols-5", stats_bar)
        self.assertIn("max-w-7xl", stats_bar)
        self.assertNotIn("Scientific Publications", stats_bar)

        expected = (
            (
                "Cited Records",
                "home-stat-cited-records",
                "Structured host, distribution, morphology, size, and ecological records from scientific literature",
            ),
            (
                "Scientific Sources",
                "home-stat-sources",
                "Peer-reviewed papers, taxonomic monographs, and curated scientific sources cited in the taxonomy browser",
            ),
        )
        for label, testid, title in expected:
            with self.subTest(label=label):
                block = self.stat_block(page, label)
                tag = self.stat_anchor(page, label)
                self.assertIn(f'href="{reverse("taxonomy_browser")}"', tag)
                self.assertIn(f'data-testid="{testid}"', tag)
                self.assertIn(f'title="{title}"', tag)
                self.assertIn("hover:opacity-75 transition-opacity", tag)
                self.assertIn("font-black text-gray-800 tracking-widest", block)
                self.assertIn("font-bold text-gray-600 uppercase tracking-widest mt-1", block)
                # Zero-state renders 0 cleanly via digit_groups
                self.assertIn('<span class="digit-group">0</span>', block)

    def test_home_page_has_its_own_title(self):
        page = self.page()
        self.assertIn("<title>Bark & Ambrosia Beetle Gallery</title>", page)


class LogoAndLabLinkTests(HomeTestCase):
    """home-logos, home-lab-link."""

    def test_sponsor_logos_are_visible_at_rest(self):
        page = self.page()
        footer = page[page.index("<footer"):page.index("</footer>")]
        self.assertIn("opacity-70", footer)
        self.assertNotIn("opacity-40", footer)

    def test_the_lab_link_is_underlined_and_the_full_stop_is_outside_it(self):
        page = self.page()
        tag = opening_tag(page, "University of Florida Forest Entomology Lab</a>")
        self.assertIn("underline", tag)
        self.assertIn("University of Florida Forest Entomology Lab</a>.", page)


class TeamHeadingTests(HomeTestCase):
    """home-created: "Team", not "Created by:"."""

    def heading_tag_and_text(self, page):
        team = page[page.index('id="team-section"'):]
        match = re.search(r"<h2\b[^>]*>\s*(.*?)\s*</h2>", team, re.S)
        self.assertIsNotNone(match, "no <h2> heading on the team section")
        start = match.start()
        return team[start:team.index(">", start) + 1], match.group(1).strip()

    def test_the_heading_says_team(self):
        page = self.team_page()
        _, text = self.heading_tag_and_text(page)
        self.assertEqual(text, "Team")
        self.assertNotIn("Created by", page)

    def test_the_heading_is_not_heavier_than_the_rest(self):
        page = self.team_page()
        tag, _ = self.heading_tag_and_text(page)
        self.assertNotIn("font-black", tag)


class TeamGridTests(HomeTestCase):
    """home-team, home-team-icons: a compact grid, 24px icons in 44px hit areas, no "|" separators, aria-labels."""

    def test_name_and_role_sit_on_one_line(self):
        page = self.team_page()
        self.assertIn("Christopher Marais", page)
        self.assertIn("Lead Full Stack Developer", page)

    def test_icons_are_24px_in_a_44px_hit_area_with_no_separators(self):
        page = self.team_page()
        team = page[page.index('id="team-section"'):page.index("Contributing institutions")]
        self.assertIn("w-11 h-11", team)   # 2.75rem = 44px
        self.assertIn("text-2xl", team)    # 1.5rem = 24px
        self.assertNotIn('text-gray-300 text-xs">|<', team)

    def test_every_icon_link_has_its_own_aria_label(self):
        page = self.team_page()
        team = page[page.index('id="team-section"'):page.index("Contributing institutions")]
        # One aria-label per github/linkedin/lab icon link; Andrew + Jiri (lab only) plus the rest (github/linkedin).
        self.assertGreaterEqual(team.count("aria-label="), 10)


class InstitutionsListTests(HomeTestCase):
    """home-institutions: left-aligned, two columns on desktop, top 10 then "Show all"."""

    def test_the_list_is_left_aligned_and_two_columns_on_desktop(self):
        page = self.team_page()
        tag = opening_tag(page, 'id="institutions-list"')
        self.assertIn("sm:columns-2", tag)   # numbered down the first column, then the second
        self.assertIn('id="institutions-section" class="mt-14 text-left"', page)

    def test_only_ten_institutions_show_by_default(self):
        page = self.team_page()
        start = page.index('id="institutions-list"')
        list_html = page[start:page.index("</ol>", start)]
        total = list_html.count("<li>") + list_html.count('<li class="institution-extra hidden">')
        extra = list_html.count('<li class="institution-extra hidden">')
        self.assertEqual(total - extra, 10)
        self.assertGreater(extra, 0)

    def test_a_show_all_button_exists_with_a_live_count(self):
        page = self.team_page()
        self.assertIn('id="institutions-toggle"', page)
        self.assertIn('<span><span id="institutions-toggle-label">Show all</span> <span id="institutions-count"></span></span>', page)
        self.assertIn("list.children.length", page)


class OneScreenHomeTests(HomeTestCase):
    """home-team: the home page is one screen; a compact "Who built this" line links to Our team and partners."""

    def test_the_home_page_links_to_the_team_page_instead_of_listing_everyone(self):
        page = self.page()
        self.assertIn('data-testid="who-built-this"', page)
        self.assertIn(f'href="{reverse("team")}"', page)
        team = page[page.rindex("<a ", 0, page.index('data-testid="team-button"')):]
        self.assertIn("btn-secondary", team[:team.index(">")])   # a button, not a text link (owner)
        self.assertIn('data-testid="team-button">Our team and partners ', page)
        self.assertNotIn('data-testid="team-button">Team and partners', page)
        self.assertNotIn('id="team-section"', page)
        self.assertNotIn('id="institutions-list"', page)
        self.assertNotIn("Christopher Marais", page)
        self.assertNotIn("snap-mandatory", page)

    def test_the_team_page_is_public_has_friendly_title_and_no_top_back_link(self):
        response = self.client.get(reverse("team"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(reverse("team"), "/team/")
        page = response.content.decode()
        self.assertIn("<title>Our team and partners | Bark & Ambrosia Beetle Gallery</title>", page)
        self.assertIn('<h1 class="page-title">Our team and partners</h1>', page)
        self.assertNotIn("&larr; Home", page)
        self.assertIn("github.com/ChristopherMarais/barkandambrosiagallery/discussions", page)


class HomeCardIconTests(HomeTestCase):
    """home-cards-icons, site-icons: the three cards use the sidebar's names and icons."""

    def hero(self):
        page = self.page()
        return page[page.index("</header>"):page.index("border-t border-b border-gray-100")]

    def test_the_cards_use_the_sidebar_icons(self):
        hero = self.hero()
        for icon in ("fi-rr-picture", "fi-rr-sparkles", "fi-rr-gamepad"):
            with self.subTest(icon=icon):
                self.assertIn(icon, hero)
        self.assertNotIn("fi-rr-bug ", hero)
        self.assertNotIn("fi-rr-play", hero)

    def test_the_cards_use_the_sidebar_names(self):
        hero = self.hero()
        self.assertIn(">Images</h2>", hero)
        self.assertIn(">Taxonomy</h2>", hero)
        self.assertIn(">AI identification</h2>", hero)
        self.assertIn(">Pathogens</h2>", hero)
        self.assertNotIn('data-testid="home-pathogens-preview-banner"', hero)
        self.assertNotIn(">Preview</span>", hero)
        self.assertNotIn("Browse Images", hero)


class TeamPageLayoutTests(HomeTestCase):
    """The Our team and partners page: people as cards grouped by team, a numbered institutions list, the funders."""

    def test_people_are_cards_with_initials_and_their_role(self):
        page = self.team_page()
        self.assertEqual(page.count('data-testid="team-person"'), 7)
        self.assertNotIn("Cleydson Silva", page)
        self.assertIn(">CM</span>", page)
        for group in ("Taxonomy", "Development", "Support"):
            self.assertIn(f'<h3 class="text-sm font-semibold text-gray-700">{group}</h3>', page)

    def test_the_institutions_are_a_numbered_ranking(self):
        page = self.team_page()
        self.assertIn('<ol id="institutions-list" class="list-decimal', page)

    def test_the_funders_are_named_under_their_logos_without_boxes_or_lazy_loading(self):
        page = self.team_page()
        start = page.index('id="funders-heading"')
        funders = page[start:page.index("</section>", start)]
        self.assertIn("National Science Foundation (NSF)", funders)
        self.assertIn("Florida Forest Service", funders)
        self.assertNotIn("border border-gray-200", funders)
        self.assertNotIn("rounded-2xl", funders)
        self.assertNotIn('loading="lazy"', funders)
        self.assertIn("h-20 sm:h-24 lg:h-28", funders)
        self.assertEqual(funders.count("width="), 4)
        self.assertEqual(funders.count("height="), 4)

    def test_team_container_aligns_with_main_and_footer(self):
        page = self.team_page()
        main = page[page.index("<main "):page.index("</main>")]
        self.assertNotIn("max-w-5xl mx-auto", main)
