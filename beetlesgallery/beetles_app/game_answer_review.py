"""
The review after an answer (#488): what the player said, what it earned, and what is known about the beetle.

The feed shows it as soon as an answer is saved (game_views.game_answer), and Back shows it again, also after a reload
(game_views.game_past_review). A validated beetle shows its true name and the points rank by rank, or tile by tile in
the grid games; a beetle nobody has validated yet shows what the other players and IBBI-AI say it is, and how sure
they are. Everything comes from the saved answer and its points (AnswerPoints), through the round review's helpers
(game_feedback), so the card always matches the score.

Every beetle on screen also gets its names at all four ranks (#541), shown on its photo: the true names of a validated
beetle, or, for one nobody has validated, the most likely name at each rank from the other players or IBBI-AI with how
sure they are. That gives every grid beetle away, so each one waits a while before it is scored for this player again
(game.held_back_ids), and then it no longer counts towards their accuracy or expertise (GameAnswer.seen_before).
The text under the photos stays short (#569): a headline and at most one line of what matters, such as the odd one or
the beetles missed; the names, rings and each tile's points are on the photos. Only one of the beetles the gallery needs
most has another line, which says why (game_useful).

What it never shows: any name for a skipped answer, or for one held while its name is checked.
"""
import math
import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.core.cache import cache
from django.db.models import Q

from . import game, game_agreement, game_crops, game_feedback, game_scoring, game_useful, image_previews, taxon_links
from .game import RANKS, game_setting
from .models import AnswerPoints, Beetles, GameAnswer, ModelPrediction
from .predictions import best_predictions, rank_tips
from .templatetags.beetle_tags import format_points_pts, format_signed_points

# How the points were made, for the player: anything not listed has no points to show yet ("pending")
BASIS = {AnswerPoints.Basis.TRUTH: "truth", AnswerPoints.Basis.CONSENSUS: "agreement"}
RUNG = dict(GameAnswer.PairAnswer.choices)                                        # "genus" -> "Same genus"
DEPTH_RUNG = {depth: RUNG[key] for key, depth in game.PAIR_DEPTH.items()}         # 2 -> "Same genus"
TRUTH_DEPTH = {name: depth for depth, name in game_scoring.DEPTH_NAME.items()}   # "same genus" (in the points) -> 2
# The ID type a name is shown with on the review card (#615): the colour says where it comes from
ID_LABEL = {"truth": "Validated ID", "ai": "AI ID", "players": "Player ID"}
VERDICT_LEAD = {"right": "Correct", "partly": "Partly correct", "wrong": "Not quite"}
JUDGED = ("right", "wrong", "missed", "clear")   # the Select all tiles scored against a validated name
SMALLEST_BURST = 0.2


def review(answer, item):
    """
    The review card of one saved answer, ready for JSON. ``item`` is its round item (``round.items[answer.index]``),
    which says how a pair was shown; a grid answer may carry its tiles already (game_scoring.grid_tiles).
    """
    row = _points_row(answer)
    skipped = answer.skipped or (answer.mode == "pair" and answer.pair_answer == "unsure")
    held = answer.score_hold and not skipped   # its name is being checked: not counted for now
    basis = "skip" if skipped else "held" if held else BASIS.get(row.basis if row else None, "pending")
    losses = game_feedback.answer_losses(answer, row) if row is not None and basis == "truth" else None
    shown = _shown(answer, item)
    images, other_rois = _images(answer, item, shown=shown, return_others=True)
    out = {
        "mode": answer.mode, "skipped": skipped, "reported": answer.skipped and answer.score_hold, "held": held,
        # "Seen before": on each photo it applies to (seen, per photo in the order shown; a grid marks its tiles, #600)
        "again": (answer.is_retry or answer.seen_before) and answer.mode not in ("odd", "select"),
        "images": images, "verdict": None, "agreement_score": None, "verdict_color": "",
        "points": _points(row, basis, losses),
        # a big grid's sharp crops load once a photo is zoomed, as in the feed (game_crops.BIG_GRID)
        "sharp_on_zoom": game_crops.sharp_on_zoom(item),
    }
    facts = {}
    if not (skipped or held):
        unvalidated = [r.id for r in shown if r is not None and not game_scoring.is_truth(r)]
        unvalidated += [m.id for more in other_rois for m in more if m is not None and not game_scoring.is_truth(m)]
        opinions = Opinions(answer.player_id, unvalidated)
        body, facts = BODIES[answer.mode](answer, item, basis, row, losses, opinions)
        out.update(body)
        out["beetles"] = _beetles(answer, shown, opinions)
        # Each additional photo of the same specimen carries its own AI / player / validated IDs so stepping through
        # the review gallery shows the prediction for the photo currently on screen, not only the primary one.
        for image, more in zip(images, other_rois):
            if image is not None and image.get("photos") and more:
                for photo_dict, m in zip(image["photos"], more):
                    photo_dict["beetle"] = _beetle_entry(m, opinions)
        _attach_taxon_urls(out, shown, other_rois)
        seen = game.seen_recently_ids(answer.player, [t.id for t in shown if t is not None],
                                      now=answer.answered_at, exclude=answer.pk)
        if answer.mode in ("odd", "select"):   # which tiles the player had seen before, each marked (#600)
            out["grid"]["seen"] = [i for i, t in enumerate(shown) if t is not None and t.id in seen]
        else:   # one photo, or each photo of a pair, marked on its own photo (#615): "seen" in the order shown
            # a retry is the answered beetle's own second go; the answer's seen_before covers the whole answer, not a photo
            out["seen"] = [t is not None and (t.id in seen or (bool(answer.is_retry) and t.id == answer.roi_id))
                           for t in shown]
        facts.update(_agreed(answer, row, basis, facts))
        agr_score, v_color = _verdict_appearance(answer, out, basis, row, losses)
        out["agreement_score"] = agr_score
        out["verdict_color"] = v_color
    out["headline"] = _headline(out)
    out["celebrate"] = _celebrate(out, facts)
    return out


def past(rnd, index):
    """The review of the answer at ``index`` in the round ``rnd`` (Back, after a reload), or None if there is none."""
    answer = (rnd.answers.select_related("roi__taxon", "roi__image_asset", "roi_b__taxon", "roi_b__image_asset", "points")
              .filter(index=index).first())
    if answer is None:
        return None
    if answer.tiles:   # the grid's beetles at once, with their photos
        found = Beetles.objects.select_related("taxon", "image_asset").in_bulk([uuid.UUID(str(t)) for t in answer.tiles])
        answer._grid_tiles = [found.get(uuid.UUID(str(t))) for t in answer.tiles]
    return review(answer, rnd.items[index] if index < len(rnd.items) else {})


def confetti_size(points):
    """
    How big the confetti is for an answer's points, 0.2 to 1: on a log scale, so a small win still shows and the
    biggest are worth aiming for, full size from GAME_CONFETTI_FULL_POINTS (by default what a fully correct species
    identification earns). The points already grow with how hard the task was.
    """
    full = game_setting("GAME_CONFETTI_FULL_POINTS", None) or (
        sum(game_scoring.RANK_POINTS.values()) * game_scoring.classify_weight())
    if points <= 0 or full <= 0:
        return SMALLEST_BURST
    return round(min(1.0, max(SMALLEST_BURST, math.log1p(points) / math.log1p(full))), 2)


def celebrate_points(points, *, verified=True, complete=True, ai=False, players=False):
    """
    Classic confetti payload ``{"kind", "size", "colour"}`` for any game mode answer that earned positive points,
    using the exact same log-scaled size (``confetti_size``) and ID-type palette rules as ``_celebrate``:
    - ``verified=True``: curator-validated truth (``"green"``)
    - ``ai=True`` and ``players=True``: agrees with both AI and other players (``"blue purple"``)
    - ``ai=True``: agrees with an AI label (``"blue"``)
    - ``players=True``: agrees with other players or community consensus (``"purple"``)
    - Otherwise (unsettled open vote with no truth, AI, or peer agreement yet): neutral ``"grey"``
    Returns None whenever ``points <= 0``.
    """
    pts = float(points or 0.0)
    if pts <= 0:
        return None
    size = confetti_size(pts)
    if verified:
        kind = "validated" if complete else ("pop" if size <= POP_SIZE else "partial")
        colour = "green"
    elif ai and players:
        kind = "ai_players"
        colour = "blue purple"
    elif ai:
        kind = "ai"
        colour = "blue"
    elif players:
        kind = "pop" if size <= POP_SIZE else "players"
        colour = "purple"
    else:
        kind = "pop" if size <= POP_SIZE else "partial"
        colour = "grey"
    return {"kind": kind, "size": size, "colour": colour}


# ---------------------------------------------------------------------------
# Each game
# ---------------------------------------------------------------------------
def _classify(answer, item, basis, row, losses, opinions):
    """Rank by rank: the player's names next to the true name and what each rank earned, or next to what the other
    players (and how many proven experts among them) and IBBI-AI say, with why the beetle matters (game_useful)."""
    yours = game_feedback._answer_label(answer)
    if basis == "truth" and losses:
        truth = game_feedback._label(answer.roi.taxon) or {}
        ranks = [{"rank": r, "yours": yours[r], "truth": truth.get(r, ""), **losses["ranks"][r]} for r in RANKS]
        verdict = game_feedback._verdict(answer)
        complete = verdict == "right" and all(c["state"] != "stopped" for c in ranks)
        return {"verdict": verdict, "classify": {"ranks": ranks, "truth": _truth(answer.roi)}}, {"complete": complete}
    mine = game.answer_values({r: getattr(answer, r) for r in RANKS})
    said = opinions.said(answer.roi_id)
    votes = said["ranks"] if said else {}
    tips = opinions.tips(answer.roi_id)
    ranks = [{"rank": r, "yours": yours[r], "players": _players(votes.get(r), mine[r]), "ai": _bot(tips.get(r), mine[r])}
             for r in RANKS]
    return ({"classify": {"ranks": ranks, "truth": None, "players": said["players"] if said else 0,
                          "why": game_useful.why(answer.player, item)}},
            {"ai_agrees": _agrees_with_ai(mine, tips)})


def _pair(answer, item, basis, row, losses, opinions):
    """
    The rung the player chose, and either the true relation with both names, or the validated partner's name and
    what the other players and IBBI-AI say the other beetle is, with the rung that puts them on.
    """
    shown = [answer.roi_b, answer.roi] if item.get("flip") else [answer.roi, answer.roi_b]
    mine = game.PAIR_DEPTH.get(answer.pair_answer)
    data = {"said": RUNG.get(answer.pair_answer, ""), "truth": None, "state": None, "sides": [], "shared": None}
    if basis == "truth" and losses:
        depth = TRUTH_DEPTH.get(losses["truth"])
        data.update(truth=DEPTH_RUNG.get(depth), state=losses["state"], shared=_shared_rank(depth),
                    sides=[dict(_truth(roi), letter=letter, validated=True) for letter, roi in zip("AB", shown)])
        verdict = game_feedback._verdict(answer)
        return {"verdict": verdict, "pair": data}, {"complete": verdict == "right"}
    # On a pair nobody has fully validated, ``roi`` is the open one and ``roi_b`` its validated partner
    partner = answer.roi_b if game_scoring.is_truth(answer.roi_b) else None
    said = opinions.said(answer.roi_id)
    votes = {r: v for r, v in (said["ranks"] if said else {}).items() if v}
    tips = opinions.tips(answer.roi_id)
    least = game_setting("GAME_FEEDBACK_AI_MIN", 0.5)
    sure = {r: t for r, t in tips.items() if t["confidence"] >= least}   # only where IBBI-AI is sure sets its rung
    ai_relation = _relation({r: t["value"] for r, t in sure.items()}, partner)
    players_relation = _relation({r: v["value"] for r, v in votes.items()}, partner)
    # the rank the two probably share, from the players (else IBBI-AI): underlined on both photos (#600)
    data["shared"] = _shared_rank((players_relation or ai_relation or (None,))[0])
    for letter, roi in zip("AB", shown):
        if roi is None:
            continue
        if roi.id == answer.roi_id:
            side = {"letter": letter, "validated": False,
                    "players": _pair_view(votes, "support", players_relation, mine),
                    "ai": _pair_view(sure or tips, "confidence", ai_relation, mine)}
        else:
            side = dict(_truth(roi), letter=letter, validated=True) if partner else {"letter": letter, "validated": False}
        data["sides"].append(side)
    return {"pair": data}, {"ai_agrees": ai_relation is not None and ai_relation == (mine, True)}


def _shared_rank(depth):
    """The deepest rank a pair shares at a Similarity depth (-1 different subfamilies .. 3 same species), or None."""
    return RANKS[depth] if depth is not None and 0 <= depth < len(RANKS) else None


def _odd(answer, item, basis, row, losses, opinions):
    """
    Odd One Out: every beetle in the order shown, which ones were odd, the picks and what each earned, its name at the
    grid's rank, and for the beetles nobody has validated what the other players and IBBI-AI say about them, with a
    line naming the odd ones (_explain). Each tile carries its own state ("odd" for an odd one not picked, "right", "wrong", or "pick" on a beetle
    nobody has validated) and points, so a grid hiding several odd ones (#540) reads tile by tile like Select all; "odd"
    and "pick" are the first of "odds" and "picks".
    """
    tiles = game_scoring.grid_tiles(answer)
    rank, target = answer.grid_rank, (answer.grid_group or {}).get(answer.grid_rank, "")
    detail = (row.detail or {}) if row else {}
    picks = game.odd_picks(answer)
    right = detail.get("right") if basis == "truth" else None
    if answer.picks:   # every pick judged on its own beetle, each worth a share of the grid (game_scoring.odd_grid)
        grid = game.score_odd_grid(tiles, answer.picks, rank, answer.grid_group, answer.flagged)
        odds = [i for i, state in enumerate(grid["tiles"]) if state in ("right", "missed")]
        gain, cost = game_scoring.odd_tile_points(detail) if row else (None, None)
        votes = detail.get("votes") or {}
        states = {i: {"right": ("right", gain), "wrong": ("wrong", cost)}.get(
            grid["tiles"][i], ("pick", (votes.get(str(i)) or {}).get("points") if row else None)) for i in picks}
    else:   # one pick, from before (#540): the answer's points are all the pick's
        odds = [o for o in [_place(tiles, answer.roi_b_id)] if o is not None]
        states = {i: ("pick" if right is None else "right" if right else "wrong", _earned(row)) for i in picks}
    flagged = set(answer.flagged or [])
    views = _grid_views(tiles, opinions, rank, target)
    cells = []
    for i, tile in enumerate(tiles):
        if tile is None:   # gone since
            cells.append(None)
            continue
        if i in flagged:   # flagged while answering: out of the grid, nothing to say about it
            cells.append({"validated": False, "name": "", "state": "flagged", "points": None})
            continue
        validated = game_scoring.is_truth(tile)
        cell = {"validated": validated, "name": _name_at(tile, rank) if validated else "", "state": "", "points": None}
        if i in odds:
            cell["state"] = "odd"
        if i in states:
            state, points = states[i]
            cell.update(state=state, points=None if points is None else round(points, 2))
        if i in views:   # picking a beetle says it isn't one of the group: that pays once it is confirmed it isn't
            cell.update(views[i], pays=None if views[i]["in"] is None else not views[i]["in"])
        cells.append(cell)
    found = sum(1 for i in picks if i in odds)
    wrong = sum(1 for state, _ in states.values() if state == "wrong")
    first_odd = next((o for o in [_place(tiles, answer.roi_b_id)] if o in odds), odds[0] if odds else None)
    data = {"rank": rank, "target": target, "odd": first_odd, "pick": picks[0] if picks else None, "tiles": cells,
            "odd_name": _name_at(tiles[first_odd], rank) if first_odd is not None else "",
            "odds": odds, "picks": picks, "odd_names": [_name_at(tiles[o], rank) for o in odds],
            "found": found, "wrong": wrong, "count": len(picks),
            **_explain("odd", tiles, cells, set(picks) - flagged, rank, target)}
    least = game_setting("GAME_FEEDBACK_AI_MIN", 0.5)
    ais = [(views.get(i) or {}).get("ai") for i in picks if states[i][0] == "pick"]
    return ({"verdict": None if right is None else "right" if right else "wrong", "grid": data},
            {"complete": bool(right),
             "ai_agrees": bool(ais) and all(ai and ai["in"] is False and ai["sure"] >= least * 100 for ai in ais)})


def _select(answer, item, basis, row, losses, opinions):
    """
    Select all: every beetle in the order shown with its state (right, wrong, missed, clear, or a vote on one nobody
    has validated) and what it earned, its name at the grid's rank, and what the other players and IBBI-AI say about
    the unvalidated ones, with a line naming the beetles missed (_explain). The tiles add up to the grid's points (game_scoring.select_tile_points).
    """
    tiles = game_scoring.grid_tiles(answer)
    rank, target = answer.grid_rank, (answer.grid_group or {}).get(answer.grid_rank, "")
    detail = (row.detail or {}) if row else {}
    picked = set(answer.picks or [])
    scored = basis == "truth" and bool(losses) and bool(detail.get("tiles"))
    flagged = set(answer.flagged or [])
    states = detail["tiles"] if scored else ["flagged" if i in flagged else "vote" if i in picked else ""
                                             for i in range(len(tiles))]
    gain, cost = game_scoring.select_tile_points(detail) if scored else (0.0, 0.0)
    votes = detail.get("votes") or {}   # what each tap on a beetle nobody has validated earned by agreement
    views = _grid_views(tiles, opinions, rank, target)
    cells = []
    for i, tile in enumerate(tiles):
        if tile is None:
            cells.append(None)
            continue
        state = states[i] if i < len(states) else ""
        if state == "flagged" or i in flagged:   # flagged while answering: out of the grid
            cells.append({"validated": False, "name": "", "state": "flagged", "points": None})
            continue
        judged = state in JUDGED
        points = (gain if state == "right" else cost if state == "wrong" else 0.0 if judged
                  else (votes.get(str(i)) or {}).get("points") if state == "vote" and row else None)
        cell = {"validated": judged, "name": _name_at(tile, rank) if judged else "", "state": state,
                "points": None if points is None else round(points, 2)}
        if i in views:   # tapping a beetle says it is one of the group: that pays once it is confirmed it is
            cell.update(views[i], pays=views[i]["in"])
        cells.append(cell)
    data = {"rank": rank, "target": target, "lineage": game.select_lineage(answer.grid_group, rank), "tiles": cells,
            **{k: detail.get(k, 0) if scored else 0 for k in ("right", "wrong", "missed", "members")},
            **_explain("select", tiles, cells, picked - flagged, rank, target)}
    least = game_setting("GAME_FEEDBACK_AI_MIN", 0.5)
    taps = [views[i].get("ai") for i in picked if i in views]
    return ({"verdict": game_feedback.grid_verdict(detail) if scored else None, "grid": data},
            {"complete": scored and bool(detail.get("perfect")),
             "ai_agrees": bool(taps) and all(ai and ai["in"] and ai["sure"] >= least * 100 for ai in taps)})


BODIES = {"classify": _classify, "pair": _pair, "odd": _odd, "select": _select}


# ---------------------------------------------------------------------------
# A grid, beetle by beetle (#541)
# ---------------------------------------------------------------------------
def _explain(mode, tiles, cells, chosen, rank, target):
    """
    Adds "belongs" (to the grid's group: True or False on a validated beetle, None while nobody knows) and "chosen" to
    each tile, and returns {"note"}: at most one short line of what is worth learning, as a list of parts (text, and
    {"name", "rank"} for a name): Odd One Out names the odd ones ("Odd ones: images #2, #7 · Platypodinae", grouped by
    name), Find Them All the beetles of the group left out ("Missed image #4 · Ipini"). The numbers are the ones on
    the photos, said as image numbers: a bare "2 · Platypodinae" read as a count (player report, 2026-12-01).
    Everything else is on the photos: every name, the rings and each tile's points.
    """
    group = game._norm(target)
    odd_ones, missed = [], []
    for i, (tile, cell) in enumerate(zip(tiles, cells)):
        if tile is None or cell["state"] == "flagged":
            continue
        chose = i in chosen
        belongs = (game._norm(_name_at(tile, rank)) == group) if game_scoring.is_truth(tile) and group else None
        cell.update(belongs=belongs, chosen=chose)
        if belongs is False:
            odd_ones.append(i)
        elif belongs and not chose:   # one of the group, left out: missed in Find Them All
            missed.append(i)
    note = []
    if mode == "odd" and odd_ones:
        note = ["Odd ones: " if len(odd_ones) > 1 else "Odd one: "]   # several since #540
        names = {}   # name -> its places, in the order shown
        for i in odd_ones:
            names.setdefault(_name_at(tiles[i], rank), []).append(i)
        for n, (name, places) in enumerate(names.items()):
            note += ["; " if n else "", _photo_numbers(places) + " · ", _part(name, rank)]
    elif mode == "select" and missed:
        note = ["Missed " + _photo_numbers(missed) + " · ", _part(target, rank)]
    return {"note": note}


def _photo_numbers(places):
    """Places in a grid as the numbers on its photos: "image #2", "images #2, #7"."""
    return ("images " if len(places) > 1 else "image ") + ", ".join(f"#{i + 1}" for i in places)


def _part(name, rank):
    return {"name": name, "rank": rank}


# ---------------------------------------------------------------------------
# Every beetle's names on its photo (#541)
# ---------------------------------------------------------------------------
def _beetle_entry(roi, opinions):
    """Names, dots and confidence columns for one ROI (validated truth, or AI + players' opinions)."""
    if roi is None:
        return None
    if game_scoring.is_truth(roi):
        label = game_feedback._label(roi.taxon)
        urls = taxon_links.taxon_urls_for_taxon(roi.taxon)
        return {"validated": True, "tier": roi.get_label_source_display() or "Verified", "source": "truth",
                "expert": False, "columns": [], "ranks": [_validated(r, label[r], urls.get(r, "")) for r in RANKS]}
    said = (opinions.said(roi.id) or {}).get("ranks") or {}
    tips = opinions.tips(roi.id)
    ranks = [_likeliest(r, said.get(r), tips.get(r)) for r in RANKS]
    deepest = next((r for r in reversed(ranks) if r["name"]), None)
    columns = [c for c in ("ai", "players") if any(r["columns"][c] for r in ranks)]
    return {"validated": False, "tier": None, "source": deepest["source"] if deepest else "",
            "expert": bool(deepest and deepest.get("expert")), "columns": columns, "ranks": ranks}


def _beetles(answer, shown, opinions):
    """
    For each photo in the order shown (None for one gone since or flagged): {"validated", "tier", "source", "expert",
    "columns", "ranks"}. "ranks" is [_likeliest] for all four ranks: each taxon level has its own dots, ID type label
    and confidence columns (#615). "columns" lists the confidence columns the photo has ("ai", "players"), so the page
    heads only those. "source" and "expert" are those of the photo's deepest name, as before.
    """
    flagged = set(answer.flagged or []) if answer.mode in ("odd", "select") else set()
    return [None if (roi is None or i in flagged) else _beetle_entry(roi, opinions) for i, roi in enumerate(shown)]


def _validated(rank, name, url=""):
    """A validated beetle's name at one rank: its ID type is "Validated ID" (green), no confidence columns."""
    return {"rank": rank, "name": name, "url": url if name else "", "source": "truth", "sure": None, "expert": False,
            "dots": ["truth"], "label": ID_LABEL["truth"], "columns": {"ai": None, "players": None}}


def _attach_taxon_urls(out, shown, other_rois):
    """
    Attach Taxonomy Browser URLs to every displayed taxon rank across ``out`` (beetles, gallery beetles,
    classify rank rows, grid note parts, and Find Them All lineage_urls). Reuses already-loaded ``roi.taxon``
    objects first so validated reviews add zero extra DB queries, and resolves any remaining names in one batch.
    """
    known = {}
    all_rois = list(shown or ()) + [m for more in (other_rois or ()) for m in (more or ())]
    for roi in all_rois:
        taxon = getattr(roi, "taxon", None)
        if taxon is None:
            continue
        label = game_feedback._label(taxon) or {}
        urls = taxon_links.taxon_urls_for_taxon(taxon)
        for rank in RANKS:
            nm = label.get(rank, "")
            u = urls.get(rank, "")
            if nm and u:
                known.setdefault((rank, taxon_links._key(nm)), u)

    def _entry_list():
        entries = []
        for b in out.get("beetles") or ():
            if b:
                entries.append(b)
        for im in out.get("images") or ():
            if im and im.get("photos"):
                for ph in im["photos"]:
                    if ph and ph.get("beetle"):
                        entries.append(ph["beetle"])
        return entries

    entries = _entry_list()
    missing = []

    def _need(rank, name):
        if not name or rank not in RANKS:
            return
        k = (rank, taxon_links._key(name))
        if k[1] and k not in known:
            missing.append((rank, name))

    for b in entries:
        for rk in b.get("ranks") or ():
            rank = rk.get("rank")
            if rk.get("name") and not rk.get("url"):
                _need(rank, rk["name"])
            cols = rk.get("columns") or {}
            for src in ("ai", "players"):
                view = cols.get(src)
                if view and view.get("name") and not view.get("url"):
                    _need(rank, view["name"])

    cls_data = out.get("classify")
    if isinstance(cls_data, dict):
        for rk in cls_data.get("ranks") or ():
            rank = rk.get("rank")
            if rk.get("truth"):
                _need(rank, rk["truth"])
            if rk.get("yours"):
                _need(rank, rk["yours"])

    grid = out.get("grid")
    if isinstance(grid, dict):
        for part in grid.get("note") or ():
            if isinstance(part, dict) and part.get("name") and part.get("rank"):
                _need(part["rank"], part["name"])
        for lin in grid.get("lineage") or ():
            if isinstance(lin, dict) and lin.get("name") and lin.get("rank"):
                _need(lin["rank"], lin["name"])

    if missing:
        known.update(taxon_links.resolve_rank_urls(missing))

    def _get(rank, name):
        if not name or rank not in RANKS:
            return ""
        return known.get((rank, taxon_links._key(name)), "")

    for b in entries:
        for rk in b.get("ranks") or ():
            rank = rk.get("rank")
            if rk.get("name") and not rk.get("url"):
                rk["url"] = _get(rank, rk["name"])
            elif not rk.get("name"):
                rk["url"] = ""
            cols = rk.get("columns") or {}
            for src in ("ai", "players"):
                view = cols.get(src)
                if view and view.get("name"):
                    view["url"] = view.get("url") or _get(rank, view["name"])

    if isinstance(cls_data, dict):
        for rk in cls_data.get("ranks") or ():
            rank = rk.get("rank")
            if rk.get("truth"):
                rk["truth_url"] = _get(rank, rk["truth"])
            if rk.get("yours"):
                rk["yours_url"] = _get(rank, rk["yours"])

    if isinstance(grid, dict):
        for part in grid.get("note") or ():
            if isinstance(part, dict) and part.get("name") and part.get("rank"):
                part["url"] = _get(part["rank"], part["name"])
        lineage = grid.get("lineage") or ()
        if lineage:
            grid["lineage_urls"] = {
                lin["rank"]: _get(lin["rank"], lin["name"])
                for lin in lineage
                if isinstance(lin, dict) and lin.get("rank") and lin.get("name")
            }


def _likeliest(rank, vote, tip):
    """
    The likeliest name at one rank: the surer of the other players' name (a consensus rank) and IBBI-AI's best guess,
    the players on a tie; "" with no sources. "dots" are the sources that name it, in colour order: "ai" (blue), and
    "players" (purple), or "expert" (glowing purple) when a proven Naming expert backs the players. "label" says their
    ID types ("AI ID · Player ID"). "columns" has each source's own name and how sure, so the page can show the two
    confidences side by side; a source that names something else keeps its own name (#615).
    """
    players = ({"name": vote["value"], "sure": round(vote["support"] * 100), "votes": vote["votes"],
                "experts": vote.get("trusted_votes", 0) if vote.get("trusted") else 0} if vote else None)
    ai = {"name": tip["value"], "sure": round(tip["confidence"] * 100)} if tip else None
    cands = [(share, prio, src) for share, prio, src, view in
             ((vote["support"] if vote else 0, 1, "players", players), (tip["confidence"] if tip else 0, 0, "ai", ai))
             if view]
    if not cands:
        return {"rank": rank, "name": "", "source": "", "sure": None, "expert": False, "dots": [], "label": "",
                "columns": {"ai": None, "players": None}}
    src = max(cands, key=lambda c: c[:2])[2]
    best = players if src == "players" else ai
    agree = [(s, view) for s, view in (("ai", ai), ("players", players))
             if view and game._norm(view["name"]) == game._norm(best["name"])]
    out = {"rank": rank, "name": best["name"], "source": src, "sure": best["sure"],
           "expert": src == "players" and bool(players["experts"])}
    if src == "players":
        out["votes"] = players["votes"]
    out.update(dots=["expert" if s == "players" and view["experts"] else s for s, view in agree],
               label=" · ".join(ID_LABEL[s] for s, _ in agree),
               columns={"ai": ai, "players": players})
    return out


# ---------------------------------------------------------------------------
# What others say about a beetle nobody has validated
# ---------------------------------------------------------------------------
# What others say about the beetles on screen, worked out while the player is still choosing (#602): the review after
# Submit then only reads it. Kept on the server, never sent before the answer: it names the beetles.
PREPARED = "game:opinions:{}:{}"   # player, beetle
PREPARED_SECONDS = 10 * 60


def prepare(player_id, roi_ids):
    """
    Work out what the other players and IBBI-AI say about these beetles, for the review of an answer this player is
    still choosing (game_views.game_prepare), and keep it for a while. Nothing of it leaves the server until the answer
    is in. A beetle's entry says so when nobody says anything about it, so the review never looks again.
    """
    ids = list(dict.fromkeys(roi_ids))
    if not ids:
        return
    said, tips = _said(ids, player_id), _ai(ids)
    cache.set_many({PREPARED.format(player_id, i): {"said": _kept(said.get(i)), "tips": tips.get(i) or {}} for i in ids},
                   PREPARED_SECONDS)


def _kept(entry):
    """The part of a consensus entry the review reads (the names by rank, how many players), or None."""
    return None if entry is None else {"ranks": entry["ranks"], "players": entry["players"]}


class Opinions:
    """
    What the other players (_said) and IBBI-AI (_ai) say about the beetles on screen nobody has validated, loaded for
    them all at once; a beetle asked about later is loaded then. What was prepared while the player chose (prepare) is
    taken as it is; the rest is worked out now.
    """

    def __init__(self, player_id, roi_ids):
        self.player_id, self._said, self._tips, self._loaded = player_id, {}, {}, set()
        self.load(roi_ids)

    def load(self, roi_ids):
        ids = [i for i in dict.fromkeys(roi_ids) if i not in self._loaded]
        if not ids:
            return
        keys = {PREPARED.format(self.player_id, i): i for i in ids}
        ready = {keys[k]: v for k, v in cache.get_many(list(keys)).items()}
        for i, v in ready.items():
            if v["said"]:
                self._said[i] = v["said"]
            if v["tips"]:
                self._tips[i] = v["tips"]
        rest = [i for i in ids if i not in ready]
        if rest:
            self._said.update(_said(rest, self.player_id))
            self._tips.update(_ai(rest))
        self._loaded.update(ids)

    def said(self, roi_id):
        self.load([roi_id])
        return self._said.get(roi_id)

    def tips(self, roi_id):
        self.load([roi_id])
        return self._tips.get(roi_id, {})


def _said(roi_ids, player_id):
    """
    {roi_id: consensus entry}: what the other players say these beetles are (game.consensus: names, Similarity answers
    and Select all taps, weighted by how reliable each player is), without this player's own answers.
    """
    others = set(
        GameAnswer.objects.filter(Q(roi_id__in=roi_ids) | game.showing(roi_ids), skipped=False)
        .exclude(player_id=player_id).values_list("player_id", flat=True).distinct()
    )
    if not others:
        return {}
    return {entry["roi"].id: entry for entry in game.consensus(roi_ids=roi_ids, voters=others)}


def _ai(roi_ids):
    """{roi_id: {rank: {"value", "confidence", ...}}}: IBBI-AI's best guess at each rank, from the prediction people
    see (the best model's, predictions.best_predictions)."""
    shown = best_predictions(ModelPrediction.objects.filter(roi_id__in=roi_ids))
    return {roi_id: rank_tips(prediction) for roi_id, prediction in shown.items()}


def _view(name, share, against, key):
    """
    One opinion about a beetle: the name, how sure as a whole percentage, and under ``key`` whether it is ``against``
    (the player's own name, normalised, or a grid's group), None when there is nothing to compare it with.
    """
    return {"name": name, "sure": round(share * 100), key: (game._norm(name) == against) if against else None}


def _players(vote, against, key="agrees"):
    """The other players' name at one rank (a consensus rank), with their votes and the proven experts backing it."""
    if not vote:
        return None
    return dict(_view(vote["value"], vote["support"], against, key), votes=vote["votes"],
                experts=vote.get("trusted_votes", 0) if vote.get("trusted") else 0)


def _bot(tip, against, key="agrees"):
    """IBBI-AI's best guess at one rank (predictions.rank_tips), with its confidence."""
    return _view(tip["value"], tip["confidence"], against, key) if tip else None


def _agrees_with_ai(mine, tips):
    """True when IBBI-AI is sure (GAME_FEEDBACK_AI_MIN) of a rank the player named, and says the same at each one."""
    least = game_setting("GAME_FEEDBACK_AI_MIN", 0.5)
    sure = [r for r in RANKS if mine.get(r) and r in tips and tips[r]["confidence"] >= least]
    return bool(sure) and all(game._norm(tips[r]["value"]) == mine[r] for r in sure)


def _grid_views(tiles, opinions, rank, target):
    """
    {place: {"players", "ai", "in"}} for a grid's beetles nobody has validated: what the other players and IBBI-AI
    call each at the grid's rank, and whether that puts it in the group ("in" True or False; None when nobody sure
    says, or they disagree). IBBI-AI counts from GAME_FEEDBACK_AI_MIN, the players from half their weighted vote.
    """
    open_tiles = {i: t for i, t in enumerate(tiles) if t is not None and not game_scoring.is_truth(t)}
    if not open_tiles:
        return {}
    opinions.load([t.id for t in open_tiles.values()])
    group, least = game._norm(target), game_setting("GAME_FEEDBACK_AI_MIN", 0.5)
    out = {}
    for i, tile in open_tiles.items():
        vote = ((opinions.said(tile.id) or {}).get("ranks") or {}).get(rank)
        tip = opinions.tips(tile.id).get(rank)
        players, ai = _players(vote, group, key="in"), _bot(tip, group, key="in")
        calls = {view["in"] for view, sure in ((players, vote and vote["support"] >= 0.5),
                                               (ai, tip and tip["confidence"] >= least)) if view and sure}
        out[i] = {"players": players, "ai": ai, "in": calls.pop() if len(calls) == 1 else None}
    return out


def _relation(names, partner):
    """
    The Similarity rung that names for one beetle put it on next to its validated partner: (depth, exact), depth -1
    (different subfamilies) to 3 (same species); exact is False when the names stop while the two still match ("same
    genus or closer"). None when there is nothing to go on.
    """
    if partner is None or not names:
        return None
    shared = game.shared_ranks(game.group_taxon(names), partner.taxon)
    depth = -1
    for i, r in enumerate(RANKS):
        if shared[r] is None:
            return (depth, False) if depth >= 0 else None
        if not shared[r]:
            return depth, True
        depth = i
    return depth, True


def _pair_view(opinions, share, relation, mine):
    """
    What one source (the players, or IBBI-AI) says the open beetle of a pair is: its deepest name and how sure, the rung
    that puts it on next to the partner (``relation``, from _relation), and whether that is the player's rung.
    ``opinions`` is {rank: {"value", share, ...}}.
    """
    if not opinions:
        return None
    deepest = next(r for r in reversed(RANKS) if r in opinions)
    said = opinions[deepest]
    view = {"name": said["value"], "rank": deepest, "sure": round(said[share] * 100)}
    if "votes" in said:   # the players
        view.update(votes=said["votes"], experts=said.get("trusted_votes", 0) if said.get("trusted") else 0)
    if relation is not None:
        depth, exact = relation
        view["rung"] = DEPTH_RUNG[depth] + ("" if exact else " or closer")
        view["agrees"] = None if mine is None else mine == depth if exact else False if mine < depth else None
    return view


# ---------------------------------------------------------------------------
# Small parts
# ---------------------------------------------------------------------------
def _points_row(answer):
    try:
        return answer.points
    except AnswerPoints.DoesNotExist:
        return None


def _earned(row):
    """An answer's points without the small one for taking part, which every real answer gets."""
    if row is None:
        return 0.0
    return _dp(row.points - (row.detail or {}).get("participation", 0.0))


def _points(row, basis, losses):
    """
    What the answer earned (without the point for taking part, given apart), how ("truth", "agreement", "pending",
    "skip" or "held"), and on a validated beetle what it missed.
    """
    earned = _earned(row)
    text = "" if earned == 0 and basis in ("skip", "held", "pending", "agreement") else format_points_pts(earned)
    return {"earned": earned, "text": text, "basis": basis,
            "lost": losses["lost"] if losses else None,
            "participation": _dp((row.detail or {}).get("participation", 0.0)) if row else 0.0}


def _shown(answer, item):
    """The beetles in the order shown: a pair's A and B, a grid in order (None for one gone since)."""
    if answer.mode in ("odd", "select"):
        return game_scoring.grid_tiles(answer)
    if answer.roi_b_id:
        return [answer.roi_b, answer.roi] if item.get("flip") else [answer.roi, answer.roi_b]
    return [answer.roi]


def _images(answer, item, shown=None, return_others=False):
    """
    The photos as they were shown, for Back, each with its thumbnail (shown first in the whole-photo view, #601), the
    crops the feed showed it with ("small", "large"; so Back draws them from the crops the page has already, not from
    the whole photos) and each specimen's other photos once the player has unlocked them, so the whole photo opened
    from the review goes through them all.
    """
    if shown is None:
        shown = _shown(answer, item)
    out = [None if r is None else dict(photo(r, user=answer.player), aspect=r.aspect or "") for r in shown]
    for i, (image, roi) in enumerate(zip(out, shown)):
        if image is not None and roi.has_bbox():
            image.update({size: game_crops.crop_url(answer.round_id, answer.index, i, roi, size)
                          for size in game_crops.SIZES})
    empty_others = [[] for _ in shown]
    by_roi = game.specimen_photos_bulk(shown)
    others = [by_roi.get(r.id, []) if r is not None else [] for r in shown]
    if any(others) and game.has_specimen_photos(answer.player):
        for image, more in zip(out, others):
            if image is not None and more:
                image["photos"] = [dict(photo(m, user=answer.player), aspect=m.aspect or "") for m in more]
        return (out, others) if return_others else out
    return (out, empty_others) if return_others else out


def thumb_url(roi):
    """The small thumbnail of a beetle's whole photo, or "" when it has none."""
    asset = roi.image_asset
    return asset.thumb_small.url if asset is not None and asset.thumb_small else ""


def photo(roi, user=None):
    """A whole photo for the page: where it is, the beetle's box, and its thumbnail (#601)."""
    return {"url": image_previews.best_url_for(roi, user), "box": [roi.bbox_x, roi.bbox_y, roi.bbox_width, roi.bbox_height],
            "thumb": thumb_url(roi)}


def _truth(roi):
    """A validated beetle's name, its rank (genus and species are written in italics) and how reliable the name is."""
    t = roi.taxon
    species = bool(t and t.genus and t.species)
    return {"name": f"{t.genus} {t.species}" if species else (t.genus if t else ""),
            "rank": "species" if species else "genus", "tier": roi.get_label_source_display() or "Verified"}


def _name_at(roi, rank):
    """A grid beetle's name at the grid's rank, never deeper (game_feedback._rank_label)."""
    return (game_feedback._rank_label(roi.taxon, rank) or {}).get(rank, "")


def _place(tiles, roi_id):
    return next((i for i, t in enumerate(tiles) if t is not None and t.id == roi_id), None)


def _dp(value):
    """One decimal place, halves rounded up (0.25 -> 0.3), as the game's pages show points."""
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _signed(value):
    """Points as players read them: +45, +12.6, −8.4 (a real minus sign), 0; digits grouped in threes."""
    return format_signed_points(value)


def _headline(out):
    """
    One short line for the top of the card (#569): "Correct to species · +45 pts", "Correct · Same tribe · +3 pts",
    "Not quite · You said Same genus · It's Same tribe · −3 pts", "Found 2 of 3 · 1 wrong · +1.7 pts" (Select all, or
    Odd One Out with several odd ones), "In review · +3 pts so far", "Skipped · −0.3 pts".
    """
    points = out["points"]
    amount = f"{_signed(points['earned'])} pts"
    if out["skipped"]:
        if out["reported"]:
            return "Reported · no points"
        return f"Skipped · {amount}" if points["earned"] != 0 else "Skipped"
    if out["held"]:
        return "Not counted while its name is checked"
    if points["basis"] != "truth":
        return "Submitted for review" + (f" · {amount}" if points["earned"] > 0 else "")
    if out["mode"] == "classify":
        deepest = None
        for cell in out["classify"]["ranks"]:   # correct down to the first mistake ("stopped" ranks are blank)
            if cell["state"] == "right":
                deepest = cell["rank"]
            elif cell["state"] in ("wrong", "after"):
                break
        lead = f"Correct to {deepest}" if deepest else "Not quite"
    elif out["mode"] == "pair" and out["pair"]["truth"]:   # said once (#569): the result and the true rung
        pair, lead = out["pair"], VERDICT_LEAD.get(out["verdict"], "Checked")
        if out["verdict"] == "right":
            return f"{lead} · {pair['truth']} · {amount}"
        return f"{lead} · You said {pair['said']} · It's {pair['truth']} · {amount}"
    elif out["mode"] == "select":
        grid = out["grid"]
        lead = f"Found {grid['right']} of {grid['members']}" + (f" · {grid['wrong']} wrong" if grid["wrong"] else "")
    elif out["mode"] == "odd" and out["grid"]["count"] > 1:   # several odd ones (#540)
        grid = out["grid"]
        lead = f"Found {grid['found']} of {grid['count']}" + (f" · {grid['wrong']} wrong" if grid["wrong"] else "")
    else:
        lead = VERDICT_LEAD.get(out["verdict"], "Checked")
    return f"{lead} · {amount}"


# The confetti's colours say who agreed (#572): green for correct on a validated beetle, blue for IBBI-AI, purple for
# the players, glowing purple for a Naming expert among them, grey for the rest (static/js/beetle_confetti.js).
POP_SIZE = 0.3   # at or under this size (very few points), a partly correct or unexplained win is just a small grey pop


def _celebrate(out, facts):
    """
    The confetti for this answer, which follows its points ({"kind", "size", "colour"}, or None). The colour is the ID
    type that gave the points (#615): green "validated" for a validated beetle, blue "ai" for IBBI-AI, purple for the
    players (and a proven expert's glow). On a validated beetle:
    "validated" (green beetles) for a fully correct answer (the species, the true rung, the odd one, a perfect grid),
    "validated_agreed" when IBBI-AI and the other players had said the same, "partial" (grey) for points from a partly
    correct one. On a beetle nobody has validated, by who it agrees with: "expert" (a Naming expert's name), "ai_players",
    "ai" or "players"; with no points yet, agreeing with a sure IBBI-AI still gets the smallest burst. Very few points
    with nobody named are a "pop". Nothing for no points or a loss. A level-up has its own burst (its pop-up).
    """
    if out["skipped"] or out["held"]:
        return None
    earned, basis = out["points"]["earned"], out["points"]["basis"]
    ai, players = facts.get("ai_agrees"), facts.get("players_agree")
    if earned <= 0 and not (basis != "truth" and ai):
        return None
    size = confetti_size(earned) if earned > 0 else SMALLEST_BURST
    if basis == "truth":
        if facts.get("complete"):
            kind = "validated_agreed" if ai and players else "validated"
        else:
            kind = "pop" if size <= POP_SIZE else "partial"
    elif facts.get("expert_agrees"):
        kind = "expert"
    elif ai or players:
        kind = "ai_players" if ai and players else "ai" if ai else "players"
    else:   # points on a beetle nobody has validated come from the players' vote
        kind = "pop" if size <= POP_SIZE else "players"
    # one colour per ID type that gave the points; IBBI-AI and the players agreeing on an open beetle: both (#615)
    if basis == "truth":
        colour = "green"
    elif ai and players:
        colour = "blue purple"
    else:
        colour = "blue" if kind == "ai" else "purple"
    return {"kind": kind, "size": size, "colour": colour}


def _agreed(answer, row, basis, facts):
    """
    Who said the same as the player, for the confetti: {"ai_agrees", "players_agree", "expert_agrees"}. On a beetle
    nobody has validated it is in the points (agreement with the players' vote, and a reference by proven experts or a
    trusted model, game_scoring); a fully correct name on a validated beetle is compared with IBBI-AI and with the
    other players' names for it.
    """
    if basis == "agreement" and row is not None:
        detail = row.detail or {}
        parts = [detail] + [v for v in (detail.get("votes") or {}).values() if isinstance(v, dict)]
        players = any(isinstance(c, (int, float)) and c > 0 for p in parts for c in (p.get("agreement") or {}).values())
        refs = [r for p in parts for r in (p.get("reference") or {}).values() if isinstance(r, dict) and r.get("match")]
        return {"players_agree": players, "expert_agrees": any(r.get("source") == "expert" for r in refs),
                "ai_agrees": bool(facts.get("ai_agrees")) or any(r.get("source") == "model" for r in refs)}
    if basis == "truth" and facts.get("complete") and answer.mode == "classify":
        mine = game.answer_values({r: getattr(answer, r) for r in RANKS})
        deepest = next((r for r in reversed(RANKS) if mine.get(r)), None)
        others = [game.answer_values(row)[deepest] for row in
                  GameAnswer.objects.filter(roi_id=answer.roi_id, mode="classify", skipped=False)
                  .exclude(player_id=answer.player_id).values(*RANKS)] if deepest else []
        others = [name for name in others if name]   # only those who named that rank
        same = sum(1 for name in others if name == mine[deepest])
        return {"ai_agrees": _agrees_with_ai(mine, _ai([answer.roi_id]).get(answer.roi_id, {})),
                "players_agree": bool(others) and same * 2 > len(others)}
    return {}


def _opinions_fallback_balance(out):
    """
    Gentle fallback signed agreement balance in (-1, 1) from visible peer / IBBI-AI stances on an
    unvalidated answer when qualified judges have not weighed in yet. Returns None if nobody spoke.
    """
    agree = disagree = 0.0
    mode = out.get("mode")
    if mode == "classify":
        for entry in (out.get("classify") or {}).get("ranks") or ():
            for src_key, w in (("players", 1.0), ("ai", 0.75)):
                view = entry.get(src_key)
                if not view or view.get("agrees") is None:
                    continue
                if view["agrees"] is True:
                    agree += w
                else:
                    disagree += w
    elif mode == "pair":
        for side in (out.get("pair") or {}).get("sides") or ():
            if side.get("validated"):
                continue
            for src_key, w in (("players", 1.0), ("ai", 0.75)):
                view = side.get(src_key)
                if not view or view.get("agrees") is None:
                    continue
                if view["agrees"] is True:
                    agree += w
                else:
                    disagree += w
    elif mode in ("odd", "select"):
        for cell in (out.get("grid") or {}).get("tiles") or ():
            if not cell or cell.get("state") not in ("vote", "pick"):
                continue
            pays = cell.get("pays")
            if pays is True:
                agree += 1.0
            elif pays is False:
                disagree += 1.0
    if agree + disagree <= 1e-12:
        return None
    return game_agreement.agreement_balance(agree, disagree, prior=2.0)


def _verdict_appearance(answer, out, basis, row, losses):
    """
    Return ``(agreement_score, verdict_color)`` for one non-skipped, non-held Classic review card:
    - Validated truth: mode-appropriate smooth red-to-grey-to-green gradient color.
    - Unvalidated / in review: smooth red-to-grey-to-green color driven by judge/reference/peer agreement.
    """
    if basis == "truth":
        mode = out.get("mode")
        verdict = out.get("verdict")
        if mode == "classify":
            ranks = (out.get("classify") or {}).get("ranks") or ()
            color = game_agreement.naming_truth_color(ranks)
            score = 1.0 if verdict == "right" else (0.0 if verdict == "wrong" else 0.75 if verdict == "partly" else None)
            return score, color
        if mode == "pair":
            given_d = game.PAIR_DEPTH.get(answer.pair_answer)
            truth_d = TRUTH_DEPTH.get((losses or {}).get("truth"))
            color = game_agreement.pair_truth_color(given_d, truth_d)
            score = 1.0 if verdict == "right" else (0.0 if verdict == "wrong" else 0.75 if verdict == "partly" else None)
            return score, color
        if mode == "select":
            g = out.get("grid") or {}
            score = game_agreement.grid_f1_score(g.get("right", 0), g.get("members", 0), g.get("wrong", 0))
            color = game_agreement.grid_verdict_color(g.get("right", 0), g.get("members", 0), g.get("wrong", 0))
            return score, color
        if mode == "odd":
            g = out.get("grid") or {}
            odds_n = len(g.get("odds") or ()) or int(g.get("count") or 0)
            if odds_n > 1:
                score = game_agreement.grid_f1_score(g.get("found", 0), odds_n, g.get("wrong", 0))
                color = game_agreement.grid_verdict_color(g.get("found", 0), odds_n, g.get("wrong", 0))
                return score, color
            if verdict == "right":
                return 1.0, game_agreement.VIBRANT_GREEN
            if verdict == "wrong":
                return 0.0, game_agreement.VIBRANT_RED
            return None, ""

    fallback = _opinions_fallback_balance(out)
    score = game_agreement.classic_agreement_score(row.detail if row is not None else None, fallback_balance=fallback)
    return score, game_agreement.gradient_color(score)
