"""
The lab's sample database (#898; docs/samples.md).

A collecting event is one time that somebody collected somewhere. What they brought home is in vials, or on pins. A sample is
one kind of beetle in a vial, and an identification says which species it is and who says so:

    Event  1-n  Vial  1-n  Sample  1-n  Identification  n-1  the gallery's own species list

What came from the lab's own database has a name of the lab's species list. A Name says which entry of ours that is.
Where a vial is kept it says itself, or its number does: see StoragePlace.

The fields are called what Darwin Core calls them, the standard for collections (https://dwc.tdwg.org/terms/), wherever it has
a word for it. That is why they are not written the way Python names usually are. A text that is not filled in is "", a number
or a day is None.

The samples are not public. Every list, count, search and link starts at visible.visible_samples, and every table here starts
with lab_, which keeps it off staging. No table outside this app may point to one of these.

A column has an index only when a page is clearly faster with it. Django gives one to every link to another table, so most of
those say db_index=False. Reading a whole table takes a few milliseconds here, and a load makes every index again.
"""
import re
from calendar import monthrange
from datetime import date, timedelta

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower, Upper
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from simple_history.models import HistoricalRecords

from beetlesgallery.beetles_app.player_names import shown_name

LONG_AGO = date(1900, 1, 1)   # for what has always been public
PART = r"\d{4}(?:-\d\d(?:-\d\d)?)?"
WHEN = re.compile(rf"({PART})(?:/({PART}))?")


def text(label, **options):
    return models.TextField(label, blank=True, default="", **options)


def number(label, **options):
    return models.PositiveIntegerField(label, null=True, blank=True, **options)


def our_species():
    """
    A row of the gallery's species list: a species, or "Xyleborus sp. undetermined" when only the genus is known. It holds the
    species ID, like the images do, and the database does not guard it: the list is sometimes made again from its files.
    """
    return models.ForeignKey("beetles_app.Taxon", models.DO_NOTHING, to_field="valid_species_id", db_constraint=False, db_index=False,
                             null=True, blank=True, related_name="+", verbose_name="Species")


def a_person():
    """Who did something, for as long as the account is there. Beside it goes TheirName."""
    return models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, related_name="+", db_index=False)


class TheirName(models.CharField):
    """
    The name of the account in the field `person`, written down with the row. It stays when the account is deleted, so that a
    sample always says who did what (owner, 30 Dec 2026). The pages show this one, not the account's.
    """
    def __init__(self, person, **options):
        self.person = person
        super().__init__(**{"max_length": 150, "blank": True, "default": "", "editable": False} | options)

    def deconstruct(self):
        name, path, _, options = super().deconstruct()
        return name, path, [self.person], options

    def pre_save(self, row, add):   # for bulk_create too, but not for update()
        if person := getattr(row, self.person):
            setattr(row, self.attname, shown_name(person.username))
        return super().pre_save(row, add)


def has_their_name(table, person="by"):
    """No row can have an account and not its name, however it is written."""
    return models.CheckConstraint(name=f"lab_{table}_has_their_name", condition=Q(**{person: None}) | ~Q(**{f"{person}_name": ""}))


class WhoSavedIt(models.Model):
    """What simple_history does not keep itself: the name of who saved it. For a decision that was taken back, that is all there is."""
    history_user_name = TheirName("history_user")

    class Meta:
        abstract = True


def days_in(when):
    """
    The first and the last day of a date in the way of Darwin Core (ISO 8601): "2017", "2017-06", "2017-06-14", or from one to
    another: "2017-06-14/2017-07". None when it is not one of these.
    """
    found = WHEN.fullmatch(when)
    if not found:
        return None
    try:
        first, last = _days(found[1]), _days(found[2] or found[1])
    except ValueError:   # 30 February, or the lab's own way of writing: 2017-06-00
        return None
    return (first[0], last[1]) if first[0] <= last[1] else None


def _days(part):
    pieces = [int(piece) for piece in part.split("-")]
    first = date(*pieces, *[1] * (3 - len(pieces)))
    if len(pieces) == 3:
        return first, first
    month = pieces[1] if len(pieces) == 2 else 12
    return first, date(first.year, month, monthrange(first.year, month)[1])


class Project(models.Model):
    name = models.CharField("Project", max_length=255)
    people = text("People in the project")
    notes = text("Notes on the project")

    class Meta:
        constraints = [models.UniqueConstraint(Lower("name"), name="lab_project_once")]

    def __str__(self):
        return self.name

    @classmethod
    def called(cls, name):
        """The project with this name, by the rule of the constraint: capitals mean nothing. None when there is none."""
        return cls.objects.alias(lower=Lower("name")).filter(lower=Lower(models.Value(name))).first()


class Event(models.Model):
    """One time that somebody collected somewhere."""
    # Where
    country = text("Country")
    stateProvince = text("State or province")
    county = text("County")
    locality = text("Place")
    decimalLatitude = models.FloatField("Latitude", null=True, blank=True)
    decimalLongitude = models.FloatField("Longitude", null=True, blank=True)
    geodeticDatum = text("Datum")
    coordinateUncertaintyInMeters = number("Uncertainty (m)")
    verbatimCoordinates = text("Coordinates as written")
    verbatimCoordinateSystem = text("Coordinate system as written")
    georeferenceProtocol = text("How the coordinates were found")
    georeferenceSources = text("Source of the coordinates")
    georeferenceRemarks = text("Remarks on the coordinates")
    minimumElevationInMeters = models.IntegerField("Elevation (m)", null=True, blank=True)
    maximumElevationInMeters = models.IntegerField("Highest elevation (m)", null=True, blank=True)
    verbatimElevation = text("Elevation as written")

    # When
    eventDate = text("Collected on")   # as days_in reads it
    verbatimEventDate = text("Date as written")
    first_day = models.DateField(null=True, editable=False)   # both from eventDate, by derive()
    last_day = models.DateField(null=True, editable=False)

    # Who, and how
    recordedBy = text("Collected by")
    associatedCollectors = text("Collected with")
    samplingProtocol = text("How it was collected")
    samplingEffort = text("Sampling effort")
    trapType = text("Trap")
    trapLure = text("Lure")
    trapSubstrate = text("Liquid in the trap")
    fieldNotes = text("Field notes")

    class Meta:
        constraints = [models.CheckConstraint(name="lab_event_on_earth", condition=(
            Q(decimalLatitude=None, decimalLongitude=None)
            | Q(decimalLatitude__isnull=False, decimalLatitude__range=(-90, 90),
                decimalLongitude__isnull=False, decimalLongitude__range=(-180, 180))))]

    def __str__(self):
        return ", ".join(filter(None, (self.locality, self.country, self.eventDate))) or f"Collecting event {self.pk}"

    def save(self, *args, **kwargs):
        self.derive()
        super().save(*args, **kwargs)

    def derive(self):
        """Fill in the days. Call it after changing eventDate without save()."""
        self.first_day, self.last_day = days_in(self.eventDate) or (None, None)

    @property
    def coordinates(self):
        """(latitude, longitude), or None. The two belong together: half of one place and half of another is a third one."""
        return None if self.decimalLatitude is None else (self.decimalLatitude, self.decimalLongitude)

    @coordinates.setter
    def coordinates(self, place):
        self.decimalLatitude, self.decimalLongitude = place or (None, None)

    @property
    def all_about_it(self):
        """Everything that is said about it, to see whether two are the same."""
        return tuple(getattr(self, field.name) for field in self._meta.concrete_fields if field.editable and not field.primary_key)

    @property
    def is_known(self):
        """
        Whether it says where, on which day and by whom. Only then can two vials that say the same be taken to be from one event.
        """
        return bool(self.locality and self.recordedBy) and all(len(day) == 10 for day in self.eventDate.split("/"))


class Vial(models.Model):
    """A vial with beetles from one collecting event. A pin or a slide is one too, but without a number."""
    number = number("Vial number", unique=True)
    event = models.ForeignKey(Event, models.PROTECT, related_name="vials")
    fieldNumber = text("Field number")
    associatedTaxa = text("Host or other species")
    preparations = text("Kept in")
    storageLocation = text("Kept at")
    project = models.ForeignKey(Project, models.PROTECT, null=True, blank=True, related_name="vials", db_index=False)
    rightsHolder = text("Owner of the data")
    ownerInstitutionCode = text("Owner")
    institutionCode = text("Institution")
    collectionCode = text("Collection")
    labNotes = text("Lab notes")   # only for people with "See private samples"
    public_from = models.DateField("Public from", null=True, blank=True, db_index=True)   # empty: not public

    def __str__(self):
        return f"Vial {self.number}" if self.number else "Not in a vial"

    @property
    def is_public(self):
        return self.public_from is not None and self.public_from <= timezone.now().date()


class Sample(models.Model):
    """One kind of beetle in a vial. Its id is the record number, the 123 of "UFFE 123", and is never used again."""
    vial = models.ForeignKey(Vial, models.PROTECT, related_name="samples")
    individualCount = number("Number of beetles")
    sex = text("Sex")
    lifeStage = text("Life stage")
    occurrenceRemarks = text("Remarks")
    associatedOccurrences = text("Related samples")
    entered_by = text("Entered by")
    entered_on = models.DateField("Entered on", null=True, blank=True)
    gone_since = models.DateTimeField("Removed on", null=True, blank=True, editable=False)   # at the lab, or here

    def __str__(self):
        return f"{self.vial}, record {self.pk}"

    @cached_property
    def current(self):
        """What it is said to be now, or None. The samples from visible_samples can bring it along."""
        return self.identifications.filter(is_current=True).select_related("taxon").first()

    @property
    def occurrenceID(self):
        """The permanent ID, the same as in what the lab has published."""
        return f"UFIFAS:UFFE:{self.pk}"


class Name(models.Model):
    """
    A name in the lab's species list, and which entry of ours it is (names.py). Its id is the lab's number for it. When that
    cannot be found for sure, a person decides, once. All samples that came with the name have the same `taxon`.
    """
    class Found(models.TextChoices):
        SAME = "same", "The same name"
        OLDER = "older", "An older name"
        GROUP = "group", "Only the group is known"
        OTHER_YEAR = "year", "The same name from another year"
        OTHERWISE = "otherwise", "Written another way"
        NOT_FOUND = "not found", "Not found"

    name = text("Name at the lab")
    taxon = our_species()   # empty: nobody has decided yet, or it is not in our list
    found = models.CharField(max_length=10, choices=Found.choices, default=Found.NOT_FOUND)
    candidates = models.JSONField(default=list)   # the species IDs of ours that it can be, the best first
    decided_by = a_person()
    decided_by_name = TheirName("decided_by")
    decided_at = models.DateTimeField(null=True)
    history = HistoricalRecords(no_db_index=["taxon", "decided_by"], bases=[WhoSavedIt])   # of what people decided

    class Meta:
        indexes = [models.Index(Upper("name"), name="lab_name_written")]   # found by what somebody types, whatever the capitals
        constraints = [has_their_name("name", "decided_by")]

    def __str__(self):
        return self.name

    @property
    def sure(self):
        """The species ID, when what was found needs nobody to look at it. Else None."""
        certain = self.found in (self.Found.SAME, self.Found.OLDER, self.Found.GROUP) and len(self.candidates) == 1
        return self.candidates[0] if certain else None

    @property
    def stamp(self):
        """Goes along with a page, to notice that somebody else has decided since."""
        return self.decided_at.isoformat() if self.decided_at else ""


class Identification(models.Model):
    """
    What somebody says that a sample is. One of them counts (is_current) and the earlier ones stay. `taxon` is empty as long as
    the name given is not in our list, and it follows `name` for as long as there is one.
    """
    sample = models.ForeignKey(Sample, models.CASCADE, related_name="identifications", db_index=False)   # it has one below, with a name
    taxon = our_species()
    name = models.ForeignKey(Name, models.PROTECT, null=True, blank=True, related_name="identifications", editable=False)
    scientificName = text("Name as given")   # with its author, the way it was said at the time
    verbatimIdentification = text("Name on the label")
    typeStatus = text("Type status")
    identifiedBy = text("Identified by")
    dateIdentified = text("Identified on")   # as days_in reads it
    identificationReferences = text("Identified with")
    identificationRemarks = text("Remarks on the identification")
    is_current = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["sample"], condition=Q(is_current=True), name="lab_identification_that_counts")]
        # With all of them in it, not only the earlier ones: for each sample that Undo takes out the database looks here for what still points to it
        indexes = [models.Index(fields=["sample"], name="lab_identification_sample"),
                   models.Index(fields=["taxon"], name="lab_identification_species")]   # Django itself makes two for a text

    def __str__(self):
        return self.scientificName or "Not identified"


class StoragePlace(models.Model):
    """
    Where vials and pins are kept: a room, a freezer, a box, or a museum (storage.py). One can be in another. A vial that says itself where
    it is has the way there as a text in storageLocation, "Freezer 2 > Box 13": so it goes along with every file, and comes back with it.
    """
    name = models.CharField("Name", max_length=100)
    inside = models.ForeignKey("self", models.PROTECT, null=True, blank=True, related_name="places", db_index=False, verbose_name="In")
    notes = text("Notes")

    class Meta:
        constraints = [models.UniqueConstraint(Lower("name"), "inside", name="lab_storage_place_once", nulls_distinct=False),
                       models.CheckConstraint(name="lab_storage_place_has_a_name", condition=~Q(name="") & ~Q(name__contains=">"))]

    def __str__(self):
        return self.name


class StorageNumbers(models.Model):
    """
    The vials that belong in a place by their numbers, from the first to the last one. The database itself sees to it that no number is in
    two places (migration 0007: Django has no words for that without another app).
    """
    place = models.ForeignKey(StoragePlace, models.CASCADE, related_name="numbers", db_index=False)
    first = models.PositiveIntegerField()
    last = models.PositiveIntegerField()

    class Meta:
        constraints = [models.CheckConstraint(name="lab_storage_numbers_in_order", condition=Q(first__gte=1, last__gte=F("first")))]

    def __str__(self):
        return f"{self.first} to {self.last}"


class SwitchDay(models.Model):
    """
    From when samples are entered and edited here (editing.py), and not at the lab's own site any more. There is one, or none for
    as long as the lab still works there: until then copies of its database are loaded, and each of them makes all samples again.
    """
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    since = models.DateTimeField(default=timezone.now)
    by = a_person()
    by_name = TheirName("by")

    class Meta:
        constraints = [models.CheckConstraint(name="lab_one_switch_day", condition=Q(id=1)), has_their_name("switch_day")]

    def __str__(self):
        return f"Since {self.since:%Y-%m-%d}"


# How the samples of the lab's own database get here (loading.py)

class PackedRows(models.Model):
    """
    Up to 50 rows of the lab's database, exactly as they last came. The tables above are made from these (at_the_lab.py), so what
    the lab wrote can always be looked up. Only rows.py packs and unpacks them, and it says why.
    """
    table = models.CharField(max_length=40)      # the lab's name of the table: "resources" has the samples
    block = models.PositiveIntegerField()        # which 50: block 2 has the rows with the numbers 100 to 149
    content = models.BinaryField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["table", "block"], name="lab_packed_rows_once")]

    def __str__(self):
        return f"{self.table}, block {self.block}"


class Load(models.Model):
    """
    A file that somebody uploaded: checked first, and loaded when they say so. Either a copy of the lab's database (loading.py), or a
    table: with what to edit in many samples at once (tables.py), or with new ones (adding.py).
    `content` is what we take from the file. It is there only while the load waits; the file itself is never kept.
    """
    class Kind(models.TextChoices):
        COPY = "copy", "Copy of the lab's database"
        TABLE = "table", "Table"
        NEW = "new", "New samples"

    class State(models.TextChoices):
        CHECKING = "checking", "Checking"
        CHECKED = "checked", "Waiting for you"
        LOADING = "loading", "Loading"
        LOADED = "loaded", "Loaded"
        DISCARDED = "discarded", "Discarded"
        FAILED = "failed", "Failed"
        UNDONE = "undone", "Undone"   # a table: its samples say again what they said before, or are gone again

    TABLES = (Kind.TABLE, Kind.NEW)   # each person has one of each kind at a time, and can undo it when it is saved
    OPEN = (State.CHECKING, State.CHECKED, State.LOADING)
    LONG = timedelta(minutes=15)

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.COPY)
    file_name = models.CharField(max_length=255)
    state = models.CharField(max_length=10, choices=State.choices, default=State.CHECKING)
    state_since = models.DateTimeField(default=timezone.now)
    report = models.JSONField(default=dict)    # what loading does or did (loading.do)
    answers = models.JSONField(default=dict)   # what somebody decided before it was loaded: {the key of a question: the answer}
    problem = models.TextField(blank=True)     # why it failed
    content = models.BinaryField(default=bytes)
    by = a_person()
    by_name = TheirName("by")
    made_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [has_their_name("load")]

    def __str__(self):
        return f"{self.file_name} ({self.get_state_display()})"

    @property
    def is_busy(self):
        return self.state in (self.State.CHECKING, self.State.LOADING)

    @property
    def says(self):
        """Its state, for people. A copy is loaded, and what is in a table is saved."""
        words = {self.State.LOADING: "Saving", self.State.LOADED: "Saved"} if self.kind in self.TABLES else {}
        return words.get(self.state) or self.get_state_display()

    @property
    def page(self):
        """The address of its page."""
        return reverse("samples_edits" if self.kind in self.TABLES else "samples_load", args=[self.pk])

    @property
    def takes_long(self):
        """Busy for so long that the worker may have stopped halfway."""
        return self.is_busy and timezone.now() - self.state_since > self.LONG

    @classmethod
    def move(cls, pk, before, after, **values):
        """From one of the states `before` to the next. False when somebody or something else was first."""
        if after not in cls.OPEN:
            values["content"] = b""
        if by := values.get("by"):
            values["by_name"] = shown_name(by.username)
        return cls.objects.filter(pk=pk, state__in=before).update(state=after, state_since=timezone.now(), **values) == 1


class Update(models.Model):
    """
    One thing that happened, kept for good. At the lab: to one of its rows, as far as a copy that was loaded shows it. Or here
    (is_here), when somebody saved something (editing.py): to a vial with all about its collecting event, or to a beetle in it. Or to a place
    where they are kept (storage.py).
    A row that is new at the lab gets none: the report of the load counts those, and the row says who entered it and when.
    """
    VIAL, BEETLE = HERE = "vial", "beetle"
    STORAGE = "storage"
    TAKEN_OUT = "undone "   # goes before these two when the table that added it was undone (undoing.py): "undone vial"
    class Kind(models.TextChoices):
        ADDED = "added", "Added"
        UPDATED = "updated", "Updated"
        GONE = "gone", "Removed"
        BACK = "back", "Put back"

    table = models.CharField(max_length=40)        # as in PackedRows; or VIAL, BEETLE or STORAGE
    number = models.PositiveIntegerField()         # the lab's number of the row; or the id of our Vial, Sample or StoragePlace
    kind = models.CharField(max_length=10, choices=Kind.choices)
    values = models.JSONField(default=dict)        # {the lab's name of a column, or our field: [what it was, what it became]}
    why = models.TextField(blank=True, default="") # it was removed here, or updated with a table
    load = models.ForeignKey(Load, models.PROTECT, null=True, related_name="updates", db_index=False)   # the file that it came with
    by = a_person()   # who saved it here
    by_name = TheirName("by")
    once = models.UUIDField(null=True)             # the key of the form that a record was made with: it makes one, not two
    made_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["once"], condition=Q(once__isnull=False), name="lab_update_once"), has_their_name("update")]
        indexes = [models.Index(fields=["table", "number"], name="lab_update_of_a_row")]

    def __str__(self):
        return f"{self.table} {self.number}: {self.get_kind_display()}"

    @property
    def is_here(self):
        return self.table in (*self.HERE, self.STORAGE)


class Download(models.Model):
    """One time that somebody took samples out as a file (downloads.py). It is written before the file goes: without this there is none."""
    class Kind(models.TextChoices):
        TABLE = "table", "Table for Excel"
        PUBLIC = "public", "Darwin Core Archive, public samples"
        ALL = "all", "Darwin Core Archive, all samples"
        OLD_SITE = "old site", "For the lab's old site"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    searched = models.TextField(blank=True, default="")   # what the list was showing, in words: "Country: Costa Rica". Empty: all samples
    address = models.TextField(blank=True, default="")    # the same for the browser: "country=Costa+Rica"
    samples = models.PositiveIntegerField()
    private = models.PositiveIntegerField()               # how many of them were not public then
    by = a_person()
    by_name = TheirName("by")
    made_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]
        constraints = [has_their_name("download")]

    def __str__(self):
        return f"{self.get_kind_display()}, {self.made_at:%Y-%m-%d}"
