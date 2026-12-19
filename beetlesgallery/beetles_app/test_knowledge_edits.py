"""
Changing the facts: only editors do it on the pages, what is refused, what an editor's decision about a waiting update does
to the pages, undoing it, and what happens to people's changes when the next release of the knowledge graph is loaded.
"""
import csv
import io

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app import knowledge_edits as edits
from beetlesgallery.beetles_app.knowledge_edit_views import TYPED
from beetlesgallery.beetles_app.knowledge_people import Refused
from beetlesgallery.beetles_app.knowledge_views import get_fact
from beetlesgallery.beetles_app.knowledge_words import WRITTEN, Known, clean, read_source
from beetlesgallery.beetles_app.models import (AreaGrant, KnowledgeComment, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact,
                                               KnowledgeOpenGroup, KnowledgeSource, KnowledgeTaxon, KnowledgeVote)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, evidence, fact, small_release

CITATION = "Smith (2020). More hosts of Testus. Journal of Beetles 12: 1-9"
NEW = {"source": "https://doi.org/10.1234/ABC.5", "citation": CITATION, "where": "p. 3"}


def wider_release():
    """The small release with a second plant, whole countries, and undisputed high-confidence glance facts."""
    tables = small_release()
    # f1 is disputed in small_release() for CSV download tests; edit/undo glance tests need an undisputed high-confidence host
    for row in tables["facts"]:
        if row["fact_id"] == "f1":
            row["disputed"] = "False"
    tables["nodes"].append({"node_id": "gbif:3", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'})
    tables["country_regions"].append({"country_iso2": "DE", "country": "Germany", "continent": "Europe"})
    tables["facts"] += [
        fact("s2", "has_host", subject="species:T-2", object="gbif:3", object_label="Picea abies (L.) H.Karst.",
             n_independent="2", level="high"),
        fact("s3", "occurs_in", subject="species:T-2", object="country:MX", object_label="Mexico", relations="recorded",
             level="high"),
        fact("s4", "occurs_in", subject="species:T-2", object="country:DE", object_label="Germany", relations="recorded",
             level="high"),
    ]
    tables["evidence"] += [evidence("s2"), evidence("s3"), evidence("s4")]
    return tables


@override_settings(FACTS_IN_BACKGROUND=False)
class EditCase(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(wider_release())
        KnowledgeOpenGroup.objects.create(subject="genus:Testus")
        self.editor = get_user_model().objects.create_user("editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area="facts")

    def send(self, fact_id="f1", kind="correct", **data):
        """The form in a fact's pop-up, on the Edit side of a page (taxon_facts.js sends ?edit=1 from there)."""
        return self.client.post(reverse("fact_edit", args=[fact_id]) + "?edit=1", {"kind": kind, **data})

    def add(self, predicate="has_host", taxon="species:T-1", **data):
        return self.client.post(reverse("fact_add") + "?edit=1", {"taxon": taxon, "predicate": predicate, **NEW, **data})

    def suggest(self, fact_id="f1", kind="correct", **data):
        """An update that waits for an editor: what an account that is not an editor writes. No page takes one any more
        (only editors update facts there), so it is made the way the form made it; reviewing one still works."""
        if kind == "add":
            data = {**NEW, **data}
        said, typed = {one: data.get(one, "") for one in TYPED}, {one: data[one] for one in WRITTEN if one in data}
        if kind == "add":
            return edits.suggest(self.user, kind, subject="species:T-1", predicate="has_host", typed=typed, **said)
        if kind == "remove":
            said = {"note": said["note"]}
        return edits.suggest(self.user, kind, fact=get_fact(fact_id), typed=typed, **said)

    def decide(self, do, *some, **data):
        return self.client.post(reverse("fact_decide"), {"do": do, "edit": [e.pk for e in some], **data})

    def facts(self, species_id="T-1"):
        """{fact id: the fact as the page shows it}"""
        return {f.pk: f for f in edits.facts_of([f"species:{species_id}"])}

    def label(self, fact_id="f1"):
        return self.facts()[fact_id].label

    def glance(self, subject="species:T-1"):
        return KnowledgeTaxon.objects.get(pk=subject).glance

    def as_editor(self):
        self.client.force_login(self.editor)


class SuggestTests(EditCase):
    def test_a_suggestion_waits_and_changes_nothing_yet(self):
        self.suggest(label="picea abies", note="The paper says spruce")
        edit = KnowledgeEdit.objects.get()
        self.assertEqual((edit.kind, edit.status, edit.user), ("correct", "waiting", self.user))
        self.assertEqual((edit.after["label"], edit.after["target"]), ("Picea abies (L.) H.Karst.", "gbif:3"))   # the plant the release knows
        self.assertEqual((edit.before["label"], edit.before["target"]), ("Pinus radiata D.Don", "gbif:1"))
        self.assertEqual(self.label(), "Pinus radiata D.Don")
        self.assertEqual(self.page().context["n_waiting"], 1)

    def test_what_is_refused(self):
        self.as_editor()
        for data, why in (
                ({"label": "Pinus radiata D.Don"}, "Nothing was changed"),
                ({"label": "Picea abies"}, "Please say why"),
                ({"label": "", "note": "x"}, "Please fill in"),
                ({"label": "x" * 300, "note": "x"}, "too long"),
                ({"kind": "remove"}, "Please say why"),
                ({"kind": "source"}, "Please give the source"),
                ({"kind": "source", "source": "my own notes"}, "must be a DOI"),
                ({"kind": "source", "source": "10.1234/new"}, "full citation"),
                ({"kind": "source", "citation": "a book I have at home, somewhere"}, "full citation"),
                ({"kind": "source", "source": "javascript:alert(1)"}, "must be a DOI"),
                ({"kind": "delete"}, "Please pick"),
        ):
            with self.subTest(data=data):
                self.assertContains(self.send(**data), why, status_code=400)
        self.assertFalse(KnowledgeEdit.objects.exists())

    def test_what_was_typed_is_still_there_after_a_refusal(self):
        self.as_editor()
        page = self.send(label="Picea abies", where="p. 99")
        self.assertContains(page, 'value="Picea abies"', status_code=400)
        self.assertContains(page, 'value="p. 99"', status_code=400)

    def test_a_form_opened_before_somebody_else_corrected_the_fact(self):
        seen = self.client.get(reverse("fact_card", args=["f1"])).context["code"]
        self.as_editor()
        self.send(label="Picea abies", note="x")
        answer = self.send(label="Pinus radiata D.Don", aspect="attacked", note="My reason", seen=seen)
        self.assertContains(answer, "Somebody else corrected this fact", status_code=400)
        self.assertContains(answer, 'value="Picea abies (L.) H.Karst."', status_code=400)   # the boxes say what it is now
        self.assertContains(answer, "My reason", status_code=400)
        self.assertEqual(self.label(), "Picea abies (L.) H.Karst.")

    def test_a_long_text_of_the_release_does_not_stand_in_the_way(self):
        KnowledgeFact.objects.filter(pk="f1").update(aspect="x" * 300)
        self.as_editor()
        self.assertContains(self.send(label="Picea abies", aspect="x" * 300, note="y"), "Saved.")
        self.assertNotIn("aspect", KnowledgeEdit.objects.get().after)

    def test_odd_addresses_and_input_are_not_an_error(self):
        self.as_editor()
        for query in ("foo:bar", "species:a/b", "\x00", "genus:\x00"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(reverse("fact_changes"), {"taxon": query}).status_code, 200)
                self.assertEqual(self.client.get(reverse("fact_add"), {"taxon": query}).status_code, 404)
        for sent in ({"edit": "²"}, {"edit": "9" * 30}, {"edit": "1", "next": "foo"}, {"edit": "1", "next": "//evil.example"}):
            with self.subTest(sent=sent):
                answer = self.client.post(reverse("fact_decide"), {"do": "accept", **sent})
                self.assertRedirects(answer, reverse("fact_changes"))
        self.assertEqual(self.client.get("/taxonomy/facts/%00/").status_code, 404)
        self.assertEqual(self.client.get("/taxonomy/facts/f1%00/").status_code, 200)
        self.add(label="Abies alba")
        self.client.post(reverse("fact_decide"), {"do": "keep", "edit": KnowledgeEdit.objects.get().pk})

    def test_only_editors_update_facts_and_they_do_in_a_closed_group_too(self):
        self.assertEqual(self.send(kind="remove", note="wrong").status_code, 403)   # an open group does not change that
        self.assertEqual(self.add(label="Abies alba").status_code, 403)
        KnowledgeOpenGroup.objects.all().delete()
        with self.assertRaisesMessage(Refused, "not open"):
            self.suggest(kind="remove", note="wrong")
        self.assertFalse(KnowledgeEdit.objects.exists())
        self.assertNotContains(self.page(edit=1), reverse("fact_add"))
        self.as_editor()
        self.assertNotContains(self.page(), reverse("fact_add"))   # reading, for an editor too
        self.assertContains(self.page(edit=1), reverse("fact_add"))
        self.assertContains(self.send(kind="remove", note="wrong"), "Saved.")

    def test_the_same_suggestion_twice(self):
        self.suggest(kind="remove", note="Not a plant")
        with self.assertRaisesMessage(Refused, "already suggested"):
            self.suggest(kind="remove", note="I agree")

    def test_not_too_many_in_an_hour(self):
        KnowledgeEdit.objects.bulk_create(
            KnowledgeEdit(kind="remove", subject="species:T-1", name="x", predicate="has_host", user=self.user) for _ in range(30))
        with self.assertRaisesMessage(Refused, "a lot of updates"):
            self.suggest(kind="remove", note="x")

    def test_everything_asks_to_sign_in(self):
        self.client.logout()
        for url in (reverse("fact_changes"), reverse("fact_add"), reverse("changes_csv")):
            self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)
        for url in (reverse("fact_edit", args=["f1"]), reverse("fact_decide")):
            self.assertRedirects(self.client.post(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)


class DecideTests(EditCase):
    def suggestion(self, fact_id="f1", **data):
        """What somebody who is not an editor wrote, with an editor signed in afterwards."""
        edit = self.suggest(fact_id, **{"label": "Picea abies", "note": "The paper says spruce", **data})
        self.as_editor()
        return edit

    def status(self, edit):
        edit.refresh_from_db()
        return edit.status

    def test_accepting_changes_the_page_and_undoing_brings_it_back(self):
        # Clear f1's opposing not_a_host (f2) and disputing evidence (doi:c) so f1 is genuinely uncontested after undo
        KnowledgeFact.objects.filter(pk="f2").delete()
        KnowledgeEvidence.objects.filter(fact_id="f1", supports=False).delete()
        edit = self.suggestion()
        self.decide("accept", edit)
        self.assertEqual(self.label(), "Picea abies (L.) H.Karst.")
        self.assertEqual(KnowledgeFact.objects.get(pk="f1").label, "Pinus radiata D.Don")   # the release's own row is untouched
        self.assertContains(self.page(), "Picea abies")
        self.assertEqual(self.glance()["hosts"]["top"][0][0], "Picea abies")
        self.assertEqual(self.glance("genus:Testus")["hosts"]["genera"][0], "Picea")
        card = self.client.get(reverse("fact_card", args=["f1"]))
        self.assertContains(card, "has the host plant Picea abies (L.) H.Karst. (breeding host)")
        self.assertContains(card, "Pinus radiata D.Don")   # what it said before
        self.decide("undo", edit)
        self.assertEqual(self.label(), "Pinus radiata D.Don")
        self.assertEqual(self.glance()["hosts"]["top"][0][0], "Pinus radiata")
        self.decide("accept", edit)   # and it can be accepted again
        self.assertEqual(self.label(), "Picea abies (L.) H.Karst.")

    def test_only_editors_decide(self):
        edit = self.suggestion()
        self.client.force_login(self.user)
        for do in ("accept", "decline", "undo", "keep"):
            self.decide(do, edit, why="x")
            self.assertEqual(self.status(edit), "waiting")
        self.assertNotContains(self.client.get(reverse("fact_changes")), 'value="accept"')

    def test_declining_needs_a_reason(self):
        edit = self.suggestion()
        self.assertContains(self.client.post(reverse("fact_decide"), {"do": "decline", "edit": edit.pk}, follow=True), "Please say why")
        self.decide("decline", edit, why="Table 2 says pine")
        self.assertEqual((self.status(edit), edit.decided_by, edit.decision_note), ("declined", self.editor, "Table 2 says pine"))
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("fact_changes"), {"mine": 1}), "Table 2 says pine")

    def test_writers_take_their_own_back(self):
        edit = self.suggestion()
        self.client.force_login(get_user_model().objects.create_user("other", password="pw"))
        self.decide("take_back", edit)
        self.assertEqual(self.status(edit), "waiting")
        self.client.force_login(self.user)
        self.decide("take_back", edit)
        self.assertEqual(self.status(edit), "undone")

    def test_two_corrections_of_one_fact_go_on_top_of_each_other(self):
        how, plant = self.suggestion(label="Pinus radiata D.Don", aspect="attacked"), self.suggestion()
        self.decide("accept", how, plant)
        self.assertEqual((self.label(), self.facts()["f1"].aspect), ("Picea abies (L.) H.Karst.", "attacked"))
        self.decide("undo", plant)
        self.assertEqual((self.label(), self.facts()["f1"].aspect), ("Pinus radiata D.Don", "attacked"))

    def test_corrections_that_belong_together_are_undone_from_the_top(self):
        self.as_editor()
        for place in ("Germany", "Mexico"):
            self.assertContains(self.send("f4", label=place, note="x"), "Saved.")
        first, second = KnowledgeEdit.objects.order_by("pk")
        self.assertContains(self.client.post(reverse("fact_decide"), {"do": "undo", "edit": first.pk}, follow=True),
                            "corrected again since")
        self.decide("undo", first, second)   # together is fine
        fact = self.facts()["f4"]
        self.assertEqual((fact.label, fact.group, fact.region), ("Chiapas", "Mexico", "North America"))
        self.decide("accept", first)
        self.assertEqual(self.facts()["f4"].group, "Germany")

    def test_a_removal_or_source_is_not_taken_for_what_the_fact_says_later(self):
        removal = self.suggestion(kind="remove", note="Not in the paper")
        source = self.suggestion("f7", kind="source", **NEW)
        self.as_editor()
        self.send(label="Picea abies", note="x")
        self.send("f7", label="concave", note="x")
        page = self.client.post(reverse("fact_decide"), {"do": "accept", "edit": [removal.pk, source.pk]}, follow=True)
        self.assertContains(page, "changed in the meantime")
        self.assertEqual((self.status(removal), self.status(source)), ("waiting", "waiting"))
        self.assertEqual((self.label(), self.facts()["f7"].works), ("Picea abies (L.) H.Karst.", 1))

    def test_the_list_says_what_the_fact_said_at_the_time(self):
        self.as_editor()
        self.send(label="Picea abies", note="x")
        self.send(kind="remove", note="y")
        removal, correction = self.client.get(reverse("fact_changes"), {"status": "accepted"}).context["edits"]
        self.assertIn("Picea abies", removal.says)
        self.assertIn("Pinus radiata", correction.says)

    def test_the_source_of_a_removal_does_not_support_the_fact(self):
        removal = edits.suggest(self.editor, "remove", fact=self.facts()["f1"], **NEW)
        self.assertEqual((removal.status, removal.source_id), ("accepted", "doi:10.1234/abc.5"))
        self.assertFalse(KnowledgeEvidence.objects.filter(source="doi:10.1234/abc.5").exists())

    def test_undoing_never_lists_a_fact_twice(self):
        self.as_editor()
        self.send(kind="remove", note="Better source below")
        self.add(label="Pinus radiata")
        removal, added = KnowledgeEdit.objects.order_by("pk")
        self.decide("undo", removal)
        self.assertEqual(self.status(removal), "accepted")
        self.decide("undo", added)
        self.decide("undo", removal)
        self.assertEqual([pk for pk, f in self.facts().items() if f.target == "gbif:1"], ["f1", "f2"])

    def test_undoing_when_the_release_itself_says_it_twice(self):
        tables = wider_release()
        tables["facts"].append({**next(f for f in tables["facts"] if f["fact_id"] == "f5"), "fact_id": "f5b"})
        self.load(tables, "v1b")
        removals = [self.suggestion(f, kind="remove", note="x") for f in ("f5", "f5b")]
        change = self.suggestion("f5", label="3", note="x")
        self.decide("accept", change)
        self.decide("undo", change)
        self.assertEqual(self.status(change), "undone")
        self.decide("accept", *removals)
        self.assertFalse({"f5", "f5b"} & set(self.facts()))
        self.decide("undo", *removals)
        self.assertLessEqual({"f5", "f5b"}, set(self.facts()))

    def test_enter_in_the_box_for_the_reason_does_not_accept(self):
        self.suggestion()
        page = self.client.get(reverse("fact_changes")).content.decode()
        forms = [form for form in page.split("<form")[1:] if 'value="decline"' in form]
        self.assertEqual(len(forms), 2)
        for form in forms:   # Enter presses the first button of a form
            self.assertTrue(form[form.index("<button"):].startswith("<button disabled hidden>"))

    def test_a_suggestion_that_no_longer_fits_is_not_accepted(self):
        first, second = self.suggestion(), self.suggestion(label="Abies alba")
        self.decide("accept", first)
        self.assertContains(self.client.post(reverse("fact_decide"), {"do": "accept", "edit": second.pk}, follow=True),
                            "changed in the meantime")
        self.assertEqual(self.status(second), "waiting")

    def test_two_corrections_of_the_same_thing_accepted_together(self):
        first, second = self.suggestion(), self.suggestion(label="Abies alba")
        self.decide("accept", first, second)
        self.assertEqual((self.status(first), self.status(second)), ("accepted", "waiting"))

    def test_a_correction_to_something_that_was_added_since_is_not_accepted(self):
        edit = self.suggestion()
        self.add(label="Picea abies")
        self.decide("accept", edit)
        self.assertEqual(self.status(edit), "waiting")
        self.assertEqual(self.label(), "Pinus radiata D.Don")

    def test_a_removed_fact_is_gone_everywhere_but_can_come_back(self):
        KnowledgeVote.objects.create(fact_id="f7", user=self.user, agrees=False, reason="doubtful")
        self.assertEqual(len(self.page().context["conflicts"]), 2)
        edit = self.suggestion("f7", kind="remove", note="Misread")
        self.decide("accept", edit)
        page = self.page()
        self.assertNotContains(page, 'data-fact="f7"')
        self.assertEqual(len(page.context["conflicts"]), 1)   # removing one side settled that disagreement
        rows = b"".join(self.client.get(reverse("species_csv", args=["T-1"])).streaming_content).decode()
        self.assertNotIn("\r\nf7,", rows)
        card = self.client.get(reverse("fact_card", args=["f7"]))
        self.assertNotContains(card, 'data-testid="vote"')
        self.assertEqual(self.client.post(reverse("fact_vote", args=["f7"]), {"says": "agree"}).status_code, 400)
        self.decide("undo", edit, card="f7")
        self.assertContains(self.page(), 'data-fact="f7"')
        self.assertEqual(KnowledgeVote.objects.count(), 1)

    def test_votes_from_before_a_correction_do_not_count_for_what_it_says_now(self):
        url = reverse("fact_vote", args=["f1"])
        self.client.post(url, {"says": "agree"})
        edit = self.suggestion()
        self.decide("accept", edit)
        self.client.force_login(self.user)

        def counted():
            rows = [f for part in self.page().context["lists"] for f in part["facts"] if f.pk == "f1"]
            return rows[0].agree, rows[0].mine
        self.assertEqual(counted(), (0, None))
        self.as_editor()
        self.assertContains(self.client.get(reverse("fact_card", args=["f1"])), "1 flag from before the correction is not counted")
        self.client.force_login(self.user)
        self.client.post(url, {"says": "agree"})   # voting again is about what it says now
        self.assertEqual(counted(), (1, True))
        KnowledgeVote.objects.update(updated_at=edit.created_at)
        self.as_editor()
        self.decide("undo", edit)
        self.client.force_login(self.user)
        self.assertEqual(counted(), (1, True))   # and without the correction the first one counts as before

    def test_what_people_typed_is_never_a_formula_in_a_spreadsheet(self):
        self.as_editor()
        self.add(label="=HYPERLINK(1)", aspect="+1")
        rows = b"".join(self.client.get(reverse("species_csv", args=["T-1"])).streaming_content).decode()
        self.assertIn(",'=HYPERLINK(1),'+1,", rows)

    def test_many_at_once(self):
        some = [self.suggestion(f, kind="remove", note="x") for f in ("f1", "f4", "f5")]
        answer = self.client.post(reverse("fact_decide"), {"do": "accept", "edit": [e.pk for e in some]}, follow=True)
        self.assertContains(answer, "Accepted (3).")
        self.assertFalse({"f1", "f4", "f5"} & set(self.facts()))


class SourceTests(EditCase):
    def setUp(self):
        super().setUp()
        self.as_editor()

    def test_a_new_source_counts_as_another_work(self):
        self.send(kind="source", **NEW)
        edit = KnowledgeEdit.objects.get()
        self.assertEqual((edit.status, edit.source_id, edit.adds_source), ("accepted", "doi:10.1234/abc.5", True))
        self.assertEqual(KnowledgeSource.objects.get(pk=edit.source_id).year, 2020)
        self.assertEqual(self.facts()["f1"].works, 4)
        self.assertContains(self.client.get(reverse("fact_card", args=["f1"])), CITATION)
        self.decide("undo", edit)
        self.assertEqual(self.facts()["f1"].works, 3)
        self.assertFalse(KnowledgeEvidence.objects.filter(source=edit.source_id).exists())

    def test_a_source_that_is_there_already_is_not_counted_twice(self):
        self.send(kind="source", **NEW)
        self.send(kind="source", **NEW)
        self.assertEqual(self.facts()["f1"].works, 4)
        self.assertEqual(KnowledgeEvidence.objects.filter(fact="f1", source="doi:10.1234/abc.5").count(), 1)

    def test_the_source_an_added_fact_came_with_counts_once(self):
        self.add(label="Abies alba")
        added = KnowledgeFact.objects.get(by_people=True)
        self.send(added.pk, kind="source", **NEW)
        edit = KnowledgeEdit.objects.get(kind="add")
        self.decide("undo", edit)
        self.decide("accept", edit)
        self.assertEqual((self.facts()[added.pk].works, KnowledgeEvidence.objects.filter(fact=added).count()), (1, 1))

    def test_a_source_two_changes_name_stays_until_both_are_undone(self):
        self.send(kind="source", **NEW)
        self.send(label="Picea abies", **NEW)
        first, second = KnowledgeEdit.objects.order_by("pk")
        named = KnowledgeEvidence.objects.filter(fact="f1", source=first.source_id)
        self.assertEqual((self.facts()["f1"].works, named.count()), (4, 1))
        self.decide("undo", first)
        self.assertEqual((self.facts()["f1"].works, named.count()), (4, 1))
        self.decide("undo", second)
        self.assertEqual((self.facts()["f1"].works, named.count()), (3, 0))

    def test_a_wrong_citation_can_be_given_again(self):
        self.send(kind="source", **{**NEW, "citation": "Smiht (2020). A citation with a mistake. Journal"})
        self.decide("undo", KnowledgeEdit.objects.get())
        self.send(kind="source", **NEW)
        self.assertEqual(KnowledgeSource.objects.get(pk="doi:10.1234/abc.5").citation, CITATION)

    def test_filling_in_only_a_source_is_not_a_correction(self):
        self.send(label="Pinus radiata D.Don", aspect="breeding host", **NEW)
        self.assertEqual(KnowledgeEdit.objects.get().kind, "source")

    def test_ways_to_write_a_source(self):
        KnowledgeSource.objects.create(source_id="doi:10.5555/known", citation="Known (1999). Known. Known", url="https://example.org/k")
        known = Known()
        for text in ("10.5555/KNOWN", "doi: 10.5555/known", "https://doi.org/10.5555/known", "http://dx.doi.org/10.5555/known."):
            with self.subTest(text=text):
                self.assertEqual(read_source(text, "", known).source_id, "doi:10.5555/known")
        page, book = read_source("https://example.org/page", CITATION, known), read_source("", CITATION, known)
        self.assertNotEqual(page.source_id, book.source_id)
        self.assertEqual((page.url, book.url), ("https://example.org/page", ""))
        self.assertEqual(book.source_id, read_source("", CITATION.upper(), known).source_id)


class AddTests(EditCase):
    def test_a_new_fact_waits_then_shows_with_its_source(self):
        edit = self.suggest(kind="add", label="picea abies", aspect="attacked")
        self.assertEqual(edit.status, "waiting")
        self.as_editor()
        self.decide("accept", edit)
        added = KnowledgeFact.objects.get(by_people=True)
        self.assertEqual((added.pk, added.label, added.target, added.section, added.works),
                         (f"people:{edit.pk}", "Picea abies (L.) H.Karst.", "gbif:3", "hosts", 1))
        self.assertEqual(added.statement, "Testus unus has the host plant Picea abies (L.) H.Karst. (attacked)")
        self.assertContains(self.page(), f'data-fact="{added.pk}"')
        self.assertContains(self.client.get(reverse("fact_card", args=[added.pk])), CITATION)
        self.client.post(reverse("fact_vote", args=[added.pk]), {"says": "agree"})   # people can vote on it like on any other
        self.assertEqual(KnowledgeVote.objects.get().fact_id, added.pk)
        self.decide("undo", edit)
        self.assertNotIn(added.pk, self.facts())
        self.decide("accept", edit)
        self.assertIn(added.pk, self.facts())
        self.assertEqual(KnowledgeVote.objects.count(), 1)

    def test_adding_again_what_was_corrected_meanwhile(self):
        self.as_editor()
        self.add(label="Abies alba")
        first = KnowledgeEdit.objects.get()
        self.send(first.fact_id, label="Picea abies", note="x")
        self.decide("undo", first)
        self.add(label="Picea abies")
        self.decide("accept", first)   # it would say Picea abies too
        self.assertEqual(len([f for f in self.facts().values() if f.target == "gbif:3"]), 1)

    def test_it_needs_a_source_and_must_be_new(self):
        self.as_editor()
        self.assertContains(self.add(label="Abies alba", source="", citation=""), "needs a source", status_code=400)
        self.assertContains(self.add(label="Pinus radiata"), "already listed", status_code=400)
        self.assertContains(self.add(predicate="has_sequences", label="COI"), "Please pick", status_code=400)

    def test_the_form_asks_for_what_that_kind_of_fact_needs(self):
        self.as_editor()
        url = reverse("fact_add")
        self.assertContains(self.client.get(url, {"taxon": "species:T-1"}), "Host plant")
        self.assertContains(self.client.get(url, {"taxon": "species:T-1", "predicate": "occurs_in"}), '<option value="Germany">')
        self.assertContains(self.client.get(url, {"taxon": "species:T-1", "predicate": "has_character_state"}), '<option value="frons">')
        self.assertEqual(self.client.get(url, {"taxon": "species:nope"}).status_code, 404)
        self.assertEqual(self.client.get(url, {"taxon": "plant:x"}).status_code, 404)

    def test_a_group_can_get_a_fact_too(self):
        self.as_editor()
        self.add(taxon="genus:Testus", predicate="has_measurement", label="2-3")
        self.assertContains(self.client.get(reverse("group_page", args=["genus", "Testus"])), "2–3 mm")

    def test_a_new_country_is_on_the_maps(self):
        self.as_editor()
        self.add(predicate="occurs_in", label="germany", aspect="introduced")
        self.assertEqual(self.glance()["countries"]["DE"][1:], ["Germany", "introduced", "Europe"])
        self.assertEqual(self.glance("genus:Testus")["countries"]["DE"], ["", "Germany", 2, "Europe"])


class WordsTests(EditCase):
    def clean(self, predicate, section, **typed):
        return clean(predicate, section, typed, Known())

    def test_places(self):
        self.assertEqual(self.clean("occurs_in", "places", label="germany")["target"], "country:DE")
        chiapas = self.clean("occurs_in", "places", label="Chiapas")
        self.assertEqual((chiapas["target"], chiapas["group"], chiapas["region"]), ("subdivision:MX-CHP", "Mexico", "North America"))
        with self.assertRaisesMessage(Refused, "no country or state"):
            self.clean("occurs_in", "places", label="Atlantis")

    def test_sizes(self):
        for text, said in (("4.50", "4.5 mm"), ("4,5-5 mm", "4.5–5 mm"), ("2 to 2.5", "2–2.5 mm"), ("3–3", "3 mm")):
            self.assertEqual(self.clean("has_measurement", "size", label=text)["label"], said)
        for text in ("big", "5-4", "0", "4 cm", "400"):
            with self.subTest(text=text), self.assertRaises(Refused):
                self.clean("has_measurement", "size", label=text)
        with self.assertRaisesMessage(Refused, "female, male or empty"):
            self.clean("has_measurement", "size", label="4", sex="worker")

    def test_morphology_uses_the_known_body_parts(self):
        flat = self.clean("has_character_state", "traits", label="flat", group="Frons", aspect="shape")
        self.assertEqual((flat["group"], flat["region"], flat["target"]), ("frons", "head", "frons.shape"))
        with self.assertRaisesMessage(Refused, "no body part"):
            self.clean("has_character_state", "traits", label="flat", group="nose", aspect="shape")

    def test_a_plant_nobody_named_yet_is_taken_as_it_is(self):
        new = self.clean("has_host", "hosts", label="  Quercus   alba ")
        self.assertEqual((new["label"], new["target"], new["group"]), ("Quercus alba", "people:quercus alba", ""))

    def test_dna_records_can_only_be_removed(self):
        self.as_editor()
        self.assertContains(self.send("dna:species:T-1:marker:COI", label="x", note="x"), "only removed", status_code=400)
        self.assertContains(self.send("dna:species:T-1:marker:COI", kind="remove", note="x"), "Saved.")


class NextReleaseTests(EditCase):
    """The knowledge graph's next release meets what people changed."""

    def setUp(self):
        super().setUp()
        self.as_editor()

    def again(self, change=lambda tables: None):
        tables = wider_release()
        change(tables)
        self.load(tables, "v2")

    def row(self, tables, fact_id):
        return next(f for f in tables["facts"] if f["fact_id"] == fact_id)

    def status(self):
        return [(status, bool(why)) for status, why in KnowledgeEdit.objects.order_by("pk").values_list("status", "check_again")]

    def test_changes_stay_on_top_of_a_release_that_says_the_same_as_before(self):
        self.send(label="Picea abies", note="x")
        self.send("f4", kind="remove", note="x")
        self.send("f5", kind="source", **NEW)
        self.add(label="Abies alba")
        before, boxes = {pk: f.label for pk, f in self.facts().items()}, (self.glance(), self.glance("genus:Testus"))
        self.again()
        self.assertEqual({pk: f.label for pk, f in self.facts().items()}, before)
        self.assertEqual((self.glance(), self.glance("genus:Testus")), boxes)
        self.assertEqual(KnowledgeEvidence.objects.filter(fact="f5", edit__isnull=False).count(), 1)
        self.assertEqual(self.status(), [("accepted", False)] * 4)

    def test_what_the_release_took_over_is_done_with(self):
        self.send("f7", label="very flat", note="x")
        self.send("f4", kind="remove", note="x")
        self.send("f5", kind="source", **NEW)
        self.add(label="Picea abies")
        added = KnowledgeFact.objects.get(by_people=True)
        KnowledgeVote.objects.create(fact=added, user=self.user, agrees=True)
        KnowledgeComment.objects.create(fact=added, user=self.user, text="Yes")
        source = KnowledgeEdit.objects.get(kind="source").source_id

        def change(tables):
            self.row(tables, "f7")["object_label"] = "very flat"
            tables["facts"] = [f for f in tables["facts"] if f["fact_id"] != "f4"]
            tables["sources"].append({"source_id": source, "citation": CITATION, "year": "2020", "doi": "", "url": ""})
            tables["evidence"].append(evidence("f5", source))
            tables["facts"].append(fact("new", "has_host", object="gbif:3", object_label="Picea abies (L.) H.Karst."))
        self.again(change)
        self.assertEqual(self.status(), [("taken", False)] * 4)
        self.assertEqual([pk for pk, f in self.facts().items() if f.label.startswith("Picea")], ["new"])   # not twice
        self.assertEqual(KnowledgeEvidence.objects.filter(fact="f5", source=source).count(), 1)
        self.assertEqual((KnowledgeVote.objects.get().fact_id, KnowledgeComment.objects.get().fact_id), ("new", "new"))

    def test_there_and_back_again_stays(self):
        self.send("f7", label="very flat", note="x")
        self.send("f7", label="flat", note="No, it was right")
        self.again()
        self.assertEqual(self.status(), [("accepted", False)] * 2)
        self.assertEqual(self.label("f7"), "flat")

    def test_two_corrections_one_after_the_other(self):
        self.send("f7", label="very flat", note="x")
        self.send("f7", label="concave", note="y")
        self.again()   # the release did not change
        self.assertEqual((self.status(), self.label("f7")), ([("accepted", False)] * 2, "concave"))
        self.again(lambda tables: self.row(tables, "f7").update(object_label="very flat"))   # it took the first one over
        self.assertEqual((self.status(), self.label("f7")), ([("taken", False), ("accepted", False)], "concave"))
        self.again(lambda tables: self.row(tables, "f7").update(object_label="concave"))   # and then the second
        self.assertEqual((self.status(), self.label("f7")), ([("taken", False)] * 2, "concave"))
        self.again()   # and went back to what it said at first
        self.assertEqual((self.status(), self.label("f7")), ([("accepted", False)] * 2, "concave"))

    def test_a_fact_that_was_removed_and_added_again_stays(self):
        self.send(kind="remove", note="Better source below")
        self.add(label="Pinus radiata")
        for _ in range(2):
            self.again()
            self.assertEqual(self.status(), [("accepted", False)] * 2)
            self.assertEqual([pk for pk, f in self.facts().items() if f.predicate == "has_host"],
                             [KnowledgeFact.objects.get(by_people=True).pk])

    def test_what_was_done_to_an_added_fact_goes_along_with_it(self):
        other = {"source": "", "citation": "Jones (2021). Another work about Testus. Journal of Beetles", "where": ""}
        self.add(label="Abies alba")
        added = KnowledgeFact.objects.get(by_people=True)
        self.send(added.pk, label="Picea abies", note="x")
        self.send(added.pk, kind="source", **other)
        self.again(lambda tables: tables["facts"].append(
            fact("new", "has_host", object="gbif:3", object_label="Picea abies (L.) H.Karst.")))
        spruce = [f for f in self.facts().values() if f.label.startswith("Picea")]
        self.assertEqual([(f.pk, f.works) for f in spruce], [("new", 3)])   # its own work and the two that people gave
        self.assertEqual(KnowledgeEvidence.objects.filter(fact="new").count(), 2)
        self.assertEqual(self.status(), [("taken", False), ("taken", False), ("accepted", False)])
        self.again(lambda tables: tables["facts"].append(
            fact("new", "has_host", object="gbif:3", object_label="Picea abies (L.) H.Karst.")))
        self.assertEqual(self.facts()["new"].works, 3)

    def test_a_plant_the_release_did_not_know_before(self):
        self.add(label="Quercus alba")

        def change(tables):
            tables["nodes"].append({"node_id": "gbif:9", "node_type": "plant", "props": '{"gbif_family": "Fagaceae"}'})
            tables["facts"].append(fact("oak", "has_host", object="gbif:9", object_label="Quercus alba L."))
        self.again(change)
        self.assertEqual([pk for pk, f in self.facts().items() if "Quercus" in f.label], ["oak"])
        self.assertEqual(self.status(), [("taken", False)])

    def test_a_correction_to_a_plant_the_release_did_not_know_before(self):
        KnowledgeFact.objects.filter(pk="f1").update(group="")
        tables = wider_release()
        for node in tables["nodes"]:
            node["props"] = "{}"   # no families, as for plants GBIF does not know
        self.load(tables, "v1b")
        self.send(label="Quercus alba", note="x")

        def change(tables):
            tables["nodes"].append({"node_id": "gbif:9", "node_type": "plant", "props": '{"gbif_family": "Fagaceae"}'})
            tables["facts"].append(fact("oak", "has_host", subject="species:T-2", object="gbif:9", object_label="Quercus alba L."))
        self.again(change)
        shown = self.facts()["f1"]
        self.assertEqual((shown.label, shown.target, shown.group), ("Quercus alba L.", "gbif:9", "Fagaceae"))

    def test_the_source_of_a_correction_goes_along(self):
        self.add(label="Abies alba")
        added = KnowledgeFact.objects.get(by_people=True)
        other = {"source": "", "citation": "Jones (2021). Another work about Testus. Journal of Beetles", "where": "p. 9"}
        self.send(added.pk, label="Picea abies", **other)
        self.send("f7", label="very flat", **other)

        def change(tables):
            tables["facts"] = [f for f in tables["facts"] if f["fact_id"] != "f7"] + [
                fact("new", "has_host", object="gbif:3", object_label="Picea abies (L.) H.Karst."),
                fact("new7", "has_character_state", object="state:y", object_label="very flat", relations="frons.shape")]
        for _ in range(2):   # the second time nothing more happens
            self.again(change)
            self.assertEqual((self.facts()["new"].works, self.facts()["new7"].works), (3, 2))
            self.assertEqual(KnowledgeEvidence.objects.filter(fact="new7").get().where, "p. 9")
            self.assertFalse(KnowledgeEdit.objects.exclude(check_again="").exists())

    def test_a_corrected_fact_that_the_release_has_of_its_own_too(self):
        self.send("f7", label="very flat", note="x")
        self.again(lambda tables: tables["facts"].append(
            fact("new", "has_character_state", object="state:y", object_label="very flat", relations="frons.shape")))
        self.assertEqual(self.status(), [("accepted", True)])
        self.assertContains(self.client.get(reverse("fact_changes"), {"status": "again"}), "listed twice")

    def test_a_fact_the_release_dropped_is_shown_to_an_editor_and_remembers_its_correction(self):
        self.send("f7", label="very flat", note="x")

        def without(tables):
            tables["facts"] = [f for f in tables["facts"] if f["fact_id"] != "f7"]
        self.again(without)
        self.assertEqual(self.status(), [("accepted", True)])
        self.assertContains(self.client.get(reverse("fact_changes"), {"status": "again"}), "no longer has this fact")
        self.decide("keep", KnowledgeEdit.objects.get())
        self.again(without)   # it is said once
        self.assertEqual(self.status(), [("accepted", False)])
        self.again()
        self.assertEqual(self.label("f7"), "very flat")

    def test_a_removal_counts_again_when_the_fact_comes_back(self):
        self.send("f7", kind="remove", note="x")
        self.again(lambda tables: tables.update(facts=[f for f in tables["facts"] if f["fact_id"] != "f7"]))
        self.assertEqual(self.status(), [("taken", False)])
        self.again()
        self.assertEqual(self.status(), [("accepted", False)])
        self.assertNotIn("f7", self.facts())

    def test_votes_about_what_it_said_before_do_not_come_back(self):
        KnowledgeVote.objects.create(fact_id="f7", user=self.user, agrees=False, reason="doubtful")
        self.send("f7", label="very flat", note="x")
        self.again(lambda tables: self.row(tables, "f7").update(object_label="very flat"))
        self.assertEqual(self.status(), [("taken", False)])
        card = self.client.get(reverse("fact_card", args=["f7"]))
        self.assertEqual((card.context["questioning"], card.context["n_before"]), ([], 1))

    def test_boxes_from_before_changes_could_be_made(self):
        for taxon in KnowledgeTaxon.objects.all():
            for one in taxon.glance.get("countries", {}).values():
                del one[3:]
            taxon.save()
        self.send("s3", kind="remove", note="x")
        group = self.glance("genus:Testus")
        # Removing s3 leaves T-1 only in North America and T-2 only in Europe: continents are not unanimous,
        # while the country map restores continent names for both countries.
        self.assertNotIn("continents", group)
        self.assertEqual(group["countries"]["DE"][3], "Europe")
        self.assertEqual(group["countries"]["MX"][3], "North America")

    def test_an_editor_looks_again_when_the_release_changed_the_fact(self):
        self.send("f7", label="very flat", note="x")
        self.again(lambda tables: self.row(tables, "f7").update(object_label="concave"))
        self.assertEqual(self.status(), [("accepted", True)])
        self.assertEqual(self.label("f7"), "very flat")
        self.assertContains(self.client.get(reverse("fact_changes"), {"status": "again"}), 'value="keep"')
        self.decide("keep", KnowledgeEdit.objects.get())
        edit = KnowledgeEdit.objects.get()
        self.assertEqual((edit.check_again, edit.before["label"]), ("", "concave"))


class ChangesPageTests(EditCase):
    def test_everyone_sees_who_changed_what(self):
        self.suggest(label="Picea abies", note="=cmd()")
        page = self.client.get(reverse("fact_changes"))
        for text in ("Testus unus", "Pinus radiata D.Don", "Picea abies (L.) H.Karst.", self.user.username, 'value="take_back"'):
            self.assertContains(page, text)
        self.assertEqual(list(self.client.get(reverse("fact_changes"), {"taxon": "species:T-2"}).context["edits"]), [])
        self.assertEqual(self.client.get(reverse("fact_changes"), {"taxon": "nonsense", "status": "x", "page": "-1"}).status_code, 200)

    def test_editors_download_them_all(self):
        self.assertIn(self.client.get(reverse("changes_csv")).status_code, (302, 403))
        self.as_editor()
        self.send(label="Picea abies", note="=cmd()")
        self.add(label="Abies alba")
        text = b"".join(self.client.get(reverse("changes_csv")).streaming_content).decode("utf-8-sig")
        correction, added = csv.DictReader(io.StringIO(text))
        self.assertEqual((correction["old_label"], correction["new_label"]), ("Pinus radiata D.Don", "Picea abies (L.) H.Karst."))
        self.assertEqual(correction["note"], "'=cmd()")   # a spreadsheet must not run it
        self.assertEqual(added["source_doi"], "10.1234/abc.5")

    def test_the_way_back_is_never_another_site(self):
        edit = self.suggest(kind="remove", note="x")
        self.as_editor()
        self.assertRedirects(self.decide("accept", edit, next="https://evil.example/"), reverse("fact_changes"))

    def test_a_full_page_takes_few_queries(self):
        KnowledgeEdit.objects.bulk_create(
            KnowledgeEdit(kind="remove", subject="species:T-1", name="Testus unus", predicate="has_host", fact_id="f1", user=self.user)
            for _ in range(40))
        with CaptureQueriesContext(connection) as queries:
            self.client.get(reverse("fact_changes"))
        self.assertLess(len(queries), 16)


class ManySourcesTests(EditCase):
    def test_a_long_list_of_sources_is_only_sent_when_asked_for(self):
        KnowledgeSource.objects.bulk_create(KnowledgeSource(source_id=f"x:{i}", citation=f"Work {i}") for i in range(80))
        KnowledgeEvidence.objects.bulk_create(KnowledgeEvidence(fact_id="f1", source_id=f"x:{i}") for i in range(80))
        card = self.client.get(reverse("fact_card", args=["f1"]))
        every = self.client.get(reverse("fact_card", args=["f1"]), {"all": 1})
        self.assertContains(card, 'data-kg-every="f1"')
        self.assertNotContains(every, "data-kg-every")
        self.assertLess(card.content.count(b"Work "), 20)
        self.assertGreaterEqual(every.content.count(b"Work "), 80)


class AllFactKindsAndSourceSearchTests(EditCase):
    """Verify every addable fact type, subdivision-country & glossary body-part fallbacks, newly added species, and source autocomplete."""

    def test_all_eight_addable_fact_predicates_succeed_end_to_end(self):
        self.as_editor()
        cases = (
            ("has_host", {"label": "Abies alba", "aspect": "breeding host"}),
            ("not_a_host", {"label": "Quercus robur"}),
            ("has_fungal_associate", {"label": "Raffaelea lauricola", "aspect": "ambrosia fungus (larval food)"}),
            ("has_natural_enemy", {"label": "Thanasimus formicarius", "aspect": "predator"}),
            ("has_associated_organism", {"label": "Tarsonemus ips", "aspect": "phoretic (carried)"}),
            ("occurs_in", {"label": "Germany", "aspect": "native"}),
            ("has_measurement", {"label": "3.2-4.1", "aspect": "body length", "sex": "female"}),
            ("has_character_state", {"group": "pronotum", "aspect": "sculpture", "label": "coarsely asperate", "sex": "male"}),
        )
        for predicate, fields in cases:
            with self.subTest(predicate=predicate):
                get_resp = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": predicate})
                self.assertEqual(get_resp.status_code, 200)
                self.assertContains(get_resp, 'data-kg-source-search')
                post_resp = self.add(predicate=predicate, taxon="species:T-1", **fields)
                self.assertEqual(post_resp.status_code, 200, post_resp.content.decode("utf-8"))
                self.assertContains(post_resp, "Added.")

        added_predicates = set(KnowledgeFact.objects.filter(subject="species:T-1", by_people=True).values_list("predicate", flat=True))
        self.assertEqual(added_predicates, {p for p, _ in cases})
        # Glossary fallback body part "pronotum" resolves to canonical region "thorax"
        pronotum_fact = KnowledgeFact.objects.get(subject="species:T-1", by_people=True, predicate="has_character_state")
        self.assertEqual((pronotum_fact.group, pronotum_fact.region), ("pronotum", "thorax"))

    def test_country_resolved_even_when_release_only_has_subdivision_facts(self):
        # small_release() has subdivision:MX-CHP (group="Mexico") and NO country:MX fact
        self.load(small_release(), "v_subdiv_only")
        self.as_editor()
        resp = self.add(predicate="occurs_in", taxon="species:T-2", label="Mexico", aspect="native")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Added.")
        added = KnowledgeFact.objects.get(subject="species:T-2", by_people=True, predicate="occurs_in")
        self.assertEqual((added.target, added.label, added.region), ("country:MX", "Mexico", "North America"))

    def test_newly_published_species_can_immediately_receive_facts_and_render_add_button(self):
        from beetlesgallery.beetles_app import species_draft
        AreaGrant.objects.create(user=self.editor, area="species_tables")
        self.as_editor()
        staged = species_draft.stage_change(
            self.editor,
            kind="add_species",
            fields={"scientific_name": "Testus novus", "subfamily": "Scolytinae", "tribe": "Testini"},
        )
        new_id = staged["change"]["target_id"]
        species_draft.publish_draft(self.editor, "Add Testus novus for fact test")

        # Edit panel for the brand-new species shows "+ Add a fact" even with 0 facts
        panel_before = self.client.get(reverse("species_page", args=[new_id]), {"panel": "1", "edit": "1"})
        self.assertEqual(panel_before.status_code, 200)
        self.assertContains(panel_before, 'data-testid="add-fact"')

        # Adding a host plant fact to the newly published species succeeds and refreshes its panel
        resp = self.add(predicate="has_host", taxon=f"species:{new_id}", label="Picea abies", aspect="breeding host")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Added.")

        panel_after = self.client.get(reverse("species_page", args=[new_id]), {"panel": "1", "edit": "1"})
        self.assertContains(panel_after, "Picea abies")

    def test_source_search_autocomplete_matches_and_enforces_permissions(self):
        KnowledgeSource.objects.create(
            source_id="doi:10.9999/wood1982",
            doi="10.9999/wood1982",
            url="https://doi.org/10.9999/wood1982",
            citation="Wood, S.L. 1982. The bark and ambrosia beetles of North and Central America.",
            year=1982,
        )
        # Unprivileged user gets 403
        self.client.force_login(self.user)
        denied = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "sources_q": "Wood"})
        self.assertEqual(denied.status_code, 403)

        # Editor gets matching publications by author + year or DOI
        self.as_editor()
        short = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "sources_q": "W"})
        self.assertEqual(short.status_code, 200)
        self.assertEqual(short.json()["sources"], [])

        hit = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "sources_q": "Wood 1982"})
        self.assertEqual(hit.status_code, 200)
        sources = hit.json()["sources"]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["doi"], "10.9999/wood1982")

        doi_hit = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "sources_q": "10.9999/wood1982"})
        self.assertEqual(len(doi_hit.json()["sources"]), 1)

    def test_size_form_uses_select_with_body_length_default(self):
        self.as_editor()
        resp = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": "has_measurement"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('<select name="aspect"', html)
        self.assertIn('<option selected>body length</option>', html)
        self.assertIn('<option>body width</option>', html)

    def test_relationship_how_field_is_constrained_dropdown_and_omitted_for_negative_predicates(self):
        self.as_editor()
        for predicate, expected_opt in (
            ("has_host", "breeding host"),
            ("has_fungal_associate", "ambrosia fungus (larval food)"),
            ("has_natural_enemy", "parasitoid"),
            ("has_associated_organism", "phoretic (carried)"),
            ("occurs_in", "native"),
        ):
            with self.subTest(predicate=predicate):
                resp = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": predicate})
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode("utf-8")
                self.assertIn('<select name="aspect"', html)
                self.assertNotIn('<input name="aspect"', html)
                self.assertIn(f"<option>{expected_opt}</option>", html)

        # Negative predicates have no relationship subtype, so "How" is omitted
        neg_resp = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": "not_a_host"})
        self.assertEqual(neg_resp.status_code, 200)
        neg_html = neg_resp.content.decode("utf-8")
        self.assertNotIn('name="aspect"', neg_html)

        # Editing an existing fact preserves a legacy non-default aspect value in the dropdown
        KnowledgeFact.objects.filter(pk="f1").update(aspect="legacy custom relation")
        card = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"})
        card_html = card.content.decode("utf-8")
        self.assertIn('<select name="aspect"', card_html)
        self.assertIn("<option selected>legacy custom relation</option>", card_html)

