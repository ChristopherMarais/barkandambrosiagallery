"""Made-up samples, for the tests of this app and for the command made_up_samples. (Not named test_*.py: it holds no tests.)"""
import sqlite3

from django.contrib.auth import get_user_model

from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.models import Taxon as Species

from .at_the_lab import RECORDS, TABLES
from .models import LONG_AGO, Event, Identification, Project, Sample, Vial


def make_species(name="Madeupus exemplum", **fields):
    """A row in the gallery's species list."""
    found = Species.objects.filter(scientific_name=name).first()
    genus, _, species = name.partition(" ")
    return found or Species.add_root(**{"valid_species_id": f"made-up {name}", "scientific_name": name, "genus": genus, "species": species,
                                        "tribe": "Madeupini", "subfamily": "Madeupinae"} | fields)


def make_sample(vial=None, species=None, public=True, **fields):
    """
    A sample with everything around it. Each field goes where it belongs: country to the collecting event, preparations to the
    vial, sex to the sample, identifiedBy to the identification. `vial` is a vial number; when there is one with this number
    already, the sample goes into it. `species` is a name in the gallery's species list, which is added if it is not there.
    """
    def of(model):
        names = {name for field in model._meta.concrete_fields for name in (field.name, field.attname)}
        return {name: fields.pop(name) for name in names & set(fields)}

    own, said = of(Sample), of(Identification)   # this order: "id" is the record number
    if species:
        said = {"taxon": make_species(species), "scientificName": species} | said
    found = Vial.objects.filter(number=vial).first() if vial else None
    if found is None:
        if isinstance(fields.get("project"), str):
            fields["project"] = Project.objects.get_or_create(name=fields["project"])[0]
        about = {"public_from": LONG_AGO if public else None} | of(Vial)
        found = Vial.objects.create(number=vial, event=Event.objects.create(**of(Event)), **about)
    assert not fields, f"no place for {', '.join(fields)}"
    sample = Sample.objects.create(vial=found, **own)
    if said:
        Identification.objects.create(sample=sample, **said)
    return sample


def lab_file(tables, change=None):
    """
    A made-up copy of the lab's database, as the bytes of an SQLite file. `tables` is {the lab's name of a table: rows as
    {column: value}}; the other tables are there, but empty. A sample is public unless uffeIsPublic says something else.
    `change` is a last bit of SQL.
    """
    copy = sqlite3.connect(":memory:")
    for name, table in TABLES.items():
        copy.execute(f"CREATE TABLE {name} ({', '.join((table.number, *table.columns, *table.left_out))})")
        for row in tables.get(name, ()):
            if name == RECORDS:
                row = {"uffeIsPublic": 1, "uffeDaysUntilPublic": 0} | row
            copy.execute(f"INSERT INTO {name} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    if change:
        copy.executescript(change)
    copy.commit()
    return copy.serialize()


def person(name, *switches):
    """An account with these switches given to it."""
    user = get_user_model().objects.create_user(name, password="pw")
    AreaGrant.objects.bulk_create([AreaGrant(user=user, area=key) for key in switches])
    return user
