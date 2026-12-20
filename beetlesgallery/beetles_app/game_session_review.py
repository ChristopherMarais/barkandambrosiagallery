"""
Full visual session review payloads across all 8 game modes (zero new migrations):
- Classic 4 modes (pair, odd, select, classify) via game_feedback.round_feedback
- Aspect (orient) via OrientGameAnswer + owner-scoped orient_game_crop
- Morphology Map (morph_locate) via MorphGameAnswer(CHECK_PHOTO) + morph_game_crop + pin coords
- Morphology Picker (morph_pair) via MorphGameAnswer(MATCH_BEETLE) + morph_game_crop tile grid
- Fact Check (source) via FactGameAnswer + citation / options / validation state

Used by both /game/rounds/<uuid:round_id>/ (classic & mixed sittings) and
/game/history/review/<str:mode>/<int:anchor_id>/ (standalone non-classic sittings).
"""
from collections import defaultdict
from urllib.parse import urlsplit

from . import (
    fact_game,
    fact_game_rules,
    game_agreement,
    game_crops,
    game_feedback,
    game_history_filters as filters,
    game_history_unified as unified,
    game_levels,
    game_taxonomy,
    image_previews,
    morph_game,
    orient_game,
    orient_game_rules,
    orient_game_scores,
    taxon_links,
)
from .fact_game_models import FactGameAnswer
from .knowledge_models import KnowledgeFact
from .models import Beetles, GameReport
from .morph_game_models import MorphGameAnswer
from .orient_game_models import OrientGameAnswer, OrientReview

_SECTION_LABELS = dict(KnowledgeFact.Section.choices)
_FACT_CHOICE_LABELS = dict(FactGameAnswer.Choice.choices)


def _safe_http_url(raw):
    """Return ``raw`` only when it is a valid http(s) URL, else ''."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return text
    return ""


def _clean_loss(value):
    raw = abs(float(value or 0.0))
    if raw <= 1e-9:
        return 0
    rounded = round(raw, 1)
    if rounded <= 0.0:
        rounded = 0.1
    return int(rounded) if rounded.is_integer() else rounded


def _capitalize(text):
    clean = " ".join(str(text or "").strip().split())
    return (clean[0].upper() + clean[1:]) if clean else ""


def _roi_box(roi):
    if roi is not None and roi.has_bbox():
        return [roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height]
    return None


def _report_dict(report):
    if report is None:
        return None
    return {"status": report.status, "reason": report.get_reason_display()}


def _orient_item(ans, player_reports, viewer_user, verdicts_map, decisions_map, opinions=None, peer_votes_map=None):
    """Serialize one OrientGameAnswer for the full visual review."""
    roi = ans.beetle
    is_owner = viewer_user is not None and viewer_user.pk == ans.player_id
    crop_small = orient_game.crop_url(ans.pk, roi, "small") if (is_owner and roi and roi.has_bbox()) else ""
    crop_large = orient_game.crop_url(ans.pk, roi, "large") if (is_owner and roi and roi.has_bbox()) else ""
    whole_url = image_previews.best_url_for(roi, viewer_user) if roi else ""
    box = _roi_box(roi)
    report = player_reports.get(roi.id) if roi else None
    pts = round(float(ans.points or 0.0), 1)
    species_name = roi.taxon.scientific_name if (roi and roi.taxon and roi.taxon.scientific_name) else ""

    if ans.choice == orient_game_rules.SKIP:
        return {
            "id": f"orient-{ans.pk}",
            "row_id": ans.pk,
            "mode": "orient",
            "mode_label": filters.game_name("orient"),
            "skipped": True,
            "scored": False,
            "held": False,
            "verdict": None,
            "agreement_score": None,
            "verdict_color": "",
            "status_label": "",
            "points": 0.0,
            "losses": None,
            "sides": [],
            "orient": {
                "row_id": ans.pk,
                "choice_label": "Skipped",
                "expected_label": "",
                "species_name": species_name,
                "taxonomy": None,
                "consensus_source": "",
                "headline": "Skipped",
                "detail": "No points lost.",
                "crop_small": crop_small,
                "crop_large": crop_large,
                "aspect_ratio": game_crops.aspect(roi) if roi else None,
                "whole_url": whole_url,
                "box": box,
                "roi_id": str(roi.id) if roi else "",
                "image_id": str(roi.image_asset_id) if (roi and roi.image_asset_id) else "",
                "verified": bool(roi and roi.bbox_is_validated and roi.taxon),
                "report": _report_dict(report),
            },
        }

    choice_label = orient_game_rules.orientation_label(ans.choice) or _capitalize(ans.choice)
    expected_key = ans.expected or (orient_game_rules.canonical_orientation(roi.aspect) if roi else "")
    verdict_obj = verdicts_map.get(ans.beetle_id)
    if not expected_key and verdict_obj and verdict_obj.settled:
        if decisions_map.get(ans.beetle_id) != OrientReview.Decision.DISMISSED:
            expected_key = verdict_obj.aspect
    expected_label = orient_game_rules.orientation_label(expected_key) if expected_key else ""
    raw_verdict = orient_game_rules.answer_verdict(ans.choice, expected_key, ans.kind)
    overlap = (
        round(orient_game_rules.angle_overlap(ans.choice, expected_key), 4)
        if expected_key and ans.choice not in (orient_game_rules.SKIP, orient_game_rules.UNCLEAR)
        else 0.0
    )
    agreement_score = None
    verdict_color = ""
    if raw_verdict == "unclear":
        detail = f"Recorded aspect: {expected_label}. No points lost." if expected_label else "Marked as unclear. No points lost."
        verdict = None
        status_label = "Unclear"
    elif raw_verdict == "right":
        detail = (
            "Matches community consensus."
            if ans.kind == OrientGameAnswer.Kind.OPEN
            else (
                "Matches the recorded non-beetle label."
                if expected_key in orient_game_rules.NON_BEETLE_KEYS
                else f"Matches the recorded {expected_label.lower()} view."
            )
        )
        verdict = "right"
        agreement_score = 1.0
        verdict_color = game_agreement.VIBRANT_GREEN
        status_label = ""
    elif raw_verdict == "partly":
        detail = (
            f"Partial overlap with recorded aspect ({expected_label})."
            if expected_label
            else "Partial overlap with consensus."
        )
        verdict = "partly"
        agreement_score = overlap
        verdict_color = orient_game_rules.partly_verdict_color(overlap)
        status_label = ""
    elif raw_verdict == "wrong":
        detail = f"Recorded as {expected_label}." if expected_label else ""
        verdict = "wrong"
        agreement_score = 0.0
        verdict_color = game_agreement.VIBRANT_RED
        status_label = ""
    else:
        detail = "Saved for review. Bonus points arrive once consensus settles."
        verdict = None
        status_label = "Submitted for review"
        p_agree, p_disagree = orient_game_scores.peer_agreement_for_answer(
            ans.beetle_id,
            ans.player_id,
            ans.choice,
            peer_votes_map=peer_votes_map,
            for_points=False,
        )
        agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
        verdict_color = game_agreement.gradient_color(agreement_score)

    taxonomy = None if expected_key in orient_game_rules.NON_BEETLE_KEYS else game_taxonomy.roi_taxonomy(
        roi, player_id=ans.player_id, opinions=opinions,
    )
    if taxonomy and not species_name:
        species_name = taxonomy.get("species") or taxonomy.get("genus") or ""
    if ans.kind == OrientGameAnswer.Kind.CHECK:
        consensus_source = "truth"
    elif expected_key or (verdict_obj and verdict_obj.answers > 1):
        consensus_source = "players"
    else:
        consensus_source = ""

    scored = verdict in ("right", "partly", "wrong")
    lost_val = abs(pts) if pts < 0 else 0.0
    losses = {"kind": "orient", "earned": pts, "lost": round(lost_val, 1)} if (scored or abs(pts) > 1e-9) else None

    return {
        "id": f"orient-{ans.pk}",
        "row_id": ans.pk,
        "mode": "orient",
        "mode_label": filters.game_name("orient"),
        "skipped": False,
        "scored": scored,
        "held": False,
        "verdict": verdict,
        "agreement_score": agreement_score,
        "verdict_color": verdict_color,
        "consensus_source": consensus_source,
        "status_label": status_label,
        "points": pts,
        "losses": losses,
        "sides": [],
        "orient": {
            "row_id": ans.pk,
            "choice_label": choice_label,
            "expected_label": expected_label,
            "species_name": species_name,
            "taxonomy": taxonomy,
            "consensus_source": consensus_source,
            "headline": choice_label,
            "detail": detail,
            "crop_small": crop_small,
            "crop_large": crop_large,
            "aspect_ratio": game_crops.aspect(roi) if roi else None,
            "whole_url": whole_url,
            "box": box,
            "roi_id": str(roi.id) if roi else "",
            "image_id": str(roi.image_asset_id) if (roi and roi.image_asset_id) else "",
            "verified": bool(roi and roi.bbox_is_validated and roi.taxon),
            "report": _report_dict(report),
        },
    }


def _morph_locate_item(ans, player_reports, beetles_by_id, viewer_user):
    """Serialize one Morphology Map (CHECK_PHOTO) MorphGameAnswer for the full visual review."""
    looked = morph_game.look(ans)
    shown = ans.shown if isinstance(ans.shown, dict) else {}
    beetle_id = ans.beetle_id or shown.get("beetle_id") or ""
    roi = beetles_by_id.get(str(beetle_id))
    is_owner = viewer_user is not None and viewer_user.pk == ans.player_id
    photo = looked.get("photo") or {}
    crop_small = photo.get("small", "") if (is_owner and beetle_id) else ""
    crop_large = photo.get("large", "") if (is_owner and beetle_id) else ""
    whole_url = image_previews.best_url_for(roi, viewer_user) if roi else ""
    box = _roi_box(roi)
    report = player_reports.get(roi.id) if roi else None
    pts = round(float(ans.points or 0.0), 1)
    skipped = ans.choice == MorphGameAnswer.Choice.SKIP

    raw_verdict = looked.get("verdict")
    if skipped:
        verdict = None
        status_label = ""
    elif raw_verdict == "partly":
        verdict = "partly"
        status_label = ""
    elif ans.right is True or ans.pin_hit is True or raw_verdict in ("right", "not_visible_agreed"):
        verdict = "right"
        status_label = ""
    elif ans.right is False or ans.pin_hit is False or raw_verdict in ("wrong", "pin_missed"):
        verdict = "wrong"
        status_label = ""
    else:
        verdict = None
        status_label = "Submitted for review"

    scored = verdict in ("right", "partly", "wrong")
    lost_val = abs(pts) if pts < 0 else 0.0
    losses = {"kind": "morph_locate", "earned": pts, "lost": round(lost_val, 1)} if (scored or abs(pts) > 1e-9) else None

    species_name = looked.get("species_name") or (
        roi.taxon.scientific_name if (roi and roi.taxon and roi.taxon.scientific_name) else ""
    )
    cons_pin = looked.get("consensus_pin")
    cons_out = None
    if isinstance(cons_pin, dict) and not cons_pin.get("not_visible") and cons_pin.get("x") is not None and cons_pin.get("y") is not None:
        cons_out = {
            "x": float(cons_pin["x"]),
            "y": float(cons_pin["y"]),
            "radius": float(cons_pin.get("radius") or looked.get("radius") or 0.14),
            "curator_verified": bool(cons_pin.get("curator_verified")),
        }

    user_pin = looked.get("user_pin")
    user_pin_out = (
        {"x": float(user_pin["x"]), "y": float(user_pin["y"])}
        if isinstance(user_pin, dict) and user_pin.get("x") is not None and user_pin.get("y") is not None
        else None
    )

    review_pins = [
        {
            "slot": p["slot"],
            "label": str(p.get("label", p["slot"] + 1)),
            "x": float(p["x"]),
            "y": float(p["y"]),
            "is_chosen": bool(p.get("is_chosen")),
            "is_target": bool(p.get("is_target")),
            "is_hit": p.get("is_hit"),
        }
        for p in (looked.get("review_pins") or ())
    ]

    community_pins = [
        {
            "x": float(p["x"]),
            "y": float(p["y"]),
            "n": int(p.get("n") or 1),
        }
        for p in (looked.get("community_pins") or ())
        if isinstance(p, dict) and p.get("x") is not None and p.get("y") is not None
    ]
    community_pin_count = int(looked.get("community_pin_count") or 0)
    chosen_slots = [int(s) for s in (looked.get("chosen_slots") or ())]

    return {
        "id": f"morph-locate-{ans.pk}",
        "row_id": ans.pk,
        "mode": "morph_locate",
        "mode_label": filters.game_name("morph_locate"),
        "skipped": skipped,
        "scored": scored,
        "held": False,
        "verdict": verdict,
        "agreement_score": None if skipped else looked.get("agreement_score"),
        "verdict_color": "" if skipped else (looked.get("verdict_color") or ""),
        "consensus_source": "players" if looked.get("consensus_is_community") else ("truth" if verdict == "right" else ""),
        "status_label": status_label,
        "points": pts,
        "losses": losses,
        "sides": [],
        "morph_locate": {
            "row_id": ans.pk,
            "body_part": _capitalize(looked.get("body_part_display") or ans.body_part or ans.body_region) or "Anatomy",
            "species_name": species_name,
            "species_url": looked.get("species_url") or "",
            "taxonomy": looked.get("taxonomy"),
            "consensus_is_community": bool(looked.get("consensus_is_community")),
            "character_label": looked.get("character_label") or "",
            "recorded_state": looked.get("recorded_state") or "",
            "picked_label": looked.get("picked_label") or "",
            "verdict_text": looked.get("verdict_text") or "",
            "is_pin_only": bool(looked.get("is_pin_only")),
            "is_pin_review": bool(looked.get("is_pin_review")),
            "chosen_slots": chosen_slots,
            "pin_hit": ans.pin_hit,
            "user_pin": user_pin_out,
            "consensus_pin": cons_out,
            "community_pins": community_pins,
            "community_pin_count": community_pin_count,
            "review_pins": review_pins,
            "crop_small": crop_small,
            "crop_large": crop_large,
            "aspect_ratio": photo.get("ar"),
            "whole_url": whole_url,
            "box": box,
            "roi_id": str(roi.id) if roi else str(beetle_id),
            "image_id": str(roi.image_asset_id) if (roi and roi.image_asset_id) else "",
            "verified": bool(roi and roi.bbox_is_validated and roi.taxon),
            "report": _report_dict(report),
        },
    }


def _morph_pair_item(ans, player_reports, beetles_by_id, viewer_user):
    """Serialize one Morphology Picker (MATCH_BEETLE) MorphGameAnswer for the full visual review."""
    looked = morph_game.look(ans)
    shown = ans.shown if isinstance(ans.shown, dict) else {}
    raw_slots = shown.get("slots") or []
    is_owner = viewer_user is not None and viewer_user.pk == ans.player_id
    pts = round(float(ans.points or 0.0), 1)
    skipped = ans.choice == MorphGameAnswer.Choice.SKIP

    tiles = []
    match_photos = looked.get("match_photos") or []
    for p in match_photos:
        slot_idx = p["slot"]
        raw_slot = raw_slots[slot_idx] if 0 <= slot_idx < len(raw_slots) and isinstance(raw_slots[slot_idx], dict) else {}
        bid = str(raw_slot.get("beetle_id") or "")
        roi = beetles_by_id.get(bid)
        report = player_reports.get(roi.id) if roi else None
        is_target = bool(p.get("is_target"))
        is_mine = bool(p.get("is_mine"))
        is_flagged = bool(p.get("is_flagged"))
        is_nv = bool(p.get("is_not_visible"))
        cons_nv = bool(p.get("consensus_not_visible"))
        cons_pin = p.get("consensus_pin")
        cons_dot = (
            {
                "x": float(cons_pin["x"]),
                "y": float(cons_pin["y"]),
                "curator_verified": bool(cons_pin.get("curator_verified")),
            }
            if isinstance(cons_pin, dict) and not cons_pin.get("not_visible") and cons_pin.get("x") is not None and cons_pin.get("y") is not None
            else None
        )
        tiles.append({
            "slot": slot_idx,
            "species_name": p.get("species_name") or "",
            "species_url": p.get("species_url") or "",
            "taxonomy": p.get("taxonomy"),
            "recorded_state": p.get("recorded_state") or "",
            "state_display": p.get("state_display") or p.get("recorded_state") or "Unknown",
            "crop_small": p.get("small", "") if (is_owner and bid) else "",
            "crop_large": p.get("large", "") if (is_owner and bid) else "",
            "aspect_ratio": p.get("ar"),
            "whole_url": image_previews.best_url_for(roi, viewer_user) if roi else "",
            "box": _roi_box(roi),
            "is_target": is_target,
            "is_mine": is_mine,
            "is_flagged": is_flagged,
            "is_missed": bool(is_target and not is_mine and not is_nv and not cons_nv and not is_flagged and not skipped),
            "is_not_visible": is_nv,
            "consensus_pin": cons_dot,
            "roi_id": str(roi.id) if roi else bid,
            "image_id": str(roi.image_asset_id) if (roi and roi.image_asset_id) else "",
            "verified": bool(roi and roi.bbox_is_validated and roi.taxon),
            "report": _report_dict(report),
        })

    if skipped:
        verdict = None
        status_label = ""
    elif tiles:
        targets = [t for t in tiles if t["is_target"] and not t["is_not_visible"] and not t["is_flagged"]]
        right_picks = [t for t in tiles if t["is_target"] and t["is_mine"]]
        wrong_picks = [t for t in tiles if not t["is_target"] and t["is_mine"]]
        if ans.right is True and not wrong_picks and (not targets or len(right_picks) >= len(targets)):
            verdict = "right"
            status_label = ""
        elif right_picks and not wrong_picks and len(right_picks) < len(targets):
            verdict = "partly"
            status_label = ""
        elif right_picks and wrong_picks and pts > 0:
            verdict = "partly"
            status_label = ""
        elif ans.right is False or looked.get("verdict") == "wrong":
            verdict = "wrong"
            status_label = ""
        elif ans.right is True or looked.get("verdict") == "right":
            verdict = "right"
            status_label = ""
        else:
            verdict = None
            status_label = "Submitted for review"
    else:
        if ans.right is True:
            verdict = "right"
            status_label = ""
        elif ans.right is False:
            verdict = "wrong"
            status_label = ""
        else:
            verdict = None
            status_label = "Submitted for review"

    scored = verdict in ("right", "partly", "wrong")
    lost_val = abs(pts) if pts < 0 else 0.0
    losses = {"kind": "morph_pair", "earned": pts, "lost": round(lost_val, 1)} if (scored or abs(pts) > 1e-9) else None

    return {
        "id": f"morph-pair-{ans.pk}",
        "row_id": ans.pk,
        "mode": "morph_pair",
        "mode_label": filters.game_name("morph_pair"),
        "skipped": skipped,
        "scored": scored,
        "held": False,
        "verdict": verdict,
        "agreement_score": None if skipped else looked.get("agreement_score"),
        "verdict_color": "" if skipped else (looked.get("verdict_color") or ""),
        "status_label": status_label,
        "points": pts,
        "losses": losses,
        "sides": [],
        "morph_pair": {
            "row_id": ans.pk,
            "trait_title": looked.get("trait_title") or _capitalize(ans.body_part or "Trait"),
            "body_part": _capitalize(looked.get("body_part_display") or ans.body_part),
            "recorded_state": looked.get("recorded_state") or "",
            "picked_label": looked.get("picked_label") or "",
            "verdict_text": "Skipped." if skipped else (looked.get("verdict_text") or ""),
            "tiles": tiles,
        },
    }


def _fact_species_url(ans):
    if not ans.subject:
        return ""
    try:
        anchor = f"kg-{ans.section}" if ans.section else ""
        return taxon_links.subject_browser_url(ans.subject, anchor=anchor)
    except Exception:
        return ""


def _fact_verdict_text(verdict, made, settled, is_mcq, is_recall):
    if verdict == "recall_right":
        return "Correct. You remembered this fact from your earlier reading."
    if verdict == "recall_wrong":
        return "Not quite. Missing a memory check costs nothing."
    if verdict == "passed":
        if made:
            return "Correct. Those options were made up as a check." if is_mcq else "Correct. This statement was made up as a check."
        return "Correct. This fact is validated." if settled else "Correct. Matches our record."
    if verdict == "failed":
        if made:
            return "Not quite. Those options were made up as a check." if is_mcq else "Not quite. This statement was made up as a check."
        if settled == "editor":
            return "Not quite. This fact was validated by a curator."
        if settled == "readers":
            return "Not quite. This fact was validated by readers."
        return "Not quite. Did not match the check."
    if verdict == "missed":
        return "This check did not match our record, but costs nothing."
    if verdict == "wrong_opt":
        return "Not quite. Another option matched our record."
    if verdict == "matched":
        return "Matches validated consensus."
    if verdict == "other":
        return "Validated differently by reviewers. Costs nothing."
    if is_recall:
        return "Memory check recorded."
    return "Saved for review while other readers check this source."


def _fact_item(ans, fact_tax_map=None):
    """Serialize one FactGameAnswer defensively for the full visual review."""
    shown = ans.shown if isinstance(ans.shown, dict) else {}
    pts = round(float(ans.points or 0.0), 1)
    is_skip = ans.choice == FactGameAnswer.Choice.SKIP
    is_no_access = ans.choice == FactGameAnswer.Choice.NO_ACCESS
    skipped = is_skip or is_no_access
    section_label = _SECTION_LABELS.get(ans.section) or _capitalize(ans.section) or "Fact"
    is_recall = not ans.source_shown

    species_name = str(shown.get("name") or "").strip()
    citation = str(shown.get("citation") or "").strip()
    where = str(shown.get("where") or "").strip()
    source_link = _safe_http_url(shown.get("link")) if not is_recall else ""
    stmt = shown.get("statement") if isinstance(shown.get("statement"), dict) else {}
    statement_what = fact_game.SAYS.get(ans.predicate, section_label)
    if ans.section == "size" and shown.get("aspect"):
        statement_what = str(shown["aspect"]).capitalize() + (f" ({shown['sex']})" if shown.get("sex") else "")
    statement_value = str(stmt.get("text") or "").strip()
    statement_italic = ans.section not in ("places", "size")

    is_mcq = False
    mcq_options = []
    made = ans.kind == FactGameAnswer.Kind.MADE
    settled = ans.settled or ""
    verdict_text = ""
    looked_agreement_score = None
    looked_verdict_color = ""
    looked_verdict = ""
    can_flag = False
    sent = ans.flag == FactGameAnswer.Flag.SENT
    flag_fact_text = ""
    flag_reason = ""
    flag_note = str(ans.text or "")

    if (
        not skipped
        and ans.choice in fact_game_rules.JUDGED
        and ans.predicate in fact_game.SAYS
        and "name" in shown
        and (is_recall or "citation" in shown)
    ):
        looked = fact_game.look(ans)
        q = looked.get("question") or {}
        says = looked.get("says") or {}
        species_name = q.get("name") or species_name
        citation = q.get("citation") or citation
        where = q.get("where") or where
        source_link = _safe_http_url(q.get("link")) if not is_recall else ""
        statement_what = says.get("what") or statement_what
        statement_value = says.get("value") or statement_value
        statement_italic = bool(says.get("italic", statement_italic))
        is_mcq = bool(looked.get("is_mcq"))
        made = bool(looked.get("made"))
        settled = looked.get("settled") or settled
        looked_agreement_score = looked.get("agreement_score")
        looked_verdict_color = looked.get("verdict_color") or ""
        looked_verdict = looked.get("verdict") or ""
        can_flag = bool(looked.get("can_flag"))
        sent = bool(looked.get("sent"))
        flag_fact_text = looked.get("flag_fact_text") or ""
        flag_reason = looked.get("reason") or ""
        verdict_text = _fact_verdict_text(looked_verdict, made, settled, is_mcq, is_recall)
        for opt in looked.get("mcq_options") or ():
            mcq_options.append({
                "text": opt.get("text") or "",
                "species": opt.get("species") or "",
                "species_url": opt.get("species_url") or "",
                "sex": opt.get("sex") or "",
                "relation": opt.get("relation") or "",
                "value": opt.get("value") or "",
                "italic": bool(opt.get("italic")),
                "mine": bool(opt.get("mine")),
                "is_candidate": bool(opt.get("is_candidate")),
                "is_none": bool(opt.get("is_none")),
            })
    elif is_skip:
        verdict_text = ""
    elif is_no_access:
        verdict_text = ""
    else:
        if ans.proof is True or ans.right is True:
            verdict_text = "Correct."
        elif ans.proof is False or ans.right is False:
            verdict_text = "Not quite."
        else:
            verdict_text = "Saved for review while other readers check this source."

    if skipped:
        verdict = None
        status_label = "Could not open source" if is_no_access else ""
    elif looked_verdict == "other":
        verdict = None
        status_label = "Recorded"
    elif ans.proof is True or ans.right is True:
        verdict = "right"
        status_label = ""
    elif ans.proof is False or ans.right is False:
        verdict = "wrong"
        status_label = ""
    else:
        verdict = None
        status_label = "Submitted for review"

    if skipped:
        your_answer = ""
    elif is_mcq and ans.choice in (FactGameAnswer.Choice.NO, FactGameAnswer.Choice.ABSENT):
        your_answer = "None of the above are in the source"
    elif ans.picked:
        your_answer = ans.picked
    else:
        your_answer = _FACT_CHOICE_LABELS.get(ans.choice, ans.choice)

    scored = verdict in ("right", "wrong")
    lost_val = abs(pts) if pts < 0 else 0.0
    losses = {"kind": "source", "earned": pts, "lost": round(lost_val, 1)} if (scored or abs(pts) > 1e-9) else None

    sp_url = _fact_species_url(ans)
    is_reader_consensus = settled == fact_game_rules.READERS
    if skipped or looked_verdict == "other":
        fact_agr_score = None
        fact_v_color = ""
    elif looked_verdict_color:
        fact_agr_score = looked_agreement_score
        fact_v_color = looked_verdict_color
    elif verdict == "right":
        fact_agr_score = 1.0
        fact_v_color = game_agreement.VIBRANT_GREEN
    elif verdict == "wrong":
        fact_agr_score = 0.0
        fact_v_color = game_agreement.VIBRANT_RED
    else:
        fact_agr_score = looked_agreement_score
        fact_v_color = game_agreement.gradient_color(fact_agr_score)

    return {
        "id": f"source-{ans.pk}",
        "row_id": ans.pk,
        "mode": "source",
        "mode_label": filters.game_name("source"),
        "skipped": skipped,
        "scored": scored,
        "held": False,
        "paid": bool(ans.paid),
        "fact_verdict": looked_verdict,
        "verdict": verdict,
        "agreement_score": fact_agr_score,
        "verdict_color": fact_v_color,
        "consensus_source": "players" if (is_reader_consensus and verdict == "right") else ("truth" if verdict == "right" else ""),
        "status_label": status_label,
        "points": pts,
        "losses": losses,
        "sides": [],
        "fact": {
            "row_id": ans.pk,
            "is_recall": is_recall,
            "section_label": section_label,
            "species_name": species_name,
            "species_url": sp_url,
            "taxonomy": None,
            "is_reader_consensus": is_reader_consensus,
            "citation": citation,
            "where": where,
            "source_link": source_link,
            "statement_what": statement_what,
            "statement_value": statement_value,
            "statement_italic": statement_italic,
            "is_mcq": is_mcq,
            "mcq_options": mcq_options,
            "made": made,
            "settled": settled,
            "your_answer": your_answer,
            "verdict_text": verdict_text,
            "can_flag": can_flag,
            "sent": sent,
            "flag_fact_text": flag_fact_text,
            "flag_reason": flag_reason,
            "flag_note": flag_note,
            "paid": bool(ans.paid),
        },
    }


def _serialize_extra_items(extra_items, player, viewer_user):
    """Batch-hydrate and serialize non-classic _ExtraItem entries into ``[(ts, order, pk, dict), ...]``."""
    if not extra_items:
        return []

    orient_ids = [it.obj.pk for it in extra_items if it.mode == "orient"]
    morph_ids = [it.obj.pk for it in extra_items if it.mode in ("morph_locate", "morph_pair")]
    fact_ids = [it.obj.pk for it in extra_items if it.mode == "source"]

    orient_map = {}
    if orient_ids:
        orient_map = {
            row.pk: row
            for row in OrientGameAnswer.objects.filter(pk__in=orient_ids).select_related("beetle__taxon", "beetle__image_asset")
        }

    morph_map = {}
    if morph_ids:
        morph_map = {row.pk: row for row in MorphGameAnswer.objects.filter(pk__in=morph_ids)}

    fact_map = {}
    if fact_ids:
        fact_map = {row.pk: row for row in FactGameAnswer.objects.filter(pk__in=fact_ids)}

    # Collect all referenced Beetles UUIDs across orient + morph for 1 bulk Beetles + 1 bulk GameReport query
    beetle_id_strs = set()
    orient_beetle_ids = []
    for row in orient_map.values():
        if row.beetle_id:
            orient_beetle_ids.append(row.beetle_id)
            beetle_id_strs.add(str(row.beetle_id))
    for row in morph_map.values():
        shown = row.shown if isinstance(row.shown, dict) else {}
        if row.format == MorphGameAnswer.Format.CHECK_PHOTO:
            bid = row.beetle_id or shown.get("beetle_id") or ""
            if bid:
                beetle_id_strs.add(str(bid))
        elif row.format == MorphGameAnswer.Format.MATCH_BEETLE:
            for s in shown.get("slots") or ():
                if isinstance(s, dict) and s.get("beetle_id"):
                    beetle_id_strs.add(str(s["beetle_id"]))

    parsed_bids = [b for b in (morph_game._parse_uuid(s) for s in beetle_id_strs) if b is not None]
    beetles_by_id = {}
    if parsed_bids:
        beetles_by_id = {
            str(k): v
            for k, v in Beetles.objects.select_related("taxon", "image_asset").in_bulk(parsed_bids).items()
        }
    player_reports = {}
    if parsed_bids:
        player_reports = {
            r.roi_id: r
            for r in GameReport.objects.filter(reporter=player, roi_id__in=parsed_bids).order_by("created_at")
        }

    verdicts_map = orient_game_scores._verdicts_for_rois(orient_beetle_ids) if orient_beetle_ids else {}
    decisions_map = orient_game_scores._latest_review_decisions(orient_beetle_ids) if orient_beetle_ids else {}
    opinions = game_taxonomy.batch_opinions(beetles_by_id.values(), player_id=player.pk) if beetles_by_id else None
    orient_peers_map = orient_game_scores.peer_votes_by_roi(orient_beetle_ids) if orient_beetle_ids else {}

    out = []
    for it in extra_items:
        if it.mode == "orient":
            row = orient_map.get(it.obj.pk)
            if row is not None:
                out.append((it.answered_at, 1, row.pk, _orient_item(row, player_reports, viewer_user, verdicts_map, decisions_map, opinions=opinions, peer_votes_map=orient_peers_map)))
        elif it.mode == "morph_locate":
            row = morph_map.get(it.obj.pk)
            if row is not None:
                out.append((it.answered_at, 1, row.pk, _morph_locate_item(row, player_reports, beetles_by_id, viewer_user)))
        elif it.mode == "morph_pair":
            row = morph_map.get(it.obj.pk)
            if row is not None:
                out.append((it.answered_at, 1, row.pk, _morph_pair_item(row, player_reports, beetles_by_id, viewer_user)))
        elif it.mode == "source":
            row = fact_map.get(it.obj.pk)
            if row is not None:
                out.append((it.answered_at, 1, row.pk, _fact_item(row)))
    return out


def _merge_losses(base_losses, extra_review_items, has_non_beetle):
    """Combine classic loss_summary with non-classic sitting items into the game_losses.html contract."""
    mode_lost = defaultdict(float)
    for row in base_losses.get("by_mode") or ():
        if row.get("lost"):
            mode_lost[row["key"]] += float(row["lost"])

    classic_checked = int(base_losses.get("answers") or 0)
    classic_wrong = (
        sum(int(r.get("wrong") or 0) for r in base_losses.get("ranks") or ())
        + sum(int(r.get("count") or 0) for r in base_losses.get("pair") or () if r.get("kind") in ("too_close", "wrong"))
        + sum(int(r.get("wrong") or 0) for r in base_losses.get("odd") or ())
        + sum(int(r.get("wrong") or 0) for r in base_losses.get("select") or ())
    )

    extra_checked = 0
    extra_wrong = 0
    for item in extra_review_items:
        pts = float(item.get("points") or 0.0)
        verdict = item.get("verdict")
        if verdict in ("right", "partly", "wrong") or pts < 0:
            extra_checked += 1
        if verdict == "wrong" or pts < 0:
            extra_wrong += 1
        if pts < 0:
            mode_lost[item["mode"]] += abs(pts)

    by_mode = []
    for key, name, _lvl, _perk, icon in game_levels.ALL_GAME_MODES:
        raw_lost = mode_lost.get(key, 0.0)
        clean = _clean_loss(raw_lost)
        if clean > 0:
            by_mode.append({
                "key": key,
                "name": name,
                "icon": icon,
                "lost": clean,
                "share_pct": 0,
                "bar_width_pct": 0,
                "is_top": False,
            })

    by_mode.sort(key=lambda r: (-float(r["lost"]), r["name"]))
    total_lost = _clean_loss(sum(float(r["lost"]) for r in by_mode))
    max_lost = max((float(r["lost"]) for r in by_mode), default=0.0)
    top_marked = False
    for row in by_mode:
        lost_val = float(row["lost"])
        row["share_pct"] = round(100 * lost_val / float(total_lost)) if total_lost > 0 and lost_val > 0 else 0
        row["bar_width_pct"] = max(4, round(100 * lost_val / max_lost)) if max_lost > 0 and lost_val > 0 else 0
        is_top = bool(max_lost > 0 and lost_val == max_lost and not top_marked)
        if is_top:
            top_marked = True
        row["is_top"] = is_top

    return {
        **base_losses,
        "answers": classic_checked + extra_checked,
        "wrong": classic_wrong + extra_wrong,
        "lost": total_lost,
        "by_mode": by_mode,
        "has_non_beetle": has_non_beetle,
    }


def _subtitle_for_modes(modes_present, fallback_label):
    if len(modes_present) == 1:
        return filters.game_name(next(iter(modes_present))) or fallback_label
    if len(modes_present) > 1:
        return f"{len(modes_present)} game types"
    return fallback_label


def round_session_feedback(rnd, mode="", viewer=None):
    """
    Full visual feedback for a finished GameRound, automatically interleaving any non-classic
    Aspect / Morphology / Fact Check answers played during the same Mixed sitting when ``mode`` is empty.
    """
    viewer_user = viewer if viewer is not None else rnd.player
    fb = game_feedback.round_feedback(rnd, mode=mode, viewer=viewer_user)
    for item in fb["items"]:
        item["mode_label"] = filters.game_name(item["mode"])

    ans_qs = rnd.answers.filter(mode=mode) if mode else rnd.answers.all()
    classic_times = dict(ans_qs.values_list("index", "answered_at"))
    starts = [t for t in (*classic_times.values(), rnd.finished_at) if t is not None]
    if rnd.started_at is not None and rnd.finished_at is not None and rnd.started_at <= rnd.finished_at:
        starts.append(rnd.started_at)
    base_started_at = min(starts) if starts else rnd.finished_at

    if mode:
        fb["has_extra_modes"] = False
        fb["has_non_beetle"] = False
        fb["modes_present"] = {mode}
        fb["started_at"] = base_started_at
        fb["finished_at"] = rnd.finished_at
        fb["subtitle_label"] = filters.game_name(mode)
        return fb

    extras = unified.merged_extras_for_round(rnd)
    if not extras:
        classic_modes = {it["mode"] for it in fb["items"]}
        fb["has_extra_modes"] = False
        fb["has_non_beetle"] = False
        fb["modes_present"] = classic_modes
        fb["started_at"] = base_started_at
        fb["finished_at"] = rnd.finished_at
        fallback = game_levels.GAME_NAMES.get(rnd.mode, "")
        fb["subtitle_label"] = _subtitle_for_modes(classic_modes, fallback)
        return fb

    # Interleave classic items with merged non-classic items chronologically
    timeline = []
    for item in fb["items"]:
        ts = classic_times.get(item["index"]) or rnd.finished_at
        timeline.append((ts, 0, item["index"], item))

    serialized_extras = _serialize_extra_items(extras, rnd.player, viewer_user)
    extra_dicts = [entry[3] for entry in serialized_extras]
    timeline.extend(serialized_extras)
    timeline.sort(key=lambda t: (t[0], t[1], t[2]))

    all_items = [t[3] for t in timeline]
    scored = sum(1 for it in all_items if it.get("verdict") in ("right", "partly", "wrong"))
    right = sum(1 for it in all_items if it.get("verdict") == "right")
    modes_present = {it["mode"] for it in all_items if not it.get("skipped")} or {it["mode"] for it in all_items}
    has_non_beetle = any(it["mode"] == "source" for it in all_items)
    started_at = min([base_started_at, *(it.answered_at for it in extras)])
    finished_at = max([rnd.finished_at, *(it.answered_at for it in extras)])

    fb["items"] = all_items
    fb["scored"] = scored
    fb["right"] = right
    fb["losses"] = _merge_losses(fb["losses"], extra_dicts, has_non_beetle)
    fb["has_extra_modes"] = True
    fb["has_non_beetle"] = has_non_beetle
    fb["modes_present"] = modes_present
    fb["started_at"] = started_at
    fb["finished_at"] = finished_at
    fb["subtitle_label"] = _subtitle_for_modes(modes_present, "Mixed")
    return fb


def sitting_session_feedback(player, mode, anchor_id, only="", viewer=None):
    """
    Full visual feedback for a standalone non-classic sitting (Aspect, Morphology Map,
    Morphology Picker, Fact Check, or a multi-mode sitting of those modes). Returns None if not found.
    """
    sitting = unified.standalone_sitting_items(player, mode, anchor_id, only=only)
    if sitting is None:
        return None
    viewer_user = viewer if viewer is not None else player
    serialized = _serialize_extra_items(sitting["items"], player, viewer_user)
    serialized.sort(key=lambda t: (t[0], t[1], t[2]))
    all_items = [t[3] for t in serialized]
    scored = sum(1 for it in all_items if it.get("verdict") in ("right", "partly", "wrong"))
    right = sum(1 for it in all_items if it.get("verdict") == "right")
    has_non_beetle = any(it["mode"] == "source" for it in all_items)
    empty_base = {
        "answers": 0,
        "ranks": [],
        "pair": [],
        "odd": [],
        "select": [],
        "tip": None,
        "lost": 0,
        "by_mode": [],
    }
    losses = _merge_losses(empty_base, all_items, has_non_beetle)
    modes_present = sitting["modes_present"]
    return {
        "items": all_items,
        "scored": scored,
        "right": right,
        "losses": losses,
        "has_extra_modes": True,
        "has_non_beetle": has_non_beetle,
        "modes_present": modes_present,
        "all_modes": sitting["all_modes"],
        "started_at": sitting["started_at"],
        "finished_at": sitting["finished_at"],
        "subtitle_label": _subtitle_for_modes(modes_present, filters.game_name(mode)),
    }
