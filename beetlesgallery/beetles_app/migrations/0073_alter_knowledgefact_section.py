# Generated for renaming KnowledgeFact.Section.ORGANISMS and DNA display labels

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
                    ("organisms", "Pathogens, parasites and predators"),
                    ("places", "Distribution"),
                    ("size", "Size"),
                    ("traits", "Morphology"),
                    ("dna", "Genetic resources"),
                ],
                max_length=10,
            ),
        ),
    ]
