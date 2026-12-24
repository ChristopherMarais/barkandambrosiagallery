"""
Service layer for the inline species & synonym draft editor (PR-T3).

Manages single-writer draft locking, staging/unstaging/discarding changes without
mutating live Taxon/Synonym tables, blast-radius preview (affected Beetles ROIs and
KnowledgeFact rows), atomic publishing, automatic CSV export & archive versioning,
and taxonomy cache invalidation.
"""
import csv
import io
import uuid

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from .knowledge_models import (
    KnowledgeConflict,
    KnowledgeDescription,
    KnowledgeEdit,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeTaxon,
)
from .models import Beetles, SpeciesFeaturedImage, Synonym, Taxon, prune_stale_featured_for_species
from .player_names import shown_name
from .scoped_access_models import TaxonAssignment
from .species_draft_models import SpeciesDraftChange, SpeciesDraftSession, SpeciesVersionLog
from .species_list import species_list_updated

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

SPECIES_CHANGE_KINDS = (Kind.ADD_SPECIES, Kind.EDIT_SPECIES, Kind.SPLIT_SPECIES, Kind.MERGE_SPECIES)
SYNONYM_CHANGE_KINDS = (Kind.ADD_SYNONYM, Kind.EDIT_SYNONYM, Kind.DELETE_SYNONYM)
SUPPORTED_KINDS = set(Kind.values)

PUBLISH_ORDER = {
    Kind.ADD_SPECIES: 0,
    Kind.SPLIT_SPECIES: 1,
    Kind.EDIT_SPECIES: 2,
    Kind.MERGE_SPECIES: 3,
    Kind.ADD_SYNONYM: 4,
    Kind.EDIT_SYNONYM: 5,
    Kind.DELETE_SYNONYM: 6,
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


def _compose_authority(authority: str, year: str) -> str:
    auth = _clean_text(authority)
    yr = _clean_text(year)
    if not auth and not yr:
        return ""
    if auth and yr:
        if yr in auth:
            return auth
        if auth.startswith("(") and auth.endswith(")"):
            inner = auth[1:-1].strip().rstrip(",")
            return f"({inner}, {yr})" if inner else yr
        return f"{auth.rstrip(',')}, {yr}"
    return auth or yr


def _autofill_species_fields(raw_fields: dict, *, allow_genus_lookup: bool = True) -> dict:
    """Derive genus/species/subspecies/scientific_name, authority string, and unambiguous lineage so users type less."""
    out = dict(raw_fields or {})
    sci = _clean_text(out.get("scientific_name"))
    genus = _clean_text(out.get("genus"))
    species = _clean_text(out.get("species"))
    subspecies = _clean_text(out.get("subspecies"))

    if sci:
        parts = sci.split()
        if not genus and parts:
            genus = parts[0]
            out["genus"] = genus
        if not species and len(parts) >= 2:
            species = parts[1]
            out["species"] = species
        if not subspecies and len(parts) >= 3:
            subspecies = " ".join(parts[2:])
            out["subspecies"] = subspecies
    elif genus:
        sci = " ".join(p for p in (genus, species, subspecies) if p)
        out["scientific_name"] = sci

    if allow_genus_lookup and genus and not _clean_text(out.get("subfamily")):
        matches = list(
            Taxon.objects.filter(genus__iexact=genus)
            .exclude(subfamily="")
            .values_list("subfamily", "tribe", "subtribe")
            .distinct()[:5]
        )
        subfamilies = {m[0] for m in matches if m[0]}
        if len(subfamilies) == 1:
            out["subfamily"] = next(iter(subfamilies))
            tribes = {m[1] for m in matches if m[1]}
            if not _clean_text(out.get("tribe")) and len(tribes) == 1:
                out["tribe"] = next(iter(tribes))
            subtribes = {m[2] for m in matches if m[2]}
            if not _clean_text(out.get("subtribe")) and len(subtribes) == 1:
                out["subtribe"] = next(iter(subtribes))

    if not _clean_text(out.get("scientific_name_authority")):
        composed = _compose_authority(out.get("authority", ""), out.get("authority_year", ""))
        if composed:
            out["scientific_name_authority"] = composed

    return out


def _autofill_synonym_fields(raw_fields: dict) -> dict:
    """Derive genus/species/subspecies and authority string on a synonym when left blank."""
    out = dict(raw_fields or {})
    sci = _clean_text(out.get("described_scientific_name"))
    genus = _clean_text(out.get("genus"))
    species = _clean_text(out.get("species"))
    subspecies = _clean_text(out.get("subspecies"))
    if sci:
        parts = sci.split()
        if not genus and parts:
            out["genus"] = parts[0]
        if not species and len(parts) >= 2:
            out["species"] = parts[1]
        if not subspecies and len(parts) >= 3:
            out["subspecies"] = " ".join(parts[2:])
    elif genus:
        out["described_scientific_name"] = " ".join(p for p in (genus, species, subspecies) if p)
    if not _clean_text(out.get("described_scientific_name_authority")):
        composed = _compose_authority(out.get("authority", ""), out.get("year", ""))
        if composed:
            out["described_scientific_name_authority"] = composed
    return out


def _clean_id_list(raw_list) -> list:
    if not raw_list:
        return []
    if isinstance(raw_list, (str, int)):
        raw_list = [raw_list]
    out = []
    seen = set()
    for item in raw_list:
        val = _clean_text(item)
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _clean_roi_id_list(raw_list) -> list:
    if not raw_list:
        return []
    if isinstance(raw_list, (str, uuid.UUID)):
        raw_list = [raw_list]
    out = []
    seen = set()
    for item in raw_list:
        try:
            val = str(uuid.UUID(str(item).strip()))
        except (TypeError, ValueError, AttributeError):
            raise DraftValidationError("Specimen ROI IDs must be valid UUIDs.", code="invalid_roi_id")
        if val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _staged_new_species_ids(session: SpeciesDraftSession) -> list:
    return list(
        session.changes.filter(kind__in=(Kind.ADD_SPECIES, Kind.SPLIT_SPECIES)).values_list("target_id", flat=True)
    )


def _staged_merged_source_ids(session: SpeciesDraftSession) -> set:
    return set(session.changes.filter(kind=Kind.MERGE_SPECIES).values_list("target_id", flat=True))


def _staged_merge_dest_ids(session: SpeciesDraftSession) -> set:
    return {
        (ch.after or {}).get("merge_into_species_id", "")
        for ch in session.changes.filter(kind=Kind.MERGE_SPECIES)
        if (ch.after or {}).get("merge_into_species_id")
    }


def _validate_identifier(value, label: str) -> str:
    cleaned = _clean_text(value)
    if not cleaned:
        raise DraftValidationError(f"{label} is required.", code="missing_identifier")
    if len(cleaned) > 255:
        raise DraftValidationError(f"{label} must be 255 characters or fewer.", code="invalid_identifier")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise DraftValidationError(f"{label} cannot contain '/', '\\', or '..'.", code="invalid_identifier")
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
                    raise DraftValidationError(
                        f"{label} must be {max_len} characters or fewer.",
                        code="field_too_long",
                    )
                merged[field] = val
    for req in required_fields:
        if not merged.get(req):
            label = FIELD_LABELS.get(req, req)
            raise DraftValidationError(f"{label} is required.", code=f"missing_{req}")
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
    if change.kind == Kind.SPLIT_SPECIES:
        return (change.after or {}).get("source_species_id") or (change.before or {}).get("source_species_id") or change.target_id
    if change.kind in SPECIES_CHANGE_KINDS:
        return change.target_id
    return (change.after or {}).get("valid_species_id") or (change.before or {}).get("valid_species_id") or ""


def _compute_diffs(change: SpeciesDraftChange) -> list:
    before = change.before or {}
    after = change.after or {}
    if change.kind == Kind.SPLIT_SPECIES:
        diffs = []
        src_name = before.get("source_scientific_name") or before.get("source_species_id") or ""
        if src_name:
            diffs.append({"field": "source_species_id", "label": "Split from", "before": src_name, "after": after.get("scientific_name", "")})
        for f in ("valid_species_id", *SPECIES_FIELDS):
            val = after.get(f, "")
            if val:
                diffs.append({"field": f, "label": FIELD_LABELS.get(f, f), "before": "", "after": val})
        syn_names = after.get("move_synonym_names") or []
        if syn_names:
            diffs.append({"field": "move_synonym_ids", "label": "Move synonyms", "before": src_name, "after": ", ".join(syn_names)})
        roi_ids = after.get("move_roi_ids") or []
        if roi_ids:
            noun = "specimen ROI" if len(roi_ids) == 1 else "specimen ROIs"
            diffs.append({"field": "move_roi_ids", "label": "Reassign specimens", "before": src_name, "after": f"{len(roi_ids)} {noun}"})
        return diffs
    if change.kind == Kind.MERGE_SPECIES:
        src_name = before.get("scientific_name") or change.target_id
        dst_id = after.get("merge_into_species_id", "")
        dst_name = after.get("merge_into_scientific_name") or dst_id
        diffs = [
            {"field": "merge_into_species_id", "label": "Merge into", "before": f"{src_name} (ID {change.target_id})", "after": f"{dst_name} (ID {dst_id})"},
            {"field": "add_as_synonym", "label": "Record as synonym", "before": "", "after": "Yes" if after.get("add_as_synonym", True) else "No"},
            {"field": "move_facts", "label": "Move literature facts", "before": "", "after": "Yes" if after.get("move_facts", True) else "No"},
        ]
        return diffs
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
    if change.kind == Kind.SPLIT_SPECIES:
        after = change.after or {}
        before = change.before or {}
        src_name = before.get("source_scientific_name") or species_names.get(sid, sid)
        new_name = after.get("scientific_name") or change.target_id
        return f"Split species: {src_name} -> new {new_name} (ID {change.target_id})"
    if change.kind == Kind.MERGE_SPECIES:
        before = change.before or {}
        after = change.after or {}
        src_name = before.get("scientific_name") or species_names.get(change.target_id, change.target_id)
        dst_id = after.get("merge_into_species_id", "")
        dst_name = after.get("merge_into_scientific_name") or species_names.get(dst_id, dst_id)
        return f"Join / merge species: {src_name} (ID {change.target_id}) -> {dst_name} (ID {dst_id})"
    syn_name = (
        (change.after or {}).get("described_scientific_name")
        or (change.before or {}).get("described_scientific_name")
        or change.target_id
    )
    target_desc = f"{sp_name} (ID {sid})" if sp_name else f"ID {sid}"
    if change.kind == Kind.ADD_SYNONYM:
        return f"Add synonym: {syn_name} -> {target_desc}"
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
    species_ids = set()
    for c in changes:
        sid = _species_id_for_change(c)
        if sid:
            species_ids.add(sid)
        if c.kind == Kind.MERGE_SPECIES:
            dst_id = (c.after or {}).get("merge_into_species_id")
            if dst_id:
                species_ids.add(dst_id)
    species_ids = sorted(species_ids)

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
        # Include staged new/split species names so reviews show the new species name
        for ch in changes:
            if ch.kind in (Kind.ADD_SPECIES, Kind.EDIT_SPECIES, Kind.SPLIT_SPECIES) and (ch.after or {}).get("scientific_name"):
                species_names[ch.target_id] = ch.after["scientific_name"]

    items = []
    species_changes_count = 0
    synonym_changes_count = 0
    will_export_described_names = False
    merge_source_ids = [ch.target_id for ch in changes if ch.kind == Kind.MERGE_SPECIES]
    merge_sources_with_syns = set()
    if merge_source_ids:
        merge_sources_with_syns = set(
            Synonym.objects.filter(taxon__valid_species_id__in=merge_source_ids)
            .values_list("taxon__valid_species_id", flat=True)
            .distinct()
        )
    for ch in changes:
        sid = _species_id_for_change(ch)
        if ch.kind in SPECIES_CHANGE_KINDS:
            species_changes_count += 1
        elif ch.kind in SYNONYM_CHANGE_KINDS:
            synonym_changes_count += 1
            will_export_described_names = True
        if ch.kind == Kind.SPLIT_SPECIES and ((ch.after or {}).get("move_synonym_ids") or (ch.after or {}).get("promote_synonym_id")):
            will_export_described_names = True
        if ch.kind == Kind.MERGE_SPECIES and ((ch.after or {}).get("add_as_synonym", True) or ch.target_id in merge_sources_with_syns):
            will_export_described_names = True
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
        "will_export_described_names": will_export_described_names,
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
            active_rois_qs = Beetles.objects.filter(is_deleted=False, depicts_valid_name_id=sid).select_related("image_asset").order_by("id")
            payload["roi_count"] = active_rois_qs.count()
            payload["rois"] = [
                {
                    "id": str(b.id),
                    "alias_id": b.alias_id or f"ROI {str(b.id)[:8]}",
                    "specimen_id": b.depicts_specimen or "",
                    "aspect": b.aspect or "",
                }
                for b in active_rois_qs[:60]
            ]
            payload["fact_count"] = KnowledgeFact.objects.filter(subject=f"species:{sid}", in_release=True).count()
        else:
            payload["species"] = None
            payload["synonyms"] = []
            payload["roi_count"] = 0
            payload["rois"] = []
            payload["fact_count"] = 0

    return payload


@transaction.atomic
def stage_change(
    user,
    kind: str,
    target_id: str = "",
    fields=None,
    valid_species_id: str = "",
    extra=None,
) -> dict:
    """Stage a single species or synonym edit in the active draft without mutating live Taxon/Synonym."""
    kind = _clean_text(kind)
    if kind not in SUPPORTED_KINDS:
        raise DraftValidationError(f"Unsupported change kind: '{kind or '(blank)'}'.", code="unsupported_kind")

    fields = fields if isinstance(fields, dict) else {}
    extra = extra if isinstance(extra, dict) else {}
    session = _acquire_session_for_write(user)

    if kind == Kind.EDIT_SPECIES:
        return _stage_edit_species(session, target_id, fields)
    if kind == Kind.ADD_SPECIES:
        return _stage_add_species(session, target_id, fields, valid_species_id)
    if kind == Kind.SPLIT_SPECIES:
        return _stage_split_species(session, target_id or valid_species_id, fields, extra)
    if kind == Kind.MERGE_SPECIES:
        return _stage_merge_species(session, target_id or valid_species_id, fields, extra)
    if kind == Kind.ADD_SYNONYM:
        return _stage_add_synonym(session, target_id, fields, valid_species_id)
    if kind == Kind.EDIT_SYNONYM:
        return _stage_edit_synonym(session, target_id, fields)
    if kind == Kind.DELETE_SYNONYM:
        return _stage_delete_synonym(session, target_id)

    raise DraftValidationError(f"Unsupported change kind: '{kind}'.")


def _stage_edit_species(session: SpeciesDraftSession, target_id: str, fields: dict) -> dict:
    vid = _validate_identifier(target_id or fields.get("valid_species_id", ""), "Valid species ID")

    if vid in _staged_merged_source_ids(session):
        raise DraftValidationError(
            f"Species '{vid}' is staged for merge. Unstage the merge first to edit it.",
            code="species_staged_for_merge",
        )

    # Editing a species that was newly added or split in this same draft session updates that staged record in place
    staged_add = session.changes.filter(kind__in=(Kind.ADD_SPECIES, Kind.SPLIT_SPECIES), target_id=vid).first()
    if staged_add is not None:
        updated_fields = _validate_fields(
            fields, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS, base=staged_add.after
        )
        new_after = dict(staged_add.after or {})
        new_after.update({"valid_species_id": vid, **updated_fields})
        staged_add.after = new_after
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
    staged_new_ids = _staged_new_species_ids(session)
    if raw_vid:
        vid = _validate_identifier(raw_vid, "Valid species ID")
        if Taxon.objects.filter(valid_species_id=vid).exists() or vid in staged_new_ids:
            _cleanup_if_empty(session)
            raise DraftValidationError(f"Species ID '{vid}' already exists.", code="duplicate_species_id")
    else:
        existing_ids = list(Taxon.objects.values_list("valid_species_id", flat=True)) + staged_new_ids
        vid = _next_numeric_id(existing_ids)

    prepared = _autofill_species_fields(fields, allow_genus_lookup=True)
    validated = _validate_fields(prepared, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS)
    after_snap = {"valid_species_id": vid, **validated}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.ADD_SPECIES,
        target_id=vid,
        before={},
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_split_species(session: SpeciesDraftSession, source_species_id: str, fields: dict, extra: dict) -> dict:
    source_vid = _validate_identifier(
        source_species_id or extra.get("source_species_id", ""), "Source species ID"
    )
    if source_vid in _staged_merged_source_ids(session):
        _cleanup_if_empty(session)
        raise DraftValidationError(
            f"Species '{source_vid}' is staged for merge and cannot be split.",
            code="species_staged_for_merge",
        )

    source_taxon = Taxon.objects.filter(valid_species_id=source_vid).first()
    if source_taxon is None:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Species '{source_vid}' was not found.")

    promote_syn_id = _clean_text(extra.get("promote_synonym_id"))
    move_syn_ids = _clean_id_list(extra.get("move_synonym_ids"))
    move_roi_ids = _clean_roi_id_list(extra.get("move_roi_ids"))

    promoted_syn = None
    if promote_syn_id:
        promoted_syn = Synonym.objects.filter(name_id=promote_syn_id, taxon=source_taxon).first()
        if promoted_syn is None:
            _cleanup_if_empty(session)
            raise DraftValidationError(
                f"Synonym '{promote_syn_id}' does not belong to species '{source_vid}'.",
                code="split_invalid_synonym",
            )
        if promote_syn_id not in move_syn_ids:
            move_syn_ids.insert(0, promote_syn_id)

    move_syn_names = []
    if move_syn_ids:
        live_syns = {
            s.name_id: s.described_scientific_name
            for s in Synonym.objects.filter(name_id__in=move_syn_ids, taxon=source_taxon)
        }
        missing = [nid for nid in move_syn_ids if nid not in live_syns]
        if missing:
            _cleanup_if_empty(session)
            raise DraftValidationError(
                f"Synonym(s) {', '.join(missing)} do not belong to species '{source_vid}'.",
                code="split_invalid_synonym",
            )
        already_claimed = set()
        for existing_split in session.changes.filter(kind=Kind.SPLIT_SPECIES):
            already_claimed.update((existing_split.after or {}).get("move_synonym_ids") or ())
        overlap = [nid for nid in move_syn_ids if nid in already_claimed]
        if overlap:
            _cleanup_if_empty(session)
            raise DraftValidationError(
                f"Synonym(s) {', '.join(overlap)} are already staged to move in another split.",
                code="split_synonym_conflict",
            )
        move_syn_names = [live_syns[nid] for nid in move_syn_ids]

    if move_roi_ids:
        live_roi_ids = {
            str(uid)
            for uid in Beetles.objects.filter(
                is_deleted=False, depicts_valid_name_id=source_vid, id__in=move_roi_ids
            ).values_list("id", flat=True)
        }
        missing_rois = [rid for rid in move_roi_ids if rid not in live_roi_ids]
        if missing_rois:
            _cleanup_if_empty(session)
            raise DraftValidationError(
                f"Selected specimen ROI(s) do not belong to species '{source_vid}'.",
                code="split_invalid_roi",
            )

    # Inherit lineage defaults from source species (and promoted synonym if chosen) so users only fill the new name
    merged_raw = {
        "subfamily": source_taxon.subfamily or "",
        "tribe": source_taxon.tribe or "",
        "subtribe": source_taxon.subtribe or "",
        "genus": source_taxon.genus or "",
    }
    if promoted_syn is not None:
        merged_raw.update({
            "scientific_name": promoted_syn.described_scientific_name or "",
            "scientific_name_authority": promoted_syn.described_scientific_name_authority or "",
            "genus": promoted_syn.genus or source_taxon.genus or "",
            "species": promoted_syn.species or "",
            "subspecies": promoted_syn.subspecies or "",
            "authority": promoted_syn.authority or "",
            "authority_year": promoted_syn.year or "",
            "original_genus": promoted_syn.genus or "",
        })
    for k, v in (fields or {}).items():
        if _clean_text(v):
            merged_raw[k] = v

    # When only a scientific_name was typed, let _autofill_species_fields parse its genus/species rather than forcing source's genus
    typed_sci = _clean_text((fields or {}).get("scientific_name"))
    if typed_sci and not _clean_text((fields or {}).get("genus")):
        merged_raw["genus"] = ""
    if typed_sci and not _clean_text((fields or {}).get("species")):
        merged_raw["species"] = ""

    prepared = _autofill_species_fields(merged_raw, allow_genus_lookup=True)
    if not _clean_text(prepared.get("subfamily")):
        prepared["subfamily"] = source_taxon.subfamily or ""
    validated = _validate_fields(prepared, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS)

    if validated["scientific_name"].casefold() == (source_taxon.scientific_name or "").strip().casefold():
        _cleanup_if_empty(session)
        raise DraftValidationError(
            "The new split species must have a different scientific name than the original species.",
            code="split_same_name",
        )

    raw_new_vid = _clean_text(extra.get("new_valid_species_id") or fields.get("valid_species_id", ""))
    staged_new_ids = _staged_new_species_ids(session)
    if raw_new_vid:
        new_vid = _validate_identifier(raw_new_vid, "New valid species ID")
        if Taxon.objects.filter(valid_species_id=new_vid).exists() or new_vid in staged_new_ids:
            _cleanup_if_empty(session)
            raise DraftValidationError(f"Species ID '{new_vid}' already exists.", code="duplicate_species_id")
    else:
        existing_ids = list(Taxon.objects.values_list("valid_species_id", flat=True)) + staged_new_ids
        new_vid = _next_numeric_id(existing_ids)

    before_snap = {
        "source_species_id": source_vid,
        "source_scientific_name": source_taxon.scientific_name or "",
    }
    after_snap = {
        "valid_species_id": new_vid,
        "source_species_id": source_vid,
        **validated,
        "promote_synonym_id": promote_syn_id,
        "move_synonym_ids": move_syn_ids,
        "move_synonym_names": move_syn_names,
        "move_roi_ids": move_roi_ids,
    }

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.SPLIT_SPECIES,
        target_id=new_vid,
        before=before_snap,
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_merge_species(session: SpeciesDraftSession, source_species_id: str, fields: dict, extra: dict) -> dict:
    source_vid = _validate_identifier(
        source_species_id or extra.get("source_species_id", ""), "Source species ID"
    )
    dest_vid = _validate_identifier(
        extra.get("merge_into_species_id") or fields.get("merge_into_species_id", ""), "Target species ID"
    )
    if source_vid == dest_vid:
        _cleanup_if_empty(session)
        raise DraftValidationError(
            "Cannot merge a species into itself. Choose a different target species.",
            code="merge_same_species",
        )

    source_taxon = Taxon.objects.filter(valid_species_id=source_vid).first()
    if source_taxon is None:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Species '{source_vid}' was not found.")

    dest_taxon = Taxon.objects.filter(valid_species_id=dest_vid).first()
    dest_staged = session.changes.filter(kind__in=(Kind.ADD_SPECIES, Kind.SPLIT_SPECIES), target_id=dest_vid).first()
    if dest_taxon is None and dest_staged is None:
        _cleanup_if_empty(session)
        raise DraftNotFoundError(f"Target species '{dest_vid}' was not found.")

    if dest_vid in _staged_merged_source_ids(session):
        _cleanup_if_empty(session)
        raise DraftValidationError(
            f"Target species '{dest_vid}' is itself staged for merge. Pick a surviving target species.",
            code="merge_target_staged_for_merge",
        )

    if source_vid in _staged_merge_dest_ids(session):
        _cleanup_if_empty(session)
        raise DraftValidationError(
            f"Species '{source_vid}' is already the target of another staged merge.",
            code="merge_source_is_target",
        )

    for split_ch in session.changes.filter(kind=Kind.SPLIT_SPECIES):
        if (split_ch.after or {}).get("source_species_id") == source_vid:
            _cleanup_if_empty(session)
            raise DraftValidationError(
                f"Unstage the split from species '{source_vid}' before merging it.",
                code="merge_conflict_split",
            )

    for syn_ch in session.changes.filter(kind__in=SYNONYM_CHANGE_KINDS):
        if _species_id_for_change(syn_ch) == source_vid:
            _cleanup_if_empty(session)
            raise DraftValidationError(
                f"Unstage synonym changes on species '{source_vid}' before merging it.",
                code="merge_conflict_synonym",
            )

    # Clear any pending edit_species on the species being retired so it does not conflict on publish
    session.changes.filter(kind=Kind.EDIT_SPECIES, target_id=source_vid).delete()

    add_as_synonym = extra.get("add_as_synonym", True)
    if isinstance(add_as_synonym, str):
        add_as_synonym = add_as_synonym.strip().lower() not in ("0", "false", "no", "off")
    else:
        add_as_synonym = bool(add_as_synonym)

    move_facts = extra.get("move_facts", True)
    if isinstance(move_facts, str):
        move_facts = move_facts.strip().lower() not in ("0", "false", "no", "off")
    else:
        move_facts = bool(move_facts)

    dest_name = (
        dest_taxon.scientific_name
        if dest_taxon is not None
        else ((dest_staged.after or {}).get("scientific_name") or dest_vid)
    )
    before_snap = _taxon_snapshot(source_taxon)
    after_snap = {
        "merge_into_species_id": dest_vid,
        "merge_into_scientific_name": dest_name,
        "add_as_synonym": add_as_synonym,
        "move_facts": move_facts,
    }

    existing = session.changes.filter(kind=Kind.MERGE_SPECIES, target_id=source_vid).first()
    if existing is not None:
        existing.before = before_snap
        existing.after = after_snap
        existing.save(update_fields=["before", "after", "updated_at"])
        return {"change": serialize_change(existing), "noop": False}

    change = SpeciesDraftChange.objects.create(
        session=session,
        kind=Kind.MERGE_SPECIES,
        target_id=source_vid,
        before=before_snap,
        after=after_snap,
    )
    return {"change": serialize_change(change), "noop": False}


def _stage_add_synonym(session: SpeciesDraftSession, target_id: str, fields: dict, valid_species_id: str) -> dict:
    vid = _validate_identifier(
        valid_species_id or fields.get("valid_species_id", ""), "Valid species ID"
    )
    if vid in _staged_merged_source_ids(session):
        _cleanup_if_empty(session)
        raise DraftValidationError(
            f"Species '{vid}' is staged for merge and cannot receive new synonyms.",
            code="species_staged_for_merge",
        )

    species_exists = (
        Taxon.objects.filter(valid_species_id=vid).exists()
        or session.changes.filter(kind__in=(Kind.ADD_SPECIES, Kind.SPLIT_SPECIES), target_id=vid).exists()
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
            raise DraftValidationError(f"Synonym name ID '{nid}' already exists.", code="duplicate_synonym_id")
    else:
        existing_nids = list(Synonym.objects.values_list("name_id", flat=True)) + staged_new_nids
        nid = _next_numeric_id(existing_nids)

    prepared = _autofill_synonym_fields(fields)
    validated = _validate_fields(prepared, SYNONYM_FIELDS, SYNONYM_FIELD_MAX_LEN, SYNONYM_REQUIRED_FIELDS)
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
        raise DraftValidationError(
            "This synonym is staged for removal. Unstage the removal first to edit it.",
            code="synonym_staged_for_delete",
        )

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
    # If unstaging a newly added/split species, also drop any staged synonyms or merges targeting it
    if change.kind in (Kind.ADD_SPECIES, Kind.SPLIT_SPECIES):
        new_vid = change.target_id
        for syn_ch in list(session.changes.filter(kind=Kind.ADD_SYNONYM)):
            if (syn_ch.after or {}).get("valid_species_id") == new_vid:
                removed_ids.append(syn_ch.id)
                syn_ch.delete()
        for merge_ch in list(session.changes.filter(kind=Kind.MERGE_SPECIES)):
            if (merge_ch.after or {}).get("merge_into_species_id") == new_vid:
                removed_ids.append(merge_ch.id)
                merge_ch.delete()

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
        has_synonym_changes = any(c.kind in SYNONYM_CHANGE_KINDS for c in ordered_changes) or any(
            (c.kind == Kind.SPLIT_SPECIES and ((c.after or {}).get("move_synonym_ids") or (c.after or {}).get("promote_synonym_id")))
            or c.kind == Kind.MERGE_SPECIES
            for c in ordered_changes
        )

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
        synonym_mutated = any(c.kind in SYNONYM_CHANGE_KINDS for c in ordered_changes)
        kg_refresh_subjects = {}
        kg_refresh_groups = set()
        merged = {}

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

            elif ch.kind == Kind.SPLIT_SPECIES:
                new_vid = ch.target_id
                source_vid = after.get("source_species_id", "")
                source_taxon = Taxon.objects.filter(valid_species_id=source_vid).first()
                if source_taxon is None:
                    raise DraftNotFoundError(f"Source species '{source_vid}' no longer exists.")
                if Taxon.objects.filter(valid_species_id=new_vid).exists():
                    raise DraftValidationError(f"Species ID '{new_vid}' already exists in the live taxonomy.")
                validated = _validate_fields(after, SPECIES_FIELDS, SPECIES_FIELD_MAX_LEN, SPECIES_REQUIRED_FIELDS)
                new_taxon = Taxon.objects.create(
                    path=_next_taxon_root_path(),
                    depth=1,
                    numchild=0,
                    valid_species_id=new_vid,
                    **validated,
                )
                Beetles.objects.filter(depicts_valid_name_id=new_vid, taxon__isnull=True).update(taxon=new_taxon)

                move_syn_ids = _clean_id_list(after.get("move_synonym_ids"))
                promote_syn_id = _clean_text(after.get("promote_synonym_id"))
                if promote_syn_id and promote_syn_id not in move_syn_ids:
                    move_syn_ids.insert(0, promote_syn_id)
                if move_syn_ids:
                    moved_n = Synonym.objects.filter(name_id__in=move_syn_ids, taxon=source_taxon).update(taxon=new_taxon)
                    if moved_n:
                        synonym_mutated = True
                        touched_taxon_pks.add(source_taxon.pk)
                        touched_taxon_pks.add(new_taxon.pk)

                move_roi_ids = _clean_roi_id_list(after.get("move_roi_ids"))
                if move_roi_ids:
                    affected_assets = list(
                        Beetles.objects.filter(is_deleted=False, depicts_valid_name_id=source_vid, id__in=move_roi_ids)
                        .exclude(image_asset_id__isnull=True)
                        .values_list("image_asset_id", flat=True)
                        .distinct()
                    )
                    Beetles.objects.filter(
                        is_deleted=False, depicts_valid_name_id=source_vid, id__in=move_roi_ids
                    ).update(taxon=new_taxon, depicts_valid_name_id=new_vid)
                    for asset_id in affected_assets:
                        prune_stale_featured_for_species(asset_id, source_vid)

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

            elif ch.kind == Kind.MERGE_SPECIES:
                source_vid = ch.target_id
                dest_vid = after.get("merge_into_species_id", "")
                source_taxon = Taxon.objects.filter(valid_species_id=source_vid).first()
                if source_taxon is None:
                    raise DraftNotFoundError(f"Source species '{source_vid}' no longer exists.")
                dest_taxon = Taxon.objects.filter(valid_species_id=dest_vid).first()
                if dest_taxon is None:
                    raise DraftNotFoundError(f"Target species '{dest_vid}' no longer exists.")

                # 1. Move existing synonyms from source to destination
                moved_syns = Synonym.objects.filter(taxon=source_taxon).update(taxon=dest_taxon)
                if moved_syns:
                    synonym_mutated = True

                # 2. Optionally record source species' accepted name as a synonym of destination
                if after.get("add_as_synonym", True) and source_taxon.scientific_name:
                    already_syn = Synonym.objects.filter(
                        taxon=dest_taxon,
                        described_scientific_name__iexact=source_taxon.scientific_name,
                    ).exists()
                    if not already_syn:
                        next_nid = _next_numeric_id(Synonym.objects.values_list("name_id", flat=True))
                        Synonym.objects.create(
                            taxon=dest_taxon,
                            name_id=next_nid,
                            described_scientific_name=source_taxon.scientific_name,
                            described_scientific_name_authority=source_taxon.scientific_name_authority or "",
                            genus=source_taxon.genus or "",
                            species=source_taxon.species or "",
                            subspecies=source_taxon.subspecies or "",
                            authority=source_taxon.authority or "",
                            year=source_taxon.authority_year or "",
                        )
                        synonym_mutated = True

                # 3. Reassign all active specimen ROIs from source to destination
                Beetles.objects.filter(
                    Q(is_deleted=False) & (Q(taxon=source_taxon) | Q(depicts_valid_name_id=source_vid))
                ).update(taxon=dest_taxon, depicts_valid_name_id=dest_vid)
                Beetles.objects.filter(is_deleted=True, taxon=source_taxon).update(taxon=None)

                # 4. Migrate or clean up SpeciesFeaturedImage
                src_feat = SpeciesFeaturedImage.objects.filter(valid_species_id=source_vid).first()
                if src_feat is not None:
                    if SpeciesFeaturedImage.objects.filter(valid_species_id=dest_vid).exists():
                        src_feat.delete()
                    else:
                        src_feat.valid_species_id = dest_vid
                        src_feat.save(update_fields=["valid_species_id"])

                # 5. Migrate scoped TaxonAssignment rows for the retired species
                for ta in list(
                    TaxonAssignment.objects.filter(rank=TaxonAssignment.Rank.SPECIES, taxon_value=source_vid)
                ):
                    existing_ta = TaxonAssignment.objects.filter(
                        user_id=ta.user_id, rank=TaxonAssignment.Rank.SPECIES, taxon_value=dest_vid
                    ).first()
                    if existing_ta is not None:
                        if not ta.sections or not existing_ta.sections:
                            existing_ta.sections = []
                        else:
                            existing_ta.sections = sorted(set(existing_ta.sections) | set(ta.sections))
                        existing_ta.save(update_fields=["sections"])
                        ta.delete()
                    else:
                        ta.taxon_value = dest_vid
                        ta.save(update_fields=["taxon_value"])

                # 6. Optionally migrate knowledge-graph facts, descriptions, keys, conflicts, edits
                src_subj = f"species:{source_vid}"
                dst_subj = f"species:{dest_vid}"
                for rank_col in ("subfamily", "tribe", "subtribe", "genus"):
                    for t_obj in (source_taxon, dest_taxon):
                        rval = getattr(t_obj, rank_col, "") or ""
                        if rval:
                            kg_refresh_groups.add(f"{rank_col}:{rval}")

                if after.get("move_facts", True):
                    dst_facts = {}
                    for df in KnowledgeFact.objects.filter(subject=dst_subj, in_release=True):
                        fkey = (df.predicate, df.target or "", (df.label or "").strip().casefold())
                        dst_facts.setdefault(fkey, df)
                    for sf in list(KnowledgeFact.objects.filter(subject=src_subj)):
                        fkey = (sf.predicate, sf.target or "", (sf.label or "").strip().casefold())
                        match_df = dst_facts.get(fkey) if sf.in_release else None
                        if match_df is not None:
                            existing_ev = set(
                                KnowledgeEvidence.objects.filter(fact=match_df).values_list("source_id", "supports")
                            )
                            for ev in list(KnowledgeEvidence.objects.filter(fact=sf)):
                                if (ev.source_id, ev.supports) in existing_ev:
                                    ev.delete()
                                else:
                                    ev.fact = match_df
                                    ev.save(update_fields=["fact"])
                                    existing_ev.add((ev.source_id, ev.supports))
                            sup_count = (
                                KnowledgeEvidence.objects.filter(fact=match_df, supports=True)
                                .values("source_id")
                                .distinct()
                                .count()
                            )
                            if sup_count > match_df.works:
                                match_df.works = sup_count
                                match_df.save(update_fields=["works"])
                            sf.in_release = False
                            sf.save(update_fields=["in_release"])
                        else:
                            sf.subject = dst_subj
                            sf.save(update_fields=["subject"])
                            if sf.in_release:
                                dst_facts[fkey] = sf

                    KnowledgeDescription.objects.filter(subject=src_subj).update(subject=dst_subj)
                    KnowledgeKey.objects.filter(subject=src_subj).update(subject=dst_subj)
                    KnowledgeConflict.objects.filter(subject=src_subj).update(subject=dst_subj)
                    KnowledgeEdit.objects.filter(subject=src_subj).update(subject=dst_subj)
                    kg_refresh_subjects[dst_subj] = dest_taxon.scientific_name or dest_vid

                KnowledgeTaxon.objects.filter(subject=src_subj).delete()
                touched_taxon_pks.add(dest_taxon.pk)
                source_taxon.delete()
                merged[source_vid] = dest_vid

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

        if kg_refresh_subjects or kg_refresh_groups:
            from . import knowledge_edits

            if kg_refresh_subjects:
                sp_list = sorted(kg_refresh_subjects)
                knowledge_edits._refresh_species(sp_list, set(sp_list), kg_refresh_subjects)
            all_refresh = sorted(set(kg_refresh_subjects) | kg_refresh_groups)
            if all_refresh:
                knowledge_edits._later(all_refresh, all_refresh)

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
        if synonym_mutated:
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
        species_list_updated.send(sender=SpeciesVersionLog, merged=merged)

    from . import knowledge_key_builder, taxonomy_cache
    from .context_processors import clear_species_ref_cache
    from .views import clear_taxonomy_browser_cache

    clear_taxonomy_browser_cache()
    taxonomy_cache.bump_facts_version()
    clear_species_ref_cache()
    knowledge_key_builder.bump_key_version()

    return version_log
