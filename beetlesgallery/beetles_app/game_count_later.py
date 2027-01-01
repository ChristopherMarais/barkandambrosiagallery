"""
For what the game counts over the whole collection and a player's request only reads (game_reference, game_ai_calls):
nobody who plays waits for the counting. The request goes on with the last result, and the worker counts again.
"""
import logging

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)


def count_later(task, asked, seconds):
    """
    Let the worker count again, at most once in ``seconds`` (``asked``: the cache key that remembers it).
    False where there is no worker (GAME_RECOMPUTE_IN_BACKGROUND off, as when developing) or it can't be reached: then
    the request counts, as somebody has to.
    """
    if not getattr(settings, "GAME_RECOMPUTE_IN_BACKGROUND", False):
        return False
    if not cache.add(asked, 1, seconds):
        return True
    try:
        task.apply_async(retry=False)
    except Exception:
        logger.warning("Could not queue %s", task.name, exc_info=True)
        cache.delete(asked)
        return False
    return True
