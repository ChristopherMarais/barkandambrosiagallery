import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models


class Migration(migrations.Migration):
    """Where vials are kept (docs/samples.md, "Storage"). Two new tables, and nothing else changes."""

    dependencies = [
        ("lab", "0006_locked_history"),
    ]

    operations = [
        migrations.CreateModel(
            name="StoragePlace",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100, verbose_name="Name")),
                ("notes", models.TextField(blank=True, default="", verbose_name="Notes")),
                ("inside", models.ForeignKey(blank=True, db_index=False, null=True, on_delete=django.db.models.deletion.PROTECT,
                                             related_name="places", to="lab.storageplace", verbose_name="In")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(django.db.models.functions.text.Lower("name"), models.F("inside"), name="lab_storage_place_once",
                                            nulls_distinct=False),
                    models.CheckConstraint(condition=models.Q(models.Q(("name", ""), _negated=True), models.Q(("name__contains", ">"), _negated=True)),
                                           name="lab_storage_place_has_a_name"),
                ],
            },
        ),
        migrations.CreateModel(
            name="StorageNumbers",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("first", models.PositiveIntegerField()),
                ("last", models.PositiveIntegerField()),
                ("place", models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name="numbers", to="lab.storageplace")),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(condition=models.Q(("first__gte", 1), ("last__gte", models.F("first"))), name="lab_storage_numbers_in_order"),
                ],
            },
        ),
        migrations.RunSQL(   # no number is in two places
            "alter table lab_storagenumbers add constraint lab_storage_number_once exclude using gist (int4range(first, last, '[]') with &&)",
            "alter table lab_storagenumbers drop constraint lab_storage_number_once"),
    ]
