"""
Finding samples: the search box, the filters and the order of the list.

Everything here narrows the rows it is given, and those start at visible.visible_samples. So do the choices of the
filters: a name, place or project that only private samples have is not offered to somebody who may not see them.
"""
import re

from django.db.models import Case, Count, F, IntegerField, Max, Min, Q, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from beetlesgallery.beetles_app.models import Taxon as Species

from . import links
from .models import days_in

FILTERS = ("event", "subfamily", "tribe", "genus", "species", "identification", "name", "country", "state", "collector", "host",
           "project", "protocol", "kept", "from", "until", "images", "private", "removed")
FOR_INSIDERS = ("private", "removed")   # only with "See private samples"
LABELS = {"event": "Collecting event", "subfamily": "Subfamily", "tribe": "Tribe", "genus": "Genus", "species": "Species",
          "identification": "Identification", "name": "Name at the lab", "country": "Country", "state": "State or province", "collector": "Collector",
          "host": "Host", "project": "Project", "protocol": "How it was collected", "kept": "Kept in",
          "from": "Collected from", "until": "Collected until", "images": "With images here", "private": "Only not public",
          "removed": "Only removed"}
EXACT = {"subfamily": "current__taxon__subfamily", "tribe": "current__taxon__tribe", "genus": "current__taxon__genus__iexact",
         "country": "vial__event__country", "state": "vial__event__stateProvince",
         "protocol": "vial__event__samplingProtocol", "kept": "vial__preparations"}
IDENTIFICATION = {"unlisted": "Not in our species list", "none": "Not identified"}
IMAGES = {"yes": "Yes", "no": "No"}
SEARCHED = ("current__scientificName", "current__verbatimIdentification", "current__taxon__scientific_name",
            "current__taxon__tribe", "current__taxon__subfamily", "vial__event__country", "vial__event__stateProvince",
            "vial__event__county", "vial__event__locality", "vial__event__recordedBy", "vial__event__associatedCollectors",
            "vial__associatedTaxa", "vial__project__name", "vial__fieldNumber")
SORTS = {
    "newest": ("Newest vial", (F("vial__number").desc(nulls_last=True), "-id")),
    "oldest": ("Oldest vial", (F("vial__number").asc(nulls_last=True), "id")),
    "species": ("Species", (Coalesce("current__taxon__scientific_name", NullIf("current__scientificName", Value("")))
                            .asc(nulls_last=True), F("vial__number").desc(nulls_last=True), "id")),
    "collected": ("Collected latest", (F("vial__event__first_day").desc(nulls_last=True),
                                       F("vial__event__last_day").desc(nulls_last=True), "-id")),
    "country": ("Country", (NullIf("vial__event__country", Value("")).asc(nulls_last=True), "vial__event__stateProvince",
                            "-id")),
}
A_NUMBER = re.compile(r"\s*(?:(vial|uffe)[\s_#:.\-]*)?(\d{1,19})\s*", re.IGNORECASE)   # Python does not read very long ones
A_YEAR = re.compile(r"(1[89]|20)\d\d")
LARGEST = 2**31 - 1   # more than a number column can hold
MOST_WORDS = 20       # that a search looks for: each of them is compared with everything a sample says


def read(query):
    """The search and the filters in an address: {name: what was asked for}, only the ones that ask for something."""
    asked = {name: query.get(name, "").replace("\0", "") for name in ("q", *FILTERS)}
    return {name: value for name, value in asked.items() if value.strip()}


def asked_number(text):
    """The number somebody typed, with what it was said to be: ("vial" | "uffe" | "", number), or None for words."""
    found = A_NUMBER.fullmatch(text)
    return found and ((found[1] or "").lower(), int(found[2]))


def a_number(text):
    """A number in an address or a form, else one that nothing has."""
    return int(text) if text.isascii() and text.isdigit() and len(text) < 20 else -1


def search(rows, text, private):
    """
    A number finds the vial and the record with that number ("vial 12" only the vial, "UFFE 12" only the record).
    Otherwise every word has to be somewhere in the sample ("georgia 2019": the year it was collected counts as well); in
    the lab notes only for who may read them.
    """
    if number := asked_number(text):
        kind, number = number
        if number > LARGEST:
            return rows.none()
        wanted = {"vial": Q(vial__number=number), "uffe": Q(pk=number)}
        return rows.filter(wanted.get(kind) or wanted["vial"] | wanted["uffe"])
    fields, wanted = (*SEARCHED, "vial__labNotes") if private else SEARCHED, Q()
    for word in text.split()[:MOST_WORDS]:
        found = Q()
        for field in fields:
            found |= Q(**{f"{field}__icontains": word})
        if A_YEAR.fullmatch(word):
            found |= Q(vial__event__first_day__year=word) | Q(vial__event__last_day__year=word)
        wanted &= found
    return rows.filter(wanted)   # all in one filter: each filter would join the names of the samples again


def of_species(text):
    """
    Which samples are of this species, to filter samples with. The name of one in our list is that one with its subspecies, and not
    another that begins like it: "Fictus pini" is not "Fictus pinicola". Anything else can be a part of a name: "pini".
    """
    if Species.objects.filter(scientific_name__iexact=text).exists():
        return of_entry(text)
    return Q(current__taxon__scientific_name__icontains=text)


def of_entry(name):
    """The same for a name that is in our list."""
    return Q(current__taxon__scientific_name__iexact=name) | Q(current__taxon__scientific_name__istartswith=f"{name} ")


def a_date(text, last=False):
    """The first (or last) day of a year, month or date somebody typed; None when it is none."""
    days = days_in(text.strip())
    return days[last] if days else None


def narrow(rows, asked, visible, private, user):
    """
    The rows that match the search and every filter, and what could not be understood: (rows, [messages]). `visible` is
    all the person may see: the collecting event of a record is only looked up there.
    """
    problems = []
    if "q" in asked:
        rows = search(rows, asked["q"], private)
        if len(asked["q"].split()) > MOST_WORDS:
            problems.append(f"Only the first {MOST_WORDS} words were searched for.")
    if "event" in asked:   # by one of its records: the event's own number could be that of a private record
        rows = rows.filter(vial__event__in=visible.filter(pk=a_number(asked["event"])).values("vial__event"))
    for name, field in EXACT.items():
        if name in asked:
            rows = rows.filter(**{field: asked[name]})
    if "species" in asked:
        rows = rows.filter(of_species(" ".join(asked["species"].split())))
    if asked.get("identification") == "unlisted":   # (said positively: exclude() takes the database 13 seconds)
        rows = rows.filter(Q(current__scientificName__gt="") | Q(current__verbatimIdentification__gt=""),
                           current__taxon__id=None)
    elif asked.get("identification") == "none":
        rows = rows.filter(Q(current__id=None) | Q(current__taxon__id=None, current__scientificName="",
                                                   current__verbatimIdentification=""))
    if "name" in asked:   # one of the lab's own species list, from the page Names
        rows = rows.filter(current__name=a_number(asked["name"]))
    if "project" in asked:
        rows = rows.filter(vial__project_id=a_number(asked["project"]))
    if "collector" in asked:
        who = asked["collector"].strip()
        rows = rows.filter(Q(vial__event__recordedBy__icontains=who) | Q(vial__event__associatedCollectors__icontains=who))
    if "host" in asked:
        rows = rows.filter(vial__associatedTaxa__icontains=asked["host"].strip())
    # A sample matches when its period overlaps the one asked for
    for name, last, column in (("from", False, "vial__event__last_day__gte"), ("until", True, "vial__event__first_day__lte")):
        if name in asked:
            if found := a_date(asked[name], last):
                rows = rows.filter(**{column: found})
            else:
                problems.append(f"{LABELS[name]}: write a year (2019) or a date (2019-06-14).")
    if asked.get("images") in IMAGES:
        has_images = links.has_images(user)
        rows = rows.filter(has_images) if asked["images"] == "yes" else rows.exclude(has_images)
    if private and "private" in asked:
        rows = rows.filter(Q(vial__public_from=None) | Q(vial__public_from__gt=timezone.now().date()))
    return rows, problems


def ordered(rows, sort, asked):
    """In the chosen order; a number that was searched for shows its vial first."""
    order = SORTS[sort][1]
    number = asked_number(asked.get("q", ""))
    if number and number[1] <= LARGEST:
        vial_first = Case(When(vial__number=number[1], then=0), default=1, output_field=IntegerField())
        order = (vial_first, *order)
    return rows.order_by(*order)


def by_country(rows):
    """
    How many of these samples each country has, the most first: [{"country", "samples", "first_day", "last_day"}]. The country is "" for
    those where nobody wrote it down.
    """
    return list(rows.order_by().values(country=F("vial__event__country")).annotate(
        samples=Count("pk"), first_day=Min("vial__event__first_day"), last_day=Max("vial__event__last_day")).order_by("-samples", "country"))


def together(rows, *fields):
    """The combinations of these fields that the rows have, each once, as dictionaries."""
    return list(rows.order_by().values(*fields).distinct())


def in_order(values):
    return sorted((value for value in values if value), key=str.casefold)


def choices(rows, asked):
    """
    What the filters offer: only what the rows this person may see hold. A choice narrows the lists below it: a subfamily
    the tribes, a country the states. Three queries: the names, the places, the vials.
    """
    names = together(rows, "current__taxon__subfamily", "current__taxon__tribe", "current__taxon__genus",
                     "current__taxon__scientific_name", "current__taxon__species")
    places = together(rows, "vial__event__country", "vial__event__stateProvince", "vial__event__samplingProtocol",
                      "vial__event__recordedBy", "vial__event__associatedCollectors")
    vials = together(rows, "vial__associatedTaxa", "vial__preparations", "vial__project_id", "vial__project__name")

    def of(found, field, *under):
        """The values of a field, among those that agree with what is asked for the fields above it."""
        return {row[field] for row in found
                if all(name not in asked or (row[column] or "").casefold() == asked[name].casefold()
                       for name, column in under)}

    subfamily, tribe = ("subfamily", "current__taxon__subfamily"), ("tribe", "current__taxon__tribe")
    genus = ("genus", "current__taxon__genus")
    higher = {row[column] for row in names for _, column in (subfamily, tribe)}   # placeholder rows use them as genus
    found = {
        "subfamily": of(names, subfamily[1]),
        "tribe": of(names, tribe[1], subfamily),
        "genus": of(names, genus[1], subfamily, tribe) - higher,
        "species": {name for name in of([row for row in names if not (row["current__taxon__species"] or "").startswith("sp.")],
                                        "current__taxon__scientific_name", subfamily, tribe, genus)},
        "country": of(places, "vial__event__country"),
        "state": of(places, "vial__event__stateProvince", ("country", "vial__event__country")),
        "protocol": of(places, "vial__event__samplingProtocol"),
        "kept": of(vials, "vial__preparations"),
        "host": of(vials, "vial__associatedTaxa"),
        # Several collectors are written as "Name; Name": each is offered by itself
        "collector": {one.strip() for row in places for field in ("vial__event__recordedBy", "vial__event__associatedCollectors")
                      for one in row[field].split(";") if one.strip().lower() != "et al"},
    }
    for name, value in asked.items():   # keep what is in the address in its list, also when nothing has it
        if name in EXACT:
            found[name].add(value)
    found = {name: in_order(values) for name, values in found.items()}
    projects = {str(row["vial__project_id"]): row["vial__project__name"] for row in vials if row["vial__project_id"]}
    return found | {"project": sorted(projects.items(), key=lambda pair: pair[1].casefold()),
                    "identification": list(IDENTIFICATION.items()), "images": list(IMAGES.items())}
