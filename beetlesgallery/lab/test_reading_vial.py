"""Reading the page of a vial: what it says first, what the beetles say, and the links to and from it."""
import html
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.areas import ANNOTATE, SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_PRIVATE, TAXONOMY_BROWSE, UPLOAD
from beetlesgallery.beetles_app.models import AreaGrant, Taxon
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, elsewhere, links
from .models import LONG_AGO, Load, Sample, SwitchDay, Update, Vial
from .test_links import words
from .testing import make_sample, make_species, person


def said(page):
    """What somebody reads in it."""
    return " ".join(html.unescape(words(page.content.decode())).replace(" .", ".").replace(" ,", ",").split())


def without_tips(page):
    """What somebody reads who does not open the panel behind the info button."""
    text = page.content.decode()
    page.content = (text.partition("<dialog")[0] + text.partition("</dialog>")[2]).encode()
    return said(page)


def between(page, testid):
    """What the card with this data-testid says."""
    return " ".join(html.unescape(words("<" + page.content.decode().partition(f'data-testid="{testid}"')[2].partition("</article>")[0])).split())


class ReadingCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.reader = person("reader", SAMPLES_BROWSE, TAXONOMY_BROWSE)
        self.insider = person("insider", SAMPLES_PRIVATE)
        self.editor = person("editor", SAMPLES_EDIT, TAXONOMY_BROWSE)

    def get(self, user, name, *args, **query):
        self.client.force_login(user)
        return self.client.get(reverse(name, args=args), query)

    def vial(self, user, number=12):
        return self.get(user, "samples_vial", number)


class TopTests(ReadingCase):
    def test_where_when_and_who_are_under_the_title(self):
        make_sample(id=1, vial=12, locality="Old Mill", county="Clay", country="Freedonia", eventDate="2017-06-14", recordedBy="Doe, Jane")
        make_sample(id=2, vial=12)
        self.assertIn("Vial 12 Old Mill, Clay, Freedonia, 14 Jun 2017, Doe, Jane 2 samples in this vial.", without_tips(self.vial(self.reader)))

    def test_a_pin_says_the_same_and_that_it_is_not_in_a_vial(self):
        make_sample(id=7, country="Freedonia", eventDate="2017")
        self.assertIn("Record 7 Freedonia, 2017 Not in a vial.", without_tips(self.get(self.reader, "samples_record", 7)))

    def test_nothing_written_down_leaves_no_empty_line(self):
        make_sample(id=1, vial=12)
        page = self.vial(self.reader)
        self.assertNotContains(page, 'data-testid="where"')
        self.assertIn("1 sample in this vial.", said(page))

    def test_each_card_names_its_vial(self):
        make_sample(id=1, vial=12)
        make_sample(id=7)
        self.assertIn("Vial 12, record 1", said(self.vial(self.reader)))
        pin = said(self.get(self.reader, "samples_record", 7))
        self.assertIn("Record 7", pin)
        self.assertNotIn("record 7", pin)

    def test_the_numbers_beside_a_beetle_are_of_its_species(self):
        from beetlesgallery.beetles_app.testing import make_beetle
        species = make_species("Fictus minor")
        AreaGrant.objects.bulk_create([AreaGrant(user=self.reader, area=key) for key in ("images.browse", "images.details")], ignore_conflicts=True)
        make_beetle(taxon=species)
        make_sample(id=1, vial=12, species="Fictus minor")
        make_sample(id=2, vial=13, species="Fictus minor")
        page = said(self.vial(self.reader))
        self.assertIn("1 image of this species", page)
        self.assertIn("2 samples of this species", page)


class CardTests(ReadingCase):
    def test_earlier_identifications_are_in_the_card_of_their_beetle(self):
        make_sample(id=1, vial=12, species="Alius unus")
        one = make_sample(id=2, vial=12, species="Fictus minor")
        one.identifications.create(scientificName="Vetus primus", is_current=False)
        one.identifications.create(scientificName="Antiquus prior", is_current=False, identifiedBy="Ames, Bo",
                                   dateIdentified="2001-02-03", identificationRemarks="seen by night")
        page = self.vial(self.reader)
        first, second = (" ".join(words("<" + card.partition("</article>")[0]).split()) for card in page.content.decode().split('data-testid="beetle"')[1:3])
        self.assertIn("Before Antiquus prior not in our list Ames, Bo, 3 Feb 2001 seen by night Vetus primus not in our list", second)   # the latest first
        self.assertNotIn("Before", first)
        self.assertNotContains(page, "Earlier identifications")

    def test_identify_as_long_as_nobody_has_said(self):
        SwitchDay.objects.create()
        make_sample(id=1, vial=12)
        make_sample(id=2, vial=13, species="Fictus minor")
        make_sample(id=3, vial=14, verbatimIdentification="Fictus?")
        for number, button in ((12, "Identify"), (13, "Identify again"), (14, "Identify again")):
            self.assertIn(f"Edit {button} More", said(self.vial(self.editor, number)))

    def test_the_owner_is_one_line(self):
        make_sample(id=1, vial=12, rightsHolder="UF", ownerInstitutionCode="UF", institutionCode="MUS", collectionCode="Beetles")
        page = self.vial(self.reader)
        self.assertEqual([pair for pair in page.context["own"] if pair[0] == "Owner"], [("Owner", "UF, MUS, Beetles")])
        for label in ("Institution", "Collection", "Owner of the data"):
            self.assertNotContains(page, f">{label}<")

    def test_a_beetle_that_came_from_elsewhere_says_so(self):
        make_sample(id=9001, vial=5, individualCount=3, sex="3 f")
        make_sample(id=9002, vial=12)
        editing.start()   # after the samples, with high numbers: it restarts the numbering at the highest one
        boss = person("boss", SAMPLES_EDIT)
        taken = editing.move(9001, 12, boss, some=(1, "1 f"))
        page = self.vial(self.insider, 12)
        card = page.content.decode().split(f'id="record-{taken.pk}"')[1].partition("</article>")[0]
        for text in ("Was in vial 5", "Taken from record 9001", f'href="{reverse("samples_vial", args=[5])}"',
                     f'href="{reverse("samples_record", args=[9001])}"'):
            self.assertIn(text, card if text.startswith("href") else " ".join(words("<" + card).split()))
        for reader in (self.reader,):
            other = self.vial(reader, 12)
            self.assertNotContains(other, "Was in")
            self.assertNotContains(other, "Taken from")

    def test_the_latest_vial_that_it_was_in(self):
        SwitchDay.objects.create()
        make_sample(id=1, vial=5)
        make_sample(id=2, vial=6)
        make_sample(id=3, vial=7)
        editing.move(1, 6, self.editor)
        editing.move(1, 7, self.editor)
        page = said(self.vial(self.insider, 7))
        self.assertIn("Was in vial 6", page)
        self.assertNotIn("Was in vial 5", page)

    def test_a_number_that_no_vial_has_any_more_is_no_link(self):
        SwitchDay.objects.create()
        make_sample(id=1, vial=5)
        make_sample(id=2, vial=6)
        editing.move(1, 6, self.editor)
        Vial.objects.filter(number=5).update(number=55)
        page = self.vial(self.insider, 6)
        self.assertContains(page, "Was in vial 5")
        self.assertNotContains(page, f'href="{reverse("samples_vial", args=[5])}"')


class BadgeTests(ReadingCase):
    def setUp(self):
        super().setUp()
        self.later = timezone.now().date() + timedelta(days=400)
        make_sample(id=1, vial=12, public=False)
        Vial.objects.update(public_from=self.later)

    def test_the_badge_says_until_when(self):
        day = f"{self.later.day} {self.later:%b %Y}"
        self.assertIn(f"Not public until {day}", said(self.vial(self.insider)))
        self.assertContains(self.get(self.insider, "samples"), f'title="Not public until {day}"')

    def test_without_a_day_it_says_not_public(self):
        Vial.objects.update(public_from=None)
        self.assertNotContains(self.vial(self.insider), "Not public until")
        self.assertContains(self.get(self.insider, "samples"), 'title="Not public"')


class PutBackTests(ReadingCase):
    def test_beside_put_back_that_it_will_be_public(self):
        SwitchDay.objects.create()
        make_sample(id=1, vial=12, gone_since="2026-01-01T00:00:00Z")
        make_sample(id=2, vial=13, public=False, gone_since="2026-01-01T00:00:00Z")
        self.assertIn("Put back It will be public, like the vial.", said(self.vial(self.editor, 12)))
        self.assertNotIn("It will be public", said(self.vial(self.editor, 13)))


class UpdatesTests(ReadingCase):
    def test_what_came_with_a_copy_has_the_day_of_the_copy(self):
        make_sample(id=1, vial=12)
        load = Load.objects.create(file_name="made-up")
        Update.objects.create(load=load, table="resources", number=1, kind="updated", made_at="2026-03-04T18:12:00Z")
        page = said(self.vial(self.insider))
        self.assertIn("In the copy that was loaded on 4 Mar 2026, record 1: Updated", page)
        self.assertNotIn("18:12", page)
        self.assertNotIn("the lab, record", page)


class PhotoTests(ReadingCase):
    def test_how_a_photo_gets_here_is_for_who_edits_samples_too(self):
        make_sample(id=1, vial=12)
        page = self.vial(self.editor)
        self.assertContains(page, 'data-testid="for-a-photo"')
        self.assertContains(page, "Vial_12")
        for sign in ("for-a-photo", "about-photos"):
            self.assertNotContains(self.vial(self.reader), sign)
        for user, where in ((self.editor, ""), (person("uploader", SAMPLES_BROWSE, UPLOAD), " Type it in the column “depicts_specimen” when you upload images."),
                            (person("annotator", SAMPLES_EDIT, ANNOTATE), " Type it in Annotate."),
                            (self.superuser, " Type it in the column “depicts_specimen” when you upload images, or later in Annotate.")):
            page = self.vial(user)
            tip = page.content.decode().split('data-testid="about-photos"')[1].split("</div>")[0]
            self.assertIn("Specimen ID for photos: Vial_12", said(page), user)
            self.assertEqual(" ".join(words(f"<div{tip}").split()).replace(" .", ".").replace(" ,", ","),
                             f"Images A photo appears here when it has the specimen ID that stands under “Images”.{where}", user)
            for address, there in ((reverse("images_data"), "upload" in where), (reverse("tool_annotate"), "Annotate" in where)):
                self.assertEqual(f'href="{address}"' in tip, there, (user, address))


class PinTests(ReadingCase):
    def test_what_a_pin_is_called(self):
        """It says that it is not in a vial, and nothing further down that it is one."""
        make_sample(id=1, vial=12, storageLocation="Hall 2")
        make_sample(id=2, storageLocation="Hall 3")
        self.assertIn("This vial Kept at Hall 2", said(self.vial(self.reader)))
        pin = said(self.get(self.reader, "samples_record", 2))
        self.assertIn("This pin or slide Kept at Hall 3", pin)
        self.assertNotIn("This vial", pin)

    def test_that_a_beetle_can_go_on_a_pin(self):
        SwitchDay.objects.create()
        make_sample(id=1, vial=12)
        make_sample(id=2)
        self.assertIn("Move to another vial or a pin Remove", said(self.vial(self.editor)))
        self.assertIn("Move to a vial Remove", said(self.get(self.editor, "samples_record", 2)))


class FromALinkTests(ReadingCase):
    def test_a_link_to_a_beetle(self):
        """One to the first opens the page at its top: what is written above it is about it too. One to another says which it is."""
        for number in (1, 2):
            make_sample(id=number, vial=12)
        page = self.vial(self.reader).content.decode()
        self.assertIn('[id^="record-"]:first-child { scroll-margin-top: 100vh }', page)
        self.assertIn('[id^="record-"]:target:not(:only-child) { outline', page)
        before = page.index('id="record-1"')
        self.assertRegex(page[:before], r'<div class="mt-4 space-y-4">\s*<article class="card scroll-mt-32" $')   # the first child


class LinkTests(ReadingCase):
    def test_no_link_to_all_images_for_an_entry_without_genus_and_species(self):
        from beetlesgallery.beetles_app.testing import make_beetle
        make_beetle(taxon=make_species("Aliud unum"))
        AreaGrant.objects.bulk_create([AreaGrant(user=self.reader, area=key) for key in ("images.browse", "images.details")], ignore_conflicts=True)
        make_species("Fictus minor")
        Taxon.objects.filter(scientific_name="Fictus minor").update(genus="", species="")
        make_sample(id=1, vial=12, species="Fictus minor")
        page = self.vial(self.reader)
        self.assertNotContains(page, 'data-testid="species-images"')
        self.assertNotContains(self.get(self.reader, "samples", species="Fictus minor"), "1 image<")

    def test_tools_for_an_entry_without_groups(self):
        make_species("Fictus minor", genus="", tribe="", subfamily="")
        sample = make_sample(id=1, vial=12, species="Fictus minor")
        self.assertTrue(elsewhere.tools(self.reader, Sample.objects.get(pk=sample.pk)))
        make_species("Fictus sp. undetermined", genus="", tribe="", subfamily="")   # nor is it a species: the key begins at its first question
        sample, boss = make_sample(id=2, vial=12, species="Fictus sp. undetermined"), get_user_model()(is_superuser=True)
        self.assertIn(("Identification key", reverse("ai_key")), elsewhere.tools(boss, Sample.objects.get(pk=sample.pk)))

    def test_a_subtribe_is_not_shown_as_a_genus(self):
        entry = make_species("Fictina sp. undetermined", genus="Fictina", subtribe="Fictina", species="")
        self.assertEqual([name for _, name, _ in elsewhere.groups_of(entry, self.reader)], ["Madeupinae", "Madeupini"])

    def test_not_identified_once(self):
        one, two = make_sample(id=1, vial=12), make_sample(id=2, vial=12, identifiedBy="Ames, Bo")
        samples = links.samples_with([("vial", 12)], self.insider)
        self.assertEqual([sample.pk for sample in samples], [one.pk, two.pk])
        self.assertEqual(len(links.in_short(("vial", 12), samples)["kinds"]), 1)

    def test_annotate_tells_who_sees_private_samples_what_is_empty_or_removed(self):
        make_sample(id=1, vial=13, gone_since="2026-01-01T00:00:00Z")
        for specimen, told, others in (("Vial_13", "Vial 13 is empty.", "Samples has no vial 13."),
                                       ("UFFE 1", "Record 1 was removed.", "Samples has no record 1."),
                                       ("UFFE 99", "Samples has no record 99.", "Samples has no record 99."),
                                       ("Vial_99", "Samples has no vial 99.", "Samples has no vial 99.")):
            self.assertEqual(said(self.get(self.insider, "samples_of", specimen=specimen)), told)
            self.assertEqual(said(self.get(self.reader, "samples_of", specimen=specimen)), others)

    def test_the_script_asks_only_about_what_can_be_a_number_of_the_lab(self):
        from django.conf import settings
        script = (settings.BASE_DIR / "beetlesgallery" / "static" / "js" / "lab_sample.js").read_text(encoding="utf-8")
        self.assertIn(r"/^\s*(vial|uffe)/i", script)

    def test_a_private_vial_leaves_no_trace_in_what_is_new(self):
        make_sample(id=1, vial=12, country="Freedonia")

        def pages():
            return [said(page) for page in (self.vial(self.reader), self.get(self.reader, "samples"))]

        before = pages()
        make_sample(id=2, vial=13, public=False)
        Vial.objects.filter(number=13).update(public_from=LONG_AGO + timedelta(days=80000))
        self.assertEqual(pages(), before)
