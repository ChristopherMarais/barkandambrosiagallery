"""
Fill the tables of the lab's samples with made-up ones, to try the Samples section with: on a staging site that anybody may get
into, where the lab's own samples never go (docs/staging.md), or on your own computer.

Some have the number of a specimen that has images here, so that there is something to see where samples and images meet.
Most of these are the species of the image, a few are another species or only a genus. A few names have a typing error, or are
of a species that does not exist, so that there is something to decide in Samples, Names. Everything else is invented.

They come in as two copies of the lab's database, through the same loader as real ones, so they have a history too. After that
the switch day is there (editing.py), so that editing them can be tried as well, and every superuser sees them (areas.py,
SAMPLES_FOR).
"""
import random
from datetime import date, datetime, timedelta
from itertools import count

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from beetlesgallery.beetles_app import staging
from beetlesgallery.beetles_app.areas import SAMPLES_FOR
from beetlesgallery.beetles_app.models import AccessDefault, Beetles
from beetlesgallery.beetles_app.models import Taxon as Species
from beetlesgallery.lab import editing, loading, storage
from beetlesgallery.lab.models import Load, Sample
from beetlesgallery.lab.testing import lab_file

WITH_IMAGES, WITHOUT_IMAGES = 160, 140
OWN_NUMBERS = 500_000   # far above the numbers on real vials, so that these never belong to an image by accident

COUNTRIES = [   # with their UN and ISO codes, and roughly the middle of the country
    ("United States", "840", "USA", 39, -98), ("Brazil", "076", "BRA", -10, -53), ("Thailand", "764", "THA", 15, 101),
    ("South Africa", "710", "ZAF", -29, 25), ("Czechia", "203", "CZE", 50, 15)]
PEOPLE = [("aexample", "Ann Example"), ("bexample", "Ben Example"),
          ("cexample", "Cleo Example"), ("cexample", "Cyril Example")]   # one user name, two people: the lab has that too
PLACES = ["Example Creek", "Example Forest", "Example Garden", "Example Hill", "Example Lake"]
PROJECTS = ["Example survey", "Example garden project", "Example teaching set"]
WAYS = ["Trap", "Hand collecting", "Reared from wood"]
HOSTS = ["Acer", "Persea", "Pinus", "Quercus", None]
KEPT_IN = ["ethanol 95%", "pinned", "frozen"]
KEPT_AT = [None, None, "Example museum", "Example institute"]   # the first of these two is on the list of places (storage.py), and the vials with a number of our own are in boxes
STORAGE = {"Example museum": ()} | {f"Example lab > Freezer {1 + box // 2} > Box {1 + box}": [[OWN_NUMBERS + 50 * box, OWN_NUMBERS + 50 * box + 49]] for box in range(4)}

# What was different when the second copy was made
LATER = """
UPDATE resources SET locality = locality || ', north side', dateLastModified = '2021-05-06 09:30:00' WHERE uffeID % 9 = 0;
UPDATE resources SET individualCount = '2', editedByUser = 'bexample', dateLastModified = '2021-05-07 14:00:00' WHERE uffeID % 14 = 0;
DELETE FROM resources WHERE uffeID % 60 = 0;
"""


class Command(BaseCommand):
    help = "Staging or your own computer only: fill the empty tables of the lab's samples with made-up ones."

    def handle(self, *args, **options):
        if not (settings.STAGING or settings.DEBUG):
            raise CommandError("Made-up samples are for the staging site or your own computer: nothing was changed.")
        if settings.STAGING and not staging.is_public():
            self.stdout.write("No made-up samples: this staging site may hold a copy of the lab's own (Samples, Data, Load samples).")
            return
        if Sample.objects.exists():
            raise CommandError("There are samples here already: nothing was changed.")
        tables = make_up(random.Random(898))   # the same ones every time
        for name, change in [(f"{staging.MADE_UP_SAMPLES} 1.sqlite", None), (f"{staging.MADE_UP_SAMPLES} 2.sqlite", LATER)]:
            content, report = loading.take(lab_file(tables, change))
            load = Load.objects.create(file_name=name, state=Load.State.LOADING, content=content, report=report)
            loading.bring_in(load.pk)
            load.refresh_from_db()
            if load.state != Load.State.LOADED:
                raise CommandError(load.problem)
        editing.start()
        storage.add(STORAGE, None)
        for only_for_one in AccessDefault.objects.filter(key=SAMPLES_FOR):
            only_for_one.delete()
        self.stdout.write(self.style.SUCCESS(f"{Sample.objects.count()} made-up samples."))


def make_up(rng):
    """The rows of the lab's tables: {the lab's name of the table: its rows}."""
    pictured = specimens_with_images()
    species = list(Species.objects.filter(species__gt="", pk__in=[of for _, _, of in pictured])
                   or Species.objects.filter(species__gt="")[:50])
    with_pk = {one.pk: one for one in species}
    own = count(OWN_NUMBERS)
    names, samples = {}, []

    def named(one, n=0):
        """The columns of a sample that say what it is. The name goes into the lab's species list as well."""
        name, epithet = one.scientific_name, one.species
        if n % 12 == 9:
            name, epithet = one.genus, None
        elif n % 24 == 15:
            name, epithet = name + name[-1], epithet + epithet[-1]
        elif n % 60 == 22:
            name, epithet = f"{one.genus} exemplaris", "exemplaris"
        row = names.setdefault(name, {
            "taxonID": len(names) + 1, "scientificName": name, "taxonRank": "species" if epithet else "genus",
            "taxonSubfamily": one.subfamily, "taxonTribe": one.tribe, "taxonGenus": one.genus,
            "specificEpithet": epithet, "taxonomicStatus": "accepted"})
        return {"taxonID": row["taxonID"], "scientificName": name}

    for n, (kind, number, of) in enumerate(pictured + [("vial", next(own), None) for _ in range(WITHOUT_IMAGES)]):
        beetles = [{"taxonID": 0}]   # no species: the only choice when the gallery has none either
        if species:
            one = with_pk[of] if of and n % 12 != 5 else rng.choice(species)   # now and then not what the image says
            beetles = [named(one, n)]
            if kind == "vial" and n % 6 == 0:
                beetles.append(named(rng.choice(species)))
        if n % 4 != 3:   # and else it is another vial from the same time
            event = collected(rng)
        vial = kept(rng)
        for beetle in beetles:
            samples.append(event | vial | beetle | identified(rng) | {
                "uffeVialID": number if kind == "vial" else None, "uffeID": number if kind == "uffe" else next(own)})
    return {
        "resources": samples, "taxa": list(names.values()),
        "projects": [{"projectID": n, "projectName": name, "projectNotes": "Made up"} for n, name in enumerate(PROJECTS, 1)],
        "samplingProtocols": [{"protocolID": n, "samplingProtocol": way} for n, way in enumerate(WAYS, 1)],
        "countries": [{"countryID": n, "countryName": country, "m49Code": un, "isoAlpha3Code": iso}
                      for n, (country, un, iso, _, _) in enumerate(COUNTRIES, 1)],
        "users": [{"id": n, "userID": user, "userFullName": name} for n, (user, name) in enumerate(PEOPLE, 1)],
    }


def specimens_with_images():
    """Specimens that have images here, one for each species: ("vial" or "uffe", the number, the species of the image)."""
    images = (Beetles.objects.filter(is_deleted=False, taxon__species__gt="", depicts_specimen__iregex=r"^(vial|uffe)[ _][0-9]{1,6}$")
              .order_by("taxon", "id").distinct("taxon").values_list("depicts_specimen", "taxon"))
    found = {(text[:4].lower(), int(text[5:])): of for text, of in images}
    return [(kind, number, of) for (kind, number), of in found.items()][:WITH_IMAGES]


def collected(rng):
    """Where, when, by whom and how."""
    country, _, _, latitude, longitude = rng.choice(COUNTRIES)
    way = rng.choice(WAYS)
    user, person = rng.choice(PEOPLE)
    first = date(2012, 1, 1) + timedelta(days=rng.randrange(2900))
    return {
        "recordedBy": person, "recordedByID": user, "associatedCollectors": rng.choice([None, "Dora Example"]),
        # The lab writes 00 for a day or month that is not known
        "eventDate": rng.choice([str(first)] * 7 + [f"{first:%Y-%m}-00", f"{first:%Y}-00-00", "0000-00-00"]),
        "latestDateCollected": str(first + timedelta(days=14)) if way == "Trap" else None,
        "fieldNotes": rng.choice([None, None, "Made-up field note:\nunder the bark of a fallen branch"]),
        "samplingProtocol": way,
        "trapType": "Funnel trap" if way == "Trap" else None, "trapLure": "Ethanol" if way == "Trap" else None,
        "country": country, "stateProvince": f"Example State {rng.randint(1, 3)}", "locality": rng.choice(PLACES),
        "decimalLatitude": latitude, "decimalLongitude": longitude, "minimumElevationInMeters": rng.randrange(0, 1500, 50),
    }


def kept(rng):
    """What all beetles of a vial share besides that."""
    user, person = rng.choice(PEOPLE)
    entered = datetime(2020, 1, 1, 10) + timedelta(days=rng.randrange(400))
    public, waiting = rng.choice([(1, 0)] * 7 + [(0, 0)] * 2 + [(1, 365)])
    if waiting:
        entered = datetime.now().replace(microsecond=0) - timedelta(days=30)   # so it is still waiting
    return {
        "uffeFieldVial": f"EX-{rng.randrange(1000)}", "storageOrCultureMedium": rng.choice(KEPT_IN), "associatedTaxa": rng.choice(HOSTS),
        "uffeIsPublic": public, "uffeDaysUntilPublic": waiting,
        "uffeLabNotes": rng.choice([None, None, "Made-up note, only for the lab"]),
        "uffeProject": rng.choice([*PROJECTS, None]), "basisOfRecord": "PreservedSpecimen",
        "storageLocation": KEPT_AT[rng.randint(1, 4) - 1],
        "enteredByUser": user, "recordEnteredBy": person, "dateEntered": str(entered), "dateLastModified": str(entered),
    }


def identified(rng):
    user, person = rng.choice(PEOPLE)
    return {
        "identifiedBy": person, "identificationByID": user, "dateIdentified": f"{rng.randint(2013, 2020)}-00-00",
        "sex": rng.choice(["female", "female", "male", None]), "lifeStage": "adult",
        "individualCount": str(rng.choice([1, 1, 1, 3, 12])),
        "occurrenceRemarks": rng.choice([None, None, "Made-up remark"])}
