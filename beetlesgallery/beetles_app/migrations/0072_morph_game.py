# Generated manually for MorphPartConsensus, MorphGameAnswer, and MorphGamePlayer

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0071_species_draft_change"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MorphGamePlayer",
            fields=[
                (
                    "player",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="morph_game_player",
                        serialize=False,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                ("answers", models.PositiveIntegerField(default=0)),
                ("pins", models.PositiveIntegerField(default=0)),
                ("checks", models.PositiveIntegerField(default=0)),
                ("checks_right", models.PositiveIntegerField(default=0)),
                ("points", models.FloatField(default=0)),
                (
                    "proven",
                    models.BooleanField(
                        default=False,
                        help_text="Reliable Morphology annotator whose pins count toward settling part consensus.",
                    ),
                ),
            ],
            options={
                "db_table": "morph_game_player",
            },
        ),
        migrations.CreateModel(
            name="MorphGameAnswer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("question", models.CharField(help_text="Deterministic key for the question served.", max_length=40)),
                ("format", models.CharField(default="check_photo", max_length=20)),
                ("kind", models.CharField(default="real", max_length=10)),
                ("fact_id", models.CharField(blank=True, help_text="KnowledgeFact.fact_id", max_length=80)),
                ("subject", models.CharField(help_text="species:<valid_species_id>", max_length=120)),
                ("character", models.CharField(blank=True, help_text="KnowledgeFact.target character id", max_length=160)),
                ("body_part", models.CharField(blank=True, max_length=80)),
                ("body_region", models.CharField(blank=True, max_length=40)),
                ("beetle_id", models.CharField(blank=True, help_text="Target Beetles.id UUID string", max_length=64)),
                ("shown", models.JSONField(default=dict, help_text="Server-side snapshot of the question shown to the player.")),
                ("pin_x", models.FloatField(blank=True, null=True)),
                ("pin_y", models.FloatField(blank=True, null=True)),
                ("pin_hit", models.BooleanField(blank=True, null=True)),
                (
                    "pin_check",
                    models.BooleanField(
                        default=False,
                        help_text="True if this photo+part already had a gold or settled consensus pin when served.",
                    ),
                ),
                ("choice", models.CharField(blank=True, max_length=20)),
                ("picked", models.CharField(blank=True, max_length=500)),
                ("text", models.TextField(blank=True)),
                ("paid", models.BooleanField(default=True)),
                ("flag", models.CharField(blank=True, max_length=10)),
                ("right", models.BooleanField(blank=True, null=True)),
                ("points_first", models.FloatField(blank=True, null=True)),
                ("points", models.FloatField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                ("seconds", models.PositiveIntegerField(blank=True, null=True)),
                (
                    "player",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="morph_game_answers",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "morph_game_answer",
                "indexes": [
                    models.Index(fields=["player", "answered_at"], name="morph_ans_player_time_idx"),
                    models.Index(fields=["player", "choice"], name="morph_ans_player_choice_idx"),
                    models.Index(fields=["beetle_id", "body_part"], name="morph_ans_beetle_part_idx"),
                    models.Index(fields=["fact_id"], name="morph_ans_fact_id_idx"),
                    models.Index(fields=["subject"], name="morph_ans_subject_idx"),
                ],
            },
        ),
        migrations.CreateModel(
            name="MorphPartConsensus",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "beetle_id",
                    models.CharField(
                        help_text="Beetles.id UUID string (no FK so media/species reloads never wipe annotations).",
                        max_length=64,
                    ),
                ),
                ("subject", models.CharField(help_text="species:<valid_species_id>", max_length=120)),
                (
                    "body_part",
                    models.CharField(
                        help_text="Canonical lowercase body part name, e.g. 'pronotum', 'elytral declivity'.",
                        max_length=80,
                    ),
                ),
                ("body_region", models.CharField(blank=True, max_length=40)),
                ("x", models.FloatField(blank=True, help_text="ROI-normalized X coordinate (0..1).", null=True)),
                ("y", models.FloatField(blank=True, help_text="ROI-normalized Y coordinate (0..1).", null=True)),
                (
                    "spread",
                    models.FloatField(
                        blank=True,
                        help_text="Median Euclidean distance of player pins from the consensus point (ROI units).",
                        null=True,
                    ),
                ),
                ("not_visible", models.BooleanField(default=False, help_text="True when settled as not visible from this angle.")),
                ("n_pins", models.PositiveIntegerField(default=0)),
                ("n_not_visible", models.PositiveIntegerField(default=0)),
                ("curator_verified", models.BooleanField(default=False)),
                (
                    "settled",
                    models.BooleanField(
                        default=False,
                        help_text="True when curator_verified or enough reliable players clustered tightly or agreed not_visible.",
                    ),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "curator",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "morph_part_consensus",
                "indexes": [
                    models.Index(fields=["subject", "settled"], name="morph_cons_subj_settled_idx"),
                    models.Index(fields=["body_part", "settled"], name="morph_cons_part_settled_idx"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("beetle_id", "body_part"),
                        name="morph_part_consensus_beetle_part_uniq",
                    ),
                ],
            },
        ),
    ]
