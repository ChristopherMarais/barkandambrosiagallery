"""Template tags for the shared multi-select Game Selection dropdown across all 4 game shells."""
from django import template

from .. import game_views

register = template.Library()


@register.simple_tag(takes_context=True)
def game_mode_picker_data(context, current_mode="mixed"):
    """Build the 8-mode dropdown payload for the signed-in user, honoring view-provided availability flags."""
    request = context.get("request")
    user = getattr(request, "user", None) if request is not None else context.get("user")
    if user is None or not getattr(user, "is_authenticated", False):
        return None

    mode = current_mode or "mixed"
    if mode == "morph":
        sub = (context.get("submode") or "").strip().lower()
        if sub == "locate":
            mode = "morph_locate"
        elif sub == "match":
            mode = "morph_pair"

    orient_on = context.get("orient_on")
    if orient_on is None:
        if "orient_url" in context:
            orient_on = bool(context.get("orient_url"))
        elif mode == "orient" and "available" in context:
            orient_on = bool(context.get("available"))

    morph_on = context.get("morph_on")
    if morph_on is None and mode in ("morph", "morph_locate", "morph_pair") and "available" in context:
        morph_on = bool(context.get("available"))

    source_on = context.get("source_on")
    if source_on is None and mode == "source" and "available" in context:
        source_on = bool(context.get("available"))

    return game_views.mode_picker_context(
        user,
        current_mode=mode,
        orient_on=orient_on,
        morph_on=morph_on,
        source_on=source_on,
    )
