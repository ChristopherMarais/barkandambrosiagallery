"""Work for the background workers (loading.py, making.py). They take a while, so they are in the heavy queue (settings.py)."""
import logging

from celery import shared_task
from django.apps import apps
from django.db import OperationalError, connection
from psycopg2.errors import LockNotAvailable

logger = logging.getLogger(__name__)

AT_MOST = "2s"   # tidy_up() waits so long for a table that somebody reads, and whoever opens a page in that time waits with it.
# It has to be more than a second: after that Postgres stops its own tidying up (autovacuum), when that is what is in the way.


@shared_task(ignore_result=True)
def check_load_task(pk):
    from .loading import check
    check(pk)
    if makes_everything_again(pk):
        tidy_up("VACUUM (ANALYZE)")   # the load can use the room again that the check took


@shared_task(ignore_result=True)
def bring_in_task(pk):
    from .loading import bring_in
    bring_in(pk)
    if makes_everything_again(pk):
        tidy_up("VACUUM (FULL, ANALYZE)")


@shared_task(ignore_result=True)
def make_table_task(whose, which):
    from .making import make
    make(whose, which)


def makes_everything_again(pk):
    """A table does not (tables.py)."""
    from .models import Load
    return Load.objects.filter(pk=pk, kind=Load.Kind.COPY).exists()


def tidy_up(how):
    """
    A load makes all samples again, and Postgres keeps the room that the old ones took: that is as much as the new ones take. After
    VACUUM it can be used again, and with FULL it is given back. For that it needs each table for itself for a moment. When
    somebody reads one for longer than AT_MOST, that one stays as it is until the next load.
    """
    if connection.in_atomic_block:   # in a test. VACUUM cannot be a part of something larger
        return
    with connection.cursor() as cursor:
        cursor.execute(f"SET lock_timeout = '{AT_MOST}'")
        try:
            for model in apps.get_app_config("lab").get_models():
                try:
                    cursor.execute(f"{how} {model._meta.db_table}")
                except OperationalError as error:
                    if not isinstance(error.__cause__, LockNotAvailable):
                        raise
                    logger.warning("%s was not tidied up after a load: somebody was reading it", model._meta.db_table)
        finally:
            cursor.execute("RESET lock_timeout")   # the worker goes on with this connection
