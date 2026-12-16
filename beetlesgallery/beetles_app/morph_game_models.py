"""
Morphology game models: spatial body-part landmark consensus, player answers, and player totals (docs/morph_game.md).

Rows reference beetles, facts, and taxa by string IDs rather than foreign keys so media reloads, knowledge-graph
reloads, or species-table replacements never wipe annotations or player history.
"""
from django.conf import settings
from django.db import models


class MorphPartConsensus(models.Model):
    """
    Spatial consensus (or curator gold seed) for one ``(beetle_id, body_part)`` pair in ROI-normalized
    coordinates ``[0..1, 0..1]`` relative to the specimen bounding box.
    """

    beetle_id = models.CharField(
        max_length=64,
        help_text="Beetles.id UUID string (no FK so media/species reloads never wipe annotations).",
    )
    subject = models.CharField(max_length=120, help_text="species:<valid_species_id>")
    body_part = models.CharField(
        max_length=80,
        help_text="Canonical lowercase body part name, e.g. 'pronotum', 'elytral declivity'.",
    )
    body_region = models.CharField(max_length=40, blank=True)
    x = models.FloatField(null=True, blank=True, help_text="ROI-normalized X coordinate (0..1).")
    y = models.FloatField(null=True, blank=True, help_text="ROI-normalized Y coordinate (0..1).")
    spread = models.FloatField(
        null=True,
        blank=True,
        help_text="Median Euclidean distance of player pins from the consensus point (ROI units).",
    )
    not_visible = models.BooleanField(default=False, help_text="True when settled as not visible from this angle.")
    n_pins = models.PositiveIntegerField(default=0)
    n_not_visible = models.PositiveIntegerField(default=0)
    curator_verified = models.BooleanField(default=False)
    curator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    settled = models.BooleanField(
        default=False,
        help_text="True when curator_verified or enough reliable players clustered tightly or agreed not_visible.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "morph_part_consensus"
        constraints = [
            models.UniqueConstraint(
                fields=["beetle_id", "body_part"],
                name="morph_part_consensus_beetle_part_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["subject", "settled"], name="morph_cons_subj_settled_idx"),
            models.Index(fields=["body_part", "settled"], name="morph_cons_part_settled_idx"),
        ]

    def __str__(self):
        state = "not visible" if self.not_visible else f"({self.x:.2f}, {self.y:.2f})" if self.x is not None else "open"
        return f"{self.beetle_id[:8]} {self.body_part}: {state}"


class MorphGameAnswer(models.Model):
    """One Morphology game question handed to one player, and what they answered. ``choice`` is empty while pending."""

    class Format(models.TextChoices):
        CHECK_PHOTO = "check_photo", "Inspect & pinpoint"
        MATCH_BEETLE = "match_beetle", "Match the beetle"

    class Kind(models.TextChoices):
        REAL = "real", "Open morphology fact"
        SETTLED = "settled", "Settled check"
        SURE = "sure", "High-confidence check"

    class Choice(models.TextChoices):
        MATCH = "match", "Matches recorded trait"
        MISMATCH = "mismatch", "Does not match"
        WRONG_OPT = "wrong_opt", "Picked decoy option"
        NOT_VISIBLE = "not_visible", "Part not visible"
        SKIP = "skip", "Skipped"

    class Flag(models.TextChoices):
        SENT = "sent", "Sent to the editors"
        HELD = "held", "Kept here, not sent"

    player = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="morph_game_answers",
    )
    question = models.CharField(max_length=40, help_text="Deterministic key for the question served.")
    format = models.CharField(max_length=20, default=Format.CHECK_PHOTO)
    kind = models.CharField(max_length=10, default=Kind.REAL)
    fact_id = models.CharField(max_length=80, blank=True, help_text="KnowledgeFact.fact_id")
    subject = models.CharField(max_length=120, help_text="species:<valid_species_id>")
    character = models.CharField(max_length=160, blank=True, help_text="KnowledgeFact.target character id")
    body_part = models.CharField(max_length=80, blank=True)
    body_region = models.CharField(max_length=40, blank=True)
    beetle_id = models.CharField(max_length=64, blank=True, help_text="Target Beetles.id UUID string")
    shown = models.JSONField(default=dict, help_text="Server-side snapshot of the question shown to the player.")
    pin_x = models.FloatField(null=True, blank=True)
    pin_y = models.FloatField(null=True, blank=True)
    pin_hit = models.BooleanField(null=True, blank=True)
    pin_check = models.BooleanField(
        default=False,
        help_text="True if this photo+part already had a gold or settled consensus pin when served.",
    )
    choice = models.CharField(max_length=20, blank=True)
    picked = models.CharField(max_length=500, blank=True)
    text = models.TextField(blank=True)
    paid = models.BooleanField(default=True)
    flag = models.CharField(max_length=10, blank=True)
    right = models.BooleanField(null=True, blank=True)
    points_first = models.FloatField(null=True, blank=True)
    points = models.FloatField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    seconds = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = "morph_game_answer"
        indexes = [
            models.Index(fields=["player", "answered_at"], name="morph_ans_player_time_idx"),
            models.Index(fields=["player", "choice"], name="morph_ans_player_choice_idx"),
            models.Index(fields=["beetle_id", "body_part"], name="morph_ans_beetle_part_idx"),
            models.Index(fields=["fact_id"], name="morph_ans_fact_id_idx"),
            models.Index(fields=["subject"], name="morph_ans_subject_idx"),
        ]

    def __str__(self):
        return f"{self.player_id}: {self.format} {self.subject} {self.body_part} ({self.choice or 'open'})"


class MorphGamePlayer(models.Model):
    """A player's Morphology totals, always recomputed from their answers, and whether their pins promote consensus."""

    player = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="morph_game_player",
    )
    answers = models.PositiveIntegerField(default=0)
    pins = models.PositiveIntegerField(default=0)
    checks = models.PositiveIntegerField(default=0)
    checks_right = models.PositiveIntegerField(default=0)
    points = models.FloatField(default=0)
    proven = models.BooleanField(
        default=False,
        help_text="Reliable Morphology annotator whose pins count toward settling part consensus.",
    )

    class Meta:
        db_table = "morph_game_player"

    def __str__(self):
        return f"{self.player_id}: {self.points:g} morph points"
