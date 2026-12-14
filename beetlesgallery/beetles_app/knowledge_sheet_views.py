"""
Changing many facts at once with a spreadsheet (knowledge_sheet.py). Part of Data management, with its own permission
(areas.BULK_FACTS).

    /my-uploads/facts/                      download a sheet, upload it, and the earlier uploads
    /my-uploads/facts/sheet.csv?taxon=Ips   the facts of a species or group, ready to edit; without a taxon only the header
    /my-uploads/facts/12/                   what one upload changes: look, then apply or cancel; later, undo it
"""
import csv

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.text import slugify
from django.views.decorators.http import require_GET

from . import knowledge_edits as edits, knowledge_sheet as sheet
from .areas import BULK_FACTS, area_required
from .knowledge_models import KnowledgeEdit, KnowledgeUpload
from .knowledge_people import Refused, is_editor, shown_name
from .knowledge_views import Echo
from .knowledge_words import ADDABLE
from .models import Taxon

Kind, Status = KnowledgeEdit.Kind, KnowledgeEdit.Status
PER_PAGE = 50
TYPED = ("note", "source", "citation", "where")


@area_required(BULK_FACTS)
def bulk(request):
    context = {"max_mb": sheet.MAX_BYTES // 1024 // 1024, "max_changes": sheet.MAX_CHANGES,
               "kinds": [one.title for one in ADDABLE], "draft": {}}
    if request.method == "POST":
        context["draft"] = {one: request.POST.get(one, "").replace("\x00", "") for one in TYPED}
        file = request.FILES.get("file")
        try:
            if file is None:
                raise Refused("Please choose a file.")
            if file.size > sheet.MAX_BYTES:
                raise Refused(f"The file is too large; the limit is {context['max_mb']} MB.")
            result = sheet.read(file.read(), **context["draft"])
            if not result.problems and not result.edits:
                raise Refused("Nothing was changed in this file." + (f" Row {result.warnings[0][0]}: {result.warnings[0][1]}" if result.warnings else ""))
            if not result.problems:
                return redirect("facts_upload", sheet.keep_draft(result, request.user, file.name).pk)
            context.update(result=result, filename=file.name)
        except Refused as e:
            context["error"] = str(e)
    uploads = list(KnowledgeUpload.objects.select_related("user").order_by("-pk")[:20])
    for upload in uploads:
        upload.by = shown_name(upload.user.username) if upload.user else "a former member"
    return render(request, "beetles/fact_bulk.html", {**context, "uploads": uploads},
                  status=400 if "error" in context or "result" in context else 200)


@area_required(BULK_FACTS)
@require_GET
def sheet_csv(request):
    """The facts as they read now. A subfamily is nearly the whole release, so only what is below it."""
    asked, subjects, name = request.GET.get("taxon", "").replace("\x00", "").strip(), [], "blank"
    if asked:
        try:
            subject = sheet.Taxa().find(asked, "") if ":" in asked else sheet.Taxa().named(" ".join(asked.split()))
            rank, _, name = subject.partition(":")
            if rank == "subfamily":
                raise Refused("A whole subfamily is too much for one sheet. Please pick a tribe, genus or species.")
        except Refused as e:
            messages.error(request, str(e))
            return redirect("facts_bulk")
        subjects = [subject]
        if rank != "species":
            subjects += [f"species:{one}" for one in
                         Taxon.objects.filter(**{rank: name}).order_by("scientific_name").values_list("valid_species_id", flat=True)]
        else:
            name = edits.taxon_name(subject)
    writer = csv.writer(Echo(), lineterminator="\r\n")

    def lines():
        yield "﻿" + writer.writerow(sheet.COLUMNS)   # the mark lets Excel read the accents
        for row in sheet.sheet_rows(subjects):
            yield writer.writerow(row)
    response = StreamingHttpResponse(lines(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="edit_{slugify(name)}_{timezone.localtime():%Y%m%d}.csv"'
    return response


@area_required(BULK_FACTS)
def upload_page(request, upload_id):
    upload = get_object_or_404(KnowledgeUpload.objects.select_related("user", "applied_by"), pk=upload_id)
    if request.method == "POST":
        what, done, not_done = request.POST.get("do", ""), 0, 0
        try:
            if what == "cancel":
                sheet.cancel(upload)
                messages.success(request, "Cancelled. Nothing was changed.")
                return redirect("facts_bulk")
            if what in ("apply", "undo"):
                done, not_done = (sheet.apply if what == "apply" else sheet.undo)(upload, request.user)
        except Refused as e:
            messages.error(request, str(e))
        if done or not_done:   # neither: the second of two clicks
            said = f"{done:,} update{'' if done == 1 else 's'} " + ("applied." if what == "apply" else "undone.")
            if not_done:
                said += f" {not_done:,} could not be {'applied' if what == 'apply' else 'undone'}, because the fact was changed since."
            messages.success(request, said)
        there = KnowledgeUpload.objects.filter(pk=upload_id).exists()   # not when it was cancelled in another tab
        return redirect("facts_upload", upload_id) if there else redirect("facts_bulk")

    kinds, statuses, n_again = sheet.counts(upload)
    rows, show = upload.edits.all(), request.GET.get("show", "")
    tabs = [("", "All", sum(kinds.values()))] + [(kind.value, title, kinds[kind]) for kind, title in (
        (Kind.CORRECT, "Corrections"), (Kind.ADD, "New facts"), (Kind.REMOVE, "Removals"), (Kind.SOURCE, "Sources"))]
    if statuses[Status.DECLINED]:
        tabs.append((Status.DECLINED.value, "Not applied", statuses[Status.DECLINED]))
    if show in Kind.values:
        rows = rows.filter(kind=show)
    elif show == Status.DECLINED:
        rows = rows.filter(status=show)
    else:
        show = ""
    page = Paginator(rows.select_related("fact", "user", "decided_by").order_by("name", "pk"), PER_PAGE).get_page(request.GET.get("page"))
    edits.described(page.object_list, request.user, is_editor(request.user))   # only editors undo one by itself
    notes = list(upload.edits.order_by("note").values_list("note", flat=True).distinct()[:2])
    return render(request, "beetles/fact_upload.html", {
        "upload": upload, "by": shown_name(upload.user.username) if upload.user else "a former member",
        "applier": shown_name(upload.applied_by.username) if upload.applied_by else "", "page_obj": page, "edits": page.object_list,
        "tabs": [(label, n, show == key, reverse("facts_upload", args=[upload.pk]) + (f"?{urlencode({'show': key})}" if key else ""))
                 for key, label, n in tabs if n],
        "same_note": notes[0] if len(notes) == 1 else "", "viewer": shown_name(request.user.username), "n": sum(kinds.values()), "n_species": upload.edits.values("subject").distinct().count(),
        "n_on": statuses[Status.ACCEPTED], "n_again": n_again, "here": request.get_full_path()})
