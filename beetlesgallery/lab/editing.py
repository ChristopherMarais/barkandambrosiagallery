"""
Editing samples here (docs/samples.md, "Editing samples").

Until the switch day samples are entered at the lab's own site, and copies of its database are loaded here. What is written here about a
sample can be corrected all the same: merging.py puts that together with the next copy. But only from the switch day on are samples added
here, put in another vial, or given a number: before it the lab would give the same number to something else. After it no copies are loaded
any more.

People edit two things: a vial, with all about the collecting event it comes from, and a beetle in it, with what it is said to
be. What they save is {field: (what it is now, what it should be)}, only of the fields they changed. So two people can work on the
same vial. When both changed the same field, forms.py tells the second one, who decides. To look at what somebody typed and to
save it is one step for that, inside `saving`.
Every save is written down as an Update: who, when, and what each value was before. What one person edits in many samples at once
(tables.py) goes the same way: save_vials, save_beetles and identify_many do it for one as well.

What is new starts as a sample that is not in the database yet (new_vial, new_beetle). What people fill in are changes to that
one, so that everything goes the same way (add; add_many for a table with new samples, adding.py).

A beetle can go to another vial (move), also some of several that are one sample, and be taken out (remove) and put back. Nothing is
ever deleted that somebody could miss.
"""
from collections import defaultdict
from contextlib import contextmanager
from copy import copy
from datetime import date
from itertools import chain, count as counting, islice

from django.core.management.color import no_style
from django.db import connection, transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from beetlesgallery.beetles_app.player_names import shown_name

from . import links, locking, names, shown
from .at_the_lab import letters
from .darwin_core import share
from .models import LONG_AGO, Event, Identification, Load, Project, Sample, SwitchDay, Update, Vial
from .remembering import asked_once

# The table that each field is in. A place on Earth is one thing here (Event.coordinates)
TABLE_OF = {field.name: table for table in (Event, Vial, Sample, Identification) for field in table._meta.concrete_fields} | {"coordinates": Event}
OF_AN_EVENT = {field for field, table in TABLE_OF.items() if table is Event}
# All that is said about a beetle by the vial that it is in
OF_ITS_VIAL = [field for field, table in TABLE_OF.items() if table in (Event, Vial) and field not in (
    "number", "event", "decimalLatitude", "decimalLongitude", "first_day", "last_day")]
OF_AN_IDENTIFICATION = [field.name for field in Identification._meta.concrete_fields
                        if field.name not in ("id", "sample", "name", "is_current")]
WHO_AND_WHEN = ("identifiedBy", "dateIdentified")
# The columns of a field, when that is not one with its name
COLUMNS_OF = {"coordinates": ("decimalLatitude", "decimalLongitude"), "eventDate": ("eventDate", "first_day", "last_day"),
              "project": ("project_id",), "scientificName": ("scientificName", "name_id", "taxon_id")}
OWNER = ("rightsHolder", "ownerInstitutionCode", "institutionCode", "collectionCode")
# What nearly all vials from one collecting event have in common. Not the species, the number of beetles, the field number or the
# lab notes: nobody would notice a wrong one that came along by itself.
IN_COMMON = ("project", "associatedTaxa", "preparations", "storageLocation", *OWNER)
NEXT = "next"   # instead of a vial number: the next free one. Which one that is, is only known while the vial is saved
AGAIN = "again"   # in an update: somebody looked at the beetle again. [the identification that counted, the one that counts now]
TOO_LONG = 2 ** 31 - 1   # what the lab's own database made of a number that did not fit
AT_ONCE = 500
FEW = 10   # different values, that are saved one after the other


class Closed(Exception):
    """Samples are still entered at the lab's own site, so nothing new gets a number here."""


class Clash(Exception):
    """This field says something else than whoever wants to change it thinks. That cannot happen to who looked inside `saving`."""


# The switch day

@asked_once
def entered_here():
    """Whether samples are entered here now, and not at the lab's own site any more."""
    return SwitchDay.objects.exists()


def _only_when_entered_here():
    if not entered_here():
        raise Closed


def start(by=None):
    """
    From now on samples are entered here, with numbers that go on from those of the lab. A copy that waits to be loaded is
    discarded.
    """
    with transaction.atomic():
        locking.for_a_load(wait=False)
        waiting = (Load.State.CHECKING, Load.State.CHECKED)
        for pk in Load.objects.filter(kind=Load.Kind.COPY, state__in=waiting).values_list("pk", flat=True):
            Load.move(pk, waiting, Load.State.DISCARDED)
        _, is_new = SwitchDay.objects.get_or_create(defaults={"by": by})
        if is_new:
            with connection.cursor() as cursor:
                for line in connection.ops.sequence_reset_sql(no_style(), [Vial, Sample]):   # the others: migration 0002
                    cursor.execute(line)


def can_go_back():
    """Only as long as nothing has got a number here, or another vial: the lab would not know about that. All else can wait for its next copy."""
    given = Update.objects.filter(table__in=Update.HERE).filter(
        Q(kind=Update.Kind.ADDED) | Q(values__has_any_keys=["number", "vial", "moved", "taken"]))
    return entered_here() and not given.exists()


def go_back():
    """Samples are entered at the lab again. Says whether that was still possible."""
    with transaction.atomic():
        locking.for_a_load(wait=False)
        return can_go_back() and bool(SwitchDay.objects.all().delete())


# Saving

@contextmanager
def saving():
    """One save at a time, and none while a copy is loaded. It can go around more than one of the functions below."""
    with locking.updating():
        locking.one_at_a_time()
        yield


def _set(changes, *things):
    """
    Make these changes, each to the one of these things that has the field, and do not save them yet. Returns
    {field: [what it was, what it is now]} of what is different now, as an Update keeps it.
    """
    thing_of, values = {type(thing): thing for thing in things}, {}
    for field, (seen, wanted) in changes.items():
        thing = thing_of[TABLE_OF[field]]
        now = getattr(thing, field)
        if now == wanted:
            continue
        if now != seen:
            raise Clash(field)
        setattr(thing, field, wanted)
        values[field] = [readable(now), readable(wanted)]
    return values


def save_vial(pk, changes, by, only_this=False):
    """
    Change a vial. What is said about its collecting event is the same for all vials from it, so they change too, unless this is
    about `only_this` one: then it gets an event of its own. Says how many vials are different now.
    """
    with saving():
        if "number" in changes:
            _only_when_entered_here()
            if changes["number"][1] == NEXT:   # when it has the highest one, that is the next free one too
                changes = {**changes, "number": (changes["number"][0], _next(but=Vial(pk=pk)))}
        return len(save_vials({pk: changes}, by, only_these=only_this))


def save_vials(changes, by, only_these=False, load=None, why=""):
    """
    The same for many, {the id of a vial: its changes}; `load` is the table that they come from, and `why` is what the history says about
    it. When they say different things about one event, it becomes more than one. Returns the ids of all vials that are different now.
    """
    with saving():
        there = Vial.objects.select_related("project").in_bulk(changes)
        vials, values, about_events = {pk: there[pk] for pk in changes}, {}, defaultdict(lambda: defaultdict(list))
        for pk, its in changes.items():
            values[pk] = _set({field: change for field, change in its.items() if field not in OF_AN_EVENT}, vials[pk])
            if of_the_event := frozenset((field, change) for field, change in its.items() if field in OF_AN_EVENT):
                about_events[vials[pk].event_id][of_the_event].append(pk)
        for pk, said in _change_events(about_events, only_these).items():
            values[pk] = values.get(pk, {}) | said
        for vial in vials.values():
            if "number" in values[vial.pk] and is_taken(vial.number, vial):
                raise Clash("number")
        _save_projects(vials.values())
        save_fields((vial, [field for field in values[vial.pk] if field not in OF_AN_EVENT]) for vial in vials.values())
        return write_down(Update.VIAL, values, by, load, why)


def _change_events(about, only_these):
    """
    Change collecting events, {the id of one: {its changes: the ids of the vials that say so}}. Returns {the id of a vial: what is different
    now}, for all vials that are from them.
    """
    events, others, different = Event.objects.in_bulk(about), defaultdict(list), []
    for event, vial in Vial.objects.filter(event__in=events).order_by("pk").values_list("event", "pk"):
        others[event].append(vial)
    for pk, ways in about.items():
        for changes, vials in ways.items():
            event = copy(events[pk])
            values = _set(dict(changes), event)
            if not values:
                continue
            if only_these or len(ways) > 1:
                others[pk] = [vial for vial in others[pk] if vial not in vials]
                if others[pk]:
                    event.pk, event._state.adding = None, True   # a copy of it, with what is different
            else:
                vials = others[pk]
            different.append((event, values, vials))
    for (event, _, vials), now in zip(different, _save_events([(event, values) for event, values, _ in different])):
        if now is not event or now.pk not in events:   # else they are from that one already
            Vial.objects.filter(pk__in=vials).update(event=now)
    Event.objects.filter(pk__in=events, vials=None).delete()
    return {vial: values for _, values, vials in different for vial in vials}


def _save_events(changed):
    """
    Save collecting events that are new or changed, [(the event, the fields that are different)]. Returns the one that each of them is from
    now on: when another one says exactly the same, and enough to be sure that it is the same one, there is only one of the two.
    """
    events = [event for event, _ in changed]
    there = _twins_of(events)
    for event in sorted(events, key=lambda one: one.pk or float("inf")):   # one that is here already goes before a new one
        event.derive()
        if event.is_known:
            there.setdefault(event.all_about_it, event)
    now = [there.get(event.all_about_it, event) for event in events]
    kept = [(event, fields) for (event, fields), one in zip(changed, now) if one is event]
    save_fields((event, fields) for event, fields in kept if event.pk)
    Event.objects.bulk_create([event for event, _ in kept if not event.pk], batch_size=AT_ONCE)
    return now


def _save_projects(vials):
    """The projects of these vials that are not there yet."""
    there = {}
    for vial in vials:
        if vial.project and vial.project._state.adding:
            name = vial.project.name
            if name.casefold() not in there:
                there[name.casefold()] = Project.called(name) or Project.objects.create(name=name)
            vial.project = there[name.casefold()]


def save_fields(things):
    """Save some fields of these, [(a vial or so, the fields)]: all that get the same values at once, or many when nearly all differ."""
    alike = defaultdict(lambda: defaultdict(list))
    for thing, fields in things:
        if columns := tuple(column for field in sorted(fields) for column in COLUMNS_OF.get(field, (field,))):
            alike[type(thing), columns][tuple(getattr(thing, column) for column in columns)].append(thing)
    for (table, columns), ways in alike.items():
        if len(ways) > FEW:
            table.objects.bulk_update([thing for some in ways.values() for thing in some], columns, batch_size=AT_ONCE)
            continue
        for values, some in ways.items():
            table.objects.filter(pk__in=[thing.pk for thing in some]).update(**dict(zip(columns, values)))


def write_down(table, values, by, load=None, why=""):
    """
    What was updated in these vials or beetles, {the id of one: {field: [what it was, what it is now]}}. Returns the ids of those that are
    different now.
    """
    different = [pk for pk, said in values.items() if said]
    Update.objects.bulk_create(
        Update(table=table, number=pk, kind=Update.Kind.UPDATED, values=values[pk], by=by, load=load, why=why) for pk in different)
    return different


def given_up(but=None):
    """
    The numbers of vials that became a pin or a slide, but not of this one. Such a number is on a label somewhere, and images can have
    it. But one that somebody corrected was a typing mistake, and nobody has it.
    """
    updates = Update.objects.filter(table__in=Update.HERE, values__number__1=None).exclude(table=Update.VIAL, number=but and but.pk)
    return {*updates.values_list("values__number__0", flat=True)}


def highest(but=None):
    """The highest vial number that there ever was, but for the one that this vial has now: that can be a typing mistake."""
    now = Vial.objects.filter(number__lt=TOO_LONG).exclude(pk=but and but.pk).aggregate(highest=Max("number"))["highest"] or 0
    return max(number for number in (now, *given_up()) if number < TOO_LONG)


def _free_after(number, count=1):
    """
    The next free numbers after this one. One that is on an image already is on a vial somewhere that is not here yet. And people may have written
    those of a table on the vials before somebody undid it.
    """
    undone = Load.objects.filter(kind=Load.Kind.NEW, report__undone__has_key="numbers").values_list("report__undone__numbers", flat=True)
    undone = shown.of_ranges(chain(*undone))
    while count:
        some = [*islice((one for one in counting(number + 1) if one not in undone), min(count, AT_ONCE))]
        on_images = links.on_images(some)
        free = [one for one in some if one not in on_images]
        yield from free
        number, count = some[-1], count - len(free)


def _next(but):
    return next(_free_after(highest(but)))


def is_taken(number, vial):
    """Whether another vial than this one has the number."""
    return number is not None and Vial.objects.filter(number=number).exclude(pk=vial.pk).exists()


def was_taken(number, vial):
    """Whether another vial than this one had it before."""
    return number in given_up(but=vial)


def _save_new(vials):
    """These vials, which are not here yet, with numbers that no other one has, and their projects."""
    given = [vial.number for vial in vials if vial.number not in (NEXT, None)]
    if len({*given}) < len(given) or Vial.objects.filter(number__in=given).exists():
        raise Clash("number")
    waiting = [vial for vial in vials if vial.number == NEXT]
    if waiting:
        for vial, number in zip(waiting, _free_after(max([highest(), *given]), len(waiting))):
            vial.number = number
    _save_projects(vials)
    Vial.objects.bulk_create(vials, batch_size=AT_ONCE)


def twin_of(event):
    """Another event that says exactly the same, and enough to be sure that it is the same one. Else None."""
    return _twins_of([event]).get(event.all_about_it)


def _twins_of(events):
    """The same for many: {all that one of these events says: another one that is here}."""
    known = [event for event in events if event.is_known]
    if not known:
        return {}
    others = Event.objects.exclude(pk__in=[event.pk for event in events if event.pk]).filter(
        locality__in={event.locality for event in known}, eventDate__in={event.eventDate for event in known})
    said = {event.all_about_it for event in known}
    return {other.all_about_it: other for other in others.order_by("-pk") if other.all_about_it in said}   # of more than one the first


def save_beetle(pk, changes, by, name=None):
    """
    Correct what is said about a beetle: how many, which sex and so on, and what it is and who says so. When the name given is
    among the changes, `name` is its Name (names.typed_here), or None when it is not identified. Says whether anything changed.
    """
    return bool(save_beetles({pk: changes}, by, {changes["scientificName"][1]: name} if name else {}))


def save_beetles(changes, by, named, load=None, why=""):
    """
    The same for many, {the record number: its changes}; `named` is {a name that somebody gives: its Name}, and `load` and `why` are as in
    save_vials. Returns the record numbers of all that are different now.
    """
    with saving():
        named = _keep(named, {its["scientificName"][1] for its in changes.values() if "scientificName" in its})
        samples, current = Sample.objects.in_bulk(changes), _current(changes)
        values, different, new = {}, [], []
        for pk, its in changes.items():
            sample, said = samples[pk], current.get(pk) or Identification(sample_id=pk)
            values[pk] = _set(its, sample, said)
            different.append((sample, [field for field in values[pk] if TABLE_OF[field] is Sample]))
            # Of an identification only what is changed here: somebody can decide about its name at the same time
            about_it = [field for field in values[pk] if field in OF_AN_IDENTIFICATION]
            if "scientificName" in about_it:   # with its Name, also when the species stays the same: what somebody decides now is about the old one
                was, was_name = said.taxon, said.name_id
                said.name = named.get(said.scientificName)
                said.taxon = said.name and said.name.taxon
                if load:   # to undo it (undoing.py)
                    values[pk]["name"] = [was_name, said.name_id]
                if said.taxon != was:
                    values[pk]["taxon"] = [readable(was), readable(said.taxon)]
            if said._state.adding:
                new += [said] if about_it else []
            else:
                different.append((said, about_it))
        save_fields(different)
        Identification.objects.bulk_create(new)
        return write_down(Update.BEETLE, values, by, load, why)


def identify_again(pk, said, by, name):
    """
    Somebody looked at the beetle again. What they say counts from now on, {field: value} with the Name of what they typed, and
    what it was said to be before stays as an earlier identification.
    """
    identify_many({pk: said}, by, {said["scientificName"]: name})


def identify_many(said, by, named, load=None, why=""):
    """The same for many, {the record number: what they say}; all else as in save_beetles."""
    with saving():
        named, current, values = _keep(named, {its["scientificName"] for its in said.values()}), _current(said), {}
        Identification.objects.filter(pk__in=[before.pk for before in current.values()]).update(is_current=False)
        for now in Identification.objects.bulk_create(
                Identification(sample_id=pk, name=named[its["scientificName"]], taxon=named[its["scientificName"]].taxon, **its) for pk, its in said.items()):
            before = current.get(now.sample_id)
            both = {field: [readable(getattr(one, field)) for one in (before or Identification(), now)] for field in OF_AN_IDENTIFICATION}
            values[now.sample_id] = {AGAIN: [before and before.pk, now.pk], **{field: [was, became] for field, (was, became) in both.items() if was != became}}
        write_down(Update.BEETLE, values, by, load, why)


def _keep(named, wanted):
    """The Names of what is `wanted`, in the database. Before anything about an identification: who decides about a name does it in that order too."""
    return {written: names.keep(name) for written, name in sorted(named.items()) if written in wanted}


def _current(records):
    """{the number of a record: the identification that counts}, of these records."""
    return {said.sample_id: said for said in Identification.objects.filter(sample__in=[*records], is_current=True).select_related("taxon")}


# Adding

def new_vial(like=None):
    """
    A beetle in a vial that is not here yet. `like` is the record number of a sample in another vial: then this one is from the
    same collecting event, and what nearly all vials from one event have in common is filled in.
    """
    if like is None:
        return new_in(Vial(number=NEXT, event=Event(), **usual_owner({})))
    like = Sample.objects.select_related("vial__event", "vial__project").get(pk=like)
    vial = Vial(event=like.vial.event, **{field: getattr(like.vial, field) for field in IN_COMMON})
    vial.number = like.vial.number and NEXT
    vial.public_from = timezone.now().date() if like.vial.is_public else like.vial.public_from
    return new_in(vial, like)


def usual_owner(given):
    """
    What most vials say about who they belong to, of those that agree with what is `given` already: {a field of OWNER: the text}. Nothing when
    no vial does.
    """
    said = {field: letters(text) for field, text in given.items()}
    return next((owner for owner in _owners() if all(letters(owner[field]) == text for field, text in said.items())), {})


@asked_once
def _owners():
    """All that vials say about that, the most used first."""
    return [*Vial.objects.exclude(rightsHolder="").values(*OWNER).annotate(times=Count("pk")).order_by("-times", *OWNER).values(*OWNER)]


def new_beetle(beside):
    """Another beetle in the vial of the sample with this record number."""
    beside = Sample.objects.select_related("vial__event").get(pk=beside)
    return new_in(beside.vial, beside)


def new_in(vial, like=None):
    """A beetle in this vial. Who says what it is, and since when, is nearly always the same for the next one."""
    sample, said = Sample(vial=vial), like and like.current
    sample.current = Identification(**{field: getattr(said, field) for field in WHO_AND_WHEN} if said else {})
    return sample


def add(sample, changes, by, name=None, once=None):
    """
    Add a sample that new_vial or new_beetle made, with these changes to it. `name` is the Name of what the beetle is. `once` is the
    key of the form that it comes from: nothing else can be added with the same one.
    """
    add_many([(sample, changes, once)], by, {changes["scientificName"][1]: name} if name else {})


def add_many(new, by, named, load=None, why=""):
    """
    The same for many, [(a sample, the changes to it, its key)]; all else as in save_beetles. More than one of them can be in the same new
    vial: then the first one says all about that.
    """
    with saving():
        _only_when_entered_here()
        named = _keep(named, {its["scientificName"][1] for _, its, _ in new if "scientificName" in its})
        values = [_set(changes, sample.vial.event, sample.vial, sample, sample.current) for sample, changes, _ in new]
        vials, of_new_events = {}, []
        for (sample, _, _), its in zip(new, values):
            vial, event = sample.vial, sample.vial.event
            if vial._state.adding and id(vial) not in vials:
                vials[id(vial)] = vial
                if event._state.adding or its.keys() & OF_AN_EVENT:
                    event.pk, event._state.adding = None, True
                    of_new_events.append(vial)
        for vial, event in zip(of_new_events, _save_events([(vial.event, OF_AN_EVENT) for vial in of_new_events])):
            vial.event = event
        _save_new([*vials.values()])
        entered_by, entered_on, said = name_of(by), timezone.localdate(), []
        for sample, _, _ in new:
            sample.entered_by, sample.entered_on = entered_by, entered_on
        Sample.objects.bulk_create([sample for sample, _, _ in new], batch_size=AT_ONCE)
        for (sample, _, _), its in zip(new, values):
            one = sample.current
            one.sample, one.name = sample, named.get(one.scientificName)
            one.taxon = one.name and one.name.taxon
            about_it = {field for field in OF_AN_IDENTIFICATION if getattr(one, field)}
            if about_it - {*WHO_AND_WHEN} or about_it & its.keys():   # who and when say nothing when they only came along from the last one
                said.append(one)
        Identification.objects.bulk_create(said, batch_size=AT_ONCE)
        added = [(Update.VIAL, vial.pk, None) for vial in vials.values()] + [(Update.BEETLE, sample.pk, once) for sample, _, once in new]
        Update.objects.bulk_create((Update(table=table, number=number, kind=Update.Kind.ADDED, by=by, load=load, why=why, once=once)
                                    for table, number, once in added), batch_size=AT_ONCE)


# To another vial, out, and back

def _taken_from(sample, count, theirs, by, once):
    """A new sample with this many beetles of this one, for now in the same vial. All that is said about them is still said."""
    names.hold(sample.identifications)   # before we read them: a species that somebody decides in between would never reach the new one
    new, said = copy(sample), list(sample.identifications.order_by("pk"))
    theirs, others = share(sample.sex, sample.individualCount, count, theirs)
    values = _set({"individualCount": (sample.individualCount, sample.individualCount - count), "sex": (sample.sex, others)}, sample)
    sample.save(update_fields=["individualCount", "sex"])
    new.pk, new._state.adding, new.individualCount, new.sex = None, True, count, theirs
    new.entered_by, new.entered_on = name_of(by), timezone.localdate()
    new.save()
    for one in said:
        one.pk, one.sample = None, new
    Identification.objects.bulk_create(said)
    Update.objects.create(table=Update.BEETLE, number=sample.pk, kind=Update.Kind.UPDATED, by=by, values=values)
    Update.objects.create(table=Update.BEETLE, number=new.pk, kind=Update.Kind.ADDED, by=by, once=once, values={"taken": [None, f"Record {sample.pk}"]})
    return Sample.objects.select_related("vial__event", "vial__project").get(pk=new.pk)


def move(pk, to, by, preparations="", some=None, once=None):
    """
    Put a beetle in another vial. `to` is the number of one that is there, or NEXT for a new one, or None for a pin or a slide.
    What is new comes from the same collecting event, and has all that was said about the vial, but `preparations`: how it is
    kept now. With `some`, (how many, their sex), only that many go: they get a record number of their own, and the others stay where
    they are; `once` is the key of the form then, as in add(). Returns the sample that went.
    """
    with saving():
        _only_when_entered_here()
        sample = Sample.objects.select_related("vial__event", "vial__project").get(pk=pk)
        if some:
            sample = _taken_from(sample, *some, by, once)
            pk = sample.pk
        before = sample.vial
        if to in (NEXT, None):
            after = copy(before)
            after.pk, after._state.adding, after.number, after.preparations = None, True, to, preparations
            _save_new([after])
            Update.objects.create(table=Update.VIAL, number=after.pk, kind=Update.Kind.ADDED, by=by)
        else:
            after = Vial.objects.select_related("event", "project").get(number=to)
        sample.vial = after
        sample.save(update_fields=["vial"])
        said = [{field: readable(getattr(vial.event if field in OF_AN_EVENT else vial, field)) for field in OF_ITS_VIAL} for vial in (before, after)]
        Update.objects.create(table=Update.BEETLE, number=pk, kind=Update.Kind.UPDATED, by=by, values={
            "vial": [str(before), str(after)], **{field: [one[field] for one in said] for field in OF_ITS_VIAL if said[0][field] != said[1][field]}})
        if before.number is None and not before.samples.exists():   # it was on this pin alone, so what happened to the pin happened to it
            Update.objects.filter(table=Update.VIAL, number=before.pk).exclude(kind=Update.Kind.ADDED).update(table=Update.BEETLE, number=pk)
            before.delete()
            if not before.event.vials.exists():
                before.event.delete()
        else:
            Update.objects.create(table=Update.VIAL, number=before.pk, kind=Update.Kind.UPDATED, by=by, values={"moved": [f"Record {pk}", str(after)]})
        return sample


def remove(pk, why, by):
    """
    Take a sample out, because it was entered twice, or it is lost. It is in no list and no count any more, but it keeps its
    numbers, so that nothing else ever gets them, and it can be put back.
    """
    remove_many([pk], why, by)


def remove_many(records, why, by, load=None):
    """The same for many."""
    with saving():
        there = [*Sample.objects.filter(pk__in=records, gone_since=None).values_list("pk", flat=True)]
        Sample.objects.filter(pk__in=there).update(gone_since=timezone.now())
        Update.objects.bulk_create((Update(table=Update.BEETLE, number=pk, kind=Update.Kind.GONE, why=why, by=by, load=load) for pk in there), AT_ONCE)


def put_back(pk, by):
    """Says whether it was out."""
    with saving():
        was_out = Sample.objects.filter(pk=pk, gone_since__isnull=False).update(gone_since=None)
        if was_out:
            Update.objects.create(table=Update.BEETLE, number=pk, kind=Update.Kind.BACK, by=by)
        return bool(was_out)


def name_of(user):
    """The name of an account the way the lab writes names: "Doe, Jane"."""
    return ", ".join(filter(None, (user.last_name, user.first_name))) or shown_name(user.username)


def readable(value):
    """A value the way an Update keeps it: so that it can still be read when what it stands for is gone."""
    if isinstance(value, date):
        return "always" if value == LONG_AGO else value.isoformat()
    if isinstance(value, tuple):
        return shown.coordinates(value)
    if isinstance(value, Project):
        return value.name
    if hasattr(value, "valid_species_id"):
        return f"{names.full_name(value)} [{value.valid_species_id}]"
    return value
