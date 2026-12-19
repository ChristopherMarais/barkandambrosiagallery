"""
"Generate AI recommendation" on the annotation page: ask IBBI-AI for boxes and species, and add them as new ROIs.

The new ROIs are never validated: a person does that. A box that overlaps an existing ROI of the image adds no new
ROI, so running it twice, or on an image that already has boxes, adds only what is new; the existing ROI gets the
AI's name as a suggestion if it has none from that model or a better one yet (its name, tier and box stay as they
are). Each proposed species is kept as a ModelPrediction, so the model's confidence and runners-up are not lost. Only
the best model's suggestion is shown (ibbi_models.MODEL_PREFERENCE), so a worse model's is never added next to it.

A new ROI gets the same metadata as one drawn with the mouse (see roi_defaults.py): the first box fills the image's
box-less template ROI if it has one, and every other box copies the specimen and collection details (aspect, country,
sex, notes...) of the ROI that was most recently updated. The species is the model's; a copied species is never kept
for a box the model labelled differently or not at all.

The AI page uses the same code: a photo kept from it gets its ROIs here, and a photo already in the gallery (opened
from its specimen page) only gets suggestions on its ROIs that have none as good yet (attach_suggestions).
"""
import datetime
import re
import threading

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import roi_defaults
from .bbox_rules import TOLERANCE
from .models import Beetles, ModelPrediction, RoiDifficulty, Taxon

from beetlesgallery.tools import ibbi_models  # the models on offer (one list for the service and the site)

ARCHITECTURES = tuple(ibbi_models.MODELS) + tuple(ibbi_models.LEGACY)
SAME_BOX_IOU = 0.5
# IBBI-AI's suggestions are ModelPredictions named "annotator:<model key>", from the annotation page and the AI page
# alike, so the game's trust in a model (game_reference) counts every run of it. A photo's institution and added_by
# say where it came from.
MODEL_PREFIX = "annotator:"
AI_PAGE_INSTITUTION = "AI page"   # ImageAsset.image_institution of a photo kept from the AI page


class ClassifyError(Exception):
    """A problem to show the annotator; nothing was added. ``code`` says which (a key of MESSAGES); the exception's
    own text is for the server log only, and pages show user_message(error) instead."""

    code = "failed"

    def __init__(self, code=None, detail=""):
        self.code = code or self.code
        super().__init__(f"{self.code}: {detail}" if detail else self.code)


class ClassifyTimeout(ClassifyError):
    """The service took too long: usually the model is starting up, so trying again in a minute helps."""

    code = "timeout"


TIMEOUT_MESSAGE = "IBBI-AI is waking up. Please try again in a minute."
# What the annotator reads for each ClassifyError code. Fixed texts: nothing of an exception reaches the browser.
MESSAGES = {
    "unknown_model": "Unknown model.",
    "timeout": TIMEOUT_MESSAGE,
    "unreachable": "The AI service could not be reached. Please try again later.",
    "service_error": "The AI service returned an error. Please try again later.",
    "unreadable": "The AI service sent an answer that could not be read.",
    "failed": "The AI service could not process this image.",
}


def user_message(error):
    """The fixed text to show for a ClassifyError."""
    return MESSAGES.get(error.code, MESSAGES["failed"])
# How long to wait for IBBI-AI's answer. Cloudflare gives up on a request after 100 s and shows the browser an HTML
# error page instead of our JSON, so the site stops waiting first and says the model is waking up. The service keeps
# starting meanwhile, so the next try finds it ready.
CONNECT_SECONDS, ANSWER_SECONDS = 10, 85
WARM_SECONDS = 240   # at most one warm-up per model in this long (the service sleeps after 5 idle minutes)
# The AI page asks IBBI-AI for every box it finds down to the lowest threshold, so its slider shows and hides boxes in
# the browser without asking again. What it keeps for the gallery is only the boxes at KEEP_THRESHOLD or more, wherever
# the slider is: a weak box would only make work for the experts who check it.
LOWEST_THRESHOLD = 0.05
KEEP_THRESHOLD = 0.25


def outranked(model_name, other_names):
    """True when one of ``other_names`` is a better model than ``model_name`` (ibbi_models.MODEL_PREFERENCE)."""
    rank = ibbi_models.preference(model_name)
    return any(ibbi_models.preference(name) < rank for name in other_names)


def iou(a, b):
    """Overlap of two boxes given as (x, y, width, height)."""
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    w = min(ax2, bx2) - max(a[0], b[0])
    h = min(ay2, by2) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / (a[2] * a[3] + b[2] * b[3] - inter)


def to_fractions(pixel_box, width, height):
    """(x1, y1, x2, y2) in pixels to (x, y, w, h) fractions clamped to the image, or None if it is empty."""
    x1, y1, x2, y2 = (float(v) for v in pixel_box)
    x1, x2 = max(0.0, min(x1, x2) / width), min(1.0, max(x1, x2) / width)
    y1, y2 = max(0.0, min(y1, y2) / height), min(1.0, max(y1, y2) / height)
    if x2 - x1 <= TOLERANCE or y2 - y1 <= TOLERANCE:
        return None
    return tuple(round(v, 6) for v in (x1, y1, x2 - x1, y2 - y1))


def _norm(name):
    return re.sub(r"\s+", " ", str(name or "").replace("_", " ")).strip().lower()


_EXIF_ORIENTATION_TAG = 0x0112
_EXIF_SWAP_ORIENTATIONS = frozenset({5, 6, 7, 8})
_EXIF_ROTATE_ORIENTATIONS = frozenset({2, 3, 4, 5, 6, 7, 8})


def _exif_orientation(img):
    """Return the integer EXIF orientation tag (1-8) for an open PIL Image, or None."""
    try:
        raw = img.getexif().get(_EXIF_ORIENTATION_TAG)
        return int(raw) if raw is not None else None
    except Exception:
        return None


def upright_image_size(image_bytes):
    """
    Return the upright (width, height) of ``image_bytes`` after accounting for EXIF orientation,
    without decoding full pixel data. Returns ``(None, None)`` if the bytes cannot be inspected.
    """
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
            if _exif_orientation(img) in _EXIF_SWAP_ORIENTATIONS:
                return height, width
            return width, height
    except Exception:
        return None, None


def normalize_exif_orientation(image_bytes, filename="image.jpg", content_type="image/jpeg"):
    """
    Ensure ``image_bytes`` are physically upright before sending them to IBBI-AI.

    Images without an EXIF rotation tag (or Orientation=1) are returned untouched with zero
    re-encoding. Images with EXIF Orientation 2..8 are transposed upright and re-encoded as a
    clean JPEG with no rotation tag so IBBI-AI's pixel boxes always match upright browser and
    gallery coordinates.

    Returns ``(bytes_to_send, filename, content_type, upright_width, upright_height)``.
    """
    import io
    import os

    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            orientation = _exif_orientation(img)
            if orientation not in _EXIF_ROTATE_ORIENTATIONS:
                return image_bytes, filename, content_type, img.width, img.height
            transposed = ImageOps.exif_transpose(img)
            if transposed.mode != "RGB":
                transposed = transposed.convert("RGB")
            out = io.BytesIO()
            transposed.save(out, format="JPEG", quality=95)
            stem, ext = os.path.splitext(filename or "image.jpg")
            out_name = filename if ext.lower() in (".jpg", ".jpeg") else f"{stem or 'image'}.jpg"
            return out.getvalue(), out_name, "image/jpeg", transposed.width, transposed.height
    except Exception:
        w, h = upright_image_size(image_bytes)
        return image_bytes, filename, content_type, w, h


def _positive_image_size(data):
    """Return ``(int(w), int(h))`` if ``data`` carries positive numeric image_width/image_height."""
    if not isinstance(data, dict):
        return None, None
    w, h = data.get("image_width"), data.get("image_height")
    if isinstance(w, bool) or isinstance(h, bool):
        return None, None
    try:
        wi, hi = int(round(float(w))), int(round(float(h)))
    except (TypeError, ValueError):
        return None, None
    return (wi, hi) if wi > 0 and hi > 0 else (None, None)


def call_classifier(image_bytes, filename, content_type, architecture, box_threshold):
    """The Modal service's answer for one image, or ClassifyError."""
    architecture = ibbi_models.resolve(architecture)
    if architecture is None:
        raise ClassifyError("unknown_model", repr(architecture))
    send_bytes, send_name, send_type, upright_w, upright_h = normalize_exif_orientation(
        image_bytes, filename, content_type
    )
    try:
        response = requests.post(
            settings.MODAL_API_URL, data={"architecture": architecture, "box_threshold": box_threshold},
            files={"image": (send_name, send_bytes, send_type)}, timeout=(CONNECT_SECONDS, ANSWER_SECONDS),
        )
    except requests.exceptions.Timeout:
        raise ClassifyTimeout()
    except requests.exceptions.RequestException as exc:
        raise ClassifyError("unreachable", type(exc).__name__)
    if response.status_code != 200:
        raise ClassifyError("service_error", f"HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise ClassifyError("unreadable")
    if not isinstance(data, dict) or data.get("status") != "success":
        raise ClassifyError("failed", str(data.get("message", ""))[:200] if isinstance(data, dict) else "")
    rw, rh = _positive_image_size(data)
    if not (rw and rh) and upright_w and upright_h:
        data["image_width"], data["image_height"] = upright_w, upright_h
    return data


def keepable(result):
    """The detections in ``result`` sure enough to keep (box score at KEEP_THRESHOLD or more)."""
    return [det for det in result.get("detections") or [] if float(det.get("score") or 0) >= KEEP_THRESHOLD]


def _tiny_photo():
    """A small blank JPEG: enough for the service to start and load a model, and quick to send."""
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buffer, "JPEG")
    return buffer.getvalue()


def _warm(architecture):
    try:
        requests.post(settings.MODAL_API_URL, data={"architecture": architecture, "box_threshold": 0.25},
                      files={"image": ("warm-up.jpg", _tiny_photo(), "image/jpeg")}, timeout=(CONNECT_SECONDS, 300))
    except requests.exceptions.RequestException:
        pass   # only a head start: the visitor's own request reports any problem


def warm_up(architecture):
    """
    Wake IBBI-AI and load ``architecture`` in the background when the AI page opens, so the visitor's photo usually
    finds it ready. At most once per model every WARM_SECONDS for the whole site. True when one was started.
    """
    from django.core.cache import cache

    architecture = ibbi_models.resolve(architecture) or ibbi_models.DEFAULT
    if not cache.add(f"ibbi-warm:{architecture}", 1, WARM_SECONDS):
        return False
    threading.Thread(target=_warm, args=(architecture,), daemon=True, name="ibbi-warm").start()
    return True


def known_rank_names():
    """{rank: {lower-cased name: name as in the species list}} for subfamily, tribe and genus."""
    known = {rank: {} for rank in ("subfamily", "tribe", "genus")}
    for values in Taxon.objects.values_list(*known):
        for rank, value in zip(known, values):
            if value:
                known[rank].setdefault(value.lower(), value)
    return known


def rank_confidence(levels, known):
    """What a hierarchical classifier said above the species, as ModelPrediction.rank_confidence."""
    out = {}
    for rank, names in known.items():
        level = (levels or {}).get(rank) or {}
        name = names.get(_norm(level.get("taxon")))
        if name:
            out[rank] = {"value": name, "confidence": round(min(1.0, max(0.0, float(level.get("prob") or 0))), 4)}
    return out


def readable_model_name(model_name):
    """What people see for a prediction's model: "IBBI-AI · DINOv3" for IBBI-AI's runs; any other model as named."""
    if not (model_name or "").startswith(MODEL_PREFIX):
        return model_name
    key = model_name[len(MODEL_PREFIX):]
    spec = ibbi_models.MODELS.get(ibbi_models.resolve(key))
    return f"IBBI-AI · {spec['label'] if spec else key}"


def _image_size(asset, result=None):
    width, height = _positive_image_size(result)
    if width and height:
        return width, height
    width, height = asset.image_width, asset.image_height
    if not (width and height):
        from PIL import Image
        with asset.image_file.open("rb") as fh, Image.open(fh) as img:
            width, height = img.size
            if _exif_orientation(img) in _EXIF_SWAP_ORIENTATIONS:
                width, height = height, width
    return width, height


def _names_in(result):
    """Every species name in IBBI-AI's ``result``: each box's own and its runners-up."""
    names = list(result.get("class_names") or [])
    for det in result.get("detections") or []:
        names.append(det.get("species") or det.get("label"))
        names.extend(c.get("name") for c in det.get("candidates") or [])
    return names


class _Suggestions:
    """Turns the detections of one answer into ModelPrediction rows (the AI's name for a box, as a suggestion)."""

    def __init__(self, result, user):
        self.result = result
        # IBBI-AI names a handful of species and the species list has thousands. Reading every entry as an object
        # took longer than everything else here, so only each name's id is read, and the entries IBBI-AI named.
        # A name that is in the list twice still means its last entry.
        ids = {_norm(name): pk for pk, name in
               Taxon.objects.exclude(scientific_name__isnull=True).values_list("pk", "scientific_name")}
        named = {key: ids[key] for key in map(_norm, _names_in(result)) if key in ids}
        taxa = Taxon.objects.in_bulk(list(named.values()))
        self.names = {key: taxa[pk] for key, pk in named.items() if pk in taxa}
        self.ranks = known_rank_names()
        self.class_names = result.get("class_names") or []
        self.model_name = f"{MODEL_PREFIX}{result.get('model_used') or 'classifier'}"[:100]
        self.user = user

    def detections(self, width, height):
        """(box as fractions, detection), best score first; empty boxes are left out."""
        for det in sorted(self.result.get("detections", []), key=lambda d: -float(d.get("score") or 0)):
            box = to_fractions(det.get("box") or [0, 0, 0, 0], width, height)
            if box is not None:
                yield box, det

    def best(self, det):
        """The species the model names for this box, if it is in the species list."""
        return self.names.get(_norm(det.get("species") or det.get("label")))

    def save(self, roi, det):
        """
        Keep the model's name for this box on ``roi``, once, unless a better model already named it (only the best
        model's suggestion is shown). True when a suggestion was added.
        """
        best = self.best(det)
        if best is None:
            return False
        if outranked(self.model_name, ModelPrediction.objects.filter(roi=roi).values_list("model_name", flat=True)):
            return False
        if det.get("candidates") is not None:
            pairs = [(c.get("name"), c.get("prob")) for c in det["candidates"]]
        else:   # a service from before ibbi 0.3
            pairs = list(zip(self.class_names, det.get("probs") or []))
        runners = sorted(
            ((self.names.get(_norm(n)), p) for n, p in pairs if self.names.get(_norm(n)) not in (None, best)),
            key=lambda item: -item[1],
        )[:5]
        species_level = (det.get("levels") or {}).get("species") or {}
        confidence = species_level.get("prob", det.get("confidence", det.get("score")))
        conf = min(1.0, max(0.0, float(confidence or 0)))
        _, created = ModelPrediction.objects.get_or_create(
            roi=roi, model_name=self.model_name, model_version="",
            defaults=dict(
                valid_species_id=best.valid_species_id, taxon=best,
                confidence=conf,
                top_k=[{"valid_species_id": t.valid_species_id, "confidence": round(float(p), 4)} for t, p in runners],
                rank_confidence=rank_confidence(det.get("levels"), self.ranks), uploaded_by=self.user,
            ),
        )
        if created:
            RoiDifficulty.objects.update_or_create(
                roi=roi,
                defaults=dict(
                    model_difficulty=round(1 - conf, 4),
                    model_name=self.model_name,
                    model_updated_at=timezone.now(),
                ),
            )
        return created


def _overlapping(box, boxed):
    """The ROI whose box overlaps ``box`` most, if by SAME_BOX_IOU or more. ``boxed`` is [(box, roi), ...]."""
    best = max(boxed, key=lambda item: iou(box, item[0]), default=None)
    return best[1] if best is not None and iou(box, best[0]) >= SAME_BOX_IOU else None


def _boxed(rois):
    return [((r.bbox_x, r.bbox_y, r.bbox_width, r.bbox_height), r) for r in rois if r.bbox_x is not None]


def _verbatim_label(det, depth):
    """Clean reported label for partial-depth identifications (1 <= depth < 4), or None."""
    if not (1 <= depth < len(ibbi_models.LEVELS)):
        return None
    label = ibbi_models.clean(det.get("label"))
    if not label:
        rank = ibbi_models.LEVELS[depth - 1]
        label = ibbi_models.clean(((det.get("levels") or {}).get(rank) or {}).get("taxon"))
    norm = label.lower()
    if not norm or norm in ("unrecognised", "unrecognized") or "not a known" in norm:
        return None
    return label[:255]


def add_rois(asset, result, user):
    """
    Create unvalidated ROIs from IBBI-AI's ``result``. A found box over an existing ROI adds no ROI: that ROI gets the
    AI's name as a suggestion if it has none from this model or a better one yet, and nothing else about it changes.
    Returns {"added": new ROIs, "attached": existing ROIs that got a suggestion, "already_boxed": boxes already there
    that added nothing}.
    """
    width, height = _image_size(asset, result)
    suggestions = _Suggestions(result, user)
    now = timezone.now()

    existing = _boxed(Beetles.objects.filter(image_asset=asset, is_deleted=False, bbox_x__isnull=False))
    before = {roi.id for _, roi in existing}
    suggested = set(ModelPrediction.objects.filter(roi__image_asset=asset, model_name=suggestions.model_name)
                    .values_list("roi_id", flat=True))
    # The metadata every new box starts with, from what the image had before this run
    template = roi_defaults.template_roi(asset)
    inherited = roi_defaults.inherited_fields(roi_defaults.latest_roi(asset), species=False)
    counts = {"added": 0, "attached": 0, "already_boxed": 0}
    with transaction.atomic():
        for box, det in suggestions.detections(width, height):
            there = _overlapping(box, existing)
            if there is not None:
                det["roi_id"] = str(there.id)
                # Not a new beetle, but the AI's name for it is still kept (once per model; never a label)
                if there.id in before and there.id not in suggested and suggestions.save(there, det):
                    suggested.add(there.id)
                    counts["attached"] += 1
                else:
                    counts["already_boxed"] += 1
                continue
            # The species the model names: a pipeline only labels the box when it is sure down to the species
            # (depth 4); when sure up to genus/tribe/subfamily (1..3), record the clean reported name as verbatim.
            best = suggestions.best(det)
            raw_depth = det.get("depth", 4)
            try:
                depth = 4 if isinstance(raw_depth, bool) or raw_depth is None else int(raw_depth)
            except (TypeError, ValueError):
                depth = 4
            sure = depth >= 4
            taxon = best if sure else None
            verbatim = _verbatim_label(det, depth)
            audit = dict(
                bbox_x=box[0], bbox_y=box[1], bbox_width=box[2], bbox_height=box[3],
                bbox_is_validated=False, bbox_created_by=user, bbox_created_at=now, last_updated_by=user,
            )
            if template is not None:
                # The image's own metadata stays; the model's species/verbatim only fills a blank one.
                roi, template = template, None
                for name, value in audit.items():
                    setattr(roi, name, value)
                if taxon and not roi.depicts_valid_name_id:
                    roi.depicts_valid_name_id = taxon.valid_species_id
                if verbatim and not roi.depicts_valid_name_id and not roi.depicts_name_verbatim:
                    roi.depicts_name_verbatim = verbatim
                roi.save()
            else:
                roi = Beetles.objects.create(
                    image_asset=asset,
                    depicts_valid_name_id=taxon.valid_species_id if taxon else None,
                    depicts_name_verbatim=verbatim,
                    **inherited, **audit,
                )
            det["roi_id"] = str(roi.id)
            if roi.id not in suggested and suggestions.save(roi, det):
                suggested.add(roi.id)
            existing.append((box, roi))
            counts["added"] += 1
    return counts


def attach_suggestions(asset, result, user):
    """
    A photo already in the gallery, run through the AI page from its specimen page: its ROIs that have no suggestion
    from this model or a better one yet get the AI's name, matched by box (SAME_BOX_IOU). When the photo has a single ROI without a box,
    the best box that matches no other ROI is taken to be that one. Never adds an ROI or an image, and never changes
    an ROI. Only boxes sure enough to keep count (keepable). Returns how many ROIs got a suggestion.
    """
    width, height = _image_size(asset, result)
    suggestions = _Suggestions({**result, "detections": keepable(result)}, user)
    rois = list(Beetles.objects.filter(image_asset=asset, is_deleted=False))
    boxed = _boxed(rois)
    boxless = [r for r in rois if r.bbox_x is None]
    only_boxless = boxless[0] if len(boxless) == 1 else None
    suggested = set()   # ROIs named in this run (the first, surest box wins)
    attached = 0
    with transaction.atomic():
        for box, det in suggestions.detections(width, height):
            roi = _overlapping(box, boxed)
            if roi is None:
                roi, only_boxless = only_boxless, None
            if roi is None or roi.id in suggested:
                continue
            det["roi_id"] = str(roi.id)
            if suggestions.save(roi, det):
                suggested.add(roi.id)
                attached += 1
    return attached


# More forgiving IoU threshold when matching AI detections back to existing ROIs purely for flagging (read-only).
FLAG_MATCH_IOU = 0.2


def link_existing_rois(asset, result):
    """
    Populate ``det["roi_id"]`` on every detection in ``result`` that matches an existing active ROI on ``asset``
    (read-only: never creates or modifies records). Covers detections below KEEP_THRESHOLD, detections whose box
    only partially overlaps a human-drawn ROI (>= FLAG_MATCH_IOU), duplicate detections on the same ROI, and
    already-in-gallery uploads so the Flag ROI control appears for every matching ROI.
    """
    detections = result.get("detections") or []
    if asset is None or not detections:
        return
    rw, rh = result.get("image_width"), result.get("image_height")
    width, height = (int(rw), int(rh)) if (rw and rh) else _image_size(asset)
    if not (width and height):
        return
    rois = list(Beetles.objects.filter(image_asset=asset, is_deleted=False))
    if not rois:
        return
    boxed = _boxed(rois)
    boxless = [r for r in rois if r.bbox_x is None]
    only_boxless = boxless[0] if len(boxless) == 1 else None
    for det in detections:
        if not isinstance(det, dict) or det.get("roi_id"):
            continue
        raw_box = det.get("box")
        if not isinstance(raw_box, (list, tuple)) or len(raw_box) < 4:
            continue
        box = to_fractions(raw_box[:4], width, height)
        if box is None:
            continue
        roi = None
        if boxed:
            best = max(boxed, key=lambda item: iou(box, item[0]))
            if iou(box, best[0]) >= FLAG_MATCH_IOU:
                roi = best[1]
        if roi is None:
            roi = only_boxless
        if roi is not None:
            det["roi_id"] = str(roi.id)


# --- Images submitted to the public classifier page ----------------------------------------------------------------
SAVED, DUPLICATE, NOT_SAVED, OPTED_OUT = "saved", "already_on_platform", "not_saved", "opted_out"
# A photo already in the gallery (from its specimen page): the AI's names were kept on its ROIs, or there was nothing new
ATTACHED, NOTHING_NEW = "attached", "nothing_new"
MAX_SUBMISSION_PIXELS = 100_000_000
MAX_SUBMISSION_BYTES = 25 * 1024 * 1024
SUBMISSIONS_PER_HOUR = 20
# At most this many photos are made ready ahead of IBBI-AI's answer at one time in one server process (prepare_ahead).
# A photo over that is made ready after the answer, as every photo was before.
PREPARED_AHEAD = 4
# And only a photo of at most this many pixels (width times height): the page sends none over about 4 million, and a
# larger one costs too much to open before we know that it is kept. It is made ready after the answer as well.
PREPARED_AHEAD_PIXELS = 16_000_000
_ahead = threading.BoundedSemaphore(PREPARED_AHEAD)


def _clean_exif_text(value, max_len=None):
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.replace("\x00", "").split())
    if not cleaned:
        return None
    return cleaned[:max_len] if max_len is not None else cleaned


def _parse_exif_date(value):
    text = _clean_exif_text(value)
    if not text:
        return None
    match = re.match(r"^(\d{4})[:-](\d{2})[:-](\d{2})", text)
    if not match:
        return None
    try:
        taken = datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    if not (1970 <= taken.year <= timezone.localdate().year):
        return None
    return taken


def _extract_safe_exif(img):
    """
    Extract non-location EXIF metadata from an open PIL Image: image_date_taken, photographer,
    photo_usage_statement, and camera. GPS (0x8825) is never read or stored.
    """
    meta = {}
    try:
        exif = img.getexif()
        if not exif:
            return meta
        try:
            sub = exif.get_ifd(0x8769) or {}
        except Exception:
            sub = {}
        for raw_date in (sub.get(0x9003), sub.get(0x9004), exif.get(0x0132)):
            taken = _parse_exif_date(raw_date)
            if taken is not None:
                meta["image_date_taken"] = taken
                break
        photographer = _clean_exif_text(exif.get(0x013B), max_len=255)
        if photographer:
            meta["photographer"] = photographer
        copyright_text = _clean_exif_text(exif.get(0x8298))
        if copyright_text:
            meta["photo_usage_statement"] = copyright_text
        make = _clean_exif_text(exif.get(0x010F), max_len=120)
        model = _clean_exif_text(exif.get(0x0110), max_len=120)
        if make and model:
            camera = model if model.lower().startswith(make.lower()) else f"{make} {model}"[:120]
        else:
            camera = make or model
        if camera:
            meta["camera"] = camera[:120]
    except Exception:
        pass
    return meta


def prepare_submission(image_bytes):
    """
    The part of keeping a photo that needs neither IBBI-AI's answer nor the database: its hash, the check that it is
    an image within the limits, safe non-location EXIF metadata, the copy without GPS, and the thumbnail. All of it is
    made in memory and nothing is stored, so the AI page can do it while IBBI-AI is answering (prepare_ahead) and
    nobody waits for it afterwards.

    Returns {"sha256": the hash, "photo": what image_pipeline.store_prepared stores (None when it is not a usable
    image), "error": what went wrong making that, if anything, "exif": safe EXIF fields}.
    """
    import hashlib
    import io

    from PIL import Image

    from .image_pipeline import prepare_original_and_thumb96

    prepared = {"sha256": hashlib.sha256(image_bytes).hexdigest(), "photo": None, "error": None, "exif": {}}
    try:
        with Image.open(io.BytesIO(image_bytes)) as probe:
            if probe.width * probe.height > MAX_SUBMISSION_PIXELS:
                return prepared
            probe.verify()
    except Exception:
        return prepared
    try:
        with Image.open(io.BytesIO(image_bytes)) as meta_img:
            prepared["exif"] = _extract_safe_exif(meta_img)
    except Exception:
        prepared["exif"] = {}
    try:
        prepared["photo"] = prepare_original_and_thumb96(prepared["sha256"], without_location(image_bytes))
    except Exception as exc:
        prepared["error"] = exc   # save_classifier_submission raises it, after its check for a duplicate
    return prepared


class PreparedAhead:
    """
    prepare_submission in a thread, started as soon as a photo that may be kept arrives, so the work overlaps the wait
    for IBBI-AI instead of adding to it. wait() gives what it made (None if the thread failed: the work is then done
    again by whoever needs it, who reports what goes wrong). The thread never touches the database or the disk, so
    a photo that turns out not to be kept leaves nothing behind.
    """

    def __init__(self, image_bytes, done):
        self._made = None
        self._done = done
        self._thread = threading.Thread(target=self._work, args=(image_bytes,), daemon=True, name="ai-page-photo")
        self._thread.start()

    def _work(self, image_bytes):
        try:
            self._made = prepare_submission(image_bytes)
        except Exception:
            pass
        finally:
            self._done()

    def wait(self):
        self._thread.join()
        return self._made


def _pixels(image_bytes):
    """How many pixels this photo has, read from its header (the photo is not decoded). None if that cannot be read."""
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(image_bytes)) as probe:
            return probe.width * probe.height
    except Exception:
        return None


def prepare_ahead(image_bytes):
    """
    A PreparedAhead for this photo. None when it is made ready after the answer instead, as every photo was before:
    it has more than PREPARED_AHEAD_PIXELS pixels, its header cannot be read, or PREPARED_AHEAD photos are being made
    ready already.
    """
    pixels = _pixels(image_bytes)
    if pixels is None or pixels > PREPARED_AHEAD_PIXELS:
        return None
    slots = _ahead
    if not slots.acquire(blocking=False):
        return None
    try:
        return PreparedAhead(image_bytes, done=slots.release)
    except Exception:
        slots.release()   # the thread did not start
        raise


def save_classifier_submission(image_bytes, filename, result, user=None, prepared=None):
    """
    Keep an image that was sent to the AI page and had at least one beetle found in it, as an unvalidated image with
    the proposed boxes and species (see add_rois); only boxes sure enough to keep count (keepable). Its institution
    says "AI page", and added_by is the person who sent it when they were signed in.

    An image already on the platform (same bytes, by SHA-256, deleted ones included) is never replaced, touched or
    given new ROIs: the platform's copy is kept. Returns SAVED, DUPLICATE or NOT_SAVED (no beetle, or not a usable image).

    ``prepared`` is prepare_submission's work on these bytes when it was done already (the AI page does it while
    IBBI-AI answers); without it, it is done here.
    """
    from django.db import IntegrityError

    from .image_pipeline import store_prepared
    from .models import ImageAsset

    result = {**result, "detections": keepable(result)}
    if not result["detections"] or len(image_bytes) > MAX_SUBMISSION_BYTES:
        return NOT_SAVED
    prepared = prepared or prepare_submission(image_bytes)
    digest = prepared["sha256"]
    if ImageAsset.objects.filter(image_sha256=digest).exists():
        return DUPLICATE
    if prepared["error"] is not None:
        raise prepared["error"]
    if prepared["photo"] is None:
        return NOT_SAVED

    saved = store_prepared(prepared["photo"])   # only now is anything written
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename or "image")[:120]
    submitter = user if getattr(user, "is_authenticated", False) else None
    exif = prepared.get("exif") or {}
    model_used = result.get("model_used")
    if model_used:
        model_label = readable_model_name(f"{MODEL_PREFIX}{model_used}")
        notes = f"Submitted to IBBI-AI on the AI page ({model_label}); boxes and species are proposals to be checked."
    else:
        notes = "Submitted to IBBI-AI on the AI page; boxes and species are proposals to be checked."
    if exif.get("camera"):
        notes = f"{notes} Camera: {exif['camera']}."
    try:
        with transaction.atomic():
            asset = ImageAsset.objects.create(
                full_path_at_import=f"classifier/{digest[:16]}/{safe_name}",
                image_sha256=digest, image_size_bytes=len(image_bytes),
                image_file=saved["original_path"], thumb_small=saved["thumb_path"],
                image_width=saved["image_size"][0], image_height=saved["image_size"][1],
                thumb_width=saved["thumb_size"][0], thumb_height=saved["thumb_size"][1],
                image_institution=AI_PAGE_INSTITUTION,
                image_has_multiple_individuals=len(result["detections"]) > 1,
                image_date_taken=exif.get("image_date_taken"),
                photographer=exif.get("photographer") or None,
                photo_usage_statement=exif.get("photo_usage_statement") or None,
                image_notes=notes,
                added_by=submitter, last_updated_by=submitter,
            )
            add_rois(asset, result, submitter)
    except IntegrityError:
        return DUPLICATE  # the same image arrived twice at once
    return SAVED


def without_location(image_bytes):
    """The same image without GPS coordinates in its EXIF, so a photo's location is not published. Other bytes are returned as they were."""
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            exif = img.getexif()
            if 0x8825 not in exif or img.format != "JPEG":   # 0x8825 is the GPS block
                return image_bytes
            del exif[0x8825]
            out = io.BytesIO()
            img.save(out, "JPEG", exif=exif, quality="keep")
            return out.getvalue()
    except Exception:
        return image_bytes
