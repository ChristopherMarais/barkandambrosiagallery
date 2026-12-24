"""The pages to edit samples with (docs/samples.md, "Editing samples"). forms.py looks at what people type, and editing.py saves it."""
from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, area_required
from beetlesgallery.beetles_app.views import superuser_required

from . import editing, forms
from .locking import BUSY, Busy
from .views import found, page_of

CLOSED = "Samples are still entered at the lab's own site, so they cannot be edited here yet."


def edit(request, number, form_class, title, about):
    """The page with this form, for the sample with this record number."""
    sample = found(request, pk=number)[0]
    if not editing.is_open():
        messages.error(request, CLOSED)
        return redirect(page_of(sample))
    form = form_class(sample, request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            said = form.save(request.user)
        except editing.Clash:   # somebody saved in the moment since we looked: now the form sees it too
            form = form_class(found(request, pk=number)[0], request.POST)
            if form.is_valid():
                form.add_error(None, "Somebody else saved at the same moment. Please try again.")
        except Busy:
            form.add_error(None, BUSY)
        except editing.Closed:
            form.add_error(None, CLOSED)
        else:
            messages.success(request, said or "There was nothing to save.")
            return redirect(page_of(sample))
    its_name = f"vial {sample.vial.number}" if form_class is forms.VialForm and sample.vial.number else f"record {number}"
    return render(request, "lab/edit.html", {"form": form, "title": title.format(its_name), "about": about, "back": page_of(sample)})


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_vial(request, number):
    return edit(request, number, forms.VialForm, "Edit {}", "Where, when and by whom it was collected, and how it is kept.")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_beetle(request, number):
    return edit(request, number, forms.BeetleForm, "Edit {}", "To correct what is written here. When somebody looked at the beetle "
                                                              "again, use “Identify again” on the page of the sample.")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_identify(request, number):
    return edit(request, number, forms.IdentificationForm, "Identify {} again",
                "This counts from now on. What it was said to be before stays as an earlier identification.")


@never_cache
@area_required(SAMPLES_EDIT, on_denied="json")
@require_GET
def samples_written(request):
    """What people wrote in a field before, to choose from."""
    name = request.GET.get("field")
    if name not in forms.AGAIN:
        return HttpResponseBadRequest("There is nothing to choose from for this field.")
    return JsonResponse(forms.written_before(name), safe=False)


@superuser_required
@require_POST
def samples_switch_day(request):
    """From now on samples are entered here; or that is undone."""
    try:
        if "undo" not in request.POST:
            editing.start(request.user)
            messages.success(request, "Samples are entered here from now on.")
        elif editing.go_back():
            messages.success(request, "Samples are entered at the lab's own site again.")
        else:
            messages.error(request, "Somebody has saved something here, so this cannot be undone any more.")
    except Busy:
        messages.error(request, BUSY)
    return redirect("samples_data")
