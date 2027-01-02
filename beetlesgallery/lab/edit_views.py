"""
The pages to edit samples with, and to add them (docs/samples.md, "Editing samples"). forms.py looks at what people type, and
editing.py saves it.
"""
from django.contrib import messages
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, SAMPLES_LOAD, area_required
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text
from beetlesgallery.beetles_app.views import superuser_required

from . import browse, editing, elsewhere, forms, links, places, shown, storage, written
from .locking import BUSY, Busy
from .models import Vial
from .templatetags.lab_names import species
from .views import found

CLOSED = "Samples are still entered at the lab's own site, so they cannot be added or moved here yet. What is written about them can be corrected."


def edit(request, number, form_class, title, about):
    """
    The page with this form, for the sample with this record number. A new vial can do without one: None. `title` and `about` are
    texts, or what makes one of the form. When the sample is removed while somebody types, or moved while they type something about
    its vial, nothing is saved, but all that they typed is still there. Also when it is gone for good (gone).
    """
    def words(said, form, its):
        return said(form) if callable(said) else said.format(**its)

    def make_page(typed=None):
        sample = None if number is None else found(request, removed=True, pk=number)[0]
        form = form_class(sample, typed)
        form.user = request.user
        its = {"vial": sample and shown.called(sample)}
        vial = typed and typed.get("vial") or sample and str(sample.vial_id)   # the one that it was in when they opened the page
        if sample and sample.gone_since:
            form.stopped = f"Record {number} was removed. Put it back first."
        elif sample and form.is_about_the_vial and vial != str(sample.vial_id):
            was_in = Vial.objects.exclude(number=None).filter(pk=browse.a_number(vial)).first()
            its["vial"] = f"vial {was_in.number}" if was_in else f"record {number}"
            form.stopped = f"Record {number} was moved in the meantime. {forms.now_it_is_in(sample.vial)}{f' Open vial {was_in.number} again.' if was_in else ''}"
        this_beetle, is_new = None if form.is_about_the_vial else sample, isinstance(form, forms.NewVialForm)
        page = {"form": form, "title": words(title, form, its), "back": links.page_of(sample) if sample else reverse("samples"), "vial": vial,
                "this_beetle": this_beetle, "like": is_new and its["vial"], "not_public": sample and not is_new and shown.not_public(sample.vial),
                "about": "" if form.stopped else words(about, form, its)}
        return page

    def beside_the_species(form, this_beetle):
        """Only for a page that is shown: to count the images of a large group takes many times longer than to save something."""
        box, said = (form["scientificName"].value() or "").replace("\0", ""), form.said
        return {"tools": elsewhere.tools(request.user, this_beetle, form.vial),
                "about_species": elsewhere.of_a_name(box, request.user, said.taxon if box == said.scientificName else None)}

    def next_page(form):
        """What they want to do after this. A pin or a slide has no place for another beetle."""
        its = form.sample
        if form.then == "like":
            return f"{reverse('samples_add_vial')}?like={its.pk}"
        return reverse("samples_add_beetle", args=[its.pk]) if form.then == "beetle" and its.vial.number else links.page_of(its)

    try:
        if form_class.gives_a_number and not editing.entered_here():
            raise editing.Closed
        if request.method == "POST":
            with editing.saving():   # already while we look at what they typed, so that nobody else changes anything in between
                page = make_page(request.POST)
                form = page["form"]
                if form.is_valid():
                    said, to = form.save(request.user) or "There was nothing to save.", next_page(form)
                    if to == links.page_of(form.sample) and form_class is not forms.VialForm:
                        said = with_a_link(said, form.sample)
                    messages.success(request, said)
                    return redirect(to)
        else:
            page = make_page()
    except Http404:
        if request.method == "POST":
            return gone(request, number, form_class)
        raise
    except editing.Closed:
        messages.error(request, CLOSED)
        return redirect(make_page()["back"])
    except Busy:
        page = make_page(request.POST)
        page["form"].add_error(None, BUSY)
    if page["form"].stopped and not (request.method == "POST" and form_class.can_wait):
        messages.error(request, page["form"].stopped)
        return redirect(page["back"])
    if page["form"].help_after:
        page |= beside_the_species(page["form"], page["this_beetle"])
    return render(request, "lab/edit.html", page)


def gone(request, number, form_class):
    """
    The answer to a form about a sample that is not in the database any more: somebody undid the table that it came with (undoing.py). It is the
    same for one that was never there, or that this person may not see.
    """
    is_new = issubclass(form_class, forms.NewForm)
    form = forms.NewVialForm(None, request.POST) if is_new else form_class(editing.new_vial(), request.POST)
    typed = [(form[name].label, dict(getattr(form.fields[name], "choices", ())).get(text, text))
             for name in (form.fields if is_new else form.changed_data) if (text := form[name].value())]
    return render(request, "lab/gone.html", {"number": number, "typed": typed, "is_new": is_new}, status=410)


def with_a_link(said, sample):
    """What happened to this beetle, with a link to it when there are others in its vial: a message stands at the top of the page."""
    if sample.vial.samples.count() < 2:
        return said
    return format_html('{} <a href="#record-{}" class="underline hit-area">Show it</a>', said, sample.pk)


def these(form):
    """What a record has: "beetle", or "12 beetles"."""
    count = form.sample.individualCount or 0
    return f"{digit_groups_text(count)} beetles" if count > 1 else "beetle"


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_add_vial(request):
    """A new vial. With ?like=<record number> it starts as one like that."""
    like = request.GET.get("like")
    return edit(request, browse.a_number(like) if like else None, forms.NewVialForm, "Add a vial",
                "From the same collecting event as {vial}." if like else "")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_add_beetle(request, number):
    def about(form):
        return f"It will be {shown.how_public(form.vial)}, like all of {shown.called(form.of)}." if form.vial.public_from else ""
    return edit(request, number, forms.NewBeetleForm, "Add a beetle to {vial}", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_vial(request, number):
    def about(form):   # what is in it, because that is as public as the vial
        in_it = (form.vial.number or len(form.beetles) > 1) and forms.listed(form.beetles.values())
        return format_html("In it: {}", in_it) if in_it else ""
    return edit(request, number, forms.VialForm, "Edit {vial}", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_edit_beetle(request, number):
    def about(form):
        return format_html('Did somebody look at the beetle again? <a href="{}" class="underline hit-area">Identify it again</a>.',
                           reverse("samples_identify", args=[number])) if species(form.sample.current) else ""
    return edit(request, number, forms.BeetleForm, "Edit beetle", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_identify(request, number):
    return edit(request, number, forms.IdentificationForm, lambda form: "Identify again" if species(form.sample.current) else "Identify", "")


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_move(request, number):
    """To another vial, or out of it."""
    def about(form):
        images = links.images_of_vial(form.vial.number, request.user).values("image_asset").distinct().count()
        return (f"{digit_groups_text(images)} image{pluralize(images)} here {pluralize(images, 'has,have')} the number of this vial, and will not go along."
                if images else "")
    return edit(request, number, forms.MoveForm, lambda form: f"Move {these(form)}", about)


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_remove(request, number):
    return edit(request, number, forms.RemoveForm, lambda form: f"Remove {these(form)}",
                "It leaves all lists and counts. You can put it back.")


@area_required(SAMPLES_EDIT)
@require_POST
def samples_put_back(request, number):
    sample = found(request, removed=True, pk=number)[0]
    try:
        if editing.put_back(number, request.user):
            sample = found(request, removed=True, pk=number)[0]   # where it is now
            vial, about = sample.vial, ""
            if vial.public_from:
                about = f" It is {shown.how_public(vial)}{f', like all of vial {vial.number}' if vial.number else ''}."
            messages.success(request, f"Record {number} is back.{about}")
    except Busy:
        messages.error(request, BUSY)
    return redirect(links.page_of(sample))


@never_cache
@area_required(SAMPLES_EDIT, on_denied="json")
@require_GET
def samples_written(request):
    """What people wrote in a field before, to choose from."""
    name = request.GET.get("field")
    if name == "storageLocation":
        return JsonResponse(storage.to_choose_from(), safe=False)
    if name == "inside":   # of a place (storage_forms.py)
        return JsonResponse([place.way for place in storage.places().all.values()], safe=False)
    if name not in written.AGAIN:
        return HttpResponseBadRequest("There is nothing to choose from for this field.")
    return JsonResponse(written.to_choose_from(name), safe=False)


@never_cache
@area_required(SAMPLES_EDIT, on_denied="json")
@require_GET
def samples_places(request):
    """Where the places with this name are, for who has typed one: the rest of the form can say the same."""
    found = places.called(request.GET.get("called", "").replace("\0", ""))
    return JsonResponse([{"text": ", ".join(place[name] for name in ("county", "stateProvince", "country", "coordinates") if name in place),
                          "says": place} for place in found], safe=False)


@never_cache
@area_required(SAMPLES_EDIT, on_denied="json")
@require_GET
def samples_ready(request):
    """
    A form asks for this before it is sent: without a connection, or for who is not logged in any more, all that they typed would be
    lost. When somebody logs in again, the token of the form is another one.
    """
    return JsonResponse({"token": get_token(request)})


@superuser_required
@area_required(SAMPLES_LOAD)   # Samples can be for one superuser alone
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
            messages.error(request, "Somebody has added or moved a sample here, so this cannot be undone any more.")
    except Busy:
        messages.error(request, BUSY)
    return redirect("samples_data")
