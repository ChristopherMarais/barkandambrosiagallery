"""
The lab's samples: our own copy of the lab's sample database (#898; docs/samples.md).

Each table of the lab in use there is a class below, field for field. The names are the lab's own, and mostly the ones
of Darwin Core, the standard for collections (https://dwc.tdwg.org/terms/). Every value is kept exactly as the lab has
it, also "not filled in" (None) next to "filled in with nothing" (""): that is how an update on either side is noticed.
So dates are text here: the lab writes 00 for a day or month it does not know, which is not a date to Postgres.

OURS names the few columns of a table that are not the lab's. derive() works them out from the lab's values.

How the rows get here is in loading.py, and Update keeps what they were before.

The samples are not public. Every list, count, search and link starts at visible.visible_samples, and every table here
starts with lab_, which keeps it off staging. No table outside this app may point to one of these.
"""
import re
from calendar import monthrange
from datetime import date, timedelta

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.utils import timezone

LAB_DATE = re.compile(r"(\d{4})-(\d\d)-(\d\d)")
LONG_AGO = date(1900, 1, 1)


def text(label, **options):
    return models.TextField(label, null=True, blank=True, **options)


def number(label, **options):
    return models.PositiveIntegerField(label, null=True, blank=True, **options)


def days_of(value):
    """
    The first and last day that a date of the lab stands for, or None when there is no date in it. An unknown day or
    month is 00: "2017-06-00" is all of June 2017, "2017-00-00" all of 2017 and "0000-00-00" no date at all.
    """
    found = LAB_DATE.match(value or "")
    year, month, day = map(int, found.groups()) if found else (0, 0, 0)
    if not year:
        return None
    try:
        first = date(year, month or 1, (month and day) or 1)
        if not month:
            return first, date(year, 12, 31)
        return first, (first if day else date(year, month, monthrange(year, month)[1]))
    except ValueError:   # 30 February
        return None


class LabTable(models.Model):
    """A table of the lab, as it is there."""
    LAB_TABLE = ""           # its name at the lab
    LAB_KEY = ""             # the lab's number for a row: never changes and is never used again
    LAB_NAMES = {}           # {our name: the lab's name}, for the one column that is called something else here
    LAB_LEFT_OUT = ()        # columns the lab has and we leave there on purpose
    OURS = ("id", "gone_since")

    gone_since = models.DateTimeField("No longer at the lab since", null=True, blank=True, editable=False)

    class Meta:
        abstract = True

    @classmethod
    def lab_fields(cls):
        """The names of the fields that are the lab's, in the order below."""
        return [field.name for field in cls._meta.concrete_fields if field.name not in cls.OURS]


class Taxon(LabTable):
    """A name in the lab's species list. Its number (taxonID) has nothing to do with the gallery's species IDs."""
    LAB_TABLE, LAB_KEY = "taxa", "taxonID"

    taxonID = models.PositiveIntegerField("Number in the lab's species list", unique=True)
    scientificNameID = text("Scientific name ID")
    acceptedNameUsageID = number("Number of the accepted name")
    parentNameUsageID = number("Number of the parent")
    originalNameUsageID = number("Number of the original name")
    nameAccordingToID = text("Name according to, ID")
    namePublishedInID = text("Name published in, ID")
    taxonConceptID = text("Taxon concept ID")
    scientificName = text("Scientific name")
    acceptedNameUsage = text("Accepted name")
    parentNameUsage = text("Parent")
    originalNameUsage = text("Original name")
    nameAccordingTo = text("Name according to")
    namePublishedIn = text("Name published in")
    namePublishedInYear = text("Year of publication")
    higherClassification = text("Higher classification")
    taxonKingdom = text("Kingdom")
    taxonPhylum = text("Phylum")
    taxonClass = text("Class")
    taxonOrder = text("Order")
    taxonFamily = text("Family")
    taxonSubfamily = text("Subfamily")
    taxonTribe = text("Tribe")
    taxonSubtribe = text("Subtribe")
    taxonGenus = text("Genus")
    taxonSubgenus = text("Subgenus")
    uffeMorphospecies = text("Morphospecies")
    specificEpithet = text("Species epithet")
    infraspecificEpithet = text("Subspecies epithet")
    taxonRank = text("Rank")
    verbatimTaxonRank = text("Rank as written")
    scientificNameAuthorship = text("Author and year")
    vernacularName = text("Common name")
    nomenclaturalCode = text("Nomenclatural code")
    taxonomicStatus = text("Taxonomic status")
    nomenclaturalStatus = text("Nomenclatural status")
    taxonRemarks = text("Remarks on the name")

    class Meta:
        verbose_name_plural = "names in the species list"

    def __str__(self):
        return self.scientificName or f"Name {self.taxonID}"


class Project(LabTable):
    LAB_TABLE, LAB_KEY = "projects", "projectID"

    projectID = models.PositiveIntegerField("Project number", unique=True)
    projectName = text("Project")
    projectContributors = text("People in the project")
    projectNotes = text("Notes on the project")

    def __str__(self):
        return self.projectName or f"Project {self.projectID}"


class Protocol(LabTable):
    """A way of collecting, from the lab's fixed list."""
    LAB_TABLE, LAB_KEY = "samplingProtocols", "protocolID"

    protocolID = models.PositiveIntegerField("Protocol number", unique=True)
    samplingProtocol = text("How it was collected")
    samplingProtocolDescription = text("Description")
    samplingProtocolReference = text("Reference")

    class Meta:
        verbose_name_plural = "ways of collecting"

    def __str__(self):
        return self.samplingProtocol or f"Protocol {self.protocolID}"


class Country(LabTable):
    """The lab's fixed list of countries, with their codes."""
    LAB_TABLE, LAB_KEY = "countries", "countryID"

    countryID = models.PositiveIntegerField("Country number", unique=True)
    countryName = text("Country")
    countryOfficialName = text("Official name")
    m49Code = text("UN code (M49)")
    isoAlpha3Code = text("ISO code (3 letters)")

    class Meta:
        verbose_name_plural = "countries"

    def __str__(self):
        return self.countryName or f"Country {self.countryID}"


class Person(LabTable):
    """
    Somebody with an account at the lab, because samples say who entered and identified them. The name only: the lab's
    passwords and email addresses are never copied. Two people can have the same user name there.
    """
    LAB_TABLE, LAB_KEY = "users", "number"
    LAB_NAMES = {"number": "id"}
    LAB_LEFT_OUT = ("password", "email", "userAffiliations", "userNotes")

    number = models.PositiveIntegerField("Number of the account", unique=True)
    userID = text("User name")
    userFullName = text("Name")

    class Meta:
        verbose_name_plural = "people"

    def __str__(self):
        return self.userFullName or self.userID or f"Person {self.number}"


class Photo(LabTable):
    """A photo in the lab's database: what is known about it. The picture itself is at the lab."""
    LAB_TABLE, LAB_KEY = "uffePhotos", "uffePhotoID"

    uffePhotoID = models.PositiveIntegerField("Photo number", unique=True)
    photoFileName = text("File name")
    datetimePhotoTaken = text("Taken on")
    photoIsPublic = number("Public")
    photoLicenceAgreement = text("Licence")
    photoTitle = text("Title")
    photoDescription = text("Description")
    contributor = text("Photographer")
    userID = text("User name")
    uffeID = number("Record number", db_index=True)
    uffeVialID = number("Vial number")
    uffePlateID = text("Plate number")
    verbatimScientificName = text("Name as written")
    taxonID = number("Number in the lab's species list")
    additionalCredits = text("Credits")
    institution = text("Institution")
    notes = text("Notes")

    def __str__(self):
        return self.photoFileName or f"Photo {self.uffePhotoID}"


class Sample(LabTable):
    """
    A sample: one record of the lab, which is one kind of beetle in one vial ("resources" at the lab).

    Two numbers matter. uffeVialID is written on the vial; a vial with several kinds of beetles has several records.
    uffeID is the record's own number. Some samples have no vial, a pinned beetle for example.
    """
    LAB_TABLE, LAB_KEY = "resources", "uffeID"
    OURS = (*LabTable.OURS, "taxon", "collected_from", "collected_to", "public_from")

    # Which sample it is
    uffeID = models.PositiveIntegerField("Record number", unique=True)
    uffeVialID = number("Vial number", db_index=True)
    uffePlateID = text("Plate number")
    uffeSlantID = number("Slant number")
    uffeFieldVial = text("Field number")
    storageOrCultureMedium = text("Kept in")
    uffeIsPublic = models.PositiveSmallIntegerField("Public", default=1)
    uffeDaysUntilPublic = models.PositiveIntegerField("Days until it is public", default=0)
    dataOwner = text("Owner of the data")
    uffeLabNotes = text("Lab notes")
    uffeProject = text("Project")
    basisOfRecord = text("Kind of record")
    occurrenceID = text("Permanent ID")
    ownerInstitutionCode = text("Owner")
    datasetID = text("Dataset ID")
    institutionCode = text("Institution")
    collectionCode = text("Collection")

    # What it is, and who says so
    scientificName = text("Species")
    taxonID = number("Number in the lab's species list")   # 0: no species
    verbatimScientificName = text("Name as written")
    identifiedBy = text("Identified by")
    identificationByID = text("Identified by, user name")
    dateIdentified = text("Identified on")
    identificationReferences = text("Identified with")
    identificationRemarks = text("Remarks on the identification")
    identificationQualifier = text("How certain")
    typeStatus = text("Type status")

    # Who collected it, and when
    recordedBy = text("Collected by")
    recordedByID = text("Collected by, user name")
    associatedCollectors = text("Collected with")
    eventDate = text("Collected on")
    latestDateCollected = text("Collected until")
    verbatimEventDate = text("Date as written")
    substrate = text("Substrate")
    fieldNotes = text("Field notes")

    # The beetles
    occurrenceRemarks = text("Remarks")
    associatedOccurrences = text("Related samples")
    associatedTaxa = text("Host or other species")
    dynamicProperties = text("Other measurements")
    verbatimAttributes = text("Other properties as written")
    lifeStage = text("Life stage")
    sex = text("Sex")
    individualCount = text("Number of beetles")

    # How it was collected
    samplingProtocol = text("How it was collected")
    samplingEffort = text("Sampling effort")

    # Where
    locationID = text("Location ID")
    country = text("Country")
    stateProvince = text("State or province")
    county = text("County")
    locality = text("Place")
    decimalLatitude = models.FloatField("Latitude", null=True, blank=True)
    decimalLongitude = models.FloatField("Longitude", null=True, blank=True)
    geodeticDatum = text("Datum")
    coordinateUncertaintyInMeters = number("Uncertainty (m)")
    coordinatePrecision = models.DecimalField("Precision", max_digits=9, decimal_places=7, null=True, blank=True)
    locationRemarks = text("Remarks on the place")
    verbatimCoordinates = text("Coordinates as written")
    verbatimCoordinateSystem = text("Coordinate system as written")
    georeferencedBy = text("Coordinates by")
    georeferenceProtocol = text("How the coordinates were found")
    georeferenceSources = text("Source of the coordinates")
    georeferenceVerificationStatus = text("Coordinates checked")
    georeferenceRemarks = text("Remarks on the coordinates")
    minimumElevationInMeters = models.IntegerField("Elevation (m)", null=True, blank=True)
    maximumElevationInMeters = models.IntegerField("Highest elevation (m)", null=True, blank=True)
    verbatimElevation = text("Elevation as written")

    # Record keeping
    previousIdentifications = text("Earlier names")
    storageLocation = text("Kept at")
    modified = text("Data changed on")
    recordEnteredBy = text("Entered by")
    enteredByUser = text("Entered by, user name")
    editedByUser = text("Last updated by, user name")
    dateEntered = text("Entered on")
    dateLastModified = text("Last updated on")

    # The trap
    trapType = text("Trap")
    trapLure = text("Lure")
    trapSubstrate = text("Liquid in the trap")

    # Ours, from derive()
    taxon = models.ForeignKey(Taxon, models.PROTECT, null=True, blank=True, editable=False, related_name="samples")
    collected_from = models.DateField(null=True, blank=True, editable=False, db_index=True)
    collected_to = models.DateField(null=True, blank=True, editable=False)
    public_from = models.DateField(null=True, blank=True, editable=False, db_index=True)   # empty: not public

    def __str__(self):
        return f"Vial {self.uffeVialID}, record {self.uffeID}" if self.uffeVialID else f"Record {self.uffeID}"

    def save(self, *args, **kwargs):
        self.derive()
        super().save(*args, **kwargs)

    def derive(self, taxa=None):
        """
        Fill in the columns that are ours. Always call it after changing the lab's values without save(). `taxa` is
        {the lab's number of a name: our id of that row}, for whoever has many samples to do.
        """
        if taxa is None:
            taxa = dict(Taxon.objects.filter(taxonID=self.taxonID).values_list("taxonID", "id"))
        self.taxon_id = taxa.get(self.taxonID)

        first, last = days_of(self.eventDate), days_of(self.latestDateCollected)
        first, last = first or last, last or first
        if first and last[1] < first[0]:   # filled in the wrong way round
            first, last = last, first
        self.collected_from, self.collected_to = (first[0], last[1]) if first else (None, None)
        self.public_from = self._public_from()

    def _public_from(self):
        """
        The day from which people without "See private samples" may see it, or None: not public. The lab's rule: marked
        public, and the number of days after it was entered have passed. Without the day it was entered that cannot be
        said, so it stays private.
        """
        if self.uffeIsPublic != 1:
            return None
        if not self.uffeDaysUntilPublic:
            return LONG_AGO
        entered = days_of(self.dateEntered)
        try:
            return entered and entered[1] + timedelta(days=self.uffeDaysUntilPublic)
        except OverflowError:
            return None


class Load(models.Model):
    """
    A copy of the lab's database that somebody uploaded: checked first, and loaded when they say so (loading.py).
    `content` is what we take from the file. It is there only while the load waits; the file itself is never kept.
    """
    class State(models.TextChoices):
        CHECKING = "checking", "Checking"
        CHECKED = "checked", "Waiting for you"
        LOADING = "loading", "Loading"
        LOADED = "loaded", "Loaded"
        DISCARDED = "discarded", "Discarded"
        FAILED = "failed", "Failed"

    OPEN = (State.CHECKING, State.CHECKED, State.LOADING)
    LONG = timedelta(minutes=15)

    file_name = models.CharField(max_length=255)
    state = models.CharField(max_length=10, choices=State.choices, default=State.CHECKING)
    state_since = models.DateTimeField(default=timezone.now)
    report = models.JSONField(default=dict)    # what loading does or did, table by table (loading.compare)
    problem = models.TextField(blank=True)     # why it failed
    content = models.BinaryField(default=bytes)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, related_name="+")
    made_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]

    def __str__(self):
        return f"{self.file_name} ({self.get_state_display()})"

    @property
    def is_busy(self):
        return self.state in (self.State.CHECKING, self.State.LOADING)

    @property
    def takes_long(self):
        """Busy for so long that the worker may have stopped halfway."""
        return self.is_busy and timezone.now() - self.state_since > self.LONG

    @classmethod
    def move(cls, pk, before, after, **values):
        """From one of the states `before` to the next. False when somebody or something else was first."""
        if after not in cls.OPEN:
            values["content"] = b""
        return cls.objects.filter(pk=pk, state__in=before).update(state=after, state_since=timezone.now(), **values) == 1


class Update(models.Model):
    """One thing that happened to a row of the lab's tables. These are kept for good."""
    class Kind(models.TextChoices):
        ADDED = "added", "Added"
        UPDATED = "updated", "Updated"
        GONE = "gone", "No longer at the lab"
        BACK = "back", "Back at the lab"

    table = models.CharField(max_length=40)        # the lab's name of the table: Sample.LAB_TABLE
    number = models.PositiveIntegerField()         # the lab's number of the row: Sample.uffeID
    kind = models.CharField(max_length=10, choices=Kind.choices)
    values = models.JSONField(default=dict, encoder=DjangoJSONEncoder)   # {field: [what it was, what it became]}
    load = models.ForeignKey(Load, models.PROTECT, related_name="updates")
    made_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["table", "number"], name="lab_update_of_a_row")]

    def __str__(self):
        return f"{self.table} {self.number}: {self.get_kind_display()}"
