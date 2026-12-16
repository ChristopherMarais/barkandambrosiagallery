"""
Views for loading a knowledge-graph release ZIP from the website (S5).

Guarded by the ``load_data`` Admin area (never requestable; granted only by a superuser).
"""
import os
import logging

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from . import chunked_upload, knowledge_load_web as loader
from .areas import LOAD_DATA, area_required
from .knowledge_models import KnowledgeLoadJob, KnowledgeRelease


logger = logging.getLogger(__name__)

@area_required(LOAD_DATA)
def load_page(request):
    """Upload a release ZIP to check it, view the checked summary, or watch an active load."""
    error = ""
    if request.method == "POST":
        is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
        uploaded = request.FILES.get("zip_file")
        chunked_id = request.POST.get("zip_file_upload_id") or request.POST.get("chunked_upload_id")
        chunked_total = request.POST.get("zip_file_total") or request.POST.get("chunked_upload_total")
        chunked_name = os.path.basename(
            request.POST.get("zip_file_name") or request.POST.get("chunked_upload_name") or "release.zip"
        )
        taken = None
        try:
            if not uploaded and chunked_id:
                taken = chunked_upload.take(request.user, chunked_id, chunked_total, name=chunked_name)
                if taken is None:
                    raise loader.CheckError(
                        loader.PUBLIC_ERROR_MESSAGES["incomplete_upload"],
                        code="incomplete_upload",
                    )
                uploaded = taken
            job = loader.stage_upload(uploaded, request.POST.get("version", ""), request.user)
        except loader.CheckError as exc:
            logger.warning("Knowledge release upload/check failed (%s): %s", exc.code, exc)
            error = loader.PUBLIC_ERROR_MESSAGES.get(exc.code, loader.DEFAULT_CHECK_ERROR)
            if is_ajax:
                return JsonResponse({"success": False, "error": error}, status=400)
        else:
            messages.success(request, f"Checked release {job.version}. Review the tables below before loading.")
            if is_ajax:
                return JsonResponse({"success": True, "redirect": reverse("knowledge_load")})
            return redirect("knowledge_load")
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
    checked_job = KnowledgeLoadJob.objects.filter(status=KnowledgeLoadJob.Status.CHECKED).first()
    history = list(KnowledgeLoadJob.objects.select_related("uploaded_by").all()[:20])
    return render(request, "beetles/knowledge_load.html", {
        "latest_release": latest_release,
        "active_job": active_job,
        "checked_job": checked_job,
        "history": history,
        "error": error,
        "busy": active_job is not None,
        "chunk_bytes": chunked_upload.CHUNK_BYTES,
    })


@area_required(LOAD_DATA)
@require_POST
def load_start(request, job_id):
    """Queue the checked release to load in the background."""
    from .tasks import load_knowledge_release_task

    job = get_object_or_404(KnowledgeLoadJob, pk=job_id)
    try:
        loader.start_load_job(job.id)
    except loader.CheckError as exc:
        logger.warning("Knowledge release start failed (%s): %s", exc.code, exc)
        messages.error(request, loader.PUBLIC_ERROR_MESSAGES.get(exc.code, loader.DEFAULT_CHECK_ERROR))
    else:
        load_knowledge_release_task.delay(str(job.id))
        messages.success(request, f"Loading release {job.version} in the background.")
    return redirect("knowledge_load")


@area_required(LOAD_DATA)
@require_POST
def load_discard(request, job_id):
    """Discard a checked release and remove its staged ZIP."""
    job = get_object_or_404(KnowledgeLoadJob, pk=job_id)
    if loader.discard_job(job):
        messages.info(request, f"Discarded release {job.version}.")
    return redirect("knowledge_load")


@area_required(LOAD_DATA)
@require_GET
def load_status(request, job_id):
    """Poll status for a running or finished load job (never exposes server paths)."""
    job = get_object_or_404(KnowledgeLoadJob, pk=job_id)
    return JsonResponse({
        "id": str(job.id),
        "version": job.version,
        "status": job.status,
        "status_display": job.get_status_display(),
        "stage": job.stage,
        "facts_loaded": job.facts_loaded,
        "sources_loaded": job.sources_loaded,
        "facts_hidden": job.facts_hidden,
        "error": job.error,
        "finished": job.status in (
            KnowledgeLoadJob.Status.DONE, KnowledgeLoadJob.Status.FAILED, KnowledgeLoadJob.Status.DISCARDED,
        ),
    })

