# Generated for GamePreference.selected_modes and GameReport.Reason.BAD_BOX label rename

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0074_orient_game"),
    ]

    operations = [
        migrations.AddField(
            model_name="gamepreference",
            name="selected_modes",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text="Unlocked game modes included in the player's shuffle (empty means all unlocked modes).",
            ),
        ),
        migrations.AlterField(
            model_name="gamereport",
            name="reason",
            field=models.CharField(
                choices=[
                    ("wrong_label", "The name looks wrong"),
                    ("bad_box", "Bad box"),
                    ("bad_image", "Photo problem (blurry, not a beetle, ...)"),
                    ("other", "Something else"),
                ],
                max_length=12,
            ),
        ),
    ]
