"""
The list of questioned facts on the Updates page, for editors: the facts on the pages that somebody questions, the most
questioned first, each with the reasons, how many agree, and the way to it on its taxon's page, ready for editing.
The facts are made up (test_knowledge.small_release).
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import knowledge_edit_views
from beetlesgallery.beetles_app.models import KnowledgeFact, KnowledgeVote
from beetlesgallery.beetles_app.test_knowledge_edits import EditCase


class QuestionedCase(EditCase):
    def setUp(self):
        super().setUp()
        self.readers = [get_user_model().objects.create_user(f"reader{n}", password="pw") for n in range(5)]
        self.as_editor()

    def say(self, fact_id, *reasons, agree=0):
        """One reader questions the fact for each reason given; ``agree`` more of them agree with it."""
        KnowledgeVote.objects.bulk_create(
            [KnowledgeVote(fact_id=fact_id, user=who, agrees=False, reason=why) for who, why in zip(self.readers, reasons)]
            + [KnowledgeVote(fact_id=fact_id, user=who, agrees=True) for who in self.readers[len(reasons):len(reasons) + agree]])

    def listed(self, **query):
        return self.client.get(reverse("fact_changes"), {"status": "questioned", **query})

    def text(self, **query):
        """What the page says, without its markup."""
        return " ".join(strip_tags(self.listed(**query).content.decode()).split())

    def ids(self, **query):
        page = self.listed(**query)
        return [fact.pk for fact in page.context["page_obj"]] if page.context["status"] == "questioned" else None


class QuestionedTests(QuestionedCase):
    def test_the_most_questioned_first_with_reasons_and_who_agrees(self):
        self.say("f1", "needs_detail", agree=2)
        self.say("s2", "doubtful", "not_in_source", "doubtful", agree=1)
        self.say("f4", agree=3)   # nobody questions it
        page = self.listed()
        first, second = page.context["page_obj"]
        self.assertEqual((first.pk, first.taxon, first.n_question, first.n_agree), ("s2", "Testus duo", 3, 1))
        self.assertEqual(first.reasons, [("Not in the source", 1), ("Doubtful", 2)])
        self.assertEqual((second.pk, second.taxon, second.n_question, second.n_agree), ("f1", "Testus unus", 1, 2))
        self.assertIn("Testus duo Flagged by 3: Not in the source 1, Doubtful 2.", self.text())
        self.assertIn("Flagged for review 2", self.text())   # the tab counts the facts
        self.assertContains(page, 'data-fact="s2"')   # opens its pop-up, with the forms: this is the Edit side
        self.assertContains(page, "Picea abies (L.) H.Karst.")
        self.assertContains(page, f'href="{reverse("species_page", args=["T-2"])}?edit=1#fact=s2"')
        self.assertContains(page, 'data-testid="questioned-browser-link"')

    def test_only_editors_have_it(self):
        self.say("f1", "doubtful")
        self.assertEqual(self.ids(), ["f1"])
        self.assertIsNone(self.ids(mine=1))   # "only mine" is about updates
        self.client.force_login(self.user)
        page = self.listed()
        self.assertNotEqual(page.context["status"], "questioned")
        self.assertNotContains(page, "Questioned")
        self.assertNotContains(page, 'data-testid="questioned"')

    def test_facts_that_the_pages_no_longer_show_are_left_out(self):
        self.say("f1", "doubtful")
        self.say("s2", "doubtful")
        KnowledgeFact.objects.filter(pk="s2").update(in_release=False)   # the release dropped it
        self.assertEqual(self.ids(), ["f1"])
        self.send(kind="remove", note="Not in the paper")
        self.assertEqual(self.ids(), [])
        self.assertContains(self.listed(), "No facts are flagged for review right now.")
        self.decide("undo", knowledge_edit_views.KnowledgeEdit.objects.get())
        self.assertEqual(self.ids(), ["f1"])

    def test_a_corrected_fact_reads_as_on_its_page_and_only_later_questions_count(self):
        self.say("f1", "doubtful", "doubtful", agree=1)
        self.send(label="picea abies", note="The paper says spruce")
        self.assertEqual(self.ids(), [])   # they questioned what it said before
        KnowledgeVote.objects.filter(fact_id="f1", user=self.readers[0]).delete()
        KnowledgeVote.objects.create(fact_id="f1", user=self.readers[0], agrees=False, reason="better_source")
        fact, = self.listed().context["page_obj"]
        self.assertEqual((fact.n_question, fact.n_agree, fact.reasons), (1, 0, [("Better source needed", 1)]))
        self.assertEqual(fact.says, self.facts()["f1"].statement)
        self.assertIn("Picea abies", fact.says)

    def test_the_ones_of_one_taxon(self):
        self.say("f1", "doubtful")
        self.say("s2", "doubtful", "doubtful")
        self.assertEqual(self.ids(), ["s2", "f1"])
        self.assertEqual(self.ids(taxon="species:T-1"), ["f1"])
        self.assertIn("Flagged for review 1", self.text(taxon="species:T-1"))

    def test_it_is_paged_like_the_other_lists(self):
        for fact_id in ("f1", "s2", "f4"):
            self.say(fact_id, "doubtful")
        with mock.patch.object(knowledge_edit_views, "PER_PAGE", 2):
            self.assertEqual(len(self.ids()), 2)
            self.assertEqual(len(self.ids(page=2)), 1)
            self.assertContains(self.listed(), 'data-testid="pager-changes"')

    def test_a_longer_list_takes_no_more_queries(self):
        self.say("f1", "doubtful", "not_in_source", agree=1)
        self.listed()   # what is only read once (the session, the access areas) is read now
        with CaptureQueriesContext(connection) as short:
            self.assertEqual(len(self.ids()), 1)
        for fact_id in ("s2", "f4", "f5", "f7", "s3", "s4"):
            self.say(fact_id, "doubtful", "other", "needs_detail", agree=2)
        with CaptureQueriesContext(connection) as long:
            self.assertEqual(len(self.ids()), 7)
        self.assertEqual(len(long), len(short))
        # The votes are read twice: how many facts there are (for the tab and the pager), and the list itself
        self.assertEqual(len([q for q in long if "knowledge_vote" in q["sql"]]), 2)
