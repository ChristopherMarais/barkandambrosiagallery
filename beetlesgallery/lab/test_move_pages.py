"""The pages to move a beetle to another vial, to remove one and to put it back, and where a removed one still shows."""
from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import make_beetle

from . import editing, name_views
from .edit_views import CLOSED
from .locking import BUSY, Busy
from .models import Load, Name, Sample, Update, Vial
from .shown import day
from .test_edit_pages import EditPageCase
from .testing import Form, make_sample, person

MOVE, REMOVE, BACK = "samples_move", "samples_remove", "samples_put_back"


class MovePageCase(EditPageCase):
    def setUp(self):
        super().setUp()
        self.one = make_sample(id=1, vial=5, species="Fictus minor", country="Norway", eventDate="2019-06-14", preparations="ethanol")
        self.two = make_sample(id=2, vial=5)
        self.far = make_sample(id=3, vial=7, public=False, species="Alius unus", country="Chile", recordedBy="Doe, J.")

    def seen(self, user, name, *numbers, **query):
        """What somebody sees who opens this page."""
        self.client.force_login(user)
        page = self.client.get(reverse(name, args=numbers), query)
        self.client.force_login(self.ann)
        return page

    def list(self, user=None, **query):
        """The record numbers in the list of samples."""
        self.page = self.seen(user or self.ann, "samples", **query)
        return [line["sample"].pk for line in self.page.context["lines"]]

    def put_back(self, number=1):
        """The button on the page of the vial. Returns what the site says."""
        self.page = self.client.post(reverse(BACK, args=[number]))
        said = self.told()
        self.client.get(self.page["Location"])
        return said


class AccessTests(MovePageCase):
    def test_only_for_people_who_may_edit(self):
        editing.remove(2, "Lost", self.ann)
        pages = [reverse(MOVE, args=[1]), reverse(REMOVE, args=[1]), reverse(BACK, args=[2])]
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.post(page))
        for user in (self.user, self.staff, person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE), person("loader", SAMPLES_LOAD)):
            self.client.force_login(user)
            for page in pages:
                for ask in (self.client.get, self.client.post):
                    self.assertEqual(ask(page, {"why": "Lost", "numbered": "none"}).status_code, 403, (user, page))
            for number in (5, 7):
                page = self.client.get(reverse("samples_vial", args=[number])).content.decode()
                for button in ("take-out", "put-back"):
                    self.assertNotIn(f'data-testid="{button}"', page)
        self.assertEqual((Sample.objects.filter(gone_since=None).count(), Vial.objects.count(), Update.objects.count()), (2, 2, 1))
        self.client.force_login(self.ann)
        self.assertEqual([self.client.get(page).status_code for page in pages], [200, 200, 405])
        page = self.client.get(reverse("samples_vial", args=[5]))
        self.assertContains(page, 'data-testid="take-out"', count=1)
        self.assertContains(page, 'data-testid="put-back"', count=1)

    def test_before_the_switch_day(self):
        """Out and back is possible, but not to another vial."""
        editing.go_back()
        page = self.client.get(reverse("samples_vial", args=[5]))
        self.assertContains(page, reverse(REMOVE, args=[1]))
        self.assertNotContains(page, reverse(MOVE, args=[1]))
        for ask in (self.client.get, self.client.post):
            self.page = ask(reverse(MOVE, args=[1]), {"numbered": "none"})
            self.assertRedirects(self.page, reverse("samples_vial", args=[5]), fetch_redirect_response=False)
            self.assertEqual(self.told(), [CLOSED])
            self.client.get(self.page["Location"])
        self.assertFalse(Update.objects.exists())
        self.open(REMOVE, self.one)
        self.send(why="Lost")
        self.assertSaved("Removed.")
        self.assertEqual(self.put_back(), ["Record 1 is back. It is public, like all of vial 5."])

    def test_while_a_copy_is_loaded(self):
        self.open(REMOVE, self.one)
        with mock.patch.object(editing.locking, "_lock", side_effect=Busy):
            self.send(why="Lost")
            self.assertEqual(self.problems(), {"": BUSY})
            self.assertEqual(self.put_back(), [BUSY])


class MovePageTests(MovePageCase):
    def move(self, sample=None, **typed):
        self.open(MOVE, sample or self.one)
        return self.send(**typed)

    def test_nobody_saves_in_between(self):
        """To look at what somebody typed and to save it is one step."""
        for page, typed in ((MOVE, {"numbered": "none"}), (REMOVE, {"why": "Lost"})):
            self.open(page, self.one)
            self.assertSavedInOneStep(**typed)

    def test_what_is_typed_in_a_box_that_nobody_sees(self):
        """With another choice it is in nobody's way, and it is not used."""
        self.move(numbered="this", number="x", preparations="pinned")
        self.assertEqual(self.problems(), {"number": "Write a whole number."})
        self.send(numbered="next")
        self.assertSaved("Moved to vial 8. Write this number on it.")
        self.move(numbered="this", number="7", preparations="y" * 20)
        self.send()
        self.assertSaved("Moved to vial 7.")
        self.assertEqual(Vial.objects.get(number=7).preparations, "")

    def test_which_vial(self):
        self.open(MOVE, self.one)
        self.assertContains(self.page, "Move beetle</h1>")
        self.assertIn("Fictus minor, vial 5, record 1", " ".join(strip_tags(self.page.content.decode()).split()))
        self.assertContains(self.page, "It is in vial 5 now.")
        self.assertContains(self.page, 'data-field="number" data-when="numbered" data-is="this"')
        self.assertContains(self.page, 'data-field="preparations" data-when="numbered" data-is="next none"')
        for number, problem in (("", "Type the number."), ("99", "There is no vial with this number."), ("5", "It is in this vial already."),
                                ("0", "Ensure this value is greater than or equal to 1."), ("x", "Write a whole number.")):
            self.send(numbered="this", number=number)
            self.assertEqual(self.problems(), {"number": problem})
        self.assertContains(self.page, "Not moved yet.")
        self.assertFalse(Update.objects.exists())

    def test_it_says_what_vial_that_is(self):
        self.move(number="7")
        self.assertIn("If that is the right one, press Move again.", strip_tags(self.page.content.decode()))
        self.assertContains(self.page, "In vial 7: <i>Alius unus</i>")
        self.assertEqual([strip_tags(problem) for problem in self.page.context["form"].errors["number"]], [
            "In vial 7: Alius unus", "It is from another collecting event: Chile, Doe, J.",
            "This beetle will be not public, like that vial. Now it is public."])
        self.assertEqual(Sample.objects.get(pk=1).vial, self.one.vial)
        self.send()
        self.assertSaved("Moved to vial 7.")
        self.assertRedirects(self.page, reverse("samples_vial", args=[7]))
        self.assertEqual(Sample.objects.get(pk=1).vial, self.far.vial)
        page = self.client.get(reverse("samples_vial", args=[7]))
        self.assertContains(page, "<strong>Vial</strong>: Vial 5 ")
        self.assertEqual(page.context["updates"][0]["values"], [
            ("Vial", "Vial 5", "Vial 7"), ("Country", "Norway", "Chile"), ("Collected on", "14 Jun 2019", ""), ("Collected by", "", "Doe, J."),
            ("Kept in", "ethanol", ""), ("Public", "yes", "no")])

    def test_another_number_is_another_question(self):
        make_sample(id=8, vial=8)
        self.move(number="7")
        self.send(number="8")
        self.assertEqual(self.page.context["form"].errors["number"][0], "In vial 8: not identified")
        self.assertEqual(Sample.objects.get(pk=1).vial, self.one.vial)

    def test_one_that_is_like_it(self):
        """Nothing is said about what stays the same."""
        other = make_sample(id=8, vial=8)
        Vial.objects.filter(number=8).update(event=self.one.vial.event)
        editing.remove(other.pk, "Lost", self.ann)
        self.move(number="8")
        self.assertEqual(list(self.page.context["form"].errors["number"]), ["In vial 8: nothing"])

    def test_to_a_public_one(self):
        self.move(self.far, number="5")
        self.assertIn("This beetle will be public, like that vial. Now it is not public.", self.page.context["form"].errors["number"])

    def test_to_one_that_will_be_public(self):
        """Nobody has to find that out on the day itself."""
        days = [timezone.now().date() + timedelta(days=days) for days in (9, 30)]
        Vial.objects.filter(number=5).update(public_from=days[0])
        self.move(self.far, number="5")
        how = [f"public from {day(one.isoformat())}" for one in days]
        self.assertIn(f"This beetle will be {how[0]}, like that vial. Now it is not public.", self.page.context["form"].errors["number"])
        Vial.objects.filter(number=7).update(public_from=days[1])
        self.send()   # by now that is another question
        self.assertIn(f"This beetle will be {how[0]}, like that vial. Now it is {how[1]}.", self.page.context["form"].errors["number"])
        self.send()
        self.assertSaved("Moved to vial 5.")

    def test_a_new_vial(self):
        self.assertEqual(self.open(MOVE, self.one).initial["preparations"], "ethanol")
        self.send(numbered="next", number="7", preparations="pinned")   # the number that is still in the form says nothing then
        self.assertSaved("Moved to vial 8. Write this number on it.")
        self.assertRedirects(self.page, reverse("samples_vial", args=[8]))
        self.assertEqual(Vial.objects.get(number=8).preparations, "pinned")

    def test_to_a_pin(self):
        self.open(MOVE, self.one)
        self.assertContains(self.page, 'data-is="next none" data-empty-when="none"')   # it is not in ethanol any more
        self.send(numbered="none", preparations="pinned")
        self.assertSaved("Moved. Write UFFE 1 on its label.")
        self.assertRedirects(self.page, reverse("samples_record", args=[1]))
        self.open(MOVE, self.one)
        self.assertContains(self.page, "It is not in a vial now.")
        self.assertNotContains(self.page, 'value="none"')

    def test_what_the_page_filled_in(self):
        """Its script takes that out for a pin. It has to know it also after the page came back with what somebody typed instead."""
        self.open(MOVE, self.one)
        for typed in ({}, {"numbered": "this", "number": "99", "preparations": "pinned"}):
            if typed:
                self.send(**typed)
                self.assertEqual(list(self.problems()), ["number"])
            self.assertContains(self.page, 'data-empty-when="none" data-usual="ethanol"', count=1)

    def test_somebody_else_moves_it_in_the_meantime(self):
        self.open(MOVE, self.one)
        editing.move(1, 7, self.superuser)
        self.send(numbered="none")
        self.assertEqual(self.problems(), {"": "It was moved in the meantime. Now it is in vial 7."})
        self.assertEqual(Sample.objects.get(pk=1).vial, self.far.vial)
        self.send()
        self.assertSaved("Moved. Write UFFE 1 on its label.")
        self.assertEqual(Sample.objects.get(pk=1).vial.event, self.far.vial.event)

    def test_there_is_less_to_choose_by_now(self):
        """What is not in a vial any more cannot be taken out of it."""
        self.open(MOVE, self.one)
        editing.move(1, None, self.user)
        self.send(numbered="none")
        self.assertEqual(self.problems(), {"": "It was moved in the meantime. Now it is not in a vial.", "numbered": "Choose one of these."})

    def test_it_says_which_images_stay(self):
        for number in (5, 5, 7):
            make_beetle(depicts_specimen=f"Vial_{number}")
        make_beetle(depicts_specimen="UFFE 1")
        for sample, said in ((self.one, "It is in vial 5 now. 2 images here have the number of this vial, and will not go along."),
                             (self.far, "It is in vial 7 now. 1 image here has the number of this vial, and will not go along.")):
            self.open(MOVE, sample)
            self.assertContains(self.page, said)

    def test_an_empty_vial(self):
        """For who sees private samples. Its updates say where the beetles are, and its images are still there to be corrected."""
        images = [reverse("beetle_detail", args=[make_beetle(depicts_specimen=number).pk]) for number in ("Vial_7", "UFFE 3", "Vial_70")]
        self.move(self.far, numbered="next")
        self.assertSaved("Moved to vial 8. Write this number on it.")
        page = self.client.get(reverse("samples_vial", args=[7]))
        for text in ("Vial 7</h1>", "This vial is empty.", "<strong>Moved</strong>: Record 3 ", "Vial 8", "Chile"):
            self.assertContains(page, text)
        for button in ("edit-event", "edit-vial", "add"):
            self.assertNotContains(page, f'data-testid="{button}"')
        self.assertEqual([image in page.content.decode() for image in images], [True, False, False])
        page = self.client.get(reverse("samples_vial", args=[8])).content.decode()
        self.assertEqual([image in page for image in images], [False, True, False])
        Vial.objects.update(public_from="2020-01-01")
        self.assertEqual(self.seen(person("reader", SAMPLES_BROWSE), "samples_vial", 7).status_code, 404)
        for number in (6, int("9" * 30)):
            self.assertEqual(self.client.get(reverse("samples_vial", args=[number])).status_code, 404)


class SomeOfThemTests(MovePageCase):
    """One record is often several beetles. One of them on a pin is no reason to move them all."""
    def setUp(self):
        super().setUp()
        editing.go_back()
        editing.start()   # the next record gets a number after these
        Sample.objects.filter(pk=1).update(individualCount=3, sex="2 f, 1 m")

    def test_it_only_asks_when_there_are_several(self):
        self.open(MOVE, self.one)
        self.assertContains(self.page, "<i>Fictus minor</i>, 3 beetles, vial 5, record 1</p>")
        self.assertContains(self.page, 'data-field="individualCount" data-when="which" data-is="some"')
        self.assertContains(self.page, 'data-field="sex" data-when="which" data-is="some"')
        self.assertContains(self.page, "All 3</option>")
        for count, sex in ((3, ""), (1, "1 f"), (None, "1 f")):
            Sample.objects.filter(pk=1).update(individualCount=count, sex=sex)
            self.assertEqual("which" in self.open(MOVE, self.one).fields, count == 3)
            self.assertNotContains(self.page, 'data-field="sex"')

    def test_one_of_them_on_a_pin(self):
        self.open(MOVE, self.one)
        self.send(which="some", numbered="none", preparations="point mounted")
        self.assertEqual(self.problems(), {"individualCount": "Type how many."})
        for typed, problem in (({"individualCount": "3"}, {"individualCount": "There are 3 in all."}),
                               ({"individualCount": "1"}, {"sex": "Which ones? There are 2 f, 1 m."}),
                               ({"individualCount": "1", "sex": "2 m"}, {"sex": "Which ones? There are 2 f, 1 m."})):
            self.send(**typed)
            self.assertEqual(self.problems(), problem)
        self.assertEqual(self.offers("sex"), ["1 f", "1 m"])
        self.assertNotContains(self.page, "Did you mean")
        self.take("sex", "1 m")
        self.assertContains(self.page, "Save again if all is right now.")
        self.send()
        pin = Sample.objects.latest("pk")
        self.assertSaved(f"Moved. Write UFFE {pin.pk} on its label. 2 are still in vial 5.")
        self.assertRedirects(self.page, reverse("samples_record", args=[pin.pk]))
        left = Sample.objects.get(pk=1)
        self.assertEqual([(one.individualCount, one.sex, one.vial.number, one.vial.preparations) for one in (pin, left)],
                         [(1, "1 m", None, "point mounted"), (2, "2 f", 5, "ethanol")])
        self.assertEqual((pin.current.taxon, pin.vial.event), (left.current.taxon, left.vial.event))
        page = self.client.get(reverse("samples_record", args=[pin.pk]))
        self.assertContains(page, "<strong>Taken from</strong>: empty")
        self.assertContains(page, "Record 1")

    def test_all_of_them(self):
        self.open(MOVE, self.one)
        self.send(which="all", individualCount="x", sex="y", numbered="next")   # nobody sees those boxes then
        self.assertSaved("Moved to vial 8. Write this number on it.")
        self.assertEqual(Sample.objects.get(pk=1).individualCount, 3)
        self.assertEqual(Sample.objects.count(), 3)

    def test_somebody_corrects_how_many_there_are(self):
        """All of them are still all of them then. But some of them can be another part by now, or all."""
        as_a_whole = "By now this record does not say that there are several. Press Move again to move all of it."
        for count, sex, told, left in ((5, "3 f, 2 m", "By now there are 5 in all: 3 f, 2 m. If your number is still right, press Move again.", 4),
                                       (4, "", "By now there are 4 in all. If your number is still right, press Move again.", 3),
                                       (1, "1 f", as_a_whole, 0), (None, "", as_a_whole, 0)):
            for which in ("all", "some"):
                with self.subTest(count=count, which=which):
                    sample = make_sample(vial=5, individualCount=3, sex="2 f, 1 m")
                    self.open(MOVE, sample)
                    Sample.objects.filter(pk=sample.pk).update(individualCount=count, sex=sex)
                    self.send(which=which, individualCount="1", sex="1 f", numbered="next")
                    if which == "some":
                        self.assertEqual(self.problems(), {"": told})
                        self.send()
                    self.assertEqual(self.page.status_code, 302)
                    in_vial_5 = Sample.objects.filter(vial__number=5, pk=sample.pk).values_list("individualCount", flat=True)
                    self.assertEqual(list(in_vial_5), [left] if which == "some" and left else [])

    def test_what_may_not_be_right_for_each_of_them(self):
        Sample.objects.filter(pk=1).update(lifeStage="1 adult, 2 larvae", sex="")
        self.one.identifications.update(typeStatus="Holotype")
        self.open(MOVE, self.one)
        self.send(which="some", individualCount="2", numbered="next")
        self.assertSaved("Moved to vial 8. Write this number on it. 1 is still in vial 5. Please look whether the life stage and type status "
                         "are right for both.")

    def test_a_sex_that_nobody_can_divide(self):
        """Then it goes for both of them, and the page says so. Without a number it can be right for both."""
        for sex, look in (("2 f, 1 m?", " Please look whether the sex is right for both."), ("f?", "")):
            Sample.objects.filter(pk=1).update(sex=sex, individualCount=3)
            self.open(MOVE, self.one)
            self.send(which="some", individualCount="1", numbered="none")
            new = Sample.objects.latest("pk")
            self.assertSaved(f"Moved. Write UFFE {new.pk} on its label. 2 are still in vial 5.{look}")
            self.assertEqual({new.sex, Sample.objects.get(pk=1).sex}, {sex})

    def test_more_of_a_sex_than_there_go(self):
        Sample.objects.filter(pk=1).update(sex="f")
        self.open(MOVE, self.one)
        self.send(which="some", individualCount="1", sex="2 f", numbered="none")
        self.assertEqual(self.problems(), {"sex": "“2 f” makes 2."})
        self.send(individualCount="2")
        self.assertEqual(self.page.status_code, 302)
        self.assertEqual([Sample.objects.latest("pk").sex, Sample.objects.get(pk=1).sex], ["2 f", "f"])

    def test_sent_twice(self):
        """A second click, or Back and once more: nobody moves the others too without knowing it."""
        for many, numbered, sex, said in (
                ("1", "none", "", "1 of them already: now it is record {}. 5 are left. Press Move again to move more of them too."),
                ("2", "next", "6 f", "2 of them already: now they are record {}, in vial 8. 4 are left: 4 f. Press Move again to move more of them too.")):
            with self.subTest(numbered=numbered):
                sample = make_sample(vial=5, individualCount=6, sex=sex)
                self.open(MOVE, sample)
                form = Form(self.page, "sample-form").values | {"which": "some", "individualCount": many, "numbered": numbered}
                for _ in range(2):
                    self.page = self.client.post(reverse(MOVE, args=[sample.pk]), form)
                went = Sample.objects.latest("pk").pk
                self.assertEqual(self.problems(), {"": f"You have moved {said.format(went)}"})
                self.assertEqual(Sample.objects.get(pk=sample.pk).individualCount, 6 - int(many))
                self.send()   # that is what they want
                self.assertEqual(self.page.status_code, 302)
                self.assertEqual(Sample.objects.get(pk=sample.pk).individualCount, 6 - 2 * int(many))

    def test_sent_twice_when_there_were_two(self):
        """The second time there is only one left, so that is all of it."""
        sample = make_sample(vial=5, individualCount=2, sex="1 f, 1 m")
        self.open(MOVE, sample)
        form = Form(self.page, "sample-form").values | {"which": "some", "individualCount": "1", "sex": "1 f", "numbered": "none"}
        for _ in range(2):
            self.page = self.client.post(reverse(MOVE, args=[sample.pk]), form)
        went = Sample.objects.latest("pk").pk
        self.assertEqual(self.problems(), {"": f"You have moved 1 of them already: now it is record {went}. 1 is left: 1 m. Press Move again to move it too."})
        self.send()
        self.assertSaved(f"Moved. Write UFFE {sample.pk} on its label.")
        self.assertEqual(Sample.objects.latest("pk").pk, went)

    def test_what_the_places_to_go_to_are_called(self):
        for vial, words in ((8, "To another vial"), (None, "To a vial that is there already")):
            self.assertEqual(dict(self.open(MOVE, make_sample(vial=vial)).fields["numbered"].choices)["this"], words)

    def test_several_on_one_pin(self):
        """One of them can get a pin of its own. Together they have one already."""
        card = make_sample(vial=None, individualCount=2, preparations="card mounted")
        self.open(MOVE, card)
        self.assertContains(self.page, "To a pin or a slide of their own</option>")
        self.assertNotContains(self.page, "data-empty-when")   # how they are kept can stay the same
        self.send(which="all", numbered="none")
        self.assertEqual(self.problems(), {"numbered": "It is not in a vial now."})
        self.send(which="some", individualCount="1")
        new = Sample.objects.latest("pk")
        self.assertSaved(f"Moved. Write UFFE {new.pk} on its label. 1 is still in record {card.pk}.")
        self.assertNotEqual(new.vial_id, card.vial_id)
        self.assertEqual({new.vial.preparations, Sample.objects.get(pk=card.pk).vial.preparations}, {"card mounted"})

    def test_what_no_page_sends(self):
        for many in ("", "x", "1", "9"):
            for sex in ("a\0b", f"{'9' * 5000} f", f"{'9' * 90} f"):
                with self.subTest(many=many, sex=sex[:9]):
                    self.open(MOVE, self.one)
                    self.send(which="some", individualCount=many, sex=sex, numbered="next")
                    self.assertTrue(self.problems())
        self.assertEqual(Sample.objects.count(), 3)

    def test_a_life_stage_without_a_number_goes_for_all_of_them(self):
        Sample.objects.filter(pk=1).update(lifeStage="adult", sex="")
        self.open(MOVE, self.one)
        self.send(which="some", individualCount="2", numbered="next")
        self.assertSaved("Moved to vial 8. Write this number on it. 1 is still in vial 5.")


class RemovePageTests(MovePageCase):
    def remove(self, sample=None, why="Entered twice"):
        self.open(REMOVE, sample or self.one)
        self.send(why=why)
        self.assertSaved("Removed.")

    def test_out_and_back(self):
        self.open(REMOVE, self.one)
        self.assertContains(self.page, "Remove beetle</h1>")
        self.assertContains(self.page, 'data-testid="save">Remove</button>')
        self.send(why=" ")
        self.assertEqual(self.problems(), {"why": "Write why it is removed."})
        self.assertContains(self.page, "Not removed yet.")
        self.send(why="Entered <b>twice</b>")
        self.assertSaved("Removed.")
        self.assertRedirects(self.page, reverse("samples_vial", args=[5]))
        page = self.client.get(reverse("samples_vial", args=[5]))
        today = day(Sample.objects.get(pk=1).gone_since.date().isoformat())
        self.assertContains(page, "1 sample in this vial.")
        self.assertContains(page, f"Removed on {today} by ann: Entered &lt;b&gt;twice&lt;/b&gt;</p>")
        self.assertContains(page, "Removed. Entered &lt;b&gt;twice")   # under Updates
        self.assertEqual([beetle["sample"].pk for beetle in page.context["beetles"]], [2, 1])
        self.assertEqual(self.put_back(), ["Record 1 is back. It is public, like all of vial 5."])
        self.assertRedirects(self.page, reverse("samples_vial", args=[5]))
        page = self.client.get(reverse("samples_vial", args=[5]))
        self.assertContains(page, "2 samples in this vial.")
        self.assertNotContains(page, 'data-testid="removal"')
        self.assertContains(page, "record 1: Put back")
        self.assertEqual(self.put_back(), [])   # two people pressed it

    def test_twice(self):
        """What counts is why it was removed the last time."""
        for why in ("Lost", "Broken"):
            editing.remove(1, why, self.ann)
            page = self.client.get(reverse("samples_vial", args=[5]))
            self.assertRegex(page.content.decode(), rf"Removed on [\w ]+ by ann: {why}</p>")
            editing.put_back(1, self.ann)

    def test_the_link_to_the_event(self):
        """It goes by a beetle that is still there."""
        Vial.objects.filter(number=7).update(event=self.one.vial.event)
        for number in (1, 2):
            self.assertContains(self.client.get(reverse("samples_vial", args=[5])), f"?event={number}")
            editing.remove(number, "Lost", self.ann)
        self.assertNotContains(self.client.get(reverse("samples_vial", args=[5])), "?event=")

    def test_who_still_sees_it(self):
        reader, lab = person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE)
        self.remove(self.one)
        self.remove(self.two)
        for name, number in (("samples_vial", 5), ("samples_record", 1)):
            self.assertEqual(self.seen(reader, name, number).status_code, 404)
        page = self.seen(lab, "samples_vial", 5)
        self.assertContains(page, "This vial is empty.")
        self.assertContains(page, 'data-testid="removal"', count=2)
        for button in ("put-back", "add", "edit-event", "edit-vial"):
            self.assertNotContains(page, f'data-testid="{button}"')
        self.assertRedirects(self.seen(lab, "samples_record", 1), "/samples/vial/5/#record-1", fetch_redirect_response=False)

    def test_a_pin(self):
        self.remove(make_sample(id=9))
        self.assertRedirects(self.page, reverse("samples_record", args=[9]))
        self.assertContains(self.client.get(reverse("samples_record", args=[9])), 'data-testid="removal"')
        self.assertEqual(self.put_back(9), ["Record 9 is back. It is public."])

    def test_a_private_one(self):
        self.remove(self.far)
        self.assertEqual(self.put_back(3), ["Record 3 is back."])

    def test_one_that_will_be_public(self):
        later = timezone.now().date() + timedelta(days=9)
        for sample, like in ((self.far, ", like all of vial 7"), (make_sample(id=9), "")):
            Vial.objects.filter(pk=sample.vial_id).update(public_from=later)
            self.remove(sample)
            self.assertEqual(self.put_back(sample.pk), [f"Record {sample.pk} is back. It is public from {day(later.isoformat())}{like}."])

    def test_the_list(self):
        reader = person("reader", SAMPLES_BROWSE)
        self.assertEqual((self.list(), self.list(reader)), ([3, 2, 1], [2, 1]))
        self.assertNotContains(self.page, 'name="removed"')
        self.remove()
        self.assertEqual(self.list(reader), [2])
        self.assertEqual(self.list(reader, removed="1"), [2])   # not a question that they can ask
        self.assertEqual(self.list(), [3, 2])
        self.assertContains(self.page, 'name="removed"')
        self.assertEqual(self.page.context["counts"], {"samples": 2, "vials": 2})
        self.assertEqual(self.list(removed="1"), [1])
        self.assertEqual(self.page.context["counts"], {"samples": 1, "vials": 1})
        self.assertContains(self.page, 'data-testid="gone"', count=1)
        self.assertContains(self.page, "Only removed")
        self.assertEqual(self.page.context["choices"]["country"], ["Norway"])
        self.assertEqual(self.list(removed="1", country="Chile"), [])
        self.assertNotContains(self.page, 'data-testid="among-removed"')

    def test_somebody_looks_for_it(self):
        reader = person("reader", SAMPLES_BROWSE)
        self.remove()
        self.assertEqual(self.list(q="Fictus minor"), [])
        self.assertContains(self.page, 'href="?q=Fictus+minor&amp;removed=1"')
        self.assertEqual(self.list(q="Fictus minor", removed="1"), [1])
        self.assertEqual(self.list(q="Nothing like it"), [])
        self.assertNotContains(self.page, 'data-testid="among-removed"')
        self.assertEqual(self.list(reader, q="Fictus minor"), [])
        self.assertNotContains(self.page, "removed")

    def test_it_is_put_back_before_anything_else(self):
        self.remove()
        for page in ("samples_edit_vial", "samples_edit_beetle", "samples_identify", "samples_add_beetle", MOVE, REMOVE):
            answer = self.client.get(reverse(page, args=[1]))
            self.assertRedirects(answer, reverse("samples_vial", args=[5]), fetch_redirect_response=False)
            self.assertContains(self.client.get(answer["Location"]), "Record 1 was removed. Put it back first.")

    def test_the_lab_removed_it(self):
        """Before the switch day, in a copy of its database."""
        old = make_sample(id=9, vial=5, gone_since=timezone.now())
        Update.objects.create(load=Load.objects.create(file_name="made-up"), table="resources", number=old.pk, kind="gone")
        self.assertRegex(self.client.get(reverse("samples_vial", args=[5])).content.decode(), r"Removed on \d+ \w+ \d+ at the lab</p>")

    def test_a_name_that_only_a_removed_one_has(self):
        """Nobody has to decide about it."""
        name = Name.objects.create(name="Fictus maior")
        for sample in (self.one, self.far):
            sample.identifications.update(name=name)
        self.assertEqual([one.samples for one in name_views.in_list("decide")], [2])
        self.remove()
        self.assertEqual([one.samples for one in name_views.in_list("decide")], [1])
        self.far.identifications.update(is_current=False)
        self.assertEqual(list(name_views.in_list("decide")), [])
