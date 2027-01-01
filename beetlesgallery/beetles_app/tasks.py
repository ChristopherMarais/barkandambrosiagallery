from celery import shared_task
from django.core.management import call_command

@shared_task
def process_upload_task(batch_id):
    call_command('process_single_upload', id=batch_id)

@shared_task
def process_update_task(batch_id):
    call_command('process_single_update', id=batch_id)

@shared_task
def build_downloads_task(job_id):
    call_command('build_downloads', job=job_id, limit=1)

@shared_task
def recompute_game_players_task(player_ids):
    """Re-score these players in the background (see game.finish_round)."""
    from beetlesgallery.beetles_app.game_scoring import recompute
    recompute(player_ids)

@shared_task
def import_predictions_task(job_id):
    """Check and save a model predictions CSV uploaded on Data Management (predictions.run_upload)."""
    from beetlesgallery.beetles_app.predictions import run_upload
    run_upload(job_id)

@shared_task
def recompute_all_scores_task():
    """Everyone's scores with the current scoring settings (the Scoring page's "Re-score everyone")."""
    call_command("recompute_game_scores")

@shared_task
def finish_game_round_task(round_id):
    """Refresh what derives from a closed batch's answers in the background (see game.finish_round_later)."""
    from beetlesgallery.beetles_app import game
    from beetlesgallery.beetles_app.models import GameRound
    rnd = GameRound.objects.filter(id=round_id).first()
    if rnd is not None:
        game.refresh_round(rnd)

@shared_task(ignore_result=True)
def prepare_game_crops_task(round_id):
    """Cut a new batch's crops (or a list of ROI UUID strings for Morphology) before the feed asks for them."""
    from beetlesgallery.beetles_app.game_crops import cut_ahead, prepare
    if isinstance(round_id, (list, tuple)):
        cut_ahead([{"tiles": [str(bid) for bid in round_id if bid]}])
        return
    prepare(round_id)


@shared_task(ignore_result=True)
def follow_morph_proven_task(player_ids):
    """Recompute consensus for landmarks annotated by players whose Morphology proven flag flipped."""
    from beetlesgallery.beetles_app.morph_game_scores import follow
    follow(player_ids)

@shared_task(ignore_result=True)
def precut_game_crops_task(after=None):
    """Cut every playable beetle's small crop that isn't cut yet, a part at a time (game_crops.precut; heavy queue)."""
    from beetlesgallery.beetles_app.game_crops import precut
    precut(after)

@shared_task(ignore_result=True)
def build_game_batch_ahead_task(round_id):
    """Build the batch that follows one in play, from its middle on (game_views.build_ahead_later)."""
    from beetlesgallery.beetles_app.game_views import build_ahead_now
    build_ahead_now(round_id)

@shared_task(ignore_result=True)
def warm_game_batches_task(player_id):
    """Build a batch for each game the player might switch to (game_warm.warm_later)."""
    from django.contrib.auth import get_user_model
    from beetlesgallery.beetles_app.game_warm import build
    player = get_user_model().objects.filter(pk=player_id).first()
    if player is not None:
        build(player)

@shared_task(ignore_result=True)
def grow_game_round_task(round_id):
    """Grow a batch that was started small to its full size (game_grow.start_round)."""
    from beetlesgallery.beetles_app.game_grow import grow_now
    grow_now(round_id)


@shared_task(ignore_result=True)
def refresh_game_ratings_task():
    """The game's ratings table, worked out over all answers and stored (game_scoring.refresh_ratings), off the web path."""
    from beetlesgallery.beetles_app.game_scoring import refresh_ratings
    refresh_ratings()


@shared_task(ignore_result=True)
def count_model_precision_task():
    """How often IBBI-AI was right on validated beetles, for the points of answers (game_reference; heavy queue)."""
    from beetlesgallery.beetles_app.game_reference import count_precision_if_old
    count_precision_if_old()


@shared_task(ignore_result=True)
def read_game_ai_calls_task():
    """IBBI-AI's calls for the grid games, after new predictions (game_ai_calls.refresh; heavy queue)."""
    from beetlesgallery.beetles_app.game_ai_calls import read_again
    read_again()


@shared_task(ignore_result=True)
def refresh_review_order_task():
    """Work out again which images are most useful to review (review_order.refresh; every night, and after a new pest)."""
    from beetlesgallery.beetles_app import review_coverage, review_order
    review_order.refresh()
    review_coverage.count_again()


@shared_task(ignore_result=True)
def refresh_fact_groups_task(subjects, looks):
    """After facts of a species changed: the boxes on the pages of its genus, tribe and subfamily (knowledge_edits.refresh)."""
    from beetlesgallery.beetles_app.knowledge_edits import refresh_groups
    refresh_groups(subjects, looks)


@shared_task(ignore_result=True)
def load_knowledge_release_task(job_id):
    """Load an uploaded bulk-facts CSV/CSV.GZ or knowledge-graph release ZIP in the background (heavy queue)."""
    from beetlesgallery.beetles_app.knowledge_load_web import run_load_job
    run_load_job(job_id)


@shared_task(ignore_result=True)
def warm_taxonomy_browser_cache_task(include_previews=True):
    """Precompute and cache finite Taxonomy Browser payloads in Redis, a part at a time (heavy queue)."""
    from beetlesgallery.beetles_app import taxonomy_cache
    return taxonomy_cache.warm_in_background(include_previews=include_previews)


@shared_task(ignore_result=True)
def count_home_numbers_task():
    """Count the numbers on the home page again (home_numbers.numbers; heavy queue)."""
    from beetlesgallery.beetles_app import home_numbers
    home_numbers.count_again()


@shared_task(ignore_result=True)
def count_coverage_task():
    """Count the numbers on Images -> Coverage again (review_coverage.counted; heavy queue)."""
    from beetlesgallery.beetles_app import review_coverage
    review_coverage.count_again()


@shared_task(ignore_result=True)
def warm_taxonomy_previews_task(max_species_thumbs=12, limit=0):
    """Pre-build missing Taxonomy Browser 320px card and 720px lead previews on disk (heavy queue)."""
    from beetlesgallery.beetles_app import taxonomy_cache
    return taxonomy_cache.warm_taxonomy_previews(max_species_thumbs=max_species_thumbs, limit=limit)


@shared_task(ignore_result=True)
def warm_taxonomy_key_cache_task(include_keys_only=False):
    """Precompute and cache Identification Key matrices and initial couplets in Redis (heavy queue)."""
    from beetlesgallery.beetles_app import knowledge_key_builder
    return knowledge_key_builder.warm_key_cache(include_keys_only=include_keys_only)
