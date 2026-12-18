# Strictly additive migration adding KnowledgeEdit.Kind.VALIDATE ("validate", "Validation").

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0077_key_logic_rule"),
    ]

    operations = [
        migrations.AlterField(
            model_name="knowledgeedit",
            name="kind",
            field=models.CharField(
                choices=[
                    ("correct", "Correction"),
                    ("source", "Another source"),
                    ("remove", "Removal"),
                    ("add", "New fact"),
                    ("validate", "Validation"),
                ],
                max_length=10,
            ),
        ),
    ]
