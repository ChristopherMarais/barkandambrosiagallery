"""
How a sample is written on the pages of the section: dates, places, and which value has which label. (Names of species:
templatetags/lab_names.py.)

The tables hold the values already tidy (a text that is not filled in is "", a number or a day None). Here they are only made
readable.
"""
from .at_the_lab import FIELDS, letters
from .models import days_in

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LONG_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")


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


def place(event):
    """Place, county, state and country, as far as they are filled in."""
    return ", ".join(dict.fromkeys(filter(None, (event.locality, event.county, event.stateProvince, event.country))))


def coordinates(event):
    if event.decimalLatitude is None:
        return ""
    return f"{event.decimalLatitude}, {event.decimalLongitude}"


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
    said = [("Place", place(event)), ("Coordinates", coordinates(event)), ("Collected", day(event.eventDate)),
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
    """The updates of the lab's rows, or nothing when the rows were only ever added. In the lab's own words."""
    if all(update.kind == update.Kind.ADDED for update in found):
        return []
    return [{"when": update.made_at, "kind": update.get_kind_display(), "record": update.number,
             "values": [(FIELDS.get(name, name), was, became) for name, (was, became) in update.values.items()]}
            for update in found]
