"""
Changing the facts: anyone with an account can suggest a correction, another source, a removal or a new fact in a group
that is open; an editor accepts or declines it. What an editor writes is accepted at once, in any group.

The release's own rows never change. Accepted edits are put on top of them when a page is made (put_on, one small query),
so each can be undone. Functions here take many edits at a time: accepting a file of a thousand is as many queries as
accepting one. The short box at the top of a page is worked out once and kept, so it is redone for the taxa that changed.
"""
import logging
from collections import Counter, defaultdict
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from .knowledge_glance import LOOKS_ORDER, Glances
from .knowledge_load import RANKS, SECTIONS
from .knowledge_models import KnowledgeComment, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeSource, KnowledgeTaxon, KnowledgeVote
from .knowledge_people import Refused, is_editor, opened, shown_name
from .knowledge_words import BOXES, PARTS, SENTENCES, SEXES, WRITTEN, Known, clean, key, read_source, sentence, tidy_text, year_of
from .models import Taxon

Kind, Status, S = KnowledgeEdit.Kind, KnowledgeEdit.Status, KnowledgeFact.Section
EDITS_PER_HOUR = 30
LONGEST_NOTE = 2000
CHUNK = 500
logger = logging.getLogger(__name__)


# --- putting accepted edits on the facts ---------------------------------------------------------------------------------

def parts_of(fact):
    return {one: getattr(fact, one) for one in PARTS}


def put_on(facts, keep_removed=False, **which):
    """The facts as they read now: corrected ones corrected (fact.edited is the last correction), removed ones left out, or
    with ``keep_removed`` marked (fact.removed). ``which`` picks their edits: subject=..., subject__in=... or fact=..."""
    edits = defaultdict(list)
    for edit in KnowledgeEdit.objects.filter(status=Status.ACCEPTED, **which).order_by("decided_at", "id"):
        edits[edit.fact_id].append(edit)
    out = []
    for fact in facts:
        fact.edited = fact.removed = None
        for edit in edits.get(fact.pk, ()):
            if edit.kind == Kind.REMOVE:
                fact.removed = edit
                continue
            if edit.kind == Kind.CORRECT:
                fact.edited = edit
                for part, value in edit.after.items():
                    setattr(fact, part, value)
                fact.statement = sentence(edit.name, fact.predicate, parts_of(fact))
            if edit.adds_source and edit.kind != Kind.ADD:
                fact.works += 1
        if keep_removed or not fact.removed:
            out.append(fact)
    return out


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


def may_suggest(user, subject):
    """Editors anywhere; everyone else where a group is open."""
    return is_editor(user) or opened(subject) is not None


def waiting(subject):
    return KnowledgeEdit.objects.filter(subject=subject, status=Status.WAITING).count()


def prepare(kind, *, fact=None, subject="", name="", predicate="", typed=None, source="", citation="", where="", note="",
            known=None, others=()):
    """Check what somebody wants to change and return it as an edit that is not saved yet. Refused when it cannot be right.
    ``fact`` is the fact as it reads now; ``others`` are all facts the page shows about the taxon."""
    known = known or Known()
    found = read_source(source, citation, known)
    edit = KnowledgeEdit(
        kind=kind, fact=fact, subject=fact.subject if fact else subject, name=name, predicate=fact.predicate if fact else predicate,
        where=tidy_text(where, 120), note=str(note or "").replace("\x00", "").replace("\r\n", "\n").strip(),
        **({"source_id": found.source_id, "doi": found.doi, "url": found.url, "citation": found.citation} if found else {}))
    if len(edit.note) > LONGEST_NOTE:
        raise Refused(f"Please keep the explanation under {LONGEST_NOTE} characters.")
    if kind == Kind.CORRECT:
        _correct(edit, fact, typed or {}, known, others)
        if not edit.after:
            if not found:
                raise Refused("Nothing was changed.")
            edit.kind = Kind.SOURCE   # only a source was filled in
    elif kind == Kind.ADD:
        if predicate not in SENTENCES:
            raise Refused("Please pick what kind of fact it is.")
        edit.after = clean(predicate, SECTIONS[predicate], typed or {}, known)
        _not_twice(predicate, edit.after, others)
        if not found:
            raise Refused("A new fact needs a source: a DOI or web address, or a full citation.")
    if edit.kind == Kind.SOURCE and not found:
        raise Refused("Please give the source: a DOI or web address, or a full citation.")
    if edit.kind in (Kind.CORRECT, Kind.REMOVE) and not (edit.note or found):
        raise Refused("Please say why, or where a source says so.")
    return edit


# The parts that decide which plant, place or character a fact is about
LINKED = {S.SIZE: ("label", "aspect"), S.TRAITS: ("group", "aspect")}


def _correct(edit, fact, typed, known, others):
    if fact.predicate not in SENTENCES:
        raise Refused("This kind of fact cannot be corrected, only removed.")
    now = parts_of(fact)
    boxes = BOXES[fact.section]
    new = {one: tidy_text(typed.get(one, now[one]), 200) if one in boxes else now[one] for one in WRITTEN}
    if all(new[one] == now[one] for one in WRITTEN):
        return
    if any(new[one] != now[one] for one in LINKED.get(fact.section, ("label",))):
        new = clean(fact.predicate, fact.section, new, known)
    else:   # the plant, country or body part stays what it was, with the release's own id for it
        new = {**now, **new, "sex": new["sex"].lower()}
        if not new["label"]:
            raise Refused(f"Please fill in: {boxes['label'].lower()}.")
        if new["sex"] not in SEXES:
            raise Refused("The sex must be female, male or empty.")
    edit.after = {one: new[one] for one in PARTS if new[one] != now[one]}
    edit.before = {one: now[one] for one in edit.after}
    _not_twice(fact.predicate, new, [one for one in others if one.pk != fact.pk])


def _not_twice(predicate, parts, others):
    if any(one.predicate == predicate and key(predicate, parts_of(one)) == key(predicate, parts) for one in others):
        raise Refused(f"“{parts['label']}” is already listed here. You can add your source to it instead.")


@transaction.atomic
def suggest(user, kind, *, fact=None, subject="", **what):
    """Save what somebody wants to change. An editor's is accepted at once; anyone else's waits for an editor."""
    subject, editor = fact.subject if fact else subject, is_editor(user)
    if kind not in Kind.values or (fact is None) != (kind == Kind.ADD):
        raise Refused("Please pick what you want to change.")
    if fact is not None and (not fact.in_release or fact.removed):
        raise Refused("This fact is no longer shown.")
    if not editor and opened(subject) is None:
        raise Refused("This group is not open for changes yet.")
    name = taxon_name(subject)
    if name is None:
        raise Refused("This species or group is not in the species list.")
    others = facts_of([subject]) if kind in (Kind.CORRECT, Kind.ADD) else ()
    edit = prepare(kind, fact=fact, subject=subject, name=name, others=others, **what)
    edit.user = user
    if not editor:
        lately = KnowledgeEdit.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(hours=1)).count()
        if lately >= EDITS_PER_HOUR:
            raise Refused("That is a lot of changes in one hour. Please try again later.")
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
        edit.check_again = False


DECIDED = ["status", "decided_by", "decided_at", "decision_note", "check_again", "fact", "adds_source"]


@transaction.atomic
def accept(edits, editor, note=""):
    """Put these on the pages. Returns [(edit, why not)] for those that no longer fit; the others are done."""
    _lock(edits)
    subjects = sorted({e.subject for e in edits})
    now, listed, refused, good = {}, Counter(), [], []
    for start in range(0, len(subjects), CHUNK):
        for fact in facts_of(subjects[start:start + CHUNK]):
            now[fact.pk] = fact
            listed[_key(fact)] += 1
    for edit in edits:   # "now" and "listed" follow along, so that edits accepted together do not contradict each other
        fact, why_not = now.get(edit.fact_id), ""
        if edit.status in (Status.ACCEPTED, Status.TAKEN):
            why_not = "It was already accepted."
        elif edit.kind == Kind.ADD:
            new = (edit.subject, key(edit.predicate, edit.after))
            why_not = "This fact is listed already." if listed[new] else ""
            listed[new] += 1
        elif fact is None:
            why_not = "The fact is no longer shown."
        elif edit.kind == Kind.REMOVE:
            listed[_key(now.pop(fact.pk))] -= 1
        elif edit.kind == Kind.CORRECT:
            if any(getattr(fact, part) != said for part, said in edit.before.items()):
                why_not = "The fact was changed in the meantime."
            else:
                old = _key(fact)
                new = (fact.subject, key(fact.predicate, {**parts_of(fact), **edit.after}))
                if new != old and listed[new]:
                    why_not = "What it would say is listed already."
                else:
                    for part, value in edit.after.items():
                        setattr(fact, part, value)
                    listed[old] -= 1
                    listed[new] += 1
        if why_not:
            refused.append((edit, why_not))
        else:
            good.append(edit)
    _decide(good, Status.ACCEPTED, editor, note)
    _add_facts([e for e in good if e.kind == Kind.ADD])
    _add_sources([e for e in good if e.source_id])
    KnowledgeEdit.objects.bulk_update(good, DECIDED, batch_size=CHUNK)
    refresh(good)
    return refused


def _key(fact):
    return fact.subject, key(fact.predicate, parts_of(fact))


def _add_facts(edits):
    facts = []
    for edit in edits:
        edit.fact = KnowledgeFact(
            fact_id=f"people:{edit.pk}", subject=edit.subject, section=SECTIONS[edit.predicate], predicate=edit.predicate,
            statement=sentence(edit.name, edit.predicate, edit.after), works=1, by_people=True, in_release=True, **edit.after)
        facts.append(edit.fact)
    KnowledgeFact.objects.bulk_create(facts, batch_size=CHUNK, update_conflicts=True, unique_fields=["fact_id"],
                                      update_fields=["in_release"])   # accepted again after it was undone


def _add_sources(edits):
    KnowledgeSource.objects.bulk_create(
        [KnowledgeSource(source_id=e.source_id, citation=e.citation, year=year_of(e.citation), doi=e.doi, url=e.url, kind="paper")
         for e in {e.source_id: e for e in edits}.values()], batch_size=CHUNK, ignore_conflicts=True)
    have = set(KnowledgeEvidence.objects.filter(fact__in={e.fact_id for e in edits}, supports=True).values_list("fact_id", "source_id"))
    rows = []
    for edit in edits:
        edit.adds_source = (edit.fact_id, edit.source_id) not in have
        if edit.adds_source:
            have.add((edit.fact_id, edit.source_id))
            rows.append(KnowledgeEvidence(fact_id=edit.fact_id, source_id=edit.source_id, url=edit.url, year=year_of(edit.citation),
                                          where=edit.where, edit=edit))
    KnowledgeEvidence.objects.bulk_create(rows, batch_size=CHUNK)


@transaction.atomic
def decline(edits, editor, note):
    if not note.strip():
        raise Refused("Please say why, so the writer knows.")
    _lock(edits)
    good = [e for e in edits if e.status == Status.WAITING]
    _decide(good, Status.DECLINED, editor, note.strip())
    KnowledgeEdit.objects.bulk_update(good, DECIDED, batch_size=CHUNK)
    return [(e, "It is no longer waiting.") for e in edits if e not in good]


@transaction.atomic
def undo(edits, editor, note=""):
    """Take accepted edits off the pages again. The edits stay in the list, and can be accepted again."""
    _lock(edits)
    good = [e for e in edits if e.status == Status.ACCEPTED]
    KnowledgeEvidence.objects.filter(edit__in=good).delete()
    KnowledgeFact.objects.filter(by_people=True, pk__in=[e.fact_id for e in good if e.kind == Kind.ADD]).update(in_release=False)
    for edit in good:
        edit.adds_source = False
    _decide(good, Status.UNDONE, editor, note.strip())
    KnowledgeEdit.objects.bulk_update(good, DECIDED, batch_size=CHUNK)
    refresh(good)
    return [(e, "It is not on the pages.") for e in edits if e not in good]


@transaction.atomic
def keep(edits, editor):
    """A later release changed the fact, and the edit is still right: it now counts as made to what the release says."""
    facts = KnowledgeFact.objects.in_bulk([e.fact_id for e in edits])
    for edit in edits:
        if edit.kind == Kind.CORRECT:
            edit.before = {part: getattr(facts[edit.fact_id], part) for part in edit.after}
        edit.check_again = False
    KnowledgeEdit.objects.bulk_update(edits, ["before", "check_again"], batch_size=CHUNK)
    return []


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
    for species_id, *ranks in Taxon.objects.values_list("valid_species_id", *RANKS):
        for rank, name in zip(RANKS, ranks):
            if f"{rank}:{name}" in groups:
                members[f"{rank}:{name}"].append(f"species:{species_id}")
    boxes = dict(KnowledgeTaxon.objects.filter(pk__in={s for some in members.values() for s in some}).values_list("subject", "glance"))
    glances, taxa = Glances(), KnowledgeTaxon.objects.in_bulk(groups)
    _give_looks(glances, [s for s in groups if s in looks])
    for subject in groups:
        new = glances.group(subject, [boxes[s] for s in members[subject] if s in boxes])
        taxon = taxa.setdefault(subject, KnowledgeTaxon(subject=subject, name=subject.partition(":")[2]))
        if subject not in looks and "looks" in taxon.glance:
            new["looks"] = taxon.glance["looks"]
        taxon.glance = new
    KnowledgeTaxon.objects.bulk_create(taxa.values(), batch_size=CHUNK, update_conflicts=True, unique_fields=["subject"],
                                       update_fields=["glance"])


def _glances(subjects, looks):
    """A Glances with everything the boxes of these taxa are made of."""
    glances = Glances()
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
    glances.add((fact.pk, fact.subject, fact.section, fact.predicate, fact.target, fact.label, fact.group, fact.region,
                 fact.aspect, fact.sex, fact.statement, fact.level, fact.works))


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

def after_load():
    """Compare the accepted edits with what the release says now. Those it took over are done with; those whose fact it
    changed are marked for an editor to look at again; the rest stay on top of it."""
    edits = list(KnowledgeEdit.objects.filter(status=Status.ACCEPTED).select_related("fact").order_by("decided_at", "id"))
    subjects = sorted({e.subject for e in edits if e.kind == Kind.ADD})
    released = {}
    for start in range(0, len(subjects), CHUNK):
        for fact in KnowledgeFact.objects.filter(subject__in=subjects[start:start + CHUNK], in_release=True, by_people=False):
            released[(fact.subject, key(fact.predicate, parts_of(fact)))] = fact
    sources = set(KnowledgeEvidence.objects.filter(fact__in=[e.fact_id for e in edits if e.adds_source], edit=None, supports=True)
                  .values_list("fact_id", "source_id"))
    double = [e for e in edits if e.adds_source and (e.fact_id, e.source_id) in sources]
    KnowledgeEvidence.objects.filter(edit__in=double).delete()
    for edit in double:
        edit.adds_source = False
    for edit in edits:
        fact = edit.fact
        if edit.kind == Kind.ADD:
            same = released.get((edit.subject, key(edit.predicate, edit.after)))
            if same:
                edit.status = Status.TAKEN
                _move(fact, same)
        elif not fact.in_release and not fact.by_people:
            edit.status = Status.TAKEN   # the release dropped the fact, or corrected it and so gave it another id
        elif edit.kind == Kind.SOURCE and edit in double:
            edit.status = Status.TAKEN
        elif edit.kind == Kind.CORRECT and not fact.by_people:
            if all(getattr(fact, part) == value for part, value in edit.after.items()):
                edit.status = Status.TAKEN
            elif any(getattr(fact, part) != value for part, value in edit.before.items()):
                edit.check_again = True
    KnowledgeEdit.objects.bulk_update(edits, ["status", "check_again", "adds_source"], batch_size=CHUNK)
    refresh(edits)


def _move(fact, same):
    """The release now has a fact that people had added: what they said about it moves along."""
    voted = KnowledgeVote.objects.filter(fact=same).values_list("user", flat=True)
    KnowledgeVote.objects.filter(fact=fact).exclude(user__in=list(voted)).update(fact=same)
    KnowledgeComment.objects.filter(fact=fact).update(fact=same)
    KnowledgeFact.objects.filter(pk=fact.pk).update(in_release=False)


# --- showing edits -------------------------------------------------------------------------------------------------------

def described(edits, user, editor=None):
    """Each edit ready for includes/fact_edit.html: what changed in words, who did it, and what this person may do with it."""
    editor = is_editor(user) if editor is None else editor
    for edit in edits:
        section = edit.fact.section if edit.fact else SECTIONS[edit.predicate]
        edit.section_title = S(section).label
        boxes = BOXES.get(section, {})
        edit.changes = [(boxes[part], edit.before.get(part, ""), edit.after[part]) for part in WRITTEN
                        if part in edit.after and part in boxes] if edit.kind == Kind.CORRECT else []
        edit.says = (sentence(edit.name, edit.predicate, edit.after) if edit.kind == Kind.ADD
                     else (edit.fact.statement or edit.fact.label) if edit.fact else "")
        edit.by = shown_name(edit.user.username) if edit.user else "a former member"
        edit.decider = shown_name(edit.decided_by.username) if edit.decided_by else ""
        edit.waits = edit.status == Status.WAITING
        edit.own = edit.waits and edit.user_id == user.pk
        edit.can_decide = editor and edit.waits
        edit.can_undo = editor and edit.status == Status.ACCEPTED
        edit.can_accept_again = editor and edit.status in (Status.DECLINED, Status.UNDONE)
    return edits


def about(fact, user, editor):
    """The edits to show in a fact's pop-up: those on the page and those waiting."""
    edits = (KnowledgeEdit.objects.filter(fact=fact, status__in=(Status.ACCEPTED, Status.WAITING))
             .select_related("fact", "user", "decided_by").order_by("created_at"))
    return described(list(edits), user, editor)
