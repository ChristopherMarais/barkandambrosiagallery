"""Samples, Data: who may load samples, and the way from choosing a file to loading it (load_views.py)."""
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.lab import editing, loading
from beetlesgallery.lab.models import Load, Sample
from beetlesgallery.lab.tasks import bring_in_task, check_load_task
from beetlesgallery.lab.test_names import ours
from beetlesgallery.lab.testing import lab_file, person

State = Load.State


class LoadPageCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.loader = person("loader", SAMPLES_LOAD)
        self.client.force_login(self.loader)

    def upload(self, data=None, name="lab.sqlite"):
        data = lab_file({"resources": [{"uffeID": 1}]}) if data is None else data
        with mock.patch.object(check_load_task, "delay") as self.queued, self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("samples_load_file"), {"file": SimpleUploadedFile(name, data)})

    def do(self, load, what):
        with mock.patch.object(bring_in_task, "delay") as self.queued, self.captureOnCommitCallbacks(execute=True):
            answer = self.client.post(reverse("samples_load", args=[load.pk]), {"do": what})
        self.assertRedirects(answer, reverse("samples_load", args=[load.pk]))
        load.refresh_from_db()
        return load.state


class AccessTests(LoadPageCase):
    def test_who_may_open_it(self):
        load = Load.objects.create(file_name="lab.sqlite", state=State.CHECKED)
        pages = [reverse("samples_data"), reverse("samples_load", args=[load.pk]), reverse("samples_load_state", args=[load.pk])]
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.get(page))
        for user in (self.user, self.staff, person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE)):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 403, (user, page))
            self.assertEqual(self.client.post(pages[1], {"do": "load"}).status_code, 403)
            self.assertEqual(self.upload().status_code, 403)
        load.refresh_from_db()
        self.assertEqual((load.state, Load.objects.count()), (State.CHECKED, 1))
        for user in (self.loader, self.superuser):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 200, (user, page))

    def test_it_comes_with_reading_all_samples(self):
        """Whoever loads the file has all of it in their hands anyway."""
        self.assertTrue(areas.has_area(self.loader, SAMPLES_BROWSE))
        self.assertTrue(areas.has_area(self.loader, SAMPLES_PRIVATE))
        self.assertFalse(areas.has_area(person("lab", SAMPLES_PRIVATE), SAMPLES_LOAD))

    def test_only_a_superuser_can_give_it(self):
        self.assertEqual(areas.BY_KEY[SAMPLES_LOAD].levels, (areas.TICKED,))
        self.assertNotIn(SAMPLES_LOAD, areas.requestable())
        self.assertNotIn(SAMPLES_LOAD, areas.CURATOR_AREAS)

    def test_a_load_that_is_not_there(self):
        for name in ("samples_load", "samples_load_state"):
            self.assertEqual(self.client.get(reverse(name, args=[999999])).status_code, 404)


class FromFileToSamplesTests(LoadPageCase):
    def test_the_whole_way(self):
        answer = self.upload()
        load = Load.objects.get()
        self.assertEqual(answer.json(), {"success": True, "url": reverse("samples_load", args=[load.pk])})
        self.queued.assert_called_once_with(load.pk)
        self.assertContains(self.client.get(answer.json()["url"]), "data-ask=")   # the page keeps asking

        check_load_task(load.pk)
        page = self.client.get(answer.json()["url"])
        self.assertContains(page, "Nothing is loaded yet.")
        self.assertNotContains(page, "data-ask=")
        self.assertEqual(Sample.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("samples_load_state", args=[load.pk])).json(), {"state": "checked", "takes_long": False})
        self.assertContains(self.client.get(reverse("samples_data")), 'data-testid="open-load"')

        self.client.force_login(self.superuser)   # somebody else may say yes
        self.assertEqual(self.do(load, "load"), State.LOADING)
        self.queued.assert_called_once_with(load.pk)
        bring_in_task(load.pk)
        page = self.client.get(answer.json()["url"])
        self.assertContains(page, f"loaded by {self.superuser}")
        self.assertEqual(Sample.objects.count(), 1)
        self.assertNotContains(self.client.get(reverse("samples_data")), 'data-testid="open-load"')

    def test_what_somebody_should_look_at_is_on_the_page(self):
        rows = [{"uffeID": 1, "uffeVialID": 7, "county": "<b>Here"}, {"uffeID": 2, "uffeVialID": 7, "county": "There"},
                {"uffeID": 3, "eventDate": "2017-13-01", "substrate": "bark"}]
        self.upload(lab_file({"resources": rows}))
        load = Load.objects.get()
        check_load_task(load.pk)
        page = self.client.get(reverse("samples_load", args=[load.pk]))
        for text in ("3 samples in 2 vials, pins and slides, from 2 collecting events", "Vial 7: county",
                     "Record 3, collected on: 2017-13-01 is not a date, so it is left out", "Substrate: 1 record<"):
            self.assertContains(page, text)
        self.assertNotContains(page, "<b>Here")

        self.upload(lab_file({"resources": rows[:1]}))
        check_load_task(Load.objects.first().pk)
        self.assertNotContains(self.client.get(reverse("samples_load", args=[Load.objects.first().pk])), 'data-testid="load-look"')

    def test_how_many_names_somebody_has_to_decide_about(self):
        ours("Fictus minor")
        taxa = [{"taxonID": 1, "scientificName": "Fictus minor"}, {"taxonID": 2, "scientificName": "Fictus minorr"}]
        self.upload(lab_file({"resources": [{"uffeID": 1, "taxonID": 1}, {"uffeID": 2, "taxonID": 2}, {"uffeID": 3, "taxonID": 2}], "taxa": taxa}))
        load, says = Load.objects.get(), "1 of them has an entry in our species list. For 1 name of the lab, with 2 samples, a person decides which entry it is."
        check_load_task(load.pk)
        self.assertContains(self.client.get(reverse("samples_load", args=[load.pk])), says)
        self.do(load, "load")
        bring_in_task(load.pk)
        page = self.client.get(reverse("samples_load", args=[load.pk]))
        self.assertContains(page, says)
        self.assertNotContains(page, 'data-testid="to-names"')   # that takes "Edit samples"
        self.client.force_login(self.superuser)
        self.assertContains(self.client.get(reverse("samples_load", args=[load.pk])), 'data-testid="to-names"')

    def test_an_email_address_as_a_user_name_is_not_shown_in_full(self):
        self.client.force_login(person("ann@example.org", SAMPLES_LOAD))
        self.upload()
        load = Load.objects.get()
        check_load_task(load.pk)
        self.do(load, "load")
        bring_in_task(load.pk)
        for page in (reverse("samples_data"), reverse("samples_load", args=[load.pk])):
            found = self.client.get(page).content.decode().partition("<main")[2]
            self.assertIn("ann", found)
            self.assertNotIn("ann@example.org", found)

    def test_a_file_with_nothing_new_says_so(self):
        for _ in range(2):
            self.upload()
            load = Load.objects.first()
            check_load_task(load.pk)
            page = self.client.get(reverse("samples_load", args=[load.pk]))
            if Sample.objects.exists():
                self.assertContains(page, "Nothing in it is new, so there is no need to load it.")
            else:
                self.assertContains(page, "Nothing is loaded yet.")
                self.do(load, "load")
                bring_in_task(load.pk)

    def test_a_second_click_does_nothing(self):
        load = Load.objects.create(file_name="lab.sqlite", state=State.CHECKED)
        self.assertEqual(self.do(load, "load"), State.LOADING)
        self.do(load, "load")
        self.queued.assert_not_called()

    def test_discard(self):
        load = Load.objects.create(file_name="lab.sqlite", state=State.CHECKED, content=b"something")
        self.assertEqual(self.do(load, "discard"), State.DISCARDED)
        self.assertEqual(bytes(load.content), b"")
        self.assertEqual(self.do(load, "load"), State.DISCARDED)   # no way back
        self.queued.assert_not_called()

    def test_what_is_loaded_cannot_be_discarded(self):
        load = Load.objects.create(file_name="lab.sqlite", state=State.LOADED)
        self.assertEqual(self.do(load, "discard"), State.LOADED)

    def test_no_file_or_one_that_is_too_big(self):
        self.assertEqual(self.client.post(reverse("samples_load_file")).json()["error"], "Choose a file first.")
        with override_settings(MAX_UPLOAD_SIZE_SAMPLES=1024 * 1024):
            for size, kept in ((1024 * 1024 + 1, True), (3 * 1024 * 1024, False)):   # much too big: not kept while it comes in
                answer = self.upload(b"x" * size)
                self.assertEqual((answer.status_code, answer.json()["error"]), (400, "The file must be under 1 MB."))
                self.assertEqual("file" in answer.wsgi_request.FILES, kept)
        self.assertFalse(Load.objects.exists())

    def test_the_file_is_never_on_the_disk(self):
        """It has the lab's passwords in it, and the folder for uploads goes into the backups."""
        there = []
        with tempfile.TemporaryDirectory() as folder, override_settings(FILE_UPLOAD_MAX_MEMORY_SIZE=10, FILE_UPLOAD_TEMP_DIR=folder):
            def take(data):
                there.append((len(data), [path.name for path in Path(folder).iterdir()]))
                raise loading.Unusable("stop here")

            with mock.patch.object(loading, "take", take):
                self.upload(b"x" * 1000)
        self.assertEqual(there, [(1000, [])])

    def test_another_website_cannot_send_a_file(self):
        """The usual check on that comes later here, after it is said where the file goes. It has to be there all the same."""
        browser = Client(enforce_csrf_checks=True, headers={"x-requested-with": "XMLHttpRequest"})
        browser.force_login(self.loader)

        def send(**headers):
            file = SimpleUploadedFile("lab.sqlite", lab_file({"resources": [{"uffeID": 1}]}))
            with mock.patch.object(check_load_task, "delay"):
                return browser.post(reverse("samples_load_file"), {"file": file}, headers=headers).status_code

        self.assertEqual((send(), Load.objects.count()), (403, 0))
        page = browser.get(reverse("samples_data"))
        self.assertEqual((send(**{"x-csrftoken": str(page.context["csrf_token"])}), Load.objects.count()), (200, 1))

    def test_a_wrong_file_says_what_is_wrong(self):
        page = self.client.get(self.upload(b"no database", name="<b>notes.txt").json()["url"])
        self.assertContains(page, "This is not an SQLite database.")
        self.assertContains(page, "&lt;b&gt;notes")
        self.assertNotContains(page, "<b>notes")

    def test_staging_takes_no_samples(self):
        with override_settings(STAGING=True):
            self.assertEqual(self.upload().status_code, 403)
            page = self.client.get(reverse("samples_data"))
        self.assertContains(page, 'data-testid="not-on-staging"')
        self.assertNotContains(page, 'id="samples-file"')

    def test_not_after_the_switch_day(self):
        """From then on samples are entered here, and a copy of the lab's database would undo that."""
        editing.start()
        answer = self.upload()
        self.assertEqual((answer.status_code, answer.json()["error"]), (400, loading.ENDED))
        self.assertFalse(Load.objects.exists())
        page = self.client.get(reverse("samples_data"))
        self.assertContains(page, "copies of the lab's database are not loaded any more")
        self.assertNotContains(page, 'id="samples-file"')

    def test_one_that_takes_long_can_be_discarded(self):
        load = Load.objects.create(file_name="lab.sqlite", state=State.LOADING)
        page = reverse("samples_load", args=[load.pk])
        self.assertNotContains(self.client.get(page), 'value="discard"')
        self.assertNotContains(self.client.get(page), " data-takes-long")
        Load.objects.update(state_since=timezone.now() - timedelta(minutes=16))
        # A page that is open hears of it, and opens itself again: once, because then it says so itself
        self.assertEqual(self.client.get(reverse("samples_load_state", args=[load.pk])).json(), {"state": "loading", "takes_long": True})
        self.assertContains(self.client.get(page), " data-takes-long")
        self.assertContains(self.client.get(page), 'value="discard"')
        self.assertEqual(self.do(load, "discard"), State.DISCARDED)
