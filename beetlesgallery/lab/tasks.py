"""Work for the background workers (loading.py). They take a while, so they are in the heavy queue (settings.py)."""
from celery import shared_task


@shared_task(ignore_result=True)
def check_load_task(pk):
    from .loading import check
    check(pk)


@shared_task(ignore_result=True)
def bring_in_task(pk):
    from .loading import bring_in
    bring_in(pk)
