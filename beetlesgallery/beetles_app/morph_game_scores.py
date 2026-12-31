"""
Morphology game scoring, spatial consensus recomputation, and unified PlayerScore syncing (docs/morph_game.md).

All totals and consensus states are recomputed deterministically from MorphGameAnswer rows and curator-verified
MorphPartConsensus rows (never incremented in place), so rescoring is idempotent in any order. Because every
MorphGameAnswer preserves ``pin_x``, ``pin_y``, ``points_first``, and ``points``, future XAI saliency or score
targets can plug directly into ``rescore()`` alongside community consensus for retroactive scoring.
"""
from collections import defaultdict
from datetime import datetime, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import game_agreement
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
    """Points for correctly matching the beetle in Morphology Picker or spotlight MCQ."""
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


def agreement_cap():
    """Share of consensus bonus available via progressive peer agreement before settlement."""
    return float(game_setting("GAME_POINTS_CONSENSUS_CAP", game_agreement.DEFAULT_AGREEMENT_CAP))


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


def is_pin_review(row):
    """Whether a check_photo answer row is a Morphology Map peer-review point-selection round."""
    if row.format != MorphGameAnswer.Format.CHECK_PHOTO:
        return False
    shown = row.shown if isinstance(row.shown, dict) else {}
    return shown.get("mode") == "pin_review"


def _parse_picked_slots_str(raw):
    """Parse a comma-separated or single slot string like '0', 'slot:0', '0,2' into sorted unique ints."""
    text = str(raw or "").strip().lower()
    if not text or text in ("none_match", "none", "not_visible", "skip"):
        return []
    out = set()
    for part in text.split(","):
        tok = part.strip()
        if tok.startswith("slot:"):
            tok = tok[5:].strip()
        if tok.isdigit():
            out.add(int(tok))
    return sorted(out)


def _match_row_meta(row):
    """
    Extract ``(target_slots, picked_slots, nv_slots, none_match, is_multi)`` from a ``match_beetle`` row.
    """
    shown = row.shown if isinstance(row.shown, dict) else {}
    picked_raw = (row.picked or "").strip().lower()
    is_multi = (
        any(k in shown for k in ("target_slots", "picked_slots", "none_match", "not_visible_slots"))
        or picked_raw == "none_match"
    )
    raw_targets = shown.get("target_slots")
    if isinstance(raw_targets, list):
        target_slots = [int(s) for s in raw_targets if isinstance(s, int) or str(s).isdigit()]
    elif shown.get("target_slot") is not None:
        target_slots = [int(shown["target_slot"])]
    else:
        target_slots = []

    if isinstance(shown.get("picked_slots"), list):
        picked_slots = [int(s) for s in shown["picked_slots"] if isinstance(s, int) or str(s).isdigit()]
    else:
        picked_slots = _parse_picked_slots_str(row.picked)

    raw_nv = shown.get("not_visible_slots")
    nv_slots = (
        [int(s) for s in raw_nv if isinstance(s, int) or str(s).isdigit()]
        if isinstance(raw_nv, list)
        else []
    )
    none_match = bool(shown.get("none_match")) or picked_raw == "none_match"
    return target_slots, picked_slots, nv_slots, none_match, is_multi


def _consensus_not_visible_slots(row, target_slots, *, consensus_map=None, single_consensus=None):
    """
    Return the set of slot indices in ``target_slots`` whose ``(beetle_id, body_part)`` is settled
    as ``not_visible=True`` in ``MorphPartConsensus``.
    """
    if not target_slots or not row.body_part:
        return set()
    shown = row.shown if isinstance(row.shown, dict) else {}
    slots = shown.get("slots") or []
    part = rules.canonical_part(row.body_part)
    slot_to_bid = {}
    for idx in target_slots:
        if 0 <= idx < len(slots) and isinstance(slots[idx], dict):
            bid = str(slots[idx].get("beetle_id") or "").strip()
            if bid:
                slot_to_bid[idx] = bid
    if not slot_to_bid:
        return set()

    if consensus_map is not None:
        return {
            idx for idx, bid in slot_to_bid.items()
            if (st := consensus_map.get((bid, part))) is not None and st.settled and st.not_visible
        }

    settled_nv_bids = set(
        MorphPartConsensus.objects.filter(
            beetle_id__in=list(set(slot_to_bid.values())),
            body_part=part,
            settled=True,
            not_visible=True,
        ).values_list("beetle_id", flat=True)
    )
    if single_consensus is not None and row.beetle_id:
        if single_consensus.settled and single_consensus.not_visible:
            settled_nv_bids.add(str(row.beetle_id))
        else:
            settled_nv_bids.discard(str(row.beetle_id))
    return {idx for idx, bid in slot_to_bid.items() if bid in settled_nv_bids}


def _consensus_map_for_rows(rows, *, override=None):
    """Bulk-load ``{(beetle_id, body_part): ConsensusState}`` for every beetle referenced in ``rows``."""
    bids = set()
    for r in rows:
        if r.beetle_id:
            bids.add(str(r.beetle_id))
        if r.format == MorphGameAnswer.Format.MATCH_BEETLE:
            shown = r.shown if isinstance(r.shown, dict) else {}
            for entry in shown.get("slots") or ():
                if isinstance(entry, dict) and entry.get("beetle_id"):
                    bids.add(str(entry["beetle_id"]))
    cons_map = {}
    if bids:
        for c in MorphPartConsensus.objects.filter(beetle_id__in=list(bids)):
            cons_map[(c.beetle_id, c.body_part)] = consensus_state(c)
    if override:
        cons_map.update(override)
    return cons_map


def _affected_answers_for_part(bid, part):
    """Locked queryset of judged Locate + Picker answers affected when ``(bid, part)`` consensus changes."""
    affected_q = Q(format=MorphGameAnswer.Format.CHECK_PHOTO, beetle_id=bid) | (
        Q(format=MorphGameAnswer.Format.MATCH_BEETLE)
        & (Q(beetle_id=bid) | Q(shown__slots__contains=[{"beetle_id": bid}]))
    )
    return (
        MorphGameAnswer.objects.select_for_update()
        .filter(affected_q, body_part=part, choice__in=JUDGED)
        .order_by("pk")
    )


def row_proof(row):
    """
    Whether a scored MorphGameAnswer row counts as a passed (True) or failed (False) check, or None.
    Mirrors the proof output of morph_game_rules.score_check_photo / score_match_beetle(_multi).
    """
    if row.choice not in JUDGED:
        return None
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        _, _, _, none_match, is_multi = _match_row_meta(row)
        if is_multi:
            if none_match:
                return False if row.right is False else None
            return row.right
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
    if is_pin_only(row) or is_pin_review(row):
        # Unsettled open anatomy pins and open pin reviews never grant proof=True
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


def _morph_player_trust(player_ids):
    """{player_id: (proven_flag, rated_reliable_flag)} for Morphology players."""
    ids = set(player_ids)
    if not ids:
        return {}
    _, min_share, grace = guard()
    out = {}
    for mp in MorphGamePlayer.objects.filter(pk__in=ids).only("player_id", "proven", "checks", "checks_right"):
        checks = int(mp.checks or 0)
        rated_rel = checks >= grace and (int(mp.checks_right or 0) + 1e-9 >= min_share * checks)
        out[mp.pk] = (bool(mp.proven), rated_rel)
    return {pid: out.get(pid, (False, False)) for pid in ids}


def _morph_peer_weight(proven_flag, rated_reliable_flag, *, for_points=False):
    if proven_flag:
        return 1.0
    if rated_reliable_flag:
        return 0.5 if for_points else 0.75
    return 0.0 if for_points else 0.5


def peer_annotations_for_parts(pairs):
    """
    Batch-load latest paid Morphology annotations per distinct player for ``(beetle_id, body_part)``
    pairs: ``{(bid, part): [(player_id, kind, x, y, proven, rated_reliable), ...]}``.
    """
    norm_pairs = sorted({(str(bid or "").strip(), rules.canonical_part(part)) for bid, part in pairs if bid and part})
    if not norm_pairs:
        return {}
    bids = sorted({bid for bid, _ in norm_pairs})
    parts = sorted({part for _, part in norm_pairs})
    pair_set = set(norm_pairs)
    epoch = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)

    check_rows = list(
        MorphGameAnswer.objects.filter(
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            beetle_id__in=bids,
            body_part__in=parts,
            choice__in=JUDGED,
            paid=True,
        )
        .order_by("answered_at", "pk")
        .values("beetle_id", "body_part", "player_id", "answered_at", "pk", "choice", "pin_x", "pin_y", "shown")
    )
    picker_nv_rows = list(
        MorphGameAnswer.objects.filter(
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            body_part__in=parts,
            choice__in=JUDGED,
            paid=True,
            shown__has_key="not_visible_beetle_ids",
        )
        .order_by("answered_at", "pk")
        .values("body_part", "player_id", "answered_at", "pk", "shown")
    )

    events = defaultdict(list)
    for r in check_rows:
        key = (str(r["beetle_id"]), rules.canonical_part(r["body_part"]))
        if key in pair_set:
            events[key].append((r["answered_at"] or epoch, r["pk"], "check", r))
    for r in picker_nv_rows:
        part = rules.canonical_part(r["body_part"])
        shown = r.get("shown") if isinstance(r.get("shown"), dict) else {}
        for bid in shown.get("not_visible_beetle_ids") or ():
            key = (str(bid), part)
            if key in pair_set:
                events[key].append((r["answered_at"] or epoch, r["pk"], "picker_nv", r))

    by_pair_player = defaultdict(dict)
    all_pids = set()
    for key, evs in events.items():
        evs.sort(key=lambda item: (item[0], item[1]))
        for _, _, ev_kind, r in evs:
            pid = r["player_id"]
            if ev_kind == "check":
                row_shown = r.get("shown") if isinstance(r.get("shown"), dict) else {}
                if r["choice"] == rules.NOT_VISIBLE:
                    by_pair_player[key][pid] = ("not_visible", None, None)
                    all_pids.add(pid)
                elif r["pin_x"] is not None and r["pin_y"] is not None and rules.in_roi_bounds(r["pin_x"], r["pin_y"]):
                    if row_shown.get("mode") == "pin_review" and row_shown.get("chosen_source") not in ("player", "consensus"):
                        continue
                    by_pair_player[key][pid] = ("pin", float(r["pin_x"]), float(r["pin_y"]))
                    all_pids.add(pid)
            else:
                by_pair_player[key][pid] = ("not_visible", None, None)
                all_pids.add(pid)

    trust = _morph_player_trust(all_pids)
    out = {}
    for key, pmap in by_pair_player.items():
        out[key] = [
            (pid, kind, x, y, trust[pid][0], trust[pid][1])
            for pid, (kind, x, y) in pmap.items()
        ]
    return out


def peer_agreement_for_row(row, *, peer_map=None, for_points=False):
    """
    Compute weighted ``(agree, disagree)`` for an unsettled Morphology answer against other distinct
    paid players on the same ``(beetle_id, body_part)``.
    """
    part = rules.canonical_part(row.body_part)
    if not part:
        return 0.0, 0.0
    if row.format == MorphGameAnswer.Format.CHECK_PHOTO:
        bid = str(row.beetle_id or "").strip()
        if not bid:
            return 0.0, 0.0
        pmap = peer_annotations_for_parts([(bid, part)]) if peer_map is None else peer_map
        entries = pmap.get((bid, part), ())
        peers = [
            (kind, x, y, _morph_peer_weight(prov, rel, for_points=for_points))
            for pid, kind, x, y, prov, rel in entries
            if pid != row.player_id
        ]
        radius = rules.pin_radius(part, row.body_region)
        if is_pin_review(row) and row.choice == rules.MATCH:
            shown = row.shown if isinstance(row.shown, dict) else {}
            chosen_slots = rules.parse_review_slot_picks(shown.get("chosen_slots"))
            if not chosen_slots and shown.get("chosen_slot") is not None:
                chosen_slots = rules.parse_review_slot_picks(shown.get("chosen_slot"))
            if not chosen_slots:
                chosen_slots = rules.parse_review_slot_picks(row.picked)
            pin_by_slot = {}
            for idx, p in enumerate(shown.get("review_pins") or ()):
                if isinstance(p, dict) and p.get("x") is not None and p.get("y") is not None:
                    sl = int(p["slot"]) if p.get("slot") is not None else idx
                    pin_by_slot[sl] = (float(p["x"]), float(p["y"]))
            chosen_coords = [pin_by_slot[s] for s in chosen_slots if s in pin_by_slot]
            if len(chosen_coords) > 1:
                total_a = total_d = 0.0
                for px, py in chosen_coords:
                    a_w, d_w = rules.pin_peer_agreement(row.choice, px, py, peers, radius)
                    total_a += a_w
                    total_d += d_w
                n_pins = float(len(chosen_coords))
                return total_a / n_pins, total_d / n_pins
            if len(chosen_coords) == 1:
                px, py = chosen_coords[0]
                return rules.pin_peer_agreement(row.choice, px, py, peers, radius)
        return rules.pin_peer_agreement(row.choice, row.pin_x, row.pin_y, peers, radius)
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        target_slots, _, nv_slots, none_match, _ = _match_row_meta(row)
        if not none_match:
            return 0.0, 0.0
        shown = row.shown if isinstance(row.shown, dict) else {}
        slots = shown.get("slots") or []
        check_slots = [idx for idx in target_slots if idx in set(nv_slots)] or list(target_slots)
        slot_bids = [
            str(slots[idx].get("beetle_id") or "").strip()
            for idx in check_slots
            if 0 <= idx < len(slots) and isinstance(slots[idx], dict) and slots[idx].get("beetle_id")
        ]
        if not slot_bids:
            return 0.0, 0.0
        pmap = peer_annotations_for_parts([(bid, part) for bid in slot_bids]) if peer_map is None else peer_map
        agree = disagree = 0.0
        radius = rules.pin_radius(part, row.body_region)
        for bid in slot_bids:
            peers = [
                (kind, x, y, _morph_peer_weight(prov, rel, for_points=for_points))
                for pid, kind, x, y, prov, rel in pmap.get((bid, part), ())
                if pid != row.player_id
            ]
            a_w, d_w = rules.pin_peer_agreement(rules.NOT_VISIBLE, None, None, peers, radius)
            agree += a_w
            disagree += d_w
        return agree, disagree
    return 0.0, 0.0


def score_answer(row, consensus=None, *, consensus_map=None, peer_map=None):
    """Compute the ScoreOutcome for one MorphGameAnswer against ``consensus`` (MorphPartConsensus or ConsensusState)."""
    state = consensus if isinstance(consensus, rules.ConsensusState) or consensus is None else consensus_state(consensus)
    if row.format == MorphGameAnswer.Format.MATCH_BEETLE:
        if row.choice == rules.SKIP:
            return rules.ScoreOutcome(None, None, 0.0, None)
        target_slots, picked_slots, nv_slots, none_match, is_multi = _match_row_meta(row)
        if is_multi:
            cons_nv = _consensus_not_visible_slots(
                row,
                target_slots,
                consensus_map=consensus_map,
                single_consensus=state,
            )
            return rules.score_match_beetle_multi(
                picked_slots,
                target_slots,
                not_visible_slots=nv_slots,
                consensus_not_visible_slots=cons_nv,
                none_match=none_match,
                paid=row.paid,
                match_pts=match_points(),
            )
        return rules.score_match_beetle(row.choice, row.kind, paid=row.paid, match_pts=match_points())
    shown = row.shown if isinstance(row.shown, dict) else {}
    unsettled = state is None or not bool(state.settled)
    cap = agreement_cap()
    if is_pin_review(row):
        if row.choice == rules.SKIP:
            return rules.ScoreOutcome(None, None, 0.0, None)
        review_pins = shown.get("review_pins") or []
        chosen_slots = rules.parse_review_slot_picks(shown.get("chosen_slots"))
        if not chosen_slots and shown.get("chosen_slot") is not None:
            chosen_slots = rules.parse_review_slot_picks(shown.get("chosen_slot"))
        if not chosen_slots:
            chosen_slots = rules.parse_review_slot_picks(row.picked)
        peer_agree = peer_disagree = 0.0
        if unsettled and row.choice != rules.NOT_VISIBLE and row.paid and row.beetle_id and row.body_part:
            peer_agree, peer_disagree = peer_agreement_for_row(row, peer_map=peer_map, for_points=True)
        return rules.score_pin_review(
            chosen_slots,
            review_pins,
            row.body_part,
            state,
            body_region=row.body_region,
            pin_check=bool(row.pin_check),
            paid=row.paid,
            work_pts=work_points(),
            open_pin_pts=open_pin_points(),
            consensus_bonus_pts=consensus_bonus(),
            not_visible_pts=not_visible_points(),
            is_not_visible=(row.choice == rules.NOT_VISIBLE),
            peer_agree=peer_agree,
            peer_disagree=peer_disagree,
            consensus_cap=cap,
        )
    pin_only = is_pin_only(row)
    is_mcq = shown.get("mode") == "mcq" and not bool(shown.get("needs_pin", True))
    radius = rules.pin_radius(row.body_part, row.body_region)
    m_pts = match_points()
    peer_agree = peer_disagree = 0.0
    if unsettled and not row.pin_check and row.paid and row.choice != rules.NOT_VISIBLE and row.beetle_id and row.body_part:
        peer_agree, peer_disagree = peer_agreement_for_row(row, peer_map=peer_map, for_points=True)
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
        peer_agree=peer_agree,
        peer_disagree=peer_disagree,
        consensus_cap=cap,
    )


def picker_step(player, *, window=24):
    """
    Derive the player's current 1-based Morphology Picker difficulty step (1=4 tiles, 2=6 tiles, 3=9 tiles,
    strictly capped at 9) deterministically from their recent judged ``match_beetle`` history.
    Zero DB migrations required, honors ``GAME_GRID_UP_AFTER`` / ``GAME_GRID_GOOD_SHARE``, and self-heals
    whenever consensus retroactively clears a missed target.
    """
    rows = list(
        MorphGameAnswer.objects.filter(
            player=player,
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            choice__in=JUDGED,
        )
        .order_by("-answered_at", "-pk")
        .only("format", "choice", "picked", "shown", "body_part", "beetle_id", "right")[: max(1, int(window))]
    )
    if not rows:
        return 1
    rows.reverse()
    cons_map = _consensus_map_for_rows(rows)
    up_after = max(1, int(game_setting("GAME_GRID_UP_AFTER", 2)))
    good_share = float(game_setting("GAME_GRID_GOOD_SHARE", 0.75))
    outcomes = []
    for row in rows:
        target_slots, picked_slots, nv_slots, none_match, is_multi = _match_row_meta(row)
        if is_multi:
            cons_nv = _consensus_not_visible_slots(row, target_slots, consensus_map=cons_map)
            outcomes.append(
                rules.picker_grid_outcome(
                    picked_slots,
                    target_slots,
                    not_visible_slots=nv_slots,
                    consensus_not_visible_slots=cons_nv,
                    none_match=none_match,
                    good_share=good_share,
                )
            )
        elif row.choice == rules.MATCH:
            outcomes.append("good")
        elif row.choice == rules.WRONG_OPT:
            outcomes.append("poor")
        else:
            outcomes.append(None)
    return rules.compute_picker_step(outcomes, up_after=up_after, start_step=1)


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
    Re-evaluate all judged check_photo and match_beetle answers for one ``(beetle_id, body_part)`` pair against
    its current consensus (e.g. after consensus settles or a curator saves a gold seed pin).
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
        rows = list(_affected_answers_for_part(bid, part))
        cons_map = _consensus_map_for_rows(rows, override={(bid, part): state} if state is not None else None)
        peer_map = peer_annotations_for_parts([(bid, part)]) if (state is None or not state.settled) else None
        for row in rows:
            outcome = score_answer(row, state, consensus_map=cons_map, peer_map=peer_map)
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
    Recompute spatial consensus for one ``(beetle_id, body_part)`` from distinct reliable players' answers
    (including Morphology Map pins/not-visible calls and Morphology Picker per-tile not-visible calls).

    - Never overwrites a ``curator_verified=True`` pin's coordinates or ``not_visible`` call (still refreshes counts).
    - Promotes ``settled=True`` automatically when enough ``proven`` players cluster tightly within ``pin_radius``
      or agree ``not_visible=True``.
    - Optionally rescores Locate and Picker answers on this part so earlier contributors receive retroactive
      bonuses or penalty reversals.
    Returns ``(consensus_row_or_None, changed_player_ids)``.
    """
    bid = str(beetle_id or "").strip()
    part = rules.canonical_part(body_part)
    if not bid or not part:
        return None, set()

    min_players, share = consensus_thresholds()
    changed_players = set()
    epoch = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
    with transaction.atomic():
        existing = (
            MorphPartConsensus.objects.select_for_update()
            .filter(beetle_id=bid, body_part=part)
            .first()
        )
        was_settled = existing is not None and existing.settled
        check_rows = list(
            MorphGameAnswer.objects.filter(
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                beetle_id=bid,
                body_part=part,
                choice__in=JUDGED,
                paid=True,
            )
            .order_by("answered_at", "pk")
            .values("player_id", "answered_at", "pk", "choice", "pin_x", "pin_y", "subject", "body_region", "shown")
        )
        picker_nv_rows = list(
            MorphGameAnswer.objects.filter(
                format=MorphGameAnswer.Format.MATCH_BEETLE,
                body_part=part,
                choice__in=JUDGED,
                paid=True,
                shown__not_visible_beetle_ids__contains=[bid],
            )
            .order_by("answered_at", "pk")
            .values("player_id", "answered_at", "pk", "shown", "body_region")
        )
        events = []
        for r in check_rows:
            events.append((r["answered_at"] or epoch, r["pk"], "check", r))
        for r in picker_nv_rows:
            events.append((r["answered_at"] or epoch, r["pk"], "picker_nv", r))
        events.sort(key=lambda item: (item[0], item[1]))

        # Keep the latest paid annotation per distinct player for this (beetle_id, body_part)
        by_player = {}
        inferred_subject = subject
        inferred_region = body_region
        for _, _, ev_kind, r in events:
            inferred_region = inferred_region or r.get("body_region", "")
            if ev_kind == "check":
                inferred_subject = inferred_subject or r["subject"]
                row_shown = r.get("shown") if isinstance(r.get("shown"), dict) else {}
                if r["choice"] == rules.NOT_VISIBLE:
                    by_player[r["player_id"]] = ("not_visible", None, None)
                elif r["pin_x"] is not None and r["pin_y"] is not None and rules.in_roi_bounds(r["pin_x"], r["pin_y"]):
                    # Guard: pin_review answers contribute to spatial consensus ONLY when the reviewer
                    # picked a real player/consensus pin (never a synthetic random bootstrap point).
                    if row_shown.get("mode") == "pin_review":
                        if row_shown.get("chosen_source") not in ("player", "consensus"):
                            continue
                    by_player[r["player_id"]] = ("pin", float(r["pin_x"]), float(r["pin_y"]))
            else:
                if not inferred_subject and isinstance(r.get("shown"), dict):
                    for sl in r["shown"].get("slots") or ():
                        if isinstance(sl, dict) and sl.get("beetle_id") == bid and sl.get("species_id"):
                            inferred_subject = f"species:{sl['species_id']}"
                            break
                by_player[r["player_id"]] = ("not_visible", None, None)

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
            rows = list(_affected_answers_for_part(bid, part))
            cons_map = _consensus_map_for_rows(rows, override={(bid, part): state})
            peer_map = None
            if not state.settled and by_player:
                trust = _morph_player_trust(by_player.keys())
                peer_map = {
                    (bid, part): [
                        (pid, kind, px, py, trust[pid][0], trust[pid][1])
                        for pid, (kind, px, py) in by_player.items()
                    ]
                }
            changed_rows = []
            for row in rows:
                outcome = score_answer(row, state, consensus_map=cons_map, peer_map=peer_map)
                if _apply_outcome(row, outcome):
                    changed_rows.append(row)
                    changed_players.add(row.player_id)
            if changed_rows:
                MorphGameAnswer.objects.bulk_update(changed_rows, SCORED_FIELDS, batch_size=500)

        if was_settled or (consensus_row is not None and consensus_row.settled):   # only these stand on a species page
            from . import taxonomy_cache
            taxonomy_cache.people_said_something()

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
    they annotated (including Picker per-tile not-visible calls) so newly settled parts grant retroactive updates.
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
    for part, shown in (
        MorphGameAnswer.objects.filter(
            player_id__in=list(flipped),
            format=MorphGameAnswer.Format.MATCH_BEETLE,
            choice__in=JUDGED,
            shown__has_key="not_visible_beetle_ids",
        )
        .exclude(body_part="")
        .values_list("body_part", "shown")
    ):
        if isinstance(shown, dict):
            for bid in shown.get("not_visible_beetle_ids") or ():
                if bid:
                    parts.add((str(bid), part))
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
        for part, shown in (
            MorphGameAnswer.objects.filter(
                format=MorphGameAnswer.Format.MATCH_BEETLE,
                choice__in=JUDGED,
                shown__has_key="not_visible_beetle_ids",
            )
            .exclude(body_part="")
            .values_list("body_part", "shown")
        ):
            if isinstance(shown, dict):
                for bid in shown.get("not_visible_beetle_ids") or ():
                    if bid:
                        parts.add((str(bid), part))
        for bid, part in sorted(parts):
            recompute_consensus(bid, part, rescore_answers=False)

    qs = MorphGameAnswer.objects.filter(choice__in=JUDGED)
    if players is not None:
        qs = qs.filter(player_id__in=list(players))
    rows = list(qs.order_by("pk"))
    if not rows:
        return 0
    cons_map = _consensus_map_for_rows(rows)
    unsettled_pairs = {
        (str(r.beetle_id), rules.canonical_part(r.body_part))
        for r in rows
        if r.format == MorphGameAnswer.Format.CHECK_PHOTO
        and r.beetle_id
        and r.body_part
        and not (
            (st := cons_map.get((str(r.beetle_id), rules.canonical_part(r.body_part)))) is not None
            and st.settled
        )
    }
    peer_map = peer_annotations_for_parts(unsettled_pairs) if unsettled_pairs else {}
    changed_rows = []
    touched_players = {r.player_id for r in rows}
    with transaction.atomic():
        locked = list(MorphGameAnswer.objects.select_for_update().filter(pk__in=[r.pk for r in rows]).order_by("pk"))
        for row in locked:
            state = cons_map.get((row.beetle_id, row.body_part))
            outcome = score_answer(row, state, consensus_map=cons_map, peer_map=peer_map)
            if _apply_outcome(row, outcome):
                changed_rows.append(row)
        if changed_rows:
            MorphGameAnswer.objects.bulk_update(changed_rows, SCORED_FIELDS, batch_size=500)
    flipped = count_again(touched_players)
    follow(flipped)
    from . import game_board
    game_board.forget_board_cache()
    return len(changed_rows)
