"""
Views for the global Hybrid Matrix + Error-Tolerant Bayesian identification Key, gated by the AI_KEY access switch.

Lives under the AI identification section (/tools/key/) so Phase 4 can hand off
confident IBBI-AI candidate predictions directly into the identification key:
  GET  /tools/key/        Interactive identification key page (Identify + Full tree)
  POST /tools/key/step/   Evaluate observations, Bayesian rankings, matrix traits, and next couplet (JSON)
  GET|POST /tools/key/tree/ Build numbered bracketed bifurcating tree for a scope (JSON)
"""
import json

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import knowledge_key_builder as builder
from . import morph_glossary
from .areas import AI_KEY, area_required


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_json_body(request):
    """Parse an optional JSON request body; returns ``(dict, error_response)``."""
    raw = request.body
    if not raw or not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, JsonResponse({"error": "Invalid JSON request body."}, status=400)
    if not isinstance(parsed, dict):
        return None, JsonResponse({"error": "Request body must be a JSON object."}, status=400)
    return parsed, None


def _parse_candidate_subjects(raw):
    """Parse optional candidate_subjects from a JSON list or comma-separated query string."""
    if raw is None:
        return None
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
        return items if items else None
    if isinstance(raw, list):
        return [str(item) for item in raw[:500] if str(item or "").strip()]
    return None


@area_required(AI_KEY)
@require_GET
@never_cache
def key_page(request):
    """Render the Identification key workspace under AI identification."""
    scope, scope_rank, scope_name = builder.normalize_scope(request.GET.get("scope", ""))
    sex = builder.normalize_sex(request.GET.get("sex", ""))
    source_mode = builder.normalize_source_mode(request.GET.get("source_mode", "all"))
    include_unrecorded = _parse_bool(request.GET.get("include_unrecorded", "1"))
    initial_view = "tree" if request.GET.get("view") == "tree" else "step"
    candidate_subjects = _parse_candidate_subjects(request.GET.get("candidates"))

    scopes = builder.available_scopes()
    initial_scope_label = f"{scope_rank.capitalize()}: {scope_name}" if scope_rank and scope_name else "All taxa"
    initial_candidates_csv = ",".join(candidate_subjects) if candidate_subjects else ""
    initial_step_payload = None
    if initial_view == "step" and not candidate_subjects:
        initial_step_payload = builder.peek_cached_initial_step(
            scope=scope,
            sex=sex,
            source_mode=source_mode,
            include_unrecorded=include_unrecorded,
        )
        if initial_step_payload is None:
            builder.schedule_key_warm(countdown=15)

    return render(
        request,
        "beetles/taxonomy_key.html",
        {
            "scopes": scopes,
            "initial_scope": scope,
            "initial_scope_label": initial_scope_label,
            "initial_sex": sex,
            "initial_source_mode": source_mode,
            "initial_include_unrecorded": include_unrecorded,
            "initial_view": initial_view,
            "initial_candidates_csv": initial_candidates_csv,
            "initial_step_payload": initial_step_payload,
            "matrix_regions": builder.MATRIX_REGION_LABELS,
            "glossary_sources": morph_glossary.MORPH_GLOSSARY_SOURCES,
            "max_tree_species": builder.MAX_TREE_SPECIES,
        },
    )


@area_required(AI_KEY, on_denied="json")
@require_POST
@never_cache
def key_step(request):
    """Evaluate observations, Bayesian rankings, matrix traits, and the next bifurcating couplet."""
    data, error_resp = _parse_json_body(request)
    if error_resp is not None:
        return error_resp

    path = data.get("path") if isinstance(data.get("path"), list) else []
    observations = data.get("observations") if isinstance(data.get("observations"), list) else None
    skipped = data.get("skipped") if isinstance(data.get("skipped"), list) else []
    candidate_subjects = _parse_candidate_subjects(data.get("candidate_subjects"))
    include_unrecorded = _parse_bool(data.get("include_unrecorded", True))
    include_matrix = _parse_bool(data.get("include_matrix", True))

    payload = builder.evaluate_step(
        scope=data.get("scope", ""),
        sex=data.get("sex", ""),
        source_mode=data.get("source_mode", "all"),
        include_unrecorded=include_unrecorded,
        path=path,
        observations=observations,
        skipped=skipped,
        preferred_char=data.get("preferred_char", ""),
        candidate_subjects=candidate_subjects,
        include_matrix=include_matrix,
    )
    return JsonResponse(payload)


@area_required(AI_KEY, on_denied="json")
@require_http_methods(["GET", "POST"])
@never_cache
def key_tree(request):
    """Build a full numbered bracketed bifurcating tree for a scope (up to safe species cap)."""
    if request.method == "POST":
        data, error_resp = _parse_json_body(request)
        if error_resp is not None:
            return error_resp
    else:
        data = request.GET

    candidate_subjects = _parse_candidate_subjects(data.get("candidate_subjects") or data.get("candidates"))
    payload = builder.build_tree(
        scope=data.get("scope", ""),
        sex=data.get("sex", ""),
        source_mode=data.get("source_mode", "all"),
        include_unrecorded=_parse_bool(data.get("include_unrecorded", False)),
        candidate_subjects=candidate_subjects,
    )
    return JsonResponse(payload)
