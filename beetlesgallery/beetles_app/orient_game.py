"""
Orientation game engine: beginner-friendly view-angle classification for beetle ROIs.

Works on all boxed specimen ROIs (no KG facts or species validation required) so newcomers can
immediately help label unlabeled specimen orientations while calibrating on known-orientation checks.
"""
import random
import uuid

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone

from . import game, game_agreement, game_crops, game_difficulty, game_feedback, game_levels, game_taxonomy, orient_game_scores
from . import orient_game_rules as rules
from . import roi_reports
from .knowledge_people import Refused
from .models import Beetles, OrientGameAnswer, OrientGamePlayer, OrientReview, PlayerSkill
from .templatetags.beetle_tags import format_points_pts

AVAIL_CACHE_KEY = "orient_game:available:v1"
AVAIL_CACHE_SECONDS = 300
MAX_RESPONSE_SECONDS = 3600

# Report reasons allowed from the Orientation photo stage (canonical blind-play set from roi_reports.py)
REPORT_REASONS = roi_reports.ROI_REPORT_REASONS_PHOTO_ONLY
_REPORT_REASON_KEYS = frozenset(k for k, _, _ in REPORT_REASONS)


class Gone(Exception):
    """Raised when a pending Orientation question row is missing or no longer playable."""


class Locked(Exception):
    """Raised when a player requests an Orientation feature gated on an unowned perk."""


def playable_orient_rois():
    """
    All live, non-deleted boxed beetle ROIs with a live image file and no open GameReport.
    Known specimen-label and non-beetle ROIs are excluded; players use Flag to report any
    non-beetle photo they encounter.
    """
    return (
        Beetles.objects.filter(
            is_deleted=False,
            bbox_x__isnull=False,
            bbox_y__isnull=False,
            bbox_width__gt=0,
            bbox_height__gt=0,
            image_asset__isnull=False,
            image_asset__is_deleted=False,
        )
        .exclude(image_asset__image_file="")
        .exclude(image_asset__image_file__isnull=True)
        .exclude(game.LABEL_PHOTO)
        .exclude(aspect__icontains="not a beetle")
        .exclude(aspect__icontains="not_a_beetle")
        .filter(~game.reported())
    )


def clear_cache():
    cache.delete(AVAIL_CACHE_KEY)


def available():
    """True whenever at least one live, non-reported boxed ROI exists."""
    cached = cache.get(AVAIL_CACHE_KEY)
    if cached is not None:
        return bool(cached)
    ok = playable_orient_rois().exists()
    cache.set(AVAIL_CACHE_KEY, ok, AVAIL_CACHE_SECONDS)
    return ok


def is_beginner_for_orientation(player, info=None, proven=None, has_proven_skill=None):
    """
    True while the player is still a beginner: below Level 4, not yet proven in Orientation,
    and not yet proven in any taxonomic rank (PlayerSkill). Once skilled or expert, Orientation
    phases out of All modes while remaining accessible anytime from the Orientation tab.
    """
    if player is None or not getattr(player, "is_authenticated", False):
        return False
    if info is None:
        info = game_levels.for_player(player)
    if info.get("level", 1) >= rules.BEGINNER_MAX_LEVEL:
        return False
    is_orient_proven = (
        OrientGamePlayer.objects.filter(pk=player.pk, proven=True).exists()
        if proven is None
        else bool(proven)
    )
    if is_orient_proven:
        return False
    is_skill_proven = (
        PlayerSkill.objects.filter(player=player, proven=True).exists()
        if has_proven_skill is None
        else bool(has_proven_skill)
    )
    if is_skill_proven:
        return False
    return True


def include_in_all_modes(player, info=None, is_available=None, proven=None, has_proven_skill=None):
    """Whether Orientation is active in All modes for this player (beginner-only)."""
    avail = available() if is_available is None else bool(is_available)
    return avail and is_beginner_for_orientation(
        player, info=info, proven=proven, has_proven_skill=has_proven_skill
    )


def _sample_from_qs(qs, limit=40):
    """Fast random-ish sample of up to ``limit`` Beetles rows using a UUID pivot."""
    pivot = uuid.uuid4()
    rows = list(qs.filter(id__gte=pivot).order_by("id")[:limit])
    if len(rows) < limit:
        rows += list(qs.filter(id__lt=pivot).order_by("id")[: limit - len(rows)])
    random.shuffle(rows)
    return rows


def _unseen_filter(player, exclude_ids=None):
    """Filter playable_orient_rois to ROIs this player has not answered yet using ~Exists (no giant NOT IN)."""
    seen_sq = OrientGameAnswer.objects.filter(player=player, beetle_id=OuterRef("pk")).exclude(choice="")
    qs = playable_orient_rois().filter(~Exists(seen_sq))
    if exclude_ids:
        qs = qs.exclude(id__in=list(exclude_ids))
    return qs


def _latest_review_decision_subquery():
    return Subquery(
        OrientReview.objects.filter(roi_id=OuterRef("pk")).order_by("-reviewed_at").values("decision")[:1]
    )


def _pick_gold_check(player, exclude_ids=None, target_difficulty=None):
    """
    Pick one unseen ROI with a recognized canonical ``aspect`` for a gold check,
    preferring validated ROIs or ROIs whose *latest* OrientReview is ACCEPTED
    (reverted/dismissed ROIs are never treated as gold-checked), weighted toward
    ``target_difficulty`` when provided.
    Returns ``(roi, canonical_aspect)`` or ``None``.
    """
    base = (
        _unseen_filter(player, exclude_ids=exclude_ids)
        .exclude(Q(aspect__isnull=True) | Q(aspect=""))
        .annotate(latest_orient_decision=_latest_review_decision_subquery())
        .filter(Q(latest_orient_decision__isnull=True) | ~Q(latest_orient_decision=OrientReview.Decision.DISMISSED))
    )
    preferred = base.filter(
        Q(bbox_is_validated=True) | Q(latest_orient_decision=OrientReview.Decision.ACCEPTED)
    )
    for qs in (preferred, base):
        valid = []
        for roi in _sample_from_qs(qs.select_related("image_asset", "taxon"), limit=40):
            canon = rules.canonical_orientation(roi.aspect)
            if canon and rules.is_propagatable(canon) and canon not in rules.NON_BEETLE_KEYS:
                valid.append((roi, canon))
        if valid:
            if target_difficulty is not None and len(valid) > 1:
                return game_difficulty.pick_by_difficulty(
                    valid,
                    target_difficulty,
                    roi_id_fn=lambda item: item[0].id,
                )
            return valid[0]
    return None


def _pick_unlabeled(player, exclude_ids=None, target_difficulty=None):
    """
    Pick one unseen unlabeled ROI (blank/unrecognized ``aspect`` and no OrientReview),
    prioritizing ROIs that already have 1-4 propagatable answers so community consensus converges quickly,
    and weighting specimen choice toward ``target_difficulty`` (easier photos for beginners, harder
    RoiDifficulty photos for experienced/proven players).
    Returns ``(roi, kind, expected)`` or ``None``.
    """
    reviewed_sq = OrientReview.objects.filter(roi_id=OuterRef("pk"))
    base = _unseen_filter(player, exclude_ids=exclude_ids).filter(~Exists(reviewed_sq))

    def _choose_roi(rois):
        if not rois:
            return None
        if target_difficulty is not None and len(rois) > 1:
            return game_difficulty.pick_by_difficulty(rois, target_difficulty, roi_id_fn=lambda r: r.id)
        return random.choice(rois)

    # 1. Prioritize ROIs that already have 1-4 concrete (non-unclear) answers so they reach consensus fast
    in_progress_ids = list(
        OrientGameAnswer.objects.filter(
            choice__in=rules.PROPAGATABLE_ORIENTATIONS,
            beetle_id__in=base.values("id"),
        )
        .values("beetle_id")
        .annotate(n=Count("player_id", distinct=True))
        .filter(n__gte=1, n__lte=4)
        .order_by("-n")
        .values_list("beetle_id", flat=True)[:30]
    )
    if in_progress_ids:
        verdicts = orient_game_scores._verdicts_for_rois(in_progress_ids)
        rois_map = {
            r.id: r
            for r in Beetles.objects.filter(id__in=in_progress_ids).select_related("image_asset", "taxon")
            if not rules.canonical_orientation(r.aspect)
        }
        unsettled = [rid for rid in in_progress_ids if rid in rois_map and not (verdicts.get(rid) and verdicts[rid].settled)]
        if unsettled:
            chosen = _choose_roi([rois_map[rid] for rid in unsettled[:15]])
            return chosen, OrientGameAnswer.Kind.OPEN, ""
        settled = [
            rid for rid in in_progress_ids
            if rid in rois_map
            and verdicts.get(rid)
            and verdicts[rid].settled
            and verdicts[rid].aspect not in rules.NON_BEETLE_KEYS
        ]
        if settled:
            chosen = _choose_roi([rois_map[rid] for rid in settled[:15]])
            return chosen, OrientGameAnswer.Kind.SETTLED, verdicts[chosen.id].aspect

    # 2. Fresh unlabeled ROIs (blank aspect first, then unrecognized free-text aspect)
    blank_qs = base.filter(Q(aspect__isnull=True) | Q(aspect="")).select_related("image_asset", "taxon")
    sample = _sample_from_qs(blank_qs, limit=25)
    if sample:
        chosen = _choose_roi(sample)
        return chosen, OrientGameAnswer.Kind.OPEN, ""

    unrecognized = [
        roi
        for roi in _sample_from_qs(base.select_related("image_asset", "taxon"), limit=40)
        if not rules.canonical_orientation(roi.aspect)
    ]
    if unrecognized:
        chosen = _choose_roi(unrecognized)
        return chosen, OrientGameAnswer.Kind.OPEN, ""
    return None


def _prepare_crops(roi, info):
    roi_ids = [roi.id]
    if game.has_specimen_photos(info=info):
        roi_ids.extend(m.id for m in game.specimen_photos(roi))
    game_crops.prepare_rois_later(roi_ids)


def next_question(player, *, exclude_ids=None):
    """
    Return the player's next Orientation question (reusing any still-playable pending row first).
    Serialized per player with a row lock on OrientGamePlayer so two concurrent tabs never create
    duplicate pending rows or farm double points on the same beetle.
    Returns None when the player has answered every playable ROI.
    """
    OrientGamePlayer.objects.get_or_create(player=player)
    info = game_levels.for_player(player)

    with transaction.atomic():
        og = (
            OrientGamePlayer.objects.select_for_update()
            .only("player_id", "checks", "checks_right", "proven")
            .get(pk=player.pk)
        )
        pending = (
            OrientGameAnswer.objects.filter(player=player, choice="")
            .select_related("beetle__image_asset", "beetle__taxon")
            .order_by("created_at", "pk")
            .first()
        )
        if pending is not None:
            still_live = (
                pending.expected not in rules.NON_BEETLE_KEYS
                and playable_orient_rois().filter(pk=pending.beetle_id).exists()
            )
            if still_live and (not exclude_ids or pending.beetle_id not in exclude_ids):
                _prepare_crops(pending.beetle, info)
                return pending
            if not still_live:
                pending.delete()

        checks = og.checks
        accuracy = (og.checks_right / checks) if checks else None
        is_proven = bool(og.proven)
        is_reliable = rules.is_reliable(checks, og.checks_right)
        check_chance = game_difficulty.dynamic_check_ratio(
            checks,
            accuracy,
            is_proven=is_proven,
            is_reliable=is_reliable,
        )
        target_diff = game_difficulty.ecosystem_target_difficulty(
            player,
            mode="orient",
            level=info["level"],
            is_proven=is_proven,
            checks_done=checks,
            accuracy=accuracy,
        )

        extra_exclude = set(exclude_ids or ())
        for _ in range(3):
            want_check = random.random() < check_chance
            picked = None
            if want_check:
                gold = _pick_gold_check(player, exclude_ids=extra_exclude, target_difficulty=target_diff)
                if gold is not None:
                    picked = (gold[0], OrientGameAnswer.Kind.CHECK, gold[1])
            if picked is None:
                picked = _pick_unlabeled(player, exclude_ids=extra_exclude, target_difficulty=target_diff)
            if picked is None and not want_check:
                gold = _pick_gold_check(player, exclude_ids=extra_exclude, target_difficulty=target_diff)
                if gold is not None:
                    picked = (gold[0], OrientGameAnswer.Kind.CHECK, gold[1])
            if picked is None:
                return None

            roi, kind, expected = picked
            try:
                with transaction.atomic():
                    row = OrientGameAnswer.objects.create(
                        player=player,
                        beetle=roi,
                        kind=kind,
                        expected=expected,
                    )
                row.beetle = roi
                _prepare_crops(roi, info)
                game_crops.precut_later()
                return row
            except IntegrityError:
                existing = (
                    OrientGameAnswer.objects.filter(player=player, beetle=roi)
                    .select_related("beetle__image_asset", "beetle__taxon")
                    .first()
                )
                if existing is not None and not existing.choice:
                    return existing
                extra_exclude.add(roi.id)
        return None


def crop_url(row_id, roi, size, photo=0):
    """Owner-scoped crop URL for an Orientation question row (zero ROI UUID leakage)."""
    base = reverse("orient_game_crop", args=[row_id, size])
    version = game_crops.crop_key(roi)
    if photo:
        return f"{base}?photo={int(photo)}&v={version}"
    return f"{base}?v={version}"


def _extra_photos(row, roi, *, info=None):
    """
    Zero-leakage list of other single-beetle photos of the same specimen for ``row``,
    strictly gated on ``game_levels.SPECIMEN_PHOTOS``. Never exposes ROI UUIDs, species names,
    or the extra photos' recorded aspects.
    """
    if row is None or roi is None:
        return []
    if not game.has_specimen_photos(None if info is not None else row.player, info=info):
        return []
    others = game.specimen_photos(roi)
    if not others:
        return []
    return [
        {
            "photo": idx,
            "small": crop_url(row.pk, other, "small", photo=idx),
            "large": crop_url(row.pk, other, "large", photo=idx),
            "ar": game_crops.aspect(other),
        }
        for idx, other in enumerate(others, start=1)
    ]


def question(row, *, info=None):
    """
    Zero-leakage question payload for the browser.
    Never exposes expected orientation, question kind, beetle UUID, or species name before answering.
    """
    if row is None:
        return None
    roi = row.beetle
    payload = {
        "id": row.pk,
        "crop_small": crop_url(row.pk, roi, "small"),
        "crop_large": crop_url(row.pk, roi, "large"),
        "aspect_ratio": game_crops.aspect(roi),
        "choices": [
            {
                "key": key,
                "label": label,
                "hint": hint,
                "shortcut": str(idx + 1),
            }
            for idx, (key, label, hint) in enumerate(rules.ORIENTATIONS)
        ],
    }
    extras = _extra_photos(row, roi, info=info)
    if extras:
        payload["extra_photos"] = extras
    return payload


def _clean_seconds(raw):
    if raw in (None, ""):
        return None
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return None
    return max(0, min(MAX_RESPONSE_SECONDS, val))


def answer(player, row_id, choice, seconds=None):
    """
    Record one Orientation answer for ``player`` on pending row ``row_id``.
    Scores checks immediately using tunable GAME_POINTS_ORIENT_* values, settles open votes on
    consensus, triggers proven-expert auto-apply, and refreshes affected players once at the end.
    Returns ``(row, fresh)``.
    """
    clean_choice = rules.normalize_choice(choice)
    if not clean_choice or clean_choice not in rules.PLAYABLE_CHOICES:
        raise Refused("Unknown aspect choice.")

    pts_cfg = orient_game_scores.point_values()
    with transaction.atomic():
        row = (
            OrientGameAnswer.objects.select_for_update(of=("self",))
            .select_related("beetle__image_asset", "beetle__taxon")
            .filter(pk=row_id, player=player)
            .first()
        )
        if row is None:
            raise Gone("Unknown aspect question.")
        if row.choice:
            return row, False

        outcome = rules.score_answer(row.kind, row.expected, clean_choice, **pts_cfg)
        row.choice = clean_choice
        row.correct = outcome.correct
        row.points = outcome.points
        row.response_seconds = _clean_seconds(seconds)
        row.answered_at = timezone.now()
        row.save(update_fields=["choice", "correct", "points", "response_seconds", "answered_at"])

    if clean_choice in rules.JUDGED:
        touched = {player.pk}
        # Refresh this player's check/proven state once before evaluating consensus/auto-apply
        # only if this was a gold check that could flip reliability or proven status.
        if row.kind == OrientGameAnswer.Kind.CHECK and clean_choice != rules.UNCLEAR:
            orient_game_scores.count_again([player.pk])
        _, _, tp_settle = orient_game_scores._settle_roi_inner(row.beetle_id, pts_cfg=pts_cfg)
        touched |= tp_settle
        applied = orient_game_scores.auto_apply_expert_orientations([row.beetle_id], sync_players=False)
        if applied:
            _, _, tp_apply = orient_game_scores._settle_roi_inner(
                row.beetle_id,
                latest_decision=OrientReview.Decision.ACCEPTED,
                pts_cfg=pts_cfg,
            )
            touched |= tp_apply
        # Single consolidated count_again() for all touched players (eliminates 3x resync per click)
        if touched != {player.pk} or row.kind != OrientGameAnswer.Kind.CHECK or clean_choice == rules.UNCLEAR or applied:
            orient_game_scores.count_again(touched)
        if tp_settle or applied:
            from . import bulk_validate
            bulk_validate.bump_bulk_validate_cache()
        row = (
            OrientGameAnswer.objects.select_related("beetle__image_asset", "beetle__taxon")
            .get(pk=row.pk)
        )
    return row, True


def result(row, *, info=None):
    """Post-answer result payload shown to the player (never leaks before answering)."""
    roi = row.beetle
    extras = _extra_photos(row, roi, info=info)
    if row.choice == rules.SKIP:
        out = {
            "id": row.pk,
            "choice": row.choice,
            "choice_label": "Skipped",
            "expected": "",
            "expected_label": "",
            "kind": row.kind,
            "correct": None,
            "verdict": "skip",
            "overlap": 0.0,
            "agreement_score": None,
            "verdict_color": "",
            "headline": "Skipped",
            "detail": "No points lost.",
            "points": 0.0,
            "points_text": "0 pts",
            "species_name": "",
            "taxonomy": None,
            "consensus_source": "",
            "crop_small": crop_url(row.pk, roi, "small"),
            "crop_large": crop_url(row.pk, roi, "large"),
            "aspect_ratio": game_crops.aspect(roi),
        }
        if extras:
            out["extra_photos"] = extras
        return out

    choice_label = rules.orientation_label(row.choice)
    expected_key = row.expected or rules.canonical_orientation(roi.aspect)
    verdict_obj = orient_game_scores._verdicts_for_rois([row.beetle_id]).get(row.beetle_id)
    if not expected_key and verdict_obj and verdict_obj.settled:
        latest_dec = orient_game_scores._latest_review_decisions([row.beetle_id]).get(row.beetle_id)
        if latest_dec != OrientReview.Decision.DISMISSED:
            expected_key = verdict_obj.aspect
    expected_label = rules.orientation_label(expected_key)
    bonus = orient_game_scores.point_values()["consensus_bonus"]
    bonus_text = format_points_pts(bonus)

    verdict = rules.answer_verdict(row.choice, expected_key, row.kind)
    overlap = (
        round(rules.angle_overlap(row.choice, expected_key), 4)
        if expected_key and row.choice not in (rules.SKIP, rules.UNCLEAR)
        else 0.0
    )
    agreement_score = None
    verdict_color = ""
    if verdict == "right":
        agreement_score = 1.0
        verdict_color = game_agreement.VIBRANT_GREEN
    elif verdict == "partly":
        agreement_score = overlap
        verdict_color = rules.partly_verdict_color(overlap)
    elif verdict == "wrong":
        agreement_score = 0.0
        verdict_color = game_agreement.VIBRANT_RED
    elif verdict == "open":
        p_agree, p_disagree = orient_game_scores.peer_agreement_for_answer(
            row.beetle_id,
            row.player_id,
            row.choice,
            for_points=False,
        )
        agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
        verdict_color = game_agreement.gradient_color(agreement_score)

    if verdict == "unclear":
        headline = "Recorded · Unclear"
        detail = (
            f"Recorded aspect: {expected_label}. No points lost."
            if expected_label
            else "Recorded your note. No points lost."
        )
    elif verdict == "right":
        if row.kind == OrientGameAnswer.Kind.OPEN:
            headline = f"Correct · {choice_label}"
            detail = f"Your pick matches community consensus ({bonus_text} consensus bonus included)."
        else:
            headline = f"Correct · {choice_label}"
            detail = (
                "Matches the recorded non-beetle label."
                if expected_key in rules.NON_BEETLE_KEYS
                else f"Matches the recorded {expected_label.lower()} view."
            )
    elif verdict == "partly":
        c_views = rules.view_set(row.choice)
        t_views = rules.view_set(expected_key)
        if c_views and t_views:
            matched = len(c_views & t_views)
            total_views = len(c_views | t_views)
            headline = f"Partly correct · {matched} of {total_views} view{'s' if total_views != 1 else ''} matched"
        else:
            headline = "Partly correct"
        if row.kind == OrientGameAnswer.Kind.OPEN:
            detail = f"Partial overlap with community consensus ({expected_label}). Partial consensus bonus included."
        else:
            detail = f"Recorded as {expected_label}. Partial credit awarded for overlapping aspect."
    elif verdict == "wrong":
        headline = f"Not quite · {expected_label}"
        detail = f"You picked {choice_label}."
    else:
        headline = f"Recorded · {choice_label}"
        open_base = orient_game_scores.point_values()["open_vote"]
        has_early = (row.points or 0.0) > open_base + 1e-6
        if verdict_obj and verdict_obj.answers > 1:
            pct = round(verdict_obj.support * 100)
            if has_early:
                detail = (
                    f"{verdict_obj.answers} players have classified this photo so far "
                    f"({pct}% agree on {verdict_obj.label}). Includes early credit for agreement; "
                    f"full {bonus_text} bonus unlocks once consensus settles."
                )
            else:
                detail = (
                    f"{verdict_obj.answers} players have classified this photo so far "
                    f"({pct}% agree on {verdict_obj.label}). You earn a {bonus_text} bonus if consensus matches your pick."
                )
        else:
            detail = f"First vote on this photo. You earn a {bonus_text} bonus once other players agree with your pick."

    taxon = roi.taxon if roi else None
    taxonomy = None if expected_key in rules.NON_BEETLE_KEYS else game_taxonomy.roi_taxonomy(roi, player_id=row.player_id)
    species_name = (
        (taxonomy["species"] or taxonomy["genus"])
        if taxonomy
        else (taxon.scientific_name if (taxon and taxon.scientific_name) else "")
    )
    if row.kind == OrientGameAnswer.Kind.CHECK:
        consensus_source = "truth"
    elif expected_key or (verdict_obj and verdict_obj.answers > 1):
        consensus_source = "players"
    else:
        consensus_source = ""

    pts = round(float(row.points or 0.0), 2)
    pts_text = format_points_pts(pts)

    out = {
        "id": row.pk,
        "choice": row.choice,
        "choice_label": choice_label,
        "expected": expected_key,
        "expected_label": expected_label,
        "overlay_label": expected_label or "Unknown",
        "overlay_known": bool(expected_label),
        "kind": row.kind,
        "correct": row.correct,
        "verdict": verdict,
        "overlap": overlap,
        "agreement_score": agreement_score,
        "verdict_color": verdict_color,
        "headline": headline,
        "detail": detail,
        "points": pts,
        "points_text": pts_text,
        "species_name": species_name,
        "taxonomy": taxonomy,
        "consensus_source": consensus_source,
        "crop_small": crop_url(row.pk, roi, "small"),
        "crop_large": crop_url(row.pk, roi, "large"),
        "aspect_ratio": game_crops.aspect(roi),
    }
    if extras:
        out["extra_photos"] = extras
    return out


def report_image(player, row_id, reason, note="", photo=0):
    """
    Create an OPEN GameReport for the ROI shown in ``row_id`` (or its ``photo``-th extra specimen photo when
    ``photo > 0`` and ``SPECIMEN_PHOTOS`` is unlocked). Reporting the primary photo atomically determines whether
    the row was still pending and skips it; reporting an extra photo leaves the pending question in play.
    Returns ``(report, row, was_pending)``.
    """
    clean_reason = str(reason or "").strip().lower()
    if clean_reason not in _REPORT_REASON_KEYS:
        raise Refused("Please choose a reason.")
    photo_idx = game.parse_photo_index(photo)
    if photo_idx is None:
        raise Refused("Unknown photo.")
    clean_note = str(note or "").strip()[:1000]

    with transaction.atomic():
        row = (
            OrientGameAnswer.objects.select_for_update(of=("self",))
            .select_related("beetle__image_asset")
            .filter(pk=row_id, player=player)
            .first()
        )
        if row is None:
            raise Gone("Unknown aspect question.")
        target_roi = row.beetle
        if photo_idx > 0:
            if not game.has_specimen_photos(player):
                raise Locked("Other specimen photos are not unlocked yet.")
            others = game.specimen_photos(row.beetle)
            if photo_idx > len(others):
                raise Refused("Unknown photo.")
            target_roi = others[photo_idx - 1]
        was_pending = (photo_idx == 0) and (not bool(row.choice))
        report = game_feedback.create_report(player, target_roi, clean_reason, clean_note)
        if was_pending:
            row.choice = rules.SKIP
            row.correct = None
            row.points = 0.0
            row.answered_at = timezone.now()
            row.save(update_fields=["choice", "correct", "points", "answered_at"])
    clear_cache()
    return report, row, was_pending


def player_stats(player):
    """Compact player summary for Orientation UI, Game Home tile, and level header."""
    og = OrientGamePlayer.objects.filter(pk=player.pk).first()
    if og is None:
        return {
            "answers": 0,
            "checks": 0,
            "checks_right": 0,
            "settled_right": 0,
            "accuracy": None,
            "points": 0,
            "proven": False,
        }
    return {
        "answers": og.answers,
        "checks": og.checks,
        "checks_right": og.checks_right,
        "settled_right": og.settled_right,
        "accuracy": (og.checks_right / og.checks) if og.checks else None,
        "points": round(og.points),
        "proven": og.proven,
    }
