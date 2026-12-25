""""Most useful first" on Multi-validate and Annotate: the order, the filter "Why review it" and the reason on each image."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app import areas, bulk_validate, review_order
from beetlesgallery.beetles_app.models import AreaGrant, ImageAsset
from beetlesgallery.beetles_app.test_review_order import SiteCase, fact

FEED = "/api/v1/beetles/images-with-annotations/"


class ReviewCase(SiteCase):
    """Three images that Multi-validate can take (unus has a validated photo, duo is a pest, Betus is a gap), one that has no name."""

    def setUp(self):
        super().setUp()
        fact("T2", "regulated_in")
        self.gap, self.pest, self.common = (self.beetle(taxon, aspect="dorsal").image_asset for taxon in (self.betus, self.duo, self.unus))
        self.nameless = self.beetle(aspect="dorsal").image_asset
        self.checker = get_user_model().objects.create_user("checker", password="pw")
        AreaGrant.objects.bulk_create([AreaGrant(user=self.checker, area=area) for area in (areas.BULK_VALIDATE, areas.BOXES)])
        self.client.force_login(self.checker)
        review_order.refresh()


class MultiValidateTests(ReviewCase):
    def page(self, **params):
        return self.client.get(reverse("bulk_validate"), {**params, "partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def listed(self, **params):
        return [image.pk for image in self.page(**params).context["page"].object_list]

    def test_the_order(self):
        self.assertEqual(self.listed(sort="most_useful"), [self.gap.pk, self.pest.pk, self.common.pk])

    def test_newest_stays_the_first_choice(self):
        self.assertEqual(bulk_validate.DEFAULT_SORT, "newest")
        self.assertEqual(self.listed(), [self.common.pk, self.pest.pk, self.gap.pk])

    def test_an_image_that_came_after_the_last_night_is_at_the_end(self):
        late = self.beetle(self.betus, aspect="dorsal").image_asset
        self.assertEqual(self.listed(sort="most_useful"), [self.gap.pk, self.pest.pk, self.common.pk, late.pk])

    def test_a_validated_image_leaves_the_list_and_the_rest_keeps_its_order(self):
        self.gap.validate(self.superuser)
        self.assertEqual(self.listed(sort="most_useful"), [self.pest.pk, self.common.pk])

    def test_the_filter(self):
        self.assertEqual(self.listed(why="pest"), [self.pest.pk])
        self.assertEqual(self.listed(why="genus"), [self.gap.pk])
        self.assertEqual(self.listed(why="none", sort="most_useful"), [self.gap.pk, self.pest.pk])
        self.assertEqual(self.listed(why="few"), [self.common.pk])
        self.assertEqual(self.listed(why="border"), [])
        self.assertEqual(len(self.listed(why="nonsense")), 3)

    def test_the_filter_is_counted_shown_and_can_be_taken_off(self):
        html = self.page(why="pest").content.decode()
        self.assertIn("Why review it: Pest", html)
        whole = self.client.get(reverse("bulk_validate"), {"why": "pest", "ssr": "1"})
        self.assertEqual(whole.context["active_filter_count"], 1)
        self.assertContains(whole, '<option value="pest" selected>Pest</option>', html=True)
        self.assertEqual(whole.context["page"].paginator.count, 1)
        self.assertEqual(self.client.get(reverse("bulk_validate"), {"ssr": "1"}).context["page"].paginator.count, 3)

    def test_each_card_says_why(self):
        html = self.page(sort="most_useful").content.decode()
        for text in ("No validated photo of this genus yet", "Pest: no validated photo yet", "1 validated specimen so far"):
            self.assertEqual(html.count(text), 1)
        self.assertEqual(html.count('data-testid="bulk-why"'), 3)

    def test_the_order_is_one_of_the_choices(self):
        self.assertContains(self.client.get(reverse("bulk_validate")), '<option value="most_useful">Most useful first</option>', html=True)


class AnnotateTests(ReviewCase):
    def feed(self, **params):
        response = self.client.get(FEED, params)
        self.assertEqual(response.status_code, 200)
        return [(row["image_asset_id"], row["why"]) for row in response.json()["results"]]

    def test_the_order_with_the_reasons_and_images_without_a_place_last(self):
        got = self.feed(ordering="most_useful")
        self.assertEqual(got[:3], [(str(self.gap.pk), "No validated photo of this genus yet"), (str(self.pest.pk), "Pest: no validated photo yet"),
                                   (str(self.common.pk), "1 validated specimen so far")])
        self.assertEqual({pk for pk, _ in got[3:]}, {str(self.nameless.pk), str(self.checked.image_asset_id)})
        self.assertEqual({why for _, why in got[3:]}, {""})

    def test_a_validated_image_leaves_the_order_and_the_filter(self):
        self.gap.validate(self.superuser)
        got = self.feed(ordering="most_useful")
        self.assertEqual([pk for pk, _ in got[:2]], [str(self.pest.pk), str(self.common.pk)])
        self.assertIn((str(self.gap.pk), ""), got[2:])
        self.assertEqual(self.feed(why="genus"), [])

    def test_the_other_orders_are_as_before_and_give_no_reasons(self):
        got = self.feed()
        self.assertEqual(got[0], (str(self.nameless.pk), ""))
        self.assertEqual({why for _, why in got}, {""})

    def test_the_filter(self):
        self.assertEqual(self.feed(why="pest"), [(str(self.pest.pk), "Pest: no validated photo yet")])
        self.assertEqual(len(self.feed(why="nonsense")), ImageAsset.objects.count())
        self.assertEqual(self.client.get(FEED, {"why": "pest"}).json()["count"], 1)

    def test_someone_who_may_only_see_their_own_images_sees_no_others_in_this_order(self):
        mine = get_user_model().objects.create_user("mine", password="pw")
        ImageAsset.objects.filter(pk=self.pest.pk).update(added_by=mine)
        self.client.force_login(mine)
        self.assertEqual([pk for pk, _ in self.feed(ordering="most_useful")], [str(self.pest.pk)])
        self.assertEqual(self.feed(why="genus"), [])

    def test_the_page_has_the_order_and_the_filter(self):
        page = self.client.get(reverse("tool_annotate"))
        self.assertContains(page, '<option value="most_useful">Most useful first</option>', html=True)
        self.assertContains(page, '<option value="newest" selected>Newest added</option>', html=True)
        for key, label in review_order.WHY_CHOICES:
            self.assertContains(page, f'<option value="{key}">{label}</option>', html=True)

    def test_the_filter_is_sent_cleared_and_read_from_a_link(self):
        js = self.client.get(reverse("tool_annotate")).content.decode()
        self.assertIn("params.append('why', whyFilter.value)", js)
        clear = js[js.index("function clearAllAnnotateFilters()"):js.index("function setAdvancedFilter(")]
        self.assertIn("'why-filter'", clear)
        start = js[js.index("document.addEventListener('DOMContentLoaded', async"):]
        self.assertLess(start.index("filtersFromAddress();"), start.index("await loadAnnotatedImages();"))
        self.assertIn("['ordering', 'image-sort'], ['why', 'why-filter']", js)
