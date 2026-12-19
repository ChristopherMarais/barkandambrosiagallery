"""
Behaviour tests for linking pages together (issue #185):
  - taxonomy terms on the gallery cards and the specimen detail page link to
    that taxon's node in the Taxonomy Browser
  - the specimen detail page offers a "Generate AI recommendation" link for any
    specimen with an image that does not yet have an AI classification (identified or not),
    and hides it once an AI classification is saved
  - the specimen detail page's toolbar links staff to the Annotation Tool,
    focused on that image
"""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

TAXONOMY_URL = reverse("taxonomy_browser")


class GalleryTaxonomyLinkTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.taxon = make_taxon(
            "T-IPS", scientific_name="Ips typographus",
            subfamily="Scolytinae", tribe="Ipini", genus="Ips", species="typographus",
        )
        cls.beetle = make_beetle(taxon=cls.taxon)
        cls.unidentified = make_beetle()

    def gallery_html(self):
        return self.client.get("/beetles/", HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode()

    def test_taxonomy_terms_link_to_that_species_in_the_taxonomy_browser(self):
        html = self.gallery_html()
        self.assertIn(f'{TAXONOMY_URL}?species=T-IPS', html)
        # higher ranks open the tree only as deep as themselves (#419)
        self.assertIn(f'{TAXONOMY_URL}?subfamily=Scolytinae"', html)
        self.assertIn(f'{TAXONOMY_URL}?subfamily=Scolytinae&amp;tribe=Ipini&amp;genus=Ips"', html)

    def test_unidentified_specimens_get_no_taxonomy_link(self):
        # nothing in the fixture links to a blank species id
        self.assertNotIn(f'{TAXONOMY_URL}?species=', self.gallery_html().replace(f'{TAXONOMY_URL}?species=T-IPS', ''))


class DetailTaxonomyLinkTests(PageBehaviourCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.taxon = make_taxon("T-XYL", scientific_name="Xyleborus affinis", genus="Xyleborus", species="affinis")

    def detail_html(self, beetle):
        self.client.force_login(self.user)
        response = self.client.get(reverse("beetle_detail", args=[beetle.id]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_identified_specimen_taxonomy_fields_link_to_its_species(self):
        beetle = make_beetle(taxon=self.taxon)
        html = self.detail_html(beetle)
        self.assertIn(f'{TAXONOMY_URL}?species=T-XYL', html)
        self.assertIn("Xyleborus affinis", html)  # scientific name still shown, just as a link now

    def test_unidentified_specimen_has_no_taxonomy_link(self):
        beetle = make_beetle()
        html = self.detail_html(beetle)
        self.assertNotIn(f'{TAXONOMY_URL}?species=', html)


class DetailClassifyLinkTests(PageBehaviourCase):
    """Any specimen with an image and no AI classification yet can be sent to IBBI-AI to generate and save one."""

    def detail_html(self, beetle, user=None):
        self.client.force_login(user or self.user)
        return self.client.get(reverse("beetle_detail", args=[beetle.id])).content.decode()

    def test_unidentified_specimen_without_ai_prediction_shows_a_classify_link(self):
        image = make_image(image_file=SimpleUploadedFile("specimen.jpg", b"fake image bytes"))
        beetle = make_beetle(image=image)
        html = self.detail_html(beetle)
        self.assertIn("Generate AI recommendation", html)
        self.assertIn(f'{reverse("tool_classify")}?asset={image.id}', html)

    def test_identified_specimen_without_ai_prediction_shows_classify_link_and_saves_prediction(self):
        import io
        from unittest import mock

        from PIL import Image

        from beetlesgallery.beetles_app.models import ModelPrediction
        from beetlesgallery.beetles_app.test_classify_assist import DETECTION, fake_response

        taxon = make_taxon(
            "2210",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            scientific_name="Xyleborus affinis",
        )
        buf = io.BytesIO()
        Image.new("RGB", (1000, 500), (180, 160, 140)).save(buf, "JPEG")
        image = make_image(
            image_file=SimpleUploadedFile("specimen.jpg", buf.getvalue(), content_type="image/jpeg"),
            image_width=1000,
            image_height=500,
            is_validated=True,
        )
        beetle = make_beetle(
            image=image,
            taxon=taxon,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.2,
            bbox_height=0.4,
            bbox_is_validated=True,
        )

        # Before AI classification: identified & validated specimen still shows Generate AI recommendation
        before_html = self.detail_html(beetle)
        self.assertIn("Generate AI recommendation", before_html)
        self.assertIn(f'{reverse("tool_classify")}?asset={image.id}', before_html)
        self.assertNotIn('data-testid="ai-suggestion"', before_html)

        # Submitting via IBBI-AI saves the ModelPrediction without touching the human label or validation
        with mock.patch("requests.post", return_value=fake_response([DETECTION])):
            res = self.client.post(
                reverse("tool_classify"),
                {"asset": str(image.id), "architecture": "ibbi_dinov3"},
            )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["saved"], "attached")
        self.assertEqual(res.json()["attached"], 1)
        self.assertTrue(ModelPrediction.objects.filter(roi=beetle, valid_species_id="2210").exists())
        beetle.refresh_from_db()
        self.assertEqual(beetle.depicts_valid_name_id, "2210")
        self.assertTrue(beetle.bbox_is_validated)

        # After AI classification is saved: detail shows the AI suggestion and hides the Generate button
        after_html = self.detail_html(beetle)
        self.assertIn('data-testid="ai-suggestion"', after_html)
        self.assertNotIn("Generate AI recommendation", after_html)

    def test_specimen_that_already_has_ai_prediction_hides_classify_link(self):
        from beetlesgallery.beetles_app.models import ModelPrediction

        taxon = make_taxon("T-PLA", scientific_name="Platypus cylindrus")
        image = make_image(image_file=SimpleUploadedFile("specimen.jpg", b"fake image bytes"))
        beetle = make_beetle(image=image, taxon=taxon)
        ModelPrediction.objects.create(roi=beetle, valid_species_id="T-PLA", taxon=taxon, confidence=0.88, model_name="ibbi-test")
        html = self.detail_html(beetle)
        self.assertIn('data-testid="ai-suggestion"', html)
        self.assertNotIn("Generate AI recommendation", html)

    def test_specimen_with_no_image_file_has_no_classify_link(self):
        # make_image() defaults to no actual image_file, matching "No image found." on the page.
        beetle = make_beetle(image=make_image())
        self.assertNotIn("Generate AI recommendation", self.detail_html(beetle))

    def test_specimen_with_no_image_at_all_does_not_crash_the_page(self):
        """detail.html built the "add specimen" URL from beetle.image_asset.id with no guard, so a beetle without
        an image made the page 500 (NoReverseMatch). The control is now left out instead (#350)."""
        from beetlesgallery.beetles_app.models import Beetles
        beetle = Beetles.objects.create()  # no image_asset at all
        self.assertNotIn("Generate AI recommendation", self.detail_html(beetle))


class DetailAnnotateLinkTests(PageBehaviourCase):
    """The pen on the detail page opens the full Annotation Tool focused on
    this specimen's image; only staff see it (more in test_details_photo_controls)."""

    def test_staff_sees_a_link_into_the_annotation_tool_for_this_image(self):
        beetle = make_beetle()
        self.client.force_login(self.staff)

        html = self.client.get(reverse("beetle_detail", args=[beetle.id])).content.decode()

        self.assertIn(f'{reverse("tool_annotate")}?image={beetle.image_asset_id}', html)

    def test_non_staff_does_not_see_the_annotation_link(self):
        beetle = make_beetle()
        self.client.force_login(self.user)

        html = self.client.get(reverse("beetle_detail", args=[beetle.id])).content.decode()

        self.assertNotIn("Open in the annotation page", html)
