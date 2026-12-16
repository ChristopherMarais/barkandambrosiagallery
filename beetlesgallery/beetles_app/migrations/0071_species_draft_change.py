# Generated manually for SpeciesDraftSession, SpeciesDraftChange, and SpeciesVersionLog

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0070_taxon_edit_lock"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SpeciesDraftSession",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("singleton_key", models.CharField(default="active", max_length=32, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "editor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="species_draft_sessions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "species_draft_session",
            },
        ),
        migrations.CreateModel(
            name="SpeciesVersionLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("published_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("note", models.TextField()),
                ("changes_count", models.PositiveIntegerField(default=0)),
                ("summary", models.JSONField(blank=True, default=list)),
                ("valid_species_archive", models.CharField(blank=True, default="", max_length=255)),
                ("described_names_archive", models.CharField(blank=True, default="", max_length=255)),
                (
                    "published_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="species_versions_published",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "species_version_log",
                "ordering": ["-published_at", "-id"],
            },
        ),
        migrations.CreateModel(
            name="SpeciesDraftChange",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("edit_species", "Edit species"),
                            ("add_species", "Add species"),
                            ("add_synonym", "Add synonym"),
                            ("edit_synonym", "Edit synonym"),
                            ("delete_synonym", "Delete synonym"),
                        ],
                        max_length=32,
                    ),
                ),
                (
                    "target_id",
                    models.CharField(
                        db_index=True,
                        help_text="valid_species_id for species changes, name_id for synonym changes.",
                        max_length=255,
                    ),
                ),
                ("before", models.JSONField(blank=True, default=dict)),
                ("after", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "session",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="changes",
                        to="beetles_app.speciesdraftsession",
                    ),
                ),
            ],
            options={
                "db_table": "species_draft_change",
                "ordering": ["created_at", "id"],
                "indexes": [
                    models.Index(
                        fields=["session", "kind", "target_id"],
                        name="species_draft_target_idx",
                    ),
                ],
            },
        ),
    ]
