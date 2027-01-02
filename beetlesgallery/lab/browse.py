"""
Finding samples: the search box, the filters and the order of the list.

Everything here narrows the rows it is given, and those start at visible.visible_samples. So do the choices of the
filters: a name, place or project that only private samples have is not offered to somebody who may not see them.
"""
import json
import re
from collections import Counter, defaultdict
from difflib import get_close_matches

from django.db.models import Case, Count, F, FloatField, Func, IntegerField, Max, Min, Q, TextField, Value, When
from django.db.models.functions import Cast, Coalesce, NullIf
from django.utils import timezone

from beetlesgallery.beetles_app.models import Taxon as Species

from . import links, shown, storage
from .darwin_core import country_code
from .models import Event, Load, Sample, Update, days_in
from .names import ALMOST
from .remembering import asked_once
from .written import meaning, plain

FILTERS = ("event", "place", "subfamily", "tribe", "genus", "species", "identification", "name", "country", "state", "collector", "host",
           "project", "protocol", "kept", "storage", "from", "until", "images", "private", "removed", "mine", "table")
FOR_INSIDERS = ("storage", "private", "removed")   # only with "See private samples"
FOR_EDITORS = ("mine", "table")         # only with "Edit samples"
NOT_PUBLIC = {"1": "Not public", "later": "Not public yet, from a later day"}   # the choices of the filter "private"
LABELS = {"q": "Text", "event": "Collecting event", "place": "Place", "subfamily": "Subfamily", "tribe": "Tribe", "genus": "Genus", "species": "Species",
          "identification": "Identification", "name": "Name at the lab", "country": "Country", "state": "State or province", "collector": "Collector",
          "host": "Host", "project": "Project", "protocol": "How it was collected", "kept": "Kept in", "storage": "Kept at",
          "from": "Collected from", "until": "Collected until", "images": "With images here", "private": "Public",
          "removed": "Only removed", "mine": "Only what I entered or updated", "table": "Saved with"}
EXACT = {"subfamily": "current__taxon__subfamily", "tribe": "current__taxon__tribe", "genus": "current__taxon__genus__iexact",
         "country": "vial__event__country", "state": "vial__event__stateProvince",
         "protocol": "vial__event__samplingProtocol", "kept": "vial__preparations"}
PLACES = {"country": "country", "state": "stateProvince"}   # these have more than one name, and are found by all of them
IDENTIFICATION = {"unlisted": "Not in our species list", "none": "Not identified"}
IMAGES = {"yes": "Yes", "no": "No"}
SEARCHED = ("current__scientificName", "current__verbatimIdentification", "current__taxon__scientific_name",
            "current__taxon__tribe", "current__taxon__subfamily", "vial__event__country", "vial__event__stateProvince",
            "vial__event__county", "vial__event__locality", "vial__event__recordedBy", "vial__event__associatedCollectors",
            "vial__associatedTaxa", "vial__project__name", "vial__fieldNumber", "occurrenceRemarks",
            "current__identificationRemarks", "vial__event__fieldNotes")
NAMES = SEARCHED[:3]
IN_SHORT = re.compile(r"[^\W\d_]+\.")   # the "X." of "X. affinis"
PARTS = {"england", "scotland", "wales", "northernireland"}   # of the United Kingdom. country_code() says it is all of it
SORTS_FOR_INSIDERS = ("updated",)
SORTS = {
    "newest": ("Newest vial", (F("vial__number").desc(nulls_last=True), "-id")),
    "oldest": ("Oldest vial", (F("vial__number").asc(nulls_last=True), "id")),
    "species": ("Species", (Coalesce("current__taxon__scientific_name", NullIf("current__scientificName", Value("")))
                            .asc(nulls_last=True), F("vial__number").desc(nulls_last=True), "id")),
    "collected": ("Collected latest", (F("vial__event__first_day").desc(nulls_last=True),
                                       F("vial__event__last_day").desc(nulls_last=True), "-id")),
    "country": ("Country", (NullIf("vial__event__country", Value("")).asc(nulls_last=True), "vial__event__stateProvince",
                            "-id")),
    "updated": ("Updated last", (F("vial__number").desc(nulls_last=True), "-id")),   # after updated_last()
}
NUMBERS = re.compile(   # "8130", "Vial_12", "#8130", "vials 12, 13". Python does not read very long ones
    r"\s*(?:(vial|uffe)s?[\s_#:.\-]*)?(#?\d{1,19}(?:[\s,;]+(?:\1s?[\s_#:.\-]*)?#?\d{1,19})*)[\s,;]*", re.IGNORECASE)
MOST_WORDS = 20       # that a search looks for: each of them is compared with everything a sample says


def read(query):
    """The search and the filters in an address: {name: what was asked for}, only the ones that ask for something."""
    asked = {name: query.get(name, "").replace("\0", "") for name in ("q", *FILTERS)}
    return {name: value for name, value in asked.items() if value.strip()}


def asked_numbers(text):
    """The numbers somebody typed, with what they were said to be: ("vial" | "uffe" | "", [numbers]), or None for words."""
    found = NUMBERS.fullmatch(text)
    return found and ((found[1] or "").lower(), list(map(int, re.findall(r"\d+", found[2]))))


def a_number(text):
    """A number in an address or a form, else one that nothing has."""
    return int(text) if text.isascii() and text.isdigit() and len(text) < 20 else -1


def search(rows, text, private):
    """
    A number finds the vial and the record with that number ("vial 12" only the vial, "UFFE 12" only the record), and more of them
    all those. Otherwise every word has to be somewhere in the sample; in the lab notes only for who may read them. A year or a day
    among the words ("georgia 2019", "georgia 7 Jun 2017") finds what was collected then, and a country is found by all of its names.
    """
    if some := asked_numbers(text):
        kind, numbers = some
        wanted = {"vial": Q(vial__number__in=numbers), "uffe": Q(pk__in=numbers)}
        return rows.filter(wanted.get(kind) or wanted["vial"] | wanted["uffe"])
    fields = (*SEARCHED, "vial__labNotes") if private else SEARCHED

    def somewhere(said):
        """Also as a part of a word, but not a country in short: "USA" is not in "musanus"."""
        alone = {"iregex": rf"(?<!\w){re.escape(said)}(?!\w)"} if len(plain("", said)) < 4 and country_code(said) else {}
        return any_of(fields, icontains=said, **alone)

    words, wanted = without_author(tuple(text.split()[:MOST_WORDS])), Q()
    while day := day_in(words):
        start, end, typed, meant = day
        found = somewhere(typed)   # a day can also stand in a note, the way it was typed
        for when in meant:
            found |= collected(when)
        if start and (name := re.fullmatch(r"(\D+) (\d{4})", typed)):   # the end of a name can look like a month: "Viña del Mar 2019"
            both = r"\W+".join(re.escape(word.strip(",;.")) for word in (words[start - 1], name[1]))
            found |= any_of(fields, iregex=both) & collected(name[2])
        words, wanted = words[:start] + words[end:], wanted & found
    countries, words = countries_in([word.strip(",;") for word in words])   # "Old Mill, Freedonia"
    for said, ways in zip(countries, every_way("country", *countries)):
        for word in said.split():   # each by itself: as one condition the database looks for all of them, also where the first one is missing
            wanted &= Q(vial__event__country__in=ways) | somewhere(word)
    for word, after in zip(words, (*words[1:], "")):
        in_short = IN_SHORT.fullmatch(word) and after.islower()
        wanted &= somewhere(word) | (any_of(NAMES, istartswith=word[:-1], icontains=f" {after}") if in_short else Q())
    return rows.filter(wanted)   # all in one filter: each filter would join the names of the samples again


def any_of(fields, **looks):
    """That one of these fields looks like this: any_of(("country", "county"), icontains="land")."""
    found = Q()
    for field in fields:
        found |= Q(**{f"{field}__{look}": said for look, said in looks.items()})
    return found


def collected(when):
    """
    Collected on this day, or in this month or year (`when` is the way eventDate has it), or over a time that has it. Only where the day is
    known as exactly as that: every day of a year would find all the samples of which only the year is known.
    """
    first, last = days_in(when)
    exact = min(map(len, when.split("/")))   # 10 letters for a day, 7 for a month, 4 for a year
    return Q(vial__event__first_day__lte=last, vial__event__last_day__gte=first, vial__event__eventDate__regex=f"^[^/]{{{exact}}}")


def runs(words):
    """All that can be read together in these words, the longest first: (where it starts, where it ends)."""
    for length in range(len(words), 0, -1):
        for start in range(len(words) - length + 1):
            yield start, start + length


@asked_once
def without_author(words):
    """
    These words without who described a species, and when, behind its name: "Fictus minor (Nobody, 1900)", or only the first part of that, or the
    year. Our species list says it, and hardly any sample does. Another year stays: that is when something was collected.
    """
    typed = tuple("" if word.casefold() == "and" else plain("", word) for word in words)   # "" for "&" too
    there = Species.objects.filter(species__in={*typed[1:-1]} - {""}, scientific_name__gt="")   # asks nothing when there are two words
    for name, author in there.values_list("scientific_name", "scientific_name_authority"):
        genus, *its = name.casefold().split()
        names = [(one, *rest) for one in (genus, genus[0]) for rest in (its, dict.fromkeys(its))]   # some are only there as "Fictus albus albus"
        who = tuple(plain("", word) for word in (author or "").split())
        parts = {who[:some] + year for some in range(len(who)) for year in ((), who[-1:])} - {()}   # "Nobody & Somebody", "Nobody, 1912", "1912"
        said = {one + part: len(one) for one in names for part in parts}
        for start, end in runs(typed):
            if typed[start:end] in said:
                return words[:start + said[typed[start:end]]] + words[end:]
    return words


def countries_in(words):
    """
    ([each name of a country in these words], [the other words]). The longest first: Papua New Guinea is not Guinea. A part of the United Kingdom
    is a word like any other: who looks for Scotland does not want all of it.
    """
    for start, end in runs(words):
        said = " ".join(words[start:end])
        if country_code(said) and plain("", said) not in PARTS:
            more, others = countries_in(words[:start] + words[end:])
            return [said, *more], others
    return [], words


def day_in(words):
    """
    The longest run of these words that is a day, a month, a year or a time from one to another: (where it starts, where it ends,
    what was typed, what it can mean), or None.
    """
    for start, end in runs(words):
        typed = " ".join(words[start:end]).strip(" ,;.")
        if re.match(r"\d\d?,", typed):   # "Plot 3, May 2018": nobody writes a day with that comma
            continue
        if meant := shown.readings(typed):
            return start, end, typed, meant
    return None


def day_note(text):
    """A line for a day in the search that can be two."""
    found = day_in(text.split()[:MOST_WORDS])
    if found and len(found[3]) > 1:
        return f"{found[2]} can be {' or '.join(map(shown.day, found[3]))}. This looks for both."
    return ""


def as_a_year(text):
    """A number alone is that of a vial or a record. The year that it can be too, or ""."""
    return next(iter(shown.readings(text) if asked_numbers(text) else []), "")


def did_you_mean(text, offered):
    """
    The same search with a typing mistake put right: "xyleborus affinis" for "xyleborus afinis". A word that is nowhere in what the filters
    offer (choices) becomes the one there that is almost the same. "" when there is none.
    """
    known = {}
    for name in ("species", "genus", "country", "state", "host", "collector", "protocol"):
        for word in re.findall(r"[^\W\d_]{3,}", " ".join(offered[name])):
            known.setdefault(word.casefold(), word)

    def put_right(word):
        bare = word.strip(",;").casefold()
        if any(bare in one for one in known):   # it is one of them, or a part of one
            return word
        return next((known[one] for one in get_close_matches(bare, known, 1, ALMOST)), word)

    said = text.split()[:MOST_WORDS]
    meant = [put_right(word) for word in said]
    return " ".join(meant) if meant != said else ""


def of_species(text):
    """
    Which samples are of this species, to filter samples with. The name of one in our list is that one with its subspecies, and not
    another that begins like it: "Fictus pini" is not "Fictus pinicola". Anything else can be a part of a name: "pini".
    """
    ours = Q(scientific_name__iexact=text)
    if " " in text:   # a species can be in our list only as its subspecies; one word can be a part of many names
        ours |= Q(scientific_name__istartswith=f"{text} ")
    if Species.objects.filter(ours).exists():
        return of_entry(text)
    return Q(current__taxon__scientific_name__icontains=text)


def of_entry(name):
    """The same for a name that is in our list."""
    return Q(current__taxon__scientific_name__iexact=name) | Q(current__taxon__scientific_name__istartswith=f"{name} ")


def in_words(asked, visible, projects=None):
    """
    The search and the filters, for people: [(its name in the address, its label, what was asked)]. `projects`, {number: name}, saves
    looking one up.
    """
    return [(name, LABELS[name], _said(name, asked[name], visible, projects)) for name in ("q", *FILTERS) if name in asked]


def _said(name, value, visible, projects):
    if name in ("removed", "mine"):   # the label says it all
        return ""
    if name == "private":
        return NOT_PUBLIC.get(value, NOT_PUBLIC["1"])
    if name in ("from", "until"):
        return shown.day(shown.read_day(value) or value)
    if name == "project":
        name_of = projects or dict(visible.filter(vial__project=a_number(value)).values_list("vial__project_id", "vial__project__name")[:1])
        return {str(number): one for number, one in name_of.items()}.get(value, value)
    if name == "identification":
        return IDENTIFICATION.get(value, value)
    if name == "event":
        of_it = visible.filter(pk=a_number(value)).select_related("vial__event").first()
        event = of_it and of_it.vial.event
        return event and ", ".join(filter(None, (event.locality or event.country, shown.day(event.eventDate))))
    if name == "table":
        return Load.objects.filter(pk=a_number(value), kind__in=Load.TABLES).values_list("file_name", flat=True).first() or value
    if name == "name":   # only when they may see a sample with it
        return visible.filter(current__name=a_number(value)).values_list("current__name__name", flat=True).first() or value
    return value


def unread_days(asked):
    """What is wrong with the days of the filters, in the words of the forms: [messages]."""
    problems = []
    for name in ("from", "until"):
        if name in asked and not shown.read_day(asked[name]):
            why = shown.why_no_day(asked[name]) or "Write it like 14 Jun 2019."
            meant = shown.days_meant(asked[name])
            if len(meant) > 1:
                why += f" Write {' or '.join(map(shown.day, meant))}."
            problems.append(f"{LABELS[name]}: {why}")
    return problems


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
    if "place" in asked:
        rows = rows.filter(vial__event__locality__iexact=" ".join(asked["place"].split()))
    for name, field in EXACT.items():
        if name in asked:
            rows = rows.filter(**{f"{field}__in": every_way(name, asked[name])[0]} if name in PLACES else {field: asked[name]})
    if "species" in asked:
        rows = rows.filter(of_species(" ".join(without_author(tuple(asked["species"].split())))))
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
    if private and "storage" in asked:
        rows = rows.filter(storage.samples_at(asked["storage"]))
    # A sample matches when its period overlaps the one asked for
    for name, last, column in (("from", False, "vial__event__last_day__gte"), ("until", True, "vial__event__first_day__lte")):
        if name in asked and (when := shown.read_day(asked[name])):
            rows = rows.filter(**{column: days_in(when)[last]})
    if unread := unread_days(asked):
        problems, rows = problems + unread, rows.none()
    if asked.get("images") in IMAGES:
        has_images = links.has_images(user)
        rows = rows.filter(has_images) if asked["images"] == "yes" else rows.exclude(has_images)
    if private and "private" in asked:
        later = Q(vial__public_from__gt=timezone.now().date())
        rows = rows.filter(later if asked["private"] == "later" else Q(vial__public_from=None) | later)
    if "mine" in asked:   # saved here by this person: the beetle, or its vial
        mine = Update.objects.filter(by=user)
        rows = rows.filter(updated_in(mine))
    if "table" in asked:   # from the page of a table that somebody uploaded on Data (table_views.py). A new vial can have other beetles by now
        saved = Update.objects.filter(load=a_number(asked["table"]), load__kind__in=Load.TABLES)
        rows = rows.filter(updated_in(saved.exclude(table=Update.VIAL, kind=Update.Kind.ADDED)))
    return rows, problems


def updated_in(updates):
    """Which samples these updates are about: the beetle, or the vial that it is in."""
    return Q(pk__in=updates.filter(table=Update.BEETLE).values("number")) | Q(vial__in=updates.filter(table=Update.VIAL).values("number"))


@asked_once
def every_way(name, *asked):
    """[all that people wrote for it] of each country or state that somebody asks for: "Jiwaka" and "Jiwaka Province"."""
    field = PLACES[name]
    there = Event.objects.order_by().values_list(field, flat=True).distinct()   # read once, and only when something is asked for
    return [[said, *(way for way in there if meaning(field, way) == meaning(field, said))] for said in asked]   # never empty: then it would take less time


def updated_last():
    """
    When each sample was last saved here, the beetle or its vial, to order by: empty for one that never was. The times are read
    once and go along as one value, because asking for each sample in turn takes the database most of a second.
    """
    saved = Update.objects.order_by()   # what came with a load is about the lab's own tables
    last = {number: when.timestamp() for number, when in saved.filter(table=Update.BEETLE).values_list("number").annotate(Max("made_at"))}
    vials = dict(saved.filter(table=Update.VIAL).values_list("number").annotate(Max("made_at")))
    for number, vial in Sample.objects.filter(vial_id__in=vials).values_list("pk", "vial_id"):
        last[number] = max(last.get(number, 0), vials[vial].timestamp())
    found = Func(Value(json.dumps(last)), Cast("pk", TextField()), template="(%(expressions)s)", arg_joiner="::jsonb ->> ",
                 output_field=TextField())
    return Cast(found, FloatField()).desc(nulls_last=True)


def ordered(rows, sort, asked):
    """In the chosen order; numbers that were searched for show their vials first."""
    order = SORTS[sort][1]
    if sort == "updated":
        order = (updated_last(), *order)
    if some := asked_numbers(asked.get("q", "")):
        vials_first = Case(When(vial__number__in=some[1], then=0), default=1, output_field=IntegerField())
        order = (vials_first, *order)
    return rows.order_by(*order)


def by_country(rows):
    """
    How many of these samples each country has, the most first: [{"country", "samples", "first_day", "last_day"}]. The country is "" for
    those where nobody wrote it down.
    """
    found = {}
    for row in rows.order_by().values(country=F("vial__event__country")).annotate(
            samples=Count("pk"), first_day=Min("vial__event__first_day"), last_day=Max("vial__event__last_day")).order_by("-samples", "country"):
        same = found.setdefault(meaning("country", row["country"]), row)
        if same is not row:   # written another way
            same["samples"] += row["samples"]
            for one, name in ((min, "first_day"), (max, "last_day")):
                same[name] = one(filter(None, (same[name], row[name])), default=None)
    return sorted(found.values(), key=lambda row: (-row["samples"], row["country"]))


def together(rows, *fields):
    """The combinations of these fields that the rows have, each once, as dictionaries, with how many `times` it is there."""
    return list(rows.order_by().values(*fields).annotate(times=Count("pk")))


def written_one_way(places, asked):
    """These rows, but each country and state the way that somebody asks for it, or else the way that most samples have it."""
    for name, field in PLACES.items():
        column, ways = EXACT[name], defaultdict(Counter)
        for row in places:
            ways[meaning(field, row[column])][row[column]] += row["times"]
        usual = {means: counted.most_common(1)[0][0] for means, counted in ways.items()}
        if name in asked:
            usual[meaning(field, asked[name])] = asked[name]
        for row in places:
            row[column] = usual[meaning(field, row[column])]
    return places


def in_order(values):
    return sorted((value for value in values if value), key=str.casefold)


def choices(rows, asked):
    """
    What the filters offer: only what the rows this person may see hold. A choice narrows the lists below it: a subfamily
    the tribes, a country the states. Three queries: the names, the places, the vials.
    """
    names = together(rows, "current__taxon__subfamily", "current__taxon__tribe", "current__taxon__genus",
                     "current__taxon__scientific_name", "current__taxon__species")
    places = written_one_way(together(rows, "vial__event__country", "vial__event__stateProvince", "vial__event__samplingProtocol",
                                      "vial__event__recordedBy", "vial__event__associatedCollectors"), asked)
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
