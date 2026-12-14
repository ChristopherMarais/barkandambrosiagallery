"""
Changing many facts at once: a sheet (CSV) with the facts of a species or a whole group, to edit in a spreadsheet and
upload again.

Every row carries a short code for what the fact said when the sheet was made (the column "check"). Rows that still say the
same are skipped, so only the rows somebody changed count, and a row about a fact that was changed on the site since then is
refused rather than put back. The whole file is checked first. When it is right, its changes are kept as drafts
(KnowledgeEdit, with a KnowledgeUpload) for the editor to look at; applying them is accepting them all (knowledge_edits.py),
and the whole upload can be undone.
"""
import csv
import io
import re
from collections import Counter, defaultdict
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import knowledge_edits as edits
from .knowledge_load import RANKS, SECTIONS
from .knowledge_models import KnowledgeEdit, KnowledgeFact, KnowledgeUpload
from .knowledge_people import Refused
from .knowledge_words import ADD, ADDABLE, BOXES, SENTENCES, WRITTEN, Known, code, source_id_of
from .models import Synonym, Taxon

Kind, Status, S = KnowledgeEdit.Kind, KnowledgeEdit.Status, KnowledgeFact.Section
COLUMNS = ["action", "fact_id", "taxon_id", "taxon", "kind", "what", "how", "group", "sex", "source", "citation", "page", "note",
           "works", "statement", "check"]
PART = {"label": "what", "aspect": "how", "group": "group", "sex": "sex"}   # the column of each part of a fact
KINDS = {
    **{one.predicate: one.title for one in ADDABLE}, "recorded_on_plant": "Recorded on plant",
    "not_associated_with": "Not associated with", "has_character_value": "Morphology (number)",
    "has_comparison": "Morphology (comparison)", "smaller_than": "Smaller than", "larger_than": "Larger than",
    "similar_size_to": "Similar size to", "intercepted_in": "Intercepted in", "regulated_in": "Regulated in",
    "has_sequences": "DNA sequences", "has_reads_in": "DNA reads", "has_genome_assembly": "Genome",
}
MAX_BYTES = 30 * 1024 * 1024
MAX_CHANGES = 5000
SHOWN = 50   # so many problems are listed
CLEAR = "CLEAR"
REMOVE = ("remove", "delete")
WHOLE = "with the whole upload"   # the note on what the button for an upload undid, so that "Apply again" brings back only that
SAVE_AS = "The file could not be read. In Excel, please save it as “CSV UTF-8 (Comma delimited)”."


# --- writing a sheet -----------------------------------------------------------------------------------------------------

def cell(text):
    """Text people typed: a spreadsheet must not run it as a formula."""
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _read_cell(text):
    """A cell as it was before cell() and the spreadsheet."""
    text = " ".join((text or "").replace("\x00", "").split())
    return text[1:] if re.match(r"'[=+@-]", text) else text


def _check(fact, name):
    """The column "check": what the row said, so a change to any of its cells is noticed."""
    return code(edits.parts_of(fact), fact.subject, name, KINDS.get(fact.predicate, fact.predicate))


def sheet_rows(subjects):
    """The rows of a sheet, without the header; a few taxa at a time, so a large tribe does not fill the memory."""
    names = dict(Taxa().names)
    for start in range(0, len(subjects), 20):
        facts = edits.facts_of(subjects[start:start + 20])
        facts.sort(key=lambda f: (subjects.index(f.subject), f.section, -f.works, f.label))
        for f in facts:
            yield ["", f.pk, f.subject, names.get(f.subject, ""), KINDS.get(f.predicate, f.predicate), cell(f.label), cell(f.aspect),
                   cell(f.group), f.sex, "", "", "", "", f.works, cell(f.statement), _check(f, names.get(f.subject, ""))]


# --- which species or group a row is about -------------------------------------------------------------------------------

class Taxa:
    """The species list by id and by name, old names included."""

    def __init__(self):
        self.names, self._by_name, self._old = {}, {}, None
        rows = list(Taxon.objects.values_list("valid_species_id", "scientific_name", *RANKS))
        for n, rank in enumerate(RANKS, 2):   # from the subfamily down: a genus named like its tribe stands for "undetermined"
            for name in {row[n] for row in rows if row[n]}:
                self.names[f"{rank}:{name}"] = name
                self._by_name.setdefault(name.lower(), f"{rank}:{name}")
        for species_id, name, *_ in rows:
            subject = f"species:{species_id}"
            self.names[subject] = name or ""
            if name:   # None stands for a name that two species have
                there = self._by_name.get(name.lower(), "")
                self._by_name[name.lower()] = None if there is None or there.startswith("species:") else subject

    def named(self, name):
        """"ips typographus" -> "species:1733"; Refused when there is none, or more than one."""
        found = self._by_name.get(name.lower(), "")
        if found == "":
            if self._old is None:
                self._old = defaultdict(set)
                for old, species_id in Synonym.objects.values_list("described_scientific_name", "taxon__valid_species_id"):
                    self._old[(old or "").lower()].add(species_id)
            old = self._old.get(name.lower(), ())
            found = f"species:{next(iter(old))}" if len(old) == 1 else None if old else ""
        if found == "":
            raise Refused(f"“{name}” is not in the species list.")
        if found is None:
            raise Refused(f"“{name}” can be more than one species. Please fill in the taxon_id.")
        return found

    def find(self, taxon_id, name):
        if not taxon_id:
            if not name:
                raise Refused("Please fill in the species or group in the column taxon.")
            return self.named(name)
        if taxon_id not in self.names:
            raise Refused(f"There is no taxon_id “{taxon_id}” in the species list.")
        if name and name.lower() != self.names[taxon_id].lower() and self.named(name) != taxon_id:
            raise Refused(f"The taxon_id {taxon_id} is {self.names[taxon_id]}, not {name}.")
        return taxon_id


# --- reading a sheet -----------------------------------------------------------------------------------------------------

class Result:
    def __init__(self):
        self.rows = self.unchanged = 0
        self.edits, self.problems, self.warnings = [], [], []

    @property
    def listed(self):
        return sorted(self.problems)[:SHOWN]

    @property
    def more(self):
        return max(0, len(self.problems) - SHOWN)


def _rows_of(data):
    """(row number in the spreadsheet, {column: text}) for each row that is not empty."""
    try:
        text = data.decode("utf-8-sig")
        head = text.partition("\n")[0]
        lines = csv.reader(io.StringIO(text, newline=""), delimiter=max(",;\t", key=head.count))
        columns = [re.sub(r"\s+", "_", name.strip().lower()) for name in next(lines, [])]
        unknown = [name for name in columns if name and name not in COLUMNS]
        if unknown:
            raise Refused(f"There is no column called “{unknown[0]}”. Please keep the names of the columns as they are in the sheet.")
        if len(set(filter(None, columns))) < len([one for one in columns if one]):
            raise Refused("A column is in the file twice.")
        if "fact_id" not in columns and not {"kind", "what"} <= set(columns):
            raise Refused("The first row must have the names of the columns, as in the sheet you can download.")
        for number, cells in enumerate(lines, 2):
            row = {name: _read_cell(text) for name, text in zip(columns, cells) if name}
            if any(row.values()):
                yield number, row
    except (UnicodeDecodeError, csv.Error) as e:
        raise Refused(SAVE_AS) from e


def _untouched(row):
    """The row says what it said when the sheet was made, and asks for nothing."""
    return (row.get("check") and row.get("fact_id") and not any(row.get(c) for c in ("action", "source", "citation", "page", "note"))
            and all(c in row for c in (*PART.values(), "taxon_id", "taxon", "kind"))
            and code({part: row[c] for part, c in PART.items()}, row["taxon_id"], row["taxon"], row["kind"]) == row["check"])


def read(data, *, note="", source="", citation="", where=""):
    """Check a sheet. ``note`` is for rows without one of their own; ``source`` with ``citation`` and ``where`` for new facts
    without one. Refused when the file cannot be read at all; what is wrong with single rows is in Result.problems."""
    result, taxa = Result(), Taxa()
    asks, seen = defaultdict(list), {}
    for number, row in _rows_of(data):
        result.rows += 1
        if _untouched(row):
            result.unchanged += 1
            continue
        fact_id = row.get("fact_id", "")
        if fact_id and fact_id in seen:
            result.problems.append((number, f"This fact is in row {seen[fact_id]} too."))
            continue
        seen[fact_id] = number
        asks[fact_id].append((number, row))
    new = asks.pop("", [])
    by_taxon = defaultdict(list)   # what is asked about each species or group
    ids = list(asks)
    for start in range(0, len(ids), edits.CHUNK):
        subjects = dict(KnowledgeFact.objects.filter(pk__in=ids[start:start + edits.CHUNK]).values_list("fact_id", "subject"))
        for fact_id in ids[start:start + edits.CHUNK]:
            number, row = asks[fact_id][0]
            if fact_id in subjects:
                by_taxon[subjects[fact_id]].append((number, row))
            else:
                result.problems.append((number, f"There is no fact with the id “{fact_id}”. For a new fact, leave it empty."))
    for number, row in new:
        try:
            if row.get("action", "").lower() not in ("", "add", "new"):
                raise Refused("To remove or correct a fact, its fact_id is needed.")
            by_taxon[taxa.find(row.get("taxon_id", ""), row.get("taxon", ""))].append((number, row))
        except Refused as e:
            result.problems.append((number, str(e)))

    reading = SimpleNamespace(known=Known(), taxa=taxa, result=result, note=note, listed=None, rows={},
                              source={"source": source, "citation": citation, "where": where})
    every = [row for some in by_taxon.values() for _, row in some]
    reading.known.read_sources({source_id_of(row.get("source", ""), row.get("citation", "")) for row in every}
                               | {source_id_of(source, citation)})
    subjects = sorted(by_taxon)
    for start in range(0, len(subjects), 200):
        some = subjects[start:start + 200]
        facts = edits.put_on(KnowledgeFact.objects.filter(subject__in=some, in_release=True), keep_removed=True, subject__in=some)
        reading.listed = edits.listed(f for f in facts if not f.removed)
        facts = {f.pk: f for f in facts if not f.removed}
        # Removals first, then corrections, then new facts: so that one can make room for the other
        turns = sorted(((_turn(row), number, subject, row) for subject in some for number, row in by_taxon[subject]), key=lambda t: t[:2])
        while turns:
            later = []   # what another row is in the way of: that row may still make room
            for turn in turns:
                _, number, subject, row = turn
                try:
                    edit = _ask(reading, number, row, subject, facts.get(row.get("fact_id", "")))
                except edits.Twice as e:
                    later.append((turn, e))
                except Refused as e:
                    result.problems.append((number, str(e)))
                else:
                    if edit is None:
                        result.unchanged += 1
                    else:
                        result.edits.append(edit)
            if len(later) == len(turns):
                result.problems += [(turn[1], _twice(reading, e, new=turn[0] == 2)) for turn, e in later]
                break
            turns = [turn for turn, _ in later]
        if len(result.edits) > MAX_CHANGES:
            raise Refused(f"The file updates more than {MAX_CHANGES:,} facts. Please split it.")
    result.edits.sort(key=lambda e: [Kind.REMOVE, Kind.CORRECT, Kind.SOURCE, Kind.ADD].index(e.kind))
    return result


def _turn(row):
    return 2 if not row.get("fact_id") else 0 if row.get("action") else 1


def _twice(reading, e, new):
    other = reading.rows.get(e.key)
    if other is None:
        return str(e)
    return f"Row {other} says “{e.label}” too." + (" To give a second source, upload it after this file is applied." if new else "")


NUMBER = re.compile(r"\d+([.,]\d+)+")
DATE = re.compile(r"\d{1,2}[. /-]+[^\W\d]{3,9}\.?|[^\W\d]{3,9}\.?[ /-]\d{1,4}|\d{1,4}[./-]\d{1,2}[./-]\d{1,4}")


def _by_the_spreadsheet(said, text):
    """Where a comma is used for decimals, a spreadsheet reads 1.25 as 25 January and 1.250 as 1250, and saves that."""
    return NUMBER.fullmatch(said) and (DATE.fullmatch(text) or text == re.sub(r"[.,]", "", said))


def _ask(reading, number, row, subject, fact):
    """The edit that one row asks for, or None when it changes nothing."""
    name, listed = reading.taxa.names.get(subject, ""), reading.listed
    note = row.get("note", "")
    given = {"source": row.get("source", ""), "citation": row.get("citation", ""), "where": row.get("page", "")}
    common = {"name": name, "known": reading.known, "listed": listed}
    if not name:
        raise Refused("This species or group is no longer in the species list.")
    if not row.get("fact_id"):
        kind = _kind(row.get("kind", ""))
        typed = {part: "" if _clears(part, row.get(c)) else row.get(c, "") for part, c in PART.items()}
        for part, text in typed.items():
            if text and part not in BOXES[SECTIONS[kind]]:
                why = "the site fills it in" if part == "group" else f"it is not used for “{ADD[kind].title}”"
                reading.result.warnings.append((number, f"The cell “{PART[part]}” is left out: {why}."))
        if not (given["source"] or given["citation"]):
            given = {**reading.source, "where": given["where"] or reading.source["where"]}
        edit = edits.prepare(Kind.ADD, subject=subject, predicate=kind, typed=typed, note=note or reading.note, **given, **common)
        listed[(subject, edits.key(kind, edit.after))] += 1
        reading.rows[(subject, edits.key(kind, edit.after))] = number
        return edit

    if fact is None:
        raise Refused("This fact is no longer shown on the site.")
    if row.get("check") and row["check"] != _check(fact, name):
        raise Refused(f"This fact was changed after the sheet was made. It now says “{fact.label}”. Please download the sheet again.")
    if row.get("taxon_id", subject) not in ("", subject) or row.get("taxon", "").lower() not in ("", name.lower()):
        raise Refused("A fact cannot move to another species. Please remove it here and add it there.")
    if row.get("kind", "").lower() not in ("", KINDS.get(fact.predicate, "").lower(), fact.predicate):
        raise Refused("The kind of a fact cannot be changed. Please remove it and add a new one.")
    action = row.get("action", "").lower()
    if action in REMOVE:
        edit = edits.prepare(Kind.REMOVE, fact=fact, note=note or reading.note, **given, **common)
        listed[edits.key_of(fact)] -= 1
        return edit
    if action:
        raise Refused(f"The action can only be “remove” or empty, not “{row['action']}”.")

    typed, now = {}, edits.parts_of(fact)
    for part, column in PART.items():
        text, said = row.get(column), " ".join(now[part].split())
        if text is None or text == said:
            continue
        if text == "":
            reading.result.warnings.append((number, f"The empty cell “{column}” changes nothing. Write {CLEAR} to empty “{said}”."))
        elif _by_the_spreadsheet(said, text):
            reading.result.warnings.append((number, f"Your spreadsheet made “{text}” of “{said}”. The fact stays as it is."))
        elif part == "group" and fact.section != S.TRAITS:
            raise Refused("The group can only be changed for morphology. The site fills it in for other facts.")
        elif fact.predicate in SENTENCES and part not in BOXES[fact.section]:
            raise Refused(f"The cell “{column}” is not used for this kind of fact. Please leave it empty.")
        else:
            typed[part] = "" if _clears(part, text) else text
    if not typed and not given["source"] and not given["citation"]:
        if note:
            raise Refused("There is a note, but nothing was changed.")
        if given["where"]:
            raise Refused("There is a page, but no source.")
        return None
    before = edits.key_of(fact)
    edit = edits.prepare(Kind.CORRECT if typed else Kind.SOURCE, fact=fact, typed=typed, note=note or reading.note, **given, **common)
    if edit.kind == Kind.CORRECT:
        listed[before] -= 1
        listed[edits.key_of(fact, **edit.after)] += 1
        reading.rows[edits.key_of(fact, **edit.after)] = number
    return edit


def _clears(part, text):
    """CLEAR in any case, as in the other CSVs; only "clear" in the cell "what" can be what a beetle looks like."""
    return text == CLEAR if part == "label" else (text or "").upper() == CLEAR


def _kind(text):
    for one in ADDABLE:
        if text.lower() in (one.title.lower(), one.predicate):
            return one.predicate
    if text.lower() in {KINDS.get(one, "").lower() for one in SENTENCES if one not in ADD}:
        raise Refused(f"“{text}” cannot be added. The kinds are: {_KINDS}.")
    raise Refused(f"There is no kind “{text}”. The kinds are: {_KINDS}." if text else f"Please fill in the kind: {_KINDS}.")


_KINDS = ", ".join(one.title for one in ADDABLE)


# --- keeping, applying and undoing an upload -----------------------------------------------------------------------------

@transaction.atomic
def keep_draft(result, user, filename):
    """Keep what a sheet asks for, to look at before it is applied. Nothing on the pages changes. It takes the place of this
    person's earlier draft; one that is being applied right now is waited for, and stays."""
    list(get_user_model().objects.select_for_update(no_key=True).filter(pk=user.pk).values_list("pk"))   # one at a time
    old = KnowledgeUpload.objects.select_for_update().filter(user=user, applied_at=None)
    _forget(list(old.values_list("pk", flat=True)))
    upload = KnowledgeUpload.objects.create(user=user, filename=filename[:200], rows=result.rows, unchanged=result.unchanged,
                                            warnings=[f"Row {n}: {text}" for n, text in sorted(set(result.warnings))[:SHOWN]])
    for edit in result.edits:
        edit.user, edit.upload, edit.status = user, upload, Status.DRAFT
    KnowledgeEdit.objects.bulk_create(result.edits, batch_size=edits.CHUNK)
    return upload


def _forget(ids):
    """Only for uploads that are locked and not applied: deleting looks up the edits first and deletes them by id."""
    KnowledgeEdit.objects.filter(upload__in=ids, status=Status.DRAFT).delete()
    KnowledgeUpload.objects.filter(pk__in=ids).delete()


def _locked(upload):
    """One click at a time: a second one waits, and then finds the work done."""
    found = KnowledgeUpload.objects.select_for_update().filter(pk=upload.pk).first()
    if found is None:
        raise Refused("This upload was cancelled.")
    return found


def _edits(upload, **which):
    return list(upload.edits.filter(**which).select_related("fact").order_by("pk"))


UNDONE = {"status": Status.UNDONE, "decision_note": WHOLE}


@transaction.atomic
def apply(upload, editor):
    """Put the changes of an upload on the pages, or put them back after it was undone (not those undone one by one). What no
    longer fits is declined, with the reason. Returns (how many were applied, how many not)."""
    upload = _locked(upload)
    drafts = upload.applied_at is None
    some = _edits(upload, status=Status.DRAFT) if drafts else _edits(upload, **UNDONE)
    refused = edits.accept(some, editor)
    if drafts:
        for why in {why for _, why in refused}:
            edits.set_aside([edit for edit, reason in refused if reason == why], editor, why)
        upload.applied_at, upload.applied_by = timezone.now(), editor
        upload.save(update_fields=["applied_at", "applied_by"])
    return len(some) - len(refused), len(refused)


@transaction.atomic
def undo(upload, editor):
    some = _edits(_locked(upload), status=Status.ACCEPTED)
    refused = edits.undo(some, editor, WHOLE)
    return len(some) - len(refused), len(refused)


@transaction.atomic
def cancel(upload):
    if _locked(upload).applied_at:
        raise Refused("This upload was applied already. You can undo it here.")
    _forget([upload.pk])


def counts(upload):
    """{"correct": 12, ...}, {"accepted": 12, ...}, and how many "Apply again" would bring back"""
    kinds, statuses, again = Counter(), Counter(), 0
    for kind, status, note in upload.edits.values_list("kind", "status", "decision_note"):
        kinds[kind] += 1
        statuses[status] += 1
        again += status == Status.UNDONE and note == WHOLE
    return kinds, statuses, again


assert set(PART) == set(WRITTEN)
