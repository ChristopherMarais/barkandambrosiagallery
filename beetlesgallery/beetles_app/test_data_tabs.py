"""
Splitting Data management across sections (S2, S3, S4):
- Images -> Data (/beetles/data/): Upload new images, Update metadata, What the columns mean, and redirect-back.
- Taxonomy -> Data (/taxonomy/data/): Bulk update facts, Species tables, Load data.
- Account -> My data (/my-uploads/): personal activity logs only (no duplicated upload/tool cards).
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeRelease
from beetlesgallery.beetles_app.test_page_uploads import GOOD_CSV, make_zip
from beetlesgallery.beetles_app.test_upload_form_messages import update_csv
from beetlesgallery.beetles_app.testing import PageBehaviourCase

User = get_user_model()


def person(name, *grants):
    user = User.objects.create_user(name, password="pw")
    AreaGrant.objects.bulk_create([AreaGrant(user=user, area=a) for a in grants])
    return user


class ImagesDataTabTests(PageBehaviourCase):
    def test_access_and_cards_by_grant(self):
        url = reverse("images_data")
        self.assertRedirectsToLogin(self.client.get(url))

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(person("uploader", areas.UPLOAD))
        page = self.client.get(url).content.decode()
        self.assertIn('data-testid="open-upload-new"', page)
        self.assertNotIn('data-testid="open-update-existing"', page)
        self.assertIn('data-testid="open-field-definitions"', page)
        self.assertIn(reverse("data_management"), page)

        self.client.force_login(person("updater", areas.UPDATE))
        page = self.client.get(url).content.decode()
        self.assertNotIn('data-testid="open-upload-new"', page)
        self.assertIn('data-testid="open-update-existing"', page)

    def test_upload_and_update_redirect_back_to_images_data_when_posted_from_there(self):
        self.client.force_login(self.staff)
        with mock.patch("beetlesgallery.beetles_app.views.process_upload_task"):
            res = self.client.post(reverse("upload"), {
                "next": reverse("images_data"),
                "csv_file": SimpleUploadedFile("metadata.csv", GOOD_CSV),
                "zip": SimpleUploadedFile("images.zip", make_zip(("img_1.jpg",))),
            })
        self.assertRedirects(res, reverse("images_data"), fetch_redirect_response=False)

        with mock.patch("beetlesgallery.beetles_app.views.process_update_task"):
            res = self.client.post(
                reverse("update_upload"),
                {"csv_file": SimpleUploadedFile("u.csv", update_csv())},
                HTTP_REFERER="http://testserver" + reverse("images_data"),
            )
        self.assertRedirects(res, reverse("images_data"), fetch_redirect_response=False)


class TaxonomyDataTabTests(PageBehaviourCase):
    def test_access_and_cards_by_grant(self):
        url = reverse("taxonomy_data")
        self.assertRedirectsToLogin(self.client.get(url))

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(person("bulker", areas.BULK_FACTS))
        page = self.client.get(url).content.decode()
        self.assertIn('data-testid="open-bulk-facts"', page)
        self.assertNotIn('data-testid="open-upload-bulk-facts"', page)
        self.assertNotIn('data-testid="species-tables-section"', page)

        KnowledgeRelease.objects.create(version="v1.0-test", facts=12, sources=3)
        self.client.force_login(person("loader", areas.LOAD_DATA))
        page = self.client.get(url).content.decode()
        self.assertIn('data-testid="open-upload-bulk-facts"', page)
        self.assertIn("v1.0-test", page)

        self.client.force_login(person("taxonomist", areas.SPECIES))
        page = self.client.get(url).content.decode()
        self.assertIn('data-testid="species-tables-section"', page)
        self.assertIn("Accepted species", page)


class AccountMyDataTests(PageBehaviourCase):
    def test_my_data_shows_personal_logs_without_duplicated_tool_cards(self):
        self.client.force_login(self.superuser)
        page = self.client.get(reverse("data_management")).content.decode()
        self.assertIn('<h1 class="page-title">My data</h1>', page)
        self.assertIn("My downloads", page)
        self.assertIn("My uploads", page)
        self.assertIn("My updates", page)
        self.assertNotIn("openModal('modal-upload-new')", page)
        self.assertNotIn("openModal('modal-update-existing')", page)
        self.assertNotIn("openModal('modal-predictions')", page)
        self.assertNotIn('data-testid="open-bulk-validate"', page)
        self.assertNotIn('data-testid="open-bulk-facts"', page)
        self.assertNotIn('data-testid="species-tables-section"', page)
        self.assertIn(reverse("images_data"), page)
        self.assertIn(reverse("taxonomy_data"), page)

