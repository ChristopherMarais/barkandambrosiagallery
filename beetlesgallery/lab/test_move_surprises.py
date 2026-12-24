"""What somebody does not see coming: the beetle that a page was opened for is moved or removed while they type."""
from unittest import mock

from django.urls import reverse

from . import editing, forms
from .models import LONG_AGO, Event, Identification, Sample, Update, Vial
from .test_edit_pages import BEETLE, IDENTIFY, VIAL
from .test_move_pages import MOVE, REMOVE, MovePageCase
from .testing import Form, make_sample

ADD, ADD_BEETLE = "samples_add_vial", "samples_add_beetle"
TYPED = {   # on every page that is opened for a beetle: something that can be saved
    VIAL: {"county": "Clay"}, BEETLE: {"sex": "1 f"}, IDENTIFY: {"scientificName": "Fictus minor", "identifiedBy": "Roe, Rick"},
    ADD: {"scientificName": "Fictus minor"}, ADD_BEETLE: {"scientificName": "Fictus minor"}, MOVE: {"numbered": "none", "preparations": "pinned"}}


class SurpriseCase(MovePageCase):
    def setUp(self):
        super().setUp()
        editing.go_back()
        editing.start()   # a beetle that is added gets a number after these

    def open_it(self, name, number=1):
        """The page for a beetle. The one for a new vial has the beetle that it is like in its address."""
        self.address = reverse(ADD) + f"?like={number}" if name == ADD else reverse(name, args=[number])
        self.page = self.client.get(self.address)
        self.assertEqual(self.page.status_code, 200)

    def send(self, offer=None, **typed):
        self.page = self.client.post(self.address, Form(self.page, "sample-form").values | typed)

    def somebody_is_faster(self, form, does):
        """They save this after we looked at what was typed, and before we save it."""
        save = form.save
        return mock.patch.object(form, "save", lambda form, by: does() and None or save(form, by))

    def everything(self):
        return [list(model.objects.order_by("pk").values()) for model in (Event, Vial, Sample, Identification, Update)]


class MovedTests(SurpriseCase):
    """A page about a vial stays about that vial, wherever the beetle is that it was opened for."""
    def test_a_page_about_the_vial_it_was_in(self):
        for name, title in ((VIAL, "Edit vial 5"), (ADD_BEETLE, "Add a beetle to vial 5"), (ADD, "Add a vial")):
            with self.subTest(name=name):
                self.open_it(name)
                editing.move(1, 7, self.superuser, seen=self.one.vial_id)
                before = self.everything()
                for _ in range(2):   # to save again is no answer to this
                    self.send(**TYPED[name])
                    self.assertEqual(self.problems(), {"": "Record 1 was moved in the meantime. Now it is in vial 7. Open vial 5 again."})
                    self.assertContains(self.page, f"{title}</h1>")
                    field, text = next(iter(TYPED[name].items()))
                    self.assertEqual(Form(self.page, "sample-form").values[field], text)   # they can still copy it
                self.assertEqual(self.everything(), before)
                editing.move(1, 5, self.superuser, seen=self.far.vial_id)

    def test_to_a_pin(self):
        self.open_it(VIAL)
        editing.move(1, None, self.superuser, seen=self.one.vial_id)
        self.send(county="Clay")
        self.assertEqual(self.problems(), {"": "Record 1 was moved in the meantime. Now it is not in a vial. Open vial 5 again."})

    def test_from_a_pin(self):
        """That is no more, so there is nothing to open."""
        pin = make_sample(id=4)
        for name, title in ((VIAL, "Edit record 4"), (ADD_BEETLE, "Add a beetle to record 4")):
            self.open_it(name, 4)
            editing.move(4, 7, self.superuser, seen=pin.vial_id)
            self.send(**TYPED[name])
            self.assertEqual(self.problems(), {"": "Record 4 was moved in the meantime. Now it is in vial 7."})
            self.assertContains(self.page, f"{title}</h1>")
            pin = editing.move(4, None, self.superuser, seen=self.far.vial_id)

    def test_from_a_slide_with_another_beetle_on_it(self):
        """That one is still there, but it has no number to open it with."""
        slide = make_sample(id=4).vial
        Sample.objects.create(id=5, vial=slide)
        self.open_it(VIAL, 4)
        editing.move(4, 7, self.superuser, seen=slide.pk)
        self.send(county="Clay")
        self.assertEqual(self.problems(), {"": "Record 4 was moved in the meantime. Now it is in vial 7."})

    def test_in_the_moment_between_looking_and_saving(self):
        make_sample(id=4)
        to = make_sample(id=8, vial=8, country="Chile", preparations="ethanol").vial   # like vial 5, but from another collecting event
        for number, name, form in ((1, ADD, forms.NewVialForm), (1, ADD_BEETLE, forms.NewBeetleForm), (4, VIAL, forms.VialForm),
                                   (4, ADD_BEETLE, forms.NewBeetleForm)):
            with self.subTest(number=number, form=form):
                self.open_it(name, number)
                before = Sample.objects.get(pk=number).vial
                numbers = set(Sample.objects.values_list("pk", flat=True))
                with self.somebody_is_faster(form, lambda: editing.move(number, 8, self.superuser, seen=before.pk)):
                    self.send(**TYPED[name])
                self.assertIn(f"Record {number} was moved in the meantime. Now it is in vial 8.", self.problems()[""])
                self.assertEqual({*Sample.objects.values_list("pk", flat=True)}, numbers)
                self.assertEqual({*Event.objects.values_list("county", flat=True)}, {""})
                editing.move(number, before.number, self.superuser, seen=to.pk)

    def test_a_page_about_the_beetle(self):
        """That goes along."""
        for name in (BEETLE, IDENTIFY):
            self.open_it(name)
            editing.move(1, 7, self.superuser, seen=self.one.vial_id)
            self.send(**TYPED[name])
            self.assertEqual(self.page.status_code, 302, name)
            self.assertRedirects(self.page, reverse("samples_vial", args=[7]))
            editing.move(1, 5, self.superuser, seen=self.far.vial_id)

    def test_what_no_page_of_ours_says(self):
        for vial, status in (("", 302), ("x", 200), ("0", 200), ("9" * 30, 200), ('"><b>', 200)):
            self.open_it(VIAL)
            self.send(county="Clay", vial=vial)
            self.assertEqual(self.page.status_code, status, vial)
            self.assertNotContains(self.page, "<b>", status_code=status)


class RemovedTests(SurpriseCase):
    """What somebody typed is not thrown away. After the beetle is put back they can save it."""
    def test_it_says_so_and_keeps_what_they_typed(self):
        for name, typed in TYPED.items():
            with self.subTest(name=name):
                self.open_it(name)
                editing.remove(1, "Lost", self.superuser)
                before = self.everything()
                for _ in range(2):
                    self.send(**typed)
                    said = [str(error) for error in self.page.context["form"].non_field_errors()]
                    self.assertEqual(said, ["Record 1 was removed. Put it back first."])
                    values = Form(self.page, "sample-form").values
                    self.assertEqual({field: values[field] for field in typed}, typed)
                self.assertEqual(self.everything(), before)
                editing.put_back(1, self.superuser)
                self.send()
                self.assertEqual(self.page.status_code, 302)

    def test_somebody_else_removed_it_too(self):
        self.open_it(REMOVE)
        editing.remove(1, "Lost", self.superuser)
        self.send(why="Entered twice")
        self.assertRedirects(self.page, reverse("samples_vial", args=[5]), fetch_redirect_response=False)
        self.assertContains(self.client.get(self.page["Location"]), "Record 1 was removed. Put it back first.")
        self.assertEqual(Update.objects.get().why, "Lost")

    def test_in_the_moment_between_looking_and_saving(self):
        self.open_it(MOVE)
        with self.somebody_is_faster(forms.MoveForm, lambda: editing.remove(1, "Lost", self.superuser)):
            self.send(numbered="next", preparations="pinned")
        self.assertIn("Record 1 was removed. Put it back first.", self.page.context["form"].non_field_errors())
        self.assertEqual(Vial.objects.count(), 2)


class AnswerTests(SurpriseCase):
    """To press "Move" again is an answer to what the page said about the other vial, and to nothing else."""
    def test_that_vial_became_public(self):
        other = make_sample(id=8, vial=8, public=False)
        self.open_it(MOVE, 3)
        self.send(numbered="this", number="8")
        self.assertNotIn("public", self.page.content.decode().split('data-testid="problem"')[1].split("</div>")[0])
        editing.save_vial(other.vial_id, {"public_from": (None, LONG_AGO)}, self.superuser)
        self.send()
        self.assertContains(self.page, "It is public, so this beetle will be public too.")
        self.assertFalse(Sample.objects.get(pk=3).vial.is_public)
        self.send()
        self.assertEqual(self.page.status_code, 302)
        self.assertEqual(Sample.objects.get(pk=3).vial.number, 8)

    def test_another_beetle_came_in_that_vial(self):
        self.open_it(MOVE)
        self.send(numbered="this", number="7")
        make_sample(id=9, vial=7)
        self.send()
        self.assertContains(self.page, "In vial 7: <i>Alius unus</i>, not identified")
        self.send()
        self.assertEqual(self.page.status_code, 302)
