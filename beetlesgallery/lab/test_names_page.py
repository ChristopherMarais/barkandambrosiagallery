"""Samples, Names (name_views.py): who may open it, what is in the three lists, and deciding about a name."""
import html
import json
import re
from unittest import mock

from django.db import connection
from django.template import Context, Template
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.areas import (
    SAMPLES_BROWSE, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_NAMES, SAMPLES_PRIVATE, TAXONOMY_BROWSE)
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.site_sections import BY_KEY, menu_sections, section_url, visible_tabs
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.lab import name_views, names
from beetlesgallery.lab.models import Name
from beetlesgallery.lab.rows import Row, put_rows
from beetlesgallery.lab.test_names import ID, ours
from beetlesgallery.lab.testing import every_address, make_sample, person
from beetlesgallery.lab.visible import visible_samples

URL = "/samples/names/"
FETCH = {"X-Requested-With": "XMLHttpRequest"}


def text(page):
    return " ".join(strip_tags(page.replace("<", " <")).split())


class NamesPageCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.decider = person("decider", SAMPLES_NAMES)   # and nothing else
        self.client.force_login(self.decider)
        ours("Fictus minor", older={"Vetus parvus": "Elder, 1850"})
        ours("Fictus sp. undetermined", author="Fictus sp. undetermined")

    def at_lab(self, number, written, samples=1, **row):
        put_rows("taxa", [Row(number, {"scientificName": written, "taxonRank": "species", **row})])
        names.look_again()
        name = Name.objects.get(pk=number)
        for _ in range(samples):
            make_sample(name=name, taxon_id=name.taxon_id, public=False)

    def rows(self, **query):
        """The list as a person reads it, a line for each name."""
        self.answer = self.client.get(URL, query)
        self.assertEqual(self.answer.status_code, 200)
        return [text(row) for row in re.findall(r"<li [^>]*data-name=.*?</li>", self.answer.content.decode(), re.S)]

    def counts(self):
        page = self.client.get(URL).content.decode()
        return tuple(int(n) for n in re.findall(r'data-count="\w+">(\d+)<', page))

    def say(self, number, stamp="", **data):
        return self.client.post(reverse("samples_name", args=[number]), {"stamp": stamp, **data}, headers=FETCH)


class AccessTests(NamesPageCase):
    def test_who_may_open_it(self):
        self.at_lab(1, "Fictus minorr")
        self.client.logout()
        self.assertRedirectsToLogin(self.client.get(URL))
        editor = person("editor", SAMPLES_EDIT)   # who edits samples does not decide by that alone
        others = [person(f"with {key}", key) for key in (SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_DOWNLOAD, SAMPLES_LOAD)]
        for user in (self.user, self.staff, editor, *others):
            self.client.force_login(user)
            self.assertEqual(self.client.get(URL).status_code, 403, user)
            self.assertEqual(self.client.get(reverse("samples_species"), {"q": "fictus"}).status_code, 200 if user == editor else 403, user)   # for the forms
            self.assertEqual(self.say(1, taxon=ID + "Fictus minor").status_code, 403, user)
        self.assertIsNone(Name.objects.get().taxon_id)
        for user in (self.decider, self.superuser):
            self.client.force_login(user)
            self.assertIn("no-store", self.client.get(URL)["Cache-Control"])
            self.assertEqual(self.client.get(reverse("samples_species"), {"q": "fictus"}).status_code, 200)

    def test_editing_comes_with_seeing_all_samples_but_not_with_loading_or_deciding(self):
        editor = person("editor", SAMPLES_EDIT)
        self.assertTrue(areas.has_area(editor, SAMPLES_BROWSE) and areas.has_area(editor, SAMPLES_PRIVATE))
        self.assertFalse(areas.has_area(editor, SAMPLES_LOAD) or areas.has_area(editor, SAMPLES_NAMES))
        self.assertFalse(areas.has_area(person("lab", SAMPLES_PRIVATE), SAMPLES_EDIT))
        make_sample(public=False)
        self.assertEqual(visible_samples(editor).count(), 1)

    def test_who_only_decides_gets_no_other_page_of_the_section(self):
        """Each address, also one that is added later: it is refused, unless somebody writes it down here."""
        make_sample(id=1, vial=1, species="Fictus minor")
        self.assertEqual(visible_samples(self.decider).count(), 0)
        refused = [one for one in every_address() if one.name not in ("samples_names", "samples_name", "samples_species")]
        self.assertGreater(len(refused), 15)
        for one in refused:
            address = reverse(one.name, args=[1] * len(one.pattern.converters))
            for answer in (self.client.get(address), self.client.post(address)):
                if one.name == "samples_switch_day":   # only for superusers: everybody else is asked to sign in as one
                    self.assertRedirectsToLogin(answer)
                else:
                    self.assertEqual(answer.status_code, 403, one.name)

    def test_the_section_leads_who_only_decides_to_this_page(self):
        samples = BY_KEY["samples"]
        self.assertIn(samples, menu_sections(self.decider))
        self.assertEqual((section_url(samples, self.decider), [tab.key for tab in visible_tabs(samples, self.decider)]), (URL, ["names"]))
        self.assertNotIn(samples, menu_sections(self.user))
        self.assertContains(self.client.get("/"), f'href="{URL}"')
        self.assertNotContains(self.client.get(URL), 'data-testid="tab-samples-')   # one page: no strip of tabs

    def test_the_search_says_nothing_about_samples_to_who_only_decides(self):
        make_sample(species="Fictus minor"), make_sample(species="Fictus minor", public=False)
        both = person("both", SAMPLES_NAMES, SAMPLES_BROWSE)
        for user, says in ((self.decider, False), (both, True)):
            self.client.force_login(user)
            found = text(self.client.get(reverse("samples_species"), {"q": "fictus minor", "decide": "1"}).content.decode())
            self.assertIn("Fictus minor Nobody, 1900", found)
            self.assertEqual("1 sample" in found, says, found)
            self.assertNotIn("2 samples", found)


class ListTests(NamesPageCase):
    def test_what_is_to_decide(self):
        ours("Alius parvus", author="Other, 1900")
        self.at_lab(1, "Fictus minor Nobody, 1900")                        # found
        self.at_lab(2, "Fictus minorr", samples=2)
        self.at_lab(3, "Fictus parvus Elder, 1850", taxonTribe="Fictini", samples=3)
        self.at_lab(4, "Fictus absens", samples=0)                         # nobody has used it
        self.at_lab(5, "Fictus absens Nobody")
        self.at_lab(6, "Papilionidae", taxonRank="family")
        self.at_lab(7, "Fictus minor Nobody, 1950")
        self.at_lab(8, "Fictus minor", acceptedNameUsage="Alius parvus")
        self.assertEqual(self.rows(), [
            "Fictus parvus Elder, 1850 3 samples Not found, but it looks like: Fictus minor Nobody, 1900 before: Vetus parvus Elder, 1850 "
            "It is this one Not in our list Search our list",
            "Fictus minorr 2 samples Not found, but it looks like: Fictus minor Nobody, 1900 It is this one Not in our list Search our list",
            "Fictus absens Nobody 1 sample Not found. The group it is in: Fictus sp. undetermined It is this one Not in our list Search our list",
            "Fictus minor 1 sample The lab also has it as Alius parvus It can be: Fictus minor Nobody, 1900 It is this one Alius parvus Other, 1900 "
            "It is this one Not in our list Search our list",
            "Fictus minor Nobody, 1950 1 sample The same name, but from another year: Fictus minor Nobody, 1900 It is this one Not in our list Search our list",
            "Papilionidae 1 sample Not found. Not in our list Search our list",
        ])
        self.assertEqual(self.counts(), (6, 0, 1))

    def test_who_decides_can_look_at_a_species_first(self):
        """Beside this page, at each one that the name can be, and at the one that it is."""
        ours("Alius parvus", author="Other, 1900")
        self.at_lab(1, "Fictus minor", acceptedNameUsage="Alius parvus")   # it can be two
        self.at_lab(2, "Alius parvus")

        def looks(which):
            page = self.client.get(URL, {"show": which}).content.decode()
            return re.findall(rf'<a href="{reverse("taxonomy_browser")}\?species=([^"]*)" target="_blank"', page)

        there = {"decide": ["made-up%20Fictus%20minor", "made-up%20Alius%20parvus"], "found": ["made-up%20Alius%20parvus"]}
        self.assertEqual({which: looks(which) for which in there}, there)
        self.assertIn('aria-label="Look at Alius parvus in the Taxonomy browser"', self.say(1, taxon=ID + "Alius parvus").content.decode())
        AreaGrant.objects.create(user=self.decider, area=TAXONOMY_BROWSE, allowed=False)
        self.assertEqual((looks("decided"), looks("found")), ([], []))
        self.assertNotIn("Look at ", self.say(1, undo="1").content.decode())

    def test_what_was_found_and_decided(self):
        self.at_lab(1, "Vetus parvus")
        self.at_lab(2, "Fictus minorr")
        self.at_lab(3, "Papilio absens")
        self.at_lab(4, "Fictus", taxonRank="genus")
        self.say(3, taxon="")
        self.say(2, taxon=ID + "Fictus minor")
        self.assertEqual([row.partition(" Not in our list")[0] for row in self.rows(show="found")], [
            "Fictus 1 sample Fictus sp. undetermined Only the group is known Change",
            "Vetus parvus 1 sample Fictus minor Nobody, 1900 An older name Change"])
        decided = self.rows(show="decided")
        self.assertRegex(decided[0], r"^Fictus minorr 1 sample Fictus minor Nobody, 1900 decider, \d+ \w+ \d{4} Undo Change ")
        self.assertRegex(decided[1], r"^Papilio absens 1 sample Not in our species list decider, \d+ \w+ \d{4} Undo Change Search our list$")
        self.assertEqual(self.counts(), (0, 2, 2))
        self.assertEqual(self.rows(), [])
        self.assertContains(self.answer, "Nothing to decide")

    def test_what_was_found_under_a_name_that_is_not_in_our_list_any_more(self):
        self.at_lab(1, "Vetus parvus")
        names.Synonym.objects.all().delete()
        names.look_again()
        self.assertIn("Fictus minor Nobody, 1900 Found earlier", self.rows(show="found")[0])

    def test_find_a_name_in_a_list(self):
        self.at_lab(1, "Fictus minorr")
        self.at_lab(2, "Papilio absens")
        for said in (" papilio ", "abs PAP", "(absens)"):
            self.assertEqual([row.split(" 1 ")[0] for row in self.rows(q=said)], ["Papilio absens"], said)
        for said in ("nothing like it", "apilio", "papilio minor", "???"):
            self.assertEqual(self.rows(q=said), [], said)
        self.assertContains(self.answer, "No name in this list has these letters")
        self.rows(show="anything else", q="a\0b", page="x")   # and nobody can break it

    def test_fifty_on_a_page_in_the_same_number_of_queries(self):
        self.at_lab(1000, "Fictus minorr")
        self.rows()   # the first time, more is looked up for the menus
        with CaptureQueriesContext(connection) as for_one:
            self.rows()
        put_rows("taxa", [Row(n, {"scientificName": f"Fictus minorr Nobody {n}"}) for n in range(1, 60)])
        names.look_again()
        for name in Name.objects.exclude(pk=1000):
            make_sample(name=name)
        with CaptureQueriesContext(connection) as for_fifty:
            self.assertEqual(len(self.rows()), 50)
        self.assertEqual(len(for_fifty), len(for_one))
        self.assertEqual(len(self.rows(page=2)), 10)

    def test_the_next_page_skips_nothing(self):
        """What somebody decides goes to another list. The next page goes on where this one ended all the same."""
        def numbers(page):
            return [int(number) for number in re.findall(r'data-name="(\d+)"', page)]

        for n in range(1, 8):
            self.at_lab(n, f"Papilio absens {n}")
            self.at_lab(n + 10, f"Fictus minor {n}")
        with mock.patch.object(name_views, "PER_PAGE", 3):
            for which, first in (("decide", 1), ("found", 11)):
                page = self.client.get(URL, {"show": which}).content.decode()
                self.assertEqual(numbers(page), [first, first + 1, first + 2])
                for number in numbers(page):
                    self.say(number, taxon="")
                following = html.unescape(re.search(r'href="(\?[^"]*page=2[^"]*)#names"', page)[1])
                self.assertEqual(numbers(self.client.get(URL + following).content.decode()), [first + 3, first + 4, first + 5])
                self.assertEqual(numbers(self.client.get(URL, {"show": which}).content.decode()), [first + 3, first + 4, first + 5])
        self.assertEqual(self.counts(), (4, 6, 4))
        for since in ("x", "-1", "9" * 30):   # and nobody can break it
            self.rows(since=since)


class NumberTests(NamesPageCase):
    """How many samples have a name: all of them, because all follow. The link is only to those that somebody may see."""

    def shown(self, user, which="decide"):
        """{a name: (what it says about its samples, {the words of a link: how many samples are behind it})}"""
        self.client.force_login(user)
        found = {}
        for row in re.findall(r"<li [^>]*data-name=.*?</li>", self.client.get(URL, {"show": which}).content.decode(), re.S):
            says = re.search(r'<(a|span) [^>]*data-testid="its-samples">.*?</\1>', row, re.S)[0]
            found[text(row).partition(" sample")[0].rpartition(" ")[0]] = text(says), {
                text(words): self.client.get(html.unescape(address)).context["page"].paginator.count
                for address, words in re.findall(r'<a href="([^"]+)"[^>]*>(.*?)</a>', says, re.S)}
        return found

    def test_the_link_is_to_what_somebody_may_see(self):
        self.at_lab(1, "Papilio absens", samples=3)   # none of them is public
        self.at_lab(2, "Papilio novus", samples=2)
        make_sample(name=Name.objects.get(pk=2))
        self.at_lab(3, "Papilio parvus", samples=0)
        make_sample(name=Name.objects.get(pk=3))
        only_names = {"Papilio absens": ("3 samples", {}), "Papilio novus": ("3 samples", {}), "Papilio parvus": ("1 sample", {})}
        self.assertEqual(self.shown(self.decider), only_names)
        self.assertEqual(self.shown(person("reader", SAMPLES_NAMES, SAMPLES_BROWSE)), only_names | {
            "Papilio novus": ("3 samples, 1 public", {"1 public": 1}), "Papilio parvus": ("1 sample", {"1 sample": 1})})
        self.assertEqual(self.shown(person("lab", SAMPLES_NAMES, SAMPLES_PRIVATE)), {
            "Papilio absens": ("3 samples", {"3 samples": 3}), "Papilio novus": ("3 samples", {"3 samples": 3}),
            "Papilio parvus": ("1 sample", {"1 sample": 1})})

    def test_it_stays_like_that_when_somebody_decides(self):
        self.at_lab(1, "Papilio absens", samples=2)
        make_sample(name=Name.objects.get(pk=1))
        self.assertNotIn("?name=1", self.say(1, taxon="").content.decode())
        self.client.force_login(person("reader", SAMPLES_NAMES, SAMPLES_BROWSE))
        self.assertIn("3 samples, 1 public", text(self.say(1, Name.objects.get(pk=1).stamp, undo="1").content.decode()))

    def test_a_name_without_samples_leads_nowhere(self):
        self.at_lab(1, "Papilio absens")
        self.say(1, taxon="")
        Name.objects.get(pk=1).identifications.update(name=None)
        self.assertEqual(self.shown(self.superuser, "decided"), {"Papilio absens": ("0 samples", {})})


class SayTests(NamesPageCase):
    def test_say_what_it_is(self):
        self.at_lab(1, "Fictus minorr")
        self.at_lab(2, "Papilio absens")
        answer = self.say(1, taxon=ID + "Fictus minor")
        name = Name.objects.get(pk=1)
        self.assertEqual((name.taxon_id, name.decided_by, set(name.identifications.values_list("taxon", flat=True))),
                         (ID + "Fictus minor", self.decider, {ID + "Fictus minor"}))
        self.assertTrue(text(answer.content.decode()).startswith("Fictus minorr 1 sample Fictus minor Nobody, 1900 decider,"))
        self.assertEqual(json.loads(answer.context["counts"]), {"decide": 1, "decided": 1, "found": 0})
        answer = self.say(1, name.stamp, undo="1")
        self.assertIn("Not found, but it looks like:", text(answer.content.decode()))
        self.assertEqual(json.loads(answer.context["counts"]), {"decide": 2, "decided": 0, "found": 0})

    def test_somebody_else_was_first(self):
        self.at_lab(1, "Fictus minorr")
        self.say(1, taxon=ID + "Fictus minor")
        answer = self.say(1, taxon="")
        self.assertContains(answer, "This was decided in the meantime.")
        self.assertIn("Fictus minor Nobody, 1900 decider,", text(answer.content.decode()))
        self.assertEqual(Name.objects.get().taxon_id, ID + "Fictus minor")

    def test_answers_that_are_not_possible(self):
        self.at_lab(1, "Fictus minorr")
        self.assertEqual(self.say(1).status_code, 400)
        self.assertEqual(self.say(1, taxon="no such species").status_code, 400)
        self.assertEqual(self.say(2, taxon="").status_code, 404)
        self.assertEqual(self.client.get(reverse("samples_name", args=[1])).status_code, 405)
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_without_scripts(self):
        self.at_lab(1, "Fictus minorr")
        for problem in (False, True):
            answer = self.client.post(reverse("samples_name", args=[1]), {"stamp": "", "taxon": ""}, follow=True)
            self.assertRedirects(answer, URL)
            (self.assertContains if problem else self.assertNotContains)(answer, "This was decided")

    def test_search_in_our_list(self):
        found = self.client.get(reverse("samples_species"), {"q": "vetus"})
        self.assertContains(found, f'value="{ID}Fictus minor"')
        self.assertEqual(text(found.content.decode()), "Fictus minor Nobody, 1900 before: Vetus parvus")
        self.assertEqual(text(self.client.get(reverse("samples_species"), {"q": "absens"}).content.decode()), "Nothing found.")
        self.assertEqual(text(self.client.get(reverse("samples_species")).content.decode()), "")


class ItalicsTests(SimpleTestCase):
    def test_genus_and_species_are_in_italics(self):
        for name, rank, expected in (
            ("Fictus minor Nobody, 1900", "species", "<i>Fictus minor</i> Nobody, 1900"),
            ("Fictus minor", "", "<i>Fictus minor</i>"),
            ("Fictus minor alter (Nobody, 1900)", "", "<i>Fictus minor alter</i> (Nobody, 1900)"),
            ("Fictus Nobody, 1900", "genus", "<i>Fictus</i> Nobody, 1900"),
            ("Fictus sp. undetermined", "species", "<i>Fictus</i> sp. undetermined"),
            ("Fictus sp_1", "morphospecies", "<i>Fictus</i> sp_1"),
            ("Fictini sp. undetermined", "species", "Fictini sp. undetermined"),
            ("Fictidae Nobody, 1802", "family", "Fictidae Nobody, 1802"),
            ("Coleoptera", "order", "Coleoptera"),
            ("Coleoptera", None, "Coleoptera"),
            ("<b>Fictus</b> minor", "species", "<i>&lt;b&gt;Fictus&lt;/b&gt; minor</i>"),
            ("", "", ""), (None, None, ""),
        ):
            shown = Template("{% load lab_names %}{{ name|scientific:rank }}").render(Context({"name": name, "rank": rank}))
            self.assertEqual(shown, expected, name)
