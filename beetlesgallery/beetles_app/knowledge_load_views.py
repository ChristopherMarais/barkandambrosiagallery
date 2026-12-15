"""
Views for loading a knowledge-graph release ZIP from the website (S5).

Guarded by the ``load_data`` Admin area (never requestable; granted only by a superuser).
"""
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from . import knowledge_load_web as loader
from .areas import LOAD_DATA, area_required
from .knowledge_models import KnowledgeLoadJob, KnowledgeRelease


@area_required(LOAD_DATA)
def load_page(request):
    """Upload a release ZIP to check it, view the checked summary, or watch an active load."""
    error = ""
    if request.method == "POST":
        try:
            job = loader.stage_upload(request.FILES.get("zip_file"), request.POST.get("version", ""), request.user)
        except loader.CheckError as exc:
            error = str(exc)
        else:
            messages.success(request, f"Checked release {job.version}. Review the tables below before loading.")
            return redirect("knowledge_load")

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
        messages.error(request, str(exc))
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

