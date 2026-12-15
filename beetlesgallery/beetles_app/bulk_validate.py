"""
Bulk validation (Data Management): a list of unvalidated images with their boxes and names, for someone granted
"Bulk validate" to check by eye and validate many at once. Validating an image validates every boxed ROI on it
(ImageAsset.validate), exactly as the annotation page's "Validate all" does.
"""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from . import identification
from .areas import BULK_VALIDATE, area_required
from .models import IMAGE_VALIDATED, Beetles, ImageAsset, record_roi_history

PER_PAGE = 48
MAX_AT_ONCE = 500


def unvalidated_images(q="", source="", named_only=False, types_only=False, photographer=""):
    """
    Unvalidated images that have at least one box (only those can be validated), newest first. ``types_only`` keeps
    images of type specimens (any type status, as the gallery's "Type Specimen" filter); ``photographer`` is "contains".
    """
    rois = Beetles.objects.filter(is_deleted=False)
    images = ImageAsset.objects.filter(is_deleted=False, is_validated=False).filter(
        Exists(rois.filter(image_asset=OuterRef("pk"), bbox_x__isnull=False)))
    if q:
        named = rois.filter(image_asset=OuterRef("pk")).filter(
            Q(taxon__scientific_name__icontains=q) | Q(depicts_name_verbatim__icontains=q))
        images = images.filter(Q(Exists(named)) | Q(image_institution__icontains=q) | Q(full_path_at_import__icontains=q))
    if source:
        images = images.filter(Exists(rois.filter(image_asset=OuterRef("pk"), label_source=source)))
    if named_only:
        images = images.exclude(Exists(rois.filter(image_asset=OuterRef("pk"), taxon__isnull=True)))
    if types_only:
        typed = rois.filter(image_asset=OuterRef("pk")).exclude(
            Q(specimen_type_status__isnull=True) | Q(specimen_type_status=""))
        images = images.filter(Exists(typed))
    if photographer:
        images = images.filter(photographer__icontains=photographer)
    return images.order_by("-created_at", "pk")


def annotate_caption(image):
    """
    Set what the card's caption shows (bulk-boxes, #618): the species name when every named box agrees on one, how
    many boxes there are (validating the image validates each of them) and how many (if any) have no name yet.
    Needs ``image.active_rois`` (prefetched); an ROI without a box is not counted (it is not validated either).
    """
    boxes = [roi for roi in image.active_rois if roi.bbox_x is not None]
    names = {roi.taxon.scientific_name for roi in boxes if roi.taxon_id}
    image.box_count = len(boxes)
    image.unnamed_count = sum(1 for roi in boxes if not roi.taxon_id)
    image.caption_name = next(iter(names)) if len(names) == 1 else None
    return image


@area_required(BULK_VALIDATE)
def bulk_validate(request):
    if request.method == "POST":
        ids = request.POST.getlist("image")[:MAX_AT_ONCE]
        done = 0
        if ids:
            with transaction.atomic():
                image_ids = list(unvalidated_images().filter(pk__in=ids).values_list("pk", flat=True))
                if image_ids:
                    now = timezone.now()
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
        else:
            messages.info(request, "Nothing was selected, so nothing was validated.")
        next_url = request.POST.get("next") or ""
        if url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(next_url)
        return redirect(reverse("bulk_validate"))

    q = (request.GET.get("q") or "").strip()[:100]
    source = request.GET.get("source") or ""
    if source not in Beetles.LabelSource.values:
        source = ""
    named_only = request.GET.get("named") == "1"
    types_only = request.GET.get("types") == "1"
    photographer = (request.GET.get("photographer") or "").strip()[:100]
    images = unvalidated_images(q, source, named_only, types_only, photographer)
    page = Paginator(images, PER_PAGE).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list.prefetch_related(Prefetch(
        "specimens", queryset=Beetles.objects.filter(is_deleted=False).select_related("taxon").order_by("bbox_y", "bbox_x"),
        to_attr="active_rois")))
    for image in page.object_list:
        annotate_caption(image)
    return render(request, "beetles/bulk_validate.html", {
        "page": page, "q": q, "source": source, "named_only": named_only, "types_only": types_only,
        "photographer": photographer,
        "sources": Beetles.LabelSource.choices, "total": page.paginator.count,
    })
