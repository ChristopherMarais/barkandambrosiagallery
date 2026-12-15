"""
Multi-validate (Images -> Multi-validate): a list of unvalidated images with their boxes and names, for someone
granted "Bulk validate" to review by eye and validate many at once. Validating an image validates every boxed ROI
on it (matching ImageAsset.validate), and never validates images currently open/locked in Annotate (even by the
same user).
"""
from collections import defaultdict
from datetime import timedelta

from django.contrib import messages
from django.contrib.postgres.aggregates import ArrayAgg
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, ExpressionWrapper, F, FloatField, OuterRef, Prefetch, Q, Subquery, Value
from django.db.models.functions import Greatest, Least, Lower, Trim
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from . import identification
from .areas import BULK_VALIDATE, area_required
from .classify_assist import AI_PAGE_INSTITUTION
from .models import IMAGE_VALIDATED, Beetles, ImageAsset, ImageLock, ModelPrediction, record_roi_history

PER_PAGE = 48
MAX_AT_ONCE = 500
NA_VALUE = "None"
OVERLAP_IOU_THRESHOLD = 0.50
OVERLAP_IOU_EPSILON = 1e-9
DEFAULT_AI_MAX_CONF = 0.70

AI_CONF_CHOICES = (
    ("0.50", "< 50%"),
    ("0.70", "< 70%"),
    ("0.80", "< 80%"),
    ("0.90", "< 90%"),
)

LOCK_STATUS_CHOICES = (
    ("available", "Available (not locked)"),
    ("locked", "Open in Annotate"),
)

FACET_FILTERS = (
    {"category": "Taxonomy", "param": "subfamily", "scope": "taxon", "field": "subfamily", "label": "Subfamily"},
    {"category": "Taxonomy", "param": "tribe", "scope": "taxon", "field": "tribe", "label": "Tribe"},
    {"category": "Taxonomy", "param": "genus", "scope": "taxon", "field": "genus", "label": "Genus"},
    {"category": "Taxonomy", "param": "species", "scope": "taxon", "field": "species", "label": "Species"},
    {"category": "Collection", "param": "country", "scope": "roi", "field": "collection_country", "label": "Country"},
    {"category": "Collection", "param": "sex", "scope": "roi", "field": "specimen_sex", "label": "Sex"},
    {"category": "Collection", "param": "type_status", "scope": "roi", "field": "specimen_type_status", "label": "Type status"},
    {"category": "Image & ROI Details", "param": "institution", "scope": "image", "field": "image_institution", "label": "Institution"},
    {"category": "Image & ROI Details", "param": "aspect", "scope": "roi", "field": "aspect", "label": "Aspect"},
)
FACET_BY_PARAM = {cfg["param"]: cfg for cfg in FACET_FILTERS}
FILTER_CATEGORIES = ("Taxonomy", "Collection", "Image & ROI Details")


def active_locks_qs(now=None):
    """Non-expired annotation locks (updated within ImageLock.LOCK_TIMEOUT_MINUTES)."""
    cutoff = (now or timezone.now()) - timedelta(minutes=ImageLock.LOCK_TIMEOUT_MINUTES)
    return ImageLock.objects.filter(updated_at__gte=cutoff)


def _parse_ai_max_conf(raw):
    if raw in (None, ""):
        return DEFAULT_AI_MAX_CONF
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_AI_MAX_CONF
    if 0.0 < val <= 1.0:
        return val
    return DEFAULT_AI_MAX_CONF


def _best_ai_confidence_subquery():
    return (
        ModelPrediction.objects.filter(roi_id=OuterRef("pk"))
        .order_by("-confidence")
        .values("confidence")[:1]
    )


def _conflicting_specimen_rois(rois):
    """
    Active ROIs on the outer ImageAsset with non-empty depicts_specimen and depicts_valid_name_id where another
    non-deleted ROI anywhere in the database shares the same normalized depicts_specimen (case-insensitive, trimmed)
    with a different non-empty depicts_valid_name_id.
    """
    conflicting_specimens = (
        Beetles.objects.filter(is_deleted=False)
        .filter(Q(image_asset__isnull=True) | Q(image_asset__is_deleted=False))
        .exclude(depicts_specimen__isnull=True)
        .exclude(depicts_valid_name_id__isnull=True)
        .annotate(
            norm_specimen=Lower(Trim("depicts_specimen")),
            norm_name=Trim("depicts_valid_name_id"),
        )
        .exclude(norm_specimen="")
        .exclude(norm_name="")
        .values("norm_specimen")
        .annotate(distinct_species=Count("norm_name", distinct=True))
        .filter(distinct_species__gt=1)
        .values("norm_specimen")
    )
    return (
        rois.filter(image_asset=OuterRef("pk"))
        .exclude(depicts_specimen__isnull=True)
        .exclude(depicts_valid_name_id__isnull=True)
        .annotate(
            norm_specimen=Lower(Trim("depicts_specimen")),
            norm_name=Trim("depicts_valid_name_id"),
        )
        .exclude(norm_specimen="")
        .exclude(norm_name="")
        .filter(norm_specimen__in=conflicting_specimens)
    )


def _overlapping_roi_pairs():
    """
    Active boxed ROIs on the outer ImageAsset where another distinct active boxed ROI on the same image
    (r1.id < r2.id) overlaps heavily with IoU >= OVERLAP_IOU_THRESHOLD (0.50).
    """
    boxed_valid = Beetles.objects.filter(
        is_deleted=False,
        bbox_x__isnull=False,
        bbox_y__isnull=False,
        bbox_width__gt=0,
        bbox_height__gt=0,
    )
    threshold = OVERLAP_IOU_THRESHOLD - OVERLAP_IOU_EPSILON
    r2_overlap = (
        boxed_valid.filter(
            image_asset_id=OuterRef("image_asset_id"),
            id__gt=OuterRef("id"),
        )
        .annotate(
            inter_w=Greatest(
                Value(0.0, output_field=FloatField()),
                Least(F("bbox_x") + F("bbox_width"), OuterRef("r1_x2"))
                - Greatest(F("bbox_x"), OuterRef("bbox_x")),
            ),
            inter_h=Greatest(
                Value(0.0, output_field=FloatField()),
                Least(F("bbox_y") + F("bbox_height"), OuterRef("r1_y2"))
                - Greatest(F("bbox_y"), OuterRef("bbox_y")),
            ),
        )
        .annotate(
            inter_area=ExpressionWrapper(F("inter_w") * F("inter_h"), output_field=FloatField()),
            union_area=ExpressionWrapper(
                (F("bbox_width") * F("bbox_height"))
                + OuterRef("r1_area")
                - (F("inter_w") * F("inter_h")),
                output_field=FloatField(),
            ),
        )
        .filter(
            inter_area__gt=0.0,
            inter_area__gte=ExpressionWrapper(
                Value(threshold, output_field=FloatField()) * F("union_area"),
                output_field=FloatField(),
            ),
        )
    )
    return (
        boxed_valid.filter(image_asset=OuterRef("pk"))
        .annotate(
            r1_x2=ExpressionWrapper(F("bbox_x") + F("bbox_width"), output_field=FloatField()),
            r1_y2=ExpressionWrapper(F("bbox_y") + F("bbox_height"), output_field=FloatField()),
            r1_area=ExpressionWrapper(F("bbox_width") * F("bbox_height"), output_field=FloatField()),
        )
        .filter(Exists(r2_overlap))
    )


def _low_ai_confidence_rois(rois, ai_max_conf):
    """Active boxed ROIs on the outer ImageAsset whose highest-confidence ModelPrediction is below ai_max_conf."""
    return (
        rois.filter(image_asset=OuterRef("pk"), bbox_x__isnull=False)
        .annotate(best_ai_conf=Subquery(_best_ai_confidence_subquery(), output_field=FloatField()))
        .filter(best_ai_conf__isnull=False, best_ai_conf__lt=ai_max_conf)
    )


def unvalidated_images(
    q="",
    source="",
    named_only=False,
    types_only=False,
    photographer="",
    *,
    filters=None,
    lock_status="",
    specimen_conflict=False,
    overlapping_rois=False,
    low_ai_confidence=False,
    ai_max_conf=DEFAULT_AI_MAX_CONF,
    from_ai=False,
    now=None,
):
    """
    Unvalidated images that have at least one box (only those can be validated), newest first. Supports backwards-
    compatible params (``q``, ``source``, ``named_only``, ``types_only``, ``photographer``), ROI-oriented facets,
    annotation lock status, hard-to-validate filters, and filtering to images added via AI identification.
    """
    rois = Beetles.objects.filter(is_deleted=False)
    images = ImageAsset.objects.filter(is_deleted=False, is_validated=False).filter(
        Exists(rois.filter(image_asset=OuterRef("pk"), bbox_x__isnull=False))
    )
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

    if specimen_conflict:
        images = images.filter(Exists(_conflicting_specimen_rois(rois)))
    if overlapping_rois:
        images = images.filter(Exists(_overlapping_roi_pairs()))
    if low_ai_confidence:
        images = images.filter(Exists(_low_ai_confidence_rois(rois, ai_max_conf)))
    if from_ai:
        images = images.filter(
            Q(full_path_at_import__startswith="classifier/")
            | Q(image_institution=AI_PAGE_INSTITUTION)
        )

    return images.order_by("-created_at", "pk")


def _build_filter_groups(active_facets):
    """
    Build collapsible filter drawer options across all currently unvalidated images with boxes in one SQL
    aggregate query (plus photographer autocomplete suggestions).
    """
    base_pool = ImageAsset.objects.filter(is_deleted=False, is_validated=False).filter(
        Exists(Beetles.objects.filter(is_deleted=False, image_asset=OuterRef("pk"), bbox_x__isnull=False))
    )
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

    grouped = defaultdict(list)
    for cfg in FACET_FILTERS:
        param = cfg["param"]
        selected = active_facets.get(param, [])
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
        })

    photographers = []
    for raw in stats.get("o_photographers") or []:
        val = str(raw).strip()
        if val and val not in photographers:
            photographers.append(val)

    return [(cat, grouped[cat]) for cat in FILTER_CATEGORIES], photographers


def annotate_caption(image, ai_max_conf=DEFAULT_AI_MAX_CONF):
    """
    Set what the card shows (bulk-boxes, #618): the species name when every named box agrees on one, how
    many boxes there are (validating the image validates each of them), how many (if any) have no name yet,
    lowest AI prediction confidence (if any), and aspect-ratio framing metadata for accurate box alignment.
    Needs ``image.active_rois`` (prefetched); an ROI without a box is not counted (it is not validated either).
    """
    boxes = [roi for roi in image.active_rois if roi.bbox_x is not None]
    names = {roi.taxon.scientific_name for roi in boxes if roi.taxon_id}
    image.box_count = len(boxes)
    image.unnamed_count = sum(1 for roi in boxes if not roi.taxon_id)
    image.caption_name = next(iter(names)) if len(names) == 1 else None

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
                    changed_roi_ids = list(boxed_rois.filter(bbox_is_validated=False).values_list("id", flat=True))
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
                    done = len(updated_images)
        if done:
            messages.success(request, f"Validated {done} image{'s' if done != 1 else ''} and their boxed ROIs.")
        if skipped_locked:
            messages.warning(
                request,
                f"Skipped {skipped_locked} image{'s' if skipped_locked != 1 else ''} currently open in Annotate.",
            )
        if not done and not skipped_locked:
            messages.info(request, "Nothing was selected, so nothing was validated.")
        next_url = request.POST.get("next") or ""
        if url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(next_url)
        return redirect(reverse("bulk_validate"))

    now = timezone.now()
    q = (request.GET.get("q") or "").strip()[:100]
    source = request.GET.get("source") or ""
    if source not in Beetles.LabelSource.values:
        source = ""
    named_only = request.GET.get("named") == "1"
    types_only = request.GET.get("types") == "1"
    photographer = (request.GET.get("photographer") or "").strip()[:100]
    lock_status = request.GET.get("lock_status") or ""
    if lock_status not in ("available", "locked"):
        lock_status = ""

    specimen_conflict = request.GET.get("specimen_conflict") == "1"
    overlapping_rois = request.GET.get("overlapping_rois") == "1"
    low_ai_confidence = request.GET.get("low_ai_confidence") == "1"
    from_ai = (request.GET.get("from_ai") or "").strip().lower() in ("1", "yes", "true")
    ai_max_conf = _parse_ai_max_conf(request.GET.get("ai_max_conf"))
    ai_max_conf_str = f"{ai_max_conf:.2f}"
    ai_max_conf_pct = round(ai_max_conf * 100)

    active_facets = {}
    for cfg in FACET_FILTERS:
        vals = [v.strip() for v in request.GET.getlist(cfg["param"]) if v.strip()]
        if vals:
            active_facets[cfg["param"]] = vals

    images = unvalidated_images(
        q,
        source,
        named_only,
        types_only,
        photographer,
        filters=active_facets,
        lock_status=lock_status,
        specimen_conflict=specimen_conflict,
        overlapping_rois=overlapping_rois,
        low_ai_confidence=low_ai_confidence,
        ai_max_conf=ai_max_conf,
        from_ai=from_ai,
        now=now,
    )
    page = Paginator(images, PER_PAGE).get_page(request.GET.get("page"))
    roi_qs = (
        Beetles.objects.filter(is_deleted=False)
        .select_related("taxon")
        .annotate(best_ai_conf=Subquery(_best_ai_confidence_subquery(), output_field=FloatField()))
        .order_by("bbox_y", "bbox_x")
    )
    page.object_list = list(page.object_list.prefetch_related(Prefetch("specimens", queryset=roi_qs, to_attr="active_rois")))
    _attach_lock_info(page.object_list, request.user, now)
    for image in page.object_list:
        annotate_caption(image, ai_max_conf=ai_max_conf)

    filter_groups, photographer_options = _build_filter_groups(active_facets)
    drawer_filter_count = (
        sum(len(vals) for vals in active_facets.values())
        + int(bool(photographer))
        + int(bool(source))
        + int(bool(lock_status))
        + int(named_only)
        + int(types_only)
        + int(from_ai)
    )
    active_pills = []
    for param, vals in active_facets.items():
        label = FACET_BY_PARAM[param]["label"]
        for val in vals:
            active_pills.append({"param": param, "value": val, "label": f"{label}: {val}"})
    source_labels = dict(Beetles.LabelSource.choices)
    lock_labels = dict(LOCK_STATUS_CHOICES)
    has_active_filters = bool(
        q
        or active_pills
        or photographer
        or source
        or lock_status
        or named_only
        or types_only
        or specimen_conflict
        or overlapping_rois
        or low_ai_confidence
        or from_ai
    )
    ai_conf_choices = list(AI_CONF_CHOICES)
    if all(choice_val != ai_max_conf_str for choice_val, _ in ai_conf_choices):
        ai_conf_choices.append((ai_max_conf_str, f"< {ai_max_conf_pct}%"))

    return render(request, "beetles/bulk_validate.html", {
        "page": page,
        "q": q,
        "source": source,
        "source_label": source_labels.get(source, ""),
        "named_only": named_only,
        "types_only": types_only,
        "photographer": photographer,
        "photographer_options": photographer_options,
        "lock_status": lock_status,
        "lock_status_label": lock_labels.get(lock_status, ""),
        "lock_status_choices": LOCK_STATUS_CHOICES,
        "specimen_conflict": specimen_conflict,
        "overlapping_rois": overlapping_rois,
        "low_ai_confidence": low_ai_confidence,
        "from_ai": from_ai,
        "ai_max_conf": ai_max_conf,
        "ai_max_conf_str": ai_max_conf_str,
        "ai_max_conf_pct": ai_max_conf_pct,
        "ai_conf_choices": ai_conf_choices,
        "filter_groups": filter_groups,
        "active_filter_count": drawer_filter_count,
        "active_pills": active_pills,
        "has_active_filters": has_active_filters,
        "sources": Beetles.LabelSource.choices,
        "total": page.paginator.count,
    })
