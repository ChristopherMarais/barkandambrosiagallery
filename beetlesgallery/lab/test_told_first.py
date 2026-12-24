"""
Nobody finds out afterwards what their save has done: that a sample is public now, or that a field says something else than they
chose. What others did while a page was open is told before it matters, also to who changes their mind after that.
"""
from contextlib import contextmanager
from datetime import timedelta
from itertools import product
from unittest import mock

from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from . import editing, forms, names, shown
from .models import LONG_AGO, Event, Identification, Name, Sample, Update, Vial
from .test_add_pages import ADD, ALL_OF_IT, AddPageCase
from .test_edit_pages import BEETLE, IDENTIFY, VIAL, EditPageCase
from .test_move_pages import MovePageCase
from .testing import Form, make_sample

ADD_BEETLE = "samples_add_beetle"
TODAY = timezone.now().date()
SOON, LATER, MUCH_LATER = (TODAY + timedelta(days=days) for days in (10, 20, 30))


def on(day):
    """What somebody chooses so that a vial is public from this day."""
    return {"public": "later", "public_day": day.isoformat()}


def meantime(now):
    return f"This was changed to \u201c{now}\u201d in the meantime."


class ChangeOfMindTests(EditPageCase):
    """They were told that it is something else by now, or that something else is wrong. What they choose then is a change to that."""
    def somebody_makes_it(self, sample, **changes):
        for field, value in changes.items():
            vial = Vial.objects.get(pk=sample.vial_id)
            now = getattr(vial if field in ("public_from", "number") else vial.event, field)
            editing.save_vial(vial.pk, {field: (now, value)}, self.superuser)

    def test_after_all_it_is_not_public(self):
        """The page said "No" when they opened it, and that is what they choose in the end. In between somebody chose a day."""
        sample = make_sample(vial=1, public=False)
        self.open(VIAL, sample)
        self.somebody_makes_it(sample, public_from=LATER)
        self.send(**on(MUCH_LATER))
        self.assertEqual(self.problems(), {"public_day": meantime(shown.day(LATER.isoformat()))})
        self.send(public="no")
        self.assertSaved()
        self.assertIsNone(Vial.objects.get().public_from)

    def test_after_all_it_has_no_number(self):
        pin = make_sample()
        self.open(VIAL, pin)
        self.somebody_makes_it(pin, number=12)
        self.send(numbered="this", number="13")
        self.assertEqual(self.problems(), {"number": meantime(12)})
        self.send(numbered="none")
        self.assertSaved()
        self.assertIsNone(Vial.objects.get().number)

    def test_both_wrote_the_same(self):
        """That is nothing to tell, until one of them writes again what it was when they opened the page."""
        sample = make_sample(vial=1, country="Norway", eventDate="2019")
        self.open(VIAL, sample)
        self.somebody_makes_it(sample, country="Sweden")
        self.send(country="Sweden", eventDate="last week")
        self.assertEqual(list(self.problems()), ["eventDate"])
        self.send(country="Norway", eventDate="2020")
        self.assertEqual(self.problems(), {"country": meantime("Sweden")})
        self.send()
        self.assertSaved()
        self.assertEqual((Event.objects.get().country, Event.objects.get().eventDate), ("Norway", "2020"))

    def test_the_page_came_back_and_then_somebody_changed_it(self):
        """They typed something else, and then what it was. That is not the same as if they had never touched it."""
        sample = make_sample(vial=1, country="Norway", public=False)
        for touched in (True, False):
            self.open(VIAL, sample)
            self.send(**({"country": "Sweden", "public": "yes"} if touched else {}), eventDate="last week")
            self.somebody_makes_it(sample, country="Denmark", public_from=LATER)
            self.send(country="Norway", public="no", eventDate="2019")
            if touched:
                self.assertEqual(self.problems(), {"country": meantime("Denmark"), "public": meantime(shown.day(LATER.isoformat()))})
                self.send()
            self.assertSaved()
            self.assertEqual((Event.objects.get().country, Vial.objects.get().public_from), ("Norway", None) if touched else ("Denmark", LATER))
            self.somebody_makes_it(sample, country="Norway", public_from=None, eventDate="")

    def test_what_nobody_can_read_can_stay_after_all(self):
        """The lab wrote it like this. To type it again is no change, also when they had typed something else before."""
        sample = make_sample(vial=1, eventDate="2017-06-31")
        self.open(VIAL, sample)
        self.send(eventDate="30 Jun 2017", minimumElevationInMeters="high")
        self.send(eventDate="2017-06-31", minimumElevationInMeters="30")
        self.assertSaved()
        self.assertEqual((Event.objects.get().eventDate, Event.objects.get().minimumElevationInMeters), ("2017-06-31", 30))

    def test_with_something_that_nobody_can_read(self):
        """Both things are said at once: what is wrong with it, and that it is something else by now."""
        sample = make_sample(vial=1, eventDate="2019")
        self.open(VIAL, sample)
        self.somebody_makes_it(sample, eventDate="2021-06-14")
        self.send(eventDate="last week")
        self.assertEqual(self.problems(), {"eventDate": f"Write it like 14 Jun 2017, June 2017, 2017 or 14 to 28 Jun 2017. {meantime('14 Jun 2021')}"})
        self.assertNotContains(self.page, "Or save again to keep what you wrote.")
        self.send(eventDate="2019")
        self.assertSaved()
        self.assertEqual(Event.objects.get().eventDate, "2019")

    def test_with_a_question(self):
        sample = make_sample(vial=1, country="Norway")
        self.open(VIAL, sample)
        self.somebody_makes_it(sample, country="Sweden")
        self.send(country="Freedonia")
        self.assertEqual(self.problems(), {"country": f"We do not know this country. {meantime('Sweden')}"})
        self.assertContains(self.page, "Or save again to keep what you wrote.")
        self.send()
        self.assertSaved()
        self.assertEqual(Event.objects.get().country, "Freedonia")

    def after(self, form, **typed):
        """The form that comes back when they type this in it and save, without the rest of the page."""
        fields = "".join(str(form[name]) for name in ("public", "public_day", "eventDate"))
        hidden = {f"seen-{what}": then for what, then in form.seen.items()} | {"touched": " ".join(form.changed_data) if form.is_bound else ""}
        sent = Form(HttpResponse(f'<form id="sample-form">{fields}</form>'), "sample-form").values
        return forms.VialForm(Sample.objects.get(), MultiValueDict({name: [value] for name, value in (sent | hidden | typed).items()}))

    def test_whatever_happens(self):
        """All ways in which this can go. What the vial is in the end is what they chose last."""
        sample = make_sample(vial=1, eventDate="2019")
        states = {"no": None, "yes": LONG_AGO, "soon": SOON, "later": LATER}
        chosen = {"no": {"public": "no"}, "yes": {"public": "yes"}, "soon": on(SOON), "later": on(LATER), "much later": on(MUCH_LATER)}
        for was, now, first, then, mistake in product(("no", "yes", "soon"), ("no", "yes", "later"), ("nothing", "no", "yes", "later", "much later"),
                                                      ("no", "yes", "soon", "later"), (False, True)):
            if was == now:   # nobody did anything in the meantime
                continue
            with self.subTest(was=was, now=now, first=first, then=then, mistake=mistake), transaction.atomic():
                Vial.objects.update(public_from=states[was])
                form = forms.VialForm(Sample.objects.get())
                Vial.objects.update(public_from=states[now])
                form = self.after(form, **chosen.get(first, {}), **({"eventDate": "last week"} if mistake else {}))
                if not form.is_valid():
                    form = self.after(form, **chosen[then], **({"eventDate": "2020"} if mistake else {}))
                    if not form.is_valid():   # there was more to tell
                        form = self.after(form)
                        self.assertTrue(form.is_valid())
                    form.save(self.ann)
                    day = Vial.objects.get(pk=sample.vial_id).public_from
                    self.assertEqual("no" if day is None else "yes" if day <= TODAY else day.isoformat(), chosen[then].get("public_day", chosen[then]["public"]))
                transaction.set_rollback(True)


class WhatIsInTheVialTests(AddPageCase):
    """To make a vial public is to make all beetles in it public."""
    def setUp(self):
        super().setUp()
        self.sample = make_sample(vial=8, public=False, species="Fictus minor")

    def test_the_page_says_what_is_in_it(self):
        self.open(VIAL, self.sample)
        self.assertContains(self.page, "how it is kept. In it: <i>Fictus minor</i></p>")
        for scientificName in ("Alius sp.", "", ""):
            make_sample(vial=8, scientificName=scientificName)
        editing.remove(make_sample(vial=8, scientificName="Secretus novus").pk, "Lost", self.superuser)
        self.open(VIAL, self.sample)
        self.assertContains(self.page, "In it: <i>Fictus minor</i>, <i>Alius</i> sp., not identified</p>")
        editing.identify_again(self.sample.pk, {"scientificName": "Fictus novus"}, self.superuser, name=names.typed_here("Fictus novus"))
        self.sample.identifications.create(scientificName="Secretus unus", is_current=False)
        self.open(VIAL, self.sample)
        self.assertContains(self.page, "In it: <i>Fictus novus</i>, <i>Alius</i> sp., not identified</p>")
        self.open(VIAL, make_sample(species="Fictus minor"))   # of a pin there is nothing to say
        self.assertNotContains(self.page, "In it")

    def beetles_come(self):
        """The ways in which something gets into a vial, and what the page says that it is."""
        theirs = make_sample(vial=5, public=False, scientificName="Secretus novus")
        yield "moved", lambda: editing.move(theirs.pk, 8, self.superuser), "<i>Secretus novus</i>."
        new = editing.new_beetle(self.sample.pk)
        said = {"scientificName": ("", "Secretus alter")}
        yield "added", lambda: editing.add(new, said, self.superuser, name=names.typed_here("Secretus alter")), "<i>Secretus alter</i>."
        gone = make_sample(vial=8, scientificName="Alius sp.")
        editing.remove(gone.pk, "Lost", self.superuser)
        yield "back", lambda: editing.put_back(gone.pk, self.superuser), "<i>Alius</i> sp."

    def test_a_beetle_came_in_it(self):
        for choice in ({"public": "yes"}, on(LATER)):
            for how, they_do, name in self.beetles_come():
                with self.subTest(how=how, choice=choice["public"]):
                    Vial.objects.update(public_from=None)
                    self.open(VIAL, self.sample)
                    they_do()
                    self.send(**choice, eventDate="last week")
                    self.assertEqual(self.page.status_code, 200)
                    self.assertInHTML(f"<p>In the meantime this came into the vial: {name} It will be as public as you say. Save again if that is right.</p>",
                                      self.page.content.decode())
                    self.send(eventDate="")   # they know now
                    self.assertSaved()
                    self.assertIsNotNone(Vial.objects.get(number=8).public_from)

    def test_which_is_no_trouble_for_anything_else(self):
        self.open(VIAL, self.sample)
        make_sample(vial=8)
        self.send(preparations="pinned")
        self.assertSaved()

    def test_one_with_a_number_that_is_a_part_of_another(self):
        make_sample(id=1234, vial=8)
        self.open(VIAL, self.sample)
        make_sample(id=123, vial=8)
        self.send(public="yes")
        self.assertEqual(list(self.problems()), [""])

    def test_a_request_that_does_not_say_what_was_there(self):
        """No page of ours sends this. Who does not say what they saw is told."""
        self.open(VIAL, self.sample)
        values = {name: value for name, value in Form(self.page, "sample-form").values.items() if not name.startswith("seen")}
        self.page = self.client.post(self.page.request["PATH_INFO"], values | {"public": "yes"})
        self.assertEqual(list(self.problems()), [""])

    def test_or_when_one_left(self):
        make_sample(id=99, vial=8)
        self.open(VIAL, self.sample)
        editing.move(99, None, self.superuser)
        self.send(public="yes")
        self.assertSaved()

    def test_together_with_another_vial_from_the_event(self):
        """Each of the two is told, and only once."""
        self.open(VIAL, self.sample)
        make_sample(vial=8)
        make_sample(vial=Vial.objects.create(number=9, event=self.sample.vial.event).number)
        self.send(public="yes", county="Clay")
        self.assertEqual(self.page.context["form"].non_field_errors(), [
            "2 vials are from this event now. Choose for which of them this is, and save again.",
            "In the meantime this came into the vial: not identified. It will be as public as you say. Save again if that is right."])
        self.send()
        self.assertSaved("Saved for all 2 vials of this event.")

    def test_one_of_the_two_waits_until_it_matters(self):
        """What makes no difference to what they typed is not told, and not forgotten either."""
        self.open(VIAL, self.sample)
        make_sample(vial=8)
        make_sample(vial=Vial.objects.create(number=9, event=self.sample.vial.event).number)
        self.send(county="Clay")
        self.assertEqual(self.problems(), {"": "2 vials are from this event now. Choose for which of them this is, and save again."})
        self.send(public="yes")
        self.assertEqual(list(self.problems()), [""])
        self.assertContains(self.page, "In the meantime this came into the vial: not identified.")
        self.assertFalse(Vial.objects.get(number=8).is_public)


class PutBackTests(MovePageCase):
    @contextmanager
    def somebody_is_first(self, do):
        """Whoever wants to save now has to wait until this is saved."""
        real = editing.saving

        @contextmanager
        def saving():
            with real():
                if not self.done:
                    self.done = True
                    do()
                yield

        self.done = False
        with mock.patch.object(editing, "saving", saving):
            yield

    def test_it_says_how_public_it_is_now(self):
        editing.remove(1, "Lost", self.ann)
        vial = Sample.objects.get(pk=1).vial_id
        for now, said in ((None, ""), (LONG_AGO, " It is public, like all of vial 5."), (LATER, f" It is public from {shown.day(LATER.isoformat())}, like all of vial 5.")):
            Vial.objects.filter(pk=vial).update(public_from=None if now else LONG_AGO)
            with self.somebody_is_first(lambda now=now: Vial.objects.filter(pk=vial).update(public_from=now)):
                self.assertEqual(self.put_back(), [f"Record 1 is back.{said}"])
            editing.remove(1, "Lost", self.ann)

    def test_and_the_page_is_that_of_the_vial_now(self):
        editing.remove(1, "Lost", self.ann)
        with self.somebody_is_first(lambda: Vial.objects.filter(number=5).update(number=6)):
            self.put_back()
        self.assertEqual(self.page["Location"], "/samples/vial/6/")


class WhatThePageSaysTests(AddPageCase):
    def test_nothing_about_another_vial_than_it_is_about(self):
        """The beetle is in vial 7 by now, and that one is public. The page is about vial 5."""
        sample = make_sample(vial=5, public=False)
        make_sample(vial=5, public=False)
        make_sample(vial=7)
        for name in (ADD_BEETLE, VIAL):
            self.open(name, sample)
            editing.move(sample.pk, 7, self.superuser)
            self.send(scientificName="Fictus minor", county="Clay")
            self.assertEqual(self.problems(), {"": f"Record {sample.pk} was moved in the meantime. Now it is in vial 7. Open vial 5 again."})
            self.assertNotContains(self.page, "public, like all of")
            self.assertNotContains(self.page, "page-intro")
            editing.move(sample.pk, 5, self.superuser)

    def test_who_identified_it_in_the_meantime(self):
        for said, words in (({"identifiedBy": "Ames, Bo"}, ": Ames, Bo."), ({"scientificName": "Alius sp."}, ": Alius sp."), ({"identificationRemarks": "Odd"}, "."),
                            ({"scientificName": "Alius unus", "identifiedBy": "Ames, Bo"}, ": Alius unus, Ames, Bo.")):
            for name, typed, answer in ((BEETLE, {"identificationReferences": "p. 5"}, "Save again to change that one."),
                                        (IDENTIFY, {"scientificName": "Fictus minor", "identifiedBy": "Doe, Jane"}, "Save again if yours should count.")):
                sample = make_sample(vial=1)
                self.open(name, sample)
                Identification.objects.create(sample=sample, **said)
                self.send(**typed)
                self.assertEqual(self.problems(), {"": f"It was identified in the meantime{words} {answer}"})

    def test_nobody_counted_them(self):
        """With 0 there would be no beetle, and what we pass on leaves it out. What the lab has written down stays."""
        sample = make_sample(vial=1, individualCount=0)
        self.open(BEETLE, sample)
        self.assertEqual(Form(self.page, "sample-form").values["individualCount"], "0")
        self.send(sex="1 f")
        self.assertSaved()
        self.assertEqual(Sample.objects.get().individualCount, 0)
        for typed in ("0", "-1"):
            self.open(BEETLE, make_sample(vial=2, individualCount=3))
            self.send(individualCount=typed)
            self.assertEqual(self.problems(), {"individualCount": "Leave this empty when nobody counted them."})


class HandMadeTests(AddPageCase):
    """No page of ours says that something new was there before. All that is new is looked at, whatever a request says about that."""
    def as_if_it_was_there(self, **typed):
        self.add_page()
        before = {f"initial-{name}": value for name, value in typed.items()}
        self.page = self.client.post(ADD, Form(self.page, "sample-form").values | ALL_OF_IT | typed | before)

    def test_a_number_that_is_taken(self):
        make_sample(vial=30)
        self.as_if_it_was_there(numbered="this", number="30")
        self.assertEqual(self.problems(), {"number": "Another vial has this number."})

    def test_a_name_that_is_not_in_our_list(self):
        self.as_if_it_was_there(scientificName="Ignotus novus")
        self.assertEqual(self.problems(), {"scientificName": "This name is not in our species list."})
        self.send()
        self.assertEqual(Identification.objects.get().name, Name.objects.get())

    def test_a_day_that_was(self):
        self.as_if_it_was_there(public="later", public_day="2020-01-01")
        self.assertEqual(list(self.problems()), ["public_day"])
        self.assertFalse(Update.objects.exists())
