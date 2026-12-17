# Generated for renaming KnowledgeFact.Section.DNA label to "Genetic resources"

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0072_morph_game"),
    ]

    operations = [
        migrations.AlterField(
            model_name="knowledgefact",
            name="section",
            field=models.CharField(
                choices=[
                    ("hosts", "Host plants"),
                    ("fungi", "Fungi"),
                    ("organisms", "Enemies and other organisms"),
                    ("places", "Distribution"),
                    ("size", "Size"),
                    ("traits", "Morphology"),
                    ("dna", "Genetic resources"),
                ],
                max_length=10,
            ),
        ),
    ]
