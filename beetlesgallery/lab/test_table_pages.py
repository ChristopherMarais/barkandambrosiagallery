"""The pages for many samples at once (table_views.py, load_views.py): who may open them, and the way from a table to samples and back."""
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.areas import (
    SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_PRIVATE)
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, locking, tables
from .models import Load, Sample, Update, Vial
from .tasks import bring_in_task, check_load_task
from .testing import lab_file, make_sample, make_species, person

State = Load.State


class TablePageCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.by = person("bulk", SAMPLES_BULK)
        self.client.force_login(self.by)

    def upload(self, text, name="samples.csv", **more):
        """Upload a file, and let the worker check it. The answer is what the page gets."""
        data = text.encode() if isinstance(text, str) else text
        with mock.patch.object(check_load_task, "delay", check_load_task), self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("samples_load_file"), {"file": SimpleUploadedFile(name, data), **more})

    def page_of(self, answer):
        self.assertEqual(answer.status_code, 200, answer.content)
        return self.client.get(answer.json()["url"])

    def press(self, what, load=None, **more):
        """Press a button of the page of this table, or the last one, and let the worker do it. The page after that."""
        load = load or Load.objects.first()
        with mock.patch.object(bring_in_task, "delay", bring_in_task), self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(load.page, {"do": what, **more}), load.page, fetch_redirect_response=False)
        return self.client.get(load.page)


class WhoMayTests(TablePageCase):
    def test_who_may_open_the_pages(self):
        make_sample(12, country="Norway")
        self.upload(f"catalogNumber,country\n{Sample.objects.get().pk},Freedonia")
        load = Load.objects.get()
        pages = [load.page, reverse("samples_edits_state", args=[load.pk]), reverse("samples_edit_all") + "?country=Norway"]
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.get(page))
        others = (self.user, self.staff, person("editor", SAMPLES_EDIT), person("loader", SAMPLES_LOAD), person("down", SAMPLES_DOWNLOAD))
        for user in others:
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 403, (user, page))
            self.assertEqual(self.client.post(pages[0], {"do": "save"}).status_code, 403)
            self.assertEqual(self.client.post(pages[2], {"field": "country", "value": "x"}).status_code, 403)
        load.refresh_from_db()
        self.assertEqual((load.state, Load.objects.count()), (State.CHECKED, 1))
        for user in (self.by, self.superuser):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 200, (user, page))

    def test_what_comes_with_it(self):
        for area in (SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_EDIT, SAMPLES_DOWNLOAD):
            self.assertTrue(areas.has_area(self.by, area), area)
        self.assertFalse(areas.has_area(self.by, SAMPLES_LOAD))
        for user in (person("editor", SAMPLES_EDIT), person("loader", SAMPLES_LOAD)):
            self.assertFalse(areas.has_area(user, SAMPLES_BULK), user)
        AreaGrant.objects.create(user=self.by, area=SAMPLES_EDIT, allowed=False)   # who may not edit one may not edit many
        areas.clear_person_cache(self.by)
        self.assertFalse(areas.has_area(self.by, SAMPLES_BULK))

    def test_each_file_goes_where_it_belongs_whichever_box_it_came_from(self):
        make_sample(12)
        copy, table = lab_file({"resources": [{"uffeID": 1}]}), f"catalogNumber,country\n{Sample.objects.get().pk},Norway"
        answer = self.upload(copy, "lab.sqlite")
        self.assertEqual((answer.status_code, answer.json()["error"]),
                         (400, "This is a copy of the lab's database. To load it, ask an administrator for “Load samples”."))
        self.client.force_login(person("loader", SAMPLES_LOAD))
        answer = self.upload(table)
        self.assertEqual((answer.status_code, answer.json()["error"]),
                         (400, "This is a table. To edit samples with it, ask an administrator for “Edit many samples”."))
        self.assertFalse(Load.objects.exists())
        self.client.force_login(person("both", SAMPLES_LOAD, SAMPLES_BULK))
        self.assertEqual(self.upload(copy, "lab.sqlite").json()["url"], reverse("samples_load", args=[Load.objects.first().pk]))
        self.assertEqual(self.upload(table).json()["url"], reverse("samples_edits", args=[Load.objects.first().pk]))

    def test_the_page_of_one_kind_is_no_way_to_the_other(self):
        """Who may do one of the two cannot do the other by its address."""
        table, copy = (Load.objects.create(kind=kind, file_name="x", state=State.CHECKED, by=self.superuser) for kind in (Load.Kind.TABLE, Load.Kind.COPY))
        for user, right, wrong in ((self.by, "samples_edits", copy), (person("loader", SAMPLES_LOAD), "samples_load", table)):
            self.client.force_login(user)
            for name in (right, f"{right}_state"):
                self.assertEqual(self.client.get(reverse(name, args=[wrong.pk])).status_code, 404, (user, name))
            for what in ("save", "load", "discard"):
                self.assertEqual(self.client.post(reverse(right, args=[wrong.pk]), {"do": what}).status_code, 404, (user, what))
        self.assertEqual({*Load.objects.values_list("state", flat=True)}, {State.CHECKED})

    def test_the_data_page_shows_what_somebody_may_do(self):
        def shown():
            page = self.client.get(reverse("samples_data"))
            return [word for word in ("open-add-many", "open-edit-many", "open-load-samples", "open-darwin-core", "open-old-site", "open-switch-day",
                                      "add-many-modal", "edit-many-modal", "load-samples-modal", "old-site-modal") if f'data-testid="{word}"' in page.content.decode()]
        self.assertEqual(shown(), ["open-edit-many", "edit-many-modal"])
        self.client.force_login(person("loader", SAMPLES_LOAD))
        self.assertEqual(shown(), ["open-load-samples", "open-darwin-core", "open-old-site", "load-samples-modal", "old-site-modal"])
        self.client.force_login(self.superuser)
        self.assertEqual(len(shown()), 8)
        editing.start(self.superuser)   # from then on new samples are entered here
        self.assertEqual(len(shown()), 10)
        self.client.force_login(self.by)
        self.assertEqual(shown(), ["open-add-many", "open-edit-many", "add-many-modal", "edit-many-modal"])

    def test_each_kind_of_file_is_only_in_the_list_of_who_may_open_it(self):
        Load.objects.create(kind=Load.Kind.TABLE, file_name="edits.xlsx", state=State.LOADED, by=self.superuser)
        Load.objects.create(kind=Load.Kind.COPY, file_name="lab.sqlite", state=State.CHECKED, by=self.superuser)
        page = self.client.get(reverse("samples_data"))
        self.assertContains(page, "edits.xlsx")
        self.assertContains(page, ">Saved<")
        self.assertNotContains(page, "lab.sqlite")
        self.client.force_login(person("loader", SAMPLES_LOAD))
        page = self.client.get(reverse("samples_data"))
        self.assertNotContains(page, "edits.xlsx")
        self.assertContains(page, "lab.sqlite", count=2)   # it waits, so it is at the top too

    def test_only_ones_own_table_is_at_the_top(self):
        for name, by in (("mine.xlsx", self.by), ("theirs.xlsx", self.superuser)):
            Load.objects.create(kind=Load.Kind.TABLE, file_name=name, state=State.CHECKED, by=by)
        page = self.client.get(reverse("samples_data"))
        self.assertContains(page, 'data-testid="open-load"', count=1)
        self.assertContains(page, "<strong>mine.xlsx</strong>: waiting for you.")


class FromTableToSamplesTests(TablePageCase):
    def test_the_whole_way_and_back(self):
        sample = make_sample(12, country="Norwya", public=False)
        make_sample(12)
        page = self.page_of(self.upload(f"catalogNumber,country,public,Shelf\n{sample.pk},Norway,yes,3"))
        for text in ("<strong>samples.csv</strong> is not saved yet.", "<strong class=\"text-gray-900\">2 samples</strong>: 1 vial with all beetles in it.",
                     "2 samples become public, for everybody with “Browse samples”.", "No such column here: “Shelf”", 'data-testid="no-moment"',
                     'data-testid="save"', f'<a href="{reverse("samples_vial", args=[12])}"'):
            self.assertContains(page, text)
        self.assertNotContains(page, 'data-testid="others"')
        self.assertNotContains(page, "data-ask=")
        self.assertEqual(Vial.objects.get().event.country, "Norwya")

        page = self.press("save")
        self.assertContains(page, "<strong>samples.csv</strong>, saved by bulk on ")
        self.assertContains(page, "2 samples became public, for everybody with “Browse samples”.")
        self.assertContains(page, 'data-testid="undo"')
        self.assertNotContains(page, 'data-testid="save"')
        vial = Vial.objects.get()
        self.assertEqual((vial.event.country, vial.is_public), ("Norway", True))

        page = self.press("undo")
        self.assertContains(page, "<strong>samples.csv</strong> was undone by bulk on ")
        self.assertContains(page, "1 vial and 0 beetles are as they were before.")
        self.assertNotContains(page, 'data-testid="undo"')
        vial = Vial.objects.get()
        self.assertEqual((vial.event.country, vial.public_from), ("Norwya", None))

    def test_what_is_wrong(self):
        sample = make_sample(12)
        page = self.page_of(self.upload(f"catalogNumber,Collected on\n{sample.pk},<i>x\n999,14 Jun 2017"))
        for text in ("Nothing is saved</h1>", "Please correct the table, and upload it again.", 'data-testid="errors"', "“&lt;i&gt;x”", "row 2",
                     "There is no record with this number.", "#edit"):
            self.assertContains(page, text)
        for button in ("save", "discard", "undo"):
            self.assertNotContains(page, f'value="{button}"')
        page = self.page_of(self.upload("Name,Age\nx,12"))
        self.assertContains(page, "There is no column with record numbers.")
        for nothing in ("", "  \n"):
            answer = self.upload(nothing)
            self.assertEqual((answer.status_code, answer.json()["error"]), (400, "The file is empty."))
        self.assertEqual(self.client.post(reverse("samples_load_file")).json()["error"], "Choose a file first.")

    def test_the_question_about_other_vials_has_to_be_answered(self):
        first, second = make_sample(12, locality="Old Mil"), make_sample(13)
        Vial.objects.filter(pk=second.vial_id).update(event=first.vial.event)
        page = self.page_of(self.upload(f"catalogNumber,locality\n{first.pk},Old Mill"))
        self.assertContains(page, "1 more vial is from the same collecting event</strong>: ")
        self.assertContains(page, 'name="others" value="all" form="edits-form" required')
        page = self.press("save")
        self.assertContains(page, "Nothing is saved yet. Say first which vials this is for.")
        self.assertEqual(Load.objects.get().state, State.CHECKED)
        page = self.press("save", others="these")
        self.assertContains(page, "1 more vial from the same collecting event, not updated: ")
        self.assertEqual({vial.number: vial.event.locality for vial in Vial.objects.select_related("event")}, {12: "Old Mill", 13: "Old Mil"})

    def test_nothing_new(self):
        sample = make_sample(12, country="Norway")
        page = self.page_of(self.upload(f"catalogNumber,country\n{sample.pk},Norway"))
        self.assertContains(page, "<strong>samples.csv</strong> says nothing new.")
        self.assertNotContains(page, 'data-testid="save"')
        self.assertContains(self.press("discard"), "was discarded on")

    def test_what_stays_and_what_is_worth_a_look(self):
        for number in range(1, 5):
            make_sample(number, country="Norway", locality="Old Mill")
        sample, moment = make_sample(12, country="Sweden", locality="Pond"), timezone.localtime()
        editing.save_vial(sample.vial_id, {"country": ("Sweden", "Finland")}, self.superuser)
        page = self.page_of(self.upload(f"catalogNumber,country,locality,sex,downloadedOn\n{sample.pk},Iceland,Old Mil,,{moment:%Y-%m-%d %H:%M:%S}\n"
                                        f"{Sample.objects.first().pk},,,,"))
        self.assertContains(page, 'data-testid="stays"')
        self.assertContains(page, f"Here it says “Finland”: updated by {self.superuser.username}, ")
        self.assertContains(page, 'data-testid="look-at"')
        self.assertContains(page, "Others wrote it another way. Did you mean “Old Mill”?")
        self.assertNotContains(page, 'data-testid="no-moment"')
        self.assertContains(page, "2 empty cells. To empty a field, write CLEAR.")

    def test_a_busy_table_asks_for_its_state(self):
        load = Load.objects.create(kind=Load.Kind.TABLE, file_name="x.xlsx", state=State.CHECKING, by=self.by)
        page = self.client.get(load.page)
        self.assertContains(page, f'data-ask="{reverse("samples_edits_state", args=[load.pk])}"')
        self.assertContains(page, 'value="discard"')
        self.assertEqual(self.client.get(reverse("samples_edits_state", args=[load.pk])).json(), {"state": "checking", "takes_long": False})
        Load.objects.update(state=State.LOADING)
        page = self.client.get(load.page)
        self.assertContains(page, "Saving</h1>")
        self.assertNotContains(page, 'value="discard"')   # it is being saved
        Load.objects.update(state_since=timezone.now() - Load.LONG * 2)
        self.assertContains(self.client.get(load.page), 'value="discard"')

    def test_undo_while_a_copy_is_loaded(self):
        sample = make_sample(12, country="Norwya")
        self.upload(f"catalogNumber,country\n{sample.pk},Norway")
        self.press("save")
        with mock.patch.object(locking, "for_a_load", side_effect=locking.Busy):
            self.assertContains(self.press("undo"), locking.BUSY)
        self.assertEqual((Load.objects.get().state, Vial.objects.get().event.country), (State.LOADED, "Norway"))

    def test_two_people_press_undo(self):
        sample = make_sample(12, country="Norwya")
        self.upload(f"catalogNumber,country\n{sample.pk},Norway")
        self.press("save")
        self.press("undo")
        self.client.force_login(self.superuser)
        self.assertContains(self.press("undo"), "was undone by bulk on ")
        self.assertEqual(Update.objects.count(), 2)

    def test_on_staging_and_after_the_switch_day(self):
        """Copies of the lab's database are not loaded there, but a table is about the samples that are here."""
        sample = make_sample(12, country="Norwya")
        editing.start(self.superuser)
        with override_settings(STAGING=True):
            self.upload(f"catalogNumber,country\n{sample.pk},Norway")
            self.assertContains(self.press("save"), "saved by bulk")
        self.assertEqual(Vial.objects.get().event.country, "Norway")


class ForAllTests(TablePageCase):
    def setUp(self):
        super().setUp()
        make_species("Fictus minor", scientific_name_authority="Doe, 1900")
        for number, country in ((1, "Norwya"), (2, "Norwya"), (3, "Sweden")):
            make_sample(number, country=country, species="Fictus minor", preparations="ethanol")

    def send(self, address="?country=Norwya", **said):
        with mock.patch.object(check_load_task, "delay", check_load_task), self.captureOnCommitCallbacks(execute=True):
            answer = self.client.post(reverse("samples_edit_all") + address, said)
        return self.client.get(answer.url) if answer.status_code == 302 else answer

    def test_one_value_for_all_that_a_search_finds(self):
        page = self.client.get(reverse("samples_edit_all") + "?country=Norwya&sort=oldest&page=2")
        self.assertContains(page, "Edit 2 samples</h1>")
        self.assertContains(page, f'href="{reverse("samples")}?country=Norwya&amp;sort=oldest&amp;page=2"')
        page = self.send("?country=Norwya&page=2", field="country", value="Norway")
        load = Load.objects.get()
        self.assertEqual(page.request["PATH_INFO"], load.page)
        self.assertContains(page, "<strong>Country: Norway</strong> is not saved yet.")
        self.assertEqual(load.report["for_all"], {"column": "country", "text": "Norway", "asked": "country=Norwya"})
        self.assertNotContains(page, 'data-testid="no-moment"')   # there was no table
        self.press("save")
        self.assertEqual([*Vial.objects.order_by("number").values_list("event__country", flat=True)], ["Norway", "Norway", "Sweden"])
        self.assertEqual(Update.objects.first().why, "Edit all, for 2 samples")

    def test_empty_it(self):
        page = self.send(field="preparations", value="", empty="on")
        self.assertContains(page, "<strong>Kept in: empty</strong> is not saved yet.")
        self.press("save")
        self.assertEqual([*Vial.objects.order_by("number").values_list("preparations", flat=True)], ["", "", "ethanol"])

    def test_it_says_what_is_missing(self):
        self.assertContains(self.send(field="country", value=" "), "Write the new value, or choose “Empty it”.")
        self.assertContains(self.send(field="", value="x"), "This field is required.")
        self.assertContains(self.send(field="gone_since", value="x"), "Select a valid choice.")
        self.assertFalse(Load.objects.exists())

    def test_a_value_that_cannot_be_read_can_be_written_again(self):
        page = self.send(field="eventDate", value="30 Feb 2017")
        self.assertContains(page, "Please write it another way.")
        self.assertContains(page, "There is no such day.")
        address = f"{reverse('samples_edit_all')}?country=Norwya&field=eventDate&value=30+Feb+2017"
        self.assertContains(page, address.replace("&", "&amp;"))
        page = self.client.get(address)
        self.assertContains(page, 'value="30 Feb 2017"')
        self.assertContains(page, '<option value="eventDate" selected>')
        self.assertContains(page, "Edit 2 samples</h1>")

    def test_not_for_all_samples_that_there_are(self):
        for address in ("", "?q=", "?sort=oldest"):
            self.assertRedirects(self.client.get(reverse("samples_edit_all") + address), f"{reverse('samples')}?{address[1:]}")
            self.assertEqual(self.send(address, field="country", value="x").request["PATH_INFO"], reverse("samples"))
        self.assertRedirects(self.client.get(reverse("samples_edit_all") + "?from=notaday"), f"{reverse('samples')}?from=notaday")
        self.assertFalse(Load.objects.exists())

    def test_the_button_in_the_list(self):
        def is_there(address=""):
            return 'data-testid="edit-all"' in self.client.get(reverse("samples") + address).content.decode()
        self.assertEqual([is_there(), is_there("?country=Norwya"), is_there("?country=Norwya&removed=1")], [False, True, False])
        self.client.force_login(person("editor", SAMPLES_EDIT))
        self.assertFalse(is_there("?country=Norwya"))

    def test_every_field_that_is_offered_can_be_edited(self):
        """And what the forms call it, the table knows."""
        from .table_views import ForAllForm
        offered = {name for _, some in ForAllForm().fields["field"].choices[1:] for name, _ in some}
        self.assertEqual(offered - tables.COLUMNS.keys(), {"coordinates"})
        self.assertEqual(tables.COLUMNS.keys() - offered - tables.ONLY_TO_READ - tables.NO_EDIT, {"nameAsGiven", "decimalLatitude", "decimalLongitude", "vialNumber"})
        for name in offered:
            self.assertIn(name, tables.LABELS)
