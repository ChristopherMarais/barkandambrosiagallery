"""Annotate: an image is loaded only after its own changes are done, and read once more when something was changed while it was loading.

The page's own functions run in Node, with the stand-in of test_annotate_saves.py.
"""
from .test_annotate_saves import PageInNode, function

LOADS = r"""
const Image = function () {}, phoneLayout = { matches: false }, locks = [];
const updateImageListSelection = nothing, switchRightTab = nothing, setLockState = nothing, applyGameProposalsData = nothing, applyOrientProposalsData = nothing,
      selectBox = nothing, tickMultipleIndividuals = nothing, cancelSinglePointerInteraction = () => { state.interactionMode = 'idle'; };
const acquireLock = async (id) => { locks.push(id); return { acquired: false, lockedByOther: false, error: '' }; };
const fetchGameProposalsData = async () => null, fetchOrientProposalsData = async () => null;
state.selectRequestId = 0;
const read = (id) => sent.filter(s => s.method === 'GET' && s.url.includes(id)).length / 2;      // how often: the details and the boxes of an image
const reply = async (part, ...a) => {   // the server answers this one now, whatever else waits
  await rest(); const at = waiting.findIndex(w => w.url.includes(part)); if (at < 0) throw new Error('not asked: ' + part);
  waiting.splice(at, 1)[0](...a); await rest(); await rest();
};
const arrives = async (id, boxes, more) => { await reply(`/image-assets/${id}/`, 200, image(id, more)); await reply(`image_asset=${id}`, 200, boxes); };
const notes = () => page['form-image-details'].elements.image_notes;
"""


class Loads(PageInNode):
    def load(self, script, *names):
        real = function("selectImage").replace("async function selectImage(", "async function loadImage(")
        return self.run_page(LOADS + real + script, "populateImageForm", *names, forms=True)

    def test_an_image_is_loaded_after_its_own_changes(self):
        # A, S and W quickly: the forms showed what was there before the save, and the next save would have written that over it
        out = self.load("""
            open([box('a1')]); notes().value = 'new'; saveImageDetails(); await rest();
            loadImage(row('B', 0)); await rest(); out.another = read('B');              // does not wait
            await arrives('B', []);
            loadImage(row('A', 1)); await rest(); out.early = [read('A'), locks.length];
            await reply('bulk-update'); out.half = read('A');
            await reply('/image-assets/A/'); out.done = read('A');
            await arrives('A', [box('a1')], { image_notes: 'new' }); out.notes = notes().value; out.waits = notSavedYet().length;
        """, "saveImageDetails")
        self.assertEqual(out, {"another": 1, "early": [0, 1], "half": 0, "done": 1, "notes": "new", "waits": 0})

    def test_an_image_without_changes_of_its_own_is_read_at_once(self):
        out = self.load("""
            show(image('B'), []); loadImage(row('A', 1)); await Promise.resolve(); await Promise.resolve(); out.read = read('A');
            await arrives('A', [box('a1')]); out.more = read('A');
        """)
        self.assertEqual(out, {"read": 1, "more": 1})

    def test_it_is_read_once_more_when_something_was_changed_meanwhile(self):
        # The AI has found something, so the image is loaded again, and at that moment a person draws another box
        out = self.load("""
            open([box('a1')]); const boxes = state.bboxes; loadImage(row('A', 1)); await rest();
            sendInTurn('/drawn', { method: 'POST' }); await arrives('A', [box('a1')]);   // as it was before the new box
            out.early = [read('A'), state.bboxes === boxes];
            await reply('/drawn'); out.again = read('A');
            await arrives('A', [box('a1'), box('a2')]); out.boxes = state.bboxes.map(b => b.id); out.reads = read('A');
        """)
        self.assertEqual(out, {"early": [1, True], "again": 2, "boxes": ["a1", "a2"], "reads": 2})

    def test_who_has_gone_on_meanwhile_is_not_called_back(self):
        out = self.load("""
            open([box('a1')]); sendInTurn('/change', { method: 'PATCH' }); loadImage(row('A', 1)); await rest();
            loadImage(row('B', 0)); await reply('/change'); out.read = [read('A'), read('B')]; out.locks = locks;     // and no lock on the image that was left
        """)
        self.assertEqual(out, {"read": [0, 1], "locks": ["B"]})

    def test_a_refused_change_does_not_hold_the_image_up(self):
        out = self.load("open([box('a1')]); sendInTurn('/change', { method: 'PATCH' }); loadImage(row('A', 1)); await reply('/change', 500); out.read = read('A');")
        self.assertEqual(out, {"read": 1})

    def test_validate_all_counts_for_its_own_image(self):
        # It waits for a box that was just drawn. By then the next image may be on the page.
        out = self.load("""
            open([box('a1')]); let arrived; state.boxOnItsWay = new Promise(done => { arrived = done; });
            validateAllBoundingBoxes(); show(image('B'), []); arrived(); await rest(); out.sent = sent.map(s => s.url); out.images = [...changesOf.keys()];
        """, "validateAllBoundingBoxes")
        self.assertEqual(out, {"sent": ["/api/v1/beetles/bulk-update/"], "images": ["A"]})

    def test_a_box_that_is_being_pulled_is_let_go_when_another_image_opens(self):
        # S while the mouse button is down: the box would have been saved on the next image
        out = self.load("""
            open([box('a1')]); state.interactionMode = 'drawing';
            loadImage(row('A', 1)); out.same = state.interactionMode; loadImage(row('B', 0)); out.another = state.interactionMode;
        """)
        self.assertEqual(out, {"same": "drawing", "another": "idle"})

    def test_nobody_asks_for_the_players_proposals_that_the_server_refuses(self):
        # An account that only draws boxes asked twice for every image. The rules stand at game_proposals and api_orient_proposals.
        annotates, validates = [True, False, False], [False, True, False]
        for name, asks in (("fetchGameProposalsData", [annotates]), ("fetchOrientProposalsData", [annotates, validates])):
            with self.subTest(name=name):
                out = self.run_page(f"""
                    const ask = (CAN_EDIT_RECORDS, CAN_VALIDATE, IS_SCOPED_ANNOTATOR) => {{ {function(name)}; {name}('A'); }};
                    out.asked = [[true, false, false], [false, true, false], [false, false, false], [true, false, true]].filter(rights => {{
                        const before = sent.length; ask(...rights); return sent.length > before;
                    }});
                """)
                self.assertEqual(out["asked"], asks)
