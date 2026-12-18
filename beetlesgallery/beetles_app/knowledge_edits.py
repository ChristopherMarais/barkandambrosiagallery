"""
Changing the facts: a correction, another source, a removal or a new fact. What an editor writes is accepted at once, in
any group. Anybody else's waits, in a group that is open, until an editor accepts or declines it; the pages themselves
only let editors write (knowledge_edit_views.py).

The release's own rows never change. Accepted edits are put on top of them when a page is made (put_on, one small query),
so each can be undone. Functions here take many edits at a time: accepting a file of a thousand is as many queries as
accepting one. The short box at the top of a page is worked out once and kept, so it is redone for the taxa that changed.
"""
import logging
from collections import Counter, defaultdict
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from .knowledge_glance import LOOKS_ORDER, Glances
from .knowledge_shared import COLUMNS, KINDS, NEGATIVE_PREDICATES, TRAIT, Shared, is_placeholder_name
from .knowledge_load import RANKS, SECTIONS
from .knowledge_models import (
    KnowledgeComment, KnowledgeConflict, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeSource, KnowledgeTaxon,
    KnowledgeVote, TaxonEditLock,
)
from .knowledge_people import Refused, can_edit_section, is_editor, opened, shown_name
from .knowledge_words import (BOXES, PARTS, SENTENCES, SEXES, WRITTEN, Known, clean, code, key, read_source, sentence, tidy_text,
                              year_of)
from .models import Taxon

Kind, Status, Again, S = KnowledgeEdit.Kind, KnowledgeEdit.Status, KnowledgeEdit.Again, KnowledgeFact.Section
LIVE = (Status.ACCEPTED, Status.TAKEN)   # what counts: TAKEN is accepted too, only the release now says the same
EDITS_PER_HOUR = 30
LONGEST_NOTE = 2000
CHUNK = 500
logger = logging.getLogger(__name__)


# --- putting accepted edits on the facts ---------------------------------------------------------------------------------

def parts_of(fact):
    return {one: getattr(fact, one) for one in PARTS}


def code_of(fact):
    """Short code for what a fact says. Forms and sheets carry it, to see whether the fact was changed in the meantime."""
    return code(parts_of(fact))


def put_on(facts, keep_removed=False, **which):
    """The facts as they read now: corrected ones corrected (fact.edited is the last correction), validated ones marked
    (fact.validated is the active validation edit), removed ones left out, or with ``keep_removed`` marked
    (fact.removed). ``which`` picks their edits: subject=..., subject__in=... or fact=..."""
    edits = defaultdict(list)
    for edit in (
        KnowledgeEdit.objects.filter(status__in=LIVE, **which)
        .select_related("decided_by")
        .order_by("decided_at", "id")
    ):
        edits[edit.fact_id].append(edit)
    out = []
    for fact in facts:
        fact.edited = fact.removed = fact.corrected_at = fact.validated = fact.validated_at = None
        fact.validated_by_name = ""
        for edit in edits.get(fact.pk, ()):
            accepted = edit.status == Status.ACCEPTED
            if edit.kind == Kind.REMOVE and accepted:
                fact.removed = edit
            if edit.kind == Kind.CORRECT:
                fact.corrected_at = edit.decided_at   # votes from before that were about something else
                if accepted:
                    fact.edited = edit
                    for part, value in edit.after.items():
                        setattr(fact, part, value)
                    if fact.predicate in SENTENCES:
                        fact.statement = sentence(edit.name, fact.predicate, parts_of(fact))
            if edit.kind == Kind.VALIDATE and accepted:
                fact.validated = edit
                fact.validated_at = edit.decided_at
                fact.validated_by_name = shown_name(edit.decided_by.username) if edit.decided_by else ""
            if edit.adds_source and not (edit.kind == Kind.ADD and fact.by_people):
                fact.works += 1
        fact.is_validated = bool(fact.validated)
        if keep_removed or not fact.removed:
            out.append(fact)
    return out


def questioned(**which):
    """The facts on the pages that somebody questions, the most questioned first: for editors. One query, each fact with
    n_question, n_agree, how many give each reason (q_<reason>) and its taxon's name (taxon). As on the pages (put_on and
    knowledge_people.add_votes), a removed fact is left out and votes from before the last correction or validation do
    not count. ``which`` picks the facts: subject="species:1733"."""
    mine = KnowledgeEdit.objects.filter(fact=OuterRef("pk"))
    since = Q(corrected__isnull=True) | Q(votes__updated_at__gte=F("corrected"))
    asks = Q(votes__agrees=False) & since
    some = KnowledgeVote.objects.filter(agrees=False).values("fact")   # start from the few votes, not from every fact
    return (KnowledgeFact.objects.filter(~Exists(mine.filter(kind=Kind.REMOVE, status=Status.ACCEPTED)), pk__in=some,
                                         in_release=True, **which)
            .annotate(corrected=Subquery(mine.filter(kind__in=(Kind.CORRECT, Kind.VALIDATE), status__in=LIVE)
                                         .order_by("-decided_at", "-id")
                                         .values("decided_at")[:1]),
                      taxon=Subquery(KnowledgeTaxon.objects.filter(pk=OuterRef("subject")).values("name")[:1]))
            .annotate(n_question=Count("votes", filter=asks), n_agree=Count("votes", filter=Q(votes__agrees=True) & since),
                      **{f"q_{key}": Count("votes", filter=asks & Q(votes__reason=key)) for key in KnowledgeVote.Reason.values})
            .filter(n_question__gt=0).order_by("-n_question", "subject", "fact_id"))


def facts_of(subjects, **more):
    """Every fact the pages show about these taxa, as they read now."""
    return put_on(KnowledgeFact.objects.filter(subject__in=subjects, in_release=True, **more), subject__in=subjects)


# --- suggesting ----------------------------------------------------------------------------------------------------------

def taxon_name(subject):
    """"species:1733" -> "Ips typographus"; None when the species list does not have it."""
    kind, _, name = subject.partition(":")
    if kind == "species":
        return Taxon.objects.filter(valid_species_id=name).values_list("scientific_name", flat=True).first()
    return name if kind in RANKS and Taxon.objects.filter(**{kind: name}).exists() else None


def waiting(subject):
    return KnowledgeEdit.objects.filter(subject=subject, status=Status.WAITING).count()


def prepare(kind, *, fact=None, subject="", name="", predicate="", typed=None, source="", citation="", where="", note="",
            known=None, listed=None):
    """Check what somebody wants to change and return it as an edit that is not saved yet. Refused when it cannot be right.
    ``fact`` is the fact as it reads now; ``listed`` counts the keys of all facts the pages show (listed)."""
    known, listed = known or Known(), Counter() if listed is None else listed
    found = read_source(source, citation, known)
    edit = KnowledgeEdit(
        kind=kind, fact=fact, subject=fact.subject if fact else subject, name=name, predicate=fact.predicate if fact else predicate,
        where=tidy_text(where, 120), note=str(note or "").replace("\x00", "").replace("\r\n", "\n").strip(),
        **({"source_id": found.source_id, "doi": found.doi, "url": found.url, "citation": found.citation} if found else {}))
    if len(edit.note) > LONGEST_NOTE:
        raise Refused(f"Please keep the explanation under {LONGEST_NOTE} characters.")
    if kind == Kind.CORRECT:
        _correct(edit, fact, typed or {}, known, listed)
        if not edit.after:
            if not found:
                raise Refused("Nothing was changed.")
            edit.kind = Kind.SOURCE   # only a source was filled in
    elif kind == Kind.ADD:
        if predicate not in SENTENCES:
            raise Refused("Please pick what kind of fact it is.")
        edit.after = clean(predicate, SECTIONS[predicate], typed or {}, known)
        if listed[(subject, key(predicate, edit.after))]:
            raise Twice(edit.after["label"], (subject, key(predicate, edit.after)))
        if not found:
            raise Refused("A new fact needs a source: a DOI or web address, or a full citation.")
    if edit.kind == Kind.SOURCE and not found:
        raise Refused("Please give the source: a DOI or web address, or a full citation.")
    if edit.kind in (Kind.CORRECT, Kind.REMOVE) and not (edit.note or found):
        raise Refused("Please say why, or where a source says so.")
    if edit.kind in (Kind.REMOVE, Kind.SOURCE):
        edit.before = parts_of(fact)   # what it is about
    return edit


class Twice(Refused):
    def __init__(self, label, key):
        super().__init__(f"“{label}” is already listed here. You can add your source to it instead.")
        self.label, self.key = label, key


class OutOfDate(Refused):
    """The form shows something older than the page."""


class Locked(Refused):
    """Another editor holds the editing lock for this taxon."""


IDENTITY = ("label", "group", "region", "target")   # these belong together, like a state and its country
# The parts that decide which plant, place or character a fact is about
LINKED = {S.SIZE: ("label", "aspect"), S.TRAITS: ("group", "aspect")}


def _correct(edit, fact, typed, known, listed):
    if fact.predicate not in SENTENCES:
        raise Refused("This kind of fact cannot be corrected, only removed.")
    now = parts_of(fact)
    boxes = BOXES[fact.section]
    new = {one: now[one] for one in WRITTEN}
    for one in boxes:
        if one in typed and tidy_text(typed[one], 1000) != tidy_text(now[one], 1000):   # what is left alone may be any length
            new[one] = tidy_text(typed[one], 200)
    if new == {one: now[one] for one in WRITTEN}:
        return
    if any(new[one] != now[one] for one in LINKED.get(fact.section, ("label",))):
        new = clean(fact.predicate, fact.section, new, known, longest=1000)
    else:   # the plant, country or body part stays what it was, with the release's own id for it
        new = {**now, **new, "sex": new["sex"].lower()}
        if not new["label"]:
            raise Refused(f"Please fill in: {boxes['label'].lower()}.")
        if new["sex"] not in SEXES:
            raise Refused("The sex must be female, male or empty.")
    together = IDENTITY if any(new[one] != now[one] for one in IDENTITY) else ()
    edit.after = {one: new[one] for one in PARTS if new[one] != now[one] or one in together}
    edit.before = {one: now[one] for one in edit.after}
    if key(fact.predicate, new) != key(fact.predicate, now) and listed[(fact.subject, key(fact.predicate, new))]:
        raise Twice(new["label"], (fact.subject, key(fact.predicate, new)))


def key_of(fact, **changed):
    return fact.subject, key(fact.predicate, {**parts_of(fact), **changed})


def listed(facts):
    return Counter(key_of(fact) for fact in facts)


@transaction.atomic
def suggest(user, kind, *, fact=None, subject="", seen="", **what):
    """Save what somebody wants to change. An editor's is accepted at once; anyone else's waits for an editor. ``seen`` is the
    code_of the fact when the form was opened."""
    from . import scoped_access

    subject = fact.subject if fact else subject
    section = fact.section if fact is not None else SECTIONS.get(what.get("predicate", ""))
    if fact is not None:
        editor = scoped_access.can_edit_fact(user, fact, check_db=True)
        if (
            not editor
            and scoped_access.is_fact_validated(fact, check_db=True)
            and scoped_access.can_edit_subject_section(user, fact.subject, fact.section)
        ):
            raise Refused("This fact has been validated and is locked for editing.")
    elif section:
        editor = scoped_access.can_edit_subject_section(user, subject, section)
    else:
        editor = is_editor(user)
    if kind not in (Kind.CORRECT, Kind.SOURCE, Kind.REMOVE, Kind.ADD) or (fact is None) != (kind == Kind.ADD):
        raise Refused("Please pick what you want to update.")
    if fact is not None and (not fact.in_release or fact.removed):
        raise Refused("This fact is no longer shown.")
    if fact is not None and seen and seen != code_of(fact):
        raise OutOfDate("Somebody else corrected this fact in the meantime. Please look at what it says now.")
    if not editor and opened(subject) is None:
        raise Refused("This group is not open for updates yet.")
    name = taxon_name(subject)
    if name is None:
        raise Refused("This species or group is not in the species list.")
    there = listed(facts_of([subject])) if kind in (Kind.CORRECT, Kind.ADD) else None
    edit = prepare(kind, fact=fact, subject=subject, name=name, listed=there, **what)
    edit.user = user
    if not editor:
        lately = KnowledgeEdit.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(hours=1)).count()
        if lately >= EDITS_PER_HOUR:
            raise Refused("That is a lot of updates in one hour. Please try again later.")
        if KnowledgeEdit.objects.filter(status=Status.WAITING, subject=subject, kind=edit.kind, fact=fact, after=edit.after,
                                        source_id=edit.source_id).exists():
            raise Refused("Somebody already suggested this. It is waiting for an editor.")
    edit.save()
    if editor:
        _all_or_refused(accept([edit], user))
    return edit


# --- deciding ------------------------------------------------------------------------------------------------------------

def _all_or_refused(refused):
    if refused:
        raise Refused(refused[0][1])


def _lock(edits):
    """One decision at a time about the same taxa: the box of a page must not miss a change made in the same second."""
    list(KnowledgeTaxon.objects.filter(pk__in={e.subject for e in edits}).order_by("pk").select_for_update().values_list("pk"))
    now = dict(KnowledgeEdit.objects.filter(pk__in=[e.pk for e in edits]).select_for_update().values_list("pk", "status"))
    for edit in edits:
        edit.status = now.get(edit.pk, edit.status)


def _decide(edits, status, editor, note=""):
    now = timezone.now()
    for edit in edits:
        edit.status, edit.decided_by, edit.decided_at, edit.decision_note = status, editor, now, note[:300]
        edit.check_again = ""


DECIDED = ["status", "decided_by", "decided_at", "decision_note", "check_again", "fact"]


@transaction.atomic
def accept(edits, editor, note=""):
    """Put these on the pages. Returns [(edit, why not)] for those that no longer fit; the others are done."""
    _lock(edits)
    page, refused, good = _Pages(edits), [], []
    for edit in edits:
        if why_not := page.accept(edit):
            refused.append((edit, why_not))
        else:
            good.append(edit)
    _decide(good, Status.ACCEPTED, editor, note)
    _add_facts([e for e in good if e.kind == Kind.ADD])
    KnowledgeEdit.objects.bulk_update(good, DECIDED, batch_size=CHUNK)
    _sync_sources(good)
    refresh(good)
    return refused


class _Pages:
    """What the pages say about the taxa of these edits. It follows along while they are accepted or undone one by one, so
    that edits decided together do not contradict each other."""

    def __init__(self, edits):
        self.now, self.listed, self.made, self.above = {}, Counter(), Counter(), defaultdict(list)
        subjects = sorted({e.subject for e in edits})
        for start in range(0, len(subjects), CHUNK):
            for fact in put_on(KnowledgeFact.objects.filter(subject__in=subjects[start:start + CHUNK], in_release=True),
                               keep_removed=True, subject__in=subjects[start:start + CHUNK]):
                self.now[fact.pk] = fact
                self._count(fact, 1)
        for one in (KnowledgeEdit.objects.filter(status=Status.ACCEPTED, kind=Kind.CORRECT, fact__in={e.fact_id for e in edits})
                    .order_by("decided_at", "id")):
            self.above[one.fact_id].append(one)
        before = [e.fact_id for e in edits if e.kind == Kind.ADD and e.fact_id]   # added, undone, and perhaps added again
        self.added = {f.pk: f for f in put_on(KnowledgeFact.objects.filter(pk__in=before), keep_removed=True, fact__in=before)}

    def accept(self, edit):
        """Take the edit in and return "", or say why it cannot be."""
        fact = self.now.get(edit.fact_id)
        if edit.status in LIVE:
            return "It was already accepted."
        if edit.kind == Kind.ADD:
            again = self.added.get(edit.fact_id)
            if again and again.removed:
                return "It was removed since. Undo that first."
            new = key_of(again) if again else (edit.subject, key(edit.predicate, edit.after))
            if self.listed[new]:
                return "This fact is listed already."
            self.listed[new] += 1
            return ""
        if fact is None or fact.removed:
            return "The fact is no longer shown."
        if edit.kind != Kind.CORRECT and key_of(fact, **edit.before) != key_of(fact):
            return "The fact was changed in the meantime."
        if edit.kind == Kind.VALIDATE:
            if fact.validated:
                return "This fact is already validated."
            fact.validated = edit
            return ""
        if edit.kind == Kind.REMOVE:
            self._count(fact, -1)
            fact.removed = edit
        if edit.kind == Kind.CORRECT:
            if any(getattr(fact, part) != said for part, said in edit.before.items()):
                return "The fact was changed in the meantime."
            if not self._change(fact, edit.after, edit, self.listed):
                return "What it would say is listed already."
        return ""

    def undo(self, edit):
        fact = self.now.get(edit.fact_id)
        if edit.status != Status.ACCEPTED:
            return "It is not on the pages."
        if fact is None:   # the release dropped it
            return ""
        if edit.kind == Kind.VALIDATE:
            if fact.validated and fact.validated.pk == edit.pk:
                fact.validated = None
                fact.validated_at = None
                fact.validated_by_name = ""
                fact.is_validated = False
            return ""
        if edit.kind == Kind.ADD:
            self._count(fact, -1)
        if edit.kind == Kind.REMOVE:
            if self.made[key_of(fact)]:
                return "The same fact was added since. Undo that first."
            fact.removed = None
            self._count(fact, 1)
        if edit.kind == Kind.CORRECT:
            above = self.above[fact.pk]
            later = above[[one.pk for one in above].index(edit.pk) + 1:]
            if any(edit.after.keys() & one.after.keys() for one in later):
                return "It was corrected again since. Undo that first."
            left = [one for one in above if one.pk != edit.pk]
            if not self._change(fact, edit.before, left[-1] if left else None, self.made):
                return "What it said before was added since. Undo that first."
            self.above[fact.pk] = left
        return ""

    def _count(self, fact, n):
        if not fact.removed:
            self.listed[key_of(fact)] += n
            if fact.by_people or fact.edited:   # a release can say the same thing twice; only what people made is undone first
                self.made[key_of(fact)] += n

    def _change(self, fact, parts, edited, there):
        """Let the fact say something else. False when ``there`` has that already."""
        if not fact.removed and key_of(fact, **parts) != key_of(fact) and there[key_of(fact, **parts)]:
            return False
        self._count(fact, -1)
        for part, value in parts.items():
            setattr(fact, part, value)
        fact.edited = edited
        self._count(fact, 1)
        return True


def _add_facts(edits):
    facts = []
    for edit in edits:
        edit.fact = KnowledgeFact(
            fact_id=f"people:{edit.pk}", subject=edit.subject, section=SECTIONS[edit.predicate], predicate=edit.predicate,
            statement=sentence(edit.name, edit.predicate, edit.after), works=1, by_people=True, in_release=True, **edit.after)
        facts.append(edit.fact)
    KnowledgeFact.objects.bulk_create(facts, batch_size=CHUNK, update_conflicts=True, unique_fields=["fact_id"],
                                      update_fields=["in_release"])   # accepted again after it was undone


def _sync_sources(edits):
    """Give the facts of these edits the sources that accepted edits name: each source once, however many edits name it, and
    not when the release has it. Sources that nothing names any more are taken away."""
    facts, names = {e.fact_id for e in edits}, {e.source_id for e in edits if e.source_id}
    if not names:
        return
    rows = KnowledgeEvidence.objects.filter(fact__in=facts, supports=True)
    released = set(rows.filter(edit=None, source__in=names).values_list("fact_id", "source_id"))
    wanted = {}
    naming = (KnowledgeEdit.objects.filter(fact__in=facts, source_id__in=names, status__in=LIVE)
              .exclude(kind=Kind.REMOVE).order_by("decided_at", "id"))   # the source of a removal speaks against the fact
    for edit in sorted(naming, key=lambda e: e.kind != Kind.ADD):   # what a fact was added with counts as its own
        if (edit.fact_id, edit.source_id) not in released:
            wanted.setdefault((edit.fact_id, edit.source_id), edit)
    giving = [e.pk for e in wanted.values()]
    these = KnowledgeEdit.objects.filter(fact__in=facts, source_id__in=names)
    these.filter(adds_source=True).exclude(pk__in=giving).update(adds_source=False)
    these.filter(pk__in=giving, adds_source=False).update(adds_source=True)
    for edit in edits:
        edit.adds_source = wanted.get((edit.fact_id, edit.source_id)) == edit
    there = set()
    old = rows.filter(source__in=names).exclude(edit=None)
    for pk, *which, edit_id in old.values_list("pk", "fact_id", "source_id", "edit_id"):
        if tuple(which) in wanted and wanted[tuple(which)].pk == edit_id:
            there.add(tuple(which))
        else:
            KnowledgeEvidence.objects.filter(pk=pk).delete()
    KnowledgeSource.objects.bulk_create(
        [KnowledgeSource(source_id=e.source_id, citation=e.citation, year=year_of(e.citation), doi=e.doi, url=e.url, kind="paper",
                         by_people=True)
         for e in {e.source_id: e for e in wanted.values()}.values()], batch_size=CHUNK, ignore_conflicts=True)
    KnowledgeEvidence.objects.bulk_create(
        [KnowledgeEvidence(fact_id=e.fact_id, source_id=e.source_id, url=e.url, year=year_of(e.citation), where=e.where, edit=e)
         for which, e in wanted.items() if which not in there], batch_size=CHUNK)
    KnowledgeSource.objects.filter(pk__in=names, by_people=True, evidence=None).delete()   # so a wrong citation can be given again


@transaction.atomic
def decline(edits, editor, note):
    if not note.strip():
        raise Refused("Please say why, so the writer knows.")
    _lock(edits)
    good = [e for e in edits if e.status == Status.WAITING]
    _decide(good, Status.DECLINED, editor, note.strip())
    KnowledgeEdit.objects.bulk_update(good, DECIDED, batch_size=CHUNK)
    return [(e, "It is no longer waiting.") for e in edits if e not in good]


def set_aside(edits, editor, why):
    """Changes of an upload that no longer fit when it was applied."""
    _decide(edits, Status.DECLINED, editor, why)
    KnowledgeEdit.objects.bulk_update(edits, DECIDED, batch_size=CHUNK)


@transaction.atomic
def undo(edits, editor, note=""):
    """Take accepted edits off the pages again. The edits stay in the list, and can be accepted again."""
    _lock(edits)
    page, refused, good = _Pages(edits), [], []
    for edit in sorted(edits, key=lambda e: (e.decided_at is not None, e.decided_at, e.pk), reverse=True):   # the newest first
        if why_not := page.undo(edit):
            refused.append((edit, why_not))
        else:
            good.append(edit)
    KnowledgeFact.objects.filter(by_people=True, pk__in=[e.fact_id for e in good if e.kind == Kind.ADD]).update(in_release=False)
    _decide(good, Status.UNDONE, editor, note.strip())
    KnowledgeEdit.objects.bulk_update(good, DECIDED, batch_size=CHUNK)
    _sync_sources(good)
    refresh(good)
    return refused


@transaction.atomic
def keep(edits, editor):
    """A later release changed the fact, and the edit is still right: it now counts as made to what the release says."""
    refused = [(e, "There is nothing to look at again.") for e in edits if not e.check_again]
    edits = [e for e in edits if e.check_again]
    facts = KnowledgeFact.objects.in_bulk([e.fact_id for e in edits])
    for edit in edits:
        fact = facts[edit.fact_id]
        if edit.check_again == Again.CHANGED:
            first = _first(_corrections([fact.pk])[fact.pk])
            edit.before = {part: getattr(fact, part) if first.get(part) == edit else said for part, said in edit.before.items()}
        edit.check_again = ""
    KnowledgeEdit.objects.bulk_update(edits, ["before", "check_again"], batch_size=CHUNK)
    return refused


@transaction.atomic
def validate_fact(fact, editor, note=""):
    """Mark a live fact as validated by an editor (idempotent if already validated)."""
    if fact is None:
        raise Refused("No fact was specified.")
    if not can_edit_section(editor, fact.section):
        raise Refused("You do not have permission to validate facts in this section.")
    holder = TaxonEditLock.active_holder(fact.subject)
    if holder and holder.locked_by_id != editor.pk:
        who = shown_name(holder.locked_by.username)
        raise Locked(f"This taxon is currently locked for editing by {who}.")
    live_fact = put_on([KnowledgeFact.objects.get(pk=fact.pk)], keep_removed=True, fact=fact.pk)[0]
    if not live_fact.in_release or live_fact.removed:
        raise Refused("This fact is no longer shown.")
    if live_fact.validated:
        return live_fact.validated
    clean_note = str(note or "").replace("\x00", "").replace("\r\n", "\n").strip()
    if len(clean_note) > LONGEST_NOTE:
        raise Refused(f"Please keep the explanation under {LONGEST_NOTE} characters.")
    name = taxon_name(live_fact.subject) or (
        KnowledgeTaxon.objects.filter(pk=live_fact.subject).values_list("name", flat=True).first()
        or live_fact.subject.partition(":")[2]
    )
    parts = parts_of(live_fact)
    edit = KnowledgeEdit.objects.create(
        kind=Kind.VALIDATE,
        status=Status.WAITING,
        fact=live_fact,
        subject=live_fact.subject,
        name=name,
        predicate=live_fact.predicate,
        before=parts,
        after=parts,
        note=clean_note,
        user=editor,
    )
    _all_or_refused(accept([edit], editor))
    return edit


@transaction.atomic
def unvalidate_fact(fact, editor, note=""):
    """Undo editor validation on a fact. Returns the undone edit, or None if not currently validated."""
    if fact is None:
        raise Refused("No fact was specified.")
    if not can_edit_section(editor, fact.section):
        raise Refused("You do not have permission to validate facts in this section.")
    holder = TaxonEditLock.active_holder(fact.subject)
    if holder and holder.locked_by_id != editor.pk:
        who = shown_name(holder.locked_by.username)
        raise Locked(f"This taxon is currently locked for editing by {who}.")
    active = list(
        KnowledgeEdit.objects.filter(
            fact_id=fact.pk,
            kind=Kind.VALIDATE,
            status=Status.ACCEPTED,
        ).order_by("-decided_at", "-id")
    )
    if not active:
        return None
    clean_note = str(note or "").replace("\x00", "").replace("\r\n", "\n").strip()
    _all_or_refused(undo(active, editor, note=clean_note))
    return active[0]


@transaction.atomic
def take_back(edit, user):
    """Writers can take their own suggestion back while it waits."""
    _lock([edit])
    if edit.user_id != user.pk or edit.status != Status.WAITING:
        raise Refused("You can only take back your own suggestion while it waits.")
    _decide([edit], Status.UNDONE, user, "Taken back by the writer")
    edit.save(update_fields=DECIDED)


# --- the boxes at the top of the pages -----------------------------------------------------------------------------------

def refresh(edits):
    """Work out again what the pages of these taxa show at a glance: the species now, the groups they are in on the
    worker, a moment later (a subfamily is made of the boxes of thousands of species)."""
    names = {e.subject: e.name for e in edits}
    looks = {e.subject for e in edits if SECTIONS.get(e.predicate) == S.TRAITS}
    species = sorted(s for s in names if s.startswith("species:"))
    for start in range(0, len(species), CHUNK):
        _refresh_species(species[start:start + CHUNK], looks, names)
    if names:
        _later(sorted(names), sorted(looks))
    from .fact_game_scores import facts_changed   # Fact Check judges its answers about these taxa again
    facts_changed(names)
    from . import knowledge_key_builder, taxonomy_cache
    taxonomy_cache.bump_facts_version(warm=False)
    transaction.on_commit(taxonomy_cache.bump_facts_version)
    if any(knowledge_key_builder.is_key_relevant_edit(e) for e in edits):
        knowledge_key_builder.bump_key_version(warm=False)
        transaction.on_commit(knowledge_key_builder.bump_key_version)


def _later(subjects, looks):
    if not settings.FACTS_IN_BACKGROUND:
        refresh_groups(subjects, looks)
        return

    def queue():
        try:
            from .tasks import refresh_fact_groups_task
            refresh_fact_groups_task.delay(subjects, looks)
        except Exception:   # no broker: the edit itself is saved, so do it here
            logger.exception("Could not queue the boxes of the groups")
            refresh_groups(subjects, looks)
    transaction.on_commit(queue)


def refresh_groups(subjects, looks):
    """The boxes of every group these taxa are in. ``looks``: the taxa whose morphology changed."""
    groups = {s for s in subjects if not s.startswith("species:")}
    ids = [s.partition(":")[2] for s in subjects if s.startswith("species:")]
    for ranks in Taxon.objects.filter(valid_species_id__in=ids).values_list(*RANKS).distinct():
        groups.update(f"{rank}:{name}" for rank, name in zip(RANKS, ranks) if name)
    members = defaultdict(list)
    daughter_groups = defaultdict(set)
    for species_id, sci_name, *ranks in Taxon.objects.values_list("valid_species_id", "scientific_name", *RANKS):
        if not species_id or is_placeholder_name(sci_name):
            continue
        present = [(rank, name) for rank, name in zip(RANKS, ranks) if name]
        for idx, (rank, name) in enumerate(present):
            parent_subj = f"{rank}:{name}"
            if parent_subj in groups:
                members[parent_subj].append(f"species:{species_id}")
                for sub_rank, sub_name in present[idx + 1:]:
                    daughter_groups[parent_subj].add(f"{sub_rank}:{sub_name}")
    boxes = dict(KnowledgeTaxon.objects.filter(pk__in={s for some in members.values() for s in some}).values_list("subject", "glance"))
    _name_continents(boxes.values())
    glances, taxa = Glances(), KnowledgeTaxon.objects.in_bulk(groups)
    _give_looks(glances, [s for s in groups if s in looks])
    # Include every real species in the group (empty dict if no KnowledgeTaxon row yet)
    # so strict 100% unanimity counts ALL species in the taxon, not just those with records.
    members = {subject: {s: boxes.get(s, {}) for s in members[subject]} for subject in groups}
    # Reading the morphology of every species of a subfamily takes seconds: only where it changed
    before = {subject: taxa[subject].glance.get("shared") if subject in taxa else None for subject in groups}
    reread = {subject for subject in groups if before[subject] is None or not members[subject].keys().isdisjoint(looks)}
    shared = _shared(members, reread, daughter_groups=daughter_groups)
    for subject in groups:
        d_groups = daughter_groups.get(subject)
        new = glances.group(subject, members[subject].values())
        new["shared"] = shared.lists(members[subject], daughter_subjects=d_groups)
        if subject in reread:
            traits = shared.traits(members[subject], daughter_subjects=d_groups)
        else:
            total_sp = len(members[subject])
            traits = [
                row for row in (before[subject] or {}).get("traits", ())
                if total_sp > 0 and row[6] == row[7] == total_sp
            ]
        if traits:
            new["shared"]["traits"] = traits
        taxon = taxa.setdefault(subject, KnowledgeTaxon(subject=subject, name=subject.partition(":")[2]))
        if subject not in looks and "looks" in taxon.glance:
            new["looks"] = taxon.glance["looks"]
        taxon.glance = new
    KnowledgeTaxon.objects.bulk_create(taxa.values(), batch_size=CHUNK, update_conflicts=True, unique_fields=["subject"],
                                       update_fields=["glance"])
    from . import taxonomy_cache
    taxonomy_cache.bump_facts_version(warm=False)
    transaction.on_commit(taxonomy_cache.bump_facts_version)


def _live_contested_and_sourced(subjects):
    """Bulk-load live contested fact IDs (contradicting evidence, unsettled conflicts, unresolved flags,
    contested Fact Check signals) and supporting evidence fact IDs for ``subjects``."""
    from . import knowledge

    subjs = list(subjects)
    if not subjs:
        return set(), set()
    resolved_ids = set(
        KnowledgeEdit.objects.filter(
            subject__in=subjs,
            kind__in=(Kind.CORRECT, Kind.VALIDATE),
            status__in=LIVE,
        ).values_list("fact_id", flat=True)
    )
    contested = set()
    for fid, edit_id in (
        KnowledgeEvidence.objects.filter(fact__subject__in=subjs, fact__in_release=True, supports=False)
        .values_list("fact_id", "edit_id")
        .distinct()
    ):
        if edit_id is None and fid in resolved_ids:
            continue
        contested.add(fid)
    removed_ids = set(
        KnowledgeEdit.objects.filter(subject__in=subjs, kind=Kind.REMOVE, status=Status.ACCEPTED)
        .values_list("fact_id", flat=True)
    )
    for fa, fb in KnowledgeConflict.objects.filter(subject__in=subjs).values_list("facts_a", "facts_b"):
        fa = [fid for fid in (fa or ()) if fid]
        fb = [fid for fid in (fb or ()) if fid]
        if (fa and removed_ids.issuperset(fa)) or (fb and removed_ids.issuperset(fb)):
            continue
        for fid in fa + fb:
            if fid not in removed_ids:
                contested.add(fid)
    contested.update(knowledge._flagged_facts_qs().filter(subject__in=subjs).values_list("pk", flat=True).distinct())
    cand_fids = list(
        KnowledgeFact.objects.filter(subject__in=subjs, in_release=True).values_list("fact_id", flat=True)
    )
    for fid, sig in knowledge.game_signals(cand_fids).items():
        if sig.get("status") == "contested":
            contested.add(fid)
    sourced = set(
        KnowledgeEvidence.objects.filter(fact__subject__in=subjs, fact__in_release=True, supports=True)
        .values_list("fact_id", flat=True)
        .distinct()
    )
    return contested, sourced


def _shared(members, reread, *, daughter_groups=None):
    """A Shared with the facts of the species (and intermediate daughter groups) in these groups,
    plus morphology for the groups in ``reread``."""
    daughter_groups = daughter_groups or {}
    shared = Shared()
    all_subjects = set()
    for subject in members:
        all_subjects.update(members[subject])
        all_subjects.update(daughter_groups.get(subject, ()))
    for start in range(0, len(all_subjects), CHUNK):
        chunk = sorted(all_subjects)[start:start + CHUNK]
        contested, sourced = _live_contested_and_sourced(chunk)
        shared.mark_contested(contested)
        shared.mark_sourced(sourced)

    list_preds = [*KINDS, *NEGATIVE_PREDICATES, "occurs_in"]
    for groups, predicates in ((members, list_preds), (reread, [TRAIT])):
        scope = sorted(
            {s for subject in groups for s in members[subject]}
            | {dg for subject in groups for dg in daughter_groups.get(subject, ())}
        )
        for start in range(0, len(scope), CHUNK):
            for fact in _read_now(scope[start:start + CHUNK], predicates):
                shared.add_row(fact)
    return shared


def _read_now(subjects, predicates):
    """Like facts_of, but only the columns Shared needs, and without an object for each of the many facts nobody changed."""
    edited = set(KnowledgeEdit.objects.filter(status__in=LIVE, subject__in=subjects).values_list("fact", flat=True))
    found = KnowledgeFact.objects.filter(subject__in=subjects, section__in={SECTIONS[p] for p in predicates},   # it has an index
                                         predicate__in=predicates, in_release=True)
    yield from found.exclude(pk__in=edited).values_list(*COLUMNS).iterator()
    for fact in put_on(found.filter(pk__in=edited), subject__in=subjects):
        yield tuple(getattr(fact, column) for column in COLUMNS)


def _name_continents(boxes):
    """Boxes made before this file existed do not say on which continent each country is."""
    old = [one for box in boxes for code, one in box.get("countries", {}).items() if len(one) == 3 and not one.append(code)]
    if old:
        countries = Known().countries
        for one in old:
            one[3] = countries.get(one[3], ("", ""))[1]


def _glances(subjects, looks):
    """A Glances with everything the boxes of these taxa are made of."""
    contested, sourced = _live_contested_and_sourced(subjects)
    glances = Glances(contested_fact_ids=contested, sourced_fact_ids=sourced)
    places = {}
    for fact in facts_of(subjects, section__in=[S.HOSTS, S.FUNGI, S.ORGANISMS, S.PLACES]):
        _give(glances, fact)
        if fact.predicate == "occurs_in":
            places[fact.pk] = fact
    for fact_id, relation in KnowledgeEvidence.objects.filter(fact__in=places, supports=True).values_list("fact_id", "relation"):
        if not (places[fact_id].edited or places[fact_id].by_people):
            glances.source(fact_id, relation)
    for fact in places.values():
        if fact.edited or fact.by_people:   # what people wrote counts, not what each source said before
            glances.source(fact.pk, next((s for s in ("native", "introduced") if s in fact.aspect), "recorded"))
    _give_looks(glances, [s for s in subjects if s in looks])
    return glances


def _give(glances, fact):
    curated = bool(fact.by_people or getattr(fact, "corrected_at", None) or getattr(fact, "validated", None))
    level = "high" if curated else fact.level
    glances.add((fact.pk, fact.subject, fact.section, fact.predicate, fact.target, fact.label, fact.group, fact.region,
                 fact.aspect, fact.sex, fact.statement, level, fact.works, fact.against, fact.disputed, fact.in_release))


def _give_looks(glances, subjects):
    if not subjects:
        return
    for fact in facts_of(subjects, predicate="has_character_state"):
        _give(glances, fact)   # it takes those it needs
    glances.usual = Counter({(target, label): n for target, label, n in KnowledgeFact.objects.filter(
        predicate="has_character_state", target__in=LOOKS_ORDER, in_release=True).values_list("target", "label")
        .annotate(n=Count("pk"))})


def _refresh_species(subjects, looks, names):
    glances, taxa = _glances(subjects, looks), KnowledgeTaxon.objects.in_bulk(subjects)
    for subject in subjects:
        new = glances.species(subject)
        taxon = taxa.get(subject)
        if taxon is None:   # the release knew nothing about it
            taxon = KnowledgeTaxon.objects.create(subject=subject, name=names[subject])
            taxa[subject] = taxon
        if subject not in looks and "looks" in taxon.glance:
            new = {"looks": taxon.glance["looks"], **new}
        taxon.glance = new
    KnowledgeTaxon.objects.bulk_update(taxa.values(), ["glance"], batch_size=CHUNK)


# --- when a new release is loaded ------------------------------------------------------------------------------------------

def shown_before():
    """To be asked before a release is loaded: the facts with edits that are on the pages now."""
    return set(KnowledgeEdit.objects.filter(status__in=LIVE, fact__in_release=True).values_list("fact", flat=True))


def after_load(shown=frozenset()):
    """Compare what people changed with what the release says now. What it took over is done with (TAKEN; it counts again if
    a later release goes back). What it changed in another way, or dropped, is marked for an editor to look at again. The
    rest stays on top of it."""
    _now_known()
    edits = list(KnowledgeEdit.objects.filter(status__in=LIVE).select_related("fact").order_by("decided_at", "id"))
    edits = [e for e in edits if not e.fact.by_people or e.fact.in_release]   # not those on a fact that was undone or merged
    sources = set(KnowledgeEvidence.objects.filter(fact__in={e.fact_id for e in edits if e.source_id}, edit=None, supports=True)
                  .values_list("fact_id", "source_id"))
    for edit in edits:
        gone = not edit.fact.in_release
        told = edit.check_again == Again.GONE or edit.fact_id in shown
        edit.check_again = Again.GONE if gone and told and edit.kind != Kind.REMOVE else ""
        if edit.kind == Kind.REMOVE:
            edit.status = Status.TAKEN if gone else Status.ACCEPTED
        elif edit.kind == Kind.SOURCE:
            edit.status = Status.TAKEN if (edit.fact_id, edit.source_id) in sources else Status.ACCEPTED
    for chain in _corrections({e.fact_id for e in edits if e.kind == Kind.CORRECT}, edits).values():
        if chain[0].fact.in_release and not chain[0].fact.by_people:
            _compare(chain)
    KnowledgeEdit.objects.bulk_update(edits, ["status", "check_again"], batch_size=CHUNK)
    edits += _merge(edits)
    _find_doubles(edits)
    _sync_sources(edits)
    refresh(edits)


def _corrections(fact_ids, edits=None):
    """{fact id: its accepted corrections, the oldest first}"""
    if edits is None:
        edits = KnowledgeEdit.objects.filter(fact__in=fact_ids, status__in=LIVE, kind=Kind.CORRECT).order_by("decided_at", "id")
    out = defaultdict(list)
    for edit in edits:
        if edit.kind == Kind.CORRECT and edit.fact_id in fact_ids:
            out[edit.fact_id].append(edit)
    return out


def _first(chain):
    """{part: the first correction that changed it}. What that one found is what the release said."""
    first = {}
    for edit in chain:
        for part in edit.after:
            first.setdefault(part, edit)
    return first


def _compare(chain):
    """Corrections of one fact, oldest first, against the release's fact. When the release says what the first few of them made
    of it, those are taken over."""
    fact, first = chain[0].fact, _first(chain)
    said = {part: edit.before.get(part, "") for part, edit in first.items()}
    steps = [dict(said)]
    for edit in chain:
        steps.append({**steps[-1], **edit.after})
    released = {part: getattr(fact, part) for part in first}
    same = [n for n, step in enumerate(steps) if step == released]
    taken = 0 if not same or same[0] == 0 else same[-1]
    for n, edit in enumerate(chain):
        edit.status = Status.TAKEN if n < taken else Status.ACCEPTED
    if not same:
        for part, edit in first.items():
            if released[part] not in (said[part], steps[-1][part]):
                edit.check_again = Again.CHANGED


def _now_known():
    """Plants, fungi and animals that people named and that the release now knows get the release's id."""
    known = Known()
    for edit in KnowledgeEdit.objects.filter(status__in=(*LIVE, Status.WAITING, Status.DRAFT), after__target__startswith="people:").select_related("fact"):
        section = SECTIONS[edit.predicate]
        found = known.partner(section, edit.after["label"]) if "label" in edit.after else None
        if found:
            edit.after.update(zip(("target", "label", "group"), found))
            edit.save(update_fields=["after"])
            if edit.kind == Kind.ADD and edit.fact and edit.fact.by_people:
                KnowledgeFact.objects.filter(pk=edit.fact_id).update(
                    target=found[0], label=found[1], group=found[2], statement=sentence(edit.name, edit.predicate, edit.after))


def _merge(edits):
    """Facts that people added, and facts they corrected that the release dropped since, when the release has the same fact
    under another id: their sources, votes and comments go there. Returns the edits that did."""
    subjects = sorted({e.subject for e in edits if e.fact.by_people or not e.fact.in_release})
    released, added, moved = {}, {}, []
    for start in range(0, len(subjects), CHUNK):
        for fact in facts_of(subjects[start:start + CHUNK]):
            if fact.by_people:
                added[fact.pk] = fact
            else:
                released[key_of(fact)] = fact
    for fact in added.values():
        if same := released.get(key_of(fact)):
            KnowledgeFact.objects.filter(pk=fact.pk).update(in_release=False)
            KnowledgeEdit.objects.filter(fact=fact, kind=Kind.ADD).update(status=Status.TAKEN)
            moved += _move(fact, same)
    for fact_id, chain in _corrections({e.fact_id for e in edits if not e.fact.in_release}, edits).items():
        fact = chain[0].fact   # the release dropped it: perhaps because it now has the corrected one
        for edit in chain:
            for part, value in edit.after.items():
                setattr(fact, part, value)
        if same := released.get(key_of(fact)):
            fact.corrected_at = chain[-1].decided_at
            moved += _move(fact, same)
    return moved


def _find_doubles(edits):
    """A fact that people corrected, while the release has that fact of its own too: an editor should remove one of them."""
    chains = _corrections({e.fact_id for e in edits if e.kind == Kind.CORRECT and e.status == Status.ACCEPTED and e.fact.in_release}, edits)
    subjects = sorted({chain[0].subject for chain in chains.values()})
    for start in range(0, len(subjects), CHUNK):
        facts = facts_of(subjects[start:start + CHUNK])
        there = listed(facts)
        for fact in facts:
            if fact.pk in chains and there[key_of(fact)] > 1 and key_of(fact) != key_of(chains[fact.pk][0].fact):
                last = chains[fact.pk][-1]
                last.check_again = Again.TWICE
                last.save(update_fields=["check_again"])


def _move(fact, same):
    """Everything about a fact goes to the same fact of the release. Its corrections stay behind: the release says so now.
    Only the sources they came with go along, as sources. Returns the edits that ``same`` has now."""
    on_it = KnowledgeEdit.objects.filter(fact=fact)
    moving = list(on_it.exclude(kind=Kind.CORRECT).exclude(kind=Kind.REMOVE, status__in=LIVE).values_list("pk", flat=True))
    for edit in on_it.filter(kind=Kind.CORRECT, status=Status.ACCEPTED).exclude(source_id="").order_by("decided_at", "pk"):
        written = edit.created_at
        edit.pk, edit.kind, edit.before, edit.after, edit.check_again, edit.adds_source = None, Kind.SOURCE, {}, {}, "", False
        edit.save(force_insert=True)
        KnowledgeEdit.objects.filter(pk=edit.pk).update(created_at=written)
        moving.append(edit.pk)
    on_it.filter(kind=Kind.CORRECT, status=Status.ACCEPTED).update(status=Status.TAKEN, check_again="")
    KnowledgeEvidence.objects.filter(fact=fact).exclude(edit=None).delete()   # made again where they belong (_sync_sources)
    KnowledgeEdit.objects.filter(pk__in=moving).update(fact=same, check_again="", adds_source=False)
    _move_said(fact, same)
    return list(KnowledgeEdit.objects.filter(pk__in=moving, status__in=LIVE).select_related("fact"))


def _move_said(fact, same):
    """What people said about a fact moves along too, except votes from before a correction or validation."""
    votes = KnowledgeVote.objects.filter(fact=fact).exclude(
        user__in=list(KnowledgeVote.objects.filter(fact=same).values_list("user", flat=True)))
    times = [t for t in (getattr(fact, "corrected_at", None), getattr(fact, "validated_at", None)) if t is not None]
    if times:
        votes = votes.filter(updated_at__gte=max(times))
    votes.update(fact=same)
    KnowledgeComment.objects.filter(fact=fact).update(fact=same)


# --- showing edits -------------------------------------------------------------------------------------------------------

def says(edit):
    """What a fact said when somebody changed it, or what a new one says."""
    if edit.kind == Kind.ADD:
        return sentence(edit.name, edit.predicate, edit.after)
    if not edit.fact:
        return ""
    now = parts_of(edit.fact)
    if edit.predicate in SENTENCES and {**now, **edit.before} != now:   # it had been corrected before that
        return sentence(edit.name, edit.predicate, {**now, **edit.before})
    return edit.fact.statement or edit.fact.label


def described(edits, user, editor=None):
    """Each edit ready for includes/fact_edit.html: what changed in words, who did it, and what this person may do with it."""
    editor = is_editor(user) if editor is None else editor
    for edit in edits:
        section = edit.fact.section if edit.fact else SECTIONS[edit.predicate]
        edit.section_title = S(section).label
        boxes = BOXES.get(section, {})
        edit.changes = [(boxes[part], edit.before.get(part, ""), edit.after[part]) for part in WRITTEN
                        if part in boxes and edit.before.get(part) != edit.after.get(part)] if edit.kind == Kind.CORRECT else []
        edit.says = says(edit)
        edit.by = shown_name(edit.user.username) if edit.user else "a former member"
        edit.decider = shown_name(edit.decided_by.username) if edit.decided_by else ""
        edit.waits = edit.status == Status.WAITING
        edit.own = edit.waits and edit.user_id == user.pk
        edit.can_decide = editor and edit.waits
        edit.can_undo = editor and edit.status == Status.ACCEPTED
        edit.can_keep = editor and bool(edit.check_again)
        edit.can_accept_again = editor and edit.status in (Status.DECLINED, Status.UNDONE)
    return edits


def about(fact, user, editor):
    """The edits to show in a fact's pop-up: those that count and those waiting."""
    edits = (KnowledgeEdit.objects.filter(fact=fact, status__in=(*LIVE, Status.WAITING))
             .select_related("fact", "user", "decided_by").order_by("created_at"))
    return described(list(edits), user, editor)
