"""
Metadata updates: a blank cell leaves the stored value as it is; CLEAR (any case, spaces allowed) empties the field.
NEW rows still treat a blank as "not set".
"""
from beetlesgallery.beetles_app.models import Beetles, UpdateBatch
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
