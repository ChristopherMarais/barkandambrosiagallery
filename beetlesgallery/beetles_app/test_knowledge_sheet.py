"""
Changing many facts at once with a spreadsheet: downloading a sheet, changing and uploading it, looking at what it changes,
applying it and undoing it.
"""
import csv
import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge_sheet as sheet
from beetlesgallery.beetles_app.models import (AreaGrant, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeTaxon, KnowledgeUpload, Synonym,
                                               Taxon)
from beetlesgallery.beetles_app.test_knowledge import evidence, fact
from beetlesgallery.beetles_app.test_knowledge_edits import CITATION, NEW, EditCase, wider_release


class SheetCase(EditCase):
    def setUp(self):
        super().setUp()
        AreaGrant.objects.create(user=self.editor, area="bulk_facts")
        self.as_editor()

    def get_sheet(self, taxon="Testus unus"):
        """The sheet as a spreadsheet reads it: [{"fact_id": "f1", ...}]"""
        text = b"".join(self.client.get(reverse("facts_sheet"), {"taxon": taxon}).streaming_content).decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text)))

    def upload(self, rows, columns=sheet.COLUMNS, delimiter=",", encoding="utf-8-sig", follow=True, **data):
        out = io.StringIO()
        writer = csv.DictWriter(out, columns, delimiter=delimiter, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        file = SimpleUploadedFile("changes.csv", out.getvalue().encode(encoding), content_type="text/csv")
        return self.client.post(reverse("facts_bulk"), {"file": file, **data}, follow=follow)

    def changed(self, changes, taxon="Testus unus"):
        """The sheet with some cells changed: {"f1": {"what": "Picea abies"}}"""
        rows = self.get_sheet(taxon)
        for row in rows:
            row.update(changes.get(row["fact_id"], {}))
        return rows

    def new(self, **cells):
        return {"taxon": "Testus unus", "kind": "Host plant", "what": "Abies alba", "source": NEW["source"], "citation": CITATION, **cells}

    def do(self, what, upload=None):
        upload = upload or KnowledgeUpload.objects.latest("pk")
        return self.client.post(reverse("facts_upload", args=[upload.pk]), {"do": what}, follow=True)

    def problems(self, answer):
        self.assertEqual(answer.status_code, 400)
        self.assertFalse(KnowledgeEdit.objects.exists())
        return answer.context["result"].listed if "result" in answer.context else answer.context["error"]


class DownloadTests(SheetCase):
    def test_a_sheet_has_the_facts_as_they_read_now(self):
        self.send("f7", label="very flat", note="x")
        self.send("f4", kind="remove", note="x")
        rows = {row["fact_id"]: row for row in self.get_sheet()}
        self.assertNotIn("f4", rows)
        flat = rows["f7"]
        self.assertEqual((flat["taxon_id"], flat["taxon"], flat["kind"], flat["group"], flat["how"], flat["what"]),
                         ("species:T-1", "Testus unus", "Morphology", "frons", "shape", "very flat"))

    def test_a_genus_comes_with_its_species(self):
        self.assertEqual({row["taxon"] for row in self.get_sheet("testus")}, {"Testus", "Testus unus", "Testus duo"})
        self.assertEqual(self.get_sheet("genus:Testus"), self.get_sheet("Testus"))

    def test_the_empty_sheet_and_names_that_are_not_there(self):
        self.assertEqual(self.get_sheet(""), [])
        for name in ("Nothing here", "Scolytinae", "species:nope"):   # a subfamily is too much
            self.assertRedirects(self.client.get(reverse("facts_sheet"), {"taxon": name}), reverse("facts_bulk"))

    def test_an_old_name_finds_the_species(self):
        Synonym.objects.create(taxon=self.one, name_id="N-9", described_scientific_name="Bostrichus priscus")
        self.assertEqual({row["taxon"] for row in self.get_sheet("Bostrichus priscus")}, {"Testus unus"})

    def test_only_for_people_with_the_permission(self):
        """Being an editor of facts is not enough."""
        KnowledgeUpload.objects.create(pk=7, filename="x.csv")
        AreaGrant.objects.filter(area="bulk_facts").delete()
        for url in (reverse("facts_bulk"), reverse("facts_sheet"), reverse("facts_upload", args=[7])):
            for person in (self.user, self.editor):
                self.client.force_login(person)
                self.assertEqual((self.client.get(url).status_code, self.client.post(url).status_code), (403, 403))
            self.client.logout()
            self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)


class WhereTests(SheetCase):
    def test_the_way_in_is_data_management_and_the_taxonomy_tab(self):
        link = reverse("facts_bulk")
        self.assertContains(self.client.get(reverse("data_management")), link)
        tab = f'href="{link}" class="tab-segment'   # the Taxonomy section's tab (site_sections.py), nothing else
        for url in (reverse("species_page", args=["T-1"]), reverse("fact_changes")):
            page = self.client.get(url, follow=True).content.decode()
            self.assertEqual(page.count(link), page.count(tab), url)
        AreaGrant.objects.filter(area="bulk_facts").delete()   # still an editor of facts
        self.assertNotContains(self.client.get(reverse("data_management")), link)

    def test_somebody_who_is_not_an_editor_undoes_the_whole_upload(self):
        AreaGrant.objects.filter(area="facts").delete()
        self.upload(self.changed({"f1": {"what": "Picea abies"}}), note="x")
        page = self.do("apply")
        self.assertContains(page, "Undo this upload")
        self.assertNotContains(page, reverse("fact_decide"))
        self.assertContains(self.do("undo"), "1 update undone.")

    def test_only_they_can_open_the_sheet_from_the_list_of_updates(self):
        self.upload(self.changed({"f1": {"what": "Picea abies"}}), note="x")
        self.do("apply")
        url = reverse("facts_upload", args=[KnowledgeUpload.objects.get().pk])
        self.assertContains(self.client.get(reverse("fact_changes")), url)
        AreaGrant.objects.filter(area="bulk_facts").delete()
        self.assertNotContains(self.client.get(reverse("fact_changes")), url)


class UploadTests(SheetCase):
    def test_from_sheet_to_page_and_back(self):
        before = {pk: (f.label, f.aspect, f.works) for pk, f in self.facts().items()}
        box = KnowledgeTaxon.objects.get(pk="genus:Testus").glance
        rows = self.changed({"f1": {"what": "picea abies"}, "f4": {"action": "remove"}, "f7": {"source": NEW["source"], "citation": CITATION},
                             "f8": {"sex": "female", "note": "Only females"}})
        page = self.upload([*rows, self.new(how="attacked")], note="After reading Smith")
        upload = KnowledgeUpload.objects.get()
        self.assertRedirects(page, reverse("facts_upload", args=[upload.pk]))
        self.assertContains(page, "Apply 5 updates")
        self.assertEqual((upload.rows, upload.unchanged), (len(rows) + 1, len(rows) - 4))
        self.assertEqual({pk: (f.label, f.aspect, f.works) for pk, f in self.facts().items()}, before)   # nothing happened yet
        self.assertContains(self.do("apply"), "5 updates applied.")
        now = self.facts()
        self.assertEqual((now["f1"].label, now["f7"].works, now["f8"].sex), ("Picea abies (L.) H.Karst.", 2, "female"))
        self.assertNotIn("f4", now)
        self.assertIn("Abies alba", {f.label for f in now.values()})
        notes = dict(KnowledgeEdit.objects.values_list("fact", "note"))
        self.assertEqual((notes.pop("f8"), set(notes.values())), ("Only females", {"After reading Smith"}))   # the new fact too
        self.assertNotEqual(KnowledgeTaxon.objects.get(pk="genus:Testus").glance, box)
        self.assertContains(self.do("undo"), "5 updates undone.")
        self.assertEqual({pk: (f.label, f.aspect, f.works) for pk, f in self.facts().items()}, before)
        self.assertEqual(KnowledgeTaxon.objects.get(pk="genus:Testus").glance, box)
        self.assertContains(self.do("apply"), "5 updates applied.")
        self.assertIn("Abies alba", {f.label for f in self.facts().values()})

    def test_a_sheet_nobody_changed(self):
        self.assertEqual(self.problems(self.upload(self.get_sheet("Testus"))), "Nothing was changed in this file.")

    def test_what_a_spreadsheet_does_to_a_file(self):
        rows = self.changed({"f1": {"what": "  Picea   abies ", "note": "x"}})
        self.assertContains(self.upload(rows, delimiter=";"), "Apply 1 update<")
        self.assertContains(self.upload([*rows, dict.fromkeys(sheet.COLUMNS, "")]), "Apply 1 update<")   # an empty row at the end
        self.assertEqual(KnowledgeUpload.objects.count(), 1)   # the one before was never applied, and is gone
        self.assertEqual(KnowledgeEdit.objects.count(), 1)

    def test_changing_only_the_species_or_the_kind_is_noticed(self):
        for change, why in (({"taxon": "Testus duo"}, "another species"), ({"taxon_id": "species:T-2"}, "another species"),
                            ({"kind": "Size"}, "kind of a fact")):
            with self.subTest(change=change):
                self.assertIn(why, self.problems(self.upload(self.changed({"f1": change}), note="x"))[0][1])

    def test_numbers_that_a_spreadsheet_took_for_dates_stay(self):
        KnowledgeFact.objects.filter(pk__in=("f7", "f8")).update(label="1.25")
        for text in ("25. Jan", "Jan 25", "25.01.2026", "125"):
            with self.subTest(text=text):
                page = self.upload(self.changed({"f1": {"what": "Picea abies"}, "f7": {"what": text}}), note="x")
                self.assertContains(page, f"made “{text}” of “1.25”")
                self.assertEqual([e.fact_id for e in KnowledgeEdit.objects.all()], ["f1"])
        self.upload(self.changed({"f7": {"what": "1.35"}}), note="x")
        self.assertEqual(KnowledgeEdit.objects.get().after["label"], "1.35")

    def test_text_that_looks_like_a_formula_comes_back_as_it_was(self):
        KnowledgeFact.objects.filter(pk="f1").update(label="=Pinus", aspect="-")
        self.assertEqual({row["fact_id"]: row["what"] for row in self.get_sheet()}["f1"], "'=Pinus")
        self.assertEqual(self.problems(self.upload(self.get_sheet())), "Nothing was changed in this file.")

    def test_an_empty_cell_keeps_and_clear_empties(self):
        page = self.upload(self.changed({"f1": {"how": ""}, "f7": {"how": "", "what": "very flat"}}), note="x")
        self.assertEqual([e.fact_id for e in KnowledgeEdit.objects.all()], ["f7"])
        self.assertContains(page, "Write CLEAR to empty “breeding host”")
        self.upload(self.changed({"f1": {"how": "clear"}}), note="x")
        self.do("apply")
        self.assertEqual(self.facts()["f1"].aspect, "")

    def test_every_problem_is_named_with_its_row_and_nothing_is_kept(self):
        rows = self.changed({"f1": {"what": "Picea abies"}, "f4": {"what": "Atlantis", "note": "x"}, "f5": {"what": "long", "note": "x"},
                             "f7": {"action": "destroy"}, "f8": {"taxon": "Testus duo", "note": "x"}, "f9": {"kind": "Size", "note": "x"},
                             "f2": {"note": "Only a note"}, "f3": {"group": "Something", "note": "x"}})
        rows += [self.new(source="", citation=""), self.new(what="Pinus radiata"), self.new(kind="Colour"), self.new(taxon="Nobody"),
                 self.new(fact_id="zzz"), self.new(taxon="", taxon_id="species:T-1"), self.new(what="abies ALBA"), self.new(action="remove")]
        said = dict(self.problems(self.upload(rows)))
        number = {row.get("fact_id"): n for n, row in enumerate(rows, 2)}
        first_new = len(rows) - 8 + 2
        for row, why in ((number["f1"], "Please say why"), (number["f4"], "no country or state"), (number["f5"], "not a size"),
                         (number["f7"], "can only be “remove”"), (number["f8"], "cannot move to another species"),
                         (number["f9"], "kind of a fact cannot be changed"), (number["f2"], "nothing was changed"),
                         (number["f3"], "only be changed for morphology"), (first_new, "needs a source"), (first_new + 1, "already listed"),
                         (first_new + 2, "There is no kind “Colour”"), (first_new + 3, "not in the species list"),
                         (first_new + 4, "no fact with the id"), (first_new + 6, f"Row {first_new + 5} says"), (first_new + 7, "fact_id is needed")):
            with self.subTest(why=why):
                self.assertIn(why, said[row])
        self.assertNotIn(first_new + 5, said)
        self.assertFalse(KnowledgeUpload.objects.exists())

    def test_a_fact_that_was_changed_on_the_site_since(self):
        rows = self.changed({"f7": {"what": "concave"}})
        self.send("f7", label="very flat", note="x")
        self.send("f1", label="Picea abies", note="x")
        KnowledgeEdit.objects.filter(fact="f1").update(note="kept")
        answer = self.upload(rows, note="x")
        self.assertIn("now says “very flat”", answer.context["result"].listed[0][1])
        self.assertEqual(len(answer.context["result"].listed), 1)   # f1 was not touched in the sheet, so it stays as it is now
        self.assertEqual(self.label("f1"), "Picea abies (L.) H.Karst.")

    def test_a_taxon_id_that_was_dragged_down_is_noticed(self):
        answer = self.upload([self.new(taxon_id="species:T-2")])
        self.assertIn("is Testus duo, not Testus unus", self.problems(answer)[0][1])

    def test_removing_makes_room_for_adding(self):
        rows = [self.new(what="Pinus radiata"), *self.changed({"f1": {"action": "Remove", "note": "Better source"}})]
        self.upload(rows)
        self.assertContains(self.do("apply"), "2 updates applied.")
        self.assertEqual([f.by_people for f in self.facts().values() if f.predicate == "has_host"], [True])

    def test_corrections_make_room_for_each_other_in_any_order(self):
        rows = self.changed({"f7": {"what": "convex"}, "f8": {"what": "concave"}})
        for some in (rows, rows[::-1]):
            self.upload(some, note="x")
            self.assertContains(self.do("apply"), "2 updates applied.")
            self.assertEqual((self.label("f7"), self.label("f8")), ("convex", "concave"))
            self.assertContains(self.do("undo"), "2 updates undone.")
            KnowledgeUpload.objects.all().delete()
            KnowledgeEdit.objects.all().delete()

    def test_the_word_add_in_a_new_row(self):
        self.upload([self.new(what="Pinus radiata", action="add"), *self.changed({"f1": {"action": "remove", "note": "x"}})])
        self.assertContains(self.do("apply"), "2 updates applied.")

    def test_a_removal_keeps_its_source(self):
        self.upload(self.changed({"f1": {"action": "remove", "source": NEW["source"], "citation": CITATION, "page": "p. 3"}}))
        edit = KnowledgeEdit.objects.get()
        self.assertEqual((edit.kind, edit.source_id, edit.where), ("remove", "doi:10.1234/abc.5", "p. 3"))

    def test_cells_that_a_kind_of_fact_does_not_have(self):
        self.assertIn("“sex” is not used", self.problems(self.upload(self.changed({"f1": {"sex": "female"}}), note="x"))[0][1])
        self.assertIn("no source", self.problems(self.upload(self.changed({"f1": {"page": "p. 3"}}), note="x"))[0][1])
        page = self.upload([self.new(sex="female", group="Fagaceae")])
        self.assertContains(page, "“sex” is left out")
        self.assertContains(page, "“group” is left out: the site fills it in")

    def test_names_that_are_missing_or_there_more_than_twice(self):
        for n in range(3):
            Taxon.add_root(valid_species_id=f"D-{n}", scientific_name="Testus duplex", genus="Testus", tribe="T", subfamily="S")
        Taxon.add_root(valid_species_id="D-9", scientific_name="", genus="Testus", tribe="T", subfamily="S")
        self.assertTrue(self.get_sheet())
        self.assertIn("more than one species", self.problems(self.upload([self.new(taxon="Testus duplex")]))[0][1])

    def test_each_new_fact_keeps_its_own_page(self):
        self.upload([self.new(what="Abies alba", source="", citation="", page="p. 12"), self.new(what="Larix decidua", source="", citation="")],
                    source=NEW["source"], citation=CITATION, where="p. 4")
        self.assertEqual(list(KnowledgeEdit.objects.order_by("pk").values_list("where", flat=True)), ["p. 12", "p. 4"])

    def test_one_source_for_all_new_facts(self):
        self.upload([self.new(what=plant, source="", citation="") for plant in ("Abies alba", "Larix decidua")] + [self.new(what="Fagus sylvatica", source="10.1/x")],
                    source=NEW["source"], citation=CITATION, where="p. 4")
        self.assertFalse(KnowledgeEdit.objects.exists())   # 10.1/x is not a DOI
        self.upload([self.new(what=plant, source="", citation="") for plant in ("Abies alba", "Larix decidua")],
                    source=NEW["source"], citation=CITATION, where="p. 4")
        self.do("apply")
        self.assertEqual(KnowledgeEvidence.objects.filter(source="doi:10.1234/abc.5", where="p. 4").count(), 2)

    def test_only_some_columns(self):
        rows = [{"fact_id": "f1", "what": "Picea abies", "note": "x"}]
        self.assertContains(self.upload(rows, columns=["fact_id", "what", "note"]), "Apply 1 update<")
        new = [{"taxon": "Testus unus", "kind": "host plant", "what": "Abies alba", "source": NEW["source"], "citation": CITATION}]
        self.assertContains(self.upload(new, columns=["taxon", "kind", "what", "source", "citation"]), "Apply 1 update<")

    def test_files_that_cannot_be_read(self):
        rows = self.changed({"f1": {"what": "Picea ábies"}})
        self.assertIn("CSV UTF-8", self.problems(self.upload(rows, encoding="cp1252", columns=["fact_id", "what"])))
        self.assertIn("CSV UTF-8", self.problems(self.upload(rows, encoding="utf-16")))
        self.assertIn("no column called “colour”", self.problems(self.upload(rows, columns=["fact_id", "colour"])))
        self.assertIn("names of the columns", self.problems(self.upload(rows, columns=["what"])))
        self.assertIn("choose a file", self.client.post(reverse("facts_bulk")).context["error"])
        empty = SimpleUploadedFile("a.csv", b"\x00\x01\x02", content_type="text/csv")
        self.assertEqual(self.client.post(reverse("facts_bulk"), {"file": empty}).status_code, 400)


class ApplyTests(SheetCase):
    def test_what_changed_while_the_preview_was_open_is_set_aside(self):
        self.upload(self.changed({"f1": {"what": "Picea abies"}, "f7": {"what": "very flat"}}), note="x")
        self.send("f7", label="concave", note="y")
        self.assertContains(self.do("apply"), "1 update applied. 1 could not be applied")
        self.assertEqual((self.label("f1"), self.label("f7")), ("Picea abies (L.) H.Karst.", "concave"))
        upload = KnowledgeUpload.objects.get()
        self.assertEqual(upload.edits.get(status="declined").decision_note, "The fact was changed in the meantime.")
        self.assertContains(self.client.get(reverse("facts_upload", args=[upload.pk]), {"show": "declined"}), "changed in the meantime")

    def test_clicking_twice_applies_once(self):
        self.upload([self.new()])
        self.do("apply")
        self.assertNotContains(self.do("apply"), "updates applied")
        self.assertEqual(KnowledgeFact.objects.filter(by_people=True).count(), 1)

    def test_cancelling(self):
        self.upload([self.new()])
        self.assertContains(self.do("cancel"), "Nothing was changed.")
        self.assertFalse(KnowledgeEdit.objects.exists() or KnowledgeUpload.objects.exists())
        self.upload([self.new()])
        self.do("apply")
        self.assertContains(self.do("cancel"), "applied already")
        self.assertEqual(KnowledgeUpload.objects.count(), 1)
        self.assertEqual(KnowledgeEdit.objects.get().status, "accepted")

    def test_a_new_upload_waits_while_the_one_before_is_being_applied(self):
        """It would delete the updates that were just applied (tried with two connections; here only that it takes the locks)."""
        self.upload([self.new()])
        with CaptureQueriesContext(connection) as queries:
            self.upload([self.new()])
        said = [q["sql"] for q in queries]
        locks = [n for n, sql in enumerate(said) if '"knowledge_upload"' in sql and sql.endswith("FOR UPDATE")]
        deletes = [n for n, sql in enumerate(said) if sql.startswith("DELETE")]
        self.assertTrue(locks and deletes and locks[0] < deletes[0])
        self.assertEqual(KnowledgeUpload.objects.count(), 1)

    def test_cancelled_in_another_tab(self):
        self.upload([self.new()])
        upload = KnowledgeUpload.objects.get()
        with mock.patch("beetlesgallery.beetles_app.knowledge_sheet_views.get_object_or_404", return_value=upload):
            KnowledgeUpload.objects.all().delete()   # between opening the page and the click
            for what in ("cancel", "apply", "undo"):
                self.assertContains(self.do(what, upload), "This upload was cancelled.")

    def test_a_removal_is_set_aside_when_the_fact_was_corrected_since(self):
        self.upload(self.changed({"f1": {"action": "remove"}, "f7": {"source": NEW["source"], "citation": CITATION}}), note="x")
        self.send("f1", label="Picea abies", note="y")
        self.send("f7", label="concave", note="y")
        self.assertContains(self.do("apply"), "2 could not be applied")
        self.assertEqual((self.label("f1"), self.facts()["f7"].works), ("Picea abies (L.) H.Karst.", 1))

    def test_the_preview_says_what_the_fact_says_now(self):
        self.send("f1", label="Picea abies", note="y")
        page = self.upload(self.changed({"f1": {"action": "remove"}}), note="x")
        self.assertContains(page, "Picea abies")
        self.assertNotContains(page, "Pinus radiata")

    def test_applying_again_leaves_out_what_was_undone_by_itself(self):
        self.upload(self.changed({"f1": {"what": "Picea abies"}, "f7": {"what": "concave"}}), note="x")
        self.do("apply")
        self.decide("undo", KnowledgeEdit.objects.get(fact="f7"))
        self.assertContains(self.do("undo"), "Apply again (1)")
        self.assertContains(self.do("apply"), "1 update applied.")
        self.assertEqual((self.label("f1"), self.label("f7")), ("Picea abies (L.) H.Karst.", "flat"))

    def test_a_draft_while_a_release_is_loaded(self):
        """The release now knows the plant, and has the fact."""
        self.upload([self.new(what="Abies alba")])
        tables = wider_release()
        tables["nodes"].append({"node_id": "gbif:4", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'})
        tables["facts"].append(fact("n1", "has_host", object="gbif:4", object_label="Abies alba"))
        tables["evidence"].append(evidence("n1"))
        self.load(tables, "v2")
        self.assertContains(self.do("apply"), "1 could not be applied")
        self.assertEqual([f.pk for f in self.facts().values() if "Abies" in f.label], ["n1"])

    def test_drafts_are_nowhere_else(self):
        self.upload(self.changed({"f1": {"what": "Picea abies"}}), note="x")
        edit = KnowledgeEdit.objects.get()
        self.assertEqual(self.page().context["n_waiting"], 0)
        self.assertEqual(list(self.client.get(reverse("fact_changes")).context["edits"]), [])
        self.assertNotIn(b"Picea", b"".join(self.client.get(reverse("changes_csv")).streaming_content))
        self.decide("accept", edit)
        self.assertEqual(self.label(), "Pinus radiata D.Don")
        self.do("apply")
        self.assertContains(self.client.get(reverse("fact_changes")), reverse("facts_upload", args=[edit.upload_id]))

    def test_later_changes_stay_when_an_upload_is_undone(self):
        self.upload(self.changed({"f1": {"what": "Picea abies"}, "f7": {"what": "very flat"}}), note="x")
        self.do("apply")
        self.send("f7", label="concave", note="y")
        self.assertContains(self.do("undo"), "1 update undone. 1 could not be undone")
        self.assertEqual((self.label("f1"), self.label("f7")), ("Pinus radiata D.Don", "concave"))

    def test_the_page_of_an_upload_shows_one_kind_at_a_time(self):
        self.upload([*self.changed({"f1": {"what": "Picea abies"}, "f4": {"action": "remove"}}), self.new()], note="x")
        url = reverse("facts_upload", args=[KnowledgeUpload.objects.get().pk])
        self.assertEqual(len(self.client.get(url).context["edits"]), 3)
        self.assertEqual([e.fact_id for e in self.client.get(url, {"show": "remove"}).context["edits"]], ["f4"])
        self.assertEqual(self.client.get(url, {"show": "nonsense"}).status_code, 200)
