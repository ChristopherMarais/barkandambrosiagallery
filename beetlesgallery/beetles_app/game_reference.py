"""
Reference names for beetles nobody has validated yet (#395), so answers on them can earn points straight away.

For each rank of an unvalidated beetle, the reference is:
  * expert   what proven experts for that part of the tree said (game_trust), when every expert who named that
             rank agrees; or else
  * model    the classifier's name for that rank (the best model's ModelPrediction, the one people see), when it is
             sure of this beetle (GAME_REF_MODEL_MIN_CONFIDENCE, 0.9). The AI is judged like a player (owner,
             2026-12-01): its record is its sure calls of that very name at that rank on validated beetles, and
             Judges.model_weight turns that record into how much it counts. It counts fully where the record meets
             the rule that proves a player a Naming expert (GAME_TRUST_MIN_JUDGED calls), with a higher accuracy
             than a person needs (GAME_REF_MODEL_MIN_PRECISION, 95%); otherwise like a player judge, by the Elo-like curve on its rating (the lower end of a Wilson
             interval, as a player's) against the player's, and not at all below the judges' bar. So a model that
             is good at Xyleborus but poor at Xylosandrus counts for the first, and the more it has proven, the more
             agreeing with it earns.

A reference is not the truth: an answer that matches it earns that rank's points up to GAME_POINTS_REFERENCE_CAP
(60%, like agreement) times the reference's weight (1 for proven experts), an answer that doesn't earns nothing from
it, and it never counts towards accuracy or expertise. Points move with it: when a beetle is validated, the real name
takes over.
"""
from collections import defaultdict

from django.core.cache import cache

from .game import RANKS, game_setting
from .models import ModelPrediction

PRECISION_CACHE = "game:model-precision:v1"


def _model_ranks(prediction, taxa):
    """{rank: (name, confidence)} for one prediction: the per-rank numbers it came with, and the species."""
    out = {r: (v["value"], v["confidence"]) for r, v in (prediction.rank_confidence or {}).items() if r in RANKS[:3]}
    taxon = taxa.get(prediction.valid_species_id)
    if taxon is not None and taxon.genus and taxon.species:
        out["species"] = (f"{taxon.genus} {taxon.species}", prediction.confidence)
    return out


def _truth(taxon, rank):
    if taxon is None:
        return ""
    if rank == "species":
        return f"{taxon.genus} {taxon.species}" if taxon.genus and taxon.species else ""
    return getattr(taxon, rank, "") or ""


def model_precision():
    """
    {(model_name, rank, name in lower case): (right, checked)} over validated beetles, counting only the calls the
    model was sure of. Kept for an hour.
    """
    table = cache.get(PRECISION_CACHE)
    if table is not None:
        return table
    sure = game_setting("GAME_REF_MODEL_MIN_CONFIDENCE", 0.9)
    tally = defaultdict(lambda: [0, 0])
    preds = (ModelPrediction.objects.filter(roi__bbox_is_validated=True, roi__is_deleted=False, roi__taxon__isnull=False)
             .select_related("roi__taxon", "taxon"))
    for p in preds:
        taxa = {p.valid_species_id: p.taxon} if p.taxon else {}
        for rank, (name, conf) in _model_ranks(p, taxa).items():
            if conf < sure:
                continue
            key = (p.model_name, rank, name.lower())
            tally[key][1] += 1
            tally[key][0] += int(name.lower() == _truth(p.roi.taxon, rank).lower())
    table = {k: tuple(v) for k, v in tally.items()}
    cache.set(PRECISION_CACHE, table, 3600)
    return table


def _model_reference(roi_ids):
    """
    {roi_id: {rank: (name, right, checked)}} where the prediction people see (the best model's,
    predictions.best_predictions) is sure, with that model's record for that name at that rank (model_precision).
    How much it counts is the judges' to say (Judges.model_weight).
    """
    from .predictions import best_predictions

    sure = game_setting("GAME_REF_MODEL_MIN_CONFIDENCE", 0.9)
    latest = best_predictions(ModelPrediction.objects.filter(roi_id__in=list(roi_ids)).select_related("taxon"))
    if not latest:
        return {}
    table = model_precision()
    out = {}
    for roi_id, p in latest.items():
        taxa = {p.valid_species_id: p.taxon} if p.taxon else {}
        for rank, (name, conf) in _model_ranks(p, taxa).items():
            right, checked = table.get((p.model_name, rank, name.lower()), (0, 0))
            if conf >= sure and checked:
                out.setdefault(roi_id, {})[rank] = (name, right, checked)
    return out


def _expert_reference(votes, trust):
    """{rank: name} where every proven expert who named the rank agrees."""
    seen = defaultdict(set)
    for judge_id, labels in votes:
        for rank, value in labels.items():
            if trust.trusted_through(judge_id, rank, labels):
                seen[rank].add(value.strip())
    return {rank: next(iter(v)) for rank, v in seen.items() if len({x.lower() for x in v}) == 1}


def model_references(roi_ids):
    """{roi_id: {rank: (name, right, checked)}} the model is sure of, for these unvalidated beetles (once per batch)."""
    return _model_reference(roi_ids)


def reference_for(answer, votes, judges, model_refs):
    """
    {rank: (name, "expert" | "model", weight)} for the beetle of this answer. Proven experts count fully (1); the
    model by its record against this player (Judges.model_weight), left out where that is nothing. Experts outrank
    the model, and a player's own answer is never their own reference.
    """
    out = {}
    weigh = getattr(judges, "model_weight", None)
    for rank, (name, right, checked) in (model_refs.get(answer.roi_id) or {}).items():
        weight = weigh(right, checked, answer.player_id) if weigh else 0.0
        if weight > 0:
            out[rank] = (name, "model", weight)
    trust = getattr(judges, "trust", None)
    if trust is not None:
        others = [(pid, labels) for pid, labels in votes if pid != answer.player_id]
        for rank, name in _expert_reference(others, trust).items():
            out[rank] = (name, "expert", 1.0)
    return out


def reference_points(claims, reference, weight_of):
    """{rank: points} for the claimed ranks that match the reference (times its weight), before the Identification weight."""
    cap = game_setting("GAME_POINTS_REFERENCE_CAP", 0.6)
    return {rank: cap * weight_of[rank] * reference[rank][2] for rank, value in claims.items()
            if rank in reference and reference[rank][0].strip().lower() == value.strip().lower()}
