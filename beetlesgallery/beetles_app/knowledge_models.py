"""
What the literature says about each beetle (the knowledge graph), as ordinary tables.

A fact is one statement about one species, genus, tribe or subfamily ("Ips typographus has the host plant Picea abies"),
with the sources that state it. The rows come from a release of the knowledge graph (manage.py load_knowledge). What
people say about the facts, and what they change, is in the last tables, which loading a release never touches.
docs/knowledge.md says how it fits together.

Facts are tied to the species list by ``subject`` ("species:" + valid_species_id, "genus:Ips"), not by a foreign key:
uploading a new species list must never be able to delete facts.
"""
import uuid

from django.conf import settings
from django.db import models


class KnowledgeRelease(models.Model):
    """One load of a release. The newest row is the one the pages show."""
    version = models.CharField(max_length=40, help_text="e.g. v2.29")
    loaded_at = models.DateTimeField(auto_now_add=True)
    facts = models.PositiveIntegerField(default=0)
    sources = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "knowledge_release"
        ordering = ["-loaded_at"]

    def __str__(self):
        return self.version


class KnowledgeTaxon(models.Model):
    """A species or group the release knows about, with its body length when somebody measured it."""
    subject = models.CharField(max_length=120, primary_key=True, help_text="species:<valid_species_id> or genus:<name>...")
    name = models.CharField(max_length=255)
    length_mm = models.FloatField(null=True, blank=True)
    length_min = models.FloatField(null=True, blank=True)
    length_max = models.FloatField(null=True, blank=True)
    glance = models.JSONField(default=dict, blank=True, help_text="The summary at the top of its page (knowledge_glance.py)")

    class Meta:
        db_table = "knowledge_taxon"

    def __str__(self):
        return self.name


class KnowledgeSource(models.Model):
    """A publication, website or database that facts come from."""
    source_id = models.CharField(max_length=300, primary_key=True)
    citation = models.TextField(blank=True)
    year = models.SmallIntegerField(null=True, blank=True)
    doi = models.CharField(max_length=255, blank=True)
    url = models.TextField(blank=True)
    kind = models.CharField(max_length=40, blank=True, help_text="paper, abstract, website, dataset, database record...")
    by_people = models.BooleanField(db_default=False, default=False, help_text="Given on the site (KnowledgeEdit), not by a release")

    class Meta:
        db_table = "knowledge_source"

    def __str__(self):
        return self.citation[:80]


class KnowledgeFact(models.Model):
    class Section(models.TextChoices):
        HOSTS = "hosts", "Host plants"
        FUNGI = "fungi", "Fungi"
        ORGANISMS = "organisms", "Pathogens, parasites and predators"
        PLACES = "places", "Distribution"
        SIZE = "size", "Size"
        TRAITS = "traits", "Morphology"
        DNA = "dna", "Genetic resources"

    fact_id = models.CharField(max_length=80, primary_key=True, help_text="Stays the same from one release to the next.")
    subject = models.CharField(max_length=120)
    section = models.CharField(max_length=10, choices=Section.choices)
    predicate = models.CharField(max_length=40, help_text="The relation in the release, e.g. has_host")
    target = models.CharField(max_length=300, blank=True, help_text="The release's id of the plant, place or character")
    label = models.CharField(max_length=500, help_text="What the row says: the plant, the country, the character state")
    group = models.CharField(max_length=160, blank=True, help_text="Plant family, kind of organism, country, body part")
    region = models.CharField(max_length=40, blank=True, help_text="Continent, or region of the body")
    aspect = models.CharField(max_length=400, blank=True, help_text="How: breeding host, native, or which character")
    sex = models.CharField(max_length=12, blank=True)
    statement = models.TextField(blank=True, help_text="The whole fact as a sentence")
    level = models.CharField(max_length=10, blank=True, help_text="high, medium, low or doubted")
    works = models.PositiveIntegerField(default=0, help_text="Independent works that state it")
    against = models.PositiveIntegerField(default=0, help_text="Records that say otherwise")
    disputed = models.BooleanField(default=False)
    in_release = models.BooleanField(
        default=True, help_text="False when a later release no longer has it. Such a fact is hidden, never deleted."
    )
    by_people = models.BooleanField(db_default=False, default=False, help_text="Added on the site (KnowledgeEdit), not by a release")

    class Meta:
        db_table = "knowledge_fact"
        indexes = [models.Index(fields=["subject", "section"], name="knowledge_fact_subject")]

    def __str__(self):
        return self.statement or self.label


class KnowledgeEvidence(models.Model):
    """One source behind one fact."""
    fact = models.ForeignKey(KnowledgeFact, on_delete=models.CASCADE, related_name="evidence")
    source = models.ForeignKey(KnowledgeSource, on_delete=models.CASCADE, related_name="evidence")
    supports = models.BooleanField(default=True, help_text="False when the source says otherwise")
    url = models.TextField(blank=True)
    year = models.SmallIntegerField(null=True, blank=True)
    where = models.CharField(max_length=120, blank=True, help_text="Page or section")
    relation = models.CharField(max_length=160, blank=True)
    second_hand = models.BooleanField(default=False, help_text="The source repeats an older one")
    by_computer = models.BooleanField(default=False, help_text="A language model read it out of the text")
    edit = models.ForeignKey("KnowledgeEdit", on_delete=models.CASCADE, null=True, blank=True, related_name="evidence",
                             help_text="The edit that added this source; empty when the release did")

    class Meta:
        db_table = "knowledge_evidence"


class KnowledgeKey(models.Model):
    """A published identification key that leads to a species."""
    subject = models.CharField(max_length=120, db_index=True)
    title = models.TextField(blank=True)
    year = models.SmallIntegerField(null=True, blank=True)
    citation = models.TextField(blank=True)
    url = models.TextField(blank=True)
    complete = models.BooleanField(default=False, help_text="Every step to the species was read")

    class Meta:
        db_table = "knowledge_key"


class KnowledgeDescription(models.Model):
    """A publication that describes a taxon."""
    subject = models.CharField(max_length=120, db_index=True)
    citation = models.TextField(blank=True)
    year = models.SmallIntegerField(null=True, blank=True)
    url = models.TextField(blank=True)
    original = models.BooleanField(default=False, help_text="Where the species was first described")

    class Meta:
        db_table = "knowledge_description"


class KnowledgeConflict(models.Model):
    """Two sources that say different things about the same point. Both sides stay."""
    conflict_id = models.CharField(max_length=120, primary_key=True)
    subject = models.CharField(max_length=120, db_index=True)
    kind = models.CharField(max_length=60)
    topic = models.CharField(max_length=300, blank=True, help_text="What they disagree about")
    side_a = models.TextField(blank=True)
    side_b = models.TextField(blank=True)
    facts_a = models.JSONField(default=list, help_text="fact_ids on the first side")
    facts_b = models.JSONField(default=list, help_text="fact_ids on the other side")

    class Meta:
        db_table = "knowledge_conflict"


# --- what people say about the facts ---------------------------------------------------------------------------------

class KnowledgeOpenGroup(models.Model):
    """A genus, tribe or subfamily whose facts (and its species') people may vote and comment on."""
    subject = models.CharField(max_length=120, primary_key=True, help_text="genus:Ips")
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    opened_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "knowledge_open_group"

    def __str__(self):
        return self.subject

    @property
    def name(self):
        return self.subject.partition(":")[2]


class KnowledgeVote(models.Model):
    """One person agrees with a fact or questions it. A vote is shown beside the fact; it never changes it."""
    class Reason(models.TextChoices):
        NOT_IN_SOURCE = "not_in_source", "Not in the source"
        DOUBTFUL = "doubtful", "Doubtful"
        NEEDS_DETAIL = "needs_detail", "Needs detail"
        BETTER_SOURCE = "better_source", "Better source needed"
        OTHER = "other", "Something else"

    fact = models.ForeignKey(KnowledgeFact, on_delete=models.CASCADE, related_name="votes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fact_votes")
    agrees = models.BooleanField()
    reason = models.CharField(max_length=20, choices=Reason.choices, blank=True, help_text="Why the fact is questioned")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_vote"
        constraints = [models.UniqueConstraint(fields=["fact", "user"], name="knowledge_vote_one_per_person")]


class KnowledgeComment(models.Model):
    """A comment on a fact. Removing one only hides it."""
    fact = models.ForeignKey(KnowledgeFact, on_delete=models.CASCADE, related_name="comments")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="fact_comments")
    text = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    hidden_reason = models.CharField(max_length=200, blank=True, help_text="Empty when the writer removed it")

    class Meta:
        db_table = "knowledge_comment"
        ordering = ["created_at", "id"]


class KnowledgeEdit(models.Model):
    """
    Somebody changes or validates what the pages say: corrects a fact, adds a source, removes a fact, adds one, or
    validates an existing fact. It waits until an editor accepts it. The release's own row is never changed: accepted
    edits are put on top of it when a page is made (knowledge_edits.put_on), so any of them can be undone. An added
    fact gets a row of its own (by_people).
    """
    class Kind(models.TextChoices):
        CORRECT = "correct", "Correction"
        SOURCE = "source", "Another source"
        REMOVE = "remove", "Removal"
        ADD = "add", "New fact"
        VALIDATE = "validate", "Validation"

    class Status(models.TextChoices):
        DRAFT = "draft", "Not applied yet"   # from an upload that its editor is still looking at
        WAITING = "waiting", "Waiting"
        ACCEPTED = "accepted", "Accepted"
        DECLINED = "declined", "Declined"
        UNDONE = "undone", "Undone"
        TAKEN = "taken", "In the knowledge graph"   # a later release says the same

    class Again(models.TextChoices):
        CHANGED = "changed", "The release changed the fact in another way"
        GONE = "gone", "The release dropped the fact"
        TWICE = "twice", "The release has the corrected fact of its own too"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    fact = models.ForeignKey(KnowledgeFact, on_delete=models.CASCADE, null=True, blank=True, related_name="edits",
                             help_text="Empty for a new fact until it is accepted")
    subject = models.CharField(max_length=120)
    name = models.CharField(max_length=255, help_text="The species or group, as it is called")
    predicate = models.CharField(max_length=40)
    before = models.JSONField(default=dict, blank=True, help_text="What the changed parts said")
    after = models.JSONField(default=dict, blank=True, help_text="What they say now; for a new fact, all of it")
    source_id = models.CharField(max_length=300, blank=True, help_text="Empty when a source that is listed already says so")
    doi = models.CharField(max_length=255, blank=True)
    url = models.TextField(blank=True)
    citation = models.TextField(blank=True)
    where = models.CharField(max_length=120, blank=True, help_text="Page or section")
    adds_source = models.BooleanField(default=False, help_text="Accepted, and the fact did not have this source yet")
    note = models.TextField(blank=True, max_length=2000)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="fact_edits")
    created_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True)
    check_again = models.CharField(max_length=10, choices=Again.choices, blank=True,
                                   help_text="Why an editor should look at it again after a later release")
    upload = models.ForeignKey("KnowledgeUpload", on_delete=models.SET_NULL, null=True, blank=True, related_name="edits",
                               help_text="The sheet it came in with, if any")

    class Meta:
        db_table = "knowledge_edit"
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["subject", "status"], name="knowledge_edit_subject"),   # a page's accepted edits
                   models.Index(fields=["status", "-created_at"], name="knowledge_edit_list")]  # the list of changes

    def __str__(self):
        return f"{self.get_kind_display()}: {self.name}"


class KnowledgeUpload(models.Model):
    """A sheet with many changes (knowledge_sheet.py). Its edits are drafts until an editor applies them all."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="fact_uploads")
    filename = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    applied_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    rows = models.PositiveIntegerField(default=0)
    unchanged = models.PositiveIntegerField(default=0, help_text="Rows that said what the page says already")
    warnings = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "knowledge_upload"
        ordering = ["-id"]

    def __str__(self):
        return self.filename


class KnowledgeLoadJob(models.Model):
    """One web upload of a knowledge-graph release ZIP (check first, then load in the background)."""

    class Status(models.TextChoices):
        CHECKED = "checked", "Checked"
        QUEUED = "queued", "Queued"
        LOADING = "loading", "Loading"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        DISCARDED = "discarded", "Discarded"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.CharField(max_length=40)
    original_filename = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CHECKED)
    stage = models.CharField(max_length=120, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    facts_loaded = models.PositiveIntegerField(default=0)
    sources_loaded = models.PositiveIntegerField(default=0)
    facts_hidden = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    zip_path = models.CharField(max_length=500, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="knowledge_load_jobs")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "knowledge_load_job"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.version} ({self.get_status_display()})"


class TaxonEditLock(models.Model):
    """Tracks which editor currently holds the editing lock for a taxon's facts."""

    LOCK_TIMEOUT_MINUTES = 30

    subject = models.CharField(max_length=120, unique=True)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="taxon_edit_locks",
    )
    locked_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "taxon_edit_lock"
        indexes = [models.Index(fields=["updated_at"], name="taxon_edit_lock_updated_idx")]

    def __str__(self):
        return f"{self.subject} ({self.locked_by})"

    def is_expired(self) -> bool:
        from datetime import timedelta
        from django.utils import timezone
        return timezone.now() - self.updated_at > timedelta(minutes=self.LOCK_TIMEOUT_MINUTES)

    @classmethod
    def cleanup_expired_locks(cls):
        from datetime import timedelta
        from django.utils import timezone
        cutoff = timezone.now() - timedelta(minutes=cls.LOCK_TIMEOUT_MINUTES)
        expired = cls.objects.filter(updated_at__lt=cutoff)
        count = expired.count()
        expired.delete()
        return count

    @classmethod
    def active_holder(cls, subject):
        """Return the active non-expired lock for ``subject``, or None (cleaning up if expired)."""
        lock = cls.objects.select_related("locked_by").filter(subject=subject).first()
        if lock is None:
            return None
        if lock.is_expired():
            lock.delete()
            return None
        return lock


class KeyLogicRule(models.Model):
    """Deterministic logic rules governing valid leads in the Identification Key."""

    class RuleType(models.TextChoices):
        INCOMPATIBLE_PAIR = "incompatible_pair", "Cannot share a lead"
        ORDINAL_SCALE = "ordinal_scale", "Ordered scale (contiguous cuts)"
        SYNONYM_GROUP = "synonym_group", "Must stay together (synonyms)"
        BLOCKED_TERM = "blocked_term", "Block state or character"

    slug = models.SlugField(
        max_length=120,
        unique=True,
        null=True,
        blank=True,
        help_text="Stable identifier for built-in default rules.",
    )
    rule_type = models.CharField(
        max_length=32,
        choices=RuleType.choices,
        db_index=True,
    )
    title = models.CharField(max_length=160)
    character_pattern = models.CharField(
        max_length=160,
        default="*",
        help_text="Case-insensitive glob matched against character ID, group, or aspect. Use * for all characters.",
    )
    terms = models.JSONField(default=list)
    note = models.TextField(blank=True, default="")
    active = models.BooleanField(default=True, db_index=True)
    is_default = models.BooleanField(default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="key_logic_rules_updated",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "key_logic_rule"
        ordering = ["rule_type", "title", "id"]

    def __str__(self):
        return f"{self.title} ({self.get_rule_type_display()})"
