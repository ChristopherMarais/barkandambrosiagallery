"""
Morphology game scoring, spatial consensus recomputation, and unified PlayerScore syncing (docs/morph_game.md).

All totals and consensus states are recomputed deterministically from MorphGameAnswer rows and curator-verified
MorphPartConsensus rows (never incremented in place), so rescoring is idempotent in any order. Because every
MorphGameAnswer preserves ``pin_x``, ``pin_y``, ``points_first``, and ``points``, future XAI saliency or score
targets can plug directly into ``rescore()`` alongside community consensus for retroactive scoring.
"""
from collections import defaultdict

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import morph_game_rules as rules
from .game import game_setting
from .morph_game_models import MorphGameAnswer, MorphGamePlayer, MorphPartConsensus

JUDGED = rules.JUDGED
SCORED_FIELDS = ["right", "pin_hit", "points", "points_first"]
PLAYER_FIELDS = ["answers", "pins", "checks", "checks_right", "points", "proven"]


def work_points():
    """Base points for a verified pin-check Morphology Map question on a medium part."""
    return float(game_setting("GAME_POINTS_MORPH_CHECK", rules.WORK_POINTS))


def open_pin_points():
    """Base upfront points for an open (unsettled) anatomy pin on a medium part."""
    return float(game_setting("GAME_POINTS_MORPH_OPEN_PIN", rules.OPEN_PIN_POINTS))


def consensus_bonus():
    """Base retroactive bonus when an unsettled pin settles in agreement on a medium part."""
    return float(game_setting("GAME_POINTS_MORPH_BONUS", rules.CONSENSUS_BONUS_POINTS))


def not_visible_points():
    """Flat small positive points for marking an open or agreed Morphology Map landmark as not visible."""
    return float(game_setting("GAME_POINTS_MORPH_NOT_VISIBLE", rules.NOT_VISIBLE_POINTS))


def wrong_points():
    """Penalty magnitude for a wrong trait option on legacy trait-state Morphology Map checks."""
    return float(game_setting("GAME_POINTS_MORPH_WRONG", rules.WRONG_PENALTY_POINTS))


def match_points():
    """Points for correctly matching the beetle in Morpho Pair or spotlight MCQ."""
    return float(game_setting("GAME_POINTS_MORPH_MATCH", rules.MATCH_POINTS))


def point_values():
    """Tunable Morphology point values via GAME_POINTS_MORPH_* settings."""
    return {
        "work": work_points(),
        "open_pin": open_pin_points(),
        "consensus_bonus": consensus_bonus(),
        "not_visible": not_visible_points(),
        "wrong": wrong_points(),
        "match": match_points(),
    }


def consensus_thresholds():
    """(min_distinct_proven_players, agreement_share) needed to settle a body-part pin automatically."""
    return (
        int(game_setting("GAME_MORPH_MIN_PLAYERS", rules.CONSENSUS_MIN_PLAYERS)),
        float(game_setting("GAME_MORPH_CONSENSUS_SHARE", rules.CONSENSUS_SHARE)),
    )


def trust():
    """(min_checks, min_accuracy) required for MorphGamePlayer.proven."""
    return (
        int(game_setting("GAME_MORPH_PROVEN_MIN_CHECKS", 5)),
        float(game_setting("GAME_MORPH_PROVEN_ACCURACY", 0.8)),
    )


def guard():
    """(recent_window, min_share, grace_checks) for keeping Morphology rewards and flags active."""
    return (
        int(game_setting("GAME_MORPH_CHECKS_LAST", 20)),
        float(game_setting("GAME_MORPH_CHECKS_RIGHT", 0.8)),
        int(game_setting("GAME_MORPH_CHECKS_GRACE", 5)),
    )


def is_pin_only(row):
    """Whether a check_photo answer row is a single-step anatomy pin submission (not an MCQ/verify trait check)."""
    if row.format != MorphGameAnswer.Format.CHECK_PHOTO:
        return False
    shown = row.shown if isinstance(row.shown, dict) else {}
    return shown.get("mode") == "pin" or (row.picked or "").strip().lower() == "pin"


def row_proof(row):
    """
    Whether a scored MorphGameAnswer row counts as a passed (True) or failed (False) check, or None.
    Mirrors the proof output of morph_game_rules.score_check_photo / score_match_beetle.
    """
    if row.choice not in JUDGED:
        return None
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        if row.choice == rules.MATCH:
            return True
        if row.choice == rules.WRONG_OPT:
            return False
        return None
    # check_photo
    if row.choice == rules.NOT_VISIBLE:
        return row.right if row.pin_check else None
    if row.pin_check:
        if row.pin_hit is False or row.choice == rules.WRONG_OPT:
            return False
        if row.pin_hit is True:
            return True
        return None
    if row.choice == rules.MISMATCH and row.kind == rules.SETTLED:
        return False
    if is_pin_only(row):
        # Unsettled open anatomy pins never grant proof=True (prevents farming proven=True on SURE facts)
        return None
    if row.kind in (rules.SETTLED, rules.SURE):
        if row.choice == rules.MATCH:
            return True
        if row.choice == rules.WRONG_OPT:
            return False
    return None


def latest_checks(player, but=None):
    """Latest check outcomes (newest first, True for right) for reliability guarding."""
    last, _, _ = guard()
    qs = MorphGameAnswer.objects.filter(player=player, choice__in=JUDGED)
    if but is not None:
        qs = qs.exclude(pk=but)
    checks = []
    for row in qs.order_by("-answered_at", "-pk").only(
        "format", "kind", "choice", "picked", "shown", "pin_check", "pin_hit", "right"
    )[: max(last * 4, 80)]:
        p = row_proof(row)
        if p is not None:
            checks.append(p)
            if len(checks) >= last:
                break
    return checks


def reliable(player, but=None):
    """Whether this player's answers currently earn points and send mismatch flags immediately."""
    _, share, grace = guard()
    return rules.reliable(latest_checks(player, but=but), grace, share)


def consensus_state(row):
    """Convert a MorphPartConsensus ORM row (or None) into a pure rules.ConsensusState."""
    if row is None:
        return None
    return rules.ConsensusState(
        x=row.x,
        y=row.y,
        not_visible=bool(row.not_visible),
        curator_verified=bool(row.curator_verified),
        settled=bool(row.settled),
    )


def score_answer(row, consensus=None):
    """Compute the ScoreOutcome for one MorphGameAnswer against ``consensus`` (MorphPartConsensus or ConsensusState)."""
    state = consensus if isinstance(consensus, rules.ConsensusState) or consensus is None else consensus_state(consensus)
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        return rules.score_match_beetle(row.choice, row.kind, paid=row.paid, match_pts=match_points())
    shown = row.shown if isinstance(row.shown, dict) else {}
    pin_only = is_pin_only(row)
    is_mcq = shown.get("mode") == "mcq" and not bool(shown.get("needs_pin", True))
    radius = rules.pin_radius(row.body_part, row.body_region)
    m_pts = match_points()
    return rules.score_check_photo(
        row.choice,
        row.kind,
        pin_check=row.pin_check,
        pin_only=pin_only,
        pin_x=row.pin_x,
        pin_y=row.pin_y,
        consensus=state,
        radius=radius,
        paid=row.paid,
        work=m_pts if is_mcq else work_points(),
        open_work=open_pin_points(),
        bonus=consensus_bonus(),
        not_visible_pts=not_visible_points(),
        wrong_penalty=round(0.5 * m_pts, 2) if is_mcq else wrong_points(),
        scale_by_part=not is_mcq,
    )


def _apply_outcome(row, outcome):
    """Apply a ScoreOutcome to a MorphGameAnswer instance in memory; return True if any scored field changed."""
    new_vals = {
        "right": outcome.right,
        "pin_hit": outcome.pin_hit,
        "points": outcome.points,
    }
    if row.points_first is None and row.choice in JUDGED:
        new_vals["points_first"] = outcome.points
    changed = False
    for field, val in new_vals.items():
        if getattr(row, field) != val:
            setattr(row, field, val)
            changed = True
    return changed


def rescore_part(beetle_id, body_part, *, consensus_row=None, sync_players=True):
    """
    Re-evaluate all judged check_photo answers for one ``(beetle_id, body_part)`` pair against its current
    consensus (e.g. after consensus settles or a curator saves a gold seed pin).
    Returns ``(n_changed, changed_player_ids)``.
    """
    bid = str(beetle_id or "").strip()
    part = rules.canonical_part(body_part)
    if not bid or not part:
        return 0, set()
    changed_rows = []
    changed_players = set()
    with transaction.atomic():
        if consensus_row is None:
            consensus_row = MorphPartConsensus.objects.filter(beetle_id=bid, body_part=part).first()
        state = consensus_state(consensus_row)
        rows = list(
            MorphGameAnswer.objects.select_for_update()
            .filter(
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                beetle_id=bid,
                body_part=part,
                choice__in=JUDGED,
            )
            .order_by("pk")
        )
        for row in rows:
            outcome = score_answer(row, state)
            if _apply_outcome(row, outcome):
                changed_rows.append(row)
                changed_players.add(row.player_id)
        if changed_rows:
            MorphGameAnswer.objects.bulk_update(changed_rows, SCORED_FIELDS, batch_size=500)
    if sync_players and changed_players:
        flipped = count_again(changed_players)
        follow(flipped)
    return len(changed_rows), changed_players


def recompute_consensus(beetle_id, body_part, *, subject="", body_region="", rescore_answers=True):
    """
    Recompute spatial consensus for one ``(beetle_id, body_part)`` from distinct reliable players' answers.

    - Never overwrites a ``curator_verified=True`` pin's coordinates or ``not_visible`` call (still refreshes counts).
    - Promotes ``settled=True`` automatically when enough ``proven`` players cluster tightly within ``pin_radius``
      or agree ``not_visible=True``.
    - Optionally rescores answers on this part so earlier contributors receive their retroactive consensus bonus.
    Returns ``(consensus_row_or_None, changed_player_ids)``.
    """
    bid = str(beetle_id or "").strip()
    part = rules.canonical_part(body_part)
    if not bid or not part:
        return None, set()

    min_players, share = consensus_thresholds()
    changed_players = set()
    with transaction.atomic():
        existing = (
            MorphPartConsensus.objects.select_for_update()
            .filter(beetle_id=bid, body_part=part)
            .first()
        )
        raw_rows = list(
            MorphGameAnswer.objects.filter(
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                beetle_id=bid,
                body_part=part,
                choice__in=JUDGED,
                paid=True,
            )
            .order_by("answered_at", "pk")
            .values("player_id", "choice", "pin_x", "pin_y", "subject", "body_region")
        )
        # Keep the latest paid annotation per distinct player for this (beetle_id, body_part)
        by_player = {}
        inferred_subject = subject
        inferred_region = body_region
        for r in raw_rows:
            inferred_subject = inferred_subject or r["subject"]
            inferred_region = inferred_region or r["body_region"]
            if r["choice"] == rules.NOT_VISIBLE:
                by_player[r["player_id"]] = ("not_visible", None, None)
            elif r["pin_x"] is not None and r["pin_y"] is not None and rules.in_roi_bounds(r["pin_x"], r["pin_y"]):
                by_player[r["player_id"]] = ("pin", float(r["pin_x"]), float(r["pin_y"]))

        all_pins = [(x, y) for kind, x, y in by_player.values() if kind == "pin"]
        all_nv = sum(1 for kind, _, _ in by_player.values() if kind == "not_visible")

        if existing is not None and existing.curator_verified:
            if existing.n_pins != len(all_pins) or existing.n_not_visible != all_nv:
                existing.n_pins = len(all_pins)
                existing.n_not_visible = all_nv
                existing.save(update_fields=["n_pins", "n_not_visible", "updated_at"])
            consensus_row = existing
        elif not by_player:
            if existing is not None:
                existing.x = None
                existing.y = None
                existing.spread = None
                existing.not_visible = False
                existing.n_pins = 0
                existing.n_not_visible = 0
                existing.settled = False
                existing.save(update_fields=["x", "y", "spread", "not_visible", "n_pins", "n_not_visible", "settled", "updated_at"])
            consensus_row = existing
        else:
            proven_ids = set(
                MorphGamePlayer.objects.filter(player_id__in=list(by_player), proven=True)
                .values_list("player_id", flat=True)
            )
            proven_pins = [(x, y) for pid, (kind, x, y) in by_player.items() if pid in proven_ids and kind == "pin"]
            proven_nv = sum(1 for pid, (kind, _, _) in by_player.items() if pid in proven_ids and kind == "not_visible")
            reg = inferred_region or (existing.body_region if existing else "")
            radius = rules.pin_radius(part, reg)
            res = rules.settle_pins(proven_pins, proven_nv, radius, min_players=min_players, share=share)

            if res.settled:
                x, y, spread, nv, settled = res.x, res.y, res.spread, res.not_visible, True
            else:
                mx, my, sp = rules.geometric_median(all_pins) if all_pins else (None, None, None)
                x, y, spread, nv, settled = mx, my, sp, False, False

            defaults = {
                "subject": inferred_subject or (existing.subject if existing else ""),
                "body_region": reg,
                "x": x,
                "y": y,
                "spread": spread,
                "not_visible": nv,
                "n_pins": len(all_pins),
                "n_not_visible": all_nv,
                "settled": settled,
            }
            if existing is None:
                consensus_row = MorphPartConsensus.objects.create(beetle_id=bid, body_part=part, **defaults)
            else:
                for k, v in defaults.items():
                    setattr(existing, k, v)
                existing.save(update_fields=[*defaults.keys(), "updated_at"])
                consensus_row = existing

        if rescore_answers and consensus_row is not None:
            state = consensus_state(consensus_row)
            rows = list(
                MorphGameAnswer.objects.select_for_update()
                .filter(
                    format=MorphGameAnswer.Format.CHECK_PHOTO,
                    beetle_id=bid,
                    body_part=part,
                    choice__in=JUDGED,
                )
                .order_by("pk")
            )
            changed_rows = []
            for row in rows:
                outcome = score_answer(row, state)
                if _apply_outcome(row, outcome):
                    changed_rows.append(row)
                    changed_players.add(row.player_id)
            if changed_rows:
                MorphGameAnswer.objects.bulk_update(changed_rows, SCORED_FIELDS, batch_size=500)

        if consensus_row is not None and consensus_row.settled:
            from . import taxonomy_cache
            taxonomy_cache.bump_facts_version(warm=False)
            transaction.on_commit(taxonomy_cache.bump_facts_version)

    return consensus_row, changed_players


def _sync_player_scores(players):
    """
    Refresh PlayerScore.score chronologically across image answers, Fact Check answers, and Morphology
    answers using per-player row locks, leaving image-only rating/accuracy/judged/viewed/labelled untouched.
    """
    from .fact_game_models import FactGameAnswer
    from .fact_game_rules import JUDGED as FACT_JUDGED
    from .game_scoring import _chronological_score
    from .models import AnswerPoints, PlayerScore
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED

    pids = sorted(set(players))
    if not pids:
        return
    existing = sorted(get_user_model().objects.filter(id__in=pids).values_list("id", flat=True))
    if not existing:
        return

    # Lock PlayerScore rows BEFORE reading answer tables to avoid lost updates under concurrency.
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
        MorphGameAnswer.objects.filter(player_id__in=existing, choice__in=JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        morph_by_player[pid].append((when or created, pk, pts))

    orient_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        OrientGameAnswer.objects.filter(player_id__in=existing, choice__in=ORIENT_JUDGED)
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
    Recompute MorphGamePlayer totals from MorphGameAnswer rows and refresh unified PlayerScore.score.
    Never modifies PlayerSkill, FactGameReader, or PlayerFactSkill.
    Returns the set of player IDs whose ``proven`` flag flipped.
    """
    pids = sorted(set(players))
    if not pids:
        return set()
    least, min_acc = trust()
    flipped = set()
    with transaction.atomic():
        rows = list(MorphGamePlayer.objects.select_for_update().filter(pk__in=pids).order_by("pk"))
        if len(rows) < len(pids):
            MorphGamePlayer.objects.bulk_create([MorphGamePlayer(player_id=pk) for pk in pids], ignore_conflicts=True)
            rows = list(MorphGamePlayer.objects.select_for_update().filter(pk__in=pids).order_by("pk"))

        tallies = {pid: [0, 0, 0, 0, 0.0] for pid in pids}  # answers, pins, checks, checks_right, points
        for ans in MorphGameAnswer.objects.filter(player_id__in=pids, choice__in=JUDGED).only(
            "player_id", "format", "kind", "choice", "picked", "shown", "pin_x", "pin_y", "pin_check", "pin_hit", "right", "points"
        ):
            slot = tallies[ans.player_id]
            slot[0] += 1
            if ans.pin_x is not None and ans.pin_y is not None:
                slot[1] += 1
            proof = row_proof(ans)
            if proof is not None:
                slot[2] += 1
                if proof:
                    slot[3] += 1
            slot[4] += float(ans.points or 0.0)

        for mp in rows:
            n_ans, n_pins, n_checks, n_right, total_pts = tallies[mp.pk]
            was = mp.proven
            mp.answers = n_ans
            mp.pins = n_pins
            mp.checks = n_checks
            mp.checks_right = n_right
            mp.points = max(0.0, round(total_pts, 2))
            mp.proven = rules.proven(n_checks, n_right, least, min_acc)
            if mp.proven != was:
                flipped.add(mp.pk)
        MorphGamePlayer.objects.bulk_update(rows, PLAYER_FIELDS, batch_size=500)
        _sync_player_scores(pids)
    return flipped


def follow_later(flipped):
    """
    Offload ``follow(flipped)`` onto Celery via ``transaction.on_commit`` when ``GAME_RECOMPUTE_IN_BACKGROUND``
    is active so flipping ``proven`` never stalls a web request recomputing historical pins synchronously.
    Runs directly outside the transaction when background recompute is disabled (matching ``game.finish_round_later``).
    """
    pids = sorted(set(flipped or ()))
    if not pids:
        return
    if not game_setting("GAME_RECOMPUTE_IN_BACKGROUND", False):
        follow(pids)
        return
    from .tasks import follow_morph_proven_task

    def queue():
        try:
            follow_morph_proven_task.apply_async(args=[pids], retry=False)
        except Exception:
            follow(pids)

    transaction.on_commit(queue)


def follow(flipped):
    """
    When a player becomes proven (or loses proven status), recompute consensus for every ``(beetle_id, body_part)``
    they annotated so newly settled pins grant retroactive bonuses to contributors.
    """
    if not flipped:
        return 0
    parts = set(
        MorphGameAnswer.objects.filter(
            player_id__in=list(flipped),
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            choice__in=JUDGED,
        )
        .exclude(beetle_id="")
        .exclude(body_part="")
        .values_list("beetle_id", "body_part")
        .distinct()
    )
    moved_players = set()
    for bid, part in sorted(parts):
        _, changed = recompute_consensus(bid, part, rescore_answers=True)
        moved_players |= changed
    if moved_players:
        count_again(moved_players)
    return len(moved_players)


def rescore(players=None):
    """
    Re-evaluate Morphology answers and refresh MorphGamePlayer + unified PlayerScore (called by recompute_game_scores).
    Idempotent across curator gold pins, community spatial consensus, and future XAI saliency/score targets.
    Returns how many answer rows changed.
    """
    if players is None:
        parts = set(
            MorphGameAnswer.objects.filter(
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                choice__in=JUDGED,
            )
            .exclude(beetle_id="")
            .exclude(body_part="")
            .values_list("beetle_id", "body_part")
            .distinct()
        )
        for bid, part in sorted(parts):
            recompute_consensus(bid, part, rescore_answers=False)

    qs = MorphGameAnswer.objects.filter(choice__in=JUDGED)
    if players is not None:
        qs = qs.filter(player_id__in=list(players))
    rows = list(qs.order_by("pk"))
    if not rows:
        return 0
    cons_map = {
        (c.beetle_id, c.body_part): consensus_state(c)
        for c in MorphPartConsensus.objects.filter(
            beetle_id__in={r.beetle_id for r in rows if r.beetle_id}
        )
    }
    changed_rows = []
    touched_players = {r.player_id for r in rows}
    with transaction.atomic():
        locked = list(MorphGameAnswer.objects.select_for_update().filter(pk__in=[r.pk for r in rows]).order_by("pk"))
        for row in locked:
            state = cons_map.get((row.beetle_id, row.body_part))
            outcome = score_answer(row, state)
            if _apply_outcome(row, outcome):
                changed_rows.append(row)
        if changed_rows:
            MorphGameAnswer.objects.bulk_update(changed_rows, SCORED_FIELDS, batch_size=500)
    flipped = count_again(touched_players)
    follow(flipped)
    from . import game_board
    game_board.forget_board_cache()
    return len(changed_rows)
