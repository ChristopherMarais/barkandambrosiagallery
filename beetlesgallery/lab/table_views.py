"""
Many samples at once (docs/samples.md): the page of a table that somebody uploaded on Samples, Data, and one new value for all samples that a
search finds. The work is done in tables.py.
"""
from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from beetlesgallery.beetles_app.areas import SAMPLES_BULK, area_required

from . import browse, loading, tables, undoing
from .forms import EXAMPLES, ONE_LINE, BeetleForm, VialForm
from .load_views import state_of
from .locking import BUSY, Busy
from .models import Load
from .views import asked_for
from .written import AGAIN

NOT_FOR_MANY = {"numbered", "number", "public_day"}   # each vial has its own number, and "public" says the day too
EXAMPLES_HERE = EXAMPLES | {"public": "yes, no, or from 14 Jun 2030"}
OF_THE_FORM = ("field", "value", "empty")   # in the address, when somebody comes back to write it again


@never_cache
@area_required(SAMPLES_BULK)
@require_http_methods(["GET", "POST"])
def samples_edits(request, pk):
    """One table: what it would update or did, and the buttons to save it, to discard it, or to undo it."""
    load = get_object_or_404(Load.objects.defer("content").filter(kind=Load.Kind.TABLE).select_related("by"), pk=pk)
    if request.method == "POST":
        what = request.POST.get("do")
        if what == "save" and loading.say_yes(pk, {"others": request.POST.get("others")}, request.user):
            messages.error(request, "Nothing is saved yet: say first which vials this is for.")
        elif what == "discard":
            Load.move(pk, Load.OPEN, Load.State.DISCARDED)
        elif what == "undo":
            try:
                undoing.undo(pk, request.user)
            except Busy:
                messages.error(request, BUSY)
        return redirect("samples_edits", pk)
    return render(request, "lab/edits.html", {"load": load, "again": _again(load.report.get("for_all"))})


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
    return state_of(Load.Kind.TABLE, pk)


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
