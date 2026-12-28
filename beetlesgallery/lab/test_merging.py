"""What somebody edited here, and the next copy of the lab's database (merging.py)."""
from datetime import timedelta

from django.utils import timezone

from beetlesgallery.beetles_app.areas import SAMPLES_BULK

from . import editing, loading, names, tables, undoing
from .at_the_lab import FROM_HERE, NAMES, RECORDS
from .merging import FIRST_HERE, HERE, LAB
from .models import LONG_AGO, Event, Identification, Load, Name, Project, Sample, Update, Vial
from .rows import all_rows
from .test_loading import LoadingCase, State
from .testing import make_species, person

BY_JANE = {"editedByUser": "jd", "dateLastModified": "2026-03-04 05:06:07"}


class MergingCase(LoadingCase):
    taxa = [{"taxonID": 5, "scientificName": "Fictus minor"}, {"taxonID": 6, "scientificName": "Fictus novus"}]
    users = [{"id": 1, "userID": "jd", "userFullName": "Doe, Jane"}]

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ann, cls.ben = person("ann"), person("ben", SAMPLES_BULK)
        for name in ("Fictus minor", "Fictus novus", "Alius unus"):
            make_species(name)

    def load(self, *samples, answer=None, **tables):
        """Load a copy, with the same `answer` to all questions."""
        load = self.check({"resources": samples, "taxa": self.taxa, "users": self.users, **tables})
        self.assertEqual((load.state, load.problem), (State.CHECKED, ""))
        self.asked = load.report["questions"]
        self.assertEqual(bool(self.asked), bool(answer), self.asked)
        return self.bring_in(load, {question["key"]: answer for question in self.asked})

    def bring_in(self, load, answers):
        Load.move(load.pk, [State.CHECKED], State.LOADING, answers=answers, by=self.ben)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem), (State.LOADED, ""))
        return load

    def ask(self, *samples, **tables):
        """The questions about a copy."""
        load = self.check({"resources": samples, "taxa": self.taxa, "users": self.users, **tables})
        self.assertEqual((load.state, load.problem), (State.CHECKED, ""))
        return load.report["questions"]

    def save(self, pk, /, **values):
        """Ann changes these fields of the sample with this record number, or of its vial or collecting event."""
        sample = Sample.objects.select_related("vial__event").get(pk=pk)
        things = {type(thing): thing for thing in (sample.vial.event, sample.vial, sample, sample.current or Identification())}
        changes = {field: (getattr(things[editing.TABLE_OF[field]], field), value) for field, value in values.items()}
        if {editing.TABLE_OF[field] for field in values} & {Event, Vial}:
            editing.save_vial(sample.vial_id, changes, self.ann)
        else:
            name = values.get("scientificName")
            editing.save_beetle(pk, changes, self.ann, name=names.typed_here(name) if name else None)

    def identify(self, pk, name, who="Poe, Pat", when="2026"):
        editing.identify_again(pk, {"scientificName": name, "identifiedBy": who, "dateIdentified": when}, self.ann, names.typed_here(name))

    def event(self, pk):
        return Event.objects.get(vials__samples=pk)

    def identified(self, pk):
        """What it is said to be, the one that counts first: [(the name, who says so, which species of ours)]."""
        return [(one.scientificName, one.identifiedBy, one.taxon_id and one.taxon.scientific_name)
                for one in Identification.objects.filter(sample=pk).order_by("-is_current", "pk")]

    def updates(self, pk, table=Update.VIAL):
        return [(update.by.username, update.values) for update in Update.objects.filter(table=table, number=pk).order_by("made_at", "pk")]


class ValueTests(MergingCase):
    row = {"uffeID": 1, "uffeVialID": 5, "locality": "Old Mil", "county": "Alachua"}

    def setUp(self):
        self.load(self.row)

    def test_what_only_we_changed_stays(self):
        self.save(1, locality="Old Mill")
        for _ in range(2):   # and the next time again
            load = self.load(self.row | {"county": "Fen", "sex": "1 f"})
            self.assertEqual((self.event(1).locality, self.event(1).county, Sample.objects.get().sex), ("Old Mill", "Fen", "1 f"))
            self.assertEqual(load.report["edited"], {"stays": [["Place", 1]], "no_place": [], "gone": [], "differ": [1]})
        self.assertEqual(self.updates(1), [("ann", {"locality": ["Old Mil", "Old Mill"]})])

    def test_the_lab_corrected_it_too(self):
        self.save(1, locality="Old Mill")
        load = self.load(self.row | {"locality": "Old Mill"})
        self.assertEqual((self.event(1).locality, load.report["edited"]["stays"], load.report["edited"]["differ"]), ("Old Mill", [], []))
        self.load(self.row | {"locality": "The old mill"})   # from now on it is the lab's again
        self.assertEqual(self.event(1).locality, "The old mill")

    def test_somebody_changed_their_mind(self):
        for place in ("Old Mill", "Old Mil"):
            self.save(1, locality=place)
        self.load(self.row | {"locality": "New Mill"})
        self.assertEqual(self.event(1).locality, "New Mill")

    def test_both_changed_it(self):
        self.save(1, locality="Old Mill")
        [question] = self.ask(self.row | {"locality": "New Mill"} | BY_JANE)
        today = timezone.localdate()
        self.assertEqual({name: question[name] for name in ("field", "was", "lab", "here", "where", "count", "answer")}, {
            "field": "Place", "was": "Old Mil", "lab": "New Mill", "here": "Old Mill", "where": [["vial", 5]], "count": 1, "answer": None})
        self.assertEqual((question["by_lab"], question["by_here"]), ("Doe, Jane, 4 Mar 2026", f"ann, {today.day} {today:%b %Y}"))

    def test_nothing_is_loaded_before_somebody_answers(self):
        self.save(1, locality="Old Mill")
        load = self.check({"resources": [self.row | {"locality": "New Mill"}], "taxa": self.taxa, "users": self.users})
        for answers in ({}, {"another": HERE}):
            Load.move(load.pk, [State.CHECKED], State.LOADING, answers=answers)
            loading.bring_in(load.pk)
            load.refresh_from_db()
            self.assertEqual((load.state, len(load.report["questions"]), self.event(1).locality), (State.CHECKED, 1, "Old Mill"))
            self.assertTrue(load.content)
        self.bring_in(load, {load.report["questions"][0]["key"]: LAB})
        self.assertEqual(self.event(1).locality, "New Mill")

    def test_somebody_edits_it_between_the_check_and_the_load(self):
        self.save(1, locality="Old Mill")
        load = self.check({"resources": [self.row | {"locality": "New Mill", "county": "Fen"}], "taxa": self.taxa, "users": self.users})
        self.assertEqual(load.report["edited"]["stays"], [])   # whether it does is the question
        answers = {load.report["questions"][0]["key"]: HERE}
        self.save(1, county="Levy")
        Load.move(load.pk, [State.CHECKED], State.LOADING, answers=answers)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, [(one["field"], one["answer"]) for one in load.report["questions"]]), (State.CHECKED, [("County", None), ("Place", HERE)]))

    def test_the_answers(self):
        """Each is written down: then the updates say how it came to what it is now."""
        for answer, place, last in ((HERE, "Old Mill", ["New Mill", "Old Mill"]), (LAB, "New Mill", ["Old Mill", "New Mill"])):
            with self.subTest(answer=answer):
                self.save(1, locality="Old Mill")
                new = self.row | {"locality": "New Mill"}
                load = self.load(new, answer=answer)
                self.assertEqual(self.event(1).locality, place)
                self.assertEqual(self.updates(1)[-1], ("ben", {"locality": last}))
                self.assertEqual(load.report["edited"]["stays"], [["Place", 1]] if answer == HERE else [])
                self.load(new)   # that is not asked again
                self.assertEqual(self.event(1).locality, place)
                self.assertEqual(self.updates(1)[-1], ("ben", {"locality": last}))
                self.load(self.row, answer=LAB if answer == HERE else None)

    def test_the_same_question_about_many(self):
        rows = [{"uffeID": number, "uffeVialID": number, "locality": "Old Mil"} for number in range(1, 9)]
        self.load(*rows)
        for number in range(1, 8):
            self.save(number, locality="Old Mill" if number < 7 else "Mill")
        load = self.load(*(row | {"locality": "New Mill"} for row in rows), answer=LAB)
        self.assertEqual([(one["here"], one["count"], one["where"]) for one in self.asked],
                         [("Old Mill", 6, [["vial", number] for number in range(1, 6)]), ("Mill", 1, [["vial", 7]])])
        self.assertEqual({*Event.objects.values_list("locality", flat=True)}, {"New Mill"})
        self.assertEqual(Update.objects.filter(load=load, table=Update.VIAL).count(), 7)

    def test_the_same_with_other_capitals_or_spaces_is_no_question(self):
        self.save(1, locality="Old Mill")
        self.load(self.row | {"locality": "OLD  mill"})
        self.assertEqual(self.event(1).locality, "Old Mill")

    def test_another_rule_of_ours_is_no_change_at_the_lab(self):
        """Every record gets the most common way of writing. When that is another one now, the lab did not touch this record."""
        self.save(1, county="Fen")
        self.load(self.row, *({"uffeID": number, "county": "ALACHUA"} for number in (2, 3)))
        self.assertEqual(self.event(1).county, "Fen")

    def test_each_kind_of_value(self):
        tomorrow = timezone.now().date() + timedelta(days=1)
        ours = {"coordinates": (1.5, -2.25), "eventDate": "2017-06", "minimumElevationInMeters": 12, "public_from": tomorrow, "project": Project(name="Ours")}
        theirs = {"decimalLatitude": 3, "decimalLongitude": 4, "eventDate": "2018-00-00", "minimumElevationInMeters": 34, "uffeIsPublic": 0, "uffeProject": "Theirs"}
        said = {"Coordinates": ("", "3.0, 4.0", "1.5, -2.25"), "Collected on": ("", "2018", "June 2017"), "Elevation (m)": ("", "34", "12"),
                "Public": ("yes", "no", f"from {tomorrow.day} {tomorrow:%b %Y}"), "Project": ("", "Theirs", "Ours")}
        self.save(1, **ours)
        self.load(self.row | theirs, answer=HERE)
        self.assertEqual({one["field"]: (one["was"], one["lab"], one["here"]) for one in self.asked}, said)
        vial = Vial.objects.select_related("event", "project").get()
        self.assertEqual((vial.event.coordinates, vial.event.eventDate, vial.event.first_day.isoformat(), vial.event.minimumElevationInMeters, vial.public_from, vial.project.name),
                         ((1.5, -2.25), "2017-06", "2017-06-01", 12, tomorrow, "Ours"))
        self.load(self.row, answer=HERE)   # the lab went back to nothing, and that is something else than ours again
        self.load(self.row | theirs, answer=LAB)
        vial = Vial.objects.select_related("event", "project").get()
        self.assertEqual((vial.event.coordinates, vial.event.eventDate, vial.event.minimumElevationInMeters, vial.public_from, vial.project.name),
                         ((3, 4), "2018", 34, None, "Theirs"))
        self.assertEqual(self.updates(1)[-1], ("ben", {   # one line in its history, and not one for each question
            "coordinates": ["1.5, -2.25", "3.0, 4.0"], "eventDate": ["2017-06", "2018"], "minimumElevationInMeters": [12, 34],
            "public_from": [tomorrow.isoformat(), None], "project": ["Ours", "Theirs"]}))

    def test_half_of_a_place(self):
        """The latitude of one side and the longitude of the other would be a third place."""
        self.load(self.row | {"decimalLatitude": 1, "decimalLongitude": 2})
        self.save(1, coordinates=(1, 3))
        [question] = self.ask(self.row | {"decimalLatitude": 5, "decimalLongitude": 2})
        self.assertEqual((question["was"], question["lab"], question["here"]), ("1.0, 2.0", "5.0, 2.0", "1.0, 3.0"))

    def test_two_days_that_are_over(self):
        """Everybody can see it, whichever of the two it is."""
        self.load(self.row | {"uffeIsPublic": 0})
        self.save(1, public_from=timezone.now().date())
        self.load(self.row)
        self.assertEqual(Vial.objects.get().public_from, timezone.now().date())

    def test_the_check_does_nothing(self):
        self.save(1, locality="Old Mill")
        self.identify(1, "Alius unus")
        before = [list(model.objects.order_by("pk").values()) for model in (Event, Vial, Sample, Identification, Update, Project, Name)] + [list(all_rows(RECORDS))]
        self.assertTrue(self.ask(self.row | {"locality": "New Mill", "uffeVialID": 6}))
        self.assertEqual([list(model.objects.order_by("pk").values()) for model in (Event, Vial, Sample, Identification, Update, Project, Name)] + [list(all_rows(RECORDS))], before)

    def test_a_project_from_here(self):
        self.save(1, project=Project(name="Ours"))
        ours = Project.objects.get().pk
        self.load(self.row)
        self.assertEqual((Vial.objects.get().project_id, Project.objects.get().pk), (ours, ours))
        self.save(1, project=None)
        self.load(self.row)
        self.assertFalse(Project.objects.exists())


class BeetleTests(MergingCase):
    row = {"uffeID": 1, "uffeVialID": 5, "sex": "1 f", "taxonID": 5, "scientificName": "Fictus minor", "identifiedBy": "Roe, Rick", "dateIdentified": "2018-00-00"}

    def setUp(self):
        self.load(self.row)

    def test_corrected(self):
        self.save(1, sex="2 f", scientificName="Fictus novus", typeStatus="Paratype")
        load = self.load(self.row | {"individualCount": 2, "identificationRemarks": "Worn"})
        sample, said = Sample.objects.get(), Identification.objects.get()
        self.assertEqual((sample.sex, sample.individualCount), ("2 f", 2))
        self.assertEqual((said.pk, said.scientificName, said.identifiedBy, said.name_id, said.taxon.scientific_name, said.typeStatus, said.identificationRemarks),
                         (1, "Fictus novus", "Roe, Rick", 6, "Fictus novus", "Paratype", "Worn"))
        self.assertEqual(load.report["edited"]["stays"], [["Sex", 1], ["Type status", 1], ["Identification", 1]])

    def test_who_says_what_is_one_thing(self):
        """The name that the lab has now and who said something else here is what nobody has said."""
        self.save(1, identifiedBy="Poe, Pat")
        new = self.row | {"taxonID": 6, "scientificName": "Fictus novus"} | BY_JANE
        self.load(new, answer=HERE)
        self.assertEqual([(one["field"], one["was"], one["lab"], one["here"], one["where"]) for one in self.asked], [
            ("Identification", "Fictus minor, Roe, Rick, 2018", "Fictus novus, Roe, Rick, 2018", "Fictus minor, Poe, Pat, 2018", [["record", 1]])])
        self.assertEqual(self.identified(1), [("Fictus minor", "Poe, Pat", "Fictus minor")])
        self.assertEqual(self.updates(1, Update.BEETLE)[-1], ("ben", {"scientificName": ["Fictus novus", "Fictus minor"], "identifiedBy": ["Roe, Rick", "Poe, Pat"]}))
        self.load(self.row | {"identifiedBy": "Moe, Mia"}, answer=LAB)
        self.assertEqual(self.identified(1), [("Fictus minor", "Moe, Mia", "Fictus minor")])

    def test_not_identified_any_more(self):
        self.save(1, scientificName="", identifiedBy="", dateIdentified="")
        self.load(self.row)
        self.assertEqual(self.identified(1), [])

    def test_identified_again_here(self):
        self.identify(1, "Alius unus")
        first = Identification.objects.get(is_current=True).pk
        self.assertGreaterEqual(first, FIRST_HERE)
        for remarks in (None, "Worn"):   # and what the lab says about its own is up to date
            load = self.load(self.row | {"identificationRemarks": remarks})
            self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus"), ("Fictus minor", "Roe, Rick", "Fictus minor")])
            self.assertEqual((Identification.objects.get(is_current=True).pk, Identification.objects.get(pk=1).identificationRemarks), (first, remarks or ""))
            self.assertEqual(load.report["edited"]["stays"], [["Identification", 1]])

    def test_identified_again_on_both_sides(self):
        self.identify(1, "Alius unus")
        new = self.row | {"taxonID": 6, "scientificName": "Fictus novus"}
        self.load(new, answer=HERE)
        self.assertEqual([(one["was"], one["lab"], one["here"]) for one in self.asked],
                         [("Fictus minor, Roe, Rick, 2018", "Fictus novus, Roe, Rick, 2018", "Alius unus, Poe, Pat, 2026")])
        self.assertTrue(self.asked[0]["by_here"].startswith("ann, "))
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus"), ("Fictus novus", "Roe, Rick", "Fictus novus")])
        self.load(new | {"identifiedBy": "Moe, Mia"}, answer=LAB)   # then what we said is what it was said to be before
        self.assertEqual(self.identified(1), [("Fictus novus", "Moe, Mia", "Fictus novus"), ("Alius unus", "Poe, Pat", "Alius unus")])
        self.load(new | {"identifiedBy": "Roe, Rick"})   # and the lab can go on
        self.assertEqual(self.identified(1)[0], ("Fictus novus", "Roe, Rick", "Fictus novus"))

    def test_corrected_and_then_identified_again(self):
        """What the lab said before is only what it was said to be before: one question is enough."""
        self.save(1, identifiedBy="Roe, Richard")
        self.identify(1, "Alius unus")
        self.load(self.row)
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus"), ("Fictus minor", "Roe, Richard", "Fictus minor")])
        self.load(self.row | {"taxonID": 6, "scientificName": "Fictus novus"}, answer=HERE)
        self.assertEqual([(one["lab"], one["here"]) for one in self.asked], [("Fictus novus, Roe, Rick, 2018", "Alius unus, Poe, Pat, 2026")])
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus"), ("Fictus novus", "Roe, Rick", "Fictus novus")])

    def test_the_lab_says_the_same_by_now(self):
        """What it said before is worth more than the same thing twice."""
        self.identify(1, "Alius unus")
        load = self.load(self.row | {"taxonID": None, "scientificName": "alius unus", "identifiedBy": "Poe, Pat", "dateIdentified": "2026-00-00", "typeStatus": "Paratype"})
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus"), ("Fictus minor", "Roe, Rick", "Fictus minor")])
        self.assertEqual((Identification.objects.get(is_current=True).typeStatus, load.report["edited"]["stays"]), ("Paratype", []))

    def test_the_first_to_identify_it(self):
        bare = {"uffeID": 1, "uffeVialID": 5}
        self.load(bare)
        self.assertEqual(self.identified(1), [])
        self.save(1, scientificName="Alius unus", identifiedBy="Poe, Pat")
        self.load(bare)
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus")])
        self.load(self.row, answer=HERE)
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus"), ("Fictus minor", "Roe, Rick", "Fictus minor")])
        self.load(self.row | {"identifiedBy": "Moe, Mia"}, answer=LAB)
        self.load(bare)   # the lab has none any more
        self.assertEqual(self.identified(1), [("Alius unus", "Poe, Pat", "Alius unus")])

    def test_what_somebody_decided_about_a_name_from_here(self):
        self.save(1, scientificName="Fictus sp. 12")
        name = Name.objects.get(name="Fictus sp. 12")
        self.assertGreaterEqual(name.pk, FIRST_HERE)
        names.decide(name.pk, "made-up Alius unus", self.ann, name.stamp)
        self.load(self.row)
        self.assertEqual(self.identified(1), [("Fictus sp. 12", "Roe, Rick", "Alius unus")])
        self.load(self.row | {"scientificName": "Fictus sp. 12", "taxonID": None})   # it can go to the lab without a number, and comes back like that
        self.assertEqual(self.identified(1), [("Fictus sp. 12", "Roe, Rick", "Alius unus")])

    def test_the_lab_gives_the_number_of_a_name_to_another_one(self):
        """Who typed a name here meant that name. Who only corrected something else of the lab's goes along with the lab."""
        two = self.row | {"uffeID": 2}
        self.load(self.row, two)
        self.identify(1, "Fictus novus")
        self.save(2, dateIdentified="2019")
        self.assertEqual(Identification.objects.get(is_current=True, sample=1).name_id, 6)
        self.load(self.row, two, taxa=[{"taxonID": 5, "scientificName": "Alius unus"}, {"taxonID": 6, "scientificName": "Fictus minor"}])
        self.assertEqual(self.identified(1)[0], ("Fictus novus", "Poe, Pat", "Fictus novus"))
        self.assertGreaterEqual(Identification.objects.get(is_current=True, sample=1).name_id, FIRST_HERE)
        self.assertEqual(self.identified(2), [("Fictus minor", "Roe, Rick", "Alius unus")])

    def test_removed_here(self):
        two = {"uffeID": 2}
        self.load(self.row, two)
        editing.remove(1, "Entered twice", self.ann)
        load = self.load(self.row | {"sex": "2 f"}, two)
        self.assertEqual(([*Sample.objects.filter(gone_since=None).values_list("pk", flat=True)], Sample.objects.get(pk=1).sex), ([2], "2 f"))
        self.assertEqual((load.report["edited"]["stays"], load.report["edited"]["differ"]), ([["Removed", 1]], [1]))
        load = self.load(two)   # the lab has removed it too
        self.assertEqual((load.report["edited"]["stays"], load.report["edited"]["gone"]), ([], []))
        self.assertEqual([*Sample.objects.filter(gone_since=None).values_list("pk", flat=True)], [2])

    def test_put_back_here(self):
        two = {"uffeID": 2}
        self.load(self.row, two)
        self.load(two)
        self.assertIsNotNone(Sample.objects.get(pk=1).gone_since)
        editing.put_back(1, self.ann)
        self.assertEqual(self.load(two).report["edited"]["stays"], [["Put back", 1]])
        self.assertIsNone(Sample.objects.get(pk=1).gone_since)
        editing.remove(1, "Lost", self.ann)   # they changed their mind, so there is nothing to keep
        self.assertEqual(self.load(two).report["edited"]["stays"], [])
        self.assertIsNotNone(Sample.objects.get(pk=1).gone_since)

    def test_edited_here_and_removed_at_the_lab(self):
        two, three = {"uffeID": 2, "uffeVialID": 6}, {"uffeID": 3, "uffeVialID": 7}
        self.load(self.row, two, three)
        self.save(1, sex="2 f")
        self.save(2, locality="Old Mill")
        load = self.load(three)
        self.assertEqual(load.report["edited"]["gone"], [["record", 1], ["vial", 6]])
        self.assertEqual([*Sample.objects.filter(gone_since=None).values_list("pk", flat=True)], [3])
        self.assertEqual(self.load(three).report["edited"]["gone"], [])   # that is said once
        self.load(self.row, two, three)   # what was edited is still there when it comes back
        self.assertEqual((Sample.objects.get(pk=1).sex, self.event(2).locality), ("2 f", "Old Mill"))


class VialTests(MergingCase):
    """The lab gives beetles another vial, or a vial another number."""
    one, two, three = ({"uffeID": number, "uffeVialID": 5, "locality": "Old Mil"} for number in (1, 2, 3))

    def setUp(self):
        self.load(self.one, self.two, self.three)
        self.save(1, locality="Old Mill", labNotes="Look again")

    def here(self):
        """{the number of a vial: (its records, the place, how many updates it has here)}"""
        return {vial.number: ([*vial.samples.order_by("pk").values_list("pk", flat=True)], vial.event.locality, len(self.updates(vial.pk)))
                for vial in Vial.objects.select_related("event").order_by("number")}

    def test_another_number(self):
        self.load(*(row | {"uffeVialID": 50} for row in (self.one, self.two, self.three)))
        self.assertEqual(self.here(), {50: ([1, 2, 3], "Old Mill", 1)})

    def test_the_first_beetle_goes_to_another_vial(self):
        """Then the vial has another id."""
        other = {"uffeID": 9, "uffeVialID": 6, "locality": "Far away"}
        self.load(self.one, self.two, self.three, other)
        moved = self.one | {"uffeVialID": 6, "locality": "Far away"}
        for _ in range(2):
            self.load(moved, self.two, self.three, other)
            self.assertEqual(self.here(), {5: ([2, 3], "Old Mill", 1), 6: ([1, 9], "Far away", 0)})
        self.assertEqual(Vial.objects.get(number=5).pk, 2)

    def test_two_vials_change_places(self):
        """What somebody edited is about the beetles, and not about the number on the label. And the updates of both find their way."""
        four = {"uffeID": 4, "uffeVialID": 6, "locality": "Creak"}
        self.load(self.one, self.two, self.three, four)
        self.save(4, locality="Creek")
        self.load(*(row | {"uffeVialID": 6} for row in (self.one, self.two, self.three)), four | {"uffeVialID": 5})
        self.assertEqual(self.here(), {5: ([4], "Creek", 1), 6: ([1, 2, 3], "Old Mill", 1)})
        self.load(self.two | {"uffeVialID": 6}, self.one | {"uffeVialID": 5}, self.three | {"uffeVialID": 5}, four | {"uffeVialID": 5, "locality": "Old Mil"}, answer=HERE)
        self.assertEqual(self.here(), {5: ([1, 3, 4], "Creek", 2), 6: ([2], "Old Mill", 1)})

    def test_the_lab_divides_a_vial(self):
        """What somebody said about it goes for both parts, also the next time."""
        for _ in range(2):
            self.load(self.one, self.two | {"uffeVialID": 6}, self.three | {"uffeVialID": None})
            self.assertEqual(self.here(), {5: ([1], "Old Mill", 1), 6: ([2], "Old Mill", 1), None: ([3], "Old Mill", 1)})
        self.assertEqual(self.updates(3), self.updates(1))
        self.load(self.one | {"uffeVialID": 7}, self.two | {"uffeVialID": 5}, self.three | {"uffeVialID": 5})   # the part with its number is the vial itself
        self.assertEqual(self.here(), {5: ([2, 3], "Old Mil", 0), 7: ([1], "Old Mill", 1)})

    def test_its_beetles_are_in_other_vials(self):
        other = {"uffeID": 9, "uffeVialID": 6, "locality": "Far away"}
        self.load(self.one, self.two, self.three, other)
        load = self.load(*(row | {"uffeVialID": 6} for row in (self.one, self.two, self.three)), other)
        self.assertEqual(load.report["edited"]["no_place"], [[["vial", 5], ["Lab notes", "Place"], 1]])
        self.assertEqual(self.here(), {6: ([1, 2, 3, 9], "Old Mil", 0)})
        self.assertEqual(self.updates(1, Update.BEETLE), [("ann", {"locality": ["Old Mil", "Old Mill"], "labNotes": ["", "Look again"]})])
        self.assertEqual(self.load(*(row | {"uffeVialID": 6} for row in (self.one, self.two, self.three)), other).report["edited"]["no_place"], [])

    def test_the_number_of_another_vial_from_now_on(self):
        """The beetles went, and the lab gave their number to new ones: those are not what somebody edited."""
        new = {"uffeID": 9, "uffeVialID": 5, "locality": "Far away"}
        self.load(*(row | {"uffeVialID": 50} for row in (self.one, self.two, self.three)), new)
        self.assertEqual(self.here(), {5: ([9], "Far away", 0), 50: ([1, 2, 3], "Old Mill", 1)})

    def test_what_a_new_beetle_at_the_lab_says(self):
        self.load(self.one, self.two, self.three, {"uffeID": 4, "uffeVialID": 5, "locality": "Old Mil"})
        self.assertEqual(self.here(), {5: ([1, 2, 3, 4], "Old Mill", 1)})

    def test_vials_from_one_event_stay_from_one_event(self):
        event = {"recordedBy": "Doe, Jane", "eventDate": "2017-06-14", "locality": "Old Mil"}
        rows = [event | {"uffeID": number, "uffeVialID": number} for number in (1, 2, 3)]
        self.load(*rows)
        self.assertEqual(Event.objects.count(), 1)
        self.save(1, locality="The old mill")
        self.load(*rows)
        self.assertEqual((Event.objects.count(), Event.objects.get().locality), (1, "The old mill"))


class ThereAndBackTests(MergingCase):
    """What was edited here goes to the lab's old site, and comes back with the next copy."""
    row = {"uffeID": 1, "uffeVialID": 5, "locality": "Old Mil", "sex": "1 f"} | BY_JANE

    def setUp(self):
        self.load(self.row)
        self.save(1, locality="Old Mill")
        self.there = self.row | {"locality": "Old Mill", "editedByUser": FROM_HERE}

    def test_nobody_touched_it_there(self):
        self.save(1, locality="The old mill")   # after the file was made
        self.load(self.there)
        self.assertEqual(self.event(1).locality, "The old mill")

    def test_somebody_put_it_back(self):
        self.save(1, locality="Old Mil")
        self.load(self.there)
        self.assertEqual(self.event(1).locality, "Old Mil")

    def test_somebody_works_there_after_that(self):
        self.save(1, locality="Old Mil")
        [question] = self.ask(self.there | {"sex": "2 f"} | BY_JANE)   # was that place theirs, or ours?
        self.assertEqual((question["was"], question["lab"], question["here"]), ("Old Mil", "Old Mill", "Old Mil"))


class TableTests(MergingCase):
    """What a table has edited here (tables.py), and the next copy."""
    rows = [{"uffeID": number, "uffeVialID": number, "locality": "Old Mil", "sex": "f", "taxonID": 5} for number in (1, 2, 3)]
    edits = 'catalogNumber,locality,sex,scientificName,identifiedBy\n1,Old Mill,m,Fictus novus,"Poe, Pat"\n2,Old Mill,,Alius unus,\n'

    def setUp(self):
        self.load(*self.rows)
        self.table = tables.receive("edits.csv", self.edits.encode(), person("editor", SAMPLES_BULK))
        loading.check(self.table.pk)
        self.bring_in(self.table, {})

    def here(self):
        said = Sample.objects.order_by("pk").values_list("vial__event__locality", "sex")
        return [(*one, self.identified(pk)) for pk, one in enumerate(said, 1)]

    def test_what_it_has_edited_stays(self):
        now = self.here()
        self.assertEqual(now[0], ("Old Mill", "m", [("Fictus novus", "Poe, Pat", "Fictus novus"), ("Fictus minor", "", "Fictus minor")]))
        self.assertEqual(now[1:], [("Old Mill", "f", [("Alius unus", "", "Alius unus")]), ("Old Mil", "f", [("Fictus minor", "", "Fictus minor")])])
        self.load(self.rows[0] | {"country": "Norway"}, *self.rows[1:])   # somebody works on it at the lab too
        self.assertEqual((self.here(), self.event(1).country), (now, "Norway"))

    def test_both_have_edited_the_same(self):
        [question] = self.ask(self.rows[0] | {"locality": "The old mill"}, *self.rows[1:])
        self.assertEqual((question["was"], question["lab"], question["here"]), ("Old Mil", "The old mill", "Old Mill"))

    def test_it_is_undone_after_the_next_copy(self):
        self.load(self.rows[0] | {"country": "Norway"}, *self.rows[1:])
        self.assertEqual(undoing.undo(self.table.pk, self.ann)["stays"]["count"], 0)
        as_at_the_lab = [("Old Mil", "f", [("Fictus minor", "", "Fictus minor")])] * 3
        self.assertEqual((self.here(), self.event(1).country), (as_at_the_lab, "Norway"))
        self.load(*self.rows)
        self.assertEqual((self.here(), self.event(1).country), (as_at_the_lab, ""))


class NumberTests(MergingCase):
    def test_what_is_made_here_never_gets_a_number_of_the_lab(self):
        self.load({"uffeID": 1, "taxonID": 5}, {"uffeID": 2, "uffeVialID": 5, "locality": "Old Mil", "recordedBy": "Doe, Jane", "eventDate": "2017-06-14"},
                  {"uffeID": 3, "uffeVialID": 6, "locality": "Old Mil", "recordedBy": "Doe, Jane", "eventDate": "2017-06-14"})
        self.identify(1, "Fictus incognitus")
        vial = Vial.objects.get(number=5)
        editing.save_vial(vial.pk, {"locality": ("Old Mil", "Old Mill")}, self.ann, only_this=True)
        for number in (Name.objects.latest("pk").pk, Identification.objects.latest("pk").pk, Vial.objects.get(number=5).event_id):
            self.assertGreaterEqual(number, FIRST_HERE)

    def test_public_since_always(self):
        self.load({"uffeID": 1})
        self.assertEqual(Vial.objects.get().public_from, LONG_AGO)

    def test_the_names_of_the_lab_are_still_looked_up(self):
        self.load({"uffeID": 1, "scientificName": "Fictus minor"})   # without its number
        self.assertEqual((Identification.objects.get().name_id, len([*all_rows(NAMES)])), (5, 2))
