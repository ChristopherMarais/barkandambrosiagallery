# Generated manually for OrientGamePlayer, OrientGameAnswer, and OrientReview

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0073_alter_knowledgefact_section"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OrientGamePlayer",
            fields=[
                (
                    "player",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="orient_game_player",
                        serialize=False,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                ("answers", models.PositiveIntegerField(default=0)),
                ("checks", models.PositiveIntegerField(default=0)),
                ("checks_right", models.PositiveIntegerField(default=0)),
                ("settled_right", models.PositiveIntegerField(default=0)),
                ("points", models.FloatField(default=0.0)),
                ("proven", models.BooleanField(default=False)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "orient_game_player",
            },
        ),
        migrations.CreateModel(
            name="OrientGameAnswer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("check", "Known orientation check"),
                            ("settled", "Settled consensus check"),
                            ("open", "Open orientation vote"),
                        ],
                        default="open",
                        max_length=12,
                    ),
                ),
                ("expected", models.CharField(blank=True, max_length=24)),
                ("choice", models.CharField(blank=True, max_length=24)),
                ("correct", models.BooleanField(blank=True, null=True)),
                ("points", models.FloatField(default=0.0)),
                ("response_seconds", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                (
                    "beetle",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="orient_game_answers",
                        to="beetles_app.beetles",
                    ),
                ),
                (
                    "player",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="orient_game_answers",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "orient_game_answer",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("player", "beetle"),
                        name="orient_answer_unique_player_beetle",
                    ),
                ],
                "indexes": [
                    models.Index(fields=["player", "answered_at"], name="orient_ans_player_time_idx"),
                    models.Index(fields=["beetle", "choice"], name="orient_ans_beetle_choice_idx"),
                    models.Index(fields=["player", "choice"], name="orient_ans_player_choice_idx"),
                    models.Index(fields=["choice", "beetle"], name="orient_ans_choice_beetle_idx"),
                ],
            },
        ),
        migrations.CreateModel(
            name="OrientReview",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                (
                    "decision",
                    models.CharField(
                        choices=[("accepted", "Accepted"), ("dismissed", "Dismissed")],
                        max_length=10,
                    ),
                ),
                ("aspect", models.CharField(max_length=32)),
                ("answers", models.PositiveIntegerField(default=0)),
                ("support", models.FloatField(default=0.0)),
                ("reviewed_at", models.DateTimeField(auto_now_add=True)),
                (
                    "reviewed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="orient_reviews",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "roi",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="orient_reviews",
                        to="beetles_app.beetles",
                    ),
                ),
            ],
            options={
                "db_table": "orient_review",
                "ordering": ["-reviewed_at"],
                "indexes": [
                    models.Index(fields=["roi", "-reviewed_at"], name="orient_rev_roi_time_idx"),
                ],
            },
        ),
    ]
