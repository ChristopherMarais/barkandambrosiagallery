"""
Who types something about a sample while somebody else undoes the table that it came with (undoing.py): it cannot be saved any more, but the page
has all that they typed.
"""
import re

from django.urls import reverse

from . import adding, loading, undoing
from .models import Load, Sample
from .test_edit_pages import BEETLE, IDENTIFY, VIAL, EditPageCase
from .test_light_pages import words
from .testing import Form, make_sample

ROW = "Fictus minor,3,Norway,Old Mill,2017-06-14,x"


class GoneTests(EditPageCase):
    def setUp(self):
        super().setUp()
        self.load = adding.receive("catches.csv", f"scientificName,individualCount,country,locality,eventDate,recordedBy\n{ROW}".encode(), self.superuser)
        loading.check(self.load.pk)
        self.assertEqual(loading.say_yes(self.load.pk, {}, self.superuser), 0)
        loading.bring_in(self.load.pk)
        self.sample = Sample.objects.get()

    def send_too_late(self, name, address=None, **typed):
        """Open this form, and send it after somebody undid the table. What the page has of it: {the label: the text}."""
        address = address or reverse(name, args=[self.sample.pk])
        page = self.client.get(address)
        self.assertEqual(page.status_code, 200)
        undoing.undo(self.load.pk, self.superuser)
        self.assertFalse(Sample.objects.filter(pk=self.sample.pk).exists())
        self.page = self.client.post(address, Form(page, "sample-form").values | typed)
        self.assertContains(self.page, f'<h1 class="page-title">Record {self.sample.pk} is not here any more</h1>', status_code=410, html=True)
        self.assertContains(self.page, "The table that it came with was undone, so nothing is saved.", status_code=410)
        self.assertEqual(self.client.get(address).status_code, 404)   # who opens it now has typed nothing
        found = re.search(r'data-testid="typed">.*?</dl>', self.page.content.decode(), re.S)
        return dict((words(label), words(text)) for label, text in re.findall(r"<dt.*?>(.*?)</dt>\s*<dd.*?>(.*?)</dd>", found[0], re.S)) if found else {}

    def test_what_they_changed(self):
        self.assertEqual(self.send_too_late(BEETLE, individualCount="12", occurrenceRemarks="<b>dead</b> & dry"),
                         {"Number of beetles": "12", "Remarks": "<b>dead</b> & dry"})

    def test_about_the_vial(self):
        self.assertEqual(self.send_too_late(VIAL, country="Freedonia", public="later", public_day="14 Jun 2030", fieldNotes="rain\nand wind"),
                         {"Country": "Freedonia", "Public": "From a later day", "Public from": "14 Jun 2030", "Field notes": "rain and wind"})

    def test_what_somebody_says_that_it_is(self):
        said = self.send_too_late(IDENTIFY, scientificName="Fictus major", identifiedBy="Roe, Rick", dateIdentified="2018")
        self.assertEqual(said, {"Species": "Fictus major", "Identified by": "Roe, Rick", "Identified on": "2018"})

    def test_another_beetle_in_its_vial(self):
        said = self.send_too_late("samples_add_beetle", scientificName="Fictus major", individualCount="2")
        self.assertEqual((said["Species"], said["Number of beetles"]), ("Fictus major", "2"))

    def test_a_vial_like_it(self):
        said = self.send_too_late("", f"{reverse('samples_add_vial')}?like={self.sample.pk}", scientificName="Fictus major", locality="New Mill")
        self.assertEqual({label: said[label] for label in ("Species", "Place", "Country", "Collected on")},
                         {"Species": "Fictus major", "Place": "New Mill", "Country": "Norway", "Collected on": "14 Jun 2017"})   # to type it once more
        self.assertContains(self.page, f'href="{reverse("samples_add_vial")}"', status_code=410)

    def test_moving_and_removing(self):
        self.assertEqual(self.send_too_late("samples_remove", why="entered twice"), {"Why it is removed": "entered twice"})

    def test_moving_it(self):
        make_sample(77)
        self.assertEqual(self.send_too_late("samples_move", numbered="this", number="77"), {"Move it": "To another vial", "Number on the vial": "77"})

    def test_who_typed_nothing(self):
        self.assertEqual(self.send_too_late(BEETLE), {})
        self.assertNotContains(self.page, "What you typed", status_code=410)

    def test_a_record_that_was_never_here_gets_the_same_answer(self):
        """It says nothing about what others may see."""
        self.assertEqual(self.client.post(reverse(BEETLE, args=[987654]), {"individualCount": "3"}).status_code, 410)
        self.assertEqual(Load.objects.get().state, Load.State.LOADED)
