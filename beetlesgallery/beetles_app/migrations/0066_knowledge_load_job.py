import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0065_access_switches"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="KnowledgeLoadJob",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("version", models.CharField(max_length=40)),
                ("original_filename", models.CharField(blank=True, max_length=255)),
                ("status", models.CharField(
                    choices=[
                        ("checked", "Checked"),
                        ("queued", "Queued"),
                        ("loading", "Loading"),
                        ("done", "Done"),
                        ("failed", "Failed"),
                        ("discarded", "Discarded"),
                    ],
                    default="checked",
                    max_length=20,
                )),
                ("stage", models.CharField(blank=True, max_length=120)),
                ("summary", models.JSONField(blank=True, default=dict)),
                ("facts_loaded", models.PositiveIntegerField(default=0)),
                ("sources_loaded", models.PositiveIntegerField(default=0)),
                ("facts_hidden", models.PositiveIntegerField(default=0)),
                ("error", models.TextField(blank=True)),
                ("zip_path", models.CharField(blank=True, max_length=500)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("uploaded_by", models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="knowledge_load_jobs",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                "db_table": "knowledge_load_job",
                "ordering": ["-created_at"],
            },
        ),
    ]

