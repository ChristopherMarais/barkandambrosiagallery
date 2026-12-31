"""
Orientations the Orientation game wrote into the database, and how a curator takes one back.

Mirrors game_applied.py for species labels:
- An orientation reaches Beetles.aspect either when a curator accepts an orientation proposal
  on /tools/annotate/ or when enough proven Orientation experts unanimously agree and
  orient_game_scores.auto_apply_expert_orientations writes it (OrientReview with reviewed_by=None).
- Reverting restores the earlier Beetles.aspect from simple_history and records a "dismissed"
  OrientReview by the curator so the ROI drops out of the applied list and never auto-applies again.
"""
from django.db import transaction
from django.db.models import Case, OuterRef, Subquery, When

from . import orient_game_rules as rules
from .models import Beetles, OrientReview

AUTO_APPLY_REASON = "Aspect applied from Beetle Detective"
REVERT_REASON = "Reverted an aspect applied from the game"


def _latest_decision():
    return Subquery(
        OrientReview.objects.filter(roi=OuterRef("pk")).order_by("-reviewed_at").values("decision")[:1]
    )


def applied_rois():
    """Beetles whose newest OrientReview applied an orientation (by a curator or automatically)."""
    # the newest one is only looked up for beetles with such a review at all, not for every beetle in the database
    accepted = OrientReview.objects.filter(decision=OrientReview.Decision.ACCEPTED).values("roi_id")
    return Beetles.objects.annotate(orient_decision=Case(When(id__in=accepted, then=_latest_decision()))).filter(
        orient_decision=OrientReview.Decision.ACCEPTED,
        is_deleted=False,
    )


def applied_for(roi_ids):
    """{roi_id: the accepted OrientReview} for those beetles whose newest OrientReview is ACCEPTED."""
    if not roi_ids:
        return {}
    ids = [getattr(x, "pk", x) for x in roi_ids]
    if not ids:
        return {}
    out = {}
    for review in OrientReview.objects.filter(roi_id__in=ids).select_related("reviewed_by", "roi"):
        out.setdefault(review.roi_id, review)   # newest first (Meta.ordering)
    return {rid: r for rid, r in out.items() if r.decision == OrientReview.Decision.ACCEPTED}


def aspect_before(roi, when, applied_aspect):
    """
    The beetle's aspect value before the game set it: the newest history record at or before ``when``
    whose aspect does not match ``applied_aspect`` (returns "" when no earlier value exists).
    """
    applied_norm = rules.canonical_orientation(applied_aspect)
    for old in roi.history.filter(history_date__lte=when).order_by("-history_date", "-history_id"):
        old_val = old.aspect or ""
        old_norm = rules.canonical_orientation(old_val)
        if applied_norm:
            if old_norm != applied_norm:
                return old_val
        elif old_val.strip().lower() != (applied_aspect or "").strip().lower():
            return old_val
    return ""


class RevertError(Exception):
    """Why a game-applied orientation cannot be reverted. ``code`` maps to REVERT_MESSAGES."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


REVERT_MESSAGES = {
    "nothing": "No aspect from the game to revert on this beetle.",
    "changed": "Its aspect has been changed since the game set it; edit it directly instead.",
}


def revert(roi, user):
    """Restore the beetle's previous aspect and record a dismissed OrientReview preventing re-apply."""
    from . import orient_game, orient_game_scores

    roi_id = getattr(roi, "pk", roi)
    with transaction.atomic():
        locked = Beetles.objects.select_for_update().filter(pk=roi_id, is_deleted=False).first()
        if locked is None:
            raise RevertError("nothing")
        review = applied_for([locked.id]).get(locked.id)
        if review is None:
            raise RevertError("nothing")
        if rules.canonical_orientation(locked.aspect) != rules.canonical_orientation(review.aspect):
            raise RevertError("changed")
        before = aspect_before(locked, review.reviewed_at, review.aspect)
        locked.aspect = before
        locked.last_updated_by = user
        locked._change_reason = REVERT_REASON
        locked.save(update_fields=["aspect", "last_updated_by", "last_updated_at"])
        OrientReview.objects.create(
            roi=locked,
            decision=OrientReview.Decision.DISMISSED,
            aspect=review.aspect,
            answers=review.answers,
            support=review.support,
            reviewed_by=user,
        )
    if hasattr(roi, "aspect"):
        roi.aspect = before
    orient_game_scores.settle_roi(roi_id)
    orient_game.clear_cache()
    from . import bulk_validate
    bulk_validate.bump_bulk_validate_cache()
    return before
