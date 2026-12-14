"""
Metadata updates: a blank cell leaves the stored value as it is; CLEAR (any case, spaces allowed) empties the field.
NEW rows still treat a blank as "not set".
"""
from datetime import date
from decimal import Decimal

from beetlesgallery.beetles_app.models import Beetles, Synonym, UpdateBatch
from beetlesgallery.beetles_app.test_pipeline_update import ProcessSingleUpdateTests, download_row, fresh
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

BOX = dict(bbox_x="0.1", bbox_y="0.1", bbox_width="0.2", bbox_height="0.2")


class BlankKeepsClearEmptiesTests(PageBehaviourCase):
    # the helpers only (inheriting would run that class's tests twice)
    make_batch = ProcessSingleUpdateTests.make_batch
    process = ProcessSingleUpdateTests.process
    run_rows = ProcessSingleUpdateTests.run_rows

    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(valid_species_id="17")

    def full_beetle(self):
        return make_beetle(
            taxon=self.taxon, bbox="validated", alias_id="UF-1", specimen_notes="old note",
            collection_country="USA", depicts_described_name_id="D9", label_source="expert",
            label_source_detail="A. Person", update_notes="checked",
            image=make_image(photographer="A. Old", image_notes="sharp"),
        )

    def blank_row(self, beetle):
        # A download with every editable cell emptied
        return {column: "" for column in download_row(beetle)} | {
            "record_id": str(beetle.id), "label_source": "", "label_source_detail": "", "update_notes": "",
        }

    def test_blank_cells_leave_every_field_as_it_is(self):
        beetle = self.full_beetle()
        before = download_row(beetle)

        batch = self.run_rows(self.blank_row(beetle))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        beetle = fresh(beetle)
        self.assertEqual(download_row(beetle), before)
        self.assertEqual((beetle.taxon, beetle.label_source, beetle.label_source_detail, beetle.update_notes),
                         (self.taxon, "expert", "A. Person", "checked"))
        self.assertEqual(batch.rows_changed, 0)

    def test_clear_empties_fields_on_the_record_and_the_image(self):
        beetle = self.full_beetle()

        batch = self.run_rows(download_row(
            beetle, specimen_notes="CLEAR", alias_id=" clear ", depicts_valid_name_id="Clear",
            depicts_described_name_id="CLEAR", photographer="CLEAR", collection_country="Peru",
        ) | {"label_source": "CLEAR", "label_source_detail": "CLEAR", "update_notes": "CLEAR"})

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        beetle = fresh(beetle)
        self.assertEqual(
            (beetle.specimen_notes, beetle.alias_id, beetle.depicts_valid_name_id, beetle.taxon,
             beetle.depicts_described_name_id, beetle.collection_country),
            (None, None, None, None, None, "Peru"),
        )
        self.assertEqual((beetle.label_source, beetle.label_source_detail), ("", ""))
        self.assertFalse(beetle.update_notes)
        self.assertIsNone(beetle.image_asset.photographer)
        self.assertEqual(beetle.image_asset.image_notes, "sharp")

    def test_clear_in_all_four_box_cells_removes_the_box(self):
        beetle = make_beetle(bbox="unvalidated")

        batch = self.run_rows(download_row(beetle, **{c: "CLEAR" for c in BOX}))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        self.assertIsNone(fresh(beetle).bbox_x)

    def test_clear_in_only_some_box_cells_is_refused(self):
        beetle = make_beetle(bbox="unvalidated")

        batch = self.run_rows(download_row(beetle, bbox_x="CLEAR", bbox_y="", bbox_width="", bbox_height=""))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn("Row 2: a box needs all four", batch.error_message)
        self.assertIn("write CLEAR in all four", batch.error_message)
        self.assertEqual(fresh(beetle).bbox_x, 0.1)

    def test_one_box_value_can_change_with_the_others_blank(self):
        beetle = make_beetle(bbox="unvalidated")

        batch = self.run_rows(download_row(beetle, bbox_x="0.3", bbox_y="", bbox_width="", bbox_height=""))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        beetle = fresh(beetle)
        self.assertEqual(beetle.bbox_x, 0.3)
        self.assertIsNotNone(beetle.bbox_width)

    def test_clear_on_a_validation_flag_is_refused(self):
        for column in ("bbox_is_validated", "is_validated"):
            with self.subTest(column=column):
                beetle = make_beetle(bbox="validated", collection_country="USA")

                batch = self.run_rows(download_row(beetle, collection_country="Peru", **{column: "CLEAR"}))

                self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
                self.assertIn(f"Row 2: {column} cannot be CLEAR", batch.error_message)
                self.assertEqual(fresh(beetle).collection_country, "USA")

    def test_a_new_row_treats_blank_and_clear_as_not_set(self):
        image = make_image()
        make_beetle(image=image, bbox="unvalidated")

        batch = self.run_rows({
            "record_id": "NEW", "image_id": str(image.id), **BOX, "depicts_specimen": "second",
            "specimen_notes": "", "alias_id": "CLEAR", "label_source": "", "bbox_is_validated": "",
        })

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        created = Beetles.objects.get(image_asset=image, depicts_specimen="second")
        self.assertEqual((created.specimen_notes, created.alias_id, created.label_source), (None, None, ""))
        self.assertFalse(created.bbox_is_validated)


class ReviewFixesTests(PageBehaviourCase):
    """A value that can't be read, pandas typing, rows that share an image, and the duplicate-box check."""
    make_batch = ProcessSingleUpdateTests.make_batch
    process = ProcessSingleUpdateTests.process
    run_rows = ProcessSingleUpdateTests.run_rows

    def test_a_value_that_cannot_be_read_is_an_error_not_an_empty_field(self):
        cases = {
            "image_date_taken": ("5/17/2024", "must be a date like 2024-05-17"),
            "resolution_in_ppmm": ("12,5", "must be a number like 12.5"),
            "image_has_multiple_individuals": ("ys", "must be true or false"),
        }
        for column, (raw, message) in cases.items():
            with self.subTest(column=column):
                image = make_image(image_date_taken=date(2020, 1, 1), resolution_in_ppmm=Decimal("10"),
                                   image_has_multiple_individuals=True)
                beetle = make_beetle(image=image)

                batch = self.run_rows(download_row(beetle, **{column: raw}))

                self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
                self.assertIn(f"Row 2: {column} '{raw}' {message}", batch.error_message)
                image.refresh_from_db()
                self.assertEqual((image.image_date_taken, image.resolution_in_ppmm, image.image_has_multiple_individuals),
                                 (date(2020, 1, 1), Decimal("10"), True))

    def test_a_year_first_date_with_slashes_is_read(self):
        beetle = make_beetle()

        batch = self.run_rows(download_row(beetle, image_date_taken="2024/05/17"))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        self.assertEqual(fresh(beetle).image_asset.image_date_taken, date(2024, 5, 17))

    def test_cells_are_read_as_text(self):
        taxon = make_taxon(valid_species_id="4521")
        Synonym.objects.create(taxon=taxon, name_id="1.05", described_scientific_name="Testus oldname")
        beetle, other = make_beetle(), make_beetle()

        batch = self.run_rows(
            download_row(beetle, alias_id="0123", depicts_valid_name_id="4521", collection_country="NA",
                         specimen_notes="None", depicts_described_name_id="1.05"),
            download_row(other),   # blank cells in the same columns
        )

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        beetle = fresh(beetle)
        self.assertEqual(
            (beetle.alias_id, beetle.depicts_valid_name_id, beetle.collection_country, beetle.specimen_notes,
             beetle.depicts_described_name_id),
            ("0123", "4521", "NA", "None", "1.05"),
        )

    def test_rows_of_one_image_do_not_undo_each_other(self):
        image = make_image(photographer="A. Old", image_notes="old")
        boxed = make_beetle(image=image, bbox="unvalidated")

        batch = self.run_rows(
            download_row(boxed, photographer="B. New", bbox_is_validated="true", image_notes=""),
            {"record_id": "NEW", "image_id": str(image.id), "depicts_specimen": "second", "image_notes": "new"},
        )

        self.assertEqual(batch.status, UpdateBatch.Status.APPLIED, batch.error_message)
        image.refresh_from_db()
        self.assertEqual((image.photographer, image.image_notes), ("B. New", "new"))
        self.assertTrue(image.is_validated, "the validation the first row made is kept")

    def test_two_values_for_one_image_field_are_refused(self):
        image = make_image(photographer="A. Old")
        a, b = make_beetle(image=image), make_beetle(image=image)

        batch = self.run_rows(download_row(a, photographer="X"), download_row(b, photographer="Y"))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn(f"Rows 2 and 3 give different photographer for the same image ({image.id})",
                      batch.error_message)
        self.assertEqual(fresh(a).image_asset.photographer, "A. Old")

    def test_one_record_on_two_rows_is_refused(self):
        beetle = make_beetle(collection_country="USA")

        batch = self.run_rows(download_row(beetle, collection_country="Peru"),
                              download_row(beetle, collection_country="Chile"))

        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn(f"Rows 2 and 3 are the same record (record_id {beetle.id})", batch.error_message)

    def test_a_new_box_next_to_a_box_removed_in_the_same_batch_is_refused(self):
        boxed = make_beetle(bbox="unvalidated")

        batch = self.run_rows(
            download_row(boxed, **{c: "CLEAR" for c in BOX}),
            {"record_id": "NEW", "image_id": str(boxed.image_asset_id), **BOX},
        )

        self.assertEqual(batch.status, UpdateBatch.Status.APPLY_FAILED)
        self.assertIn(f"record_id {boxed.id}", batch.error_message)
        self.assertEqual(fresh(boxed).bbox_x, 0.1)
