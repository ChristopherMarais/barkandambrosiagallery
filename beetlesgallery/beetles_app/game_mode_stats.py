"""
Per-mode performance summaries, cross-mode point losses, and retroactive validation credits
across all 8 game modes (zero database migrations; batched SQL queries).
"""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from . import fact_game, game, game_feedback, game_levels, orient_game_scores
from .fact_game_models import FactGameAnswer
from .fact_game_rules import JUDGED as FACT_JUDGED
from .game_scale import value_step
from .models import AnswerPoints, GameAnswer, RetroCredit
from .morph_game_models import MorphGameAnswer, MorphGamePlayer
from .morph_game_rules import CHECK_PHOTO, MATCH, MATCH_BEETLE, NOT_VISIBLE, WRONG_OPT
from .morph_game_rules import JUDGED as MORPH_JUDGED
from .orient_game_models import OrientGameAnswer, OrientGamePlayer
from .orient_game_rules import JUDGED as ORIENT_JUDGED
from .orient_game_rules import orientation_label

CLASSIC_MODES = game_levels.GAMES
RANK_LABELS = {"subfamily": "Subfamily", "tribe": "Tribe", "genus": "Genus", "species": "Species"}

_EXTRA_MODE_TIPS = {
    "orient": "In Aspect, pick Unclear whenever the beetle's aspect is ambiguous rather than guessing.",
    "morph_locate": "In Morphology Map, check the anatomical glossary and choose Part not visible when the angle hides the structure.",
    "morph_pair": "In Morphology Picker, select only beetles where you can clearly see the described trait.",
    "source": "In Fact Check, confirm both the species name and the exact value in the linked publication before submitting.",
}

_PAIR_KIND_LABELS = {
    "too_close": "Called beetles closer relatives than they are",
    "cautious": "Played it safe (true, but closer than stated)",
    "wrong": "Related beetles called strangers, or vice versa",
}

_FACT_SECTION_LABELS = {
    "hosts": "Host plant",
    "places": "Distribution",
    "fungi": "Fungal associate",
    "organisms": "Associated organism",
    "size": "Body size",
}


def _clean_loss(value):
    """Positive point loss preserving 1 decimal when fractional (e.g. 4.5), returning int when whole (e.g. 9)."""
    raw = abs(float(value or 0.0))
    if raw <= 1e-9:
        return 0
    rounded = round(raw, 1)
    if rounded <= 0.0:
        rounded = 0.1
    return int(rounded) if rounded.is_integer() else rounded


def _fmt_int(value):
    """Format an integer with thin-space thousands grouping (matching digit_groups_text)."""
    n = int(round(value or 0))
    sign = "-" if n < 0 else ""
    digits = str(abs(n))
    groups = []
    while digits:
        groups.insert(0, digits[-3:])
        digits = digits[:-3]
    return sign + "\u202f".join(groups)


def _plural(count, singular, plural=None):
    n = int(round(count or 0))
    word = singular if abs(n) == 1 else (plural or f"{singular}s")
    return f"{_fmt_int(n)} {word}"


def _signed_pts(value):
    n = int(round(value or 0))
    unit = "pt" if abs(n) == 1 else "pts"
    if n > 0:
        return f"+{_fmt_int(n)} {unit}"
    if n < 0:
        return f"\u2212{_fmt_int(abs(n))} {unit}"
    return "0 pts"


def _mode_play_url(key):
    """Canonical launch URL for one of game_levels.ALL_GAME_MODE_KEYS."""
    if key == "orient":
        return reverse("orient_game")
    if key in game.BUILDERS:
        return reverse("game_play", args=[key])
    if key == "morph_locate":
        try:
            return reverse("morph_locate_game")
        except NoReverseMatch:
            return f"{reverse('morph_game')}?submode=locate"
    if key == "morph_pair":
        try:
            return reverse("morph_pair_game")
        except NoReverseMatch:
            return f"{reverse('morph_game')}?submode=match"
    if key == "source":
        return reverse("fact_game")
    return reverse("game_play", args=["mixed"])


def _window_q(since, until=None):
    if since is None and until is None:
        return Q()
    q_ans = Q(answered_at__isnull=False)
    q_cre = Q(answered_at__isnull=True)
    if since is not None:
        q_ans &= Q(answered_at__gte=since)
        q_cre &= Q(created_at__gte=since)
    if until is not None:
        q_ans &= Q(answered_at__lt=until)
        q_cre &= Q(created_at__lt=until)
    return q_ans | q_cre


def _classic_judged_q():
    return (
        (Q(is_check=True) | Q(validated_later=True))
        & Q(is_retry=False, seen_before=False, skipped=False, score_hold=False)
    )


def _build_monthly_list(rows, *, label_key="month", played_key="played", ok_key="ok", n_key="n"):
    """Format monthly rows into chart entries when at least 2 months have activity."""
    if len(rows) < 2:
        return []
    out = []
    for r in rows:
        dt = r[label_key]
        if dt is None:
            continue
        played = int(r[played_key] or 0)
        ok = int(r[ok_key] or 0)
        n = int(r[n_key] or 0)
        acc = ok / n if n else None
        out.append({
            "label": dt.strftime("%b %Y"),
            "played": played,
            "judged": n,
            "accuracy": acc,
            "pct": round(acc * 100) if acc is not None else 0,
            "scale_class": f"scale-fill-{value_step(acc)}",
        })
    return out if len(out) >= 2 else []


def _session_loss_items(player, wq, extra_stats, mode_meta, limit=20):
    """Per-item loss details for non-classic game modes in a session window, ordered worst loss first."""
    items = []

    if extra_stats["orient"][1] > 0 or extra_stats["orient"][2] > 0:
        o_name, o_icon = mode_meta["orient"]
        for choice, expected, pts in (
            OrientGameAnswer.objects.filter(player=player, choice__in=ORIENT_JUDGED)
            .filter(wq)
            .filter(Q(correct=False) | Q(points__lt=0))
            .order_by("points", "-answered_at", "-pk")
            .values_list("choice", "expected", "points")[:limit]
        ):
            said = orientation_label(choice) or choice
            exp = orientation_label(expected) if expected else ""
            detail = f"You said {said} \u00b7 Validated: {exp}" if exp else f"You said {said}"
            items.append({
                "mode": "orient",
                "mode_name": o_name,
                "icon": o_icon,
                "detail": detail,
                "lost": _clean_loss(pts) if (pts or 0.0) < 0 else 0,
            })

    if extra_stats["morph_locate"][1] > 0 or extra_stats["morph_locate"][2] > 0:
        ml_name, ml_icon = mode_meta["morph_locate"]
        for body_part, choice, pin_hit, shown, pts in (
            MorphGameAnswer.objects.filter(player=player, format=CHECK_PHOTO, choice__in=MORPH_JUDGED)
            .filter(wq)
            .filter(Q(right=False) | Q(pin_hit=False) | Q(points__lt=0))
            .order_by("points", "-answered_at", "-pk")
            .values_list("body_part", "choice", "pin_hit", "shown", "points")[:limit]
        ):
            part = (body_part or "").strip().capitalize()
            shown_d = shown if isinstance(shown, dict) else {}
            is_review = shown_d.get("mode") == "pin_review"
            if choice == NOT_VISIBLE:
                msg = "marked not visible (part was visible)"
            elif pin_hit is False:
                msg = "picked point missed target area" if is_review else "pin missed target area"
            elif choice == WRONG_OPT:
                msg = "wrong trait option"
            else:
                msg = "check missed"
            detail = f"{part}: {msg}" if part else msg.capitalize()
            items.append({
                "mode": "morph_locate",
                "mode_name": ml_name,
                "icon": ml_icon,
                "detail": detail,
                "lost": _clean_loss(pts) if (pts or 0.0) < 0 else 0,
            })

    if extra_stats["morph_pair"][1] > 0 or extra_stats["morph_pair"][2] > 0:
        mp_name, mp_icon = mode_meta["morph_pair"]
        for body_part, shown, pts in (
            MorphGameAnswer.objects.filter(player=player, format=MATCH_BEETLE, choice__in=MORPH_JUDGED)
            .filter(wq)
            .filter(Q(right=False) | Q(points__lt=0))
            .order_by("points", "-answered_at", "-pk")
            .values_list("body_part", "shown", "points")[:limit]
        ):
            part = (body_part or "").strip().capitalize()
            shown_d = shown if isinstance(shown, dict) else {}
            trait = str(shown_d.get("trait") or shown_d.get("label") or "").strip()
            label = f"{part} ({trait})" if part and trait else (part or trait)
            msg = "picked no match when a beetle matched" if shown_d.get("none_match") else "wrong beetle picked"
            detail = f"{label}: {msg}" if label else msg.capitalize()
            items.append({
                "mode": "morph_pair",
                "mode_name": mp_name,
                "icon": mp_icon,
                "detail": detail,
                "lost": _clean_loss(pts) if (pts or 0.0) < 0 else 0,
            })

    if extra_stats["source"][1] > 0 or extra_stats["source"][2] > 0:
        s_name, s_icon = mode_meta["source"]
        for section, kind, source_shown, shown, pts in (
            FactGameAnswer.objects.filter(player=player, choice__in=FACT_JUDGED)
            .filter(wq)
            .filter(Q(proof=False) | Q(right=False) | Q(points__lt=0))
            .order_by("points", "-answered_at", "-pk")
            .values_list("section", "kind", "source_shown", "shown", "points")[:limit]
        ):
            shown_d = shown if isinstance(shown, dict) else {}
            species = str(shown_d.get("name") or "").strip()
            sec = _FACT_SECTION_LABELS.get(section, (section or "Fact").capitalize())
            if not source_shown:
                msg = "memory recall missed"
            elif kind == FactGameAnswer.Kind.MADE:
                msg = "decoy statement confirmed"
            else:
                msg = "validated check missed"
            detail = f"{species} ({sec}): {msg}" if species else f"{sec}: {msg}"
            items.append({
                "mode": "source",
                "mode_name": s_name,
                "icon": s_icon,
                "detail": detail,
                "lost": _clean_loss(pts) if (pts or 0.0) < 0 else 0,
            })

    items.sort(key=lambda item: (-float(item["lost"]), item["mode_name"]))
    return items[:limit]


def all_mode_losses(player, *, days=30, since=None, until=None, include_items=False):
    """
    Extend game_feedback.loss_summary() across all 8 game modes over the last ``days`` days,
    an explicit ``[since, until)`` session window, or all time (``days=None, since=None``).
    Preserves all classic keys (ranks, pair, odd, select, tip) while adding ``by_mode`` / ``modes``,
    ``worst_mode``, ``top_loss_mode``, ``wrong``, ``has_non_beetle``, and optional session ``items``.
    """
    if since is None and days is not None:
        since = timezone.now() - timedelta(days=days)
    classic_qs = GameAnswer.objects.filter(player=player).select_related("points")
    if since is not None:
        classic_qs = classic_qs.filter(answered_at__gte=since)
    if until is not None:
        classic_qs = classic_qs.filter(answered_at__lt=until)
    classic_answers = list(classic_qs)
    base = game_feedback.loss_summary(classic_answers)

    classic_checked = defaultdict(int)
    classic_wrong = defaultdict(int)
    for ans in classic_answers:
        loss = game_feedback.answer_losses(ans)
        if loss is None:
            continue
        mode = ans.mode
        classic_checked[mode] += 1
        if loss["kind"] == "classify":
            if any(c["state"] in ("wrong", "after") for c in loss["ranks"].values()):
                classic_wrong[mode] += 1
        elif loss["kind"] == "pair":
            if loss["state"] in ("too_close", "wrong"):
                classic_wrong[mode] += 1
        elif loss["kind"] == "odd":
            if loss["state"] == "wrong":
                classic_wrong[mode] += 1
        elif loss["kind"] == "select":
            if loss["wrong"] > 0:
                classic_wrong[mode] += 1

    classic_lost = {
        "classify": sum(row["lost"] for row in base["ranks"]),
        "pair": sum(row["lost"] for row in base["pair"]),
        "odd": sum(row["lost"] for row in base["odd"]),
        "select": sum(row["lost"] for row in base["select"]),
    }

    wq = _window_q(since, until)

    # Orientation losses
    o_agg = (
        OrientGameAnswer.objects.filter(player=player, choice__in=ORIENT_JUDGED)
        .filter(wq)
        .aggregate(
            checked=Count("id", filter=Q(correct__isnull=False) | Q(points__lt=0)),
            wrong=Count("id", filter=Q(correct=False) | Q(points__lt=0)),
            neg_pts=Sum("points", filter=Q(points__lt=0)),
        )
    )
    extra_stats = {
        "orient": (
            int(o_agg["checked"] or 0),
            int(o_agg["wrong"] or 0),
            _clean_loss(o_agg["neg_pts"]),
        ),
        "morph_locate": (0, 0, 0),
        "morph_pair": (0, 0, 0),
    }

    # Morphology Map & Morphology Picker losses (1 grouped query)
    for row in (
        MorphGameAnswer.objects.filter(player=player, choice__in=MORPH_JUDGED)
        .filter(wq)
        .values("format")
        .annotate(
            checked=Count("id", filter=Q(right__isnull=False) | Q(pin_hit__isnull=False) | Q(points__lt=0)),
            wrong=Count("id", filter=Q(right=False) | Q(pin_hit=False) | Q(points__lt=0)),
            neg_pts=Sum("points", filter=Q(points__lt=0)),
        )
    ):
        key = "morph_locate" if row["format"] == CHECK_PHOTO else "morph_pair" if row["format"] == MATCH_BEETLE else None
        if key:
            extra_stats[key] = (
                int(row["checked"] or 0),
                int(row["wrong"] or 0),
                _clean_loss(row["neg_pts"]),
            )

    # Fact Check losses
    f_agg = (
        FactGameAnswer.objects.filter(player=player, choice__in=FACT_JUDGED)
        .filter(wq)
        .aggregate(
            checked=Count("id", filter=Q(proof__isnull=False) | Q(right__isnull=False) | Q(points__lt=0)),
            wrong=Count("id", filter=Q(proof=False) | Q(right=False) | Q(points__lt=0)),
            neg_pts=Sum("points", filter=Q(points__lt=0)),
        )
    )
    extra_stats["source"] = (
        int(f_agg["checked"] or 0),
        int(f_agg["wrong"] or 0),
        _clean_loss(f_agg["neg_pts"]),
    )

    mode_meta = {key: (name, icon) for key, name, _lvl, _perk, icon in game_levels.ALL_GAME_MODES}
    by_mode = []
    for key, name, _lvl, _perk, icon in game_levels.ALL_GAME_MODES:
        if key in CLASSIC_MODES:
            checked = classic_checked.get(key, 0)
            wrong = classic_wrong.get(key, 0)
            lost = int(classic_lost.get(key, 0))
        else:
            checked, wrong, lost = extra_stats.get(key, (0, 0, 0))
        if checked or wrong or lost:
            by_mode.append({
                "key": key,
                "name": name,
                "icon": icon,
                "checked": checked,
                "wrong": wrong,
                "lost": lost,
                "share_pct": 0,
            })

    by_mode.sort(key=lambda row: (-float(row["lost"]), -row["wrong"], row["name"]))
    total_lost = _clean_loss(sum(float(row["lost"]) for row in by_mode))
    total_answers = sum(row["checked"] for row in by_mode)
    total_wrong = sum(row["wrong"] for row in by_mode)
    max_lost = max((float(row["lost"]) for row in by_mode), default=0.0)
    top_marked = False
    for row in by_mode:
        lost_val = float(row["lost"])
        row["share_pct"] = round(100 * lost_val / float(total_lost)) if total_lost > 0 and lost_val > 0 else 0
        row["bar_width_pct"] = max(4, round(100 * lost_val / max_lost)) if max_lost > 0 and lost_val > 0 else 0
        is_top = bool(max_lost > 0 and lost_val == max_lost and not top_marked)
        if is_top:
            top_marked = True
        row["is_top"] = is_top

    worst_mode = next((row for row in by_mode if row["lost"] > 0), None)
    top_loss_mode = worst_mode["name"] if worst_mode else None
    tip = base["tip"]
    if worst_mode and worst_mode["key"] in _EXTRA_MODE_TIPS:
        tip = _EXTRA_MODE_TIPS[worst_mode["key"]]

    items = _session_loss_items(player, wq, extra_stats, mode_meta) if include_items else []
    has_rank_losses = any(r["lost"] > 0 or r["wrong"] > 0 or r["stopped"] > 0 for r in base["ranks"])
    has_odd_losses = any(r["lost"] > 0 or r["wrong"] > 0 for r in base["odd"])
    has_select_losses = any(r["lost"] > 0 or r["wrong"] > 0 or r["missed"] > 0 for r in base["select"])

    return {
        **base,
        "answers": total_answers,
        "wrong": total_wrong,
        "lost": total_lost,
        "by_mode": by_mode,
        "modes": by_mode,
        "worst_mode": worst_mode,
        "top_loss_mode": top_loss_mode,
        "has_non_beetle": any(row["key"] == "source" for row in by_mode),
        "has_rank_losses": has_rank_losses,
        "has_odd_losses": has_odd_losses,
        "has_select_losses": has_select_losses,
        "items": items,
        "tip": tip,
    }


def submitted_for_review_counts(player):
    """
    Count non-test answers/data points submitted for curation or consensus review across all 8 game modes
    using 4 fast indexed COUNT(*) queries:
      - beetles: open (non-check, non-skipped) classic answers (Naming, Similarity, Odd One Out, Find Them All)
      - aspects: open Aspect votes (excluding known/settled checks and skips)
      - morphology: open Morphology Map pins/reviews/MCQs and open Morphology Picker grids
      - facts: open Fact Check source-reading answers (excluding checks, memory recall, and skips)
    """
    beetles = GameAnswer.objects.filter(
        player=player,
        is_check=False,
        skipped=False,
    ).count()
    aspects = OrientGameAnswer.objects.filter(
        player=player,
        kind=OrientGameAnswer.Kind.OPEN,
        choice__in=ORIENT_JUDGED,
    ).count()
    morphology = (
        MorphGameAnswer.objects.filter(
            player=player,
            choice__in=MORPH_JUDGED,
        )
        .filter(
            (
                Q(format=MorphGameAnswer.Format.CHECK_PHOTO, pin_check=False)
                & (
                    ~Q(kind__in=(MorphGameAnswer.Kind.SETTLED, MorphGameAnswer.Kind.SURE))
                    | ~Q(shown__has_key="mode")
                    | ~Q(shown__mode="mcq")
                )
            )
            | Q(format=MorphGameAnswer.Format.MATCH_BEETLE, kind=MorphGameAnswer.Kind.REAL)
        )
        .count()
    )
    facts = FactGameAnswer.objects.filter(
        player=player,
        kind=FactGameAnswer.Kind.REAL,
        source_shown=True,
        choice__in=FACT_JUDGED,
    ).count()
    total = beetles + aspects + morphology + facts
    return {
        "beetles": beetles,
        "aspects": aspects,
        "morphology": morphology,
        "facts": facts,
        "total": total,
    }


def retroactive_summary(player):
    """
    Aggregate retroactive points awarded or adjusted after validation and consensus review
    across all 4 sources: validated beetle IDs, validated orientations, validated morphology pins,
    and validated facts.
    """
    # 1. Validated beetle IDs (RetroCredit)
    retro_rows = list(
        RetroCredit.objects.filter(player=player)
        .order_by("-created_at", "-pk")
        .values_list("points_before", "points_after", "validated_name", "validated_at", "created_at")
    )
    beetle_count = len(retro_rows)
    beetle_net = round(sum(float(after or 0.0) - float(before or 0.0) for before, after, *_ in retro_rows))
    beetle_gained = round(sum(max(0.0, float(after or 0.0) - float(before or 0.0)) for before, after, *_ in retro_rows))
    recent_beetles = []
    for before, after, vname, vat, cat in retro_rows[:5]:
        delta = round(float(after or 0.0) - float(before or 0.0))
        recent_beetles.append({
            "name": vname or "",
            "delta": delta,
            "abs_delta": abs(delta),
            "date": vat or cat,
        })

    # 2. Validated orientations (OPEN votes settled in agreement or partial overlap with consensus/curator bonus)
    open_vote_pts = float(orient_game_scores.point_values()["open_vote"])
    o_agg = (
        OrientGameAnswer.objects.filter(
            player=player,
            kind=OrientGameAnswer.Kind.OPEN,
            points__gt=open_vote_pts,
        )
        .exclude(correct=False)
        .aggregate(n=Count("id"), total=Sum("points"))
    )
    orient_count = int(o_agg["n"] or 0)
    orient_points = round(max(0.0, float(o_agg["total"] or 0.0) - orient_count * open_vote_pts))

    # 3. Validated morphology pins (MorphGameAnswer where points rose above points_first)
    m_agg = (
        MorphGameAnswer.objects.filter(
            player=player,
            choice__in=MORPH_JUDGED,
            points_first__isnull=False,
            points__gt=F("points_first"),
        ).aggregate(n=Count("id"), delta=Sum(F("points") - F("points_first")))
    )
    morph_count = int(m_agg["n"] or 0)
    morph_points = round(max(0.0, float(m_agg["delta"] or 0.0)))

    # 4. Validated facts (FactGameAnswer where points rose above points_first)
    f_agg = (
        FactGameAnswer.objects.filter(
            player=player,
            choice__in=FACT_JUDGED,
            points_first__isnull=False,
            points__gt=F("points_first"),
        ).aggregate(n=Count("id"), delta=Sum(F("points") - F("points_first")))
    )
    fact_count = int(f_agg["n"] or 0)
    fact_points = round(max(0.0, float(f_agg["delta"] or 0.0)))

    sources = [
        {
            "key": "beetles",
            "label": "Validated beetle IDs",
            "icon": "fi-rr-bug",
            "count": beetle_count,
            "points": beetle_net,
            "abs_points": abs(beetle_net),
            "gained": beetle_gained,
            "detail": "Earlier beetle answers rescored after a curator validated the specimen.",
        },
        {
            "key": "orient",
            "label": "Validated aspects",
            "icon": "fi-rr-camera-viewfinder",
            "count": orient_count,
            "points": orient_points,
            "abs_points": abs(orient_points),
            "detail": "Open aspect votes awarded a bonus after consensus or curator validation.",
        },
        {
            "key": "morph",
            "label": "Validated morphology pins",
            "icon": "fi-rr-marker",
            "count": morph_count,
            "points": morph_points,
            "abs_points": abs(morph_points),
            "detail": "Anatomy pins and calls awarded credit after spatial consensus settled.",
        },
        {
            "key": "facts",
            "label": "Validated facts",
            "icon": "fi-rr-book-alt",
            "count": fact_count,
            "points": fact_points,
            "abs_points": abs(fact_points),
            "detail": "Literature checks awarded a bonus after editor or reader validation.",
        },
    ]

    total_pos = sum(max(0, s["points"]) for s in sources)
    max_pos = max((max(0, s["points"]) for s in sources), default=0)
    top_marked = False
    for s in sources:
        pos = max(0, s["points"])
        s["share_pct"] = round(100 * pos / total_pos) if total_pos > 0 and pos > 0 else 0
        s["bar_width_pct"] = max(4, round(100 * pos / max_pos)) if max_pos > 0 and pos > 0 else 0
        is_top = bool(max_pos > 0 and pos == max_pos and not top_marked)
        if is_top:
            top_marked = True
        s["is_top"] = is_top

    total_items = sum(s["count"] for s in sources)
    total_points = sum(s["points"] for s in sources)
    return {
        "total_items": total_items,
        "total_points": total_points,
        "abs_total_points": abs(total_points),
        "gained_points": beetle_gained + orient_points + morph_points + fact_points,
        "sources": sources,
        "recent_beetles": recent_beetles,
    }


def _mode_loss_rows(key, losses):
    """Per-mode loss rows for the modal's last-30-days loss breakdown."""
    if not losses:
        return []
    if key == "classify":
        return [
            {
                "label": r["label"],
                "detail": f"{_fmt_int(r['right'])} right, {_fmt_int(r['wrong'])} wrong, {_fmt_int(r['stopped'])} stopped",
                "lost": r["lost"],
            }
            for r in losses.get("ranks", [])
            if r["lost"] > 0 or r["wrong"] > 0 or r["stopped"] > 0
        ]
    if key == "odd":
        return [
            {
                "label": r["label"],
                "detail": f"{_fmt_int(r['right'])} right, {_fmt_int(r['wrong'])} wrong",
                "lost": r["lost"],
            }
            for r in losses.get("odd", [])
            if r["lost"] > 0 or r["wrong"] > 0
        ]
    if key == "select":
        return [
            {
                "label": r["label"],
                "detail": f"{_fmt_int(r['right'])} right, {_fmt_int(r['wrong'])} wrong, {_fmt_int(r['missed'])} missed",
                "lost": r["lost"],
            }
            for r in losses.get("select", [])
            if r["lost"] > 0 or r["wrong"] > 0 or r["missed"] > 0
        ]
    if key == "pair":
        return [
            {
                "label": _PAIR_KIND_LABELS.get(r["kind"], r["kind"]),
                "detail": f"{_fmt_int(r['count'])} time{'s' if r['count'] != 1 else ''}",
                "lost": r["lost"],
            }
            for r in losses.get("pair", [])
            if r["lost"] > 0 or r["count"] > 0
        ]
    entry = next((m for m in losses.get("by_mode", []) if m["key"] == key), None)
    if entry and (entry["lost"] > 0 or entry["wrong"] > 0):
        return [{
            "label": "Validated checks missed",
            "detail": f"{_fmt_int(entry['wrong'])} of {_fmt_int(entry['checked'])} checked",
            "lost": entry["lost"],
        }]
    return []


def mode_summaries(player, *, fact_summary=None, report=None, losses=None):
    """
    Complete per-mode performance summary across all 8 game modes (ALL_GAME_MODES) for ``player``,
    using batched SQL aggregations for the Statistics and Full Report pages.
    """
    info = game_levels.for_player(player)
    perks = info["perks"]
    fact_summary = fact_game.reading_summary(player) if fact_summary is None else fact_summary
    losses = all_mode_losses(player, days=30) if losses is None else losses
    six_months_ago = timezone.now() - timedelta(days=183)

    # ------------------------------------------------------------------
    # 1. Classic 4 modes (batched: 3 queries total)
    # ------------------------------------------------------------------
    judged_q = _classic_judged_q()
    any_rank_judged = (
        Q(correct_subfamily__isnull=False)
        | Q(correct_tribe__isnull=False)
        | Q(correct_genus__isnull=False)
        | Q(correct_species__isnull=False)
    )
    rank_aggs = {}
    for r in game.RANKS:
        rank_aggs[f"{r}_n"] = Count("id", filter=judged_q & Q(**{f"correct_{r}__isnull": False}))
        rank_aggs[f"{r}_ok"] = Count("id", filter=judged_q & Q(**{f"correct_{r}": True}))

    classic_rows = {
        row["mode"]: row
        for row in GameAnswer.objects.filter(player=player, mode__in=CLASSIC_MODES)
        .values("mode")
        .annotate(
            played=Count("id", filter=Q(skipped=False)),
            checked_items=Count("id", filter=judged_q & any_rank_judged),
            **rank_aggs,
        )
    }
    classic_pts = {
        row["answer__mode"]: row
        for row in AnswerPoints.objects.filter(answer__player=player, answer__mode__in=CLASSIC_MODES)
        .values("answer__mode")
        .annotate(
            net=Sum("points"),
            earned=Sum("points", filter=Q(points__gt=0)),
            lost=Sum("points", filter=Q(points__lt=0)),
        )
    }
    classic_monthly_raw = defaultdict(list)
    for row in (
        GameAnswer.objects.filter(player=player, mode__in=CLASSIC_MODES, answered_at__gte=six_months_ago)
        .annotate(month=TruncMonth("answered_at"))
        .values("mode", "month")
        .annotate(played=Count("id", filter=Q(skipped=False)), **rank_aggs)
        .order_by("mode", "month")
    ):
        ok = sum(int(row[f"{r}_ok"] or 0) for r in game.RANKS)
        n = sum(int(row[f"{r}_n"] or 0) for r in game.RANKS)
        classic_monthly_raw[row["mode"]].append({"month": row["month"], "played": row["played"], "ok": ok, "n": n})

    # ------------------------------------------------------------------
    # 2. Orientation (batched: 3 queries)
    # ------------------------------------------------------------------
    orient_proven = bool(
        OrientGamePlayer.objects.filter(pk=player.pk).values_list("proven", flat=True).first()
    )
    orient_agg = OrientGameAnswer.objects.filter(player=player, choice__in=ORIENT_JUDGED).aggregate(
        played=Count("id"),
        checked=Count("id", filter=Q(correct__isnull=False)),
        checked_right=Count("id", filter=Q(correct=True)),
        settled_right=Count(
            "id",
            filter=Q(kind__in=(OrientGameAnswer.Kind.OPEN, OrientGameAnswer.Kind.SETTLED), correct=True),
        ),
        net=Sum("points"),
        earned=Sum("points", filter=Q(points__gt=0)),
        lost=Sum("points", filter=Q(points__lt=0)),
    )
    orient_choices = list(
        OrientGameAnswer.objects.filter(player=player, choice__in=ORIENT_JUDGED)
        .values("choice")
        .annotate(
            n=Count("id"),
            chk=Count("id", filter=Q(correct__isnull=False)),
            ok=Count("id", filter=Q(correct=True)),
        )
        .order_by("-n", "choice")
    )
    orient_monthly_rows = list(
        OrientGameAnswer.objects.filter(player=player, choice__in=ORIENT_JUDGED)
        .filter(_window_q(six_months_ago))
        .annotate(month=TruncMonth(Coalesce("answered_at", "created_at")))
        .values("month")
        .annotate(
            played=Count("id"),
            n=Count("id", filter=Q(correct__isnull=False)),
            ok=Count("id", filter=Q(correct=True)),
        )
        .order_by("month")
    )

    # ------------------------------------------------------------------
    # 3. Morphology Map & Morphology Picker (batched: 4 queries)
    # ------------------------------------------------------------------
    morph_proven = bool(
        MorphGamePlayer.objects.filter(pk=player.pk).values_list("proven", flat=True).first()
    )
    morph_by_fmt = {
        row["format"]: row
        for row in MorphGameAnswer.objects.filter(player=player, choice__in=MORPH_JUDGED)
        .values("format")
        .annotate(
            played=Count("id"),
            pins=Count("id", filter=Q(pin_x__isnull=False, pin_y__isnull=False)),
            not_visible=Count("id", filter=Q(choice=NOT_VISIBLE)),
            matches=Count("id", filter=Q(choice=MATCH)),
            wrong_opt=Count("id", filter=Q(choice=WRONG_OPT)),
            checked=Count("id", filter=Q(right__isnull=False)),
            checked_right=Count("id", filter=Q(right=True)),
            net=Sum("points"),
            earned=Sum("points", filter=Q(points__gt=0)),
            lost=Sum("points", filter=Q(points__lt=0)),
        )
    }
    morph_top_parts = list(
        MorphGameAnswer.objects.filter(player=player, format=CHECK_PHOTO, choice__in=MORPH_JUDGED)
        .exclude(body_part="")
        .values("body_part")
        .annotate(
            n=Count("id"),
            chk=Count("id", filter=Q(right__isnull=False)),
            ok=Count("id", filter=Q(right=True)),
        )
        .order_by("-n", "body_part")[:6]
    )
    morph_monthly_raw = defaultdict(list)
    for row in (
        MorphGameAnswer.objects.filter(player=player, choice__in=MORPH_JUDGED)
        .filter(_window_q(six_months_ago))
        .annotate(month=TruncMonth(Coalesce("answered_at", "created_at")))
        .values("format", "month")
        .annotate(
            played=Count("id"),
            n=Count("id", filter=Q(right__isnull=False)),
            ok=Count("id", filter=Q(right=True)),
        )
        .order_by("format", "month")
    ):
        morph_monthly_raw[row["format"]].append(row)

    # ------------------------------------------------------------------
    # 4. Fact Check (batched: 2 queries, reusing fact_summary)
    # ------------------------------------------------------------------
    fact_pts_agg = FactGameAnswer.objects.filter(player=player, choice__in=FACT_JUDGED).aggregate(
        played=Count("id"),
        net=Sum("points"),
        earned=Sum("points", filter=Q(points__gt=0)),
        lost=Sum("points", filter=Q(points__lt=0)),
    )
    fact_monthly_rows = list(
        FactGameAnswer.objects.filter(player=player, choice__in=FACT_JUDGED)
        .filter(_window_q(six_months_ago))
        .annotate(month=TruncMonth(Coalesce("answered_at", "created_at")))
        .values("month")
        .annotate(
            played=Count("id"),
            n=Count("id", filter=Q(source_shown=True, proof__isnull=False) | Q(source_shown=False, right__isnull=False)),
            ok=Count("id", filter=Q(source_shown=True, proof=True) | Q(source_shown=False, right=True)),
        )
        .order_by("month")
    )

    # ------------------------------------------------------------------
    # Assemble ordered 8-mode summary dicts
    # ------------------------------------------------------------------
    modes = []
    for key, name, level, _perk, icon in game_levels.ALL_GAME_MODES:
        unlocked = game_levels.mode_unlocked(key, perks)
        play_url = _mode_play_url(key)
        loss_rows = _mode_loss_rows(key, losses)

        if key in CLASSIC_MODES:
            row = classic_rows.get(key) or {}
            pts = classic_pts.get(key) or {}
            played = int(row.get("played") or 0)
            checked_items = int(row.get("checked_items") or 0)
            total_n = sum(int(row.get(f"{r}_n") or 0) for r in game.RANKS)
            total_ok = sum(int(row.get(f"{r}_ok") or 0) for r in game.RANKS)
            checked = checked_items if checked_items else total_n
            accuracy = (total_ok / total_n) if total_n else None
            net_points = round(float(pts.get("net") or 0.0))
            points_earned = round(float(pts.get("earned") or 0.0))
            points_lost = round(abs(float(pts.get("lost") or 0.0)))
            bars = []
            for r in game.RANKS:
                rn = int(row.get(f"{r}_n") or 0)
                rok = int(row.get(f"{r}_ok") or 0)
                if rn:
                    r_acc = rok / rn
                    pct = round(r_acc * 100)
                    bars.append({
                        "label": RANK_LABELS[r],
                        "pct": pct,
                        "count": rn,
                        "detail": f"{pct}% ({_fmt_int(rok)}/{_fmt_int(rn)})",
                        "scale_class": f"scale-fill-{value_step(r_acc)}",
                    })
            bars_heading = "Validated accuracy by rank"
            unit_singular = "grid" if key in ("odd", "select") else "beetle"
            if not played:
                metric_label = "Not played yet" if unlocked else f"Unlocks at Level {level}"
            elif accuracy is not None:
                metric_label = f"{round(accuracy * 100)}% \u00b7 {_plural(played, unit_singular)}"
            else:
                metric_label = _plural(played, unit_singular)
            highlights = [
                {"label": "Played", "value": _fmt_int(played), "sub": f"{unit_singular}s" if played != 1 else unit_singular, "value_class": "text-gray-900"},
                {
                    "label": "Accuracy",
                    "value": f"{round(accuracy * 100)}%" if accuracy is not None else "\u2014",
                    "sub": f"{_fmt_int(checked)} validated" if checked else "No validated checks",
                    "value_class": f"scale-{value_step(accuracy)}" if accuracy is not None else "text-gray-500",
                },
                {"label": "Net points", "value": _signed_pts(net_points), "sub": f"+{_fmt_int(points_earned)} earned" if points_earned else "", "value_class": "text-gray-900"},
                {"label": "Points lost", "value": f"\u2212{_fmt_int(points_lost)}" if points_lost else "0", "sub": "all time", "value_class": "text-red-700" if points_lost else "text-gray-500"},
            ]
            monthly = _build_monthly_list(classic_monthly_raw.get(key, []))
            extra = {}

        elif key == "orient":
            played = int(orient_agg["played"] or 0)
            checked = int(orient_agg["checked"] or 0)
            checked_right = int(orient_agg["checked_right"] or 0)
            settled_right = int(orient_agg["settled_right"] or 0)
            accuracy = (checked_right / checked) if checked else None
            net_points = round(float(orient_agg["net"] or 0.0))
            points_earned = round(float(orient_agg["earned"] or 0.0))
            points_lost = round(abs(float(orient_agg["lost"] or 0.0)))
            bars = []
            if checked:
                pct = round(accuracy * 100)
                bars.append({
                    "label": "Validated checks",
                    "pct": pct,
                    "count": checked,
                    "detail": f"{pct}% ({_fmt_int(checked_right)}/{_fmt_int(checked)})",
                    "scale_class": f"scale-fill-{value_step(accuracy)}",
                })
            max_view = max((int(c["n"] or 0) for c in orient_choices), default=0)
            valid_orient_keys = set(ORIENT_JUDGED)
            for c in orient_choices:
                ckey = c["choice"]
                if ckey not in valid_orient_keys:
                    continue
                n = int(c["n"] or 0)
                chk = int(c["chk"] or 0)
                ok = int(c["ok"] or 0)
                if chk:
                    c_acc = ok / chk
                    detail = f"{_fmt_int(n)} ({round(c_acc * 100)}% right)"
                    scale_cls = f"scale-fill-{value_step(c_acc)}"
                else:
                    detail = _plural(n, "aspect")
                    scale_cls = "bg-gray-600"
                bars.append({
                    "label": orientation_label(ckey),
                    "pct": round(100 * n / max_view) if max_view else 0,
                    "count": n,
                    "detail": detail,
                    "scale_class": scale_cls,
                })
            bars_heading = "Aspects & validated checks"
            if not played:
                metric_label = "Not played yet" if unlocked else f"Unlocks at Level {level}"
            elif accuracy is not None:
                metric_label = f"{round(accuracy * 100)}% \u00b7 {_plural(played, 'aspect')}"
            else:
                metric_label = _plural(played, "aspect")
            highlights = [
                {"label": "Aspects labelled", "value": _fmt_int(played), "sub": "aspects", "value_class": "text-gray-900"},
                {
                    "label": "Accuracy",
                    "value": f"{round(accuracy * 100)}%" if accuracy is not None else "\u2014",
                    "sub": f"{_fmt_int(checked)} validated" if checked else "No validated checks",
                    "value_class": f"scale-{value_step(accuracy)}" if accuracy is not None else "text-gray-500",
                },
                {"label": "Net points", "value": _signed_pts(net_points), "sub": f"+{_fmt_int(points_earned)} earned" if points_earned else "", "value_class": "text-gray-900"},
                {
                    "label": "Consensus",
                    "value": "Proven" if orient_proven else _fmt_int(settled_right),
                    "sub": "expert status" if orient_proven else "settled right",
                    "value_class": "text-green-700" if orient_proven else "text-gray-900",
                },
            ]
            monthly = _build_monthly_list(orient_monthly_rows)
            extra = {"proven": orient_proven, "settled_right": settled_right}

        elif key == "morph_locate":
            row = morph_by_fmt.get(CHECK_PHOTO) or {}
            played = int(row.get("played") or 0)
            pins = int(row.get("pins") or 0)
            not_visible = int(row.get("not_visible") or 0)
            checked = int(row.get("checked") or 0)
            checked_right = int(row.get("checked_right") or 0)
            accuracy = (checked_right / checked) if checked else None
            net_points = round(float(row.get("net") or 0.0))
            points_earned = round(float(row.get("earned") or 0.0))
            points_lost = round(abs(float(row.get("lost") or 0.0)))
            bars = []
            if checked:
                pct = round(accuracy * 100)
                bars.append({
                    "label": "Validated pin checks",
                    "pct": pct,
                    "count": checked,
                    "detail": f"{pct}% ({_fmt_int(checked_right)}/{_fmt_int(checked)})",
                    "scale_class": f"scale-fill-{value_step(accuracy)}",
                })
            max_part = max((int(p["n"] or 0) for p in morph_top_parts), default=0)
            for p in morph_top_parts:
                n = int(p["n"] or 0)
                chk = int(p["chk"] or 0)
                ok = int(p["ok"] or 0)
                if chk:
                    p_acc = ok / chk
                    detail = f"{_fmt_int(n)} ({round(p_acc * 100)}% right)"
                    scale_cls = f"scale-fill-{value_step(p_acc)}"
                else:
                    detail = _plural(n, "pin")
                    scale_cls = "bg-gray-600"
                bars.append({
                    "label": p["body_part"].capitalize(),
                    "pct": round(100 * n / max_part) if max_part else 0,
                    "count": n,
                    "detail": detail,
                    "scale_class": scale_cls,
                })
            if not_visible and played:
                bars.append({
                    "label": "Marked not visible",
                    "pct": round(100 * not_visible / played),
                    "count": not_visible,
                    "detail": f"{_fmt_int(not_visible)} of {_fmt_int(played)}",
                    "scale_class": "bg-gray-400",
                })
            bars_heading = "Top anatomical parts pinned"
            if not played:
                metric_label = "Not played yet" if unlocked else f"Unlocks at Level {level}"
            elif accuracy is not None:
                metric_label = f"{round(accuracy * 100)}% \u00b7 {_plural(pins or played, 'pin')}"
            elif pins:
                metric_label = _plural(pins, "pin")
            else:
                metric_label = f"{_fmt_int(played)} answered"
            highlights = [
                {"label": "Pins placed", "value": _fmt_int(pins), "sub": f"{_fmt_int(played)} total" if played != pins else "landmarks", "value_class": "text-gray-900"},
                {
                    "label": "Accuracy",
                    "value": f"{round(accuracy * 100)}%" if accuracy is not None else "\u2014",
                    "sub": f"{_fmt_int(checked)} validated" if checked else "No validated checks",
                    "value_class": f"scale-{value_step(accuracy)}" if accuracy is not None else "text-gray-500",
                },
                {"label": "Net points", "value": _signed_pts(net_points), "sub": f"+{_fmt_int(points_earned)} earned" if points_earned else "", "value_class": "text-gray-900"},
                {
                    "label": "Not visible" if not morph_proven else "Status",
                    "value": "Proven" if morph_proven else _fmt_int(not_visible),
                    "sub": f"{_fmt_int(not_visible)} not visible" if morph_proven else "angle calls",
                    "value_class": "text-green-700" if morph_proven else "text-gray-900",
                },
            ]
            monthly = _build_monthly_list(morph_monthly_raw.get(CHECK_PHOTO, []))
            extra = {"pins": pins, "not_visible": not_visible, "proven": morph_proven}

        elif key == "morph_pair":
            row = morph_by_fmt.get(MATCH_BEETLE) or {}
            played = int(row.get("played") or 0)
            matches = int(row.get("matches") or 0)
            not_visible = int(row.get("not_visible") or 0)
            wrong_opt = int(row.get("wrong_opt") or 0)
            checked = int(row.get("checked") or 0)
            checked_right = int(row.get("checked_right") or 0)
            accuracy = (checked_right / checked) if checked else None
            net_points = round(float(row.get("net") or 0.0))
            points_earned = round(float(row.get("earned") or 0.0))
            points_lost = round(abs(float(row.get("lost") or 0.0)))
            bars = []
            if checked:
                pct = round(accuracy * 100)
                bars.append({
                    "label": "Validated checks",
                    "pct": pct,
                    "count": checked,
                    "detail": f"{pct}% ({_fmt_int(checked_right)}/{_fmt_int(checked)})",
                    "scale_class": f"scale-fill-{value_step(accuracy)}",
                })
            if played:
                if matches:
                    mpct = round(100 * matches / played)
                    bars.append({
                        "label": "Matched traits",
                        "pct": mpct,
                        "count": matches,
                        "detail": f"{_fmt_int(matches)} of {_fmt_int(played)} ({mpct}%)",
                        "scale_class": "scale-fill-great",
                    })
                if not_visible:
                    nvpct = round(100 * not_visible / played)
                    bars.append({
                        "label": "Part not visible",
                        "pct": nvpct,
                        "count": not_visible,
                        "detail": f"{_fmt_int(not_visible)} of {_fmt_int(played)} ({nvpct}%)",
                        "scale_class": "bg-gray-400",
                    })
                if wrong_opt:
                    wpct = round(100 * wrong_opt / played)
                    bars.append({
                        "label": "Wrong picks",
                        "pct": wpct,
                        "count": wrong_opt,
                        "detail": f"{_fmt_int(wrong_opt)} of {_fmt_int(played)} ({wpct}%)",
                        "scale_class": "scale-fill-fair",
                    })
            bars_heading = "Check & answer breakdown"
            if not played:
                metric_label = "Not played yet" if unlocked else f"Unlocks at Level {level}"
            elif accuracy is not None:
                metric_label = f"{round(accuracy * 100)}% \u00b7 {_plural(played, 'grid')}"
            else:
                metric_label = _plural(played, "grid")
            highlights = [
                {"label": "Played", "value": _fmt_int(played), "sub": "grids" if played != 1 else "grid", "value_class": "text-gray-900"},
                {
                    "label": "Accuracy",
                    "value": f"{round(accuracy * 100)}%" if accuracy is not None else "\u2014",
                    "sub": f"{_fmt_int(checked)} validated" if checked else "No validated checks",
                    "value_class": f"scale-{value_step(accuracy)}" if accuracy is not None else "text-gray-500",
                },
                {"label": "Net points", "value": _signed_pts(net_points), "sub": f"+{_fmt_int(points_earned)} earned" if points_earned else "", "value_class": "text-gray-900"},
                {"label": "Points lost", "value": f"\u2212{_fmt_int(points_lost)}" if points_lost else "0", "sub": "all time", "value_class": "text-red-700" if points_lost else "text-gray-500"},
            ]
            monthly = _build_monthly_list(morph_monthly_raw.get(MATCH_BEETLE, []))
            extra = {"matches": matches, "not_visible": not_visible}

        else:  # "source" (Fact Check)
            sources_checked = int(fact_summary.get("sources_checked") or 0)
            checks = int(fact_summary.get("checks") or 0)
            checks_right = int(fact_summary.get("checks_right") or 0)
            check_acc = fact_summary.get("check_accuracy")
            recall = int(fact_summary.get("recall") or 0)
            recall_right = int(fact_summary.get("recall_right") or 0)
            recall_acc = fact_summary.get("recall_accuracy")
            flags_updated = int(fact_summary.get("flags_updated") or 0)
            proven_reader = bool(fact_summary.get("proven"))

            played = int(fact_pts_agg["played"] or (sources_checked + recall))
            checked = checks if checks else recall
            accuracy = check_acc if checks else recall_acc
            net_points = round(float(fact_pts_agg["net"] or 0.0))
            points_earned = round(float(fact_pts_agg["earned"] or 0.0))
            points_lost = round(abs(float(fact_pts_agg["lost"] or 0.0)))
            bars = []
            if checks:
                pct = round(check_acc * 100)
                bars.append({
                    "label": "Reading checks",
                    "pct": pct,
                    "count": checks,
                    "detail": f"{pct}% ({_fmt_int(checks_right)}/{_fmt_int(checks)})",
                    "scale_class": f"scale-fill-{value_step(check_acc)}",
                })
            if recall:
                pct = round(recall_acc * 100)
                bars.append({
                    "label": "Memory recall",
                    "pct": pct,
                    "count": recall,
                    "detail": f"{pct}% ({_fmt_int(recall_right)}/{_fmt_int(recall)})",
                    "scale_class": f"scale-fill-{value_step(recall_acc)}",
                })
            bars_heading = "Reading & recall accuracy"
            if not played:
                metric_label = "Not played yet" if unlocked else f"Unlocks at Level {level}"
            elif accuracy is not None and sources_checked:
                metric_label = f"{round(accuracy * 100)}% \u00b7 {_plural(sources_checked, 'source')}"
            elif sources_checked:
                metric_label = _plural(sources_checked, "source")
            else:
                metric_label = _plural(recall, "recall check")
            highlights = [
                {"label": "Sources checked", "value": _fmt_int(sources_checked), "sub": "Proven reader" if proven_reader else "publications", "value_class": "text-gray-900"},
                {
                    "label": "Reading checks",
                    "value": f"{round(check_acc * 100)}%" if check_acc is not None else "\u2014",
                    "sub": f"{_fmt_int(checks_right)}/{_fmt_int(checks)}" if checks else "No checks yet",
                    "value_class": f"scale-{value_step(check_acc)}" if check_acc is not None else "text-gray-500",
                },
                {
                    "label": "Memory recall",
                    "value": f"{round(recall_acc * 100)}%" if recall_acc is not None else "\u2014",
                    "sub": f"{_fmt_int(recall_right)}/{_fmt_int(recall)}" if recall else "No recall yet",
                    "value_class": f"scale-{value_step(recall_acc)}" if recall_acc is not None else "text-gray-500",
                },
                {
                    "label": "Flags updated",
                    "value": _fmt_int(flags_updated),
                    "sub": _signed_pts(net_points),
                    "value_class": "text-green-700" if flags_updated else "text-gray-900",
                },
            ]
            monthly = _build_monthly_list(fact_monthly_rows)
            extra = {
                "by_kind": fact_summary.get("by_kind") or [],
                "has_by_kind": bool(sources_checked or recall),
                "lit_experts": fact_summary.get("lit_experts") or [],
                "complete_experts": fact_summary.get("complete_experts") or [],
                "proven": proven_reader,
            }

        modes.append({
            "key": key,
            "name": name,
            "icon": icon,
            "level": level,
            "unlocked": unlocked,
            "play_url": play_url,
            "played": played,
            "checked": checked,
            "accuracy": accuracy,
            "accuracy_step": value_step(accuracy),
            "net_points": net_points,
            "abs_net_points": abs(net_points),
            "points_earned": points_earned,
            "points_lost": points_lost,
            "share_pct": 0,
            "bar_width_pct": 0,
            "metric_label": metric_label,
            "bars": bars,
            "bars_heading": bars_heading,
            "highlights": highlights,
            "loss_rows": loss_rows,
            "monthly": monthly,
            **extra,
        })

    positive_total = sum(max(0, m["net_points"]) for m in modes)
    max_positive_points = float(max((max(0, m["net_points"]) for m in modes), default=0))
    for m in modes:
        pos = max(0, m["net_points"])
        m["share_pct"] = round(100 * pos / positive_total) if positive_total > 0 else 0
        m["bar_width_pct"] = round(100 * pos / max_positive_points) if max_positive_points > 0 else 0

    points_ranked = sorted(
        (m for m in modes if m["net_points"] > 0),
        key=lambda m: (-m["net_points"], -m["played"], m["name"]),
    )
    top_earning_mode = points_ranked[0] if points_ranked else None
    total_net_points = sum(m["net_points"] for m in modes)

    return {
        "modes": modes,
        "points_ranked": points_ranked,
        "top_earning_mode": top_earning_mode,
        "max_positive_points": max_positive_points,
        "total_net_points": total_net_points,
    }
