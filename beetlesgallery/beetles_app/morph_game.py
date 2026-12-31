"""
Morphology game engine (docs/morph_game.md):
- Question selection for both sub-modes (``check_photo`` and ``match_beetle``)
- Zero-leakage serialization (``question(row)`` never exposes answers, species names, or beetle IDs)
- Answering, pin validation, spatial consensus updates, and KG mismatch flagging
- Scientific data export (``export_rows``, ``export_summary``)
- Taxonomy Browser & species page interactive pins (``species_pins``)
"""
import hashlib
import logging
import math
import random
import uuid
from collections import Counter, defaultdict
from functools import cache as remembered
from types import SimpleNamespace

from django.core.cache import cache
from django.db import transaction
from django.db.models import (
    BigIntegerField,
    Case,
    Count,
    ExpressionWrapper,
    F,
    FloatField,
    IntegerField,
    Q,
    TextField,
    Value,
    When,
)
from django.db.models.functions import Cast
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone

from . import fact_game, game, game_agreement, game_crops, game_difficulty, game_levels, game_taxonomy, knowledge, knowledge_people
from . import morph_game_rules as rules
from . import morph_game_scores as scores
from . import roi_reports, taxon_links
from .knowledge_edits import put_on
from .knowledge_load import RANKS
from .knowledge_models import KnowledgeFact, KnowledgeVote
from .knowledge_people import Refused
from .models import Beetles, GameAnswer, GameReport, ImageAsset, LabelReview, ModelPrediction, RoiDifficulty, Taxon
from .morph_game_models import MorphGameAnswer, MorphGamePlayer, MorphPartConsensus

logger = logging.getLogger(__name__)

Format = MorphGameAnswer.Format
Kind = MorphGameAnswer.Kind
Choice = MorphGameAnswer.Choice
Flag = MorphGameAnswer.Flag

AVAILABLE_CACHE_KEY = "morph_game:available:v3"
AVAILABLE_LOCATE_CACHE_KEY = "morph_game:available_locate:v2"
AVAILABLE_TTL = 300
ELIGIBLE_POOL_CACHE_KEY = "morph_game:eligible:v3"
ELIGIBLE_POOL_TTL = 300
FIRST_PHOTOS = 1000          # Photos that available() looks at before it asks for the whole pool
NOT_VISIBLE_CACHE_KEY = "morph_game:not_visible:v1"
NOT_VISIBLE_TTL = 60
TARGET_SPECIES_BATCH = 36    # Target species hydrated per sampling round (~80-110 ROIs)
MAX_ROIS_PER_TARGET_SP = 3
DISTRACTOR_SPECIES_BATCH = 80
MAX_ROIS_PER_DISTRACTOR_SP = 2
PIN_CHECK_SHARE = 0.40       # Share of already-settled parts served as hidden pin checks vs spotlight pins
CHECK_PHOTO_SHARE = 0.60     # Mix ratio when submode == ""
LONGEST = 3600               # Max seconds recorded on an answer
LONGEST_NOTE = 300           # Max note length on mismatch/flag
MAX_MCQ_OPTIONS = 4          # 1 recorded state + up to 3 contrasting states
COMMUNITY_PIN_RAW_LIMIT = 300
COMMUNITY_PIN_GRIDS = (40, 24, 16)

# Canonical ROI / image report reasons imported from roi_reports.py
IMAGE_REPORT_REASONS = roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY
IMAGE_REVIEW_REPORT_REASONS = (roi_reports.ROI_REPORT_REASON_WRONG_NAME,)


class Gone(Exception):
    """The question is no longer available or does not belong to this player."""


def _parse_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def clear_not_visible_cache():
    """Forget cached repeatedly-not-visible ROI exclusions without evicting the eligible ROI pool."""
    cache.delete(NOT_VISIBLE_CACHE_KEY)


def clear_pool_cache():
    """Forget cached eligible ROI pool (and availability)."""
    cache.delete_many([ELIGIBLE_POOL_CACHE_KEY, AVAILABLE_CACHE_KEY, AVAILABLE_LOCATE_CACHE_KEY])


def clear_cache():
    """Forget all cached morphology eligibility, not-visible, and availability lookups."""
    cache.delete_many([AVAILABLE_CACHE_KEY, AVAILABLE_LOCATE_CACHE_KEY, ELIGIBLE_POOL_CACHE_KEY, NOT_VISIBLE_CACHE_KEY])


@receiver((post_save, post_delete), sender=Beetles, dispatch_uid="morph_pool_beetle_changed")
@receiver((post_save, post_delete), sender=ImageAsset, dispatch_uid="morph_pool_image_changed")
@receiver((post_save, post_delete), sender=GameReport, dispatch_uid="morph_pool_report_changed")
@receiver((post_save, post_delete), sender=LabelReview, dispatch_uid="morph_pool_review_changed")
def _invalidate_pool_on_roi_change(**kwargs):
    """Keep the cached eligible ROI pool fresh whenever ROIs, image assets, reports, or label reviews change."""
    cache.delete(ELIGIBLE_POOL_CACHE_KEY)


# Beetle Detective check answers that count as correctly identified (right per rank checks or positive score)
_PLAYER_CHECK_RIGHT_Q = game.ANSWERED_RIGHT | Q(points__points__gt=0)
_ACC_SCALE = 10000


def _checked_by_players(*, min_checks, min_accuracy=None, max_accuracy_lt=None):
    """
    The ids of ROIs with at least ``min_checks`` non-skipped, non-held Beetle Detective check GameAnswers that match
    the requested accuracy bound, for ``pk__in``.
    """
    qs = (
        GameAnswer.objects.filter(
            is_check=True,
            skipped=False,
            score_hold=False,
        )
        .values("roi_id")
        .annotate(
            n_checks=Count("id"),
            n_right=Count("id", filter=_PLAYER_CHECK_RIGHT_Q),
        )
        .annotate(
            n_right_scaled=ExpressionWrapper(F("n_right") * Value(_ACC_SCALE), output_field=BigIntegerField()),
        )
        .filter(n_checks__gte=min_checks)
    )
    if min_accuracy is not None:
        thresh = int(round(float(min_accuracy) * _ACC_SCALE))
        qs = qs.annotate(
            n_need_scaled=ExpressionWrapper(F("n_checks") * Value(thresh), output_field=BigIntegerField()),
        ).filter(n_right_scaled__gte=F("n_need_scaled"))
    if max_accuracy_lt is not None:
        thresh = int(round(float(max_accuracy_lt) * _ACC_SCALE))
        qs = qs.annotate(
            n_bad_scaled=ExpressionWrapper(F("n_checks") * Value(thresh), output_field=BigIntegerField()),
        ).filter(n_right_scaled__lt=F("n_bad_scaled"))
    return qs.values("roi_id")


def _repeatedly_not_visible_ids():
    """Cached (60s TTL) set of Beetles UUIDs marked NOT_VISIBLE by >= MORPH_MAX_NOT_VISIBLE distinct players."""
    max_nv = int(game.game_setting("MORPH_MAX_NOT_VISIBLE", 2))
    if max_nv <= 0:
        return frozenset()
    cached = cache.get(NOT_VISIBLE_CACHE_KEY)
    if cached is not None:
        return frozenset(uid for uid in (_parse_uuid(s) for s in cached) if uid is not None)
    raw_ids = list(
        MorphGameAnswer.objects.filter(choice=Choice.NOT_VISIBLE)
        .exclude(beetle_id="")
        .values("beetle_id")
        .annotate(n_players=Count("player_id", distinct=True))
        .filter(n_players__gte=max_nv)
        .values_list("beetle_id", flat=True)
    )
    uids = [uid for uid in (_parse_uuid(bid) for bid in raw_ids) if uid is not None]
    cache.set(NOT_VISIBLE_CACHE_KEY, [str(u) for u in uids], NOT_VISIBLE_TTL)
    return frozenset(uids)


def _row_beetle_uuids(row):
    """Distinct Beetles UUIDs referenced by a MorphGameAnswer row (check_photo or match_beetle)."""
    shown = row.shown or {}
    raw_ids = []
    if row.format == Format.MATCH_BEETLE:
        entries = shown.get("slots") or shown.get("tiles") or []
        for entry in entries:
            if isinstance(entry, dict) and entry.get("beetle_id"):
                raw_ids.append(entry["beetle_id"])
    else:
        bid = row.beetle_id or shown.get("beetle_id")
        if bid:
            raw_ids.append(bid)
    out = []
    seen = set()
    for raw in raw_ids:
        uid = _parse_uuid(raw)
        if uid is not None and uid not in seen:
            seen.add(uid)
            out.append(uid)
    return out


def _eligible_beetles_qs(*, annotate_quality=False, exclude_not_visible=True):
    """
    High-quality, clearly identifiable specimen photos with usable bounding boxes:
    - Live ROI & validated live ImageAsset, valid bbox, non-label aspect, non-empty valid species ID
    - Excludes open GameReports, ROIs repeatedly marked not_visible (>= MORPH_MAX_NOT_VISIBLE distinct players),
      and ROIs repeatedly missed in Beetle Detective (<30% accuracy across >=4 non-skipped check answers)
    - Requires crop pixel width and height >= MORPH_MIN_CROP_PX (default 160 px) when dimensions are known
    - Requires at least one positive identifiability proof:
      (A) curator-validated bbox or accepted LabelReview,
      (B) ModelPrediction confidence >= MORPH_MIN_AI_CONFIDENCE (default 0.75), or
      (C) Beetle Detective player accuracy >= MORPH_MIN_PLAYER_ACCURACY across >= MORPH_MIN_PLAYER_CHECKS checks.
    Each of these is a list of ids (``pk__in``) that the database reads once. With an Exists() it looks again for every
    photo, and somebody who opens the game waits for that.
    """
    min_crop_px = int(game.game_setting("MORPH_MIN_CROP_PX", 160))
    min_ai_conf = float(game.game_setting("MORPH_MIN_AI_CONFIDENCE", 0.75))
    min_player_acc = float(game.game_setting("MORPH_MIN_PLAYER_ACCURACY", 0.70))
    min_player_checks = int(game.game_setting("MORPH_MIN_PLAYER_CHECKS", 2))
    bad_player_checks = int(game.game_setting("MORPH_BAD_PLAYER_MIN_CHECKS", 4))
    bad_player_acc = float(game.game_setting("MORPH_BAD_PLAYER_MAX_ACCURACY", 0.30))

    has_accepted_review = Q(pk__in=LabelReview.objects.filter(decision=LabelReview.Decision.ACCEPTED).values("roi_id"))
    proof_ai = Q(pk__in=ModelPrediction.objects.filter(confidence__gte=min_ai_conf).values("roi_id"))
    proof_players = Q(pk__in=_checked_by_players(min_checks=min_player_checks, min_accuracy=min_player_acc))
    bad_players = Q(pk__in=_checked_by_players(min_checks=bad_player_checks, max_accuracy_lt=bad_player_acc))
    reported = Q(pk__in=Beetles.objects.filter(game.reported()).values("pk"))

    qs = (
        Beetles.objects.filter(
            is_deleted=False,
            image_asset__isnull=False,
            image_asset__is_deleted=False,
            image_asset__is_validated=True,
            bbox_x__isnull=False,
            bbox_y__isnull=False,
            bbox_width__gt=0,
            bbox_height__gt=0,
        )
        .filter(~Q(aspect__icontains="label"))
        .exclude(depicts_valid_name_id__isnull=True)
        .exclude(depicts_valid_name_id="")
        .filter(~reported)
        .filter(~bad_players)
        .filter(Q(bbox_is_validated=True) | has_accepted_review | proof_ai | proof_players)
    )

    if min_crop_px > 0:
        min_px_eps = float(min_crop_px) - 1e-6
        qs = (
            qs.annotate(
                morph_crop_px_w=ExpressionWrapper(
                    F("bbox_width") * F("image_asset__image_width"),
                    output_field=FloatField(),
                ),
                morph_crop_px_h=ExpressionWrapper(
                    F("bbox_height") * F("image_asset__image_height"),
                    output_field=FloatField(),
                ),
            )
            .filter(
                Q(image_asset__image_width__isnull=True)
                | Q(image_asset__image_width__lte=0)
                | Q(morph_crop_px_w__gte=min_px_eps)
            )
            .filter(
                Q(image_asset__image_height__isnull=True)
                | Q(image_asset__image_height__lte=0)
                | Q(morph_crop_px_h__gte=min_px_eps)
            )
        )

    if exclude_not_visible:
        bad_nv_ids = _repeatedly_not_visible_ids()
        if bad_nv_ids:
            qs = qs.exclude(game.among(list(bad_nv_ids)))

    if annotate_quality:
        qs = qs.annotate(
            morph_proof_curator=Case(
                When(Q(bbox_is_validated=True) | has_accepted_review, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            ),
            morph_proof_ai=Case(
                When(proof_ai, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            ),
            morph_proof_players=Case(
                When(proof_players, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            ),
        ).annotate(
            morph_proof_count=ExpressionWrapper(
                F("morph_proof_curator") + F("morph_proof_ai") + F("morph_proof_players"),
                output_field=IntegerField(),
            ),
        )

    return qs


def _visible_trait_facts(subjects=None, regions=None):
    """
    Active, externally visible morphology character-state facts after applying live editor updates (put_on).
    """
    qs = KnowledgeFact.objects.filter(
        section=KnowledgeFact.Section.TRAITS,
        predicate="has_character_state",
        in_release=True,
        subject__startswith="species:",
    )
    if subjects is not None:
        qs = qs.filter(subject__in=list(subjects))
    if regions:
        qs = qs.filter(Q(region__in=list(regions)) | Q(region=""))
    else:
        qs = qs.filter(Q(region__in=rules.VISIBLE_REGIONS) | Q(region=""))
    raw = list(qs.order_by("-works", "fact_id"))
    if not raw:
        return []
    subjs = sorted({f.subject for f in raw})
    live = put_on(raw, subject__in=subjs)
    return [
        f for f in live
        if f.label
        and f.target
        and rules.is_visible_trait(f.region, f.group, f.aspect, f.target)
        and (not regions or (rules.canonical_part(f.region) in regions if f.region else True))
    ]


def _eligible_pool():
    """
    Cached (5 min TTL) map of ``species_id -> [(roi_uuid_str, proof_count, canonical_orient, canonical_sex), ...]``
    ordered best-proof first, built once via a lightweight flat values query and dynamically filtered
    against ``_repeatedly_not_visible_ids()``.
    """
    raw_pool = cache.get(ELIGIBLE_POOL_CACHE_KEY)
    if raw_pool is None:
        by_sp = defaultdict(list)
        rows = (
            _eligible_beetles_qs(annotate_quality=True, exclude_not_visible=False)
            .annotate(id_text=Cast("id", TextField()))
            .values_list("id_text", "depicts_valid_name_id", "morph_proof_count", "aspect", "specimen_sex")
        )
        orientation, sex = remembered(rules.canonical_orientation), remembered(rules.canonical_sex)   # many photos, few texts
        for bid, sp_id, proofs, aspect, specimen_sex in rows:
            by_sp[sp_id].append((bid, int(proofs or 0), orientation(aspect), sex(specimen_sex)))
        for entries in by_sp.values():
            entries.sort(key=lambda entry: (-entry[1], entry[0]))
        raw_pool = dict(sorted(by_sp.items()))   # the database gives them in another order each time
        cache.set(ELIGIBLE_POOL_CACHE_KEY, raw_pool, ELIGIBLE_POOL_TTL)

    bad_nv = {str(u) for u in _repeatedly_not_visible_ids()}
    if not bad_nv:
        return raw_pool
    filtered = {}
    for sp_id, entries in raw_pool.items():
        kept = [entry for entry in entries if entry[0] not in bad_nv]
        if kept:
            filtered[sp_id] = kept
    return filtered


def _eligible_roi_set():
    """Live set of eligible Beetles UUID strings (cached pool minus repeatedly-not-visible ROIs)."""
    return {entry[0] for entries in _eligible_pool().values() for entry in entries}


def _select_diverse_rois(sp_entries, limit, *, needed_parts=None, needed_sexes=None):
    """
    Select ROI pool entries ``(bid, proofs, orient, sex)`` for one species, spanning distinct
    ``(orientation, sex)`` pairs so galleries heavy in dorsal or one-sex photos still hydrate needed views.
    When ``needed_parts`` or ``needed_sexes`` is given, filter strictly to compatible entries.
    """
    entries = list(sp_entries or ())
    if not entries:
        return []
    if needed_parts:
        entries = [
            entry for entry in entries
            if any(not rules.aspect_hides_part(entry[2], bp, reg) for bp, reg in needed_parts)
        ]
        if not entries:
            return []
    if needed_sexes:
        entries = [
            entry for entry in entries
            if any(not rules.sex_conflicts(entry[3] if len(entry) > 3 else "", sx) for sx in needed_sexes)
        ]
        if not entries:
            return []
    if len(entries) <= limit:
        return entries
    picked = []
    seen_keys = set()
    remainder = []
    for entry in entries:
        key = (entry[2], entry[3] if len(entry) > 3 else "")
        if key not in seen_keys:
            seen_keys.add(key)
            picked.append(entry)
        else:
            remainder.append(entry)
    if len(picked) >= limit:
        return picked
    return picked + remainder[: limit - len(picked)]


def prepare_row_crops_later(row):
    """Queue background crop cutting for a newly created MorphGameAnswer via prepare_game_crops_task."""
    beetle_ids = [str(u) for u in _row_beetle_uuids(row)]
    if not beetle_ids:
        return
    from .tasks import prepare_game_crops_task

    def queue():
        try:
            prepare_game_crops_task.apply_async(args=[beetle_ids], retry=False)
        except Exception:
            logger.info("Morphology crops for answer %s not queued; they will be cut on request", row.pk)

    transaction.on_commit(queue)
    game_crops.precut_later()


def available(submode=""):
    """
    Fast cached check (300s TTL): True iff at least one species has BOTH an externally visible,
    non-negated morphology character-state fact and a high-quality eligible specimen photo whose
    known orientation does not hide that body part.
    When ``submode="locate"`` (Morphology Map), additionally requires ``rules.is_pinnable_part()``.

    The page of the game asks this before it opens. So it looks at some photos first, and nearly always one of those
    will do: only when none does, it asks for the whole pool, which takes longer.
    """
    sub = rules.canonical_submode(submode)
    cache_key = AVAILABLE_LOCATE_CACHE_KEY if sub == "locate" else AVAILABLE_CACHE_KEY
    cached = cache.get(cache_key)
    if cached is not None:
        return bool(cached)
    found = _has_a_question(_first_photos(), sub) or _has_a_question(_eligible_pool(), sub)
    cache.set(cache_key, found, AVAILABLE_TTL)
    return found


def _first_photos():
    """The first photos that the database comes across, in the form of ``_eligible_pool()``."""
    by_sp = defaultdict(list)
    rows = _eligible_beetles_qs().values_list("depicts_valid_name_id", "aspect", "specimen_sex")[:FIRST_PHOTOS]
    for sp_id, aspect, specimen_sex in rows:
        by_sp[sp_id].append(("", 0, rules.canonical_orientation(aspect), rules.canonical_sex(specimen_sex)))
    return by_sp


def _has_a_question(pool, sub):
    """Whether there is something to ask about one of these photos (see ``available()``)."""
    subjects = [f"species:{sid}" for sid in pool]
    for start in range(0, len(subjects), 500):
        batch = subjects[start:start + 500]
        rows = (
            KnowledgeFact.objects.filter(
                section=KnowledgeFact.Section.TRAITS,
                predicate="has_character_state",
                in_release=True,
                subject__in=batch,
            )
            .filter(Q(region__in=rules.VISIBLE_REGIONS) | Q(region=""))
            .values_list("subject", "region", "group", "aspect", "target", "label", "sex")[:500]
        )
        for subj, reg, grp, asp, tgt, lbl, sx in rows:
            if not lbl or not tgt:
                continue
            if rules.is_negated_state(lbl, aspect=asp):
                continue
            if not rules.is_visible_trait(reg, grp, asp, tgt):
                continue
            sp_id = subj.partition(":")[2]
            bp = _fact_body_part_fields(grp, tgt, reg)
            br = rules.canonical_part(reg)
            if sub == "locate" and not rules.is_pinnable_part(bp, br, asp):
                continue
            if any(
                not rules.aspect_hides_part(entry[2], bp, br)
                and not rules.sex_conflicts(entry[3] if len(entry) > 3 else "", sx)
                for entry in pool.get(sp_id, ())
            ):
                return True
    return False


def _group_species_ids(group):
    """Set of valid_species_id strings matching ``rank:value`` (or None when no focus group is set)."""
    if not group:
        return None
    rank, _, name = group.partition(":")
    if not name:
        return None
    if rank == "species":
        return {name}
    if rank not in RANKS:
        return None
    return set(Taxon.objects.filter(**{f"{rank}__iexact": name}).values_list("valid_species_id", flat=True))


def _question_key(*parts):
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode()).hexdigest()


def _crop_url(row_id, slot, size, crop_v="", photo=0):
    url = reverse("morph_game_crop", args=[row_id, slot, size])
    params = []
    if photo:
        params.append(f"photo={int(photo)}")
    if crop_v:
        params.append(f"v={crop_v}")
    return f"{url}?{'&'.join(params)}" if params else url


def _extra_photos_by_slot(row, slot_to_beetle_id, *, info=None):
    """
    Map string slot index (e.g. ``"0"``, ``"1"``) to zero-leakage other single-beetle photos of
    each slot's specimen, strictly gated on ``game_levels.SPECIMEN_PHOTOS``.
    Never exposes ROI UUIDs, species names, or extra photo aspects before answering.
    """
    if row is None or not slot_to_beetle_id:
        return {}
    if not game.has_specimen_photos(None if info is not None else row.player, info=info):
        return {}
    parsed = {}
    for slot, raw_bid in slot_to_beetle_id.items():
        bid = _parse_uuid(raw_bid)
        if bid is not None:
            parsed[int(slot)] = bid
    if not parsed:
        return {}
    rois_map = Beetles.objects.select_related("image_asset").filter(
        pk__in=list(parsed.values()), is_deleted=False,
    ).in_bulk()
    by_roi = game.specimen_photos_bulk(list(rois_map.values()))
    out = {}
    for slot, bid in parsed.items():
        roi = rois_map.get(bid)
        others = by_roi.get(roi.id, []) if roi is not None else []
        if not others:
            continue
        out[str(slot)] = [
            {
                "photo": idx,
                "small": _crop_url(row.pk, slot, "small", game_crops.crop_key(other), photo=idx),
                "large": _crop_url(row.pk, slot, "large", game_crops.crop_key(other), photo=idx),
                "ar": game_crops.aspect(other),
            }
            for idx, other in enumerate(others, start=1)
        ]
    return out


def _fact_body_part_fields(group, target, region):
    """Canonical lowercase body part name derived from raw KnowledgeFact fields ('' when blank)."""
    part = rules.canonical_part(group)
    if part:
        return part
    if target and "." in target:
        return rules.canonical_part(target.split(".", 1)[0].replace("_", " "))
    return rules.canonical_part(region)


def _fact_body_part(fact):
    """Canonical lowercase body part name for a morphology KnowledgeFact."""
    return _fact_body_part_fields(fact.group, fact.target, fact.region)


def _fact_kind(fact):
    """Determine Kind (SETTLED / SURE / REAL) for a live morphology fact."""
    if getattr(fact, "by_people", False) or getattr(fact, "corrected_at", None):
        return Kind.SETTLED
    if fact.level == "high" and not fact.disputed and not fact.against:
        return Kind.SURE
    return Kind.REAL


def _crop_pixel_area(beetle):
    """Crop pixel area (crop_w * crop_h), or 0.0 when image dimensions are missing."""
    asset = getattr(beetle, "image_asset", None)
    if asset is None or not asset.image_width or not asset.image_height:
        return 0.0
    bw = float(beetle.bbox_width or 0.0)
    bh = float(beetle.bbox_height or 0.0)
    if bw <= 0.0 or bh <= 0.0:
        return 0.0
    return (bw * float(asset.image_width)) * (bh * float(asset.image_height))


def morph_part_difficulty(body_part, body_region=""):
    """
    Map an anatomical landmark's pin tolerance radius to a 0..1 difficulty scale:
      - RADIUS_LARGE (pronotum, elytra, body, thorax, abdomen): 0.15 (beginner-friendly)
      - RADIUS_MEDIUM (head, frons, declivity, legs): 0.45 (intermediate)
      - RADIUS_FINE (scutellum, antennal club, striae, teeth, epistoma): 0.80 (fine expert anatomy)
    """
    r = rules.pin_radius(body_part, body_region)
    if r >= rules.RADIUS_LARGE - 1e-6:
        return 0.15
    if r >= rules.RADIUS_MEDIUM - 1e-6:
        return 0.45
    return 0.80


def morph_picker_difficulty_profile(player, info=None):
    """
    Unified progression and difficulty profile for Morphology Picker and Morphology Map:
    returns ``{"level", "proven", "prefer_same_genus", "target_difficulty", "check_ratio", "checks", "accuracy"}``.

    - Beginners / new Picker players see contrasting traits from distinct genera/tribes and easier
      RoiDifficulty specimens, with a higher check share while calibrating.
    - Experienced (L5+) or proven Morphology players see closer taxonomic look-alike distractors
      (same genus / same tribe), finer anatomical parts, and harder RoiDifficulty specimens,
      while stepping down to GAME_CHECK_RATIO_EXPERT (~10%) checks so ~90% of play is real open work.
    """
    if info is None:
        info = game_levels.for_player(player)
    level = int(info.get("level", 1))
    mp = (
        MorphGamePlayer.objects.filter(pk=player.pk)
        .only("checks", "checks_right", "proven")
        .first()
    )
    checks_done = int(mp.checks) if mp else 0
    accuracy = (mp.checks_right / mp.checks) if (mp and mp.checks) else None
    is_proven = bool(mp and mp.proven)
    is_reliable = scores.reliable(player)
    target_diff = game_difficulty.ecosystem_target_difficulty(
        player,
        mode="morph_pair",
        level=level,
        is_proven=is_proven,
        checks_done=checks_done,
        accuracy=accuracy,
    )
    check_ratio = game_difficulty.dynamic_check_ratio(
        checks_done,
        accuracy,
        is_proven=is_proven,
        is_reliable=is_reliable,
    )
    prefer_same_genus = bool(
        (is_proven and is_reliable)
        or (level >= 5 and is_reliable and (accuracy is None or accuracy >= 0.65))
        or (target_diff >= 0.55 and is_reliable)
    )
    return {
        "level": level,
        "proven": is_proven,
        "prefer_same_genus": prefer_same_genus,
        "target_difficulty": round(target_diff, 4),
        "check_ratio": round(check_ratio, 4),
        "checks": checks_done,
        "accuracy": accuracy,
    }


def _lookup_roi_diff(dmap, roi_id, default=0.5):
    """Look up a specimen's difficulty score in ``dmap`` accepting either UUID or string keys."""
    if not dmap:
        return default
    val = dmap.get(roi_id)
    if val is None:
        val = dmap.get(str(roi_id))
    return float(val) if val is not None else default


def _photo_quality_key(
    beetle,
    region,
    body_part,
    *,
    fact_sex="",
    difficulty_map=None,
    diff_step=None,
    target_difficulty=None,
    diff_map=None,
):
    """
    Quality-first sort key (higher is better):
    1. Explicit specimen_sex match with fact.sex over blank/unsexed fallback (conflicts already excluded),
    2. Higher number of positive quality proofs (curator + high AI confidence + high player accuracy),
    3. Better camera angle match (aspect_score),
    4. Optional RoiDifficulty alignment (``target_difficulty`` or Morphology Picker ``diff_step``),
    5. Higher crop pixel resolution (crop_w * crop_h),
    6. Single-beetle photo (image_has_multiple_individuals=False preferred over None/True),
    7. Random tie-breaker across equal-quality candidates.
    """
    s_score = rules.sex_match_score(beetle.specimen_sex, fact_sex)
    proofs = getattr(beetle, "morph_proof_count", None)
    if proofs is None:
        proofs = 1 if beetle.bbox_is_validated else 0
    a_score = rules.aspect_score(beetle.aspect, region, body_part)
    dmap = diff_map if diff_map is not None else difficulty_map
    diff_align = 0.0
    if dmap is not None:
        if target_difficulty is not None:
            roi_diff = _lookup_roi_diff(dmap, beetle.id, game.UNKNOWN_DIFFICULTY)
            diff_align = round(-abs(float(roi_diff) - float(target_difficulty)), 4)
        elif diff_step is not None:
            roi_diff = _lookup_roi_diff(dmap, beetle.id, 0.5)
            if diff_step <= 1:
                diff_align = -roi_diff
            elif diff_step == 2:
                diff_align = -abs(roi_diff - 0.5)
            else:
                diff_align = roi_diff
    crop_area = _crop_pixel_area(beetle)
    multi = beetle.image_asset.image_has_multiple_individuals if beetle.image_asset else None
    single = 2 if multi is False else (1 if multi is None else 0)
    return (int(s_score), int(proofs), int(a_score), float(diff_align), float(crop_area), single, random.random())


def _choose_photo(
    photos,
    region,
    body_part,
    not_visible_ids,
    *,
    fact_sex="",
    difficulty_map=None,
    diff_step=None,
    target_difficulty=None,
    diff_map=None,
):
    """
    Choose the highest-quality angle-compatible and sex-compatible photo for ``(region, body_part, fact_sex)``
    among eligible photos. Never selects opposite-sex specimens when ``fact_sex`` is male or female.
    """
    usable = [
        b for b in photos
        if str(b.id) not in not_visible_ids
        and not rules.aspect_hides_part(b.aspect, body_part, region)
        and not rules.sex_conflicts(b.specimen_sex, fact_sex)
    ]
    if not usable:
        return None
    return max(
        usable,
        key=lambda b: _photo_quality_key(
            b,
            region,
            body_part,
            fact_sex=fact_sex,
            difficulty_map=difficulty_map,
            diff_step=diff_step,
            target_difficulty=target_difficulty,
            diff_map=diff_map,
        ),
    )


def _distractor_state_label(positive_label, other_facts, relation, aspect=""):
    """Pick the clearest recorded state label for a Morphology Picker distractor result tile."""
    pos = rules.canonical_part(positive_label)
    if relation == "explicit_negation":
        for of in other_facts:
            if rules.parse_negated_state(of.label, aspect=aspect) == pos:
                return of.label.strip()
    for of in other_facts:
        if not rules.is_negated_state(of.label, aspect=aspect):
            return of.label.strip()
    return other_facts[0].label.strip() if other_facts else ""


def _sex_scoped_facts(other_facts, fact_sex):
    """
    Filter another species' character-state facts for sex compatibility with ``fact_sex``:
    when ``fact_sex`` specifies male or female, exclude opposite-sex facts and prefer explicit
    same-sex facts when available (falling back to unsexed facts).
    """
    f_sex = rules.canonical_sex(fact_sex)
    if not f_sex:
        return list(other_facts or ())
    compatible = [of for of in (other_facts or ()) if not rules.sex_conflicts(of.sex, f_sex)]
    exact = [of for of in compatible if rules.canonical_sex(of.sex) == f_sex]
    return exact if exact else compatible


def _order_picker_distractors(pool, *, diff_step=1, prefer_same_genus=False, level=1, target_difficulty=None):
    """
    Order distractor tuples ``(photo, sp_id, sci_name, display_state, rel_rank, roi_diff)``
    by Morphology Picker difficulty step and player progression profile:
    - Hard / proven (``prefer_same_genus`` or Step 3 / 9 tiles): prefer same-genus/same-tribe look-alikes
      and specimens matching higher difficulty.
    - Step 2 (6 tiles): mix close (same tribe/genus) and far relatives with moderate ``roi_diff`` (~0.5).
    - Step 1 (4 tiles): prefer contrasting genera/tribes (``rel_rank == 0``) and easier specimens
      (or same-tribe first at level >= 4).
    """
    if not pool:
        return []
    if prefer_same_genus or diff_step >= 3:
        if target_difficulty is not None:
            return sorted(pool, key=lambda e: (-e[4], abs(e[5] - float(target_difficulty)), random.random()))
        return sorted(pool, key=lambda e: (-e[4], -e[5], random.random()))
    if diff_step == 2:
        anchor = float(target_difficulty) if target_difficulty is not None else 0.5
        close = sorted((e for e in pool if e[4] > 0), key=lambda e: (abs(e[5] - anchor), random.random()))
        far = sorted((e for e in pool if e[4] == 0), key=lambda e: (abs(e[5] - anchor), random.random()))
        mixed = []
        i = 0
        while i < len(close) or i < len(far):
            if i < len(close):
                mixed.append(close[i])
            if i < len(far):
                mixed.append(far[i])
            i += 1
        return mixed
    if level >= 4:
        # Intermediate L4+: same tribe, then far, then same genus
        tier_order = {1: 0, 0: 1, 2: 2}
        if target_difficulty is not None:
            return sorted(pool, key=lambda e: (tier_order.get(e[4], 1), abs(e[5] - float(target_difficulty)), random.random()))
        return sorted(pool, key=lambda e: (tier_order.get(e[4], 1), e[5], random.random()))
    if target_difficulty is not None:
        return sorted(pool, key=lambda e: (e[4], abs(e[5] - float(target_difficulty)), random.random()))
    return sorted(pool, key=lambda e: (e[4], e[5], random.random()))


def _roi_difficulty_map(roi_ids):
    """Fetch ``{roi_uuid_str: float_difficulty}`` from ``RoiDifficulty`` for a bounded batch of ROIs."""
    if not roi_ids:
        return {}
    out = {}
    for roi_id, m_diff, g_diff in RoiDifficulty.objects.filter(roi_id__in=list(roi_ids)).values_list(
        "roi_id", "model_difficulty", "game_difficulty"
    ):
        val = m_diff if m_diff is not None else g_diff
        if val is not None:
            out[str(roi_id)] = float(val)
    return out


def _pin_review_share():
    """Share of Morphology Map (check_photo) rounds served as peer-review point-selection (0..1)."""
    try:
        val = float(game.game_setting("GAME_MORPH_PIN_REVIEW_SHARE", rules.PIN_REVIEW_SHARE))
    except (TypeError, ValueError):
        val = rules.PIN_REVIEW_SHARE
    return max(0.0, min(1.0, val))


def _existing_pins_for_review(beetle_id, body_part, exclude_player, limit=24):
    """
    Other players' real spatial pins for ``(beetle_id, body_part)`` to present in a ``pin_review`` round.
    Excludes ``exclude_player`` so a player never reviews their own pin, excludes synthetic random picks
    from earlier ``pin_review`` bootstrap rounds, and keeps the latest valid pin per distinct player
    (preferring direct ``"pin"`` placements first).
    """
    bid = str(beetle_id or "").strip()
    part = rules.canonical_part(body_part)
    if not bid or not part:
        return []
    qs = (
        MorphGameAnswer.objects.filter(
            format=Format.CHECK_PHOTO,
            beetle_id=bid,
            body_part=part,
            choice__in=rules.PINNED_CHOICES,
            pin_x__isnull=False,
            pin_y__isnull=False,
        )
        .exclude(player=exclude_player)
        .order_by("-answered_at", "-pk")
        .values_list("pk", "player_id", "pin_x", "pin_y", "shown")[: max(limit * 4, 48)]
    )
    direct = []
    endorsed = []
    seen_players = set()
    for pk, pid, raw_x, raw_y, row_shown in qs:
        if pid in seen_players:
            continue
        try:
            px = float(raw_x)
            py = float(raw_y)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(px) and math.isfinite(py) and rules.in_roi_bounds(px, py)):
            continue
        shown_dict = row_shown if isinstance(row_shown, dict) else {}
        if shown_dict.get("mode") == "pin_review":
            if shown_dict.get("chosen_source") not in ("player", "consensus"):
                continue
            seen_players.add(pid)
            endorsed.append({"x": px, "y": py, "answer_id": pk})
        else:
            seen_players.add(pid)
            direct.append({"x": px, "y": py, "answer_id": pk})
        if len(direct) >= limit:
            break
    return (direct + endorsed)[:limit]


def _make_check_photo(
    player,
    facts,
    photos_by_sp,
    taxa_by_sp,
    cons_by_key,
    answered_keys,
    skipped_keys,
    allow_skipped=False,
    *,
    difficulty_profile=None,
    diff_map=None,
    rng=None,
):
    """
    Build and persist one ``check_photo`` (Morphology Map) MorphGameAnswer row, or return None if none fits.
    Uses ``dynamic_check_ratio`` to choose between settled pin-checks and open unsettled photo targets,
    and scales anatomical landmark granularity (RADIUS_LARGE/MEDIUM -> RADIUS_FINE) and specimen
    ``RoiDifficulty`` with player skill and level.
    """
    profile = difficulty_profile if difficulty_profile is not None else morph_picker_difficulty_profile(player)
    level = int(profile.get("level", 1))
    is_proven = bool(profile.get("proven", False))
    target_diff = float(profile.get("target_difficulty", 0.15))
    check_ratio = float(profile.get("check_ratio", 0.6))

    if diff_map is None:
        all_ids = [b.id for items in photos_by_sp.values() for b in items]
        diff_map = game_difficulty.roi_difficulties(all_ids)
    # Precompute all known states per (subject, character) so we NEVER put a species' own state as a decoy
    states_by_sp_char = defaultdict(set)
    other_states_by_char = defaultdict(Counter)
    for f in facts:
        canon = rules.canonical_part(f.label)
        if canon:
            states_by_sp_char[(f.subject, f.target)].add(canon)
            other_states_by_char[f.target][f.label.strip()] += 1

    # Never serve a negated morphology state ("not X", "non-X", "absent", etc.) as a positive target
    candidates = [f for f in facts if not rules.is_negated_state(f.label, aspect=f.aspect)]
    random.shuffle(candidates)

    settled_entries = []
    open_entries = []
    for fact in candidates:
        sp_id = fact.subject.partition(":")[2]
        photos = photos_by_sp.get(sp_id)
        taxon = taxa_by_sp.get(sp_id)
        if not photos or taxon is None:
            continue
        body_part = _fact_body_part(fact)
        body_region = rules.canonical_part(fact.region)
        if not rules.is_pinnable_part(body_part, body_region, fact.aspect):
            continue
        nv_ids = {
            bid for (bid, bp), c in cons_by_key.items()
            if bp == body_part and c.settled and c.not_visible
        }
        # Never show a photo whose known orientation hides the asked body part/region or whose sex conflicts
        usable = [
            b for b in photos
            if str(b.id) not in nv_ids
            and not rules.aspect_hides_part(b.aspect, body_part, body_region)
            and not rules.sex_conflicts(b.specimen_sex, fact.sex)
        ]
        if not usable:
            continue

        chosen_photo = None
        chosen_key = None
        # Order photos by sex match, quality proofs, camera angle match, RoiDifficulty fit, crop resolution, single-beetle
        ordered_photos = sorted(
            usable,
            key=lambda b: _photo_quality_key(
                b, body_region, body_part, fact_sex=fact.sex, target_difficulty=target_diff, diff_map=diff_map,
            ),
            reverse=True,
        )
        for photo in ordered_photos:
            q_key = _question_key(Format.CHECK_PHOTO, fact.subject, fact.fact_id, photo.id, body_part)
            if q_key in answered_keys:
                continue
            if not allow_skipped and q_key in skipped_keys:
                continue
            chosen_photo = photo
            chosen_key = q_key
            break
        if chosen_photo is None:
            continue

        cons = cons_by_key.get((str(chosen_photo.id), body_part))
        has_settled_pin = bool(
            cons is not None and cons.settled and not cons.not_visible and cons.x is not None and cons.y is not None
        )
        radius = rules.pin_radius(body_part, body_region)
        part_diff = morph_part_difficulty(body_part, body_region)
        roi_diff = diff_map.get(chosen_photo.id, game.UNKNOWN_DIFFICULTY)
        item_diff = 0.60 * part_diff + 0.40 * float(roi_diff)
        weight = game_difficulty.difficulty_weight(item_diff, target_diff, sigma=0.25, floor=0.02)
        if radius <= rules.RADIUS_FINE + 1e-6:
            if level <= 2 and not is_proven:
                weight *= 0.20
            elif is_proven or level >= 4:
                weight *= 1.8

        entry = (fact, sp_id, taxon, chosen_photo, chosen_key, body_part, body_region, cons, has_settled_pin, radius, weight)
        if has_settled_pin:
            settled_entries.append(entry)
        else:
            open_entries.append(entry)

    if not settled_entries and not open_entries:
        return None

    want_check = random.random() < check_ratio
    if want_check and settled_entries:
        primary_pool = settled_entries
        fell_back_to_settled = False
    elif not want_check and open_entries:
        primary_pool = open_entries
        fell_back_to_settled = False
    elif settled_entries:
        primary_pool = settled_entries
        fell_back_to_settled = not want_check
    else:
        primary_pool = open_entries
        fell_back_to_settled = False

    picked = random.choices(primary_pool, weights=[e[10] for e in primary_pool], k=1)[0]
    fact, sp_id, taxon, chosen_photo, chosen_key, body_part, body_region, cons, has_settled_pin, radius, _w = picked

    # Contrasting states for the same character across other species (excluding ALL states of this species
    # and excluding ambiguous negations "not Y" of unrelated states Y != X)
    own_states = states_by_sp_char[(fact.subject, fact.target)]
    extra_labels = (
        KnowledgeFact.objects.filter(
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            in_release=True,
            target=fact.target,
        )
        .exclude(subject=fact.subject)
        .values_list("label", flat=True)[:200]
    )
    decoy_pool = []
    seen_canon = set(own_states)
    seen_canon.add(rules.canonical_part(fact.label))
    for lbl in (*other_states_by_char[fact.target].keys(), *extra_labels):
        clean = (lbl or "").strip()
        canon = rules.canonical_part(clean)
        if not clean or canon in seen_canon:
            continue
        if not rules.is_valid_mcq_decoy(fact.label, clean, aspect=fact.aspect):
            continue
        seen_canon.add(canon)
        decoy_pool.append(clean)

    rand = rng if rng is not None else random
    has_mcq = len(decoy_pool) >= 2
    pin_check_threshold = PIN_CHECK_SHARE if fell_back_to_settled else max(PIN_CHECK_SHARE, 0.70)
    review_pins = []
    has_real_pins = False
    if has_settled_pin and has_mcq and rand.random() >= pin_check_threshold:
        # Spotlight pin already known AND clean MCQ contrasting choices exist
        pin_check = False
        needs_pin = False
        spotlight_pin = {"x": cons.x, "y": cons.y}
        rand.shuffle(decoy_pool)
        decoys = decoy_pool[: MAX_MCQ_OPTIONS - 1]
        options = [fact.label.strip(), *decoys]
        rand.shuffle(options)
        candidate_index = options.index(fact.label.strip())
        mode = "mcq"
    elif rand.random() < _pin_review_share():
        # Peer-review sub-mode inside Morphology Map: pick the point closest to the body part
        pin_check = has_settled_pin
        needs_pin = False
        spotlight_pin = None
        options = []
        candidate_index = None
        mode = "pin_review"
        existing_pins = _existing_pins_for_review(chosen_photo.id, body_part, player)
        cons_xy = {"x": cons.x, "y": cons.y} if has_settled_pin else None
        review_pins = rules.build_review_pins(
            existing_pins,
            consensus_pin=cons_xy,
            count=rules.PIN_REVIEW_MAX_PINS,
            rng=rand,
        )
        has_real_pins = any(p["source"] in ("player", "consensus") for p in review_pins)
    else:
        # Clean single-step anatomy pinning (hidden check when settled, open pin otherwise; never binary verify)
        pin_check = has_settled_pin
        needs_pin = True
        spotlight_pin = None
        options = []
        candidate_index = None
        mode = "pin"

    kind = _fact_kind(fact)
    body_part_display = (fact.group or body_part).strip()
    character_label = (fact.aspect or body_part_display).strip()

    shown = {
        "format": Format.CHECK_PHOTO,
        "mode": mode,
        "species_id": sp_id,
        "species_name": taxon.scientific_name or sp_id,
        "beetle_id": str(chosen_photo.id),
        "crop_v": game_crops.crop_key(chosen_photo),
        "aspect": chosen_photo.aspect or "",
        "photo_ar": game_crops.aspect(chosen_photo),
        "body_part": body_part,
        "body_part_display": body_part_display,
        "body_region": body_region,
        "character": fact.target,
        "character_label": character_label,
        "sex": fact.sex or "",
        "recorded_state": fact.label.strip(),
        "statement": fact.statement or f"{body_part_display} {character_label}: {fact.label}".strip(),
        "options": options,
        "candidate_index": candidate_index,
        "needs_pin": needs_pin,
        "spotlight_pin": spotlight_pin,
        "radius": radius,
    }
    if mode == "pin_review":
        shown["review_pins"] = review_pins
        shown["has_real_pins"] = has_real_pins
        shown["max_picks"] = rules.pin_review_max_picks(len(review_pins))
    return MorphGameAnswer.objects.create(
        player=player,
        question=chosen_key,
        format=Format.CHECK_PHOTO,
        kind=kind,
        fact_id=fact.fact_id,
        subject=fact.subject,
        character=fact.target,
        body_part=body_part,
        body_region=body_region,
        beetle_id=str(chosen_photo.id),
        shown=shown,
        pin_check=pin_check,
    )


def _make_match_beetle(
    player,
    facts,
    all_char_facts,
    photos_by_sp,
    taxa_by_sp,
    cons_by_key,
    answered_keys,
    skipped_keys,
    player_level=1,
    picker_step=1,
    difficulty_map=None,
    allow_skipped=False,
    *,
    difficulty_profile=None,
    diff_map=None,
):
    """
    Build and persist one ``match_beetle`` (Morphology Picker) MorphGameAnswer row:
    - Adaptive grid size ``4 -> 6 -> 9`` (strictly capped at 9, falling back smoothly to 6 or 4 when fewer
      eligible distinct species exist for a character).
    - Multi-select targets: 1 up to ``grid_size // 2`` distinct matching species (1-2 in 4, 1-3 in 6, 1-4 in 9)
      paired with confirmed-false distractors (explicit ``"not X"`` negations ranked first, then contrasting
      positive states), scaled in taxonomic closeness and ``RoiDifficulty`` by ``picker_step`` and player progression.
    - Enforces both orientation visibility and male/female sex compatibility across EVERY tile in the grid.
    """
    if difficulty_profile is None:
        profile = morph_picker_difficulty_profile(player)
        if player_level and int(player_level) != profile["level"]:
            level = int(player_level)
            is_proven = profile["proven"]
            prefer_same_genus = bool(is_proven or level >= 5)
            target_diff = game_difficulty.ecosystem_target_difficulty(
                player, mode="morph_pair", level=level, is_proven=is_proven,
                checks_done=profile["checks"], accuracy=profile["accuracy"],
            )
            check_ratio = profile["check_ratio"]
        else:
            level = int(profile["level"])
            prefer_same_genus = bool(profile["prefer_same_genus"])
            target_diff = float(profile["target_difficulty"])
            check_ratio = float(profile["check_ratio"])
    else:
        level = int(difficulty_profile.get("level", player_level or 1))
        prefer_same_genus = bool(difficulty_profile.get("prefer_same_genus", level >= 5))
        target_diff = float(difficulty_profile.get("target_difficulty", 0.3))
        check_ratio = float(difficulty_profile.get("check_ratio", 0.6))

    if diff_map is None:
        all_ids = [b.id for items in photos_by_sp.values() for b in items]
        diff_map = game_difficulty.roi_difficulties(all_ids)

    # Map character -> {species_id: [facts]} across all photo-bearing species
    by_char_sp = defaultdict(lambda: defaultdict(list))
    for f in all_char_facts:
        sp_id = f.subject.partition(":")[2]
        if sp_id in photos_by_sp and sp_id in taxa_by_sp:
            by_char_sp[f.target][sp_id].append(f)

    # Never serve a negated morphology state as the positive target
    positive_facts = [f for f in facts if not rules.is_negated_state(f.label, aspect=f.aspect)]
    if not positive_facts:
        return None
    step = max(1, min(rules.PICKER_MAX_STEP, int(picker_step or 1)))
    desired_size = rules.picker_grid_size(step)
    candidate_sizes = [sz for sz in reversed(rules.PICKER_GRID_SIZES) if sz <= desired_size]
    merged_diff = dict(diff_map or {})
    if difficulty_map:
        for k, v in difficulty_map.items():
            merged_diff.setdefault(k, v)

    # Split into known checks (SETTLED / SURE) vs open facts (REAL), honoring dynamic check ratio
    check_facts = [f for f in positive_facts if _fact_kind(f) in (Kind.SETTLED, Kind.SURE)]
    open_facts = [f for f in positive_facts if _fact_kind(f) == Kind.REAL]

    def _fact_difficulty(fact, dmap):
        bp = _fact_body_part(fact)
        br = rules.canonical_part(fact.region)
        part_d = morph_part_difficulty(bp, br)
        sp_id = fact.subject.partition(":")[2]
        sp_photos = photos_by_sp.get(sp_id) or ()
        if sp_photos and dmap:
            best_roi_d = min(
                (_lookup_roi_diff(dmap, p.id, game.UNKNOWN_DIFFICULTY) for p in sp_photos),
                key=lambda d: abs(d - target_diff),
            )
        else:
            best_roi_d = game.UNKNOWN_DIFFICULTY
        return 0.55 * part_d + 0.45 * best_roi_d

    ordered_checks = game_difficulty.order_by_difficulty(
        check_facts, target_diff, difficulty_fn=_fact_difficulty, diff_map=merged_diff, sigma=0.25,
    )
    ordered_opens = game_difficulty.order_by_difficulty(
        open_facts, target_diff, difficulty_fn=_fact_difficulty, diff_map=merged_diff, sigma=0.25,
    )
    want_check = random.random() < check_ratio
    candidates = (ordered_checks + ordered_opens) if want_check else (ordered_opens + ordered_checks)

    for fact in candidates:
        sp_id = fact.subject.partition(":")[2]
        target_photos = photos_by_sp.get(sp_id)
        target_taxon = taxa_by_sp.get(sp_id)
        if not target_photos or target_taxon is None:
            continue
        body_part = _fact_body_part(fact)
        body_region = rules.canonical_part(fact.region)
        if not rules.is_pinnable_part(body_part, body_region, fact.aspect):
            continue
        nv_ids = {
            bid for (bid, bp), c in cons_by_key.items()
            if bp == body_part and c.settled and c.not_visible
        }
        target_photo = _choose_photo(
            target_photos,
            body_region,
            body_part,
            nv_ids,
            fact_sex=fact.sex,
            difficulty_map=merged_diff,
            diff_step=step,
            target_difficulty=target_diff,
            diff_map=merged_diff,
        )
        if target_photo is None:
            continue

        q_key = _question_key(Format.MATCH_BEETLE, fact.subject, fact.fact_id, target_photo.id)
        if q_key in answered_keys:
            continue
        if not allow_skipped and q_key in skipped_keys:
            continue

        # Collect additional unambiguous matching species AND confirmed-false distractors
        # respecting both orientation visibility and male/female sex compatibility on every tile.
        target_canon = rules.canonical_part(fact.label)
        extra_match_pool = []
        explicit_pool = []
        contrast_pool = []
        for other_sp, other_facts in by_char_sp.get(fact.target, {}).items():
            if other_sp == sp_id:
                continue
            scoped_facts = _sex_scoped_facts(other_facts, fact.sex)
            if not scoped_facts:
                continue
            other_photo = _choose_photo(
                photos_by_sp[other_sp],
                body_region,
                body_part,
                nv_ids,
                fact_sex=fact.sex,
                difficulty_map=merged_diff,
                diff_step=step,
                target_difficulty=target_diff,
                diff_map=merged_diff,
            )
            if other_photo is None or other_photo.id == target_photo.id:
                continue
            other_taxon = taxa_by_sp[other_sp]

            scoped_canons = {rules.canonical_part(of.label) for of in scoped_facts if rules.canonical_part(of.label)}
            if scoped_canons and scoped_canons == {target_canon}:
                extra_match_pool.append(
                    (other_photo, other_sp, other_taxon.scientific_name or other_sp, fact.label.strip())
                )
                continue

            relation = rules.contradicts_positive_state(
                fact.label,
                [of.label for of in scoped_facts],
                aspect=fact.aspect,
            )
            if relation is None:
                continue
            same_genus = bool(target_taxon.genus and other_taxon.genus and target_taxon.genus == other_taxon.genus)
            same_tribe = bool(target_taxon.tribe and other_taxon.tribe and target_taxon.tribe == other_taxon.tribe)
            rel_rank = 2 if same_genus else (1 if same_tribe else 0)
            roi_diff = _lookup_roi_diff(merged_diff, other_photo.id, 0.5)
            display_state = _distractor_state_label(fact.label, scoped_facts, relation, aspect=fact.aspect)
            entry = (other_photo, other_sp, other_taxon.scientific_name or other_sp, display_state, rel_rank, roi_diff)
            if relation == "explicit_negation":
                explicit_pool.append(entry)
            else:
                contrast_pool.append(entry)

        ordered_decoys = (
            _order_picker_distractors(
                explicit_pool,
                diff_step=step,
                prefer_same_genus=prefer_same_genus,
                level=level,
                target_difficulty=target_diff,
            )
            + _order_picker_distractors(
                contrast_pool,
                diff_step=step,
                prefer_same_genus=prefer_same_genus,
                level=level,
                target_difficulty=target_diff,
            )
        )
        random.shuffle(extra_match_pool)

        # Pick the largest grid size in candidate_sizes (9 -> 6 -> 4) that the available species support
        chosen_size = None
        chosen_n_matches = None
        for sz in candidate_sizes:
            avail_matches = 1 + len(extra_match_pool)
            avail_decoys = len(ordered_decoys)
            min_m = max(1, sz - avail_decoys)
            max_m = min(rules.picker_max_matches(sz), avail_matches)
            if min_m <= max_m:
                chosen_size = sz
                chosen_n_matches = random.randint(min_m, max_m)
                break
        if chosen_size is None:
            continue

        selected_matches = [
            (target_photo, sp_id, target_taxon.scientific_name or sp_id, fact.label.strip(), True),
            *((p, sid, name, st, True) for p, sid, name, st in extra_match_pool[: chosen_n_matches - 1]),
        ]
        n_decoys = chosen_size - len(selected_matches)
        selected_decoys = [
            (p, sid, name, st, False)
            for p, sid, name, st, _rel, _diff in ordered_decoys[:n_decoys]
        ]
        entries = selected_matches + selected_decoys
        random.shuffle(entries)
        target_slots = sorted(i for i, e in enumerate(entries) if e[4])
        target_slot = target_slots[0] if target_slots else None

        body_part_display = (fact.group or body_part).strip()
        character_label = (fact.aspect or body_part_display).strip()
        kind = _fact_kind(fact)
        shown = {
            "format": Format.MATCH_BEETLE,
            "species_id": sp_id,
            "species_name": target_taxon.scientific_name or sp_id,
            "body_part": body_part,
            "body_part_display": body_part_display,
            "body_region": body_region,
            "character": fact.target,
            "character_label": character_label,
            "sex": fact.sex or "",
            "recorded_state": fact.label.strip(),
            "statement": fact.statement or f"{body_part_display} {character_label}: {fact.label}".strip(),
            "grid_size": len(entries),
            "grid_step": step,
            "target_slots": target_slots,
            "target_slot": target_slot,
            "slots": [
                {
                    "slot": i,
                    "beetle_id": str(b.id),
                    "species_id": sid,
                    "species_name": name,
                    "state": st,
                    "crop_v": game_crops.crop_key(b),
                    "aspect": b.aspect or "",
                    "specimen_sex": rules.canonical_sex(b.specimen_sex),
                    "photo_ar": game_crops.aspect(b),
                }
                for i, (b, sid, name, st, _) in enumerate(entries)
            ],
        }
        return MorphGameAnswer.objects.create(
            player=player,
            question=q_key,
            format=Format.MATCH_BEETLE,
            kind=kind,
            fact_id=fact.fact_id,
            subject=fact.subject,
            character=fact.target,
            body_part=body_part,
            body_region=body_region,
            beetle_id=str(target_photo.id),
            shown=shown,
            pin_check=False,
        )
    return None


def _hydrate_beetles(roi_entries, *, photos_by_sp=None, taxa_by_sp=None):
    """Hydrate a bounded list of ``(roi_uuid_str, proof_count, ...)`` entries into ``photos_by_sp`` and ``taxa_by_sp``."""
    photos_by_sp = defaultdict(list) if photos_by_sp is None else photos_by_sp
    taxa_by_sp = {} if taxa_by_sp is None else taxa_by_sp
    proof_map = {entry[0]: entry[1] for entry in roi_entries}
    if not proof_map:
        return photos_by_sp, taxa_by_sp
    existing_ids = {str(b.id) for items in photos_by_sp.values() for b in items}
    need_ids = [bid for bid in proof_map if bid not in existing_ids]
    if not need_ids:
        return photos_by_sp, taxa_by_sp
    fetched = list(
        Beetles.objects.filter(pk__in=need_ids)
        .select_related("image_asset", "taxon")
    )
    for b in fetched:
        sid = b.depicts_valid_name_id
        b.morph_proof_count = proof_map.get(str(b.id), 1 if b.bbox_is_validated else 0)
        photos_by_sp[sid].append(b)
        if b.taxon is not None and sid not in taxa_by_sp:
            taxa_by_sp[sid] = b.taxon
    missing_taxa = [sid for sid in photos_by_sp if sid not in taxa_by_sp]
    if missing_taxa:
        for t in Taxon.objects.filter(valid_species_id__in=missing_taxa):
            taxa_by_sp[t.valid_species_id] = t
    return photos_by_sp, taxa_by_sp


def _trait_bearing_species(species_ids, regions=None):
    """Return subset of ``species_ids`` that have at least one active trait fact in ``regions``."""
    if not species_ids:
        return []
    found = set()
    subjects = [f"species:{sid}" for sid in species_ids]
    for start in range(0, len(subjects), 500):
        batch = subjects[start:start + 500]
        qs = KnowledgeFact.objects.filter(
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            in_release=True,
            subject__in=batch,
        )
        if regions:
            qs = qs.filter(Q(region__in=list(regions)) | Q(region=""))
        else:
            qs = qs.filter(Q(region__in=rules.VISIBLE_REGIONS) | Q(region=""))
        for subj in qs.values_list("subject", flat=True).distinct():
            found.add(subj.partition(":")[2])
    return [sid for sid in species_ids if sid in found]


def next_question(player, submode="", region="", group=None, info=None):
    """
    Return the next MorphGameAnswer for ``player`` (resuming a matching unanswered row, or creating a new one).
    Returns None when no matching morphology question can be formed.

    - ``submode``: ``""`` (mix ~60% Morphology Map / ~40% Morphology Picker), ``"locate"`` (Morphology Map),
      ``"pair"``, ``"picker"``, or ``"match"`` (Morphology Picker).
    - ``region``: optional ``BODY_GROUPS`` key (``"body"``, ``"head"``, ``"thorax"``, ``"elytra"``, ``"legs"``).
    - ``group``: ``None`` follows ``GamePreference`` focus (via ``fact_game.player_focus_group``); ``""`` searches all taxa.
    """
    submode = rules.canonical_submode(submode)
    region = (region or "").strip().lower()
    allowed_regions = rules.group_regions(region) if region else rules.VISIBLE_REGIONS
    if region and not allowed_regions:
        region = ""
        allowed_regions = rules.VISIBLE_REGIONS

    if info is None:
        info = game_levels.for_player(player)
    if group is None:
        group = fact_game.player_focus_group(player, info=info)
    group_sp_ids = _group_species_ids(group)
    group_subjects = {f"species:{sid}" for sid in group_sp_ids} if group_sp_ids is not None else None

    want_format = Format.CHECK_PHOTO if submode == "locate" else Format.MATCH_BEETLE if submode == "match" else ""

    # 1. Resume pending unanswered row matching current filters using cached eligible ROI set (zero heavy SQL scan)
    eligible_pool = _eligible_pool()
    eligible_ids = {entry[0] for entries in eligible_pool.values() for entry in entries}
    pending_qs = MorphGameAnswer.objects.filter(player=player, choice="").order_by("pk")
    for row in pending_qs:
        if want_format and row.format != want_format:
            continue
        if region and row.body_region and row.body_region not in allowed_regions:
            continue
        if group_subjects is not None and row.subject not in group_subjects:
            continue
        shown = row.shown or {}
        if row.format == Format.MATCH_BEETLE:
            slots = shown.get("slots") or []
            raw_flagged = shown.get("flagged_slots") or []
            flagged_set = {
                int(s) for s in raw_flagged
                if isinstance(s, int) or (isinstance(s, str) and s.isdigit())
            }
            if slots and 2 * len(flagged_set) >= len(slots):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
            active_bids = [
                str(s.get("beetle_id"))
                for idx, s in enumerate(slots)
                if idx not in flagged_set and isinstance(s, dict) and s.get("beetle_id")
            ]
            if active_bids and any(bid not in eligible_ids for bid in active_bids):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
        else:
            row_bids = [str(u) for u in _row_beetle_uuids(row)]
            if row_bids and any(bid not in eligible_ids for bid in row_bids):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
        if rules.is_negated_state(shown.get("recorded_state", ""), aspect=shown.get("character_label", "")):
            MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
            continue
        if row.format == Format.CHECK_PHOTO:
            if shown.get("mode") == "pin_review" and not (shown.get("review_pins") or ()):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
            if not rules.is_pinnable_part(row.body_part, row.body_region, shown.get("character_label", "")):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
            if rules.aspect_hides_part(shown.get("aspect", ""), row.body_part, row.body_region):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
            if row.beetle_id and row.body_part:
                if MorphPartConsensus.objects.filter(
                    beetle_id=row.beetle_id, body_part=row.body_part, settled=True, not_visible=True
                ).exists():
                    MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                    continue
        elif row.format == Format.MATCH_BEETLE:
            slots = shown.get("slots") or []
            row_sex = shown.get("sex", "")
            if any(
                rules.aspect_hides_part(s.get("aspect", ""), row.body_part, row.body_region)
                or rules.sex_conflicts(s.get("specimen_sex", ""), row_sex)
                for s in slots
            ):
                MorphGameAnswer.objects.filter(pk=row.pk, choice="").delete()
                continue
        return row

    if not eligible_pool:
        return None

    # 2. Apply taxon focus filter BEFORE any sampling so focused taxa outside any top-N slice are never truncated
    if group_sp_ids is not None:
        focused_sp_ids = [sid for sid in eligible_pool if sid in group_sp_ids]
    else:
        focused_sp_ids = list(eligible_pool.keys())
    if not focused_sp_ids:
        return None

    # Narrow to species that have at least one active trait in the requested body region
    candidate_sp_ids = _trait_bearing_species(focused_sp_ids, regions=allowed_regions if region else None)
    if not candidate_sp_ids:
        return None
    random.shuffle(candidate_sp_ids)

    # 3. Load player history (non-skipped answers stay excluded; skipped questions are deferred until needed)
    hist = list(
        MorphGameAnswer.objects.filter(player=player)
        .exclude(choice="")
        .values_list("question", "choice")
    )
    answered_keys = {q for q, c in hist if c != Choice.SKIP}
    skipped_keys = {q for q, c in hist if c == Choice.SKIP} - answered_keys

    if want_format == Format.CHECK_PHOTO:
        formats = [Format.CHECK_PHOTO]
    elif want_format == Format.MATCH_BEETLE:
        formats = [Format.MATCH_BEETLE]
    else:
        primary = Format.CHECK_PHOTO if random.random() < CHECK_PHOTO_SHARE else Format.MATCH_BEETLE
        formats = [primary, Format.MATCH_BEETLE if primary == Format.CHECK_PHOTO else Format.CHECK_PHOTO]

    p_step = None
    profile = morph_picker_difficulty_profile(player, info=info)
    # 4. Sample bounded batches (~36 species x top 3 ROIs = ~80-110 ROIs) instead of hydrating 4,000 rows per request
    for allow_skipped in (False, True):
        for batch_start in range(0, len(candidate_sp_ids), TARGET_SPECIES_BATCH):
            batch_sp = candidate_sp_ids[batch_start:batch_start + TARGET_SPECIES_BATCH]
            target_entries = []
            for sid in batch_sp:
                sp_entries = eligible_pool.get(sid) or ()
                # Always keep every ROI when a single species is narrow/small; otherwise span distinct (orient, sex)
                limit = len(sp_entries) if len(batch_sp) <= 4 else MAX_ROIS_PER_TARGET_SP
                target_entries.extend(_select_diverse_rois(sp_entries, limit))

            photos_by_sp, taxa_by_sp = _hydrate_beetles(target_entries)
            target_sp_ids = [sid for sid in batch_sp if sid in photos_by_sp and sid in taxa_by_sp]
            if not target_sp_ids:
                continue
            target_subjects = [f"species:{sid}" for sid in target_sp_ids]
            raw_target_facts = _visible_trait_facts(subjects=target_subjects, regions=allowed_regions if region else None)
            positive_target_facts = [
                f for f in raw_target_facts if not rules.is_negated_state(f.label, aspect=f.aspect)
            ]
            if not positive_target_facts:
                continue

            loaded_roi_ids = [b.id for items in photos_by_sp.values() for b in items]
            loaded_bids = [str(bid) for bid in loaded_roi_ids]
            diff_map = game_difficulty.roi_difficulties(loaded_roi_ids)
            cons_by_key = {
                (c.beetle_id, c.body_part): c
                for c in MorphPartConsensus.objects.filter(beetle_id__in=loaded_bids)
            }
            all_char_facts = None
            difficulty_map = None

            for fmt in formats:
                if fmt == Format.CHECK_PHOTO:
                    row = _make_check_photo(
                        player, raw_target_facts, photos_by_sp, taxa_by_sp, cons_by_key,
                        answered_keys, skipped_keys, allow_skipped=allow_skipped,
                        difficulty_profile=profile, diff_map=diff_map,
                    )
                else:
                    if p_step is None:
                        p_step = scores.picker_step(player)
                    if all_char_facts is None:
                        char_ids = {f.target for f in positive_target_facts}
                        needed_parts = {
                            (_fact_body_part(f), rules.canonical_part(f.region))
                            for f in positive_target_facts
                        }
                        needed_sexes = {rules.canonical_sex(f.sex) for f in positive_target_facts}
                        target_pos_by_char = defaultdict(set)
                        for f in positive_target_facts:
                            target_pos_by_char[f.target].add(rules.canonical_part(f.label))
                        # Discover companion matching + distractor species sharing these characters
                        distractor_rows = list(
                            KnowledgeFact.objects.filter(
                                section=KnowledgeFact.Section.TRAITS,
                                predicate="has_character_state",
                                in_release=True,
                                target__in=list(char_ids),
                                subject__startswith="species:",
                            )
                            .values_list("subject", "target", "label", "aspect")[:2000]
                        )
                        explicit_neg_sp = set()
                        matching_sp = set()
                        other_distractor_sp = set()
                        sp_has_compat = {}
                        for subj, tgt, lbl, asp in distractor_rows:
                            sid = subj.partition(":")[2]
                            if sid not in eligible_pool or sid in photos_by_sp:
                                continue
                            compat = sp_has_compat.get(sid)
                            if compat is None:
                                compat = any(
                                    not rules.aspect_hides_part(entry[2], bp, reg)
                                    and any(
                                        not rules.sex_conflicts(entry[3] if len(entry) > 3 else "", sx)
                                        for sx in needed_sexes
                                    )
                                    for entry in eligible_pool[sid]
                                    for bp, reg in needed_parts
                                )
                                sp_has_compat[sid] = compat
                            if not compat:
                                continue
                            canon_lbl = rules.canonical_part(lbl)
                            neg_target = rules.parse_negated_state(lbl, aspect=asp)
                            if neg_target is not None:
                                if neg_target in target_pos_by_char.get(tgt, ()):
                                    explicit_neg_sp.add(sid)
                            elif canon_lbl in target_pos_by_char.get(tgt, ()):
                                matching_sp.add(sid)
                            elif canon_lbl:
                                other_distractor_sp.add(sid)
                        matching_sp -= explicit_neg_sp
                        other_distractor_sp -= (explicit_neg_sp | matching_sp)
                        explicit_list = list(explicit_neg_sp)
                        matching_list = list(matching_sp)
                        other_list = list(other_distractor_sp)
                        random.shuffle(explicit_list)
                        random.shuffle(matching_list)
                        random.shuffle(other_list)
                        # Reserve slots for explicit negations, matching companions (multi-select), and contrasting states
                        match_quota = min(len(matching_list), 20)
                        distractor_sp = (
                            explicit_list[:DISTRACTOR_SPECIES_BATCH]
                            + matching_list[:match_quota]
                            + other_list
                            + matching_list[match_quota:]
                        )[:DISTRACTOR_SPECIES_BATCH]
                        distractor_entries = [
                            entry
                            for sid in distractor_sp
                            for entry in _select_diverse_rois(
                                eligible_pool[sid],
                                MAX_ROIS_PER_DISTRACTOR_SP,
                                needed_parts=needed_parts,
                                needed_sexes=needed_sexes,
                            )
                        ]
                        _hydrate_beetles(distractor_entries, photos_by_sp=photos_by_sp, taxa_by_sp=taxa_by_sp)
                        new_bids = [entry[0] for entry in distractor_entries]
                        if new_bids:
                            for c in MorphPartConsensus.objects.filter(beetle_id__in=new_bids):
                                cons_by_key[(c.beetle_id, c.body_part)] = c
                            new_uids = [u for u in (_parse_uuid(bid) for bid in new_bids) if u is not None]
                            if new_uids:
                                diff_map.update(game_difficulty.roi_difficulties(new_uids))
                        all_subjects = [f"species:{sid}" for sid in photos_by_sp if sid in taxa_by_sp]
                        all_char_facts = [
                            f for f in _visible_trait_facts(subjects=all_subjects)
                            if f.target in char_ids
                        ]
                        all_roi_ids = [b.id for items in photos_by_sp.values() for b in items]
                        difficulty_map = _roi_difficulty_map(all_roi_ids)
                    row = _make_match_beetle(
                        player,
                        positive_target_facts,
                        all_char_facts,
                        photos_by_sp,
                        taxa_by_sp,
                        cons_by_key,
                        answered_keys,
                        skipped_keys,
                        player_level=info["level"],
                        picker_step=p_step,
                        difficulty_map=difficulty_map,
                        allow_skipped=allow_skipped,
                        difficulty_profile=profile,
                        diff_map=diff_map,
                    )
                if row is not None:
                    prepare_row_crops_later(row)
                    return row
    return None


def _clean_definition(text):
    """Normalize any em-dash or spaced en-dash in glossary definitions to clean punctuation."""
    s = str(text or "").strip()
    s = s.replace(" \u2014 ", ": ").replace("\u2014", ": ")
    s = s.replace(" \u2013 ", ": ").replace("\u2013", "-")
    return s


def _question_terms(body_part, char_label="", recorded="", options=()):
    """
    Return matched entomological glossary definitions for the morphology words shown on a card,
    reusing ``knowledge.morph_glossary`` (zero duplicate glossary).
    """
    state_labels = [str(s).strip() for s in (recorded, *(options or ())) if str(s or "").strip()]
    fact_objs = [SimpleNamespace(label=s) for s in state_labels]
    characters = []
    if char_label:
        characters.append((str(char_label).strip(), fact_objs))
    elif fact_objs:
        characters.append(("", fact_objs))
    traits_list = [(str(body_part or "").strip(), characters)]
    glossary = knowledge.morph_glossary(traits_list)
    shown = glossary.get("shown") or []
    return [
        {"term": str(term).strip(), "definition": _clean_definition(defn)}
        for term, defn in shown
        if str(term or "").strip() and str(defn or "").strip()
    ]


def _clean_trait_piece(text):
    """Strip stray colons/underscores from raw KG character fragments so prompts never show double colons."""
    cleaned = " ".join(str(text or "").replace("_", " ").split())
    if ":" in cleaned:
        cleaned = " ".join(part.strip() for part in cleaned.split(":") if part.strip())
    return cleaned


def _trait_title(body_part_display, char_label, recorded="", sex="", include_state=True):
    part = _clean_trait_piece(body_part_display)
    char = _clean_trait_piece(char_label)
    sex_note = f" ({sex})" if sex else ""
    if char and char.lower() != part.lower():
        if part and char.lower().startswith(part.lower() + " "):
            head = f"{char}{sex_note}"
        else:
            head = f"{part} {char}{sex_note}".strip()
    else:
        head = f"{part}{sex_note}".strip()
    if head:
        head = head[0].upper() + head[1:]
    rec = _clean_trait_piece(recorded)
    if include_state and rec:
        return f"{head}: {rec}" if head else rec
    return head


def question(row, *, info=None, _extras_map=None):
    """
    Serialize a MorphGameAnswer for the frontend question card with ZERO anti-cheat leakage:
    never exposes ``candidate_index``, ``target_slot``, ``beetle_id``, ``species_id``, ``species_name``,
    ``kind``, ``pin_check``, or ``fact_id`` before the player answers.
    """
    shown = row.shown or {}
    body_part_display = shown.get("body_part_display") or row.body_part
    char_label = shown.get("character_label", "")
    sex = shown.get("sex", "")
    recorded = shown.get("recorded_state", "")

    if row.format == Format.MATCH_BEETLE:
        slots = shown.get("slots") or []
        raw_flagged = shown.get("flagged_slots") or []
        flagged_set = {
            int(s) for s in raw_flagged
            if isinstance(s, int) or (isinstance(s, str) and s.isdigit())
        }
        # Morphology Picker evaluates the single shown photo per tile; never attach extra specimen photos.
        return {
            "id": row.pk,
            "format": Format.MATCH_BEETLE,
            "mode_label": rules.MODE_LABELS[Format.MATCH_BEETLE],
            "grid_size": len(slots),
            "grid_step": int(shown.get("grid_step") or 1),
            "body_part": body_part_display,
            "body_part_display": body_part_display,
            "body_part_key": row.body_part,
            "body_region": row.body_region,
            "character_label": char_label,
            "sex": sex,
            "aspect": "",
            "prompt_state": recorded,
            "trait_title": _trait_title(body_part_display, char_label, recorded, sex, include_state=True),
            "terms": _question_terms(body_part_display, char_label, recorded=recorded),
            "extra_photos_by_slot": {},
            "photos": [
                {
                    "slot": idx,
                    "small": _crop_url(row.pk, idx, "small", s.get("crop_v", "")),
                    "large": _crop_url(row.pk, idx, "large", s.get("crop_v", "")),
                    "crop_small": _crop_url(row.pk, idx, "small", s.get("crop_v", "")),
                    "crop_large": _crop_url(row.pk, idx, "large", s.get("crop_v", "")),
                    "view": s.get("aspect", ""),
                    "aspect": s.get("aspect", ""),
                    "ar": s.get("photo_ar"),
                    "is_flagged": idx in flagged_set,
                    "extra_photos": [],
                }
                for idx, s in enumerate(slots)
            ],
        }
    is_pin_review = shown.get("mode") == "pin_review"
    needs_pin = False if is_pin_review else bool(shown.get("needs_pin", True))
    raw_options = shown.get("options") or []
    is_mcq = (shown.get("mode") == "mcq") and not needs_pin and len(raw_options) >= 2
    mode = "pin_review" if is_pin_review else ("mcq" if is_mcq else "pin")
    radius = shown.get("radius") or rules.pin_radius(row.body_part, row.body_region)
    spot = shown.get("spotlight_pin")
    spotlight_pin = {"x": spot["x"], "y": spot["y"], "radius": radius} if (spot and is_mcq) else None
    review_pins = []
    review_max_picks = 1
    if is_pin_review:
        trait_title = body_part_display
        statement_prompt = ""
        # Pin-review questions define only the shown body part and NEVER leak pin sources or hidden traits
        terms = _question_terms(body_part_display)
        shown_options = []
        for idx, p in enumerate(shown.get("review_pins") or ()):
            if not isinstance(p, dict) or p.get("x") is None or p.get("y") is None:
                continue
            slot = int(p["slot"]) if p.get("slot") is not None else idx
            review_pins.append({
                "slot": slot,
                "label": str(p.get("label") or (slot + 1)),
                "x": float(p["x"]),
                "y": float(p["y"]),
            })
        review_max_picks = max(1, int(shown.get("max_picks") or rules.pin_review_max_picks(len(review_pins))))
    elif is_mcq:
        trait_title = _trait_title(body_part_display, char_label, "", sex, include_state=False)
        statement_prompt = f"Which state matches the {trait_title}?"
        terms = _question_terms(body_part_display, char_label, options=raw_options)
        shown_options = [
            {"index": i, "value": f"opt:{i}", "label": opt}
            for i, opt in enumerate(raw_options)
        ]
    else:
        trait_title = body_part_display
        statement_prompt = ""
        # Pin-only Locate questions define only the shown body part so no hidden trait is leaked
        terms = _question_terms(body_part_display)
        shown_options = []
    small_url = _crop_url(row.pk, 0, "small", shown.get("crop_v", ""))
    large_url = _crop_url(row.pk, 0, "large", shown.get("crop_v", ""))
    view_label = shown.get("aspect", "")
    # Morphology Map (check_photo) operates on a single photo with pins; do not attach extra specimen photos.
    return {
        "id": row.pk,
        "format": Format.CHECK_PHOTO,
        "mode": mode,
        "mode_label": rules.MODE_LABELS[Format.CHECK_PHOTO],
        "is_mcq": is_mcq,
        "is_pin_review": is_pin_review,
        "body_part": body_part_display,
        "body_part_display": body_part_display,
        "part_article": rules.indefinite_article(body_part_display),
        "body_part_key": row.body_part,
        "body_region": row.body_region,
        "character_label": char_label if is_mcq else "",
        "sex": sex if is_mcq else "",
        "aspect": view_label,
        "prompt_state": "",
        "trait_title": trait_title,
        "statement_prompt": statement_prompt,
        "terms": terms,
        "options": shown_options,
        "review_pins": review_pins,
        "review_max_picks": review_max_picks,
        "needs_pin": needs_pin,
        "spotlight_pin": spotlight_pin,
        "radius": radius,
        "crop_small": small_url,
        "crop_large": large_url,
        "extra_photos": [],
        "extra_photos_by_slot": {},
        "photo": {
            "small": small_url,
            "large": large_url,
            "crop_small": small_url,
            "crop_large": large_url,
            "view": view_label,
            "aspect": view_label,
            "ar": shown.get("photo_ar"),
            "extra_photos": [],
        },
    }


def _tell_editors(row, player):
    """Send a mismatch flag on a KG morphology fact (silently skipped if the taxon group is not open)."""
    fact = KnowledgeFact.objects.filter(pk=row.fact_id).first() if row.fact_id else None
    if fact is None:
        return ""
    fact = put_on([fact], keep_removed=True, fact=fact.pk)[0]
    Reason = KnowledgeVote.Reason
    note = f"Morphology photo check: {row.text}" if row.text else ""
    ways = [(Reason.OTHER, note)] if note else []
    for reason, comment_text in (*ways, (Reason.DOUBTFUL, "")):
        try:
            knowledge_people.vote(fact, player, "question", reason, comment_text, require_open=True)
            return Flag.SENT
        except Refused:
            continue
    return ""


def _parse_int_pick(raw):
    text = str(raw if raw is not None else "").strip()
    if text.startswith("opt:"):
        text = text[4:]
    if text.startswith("slot:"):
        text = text[5:]
    if text.isdigit():
        return int(text)
    return None


def _parse_slot_list(raw, n_slots):
    """
    Parse repeated or comma-separated slot tokens (e.g. ``["0", "2"]``, ``"slot:1,3"``, ``[0]``) into a
    sorted unique list of integer slot indices in ``0 <= idx < n_slots``. Raises ``Refused`` on invalid tokens.
    """
    if raw is None or raw == "":
        return []
    if isinstance(raw, (int, str)):
        items = [raw]
    else:
        items = list(raw)
    out = set()
    for item in items:
        if item is None:
            continue
        for piece in str(item).split(","):
            tok = piece.strip()
            if not tok:
                continue
            idx = _parse_int_pick(tok)
            if idx is None or not (0 <= idx < n_slots):
                raise Refused("Please choose one of the beetle photos.")
            out.add(idx)
    return sorted(out)


def answer(
    player,
    row_id,
    pick="",
    pin_x=None,
    pin_y=None,
    text="",
    seconds=None,
    pick_slots=None,
    not_visible_slots=None,
):
    """
    Record and score one Morphology answer, update spatial consensus and unified PlayerScore.
    Supports both multi-select Morphology Picker submissions (``pick_slots``, ``not_visible_slots``,
    ``pick="none_match"``) and legacy single-pick callers (``pick="slot:N"``).
    Returns ``(row, fresh)``: answering a second time returns ``(row, False)`` without changing scores.
    """
    exists = MorphGameAnswer.objects.filter(pk=row_id, player=player).exists()
    if not exists:
        raise Gone()

    raw_pick = str(pick if pick is not None else "").strip().lower()
    has_pin_coords = pin_x not in (None, "") and pin_y not in (None, "")
    has_pick_slots = pick_slots is not None and any(
        str(s if s is not None else "").strip() != ""
        for s in ([pick_slots] if isinstance(pick_slots, (int, str)) else pick_slots)
    )
    if not raw_pick and not has_pin_coords and not has_pick_slots:
        raise Refused("Please pick an answer.")

    paid = raw_pick == Choice.SKIP or scores.reliable(player, but=row_id)
    clean_text = " ".join(str(text or "").replace("\x00", "").split())[:LONGEST_NOTE]
    clean_sec = None
    if seconds is not None and str(seconds).strip().isdigit():
        clean_sec = min(int(str(seconds).strip()), LONGEST)

    needs_consensus = False
    picker_nv_consensus_targets = []
    with transaction.atomic():
        row = MorphGameAnswer.objects.select_for_update().filter(pk=row_id, player=player).first()
        if row is None:
            raise Gone()
        if row.choice in rules.JUDGED:   # not a skip: it can be saved late, when the player has the question back
            return row, False

        shown = row.shown or {}
        now = timezone.now()

        if raw_pick == Choice.SKIP:
            row.choice = Choice.SKIP
            row.picked = ""
            row.text = ""
            row.paid = True
            row.right = None
            row.pin_hit = None
            row.points = 0.0
            row.answered_at = now
            row.seconds = clean_sec
            row.save(update_fields=[
                "choice", "picked", "text", "paid", "right", "pin_hit", "points", "answered_at", "seconds"
            ])
            return row, True

        if row.format == Format.CHECK_PHOTO:
            px = py = None
            shown_updated = False
            if raw_pick == Choice.NOT_VISIBLE:
                choice = Choice.NOT_VISIBLE
                picked = "not_visible"
            elif shown.get("mode") == "pin_review":
                review_pins = shown.get("review_pins") or []
                pin_by_slot = {
                    int(p["slot"]): p
                    for p in review_pins
                    if isinstance(p, dict) and p.get("slot") is not None
                }
                max_picks = max(1, int(shown.get("max_picks") or rules.pin_review_max_picks(len(pin_by_slot))))
                pick_prompt = (
                    f"Please pick 1 or {max_picks} of the numbered locations on the photo."
                    if max_picks > 1
                    else "Please pick one of the numbered locations on the photo."
                )
                raw_source = raw_pick
                if not raw_source and pick_slots:
                    raw_source = ",".join(str(s) for s in pick_slots)
                slot_str = raw_source[9:].strip() if raw_source.startswith("pin_slot:") else raw_source
                raw_tokens = [tok.strip() for tok in slot_str.split(",") if tok.strip()] if slot_str else []
                chosen_slots = []
                seen_slots = set()
                for tok in raw_tokens:
                    idx = _parse_int_pick(tok)
                    if idx is None or idx not in pin_by_slot:
                        raise Refused(pick_prompt)
                    if idx not in seen_slots:
                        seen_slots.add(idx)
                        chosen_slots.append(idx)
                chosen_slots.sort()
                if not chosen_slots:
                    raise Refused(pick_prompt)
                if len(chosen_slots) > max_picks:
                    raise Refused(f"Please pick at most {max_picks} locations.")
                chosen_pins = [pin_by_slot[s] for s in chosen_slots]
                chosen_sources = [p.get("source", "random") for p in chosen_pins]
                if len(chosen_pins) == 1:
                    px = float(chosen_pins[0]["x"])
                    py = float(chosen_pins[0]["y"])
                    chosen_source = chosen_sources[0]
                elif (
                    all(src in ("player", "consensus") for src in chosen_sources)
                    and rules.pin_within_radius(
                        chosen_pins[0]["x"],
                        chosen_pins[0]["y"],
                        chosen_pins[1]["x"],
                        chosen_pins[1]["y"],
                        row.body_part,
                        row.body_region,
                    )
                ):
                    px = round(sum(float(p["x"]) for p in chosen_pins) / len(chosen_pins), 4)
                    py = round(sum(float(p["y"]) for p in chosen_pins) / len(chosen_pins), 4)
                    chosen_source = "player"
                else:
                    px = float(chosen_pins[0]["x"])
                    py = float(chosen_pins[0]["y"])
                    chosen_source = "multi"
                choice = Choice.MATCH
                picked = f"pin_slot:{','.join(str(s) for s in chosen_slots)}"
                updated_shown = dict(shown)
                updated_shown["chosen_slots"] = chosen_slots
                updated_shown["chosen_slot"] = chosen_slots[0]
                updated_shown["chosen_sources"] = chosen_sources
                updated_shown["chosen_source"] = chosen_source
                answer_ids = [p["answer_id"] for p in chosen_pins if p.get("answer_id") is not None]
                if answer_ids:
                    updated_shown["chosen_answer_id"] = answer_ids[0]
                    updated_shown["chosen_answer_ids"] = answer_ids
                row.shown = updated_shown
                shown_updated = True
            else:
                needs_pin = bool(shown.get("needs_pin", True))
                has_x = pin_x not in (None, "")
                has_y = pin_y not in (None, "")
                if needs_pin and not (has_x and has_y):
                    raise Refused("Please tap/click on the beetle photo to mark the body part first.")
                if has_x or has_y:
                    try:
                        px, py = rules.parse_pin(pin_x, pin_y)
                    except ValueError as exc:
                        raise Refused(str(exc)) from exc

                raw_options = shown.get("options") or []
                is_mcq = (shown.get("mode") == "mcq") and not needs_pin and len(raw_options) >= 2
                if is_mcq:
                    options = raw_options
                    if raw_pick in ("none", "mismatch", "no"):
                        choice = Choice.MISMATCH
                        picked = "none"
                    else:
                        idx = _parse_int_pick(raw_pick)
                        if idx is None or not (0 <= idx < len(options)):
                            raise Refused("Please pick one of the trait options.")
                        picked = options[idx]
                        choice = Choice.MATCH if idx == shown.get("candidate_index") else Choice.WRONG_OPT
                elif shown.get("mode") == "pin" or needs_pin:
                    if raw_pick in ("", "pin", "match", "yes"):
                        choice = Choice.MATCH
                        picked = "pin"
                    elif raw_pick in ("no", "mismatch", "none"):
                        choice = Choice.MISMATCH
                        picked = "none"
                    else:
                        raise Refused("Please mark the body part, or pick Not visible or Skip.")
                else:
                    if raw_pick in ("yes", "match"):
                        choice = Choice.MATCH
                        picked = shown.get("recorded_state", "")
                    elif raw_pick in ("no", "mismatch", "none"):
                        choice = Choice.MISMATCH
                        picked = "no"
                    else:
                        raise Refused("Please pick Yes, No, Not visible, or Skip.")

            row.pin_x = px
            row.pin_y = py
            row.choice = choice
            row.picked = picked[:500]
            row.text = clean_text if choice == Choice.MISMATCH else ""
            row.paid = paid
            row.answered_at = now
            row.seconds = clean_sec

            cons = MorphPartConsensus.objects.filter(beetle_id=row.beetle_id, body_part=row.body_part).first()
            outcome = scores.score_answer(row, cons)
            row.right = outcome.right
            row.pin_hit = outcome.pin_hit
            row.points = outcome.points
            row.points_first = outcome.points

            if choice == Choice.MISMATCH and row.kind in (Kind.REAL, Kind.SURE):
                row.flag = _tell_editors(row, player) if paid else Flag.HELD

            save_fields = [
                "pin_x", "pin_y", "pin_hit", "choice", "picked", "text", "paid", "flag",
                "right", "points_first", "points", "answered_at", "seconds",
            ]
            if shown_updated:
                save_fields.append("shown")
            row.save(update_fields=save_fields)
            needs_consensus = True

        elif row.format == Format.MATCH_BEETLE:
            slots = shown.get("slots") or []
            n_slots = len(slots)
            raw_flagged = shown.get("flagged_slots") or []
            flagged_list = sorted({
                int(s) for s in raw_flagged
                if (isinstance(s, int) or (isinstance(s, str) and s.isdigit())) and 0 <= int(s) < n_slots
            })
            flagged_set = set(flagged_list)
            nv_list = [idx for idx in _parse_slot_list(not_visible_slots, n_slots) if idx not in flagged_set]
            none_match = raw_pick in ("none_match", "none", "not_visible")
            picked_list = _parse_slot_list(pick_slots, n_slots)
            if not picked_list and not none_match and raw_pick:
                picked_list = _parse_slot_list(raw_pick, n_slots)

            if none_match and picked_list:
                raise Refused("Please select matching beetles or choose None of the visible beetles match.")
            if set(picked_list) & (set(nv_list) | flagged_set):
                raise Refused("Please choose one of the beetle photos.")
            if not none_match and not picked_list:
                raise Refused("Please choose one of the beetle photos.")

            raw_targets = shown.get("target_slots")
            if isinstance(raw_targets, list):
                target_slots = sorted({int(s) for s in raw_targets if isinstance(s, int) or str(s).isdigit()})
            elif shown.get("target_slot") is not None:
                target_slots = [int(shown["target_slot"])]
            else:
                target_slots = []

            nv_beetle_ids = []
            for idx in nv_list:
                entry = slots[idx] if 0 <= idx < n_slots and isinstance(slots[idx], dict) else None
                if entry and entry.get("beetle_id"):
                    bid = str(entry["beetle_id"])
                    nv_beetle_ids.append(bid)
                    sp = entry.get("species_id", "")
                    picker_nv_consensus_targets.append((bid, f"species:{sp}" if sp else row.subject))

            updated_shown = dict(shown)
            updated_shown["target_slots"] = target_slots
            updated_shown["target_slot"] = target_slots[0] if target_slots else None
            updated_shown["picked_slots"] = picked_list
            updated_shown["not_visible_slots"] = sorted(set(nv_list) | flagged_set)
            if flagged_list:
                updated_shown["flagged_slots"] = flagged_list
            updated_shown["none_match"] = bool(none_match)
            if nv_beetle_ids:
                updated_shown["not_visible_beetle_ids"] = sorted(set(nv_beetle_ids))
            row.shown = updated_shown
            row.picked = "none_match" if none_match else ",".join(str(i) for i in picked_list)
            row.text = ""
            row.paid = paid
            row.answered_at = now
            row.seconds = clean_sec

            outcome = scores.score_answer(row, None)
            if none_match:
                choice = Choice.WRONG_OPT if outcome.right is False else Choice.NOT_VISIBLE
            else:
                wrong_picks = set(picked_list) - set(target_slots)
                right_picks = set(picked_list) & set(target_slots)
                choice = Choice.MATCH if (right_picks and not wrong_picks) else Choice.WRONG_OPT

            row.choice = choice
            row.right = outcome.right
            row.pin_hit = None
            row.points = outcome.points
            row.points_first = outcome.points
            row.save(update_fields=[
                "shown", "choice", "picked", "text", "paid", "right", "pin_hit",
                "points_first", "points", "answered_at", "seconds",
            ])
        else:
            raise Refused("Unsupported question format.")

    # Separate atomic blocks preserve consistent lock order (MorphPartConsensus -> MorphGameAnswer pk -> MorphGamePlayer pk -> PlayerScore)
    moved_players = set()
    if needs_consensus:
        _, moved_players = scores.recompute_consensus(
            row.beetle_id,
            row.body_part,
            subject=row.subject,
            body_region=row.body_region,
            rescore_answers=True,
        )
    elif picker_nv_consensus_targets and row.body_part:
        for slot_bid, slot_subj in sorted(set(picker_nv_consensus_targets)):
            _, changed = scores.recompute_consensus(
                slot_bid,
                row.body_part,
                subject=slot_subj,
                body_region=row.body_region,
                rescore_answers=True,
            )
            moved_players |= changed
    flipped = scores.count_again(moved_players | {player.pk})
    scores.follow_later(flipped)
    row.refresh_from_db()
    if row.format == Format.CHECK_PHOTO and row.choice == Choice.NOT_VISIBLE:
        clear_not_visible_cache()
        max_nv = int(game.game_setting("MORPH_MAX_NOT_VISIBLE", 2))
        if max_nv > 0 and row.beetle_id:
            nv_players = (
                MorphGameAnswer.objects.filter(choice=Choice.NOT_VISIBLE, beetle_id=row.beetle_id)
                .values("player_id")
                .distinct()
                .count()
            )
            if nv_players >= max_nv:
                cache.delete_many([AVAILABLE_CACHE_KEY, AVAILABLE_LOCATE_CACHE_KEY])
    return row, True


def flag(player, row_id, reason, text=""):
    """Post-answer flag on the Morphology question's underlying KnowledgeFact."""
    row = MorphGameAnswer.objects.filter(pk=row_id, player=player).first()
    if row is None or row.choice not in rules.JUDGED:
        raise Refused("Please answer first.")
    fact = KnowledgeFact.objects.filter(pk=row.fact_id).first() if row.fact_id else None
    if fact is None:
        raise Refused("There is no fact to flag here.")
    if not row.paid:
        raise Refused("Your flags are not sent just now. You can still question the fact in the Taxonomy browser.")
    fact = put_on([fact], keep_removed=True, fact=fact.pk)[0]
    knowledge_people.vote(fact, player, "question", reason, text, require_open=True)
    MorphGameAnswer.objects.filter(pk=row.pk).update(flag=Flag.SENT)
    row.flag = Flag.SENT
    return row


def species_link(row):
    """Taxonomy Browser link anchored at the Morphology section."""
    sp_id = row.subject.partition(":")[2] if row.subject else ""
    return taxon_links.species_browser_url(sp_id, anchor="kg-traits") if sp_id else ""


def _bin_community_pins(points, raw_limit=COMMUNITY_PIN_RAW_LIMIT, grids=COMMUNITY_PIN_GRIDS):
    """
    Serialize validated ``(x, y)`` ROI coordinates as compact ``[{"x", "y", "n"}, ...]`` entries
    with total pin count. Keeps raw rounded points up to ``raw_limit``; above that, pre-aggregates
    onto a fine ROI grid (starting at 40x40) so HTML/JSON payloads stay tiny while preserving total ``n``.
    """
    total = len(points)
    if total == 0:
        return [], 0
    if total <= raw_limit:
        out = [{"x": round(px, 3), "y": round(py, 3), "n": 1} for px, py in points]
        out.sort(key=lambda item: (item["x"], item["y"]))
        return out, total

    span = rules.PIN_ROI_MAX - rules.PIN_ROI_MIN
    candidate_grids = list(grids)
    fallback_grid = max(1, math.isqrt(raw_limit))
    if not candidate_grids or candidate_grids[-1] > fallback_grid:
        candidate_grids.append(fallback_grid)

    bins = {}
    for grid in candidate_grids:
        bins = {}
        for px, py in points:
            gx = min(grid - 1, max(0, int((px - rules.PIN_ROI_MIN) / span * grid)))
            gy = min(grid - 1, max(0, int((py - rules.PIN_ROI_MIN) / span * grid)))
            cell = bins.get((gx, gy))
            if cell is None:
                bins[(gx, gy)] = [px, py, 1]
            else:
                cell[0] += px
                cell[1] += py
                cell[2] += 1
        if len(bins) <= raw_limit:
            break

    out = [
        {"x": round(sx / count, 3), "y": round(sy / count, 3), "n": count}
        for sx, sy, count in bins.values()
    ]
    out.sort(key=lambda item: (-item["n"], item["x"], item["y"]))
    return out, total


def _community_pins(row):
    """
    Other players' recorded ROI pins for the same ``(beetle_id, body_part)`` on a Locate review card.
    Uses the ``(beetle_id, body_part)`` index, excludes the current player's own pins, keeps the
    latest valid in-ROI pin per distinct player, and pre-aggregates if >300 pins exist.
    """
    if (
        row.format != Format.CHECK_PHOTO
        or row.choice == Choice.SKIP
        or not row.beetle_id
        or not row.body_part
    ):
        return [], 0

    qs = MorphGameAnswer.objects.filter(
        format=Format.CHECK_PHOTO,
        beetle_id=row.beetle_id,
        body_part=row.body_part,
        choice__in=rules.PINNED_CHOICES,
        pin_x__isnull=False,
        pin_y__isnull=False,
    ).exclude(pk=row.pk)
    if row.player_id is not None:
        qs = qs.exclude(player_id=row.player_id)

    by_player = {}
    for player_id, raw_x, raw_y, row_shown in qs.order_by("answered_at", "pk").values_list(
        "player_id", "pin_x", "pin_y", "shown"
    ):
        shown_dict = row_shown if isinstance(row_shown, dict) else {}
        if shown_dict.get("mode") == "pin_review" and shown_dict.get("chosen_source") not in ("player", "consensus"):
            continue
        px = float(raw_x)
        py = float(raw_y)
        if not (math.isfinite(px) and math.isfinite(py) and rules.in_roi_bounds(px, py)):
            continue
        by_player[player_id] = (px, py)

    return _bin_community_pins(list(by_player.values()))


def look(row, *, info=None):
    """
    Build the result-card context for an answered MorphGameAnswer.
    Includes all shared-contract fields: verdict, verdict_text, points, species_name, species_url,
    recorded_state, picked_label, user_pin, consensus_pin, community_pins, community_pin_count,
    pin_hit, photos/match_photos, photo, sent, can_flag, reasons, reason.
    """
    shown = row.shown or {}
    sp_id = shown.get("species_id") or row.subject.partition(":")[2]
    species_name = shown.get("species_name", "")
    species_url = species_link(row)
    recorded_state = shown.get("recorded_state", "")
    body_part_display = shown.get("body_part_display") or row.body_part
    char_label = shown.get("character_label", "")
    sex = shown.get("sex", "")
    trait_title = _trait_title(body_part_display, char_label, recorded_state, sex, include_state=True)
    radius = shown.get("radius") or rules.pin_radius(row.body_part, row.body_region)

    cons = (
        MorphPartConsensus.objects.filter(beetle_id=row.beetle_id, body_part=row.body_part).first()
        if row.format == Format.CHECK_PHOTO and row.beetle_id and row.body_part
        else None
    )
    consensus_pin = None
    consensus_not_visible = False
    if cons is not None and cons.settled:
        if cons.not_visible:
            consensus_not_visible = True
        elif cons.x is not None and cons.y is not None:
            consensus_pin = {
                "x": cons.x,
                "y": cons.y,
                "radius": radius,
                "not_visible": False,
                "curator_verified": cons.curator_verified,
                "settled": cons.settled,
                "n_pins": cons.n_pins,
                "n_not_visible": cons.n_not_visible,
                "spread": cons.spread,
            }

    user_pin = {"x": row.pin_x, "y": row.pin_y} if row.pin_x is not None and row.pin_y is not None else None
    community_pins, community_pin_count = _community_pins(row)
    match_photos = []
    photo = {"small": "", "large": "", "view": "", "ar": None}
    picked_label = row.picked

    grid_size = 0
    match_summary = None
    extras_map = {}
    taxonomy = None
    agreement_score = None
    verdict_color = ""
    if row.format == Format.MATCH_BEETLE:
        slots = shown.get("slots") or []
        extras_map = {}
        grid_size = len(slots)
        target_slots, picked_slots_list, nv_slots_list, none_match, _ = scores._match_row_meta(row)
        raw_flagged = shown.get("flagged_slots") or []
        flagged_set = {
            int(s) for s in raw_flagged
            if (isinstance(s, int) or (isinstance(s, str) and s.isdigit())) and 0 <= int(s) < len(slots)
        }
        target_set = set(target_slots)
        picked_set = set(picked_slots_list)
        nv_set = set(nv_slots_list) - flagged_set
        visible_nv_list = [idx for idx in nv_slots_list if idx not in flagged_set]
        slot_bids = [s.get("beetle_id", "") for s in slots if isinstance(s, dict) and s.get("beetle_id")]
        slot_uuids = [u for u in (_parse_uuid(bid) for bid in slot_bids) if u is not None]
        slot_rois_by_id = (
            {
                str(b.id): b
                for b in Beetles.objects.filter(id__in=slot_uuids).select_related("taxon")
            }
            if slot_uuids
            else {}
        )
        slot_sp_ids = [s.get("species_id", "") for s in slots if isinstance(s, dict) and s.get("species_id")]
        slot_taxa_by_sp = (
            {t.valid_species_id: t for t in Taxon.objects.filter(valid_species_id__in=slot_sp_ids)}
            if slot_sp_ids
            else {}
        )
        slot_opinions = game_taxonomy.batch_opinions(slot_rois_by_id.values(), player_id=row.player_id)
        slot_cons = {}
        cons_nv_bids = set()
        if slot_bids and row.body_part:
            for c in MorphPartConsensus.objects.filter(
                beetle_id__in=slot_bids,
                body_part=row.body_part,
                settled=True,
            ):
                if c.not_visible:
                    cons_nv_bids.add(c.beetle_id)
                elif c.x is not None and c.y is not None:
                    slot_cons[c.beetle_id] = {
                        "x": c.x,
                        "y": c.y,
                        "not_visible": False,
                        "curator_verified": bool(c.curator_verified),
                    }
        cons_nv_slots = {
            idx for idx, s in enumerate(slots)
            if isinstance(s, dict) and s.get("beetle_id") in cons_nv_bids
        }
        picked_parts = []
        for idx, s in enumerate(slots):
            s_sp = s.get("species_id", "")
            s_bid = str(s.get("beetle_id", "") or "")
            s_url = taxon_links.species_browser_url(s_sp, anchor="kg-traits") if s_sp else ""
            s_tax = game_taxonomy.roi_taxonomy(
                slot_rois_by_id.get(s_bid),
                player_id=row.player_id,
                opinions=slot_opinions,
                fallback_taxon=slot_taxa_by_sp.get(s_sp),
                species_url=s_url,
                anchor="#kg-traits",
            )
            if idx in picked_set:
                picked_parts.append(f"{s.get('species_name', '')} ({s.get('state', '')})".strip())
            s_small = _crop_url(row.pk, idx, "small", s.get("crop_v", ""))
            s_large = _crop_url(row.pk, idx, "large", s.get("crop_v", ""))
            s_view = s.get("aspect", "")
            raw_state = str(s.get("state", "") or "").strip()
            is_tgt = idx in target_set
            is_pick = idx in picked_set
            is_flag = idx in flagged_set
            is_nv = idx in nv_set
            is_miss = is_tgt and (not is_pick) and (not is_nv) and (not is_flag) and (idx not in cons_nv_slots)
            if is_flag:
                status_ring = "flagged"
            elif is_tgt and is_pick:
                status_ring = "right"
            elif (not is_tgt) and is_pick:
                status_ring = "wrong"
            elif is_miss:
                status_ring = "missed"
            elif is_nv:
                status_ring = "not_visible"
            else:
                status_ring = "avoided"
            match_photos.append({
                "slot": idx,
                "species_name": s.get("species_name", ""),
                "species_url": s_url,
                "taxonomy": s_tax,
                "recorded_state": raw_state,
                "state": raw_state,
                "state_display": raw_state or "Unknown",
                "state_known": bool(raw_state),
                "status_ring": status_ring,
                "view": s_view,
                "aspect": s_view,
                "ar": s.get("photo_ar"),
                "small": s_small,
                "large": s_large,
                "crop_small": s_small,
                "crop_large": s_large,
                "is_target": is_tgt,
                "is_mine": is_pick,
                "is_picked": is_pick,
                "is_flagged": is_flag,
                "is_not_visible": is_nv,
                "is_missed": is_miss,
                "consensus_not_visible": idx in cons_nv_slots,
                "consensus_pin": slot_cons.get(s_bid),
                "extra_photos": extras_map.get(str(idx), []),
            })
        if none_match:
            picked_label = "None of the visible beetles match"
        elif picked_parts:
            picked_label = ", ".join(picked_parts)

        visible_targets = target_set - nv_set - flagged_set - cons_nv_slots
        right_picks = picked_set & target_set
        wrong_picks = picked_set - target_set

        def _slot_species_names(slot_indices):
            names = []
            for s_idx in slot_indices:
                if 0 <= s_idx < len(slots) and isinstance(slots[s_idx], dict):
                    nm = (slots[s_idx].get("species_name") or "").strip()
                    if nm:
                        names.append(nm)
            return names

        def _slot_species_items(slot_indices):
            items = []
            for s_idx in slot_indices:
                if 0 <= s_idx < len(match_photos):
                    mp = match_photos[s_idx]
                    nm = (mp.get("species_name") or "").strip()
                    if nm:
                        items.append({"name": nm, "url": mp.get("species_url") or ""})
            return items

        match_summary = {
            "picked_count": len(picked_slots_list),
            "target_count": len(target_slots),
            "matched_count": len(right_picks),
            "wrong_count": len(wrong_picks),
            "not_visible_count": len(visible_nv_list),
            "none_match": bool(none_match),
            "target_names": _slot_species_names(target_slots),
            "picked_names": _slot_species_names(picked_slots_list),
            "not_visible_names": _slot_species_names(visible_nv_list),
            "target_items": _slot_species_items(target_slots),
            "picked_items": _slot_species_items(picked_slots_list),
            "not_visible_items": _slot_species_items(visible_nv_list),
        }
        if none_match:
            if not visible_targets:
                verdict = "open"
                verdict_text = "Recorded \u00b7 No visible matches"
                if row.right is True:
                    agreement_score = 1.0
                    verdict_color = game_agreement.VIBRANT_GREEN
                else:
                    p_agree, p_disagree = scores.peer_agreement_for_row(row, for_points=False)
                    agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
                    verdict_color = game_agreement.gradient_color(agreement_score)
            else:
                verdict = "wrong"
                agreement_score = 0.0
                verdict_color = game_agreement.VIBRANT_RED
                n_vis = len(visible_targets)
                verdict_text = (
                    f"Not quite \u00b7 {n_vis} visible {'beetle' if n_vis == 1 else 'beetles'} matched"
                )
        elif not wrong_picks and right_picks:
            members_n = len(visible_targets | right_picks)
            agreement_score = game_agreement.grid_f1_score(len(right_picks), members_n, 0)
            verdict_color = game_agreement.grid_verdict_color(len(right_picks), members_n, 0)
            if len(right_picks) >= len(visible_targets):
                verdict = "right"
                if len(right_picks) == 1:
                    verdict_text = "Correct"
                else:
                    verdict_text = f"Correct \u00b7 All {len(right_picks)} matched"
            else:
                verdict = "partly"
                verdict_text = (
                    f"Partly correct \u00b7 {len(right_picks)} of {len(visible_targets)} matched"
                )
        elif right_picks and wrong_picks:
            verdict = "wrong" if (row.points or 0.0) <= 0.0 else "partly"
            members_n = len(visible_targets | right_picks)
            agreement_score = game_agreement.grid_f1_score(len(right_picks), members_n, len(wrong_picks))
            verdict_color = game_agreement.grid_verdict_color(len(right_picks), members_n, len(wrong_picks))
            lead = "Not quite" if verdict == "wrong" else "Partly correct"
            verdict_text = (
                f"{lead} \u00b7 {len(right_picks)} matched, {len(wrong_picks)} did not"
            )
        else:
            verdict = "wrong"
            agreement_score = 0.0
            verdict_color = game_agreement.VIBRANT_RED
            verdict_text = (
                "Not quite \u00b7 Compare the matching beetle"
                if len(target_set) == 1
                else "Not quite \u00b7 Compare the matching beetles"
            )
    else:
        is_pin_only = shown.get("mode") == "pin"
        is_pin_review = shown.get("mode") == "pin_review"
        bid = row.beetle_id or shown.get("beetle_id")
        extras_map = {}
        parsed_bid = _parse_uuid(bid)
        roi = Beetles.objects.select_related("taxon").filter(pk=parsed_bid).first() if parsed_bid else None
        fallback_taxon = Taxon.objects.filter(valid_species_id=sp_id).first() if (sp_id and (roi is None or roi.taxon is None)) else None
        taxonomy = game_taxonomy.roi_taxonomy(
            roi,
            player_id=row.player_id,
            fallback_taxon=fallback_taxon,
            species_url=species_url,
            anchor="#kg-traits",
        )
        photo = {
            "small": _crop_url(row.pk, 0, "small", shown.get("crop_v", "")),
            "large": _crop_url(row.pk, 0, "large", shown.get("crop_v", "")),
            "view": shown.get("aspect", ""),
            "ar": shown.get("photo_ar"),
            "extra_photos": [],
        }
        if row.choice == Choice.NOT_VISIBLE:
            picked_label = "Not visible in this photo"
            if row.right is True:
                verdict = "right"
                verdict_text = "Correct \u00b7 Consensus agrees not visible"
            elif row.right is False:
                verdict = "wrong"
                verdict_text = "Not quite \u00b7 Consensus shows it here"
            else:
                verdict = "open"
                verdict_text = "Submitted for review"
        elif is_pin_review and row.choice == Choice.MATCH:
            rev_slots = rules.parse_review_slot_picks(shown.get("chosen_slots"))
            if not rev_slots and shown.get("chosen_slot") is not None:
                rev_slots = rules.parse_review_slot_picks(shown.get("chosen_slot"))
            if not rev_slots:
                rev_slots = rules.parse_review_slot_picks(row.picked)
            if len(rev_slots) == 1:
                picked_label = f"Location {rev_slots[0] + 1}"
            elif len(rev_slots) == 2:
                picked_label = f"Locations {rev_slots[0] + 1} and {rev_slots[1] + 1}"
            elif len(rev_slots) > 2:
                picked_label = "Locations " + ", ".join(str(s + 1) for s in rev_slots)
            else:
                picked_label = f"Selected {body_part_display}"
            if row.pin_hit is True:
                verdict = "right"
                verdict_text = "Correct \u00b7 Closest location matched"
            elif row.pin_hit is False:
                verdict = "wrong"
                verdict_text = "Not quite \u00b7 Another location was closer"
            else:
                verdict = "open"
                verdict_text = "Submitted for review"
        elif row.pin_check and row.pin_hit is False:
            picked_label = f"Pinned {body_part_display}" if is_pin_only else (row.picked or recorded_state)
            verdict = "wrong"
            verdict_text = "Not quite \u00b7 Pin missed"
        elif row.choice == Choice.MATCH:
            if is_pin_only:
                picked_label = f"Pinned {body_part_display}"
                if row.pin_hit is True:
                    verdict = "right"
                    verdict_text = "Correct \u00b7 Pin on target"
                else:
                    verdict = "open"
                    verdict_text = "Submitted for review"
            else:
                picked_label = row.picked or recorded_state
                verdict = "right"
                if row.pin_hit is True:
                    verdict_text = "Correct \u00b7 Pin on target and trait matched"
                else:
                    verdict_text = "Correct \u00b7 Matches recorded state"
        elif row.choice == Choice.MISMATCH:
            picked_label = "Does not match" if row.picked in ("no", "none", "") else row.picked
            if row.right is False:
                verdict = "wrong"
                verdict_text = "Not quite \u00b7 Settled in the literature"
            else:
                verdict = "mismatch"
                verdict_text = "Submitted for review"
        elif row.choice == Choice.WRONG_OPT:
            picked_label = row.picked
            verdict = "wrong"
            verdict_text = "Not quite \u00b7 Compare the recorded state"
        else:
            verdict = "open"
            verdict_text = "Skipped"

        if row.choice != Choice.SKIP:
            if consensus_pin is not None and row.pin_hit is not None and row.choice != Choice.NOT_VISIBLE:
                verdict_color = game_agreement.morph_pin_truth_color(
                    row.pin_x,
                    row.pin_y,
                    consensus_pin["x"],
                    consensus_pin["y"],
                    radius,
                    row.pin_hit,
                )
                agreement_score = 1.0 if row.pin_hit else 0.0
            elif verdict in ("right", "not_visible_agreed"):
                agreement_score = 1.0
                verdict_color = game_agreement.VIBRANT_GREEN
            elif verdict in ("wrong", "pin_missed") or (row.choice == Choice.NOT_VISIBLE and row.right is False):
                agreement_score = 0.0
                verdict_color = game_agreement.VIBRANT_RED
            else:
                p_agree, p_disagree = scores.peer_agreement_for_row(row, for_points=False)
                agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
                verdict_color = game_agreement.gradient_color(agreement_score)

    is_pin_only_row = bool(row.format == Format.CHECK_PHOTO and shown.get("mode") == "pin")
    is_pin_review_row = bool(row.format == Format.CHECK_PHOTO and shown.get("mode") == "pin_review")
    chosen_review_slot = None
    chosen_review_slots = []
    result_review_pins = []
    if is_pin_review_row:
        if row.choice != Choice.NOT_VISIBLE:
            chosen_review_slots = rules.parse_review_slot_picks(shown.get("chosen_slots"))
            if not chosen_review_slots and shown.get("chosen_slot") is not None:
                chosen_review_slots = rules.parse_review_slot_picks(shown.get("chosen_slot"))
            if not chosen_review_slots and row.choice == Choice.MATCH:
                chosen_review_slots = rules.parse_review_slot_picks(row.picked)
            if chosen_review_slots:
                chosen_review_slot = chosen_review_slots[0]
        chosen_slots_set = set(chosen_review_slots)
        raw_rev = [
            p for p in (shown.get("review_pins") or ())
            if isinstance(p, dict) and p.get("x") is not None and p.get("y") is not None
        ]
        settled_xy = bool(
            cons is not None and cons.settled and not cons.not_visible and cons.x is not None and cons.y is not None
        )
        target_slots_set = set()
        if settled_xy and raw_rev:
            cx, cy = float(cons.x), float(cons.y)
            pin_dists = []
            for idx, p in enumerate(raw_rev):
                sl = int(p["slot"]) if p.get("slot") is not None else idx
                px, py = float(p["x"]), float(p["y"])
                d = math.hypot(px - cx, py - cy)
                pin_dists.append((d, sl, rules.pin_within_radius(px, py, cx, cy, row.body_part, row.body_region)))
            in_rad = {sl for _, sl, ok in pin_dists if ok}
            if in_rad:
                target_slots_set = in_rad
            else:
                min_d = min(d for d, _, _ in pin_dists)
                target_slots_set = {sl for d, sl, _ in pin_dists if d <= min_d + 1e-4}
        for idx, p in enumerate(raw_rev):
            sl = int(p["slot"]) if p.get("slot") is not None else idx
            is_chosen = sl in chosen_slots_set
            is_target = sl in target_slots_set
            result_review_pins.append({
                "slot": sl,
                "label": str(p.get("label") or (sl + 1)),
                "x": float(p["x"]),
                "y": float(p["y"]),
                "is_chosen": is_chosen,
                "is_target": is_target,
                "is_hit": (is_target if settled_xy else None) if is_chosen else None,
            })
        if row.choice == Choice.MATCH and row.pin_hit is True and len(chosen_review_slots) > 1 and settled_xy:
            hit_count = sum(1 for sl in chosen_review_slots if sl in target_slots_set)
            if hit_count >= len(chosen_review_slots):
                verdict_text = "Correct \u00b7 Both locations matched"
                agreement_score = 1.0
                verdict_color = game_agreement.VIBRANT_GREEN
            elif hit_count > 0:
                verdict = "partly"
                verdict_text = f"Partly correct \u00b7 {hit_count} of {len(chosen_review_slots)} locations matched"
                miss_count = len(chosen_review_slots) - hit_count
                agreement_score = game_agreement.grid_f1_score(hit_count, max(1, hit_count), miss_count)
                verdict_color = game_agreement.gradient_color(agreement_score)

    result_terms = (
        _question_terms(body_part_display)
        if (is_pin_only_row or is_pin_review_row)
        else _question_terms(body_part_display, char_label, recorded=recorded_state)
    )
    has_fact = bool(row.fact_id) and KnowledgeFact.objects.filter(pk=row.fact_id, in_release=True).exists()
    _, share, _ = scores.guard()
    consensus_is_community = bool(
        cons is not None and cons.settled and not cons.curator_verified
        and row.format == Format.CHECK_PHOTO
        and (row.pin_hit is True or (row.choice == Choice.NOT_VISIBLE and row.right is True))
    )

    if row.format == Format.MATCH_BEETLE:
        taxonomy_by_slot = {str(p["slot"]): p["taxonomy"] for p in match_photos if p.get("taxonomy")}
        map_overlay_status = ""
        map_overlay_source = ""
        map_overlay_known = False
    else:
        taxonomy_by_slot = {"0": taxonomy} if taxonomy else {}
        if consensus_pin and consensus_pin.get("curator_verified"):
            map_overlay_status = "Curator"
            map_overlay_source = "truth"
            map_overlay_known = True
        elif consensus_pin:
            map_overlay_status = "Consensus"
            map_overlay_source = "players"
            map_overlay_known = True
        elif consensus_not_visible:
            map_overlay_status = "Not visible"
            map_overlay_source = "truth" if (cons and cons.curator_verified) else "players"
            map_overlay_known = True
        elif not is_pin_only_row and not is_pin_review_row and recorded_state:
            map_overlay_status = recorded_state
            map_overlay_source = "truth"
            map_overlay_known = True
        else:
            map_overlay_status = "Unknown"
            map_overlay_source = "unknown"
            map_overlay_known = False

    return {
        "row": row,
        "answer_id": row.pk,
        "question": question(row, info=info, _extras_map=extras_map),
        "format": row.format,
        "mode_label": rules.MODE_LABELS.get(row.format, ""),
        "extra_photos": extras_map.get("0", []),
        "extra_photos_by_slot": extras_map,
        "is_pin_only": is_pin_only_row,
        "is_pin_review": is_pin_review_row,
        "review_pins": result_review_pins,
        "chosen_slot": chosen_review_slot,
        "chosen_slots": chosen_review_slots,
        "terms": result_terms,
        "verdict": verdict,
        "verdict_text": verdict_text,
        "agreement_score": agreement_score,
        "verdict_color": verdict_color,
        "points": row.points,
        "species_id": sp_id,
        "species_name": species_name,
        "species_url": species_url,
        "taxonomy": taxonomy,
        "taxonomy_by_slot": taxonomy_by_slot,
        "map_overlay_status": map_overlay_status,
        "map_overlay_source": map_overlay_source,
        "map_overlay_known": map_overlay_known,
        "consensus_is_community": consensus_is_community,
        "body_part": body_part_display,
        "body_part_display": body_part_display,
        "part_article": rules.indefinite_article(body_part_display),
        "body_part_key": row.body_part,
        "character_label": char_label,
        "trait_title": trait_title,
        "recorded_state": recorded_state,
        "picked_label": picked_label,
        "user_pin": user_pin,
        "consensus_pin": consensus_pin,
        "consensus_not_visible": consensus_not_visible,
        "community_pins": community_pins,
        "community_pin_count": community_pin_count,
        "pin_hit": row.pin_hit,
        "radius": radius,
        "photo": photo,
        "crop_small": photo.get("small", ""),
        "crop_large": photo.get("large", ""),
        "photos": match_photos,
        "match_photos": match_photos,
        "match_summary": match_summary,
        "grid_size": grid_size,
        "sent": row.flag == Flag.SENT,
        "held": row.flag == Flag.HELD,
        "paid": row.paid,
        "bonus": rules.scale_part_points(scores.consensus_bonus(), radius),
        "needs": f"{share:.0%}",
        "can_flag": bool(has_fact and row.paid and row.flag != Flag.SENT),
        "flag_fact_text": (
            f"{species_name} \u00b7 {trait_title}" if species_name and trait_title else (trait_title or species_name)
        ),
        "flag_reasons": knowledge_people.REASONS,
        "reasons": KnowledgeVote.Reason.choices,
        "reason": KnowledgeVote.Reason.DOUBTFUL if row.choice == Choice.MISMATCH else "",
    }


def _stat_line(row):
    shown = row.shown or {}
    body_part_display = shown.get("body_part_display") or row.body_part
    char_label = shown.get("character_label", "")
    recorded = shown.get("recorded_state", "")
    sex = shown.get("sex", "")
    moved = row.choice in rules.JUDGED and row.points_first is not None and round(row.points_first, 2) != round(row.points, 2)
    is_pin_only_row = scores.is_pin_only(row)
    is_pin_review_row = scores.is_pin_review(row)
    if row.choice == Choice.SKIP:
        verdict = "skipped"
    elif row.choice == Choice.NOT_VISIBLE:
        verdict = "not visible"
    elif row.pin_check and row.pin_hit is False:
        verdict = "not quite" if is_pin_review_row else "pin missed"
    elif row.right is True:
        verdict = "right"
    elif row.right is False:
        verdict = "not quite"
    elif row.choice == Choice.MISMATCH:
        verdict = "flagged" if row.flag == Flag.SENT else "mismatch"
    else:
        verdict = "recorded"
    if is_pin_review_row and row.choice == Choice.MATCH:
        choice_label = "Location matched" if row.pin_hit is True else ("Location missed" if row.pin_hit is False else "Location selected")
    elif is_pin_only_row and row.choice == Choice.MATCH:
        choice_label = "Pin on target" if row.pin_hit is True else ("Pin missed" if row.pin_hit is False else "Pin recorded")
    elif row.format == Format.MATCH_BEETLE and (shown.get("none_match") or row.picked == "none_match"):
        choice_label = "None of the visible beetles match"
    else:
        choice_label = dict(Choice.choices).get(row.choice, row.choice)
    hide_trait = is_pin_only_row or is_pin_review_row
    return {
        "id": row.pk,
        "format": row.format,
        "species_name": shown.get("species_name", ""),
        "name": shown.get("species_name", ""),
        "body_part": body_part_display,
        "character_label": "" if hide_trait else char_label,
        "recorded_state": "" if hide_trait else recorded,
        "trait_title": body_part_display if hide_trait else _trait_title(body_part_display, char_label, recorded, sex, include_state=True),
        "choice": row.choice,
        "choice_label": choice_label,
        "verdict": verdict,
        "judged": row.choice in rules.JUDGED,
        "right": row.right,
        "pin_hit": row.pin_hit,
        "paid": row.paid,
        "held": row.flag == Flag.HELD,
        "points": row.points,
        "first": row.points_first if moved else None,
    }


def player_stats(player, last=10):
    """Player totals, reliability, proven-annotator progress, and recent Morphology answers."""
    mp = MorphGamePlayer.objects.filter(pk=player.pk).first() or MorphGamePlayer(player=player)
    answered = MorphGameAnswer.objects.filter(player=player).exclude(choice="")
    right_count = answered.filter(right=True).count()
    least, _ = scores.trust()
    recent_checks = scores.latest_checks(player)
    _, share, grace = scores.guard()
    recent_lines = [_stat_line(r) for r in answered.order_by("-answered_at", "-pk")[:last]]
    stats_dict = {
        "answers": mp.answers,
        "pins": mp.pins,
        "right": right_count,
        "checks": mp.checks,
        "checks_right": mp.checks_right,
        "points": mp.points,
        "proven": mp.proven,
        "recent": recent_lines,
    }
    return {
        "stats": stats_dict,
        "player_stats": mp,
        "answers": answered.count(),
        "pins": mp.pins,
        "right": right_count,
        "points": mp.points,
        "least": least,
        "recent": len(recent_checks),
        "recent_right": sum(1 for x in recent_checks if x),
        "recent_checks": len(recent_checks),
        "recent_checks_right": sum(1 for x in recent_checks if x),
        "reliable": rules.reliable(recent_checks, grace, share),
        "needs": f"{share:.0%}",
        "last": recent_lines,
    }


# --- Scientific Export & Taxonomy Browser Pins ---------------------------------------------------------------------------

EXPORT_FIELDS = [
    "beetle_id",
    "image_asset_id",
    "species_id",
    "scientific_name",
    "body_part",
    "body_region",
    "pin_x_roi",
    "pin_y_roi",
    "bbox_x",
    "bbox_y",
    "bbox_w",
    "bbox_h",
    "pin_x_image",
    "pin_y_image",
    "spread",
    "not_visible",
    "n_pins",
    "n_not_visible",
    "curator_verified",
    "settled",
    "traits",
]


def export_rows():
    """
    Yield one dict per settled MorphPartConsensus row joined with specimen bbox, image asset ID,
    whole-image coordinates, scientific name, and KG morphology traits for that body part.
    """
    rows = list(
        MorphPartConsensus.objects.filter(settled=True).order_by("subject", "beetle_id", "body_part")
    )
    if not rows:
        return

    valid_beetle_ids = [uid for uid in (_parse_uuid(r.beetle_id) for r in rows) if uid is not None]
    beetles_map = (
        {
            str(b.id): b
            for b in Beetles.objects.filter(pk__in=valid_beetle_ids).select_related("image_asset", "taxon")
        }
        if valid_beetle_ids
        else {}
    )
    subjects = sorted({r.subject for r in rows if r.subject})
    species_ids = [s.partition(":")[2] for s in subjects if s.startswith("species:")]
    taxa_names = dict(Taxon.objects.filter(valid_species_id__in=species_ids).values_list("valid_species_id", "scientific_name"))

    traits_map = defaultdict(list)
    if subjects:
        for f in _visible_trait_facts(subjects=subjects):
            bp = _fact_body_part(f)
            desc = f"{f.aspect}: {f.label}" if f.aspect else f.label
            if f.sex:
                desc = f"{desc} ({f.sex})"
            if desc not in traits_map[(f.subject, bp)]:
                traits_map[(f.subject, bp)].append(desc)

    for c in rows:
        b = beetles_map.get(c.beetle_id)
        sp_id = (
            c.subject.partition(":")[2]
            if c.subject.startswith("species:")
            else (b.depicts_valid_name_id if b else "")
        )
        sci_name = (b.taxon.scientific_name if b and b.taxon else "") or taxa_names.get(sp_id, "")
        bx = b.bbox_x if b else None
        by = b.bbox_y if b else None
        bw = b.bbox_width if b else None
        bh = b.bbox_height if b else None
        img_x, img_y = (None, None) if c.not_visible else rules.roi_to_image(c.x, c.y, bx, by, bw, bh)
        yield {
            "beetle_id": c.beetle_id,
            "image_asset_id": str(b.image_asset_id) if b and b.image_asset_id else "",
            "species_id": sp_id or "",
            "scientific_name": sci_name or "",
            "body_part": c.body_part,
            "body_region": c.body_region,
            "pin_x_roi": None if c.not_visible else c.x,
            "pin_y_roi": None if c.not_visible else c.y,
            "bbox_x": bx,
            "bbox_y": by,
            "bbox_w": bw,
            "bbox_h": bh,
            "pin_x_image": img_x,
            "pin_y_image": img_y,
            "spread": c.spread,
            "not_visible": c.not_visible,
            "n_pins": c.n_pins,
            "n_not_visible": c.n_not_visible,
            "curator_verified": c.curator_verified,
            "settled": c.settled,
            "traits": traits_map.get((c.subject, c.body_part), []),
        }


def export_summary(user=None):
    """Summary counts for the Taxonomy -> Data Morphology Annotations card."""
    agg = MorphPartConsensus.objects.filter(settled=True).aggregate(
        total=Count("id"),
        curator=Count("id", filter=Q(curator_verified=True)),
        consensus=Count("id", filter=Q(curator_verified=False)),
        species=Count("subject", distinct=True),
    )
    return {
        "total": agg["total"] or 0,
        "consensus": agg["consensus"] or 0,
        "curator": agg["curator"] or 0,
        "species": agg["species"] or 0,
    }


def species_pins(species_id, beetle_id):
    """
    Settled visible landmark pins on a species' lead specimen photo, joined with that species' KG
    morphology traits for each pinned body part (for taxon_glance.html interactive overlay).
    """
    if not species_id or not beetle_id:
        return []
    pins = list(
        MorphPartConsensus.objects.filter(
            beetle_id=str(beetle_id),
            settled=True,
            not_visible=False,
            x__isnull=False,
            y__isnull=False,
        ).order_by("body_part")
    )
    if not pins:
        return []

    subject = f"species:{species_id}"
    traits_by_part = defaultdict(list)
    part_display = {}
    for f in _visible_trait_facts(subjects=[subject]):
        bp = _fact_body_part(f)
        part_display.setdefault(bp, (f.group or bp).strip())
        traits_by_part[bp].append({
            "fact_id": f.fact_id,
            "aspect": f.aspect,
            "label": f.label,
            "sex": f.sex,
        })

    out = []
    for c in pins:
        label = part_display.get(c.body_part) or c.body_part.capitalize()
        out.append({
            "body_part": c.body_part,
            "label": label,
            "body_region": c.body_region,
            "x": c.x,
            "y": c.y,
            "spread": c.spread,
            "n_pins": c.n_pins,
            "curator_verified": c.curator_verified,
            "traits": traits_by_part.get(c.body_part, []),
        })
    return out
