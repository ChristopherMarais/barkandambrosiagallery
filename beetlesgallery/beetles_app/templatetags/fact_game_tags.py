"""Check the Source on the game's own pages: its tile on the game home and its part of "How the game works". Both show
only when the game has questions (fact_game.available), so nothing changes there until facts are loaded and a group is
opened."""
from django import template

from beetlesgallery.beetles_app import fact_game, fact_game_scores
from beetlesgallery.beetles_app.fact_game_models import FactGameReader

register = template.Library()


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
def source_game_points():
    """What a right answer earns when we are certain of the fact."""
    return round(fact_game_scores.full_points())


@register.filter
def signed_points(value):
    """80.0 -> "+80", -46.67 -> "−47", 0 -> "0": points as a player reads them."""
    try:
        whole = round(float(value))
    except (TypeError, ValueError):
        return ""
    return f"+{whole}" if whole > 0 else f"−{-whole}" if whole < 0 else "0"
