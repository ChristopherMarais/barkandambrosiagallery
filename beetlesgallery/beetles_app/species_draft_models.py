"""
Models for the inline species & synonym draft editor (PR-T3).

All species/synonym edits are staged inside a single-writer SpeciesDraftSession
before being atomically published to live Taxon/Synonym tables, exported to
versioned CSV archives, and recorded in SpeciesVersionLog.
"""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


class SpeciesDraftSession(models.Model):
    """Single-writer active draft lock for inline species & synonym editing."""

    SINGLETON_ACTIVE = "active"
    LOCK_TIMEOUT_MINUTES = 60

    singleton_key = models.CharField(
        max_length=32,
        unique=True,
        default=SINGLETON_ACTIVE,
    )
    editor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="species_draft_sessions",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "species_draft_session"

    def __str__(self):
        return f"Species draft ({self.editor})"

    def is_expired(self) -> bool:
        return timezone.now() - self.updated_at > timedelta(minutes=self.LOCK_TIMEOUT_MINUTES)


class SpeciesDraftChange(models.Model):
    """One staged species or synonym change inside the active draft session."""

    class Kind(models.TextChoices):
        EDIT_SPECIES = "edit_species", "Edit species"
        ADD_SPECIES = "add_species", "Add species"
        SPLIT_SPECIES = "split_species", "Split species"
        MERGE_SPECIES = "merge_species", "Join / merge species"
        ADD_SYNONYM = "add_synonym", "Add synonym"
        EDIT_SYNONYM = "edit_synonym", "Edit synonym"
        DELETE_SYNONYM = "delete_synonym", "Delete synonym"

    session = models.ForeignKey(
        SpeciesDraftSession,
        on_delete=models.CASCADE,
        related_name="changes",
    )
    kind = models.CharField(max_length=32, choices=Kind.choices)
    target_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="valid_species_id for species changes, name_id for synonym changes.",
    )
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "species_draft_change"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(
                fields=["session", "kind", "target_id"],
                name="species_draft_target_idx",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} ({self.target_id})"


class SpeciesVersionLog(models.Model):
    """Immutable audit log of every published species/synonym taxonomy version."""

    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="species_versions_published",
    )
    published_at = models.DateTimeField(auto_now_add=True, db_index=True)
    note = models.TextField()
    changes_count = models.PositiveIntegerField(default=0)
    summary = models.JSONField(default=list, blank=True)
    valid_species_archive = models.CharField(max_length=255, blank=True, default="")
    described_names_archive = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        db_table = "species_version_log"
        ordering = ["-published_at", "-id"]

    def __str__(self):
        return f"Species version #{self.pk} ({self.changes_count} changes)"
