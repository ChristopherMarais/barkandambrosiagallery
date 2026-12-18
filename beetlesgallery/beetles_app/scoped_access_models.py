"""
Object-level scoped access models:
  - ImageAssignment: grants a user scoped annotate/edit access to specific unvalidated ImageAssets.
  - TaxonAssignment: grants a user scoped taxonomy fact editing within a specific taxon branch (and optional sections).
  - AssignmentAuditLog: immutable audit trail of superuser assignment and revocation events.
"""
from django.conf import settings
from django.db import models


class ImageAssignment(models.Model):
    """Assigns a specific ImageAsset to an active user for scoped annotation and metadata editing."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="image_assignments",
    )
    image_asset = models.ForeignKey(
        "ImageAsset",
        on_delete=models.CASCADE,
        related_name="assignments",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        db_table = "image_assignment"
        ordering = ["-assigned_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=("user", "image_asset"),
                name="uniq_image_assignment_user_asset",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "assigned_at"], name="img_assign_user_at_idx"),
            models.Index(fields=["image_asset", "user"], name="img_assign_asset_user_idx"),
        ]

    def __str__(self):
        return f"{self.user} -> {self.image_asset_id}"


class TaxonAssignment(models.Model):
    """Assigns a specific taxonomic branch (and optional section allowlist) for scoped fact editing."""

    class Rank(models.TextChoices):
        SUBFAMILY = "subfamily", "Subfamily"
        TRIBE = "tribe", "Tribe"
        GENUS = "genus", "Genus"
        SPECIES = "species", "Species"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="taxon_assignments",
    )
    rank = models.CharField(max_length=16, choices=Rank.choices)
    taxon_value = models.CharField(max_length=150)
    sections = models.JSONField(
        default=list,
        blank=True,
        help_text="Empty list allows all fact sections; non-empty restricts editing to the listed KnowledgeFact.Section keys.",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        db_table = "taxon_assignment"
        ordering = ["-assigned_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=("user", "rank", "taxon_value"),
                name="uniq_taxon_assignment_user_branch",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "rank", "taxon_value"], name="taxon_assign_user_branch_idx"),
        ]

    def __str__(self):
        return f"{self.user} -> {self.rank}:{self.taxon_value}"


class AssignmentAuditLog(models.Model):
    """Append-only audit record for scoped image and taxon assignment changes."""

    class Action(models.TextChoices):
        ASSIGN_IMAGES = "assign_images", "Assign images"
        REVOKE_IMAGES = "revoke_images", "Revoke images"
        ASSIGN_TAXON = "assign_taxon", "Assign taxon branch"
        REVOKE_TAXON = "revoke_taxon", "Revoke taxon branch"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assignment_audit_entries",
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    summary = models.CharField(max_length=500)
    count = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "assignment_audit_log"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.action} ({self.count}): {self.summary}"
