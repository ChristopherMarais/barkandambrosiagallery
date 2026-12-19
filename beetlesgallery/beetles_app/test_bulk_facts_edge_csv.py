"""
Tests for PR-T2:
  1. Edge-list CSV (.csv and .csv.gz) Postgres COPY loader in merge and replace modes
     (all 17 fact predicates, 3 DNA predicates, 4 metadata edge types, flexible aliases,
     deterministic fact_id, multi-source facts, taxon_name fallback, glance & shared refresh,
     and preservation of user edits/votes/comments/flags).
  2. Shared MEDIA_ROOT/.knowledge_uploads storage blocked with HTTP 404 + HEAVY_QUEUE Celery route.
  3. 100% modal-based /taxonomy/data/ hub (Bulk upload facts, Bulk update facts, Species
     reference tables, Edit history), 1-click example CSV download, direct AJAX upload/queue,
     zero "Check release", and zero back buttons.
  4. Security rejections (extension, columns, size, gzip, javascript: URLs stripped, zero raw
     exception text leaked to HTTP responses).

Uses tiny synthetic fixtures only (never real knowledge-graph data or real counts).
"""
import csv
import gzip
import io
import json
import tempfile
import uuid
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery import urls as project_urls
from beetlesgallery.beetles_app import (
    areas,
    chunked_upload,
    knowledge_edge_csv,
    knowledge_load_web,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    KnowledgeComment,
    KnowledgeConflict,
    KnowledgeDescription,
    KnowledgeEdit,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeLoadJob,
    KnowledgeSource,
    KnowledgeTaxon,
    KnowledgeVote,
    Synonym,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

User = get_user_model()


def csv_bytes(rows, fieldnames=None):
    if fieldnames is None:
        seen = []
        for row in rows:
            for col in row:
                if col not in seen:
                    seen.append(col)
        fieldnames = seen
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def gz_bytes(raw):
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(raw)
    return buf.getvalue()


class _TagCollector(HTMLParser):
    """Minimal HTMLParser helper for asserting tag structure without HTML regexes."""

    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class EdgeCsvLoaderTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(override_settings(KNOWLEDGE_UPLOAD_DIR=self.tmp.name, FACTS_IN_BACKGROUND=False))
        self.t1 = make_taxon(
            valid_species_id="T-1",
            scientific_name="Testus unus",
            genus="Testus",
            tribe="Testini",
            subfamily="Testinae",
        )
        self.t2 = make_taxon(
            valid_species_id="T-2",
            scientific_name="Testus duo",
            genus="Testus",
            tribe="Testini",
            subfamily="Testinae",
        )
        self.t3 = make_taxon(
            valid_species_id="T-3",
            scientific_name="Testus tres",
            genus="Testus",
            tribe="Testini",
            subfamily="Testinae",
        )
        Synonym.objects.create(taxon=self.t2, name_id="SYN-2", described_scientific_name="Oldtestus secundus")

    def _write_file(self, name, raw_bytes):
        path = Path(self.tmp.name) / name
        path.write_bytes(raw_bytes)
        return path

    def test_all_predicates_metadata_aliases_and_gzip_load(self):
        """Every fact, DNA, and metadata predicate loads cleanly from .csv.gz with case-insensitive aliases."""
        rows = [
            # All 17 standard fact predicates
            {"subject": "species:T-1", "relation": "has_host", "object_label": "Pinus alpha", "object": "gbif:10",
             "group": "Pinaceae", "aspect": "breeding host", "level": "high",
             "citation": "Author A (2020). <i>Host</i> paper.", "year": "2020", "doi": "10.1000/host1",
             "url": "https://example.org/h1", "where": "p. 10"},
            # Second source for the exact same host fact (omitted fact_id -> deterministic merge -> works=2)
            {"subject": "T-1", "relation": "has_host", "object_label": "Pinus alpha", "object": "gbif:10",
             "group": "Pinaceae", "aspect": "breeding host",
             "citation": "Author B (2021). Second host paper.", "year": "2021", "doi": "10.1000/host2",
             "url": "https://example.org/h2", "where": "p. 20", "second_hand": "true", "by_computer": "true"},
            {"subject": "species:T-1", "relation": "recorded_on_plant", "object_label": "Abies beta", "object": "gbif:11",
             "group": "Pinaceae"},
            {"subject": "species:T-1", "relation": "not_a_host", "object_label": "Quercus gamma", "object": "gbif:12",
             "group": "Fagaceae"},
            {"subject": "species:T-1", "relation": "has_fungal_associate", "object_label": "Ophiostoma delta",
             "object": "gbif:13", "group": "Ophiostomataceae"},
            {"subject": "species:T-1", "relation": "has_natural_enemy", "object_label": "Mite epsilon",
             "object": "gbif:14", "group": "mites", "aspect": "predator"},
            {"subject": "species:T-1", "relation": "has_associated_organism", "object_label": "Nematode zeta",
             "object": "gbif:15", "group": "nematodes"},
            {"subject": "species:T-1", "relation": "not_associated_with", "object_label": "Fungus eta",
             "section": "fungi", "object": "gbif:16", "group": "FungiFam"},
            {"subject": "species:T-1", "relation": "occurs_in", "object_label": "Mexico", "object": "country:MX",
             "region": "North America", "aspect": "introduced",
             "citation": "Place Paper (2019).", "year": "2019", "url": "https://example.org/mx"},
            {"subject": "species:T-1", "relation": "intercepted_in", "object_label": "Canada", "object": "country:CA",
             "group": "Canada"},
            {"subject": "species:T-1", "relation": "regulated_in", "object_label": "Japan", "object": "country:JP",
             "group": "Japan"},
            {"subject": "species:T-1", "relation": "has_measurement", "object_label": "2.1-2.5 mm",
             "aspect": "body length", "sex": "female"},
            {"subject": "species:T-1", "relation": "larger_than", "object_label": "Testus duo"},
            {"subject": "species:T-1", "relation": "smaller_than", "object_label": "Testus tres"},
            {"subject": "species:T-1", "relation": "similar_size_to", "object_label": "Testus duo"},
            {"subject": "species:T-1", "relation": "has_character_state", "object_label": "flat",
             "object": "frons.shape", "group": "frons", "region": "head", "aspect": "shape", "fact_id": "f-trait-1"},
            {"subject": "species:T-1", "relation": "has_character_value", "object_label": "1.5",
             "object": "frons.ratio", "group": "frons", "region": "head", "aspect": "ratio", "sex": "male"},
            {"subject": "species:T-1", "relation": "has_comparison", "object_label": "elytra > pronotum",
             "group": "elytra", "region": "elytra", "aspect": "comparison"},
            # Disputing evidence test (supports=false -> against=1, disputed=True)
            {"subject": "species:T-1", "relation": "has_character_state", "object_label": "flat",
             "object": "frons.shape", "group": "frons", "region": "head", "aspect": "shape", "fact_id": "f-trait-1",
             "citation": "Disputer (1998).", "year": "1998", "supports": "false"},
            # All 3 DNA predicates
            {"subject": "species:T-1", "relation": "has_sequences", "object_label": "COI", "object": "marker:COI",
             "aspect": "3 sequences", "source_id": "ncbi:nuccore", "citation": "NCBI", "source_kind": "database",
             "url": "https://example.org/coi"},
            {"subject": "species:T-1", "relation": "has_genome_assembly", "object_label": "GCA_000001",
             "object": "assembly:GCA_000001"},
            {"subject": "species:T-1", "relation": "has_reads_in", "object_label": "SRR000001", "object": "sra:SRR000001"},
            # taxon_name fallback: scientific name, synonym, and higher rank name (sourced so unanimous rollup qualifies)
            {"taxon_name": "Oldtestus secundus", "relation": "has_host", "object_label": "Pinus alpha",
             "object": "gbif:10", "group": "Pinaceae", "citation": "Author A (2020). Host paper.", "doi": "10.1000/host1"},
            {"taxon_name": "Testus tres", "relation": "has_host", "object_label": "Pinus alpha",
             "object": "gbif:10", "group": "Pinaceae", "citation": "Author A (2020). Host paper.", "doi": "10.1000/host1"},
            {"taxon_name": "Testus", "relation": "has_host", "object_label": "Pinus alpha",
             "object": "gbif:10", "group": "Pinaceae", "citation": "Author A (2020). Host paper.", "doi": "10.1000/host1"},
            # All 4 metadata predicates (including javascript: URL stripping check!)
            {"subject": "species:T-1", "relation": "has_description", "object_label": "Orig (1890). <i>Testus</i>.",
             "year": "1890", "url": "javascript:alert(1)", "extra": json.dumps({"original": True})},
            {"subject": "species:T-1", "relation": "has_key", "object_label": "Key to Testus",
             "citation": "KeyAuth (1985)", "year": "1985", "url": "https://example.org/key",
             "extra": json.dumps({"complete": True})},
            {"subject": "species:T-1", "relation": "has_conflict", "object_label": "frons shape",
             "extra": json.dumps({
                 "conflict_id": "conf-1",
                 "kind": "different character state",
                 "side_a": "flat",
                 "side_b": "convex",
                 "facts_a": ["f-trait-1"],
                 "facts_b": ["f-trait-2"],
             })},
            {"subject": "species:T-1", "relation": "has_size_summary", "object_label": "",
             "extra": json.dumps({"length_mm": 2.3, "length_min": 2.1, "length_max": 2.5})},
            {"subject": "genus:Testus", "relation": "has_size_summary", "object_label": "",
             "extra": json.dumps({"length_mm": 2.2, "length_min": 1.8, "length_max": 2.7})},
        ]

        path = self._write_file("full.csv.gz", gz_bytes(csv_bytes(rows)))
        release, hidden, n_facts, n_sources = knowledge_edge_csv.load(path, "v1.0-edge", mode="replace")

        self.assertEqual(release.version, "v1.0-edge")
        self.assertEqual(hidden, 0)
        self.assertEqual(n_facts, 23)  # 17 T-1 facts + 3 DNA + T-2 + T-3 + genus:Testus
        self.assertGreaterEqual(n_sources, 4)

        # Multi-source deterministic fact_id merged both rows and auto-counted works=2
        host_fact = KnowledgeFact.objects.get(subject="species:T-1", predicate="has_host", label="Pinus alpha")
        self.assertTrue(host_fact.fact_id.startswith("edge:"))
        self.assertEqual(host_fact.works, 2)
        self.assertEqual(host_fact.evidence.count(), 2)
        self.assertEqual(
            KnowledgeSource.objects.get(source_id="doi:10.1000/host1").citation,
            "Author A (2020). Host paper.",
        )

        # not_associated_with honors explicit section="fungi"
        self.assertEqual(
            KnowledgeFact.objects.get(subject="species:T-1", predicate="not_associated_with").section,
            KnowledgeFact.Section.FUNGI,
        )

        # Disputed fact auto-counted against=1 and disputed=True
        trait_fact = KnowledgeFact.objects.get(fact_id="f-trait-1")
        self.assertEqual(trait_fact.against, 1)
        self.assertTrue(trait_fact.disputed)

        # Synonym & higher-taxon fallback resolved correctly
        self.assertTrue(KnowledgeFact.objects.filter(subject="species:T-2", predicate="has_host").exists())
        self.assertTrue(KnowledgeFact.objects.filter(subject="genus:Testus", predicate="has_host").exists())

        # Metadata tables loaded & javascript: URL stripped
        desc = KnowledgeDescription.objects.get(subject="species:T-1")
        self.assertTrue(desc.original)
        self.assertEqual(desc.citation, "Orig (1890). Testus.")
        self.assertEqual(desc.url, "")

        key = KnowledgeKey.objects.get(subject="species:T-1")
        self.assertTrue(key.complete)
        self.assertEqual(key.url, "https://example.org/key")

        conflict = KnowledgeConflict.objects.get(conflict_id="conf-1")
        self.assertEqual((conflict.side_a, conflict.side_b, conflict.facts_a), ("flat", "convex", ["f-trait-1"]))

        # KnowledgeTaxon size summaries, glance, and shared group summaries populated
        kt1 = KnowledgeTaxon.objects.get(subject="species:T-1")
        self.assertEqual((kt1.length_mm, kt1.length_min, kt1.length_max), (2.3, 2.1, 2.5))
        self.assertIn("hosts", kt1.glance)
        self.assertIn("MX", kt1.glance.get("countries", {}))
        self.assertEqual(kt1.glance["countries"]["MX"][2], "introduced")

        kt_genus = KnowledgeTaxon.objects.get(subject="genus:Testus")
        self.assertEqual(kt_genus.length_mm, 2.2)
        self.assertIn("shared", kt_genus.glance)
        self.assertIn("hosts", kt_genus.glance["shared"])

        # Taxonomy Browser immediately renders uploaded facts on species & genus panels
        self.client.force_login(self.user)
        sp_resp = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"})
        self.assertContains(sp_resp, "Pinus alpha")
        self.assertContains(sp_resp, "Key to Testus")

    def test_merge_mode_idempotency_multi_source_and_preserves_existing_facts(self):
        """Merge mode adds/updates without hiding unrelated facts and is idempotent on re-upload."""
        batch1 = self._write_file("b1.csv", csv_bytes([
            {"taxon_id": "species:T-1", "predicate": "has_host", "value": "Pinus one", "target": "gbif:1",
             "group": "Pinaceae", "source_doi": "10.1000/s1", "source_citation": "One (2020)."},
            {"taxon_id": "species:T-2", "predicate": "has_host", "value": "Abies two", "target": "gbif:2",
             "group": "Pinaceae", "source_doi": "10.1000/s1", "source_citation": "One (2020)."},
        ]))
        knowledge_edge_csv.load(batch1, "v1-merge", mode="merge")
        self.assertEqual(KnowledgeFact.objects.filter(in_release=True).count(), 2)

        # Re-uploading exact same CSV is 100% idempotent
        knowledge_edge_csv.load(batch1, "v1-merge-repeat", mode="merge")
        f1 = KnowledgeFact.objects.get(subject="species:T-1", label="Pinus one")
        self.assertEqual(f1.works, 1)
        self.assertEqual(f1.evidence.count(), 1)

        # Merging a second CSV adds a 2nd source to T-1's fact AND a new fact on T-1 without hiding T-2
        batch2 = self._write_file("b2.csv", csv_bytes([
            {"taxon_id": "species:T-1", "predicate": "has_host", "value": "Pinus one", "target": "gbif:1",
             "group": "Pinaceae", "source_doi": "10.1000/s2", "source_citation": "Two (2021)."},
            {"taxon_id": "species:T-1", "predicate": "occurs_in", "value": "Mexico", "target": "country:MX",
             "region": "North America", "source_citation": "Geo (2022)."},
        ]))
        release, hidden, n_facts, _ = knowledge_edge_csv.load(batch2, "v2-merge", mode="merge")
        self.assertEqual(hidden, 0)
        self.assertEqual(n_facts, 2)
        self.assertEqual(release.facts, 3)  # Total active facts across DB
        f1.refresh_from_db()
        self.assertEqual(f1.works, 2)
        self.assertEqual(f1.evidence.count(), 2)
        self.assertTrue(KnowledgeFact.objects.filter(subject="species:T-2", in_release=True).exists())

    def test_replace_mode_hides_absent_facts_and_preserves_user_edits_votes_and_comments(self):
        """Replace mode hides absent release facts while keeping by_people facts, votes, comments, and edits."""
        batch1 = self._write_file("r1.csv", csv_bytes([
            {"fact_id": "keep-1", "taxon_id": "species:T-1", "predicate": "has_host", "value": "Pinus keep",
             "source_doi": "10.1000/k1", "source_citation": "Keep (2020)."},
            {"fact_id": "drop-1", "taxon_id": "species:T-1", "predicate": "has_host", "value": "Pinus drop",
             "source_doi": "10.1000/d1", "source_citation": "Drop (2020)."},
        ]))
        knowledge_edge_csv.load(batch1, "v1-rep", mode="replace")

        # User-added fact, vote/flag, comment, and accepted edit on keep-1
        people_fact = KnowledgeFact.objects.create(
            fact_id="people:99", subject="species:T-1", section="hosts", predicate="has_host",
            label="Larix user", statement="Testus unus has the host plant Larix user",
            works=1, by_people=True, in_release=True,
        )
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.ADD, status=KnowledgeEdit.Status.ACCEPTED,
            fact=people_fact, subject="species:T-1", name="Testus unus", predicate="has_host",
            after={"label": "Larix user", "group": "", "region": "", "aspect": "", "sex": "", "target": "people:larix user"},
            user=self.staff, decided_by=self.staff, decided_at=timezone.now(),
        )
        KnowledgeVote.objects.create(fact_id="keep-1", user=self.user, agrees=False, reason="doubtful")
        KnowledgeComment.objects.create(fact_id="keep-1", user=self.user, text="Flag note stays")

        batch2 = self._write_file("r2.csv", csv_bytes([
            {"fact_id": "keep-1", "taxon_id": "species:T-1", "predicate": "has_host", "value": "Pinus keep",
             "source_doi": "10.1000/k1", "source_citation": "Keep (2020)."},
        ]))
        _, hidden, _, _ = knowledge_edge_csv.load(batch2, "v2-rep", mode="replace")
        self.assertEqual(hidden, 1)
        self.assertFalse(KnowledgeFact.objects.get(fact_id="drop-1").in_release)
        self.assertTrue(KnowledgeFact.objects.get(fact_id="keep-1").in_release)
        self.assertTrue(KnowledgeFact.objects.get(fact_id="people:99").in_release)
        self.assertEqual(KnowledgeVote.objects.filter(fact_id="keep-1").count(), 1)
        self.assertEqual(KnowledgeComment.objects.filter(fact_id="keep-1", text="Flag note stays").count(), 1)


class SharedDirAndCeleryRouteTests(PageBehaviourCase):
    def test_private_upload_dir_under_media_root_is_blocked_with_404(self):
        with override_settings(KNOWLEDGE_UPLOAD_DIR=None):
            private_dir = knowledge_load_web.private_upload_dir().resolve()
        media_root = Path(settings.MEDIA_ROOT).resolve()
        self.assertEqual(private_dir, (media_root / ".knowledge_uploads").resolve())
        self.assertTrue(private_dir.is_relative_to(media_root))

        probe = private_dir / "test.csv"
        probe.write_text("taxon_id,predicate,value\nspecies:1,has_host,Pinus\n", encoding="utf-8")
        self.addCleanup(lambda: probe.unlink(missing_ok=True))

        self.assertEqual(self.client.get("/media/.knowledge_uploads/test.csv").status_code, 404)
        with self.assertRaises(Http404):
            project_urls.media_serve_with_cache(
                RequestFactory().get("/media/.knowledge_uploads/test.csv"),
                ".knowledge_uploads/test.csv",
                document_root=media_root,
            )

    def test_load_knowledge_release_task_routed_to_heavy_queue(self):
        route = settings.CELERY_TASK_ROUTES.get("beetlesgallery.beetles_app.tasks.load_knowledge_release_task")
        self.assertEqual(route, {"queue": settings.HEAVY_QUEUE})


class TaxonomyDataModalsAndSecurityTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(override_settings(KNOWLEDGE_UPLOAD_DIR=self.tmp.name, FACTS_IN_BACKGROUND=False))
        self.admin_user = User.objects.create_user("tax_modal_admin", password="pw")
        for grant in (areas.LOAD_DATA, areas.BULK_FACTS, areas.SPECIES, areas.FACTS):
            AreaGrant.objects.create(user=self.admin_user, area=grant)
        make_taxon("1001", scientific_name="Exampleus primus", genus="Exampleus", tribe="Examplini", subfamily="Examplinae")
        make_taxon("T-1", scientific_name="Testus unus", genus="Testus", tribe="Testini", subfamily="Testinae")

    def test_taxonomy_data_is_100_percent_modal_hub_with_no_back_buttons_or_check_release(self):
        KnowledgeEdit.objects.create(
            kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.TAKEN,
            subject="species:T-1", name="Testus unus", predicate="has_host",
            user=self.admin_user, decided_by=self.admin_user, decided_at=timezone.now(),
            note="Taken synthetic edit",
        )
        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()

        # All 4 modals present
        for modal_id in (
            'id="modal-upload-bulk-facts"',
            'id="modal-bulk-update-facts"',
            'id="modal-species-tables"',
            'id="modal-update-history"',
        ):
            self.assertIn(modal_id, html)

        # All 4 hub buttons are <button> elements opening modals (not <a> links to subpages)
        parser = _TagCollector()
        parser.feed(html)
        by_testid = {attrs.get("data-testid"): (tag, attrs) for tag, attrs in parser.tags if "data-testid" in attrs}
        for testid, expected_modal in (
            ("open-upload-bulk-facts", "modal-upload-bulk-facts"),
            ("open-bulk-facts", "modal-bulk-update-facts"),
            ("open-species-tables", "modal-species-tables"),
            ("open-update-history", "modal-update-history"),
        ):
            self.assertIn(testid, by_testid)
            tag, attrs = by_testid[testid]
            self.assertEqual(tag, "button")
            self.assertIn(expected_modal, attrs.get("onclick", ""))

        # Column docs, Edit history title + Taken tab, example CSV link, NO "Check release", NO back links
        self.assertIn('data-testid="bulk-facts-columns-help"', html)
        self.assertIn('data-testid="bulk-update-columns-help"', html)
        self.assertIn("What do the columns mean?", html)
        self.assertIn('data-testid="download-example-csv"', html)
        self.assertIn("Edit history", html)
        self.assertIn('data-history-filter="taken"', html)
        self.assertIn("Taken synthetic edit", html)
        self.assertNotIn("Check release", html)
        self.assertNotIn("&larr;", html)
        self.assertNotIn('id="bulk-facts-mode"', html)
        self.assertNotIn("Replace existing release", html)

    def test_legacy_subpage_gets_redirect_directly_to_taxonomy_data_modals(self):
        self.client.force_login(self.admin_user)
        r_load = self.client.get(reverse("knowledge_load"))
        self.assertRedirects(r_load, reverse("taxonomy_data") + "#upload-bulk-facts", fetch_redirect_response=False)
        r_bulk = self.client.get(reverse("facts_bulk"))
        self.assertRedirects(r_bulk, reverse("taxonomy_data") + "#bulk-update", fetch_redirect_response=False)

    def test_example_csv_download_is_valid_and_loads_cleanly(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("knowledge_load_example_csv")).status_code, 403)

        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse("knowledge_load_example_csv"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp["Content-Type"])
        raw = resp.content
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"))))
        self.assertEqual(len(rows), 4)

        # The downloaded example CSV itself uploads and loads with zero errors
        with mock.patch("beetlesgallery.beetles_app.tasks.load_knowledge_release_task.delay") as delay_mock:
            upload_resp = self.client.post(
                reverse("knowledge_load"),
                {
                    "version": "example-v1",
                    "mode": "merge",
                    "data_file": SimpleUploadedFile("bulk_facts_example.csv", raw, content_type="text/csv"),
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(upload_resp.status_code, 200)
        data = upload_resp.json()
        self.assertTrue(data["success"])
        self.assertIn("job_id", data)
        delay_mock.assert_called_once_with(data["job_id"])

        knowledge_load_web.run_load_job(data["job_id"])
        job = KnowledgeLoadJob.objects.get(pk=data["job_id"])
        self.assertEqual(job.status, KnowledgeLoadJob.Status.DONE)
        self.assertEqual(job.facts_loaded, 4)

    def test_chunked_csv_gz_ajax_upload_queues_immediately_and_runs(self):
        self.client.force_login(self.admin_user)
        raw = gz_bytes(csv_bytes([
            {"taxon_id": "species:T-1", "predicate": "has_host", "value": "Pinus chunked",
             "source_url": "https://example.org/chunked", "source_citation": "Chunk (2025)."},
        ]))
        uid = str(uuid.uuid4())
        for offset in range(0, len(raw), 64):
            res = self.client.post(reverse("upload_chunk"), {
                "upload_id": uid,
                "offset": offset,
                "total": len(raw),
                "chunk": SimpleUploadedFile("chunk", raw[offset:offset + 64]),
            })
            self.assertEqual(res.status_code, 200)

        with mock.patch("beetlesgallery.beetles_app.tasks.load_knowledge_release_task.delay") as delay_mock:
            resp = self.client.post(
                reverse("knowledge_load"),
                {
                    "version": "v2.29 batch 1",
                    "data_file_upload_id": uid,
                    "data_file_total": len(raw),
                    "data_file_name": "bulk.csv.gz",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["version"], "v2.29 batch 1")
        self.assertEqual(payload["mode"], "merge")
        delay_mock.assert_called_once_with(payload["job_id"])
        self.assertFalse(chunked_upload.part_path(self.admin_user, uid).exists())

        knowledge_load_web.run_load_job(payload["job_id"])
        self.assertTrue(KnowledgeFact.objects.filter(subject="species:T-1", label="Pinus chunked").exists())

    def test_security_rejections_and_no_raw_exception_leak(self):
        self.client.force_login(self.admin_user)
        cases = [
            ("bad-extension", "facts.txt", b"taxon_id,predicate,value\nspecies:T-1,has_host,Pinus\n", "merge"),
            ("bad-columns", "facts.csv", b"taxon_id,predicate,value,secret_col\nspecies:T-1,has_host,Pinus,1\n", "merge"),
            ("duplicate-alias", "facts.csv", b"taxon_id,subject,predicate,value\nspecies:T-1,species:T-1,has_host,Pinus\n", "merge"),
            ("missing-required", "facts.csv", b"taxon_id,predicate\nspecies:T-1,has_host\n", "merge"),
            ("empty-csv", "facts.csv", b"taxon_id,predicate,value\n", "merge"),
            ("unknown-predicate", "facts.csv", b"taxon_id,predicate,value\nspecies:T-1,invented_edge,Pinus\n", "merge"),
            ("bad-gzip", "facts.csv.gz", b"not-gzip-bytes", "merge"),
            ("replace-disallowed", "facts.csv", b"taxon_id,predicate,value\nspecies:T-1,has_host,Pinus\n", "replace"),
            ("invalid-mode", "facts.csv", b"taxon_id,predicate,value\nspecies:T-1,has_host,Pinus\n", "drop_all"),
        ]
        for label, fname, body, mode in cases:
            with self.subTest(case=label):
                resp = self.client.post(
                    reverse("knowledge_load"),
                    {
                        "version": "sec-test",
                        "mode": mode,
                        "data_file": SimpleUploadedFile(fname, body),
                    },
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )
                self.assertEqual(resp.status_code, 400)
                data = resp.json()
                self.assertFalse(data["success"])
                self.assertIn(data["error"], set(knowledge_load_web.PUBLIC_ERROR_MESSAGES.values()) | {knowledge_load_web.DEFAULT_CHECK_ERROR})
                self.assertNotIn("secret_col", data["error"])
                self.assertNotIn("invented_edge", data["error"])
                self.assertEqual(list(Path(self.tmp.name).iterdir()), [])
                self.assertFalse(KnowledgeLoadJob.objects.exists())

        # Oversized upload rejected cleanly and cleaned up
        with override_settings(KNOWLEDGE_MAX_ZIP_BYTES=32):
            resp = self.client.post(
                reverse("knowledge_load"),
                {
                    "version": "sec-big",
                    "data_file": SimpleUploadedFile("big.csv", b"taxon_id,predicate,value\nspecies:T-1,has_host,Pinus long\n"),
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], knowledge_load_web.PUBLIC_ERROR_MESSAGES["zip_too_large"])
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

        # Internal exception detail never leaks into HTTP response
        with mock.patch.object(
            knowledge_load_web,
            "stage_and_queue_upload",
            side_effect=knowledge_load_web.CheckError("INTERNAL /var/secret/path failure", code="bad_columns"),
        ):
            resp = self.client.post(
                reverse("knowledge_load"),
                {"version": "leak-test", "data_file": SimpleUploadedFile("x.csv", b"x")},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("/var/secret", resp.content.decode())
        self.assertEqual(resp.json()["error"], knowledge_load_web.PUBLIC_ERROR_MESSAGES["bad_columns"])

    def test_bulk_update_facts_ajax_returns_json_problems_and_redirect(self):
        self.client.force_login(self.admin_user)
        # Missing file -> JSON 400
        resp_missing = self.client.post(reverse("facts_bulk"), {}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(resp_missing.status_code, 400)
        self.assertFalse(resp_missing.json()["success"])

        # Bad row -> JSON 400 with row-level problems list
        bad_sheet = csv_bytes([
            {"taxon": "Nobody here", "kind": "Host plant", "what": "Pinus x", "source": "10.1000/a",
             "citation": "Author (2020). Full synthetic citation here."},
        ])
        resp_bad = self.client.post(
            reverse("facts_bulk"),
            {"file": SimpleUploadedFile("bad.csv", bad_sheet, content_type="text/csv")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_bad.status_code, 400)
        payload = resp_bad.json()
        self.assertFalse(payload["success"])
        self.assertEqual(payload["problem_count"], 1)
        self.assertEqual(payload["problems"][0][0], 2)

        # Valid new fact -> JSON 200 with redirect to review page
        good_sheet = csv_bytes([
            {"taxon": "Testus unus", "kind": "Host plant", "what": "Pinus good", "source": "10.1000/good",
             "citation": "Author (2020). Full synthetic citation for good host."},
        ])
        resp_ok = self.client.post(
            reverse("facts_bulk"),
            {"file": SimpleUploadedFile("good.csv", good_sheet, content_type="text/csv")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_ok.status_code, 200)
        ok_data = resp_ok.json()
        self.assertTrue(ok_data["success"])
        self.assertIn("/my-uploads/facts/", ok_data["redirect"])

    def test_live_stage_cache_visible_during_loading_and_cleared_on_finish(self):
        self.client.force_login(self.admin_user)
        job = KnowledgeLoadJob.objects.create(
            version="live-stage",
            status=KnowledgeLoadJob.Status.LOADING,
            stage="Reading CSV rows...",
            uploaded_by=self.admin_user,
        )
        cache.set(knowledge_load_web.stage_cache_key(job.pk), "Refreshing taxon summaries...", 60)
        try:
            resp = self.client.get(reverse("knowledge_load_status", args=[job.id]))
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["stage"], "Refreshing taxon summaries...")

            job.status = KnowledgeLoadJob.Status.DONE
            job.stage = "Loaded."
            job.save(update_fields=["status", "stage"])
            resp_done = self.client.get(reverse("knowledge_load_status", args=[job.id]))
            self.assertEqual(resp_done.json()["stage"], "Loaded.")
        finally:
            cache.delete(knowledge_load_web.stage_cache_key(job.pk))

