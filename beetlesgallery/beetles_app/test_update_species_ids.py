"""
Metadata updates refuse a species ID that is not in its table (Accepted species, or Synonyms and old names), so a
typo can't leave a beetle without its name. Only a changed ID is checked. Also: the '.0' pandas adds is dropped safely.
"""
from django.test import SimpleTestCase

from beetlesgallery.beetles_app.management.commands.process_single_update import _id_cell
from beetlesgallery.beetles_app.models import Beetles, Synonym, UpdateBatch
from beetlesgallery.beetles_app.test_pipeline_update import ProcessSingleUpdateTests, download_row, fresh
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon


class SpeciesIdCheckTests(PageBehaviourCase):
    # the helpers only (inheriting would run that class's tests twice)
    make_batch = ProcessSingleUpdateTests.make_batch
    process = ProcessSingleUpdateTests.process
    run_rows = ProcessSingleUpdateTests.run_rows

    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(valid_species_id="17")

    def test_an_unknown_accepted_species_id_fails_the_batch(self):
        good, bad = make_beetle(collection_country="USA"), make_beetle(taxon=self.taxon)

        batch = self.run_rows(download_row(good, collection_country="Peru"),
                              download_row(bad, depicts_valid_name_id="abc"))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn("Row 3: depicts_valid_name_id 'abc' is not in the Accepted species table. "
                      "Find the ID on the Taxonomy page.", batch.error_message)
        self.assertEqual(fresh(good).collection_country, "USA")
        self.assertEqual(fresh(bad).taxon, self.taxon)

    def test_a_new_row_with_an_unknown_id_fails_too(self):
        image = make_image()
        make_beetle(image=image)

        batch = self.run_rows({"record_id": "NEW", "image_id": str(image.id), "depicts_valid_name_id": "999"})

        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn("Row 2: depicts_valid_name_id '999' is not in the Accepted species table", batch.error_message)
        self.assertEqual(Beetles.objects.filter(image_asset=image).count(), 1)

    def test_a_known_id_on_a_new_row_is_linked(self):
        image = make_image()
        make_beetle(image=image)

        batch = self.run_rows({"record_id": "NEW", "image_id": str(image.id), "depicts_valid_name_id": "17",
                               "depicts_specimen": "second"})

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        self.assertEqual(Beetles.objects.get(depicts_specimen="second").taxon, self.taxon)

    def test_an_unchanged_id_that_is_no_longer_listed_does_not_block_other_edits(self):
        beetle = make_beetle(collection_country="USA", depicts_valid_name_id="OLD-1", depicts_described_name_id="D-OLD")

        batch = self.run_rows(download_row(beetle, collection_country="Peru"))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        self.assertEqual((fresh(beetle).collection_country, fresh(beetle).depicts_valid_name_id), ("Peru", "OLD-1"))

    def test_a_described_name_id_must_be_in_the_synonyms_table(self):
        Synonym.objects.create(taxon=self.taxon, name_id="S5", described_scientific_name="Testus oldname")
        known, unknown = make_beetle(), make_beetle()

        batch = self.run_rows(download_row(unknown, depicts_described_name_id="S6"))
        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn("Row 2: depicts_described_name_id 'S6' is not in the Synonyms and old names table",
                      batch.error_message)

        batch = self.run_rows(download_row(known, depicts_described_name_id="S5"))
        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        self.assertEqual(fresh(known).depicts_described_name_id, "S5")

    def test_the_word_clear_is_not_checked_as_an_id(self):
        # CLEAR empties a field (the blank-keeps change); it must never be reported as an unknown ID.
        beetle = make_beetle(taxon=self.taxon)

        batch = self.run_rows(download_row(beetle, depicts_valid_name_id="CLEAR", depicts_described_name_id=" clear "))

        self.assertNotIn("is not in the", batch.error_message)


class IdCellTests(SimpleTestCase):
    def test_only_a_trailing_point_zero_on_a_whole_number_is_dropped(self):
        cases = {
            4521.0: "4521", "4521.0": "4521", " 17 ": "17", 17: "17",
            "10.05": "10.05", "A.0B": "A.0B", "1.0.3": "1.0.3", "T1.0": "T1.0",
            "": None, "nan": "nan", float("nan"): None, None: None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(_id_cell(raw), expected)
