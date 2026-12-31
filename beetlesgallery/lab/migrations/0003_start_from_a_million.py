from django.db import migrations

# In these tables the lab's own numbers are ids as well, so what is made here counts from a million on. Migration 0002 said so only for the next
# number. When the tables were emptied (staging, with each update) or copied without their rows, they counted from 1 again: a name that was new
# got the number of another one, and the sample could not be saved.
TABLES = ("lab_event", "lab_identification", "lab_name")


def start_with(number):
    return [f'ALTER TABLE "{table}" ALTER COLUMN "id" SET START WITH {number}' for table in TABLES]


class Migration(migrations.Migration):

    dependencies = [
        ('lab', '0002_files_and_edits'),
    ]

    operations = [
        migrations.RunSQL(start_with(1_000_000), start_with(1)),
    ]
