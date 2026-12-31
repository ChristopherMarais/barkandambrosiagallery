"""
Numbers that are counted over the whole database: on the home page (home_numbers.py) and on Images -> Coverage
(review_coverage.py).

Counting takes a second, and far longer when the server is busy. Only the very first visitor waits for it. Everybody
after that gets the last numbers at once, and the background worker counts again.
"""
import logging

from django.core.cache import cache

from . import taxonomy_cache

logger = logging.getLogger(__name__)

LAST_SECONDS = 7 * 24 * 60 * 60   # how long the last numbers stay, to be shown while a worker counts again
ASKED_SECONDS = 60                # the worker counts once a minute at most


def count_later(task, asked):
    """
    Let the worker count again. asked: the key that remembers that it was asked to.
    False where there is no worker, as when developing, or it can't be reached.
    """
    if not taxonomy_cache._warm_enabled():
        return False
    if not cache.add(asked, 1, ASKED_SECONDS):
        return True
    try:
        task.apply_async(retry=False)
    except Exception:
        logger.warning("Could not queue %s", task.name, exc_info=True)
        cache.delete(asked)
        return False
    return True
