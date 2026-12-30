"""That Samples stays quick: a photo of many beetles is read once, and to save something nobody waits for what only a page shows."""
from contextlib import contextmanager
from unittest import mock

from django.db import transaction
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle

from . import editing, elsewhere, links
from .test_add_pages import ADD, ALL_OF_IT
from .test_edit_pages import BEETLE, IDENTIFY, EditPageCase
from .testing import make_sample, make_species


class ManyBeetlesOnAPhotoTests(PageBehaviourCase):
    """Each beetle on a photo has a record of its own, with the same specimen ID. A vial can have thousands of them."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.superuser)
        self.minor = make_species("Fictus minor")
        make_sample(vial=12, species="Alius unus")

    def specimen_ids_read(self, do):
        with mock.patch.object(links, "read", wraps=links.read) as read:
            do()
        return read.call_count

    def test_they_are_read_once(self):
        def page(name, **asked):
            return lambda: self.assertContains(self.client.get(reverse(name), asked), "Vial 12" if name == "samples_compare" else "/samples/vial/12/")

        photo = make_beetle(taxon=self.minor, depicts_specimen="Vial_12").image_asset
        places = {"the list": page("samples"), "the filter": page("samples", images="yes"), "Compare": page("samples_compare"),
                  "is this number on images?": lambda: self.assertEqual(links.on_images([12, 13]), {12})}
        for_one = {name: self.specimen_ids_read(do) for name, do in places.items()}
        for _ in range(4):
            make_beetle(image=photo, taxon=self.minor, depicts_specimen="Vial_12")
        for name, do in places.items():
            with self.subTest(name):
                self.assertGreater(for_one[name], 0)
                self.assertEqual(self.specimen_ids_read(do), for_one[name])

    def test_only_the_repeats_are_left_out(self):
        """Not another species on the same photo, and not another photo of the same vial."""
        photo = make_beetle(taxon=self.minor, depicts_specimen="Vial_12").image_asset
        make_beetle(image=photo, taxon=make_species("Tertius novus"), depicts_specimen="Vial_12")
        [line] = self.client.get(reverse("samples_compare")).context["lines"]
        self.assertEqual(([said.taxon.scientific_name for said in line["here"]], line["images"]), (["Fictus minor", "Tertius novus"], 1))
        make_beetle(taxon=self.minor, depicts_specimen="Vial_12")
        for page in ("samples_compare", "samples"):
            [line] = self.client.get(reverse(page)).context["lines"]
            self.assertEqual(line["images"], 2, page)


class SavingTests(EditPageCase):
    """What stands beside the species counts images, and that takes longer than all the rest together."""

    def setUp(self):
        super().setUp()
        self.sample = make_sample(vial=1, species="Fictus minor")
        self.is_saving, self.counted = False, []   # for each time that it was counted: whether others had to wait for that
        saving, count = editing.saving, elsewhere.of_a_name

        @contextmanager
        def noted():
            with saving():
                self.is_saving = True
                try:
                    yield
                finally:
                    self.is_saving = False

        def counting(*about):
            self.counted.append(self.is_saving)
            return count(*about)

        for thing, name, instead in ((editing, "saving", noted), (elsewhere, "of_a_name", counting)):
            patch = mock.patch.object(thing, name, instead)
            patch.start()
            self.addCleanup(patch.stop)

    def times(self):
        """How it was counted since the last time that we asked."""
        found, self.counted = self.counted, []
        return found

    def test_not_for_what_is_saved(self):
        forms = {ADD: ALL_OF_IT, reverse("samples_add_beetle", args=[self.sample.pk]): {"scientificName": "Fictus minor", "individualCount": "2"},
                 reverse(BEETLE, args=[self.sample.pk]): {"occurrenceRemarks": "two on a leaf"},
                 reverse(IDENTIFY, args=[self.sample.pk]): {"scientificName": "Fictus minor", "identifiedBy": "Doe, Jane", "dateIdentified": "2019"}}
        for address, typed in forms.items():
            with self.subTest(address), transaction.atomic():
                self.page = self.client.get(address)
                self.assertContains(self.page, 'data-testid="tools"')
                self.assertEqual(self.times(), [False])
                self.assertEqual(self.send(**typed), 302, self.page.context and self.page.context["form"].errors)
                self.assertEqual(self.times(), [])

    def test_nobody_waits_for_a_page_with_a_question(self):
        self.open(BEETLE, self.sample)
        self.times()
        self.assertEqual(self.send(sex="many"), 200)
        self.assertContains(self.page, 'data-testid="tools"')
        self.assertEqual(self.page.context["about_species"]["name"], "Fictus minor")
        self.assertEqual(self.times(), [False])
