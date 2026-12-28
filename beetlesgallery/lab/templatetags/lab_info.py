"""The info button of a page in Samples. Tips go behind it, and not on the page (docs/design_theme.md)."""
from django import template
from django.template.loader import render_to_string

register = template.Library()


@register.simple_block_tag
def info(content, title):
    """Beside the title of a page: {% info "How Names works" %}<div><dt>Decided</dt><dd>What people decided.</dd></div>{% endinfo %}"""
    return render_to_string("lab/includes/info.html", {"title": title, "content": content})
