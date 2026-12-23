"""
How the lab's values are shown, for every page of the section, and the groups its fields come in.

The values stay in the database as the lab has them (models.py). Only here are they made readable: dates, user names,
species names, and which values count as "nothing there".
"""
import re

from .models import LAB_DATE, Person, Sample, Update, days_of

# Every field of a sample is in exactly one group (test_vial_page.py), in the order it is read: what was written on the
# label ("verbatim...") next to the value made from it.
GROUPS = (
    ("Which sample it is", (
        "uffeID", "uffeVialID", "uffePlateID", "uffeSlantID", "uffeFieldVial", "storageOrCultureMedium", "uffeIsPublic",
        "uffeDaysUntilPublic", "dataOwner", "uffeLabNotes", "uffeProject", "basisOfRecord", "occurrenceID",
        "ownerInstitutionCode", "datasetID", "institutionCode", "collectionCode")),
    ("What it is, and who says so", (
        "scientificName", "verbatimScientificName", "taxonID", "identifiedBy", "identificationByID", "dateIdentified",
        "identificationReferences", "identificationRemarks", "identificationQualifier", "typeStatus",
        "previousIdentifications")),
    ("Who collected it, and when", (
        "recordedBy", "recordedByID", "associatedCollectors", "eventDate", "latestDateCollected", "verbatimEventDate",
        "substrate", "fieldNotes")),
    ("The beetles", (
        "individualCount", "sex", "lifeStage", "occurrenceRemarks", "associatedOccurrences", "associatedTaxa",
        "dynamicProperties", "verbatimAttributes")),
    ("How it was collected", ("samplingProtocol", "samplingEffort", "trapType", "trapLure", "trapSubstrate")),
    ("Where", (
        "locationID", "country", "stateProvince", "county", "locality", "locationRemarks", "decimalLatitude",
        "decimalLongitude", "verbatimCoordinates", "geodeticDatum", "verbatimCoordinateSystem",
        "coordinateUncertaintyInMeters", "coordinatePrecision", "georeferencedBy", "georeferenceProtocol",
        "georeferenceSources", "georeferenceVerificationStatus", "georeferenceRemarks", "minimumElevationInMeters",
        "maximumElevationInMeters", "verbatimElevation", "storageLocation")),
    ("Record keeping", (
        "modified", "recordEnteredBy", "enteredByUser", "editedByUser", "dateEntered", "dateLastModified")),
)

# Only for people with "See private samples": the lab's notes, the public mark and the waiting days. "Related samples"
# too, because it names other records, which may be private ones.
PRIVATE_FIELDS = ("uffeLabNotes", "uffeIsPublic", "uffeDaysUntilPublic", "associatedOccurrences")

USER_FIELDS = ("identificationByID", "recordedByID", "enteredByUser", "editedByUser")
DATE_FIELDS = ("eventDate", "latestDateCollected", "dateIdentified", "dateEntered", "dateLastModified", "modified")

NOTHING = "not recorded"   # the lab writes this where it has nothing
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LONG_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")
ITALIC_RANKS = {"genus": 1, "species": 2, "subspecies": 3}   # how many words of the name are in italics
EPITHET = re.compile(r"[a-z][a-z-]*")
NOT_EPITHETS = ("sp", "spp", "cf", "nr", "aff")


def filled(value):
    """The value as text, or "" when there is nothing to read: not filled in, empty, or "not recorded"."""
    said = "" if value is None else str(value).strip()
    return "" if said.lower() == NOTHING else said


def day(value):
    """A date of the lab: "14 Jun 2017", "June 2017", "2017", or "" for no date. Other text stays as it is."""
    found = LAB_DATE.match(value or "")
    if not found:
        return filled(value)
    year, month, day_of_month = map(int, found.groups())
    if not year:
        return ""
    if days_of(value) is None:   # 30 February: show what is there
        return value
    if not month:
        return str(year)
    if not day_of_month:
        return f"{LONG_MONTHS[month - 1]} {year}"
    return f"{day_of_month} {MONTHS[month - 1]} {year}"


def moment(value):
    """A date of the lab with its time of day, when it has one."""
    said, time = day(value), (value or "")[11:16]
    return f"{said}, {time}" if said and time and time != "00:00" else said


def period(first, last):
    """From one date of the lab to another: "June 2017 to 3 Jul 2017". One date when they say the same."""
    ends = [value for value in (first, last) if day(value)]
    ends.sort(key=lambda value: days_of(value) or (days_of("9999-00-00")))
    return " to ".join(dict.fromkeys(day(value) for value in ends))


def people():
    """{user name: the person's name}. Where one user name belongs to two people: "A or B"."""
    found = {}
    for user, name in Person.objects.order_by("number").values_list("userID", "userFullName"):
        if filled(user) and filled(name):
            same = "".join(name.split()).lower()   # "Doe, Jane" and "doe,jane" are one person
            found.setdefault(user, {}).setdefault(same, name.strip())
    return {user: " or ".join(names.values()) for user, names in found.items()}


def person(user, names):
    """Who a user name is; the user name itself when nobody is known by it."""
    return names.get(user) or filled(user)


def value(field, raw, names):
    """One value of one field, readable. "" when the field is not filled in."""
    if raw is None or raw == "":
        return ""
    if field in USER_FIELDS:
        return person(raw, names)
    if field in DATE_FIELDS:
        return moment(raw) if field in ("modified", "dateLastModified") else day(raw)
    if field == "uffeIsPublic":
        return "Yes" if raw in (1, "1") else "No"
    if field == "taxonID" and raw in (0, "0"):   # no species
        return ""
    return str(raw)


def label(field):
    return Sample._meta.get_field(field).verbose_name


def species(sample):
    """The name of a sample as (the part in italics, the rest). Genus and species are italic, nothing else."""
    taxon = sample.taxon
    words = (filled(sample.scientificName) or filled(taxon and taxon.scientificName)).split()
    if not words:
        return "", ""
    rank = (taxon.taxonRank or "").lower() if taxon else None
    most = ITALIC_RANKS.get(rank, 0) if taxon else 3
    italic = 1 if most else 0
    while italic and italic < min(most, len(words)) and EPITHET.fullmatch(words[italic]) and words[italic] not in NOT_EPITHETS:
        italic += 1
    if not taxon and (italic < 2 or not words[0][:1].isupper()):   # not sure that it is a species: leave it upright
        italic = 0
    return " ".join(words[:italic]), " ".join(words[italic:])


def place(sample):
    """Place, county, state and country, as far as they are filled in."""
    parts = (filled(getattr(sample, field)) for field in ("locality", "county", "stateProvince", "country"))
    return ", ".join(dict.fromkeys(part for part in parts if part))


def when(sample):
    return period(sample.eventDate, sample.latestDateCollected)


def collector(sample, names):
    return filled(sample.recordedBy) or person(sample.recordedByID, names)


def identifier(sample, names):
    return filled(sample.identifiedBy) or person(sample.identificationByID, names)


def coordinates(sample):
    if sample.decimalLatitude is not None and sample.decimalLongitude is not None:
        return f"{sample.decimalLatitude}, {sample.decimalLongitude}"
    return filled(sample.verbatimCoordinates)


# What all beetles of a vial normally share: (label, how it is read from a sample)
SHARED = (
    ("Place", lambda s, names: place(s)),
    ("Collected", lambda s, names: when(s)),
    ("Collected by", collector),
    ("Collected with", lambda s, names: filled(s.associatedCollectors)),
    ("Host or other species", lambda s, names: filled(s.associatedTaxa)),
    ("How it was collected", lambda s, names: filled(s.samplingProtocol)),
    ("Trap", lambda s, names: filled(s.trapType)),
    ("Lure", lambda s, names: filled(s.trapLure)),
    ("Liquid in the trap", lambda s, names: filled(s.trapSubstrate)),
    ("Kept in", lambda s, names: filled(s.storageOrCultureMedium)),
    ("Kept at", lambda s, names: filled(s.storageLocation)),
    ("Field number", lambda s, names: filled(s.uffeFieldVial)),
    ("Field notes", lambda s, names: filled(s.fieldNotes)),
    ("Project", lambda s, names: filled(s.uffeProject)),
    ("Coordinates", lambda s, names: coordinates(s)),
)


def one_beetle(sample, names, private):
    """What is said about one kind of beetle in a vial."""
    said = [
        ("Sex", filled(sample.sex)),
        ("Number of beetles", filled(sample.individualCount)),
        ("Life stage", filled(sample.lifeStage)),
        ("Identified by", identifier(sample, names)),
        ("Identified on", day(sample.dateIdentified)),
        ("Type status", filled(sample.typeStatus)),
        ("Remarks", filled(sample.occurrenceRemarks)),
        ("Remarks on the identification", filled(sample.identificationRemarks)),
        ("Lab notes", filled(sample.uffeLabNotes) if private else ""),
    ]
    return [(title, text) for title, text in said if text]


def all_fields(sample, names, private):
    """Every filled-in field, in the groups above: [(group, [(label, value)])]."""
    groups = []
    for title, fields in GROUPS:
        rows = [(label(field), value(field, getattr(sample, field), names)) for field in fields
                if private or field not in PRIVATE_FIELDS]
        if rows := [(name, said) for name, said in rows if said]:
            groups.append((title, rows))
    return groups


def history(rows, names):
    """
    The updates of these samples, newest first, or nothing when they were only ever added. Only for people with "See
    private samples": a sample that is public now may have been private when it was updated.
    """
    updates = list(Update.objects.filter(table=Sample.LAB_TABLE, number__in=[sample.uffeID for sample in rows])
                   .order_by("-made_at", "-id"))
    if all(update.kind == Update.Kind.ADDED for update in updates):
        return []
    fields = set(Sample.lab_fields())
    return [{"when": update.made_at, "kind": update.get_kind_display(), "record": update.number,
             "values": [(label(field), value(field, was, names), value(field, became, names))
                        for field, (was, became) in update.values.items() if field in fields]}
            for update in updates]
