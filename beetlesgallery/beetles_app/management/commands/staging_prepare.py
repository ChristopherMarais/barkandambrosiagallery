"""
Get the staging site's database ready after a copy of production is loaded into it, and after every staging deploy
(docs/staging.md). Refuses to run anywhere but the staging site.

* Every email address becomes staging-<id>@staging.invalid, so nothing can reach a real person from staging. Also one
  inside another text: the name of an account can be an address.
* The names of people are made up: of accounts, and of those who asked for one, with the texts of their requests.
* Nobody can sign in with their own password, sessions and API tokens are dropped.
* The tables of the lab's sample database (lab_*) are emptied: the samples are not public. Only when staging's password is not
  public either (staging.is_public), a copy that somebody loaded there stays, with what was edited in it.
* The shared staging account (STAGING_ACCOUNT / STAGING_PASSWORD) exists, is a superuser that sees Samples too, and is the only
  way in. Without a password nobody gets in.

Safe to run again: it only ever changes the staging database.
"""
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, models, transaction
from django.db.models.functions import Cast, Concat, Left

from beetlesgallery.beetles_app import staging
from beetlesgallery.beetles_app.areas import SAMPLES_FOR
from beetlesgallery.beetles_app.models import AccessDefault, AccessRequest

SCRUBBED_DOMAIN = "staging.invalid"
ADDRESS = r"[[:alnum:]._%+-]+@(?!staging\.invalid)[[:alnum:]-]+(\.[[:alnum:]-]+)+"   # in the way of Postgres; not one of ours
LAB_PREFIX = "lab_"   # every table of the lab's sample database starts with this, and no other table does


def scrub_emails():
    """
    Replace every email address in the database: an email field as a whole, and the addresses inside any other text.
    Returns the number of rows changed. Not in the lab's tables: they are empty now, or stay as they are (and are locked).
    """
    changed = 0
    for model in apps.get_models(include_auto_created=True):
        if model._meta.proxy or not model._meta.managed or model._meta.db_table.startswith(LAB_PREFIX):
            continue
        made_up = Concat(models.Value("staging-"), Cast(model._meta.pk.attname, models.CharField()),
                         models.Value("@" + SCRUBBED_DOMAIN), output_field=models.CharField())
        for field in model._meta.concrete_fields:
            name = field.attname
            if isinstance(field, models.EmailField):
                rows = model._default_manager.exclude(**{f"{name}__isnull": True}).exclude(**{name: ""})
                changed += rows.exclude(**{f"{name}__endswith": "@" + SCRUBBED_DOMAIN}).update(**{name: made_up})
            elif isinstance(field, (models.CharField, models.TextField)) and not field.primary_key:
                rows = model._default_manager.filter(**{f"{name}__contains": "@", f"{name}__regex": ADDRESS})
                text = models.Func(models.F(name), models.Value(ADDRESS), made_up, models.Value("g"),
                                   function="REGEXP_REPLACE", output_field=models.TextField())
                changed += rows.update(**{name: Left(text, field.max_length) if field.max_length else text})
    return changed


def make_up_names():
    """
    Replace the names of people with "Person 12": the ones of accounts, and in requests for access also the free texts, where
    somebody can say who they are. What was empty stays empty. Returns the number of names and texts changed.
    """
    person = Concat(models.Value("Person "), Left(Cast("pk", models.CharField()), 8))
    made_up = {get_user_model(): {"first_name": person, "last_name": models.Value("Example")},
               AccessRequest: {"name": person, "reason": models.Value("A made-up reason"), "decision_note": models.Value("A made-up note")}}
    return sum(model._default_manager.exclude(**{field: ""}).exclude(**{field: instead}).update(**{field: instead})
               for model, fields in made_up.items() for field, instead in fields.items())


def empty_lab_tables():
    """
    Empty the lab's sample tables. Returns the number of rows removed: normally 0 after a refresh, because
    staging_refresh.sh already leaves them behind, and only the made-up ones after a deploy (made_up_samples). All in one
    statement, so it stops if a table outside the lab's points to a sample.
    The number is not for the log of a deploy, which everybody can read.
    """
    quote = connection.ops.quote_name
    with transaction.atomic(), connection.cursor() as cursor:
        tables = [quote(name) for name in connection.introspection.table_names(cursor) if name.startswith(LAB_PREFIX)]
        if not tables:
            return 0
        rows = 0
        for table in tables:
            cursor.execute(f"SELECT count(*) FROM {table}")
            rows += cursor.fetchone()[0]
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET LOCAL lab.unlocked = 'yes'")   # or the database keeps what was written down about samples (lab, migration 0006)
        cursor.execute(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY")
    return rows


def samples_may_stay():
    """May what is in the lab's tables stay? Made-up samples go in any case: they make room for a copy of the real ones."""
    there = apps.get_model("lab", "Load").objects.filter(file_name__startswith=staging.MADE_UP_SAMPLES)
    return not staging.is_public() and not there.exists()


class Command(BaseCommand):
    help = "Staging only: scrub the copied production data and set up the shared staging account."

    def handle(self, *args, **options):
        if not getattr(settings, "STAGING", False):
            raise CommandError("This is not the staging site (STAGING=1 is not set): nothing was changed.")

        stay = samples_may_stay()
        if not stay:
            empty_lab_tables()
        for only_for_one in AccessDefault.objects.filter(key=SAMPLES_FOR):   # one of the live site's superusers
            only_for_one.delete()
        emails, names = scrub_emails(), make_up_names()
        User = get_user_model()
        name = settings.STAGING_ACCOUNT
        others = User.objects.exclude(username=name).exclude(password__startswith="!")
        locked = others.count()
        for user in others.iterator():
            user.set_unusable_password()
            user.save(update_fields=["password"])
        Session.objects.all().delete()
        if apps.is_installed("rest_framework.authtoken"):
            from rest_framework.authtoken.models import Token
            Token.objects.all().delete()

        account, created = User.objects.get_or_create(username=name)
        account.is_active = account.is_staff = account.is_superuser = True
        account.email = f"{name}@{SCRUBBED_DOMAIN}"
        account.set_password(settings.STAGING_PASSWORD or None)   # None: nobody can sign in
        account.save()

        self.stdout.write(self.style.SUCCESS(
            f"Staging ready: the tables of the lab's samples {'kept' if stay else 'emptied'}, {emails} email addresses scrubbed, "
            f"{names} names and texts of people made up, {locked} accounts locked, "
            f"sign in as {name} ({'created' if created else 'updated'})."))
        if not settings.STAGING_PASSWORD:
            self.stdout.write(self.style.WARNING("There is no STAGING_PASSWORD, so nobody can sign in (docs/staging.md)."))
        elif staging.is_public():
            self.stdout.write(self.style.WARNING("The password is short or public: set your own (docs/staging.md)."))
