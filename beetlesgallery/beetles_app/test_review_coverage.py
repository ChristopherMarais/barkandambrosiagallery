"""Images -> Coverage: who may open it, what it counts, where its links lead, and the pests a superuser adds."""
import re
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import areas, review_coverage, review_order
from beetlesgallery.beetles_app.models import AreaGrant, Beetles, ReviewOrder, ReviewPest, Synonym
from beetlesgallery.beetles_app.test_review_order import SiteCase, editor_removes, fact
from beetlesgallery.beetles_app.testing import make_image, make_taxon


class CoverageCase(SiteCase):
    def setUp(self):
        super().setUp()
        self.address = reverse("images_coverage")
        self.reader = self.person("reader", areas.COVERAGE)
        self.client.force_login(self.reader)
        later = mock.patch("beetlesgallery.beetles_app.tasks.refresh_review_order_task.delay")
        self.later = later.start()
        self.addCleanup(later.stop)

    @staticmethod
    def person(name, *switches):
        user = get_user_model().objects.create_user(name, password="pw")
        AreaGrant.objects.bulk_create([AreaGrant(user=user, area=area) for area in switches])
        return user

    def open(self):
        cache.delete(review_coverage.CACHE_KEY)
        response = self.client.get(self.address)
        self.assertEqual(response.status_code, 200)
        return response

    def line(self, label):
        line = next(line for line in self.open().context["lines"] if line["label"] == label)
        return line["validated"], line["of"], line["new"]


class WhoTests(CoverageCase):
    def test_only_people_with_the_switch_and_superusers(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.address), f"{reverse('login')}?next={self.address}", fetch_redirect_response=False)
        for user, code in ((self.user, 403), (self.staff, 403), (self.reader, 200), (self.superuser, 200)):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.client.get(self.address).status_code, code)

    def test_the_tab_is_there_for_them_only(self):
        tab = 'data-testid="tab-images-coverage"'
        self.assertContains(self.client.get(reverse("beetles_image_browser")), tab)
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(reverse("beetles_image_browser")), tab)

    def test_only_a_superuser_changes_the_pests(self):
        self.assertNotContains(self.open(), "<textarea")
        for do in ("add", "remove", "refresh"):
            self.assertEqual(self.client.post(self.address, {"do": do, "names": "Alphus unus", "species_id": "T1"}).status_code, 403)
        self.assertFalse(ReviewPest.objects.exists())
        self.later.assert_not_called()


class CountsTests(CoverageCase):
    def test_groups_and_species_with_a_validated_photo(self):
        self.beetle(self.duo)
        self.beetle(self.betus)
        self.beetle(self.genus_only)
        self.assertEqual(self.line("Subfamilies")[:2], (1, 1))
        self.assertEqual(self.line("Tribes")[:2], (1, 2))
        self.assertEqual(self.line("Genera")[:2], (1, 2))
        self.assertEqual(self.line("Species")[:2], (1, 3))     # "sp. undetermined" is not a species

    def test_a_name_that_stops_at_a_tribe_counts_for_the_tribe_and_is_no_genus(self):
        self.beetle(self.tribe_only)
        self.assertEqual((self.line("Tribes")[:2], self.line("Genera")[:2]), ((1, 2), (1, 1)))
        self.assertEqual(self.open().context["genera"], [])
        self.beetle(self.tribe_only, "validated")
        self.assertEqual((self.line("Tribes")[:2], self.line("Genera")[:2]), ((2, 2), (1, 1)))

    def test_what_does_not_count(self):
        self.beetle(self.duo, "validated", is_deleted=True)
        self.beetle(self.duo, "validated", aspect="label")
        self.beetle(self.betus, "validated", image=make_image(is_deleted=True))
        self.assertEqual(self.line("Species")[:2], (1, 1))

    def test_an_image_or_specimen_counts_once_in_each_group(self):
        """Also when two species of the group are on the image, or two photos of a specimen have different names."""
        image = make_image()
        for taxon in (self.unus, self.duo, self.duo, self.genus_only, self.betus):
            self.beetle(taxon, image=image)
        self.beetle(self.duo, "validated", depicts_specimen="s1 ")     # S1 is validated as unus too
        groups = review_coverage.groups_in_use()
        self.assertEqual({name: (group["waiting"], group["validated"]) for rank in groups.values() for name, group in rank.items()}, {
            "Alphinae": (1, 1), "Alphini": (1, 1), "Betini": (1, 0), "Alphus": (1, 1), "Betus": (1, 0),
            "Alphus unus": (1, 1), "Alphus duo": (1, 1), "Betus unus": (1, 0)})

    def test_a_validated_beetle_next_to_one_that_waits(self):
        image = make_image()
        self.beetle(self.duo, "validated", image=image)
        self.beetle(self.betus, image=image)
        groups = review_coverage.groups_in_use()["species"]
        self.assertEqual({name: (group["waiting"], group["validated"]) for name, group in groups.items()},
                         {"Alphus unus": (0, 1), "Alphus duo": (0, 1), "Betus unus": (1, 0)})

    def test_new_is_a_first_validated_photo_of_the_last_days(self):
        def validated(roi, days):
            Beetles.objects.filter(pk=roi.pk).update(bbox_validated_at=None if days is None else timezone.now() - timedelta(days=days))
        validated(self.checked, 3)
        self.assertEqual(self.line("Species"), (1, 1, 1))
        validated(self.checked, review_coverage.NEW_DAYS + 1)
        self.assertEqual(self.line("Species"), (1, 1, 0))
        validated(self.checked, None)     # nobody knows when: not new
        self.assertEqual(self.line("Species"), (1, 1, 0))
        validated(self.beetle(self.duo, "validated"), 2)
        self.assertEqual(self.line("Species"), (2, 2, 1))
        self.assertEqual(self.line("Genera"), (1, 1, 0))     # the genus had one before

    def test_the_counts_are_kept_for_a_few_minutes(self):
        self.assertEqual(self.line("Species")[:2], (1, 1))
        self.beetle(self.duo)
        self.assertEqual(self.client.get(self.address).context["lines"][3]["of"], 1)
        self.assertEqual(self.line("Species")[:2], (1, 2))

    def test_what_ibbi_ai_knows(self):
        fact("T1", "regulated_in")
        fact("T2", "regulated_in")
        with mock.patch.object(review_coverage, "ai_species", return_value={"Alphus unus", "Betus unus"}):
            page = self.open()
        self.assertEqual({row["name"]: row["ai"] for row in page.context["pests"]}, {"Alphus unus": True, "Alphus duo": False})
        self.assertEqual(page.context["lines"][-1]["ai"], 1)
        self.assertIn("Ips typographus", review_coverage.ai_species())     # the list of the AI on the site


class ListsTests(CoverageCase):
    def test_genera_without_a_validated_photo_a_new_tribe_first(self):
        gamma = make_taxon("T5", scientific_name="Gammus unus", subfamily="Alphinae", tribe="Alphini", genus="Gammus", species="unus")
        for _ in range(3):
            self.beetle(gamma)
        self.beetle(self.betus)
        page = self.open()
        self.assertEqual([(row["name"], row["new_tribe"], row["waiting"]) for row in page.context["genera"]],
                         [("Betus", True, 1), ("Gammus", False, 3)])
        self.assertContains(page, "Betini, a tribe without one too")

    def test_how_many_of_those_that_wait_are_ready_for_multi_validate(self):
        fact("T2", "regulated_in")
        for aspect in ("dorsal", "lateral", None):
            self.beetle(self.duo, aspect=aspect)
        self.beetle(self.betus)
        page = self.open()
        self.assertEqual([(row["name"], row["waiting"], row["ready"]) for row in page.context["pests"] + page.context["genera"]],
                         [("Alphus duo", 3, 2), ("Betus", 1, 0)])
        text = " ".join(strip_tags(page.content.decode()).split())
        self.assertEqual(("3 2 ready" in text, "1 none ready" in text), (True, True))

    def test_pests_the_least_validated_first_and_those_without_an_image_last(self):
        for key in ("T1", "T2", "T4"):
            fact(key, "regulated_in", label="Atlantis")
        fact("T2", "regulated_in", label="Avalon")
        fact("T3", "regulated_in")
        self.beetle(self.duo)
        page = self.open()
        self.assertEqual([(row["name"], row["validated"], row["waiting"], row["has_images"]) for row in page.context["pests"]],
                         [("Alphus duo", 0, 1, True), ("Alphus unus", 1, 0, True), ("Betus unus", 0, 0, False)])
        self.assertContains(page, "On a pest list: Atlantis, Avalon")
        self.assertContains(page, "No image with this name yet", count=1)
        self.assertEqual((page.context["lines"][-1]["validated"], page.context["lines"][-1]["of"]), (1, 2))

    def test_a_pest_list_that_an_editor_removed_is_not_named(self):
        fact("T1", "regulated_in", label="Atlantis")
        editor_removes(self.superuser, fact("T1", "regulated_in", label="Avalon"), fact("T2", "regulated_in", label="Avalon"))
        self.assertEqual([(row["name"], row["places"]) for row in self.open().context["pests"]], [("Alphus unus", ["Atlantis"])])

    def test_species_that_were_only_intercepted_have_a_list_of_their_own(self):
        fact("T1", "intercepted_in")
        page = self.open()
        self.assertEqual((page.context["pests"], [row["name"] for row in page.context["stopped"]]), ([], ["Alphus unus"]))
        self.assertContains(page, "No species is on a pest list yet.")

    def test_names_lead_to_the_taxonomy_browser_for_those_who_may_open_it(self):
        fact("T1", "regulated_in")
        self.assertContains(self.open(), f'href="{reverse("taxonomy_browser")}?species=T1"')
        AreaGrant.objects.create(user=self.reader, area=areas.TAXONOMY_BROWSE, allowed=False)
        self.assertNotContains(self.open(), "?species=T1")


class WhereToReviewTests(CoverageCase):
    def setUp(self):
        super().setUp()
        fact("T2", "regulated_in")
        self.ready, self.unready = self.beetle(self.duo, aspect="dorsal"), self.beetle(self.betus)
        review_order.refresh()

    def links(self, *switches):
        self.client.force_login(self.person("-".join(("p", *switches)), areas.COVERAGE, *switches))
        page = self.open()
        return page, page.context["pests"][0]["review"], page.context["genera"][0]["review"]

    def check(self, link, page, **wanted):
        self.assertEqual(urlsplit(link).path, reverse(page))
        self.assertEqual({key: value for key, (value,) in parse_qs(urlsplit(link).query).items()}, wanted)

    def test_multi_validate_when_an_image_is_ready_else_annotate(self):
        page, pest, genus = self.links(areas.BULK_VALIDATE, areas.BOXES)
        self.check(pest, "bulk_validate", genus="Alphus", species="duo", sort="most_useful")
        self.check(genus, "tool_annotate", genus="Betus", ordering="most_useful")
        self.check(page.context["multi_url"], "bulk_validate", sort="most_useful")
        self.check(page.context["annotate_url"], "tool_annotate", ordering="most_useful")

    def test_a_genus_with_an_image_that_is_ready(self):
        self.beetle(self.betus, aspect="dorsal")
        review_order.refresh()
        _, _, genus = self.links(areas.BULK_VALIDATE, areas.BOXES)
        self.check(genus, "bulk_validate", genus="Betus", sort="most_useful")

    def test_an_image_that_got_another_name_today_is_not_behind_the_link(self):
        self.beetle(self.duo)     # not ready
        Beetles.objects.filter(pk=self.ready.pk).update(taxon=self.unus)
        _, pest, _ = self.links(areas.BULK_VALIDATE, areas.BOXES)
        self.check(pest, "tool_annotate", genus="Alphus", species="duo", ordering="most_useful")

    def test_only_pages_the_person_may_open(self):
        page, pest, genus = self.links(areas.BULK_VALIDATE)
        self.check(pest, "bulk_validate", genus="Alphus", species="duo", sort="most_useful")
        self.assertEqual((genus, page.context["annotate_url"]), ("", ""))
        page, pest, genus = self.links(areas.BOXES)
        self.check(pest, "tool_annotate", genus="Alphus", species="duo", ordering="most_useful")
        self.check(genus, "tool_annotate", genus="Betus", ordering="most_useful")
        page, pest, genus = self.links()
        self.assertEqual((pest, genus, page.context["multi_url"], page.context["annotate_url"]), ("", "", "", ""))
        self.assertNotContains(page, ">Review</a>")

    def test_the_links_find_those_images(self):
        self.client.force_login(self.superuser)
        page = self.open()
        found = self.client.get(page.context["pests"][0]["review"] + "&partial=1", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual([image.pk for image in found.context["page"].object_list], [self.ready.image_asset_id])

    def test_what_waits_and_since_when(self):
        def now():
            counts = self.open().context["counts"]
            return counts["to_validate"], counts["to_finish"]
        self.assertEqual(now(), (1, 1))
        page = self.open()
        self.assertEqual(page.context["order_of"], ReviewOrder.objects.first().worked_out_at)
        self.assertIn("1 is ready for Multi-validate, 1 still needs a box, a name or an aspect in Annotate.", strip_tags(page.content.decode()))
        self.beetle(aspect="dorsal")               # without a name it has no place in the order, but it waits too
        make_image()                               # no box yet
        make_image(is_deleted=True)
        self.assertEqual(now(), (1, 3))
        self.ready.image_asset.validate(self.superuser)
        self.assertEqual(now(), (0, 3))

    def test_before_the_first_night(self):
        ReviewOrder.objects.all().delete()
        self.assertContains(self.open(), "The order is not there yet.")


class PestsPeopleAddTests(CoverageCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.superuser)

    def send(self, **data):
        """What the page says after it: about the pests in their own section, which is open then."""
        pests = data["do"] in ("add", "remove")
        response = self.client.post(self.address, data, follow=True)
        self.assertRedirects(response, self.address + ("?open=pests#pests" if pests else ""))
        self.assertEqual(bool(re.search(r'<details id="pests"[^>]* open>', response.content.decode())), pests)
        above, inside = ([str(message) for message in response.context.get(where) or []] for where in ("messages", "said"))
        self.assertEqual(above if pests else inside, [])
        return inside if pests else above

    def test_names_one_per_line_old_names_too(self):
        Synonym.objects.create(taxon=self.betus, name_id="S9", described_scientific_name="Oldus unus")
        fact("T1", "regulated_in")
        said = self.send(do="add", names="  alphus   DUO \n\nOldus unus\nAlphus unus\nAlphus\nNo such beetle\nAlphus sp. undetermined\nAlphus duo")
        self.assertEqual({(p.name, p.species_id, p.added_by) for p in ReviewPest.objects.all()},
                         {("Alphus duo", "T2", self.superuser), ("Betus unus", "T4", self.superuser)})
        self.assertEqual(said, ["Already a pest here: Alphus unus, Alphus duo.",
                                "Not a species in our list, so not added: Alphus, No such beetle, Alphus sp. undetermined.",
                                "Added: Alphus duo, Betus unus. The order follows in a few minutes."])
        self.later.assert_called_once_with()
        self.assertContains(self.open(), "Added by super")

    def test_nothing_to_add(self):
        for names in ("", "\n \n"):
            self.assertEqual(self.send(do="add", names=names), ["No name was given."])
        self.assertEqual(self.send(do="add", names="No such beetle"), ["Not a species in our list, so not added: No such beetle."])
        self.assertFalse(ReviewPest.objects.exists())
        self.later.assert_not_called()

    def test_an_intercepted_species_can_become_a_pest(self):
        fact("T2", "intercepted_in")
        self.send(do="add", names="Alphus duo")
        page = self.open()
        self.assertEqual(([row["name"] for row in page.context["pests"]], page.context["stopped"]), (["Alphus duo"], []))

    def test_take_one_back(self):
        ReviewPest.objects.create(species_id="T2", name="Alphus duo", added_by=self.superuser)
        self.assertContains(self.open(), "Remove Alphus duo from the pests")
        self.assertEqual(self.send(do="remove", species_id="T2"), ["Removed. The order follows in a few minutes."])
        self.assertFalse(ReviewPest.objects.exists())
        self.later.assert_called_once_with()
        self.assertEqual(self.send(do="remove", species_id="T2"), [])
        self.later.assert_called_once_with()

    def test_work_it_out_now(self):
        self.send(do="refresh")
        self.later.assert_called_once_with()
        self.assertEqual(self.send(do="something else"), [])
        self.later.assert_called_once_with()

    def test_the_task_does_it(self):
        from beetlesgallery.beetles_app.tasks import refresh_review_order_task
        self.beetle(self.duo)
        refresh_review_order_task()
        self.assertEqual(ReviewOrder.objects.count(), 1)

    def test_a_new_species_list_does_not_lose_them(self):
        ReviewPest.objects.create(species_id="T2", name="Alphus duo", added_by=self.superuser)
        self.duo.delete()
        self.assertEqual(ReviewPest.objects.count(), 1)
        self.assertEqual(self.open().context["pests"], [])     # until the list has the species again
