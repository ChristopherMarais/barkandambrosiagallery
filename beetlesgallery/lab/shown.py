"""
How a sample is written on the pages of the section: dates, species names, places, and which value has which label.

The tables hold the values already tidy (a text that is not filled in is "", a number or a day None). Here they are only made
readable.
"""
from django.urls import reverse

from beetlesgallery.beetles_app.game_taxa import is_placeholder_species

from .at_the_lab import FIELDS
from .models import days_in

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LONG_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")
NOT_EPITHETS = ("sp", "spp", "cf", "nr", "aff")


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


def species(said, link=False):
    """
    What an identification (or None) says a sample is: {italic, rest, url, unlisted}. Genus and species are in italics,
    nothing else. A name that is not in our species list is shown as it was given, with `unlisted`. `link` adds the
    address of the species' page, for who may open it.
    """
    taxon = said and said.taxon
    if taxon is None:
        words = ((said.scientificName or said.verbatimIdentification) if said else "").split()
        italic = 0
        if len(words) > 1 and words[0].istitle():
            while italic < 1 or italic < min(3, len(words)) and words[italic].isalpha() and words[italic].islower() \
                    and words[italic] not in NOT_EPITHETS:
                italic += 1
        italic = italic if italic > 1 else 0   # not sure that it is a species: leave it upright
        return {"italic": " ".join(words[:italic]), "rest": " ".join(words[italic:]), "url": "", "unlisted": bool(words)}
    url = reverse("species_page", args=[taxon.valid_species_id]) if link else ""
    genus = taxon.genus or ""
    if is_placeholder_species(taxon.species):   # only known to the genus, or to a group above it
        if genus and genus not in (taxon.subfamily, taxon.tribe, taxon.subtribe):
            return {"italic": genus, "rest": taxon.species, "url": url, "unlisted": False}
        return {"italic": "", "rest": taxon.scientific_name, "url": url, "unlisted": False}
    name = " ".join(filter(None, (genus, taxon.species, taxon.subspecies)))
    return {"italic": name, "rest": taxon.scientific_name_authority or "", "url": url, "unlisted": False}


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


def of_beetle(sample, name, private):
    """What is said about one kind of beetle. "Related samples" names other records, which may be private ones."""
    current = sample.current
    said = filled(sample, "sex", "individualCount", "lifeStage")
    if current:
        given, ours = current.scientificName, f"{name['italic']} {name['rest']}".strip()
        if current.taxon and given and given not in (current.taxon.scientific_name, ours):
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
