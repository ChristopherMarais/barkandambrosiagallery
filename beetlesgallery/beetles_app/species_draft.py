"""
Service layer for the inline species & synonym draft editor (PR-T3).

Manages single-writer draft locking, staging/unstaging/discarding changes without
mutating live Taxon/Synonym tables, blast-radius preview (affected Beetles ROIs and
KnowledgeFact rows), atomic publishing, automatic CSV export & archive versioning,
and taxonomy cache invalidation.
"""
import csv
import io

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from .knowledge_models import KnowledgeFact, KnowledgeTaxon
from .models import Beetles, Synonym, Taxon
from .player_names import shown_name
from .species_draft_models import SpeciesDraftChange, SpeciesDraftSession, SpeciesVersionLog

Kind = SpeciesDraftChange.Kind

SPECIES_FIELDS = (
    "scientific_name",
    "scientific_name_authority",
    "subfamily",
    "tribe",
    "subtribe",
    "genus",
    "species",
    "subspecies",
    "authority",
    "authority_year",
    "original_genus",
)

SPECIES_REQUIRED_FIELDS = ("scientific_name", "genus", "subfamily")

SPECIES_FIELD_MAX_LEN = {
    "scientific_name": 255,
    "scientific_name_authority": 255,
    "subfamily": 100,
    "tribe": 100,
    "subtribe": 100,
    "genus": 100,
    "species": 100,
    "subspecies": 100,
    "authority": 255,
    "authority_year": 50,
    "original_genus": 100,
}

SYNONYM_FIELDS = (
    "described_scientific_name",
    "described_scientific_name_authority",
    "genus",
    "species",
    "subspecies",
    "authority",
    "year",
)

SYNONYM_REQUIRED_FIELDS = ("described_scientific_name",)

SYNONYM_FIELD_MAX_LEN = {
    "described_scientific_name": 255,
    "described_scientific_name_authority": 255,
    "genus": 100,
    "species": 100,
    "subspecies": 100,
    "authority": 255,
    "year": 50,
}

FIELD_LABELS = {
    "valid_species_id": "Valid species ID",
    "name_id": "Name ID",
    "scientific_name": "Scientific name",
    "scientific_name_authority": "Scientific name authority",
    "subfamily": "Subfamily",
    "tribe": "Tribe",
    "subtribe": "Subtribe",
    "genus": "Genus",
    "species": "Species",
    "subspecies": "Subspecies",
    "authority": "Authority",
    "authority_year": "Authority year",
    "original_genus": "Original genus",
    "described_scientific_name": "Described scientific name",
    "described_scientific_name_authority": "Described name authority",
    "year": "Year",
}

VALID_SPECIES_COLUMNS = [
    "valid_species_id",
    "scientificName",
    "scientificNameAuthority",
    "subfamily",
    "tribe",
    "subtribe",
    "genus",
    "species",
    "subspecies",
    "authority",
    "authorityYear",
    "originalGenus",
]

DESCRIBED_NAMES_COLUMNS = [
    "name_id",
    "name_valid_species_id",
    "describedScientificName",
    "describedScientificNameAuthority",
    "name_genus",
    "name_species",
    "name_subspecies",
    "name_authority",
    "name_year",
]

SPECIES_CHANGE_KINDS = (Kind.ADD_SPECIES, Kind.EDIT_SPECIES)
SYNONYM_CHANGE_KINDS = (Kind.ADD_SYNONYM, Kind.EDIT_SYNONYM, Kind.DELETE_SYNONYM)
SUPPORTED_KINDS = set(Kind.values)

PUBLISH_ORDER = {
    Kind.ADD_SPECIES: 0,
    Kind.EDIT_SPECIES: 1,
    Kind.ADD_SYNONYM: 2,
    Kind.EDIT_SYNONYM: 3,
    Kind.DELETE_SYNONYM: 4,
}

MAX_NOTE_LENGTH = 2000
RECENT_VERSIONS_LIMIT = 15

_TREEBEARD_ALPHABET = getattr(Taxon, "alphabet", "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


class DraftError(Exception):
    """Base error for species draft operations."""

    def __init__(self, message: str = "", *, code: str = ""):
        self.code = code
        super().__init__(message)


class DraftValidationError(DraftError):
    """Invalid input or business-rule violation (HTTP 400)."""


class DraftNotFoundError(DraftError):
    """Target species, synonym, or staged change was not found (HTTP 404)."""


class DraftLockConflict(DraftError):
    """Another admin currently holds the active species draft lock (HTTP 409)."""

    def __init__(self, locked_by: str, changes_count: int, is_expired: bool = False):
        self.locked_by = locked_by
        self.changes_count = changes_count
        self.is_expired = is_expired
        noun = "staged change" if changes_count == 1 else "staged changes"
        super().__init__(f"Draft locked by {locked_by} ({changes_count} {noun})")


def _clean_text(value) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text.strip()


def _clean_note(value) -> str:
    if value is None:
        return ""
    return str(value).replace("\x00", "").replace("\r\n", "\n").strip()


def _validate_identifier(value, label: str) -> str:
    cleaned = _clean_text(value)
    if not cleaned:
        raise DraftValidationError(f"{label} is required.")
    if len(cleaned) > 255:
        raise DraftValidationError(f"{label} must be 255 characters or fewer.")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise DraftValidationError(f"{label} cannot contain '/', '\\', or '..'.")
    return cleaned


def _validate_fields(raw_fields, allowed_fields, max_lengths, required_fields, base=None):
    merged = {f: _clean_text((base or {}).get(f, "")) for f in allowed_fields}
    if isinstance(raw_fields, dict):
        for field in allowed_fields:
            if field in raw_fields:
                val = _clean_text(raw_fields.get(field))
                max_len = max_lengths[field]
                if len(val) > max_len:
                    label = FIELD_LABELS.get(field, field)
                    raise DraftValidationError(f"{label} must be {max_len} characters or fewer.")
                merged[field] = val
    for req in required_fields:
        if not merged.get(req):
            label = FIELD_LABELS.get(req, req)
            raise DraftValidationError(f"{label} is required.")
    return merged


def _taxon_snapshot(taxon: Taxon) -> dict:
    snap = {"valid_species_id": taxon.valid_species_id}
    for field in SPECIES_FIELDS:
        snap[field] = getattr(taxon, field) or ""
    return snap


def _synonym_snapshot(synonym: Synonym) -> dict:
    snap = {
        "name_id": synonym.name_id,
        "valid_species_id": synonym.taxon.valid_species_id,
    }
    for field in SYNONYM_FIELDS:
        snap[field] = getattr(synonym, field) or ""
    return snap


def _id_sort_key(raw_id: str):
    s = (raw_id or "").strip()
    if s.isdigit():
        return (0, int(s), s)
    return (1, 0, s)


def _next_numeric_id(existing_ids) -> str:
    max_num = 0
    for raw in existing_ids:
        s = (raw or "").strip()
        if s.isdigit():
            val = int(s)
            if val > max_num:
                max_num = val
    return str(max_num + 1)


def _encode_path(num: int, alphabet: str, steplen: int = 4) -> str:
    base = len(alphabet)
    chars = []
    n = num
    while n > 0:
        n, rem = divmod(n, base)
        chars.append(alphabet[rem])
    return "".join(reversed(chars)).rjust(steplen, alphabet[0])


def _decode_path(path: str, alphabet: str) -> int:
    base = len(alphabet)
    n = 0
    for ch in path:
        n = n * base + alphabet.index(ch)
    return n


def _next_taxon_root_path() -> str:
    """Allocate a guaranteed-unique depth-1 treebeard path without shifting existing Taxon rows."""
    steplen = getattr(Taxon, "steplen", 4)
    max_path = Taxon.objects.filter(depth=1).order_by("-path").values_list("path", flat=True).first()
    if not max_path:
        return _encode_path(1, _TREEBEARD_ALPHABET, steplen)

    use_base36 = all(ch in _TREEBEARD_ALPHABET for ch in max_path)
    alphabet = _TREEBEARD_ALPHABET if use_base36 else _BASE62_ALPHABET
    try:
        num = _decode_path(max_path, alphabet) + 1
    except ValueError:
        alphabet = _BASE62_ALPHABET
        num = Taxon.objects.count() + 1

    candidate = _encode_path(num, alphabet, steplen)
    if len(candidate) > steplen and alphabet != _BASE62_ALPHABET:
        alphabet = _BASE62_ALPHABET
        num = Taxon.objects.count() + 1
        candidate = _encode_path(num, alphabet, steplen)

    while Taxon.objects.filter(path=candidate).exists():
        num += 1
        candidate = _encode_path(num, alphabet, steplen)
    return candidate


def _get_locked_session():
    return (
        SpeciesDraftSession.objects.select_for_update()
        .select_related("editor")
        .filter(singleton_key=SpeciesDraftSession.SINGLETON_ACTIVE)
        .first()
    )


def _acquire_session_for_write(user) -> SpeciesDraftSession:
    """Return the active draft session owned by ``user``, taking over expired drafts or raising 409."""
    session = _get_locked_session()
    if session is None:
        try:
            return SpeciesDraftSession.objects.create(
                singleton_key=SpeciesDraftSession.SINGLETON_ACTIVE,
                editor=user,
            )
        except IntegrityError:
            session = _get_locked_session()

    if session is None:
        return SpeciesDraftSession.objects.create(
            singleton_key=SpeciesDraftSession.SINGLETON_ACTIVE,
            editor=user,
        )

    if session.editor_id == user.pk:
        session.save(update_fields=["updated_at"])
        return session

    if session.is_expired():
        session.delete()
        return SpeciesDraftSession.objects.create(
            singleton_key=SpeciesDraftSession.SINGLETON_ACTIVE,
            editor=user,
        )

    raise DraftLockConflict(
        locked_by=shown_name(session.editor.username),
        changes_count=session.changes.count(),
        is_expired=False,
    )


def _cleanup_if_empty(session: SpeciesDraftSession):
    if session and not session.changes.exists():
        session.delete()


def _species_id_for_change(change: SpeciesDraftChange) -> str:
    if change.kind in SPECIES_CHANGE_KINDS:
        return change.target_id
    return (change.after or {}).get("valid_species_id") or (change.before or {}).get("valid_species_id") or ""


def _compute_diffs(change: SpeciesDraftChange) -> list:
    before = change.before or {}
    after = change.after or {}
    fields = ("valid_species_id", *SPECIES_FIELDS) if change.kind in SPECIES_CHANGE_KINDS else ("name_id", *SYNONYM_FIELDS)
    diffs = []
    if change.kind in (Kind.ADD_SPECIES, Kind.ADD_SYNONYM):
        for f in fields:
            val = after.get(f, "")
            if val:
                diffs.append({"field": f, "label": FIELD_LABELS.get(f, f), "before": "", "after": val})
    elif change.kind == Kind.DELETE_SYNONYM:
        for f in fields:
            val = before.get(f, "")
            if val:
                diffs.append({"field": f, "label": FIELD_LABELS.get(f, f), "before": val, "after": ""})
    else:
        for f in fields:
            old = before.get(f, "")
            new = after.get(f, "")
            if old != new:
                diffs.append({"field": f, "label": FIELD_LABELS.get(f, f), "before": old, "after": new})
    return diffs


def _change_label(change: SpeciesDraftChange, species_names: dict) -> str:
    sid = _species_id_for_change(change)
    sp_name = (
        (change.after or {}).get("scientific_name")
        or (change.before or {}).get("scientific_name")
        or species_names.get(sid, "")
    )
    if change.kind == Kind.ADD_SPECIES:
        return f"Add species: {sp_name or change.target_id} (ID {change.target_id})"
    if change.kind == Kind.EDIT_SPECIES:
        return f"Edit species: {sp_name or change.target_id} (ID {change.target_id})"
    syn_name = (
        (change.after or {}).get("described_scientific_name")
        or (change.before or {}).get("described_scientific_name")
        or change.target_id
    )
    target_desc = f"{sp_name} (ID {sid})" if sp_name else f"ID {sid}"
    if change.kind == Kind.ADD_SYNONYM:
        return f"Add synonym: {syn_name} → {target_desc}"
    if change.kind == Kind.EDIT_SYNONYM:
        return f"Edit synonym: {syn_name} ({target_desc})"
    if change.kind == Kind.DELETE_SYNONYM:
        return f"Delete synonym: {syn_name} ({target_desc})"
    return f"{change.get_kind_display()}: {change.target_id}"


def serialize_change(change: SpeciesDraftChange) -> dict:
    return {
        "id": change.id,
        "kind": change.kind,
        "kind_label": change.get_kind_display(),
        "target_id": change.target_id,
        "species_id": _species_id_for_change(change),
        "before": change.before or {},
        "after": change.after or {},
        "diffs": _compute_diffs(change),
        "created_at": change.created_at.isoformat() if change.created_at else None,
        "updated_at": change.updated_at.isoformat() if change.updated_at else None,
    }


def _empty_review() -> dict:
    return {
        "changes_count": 0,
        "species_changes_count": 0,
        "synonym_changes_count": 0,
        "total_rois_affected": 0,
        "total_facts_affected": 0,
        "will_export_valid_species": False,
        "will_export_described_names": False,
        "items": [],
    }


def review_draft(session=None) -> dict:
    """Build structured diffs and live blast-radius counts for the active draft session."""
    if session is None:
        session = SpeciesDraftSession.objects.filter(
            singleton_key=SpeciesDraftSession.SINGLETON_ACTIVE
        ).first()

    if session is None:
        return _empty_review()

    changes = list(session.changes.all().order_by("created_at", "id"))
    species_ids = sorted({_species_id_for_change(c) for c in changes if _species_id_for_change(c)})

    roi_counts = {}
    fact_counts = {}
    species_names = {}

    if species_ids:
        roi_counts = dict(
            Beetles.objects.filter(is_deleted=False, depicts_valid_name_id__in=species_ids)
            .values("depicts_valid_name_id")
            .annotate(n=Count("id"))
            .values_list("depicts_valid_name_id", "n")
        )
        subjects = [f"species:{sid}" for sid in species_ids]
        fact_counts = dict(
            KnowledgeFact.objects.filter(subject__in=subjects, in_release=True)
            .values("subject")
            .annotate(n=Count("fact_id"))
            .values_list("subject", "n")
        )
        species_names = dict(
            Taxon.objects.filter(valid_species_id__in=species_ids).values_list(
                "valid_species_id", "scientific_name"
            )
        )
        # Include staged new species names so synonym reviews show the new species name
        for ch in changes:
            if ch.kind in SPECIES_CHANGE_KINDS and (ch.after or {}).get("scientific_name"):
                species_names[ch.target_id] = ch.after["scientific_name"]

    items = []
    species_changes_count = 0
    synonym_changes_count = 0
    for ch in changes:
        sid = _species_id_for_change(ch)
        if ch.kind in SPECIES_CHANGE_KINDS:
            species_changes_count += 1
        elif ch.kind in SYNONYM_CHANGE_KINDS:
            synonym_changes_count += 1
        items.append({
            "id": ch.id,
            "kind": ch.kind,
            "kind_label": ch.get_kind_display(),
            "target_id": ch.target_id,
            "species_id": sid,
            "species_name": species_names.get(sid, ""),
            "label": _change_label(ch, species_names),
            "before": ch.before or {},
            "after": ch.after or {},
            "diffs": _compute_diffs(ch),
            "blast_radius": {
                "specimen_rois": roi_counts.get(sid, 0),
                "knowledge_facts": fact_counts.get(f"species:{sid}", 0),
            },
            "updated_at": ch.updated_at.isoformat() if ch.updated_at else None,
        })

    total_rois = sum(roi_counts.get(sid, 0) for sid in species_ids)
    total_facts = sum(fact_counts.get(f"species:{sid}", 0) for sid in species_ids)

    return {
        "changes_count": len(items),
        "species_changes_count": species_changes_count,
        "synonym_changes_count": synonym_changes_count,
        "total_rois_affected": total_rois,
        "total_facts_affected": total_facts,
        "will_export_valid_species": species_changes_count > 0,
        "will_export_described_names": synonym_changes_count > 0,
        "items": items,
    }


def serialize_version_log(log: SpeciesVersionLog) -> dict:
    return {
        "id": log.id,
        "published_by": shown_name(log.published_by.username) if log.published_by else "Unknown",
        "published_at": log.published_at.isoformat() if log.published_at else None,
        "note": log.note,
        "changes_count": log.changes_count,
        "valid_species_archive": log.valid_species_archive,
        "described_names_archive": log.described_names_archive,
        "summary": log.summary or [],
    }


def get_status(user, species_id: str = "") -> dict:
    """Return draft editor status, review payload, recent versions, and optional live species snapshot."""
    session = (
        SpeciesDraftSession.objects.select_related("editor")
        .filter(singleton_key=SpeciesDraftSession.SINGLETON_ACTIVE)
        .first()
    )
    if session is None:
        locked_by = None
        is_mine = False
        is_expired = False
        changes = []
        review = _empty_review()
    else:
        locked_by = shown_name(session.editor.username)
        is_mine = session.editor_id == user.pk
        is_expired = session.is_expired()
        changes = [serialize_change(ch) for ch in session.changes.all().order_by("created_at", "id")]
        review = review_draft(session)

    recent_versions = [
        serialize_version_log(log)
        for log in SpeciesVersionLog.objects.select_related("published_by")[:RECENT_VERSIONS_LIMIT]
    ]

    payload = {
        "can_edit_species": True,
        "is_superuser": bool(getattr(user, "is_superuser", False)),
        "locked_by": locked_by,
        "is_mine": is_mine,
        "is_expired": is_expired,
        "lock_timeout_minutes": SpeciesDraftSession.LOCK_TIMEOUT_MINUTES,
        "changes": changes,
        "review": review,
        "recent_versions": recent_versions,
    }

    sid = _clean_text(species_id)
    if sid:
        taxon = Taxon.objects.filter(valid_species_id=sid).first()
        if taxon:
            payload["species"] = _taxon_snapshot(taxon)
            payload["synonyms"] = [
                _synonym_snapshot(syn)
                for syn in Synonym.objects.filter(taxon=taxon).select_related("taxon").order_by("described_scientific_name", "name_id")
            ]
        else:
            payload["species"] = None
            payload["synonyms"] = []

    return payload


@transaction.atomic
def stage_change(user, kind: str, target_id: str = "", fields=None, valid_species_id: str = "") -> dict:
    """Stage a single species or synonym edit in the active draft without mutating live Taxon/Synonym."""
    kind = _clean_text(kind)
    if kind not in SUPPORTED_KINDS:
        raise DraftValidationError(f"Unsupported change kind: '{kind or '(blank)'}'.")

    fields = fields if isinstance(fields, dict) else {}
    session = _acquire_session_for_write(user)

    if kind == Kind.EDIT_SPECIES:
        return _stage_edit_species(session, target_id, fields)
    if kind == Kind.ADD_SPECIES:
        return _stage_add_species(session, target_id, fields, valid_species_id)
    if kind == Kind.ADD_SYNONYM:
        return _stage_add_synonym(session, target_id, fields, valid_species_id)
    if kind == Kind.EDIT_SYNONYM:
        return _stage_edit_synonym(session, target_id, fields)
    if kind == Kind.DELETE_SYNONYM:
        return _stage_delete_synonym(session, target_id)

    raise DraftValidationError(f"Unsupported change kind: '{kind}'.")


def _stage_edit_species(session: SpeciesDraftSession, target_id: str, fields: dict) -> dict:
    vid = _validate_identifier(target_id or fields.get("valid_species_id", ""), "Valid species ID")

    # Editing a species that was newly added in this same draft session updates that staged add_species in place
    staged_add = session.changes.filter(kind=Kind.ADD_SPECIES, target_id=vid).first()
    if staged_add is not None:
        updated_fields = _validate_fields(
            fields, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS, base=staged_add.after
        )
        staged_add.after = {"valid_species_id": vid, **updated_fields}
        staged_add.save(update_fields=["after", "updated_at"])
        return {"change": serialize_change(staged_add), "noop": False}

    taxon = Taxon.objects.filter(valid_species_id=vid).first()
    if taxon is None:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Species '{vid}' was not found.")

    live_snap = _taxon_snapshot(taxon)
    existing = session.changes.filter(kind=Kind.EDIT_SPECIES, target_id=vid).first()
    base_state = existing.after if existing is not None else live_snap
    validated = _validate_fields(
        fields, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS, base=base_state
    )
    after_snap = {"valid_species_id": vid, **validated}

    if after_snap == live_snap:
        if existing is not None:
            existing.delete()
        _cleanup_if_empty(session)
        return {"change": None, "noop": True}

    if existing is not None:
        existing.before = live_snap
        existing.after = after_snap
        existing.save(update_fields=["before", "after", "updated_at"])
        return {"change": serialize_change(existing), "noop": False}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.EDIT_SPECIES,
        target_id=vid,
        before=live_snap,
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_add_species(session: SpeciesDraftSession, target_id: str, fields: dict, valid_species_id: str) -> dict:
    raw_vid = _clean_text(target_id or valid_species_id or fields.get("valid_species_id", ""))
    staged_new_ids = list(
        session.changes.filter(kind=Kind.ADD_SPECIES).values_list("target_id", flat=True)
    )
    if raw_vid:
        vid = _validate_identifier(raw_vid, "Valid species ID")
        if Taxon.objects.filter(valid_species_id=vid).exists() or vid in staged_new_ids:
            _cleanup_if_empty(session)
            raise DraftValidationError(f"Species ID '{vid}' already exists.")
    else:
        existing_ids = list(Taxon.objects.values_list("valid_species_id", flat=True)) + staged_new_ids
        vid = _next_numeric_id(existing_ids)

    validated = _validate_fields(fields, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS)
    after_snap = {"valid_species_id": vid, **validated}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.ADD_SPECIES,
        target_id=vid,
        before={},
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_add_synonym(session: SpeciesDraftSession, target_id: str, fields: dict, valid_species_id: str) -> dict:
    vid = _validate_identifier(
        valid_species_id or fields.get("valid_species_id", ""), "Valid species ID"
    )
    species_exists = (
        Taxon.objects.filter(valid_species_id=vid).exists()
        or session.changes.filter(kind=Kind.ADD_SPECIES, target_id=vid).exists()
    )
    if not species_exists:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Species '{vid}' was not found.")

    raw_nid = _clean_text(target_id or fields.get("name_id", ""))
    staged_new_nids = list(
        session.changes.filter(kind=Kind.ADD_SYNONYM).values_list("target_id", flat=True)
    )
    if raw_nid:
        nid = _validate_identifier(raw_nid, "Name ID")
        if Synonym.objects.filter(name_id=nid).exists() or nid in staged_new_nids:
            _cleanup_if_empty(session)
            raise DraftValidationError(f"Synonym name ID '{nid}' already exists.")
    else:
        existing_nids = list(Synonym.objects.values_list("name_id", flat=True)) + staged_new_nids
        nid = _next_numeric_id(existing_nids)

    validated = _validate_fields(fields, SYNONYM_FIELDS, SYNONYM_FIELD_MAX_LEN, SYNONYM_REQUIRED_FIELDS)
    after_snap = {"name_id": nid, "valid_species_id": vid, **validated}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.ADD_SYNONYM,
        target_id=nid,
        before={},
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_edit_synonym(session: SpeciesDraftSession, target_id: str, fields: dict) -> dict:
    nid = _validate_identifier(target_id or fields.get("name_id", ""), "Name ID")

    # Editing a synonym newly staged in this draft updates its add_synonym record in place
    staged_add = session.changes.filter(kind=Kind.ADD_SYNONYM, target_id=nid).first()
    if staged_add is not None:
        vid = (staged_add.after or {}).get("valid_species_id", "")
        validated = _validate_fields(
            fields, SYNONYM_FIELDS, SYNONYM_FIELD_MAX_LEN, SYNONYM_REQUIRED_FIELDS, base=staged_add.after
        )
        staged_add.after = {"name_id": nid, "valid_species_id": vid, **validated}
        staged_add.save(update_fields=["after", "updated_at"])
        return {"change": serialize_change(staged_add), "noop": False}

    if session.changes.filter(kind=Kind.DELETE_SYNONYM, target_id=nid).exists():
        raise DraftValidationError("This synonym is staged for removal. Unstage the removal first to edit it.")

    synonym = Synonym.objects.select_related("taxon").filter(name_id=nid).first()
    if synonym is None:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Synonym '{nid}' was not found.")

    live_snap = _synonym_snapshot(synonym)
    existing = session.changes.filter(kind=Kind.EDIT_SYNONYM, target_id=nid).first()
    base_state = existing.after if existing is not None else live_snap
    validated = _validate_fields(
        fields, SYNONYM_FIELDS, SYNONYM_FIELD_MAX_LEN, SYNONYM_REQUIRED_FIELDS, base=base_state
    )
    after_snap = {"name_id": nid, "valid_species_id": live_snap["valid_species_id"], **validated}

    if after_snap == live_snap:
        if existing is not None:
            existing.delete()
        _cleanup_if_empty(session)
        return {"change": None, "noop": True}

    if existing is not None:
        existing.before = live_snap
        existing.after = after_snap
        existing.save(update_fields=["before", "after", "updated_at"])
        return {"change": serialize_change(existing), "noop": False}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.EDIT_SYNONYM,
        target_id=nid,
        before=live_snap,
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_delete_synonym(session: SpeciesDraftSession, target_id: str) -> dict:
    nid = _validate_identifier(target_id, "Name ID")

    # Deleting a newly staged synonym simply unstages that add_synonym (net no-op)
    staged_add = session.changes.filter(kind=Kind.ADD_SYNONYM, target_id=nid).first()
    if staged_add is not None:
        staged_add.delete()
        _cleanup_if_empty(session)
        return {"change": None, "noop": True}

    synonym = Synonym.objects.select_related("taxon").filter(name_id=nid).first()
    if synonym is None:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Synonym '{nid}' was not found.")

    live_snap = _synonym_snapshot(synonym)
    session.changes.filter(kind=Kind.EDIT_SYNONYM, target_id=nid).delete()

    existing_del = session.changes.filter(kind=Kind.DELETE_SYNONYM, target_id=nid).first()
    if existing_del is not None:
        return {"change": serialize_change(existing_del), "noop": False}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.DELETE_SYNONYM,
        target_id=nid,
        before=live_snap,
        after={},
    )
    return {"change": serialize_change(change), "noop": False}


@transaction.atomic
def unstage_change(user, change_id: int) -> dict:
    """Remove one staged change from the active draft owned by ``user``."""
    session = _get_locked_session()
    if session is None:
        raise DraftNotFoundError("No active species draft exists.")

    if session.editor_id != user.pk:
        raise DraftLockConflict(
            locked_by=shown_name(session.editor.username),
            changes_count=session.changes.count(),
            is_expired=session.is_expired(),
        )

    change = session.changes.filter(pk=change_id).first()
    if change is None:
        raise DraftNotFoundError("Staged change was not found.")

    removed_ids = [change.id]
    # If unstaging a newly added species, also drop any staged synonyms attached to it
    if change.kind == Kind.ADD_SPECIES:
        new_vid = change.target_id
        for syn_ch in list(session.changes.filter(kind=Kind.ADD_SYNONYM)):
            if (syn_ch.after or {}).get("valid_species_id") == new_vid:
                removed_ids.append(syn_ch.id)
                syn_ch.delete()

    change.delete()
    if session.changes.exists():
        session.save(update_fields=["updated_at"])
    else:
        session.delete()

    return {"removed_ids": removed_ids}


@transaction.atomic
def discard_draft(user, force: bool = False) -> dict:
    """Discard the active draft session. Superusers may force-discard another admin's draft; anyone with SPECIES may discard expired drafts."""
    session = _get_locked_session()
    if session is None:
        return {"discarded": False, "changes_discarded": 0}

    is_owner = session.editor_id == user.pk
    can_takeover = session.is_expired() or (bool(getattr(user, "is_superuser", False)) and bool(force))
    if not is_owner and not can_takeover:
        raise DraftLockConflict(
            locked_by=shown_name(session.editor.username),
            changes_count=session.changes.count(),
            is_expired=False,
        )

    count = session.changes.count()
    session.delete()
    return {"discarded": True, "changes_discarded": count}


def export_valid_species_csv() -> bytes:
    """Export all Taxon rows in exact valid_species.csv column order (UTF-8 with BOM)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(VALID_SPECIES_COLUMNS)

    rows = list(
        Taxon.objects.values_list(
            "valid_species_id",
            "scientific_name",
            "scientific_name_authority",
            "subfamily",
            "tribe",
            "subtribe",
            "genus",
            "species",
            "subspecies",
            "authority",
            "authority_year",
            "original_genus",
        )
    )
    rows.sort(key=lambda r: _id_sort_key(r[0]))
    for row in rows:
        writer.writerow([val or "" for val in row])
    return buf.getvalue().encode("utf-8-sig")


def export_described_names_csv() -> bytes:
    """Export all Synonym rows in exact described_names.csv column order (UTF-8 with BOM)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(DESCRIBED_NAMES_COLUMNS)

    rows = list(
        Synonym.objects.select_related("taxon").values_list(
            "name_id",
            "taxon__valid_species_id",
            "described_scientific_name",
            "described_scientific_name_authority",
            "genus",
            "species",
            "subspecies",
            "authority",
            "year",
        )
    )
    rows.sort(key=lambda r: _id_sort_key(r[0]))
    for row in rows:
        writer.writerow([val or "" for val in row])
    return buf.getvalue().encode("utf-8-sig")


def _archive_and_write_csv(ref_type: str, storage_key: str, pre_db_bytes, new_bytes: bytes, now) -> str:
    """Archive the previous reference CSV into reference/archive/<ref_type>/ and write the new latest CSV."""
    archive_dir = f"reference/archive/{ref_type}"
    stamp = timezone.localtime(now).strftime("%Y%m%d_%H%M%S")
    archive_name = f"{ref_type}_{stamp}.csv"
    archive_path = f"{archive_dir}/{archive_name}"
    if default_storage.exists(archive_path):
        archive_name = f"{ref_type}_{stamp}_{now.microsecond:06d}.csv"
        archive_path = f"{archive_dir}/{archive_name}"

    previous_bytes = None
    if default_storage.exists(storage_key):
        with default_storage.open(storage_key, "rb") as fh:
            previous_bytes = fh.read()
    elif pre_db_bytes is not None:
        previous_bytes = pre_db_bytes

    archived_path = ""
    if previous_bytes is not None:
        default_storage.save(archive_path, ContentFile(previous_bytes))
        archived_path = archive_path

    if default_storage.exists(storage_key):
        default_storage.delete(storage_key)
    default_storage.save(storage_key, ContentFile(new_bytes))
    return archived_path


def publish_draft(user, note: str) -> SpeciesVersionLog:
    """Atomically apply staged species/synonym edits, export & archive CSVs, log the version, and clear caches."""
    cleaned_note = _clean_note(note)
    if not cleaned_note:
        raise DraftValidationError("A version note is required before publishing.", code="note_required")
    if len(cleaned_note) > MAX_NOTE_LENGTH:
        raise DraftValidationError(
            f"Version note must be {MAX_NOTE_LENGTH} characters or fewer.",
            code="note_too_long",
        )

    with transaction.atomic():
        session = _get_locked_session()
        if session is None:
            raise DraftValidationError("There is no active species draft to publish.", code="no_active_draft")

        if session.editor_id != user.pk:
            raise DraftLockConflict(
                locked_by=shown_name(session.editor.username),
                changes_count=session.changes.count(),
                is_expired=session.is_expired(),
            )

        changes = list(session.changes.all().order_by("created_at", "id"))
        if not changes:
            raise DraftValidationError("No staged changes to publish.", code="no_staged_changes")

        review_snapshot = review_draft(session)
        ordered_changes = sorted(changes, key=lambda c: (PUBLISH_ORDER.get(c.kind, 99), c.created_at, c.id))

        has_species_changes = any(c.kind in SPECIES_CHANGE_KINDS for c in ordered_changes)
        has_synonym_changes = any(c.kind in SYNONYM_CHANGE_KINDS for c in ordered_changes)

        valid_species_key = getattr(settings, "VALID_SPECIES_PATH", "reference/valid_species.csv")
        described_names_key = getattr(settings, "DESCRIBED_NAMES_PATH", "reference/described_names.csv")

        pre_species_bytes = None
        if has_species_changes and not default_storage.exists(valid_species_key) and Taxon.objects.exists():
            pre_species_bytes = export_valid_species_csv()

        pre_synonyms_bytes = None
        if has_synonym_changes and not default_storage.exists(described_names_key) and Synonym.objects.exists():
            pre_synonyms_bytes = export_described_names_csv()

        now = timezone.now()
        touched_taxon_pks = set()

        for ch in ordered_changes:
            after = ch.after or {}
            if ch.kind == Kind.ADD_SPECIES:
                vid = ch.target_id
                if Taxon.objects.filter(valid_species_id=vid).exists():
                    raise DraftValidationError(f"Species ID '{vid}' already exists in the live taxonomy.")
                validated = _validate_fields(after, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS)
                taxon = Taxon.objects.create(
                    path=_next_taxon_root_path(),
                    depth=1,
                    numchild=0,
                    valid_species_id=vid,
                    **validated,
                )
                # Keep any existing Beetles referencing this valid_species_id linked
                Beetles.objects.filter(depicts_valid_name_id=vid, taxon__isnull=True).update(taxon=taxon)

            elif ch.kind == Kind.EDIT_SPECIES:
                vid = ch.target_id
                taxon = Taxon.objects.filter(valid_species_id=vid).first()
                if taxon is None:
                    raise DraftNotFoundError(f"Species '{vid}' no longer exists.")
                validated = _validate_fields(after, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS)
                old_sci_name = taxon.scientific_name or ""
                for field in SPECIES_FIELDS:
                    setattr(taxon, field, validated[field])
                taxon.save(update_fields=[*SPECIES_FIELDS, "updated_at"])
                if validated["scientific_name"] != old_sci_name:
                    KnowledgeTaxon.objects.filter(subject=f"species:{vid}").update(name=validated["scientific_name"])

            elif ch.kind == Kind.ADD_SYNONYM:
                nid = ch.target_id
                vid = after.get("valid_species_id", "")
                taxon = Taxon.objects.filter(valid_species_id=vid).first()
                if taxon is None:
                    raise DraftNotFoundError(f"Species '{vid}' was not found for synonym '{nid}'.")
                if Synonym.objects.filter(name_id=nid).exists():
                    raise DraftValidationError(f"Synonym name ID '{nid}' already exists in the live taxonomy.")
                validated = _validate_fields(after, SYNONYM_FIELDS, SYNONYM_FIELD_MAX_LEN, SYNONYM_REQUIRED_FIELDS)
                Synonym.objects.create(taxon=taxon, name_id=nid, **validated)
                touched_taxon_pks.add(taxon.pk)

            elif ch.kind == Kind.EDIT_SYNONYM:
                nid = ch.target_id
                synonym = Synonym.objects.select_related("taxon").filter(name_id=nid).first()
                if synonym is None:
                    raise DraftNotFoundError(f"Synonym '{nid}' no longer exists.")
                validated = _validate_fields(after, SYNONYM_FIELDS, SYNONYM_FIELD_MAX_LEN, SYNONYM_REQUIRED_FIELDS)
                for field in SYNONYM_FIELDS:
                    setattr(synonym, field, validated[field])
                synonym.save(update_fields=list(SYNONYM_FIELDS))
                touched_taxon_pks.add(synonym.taxon_id)

            elif ch.kind == Kind.DELETE_SYNONYM:
                nid = ch.target_id
                synonym = Synonym.objects.filter(name_id=nid).first()
                if synonym is None:
                    raise DraftNotFoundError(f"Synonym '{nid}' no longer exists.")
                touched_taxon_pks.add(synonym.taxon_id)
                synonym.delete()

        if touched_taxon_pks:
            Taxon.objects.filter(pk__in=touched_taxon_pks).update(updated_at=now)

        valid_species_archive = ""
        if has_species_changes:
            valid_species_archive = _archive_and_write_csv(
                "valid_species",
                valid_species_key,
                pre_species_bytes,
                export_valid_species_csv(),
                now,
            )

        described_names_archive = ""
        if has_synonym_changes:
            described_names_archive = _archive_and_write_csv(
                "described_names",
                described_names_key,
                pre_synonyms_bytes,
                export_described_names_csv(),
                now,
            )

        summary = [
            {
                "kind": item["kind"],
                "kind_label": item["kind_label"],
                "target_id": item["target_id"],
                "species_id": item["species_id"],
                "label": item["label"],
                "diffs": item["diffs"],
                "blast_radius": item["blast_radius"],
            }
            for item in review_snapshot["items"]
        ]

        version_log = SpeciesVersionLog.objects.create(
            published_by=user,
            note=cleaned_note,
            changes_count=len(ordered_changes),
            summary=summary,
            valid_species_archive=valid_species_archive,
            described_names_archive=described_names_archive,
        )
        session.delete()

    from . import knowledge_key_builder
    from .context_processors import clear_species_ref_cache
    from .views import clear_taxonomy_browser_cache

    clear_taxonomy_browser_cache()
    clear_species_ref_cache()
    knowledge_key_builder.bump_key_version()

    return version_log
