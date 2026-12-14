"""
The AI page: keeping a photo no longer delays the answer.

What keeping needs that does not depend on IBBI-AI's answer (the hash, the checks, the copy without GPS, the
thumbnail) is made in memory while IBBI-AI is answering; when it has answered, only the check for a duplicate, the
files and the database rows are left. And only the species IBBI-AI named are read from the species list. What is
kept, what is stored for it, and what the page is told are as before.
"""
import hashlib
import io
import tempfile
import threading
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import classify_assist, image_pipeline
from beetlesgallery.beetles_app.models import Beetles, ImageAsset, ModelPrediction, Taxon
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_image, make_taxon

SURE = {"box": [100, 50, 300, 250], "score": 0.91, "label": "Xyleborus_affinis", "probs": [0.91, 0.06, 0.03]}
WEAK = {**SURE, "score": 0.1}   # shown on the page, never kept
WAIT = 10   # seconds a test waits for the other thread before it fails (instead of hanging)


def answer(*detections):
    return {"status": "success", "detections": list(detections), "model_used": "ibbi-test",
            "class_names": ["Xyleborus affinis", "Ips typographus", "Unlisted species"]}


def photo(fmt="JPEG", size=(1000, 500), mode="RGB", **save):
    """A picture with detail in it, so a thumbnail made in any other way would not come out the same."""
    base = Image.effect_mandelbrot(size, (-2.2, -1.4, 1.0, 1.4), 60)
    image = Image.merge("RGB", (base, base.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                                base.transpose(Image.Transpose.FLIP_TOP_BOTTOM)))
    if mode != "RGB":
        image = image.convert(mode)
    buffer = io.BytesIO()
    image.save(buffer, fmt, **save)
    return buffer.getvalue()


def exif(orientation=None, gps=False):
    tags = Image.Exif()
    tags[0x010F] = "Camera"
    if orientation:
        tags[0x0112] = orientation
    if gps:
        tags[0x8825] = {1: "N", 2: (1.0, 2.0, 3.0)}   # a made-up place
    return tags


def files_in(folder):
    """{path under the folder: the file's bytes}."""
    root = Path(folder)
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def as_before(image_bytes):
    """What the page stored for these bytes before this change: (the pipeline's answer, {path: bytes})."""
    digest = hashlib.sha256(image_bytes).hexdigest()
    with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
        saved = image_pipeline.write_original_and_thumb96(
            digest, io.BytesIO(classify_assist.without_location(image_bytes)))
        return saved, files_in(folder)


class KeepCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.client.logout()   # the AI page is open to everyone
        make_taxon(valid_species_id="2210", genus="Xyleborus", species="affinis", scientific_name="Xyleborus affinis")
        make_taxon(valid_species_id="1733", genus="Ips", species="typographus", scientific_name="Ips typographus")
        self.photo = photo()
        self.ahead = []

    def classify(self, content=None, detections=(SURE,), ai=None, name="beetle.jpg", after=None, **fields):
        """
        Send a photo to the AI page with IBBI-AI stubbed. ``self.ahead`` gets the photo work that was started ahead
        of the answer (nothing in it: none was). That work is over when this returns, so the test sees what is left.
        """
        upload = SimpleUploadedFile(name, self.photo if content is None else content, content_type="image/jpeg")
        start = classify_assist.prepare_ahead
        self.ahead = []

        def starting(image_bytes):
            self.ahead.append(start(image_bytes))
            return self.ahead[-1]

        ai = ai or (lambda *args, **kwargs: answer(*detections))
        with mock.patch.object(classify_assist, "prepare_ahead", side_effect=starting), \
                mock.patch.object(classify_assist, "call_classifier", side_effect=ai) as self.ai:
            response = self.client.post(reverse("tool_classify"), {"image": upload, **fields})
            if after:
                after()
            for work in self.ahead:
                if work is not None:
                    work.wait()
        return response

    def stored(self):
        return files_in(self.media_root)

    def assertNothingKept(self):
        self.assertEqual(self.stored(), {})
        self.assertFalse(ImageAsset.objects.exists() or Beetles.objects.exists() or ModelPrediction.objects.exists())


class OutcomeTests(KeepCase):
    """What the page is told ("saved") and what is kept are as before."""

    def test_the_words_the_page_reads_are_the_same(self):
        self.assertEqual((classify_assist.SAVED, classify_assist.DUPLICATE, classify_assist.NOT_SAVED,
                          classify_assist.OPTED_OUT), ("saved", "already_on_platform", "not_saved", "opted_out"))

    def test_a_photo_with_a_beetle_is_saved_with_its_boxes(self):
        response = self.classify(detections=(SURE, WEAK))
        self.assertEqual((response.status_code, response.json()["saved"]), (200, "saved"))
        self.assertEqual(len(response.json()["detections"]), 2)   # the page still gets every box
        self.assertEqual(len(self.ahead), 1)                      # made ready ahead of the answer
        asset = ImageAsset.objects.get()
        self.assertEqual((asset.image_sha256, asset.image_size_bytes), (hashlib.sha256(self.photo).hexdigest(), len(self.photo)))
        self.assertEqual((asset.image_institution, asset.is_validated, asset.added_by), ("AI page", False, None))
        self.assertTrue(asset.full_path_at_import.startswith(f"classifier/{asset.image_sha256[:16]}/beetle.jpg"))
        roi = Beetles.objects.get(image_asset=asset)   # the weak box is not kept
        self.assertEqual((roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height), (0.1, 0.1, 0.2, 0.4))
        self.assertEqual((roi.depicts_valid_name_id, roi.bbox_is_validated, roi.bbox_created_by), ("2210", False, None))
        prediction = ModelPrediction.objects.get(roi=roi)
        self.assertEqual((prediction.model_name, prediction.valid_species_id, prediction.confidence),
                         ("annotator:ibbi-test", "2210", 0.91))
        self.assertEqual(prediction.top_k, [{"valid_species_id": "1733", "confidence": 0.06}])

    def test_a_signed_in_person_is_recorded(self):
        self.client.force_login(self.user)
        self.assertEqual(self.classify().json()["saved"], "saved")
        self.assertEqual((ImageAsset.objects.get().added_by, Beetles.objects.get().bbox_created_by), (self.user, self.user))

    def test_a_photo_already_on_the_platform_is_left_alone(self):
        self.assertEqual(self.classify().json()["saved"], "saved")
        before = (self.stored(), ImageAsset.objects.count(), Beetles.objects.count(), ModelPrediction.objects.count())
        self.assertEqual(self.classify().json()["saved"], "already_on_platform")
        self.assertEqual((self.stored(), ImageAsset.objects.count(), Beetles.objects.count(), ModelPrediction.objects.count()), before)

    def test_a_deleted_photo_with_the_same_bytes_is_on_the_platform_too(self):
        ImageAsset.objects.create(full_path_at_import="x", image_sha256=hashlib.sha256(self.photo).hexdigest(), is_deleted=True)
        self.assertEqual(self.classify().json()["saved"], "already_on_platform")
        self.assertEqual((self.stored(), ImageAsset.objects.count(), Beetles.objects.count()), ({}, 1, 0))

    def test_already_on_the_platform_is_looked_up_before_the_image_is_judged(self):
        # as before: the same bytes are "already in the gallery" even when they would not be usable here
        junk = b"not really an image"
        make_image(image_sha256=hashlib.sha256(junk).hexdigest())
        self.assertEqual(self.classify(content=junk).json()["saved"], "already_on_platform")
        with mock.patch.object(classify_assist, "MAX_SUBMISSION_PIXELS", 10):
            self.assertEqual(self.classify().json()["saved"], "not_saved")
            make_image(image_sha256=hashlib.sha256(self.photo).hexdigest())
            self.assertEqual(self.classify().json()["saved"], "already_on_platform")
        self.assertEqual(self.stored(), {})

    def test_opting_out_keeps_nothing_and_no_photo_work_is_done(self):
        response = self.classify(keep_image="0")   # the tick box, and every built-in example
        self.assertEqual((response.json()["saved"], len(response.json()["detections"])), ("opted_out", 1))
        self.assertEqual(self.ahead, [])
        self.assertNothingKept()

    def test_no_beetle_keeps_nothing(self):
        for detections in ((), (WEAK,)):
            response = self.classify(detections=detections)
            self.assertEqual((response.json()["saved"], len(response.json()["detections"])), ("not_saved", len(detections)))
            self.assertEqual(len(self.ahead), 1)   # the photo was made ready, in memory only
            self.assertNothingKept()

    def test_over_the_hourly_limit_keeps_nothing_and_no_photo_work_is_done(self):
        key = "classifier-saves:127.0.0.1"
        cache.set(key, classify_assist.SUBMISSIONS_PER_HOUR - 1, 3600)
        self.assertEqual(self.classify().json()["saved"], "saved")               # the last one this hour
        self.assertEqual(cache.get(key), classify_assist.SUBMISSIONS_PER_HOUR)
        kept = self.stored()
        response = self.classify(content=photo(size=(600, 400)))
        self.assertEqual((response.json()["saved"], len(response.json()["detections"])), ("not_saved", 1))
        self.assertEqual(self.ahead, [])
        self.assertEqual((self.stored(), ImageAsset.objects.count()), (kept, 1))
        self.assertEqual(cache.get(key), classify_assist.SUBMISSIONS_PER_HOUR)   # not counted, not reset

    def test_a_photo_that_is_already_there_does_not_count_against_the_limit(self):
        self.classify()
        self.classify()
        self.assertEqual(cache.get("classifier-saves:127.0.0.1"), 1)

    def test_too_many_bytes_keeps_nothing_and_no_photo_work_is_done(self):
        with mock.patch.object(classify_assist, "MAX_SUBMISSION_BYTES", len(self.photo) - 1):
            response = self.classify()
        self.assertEqual((response.json()["saved"], len(response.json()["detections"])), ("not_saved", 1))
        self.assertEqual(self.ahead, [])
        self.assertNothingKept()

    def test_too_many_pixels_keeps_nothing(self):
        with mock.patch.object(classify_assist, "MAX_SUBMISSION_PIXELS", 1000 * 500 - 1):
            self.assertEqual(self.classify().json()["saved"], "not_saved")
        self.assertEqual(len(self.ahead), 1)   # only the photo itself says how many pixels it has
        self.assertNothingKept()
        with mock.patch.object(classify_assist, "MAX_SUBMISSION_PIXELS", 1000 * 500):
            self.assertEqual(self.classify().json()["saved"], "saved")   # at the limit it is kept

    def test_something_that_is_not_an_image_keeps_nothing_and_the_answer_still_comes(self):
        response = self.classify(content=b"not really an image")
        self.assertEqual((response.status_code, response.json()["saved"], len(response.json()["detections"])), (200, "not_saved", 1))
        self.assertNothingKept()

    def test_an_answer_that_is_not_a_success_keeps_nothing(self):
        response = self.classify(ai=lambda *args, **kwargs: {**answer(SURE), "status": "odd"})
        self.assertEqual(response.json()["saved"], "not_saved")
        self.assertNothingKept()


class OverlapTests(KeepCase):
    """The photo work is done while IBBI-AI is answering, not after."""

    def test_the_photo_is_ready_before_ibbi_ai_answers_and_is_not_made_again(self):
        ready = threading.Event()
        real, overlapped = classify_assist.prepare_submission, []

        def preparing(image_bytes):
            made = real(image_bytes)
            ready.set()
            return made

        def ai(*args, **kwargs):
            # IBBI-AI only "answers" once the photo is ready: with the old order (one after the other) this waits in vain
            overlapped.append(ready.wait(WAIT))
            return answer(SURE)

        with mock.patch.object(classify_assist, "prepare_submission", side_effect=preparing) as prepare:
            response = self.classify(ai=ai)
        self.assertEqual(overlapped, [True])
        self.assertEqual(response.json()["saved"], "saved")
        self.assertEqual(prepare.call_count, 1)
        self.assertEqual(self.stored(), as_before(self.photo)[1])

    def test_the_upload_is_read_once_and_the_same_bytes_go_to_ibbi_ai_and_to_the_photo_work(self):
        with mock.patch.object(classify_assist, "prepare_submission", wraps=classify_assist.prepare_submission) as prepare:
            self.classify()
        self.assertEqual(self.ai.call_args.args[0], self.photo)
        self.assertIs(self.ai.call_args.args[0], prepare.call_args.args[0])

    def test_an_answer_that_comes_first_waits_for_the_photo_work(self):
        answered = threading.Event()
        real, waited = classify_assist.prepare_submission, []

        def preparing(image_bytes):
            waited.append(answered.wait(WAIT))   # the photo work ends after IBBI-AI's answer
            return real(image_bytes)

        def ai(*args, **kwargs):
            answered.set()
            return answer(SURE)

        with mock.patch.object(classify_assist, "prepare_submission", side_effect=preparing):
            response = self.classify(ai=ai)
        self.assertEqual((waited, response.json()["saved"]), ([True], "saved"))
        self.assertEqual(ImageAsset.objects.count(), 1)

    def test_an_answer_without_a_beetle_does_not_wait_for_the_photo_work(self):
        release, finished = threading.Event(), threading.Event()
        real, seen = classify_assist.prepare_submission, []

        def preparing(image_bytes):
            release.wait(WAIT)
            finished.set()
            return real(image_bytes)

        def after():
            seen.append(finished.is_set())   # the answer is back and the photo work is still going
            release.set()

        with mock.patch.object(classify_assist, "prepare_submission", side_effect=preparing):
            response = self.classify(detections=(), after=after)
        self.assertEqual((seen, response.json()["saved"]), ([False], "not_saved"))
        self.assertTrue(finished.is_set())
        self.assertNothingKept()

    def test_nothing_is_stored_before_the_answer(self):
        ready = threading.Event()
        real, on_disk = classify_assist.prepare_submission, []

        def preparing(image_bytes):
            made = real(image_bytes)
            ready.set()
            return made

        def ai(*args, **kwargs):
            ready.wait(WAIT)
            on_disk.append((self.stored(), ImageAsset.objects.count()))   # the photo is ready, and still only in memory
            return answer(SURE)

        with mock.patch.object(classify_assist, "prepare_submission", side_effect=preparing):
            self.assertEqual(self.classify(ai=ai).json()["saved"], "saved")
        self.assertEqual(on_disk, [({}, 0)])
        self.assertEqual(len(self.stored()), 2)


class PixelCapTests(KeepCase):
    """
    Only a photo of at most PREPARED_AHEAD_PIXELS pixels is made ready ahead of the answer. A larger one costs no
    photo work before IBBI-AI has found a beetle in it: it is made ready after the answer, as every photo was before.
    """

    PIXELS = 1000 * 500   # of self.photo

    def send(self, cap, detections=(SURE,)):
        """Send self.photo with this cap: (the answer, the photo work done when IBBI-AI answered, all of it)."""
        prepare = mock.Mock(wraps=classify_assist.prepare_submission)
        self.save = mock.Mock(wraps=classify_assist.save_classifier_submission)
        made_when_answered = []

        def ai(*args, **kwargs):
            made_when_answered.append(prepare.call_count)
            return answer(*detections)

        with mock.patch.object(classify_assist, "PREPARED_AHEAD_PIXELS", cap), \
                mock.patch.object(classify_assist, "prepare_submission", prepare), \
                mock.patch.object(classify_assist, "save_classifier_submission", self.save):
            response = self.classify(ai=ai)
        return response, made_when_answered, prepare.call_count

    def assertKeptAsBefore(self, response):
        saved, files = as_before(self.photo)
        self.assertEqual((response.status_code, response.json()["saved"]), (200, "saved"))
        self.assertEqual(self.stored(), files)
        asset = ImageAsset.objects.get(image_sha256=hashlib.sha256(self.photo).hexdigest())
        self.assertEqual(((asset.image_width, asset.image_height), (asset.thumb_width, asset.thumb_height)),
                         (saved["image_size"], saved["thumb_size"]))
        self.assertEqual(Beetles.objects.filter(image_asset=asset).count(), 1)

    def assertNotReadyAheadAndNotKept(self, response):
        self.assertEqual(self.ahead, [None])
        self.assertEqual((response.status_code, response.json()["saved"], len(response.json()["detections"])),
                         (200, "not_saved", 1))
        self.assertNothingKept()

    def test_a_photo_over_the_cap_is_made_ready_after_the_answer_and_kept_as_before(self):
        response, made_when_answered, made = self.send(self.PIXELS - 1)
        self.assertEqual((self.ahead, made_when_answered), ([None], [0]))   # no photo work until IBBI-AI has answered
        self.assertIsNone(self.save.call_args.args[4])                      # kept the way it was before: nothing ready
        self.assertEqual(made, 1)
        self.assertKeptAsBefore(response)

    def test_a_photo_over_the_cap_without_a_beetle_costs_no_photo_work(self):
        response, _, made = self.send(self.PIXELS - 1, detections=())
        self.assertEqual((self.ahead, response.json()["saved"], made), ([None], "not_saved", 0))
        self.assertFalse(self.save.called)
        self.assertNothingKept()

    def test_a_photo_at_the_cap_is_made_ready_ahead_like_any_other(self):
        response, _, made = self.send(self.PIXELS)
        self.assertIsInstance(self.ahead[0], classify_assist.PreparedAhead)
        self.assertEqual(self.save.call_args.args[4]["sha256"], hashlib.sha256(self.photo).hexdigest())   # ready ahead
        self.assertEqual(made, 1)   # and not made again
        self.assertKeptAsBefore(response)

    def test_the_cap_is_over_what_the_page_sends_and_under_what_is_kept(self):
        # the page shrinks a photo to 2048 px on its longest side before it sends it (tool_classify.html)
        self.assertGreaterEqual(classify_assist.PREPARED_AHEAD_PIXELS, 2048 * 2048)
        self.assertLess(classify_assist.PREPARED_AHEAD_PIXELS, classify_assist.MAX_SUBMISSION_PIXELS)

    def test_a_file_that_is_not_an_image_is_not_made_ready_ahead(self):
        self.assertNotReadyAheadAndNotKept(self.classify(content=b"not really an image"))

    def test_a_header_read_that_raises_never_fails_the_classification(self):
        with mock.patch.object(Image, "open", side_effect=RuntimeError("odd")):
            response = self.classify()
        self.assertNotReadyAheadAndNotKept(response)


class NeverInTheWayTests(KeepCase):
    """Keeping can never fail the classification: what goes wrong is logged and the photo is just not kept."""

    def assertAnswered(self, response, saved):
        self.assertEqual((response.status_code, response.json()["status"], len(response.json()["detections"]),
                          response.json()["saved"]), (200, "success", 1, saved))

    def test_photo_work_that_raises(self):
        with mock.patch.object(image_pipeline, "prepare_original_and_thumb96", side_effect=OSError("no memory")), \
                self.assertLogs("beetlesgallery.beetles_app.views", level="ERROR") as log:
            response = self.classify()
        self.assertAnswered(response, "not_saved")
        self.assertIn("Could not keep the image", log.output[0])
        self.assertNothingKept()

    def test_storing_that_raises(self):
        with mock.patch.object(image_pipeline, "store_prepared", side_effect=OSError("disk full")), \
                self.assertLogs("beetlesgallery.beetles_app.views", level="ERROR"):
            response = self.classify()
        self.assertAnswered(response, "not_saved")
        self.assertNothingKept()

    def test_a_thread_that_fails_is_made_up_for_after_the_answer(self):
        made = classify_assist.prepare_submission(self.photo)
        with mock.patch.object(classify_assist, "prepare_submission", side_effect=[RuntimeError("in the thread"), made]) as prepare:
            response = self.classify()
        self.assertAnswered(response, "saved")
        self.assertEqual(prepare.call_count, 2)
        self.assertEqual(self.stored(), as_before(self.photo)[1])

    def test_a_thread_that_cannot_start(self):
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), \
                self.assertLogs("beetlesgallery.beetles_app.views", level="ERROR") as log:
            response = self.classify()
        self.assertAnswered(response, "saved")   # made ready after the answer instead
        self.assertIn("Could not start", log.output[0])
        self.assertEqual(self.ahead, [])
        self.assertEveryPlaceIsFree()

    def assertEveryPlaceIsFree(self):
        taken = [classify_assist._ahead.acquire(timeout=WAIT) for _ in range(classify_assist.PREPARED_AHEAD)]
        for _ in range(sum(taken)):
            classify_assist._ahead.release()
        self.assertEqual(taken, [True] * classify_assist.PREPARED_AHEAD)

    def test_places_are_given_back(self):
        for detections in ((SURE,), ()):
            self.classify(detections=detections)
        self.classify(ai=mock.Mock(side_effect=classify_assist.ClassifyError("failed")))
        self.assertEveryPlaceIsFree()

    def test_when_every_place_is_taken_the_photo_is_made_ready_after_the_answer(self):
        for _ in range(classify_assist.PREPARED_AHEAD):
            self.assertTrue(classify_assist._ahead.acquire(timeout=WAIT))
        try:
            response = self.classify()
        finally:
            for _ in range(classify_assist.PREPARED_AHEAD):
                classify_assist._ahead.release()
        self.assertEqual(self.ahead, [None])
        self.assertAnswered(response, "saved")
        self.assertEqual(self.stored(), as_before(self.photo)[1])

    def test_a_failing_ibbi_ai_leaves_nothing_behind(self):
        for error, waking in ((classify_assist.ClassifyTimeout(), True), (classify_assist.ClassifyError("unreachable"), False)):
            response = self.classify(ai=mock.Mock(side_effect=error))
            self.assertEqual((response.status_code, response.json()["status"]), (502, "error"))
            self.assertEqual(response.json().get("waking", False), waking)
            self.assertEqual(len(self.ahead), 1)
            self.assertNothingKept()


class StoredPhotoTests(KeepCase):
    """The original, the thumbnail, the sizes and the boxes are what they were before, for the same photo."""

    def assertKeptAsBefore(self, content, name="beetle.jpg"):
        saved, files = as_before(content)
        self.assertEqual(self.classify(content=content, name=name).json()["saved"], "saved")
        self.assertEqual(self.stored(), files)
        asset = ImageAsset.objects.get(image_sha256=hashlib.sha256(content).hexdigest())
        self.assertEqual((asset.image_file.name, asset.thumb_small.name), (saved["original_path"], saved["thumb_path"]))
        self.assertEqual(((asset.image_width, asset.image_height), (asset.thumb_width, asset.thumb_height)),
                         (saved["image_size"], saved["thumb_size"]))
        self.assertEqual(asset.image_size_bytes, len(content))   # the size as it was sent
        width, height = saved["image_size"]
        roi = Beetles.objects.get(image_asset=asset)
        self.assertEqual((roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height),
                         classify_assist.to_fractions(SURE["box"], width, height))
        return asset, saved

    def test_a_jpeg(self):
        asset, saved = self.assertKeptAsBefore(self.photo)
        self.assertEqual((saved["image_size"], saved["thumb_size"]), ((1000, 500), (96, 48)))
        self.assertTrue(asset.image_file.name.endswith(".jpg") and asset.thumb_small.name.endswith("_96.webp"))
        with asset.image_file.open("rb") as stored:
            self.assertEqual(stored.read(), self.photo)   # the bytes as sent

    def test_a_png_with_transparency(self):
        asset, _ = self.assertKeptAsBefore(photo("PNG", mode="RGBA"), name="beetle.png")
        self.assertTrue(asset.image_file.name.endswith(".png"))

    def test_a_photo_taken_on_its_side(self):
        _, saved = self.assertKeptAsBefore(photo(exif=exif(orientation=6)))
        self.assertEqual((saved["image_size"], saved["thumb_size"]), ((500, 1000), (48, 96)))   # turned upright

    def test_a_tiff_gets_its_display_jpeg(self):
        asset, _ = self.assertKeptAsBefore(photo("TIFF"), name="beetle.tif")
        self.assertEqual(sorted(path.split("/")[0] for path in self.stored()), ["display", "originals", "thumbnails"])
        self.assertTrue(asset.image_file.name.endswith(".tiff"))

    def test_gps_is_removed_from_the_copy_we_keep(self):
        sent = photo(exif=exif(gps=True))
        self.assertIn(0x8825, Image.open(io.BytesIO(sent)).getexif())
        asset, _ = self.assertKeptAsBefore(sent)
        with asset.image_file.open("rb") as stored:
            kept = stored.read()
        self.assertNotEqual(kept, sent)
        tags = Image.open(io.BytesIO(kept)).getexif()
        self.assertNotIn(0x8825, tags)
        self.assertEqual(tags.get(0x010F), "Camera")   # the rest of the EXIF stays
        for path, content in self.stored().items():
            self.assertNotIn(0x8825, Image.open(io.BytesIO(content)).getexif(), path)
        self.assertEqual(asset.image_sha256, hashlib.sha256(sent).hexdigest())   # known by the bytes as sent

    def test_gps_is_removed_when_the_photo_is_made_ready_after_the_answer_too(self):
        sent = photo(exif=exif(gps=True))
        self.assertEqual(classify_assist.save_classifier_submission(sent, "beetle.jpg", answer(SURE)), "saved")
        self.assertEqual(self.stored(), as_before(sent)[1])
        with ImageAsset.objects.get().image_file.open("rb") as stored:
            self.assertNotIn(0x8825, Image.open(stored).getexif())


class PipelineTests(KeepCase):
    """prepare_original_and_thumb96 + store_prepared give what write_original_and_thumb96 gives, in two steps."""

    PHOTOS = {
        "jpeg": lambda: photo(),
        "jpeg on its side": lambda: photo(exif=exif(orientation=6)),
        "jpeg upside down": lambda: photo(exif=exif(orientation=3)),
        "grey jpeg": lambda: photo(mode="L"),
        "cmyk jpeg": lambda: photo(mode="CMYK"),
        "png": lambda: photo("PNG"),
        "png with transparency": lambda: photo("PNG", mode="RGBA"),
        "png with a palette": lambda: photo("PNG", mode="P"),
        "grey png with transparency": lambda: photo("PNG", mode="LA"),
        "tiff": lambda: photo("TIFF"),
        "grey tiff": lambda: photo("TIFF", mode="L"),
        "webp": lambda: photo("WEBP"),
        "gif": lambda: photo("GIF", mode="P"),
        "bmp": lambda: photo("BMP"),
        "tall": lambda: photo(size=(300, 900)),
        "tiny": lambda: photo(size=(50, 40)),
    }

    def test_the_same_files_and_sizes_for_every_kind_of_photo(self):
        for kind, make in self.PHOTOS.items():
            with self.subTest(kind=kind):
                data = make()
                digest = hashlib.sha256(data).hexdigest()
                with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
                    one_step = image_pipeline.write_original_and_thumb96(digest, io.BytesIO(data))
                    expected = files_in(folder)
                with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
                    prepared = image_pipeline.prepare_original_and_thumb96(digest, data)
                    self.assertEqual(files_in(folder), {})   # made in memory: nothing is stored yet
                    two_steps = image_pipeline.store_prepared(prepared)
                    self.assertEqual(files_in(folder), expected)
                self.assertEqual(two_steps, one_step)
                self.assertEqual(prepared["files"], expected)

    def test_a_file_that_is_already_there_is_kept(self):
        digest = hashlib.sha256(self.photo).hexdigest()
        prepared = image_pipeline.prepare_original_and_thumb96(digest, self.photo)
        there = Path(self.media_root) / prepared["original_path"]
        there.parent.mkdir(parents=True)
        there.write_bytes(b"the platform's copy")
        image_pipeline.store_prepared(prepared)
        self.assertEqual(there.read_bytes(), b"the platform's copy")
        self.assertEqual(sorted(self.stored()), sorted(prepared["files"]))   # no second copy under another name

    def test_a_photo_that_cannot_be_read_stores_nothing(self):
        cut = self.photo[:len(self.photo) // 2]   # passes the quick check, fails when it is read in full
        with self.assertRaises(OSError):
            image_pipeline.prepare_original_and_thumb96("ab" * 32, cut)
        made = classify_assist.prepare_submission(cut)
        self.assertEqual((made["sha256"], made["photo"]), (hashlib.sha256(cut).hexdigest(), None))
        self.assertIsInstance(made["error"], OSError)
        with self.assertLogs("beetlesgallery.beetles_app.views", level="ERROR"):
            response = self.classify(content=cut)
        self.assertEqual((response.status_code, response.json()["saved"]), (200, "not_saved"))
        self.assertNothingKept()


class SpeciesNamesTests(KeepCase):
    """Only the species IBBI-AI named are read from the species list, and they are matched as before."""

    def old_names(self):
        return {classify_assist._norm(t.scientific_name): t for t in Taxon.objects.exclude(scientific_name__isnull=True)}

    def test_the_names_are_matched_as_before(self):
        make_taxon(valid_species_id="9001", scientific_name="Ips  typographus")       # the same name, once more
        make_taxon(valid_species_id="9002", scientific_name="Hylesinus_varius")
        make_taxon(valid_species_id="9003", scientific_name="")
        Taxon.objects.filter(pk=make_taxon(valid_species_id="9004").pk).update(scientific_name=None)
        result = answer(
            {**SURE, "label": " xyleborus_AFFINIS "},
            {**SURE, "species": "Ips typographus", "candidates": [{"name": "Hylesinus varius", "prob": 0.2},
                                                                  {"name": "Not in the list", "prob": 0.1}]},
            {**SURE, "label": None},
        )
        old = self.old_names()
        names = classify_assist._Suggestions(result, None).names
        wanted = {classify_assist._norm(name) for name in classify_assist._names_in(result)}
        self.assertEqual(wanted, {"xyleborus affinis", "ips typographus", "hylesinus varius", "not in the list",
                                  "unlisted species", ""})
        self.assertEqual({key: taxon.pk for key, taxon in names.items()},
                         {key: old[key].pk for key in wanted if key in old})
        self.assertEqual(sorted(names), ["", "hylesinus varius", "ips typographus", "xyleborus affinis"])

    def test_the_whole_species_list_is_not_read_as_objects(self):
        for n in range(30):
            make_taxon(scientific_name=f"Genus species{n}")
        with self.assertNumQueries(3):   # every name's id, the taxa IBBI-AI named, the ranks
            suggestions = classify_assist._Suggestions(answer(SURE), None)
        self.assertEqual(sorted(suggestions.names), ["ips typographus", "xyleborus affinis"])

    def test_a_box_is_named_and_gets_its_runners_up_as_before(self):
        result = answer({**SURE, "label": "IPS_typographus", "candidates": [
            {"name": "Ips typographus", "prob": 0.7}, {"name": "xyleborus affinis", "prob": 0.2},
            {"name": "Unlisted species", "prob": 0.1}]})
        self.assertEqual(self.classify(ai=lambda *args, **kwargs: result).json()["saved"], "saved")
        prediction = ModelPrediction.objects.get()
        self.assertEqual((prediction.valid_species_id, prediction.taxon.scientific_name), ("1733", "Ips typographus"))
        self.assertEqual(prediction.top_k, [{"valid_species_id": "2210", "confidence": 0.2}])
        self.assertEqual(Beetles.objects.get().depicts_valid_name_id, "1733")
