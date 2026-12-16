"""What goes up and down the taxonomy (knowledge_shared.py): what a genus gets from its species, and a species from its genus."""
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge_edits as edits
from beetlesgallery.beetles_app.knowledge_shared import Shared, common, steps
from beetlesgallery.beetles_app.models import KnowledgeFact, KnowledgeTaxon, Taxon
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, evidence, fact, small_release
from beetlesgallery.beetles_app.test_knowledge_edits import EditCase
from beetlesgallery.beetles_app.testing import make_taxon

PINE, SPRUCE = (("species", "Pinus radiata"), ("genus", "Pinus"), ("family", "Pinaceae")), (("genus", "Picea"), ("family", "Pinaceae"))


class RuleTests(SimpleTestCase):
    def test_a_partner_from_exact_to_wide(self):
        self.assertEqual(steps("gbif:1", "Pinus radiata D.Don", "Pinaceae", "hosts"), PINE)
        self.assertEqual(steps("gbif:1", "Pinaceae", "Pinaceae", "hosts"), (("family", "Pinaceae"),))
        self.assertEqual(steps("text:conifers", "conifers", "", "hosts"), ())
        self.assertEqual(steps("gbif:9", "Thanasimus formicarius (L.)", "predatory beetles", "enemies")[-1], ("kind", "predatory beetles"))

    def test_what_all_have_is_said_as_exactly_as_they_agree(self):
        self.assertEqual(common([{PINE}, {PINE}, {PINE}]), {"of": 3, "all": [["species", "Pinus radiata", 3]], "most": []})
        self.assertEqual(common([{PINE}, {PINE}, {SPRUCE}]), {"of": 3, "all": [["family", "Pinaceae", 3]], "most": []})

    def test_what_most_have_is_said_beside_it(self):
        found = common([{PINE}] * 4 + [{SPRUCE}])
        self.assertEqual((found["all"], found["most"]), ([["family", "Pinaceae", 5]], [["species", "Pinus radiata", 4]]))
        self.assertEqual(common([{PINE}] * 3 + [{SPRUCE}])["most"], [])   # 75% is not most

    def test_a_species_with_records_of_another_kind_of_plant_counts(self):
        self.assertEqual(common([{PINE}, {PINE}, {()}]), {"of": 3, "all": [], "most": []})

    def test_too_few_species_say_nothing(self):
        self.assertIsNone(common([{PINE}, {PINE}]))

    def test_a_large_group_needs_more_species_with_records(self):
        shared = Shared()
        for i in range(3):
            shared.add(f"species:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high")
            shared.add(f"species:{i}", "has_character_state", "frons.shape", "flat", "frons", "head", "shape", "", "high")
        self.assertEqual(set(shared.group({f"species:{i}": {} for i in range(30)})), {"hosts", "traits"})
        self.assertEqual(shared.group({f"species:{i}": {} for i in range(31)}), {})

    def test_doubted_facts_and_facts_about_groups_are_left_out(self):
        shared = Shared()
        for i in range(3):
            shared.add(f"species:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "doubted")
            shared.add(f"genus:{i}", "has_host", "gbif:1", "Pinus radiata D.Don", "Pinaceae", "", "", "", "high")
        self.assertEqual(shared.partners, {})

    def test_a_country_hardly_any_work_names_does_not_count(self):
        boxes = {f"species:{i}": {"countries": {"MX": ["f", "Mexico", "few" if i == 0 else "", "North America"]}} for i in range(3)}
        self.assertNotIn("places", Shared().lists(boxes))
        boxes["species:0"]["countries"]["MX"][2] = "introduced"
        self.assertEqual(Shared().lists(boxes)["places"]["all"], [["country", "Mexico", 3]])

    def test_states_are_counted_among_the_species_with_a_record_on_that_character_and_sex(self):
        shared = Shared()
        for i, (state, sex) in enumerate([("flat", ""), ("flat", ""), ("flat", ""), ("convex", "male")]):
            shared.add(f"species:{i}", "has_character_state", "frons.shape", state, "frons", "head", "shape", sex, "medium")
        self.assertEqual(shared.traits([f"species:{i}" for i in range(4)]), [["frons.shape", "", "head", "frons", "shape", "flat", 3, 3]])


def family_release():
    """Testus with five species: T-1, T-3 and T-4 have a flat frons and a host in Pinaceae, T-5 has no records."""
    tables = small_release()
    tables["nodes"].append({"node_id": "gbif:3", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'})
    tables["facts"] = [f for f in tables["facts"] if f["fact_id"] != "f8"]   # T-1's frons is not convex as well
    tables["conflicts"], tables["conflict_links"] = tables["conflicts"][1:], [
        {"conflict_id": "c3", "role": "flagged", "fact_id": "s1"}]
    for i in (3, 4, 5):
        tables["species"].append({"species_id": f"species:T-{i}", "name": f"Testus no{i}", "genus": "Testus", "tribe": "Testini"})
    for i in (3, 4):
        tables["facts"] += [
            fact(f"h{i}", "has_host", subject=f"species:T-{i}", object="gbif:3", object_label="Picea abies (L.) H.Karst."),
            fact(f"t{i}", "has_character_state", subject=f"species:T-{i}", object="state:y", object_label="flat", relations="frons.shape",
                 statement=f"Testus no{i} has frons shape: flat")]
        tables["evidence"] += [evidence(f"h{i}"), evidence(f"t{i}")]
    return tables


class FamilyCase(KnowledgeCase):
    def setUp(self):
        super().setUp()
        for i in (3, 4, 5):
            make_taxon(f"T-{i}", scientific_name=f"Testus no{i}", genus="Testus", species=f"no{i}", tribe="Testini", subfamily="Scolytinae")
        make_taxon("T-9", scientific_name="Testus sp. undetermined", genus="Testus", tribe="Testini", subfamily="Scolytinae")

    def shared(self, subject="genus:Testus"):
        return KnowledgeTaxon.objects.get(pk=subject).glance["shared"]

    def genus(self, **query):
        return self.client.get(reverse("group_page", args=["genus", "Testus"]), query)

    def behind(self, **query):
        return self.client.get(reverse("group_shared", args=["genus", "Testus"]), query)


class GenusTests(FamilyCase):
    def setUp(self):
        super().setUp()
        self.load(family_release())

    def test_it_is_worked_out_when_a_release_is_loaded(self):
        shared = self.shared()
        self.assertEqual(shared["hosts"], {"of": 4, "all": [["family", "Pinaceae", 4]], "most": []})
        self.assertEqual(shared["traits"], [["frons.shape", "", "head", "frons", "shape", "flat", 3, 3]])
        self.assertNotIn("fungi", shared)

    def test_working_it_out_again_gives_the_same(self):
        before = self.shared()
        edits.refresh_groups(["species:T-1"], ["species:T-1"])
        self.assertEqual(self.shared(), before)

    def test_groups_loaded_before_this_existed_get_it_at_the_first_update(self):
        before, row = self.shared(), KnowledgeTaxon.objects.get(pk="genus:Testus")
        del row.glance["shared"]
        row.save()
        self.assertNotContains(self.genus(), 'data-testid="shared-section-hosts"')
        self.assertNotContains(self.genus(), "species with records")
        edits.refresh_groups(["species:T-1"], [])
        self.assertEqual(self.shared(), before)

    def test_nothing_of_it_becomes_a_fact(self):
        self.assertFalse(KnowledgeFact.objects.filter(subject="genus:Testus").exclude(pk="g1").exists())

    def test_the_page_says_how_many_species(self):
        for page in (self.genus(), self.genus(panel=1)):
            self.assertNotContains(page, "Shared by its species")
            self.assertNotContains(page, 'id="kg-shared"')
            self.assertContains(page, 'data-testid="shared-section-hosts"', count=1)
            self.assertContains(page, 'data-testid="shared-trait-pill"', count=1)
            self.assertContains(page, 'all <span class="digit-group">4</span> species with records')

    def test_a_line_opens_the_species_behind_it(self):
        page = self.behind(kind="hosts", level="family", value="Pinaceae")
        self.assertEqual(page.context["has"], [("Testus duo", "s1"), ("Testus no3", "h3"), ("Testus no4", "h4"), ("Testus unus", "f1")])
        self.assertContains(page, 'data-fact="h3"')
        page = self.behind(kind="hosts", level="species", value="Picea abies")
        self.assertEqual((page.context["n_has"], page.context["others"]), (2, ["Testus duo", "Testus unus"]))
        page = self.behind(kind="traits", level="state", value="flat", character="frons.shape")
        self.assertEqual([one for one, _ in page.context["has"]], ["Testus no3", "Testus no4", "Testus unus"])
        self.assertContains(page, "frons, shape")

    def test_every_line_on_the_page_leads_to_as_many_species_as_it_says(self):
        shown = self.genus().context["shared"]
        lines = [one for row in shown["lists"] for one in row["all"] + row["most"]] + [one for _, some in shown["parts"] for one in some]
        self.assertGreater(len(lines), 1)
        for one in lines:
            with self.subTest(one["name"]):
                page = self.client.get(one["link"])
                self.assertEqual((page.context["n_has"], page.context["n_has"] + page.context["n_others"]), (one["n"], one["of"]))

    def test_unknown_lines_are_not_found(self):
        for query in ({}, {"kind": "nonsense", "level": "x", "value": "y"}, {"kind": "hosts", "level": "family", "value": "Fagaceae"}):
            self.assertEqual(self.behind(**query).status_code, 404)

    def test_it_needs_an_account(self):
        self.client.logout()
        self.assertEqual(self.behind(kind="hosts", level="family", value="Pinaceae").status_code, 302)


class SpeciesTests(FamilyCase):
    def setUp(self):
        super().setUp()
        self.load(family_release())

    def test_it_gets_morphology_its_genus_shares_where_it_has_no_record(self):
        page = self.page("T-5")
        self.assertEqual(page.context["n_from_group"], 1)
        self.assertContains(page, "from its genus, all 3")
        self.assertNotIn("morphology", page.context["gaps"])
        self.assertEqual(page.context["n_facts"], 0)   # and it is not counted as a fact

    def test_its_own_record_wins(self):
        self.assertEqual(self.page("T-1").context["n_from_group"], 0)
        self.assertNotContains(self.page("T-1"), "from its genus")

    def test_other_kinds_are_only_a_line_about_the_genus(self):
        page = self.page("T-5")
        self.assertEqual(page.context["lists"], [])
        self.assertContains(page, "Nothing recorded for this species. In its genus")
        self.assertEqual([(h["key"], h["shared"]) for h in page.context["hints"]],
                         [("hosts", [{"name": "Pinaceae", "italic": False, "n": 4, "of": 4}])])
        self.assertIn("fungi", page.context["gaps"])   # nothing to say about the genus either

    def test_without_anything_shared_the_line_says_what_sources_say_about_the_genus(self):
        self.load(small_release())
        KnowledgeFact.objects.filter(pk="s1").update(in_release=False)
        page = self.page("T-2")
        self.assertContains(page, "Sources say of its genus")
        self.assertContains(page, 'data-fact="g1"')

    def test_the_download_has_only_what_sources_say(self):
        text = b"".join(self.client.get(reverse("species_csv", args=["T-5"])).streaming_content).decode()
        self.assertNotIn("flat", text)

    def test_a_species_without_a_genus(self):
        Taxon.objects.filter(valid_species_id="T-5").update(genus="")
        self.assertEqual(self.page("T-5").status_code, 200)


@override_settings(FACTS_IN_BACKGROUND=False)
class UpdateTests(FamilyCase, EditCase):
    def setUp(self):
        super().setUp()
        self.load(family_release())
        self.as_editor()

    def test_an_update_changes_what_the_genus_shares(self):
        self.send("h3", "remove", note="Another beetle")
        self.assertEqual(self.shared()["hosts"]["of"], 3)
        self.assertEqual([n for n, _ in self.behind(kind="hosts", level="family", value="Pinaceae").context["has"]],
                         ["Testus duo", "Testus no4", "Testus unus"])

    def test_and_so_does_one_of_its_morphology(self):
        self.send("t3", "remove", note="Another beetle")   # two species are too few
        self.assertNotIn("traits", self.shared())
        self.assertIn("hosts", self.shared())
        self.assertEqual(self.page("T-5").context["n_from_group"], 0)
