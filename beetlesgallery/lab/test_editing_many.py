"""Many vials and beetles are saved at once, by the same rules as one (editing.py)."""
from django.test import TestCase

from . import editing, names
from .models import Event, Identification, Name, Project, Sample, Update, Vial
from .testing import make_sample, make_species, person

KNOWN = {"locality": "Old Mill", "recordedBy": "Doe, Jane", "eventDate": "2017-06-14"}   # enough to say that two events are the same


class ManyVialsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.by = person("editor")

    def vial(self, number, beside=None, **fields):
        """The id of a new vial; `beside` is another one, from the same event."""
        sample = make_sample(number, **fields)
        if beside:
            old = sample.vial.event
            Vial.objects.filter(pk=sample.vial_id).update(event=Vial.objects.get(pk=beside).event)
            old.delete()
        return sample.vial_id

    def save(self, changes, **options):
        return editing.save_vials(changes, self.by, **options)

    def said(self, field):
        """{the number of a vial: what its event says}"""
        return {vial.number: getattr(vial.event, field) for vial in Vial.objects.select_related("event").order_by("number")}

    def test_the_same_for_many_is_one_question(self):
        """However many there are."""
        for start, count in ((100, 3), (200, 30)):
            vials = [self.vial(number, country="Norwya", locality=f"Place {number}") for number in range(start, start + count)]
            changes = {pk: {"country": ("Norwya", "Norway"), "preparations": ("", "ethanol")} for pk in vials}
            with self.assertNumQueries(11):
                self.assertEqual(self.save(changes), vials)
            self.assertEqual(Vial.objects.filter(pk__in=vials, preparations="ethanol", event__country="Norway").count(), count)
            self.assertEqual(Event.objects.filter(vials__in=vials).distinct().count(), count)
        update = Update.objects.get(number=vials[0])
        self.assertEqual((update.values, update.by), ({"country": ["Norwya", "Norway"], "preparations": ["", "ethanol"]}, self.by))

    def test_the_others_from_the_same_event(self):
        first = self.vial(1, locality="Old Mil")
        second, third = self.vial(2, beside=first), self.vial(3, beside=first)
        change = {"locality": ("Old Mil", "Old Mill")}
        self.assertEqual(self.save({first: change, second: change}, only_these=True), [first, second])
        self.assertEqual(self.said("locality"), {1: "Old Mill", 2: "Old Mill", 3: "Old Mil"})
        self.assertEqual(Vial.objects.get(pk=first).event_id, Vial.objects.get(pk=second).event_id)   # they stay together
        self.assertEqual(Event.objects.count(), 2)

        self.assertEqual(self.save({first: {"locality": ("Old Mill", "Pond")}}), [first, second])
        self.assertEqual(self.said("locality"), {1: "Pond", 2: "Pond", 3: "Old Mil"})
        self.assertEqual([*Update.objects.filter(number=third)], [])

    def test_different_things_about_one_event(self):
        """Then it was more than one. Who says nothing about it keeps what it was."""
        first = self.vial(1, locality="Mill")
        others = [self.vial(number, beside=first) for number in (2, 3, 4)]
        changes = {first: {"locality": ("Mill", "Old Mill")}, others[0]: {"locality": ("Mill", "New Mill")}, others[1]: {"locality": ("Mill", "Old Mill")}}
        self.assertEqual({*self.save(changes)}, {first, *others[:2]})
        self.assertEqual(self.said("locality"), {1: "Old Mill", 2: "New Mill", 3: "Old Mill", 4: "Mill"})
        self.assertEqual(Event.objects.count(), 3)
        self.save({others[2]: {"locality": ("Mill", "Pond")}})   # the last one keeps the event, so nothing is left over
        self.assertEqual(Event.objects.count(), 3)

    def test_who_only_says_something_about_its_vial_goes_along(self):
        first = self.vial(1, locality="Mill")
        second = self.vial(2, beside=first)
        self.assertEqual(self.save({first: {"locality": ("Mill", "Pond")}, second: {"fieldNumber": ("", "7")}}), [first, second])
        self.assertEqual(self.said("locality"), {1: "Pond", 2: "Pond"})
        self.assertEqual(Update.objects.get(number=second).values, {"locality": ["Mill", "Pond"], "fieldNumber": ["", "7"]})

    def test_events_that_say_the_same_now_are_one(self):
        first, second = (self.vial(number, **KNOWN | {"county": county}) for number, county in ((1, "Mud"), (2, "Mudd")))
        third = self.vial(3, **KNOWN | {"county": "Muud"})
        self.save({second: {"county": ("Mudd", "Mud")}, third: {"county": ("Muud", "Mud")}})
        self.assertEqual({*Vial.objects.values_list("event", flat=True)}, {Vial.objects.get(pk=first).event_id})
        self.assertEqual(Event.objects.count(), 1)

    def test_one_becomes_what_another_one_was(self):
        """What counts is what they say in the end, and not what is saved first."""
        first, second = (self.vial(number, **KNOWN | {"county": county}) for number, county in ((1, "Mud"), (2, "Fen")))
        self.save({first: {"county": ("Mud", "Fen")}, second: {"county": ("Fen", "Bog")}})
        self.assertEqual(self.said("county"), {1: "Fen", 2: "Bog"})
        third = self.vial(3, **KNOWN | {"county": "Heath"})
        self.save({third: {"county": ("Heath", "Mud")}, first: {"county": ("Fen", "Mud")}})   # neither was there before
        self.assertEqual(self.said("county"), {1: "Mud", 2: "Bog", 3: "Mud"})
        self.assertEqual(Event.objects.count(), 2)

    def test_a_new_project_is_made_once(self):
        vials = [self.vial(number) for number in (1, 2, 3)]
        self.save({pk: {"project": (None, Project(name=name))} for pk, name in zip(vials, ("Ambrosia", "ambrosia", "Survey"))})
        self.assertEqual([*Project.objects.order_by("name").values_list("name", flat=True)], ["Ambrosia", "Survey"])
        self.assertEqual(Vial.objects.filter(project__name="Ambrosia").count(), 2)

    def test_what_is_the_same_already_is_no_update(self):
        first, second = self.vial(1, locality="Mill"), self.vial(2, locality="Old Mill")
        change = {"locality": ("Mill", "Old Mill")}
        self.assertEqual(self.save({first: change, second: change}), [first])
        self.assertEqual(Update.objects.count(), 1)

    def test_somebody_else_was_first(self):
        first, second = self.vial(1, locality="Mill"), self.vial(2, locality="Pond")
        with self.assertRaises(editing.Clash):
            self.save({first: {"locality": ("Mill", "Old Mill")}, second: {"locality": ("Mill", "Old Mill")}})
        self.assertEqual(self.said("locality"), {1: "Mill", 2: "Pond"})   # all of it or nothing


class ManyBeetlesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.by = person("editor")
        cls.minor, cls.major = make_species("Fictus minor"), make_species("Fictus major")

    def test_the_same_for_many_is_one_question(self):
        for start, count in ((100, 3), (200, 30)):
            records = [make_sample(number, "Fictus minor", sex="f").pk for number in range(start, start + count)]
            changes = {pk: {"sex": ("f", "1 f"), "identifiedBy": ("", "Doe, Jane")} for pk in records}
            with self.assertNumQueries(9):
                self.assertEqual(editing.save_beetles(changes, self.by, {}), records)
            self.assertEqual(Identification.objects.filter(sample__in=records, sample__sex="1 f", identifiedBy="Doe, Jane", taxon=self.minor).count(), count)

    def test_another_name(self):
        """One Name for all, and the species follows. It is also there for a beetle that was not identified yet."""
        said, never = make_sample(1, "Fictus minor").pk, make_sample(2).pk
        changes = {said: {"scientificName": ("Fictus minor", "Fictus major")}, never: {"scientificName": ("", "Fictus major")}}
        self.assertEqual(editing.save_beetles(changes, self.by, {"Fictus major": names.typed_here("Fictus major")}), [said, never])
        self.assertEqual({*Identification.objects.values_list("sample", "taxon", "name__name", "is_current")},
                         {(pk, self.major.valid_species_id, "Fictus major", True) for pk in (said, never)})
        self.assertEqual(Name.objects.count(), 1)
        self.assertEqual(Update.objects.get(number=said).values["taxon"][0], f"Fictus minor [{self.minor.valid_species_id}]")

    def test_identified_again(self):
        said, never = make_sample(1, "Fictus minor", identifiedBy="Doe, Jane").pk, make_sample(2).pk
        what = {"scientificName": "Fictus major", "identifiedBy": "Roe, Rick"}
        editing.identify_many({said: what, never: what}, self.by, {"Fictus major": names.typed_here("Fictus major")})
        self.assertEqual({*Identification.objects.values_list("sample", "scientificName", "identifiedBy", "is_current")}, {
            (said, "Fictus minor", "Doe, Jane", False), (said, "Fictus major", "Roe, Rick", True), (never, "Fictus major", "Roe, Rick", True)})
        self.assertEqual(Sample.objects.get(pk=said).current.taxon, self.major)
        update = Update.objects.get(number=said)
        before, now = (Identification.objects.get(sample=said, is_current=counts).pk for counts in (False, True))
        self.assertEqual((update.values["again"], update.values["identifiedBy"]), ([before, now], ["Doe, Jane", "Roe, Rick"]))
