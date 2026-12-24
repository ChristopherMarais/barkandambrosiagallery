"""
The pages to edit samples with, and to add them (docs/samples.md, "Editing samples"). forms.py looks at what people type, and
editing.py saves it.
"""
from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, area_required
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text
from beetlesgallery.beetles_app.views import superuser_required

from . import browse, editing, elsewhere, forms, shown
from .links import images_of_vial, page_of
from .locking import BUSY, Busy
from .models import Vial
from .views import found

CLOSED = "Samples are still entered at the lab's own site, so they cannot be edited here yet."


def edit(request, number, form_class, title, about):
    """
    The page with this form, for the sample with this record number. A new vial can do without one: None. `about` is a text, or what
    makes one of the form. When the sample is removed while somebody types, or moved while they type something about its vial,
    nothing is saved, but all that they typed is still there.
    """
    def make_page(typed=None):
        sample = None if number is None else found(request, removed=True, pk=number)[0]
        form = form_class(sample, typed)
        its = {"vial": sample and shown.called(sample), "record": f"record {number}"}
        vial = typed and typed.get("vial") or sample and str(sample.vial_id)   # the one that it was in when they opened the page
        if sample and sample.gone_since:
            form.stopped = f"Record {number} was removed. Put it back first."
        elif sample and form.is_about_the_vial and vial != str(sample.vial_id):
            was_in = Vial.objects.exclude(number=None).filter(pk=browse.a_number(vial)).first()
            its["vial"] = f"vial {was_in.number}" if was_in else its["record"]
            form.stopped = f"Record {number} was moved in the meantime. {forms.now_it_is_in(sample.vial)}{f' Open vial {was_in.number} again.' if was_in else ''}"
        this_beetle = sample if form_class in (forms.BeetleForm, forms.IdentificationForm) else None
        return {"form": form, "title": title.format(**its), "back": page_of(sample) if sample else reverse("samples"), "vial": vial,
                "tools": elsewhere.tools(request.user, this_beetle),   # beside the species, if the form asks for that
                "about": "" if form.stopped else about(form) if callable(about) else about.format(**its)}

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
    if page["form"].stopped and not (request.method == "POST" and form_class.can_wait):
        messages.error(request, page["form"].stopped)
        return redirect(page["back"])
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
    def about(form):
        it_will_be = f" It will be {shown.how_public(form.vial)}, like all of {shown.called(form.of)}." if form.vial.public_from else ""
        return f"Another kind of beetle in the same vial.{it_will_be}"
    return edit(request, number, forms.NewBeetleForm, "Add a beetle to {vial}", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_vial(request, number):
    def about(form):   # what is in it, because that is as public as the vial
        in_it = form.vial.number and forms.listed(form.beetles.values())
        return format_html("Where, when and by whom it was collected, and how it is kept.{}", format_html(" In it: {}", in_it) if in_it else "")
    return edit(request, number, forms.VialForm, "Edit {vial}", about)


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
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_move(request, number):
    """To another vial, or out of it."""
    def about(form):
        number = form.vial.number
        images = images_of_vial(number, request.user).values("image_asset").distinct().count()
        return (f"It is in vial {number} now." if number else "It is not in a vial now.") + (
            f" {digit_groups_text(images)} image{pluralize(images)} here {pluralize(images, 'has,have')} the number of this vial, and will not go along."
            if images else "")
    return edit(request, number, forms.MoveForm, "Move {record}", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_remove(request, number):
    return edit(request, number, forms.RemoveForm, "Remove {record}",
                "It will not be in any list or count. It keeps its numbers, and you can put it back.")


@area_required(SAMPLES_EDIT)
@require_POST
def samples_put_back(request, number):
    sample = found(request, removed=True, pk=number)[0]
    try:
        with editing.saving():   # what we say about it is still true when it is back
            if editing.put_back(number, request.user):
                sample = found(request, pk=number)[0]
                vial, about = sample.vial, ""
                if vial.public_from:
                    about = f" It is {shown.how_public(vial)}{f', like all of vial {vial.number}' if vial.number else ''}."
                messages.success(request, f"Record {number} is back.{about}")
    except (Busy, editing.Closed) as problem:
        messages.error(request, BUSY if isinstance(problem, Busy) else CLOSED)
    return redirect(page_of(sample))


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
