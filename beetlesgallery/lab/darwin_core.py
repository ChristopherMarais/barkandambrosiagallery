"""
The samples as a Darwin Core Archive, the form that GBIF, iDigBio and other collections read (docs/samples.md): a zip with
occurrence.txt (one line per sample), identification.txt (everything that was ever said about them), meta.xml, which says
what the columns are (https://dwc.tdwg.org/text/), and eml.xml, which says what the whole is.

Which samples go in is the caller's business (start at visible.visible_samples). What is written about them is listed here,
column by column, so that a new field does not leave the site by itself. Lab notes never do. In the archive of the public
samples nothing points to a private one, just as on the pages of the section.
"""
import io
import json
import math
import re
import unicodedata
import zipfile
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from itertools import product
from xml.sax.saxutils import escape, quoteattr

from beetlesgallery.beetles_app.game_taxa import is_placeholder_genus, is_placeholder_species

from .locking import one_moment
from .models import Identification, Sample
from .visible import read, with_everything

PUBLISHER = "Bark and Ambrosia Beetle Gallery"
TITLE = "Bark and ambrosia beetle samples"
PREFIX = "UFIFAS:UFFE"   # as in Sample.occurrenceID

DWC, DC = "http://rs.tdwg.org/dwc/terms/", "http://purl.org/dc/terms/"
FROM_DUBLIN_CORE = {"accessRights", "rightsHolder"}

CLASSIFICATION = ("kingdom", "phylum", "class", "order", "family", "subfamily", "tribe", "subtribe", "genus",
                  "specificEpithet", "infraspecificEpithet")
NAME = ("verbatimIdentification", "scientificName", "scientificNameAuthorship", "taxonRank", "nomenclaturalCode", "taxonID",
        *CLASSIFICATION)
DETERMINATION = ("typeStatus", "identifiedBy", "dateIdentified", "identificationReferences", "identificationRemarks")

# Fields that have the same name in our tables as in Darwin Core
OF_THE_EVENT = (
    "samplingProtocol", "samplingEffort", "eventDate", "verbatimEventDate", "fieldNotes", "country", "stateProvince", "county",
    "locality", "decimalLatitude", "decimalLongitude", "geodeticDatum", "coordinateUncertaintyInMeters", "verbatimCoordinates",
    "verbatimCoordinateSystem", "georeferenceProtocol", "georeferenceSources", "georeferenceRemarks",
    "minimumElevationInMeters", "maximumElevationInMeters", "verbatimElevation")
OF_THE_VIAL = ("fieldNumber", "associatedTaxa", "preparations", "rightsHolder", "ownerInstitutionCode", "institutionCode",
               "collectionCode")

OCCURRENCE = ("occurrenceID", "basisOfRecord", "catalogNumber", "otherCatalogNumbers", "eventID", "accessRights",
              "individualCount", "sex", "lifeStage", "occurrenceRemarks", "associatedOccurrences", *OF_THE_VIAL, "recordedBy",
              *OF_THE_EVENT, "countryCode", "year", "month", "day", "identificationID", *NAME, *DETERMINATION,
              "dynamicProperties")
# The first column of both files is the occurrence, which is what ties them together
IDENTIFICATION = ("occurrenceID", "identificationID", *NAME, *DETERMINATION)

# The lab writes "2 f, 1 m" and "1 adult, 6 larvae". In Darwin Core that is "female | male" and "adult | larva".
SEXES = {"f": "female", "female": "female", "females": "female", "m": "male", "male": "male", "males": "male"}
STAGES = {"adult": "adult", "adults": "adult", "mature": "adult", "teneral": "adult", "callow": "adult", "larva": "larva",
          "larvae": "larva", "pupa": "pupa", "pupae": "pupa", "egg": "egg", "eggs": "egg"}

# How people write countries, beside the names that come with the time zone database
OTHER_NAMES = {
    "AE": ["UAE"], "AS": ["American Samoa"], "BS": ["The Bahamas"], "BN": ["Brunei Darussalam"],
    "BO": ["Bolivia, Plurinational State of"], "BQ": ["Bonaire, Sint Eustatius and Saba"], "CC": ["Cocos Islands"],
    "CD": ["Democratic Republic of the Congo", "DR Congo", "DRC", "Congo-Kinshasa"],
    "CF": ["Central African Republic"],
    "CG": ["Republic of the Congo", "Congo-Brazzaville"], "CI": ["Ivory Coast"], "CV": ["Cabo Verde"], "CZ": ["Czechia"],
    "FK": ["Falkland Islands (Malvinas)"], "FM": ["Federated States of Micronesia"], "GM": ["The Gambia"],
    "GB": ["United Kingdom", "UK", "Great Britain", "England", "Scotland", "Wales", "Northern Ireland"],
    "IR": ["Islamic Republic of Iran"], "KP": ["North Korea"], "KR": ["South Korea", "Republic of Korea"],
    "LA": ["Lao", "Lao PDR", "Lao People's Democratic Republic"], "MF": ["Saint Martin"], "MK": ["Macedonia"],
    "MM": ["Myanmar", "Burma"], "PG": ["PNG"], "PS": ["State of Palestine"], "RE": ["La Reunion"], "RU": ["Russian Federation"],
    "SJ": ["Svalbard and Jan Mayen Islands"], "SX": ["Sint Maarten"], "SY": ["Syrian Arab Republic"],
    "SZ": ["Eswatini", "Swaziland"], "TC": ["Turks and Caicos Islands"], "TF": ["French Southern Territories"],
    "TL": ["Timor-Leste"], "TR": ["Turkiye"], "TW": ["Taiwan, Province of China", "Chinese Taipei"],
    "TZ": ["United Republic of Tanzania"], "US": ["USA", "U.S.A.", "US", "U.S.", "United States of America"],
    "VA": ["Holy See"], "VC": ["Saint Vincent and the Grenadines"], "VE": ["Bolivarian Republic of Venezuela"],
    "VG": ["British Virgin Islands"], "VI": ["US Virgin Islands"], "VN": ["Viet Nam"], "WF": ["Wallis and Futuna Islands"],
    "WS": ["Samoa"],
}
# Darwin Core wants the full name of a state. In these countries people often write it in short:
STATES = {code: dict(state.split(" ", 1) for state in states.split(", ")) for code, states in {
    "US": "AL Alabama, AK Alaska, AZ Arizona, AR Arkansas, CA California, CO Colorado, CT Connecticut, DE Delaware, "
          "DC District of Columbia, FL Florida, GA Georgia, HI Hawaii, ID Idaho, IL Illinois, IN Indiana, IA Iowa, KS Kansas, "
          "KY Kentucky, LA Louisiana, ME Maine, MD Maryland, MA Massachusetts, MI Michigan, MN Minnesota, MS Mississippi, "
          "MO Missouri, MT Montana, NE Nebraska, NV Nevada, NH New Hampshire, NJ New Jersey, NM New Mexico, NY New York, "
          "NC North Carolina, ND North Dakota, OH Ohio, OK Oklahoma, OR Oregon, PA Pennsylvania, PR Puerto Rico, "
          "RI Rhode Island, SC South Carolina, SD South Dakota, TN Tennessee, TX Texas, UT Utah, VT Vermont, VA Virginia, "
          "WA Washington, WV West Virginia, WI Wisconsin, WY Wyoming",
    "AU": "ACT Australian Capital Territory, NSW New South Wales, NT Northern Territory, QLD Queensland, SA South Australia, "
          "TAS Tasmania, VIC Victoria, WA Western Australia"}.items()}

BREAKS = re.compile(r"[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]+")   # everything that somebody takes for a new line or column


def _plain(name):
    """A country's name without accents, capitals, dots and the like."""
    name = unicodedata.normalize("NFKD", name.replace("&", " and ")).casefold()
    name = "".join(c for c in name if not unicodedata.combining(c) and c not in ".'’")
    return " ".join("st" if word == "saint" else word for word in re.findall(r"\w+", name))


@lru_cache(maxsize=1)
def _country_codes():
    listed = (resources.files("tzdata") / "zoneinfo" / "iso3166.tab").read_text(encoding="utf-8")
    codes = {_plain(name): code for code, name in
             (line.split("\t") for line in listed.splitlines() if line and not line.startswith("#"))}
    return codes | {_plain(name): code for code, names in OTHER_NAMES.items() for name in names}


def country_code(name):
    """The two letters of ISO 3166-1 for a country's name, or "" when we do not know it."""
    return _country_codes().get(_plain(name), "")


def full_state(country, state):
    """"Florida" for "FL" or "Fl." in the United States. Anything else stays as it is."""
    return STATES.get(country_code(country), {}).get(state.replace(".", "").upper(), state)


@lru_cache(maxsize=1)
def _time_zones():
    """{the two letters of a country: [(latitude, longitude)]} of the cities that its time zones are called after, in whole degrees."""
    listed = (resources.files("tzdata") / "zoneinfo" / "zone.tab").read_text(encoding="utf-8")
    zones = defaultdict(list)
    for code, latitude, longitude in re.findall(r"^([A-Z]{2})\t([+-]\d\d)\d+([+-]\d{3})", listed, re.MULTILINE):
        zones[code].append((int(latitude), int(longitude)))
    return zones


def degrees_apart(one, other):
    """How far two places, as (latitude, longitude), are from each other along the globe."""
    (north, east), (other_north, other_east) = (map(math.radians, place) for place in (one, other))
    return math.degrees(math.acos(max(-1, min(1, math.sin(north) * math.sin(other_north)
                                              + math.cos(north) * math.cos(other_north) * math.cos(east - other_east)))))


def degrees_away(country, place):
    """How far a place is from the nearest time zone of this country. None when we do not know the country."""
    return min((degrees_apart(place, zone) for zone in _time_zones().get(country_code(country), ())), default=None)


def counted(text):
    """
    [(how many, of what)], for each word and each sign in a text: "2 females, 1 m?" is ("2", "females"), ("", ","), ("1", "m"), ("", "?").
    One pattern for a number with its word would read a long row of digits again from each of them.
    """
    said, number = [], ""
    for digits, what in re.findall(r"(\d+)|([^\W\d_]+|\S)", text.casefold()):
        if what or number:   # two numbers after each other: the first is of nothing
            said.append((number, what))
        number = digits
    return [*said, (number, "")] if number else said


def sexes(text):
    """
    {"f": "2", "m": "1"} for "1m 2 females"; "" for a number that is not said. None when there is anything else in it: a doubt, a word
    that we do not know, the same sex twice, or a number that cannot be one.
    """
    said = sorted((SEXES.get(what, "")[:1], count) for count, what in counted(text) if count or what not in (*",;.&+", "and"))
    can_be = all(dict(said)) and len(dict(said)) == len(said) and max((len(count) for _, count in said), default=0) < 10
    return dict(said) if can_be else None


def how_many_of_each(text):
    """{"f": 2, "m": 1} for "2 f, 1 m". None when it does not say how many of each sex there are."""
    there = sexes(text)
    return {sex: int(count) for sex, count in there.items()} if there and "" not in there.values() else None


def tidy_sex(text):
    """"1m 2 females" as "2 f, 1 m", the way the lab writes it most of the time. "" when we cannot read all of it."""
    return ", ".join(f"{count} {sex}".strip() for sex, count in (sexes(text) or {}).items())


def share(text, count, taken, theirs=""):
    """
    When `taken` of these `count` beetles go somewhere else: (their sex, the sex of those that stay). `theirs` is what somebody says about
    the ones that go. None when that cannot be, or when somebody has to say it. What cannot be divided goes for both.
    """
    there, going = how_many_of_each(text), sexes(theirs)
    if there is None:
        return theirs or text, text
    if going is None:
        return None
    going = {sex: int(number or taken) for sex, number in going.items()}
    if not going and list(there.values()) == [count]:   # all are of one sex
        going = {sex: taken for sex in there}
    unknown, unknown_going = count - sum(there.values()), taken - sum(going.values())
    if not 0 <= unknown_going <= max(unknown, 0) or any(number > there.get(sex, 0) for sex, number in going.items()):
        return None
    staying = {sex: number - going.get(sex, 0) for sex, number in there.items()}
    return tuple(", ".join(f"{number} {sex}" for sex, number in some.items() if number) for some in (going, staying))


def ways_to_share(text, count, taken):
    """What the sex of those that go can be, for who has to say it: ["1 f", "1 m"]. Empty when they are many: then it is as fast to type."""
    there = sexes(text) or {}
    ways = product(range(taken, -1, -1), repeat=len(there)) if taken <= 3 else ()
    said = (", ".join(f"{number} {sex}" for number, sex in zip(way, there) if number) for way in ways if sum(way) == taken)
    return [sex for sex in said if share(text, count, taken, sex)]


def with_a_sex(text):
    """How many beetles "2 f, 1 m" is about."""
    return sum(int(count) for count, what in counted(text) if count and what in SEXES and len(count) < 10)


def in_standard_words(text, words):
    """
    The words for what is in the text; "2 f, 0 m" has only females. The text itself when there is anything else in it: a doubt,
    or a word we do not know.
    """
    said = [(count, what) for count, what in counted(text) if what != "and" and re.match(r"[^\W_]|\?", what)]
    if not said or not words.keys() >= {word for _, word in said}:
        return text
    return " | ".join(sorted({words[word] for count, word in said if count.strip("0") or not count}))


def when_parts(event_date):
    """year, month and day, each only when all of the time of collecting lies in it."""
    first, _, last = event_date.partition("/")
    parts = {}
    for name, one, other in zip(("year", "month", "day"), first.split("-"), (last or first).split("-")):
        if not one or one != other:
            break
        parts[name] = int(one)
    return parts


def everybody(first, others):
    """
    Who was there, the collector first, with " | " between them: that is how Darwin Core has it. The lab writes "Last, First"
    and puts ";" between people, so a comma does not part two of them.
    """
    names = (name.strip() for name in f"{first};{others}".split(";"))
    return " | ".join(dict.fromkeys(filter(None, names)))


def name_of(identification):
    """What one identification says the sample is: the accepted name of our list, or else the name as given."""
    taxon, given = identification.taxon, identification.scientificName
    said = {"verbatimIdentification": identification.verbatimIdentification or given}
    if taxon is None:   # not in our list (yet): we do not say where it belongs
        return said | {"scientificName": given}

    row = tuple((getattr(taxon, field) or "").strip() for field in ("subfamily", "tribe", "subtribe", "genus", "species"))
    subfamily, tribe, subtribe, genus, species = row
    if is_placeholder_genus(row):   # "Ipini sp. undetermined": the genus column holds the tribe
        genus = ""
    if is_placeholder_species(species):
        species = ""
    subspecies = (taxon.subspecies or "").strip() if species else ""
    for rank, name in (("subspecies", subspecies and f"{genus} {species} {subspecies}"),
                       ("species", species and f"{genus} {species}"), ("genus", genus), ("subtribe", subtribe),
                       ("tribe", tribe), ("subfamily", subfamily), ("family", "Curculionidae")):
        if name:
            break
    # A "sp. undetermined" row has its own name where the author would be
    author = (taxon.scientific_name_authority or "").strip() if rank in ("species", "subspecies") else ""
    return said | {
        "scientificName": f"{name} {author}".strip(), "scientificNameAuthorship": author, "taxonRank": rank,
        "nomenclaturalCode": "ICZN", "taxonID": taxon.valid_species_id,
        "kingdom": "Animalia", "phylum": "Arthropoda", "class": "Insecta", "order": "Coleoptera", "family": "Curculionidae",
        "subfamily": subfamily, "tribe": tribe, "subtribe": subtribe, "genus": genus, "specificEpithet": species,
        "infraspecificEpithet": subspecies,
    }


def said_in(identification):
    return ({"identificationID": f"{PREFIX}:Identification:{identification.pk}"} | name_of(identification)
            | {field: getattr(identification, field) for field in DETERMINATION})


def occurrence_of(sample, event_number, with_private):
    vial, event = sample.vial, sample.vial.event
    row = {
        "occurrenceID": sample.occurrenceID, "basisOfRecord": "PreservedSpecimen", "catalogNumber": sample.pk,
        "otherCatalogNumbers": f"Vial {vial.number}" if vial.number else "",
        "eventID": f"{PREFIX}:Event:{event_number}", "accessRights": "" if vial.is_public else "Not public",
        "individualCount": sample.individualCount or None,   # a count of 0 would say that the species was not there
        "sex": in_standard_words(sample.sex, SEXES), "lifeStage": in_standard_words(sample.lifeStage, STAGES),
        "occurrenceRemarks": sample.occurrenceRemarks,
        "associatedOccurrences": sample.associatedOccurrences if with_private else "",   # they can be private
        "recordedBy": everybody(event.recordedBy, event.associatedCollectors),
        "countryCode": country_code(event.country),
    }
    for thing, fields in ((vial, OF_THE_VIAL), (event, OF_THE_EVENT)):
        row |= {field: getattr(thing, field) for field in fields}
    row |= when_parts(event.eventDate)
    current = sample.current
    if current:
        row |= said_in(current)
    # What Darwin Core has no word for
    other = {"associatedCollectors": event.associatedCollectors, "trapType": event.trapType, "trapLure": event.trapLure,
             "trapSubstrate": event.trapSubstrate, "project": vial.project.name if vial.project else "",
             "storageLocation": vial.storageLocation}
    # With a name on the label and a name from our list, the name as it was given would be gone
    if current and current.scientificName not in (row["verbatimIdentification"], row["scientificName"]):
        other["nameAsGiven"] = current.scientificName
    for field in ("sex", "lifeStage"):   # it can say how many of each
        if row[field].casefold() != getattr(sample, field).casefold():
            other[f"{field}AsWritten"] = getattr(sample, field)
    other = {key: value for key, value in other.items() if value}
    row["dynamicProperties"] = json.dumps(other, ensure_ascii=False) if other else ""
    return row


def cell(value):
    if value is None:
        return ""
    if isinstance(value, float):
        return format(Decimal(repr(value)), "f")   # never 1e-05
    return BREAKS.sub(" ", str(value))


def _write(archive, file_name, columns, rows):
    """One tab-separated file into the zip, line by line. Says how many lines."""
    count = 0
    with io.TextIOWrapper(archive.open(file_name, "w"), encoding="utf-8", newline="\n") as out:
        print(*columns, sep="\t", file=out)
        for row in rows:
            print(*(cell(row.get(column)) for column in columns), sep="\t", file=out)
            count += 1
    return count


def _describe(tag, row_type, file_name, key, columns):
    """One file's part of meta.xml."""
    fields = "".join(
        f'\n    <field index="{n}" term={quoteattr((DC if column in FROM_DUBLIN_CORE else DWC) + column)}/>'
        for n, column in enumerate(columns) if n or tag == "core")
    return (f'  <{tag} encoding="UTF-8" fieldsTerminatedBy="\\t" linesTerminatedBy="\\n" fieldsEnclosedBy="" '
            f'ignoreHeaderLines="1" rowType="{DWC}{row_type}">\n    <files><location>{file_name}</location></files>\n'
            f'    <{key} index="0"/>{fields}\n  </{tag}>\n')


META = ('<?xml version="1.0" encoding="UTF-8"?>\n<archive xmlns="http://rs.tdwg.org/dwc/text/" metadata="eml.xml">\n'
        + _describe("core", "Occurrence", "occurrence.txt", "id", OCCURRENCE)
        + _describe("extension", "Identification", "identification.txt", "coreid", IDENTIFICATION)
        + "</archive>\n")


def eml(day, count, with_private, site):
    """The little that eml.xml has to say (https://eml.ecoinformatics.org/, as GBIF reads it)."""
    number = f"{count:,}".replace(",", " ")
    about = f"{number} sample{'' if count == 1 else 's'} of bark and ambrosia beetles, as of {day.isoformat()}."
    if with_private:
        about += " It has samples that are not public, marked so in accessRights. Do not pass it on."
    who = f"<organizationName>{PUBLISHER}</organizationName><onlineUrl>{escape(site)}</onlineUrl>"
    package = f"bark-and-ambrosia-beetle-samples/{'all' if with_private else 'public'}/{day.isoformat()}"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<eml:eml xmlns:eml="eml://ecoinformatics.org/eml-2.1.1" packageId="{package}" system={quoteattr(site)} scope="system" xml:lang="en">
  <dataset>
    <title>{TITLE}</title>
    <creator>{who}</creator>
    <metadataProvider>{who}</metadataProvider>
    <pubDate>{day.isoformat()}</pubDate>
    <language>en</language>
    <abstract><para>{about}</para></abstract>
    <contact>{who}</contact>
    <publisher>{who}</publisher>
  </dataset>
</eml:eml>
"""


def write_archive(out, samples, *, day, with_private, site):
    """
    Write the archive of these samples (from visible_samples, or narrowed from it) into the file `out`. It takes a few queries,
    whatever their number, and the rows go by one at a time. Says how many samples there are in it.
    """
    with one_moment():
        found = read(with_everything(samples).order_by("pk").iterator(chunk_size=2000))
        # An event is called after its first sample in the file: its own number can be the one of a private sample
        events = {}
        occurrences = (occurrence_of(sample, events.setdefault(sample.vial.event_id, sample.pk), with_private) for sample in found)
        identifications = (Identification.objects.filter(sample__in=samples.values("pk")).select_related("taxon")
                           .order_by("sample_id", "pk"))
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            count = _write(archive, "occurrence.txt", OCCURRENCE, occurrences)
            _write(archive, "identification.txt", IDENTIFICATION, (
                {"occurrenceID": Sample(pk=one.sample_id).occurrenceID} | said_in(one)   # no need to read the sample
                for one in identifications.iterator(chunk_size=2000)))
            archive.writestr("meta.xml", META)
            archive.writestr("eml.xml", eml(day, count, with_private, site))
    return count
