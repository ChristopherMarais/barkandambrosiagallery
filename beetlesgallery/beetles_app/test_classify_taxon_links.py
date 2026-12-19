"""
The AI page's names lead to their taxon. IBBI-AI's answer gets a link for each name that is in our species list
(taxon_links.py): a species by its id, a higher rank by its name with the ranks above it, so the Taxonomy Browser opens
there. A name we do not have gets none. The page shows the names as links that open in a new tab, and one "About" link
for the name a box is reported as.
"""
import copy
import io
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import classify_assist, taxon_links
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_image, make_taxon
from beetlesgallery.tools import ibbi_models

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"
TEMPLATE = (TEMPLATES / "tool_classify.html").read_text(encoding="utf-8")
BROWSER = reverse("taxonomy_browser")
ODD = 'Madeupus "inventus" & <b>co</b>'   # a name with characters that must never be read as HTML or as an address


def record(subfamily, tribe, genus, species, depth=4):
    """What the hierarchical classifier says about one box, sure of the first ``depth`` ranks."""
    names = (subfamily, tribe, genus, species)
    said = {rank: {"taxon": name, "prob": 0.9, "known": i < depth, "top3": [(name, 0.9)]}
            for i, (rank, name) in enumerate(zip(ibbi_models.LEVELS, names))}
    return {**said, "depth": depth, "reported": names[depth - 1] if depth else "unrecognised"}


def pipeline_answer(*records):
    """The service's answer from a detector and the hierarchical classifier, built as the service builds it."""
    return ibbi_models.response("ibbi_dinov3_400", ibbi_models.from_pipeline({
        "boxes": [[100, 50, 300, 250]] * len(records), "det_scores": [0.9] * len(records),
        "classifications": list(records)}))


def detector_answer(*labels):
    """The service's answer from a one-step detector: a species for each box, no ranks."""
    return ibbi_models.response("rtdetrx", ibbi_models.from_detector({
        "boxes": [[100, 50, 300, 250]] * len(labels), "scores": [0.9] * len(labels), "labels": list(labels)}))


def jpeg():
    buffer = io.BytesIO()
    Image.new("RGB", (400, 300), (200, 180, 160)).save(buffer, "JPEG")
    return buffer.getvalue()


IPS = record("Scolytinae", "Ipini", "Ips", "Ips_typographus")
IPS_LINKS = {
    "subfamily": f"{BROWSER}?subfamily=Scolytinae",
    "tribe": f"{BROWSER}?subfamily=Scolytinae&tribe=Ipini",
    "genus": f"{BROWSER}?subfamily=Scolytinae&tribe=Ipini&genus=Ips",
    "species": f"{BROWSER}?species=1733",
}


def links(det):
    """{rank: link} for the ranks of a box that got one."""
    return {rank: level["link"] for rank, level in det["levels"].items() if "link" in level}


class LinkCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        make_taxon("1733", scientific_name="Ips typographus", subfamily="Scolytinae", tribe="Ipini", genus="Ips",
                   species="typographus")
        make_taxon("2037", scientific_name="Xyleborinus saxesenii", subfamily="Scolytinae", tribe="Xyleborini",
                   genus="Xyleborinus", species="saxesenii")
        self.client.logout()   # the AI page is open to everyone

    def classify(self, answer, **form):
        """Send a photo to the AI page; the service is not called, it "answers" ``answer``. Not kept, like an example."""
        form = {"image": SimpleUploadedFile("beetle.jpg", jpeg(), content_type="image/jpeg"), "keep_image": "0", **form}
        with mock.patch.object(classify_assist, "call_classifier", return_value=answer) as service:
            response = self.client.post(reverse("tool_classify"), form)
        service.assert_called_once()
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class TaxonUrlTests(SimpleTestCase):
    """The one place that builds the addresses."""

    def test_a_species_goes_by_its_id(self):
        self.assertEqual(taxon_links.taxon_url("species", species_id="1733"), f"{BROWSER}?species=1733")

    def test_a_higher_rank_goes_by_its_name_and_the_ranks_above_it(self):
        place = {"subfamily": "Scolytinae", "tribe": "Ipini", "genus": "Ips"}
        self.assertEqual(taxon_links.taxon_url("subfamily", **place), IPS_LINKS["subfamily"])   # no deeper than itself
        self.assertEqual(taxon_links.taxon_url("tribe", **place), IPS_LINKS["tribe"])
        self.assertEqual(taxon_links.taxon_url("genus", **place), IPS_LINKS["genus"])
        # a genus our list gives no tribe for still opens under its subfamily
        self.assertEqual(taxon_links.taxon_url("genus", subfamily="Scolytinae", genus="Ips"),
                         f"{BROWSER}?subfamily=Scolytinae&genus=Ips")

    def test_nothing_to_point_at_gives_no_address(self):
        self.assertEqual(taxon_links.taxon_url("species"), "")
        self.assertEqual(taxon_links.taxon_url("genus", subfamily="Scolytinae", tribe="Ipini"), "")
        self.assertEqual(taxon_links.taxon_url("family", subfamily="Scolytinae"), "")

    def test_what_goes_into_the_address_is_encoded(self):
        self.assertEqual(taxon_links.taxon_url("species", species_id='A&B=1 "x"'), f"{BROWSER}?species=A%26B%3D1+%22x%22")
        self.assertEqual(taxon_links.taxon_url("genus", subfamily="A&B", tribe="C#D", genus='E "F"'),
                         f"{BROWSER}?subfamily=A%26B&tribe=C%23D&genus=E+%22F%22")


class AnswerLinkTests(LinkCase):
    def test_every_name_in_our_species_list_gets_its_link(self):
        det = self.classify(pipeline_answer(IPS))["detections"][0]
        self.assertEqual(links(det), IPS_LINKS)   # the species by its id, the ranks above by name with their parents
        self.assertEqual(det["best_taxon"], {"rank": "species", "name": "Ips typographus", "link": IPS_LINKS["species"]})
        self.assertEqual(det["label"], "Ips typographus")   # the rest of the answer is as the service gave it
        self.assertEqual(det["levels"]["genus"]["taxon"], "Ips")

    def test_a_box_sure_of_the_genus_only_is_about_its_genus(self):
        unsure = record("Scolytinae", "Xyleborini", "Xyleborinus", "Xyleborinus_saxesenii", depth=3)
        det = self.classify(pipeline_answer(unsure))["detections"][0]
        genus = f"{BROWSER}?subfamily=Scolytinae&tribe=Xyleborini&genus=Xyleborinus"
        self.assertEqual(det["best_taxon"], {"rank": "genus", "name": "Xyleborinus", "link": genus})
        self.assertEqual(det["levels"]["genus"]["link"], genus)
        self.assertFalse(det["levels"]["species"]["known"])
        self.assertEqual(det["levels"]["species"]["link"], f"{BROWSER}?species=2037")   # its guess can be looked up too

    def test_a_box_it_is_sure_of_nothing_about_has_no_best_name(self):
        unsure_all = record("Scolytinae", "Ipini", "Ips", "Ips_typographus", depth=0)
        det = self.classify(pipeline_answer(unsure_all))["detections"][0]
        self.assertNotIn("best_taxon", det)
        self.assertEqual(links(det), IPS_LINKS)

    def test_add_links_reconciles_inverted_hierarchy_from_older_service_in_one_query(self):
        # Simulates an older Modal deployment where binary subfamily rejected a genuine beetle (known=False, depth=0)
        # even though tribe was known=True: taxon_links must promote subfamily, depth, label, confidence, and best_taxon.
        broken = {
            "status": "success",
            "model_used": "ibbi_dinov3_400",
            "class_names": ["Ips typographus"],
            "detections": [{
                "box": [10, 10, 120, 120],
                "score": 0.92,
                "confidence": 0.25,
                "depth": 0,
                "label": "(not a known bark or ambrosia beetle)",
                "species": "Ips typographus",
                "levels": {
                    "subfamily": {"taxon": "Scolytinae", "prob": 0.996, "known": False, "top3": [{"name": "Scolytinae", "prob": 0.996}]},
                    "tribe": {"taxon": "Ipini", "prob": 0.999, "known": True, "top3": [{"name": "Ipini", "prob": 0.999}]},
                    "genus": {"taxon": "Ips", "prob": 0.42, "known": False, "top3": [{"name": "Ips", "prob": 0.42}]},
                    "species": {"taxon": "Ips typographus", "prob": 0.25, "known": False, "top3": [{"name": "Ips typographus", "prob": 0.25}]},
                },
                "candidates": [{"name": "Ips typographus", "prob": 0.25}],
            }],
        }
        with self.assertNumQueries(1):
            taxon_links.add_links(broken)
        det = broken["detections"][0]
        self.assertEqual(det["depth"], 2)
        self.assertEqual(det["label"], "Ipini (genus undetermined)")
        self.assertEqual(det["confidence"], 0.999)
        self.assertTrue(det["levels"]["subfamily"]["known"])
        self.assertTrue(det["levels"]["tribe"]["known"])
        self.assertFalse(det["levels"]["genus"]["known"])
        self.assertEqual(det["best_taxon"], {"rank": "tribe", "name": "Ipini", "link": IPS_LINKS["tribe"]})

    def test_add_links_keeps_ambiguous_non_beetle_unrecognised(self):
        non_beetle = {
            "status": "success",
            "model_used": "ibbi_dinov3_400",
            "class_names": ["Ips typographus"],
            "detections": [{
                "box": [10, 10, 120, 120],
                "score": 0.65,
                "confidence": 0.12,
                "depth": 0,
                "label": "(not a known bark or ambrosia beetle)",
                "species": "Ips typographus",
                "levels": {
                    "subfamily": {"taxon": "Scolytinae", "prob": 0.996, "known": False, "top3": [{"name": "Scolytinae", "prob": 0.996}]},
                    "tribe": {"taxon": "Ipini", "prob": 0.35, "known": False, "top3": [{"name": "Ipini", "prob": 0.35}]},
                    "genus": {"taxon": "Ips", "prob": 0.18, "known": False, "top3": [{"name": "Ips", "prob": 0.18}]},
                    "species": {"taxon": "Ips typographus", "prob": 0.12, "known": False, "top3": [{"name": "Ips typographus", "prob": 0.12}]},
                },
                "candidates": [{"name": "Ips typographus", "prob": 0.12}],
            }],
        }
        with self.assertNumQueries(1):
            taxon_links.add_links(non_beetle)
        det = non_beetle["detections"][0]
        self.assertEqual(det["depth"], 0)
        self.assertEqual(det["label"], "unrecognised")
        self.assertNotIn("best_taxon", det)
        self.assertFalse(det["levels"]["subfamily"]["known"])
        self.assertFalse(det["levels"]["tribe"]["known"])

    def test_names_we_do_not_have_get_no_link(self):
        unknown = record("Scolytinae", "Nonexistini", "Madeupus", ODD)
        det = self.classify(pipeline_answer(unknown))["detections"][0]
        self.assertEqual(links(det), {"subfamily": IPS_LINKS["subfamily"]})   # only the name that is ours
        self.assertNotIn("best_taxon", det)
        self.assertEqual(det["levels"]["species"]["taxon"], ODD)   # shown as it came, as text

    def test_a_species_we_have_in_a_genus_placed_elsewhere_links_by_our_placing(self):
        # the model's tribe for Ips is not ours: the tribe gets no link, the genus opens where our list has it
        det = self.classify(pipeline_answer(record("Scolytinae", "Dryocoetini", "Ips", "Ips_typographus")))["detections"][0]
        self.assertEqual(links(det), {rank: IPS_LINKS[rank] for rank in ("subfamily", "genus", "species")})

    def test_names_match_whatever_their_case_and_the_link_uses_our_spelling(self):
        shouted = record("SCOLYTINAE", " ipini ", "IPS", "ips_TYPOGRAPHUS")
        det = self.classify(pipeline_answer(shouted))["detections"][0]
        self.assertEqual(links(det), IPS_LINKS)
        self.assertEqual(det["best_taxon"]["name"], "Ips typographus")
        self.assertEqual(det["levels"]["subfamily"]["taxon"], "SCOLYTINAE")   # what the model said is not rewritten

    def test_a_one_step_detector_gets_a_link_for_its_species(self):
        ours, other = self.classify(detector_answer("Ips_typographus", ODD))["detections"]
        self.assertIsNone(ours["levels"])
        self.assertEqual(ours["best_taxon"], {"rank": "species", "name": "Ips typographus", "link": IPS_LINKS["species"]})
        self.assertNotIn("best_taxon", other)

    def test_an_answer_from_before_the_ranks_gets_a_link_from_its_label(self):
        old = {"status": "success", "model_used": "rtdetrx", "class_names": ["Ips typographus"],
               "detections": [{"box": [100, 50, 300, 250], "score": 0.9, "label": "Ips_typographus", "probs": [0.9]}]}
        self.assertEqual(self.classify(old)["detections"][0]["best_taxon"]["link"], IPS_LINKS["species"])

    def test_every_box_gets_its_own(self):
        unsure = record("Scolytinae", "Xyleborini", "Xyleborinus", "Xyleborinus_saxesenii", depth=3)
        first, second, third = self.classify(pipeline_answer(IPS, unsure, record("Scolytinae", "Nonexistini", "Madeupus", ODD)))["detections"]
        self.assertEqual((first["best_taxon"]["rank"], second["best_taxon"]["rank"]), ("species", "genus"))
        self.assertNotIn("best_taxon", third)

    def test_a_kept_photo_gets_them_too(self):
        data = self.classify(pipeline_answer(IPS), keep_image="1")   # however the photo is kept, its names still link
        self.assertEqual(links(data["detections"][0]), IPS_LINKS)

    def test_a_gallery_photo_opened_from_its_specimen_page_gets_them_too(self):
        asset = make_image(image_width=400, image_height=300)
        asset.image_file.save("a.jpg", ContentFile(jpeg()))
        with mock.patch.object(classify_assist, "call_classifier", return_value=pipeline_answer(IPS)):
            response = self.client.post(reverse("tool_classify"), {"asset": str(asset.id)})
        det = response.json()["detections"][0]
        self.assertEqual(links(det), IPS_LINKS)
        self.assertEqual(det["best_taxon"]["link"], IPS_LINKS["species"])

    def test_an_answer_without_boxes_is_left_alone(self):
        data = self.classify(pipeline_answer())
        self.assertEqual((data["status"], data["detections"]), ("success", []))

    def test_a_problem_with_the_service_is_reported_as_before(self):
        upload = SimpleUploadedFile("beetle.jpg", jpeg(), content_type="image/jpeg")
        with mock.patch.object(classify_assist, "call_classifier", side_effect=classify_assist.ClassifyTimeout()):
            response = self.client.post(reverse("tool_classify"), {"image": upload})
        self.assertEqual(response.json(), {"status": "error", "message": classify_assist.TIMEOUT_MESSAGE, "waking": True})


class OneQueryTests(LinkCase):
    """The species list is read once for the whole answer, however many boxes and names it has."""

    def many(self, boxes):
        names = [("Scolytinae", "Ipini", "Ips", "Ips_typographus"), ("Scolytinae", "Xyleborini", "Xyleborinus", "Xyleborinus_saxesenii"),
                 ("Platypodinae", "Platypodini", "Platypus", "Platypus_cylindrus")]
        return pipeline_answer(*(record(*names[i % 3][:3], f"{names[i % 3][3]}_{i}" if i > 2 else names[i % 3][3])
                                 for i in range(boxes)))

    def test_one_query_for_one_box_and_for_many(self):
        for boxes in (1, 3, 40):
            answer = self.many(boxes)
            with self.subTest(boxes=boxes), self.assertNumQueries(1):
                taxon_links.add_links(answer)
            self.assertEqual(len(answer["detections"]), boxes)
            self.assertIn("link", answer["detections"][0]["levels"]["species"])

    def test_a_one_step_detector_takes_one_query_too(self):
        with self.assertNumQueries(1):
            taxon_links.add_links(detector_answer(*["Ips_typographus", "Xyleborinus_saxesenii", ODD] * 5))

    def test_no_names_no_query(self):
        with self.assertNumQueries(0):
            taxon_links.add_links(pipeline_answer())
            taxon_links.add_links(detector_answer(""))

    def test_the_page_asks_the_database_no_more_for_many_boxes_than_for_one(self):
        self.classify(self.many(1))   # warm per-process caches before comparing 1 vs 40 boxes
        counts = []
        for boxes in (1, 40):
            with CaptureQueriesContext(connection) as queries:
                self.classify(self.many(boxes))
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])

    def test_two_rows_with_one_name_give_the_same_link_every_time(self):
        make_taxon("9001", scientific_name="Ips typographus", subfamily="Scolytinae", tribe="Ipini", genus="Ips")
        for _ in range(3):
            answer = pipeline_answer(IPS)
            taxon_links.add_links(answer)
            self.assertEqual(answer["detections"][0]["levels"]["species"]["link"], IPS_LINKS["species"])   # the first row


class OddAnswerTests(LinkCase):
    """The answer comes from another service: whatever its shape, adding links neither fails nor invents one."""

    ODD_ANSWERS = (
        None, [], "success", {}, {"detections": None}, {"detections": "Ips typographus"}, {"detections": {"0": {}}},
        {"detections": [None, "Ips typographus", 7, [], {}]},
        {"detections": [{"levels": "Ips"}, {"levels": []}, {"levels": {}}, {"levels": {"genus": "Ips"}}]},
        {"detections": [{"levels": {"genus": {}, "species": {"taxon": None}, "tribe": {"taxon": ""}, "subfamily": {"taxon": 7}}}]},
        {"detections": [{"levels": {"genus": {"taxon": ["Ips"]}, "species": {"taxon": {"a": 1}}}, "depth": 3}]},
        {"detections": [{"label": None}, {"label": ""}, {"species": 7}, {"label": ["Ips typographus"]}]},
    )

    def test_odd_shapes_are_left_as_they_came(self):
        for answer in self.ODD_ANSWERS:
            before = copy.deepcopy(answer)
            with self.subTest(answer=answer), self.assertNoLogs(taxon_links.logger, "ERROR"):
                taxon_links.add_links(answer)
                self.assertEqual(answer, before)

    def test_an_odd_depth_only_costs_the_best_name(self):
        for depth in (None, "deep", -1, 0, 5, 99, float("inf"), float("nan"), [4]):
            answer = pipeline_answer(IPS)
            answer["detections"][0]["depth"] = depth
            with self.subTest(depth=depth), self.assertNoLogs(taxon_links.logger, "ERROR"):
                taxon_links.add_links(answer)
                self.assertNotIn("best_taxon", answer["detections"][0])
                self.assertEqual(links(answer["detections"][0]), IPS_LINKS)
        for depth in ("3", 3.0, True):   # read as a number where it can be
            answer = pipeline_answer(IPS)
            answer["detections"][0]["depth"] = depth
            taxon_links.add_links(answer)
            self.assertEqual(answer["detections"][0]["best_taxon"]["rank"], ibbi_models.LEVELS[int(depth) - 1])

    def test_a_missing_depth_means_sure_of_the_species(self):
        answer = pipeline_answer(IPS)
        del answer["detections"][0]["depth"]
        taxon_links.add_links(answer)
        self.assertEqual(answer["detections"][0]["best_taxon"]["rank"], "species")

    def test_a_rank_the_answer_leaves_out_is_skipped(self):
        answer = pipeline_answer(IPS)
        del answer["detections"][0]["levels"]["tribe"]
        taxon_links.add_links(answer)
        self.assertEqual(links(answer["detections"][0]), {rank: IPS_LINKS[rank] for rank in ("subfamily", "genus", "species")})

    def test_quotes_and_ampersands_in_a_name_of_ours_are_encoded_in_its_link(self):
        make_taxon('A&B "1"', scientific_name='Oddus "x" & y', subfamily="Scolytinae", tribe="Odd & ini", genus='Oddus "x"')
        answer = pipeline_answer(record("Scolytinae", "odd & ini", 'ODDUS "X"', 'oddus "x" & y'))
        taxon_links.add_links(answer)
        self.assertEqual(links(answer["detections"][0]), {
            "subfamily": IPS_LINKS["subfamily"],
            "tribe": f"{BROWSER}?subfamily=Scolytinae&tribe=Odd+%26+ini",
            "genus": f"{BROWSER}?subfamily=Scolytinae&tribe=Odd+%26+ini&genus=Oddus+%22x%22",
            "species": f"{BROWSER}?species=A%26B+%221%22",
        })
        self.assertEqual(answer["detections"][0]["best_taxon"]["name"], 'Oddus "x" & y')

    def test_a_link_the_service_sends_itself_never_reaches_the_page(self):
        answer = pipeline_answer(IPS, record("Scolytinae", "Nonexistini", "Madeupus", ODD))
        for det in answer["detections"]:
            det["best_taxon"] = {"rank": "species", "name": "x", "link": "javascript:alert(1)"}
            for level in det["levels"].values():
                level["link"] = "javascript:alert(1)"
        ours, unknown = self.classify(answer)["detections"]
        self.assertEqual(links(ours), IPS_LINKS)                                  # ours replace them
        self.assertEqual(ours["best_taxon"]["link"], IPS_LINKS["species"])
        self.assertEqual(links(unknown), {"subfamily": IPS_LINKS["subfamily"]})   # and the others are gone
        self.assertNotIn("best_taxon", unknown)


class FailingLookupTests(LinkCase):
    """The classification matters more than its links."""

    def broken_list(self):
        broken = mock.Mock()
        type(broken).objects = mock.PropertyMock(side_effect=DatabaseError("the database is away"))
        return mock.patch.object(taxon_links, "Taxon", broken)

    def test_the_classification_is_still_answered_without_links(self):
        answer = pipeline_answer(IPS)
        answer["detections"][0]["levels"]["genus"]["link"] = "https://elsewhere.example/"   # nothing of the service's passes either
        with self.broken_list(), self.assertLogs(taxon_links.logger, "ERROR") as logged:
            data = self.classify(answer)
        self.assertEqual(data["status"], "success")
        det = data["detections"][0]
        self.assertEqual((det["label"], det["levels"]["species"]["taxon"]), ("Ips typographus", "Ips typographus"))
        self.assertEqual(links(det), {})
        self.assertNotIn("best_taxon", det)
        self.assertIn("keep_threshold", data)
        self.assertIn("Could not add taxon links", logged.output[0])

    def test_a_problem_building_an_address_does_not_fail_it_either(self):
        with mock.patch.object(taxon_links, "taxon_url", side_effect=RuntimeError("no such page")), \
                self.assertLogs(taxon_links.logger, "ERROR"):
            data = self.classify(pipeline_answer(IPS))
        self.assertEqual((data["status"], len(data["detections"])), ("success", 1))
        self.assertEqual(links(data["detections"][0]), {})


class WhereTheLinksLeadTests(LinkCase):
    """The Taxonomy Browser needs an account: a signed-out visitor signs in and is taken on to the taxon."""

    def test_a_signed_out_visitor_signs_in_and_lands_on_the_taxon(self):
        det = self.classify(pipeline_answer(IPS))["detections"][0]
        for link in (det["best_taxon"]["link"], det["levels"]["genus"]["link"]):
            self.client.logout()
            turned_away = self.client.get(link)
            self.assertEqual(turned_away.status_code, 302)
            self.assertTrue(turned_away["Location"].startswith(reverse("login") + "?next="), turned_away["Location"])
            signed_in = self.client.post(turned_away["Location"], {"username": "user", "password": "pw"})
            self.assertRedirects(signed_in, link, fetch_redirect_response=False)   # the taxon is still in the address
            self.assertEqual(self.client.get(link).status_code, 200)

    def test_the_browser_still_opens_at_what_the_links_name(self):
        # taxon_url writes ?species=<id> and ?subfamily=&tribe=&genus=; the browser's script is what reads them
        browser = (TEMPLATES / "taxonomy_browser.html").read_text(encoding="utf-8")
        self.assertIn('new URLSearchParams(window.location.search).get("species")', browser)
        self.assertIn('btn.dataset.speciesId = node.species_id;', browser)
        self.assertIn('["subfamily", "tribe", "subtribe", "genus"].forEach(function (level) {', browser)
        self.assertIn("return li.dataset.name === name;", browser)   # by our spelling, exactly
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(IPS_LINKS["species"]).status_code, 200)
        tree_payload = self.client.get(reverse("taxonomy_tree_data")).content.decode()
        for ours in ('"species_id": "1733"', '"name": "Ips"', '"name": "Ipini"', '"name": "Scolytinae"'):
            self.assertIn(ours, tree_payload)


class PageTests(SimpleTestCase):
    """What the page does with the links (its script is read as text, as the other AI page tests do)."""

    def part(self, start, end):
        return TEMPLATE[TEMPLATE.index(start):TEMPLATE.index(end)]

    def setUp(self):
        self.link = self.part("function taxonLink(", "const inItalics")
        self.ranks = self.part("function renderRanks(", "// --- Canvas & Interaction Logic ---")

    def test_links_open_in_a_new_tab(self):
        # the result lives only in the page: leaving it would lose it
        self.assertIn("a.target = '_blank';", self.link)
        self.assertIn("a.rel = 'noopener';", self.link)

    def test_names_go_into_the_page_as_text(self):
        self.assertIn("a.append(...content);", self.link)
        self.assertIn("taxon.append(link || level.taxon, level.known ? '' : ' ?');", self.ranks)
        for script in (self.link, self.ranks):
            self.assertNotIn("innerHTML", script)
        self.assertNotIn("level.taxon}", self.ranks)   # never written into a string of HTML
        self.assertNotIn("level.link}", self.ranks)

    def test_only_the_sites_own_addresses_become_links(self):
        self.assertIn(r"if (typeof href !== 'string' || !/^\/(?!\/)/.test(href)) return null;", self.link)
        self.assertIn("a.href = href;", self.link)

    def test_each_rank_links_when_the_answer_says_so_and_stays_text_otherwise(self):
        self.assertIn("taxonLink(level.link, 'underline hover:text-black', level.taxon)", self.ranks)

    def test_redundant_about_link_is_removed_and_one_step_detectors_link_inside_ranks_panel(self):
        self.assertNotIn("aboutTaxon", TEMPLATE)
        self.assertNotIn("renderAbout", TEMPLATE)
        self.assertNotIn("data-testid=\"about-taxon\"", TEMPLATE)
        self.assertNotIn("About ', name", TEMPLATE)
        self.assertIn("const best = det.best_taxon;", self.ranks)
        self.assertIn("taxonLink(best.link, 'underline hover:text-black', best.name)", self.ranks)
        order = [TEMPLATE.index(marker) for marker in ('id="probsChart"', 'id="ranksPanel"', 'id="tagsContainer"')]
        self.assertEqual(order, sorted(order))

    def test_the_links_are_grey_and_underlined_with_a_finger_sized_target(self):
        looks = self.link + self.ranks
        self.assertIn("a.className = look + ' hit-area';", self.link)   # 44px on a touch screen (input.css)
        for colour in ("blue", "indigo", "purple", "violet"):   # blue is IBBI-AI's and purple the players'
            self.assertNotIn(colour, looks)

    def test_a_genus_or_species_is_in_italics(self):
        self.assertIn("const inItalics = rank => rank === 'genus' || rank === 'species';", TEMPLATE)
        self.assertIn("taxon.className = inItalics(rank) ? 'italic' : '';", self.ranks)
