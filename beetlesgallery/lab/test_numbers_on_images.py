"""A vial number that is on an image already: somebody wrote it on a label before the vial was here, or it is a typing mistake."""
from django.urls import reverse

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES
from beetlesgallery.beetles_app.models import AreaGrant, Beetles
from beetlesgallery.beetles_app.testing import make_beetle, make_image

from . import editing
from .editing import NEXT
from .models import Sample, Vial
from .test_add_pages import ALL_OF_IT, AddPageCase
from .test_add_surprises import WRITE_IT
from .test_edit_pages import VIAL
from .testing import make_sample, make_species


class NextNumberTests(AddPageCase):
    def test_one_that_is_on_an_image_is_not_free(self):
        make_sample(vial=30)
        make_beetle(depicts_specimen="Vial_31")
        make_beetle(depicts_specimen="vial 0032")
        make_beetle(depicts_specimen="VIAL:33", is_deleted=True)
        make_beetle(make_image(is_deleted=True), depicts_specimen="vial34")
        make_beetle(depicts_specimen="Vial_36")
        make_beetle(depicts_specimen="UFFE 35")   # that is a record
        for number in (35, 37):
            self.add_page()
            self.send(**ALL_OF_IT)
            self.assertSaved(f"Saved as vial {number}. {WRITE_IT}")

    def test_also_for_a_vial_that_is_there_and_for_a_beetle_that_moves(self):
        make_beetle(depicts_specimen="Vial_31")
        make_sample(vial=30)
        pin = make_sample(vial=None)
        editing.save_vial(pin.vial_id, {"number": (None, NEXT)}, self.ann)
        self.assertEqual(Vial.objects.get(pk=pin.vial_id).number, 32)
        make_beetle(depicts_specimen="Vial_33")
        self.assertEqual(editing.move(pin.pk, NEXT, self.ann).vial.number, 34)

    def test_who_sees_no_images_gets_the_same_one(self):
        AreaGrant.objects.create(user=self.ann, area=BROWSE_IMAGES, allowed=False)
        make_beetle(depicts_specimen="Vial_1")
        self.add_page()
        self.send(**ALL_OF_IT)
        self.assertSaved(f"Saved as vial 2. {WRITE_IT}")


class TypedNumberTests(AddPageCase):
    def setUp(self):
        super().setUp()
        self.other, self.third, self.group = make_species("Novus major"), make_species("Alius unus"), make_species("Remotus sp. undetermined")
        self.minimus = make_species("Fictus minor minimus")

    def show(self, *species, number=7, **fields):
        return [make_beetle(taxon=one, depicts_specimen=f"Vial_{number}", **fields) for one in species]

    def add(self, **typed):
        self.add_page()
        self.send(**ALL_OF_IT | typed, numbered="this", number="7")

    def assertAsked(self, *images):
        links = ", ".join(f'<a href="{reverse("beetle_detail", args=[image.pk])}" target="_blank" rel="noopener" class="underline hit-area">'
                          f'<i>{image.taxon.scientific_name}</i></a>' for image in images)
        self.assertEqual(self.problems(), {"number": f"Images of a vial with this number show {links}."})

    def test_images_of_another_species(self):
        *majors, unus = self.show(self.other, self.other, self.third)
        self.show(self.group, None)   # what nobody could name says nothing
        self.add()
        self.assertAsked(unus, min(majors, key=lambda image: image.pk))   # each species once
        self.assertFalse(Sample.objects.exists())
        self.send()   # it is right: the images are not
        self.assertSaved("Saved as vial 7.")

    def test_no_question(self):
        """When one of the images can be of this beetle, the number is right. Nobody can say that of a beetle that is not identified."""
        for species, typed in (((self.minor,), {}), ((self.minimus,), {}), ((self.other, self.minor), {}), ((None,), {}), ((self.group,), {}),
                               ((self.other,), {"scientificName": "Fictus"})):
            self.show(*species)
            self.add(**typed)
            if self.page.status_code == 200:   # it asks about the name
                self.assertEqual([*self.problems()], ["scientificName"])
                self.send()
            self.assertSaved("Saved as vial 7.")
            for table in (Beetles, Sample, Vial):
                table.objects.all().delete()

    def test_a_beetle_without_a_name(self):
        self.show(self.other)
        self.add(scientificName="")
        self.assertEqual(self.problems(), {"scientificName": "This is still empty."})

    def test_not_what_they_may_not_see(self):
        self.show(self.other, is_deleted=True)
        self.add()
        self.assertSaved("Saved as vial 7.")
        Vial.objects.update(number=8)
        self.show(self.other)
        AreaGrant.objects.create(user=self.ann, area=BROWSE_IMAGES, allowed=False)
        self.add()
        self.assertSaved("Saved as vial 7.")

    def test_a_high_number_that_the_images_confirm(self):
        make_sample(vial=1)
        self.show(self.minor, number=900)
        self.add_page()
        self.send(**ALL_OF_IT, numbered="this", number="900")
        self.assertSaved("Saved as vial 900.")

    def test_a_vial_that_gets_another_number(self):
        """It is compared with all that is in the vial."""
        image, = self.show(self.other)
        sample = make_sample(vial=5, species="Fictus minor")
        self.open(VIAL, sample)
        self.send(number="7")
        self.assertAsked(image)
        make_sample(vial=5, species="Novus major")
        self.open(VIAL, sample)
        self.send(number="7")
        self.assertSaved()
        self.show(self.third)
        self.open(VIAL, sample)
        self.send(county="Clay")   # nobody types the number now
        self.assertSaved()
