"""
Editing samples here (docs/samples.md, "Editing samples").

That starts on the switch day. Until then samples are entered at the lab's own site, and every copy of its database that is
loaded makes all samples again, so nobody can edit them here. After it no copies are loaded any more.

People edit two things: a vial, with all about the collecting event it comes from, and a beetle in it, with what it is said to
be. What they save is {field: (what it is now, what it should be)}, only of the fields they changed. So two people can work on the
same vial. When both changed the same field, forms.py tells the second one, who decides. To look at what somebody typed and to
save it is one step for that, inside `saving`.
Every save is written down as an Update: who, when, and what each value was before.
"""
from contextlib import contextmanager
from datetime import date

from django.core.management.color import no_style
from django.db import connection, transaction

from . import locking, names, shown
from .models import LONG_AGO, Event, Identification, Load, Name, Project, Sample, SwitchDay, Update, Vial

OF_AN_EVENT = {field.name for field in Event._meta.concrete_fields if field.editable and not field.primary_key} | {"coordinates"}
OF_AN_IDENTIFICATION = [field.name for field in Identification._meta.concrete_fields
                        if field.name not in ("id", "sample", "name", "is_current")]


class Closed(Exception):
    """Samples are still entered at the lab's own site."""


class Clash(Exception):
    """This field says something else than whoever wants to change it thinks. That cannot happen to who looked inside `saving`."""


# The switch day

def is_open():
    return SwitchDay.objects.exists()


def start(by=None):
    """
    From now on samples are entered here, with numbers that go on from those of the lab. A copy that waits to be loaded is
    discarded.
    """
    with transaction.atomic():
        locking.for_a_load(wait=False)
        waiting = (Load.State.CHECKING, Load.State.CHECKED)
        for pk in Load.objects.filter(state__in=waiting).values_list("pk", flat=True):
            Load.move(pk, waiting, Load.State.DISCARDED)
        _, is_new = SwitchDay.objects.get_or_create(defaults={"by": by})
        if is_new:
            with connection.cursor() as cursor:
                for line in connection.ops.sequence_reset_sql(no_style(), [Event, Vial, Sample, Identification, Name]):
                    cursor.execute(line)


def can_go_back():
    """Only as long as nobody has saved anything here: the next copy of the lab's database would undo it."""
    return is_open() and not Update.objects.filter(load=None).exists()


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
        if not SwitchDay.objects.select_for_update():
            raise Closed
        yield


def _set(changes, thing_of):
    """
    Make these changes, to `thing_of(field)`. Returns the things that are different now, still to be saved, and
    {field: [what it was, what it is now]}, as an Update keeps it.
    """
    things, values = {}, {}
    for field, (seen, wanted) in changes.items():
        thing = thing_of(field)
        now = getattr(thing, field)
        if now == wanted:
            continue
        if now != seen:
            raise Clash(field)
        setattr(thing, field, wanted)
        things[id(thing)] = thing
        values[field] = [readable(now), readable(wanted)]
    return list(things.values()), values


def save_vial(pk, changes, by, only_this=False):
    """
    Change a vial. What is said about its collecting event is the same for all vials from it, so they change too, unless this is
    about `only_this` one: then it gets an event of its own. Says how many vials are different now.
    """
    with saving():
        vial = Vial.objects.select_related("event", "project").get(pk=pk)
        event = vial.event
        _, values = _set(changes, lambda field: event if field in OF_AN_EVENT else vial)
        if not values:
            return 0
        of_the_event = {field: value for field, value in values.items() if field in OF_AN_EVENT}
        others = list(event.vials.exclude(pk=vial.pk)) if of_the_event else []
        if of_the_event:
            if only_this and others:
                event.pk, event._state.adding, others = None, True, []   # a copy of it, with what is different
            vial.event = _save_event(event)
        if vial.project and vial.project._state.adding:
            vial.project = Project.called(vial.project.name) or Project.objects.create(name=vial.project.name)
        vial.save()
        Update.objects.bulk_create(
            [Update(table=Update.VIAL, number=vial.pk, kind=Update.Kind.UPDATED, values=values, by=by)]
            + [Update(table=Update.VIAL, number=other.pk, kind=Update.Kind.UPDATED, values=of_the_event, by=by) for other in others])
        return 1 + len(others)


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
        things, values = _set(changes, lambda field: said if field in OF_AN_IDENTIFICATION else sample)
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
        for thing in things:
            thing.save(update_fields=about_it if thing is said and not said._state.adding else None)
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
        Update.objects.create(table=Update.BEETLE, number=pk, kind=Update.Kind.UPDATED, by=by,
                              values={field: [was, became] for field, (was, became) in both.items() if was != became})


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
