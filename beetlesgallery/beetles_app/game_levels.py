"""
Levels and the perks they unlock in the Beetle ID game.

A level needs three things from level 3 upward: **points** (they grow the more you play, see game_scoring.py),
**accuracy** (share of checked answers correct), and a **minimum number of checked answers** so a few lucky
answers never skip straight up the ladder. Accuracy can go down as well as up, so higher levels are kept only
while your answers stay accurate.

    level  name                         points  accuracy  checks  unlocks
    1      Egg                               0       -         -  Aspect, Similarity, Morphology Map
    2      Larva                            50       -         -  Odd One Out, Fact Check, and choosing your game
    3      Pupa                            150      50%      10+  Find Them All, Morphology Picker; focus on one subfamily; more photos of each beetle
    4      Teneral                         400      60%      20+  Naming; focus on one tribe; lighting
    5      Tunnel master                   800      70%      30+  focus on one genus
    6      Gallery engineer               1500      75%      40+  your labels go to curators as suggestions
    7      Fungus farmer                  3000      80%      60+
    8      Brood guardian                 6000      85%      80+
    9      Colony founder                10000      90%     100+
    10     King of Bark and Ambrosia     25000      95%     150+

Separately from levels, a player who proves themselves on one part of the tree is a *Naming expert* there
(game_trust.py: GAME_TRUST_IMAGES_PER_SPECIES validated images named in each of at least GAME_TRUST_CHILDREN_SHARE of
its members, at least GAME_TRUST_MIN_JUDGED answers in all, and at least GAME_TRUST_MIN_ACCURACY of them right, 90%
by default). When at least GAME_AUTO_APPLY_MIN_EXPERTS (two) of them, each proven directly in the label's genus and
among the top players overall (ranked internally by Wilson lower bound), agree on a beetle that has no name yet,
their name is written straight into the database (game_trust.auto_apply_expert_labels), still marked unvalidated so
a curator can confirm it. Nobody else's labels skip review: a *Distinction expert*, who tells a taxon's beetles apart
just as accurately, unlocks nothing.
"""
from .game import game_setting
from .game_difficulty import dynamic_check_ratio  # noqa: F401
from .morph_game_rules import CHECK_PHOTO as _MORPH_LOCATE_FMT
from .morph_game_rules import MATCH_BEETLE as _MORPH_PAIR_FMT
from .morph_game_rules import MODE_LABELS as _MORPH_MODE_LABELS

MORPH_LOCATE_NAME = _MORPH_MODE_LABELS[_MORPH_LOCATE_FMT]
MORPH_PAIR_NAME = _MORPH_MODE_LABELS[_MORPH_PAIR_FMT]

PROPOSALS = "proposals"
CHOOSE_GAME = "choose_game"
ODD_ONE_OUT = "odd_one_out"
SELECT_ALL = "select_all"
IDENTIFY = "identification"
SPECIMEN_PHOTOS = "specimen_photos"
LIGHT = "light"
MORPHOLOGY = "morphology"
MORPH_PAIR = MORPHOLOGY
MORPH_LOCATE = None
FACT_CHECK = "fact_check"
PERKS = {
    ODD_ONE_OUT: ("Odd One Out", "A new game: find the beetle that doesn't belong with the rest."),
    FACT_CHECK: ("Fact Check", "Read scientific publications and verify literature facts."),
    CHOOSE_GAME: ("Choose your game", "Play one game, or All modes: every game you have, mixed."),
    SELECT_ALL: ("Find Them All", "A new game: select every beetle of one group in a grid."),
    MORPHOLOGY: (MORPH_PAIR_NAME, "Compare beetle photos side by side to match morphological traits."),
    IDENTIFY: ("Naming", "Name beetles: subfamily, tribe, genus and species."),
    "focus_subfamily": ("Focus on a subfamily", "Choose one subfamily and the game shows you only its beetles."),
    "focus_tribe": ("Focus on a tribe", "Narrow your focus to a single tribe."),
    "focus_genus": ("Focus on a genus", "Narrow your focus to a single genus."),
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

# (points, accuracy, name, perks). Games open easiest first: Aspect, Similarity, and Morphology Map at
# Level 1; Odd One Out and Fact Check at Level 2; Find Them All and Morphology Picker at Level 3; Naming at Level 4.
LEVELS = [
    (0, 0.0, "Egg", []),
    (50, 0.0, "Larva", [ODD_ONE_OUT, FACT_CHECK, CHOOSE_GAME]),
    (150, 0.5, "Pupa", [SELECT_ALL, MORPH_PAIR, "focus_subfamily", SPECIMEN_PHOTOS]),
    (400, 0.6, "Teneral", [IDENTIFY, "focus_tribe", LIGHT]),
    # After the teneral adult, a bark beetle's life: it bores in, carves its galleries, farms its fungus, guards its
    # brood and founds a colony. (Not "Taxonomist": that word is kept for real taxonomists' identifications.)
    (800, 0.7, "Tunnel master", ["focus_genus"]),
    (1500, 0.75, "Gallery engineer", [PROPOSALS]),
    (3000, 0.8, "Fungus farmer", []),
    (6000, 0.85, "Brood guardian", []),
    (10000, 0.9, "Colony founder", []),
    (25000, 0.95, "King of Bark and Ambrosia", []),
]
# Minimum checked answers required at each level (parallel to LEVELS) so a few lucky answers never skip the ladder.
LEVEL_MIN_CHECKS = (0, 0, 10, 20, 30, 40, 60, 80, 100, 150)
FOCUS_PERK = {"subfamily": "focus_subfamily", "tribe": "focus_tribe", "genus": "focus_genus"}
# One icon per level (Flaticon uicons, regular rounded), from egg to crown
LEVEL_ICONS = ["fi-rr-egg", "fi-rr-worm", "fi-rr-hourglass", "fi-rr-bug", "fi-rr-pickaxe", "fi-rr-route",
               "fi-rr-mushroom", "fi-rr-shield", "fi-rr-house-tree", "fi-rr-crown"]
# Developmental transition phrases keyed by target 1-based level (2 through 10) for the Play home level card
LEVEL_TRANSITIONS = {
    2: "to hatch",
    3: "to pupate",
    4: "to eclose",
    5: "to bore in",
    6: "to carve a gallery",
    7: "to farm fungus",
    8: "to guard the brood",
    9: "to found a colony",
    10: "until crowned the king",
}


def level_icon(level):
    """The icon class for a level (1-based)."""
    try:
        return LEVEL_ICONS[max(1, min(int(level), len(LEVEL_ICONS))) - 1]
    except (TypeError, ValueError):
        return LEVEL_ICONS[0]


def level_transition(target_level):
    """Developmental transition phrase for reaching 1-based ``target_level`` (e.g. 'to hatch', 'to pupate')."""
    try:
        lvl = int(target_level)
    except (TypeError, ValueError):
        return ""
    if lvl in LEVEL_TRANSITIONS:
        return LEVEL_TRANSITIONS[lvl]
    if 1 <= lvl <= len(LEVELS):
        return f"to {LEVELS[lvl - 1][2]}"
    return ""


def min_checks_for_level(level):
    """Minimum checked answers required for a 1-based level."""
    try:
        return LEVEL_MIN_CHECKS[max(1, min(int(level), len(LEVEL_MIN_CHECKS))) - 1]
    except (TypeError, ValueError):
        return LEVEL_MIN_CHECKS[0]


def level_index(score, accuracy, checks=None):
    """0-based index of the highest level whose points, accuracy, and minimum checks are all reached."""
    acc = float(accuracy) if accuracy is not None else 0.0
    reached = 0
    for i, ((points, min_accuracy, _, _), min_checks) in enumerate(zip(LEVELS, LEVEL_MIN_CHECKS)):
        checks_ok = True if checks is None else (checks >= min_checks)
        acc_ok = (min_accuracy <= 0) or (accuracy is not None and (acc + 1e-9) >= min_accuracy)
        if score >= points and acc_ok and checks_ok:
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


# The classic image games, in the order they open, and the unlock each needs (Similarity needs none)
GAMES = ("pair", "odd", "select", "classify")
GAME_PERK = {"odd": ODD_ONE_OUT, "select": SELECT_ALL, "classify": IDENTIFY}
GAME_NAMES = {"pair": "Similarity", "odd": "Odd One Out", "select": "Find Them All", "classify": "Naming"}

# All 8 distinct playable game modes, ordered easiest -> hardest: (key, name, level, perk_or_none, icon)
ALL_GAME_MODES = (
    ("orient", "Aspect", 1, None, "fi-rr-camera-viewfinder"),
    ("pair", "Similarity", 1, None, "fi-rr-copy-alt"),
    ("morph_locate", MORPH_LOCATE_NAME, 1, None, "fi-rr-marker"),
    ("odd", "Odd One Out", 2, ODD_ONE_OUT, "fi-rr-apps"),
    ("source", "Fact Check", 2, FACT_CHECK, "fi-rr-book-alt"),
    ("select", "Find Them All", 3, SELECT_ALL, "fi-rr-list-check"),
    ("morph_pair", MORPH_PAIR_NAME, 3, MORPH_PAIR, "fi-rr-images"),
    ("classify", "Naming", 4, IDENTIFY, "fi-rr-search-alt"),
)
ALL_GAME_MODE_KEYS = tuple(m[0] for m in ALL_GAME_MODES)
ALL_GAME_MODE_MAP = {m[0]: m for m in ALL_GAME_MODES}


def mode_unlocked(key, perks):
    """Whether one of ALL_GAME_MODES is unlocked for a player with ``perks``."""
    spec = ALL_GAME_MODE_MAP.get(key)
    if spec is None:
        return False
    perk = spec[3]
    return perk is None or perk in perks


def _extra_availability(available_extra=None):
    """Resolve (orient_ok, morph_locate_ok, morph_pair_ok, fact_ok) from override or live availability."""
    from . import fact_game, morph_game, orient_game

    if available_extra is not None:
        avail = set(available_extra)
        return (
            "orient" in avail,
            bool({"morph", "morph_locate"} & avail),
            bool({"morph", "morph_pair"} & avail),
            bool({"fact", "source"} & avail),
        )
    morph_ok = morph_game.available()
    return (
        orient_game.available(),
        morph_ok,
        morph_ok,
        fact_game.available(),
    )


def unlocked_game_modes(player, info=None, available_extra=None):
    """Ordered list of unlocked and currently available mode keys from ALL_GAME_MODE_KEYS."""
    info = for_player(player) if info is None else info
    perks = info["perks"]
    orient_ok, morph_locate_ok, morph_pair_ok, fact_ok = _extra_availability(available_extra)
    out = []
    for key, _name, _lvl, perk, _icon in ALL_GAME_MODES:
        if perk is not None and perk not in perks:
            continue
        if key == "orient" and not orient_ok:
            continue
        if key == "morph_locate" and not morph_locate_ok:
            continue
        if key == "morph_pair" and not morph_pair_ok:
            continue
        if key == "source" and not fact_ok:
            continue
        out.append(key)
    return out


def selected_modes_for(player, info=None, available_extra=None):
    """
    Effective ordered list of mode keys included in this player's shuffle.
    Empty ``GamePreference.selected_modes`` defaults to all unlocked available modes
    (while honoring a legacy single classic ``play_mode`` selection).
    """
    from .models import GamePreference

    info = for_player(player) if info is None else info
    unlocked = unlocked_game_modes(player, info=info, available_extra=available_extra)
    unlocked_set = set(unlocked)
    pref = (
        GamePreference.objects.filter(player=player)
        .only("play_mode", "selected_modes")
        .first()
    )
    if pref is None:
        return unlocked
    raw_selected = pref.selected_modes if isinstance(pref.selected_modes, list) else []
    if raw_selected:
        chosen = [k for k in ALL_GAME_MODE_KEYS if k in raw_selected and k in unlocked_set]
        if chosen:
            return chosen
    if CHOOSE_GAME in info["perks"] and pref.play_mode in GAMES and pref.play_mode in unlocked_set:
        return [pref.play_mode]
    return unlocked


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


def morph_locate_level():
    """1-based level that opens Morphology Map (available from Level 1)."""
    return 1


def morph_pair_level():
    """1-based level that unlocks Morphology Picker."""
    return perk_level(MORPH_PAIR)


def morph_level():
    """1-based level that unlocks Morphology Picker (backward-compatible alias)."""
    return perk_level(MORPHOLOGY)


def fact_check_level():
    """1-based level that unlocks Fact Check."""
    return perk_level(FACT_CHECK)


FACT_MIN_SESSION_ANSWERS = 0
FACT_SKIP_COOLDOWN_STREAK = 3

# Easy visual modes ease down gracefully as players advance toward Naming and Morphology Picker experts
_ORIENT_WEIGHTS = {1: 0.35, 2: 0.20, 3: 0.10}
_MORPH_LOCATE_WEIGHTS = {1: 0.20, 2: 0.15, 3: 0.12, 4: 0.10, 5: 0.08, 6: 0.07}


def _fact_skip_multiplier(skipped_fact, fact_skips):
    """
    Weight multiplier for Fact Check after consecutive skips in the current sitting:
    skipping 1 or 2 paywalled papers eases Fact Check temporarily rather than zeroing it out;
    3+ consecutive Fact Check skips cool it down for the sitting.
    """
    if fact_skips is not None:
        skips = max(0, int(fact_skips))
    elif isinstance(skipped_fact, bool):
        skips = 1 if skipped_fact else 0
    else:
        skips = max(0, int(skipped_fact or 0))
    if skips <= 0:
        return 1.0
    if skips == 1:
        return 0.5
    if skips < FACT_SKIP_COOLDOWN_STREAK:
        return 0.35
    return 0.0


def all_mode_shares(
    player,
    info=None,
    available_extra=None,
    session_answered=0,
    skipped_fact=False,
    selected_modes=None,
    fact_skips=None,
):
    """
    Dynamic normalized {mode: share} weights across all unlocked games in the player's shuffle:
    - Default (all unlocked modes):
      - orient: beginner-only (L1 ~0.35, L2 ~0.20, L3 ~0.10; 0.0 at L4+ or once proven in Orientation or Naming)
      - morph_locate: open at L1 (~0.20 at L1, tapering to ~0.15 at L2, ~0.10 at L4, ~0.06 at L7+)
      - fact: unlocked at L2 with zero cold-start gate (~0.16 at L2 scaling gently to ~0.22 at L10);
        a single skip halves weight temporarily and only 3+ consecutive skips cool it down
      - morph_pair: unlocked at L3 (~0.14 at L3 growing to ~0.20 at L7+; eases down 30% if check accuracy < 55%)
      - pair / odd / select / classify: level-driven classic shares filling the remaining budget
    - Custom ``selected_modes`` subset: strictly restricted to checked unlocked modes.
    ``available_extra`` overrides live availability checks.
    """
    from . import orient_game
    from .models import GamePreference
    from .morph_game_models import MorphGamePlayer

    info = for_player(player) if info is None else info
    level = info["level"]
    perks = info["perks"]
    orient_ok, morph_locate_ok, morph_pair_ok, fact_ok = _extra_availability(available_extra)

    explicit = None
    if selected_modes is not None:
        cleaned = {k for k in selected_modes if k in ALL_GAME_MODE_MAP}
        if cleaned:
            explicit = cleaned
    else:
        pref_row = GamePreference.objects.filter(player=player).values_list("selected_modes", "play_mode").first()
        if pref_row:
            raw_sel, raw_pm = pref_row
            if isinstance(raw_sel, list) and raw_sel:
                cleaned = {k for k in raw_sel if k in ALL_GAME_MODE_MAP}
                if cleaned:
                    explicit = cleaned
            elif CHOOSE_GAME in perks and raw_pm in GAMES:
                explicit = {raw_pm}

    def _morph_pair_weight():
        t = max(0.0, min(1.0, (level - morph_pair_level()) / max(1, 7 - morph_pair_level())))
        w = 0.14 + 0.06 * t
        mp = MorphGamePlayer.objects.filter(pk=player.pk).values_list("checks_right", "checks").first()
        if mp and mp[1] >= 5 and (mp[0] / mp[1]) < 0.55:
            w *= 0.7
        return w

    fact_mult = _fact_skip_multiplier(skipped_fact, fact_skips)
    fact_t = max(0.0, min(1.0, (level - fact_check_level()) / max(1, len(LEVELS) - fact_check_level())))
    locate_w = _MORPH_LOCATE_WEIGHTS.get(level, 0.06)

    weights = {}
    if explicit is None:
        classic_shares = game_shares(level, games(perks))
        if orient_ok and orient_game.is_beginner_for_orientation(player, info=info):
            orient_w = _ORIENT_WEIGHTS.get(level, 0.0)
            if orient_w > 0:
                weights["orient"] = orient_w

        if morph_locate_ok:
            weights["morph_locate"] = locate_w

        if morph_pair_ok and MORPH_PAIR in perks:
            weights["morph_pair"] = _morph_pair_weight()

        if (
            fact_ok
            and FACT_CHECK in perks
            and int(session_answered or 0) >= FACT_MIN_SESSION_ANSWERS
            and fact_mult > 0
        ):
            weights["fact"] = (0.16 + 0.06 * fact_t) * fact_mult
    else:
        classic_keys = [g for g in games(perks) if g in explicit]
        classic_shares = game_shares(level, classic_keys) if classic_keys else {}

        if "orient" in explicit and orient_ok:
            if orient_game.is_beginner_for_orientation(player, info=info):
                orient_w = _ORIENT_WEIGHTS.get(level, 0.20)
            else:
                orient_w = 0.20
            weights["orient"] = orient_w

        if "morph_locate" in explicit and morph_locate_ok:
            weights["morph_locate"] = max(locate_w, 0.14)

        if "morph_pair" in explicit and morph_pair_ok and MORPH_PAIR in perks:
            weights["morph_pair"] = _morph_pair_weight()

        if "source" in explicit and fact_ok and FACT_CHECK in perks:
            only_fact = not classic_shares and not weights
            mult = 1.0 if only_fact else fact_mult
            if mult > 0:
                weights["fact"] = (0.18 + 0.06 * fact_t) * mult

    if classic_shares:
        classic_budget = max(0.15, 1.0 - sum(weights.values()))
        for g, share in classic_shares.items():
            weights[g] = classic_budget * share

    total = sum(weights.values())
    if total <= 0:
        return {}
    return {k: v / total for k, v in weights.items() if v > 0}


def describe(score, accuracy, checks=None):
    """Everything the game home, the feed and the unlocks page show about a player's level."""
    index = level_index(score, accuracy, checks=checks)
    points, _min_accuracy, name, _ = LEVELS[index]
    nxt = LEVELS[index + 1] if index + 1 < len(LEVELS) else None
    shown_score = round(score)
    acc_val = float(accuracy) if accuracy is not None else None
    checks_count = None if checks is None else max(0, int(checks))
    info = {
        "level": index + 1, "name": name, "score": score, "accuracy": acc_val, "checks": checks_count,
        "perks": unlocked_perks(index), "proposals": PROPOSALS in unlocked_perks(index),
        "next": None, "progress": 1.0,
    }
    if nxt:
        need_points, need_accuracy, next_name, next_perks = nxt
        need_checks = LEVEL_MIN_CHECKS[index + 1]
        span = max(1.0, need_points - points)
        checks_needed = 0 if checks_count is None else max(0, need_checks - checks_count)
        checks_short = checks_needed > 0
        accuracy_short = need_accuracy > 0 and (acc_val is None or (acc_val + 1e-9) < need_accuracy)
        info["next"] = {
            "level": index + 2, "name": next_name, "points": need_points,
            "points_needed": max(0, int(need_points) - shown_score),
            "accuracy_needed": need_accuracy, "accuracy_short": accuracy_short,
            "min_checks": need_checks, "checks_needed": checks_needed, "checks_short": checks_short,
            "perks": [PERKS[p][0] for p in next_perks],
            "transition": level_transition(index + 2),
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


def level_checks_for(player_ids):
    """{player_id: (checks_right, checks)} summed across Fact Check, Morphology, and Aspect."""
    from .fact_game_models import FactGameReader
    from .morph_game_models import MorphGamePlayer
    from .orient_game_models import OrientGamePlayer

    ids = list(player_ids)
    if not ids:
        return {}
    totals = {}
    for model in (FactGameReader, MorphGamePlayer, OrientGamePlayer):
        for pid, right, checks in model.objects.filter(pk__in=ids, checks__gt=0).values_list(
            "player_id", "checks_right", "checks"
        ):
            prev_r, prev_c = totals.get(pid, (0, 0))
            totals[pid] = (prev_r + int(right or 0), prev_c + int(checks or 0))
    return totals


def combine_accuracy(img_accuracy, img_judged, extra_right=0, extra_checks=0):
    """Return ``(accuracy_or_none, total_checks)`` combining image checks with extra game checks."""
    img_n = max(0, int(img_judged or 0))
    ext_n = max(0, int(extra_checks or 0))
    total_n = img_n + ext_n
    if total_n <= 0:
        return None, 0
    if ext_n == 0:
        return (float(img_accuracy) if img_accuracy is not None else 0.0), img_n
    img_ok = float(img_accuracy) * img_n if (img_accuracy is not None and img_n > 0) else 0.0
    return (img_ok + float(extra_right or 0)) / total_n, total_n


def for_player(player, pref=None, score=None, extra_checks=None):
    """
    describe() for this player, plus any unlocks a superuser granted them, and any they kept from before the levels
    changed (those count as unlocks, but unlike a grant they don't open every rank).
    Fact Check, Morphology, and Aspect checked answers contribute to a player's level accuracy and check count,
    while image-label proposals stay gated on image-only accuracy and image checks (or an explicit grant).
    """
    from django.contrib.auth import get_user_model

    from .game_scoring import score_for

    s = score_for(player) if score is None else score
    if extra_checks is None:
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
        extra_right = int(fr_right or 0) + int(mg_right or 0) + int(og_right or 0)
        extra_checks_n = int(fr_checks or 0) + int(mg_checks or 0) + int(og_checks or 0)
    else:
        extra_right, extra_checks_n = extra_checks
    img_checks = int(s.judged or 0)
    img_acc = s.accuracy if img_checks > 0 else None
    level_acc, total_checks = combine_accuracy(img_acc, img_checks, extra_right, extra_checks_n)
    info = describe(s.score, level_acc, checks=total_checks)
    info["image_level"] = level_index(s.score, img_acc, checks=img_checks) + 1
    if pref is not None:
        granted_perks, kept_perks = (pref.granted_perks or [], pref.kept_perks or [])
    else:
        granted_perks, kept_perks = _preference_perks(player)
    extra = _granted_from(granted_perks)
    kept = {p for p in kept_perks if p in PERKS}
    # Image label proposals always require image-only accuracy and checks (unless explicitly granted/kept)
    prop_idx = proposal_level() - 1
    prop_acc = LEVELS[prop_idx][1]
    prop_checks = LEVEL_MIN_CHECKS[prop_idx]
    image_meets_proposals = (
        img_checks >= prop_checks
        and img_acc is not None
        and (float(img_acc) + 1e-9) >= prop_acc
    )
    if PROPOSALS in info["perks"] and not image_meets_proposals and PROPOSALS not in (extra | kept):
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
    """rank_unlock() for this player. Uses image-only accuracy and checks so Fact Check never unlocks image ranks."""
    from .models import GameAnswer

    info = for_player(player) if info is None else info
    image_level = info["image_level"]
    granted_any = bool(info.get("granted"))
    if image_level >= RANKS_ALL_FROM_LEVEL or granted_any:
        return {"rank": "species", "next": None}
    if answered is None:
        answered = GameAnswer.objects.filter(player=player, skipped=False).count()
    return rank_unlock(image_level, answered, granted_any)


def table():
    """The level ladder for the unlocks page."""
    return [
        {"level": i + 1, "name": name, "points": points, "accuracy": accuracy, "min_checks": min_checks,
         "perks": [{"key": p, "title": PERKS[p][0], "text": PERKS[p][1]} for p in perks]}
        for i, ((points, accuracy, name, perks), min_checks) in enumerate(zip(LEVELS, LEVEL_MIN_CHECKS))
    ]


def players_at_or_above(level):
    """Ids of players whose current image level is at least ``level`` (1-based)."""
    from .models import PlayerScore
    return {
        pid
        for pid, score, accuracy, judged in PlayerScore.objects.values_list("player_id", "score", "accuracy", "judged")
        if level_index(score, accuracy, checks=judged) + 1 >= level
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
