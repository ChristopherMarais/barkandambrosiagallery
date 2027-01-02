"""
The golden table: what every address of the site answers to each kind of visitor (access switches, 14 Dec 2026).

Every address in beetlesgallery/urls.py and every API route is asked, with each method it could take, as: a visitor,
a basic account, one account per access area with only that area, a staff account without areas, and a superuser.
What happens (a page, sent to sign in, no access, not found, wrong method, a redirect to another page) is compared
with the table next to this file, test_access_golden.csv. The table holds address names and outcomes only.

It is the safety net of the access work: changing how access is decided must not change one cell. A new address is
not in the table, so the test fails until the table is recorded again on purpose:

    RECORD_ACCESS_TABLE=rewrite python manage.py test beetlesgallery.beetles_app.test_access_golden

Then read `git diff` of the csv: only the rows you meant to change may differ. Without that word the test only
compares, so the table cannot be recorded again by accident. docs/access.md says more.
"""
import csv
import logging
import os
from http.cookies import SimpleCookie
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import Client, override_settings
from django.urls import NoReverseMatch, Resolver404, URLResolver, get_resolver, resolve, reverse

from beetlesgallery.beetles_app.models import (AreaGrant, GameRound, KnowledgeComment, KnowledgeFact,
                                               KnowledgeLoadJob, KnowledgeUpload, PredictionUpload)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

TABLE = Path(__file__).with_name("test_access_golden.csv")
RECORD_ENV, RECORD_WORD = "RECORD_ACCESS_TABLE", "rewrite"

# The areas as they were when the table was first recorded, written out: the table must not follow a change to the list.
AREAS = ("boxes", "annotate", "validate", "ai_recommend", "upload", "update", "bulk_validate", "predictions",
         "species_tables", "interactions", "site_notice", "facts", "bulk_facts")
ACTORS = ("visitor", "basic", *AREAS, "staff", "superuser")

SITE_METHODS = ("GET", "POST")
API_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
OUTCOMES = {200: "page", 400: "bad request", 403: "no access", 404: "not found", 405: "wrong method"}

# Django's own admin keeps its own rules (the staff flag): two of its addresses stand for all of them.
ADMIN = {"admin:index": "/admin/", "admin:area grants": "/admin/beetles_app/areagrant/"}
# Addresses without a name, and the one for media files (a file that is not there)
UNNAMED = {"accounts/request-access/sent/": "/accounts/request-access/sent/", "^media/(?P<path>.*)$": "/media/golden/none.jpg"}
SKIPPED = ("^static/",)   # only there with DEBUG on

# Made-up values for the addresses that need them: {address name: what to put in it}, from the records made in
# setUpTestData (f) and, where a record belongs to one person, the account asking (who: None for a visitor).
PARAMS = {
    "password_set": lambda f, who: {"uidb64": "MQ", "token": "made-up"},
    "verify_email": lambda f, who: {"uidb64": "MQ", "token": "made-up"},
    "species_page": lambda f, who: {"species_id": f["species"]},
    "species_publications": lambda f, who: {"species_id": f["species"]},
    "species_csv": lambda f, who: {"species_id": f["species"]},
    "comment_hide": lambda f, who: {"comment_id": f["comment"]},
    "fact_vote": lambda f, who: {"fact_id": f["fact"]},
    "fact_edit": lambda f, who: {"fact_id": f["fact"]},
    "fact_validate": lambda f, who: {"fact_id": f["fact"]},
    "fact_comment": lambda f, who: {"fact_id": f["fact"]},
    "fact_card": lambda f, who: {"fact_id": f["fact"]},
    "samples_vial": lambda f, who: {"number": 999999},
    "samples_scanned": lambda f, who: {"number": 999999},
    "samples_record": lambda f, who: {"number": 999999},
    "samples_add_beetle": lambda f, who: {"number": 999999},
    "samples_edit_vial": lambda f, who: {"number": 999999},
    "samples_edit_beetle": lambda f, who: {"number": 999999},
    "samples_identify": lambda f, who: {"number": 999999},
    "samples_move": lambda f, who: {"number": 999999},
    "samples_remove": lambda f, who: {"number": 999999},
    "samples_put_back": lambda f, who: {"number": 999999},
    "group_page": lambda f, who: {"rank": "genus", "name": f["genus"]},
    "group_publications": lambda f, who: {"rank": "genus", "name": f["genus"]},
    "group_shared": lambda f, who: {"rank": "genus", "name": f["genus"]},
    "group_csv": lambda f, who: {"rank": "genus", "name": f["genus"]},
    "group_open": lambda f, who: {"rank": "genus", "name": f["genus"]},
    "species_draft_unstage": lambda f, who: {"change_id": 1},
    "interactions_download": lambda f, who: {"name": "dataset", "ext": "csv"},
    "beetle_detail": lambda f, who: {"beetle_id": f["beetle"]},
    "report_roi": lambda f, who: {"beetle_id": f["beetle"]},
    "image_preview": lambda f, who: {"asset_id": f["image"]},
    "image_card_preview": lambda f, who: {"asset_id": f["image"]},
    "bulk_validate_image_detail": lambda f, who: {"image_id": f["image"]},
    "bulk_validate_roi_orientation": lambda f, who: {"roi_id": f["beetle"]},
    "facts_upload": lambda f, who: {"upload_id": f["facts_upload"]},
    "knowledge_load_start": lambda f, who: {"job_id": f["knowledge_load_job"]},
    "knowledge_load_discard": lambda f, who: {"job_id": f["knowledge_load_job"]},
    "knowledge_load_status": lambda f, who: {"job_id": f["knowledge_load_job"]},
    "download_taxonomy_archive": lambda f, who: {"ref_type": "valid_species", "filename": "none.csv"},
    "upload_predictions_status": lambda f, who: {"job_id": f["predictions_job"]},
    "ai_key_rule_toggle": lambda f, who: {"rule_id": 999999},
    "ai_key_rule_delete": lambda f, who: {"rule_id": 999999},
    "scoped_revoke_taxon": lambda f, who: {"assignment_id": 999999},
    "scoped_user_images": lambda f, who: {"user_id": f["player"]},
    "samples_name": lambda f, who: {"pk": 999999},
    "samples_load": lambda f, who: {"pk": 999999},
    "samples_load_state": lambda f, who: {"pk": 999999},
    "samples_edits": lambda f, who: {"pk": 999999},
    "samples_edits_state": lambda f, who: {"pk": 999999},
    "samples_storage_place": lambda f, who: {"pk": 999999},
    "samples_storage_edit": lambda f, who: {"pk": 999999},
    "samples_storage_remove": lambda f, who: {"pk": 999999},
    "game_play": lambda f, who: {"mode": "classify"},
    "game_profile": lambda f, who: {"user_id": f["player"]},
    "game_player_expertise": lambda f, who: {"user_id": f["player"]},
    "game_player_report": lambda f, who: {"user_id": f["player"]},
    "game_round_review": lambda f, who: {"round_id": f["rounds"][who]},
    "game_sitting_review": lambda f, who: {"mode": "orient", "anchor_id": 999999},
    "game_answer": lambda f, who: {"round_id": f["rounds"][who]},
    "game_upcoming": lambda f, who: {"round_id": f["rounds"][who]},
    "game_prepare": lambda f, who: {"round_id": f["rounds"][who]},
    "game_past_review": lambda f, who: {"round_id": f["rounds"][who], "index": 0},
    "game_item": lambda f, who: {"round_id": f["rounds"][who], "index": 0},
    "game_crop": lambda f, who: {"round_id": f["rounds"][who], "index": 0, "image": 0, "size": "small"},
    "game_resolve_reports": lambda f, who: {"roi_id": f["beetle"]},
    "game_proposal_review": lambda f, who: {"roi_id": f["beetle"]},
    "game_applied_revert": lambda f, who: {"roi_id": f["beetle"]},
    "game_review_orient_proposal": lambda f, who: {"roi_id": f["beetle"]},
    "game_revert_orient_applied": lambda f, who: {"roi_id": f["beetle"]},
    "game_export": lambda f, who: {"kind": "labels"},
    "morph_game_crop": lambda f, who: {"row_id": 999999, "slot": 0, "size": "small"},
    "orient_game_crop": lambda f, who: {"row_id": 999999, "size": "small"},
    "species-detail": lambda f, who: {"pk": f["taxon"]},
    **{f"imageasset-{part}": (lambda f, who: {"pk": f["image"]})
       for part in ("detail", "classify", "download", "heartbeat", "lock", "unlock", "unvalidate", "validate")},
    **{f"beetles-{part}": (lambda f, who: {"pk": f["beetle"]})
       for part in ("detail", "accept-ai-suggestion", "label-history", "unvalidate", "validate")},
}
# What a GET needs after the "?" to get past "which one?"
QUERY = {
    "fact_add": lambda f: f"taxon=species:{f['species']}",
    "game_orient_proposals": lambda f: f"image_asset={f['image']}",
    "game_proposals": lambda f: f"image_asset={f['image']}",
}


def addresses():
    """{address name: its route} for every address of the site. An address without a name goes by its route; the
    API's twins with a format suffix share their name, so each is listed once."""
    found = {}

    def walk(patterns, prefix):
        for pattern in patterns:
            route = prefix + str(pattern.pattern)
            if isinstance(pattern, URLResolver):
                if not route.startswith("admin/"):
                    walk(pattern.url_patterns, route)
            elif not route.startswith(SKIPPED):
                found.setdefault(getattr(pattern, "name", None) or route, route)

    walk(get_resolver().url_patterns, "")
    return found


def outcome(response):
    """What happened, in a word or two."""
    code = response.status_code
    if code in (301, 302, 303, 307, 308):
        path = urlsplit(response["Location"]).path
        if path == reverse("login"):
            return "sign in"
        if path.startswith("/admin/login/"):
            return "admin sign in"
        try:
            return f"to {resolve(path).url_name or path}"
        except Resolver404:
            return "redirect"
    if code >= 500:
        return "error"
    return OUTCOMES.get(code, f"status {code}")


def read_table():
    """{(address, method): {who: outcome}} as recorded."""
    with open(TABLE, newline="", encoding="utf-8") as fh:
        return {(row["address"], row["method"]): {who: row[who] for who in ACTORS} for row in csv.DictReader(fh)}


def write_table(table):
    with open(TABLE, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["address", "method", *ACTORS])
        for (address, method), cells in sorted(table.items()):
            writer.writerow([address, method, *(cells[who] for who in ACTORS)])


GOLDEN_SHARDS = 4


def all_address_methods():
    """Sorted list of all (address, method) pairs across site and API routes."""
    return [
        (name, method)
        for name, route in sorted({**addresses(), **ADMIN}.items())
        for method in (API_METHODS if route.startswith("api/") else SITE_METHODS)
    ]


# Nothing leaves the test: no AI service, no background jobs
@override_settings(MODAL_API_URL="")
class _GoldenTableBase(PageBehaviourCase):
    maxDiff = None
    shard = 0

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.people = {
            "basic": User.objects.create_user("golden-basic", password="pw"),
            "staff": User.objects.create_user("golden-staff", password="pw", is_staff=True),
            "superuser": User.objects.create_superuser("golden-super", password="pw"),
        }
        for area in AREAS:
            cls.people[area] = User.objects.create_user(f"golden-{area}", password="pw")
            AreaGrant.objects.create(user=cls.people[area], area=area)
        taxon = make_taxon(valid_species_id="GOLD-1", scientific_name="Goldenus exemplum", genus="Goldenus",
                           tribe="Goldenini", subfamily="Goldeninae")
        image = make_image()
        beetle = make_beetle(image=image, taxon=taxon, bbox="unvalidated")
        fact = KnowledgeFact.objects.create(fact_id="golden-1", subject="species:GOLD-1", section="hosts",
                                            predicate="has_host", label="A made-up tree", statement="A made-up fact.")
        comment = KnowledgeComment.objects.create(fact=fact, user=cls.people["basic"], text="A made-up comment.")
        rounds = {who: GameRound.objects.create(player=user, mode="classify", items=[
            {"a": str(beetle.id), "b": None, "check": False, "flip": False}]).id for who, user in cls.people.items()}
        rounds["visitor"] = rounds["basic"]
        cls.made = {
            "species": taxon.valid_species_id, "genus": taxon.genus, "taxon": taxon.pk, "image": image.id,
            "beetle": beetle.id, "fact": fact.fact_id, "comment": comment.id, "player": cls.people["basic"].id,
            "rounds": rounds,
            "facts_upload": KnowledgeUpload.objects.create(user=cls.people["bulk_facts"], filename="made-up.csv").id,
            "knowledge_load_job": KnowledgeLoadJob.objects.create(
                version="v0.0-golden", original_filename="made-up.zip", uploaded_by=cls.people["superuser"]
            ).id,
            "predictions_job": PredictionUpload.objects.create(uploaded_by=cls.people["predictions"],
                                                               original_filename="made-up.csv").id,
        }

    def setUp(self):
        super().setUp()
        logging.disable(logging.CRITICAL)   # thousands of "Forbidden" and "Not Found" lines otherwise
        self.browsers = {}
        self.addCleanup(logging.disable, logging.NOTSET)
        for target in ("celery.app.task.Task.apply_async", "beetlesgallery.beetles_app.classify_assist.warm_up"):
            self.enterContext(mock.patch(target, return_value=mock.Mock(id="made-up")))
        from beetlesgallery.beetles_app import classify_assist
        self.enterContext(mock.patch.object(classify_assist, "call_classifier",
                                            side_effect=classify_assist.ClassifyError("not called in tests")))

    def url(self, name, who):
        if name in ADMIN or name in UNNAMED:
            return {**ADMIN, **UNNAMED}[name]
        try:
            return reverse(name, kwargs=PARAMS[name](self.made, who) if name in PARAMS else None)
        except NoReverseMatch:
            self.fail(f"The address '{name}' needs a made-up value: add it to PARAMS in {Path(__file__).name}.")

    def signed_in(self, who):
        """(a browser signed in as this person, its cookies as they were right after signing in), made once."""
        if who not in self.browsers:
            client = Client(raise_request_exception=False)
            if who != "visitor":
                client.force_login(self.people[who])
            self.browsers[who] = client, {name: morsel.value for name, morsel in client.cookies.items()}
        return self.browsers[who]

    def ask(self, who, method, url):
        """One request on its own: nothing it changes (records, the session, cookies, the cache) is left for the next."""
        client, cookies = self.signed_in(who)
        cache.clear()
        client.cookies = SimpleCookie(cookies)
        point = transaction.savepoint()
        try:
            return outcome(client.generic(method, url))
        finally:
            transaction.savepoint_rollback(point)

    def now(self, pairs=None):
        """{(address, method): {who: outcome}} as the site answers now."""
        table = {}
        for name, method in (all_address_methods() if pairs is None else pairs):
            cells = {}
            for who in ACTORS:
                url = self.url(name, who)
                if method == "GET" and name in QUERY:
                    url = f"{url}?{QUERY[name](self.made)}"
                cells[who] = self.ask(who, method, url)
            table[name, method] = cells
        return table

    def _check_shard(self):
        all_pairs = all_address_methods()
        if os.environ.get(RECORD_ENV) == RECORD_WORD:
            if self.shard == 0:
                full = self.now(all_pairs)
                write_table(full)
                self.skipTest(f"Recorded {len(full)} rows in {TABLE.name}. Read its git diff before you commit it.")
            self.skipTest("Shard 0 recorded the full table.")
        recorded = read_table()
        how = f"To record the table again on purpose, see the top of {Path(__file__).name}."
        if self.shard == 0:
            new, gone = sorted(set(all_pairs) - set(recorded)), sorted(set(recorded) - set(all_pairs))
            self.assertFalse(new, f"Not in the golden table yet: {new}. {how}")
            self.assertFalse(gone, f"In the golden table but no longer an address: {gone}. {how}")
        shard_pairs = [pair for pair in all_pairs[self.shard::GOLDEN_SHARDS] if pair in recorded]
        now = self.now(shard_pairs)
        changed = [f"{address} {method} as {who}: was '{recorded[address, method][who]}', now '{cells[who]}'"
                   for (address, method), cells in sorted(now.items()) for who in ACTORS
                   if cells[who] != recorded[address, method][who]]
        self.assertFalse(changed, f"{len(changed)} answers changed:\n" + "\n".join(changed) + f"\n{how}")


class GoldenTableTests(_GoldenTableBase):
    shard = 0

    def test_every_address_answers_as_recorded(self):
        self._check_shard()

    def test_the_table_is_only_recorded_on_purpose(self):
        """The file is there, complete, and nothing in the test run asks for a new one."""
        recorded = read_table()
        self.assertTrue(recorded)
        self.assertNotEqual(os.environ.get(RECORD_ENV), RECORD_WORD, "The table was recorded in this run, not checked.")
        for cells in recorded.values():
            self.assertTrue(all(cells.values()))


class GoldenTableShard1Tests(_GoldenTableBase):
    shard = 1

    def test_every_address_answers_as_recorded(self):
        self._check_shard()


class GoldenTableShard2Tests(_GoldenTableBase):
    shard = 2

    def test_every_address_answers_as_recorded(self):
        self._check_shard()


class GoldenTableShard3Tests(_GoldenTableBase):
    shard = 3

    def test_every_address_answers_as_recorded(self):
        self._check_shard()
