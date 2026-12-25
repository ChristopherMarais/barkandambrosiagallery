"""Scientific names on the pages of the lab's samples."""
import re

from django import template
from django.utils.html import format_html

from ..names import EPITHET, NO_EPITHET, full_name

register = template.Library()
register.filter("full_name", full_name)

HIGHER = re.compile(r"[A-Z][a-z]+(?:idae|inae|ini|ina)")   # a family, subfamily, tribe or subtribe: not in italics
ITALIC_RANKS = ("genus", "species", "morphospecies", "subspecies")


@register.filter
def scientific(name, rank=""):
    """
    A name with the genus, species and subspecies in italics and the rest upright, also when its author is in the same text:
    "<i>Xyleborus affinis</i> Eichhoff, 1868". One word can be a genus or anything above it, so that takes the rank.
    """
    words = str(name or "").split()
    italic = 0
    if words and not HIGHER.fullmatch(words[0]):
        while italic < min(3, len(words)) and (not italic or EPITHET.fullmatch(words[italic]) and words[italic] not in NO_EPITHET):
            italic += 1
    if italic == 1 and not any(word.rstrip(".") in NO_EPITHET for word in words[1:2]) and rank not in ITALIC_RANKS:
        italic = 0
    if not italic:
        return " ".join(words)
    return format_html("<i>{}</i> {}" if words[italic:] else "<i>{}</i>{}", " ".join(words[:italic]), " ".join(words[italic:]))


@register.filter
def entry(taxon):
    """An entry of our species list, with its author. The row for a group has its own name there again."""
    name, author = scientific(taxon.scientific_name, "species"), taxon.scientific_name_authority
    if not author or author == taxon.scientific_name:
        return name
    return format_html('{} <span class="font-normal text-gray-500">{}</span>', name, author)


@register.filter
def short_name(said):
    """The same as species(), without the author: for one line with several of them."""
    return scientific(said.taxon.scientific_name, "species") if said and said.taxon else species(said)


@register.filter
def species(said):
    """What an identification says that a sample is: the entry of our list, or the name as it was given. "" for nothing."""
    if said is None:
        return ""
    return entry(said.taxon) if said.taxon else scientific(said.scientificName or said.verbatimIdentification)
