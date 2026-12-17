"""
Owner: a photo's Flag brings up the reasons right next to it, without opening the whole photo first; one menu for every
Flag (the photos in play, the grid tiles, the whole photo, and the keys PageDown / R). The recap's way out says "Exit".
"""
from django.urls import reverse

from beetlesgallery.beetles_app.game_views import FEED_REPORT_REASONS
from beetlesgallery.beetles_app.test_game import GameCase


class FlagMenuCase(GameCase):
    def page(self, mode="mixed"):
        self.client.force_login(self.user)
        self.unlock_mode(mode)
        return self.client.get(reverse("game_play", args=[mode])).content.decode()

    @staticmethod
    def between(page, start, end):
        at = page.index(start)
        return page[at:page.index(end, at)]


class FlagMenuTests(FlagMenuCase):
    def test_one_canonical_dialog_outside_the_whole_photo(self):
        page = self.page()
        lightbox = self.between(page, '<div id="lightbox"', 'id="flag-roi-dialog"')
        self.assertNotIn('id="flag-roi-dialog"', lightbox)   # outside the whole photo, promoted to top layer
        dialog = self.between(page, '<dialog\n  id="flag-roi-dialog"', "</dialog>")
        self.assertIn('data-testid="flag-roi-dialog"', dialog)
        for value, _label in FEED_REPORT_REASONS:
            self.assertIn(f'data-reason="{value}"', dialog)
        self.assertIn('data-report-url="' + reverse("game_report_item") + '"', page)   # the same endpoint

    def test_a_photos_flag_opens_the_modal_and_not_the_whole_photo(self):
        page = self.page()
        chips = self.between(page, 'report.className = "report-chip";', "cell.appendChild(report);")
        self.assertIn("openReportMenu(report, { image: i, photo: 0, review: reviewWhere() }, true);", chips)
        self.assertNotIn("openLightbox", chips)

    def test_the_report_is_sent_as_before_for_the_photo_the_modal_was_opened_for(self):
        page = self.page()
        send = self.between(page, "function openReportMenu(anchor, target, toggle)", "function openLightboxReport")
        self.assertIn("window.FlagRoiModal.open({", send)
        self.assertIn("round: target.review.round, index: target.review.index, image: target.image, photo: target.photo", send)
        self.assertIn("includeWrongName: true", send)
        self.assertIn("includeWrongName: false", send)
        self.assertIn("flagTile(target.image);", send)                            # a grid carries on without it
        self.assertIn("send(Object.assign({ skipped: true, reported: true }", send)

    def test_the_whole_photos_flag_and_the_keys_use_the_same_modal(self):
        page = self.page()
        self.assertIn('$("report-cog").addEventListener("click", (e) => { e.stopPropagation(); openLightboxReport(true); });', page)
        self.assertIn("{ image: lightboxImage, photo: galleryAt, review: lightboxReview }", page)
        self.assertIn('else if (is("report", key)) openLightboxReport(true);', page)
        self.assertIn('const chip = pressed === "report" ? $("report-chip-" + at) : null;', page)
        self.assertIn('openReportMenu(chip, { image: at, photo: 0, review: reviewWhere() }, true);', page)
        self.assertIn('if (pressed === "report") openLightboxReport(false);', page)   # its Flag hidden: the whole photo

    def test_esc_closes_the_modal_before_exiting(self):
        page = self.page()
        self.assertIn('if (flagModalOpen()) { closeReportMenu(); return; }', page)
        self.assertIn('static/js/flag_roi_modal.js', page)

    def test_every_mode_has_the_flags(self):
        for mode in ("mixed", "classify", "pair", "odd", "select"):
            with self.subTest(mode=mode):
                page = self.page(mode)
                self.assertIn('id="flag-roi-dialog"', page)
                self.assertIn("function openReportMenu(anchor, target, toggle)", page)


class RecapExitTests(FlagMenuCase):
    def test_the_recaps_way_home_says_exit(self):
        page = self.page()
        self.assertIn(f'<a href="{reverse("game_home")}" id="recap-home" class="btn-primary" data-testid="recap-home">Exit</a>', page)
        recap = self.between(page, '<dialog', '</dialog>')
        self.assertNotIn(" home</a>", recap)
