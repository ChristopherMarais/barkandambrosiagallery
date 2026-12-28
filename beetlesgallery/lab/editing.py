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
Every save is written down as an Update: who, when, and what each value was before.

What is new starts as a sample that is not in the database yet (new_vial, new_beetle). What people fill in are changes to that
one, so that everything goes the same way (add).

A beetle can go to another vial (move), also some of several that are one sample, and be taken out (remove) and put back. Nothing is
ever deleted that somebody could miss.
"""
from contextlib import contextmanager
from copy import copy
from datetime import date

from django.core.management.color import no_style
from django.db import connection, transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from beetlesgallery.beetles_app.player_names import shown_name

from . import links, locking, names, shown
from .darwin_core import share
from .models import LONG_AGO, Event, Identification, Load, Project, Sample, SwitchDay, Update, Vial

# The table that each field is in. A place on Earth is one thing here (Event.coordinates)
TABLE_OF = {field.name: table for table in (Event, Vial, Sample, Identification) for field in table._meta.concrete_fields} | {"coordinates": Event}
OF_AN_EVENT = {field for field, table in TABLE_OF.items() if table is Event}
# All that is said about a beetle by the vial that it is in
OF_ITS_VIAL = [field for field, table in TABLE_OF.items() if table in (Event, Vial) and field not in (
    "number", "event", "decimalLatitude", "decimalLongitude", "first_day", "last_day")]
OF_AN_IDENTIFICATION = [field.name for field in Identification._meta.concrete_fields
                        if field.name not in ("id", "sample", "name", "is_current")]
WHO_AND_WHEN = ("identifiedBy", "dateIdentified")
OWNER = ("rightsHolder", "ownerInstitutionCode", "institutionCode", "collectionCode")
# What nearly all vials from one collecting event have in common. Not the species, the number of beetles, the field number or the
# lab notes: nobody would notice a wrong one that came along by itself.
IN_COMMON = ("project", "associatedTaxa", "preparations", "storageLocation", *OWNER)
NEXT = "next"   # instead of a vial number: the next free one. Which one that is, is only known while the vial is saved
AGAIN = "again"   # in an update: somebody looked at the beetle again. [the identification that counted, the one that counts now]
TOO_LONG = 2 ** 31 - 1   # what the lab's own database made of a number that did not fit


class Closed(Exception):
    """Samples are still entered at the lab's own site, so nothing new gets a number here."""


class Clash(Exception):
    """This field says something else than whoever wants to change it thinks. That cannot happen to who looked inside `saving`."""


# The switch day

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
        vial = Vial.objects.select_related("event", "project").get(pk=pk)
        event = vial.event
        if "number" in changes:
            _only_when_entered_here()
        if changes.get("number", (None, None))[1] == NEXT:   # when it has the highest one, that is the next free one too
            changes = {**changes, "number": (changes["number"][0], _next(vial))}
        values = _set(changes, event, vial)
        if not values:
            return 0
        of_the_event = {field: value for field, value in values.items() if field in OF_AN_EVENT}
        others = list(event.vials.exclude(pk=vial.pk)) if of_the_event else []
        if of_the_event:
            if only_this and others:
                event.pk, event._state.adding, others = None, True, []   # a copy of it, with what is different
            vial.event = _save_event(event)
        _save(vial)
        Update.objects.bulk_create(
            [Update(table=Update.VIAL, number=vial.pk, kind=Update.Kind.UPDATED, values=values, by=by)]
            + [Update(table=Update.VIAL, number=other.pk, kind=Update.Kind.UPDATED, values=of_the_event, by=by) for other in others])
        return 1 + len(others)


def _given_up():
    """
    The updates of vials that became a pin or a slide. The number that such a vial had is on a label somewhere, and images can have
    it. But one that somebody corrected was a typing mistake, and nobody has it.
    """
    return Update.objects.filter(table__in=Update.HERE, values__number__1=None)


def highest(but):
    """The highest vial number that there ever was, but for the one that this vial has now: that can be a typing mistake."""
    now = Vial.objects.filter(number__lt=TOO_LONG).exclude(pk=but.pk).aggregate(highest=Max("number"))["highest"] or 0
    return max(number for number in (now, *_given_up().values_list("values__number__0", flat=True)) if number < TOO_LONG)


def _next(vial):
    """The next free number, for this vial. One that is on an image already is on a vial somewhere that is not here yet."""
    number = highest(but=vial) + 1
    while links.is_on_an_image(number):
        number += 1
    return number


def is_taken(number, vial):
    """Whether another vial than this one has the number."""
    return number is not None and Vial.objects.filter(number=number).exclude(pk=vial.pk).exists()


def was_taken(number, vial):
    """Whether another vial than this one had it before."""
    return _given_up().filter(values__number__0=number).exclude(table=Update.VIAL, number=vial.pk).exists()


def _save(vial):
    """With a number that no other vial has, and its project."""
    if vial.number == NEXT:
        vial.number = _next(vial)
    elif is_taken(vial.number, vial):
        raise Clash("number")
    if vial.project and vial.project._state.adding:
        vial.project = Project.called(vial.project.name) or Project.objects.create(name=vial.project.name)
    vial.save()


def twin_of(event):
    """Another event that says exactly the same, and enough to be sure that it is the same one. Else None."""
    event.derive()
    if not event.is_known:
        return None
    same = {field.name: getattr(event, field.name) for field in Event._meta.concrete_fields if not field.primary_key}
    return Event.objects.filter(**same).exclude(pk=event.pk).order_by("pk").first()


def _save_event(event):
    """Save it. When it has a twin, the vials belong to that one from now on."""
    if twin := twin_of(event):
        if event.pk:
            event.vials.update(event=twin)
            event.delete()
        return twin
    event.save()
    return event


def save_beetle(pk, changes, by, name=None):
    """
    Correct what is said about a beetle: how many, which sex and so on, and what it is and who says so. When the name given is
    among the changes, `name` is its Name (names.typed_here), or None when it is not identified. Says whether anything changed.
    """
    with saving():
        sample = Sample.objects.get(pk=pk)
        said = sample.current or Identification(sample=sample)
        values = _set(changes, sample, said)
        if not values:
            return False
        # Of an identification only what is changed here: somebody can decide about its name at the same time
        about_it = [field for field in values if field in OF_AN_IDENTIFICATION]
        if "scientificName" in values:
            was, said.name = said.taxon, name and names.keep(name)
            said.taxon = said.name and said.name.taxon
            about_it += ["name", "taxon"]   # also when the species stays the same: what somebody decides now is about the old name
            if said.taxon != was:
                values["taxon"] = [readable(was), readable(said.taxon)]
        if any(TABLE_OF[field] is Sample for field in values):
            sample.save()
        if about_it:
            said.save(update_fields=None if said._state.adding else about_it)
        Update.objects.create(table=Update.BEETLE, number=pk, kind=Update.Kind.UPDATED, by=by, values=values)
        return True


def identify_again(pk, said, by, name):
    """
    Somebody looked at the beetle again. What they say counts from now on, {field: value} with the Name of what they typed, and
    what it was said to be before stays as an earlier identification.
    """
    with saving():
        sample = Sample.objects.get(pk=pk)
        before = sample.current
        name = names.keep(name)   # before anything about an identification: who decides about a name does it in that order too
        if before:
            Identification.objects.filter(pk=before.pk).update(is_current=False)
        now = Identification.objects.create(sample=sample, name=name, taxon=name.taxon, **said)
        both = {field: [readable(getattr(one, field)) for one in (before or Identification(), now)] for field in OF_AN_IDENTIFICATION}
        Update.objects.create(table=Update.BEETLE, number=pk, kind=Update.Kind.UPDATED, by=by, values={
            AGAIN: [before and before.pk, now.pk], **{field: [was, became] for field, (was, became) in both.items() if was != became}})


# Adding

def new_vial(like=None):
    """
    A beetle in a vial that is not here yet. `like` is the record number of a sample in another vial: then this one is from the
    same collecting event, and what nearly all vials from one event have in common is filled in.
    """
    if like is None:
        whose = Vial.objects.exclude(rightsHolder="").values(*OWNER).annotate(times=Count("pk")).order_by("-times", *OWNER)
        return _new(Vial(number=NEXT, event=Event(), **(whose.values(*OWNER).first() or {})))
    like = Sample.objects.select_related("vial__event", "vial__project").get(pk=like)
    vial = Vial(event=like.vial.event, **{field: getattr(like.vial, field) for field in IN_COMMON})
    vial.number = like.vial.number and NEXT
    vial.public_from = timezone.now().date() if like.vial.is_public else like.vial.public_from
    return _new(vial, like)


def new_beetle(beside):
    """Another beetle in the vial of the sample with this record number."""
    beside = Sample.objects.select_related("vial__event").get(pk=beside)
    return _new(beside.vial, beside)


def _new(vial, like=None):
    """Who says what it is, and since when, is nearly always the same for the next one."""
    sample, said = Sample(vial=vial), like and like.current
    sample.current = Identification(**{field: getattr(said, field) for field in WHO_AND_WHEN} if said else {})
    return sample


def add(sample, changes, by, name=None, once=None):
    """
    Add a sample that new_vial or new_beetle made, with these changes to it. `name` is the Name of what the beetle is. `once` is the
    key of the form that it comes from: nothing else can be added with the same one.
    """
    with saving():
        _only_when_entered_here()
        vial, event, said = sample.vial, sample.vial.event, sample.current
        values = _set(changes, event, vial, sample, said)
        if vial._state.adding:
            if event._state.adding or values.keys() & OF_AN_EVENT:
                event.pk, event._state.adding = None, True
                vial.event = _save_event(event)
            _save(vial)
            Update.objects.create(table=Update.VIAL, number=vial.pk, kind=Update.Kind.ADDED, by=by)
        sample.entered_by, sample.entered_on = name_of(by), timezone.localdate()
        sample.save()
        said.sample, said.name = sample, name and names.keep(name)
        said.taxon = said.name and said.name.taxon
        about_it = {field for field in OF_AN_IDENTIFICATION if getattr(said, field)}
        if about_it - {*WHO_AND_WHEN} or about_it & values.keys():   # who and when say nothing when they only came along from the last one
            said.save()
        Update.objects.create(table=Update.BEETLE, number=sample.pk, kind=Update.Kind.ADDED, by=by, once=once)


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
            _save(after)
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
    with saving():
        if Sample.objects.filter(pk=pk, gone_since=None).update(gone_since=timezone.now()):
            Update.objects.create(table=Update.BEETLE, number=pk, kind=Update.Kind.GONE, why=why, by=by)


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
