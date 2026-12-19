"""
Orientation game scoring, consensus proposals, retro-crediting, and proven-expert auto-apply.

All player totals and consensus verdicts are recomputed deterministically from OrientGameAnswer rows,
mirroring morph_game_scores.py and game_trust.auto_apply_expert_labels().
"""
from collections import defaultdict

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import game_agreement, orient_applied
from . import orient_game_rules as rules
from .game import game_setting
from .models import Beetles, OrientGameAnswer, OrientGamePlayer, OrientReview

JUDGED = rules.JUDGED
SCORED_FIELDS = ["correct", "points"]
PLAYER_FIELDS = ["answers", "checks", "checks_right", "settled_right", "points", "proven", "updated_at"]


def point_values():
    """Tunable Orientation point values via GAME_POINTS_ORIENT_* settings."""
    return {
        "check_correct": float(game_setting("GAME_POINTS_ORIENT_CHECK_RIGHT", rules.CHECK_CORRECT_POINTS)),
        "check_wrong": float(game_setting("GAME_POINTS_ORIENT_CHECK_WRONG", rules.CHECK_WRONG_POINTS)),
        "open_vote": float(game_setting("GAME_POINTS_ORIENT_OPEN", rules.OPEN_VOTE_POINTS)),
        "consensus_bonus": float(game_setting("GAME_POINTS_ORIENT_BONUS", rules.CONSENSUS_BONUS_POINTS)),
    }


def proven_thresholds():
    """(min_checks, min_accuracy) needed for OrientGamePlayer.proven."""
    return (
        int(game_setting("GAME_ORIENT_PROVEN_MIN_CHECKS", rules.PROVEN_MIN_CHECKS)),
        float(game_setting("GAME_ORIENT_PROVEN_ACCURACY", rules.PROVEN_ACCURACY)),
    )


def consensus_thresholds():
    """(min_agree, min_support) needed for reliable-player orientation consensus."""
    return (
        int(game_setting("GAME_ORIENT_MIN_AGREE", rules.MIN_AGREE)),
        float(game_setting("GAME_ORIENT_MIN_SUPPORT", rules.MIN_SUPPORT)),
    )


def auto_apply_min_experts():
    """Minimum number of unanimously agreeing proven Orientation players to auto-apply an aspect."""
    return int(game_setting("GAME_AUTO_APPLY_MIN_EXPERTS", rules.AUTO_APPLY_MIN_EXPERTS))


def agreement_cap():
    """Share of consensus bonus available via progressive peer agreement before settlement."""
    return float(game_setting("GAME_POINTS_CONSENSUS_CAP", game_agreement.DEFAULT_AGREEMENT_CAP))


def _player_trust(player_ids):
    """{player_id: (checks, is_reliable, is_proven)} for these player ids."""
    ids = set(player_ids)
    if not ids:
        return {}
    found = {
        p.pk: (
            int(p.checks or 0),
            rules.is_reliable(p.checks, p.checks_right),
            bool(p.proven),
        )
        for p in OrientGamePlayer.objects.filter(pk__in=ids).only("player_id", "checks", "checks_right", "proven")
    }
    return {pid: found.get(pid, (0, True, False)) for pid in ids}


def _player_reliability(player_ids):
    """{player_id: (is_reliable, is_proven)} for these player ids."""
    return {pid: (rel, prov) for pid, (_chk, rel, prov) in _player_trust(player_ids).items()}


def _scoring_judge_weight(checks, reliable_flag, proven_flag):
    """Weight of a peer's vote for early agreement points before consensus settles (anti-farming)."""
    if proven_flag:
        return 1.0
    if checks >= rules.RELIABLE_GRACE and reliable_flag:
        return 0.75
    return 0.0


def _visual_peer_weight(checks, reliable_flag, proven_flag):
    """Weight of a peer's vote for visual gradient feedback on open photos."""
    if proven_flag:
        return 1.0
    if checks >= rules.RELIABLE_GRACE and reliable_flag:
        return 0.75
    if reliable_flag:
        return 0.5
    return 0.0


def peer_votes_by_roi(roi_ids):
    """
    Batch-load latest propagatable votes per distinct player for ``roi_ids``:
    ``{roi_id: [(player_id, choice, checks, is_reliable, is_proven), ...]}``.
    """
    ids = list(set(roi_ids))
    if not ids:
        return {}
    rows = list(
        OrientGameAnswer.objects.filter(beetle_id__in=ids, choice__in=rules.PROPAGATABLE_ORIENTATIONS)
        .order_by("answered_at", "pk")
        .values_list("beetle_id", "player_id", "choice")
    )
    if not rows:
        return {}
    latest = {}
    pids = set()
    for bid, pid, choice in rows:
        norm = rules.normalize_choice(choice)
        if norm in rules.PROPAGATABLE_ORIENTATIONS:
            latest[(bid, pid)] = norm
            pids.add(pid)
    trust = _player_trust(pids)
    by_roi = defaultdict(list)
    for (bid, pid), choice in latest.items():
        checks, rel, prov = trust[pid]
        by_roi[bid].append((pid, choice, checks, rel, prov))
    return by_roi


def peer_agreement_for_answer(roi_id, player_id, choice, *, peer_votes_map=None, for_points=False):
    """
    Return ``(agree_w, disagree_w)`` for one player's ``choice`` on ``roi_id`` against all other
    distinct peers. Uses stricter judge weights when ``for_points=True``.
    """
    votes_map = peer_votes_by_roi([roi_id]) if peer_votes_map is None else peer_votes_map
    weight_fn = _scoring_judge_weight if for_points else _visual_peer_weight
    peers = [
        (other_choice, weight_fn(checks, rel, prov))
        for other_pid, other_choice, checks, rel, prov in votes_map.get(roi_id, ())
        if other_pid != player_id
    ]
    return rules.peer_agreement_weights(choice, peers)


def _verdicts_for_rois(roi_ids):
    """{roi_id: ConsensusVerdict} for all ROIs in ``roi_ids`` that have at least one judged orientation answer."""
    ids = list(set(roi_ids))
    if not ids:
        return {}
    rows = list(
        OrientGameAnswer.objects.filter(beetle_id__in=ids, choice__in=JUDGED)
        .order_by("answered_at", "pk")
        .values_list("beetle_id", "player_id", "choice")
    )
    if not rows:
        return {}
    rel_map = _player_reliability({pid for _, pid, _ in rows})
    by_roi = defaultdict(list)
    for bid, pid, choice in rows:
        rel, prov = rel_map[pid]
        by_roi[bid].append((pid, choice, rel, prov))
    min_agree, min_support = consensus_thresholds()
    min_experts = auto_apply_min_experts()
    verdicts = {}
    for bid, votes in by_roi.items():
        verdict = rules.evaluate_consensus(
            votes,
            min_agree=min_agree,
            min_support=min_support,
            auto_min_experts=min_experts,
        )
        if verdict is not None:
            verdicts[bid] = verdict
    return verdicts


def _latest_review_decisions(roi_ids):
    """{roi_id: newest OrientReview.decision} for these ROIs."""
    ids = list(set(roi_ids))
    if not ids:
        return {}
    out = {}
    for rid, decision in OrientReview.objects.filter(roi_id__in=ids).values_list("roi_id", "decision"):
        out.setdefault(rid, decision)  # Meta.ordering = ["-reviewed_at"]
    return out


def orient_proposals(roi_ids=None, *, include_reviewed=False, only_settled=True):
    """
    Mirrors game_trust proposals for Orientation:
    Returns ``{roi_id: {"aspect", "label", "support", "answers", "reliable_answers",
    "expert_answers", "proven", "settled", "auto_apply", "current_aspect", "roi"}}``
    for unlabeled ROIs with reliable consensus (excluding ROIs already reviewed in OrientReview
    unless ``include_reviewed=True``).
    """
    qs = OrientGameAnswer.objects.filter(choice__in=JUDGED, beetle__is_deleted=False)
    if roi_ids is not None:
        ids_list = list(roi_ids)
        if not ids_list:
            return {}
        qs = qs.filter(beetle_id__in=ids_list)

    candidate_ids = set(qs.values_list("beetle_id", flat=True).distinct())
    if not candidate_ids:
        return {}

    if not include_reviewed:
        reviewed_ids = set(
            OrientReview.objects.filter(roi_id__in=candidate_ids).values_list("roi_id", flat=True).distinct()
        )
        candidate_ids -= reviewed_ids
        if not candidate_ids:
            return {}

    rois = {
        r.id: r
        for r in Beetles.objects.filter(id__in=candidate_ids, is_deleted=False).select_related("taxon", "image_asset")
        if not rules.canonical_orientation(r.aspect)
    }
    if not rois:
        return {}

    verdicts = _verdicts_for_rois(rois.keys())
    out = {}
    for rid, roi in rois.items():
        v = verdicts.get(rid)
        if v is None or not rules.is_propagatable(v.aspect):
            continue
        if only_settled and not v.settled:
            continue
        out[rid] = {
            "roi": roi,
            "aspect": v.aspect,
            "label": v.label,
            "support": round(v.support, 3),
            "answers": v.answers,
            "reliable_answers": v.reliable_answers,
            "expert_answers": v.expert_answers,
            "proven": v.proven,
            "settled": v.settled,
            "auto_apply": v.auto_apply,
            "current_aspect": roi.aspect or "",
        }
    return out


def _sync_player_scores(players):
    """
    Refresh unified PlayerScore.score for these players across all four games
    (image answers, Fact Check, Morphology, Orientation) without touching image-only accuracy/rating.
    Acquires PlayerScore row locks BEFORE reading answer tables to prevent lost updates.
    """
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .game_scoring import _chronological_score
    from .models import AnswerPoints, PlayerScore
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED

    pids = sorted(set(players))
    if not pids:
        return
    existing = sorted(get_user_model().objects.filter(id__in=pids).values_list("id", flat=True))
    if not existing:
        return

    # Lock PlayerScore rows first so concurrent answers across games cannot lose updates.
    score_rows = list(PlayerScore.objects.select_for_update().filter(player_id__in=existing).order_by("player_id"))
    if len(score_rows) < len(existing):
        PlayerScore.objects.bulk_create([PlayerScore(player_id=pid) for pid in existing], ignore_conflicts=True)
        score_rows = list(PlayerScore.objects.select_for_update().filter(player_id__in=existing).order_by("player_id"))

    img_by_player = defaultdict(list)
    for pid, when, idx, pts in (
        AnswerPoints.objects.filter(answer__player_id__in=existing)
        .order_by("answer__player_id", "answer__answered_at", "answer__index")
        .values_list("answer__player_id", "answer__answered_at", "answer__index", "points")
    ):
        img_by_player[pid].append((when, idx, pts))

    fact_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        FactGameAnswer.objects.filter(player_id__in=existing, choice__in=FACT_JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        fact_by_player[pid].append((when or created, pk, pts))

    morph_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        MorphGameAnswer.objects.filter(player_id__in=existing, choice__in=MORPH_JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        morph_by_player[pid].append((when or created, pk, pts))

    orient_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        OrientGameAnswer.objects.filter(player_id__in=existing, choice__in=JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        orient_by_player[pid].append((when or created, pk, pts))

    now = timezone.now()
    for row in score_rows:
        row.score = _chronological_score(
            img_by_player.get(row.player_id, ()),
            fact_by_player.get(row.player_id, ()),
            morph_by_player.get(row.player_id, ()),
            orient_by_player.get(row.player_id, ()),
        )
        row.updated_at = now
    PlayerScore.objects.bulk_update(score_rows, ["score", "updated_at"], batch_size=500)


def count_again(players):
    """
    Recompute OrientGamePlayer totals from OrientGameAnswer rows (deduped per beetle)
    and refresh unified PlayerScore.
    Returns the set of player IDs whose ``proven`` flag changed.
    """
    pids = sorted(set(players))
    if not pids:
        return set()
    min_checks, min_acc = proven_thresholds()
    flipped = set()
    now = timezone.now()

    with transaction.atomic():
        rows = list(OrientGamePlayer.objects.select_for_update().filter(pk__in=pids).order_by("pk"))
        if len(rows) < len(pids):
            OrientGamePlayer.objects.bulk_create([OrientGamePlayer(player_id=pid) for pid in pids], ignore_conflicts=True)
            rows = list(OrientGamePlayer.objects.select_for_update().filter(pk__in=pids).order_by("pk"))

        tallies = defaultdict(lambda: [0, 0, 0, 0, 0.0])  # answers, checks, checks_right, settled_right, points
        seen_pair = set()
        for pid, bid, kind, correct, pts in (
            OrientGameAnswer.objects.filter(player_id__in=pids, choice__in=JUDGED)
            .order_by("answered_at", "pk")
            .values_list("player_id", "beetle_id", "kind", "correct", "points")
        ):
            if (pid, bid) in seen_pair:
                continue
            seen_pair.add((pid, bid))
            slot = tallies[pid]
            slot[0] += 1
            if kind == OrientGameAnswer.Kind.CHECK and correct is not None:
                slot[1] += 1
                if correct:
                    slot[2] += 1
            elif kind in (OrientGameAnswer.Kind.OPEN, OrientGameAnswer.Kind.SETTLED) and correct is True:
                slot[3] += 1
            slot[4] = max(0.0, slot[4] + float(pts or 0.0))

        for og in rows:
            n_ans, n_checks, n_right, n_settled, total_pts = tallies[og.pk]
            was = og.proven
            og.answers = n_ans
            og.checks = n_checks
            og.checks_right = n_right
            og.settled_right = n_settled
            og.points = round(total_pts, 2)
            og.proven = rules.is_proven(n_checks, n_right, min_checks, min_acc)
            og.updated_at = now
            if og.proven != was:
                flipped.add(og.pk)
        OrientGamePlayer.objects.bulk_update(rows, PLAYER_FIELDS, batch_size=500)
        _sync_player_scores(pids)
    return flipped


def _settle_roi_inner(roi_id, *, players=None, verdict=None, latest_decision=None, pts_cfg=None, peer_map=None):
    """
    Evaluate orientation consensus (or canonical aspect) for ``roi_id`` and update matching
    OrientGameAnswer rows without syncing player totals yet.
    Respects latest OrientReview: a DISMISSED review revokes unvalidated consensus bonus.
    Returns ``(settled_aspect, changed_count, touched_player_ids)``.
    """
    roi = Beetles.objects.filter(pk=roi_id, is_deleted=False).only("id", "aspect").first()
    gold = rules.canonical_orientation(roi.aspect) if roi else ""
    if latest_decision is None:
        latest_decision = _latest_review_decisions([roi_id]).get(roi_id)
    if gold:
        settled_aspect = gold
    elif latest_decision == OrientReview.Decision.DISMISSED:
        settled_aspect = ""
    else:
        if verdict is None:
            verdict = _verdicts_for_rois([roi_id]).get(roi_id)
        settled_aspect = verdict.aspect if (verdict and verdict.settled) else ""

    pts_cfg = point_values() if pts_cfg is None else pts_cfg
    cap = agreement_cap()
    resolved_peers = None if settled_aspect else (peer_votes_by_roi([roi_id]) if peer_map is None else peer_map)
    changed = []
    touched_players = set()
    with transaction.atomic():
        qs = OrientGameAnswer.objects.select_for_update().filter(beetle_id=roi_id, choice__in=JUDGED)
        if players is not None:
            qs = qs.filter(player_id__in=list(players))
        rows = list(qs.order_by("pk"))
        for row in rows:
            peer_agree = peer_disagree = 0.0
            if not settled_aspect and row.kind == OrientGameAnswer.Kind.OPEN and resolved_peers:
                peer_agree, peer_disagree = peer_agreement_for_answer(
                    roi_id,
                    row.player_id,
                    row.choice,
                    peer_votes_map=resolved_peers,
                    for_points=True,
                )
            outcome = rules.score_answer(
                row.kind,
                row.expected,
                row.choice,
                settled_aspect=settled_aspect,
                peer_agree=peer_agree,
                peer_disagree=peer_disagree,
                consensus_cap=cap,
                **pts_cfg,
            )
            if row.correct != outcome.correct or round(row.points, 2) != round(outcome.points, 2):
                row.correct = outcome.correct
                row.points = outcome.points
                changed.append(row)
                touched_players.add(row.player_id)
        if changed:
            OrientGameAnswer.objects.bulk_update(changed, SCORED_FIELDS, batch_size=500)
    return settled_aspect, len(changed), touched_players


def settle_roi(roi_id, *, sync_players=True, players=None):
    """
    Evaluate current orientation consensus (or canonical aspect) for ``roi_id``, retro-crediting
    all open votes when settled in their favor and optionally refreshing affected player totals.
    Returns ``(settled_aspect, changed_count)``.
    """
    settled_aspect, changed_count, touched_players = _settle_roi_inner(roi_id, players=players)
    if sync_players and touched_players:
        count_again(touched_players)
    if settled_aspect or changed_count:
        from . import bulk_validate
        bulk_validate.bump_bulk_validate_cache()
    return settled_aspect, changed_count


def auto_apply_expert_orientations(roi_ids=None, *, sync_players=True):
    """
    Mirror of game_trust.auto_apply_expert_labels():
    When GAME_AUTO_APPLY_EXPERT_LABELS is True and at least GAME_AUTO_APPLY_MIN_EXPERTS (2)
    proven Orientation players unanimously agree on a propagatable orientation for an ROI with
    blank/unrecognized aspect and no prior OrientReview, write ``roi.aspect`` directly and log
    an ``OrientReview(decision="accepted", reviewed_by=None)``.
    Returns the list of applied ROI UUIDs.
    """
    if not game_setting("GAME_AUTO_APPLY_EXPERT_LABELS", True):
        return []
    proposals = orient_proposals(roi_ids=roi_ids, include_reviewed=False, only_settled=True)
    candidates = [entry for entry in proposals.values() if entry["auto_apply"]]
    if not candidates:
        return []

    applied = []
    for entry in candidates:
        roi_id = entry["roi"].id
        aspect = entry["aspect"]
        with transaction.atomic():
            roi = Beetles.objects.select_for_update().filter(pk=roi_id, is_deleted=False).first()
            if roi is None or rules.canonical_orientation(roi.aspect):
                continue
            if OrientReview.objects.filter(roi_id=roi_id).exists():
                continue
            roi.aspect = aspect
            roi._change_reason = orient_applied.AUTO_APPLY_REASON
            roi.save(update_fields=["aspect", "last_updated_at"])
            OrientReview.objects.create(
                roi=roi,
                decision=OrientReview.Decision.ACCEPTED,
                aspect=aspect,
                answers=entry["answers"],
                support=entry["support"],
                reviewed_by=None,
            )
        applied.append(roi_id)
    if applied:
        touched = set()
        pts_cfg = point_values()
        for rid in applied:
            _, _, tp = _settle_roi_inner(rid, latest_decision=OrientReview.Decision.ACCEPTED, pts_cfg=pts_cfg)
            touched |= tp
        if sync_players and touched:
            count_again(touched)
    return applied


def rescore(players=None):
    """
    Deterministically recompute Orientation answers, player totals, consensus settlements,
    and unified PlayerScore rows (called by recompute_game_scores).
    When ``players`` is specified, never mutates rows belonging to other players.
    Returns how many answer rows changed.
    """
    from . import game_board

    player_filter = sorted(set(players)) if players is not None else None
    qs = OrientGameAnswer.objects.filter(choice__in=JUDGED)
    if player_filter is not None:
        qs = qs.filter(player_id__in=player_filter)
    roi_ids = list(qs.values_list("beetle_id", flat=True).distinct())
    player_ids = set(qs.values_list("player_id", flat=True).distinct())
    if not player_ids:
        return 0

    pts_cfg = point_values()
    # First pass: refresh proven flags from check answers so consensus uses up-to-date proven status
    count_again(player_ids)

    verdicts = _verdicts_for_rois(roi_ids)
    decisions = _latest_review_decisions(roi_ids)
    all_peers = peer_votes_by_roi(roi_ids)
    changed_total = 0
    touched = set(player_ids)
    for rid in roi_ids:
        _, changed, tp = _settle_roi_inner(
            rid,
            players=player_filter,
            verdict=verdicts.get(rid),
            latest_decision=decisions.get(rid, ""),
            pts_cfg=pts_cfg,
            peer_map=all_peers,
        )
        changed_total += changed
        touched |= tp

    flipped = count_again(touched if player_filter is None else player_ids)
    if flipped and player_filter is None:
        flipped_rois = list(
            OrientGameAnswer.objects.filter(player_id__in=list(flipped), choice__in=JUDGED)
            .values_list("beetle_id", flat=True)
            .distinct()
        )
        verdicts2 = _verdicts_for_rois(flipped_rois)
        decisions2 = _latest_review_decisions(flipped_rois)
        touched2 = set(flipped)
        for rid in flipped_rois:
            _, changed, tp = _settle_roi_inner(
                rid,
                verdict=verdicts2.get(rid),
                latest_decision=decisions2.get(rid, ""),
                pts_cfg=pts_cfg,
            )
            changed_total += changed
            touched2 |= tp
        count_again(touched2)

    if player_filter is None:
        auto_apply_expert_orientations(roi_ids=roi_ids, sync_players=True)
    game_board.forget_board_cache()
    return changed_total
