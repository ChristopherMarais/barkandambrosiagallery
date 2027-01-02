"""Annotate: who goes to another image while something in the forms is not saved is asked first (Save, Don't save, or Stay).

The page's own functions run in Node, with the stand-in of test_annotate_saves.py.
"""
import re

from .test_annotate_saves import PAGE, PageInNode, function

# The question: what it lists, and the three answers
DIALOG = r"""
const asked = [], button = () => ({ disabled: false });
const buttons = [button(), button()], dialog = page['not-saved-dialog'] = {
  open: false, focused: 0, showModal() { this.open = true; }, focus() { this.focused += 1; }, querySelectorAll: () => buttons,
  close() { if (this.open) { this.open = false; this.onclose(); } },
};
page['not-saved-save'] = { innerHTML: 'Save' };
page['not-saved-what'] = { replaceChildren: (...lines) => asked.push(lines.map(l => l.textContent)) };
const press = async (answer) => { dialog.onclick({ target: { closest: () => ({ dataset: { answer } }) } }); await rest(); };
const key = async (name, target = dialog) => { dialog.onkeydown({ key: name, target, preventDefault() {} }); await rest(); };
const esc = async () => { dialog.close(); await rest(); };
const details = page_details();
function page_details() { return new Proxy({}, { get: (_, name) => page['form-image-details'].elements[name] }); }
state.images = [row('A', 2), row('B', 1), row('C', 1)];
const go = async (to = 'B') => { goToImage(row(to, 1)); await rest(); };      // S, or a click in the list
"""
TYPED = "open([box('a1'), box('a2')]); fillIn(1); details.photographer.value = 'Ada';"
LINES = ["ROI 2: Taxonomy, Aspect, Specimen notes", "Image: Photographer"]
ROI = {"depicts_valid_name_id": "2", "aspect": "dorsal", "specimen_notes": 'seen "twice"', "id": "a2"}


class Ask(PageInNode):
    def ask(self, script, *names, **options):
        return self.run_page(DIALOG + script, "populateImageForm", *names, forms=True, **options)

    # ---- when it asks
    def test_without_anything_typed_the_next_image_opens_at_once(self):
        out = self.ask("""
            open([box('a1'), box('a2')]);
            goToImage(row('B', 1)); await Promise.resolve(); await Promise.resolve(); await Promise.resolve();     // without waiting for anything
            out.opened = opened; out.asked = asked;
        """)
        self.assertEqual(out, {"opened": ["B"], "asked": []})

    def test_the_image_that_is_open_opens_again_without_a_question(self):
        out = self.ask(TYPED + "await go('A'); out.opened = opened; out.asked = asked;")      # what was typed stays there
        self.assertEqual(out, {"opened": ["A"], "asked": []})

    def test_it_says_what_is_not_saved(self):
        out = self.ask(TYPED + """
            await go(); out.asked = asked.slice(); out.opened = opened; out.open = dialog.open; out.focused = dialog.focused;
            await go('C'); out.again = asked.length;                          // it is asking already
        """)
        self.assertEqual(out, {"asked": [LINES], "opened": [], "open": True, "focused": 1, "again": 1})

    def test_what_a_save_has_taken_along_is_not_asked_about(self):
        # A, and S right after it: the quick way through the images
        for what, name in (("saveRoiMetadata(1); saveImageDetails();", "saveRoiMetadata"), ("saveImageDetails();", "saveImageDetails")):
            with self.subTest(what=what):
                out = self.ask(TYPED + what + " await go(); out.asked = asked; out.opened = opened;", name, "saveImageDetails")
                self.assertEqual(out, {"asked": [], "opened": ["B"]})
        for what in ("saveRoiMetadata(1)", "validateAllBoundingBoxes()"):
            with self.subTest(what=what):
                out = self.ask(f"open([box('a1'), box('a2')]); fillIn(1); {what}; await go(); out.asked = asked; out.opened = opened;", what.split("(")[0])
                self.assertEqual(out, {"asked": [], "opened": ["B"]})

    def test_what_was_typed_after_the_save_is_asked_about(self):
        out = self.ask(TYPED + """
            saveImageDetails(); fields(1).specimen_notes.value += ' more'; fields(1).aspect.value = ''; details.image_notes.value = '';
            await go(); out.asked = asked.slice(); await esc();
            await answer(200, [box('a1'), box('a2', sent[0].body[1])]); await answer(200, { ...image('A'), ...sent[1].body });      // the save is done
            await go(); out.later = asked[1];
        """, "saveImageDetails")
        expected = ["ROI 2: Aspect, Specimen notes", "Image: Notes"]
        self.assertEqual(out, {"asked": [expected], "later": expected})
        # Emptied again while the save with the old text is on its way: the empty field is sent after it
        out = self.ask(TYPED + """
            saveImageDetails(); fields(1).aspect.value = ''; await go(); await press('save');
            for (let i = 0; i < 3; i++) await answer(); out.opened = opened;
            out.sent = sent.filter(s => s.url.includes('bulk-update')).map(s => JSON.stringify(s.body.at(-1)).match(/"aspect":[^,}]*/)[0]);
        """, "saveImageDetails")
        self.assertEqual(out, {"sent": ['"aspect":"dorsal"', '"aspect":null'], "opened": ["B"]})

    def test_the_newest_text_is_saved_last(self):
        # A save goes in two halves (the ROIs, the image's own details): a save made after it must not overtake the second
        out = self.ask("""
            open([box('a1')]); details.image_notes.value = 'first'; saveImageDetails(); details.image_notes.value = 'second';
            await go(); await press('save'); for (let i = 0; i < 3; i++) await answer();
            out.notes = sent.filter(s => s.url.includes('/image-assets/')).map(s => s.body.image_notes); out.opened = opened;
        """, "saveImageDetails")
        self.assertEqual(out, {"notes": ["first", "second"], "opened": ["B"]})

    def test_after_a_refused_save_it_asks(self):
        for refused, said in (("await answer(400); await answer();", LINES[:1]), ("await answer(200, [box('a1'), box('a2', sent[0].body[1])]); await answer(400);", LINES[1:])):
            with self.subTest(said=said):
                out = self.ask(TYPED + f"saveImageDetails(); await rest(); {refused} await go(); out.asked = asked; out.opened = opened;", "saveImageDetails")
                self.assertEqual(out, {"asked": [said], "opened": []})
        for what in ("saveRoiMetadata(1)", "validateAllBoundingBoxes()"):
            with self.subTest(what=what):
                self.assertEqual(self.ask(TYPED + f"{what}; await rest(); await answer(400); await go(); out.asked = asked;", what.split("(")[0])["asked"], [LINES])

    def test_validate_all_goes_on_with_the_question_about_the_image(self):
        # Space saves what stands in the forms of the boxes, not the image's own details
        out = self.ask(TYPED + """
            validateAllBoundingBoxes(); await rest(); await answer(200, sent[0].body.map(b => box(b.id, b)));
            out.asked = asked.slice(); out.opened = opened.slice(); out.validated = state.images[0].is_validated;
            await press('drop'); out.then = opened;
        """, "validateAllBoundingBoxes")
        self.assertEqual(out, {"asked": [LINES[1:]], "opened": [], "validated": True, "then": ["B"]})

    def test_the_page_s_own_tick_is_not_something_a_person_typed(self):
        own = "show(image('A'), [box('a1'), box('a2')]); tickMultipleIndividuals(1); await rest(); "
        for script, asked in ((own + "await go();", []), (own + "await answer(); await go();", []), (own + "await answer(403); await go();", []),
                              ("open([box('a1')]); tick().checked = true; await go();", [["Image: Multiple individuals"]])):
            with self.subTest(script=script[-40:]):
                self.assertEqual(self.ask(script + " out.asked = asked;", "tickMultipleIndividuals")["asked"], asked)

    def test_a_box_typed_into_place(self):
        out = self.ask("""
            canvas.width = canvas.height = 1000; open([box('a1')]);
            fields(0).bbox_x.value = '0.3'; updateBboxFromInput(0); await go(); out.typed = asked.slice(); await esc();
            drag('move', 0.1, 0); await answer(); await go(); out.moved = asked.length; out.opened = opened;      // moving it by hand saves its place
        """, "updateBboxFromInput", "onMouseMove", "onMouseUp", "saveBoxGeometryAPI", drag=True)
        self.assertEqual(out, {"typed": [["ROI 1: Bounding box"]], "moved": 1, "opened": ["B"]})

    # ---- the answers
    def test_stay(self):
        out = self.ask(TYPED + """
            const going = goToImage(row('B', 1)); await rest(); await esc(); await going; out.opened = opened; out.sent = sent.length; out.form = filledIn(1); out.photographer = details.photographer.value;
            await go(); out.asked = asked.length;
        """)
        self.assertEqual(out, {"opened": [], "sent": 0, "form": ["2", "Sub > Trib > Testus duo [2]", 'seen "twice"', "dorsal"], "photographer": "Ada", "asked": 2})

    def test_do_not_save(self):
        out = self.ask(TYPED + """
            fields(0).bbox_x.value = '0.3'; updateBboxFromInput(0);
            await go(); await press('drop'); out.opened = opened.slice(); out.sent = sent.length; out.open = dialog.open;
            out.form = filledIn(1); out.photographer = details.photographer.value; out.x = state.bboxes[0].bbox_x;
            await go('C'); out.asked = asked.length; out.then = opened;      // S again, while the image before is still on the page
        """, "updateBboxFromInput")
        self.assertEqual(out, {"opened": ["B"], "sent": 0, "open": False, "form": ["", "", "", ""], "photographer": "", "x": 0.1, "asked": 1, "then": ["B", "C"]})

    def test_save_sends_only_what_it_names_and_goes_on_when_that_is_saved(self):
        for answer in ("press('save')", "key('Enter')"):
            with self.subTest(answer=answer):
                out = self.ask(TYPED + f"""
                    await go(); await {answer}; out.during = [opened.length, dialog.open, buttons.map(b => b.disabled), page['not-saved-save'].innerHTML.includes('Saving...')];
                    await answer(200, [box('a2', sent[0].body[0])]); out.half = opened.length; await answer(200, {{ ...image('A'), ...sent[1].body }});
                    out.sent = sent; out.opened = opened; out.open = dialog.open; out.buttons = buttons.map(b => b.disabled); out.save = page['not-saved-save'].innerHTML; out.said = said;
                """)
                self.assertEqual(out["during"], [0, True, [True, True], True])
                self.assertEqual([(s["method"], s["url"], s["body"]) for s in out["sent"]], [
                    ("PATCH", "/api/v1/beetles/bulk-update/", [ROI]), ("PATCH", "/api/v1/image-assets/A/", {"photographer": "Ada"})])
                self.assertEqual((out["half"], out["opened"], out["open"], out["buttons"], out["save"], out["said"]), (0, ["B"], False, [False, False], "Save", []))

    def test_save_of_one_form_asks_the_server_once(self):
        out = self.ask("open([box('a1')]); fillIn(0); await go(); await press('save'); await answer(); out.sent = sent.map(s => s.url); out.opened = opened;")
        self.assertEqual(out, {"sent": ["/api/v1/beetles/bulk-update/"], "opened": ["B"]})
        out = self.ask("open([box('a1')]); details.image_notes.value = ''; await go(); await press('save'); await answer(); out.sent = sent.map(s => [s.url, s.body]); out.opened = opened;")
        self.assertEqual(out, {"sent": [["/api/v1/image-assets/A/", {"image_notes": None}]], "opened": ["B"]})

    def test_a_refused_save_stays_with_the_text_and_the_reason(self):
        out = self.ask(TYPED + """
            await go(); await press('save'); await answer(403, { error: 'Somebody else is editing this image.' }); await answer(200, { ...image('A'), ...sent[1].body });
            out.opened = opened.slice(); out.said = said; out.open = dialog.open; out.form = filledIn(1);
            await go(); out.asked = asked[1];                                  // the image's own details are saved
        """)
        self.assertEqual(out, {"opened": [], "said": ["The ROIs were not saved. Somebody else is editing this image."], "open": False,
                               "form": ["2", "Sub > Trib > Testus duo [2]", 'seen "twice"', "dorsal"], "asked": LINES[:1]})

    def test_who_closes_it_while_it_saves_stays(self):
        out = self.ask(TYPED + "await go(); await press('save'); await esc(); await answer(200, [box('a2', sent[0].body[0])]); await answer(); out.opened = opened; out.sent = sent.length;")
        self.assertEqual(out, {"opened": [], "sent": 2})

    def test_it_never_calls_a_person_back(self):
        out = self.ask(TYPED + "await go(); state.selectedImageId = 'C'; await press('drop'); out.opened = opened;")
        self.assertEqual(out["opened"], [])

    def test_a_key_pressed_in_a_hurry_answers_nothing(self):
        out = self.ask(TYPED + """
            await go(); await key(' '); await key('s'); await key('Enter', buttons[0]); out.still = [dialog.open, sent.length, opened.length];
        """)
        self.assertEqual(out["still"], [True, 0, 0])                          # Enter on a button is that button's own

    def test_a_box_that_was_just_drawn_is_waited_for(self):
        out = self.ask(TYPED + """
            let arrives; state.boxOnItsWay = new Promise(done => { arrives = done; });
            await go(); await press('save'); out.early = sent.length; arrives(); await rest(); out.sent = sent.length;
        """)
        self.assertEqual(out, {"early": 0, "sent": 1})

    # ---- the same image loaded again, and leaving the page
    def test_typed_details_stay_when_the_image_is_loaded_again(self):
        # The AI's answer, or a lock that came back, loads it again
        out = self.ask("""
            show(image('A', { photographer: 'Bo' }), []); details.photographer.value = 'Ada'; details.image_notes.value = 'mine'; tick().checked = true;
            const typed = typedInDetails(), asShown = detailsAsShown;
            state.currentImageDetails = image('A', { photographer: 'Bo', image_notes: 'newer' }); populateImageForm(); putDetailsBack(typed, asShown);
            out.form = [details.photographer.value, details.image_notes.value, tick().checked]; out.waits = notSavedYet().map(f => f.fields);
        """)
        self.assertEqual(out, {"form": ["Ada", "newer", True], "waits": [{"photographer": "Ada", "image_has_multiple_individuals": True}]})
        loading = function("selectImage")
        steps = ["const typed = shownImageId() === assetData.id ? typedInDetails() : {}, asShown = detailsAsShown;", "state.currentImageDetails = assetData;", "populateImageForm();",
                 "putDetailsBack(typed, asShown);"]
        self.assertEqual(steps, sorted(steps, key=loading.index))

    def test_who_leaves_the_page_is_asked_by_the_browser(self):
        out = self.ask("""
            let held = 0; const leave = () => handlers.beforeunload({ preventDefault() { held += 1; } });
            page['form-image-details'] = form(IMAGE_FIELDS, {}); leave();      // before any image is open
            open([box('a1')]); leave(); out.nothing = held;
            fields(0).collection_country.value = 'Peru'; leave(); out.typed = held; out.asked = asked.length;
            // A save goes in two halves, one after the other: who leaves in between would lose the second without a word
            held = 0; saveImageDetails(); leave(); await answer(); leave(); out.saving = held; await answer(); leave(); out.saved = held;
            held = 0; state.bboxes.push(box('temp_1', { is_syncing: true })); leave(); out.drawn = held;
        """, "saveImageDetails")
        self.assertEqual(out, {"nothing": 0, "typed": 1, "asked": 0, "saving": 2, "saved": 2, "drawn": 1})

    # ---- the page
    def test_every_way_to_another_image_asks(self):
        callers = {name: re.findall(r"\b(selectImage|goToImage)\(", function(name)) for name in ("renderImageList", "validateAllBoundingBoxes", "goToImage")}
        self.assertEqual(callers, {"renderImageList": ["goToImage"], "validateAllBoundingBoxes": ["goToImage"], "goToImage": ["goToImage", "selectImage"]})
        keys = PAGE[PAGE.index("// [W] or [ArrowUp]"):PAGE.index("// [D] Switch Tabs")]
        self.assertEqual(re.findall(r"\b(selectImage|goToImage)\(", keys), ["goToImage", "goToImage"])
        # Without asking: the address, the same image again (the AI, the lock), and after an image was deleted
        direct = re.findall(r"^.*(?<!function )\bselectImage\(.*$", PAGE, re.M)
        self.assertEqual(len(direct), 6, direct)

    def test_it_calls_the_fields_as_the_forms_do(self):
        names = dict(re.findall(r"(\w+): '([^']+)'", PAGE[PAGE.index("const FIELD_NAMES = {"):PAGE.index("// The forms in which something waits")]))
        sent = re.findall(r"^\s+(\w+): (?:form\.elements|f)\[", function("getRoiPayloadFromForm") + function("detailsInForm"), re.M)
        self.assertEqual(sorted(names), sorted(sent))
        labels = {re.sub(r"<[^>]+>", "", label).strip().lower() for label in re.findall(r"<label\b[^>]*>(.*?)</label>", PAGE, re.S)} | {"aspect"}
        for field, name in names.items():
            with self.subTest(field=field):
                self.assertTrue(any(name.lower() in label for label in labels), name)
