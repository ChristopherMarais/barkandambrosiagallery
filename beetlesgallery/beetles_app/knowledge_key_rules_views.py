"""
Superuser-only views for managing Identification Key logic rules under AI identification -> Data.

Routes (all under /tools/predictions/key-rules/ so the AI identification -> Data tab stays active):
  GET  /tools/predictions/key-rules/                    List, filter, manage rules + collapsed audit panel
  POST /tools/predictions/key-rules/save/               Create or update a KeyLogicRule
  POST /tools/predictions/key-rules/<int:rule_id>/toggle/  Toggle active status
  POST /tools/predictions/key-rules/<int:rule_id>/delete/  Delete a rule
  POST /tools/predictions/key-rules/restore-defaults/   Restore built-in default rules without touching custom rules
  POST /tools/predictions/key-rules/audit/              Run live Key logic audit (JSON)
"""
import json
import re

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import knowledge_key_builder as builder
from . import knowledge_key_rules as rules_engine
from .knowledge_models import KeyLogicRule
from .views import superuser_required

RULE_TYPE_META = (
    (KeyLogicRule.RuleType.INCOMPATIBLE_PAIR, "Cannot share a lead"),
    (KeyLogicRule.RuleType.ORDINAL_SCALE, "Ordered scale"),
    (KeyLogicRule.RuleType.SYNONYM_GROUP, "Synonyms"),
    (KeyLogicRule.RuleType.BLOCKED_TERM, "Blocked"),
)


def _wants_json(request):
    accept = request.headers.get("Accept", "")
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in accept
        or (request.content_type or "").startswith("application/json")
    )


def _split_csv_or_lines(raw):
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw]
    text = str(raw or "")
    return [part.strip() for part in re.split(r"[\n,;]+", text) if part.strip()]


def _parse_scale_tiers(raw):
    if isinstance(raw, list):
        return raw
    tiers = []
    for line in str(raw or "").splitlines():
        parts = [p.strip() for p in re.split(r"[,;]+", line) if p.strip()]
        if parts:
            tiers.append(parts)
    return tiers


def _summarize_rule(rule):
    """Build display-ready strings and edit-modal fields for a KeyLogicRule."""
    rtype = rule.rule_type
    terms = rule.terms
    side_a_csv = ""
    side_b_csv = ""
    tiers_text = ""
    terms_csv = ""
    summary = ""

    if rtype == KeyLogicRule.RuleType.INCOMPATIBLE_PAIR and isinstance(terms, dict):
        sa = terms.get("side_a") or []
        sb = terms.get("side_b") or []
        side_a_csv = ", ".join(sa)
        side_b_csv = ", ".join(sb)
        summary = f"({side_a_csv}) vs ({side_b_csv})"
    elif rtype == KeyLogicRule.RuleType.ORDINAL_SCALE and isinstance(terms, list):
        tier_strs = [", ".join(t) if isinstance(t, list) else str(t) for t in terms]
        tiers_text = "\n".join(tier_strs)
        summary = " < ".join(tier_strs)
    elif rtype == KeyLogicRule.RuleType.SYNONYM_GROUP and isinstance(terms, list):
        terms_csv = ", ".join(str(t) for t in terms)
        summary = terms_csv
    elif rtype == KeyLogicRule.RuleType.BLOCKED_TERM:
        if isinstance(terms, list) and terms:
            terms_csv = ", ".join(str(t) for t in terms)
            summary = f"Blocked states: {terms_csv}"
        else:
            summary = f"Blocks entire character matching {rule.character_pattern or '*'}"

    return {
        "id": rule.id,
        "slug": rule.slug or "",
        "rule_type": rtype,
        "rule_type_label": rule.get_rule_type_display(),
        "title": rule.title,
        "character_pattern": rule.character_pattern or "*",
        "note": rule.note or "",
        "active": rule.active,
        "is_default": rule.is_default,
        "summary": summary,
        "side_a_csv": side_a_csv,
        "side_b_csv": side_b_csv,
        "tiers_text": tiers_text,
        "terms_csv": terms_csv,
        "terms_json": json.dumps(terms),
        "updated_at": rule.updated_at,
        "updated_by": rule.updated_by.username if rule.updated_by else "",
    }


def _extract_payload(request):
    if (request.content_type or "").startswith("application/json"):
        raw = request.body
        if not raw or not raw.strip():
            return {}, None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "Invalid JSON request body."
        if not isinstance(parsed, dict):
            return None, "Request body must be a JSON object."
        return parsed, None
    return request.POST, None


@superuser_required
@require_GET
@never_cache
def key_logic_rules_page(request):
    """Superuser workspace listing and editing Identification Key logic rules."""
    selected_type = (request.GET.get("type") or "").strip()
    valid_types = set(KeyLogicRule.RuleType.values)
    if selected_type not in valid_types:
        selected_type = ""

    selected_status = (request.GET.get("status") or "").strip().lower()
    if selected_status not in ("active", "inactive"):
        selected_status = ""

    query = (request.GET.get("q") or "").strip()

    all_rules = list(KeyLogicRule.objects.select_related("updated_by").order_by("rule_type", "title", "id"))
    total_count = len(all_rules)
    active_count = sum(1 for r in all_rules if r.active)

    type_counts = {key: 0 for key, _ in RULE_TYPE_META}
    for r in all_rules:
        if r.rule_type in type_counts:
            type_counts[r.rule_type] += 1

    filtered = []
    q_low = query.lower()
    for r in all_rules:
        if selected_type and r.rule_type != selected_type:
            continue
        if selected_status == "active" and not r.active:
            continue
        if selected_status == "inactive" and r.active:
            continue
        row = _summarize_rule(r)
        if q_low:
            haystack = " ".join(
                (row["title"], row["character_pattern"], row["summary"], row["note"], row["slug"])
            ).lower()
            if q_low not in haystack:
                continue
        filtered.append(row)

    type_tabs = [
        {
            "value": key,
            "label": label,
            "count": type_counts.get(key, 0),
        }
        for key, label in RULE_TYPE_META
    ]

    scopes = builder.available_scopes()
    return render(
        request,
        "beetles/key_logic_rules.html",
        {
            "rules": filtered,
            "filtered_count": len(filtered),
            "total_count": total_count,
            "active_count": active_count,
            "selected_type": selected_type,
            "selected_status": selected_status,
            "query": query,
            "type_tabs": type_tabs,
            "rule_type_choices": KeyLogicRule.RuleType.choices,
            "scopes": scopes,
        },
    )


@superuser_required
@require_POST
@never_cache
def key_logic_rule_save(request):
    """Create or update a KeyLogicRule with server-side validation and automatic cache refresh."""
    data, parse_err = _extract_payload(request)
    if parse_err is not None:
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": parse_err}, status=400)
        messages.error(request, parse_err)
        return redirect("ai_key_rules")

    raw_id = str(data.get("rule_id") or "").strip()
    rule = None
    if raw_id:
        try:
            rule = get_object_or_404(KeyLogicRule, pk=int(raw_id))
        except ValueError:
            err = "Invalid rule identifier."
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": err}, status=400)
            messages.error(request, err)
            return redirect("ai_key_rules")

    rule_type = str(data.get("rule_type") or "").strip()
    if rule_type not in KeyLogicRule.RuleType.values:
        err = "Choose a valid rule type."
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": err}, status=400)
        messages.error(request, err)
        return redirect("ai_key_rules")

    title = " ".join(str(data.get("title") or "").split()).strip()[:160]
    if not title:
        err = "Provide a short title for the rule."
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": err}, status=400)
        messages.error(request, err)
        return redirect("ai_key_rules")

    character_pattern = " ".join(str(data.get("character_pattern") or "").split()).strip()[:160] or "*"
    note = str(data.get("note") or "").strip()[:1000]

    raw_active = data.get("active")
    if isinstance(raw_active, bool):
        active = raw_active
    elif raw_active is None:
        active = True if rule is None else False
    else:
        active = str(raw_active).strip().lower() in ("1", "true", "yes", "on")

    if "terms" in data and isinstance(data.get("terms"), (list, dict)):
        raw_terms = data.get("terms")
    elif rule_type == KeyLogicRule.RuleType.INCOMPATIBLE_PAIR:
        raw_terms = {
            "side_a": _split_csv_or_lines(data.get("side_a")),
            "side_b": _split_csv_or_lines(data.get("side_b")),
        }
    elif rule_type == KeyLogicRule.RuleType.ORDINAL_SCALE:
        raw_terms = _parse_scale_tiers(data.get("scale_tiers"))
    elif rule_type == KeyLogicRule.RuleType.SYNONYM_GROUP:
        raw_terms = _split_csv_or_lines(data.get("synonym_terms"))
    else:
        raw_terms = _split_csv_or_lines(data.get("blocked_terms"))

    try:
        normalized_terms = rules_engine.normalize_rule_terms(rule_type, raw_terms)
    except ValueError as exc:
        err = str(exc)
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": err}, status=400)
        messages.error(request, err)
        return redirect("ai_key_rules")

    if rule_type == KeyLogicRule.RuleType.BLOCKED_TERM and not normalized_terms:
        if rules_engine.is_catchall_pattern(rules_engine.split_patterns(character_pattern)):
            err = "Provide at least one state to block, or set a specific character pattern to block a whole character."
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": err}, status=400)
            messages.error(request, err)
            return redirect("ai_key_rules")

    created = rule is None
    if created:
        rule = KeyLogicRule(
            rule_type=rule_type,
            title=title,
            character_pattern=character_pattern,
            terms=normalized_terms,
            note=note,
            active=active,
            is_default=False,
            updated_by=request.user,
        )
    else:
        rule.rule_type = rule_type
        rule.title = title
        rule.character_pattern = character_pattern
        rule.terms = normalized_terms
        rule.note = note
        rule.active = active
        rule.updated_by = request.user
    rule.save()

    msg = f"Added rule '{rule.title}'." if created else f"Updated rule '{rule.title}'."
    if _wants_json(request):
        return JsonResponse({"ok": True, "created": created, "message": msg, "rule": _summarize_rule(rule)})
    messages.success(request, msg)
    next_type = str(data.get("return_type") or "").strip()
    if next_type in KeyLogicRule.RuleType.values:
        return redirect(f"{reverse('ai_key_rules')}?type={next_type}")
    return redirect("ai_key_rules")


@superuser_required
@require_POST
@never_cache
def key_logic_rule_toggle(request, rule_id):
    """Toggle a KeyLogicRule active or inactive."""
    rule = get_object_or_404(KeyLogicRule, pk=rule_id)
    rule.active = not rule.active
    rule.updated_by = request.user
    rule.save()
    state_label = "enabled" if rule.active else "disabled"
    msg = f"Rule '{rule.title}' {state_label}."
    if _wants_json(request):
        return JsonResponse({"ok": True, "active": rule.active, "message": msg})
    messages.success(request, msg)
    return redirect("ai_key_rules")


@superuser_required
@require_POST
@never_cache
def key_logic_rule_delete(request, rule_id):
    """Delete a KeyLogicRule."""
    rule = get_object_or_404(KeyLogicRule, pk=rule_id)
    title = rule.title
    rule.delete()
    msg = f"Deleted rule '{title}'."
    if _wants_json(request):
        return JsonResponse({"ok": True, "message": msg})
    messages.success(request, msg)
    return redirect("ai_key_rules")


@superuser_required
@require_POST
@never_cache
def key_logic_rules_restore_defaults(request):
    """Restore built-in default rules without modifying or deleting custom rules."""
    summary = rules_engine.ensure_default_key_rules(restore_inactive=True, updated_by=request.user)
    if summary["created"] or summary["restored"]:
        builder.bump_key_version(warm=True)
    msg = (
        f"Built-in rules checked ({summary['total_defaults']} total): "
        f"{summary['created']} added, {summary['restored']} restored."
    )
    if _wants_json(request):
        return JsonResponse({"ok": True, "message": msg, **summary})
    messages.success(request, msg)
    return redirect("ai_key_rules")


@superuser_required
@require_POST
@never_cache
def key_logic_rules_audit(request):
    """Run live Identification Key logic audit for a scope and return JSON diagnostics."""
    data, parse_err = _extract_payload(request)
    if parse_err is not None:
        return JsonResponse({"ok": False, "error": parse_err}, status=400)
    scope = str(data.get("scope") or "").strip()
    sex = str(data.get("sex") or "").strip()
    source_mode = str(data.get("source_mode") or "all").strip()
    try:
        limit = int(data.get("limit") or 150)
    except (TypeError, ValueError):
        limit = 150
    limit = max(1, min(500, limit))

    report = builder.audit_key_logic(
        scope=scope,
        sex=sex,
        source_mode=source_mode,
        limit_multi_state=limit,
    )
    return JsonResponse({"ok": True, **report})
