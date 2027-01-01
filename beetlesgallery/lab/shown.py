"""
How a sample is written on the pages of the section: dates, places, and which value has which label. And the other way round,
for who types a date or a place there. (Names of species: templatetags/lab_names.py.)

The tables hold the values already tidy (a text that is not filled in is "", a number or a day None). Here they are only made
readable.
"""
import re
from decimal import Decimal
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.text import get_text_list

from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from .at_the_lab import FIELDS, letters
from .models import Event, Identification, Sample, Vial, days_in

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LONG_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")
ROMAN = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii")   # the months on labels of insects

MARKS = {ord(mark): ours for marks, ours in (("º˚◦", "°"), ("’‘′", "'"), ("”“″", '"'), ("−–", "-")) for mark in marks}
LONGEST = 100   # characters: a date or a place on Earth is shorter
SHORT_YEAR = r"(?i)(\d\d?[ ./-]+(?:[a-z]+\.?|\d\d?)[ ./-]+)'?(\d\d)"   # 7-Jun-17, the way Excel writes it
YEAR_FIRST = r"(\d\d)(-\d\d-\d\d)"
HALF = r"""([-+]?\d+(?:\.\d+)?) ?(?:° ?(?:(\d+(?:\.\d+)?) ?'? ?(?:(\d+(?:\.\d+)?) ?" ?)?)?)?([NSEW])?"""   # 29.65 N, or 29°39'06"N

LEADS = {"recordedBy": "collector", "associatedCollectors": "collector", "samplingProtocol": "protocol", "associatedTaxa": "host"}   # to a filter

OURS = dict.fromkeys(("taken", "vial", "moved"))   # in the order in which an update shows them
OURS |= {"coordinates" if field.name == "decimalLatitude" else field.name: str(field.verbose_name)
         for model in (Event, Vial, Sample, Identification) for field in model._meta.concrete_fields}
OURS |= {"coordinates": "Coordinates", "project": "Project", "public_from": "Public", "vial": "Vial", "moved": "Moved", "taken": "Taken from"}
OF_A_PLACE = {"way": "Place", "numbers": "Vials", "notes": "Notes"}   # what an update of a place says (storage.py)


def _one_day(part):
    year, *rest = part.split("-")   # the year with all its digits: 0017 is a mistake that somebody has to see
    month, day = (int(piece) for piece in (*rest, 0, 0)[:2])
    if day:
        return f"{day} {MONTHS[month - 1]} {year}"
    return f"{LONG_MONTHS[month - 1]} {year}" if month else year


def day(when):
    """"14 Jun 2017", "June 2017", "2017", or from one to another. What is not a date stays as it is."""
    if not days_in(when):
        return when
    return " to ".join(dict.fromkeys(_one_day(part) for part in when.split("/")))


def read_day(text):
    """
    The opposite: the way eventDate has it. Also for "June 14, 2017", "14-28 Jun 2017", "14.vi.2017", 6/14/2017 and the ISO way,
    "2017-06-14". None when it is not a date, or can be two: for some 6/7/2017 is in June, for others in July.
    """
    found = readings(text)
    return found[0] if len(found) == 1 else None


def days_meant(text):
    """What somebody can mean who has to say it more clearly."""
    return readings(text) or _of_a_short_year(text) or _without_a_year(text)


def _of_a_short_year(text):
    """The day in 7-Jun-17, and both of them in 17-06-14."""
    found = []
    if year_last := re.fullmatch(SHORT_YEAR, text.strip()):
        found = readings(year_last[1] + _whole_year(year_last[2]))
    if year_first := re.fullmatch(YEAR_FIRST, text.strip()):
        found += readings(_whole_year(year_first[1]) + year_first[2])
    return list(dict.fromkeys(found))


def _without_a_year(text):
    """The last 20 Dec that there was. Only with a month in letters: "12" can be anything. June 17 can be in 2017 as well."""
    today = timezone.localdate()
    years = (today.year, today.year - 1) if re.search(r"[^\W\d_]", text) else ()
    found = [when for year in years for when in readings(f"{text} {year}") if days_in(when)[1] <= today][:1]
    if of_a_year := re.fullmatch(r"([^\W\d_]+[ .'-]+)(\d\d)", text.strip()):
        found += readings(of_a_year[1].replace("'", "") + _whole_year(of_a_year[2]))
    return found


def why_no_day(text):
    """What is wrong with it, when that can be said."""
    for meant, why in ((readings, "This can be more than one day."), (_of_a_short_year, "Write the whole year."),
                       (_without_a_year, "Write the year too.")):
        if meant(text):
            return why
    ways = [*_ways_to_read(text, True), *_ways_to_read(text, False)]
    if any(all(map(days_in, when.split("/"))) for when in ways):   # "28 to 14 Jun 2017"
        return "The last day is before the first."
    return "There is no such day." if ways else ""


def readings(text):
    """The days that it can be, with the month first and with the day first: each once."""
    found = (next(filter(days_in, _ways_to_read(text, month_first)), None) for month_first in (True, False))
    return list(dict.fromkeys(filter(None, found)))


def _whole_year(end):
    this_year = timezone.localdate().year
    year = this_year // 100 * 100 + int(end)
    return str(year if year <= this_year else year - 100)


def _ways_to_read(text, month_first):
    """What it can mean, the way eventDate has it. Not all of these are days, or in the right order."""
    text = re.sub(r"^(\d\d?)/(\d{4})$", r"\2-\1", " ".join(text.casefold().split()))   # 6/2017
    if len(text) <= LONGEST:
        ways = [(text, text)] + [(text[:mark.start()], text[mark.end():]) for mark in re.finditer(r" ?(?:\bto\b|[-\u2013/]) ?", text)]
        yield from filter(None, (_from_to(_pieces(first, month_first), _pieces(last, month_first)) for first, last in ways))


def _pieces(part, month_first):
    """The (year, month, day) in a part of a date, 0 for each that is not there; or None when it is something else."""
    found = next(filter(None, (re.fullmatch(way, part) for way in (
        r"(?P<year>\d{4})(?:-(?P<month>\d\d?)(?:-(?P<day>\d\d?))?)?",
        r"(?P<year>\d{4})[./](?P<month>\d\d?)[./](?P<day>\d\d?)",
        r"(?P<{}>\d\d?)[./-](?P<{}>\d\d?)[./-](?P<year>\d{{4}})".format(*("month", "day") if month_first else ("day", "month")),
        r"(?P<day>\d\d?)?[ ,.-]*(?P<month>[a-z]+)?[ ,.-]*(?P<year>\d{4})?",
        r"(?P<month>[a-z]+)[ .-]*(?P<day>\d\d?)(?:[ ,.-]+(?P<year>\d{4}))?"))), None)
    if not found:
        return None
    month = found["month"] or "0"
    if not month.isdigit():
        names = [n for n, name in enumerate(LONG_MONTHS, 1) if len(month) > 2 and name.casefold().startswith(month)]
        month = next(iter(names), ROMAN.index(month) + 1 if month in ROMAN else None)
    return None if month is None else (int(found["year"] or 0), int(month), int(found["day"] or 0))


def _from_to(first, last):
    """The first and the last day as eventDate has them. In "14 to 28 Jun 2017", the one says for the other what is missing."""
    if not first or not last:
        return None
    year, month = first[0] or last[0], first[1] or first[2] and last[1]
    parts = [(year, month, first[2]), (last[0], last[1] or last[2] and month, last[2])]
    if not all(year and (month or not day) for year, month, day in parts):
        return None
    return "/".join(dict.fromkeys("-".join(f"{piece:0{size}}" for piece, size in zip(part, (4, 2, 2)) if piece) for part in parts))


def place(event):
    """Place, county, state and country, as far as they are filled in."""
    return ", ".join(dict.fromkeys(filter(None, (event.locality, event.county, event.stateProvince, event.country))))


def to_list(text, **asked):
    """A value, as a link to the list of the samples with the same."""
    return format_html('<a href="{}?{}" class="underline decoration-gray-300 hover:text-gray-600 hit-area">{}</a>',
                       reverse("samples"), urlencode(asked), text)


def place_to_list(event):
    """The same as place(), and the place, the state and the country lead to the samples from there."""
    around = {name: text for name, text in (("country", event.country), ("state", event.stateProvince)) if text}
    names = {event.locality: event.locality and to_list(event.locality, **around, place=event.locality)}
    names.setdefault(event.county, event.county)   # it can have the same name
    if event.stateProvince:
        names[event.stateProvince] = to_list(event.stateProvince, **around)
    if event.country:
        names[event.country] = to_list(event.country, country=event.country)
    return format_html_join(", ", "{}", ((name,) for name in names.values() if name))


def called(sample):
    """The vial that it is in, or else the sample itself: "vial 12" or "record 34"."""
    return f"vial {sample.vial.number}" if sample.vial.number else f"record {sample.pk}"


def how_many(sample):
    """"3 beetles, 2 f, 1 m", as far as somebody counted them: rows of one vial can look the same without it."""
    number = sample.individualCount
    beetles = number and f"{digit_groups_text(number)} beetle{'' if number == 1 else 's'}"
    return ", ".join(filter(None, (beetles, sample.sex)))


def where_when_who(event):
    """The line under the title of a vial."""
    return ", ".join(filter(None, (place(event), day(event.eventDate), event.recordedBy)))


def how_public(vial):
    """"public", "not public", or "public from 14 Jun 2027"."""
    return ("not public" if vial.public_from is None else "public" if vial.is_public
            else f"public from {day(vial.public_from.isoformat())}")


def not_public(vial):
    """What the badge of a vial that is not public says, with the day from which it will be. "" for a public one: no badge."""
    if vial.is_public:
        return ""
    return f"Not public until {day(vial.public_from.isoformat())}" if vial.public_from else "Not public"


def coordinates(place):
    """A place on Earth, (latitude, longitude) or None, as text: "29.65, -82.32"."""
    return ", ".join(format(Decimal(repr(degrees)), "f") for degrees in place) if place else ""


def read_coordinates(text):
    """
    The opposite. Also for "N 29.65, W 82.32" and 29°39'06"N 82°19'29"W. None when it is not a place on Earth. It keeps 6
    decimals, which is 10 cm: the many more that a map gives mean nothing.
    """
    text = " ".join(text.translate(MARKS).replace("''", '"').upper().split()).strip(" ,;")
    if len(text) > LONGEST:
        return None
    text = re.sub(r"^([NSEW]) ?([^NSEW]+?)[ ,;]*([NSEW]) ?([^NSEW]+)$", r"\2\1 \4\3", text)   # the letters after the numbers
    text = re.sub(r"(?<![\d.])(\d{1,3}) (\d\d?(?:\.\d+)?)(?: (\d\d?(?:\.\d+)?))? ?(?=[NSEW])", _with_marks, text)   # 29 44 17 N
    found = re.fullmatch(f"{HALF}[ ,;]+{HALF}", text)
    if not found:
        return None
    halves = [(part[-1] or "", _degrees(*part)) for part in (found.groups()[:4], found.groups()[4:])]
    if halves[0][0] in ("E", "W") and halves[1][0] in ("N", "S"):
        halves.reverse()
    (north, latitude), (east, longitude) = halves
    if north not in "NS" or east not in "EW" or None in (latitude, longitude) or abs(latitude) > 90 or abs(longitude) > 180:
        return None
    return latitude, longitude


def _with_marks(found):
    return f"{found[1]}°{found[2]}'" + (f'{found[3]}"' if found[3] else "")


def _degrees(degrees, minutes, seconds, side):
    """South and west are below 0. None when it cannot be: 70 minutes, or -29.65 N."""
    parts = [float(part) for part in (minutes, seconds) if part]
    is_below = degrees.startswith("-")
    if max(parts, default=0) >= 60 or parts and "." in degrees or is_below and side in ("N", "E"):
        return None
    found = round(abs(float(degrees)) + sum(part / 60 ** n for n, part in enumerate(parts, 1)), 6)
    return -found if is_below or side in ("S", "W") else found


def filled(thing, *names):
    """[(label, value)] of those of these fields of a table that are filled in. Some values lead to the samples with the same."""
    said = []
    for name in names:
        value = getattr(thing, name)
        if value not in ("", None):
            if name in LEADS:
                parts = [part.strip() for part in value.split(";")] if LEADS[name] == "collector" else [value]   # each collector
                value = format_html_join("; ", "{}", ((to_list(part, **{LEADS[name]: part}),) for part in parts if part))
            said.append((str(thing._meta.get_field(name).verbose_name), value))
    return said


def of_event(event):
    """A collecting event: where, when, who and how."""
    said = [("Place", place_to_list(event)), ("Coordinates", coordinates(event.coordinates)), ("Collected", day(event.eventDate)),
            *filled(event, "verbatimEventDate", "recordedBy", "associatedCollectors", "samplingProtocol", "samplingEffort",
                    "trapType", "trapLure", "trapSubstrate", "fieldNotes", "geodeticDatum", "coordinateUncertaintyInMeters",
                    "verbatimCoordinates", "verbatimCoordinateSystem", "georeferenceProtocol", "georeferenceSources",
                    "georeferenceRemarks", "minimumElevationInMeters", "maximumElevationInMeters", "verbatimElevation")]
    return [(label, value) for label, value in said if value not in ("", None)]


def of_vial(vial, private, kept_at=""):
    """
    The vial's own fields; the lab notes, and from when it is public, only for who may see private samples. They also see `kept_at`: where it is, which
    its number can say as well (storage.py).
    """
    said = filled(vial, "fieldNumber", "associatedTaxa", "preparations", *([] if private else ["storageLocation"]))
    said += [(OURS["storageLocation"], kept_at)] if kept_at else []
    if vial.project:
        said.append(("Project", to_list(vial.project.name, project=vial.project_id)))
    # Nearly the same on every vial, and often the same twice: one line, each different text once
    owners = dict.fromkeys(filter(None, (vial.rightsHolder, vial.ownerInstitutionCode, vial.institutionCode, vial.collectionCode)))
    said += [("Owner", ", ".join(owners))] if owners else []
    if private:
        said += filled(vial, "labNotes")
        if vial.public_from and not vial.is_public:
            said.append(("Public from", f"{vial.public_from.day} {MONTHS[vial.public_from.month - 1]} {vial.public_from.year}"))
    return said


def of_beetle(sample, private):
    """What is said about one kind of beetle. "Related samples" names other records, which may be private ones."""
    current = sample.current
    said = filled(sample, "sex", "individualCount", "lifeStage")
    if current:
        given, ours = current.scientificName, current.taxon
        if given and ours and letters(given) not in (letters(ours.scientific_name),
                                                     letters(f"{ours.scientific_name} {ours.scientific_name_authority}")):
            said.append(("Name as given", given))
        said += filled(current, "identifiedBy")
        said += [("Identified on", day(current.dateIdentified))] if current.dateIdentified else []
        said += filled(current, "verbatimIdentification", "typeStatus", "identificationReferences", "identificationRemarks")
    said += filled(sample, "occurrenceRemarks", *(["associatedOccurrences"] if private else []))
    return said


def of_record(sample):
    """Who wrote a sample down."""
    said = filled(sample, "entered_by")
    if sample.entered_on:
        said.append(("Entered on", day(sample.entered_on.isoformat())))
    return said + [("Permanent ID", sample.occurrenceID)]


def of_row(values):
    """A row of the lab, as it came: [(the lab's field in words, the value)], in the lab's order."""
    values = {name: value for name, value in values.items() if value != ""}   # nothing to read
    said = [(label, values[name]) for name, label in FIELDS.items() if name in values]
    return said + [(name, value) for name, value in values.items() if name not in FIELDS]


def updates(found, pages=None):
    """What happened to a vial and its beetles, at the lab and here. `pages` has the addresses of the tables that somebody may open, {its id: the page}."""
    return [{"when": update.made_at, "at_the_lab": not update.is_here, "by": update.by_name,
             "kind": "Identified again" if "again" in update.values else update.get_kind_display(),
             "record": update.number if update.table not in (update.VIAL, update.STORAGE) else None, "values": _what_changed(update), "why": update.why,
             "page": pages.get(update.load_id) if pages else None}
            for update in found]


def in_ranges(numbers):
    """These numbers as [[from, to]], the lowest first: 41, 42 and 50 are [[41, 42], [50, 50]]."""
    ranges = []
    for number in sorted(numbers):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ranges


def of_ranges(ranges):
    """All the numbers in them."""
    return {number for low, high in ranges for number in range(low, high + 1)}


def ranges_in_words(ranges, most=10):
    """[[41, 42], [50, 60]]: "41, 42 and 50 to 60"."""
    some = [text for low, high in ranges for text in ([f"{low} to {high}"] if high > low + 1 else map(str, range(low, high + 1)))]
    return f"{', '.join(some[:most])} and others" if len(some) > most else get_text_list(some, "and")


def in_words(field, value):
    """A value of one of our fields, the way an update keeps it, as text; "" for what was not filled in."""
    if field == "public_from":
        return f"from {day(value)}" if value and value != "always" else "yes" if value else "no"
    if field in ("eventDate", "dateIdentified"):
        return day(value)
    if field == "taxon":   # without its species ID, which editing.readable writes behind the name
        return re.sub(r" \[[^\[\]]+\]$", "", value or "")
    return "" if value is None else str(value)


def is_only_the_species(values):
    """Whether an update has the name as given and the species, and the one is just the other, with or without its author."""
    return {"scientificName", "taxon"} <= values.keys() and all(
        re.fullmatch(re.escape(given or "") + r"(?: \(?[^\W\d_a-z].*)?", in_words("taxon", species))
        for given, species in zip(values["scientificName"], values["taxon"]))


def _what_changed(update):
    """
    [(what people call the field, what it was, what it became)], as text; "" for what was not filled in. Of what happened at the
    lab, that is as the lab wrote it.
    """
    labels, said, not_told = OF_A_PLACE if update.table == update.STORAGE else OURS if update.is_here else FIELDS, [], {"again", "name"}
    if update.is_here and is_only_the_species(update.values):
        not_told |= {"scientificName"}
    for name in sorted(update.values.keys() - not_told, key=[*labels, *update.values].index):   # the database does not keep them in order
        said.append((labels.get(name, name), *(in_words(name if update.is_here else "", value) for value in update.values[name])))
    return said
