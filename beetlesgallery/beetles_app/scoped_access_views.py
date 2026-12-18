"""
Superuser-only views and context builders for managing object-level scoped assignments:
  - ImageAssignment (from Image Browser selections/filters AND Account -> Access)
  - TaxonAssignment (per-taxon-branch taxonomy fact editing from Account -> Access)
  - AssignmentAuditLog visibility

Every single view in this module strictly requires an active, authenticated superuser.
All mutations delegate to beetles_app.scoped_access service functions so target-user
checks, Taxon/Section allowlists, soft-delete guards, and AssignmentAuditLog entries
are always enforced centrally.
"""
from functools import wraps
import json
import re
import uuid

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ValidationError
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Count, Max, Prefetch, Q
from django.http import HttpResponseForbidden, JsonResponse, QueryDict
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import scoped_access
from .knowledge_models import KnowledgeFact
from .models import (
    AssignmentAuditLog,
    Beetles,
    ImageAsset,
    ImageAssignment,
    Taxon,
    TaxonAssignment,
    UploadBatch,
)
from .views import _filtered_gallery_beetles_queryset, _parse_gallery_query_dict

MAX_BULK_ASSIGN_IMAGES = 5000
TAXON_SEARCH_LIMIT = 30
USER_IMAGES_PAGE_SIZE = 50

_SECTION_LABELS = dict(KnowledgeFact.Section.choices)
_UUID_SPLIT_RE = re.compile(r"[\s,;]+")


def _wants_json(request) -> bool:
    accept = request.headers.get("Accept", "")
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in accept
        or (request.content_type or "").startswith("application/json")
    )


def _assignments_redirect():
    return redirect(f"{reverse('access_switches')}#assignments")


def _error_response(request, message: str, *, status: int = 400):
    if _wants_json(request):
        return JsonResponse({"ok": False, "error": message}, status=status)
    messages.error(request, message)
    return _assignments_redirect()


def _extract_payload(request):
    if (request.content_type or "").startswith("application/json"):
        raw = request.body
        if not raw or not raw.strip():
            return {}, None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "Invalid JSON request body."
        if not isinstance(parsed, dict):
            return None, "Request body must be a JSON object."
        return parsed, None
    return request.POST, None


def _parse_bool_flag(raw) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _extract_raw_id_tokens(data, request) -> list[str]:
    """Extract UUID candidate tokens from JSON arrays, form multi-values, or delimited strings."""
    if isinstance(data, QueryDict):
        raw_values = data.getlist("image_asset_ids") + data.getlist("image_asset_ids[]")
        raw_text = data.get("image_asset_ids_text", "")
        if raw_text:
            raw_values.append(raw_text)
    else:
        val = data.get("image_asset_ids")
        if val is None:
            val = data.get("image_asset_ids_text")
        if isinstance(val, (list, tuple)):
            raw_values = [str(item) for item in val]
        elif val is None:
            raw_values = []
        else:
            raw_values = [str(val)]

    tokens = []
    for chunk in raw_values:
        for part in _UUID_SPLIT_RE.split(str(chunk or "").strip()):
            cleaned = part.strip()
            if cleaned:
                tokens.append(cleaned)
    return tokens


def _parse_uuid_tokens(tokens: list[str]) -> tuple[list[uuid.UUID], int]:
    """Parse deduplicated valid UUIDs and count any invalid tokens without raising."""
    valid: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    invalid_count = 0
    for token in tokens:
        try:
            uid = uuid.UUID(token)
        except (ValueError, AttributeError, TypeError):
            invalid_count += 1
            continue
        if uid not in seen:
            seen.add(uid)
            valid.append(uid)
    return valid, invalid_count


def _resolve_user(raw_user_id, *, require_active: bool = True):
    User = get_user_model()
    try:
        uid = int(str(raw_user_id or "").strip())
    except (ValueError, TypeError):
        return None, "Choose a valid user account."
    qs = User.objects.filter(pk=uid)
    if require_active:
        qs = qs.filter(is_active=True)
    user = qs.first()
    if user is None:
        if require_active:
            return None, "Target user must be an active account."
        return None, "Target user was not found."
    return user, None


def superuser_required(view_func):
    """
    Strictly require an active, authenticated superuser.
    Anonymous HTML requests redirect to login; anonymous JSON/AJAX requests and all
    authenticated non-superusers or inactive accounts always receive HTTP 403.
    """
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        user = getattr(request, "user", None)
        if not getattr(user, "is_authenticated", False):
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "Authentication required."}, status=403)
            return redirect_to_login(request.get_full_path(), "login")
        if not (getattr(user, "is_active", False) and getattr(user, "is_superuser", False)):
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "Superuser access required."}, status=403)
            return HttpResponseForbidden("Superuser access required.")
        return view_func(request, *args, **kwargs)

    return wrapped


def _format_taxon_sections(sections) -> str:
    if not sections:
        return "All sections"
    return ", ".join(_SECTION_LABELS.get(key, key) for key in sections)


def build_access_assignments_context() -> dict:
    """
    Build bounded, zero-N+1 context for the Scoped assignments section on Account -> Access.
    """
    User = get_user_model()
    assignable_users = list(
        User.objects.filter(is_active=True)
        .order_by("username")
        .values("id", "username", "email")
    )

    # 1. Per-user image assignment & upload counts
    assign_stats = {
        row["user_id"]: row
        for row in ImageAssignment.objects.filter(image_asset__is_deleted=False)
        .values("user_id")
        .annotate(
            assigned_total=Count("id"),
            assigned_validated=Count("id", filter=Q(image_asset__is_validated=True)),
            latest_at=Max("assigned_at"),
        )
    }
    latest_notes = {
        row["user_id"]: row["note"]
        for row in ImageAssignment.objects.filter(image_asset__is_deleted=False)
        .exclude(note="")
        .order_by("user_id", "-assigned_at", "-id")
        .distinct("user_id")
        .values("user_id", "note")
    }
    upload_stats = {
        row["added_by_id"]: row
        for row in ImageAsset.objects.filter(is_deleted=False, added_by__isnull=False)
        .values("added_by_id")
        .annotate(
            uploaded_total=Count("id"),
            uploaded_validated=Count("id", filter=Q(is_validated=True)),
        )
    }

    summary_user_ids = set(assign_stats.keys()) | set(upload_stats.keys())
    users_by_id = (
        {
            u.pk: u
            for u in User.objects.filter(pk__in=summary_user_ids).only(
                "id", "username", "is_active", "is_superuser"
            )
        }
        if summary_user_ids
        else {}
    )

    image_assignment_summaries = []
    for uid in summary_user_ids:
        u = users_by_id.get(uid)
        if u is None:
            continue
        a_row = assign_stats.get(uid) or {}
        u_row = upload_stats.get(uid) or {}
        assigned_total = a_row.get("assigned_total", 0)
        assigned_validated = a_row.get("assigned_validated", 0)
        uploaded_total = u_row.get("uploaded_total", 0)
        uploaded_validated = u_row.get("uploaded_validated", 0)
        image_assignment_summaries.append({
            "user": u,
            "assigned_total": assigned_total,
            "assigned_editable": assigned_total - assigned_validated,
            "assigned_validated": assigned_validated,
            "uploaded_total": uploaded_total,
            "uploaded_editable": uploaded_total - uploaded_validated,
            "uploaded_validated": uploaded_validated,
            "latest_note": latest_notes.get(uid, ""),
        })

    image_assignment_summaries.sort(
        key=lambda r: (-r["assigned_total"], -r["uploaded_total"], r["user"].username.lower())
    )

    # 2. Recent upload batches containing live images
    upload_batches = list(
        UploadBatch.objects.select_related("uploaded_by")
        .annotate(live_image_count=Count("image_assets", filter=Q(image_assets__is_deleted=False)))
        .filter(live_image_count__gt=0)
        .order_by("-created_at")[:100]
    )

    # 3. Distinct institutions for criteria assignment filter
    assignment_institutions = list(
        ImageAsset.objects.filter(is_deleted=False)
        .exclude(image_institution__isnull=True)
        .exclude(image_institution="")
        .values_list("image_institution", flat=True)
        .distinct()
        .order_by("image_institution")[:300]
    )

    # 4. Active TaxonAssignments with resolved species labels
    raw_taxon_assignments = list(
        TaxonAssignment.objects.select_related("user", "assigned_by").order_by(
            "user__username", "rank", "taxon_value"
        )
    )
    species_ids = [
        ta.taxon_value for ta in raw_taxon_assignments if ta.rank == TaxonAssignment.Rank.SPECIES
    ]
    species_names = (
        dict(
            Taxon.objects.filter(valid_species_id__in=species_ids).values_list(
                "valid_species_id", "scientific_name"
            )
        )
        if species_ids
        else {}
    )
    taxon_assignments = []
    for ta in raw_taxon_assignments:
        if ta.rank == TaxonAssignment.Rank.SPECIES:
            sci = species_names.get(ta.taxon_value) or ""
            taxon_display = f"{sci} ({ta.taxon_value})" if sci else ta.taxon_value
        else:
            taxon_display = ta.taxon_value
        taxon_assignments.append({
            "id": ta.pk,
            "user": ta.user,
            "rank": ta.rank,
            "rank_label": ta.get_rank_display(),
            "taxon_value": ta.taxon_value,
            "taxon_display": taxon_display,
            "is_italic": ta.rank in (TaxonAssignment.Rank.GENUS, TaxonAssignment.Rank.SPECIES),
            "sections": list(ta.sections or []),
            "sections_display": _format_taxon_sections(ta.sections),
            "note": ta.note,
            "assigned_by": ta.assigned_by,
            "assigned_at": ta.assigned_at,
        })

    # 5. Latest 30 assignment audit log records
    assignment_audit_logs = list(
        AssignmentAuditLog.objects.select_related("actor", "target_user").order_by(
            "-created_at", "-id"
        )[:30]
    )

    return {
        "assignable_users": assignable_users,
        "image_assignment_summaries": image_assignment_summaries,
        "upload_batches": upload_batches,
        "assignment_institutions": assignment_institutions,
        "taxon_assignments": taxon_assignments,
        "taxon_rank_choices": TaxonAssignment.Rank.choices,
        "fact_section_choices": KnowledgeFact.Section.choices,
        "assignment_audit_logs": assignment_audit_logs,
        "max_bulk_assign_images": MAX_BULK_ASSIGN_IMAGES,
    }


@superuser_required
@require_POST
@never_cache
def scoped_assign_images(request):
    """
    Assign live ImageAssets to an active user via one of:
      - mode="ids": explicit image_asset_ids list or delimited UUID text
      - mode="batch": all live ImageAssets from upload_batch_id
      - mode="browser_filter": all live ImageAssets matching an active Image Browser filter_query
      - mode="criteria": all live ImageAssets matching institution and/or taxon branch (+ optional unvalidated_only)
    """
    data, parse_err = _extract_payload(request)
    if parse_err is not None:
        return _error_response(request, parse_err, status=400)

    target_user, user_err = _resolve_user(data.get("user_id"), require_active=True)
    if user_err is not None:
        return _error_response(request, user_err, status=400)

    mode = str(data.get("mode") or "ids").strip().lower()
    note = str(data.get("note") or "").replace("\x00", "").strip()[:255]
    invalid_count = 0

    if mode == "ids":
        tokens = _extract_raw_id_tokens(data, request)
        valid_uuids, invalid_count = _parse_uuid_tokens(tokens)
        if not valid_uuids:
            detail = (
                f"No valid image UUIDs found (ignored {invalid_count} invalid entr{'y' if invalid_count == 1 else 'ies'})."
                if invalid_count
                else "Provide at least one image ID to assign."
            )
            return _error_response(request, detail, status=400)
        if len(valid_uuids) > MAX_BULK_ASSIGN_IMAGES:
            return _error_response(
                request,
                f"You can assign at most {MAX_BULK_ASSIGN_IMAGES} images per request.",
                status=400,
            )
        asset_ids = list(
            ImageAsset.objects.filter(id__in=valid_uuids, is_deleted=False).values_list("id", flat=True)
        )
        if not asset_ids:
            return _error_response(request, "No live images matched the provided IDs.", status=400)

    elif mode == "batch":
        raw_batch_id = str(data.get("upload_batch_id") or "").strip()
        try:
            batch_uuid = uuid.UUID(raw_batch_id)
        except (ValueError, TypeError, AttributeError):
            return _error_response(request, "Choose a valid upload batch.", status=400)
        if not UploadBatch.objects.filter(pk=batch_uuid).exists():
            return _error_response(request, "Selected upload batch was not found.", status=404)
        asset_ids = list(
            ImageAsset.objects.filter(upload_batch_id=batch_uuid, is_deleted=False).values_list(
                "id", flat=True
            )[: MAX_BULK_ASSIGN_IMAGES + 1]
        )
        if len(asset_ids) > MAX_BULK_ASSIGN_IMAGES:
            return _error_response(
                request,
                f"Batch exceeds the {MAX_BULK_ASSIGN_IMAGES} image per-request assignment cap.",
                status=400,
            )
        if not asset_ids:
            return _error_response(request, "Selected upload batch contains no live images.", status=400)

    elif mode == "browser_filter":
        raw_query = str(data.get("filter_query") or "").strip()
        if raw_query.startswith("?"):
            raw_query = raw_query[1:]
        qd = QueryDict(raw_query)
        params = _parse_gallery_query_dict(qd)
        if params["is_default_view"]:
            return _error_response(
                request,
                "Apply at least one Image Browser search or filter before assigning all matching images.",
                status=400,
            )
        filtered_qs, _ = _filtered_gallery_beetles_queryset(params)
        asset_ids = list(
            filtered_qs.values_list("image_asset_id", flat=True).distinct()[: MAX_BULK_ASSIGN_IMAGES + 1]
        )
        if len(asset_ids) > MAX_BULK_ASSIGN_IMAGES:
            return _error_response(
                request,
                f"Current filter matches more than {MAX_BULK_ASSIGN_IMAGES} images. Narrow your filters before bulk assigning.",
                status=400,
            )
        if not asset_ids:
            return _error_response(request, "No live images match the current filters.", status=400)

    elif mode == "criteria":
        institution = str(data.get("institution") or "").replace("\x00", "").strip()
        taxon_rank = str(data.get("taxon_rank") or "").strip().lower()
        taxon_value = str(data.get("taxon_value") or "").replace("\x00", "").strip()
        unvalidated_only = _parse_bool_flag(data.get("unvalidated_only"))

        if not institution and not taxon_value:
            return _error_response(
                request,
                "Choose an institution, a taxon branch, or both to filter images.",
                status=400,
            )
        qs = ImageAsset.objects.filter(is_deleted=False)
        if institution:
            qs = qs.filter(image_institution=institution)
        if taxon_value:
            if taxon_rank not in TaxonAssignment.Rank.values:
                return _error_response(request, "Choose a valid taxonomic rank.", status=400)
            if taxon_rank == TaxonAssignment.Rank.SPECIES:
                if not Taxon.objects.filter(valid_species_id=taxon_value).exists():
                    return _error_response(request, f"Unknown species ID: {taxon_value}", status=400)
                qs = qs.filter(
                    specimens__is_deleted=False,
                    specimens__taxon__valid_species_id=taxon_value,
                )
            else:
                if not Taxon.objects.filter(**{taxon_rank: taxon_value}).exists():
                    return _error_response(request, f"Unknown {taxon_rank}: {taxon_value}", status=400)
                qs = qs.filter(
                    specimens__is_deleted=False,
                    **{f"specimens__taxon__{taxon_rank}": taxon_value},
                )
        if unvalidated_only:
            qs = qs.filter(is_validated=False)

        asset_ids = list(qs.values_list("id", flat=True).distinct()[: MAX_BULK_ASSIGN_IMAGES + 1])
        if len(asset_ids) > MAX_BULK_ASSIGN_IMAGES:
            return _error_response(
                request,
                f"Filter matches more than {MAX_BULK_ASSIGN_IMAGES} images. Narrow the criteria before assigning.",
                status=400,
            )
        if not asset_ids:
            return _error_response(request, "No live images matched those filter criteria.", status=400)

    else:
        return _error_response(request, "Unsupported assignment mode.", status=400)

    try:
        assigned = scoped_access.assign_images(request.user, target_user, asset_ids, note=note)
    except ValidationError as exc:
        return _error_response(request, " ".join(exc.messages) or "Invalid assignment request.", status=400)

    total_matched = len(asset_ids)
    already_assigned = max(0, total_matched - assigned)
    if assigned > 0:
        msg = f"Assigned {assigned} image{'s' if assigned != 1 else ''} to {target_user.username}."
        if already_assigned:
            msg += f" ({already_assigned} already assigned.)"
    else:
        msg = f"All {total_matched} matching image{'s were' if total_matched != 1 else ' was'} already assigned to {target_user.username}."
    if invalid_count:
        msg += f" Ignored {invalid_count} invalid ID{'s' if invalid_count != 1 else ''}."

    if _wants_json(request):
        return JsonResponse({
            "ok": True,
            "assigned": assigned,
            "total_matched": total_matched,
            "already_assigned": already_assigned,
            "invalid_count": invalid_count,
            "username": target_user.username,
            "user_id": target_user.pk,
            "message": msg,
        })

    if assigned > 0:
        messages.success(request, msg)
    else:
        messages.info(request, msg)
    return _assignments_redirect()


@superuser_required
@require_POST
@never_cache
def scoped_revoke_images(request):
    """Revoke specific image assignments or all image assignments for a target user."""
    data, parse_err = _extract_payload(request)
    if parse_err is not None:
        return _error_response(request, parse_err, status=400)

    target_user, user_err = _resolve_user(data.get("user_id"), require_active=False)
    if user_err is not None:
        return _error_response(request, user_err, status=400)

    revoke_all = _parse_bool_flag(data.get("revoke_all"))
    if revoke_all:
        ids_arg = None
    else:
        tokens = _extract_raw_id_tokens(data, request)
        valid_uuids, _ = _parse_uuid_tokens(tokens)
        if not valid_uuids:
            return _error_response(request, "Specify at least one image ID to revoke.", status=400)
        ids_arg = valid_uuids

    try:
        revoked = scoped_access.revoke_images(request.user, target_user, ids_arg)
    except ValidationError as exc:
        return _error_response(request, " ".join(exc.messages) or "Invalid revoke request.", status=400)

    remaining_count = ImageAssignment.objects.filter(
        user=target_user, image_asset__is_deleted=False
    ).count()
    if revoked:
        msg = f"Revoked {revoked} image assignment{'s' if revoked != 1 else ''} from {target_user.username}."
    else:
        msg = f"No image assignments were removed for {target_user.username}."

    if _wants_json(request):
        return JsonResponse({
            "ok": True,
            "revoked": revoked,
            "remaining_count": remaining_count,
            "username": target_user.username,
            "user_id": target_user.pk,
            "message": msg,
        })

    if revoked:
        messages.success(request, msg)
    else:
        messages.info(request, msg)
    return _assignments_redirect()


@superuser_required
@require_POST
@never_cache
def scoped_assign_taxon(request):
    """Create or update a per-taxon-branch TaxonAssignment for an active user."""
    data, parse_err = _extract_payload(request)
    if parse_err is not None:
        return _error_response(request, parse_err, status=400)

    target_user, user_err = _resolve_user(data.get("user_id"), require_active=True)
    if user_err is not None:
        return _error_response(request, user_err, status=400)

    rank = str(data.get("rank") or "").strip().lower()
    taxon_value = str(data.get("taxon_value") or "").replace("\x00", "").strip()
    note = str(data.get("note") or "").replace("\x00", "").strip()[:255]

    if isinstance(data, QueryDict):
        sections = [s.strip() for s in data.getlist("sections") if s.strip()]
    else:
        raw_sections = data.get("sections")
        if raw_sections is None:
            sections = []
        elif isinstance(raw_sections, list):
            sections = [str(s).strip() for s in raw_sections if str(s).strip()]
        else:
            return _error_response(request, "Sections must be a list of section keys.", status=400)

    try:
        assignment = scoped_access.assign_taxon(
            request.user,
            target_user,
            rank,
            taxon_value,
            sections=sections,
            note=note,
        )
    except ValidationError as exc:
        return _error_response(request, " ".join(exc.messages) or "Invalid taxon assignment.", status=400)

    sec_desc = _format_taxon_sections(assignment.sections)
    msg = f"Assigned {assignment.get_rank_display()}: {assignment.taxon_value} ({sec_desc}) to {target_user.username}."
    if _wants_json(request):
        return JsonResponse({
            "ok": True,
            "assignment": {
                "id": assignment.pk,
                "user_id": target_user.pk,
                "username": target_user.username,
                "rank": assignment.rank,
                "rank_label": assignment.get_rank_display(),
                "taxon_value": assignment.taxon_value,
                "sections": list(assignment.sections or []),
                "sections_display": sec_desc,
                "note": assignment.note,
            },
            "username": target_user.username,
            "message": msg,
        })

    messages.success(request, msg)
    return _assignments_redirect()


@superuser_required
@require_POST
@never_cache
def scoped_revoke_taxon(request, assignment_id: int):
    """Revoke a single TaxonAssignment by primary key."""
    revoked = scoped_access.revoke_taxon(request.user, assignment_id)
    if not revoked:
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": "Taxon assignment not found."}, status=404)
        messages.warning(request, "That taxon assignment was already removed.")
        return _assignments_redirect()

    msg = "Taxon branch assignment revoked."
    if _wants_json(request):
        return JsonResponse({"ok": True, "revoked": True, "assignment_id": assignment_id, "message": msg})

    messages.success(request, msg)
    return _assignments_redirect()


@superuser_required
@require_GET
@never_cache
def scoped_taxon_search(request):
    """Autocomplete search returning up to 30 valid Taxon values for a selected rank."""
    rank = (request.GET.get("rank") or TaxonAssignment.Rank.GENUS).strip().lower()
    if rank not in TaxonAssignment.Rank.values:
        return JsonResponse({"ok": False, "error": "Invalid taxonomic rank."}, status=400)

    q = (request.GET.get("q") or "").replace("\x00", "").strip()[:100]
    results = []

    if rank == TaxonAssignment.Rank.SPECIES:
        base = Taxon.objects.exclude(valid_species_id__isnull=True).exclude(valid_species_id="")
        if q:
            prefix_qs = (
                base.filter(Q(scientific_name__istartswith=q) | Q(valid_species_id__istartswith=q))
                .order_by("scientific_name", "valid_species_id")
                .only("valid_species_id", "scientific_name", "subfamily", "tribe", "genus")[:TAXON_SEARCH_LIMIT]
            )
            matched = list(prefix_qs)
            if len(matched) < TAXON_SEARCH_LIMIT:
                seen_ids = [t.valid_species_id for t in matched]
                more_qs = (
                    base.filter(Q(scientific_name__icontains=q) | Q(valid_species_id__icontains=q))
                    .exclude(valid_species_id__in=seen_ids)
                    .order_by("scientific_name", "valid_species_id")
                    .only("valid_species_id", "scientific_name", "subfamily", "tribe", "genus")[
                        : TAXON_SEARCH_LIMIT - len(matched)
                    ]
                )
                matched.extend(more_qs)
        else:
            matched = list(
                base.order_by("scientific_name", "valid_species_id").only(
                    "valid_species_id", "scientific_name", "subfamily", "tribe", "genus"
                )[:TAXON_SEARCH_LIMIT]
            )
        for t in matched:
            sci = t.scientific_name or ""
            label = f"{sci} ({t.valid_species_id})" if sci else t.valid_species_id
            lineage = " / ".join(p for p in (t.subfamily, t.tribe, t.genus) if p)
            results.append({
                "value": t.valid_species_id,
                "label": label,
                "subtext": lineage,
            })
    else:
        base = Taxon.objects.exclude(**{f"{rank}__isnull": True}).exclude(**{rank: ""})
        if q:
            prefix_vals = list(
                base.filter(**{f"{rank}__istartswith": q})
                .values_list(rank, flat=True)
                .distinct()
                .order_by(rank)[:TAXON_SEARCH_LIMIT]
            )
            matched_vals = list(prefix_vals)
            if len(matched_vals) < TAXON_SEARCH_LIMIT:
                more_vals = list(
                    base.filter(**{f"{rank}__icontains": q})
                    .exclude(**{f"{rank}__in": matched_vals})
                    .values_list(rank, flat=True)
                    .distinct()
                    .order_by(rank)[: TAXON_SEARCH_LIMIT - len(matched_vals)]
                )
                matched_vals.extend(more_vals)
        else:
            matched_vals = list(
                base.values_list(rank, flat=True).distinct().order_by(rank)[:TAXON_SEARCH_LIMIT]
            )
        for val in matched_vals:
            results.append({"value": val, "label": val, "subtext": ""})

    return JsonResponse({"ok": True, "rank": rank, "results": results})


@superuser_required
@require_GET
@never_cache
def scoped_user_images(request, user_id: int):
    """Return paginated JSON of a user's live assigned ImageAssets for inspection and revocation."""
    User = get_user_model()
    target_user = User.objects.filter(pk=user_id).only("id", "username", "is_active").first()
    if target_user is None:
        return JsonResponse({"ok": False, "error": "User not found."}, status=404)

    qs = (
        ImageAssignment.objects.filter(user=target_user, image_asset__is_deleted=False)
        .select_related("image_asset", "assigned_by")
        .prefetch_related(
            Prefetch(
                "image_asset__specimens",
                queryset=Beetles.objects.filter(is_deleted=False).select_related("taxon").order_by("id"),
                to_attr="active_specimens",
            )
        )
        .order_by("-assigned_at", "-id")
    )

    counts = ImageAssignment.objects.filter(user=target_user, image_asset__is_deleted=False).aggregate(
        total=Count("id"),
        validated=Count("id", filter=Q(image_asset__is_validated=True)),
    )
    total_count = counts["total"] or 0
    validated_count = counts["validated"] or 0
    editable_count = total_count - validated_count

    paginator = Paginator(qs, USER_IMAGES_PAGE_SIZE)
    paginator.count = total_count
    page_param = request.GET.get("page", 1)
    try:
        page_obj = paginator.page(page_param)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages)

    images = []
    for row in page_obj.object_list:
        asset = row.image_asset
        specs = getattr(asset, "active_specimens", []) or []
        species_names = []
        primary_beetle_id = specs[0].id if specs else None
        for spec in specs:
            if spec.taxon and spec.taxon.scientific_name:
                if spec.taxon.scientific_name not in species_names:
                    species_names.append(spec.taxon.scientific_name)
        if len(species_names) == 1:
            species_label = species_names[0]
        elif len(species_names) > 1:
            species_label = f"{species_names[0]} (+{len(species_names) - 1} more)"
        else:
            species_label = "Unidentified"

        if asset.thumb_small:
            thumb_url = asset.thumb_small.url
        elif asset.image_file:
            thumb_url = reverse("image_card_preview", args=[asset.id])
        else:
            thumb_url = ""

        images.append({
            "assignment_id": row.pk,
            "image_asset_id": str(asset.id),
            "short_id": str(asset.id)[:8],
            "thumb_url": thumb_url,
            "institution": asset.image_institution or "",
            "species": species_label,
            "detail_url": reverse("beetle_detail", args=[primary_beetle_id]) if primary_beetle_id else "",
            "is_validated": bool(asset.is_validated),
            "assigned_at": date_format(timezone.localtime(row.assigned_at), "j M Y H:i"),
            "assigned_by": row.assigned_by.username if row.assigned_by else "",
            "note": row.note or "",
        })

    return JsonResponse({
        "ok": True,
        "user": {
            "id": target_user.pk,
            "username": target_user.username,
            "is_active": bool(target_user.is_active),
        },
        "total_count": total_count,
        "editable_count": editable_count,
        "validated_count": validated_count,
        "page": page_obj.number,
        "num_pages": paginator.num_pages,
        "has_previous": page_obj.has_previous(),
        "has_next": page_obj.has_next(),
        "images": images,
    })
