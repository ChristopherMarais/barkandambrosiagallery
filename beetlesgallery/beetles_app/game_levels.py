"""
Levels and the perks they unlock in the Beetle ID game.

A level needs two things: **points** (they grow the more you play, see game_scoring.py) and **reliability**
(how often you are right about beetles we know, the rating in PlayerScore). So a level says both how much a
player has played and how far their answers can be trusted. Reliability can go down as well as up, so the higher
levels are kept only while the answers stay good.

    level  name                         points  reliability  unlocks
    1      Egg                               0       -       Similarity
    2      Larva                            50       -       Odd One Out, and choosing your game
    3      Pupa                            150      35%      Find Them All; focus on one subfamily; more photos of each beetle
    4      Teneral                     400      50%      Naming; focus on one tribe; lighting
    5      Tunnel master                   800      60%      focus on one genus
    6      Gallery engineer               1500      70%      your labels go to curators as suggestions
    7      Fungus farmer                  3000      75%
    8      Brood guardian                 6000      80%
    9      Colony founder                10000      85%
    10     King of Bark and Ambrosia     25000      92%

Separately from levels, a player who proves themselves on one part of the tree is an *Naming expert* there
(game_trust.py: GAME_TRUST_IMAGES_PER_SPECIES validated images named in each of at least GAME_TRUST_CHILDREN_SHARE of
its members, at least GAME_TRUST_MIN_JUDGED answers in all, and at least GAME_TRUST_MIN_ACCURACY of them right, 90%
by default). When at least GAME_AUTO_APPLY_MIN_EXPERTS (two) of them, each proven directly in the label's genus and
among the most reliable players overall, agree on a beetle that has no name yet, their name is written straight into
the database (game_trust.auto_apply_expert_labels), still marked unvalidated so a curator can confirm it. Nobody
else's labels skip review: a *Distinction expert*, who tells a taxon's beetles apart as reliably, unlocks nothing.
"""
from .game import game_setting

PROPOSALS = "proposals"
CHOOSE_GAME = "choose_game"
ODD_ONE_OUT = "odd_one_out"
SELECT_ALL = "select_all"
IDENTIFY = "identification"
SPECIMEN_PHOTOS = "specimen_photos"
LIGHT = "light"
MORPHOLOGY = "morphology"
FACT_CHECK = "fact_check"
PERKS = {
    ODD_ONE_OUT: ("Odd One Out", "A new game: find the beetle that doesn't belong with the rest."),
    CHOOSE_GAME: ("Choose your game", "Play one game, or All modes: every game you have, mixed."),
    SELECT_ALL: ("Find Them All", "A new game: select every beetle of one group in a grid."),
    IDENTIFY: ("Naming", "Name beetles: subfamily, tribe, genus and species."),
    "focus_subfamily": ("Focus on a subfamily", "Choose one subfamily and the game shows you only its beetles."),
    "focus_tribe": ("Focus on a tribe", "Narrow your focus to a single tribe."),
    "focus_genus": ("Focus on a genus", "Narrow your focus to a single genus."),
    MORPHOLOGY: ("Morphology", "Connect morphological trait descriptions to beetle photos."),
    FACT_CHECK: ("Fact Check", "Read scientific publications and verify literature facts."),
    SPECIMEN_PHOTOS: (
        "More photos of each beetle",
        "When the same beetle was photographed more than once, see its other photos too (only photos of that one beetle).",
    ),
    LIGHT: ("Lighting", "Make a dark or flat photo brighter or sharper while you look at it."),
    PROPOSALS: (
        "Your labels go to curators",
        "You seem to know your bark beetles: your names for beetles nobody has checked yet are now sent to the "
        "curators as suggestions.",
    ),
}

# (points, reliability, name, perks). The games open one by one, easiest first: Orientation & Similarity from the
# start, then Odd One Out, Find Them All, Naming, Morphology, and Fact Check.
LEVELS = [
    (0, 0.0, "Egg", []),
    (50, 0.0, "Larva", [ODD_ONE_OUT, CHOOSE_GAME]),
    (150, 0.35, "Pupa", [SELECT_ALL, "focus_subfamily", SPECIMEN_PHOTOS]),
    (400, 0.5, "Teneral", [IDENTIFY, "focus_tribe", LIGHT]),
    # After the teneral adult, a bark beetle's life: it bores in, carves its galleries, farms its fungus, guards its
    # brood and founds a colony. (Not "Taxonomist": that word is kept for real taxonomists' identifications.)
    (800, 0.6, "Tunnel master", ["focus_genus", MORPHOLOGY]),
    (1500, 0.7, "Gallery engineer", [PROPOSALS, FACT_CHECK]),
    (3000, 0.75, "Fungus farmer", []),
    (6000, 0.8, "Brood guardian", []),
    (10000, 0.85, "Colony founder", []),
    (25000, 0.92, "King of Bark and Ambrosia", []),
]
FOCUS_PERK = {"subfamily": "focus_subfamily", "tribe": "focus_tribe", "genus": "focus_genus"}
# One icon per level (Flaticon uicons, regular rounded), from egg to crown
LEVEL_ICONS = ["fi-rr-egg", "fi-rr-worm", "fi-rr-hourglass", "fi-rr-bug", "fi-rr-pickaxe", "fi-rr-route",
               "fi-rr-mushroom", "fi-rr-shield", "fi-rr-house-tree", "fi-rr-crown"]


def level_icon(level):
    """The icon class for a level (1-based)."""
    try:
        return LEVEL_ICONS[max(1, min(int(level), len(LEVEL_ICONS))) - 1]
    except (TypeError, ValueError):
        return LEVEL_ICONS[0]


def level_index(score, rating):
    """0-based index of the highest level whose points and reliability are both reached."""
    reached = 0
    for i, (points, reliability, _, _) in enumerate(LEVELS):
        if score >= points and rating >= reliability:
            reached = i
        else:
            break
    return reached


def perk_level(perk):
    """1-based level that unlocks ``perk``."""
    return next(i for i, (_, _, _, perks) in enumerate(LEVELS) if perk in perks) + 1


def pair_share(level):
    """
    Share of Family Ties in the mixed feed: beginners get mostly Family Ties (easier to answer usefully), experts
    mostly Name That Beetle. From GAME_PAIR_SHARE_START at level 1 down to GAME_PAIR_SHARE_END at the top level.
    """
    start = game_setting("GAME_PAIR_SHARE_START", 0.7)
    end = game_setting("GAME_PAIR_SHARE_END", 0.15)
    return start + (end - start) * (level - 1) / (len(LEVELS) - 1)


# The games, in the order they open, and the unlock each needs (Similarity needs none)
GAMES = ("pair", "odd", "select", "classify")
GAME_PERK = {"odd": ODD_ONE_OUT, "select": SELECT_ALL, "classify": IDENTIFY}
GAME_NAMES = {"pair": "Similarity", "odd": "Odd One Out", "select": "Find Them All", "classify": "Naming"}


def games(perks):
    """The games these unlocks open, easiest first."""
    return [g for g in GAMES if g not in GAME_PERK or GAME_PERK[g] in perks]


def game_level(game):
    """1-based level that opens ``game``."""
    return perk_level(GAME_PERK[game]) if game in GAME_PERK else 1


def game_shares(level, available):
    """
    {game: share of the mixed feed} over the ``available`` games. Similarity and Identification split as pair_share
    says (beginners mostly Similarity, experts mostly Identification); Odd One Out and Select all weigh GAME_ODD_SHARE
    and GAME_SELECT_SHARE beside them.
    """
    pair = pair_share(level)
    weights = {"pair": pair, "odd": game_setting("GAME_ODD_SHARE", 0.3), "select": game_setting("GAME_SELECT_SHARE", 0.25),
               "classify": 1 - pair}
    weights = {g: w for g, w in weights.items() if g in available}
    total = sum(weights.values())
    if total <= 0:   # e.g. Similarity alone, with its share set to nothing: it still plays
        return {g: 1 / len(weights) for g in weights}
    return {g: w / total for g, w in weights.items()}


def unlocked_perks(index):
    return {perk for _, _, _, perks in LEVELS[: index + 1] for perk in perks}


def proposal_level():
    """1-based level from which a player's labels go to curators as suggestions."""
    return next(i for i, (_, _, _, perks) in enumerate(LEVELS) if PROPOSALS in perks) + 1


def morph_level():
    """1-based level that unlocks Morphology."""
    return perk_level(MORPHOLOGY)


def fact_check_level():
    """1-based level that unlocks Fact Check."""
    return perk_level(FACT_CHECK)


FACT_MIN_SESSION_ANSWERS = 5


def all_mode_shares(player, info=None, available_extra=None, session_answered=0, skipped_fact=False):
    """
    Dynamic normalized {mode: share} weights across all unlocked games in "All modes":
    - orient: beginner-only (L1 ~0.45, L2 ~0.25, L3 ~0.12; 0.0 at L4+ or once proven in Orientation or Naming)
    - pair / odd / select / classify: level-driven classic shares (pair_share + GAME_ODD_SHARE / GAME_SELECT_SHARE)
    - morph: L5+ when available (~0.18 at L5 scaling gently to ~0.25 with level; eases down if check accuracy < 55%)
    - fact: L6+ when available, strictly 0.0 until session_answered >= FACT_MIN_SESSION_ANSWERS (5) or when
      skipped_fact=True in this sitting; ~0.06 at L6 scaling gently to ~0.10 once warmed up.
    ``available_extra`` (optional iterable of {"orient", "morph", "fact"}) overrides live availability checks.
    """
    from . import fact_game, morph_game, orient_game
    from .morph_game_models import MorphGamePlayer

    info = for_player(player) if info is None else info
    level = info["level"]
    perks = info["perks"]
    avail = set(available_extra) if available_extra is not None else None

    classic_shares = game_shares(level, games(perks))
    weights = {}

    orient_ok = ("orient" in avail) if avail is not None else orient_game.available()
    if orient_ok and orient_game.is_beginner_for_orientation(player, info=info):
        orient_w = {1: 0.45, 2: 0.25, 3: 0.12}.get(level, 0.0)
        if orient_w > 0:
            weights["orient"] = orient_w

    morph_ok = ("morph" in avail) if avail is not None else morph_game.available()
    if morph_ok and MORPHOLOGY in perks:
        t = max(0.0, min(1.0, (level - morph_level()) / max(1, len(LEVELS) - morph_level())))
        morph_w = 0.18 + 0.07 * t
        mp = MorphGamePlayer.objects.filter(pk=player.pk).values_list("checks_right", "checks").first()
        if mp and mp[1] >= 5 and (mp[0] / mp[1]) < 0.55:
            morph_w *= 0.7
        weights["morph"] = morph_w

    fact_ok = ("fact" in avail) if avail is not None else fact_game.available()
    if (
        fact_ok
        and FACT_CHECK in perks
        and int(session_answered or 0) >= FACT_MIN_SESSION_ANSWERS
        and not skipped_fact
    ):
        t = max(0.0, min(1.0, (level - fact_check_level()) / max(1, len(LEVELS) - fact_check_level())))
        weights["fact"] = 0.06 + 0.04 * t

    classic_budget = max(0.15, 1.0 - sum(weights.values()))
    for g, share in classic_shares.items():
        weights[g] = classic_budget * share

    total = sum(weights.values())
    if total <= 0:
        return {}
    return {k: v / total for k, v in weights.items() if v > 0}


def describe(score, rating):
    """Everything the game home, the feed and the unlocks page show about a player's level."""
    index = level_index(score, rating)
    points, reliability, name, _ = LEVELS[index]
    nxt = LEVELS[index + 1] if index + 1 < len(LEVELS) else None
    shown_score = round(score)
    info = {
        "level": index + 1, "name": name, "score": score, "rating": rating,
        "perks": unlocked_perks(index), "proposals": PROPOSALS in unlocked_perks(index),
        "next": None, "progress": 1.0,
    }
    if nxt:
        need_points, need_rating, next_name, next_perks = nxt
        span = max(1.0, need_points - points)
        info["next"] = {
            "level": index + 2, "name": next_name, "points": need_points,
            "points_needed": max(0, int(need_points) - shown_score),
            "rating_needed": need_rating, "rating_short": rating < need_rating,
            "perks": [PERKS[p][0] for p in next_perks],
        }
        info["progress"] = max(0.0, min(1.0, (score - points) / span))
    return info


def _preference_perks(player_or_id):
    """(granted_perks, kept_perks) from the player's GamePreference, both lists."""
    from .models import GamePreference

    pid = getattr(player_or_id, "pk", player_or_id)
    row = GamePreference.objects.filter(player_id=pid).values_list("granted_perks", "kept_perks").first()
    return (row[0] or [], row[1] or []) if row else ([], [])


def _granted_from(perks):
    return set(PERKS) if "all" in perks else {p for p in perks if p in PERKS}


def granted(player_or_id):
    """Unlocks a superuser granted this player, whatever their level (GamePreference.granted_perks)."""
    return _granted_from(_preference_perks(player_or_id)[0])


def level_ratings_for(player_ids):
    """{player_id: best extra reliability (Wilson lower bound)} across Fact Check, Morphology, and Orientation."""
    from .fact_game_models import FactGameReader
    from .game_scoring import wilson
    from .morph_game_models import MorphGamePlayer
    from .orient_game_models import OrientGamePlayer

    ids = list(player_ids)
    if not ids:
        return {}
    best = {}
    for model in (FactGameReader, MorphGamePlayer, OrientGamePlayer):
        for pid, right, checks in model.objects.filter(pk__in=ids, checks__gt=0).values_list(
            "player_id", "checks_right", "checks"
        ):
            r = wilson(right, checks)
            if r > best.get(pid, 0.0):
                best[pid] = r
    return best


def for_player(player):
    """
    describe() for this player, plus any unlocks a superuser granted them, and any they kept from before the levels
    changed (those count as unlocks, but unlike a grant they don't open every rank).
    Fact Check, Morphology, and Orientation reliability can help raise a player's level, while image-label proposals
    stay gated by image-only rating (PlayerScore.rating) or an explicit grant.
    """
    from django.contrib.auth import get_user_model

    from .game_scoring import score_for, wilson

    s = score_for(player)
    row = (
        get_user_model()
        .objects.filter(pk=player.pk)
        .values_list(
            "fact_game_reader__checks_right",
            "fact_game_reader__checks",
            "morph_game_player__checks_right",
            "morph_game_player__checks",
            "orient_game_player__checks_right",
            "orient_game_player__checks",
        )
        .first()
    )
    fr_right, fr_checks, mg_right, mg_checks, og_right, og_checks = (
        row if row else (None, None, None, None, None, None)
    )
    fact_rating = wilson(fr_right, fr_checks) if fr_checks else 0.0
    morph_rating = wilson(mg_right, mg_checks) if mg_checks else 0.0
    orient_rating = wilson(og_right, og_checks) if og_checks else 0.0
    level_rating = max(s.rating, fact_rating, morph_rating, orient_rating)
    info = describe(s.score, level_rating)
    info["image_level"] = level_index(s.score, s.rating) + 1
    granted_perks, kept_perks = _preference_perks(player)
    extra = _granted_from(granted_perks)
    kept = {p for p in kept_perks if p in PERKS}
    # Image label proposals always require image-only rating (unless explicitly granted/kept)
    if PROPOSALS in info["perks"] and s.rating < LEVELS[proposal_level() - 1][1] and PROPOSALS not in (extra | kept):
        info["perks"] = info["perks"] - {PROPOSALS}
        info["proposals"] = False
    if extra or kept:
        info["perks"] = info["perks"] | extra | kept
        info["proposals"] = PROPOSALS in info["perks"]
    if extra:
        info["granted"] = sorted(extra)
    return info


# ---------------------------------------------------------------------------
# Rank steps: newcomers first name only the subfamily, then the tribe, the genus and the species open after a few
# beetles (answers given, right or wrong), usually within the first session. Players from level
# RANKS_ALL_FROM_LEVEL, or with unlocks granted by a superuser, have every rank.
# ---------------------------------------------------------------------------
RANK_ORDER = ("subfamily", "tribe", "genus", "species")
RANK_STEPS = {"tribe": 5, "genus": 15, "species": 30}
RANKS_ALL_FROM_LEVEL = 3


def rank_steps():
    """{rank: answers needed} for the ranks below subfamily (GAME_RANK_UNLOCK_ANSWERS)."""
    return dict(RANK_STEPS, **(game_setting("GAME_RANK_UNLOCK_ANSWERS", {}) or {}))


def rank_unlock(level, answered, granted_any=False):
    """
    {"rank": deepest rank the player may name, "next": {"rank", "at", "needed"} or None}. Similarity follows it too:
    its rungs go no deeper than this rank.
    """
    if level >= RANKS_ALL_FROM_LEVEL or granted_any:
        return {"rank": "species", "next": None}
    steps = rank_steps()
    deepest, nxt = "subfamily", None
    for rank in RANK_ORDER[1:]:
        if answered >= steps[rank]:
            deepest = rank
        else:
            nxt = {"rank": rank, "at": steps[rank], "needed": steps[rank] - answered}
            break
    return {"rank": deepest, "next": nxt}


def rank_for(player, info=None, answered=None):
    """rank_unlock() for this player. Uses image-only reliability so Fact Check never unlocks image ranks."""
    from .models import GameAnswer

    info = for_player(player) if info is None else info
    image_level = info["image_level"]
    if answered is None:
        answered = GameAnswer.objects.filter(player=player, skipped=False).count()
    return rank_unlock(image_level, answered, bool(info.get("granted")))


def table():
    """The level ladder for the unlocks page."""
    return [
        {"level": i + 1, "name": name, "points": points, "rating": reliability,
         "perks": [{"key": p, "title": PERKS[p][0], "text": PERKS[p][1]} for p in perks]}
        for i, (points, reliability, name, perks) in enumerate(LEVELS)
    ]


def players_at_or_above(level):
    """Ids of players whose current level is at least ``level`` (1-based)."""
    from .models import PlayerScore
    return {
        pid for pid, score, rating in PlayerScore.objects.values_list("player_id", "score", "rating")
        if level_index(score, rating) + 1 >= level
    }


def proposals_enabled():
    return game_setting("GAME_PROPOSALS_NEED_LEVEL", True)


def suggestion_voters():
    """
    Whose game labels reach the curators as suggestions: players at the suggestions level, and anyone who is an
    Naming expert somewhere. None (everyone) when GAME_PROPOSALS_NEED_LEVEL is off.
    """
    if not proposals_enabled():
        return None
    from .models import PlayerSkill
    experts = set(PlayerSkill.objects.filter(proven=True).values_list("player_id", flat=True))
    from .models import GamePreference
    granted_ids = {
        pid for pid, perks in GamePreference.objects.exclude(granted_perks=[]).values_list("player_id", "granted_perks")
        if "all" in (perks or []) or PROPOSALS in (perks or [])
    }
    return players_at_or_above(proposal_level()) | experts | granted_ids
