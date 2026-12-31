from django.conf import settings
from django.db import migrations

# On a site that has superusers already, Samples stays hidden from them too until one of them opens it on Account, Permissions (areas.py, SAMPLES_FOR)
KEY, NOBODY = "samples_superusers", "0"


def hide(apps, schema_editor):
    if apps.get_model(settings.AUTH_USER_MODEL).objects.filter(is_superuser=True).exists():
        apps.get_model("beetles_app", "AccessDefault").objects.get_or_create(key=KEY, defaults={"level": NOBODY})


def show(apps, schema_editor):
    apps.get_model("beetles_app", "AccessDefault").objects.filter(key=KEY).delete()


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('beetles_app', '0065_access_switches'),
        ('lab', '0003_start_from_a_million'),
    ]

    operations = [
        migrations.RunPython(hide, show),
    ]
