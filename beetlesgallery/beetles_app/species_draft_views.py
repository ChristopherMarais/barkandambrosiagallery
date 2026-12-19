"""
JSON endpoints for the inline species & synonym draft editor (PR-T3).

Every mutation endpoint is strictly guarded with @area_required(SPECIES) so only
superusers or admins explicitly ticked for ``species_tables`` can stage, unstage,
discard, or publish taxonomy changes.
"""
import json

from django.http import JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from . import species_draft as draft
from .areas import SPECIES, TAXONOMY_BROWSE, area_required, has_area


def _parse_payload(request) -> dict:
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type or (request.body and not request.POST):
        if not request.body:
            return {}
        try:
            data = json.loads(request.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise draft.DraftValidationError("Invalid JSON request body.", code="invalid_json")
        if not isinstance(data, dict):
            raise draft.DraftValidationError("Request body must be a JSON object.", code="invalid_object")
        return data
    return request.POST.dict()


def _extract_fields(payload: dict) -> dict:
    raw = payload.get("fields")
    if isinstance(raw, dict):
        fields = dict(raw)
    else:
        allowed = set(draft.SPECIES_FIELDS) | set(draft.SYNONYM_FIELDS) | {"valid_species_id", "name_id"}
        fields = {k: v for k, v in payload.items() if k in allowed}
    return fields


def _to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


_VALIDATION_MESSAGES = {
    "invalid_json": "Invalid JSON request body.",
    "invalid_object": "Request body must be a JSON object.",
    "note_required": "A version note is required before publishing.",
    "note_too_long": "Version note is too long.",
    "no_active_draft": "There is no active species draft to publish.",
    "no_staged_changes": "No staged changes to publish.",
    "missing_scientific_name": "Scientific name is required.",
    "missing_genus": "Genus is required.",
    "missing_subfamily": "Subfamily is required.",
    "missing_described_scientific_name": "Described scientific name is required.",
    "missing_identifier": "A required species or synonym ID is missing.",
    "invalid_identifier": "IDs cannot contain '/', '\\', or '..' and must be 255 characters or fewer.",
    "field_too_long": "One or more fields exceed the maximum allowed length.",
    "duplicate_species_id": "That species ID already exists.",
    "duplicate_synonym_id": "That synonym name ID already exists.",
    "unsupported_kind": "Unsupported draft change type.",
    "split_same_name": "The new split species must have a different scientific name than the original species.",
    "split_invalid_synonym": "One or more selected synonyms do not belong to this species.",
    "split_synonym_conflict": "One or more selected synonyms are already staged to move in another split.",
    "split_invalid_roi": "One or more selected specimen ROIs do not belong to this species.",
    "merge_same_species": "Cannot merge a species into itself. Choose a different target species.",
    "merge_target_staged_for_merge": "The selected target species is already staged for merge. Choose a surviving species.",
    "merge_source_is_target": "This species is already the target of another staged merge.",
    "merge_conflict_split": "Unstage the split from this species before merging it.",
    "merge_conflict_synonym": "Unstage synonym changes on this species before merging it.",
    "species_staged_for_merge": "This species is staged for merge. Unstage the merge first to edit it.",
    "synonym_staged_for_delete": "This synonym is staged for removal. Unstage the removal first to edit it.",
    "invalid_roi_id": "Specimen ROI IDs must be valid identifiers.",
}


def _error_response(exc: draft.DraftError) -> JsonResponse:
    if isinstance(exc, draft.DraftLockConflict):
        return JsonResponse(
            {
                "ok": False,
                "error": "Draft is locked by another user.",
                "locked_by": exc.locked_by,
                "changes_count": exc.changes_count,
                "is_expired": exc.is_expired,
            },
            status=409,
        )
    if isinstance(exc, draft.DraftNotFoundError):
        return JsonResponse({"ok": False, "error": "Draft not found."}, status=404)
    message = _VALIDATION_MESSAGES.get(getattr(exc, "code", ""), "Invalid draft request.")
    return JsonResponse({"ok": False, "error": message}, status=400)


@area_required((TAXONOMY_BROWSE, SPECIES), on_denied="json")
@require_GET
@ensure_csrf_cookie
def species_draft_status(request):
    """Return active draft state for SPECIES admins, or {can_edit_species: false} for other signed-in users."""
    if not has_area(request.user, SPECIES):
        return JsonResponse({"can_edit_species": False})
    species_id = request.GET.get("species_id", "")
    return JsonResponse(draft.get_status(request.user, species_id=species_id))


@area_required(SPECIES, on_denied="json")
@require_POST
def species_draft_stage(request):
    """Stage a species or synonym edit in the active draft session without mutating live tables."""
    try:
        payload = _parse_payload(request)
        kind = payload.get("kind", "")
        target_id = payload.get("target_id", "")
        valid_species_id = payload.get("valid_species_id", "")
        fields = _extract_fields(payload)
        extra_keys = (
            "source_species_id",
            "new_valid_species_id",
            "promote_synonym_id",
            "move_synonym_ids",
            "move_roi_ids",
            "merge_into_species_id",
            "add_as_synonym",
            "move_facts",
        )
        extra = {k: payload[k] for k in extra_keys if k in payload}
        result = draft.stage_change(
            request.user,
            kind=kind,
            target_id=target_id,
            fields=fields,
            valid_species_id=valid_species_id,
            extra=extra,
        )
    except draft.DraftError as exc:
        return _error_response(exc)

    species_hint = ""
    if result.get("change"):
        species_hint = result["change"].get("species_id", "")
    elif valid_species_id:
        species_hint = str(valid_species_id)
    elif kind in draft.SPECIES_CHANGE_KINDS and target_id:
        species_hint = str(target_id)

    return JsonResponse({
        "ok": True,
        "change": result["change"],
        "noop": result["noop"],
        "status": draft.get_status(request.user, species_id=species_hint),
    })


@area_required(SPECIES, on_denied="json")
@require_POST
def species_draft_unstage(request, change_id):
    """Remove a single staged change from the caller's active draft."""
    try:
        result = draft.unstage_change(request.user, change_id)
    except draft.DraftError as exc:
        return _error_response(exc)

    return JsonResponse({
        "ok": True,
        "removed_ids": result["removed_ids"],
        "status": draft.get_status(request.user),
    })


@area_required(SPECIES, on_denied="json")
@require_POST
def species_draft_discard(request):
    """Discard the active species draft session."""
    try:
        payload = _parse_payload(request)
        force = _to_bool(payload.get("force"))
        result = draft.discard_draft(request.user, force=force)
    except draft.DraftError as exc:
        return _error_response(exc)

    return JsonResponse({
        "ok": True,
        **result,
        "status": draft.get_status(request.user),
    })


@area_required(SPECIES, on_denied="json")
@require_POST
def species_draft_publish(request):
    """Atomically apply staged species/synonym edits, archive & export CSVs, and log the published version."""
    try:
        payload = _parse_payload(request)
        note = payload.get("note", "")
        version_log = draft.publish_draft(request.user, note=note)
    except draft.DraftError as exc:
        return _error_response(exc)

    return JsonResponse({
        "ok": True,
        "success": True,
        "version_id": version_log.id,
        "changes_count": version_log.changes_count,
        "summary": version_log.summary,
        "valid_species_archive": version_log.valid_species_archive,
        "described_names_archive": version_log.described_names_archive,
        "status": draft.get_status(request.user),
    })
