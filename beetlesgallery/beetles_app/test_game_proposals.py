"""What players call the photos that nobody has validated (game.consensus): the species of all of them are looked up with one question to the database."""
from django.db import connection
from django.test.utils import CaptureQueriesContext

from . import game
from .test_game import TrustCase, make_taxon


class SpeciesOfProposalsTests(TrustCase):
    def named(self, *species, **typed):
        """A photo for each of these, that somebody gave this name. Their ids."""
        photos = [self.roi(taxon, validated=False) for taxon in species]
        for photo, taxon in zip(photos, species):
            self.answer(self.user, photo, check=False, **{"subfamily": taxon.subfamily, "tribe": taxon.tribe, "genus": taxon.genus, "species": taxon.species} | typed)
        return [photo.id for photo in photos]

    def species(self, *ids):
        found = {entry["roi"].id: entry["taxon"] for entry in game.consensus(roi_ids=ids)}
        return [found[one] for one in ids]

    def test_each_photo_has_the_species_that_its_players_say(self):
        ids = self.named(self.t_ferr, self.t_affinis, self.t_ferr)
        self.assertEqual(self.species(*ids), [self.t_ferr, self.t_affinis, self.t_ferr])

    def test_not_a_question_for_each_photo(self):
        asked = []
        self.species(*self.named(self.t_ferr))   # what is kept for a while is there from here on
        for more in (1, 6):
            ids = self.named(*[self.t_ferr, self.t_affinis] * more)
            with CaptureQueriesContext(connection) as queries:
                self.species(*ids)
            asked.append(len(queries))
        self.assertEqual(asked[0], asked[1])

    def test_the_plain_species_and_not_one_of_its_subspecies(self):
        make_taxon(valid_species_id="0", scientific_name="Xyleborus affinis minor", subfamily=self.t_affinis.subfamily, tribe=self.t_affinis.tribe,
                   genus=self.t_affinis.genus, species=self.t_affinis.species, subspecies="minor")
        self.assertEqual(self.species(*self.named(self.t_affinis)), [self.t_affinis])

    def test_a_name_that_is_not_in_our_list_has_none(self):
        self.assertEqual(self.species(*self.named(self.t_affinis, species="unheardof")), [None])

    def test_no_species_no_question_about_it(self):
        ids = self.named(self.t_affinis, species="")
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.species(*ids), [None])
        self.assertFalse([one["sql"] for one in queries if "called" in one["sql"]])
