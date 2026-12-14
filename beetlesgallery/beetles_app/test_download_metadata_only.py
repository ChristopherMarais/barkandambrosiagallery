"""
Everyone who can download gets the format menu ("All selected data" or "Metadata only") on the image browser,
not only people who edit records: a contributor fixing his own metadata needs just the CSV.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle


class DownloadMenuTests(PageBehaviourCase):
    def page_for(self, *granted):
        user = get_user_model().objects.create_user("contributor", password="pw")
        AreaGrant.objects.bulk_create([AreaGrant(user=user, area=a) for a in granted])
        self.client.force_login(user)
        return self.client.get(reverse("beetles_image_browser")).content.decode()

    def test_download_only_account_gets_both_choices(self):
        make_beetle()
        page = self.page_for(areas.UPDATE)
        for form in ("download-selected-form", "download-all-form"):
            with self.subTest(form=form):
                self.assertIn(f'form="{form}" name="download_type" value="metadata_only"', page)
                self.assertIn(f'form="{form}" name="download_type" value="package"', page)
        self.assertIn("Metadata only", page)

    def test_signed_out_visitor_gets_no_menu(self):
        # Every signed-in account can download (#677); only signed-out visitors have no download menu.
        make_beetle()
        page = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertNotIn('value="metadata_only"', page)
