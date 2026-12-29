"""The pages to add samples with: who may open them, what they ask, and what happens after it is saved."""
from uuid import UUID

from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils.html import escape

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_LOAD, SAMPLES_PRIVATE

from . import editing
from .edit_views import CLOSED
from .models import Event, Identification, Sample, Update, Vial
from .test_edit_pages import EditPageCase
from .testing import Form, make_sample, make_species, person

ADD = reverse("samples_add_vial")
MINOR = {"scientificName": "Fictus minor", "individualCount": "1"}
ALL_OF_IT = {"country": "Norway", "eventDate": "14 Jun 2017", "recordedBy": "Doe, Jane", **MINOR}
EMPTY = "This is still empty."


def there_is(number, has="not identified"):
    """What the page says when another vial has this number."""
    link = f'<a href="{reverse("samples_vial", args=[number])}" target="_blank" rel="noopener" class="underline hit-area">Vial {number}</a>'
    return f"{link} is there already: {has}"


class AddPageCase(EditPageCase):
    def setUp(self):
        super().setUp()
        self.minor = make_species("Fictus minor")

    def add_page(self, like=None):
        """Open the page for a new vial."""
        self.page = self.client.get(ADD, {"like": like.pk} if like else {})
        self.assertEqual(self.page.status_code, 200)
        return self.page.context["form"]

    def send(self, **typed):
        """The page is sent to its own address, with ?like= and all."""
        if self.page.request["QUERY_STRING"] and "?" not in self.page.request["PATH_INFO"]:
            self.page.request["PATH_INFO"] += f"?{self.page.request['QUERY_STRING']}"
        return super().send(**typed)


class AccessTests(AddPageCase):
    def test_only_for_people_who_may_edit(self):
        sample = make_sample(vial=1)
        pages = [ADD, f"{ADD}?like={sample.pk}", reverse("samples_add_beetle", args=[sample.pk])]
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.get(page))
        for user in (self.user, self.staff, person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE), person("loader", SAMPLES_LOAD)):
            self.client.force_login(user)
            for page in pages:
                for ask in (self.client.get, self.client.post):
                    self.assertEqual(ask(page, ALL_OF_IT).status_code, 403, (user, page))
        self.assertEqual(Sample.objects.count(), 1)
        for user in (self.ann, self.superuser):
            self.client.force_login(user)
            for page in pages:
                answer = self.client.get(page)
                self.assertEqual(answer.status_code, 200, (user, page))
                self.assertIn("no-store", answer["Cache-Control"])

    def test_the_buttons_are_only_there_for_them(self):
        make_sample(vial=1)
        for user, there in ((self.ann, True), (self.superuser, True), (person("lab", SAMPLES_PRIVATE), False), (person("reader", SAMPLES_BROWSE), False)):
            self.client.force_login(user)
            for page, button in ((reverse("samples"), "add-vial"), (reverse("samples_vial", args=[1]), "add")):
                self.assertEqual(f'data-testid="{button}"' in self.client.get(page).content.decode(), there, (user, button))

    def test_not_before_the_switch_day(self):
        editing.go_back()
        sample = make_sample(vial=1)
        self.assertNotContains(self.client.get(reverse("samples")), 'data-testid="add-vial"')
        self.assertNotContains(self.client.get(reverse("samples_vial", args=[1])), 'data-testid="add"')
        for page, back in ((ADD, reverse("samples")), (reverse("samples_add_beetle", args=[sample.pk]), reverse("samples_vial", args=[1]))):
            for ask in (self.client.get, self.client.post):
                answer = ask(page, ALL_OF_IT)
                self.assertRedirects(answer, back, fetch_redirect_response=False)
                self.assertContains(self.client.get(back), escape(CLOSED))
        self.assertEqual(Sample.objects.count(), 1)

    def test_the_very_first_one(self):
        """The page of the samples is empty then, but there is a button."""
        page = self.client.get(reverse("samples"))
        self.assertContains(page, 'data-testid="samples-empty"')
        self.assertContains(page, 'data-testid="add-vial"')

    def test_like_one_that_is_not_there(self):
        for like in ("5", "0", "x", "-1", "9" * 30, "1; DROP"):
            self.assertEqual(self.client.get(ADD, {"like": like}).status_code, 404, like)
        self.assertEqual(self.client.get(reverse("samples_add_beetle", args=[5])).status_code, 404)
        self.assertEqual(self.client.get(ADD, {"like": ""}).status_code, 200)


class NewVialTests(AddPageCase):
    def test_from_nothing(self):
        self.add_page()
        self.assertContains(self.page, "Add a vial</h1>")
        self.assertNotContains(self.page, 'name="only"')
        self.send(**ALL_OF_IT | {"individualCount": "2"}, preparations="pinned")
        self.assertSaved("Saved as vial 1. Write this number on it.")
        self.assertRedirects(self.page, reverse("samples_vial", args=[1]))
        sample = Sample.objects.get()
        self.assertEqual((sample.vial.event.country, sample.vial.event.eventDate, sample.vial.preparations, sample.individualCount, sample.current.taxon),
                         ("Norway", "2017-06-14", "pinned", 2, self.minor))

    def test_nothing_at_all(self):
        """Then there is no question to answer with a second click."""
        for page in (lambda: self.add_page(), lambda: self.open("samples_add_beetle", make_sample(vial=5))):
            page()
            for _ in range(3):
                self.send()
                self.assertEqual(self.problems(), {"": "There is nothing to save yet."})
        self.assertEqual(Sample.objects.count(), 1)

    def test_it_asks_once_about_what_somebody_can_only_say_now(self):
        self.add_page()
        self.send(county="Clay")
        self.assertEqual(self.problems(), dict.fromkeys(("country", "eventDate", "recordedBy", "scientificName", "individualCount"), EMPTY))
        self.assertContains(self.page, "Save again to leave it empty.", count=5)
        self.assertNotContains(self.page, "keep what you wrote")
        self.send(country="Norway")
        self.assertSaved("Saved as vial 1. Write this number on it.")
        sample = Sample.objects.get()
        self.assertEqual((sample.vial.event.country, sample.vial.event.eventDate, sample.current), ("Norway", "", None))

    def test_who_looked_at_it_and_did_not_know(self):
        """Somebody typed that, so it is kept."""
        self.add_page()
        self.send(**ALL_OF_IT | {"scientificName": "", "identifiedBy": "Doe, Jane", "dateIdentified": "3 May 2018"})
        self.assertEqual(self.problems(), {"scientificName": EMPTY})
        self.send()
        self.assertSaved("Saved as vial 1. Write this number on it.")
        said = Identification.objects.get()
        self.assertEqual((said.scientificName, said.identifiedBy, said.dateIdentified, said.is_current, said.name), ("", "Doe, Jane", "2018-05-03", True, None))
        self.assertContains(self.client.get(reverse("samples_vial", args=[1])), "Not identified")
        self.assertEqual(self.client.get(reverse("samples"), {"identification": "none"}).context["counts"], {"samples": 1, "vials": 1})

    def test_mistakes_are_found_here_too(self):
        make_sample(vial=1, country="United States")
        self.add_page()
        self.send(**ALL_OF_IT | {"country": "USA", "eventDate": "6/7/2017", "scientificName": "Fictus minorr"}, project="New survey")
        self.assertEqual(set(self.problems()), {"country", "eventDate", "scientificName", "project"})
        self.assertEqual((self.offers("country"), self.offers("scientificName")), (["United States"], ["Fictus minor"]))
        self.assertEqual(Vial.objects.count(), 1)

    def test_identified_before_it_was_collected(self):
        """The day is in the same form here."""
        self.add_page()
        self.send(**ALL_OF_IT, dateIdentified="2016")
        self.assertEqual(self.problems(), {"dateIdentified": "That is before it was collected: 14 Jun 2017."})
        self.send(eventDate="14 Jun 2015")
        self.assertSaved("Saved as vial 1. Write this number on it.")

    def test_pressed_twice(self):
        self.add_page()
        key = Form(self.page, "sample-form").values["once"]
        opened = self.page
        self.send(**ALL_OF_IT)
        self.assertSaved("Saved as vial 1. Write this number on it.")
        self.page = opened
        self.send(**ALL_OF_IT)
        self.assertEqual(self.problems(), {"": "You have saved this already, as vial 1. Save again to add one more."})
        self.assertEqual(Vial.objects.count(), 1)
        self.assertNotEqual(Form(self.page, "sample-form").values["once"], key)
        self.send()
        self.assertSaved("Saved as vial 2. Write this number on it.")
        self.assertEqual(Vial.objects.count(), 2)

    def test_the_page_keeps_its_key_while_there_are_questions(self):
        self.add_page()
        key = Form(self.page, "sample-form").values["once"]
        self.send(county="Clay")
        self.assertEqual(Form(self.page, "sample-form").values["once"], key)
        self.send()
        self.assertEqual(Update.objects.get(table=Update.BEETLE).once, UUID(key))
        self.add_page()
        self.send(once="not a key", **ALL_OF_IT)
        self.assertSaved("Saved as vial 2. Write this number on it.")


class NumberTests(AddPageCase):
    def test_the_one_that_is_on_the_vial_already(self):
        make_sample(vial=30)
        self.add_page()
        self.send(**ALL_OF_IT, numbered="this")
        self.assertEqual(self.problems(), {"number": "Type the number."})
        self.send(number="30")
        self.assertEqual(self.problems(), {"number": there_is(30)})
        self.send(number="131")
        self.assertEqual(self.problems(), {"number": "The highest number so far is 30."})
        self.send(number="130")
        self.assertSaved("Saved as vial 130.")
        self.add_page()
        self.send(**ALL_OF_IT, numbered="this", number="999")
        self.send()   # that is what is on it
        self.assertSaved("Saved as vial 999.")

    def test_a_pin(self):
        self.add_page()
        self.send(**ALL_OF_IT, numbered="none")
        sample = Sample.objects.get()
        self.assertSaved(f"Saved as record {sample.pk}. Write UFFE {sample.pk} on its label.")
        self.assertRedirects(self.page, reverse("samples_record", args=[sample.pk]))
        self.assertContains(self.client.get(reverse("samples_record", args=[sample.pk])), "Add one like this</a>")
        self.assertEqual(self.add_page(sample).initial["numbered"], "none")

    def test_a_vial_with_a_wrong_number(self):
        sample = make_sample(vial=30)
        for species in ("Fictus minor", None, "Fictus minor"):
            make_sample(vial=31, species=species)
        self.open("samples_edit_vial", sample)
        self.send(number="31")
        self.assertEqual(self.problems(), {"number": there_is(31, "<i>Fictus minor</i>, not identified")})
        self.send(number="13")
        self.assertSaved()
        self.assertRedirects(self.page, reverse("samples_vial", args=[13]))
        self.assertContains(self.client.get(reverse("samples_vial", args=[13])), "<strong>Vial number</strong>: 30")
        self.open("samples_edit_vial", sample)
        self.send(numbered="next")   # the number that is still in the form says nothing then
        self.assertSaved()
        self.assertRedirects(self.page, reverse("samples_vial", args=[32]))


class OneLikeItTests(AddPageCase):
    def setUp(self):
        super().setUp()
        self.there = make_sample(vial=5, country="Norway", locality="Old Mill", preparations="pinned", labNotes="on the left", species="Alius unus",
                                 identifiedBy="Roe, Rick")

    def test_what_is_the_same_is_filled_in(self):
        form = self.add_page(self.there)
        self.assertContains(self.page, "From the same collecting event as vial 5, for as long as you change nothing about that.")
        self.assertEqual({name: form.initial[name] for name in ("country", "locality", "preparations", "identifiedBy", "numbered")},
                         {"country": "Norway", "locality": "Old Mill", "preparations": "pinned", "identifiedBy": "Roe, Rick", "numbered": "next"})
        self.assertNotContains(self.page, "on the left")
        self.assertNotContains(self.page, "Alius unus")

    def test_what_is_different_comes_first(self):
        for like, titles in ((None, ["Collecting event", "This vial", "The beetles"]), (self.there, ["The beetles", "This vial", "Collecting event"])):
            form = self.add_page(like)
            self.assertEqual([part["title"] for part in form.parts()], titles)
            page = self.page.content.decode()
            self.assertEqual(sorted(titles, key=lambda title: page.index(f">{title}</h2>")), titles)

    def test_it_does_not_ask_about_what_nobody_knows_of_that_one_either(self):
        """There is no day and no collector there."""
        self.add_page(self.there)
        self.send()
        self.assertEqual(self.problems(), {"scientificName": EMPTY, "individualCount": EMPTY})
        self.send(**MINOR, country="")
        self.assertEqual(self.problems(), {"country": EMPTY})
        self.send(country="Norway")
        self.assertSaved("Saved as vial 6. Write this number on it.")
        self.assertEqual(Vial.objects.get(number=6).event, self.there.vial.event)

    def test_one_after_the_other(self):
        self.add_page(self.there)
        self.assertContains(self.page, "Save, then one like it</button>")
        self.send(**MINOR | {"scientificName": "Fictus minorr"}, then="like")
        self.assertEqual(Form(self.page, "sample-form").values["then"], "like")
        self.take("scientificName", "Fictus minor")   # the page still knows what they wanted to do next
        self.send()
        new = Sample.objects.get(vial__number=6)
        self.assertRedirects(self.page, f"{ADD}?like={new.pk}")
        self.assertEqual([str(message) for message in get_messages(self.page.wsgi_request)], ["Saved as vial 6. Write this number on it."])
        self.add_page(new)
        self.send(**MINOR | {"individualCount": "2"}, then="")   # that is what the button "Save" says
        self.assertRedirects(self.page, reverse("samples_vial", args=[7]))
        self.assertEqual((Event.objects.count(), Event.objects.get().vials.count()), (1, 3))

    def test_there_is_nothing_to_choose_when_the_event_has_more_vials(self):
        """With another day, the new vial is from another event. The others stay as they are."""
        there = make_sample(vial=6, eventDate="2019", identifiedBy="Roe, Rick", dateIdentified="2020", species="Alius unus")
        Vial.objects.filter(number=5).update(event=there.vial.event)
        self.add_page(there)
        self.assertNotContains(self.page, 'name="only"')
        self.send(**MINOR, eventDate="2021")   # the day that it was identified on came along
        self.assertEqual(self.problems(), {"dateIdentified": "That is before it was collected: 2021."})
        self.send(dateIdentified="2022")
        self.assertSaved("Saved as vial 7. Write this number on it.")
        self.assertEqual([vial.event.eventDate for vial in Vial.objects.select_related("event").order_by("number")], ["2019", "2019", "2021"])

    def test_that_one_is_corrected_in_the_meantime(self):
        self.add_page(self.there)
        editing.save_vial(self.there.vial_id, {"country": ("Norway", "Sweden"), "locality": ("Old Mill", "New Mill")}, self.superuser)
        self.send(**MINOR, country="Finland")
        self.assertEqual(self.problems(), {"country": "This was changed to “Sweden” in the meantime."})
        self.send(country="Sweden")
        self.assertSaved("Saved as vial 6. Write this number on it.")
        self.assertEqual(Vial.objects.get(number=6).event, Vial.objects.get(number=5).event)


class NewBeetleTests(AddPageCase):
    def open_page(self, sample):
        self.page = self.client.get(reverse("samples_add_beetle", args=[sample.pk]))

    def test_another_one_in_the_vial(self):
        sample = make_sample(vial=5, species="Alius unus", identifiedBy="Roe, Rick", eventDate="2019")
        self.assertContains(self.client.get(reverse("samples_vial", args=[5])), "Add a beetle</a>")
        self.open_page(sample)
        self.assertContains(self.page, "Add a beetle to vial 5</h1>")
        for field in ("country", "number"):
            self.assertNotIn(field, Form(self.page, "sample-form").values)
        self.send(dateIdentified="2018")
        self.assertEqual(self.problems(), {"scientificName": EMPTY, "individualCount": EMPTY, "dateIdentified": "That is before it was collected: 2019."})
        self.send(scientificName="Fictus minor", dateIdentified="2020", individualCount="4")
        new = Sample.objects.latest("pk")
        self.assertSaved("Saved in vial 5.")
        self.assertRedirects(self.page, reverse("samples_vial", args=[5]))
        self.assertEqual((new.vial, new.individualCount, new.current.taxon, new.current.identifiedBy), (sample.vial, 4, self.minor, "Roe, Rick"))
        self.assertEqual(self.client.get(reverse("samples_vial", args=[5])).context["beetles"][1]["sample"], new)

    def test_who_identified_the_other_one_says_nothing_alone(self):
        """It came along by itself. What somebody types there does."""
        sample = make_sample(vial=5, species="Alius unus", identifiedBy="Roe, Rick", dateIdentified="2018-07")
        for typed, said in (({}, []), ({"identifiedBy": "Doe, Jane"}, [("Doe, Jane", "2018-07")])):
            self.open_page(sample)
            self.assertEqual(Form(self.page, "sample-form").values["identifiedBy"], "Roe, Rick")
            self.send(individualCount="1", **typed)
            self.send()
            self.assertSaved("Saved in vial 5.")
            self.assertEqual([*Identification.objects.filter(sample=Sample.objects.latest("pk")).values_list("identifiedBy", "dateIdentified")], said)

    def test_pressed_twice(self):
        sample = make_sample(vial=5)
        self.open_page(sample)
        opened = self.page
        self.send(**MINOR)
        self.page = opened
        self.send(**MINOR)
        self.assertEqual(self.problems(), {"": "You have saved this already, as vial 5. Save again to add one more."})
        self.assertEqual(Sample.objects.count(), 2)

    def test_a_pin_holds_one(self):
        pin = make_sample(vial=None)
        self.assertNotContains(self.client.get(reverse("samples_record", args=[pin.pk])), "Add a beetle</a>")
