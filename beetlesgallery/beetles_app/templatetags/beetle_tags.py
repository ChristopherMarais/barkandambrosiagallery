import re

from django import template
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe

register = template.Library()

# A URL (http/https), a bare "www." address, or a DOI written as "doi.org/..." / "dx.doi.org/..." (#618 detail-doi:
# notes often paste a protocols.io DOI without a scheme, e.g. "dx.doi.org/10.17504/protocols.io.xyz").
_LINKABLE_RE = re.compile(r"https?://[^\s<]+|www\.[^\s<]+|(?:dx\.)?doi\.org/[^\s<]+", re.IGNORECASE)


@register.filter
def linkify(text):
    """Plain text with any URL, "www." address or DOI turned into a clickable link; everything else is escaped, so
    this is safe to use directly on free-text notes (issue #618, detail-doi)."""
    if not text:
        return text
    text = str(text)
    pieces = []
    last = 0
    for m in _LINKABLE_RE.finditer(text):
        raw = m.group(0)
        href = raw if raw.lower().startswith("http") else f"https://{raw}"
        pieces.append(escape(text[last:m.start()]))
        pieces.append(f'<a href="{escape(href)}" class="underline" rel="noopener" target="_blank">{escape(raw)}</a>')
        last = m.end()
    pieces.append(escape(text[last:]))
    return mark_safe("".join(pieces))

# The longest side of a stored thumbnail (image_pipeline writes them at this size or smaller)
THUMB_SIDE = 96

@register.simple_tag
def thumb_size(asset):
    """width and height attributes for an <img> that shows asset.thumb_small.

    They tell the browser the picture's shape before it loads, so the page does not jump (layout shift). The sizes
    are the thumbnail's own (longest side THUMB_SIDE), so CSS can still size the image however it likes.
    """
    if not asset or not asset.image_width or not asset.image_height:
        return ""
    w, h = asset.image_width, asset.image_height
    scale = min(1, THUMB_SIDE / max(w, h))
    return format_html('width="{}" height="{}"', max(1, round(w * scale)), max(1, round(h * scale)))

@register.simple_tag(takes_context=True)
def remove_filter(context, field, value=None):
    """
    Returns a URL query string with the specified field removed.
    Also resets pagination to page 1 to avoid 'empty page' errors.
    """
    query = context['request'].GET.copy()
    
    # If a specific value is provided, remove only that value from the list
    if value and field in query:
        values = query.getlist(field)
        if value in values:
            values.remove(value)
            # If values remain, update the list; otherwise delete the key
            if values:
                query.setlist(field, values)
            else:
                del query[field]
    # If no value provided, remove the entire key (fallback)
    elif field in query:
        del query[field]

    # Reset pagination and strip internal partial-fragment flag
    query.pop('page', None)
    query.pop('partial', None)

    return query.urlencode()

def _split_number(value, decimals):
    """(sign, groups of three digits, fraction text) for a number, or None for anything else."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
        decimals = max(int(decimals or 0), 0)
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite():
        return None
    text = f"{abs(number.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)):f}"
    whole, _, fraction = text.partition(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    sign = "-" if number < 0 and any(c not in "0." for c in text) else ""
    return sign, groups, f".{fraction}" if fraction else ""


@register.filter
def digit_groups(value, decimals=0):
    """
    Render a number with its digits in groups of three, each group a span with
    extra space before it (e.g. 70000 -> "70 000"), so large counts are easy to read.
    Rounded to ``decimals`` places (none by default): {{ score|digit_groups:1 }}.
    Non-numbers are returned unchanged. static/js/digit_groups.js does the same in the browser.
    """
    from django.utils.safestring import mark_safe

    parts = _split_number(value, decimals)
    if parts is None:
        return value
    sign, groups, fraction = parts
    gap = ' style="margin-left:0.4em"'
    spans = "".join(
        f'<span class="digit-group"{gap if i else ""}>{group}</span>'
        for i, group in enumerate(groups)
    )
    # Only digits and fixed markup go into the string, so it is safe to mark as such.
    return mark_safe(sign + spans + fraction)


@register.filter
def digit_groups_text(value, decimals=0):
    """digit_groups as plain text (a narrow space between groups), for places markup cannot go, like a title."""
    parts = _split_number(value, decimals)
    if parts is None:
        return value
    sign, groups, fraction = parts
    return sign + "\u202f".join(groups) + fraction


@register.filter
def digit_groups_pts(value):
    """Like digit_groups, keeping 1 decimal place only when the value is fractional (e.g. 4.5 vs 9)."""
    if value is None or isinstance(value, bool):
        return value
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value
    decimals = 0 if abs(num - round(num)) < 1e-6 else 1
    return digit_groups(value, decimals)


def format_signed_points(value):
    """Canonical signed points across all game modes:
    1 decimal place (ROUND_HALF_UP), integer when whole, thin-space digit grouping,
    '+' for gains, real Unicode minus '−' (U+2212) for losses, and '0' for zero.
    """
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

    if value is None or isinstance(value, bool):
        return ""
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return ""
    if not number.is_finite():
        return ""
    rounded = number.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if rounded == 0:
        return "0"
    is_whole = rounded == rounded.to_integral_value()
    text = digit_groups_text(abs(rounded), 0 if is_whole else 1)
    return f"+{text}" if rounded > 0 else f"\u2212{text}"


def format_points_pts(value):
    """Canonical signed points with the 'pts' unit (e.g. '+5 pts', '−2.5 pts', '0 pts')."""
    signed = format_signed_points(value)
    return f"{signed} pts" if signed else ""


@register.filter
def signed_points(value):
    """Template filter wrapper for format_signed_points."""
    return format_signed_points(value)


@register.simple_tag(takes_context=True)
def page_url(context, param, number, anchor=""):
    """This page's address with one page number changed (the rest of the query kept): {% page_url "labels_page" 2 "labels" %}."""
    query = context["request"].GET.copy()
    query.pop("partial", None)
    query[param] = number
    return "?" + query.urlencode() + (f"#{anchor}" if anchor else "")


@register.filter
def level_icon(level):
    """The game's icon for a level: {{ level|level_icon }} -> "fi-rr-worm"."""
    from beetlesgallery.beetles_app.game_levels import level_icon as icon

    return icon(level)


@register.simple_tag(takes_context=True)
def sort_link(context, param, key, label, anchor=""):
    """
    A table header that sorts by its column: click once for ascending, again for descending. Keeps the rest of the
    query, goes back to the first page of that table (``<table>_sort`` -> ``<table>_page``).
    """
    from django.utils.html import format_html

    query = context["request"].GET.copy()
    current = query.get(param) or context.get(param, "")
    active = current.lstrip("-") == key
    descending = current.startswith("-")
    query[param] = f"-{key}" if active and not descending else key
    query.pop(param.replace("_sort", "_page"), None)
    arrow = (" \u2193" if descending else " \u2191") if active else ""
    return format_html('<a href="?{}{}" class="hover:text-gray-900 {}" data-sort="{}">{}{}</a>', query.urlencode(),
                       f"#{anchor}" if anchor else "", "text-gray-900" if active else "", key, label, arrow)


@register.simple_tag
def taxon_url(subfamily="", tribe="", genus=""):
    """
    A link into the taxonomy browser that opens the tree only as deep as the taxon named (issue #419): pass the
    subfamily for a subfamily link, subfamily and tribe for a tribe, and all three for a genus. A species links by
    its id instead (?species=...).
    """
    from urllib.parse import urlencode

    from django.urls import reverse

    params = [(k, (v or "").strip()) for k, v in (("subfamily", subfamily), ("tribe", tribe), ("genus", genus))]
    return reverse("taxonomy_browser") + "?" + urlencode([(k, v) for k, v in params if v])


@register.filter
def percent(value):
    """A fraction (0-1) as a CSS percentage number, e.g. 0.25 -> "25.000" (for box positions)."""
    try:
        return "%.3f" % (float(value) * 100)
    except (TypeError, ValueError):
        return "0"


@register.filter
def game_label(key):
    """A game's name as players see it ("pair" -> "Similarity"), from game_levels.GAME_NAMES."""
    from beetlesgallery.beetles_app.game_levels import GAME_NAMES
    return GAME_NAMES.get(key, key)


@register.filter
def aspect_label(value):
    """Format a stored ROI aspect via canonical_orientation/orientation_label, leaving legacy text unchanged."""
    if value is None:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    from beetlesgallery.beetles_app import orient_game_rules

    canon = orient_game_rules.canonical_orientation(raw)
    if canon:
        return orient_game_rules.orientation_label(canon)
    if raw.lower() == orient_game_rules.UNCLEAR:
        return orient_game_rules.orientation_label(orient_game_rules.UNCLEAR)
    return raw


@register.filter
def scale(value):
    """A 0-1 value's step on the site's scale ("none", "fair" ... "excellent"), for .scale-<step> / .scale-fill-<step>."""
    from beetlesgallery.beetles_app.game_scale import value_step
    try:
        return value_step(None if value is None else float(value))
    except (TypeError, ValueError):
        return "none"


@register.filter
def level_scale(level):
    """The classes of a level's badge, its own colour (#606): {{ 10|level_scale }} -> "level-10 scale-glow"."""
    from beetlesgallery.beetles_app.game_scale import level_classes
    return level_classes(level)


@register.filter
def streak_scale(days):
    """A day streak's step on the scale: {{ 10|streak_scale }} -> "decent"."""
    from beetlesgallery.beetles_app.game_scale import streak_step
    return streak_step(days)


@register.filter
def dash(value):
    """
    The site's one "no value" mark (site-dash, #618): an em dash for a cell that must show something, rather than
    an en dash, a hyphen or "No ID". Prefer leaving the field out entirely where that is possible instead of
    reaching for this filter. {{ obj.note|dash }} -> "—" when note is empty, else the note unchanged.
    """
    if value is None or value == "" or value == "None":
        return "—"
    return value


# The menus, the phone's title bar and the tab strip all come from one list, beetles_app/site_sections.py (site
# sections, 14 Dec 2026): a page belongs to a section by the longest matching address prefix, so every sub-page of a
# section marks it current without template changes.
ACTIVE, INACTIVE = "bg-gray-200 font-semibold", "hover:bg-gray-200"


def _path(context):
    return getattr(context.get("request"), "path", "") or ""


def _user(context):
    return context.get("user") or getattr(context.get("request"), "user", None)


@register.simple_tag(takes_context=True)
def nav_active(context, key):
    """The classes for a menu entry, by section key ("images", "account", ...): current on every page of its section."""
    from ..site_sections import find
    section, _ = find(_path(context))
    return ACTIVE if section is not None and section.key == key else INACTIVE


@register.simple_tag(takes_context=True)
def nav_home_active(context):
    """The home link's classes: current on the home page itself and on the pages below it (HOME_PREFIXES)."""
    from ..site_sections import is_home
    return ACTIVE if is_home(_path(context)) else INACTIVE


@register.simple_tag(takes_context=True)
def site_menu(context):
    """The sections in the side menus and on the home page, in order: {"key", "label", "icon", "url", "classes", "blurb", "active", "tabs"}."""
    from django.urls import reverse
    from ..site_sections import SECTIONS, find, label, may_open, section_menu_tabs, visible_tabs
    path = _path(context)
    current, _ = find(path)
    user = _user(context)
    signed_in = bool(getattr(user, "is_authenticated", False))
    game_name = context.get("game_name")
    items = []
    for section in SECTIONS:
        if not section.in_menu or not may_open(user, section):
            continue
        tabs = visible_tabs(section, user)
        if signed_in and not tabs:
            continue
        landing_tab = tabs[0] if tabs else section.tabs[0]
        items.append({
            "key": section.key,
            "label": label(section, game_name),
            "icon": section.icon,
            "url": reverse(landing_tab.url_name),
            "blurb": section.blurb,
            "classes": ACTIVE if current is section else INACTIVE,
            "active": current is section,
            "tabs": section_menu_tabs(section, user, path, context, tabs=tabs),
        })
    return items


@register.simple_tag(takes_context=True)
def account_menu_tabs(context):
    """The permitted Account sub-tabs for the sidebar hover flyout and mobile drawer (empty if fewer than two)."""
    from ..site_sections import BY_KEY, section_menu_tabs
    return section_menu_tabs(BY_KEY["account"], _user(context), _path(context), context)


@register.simple_tag(takes_context=True)
def section_tabs(context):
    """The tab strip for this page (site_sections.section_tabs): [] when there is nothing to switch between."""
    from ..site_sections import section_tabs as tabs
    return tabs(_path(context), _user(context), context)


@register.simple_tag(takes_context=True)
def nav_section_title(context):
    """The current section's short name for the mobile top bar, next to the menu button (nav-mobile-title, #618)."""
    from ..site_sections import UNLISTED_TITLES, find, label
    path = _path(context)
    site = "Bark and Ambrosia Gallery"
    if path == "/":
        return site
    section, _ = find(path)
    if section is None:
        return next((title for prefix, title in UNLISTED_TITLES if path.startswith(prefix)), site)
    if section.key == "account" and not getattr(_user(context), "is_authenticated", False):
        return "Sign in"   # the menu's entry for this section when signed out
    return label(section, context.get("game_name"))


@register.filter
def player_name(username):
    """A username as other players see it: an email address's "@domain" is removed (player_names.shown_name)."""
    from ..player_names import shown_name
    return shown_name(username)


@register.simple_tag(takes_context=True)
def active_session_info(context):
    """Return the signed-in user's UserActiveSession row for the Profile active-device card."""
    from ..auth_sessions import get_user_active_session
    return get_user_active_session(_user(context))


@register.simple_tag
def roi_report_reasons():
    """Canonical (key, label, hint) tuples for the shared ROI / image flag modal."""
    from ..roi_reports import ROI_REPORT_REASONS_WITH_NAME
    return ROI_REPORT_REASONS_WITH_NAME
