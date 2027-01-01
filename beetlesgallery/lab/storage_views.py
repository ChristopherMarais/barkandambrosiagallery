"""
The pages for the places where samples are kept (docs/samples.md, "Storage"): what there is, and what is in it. Who sees private samples sees them, and who
edits samples can update the list (storage_forms.py).
"""
from itertools import groupby
from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, SAMPLES_PRIVATE, area_required, has_area
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import browse, editing, shown, storage, storage_forms
from .at_the_lab import one_line
from .locking import BUSY, Busy
from .models import Update, Vial
from .remembering import remembering
from .visible import read, visible_samples, with_everything

LATEST = 50    # updates, on a page
VIALS = 100    # on the page of a place. A box has some 100
WRITTEN = 100  # places that are not on the list yet
GONE = "That place is not on the list any more."


def to_browse(text):
    """All samples at a place, or with something that is not on the list."""
    return f"{reverse('samples')}?{urlencode({'storage': text})}"


def in_rows(there, some, counts, whole_way=False):
    """Places for a list: what each is called, its page, what there is to say about it, and how many samples are in it."""
    for place in some:
        inside = len(there.inside(place)) - 1
        yield {"name": place.way if whole_way else place.name, "page": storage.page_of(place), "samples": counts[place.pk], "about": ", ".join(filter(None, (
            place.ranges and f"{'Vials' if storage.how_many(place.ranges) > 1 else 'Vial'} {shown.ranges_in_words(place.ranges, most=5)}",
            inside and f"{digit_groups_text(inside)} place{'s' if inside > 1 else ''} in it")))}


def latest(there, **which):
    """What was updated on the list, or about one place. An update that does not say about which one it is gets its name."""
    storages = Update.objects.filter(table=Update.STORAGE)
    found = list(storages.filter(**which).order_by("-made_at", "-id")[:LATEST])
    nameless = {update.number for update in found if storage.WAY not in update.values and not which}
    names = dict(storages.filter(number__in=nameless - there.all.keys(), kind=Update.Kind.GONE).values_list("number", f"values__{storage.WAY}__0"))
    return [said | ({"place": there.all.get(update.number), "was": names.get(update.number)} if update.number in nameless and storage.WAY not in update.values else {})
            for update, said in zip(found, shown.updates(found))]


@never_cache
@area_required(SAMPLES_PRIVATE)
@require_GET
@remembering()
def samples_storage(request):
    """The list of places, and a search in it: also for the number of a vial, to find out where that belongs."""
    there, samples, asked = storage.places(), visible_samples(request.user), one_line(request.GET.get("q", "").replace("\0", ""))
    counts, others, nowhere = storage.count(samples)
    some, vial = there.find(asked) if asked else [place for place in there.all.values() if not place.inside_id], None
    if found := storage.A_VIAL.fullmatch(asked.casefold()):
        number, its = int(found[1]), Vial.objects.filter(number=found[1]).first()
        gone = list(its.samples.values_list("gone_since", flat=True)) if its else []
        removed = bool(gone) and None not in gone
        at, by_number = there.where(number, its.storageLocation) if its and not removed else None, there.with_number(number)
        vial = {"number": number, "there": its, "removed": removed, "at": at, "by_number": None if at == by_number else by_number}
        some = [place for place in some if place != by_number]   # the page says that one in words
    return render(request, "lab/storage.html", {
        "asked": asked, "vial": vial, "places": list(in_rows(there, some, counts, whole_way=bool(asked))), "count": len(there.all),
        "nowhere": nowhere, "to_nowhere": to_browse(storage.NOT_YET), "can_edit": has_area(request.user, SAMPLES_EDIT),
        "written": [(text, times, to_browse(text)) for text, times in [*others.items()][:WRITTEN]], "more_written": len(others) - WRITTEN,
        "updates": [] if asked else latest(there)})


@never_cache
@area_required(SAMPLES_PRIVATE)
@require_GET
@remembering()
def samples_storage_place(request, pk):
    """One place, with what is in it."""
    there, samples = storage.places(), visible_samples(request.user)
    try:
        place = there.one(pk)
    except storage.Gone:
        return not_there(request)
    counts, _, _ = storage.count(samples.filter(storage.samples_in(there, place)))
    here = storage.samples_right_at(there, place)
    vials = in_vials(samples.filter(here))
    away = samples.filter(storage.by_number(place.ranges) & ~storage.samples_in(there, place))
    missing = ""
    if place.ranges and vials:   # a box that is not in use yet has none of them
        known = [number for first, last in place.ranges for number in Vial.objects.filter(number__range=(first, last)).values_list("number", flat=True)]
        missing = shown.ranges_in_words(storage.without(place.ranges, shown.in_ranges(known)))
    return render(request, "lab/storage_place.html", {
        "place": place, "steps": there.steps_to(place)[:-1], "numbers": shown.ranges_in_words(place.ranges), "samples": counts[pk], "to_samples": to_browse(place.way),
        "places": list(in_rows(there, [one for one in there.all.values() if one.inside_id == pk], counts)),
        "vials": vials[:VIALS], "more_vials": len(vials) > VIALS, "missing": missing,
        "away": [(some, there.called(some[0].vial.storageLocation) or some[0].vial.storageLocation) for some in in_vials(away)[:VIALS]],
        "can_edit": has_area(request.user, SAMPLES_EDIT), "next": there.next_after(place)["name"], "updates": latest(there, number=pk)})


def in_vials(samples):
    """These samples by their vials, in the order of their numbers, and then the ones that are not in a vial. One more than fits on a page is enough."""
    first = dict.fromkeys(samples.order_by("vial__number", "vial_id", "id").values_list("vial_id", flat=True)[:VIALS * 20])
    rows = read(with_everything(samples.filter(vial__in=[*first][:VIALS + 1])).order_by("vial__number", "vial_id", "id"))
    return [list(some) for _, some in groupby(rows, key=lambda sample: sample.vial_id)]


def not_there(request):
    messages.error(request, GONE)
    return redirect("samples_storage")


def form_page(request, make):
    """The page with one of the forms, and what comes after it. `make` makes the form, of what somebody typed or of None."""
    try:
        if request.method == "POST":
            with editing.saving():   # already while we look at what they typed, so that nobody else updates anything in between
                form = make(request.POST)
                if form.is_valid():
                    messages.success(request, form.save(request.user) or "There was nothing to save.")
                    return redirect(form.next_page())
        else:
            form = make(None)
    except storage.Gone:
        return not_there(request)
    except Busy:
        form = make(request.POST)
        form.add_error(None, BUSY)
    return render(request, "lab/edit.html", {"form": form, "title": form.title, "about": getattr(form, "about", ""), "back": storage.page_of(form.place)})


def asked_place(request, name):
    """The id of a place in the address, or None."""
    return browse.a_number(request.GET.get(name, ""))


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_storage_add(request):
    """A new place: with ?in=<id> in another one, and with ?after=<id> as the next one after that."""
    inside, after = asked_place(request, "in"), asked_place(request, "after")
    return form_page(request, lambda typed: storage_forms.NewPlaceForm(inside, after, typed))


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_storage_add_many(request):
    return form_page(request, lambda typed: storage_forms.ManyPlacesForm(asked_place(request, "in"), typed))


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_storage_edit(request, pk):
    return form_page(request, lambda typed: storage_forms.PlaceForm(pk, typed))


@never_cache
@area_required(SAMPLES_EDIT)
@require_http_methods(["GET", "POST"])
def samples_storage_remove(request, pk):
    return form_page(request, lambda typed: storage_forms.RemovePlaceForm(pk, typed))


@area_required(SAMPLES_EDIT)
@require_POST
def samples_storage_written(request):
    """What people wrote comes on the list: one `text`, or all of them."""
    try:
        with editing.saving():
            _, others, _ = storage.count(visible_samples(request.user))
            wanted = [text for text in others if "all" in request.POST or text == request.POST.get("text")]
            fine = [text for text in wanted if (steps := storage.steps_in(text)) and all(len(name) <= storage.LONGEST for name in steps)]
            new = len(storage.keep(fine, request.user))
    except Busy:
        messages.error(request, BUSY)
        return redirect("samples_storage")
    if new:
        messages.success(request, f"{fine[0] if len(fine) == 1 else f'{digit_groups_text(new)} places'} {'is' if len(fine) == 1 else 'are'} on the list now.")
    if left := len(wanted) - len(fine):
        messages.error(request, f"{digit_groups_text(left)} of these {'is' if left == 1 else 'are'} too long for a name.")
    return redirect("samples_storage")
