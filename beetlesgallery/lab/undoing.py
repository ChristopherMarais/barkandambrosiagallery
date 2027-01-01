"""
Take back what a table did (tables.py, adding.py; docs/samples.md, "Many samples at once").

Each update that it made is in the history of its vial or beetle, so nothing else is kept for this. A field goes back to what it said before,
as long as it still says what the table made of it, and samples that it added are taken out of the database. What somebody has updated since
stays as it is, and the page says so. New samples that stay can then be removed (editing.remove): nobody loses what they did, because each of them can
be put back.
"""
import re
from collections import defaultdict
from datetime import date
from typing import NamedTuple

from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Concat

from beetlesgallery.beetles_app.models import Taxon
from beetlesgallery.beetles_app.player_names import shown_name

from . import editing, locking, shown, storage
from .cells import LISTED
from .editing import AGAIN, TABLE_OF, readable
from .models import LONG_AGO, Event, Identification, Load, Name, Project, Sample, Update, Vial
from .tables import places_of


def undo(pk, by, rest=False):
    """
    Undo the table with this number, and say what happened. None when it is not there to be undone: somebody was first. As long as some of its
    new samples stay it is still saved: somebody can undo another table first, or remove the `rest`.
    """
    with transaction.atomic():
        locking.for_a_load(wait=False)
        load = Load.objects.defer("content").filter(pk=pk, kind__in=Load.TABLES, state=Load.State.LOADED).first()
        if load is None:
            return None
        with editing.saving():
            about = {"by": shown_name(by.username)} | (_take_out(load, by, rest) if load.kind == Load.Kind.NEW else _turn_back(load, by))
            storage.take_back(load.report.get("places", []), by, f"Undone: {load.file_name}")
        report = load.report | {"undone": about}
        if about["stays"].get("samples"):
            Load.objects.filter(pk=pk).update(report=report)
        else:
            Load.move(pk, [Load.State.LOADED], Load.State.UNDONE, report=report)
        return about


def _some(places, **more):
    return more | {"count": len(places), "first": places[:LISTED]}


# New samples

class WhatCanGo(NamedTuple):
    vials: set     # their ids
    records: set
    stay: dict     # {a sample that somebody has updated since, or that is in a vial with one: the id of its vial}

    @property
    def count(self):
        """How many samples can go, and how many stay."""
        return len(self.records), len(self.stay)


def what_can_go(load):
    """
    Of the samples that a table added, those that nobody has updated since. All that is in the same new vial goes, or stays. One that somebody
    removed is out already, but it can be put back.
    """
    vials, records = ({*load.updates.filter(table=about, kind=Update.Kind.ADDED).values_list("number", flat=True)} for about in Update.HERE)
    in_them, removed = defaultdict(set), set()
    for record, vial, gone_since in Sample.objects.filter(Q(vial__in=vials) | Q(pk__in=records)).values_list("pk", "vial", "gone_since"):
        in_them[vial].add(record)
        removed |= {record} if gone_since else set()
    since = Update.objects.exclude(load=load).exclude(load__state=Load.State.UNDONE)   # what is undone is not there any more
    touched = {about: {*since.filter(table=about, number__in=there).values_list("number", flat=True)}
               for about, there in ((Update.VIAL, vials), (Update.BEETLE, {record for some in in_them.values() for record in some}))}
    kept = {vial for vial in vials if vial in touched[Update.VIAL] or in_them[vial] & touched[Update.BEETLE] or in_them[vial] - records}
    stay = {record: vial for vial, its in in_them.items() for record in its & records if vial in kept or vial not in vials and record in touched[Update.BEETLE]}
    return WhatCanGo(vials - kept, records - stay.keys(), {record: vial for record, vial in stay.items() if record not in removed})


def _take_out(load, by, rest):
    """
    What can go is taken out of the database, with all that is said about it. No other vial gets the numbers that went: people may have written them
    on the vials (editing.py). With `rest`, what stays is removed. Says what happened, also when somebody undid a part of this table before.
    Who added it, and who took it out, stays written down. But not under its id: after "Undo" of the switch day another one can get that.
    """
    vials, records, stay = what_can_go(load)
    places, before = [*places_of(stay.values()).values()], load.report.get("undone", {"vials": 0, "beetles": 0, "numbers": []})
    there = Vial.objects.filter(pk__in=vials)
    events, numbers = [*there.values_list("event", flat=True)], {*there.exclude(number=None).values_list("number", flat=True)}
    numbers |= shown.of_ranges(before["numbers"])
    Sample.objects.filter(pk__in=records).delete()
    Vial.objects.filter(pk__in=vials).delete()
    Event.objects.filter(pk__in=events, vials=None).delete()
    Project.objects.filter(pk__in=load.report["projects"], vials=None).delete()
    out = {Update.VIAL: vials, Update.BEETLE: records}
    Update.objects.bulk_create((Update(table=table, number=number, kind=Update.Kind.GONE, why=f"Undone: {load.file_name}", by=by, load=load)
                                for table, numbers in out.items() for number in numbers), editing.AT_ONCE)
    Update.objects.filter(Q(*(Q(table=table, number__in=numbers) for table, numbers in out.items()), _connector=Q.OR)).update(
        table=Concat(Value(Update.TAKEN_OUT), "table"), once=None)
    if rest:
        editing.remove_many(stay, f"Undone: {load.file_name}", by, load)
    if rest or not stay:   # without the keys of the rows the same ones make new samples again (adding.py)
        load.updates.exclude(once=None).update(once=None)
    return {
        "vials": before["vials"] + len(vials), "beetles": before["beetles"] + len(records), "numbers": shown.in_ranges(numbers),
        "given": shown.in_ranges(numbers & shown.of_ranges(load.report["numbers"])),   # by us, so they are not in the file
        "stays": _some([], samples=0) if rest else _some(places, samples=len(stay)), "removed": _some(places if rest else [], samples=len(stay) if rest else 0)}


# What was updated

def _turn_back(load, by):
    updates, why = {table: [*load.updates.filter(table=table).order_by("pk")] for table in Update.HERE}, f"Undone: {load.file_name}"
    vials, stays = _vials_back(updates[Update.VIAL], by, load, why)
    beetles, stay_too = _beetles_back(updates[Update.BEETLE], by, load, why)
    return {"vials": len(vials), "beetles": len(beetles), "stays": _some(stays + stay_too)}


def raw(field, value):
    """A value that an update has kept (the opposite of editing.readable)."""
    if field == "public_from":
        return value and (LONG_AGO if value == "always" else date.fromisoformat(value))
    if field == "coordinates":
        return value and tuple(map(float, value.split(", ")))
    if field == "project":
        return value and (Project.called(value) or Project(name=value))
    return value


def _vials_back(updates, by, load, why):
    """(the ids of the vials that are different now, what stays: [a field in words, what it says, where])"""
    vials, places = Vial.objects.select_related("event", "project").in_bulk([one.number for one in updates]), places_of([one.number for one in updates])
    changes, stays = {}, []
    for update in updates:
        vial = vials.get(update.number)
        changes[update.number], its = _as_it_was(update.values, {Vial: vial, Event: vial and vial.event})
        stays += [[*said, places.get(update.number)] for said in its]
    return editing.save_vials({pk: its for pk, its in changes.items() if its}, by, only_these=True, load=load, why=why), stays


def _as_it_was(values, things):
    """
    Of an update, with the thing that each table has now: ({a field: (what it is now, what it was)} of what still says what the update
    made of it, and [a field in words, what it says now] of the others).
    """
    changes, stays = {}, []
    for field, (was, became) in values.items():
        thing = things.get(TABLE_OF[field])
        now = thing and getattr(thing, field)
        if thing and readable(now) == became:
            changes[field] = now, raw(field, was)
        else:
            stays.append([shown.OURS[field], shown.in_words(field, readable(now))])
    return changes, stays


def _beetles_back(updates, by, load, why):
    """The same for beetles. When the table said that somebody looked at one again, that is gone, and the identification before counts."""
    records, written, different, stays = [one.number for one in updates], defaultdict(dict), [], []
    samples = Sample.objects.in_bulk(records)
    current = {said.sample_id: said for said in Identification.objects.filter(sample__in=records, is_current=True).select_related("taxon")}
    since = Update.objects.filter(table=Update.BEETLE, number__in=records, values__has_key=AGAIN, pk__gt=max((one.pk for one in updates), default=0))
    looked_at_since = {*since.values_list("number", flat=True)}   # what counts for these is not what the table was about
    names = Name.objects.select_for_update().order_by("pk").in_bulk({one.values["name"][0] for one in updates if "name" in one.values} - {None})
    for update in updates:
        pk = update.number
        said = None if pk in looked_at_since else current.get(pk)
        values, its_name, again = dict(update.values), update.values.get("name"), update.values.get(AGAIN)
        for one in ("name", AGAIN, "taxon"):   # the species follows from the name
            values.pop(one, None)
        changes, its = _as_it_was(values, {Sample: samples[pk], Identification: said})
        if again:
            if its or said.pk != again[1]:
                stays.append(["Identification", said.scientificName if said else "", ["record", pk]])
                continue
            before = Identification.objects.filter(pk=again[0])
            said.delete()
            before.update(is_current=True)
            now = before.select_related("taxon").first() or Identification()
            written[pk] |= {AGAIN: again[::-1]} | _differences(said, now)
            continue
        stays += [[*one, ["record", pk]] for one in its]
        if "scientificName" in changes:
            species, name = said.taxon, names.get(its_name[0]) if its_name else None
            said.name, said.taxon = name, name.taxon if name else _species_in(update.values.get("taxon", [readable(species)])[0])
            if said.taxon != species:
                written[pk]["taxon"] = [readable(species), readable(said.taxon)]
        for thing in (samples[pk], said):
            fields = [field for field in changes if isinstance(thing, TABLE_OF[field])]
            for field in fields:
                now, was = changes[field]
                setattr(thing, field, was)
                written[pk][field] = [readable(now), readable(was)]
            different += [(thing, fields)] if fields else []
    editing.save_fields(different)
    return editing.write_down(Update.BEETLE, written, by, load, why), stays


def _differences(before, now):
    both = {field: [readable(getattr(one, field)) for one in (before, now)] for field in editing.OF_AN_IDENTIFICATION}
    return {field: [was, became] for field, (was, became) in both.items() if was != became}


def _species_in(text):
    """The entry of our list in what an update has kept: "Fictus minor Doe, 1900 [its species ID]"."""
    found = re.search(r"\[([^\[\]]+)\]$", text or "")
    return found and Taxon.objects.filter(valid_species_id=found[1]).first()
