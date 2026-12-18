"""
Account -> Access (superusers only): the whole list of access switches (areas.py), the default of each for the whole
site, who was given or lost what, who has what, and the log of changes.

    /tools/access/                         the page; ?switch=<key>&level=<level> asks "are you sure?" first
    POST /tools/access/                    set one default (only with confirmed=yes, from that question)
    /tools/access/who-has-what.csv         every account with every switch (?person=, ?only=<key> as on the page)

Nothing here changes one person's switches: that is the person's window on the Account page (views.my_account).
"""
import csv

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import access_switches, areas, scoped_access_views
from .views import superuser_required

CSV_COLUMNS = ["username", "role", "active", "switch", "label", "section", "has_it", "why"]


def _filters(request):
    """(person, switch key) asked for in the "who has what" list; an unknown switch is no filter."""
    only = request.GET.get("only", "")
    return request.GET.get("person", "").strip()[:150], only if only in areas.BY_KEY else ""


def _question(request):
    """The change of default that is being asked about (?switch=&level=), with what it would do; None when there is
    none, or when it would change nothing."""
    switch, level = areas.BY_KEY.get(request.GET.get("switch", "")), request.GET.get("level", "")
    if switch is None or level not in switch.levels or level == areas.current_levels()[switch.key]:
        return None
    return access_switches.effect_of(switch.key, level)


@superuser_required
@never_cache
def access_tab(request):
    if request.method == "POST":
        key, level = request.POST.get("switch", ""), request.POST.get("level", "")
        if request.POST.get("confirmed") != "yes":
            messages.error(request, "Nothing was changed: the change was not confirmed.")
        else:
            try:
                before, after = access_switches.set_default(key, level, request.user)
            except access_switches.Refused as exc:
                messages.error(request, f"Nothing was changed. {exc}")
            else:
                label = areas.LABELS[key]
                if before == after:
                    messages.info(request, f"'{label}' was already at '{areas.LEVEL_LABELS[after]}'.")
                else:
                    messages.success(request, f"'{label}' is now at '{areas.LEVEL_LABELS[after]}' "
                                              f"(it was '{areas.LEVEL_LABELS[before]}').")
        return redirect("access_switches")

    person, only = _filters(request)
    rows = access_switches.who_has_what(person, only)
    for row in rows:
        row["has"] = [cell for cell in row["cells"] if cell["has"]]
        row["taken"] = [cell for cell in row["cells"] if cell["why"] == "taken away"]
    return render(request, "accounts/access.html", {
        "groups": access_switches.switch_list(),
        "question": _question(request),
        "rows": rows, "person": person, "only": only, "only_switch": areas.BY_KEY.get(only),
        "switches": areas.SWITCHES,
        "csv_url": f"{reverse('access_csv')}?{request.GET.urlencode()}" if request.GET else reverse("access_csv"),
        "changes": access_switches.recent_changes(),
        **scoped_access_views.build_access_assignments_context(),
    })


@superuser_required
@require_GET
def access_csv(request):
    """Who has what, one line per account and switch, with the same filters as the page."""
    person, only = _filters(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="who-has-what.csv"'
    writer = csv.writer(response)
    writer.writerow(CSV_COLUMNS)
    for row in access_switches.who_has_what(person, only):
        user = row["user"]
        for cell in row["cells"]:
            switch = cell["switch"]
            writer.writerow([access_switches.csv_cell(user.username), row["role"], "yes" if user.is_active else "no",
                             switch.key, switch.label, switch.page, "yes" if cell["has"] else "no", cell["why"]])
    return response
