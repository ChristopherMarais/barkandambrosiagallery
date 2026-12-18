"""
Site-wide Aspect terminology & aspect_label filter regression tests:
- aspect_label template filter handles single, 2-view tilted, 3-view tilted, generic oblique,
  Not a beetle, Unclear, legacy free text, and blank/None values cleanly.
- Specimen Detail and Image Browser render canonical and tilted aspects cleanly via aspect_label.
- Game home, standalone /game/orientation/, mixed /game/play/mixed/, How to Play, Unlocks,
  Stats, History, Settings, Scoring, and Annotate all use Aspect and show zero stale Orientation
  user-facing labels, while preserving URLs, mode keys, and badge slugs.
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import (
    areas,
    game_levels,
    game_mode_stats,
    game_rewards,
    orient_applied,
    orient_game,
)
from beetlesgallery.beetles_app.models import AreaGrant, OrientGameAnswer
from beetlesgallery.beetles_app.templatetags.beetle_tags import aspect_label
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class _VisibleCopyExtractor(HTMLParser):
    """Extract visible text and user-facing attributes (aria-label, title, placeholder), ignoring <script>/<style>."""

    _USER_ATTRS = frozenset(("aria-label", "title", "placeholder"))

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self.text_chunks = []
        self.attr_values = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth == 0:
            for key, val in attrs:
                if key in self._USER_ATTRS and val:
                    self.attr_values.append(val)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth == 0 and data.strip():
            self.text_chunks.append(data)

    def combined(self):
        return "\n".join(self.text_chunks + self.attr_values)


def _visible_copy(html):
    parser = _VisibleCopyExtractor()
    parser.feed(html)
    return parser.combined()


class AspectLabelFilterTests(SimpleTestCase):
    def test_formats_single_tilted_three_view_and_legacy_values(self):
        cases = (
            ("dorsal", "Dorsal"),
            ("Dorsal", "Dorsal"),
            ("lateral", "Lateral"),
            ("ventral", "Ventral"),
            ("frontal", "Frontal"),
            ("posterior", "Posterior"),
            ("dorsal+lateral", "Tilted: Dorsal + Lateral"),
            ("lateral+dorsal", "Tilted: Dorsal + Lateral"),
            ("dorso-lateral", "Tilted: Dorsal + Lateral"),
            ("dorsal+lateral+posterior", "Tilted: Dorsal + Lateral + Posterior"),
            ("lateral+posterior+ventral", "Tilted: Lateral + Ventral + Posterior"),
            ("oblique", "Tilted (unspecified)"),
            ("label", "Not a beetle"),
            ("unclear", "Unclear"),
            ("Unclear", "Unclear"),
            ("antennae", "antennae"),
            ("genitalia closeup", "genitalia closeup"),
            ("", ""),
            ("   ", ""),
            (None, ""),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(aspect_label(raw), expected)


class AspectMetadataAndBadgesTests(SimpleTestCase):
    def test_mode_key_urls_and_badge_slugs_preserved_with_aspect_labels(self):
        # Mode key stays "orient", display name is "Aspect"
        self.assertEqual(game_levels.ALL_GAME_MODE_MAP["orient"][1], "Aspect")
        self.assertEqual(reverse("orient_game"), "/game/orientation/")

        # Badge slugs stay intact; user-facing names/descriptions use Aspect
        self.assertIn("orient1", game_rewards.BADGES)
        self.assertIn("orient50", game_rewards.BADGES)
        self.assertIn("orient_proven", game_rewards.BADGES)
        for slug in ("orient1", "orient50", "orient_proven"):
            name, desc, _icon, _common = game_rewards.BADGES[slug]
            self.assertNotIn("orientation", name.lower())
            self.assertNotIn("orientation", desc.lower())
            self.assertIn("aspect", (name + " " + desc).lower())

        # Area description and revert copy use Aspect
        play_switch = next(s for s in areas.SWITCHES if s.key == areas.GAME_PLAY)
        self.assertIn("Aspect", play_switch.description)
        self.assertNotIn("Orientation", play_switch.description)
        for msg in orient_applied.REVERT_MESSAGES.values():
            self.assertIn("aspect", msg.lower())
            self.assertNotIn("orientation", msg.lower())

        # Mode loss tip uses Aspect
        self.assertIn("Aspect", game_mode_stats._EXTRA_MODE_TIPS["orient"])
        self.assertNotIn("Orientation", game_mode_stats._EXTRA_MODE_TIPS["orient"])


class SiteWideAspectPagesTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.admin = User.objects.create_superuser("aspect_admin", "aspect_admin@example.com", "pw")
        for area in (areas.ANNOTATE, areas.VALIDATE, areas.BOXES, areas.GAME_ADMIN):
            AreaGrant.objects.get_or_create(user=self.admin, area=area)
        self.player = User.objects.create_user("aspect_player", password="pw")
        self.taxon = make_taxon(
            valid_species_id="ASP-1",
            scientific_name="Xyleborus aspectus",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="aspectus",
        )
        self.img_tilted = make_image(image_file="tests/aspect_tilted.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi_tilted = make_beetle(image=self.img_tilted, taxon=self.taxon, bbox="validated", aspect="dorsal+lateral")

        self.img_single = make_image(image_file="tests/aspect_single.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi_single = make_beetle(image=self.img_single, taxon=self.taxon, bbox="validated", aspect="dorsal")

        self.img_legacy = make_image(image_file="tests/aspect_legacy.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi_legacy = make_beetle(image=self.img_legacy, taxon=self.taxon, bbox="validated", aspect="antennae")

        self.img_blank = make_image(image_file="tests/aspect_blank.jpg", image_width=800, image_height=600, is_validated=True)
        self.roi_blank = make_beetle(image=self.img_blank, taxon=self.taxon, bbox="validated", aspect="")

    def test_specimen_detail_and_image_browser_format_tilted_single_and_legacy_aspects(self):
        self.client.force_login(self.player)

        # Specimen Detail: tilted, single, legacy, and blank fallback
        tilted_html = self.client.get(reverse("beetle_detail", args=[self.roi_tilted.id])).content.decode()
        self.assertIn(">Aspect</dt>", tilted_html)
        self.assertIn(">Tilted: Dorsal + Lateral</dd>", tilted_html)
        self.assertNotIn(">dorsal+lateral</dd>", tilted_html)

        single_html = self.client.get(reverse("beetle_detail", args=[self.roi_single.id])).content.decode()
        self.assertIn(">Dorsal</dd>", single_html)

        legacy_html = self.client.get(reverse("beetle_detail", args=[self.roi_legacy.id])).content.decode()
        self.assertIn(">antennae</dd>", legacy_html)

        blank_html = self.client.get(reverse("beetle_detail", args=[self.roi_blank.id])).content.decode()
        self.assertIn(">—</dd>", blank_html)

        # Image Browser shell active aspect filter pill & partial card view
        browser_shell = self.client.get(
            reverse("beetles_image_browser"), {"aspect": "dorsal+lateral"},
        ).content.decode()
        self.assertIn("Aspect: Tilted: Dorsal + Lateral", browser_shell)
        self.assertNotIn("orientation", _visible_copy(browser_shell).lower())

        browser_cards = self.client.get(
            reverse("beetles_image_browser"), {"aspect": "dorsal+lateral", "partial": "1"},
        ).content.decode()
        self.assertIn(">Tilted: Dorsal + Lateral</dd>", browser_cards)
        self.assertNotIn(">dorsal+lateral</dd>", browser_cards)
        self.assertNotIn("orientation", _visible_copy(browser_cards).lower())

    def test_game_and_annotate_pages_use_aspect_with_zero_stale_orientation_copy(self):
        # Seed one answered Aspect check so Stats & History render populated Aspect sections too
        OrientGameAnswer.objects.create(
            player=self.player,
            beetle=self.roi_tilted,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="dorsal+lateral",
            choice="dorsal+lateral",
            correct=True,
            points=2.0,
        )

        self.client.force_login(self.player)
        player_pages = (
            ("game_home", reverse("game_home"), "Aspect"),
            ("orient_game", reverse("orient_game"), "How Aspect works"),
            ("game_play_mixed", reverse("game_play", args=["mixed"]), "Which aspect is shown?"),
            ("game_how", reverse("game_how"), "Aspect"),
            ("game_unlocks", reverse("game_unlocks"), "Aspect"),
            ("game_leaderboard", reverse("game_leaderboard"), "Aspect"),
            ("game_history", reverse("game_history") + "?day=all", "Aspect"),
        )
        for name, url, must_have in player_pages:
            with self.subTest(page=name):
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200)
                visible = _visible_copy(res.content.decode())
                self.assertIn(must_have, visible)
                self.assertNotIn("orientation", visible.lower(), f"Stale 'orientation' copy on {name}")

        # Admin / Curator pages: Game Settings, Game Scoring, and Image Annotation
        self.client.force_login(self.admin)
        admin_pages = (
            ("game_settings", reverse("game_settings"), "Aspect proposals"),
            ("game_scoring", reverse("game_scoring"), "Aspect"),
            ("tool_annotate", reverse("tool_annotate"), "Image annotation"),
        )
        for name, url, must_have in admin_pages:
            with self.subTest(page=name):
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200)
                visible = _visible_copy(res.content.decode())
                self.assertIn(must_have, visible)
                self.assertNotIn("orientation", visible.lower(), f"Stale 'orientation' copy on {name}")

        # Verify tool_annotate.html inline JS user-facing strings use Aspect, never Orientation
        annot_src = (TEMPLATES / "tool_annotate.html").read_text(encoding="utf-8")
        for expected in (
            ">Aspect</label>",
            "Select aspect",
            'aria-label="Aspect choices"',
            "Aspect from the game",
            "Aspect proposal",
            "Restore the aspect this ROI had before the game set it?",
            "Could not revert the aspect.",
            "Set this ROI's aspect to ${label}?",
            "Could not save the aspect decision.",
        ):
            self.assertIn(expected, annot_src)
        for stale in (
            ">Orientation</label>",
            "Select orientation",
            'aria-label="Orientation choices"',
            "Orientation from the game",
            "Orientation proposal",
            "Restore the orientation this ROI had before the game set it?",
            "Could not revert the orientation.",
            "Set this ROI's orientation to",
            "Could not save the orientation decision.",
        ):
            self.assertNotIn(stale, annot_src)
