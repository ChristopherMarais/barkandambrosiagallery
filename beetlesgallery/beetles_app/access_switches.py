"""
Changing the access switches (areas.py), and reading who has what. Only superusers get here: the views that call
these check that (views.my_account, access.decide, access_tab_views). Every change is written to the log
(models.AccessChange); nothing else writes AreaGrant or AccessDefault.

    set_person(person, {key: state}, by, via)   give, take away or "as everyone", for one account
    set_default(key, level, by)                 the default of one switch for the whole site
    set_samples_for(who, by)                    the lab's samples: for the superuser who asks alone, or for all of them
    effect_of(key, level)                       how many accounts a new default would give it to or take it from
    who_has_what(person="", key="")             every account with what it has, and why
"""
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from . import areas
from .models import AccessChange, AccessDefault, AreaGrant

# What one account has for one switch
EVERYONE, GIVEN, TAKEN = "everyone", "given", "taken"
STATE_LABELS = {EVERYONE: "As everyone", GIVEN: "Given", TAKEN: "Taken away"}
# Where a change was made (AccessChange.via)
ACCOUNT, REQUEST, ACCESS, ADMIN = "account", "request", "access", "admin"
VIA_LABELS = {ACCOUNT: "Account page", REQUEST: "Access request", ACCESS: "Access tab", ADMIN: "Django admin"}


# Which superusers have the lab's samples (areas.SAMPLES_FOR): who can be chosen, and what the log says
ONLY_ME, ALL_SUPERUSERS = "me", "all"
SAMPLES_LABELS = {"nobody": "No superuser yet", ONLY_ME: "One superuser", ALL_SUPERUSERS: "All superusers"}

# Why an account has a switch, or not, when nothing was set for that person
BY_DEFAULT = {areas.VISITORS: "everybody has it", areas.ACCOUNTS: "every account has it", areas.TICKED: "not given"}


class Refused(Exception):
    """Not changed; the message says why."""


def log(by, key, before, after, via, person=None):
    """One line in the log: for one person, or for the whole site when there is none."""
    return AccessChange.objects.create(
        by=by if getattr(by, "pk", None) else None, by_name=getattr(by, "username", "") or "",
        person=person, person_name=getattr(person, "username", "") or "", whole_site=person is None,
        switch=key, before=before, after=after, via=via,
    )


def states_of(person):
    """{switch key: GIVEN or TAKEN} for one account; a switch that is not in it is "as everyone"."""
    return {area: GIVEN if allowed else TAKEN
            for area, allowed in AreaGrant.objects.filter(user=person).values_list("area", "allowed")}


def set_person(person, wanted, by, via):
    """
    Set switches for one account: ``wanted`` is {key: GIVEN, TAKEN or EVERYONE}. Only what differs is written, and
    each difference is logged. Keys that are not switches are left alone. A superuser has everything: nothing is
    changed for one. Returns the changes as [(key, before, after)].
    """
    if person.is_superuser:
        return []
    changes = []
    with transaction.atomic():
        have = states_of(person)
        for key, state in wanted.items():
            before = have.get(key, EVERYONE)
            if key not in areas.BY_KEY or state not in STATE_LABELS or state == before:
                continue
            if state == EVERYONE:
                AreaGrant.objects.filter(user=person, area=key).delete()
            else:
                AreaGrant.objects.update_or_create(user=person, area=key,
                                                   defaults={"allowed": state == GIVEN, "granted_by": by})
            log(by, key, before, state, via, person=person)
            changes.append((key, before, state))
    areas.clear_person_cache(person)
    return changes


def set_default(key, level, by, via=ACCESS):
    """
    Set the default of one switch for the whole site. Raises Refused for a key that is not a switch or a level the
    switch may not take. Returns (before, after); nothing is written or logged when they are the same.
    """
    switch = areas.BY_KEY.get(key)
    if switch is None:
        raise Refused("That is not a switch.")
    if level not in switch.levels:
        raise Refused(f"'{switch.label}' cannot be set to that.")
    with transaction.atomic():
        row = AccessDefault.objects.select_for_update().filter(key=key).first()
        before = row.level if row and row.level in switch.levels else switch.default
        if before != level or (row and row.level != level):
            AccessDefault.objects.update_or_create(key=key, defaults={"level": level, "changed_by": by})
        if before != level:
            log(by, key, before, level, via)
    areas.clear_defaults_cache()   # models.py clears it too, once the change is in the database
    return before, level


def samples_for():
    """Which superusers have the lab's samples: "all" or "nobody", or the account of the one who does."""
    only = areas.stored_defaults().get(areas.SAMPLES_FOR)
    if only is None:
        return ALL_SUPERUSERS
    return get_user_model().objects.filter(pk=only, is_active=True, is_superuser=True).first() or "nobody"


def set_samples_for(who, by):
    """The lab's samples for the superuser ``by`` alone ("me"), or for all superusers ("all"). Returns whether that is new."""
    if who not in (ONLY_ME, ALL_SUPERUSERS):
        raise Refused("Choose who sees Samples.")
    before = samples_for()
    if before == (by if who == ONLY_ME else ALL_SUPERUSERS):
        return False
    with transaction.atomic():
        if who == ONLY_ME:
            AccessDefault.objects.update_or_create(key=areas.SAMPLES_FOR, defaults={"level": str(by.pk), "changed_by": by})
        else:
            AccessDefault.objects.filter(key=areas.SAMPLES_FOR).delete()
        log(by, areas.SAMPLES_FOR, before if isinstance(before, str) else ONLY_ME, who, ACCESS)
    areas.clear_defaults_cache()   # models.py clears it too, once the change is in the database
    return True


def _accounts():
    """The accounts a default matters to: switched on, and not a superuser (they have everything)."""
    return get_user_model().objects.filter(is_active=True, is_superuser=False)


def _including(key):
    """The switches that give this one when a person was given them."""
    return areas.INCLUDED.get(key, set())


def effect_of(key, level):
    """
    What setting this switch's default to ``level`` would change, counted over the accounts that are switched on and
    not superusers: {"from", "to", "gain", "lose", "keep", "without", "visitors"}. "gain" and "lose": accounts that
    get it or lose it. "keep": accounts it does not touch because the switch (or one that includes it) was given to
    them. "without": accounts it was taken from, who stay without. "visitors": "gain", "lose" or "".
    """
    switch = areas.BY_KEY[key]
    before = areas.current_levels()[key]
    taken = set(AreaGrant.objects.filter(area=key, allowed=False, user__in=_accounts()).values_list("user_id", flat=True))
    given = set(AreaGrant.objects.filter(area__in={key, *_including(key)}, allowed=True, user__in=_accounts())
                .values_list("user_id", flat=True)) - taken
    others = _accounts().count() - len(given) - len(taken)   # the accounts that follow the default
    was_open, will_be_open = before != areas.TICKED, level != areas.TICKED
    return {
        "switch": switch, "from": before, "to": level,
        "from_label": areas.LEVEL_LABELS[before], "to_label": areas.LEVEL_LABELS[level],
        "gain": others if will_be_open and not was_open else 0,
        "lose": others if was_open and not will_be_open else 0,
        "keep": len(given), "without": len(taken),
        "visitors": "gain" if level == areas.VISITORS != before else "lose" if before == areas.VISITORS != level else "",
        # Opening a switch does not open the one it includes (the rule: only a switch given to a person does)
        "needs": [areas.BY_KEY[other].label for other, bigger in areas.INCLUDED.items()
                  if key in bigger and will_be_open and areas.current_levels()[other] == areas.TICKED],
    }


def switch_list():
    """
    The switches by section and tab (areas.page_groups), each with the people it was given to and taken from:
    "given" and "taken" are lists of accounts (id, username), by name. Superusers are left out: they have everything.
    """
    people = {GIVEN: {}, TAKEN: {}}
    rows = (AreaGrant.objects.filter(user__is_superuser=False).order_by("user__username")
            .values_list("area", "allowed", "user_id", "user__username"))
    for area, allowed, user_id, username in rows:
        people[GIVEN if allowed else TAKEN].setdefault(area, []).append({"id": user_id, "username": username})
    groups = areas.page_groups()
    for group in groups:
        for area in group["areas"]:
            area["given"] = people[GIVEN].get(area["key"], [])
            area["taken"] = people[TAKEN].get(area["key"], [])
    return groups


def why(user, key, given, taken, levels):
    """(has it, why) for one account and one switch, by the rule in areas.has_area."""
    if not user.is_active:   # counts as a visitor
        return levels[key] == areas.VISITORS, "account switched off"
    if user.is_superuser:
        return (True, "superuser") if areas.superuser_has(user, key) else (False, "not for this superuser yet")
    if key in given:
        return True, "given"
    if key in taken:
        return False, "taken away"
    through = sorted(_including(key) & given)
    if through:
        return True, f"comes with {areas.LABELS[through[0]]}"
    return levels[key] != areas.TICKED, BY_DEFAULT[levels[key]]


def who_has_what(person="", key=""):
    """
    Every account with every switch: [{"user", "role", "cells": [{"switch", "has", "why"}]}], by username.
    ``person`` keeps the accounts whose username or email contains it; ``key`` keeps that one switch.
    """
    users = get_user_model().objects.order_by("username")
    if person:
        users = users.filter(Q(username__icontains=person) | Q(email__icontains=person))
    switches = [areas.BY_KEY[key]] if key in areas.BY_KEY else list(areas.SWITCHES)
    by_user = {}
    for user_id, area, allowed in AreaGrant.objects.values_list("user_id", "area", "allowed"):
        by_user.setdefault(user_id, (set(), set()))[0 if allowed else 1].add(area)
    levels = areas.current_levels()
    rows = []
    for user in users:
        given, taken = by_user.get(user.id, (set(), set()))
        cells = []
        for switch in switches:
            has, reason = why(user, switch.key, given, taken, levels)
            cells.append({"switch": switch, "has": has, "why": reason})
        rows.append({"user": user, "role": "superuser" if user.is_superuser else "staff" if user.is_staff else "standard",
                     "cells": cells})
    return rows


def csv_cell(value):
    """A value for a CSV cell that a spreadsheet will not run as a formula."""
    text = str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def recent_changes(limit=50):
    """The newest lines of the log, each with readable words for the switch, the change and where it was made."""
    rows = list(AccessChange.objects.select_related("by", "person").order_by("-created_at", "-id")[:limit])
    words = {**STATE_LABELS, **areas.LEVEL_LABELS, **SAMPLES_LABELS}
    for row in rows:
        row.switch_label = "Samples, for superusers" if row.switch == areas.SAMPLES_FOR else areas.LABELS.get(row.switch, row.switch)
        row.before_label, row.after_label = words.get(row.before, row.before), words.get(row.after, row.after)
        row.via_label = VIA_LABELS.get(row.via, row.via)
    return rows
