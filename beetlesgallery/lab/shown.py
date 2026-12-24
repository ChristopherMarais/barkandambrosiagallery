"""
How a sample is written on the pages of the section: dates, places, and which value has which label. And the other way round,
for who types a date or a place there. (Names of species: templatetags/lab_names.py.)

The tables hold the values already tidy (a text that is not filled in is "", a number or a day None). Here they are only made
readable.
"""
import re
from decimal import Decimal

from .at_the_lab import FIELDS, letters
from .models import Event, Identification, Sample, Vial, days_in

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LONG_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")

OURS = {field.name: str(field.verbose_name) for model in (Event, Vial, Sample, Identification) for field in model._meta.concrete_fields}
OURS |= {"coordinates": "Coordinates", "project": "Project", "public_from": "Public"}


def _one_day(part):
    pieces = [int(piece) for piece in part.split("-")]
    if len(pieces) == 3:
        return f"{pieces[2]} {MONTHS[pieces[1] - 1]} {pieces[0]}"
    return f"{LONG_MONTHS[pieces[1] - 1]} {pieces[0]}" if len(pieces) == 2 else str(pieces[0])


def day(when):
    """"14 Jun 2017", "June 2017", "2017", or from one to another. What is not a date stays as it is."""
    if not days_in(when):
        return when
    return " to ".join(dict.fromkeys(_one_day(part) for part in when.split("/")))


def read_day(text):
    """
    The opposite: the way eventDate has it. Also "June 14, 2017", "14 to 28 Jun 2017" and the ISO way, "2017-06-14". None when it
    is not a date. That goes for 6/7/2017 too: for some that is June, for others July.
    """
    parts = [_pieces(part) for part in re.split(r"\s+to\s+|\s*/\s*|\s+[-\u2013]\s+", " ".join(text.split()), maxsplit=1)]
    if None in parts:
        return None
    first, last = parts[0], parts[-1]
    if first[2] and not first[1]:   # "14 to 28 Jun 2017"
        first = (first[0], last[1], first[2])
    first = (first[0] or last[0], *first[1:])
    when = "/".join(dict.fromkeys("-".join(f"{piece:0{size}}" for piece, size in zip(part, (4, 2, 2)) if piece) for part in (first, last)))
    whole = all(year and (month or not day) for year, month, day in (first, last))
    return when if whole and days_in(when) else None


def _pieces(part):
    """The (year, month, day) in a part of a date, None for each that is not there; or None when it is something else."""
    if found := re.fullmatch(r"(\d{4})(?:-(\d\d)(?:-(\d\d))?)?", part):
        return tuple(piece and int(piece) for piece in found.groups())
    found = (re.fullmatch(r"(?P<day>\d{1,2})?(?: ?(?P<month>[a-z]{3,})\.?)?(?: (?P<year>\d{4}))?", part, re.IGNORECASE)
             or re.fullmatch(r"(?P<month>[a-z]{3,})\.? (?P<day>\d{1,2})(?:,? (?P<year>\d{4}))?", part, re.IGNORECASE))
    if not found:
        return None
    month = [n for n, name in enumerate(LONG_MONTHS, 1) if found["month"] and name.casefold().startswith(found["month"].casefold())]
    if found["month"] and not month:
        return None
    return (found["year"] and int(found["year"]), month[0] if month else None, found["day"] and int(found["day"]))


def place(event):
    """Place, county, state and country, as far as they are filled in."""
    return ", ".join(dict.fromkeys(filter(None, (event.locality, event.county, event.stateProvince, event.country))))


def coordinates(place):
    """A place on Earth, (latitude, longitude) or None, as text: "29.65, -82.32"."""
    return ", ".join(format(Decimal(repr(degrees)), "f") for degrees in place) if place else ""


def read_coordinates(text):
    """The opposite, also for "29.65 N, 82.32 W". None when it is not a place on Earth."""
    found = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)\s*°?\s*([NS])?\s*[,;\s]\s*([-+]?\d+(?:\.\d+)?)\s*°?\s*([EW])?", text.strip(), re.IGNORECASE)
    if not found:
        return None
    latitude, longitude = (-abs(float(degrees)) if side and side in "SWsw" else float(degrees)
                           for degrees, side in ((found[1], found[2]), (found[3], found[4])))
    return (latitude, longitude) if abs(latitude) <= 90 and abs(longitude) <= 180 else None


def filled(thing, *names):
    """[(label, value)] of those of these fields of a table that are filled in."""
    said = []
    for name in names:
        value = getattr(thing, name)
        if value not in ("", None):
            said.append((str(thing._meta.get_field(name).verbose_name), value))
    return said


def of_event(event):
    """A collecting event: where, when, who and how."""
    said = [("Place", place(event)), ("Coordinates", coordinates(event.coordinates)), ("Collected", day(event.eventDate)),
            *filled(event, "verbatimEventDate", "recordedBy", "associatedCollectors", "samplingProtocol", "samplingEffort",
                    "trapType", "trapLure", "trapSubstrate", "fieldNotes", "geodeticDatum", "coordinateUncertaintyInMeters",
                    "verbatimCoordinates", "verbatimCoordinateSystem", "georeferenceProtocol", "georeferenceSources",
                    "georeferenceRemarks", "minimumElevationInMeters", "maximumElevationInMeters", "verbatimElevation")]
    return [(label, value) for label, value in said if value not in ("", None)]


def of_vial(vial, private):
    """The vial's own fields; the lab notes, and from when it is public, only for who may see private samples."""
    said = filled(vial, "fieldNumber", "associatedTaxa", "preparations", "storageLocation")
    if vial.project:
        said.append(("Project", vial.project.name))
    said += filled(vial, "rightsHolder", "ownerInstitutionCode", "institutionCode", "collectionCode")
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


def updates(found):
    """
    What happened to a vial and its beetles, at the lab and here, or nothing when the lab only ever added its rows. What
    happened at the lab is in the lab's own words.
    """
    if all(update.load_id and update.kind == update.Kind.ADDED for update in found):
        return []
    return [{"when": update.made_at, "kind": update.get_kind_display(), "record": update.number if update.table != update.VIAL else None,
             "by": update.by, "at_the_lab": update.load_id is not None,
             "values": [_update_of(name, was, became) for name, (was, became) in update.values.items()]}
            for update in found]


def _update_of(name, was, became):
    """(What people call the field, what it was, what it became), as text; "" for what was not filled in."""
    if name == "public_from":
        was, became = (f"from {day(value)}" if value and value != "always" else "yes" if value else "no" for value in (was, became))
    elif name in ("eventDate", "dateIdentified"):
        was, became = (day(str(value or "")) for value in (was, became))
    return (OURS.get(name) or FIELDS.get(name, name), *("" if value is None else str(value) for value in (was, became)))
