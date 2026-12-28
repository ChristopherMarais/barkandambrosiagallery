"""
The lab's own database: what we take from it, and what that means here (docs/samples.md).

At the lab, one row of the table `resources` is one kind of beetle in one vial, and everything about the vial and the
collecting is written down again in each row. Reader turns such rows into our tables. lab_values() does the opposite, so that a
test can compare the two: nothing the lab has filled in may get lost without a word.
"""
import re
from collections import Counter, defaultdict
from datetime import timedelta
from itertools import takewhile
from typing import NamedTuple

from django.db import models
from django.utils import timezone

from .darwin_core import full_state, tidy_sex
from .models import LONG_AGO, Event, Identification, Sample, Vial, days_in

RECORDS, NAMES = "resources", "taxa"
FROM_HERE = "gallery"   # who has edited a row there last, when that came with a file from here (old_site.py)

# The fields of a record at the lab, in the lab's order, and what people call them
FIELDS = {
    "uffeID": "Record number", "uffeVialID": "Vial number", "uffePlateID": "Plate number", "uffeSlantID": "Slant number",
    "uffeFieldVial": "Field number", "storageOrCultureMedium": "Kept in", "uffeIsPublic": "Public",
    "uffeDaysUntilPublic": "Days until it is public", "dataOwner": "Owner of the data", "uffeLabNotes": "Lab notes",
    "uffeProject": "Project", "basisOfRecord": "Kind of record", "occurrenceID": "Permanent ID", "ownerInstitutionCode": "Owner",
    "datasetID": "Dataset ID", "institutionCode": "Institution", "collectionCode": "Collection",
    "scientificName": "Species", "taxonID": "Number in the lab's species list", "verbatimScientificName": "Name on the label",
    "identifiedBy": "Identified by", "identificationByID": "Identified by, user name", "dateIdentified": "Identified on",
    "identificationReferences": "Identified with", "identificationRemarks": "Remarks on the identification",
    "identificationQualifier": "How certain", "typeStatus": "Type status",
    "recordedBy": "Collected by", "recordedByID": "Collected by, user name", "associatedCollectors": "Collected with",
    "eventDate": "Collected on", "latestDateCollected": "Collected until", "verbatimEventDate": "Date as written",
    "substrate": "Substrate", "fieldNotes": "Field notes",
    "occurrenceRemarks": "Remarks", "associatedOccurrences": "Related samples", "associatedTaxa": "Host or other species",
    "dynamicProperties": "Other measurements", "verbatimAttributes": "Other properties as written", "lifeStage": "Life stage",
    "sex": "Sex", "individualCount": "Number of beetles",
    "samplingProtocol": "How it was collected", "samplingEffort": "Sampling effort",
    "locationID": "Location ID", "country": "Country", "stateProvince": "State or province", "county": "County",
    "locality": "Place", "decimalLatitude": "Latitude", "decimalLongitude": "Longitude", "geodeticDatum": "Datum",
    "coordinateUncertaintyInMeters": "Uncertainty (m)", "coordinatePrecision": "Precision", "locationRemarks": "Remarks on the place",
    "verbatimCoordinates": "Coordinates as written", "verbatimCoordinateSystem": "Coordinate system as written",
    "georeferencedBy": "Coordinates by", "georeferenceProtocol": "How the coordinates were found",
    "georeferenceSources": "Source of the coordinates", "georeferenceVerificationStatus": "Coordinates checked",
    "georeferenceRemarks": "Remarks on the coordinates", "minimumElevationInMeters": "Elevation (m)",
    "maximumElevationInMeters": "Highest elevation (m)", "verbatimElevation": "Elevation as written",
    "previousIdentifications": "Earlier names", "storageLocation": "Kept at", "modified": "Data changed on",
    "recordEnteredBy": "Entered by", "enteredByUser": "Entered by, user name", "editedByUser": "Last updated by, user name",
    "dateEntered": "Entered on", "dateLastModified": "Last updated on",
    "trapType": "Trap", "trapLure": "Lure", "trapSubstrate": "Liquid in the trap",
}


class Table(NamedTuple):
    label: str            # what its rows are
    number: str           # the column that says which row it is: never changes, and is never used again
    columns: list         # the others that we take
    left_out: tuple = ()  # and what we leave there on purpose


TABLES = {
    RECORDS: Table("samples", "uffeID", list(FIELDS)[1:]),
    NAMES: Table("names in the lab's species list", "taxonID", """
        scientificNameID acceptedNameUsageID parentNameUsageID originalNameUsageID nameAccordingToID namePublishedInID
        taxonConceptID scientificName acceptedNameUsage parentNameUsage originalNameUsage nameAccordingTo namePublishedIn
        namePublishedInYear higherClassification taxonKingdom taxonPhylum taxonClass taxonOrder taxonFamily taxonSubfamily
        taxonTribe taxonSubtribe taxonGenus taxonSubgenus uffeMorphospecies specificEpithet infraspecificEpithet taxonRank
        verbatimTaxonRank scientificNameAuthorship vernacularName nomenclaturalCode taxonomicStatus nomenclaturalStatus
        taxonRemarks""".split()),
    "projects": Table("projects", "projectID", ["projectName", "projectContributors", "projectNotes"]),
    "samplingProtocols": Table("ways of collecting", "protocolID", [
        "samplingProtocol", "samplingProtocolDescription", "samplingProtocolReference"]),
    "countries": Table("countries", "countryID", ["countryName", "countryOfficialName", "m49Code", "isoAlpha3Code"]),
    # Samples say who entered and identified them. The names are enough for that.
    "users": Table("people", "id", ["userID", "userFullName"], ("password", "email", "userAffiliations", "userNotes")),
    "uffePhotos": Table("photos", "uffePhotoID", """
        photoFileName datetimePhotoTaken photoIsPublic photoLicenceAgreement photoTitle photoDescription contributor userID
        uffeID uffeVialID uffePlateID verbatimScientificName taxonID additionalCredits institution notes""".split()),
}

# Where the fields of a record go. Most have the same name here. These have another one:
OTHER_NAMES = {"fieldNumber": "uffeFieldVial", "preparations": "storageOrCultureMedium", "rightsHolder": "dataOwner",
               "labNotes": "uffeLabNotes", "verbatimIdentification": "verbatimScientificName"}
# and these need a closer look, in Reader.read():
LOOKED_AT = {"uffeID", "uffeVialID", "uffeIsPublic", "uffeDaysUntilPublic", "dateEntered", "uffeProject", "eventDate",
             "latestDateCollected", "recordedBy", "recordedByID", "identifiedBy", "identificationByID", "recordEnteredBy",
             "enteredByUser", "dateIdentified", "scientificName", "taxonID", "basisOfRecord", "occurrenceID"}
# These say something about the row at the lab, not about the sample, and stay there (rows.py):
ONLY_THERE = {"editedByUser", "modified", "dateLastModified"}


def fields_of(model):
    """{our field: the lab's name for it}, of what is taken over as it is."""
    return {field.name: name for field in model._meta.concrete_fields
            if (name := OTHER_NAMES.get(field.name, field.name)) in FIELDS and name not in LOOKED_AT}


SAME = {name: labs for model in (Event, Vial, Sample, Identification) for name, labs in fields_of(model).items()}
NUMBERS = {field.name for model in (Event, Vial, Sample) for field in model._meta.concrete_fields
           if field.name in SAME and not isinstance(field, models.TextField)}
NO_PLACE = set(FIELDS) - set(SAME.values()) - LOOKED_AT - ONLY_THERE   # nobody at the lab had used these by 2022

# In these, capitals and spaces mean nothing: every record gets the most common way of writing.
WORDS = set("""
    storageOrCultureMedium dataOwner uffeProject ownerInstitutionCode institutionCode collectionCode scientificName identifiedBy
    typeStatus recordedBy associatedCollectors associatedTaxa lifeStage sex samplingProtocol samplingEffort country stateProvince
    county locality verbatimCoordinateSystem georeferenceProtocol georeferenceSources storageLocation recordEnteredBy trapType
    trapLure trapSubstrate""".split())
WHOLE_NUMBERS = {"uffeVialID", "uffeIsPublic", "uffeDaysUntilPublic", "taxonID"}   # columns of the lab, in any of its tables
PROJECT_NAMES = {"uffeProject", "projectName"}
LISTS = (("projects", "projectName", "uffeProject"), ("samplingProtocols", "samplingProtocol", "samplingProtocol"),
         ("countries", "countryName", "country"))   # for these, the lab has a list that says how it is written
NOT_RECORDED = {"not recorded", "not recroded", "not recored"}
NOTHING = {*NOT_RECORDED, "unknown", "n/a", "na", "?"}   # as a word; in a remark, "unknown" is a remark
LAB_DATE = re.compile(r"(\d{4})-(\d\d)-(\d\d)( [\d:.]+)?")
TOO_HIGH = 2 ** 31   # for a number of the lab: our tables hold those below it


def one_line(value):
    return "" if value is None else " ".join(repaired(str(value)).split())


def repaired(text):
    """
    The letters that some program took for others: "Müller", when it is written "MÃ¼ller". Before anything is cut off, because one of
    them can look like a space.
    """
    try:
        while not text.isascii() and re.search("[ÂÃâ]", text):   # it can have happened twice
            text = text.encode("cp1252").decode()
    except UnicodeError:   # these letters are meant
        pass
    return text


def tidy(value, is_words):
    """A value as a text, "" when it says nothing. `is_words`: line breaks and double spaces mean nothing in it either."""
    value = "" if value is None else repaired(re.sub(r"\r\n?", "\n", str(value))).strip()
    if is_words:
        value = one_line(value)
        return "" if value.casefold() in NOTHING else value
    return "" if value.casefold() in NOT_RECORDED or value.startswith("0000-00-00") else value


def letters(value):
    """
    What is left of a text without capitals and spaces. Only a space between two digits says something: "Plot 1 1" is not
    "Plot 11". The dot that casefold() leaves of a Turkish capital goes too: Istanbul with and without it is one place.
    """
    return re.sub(r"(?<!\d) | (?!\d)", "", one_line(value)).casefold().replace("\u0307", "")


def whole(value):
    """7, 7.0 and "7" are the same number: it depends on the program that made the file. What is no whole number stays as it is."""
    if isinstance(value, str) and (found := re.fullmatch(r"\s*(-?\d{1,18})(?:\.0*)?\s*", value)):
        return int(found[1])
    return int(value) if isinstance(value, float) and value.is_integer() else value


def vial_number(row):
    """The number on the vial of this record, or None."""
    number = row.get("uffeVialID")
    return number if type(number) is int and 0 < number < TOO_HIGH else None


def public_from(row):
    """
    The day from which a record is public, or None: it is not. The lab's rule: it is marked public, and the number of days after
    it was entered is over. Without the day it was entered that cannot be said, so then it is not.
    """
    if row.get("uffeIsPublic") != 1:
        return None
    if not (wait := row.get("uffeDaysUntilPublic")):
        return LONG_AGO
    entered = days_in(str(row.get("dateEntered"))[:10])
    try:
        return entered and entered[1] + timedelta(days=wait)
    except (TypeError, OverflowError):   # a word, or further away than the calendar goes
        return None


class Reader:
    """
    Reads the records of the lab, vial by vial: `vials` has the numbers of the records in each, by the number of the vial, and at
    the end the records without one, each by itself. On the way it writes down what a person should look at:
      odd        [the record, the field, what is odd about it]
      disagree   [the vial, the fields that are not the same in all of its records]
      no_place   {a field that somebody at the lab filled in, but that is not in our tables: in how many records}
    """

    def __init__(self, rows):
        """`rows(table)` gives all rows of a table of the lab, in the order of their numbers (rows.all_rows)."""
        self.odd, self.disagree, self.no_place = [], [], Counter()
        self.names = {number: one_line(row.get("scientificName")) for number, row, _ in rows(NAMES)}

        people = defaultdict(set)   # two people have the same user name there
        for _, row, _ in rows("users"):
            if name := one_line(row.get("userFullName")):
                people[one_line(row.get("userID")).casefold()].add(name)
        self.people = {user: " or ".join(sorted(names)) for user, names in people.items()}

        ways, vials = defaultdict(Counter), defaultdict(list)
        for number, row, _ in rows(RECORDS):
            vials[vial_number(row) or TOO_HIGH + number].append(number)
            for field in WORDS & row.keys():
                value = one_line(row[field])
                ways[field, letters(value)][value] += 1
        self.vials = [numbers for _, numbers in sorted(vials.items())]
        self.written = {what: counts.most_common(1)[0][0] for what, counts in ways.items()}
        self.projects = {}   # {the letters of a name: the project's fields}, first the lab's list and then what is not in it
        for table, column, field in LISTS:
            for _, row, _ in rows(table):
                if value := one_line(row.get(column)):
                    self.written[field, letters(value)] = value
                    if table == "projects" and value.casefold() not in NOTHING:
                        self.projects.setdefault(letters(value), {
                            "name": value, "people": self.text("projectContributors", row.get("projectContributors")),
                            "notes": self.text("projectNotes", row.get("projectNotes"))})
        for (field, name), value in self.written.items():
            if field == "uffeProject" and name and value.casefold() not in NOTHING:
                self.projects.setdefault(name, {"name": value, "people": "", "notes": ""})

    def look(self, number, field, what):
        self.odd.append([number, FIELDS[field], what if len(what) <= 300 else f"{what[:300]}..."])

    # One record

    def read(self, number, row):
        """What a record says, as {our field: value}, for all of our tables together."""
        said = {field: self.text(field, row.get(field)) for field in FIELDS}
        for field in NO_PLACE:
            if said[field]:
                self.no_place[FIELDS[field]] += 1
        if row.get("uffeDaysUntilPublic") and row.get("uffeIsPublic") != 1:
            self.no_place[f"{FIELDS['uffeDaysUntilPublic']} (not marked public, so it stays private)"] += 1
        public = public_from(row)
        if public is None and row.get("uffeIsPublic") not in (None, 0):
            self.look(number, "uffeIsPublic", "it cannot be said from which day, so it stays private")
        if row.get("taxonID") and row["taxonID"] not in self.names:
            self.look(number, "taxonID", f"{row['taxonID']} is not in that list")
        if letters(said["basisOfRecord"]) not in ("", "preservedspecimen"):
            self.look(number, "basisOfRecord", f"{said['basisOfRecord']}: here everything is a preserved specimen")
        if said["occurrenceID"] not in ("", Sample(pk=number).occurrenceID):
            self.look(number, "occurrenceID", f"{said['occurrenceID']} is not the ID that belongs to this number")

        if row.get("uffeVialID") is not None and not vial_number(row):
            self.look(number, "uffeVialID", f"{row['uffeVialID']} is not a vial number, so the sample is without a vial")

        ours = {name: self.number(number, labs, said[labs]) if name in NUMBERS else said[labs] for name, labs in SAME.items()}
        latitude, longitude = ours["decimalLatitude"], ours["decimalLongitude"]
        if (latitude is None) != (longitude is None) or latitude is not None and not (abs(latitude) <= 90 and abs(longitude) <= 180):
            self.look(number, "decimalLatitude", f"{latitude}, {longitude} is not a place on Earth, so it is left out")
            ours["decimalLatitude"] = ours["decimalLongitude"] = None
        ours["sex"] = tidy_sex(ours["sex"]) or ours["sex"]
        ours["stateProvince"] = full_state(ours["country"], ours["stateProvince"])
        entered = days_in(self.day(number, "dateEntered", said["dateEntered"]))
        return ours | {
            "number": vial_number(row),
            "project": letters(said["uffeProject"]),
            "public_from": public,
            "eventDate": self.collected(number, said),
            "recordedBy": said["recordedBy"] or self.person(said["recordedByID"]),
            "scientificName": said["scientificName"] or self.names.get(row.get("taxonID"), ""),
            "identifiedBy": said["identifiedBy"] or self.person(said["identificationByID"]),
            "dateIdentified": self.day(number, "dateIdentified", said["dateIdentified"]),
            "entered_by": said["recordEnteredBy"] or self.person(said["enteredByUser"]),
            "entered_on": entered and entered[0],
        }

    def text(self, field, value):
        value = tidy(value, field in WORDS)
        return self.written.get((field, letters(value)), value) if value and field in WORDS else value

    def number(self, number, field, value):
        if not value:
            return None
        try:
            found = float(value)
            if field.startswith("decimal"):
                return found
            if found == int(found) and abs(found) < 2 ** 31 and (found >= 0 or "Elevation" in field):
                return int(found)
        except (ValueError, OverflowError):   # a word, or infinite
            pass
        self.look(number, field, f"{value} is not a number that is possible here, so it is left out")
        return None

    def person(self, user):
        return self.people.get(user.casefold(), user)

    def day(self, number, field, value):
        """A date of the lab the ISO way. The lab writes 00 for what it does not know: 2017-06-00 is "2017-06"."""
        if not value:
            return ""
        found = LAB_DATE.fullmatch(value)
        when = "-".join(takewhile(int, found.groups()[:3])) if found else ""
        if not (days := days_in(when)):
            self.look(number, field, f"{value} is not a date, so it is left out")
            return ""
        if days[0] > timezone.now().date():
            self.look(number, field, f"{value} is in the future")
        if field != "dateEntered" and (found[4] or "").strip(" 0:."):
            self.look(number, field, f"{value}: only the day is kept")
        return when

    def collected(self, number, said):
        """The day of collecting, or from the first day to the last: "2017-06-14/2017-06-28"."""
        first, last = (self.day(number, field, said[field]) for field in ("eventDate", "latestDateCollected"))
        if last and not first:
            self.look(number, "latestDateCollected", f"there is no first day, so {last} is taken for the day")
            return last
        if not last or last == first:
            return first
        if days_in(last)[1] < days_in(first)[0]:
            self.look(number, "latestDateCollected", f"{last} is before {first}, so the two are turned round")
            first, last = last, first
        return f"{first}/{last}"

    # One vial

    def vial(self, rows):
        """
        What the rows of one vial say: {field of its event}, {field of the vial}, and for each row what is its own. The rows
        should all say the same about the vial. Where they do not, the first one that says something counts.
        """
        read = [self.read(row.number, row.values) for row in rows]
        count = [said for row, said in zip(rows, read) if not row.gone_since] or read
        together, differ = {}, []
        for field in OF_THE_VIAL:
            values = list(dict.fromkeys(said[field] for said in count if said[field] not in ("", None)))
            together[field] = values[0] if values else count[0][field]
            if len(values) > 1:
                differ.append(OF_THE_VIAL[field])
        days = {said["public_from"] for said in count}   # all of a vial is public, or nothing of it
        together["public_from"] = None if None in days else max(days)
        if len(days) == 2 and None in days:
            differ.append(FIELDS["uffeIsPublic"])
        if differ:
            self.disagree.append([together["number"], differ])
        return ({name: together[name] for name in OF_THE_EVENT}, {name: together[name] for name in OF_THE_VIAL if name not in OF_THE_EVENT},
                list(zip(rows, read)))


def labels(model, *looked_at):
    """{our field: what people call it}, of what a model gets from the lab."""
    return {name: str(model._meta.get_field(name).verbose_name) for name in (*fields_of(model), *looked_at)}


OF_THE_EVENT = labels(Event, "eventDate", "recordedBy")
OF_THE_VIAL = OF_THE_EVENT | labels(Vial, "number", "project", "public_from")
OF_THE_SAMPLE = labels(Sample, "entered_by", "entered_on")
OF_THE_NAME = labels(Identification, "scientificName", "identifiedBy", "dateIdentified")


# And back

def lab_date(when):
    """"2017-06" the way the lab writes it: 2017-06-00."""
    return when and (when + "-00-00")[:10]


def lab_values(sample):
    """The opposite of Reader: a sample as its row at the lab, {field: value}. What it does not fill in is "" or None."""
    vial, event, said = sample.vial, sample.vial.event, sample.current or Identification()
    row = {}
    for thing in (event, vial, sample, said):
        row |= {labs: getattr(thing, name) for name, labs in fields_of(type(thing)).items()}
    first, _, last = event.eventDate.partition("/")
    waits = vial.public_from and not vial.is_public and sample.entered_on
    return row | {
        "uffeID": sample.pk, "uffeVialID": vial.number, "uffeProject": vial.project.name if vial.project else "",
        "uffeIsPublic": int(vial.is_public), "uffeDaysUntilPublic": (vial.public_from - sample.entered_on).days if waits else 0,
        "basisOfRecord": "PreservedSpecimen", "occurrenceID": sample.occurrenceID,
        "eventDate": lab_date(first), "latestDateCollected": lab_date(last), "recordedBy": event.recordedBy,
        "scientificName": said.scientificName, "identifiedBy": said.identifiedBy, "dateIdentified": lab_date(said.dateIdentified),
        "recordEnteredBy": sample.entered_by, "dateEntered": sample.entered_on.isoformat() if sample.entered_on else "",
    }
