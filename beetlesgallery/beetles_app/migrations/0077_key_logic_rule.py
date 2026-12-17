# Generated manually for strictly additive KeyLogicRule table + idempotent default rule seeding.

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def seed_default_key_logic_rules(apps, schema_editor):
    from beetlesgallery.beetles_app.knowledge_key_rules import DEFAULT_KEY_LOGIC_RULES

    KeyLogicRule = apps.get_model("beetles_app", "KeyLogicRule")
    for spec in DEFAULT_KEY_LOGIC_RULES:
        KeyLogicRule.objects.get_or_create(
            slug=spec["slug"],
            defaults={
                "rule_type": spec["rule_type"],
                "title": spec["title"],
                "character_pattern": spec["character_pattern"],
                "terms": spec["terms"],
                "note": spec.get("note", ""),
                "active": True,
                "is_default": True,
            },
        )


class Migration(migrations.Migration):
    DATA_MIGRATION_REVIEWED = (
        "Seeds idempotent built-in identification key logic rules (KeyLogicRule) "
        "using get_or_create by slug without modifying or deleting existing records."
    )

    dependencies = [
        ("beetles_app", "0076_species_featured_image"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="KeyLogicRule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "slug",
                    models.SlugField(
                        blank=True,
                        help_text="Stable identifier for built-in default rules.",
                        max_length=120,
                        null=True,
                        unique=True,
                    ),
                ),
                (
                    "rule_type",
                    models.CharField(
                        choices=[
                            ("incompatible_pair", "Cannot share a lead"),
                            ("ordinal_scale", "Ordered scale (contiguous cuts)"),
                            ("synonym_group", "Must stay together (synonyms)"),
                            ("blocked_term", "Block state or character"),
                        ],
                        db_index=True,
                        max_length=32,
                    ),
                ),
                ("title", models.CharField(max_length=160)),
                (
                    "character_pattern",
                    models.CharField(
                        default="*",
                        help_text="Case-insensitive glob matched against character ID, group, or aspect. Use * for all characters.",
                        max_length=160,
                    ),
                ),
                ("terms", models.JSONField(default=list)),
                ("note", models.TextField(blank=True, default="")),
                ("active", models.BooleanField(db_index=True, default=True)),
                ("is_default", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "updated_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="key_logic_rules_updated",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "key_logic_rule",
                "ordering": ["rule_type", "title", "id"],
            },
        ),
        migrations.RunPython(seed_default_key_logic_rules, migrations.RunPython.noop),
    ]
