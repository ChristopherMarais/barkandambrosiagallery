"""A species that somebody wrote with a sign, or with a letter that nobody sees: it is found all the same, or the page asks (names.py)."""
from . import names
from .test_add_tables import AddCase
from .test_edit_pages import BEETLE, EditPageCase
from .test_edit_tables import MINOR
from .testing import make_sample, make_species

ONLY_THE_GENUS = "Only the genus of this name is in our species list."
GENUS = "Fictus sp. undetermined"


class SignsTests(AddCase):
    def said(self, name):
        """(The entry that a beetle with this name gets, what the page says about it, what it could be)"""
        load = self.check("scientificName,individualCount,country,locality,eventDate,recordedBy\n\"{}\",1,Norway,Old Mill,2017-06-14,x".format(name.replace('"', '""')))
        [line] = load.report["new"]
        remarks = [(one["why"], one["instead"]) for one in load.report["look_at"]["first"] if one["column"].startswith("Species")]
        return line["species"] if line["is_known"] else None, *(remarks or [("", [])])[0]

    def test_a_sign_or_a_hidden_letter_makes_no_difference(self):
        for name in ("Fictus minor, Doe 1900", "Fictus minor, Doe, 1900", "Fictus minor,", "Fictus minor;", "Fictus minor:", "Fictus minor.", "Fictus, minor", "Fictus: minor Doe",
                     "Fictus minor\u200b", "Fictus\u200b minor", "\ufeffFictus minor", "Fic\u00adtus minor", "Fictus minor\u200e", "Fictus\u00a0minor", "FICTUS MINOR."):
            self.assertEqual(self.said(name), (MINOR, "", []), ascii(name))

    def test_it_asks_when_somebody_wrote_a_species_and_only_the_genus_is_found(self):
        for name in ("FICTUS MINORR", "FICTUS MINORR.", "Fictus Minorr", "Fictus minor*", "Fictus minor?", "Fictus [minor]", "Fictus 'minor'", "Fictus minor_", "Fictus m\u00ednor", "Fictus minor1"):
            self.assertEqual(self.said(name), (GENUS, ONLY_THE_GENUS, ["Fictus minor Doe, 1900"]), name)
        self.assertEqual(self.said("Fictus quitenew*"), (GENUS, ONLY_THE_GENUS, []))

    def test_it_does_not_ask_when_only_the_genus_was_meant(self):
        for name in ("Fictus", "Fictus sp.", "Fictus sp. 1", "Fictus sp.1", "Fictus sp_12", "Fictus sp2", "Fictus sp.nov.", "Fictus spp.", "Fictus spec.", "Fictus undet.",
                     "Fictus undetermined.", "Fictus unknown.", "Fictus Indet.", "Fictus cf. minor", "Fictus nr. minor", "Fictus X27", "Fictus x27", "Fictus 3",
                     "Fictus sp_round", "Fictus spRound", "Fictus cfMinorRound", "Fictus minor_group", "Fictus Doe, 1900", "Fictus DeDoe, 1900",
                     "Fictus Minorr, 1900", "Fictus Doe", "Fictus (Fictus)"):
            self.assertEqual(self.said(name), (GENUS, "", []), name)

    def test_a_name_that_is_cut_short(self):
        """The full stop says that there is more of it."""
        self.assertEqual(self.said("Fictus min."), (GENUS, ONLY_THE_GENUS, ["Fictus minor Doe, 1900"]))
        self.assertEqual(self.said("Fictus min"), (None, "This name is not in our species list.", ["Fictus minor Doe, 1900"]))

    def test_a_name_that_is_not_in_our_list_is_told_as_before(self):
        for name, instead in (("Fictus novus", GENUS), ("Fictus minorr", "Fictus minor Doe, 1900")):
            for sign in ("", ".", ",", "\u200b"):   # they make no difference here either
                self.assertEqual(self.said(name + sign), (None, "This name is not in our species list.", [instead]), ascii(name + sign))

    def test_two_kinds_of_beetle(self):
        make_species("Novus major", genus="Novus", species="major")
        for name in ("Fictus minor, major", "Fictus minor, F. major", "Fictus / Novus", "Fictus minor and Novus major"):
            self.assertIn("These look like two kinds of beetle.", self.said(name)[1], name)

    def test_what_people_decided_is_not_asked_again(self):
        name = names.keep(names.typed_here("Fictus minor*"))
        names.decide(name.pk, name.taxon_id, self.by, name.stamp)
        self.assertEqual(self.said("Fictus minor*"), (GENUS, "", []))


class SignsInTheFormTests(EditPageCase):
    def test_the_form_for_one_beetle_asks_too(self):
        make_species(GENUS, genus="Fictus", species="sp. undetermined")
        make_species("Fictus minor", scientific_name_authority="Doe, 1900")
        sample = make_sample(1, species="Fictus major")
        self.open(BEETLE, sample)
        self.send(scientificName="Fictus minor*")
        self.assertEqual((self.problems(), self.offers("scientificName")), ({"scientificName": ONLY_THE_GENUS}, ["Fictus minor Doe, 1900"]))
        self.send(scientificName="Fictus minor.")
        self.assertSaved()
        sample.refresh_from_db()
        self.assertEqual((sample.current.scientificName, sample.current.taxon.scientific_name), ("Fictus minor.", "Fictus minor"))
