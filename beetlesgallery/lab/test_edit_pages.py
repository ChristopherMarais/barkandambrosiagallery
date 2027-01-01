"""The pages to edit samples with: who may open them, what people type, and what the site asks them about it."""
import re
from datetime import date, timedelta
from itertools import chain
from unittest import mock

from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import conditional_escape

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, forms, shown
from .locking import BUSY, SAVE_KEY, Busy
from .models import LONG_AGO, Event, Identification, Name, Project, Sample, StoragePlace, SwitchDay, Update, Vial
from .name_views import in_list
from .testing import Form, make_sample, make_species, person

VIAL, BEETLE, IDENTIFY = "samples_edit_vial", "samples_edit_beetle", "samples_identify"
ANOTHER_WAY = "Others wrote it another way."

# Fields that are in no form, and where they come from instead
IN_NO_FORM = {
    "id", "event", "vial", "sample",                    # what belongs to what
    "first_day", "last_day",                            # from eventDate
    "decimalLatitude", "decimalLongitude",              # as "coordinates"
    "public_from",                                      # as "public" and "public_day"
    "taxon", "name", "is_current",                      # from the name, and from the order in which it was identified
    "gone_since", "entered_by", "entered_on",
}
TYPED = {   # what somebody types, and what is kept of it. The other fields keep what is typed.
    "country": ("Norway", "Norway"), "coordinates": ("60.5 N, 10.25 E", (60.5, 10.25)), "eventDate": ("14-28 Jun 2017", "2017-06-14/2017-06-28"),
    "minimumElevationInMeters": ("-3", -3), "maximumElevationInMeters": ("150", 150), "coordinateUncertaintyInMeters": ("30", 30),
    "fieldNotes": ("one line\r\nand <b>another</b>", "one line\nand <b>another</b>"), "labNotes": ("  a \"note\" & more ", "a \"note\" & more"),
    "project": ("old Survey", "Old survey"), "public": ("no", "no"), "public_day": ("", None), "numbered": ("this", "this"), "number": ("7", 7),
    "scientificName": ("Fictus minor", "Fictus minor"), "dateIdentified": ("vii.2018", "2018-07"), "individualCount": ("12", 12),
    "sex": ("3 males, 2F", "2 f, 3 m"),
    "associatedTaxa": ("  Pinus   sylvestris ", "Pinus sylvestris"), "storageLocation": ("old cabinet", "Old cabinet"),
}


class EditPageCase(PageBehaviourCase):
    SHOW_IT = re.compile(r' <a href="#record-(\d+)" class="underline hit-area">Show it</a>$')

    def setUp(self):
        super().setUp()
        self.ann = person("ann", SAMPLES_EDIT)
        self.client.force_login(self.ann)
        editing.start()

    def open(self, name, sample):
        self.page = self.client.get(reverse(name, args=[sample.pk]))
        self.assertEqual(self.page.status_code, 200)
        return self.page.context["form"]

    def send(self, **typed):
        """Type this in the form that is open now and press Save."""
        self.page = self.client.post(self.page.request["PATH_INFO"], Form(self.page, "sample-form").values | typed)
        return self.page.status_code

    def offers(self, field):
        return Form(self.page, "sample-form").offers.get(field, [])

    def take(self, field, text):
        """
        Take what a question offers. The script of the page puts it in the box; without it, a browser sends the field and then the
        button with the same name. Only "Save" saves.
        """
        self.assertIn(text, self.offers(field))
        self.send(**{field: [Form(self.page, "sample-form").values[field], text]})
        self.assertEqual((self.page.status_code, Form(self.page, "sample-form").values[field]), (200, text))

    def problems(self):
        """{a field: what the page says about it}; "" for what is about all of it."""
        self.assertEqual(self.page.status_code, 200, "it was saved")
        self.assertContains(self.page, f"Not {self.page.context['form'].done} yet.")
        found = {("" if name == "__all__" else name): list(errors) for name, errors in self.page.context["form"].errors.items()}
        for problem in chain(*found.values()):
            self.assertContains(self.page, conditional_escape(problem))
        return {name: " ".join(errors) for name, errors in found.items()}

    def told(self):
        """What the site says when something is saved, without the link to the beetle (ShowItTests in test_form_help.py)."""
        return [self.SHOW_IT.sub("", str(message)) for message in get_messages(self.page.wsgi_request)]

    def assertSaved(self, said="Saved."):
        self.assertEqual(self.page.status_code, 302, self.page.context and self.page.context["form"].errors)
        self.assertEqual(self.told(), [said])
        self.client.get(self.page["Location"])   # there they read it

    def assertSavedInOneStep(self, **typed):
        """The page makes the others wait before it looks at anything of the lab, and until all is saved."""
        with CaptureQueriesContext(connection) as queries:
            self.send(**typed)
        self.assertEqual(self.page.status_code, 302, self.page.context and self.page.context["form"].errors)
        asked = [query["sql"] for query in queries]
        they_wait = next(n for n, sql in enumerate(asked) if f"pg_advisory_xact_lock({SAVE_KEY})" in sql)
        step = next(sql for sql in reversed(asked[:they_wait]) if sql.startswith("SAVEPOINT")).split()[-1]
        about_the_lab = [n for n, sql in enumerate(asked) if '"lab_' in sql and '"lab_switchday"' not in sql]
        saved = [n for n in about_the_lab if asked[n].startswith(("INSERT", "UPDATE"))]
        self.assertLess(they_wait, about_the_lab[0])
        self.assertLess(about_the_lab[0], saved[0])
        self.assertLess(saved[-1], asked.index(f"RELEASE SAVEPOINT {step}"))


class AccessTests(EditPageCase):
    def test_only_for_people_who_may_edit(self):
        sample = make_sample(vial=1, country="Norway", species="Fictus minor")
        pages = [reverse(name, args=[sample.pk]) for name in (VIAL, BEETLE, IDENTIFY)] + [reverse("samples_written") + "?field=country"]
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.get(page))
        for user in (self.user, self.staff, person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE), person("loader", SAMPLES_LOAD)):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 403, (user, page))
                self.assertIn(self.client.post(page, {"country": "Sweden", "sex": "1 f"}).status_code, (403, 405))
        for user in (self.ann, self.superuser):
            self.client.force_login(user)
            for page in pages:
                answer = self.client.get(page)
                self.assertEqual(answer.status_code, 200, (user, page))
                self.assertIn("no-store", answer["Cache-Control"])
        self.assertFalse(Update.objects.exists())

    def test_the_buttons_are_only_there_for_them(self):
        make_sample(vial=1, species="Fictus minor")
        for user, there in ((self.ann, True), (self.superuser, True), (person("lab", SAMPLES_PRIVATE), False), (person("reader", SAMPLES_BROWSE), False)):
            self.client.force_login(user)
            page = self.client.get(reverse("samples_vial", args=[1]))
            for button in ("edit-event", "edit-vial", "edit-beetle"):
                self.assertEqual(f'data-testid="{button}"' in page.content.decode(), there, (user, button))

    def test_before_the_switch_day(self):
        """What is written about a sample can be corrected. But the lab gives the numbers, so there is nothing to type one in."""
        editing.go_back()
        sample = make_sample(vial=1, sex="1 m", species="Alius unus")
        make_species("Fictus minor")
        page = self.client.get(reverse("samples_vial", args=[1]))
        for name in (VIAL, BEETLE, IDENTIFY):
            self.assertContains(page, reverse(name, args=[sample.pk]))
        self.assertNotContains(page, 'data-testid="add"')
        for name, typed in ((VIAL, {"country": "Norway"}), (BEETLE, {"sex": "1 f"}), (IDENTIFY, {"scientificName": "Fictus minor", "identifiedBy": "Roe, Rick"})):
            self.open(name, sample)
            self.assertFalse({"numbered", "number"} & self.page.context["form"].fields.keys())
            self.send(**typed)
            self.assertSaved()
        now = Sample.objects.select_related("vial__event").get()
        self.assertEqual((now.vial.number, now.vial.event.country, now.sex, now.current.scientificName), (1, "Norway", "1 f", "Fictus minor"))

    def test_a_record_that_is_not_there(self):
        for number in (5, 2 ** 40):
            for name in (VIAL, BEETLE, IDENTIFY):
                self.assertEqual(self.client.get(reverse(name, args=[number])).status_code, 404)

    def test_a_pin_has_no_vial_number(self):
        pin = make_sample(vial=None)
        self.open(VIAL, pin)
        self.assertContains(self.page, f"Edit record {pin.pk}")
        self.send(country="Norway")
        self.assertRedirects(self.page, reverse("samples_record", args=[pin.pk]))


class EveryFieldTests(EditPageCase):
    def fields(self, form):
        return [name for _, *some in form.sections for name in " ".join(some).split()]

    def test_every_field_of_the_tables_has_a_place(self):
        """A new field goes in a form, or gets a reason why not."""
        there = {field.name for model in (Event, Vial, Sample, Identification) for field in model._meta.concrete_fields}
        shown = {*self.fields(forms.VialForm), *self.fields(forms.BeetleForm)}
        self.assertEqual(there - shown, IN_NO_FORM)
        self.assertEqual(shown - there, {"coordinates", "public", "public_day", "numbered"})
        self.assertLessEqual(set(self.fields(forms.IdentificationForm)), shown)

    def test_all_can_be_filled_in_and_made_empty_again(self):
        Project.objects.create(name="Old survey")
        StoragePlace.objects.create(name="Old cabinet")
        minor = make_species("Fictus minor")
        sample = make_sample(vial=1, public=False)
        for page, form in ((VIAL, forms.VialForm), (BEETLE, forms.BeetleForm)):
            typed = {name: TYPED.get(name, (f"New {name}",) * 2) for name in self.fields(form)}
            self.open(page, sample)
            self.send(**{name: text for name, (text, _) in typed.items()})
            self.assertSaved()
            now = self.open(page, Sample.objects.get())
            for name, (_, kept) in typed.items():
                self.assertEqual(getattr(now.initial[name], "name", now.initial[name]), kept, name)
            self.send()   # what the page shows is what is there, in every field
            self.assertSaved("There was nothing to save.")
            self.assertEqual(self.client.get(self.page["Location"]).status_code, 200)
        self.assertEqual((Identification.objects.get().taxon, Update.objects.count()), (minor, 2))
        for page, form in ((VIAL, forms.VialForm), (BEETLE, forms.BeetleForm)):
            self.open(page, sample)
            nothing = {"public": "no", "numbered": "none"} if page == VIAL else {}
            self.send(**{name: nothing.get(name, "") for name in self.fields(form)})
            self.assertSaved()
            self.assertEqual({name: value for name, value in self.open(page, Sample.objects.get()).initial.items() if value not in ("", None)}, nothing)
        self.assertEqual(Update.objects.count(), 4)

    def test_what_nobody_touched_is_not_in_the_way(self):
        """The lab has values that nobody could type here now. They stay as they are."""
        odd = {"country": "Norway?", "minimumElevationInMeters": 90_000, "maximumElevationInMeters": 5, "eventDate": "1600"}
        sample = make_sample(vial=1, individualCount=0, dateIdentified="1599", species="Fictus minor", **odd)
        self.open(VIAL, sample)
        self.send(county="Clay")
        self.assertSaved()
        self.open(BEETLE, sample)
        self.send(sex="1 f")
        self.assertSaved()
        event = Event.objects.get()
        self.assertEqual({name: getattr(event, name) for name in odd} | {"county": event.county}, odd | {"county": "Clay"})
        self.assertEqual([update.values for update in Update.objects.order_by("id")], [{"county": ["", "Clay"]}, {"sex": ["", "1 f"]}])

    def test_nothing_in_a_field_becomes_part_of_the_page(self):
        bad = "\"><script>alert('x')</script>"
        sample = make_sample(vial=1, country=bad, project=bad, fieldNotes=f"</textarea>{bad}", scientificName=bad)
        for page in (VIAL, BEETLE):
            self.open(page, sample)
            self.assertNotContains(self.page, "<script>alert")
        self.open(VIAL, sample)
        self.send(project=f"New {bad}", country=f"New {bad}", eventDate=bad)
        self.assertEqual(set(self.problems()), {"project", "country", "eventDate"})
        self.assertNotContains(self.page, "<script>alert")


class MistakesTests(EditPageCase):
    """What cannot be right is not saved, however often somebody tries."""
    def test_what_cannot_be_read(self):
        sample = make_sample(vial=1, country="Norway")
        self.open(VIAL, sample)
        soon = timezone.localdate() + timedelta(days=40)
        for field, text, said in (
                ("eventDate", "last week", "Write it like 14 Jun 2017, Jun 2017 or 14-28 Jun 2017."), ("eventDate", f"{soon:%Y-%m-%d}", "That day is still to come."),
                ("eventDate", "28 to 14 Jun 2017", "The last day is before the first."), ("coordinates", "103.715, 30.257", "The latitude comes first."),
                ("eventDate", "6/7/2017", "This can be more than one day."), ("eventDate", "14 Jun 17", "Write the whole year."), ("eventDate", "31 Jun 2017", "There is no such day."),
                ("eventDate", "1017", "That is too long ago."), ("coordinates", "somewhere", "Write it like 29.6516, -82.3248 or 29°39'06\"N 82°19'29\"W."),
                ("minimumElevationInMeters", "a lot", "Write a whole number."), ("minimumElevationInMeters", "9001", "Write a number from -500 to 9\u202f000."),
                ("coordinateUncertaintyInMeters", "-1", "Write a number from 0 to 9\u202f999\u202f999."), ("project", "x" * 256, "That is too long for a name.")):
            with self.subTest(field=field, text=text):
                self.open(VIAL, sample)
                for _ in range(2):
                    self.send(**{field: text}, county="Clay")
                    problems = self.page.context["form"].errors
                    self.assertEqual(list(problems), [field])
                    self.assertIn(said, problems[field][0])
                self.assertEqual(Form(self.page, "sample-form").values["county"], "Clay")   # what else they typed is still there
        self.assertFalse(Update.objects.exists())

    def test_it_says_which_field_and_opens_the_part_it_is_in(self):
        self.open(VIAL, make_sample(vial=1))
        self.assertNotContains(self.page, " open data-testid=\"rarely\"")
        self.send(coordinateUncertaintyInMeters="far")
        self.assertContains(self.page, " open data-testid=\"rarely\"", count=1)
        self.assertContains(self.page, 'aria-invalid="true"', count=1)
        self.assertRegex(self.page.content.decode(), r'<input type="text" name="coordinateUncertaintyInMeters"[^>]* '
                                                     r'aria-describedby="id_coordinateUncertaintyInMeters_error"')
        self.assertContains(self.page, ' id="id_coordinateUncertaintyInMeters_error"', count=1)

    def test_the_highest_elevation_is_not_the_lowest(self):
        self.open(VIAL, make_sample(vial=1, minimumElevationInMeters=100))
        self.send(maximumElevationInMeters="90")
        self.assertEqual(self.problems(), {"maximumElevationInMeters": "This is lower than the elevation."})
        self.send(maximumElevationInMeters="100")
        self.assertSaved()


class QuestionsTests(EditPageCase):
    """What looks like a mistake is asked about once. To save again is the answer that it is right."""
    def test_an_offer_is_no_answer_to_the_other_questions(self):
        for number in (1, 2, 3):
            make_sample(vial=number, locality="Old Milltown", stateProvince="Clayton")
        sample = make_sample(vial=4, minimumElevationInMeters=5)
        self.open(VIAL, sample)
        self.send(locality="Old Miltown", stateProvince="Claytonn", minimumElevationInMeters="high")
        self.take("locality", "Old Milltown")
        self.assertEqual(self.problems(), {"stateProvince": ANOTHER_WAY, "minimumElevationInMeters": "Write a whole number."})
        self.send(minimumElevationInMeters="6")   # that is one
        self.assertSaved()
        event = Vial.objects.get(number=4).event
        self.assertEqual((event.locality, event.stateProvince, event.minimumElevationInMeters), ("Old Milltown", "Claytonn", 6))
        self.open(VIAL, sample)
        self.send(locality="Old Miltown", stateProvince="Claytom")
        self.take("locality", "Old Milltown")
        self.take("stateProvince", "Clayton")
        self.assertEqual(self.problems(), {"": "Save again if all is right now."})
        self.send()
        self.assertSaved()
        event.refresh_from_db()
        self.assertEqual((event.locality, event.stateProvince), ("Old Milltown", "Clayton"))

    def test_nor_to_what_happened_in_the_meantime(self):
        make_sample(vial=1, country="Norway")
        sample = make_sample(vial=2, county="Clay")
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"county": ("Clay", "Lake")}, self.superuser)
        self.send(country="Norwya", county="Levy")
        self.assertEqual(self.problems(), {"country": "We do not know this country.", "county": "This was changed to \u201cLake\u201d in the meantime."})
        self.take("country", "Norway")
        self.assertFalse(Update.objects.filter(values__has_key="country").exists())

    def places(self, country, *coordinates):
        for latitude, longitude in coordinates:
            make_sample(country=country, decimalLatitude=latitude, decimalLongitude=longitude)

    def test_a_country_that_is_written_another_way_here(self):
        make_sample(vial=1, country="United States")
        sample = make_sample(vial=2)
        self.open(VIAL, sample)
        self.send(country="USA", county="Clay")
        self.assertEqual((self.problems(), self.offers("country")), ({"country": "Here it is written another way."}, ["United States"]))
        self.take("country", "United States")
        self.send()
        self.assertSaved()
        event = Vial.objects.get(number=2).event
        self.assertEqual((event.country, event.county), ("United States", "Clay"))
        self.open(VIAL, sample)
        self.send(country="USA")
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get(number=2).event.country, "USA")

    def test_a_country_that_we_do_not_know(self):
        make_sample(vial=1, country="Freedonia")
        self.open(VIAL, make_sample(vial=2))
        self.send(country="Norwya")
        self.assertEqual((self.problems(), self.offers("country")), ({"country": "We do not know this country."}, []))
        self.send(country="Nrway")   # another one is another question
        self.assertEqual(self.problems(), {"country": "We do not know this country."})
        self.send(country="Norway")   # nobody wrote that before, but it is one
        self.assertSaved()
        self.open(VIAL, make_sample(vial=3))
        self.send(country="Freedonia")   # somebody did
        self.assertSaved()
        self.open(VIAL, make_sample(vial=4))
        self.send(country="Norwya")   # and one that is known is offered, unlike Freedonia for "Freedonya"
        self.assertEqual(self.offers("country"), ["Norway"])
        self.send(country="Freedonya")
        self.assertEqual((self.problems(), self.offers("country")), ({"country": "We do not know this country."}, []))
        for number in (5, 6, 7):
            make_sample(vial=number, country="Norway")
        self.send(country="Norwayy")   # it is said once
        self.assertEqual((self.problems(), self.offers("country")), ({"country": "We do not know this country."}, ["Norway"]))

    def test_a_word_that_is_almost_what_others_wrote(self):
        """A typing mistake: who looks for the samples from Old Milltown does not find it."""
        for number in (1, 2, 3):
            make_sample(vial=number, locality="Old Milltown", stateProvince="Plot 1", recordedBy="Doe, Jane")
        for number in (4, 5):
            make_sample(vial=number, county="Clayton")
        sample = make_sample(vial=6)
        self.open(VIAL, sample)
        self.send(locality="Old Miltown", recordedBy="Doe, Janne")
        self.assertEqual(self.problems(), dict.fromkeys(("locality", "recordedBy"), ANOTHER_WAY))
        self.assertEqual((self.offers("locality"), self.offers("recordedBy")), (["Old Milltown"], ["Doe, Jane"]))
        self.take("locality", "Old Milltown")   # the one is a mistake, and the other is somebody else
        self.send()
        self.assertSaved()
        event = Vial.objects.get(number=6).event
        self.assertEqual((event.locality, event.recordedBy), ("Old Milltown", "Doe, Janne"))
        for number in (70, 71):   # a mistake can be made twice
            self.open(VIAL, make_sample(vial=number))
            self.send(recordedBy="Doe, Janne")
            self.assertEqual((self.problems(), self.offers("recordedBy")), ({"recordedBy": ANOTHER_WAY}, ["Doe, Jane"]))
            self.send()
            self.assertSaved()
        self.open(VIAL, make_sample(vial=7))
        self.send(recordedBy="Doe, Janne")   # but what is there three times is no mistake
        self.assertSaved()
        for number in (8, 9, 10):
            make_sample(vial=number, stateProvince="North Carolina")
            make_sample(vial=number + 10, locality="Old Mill road, plot 1")
        for field, text in (("stateProvince", "Plot 2"), ("locality", "Old Mill road, plot 2"), ("county", "Claytown"), ("stateProvince", "South Carolina")):
            with self.subTest(field=field, text=text):   # another number, not written often, not that much alike
                self.open(VIAL, make_sample(vial=None))
                self.send(**{field: text})
                self.assertSaved()

    def test_a_word_that_was_there_already_is_not_asked_about(self):
        for number in (1, 2, 3):
            make_sample(vial=number, locality="Old Milltown")
        sample = make_sample(vial=4, locality="Old Miltown")
        self.open(VIAL, sample)
        self.send(county="Clay")
        self.assertSaved()
        self.open(VIAL, sample)
        self.send(locality="old Miltown")   # and capitals are no other word
        self.assertSaved()

    def test_a_place_that_is_not_in_the_country(self):
        """Also when it is the first one from there."""
        sample = make_sample(vial=1)
        for country, typed, instead in (("Chile", "33.5, 70.5", ["-33.5, -70.5"]), ("United States", "29.65, 82.32", ["29.65, -82.32"]),
                                        ("United States", "-82.32, 29.65", ["29.65, -82.32"]), ("Norway", "10.5, 60.5", ["60.5, 10.5"]),
                                        ("Russia", "-30, 120", ["30.0, 120.0"]),   # and not 120, -30: that is no place
                                        ("United States", "33.71, 14.36", []), ("United States", "84.57, -81.44", [])):
            with self.subTest(country=country, typed=typed):
                self.open(VIAL, sample)
                self.send(country=country, coordinates=typed)
                self.assertEqual((self.problems(), self.offers("coordinates")), ({"coordinates": f"That does not look like a place in {country}."}, instead))
        self.send()   # they know better
        self.assertSaved()

    def test_a_place_at_the_edge_of_a_large_country(self):
        for number, (country, typed) in enumerate((("China", "53.5, 123.3"), ("China", "18.2, 109.5"), ("Brazil", "5.2, -60.2"), ("Russia", "66.1, -169.7"),
                                                   ("United States", "19.1, -155.7"), ("United States", "71.3, -156.8"), ("India", "8.1, 77.5"),
                                                   ("Freedonia", "0, 0")), 1):
            with self.subTest(country=country, typed=typed):
                self.open(VIAL, make_sample(vial=number, country=country))
                self.send(coordinates=typed)
                self.assertSaved()

    def test_coordinates_that_lost_their_minus_sign_or_are_the_other_way_round(self):
        self.places("Chile", (-33.5, -70.5), (-34, -71), (-33, -70))
        sample = make_sample(vial=1)
        for typed in ("33.5, -70.5", "-33.5, 70.5", "33.5, 70.5", "-70.5, -33.5"):
            with self.subTest(typed=typed):
                self.open(VIAL, sample)
                self.send(country="Chile", coordinates=typed)
                self.assertEqual((self.problems(), self.offers("coordinates")),
                                 ({"coordinates": "That does not look like a place in Chile."}, ["-33.5, -70.5"]))
        self.take("coordinates", "-33.5, -70.5")
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get(number=1).event.coordinates, (-33.5, -70.5))

    def test_a_sign_that_makes_a_small_difference(self):
        """Near the equator only the other places tell."""
        self.places("Ecuador", (-2, -79), (-2.5, -79.5))
        self.open(VIAL, make_sample(vial=1))
        self.send(country="Ecuador", coordinates="2.2, -79.2")
        self.assertEqual((list(self.problems()), self.offers("coordinates")), (["coordinates"], ["-2.2, -79.2"]))
        self.places("Ecuador", (0.5, -79))
        self.open(VIAL, make_sample(vial=2))
        self.send(country="Ecuador", coordinates="0.4, -79.1")   # as many of the others are near this place as near the one in the south
        self.assertSaved()

    def test_only_the_others_in_the_same_country_say_where_it_is(self):
        self.places("Freedonia", (10, 20), (10.5, 20.5))
        self.places("Sylvania", (-10, 20), (-10, 21), (-10.5, 20.5))
        self.open(VIAL, make_sample(vial=1))
        self.send(country="Freedonia", coordinates="-10, 20")
        self.assertEqual((list(self.problems()), self.offers("coordinates")), (["coordinates"], ["10.0, 20.0"]))

    def test_a_place_far_from_the_others_is_only_asked_about_when_it_can_be_that_mistake(self):
        self.places("Chile", (-33.5, -70.5))
        sample = make_sample(vial=1)
        for country, typed in (("Chile", "-53, -71"), ("Chile", "-33, -71"), ("", "33.5, 70.5")):
            self.open(VIAL, sample)
            self.send(country=country, coordinates=typed)
            self.assertSaved()
        self.open(VIAL, sample)
        self.send(country="Chile")   # the country is what makes it one
        self.assertEqual(list(self.problems()), ["coordinates"])
        self.send()
        self.assertSaved()
        self.open(VIAL, sample)
        self.send(county="Clay")   # and once answered nobody asks again
        self.assertSaved()

    def test_its_own_place_is_not_one_of_the_others(self):
        """Or a vial with a wrong place would show by itself that the place is right."""
        self.places("Chile", (-33.5, -70.5))
        self.open(VIAL, make_sample(vial=1, country="Chile", decimalLatitude=33.5, decimalLongitude=70.5))
        self.send(coordinates="33.6, 70.6")
        self.assertEqual((list(self.problems()), self.offers("coordinates")), (["coordinates"], ["-33.6, -70.6"]))

    def test_a_project_that_is_not_there_yet(self):
        make_sample(vial=1, project="Old survey")
        sample = make_sample(vial=2)
        self.open(VIAL, sample)
        self.send(project="old  survey")
        self.assertSaved()
        self.open(VIAL, sample)
        self.send(project="New survey")
        self.assertEqual(self.problems(), {"project": "There is no project with this name yet."})
        self.assertEqual(Project.objects.count(), 1)
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get(number=2).project.name, "New survey")
        self.open(VIAL, sample)
        self.send(project="New surveys")   # one that is almost called this is enough
        self.assertEqual(self.offers("project"), ["New survey"])

    def test_a_name_that_is_not_in_our_list(self):
        minor = make_species("Fictus minor", scientific_name_authority="Nobody, 1900")
        sample = make_sample(vial=1)
        self.open(BEETLE, sample)
        self.send(scientificName="Fictus minorr", identifiedBy="Doe, Jane")
        self.assertEqual((self.problems(), self.offers("scientificName")),
                         ({"scientificName": "This name is not in our species list."}, ["Fictus minor Nobody, 1900"]))
        self.assertContains(self.page, "<i>Fictus minor</i>")
        self.assertFalse(Name.objects.exists())
        self.take("scientificName", "Fictus minor Nobody, 1900")
        self.send()
        self.assertSaved()
        said = Identification.objects.get()
        self.assertEqual((said.taxon, said.scientificName, said.identifiedBy), (minor, "Fictus minor Nobody, 1900", "Doe, Jane"))
        self.open(BEETLE, sample)
        self.send(scientificName="Fictus novus")
        self.send()   # it stays, and waits for somebody to decide
        self.assertSaved()
        self.assertEqual((Identification.objects.get().taxon, Name.objects.get(name="Fictus novus").taxon), (None, None))
        self.assertEqual([name.name for name in in_list("decide")], ["Fictus novus"])
        self.open(BEETLE, make_sample(vial=2))
        self.send(scientificName="Fictus novus")   # that it is not in our list is known by now
        self.assertSaved()
        for number in (3, 4):
            self.open(BEETLE, make_sample(vial=number))
            self.send(scientificName="Fictus minorr")   # but this may still be a mistake
            self.assertEqual(self.offers("scientificName"), ["Fictus minor Nobody, 1900"])
            self.send()
            self.assertSaved()

    def test_a_name_that_somebody_decided_about_is_no_question_any_more(self):
        looks_like = [make_species("Fictus minor").valid_species_id]
        for name, candidates in (("Fictus novus", []), ("Fictus minorr", looks_like)):   # they said that it is not in our list
            Name.objects.create(name=name, candidates=candidates, decided_at=timezone.now(), decided_by=self.superuser)
            self.open(BEETLE, make_sample(vial=1))
            self.send(scientificName=name)
            self.assertSaved()

    def test_identified_before_it_was_collected(self):
        sample = make_sample(vial=1, eventDate="2017-06-14/2017-06-28", species="Fictus minor")
        self.open(BEETLE, sample)
        self.send(dateIdentified="13 Jun 2017")
        self.assertEqual(self.problems(), {"dateIdentified": "That is before it was collected: 14 Jun 2017 to 28 Jun 2017."})
        for when in ("Jun 2017", "2017", "14 Jun 2017", ""):   # all of these can be right
            self.open(BEETLE, sample)
            self.send(dateIdentified=when)
            self.assertEqual(self.page.status_code, 302, when)
        self.open(BEETLE, sample)
        self.send(dateIdentified="2016")
        self.send()
        self.assertSaved()
        self.open(BEETLE, make_sample(vial=2))   # nobody knows when it was collected
        self.send(dateIdentified="2016")
        self.assertSaved()

    def test_more_females_and_males_than_beetles(self):
        sample = make_sample(vial=1)
        for count, sex, read, together in (("2", "1 f, 2 m", "1 f, 2 m", 3), ("1", "1m 1f", "1 f, 1 m", 2), ("7", "8 females", "8 f", 8)):
            with self.subTest(sex=sex):
                self.open(BEETLE, sample)
                self.send(individualCount=count, sex=sex)
                self.assertEqual(self.problems(), {"individualCount": f"\u201c{read}\u201d makes {together}."})
        self.send()
        self.assertSaved()
        for there, typed in (({"individualCount": 2}, {"sex": "3 f"}), ({"sex": "3 f"}, {"individualCount": "2"})):   # only one of the two is typed
            self.open(BEETLE, make_sample(vial=20, **there))
            self.send(**typed)
            self.assertEqual(self.problems(), {"individualCount": "\u201c3 f\u201d makes 3."})
        self.open(BEETLE, make_sample(vial=21, individualCount=2, sex="3 f"))
        self.send(occurrenceRemarks="Seen")   # or neither of them
        self.assertSaved()
        for number, (count, sex) in enumerate((("3", "1 f, 2 m"), ("9", "1 f, 2 m"), ("", "1 f"), ("4", "")), 2):
            with self.subTest(count=count, sex=sex):   # of some nobody looked
                self.open(BEETLE, make_sample(vial=number))
                self.send(individualCount=count, sex=sex, identificationRemarks="seen")
                self.assertSaved()

    def test_what_others_wrote_is_spelled_the_same_way(self):
        for number in (1, 2):
            make_sample(vial=number, preparations="Ethanol 95%", recordedBy="Doe, Jane")
        make_sample(vial=3, preparations="ETHANOL 95%")
        sample = make_sample(vial=4, recordedBy="doe, jane")
        self.open(VIAL, sample)
        self.send(preparations="ethanol95%", recordedBy="DOE, Jane")   # they correct the capitals themselves: that is theirs to say
        self.assertSaved()
        vial = Vial.objects.get(number=4)
        self.assertEqual((vial.preparations, vial.event.recordedBy), ("Ethanol 95%", "DOE, Jane"))


    def test_a_sex_that_nobody_can_read(self):
        for number, sex in enumerate(("f?", "2 f, 9 larvae", "both"), 1):
            self.open(BEETLE, make_sample(vial=number))
            self.send(sex=sex)
            self.assertEqual(self.problems(), {"sex": "Write it like 1 f, 2 m."})
            self.send()
            self.assertSaved()
            self.assertEqual(Sample.objects.get(vial__number=number).sex, sex)


class PublicTests(EditPageCase):
    def public_from(self):
        return Vial.objects.get().public_from

    def test_yes_and_no(self):
        sample = make_sample(vial=1, public=False)
        self.open(VIAL, sample)
        self.send(public="yes")
        self.assertSaved()
        self.assertEqual(self.public_from(), timezone.now().date())
        self.assertTrue(Vial.objects.get().is_public)
        self.open(VIAL, sample)
        self.send(public="no")
        self.assertSaved()
        self.assertIsNone(self.public_from())

    def test_from_a_later_day(self):
        sample, later = make_sample(vial=1), timezone.now().date() + timedelta(days=90)
        self.open(VIAL, sample)
        self.send(public="later")
        self.assertEqual(self.problems(), {"public_day": "Choose the day."})
        self.send(public_day=later.isoformat())
        self.assertSaved()
        self.assertEqual(self.public_from(), later)
        self.assertEqual(self.open(VIAL, sample).initial["public"], "later")
        self.send()
        self.assertSaved("There was nothing to save.")
        self.open(VIAL, sample)
        self.send(public_day=(later + timedelta(days=1)).isoformat())
        self.assertSaved()
        self.assertEqual(self.public_from(), later + timedelta(days=1))
        self.open(VIAL, sample)
        self.send(public="yes")   # the day that is still in the form says nothing then
        self.assertSaved()
        self.assertTrue(Vial.objects.get().is_public)

    def test_what_is_public_already_stays_so_from_the_same_day(self):
        sample = make_sample(vial=1, public_from=date(2020, 5, 6))
        self.open(VIAL, sample)
        self.send(county="Clay")
        self.assertEqual(self.public_from(), date(2020, 5, 6))
        self.assertEqual(Update.objects.get().values, {"county": ["", "Clay"]})

    def test_somebody_else_made_it_public_in_the_meantime(self):
        """Then both want the same, and it stays public from the day that the first one gave it."""
        sample = make_sample(vial=1, public=False)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"public_from": (None, date(2020, 5, 6))}, self.superuser)
        self.send(public="yes")
        self.assertSaved("There was nothing to save.")
        self.assertEqual(self.public_from(), date(2020, 5, 6))

    def test_somebody_else_took_it_back_in_the_meantime(self):
        """An open page that says "Yes" does not make it public again, when all that somebody changed there is the county."""
        sample = make_sample(vial=1)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"public_from": (LONG_AGO, None)}, self.superuser)
        self.send(county="Clay")
        self.assertSaved()
        self.assertIsNone(self.public_from())


class OneEventManyVialsTests(EditPageCase):
    def setUp(self):
        super().setUp()
        self.sample = make_sample(vial=1, country="Norway")
        for number in (2, 3):
            make_sample(vial=Vial.objects.create(number=number, event=self.sample.vial.event).number)

    def countries(self):
        return dict(Vial.objects.values_list("number", "event__country"))

    def test_for_all_of_them(self):
        self.open(VIAL, self.sample)
        self.assertContains(self.page, "3 vials are from this event.")
        self.send(country="Sweden", preparations="pinned")
        self.assertSaved("Saved for all 3 vials of this event.")
        self.assertEqual(self.countries(), {1: "Sweden", 2: "Sweden", 3: "Sweden"})
        self.assertEqual(Vial.objects.filter(preparations="pinned").count(), 1)
        self.open(VIAL, self.sample)
        self.send(preparations="on a slide")
        self.assertSaved()

    def test_or_only_for_this_one(self):
        self.open(VIAL, self.sample)
        self.send(country="Sweden", eventDate="last week", only="this")
        self.assertEqual(Form(self.page, "sample-form").values["only"], "this")   # what they chose is still there
        self.send(eventDate="2017")
        self.assertSaved()
        self.assertEqual(self.countries(), {1: "Sweden", 2: "Norway", 3: "Norway"})

    def test_there_is_nothing_to_choose_for_a_vial_alone(self):
        self.open(VIAL, make_sample(vial=9))
        self.assertNotContains(self.page, 'name="only"')


class TwoPeopleTests(EditPageCase):
    def test_the_same_field(self):
        sample = make_sample(vial=1, country="Norway", eventDate="2017", public=False)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"country": ("Norway", "Sweden"), "eventDate": ("2017", ""), "public_from": (None, LONG_AGO)}, self.superuser)
        self.send(country="Finland", eventDate="2018", public="later", public_day="2050-01-01")
        self.assertEqual(self.problems(), {
            "country": "This was changed to “Sweden” in the meantime.", "eventDate": "This was made empty in the meantime.",
            "public": "This was changed to “Yes” in the meantime."})
        self.assertEqual(Vial.objects.get().event.country, "Sweden")
        self.send()   # now they know
        self.assertSaved()
        vial = Vial.objects.get()
        self.assertEqual((vial.event.country, vial.event.eventDate, vial.public_from), ("Finland", "2018", date(2050, 1, 1)))
        self.assertEqual(Update.objects.latest("id").values["country"], ["Sweden", "Finland"])

    def test_the_same_change_or_another_field(self):
        sample = make_sample(vial=1, country="Norway")
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"country": ("Norway", "Sweden"), "stateProvince": ("", "Scania")}, self.superuser)
        self.send(country="Sweden", county="Clay")
        self.assertSaved()
        event = Event.objects.get()
        self.assertEqual((event.country, event.stateProvince, event.county), ("Sweden", "Scania", "Clay"))


class IdentifyAgainTests(EditPageCase):
    def setUp(self):
        super().setUp()
        make_species("Fictus minor")
        self.sample = make_sample(vial=1, species="Alius unus", identifiedBy="Doe, Jane", dateIdentified="2019")

    def test_it_counts_and_the_one_before_stays(self):
        form = self.open(IDENTIFY, self.sample)
        self.assertEqual(form["dateIdentified"].value(), shown.day(timezone.localdate().isoformat()))
        self.send(scientificName="", identifiedBy="")
        self.assertEqual(set(self.problems()), {"scientificName", "identifiedBy"})
        self.send(scientificName="Fictus minor", identifiedBy="Roe, Rick")
        self.assertSaved()
        page = self.client.get(reverse("samples_vial", args=[1]))
        self.assertContains(page, 'data-testid="earlier"')
        self.assertEqual([said["said"].scientificName for said in page.context["beetles"][0]["before"]], ["Alius unus"])
        now = Sample.objects.get().current
        self.assertEqual((now.scientificName, now.identifiedBy, now.dateIdentified), ("Fictus minor", "Roe, Rick", timezone.localdate().isoformat()))

    def test_the_first_time(self):
        self.open(IDENTIFY, make_sample(id=9, vial=2))
        self.send(scientificName="Fictus minor", identifiedBy="Roe, Rick")
        self.assertSaved()

    def test_somebody_else_did_so_in_the_meantime(self):
        self.open(IDENTIFY, self.sample)
        editing.identify_again(self.sample.pk, {"scientificName": "Fictus minor", "identifiedBy": "Ames, Bo"}, self.superuser,
                               name=Name(name="Fictus minor"))
        self.send(scientificName="Fictus novus", identifiedBy="Roe, Rick")
        problems = self.problems()
        self.assertEqual(problems[""], "It was identified in the meantime: Fictus minor, Ames, Bo. Save again if yours should count.")
        self.assertEqual(set(problems), {"", "scientificName"})
        self.assertEqual(Identification.objects.count(), 2)
        self.send()
        self.assertSaved()
        self.assertEqual((Sample.objects.get().current.identifiedBy, Identification.objects.count()), ("Roe, Rick", 3))


class WrittenBeforeTests(EditPageCase):
    def written(self, field):
        return self.client.get(reverse("samples_written"), {"field": field})

    def test_the_most_used_first(self):
        for number, county in enumerate(("Clay", "Mud", "Mud", "", "Ash")):
            make_sample(vial=number + 1, county=county, project="b survey" if number else "A survey")
        self.assertEqual(self.written("county").json(), ["Mud", "Ash", "Clay"])
        self.assertEqual(self.written("project").json(), ["A survey", "b survey"])
        self.open(VIAL, Sample.objects.first())
        self.assertContains(self.page, 'list="written-county"')
        self.assertContains(self.page, '<datalist id="written-county">')

    def test_only_for_what_people_write_again_and_again(self):
        for field in ("labNotes", "fieldNotes", "scientificName", "id", "password", "", "event__county"):
            self.assertEqual(self.written(field).status_code, 400, field)


class SwitchDayTests(EditPageCase):
    def setUp(self):
        super().setUp()
        editing.go_back()
        self.client.force_login(self.superuser)

    def switch(self, **data):
        answer = self.client.post(reverse("samples_switch_day"), data)
        self.assertRedirects(answer, reverse("samples_data"))
        return [str(message) for message in get_messages(answer.wsgi_request)]

    def test_only_a_superuser_decides_it(self):
        everything = person("boss-of-samples", SAMPLES_EDIT, SAMPLES_LOAD)
        for user in (everything, self.staff):
            self.client.force_login(user)
            self.assertNotEqual(self.client.post(reverse("samples_switch_day")).status_code, 200)
            self.assertFalse(editing.entered_here())
        self.client.force_login(everything)
        self.assertNotContains(self.client.get(reverse("samples_data")), 'data-testid="open-switch-day"')
        self.assertNotContains(self.client.get(reverse("samples_data")), 'id="modal-switch-day"')
        self.client.force_login(self.superuser)
        self.assertContains(self.client.get(reverse("samples_data")), 'id="modal-switch-day"')
        self.assertEqual(self.client.get(reverse("samples_switch_day")).status_code, 405)
        self.assertFalse(editing.entered_here())

    def test_it_begins_and_can_be_undone_while_nobody_has_added_anything(self):
        self.assertEqual(self.switch(), ["Samples are entered here from now on."])
        self.assertEqual(SwitchDay.objects.get().by, self.superuser)
        self.assertContains(self.client.get(reverse("samples_data")), "so this can still be undone")
        self.assertEqual(self.switch(undo=1), ["Samples are entered at the lab's own site again."])
        self.assertFalse(editing.entered_here())
        self.switch()
        editing.save_beetle(make_sample(vial=1).pk, {"sex": ("", "1 f")}, self.ann)
        self.assertContains(self.client.get(reverse("samples_data")), "so this can still be undone")
        editing.add(editing.new_vial(), {}, self.ann)
        self.assertContains(self.client.get(reverse("samples_data")), "so this cannot be undone any more")
        self.assertEqual(self.switch(undo=1), ["Somebody has added or moved a sample here, so this cannot be undone any more."])
        self.assertTrue(editing.entered_here())

    def test_not_while_a_copy_is_loaded(self):
        with mock.patch.object(editing, "start", side_effect=Busy):
            self.assertEqual(self.switch(), [BUSY])
