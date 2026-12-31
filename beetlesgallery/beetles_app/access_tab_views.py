"""
Account -> Access (superusers only): the whole list of access switches (areas.py), the default of each for the whole
site, who was given or lost what, who has what, and the log of changes.

    /tools/access/                         the page; ?switch=<key>&level=<level> asks "are you sure?" first
    POST /tools/access/                    set one default (only with confirmed=yes, from that question), or which superusers
                                           have the lab's samples (samples_for=me or all)
    /tools/access/who-has-what.csv         every account with every switch (?person=, ?only=<key> as on the page)

Nothing here changes one person's switches: that is the person's window on the Account page (views.my_account).
"""
import csv

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import access_switches, areas, scoped_access_views
from .models import AreaGrant
from .views import superuser_required

CSV_COLUMNS = ["username", "role", "active", "switch", "label", "section", "has_it", "why"]

_SECTION_ICONS = {
    "images": "fi-rr-images",
    "taxonomy": "fi-rr-sitemap",
    "samples": "fi-rr-test-tube",
    "ai": "fi-rr-sparkles",
    "game": "fi-rr-gamepad",
    "account": "fi-rr-user",
    "pathogens": "fi-rr-shield-check",
    "site": "fi-rr-settings",
}


def _build_switch_sections(groups):
    """Group page-level switch lists under their top-level site sections with counts and parent-switch hints."""
    sections = []
    by_key = {}
    for group in groups:
        sec_key = group.get("section") or "site"
        section = by_key.get(sec_key)
        if section is None:
            section = {
                "key": sec_key,
                "label": areas.SECTION_LABELS.get(sec_key, sec_key.title()),
                "icon": _SECTION_ICONS.get(sec_key, "fi-rr-settings"),
                "groups": [],
                "total_count": 0,
                "visitors_count": 0,
                "accounts_count": 0,
                "ticked_count": 0,
                "override_count": 0,
            }
            by_key[sec_key] = section
            sections.append(section)

        for area in group["areas"]:
            parents = sorted(areas.INCLUDED.get(area["key"], ()))
            area["included_by_labels"] = [areas.LABELS[p] for p in parents if p in areas.LABELS]
            area["has_overrides"] = bool(area.get("given") or area.get("taken"))
            section["total_count"] += 1
            if area["level"] == areas.VISITORS:
                section["visitors_count"] += 1
            elif area["level"] == areas.ACCOUNTS:
                section["accounts_count"] += 1
            else:
                section["ticked_count"] += 1
            if area["has_overrides"]:
                section["override_count"] += 1

        section["groups"].append(group)
    return sections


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
    if request.method == "POST" and "samples_for" in request.POST:
        who = request.POST["samples_for"]
        try:
            access_switches.set_samples_for(who, request.user)
        except access_switches.Refused as exc:
            messages.error(request, f"Nothing was changed. {exc}")
        else:
            messages.success(request, "All superusers see Samples now." if who == access_switches.ALL_SUPERUSERS else "Of the superusers, only you see Samples now.")
        return redirect("access_switches")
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
    groups = access_switches.switch_list()
    switch_sections = _build_switch_sections(groups)
    question = _question(request)
    rows = access_switches.who_has_what(person, only)
    for row in rows:
        row["has"] = [cell for cell in row["cells"] if cell["has"]]
        row["taken"] = [cell for cell in row["cells"] if cell["why"] == "taken away"]
        row["without_samples"] = row["user"].is_superuser and not areas.superuser_has(row["user"], areas.SAMPLES_BROWSE)

    accounts_total = get_user_model().objects.count()
    accounts_with_overrides = (
        AreaGrant.objects.filter(
            user__is_active=True,
            user__is_superuser=False,
            area__in=areas.ALL_KEYS,
        )
        .values("user_id")
        .distinct()
        .count()
    )

    changes = access_switches.recent_changes()
    scoped_ctx = scoped_access_views.build_access_assignments_context()
    image_summaries = scoped_ctx.get("image_assignment_summaries") or []
    taxon_assignments = scoped_ctx.get("taxon_assignments") or []
    assignment_logs = scoped_ctx.get("assignment_audit_logs") or []

    image_assigned_users = sum(1 for r in image_summaries if r.get("assigned_total"))
    stats = {
        "switches_total": sum(s["total_count"] for s in switch_sections),
        "switches_visitors": sum(s["visitors_count"] for s in switch_sections),
        "switches_accounts": sum(s["accounts_count"] for s in switch_sections),
        "switches_ticked": sum(s["ticked_count"] for s in switch_sections),
        "accounts_total": accounts_total,
        "accounts_with_overrides": accounts_with_overrides,
        "image_assigned_users": image_assigned_users,
        "taxon_assignments_count": len(taxon_assignments),
        "scoped_total": image_assigned_users + len(taxon_assignments),
        "switch_changes_count": len(changes),
        "assignment_changes_count": len(assignment_logs),
        "changes_total": len(changes) + len(assignment_logs),
    }

    initial_tab = "who" if (person or only) and not question else "switches"
    question_section = question["switch"].section if question else ""

    return render(request, "accounts/access.html", {
        "groups": groups,
        "switch_sections": switch_sections,
        "question": question,
        "question_section": question_section,
        "initial_tab": initial_tab,
        "stats": stats,
        "rows": rows, "person": person, "only": only, "only_switch": areas.BY_KEY.get(only),
        "switches": areas.SWITCHES,
        "samples_for": access_switches.samples_for(),
        "csv_url": f"{reverse('access_csv')}?{request.GET.urlencode()}" if request.GET else reverse("access_csv"),
        "changes": changes,
        **scoped_ctx,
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
