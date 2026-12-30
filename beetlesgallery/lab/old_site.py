"""
For the lab's old site: everything that was added, updated or removed here and that it does not know about, as SQL for its database
(docs/samples.md, "The lab's old site"). After the switch day nobody enters samples there any more, but people can go on looking things
up. Until then they work there, and what somebody corrects here gets there this way.

What nobody has touched here is not in it. Of a sample that is in it, what the lab wrote stays the way the lab wrote it, as long
as it says the same as what is here. The file can be loaded more than once, and a new one has all that the earlier ones had, but for what
came back from the lab with a copy of its database.

Nothing that somebody does there is overwritten. What comes from here is marked there, and the lab's database knows when each sample was
edited last. What is newer there than what this file has stays as it is, also when that came from a newer file. At its end the file
lists what it left alone.
"""
import re
from itertools import islice

from django.db.models import Max, Prefetch, Q

from .at_the_lab import FIELDS, FROM_HERE, NAMES, RECORDS, SAME, Reader, lab_values, letters
from .darwin_core import name_of
from .editing import entered_here
from .loading import last_copy
from .locking import one_moment
from .models import Identification, Name, Update
from .names import RANKS, filled, words
from .rows import all_rows, rows_with
from .visible import read, with_everything

MARKS = {RECORDS: ("uffeID", "editedByUser", FROM_HERE), NAMES: ("taxonID", "taxonRemarks", "Added in the gallery")}   # of what comes from here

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

AT_ONCE = 500
A_TIME = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"   # of the lab. What else is in that column does not get into the SQL
HEAD = """\
-- What was added, updated or removed in the Bark and Ambrosia Beetle Gallery, for the lab's old site.
-- Made on {day}. It has private samples and lab notes in it: do not pass it on.
-- Make a backup of the lab's database first. Then: mysql --default-character-set=utf8mb4 <its name> < <this file>
-- It can be loaded more than once. Load the newest one: it has all that the lab does not have yet.
-- What somebody has added or edited there in the meantime stays that way, and samples of the lab that they deleted stay deleted.
-- It lists the numbers when it is done.
SET NAMES utf8mb4;
SET SESSION time_zone = '+00:00';
SET SESSION sql_mode = '';
SET SESSION foreign_key_checks = 0;
START TRANSACTION;
"""


def touched(samples):
    """
    Those of these samples that somebody has added, updated, moved, removed or put back here, as far as the lab does not know that: since
    its last copy came, and of what was there before, the ones that still said something else here then (merging.py).
    """
    copy = last_copy()
    here = Update.objects.filter(made_at__gt=copy.state_since) if copy else Update.objects.all()
    still = copy.report.get("edited", {}).get("differ", []) if copy else []
    return samples.filter(Q(pk__in=still) | Q(pk__in=here.filter(table=Update.BEETLE).values("number"))
                          | Q(vial__in=here.filter(table=Update.VIAL).values("number")))


# What the lab's tables should say

class SpeciesList:
    """
    The lab's species list, to say which row of it a sample belongs to. `added` is what is not in it yet, and who is one. Until the
    switch day nothing is added to it: the lab would go on counting from our numbers.
    """

    def __init__(self):
        self.can_be_added = entered_here()
        self.rows = {number: row for number, row, gone_since in all_rows(NAMES) if not gone_since}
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
        if not self.can_be_added:
            return None
        self.added.setdefault(said.name_id, []).append(said)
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
    earlier = [", ".join(filter(None, (one.scientificName, one.identifiedBy, one.dateIdentified))) for one in sample.earlier]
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
    return f"REPLACE('{text.replace(chr(92), other)}', '{other}', CHAR(92 USING utf8mb4))"


def is_ours(table, when=None):
    """Whether a row there comes from here, and nobody has touched it since `when`."""
    _, mark, ours = MARKS[table]
    return f"{mark} = '{ours}'" + (f" AND dateLastModified <= '{when}'" if when else "")


def add(table, number, when=None):
    """An empty row, when it is not there yet."""
    key, mark, ours = MARKS[table]
    return (f"INSERT IGNORE INTO {table} ({key}, {mark}, dateLastModified) VALUES ({number}, '{ours}', '{when}');\n" if when else
            f"INSERT IGNORE INTO {table} ({key}, {mark}) VALUES ({number}, '{ours}');\n")


def put(table, number, values, untouched):
    """What a row says, as long as it is still `untouched`. The columns that are not among the values stay as they are."""
    said = ", ".join(f"{column} = {sql(value)}" for column, value in values.items())
    return f"UPDATE {table} SET {said} WHERE {MARKS[table][0]} = {number} AND ({untouched});\n"


def in_pieces(some):
    return (some[start:start + AT_ONCE] for start in range(0, len(some), AT_ONCE))


def listed(numbers):
    return ", ".join(map(str, numbers))


def written(loaded, numbers, are="IN"):
    """That these samples are there as this file has written them, each with its own time. With `NOT IN`: that they are not."""
    with_its_time = ", ".join(f"({number}, '{loaded[number]}')" for number in numbers)
    return f"uffeID IN ({listed(numbers)}) AND (uffeID, dateLastModified) {are} ({with_its_time})"


def left_alone(loaded, expected, species):
    """
    For the end of the file: what it has not loaded. `loaded` is {the number of a sample: the time that the file gives it},
    `expected` are the samples that it does not add when they are not there, and `species` the ones that it adds to the lab's list.
    """
    if species:
        yield (f"SELECT taxonID AS `Not loaded, somebody has added or edited this species there` FROM {NAMES} "
               f"WHERE taxonID IN ({listed(species)}) AND COALESCE(taxonRemarks, '') <> '{MARKS[NAMES][2]}';\n")
    for some in in_pieces(sorted(loaded)):
        yield (f"SELECT uffeID AS `Not loaded, somebody has added or edited this sample there, or a newer file was loaded` FROM {RECORDS} "
               f"WHERE {written(loaded, some, 'NOT IN')};\n")
    for some in in_pieces(expected):
        those = " UNION ALL ".join(f"SELECT {number} AS number" for number in some)
        yield (f"SELECT number AS `Not loaded, somebody has deleted this sample there` FROM ({those}) AS expected "
               f"WHERE NOT EXISTS (SELECT 1 FROM {RECORDS} WHERE uffeID = number);\n")


def write(out, samples, *, day):
    """
    Write the file into `out`, for these samples (from visible_samples, with the removed ones), a few at a time. Says how many
    of them are in it.
    """
    with one_moment():
        copy = last_copy()
        as_of, species_list, loaded, expected, projects = copy and copy.report.get("newest"), SpeciesList(), {}, [], set()
        reader = Reader(lambda table: () if table == RECORDS else all_rows(table))
        last = {(table, number): at for table, number, at in   # when each beetle and each vial was updated last
                Update.objects.filter(table__in=Update.HERE).values_list("table", "number").annotate(at=Max("made_at"))}
        put_back = set(Update.objects.filter(table=Update.BEETLE, kind=Update.Kind.BACK).values_list("number", flat=True))
        earlier = Prefetch("identifications", Identification.objects.filter(is_current=False).order_by("pk"), to_attr="earlier")
        found = read(with_everything(touched(samples)).select_related("current__name").prefetch_related(earlier)
                     .order_by("pk").iterator(chunk_size=AT_ONCE))
        out.write(HEAD.format(day=day.isoformat()))
        while some := list(islice(found, AT_ONCE)):
            theirs = rows_with(RECORDS, [sample.pk for sample in some])
            for sample in some:
                row = theirs[sample.pk].values if sample.pk in theirs else None
                when = max(last[thing] for thing in ((Update.BEETLE, sample.pk), (Update.VIAL, sample.vial_id)) if thing in last)
                when = f"{when:%Y-%m-%d %H:%M:%S}"   # in UTC, like in the lab's copies
                if row and re.fullmatch(A_TIME, there := str(row.get("dateLastModified"))):   # the lab can have edited something else of it since
                    when = max(when, there)
                loaded[sample.pk], untouched = when, is_ours(RECORDS, when)
                if row and as_of:   # or it is the way it was in the last copy of the lab's database
                    untouched += f" OR dateLastModified <= {sql(as_of)}"
                if sample.gone_since:
                    out.write(f"DELETE FROM {RECORDS} WHERE uffeID = {sample.pk} AND ({untouched});\n")
                    continue
                if row is None or sample.pk in put_back:
                    out.write(add(RECORDS, sample.pk, when))
                else:   # one of theirs is there, unless somebody has deleted it
                    expected.append(sample.pk)
                record = record_of(sample, row, reader, species_list) | {"editedByUser": MARKS[RECORDS][2], "dateLastModified": when}
                out.write(put(RECORDS, sample.pk, {column: record.get(column) for column in FIELDS if column != "uffeID"}, untouched))
                project = record.get("uffeProject")
                if project and project != (row or {}).get("uffeProject"):   # somebody has chosen it here
                    projects.add(project[:64])   # there is no more room for it there

    for name in sorted(projects):
        out.write(f"INSERT INTO projects (projectName) SELECT {sql(name)} FROM (SELECT 1) AS one "
                  f"WHERE NOT EXISTS (SELECT 1 FROM projects WHERE projectName = {sql(name)});\n")
    for number, said in sorted(species_list.added.items()):
        out.write(add(NAMES, number) + put(NAMES, number, species_list.new_row(said[0]), is_ours(NAMES)))
        # When this number is another species there, the samples have the name, but not that number
        out.write(f"UPDATE {RECORDS} SET taxonID = NULL, dateLastModified = dateLastModified "
                  f"WHERE {written(loaded, sorted(one.sample_id for one in said))} "
                  f"AND NOT EXISTS (SELECT 1 FROM {NAMES} WHERE {NAMES}.taxonID = {number} AND {is_ours(NAMES)});\n")
    out.write("COMMIT;\n")
    out.writelines(left_alone(loaded, expected, sorted(species_list.added)))
    return len(loaded)
