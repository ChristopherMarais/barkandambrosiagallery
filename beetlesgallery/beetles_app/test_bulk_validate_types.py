"""Bulk validation: find a contributor's type-specimen photos (type status and photographer filters)."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.models import AreaGrant, Beetles
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon


class BulkValidateTypeFilterTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        checker = get_user_model().objects.create_user("checker", password="pw")
        AreaGrant.objects.create(user=checker, area=areas.BULK_VALIDATE)
        self.client.force_login(checker)
        taxon = make_taxon(scientific_name="Xyleborus affinis")
        other_taxon = make_taxon(valid_species_id="BVT-2", scientific_name="Ips typographus")
        self.holotype = make_image(photographer="Tom Example", image_institution="Museum A")
        make_beetle(image=self.holotype, bbox="unvalidated", taxon=taxon, aspect="dorsal", specimen_type_status="Holotype")
        self.blank_status = make_image(photographer="Tom Example")
        make_beetle(image=self.blank_status, bbox="unvalidated", taxon=other_taxon, aspect="dorsal", specimen_type_status="")
        self.no_status = make_image(photographer="Tom Example")
        make_beetle(image=self.no_status, bbox="unvalidated", taxon=other_taxon, aspect="lateral")
        self.other = make_image(photographer="Someone Else")
        make_beetle(image=self.other, bbox="unvalidated", taxon=other_taxon, aspect="dorsal", specimen_type_status="Paratype")

    def listed(self, **params):
        page = self.client.get(reverse("bulk_validate"), {**params, "partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        return {str(i.pk) for i in page.context["page"].object_list}

    def test_type_specimens_only(self):
        self.assertEqual(len(self.listed()), 4)
        self.assertEqual(self.listed(types="1"), {str(self.holotype.pk), str(self.other.pk)})

    def test_photographer_contains(self):
        toms = {str(self.holotype.pk), str(self.blank_status.pk), str(self.no_status.pk)}
        self.assertEqual(self.listed(photographer="tom"), toms)
        self.assertEqual(self.listed(photographer="tom", types="1"), {str(self.holotype.pk)})
        self.assertEqual(self.listed(photographer="tom", types="1", q="affinis"), {str(self.holotype.pk)})

    def test_rows_show_type_status_and_photographer(self):
        page = self.client.get(reverse("bulk_validate"), {"types": "1", "photographer": "tom", "ssr": "1"}).content.decode()
        self.assertIn("Holotype", page)
        self.assertIn("Institution", page)
        self.assertIn("Museum A", page)
        self.assertIn("Photographer", page)
        self.assertIn("Tom Example", page)
        self.assertIn('value="tom"', page)

    def test_validating_with_filters_returns_to_them(self):
        url = reverse("bulk_validate") + "?types=1&photographer=tom"
        response = self.client.post(reverse("bulk_validate"), {"image": [self.holotype.pk], "next": url})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.assertTrue(Beetles.objects.get(image_asset=self.holotype).bbox_is_validated)
        self.assertEqual(self.listed(types="1", photographer="tom"), set())
