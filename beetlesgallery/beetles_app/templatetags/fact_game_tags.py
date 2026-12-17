"""Fact Check on the game's own pages: its tile on the game home and its part of "How the game works". Both show
only when the game has questions (fact_game.available), so nothing changes there until facts are loaded and a group is
opened."""
from django import template

from beetlesgallery.beetles_app import fact_game, fact_game_scores, game_rewards, knowledge_people
from beetlesgallery.beetles_app.game_scoring import wrong_cost
from beetlesgallery.beetles_app.fact_game_models import FactGameReader
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

register = template.Library()


@register.simple_tag
def fact_flag_reasons():
    """{% fact_flag_reasons as flag_reasons %}: canonical (value, label, hint) tuples from knowledge_people.REASONS."""
    return knowledge_people.REASONS


@register.simple_tag
def source_game_available():
    """{% source_game_available as source_on %}"""
    return fact_game.available()


@register.inclusion_tag("beetles/includes/fact_game_tile.html", takes_context=True)
def source_game_tile(context):
    request = context.get("request")
    if request is None or not request.user.is_authenticated or not fact_game.available():
        return {"on": False}
    return {"on": True, "reader": FactGameReader.objects.filter(pk=request.user.pk).first()}


@register.simple_tag
def source_game_numbers():
    """{% source_game_numbers as n %}: the points and limits of the game, as the settings have them now."""
    work, (last, share, _) = fact_game_scores.work_points(), fact_game_scores.guard()
    return {
        "read": round(work),
        "cost": round(work * min(wrong_cost(), 1.0)),
        "bonus": round(fact_game_scores.settled_bonus()),
        "recall": round(fact_game_scores.recall_points_worth()),
        "recall_days": fact_game.recall_delay_days(),
        "beetles_per_source": game_rewards.SOURCE_BEETLE_WEIGHT,
        "last": last,
        "right": f"{share:.0%}",
    }


@register.filter
def signed_points(value):
    """1200.0 -> "+1\u202f200", -45.0 -> "−45", 3.5 -> "+3.5", 0 -> "0": points formatted with thin-space digit groups."""
    try:
        num = round(float(value), 2)
    except (TypeError, ValueError):
        return ""
    if abs(num) < 1e-9:
        return "0"
    whole_str, frac_str = f"{abs(num):.2f}".split(".")
    frac_str = frac_str.rstrip("0")
    formatted = digit_groups_text(int(whole_str)) + (f".{frac_str}" if frac_str else "")
    return f"+{formatted}" if num > 0 else f"−{formatted}"
