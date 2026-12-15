import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("beetles_app", "0066_knowledge_load_job"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PlayerFactSkill",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("rank", models.CharField(choices=[("subfamily", "Subfamily"), ("tribe", "Tribe"), ("genus", "Genus")], max_length=12)),
                ("branch", models.CharField(max_length=100)),
                ("checked", models.PositiveIntegerField(default=0, help_text="Sources checked in this group.")),
                ("checks", models.PositiveIntegerField(default=0, help_text="Reading checks answered in this group.")),
                ("checks_right", models.PositiveIntegerField(default=0)),
                ("recall", models.PositiveIntegerField(default=0, help_text="Memory recall checks answered in this group.")),
                ("recall_right", models.PositiveIntegerField(default=0)),
                ("proven", models.BooleanField(default=False, help_text="Literature expert in this beetle group.")),
                ("proven_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("player", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="fact_skills", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "fact_game_player_skill",
                "indexes": [models.Index(fields=["rank", "branch", "proven"], name="fact_game_skill_branch")],
                "constraints": [models.UniqueConstraint(fields=("player", "rank", "branch"), name="fact_game_skill_uniq")],
            },
        ),
    ]

