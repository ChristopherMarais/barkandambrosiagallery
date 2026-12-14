"""
What the literature says about each beetle (the knowledge graph), as ordinary tables.

A fact is one statement about one species, genus, tribe or subfamily ("Ips typographus has the host plant Picea abies"),
with the sources that state it. The rows come from a release of the knowledge graph (manage.py load_knowledge); nothing
here is written by hand. docs/knowledge.md says how it fits together.

Facts are tied to the species list by ``subject`` ("species:" + valid_species_id, "genus:Ips"), not by a foreign key:
uploading a new species list must never be able to delete facts.
"""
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

    class Meta:
        db_table = "knowledge_source"

    def __str__(self):
        return self.citation[:80]


class KnowledgeFact(models.Model):
    class Section(models.TextChoices):
        HOSTS = "hosts", "Host plants"
        FUNGI = "fungi", "Fungi"
        ORGANISMS = "organisms", "Enemies and other organisms"
        PLACES = "places", "Distribution"
        SIZE = "size", "Size"
        TRAITS = "traits", "Morphology"
        DNA = "dna", "DNA records"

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
