"""
For the lab's old site: everything that was added, updated or removed here since the switch day, as SQL for its database
(docs/samples.md, "The lab's old site"). Nobody enters samples there any more, but people can go on looking things up.

What nobody has touched here is not in it. Of a sample that is in it, what the lab wrote stays the way the lab wrote it, as long
as it says the same as what is here. The file can be loaded more than once, and a new one has all that the earlier ones had.

Should somebody go on working there, nothing of that is overwritten. What comes from here is marked there, and the lab's
database knows when each sample was edited last. The file lists what it left alone at its end.
"""
from django.db import connection, transaction
from django.db.models import Q

from .at_the_lab import FIELDS, NAMES, RECORDS, SAME, Reader, lab_values, letters
from .darwin_core import name_of
from .loading import samples_here
from .models import Identification, Name, Row, Update
from .names import RANKS, filled, words
from .visible import read, with_everything

MARKS = {RECORDS: ("uffeID", "editedByUser", "gallery"), NAMES: ("taxonID", "taxonRemarks", "Added in the gallery")}   # of what comes from here

# The columns at the lab that belong to a field of ours. For the other fields it is just one (SAME)
COLUMNS = {"number": ("uffeVialID",), "project": ("uffeProject",), "public_from": ("uffeIsPublic", "uffeDaysUntilPublic"),
           "eventDate": ("eventDate", "latestDateCollected"), "recordedBy": ("recordedBy", "recordedByID"),
           "scientificName": ("scientificName", "taxonID"), "identifiedBy": ("identifiedBy", "identificationByID"),
           "dateIdentified": ("dateIdentified",), "entered_by": ("recordEnteredBy", "enteredByUser"), "entered_on": ("dateEntered",)}
# What Darwin Core says about a species, in the columns of the lab's species list
CLASSIFICATION = {"taxonKingdom": "kingdom", "taxonPhylum": "phylum", "taxonClass": "class", "taxonOrder": "order", "taxonFamily": "family",
                  "taxonSubfamily": "subfamily", "taxonTribe": "tribe", "taxonSubtribe": "subtribe", "taxonGenus": "genus",
                  "specificEpithet": "specificEpithet", "infraspecificEpithet": "infraspecificEpithet", "taxonRank": "taxonRank",
                  "scientificNameAuthorship": "scientificNameAuthorship", "nomenclaturalCode": "nomenclaturalCode"}

HEAD = """\
-- What was added, updated or removed in the Bark and Ambrosia Beetle Gallery since {since}, for the lab's old site.
-- Made on {day}. It has private samples and lab notes in it: do not pass it on.
-- Make a backup of the lab's database first. Then: mysql --default-character-set=utf8mb4 <its name> < <this file>
-- It can be loaded more than once, and a new file has all that the earlier ones had.
-- Samples that somebody has added or edited there in the meantime stay as they are. It lists their numbers when it is done.
SET NAMES utf8mb4;
SET SESSION time_zone = '+00:00';
SET SESSION sql_mode = '';
SET SESSION foreign_key_checks = 0;
START TRANSACTION;
"""


def touched(samples):
    """Those of these samples that somebody has added, updated, moved, removed or put back here."""
    here = Update.objects.filter(load=None)
    return samples.filter(Q(pk__in=here.filter(table=Update.BEETLE).values("number"))
                          | Q(vial__in=here.filter(table=Update.VIAL).values("number")))


# What the lab's tables should say

class SpeciesList:
    """The lab's species list, to say which row of it a sample belongs to. `added` is what has to be put there first."""

    def __init__(self):
        self.rows = dict(Row.objects.filter(table=NAMES, gone_since=None).values_list("number", "values"))
        self.genera, self.of_ours, self.added = {}, {}, {}
        for number, row in sorted(self.rows.items(), reverse=True):   # of several the first one counts
            if filled(row, "taxonRank").lower() == "genus" and (genus := words(filled(row, "scientificName"))[:1]):
                self.genera[genus[0].lower()] = number
        for name in Name.objects.filter(pk__in=self.rows).exclude(taxon=None).order_by("-pk"):
            is_group = filled(self.rows[name.pk], "taxonRank").lower() in RANKS   # "Xyleborus", not "Xyleborus sp_12"
            if name.found == Name.Found.SAME or name.found == Name.Found.GROUP and is_group:
                self.of_ours[name.taxon_id] = name.pk

    def number(self, said):
        """The lab's number for what an identification says."""
        if said.name_id is None or said.name_id in self.rows:
            return said.name_id
        if said.taxon_id in self.of_ours:   # the lab has it too, written another way
            return self.of_ours[said.taxon_id]
        self.added[said.name_id] = said
        return said.name_id

    def new_row(self, said):
        about = name_of(said)
        parent = self.genera.get(about.get("genus", "").lower())
        return {labs: about.get(ours) for labs, ours in CLASSIFICATION.items()} | {
            "scientificName": said.name.name, "parentNameUsageID": parent, "parentNameUsage": parent and self.rows[parent]["scientificName"]}


def record_of(sample, row, reader, species_list):
    """A sample as a record of the lab, {column: value}. `row` is what the lab itself has written, when it is one of theirs."""
    vial, said = sample.vial, sample.current or Identification()
    ours = lab_values(sample) | {"taxonID": species_list.number(said)}
    if row is None:
        record = ours
    else:
        here = {field.name: getattr(thing, field.attname) for thing in (vial.event, vial, sample, said) for field in thing._meta.concrete_fields}
        here["project"] = letters(vial.project.name) if vial.project else ""
        different = [field for field, value in reader.read(sample.pk, row).items() if value != here[field]]
        record = row | {column: ours.get(column) for field in different for column in COLUMNS.get(field) or (SAME[field],)}
    earlier = [", ".join(filter(None, (one.scientificName, one.identifiedBy, one.dateIdentified)))
               for one in sample.identifications.all() if not one.is_current]
    if earlier:
        record["previousIdentifications"] = " | ".join(filter(None, (record.get("previousIdentifications"), *earlier)))
    return record


# As SQL

def sql(value):
    """
    A value. Some databases read a backslash as the start of something, and others do not, so there is none in the file,
    whatever somebody has typed.
    """
    if value in (None, ""):
        return "NULL"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value).replace("'", "''")
    if "\\" not in text:
        return f"'{text}'"
    other = next(letter for letter in map(chr, range(0xe000, 0xf900)) if letter not in text)   # these letters mean nothing
    return f"REPLACE('{text.replace(chr(92), other)}', '{other}', CHAR(92))"


def these(table, numbers, as_of=None):
    """
    The rows with these numbers that nobody else has touched there: they come from here. One that is the lab's own can also be
    the way it was in the last copy of the lab's database, which goes up to `as_of`.
    """
    key, mark, ours = MARKS[table]
    untouched = f"({mark} = '{ours}' OR dateLastModified <= '{as_of}')" if as_of else f"{mark} = '{ours}'"
    return f"{key} IN ({', '.join(map(str, numbers))}) AND {untouched}"


def put(table, number, values, as_of=None):
    """What a row says. The columns that are not among the values stay as they are."""
    key, mark, ours = MARKS[table]
    said = ", ".join(f"{column} = {sql(value)}" for column, value in values.items())
    return (f"INSERT IGNORE INTO {table} ({key}, {mark}) VALUES ({number}, '{ours}');\n"   # when it is not there (any more)
            f"UPDATE {table} SET {said} WHERE {these(table, [number], as_of)};\n")


def take_out(numbers, as_of=None):
    return f"DELETE FROM {RECORDS} WHERE {these(RECORDS, numbers, as_of)};\n" if numbers else ""


def list_the_others(table, numbers, what):
    """For the end of the file: which ones it has left alone, because somebody has added or edited them there."""
    key, mark, ours = MARKS[table]
    return (f"SELECT {key} AS `Not loaded, somebody has added or edited this {what} there` FROM {table} "
            f"WHERE {key} IN ({', '.join(map(str, numbers))}) AND COALESCE({mark}, '') <> '{ours}';\n") if numbers else ""


def write(out, samples, *, since, day):
    """
    Write the file into `out`, for these samples (from visible_samples, with the removed ones). Says how many of them somebody
    has touched here since the switch day.
    """
    outermost = not connection.in_atomic_block
    with transaction.atomic():
        if outermost:   # all of it from the same moment
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        samples, as_of = touched(samples), samples_here()["newest"]
        species_list = SpeciesList()
        reader = Reader(lambda table: () if table == RECORDS else Row.objects.filter(table=table).values_list("number", "values"))
        theirs = dict(Row.objects.filter(table=RECORDS, number__in=samples.values("pk")).values_list("number", "values"))
        last = dict(((table, number), made_at) for table, number, made_at in   # when each beetle or vial was updated last
                    Update.objects.filter(load=None).order_by("made_at").values_list("table", "number", "made_at"))
        records, projects, removed = {}, set(), []
        for sample in read(with_everything(samples).select_related("current__name").prefetch_related("identifications").order_by("pk")):
            if sample.gone_since:
                removed.append(sample.pk)
                continue
            when = max(last[thing] for thing in ((Update.BEETLE, sample.pk), (Update.VIAL, sample.vial_id)) if thing in last)
            records[sample.pk] = record_of(sample, theirs.get(sample.pk), reader, species_list) | {
                "editedByUser": MARKS[RECORDS][2], "dateLastModified": f"{when:%Y-%m-%d %H:%M:%S}"}   # in UTC, like in the lab's copies
            if (project := sample.vial.project) and letters(project.name) not in reader.projects:
                projects.add(project.name)

    out.write(HEAD.format(since=since.isoformat(), day=day.isoformat()))
    for name in sorted({name[:64] for name in projects}):   # there is no more room for it there
        out.write(f"INSERT INTO projects (projectName) SELECT {sql(name)} FROM (SELECT 1) AS one "
                  f"WHERE NOT EXISTS (SELECT 1 FROM projects WHERE projectName = {sql(name)});\n")
    for number, said in sorted(species_list.added.items()):
        out.write(put(NAMES, number, species_list.new_row(said)))
    for number, record in records.items():
        out.write(put(RECORDS, number, {column: record.get(column) for column in FIELDS if column != "uffeID"}, number in theirs and as_of))
    out.write(take_out([number for number in removed if number in theirs], as_of))
    out.write(take_out([number for number in removed if number not in theirs]))
    out.write("COMMIT;\n")
    out.write(list_the_others(NAMES, sorted(species_list.added), "species"))
    out.write(list_the_others(RECORDS, sorted([*records, *removed]), "sample"))
    return len(records) + len(removed)
