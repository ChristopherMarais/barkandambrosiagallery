"""
Centralized, fail-closed object-level scoped access control for:
  1. Images & ROIs: uploaders (ImageAsset.added_by) and assigned users (ImageAssignment) can annotate and edit
     ONLY their own or assigned UNVALIDATED images and UNVALIDATED ROIs. Validated records are locked read-only
     for scoped users. Global curator switches (areas.BOXES / ANNOTATE / VALIDATE) remain strictly untouched.
  2. Taxonomy facts: users with TaxonAssignment rows can edit unvalidated facts ONLY within their assigned
     taxon branch(es) (exact taxon and descendants, never siblings or parents) and allowed fact sections.
     Fact validation (fact_validate) and already-validated facts remain restricted to global fact editors.
"""
from functools import wraps
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.signals import post_delete, post_save
from django.http import Http404, JsonResponse
from django.shortcuts import render

from . import knowledge_people
from .areas import ANNOTATE, BOXES, BY_KEY, LABELS, SPECIES, has_area
from .knowledge_models import KnowledgeEdit, KnowledgeFact
from .models import AssignmentAuditLog, ImageAsset, ImageAssignment, Taxon, TaxonAssignment

_VALID_SUBJECT_RANKS = frozenset({"subfamily", "tribe", "subtribe", "genus", "species"})
_VALID_SECTION_KEYS = tuple(KnowledgeFact.Section.values)
_VALID_SECTION_SET = frozenset(_VALID_SECTION_KEYS)

SCOPED_NAV_CACHE_PREFIX = "scoped_access:nav:v1:"
SCOPED_NAV_CACHE_TTL = 300
_signals_registered = False


# ---------------------------------------------------------------------------
# User & Global Switch Predicates (never broaden areas.has_area)
# ---------------------------------------------------------------------------

def is_active_user(user) -> bool:
    """True only for an authenticated, active user account backed by a database primary key."""
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "pk", None) is not None
    )


def has_global_boxes(user) -> bool:
    return has_area(user, BOXES)


def has_global_annotate(user) -> bool:
    return has_area(user, ANNOTATE)


def area_or_scoped_required(area, scoped_check, page="accounts/needs_access.html", on_denied="page"):
    """
    Route guard analogous to areas.area_required that also permits active users satisfying ``scoped_check(user)``.
    Records ``_access_switch`` with the base area switch(es) for test_access_guard, and keeps anonymous / denied
    responses identical to area_required for users without global or scoped access.
    """
    keys = area if isinstance(area, (tuple, list)) else (area,)

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if any(has_area(request.user, key) for key in keys) or scoped_check(request.user):
                return view(request, *args, **kwargs)
            if not getattr(request.user, "is_authenticated", False):
                return redirect_to_login(request.get_full_path(), "login")
            if on_denied == "login":
                return redirect_to_login(request.get_full_path(), "login")
            if on_denied == "404":
                raise Http404("Not found")
            if on_denied == "json":
                return JsonResponse({"error": "You do not have access to this action."}, status=403)
            label = " or ".join(LABELS.get(key, key) for key in keys)
            can_request = any(key in BY_KEY and not BY_KEY[key].site_tool for key in keys)
            return render(request, page, {"area": label, "can_request": can_request}, status=403)

        wrapped._access_switch = keys
        return wrapped

    return decorator


# ---------------------------------------------------------------------------
# Scoped Image & ROI Access
# ---------------------------------------------------------------------------

def _clear_scoped_presence(user) -> None:
    if user is None:
        return
    wrapped = getattr(user, "_wrapped", None)
    if wrapped is not None and hasattr(wrapped, "__dict__"):
        wrapped.__dict__.pop("_scoped_presence", None)
    if hasattr(user, "__dict__"):
        user.__dict__.pop("_scoped_presence", None)


def scoped_nav_cache_key(user_id) -> str:
    return f"{SCOPED_NAV_CACHE_PREFIX}{user_id}"


def invalidate_scoped_nav_cache(user_ids) -> None:
    """Invalidate the nav-display-only scoped tab cache for one or more user IDs (or User instances)."""
    if user_ids is None:
        return
    if isinstance(user_ids, (int, str)) or hasattr(user_ids, "pk"):
        items = (user_ids,)
    else:
        items = user_ids
    keys = []
    seen = set()
    for item in items:
        if hasattr(item, "pk"):
            _clear_scoped_presence(item)
            uid = item.pk
        else:
            uid = item
        if uid is not None and uid not in seen:
            seen.add(uid)
            keys.append(scoped_nav_cache_key(uid))
    if not keys:
        return
    try:
        cache.delete_many(keys)
    except Exception:
        pass


def _on_image_asset_changed(sender, instance, **kwargs):
    user_ids = []
    if instance.added_by_id:
        user_ids.append(instance.added_by_id)
    if getattr(instance, "is_deleted", False) and instance.pk:
        user_ids.extend(
            ImageAssignment.objects.filter(image_asset_id=instance.pk).values_list("user_id", flat=True)
        )
    if user_ids:
        invalidate_scoped_nav_cache(user_ids)


def _on_assignment_changed(sender, instance, **kwargs):
    if instance.user_id:
        invalidate_scoped_nav_cache([instance.user_id])


def register_signals() -> None:
    """Register post_save/post_delete receivers to keep nav-display scoped flags fresh immediately."""
    global _signals_registered
    if _signals_registered:
        return
    _signals_registered = True
    post_save.connect(_on_image_asset_changed, sender=ImageAsset, dispatch_uid="scoped_access.image_asset_save")
    post_delete.connect(_on_image_asset_changed, sender=ImageAsset, dispatch_uid="scoped_access.image_asset_delete")
    post_save.connect(_on_assignment_changed, sender=ImageAssignment, dispatch_uid="scoped_access.image_assign_save")
    post_delete.connect(_on_assignment_changed, sender=ImageAssignment, dispatch_uid="scoped_access.image_assign_delete")
    post_save.connect(_on_assignment_changed, sender=TaxonAssignment, dispatch_uid="scoped_access.taxon_assign_save")
    post_delete.connect(_on_assignment_changed, sender=TaxonAssignment, dispatch_uid="scoped_access.taxon_assign_delete")


def _scoped_presence(user, *, cached: bool = False) -> tuple[bool, bool]:
    """
    Return ``(has_image_access, has_taxon_assignment)`` in a single lightweight EXISTS query.
    When ``cached=True`` (used ONLY by nav/context processors for tab display, NEVER for authorization checks),
    reads and writes a short-lived per-user Django cache entry in addition to the per-request user attribute.
    """
    if not is_active_user(user):
        return False, False
    cache_key = scoped_nav_cache_key(user.pk)
    if cached:
        hit = getattr(user, "_scoped_presence", None)
        if hit is not None:
            return hit
        try:
            remote_hit = cache.get(cache_key)
        except Exception:
            remote_hit = None
        if isinstance(remote_hit, (tuple, list)) and len(remote_hit) == 2:
            result = (bool(remote_hit[0]), bool(remote_hit[1]))
            try:
                user._scoped_presence = result
            except AttributeError:
                pass
            return result
    User = get_user_model()
    row = (
        User.objects.filter(pk=user.pk)
        .annotate(
            _has_own_img=Exists(ImageAsset.objects.filter(added_by_id=OuterRef("pk"), is_deleted=False)),
            _has_assign_img=Exists(
                ImageAssignment.objects.filter(user_id=OuterRef("pk"), image_asset__is_deleted=False)
            ),
            _has_assign_taxon=Exists(TaxonAssignment.objects.filter(user_id=OuterRef("pk"))),
        )
        .values_list("_has_own_img", "_has_assign_img", "_has_assign_taxon")
        .first()
    )
    if not row:
        result = (False, False)
    else:
        result = (bool(row[0] or row[1]), bool(row[2]))
    if cached:
        try:
            user._scoped_presence = result
        except AttributeError:
            pass
        try:
            cache.set(cache_key, result, SCOPED_NAV_CACHE_TTL)
        except Exception:
            pass
    return result


def has_any_scoped_image_access(user, *, cached: bool = False) -> bool:
    """True when an active user owns at least one live uploaded image or holds an active ImageAssignment."""
    if not is_active_user(user):
        return False
    return _scoped_presence(user, cached=cached)[0]


def can_open_annotate(user, *, cached: bool = False) -> bool:
    return has_global_boxes(user) or has_any_scoped_image_access(user, cached=cached)


def is_scoped_only_annotator(user) -> bool:
    return (not has_global_boxes(user)) and has_any_scoped_image_access(user)


def can_edit_image_records(user) -> bool:
    """True if user can edit names/metadata (globally via ANNOTATE, or on owned/assigned unvalidated images)."""
    return has_global_annotate(user) or has_any_scoped_image_access(user)


def editable_image_assets_q(user) -> Q:
    """
    Q matching ImageAssets owned by or explicitly assigned to an active user (never matches anonymous/inactive).
    Uses a semi-join subquery instead of a JOIN so callers never duplicate rows or need .distinct().
    """
    if not is_active_user(user):
        return Q(pk__in=[])
    assigned_ids = ImageAssignment.objects.filter(user_id=user.pk).values("image_asset_id")
    return Q(added_by_id=user.pk) | Q(id__in=assigned_ids)


def filter_accessible_images(qs, user):
    """Restrict an ImageAsset queryset to images ``user`` is permitted to inspect in the annotation workspace."""
    if not is_active_user(user):
        return qs.none()
    if has_global_boxes(user):
        return qs.filter(is_deleted=False)
    return qs.filter(is_deleted=False).filter(editable_image_assets_q(user))


def filter_accessible_beetles(qs, user):
    """Restrict a Beetles (ROI) queryset to ROIs on images ``user`` is permitted to inspect in annotation."""
    if not is_active_user(user):
        return qs.none()
    if has_global_boxes(user):
        return qs.filter(is_deleted=False)
    assigned_ids = ImageAssignment.objects.filter(user_id=user.pk).values("image_asset_id")
    return qs.filter(is_deleted=False, image_asset__is_deleted=False).filter(
        Q(image_asset__added_by_id=user.pk) | Q(image_asset_id__in=assigned_ids)
    )


def is_owner_or_assigned(user, image_asset) -> bool:
    """True when ``user`` is active and either uploaded ``image_asset`` or has an ImageAssignment for it."""
    if not is_active_user(user) or image_asset is None or image_asset.is_deleted:
        return False
    if image_asset.added_by_id == user.pk:
        return True
    return ImageAssignment.objects.filter(user_id=user.pk, image_asset_id=image_asset.pk).exists()


def can_access_image_in_annotate(user, image_asset) -> bool:
    if not is_active_user(user) or image_asset is None or image_asset.is_deleted:
        return False
    if has_global_boxes(user):
        return True
    return is_owner_or_assigned(user, image_asset)


def can_edit_image(user, image_asset) -> bool:
    """
    True when ``user`` may edit ``image_asset`` metadata or create ROIs on it.
    Global ANNOTATE curators can edit any live image; uploaders and assigned users can edit ONLY while unvalidated.
    """
    if not is_active_user(user) or image_asset is None or image_asset.is_deleted:
        return False
    if has_global_annotate(user):
        return True
    return is_owner_or_assigned(user, image_asset) and not image_asset.is_validated


def can_lock_image(user, image_asset) -> bool:
    """True when ``user`` may acquire, refresh, or release an ImageLock on ``image_asset``."""
    if not is_active_user(user) or image_asset is None or image_asset.is_deleted:
        return False
    if has_global_boxes(user):
        return True
    return can_edit_image(user, image_asset)


def can_edit_roi(user, roi) -> bool:
    """
    True when ``user`` may edit or delete ``roi``.
    Global ANNOTATE curators can edit any live ROI; scoped users can edit ONLY unvalidated ROIs on unvalidated
    owned/assigned images.
    """
    if not is_active_user(user) or roi is None or roi.is_deleted or roi.image_asset is None:
        return False
    if roi.image_asset.is_deleted:
        return False
    if has_global_annotate(user):
        return True
    return can_edit_image(user, roi.image_asset) and not roi.bbox_is_validated


# ---------------------------------------------------------------------------
# Scoped Per-Taxon-Branch Taxonomy Fact Access
# ---------------------------------------------------------------------------

def has_any_taxon_assignment(user, *, cached: bool = False) -> bool:
    if not is_active_user(user):
        return False
    return _scoped_presence(user, cached=cached)[1]


def can_open_taxonomy_edit(user, *, cached: bool = False) -> bool:
    return knowledge_people.can_edit_any_facts(user) or has_any_taxon_assignment(user, cached=cached)


def is_scoped_only_taxonomy_editor(user) -> bool:
    return (
        not knowledge_people.can_edit_any_facts(user)
        and not has_area(user, SPECIES)
        and has_any_taxon_assignment(user)
    )


def subject_branch_keys(subject) -> set[tuple[str, str]]:
    """
    Return the exact set of ``(rank, taxon_value)`` keys for ``subject`` and its taxonomic ancestors.

    Examples (for Ips typographus, valid_species_id="1733", genus="Ips", tribe="Ipini", subfamily="Scolytinae"):
      - "species:1733" -> {("species", "1733"), ("genus", "Ips"), ("tribe", "Ipini"), ("subfamily", "Scolytinae")}
      - "genus:Ips"    -> {("genus", "Ips"), ("tribe", "Ipini"), ("subfamily", "Scolytinae")}
      - "tribe:Ipini"  -> {("tribe", "Ipini"), ("subfamily", "Scolytinae")}
      - "subfamily:Scolytinae" -> {("subfamily", "Scolytinae")}

    Never matches siblings or descendants when checking upward, and fails closed to an empty set on unknown or
    malformed subjects.
    """
    if not isinstance(subject, str) or ":" not in subject:
        return set()
    kind, _, value = subject.partition(":")
    if kind not in _VALID_SUBJECT_RANKS or not value or "\x00" in value:
        return set()

    if kind == "species":
        taxon = (
            Taxon.objects.filter(valid_species_id=value)
            .only("valid_species_id", "subfamily", "tribe", "genus")
            .first()
        )
        if taxon is None:
            return set()
        keys = {("species", taxon.valid_species_id)}
        if taxon.genus:
            keys.add(("genus", taxon.genus))
        if taxon.tribe:
            keys.add(("tribe", taxon.tribe))
        if taxon.subfamily:
            keys.add(("subfamily", taxon.subfamily))
        return keys

    if kind == "genus":
        taxon = Taxon.objects.filter(genus=value).only("subfamily", "tribe", "genus").first()
        if taxon is None:
            return set()
        keys = {("genus", taxon.genus)}
        if taxon.tribe:
            keys.add(("tribe", taxon.tribe))
        if taxon.subfamily:
            keys.add(("subfamily", taxon.subfamily))
        return keys

    if kind == "subtribe":
        taxon = Taxon.objects.filter(subtribe=value).only("subfamily", "tribe").first()
        if taxon is None:
            return set()
        keys = set()
        if taxon.tribe:
            keys.add(("tribe", taxon.tribe))
        if taxon.subfamily:
            keys.add(("subfamily", taxon.subfamily))
        return keys

    if kind == "tribe":
        taxon = Taxon.objects.filter(tribe=value).only("subfamily", "tribe").first()
        if taxon is None:
            return set()
        keys = {("tribe", taxon.tribe)}
        if taxon.subfamily:
            keys.add(("subfamily", taxon.subfamily))
        return keys

    # kind == "subfamily"
    if not Taxon.objects.filter(subfamily=value).exists():
        return set()
    return {("subfamily", value)}


def editable_sections_for_subject(user, subject) -> set[str]:
    """Return the set of KnowledgeFact.Section keys ``user`` may edit on ``subject``."""
    if not is_active_user(user):
        return set()
    allowed = set(knowledge_people.editable_sections(user))
    all_sections = set(knowledge_people.SECTION_AREAS.keys())
    if allowed == all_sections:
        return allowed
    branch_keys = subject_branch_keys(subject)
    if not branch_keys:
        return allowed
    for rank, taxon_value, sections in TaxonAssignment.objects.filter(user_id=user.pk).values_list(
        "rank", "taxon_value", "sections"
    ):
        if (rank, taxon_value) in branch_keys:
            if not sections:
                return all_sections
            allowed |= set(sections) & all_sections
    return allowed


def can_edit_subject_section(user, subject, section) -> bool:
    if not section or section not in knowledge_people.SECTION_AREAS:
        return False
    return section in editable_sections_for_subject(user, subject)


def can_edit_subject_any(user, subject) -> bool:
    return bool(editable_sections_for_subject(user, subject))


def is_fact_validated(fact, *, check_db: bool = False) -> bool:
    """True when ``fact`` currently has an accepted KnowledgeEdit.Kind.VALIDATE record."""
    if fact is None:
        return False
    if not check_db:
        if hasattr(fact, "is_validated"):
            return bool(fact.is_validated)
        if hasattr(fact, "validated"):
            return bool(fact.validated)
    return KnowledgeEdit.objects.filter(
        fact_id=fact.pk,
        kind=KnowledgeEdit.Kind.VALIDATE,
        status=KnowledgeEdit.Status.ACCEPTED,
    ).exists()


def can_edit_fact(user, fact, *, check_db: bool = False) -> bool:
    """
    True when ``user`` may modify, add a source to, or remove ``fact``.
    Global fact editors keep full access for their sections; scoped taxon editors may edit ONLY unvalidated facts
    within their assigned taxon branch(es) and allowed sections.
    """
    if not is_active_user(user) or fact is None:
        return False
    if knowledge_people.can_edit_section(user, fact.section):
        return True
    if not can_edit_subject_section(user, fact.subject, fact.section):
        return False
    if is_fact_validated(fact, check_db=check_db):
        return False
    return True


def can_validate_fact(user, fact) -> bool:
    """Validating or unvalidating facts strictly requires global section/umbrella fact permissions."""
    if not is_active_user(user) or fact is None:
        return False
    return knowledge_people.can_edit_section(user, fact.section)


def user_assigned_taxon_branches(user) -> list[tuple[str, str, list[str]]]:
    """Return ``[(rank, taxon_value, sections), ...]`` for an active user's TaxonAssignments."""
    if not is_active_user(user):
        return []
    return [
        (rank, taxon_value, list(sections or []))
        for rank, taxon_value, sections in TaxonAssignment.objects.filter(user_id=user.pk)
        .order_by("rank", "taxon_value")
        .values_list("rank", "taxon_value", "sections")
    ]


# ---------------------------------------------------------------------------
# Superuser-Guarded Assignment Service Helpers
# ---------------------------------------------------------------------------

def _require_superuser_actor(actor):
    if not (is_active_user(actor) and actor.is_superuser):
        raise PermissionDenied("Only active superusers can manage scoped assignments.")


def _require_active_target(target_user):
    if not is_active_user(target_user):
        raise ValidationError("Target user must be an active account.")


def _parse_uuids(raw_ids) -> list[uuid.UUID]:
    parsed = []
    seen = set()
    for raw in raw_ids or ():
        try:
            uid = raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw).strip())
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValidationError(f"Invalid image asset id: {raw}") from exc
        if uid not in seen:
            seen.add(uid)
            parsed.append(uid)
    return parsed


def assign_images(actor, target_user, image_asset_ids, note: str = "") -> int:
    """
    Assign one or more live ImageAssets to ``target_user`` and record an AssignmentAuditLog entry.
    Returns the number of newly created assignments.
    """
    _require_superuser_actor(actor)
    _require_active_target(target_user)
    requested_ids = _parse_uuids(image_asset_ids)
    if not requested_ids:
        return 0
    clean_note = (note or "").replace("\x00", "").strip()[:255]
    with transaction.atomic():
        valid_ids = list(
            ImageAsset.objects.filter(id__in=requested_ids, is_deleted=False).values_list("id", flat=True)
        )
        if not valid_ids:
            return 0
        existing_ids = set(
            ImageAssignment.objects.filter(user=target_user, image_asset_id__in=valid_ids).values_list(
                "image_asset_id", flat=True
            )
        )
        new_ids = [aid for aid in valid_ids if aid not in existing_ids]
        if not new_ids:
            return 0
        ImageAssignment.objects.bulk_create(
            [
                ImageAssignment(
                    user=target_user,
                    image_asset_id=aid,
                    assigned_by=actor,
                    note=clean_note,
                )
                for aid in new_ids
            ],
            ignore_conflicts=True,
        )
        summary = f"Assigned {len(new_ids)} image{'' if len(new_ids) == 1 else 's'} to {target_user.username}"
        if clean_note:
            summary = f"{summary}: {clean_note}"
        AssignmentAuditLog.objects.create(
            actor=actor,
            target_user=target_user,
            action=AssignmentAuditLog.Action.ASSIGN_IMAGES,
            summary=summary[:500],
            count=len(new_ids),
        )
        invalidate_scoped_nav_cache(target_user)
        return len(new_ids)


def revoke_images(actor, target_user, image_asset_ids=None) -> int:
    """
    Revoke specified ImageAssignments (or all ImageAssignments when ``image_asset_ids is None``) for ``target_user``.
    Returns the number of removed assignments.
    """
    _require_superuser_actor(actor)
    if target_user is None or getattr(target_user, "pk", None) is None:
        raise ValidationError("Target user is required.")
    with transaction.atomic():
        qs = ImageAssignment.objects.filter(user=target_user)
        if image_asset_ids is not None:
            parsed_ids = _parse_uuids(image_asset_ids)
            if not parsed_ids:
                return 0
            qs = qs.filter(image_asset_id__in=parsed_ids)
        deleted_count, _ = qs.delete()
        if deleted_count:
            scope = "all assigned images" if image_asset_ids is None else f"{deleted_count} image{'' if deleted_count == 1 else 's'}"
            AssignmentAuditLog.objects.create(
                actor=actor,
                target_user=target_user,
                action=AssignmentAuditLog.Action.REVOKE_IMAGES,
                summary=f"Revoked {scope} from {target_user.username}"[:500],
                count=deleted_count,
            )
            invalidate_scoped_nav_cache(target_user)
        return deleted_count


def assign_taxon(actor, target_user, rank: str, taxon_value: str, sections=None, note: str = "") -> TaxonAssignment:
    """
    Upsert a TaxonAssignment for ``target_user`` after validating ``rank``, ``taxon_value`` against Taxon,
    and every section key against KnowledgeFact.Section.
    """
    _require_superuser_actor(actor)
    _require_active_target(target_user)
    if rank not in TaxonAssignment.Rank.values:
        raise ValidationError(f"Invalid rank: {rank}")
    clean_value = str(taxon_value or "").replace("\x00", "").strip()
    if not clean_value:
        raise ValidationError("Taxon value is required.")

    if rank == TaxonAssignment.Rank.SPECIES:
        taxon = Taxon.objects.filter(valid_species_id=clean_value).first()
        if taxon is None:
            raise ValidationError(f"Unknown species id: {clean_value}")
        canonical_value = taxon.valid_species_id
    else:
        taxon = Taxon.objects.filter(**{rank: clean_value}).first()
        if taxon is None:
            raise ValidationError(f"Unknown {rank}: {clean_value}")
        canonical_value = getattr(taxon, rank)

    if sections is None:
        clean_sections = []
    else:
        if isinstance(sections, (str, bytes)):
            raise ValidationError("Sections must be a list of section keys.")
        requested_sections = []
        for sec in sections:
            if not isinstance(sec, str) or sec not in _VALID_SECTION_SET:
                raise ValidationError(f"Invalid fact section: {sec}")
            if sec not in requested_sections:
                requested_sections.append(sec)
        clean_sections = [s for s in _VALID_SECTION_KEYS if s in requested_sections]

    clean_note = (note or "").replace("\x00", "").strip()[:255]
    with transaction.atomic():
        assignment, _ = TaxonAssignment.objects.update_or_create(
            user=target_user,
            rank=rank,
            taxon_value=canonical_value,
            defaults={
                "sections": clean_sections,
                "assigned_by": actor,
                "note": clean_note,
            },
        )
        sec_desc = ", ".join(clean_sections) if clean_sections else "all sections"
        summary = f"Assigned {rank}:{canonical_value} ({sec_desc}) to {target_user.username}"
        if clean_note:
            summary = f"{summary}: {clean_note}"
        AssignmentAuditLog.objects.create(
            actor=actor,
            target_user=target_user,
            action=AssignmentAuditLog.Action.ASSIGN_TAXON,
            summary=summary[:500],
            count=1,
        )
        invalidate_scoped_nav_cache(target_user)
        return assignment


def revoke_taxon(actor, assignment_id) -> bool:
    """Revoke a single TaxonAssignment by primary key and record an AssignmentAuditLog entry."""
    _require_superuser_actor(actor)
    with transaction.atomic():
        assignment = TaxonAssignment.objects.select_related("user").filter(pk=assignment_id).first()
        if assignment is None:
            return False
        target_user = assignment.user
        summary = f"Revoked {assignment.rank}:{assignment.taxon_value} from {target_user.username}"
        assignment.delete()
        AssignmentAuditLog.objects.create(
            actor=actor,
            target_user=target_user,
            action=AssignmentAuditLog.Action.REVOKE_TAXON,
            summary=summary[:500],
            count=1,
        )
        invalidate_scoped_nav_cache(target_user)
        return True
