import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

import beetlesgallery.lab.models
from beetlesgallery.beetles_app.player_names import shown_name

WHO = (("Load", "by"), ("Name", "decided_by"), ("HistoricalName", "decided_by"), ("HistoricalName", "history_user"),
       ("SwitchDay", "by"), ("Update", "by"))   # the tables, and the account in each


def write_names(apps, schema_editor):
    """In the rows that are there already."""
    for table, person in WHO:
        rows = apps.get_model("lab", table).objects.filter(**{f"{person}__username__isnull": False}).order_by()
        for account, username in rows.values_list(person, f"{person}__username").distinct():
            rows.filter(**{person: account}).update(**{f"{person}_name": shown_name(username)})


def name_of(person):
    return beetlesgallery.lab.models.TheirName(person, blank=True, default="", editable=False, max_length=150)


def has_their_name(table, person="by"):
    return models.CheckConstraint(name=f"lab_{table}_has_their_name", condition=models.Q(**{person: None}) | ~models.Q(**{f"{person}_name": ""}))


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("lab", "0004_for_one_superuser_at_first"),
    ]

    operations = [
        migrations.CreateModel(
            name="Download",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=10, choices=[
                    ("table", "Table for Excel"), ("public", "Darwin Core Archive, public samples"), ("all", "Darwin Core Archive, all samples"),
                    ("old site", "For the lab's old site")])),
                ("searched", models.TextField(blank=True, default="")),
                ("address", models.TextField(blank=True, default="")),
                ("samples", models.PositiveIntegerField()),
                ("private", models.PositiveIntegerField()),
                ("by", models.ForeignKey(db_index=False, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("by_name", name_of("by")),
                ("made_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"ordering": ["-id"], "constraints": [has_their_name("download")]},
        ),
        *(migrations.AddField(table.lower(), f"{person}_name", name_of(person)) for table, person in WHO),
        migrations.RunPython(write_names, migrations.RunPython.noop),
        migrations.AddConstraint("load", has_their_name("load")),
        migrations.AddConstraint("name", has_their_name("name", "decided_by")),
        migrations.AddConstraint("switchday", has_their_name("switch_day")),
        migrations.AddConstraint("update", has_their_name("update")),
    ]
