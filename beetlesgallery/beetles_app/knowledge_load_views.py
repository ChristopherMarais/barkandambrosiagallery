"""
Views for uploading bulk taxonomy facts (.csv, .csv.gz) or legacy knowledge-graph release ZIPs.

Guarded by the ``load_data`` Admin area (never requestable; granted only by a superuser).
All UI interactions live inside the ``Bulk upload facts`` modal on ``/taxonomy/data/``.
"""
import logging
import os

from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from . import chunked_upload, knowledge_edge_csv, knowledge_load_web as loader
from .areas import LOAD_DATA, area_required
from .knowledge_models import KnowledgeLoadJob, KnowledgeRelease

logger = logging.getLogger(__name__)


def _taxonomy_upload_url():
    return reverse("taxonomy_data") + "#upload-bulk-facts"


@area_required(LOAD_DATA)
def load_page(request):
    """
    GET redirects to Taxonomy -> Data with the Bulk upload facts modal open.
    POST validates the uploaded .csv / .csv.gz / .zip immediately and queues the Celery load job.
    """
    if request.method != "POST":
        return redirect(_taxonomy_upload_url())

    from .tasks import load_knowledge_release_task

    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    uploaded = request.FILES.get("data_file") or request.FILES.get("zip_file")
    chunked_id = (
        request.POST.get("data_file_upload_id")
        or request.POST.get("zip_file_upload_id")
        or request.POST.get("chunked_upload_id")
    )
    chunked_total = (
        request.POST.get("data_file_total")
        or request.POST.get("zip_file_total")
        or request.POST.get("chunked_upload_total")
    )
    chunked_name = os.path.basename(
        request.POST.get("data_file_name")
        or request.POST.get("zip_file_name")
        or request.POST.get("chunked_upload_name")
        or "facts.csv"
    )
    taken = None
    error = ""
    try:
        if not uploaded and chunked_id:
            taken = chunked_upload.take(request.user, chunked_id, chunked_total, name=chunked_name)
            if taken is None:
                raise loader.CheckError(
                    loader.PUBLIC_ERROR_MESSAGES["incomplete_upload"],
                    code="incomplete_upload",
                )
            uploaded = taken
        job = loader.stage_and_queue_upload(
            uploaded,
            request.POST.get("version", ""),
            request.user,
            mode=request.POST.get("mode", "merge"),
        )
    except loader.CheckError as exc:
        logger.warning("Bulk facts upload rejected (%s): %s", exc.code, exc)
        # Strictly static public message lookup (never expose raw exception text — CodeQL safe)
        error = loader.PUBLIC_ERROR_MESSAGES.get(exc.code, loader.DEFAULT_CHECK_ERROR)
        if is_ajax:
            return JsonResponse({"success": False, "error": error}, status=400)
    else:
        load_knowledge_release_task.delay(str(job.id))
        if is_ajax:
            return JsonResponse({
                "success": True,
                "job_id": str(job.id),
                "status_url": reverse("knowledge_load_status", args=[job.id]),
                "version": job.version,
                "stage": job.stage,
                "mode": (job.summary or {}).get("mode", "merge"),
            })
        messages.success(request, f"Uploading {job.version} in the background.")
        return redirect(_taxonomy_upload_url())
    finally:
        if taken is not None:
            try:
                taken.close()
            except Exception:
                pass
        if chunked_id:
            chunked_upload.discard(request.user, chunked_id)

    latest_release = KnowledgeRelease.objects.first()
    active_job = KnowledgeLoadJob.objects.filter(
        status__in=(KnowledgeLoadJob.Status.QUEUED, KnowledgeLoadJob.Status.LOADING)
    ).first()
    history = list(KnowledgeLoadJob.objects.select_related("uploaded_by").all()[:20])
    return render(
        request,
        "beetles/knowledge_load.html",
        {
            "latest_release": latest_release,
            "active_job": active_job,
            "history": history,
            "error": error,
            "busy": active_job is not None,
            "chunk_bytes": chunked_upload.CHUNK_BYTES,
        },
        status=400,
    )


@area_required(LOAD_DATA)
@require_POST
def load_start(request, job_id):
    """Backwards-compatible endpoint to queue an existing CHECKED job."""
    from .tasks import load_knowledge_release_task

    job = get_object_or_404(KnowledgeLoadJob, pk=job_id)
    try:
        loader.start_load_job(job.id)
    except loader.CheckError as exc:
        logger.warning("Knowledge release start failed (%s): %s", exc.code, exc)
        messages.error(request, loader.PUBLIC_ERROR_MESSAGES.get(exc.code, loader.DEFAULT_CHECK_ERROR))
    else:
        load_knowledge_release_task.delay(str(job.id))
        messages.success(request, f"Loading {job.version} in the background.")
    return redirect(_taxonomy_upload_url())


@area_required(LOAD_DATA)
@require_POST
def load_discard(request, job_id):
    """Backwards-compatible endpoint to discard a CHECKED job and remove its staged file."""
    job = get_object_or_404(KnowledgeLoadJob, pk=job_id)
    if loader.discard_job(job):
        messages.info(request, f"Discarded {job.version}.")
    return redirect(_taxonomy_upload_url())


@area_required(LOAD_DATA)
@require_GET
def load_status(request, job_id):
    """Poll status for a running or finished load job (never exposes server paths)."""
    job = get_object_or_404(KnowledgeLoadJob, pk=job_id)
    summary = job.summary or {}
    return JsonResponse({
        "id": str(job.id),
        "version": job.version,
        "status": job.status,
        "status_display": job.get_status_display(),
        "stage": loader.live_stage(job),
        "mode": summary.get("mode", "merge"),
        "facts_loaded": job.facts_loaded,
        "sources_loaded": job.sources_loaded,
        "facts_hidden": job.facts_hidden,
        "error": job.error,
        "finished": job.status in (
            KnowledgeLoadJob.Status.DONE, KnowledgeLoadJob.Status.FAILED, KnowledgeLoadJob.Status.DISCARDED,
        ),
    })


@area_required(LOAD_DATA)
@require_GET
def example_csv(request):
    """Serve a tiny 4-row synthetic edge-list CSV example template."""
    response = HttpResponse(knowledge_edge_csv.example_csv_bytes(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="bulk_facts_example.csv"'
    return response
