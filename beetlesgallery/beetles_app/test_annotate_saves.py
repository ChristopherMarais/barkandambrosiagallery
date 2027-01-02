"""Annotate, used quickly: what a person does stays with the image it was done on, and nothing is lost on the way.

The page moves on to the next image at once (S, or Space) while the server still works. These tests run the page's own functions
in Node with a small stand-in for the page and a server that answers only when it is told to.
"""
import json
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from beetlesgallery.beetles_app.models import Beetles, ImageAsset

PAGE = (Path(__file__).resolve().parents[1] / "templates" / "beetles" / "tool_annotate.html").read_text(encoding="utf-8")


def function(name):
    """The source of one top-level function of the page."""
    found = re.search(rf"^(?:async )?function {name}\(.*?^}}$", PAGE, re.S | re.M)
    assert found, f"{name} is not in the page any more"
    return found.group(0)


HELPERS = PAGE[PAGE.index("const shownImageId = "):PAGE.index("function isRoiScopedLocked(b)")]
FORMS = PAGE[PAGE.index("const formsAsDrawn = "):PAGE.index("function renderRoiAccordions()")] + re.search(r"^const boxPlace = .*$", PAGE, re.M).group(0)

STAND_IN = r"""
const csrftoken = '', CAN_EDIT_RECORDS = true, IS_SCOPED_ANNOTATOR = false, CAN_DELETE_IMAGE = true;
const handlers = {}, window = { addEventListener: (what, handler) => { handlers[what] = handler; } };
const state = { images: [], bboxes: [], selectedImageId: null, currentImageDetails: null, isLockedByOther: false, selectedBoxIndex: -1,
                pagination: {} };
// The two forms: fields by name, as on the page
const field = (value) => ({ value: value ?? '', checked: false });
const IMAGE_FIELDS = ['image_institution', 'photographer', 'image_date_taken', 'image_email', 'photo_usage_statement',
                      'image_has_multiple_individuals', 'resolution_in_ppmm', 'image_notes'];
const ROI_FIELDS = ['depicts_valid_name_id', 'depicts_described_name_id', 'depicts_name_verbatim', 'depicts_specimen', 'alias_id', 'aspect',
                    'specimen_sex', 'specimen_type_status', 'collection_country', 'collection_stateProvince', 'specimen_notes', 'update_notes',
                    'bbox_x', 'bbox_y', 'bbox_width', 'bbox_height', 'label_source', 'label_source_detail'];
const form = (names, record) => ({ dataset: { box: String(record.id) }, elements: Object.fromEntries(names.map(n => [n, field(n.startsWith('bbox_') ? Number(record[n]).toFixed(4) : record[n])])) });
const page = {};
const element = () => ({ innerHTML: '', textContent: '', disabled: false, dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {},
                         appendChild() {}, replaceChildren() {} });
const roiForms = () => Object.keys(page).filter(k => k.startsWith('form-roi-')).sort((a, b) => a.split('-')[2] - b.split('-')[2]);
const document = { getElementById: (id) => page[id] || (id.startsWith('form-roi-') ? null : (page[id] = element())), querySelector: () => null,
                   querySelectorAll: (what) => what === '#bbox-list-container form' ? roiForms().map(k => page[k]) : [], createElement: element, createTextNode: element };
const tick = () => document.getElementById('image_has_multiple_individuals');
function show(image, boxes) {   // what selectImage does when the details and boxes have arrived
  state.selectedImageId = image.id; state.currentImageDetails = image; state.bboxes = boxes;
  const f = page['form-image-details'] = form(IMAGE_FIELDS, image);
  f.elements.image_has_multiple_individuals = page['image_has_multiple_individuals'] = { checked: Boolean(image.image_has_multiple_individuals) };
  detailsAsShown = detailsInForm();
  roiForms().forEach(k => delete page[k]);
  formsAsDrawn.clear();
  boxes.forEach((b, i) => { page[`form-roi-${i}`] = form(ROI_FIELDS, b); formsAsDrawn.set(b.id, getRoiPayloadFromForm(i)); });
}
const box = (id, more) => ({ id, bbox_x: 0.1, bbox_y: 0.1, bbox_width: 0.2, bbox_height: 0.2, label_source: '', label_source_detail: '', bbox_is_validated: false, ...more });
const image = (id, more) => ({ id, image_institution: `Institution ${id}`, image_notes: `Notes ${id}`, image_has_multiple_individuals: null, ...more });
const row = (id, boxes) => ({ image_asset_id: id, annotation_count: boxes, is_validated: false, has_unvalidated_boxes: boxes > 0 });
// The server: answers when the test says so
const sent = [], waiting = [], said = [], opened = [];
const fetch = (url, options) => new Promise(resolve => {
  const body = options && options.body ? JSON.parse(options.body) : null;
  sent.push({ url, method: (options || {}).method || 'GET', body });
  waiting.push(Object.assign((status = 200, answer = null) => resolve({
    ok: status < 400, status, json: async () => answer || (Array.isArray(body) ? body.map(b => box(b.id, b)) : { ...state.currentImageDetails, ...body }) }), { url }));
});
const rest = () => new Promise(done => setImmediate(done));
const answer = async (...a) => { await rest(); const next = waiting.shift(); if (!next) throw new Error('the server was not asked'); next(...a); await rest(); await rest(); };
const alert = (text) => said.push(text), confirm = () => true;
const setTimeout = () => 0, console = { error() {} };
const digitGroupsText = String, selectImage = (i) => { opened.push(i.image_asset_id); state.selectedImageId = i.image_asset_id; };
const nothing = () => {};
const syncFeaturedSpeciesState = nothing, renderImageFeaturedCard = nothing, drawCanvas = nothing, patchImageListRow = nothing,
      updateMainStatusIndicator = nothing, loadNextPage = nothing, refreshAllRoiFeaturedSlots = nothing;
"""
NO_FORMS = "const renderRoiAccordions = nothing;"

# The page draws its forms as HTML: what stands in the fields is read from that again
REAL_FORMS = r"""
const plain = (t) => t.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
page['bbox-list-container'] = {
  set innerHTML(nothing) { roiForms().forEach(k => delete page[k]); },
  insertAdjacentHTML(where, html) {
    const elements = {}, n = /id="form-roi-(\d+)"/.exec(html)[1];
    for (const [, attrs] of html.matchAll(/<input([^>]*)>/g)) {
      const name = /\bname="([^"]*)"/.exec(attrs), id = /\bid="([^"]*)"/.exec(attrs), made = { value: plain(/\bvalue="([^"]*)"/.exec(attrs)?.[1] || ''), dataset: {} };
      made.dataset.currentDisplay = plain(/data-current-display="([^"]*)"/.exec(attrs)?.[1] || '');
      if (name) elements[name[1]] = made;
      if (id) page[id[1]] = made;
    }
    for (const [, name, text] of html.matchAll(/<textarea name="([^"]*)"[^>]*>([^<]*)</g)) elements[name] = { value: plain(text) };
    for (const [, name, options] of html.matchAll(/<select name="([^"]*)"[^>]*>([\s\S]*?)<\/select>/g)) elements[name] = { value: /value="([^"]*)" selected/.exec(options)[1] };
    page[`form-roi-${n}`] = { elements, dataset: { box: /<form [^>]*data-box="([^"]*)"/.exec(html)[1] } };
  },
};
state.taxonomyById = new Map([['1', { subfamily: 'Sub', tribe: 'Trib', genus: 'Testus', species: 'unus' }], ['2', { subfamily: 'Sub', tribe: 'Trib', genus: 'Testus', species: 'duo' }]]);
const orientSelectorState = {}, LABEL_SOURCES = [['expert', 'Expert ID'], ['community', 'Community ID'], ['', 'No ID']], empty = () => '';
const gameReportsHtml = empty, gameTipsHtml = empty, aiSuggestionHtml = empty, gameAppliedHtml = empty, gameProposalHtml = empty, orientAppliedHtml = empty,
      orientProposalHtml = empty, roiFeaturedPhotoHtml = empty, labelHistoryHtml = empty, updateRoiFeaturedSlot = nothing, loadLabelHistoryCounts = nothing,
      dropWhyIfRenamed = nothing;
const orientSelectorHtml = (b) => `<input type="hidden" name="aspect" value="${b.aspect || ''}">`;
const refreshOrientSelector = (i, value) => { page[`form-roi-${i}`].elements.aspect.value = value; };
const fields = (i) => page[`form-roi-${i}`].elements;
function open(boxes) { show(image('A'), boxes); renderRoiAccordions(); }
function fillIn(i) {   // a person chooses a species and an aspect and writes something
  selectTaxonomy(i, '2', 'Sub > Trib > Testus duo [2]'); fields(i).specimen_notes.value = 'seen "twice"'; refreshOrientSelector(i, 'dorsal');
}
const filledIn = (i) => [fields(i).depicts_valid_name_id.value, page[`search-tax-${i}`].value, fields(i).specimen_notes.value, fields(i).aspect.value];
"""


# A pull on box 1, from pressing the button (what onMouseDown remembers) to letting go; dx and dy are parts of the image's size
DRAG = r"""
const canvas = { width: 1000, height: 1000 }, activeCanvasPointers = new Map(), e = { pointerId: 1 };
let pinchPanState = null, singlePanState = null, primaryCanvasPointerId = null, pointer = { x: 0, y: 0 };
const getPointer = () => pointer;
const round = (n) => Math.round(n * 1e6) / 1e6, place = (b) => [b.bbox_x, b.bbox_y, b.bbox_width, b.bbox_height].map(round);
function drag(handle, dx, dy) {
  const b = state.bboxes[0];
  Object.assign(state, { selectedBoxIndex: 0, startX: 0, startY: 0, dragHandle: handle, interactionMode: handle === 'move' ? 'moving' : 'resizing',
                         startBoxState: { x: b.bbox_x, y: b.bbox_y, w: b.bbox_width, h: b.bbox_height } });
  pointer = { x: dx * canvas.width, y: dy * canvas.height };
  onMouseMove(e); onMouseUp(e);
}
"""


class PageInNode(SimpleTestCase):
    def run_page(self, script, *names, drag=False, forms=False):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this environment")
        if forms:
            names = (*names, "renderRoiAccordions", "selectTaxonomy", "escHtml", "updateRoiAccordionInPlace", "syncBboxInputs")
        names = dict.fromkeys(("isRoiScopedLocked", "getRoiPayloadFromForm", "unsavedInForm", "detailsInForm", "saveForms", *names))
        parts = [STAND_IN, REAL_FORMS if forms else NO_FORMS, DRAG if drag else "", HELPERS, FORMS, *(function(n) for n in names)]
        code = "\n".join(parts) + "\n(async () => {\nconst out = {};\n" + script + "\nprocess.stdout.write(JSON.stringify(out));\n})();"
        res = subprocess.run([node, "--unhandled-rejections=strict", "-"], input=code, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(res.returncode, 0, res.stderr[-1500:])
        self.assertTrue(res.stdout, "the page's functions never finished")
        return json.loads(res.stdout)


class Saves(PageInNode):
    # ---- a save and the next image
    def test_a_save_goes_to_the_image_it_was_made_on(self):
        out = self.run_page("""
            show(image('A'), [box('a1')]);
            saveImageDetails();
            await rest();
            state.selectedImageId = 'B';                     // S, while the boxes of A are being saved
            await answer();
            show(image('B'), [box('b1')]);                   // B has arrived
            await answer(200, image('A'));
            out.sent = sent; out.open = state.currentImageDetails.id; out.boxes = state.bboxes.map(b => b.id);
        """, "saveImageDetails")
        self.assertEqual([s["url"] for s in out["sent"]], ["/api/v1/beetles/bulk-update/", "/api/v1/image-assets/A/"])
        self.assertEqual(out["sent"][1]["body"]["image_notes"], "Notes A")
        self.assertEqual((out["open"], out["boxes"]), ("B", ["b1"]))             # and B's page is left alone

    def test_while_the_next_image_loads_a_save_still_belongs_to_the_one_on_the_page(self):
        out = self.run_page("""
            show(image('A'), []);
            state.selectedImageId = 'B';                     // chosen, its details are still on their way
            saveImageDetails();
            await answer();
            out.sent = sent;
        """, "saveImageDetails")
        self.assertEqual([(s["url"], s["body"]["image_notes"]) for s in out["sent"]], [("/api/v1/image-assets/A/", "Notes A")])

    def test_a_refused_save_says_so(self):
        out = self.run_page("""
            show(image('A'), [box('a1')]);
            saveImageDetails();
            await answer(400, { error: 'Invalid data; nothing was saved.', details: { id: 'a1', errors: { bbox_width: ['Box extends beyond right edge'] } } });
            await answer();
            out.button = page['btn-save-image'].innerHTML; out.said = said;
        """, "saveImageDetails")
        self.assertEqual(out["button"], "Not saved")
        self.assertEqual(out["said"], ["The ROIs were not saved. Box extends beyond right edge"])

    def test_changes_go_one_after_the_other(self):
        out = self.run_page("""
            sendInTurn('/first', { method: 'PATCH' }); sendInTurn('/second', { method: 'PATCH' });
            await rest(); out.before = sent.map(s => s.url);
            await answer(500); out.after = sent.map(s => s.url);      // a refused one does not hold up the next
        """)
        self.assertEqual((out["before"], out["after"]), (["/first"], ["/first", "/second"]))

    def test_the_second_half_of_a_save_is_not_overtaken(self):
        # The ROIs go first, then the image's own details. What is changed in the meantime (a second box sets the tick) comes after both.
        out = self.run_page("""
            show(image('A'), [box('a1'), box('a2')]);
            saveImageDetails(); tickMultipleIndividuals(1);
            for (let i = 0; i < 3; i++) await answer();
            out.sent = sent.map(s => [s.url, s.body.image_has_multiple_individuals]);
        """, "saveImageDetails", "tickMultipleIndividuals")
        self.assertEqual(out["sent"], [["/api/v1/beetles/bulk-update/", None], ["/api/v1/image-assets/A/", False], ["/api/v1/image-assets/A/", True]])

    def test_every_change_of_an_image_or_a_box_waits_for_its_turn(self):
        writes = re.findall(r"(\w+)\(([`'](?:/api/v1/(?:beetles|image-assets)|/game/api)/[^`']*[`']), \{\s*method: '(\w+)'", PAGE)
        self.assertGreater(len(writes), 10)
        # Not a change of a record: the lock, and the paid AI, which takes up to a minute
        alone = [(how, url) for how, url, _ in writes if how != "sendInTurn" and not re.search(r"/(heartbeat|classify|resolve)/", url)]
        self.assertEqual(alone, [])
        self.assertIn("const send = (url, what) => sendInTurn(url, {", function("saveForms"))

    # ---- the tick "Image has multiple individuals"
    def tick(self, stored, before, after, more=""):
        boxes = ", ".join(f"box('b{n}')" for n in range(after))
        return self.run_page(f"""
            show(image('A', {{ image_has_multiple_individuals: {json.dumps(stored)} }}), [{boxes}]);
            tickMultipleIndividuals({before}); await rest();
            if (waiting.length) await answer();
            {more}
            out.sent = sent.map(s => s.body); out.ticked = tick().checked; out.stored = state.currentImageDetails.image_has_multiple_individuals;
        """, "tickMultipleIndividuals")

    def test_the_second_box_sets_the_tick_and_saves_nothing_else(self):
        for stored in (None, False):
            with self.subTest(stored=stored):
                self.assertEqual(self.tick(stored, 1, 2), {"sent": [{"image_has_multiple_individuals": True}], "ticked": True, "stored": True})

    def test_a_tick_stays_when_there_are_fewer_boxes(self):
        for before, after in ((0, 0), (0, 1), (2, 1), (1, 0)):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.tick(True, before, after), {"sent": [], "ticked": True, "stored": True})

    def test_a_person_who_took_the_tick_away_is_not_overruled(self):
        # "No" was saved with several boxes: two views of one beetle, for example
        self.assertEqual(self.tick(False, 2, 3), {"sent": [], "ticked": False, "stored": False})

    def test_the_page_takes_back_only_its_own_tick(self):
        gone = "state.bboxes.pop(); tickMultipleIndividuals(2); await rest(); if (waiting.length) await answer();"
        self.assertEqual(self.tick(None, 1, 2, gone), {"sent": [{"image_has_multiple_individuals": True}, {"image_has_multiple_individuals": None}],
                                                       "ticked": False, "stored": None})
        by_hand = "state.ownTick = null; " + gone                # the person clicked on it in between
        self.assertEqual(self.tick(None, 1, 2, by_hand)["ticked"], True)

    def test_a_tick_that_was_not_saved_does_not_stay(self):
        out = self.run_page("""
            show(image('A'), [box('b1'), box('b2')]);
            tickMultipleIndividuals(1); await answer(403);
            out.ticked = tick().checked;
        """, "tickMultipleIndividuals")
        self.assertFalse(out["ticked"])

    def test_opening_an_image_asks_only_when_nobody_has_said_yes_or_no(self):
        opening = function("selectImage")
        self.assertIn("if (assetData.image_has_multiple_individuals == null) tickMultipleIndividuals(0);", opening)
        self.assertNotIn("saveImageDetails", opening)
        self.assertIn("""onchange="state.ownTick = null\"""", PAGE)

    # ---- validate all, and the next image
    def test_space_twice_skips_no_image(self):
        out = self.run_page("""
            state.images = [row('A', 1), row('B', 1), row('C', 1)];
            show(image('A'), [box('a1')]);
            validateAllBoundingBoxes(); validateAllBoundingBoxes();
            await answer(); await answer();
            out.opened = opened; out.rows = state.images.map(i => i.is_validated);
        """, "validateAllBoundingBoxes")
        self.assertEqual(out, {"opened": ["B"], "rows": [True, False, False]})

    def test_validate_all_takes_along_what_was_chosen_and_not_saved(self):
        out = self.run_page("""
            state.images = [row('A', 3)];
            show(image('A'), [box('a1', { specimen_sex: 'female' }), box('a2'), box('a3', { bbox_is_validated: true })]);
            page['form-roi-0'].elements.depicts_valid_name_id.value = '77';
            page['form-roi-2'].elements.aspect.value = 'dorsal';
            validateAllBoundingBoxes(); await answer();
            out.sent = sent[0].body;
        """, "validateAllBoundingBoxes")
        self.assertEqual(out["sent"], [{"depicts_valid_name_id": "77", "id": "a1", "bbox_is_validated": True},
                                       {"id": "a2", "bbox_is_validated": True}, {"aspect": "dorsal", "id": "a3"}])

    def test_validate_all_waits_for_a_box_that_was_just_drawn(self):
        out = self.run_page("""
            state.images = [row('A', 2)];
            const drawn = box('temp_1', { is_syncing: true });
            show(image('A'), [box('a1'), drawn]);
            let arrives; state.boxOnItsWay = new Promise(done => { arrives = done; });
            validateAllBoundingBoxes(); await rest(); out.early = sent.length;
            state.bboxes[1] = box('a2'); arrives(); await answer();
            out.ids = sent[0].body.map(b => b.id);
        """, "validateAllBoundingBoxes")
        self.assertEqual(out, {"early": 0, "ids": ["a1", "a2"]})

    def test_an_image_without_a_box_is_not_called_validated(self):
        out = self.run_page("""
            state.images = [row('A', 0), row('B', 1)];
            show(image('A'), []); validateAllBoundingBoxes(); await rest(); await rest();
            out.sent = sent.length; out.validated = state.images[0].is_validated; out.opened = opened;
        """, "validateAllBoundingBoxes")
        self.assertEqual(out, {"sent": 0, "validated": False, "opened": ["B"]})

    # ---- deleting a box, and the next image
    def test_a_deleted_box_goes_from_its_own_image_only(self):
        out = self.run_page("""
            state.images = [row('A', 2), row('B', 2)];
            show(image('A', { image_has_multiple_individuals: true }), [box('a1'), box('a2')]);
            deleteBoxUi(0); await rest();
            show(image('B'), [box('b1'), box('b2')]);        // S, before the server has answered
            await answer(204);
            out.boxes = state.bboxes.map(b => b.id); out.counts = state.images.map(i => i.annotation_count); out.sent = sent.map(s => s.url);
        """, "deleteBoxUi", "tickMultipleIndividuals")
        self.assertEqual(out, {"boxes": ["b1", "b2"], "counts": [1, 2], "sent": ["/api/v1/beetles/a1/"]})

    def test_a_box_the_server_keeps_stays_on_the_page(self):
        out = self.run_page("""
            show(image('A'), [box('a1'), box('a2')]);
            deleteBoxUi(0); await answer(403, { detail: 'This ROI is locked.' });
            out.boxes = state.bboxes.map(b => b.id); out.said = said;
        """, "deleteBoxUi", "tickMultipleIndividuals")
        self.assertEqual(out, {"boxes": ["a1", "a2"], "said": ["The box was not deleted. This ROI is locked."]})

    # ---- moving and resizing a box
    def drag(self, handle, dx, dy, after="", width=1000):
        """Box a1 (0.1, 0.1, 0.2 wide, 0.2 high) is pulled by a corner or an edge on an image of 1000 x 1000."""
        out = self.run_page(f"""
            canvas.width = {width}; canvas.height = 1000;
            show(image('A'), [box('a1')]);
            drag('{handle}', {dx}, {dy});
            {after or "await rest(); while (waiting.length) await answer();"}
            out.place = place(state.bboxes[0]); out.sent = sent.map(s => place(s.body)); out.said = said;
        """, "onMouseMove", "onMouseUp", "saveBoxGeometryAPI", "syncBboxInputs", drag=True)
        return out

    def test_an_edge_stops_at_the_border_of_the_image_and_the_others_stay_where_they_are(self):
        for handle, dx, dy, place in (("se", 0.9, 0.9, [0.1, 0.1, 0.9, 0.9]), ("nw", -0.9, -0.9, [0, 0, 0.3, 0.3]), ("e", 0.1, 0.5, [0.1, 0.1, 0.3, 0.2]),
                                      ("n", 0.5, -0.05, [0.1, 0.05, 0.2, 0.25]), ("sw", -0.05, 0.1, [0.05, 0.1, 0.25, 0.3])):
            with self.subTest(handle=handle):
                self.assertEqual(self.drag(handle, dx, dy), {"place": place, "sent": [place], "said": []})

    def test_a_corner_pulled_over_the_opposite_one(self):
        place = [0, 0, 0.1, 0.1]
        self.assertEqual(self.drag("se", -0.9, -0.9), {"place": place, "sent": [place], "said": []})

    def test_a_box_squeezed_to_nothing_goes_back(self):
        # It was stored, too thin to be seen or taken hold of again
        for handle, dx, dy in (("e", -0.195, 0), ("se", -0.2, -0.2), ("n", 0, 0.1999)):
            with self.subTest(handle=handle):
                self.assertEqual(self.drag(handle, dx, dy), {"place": [0.1, 0.1, 0.2, 0.2], "sent": [], "said": []})
        self.assertEqual(self.drag("e", 0.01, 0, width=40)["place"], [0.1, 0.1, 0.21, 0.2])     # a small box on a small image may grow

    def test_a_click_on_a_box_saves_nothing(self):
        for handle in ("move", "se"):
            with self.subTest(handle=handle):
                self.assertEqual(self.drag(handle, 0, 0), {"place": [0.1, 0.1, 0.2, 0.2], "sent": [], "said": []})

    def test_a_move_that_is_not_saved_goes_back_and_says_so(self):
        out = self.drag("move", 0.3, 0.3, "await answer(403, { detail: 'This ROI is locked.' });")
        self.assertEqual(out, {"place": [0.1, 0.1, 0.2, 0.2], "sent": [[0.4, 0.4, 0.2, 0.2]], "said": ["The box was not moved. This ROI is locked."]})

    def test_of_two_moves_the_page_shows_the_one_that_was_saved(self):
        first, second, old = [0.4, 0.4, 0.2, 0.2], [0.5, 0.5, 0.2, 0.2], [0.1, 0.1, 0.2, 0.2]
        for one, two, place in ((200, 200, second), (400, 200, second), (200, 400, first), (400, 400, old)):
            with self.subTest(first=one, second=two):
                out = self.drag("move", 0.3, 0.3, f"drag('move', 0.1, 0.1); await answer({one}); await answer({two});")
                self.assertEqual((out["place"], out["sent"], len(out["said"])), (place, [first, second], [one, two].count(400)))

    def test_a_save_just_before_a_move_does_not_bring_the_old_place_back(self):
        out = self.run_page("""
            canvas.width = canvas.height = 1000;
            show(image('A'), [box('a1')]);
            saveImageDetails(); await rest();
            drag('move', 0.3, 0.3);                          // while the boxes are being saved as they were
            await answer(); await answer(); await answer();
            out.place = place(state.bboxes[0]); out.sent = sent.map(s => s.url);
        """, "saveImageDetails", "onMouseMove", "onMouseUp", "saveBoxGeometryAPI", "syncBboxInputs", drag=True)
        self.assertEqual(out["place"], [0.4, 0.4, 0.2, 0.2])
        self.assertEqual(out["sent"], ["/api/v1/beetles/bulk-update/", "/api/v1/image-assets/A/", "/api/v1/beetles/a1/"])

    # ---- what was typed in the form of a box and is not saved yet
    TYPED = ["2", "Sub > Trib > Testus duo [2]", 'seen "twice"', "dorsal"]
    EMPTY = ["", "", "", ""]

    def test_what_was_typed_stays_when_the_forms_are_drawn_again(self):
        # A species chosen for box 1 was gone as soon as box 2 was drawn
        out = self.run_page("""
            open([box('a1'), box('a2'), box('a3')]); fillIn(1);
            renderRoiAccordions(); out.again = filledIn(1);
            state.bboxes.push(box('a4')); renderRoiAccordions(); out.drawn = filledIn(1);
            state.bboxes.splice(0, 1); renderRoiAccordions(); out.deleted = [filledIn(0), filledIn(1)];      // it is the first box now
            out.unsaved = unsavedInForm(0);
            show(image('B'), [box('b1'), box('b2')]); renderRoiAccordions(); out.next = [filledIn(0), filledIn(1)];
        """, forms=True)
        self.assertEqual(out, {"again": self.TYPED, "drawn": self.TYPED, "deleted": [self.TYPED, self.EMPTY], "next": [self.EMPTY, self.EMPTY],
                               "unsaved": {"depicts_valid_name_id": "2", "specimen_notes": 'seen "twice"', "aspect": "dorsal"}})

    def test_something_newer_in_the_database_is_shown(self):
        out = self.run_page("""
            open([box('a1')]); fillIn(0);
            putBox(box('a1', { depicts_valid_name_id: '1', label_source: 'community' }));      // the AI's suggestion was accepted
            renderRoiAccordions(); out.form = filledIn(0); out.source = fields(0).label_source.value;
        """, forms=True)
        self.assertEqual(out, {"form": ["1", "Sub > Trib > Testus unus [1]", 'seen "twice"', "dorsal"], "source": "community"})

    def test_saved_text_is_not_kept_as_unsaved_and_later_text_is(self):
        out = self.run_page("""
            open([box('a1'), box('a2')]); fillIn(0); fields(1).collection_country.value = 'usa';
            saveRoiMetadata(0); await rest(); await answer(200, box('a1', sent[0].body)); out.saved = [filledIn(0), unsavedInForm(0), unsavedInForm(1)];
            fields(0).specimen_notes.value += ' more'; renderRoiAccordions(); out.more = [fields(0).specimen_notes.value, unsavedInForm(0)];
            saveImageDetails(); await rest();
            await answer(200, sent[1].body.map(b => box(b.id, { ...b, collection_country: b.collection_country && 'United States' }))); await answer();
            out.whole = [fields(0).specimen_notes.value, fields(1).collection_country.value, unsavedInForm(0), unsavedInForm(1)];
        """, "saveRoiMetadata", "saveImageDetails", forms=True)
        self.assertEqual(out["saved"], [self.TYPED, {}, {"collection_country": "usa"}])
        self.assertEqual(out["more"], ['seen "twice" more', {"specimen_notes": 'seen "twice" more'}])
        self.assertEqual(out["whole"], ['seen "twice" more', "United States", {}, {}])              # as the database has it

    def test_what_is_typed_while_a_save_is_on_its_way_stays(self):
        for what, name in (("saveImageDetails(); await rest();", "saveImageDetails"), ("validateAllBoundingBoxes(); await rest();", "validateAllBoundingBoxes")):
            with self.subTest(what=name):
                out = self.run_page(f"""
                    state.images = [row('A', 1)]; open([box('a1')]); fillIn(0);
                    {what} fields(0).specimen_notes.value += ' more';
                    await answer(); if (waiting.length) await answer();
                    out.form = fields(0).specimen_notes.value; out.unsaved = unsavedInForm(0);
                """, name, forms=True)
                self.assertEqual(out, {"form": 'seen "twice" more', "unsaved": {"specimen_notes": 'seen "twice" more'}})

    def test_a_refused_save_of_a_box_says_why_and_keeps_the_text(self):
        out = self.run_page("""
            open([box('a1')]); fillIn(0);
            saveRoiMetadata(0); await answer(400, { bbox_width: ['Box extends beyond right edge'] });
            renderRoiAccordions(); out.form = filledIn(0); out.said = said;
        """, "saveRoiMetadata", forms=True)
        self.assertEqual(out, {"form": self.TYPED, "said": ["The ROI was not saved. Box extends beyond right edge"]})

    def test_undo_is_for_one_box(self):
        out = self.run_page("""
            open([box('a1'), box('a2')]); fillIn(0); fillIn(1);
            fields(0).bbox_x.value = '0.5'; updateBboxFromInput(0);
            undoRoiForm(0); out.forms = [filledIn(0), filledIn(1)]; out.x = [state.bboxes[0].bbox_x, fields(0).bbox_x.value]; out.unsaved = unsavedInForm(0);
        """, "updateBboxFromInput", forms=True)
        self.assertEqual(out, {"forms": [self.EMPTY, self.TYPED], "x": [0.1, "0.1000"], "unsaved": {}})
        self.assertIn('onclick="undoRoiForm(${i})"', PAGE)

    # ---- the lock on the image, renewed every minute
    def test_renewing_the_lock_leaves_the_page_alone(self):
        # Every minute the forms were drawn again, and what a person was typing was gone
        out = self.run_page("""
            let drawn = 0; globalThis.setLockState = (locked) => { drawn += 1; state.isLockedByOther = locked; };
            show(image('A'), [box('a1')]); state.images = [row('A', 1)];
            acquireLock('A'); await answer(200, {}); out.renewed = [drawn, opened.length];
            acquireLock('A'); await answer(409, { error: 'Somebody else is editing this image.' }); out.lost = [drawn, state.isLockedByOther];
            acquireLock('A'); await answer(200, {}); out.back = opened;                        // loaded again: it may have been changed
            state.isLockedByOther = true; acquireLock('A'); await rest(); state.selectedImageId = 'B';
            await answer(200, {}); out.late = opened.length;                                    // about the image before: no matter for this one
            acquireLock('A'); await answer(409, { error: 'Somebody else is editing this image.' }); out.late_lost = drawn;
        """, "acquireLock")
        self.assertEqual(out, {"renewed": [0, 0], "lost": [1, True], "back": ["A"], "late": 1, "late_lost": 1})

    # ---- the AI, and deleting an image: a person may have gone on by the time the answer comes
    def test_the_ai_s_answer_does_not_open_the_next_image_again(self):
        for moved_on, opened in ((True, []), (False, ["A"])):
            with self.subTest(moved_on=moved_on):
                out = self.run_page(f"""
                    state.images = [row('A', 0), row('B', 1)]; show(image('A'), []);
                    classifyCurrentImage(); await rest();
                    if ({json.dumps(moved_on)}) show(image('B'), [box('b1')]);
                    await answer(200, {{ added: 2, attached: 0 }});
                    out.url = sent[0].url; out.opened = opened; out.counts = state.images.map(i => i.annotation_count);
                """, "classifyCurrentImage", "tickMultipleIndividuals")
                self.assertEqual(out, {"url": "/api/v1/image-assets/A/classify/", "opened": opened, "counts": [2, 1]})

    def test_a_deleted_image_is_the_one_on_the_page(self):
        out = self.run_page("""
            state.images = [row('A', 1), row('B', 1), row('C', 1)]; show(image('A'), [box('a1')]);
            state.selectedImageId = 'B'; deleteImage(); await rest(); out.loading = sent.length;            // B is still on its way: nothing is deleted
            show(image('B'), []); deleteImage(); await answer(403, { detail: 'No.' }); out.refused = [state.images.length, said.slice()];
            deleteImage(); await rest(); state.selectedImageId = 'C'; await answer(204);
            out.sent = sent.map(s => s.url); out.left = state.images.map(i => i.image_asset_id); out.opened = opened;
        """, "deleteImage")
        self.assertEqual(out, {"loading": 0, "refused": [3, ["The image was not deleted. No."]], "sent": ["/api/v1/image-assets/B/"] * 2, "left": ["A", "C"], "opened": []})

    # ---- an image that does not load
    def test_nothing_of_the_image_before_stays_on_the_page(self):
        out = self.run_page("""
            show(image('A', { image_has_multiple_individuals: true, image_width: 800 }), [box('a1')]);
            populateImageForm(); const wide = page['lbl-img-w'].textContent;
            clearDetails();
            const f = page['form-image-details'].elements;
            out.form = [f.image_institution.value, f.image_notes.value, f.image_has_multiple_individuals.checked];
            out.wide = [wide, page['lbl-img-w'].textContent]; out.boxes = state.bboxes.length; out.count = page['tab-bbox-count'].textContent; out.ready = imageIsReady();
        """, "populateImageForm", "clearDetails")
        self.assertEqual(out, {"form": ["", "", False], "wide": ["800", "—"], "boxes": 0, "count": "0", "ready": False})
        failed = function("selectImage").split("} catch(e) {")[1]
        self.assertLess(failed.index("clearDetails();"), failed.index("setLockState(true, failed);"))

    # ---- the page itself
    def test_boxes_are_drawn_and_touched_only_on_their_own_image(self):
        self.assertIn("const boxIndices = imageIsReady() ? state.bboxes.map((_, i) => i) : [];", function("_renderCanvas"))
        self.assertIn("if (state.isLockedByOther || !imageIsReady()) return;", function("onMouseDown"))

    def test_an_answer_of_the_server_is_put_in_by_the_number_of_the_box(self):
        # By its place in the list it could land among the boxes of the next image
        self.assertEqual(re.findall(r"state\.bboxes\[(?:idx|index|tempIndex)\] = ", PAGE), [])

    def test_stored_texts_are_whole_in_the_form(self):
        # A quotation mark in a text ended the field early, and the next save stored only the first half
        fields = re.findall(r"\$\{(b\.\w+) \|\| ''\}", function("renderRoiAccordions"))
        self.assertEqual(fields, [])
        for name in ("alias_id", "specimen_notes", "depicts_name_verbatim", "collection_stateProvince"):
            self.assertIn(f"${{escHtml(b.{name})}}", PAGE)


class BoxesInOrder(TestCase):
    def test_a_changed_box_keeps_its_place_in_the_list(self):
        # Without an order the database gave the box that was changed last at the end: "box 1" was another beetle every time
        self.client.force_login(get_user_model().objects.create_superuser("curator", password="x"))
        asset, now = ImageAsset.objects.create(image_file="order.jpg"), timezone.now()
        drawn = [Beetles.objects.create(image_asset=asset, bbox_x=0.1 * n, bbox_y=0.1, bbox_width=0.1, bbox_height=0.1, bbox_created_at=now + timedelta(seconds=n))
                 for n in (3, 1, 2, 4)]
        imported = Beetles.objects.create(image_asset=asset, bbox_x=0.6, bbox_y=0.1, bbox_width=0.1, bbox_height=0.1)
        expected = [str(imported.pk)] + [str(b.pk) for b in sorted(drawn, key=lambda b: b.bbox_created_at)]
        url = f"/api/v1/beetles/?image_asset={asset.pk}&has_bbox=true"
        self.assertEqual([b["id"] for b in self.client.get(url).json()], expected)
        for pk in expected[:3]:
            self.assertEqual(self.client.patch(f"/api/v1/beetles/{pk}/", {"specimen_notes": "seen"}, content_type="application/json").status_code, 200)
            self.assertEqual([b["id"] for b in self.client.get(url).json()], expected)
