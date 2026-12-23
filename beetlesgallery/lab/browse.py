"""
Finding samples: the search box, the filters and the order of the list.

Everything here narrows the rows it is given, and those start at visible.visible_samples. So do the choices of the
filters: a name, place or project that only private samples have is not offered to somebody who may not see them.
"""
import re

from django.db.models import Case, F, IntegerField, Q, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from .models import Person, days_of
from .shown import NOTHING, filled

FILTERS = ("name", "country", "state", "collector", "host", "project", "protocol", "kept", "from", "until", "private")
LABELS = {"name": "Species or group", "country": "Country", "state": "State or province", "collector": "Collector",
          "host": "Host", "project": "Project", "protocol": "How it was collected", "kept": "Kept in",
          "from": "Collected from", "until": "Collected until", "private": "Only not public"}
EXACT = {"country": "country", "state": "stateProvince", "project": "uffeProject", "protocol": "samplingProtocol",
         "kept": "storageOrCultureMedium"}
SEARCHED = ("scientificName", "taxon__scientificName", "taxon__taxonGenus", "taxon__taxonTribe", "country",
            "stateProvince", "county", "locality", "recordedBy", "associatedCollectors", "associatedTaxa",
            "uffeProject", "uffeFieldVial")
SORTS = {
    "newest": ("Newest vial", (F("uffeVialID").desc(nulls_last=True), "-uffeID")),
    "oldest": ("Oldest vial", (F("uffeVialID").asc(nulls_last=True), "uffeID")),
    "species": ("Species", (Coalesce(NullIf("scientificName", Value("")), "taxon__scientificName").asc(nulls_last=True),
                            "-uffeVialID", "uffeID")),
    "collected": ("Collected latest", (F("collected_from").desc(nulls_last=True), F("collected_to").desc(nulls_last=True),
                                       "-uffeID")),
    "country": ("Country", (NullIf(NullIf("country", Value("")), Value(NOTHING)).asc(nulls_last=True),
                            "stateProvince", "-uffeID")),
}
A_NUMBER = re.compile(r"\s*(?:(vial|uffe)[\s_#:.\-]*)?(\d+)\s*", re.IGNORECASE)
A_YEAR = re.compile(r"(1[89]|20)\d\d")
A_DATE = re.compile(r"(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?")
LARGEST = 2**31 - 1   # more than a number column can hold


def read(query):
    """The search and the filters in an address: {name: what was asked for}, only the ones that ask for something."""
    asked = {name: query.get(name, "").replace("\0", "") for name in ("q", *FILTERS)}
    return {name: value for name, value in asked.items() if value.strip()}


def asked_number(text):
    """The number somebody typed, with what it was said to be: ("vial" | "uffe" | "", number), or None for words."""
    found = A_NUMBER.fullmatch(text)
    return found and ((found[1] or "").lower(), int(found[2]))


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
        wanted = {"vial": Q(uffeVialID=number), "uffe": Q(uffeID=number)}
        return rows.filter(wanted.get(kind) or wanted["vial"] | wanted["uffe"])
    fields = (*SEARCHED, "uffeLabNotes") if private else SEARCHED
    for word in text.split():
        found = Q()
        for field in fields:
            found |= Q(**{f"{field}__icontains": word})
        if A_YEAR.fullmatch(word):
            found |= Q(eventDate__startswith=word) | Q(latestDateCollected__startswith=word)
        rows = rows.filter(found | Q(recordedByID__in=user_names(word)))
    return rows


def user_names(part):
    """The user names of the people with this in their name."""
    return Person.objects.filter(userFullName__icontains=part).values("userID")


def a_date(text, last=False):
    """The first (or last) day of a year, month or date somebody typed; None when it is none."""
    found = A_DATE.fullmatch(text.strip())
    days = found and days_of("{}-{:02}-{:02}".format(found[1], int(found[2] or 0), int(found[3] or 0)))
    return days[last] if days else None


def of_name(name):
    """A species or a group: the name itself, the genus, tribe or subfamily, or the start of a name with its author."""
    found = Q()
    for field in ("scientificName", "taxon__scientificName"):
        found |= Q(**{f"{field}__iexact": name}) | Q(**{f"{field}__istartswith": f"{name} "})
    for field in ("taxonGenus", "taxonTribe", "taxonSubfamily"):
        found |= Q(**{f"taxon__{field}__iexact": name})
    return found


def narrow(rows, asked, private):
    """The rows that match the search and every filter, and what could not be understood: (rows, [messages])."""
    problems = []
    if "q" in asked:
        rows = search(rows, asked["q"], private)
    if "name" in asked:
        rows = rows.filter(of_name(asked["name"].strip()))
    for name, field in EXACT.items():
        if name in asked:
            rows = rows.filter(**{field: asked[name]})
    if "collector" in asked:
        who = asked["collector"].strip()
        rows = rows.filter(Q(recordedBy__icontains=who) | Q(associatedCollectors__icontains=who)
                           | Q(recordedByID__in=user_names(who)))
    if "host" in asked:
        rows = rows.filter(associatedTaxa__icontains=asked["host"].strip())
    # A sample matches when its period overlaps the one asked for
    for name, last, column in (("from", False, "collected_to__gte"), ("until", True, "collected_from__lte")):
        if name in asked:
            if found := a_date(asked[name], last):
                rows = rows.filter(**{column: found})
            else:
                problems.append(f"{LABELS[name]}: write a year (2019) or a date (2019-06-14).")
    if private and "private" in asked:
        rows = rows.filter(Q(public_from=None) | Q(public_from__gt=timezone.now().date()))
    return rows, problems


def ordered(rows, sort, asked):
    """In the chosen order; a number that was searched for shows its vial first."""
    order = SORTS[sort][1]
    number = asked_number(asked.get("q", ""))
    if number and number[1] <= LARGEST:
        vial_first = Case(When(uffeVialID=number[1], then=0), default=1, output_field=IntegerField())
        order = (vial_first, *order)
    return rows.order_by(*order)


def different(rows, *fields):
    """The values that these fields have in the rows, each once."""
    found = set()
    for values in rows.order_by().values_list(*fields).distinct():
        found.update(value for value in values if filled(value))
    return found


def in_order(values):
    return sorted(values, key=str.casefold)


def choices(rows, asked):
    """What the filters offer: only what the rows this person may see hold. The states are those of the country asked."""
    found = {name: different(rows.filter(country=asked["country"]) if name == "state" and "country" in asked else rows,
                             field)
             for name, field in EXACT.items()}
    for name, value in asked.items():   # keep what is in the address in its list, also when nothing has it
        if name in found:
            found[name].add(value)
    found["name"] = different(rows, "scientificName", "taxon__scientificName", "taxon__taxonGenus",
                              "taxon__taxonTribe", "taxon__taxonSubfamily")
    found["host"] = different(rows, "associatedTaxa")
    # Several collectors are written as "Name; Name": each is offered by itself
    who = {one.strip() for both in different(rows, "recordedBy", "associatedCollectors") for one in both.split(";")}
    who.update(Person.objects.filter(userID__in=rows.filter(Q(recordedBy=None) | Q(recordedBy="")).values("recordedByID"))
               .values_list("userFullName", flat=True))
    found["collector"] = {one for one in who if filled(one) and one.lower() != "et al"}
    return {name: in_order(values) for name, values in found.items()}
