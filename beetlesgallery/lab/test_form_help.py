"""What the forms do so that people type less and make fewer mistakes: they say what can be meant, fill in what is known, and show what is left."""
import re

from django.contrib.messages import get_messages
from django.urls import reverse

from . import editing
from .forms import WholeNumber
from .models import Event, Identification, Sample, Vial
from .test_add_pages import ADD, ALL_OF_IT, MINOR, AddPageCase
from .test_edit_pages import BEETLE, IDENTIFY, VIAL, EditPageCase
from .testing import Form, make_sample, make_species, person


class WhatIsMeantTests(EditPageCase):
    """What we cannot read, or can read in two ways, comes with what it can be."""
    def test_it_is_offered(self):
        sample = make_sample(vial=1)
        for page, field, typed, said, offers, take, is_now in (
                (VIAL, "eventDate", "6/7/2017", "This can be more than one day.", ["7 Jun 2017", "6 Jul 2017"], "6 Jul 2017", "2017-07-06"),
                (VIAL, "eventDate", "14 Jun 17", "Write the whole year.", ["14 Jun 2017"], "14 Jun 2017", "2017-06-14"),
                (VIAL, "coordinates", "103.715, 30.257", "The latitude comes first.", ["30.257, 103.715"], "30.257, 103.715", (30.257, 103.715)),
                (VIAL, "minimumElevationInMeters", "about 200 m", "Write a whole number.", ["200"], "200", 200),
                (VIAL, "minimumElevationInMeters", "1 200m a.s.l.", "Write a whole number.", ["1200"], "1200", 1200),
                (VIAL, "minimumElevationInMeters", "650 ft", "Write it in metres: 650 ft is 198 m.", ["198"], "198", 198),
                (VIAL, "minimumElevationInMeters", "1,200’", "Write it in metres: 1200 ft is 366 m.", ["366"], "366", 366),
                (VIAL, "coordinateUncertaintyInMeters", "30 feet", "Write it in metres: 30 ft is 9 m.", ["9"], "9", 9),
                (BEETLE, "individualCount", "1200 beetles", "Write a whole number here. “About” can go in the remarks.", ["1200"], "1200", 1200),
                (BEETLE, "individualCount", "ca. 20", "Write a whole number here. “About” can go in the remarks.", ["20"], "20", 20),
                (BEETLE, "individualCount", "1.000", "Write a whole number here. “About” can go in the remarks.", ["1000"], "1000", 1000),   # a thousand, for many people
                (VIAL, "minimumElevationInMeters", "1.250 m", "Write a whole number.", ["1250"], "1250", 1250)):
            with self.subTest(field=field, typed=typed):
                self.open(page, sample)
                self.send(**{field: typed})
                self.assertEqual((self.problems(), self.offers(field)), ({field: said}, offers))
                self.assertContains(self.page, "Did you mean:")
                self.assertNotContains(self.page, "save again to keep what you wrote")   # that is no answer to this
                self.take(field, take)
                self.send()
                self.assertSaved()
                now = Sample.objects.select_related("vial__event").get()
                self.assertEqual(getattr(now.vial.event if page == VIAL else now, field), is_now)

    def test_what_can_come_after_a_number(self):
        for text in ("12 specimens", "12 individuals", "12 adults", "12 larvae", "12 females", "12 f", "12m", "12 or so", "~12", "about 12 beetles!"):
            self.assertEqual(WholeNumber().meant(text), ["12"], text)
        for text in ("1 specimen", "1 individual", "1 adult", "1 female", "1 male"):
            self.assertEqual(WholeNumber().meant(text), ["1"], text)

    def test_a_number_with_nothing_after_the_point(self):
        for text in ("12.", "12.0", " 12 "):
            self.assertEqual(WholeNumber().clean(text), 12)

    def test_nobody_guesses_a_number(self):
        for page, field, texts in ((BEETLE, "individualCount", ("-3", "2 or 3", "5 dozen", "10-12", "1/2", "2.5", "0.500", "1.00", "1.2000", "7 x 12", "1 " * 5000)),
                                   (VIAL, "minimumElevationInMeters", ("5 km", "100-200 m", "2 or 3", "650 ft or 700", "12345678901 ft"))):
            sample = make_sample(vial=None)
            for typed in texts:
                with self.subTest(typed=typed[:20]):
                    self.open(page, sample)
                    self.send(**{field: typed})
                    self.assertEqual(([*self.problems()], self.offers(field)), ([field], []))

    def test_a_number_is_not_offered_instead_of_itself(self):
        for page, field, typed in ((BEETLE, "individualCount", "0"), (VIAL, "minimumElevationInMeters", " 99999"), (VIAL, "coordinateUncertaintyInMeters", "99999999999")):
            self.open(page, make_sample(vial=None))
            self.send(**{field: typed})
            self.assertEqual(([*self.problems()], self.offers(field)), ([field], []))

    def test_a_text_that_is_too_long(self):
        """Each is compared with all that others wrote, and nobody else can save in the meantime."""
        sample = make_sample(vial=1, locality="Old " * 200, county="Clay")
        self.open(VIAL, sample)
        self.send(county="C" * 501, fieldNotes="note " * 1000)
        self.assertEqual(self.problems(), {"county": "That is too long: this can have 500 letters."})
        self.send(county="C" * 500)
        self.assertSaved()
        event = Event.objects.get()
        self.assertEqual((len(event.locality), len(event.county), len(event.fieldNotes)), (800, 500, 4999))   # what is there already stays

    def test_a_person_without_a_letter(self):
        for number in (1, 2, 3):
            make_sample(vial=number, recordedBy="Doe, Jane")
        self.open(VIAL, make_sample(vial=4))
        self.send(recordedBy="&")
        self.assertSaved()   # and nobody is offered nothing

    def test_ways_to_write_the_same(self):
        for typed, kept in (({"eventDate": "6/14/2017"}, "2017-06-14"), ({"eventDate": "14.6.2017"}, "2017-06-14"), ({"eventDate": "14 to 28 June 2017"}, "2017-06-14/2017-06-28")):
            sample = make_sample(vial=None)
            self.open(VIAL, sample)
            self.send(**typed)
            self.assertSaved()
            self.assertEqual(Event.objects.get(pk=sample.vial.event_id).eventDate, kept)
        sample = make_sample(vial=1)
        self.open(BEETLE, sample)
        self.send(sex="2 males & 1 female", individualCount="3")
        self.assertSaved()
        self.assertEqual(Sample.objects.get(pk=sample.pk).sex, "1 f, 2 m")

    def test_a_state_in_full(self):
        """"FL" and "Florida" are two places in every list."""
        for country, state, kept in (("United States", "FL", "Florida"), ("Australia", "qld", "Queensland"), ("Norway", "FL", "FL"), ("", "FL", "FL")):
            sample = make_sample(country=country)
            self.open(VIAL, sample)
            self.send(stateProvince=state)
            self.assertSaved()
            self.assertEqual(Event.objects.get(pk=sample.vial.event_id).stateProvince, kept)

    def test_a_state_that_was_there_before_the_country(self):
        sample = make_sample(vial=1, stateProvince="FL")
        self.open(VIAL, sample)
        self.send(country="United States")
        self.assertEqual((self.problems(), self.offers("stateProvince")), ({"stateProvince": "Write the whole name."}, ["Florida"]))
        self.take("stateProvince", "Florida")
        self.send()
        self.assertSaved()
        event = Event.objects.get()
        self.assertEqual((event.country, event.stateProvince), ("United States", "Florida"))

    def test_two_kinds_in_one_box(self):
        make_species("Fictus minor"), make_species("Fictus major"), make_species("Another unus")
        sample = make_sample(vial=1)
        for text in ("Fictus minor, Fictus major", "Fictus minor and major", "Fictus minor / F. major", "Fictus minor, Another unus"):
            self.open(BEETLE, sample)
            self.send(scientificName=text)
            self.assertIn("These look like two kinds of beetle.", self.problems()["scientificName"])
        self.open(BEETLE, sample)
        self.send(scientificName="Fictus minor (Nobody and Another, 1900)")   # somebody can have the name of a genus
        self.assertNotIn("two kinds", self.page.content.decode() if self.page.status_code == 200 else "")

    def test_who_reads_what(self):
        self.open(VIAL, make_sample(vial=1))
        self.assertContains(self.page, "Only for people who may see samples that are not public.</p>", count=1)
        self.assertContains(self.page, "As public as the vial.</p>", count=1)


class WhatIsLeftTests(AddPageCase):
    """The buttons are always in view, and so is the list of what still needs an answer."""
    def test_in_the_order_of_the_page(self):
        self.add_page()
        self.assertNotContains(self.page, 'data-testid="left"')
        self.send(**ALL_OF_IT | {"individualCount": "", "country": "Norwya", "eventDate": "last week"})
        self.assertContains(self.page, "Please look at: <span class=\"font-semibold\" data-names>Country, Collected on, Number of beetles</span>")
        self.assertContains(self.page, '<a href="#id_country"')
        self.assertContains(self.page, "data-problem", count=3)

    def test_what_somebody_fills_in_one_after_the_other(self):
        """The number and the sex are asked for each time, so they come right after the species. Then comes what helps to say which species it is."""
        sample = make_sample(vial=1)
        for name, order in (("samples_add_beetle", ("scientificName", "individualCount", "sex", "not-sure", "identifiedBy", "dateIdentified")),
                            (IDENTIFY, ("scientificName", "identifiedBy", "dateIdentified", "not-sure", "identificationRemarks"))):
            self.open(name, sample)
            text = self.page.content.decode()
            places = [text.index(f'data-testid="{one}"' if one == "not-sure" else f' id="id_{one}"') for one in order]
            self.assertEqual(places, sorted(places), name)

    def test_with_a_message_about_all_of_it(self):
        self.open(VIAL, make_sample(vial=1, public=False))
        Vial.objects.update(public_from="2020-01-01")
        self.send(county="Clay", country="Norwya")
        self.assertContains(self.page, "data-names>the message above, Country</span>")
        self.send()
        self.assertEqual(self.page.status_code, 302)


class GapsTests(AddPageCase):
    """What stays empty is asked about once."""

    def test_unknown_is_the_same_as_empty(self):
        for number, name in enumerate(("recordedBy", "scientificName", "country"), 1):
            self.add_page()
            self.send(**ALL_OF_IT | {name: " Unknown"})
            self.assertEqual(self.problems(), {name: "This is still empty. Empty means unknown here."})
            self.assertContains(self.page, "Save again to leave it empty.")
            self.assertEqual(Form(self.page, "sample-form").values[name], "")
            self.send()   # and that was the answer
            self.assertSaved(f"Saved as vial {number}. Write this number on it.")
        self.assertEqual([*Event.objects.order_by("pk").values_list("recordedBy", "country")], [("", "Norway"), ("Doe, Jane", "Norway"), ("Doe, Jane", "")])

    def test_the_sexes_say_how_many_there_are_at_least(self):
        for sex, offers in (("3f 2m", ["5"]), ("f", []), ("2 f, ?", ["2"])):
            self.add_page()
            self.send(**ALL_OF_IT | {"individualCount": "", "sex": sex})
            if "sex" in self.problems():
                self.send()
            self.assertEqual(self.offers("individualCount"), offers, sex)
        self.add_page()
        self.send(**ALL_OF_IT | {"individualCount": "", "sex": "3f 2m"})
        self.assertEqual(self.problems(), {"individualCount": "This is still empty."})
        self.take("individualCount", "5")
        self.send()
        self.assertSaved("Saved as vial 1. Write this number on it.")
        self.assertEqual(Sample.objects.values_list("individualCount", "sex").get(), (5, "3 f, 2 m"))

    def test_an_identification_needs_two_things(self):
        self.open(IDENTIFY, make_sample(vial=1))
        self.send(scientificName="unknown")
        self.assertEqual(self.problems(), {"scientificName": "Write what it is, or at least which genus.", "identifiedBy": "Write who says so."})


class ManyTests(EditPageCase):
    def test_so_many_in_one_vial_are_rare(self):
        for typed, is_asked in (("500", False), ("501", True), ("12000", True)):
            self.open(BEETLE, make_sample(vial=1))
            self.send(individualCount=typed)
            if is_asked:
                self.assertEqual(self.problems(), {"individualCount": "More than 500 in one vial is rare."})
                self.send()
            self.assertSaved()

    def test_nobody_is_asked_about_what_is_there_already(self):
        self.open(BEETLE, make_sample(vial=1, individualCount=1200))
        self.send(occurrenceRemarks="many")
        self.assertSaved()


class NothingCorrectedTests(AddPageCase):
    """A browser or a phone that corrects the spelling makes another name of a name. In a note it may."""
    def boxes(self, page):
        return {name: whole for whole, name in re.findall(r'(<(?:input|textarea) [^>]*name="(\w+)"[^>]*>)', page.content.decode()) if 'type="hidden"' not in whole}

    def test_no_name(self):
        self.add_page()
        self.assertRegex(self.page.content.decode(), '<form [^>]*id="sample-form"[^>]* autocorrect="off" spellcheck="false"')
        boxes = self.boxes(self.page)
        self.assertEqual({name for name, whole in boxes.items() if 'spellcheck="true"' in whole and 'autocorrect="on"' in whole},
                         {"fieldNotes", "labNotes", "georeferenceRemarks", "occurrenceRemarks", "identificationRemarks"})
        self.assertEqual({name for name, whole in boxes.items() if 'autocapitalize="words"' in whole}, {"recordedBy", "associatedCollectors", "identifiedBy"})
        self.assertEqual({name for name, whole in boxes.items() if 'inputmode="numeric"' in whole}, {"number", "individualCount"})   # an elevation can be below 0

    def test_nor_in_a_search(self):
        make_sample(vial=1)
        self.client.force_login(self.superuser)
        for address in (reverse("samples"), reverse("samples_names")):
            self.assertRegex(self.client.get(address).content.decode(), r'<form [^>]*autocorrect="off" spellcheck="false"[^>]*>\s*(<div[^>]*>\s*|<input type="hidden"[^>]*>\s*)*<input type="search"')


class GoingOnTests(AddPageCase):
    def assertGoesTo(self, page, number):
        self.assertRedirects(self.page, reverse(page, args=[number]), fetch_redirect_response=False)   # it would read the message

    def test_another_beetle_in_it(self):
        self.add_page()
        self.assertContains(self.page, 'data-testid="save-then-')
        self.assertContains(self.page, "Save, then one like it</button>")
        self.assertContains(self.page, "Save, then another beetle in it</button>")
        self.send(**ALL_OF_IT, then="beetle")
        first = Sample.objects.get()
        self.assertGoesTo("samples_add_beetle", first.pk)
        self.page = self.client.get(self.page["Location"])
        self.assertContains(self.page, "Saved as vial 1. Write this number on it.")
        self.assertContains(self.page, "Save, then another beetle</button>")
        self.send(scientificName="Fictus minorr", individualCount="2", then="beetle")
        self.take("scientificName", "Fictus minor")
        self.send()   # the page still knows it
        second = Sample.objects.latest("pk")
        self.assertGoesTo("samples_add_beetle", second.pk)
        self.page = self.client.get(self.page["Location"])
        self.send(**MINOR, then="")
        self.assertGoesTo("samples_vial", 1)
        self.assertEqual((Vial.objects.count(), Sample.objects.count()), (1, 3))

    def test_from_the_last_beetle_of_a_vial_to_the_next_vial(self):
        self.add_page()
        self.send(**ALL_OF_IT, then="beetle")
        self.page = self.client.get(self.page["Location"])
        self.assertContains(self.page, "Save, then a vial like it</button>")
        self.send(**MINOR, then="like")
        self.assertRedirects(self.page, f"{ADD}?like={Sample.objects.latest('pk').pk}", fetch_redirect_response=False)
        self.page = self.client.get(self.page["Location"])
        self.assertContains(self.page, "From the same collecting event as vial 1")
        self.send(**MINOR)
        self.assertGoesTo("samples_vial", 2)

    def test_a_pin_holds_one(self):
        self.add_page()
        self.send(**ALL_OF_IT, numbered="none", then="beetle")
        self.assertGoesTo("samples_record", Sample.objects.get().pk)

    def test_nobody_goes_anywhere_else(self):
        self.add_page()
        self.send(**ALL_OF_IT, then="//example.org")
        self.assertGoesTo("samples_vial", 1)

    def test_the_same_once_more(self):
        """That is right most of the time, so it is no question. But who entered a vial twice sees it at once."""
        for number in (1, 2):
            self.add_page()
            self.send(**ALL_OF_IT, locality="Old Mill")
            said = [str(message) for message in get_messages(self.page.wsgi_request)][0]
            self.client.get(self.page["Location"])
        self.assertEqual(said, "Saved as vial 2. Write this number on it. 1 other vial has the same collecting event. The same is in "
                               f'<a href="{reverse("samples_vial", args=[1])}" class="underline hit-area">vial 1</a> already.')
        for typed in ({"individualCount": "2"}, {"sex": "1 f"}, {"scientificName": "Alius novus"}, {"eventDate": "15 Jun 2017"}):
            self.add_page()
            self.send(**ALL_OF_IT | {"locality": "Old Mill"} | typed)
            if self.page.status_code == 200:   # it asks about the name
                self.send()
            self.assertNotIn("The same is in", str([*get_messages(self.page.wsgi_request)][0]), typed)
            self.client.get(self.page["Location"])

    def test_the_same_once_more_after_the_first_one_was_removed(self):
        for is_removed in (False, True):
            self.add_page()
            self.send(**ALL_OF_IT, locality="Old Mill")
            self.assertNotIn("The same is in", str([*get_messages(self.page.wsgi_request)][0]))
            self.client.get(self.page["Location"])
            if not is_removed:
                editing.remove(Sample.objects.get().pk, "Lost", self.ann)

    def test_the_same_once_more_next_to_one_that_was_removed(self):
        """Another beetle from the same event is still there."""
        self.add_page()
        self.send(**ALL_OF_IT, locality="Old Mill")
        removed = Sample.objects.get()
        make_sample(vial=removed.vial.number, sex="1 f")
        editing.remove(removed.pk, "Lost", self.ann)
        self.client.get(self.page["Location"])
        self.add_page()
        self.send(**ALL_OF_IT, locality="Old Mill")
        self.assertIn("1 other vial has the same collecting event.", str([*get_messages(self.page.wsgi_request)][0]))
        self.assertNotIn("The same is in", str([*get_messages(self.page.wsgi_request)][0]))


class ShowItTests(EditPageCase):
    """The message stands at the top of the page. When there are more beetles on it, it leads to the one that it is about."""
    def saved(self, name, sample, typed, **more):
        """What the site says, and the record that it leads to."""
        self.open(name, sample)
        self.send(**typed)
        if self.page.status_code == 200:   # it asked something first
            self.send(**more)
        self.assertEqual(self.page.status_code, 302, self.page.context and self.page.context["form"].errors)
        said, = map(str, get_messages(self.page.wsgi_request))
        to = self.SHOW_IT.search(said)
        page = self.client.get(self.page["Location"]).content.decode()   # there they read it
        if to:
            self.assertIn(f'id="record-{to[1]}"', page)
        return self.SHOW_IT.sub("", said), to and int(to[1])

    def test_to_the_beetle(self):
        first, second = make_sample(id=1, vial=5, species="Fictus minor", individualCount=2), make_sample(id=2, vial=5, species="Alius unus")
        editing.go_back()
        editing.start()   # the next record is number 3
        self.assertEqual(self.saved(BEETLE, second, {"sex": "1 f"}), ("Saved.", 2))
        self.assertEqual(self.saved(IDENTIFY, second, {"scientificName": "Fictus minor", "identifiedBy": "Doe, Jane"}), ("Saved.", 2))
        self.assertEqual(self.saved(BEETLE, first, {}), ("There was nothing to save.", 1))
        self.assertEqual(self.saved("samples_add_beetle", first, {"scientificName": "Alius unus", "individualCount": "1"}), ("Saved in vial 5.", 3))
        self.assertEqual(self.saved("samples_remove", second, {"why": "Lost"}), ("Removed.", 2))   # they can put it back there

    def test_in_the_vial_that_it_goes_to(self):
        sample, _ = make_sample(id=1, vial=5, species="Fictus minor"), make_sample(id=2, vial=6, species="Alius unus")
        self.assertEqual(self.saved("samples_move", sample, {"numbered": "this", "number": "6"}), ("Moved to vial 6.", 1))

    def test_not_when_it_is_the_only_one_there(self):
        for number in (5, None):
            sample = make_sample(vial=number, species="Fictus minor")
            self.assertEqual(self.saved(BEETLE, sample, {"sex": "1 f"}), ("Saved.", None))

    def test_on_a_slide_with_two(self):
        sample = make_sample(vial=5, species="Fictus minor")
        make_sample(vial=5, species="Alius unus")
        editing.save_vial(sample.vial_id, {"number": (5, None)}, self.ann)
        self.assertEqual(self.saved(BEETLE, sample, {"sex": "1 f"}), ("Saved.", sample.pk))

    def test_not_for_all_of_the_vial(self):
        sample = make_sample(vial=5, species="Fictus minor")
        make_sample(vial=5, species="Alius unus")
        self.assertEqual(self.saved(VIAL, sample, {"samplingEffort": "2 days"}), ("Saved.", None))

    def test_not_on_another_page(self):
        sample = make_sample(vial=5, species="Fictus minor")
        self.open("samples_add_beetle", sample)
        self.send(scientificName="Fictus minor", individualCount="1", then="beetle")
        self.assertEqual([str(one) for one in get_messages(self.page.wsgi_request)], ["Saved in vial 5."])


class TitlesTests(EditPageCase):
    def test_what_the_page_is_about(self):
        sample = make_sample(vial=5, species="Fictus minor", individualCount=1200, public=False)
        many = f"1{self.group()}200 beetles"
        for page, title in ((BEETLE, "Edit beetle"), (IDENTIFY, "Identify again"), ("samples_move", f"Move {many}"), ("samples_remove", f"Remove {many}")):
            self.open(page, sample)
            self.assertContains(self.page, f"{title}</h1>")
            self.assertContains(self.page, f'<i>Fictus minor</i>, 1&nbsp;200 beetles, vial 5, record {sample.pk}</p>'.replace("&nbsp;", self.group()))
            self.assertContains(self.page, 'data-testid="not-public"')
        Vial.objects.filter(pk=sample.vial_id).update(public_from="2100-03-01")
        self.open(BEETLE, sample)
        self.assertContains(self.page, "Not public until 1 Mar 2100</span>")
        for one in (make_sample(vial=6, individualCount=1), make_sample(vial=7)):
            for page, title in (("samples_move", "Move beetle"), ("samples_remove", "Remove beetle")):
                self.open(page, one)
                self.assertContains(self.page, f"{title}</h1>")
        nameless = make_sample(vial=None, identificationRemarks="no idea")   # somebody wrote something about it, but no name
        self.open(IDENTIFY, nameless)
        self.assertContains(self.page, "Identify</h1>")
        self.assertContains(self.page, "What it is, and who says so.")
        unknown = make_sample(vial=None)
        self.open(IDENTIFY, unknown)
        self.assertContains(self.page, "Identify</h1>")
        self.assertContains(self.page, f"Not identified</span>, record {unknown.pk}</p>")
        self.assertNotContains(self.page, 'data-testid="not-public"')
        self.open("samples_add_beetle", sample)
        self.assertNotContains(self.page, 'data-testid="this-beetle"')
        self.assertContains(self.page, 'data-testid="not-public"')   # like the vial that it is in
        self.page = self.client.get(ADD, {"like": sample.pk})
        self.assertNotContains(self.page, 'data-testid="not-public"')   # of a new vial they say themselves how public it is

    def group(self):
        from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text
        return str(digit_groups_text(1200))[1]

    def test_from_a_correction_to_a_new_identification(self):
        sample = make_sample(vial=5, species="Fictus minor")
        self.open(BEETLE, sample)
        self.assertContains(self.page, f'<a href="{reverse(IDENTIFY, args=[sample.pk])}"')
        self.open(BEETLE, make_sample(vial=6))
        self.assertNotContains(self.page, "identify it again")


class LookUpTests(EditPageCase):
    """What the script of the page asks for while somebody types."""
    def test_places(self):
        make_sample(locality="Old Mill", country="Norway", decimalLatitude=59.8, decimalLongitude=10.25)
        said = self.client.get(reverse("samples_places"), {"called": "old mill"}).json()
        self.assertEqual(said, [{"text": "Norway, 59.8, 10.25", "says": {"country": "Norway", "coordinates": "59.8, 10.25"}}])
        for called in ("", "a\0b", "x" * 5000):
            self.assertEqual(self.client.get(reverse("samples_places"), {"called": called}).json(), [])
        self.assertEqual(self.client.get(reverse("samples_places")).json(), [])
        self.assertContains(self.client.get(ADD), f'data-places="{reverse("samples_places")}"')

    def test_ready(self):
        """With the token that a form needs after somebody logged in again."""
        self.assertContains(self.client.get(ADD), f'data-ready="{reverse("samples_ready")}"')
        answer = self.client.get(reverse("samples_ready"))
        self.assertIn("no-store", answer["Cache-Control"])
        self.assertGreater(len(answer.json()["token"]), 30)

    def test_only_for_people_who_may_edit(self):
        for name in ("samples_places", "samples_ready"):
            self.client.logout()
            self.assertRedirectsToLogin(self.client.get(reverse(name)))
            for user, status in ((self.user, 403), (self.staff, 403), (person(f"reader {name}", "samples_browse"), 403), (self.ann, 200)):
                self.client.force_login(user)
                self.assertEqual(self.client.get(reverse(name)).status_code, status, user)
                self.assertEqual(self.client.post(reverse(name)).status_code, 405 if status == 200 else 403)

    def species(self, said):
        self.page = self.client.get(reverse("samples_species"), {"q": said})
        return [one.scientific_name for one, _ in self.page.context["found"]]

    def test_a_name_with_a_typing_error(self):
        for name in ("Fictus minor", "Fictus major", "Fictus sp. undetermined", "Alius unus", "Alienus unus"):
            make_species(name)
        fictus = ["Fictus sp. undetermined", "Fictus major", "Fictus minor"]
        for said, found in (("Fictus minnor", ["Fictus minor"]), ("Fictis minor", ["Fictus minor"]), ("fictis minnor", ["Fictus minor"]), ("Ficttus", fictus),
                            ("Ficttus m", fictus[1:]), ("Fictis minor Nobody, 1900", ["Fictus minor"]), ("Fictus minnor Nobody, 1900", ["Fictus minor"]), ("Aliuss uunus", ["Alius unus"])):
            with self.subTest(said=said):
                self.assertEqual(self.species(said), found)
                self.assertContains(self.page, "Nothing found. Written almost like it:")
        for said in ("Formica rufa", "Formica", "zz", "x", "", "%%%", "((", "a\0b", "x" * 5000, "Fictus secundus", "Formica " * 900):
            with self.subTest(said=said[:20]):
                self.assertEqual(self.species(said), [])
        self.assertEqual(self.species("fict min"), ["Fictus minor"])
        self.assertNotContains(self.page, "almost like it")
        make_species("Fictusa minor")
        self.assertEqual(self.species("Fictusaa minnor"), ["Fictusa minor", "Fictus minor"])   # the genus that is most like it first

    def test_who_saves_it_is_offered_the_same(self):
        make_species("Fictus minor", scientific_name_authority="Nobody, 1900"), make_species("Fictus sp. undetermined"), make_species("Alius unus")
        sample = make_sample(vial=1)
        for said, offers in (("Fictis minor", ["Fictus minor Nobody, 1900"]), ("Fictis", ["Fictus sp. undetermined"]), ("Aliuss", []), ("Formica rufa", [])):
            with self.subTest(said=said):   # of a genus without such a row, one of its species is not what they mean
                self.open(IDENTIFY, sample)
                self.send(scientificName=said, identifiedBy="Doe, Jane")
                self.assertEqual((self.problems(), self.offers("scientificName")), ({"scientificName": "This name is not in our species list."}, offers))



class SplitRecordsTests(EditPageCase):
    def test_the_two_belong_to_the_same_name(self):
        """What somebody decides about a name later goes for both."""
        make_species("Fictus minor")
        sample = make_sample(vial=5, individualCount=2)
        self.open(IDENTIFY, sample)
        self.send(scientificName="Fictus novus", identifiedBy="Doe, Jane")
        self.send()
        self.assertSaved()
        self.open("samples_move", sample)
        self.send(which="some", individualCount="1", numbered="none")
        self.assertEqual(self.page.status_code, 302)
        name, = {one.name for one in Identification.objects.all()}
        minor = make_species("Fictus minor")
        editing.names.decide(name.pk, minor.valid_species_id, self.superuser, name.stamp)
        self.assertEqual({one.taxon for one in Identification.objects.all()}, {minor})
        self.assertEqual(Form(self.client.get(reverse(BEETLE, args=[sample.pk])), "sample-form").values["individualCount"], "1")
