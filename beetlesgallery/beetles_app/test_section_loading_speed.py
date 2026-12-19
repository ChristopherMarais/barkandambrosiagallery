"""
Regression tests for top-level section navigation speed, incremental loading,
cache invalidation, permission isolation, and removal of the Home Pathogens Preview badge.
"""
import shutil
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    access_switches,
    areas,
    auth_sessions,
    game,
    game_podium,
    ibbi_species,
    interaction_data,
    taxonomy_cache,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameReader
from beetlesgallery.beetles_app.models import (
    AccessRequest,
    AnswerPoints,
    AreaGrant,
    GameAnswer,
    GameRound,
    InteractionProposal,
    KnowledgeRelease,
    PathogenInteraction,
    PlayerScore,
    UserActiveSession,
)
from beetlesgallery.beetles_app.morph_game_models import MorphGamePlayer
from beetlesgallery.beetles_app.orient_game_models import OrientGamePlayer
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import CLASSIFIER_GALLERY_EXAMPLES, USER_DIRECTORY_PAGE_SIZE

User = get_user_model()


class SectionLoadingSpeedTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.basic = User.objects.create_user(
            username="speed_basic",
            email="speed_basic@example.com",
            password="pw",
        )
        self.other = User.objects.create_user(
            username="speed_other",
            email="speed_other@example.com",
            password="pw",
        )
        AreaGrant.objects.create(user=self.basic, area=areas.GAME_PLAY, allowed=True)
        AreaGrant.objects.create(user=self.other, area=areas.GAME_PLAY, allowed=True)

        self.taxon = make_taxon(
            valid_species_id="9910",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )
        self.image = make_image(image_file="originals/aa/bb/speed_test.jpg")
        self.beetle = make_beetle(image=self.image, taxon=self.taxon, bbox="validated")
        PathogenInteraction.objects.create(
            record_number="1",
            beetle_host="Ips typographus",
            beetle_host_id="9910",
            pathogen="Beauveria bassiana",
            category="Fungi",
            year="2020",
            title="Speed test paper",
            validation_type="virulence test",
        )
        InteractionProposal.objects.create(
            beetle_name="Ips typographus",
            partner_name="Metarhizium anisopliae",
            category="Fungi",
            status=InteractionProposal.Status.PROPOSED,
        )
        AccessRequest.objects.create(
            user=self.basic,
            name="Speed Basic",
            email=self.basic.email,
            status=AccessRequest.Status.PENDING,
            email_verified_at=timezone.now(),
        )

        # Seed active play data for self.basic so Play Home exercises the active-player path too
        rnd = GameRound.objects.create(
            player=self.basic,
            mode="mixed",
            items=[],
            finished_at=timezone.now() - timedelta(hours=1),
        )
        ans = GameAnswer.objects.create(
            round=rnd,
            player=self.basic,
            mode="classify",
            index=0,
            roi=self.beetle,
            is_check=True,
            correct_subfamily=True,
            correct_tribe=True,
            correct_genus=True,
            correct_species=True,
        )
        AnswerPoints.objects.create(answer=ans, points=25.0)
        PlayerScore.objects.create(
            player=self.basic,
            score=125.0,
            rating=0.82,
            accuracy=0.90,
            judged=12,
            viewed=20,
            labelled=18,
        )
        OrientGamePlayer.objects.create(
            player=self.basic, answers=5, checks=4, checks_right=4, points=15.0, proven=False
        )
        MorphGamePlayer.objects.create(
            player=self.basic, answers=3, pins=3, checks=2, checks_right=2, points=10.0, proven=False
        )
        FactGameReader.objects.create(
            player=self.basic, answers=2, checks=2, checks_right=2, points=20.0, proven=False
        )

    def _measure_warm_queries(self, url):
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200, url)
        with CaptureQueriesContext(connection) as ctx:
            second = self.client.get(url)
        self.assertEqual(second.status_code, 200, url)
        return second, len(ctx.captured_queries), [q["sql"] for q in ctx.captured_queries]

    def test_warm_section_entry_query_counts_stay_minimal_for_basic_user(self):
        self.client.force_login(self.basic)
        # Warm active session entry once
        UserActiveSession.objects.update_or_create(
            user=self.basic,
            defaults={"session_key": self.client.session.session_key or "k", "device_label": "Chrome on Linux"},
        )
        budgets = [
            ("home", reverse("image_browser"), 2),
            ("images", reverse("beetles_image_browser"), 2),
            ("taxonomy", reverse("taxonomy_browser"), 2),
            ("ai", reverse("tool_classify"), 2),
            ("play", reverse("game_home"), 3),
            ("account", reverse("my_account"), 2),
            ("pathogens", reverse("interactions_preview"), 2),
        ]
        for label, url, max_queries in budgets:
            with self.subTest(section=label):
                _res, count, sqls = self._measure_warm_queries(url)
                self.assertLessEqual(
                    count,
                    max_queries,
                    f"{label} ran {count} warm queries (budget <= {max_queries}): {sqls}",
                )

    def test_warm_section_entry_query_counts_stay_minimal_for_superuser(self):
        self.client.force_login(self.superuser)
        UserActiveSession.objects.update_or_create(
            user=self.superuser,
            defaults={"session_key": self.client.session.session_key or "k2", "device_label": "Firefox on Linux"},
        )
        budgets = [
            ("home", reverse("image_browser"), 2),
            ("images", reverse("beetles_image_browser"), 2),
            ("taxonomy", reverse("taxonomy_browser"), 2),
            ("ai", reverse("tool_classify"), 2),
            ("play", reverse("game_home"), 3),
            ("account", reverse("my_account"), 2),
            ("pathogens", reverse("interactions_preview"), 2),
        ]
        for label, url, max_queries in budgets:
            with self.subTest(section=label):
                _res, count, sqls = self._measure_warm_queries(url)
                self.assertLessEqual(
                    count,
                    max_queries,
                    f"{label} (superuser) ran {count} warm queries (budget <= {max_queries}): {sqls}",
                )

    def test_home_pathogens_card_has_no_preview_banner(self):
        self.client.force_login(self.basic)
        html = self.client.get(reverse("image_browser")).content.decode()
        self.assertIn('data-testid="home-pathogens-link"', html)
        self.assertNotIn('data-testid="home-pathogens-preview-banner"', html)
        self.assertNotIn(">Preview</span>", html)

    def test_person_switches_cache_invalidates_and_isolates_users(self):
        cache.clear()
        self.assertEqual(areas.person_switches(self.basic), ({areas.GAME_PLAY}, set()))
        with self.assertNumQueries(0):
            self.assertEqual(areas.person_switches(self.basic), ({areas.GAME_PLAY}, set()))
        # Granting an area to self.basic immediately invalidates self.basic without affecting self.other
        access_switches.set_person(
            self.basic,
            {areas.DOWNLOAD: access_switches.GIVEN},
            self.superuser,
            access_switches.ACCOUNT,
        )
        self.assertIn(areas.DOWNLOAD, areas.person_switches(self.basic)[0])
        self.assertNotIn(areas.DOWNLOAD, areas.person_switches(self.other)[0])

    def test_active_session_cache_invalidates_on_update(self):
        cache.clear()
        UserActiveSession.objects.update_or_create(
            user=self.basic,
            defaults={"session_key": "sess-1", "device_label": "Safari on macOS"},
        )
        first = auth_sessions.get_user_active_session(self.basic)
        self.assertEqual(first.device_label, "Safari on macOS")
        with self.assertNumQueries(0):
            second = auth_sessions.get_user_active_session(self.basic)
        self.assertEqual(second.device_label, "Safari on macOS")

        UserActiveSession.objects.update_or_create(
            user=self.basic,
            defaults={"session_key": "sess-2", "device_label": "Chrome on Windows"},
        )
        updated = auth_sessions.get_user_active_session(self.basic)
        self.assertEqual(updated.device_label, "Chrome on Windows")

    def test_taxonomy_flags_and_ibbi_species_cache_invalidate_on_writes(self):
        cache.clear()
        self.assertEqual(taxonomy_cache.get_browser_shell_flags(), (True, False))
        with self.assertNumQueries(0):
            self.assertEqual(taxonomy_cache.get_browser_shell_flags(), (True, False))

        KnowledgeRelease.objects.create(version="2026.9", facts=1, sources=1)
        self.assertEqual(taxonomy_cache.get_browser_shell_flags(), (True, True))

        data1 = ibbi_species.page_data()
        with self.assertNumQueries(0):
            data2 = ibbi_species.page_data()
        self.assertEqual(data1, data2)

        make_taxon(
            valid_species_id="2210",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xylosandrus",
            species="germanus",
            scientific_name="Xylosandrus germanus",
        )
        refreshed = ibbi_species.page_data()
        leaves = [
            leaf
            for sub in refreshed["lists"]["65_species"]["tree"]
            for tribe in sub["children"]
            for genus in tribe["children"]
            for leaf in genus["children"]
        ]
        self.assertIn({"name": "Xylosandrus germanus", "id": "2210"}, leaves)

    def test_classifier_gallery_examples_cache_never_leaks_originals_across_users(self):
        media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_dir, ignore_errors=True)
        with override_settings(MEDIA_ROOT=media_dir):
            cache.clear()
            ex_id = uuid.UUID(CLASSIFIER_GALLERY_EXAMPLES[0]["asset"])
            sha = "a" * 64
            rel = f"originals/aa/aa/{sha}.jpg"
            full = Path(media_dir) / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(b"\xff\xd8\xff\xd9")
            asset = make_image(id=ex_id, image_file=rel, image_sha256=sha)

            # Warm cache as superuser (who has original access)
            self.client.force_login(self.superuser)
            admin_html = self.client.get(reverse("tool_classify")).content.decode()
            self.assertIn(asset.display_url, admin_html)

            # Anonymous visitor MUST still receive preview URL only, never /media/originals/ or /media/display/
            self.client.logout()
            anon_html = self.client.get(reverse("tool_classify")).content.decode()
            self.assertNotIn("/media/originals/", anon_html)
            self.assertNotIn("/media/display/", anon_html)
            self.assertIn(asset.preview_url, anon_html)

    def test_play_home_cache_invalidates_on_new_answers_and_isolates_players(self):
        self.client.force_login(self.basic)
        r1 = self.client.get(reverse("game_home"))
        self.assertEqual(r1.context["rewards"]["today"], 1)
        self.assertEqual(r1.context["score"].score, 125.0)

        # Second player sees their own zeroed stats, never self.basic's cached aggregates
        self.client.force_login(self.other)
        r_other = self.client.get(reverse("game_home"))
        self.assertEqual(r_other.context["rewards"]["today"], 0)
        self.assertEqual(r_other.context["score"].score, 0.0)

        # Adding a new answer for self.basic invalidates their Play Home aggregate cache immediately
        rnd2 = GameRound.objects.create(player=self.basic, mode="mixed", items=[], finished_at=timezone.now())
        ans2 = GameAnswer.objects.create(
            round=rnd2,
            player=self.basic,
            mode="classify",
            index=0,
            roi=self.beetle,
            is_check=True,
            correct_species=True,
        )
        AnswerPoints.objects.create(answer=ans2, points=15.0)
        self.client.force_login(self.basic)
        r2 = self.client.get(reverse("game_home"))
        self.assertEqual(r2.context["rewards"]["today"], 2)

    def test_podium_standings_cache_and_seen_short_circuit(self):
        last_week = game.week_start() - timedelta(days=7)
        rnd = GameRound.objects.create(player=self.basic, mode="classify", items=[])
        ans = GameAnswer.objects.create(
            round=rnd,
            player=self.basic,
            mode="classify",
            index=0,
            roi=self.beetle,
            is_check=True,
            correct_species=True,
        )
        GameAnswer.objects.filter(pk=ans.pk).update(answered_at=last_week + timedelta(days=2))
        AnswerPoints.objects.create(answer=ans, points=40.0)

        rows1 = game_podium.standings(last_week, game.week_start())
        self.assertEqual(len(rows1), 1)
        with self.assertNumQueries(0):
            rows2 = game_podium.standings(last_week, game.week_start())
        self.assertEqual(rows2[0]["points"], 40)

        # First visit marks podium seen; second visit skips podium query completely
        self.client.force_login(self.other)
        first_html = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="podium"', first_html)
        second_html = self.client.get(reverse("game_home")).content.decode()
        self.assertNotIn('data-testid="podium"', second_html)

    def test_account_user_directory_pagination_search_edit_pinning_and_access_control(self):
        extra_users = [
            User.objects.create_user(
                username=f"dir_user_{i:02d}",
                email=f"dir_user_{i:02d}@example.com",
                password="pw",
            )
            for i in range(USER_DIRECTORY_PAGE_SIZE + 5)
        ]
        oldest_extra = extra_users[0]

        # Access control on JSON endpoint
        self.client.logout()
        anon_res = self.client.get(reverse("my_account_users"))
        self.assertEqual(anon_res.status_code, 302)

        self.client.force_login(self.basic)
        basic_res = self.client.get(reverse("my_account_users"))
        self.assertEqual(basic_res.status_code, 403)

        # Superuser page 1 renders bounded slice with Load more button
        self.client.force_login(self.superuser)
        res = self.client.get(reverse("my_account"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.context["users_list"]), USER_DIRECTORY_PAGE_SIZE)
        self.assertTrue(res.context["users_has_more"])
        self.assertGreaterEqual(res.context["users_total_count"], USER_DIRECTORY_PAGE_SIZE + 5)
        html = res.content.decode()
        self.assertIn('data-testid="user-directory-load-more"', html)
        self.assertIn('data-testid="user-directory-search"', html)

        # ?edit=<id> pins an older user onto page 1 so the edit modal auto-opens cleanly
        edit_res = self.client.get(reverse("my_account") + f"?edit={oldest_extra.id}")
        self.assertEqual(edit_res.status_code, 200)
        self.assertIn(f'data-user-id="{oldest_extra.id}"', edit_res.content.decode())

        # Incremental page 2 and search query
        page2 = self.client.get(reverse("my_account_users"), {"page": 2}).json()
        self.assertEqual(page2["page"], 2)
        self.assertGreater(len(page2["users"]), 0)
        self.assertFalse(page2["has_more"])

        search = self.client.get(reverse("my_account_users"), {"q": "dir_user_00"}).json()
        self.assertEqual([u["username"] for u in search["users"]], ["dir_user_00"])
        self.assertEqual(search["total_count"], 1)

        # Creating a new user invalidates both assignable_users and Account user directory page 1 cache
        newest = User.objects.create_user(username="brand_new_account", email="new@example.com", password="pw")
        refreshed = self.client.get(reverse("my_account"))
        self.assertIn(newest.username, [u["username"] for u in refreshed.context["users_list"]])
        gallery_res = self.client.get(reverse("beetles_image_browser"))
        self.assertIn(newest.username, [u["username"] for u in gallery_res.context["assignable_users"]])

    def test_pathogens_lazy_loads_master_table_and_caches_json_with_invalidation(self):
        self.client.force_login(self.superuser)
        res = self.client.get(reverse("interactions_preview"))
        html = res.content.decode()
        self.assertIn("function loadMasterData()", html)
        self.assertIn("loadMasterData();", html)
        self.assertEqual(res.context["waiting_interaction_proposals"], 1)

        # JSON endpoints cache responses and set Cache-Control
        for name in ("interactions_records", "interactions_hosts", "interactions_references"):
            first = self.client.get(reverse(name))
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first["Cache-Control"], "private, max-age=60")
            with self.assertNumQueries(2):  # session + auth_user only
                second = self.client.get(reverse(name))
            self.assertEqual(second.json(), first.json())

        # Saving a new PathogenInteraction invalidates summary and JSON caches immediately
        PathogenInteraction.objects.create(
            record_number="2",
            beetle_host="Dendroctonus ponderosae",
            beetle_host_id="9911",
            pathogen="Grosmannia clavigera",
            category="Fungi",
            year="2021",
            title="Second paper",
        )
        self.assertEqual(len(self.client.get(reverse("interactions_records")).json()), 2)
        self.assertEqual(interaction_data.page_summary()["stats"]["records"], 2)

        # Updating InteractionProposal invalidates waiting proposals count immediately
        InteractionProposal.objects.create(
            beetle_name="Ips typographus",
            partner_name="Cordyceps militaris",
            category="Fungi",
            status=InteractionProposal.Status.PROPOSED,
        )
        res_after = self.client.get(reverse("interactions_preview"))
        self.assertEqual(res_after.context["waiting_interaction_proposals"], 2)

    def test_account_and_home_copy_contain_no_prose_dashes(self):
        self.client.force_login(self.superuser)
        for url in (reverse("image_browser"), reverse("my_account")):
            html = self.client.get(url).content.decode()
            for marker in ('data-testid="home-pathogens-link"', 'data-testid="user-directory-count"'):
                if marker in html:
                    start = html.index(marker)
                    snippet = html[start : start + 300]
                    for forbidden in ("\u2014", "\u2013", " - "):
                        self.assertNotIn(forbidden, snippet)
