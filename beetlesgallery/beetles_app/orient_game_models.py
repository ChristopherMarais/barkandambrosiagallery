"""
Orientation game models: player totals, per-ROI view-angle answers, and curator/auto-apply reviews.
"""
import uuid

from django.conf import settings
from django.db import models


class OrientGamePlayer(models.Model):
    """A player's Orientation game totals, recomputed from their answers, and proven-expert status."""

    player = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="orient_game_player",
    )
    answers = models.PositiveIntegerField(default=0)
    checks = models.PositiveIntegerField(default=0)
    checks_right = models.PositiveIntegerField(default=0)
    settled_right = models.PositiveIntegerField(default=0)
    points = models.FloatField(default=0.0)
    proven = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "orient_game_player"

    def __str__(self):
        return f"{self.player_id}: {self.points:g} orient points"


class OrientGameAnswer(models.Model):
    """One Orientation question served to a player, and what they picked. ``choice`` is blank while pending."""

    class Kind(models.TextChoices):
        CHECK = "check", "Known orientation check"
        SETTLED = "settled", "Settled consensus check"
        OPEN = "open", "Open orientation vote"

    player = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="orient_game_answers",
    )
    beetle = models.ForeignKey(
        "Beetles",
        on_delete=models.CASCADE,
        related_name="orient_game_answers",
    )
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.OPEN)
    expected = models.CharField(max_length=24, blank=True)
    choice = models.CharField(max_length=24, blank=True)
    correct = models.BooleanField(null=True, blank=True)
    points = models.FloatField(default=0.0)
    response_seconds = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "orient_game_answer"
        constraints = [
            models.UniqueConstraint(
                fields=("player", "beetle"),
                name="orient_answer_unique_player_beetle",
            ),
        ]
        indexes = [
            models.Index(fields=["player", "answered_at"], name="orient_ans_player_time_idx"),
            models.Index(fields=["beetle", "choice"], name="orient_ans_beetle_choice_idx"),
            models.Index(fields=["player", "choice"], name="orient_ans_player_choice_idx"),
            models.Index(fields=["choice", "beetle"], name="orient_ans_choice_beetle_idx"),
        ]

    def __str__(self):
        return f"{self.player_id}: {self.beetle_id} ({self.choice or 'pending'})"


class OrientReview(models.Model):
    """A curator decision or proven-expert auto-apply on an orientation proposal for one ROI."""

    class Decision(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        DISMISSED = "dismissed", "Dismissed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    roi = models.ForeignKey(
        "Beetles",
        on_delete=models.CASCADE,
        related_name="orient_reviews",
    )
    decision = models.CharField(max_length=10, choices=Decision.choices)
    aspect = models.CharField(max_length=32)
    answers = models.PositiveIntegerField(default=0)
    support = models.FloatField(default=0.0)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orient_reviews",
    )
    reviewed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "orient_review"
        ordering = ["-reviewed_at"]
        indexes = [
            models.Index(fields=["roi", "-reviewed_at"], name="orient_rev_roi_time_idx"),
        ]

    def __str__(self):
        return f"{self.roi_id}: {self.decision} ({self.aspect})"
