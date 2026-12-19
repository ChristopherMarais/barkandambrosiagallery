"""
What people type about a fact, tidied and linked to what the release calls it: "picea abies" becomes the plant the other
facts name, "Germany" the country on the map. Used for edits made one at a time and for whole files (knowledge_edits.py).
"""
import hashlib
import re
from collections import namedtuple

from django.core.cache import cache
from django.db.models import Count

from .knowledge_glance import split_name
from .knowledge_load import PLAIN, SECTIONS, decimal, number, span, subdivision_names
from .knowledge_models import KnowledgeFact, KnowledgeSource
from .knowledge_people import Refused

S = KnowledgeFact.Section
SEXES = ("", "female", "male")
MEASURES = ("body length", "body width")
LARGEST_MM = 100

# How a fact of each kind reads. The kinds that are not here (genetic resources, pest lists...) can be removed, not corrected.
SENTENCES = {
    "has_host": "{name} has the host plant {label}",
    "recorded_on_plant": "{name} was recorded on the plant {label}",
    "not_a_host": "{name} is reported not to use the plant {label}",
    "has_fungal_associate": "{name} is associated with the fungus {label}",
    "has_natural_enemy": "{name} has the natural enemy {label}",
    "has_associated_organism": "{name} is associated with the organism {label}",
    "not_associated_with": "{name} is reported not to be associated with {label}",
    "occurs_in": "{name} occurs in {label}",
    "has_measurement": "{name} measures {label}",
    "has_character_state": "{name} has {group} {aspect}: {label}",
    "has_character_value": "{name} {group}, {aspect}: {label}",
}
Addable = namedtuple("Addable", "predicate section title hows")
ADDABLE = [
    Addable("has_host", S.HOSTS, "Host plant", ("breeding host", "reared from")),
    Addable("not_a_host", S.HOSTS, "Plant that is not a host", ()),
    Addable("has_fungal_associate", S.FUNGI, "Fungus", (
        "ambrosia fungus (larval food)", "mycangial symbiont", "vectored plant pathogen", "gut associate", "isolated from the beetle")),
    Addable("has_natural_enemy", S.ORGANISMS, "Pathogen, parasite or predator", ("parasitoid", "predator", "parasite", "pathogen")),
    Addable("has_associated_organism", S.ORGANISMS, "Associated organism", (
        "phoretic (carried)", "gut associate", "endosymbiont", "isolated from the beetle")),
    Addable("occurs_in", S.PLACES, "Country or state", ("native", "introduced", "type locality")),
    Addable("has_measurement", S.SIZE, "Size", MEASURES),
    Addable("has_character_state", S.TRAITS, "Morphology", ("shape", "colour", "sculpture", "length")),
]
ADD = {one.predicate: one for one in ADDABLE}
# Closed KG relationship vocabularies for the "How" dropdown (S.HOSTS / S.FUNGI / S.ORGANISMS / S.PLACES).
# Predicates with no relationship subtype omit the "How" field on add/edit.
HOW_PREDICATES = {
    "has_host": ADD["has_host"].hows,
    "recorded_on_plant": ("recorded on the plant",),
    "has_fungal_associate": ADD["has_fungal_associate"].hows,
    "has_natural_enemy": ADD["has_natural_enemy"].hows,
    "has_associated_organism": ADD["has_associated_organism"].hows,
    "occurs_in": ADD["occurs_in"].hows,
}
NO_HOW_PREDICATES = frozenset({"not_a_host", "not_associated_with"})
DEFAULT_NO_HOW_ASPECTS = frozenset({"", "not a host", "not associated"})
# What the boxes of a form are called, by section: the parts of a fact people can write
BOXES = {
    S.HOSTS: {"label": "Plant", "aspect": "How"},
    S.FUNGI: {"label": "Fungus", "aspect": "How"},
    S.ORGANISMS: {"label": "Organism", "aspect": "How"},
    S.PLACES: {"label": "Country or state", "aspect": "How"},
    S.SIZE: {"label": "Size in mm", "aspect": "Measured", "sex": "Sex"},
    S.TRAITS: {"group": "Body part", "aspect": "Character", "label": "What it is like", "sex": "Sex"},
}
PLACEHOLDERS = {
    (S.HOSTS, "label"): "e.g. Picea abies",
    (S.FUNGI, "label"): "e.g. Raffaelea lauricola",
    (S.ORGANISMS, "label"): "e.g. Thanasimus formicarius",
    (S.PLACES, "label"): "e.g. Germany or Chiapas",
    (S.SIZE, "label"): "e.g. 4.5 or 4.5-5",
    (S.TRAITS, "group"): "e.g. elytral declivity",
    (S.TRAITS, "label"): "e.g. convex, finely punctate",
}
_GLOSSARY_BODY_PARTS = (
    ("body", "body"),
    ("head", "head"),
    ("frons", "head"),
    ("epistoma", "head"),
    ("eye", "head"),
    ("vertex", "head"),
    ("gena", "head"),
    ("mandible", "head"),
    ("rostrum", "head"),
    ("antenna", "antenna"),
    ("antennal scape", "antenna"),
    ("antennal funicle", "antenna"),
    ("antennal club", "antenna"),
    ("thorax", "thorax"),
    ("pronotum", "thorax"),
    ("pronotal anterior slope", "thorax"),
    ("pronotal disc", "thorax"),
    ("pronotal summit", "thorax"),
    ("prosternum", "thorax"),
    ("metasternum", "thorax"),
    ("mycangium", "thorax"),
    ("scutellum", "scutellum"),
    ("elytra", "elytra"),
    ("elytral disc", "elytra"),
    ("elytral declivity", "elytra"),
    ("elytral apex", "elytra"),
    ("elytral suture", "elytra"),
    ("striae", "elytra"),
    ("interstriae", "elytra"),
    ("abdomen", "abdomen"),
    ("sternite", "abdomen"),
    ("tergite", "abdomen"),
    ("pygidium", "abdomen"),
    ("legs", "legs"),
    ("coxa", "legs"),
    ("femur", "legs"),
    ("tibia", "legs"),
    ("protibia", "legs"),
    ("mesotibia", "legs"),
    ("metatibia", "legs"),
    ("tarsus", "legs"),
    ("wings", "wings"),
    ("genitalia", "genitalia"),
    ("aedeagus", "genitalia"),
    ("spermatheca", "genitalia"),
    ("proventriculus", "internal"),
)
WRITTEN = ("label", "group", "aspect", "sex")                       # people write these...
PARTS = ("label", "group", "region", "aspect", "sex", "target")    # ...and a fact has these
PARTNERS = (S.HOSTS, S.FUNGI, S.ORGANISMS)

SIZE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(?:(?:-|–|—|to)\s*(\d+(?:[.,]\d+)?))?\s*(?:mm)?$")
DOI = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/\S+)$", re.IGNORECASE)
YEAR = re.compile(r"\b(1[789]\d\d|20\d\d)\b")
ALSO_CALLED = {"usa": "US", "us": "US", "united states of america": "US", "uk": "GB", "great britain": "GB", "russia": "RU",
               "czech republic": "CZ", "turkey": "TR"}
FULL = "Please give the full citation: authors, year, title and journal or book."

Source = namedtuple("Source", "source_id doi url citation")


def tidy_text(value, longest):
    text = " ".join(str(value or "").replace("\x00", "").split())
    if len(text) > longest:
        raise Refused(f"“{text[:40]}…” is too long; please keep it under {longest} characters.")
    return text


def sentence(name, predicate, parts):
    """The whole fact in words, as the release writes it: "Ips typographus has the host plant Picea abies (breeding host)"."""
    details = [parts["sex"]] if predicate.startswith("has_character") else [parts["aspect"], parts["sex"]]
    details = ", ".join(one for one in details if one)
    return SENTENCES[predicate].format(name=name, **parts) + (f" ({details})" if details else "")


def key(predicate, parts):
    """Two facts about one taxon with the same key say the same."""
    if parts["target"] and not predicate.startswith("has_character"):
        return predicate, parts["target"]
    return (predicate, *(parts[k].lower() for k in WRITTEN))


def code(parts, *more):
    """Short code for what a fact says."""
    said = "|".join(" ".join(one.split()) for one in (*(parts[one] for one in WRITTEN), *more))
    return "c" + hashlib.sha1(said.encode()).hexdigest()[:9]   # the letter keeps a spreadsheet from reading it as a number


class Known:
    """What the release calls things. Keep one while reading a file, so each list is read once."""

    def __init__(self):
        self._partners, self._sources, self._places, self._countries, self._body = {}, {}, None, None, None

    def partner(self, section, text):
        """(target, label, group) of a plant, fungus or animal that other facts name, or None."""
        if section not in self._partners:
            names = self._partners[section] = {}
            rows = (KnowledgeFact.objects.filter(section=section, by_people=False).exclude(target="")
                    .values_list("target", "label", "group").annotate(n=Count("pk")).order_by("n", "target"))
            for target, label, group, _ in rows:   # the most usual one comes last and stays
                names[label.lower()] = (target, label, group)
                if target.startswith("gbif:") and split_name(label)[0]:
                    names[split_name(label)[0].lower()] = (target, label, group)
        return self._partners[section].get(text.lower())

    @property
    def countries(self):
        """{"DE": ("Germany", "Europe")}"""
        if self._countries is None:
            found = {
                target.partition(":")[2]: (label, region) for target, label, region in
                KnowledgeFact.objects.filter(predicate="occurs_in", target__startswith="country:", by_people=False)
                .values_list("target", "label", "region").distinct()
            }
            for target, group, region in (
                KnowledgeFact.objects.filter(predicate="occurs_in", target__startswith="subdivision:", by_people=False)
                .exclude(group="")
                .values_list("target", "group", "region").distinct()
            ):
                iso = target.partition(":")[2].split("-")[0]
                if iso and iso not in found:
                    found[iso] = (group, region)
            self._countries = found
        return self._countries

    def place(self, text):
        """(target, label, country, continent) of a country, or of a state ("Florida", or "Georgia, United States")."""
        if self._places is None:
            places, twice = {}, set()
            for code, name in subdivision_names().items():
                country, continent = self.countries.get(code.split("-")[0], ("", ""))
                if not country:
                    continue
                found = (f"subdivision:{code}", name, country, continent)
                places[f"{name}, {country}".lower()] = found
                if name.lower() in places:
                    twice.add(name.lower())
                places.setdefault(name.lower(), found)
            for name in twice:
                places[name] = None
            for code, (name, continent) in self.countries.items():
                places[name.lower()] = (f"country:{code}", name, name, continent)
            for name, code in ALSO_CALLED.items():
                if code in self.countries:
                    places[name] = places[self.countries[code][0].lower()]
            self._places = places
        if text.lower() not in self._places:
            raise Refused(f"There is no country or state called “{text}” in our list.")
        if self._places[text.lower()] is None:
            raise Refused(f"There is more than one {text}. Please add the country: “{text}, …”.")
        return self._places[text.lower()]

    @property
    def body(self):
        """({"elytra": ("elytra", "elytra")}, {("elytra", "shape"): "elytra.shape"}): body parts, and the characters of each."""
        if self._body is None:
            parts, characters = {}, {}
            for group, region, aspect, target in (
                    KnowledgeFact.objects.filter(section=S.TRAITS, predicate="has_character_state", by_people=False)
                    .values_list("group", "region", "aspect", "target").distinct()):
                parts[group.lower()] = (group, region)
                characters[(group, aspect)] = target
            for name, region in _GLOSSARY_BODY_PARTS:
                parts.setdefault(name.lower(), (name, region))
            self._body = parts, characters
        return self._body

    def read_sources(self, source_ids):
        """Read many at a time, before they are asked for one by one."""
        self._sources = {**dict.fromkeys(source_ids), **KnowledgeSource.objects.in_bulk(source_ids)}

    def source(self, source_id):
        if source_id not in self._sources:
            self._sources[source_id] = KnowledgeSource.objects.filter(pk=source_id).first()
        return self._sources[source_id]


def clean(predicate, section, typed, known, longest=200):
    """``typed`` ({"label", "group", "aspect", "sex"}) as the PARTS of a fact. Refused when it cannot be right."""
    label, aspect, group = (tidy_text(typed.get(k), longest) for k in ("label", "aspect", "group"))
    sex = tidy_text(typed.get("sex"), 20).lower()
    if sex not in SEXES:
        raise Refused("The sex must be female, male or empty.")
    if not label:
        raise Refused(f"Please fill in: {BOXES[section]['label'].lower()}.")
    parts = {"label": label, "group": "", "region": "", "aspect": aspect, "sex": "", "target": ""}
    if section in PARTNERS:
        if not re.search(r"[^\W\d_]{2}", label):
            raise Refused(f"“{label}” is not a name.")
        target, parts["label"], parts["group"] = known.partner(section, label) or (f"people:{label.lower()}"[:300], label, "")
        parts["target"] = target
    elif section == S.PLACES:
        parts["target"], parts["label"], parts["group"], parts["region"] = known.place(label)
    elif section == S.SIZE:
        parts.update(label=_size(label), aspect=aspect.lower() or MEASURES[0], sex=sex)
        if parts["aspect"] not in MEASURES:
            raise Refused("A size is a body length or a body width. Other measurements belong under morphology.")
    else:
        body, characters = known.body
        if group.lower() not in body:
            raise Refused(f"There is no body part called “{group}” in our list." if group else "Please fill in the body part.")
        if not aspect:
            raise Refused("Please fill in the character, such as shape or colour.")
        parts["group"], parts["region"] = body[group.lower()]
        parts.update(sex=sex, target=characters.get((parts["group"], aspect), ""))
    return parts


def _size(text):
    """"4,5-5 mm" -> 4.5–5 mm"""
    found = SIZE.match(text)
    if not found:
        raise Refused(f"“{text}” is not a size. Write it as 4.5 or 4.5–5 (in mm).")
    low, high = (decimal(n.replace(",", ".")) if n else None for n in found.groups())
    high = low if high is None else high
    if not 0 < low <= high <= LARGEST_MM:
        raise Refused(f"“{text}” cannot be the size of a beetle in mm.")
    return f"{span(low, high)} mm"


def _doi(text):
    found = DOI.match(text)
    return found.group(1).rstrip(".,;").lower() if found else ""


def source_id_of(text, citation):
    """The id of a source as somebody wrote it: that of the release for a DOI, else one made of the address or citation."""
    text, citation = " ".join(text.split()), " ".join(citation.split())
    if _doi(text):
        return f"doi:{_doi(text)}"
    said = text or citation.lower()
    return f"people:{hashlib.sha1(said.encode()).hexdigest()[:20]}" if said else ""


def read_source(text, citation, known):
    """The source somebody gives, or None. Either a DOI or web address, or a full citation, or both."""
    text, citation = tidy_text(text, 1000), tidy_text(citation, 1500)
    if not text and not citation:
        return None
    doi = _doi(text)
    if len(doi) > 250:
        raise Refused("That DOI is too long.")
    if text and not doi and not text.lower().startswith(("https://", "http://")):
        raise Refused("The source must be a DOI (10.…) or a web address. For a work without one, only fill in the citation.")
    source_id, url = source_id_of(text, citation), f"https://doi.org/{doi}" if doi else text
    if listed := known.source(source_id):
        return Source(source_id, doi, (doi and listed.url) or url, listed.citation or citation or doi)
    if len(citation) < 20 or not YEAR.search(citation):
        raise Refused(FULL if text == "" else f"This source is not in our list yet. {FULL}")
    return Source(source_id, doi, url, citation)


def how_choices(predicate):
    """Canonical KG relationship types for ``predicate``: curated defaults plus distinct release values."""
    if predicate in NO_HOW_PREDICATES:
        return ()
    base = list(HOW_PREDICATES.get(predicate, ()))
    seen = {one.lower() for one in base}
    extra = _kept(
        f"hows-{predicate}",
        lambda: sorted(
            KnowledgeFact.objects.filter(predicate=predicate, by_people=False, in_release=True)
            .exclude(aspect="")
            .values_list("aspect", flat=True)
            .distinct()[:200]
        ),
    )
    for one in extra:
        clean_one = " ".join(str(one or "").split())
        low = clean_one.lower()
        if not clean_one or len(clean_one) > 60 or low in PLAIN or low in seen:
            continue
        seen.add(low)
        base.append(clean_one)
    return tuple(base)


def suggestions(predicate, known=None):
    """What a form proposes for each box: {"label": [...], "group": [...], "aspect": [...]}"""
    if predicate == "occurs_in":
        return {"label": _kept("countries", lambda: sorted(name for name, _ in (known or Known()).countries.values())),
                "aspect": how_choices(predicate)}
    if predicate.startswith("has_character"):
        return {"group": _kept("body", lambda: sorted(part for part, _ in (known or Known()).body[0].values())),
                "aspect": ADD["has_character_state"].hows}
    add_info = ADD.get(predicate)
    sec = add_info.section if add_info else SECTIONS.get(predicate)
    if sec in PARTNERS:
        return {
            "label": _kept(
                f"partners-{sec}",
                lambda: sorted(
                    KnowledgeFact.objects.filter(section=sec, by_people=False)
                    .exclude(label="")
                    .values_list("label", flat=True)
                    .distinct()[:500]
                ),
            ),
            "aspect": how_choices(predicate),
        }
    return {"aspect": add_info.hows if add_info else ()}


def _kept(name, make):
    """These lists only change with a release; reading them takes a tenth of a second."""
    return cache.get_or_set(f"knowledge-{name}", make, 600)


def boxes(predicate, section, now=None):
    """The boxes of a form: [{"name": "label", "title": "Plant", "value": ..., "choices": or "suggestions": [...]}]"""
    proposed = suggestions(predicate)
    out = []
    for name, title in BOXES[section].items():
        value = (now or {}).get(name, "")
        choices = ()
        allow_blank = True
        if name == "sex":
            choices = SEXES[1:]
        elif section == S.SIZE and name == "aspect":
            choices = MEASURES
            allow_blank = False
            if not value:
                value = MEASURES[0]
        elif name == "aspect" and section in (*PARTNERS, S.PLACES):
            if predicate in NO_HOW_PREDICATES:
                if (value or "").strip().lower() in DEFAULT_NO_HOW_ASPECTS:
                    continue
                choices = (value,)
            else:
                hows = list(how_choices(predicate))
                if value and value not in hows:
                    hows.append(value)
                choices = tuple(hows)
        sugg = () if choices else proposed.get(name, ())
        if name == "aspect" and sugg:
            placeholder = f"such as {sugg[0]}"
        else:
            placeholder = PLACEHOLDERS.get((section, name), "")
        out.append({
            "name": name,
            "title": title,
            "value": value,
            "suggestions": sugg,
            "choices": choices,
            "allow_blank": allow_blank,
            "placeholder": placeholder,
        })
    return out


def year_of(citation):
    found = YEAR.search(citation)
    return number(found.group(0)) if found else None
