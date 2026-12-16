"""
The whole photo goes through every photo of the specimen by default (#601), in play and from the review; each photo
shows its thumbnail first and its box only once that photo is on screen.
"""
from django.urls import reverse

from beetlesgallery.beetles_app import game_levels
from beetlesgallery.beetles_app.game_views import _item_payload
from beetlesgallery.beetles_app.models import GamePreference, GameRound
from beetlesgallery.beetles_app.test_game import AFFINIS
from beetlesgallery.beetles_app.test_game_answer_review import ReviewCase
from beetlesgallery.beetles_app.testing import make_beetle, make_image


class GalleryDataTests(ReviewCase):
    def photo(self, specimen, thumb="", **fields):
        image = make_image(image_file="originals/aa/bb/test.jpg", thumb_small=thumb)
        return make_beetle(image=image, taxon=self.t_affinis, bbox="validated", depicts_specimen=specimen, **fields)

    def unlock(self):
        GamePreference.objects.create(player=self.user, granted_perks=[game_levels.SPECIMEN_PHOTOS])

    def test_the_feed_gives_each_photo_its_thumbnail(self):
        main = self.photo("UF-1", thumb="thumbnails/aa/bb/main_96.webp")
        self.photo("UF-1", thumb="thumbnails/aa/bb/side_96.webp", aspect="lateral")
        self.unlock()
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[{"a": str(main.id), "b": None, "check": True}])
        image = _item_payload(rnd, 0)["images"][0]
        self.assertTrue(image["thumb"].endswith("main_96.webp"))
        self.assertTrue(image["photos"][0]["thumb"].endswith("side_96.webp"))

    def test_no_thumbnail_is_an_empty_string(self):
        main = self.photo("")
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[{"a": str(main.id), "b": None, "check": True}])
        self.assertEqual(_item_payload(rnd, 0)["images"][0]["thumb"], "")

    def test_the_review_lists_the_specimen_s_other_photos_once_unlocked(self):
        main = self.photo("UF-2", thumb="thumbnails/aa/bb/m_96.webp")
        self.photo("UF-2", aspect="lateral")
        image, = self.classify(main, AFFINIS)["images"]
        self.assertTrue(image["thumb"].endswith("m_96.webp"))
        self.assertNotIn("photos", image)   # still locked
        self.unlock()
        image, = self.classify(main, AFFINIS)["images"]
        self.assertEqual([p["aspect"] for p in image["photos"]], ["lateral"])

    def test_each_specimen_photo_carries_its_own_ai_id_in_naming_and_similarity_reviews(self):
        self.unlock()
        img_a1 = make_image(image_file="originals/aa/bb/a1.jpg")
        roi_a1 = make_beetle(image=img_a1, taxon=None, bbox="unvalidated", depicts_specimen="SPEC-AI-1", aspect="dorsal")
        img_a2 = make_image(image_file="originals/aa/bb/a2.jpg")
        roi_a2 = make_beetle(image=img_a2, taxon=None, bbox="unvalidated", depicts_specimen="SPEC-AI-1", aspect="lateral")
        self.predict(roi_a1, self.t_affinis, 0.91)
        self.predict(roi_a2, self.t_ferr, 0.64)

        # 1. Naming review: primary photo carries roi_a1's AI ID, secondary photo carries roi_a2's own AI ID
        naming = self.classify(roi_a1, AFFINIS)
        primary_sp = next(r for r in naming["beetles"][0]["ranks"] if r["rank"] == "species")
        other_photo = naming["images"][0]["photos"][0]
        other_sp = next(r for r in other_photo["beetle"]["ranks"] if r["rank"] == "species")
        self.assertEqual((primary_sp["name"], primary_sp["sure"]), ("Xyleborus affinis", 91))
        self.assertEqual((other_sp["name"], other_sp["sure"]), ("Xyleborus ferrugineus", 64))

        # 2. Similarity review: both sides carry their own per-photo AI IDs for their additional specimen photos
        partner = self.photo("SPEC-PARTNER-1", aspect="dorsal")
        self.photo("SPEC-PARTNER-1", aspect="frontal")
        sim = self.answer({"a": str(roi_a1.id), "b": str(partner.id), "check": False, "mode": "pair"}, {"pair_answer": "genus"})
        side_a_img = next(im for im in sim["images"] if im["aspect"] == "dorsal" and any(p["aspect"] == "lateral" for p in im.get("photos", [])))
        sim_other_sp = next(r for r in side_a_img["photos"][0]["beetle"]["ranks"] if r["rank"] == "species")
        self.assertEqual((sim_other_sp["name"], sim_other_sp["sure"]), ("Xyleborus ferrugineus", 64))

        # 3. Skipped answers never leak names onto secondary specimen photos
        skipped = self.classify(roi_a1, {"skipped": True})
        self.assertNotIn("beetle", skipped["images"][0]["photos"][0])


class PageTests(ReviewCase):
    def page(self):
        self.client.force_login(self.user)
        return self.client.get(reverse("game_play", args=["mixed"])).content.decode()

    def test_every_photo_by_default_with_a_counter(self):
        page = self.page()
        self.assertIn("gallery = photos || galleryOf(own);", page)
        self.assertIn("function galleryOf(im)", page)
        self.assertIn('"Photo " + (galleryAt + 1) + " of " + gallery.length', page)
        self.assertIn("showLightboxNames(gallery[galleryAt]);", page)

    def test_metric_labels_on_tiles_and_hud(self):
        page = self.page()
        self.assertIn('"Image "), "#" + (i + 1)', page)
        self.assertIn('+ " pts"', page)
        self.assertIn('"Level " + chip.level', page)
        self.assertIn('combo + " in a row"', page)
        self.assertIn('(view.votes === 1 ? " vote" : " votes")', page)

    def test_the_box_waits_for_its_photo_and_the_thumbnail_comes_first(self):
        page = self.page()
        self.assertIn('b.classList.add("hidden");', page)
        self.assertIn('b.classList.remove("hidden");', page)
        self.assertIn("if (p.thumb) loadImage(p.thumb).then(soft, () => {});", page)
        self.assertIn("#lightbox-box.hidden { display: none; }", page)
