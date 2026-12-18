# Generated for Tilted multi-angle orientation keys (up to 3 "+"-joined cardinal views, e.g. "lateral+posterior+ventral")

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0078_fact_validation"),
    ]

    operations = [
        migrations.AlterField(
            model_name="orientgameanswer",
            name="choice",
            field=models.CharField(blank=True, max_length=48),
        ),
        migrations.AlterField(
            model_name="orientgameanswer",
            name="expected",
            field=models.CharField(blank=True, max_length=48),
        ),
        migrations.AlterField(
            model_name="orientreview",
            name="aspect",
            field=models.CharField(max_length=48),
        ),
    ]
