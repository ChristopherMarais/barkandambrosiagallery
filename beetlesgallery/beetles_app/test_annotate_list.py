"""
Annotate's list: the numbers of the boxes follow "Why review it" and "Game label proposals", and a filter or a sort that is
chosen while the list is still loading is not lost. All names are made up.
"""
import json
import shutil
import subprocess
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app import review_order
from beetlesgallery.beetles_app.game_label_check import LABEL_CHECK_USER
from beetlesgallery.beetles_app.models import GameReport, LabelReview
from beetlesgallery.beetles_app.test_review_order_pages import FEED, ReviewCase


class BoxCountTests(ReviewCase):
    """Five boxed images: one validated, and four that wait with 1 to 3 unvalidated boxes, one of them with a validated one too."""

    def setUp(self):
        super().setUp()
        self.beetle(self.duo, image=self.pest, aspect="lateral")
        self.beetle(self.duo, "validated", image=self.pest, aspect="ventral")
        self.beetle(image=self.nameless)
        self.beetle(image=self.nameless)
        review_order.refresh()

    def boxes(self, **params):
        response = self.client.get(FEED, params)
        self.assertEqual(response.status_code, 200)
        stats = response.json()["stats"]
        return stats["rois_validated"], stats["rois_unvalidated"]

    def test_without_the_two_filters_every_box_is_counted(self):
        self.assertEqual(self.boxes(), (2, 7))
        self.assertEqual(self.boxes(why="nonsense", game="nonsense"), (2, 7))

    def test_why_review_it(self):
        self.assertEqual(self.boxes(why="pest"), (1, 2))
        self.assertEqual(self.boxes(why="genus"), (0, 1))
        self.assertEqual(self.boxes(why="few"), (1, 3))    # duo has a validated box now: its image too
        self.assertEqual(self.boxes(why="border"), (0, 0))

    def test_why_together_with_another_filter(self):
        self.assertEqual(self.boxes(why="none", genus="Betus"), (0, 1))

    def test_photos_that_were_reported_or_disputed(self):
        checker = get_user_model().objects.create_user(LABEL_CHECK_USER, password="pw")
        for reporter, image in ((self.checker, self.nameless), (checker, self.common)):
            GameReport.objects.create(roi=image.specimens.first(), reporter=reporter, reason=GameReport.Reason.WRONG_LABEL)
        self.assertEqual(self.boxes(game="reported"), (0, 3))
        self.assertEqual(self.boxes(game="disputed"), (0, 1))

    def test_labels_the_game_wrote(self):
        LabelReview.objects.create(roi=self.pest.specimens.first(), decision=LabelReview.Decision.ACCEPTED)
        self.assertEqual(self.boxes(game="applied"), (1, 2))

    def test_game_proposals(self):
        queue = {str(self.pest.pk): {"key": (1,), "trusted_rank": "species", "agreed_rank": "species", "rank": "species", "value": "Alphus duo",
                                     "support": 1.0, "players": 2},
                 str(self.gap.pk): {"key": (0,), "trusted_rank": "", "agreed_rank": "genus", "rank": "genus", "value": "Betus",
                                    "support": 1.0, "players": 1}}
        with mock.patch("beetlesgallery.beetles_app.game_queue.by_image", return_value=queue):
            self.assertEqual(self.boxes(game="any"), (1, 3))
            self.assertEqual(self.boxes(game="expert"), (1, 2))


# The page's own functions with a server that answers when the test says so
PROBE = r"""
const shown = {};
const element = id => shown[id] ??= {
  textContent: '', innerHTML: '', hidden: false,
  classList: { add() { shown[id].hidden = true; }, remove() { shown[id].hidden = false; } },
};
const document = { getElementById: element };
const state = { images: [], pagination: { page: 1, next: null, loading: false } };
const csrftoken = '', IMAGES_PER_PAGE = 2;
let chosen = 'all';
const getFilterQueryString = () => '&why=' + chosen;
const digitGroupsText = String;
let rows = [];
const renderImageList = (images, append) => { rows = [...(append ? rows : []), ...images.map(i => i.image_asset_id)]; };
const asked = [];
const fetch = url => new Promise(resolve => asked.push({ url, resolve }));
const tick = () => new Promise(resolve => setImmediate(resolve));
async function answer(n, ids, next, total) {
  const stats = total === undefined ? null
    : { images_validated: total, images_unvalidated: 0, images_no_bbox: 0, rois_validated: 0, rois_unvalidated: 0 };
  asked[n].resolve({ json: async () => ({ results: ids.map(id => ({ image_asset_id: id })), next, stats }) });
  await tick();
}
const now = () => ({ rows: [...rows], images: state.images.map(i => i.image_asset_id), total: element('stat-img-val').textContent,
  loading: !element('browser-loading').hidden, more: !element('scroll-loading').hidden, busy: state.pagination.loading });
"""

SCENARIO = r"""
(async () => {
  const out = {};
  resetAndLoadImages();                       // the whole list...
  chosen = 'pest'; resetAndLoadImages();      // ...and a filter before it is there
  out.asked = asked.map(a => a.url.split('&why=')[1]);
  await answer(1, ['p1', 'p2'], 'more', 7);
  await answer(0, ['a1', 'a2'], 'more', 99);  // the older answer comes last
  out.after_filter = now();

  loadNextPage();                             // further down the list...
  loadNextPage();
  out.one_page_at_a_time = asked.length;
  chosen = 'genus'; resetAndLoadImages();     // ...and another filter before the next page is there
  out.while_loading = now();
  await answer(2, ['p3', 'p4'], 'more');      // that page belongs to the old list
  out.old_page = now();
  await answer(3, ['g1'], null, 1);
  out.end = now();
  process.stdout.write(JSON.stringify(out));
})();
"""


class LatestListWinsTests(ReviewCase):
    def test_a_filter_chosen_while_the_list_loads_is_not_lost(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this environment")
        page = self.client.get(reverse("tool_annotate")).content.decode()
        script = page[page.index("let listRequest"):page.index("// Sorting and the game-proposal filter apply straight away.")]
        res = subprocess.run([node, "-e", PROBE + script + SCENARIO], check=True, capture_output=True, text=True, timeout=60)
        out = json.loads(res.stdout)
        self.assertEqual(out["asked"], ["all", "pest"])
        self.assertEqual(out["after_filter"], {"rows": ["p1", "p2"], "images": ["p1", "p2"], "total": "7",
                                               "loading": False, "more": False, "busy": False})
        self.assertEqual(out["one_page_at_a_time"], 3)
        self.assertEqual((out["while_loading"]["loading"], out["while_loading"]["more"]), (True, False))
        self.assertEqual((out["old_page"]["images"], out["old_page"]["loading"], out["old_page"]["busy"]), ([], True, True))
        self.assertEqual(out["end"], {"rows": ["g1"], "images": ["g1"], "total": "1",
                                      "loading": False, "more": False, "busy": False})


class RenamedRowTests(ReviewCase):
    def test_a_row_stops_saying_why_when_a_beetle_got_another_name(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this environment")
        page = self.client.get(reverse("tool_annotate")).content.decode()
        script = page[page.index("function dropWhyIfRenamed()"):page.index("function patchImageListRow(img)")]
        probe = r"""
        let hidden = 0;
        const why = { classList: { add() { hidden++; } } };
        const document = { querySelector: selector => selector.includes('"one"') ? why : null };
        const CSS = { escape: String };
        const image = { image_asset_id: 'one' };
        const state = { selectedImageId: 'two', currentImageDetails: { id: 'one' },       // the next image is loading already
                        images: [{ image_asset_id: 'two' }, image], bboxes: [{ id: 'b', depicts_valid_name_id: 'T1' }],
                        namesAsOpened: new Map([['b', 'T1']]) };
        """ + script + r"""
        dropWhyIfRenamed();
        const out = [[hidden, !!image.renamed]];
        state.bboxes = [{ id: 'b', depicts_valid_name_id: 'T2' }, { id: 'drawn now', depicts_valid_name_id: null }];
        dropWhyIfRenamed();
        out.push([hidden, image.renamed, image.changed]);
        process.stdout.write(JSON.stringify(out));
        """
        res = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(res.stdout), [[0, False], [1, True, True]])
        # opened: what each beetle was called then. Every way to a new name draws the boxes again or redraws the row.
        self.assertIn("state.namesAsOpened = new Map(state.bboxes.map(", page)
        redraw = page[page.index("function renderRoiAccordions()"):]
        self.assertIn("dropWhyIfRenamed();", redraw[:redraw.index("container.innerHTML = '';")])
