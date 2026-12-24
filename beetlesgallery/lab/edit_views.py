"""
The pages to edit samples with, and to add them (docs/samples.md, "Editing samples"). forms.py looks at what people type, and
editing.py saves it.
"""
from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, area_required
from beetlesgallery.beetles_app.views import superuser_required

from . import browse, editing, forms, shown
from .locking import BUSY, Busy
from .views import found, page_of

CLOSED = "Samples are still entered at the lab's own site, so they cannot be edited here yet."


def edit(request, number, form_class, title, about):
    """
    The page with this form, for the sample with this record number. A new vial can do without one: None. `about` is a text, or what
    makes one of the sample.
    """
    def make_page(typed=None):
        sample = None if number is None else found(request, pk=number)[0]
        its = {"vial": sample and shown.called(sample), "record": f"record {number}"}
        return {"form": form_class(sample, typed), "title": title.format(**its), "back": page_of(sample) if sample else reverse("samples"),
                "about": about(sample) if callable(about) else about.format(**its)}

    try:
        if request.method == "POST":
            with editing.saving():   # already while we look at what they typed, so that nobody else changes anything in between
                page = make_page(request.POST)
                form = page["form"]
                if form.is_valid():
                    messages.success(request, form.save(request.user) or "There was nothing to save.")
                    return redirect(f"{reverse('samples_add_vial')}?like={form.sample.pk}" if form.then == "like" else page_of(form.sample))
        elif editing.is_open():
            page = make_page()
        else:
            raise editing.Closed
    except editing.Closed:
        messages.error(request, CLOSED)
        return redirect(make_page()["back"])
    except Busy:
        page = make_page(request.POST)
        page["form"].add_error(None, BUSY)
    return render(request, "lab/edit.html", page)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_add_vial(request):
    """A new vial. With ?like=<record number> it starts as one like that."""
    like = request.GET.get("like")
    return edit(request, browse.a_number(like) if like else None, forms.NewVialForm, "Add a vial",
                "From the same collecting event as {vial}, for as long as you change nothing about that." if like else
                "Where, when and by whom it was collected, how it is kept, and what is in it.")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_add_beetle(request, number):
    def about(sample):
        it_will_be = f" It will be {shown.how_public(sample.vial)}, like all of {shown.called(sample)}." if sample.vial.public_from else ""
        return f"Another kind of beetle in the same vial.{it_will_be}"
    return edit(request, number, forms.NewBeetleForm, "Add a beetle to {vial}", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_vial(request, number):
    return edit(request, number, forms.VialForm, "Edit {vial}", "Where, when and by whom it was collected, and how it is kept.")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_beetle(request, number):
    return edit(request, number, forms.BeetleForm, "Edit {record}", "To correct what is written here. When somebody looked at the "
                                                                    "beetle again, use “Identify again” on the page of the sample.")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_identify(request, number):
    return edit(request, number, forms.IdentificationForm, "Identify {record} again",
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
