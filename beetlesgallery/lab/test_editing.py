"""Saving what somebody changed about a sample here: the switch day, vials with their collecting event, beetles and what they are."""
from unittest import mock

from django.db import connection, transaction
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from . import editing, loading, merging, names
from .editing import Clash, Closed
from .locking import Busy
from .models import LONG_AGO, Event, Identification, Load, Name, Project, Sample, SwitchDay, Update, Vial
from .testing import lab_file, make_sample, make_species, person

KNOWN = {"locality": "Old Mill", "recordedBy": "Doe, Jane", "eventDate": "2019-06-14"}   # enough to tell one event from another


class EditingCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ann = person("ann")

    def setUp(self):
        editing.start(self.ann)

    def updates(self, table=None):
        """What was written down: [(the kind of thing, its number, {field: [was, became]})]."""
        found = Update.objects.filter(load=None).order_by("id")
        self.assertEqual({update.by for update in found} - {self.ann}, set())
        return [(update.table, update.number, update.values) for update in found if table in (None, update.table)]


class SwitchDayTests(EditingCase):
    def test_before_it_people_correct_what_is_written(self):
        sample = make_sample(vial=1, country="Freedonia", species="Fictus minor")
        self.assertTrue(editing.go_back())
        editing.save_vial(sample.vial_id, {"country": ("Freedonia", "Sylvania")}, self.ann)
        editing.save_beetle(sample.pk, {"sex": ("", "1 f")}, self.ann)
        editing.identify_again(sample.pk, {"scientificName": "Alius unus"}, self.ann, names.typed_here("Alius unus"))
        now = Sample.objects.get()
        self.assertEqual((now.vial.event.country, now.sex, now.current.scientificName, Update.objects.count()), ("Sylvania", "1 f", "Alius unus", 3))

    def test_before_it_nothing_gets_a_number(self):
        """The lab would give the same one to something else."""
        sample = make_sample(vial=1, country="Freedonia")
        self.assertTrue(editing.go_back())
        for number in (2, editing.NEXT, None):
            self.assertRaises(Closed, editing.save_vial, sample.vial_id, {"country": ("Freedonia", "Sylvania"), "number": (1, number)}, self.ann)
            self.assertRaises(Closed, editing.move, sample.pk, number, self.ann)
        self.assertRaises(Closed, editing.add, editing.new_vial(), {}, self.ann)
        self.assertRaises(Closed, editing.add, editing.new_beetle(sample.pk), {}, self.ann)
        self.assertEqual((Vial.objects.get().number, Event.objects.get().country, Sample.objects.count(), Update.objects.count()), (1, "Freedonia", 1, 0))

    def test_no_copy_is_loaded_after_it(self):
        """Not even one that somebody said yes to a moment before: that would make all samples again."""
        file = lab_file({"resources": [{"uffeID": 1, "country": "Sylvania"}]})
        content, report = loading.take(file)
        loads = {state: Load.objects.create(file_name="copy.sqlite", content=content, report=report, state=state) for state in ("checking", "loading")}
        loading.check(loads["checking"].pk)
        loading.bring_in(loads["loading"].pk)
        for load in loads.values():
            load.refresh_from_db()
            self.assertEqual((load.state, load.problem), ("failed", loading.ENDED))
        self.assertFalse(Sample.objects.exists())

    def test_what_waits_to_be_loaded_is_discarded(self):
        editing.go_back()
        waiting, done = (Load.objects.create(file_name="copy.sqlite", state=state, content=b"rows") for state in ("checked", "loaded"))
        editing.start(self.ann)
        self.assertEqual([Load.objects.get(pk=load.pk).state for load in (waiting, done)], ["discarded", "loaded"])
        self.assertEqual(bytes(Load.objects.get(pk=waiting.pk).content), b"")

    def test_our_numbers_go_on_from_those_of_the_lab(self):
        """Of what the lab still counts itself they start far from its own (test_merging.NumberTests)."""
        editing.go_back()
        content, report = loading.take(lab_file({"resources": [{"uffeID": 70, "uffeVialID": 3, "taxonID": 50}],
                                                 "taxa": [{"taxonID": 50, "scientificName": "Fictus unus"}]}))
        loading.bring_in(Load.objects.create(file_name="copy.sqlite", content=content, report=report, state="loading").pk)
        editing.start(self.ann)
        editing.identify_again(70, {"scientificName": "Fictus alter"}, self.ann, name=names.typed_here("Fictus alter"))
        vial = Vial.objects.create(event=Event.objects.create())
        self.assertEqual((vial.pk, Sample.objects.create(vial=vial).pk), (71, 71))
        for number in (vial.event.pk, Sample.objects.get(pk=70).current.pk, Name.objects.latest("id").pk):
            self.assertGreaterEqual(number, merging.FIRST_HERE)

    def test_it_begins_once(self):
        since = SwitchDay.objects.get().since
        editing.start(person("ben"))
        self.assertEqual((SwitchDay.objects.get().since, SwitchDay.objects.get().by), (since, self.ann))

    def test_it_is_undone_only_while_the_lab_can_do_without_what_is_new_here(self):
        """A correction can wait for its next copy. A new sample, or a beetle in another vial, is something that it would not know."""
        one, _ = make_sample(vial=1), make_sample(vial=2)
        for is_possible, changes in ((True, {
            "corrected": lambda: editing.save_beetle(one.pk, {"sex": ("", "1 f")}, self.ann),
            "its vial too": lambda: editing.save_vial(one.vial_id, {"preparations": ("", "pinned")}, self.ann),
            "removed": lambda: editing.remove(one.pk, "Lost", self.ann),
        }), (False, {
            "added": lambda: editing.add(editing.new_beetle(one.pk), {}, self.ann),
            "another number": lambda: editing.save_vial(one.vial_id, {"number": (1, 5)}, self.ann),
            "to another vial": lambda: editing.move(one.pk, 2, self.ann),
            "to a pin": lambda: editing.move(one.pk, None, self.ann),
        })):
            for label, change in changes.items():
                with self.subTest(label), transaction.atomic():
                    change()
                    self.assertEqual((editing.can_go_back(), editing.go_back(), editing.entered_here()), (is_possible, is_possible, not is_possible))
                    transaction.set_rollback(True)

    def test_not_while_a_copy_is_loaded(self):
        with mock.patch.object(editing.locking, "_lock", side_effect=Busy):
            self.assertRaises(Busy, editing.go_back)
            self.assertRaises(Busy, editing.save_beetle, 1, {}, self.ann)
        self.assertTrue(editing.entered_here())


class VialTests(EditingCase):
    def test_what_is_changed_is_saved_and_written_down(self):
        sample = make_sample(vial=1, country="Freedonia", eventDate="2019", preparations="pinned", labNotes="zebrawood", public=False)
        count = editing.save_vial(sample.vial_id, {
            "country": ("Freedonia", "Sylvania"), "eventDate": ("2019", "2019-06"), "coordinates": (None, (12.5, -7.25)),
            "preparations": ("pinned", ""), "public_from": (None, LONG_AGO), "labNotes": ("zebrawood", "zebrawood")}, self.ann)
        vial = Vial.objects.select_related("event").get()
        self.assertEqual(count, 1)
        self.assertEqual((vial.event.country, vial.event.coordinates, str(vial.event.first_day), str(vial.event.last_day)),
                         ("Sylvania", (12.5, -7.25), "2019-06-01", "2019-06-30"))
        self.assertEqual((vial.preparations, vial.labNotes, vial.is_public), ("", "zebrawood", True))
        self.assertEqual(self.updates(), [("vial", vial.pk, {
            "country": ["Freedonia", "Sylvania"], "eventDate": ["2019", "2019-06"], "coordinates": [None, "12.5, -7.25"],
            "preparations": ["pinned", ""], "public_from": [None, "always"]})])

    def test_nothing_new_is_nothing_saved(self):
        sample = make_sample(vial=1, country="Freedonia")
        self.assertEqual(editing.save_vial(sample.vial_id, {}, self.ann), 0)
        self.assertEqual(editing.save_vial(sample.vial_id, {"country": ("Freedonia", "Freedonia")}, self.ann), 0)
        self.assertEqual(self.updates(), [])

    def three_vials(self):
        """Three vials of one event, by their numbers."""
        first = make_sample(vial=1, **KNOWN)
        for number in (2, 3):
            Vial.objects.create(number=number, event=first.vial.event)
        return {vial.number: vial for vial in Vial.objects.all()}

    def events(self):
        """{vial number: (its event, the place)}."""
        return {number: (event, place) for number, event, place in Vial.objects.values_list("number", "event", "event__locality")}

    def test_the_event_is_the_same_for_all_its_vials(self):
        vials = self.three_vials()
        changes = {"locality": ("Old Mill", "New Mill"), "preparations": ("", "pinned")}
        self.assertEqual(editing.save_vial(vials[2].pk, changes, self.ann), 3)
        event = vials[1].event_id
        self.assertEqual(self.events(), {number: (event, "New Mill") for number in (1, 2, 3)})
        self.assertEqual(list(Vial.objects.exclude(preparations="").values_list("number", flat=True)), [2])
        place = {"locality": ["Old Mill", "New Mill"]}
        self.assertCountEqual(self.updates(), [("vial", vials[2].pk, place | {"preparations": ["", "pinned"]}),
                                               ("vial", vials[1].pk, place), ("vial", vials[3].pk, place)])

    def test_or_only_this_one_is_from_somewhere_else(self):
        vials = self.three_vials()
        self.assertEqual(editing.save_vial(vials[2].pk, {"locality": ("Old Mill", "New Mill")}, self.ann, only_this=True), 1)
        events = self.events()
        self.assertEqual({number: place for number, (_, place) in events.items()}, {1: "Old Mill", 2: "New Mill", 3: "Old Mill"})
        self.assertEqual(events[1][0], events[3][0])
        other = Vial.objects.get(number=2).event
        self.assertEqual((other.recordedBy, other.eventDate, str(other.first_day)), ("Doe, Jane", "2019-06-14", "2019-06-14"))
        self.assertEqual(len(self.updates()), 1)

    def test_what_is_about_the_vial_alone_touches_no_other(self):
        vials = self.three_vials()
        self.assertEqual(editing.save_vial(vials[2].pk, {"preparations": ("", "pinned")}, self.ann, only_this=True), 1)
        self.assertEqual({event for event, _ in self.events().values()}, {vials[1].event_id})

    def test_vials_that_say_the_same_about_it_are_of_one_event(self):
        """A correction can bring them together. The event that nothing belongs to then is gone."""
        make_sample(vial=1, country="Freedonia", **KNOWN)
        other = make_sample(vial=2, country="Fredonia", **KNOWN)
        self.assertEqual(Event.objects.count(), 2)
        editing.save_vial(other.vial_id, {"country": ("Fredonia", "Freedonia")}, self.ann)
        self.assertEqual(Event.objects.get().vials.count(), 2)
        editing.save_vial(other.vial_id, {"country": ("Freedonia", "Sylvania")}, self.ann, only_this=True)
        editing.save_vial(other.vial_id, {"country": ("Sylvania", "Freedonia")}, self.ann, only_this=True)
        self.assertEqual(Event.objects.get().vials.count(), 2)

    def test_but_only_when_it_is_known_where_and_when_and_who(self):
        """Two vials from "Freedonia" are not from one event because of that."""
        for number, missing in enumerate(KNOWN):
            known = {field: value for field, value in KNOWN.items() if field != missing}
            make_sample(vial=2 * number + 1, country="Freedonia", **known)
            other = make_sample(vial=2 * number + 2, country="Fredonia", **known)
            editing.save_vial(other.vial_id, {"country": ("Fredonia", "Freedonia")}, self.ann)
        self.assertEqual(Event.objects.count(), 6)

    def test_somebody_else_was_first(self):
        sample = make_sample(vial=1, country="Freedonia", county="Mud")
        editing.save_vial(sample.vial_id, {"country": ("Freedonia", "Sylvania")}, self.ann)
        self.assertRaises(Clash, editing.save_vial, sample.vial_id, {"county": ("Mud", "Clay"), "country": ("Freedonia", "Osterlich")}, self.ann)
        self.assertEqual((Event.objects.get().country, Event.objects.get().county), ("Sylvania", "Mud"))
        self.assertEqual(len(self.updates()), 1)
        # The same change, or another field, is no trouble
        editing.save_vial(sample.vial_id, {"country": ("Freedonia", "Sylvania"), "county": ("Mud", "Clay")}, self.ann)
        self.assertEqual(self.updates()[1], ("vial", sample.vial_id, {"county": ["Mud", "Clay"]}))

    def test_a_project_that_is_new(self):
        one, two = make_sample(vial=1, project="Old survey"), make_sample(vial=2)
        editing.save_vial(one.vial_id, {"project": (Project.objects.get(), Project(name="New survey"))}, self.ann)
        editing.save_vial(two.vial_id, {"project": (None, Project(name="new Survey"))}, self.ann)   # somebody added it in the meantime
        self.assertEqual({vial.project.name for vial in Vial.objects.all()}, {"New survey"})
        self.assertEqual(Project.objects.count(), 2)
        self.assertEqual(self.updates()[0][2], {"project": ["Old survey", "New survey"]})


class BeetleTests(EditingCase):
    def setUp(self):
        super().setUp()
        self.minor, self.unus = make_species("Fictus minor", scientific_name_authority="Nobody, 1900"), make_species("Alius unus")

    def save(self, sample, name=None, **changes):
        """Save {field: what it should be}. What it was is what it is now."""
        sample = Sample.objects.get(pk=sample.pk)
        said = sample.current or Identification()
        changes = {field: (getattr(said if hasattr(said, field) else sample, field), wanted) for field, wanted in changes.items()}
        return editing.save_beetle(sample.pk, changes, self.ann, name=name and names.typed_here(name))

    def test_the_beetle_and_what_it_is(self):
        sample = make_sample(vial=1, sex="1 m", species="Alius unus", identifiedBy="Doe, Jane")
        self.assertTrue(self.save(sample, sex="1 f", individualCount=3, identifiedBy="Roe, Rick"))
        now = Sample.objects.get()
        self.assertEqual((now.sex, now.individualCount, now.current.identifiedBy, now.current.taxon), ("1 f", 3, "Roe, Rick", self.unus))
        self.assertEqual(Identification.objects.count(), 1)
        self.assertEqual(self.updates(), [("beetle", sample.pk, {"sex": ["1 m", "1 f"], "individualCount": [None, 3],
                                                                 "identifiedBy": ["Doe, Jane", "Roe, Rick"]})])
        self.assertFalse(self.save(sample, sex="1 f"))
        self.assertEqual(len(self.updates()), 1)

    def test_another_species(self):
        """Its entry of our list comes from the name, the same way as for the names of the lab."""
        sample = make_sample(vial=1, species="Alius unus")
        self.save(sample, "Fictus minor Nobody, 1900", scientificName="Fictus minor Nobody, 1900")
        said = Sample.objects.get().current
        self.assertEqual((said.taxon, said.scientificName, said.name.name), (self.minor, "Fictus minor Nobody, 1900", "Fictus minor Nobody, 1900"))
        self.assertEqual(self.updates()[0][2], {
            "scientificName": ["Alius unus", "Fictus minor Nobody, 1900"],
            "taxon": ["Alius unus [made-up Alius unus]", "Fictus minor Nobody, 1900 [made-up Fictus minor]"]})

    def test_the_first_time_that_it_is_identified(self):
        sample = make_sample(vial=1)
        self.save(sample, "Fictus minor", scientificName="Fictus minor", identifiedBy="Doe, Jane")
        said = Identification.objects.get()
        self.assertEqual((said.sample, said.is_current, said.taxon, said.identifiedBy), (sample, True, self.minor, "Doe, Jane"))

    def test_not_identified_after_all(self):
        sample = make_sample(vial=1, species="Alius unus", identifiedBy="Doe, Jane")
        self.save(sample, scientificName="")
        said = Sample.objects.get().current
        self.assertEqual((said.scientificName, said.taxon, said.name, said.identifiedBy), ("", None, None, "Doe, Jane"))

    def test_a_name_that_is_not_in_our_list_waits_for_somebody_to_decide(self):
        """There is one of it, however many samples have it, and all of them follow the answer."""
        samples = [make_sample(vial=number) for number in (1, 2)]
        for sample, written in zip(samples, ("Fictus novus", "fictus Novus")):
            self.save(sample, written, scientificName=written)
        name = Name.objects.get()
        self.assertEqual((name.name, name.taxon, name.identifications.count()), ("Fictus novus", None, 2))
        names.decide(name.pk, self.minor.valid_species_id, self.ann, name.stamp)
        self.assertEqual({said.taxon for said in Identification.objects.all()}, {self.minor})
        third = make_sample(vial=3)
        self.save(third, "Fictus novus", scientificName="Fictus novus")   # and so does the next one
        self.assertEqual(Sample.objects.get(pk=third.pk).current.taxon, self.minor)

    def test_somebody_decides_about_the_name_at_the_same_time(self):
        """Between looking it up and saving it, and while somebody changes something else about the beetle."""
        sample = make_sample(vial=1)
        self.save(sample, "Fictus novus", scientificName="Fictus novus")
        looked_up, name = names.typed_here("Fictus novus"), Name.objects.get()
        names.decide(name.pk, self.minor.valid_species_id, self.ann, name.stamp)
        editing.save_beetle(make_sample(id=9, vial=2).pk, {"scientificName": ("", "Fictus novus")}, self.ann, name=looked_up)
        self.assertEqual(Sample.objects.get(pk=9).current.taxon, self.minor)
        with CaptureQueriesContext(connection) as queries:
            self.save(sample, identificationRemarks="on a slide")
        [saved] = [query["sql"] for query in queries if query["sql"].startswith('UPDATE "lab_identification"')]
        self.assertNotIn("taxon_id", saved)

    def test_somebody_else_was_first(self):
        sample = make_sample(vial=1, species="Alius unus", sex="1 m")
        for field, value in (("sex", "1 f"), ("identifiedBy", "Roe, Rick")):
            self.save(sample, **{field: value})
            self.assertRaises(Clash, editing.save_beetle, sample.pk, {field: ("something else", "2 f")}, self.ann)
        self.assertEqual(len(self.updates()), 2)


class IdentifiedAgainTests(EditingCase):
    def again(self, sample, **said):
        editing.identify_again(sample.pk, said, self.ann, name=names.typed_here(said["scientificName"]))

    def test_what_it_was_said_to_be_before_stays(self):
        minor, unus = make_species("Fictus minor"), make_species("Alius unus")
        sample = make_sample(vial=1, species="Alius unus", identifiedBy="Doe, Jane", dateIdentified="2019", typeStatus="Paratype")
        before = sample.current
        self.again(sample, scientificName="Fictus minor", identifiedBy="Roe, Rick", dateIdentified="2021-05-06")
        now, earlier = Sample.objects.get().current, Identification.objects.get(is_current=False)
        self.assertEqual((now.taxon, now.identifiedBy, now.dateIdentified, now.typeStatus), (minor, "Roe, Rick", "2021-05-06", ""))
        self.assertEqual((earlier.pk, earlier.taxon, earlier.identifiedBy, earlier.typeStatus), (before.pk, unus, "Doe, Jane", "Paratype"))
        self.assertEqual(self.updates(), [("beetle", sample.pk, {
            "again": [before.pk, now.pk], "scientificName": ["Alius unus", "Fictus minor"], "taxon": ["Alius unus [made-up Alius unus]", "Fictus minor [made-up Fictus minor]"],
            "identifiedBy": ["Doe, Jane", "Roe, Rick"], "dateIdentified": ["2019", "2021-05-06"], "typeStatus": ["Paratype", ""]})])

    def test_of_a_beetle_that_was_not_identified_yet(self):
        sample = make_sample(vial=1)
        self.again(sample, scientificName="Fictus novus")
        self.assertEqual(Sample.objects.get().current.scientificName, "Fictus novus")


class NameTests(TestCase):
    """What somebody types is looked up the same way as a name of the lab."""
    def test_an_entry_of_our_list_is_found_by_its_full_name(self):
        for name, author in (("Fictus minor", "Nobody, 1900"), ("Fictus minor minimus", "(Someone, 1901)"), ("Alius unus", ""),
                             ("Fictus sp. undetermined", "Fictus sp. undetermined")):
            entry = make_species(name, scientific_name_authority=author)
            self.assertEqual(names.full_name(entry), f"{name} {author}".strip() if author != name else name)
            self.assertEqual(names.typed_here(names.full_name(entry)).taxon_id, entry.valid_species_id)

    def test_a_name_that_was_used_before_is_the_same_one(self):
        name = Name.objects.create(name="Fictus Minor")
        self.assertEqual(names.typed_here("Fictus minor"), name)
        self.assertEqual(names.keep(names.typed_here("fictus minor")), name)

    def test_nothing_is_kept_before_it_is_saved(self):
        name = names.typed_here("Fictus novus")
        self.assertEqual((name.pk, name.taxon_id, Name.objects.count()), (None, None, 0))
        self.assertEqual(names.keep(name).name, "Fictus novus")
        self.assertEqual(names.keep(names.typed_here("Fictus novus")), Name.objects.get())
