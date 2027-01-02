"""The info button of a page in Samples. Tips go behind it, and not on the page (docs/design_theme.md). And the line about their table for Excel."""
from django import template
from django.template.loader import render_to_string

from .. import making

register = template.Library()


@register.simple_block_tag
def info(content, title):
    """Beside the title of a page: {% info "How Names works" %}<div><dt>Decided</dt><dd>What people decided.</dd></div>{% endinfo %}"""
    return render_to_string("lab/includes/info.html", {"title": title, "content": content})


@register.inclusion_tag("lab/includes/table_follow.html")
def table_being_made(user, space=""):
    """How far the table is that the worker makes for this person, when there is one (making.py). `space` is a class for above it."""
    return {"table": making.line(user), "space": space}
