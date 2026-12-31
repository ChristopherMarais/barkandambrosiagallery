"""The list of images on the Annotate page reads and counts only the beetles of the images it shows (images_with_annotations)."""
import re

from django.db import connection
from django.test.utils import CaptureQueriesContext

from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle

URL = "/api/v1/beetles/images-with-annotations/"


class AnnotateListTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)
        self.images = [make_beetle(bbox="unvalidated").image_asset for _ in range(3)]
        make_beetle(image=self.images[1], bbox="validated")

    def page(self, number, sort="oldest"):
        response = self.client.get(f"{URL}?ordering={sort}&page_size=1&page={number}")
        self.assertEqual(response.status_code, 200)
        return [(row["image_asset_id"], row["annotation_count"], row["has_unvalidated_boxes"]) for row in response.json()["results"]]

    def test_every_page_has_its_own_image_with_its_own_numbers(self):
        for sort in ("oldest", "game_confidence"):
            shown = [row for number in (1, 2, 3) for row in self.page(number, sort)]
            self.assertCountEqual(shown, [(str(self.images[0].pk), 1, True), (str(self.images[1].pk), 2, True), (str(self.images[2].pk), 1, True)])

    def test_only_the_beetles_of_these_images_are_counted(self):
        for sort in ("oldest", "game_confidence"):
            with CaptureQueriesContext(connection) as asked:
                [(here, *_)] = self.page(2, sort)
            [counting] = [query["sql"] for query in asked if "roi_count" in query["sql"]]
            self.assertEqual([str(image.pk) in counting for image in self.images], [str(image.pk) == here for image in self.images])

    def test_the_boxes_of_each_image_are_not_looked_up_one_by_one(self):
        """An EXISTS inside a count makes Postgres do that; as a condition it matches both tables in one go."""
        with CaptureQueriesContext(connection) as asked:
            self.page(1)
        self.assertFalse([query["sql"] for query in asked if re.search(r"FILTER \(WHERE (NOT )?\(?EXISTS", query["sql"])])
