"""
Agreeing with the facts on the species pages or questioning them, and comments: only in groups an editor opened, one vote a person,
shown beside the fact without changing it, and nothing deleted.
"""
import csv
import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import knowledge_people as people
from beetlesgallery.beetles_app.models import (AreaGrant, KnowledgeComment, KnowledgeFact, KnowledgeOpenGroup,
                                               KnowledgeVote)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release


class VoteCase(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load()
        self.open = KnowledgeOpenGroup.objects.create(subject="genus:Testus")
        self.editor = get_user_model().objects.create_user("editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area="facts")
        self.other = get_user_model().objects.create_user("other@example.org", password="pw")

    def vote(self, fact_id="f1", **data):
        return self.client.post(reverse("fact_vote", args=[fact_id]), data)

    def comment(self, text, fact_id="f1"):
        return self.client.post(reverse("fact_comment", args=[fact_id]), {"text": text})

    def hide(self, comment, **data):
        return self.client.post(reverse("comment_hide", args=[comment.pk]), data)


class VotingTests(VoteCase):
    def test_a_vote_is_kept_changed_and_taken_back(self):
        self.vote(says="agree")
        self.assertEqual(list(KnowledgeVote.objects.values_list("fact", "user", "agrees", "reason")), [("f1", self.user.pk, True, "")])
        self.vote(says="question", reason="needs_detail")
        self.assertEqual(list(KnowledgeVote.objects.values_list("agrees", "reason")), [(False, "needs_detail")])
        self.vote(says="")
        self.assertFalse(KnowledgeVote.objects.exists())

    def test_a_question_says_why_and_the_text_becomes_a_comment(self):
        self.assertContains(self.vote(says="question"), "Please say why", status_code=400)
        refused = self.vote(says="question", reason="other", text=" ")
        self.assertContains(refused, "Please explain it", status_code=400)
        self.assertFalse(KnowledgeVote.objects.exists())
        card = self.vote(says="question", reason="other", text="It is another species.")
        self.assertEqual(card.status_code, 200)
        self.assertEqual(KnowledgeComment.objects.get().user, self.user)
        self.assertEqual(KnowledgeComment.objects.get().text, "It is another species.")
        # Flag notes are shown to editors reviewing the fact (not as a public comment thread)
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(reverse("fact_card", args=["f1"])), "It is another species.")

    def test_anything_else_is_not_a_vote(self):
        self.assertEqual(self.vote(says="maybe").status_code, 400)
        self.assertEqual(self.vote().status_code, 400)
        self.assertEqual(self.client.get(reverse("fact_vote", args=["f1"])).status_code, 405)
        self.assertEqual(self.vote("nope", says="agree").status_code, 404)

    def test_votes_show_beside_the_fact_and_change_nothing_else(self):
        before = KnowledgeFact.objects.values().get(pk="f1")
        KnowledgeVote.objects.create(fact_id="f1", user=self.other, agrees=False, reason="doubtful")
        card = self.vote(says="agree")
        self.assertNotContains(card, "other@example.org")
        self.assertContains(card, 'data-kg-tally="f1"')
        page = self.page()
        fact = next(f for one in page.context["lists"] for f in one["facts"] if f.pk == "f1")
        self.assertEqual((fact.agree, fact.question, fact.mine), (1, 1, True))
        # Both regular users and editors see the subtle Flagged badge (no public Agree tallies);
        # only editors see who flagged it and their reason
        self.assertContains(page, "kg-flagged-badge")
        self.assertNotContains(page, '<b class="kg-question">Doubtful</b>')
        self.assertNotContains(page, "other@")
        self.client.force_login(self.editor)
        editor_card = self.client.get(reverse("fact_card", args=["f1"]))
        self.assertContains(editor_card, '<b class="kg-question">Doubtful</b> other')
        self.assertNotContains(editor_card, "other@…")
        self.assertNotContains(editor_card, "other@example.org")
        self.assertContains(self.page(), "kg-flagged-badge")
        self.assertEqual((page.context["n_voted"], page.context["n_facts"]), (1, 10))
        self.assertEqual(KnowledgeFact.objects.values().get(pk="f1"), before)

    def test_a_new_release_keeps_votes_and_comments_even_on_a_dropped_fact(self):
        self.vote("f2", says="agree")
        self.comment("Seen it", "f2")
        newer = small_release()
        newer["facts"] = [f for f in newer["facts"] if f["fact_id"] != "f2"]
        newer["evidence"] = [e for e in newer["evidence"] if e["fact_id"] != "f2"]
        self.load(newer, "v2")
        self.assertEqual((KnowledgeVote.objects.count(), KnowledgeComment.objects.count()), (1, 1))
        self.assertEqual(self.vote("f2", says="").status_code, 400)   # no more votes on it, and the old one stays

    def test_the_csv_counts_the_votes(self):
        self.vote(says="agree")
        text = b"".join(self.client.get(reverse("species_csv", args=["T-1"])).streaming_content).decode("utf-8-sig")
        row = next(r for r in csv.DictReader(io.StringIO(text)) if r["fact_id"] == "f1")
        self.assertEqual((row["people_agree"], row["people_question"]), ("1", "0"))


class OpenGroupTests(VoteCase):
    def test_closed_groups_take_no_votes_or_comments(self):
        self.vote(says="agree")
        self.open.delete()
        # Legacy agree/comment still require an open group, while Flag for review works immediately on any active fact
        self.assertEqual(self.vote("f2", says="agree").status_code, 400)
        self.assertEqual(self.comment("Hello").status_code, 400)
        self.assertEqual(self.vote("f2", says="question", reason="doubtful").status_code, 200)
        card = self.client.get(reverse("fact_card", args=["f2"]))
        self.assertContains(card, 'data-testid="flag-fact-btn"')
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(reverse("fact_card", args=["f2"])), 'data-testid="said"')

    def test_opening_a_group_opens_everything_in_it(self):
        for subject, opened in (("species:T-1", True), ("genus:Testus", True), ("tribe:Testini", False), ("genus:Nope", False)):
            with self.subTest(subject):
                self.assertEqual(people.opened(subject) is not None, opened)
        self.open.delete()
        KnowledgeOpenGroup.objects.create(subject="subfamily:Scolytinae")
        self.assertEqual(people.opened("species:T-1").name, "Scolytinae")

    def test_only_editors_open_and_close(self):
        url = reverse("group_open", args=["genus", "Testus"])
        self.assertEqual(self.client.post(url, {"open": ""}).status_code, 403)
        self.assertNotContains(self.client.get(reverse("group_page", args=["genus", "Testus"])), 'data-testid="open-group"')
        self.client.force_login(self.editor)
        self.assertNotContains(self.client.get(reverse("group_page", args=["genus", "Testus"])), 'data-testid="open-group"')
        self.assertNotContains(self.client.get(reverse("group_page", args=["genus", "Testus"]), {"edit": 1}), 'data-testid="open-group"')
        self.client.post(url, {"open": ""})
        self.assertFalse(KnowledgeOpenGroup.objects.exists())
        self.client.post(url, {"open": "1"})
        self.assertEqual(KnowledgeOpenGroup.objects.get().opened_by, self.editor)


class CommentTests(VoteCase):
    def test_comments_are_text_with_links(self):
        res = self.comment("See https://example.org/a <script>alert(1)</script>")
        self.assertEqual(res.status_code, 200)
        self.client.force_login(self.editor)
        card = self.client.get(reverse("fact_card", args=["f1"]))
        self.assertContains(card, 'href="https://example.org/a"')
        self.assertNotContains(card, "<script>alert")

    def test_empty_long_and_too_many_comments_are_refused_and_the_text_is_kept(self):
        self.assertEqual(self.comment("  ").status_code, 400)
        self.assertContains(self.comment("x" * 2001), "2000 characters", status_code=400)
        KnowledgeComment.objects.bulk_create(
            KnowledgeComment(fact_id="f1", user=self.user, text="again") for _ in range(people.COMMENTS_PER_HOUR))
        self.assertContains(self.comment("One more"), "a lot of comments", status_code=400)
        KnowledgeComment.objects.update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(self.comment("One more").status_code, 200)

    def test_writers_remove_their_own_and_nothing_is_deleted(self):
        self.comment("Oops")
        mine = KnowledgeComment.objects.get()
        self.assertNotContains(self.hide(mine), "Oops")
        self.assertTrue(KnowledgeComment.objects.filter(pk=mine.pk, hidden_at__isnull=False).exists())
        self.client.force_login(self.editor)   # nobody brings it back, and it is not in the download
        self.assertContains(self.hide(mine, show="1"), "The writer removed this comment", status_code=400)
        self.assertNotContains(self.client.get(reverse("fact_card", args=["f1"])), "Oops")
        self.assertNotIn(b"Oops", b"".join(self.client.get(reverse("votes_csv")).streaming_content))

    def test_a_line_break_counts_once(self):
        self.assertEqual(self.comment("a" * 1990 + "\r\n" * 9 + "b").status_code, 200)

    def test_only_an_editor_hides_somebody_elses_and_says_why(self):
        theirs = KnowledgeComment.objects.create(fact_id="f1", user=self.other, text="Buy my beetles")
        self.assertEqual(self.hide(theirs, reason="No").status_code, 400)
        self.client.force_login(self.editor)
        self.assertContains(self.hide(theirs), "Please say why", status_code=400)
        self.hide(theirs, reason="An advert")
        theirs.refresh_from_db()
        self.assertIsNotNone(theirs.hidden_at)
        self.assertEqual(theirs.hidden_reason, "An advert")
        self.assertNotContains(self.client.get(reverse("fact_card", args=["f1"])), "Buy my beetles")
        self.client.force_login(self.user)
        self.assertEqual(self.hide(theirs, show="1").status_code, 400)
        self.client.force_login(self.editor)
        self.assertContains(self.hide(theirs, show="1"), "Buy my beetles")

    def test_a_comment_outlives_the_account(self):
        KnowledgeComment.objects.create(fact_id="f1", user=self.other, text="Still here")
        self.other.delete()
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(reverse("fact_card", args=["f1"])), "a former member")


class VotesDownloadTests(VoteCase):
    def test_editors_get_every_vote_and_comment(self):
        self.vote(says="question", reason="not_in_source", text="=1+1")
        self.assertEqual(self.client.get(reverse("votes_csv")).status_code, 403)
        self.client.force_login(self.editor)
        text = b"".join(self.client.get(reverse("votes_csv")).streaming_content).decode("utf-8-sig")
        vote, comment = csv.DictReader(io.StringIO(text))
        self.assertEqual((vote["fact_id"], vote["says"], vote["reason"]), ("f1", "question", "Not in the source"))
        self.assertEqual(comment["comment"], "'=1+1")   # a spreadsheet must not run it

    def test_everything_needs_an_account(self):
        self.client.logout()
        for url in (reverse("fact_vote", args=["f1"]), reverse("fact_comment", args=["f1"]), reverse("comment_hide", args=[1]),
                    reverse("group_open", args=["genus", "Testus"]), reverse("votes_csv")):
            self.assertEqual(self.client.post(url).status_code, 302, url)
