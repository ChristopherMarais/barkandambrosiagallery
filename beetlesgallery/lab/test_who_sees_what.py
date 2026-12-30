"""Who sees which samples (docs/samples.md): selected people only, and a private sample never shows, not even as a number."""
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import access_switches, areas, site_sections
from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.lab.testing import make_sample, person
from beetlesgallery.lab.visible import read, visible_samples, with_everything


class VisibleSamplesTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.public = make_sample()
        self.private = make_sample(public=False)

    def seen_by(self, user):
        return set(visible_samples(user))

    def test_each_kind_of_person(self):
        self.assertEqual(self.seen_by(AnonymousUser()), set())
        self.assertEqual(self.seen_by(self.user), set())
        self.assertEqual(self.seen_by(self.staff), set())
        self.assertEqual(self.seen_by(person("reader", SAMPLES_BROWSE)), {self.public})
        self.assertEqual(self.seen_by(person("lab", SAMPLES_PRIVATE)), {self.public, self.private})
        self.assertEqual(self.seen_by(self.superuser), {self.public, self.private})

    def test_taking_the_section_away_beats_seeing_private_samples(self):
        user = person("was-in-the-lab", SAMPLES_PRIVATE)
        AreaGrant.objects.create(user=user, area=SAMPLES_BROWSE, allowed=False)
        self.assertEqual(self.seen_by(user), set())

    def test_a_whole_vial_is_public_or_private(self):
        make_sample(vial=7, public=False)
        also = make_sample(vial=7)
        self.assertNotIn(also, self.seen_by(person("reader", SAMPLES_BROWSE)))

    def test_one_that_was_removed(self):
        """Its vial may have become public after it was taken out: that says nothing about this one."""
        make_sample(vial=7)
        gone = make_sample(vial=7, gone_since=timezone.now())
        reader, insider = person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE)
        for user, removed, there in ((reader, False, False), (reader, True, False), (insider, False, False), (insider, True, True)):
            self.assertEqual(gone in visible_samples(user, removed), there, (user, removed))

    def test_what_a_sample_is_now_comes_with_it(self):
        make_sample(species="Madeupus primus", is_current=False).identifications.create(scientificName="Madeupus alter")
        self.assertEqual([sample.current and sample.current.scientificName for sample in
                          visible_samples(self.superuser).select_related("current__taxon").order_by("id")],
                         [None, None, "Madeupus alter"])

    def test_reading_all_of_them_is_one_query(self):
        """Also for those that nobody has identified."""
        make_sample(species="Madeupus primus", project="Made up")
        samples = with_everything(visible_samples(self.superuser)).order_by("id")
        with self.assertNumQueries(1):
            self.assertEqual([(sample.current and sample.current.taxon.genus, sample.vial.project and sample.vial.project.name, sample.vial.event.country)
                              for sample in read(samples)], [(None, None, ""), (None, None, ""), ("Madeupus", "Made up", "")])

    def test_an_account_that_is_switched_off_sees_nothing(self):
        user = person("gone", SAMPLES_PRIVATE)
        user.is_active = False
        self.assertEqual(self.seen_by(user), set())


class PageTests(PageBehaviourCase):
    url = "/samples/"

    def page(self, user):
        self.client.force_login(user)
        return self.client.get(self.url)

    def numbers(self, user):
        counts = self.page(user).context["counts"]
        return counts["samples"], counts["vials"]

    def test_who_may_open_it(self):
        self.assertRedirectsToLogin(self.client.get(self.url))
        for user in (self.user, self.staff):
            self.assertEqual(self.page(user).status_code, 403)
        for user in (person("reader", SAMPLES_BROWSE), person("lab", SAMPLES_PRIVATE), self.superuser):
            self.assertEqual(self.page(user).status_code, 200)

    def test_the_numbers_are_of_what_the_person_may_see(self):
        make_sample(vial=1, species="Madeupus primus")
        make_sample(vial=1, species="Madeupus alter")
        make_sample(vial=2, species="Madeupus alter", public=False)
        make_sample(public=False)
        reader = person("reader", SAMPLES_BROWSE)
        self.assertEqual(self.numbers(reader), (2, 1))
        self.assertEqual(self.numbers(person("lab", SAMPLES_PRIVATE)), (4, 2))

    def test_only_private_samples_look_like_no_samples(self):
        reader = person("reader", SAMPLES_BROWSE)
        without_any = self.page(reader).content.decode()
        make_sample(public=False)
        with_private = self.page(reader).content.decode()
        for page in (without_any, with_private):
            self.assertIn('data-testid="samples-empty"', page)
            self.assertNotIn('data-testid="samples-found"', page)

    def test_nothing_on_the_way_keeps_a_copy(self):
        self.assertIn("no-store", self.page(self.superuser)["Cache-Control"])


class SwitchesAndMenusTests(PageBehaviourCase):
    def test_only_a_superuser_can_give_the_switches(self):
        for key in (SAMPLES_BROWSE, SAMPLES_PRIVATE):
            switch = areas.BY_KEY[key]
            self.assertEqual((switch.default, switch.levels), (areas.TICKED, (areas.TICKED,)))   # never open to everybody
            self.assertNotIn(key, areas.requestable())                                          # nor through a request
            self.assertNotIn(key, areas.CURATOR_AREAS)                                          # nor with "Staff"
        with self.assertRaises(access_switches.Refused):
            access_switches.set_default(SAMPLES_BROWSE, areas.ACCOUNTS, self.superuser)

    def test_a_switch_does_nothing_without_what_it_includes(self):
        pairs = [(key, part) for part, bigger in areas.INCLUDED.items() if part.startswith("samples_") for key in bigger]
        self.assertIn((SAMPLES_PRIVATE, SAMPLES_BROWSE), pairs)
        for key, part in pairs:
            user = person(f"{key} without {part}", key)
            AreaGrant.objects.create(user=user, area=part, allowed=False)
            self.assertFalse(areas.has_area(user, key), user)

    def test_the_section_is_in_the_menus_of_people_who_have_it(self):
        home = reverse("image_browser")
        for user, there in ((None, False), (self.user, False), (self.staff, False),
                            (person("reader", SAMPLES_BROWSE), True), (person("lab", SAMPLES_PRIVATE), True),
                            (self.superuser, True)):
            with self.subTest(user=str(user)):
                self.client.logout()
                if user:
                    self.client.force_login(user)
                page = self.client.get(home).content.decode()
                self.assertEqual('data-testid="home-section-samples"' in page, there)
                self.assertEqual('data-sidenav-section="samples"' in page, there)
                self.assertEqual('data-mobile-section="samples"' in page, there)
                self.assertEqual('href="/samples/"' in page, there)

    def test_its_pages_belong_to_the_section(self):
        for path in ("/samples/", "/samples/vial/12/"):
            section, tab = site_sections.find(path)
            self.assertEqual((section.key, tab.key), ("samples", "browse"))
