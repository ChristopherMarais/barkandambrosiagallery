"""Which of our species a name of the lab is (names.py): how it is found, what is kept, and that all samples follow."""
import os
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase

from beetlesgallery.beetles_app import species_draft
from beetlesgallery.beetles_app.models import Synonym, Taxon
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.lab import names
from beetlesgallery.lab.locking import Busy
from beetlesgallery.lab.models import Identification, Load, Name
from beetlesgallery.lab.names import OurNames
from beetlesgallery.lab.rows import Row, put_rows
from beetlesgallery.lab.test_loading import LoadingCase
from beetlesgallery.lab.test_locking import SomebodyElse
from beetlesgallery.lab.testing import make_sample, make_species

SAME, OLDER, GROUP, OTHER_YEAR, OTHERWISE, NOT_FOUND = Name.Found
ID = "made-up "   # the start of every species ID that make_species gives


def ours(name, author="Nobody, 1900", older=(), tribe="Fictini", **fields):
    """A species in our list, with the names it had before: {name: author}, or only the names."""
    species = make_species(name, scientific_name_authority=author, tribe=tribe, subfamily="Fictinae", **fields)
    for n, old in enumerate(older):
        Synonym.objects.create(taxon=species, name_id=f"{name} {n}", described_scientific_name=old,
                               described_scientific_name_authority=older[old] if isinstance(older, dict) else author)
    return species


class FindTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ours("Fictus minor", older=["Vetus minor", "Vetus duplex"])
        ours("Alius unus", older=["Vetus duplex"])
        ours("Fictus longicornis")
        ours("Fictus gemellus alter")
        ours("Fictus gemellus gemellus")
        ours("Remotus solus", tribe="Remotini")
        ours("Fictus sp. undetermined")
        ours("Fictini sp. undetermined", genus="Fictini")
        cls.names = OurNames()

    def find(self, name, rank="species", **fields):
        return self.names.find({"scientificName": name, "taxonRank": rank, **fields})

    def assertFinds(self, answer, how, *species, sure=None):
        found, candidates = answer
        self.assertEqual((found, [one.removeprefix(ID) for one in candidates]), (how, list(species)))
        self.assertEqual(Name(found=found, candidates=candidates).sure is not None, how in (SAME, OLDER, GROUP) if sure is None else sure)

    def test_the_same_name(self):
        for name in ("Fictus minor", "FICTUS  minor", "Fictus minor Nobody, 1900", "<i>Fictus minor</i> Nobody",
                     "Fictus (Subfictus) minor (Nobody, 1900)", "Fictus minor minor"):
            self.assertFinds(self.find(name), SAME, "Fictus minor")
        self.assertFinds(self.find("Fictus minor", rank="morphospecies"), SAME, "Fictus minor")
        self.assertFinds(self.find("Fictus minor", acceptedNameUsage="not recorded"), SAME, "Fictus minor")

    def test_a_species_that_has_subspecies(self):
        """Our list has no row for the species itself then."""
        self.assertFinds(self.find("Fictus gemellus Nobody, 1900"), SAME, "Fictus gemellus gemellus")
        self.assertFinds(self.find("Fictus gemellus alter"), SAME, "Fictus gemellus alter")

    def test_an_older_name(self):
        self.assertFinds(self.find("Vetus minor Nobody, 1900"), OLDER, "Fictus minor")
        self.assertFinds(self.find("Novus minor", acceptedNameUsage="Fictus minor Nobody, 1900"), OLDER, "Fictus minor")
        self.assertFinds(self.find("Novus minor", originalNameUsage="Vetus minor"), OLDER, "Fictus minor")

    def test_an_older_name_of_two_species(self):
        self.assertFinds(self.find("Vetus duplex"), OLDER, "Alius unus", "Fictus minor", sure=False)
        self.assertFinds(self.find("Vetus duplex", acceptedNameUsage="Alius unus"), OLDER, "Alius unus")

    def test_the_lab_says_that_it_is_another_species_of_ours(self):
        self.assertFinds(self.find("Fictus minor", acceptedNameUsage="Alius unus"), SAME, "Fictus minor", "Alius unus", sure=False)

    def test_written_another_way(self):
        self.assertFinds(self.find("Alius una"), OTHERWISE, "Alius unus")
        for name in ("Fictus longicorniss", "Fictus lngicornis", "Fictus longicornus", "Fictus lonngicorne"):
            self.assertFinds(self.find(name), OTHERWISE, "Fictus longicornis")
        self.assertFinds(self.find("Fictus minorr"), OTHERWISE, "Fictus minor")
        self.assertFinds(self.find("Fictus longicorne", acceptedNameUsage="Novus longicornis"), OTHERWISE, "Fictus longicornis")
        self.assertFinds(self.find("Fictus longicorniss Nobody, 1950"), NOT_FOUND, "Fictus sp. undetermined")

    def test_in_another_genus(self):
        """Only in the same tribe, and not when the years say that it is another species."""
        self.assertFinds(self.find("Alius longicornis (Nobody, 1901)", taxonTribe="Fictini"), OTHERWISE, "Fictus longicornis")
        for name, tribe in (("Alius longicornis", "Remotini"), ("Alius longicornis", None), ("Alius longicornis Nobody, 1950", "Fictini")):
            self.assertEqual(self.find(name, taxonTribe=tribe)[0], NOT_FOUND, (name, tribe))

    def test_in_another_genus_or_with_a_typing_error(self):
        """Nobody can say which of the two it is without looking, so both are offered."""
        ours("Novus tumidus", tribe="Novini")
        ours("Vetus timidus", tribe="Novini")
        self.names = OurNames()
        self.assertFinds(self.find("Vetus tumidus", taxonTribe="Novini"), OTHERWISE, "Novus tumidus", "Vetus timidus")

    def test_only_a_group(self):
        for name, rank in (("Fictus", "genus"), ("Fictus sp_1", "morphospecies"), ("Fictus sp. 3", None), ("Fictus X27", "species"),
                           ("Fictus cf. minor", "species")):
            self.assertFinds(self.find(name, rank=rank), GROUP, "Fictus sp. undetermined")
        self.assertFinds(self.find("Fictini", rank="tribe"), GROUP, "Fictini sp. undetermined")
        self.assertFinds(self.find("Vetus", rank="genus", acceptedNameUsage="Fictus Nobody, 1890"), GROUP, "Fictus sp. undetermined")

    def test_the_place_in_the_labs_own_list_is_only_a_suggestion(self):
        """The lab has weevils of other subfamilies under ours."""
        self.assertFinds(self.find("Novus sp_1", rank="morphospecies", taxonGenus="Novus", taxonTribe="Fictini"), NOT_FOUND, "Fictini sp. undetermined")
        self.assertFinds(self.find("Alius sp_1", rank="morphospecies", taxonGenus="Alius", taxonTribe="Fictini"), NOT_FOUND, "Fictini sp. undetermined")
        for name in ("Coleoptera", "Fictinae", "not recorded", "", None):   # Fictinae: we have it, but no row for it
            self.assertFinds(self.find(name, rank=None), NOT_FOUND)

    def test_a_species_we_do_not_have(self):
        self.assertFinds(self.find("Fictus absens"), NOT_FOUND, "Fictus sp. undetermined")
        self.assertFinds(self.find("Papilio absens"), NOT_FOUND)

    def test_our_list_is_read_once(self):
        with self.assertNumQueries(2):
            our_names = OurNames()
            for name in ("Fictus minor", "Vetus minor", "Alius una", "Fictus absens", "Coleoptera"):
                our_names.find({"scientificName": name})


class TheYearTests(TestCase):
    """The same name was sometimes given to two kinds of beetle. The year says which one is meant."""
    @classmethod
    def setUpTestData(cls):
        ours("Fictus idem", "First, 1900")
        ours("Fictus novus", "Third, 2020", older={"Fictus idem": "Second, 1950"})
        ours("Fictus solus", "First, 1900", older={"Vetus solus": "First, 1900"})
        cls.names = OurNames()

    def find(self, name, **fields):
        found, candidates = self.names.find({"scientificName": name, "taxonRank": "species", **fields})
        return found, [one.removeprefix(ID) for one in candidates]

    def test_it_says_which_of_two_is_meant(self):
        self.assertEqual(self.find("Fictus idem First, 1900"), (SAME, ["Fictus idem"]))
        self.assertEqual(self.find("Fictus idem (Second, 1951)"), (OLDER, ["Fictus novus"]))
        self.assertEqual(self.find("Fictus idem"), (SAME, ["Fictus idem"]))   # without a year it is the one that has the name now

    def test_when_it_does_not_fit_a_person_has_to_look(self):
        self.assertEqual(self.find("Fictus idem Another, 1980"), (OTHER_YEAR, ["Fictus idem", "Fictus novus"]))
        self.assertEqual(self.find("Fictus solus First, 1980"), (OTHER_YEAR, ["Fictus solus"]))
        self.assertEqual(self.find("Vetus solus First, 1980"), (OTHER_YEAR, ["Fictus solus"]))
        self.assertIsNone(Name(found=OTHER_YEAR, candidates=["1"]).sure)

    def test_unless_the_lab_has_the_right_year_with_the_name_it_uses_now(self):
        self.assertEqual(self.find("Fictus solus First, 1980", acceptedNameUsage="Fictus solus First, 1900"), (SAME, ["Fictus solus"]))
        self.assertEqual(self.find("Vetus solus First, 1980", acceptedNameUsage="Fictus solus First, 1900"), (OLDER, ["Fictus solus"]))
        self.assertEqual(self.find("Novus solus", acceptedNameUsage="Fictus solus First, 1980"), (OTHER_YEAR, ["Fictus solus"]))

    def test_why_an_entry_is_offered(self):
        older = ["Vetus alter Nobody, 1900", "Novus alter Nobody, 1950", "Vetus tertius Nobody, 1900"]
        entry = Taxon(scientific_name="Fictus solus")
        self.assertEqual(names.older_name("Fictus alter Nobody, 1951", entry, older), "Novus alter Nobody, 1950")
        self.assertEqual(names.older_name("Fictus altera", entry, older), "Vetus alter Nobody, 1900")
        self.assertEqual(names.older_name("Fictus sola", entry, older), "")   # its present name looks like it
        for other in ("Fictus absens", "Fictus", ""):
            self.assertEqual(names.older_name(other, entry, older), "")


class NamesCase(TestCase):
    """Names in the lab's list, with one sample each."""
    @classmethod
    def setUpTestData(cls):
        cls.ann = get_user_model().objects.create_user("ann", password="pw")
        cls.ben = get_user_model().objects.create_user("ben", password="pw")
        ours("Fictus minor")
        ours("Fictus major")
        ours("Fictus sp. undetermined")

    def at_lab(self, number, written, **row):
        put_rows("taxa", [Row(number, {"scientificName": written, "taxonRank": "species", **row})])
        names.look_again()
        name = Name.objects.get(pk=number)
        if not name.identifications.exists():
            make_sample(name=name, taxon_id=name.taxon_id, scientificName=written)
        return name

    def now(self, number):
        """(what the name is, by whom), after a check that its samples say the same."""
        name = Name.objects.get(pk=number)
        self.assertEqual(set(name.identifications.values_list("taxon", flat=True)), {name.taxon_id})
        self.assertEqual(name.decided_at is None, name.decided_by_id is None)
        self.assertEqual(name.decided_by_name, name.decided_by.username if name.decided_by else "")
        return name.taxon_id and name.taxon_id.removeprefix(ID), name.decided_by and name.decided_by.username

    def decide(self, number, species, by=None):
        names.decide(number, species and ID + species, by or self.ann, Name.objects.get(pk=number).stamp)


class DecideTests(NamesCase):
    def test_all_samples_with_the_name_follow(self):
        name = self.at_lab(1, "Fictus minorr")
        make_sample(name=name, scientificName="Fictus minorr")
        other = make_sample(scientificName="Fictus minorr")   # no name of the lab's list: somebody typed this here
        self.assertEqual(self.now(1), (None, None))
        self.decide(1, "Fictus minor")
        self.assertEqual(self.now(1), ("Fictus minor", "ann"))
        self.assertEqual(name.identifications.count(), 2)
        self.assertIsNone(Identification.objects.get(sample=other).taxon_id)

    def test_not_in_our_list_and_back(self):
        self.at_lab(1, "Fictus minor")
        self.assertEqual(self.now(1), ("Fictus minor", None))
        self.decide(1, None)
        self.assertEqual(self.now(1), (None, "ann"))
        names.undo(1, Name.objects.get(pk=1).stamp)
        self.assertEqual(self.now(1), ("Fictus minor", None))   # what was found counts again

    def test_undo_when_nothing_was_sure(self):
        self.at_lab(1, "Fictus minorr")
        self.decide(1, "Fictus major")
        names.undo(1, Name.objects.get(pk=1).stamp)
        self.assertEqual(self.now(1), (None, None))
        self.assertEqual(Name.objects.get(pk=1).candidates, [ID + "Fictus minor"])

    def test_two_people_at_the_same_time(self):
        seen = self.at_lab(1, "Fictus minorr").stamp
        names.decide(1, ID + "Fictus minor", self.ann, seen)
        with self.assertRaises(names.TooLate):
            names.decide(1, ID + "Fictus major", self.ben, seen)
        with self.assertRaises(names.TooLate):
            names.undo(1, seen)
        self.assertEqual(self.now(1), ("Fictus minor", "ann"))
        self.decide(1, "Fictus major", self.ben)   # and once Ben has seen what Ann said
        self.assertEqual(self.now(1), ("Fictus major", "ben"))

    def test_every_decision_is_kept(self):
        self.at_lab(1, "Fictus minorr")
        self.decide(1, "Fictus minor")
        self.decide(1, None, self.ben)
        names.undo(1, Name.objects.get(pk=1).stamp)
        self.assertEqual([(one.taxon_id, one.decided_by and one.decided_by.username) for one in Name.objects.get(pk=1).history.order_by("history_id")],
                         [(ID + "Fictus minor", "ann"), (None, "ben"), (None, None)])


class WhileACopyIsLoadedTests(NamesCase):
    def test_nobody_decides_and_nothing_is_lost(self):
        """A load makes all samples again. What somebody decides in the meantime would only be with the old ones."""
        Name.objects.create(pk=1, name="Fictus minorr")
        load = SomebodyElse(self)
        load.locks(shared=False)
        with self.assertRaises(Busy):
            self.decide(1, "Fictus minor")
        self.assertIsNone(Name.objects.get(pk=1).taxon_id)
        load.is_done()
        self.decide(1, "Fictus minor")
        self.assertEqual(Name.objects.get(pk=1).taxon_id, ID + "Fictus minor")
        with self.assertRaises(Busy):
            load.locks(shared=False)   # and a load waits for a person who is quicker


class LookAgainTests(NamesCase):
    """Our own list was updated, or the lab's."""

    def test_nobody_decides_in_the_meantime(self):
        """All names are read, looked up and written. A decision between the first and the last of those would be written over."""
        somebody, tried = SomebodyElse(self), []

        def they_try(ours):
            with self.assertRaises(Busy):
                somebody.locks(shared=True)   # what decide() begins with
            tried.append("decide")
            return {}, []

        with mock.patch.object(names, "look_up_all", side_effect=they_try):
            names.look_again()
        self.assertEqual(tried, ["decide"])

    def test_our_list_is_updated_during_the_first_load(self):
        """There are no samples yet. But the ones on their way have their names looked up in the list as it was."""
        for state, times in ((Load.State.CHECKED, 0), (Load.State.LOADING, 1)):
            Load.objects.create(file_name="lab.sqlite", state=state)
            with mock.patch.object(names, "look_again") as again, self.captureOnCommitCallbacks(execute=True):
                names.our_list_updated({})
            self.assertEqual(again.call_count, times, state)

    def test_our_list_is_updated_during_a_load(self):
        """Two species became one. That waits for the load, and is not lost: nobody updates the list a second time."""
        SomebodyElse(self).locks(shared=False)
        Identification.objects.create(sample=make_sample(), scientificName="Fictus minor", taxon=Taxon.objects.get(scientific_name="Fictus minor"))
        with self.assertRaisesMessage(OperationalError, "lock timeout"):
            names.our_list_updated({ID + "Fictus minor": ID + "Fictus major"})

    def test_a_new_species_is_found(self):
        self.at_lab(1, "Fictus novus")
        self.assertEqual(self.now(1), (None, None))
        ours("Fictus novus")
        names.look_again()
        self.assertEqual(self.now(1), ("Fictus novus", None))

    def test_what_was_found_stays_when_our_species_gets_another_name(self):
        self.at_lab(1, "Fictus minor")
        Taxon.objects.filter(scientific_name="Fictus minor").update(scientific_name="Novus parvus", genus="Novus", species="parvus")
        names.look_again()
        self.assertEqual(self.now(1), ("Fictus minor", None))   # the species ID is still the same
        ours("Alius verus", older=["Fictus minor"])
        names.look_again()
        self.assertEqual(self.now(1), ("Alius verus", None))   # unless it is found for sure somewhere else

    def test_what_somebody_decided_stays(self):
        self.at_lab(1, "Fictus novus")
        self.decide(1, "Fictus minor")
        ours("Fictus novus")
        names.look_again()
        self.assertEqual(self.now(1), ("Fictus minor", "ann"))

    def test_not_in_our_list_is_asked_again_when_there_is_something_new(self):
        self.at_lab(1, "Fictus novus")
        self.decide(1, None)
        ours("Alius sextus")   # nothing like it
        names.look_again()
        self.assertEqual(self.now(1), (None, "ann"))
        ours("Fictus novuss")
        names.look_again()
        self.assertEqual(self.now(1), (None, None))
        self.assertEqual(Name.objects.get(pk=1).candidates, [ID + "Fictus novuss"])
        self.decide(1, None)
        ours("Fictus novus")
        names.look_again()
        self.assertEqual(self.now(1), ("Fictus novus", None))

    def test_a_species_that_is_gone_from_our_list(self):
        self.at_lab(1, "Fictus minor")
        self.at_lab(2, "Quite another")
        self.decide(2, "Fictus minor")
        by_hand = make_sample(species="Fictus minor")
        Taxon.objects.filter(scientific_name="Fictus minor").delete()
        names.look_again()
        self.assertEqual((self.now(1), self.now(2)), ((None, None), (None, None)))
        said = Identification.objects.get(sample=by_hand)
        self.assertEqual((said.taxon_id, said.scientificName), (None, "Fictus minor"))

    def test_the_lab_gives_a_number_to_another_name(self):
        self.at_lab(1, "Fictus minorr")
        self.decide(1, "Fictus minor")
        self.at_lab(1, "Fictus  MINORR")   # that is the same one
        self.assertEqual(self.now(1), ("Fictus minor", "ann"))
        self.at_lab(1, "Fictus majorr")
        self.assertEqual(self.now(1), (None, None))
        self.assertEqual(Name.objects.get(pk=1).candidates, [ID + "Fictus major"])

    def test_only_what_is_different_is_written(self):
        self.at_lab(1, "Fictus minor")
        self.at_lab(2, "Fictus majorr")
        self.assertEqual(names.look_up_all(OurNames())[1], [])
        ours("Fictus majorr")
        self.assertEqual([name.pk for name in names.look_up_all(OurNames())[1]], [2])


class OurListIsUpdatedTests(PageBehaviourCase):
    """The ways in which our own list is updated, from the outside."""

    def setUp(self):
        super().setUp()
        self.minor, self.major = ours("Fictus minor"), ours("Fictus major")
        put_rows("taxa", [Row(number, {"scientificName": written, "taxonRank": "species"})
                          for number, written in ((1, "Fictus minor"), (2, "Fictus novus"))])
        for name in names.look_up_all(OurNames())[1]:
            make_sample(name=name, taxon_id=name.taxon_id, scientificName=name.name)
        self.by_hand = Identification.objects.get(sample=make_sample(species="Fictus minor"))

    def publish(self, **change):
        species_draft.stage_change(self.superuser, **change)
        with self.captureOnCommitCallbacks(execute=True):
            species_draft.publish_draft(self.superuser, "a test")

    def samples_of(self, number):
        return set(Identification.objects.filter(name=number).values_list("taxon__scientific_name", flat=True))

    def merge(self, **extra):
        self.publish(kind="merge_species", target_id=self.minor.valid_species_id,
                     fields={"merge_into_species_id": self.major.valid_species_id}, extra=extra)
        self.by_hand.refresh_from_db()

    def test_samples_of_a_species_that_becomes_part_of_another_one_follow(self):
        self.merge()
        self.assertEqual((self.samples_of(1), self.by_hand.taxon_id), ({"Fictus major"}, self.major.valid_species_id))

    def test_also_when_the_name_is_not_kept_as_an_older_one(self):
        self.merge(add_as_synonym=False)
        self.assertFalse(Synonym.objects.exists())
        self.assertEqual((self.samples_of(1), self.by_hand.taxon_id), ({"Fictus major"}, self.major.valid_species_id))

    def test_a_new_species(self):
        self.assertEqual(self.samples_of(2), {None})
        self.publish(kind="add_species", fields={"scientific_name": "Fictus novus", "subfamily": "Fictinae", "tribe": "Fictini"})
        self.assertEqual(self.samples_of(2), {"Fictus novus"})

    def test_a_whole_new_table_of_species(self):
        with tempfile.TemporaryDirectory() as folder:
            tables = {}
            for table, export in (("species", species_draft.export_valid_species_csv), ("synonyms", species_draft.export_described_names_csv)):
                tables[table] = os.path.join(folder, table)
                with open(tables[table], "wb") as file:
                    file.write(export().replace(b"Fictus major", b"Fictus novus"))
            with self.captureOnCommitCallbacks(execute=True):
                call_command("migrate_taxonomy_to_db", stdout=mock.Mock(), **tables)
        self.assertEqual((self.samples_of(1), self.samples_of(2)), ({"Fictus minor"}, {"Fictus novus"}))

    def test_an_error_with_the_samples_does_not_stop_it(self):
        with mock.patch.object(names, "OurNames", side_effect=RuntimeError("made up")), self.assertLogs("django.test", "ERROR"):
            self.publish(kind="add_species", fields={"scientific_name": "Fictus novus", "subfamily": "Fictinae", "tribe": "Fictini"})
        self.assertTrue(Taxon.objects.filter(scientific_name="Fictus novus").exists())
        self.assertEqual(self.samples_of(2), {None})


class LoadingTests(LoadingCase):
    """What a load does with the names."""

    def setUp(self):
        ours("Fictus minor", older=["Vetus minor"])
        ours("Fictus sp. undetermined")
        self.taxa = [{"taxonID": 1, "scientificName": "Fictus minor Nobody, 1900"}, {"taxonID": 2, "scientificName": "Fictus minorr"},
                     {"taxonID": 3, "scientificName": "Fictus", "taxonRank": "genus"}, {"taxonID": 4, "scientificName": "Papilio absens"},
                     {"taxonID": 5, "scientificName": "Fictus nemo"}]

    def test_samples_get_an_entry_of_our_list(self):
        load = self.load({"uffeID": 1, "taxonID": 1, "scientificName": "Fictus minor"}, {"uffeID": 2, "taxonID": 2, "scientificName": "Fictus minorr"},
                         {"uffeID": 3, "taxonID": 3}, {"uffeID": 4, "taxonID": 4}, {"uffeID": 5, "taxonID": 4}, {"uffeID": 6, "taxonID": 0},
                         taxa=self.taxa)
        self.assertEqual(list(Identification.objects.order_by("sample").values_list("sample", "name", "taxon", "scientificName")), [
            (1, 1, ID + "Fictus minor", "Fictus minor"), (2, 2, None, "Fictus minorr"), (3, 3, ID + "Fictus sp. undetermined", "Fictus"),
            (4, 4, None, "Papilio absens"), (5, 4, None, "Papilio absens")])
        made = load.report["made"]
        self.assertEqual((made["in_our_list"], made["names_to_decide"], made["samples_to_decide"]), (2, 2, 3))
        self.assertEqual(Name.objects.count(), 5)   # the one that nobody used too: an export needs its number

    def test_the_number_in_the_labs_list_counts_and_not_the_text(self):
        """The lab sometimes corrects a name in its list, and the samples keep the old text."""
        self.load({"uffeID": 1, "taxonID": 1, "scientificName": "Fictus wrong"}, taxa=self.taxa)
        said = Identification.objects.get()
        self.assertEqual((said.taxon_id, said.scientificName), (ID + "Fictus minor", "Fictus wrong"))

    def test_a_name_without_a_number_in_the_labs_list(self):
        """It is the one that is written the same way there. When there is none, what our own list says."""
        self.load({"uffeID": 1, "scientificName": "Vetus minor"}, {"uffeID": 2, "taxonID": 99, "scientificName": "Fictus minorr"},
                  {"uffeID": 3, "identifiedBy": "Ann Example"}, {"uffeID": 4, "scientificName": "Fictus novissimus"}, taxa=self.taxa)
        self.assertEqual(list(Identification.objects.order_by("sample").values_list("name", "taxon")),
                         [(None, ID + "Fictus minor"), (2, None), (None, None), (None, None)])

    def test_what_somebody_decided_is_still_there_after_the_next_load(self):
        rows = [{"uffeID": 1, "taxonID": 2}, {"uffeID": 2, "taxonID": 4}]
        self.load(*rows, taxa=self.taxa)
        names.decide(2, ID + "Fictus minor", self.user, "")
        names.decide(4, None, self.user, "")
        load = self.load(*rows, {"uffeID": 3, "taxonID": 2}, taxa=self.taxa)
        self.assertEqual(list(Identification.objects.order_by("sample").values_list("taxon", flat=True)), [ID + "Fictus minor", None, ID + "Fictus minor"])
        self.assertEqual((load.report["made"]["in_our_list"], load.report["made"]["names_to_decide"]), (2, 0))
        self.assertEqual(set(Name.objects.exclude(decided_at=None).values_list("pk", "decided_by")), {(2, self.user.pk), (4, self.user.pk)})

    def test_the_check_updates_no_names(self):
        self.load({"uffeID": 1, "taxonID": 5}, taxa=self.taxa)
        before = list(Name.objects.order_by("id").values())
        self.check({"resources": [{"uffeID": 1, "taxonID": 5}], "taxa": [{"taxonID": 5, "scientificName": "Fictus minor"}]})
        self.assertEqual(list(Name.objects.order_by("id").values()), before)


class SearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ours("Fictus minor", older=["Vetus alter"])
        ours("Fictus major")
        ours("Alius fictus")
        ours("Fictus sp. undetermined")
        for n in range(12):
            ours(f"Multus m{'abcdefghijkl'[n]}")

    def found(self, said):
        return [f"{entry.scientific_name} ({older})" if older else entry.scientific_name for entry, older in names.search(said)]

    def test_what_is_found(self):
        self.assertEqual(self.found("fictus"), ["Fictus sp. undetermined", "Fictus major", "Fictus minor", "Alius fictus"])
        self.assertEqual(self.found(" FICT  min "), ["Fictus minor"])
        self.assertEqual(self.found("alter"), ["Fictus minor (Vetus alter)"])
        self.assertEqual(self.found("vet alt"), ["Fictus minor (Vetus alter)"])
        self.assertEqual(self.found("(Vetus) alter,"), ["Fictus minor (Vetus alter)"])
        for nothing in ("", " ", "f", "fictus absens", "ictus", "100%", "???"):
            self.assertEqual(self.found(nothing), [], nothing)

    def test_not_more_than_fit(self):
        self.assertEqual(len(self.found("multus")), 10)
        self.assertEqual(len(names.search("multus", most=3)), 3)
