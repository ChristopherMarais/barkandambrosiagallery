"""
The pages to edit samples with, and to add them (docs/samples.md, "Editing samples"). forms.py looks at what people type, and
editing.py saves it.
"""
from uuid import uuid4

from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, area_required
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text
from beetlesgallery.beetles_app.views import superuser_required

from . import browse, editing, forms
from .links import images_of_vial
from .locking import BUSY, Busy
from .models import Vial
from .views import found, page_of

CLOSED = "Samples are still entered at the lab's own site, so they cannot be edited here yet."


def edit(request, number, form_class, title, about, again=False):
    """
    The page with this form, for the sample with this record number. A new vial can do without one: None. When that sample is moved
    or removed while somebody types, nothing is saved, but all that they typed is still there.
    """
    sample = None if number is None else found(request, removed=True, pk=number)[0]
    back = page_of(sample) if sample else reverse("samples")
    is_gone = f"Record {number} was removed. Put it back first." if sample and sample.gone_since else ""
    is_sent = request.method == "POST"
    if not editing.is_open() or is_gone and not (is_sent and form_class.can_wait):
        messages.error(request, is_gone if editing.is_open() else CLOSED)
        return redirect(back)
    form = form_class(sample, request.POST if is_sent else None)
    its = {"vial": sample and name_of(sample), "record": f"record {number}"}
    vial = request.POST.get("vial") or sample and str(sample.vial_id)   # the one that it was in when they opened the page
    if is_gone:
        form.stopped = is_gone
    elif sample and form_class.is_about_the_vial and vial != str(sample.vial_id):
        was_in = Vial.objects.exclude(number=None).filter(pk=browse.a_number(vial)).first()
        its["vial"] = f"vial {was_in.number}" if was_in else its["record"]
        form.stopped = f"Record {number} was moved in the meantime. {forms.now_it_is_in(sample.vial)}{f' Open vial {was_in.number} again.' if was_in else ''}"
    if form.is_valid():
        try:
            said = form.save(request.user)
        except editing.Clash:   # somebody saved in the moment since we looked
            if not again:
                return edit(request, number, form_class, title, about, again=True)   # now we see that too
            form.add_error(None, "Somebody else saved at the same moment. Please try again.")
        except editing.Again as before:
            form.once = uuid4()
            form.add_error(None, f"You have saved this already, as {name_of(before.sample)}. Save again to add one more.")
        except Busy:
            form.add_error(None, BUSY)
        except editing.Closed:
            form.add_error(None, CLOSED)
        else:
            messages.success(request, said or "There was nothing to save.")
            return redirect(f"{reverse('samples_add_vial')}?like={form.sample.pk}" if form.then == "like" else page_of(form.sample))
    return render(request, "lab/edit.html", {"form": form, "title": title.format(**its), "about": about.format(**its), "back": back, "vial": vial})


def name_of(sample):
    """The vial that it is in, or else the sample itself."""
    return f"vial {sample.vial.number}" if sample.vial.number else f"record {sample.pk}"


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
    return edit(request, number, forms.NewBeetleForm, "Add a beetle to {vial}", "Another kind of beetle in the same vial.")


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
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_move(request, number):
    """To another vial, or out of it."""
    vial = found(request, removed=True, pk=number)[0].vial
    about = "It is in {vial} now." if vial.number else "It is not in a vial now."
    if images := images_of_vial(vial.number, request.user).values("image_asset").distinct().count():
        about += f" {digit_groups_text(images)} image{pluralize(images)} here {pluralize(images, 'has,have')} the number of this vial, and will not go along."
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
    about = f" It is public{f', like all of vial {sample.vial.number}' if sample.vial.number else ''}." if sample.vial.is_public else ""
    try:
        if editing.put_back(sample.pk, request.user):
            messages.success(request, f"Record {sample.pk} is back.{about}")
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
