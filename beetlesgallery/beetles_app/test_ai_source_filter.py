"""Tests for the 'Added via AI identification' (from_ai) filter across Annotate, Annotate API, and Image Browser."""
from django.core.cache import cache
from django.urls import reverse

from beetlesgallery.beetles_app.classify_assist import AI_PAGE_INSTITUTION
from beetlesgallery.beetles_app.models import Beetles
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image
from beetlesgallery.beetles_app.utils import filter_beetles_queryset


class AISourceFilterTests(PageBehaviourCase):
    """Filter images uploaded via the AI Identification page in Annotate, Annotate API, and Image Browser."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # Images added via AI identification
        cls.img_ai_default = make_image(
            full_path_at_import="classifier/abcdef0123456789/beetle.jpg",
            image_institution=AI_PAGE_INSTITUTION,
        )
        cls.b_ai_default = make_beetle(image=cls.img_ai_default, bbox="unvalidated")

        # AI-uploaded image whose institution was later edited by a curator
        cls.img_ai_reassigned = make_image(
            full_path_at_import="classifier/9876543210fedcba/beetle_edited.jpg",
            image_institution="UF",
        )
        cls.b_ai_reassigned = make_beetle(image=cls.img_ai_reassigned, bbox="validated")

        # Image matched by AI_PAGE_INSTITUTION alone (e.g. legacy import path)
        cls.img_ai_inst_only = make_image(
            full_path_at_import="imports/legacy_ai_photo.jpg",
            image_institution=AI_PAGE_INSTITUTION,
        )
        cls.b_ai_inst_only = make_beetle(image=cls.img_ai_inst_only, bbox="unvalidated")

        # Non-AI images (regular institution, NULL institution, blank institution, misleading path)
        cls.img_regular_uf = make_image(
            full_path_at_import="uploads/uf_specimen.jpg",
            image_institution="UF",
        )
        cls.b_regular_uf = make_beetle(image=cls.img_regular_uf, bbox="validated")

        cls.img_regular_null = make_image(
            full_path_at_import="uploads/no_institution.jpg",
            image_institution=None,
        )
        cls.b_regular_null = make_beetle(image=cls.img_regular_null)

        cls.img_regular_blank = make_image(
            full_path_at_import="uploads/blank_institution.jpg",
            image_institution="",
        )
        cls.b_regular_blank = make_beetle(image=cls.img_regular_blank)

        cls.img_regular_similar_path = make_image(
            full_path_at_import="archive/classifier/not_prefix.jpg",
            image_institution="BYU",
        )
        cls.b_regular_similar_path = make_beetle(image=cls.img_regular_similar_path, bbox="validated")

        cls.ai_ids = {
            cls.img_ai_default.id,
            cls.img_ai_reassigned.id,
            cls.img_ai_inst_only.id,
        }
        cls.non_ai_ids = {
            cls.img_regular_uf.id,
            cls.img_regular_null.id,
            cls.img_regular_blank.id,
            cls.img_regular_similar_path.id,
        }
        cls.all_ids = cls.ai_ids | cls.non_ai_ids

    def _gallery_image_ids(self, query=""):
        response = self.client.get(f"/beetles/?{query}", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        return {b.image_asset_id for b in response.context["beetles"]}

    def _annotate_api_image_ids(self, query=""):
        url = "/api/v1/beetles/images-with-annotations/"
        if query:
            url = f"{url}?{query}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        return {item["image_asset_id"] for item in data["results"]}

    def test_tool_annotate_renders_from_ai_filter(self):
        cache.clear()
        self.client.force_login(self.staff)
        response = self.client.get(reverse("tool_annotate"))
        self.assertEqual(response.status_code, 200)

        groups = dict(response.context["filter_groups"])
        self.assertIn("Image Details", groups)
        params = [f["param"] for f in groups["Image Details"]]
        self.assertIn("from_ai", params)
        self.assertEqual(params.index("from_ai"), params.index("institution") + 1)

        from_ai_cfg = next(f for f in groups["Image Details"] if f["param"] == "from_ai")
        self.assertEqual(from_ai_cfg["label"], "Added via AI identification")
        self.assertEqual(from_ai_cfg["options"], ["Yes", "No"])

        html = response.content.decode()
        self.assertIn('data-param="from_ai"', html)
        self.assertIn('name="from_ai"', html)
        self.assertIn("Added via AI identification", html)
        self.assertIn('<option value="Yes"', html)
        self.assertIn('<option value="No"', html)

    def test_annotate_api_filters_by_from_ai(self):
        self.client.force_login(self.staff)
        ai_str_ids = {str(uid) for uid in self.ai_ids}
        non_ai_str_ids = {str(uid) for uid in self.non_ai_ids}
        all_str_ids = {str(uid) for uid in self.all_ids}

        self.assertEqual(self._annotate_api_image_ids(), all_str_ids)
        self.assertEqual(self._annotate_api_image_ids("from_ai=Yes"), ai_str_ids)
        self.assertEqual(self._annotate_api_image_ids("from_ai=No"), non_ai_str_ids)
        self.assertEqual(self._annotate_api_image_ids("from_ai=Yes&from_ai=No"), all_str_ids)

        # Combining from_ai=Yes with institution=UF finds the AI upload whose institution was updated
        self.assertEqual(
            self._annotate_api_image_ids("from_ai=Yes&institution=UF"),
            {str(self.img_ai_reassigned.id)},
        )

    def test_image_browser_renders_and_filters_by_from_ai(self):
        cache.clear()
        response = self.client.get("/beetles/")
        self.assertEqual(response.status_code, 200)

        filters_res = self.client.get(reverse("gallery_filters"))
        self.assertEqual(filters_res.status_code, 200)
        groups = {g["category"]: g["filters"] for g in filters_res.json()["filter_groups"]}
        self.assertIn("Image Details", groups)
        params = [f["param"] for f in groups["Image Details"]]
        self.assertIn("from_ai", params)
        self.assertEqual(params.index("from_ai"), params.index("institution") + 1)

        from_ai_cfg = next(f for f in groups["Image Details"] if f["param"] == "from_ai")
        self.assertEqual(from_ai_cfg["label"], "Added via AI identification")
        self.assertEqual(from_ai_cfg["options"], ["Yes", "No"])

        html = response.content.decode()
        self.assertIn('data-param="from_ai"', html)
        self.assertIn('name="from_ai"', html)
        self.assertIn("Added via AI identification", html)

        self.assertEqual(self._gallery_image_ids("from_ai=Yes"), self.ai_ids)
        self.assertEqual(self._gallery_image_ids("from_ai=No"), self.non_ai_ids)
        self.assertEqual(self._gallery_image_ids("from_ai=Yes&from_ai=No"), self.all_ids)

        # Selected state persists in both the shell and the lazy filter JSON endpoint
        yes_resp = self.client.get(reverse("gallery_filters"), {"from_ai": "Yes"})
        yes_groups = {g["category"]: g["filters"] for g in yes_resp.json()["filter_groups"]}
        yes_cfg = next(f for f in yes_groups["Image Details"] if f["param"] == "from_ai")
        self.assertEqual(yes_cfg["selected"], ["Yes"])

    def test_filter_beetles_queryset_direct(self):
        base = Beetles.objects.filter(is_deleted=False)
        yes_ids = set(filter_beetles_queryset(base, {"from_ai": ["Yes"]}).values_list("image_asset_id", flat=True))
        no_ids = set(filter_beetles_queryset(base, {"from_ai": ["No"]}).values_list("image_asset_id", flat=True))
        both_ids = set(filter_beetles_queryset(base, {"from_ai": ["Yes", "No"]}).values_list("image_asset_id", flat=True))
        invalid_ids = set(filter_beetles_queryset(base, {"from_ai": ["maybe"]}).values_list("image_asset_id", flat=True))

        self.assertEqual(yes_ids, self.ai_ids)
        self.assertEqual(no_ids, self.non_ai_ids)
        self.assertEqual(both_ids, self.all_ids)
        self.assertEqual(invalid_ids, self.all_ids)
