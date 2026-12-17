"""
Report a beetle (an ROI) from its details page, as players do in the game: the report goes to the curators on the
Image Annotation page (game_feedback.create_report) and the beetle stays out of the game until they deal with it.
"""
import json

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from .areas import FLAG_IMAGES, area_required
from .models import Beetles, GameReport

# Canonical ROI / image flag reasons: (key, label, hint).
# Single source of truth imported by classic game, Orientation, Morphology, Classifier, and specimen detail.
ROI_REPORT_REASON_WRONG_NAME = (
    "wrong_label",
    "Wrong name",
    "Species or taxon name looks incorrect",
)
ROI_REPORT_REASONS_PHOTO_ONLY = (
    ("bad_box", "Bad box", "Misses the beetle or frames only empty space"),
    ("bad_image", "Bad photo", "Too blurry, dark, or broken to inspect"),
    ("other", "Something else", "Any other issue with this photo"),
)
ROI_REPORT_REASONS_WITH_NAME = (
    ROI_REPORT_REASON_WRONG_NAME,
    *ROI_REPORT_REASONS_PHOTO_ONLY,
)
ROI_REPORT_REASONS_BY_KEY = {
    key: (label, hint) for key, label, hint in ROI_REPORT_REASONS_WITH_NAME
}
ROI_REPORT_HINTS = {
    key: hint for key, _label, hint in ROI_REPORT_REASONS_WITH_NAME
}
# Legacy 2-tuple alias kept for views/tests reading (key, label) pairs.
REASONS = [(key, label) for key, label, _hint in ROI_REPORT_REASONS_WITH_NAME]


@area_required(FLAG_IMAGES, on_denied="json")
@require_POST
def report_roi(request, beetle_id):
    from . import game_feedback
    roi = get_object_or_404(Beetles, pk=beetle_id, is_deleted=False)
    if request.content_type and "application/json" in request.content_type:
        try:
            body = json.loads(request.body or b"{}")
            if not isinstance(body, dict):
                body = {}
        except ValueError:
            body = {}
    else:
        body = request.POST
    reason = str(body.get("reason") or "").strip()
    if reason not in ROI_REPORT_REASONS_BY_KEY:
        return JsonResponse({"error": "Please choose a reason."}, status=400)
    raw_note = body.get("note")
    note = raw_note.replace("\x00", "").strip()[:1000] if isinstance(raw_note, str) else ""
    already = GameReport.objects.filter(roi=roi, reporter=request.user, status=GameReport.Status.OPEN).exists()
    report = game_feedback.create_report(request.user, roi, reason, note)
    return JsonResponse({"status": report.status, "already": already})
