"""
Many samples at once (docs/samples.md): the page of a table that somebody uploaded on Samples, Data, and one new value for all samples that a
search finds. The work is done in tables.py, and in adding.py for new samples.
"""
from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.text import get_text_list
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from beetlesgallery.beetles_app.areas import SAMPLES_BULK, area_required
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import browse, loading, shown, tables, undoing
from .forms import EXAMPLES, ONE_LINE, BeetleForm, VialForm
from .load_views import state_of
from .locking import BUSY, Busy
from .models import Load
from .views import asked_for
from .written import AGAIN

NOT_FOR_MANY = {"numbered", "number", "public_day"}   # each vial has its own number, and "public" says the day too
EXAMPLES_HERE = EXAMPLES | {"public": "yes, no, or from 14 Jun 2030"}
OF_THE_FORM = ("field", "value", "empty")   # in the address, when somebody comes back to write it again
STILL_OPEN = {"others": "Say first which vials this is for.", "new": "Say first that these are new samples.",
              "seen": "Something was updated since you looked at it."}   # {the key of a question: why it waits for the answer}


@never_cache
@area_required(SAMPLES_BULK)
@require_http_methods(["GET", "POST"])
def samples_edits(request, pk):
    """One table: what it would update or add, or did, and the buttons to save it, to discard it, or to undo it."""
    load = get_object_or_404(Load.objects.defer("content").filter(kind__in=Load.TABLES).select_related("by"), pk=pk)
    if request.method == "POST":
        what = request.POST.get("do")
        if what == "save" and loading.say_yes(pk, {key: request.POST.get(key) for key in STILL_OPEN}, request.user):
            load.refresh_from_db(fields=["report"])
            messages.error(request, " ".join(["Nothing is saved yet.", *(STILL_OPEN[one["key"]] for one in load.report["questions"] if one["answer"] is None)]))
        elif what == "discard":
            Load.move(pk, Load.OPEN, Load.State.DISCARDED)
        elif what in ("undo", "rest"):
            try:
                undoing.undo(pk, request.user, rest=what == "rest")
            except Busy:
                messages.error(request, BUSY)
        return redirect("samples_edits", pk)
    if load.kind == Load.Kind.NEW:
        goes, stays = undoing.what_can_go(load).count if load.state == Load.State.LOADED else (0, 0)
        numbers = load.report["undone"]["given"] if "undone" in load.report else load.report.get("numbers", [])
        return render(request, "lab/adds.html", {
            "load": load, "something": load.report.get("samples"), "where_to": _where_to(load.report), "goes": goes, "stays": stays,
            "numbers": shown.ranges_in_words(numbers), "numbers_count": len(shown.of_ranges(numbers))})
    return render(request, "lab/edits.html", {
        "load": load, "something": load.report.get("changes", {}).get("different"), "again": _again(load.report.get("for_all"))})


def _where_to(report):
    """Where new samples go: "in 9 new vials, on 1 pin or slide and in 2 vials that are here already, from 3 collecting events"."""
    def some(what, how, more):
        count = report.get(what, 0)
        return [f"{how.format(digit_groups_text(count))}{pluralize(count, more)}"] if count else []
    into = [*some("vials", "in {} new vial", "s"), *some("pins", "on {} pin", " or slide,s or slides"), *some("into", "in {} vial", " that is here already,s that are here already")]
    return ", ".join(filter(None, (get_text_list(into, "and"), *some("events", "from {} collecting event", "s"))))


def _again(for_all):
    """The address of the form that a new value for many samples came from, as it was. None when it was a table."""
    if not for_all:
        return None
    said = {"empty": "on"} if for_all["text"] == tables.CLEAR else {"value": for_all["text"]}
    return f"{reverse('samples_edit_all')}?{for_all['asked']}&{urlencode({'field': for_all['column'], **said})}"


@never_cache
@area_required(SAMPLES_BULK)
@require_GET
def samples_edits_state(request, pk):
    return state_of(Load.TABLES, pk)


class ForAllForm(forms.Form):
    """Which field of all these samples, and what it should say."""
    field = forms.ChoiceField(label="Field", widget=forms.Select({"class": f"select-chevron {ONE_LINE}"}), choices=[("", "Choose a field"), *(
        (title, [(name, tables.LABELS[name]) for name in " ".join(some).split() if name not in NOT_FOR_MANY])
        for title, *some in (*VialForm.sections, *BeetleForm.sections))])
    value = forms.CharField(label="New value", required=False, widget=forms.TextInput({"class": ONE_LINE, "autocomplete": "off", "list": "written"}))
    empty = forms.BooleanField(label="Empty it", required=False, widget=forms.CheckboxInput({"class": "h-4 w-4"}))

    def clean(self):
        said = super().clean()
        if not said.get("value") and not said.get("empty"):
            self.add_error("value", "Write the new value, or choose “Empty it”.")
        return said


@never_cache
@area_required(SAMPLES_BULK)
@require_http_methods(["GET", "POST"])
def samples_edit_all(request):
    """One new value for all samples that the list has for this address."""
    asked, _, rows, _, _ = asked_for(request)
    count = asked and not browse.unread_days(asked) and rows.count()   # nobody means all samples that there are
    if not count:   # the list says what is wrong
        return redirect(reverse("samples") + "?" + request.GET.urlencode())
    form = ForAllForm(request.POST or None, initial={name: request.GET.get(name) for name in OF_THE_FORM})
    if form.is_valid():
        said, here = form.cleaned_data, request.GET.copy()
        for name in ("page", *OF_THE_FORM):
            here.pop(name, None)
        load = tables.for_all(rows, said["field"], tables.CLEAR if said["empty"] else said["value"], request.user, asked=here.urlencode())
        return redirect(load.page)
    return render(request, "lab/edit_all.html", {
        "form": form, "count": count, "here": request.GET.urlencode(), "examples": EXAMPLES_HERE, "written": sorted(AGAIN)})
