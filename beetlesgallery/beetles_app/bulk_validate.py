"""
Multi-validate (Images -> Multi-validate): a list of unvalidated images with their boxes and names, for someone
granted "Bulk validate" to review by eye and validate many at once. Validating an image validates every boxed ROI
on it (matching ImageAsset.validate), and never validates images currently open/locked in Annotate (even by the
same user).
"""
from collections import defaultdict
from datetime import timedelta
import hashlib
import json
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.contrib import messages
from django.contrib.postgres.aggregates import ArrayAgg
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, F, FloatField, Max, Min, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Lower
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from . import (
    identification,
    orient_game,
    orient_game_rules,
    orient_game_scores,
    predictions,
    review_order,
    taxon_links,
)
from .areas import BOXES, BULK_VALIDATE, area_required, has_area, no_cache_with_samples
from .models import (
    IMAGE_VALIDATED,
    Beetles,
    ImageAsset,
    ImageLock,
    ModelPrediction,
    OrientReview,
    record_roi_history,
)

PER_PAGE = 48
MAX_AT_ONCE = 500
NA_VALUE = "None"
OVERLAP_IOU_THRESHOLD = 0.50
OVERLAP_IOU_EPSILON = 1e-9
DEFAULT_AI_MAX_CONF = 0.70

BULK_VALIDATE_VERSION_KEY = "bulk_validate:ver"
BULK_VALIDATE_FILTERS_TTL = 300
BULK_VALIDATE_COUNT_TTL = 60

UPLOAD_SOURCE_CHOICES = (
    ("only", "Only AI identification"),
    ("exclude", "Exclude AI identification"),
)
UPLOAD_SOURCE_KEYS = {key for key, _ in UPLOAD_SOURCE_CHOICES}

ROI_FILTER_CHOICES = (
    ("single", "Single ROI"),
    ("multiple", "Multiple ROIs"),
    ("overlapping", "Heavily overlapping ROIs"),
)
ROI_FILTER_KEYS = {key for key, _ in ROI_FILTER_CHOICES}

LOCK_STATUS_CHOICES = (
    ("available", "Available (not locked)"),
    ("locked", "Open in Annotate"),
)

SORT_CHOICES = (
    (review_order.SORT, "Most useful first"),
    ("newest", "Newest added"),
    ("oldest", "Oldest added"),
    ("ai_conf_asc", "AI confidence: lowest first"),
    ("ai_conf_desc", "AI confidence: highest first"),
    ("species_asc", "Species A\u2013Z"),
    ("species_desc", "Species Z\u2013A"),
    ("most_boxes", "Most ROIs first"),
    ("least_boxes", "Least ROIs first"),
    ("filename_asc", "File name A\u2013Z"),
)
DEFAULT_SORT = review_order.SORT   # the page opens with it, and its address names only another one
SORT_KEYS = {key for key, _ in SORT_CHOICES}

FACET_FILTERS = (
    {"category": "Taxonomy", "param": "subfamily", "scope": "taxon", "field": "subfamily", "label": "Subfamily"},
    {"category": "Taxonomy", "param": "tribe", "scope": "taxon", "field": "tribe", "label": "Tribe"},
    {"category": "Taxonomy", "param": "genus", "scope": "taxon", "field": "genus", "label": "Genus"},
    {"category": "Taxonomy", "param": "species", "scope": "taxon", "field": "species", "label": "Species"},
    {"category": "Collection", "param": "country", "scope": "roi", "field": "collection_country", "label": "Country"},
    {"category": "Collection", "param": "sex", "scope": "roi", "field": "specimen_sex", "label": "Sex"},
    {"category": "Collection", "param": "type_status", "scope": "roi", "field": "specimen_type_status", "label": "Type specimens"},
    {"category": "Image & ROI Details", "param": "institution", "scope": "image", "field": "image_institution", "label": "Institution"},
    {"category": "Image & ROI Details", "param": "aspect", "scope": "roi", "field": "aspect", "label": "Aspect"},
)
FACET_BY_PARAM = {cfg["param"]: cfg for cfg in FACET_FILTERS}
FILTER_CATEGORIES = ("Taxonomy", "Collection", "Image & ROI Details")


def active_locks_qs(now=None):
    """Non-expired annotation locks (updated within ImageLock.LOCK_TIMEOUT_MINUTES)."""
    cutoff = (now or timezone.now()) - timedelta(minutes=ImageLock.LOCK_TIMEOUT_MINUTES)
    return ImageLock.objects.filter(updated_at__gte=cutoff)


def _ai_uploaded_asset_q():
    """Q matching ImageAsset rows uploaded via the AI Identification page."""
    from .classify_assist import AI_PAGE_INSTITUTION
    return Q(full_path_at_import__startswith="classifier/") | Q(image_institution=AI_PAGE_INSTITUTION)


def _canonical_aspect_label(raw):
    """Canonical display label for an ROI aspect string (or stripped raw text when unrecognized)."""
    canon = orient_game_rules.canonical_orientation(raw)
    if canon and orient_game_rules.is_propagatable(canon):
        return orient_game_rules.orientation_label(canon)
    return str(raw or "").strip()


def _aspect_option_sort_key(label):
    """Sort Aspect dropdown options: cardinal views first, then tilted combos, unspecified, label, fallback."""
    canon = orient_game_rules.canonical_orientation(label)
    if canon in orient_game_rules.CARDINAL_ORDER:
        return (0, orient_game_rules.CARDINAL_ORDER[canon], "")
    if canon in orient_game_rules.TILTED_SET:
        return (1, 0, label.lower())
    if canon == "oblique":
        return (2, 0, "")
    if canon == "label":
        return (3, 0, "")
    return (4, 0, label.lower())


def _box_iou(b1, b2):
    """Intersection-over-Union for two normalized (x, y, width, height) boxes."""
    x1, y1, w1, h1 = b1
    x2, y2, w2, h2 = b2
    if not (w1 and h1 and w2 and h2) or w1 <= 0 or h1 <= 0 or w2 <= 0 or h2 <= 0:
        return 0.0
    ix1 = max(x1, x2)
    iy1 = max(y1, y2)
    ix2 = min(x1 + w1, x2 + w2)
    iy2 = min(y1 + h1, y2 + h2)
    iw = ix2 - ix1
    ih = iy2 - iy1
    if iw <= 0.0 or ih <= 0.0:
        return 0.0
    inter = iw * ih
    union = (w1 * h1) + (w2 * h2) - inter
    if union <= 0.0:
        return 0.0
    return inter / union


def _max_pairwise_iou(boxes):
    """Return the maximum pairwise IoU among [(x, y, w, h), ...], or 0.0 if fewer than two boxes."""
    n = len(boxes)
    if n < 2:
        return 0.0
    best = 0.0
    for i in range(n - 1):
        bi = boxes[i]
        for j in range(i + 1, n):
            iou = _box_iou(bi, boxes[j])
            if iou > best:
                best = iou
                if best >= 1.0 - OVERLAP_IOU_EPSILON:
                    return 1.0
    return best


def _overlapping_image_ids(candidate_images):
    """
    Fast overlap filter: narrow candidate unvalidated images to those with >= 2 positive-area active boxed ROIs,
    fetch only their 5 bbox coordinates in one lightweight query, and compute pairwise IoU in Python.
    """
    multi_box_ids = list(
        candidate_images.annotate(
            _boxed_cnt=Count(
                "specimens",
                filter=Q(
                    specimens__is_deleted=False,
                    specimens__bbox_x__isnull=False,
                    specimens__bbox_y__isnull=False,
                    specimens__bbox_width__gt=0,
                    specimens__bbox_height__gt=0,
                ),
            )
        )
        .filter(_boxed_cnt__gte=2)
        .values_list("pk", flat=True)
    )
    if not multi_box_ids:
        return []
    rows = Beetles.objects.filter(
        image_asset_id__in=multi_box_ids,
        is_deleted=False,
        bbox_x__isnull=False,
        bbox_y__isnull=False,
        bbox_width__gt=0,
        bbox_height__gt=0,
    ).values_list("image_asset_id", "bbox_x", "bbox_y", "bbox_width", "bbox_height")
    boxes_by_img = defaultdict(list)
    for img_id, x, y, w, h in rows.iterator(chunk_size=2000):
        boxes_by_img[img_id].append((x, y, w, h))
    threshold = OVERLAP_IOU_THRESHOLD - OVERLAP_IOU_EPSILON
    return [img_id for img_id, boxes in boxes_by_img.items() if _max_pairwise_iou(boxes) >= threshold]


def _low_ai_image_ids(candidate_images, ai_max_conf):
    """
    Image IDs among candidate_images having at least one active boxed ROI whose highest-confidence
    ModelPrediction is strictly below ai_max_conf. Runs as a single grouped query without correlated loops.
    """
    rows = (
        ModelPrediction.objects.filter(
            roi__is_deleted=False,
            roi__bbox_x__isnull=False,
            roi__image_asset__in=candidate_images,
        )
        .values("roi_id", "roi__image_asset_id")
        .annotate(best_conf=Max("confidence"))
        .filter(best_conf__lt=ai_max_conf)
    )
    return list({row["roi__image_asset_id"] for row in rows})


def _min_roi_best_ai_conf_subquery():
    """
    Per-image lowest best-AI-confidence across active boxed ROIs (NULL when no boxed ROI has predictions).
    Only attached when sorting by AI confidence so default loads stay lightweight.
    """
    return (
        Beetles.objects.filter(
            image_asset_id=OuterRef("pk"),
            is_deleted=False,
            bbox_x__isnull=False,
            predictions__isnull=False,
        )
        .annotate(_roi_best=Max("predictions__confidence"))
        .order_by("_roi_best")
        .values("_roi_best")[:1]
    )


def _eligible_unvalidated_images():
    """
    Base queryset of unvalidated images ready for Multi-validate:
    - Has at least one active boxed ROI (``is_deleted=False``, ``bbox_x__isnull=False``), AND
    - EVERY active boxed ROI on the image has BOTH:
      1. A real linked species name (``taxon__isnull=False`` and non-blank ``taxon__scientific_name``).
      2. A valid propagatable ROI aspect (``canonical_orientation(aspect)``) OR a settled Aspect game proposal.
    Uses constant O(1) batched queries regardless of how many images are listed.
    """
    boxed_rois = Beetles.objects.filter(is_deleted=False, bbox_x__isnull=False)

    distinct_aspects = list(
        boxed_rois.filter(
            image_asset__is_deleted=False,
            image_asset__is_validated=False,
        )
        .exclude(Q(aspect__isnull=True) | Q(aspect=""))
        .values_list("aspect", flat=True)
        .distinct()
    )
    valid_aspect_values = [
        raw for raw in distinct_aspects
        if orient_game_rules.is_propagatable(orient_game_rules.canonical_orientation(raw))
    ]
    settled_orient_props = orient_game_scores.orient_proposals(include_reviewed=False, only_settled=True)
    settled_orient_ids = list(settled_orient_props.keys())
    if not valid_aspect_values and not settled_orient_ids:
        return ImageAsset.objects.none()

    images = ImageAsset.objects.filter(is_deleted=False, is_validated=False).filter(
        Exists(boxed_rois.filter(image_asset=OuterRef("pk")))
    )

    missing_species = boxed_rois.filter(image_asset=OuterRef("pk")).filter(
        Q(taxon__isnull=True)
        | Q(taxon__scientific_name__isnull=True)
        | Q(taxon__scientific_name="")
    )
    images = images.exclude(Exists(missing_species))

    has_orient_q = Q()
    if valid_aspect_values:
        has_orient_q |= Q(aspect__in=valid_aspect_values)
    if settled_orient_ids:
        has_orient_q |= Q(pk__in=settled_orient_ids)
    missing_orient = boxed_rois.filter(image_asset=OuterRef("pk")).exclude(has_orient_q)
    images = images.exclude(Exists(missing_orient))
    return images


def unvalidated_images(
    q="",
    source="",
    named_only=False,
    types_only=False,
    photographer="",
    *,
    filters=None,
    lock_status="",
    upload_source="",
    from_ai=False,
    roi_filter="",
    overlapping_rois=False,
    low_ai_confidence=False,
    ai_max_conf=DEFAULT_AI_MAX_CONF,
    why="",
    sort=DEFAULT_SORT,
    now=None,
):
    """
    Unvalidated images ready for Multi-validate (every boxed ROI has both a species name and an
    aspect or settled Aspect game proposal). Supports backwards-compatible params (``q``, ``source``,
    ``named_only``, ``types_only``, ``photographer``, ``from_ai``, ``overlapping_rois``,
    ``low_ai_confidence``), ROI-oriented facets, annotation lock status, AI upload source
    include/exclude, ROI count/overlap filters, and sorting.
    """
    rois = Beetles.objects.filter(is_deleted=False)
    images = _eligible_unvalidated_images()
    if q:
        matched_rois = rois.filter(image_asset=OuterRef("pk")).filter(
            Q(taxon__scientific_name__icontains=q)
            | Q(taxon__genus__icontains=q)
            | Q(taxon__species__icontains=q)
            | Q(depicts_name_verbatim__icontains=q)
            | Q(depicts_specimen__icontains=q)
            | Q(alias_id__icontains=q)
            | Q(collection_country__icontains=q)
            | Q(specimen_type_status__icontains=q)
        )
        images = images.filter(
            Q(Exists(matched_rois))
            | Q(image_institution__icontains=q)
            | Q(photographer__icontains=q)
            | Q(full_path_at_import__icontains=q)
        )
    if source:
        if isinstance(source, (list, tuple, set)):
            valid_sources = [s for s in source if s in Beetles.LabelSource.values]
            if valid_sources:
                images = images.filter(Exists(rois.filter(image_asset=OuterRef("pk"), label_source__in=valid_sources)))
        elif source in Beetles.LabelSource.values:
            images = images.filter(Exists(rois.filter(image_asset=OuterRef("pk"), label_source=source)))
    if named_only:
        images = images.exclude(Exists(rois.filter(image_asset=OuterRef("pk"), taxon__isnull=True)))
    if types_only:
        typed = rois.filter(image_asset=OuterRef("pk")).exclude(
            Q(specimen_type_status__isnull=True) | Q(specimen_type_status="")
        )
        images = images.filter(Exists(typed))
    if photographer:
        images = images.filter(photographer__icontains=photographer)

    effective_upload_source = (
        upload_source if upload_source in UPLOAD_SOURCE_KEYS else ("only" if from_ai else "")
    )
    if effective_upload_source == "only":
        images = images.filter(_ai_uploaded_asset_q())
    elif effective_upload_source == "exclude":
        images = images.exclude(_ai_uploaded_asset_q())

    for param, vals in (filters or {}).items():
        cfg = FACET_BY_PARAM.get(param)
        if not cfg or not vals:
            continue
        has_na = NA_VALUE in vals
        real_vals = [v for v in vals if v != NA_VALUE]
        if cfg["scope"] == "image":
            q_part = Q()
            if real_vals:
                q_part |= Q(**{f"{cfg['field']}__in": real_vals})
            if has_na:
                q_part |= Q(**{f"{cfg['field']}__isnull": True}) | Q(**{cfg["field"]: ""})
            if q_part:
                images = images.filter(q_part)
        elif cfg["scope"] == "taxon":
            field = f"taxon__{cfg['field']}"
            q_part = Q()
            if real_vals:
                q_part |= Q(**{f"{field}__in": real_vals})
            if has_na:
                q_part |= Q(taxon__isnull=True) | Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
            if q_part:
                images = images.filter(Exists(rois.filter(image_asset=OuterRef("pk")).filter(q_part)))
        elif param == "aspect":
            wanted_canons = set()
            raw_fallbacks = []
            for v in real_vals:
                canon = orient_game_rules.canonical_orientation(v)
                if canon and orient_game_rules.is_propagatable(canon):
                    wanted_canons.add(canon)
                else:
                    raw_fallbacks.append(v)
            matched_raw_aspects = []
            matched_prop_roi_ids = []
            if wanted_canons:
                candidate_aspects = (
                    rois.filter(image_asset__is_deleted=False, image_asset__is_validated=False)
                    .exclude(Q(aspect__isnull=True) | Q(aspect=""))
                    .values_list("aspect", flat=True)
                    .distinct()
                )
                matched_raw_aspects = [
                    raw for raw in candidate_aspects
                    if orient_game_rules.canonical_orientation(raw) in wanted_canons
                ]
                settled_props = orient_game_scores.orient_proposals(include_reviewed=False, only_settled=True)
                matched_prop_roi_ids = [
                    rid for rid, entry in settled_props.items()
                    if orient_game_rules.canonical_orientation(entry.get("aspect")) in wanted_canons
                ]
            q_part = Q()
            if matched_raw_aspects:
                q_part |= Q(aspect__in=matched_raw_aspects)
            for raw_val in raw_fallbacks:
                q_part |= Q(aspect__iexact=raw_val)
            if matched_prop_roi_ids:
                q_part |= Q(pk__in=matched_prop_roi_ids, bbox_x__isnull=False)
            if has_na:
                q_part |= Q(aspect__isnull=True) | Q(aspect="")
            if q_part:
                images = images.filter(Exists(rois.filter(image_asset=OuterRef("pk")).filter(q_part)))
            else:
                images = images.none()
        else:
            field = cfg["field"]
            q_part = Q()
            if real_vals:
                q_part |= Q(**{f"{field}__in": real_vals})
            if has_na:
                q_part |= Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
            if q_part:
                images = images.filter(Exists(rois.filter(image_asset=OuterRef("pk")).filter(q_part)))

    if lock_status == "locked":
        images = images.filter(Exists(active_locks_qs(now).filter(image_asset=OuterRef("pk"))))
    elif lock_status == "available":
        images = images.exclude(Exists(active_locks_qs(now).filter(image_asset=OuterRef("pk"))))

    effective_roi_filter = (
        roi_filter if roi_filter in ROI_FILTER_KEYS else ("overlapping" if overlapping_rois else "")
    )
    if effective_roi_filter == "single":
        images = images.annotate(
            _roi_box_cnt=Count(
                "specimens",
                filter=Q(specimens__is_deleted=False, specimens__bbox_x__isnull=False),
                distinct=True,
            )
        ).filter(_roi_box_cnt=1)
    elif effective_roi_filter == "multiple":
        images = images.annotate(
            _roi_box_cnt=Count(
                "specimens",
                filter=Q(specimens__is_deleted=False, specimens__bbox_x__isnull=False),
                distinct=True,
            )
        ).filter(_roi_box_cnt__gte=2)
    elif effective_roi_filter == "overlapping":
        overlap_ids = _overlapping_image_ids(images)
        images = images.filter(pk__in=overlap_ids) if overlap_ids else images.none()

    if low_ai_confidence:
        low_ids = _low_ai_image_ids(images, ai_max_conf)
        images = images.filter(pk__in=low_ids) if low_ids else images.none()

    images = review_order.because(images, why, without_ai=True)

    sort_key = sort if sort in SORT_KEYS else DEFAULT_SORT
    if sort_key == review_order.SORT:
        return images.order_by(*review_order.most_useful_first(without_ai=True))
    if sort_key == "oldest":
        return images.order_by("created_at", "pk")
    if sort_key == "ai_conf_asc":
        return images.annotate(
            _sort_ai_conf=Subquery(_min_roi_best_ai_conf_subquery(), output_field=FloatField())
        ).order_by(F("_sort_ai_conf").asc(nulls_last=True), "-created_at", "pk")
    if sort_key == "ai_conf_desc":
        return images.annotate(
            _sort_ai_conf=Subquery(_min_roi_best_ai_conf_subquery(), output_field=FloatField())
        ).order_by(F("_sort_ai_conf").desc(nulls_last=True), "-created_at", "pk")
    if sort_key == "species_asc":
        return images.annotate(
            _sort_species=Min(
                "specimens__taxon__scientific_name",
                filter=Q(specimens__is_deleted=False, specimens__bbox_x__isnull=False),
            )
        ).order_by(F("_sort_species").asc(nulls_last=True), "-created_at", "pk")
    if sort_key == "species_desc":
        return images.annotate(
            _sort_species=Min(
                "specimens__taxon__scientific_name",
                filter=Q(specimens__is_deleted=False, specimens__bbox_x__isnull=False),
            )
        ).order_by(F("_sort_species").desc(nulls_last=True), "-created_at", "pk")
    if sort_key == "most_boxes":
        return images.annotate(
            _sort_box_count=Count(
                "specimens",
                filter=Q(specimens__is_deleted=False, specimens__bbox_x__isnull=False),
                distinct=True,
            )
        ).order_by("-_sort_box_count", "-created_at", "pk")
    if sort_key == "least_boxes":
        return images.annotate(
            _sort_box_count=Count(
                "specimens",
                filter=Q(specimens__is_deleted=False, specimens__bbox_x__isnull=False),
                distinct=True,
            )
        ).order_by("_sort_box_count", "-created_at", "pk")
    if sort_key == "filename_asc":
        return images.order_by(Lower("full_path_at_import").asc(nulls_last=True), "pk")
    return images.order_by("-created_at", "pk")


def _build_filter_groups(active_facets):
    """
    Build collapsible filter drawer options across all currently eligible Multi-validate images in one SQL
    aggregate query (plus photographer autocomplete suggestions and canonical Aspect proposal labels).
    """
    base_pool = _eligible_unvalidated_images()
    pool_rois = Beetles.objects.filter(is_deleted=False, image_asset__in=base_pool)

    aggregates = {}
    for cfg in FACET_FILTERS:
        param = cfg["param"]
        if cfg["scope"] == "taxon":
            field = f"taxon__{cfg['field']}"
            blank = Q(taxon__isnull=True) | Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
        elif cfg["scope"] == "image":
            field = f"image_asset__{cfg['field']}"
            blank = Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
        else:
            field = cfg["field"]
            blank = Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
        aggregates[f"o_{param}"] = ArrayAgg(field, distinct=True, order_by=field, filter=~blank)
        aggregates[f"n_{param}"] = Count("pk", filter=blank)

    photo_blank = Q(image_asset__photographer__isnull=True) | Q(image_asset__photographer="")
    aggregates["o_photographers"] = ArrayAgg(
        "image_asset__photographer",
        distinct=True,
        order_by="image_asset__photographer",
        filter=~photo_blank,
    )

    stats = pool_rois.aggregate(**aggregates)

    settled_props = orient_game_scores.orient_proposals(include_reviewed=False, only_settled=True)
    eligible_prop_aspects = []
    if settled_props:
        eligible_prop_ids = set(
            pool_rois.filter(pk__in=settled_props.keys(), bbox_x__isnull=False)
            .values_list("pk", flat=True)
        )
        for rid in eligible_prop_ids:
            prop_aspect = settled_props[rid].get("aspect") or ""
            if prop_aspect:
                eligible_prop_aspects.append(prop_aspect)

    grouped = defaultdict(list)
    for cfg in FACET_FILTERS:
        param = cfg["param"]
        selected = active_facets.get(param, [])
        if param == "aspect":
            aspect_labels = set()
            for raw in stats.get("o_aspect") or []:
                lbl = _canonical_aspect_label(raw)
                if lbl:
                    aspect_labels.add(lbl)
            for raw in eligible_prop_aspects:
                lbl = _canonical_aspect_label(raw)
                if lbl:
                    aspect_labels.add(lbl)
            options = sorted(aspect_labels, key=_aspect_option_sort_key)
        else:
            options = []
            for raw in stats.get(f"o_{param}") or []:
                val = str(raw).strip()
                if val and val not in options:
                    options.append(val)
        if stats.get(f"n_{param}"):
            options.insert(0, NA_VALUE)
        for sel in selected:
            if sel not in options:
                options.append(sel)
        grouped[cfg["category"]].append({
            "param": param,
            "label": cfg["label"],
            "options": options,
            "selected": selected,
            "dynamic": False,
        })

    photographers = []
    for raw in stats.get("o_photographers") or []:
        val = str(raw).strip()
        if val and val not in photographers:
            photographers.append(val)

    return [(cat, grouped[cat]) for cat in FILTER_CATEGORIES], photographers


def _cache_version():
    """Return the monotonic Multi-validate cache version stamp (0 DB queries)."""
    try:
        ver = cache.get(BULK_VALIDATE_VERSION_KEY)
        if ver is None:
            cache.add(BULK_VALIDATE_VERSION_KEY, 1, timeout=None)
            ver = cache.get(BULK_VALIDATE_VERSION_KEY) or 1
        return ver
    except Exception:
        return 0


def bump_bulk_validate_cache():
    """Bump the Multi-validate cache version so filter options and pagination counts refresh."""
    try:
        if not cache.add(BULK_VALIDATE_VERSION_KEY, 2, timeout=None):
            try:
                cache.incr(BULK_VALIDATE_VERSION_KEY)
            except ValueError:
                cache.set(BULK_VALIDATE_VERSION_KEY, 2, timeout=None)
    except Exception:
        pass


def _clean_query_dict(request):
    """Copy request.GET with internal partial-fragment flag stripped."""
    query = request.GET.copy()
    query.pop("partial", None)
    return query


def _clean_full_path(request):
    """Request path + query string with ``partial`` removed (safe for history, links, and POST ``next``)."""
    qs = _clean_query_dict(request).urlencode()
    return f"{request.path}?{qs}" if qs else request.path


def _strip_partial_from_url(url):
    """Remove any ``partial`` query parameter from a relative/same-origin redirect URL."""
    if not url:
        return url
    parts = urlsplit(url)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "partial"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


def _strip_params_query(request, *keys):
    """Copy request.GET with ``partial``, ``page``, and ``keys`` removed."""
    query = _clean_query_dict(request)
    query.pop("page", None)
    for k in keys:
        query.pop(k, None)
    return query.urlencode()


def _parse_active_facets(request):
    active_facets = {}
    for cfg in FACET_FILTERS:
        vals = [v.strip() for v in request.GET.getlist(cfg["param"]) if v.strip()]
        if vals:
            active_facets[cfg["param"]] = vals
    return active_facets


def _parse_bulk_validate_params(request):
    """Parse Multi-validate query parameters with zero DB queries."""
    q = (request.GET.get("q") or "").strip()[:100]
    source = request.GET.get("source") or ""
    if source not in Beetles.LabelSource.values:
        source = ""
    types_only = request.GET.get("types") == "1"

    raw_upload_source = (request.GET.get("upload_source") or "").strip().lower()
    if raw_upload_source in UPLOAD_SOURCE_KEYS:
        upload_source = raw_upload_source
    elif "upload_source" not in request.GET:
        raw_from_ai = (request.GET.get("from_ai") or "").strip()
        if raw_from_ai == "1":
            upload_source = "only"
        elif raw_from_ai == "0":
            upload_source = "exclude"
        else:
            upload_source = ""
    else:
        upload_source = ""

    raw_roi_filter = (request.GET.get("roi_filter") or "").strip().lower()
    if raw_roi_filter in ROI_FILTER_KEYS:
        roi_filter = raw_roi_filter
    elif "roi_filter" not in request.GET and request.GET.get("overlapping_rois") == "1":
        roi_filter = "overlapping"
    else:
        roi_filter = ""

    photographer = (request.GET.get("photographer") or "").strip()[:100]
    lock_status = request.GET.get("lock_status") or ""
    if lock_status not in ("available", "locked"):
        lock_status = ""
    why = request.GET.get("why") or ""
    if why not in review_order.WHY_KEYS:
        why = ""
    sort = request.GET.get("sort") or DEFAULT_SORT
    if sort not in SORT_KEYS:
        sort = DEFAULT_SORT
    active_facets = _parse_active_facets(request)
    return {
        "q": q,
        "source": source,
        "types_only": types_only,
        "upload_source": upload_source,
        "upload_source_has_legacy": "from_ai" in request.GET,
        "roi_filter": roi_filter,
        "roi_filter_has_legacy": "overlapping_rois" in request.GET,
        "photographer": photographer,
        "lock_status": lock_status,
        "why": why,
        "sort": sort,
        "active_facets": active_facets,
    }


def _build_filter_shells(active_facets):
    """Build zero-DB filter group shells for fast-shell Multi-validate initial paint.

    Each DB-backed facet starts with only its currently-selected values so form submits
    stay accurate even before /tools/bulk-validate/filters/ hydrates.
    """
    grouped = defaultdict(list)
    for cfg in FACET_FILTERS:
        param = cfg["param"]
        selected = list(active_facets.get(param, []))
        grouped[cfg["category"]].append({
            "param": param,
            "label": cfg["label"],
            "options": list(selected),
            "selected": selected,
            "dynamic": True,
        })
    return [(cat, grouped[cat]) for cat in FILTER_CATEGORIES]


def _filters_cache_key(ver, active_facets):
    sig = repr(sorted((k, tuple(v)) for k, v in (active_facets or {}).items()))
    digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:24]
    return f"bulk_validate:filters:v{ver}:{digest}"


def _count_cache_key(ver, params):
    sig_parts = (
        params["q"],
        params["source"],
        params["types_only"],
        params["upload_source"],
        params["roi_filter"],
        params["photographer"],
        params["lock_status"],
        params["why"],
        tuple(sorted((k, tuple(v)) for k, v in params["active_facets"].items())),
    )
    digest = hashlib.sha256(repr(sig_parts).encode("utf-8")).hexdigest()[:24]
    return f"bulk_validate:count:v{ver}:{digest}"


def _get_cached_filter_pool(ver):
    """Fetch or compute the cached raw facet options + photographers across all unvalidated boxed images."""
    pool_key = f"bulk_validate:filters:pool:v{ver}"
    cached = cache.get(pool_key)
    if cached is not None:
        return cached

    filter_groups, photographers = _build_filter_groups({})
    options_by_param = {
        f["param"]: list(f["options"])
        for _, flist in filter_groups
        for f in flist
    }
    payload = (options_by_param, photographers)
    cache.set(pool_key, payload, BULK_VALIDATE_FILTERS_TTL)
    return payload


def _get_cached_filter_groups(active_facets):
    """Fetch or compute Redis-cached Multi-validate filter options and photographer suggestions."""
    ver = _cache_version()
    cache_key = _filters_cache_key(ver, active_facets)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    options_by_param, photographers = _get_cached_filter_pool(ver)
    grouped = defaultdict(list)
    for cfg in FACET_FILTERS:
        param = cfg["param"]
        selected = list(active_facets.get(param, []))
        options = list(options_by_param.get(param, []))
        for sel in selected:
            if sel not in options:
                options.append(sel)
        grouped[cfg["category"]].append({
            "param": param,
            "label": cfg["label"],
            "options": options,
            "selected": selected,
            "dynamic": False,
        })
    result = ([(cat, grouped[cat]) for cat in FILTER_CATEGORIES], list(photographers))
    cache.set(cache_key, result, BULK_VALIDATE_FILTERS_TTL)
    return result


def _distinct_clean(values):
    seen = []
    for raw in values:
        val = (raw or "").strip()
        if val and val not in seen:
            seen.append(val)
    return seen


def annotate_caption(image, ai_max_conf=DEFAULT_AI_MAX_CONF, orient_proposals=None, species_proposals=None):
    """
    Attach card display metadata from prefetched ``image.active_rois`` (zero extra queries):
    primary ROI link target, species summary, box/unnamed counts, aspect labels & proposal badges,
    per-card pairwise box overlap percentage, lowest AI prediction confidence, structured
    specimen/country/aspect/type-status/ID-tier summaries, and thumbnail aspect ratio.
    """
    boxes = [roi for roi in image.active_rois if roi.bbox_x is not None]
    image.primary_roi = boxes[0] if boxes else (image.active_rois[0] if image.active_rois else None)
    taxon_names = sorted({roi.taxon.scientific_name for roi in boxes if roi.taxon_id and roi.taxon.scientific_name})
    verbatim_names = sorted({
        (roi.depicts_name_verbatim or "").strip()
        for roi in boxes
        if not roi.taxon_id and (roi.depicts_name_verbatim or "").strip()
    })
    all_names = taxon_names + [v for v in verbatim_names if v not in taxon_names]

    image.box_count = len(boxes)
    image.unnamed_count = sum(1 for roi in boxes if not roi.taxon_id)
    image.caption_name = taxon_names[0] if len(taxon_names) == 1 else None
    image.species_summary = ", ".join(all_names) if all_names else "Unnamed"

    # Species suggestion summary for ROIs that rely on AI predictions or trusted game proposals instead of roi.taxon
    suggested_species = []
    suggestion_sources = []
    for roi in boxes:
        if roi.taxon_id:
            continue
        ai_name = (getattr(roi, "top_ai_species_name", None) or "").strip()
        ai_id = (getattr(roi, "top_ai_species_id", None) or "").strip()
        game_entry = (species_proposals or {}).get(roi.id)
        if ai_name or ai_id:
            label = ai_name or ai_id
            if label not in suggested_species:
                suggested_species.append(label)
            if "AI suggestion" not in suggestion_sources:
                suggestion_sources.append("AI suggestion")
        elif game_entry and game_entry.get("taxon") is not None:
            label = game_entry["taxon"].scientific_name or game_entry["taxon"].valid_species_id
            if label and label not in suggested_species:
                suggested_species.append(label)
            if "Player suggestion" not in suggestion_sources:
                suggestion_sources.append("Player suggestion")
    image.species_suggestion_summary = ", ".join(suggested_species)
    image.species_suggestion_source = " / ".join(suggestion_sources)

    # Orientation summary & proposal badges across boxed ROIs
    orientation_items = []
    seen_orient = set()
    has_orient_proposal = False
    for roi in boxes:
        canon = orient_game_rules.canonical_orientation(roi.aspect)
        if canon and orient_game_rules.is_propagatable(canon):
            label = orient_game_rules.orientation_label(canon)
            badge = ""
        elif orient_proposals and roi.id in orient_proposals:
            prop = orient_proposals[roi.id]
            label = prop["label"]
            badge = "Expert-backed" if prop.get("proven") else "Player suggestion"
            has_orient_proposal = True
        else:
            continue
        key = (label, badge)
        if key not in seen_orient:
            seen_orient.add(key)
            orientation_items.append({"label": label, "badge": badge})
    image.orientation_items = orientation_items
    image.orientation_summary = ", ".join(
        f"{item['label']} ({item['badge']})" if item["badge"] else item["label"]
        for item in orientation_items
    )
    image.has_orient_proposal = has_orient_proposal

    box_coords = [
        (roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height)
        for roi in boxes
        if roi.bbox_y is not None and (roi.bbox_width or 0) > 0 and (roi.bbox_height or 0) > 0
    ]
    max_iou = _max_pairwise_iou(box_coords)
    image.max_box_overlap = max_iou if max_iou > 0.0 else None
    image.max_box_overlap_pct = round(max_iou * 100) if max_iou > 0.0 else None
    image.has_heavy_overlap = bool(max_iou >= OVERLAP_IOU_THRESHOLD - OVERLAP_IOU_EPSILON)

    image.specimen_summary = ", ".join(_distinct_clean(roi.depicts_specimen for roi in image.active_rois))
    image.country_summary = ", ".join(_distinct_clean(roi.collection_country for roi in image.active_rois))
    image.aspect_summary = ", ".join(_distinct_clean(roi.aspect for roi in image.active_rois))
    image.type_status_summary = ", ".join(_distinct_clean(roi.specimen_type_status for roi in image.active_rois))

    source_choices = dict(Beetles.LabelSource.choices)
    present_codes = {roi.label_source for roi in image.active_rois if roi.label_source in source_choices}
    ordered_tiers = [source_choices[code] for code in Beetles.LabelSource.values if code in present_codes]
    image.has_label_source = bool(ordered_tiers)
    image.label_source_summary = ", ".join(ordered_tiers) if ordered_tiers else "Not recorded"

    ai_confs = []
    for roi in image.active_rois:
        conf = getattr(roi, "best_ai_conf", None)
        roi.best_ai_conf_pct = round(conf * 100) if conf is not None else None
        roi.is_low_ai_conf = bool(conf is not None and conf < ai_max_conf)
        if roi.bbox_x is not None and conf is not None:
            ai_confs.append(conf)
    image.ai_pred_count = len(ai_confs)
    image.min_ai_conf = min(ai_confs) if ai_confs else None
    image.min_ai_conf_pct = round(image.min_ai_conf * 100) if image.min_ai_conf is not None else None
    image.is_low_ai_conf = bool(image.min_ai_conf is not None and image.min_ai_conf < ai_max_conf)

    w = image.image_width or image.thumb_width
    h = image.image_height or image.thumb_height
    if w and h:
        image.thumb_aspect = f"{w} / {h}"
        image.is_portrait = (w * 3) < (h * 4)
    else:
        image.thumb_aspect = ""
        image.is_portrait = False
    return image


def _attach_lock_info(images, user, now):
    """Attach active annotation lock metadata onto each page image in one query."""
    page_ids = [image.pk for image in images]
    locks_by_image = {
        lock.image_asset_id: lock
        for lock in active_locks_qs(now).filter(image_asset_id__in=page_ids).select_related("locked_by")
    } if page_ids else {}
    user_id = user.id if getattr(user, "is_authenticated", False) else None
    for image in images:
        lock = locks_by_image.get(image.pk)
        image.is_locked = lock is not None
        image.locked_by_self = bool(lock and user_id is not None and lock.locked_by_id == user_id)
        if lock is not None:
            if image.locked_by_self:
                image.lock_label = "Open in Annotate (you)"
            else:
                locker = lock.locked_by.username if lock.locked_by else "another user"
                image.lock_label = f"Open in Annotate ({locker})"
        else:
            image.lock_label = ""


@area_required(BULK_VALIDATE)
@require_GET
def bulk_validate_image_detail(request, image_id):
    """Full image and ROI details JSON for the Multi-validate popup modal."""
    image = get_object_or_404(
        ImageAsset.objects.select_related("added_by", "last_updated_by"),
        pk=image_id,
        is_deleted=False,
    )
    now = timezone.now()
    _attach_lock_info([image], request.user, now)

    preds_qs = ModelPrediction.objects.select_related("taxon").order_by("-confidence", "-created_at")
    rois = list(
        Beetles.objects.filter(image_asset=image, is_deleted=False)
        .select_related("taxon")
        .prefetch_related(Prefetch("predictions", queryset=preds_qs, to_attr="sorted_predictions"))
        .order_by("bbox_y", "bbox_x", "pk")
    )
    box_coords = [
        (roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height)
        for roi in rois
        if roi.bbox_x is not None and roi.bbox_y is not None and (roi.bbox_width or 0) > 0 and (roi.bbox_height or 0) > 0
    ]
    max_iou = _max_pairwise_iou(box_coords)
    max_box_overlap_pct = round(max_iou * 100) if max_iou > 0.0 else None
    has_heavy_overlap = bool(max_iou >= OVERLAP_IOU_THRESHOLD - OVERLAP_IOU_EPSILON)

    thumb_url = image.thumb_small.url if image.thumb_small else ""
    display_url = image.display_url or thumb_url
    annotate_base = reverse("tool_annotate")
    suggestions_by_roi = predictions.suggestions_for(rois)
    orient_props_by_roi = orient_game_scores.orient_proposals(
        roi_ids=[r.id for r in rois], include_reviewed=False, only_settled=True,
    )

    roi_items = []
    for roi in rois:
        taxon = roi.taxon
        valid_species_id = roi.depicts_valid_name_id or (taxon.valid_species_id if taxon else "")
        species_url = taxon_links.taxon_url("species", species_id=valid_species_id) if valid_species_id else ""
        taxonomy_urls = {
            "scientific_name": species_url if (taxon and taxon.scientific_name) else "",
            "subfamily": taxon_links.taxon_url("subfamily", subfamily=taxon.subfamily or "") if taxon else "",
            "tribe": (
                taxon_links.taxon_url(
                    "tribe",
                    subfamily=taxon.subfamily or "",
                    tribe=taxon.tribe or "",
                )
                if taxon
                else ""
            ),
            "genus": (
                taxon_links.taxon_url(
                    "genus",
                    subfamily=taxon.subfamily or "",
                    tribe=taxon.tribe or "",
                    genus=taxon.genus or "",
                )
                if taxon
                else ""
            ),
            "species": species_url if (taxon and taxon.species) else "",
            "subspecies": species_url if (taxon and taxon.subspecies) else "",
        }
        ai_suggestions = [
            {
                "model_name": s["model_name"],
                "model_key": s["model_key"],
                "model_version": s["model_version"] or "",
                "created_at": s["created_at"].strftime("%Y-%m-%d") if s.get("created_at") else "",
                "levels": s["levels"],
                "runners_up": s["runners_up"],
                "top_species": s["top_species"],
            }
            for s in suggestions_by_roi.get(roi.id, [])
        ]
        ai_preds = [
            {
                "model_name": pred.model_name,
                "model_version": pred.model_version or "",
                "species": (
                    pred.taxon.scientific_name
                    if pred.taxon and pred.taxon.scientific_name
                    else pred.valid_species_id
                ),
                "valid_species_id": pred.valid_species_id,
                "confidence": pred.confidence,
                "confidence_pct": round(pred.confidence * 100),
            }
            for pred in roi.sorted_predictions
        ]
        aspect_canon = orient_game_rules.canonical_orientation(roi.aspect)
        aspect_label = orient_game_rules.orientation_label(aspect_canon or (roi.aspect or ""))
        prop_entry = orient_props_by_roi.get(roi.id)
        orient_prop_payload = (
            {
                "aspect": prop_entry["aspect"],
                "label": prop_entry["label"],
                "support": prop_entry["support"],
                "answers": prop_entry["answers"],
                "proven": prop_entry["proven"],
            }
            if prop_entry
            else None
        )
        roi_items.append({
            "id": str(roi.pk),
            "detail_url": reverse("beetle_detail", args=[roi.pk]),
            "annotate_url": f"{annotate_base}?image={image.pk}&roi={roi.pk}",
            "orient_update_url": reverse("bulk_validate_roi_orientation", args=[roi.pk]),
            "scientific_name": (taxon.scientific_name or "") if taxon else "",
            "valid_species_id": valid_species_id,
            "subfamily": (taxon.subfamily or "") if taxon else "",
            "tribe": (taxon.tribe or "") if taxon else "",
            "subtribe": (taxon.subtribe or "") if taxon else "",
            "genus": (taxon.genus or "") if taxon else "",
            "species": (taxon.species or "") if taxon else "",
            "subspecies": (taxon.subspecies or "") if taxon else "",
            "taxonomy_urls": taxonomy_urls,
            "authority": (taxon.authority or "") if taxon else "",
            "authority_year": (taxon.authority_year or "") if taxon else "",
            "original_genus": (taxon.original_genus or "") if taxon else "",
            "depicts_specimen": roi.depicts_specimen or "",
            "depicts_name_verbatim": roi.depicts_name_verbatim or "",
            "alias_id": roi.alias_id or "",
            "aspect": roi.aspect or "",
            "aspect_canonical": aspect_canon,
            "aspect_label": aspect_label,
            "orient_proposal": orient_prop_payload,
            "collection_country": roi.collection_country or "",
            "collection_stateProvince": roi.collection_stateProvince or "",
            "specimen_sex": roi.specimen_sex or "",
            "specimen_type_status": roi.specimen_type_status or "",
            "specimen_notes": roi.specimen_notes or "",
            "label_source": roi.label_source or "",
            "label_source_label": roi.get_label_source_display() if roi.label_source else "Not recorded",
            "label_source_detail": roi.label_source_detail or "",
            "bbox_x": roi.bbox_x,
            "bbox_y": roi.bbox_y,
            "bbox_width": roi.bbox_width,
            "bbox_height": roi.bbox_height,
            "bbox_is_validated": roi.bbox_is_validated,
            "ai_suggestions": ai_suggestions,
            "ai_predictions": ai_preds,
        })

    return JsonResponse({
        "id": str(image.pk),
        "display_url": display_url,
        "thumb_url": thumb_url,
        "image_institution": image.image_institution or "",
        "photographer": image.photographer or "",
        "image_email": image.image_email or "",
        "photo_usage_statement": image.photo_usage_statement or "",
        "image_date_taken": image.image_date_taken.isoformat() if image.image_date_taken else "",
        "image_notes": image.image_notes or "",
        "full_path_at_import": image.full_path_at_import or "",
        "image_width": image.image_width,
        "image_height": image.image_height,
        "resolution_in_ppmm": float(image.resolution_in_ppmm) if image.resolution_in_ppmm is not None else None,
        "image_has_multiple_individuals": image.image_has_multiple_individuals,
        "is_validated": image.is_validated,
        "added_by": image.added_by.username if image.added_by else "",
        "is_locked": image.is_locked,
        "lock_label": image.lock_label,
        "max_box_overlap_pct": max_box_overlap_pct,
        "has_heavy_overlap": has_heavy_overlap,
        "can_annotate": has_area(request.user, BOXES),
        "annotate_url": f"{annotate_base}?image={image.pk}",
        "rois": roi_items,
    })


def _orient_payload(request):
    if request.content_type and "application/json" in request.content_type:
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}
    return request.POST


@area_required(BULK_VALIDATE, on_denied="json")
@require_POST
def bulk_validate_roi_orientation(request, roi_id):
    """Inline aspect annotation or Aspect proposal decision endpoint."""
    data = _orient_payload(request)
    has_decision = "decision" in data and str(data.get("decision") or "").strip() != ""
    has_aspect = "aspect" in data
    if not has_decision and not has_aspect:
        return JsonResponse({"error": "Provide an aspect or proposal decision."}, status=400)

    now = timezone.now()
    with transaction.atomic():
        roi = Beetles.objects.select_for_update().filter(pk=roi_id, is_deleted=False).first()
        if roi is None:
            return JsonResponse({"error": "Unknown ROI."}, status=404)

        lock = active_locks_qs(now).filter(image_asset_id=roi.image_asset_id).select_related("locked_by").first()
        if lock and lock.locked_by_id != request.user.id:
            who = lock.locked_by.username if lock.locked_by else "another user"
            return JsonResponse({"error": f"{who} is editing this image in Annotate."}, status=409)

        if has_decision:
            decision = str(data.get("decision") or "").strip().lower()
            if decision not in ("accept", "dismiss"):
                return JsonResponse({"error": "decision must be accept or dismiss."}, status=400)
            found = orient_game_scores.orient_proposals(roi_ids=[roi.id], include_reviewed=True, only_settled=False)
            entry = found.get(roi.id)
            if entry is None:
                return JsonResponse({"error": "There is no Aspect proposal for this ROI."}, status=404)
            if decision == "accept":
                roi.aspect = entry["aspect"]
                roi.last_updated_by = request.user
                roi._change_reason = "Multi-validate: confirmed Aspect game proposal"
                roi.save(update_fields=["aspect", "last_updated_by", "last_updated_at"])
                OrientReview.objects.create(
                    roi=roi,
                    decision=OrientReview.Decision.ACCEPTED,
                    aspect=entry["aspect"],
                    answers=entry["answers"],
                    support=entry["support"],
                    reviewed_by=request.user,
                )
            else:
                OrientReview.objects.create(
                    roi=roi,
                    decision=OrientReview.Decision.DISMISSED,
                    aspect=entry["aspect"],
                    answers=entry["answers"],
                    support=entry["support"],
                    reviewed_by=request.user,
                )
        else:
            raw_aspect = str(data.get("aspect") or "").strip().lower()
            if raw_aspect == "":
                new_aspect = ""
            else:
                norm = orient_game_rules.normalize_choice(raw_aspect)
                if not norm or norm == orient_game_rules.SKIP:
                    return JsonResponse({"error": "Please choose a valid aspect."}, status=400)
                new_aspect = norm
            roi.aspect = new_aspect
            roi.last_updated_by = request.user
            roi._change_reason = "Aspect updated in Multi-validate"
            roi.save(update_fields=["aspect", "last_updated_by", "last_updated_at"])

        orient_game_scores.settle_roi(roi.id)
    orient_game.clear_cache()
    bump_bulk_validate_cache()

    refreshed_props = orient_game_scores.orient_proposals(roi_ids=[roi.id], include_reviewed=False, only_settled=True)
    prop_entry = refreshed_props.get(roi.id)
    canon = orient_game_rules.canonical_orientation(roi.aspect)
    return JsonResponse({
        "ok": True,
        "roi_id": str(roi.id),
        "aspect": roi.aspect or "",
        "aspect_canonical": canon,
        "aspect_label": orient_game_rules.orientation_label(canon or (roi.aspect or "")),
        "orient_proposal": (
            {
                "aspect": prop_entry["aspect"],
                "label": prop_entry["label"],
                "support": prop_entry["support"],
                "answers": prop_entry["answers"],
                "proven": prop_entry["proven"],
            }
            if prop_entry
            else None
        ),
    })


@area_required(BULK_VALIDATE)
@require_GET
def bulk_validate_filters(request):
    """Cached JSON endpoint returning dynamic filter dropdown options and photographers for Multi-validate."""
    active_facets = _parse_active_facets(request)
    filter_groups, photographer_options = _get_cached_filter_groups(active_facets)
    response = JsonResponse({
        "filter_groups": [
            {"category": cat, "filters": flist}
            for cat, flist in filter_groups
        ],
        "photographer_options": photographer_options,
    })
    response["Cache-Control"] = "private, max-age=30"
    return response


@area_required(BULK_VALIDATE)
def bulk_validate(request):
    if request.method == "POST":
        ids = request.POST.getlist("image")[:MAX_AT_ONCE]
        done = 0
        skipped_locked = 0
        if ids:
            with transaction.atomic():
                now = timezone.now()
                candidate_ids = list(unvalidated_images().filter(pk__in=ids).values_list("pk", flat=True))
                # Never bulk-validate an image currently open/locked in Annotate (even by the same user).
                locked_ids = set(
                    active_locks_qs(now)
                    .filter(image_asset_id__in=candidate_ids)
                    .values_list("image_asset_id", flat=True)
                ) if candidate_ids else set()
                image_ids = [pk for pk in candidate_ids if pk not in locked_ids]
                skipped_locked = len(locked_ids)
                if image_ids:
                    boxed_rois = Beetles.objects.filter(
                        image_asset_id__in=image_ids,
                        is_deleted=False,
                        bbox_x__isnull=False,
                    )
                    roi_updates = dict(bbox_is_validated=True, bbox_validated_at=now)
                    img_updates = dict(is_validated=True, updated_at=now)
                    if request.user:
                        roi_updates["bbox_validated_by"] = request.user
                        roi_updates["last_updated_by"] = request.user
                        img_updates["last_updated_by"] = request.user

                    # Apply settled orientation proposals onto any boxed ROI lacking a canonical aspect
                    boxed_roi_rows = list(boxed_rois.only("id", "aspect", "bbox_is_validated"))
                    missing_aspect_ids = [
                        r.id for r in boxed_roi_rows
                        if not orient_game_rules.is_propagatable(orient_game_rules.canonical_orientation(r.aspect))
                    ]
                    applied_orient_roi_ids = []
                    if missing_aspect_ids:
                        orient_props = orient_game_scores.orient_proposals(
                            roi_ids=missing_aspect_ids,
                            include_reviewed=False,
                            only_settled=True,
                        )
                        for rid in missing_aspect_ids:
                            prop = orient_props.get(rid)
                            if not prop:
                                continue
                            aspect_update = {"aspect": prop["aspect"], "last_updated_at": now}
                            if request.user:
                                aspect_update["last_updated_by"] = request.user
                            Beetles.objects.filter(pk=rid).update(**aspect_update)
                            OrientReview.objects.create(
                                roi_id=rid,
                                decision=OrientReview.Decision.ACCEPTED,
                                aspect=prop["aspect"],
                                answers=prop["answers"],
                                support=prop["support"],
                                reviewed_by=request.user,
                            )
                            applied_orient_roi_ids.append(rid)

                    changed_roi_ids = list(
                        dict.fromkeys(
                            [r.id for r in boxed_roi_rows if not r.bbox_is_validated]
                            + applied_orient_roi_ids
                        )
                    )
                    boxed_rois.filter(bbox_is_validated=False).update(**roi_updates)
                    identification.vouch(list(boxed_rois), request.user)
                    record_roi_history(changed_roi_ids, request.user, IMAGE_VALIDATED)
                    ImageAsset.objects.filter(pk__in=image_ids).update(**img_updates)
                    updated_images = list(ImageAsset.objects.filter(pk__in=image_ids))
                    ImageAsset.history.bulk_history_create(
                        updated_images,
                        update=True,
                        default_user=request.user,
                    )
                    for rid in applied_orient_roi_ids:
                        orient_game_scores.settle_roi(rid)
                    if applied_orient_roi_ids:
                        orient_game.clear_cache()
                    done = len(updated_images)
        if done:
            from .views import clear_taxonomy_browser_cache
            clear_taxonomy_browser_cache()
            bump_bulk_validate_cache()
            messages.success(request, f"Validated {done} image{'s' if done != 1 else ''} and their boxed ROIs.")
        if skipped_locked:
            messages.warning(
                request,
                f"Skipped {skipped_locked} image{'s' if skipped_locked != 1 else ''} currently open in Annotate.",
            )
        if not done and not skipped_locked:
            messages.info(request, "Nothing was selected, so nothing was validated.")
        next_url = _strip_partial_from_url(request.POST.get("next") or "")
        if url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(next_url)
        return redirect(reverse("bulk_validate"))

    params = _parse_bulk_validate_params(request)
    q = params["q"]
    source = params["source"]
    types_only = params["types_only"]
    upload_source = params["upload_source"]
    upload_source_has_legacy = params["upload_source_has_legacy"]
    roi_filter = params["roi_filter"]
    roi_filter_has_legacy = params["roi_filter_has_legacy"]
    photographer = params["photographer"]
    lock_status = params["lock_status"]
    why = params["why"]
    sort = params["sort"]
    active_facets = params["active_facets"]

    drawer_filter_count = (
        sum(len(vals) for vals in active_facets.values())
        + int(bool(photographer))
        + int(bool(source))
        + int(bool(lock_status))
        + int(bool(upload_source))
        + int(bool(roi_filter))
        + int(bool(why))
    )
    active_pills = []
    for param, vals in active_facets.items():
        label = FACET_BY_PARAM[param]["label"]
        for val in vals:
            display_val = _canonical_aspect_label(val) if (param == "aspect" and val != NA_VALUE) else val
            active_pills.append({"param": param, "value": val, "label": f"{label}: {display_val}"})
    source_labels = dict(Beetles.LabelSource.choices)
    lock_labels = dict(LOCK_STATUS_CHOICES)
    upload_source_labels = dict(UPLOAD_SOURCE_CHOICES)
    roi_filter_labels = dict(ROI_FILTER_CHOICES)
    has_active_filters = bool(
        q
        or active_pills
        or photographer
        or source
        or lock_status
        or upload_source
        or roi_filter
        or why
    )

    clean_full_path = _clean_full_path(request)
    clear_upload_source_query = (
        _strip_params_query(request, "upload_source", "from_ai") if upload_source_has_legacy else ""
    )
    clear_roi_filter_query = (
        _strip_params_query(request, "roi_filter", "overlapping_rois") if roi_filter_has_legacy else ""
    )
    ssr_query = _clean_query_dict(request)
    ssr_query["ssr"] = "1"
    ssr_fallback_url = f"{request.path}?{ssr_query.urlencode()}"
    bulk_cache_ver = _cache_version()

    is_partial = (
        request.GET.get("partial") == "1"
        or request.headers.get("x-requested-with") == "XMLHttpRequest"
    )
    wants_ssr = request.GET.get("ssr") == "1"

    base_context = {
        "q": q,
        "source": source,
        "source_label": source_labels.get(source, ""),
        "types_only": types_only,
        "upload_source": upload_source,
        "upload_source_label": upload_source_labels.get(upload_source, ""),
        "upload_source_choices": UPLOAD_SOURCE_CHOICES,
        "upload_source_has_legacy": upload_source_has_legacy,
        "clear_upload_source_query": clear_upload_source_query,
        "roi_filter": roi_filter,
        "roi_filter_label": roi_filter_labels.get(roi_filter, ""),
        "roi_filter_choices": ROI_FILTER_CHOICES,
        "roi_filter_has_legacy": roi_filter_has_legacy,
        "clear_roi_filter_query": clear_roi_filter_query,
        "photographer": photographer,
        "lock_status": lock_status,
        "lock_status_label": lock_labels.get(lock_status, ""),
        "lock_status_choices": LOCK_STATUS_CHOICES,
        "why": why,
        "why_label": dict(review_order.WHY_CHOICES).get(why, ""),
        "why_choices": review_order.WHY_CHOICES,
        "sort": sort,
        "sort_choices": SORT_CHOICES,
        "default_sort": DEFAULT_SORT,
        "active_filter_count": drawer_filter_count,
        "active_pills": active_pills,
        "has_active_filters": has_active_filters,
        "sources": Beetles.LabelSource.choices,
        "clean_full_path": clean_full_path,
        "ssr_fallback_url": ssr_fallback_url,
        "bulk_cache_ver": bulk_cache_ver,
        "filters_url": reverse("bulk_validate_filters"),
    }

    # Fast-shell initial navigation: paint the full layout and skeleton cards immediately with zero
    # specimen/pagination/facet DB queries, then hydrate results via AJAX and preload filters lazily.
    if not is_partial and not wants_ssr:
        context = {
            **base_context,
            "shell_mode": True,
            "is_partial": False,
            "page": None,
            "total": None,
            "next_page_url": "",
            "filter_groups": _build_filter_shells(active_facets),
            "photographer_options": [],
        }
        response = render(request, "beetles/bulk_validate.html", context)
        patch_vary_headers(response, ("X-Requested-With",))
        return response

    now = timezone.now()
    images = unvalidated_images(
        q,
        source,
        False,
        types_only,
        photographer,
        filters=active_facets,
        lock_status=lock_status,
        upload_source=upload_source,
        roi_filter=roi_filter,
        why=why,
        sort=sort,
        now=now,
    )

    paginator = Paginator(images, PER_PAGE)
    if not lock_status:
        count_key = _count_cache_key(bulk_cache_ver, params)
        cached_total = cache.get(count_key)
        if cached_total is not None:
            paginator.count = cached_total
        else:
            cached_total = paginator.count
            cache.set(count_key, cached_total, BULK_VALIDATE_COUNT_TTL)

    page = paginator.get_page(request.GET.get("page"))
    if paginator.count:
        top_pred_qs = ModelPrediction.objects.filter(roi_id=OuterRef("pk")).order_by("-confidence", "-created_at")
        roi_qs = (
            Beetles.objects.filter(is_deleted=False)
            .select_related("taxon")
            .annotate(
                best_ai_conf=Max("predictions__confidence"),
                top_ai_species_name=Subquery(top_pred_qs.values("taxon__scientific_name")[:1]),
                top_ai_species_id=Subquery(top_pred_qs.values("valid_species_id")[:1]),
            )
            .order_by("bbox_y", "bbox_x", "pk")
        )
        page.object_list = list(
            page.object_list.prefetch_related(Prefetch("specimens", queryset=roi_qs, to_attr="active_rois"))
        )
        _attach_lock_info(page.object_list, request.user, now)
        missing_aspect_roi_ids = [
            roi.id
            for image in page.object_list
            for roi in image.active_rois
            if roi.bbox_x is not None
            and not orient_game_rules.is_propagatable(orient_game_rules.canonical_orientation(roi.aspect))
        ]
        page_orient_props = (
            orient_game_scores.orient_proposals(
                roi_ids=missing_aspect_roi_ids, include_reviewed=False, only_settled=True,
            )
            if missing_aspect_roi_ids
            else {}
        )
        for image in page.object_list:
            annotate_caption(
                image,
                orient_proposals=page_orient_props,
            )
        reasons = review_order.explain([image.pk for image in page.object_list], without_ai=True)
        for image in page.object_list:
            image.why_review = reasons.get(image.pk, "")
    else:
        page.object_list = []

    next_page_url = ""
    if page.has_next():
        next_query = _clean_query_dict(request)
        next_query["page"] = page.next_page_number()
        next_page_url = f"{request.path}?{next_query.urlencode()}"

    if is_partial:
        filter_groups = None
        photographer_options = []
    else:
        filter_groups, photographer_options = _get_cached_filter_groups(active_facets)

    context = {
        **base_context,
        "shell_mode": False,
        "is_partial": is_partial,
        "page": page,
        "total": paginator.count,
        "next_page_url": next_page_url,
        "filter_groups": filter_groups,
        "photographer_options": photographer_options,
    }

    if is_partial:
        response = render(request, "beetles/includes/bulk_validate_results.html", context)
        response["Cache-Control"] = "private, no-store"
        patch_vary_headers(response, ("X-Requested-With",))
        return response

    response = render(request, "beetles/bulk_validate.html", context)
    patch_vary_headers(response, ("X-Requested-With",))
    return no_cache_with_samples(request, response)
