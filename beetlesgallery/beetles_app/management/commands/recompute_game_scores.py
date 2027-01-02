"""
Re-score every Beetle ID game answer and refresh every player's score (see game_scoring.py).

    manage.py recompute_game_scores               everyone
    manage.py recompute_game_scores --player ada  one player

This is how beetles validated (or corrected) since an answer was given change that answer's points, and how
consensus points follow other players' later answers. The server runs it every night from the
"Nightly game scores" workflow; a player's own answers are also re-scored whenever they leave the game.
It writes the game's own score tables, and the species name of beetles that experts agree on and nobody has named
yet (game_trust.auto_apply_expert_labels; those stay unvalidated for a curator to confirm). Last, it puts the images
that wait for review in order, most useful first (review_order.refresh), and counts how far we are
(review_coverage.count_again).
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from beetlesgallery.beetles_app import (
    fact_game_scores,
    game_board,
    game_label_check,
    game_reference,
    game_scoring,
    morph_game_scores,
    orient_game_scores,
    review_coverage,
    review_order,
)
from beetlesgallery.beetles_app.game_discoveries import find as find_discoveries
from beetlesgallery.beetles_app.game_trust import auto_apply_expert_labels, recompute_skills


class Command(BaseCommand):
    help = "Re-score every game answer and refresh players' scores."

    def add_arguments(self, parser):
        parser.add_argument("--player", help="Only this username")

    def handle(self, *args, **options):
        ids = None
        if options["player"]:
            user = get_user_model().objects.filter(username=options["player"]).first()
            if user is None:
                raise CommandError(f"No user called {options['player']}")
            ids = [user.id]
        players = get_user_model().objects.filter(game_answers__isnull=False).distinct()
        if ids:
            players = players.filter(id__in=ids)
        game_scoring.sync_late_truth(ids)   # beetles validated since they were answered count for accuracy too
        for player in players:   # expertise first: it decides which judges count as experts
            recompute_skills(player)
        game_reference.count_precision()   # IBBI-AI is judged by what it got right until today
        n = game_scoring.recompute(ids)
        applied = [] if ids else auto_apply_expert_labels()
        found = find_discoveries(ids or None)
        disputed = [] if ids else game_label_check.check()   # likely mislabelled validated beetles, for curators
        self.stdout.write(self.style.SUCCESS(
            f"Re-scored {n} player{'s' if n != 1 else ''}. Experts named {len(applied)} beetle{'s' if len(applied) != 1 else ''}. "
            f"New species found: {len(found)}. Disputed labels flagged: {len(disputed)}."))
        # The reading game, Fact Check: its answers against the facts as the pages show them now
        read = fact_game_scores.rescore(players=ids)
        self.stdout.write(f"Fact Check: {read} answer{'s' if read != 1 else ''} changed.")
        # The visual anatomy game, Morphology: consensus pins and scores
        morph = morph_game_scores.rescore(players=ids)
        self.stdout.write(f"Morphology: {morph} answer{'s' if morph != 1 else ''} changed.")
        # The beginner view-angle game, Aspect: consensus proposals, auto-apply, and scores
        orient = orient_game_scores.rescore(players=ids)
        self.stdout.write(f"Aspect: {orient} answer{'s' if orient != 1 else ''} changed.")
        game_board.forget_board_cache()
        if not ids:   # last: the names and aspects written above count too
            waiting = review_order.refresh()
            review_coverage.count_again()
            self.stdout.write(f"Most useful first: {waiting} image{'s' if waiting != 1 else ''} in order.")
