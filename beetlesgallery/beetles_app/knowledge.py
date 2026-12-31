"""
What the species and group pages show: the facts about one taxon, sorted into sections.

The tables are described in knowledge_models.py. Without a loaded release everything here is empty and the pages show
the names and the images only.
"""
import html
import math
import re
import statistics
from collections import Counter, defaultdict
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Subquery, TextField, Value, When
from django.db.models.functions import Cast, Coalesce
from django.urls import reverse
from django.utils.http import urlencode

from . import fact_game_rules, image_previews, scoped_access, taxon_links
from .fact_game_models import FactGameAnswer, FactGameReader
from .knowledge_edits import LIVE, facts_of, put_on, waiting
from .knowledge_glance import LOOKS, LOOKS_ORDER, OCEAN, TOP, main, split_name
from .knowledge_load import INTERCEPTED, RANKS, REGULATED, link as safe_link
from .knowledge_models import (KnowledgeConflict, KnowledgeDescription, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeKey,
                               KnowledgeRelease, KnowledgeSource, KnowledgeTaxon, KnowledgeVote)
from .knowledge_people import add_votes, editable_sections, opened
from .knowledge_shared import KINDS, TRAIT, is_placeholder_name, place_steps, steps
from .knowledge_words import ADDABLE
from .models import Beetles, ImageAsset, SpeciesFeaturedImage, Synonym, Taxon
from .morph_glossary import MORPH_ATTRIBUTE_TERMS, MORPH_BODY_TERMS, build_morph_glossary  # noqa: F401 (re-exported)

S = KnowledgeFact.Section
BELOW = {"subfamily": "tribe", "tribe": "genus", "subtribe": "genus", "genus": "species"}
ABOVE = {"tribe": "subfamily", "subtribe": "tribe", "genus": "tribe"}
# From head to tail, as a description reads
BODY = ["body", "head", "antenna", "thorax", "scutellum", "elytra", "abdomen", "legs", "wings", "genitalia", "internal"]
SHOWN = 8          # rows of a list before "Show all"
WORKS_LISTED = 100
IMAGES_SHOWN = 12
FOUND = 10         # suggestions under the search box
UNNAMED = "undetermined"
SHARED = (("hosts", "Host plants"), ("fungi", "Fungi"), ("enemies", "Pathogens, parasites and predators"), ("places", "Lives in"))
SHARING_SHOWN = 200
CONFLICTS_CAP = 50

_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*|doi\.org/)", re.IGNORECASE)
_DOI_URL_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/(.+)$", re.IGNORECASE)
_DASH_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]")
_SIZE_FALLBACK_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)(?:\s*[–—-]\s*(\d+(?:\.\d+)?))?\s*mm\s*$", re.IGNORECASE)


def placeholder(rank, name, above):
    """The species list has "Ipini sp. undetermined", in a genus that is also called Ipini: not a real genus."""
    return rank == "genus" and name == above


def release():
    return KnowledgeRelease.objects.first()


def species_subject(species_id):
    return f"species:{species_id}"


def body_order(region):
    return BODY.index(region) if region in BODY else len(BODY)


def by_support(facts):
    return sorted(facts, key=lambda f: (-f.works, -getattr(f, "n", 0), f.label))


def _clean_citation(text):
    """Unescape HTML entities, strip inline markup tags, and collapse whitespace."""
    cleaned = _HTML_TAG_RE.sub("", html.unescape(text or ""))
    return " ".join(cleaned.split()).strip()


def _normalize_citation(text):
    """Canonical lowercase key for matching duplicate citations across punctuation and spacing variations."""
    cleaned = _DASH_RE.sub("-", _clean_citation(text)).casefold()
    return cleaned.rstrip(" .;,:-")


def _normalize_doi(raw_doi, raw_url=""):
    """Extract a canonical lowercase DOI (e.g. '10.1234/abc') from a DOI string or doi.org URL, or ''."""
    candidates = []
    if raw_doi:
        candidates.append(_DOI_PREFIX_RE.sub("", raw_doi.strip()).strip())
    if raw_url:
        m = _DOI_URL_RE.match(raw_url.strip())
        if m:
            candidates.append(m.group(1).strip())
    for cand in candidates:
        cand = cand.rstrip(" .;,)/").lower()
        if cand.startswith("10.") and "/" in cand and not any(c.isspace() for c in cand):
            return cand
    return ""


def _normalize_url(url):
    """Normalize a safe http(s):// URL for deduplication (lowercase scheme/host, no trailing slash or fragment)."""
    cleaned = safe_link((url or "").strip())
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))


def _pick_better_citation(current, candidate):
    """Choose the cleanest, most informative display citation between two merged duplicates."""
    cur = _clean_citation(current)
    cand = _clean_citation(candidate)
    if not cur:
        return cand
    if not cand:
        return cur
    cur_upper = len(cur) > 6 and cur.isupper()
    cand_upper = len(cand) > 6 and cand.isupper()
    if cur_upper and not cand_upper:
        return cand
    if cand_upper and not cur_upper:
        return cur
    return cand if len(cand) > len(cur) else cur


def _merge_publication_records(records, *, match_url=False):
    """Deduplicate publication/description rows by canonical DOI, normalized citation + compatible year, and
    optionally normalized URL path. Merges bridging duplicates cleanly and preserves distinct fact_id sets."""
    groups = []
    parent = []
    by_doi = {}
    by_url = {}
    by_cit = defaultdict(list)

    def find(idx):
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    def years_compatible(y1, y2):
        return y1 is None or y2 is None or y1 == y2

    def merge_into(dst, src):
        dst, src = find(dst), find(src)
        if dst == src:
            return dst
        g_dst, g_src = groups[dst], groups[src]
        g_dst["fact_ids"] |= g_src["fact_ids"]
        g_dst["original"] = g_dst["original"] or g_src["original"]
        g_dst["citation"] = _pick_better_citation(g_dst["citation"], g_src["citation"])
        if not g_dst["explicit_url"] and g_src["explicit_url"]:
            g_dst["explicit_url"] = g_src["explicit_url"]
        elif g_dst["explicit_url"] and g_src["explicit_url"]:
            # Prefer a direct publisher/article URL over a bare doi.org redirect if both are safe
            if _DOI_URL_RE.match(g_dst["explicit_url"]) and not _DOI_URL_RE.match(g_src["explicit_url"]):
                g_dst["explicit_url"] = g_src["explicit_url"]
        if not g_dst["doi"] and g_src["doi"]:
            g_dst["doi"] = g_src["doi"]
        if g_dst["year"] is None:
            g_dst["year"] = g_src["year"]
        elif g_src["year"] is not None:
            g_dst["year"] = max(g_dst["year"], g_src["year"])
        parent[src] = dst
        groups[src] = None
        return dst

    for rec in records:
        display_cit = _clean_citation(rec.get("citation") or "")
        norm_cit = _normalize_citation(display_cit)
        raw_url = (rec.get("url") or "").strip()
        explicit_url = safe_link(raw_url)
        raw_doi = (rec.get("doi") or "").strip()
        norm_doi = _normalize_doi(raw_doi, raw_url)
        norm_url = _normalize_url(explicit_url) if match_url else ""
        # Only match by URL when it points to a specific path/query (never collapse distinct papers sharing a homepage)
        url_parts = urlsplit(norm_url) if norm_url else None
        url_key = norm_url if (url_parts and (url_parts.path or url_parts.query)) else ""
        year = rec.get("year")

        matched = []
        if norm_doi and norm_doi in by_doi:
            matched.append(find(by_doi[norm_doi]))
        if url_key and url_key in by_url:
            matched.append(find(by_url[url_key]))
        if norm_cit and norm_cit in by_cit:
            for cand_idx in by_cit[norm_cit]:
                root = find(cand_idx)
                g_cand = groups[root]
                if g_cand is not None and years_compatible(g_cand["year"], year):
                    matched.append(root)
                    break

        idx = len(groups)
        groups.append({
            "citation": display_cit,
            "explicit_url": explicit_url,
            "doi": norm_doi or raw_doi,
            "year": year,
            "fact_ids": set(rec.get("fact_ids") or ()),
            "original": bool(rec.get("original")),
        })
        parent.append(idx)

        root = idx
        for other in dict.fromkeys(matched):
            root = merge_into(other, root)

        if norm_doi:
            by_doi[norm_doi] = root
        if url_key:
            by_url[url_key] = root
        if norm_cit:
            roots = [find(i) for i in by_cit[norm_cit]]
            if root not in roots:
                roots.append(root)
            by_cit[norm_cit] = list(dict.fromkeys(roots))

    return [g for g in groups if g is not None]


def _measurement_bounds_mm(label):
    """Parse a numeric millimeter measurement into (low, high, mid), or None."""
    if not label:
        return None
    found = _SIZE_FALLBACK_RE.match(label)
    if found:
        low = float(found.group(1))
        high = float(found.group(2) or low)
        if low > high:
            low, high = high, low
        return low, high, (low + high) / 2
    val = fact_game_rules.mm(label)
    if val is not None:
        return val, val, val
    return None


def _measurement_mm(label):
    """Parse a numeric millimeter measurement (exact or range midpoint), or None."""
    if not label:
        return None
    val = fact_game_rules.mm(label)
    if val is not None:
        return val
    found = _SIZE_FALLBACK_RE.match(label)
    if not found:
        return None
    low = float(found.group(1))
    high = float(found.group(2) or low)
    return (low + high) / 2


def _format_mm(val):
    """Format a millimeter value cleanly: 2.0 -> '2 mm', 2.25 -> '2.25 mm', 2.4 -> '2.4 mm'."""
    return f"{val:.2f}".rstrip("0").rstrip(".") + " mm"


def size_medians(size_facts, taxon=None, rank=None, member_subjects=None, *, member_size_summary=None):
    """Compute median millimeter measurements per dimension from numeric has_measurement facts.
    For higher taxa, daughter-species medians are ONLY included when ALL real daughter species have sourced,
    uncontested body-length measurements (passed via ``member_size_summary``)."""
    by_dim = defaultdict(list)
    for fact in size_facts:
        if fact.predicate != "has_measurement":
            continue
        val = _measurement_mm(fact.label)
        if val is None:
            continue
        raw_aspect = " ".join((fact.aspect or "").split()).strip().lower()
        dim = "body length" if (not raw_aspect or raw_aspect == "length") else raw_aspect
        by_dim[dim].append(val)

    out = []
    for dim in sorted(by_dim, key=lambda d: (d != "body length", d)):
        vals = by_dim[dim]
        med = statistics.median(vals)
        out.append({
            "dimension": dim,
            "label": f"Median {dim}",
            "value": med,
            "formatted": _format_mm(med),
            "count": len(vals),
            "from_species": False,
        })

    if rank in RANKS and "body length" not in by_dim and member_size_summary is not None:
        med = member_size_summary["median_mm"]
        out.insert(0, {
            "dimension": "body length",
            "label": "Median body length",
            "value": med,
            "formatted": _format_mm(med),
            "count": member_size_summary["count"],
            "from_species": True,
        })
    return out


def morph_glossary(traits_list):
    """Build glossary data for the Morphology info dialog, including definitions matched to this taxon's shown terms."""
    return build_morph_glossary(traits_list)


def _fill_missing_works(facts):
    """Ensure facts with works == 0 fall back to their distinct supporting source count in 1 bulk query."""
    zero_ids = [f.pk for f in facts if not f.works]
    if not zero_ids:
        return
    counts = dict(
        KnowledgeEvidence.objects.filter(fact_id__in=zero_ids, supports=True)
        .values_list("fact_id")
        .annotate(n=Count("source_id", distinct=True))
    )
    for fact in facts:
        if not fact.works:
            fact.works = counts.get(fact.pk, 0)


def named(facts):
    """Rows for plants, fungi and animals."""
    for fact in facts:
        fact.name, fact.author = split_name(fact.label)
    return facts


def places(facts):
    """[(continent, [{"country", "fact", "parts"}])]: states and provinces under their country, best supported first."""
    countries = {}
    for fact in facts:
        key = (fact.region, fact.group)
        row = countries.setdefault(key, {"country": fact.group, "fact": None, "parts": [], "works": 0})
        if fact.target.startswith("subdivision:"):
            row["parts"].append(fact)
        else:
            row["fact"] = fact
        row["works"] = max(row["works"], fact.works)
    out = defaultdict(list)
    for (region, *_), row in sorted(countries.items(), key=lambda kv: (-kv[1]["works"], kv[0][1])):
        row["parts"].sort(key=lambda f: f.label)
        out[region or "Other"].append(row)
    last = {"Other": 1, INTERCEPTED: 2, REGULATED: 3}
    return sorted(out.items(), key=lambda kv: (last.get(kv[0], 0), -len(kv[1]), kv[0]))


def traits(facts):
    """[(body part, [(character, [facts])])], head to tail; inside a part the best supported character first."""
    parts = defaultdict(lambda: defaultdict(list))
    for fact in facts:
        parts[(body_order(fact.region), fact.group)][fact.aspect].append(fact)
    out = []
    for (_, part), characters in sorted(parts.items(), key=lambda kv: (kv[0][0], -sum(map(len, kv[1].values())))):
        ordered = sorted(characters.items(), key=lambda kv: (-max(f.works for f in kv[1]), kv[0]))
        out.append((part, [(aspect, by_support(some)) for aspect, some in ordered]))
    return out


def _conflict_topic_for_fact(fact):
    """Human-readable topic label for a disputed or contradicted fact."""
    if fact.section in (S.HOSTS, S.FUNGI, S.ORGANISMS):
        return split_name(fact.label)[0] or fact.label
    if fact.section == S.TRAITS:
        return " ".join(part for part in (fact.group, fact.aspect) if part) or fact.label
    if fact.section == S.SIZE:
        return fact.aspect or "body length"
    if fact.section == S.PLACES:
        if fact.group and fact.group.lower() != (fact.label or "").lower():
            return f"{fact.label}, {fact.group}"
        return fact.label or fact.group
    return fact.label or fact.statement


def _subject_conflicts(subject, facts, removed=frozenset(), *, explicit_conflicts=None, contradicted_fact_ids=frozenset()):
    """All unresolved source disagreements for a single taxon subject:
      1. Explicit KnowledgeConflict rows for subject.
      2. has_host vs not_a_host for the same target.
      3. has_associated_organism / has_natural_enemy / has_fungal_associate vs not_associated_with for the same target.
      4. Multiple has_character_state facts on the same (target, sex) with 2+ distinct labels.
      5. Any remaining unedited fact with disputed=True or against > 0, or any fact with both supporting and contradicting evidence.
    """
    here = {f.fact_id: f for f in facts}
    out = []
    covered_fact_ids = set()
    covered_char_keys = set()

    explicit = (
        KnowledgeConflict.objects.filter(subject=subject)
        if explicit_conflicts is None
        else explicit_conflicts
    )
    for conflict in explicit:
        covered_fact_ids.update(conflict.facts_a)
        covered_fact_ids.update(conflict.facts_b)
        sides = [
            {"says": says, "facts": [here[i] for i in ids if i in here], "gone": bool(ids and removed.issuperset(ids))}
            for says, ids in ((conflict.side_a, conflict.facts_a), (conflict.side_b, conflict.facts_b))
        ]
        settled = sides[0]["gone"] or sides[1]["gone"]
        for side in sides:
            if any(f.edited for f in side["facts"]):
                side["says"] = side["facts"][0].label
                settled = settled or conflict.kind != "different character state"
        settled = settled or sides[0]["says"] == sides[1]["says"]
        if sides[0]["says"] and sides[1]["says"] and not settled:
            if conflict.kind == "different character state":
                for f in sides[0]["facts"] + sides[1]["facts"]:
                    if f.target:
                        covered_char_keys.add((f.target, f.sex or ""))
            out.append({"topic": conflict.topic, "kind": conflict.kind, "sides": sides})

    # 2. A plant one source calls a host and another says is not
    hosts = {f.target: f for f in facts if f.predicate == "has_host" and f.target}
    for fact in facts:
        if fact.predicate == "not_a_host" and fact.target and fact.target in hosts:
            pos = hosts[fact.target]
            covered_fact_ids.update((pos.fact_id, fact.fact_id))
            out.append({
                "topic": split_name(fact.label)[0] or fact.label,
                "kind": "host",
                "sides": [
                    {"says": "a host", "facts": [pos]},
                    {"says": "not a host", "facts": [fact]},
                ],
            })

    # 3. An organism or fungus one source links and another explicitly rules out
    associates = {
        f.target: f
        for f in facts
        if f.predicate in ("has_associated_organism", "has_natural_enemy", "has_fungal_associate") and f.target
    }
    for fact in facts:
        if fact.predicate == "not_associated_with" and fact.target and fact.target in associates:
            pos = associates[fact.target]
            covered_fact_ids.update((pos.fact_id, fact.fact_id))
            pos_label = "a natural enemy" if pos.predicate == "has_natural_enemy" else "associated"
            out.append({
                "topic": split_name(fact.label)[0] or fact.label,
                "kind": "associate",
                "sides": [
                    {"says": pos_label, "facts": [pos]},
                    {"says": "not associated", "facts": [fact]},
                ],
            })

    # 4. Conflicting character states for the same (character target, sex) without an explicit KnowledgeConflict
    by_char = defaultdict(list)
    for fact in facts:
        if fact.predicate == "has_character_state" and fact.target:
            by_char[(fact.target, fact.sex or "")].append(fact)
    for (target, sex), group_facts in by_char.items():
        if (target, sex) in covered_char_keys:
            continue
        by_state = {}
        for f in group_facts:
            key_state = (f.label or "").strip().casefold()
            if not key_state:
                continue
            prev = by_state.get(key_state)
            if prev is None or (f.works, f.fact_id) > (prev.works, prev.fact_id):
                by_state[key_state] = f
        if len(by_state) >= 2:
            covered_fact_ids.update(f.fact_id for f in group_facts)
            ordered = sorted(by_state.values(), key=lambda f: (-f.works, f.label))
            first = ordered[0]
            topic = " ".join(p for p in (first.group, first.aspect) if p) or target.replace(".", " ").replace("_", " ")
            out.append({
                "topic": topic,
                "kind": "different character state",
                "sides": [{"says": f.label, "facts": [f]} for f in ordered],
            })

    # 5. Any remaining disputed or contradicted fact not already represented above
    for fact in facts:
        if fact.fact_id in covered_fact_ids:
            continue
        has_both_ev = fact.fact_id in contradicted_fact_ids
        if has_both_ev or (not fact.edited and (fact.disputed or fact.against > 0)):
            covered_fact_ids.add(fact.fact_id)
            out.append({
                "topic": _conflict_topic_for_fact(fact),
                "kind": "disputed_fact",
                "sides": [
                    {"says": "Supported", "facts": [fact]},
                    {"says": "Contradicted", "facts": [], "fact_id": fact.fact_id, "against": fact.against or (1 if has_both_ev else 0)},
                ],
            })

    return sorted(out, key=lambda c: (c["kind"] == "different character state", c["topic"]))


def _member_species_map(rank, name):
    """{species_subject: (valid_species_id, scientific_name)} for all named species inside a higher taxon."""
    if rank not in RANKS or not name:
        return {}
    return {
        species_subject(sid): (sid, sci)
        for sid, sci in Taxon.objects.filter(**{rank: name}).values_list("valid_species_id", "scientific_name")
        if sid and sci
    }


def _descendant_group_subjects(rank, name):
    """Intermediate higher-taxon subjects below ``(rank, name)`` (e.g. daughter genera of a tribe)."""
    if rank not in RANKS or rank == "genus" or not name:
        return []
    below_ranks = [r for r in RANKS if RANKS.index(r) > RANKS.index(rank)]
    if not below_ranks:
        return []
    out = set()
    for row in Taxon.objects.filter(**{rank: name}).values_list(*below_ranks).distinct():
        for r, val in zip(below_ranks, row):
            if val and not placeholder(r, val, name):
                out.add(f"{r}:{val}")
    return sorted(out)


def conflicts(subject, facts, removed=frozenset(), *, member_species=None, user=None, contradicted_fact_ids=frozenset()):
    """Where sources differ at every taxon level (species, genus, tribe, subfamily).
    For higher taxa, combines direct group-level conflicts with unresolved member-species conflicts (bulk-loaded,
    capped cleanly at CONFLICTS_CAP)."""
    direct = _subject_conflicts(subject, facts, removed, contradicted_fact_ids=contradicted_fact_ids)
    rank, _, name = subject.partition(":")
    if rank not in RANKS:
        return direct

    sp_map = _member_species_map(rank, name) if member_species is None else member_species
    if not sp_map or len(direct) >= CONFLICTS_CAP:
        return direct[:CONFLICTS_CAP]

    sp_subjects = list(sp_map.keys())
    sp_explicit_rows = list(
        KnowledgeConflict.objects.filter(subject__in=sp_subjects).order_by("subject", "topic")[: CONFLICTS_CAP * 2]
    )
    multi_char_groups = list(
        KnowledgeFact.objects.filter(subject__in=sp_subjects, in_release=True, predicate="has_character_state")
        .exclude(target="")
        .values("subject", "target", "sex")
        .annotate(n_labels=Count("label", distinct=True))
        .filter(n_labels__gt=1)[:60]
    )
    sp_contradicted_ids = set(
        KnowledgeEvidence.objects.filter(
            fact__subject__in=sp_subjects,
            fact__in_release=True,
            supports=False,
        )
        .values_list("fact_id", flat=True)
        .distinct()[:150]
    )
    sp_both_ev_ids = (
        set(
            KnowledgeEvidence.objects.filter(
                fact_id__in=sp_contradicted_ids,
                supports=True,
            )
            .values_list("fact_id", flat=True)
            .distinct()
        )
        if sp_contradicted_ids
        else set()
    )
    sp_fact_q = Q(disputed=True) | Q(against__gt=0) | Q(predicate__in=("not_a_host", "not_associated_with"))
    if sp_both_ev_ids:
        sp_fact_q |= Q(pk__in=sp_both_ev_ids)
    flagged_or_neg = list(
        KnowledgeFact.objects.filter(subject__in=sp_subjects, in_release=True)
        .filter(sp_fact_q)
        .defer("statement")
        .order_by("-works", "fact_id")[:150]
    )

    facts_by_pk = {f.pk: f for f in flagged_or_neg}
    extra_q = Q()
    need_ids = set()
    for c in sp_explicit_rows:
        need_ids.update(c.facts_a)
        need_ids.update(c.facts_b)
    need_ids -= set(facts_by_pk)
    if need_ids:
        extra_q |= Q(pk__in=need_ids)

    for grp in multi_char_groups:
        extra_q |= Q(
            subject=grp["subject"],
            predicate="has_character_state",
            target=grp["target"],
            sex=grp["sex"],
        )

    neg_pairs = {
        (f.subject, f.target)
        for f in flagged_or_neg
        if f.predicate in ("not_a_host", "not_associated_with") and f.target
    }
    for sp_subj, tgt in neg_pairs:
        extra_q |= Q(
            subject=sp_subj,
            target=tgt,
            predicate__in=("has_host", "has_associated_organism", "has_natural_enemy", "has_fungal_associate"),
        )

    if extra_q:
        for f in KnowledgeFact.objects.filter(extra_q, in_release=True).exclude(pk__in=facts_by_pk).defer("statement"):
            facts_by_pk[f.pk] = f

    relevant_subjects = {c.subject for c in sp_explicit_rows} | {f.subject for f in facts_by_pk.values()}
    if not relevant_subjects:
        return direct

    all_sp_facts = (
        put_on(list(facts_by_pk.values()), keep_removed=True, subject__in=relevant_subjects)
        if facts_by_pk
        else []
    )
    sp_facts_by_subj = defaultdict(list)
    sp_removed_by_subj = defaultdict(set)
    for f in all_sp_facts:
        if f.removed:
            sp_removed_by_subj[f.subject].add(f.pk)
        else:
            sp_facts_by_subj[f.subject].append(f)

    sp_explicit_by_subj = defaultdict(list)
    for c in sp_explicit_rows:
        sp_explicit_by_subj[c.subject].append(c)

    aggregated = []
    for sp_subj in sorted(relevant_subjects, key=lambda s: sp_map[s][1]):
        sid, sci = sp_map[sp_subj]
        sp_url = taxon_links.species_browser_url(sid)
        for item in _subject_conflicts(
            sp_subj,
            sp_facts_by_subj.get(sp_subj, ()),
            sp_removed_by_subj.get(sp_subj, frozenset()),
            explicit_conflicts=sp_explicit_by_subj.get(sp_subj, ()),
            contradicted_fact_ids=sp_both_ev_ids,
        ):
            item["species_id"] = sid
            item["species_name"] = sci
            item["species_url"] = sp_url
            aggregated.append(item)

    remaining = CONFLICTS_CAP - len(direct)
    kept_agg = aggregated[:remaining]

    # Enrich only the species facts rendered in the kept conflicts (bulk queries, 0 N+1)
    kept_facts = []
    seen_pks = set()
    for item in kept_agg:
        for side in item["sides"]:
            for f in side.get("facts") or ():
                if f.pk not in seen_pks:
                    seen_pks.add(f.pk)
                    kept_facts.append(f)
    if kept_facts:
        _fill_missing_works(kept_facts)
        kept_ids = [f.pk for f in kept_facts]
        kept_subjs = {f.subject for f in kept_facts}
        add_votes(kept_facts, user, subject__in=kept_subjs)
        signals = game_signals(kept_ids)
        src_map = primary_sources(kept_ids)
        for f in kept_facts:
            f.game_signal = signals.get(f.pk)
            src = src_map.get(f.pk)
            f.primary_source_url = src[0] if src else ""
            f.primary_source_label = src[1] if src else ""

    return direct + kept_agg


PUBLICATION_SOURCE_KINDS = ("paper", "abstract")


def count_unique_publications(source_ids):
    """Count deduplicated scientific publications (papers and abstracts) matching the Taxonomy Browser."""
    sources = (
        KnowledgeSource.objects.filter(pk__in=source_ids, kind__in=PUBLICATION_SOURCE_KINDS)
        .order_by("source_id")
        .values_list("source_id", "citation", "url", "doi", "year")
    )
    records = [
        {
            "citation": citation,
            "url": url,
            "doi": doi,
            "year": year,
            "fact_ids": {source_id},
        }
        for source_id, citation, url, doi, year in sources
    ]
    if not records:
        return 0
    return len(_merge_publication_records(records, match_url=False))


def all_works_for_subjects(subjects):
    """All deduplicated publications behind facts for one or more subjects, sorted by distinct
    fact count (desc), newest year (desc), and citation (asc). Databases are not listed.
    Duplicate sources (same normalized DOI, or same normalized citation & compatible year)
    are merged with distinct fact counts and best safe http(s) links."""
    subj_list = [s for s in subjects if s]
    if not subj_list:
        return []
    if len(subj_list) == 1:
        ev_qs = KnowledgeEvidence.objects.filter(
            fact__subject=subj_list[0],
            fact__in_release=True,
            source__kind__in=PUBLICATION_SOURCE_KINDS,
        )
    else:
        ev_qs = KnowledgeEvidence.objects.filter(
            fact__subject__in=subj_list,
            fact__in_release=True,
            source__kind__in=PUBLICATION_SOURCE_KINDS,
        )
    ev_rows = list(ev_qs.values_list("fact_id", "source_id"))
    if not ev_rows:
        return []
    facts_by_source = defaultdict(set)
    for fact_id, source_id in ev_rows:
        facts_by_source[source_id].add(fact_id)

    sources = (
        KnowledgeSource.objects.filter(pk__in=facts_by_source)
        .order_by("source_id")
        .values_list("source_id", "citation", "url", "doi", "year")
    )
    records = [
        {
            "citation": citation,
            "url": url,
            "doi": doi,
            "year": year,
            "fact_ids": facts_by_source[source_id],
        }
        for source_id, citation, url, doi, year in sources
    ]
    merged = _merge_publication_records(records, match_url=False)
    results = []
    for g in merged:
        link = g["explicit_url"] or _safe_doi_url(g["doi"])
        results.append({
            "citation": g["citation"],
            "link": link,
            "doi": g["doi"],
            "published": g["year"],
            "facts": len(g["fact_ids"]),
        })
    results.sort(key=lambda r: (-r["facts"], -(r["published"] if r["published"] is not None else -10**9), r["citation"]))
    return results


def all_works_about(subject):
    """All deduplicated publications behind one taxon's facts (uncapped)."""
    return all_works_for_subjects((subject,))


def works_count(subject):
    """Exact deduplicated publication count for one taxon subject without retaining the citation list."""
    return len(all_works_about(subject))


def works_about(subject):
    """(the publications behind most of this taxon's facts up to WORKS_LISTED, how many there are in all).
    Databases are not listed. Kept for backwards compatibility; use all_works_about(subject) for all works."""
    results = all_works_about(subject)
    return results[:WORKS_LISTED], len(results)


def descriptions_about(subject):
    """Deduplicated descriptions for a taxon, preserving original=True if any duplicate is an original description,
    best safe URL, non-null year, and cleanest citation."""
    rows = list(KnowledgeDescription.objects.filter(subject=subject).order_by("-original", "-year", "pk"))
    if not rows:
        return []
    records = [
        {
            "citation": d.citation,
            "url": d.url,
            "doi": "",
            "year": d.year,
            "original": d.original,
        }
        for d in rows
    ]
    merged = _merge_publication_records(records, match_url=True)
    out = [
        SimpleNamespace(
            citation=g["citation"],
            year=g["year"],
            url=g["explicit_url"] or _safe_doi_url(g["doi"]),
            original=g["original"],
        )
        for g in merged
    ]
    out.sort(key=lambda d: (not d.original, -(d.year if d.year is not None else -10**9), d.citation))
    return out


def _thumb(name):
    return ImageAsset._meta.get_field("thumb_small").storage.url(name) if name else ""


def _full(file, sha256, asset_id=None):
    """Web-sized (~720px WebP) preview for standalone species lead photos."""
    if not file or not asset_id:
        return ""
    return image_previews.preview_url_for(asset_id, file, sha256)


def _card(file, sha256, asset_id=None):
    """Lightweight (~320px WebP) card preview for compact Taxonomy Browser cards."""
    if not file or not asset_id:
        return ""
    return image_previews.card_preview_url_for(asset_id, file, sha256)


PHOTO_PRIORITY_ORDER = (
    "pref_featured",
    "pref_validated",
    "pref_not_single",
    "pref_is_label",
    "pref_not_dorsal",
    "beetles",
    "id",
)
PHOTO_THUMB_PRIORITY_ORDER = (
    "pref_featured",
    "pref_no_thumb",
    "pref_validated",
    "pref_not_single",
    "pref_is_label",
    "pref_not_dorsal",
    "beetles",
    "id",
)


def photo_priority_qs(qs):
    """
    Annotate a Beetles queryset with representative example-image priority fields (0 N+1 queries):
      0. Manually chosen featured photo for this species (SpeciesFeaturedImage)
      1. Validated (image_asset__is_validated=True)
      2. Single beetle (beetles == 1 AND image_asset__image_has_multiple_individuals != True)
      3. Not a label (aspect does not contain "label", case-insensitive)
      4. Dorsal / top-down view (aspect contains "dorsal", case-insensitive)
    """
    featured_match = Exists(
        SpeciesFeaturedImage.objects.filter(
            valid_species_id=OuterRef("depicts_valid_name_id"),
            image_asset_id=OuterRef("image_asset_id"),
            image_asset__is_deleted=False,
        )
    )
    beetle_count = Coalesce(
        Subquery(
            Beetles.objects.filter(image_asset_id=OuterRef("image_asset_id"), is_deleted=False)
            .values("image_asset_id")
            .annotate(c=Count("id"))
            .values("c")[:1],
            output_field=IntegerField(),
        ),
        Value(1),
    )
    return qs.annotate(
        beetles=beetle_count,
        pref_featured=Case(
            When(featured_match, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
        pref_validated=Case(
            When(image_asset__is_validated=True, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
        pref_not_single=Case(
            When(image_asset__image_has_multiple_individuals=True, then=Value(1)),
            When(beetles__gt=1, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
        pref_is_label=Case(
            When(aspect__icontains="label", then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
        pref_not_dorsal=Case(
            When(aspect__icontains="dorsal", then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
    )


def images(species_id):
    """(the first photos of a species, how many there are), ordered by representative-photo priority."""
    qs = photo_priority_qs(
        Beetles.objects.filter(is_deleted=False, image_asset__isnull=False, depicts_valid_name_id=species_id)
    ).annotate(
        pref_no_thumb=Case(
            When(image_asset__thumb_small__gt="", then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )
    rows = qs.order_by(*PHOTO_THUMB_PRIORITY_ORDER).values_list(
        "image_asset_id", "id", "image_asset__thumb_small", "image_asset__image_file", "image_asset__image_sha256",
        "bbox_x", "bbox_y", "bbox_width", "bbox_height",
    )
    seen = set()
    photos = []
    for asset_id, beetle_id, thumb, file, sha256, bx, by, bw, bh in rows:
        if asset_id in seen:
            continue
        seen.add(asset_id)
        bbox = (
            {"x": bx, "y": by, "w": bw, "h": bh}
            if bx is not None and by is not None and bw and bh and bw > 0 and bh > 0
            else None
        )
        photos.append((asset_id, beetle_id, thumb, file, sha256, bbox))
    return [
        {
            "thumb": _thumb(thumb),
            "full": "" if i else _full(file, sha256, asset_id),   # only the first one is shown large
            "name": "",
            "link": reverse("beetle_detail", kwargs={"beetle_id": beetle}),
            "beetle_id": str(beetle),
            "bbox": bbox,
        }
        for i, (asset_id, beetle, thumb, file, sha256, bbox) in enumerate(photos[:IMAGES_SHOWN])
    ], len(photos)


def _thumbs(rank, name):
    """{species id, genus or tribe: (its best photo small, and whole)} for everything one step below a group."""
    below = BELOW[rank]
    found = photo_priority_qs(
        Beetles.objects.filter(
            Q(image_asset__thumb_small__gt="") | Q(image_asset__image_file__gt=""),
            is_deleted=False,
            **{f"taxon__{rank}": name},
        )
    ).annotate(
        pref_no_thumb=Case(
            When(image_asset__thumb_small__gt="", then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )
    if below == "species":
        key, first = "taxon__valid_species_id", "taxon_id"
    else:
        key = first = f"taxon__{below}"
    order = (first, *PHOTO_THUMB_PRIORITY_ORDER)
    return {
        one: (_thumb(thumb), _card(file, sha256, asset_id))
        for one, asset_id, thumb, file, sha256 in found.order_by(*order).distinct(first)
        .values_list(key, "image_asset_id", "image_asset__thumb_small", "image_asset__image_file", "image_asset__image_sha256")
    }


def subfamily_thumbs():
    """{subfamily: (its best photo small, and card preview)} using the representative-photo priority."""
    found = photo_priority_qs(
        Beetles.objects.filter(
            Q(image_asset__thumb_small__gt="") | Q(image_asset__image_file__gt=""),
            is_deleted=False,
            taxon__subfamily__gt="",
        )
    ).annotate(
        pref_no_thumb=Case(
            When(image_asset__thumb_small__gt="", then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )
    order = ("taxon__subfamily", *PHOTO_THUMB_PRIORITY_ORDER)
    return {
        sf: (_thumb(thumb), _card(file, sha256, asset_id))
        for sf, asset_id, thumb, file, sha256 in found.order_by(*order).distinct("taxon__subfamily").values_list(
            "taxon__subfamily", "image_asset_id", "image_asset__thumb_small", "image_asset__image_file", "image_asset__image_sha256"
        )
    }


def subfamilies_overview():
    """Overview cards for every subfamily when no taxon is selected yet in the Taxonomy Browser."""
    rows = (
        Taxon.objects.filter(subfamily__gt="")
        .values("subfamily")
        .annotate(
            tribes_count=Count("tribe", filter=Q(tribe__gt=""), distinct=True),
            genera_count=Count("genus", filter=Q(genus__gt=""), distinct=True),
            species_count=Count("id"),
        )
        .order_by("subfamily")
    )
    thumbs = subfamily_thumbs()
    cards = []
    for row in rows:
        raw_name = row["subfamily"]
        name = raw_name.strip()
        if not name:
            continue
        thumb, full = thumbs.get(raw_name) or thumbs.get(name) or ("", "")
        cards.append({
            "name": name,
            "thumb": thumb,
            "full": full,
            "tribes_count": row["tribes_count"],
            "genera_count": row["genera_count"],
            "species_count": row["species_count"],
            "has_photo": bool(thumb or full),
        })
    return sorted(cards, key=lambda c: (not c["has_photo"], c["name"]))


def is_high_confidence(fact):
    """True when a KnowledgeFact is sourced, uncontested/unconflicted, and strong enough to feature in Summary."""
    if fact is None:
        return False
    if getattr(fact, "works", 0) <= 0:
        return False
    if getattr(fact, "level", "") == "doubted":
        return False
    if getattr(fact, "disputed", False) or getattr(fact, "against", 0):
        return False
    if getattr(fact, "contentious", False):
        return False
    if getattr(fact, "question", 0):
        return False
    signal_status = (getattr(fact, "game_signal", None) or {}).get("status")
    if signal_status == "contested":
        return False
    return bool(
        getattr(fact, "level", "") == "high"
        or getattr(fact, "by_people", False)
        or getattr(fact, "corrected_at", None)
        or getattr(fact, "validated", None)
        or signal_status == "confirmed"
    )


def _high_confidence_list(facts):
    """Select up to TOP high-confidence partner facts, species names first, most supported first."""
    ordered = sorted(facts, key=lambda f: (-f.works, f.label, f.fact_id))
    pairs = [(split_name(f.label)[0] if f.target.startswith(("gbif:", "people:")) else "", f) for f in ordered]
    best = (
        [(sci, f) for sci, f in pairs if " " in sci]
        or [(sci, f) for sci, f in pairs if sci]
        or [(f.label, f) for f in ordered]
    )
    top = [
        {
            "name": name,
            "italic": bool(split_name(name)[0]),
            "fact": fact.fact_id,
            "works": fact.works,
            "source_url": getattr(fact, "primary_source_url", ""),
            "source_label": getattr(fact, "primary_source_label", ""),
            "question": getattr(fact, "question", 0),
        }
        for name, fact in best[:TOP]
    ]
    return top, len(ordered) - len(top)


def _high_confidence_continents(place_facts):
    """Compute (continents, country_count) strictly from high-confidence occurs_in facts."""
    by_code = {}
    for f in place_facts:
        if f.predicate != "occurs_in" or not is_high_confidence(f):
            continue
        code = f.target.partition(":")[2].split("-")[0] if ":" in (f.target or "") else (f.group or f.label)
        if not code:
            continue
        continent = "Ocean islands" if f.region == OCEAN else f.region
        prev = by_code.get(code)
        if prev is None:
            by_code[code] = [continent, f.works]
        else:
            if not prev[0] and continent:
                prev[0] = continent
            prev[1] = max(prev[1], f.works)
    if not by_code:
        return [], 0
    works = Counter()
    for continent, count in by_code.values():
        works[continent] += count
    return [c for c in main(works) if c], len(by_code)


def glance(
    taxon,
    rank=None,
    *,
    facts_by_id=None,
    facts_by_section=None,
    shared_lists=None,
    shared_traits=None,
    member_size_summary=None,
):
    """KnowledgeTaxon.glance, ready for includes/taxon_glance.html (high-confidence facts only) and taxon_map.html.

    For non-species taxa (``rank`` truthy) when ``facts_by_section`` is supplied, Summary shows ONLY:
      1. High-confidence, sourced, uncontested direct facts on that taxon itself, AND/OR
      2. Strictly verified unanimous daughter-taxon facts (100% of ALL real daughter species have a
         high-confidence, sourced, uncontested record and ZERO daughter taxa contest or conflict it).
    """
    if taxon is None and facts_by_section is None:
        return {}
    known = taxon.glance if taxon is not None else {}
    facts_by_id = facts_by_id or {}
    have_facts = facts_by_section is not None
    facts_by_section = facts_by_section or {}
    shared_lists = shared_lists or {}
    shared_traits = shared_traits or []

    lists = []
    has_hosts = False
    list_specs = (
        ("hosts", "Host plants", "hosts", S.HOSTS, "has_host"),
        ("collected", "Collected on", "hosts", S.HOSTS, "recorded_on_plant"),
        ("fungi", "Fungi", "fungi", S.FUNGI, "has_fungal_associate"),
        ("enemies", "Pathogens, parasites and predators", "organisms", S.ORGANISMS, "has_natural_enemy"),
    )
    for key, title, section, section_enum, predicate in list_specs:
        if key == "collected" and has_hosts:
            continue
        if rank:
            if have_facts:
                hc = [f for f in facts_by_section.get(section_enum, ()) if f.predicate == predicate and is_high_confidence(f)]
                direct_top, direct_more = _high_confidence_list(hc) if hc else ([], 0)
                direct_total = len(hc)
                unanimous_entries = []
                if key != "collected":
                    existing_names = {(item["name"] or "").strip().casefold() for item in direct_top}
                    for item in shared_lists.get(section_enum, ()):
                        if not item.get("all_high_confidence"):
                            continue
                        nm = (item.get("name") or "").strip()
                        if not nm or nm.casefold() in existing_names:
                            continue
                        unanimous_entries.append({
                            "name": nm,
                            "italic": bool(item.get("italic")),
                            "link": item.get("link", ""),
                            "works": item.get("works", 0),
                            "source_url": item.get("primary_source_url", ""),
                            "source_label": item.get("primary_source_label", ""),
                        })
                combined_top = (direct_top + unanimous_entries)[:TOP]
                total_items = direct_total + len(unanimous_entries)
                if combined_top:
                    lists.append({"title": title, "section": section, "top": combined_top, "more": max(0, total_items - len(combined_top))})
                    if key == "hosts":
                        has_hosts = True
            elif key in known:
                top = [
                    {"name": name, "italic": bool(split_name(name)[0]), "species": more}
                    for name, more in known[key]["top"]
                ]
                if top:
                    lists.append({"title": title, "section": section, "top": top, "more": max(0, known[key]["n"] - len(top))})
                    if key == "hosts":
                        has_hosts = True
        elif have_facts:
            hc = [f for f in facts_by_section.get(section_enum, ()) if f.predicate == predicate and is_high_confidence(f)]
            if hc:
                top, more = _high_confidence_list(hc)
                lists.append({"title": title, "section": section, "top": top, "more": more})
                if key == "hosts":
                    has_hosts = True
        elif key in known:
            top = []
            for name, more in known[key]["top"]:
                entry = {"name": name, "italic": bool(split_name(name)[0]), "fact": more}
                fact = facts_by_id.get(more)
                if fact is not None:
                    if not is_high_confidence(fact):
                        continue
                    entry["works"] = fact.works
                    entry["source_url"] = getattr(fact, "primary_source_url", "")
                    entry["source_label"] = getattr(fact, "primary_source_label", "")
                    entry["question"] = getattr(fact, "question", 0)
                top.append(entry)
            if top:
                lists.append({"title": title, "section": section, "top": top, "more": max(0, known[key]["n"] - len(top))})
                if key == "hosts":
                    has_hosts = True

    # Structured appearance rows filtered strictly to high-confidence sourced uncontested trait facts
    if have_facts:
        known_states = {(part, st) for part, states in known.get("looks", ()) for st in states}
        hc_by_char = defaultdict(list)
        for f in facts_by_section.get(S.TRAITS, ()):
            if f.predicate == "has_character_state" and f.target in LOOKS_ORDER and is_high_confidence(f):
                hc_by_char[f.target].append(f)
        shared_by_char = defaultdict(list)
        if rank and shared_traits:
            for t in shared_traits:
                if t.target in LOOKS_ORDER and getattr(t, "all_high_confidence", False):
                    shared_by_char[t.target].append(t)
        parts_map = {}
        for character, part in LOOKS:
            candidates = hc_by_char.get(character)
            if candidates:
                best = max(
                    candidates,
                    key=lambda f: (f.works, not f.sex, (part, f.label) in known_states, f.label),
                )
                states = parts_map.setdefault(part, [])
                if all(st["label"] != best.label for st in states):
                    states.append({
                        "label": best.label,
                        "fact_id": best.fact_id,
                        "link": "",
                        "works": best.works,
                        "source_url": getattr(best, "primary_source_url", ""),
                        "source_label": getattr(best, "primary_source_label", ""),
                    })
                continue
            shared_cands = shared_by_char.get(character)
            if shared_cands:
                best = max(shared_cands, key=lambda t: (getattr(t, "works", 0), not getattr(t, "sex", ""), t.label))
                states = parts_map.setdefault(part, [])
                if all(st["label"] != best.label for st in states):
                    states.append({
                        "label": best.label,
                        "fact_id": "",
                        "link": getattr(best, "link", ""),
                        "works": getattr(best, "works", 0),
                        "source_url": getattr(best, "primary_source_url", ""),
                        "source_label": getattr(best, "primary_source_label", ""),
                    })
        looks_items = [{"part": part, "states": states} for part, states in parts_map.items()]
        looks_text = "; ".join(f"{', '.join(st['label'] for st in item['states'])} {item['part']}" for item in looks_items)
    else:
        looks_items = [
            {
                "part": part,
                "states": [{"label": st, "fact_id": "", "link": "", "works": 0, "source_url": "", "source_label": ""} for st in states],
            }
            for part, states in known.get("looks", [])
        ]
        looks_text = "; ".join(f"{', '.join(states)} {part}" for part, states in known.get("looks", []))

    # Match best high-confidence sourced body-length measurement fact so Length in Summary links directly to its fact + source
    size_facts = [
        f for f in facts_by_section.get(S.SIZE, ())
        if f.predicate == "has_measurement" and is_high_confidence(f)
    ]
    length_fact = None
    if size_facts:
        length_fact = max(
            size_facts,
            key=lambda f: ("length" in (f.aspect or "").lower() or "body" in (f.aspect or "").lower(), f.works),
        )
    fallback_len = (
        length_fact.label
        if length_fact is not None
        and (not length_fact.aspect or "length" in length_fact.aspect.lower() or "body" in length_fact.aspect.lower())
        else ""
    )
    if not fallback_len:
        length_fact = None
    if rank:
        if have_facts:
            if length_fact is not None and fallback_len:
                length_text = fallback_len
            elif member_size_summary is not None and member_size_summary.get("all_high_confidence"):
                low, high = member_size_summary["min_mm"], member_size_summary["max_mm"]
                length_text = f"{low:.1f}–{high:.1f} mm" if f"{low:.1f}" != f"{high:.1f}" else f"{low:.1f} mm"
            else:
                length_text = ""
        else:
            length_text = _length(taxon, rank) or fallback_len
    elif not have_facts:
        length_text = _length(taxon, rank)
    elif length_fact is not None:
        length_text = _length(taxon, rank) or fallback_len
    else:
        length_text = ""

    countries = known.get("countries", {})
    most = max((one[2] for one in countries.values()), default=1) if rank else 1
    status = {one[2] for one in countries.values()}
    if not rank and have_facts:
        continents, high_conf_countries = _high_confidence_continents(facts_by_section.get(S.PLACES, ()))
    elif rank and have_facts:
        direct_continents, direct_countries = _high_confidence_continents(facts_by_section.get(S.PLACES, ()))
        direct_country_names = {
            (f.group or f.label or "").strip().casefold()
            for f in facts_by_section.get(S.PLACES, ())
            if f.predicate == "occurs_in" and is_high_confidence(f) and (f.group or f.label)
        }
        continents = list(direct_continents)
        high_conf_countries = direct_countries
        seen_conts = set(continents)
        for item in shared_lists.get(S.PLACES, ()):
            if not item.get("all_high_confidence"):
                continue
            if item.get("level") == "country":
                cname = (item.get("name") or "").strip()
                if cname and cname.casefold() not in direct_country_names:
                    high_conf_countries += 1
                    direct_country_names.add(cname.casefold())
                cont = item.get("continent") or ""
                if cont and cont not in seen_conts:
                    continents.append(cont)
                    seen_conts.add(cont)
            elif item.get("level") == "continent":
                cont = (item.get("name") or "").strip()
                if cont and cont not in seen_conts:
                    continents.append(cont)
                    seen_conts.add(cont)
    else:
        continents = list(known.get("continents", []))
        high_conf_countries = known.get("high_conf_countries", len(countries)) if continents else 0

    live_country_facts = {}
    if not rank and have_facts:
        for f in facts_by_section.get(S.PLACES, ()):
            if f.predicate != "occurs_in":
                continue
            c_code = (f.target or "").partition(":")[2].split("-")[0]
            if not c_code:
                continue
            cand = ((f.target or "").startswith("country:"), f.works or 0, f.fact_id)
            if c_code not in live_country_facts or cand > live_country_facts[c_code]:
                live_country_facts[c_code] = cand

    group_shared_url = ""
    if rank in RANKS:
        raw_subj = getattr(taxon, "subject", "") or ""
        group_name = raw_subj.partition(":")[2] if ":" in raw_subj else (getattr(taxon, "name", "") or "")
        if group_name:
            group_shared_url = reverse("group_shared", args=[rank, group_name])

    map_countries = []
    for code, (fact, name, n, *_) in countries.items():
        if rank:
            country_fact = fact or ""
            country_link = (
                f"{group_shared_url}?{urlencode({'kind': 'places', 'level': 'country', 'value': name, 'code': code})}"
                if group_shared_url and (name or code)
                else ""
            )
        else:
            country_fact = fact
            if have_facts and (not country_fact or country_fact not in facts_by_id):
                fallback = live_country_facts.get(code)
                if fallback:
                    country_fact = fallback[2]
            country_link = ""
        map_countries.append({
            "code": code,
            "name": name,
            "fact": country_fact,
            "link": country_link,
            "species": n if rank else 0,
            # four greys for a group: one species, ..., as many as anywhere
            "look": f"shade-{1 + round(3 * math.log(n) / math.log(most)) if most > 1 else 4}" if rank else n or "recorded",
        })

    return {
        "length": length_text,
        "length_fact_id": length_fact.fact_id if length_fact is not None else "",
        "length_works": length_fact.works if length_fact is not None else 0,
        "length_source_url": getattr(length_fact, "primary_source_url", "") if length_fact is not None else "",
        "length_source_label": getattr(length_fact, "primary_source_label", "") if length_fact is not None else "",
        "looks": looks_text,
        "looks_items": looks_items,
        "lists": lists,
        "continents": continents,
        "high_conf_countries": high_conf_countries,
        "n_countries": len(countries),
        "countries": map_countries,
        "any_introduced": "introduced" in status, "any_few": "few" in status,
    }


def _length(taxon, rank=None):
    """"4.8 mm (3.0–7.0)" for a species, "2.5–6.8 mm" for a group."""
    if taxon is None:
        return ""
    low, high = taxon.length_min, taxon.length_max
    spread = f"{low:.1f}–{high:.1f}" if low and high and f"{low:.1f}" != f"{high:.1f}" else ""
    if rank:
        return f"{spread} mm" if spread else f"{low:.1f} mm" if low else ""
    if not taxon.length_mm:
        return ""
    return f"{taxon.length_mm:.1f} mm" + (f" ({spread})" if spread else "")


def shared(rank, name, known, total_species=0):
    """Species-level facts unanimously shared by 100% of ALL species in a higher taxon (knowledge_shared.py),
    folded into the normal taxon sections. Strictly filters out stale partial-coverage ('of < total_species')
    or non-unanimous ('most' / 'n < of') rows at render time."""
    if not known or total_species <= 0:
        return {"lists": [], "parts": [], "traits": []}
    link = reverse("group_shared", args=[rank, name])

    def shown(level, value, n, of, **more):
        return {
            "kind": more.get("kind", ""),
            "level": level,
            "character": more.get("character", ""),
            "name": value,
            "italic": level in ("genus", "species"),
            "n": n,
            "of": of,
            "works": 0,
            "primary_source_url": "",
            "primary_source_label": "",
            "link": f"{link}?{urlencode({'level': level, 'value': value, **more})}",
        }

    lists = []
    for kind, title in SHARED:
        entry = known.get(kind)
        if not entry:
            continue
        of = entry.get("of", 0)
        if of < total_species:
            continue
        unanimous = [
            shown(level, value, n, of, kind=kind)
            for level, value, n in entry.get("all", ())
            if n == of and n >= total_species
        ]
        if unanimous:
            lists.append({"key": kind, "title": title, "of": of, "all": unanimous, "most": []})

    parts = defaultdict(list)
    unanimous_traits = []
    for row in known.get("traits", ()):
        target, sex, region, part, aspect, state, n, of = row
        if n == of and of >= total_species:
            unanimous_traits.append(row)
            parts[(body_order(region), part)].append(
                {"aspect": aspect, "sex": sex, **shown("state", state, n, of, kind="traits", character=target, sex=sex)}
            )
    return {
        "lists": lists,
        "parts": [(part, some) for (_, part), some in sorted(parts.items(), key=lambda kv: (kv[0][0], -len(kv[1]), kv[0][1]))],
        "traits": unanimous_traits,
    }


def _daughter_conflict_state(subjects, live_facts):
    """Bulk-compute contested/conflicted fact IDs, opposing negative pairs, conflicted trait keys,
    size-outlier subjects, and Fact Check signals across ``subjects`` (O(1) queries)."""
    all_subjs = list(subjects)
    live_ids = [f.pk for f in live_facts]
    contested_ids = {
        f.pk for f in live_facts
        if f.level == "doubted" or f.disputed or (f.against or 0) > 0
    }
    size_conflict_subjects = set()
    not_host_pairs = set()
    not_assoc_pairs = set()
    conflicted_trait_keys = set()

    if not all_subjs:
        return contested_ids, size_conflict_subjects, not_host_pairs, not_assoc_pairs, conflicted_trait_keys, {}

    if live_ids:
        resolved_ids = {
            f.pk for f in live_facts
            if getattr(f, "corrected_at", None) or getattr(f, "validated", None)
        }
        disputing_ev_qs = KnowledgeEvidence.objects.filter(fact_id__in=live_ids, supports=False)
        for fid, edit_id in disputing_ev_qs.values_list("fact_id", "edit_id").distinct():
            # Pre-correction release disputing evidence is superseded once an editor corrects or validates the fact
            if edit_id is None and fid in resolved_ids:
                continue
            contested_ids.add(fid)
        contested_ids.update(
            _flagged_facts_qs().filter(pk__in=live_ids).values_list("pk", flat=True).distinct()
        )

    removed_ids = set(
        KnowledgeEdit.objects.filter(
            subject__in=all_subjs,
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
        ).values_list("fact_id", flat=True)
    )
    for subj, kind, fa, fb in KnowledgeConflict.objects.filter(subject__in=all_subjs).values_list(
        "subject", "kind", "facts_a", "facts_b"
    ):
        fa = [fid for fid in (fa or ()) if fid]
        fb = [fid for fid in (fb or ()) if fid]
        if (fa and removed_ids.issuperset(fa)) or (fb and removed_ids.issuperset(fb)):
            continue
        if kind == "size_outlier" and subj:
            size_conflict_subjects.add(subj)
        for fid in fa + fb:
            if fid not in removed_ids:
                contested_ids.add(fid)

    signals = game_signals(live_ids) if live_ids else {}
    for fid, sig in signals.items():
        if sig.get("status") == "contested":
            contested_ids.add(fid)

    # Check opposing negative assertions and multi-label morphology conflicts in live_facts
    trait_labels = defaultdict(set)
    for f in live_facts:
        if f.predicate == "not_a_host" and f.target:
            not_host_pairs.add((f.subject, f.target))
        elif f.predicate == "not_associated_with" and f.target:
            not_assoc_pairs.add((f.subject, f.target))
        elif f.predicate == TRAIT:
            trait_labels[(f.subject, f.target, f.sex or "")].add(f.label)
    for key, labels in trait_labels.items():
        if len(labels) > 1:
            conflicted_trait_keys.add(key)
    for f in live_facts:
        if f.predicate == TRAIT and f.pk in contested_ids:
            conflicted_trait_keys.add((f.subject, f.target, f.sex or ""))

    return contested_ids, size_conflict_subjects, not_host_pairs, not_assoc_pairs, conflicted_trait_keys, signals


def _fact_qualifies_high_conf(fact, signals):
    """True when a sourced, non-contested live fact also meets Summary's high-confidence bar."""
    sig = signals.get(fact.pk) or {}
    return bool(
        fact.level == "high"
        or fact.by_people
        or getattr(fact, "corrected_at", None)
        or getattr(fact, "validated", None)
        or sig.get("status") == "confirmed"
    )


def _unanimous_member_size_summary(real_member_subjects, descendant_group_subjects):
    """Return aggregated body-length stats ONLY if 100% of ALL real daughter species have at least one
    sourced, uncontested body-length measurement and NO daughter taxon has a size conflict."""
    if not real_member_subjects:
        return None
    member_set = set(real_member_subjects)
    measured_count = (
        KnowledgeFact.objects.filter(
            subject__in=member_set,
            in_release=True,
            section=S.SIZE,
            predicate="has_measurement",
        )
        .values("subject")
        .distinct()
        .count()
    )
    if measured_count < len(member_set):
        return None

    all_daughters = list(member_set | set(descendant_group_subjects or ()))
    live_size = list(facts_of(all_daughters, section=S.SIZE, predicate="has_measurement"))
    if not live_size:
        return None
    contested_ids, size_conflict_subjects, _, _, _, signals = _daughter_conflict_state(all_daughters, live_size)
    if size_conflict_subjects:
        return None

    zero_ids = [f.pk for f in live_size if not f.works]
    sourced_ev_ids = (
        set(
            KnowledgeEvidence.objects.filter(fact_id__in=zero_ids, supports=True)
            .values_list("fact_id", flat=True)
            .distinct()
        )
        if zero_ids
        else set()
    )

    per_species_mids = defaultdict(list)
    hc_species = set()
    min_val = None
    max_val = None
    for f in live_size:
        raw_aspect = " ".join((f.aspect or "").split()).strip().lower()
        if raw_aspect not in ("", "length", "body length"):
            continue
        bounds = _measurement_bounds_mm(f.label)
        if bounds is None:
            continue
        if f.pk in contested_ids:
            return None
        if f.subject not in member_set:
            continue
        if f.works <= 0 and f.pk not in sourced_ev_ids:
            continue
        low, high, mid = bounds
        per_species_mids[f.subject].append(mid)
        min_val = low if min_val is None else min(min_val, low)
        max_val = high if max_val is None else max(max_val, high)
        if _fact_qualifies_high_conf(f, signals):
            hc_species.add(f.subject)

    if set(per_species_mids) != member_set or min_val is None or max_val is None:
        return None

    per_sp_medians = [statistics.median(per_species_mids[s]) for s in real_member_subjects]
    return {
        "min_mm": min_val,
        "max_mm": max_val,
        "median_mm": statistics.median(per_sp_medians),
        "count": len(member_set),
        "all_high_confidence": hc_species == member_set,
    }


def _verify_and_enrich_unanimous_shared(
    rank,
    name,
    member_subjects,
    descendant_group_subjects,
    shared_data,
    shared_lists_by_section,
    shared_trait_items,
):
    """Strictly verify every candidate unanimous higher-taxon item against live daughter facts:
      - 100% of ALL real daughter species must have a live, sourced (works > 0 or supporting evidence),
        non-contested, non-conflicted fact matching the item.
      - ZERO daughter species or intermediate daughter taxa may contest or conflict the item.
    Drops any failing item from ``shared_lists_by_section``, ``shared_trait_items``, and ``shared_data``,
    and attaches real deduplicated ``works``, best safe primary source URL/label, and ``all_high_confidence``
    (0 queries when there are no candidate unanimous items)."""
    sec_to_kind_pred = (
        (S.HOSTS, "hosts", "has_host"),
        (S.FUNGI, "fungi", "has_fungal_associate"),
        (S.ORGANISMS, "enemies", "has_natural_enemy"),
    )
    active_lists = [
        (sec, kind, pred, list(shared_lists_by_section.get(sec, ())))
        for sec, kind, pred in sec_to_kind_pred
        if shared_lists_by_section.get(sec)
    ]
    shared_places = list(shared_lists_by_section.get(S.PLACES, ()))
    if not member_subjects or (not active_lists and not shared_places and not shared_trait_items):
        return

    member_set = set(member_subjects)
    all_daughters = list(member_set | set(descendant_group_subjects or ()))

    partner_facts = []
    if active_lists:
        preds = [pred for _, _, pred, _ in active_lists]
        neg_preds = []
        if any(kind == "hosts" for _, kind, _, _ in active_lists):
            neg_preds.append("not_a_host")
        if any(kind in ("fungi", "enemies") for _, kind, _, _ in active_lists):
            neg_preds.append("not_associated_with")
        partner_facts = list(facts_of(all_daughters, predicate__in=preds + neg_preds))

    place_facts = []
    few_by_subject = {}
    if shared_places:
        place_facts = list(facts_of(all_daughters, predicate="occurs_in"))
        for subj, box in KnowledgeTaxon.objects.filter(pk__in=member_set).values_list("subject", "glance"):
            few_by_subject[subj] = {
                one[1] for one in (box or {}).get("countries", {}).values() if len(one) >= 3 and one[2] == "few"
            }

    trait_facts = []
    if shared_trait_items:
        trait_targets = sorted({t.target for t in shared_trait_items})
        trait_facts = list(facts_of(all_daughters, predicate=TRAIT, target__in=trait_targets))

    all_fetched = partner_facts + place_facts + trait_facts
    contested_ids, _, not_host_pairs, not_assoc_pairs, conflicted_trait_keys, signals = _daughter_conflict_state(
        all_daughters, all_fetched
    )

    zero_ids = [f.pk for f in all_fetched if not f.works]
    zero_sourced_ids = (
        set(
            KnowledgeEvidence.objects.filter(fact_id__in=zero_ids, supports=True)
            .values_list("fact_id", flat=True)
            .distinct()
        )
        if zero_ids
        else set()
    )

    def is_sourced(f):
        return bool((f.works or 0) > 0 or f.pk in zero_sourced_ids)

    item_good_fids = defaultdict(set)
    item_good_subjs = defaultdict(set)
    item_hc_subjs = defaultdict(set)
    item_blocked = set()
    item_continents = defaultdict(Counter)

    if active_lists:
        by_pred = {pred: (kind, items) for _, kind, pred, items in active_lists}
        for fact in partner_facts:
            if fact.predicate not in by_pred:
                continue
            kind, items = by_pred[fact.predicate]
            chain = steps(fact.target, fact.label, fact.group, kind)
            if not chain:
                continue
            neg_pairs = not_host_pairs if kind == "hosts" else not_assoc_pairs
            is_bad = fact.pk in contested_ids or bool(fact.target and (fact.subject, fact.target) in neg_pairs)
            for item in items:
                if (item["level"], item["name"]) not in chain:
                    continue
                if is_bad:
                    item_blocked.add(id(item))
                elif fact.subject in member_set and is_sourced(fact):
                    item_good_fids[id(item)].add(fact.pk)
                    item_good_subjs[id(item)].add(fact.subject)
                    if _fact_qualifies_high_conf(fact, signals):
                        item_hc_subjs[id(item)].add(fact.subject)

    if shared_places:
        for fact in place_facts:
            continent = "Ocean islands" if fact.region == OCEAN else fact.region
            is_bad = fact.pk in contested_ids
            for item in shared_places:
                matched = (
                    (item["level"] == "country" and fact.group == item["name"])
                    or (item["level"] == "continent" and continent == item["name"])
                )
                if not matched:
                    continue
                if is_bad:
                    item_blocked.add(id(item))
                    continue
                if fact.subject not in member_set or not is_sourced(fact):
                    continue
                if fact.group and fact.group in few_by_subject.get(fact.subject, ()):
                    continue
                item_good_fids[id(item)].add(fact.pk)
                item_good_subjs[id(item)].add(fact.subject)
                if continent:
                    item_continents[id(item)][continent] += 1
                if _fact_qualifies_high_conf(fact, signals):
                    item_hc_subjs[id(item)].add(fact.subject)

    if shared_trait_items:
        by_char = defaultdict(list)
        by_exact = defaultdict(list)
        for t in shared_trait_items:
            t_sex = t.sex or ""
            by_char[(t.target, t_sex)].append(t)
            by_exact[(t.target, t_sex, t.label)].append(t)
        for _, target, sex in conflicted_trait_keys:
            for t in by_char.get((target, sex), ()):
                item_blocked.add(id(t))
        for fact in trait_facts:
            f_sex = fact.sex or ""
            if (fact.subject, fact.target, f_sex) in conflicted_trait_keys or fact.pk in contested_ids:
                for t in by_char.get((fact.target, f_sex), ()):
                    item_blocked.add(id(t))
                continue
            if fact.subject not in member_set or not is_sourced(fact):
                continue
            for t in by_exact.get((fact.target, f_sex, fact.label), ()):
                item_good_fids[id(t)].add(fact.pk)
                item_good_subjs[id(t)].add(fact.subject)
                if _fact_qualifies_high_conf(fact, signals):
                    item_hc_subjs[id(t)].add(fact.subject)

    def survives(item):
        iid = id(item)
        return iid not in item_blocked and item_good_subjs.get(iid) == member_set

    surviving_fids = set()
    kept_lists_by_sec = {}
    for sec, _, _, items in active_lists:
        kept = [it for it in items if survives(it)]
        kept_lists_by_sec[sec] = kept
        for it in kept:
            surviving_fids.update(item_good_fids[id(it)])

    kept_places = [it for it in shared_places if survives(it)]
    for it in kept_places:
        surviving_fids.update(item_good_fids[id(it)])

    kept_traits = [t for t in shared_trait_items if survives(t)]
    for t in kept_traits:
        surviving_fids.update(item_good_fids[id(t)])

    ev_by_fact = defaultdict(list)
    fact_works = {}
    if surviving_fids:
        for ev in (
            KnowledgeEvidence.objects.filter(fact_id__in=surviving_fids, supports=True)
            .select_related("source")
            .order_by("second_hand", F("year").desc(nulls_last=True), "pk")
        ):
            ev_by_fact[ev.fact_id].append(ev)
        fact_works = dict(KnowledgeFact.objects.filter(pk__in=surviving_fids).values_list("pk", "works"))

    def enrich(item):
        iid = id(item)
        fids = item_good_fids.get(iid, ())
        source_ids = set()
        best = None
        for fid in fids:
            for ev in ev_by_fact.get(fid, ()):
                source_ids.add(ev.source_id)
                url = evidence_url(ev)
                if url:
                    cand_key = (bool(ev.second_hand), -(ev.year if ev.year is not None else -10**9), ev.pk)
                    if best is None or cand_key < best[0]:
                        source = ev.source
                        label = ((source.citation or "").strip() if source else "") or url
                        best = (cand_key, url, label)
        works = len(source_ids) if source_ids else max((fact_works.get(fid, 0) for fid in fids), default=0)
        url = best[1] if best else ""
        label = best[2] if best else ""
        all_hc = item_hc_subjs.get(iid) == member_set
        if isinstance(item, dict):
            item["works"] = works
            item["primary_source_url"] = url
            item["primary_source_label"] = label
            item["all_high_confidence"] = all_hc
            if item.get("kind") == "places" and item_continents.get(iid):
                item["continent"] = item_continents[iid].most_common(1)[0][0]
        else:
            item.works = works
            item.primary_source_url = url
            item.primary_source_label = label
            item.all_high_confidence = all_hc

    for sec, kept in kept_lists_by_sec.items():
        for it in kept:
            enrich(it)
        shared_lists_by_section[sec] = kept
    if shared_places:
        for it in kept_places:
            enrich(it)
        shared_lists_by_section[S.PLACES] = kept_places

    for t in kept_traits:
        enrich(t)
    shared_trait_items[:] = kept_traits

    if shared_data is not None:
        sec_for_kind = {"hosts": S.HOSTS, "fungi": S.FUNGI, "enemies": S.ORGANISMS, "places": S.PLACES}
        new_lists = []
        for row in shared_data.get("lists", ()):
            sec = sec_for_kind.get(row["key"])
            kept = [it for it in row["all"] if it in shared_lists_by_section.get(sec, ())]
            if kept:
                new_lists.append({**row, "all": kept, "most": []})
        shared_data["lists"] = new_lists
        kept_trait_keys = {(t.target, t.sex or "", (t.label or "").strip().casefold()) for t in kept_traits}
        shared_data["traits"] = [
            row for row in shared_data.get("traits", ())
            if (row[0], row[1] or "", (row[5] or "").strip().casefold()) in kept_trait_keys
        ]
        new_parts = []
        for part_name, items in shared_data.get("parts", ()):
            kept_p = [
                it for it in items
                if (it["character"], it["sex"] or "", (it["name"] or "").strip().casefold()) in kept_trait_keys
            ]
            if kept_p:
                new_parts.append((part_name, kept_p))
        shared_data["parts"] = new_parts


def sharing(rank, name, kind, level, value, character="", sex="", code=""):
    """The species and deduplicated supporting sources behind a higher-taxon shared fact or country map record.
    Excludes unsourced and contested/conflicted daughter facts."""
    code = (code or "").strip().upper()
    names = {
        species_subject(i): n
        for i, n in Taxon.objects.filter(**{rank: name}).values_list("valid_species_id", "scientific_name")
        if i and n and not is_placeholder_name(n)
    }
    descendant_groups = _descendant_group_subjects(rank, name)
    all_daughters = list(names) + descendant_groups
    has, others, about = {}, set(), dict(SHARED).get(kind, "")
    matching_fact_ids = set()
    if kind == "places":
        few_by_subj = {}
        few_codes_by_subj = {}
        for subject, box in KnowledgeTaxon.objects.filter(pk__in=names).values_list("subject", "glance"):
            box_countries = (box or {}).get("countries", {})
            few_by_subj[subject] = {
                one[1] for one in box_countries.values() if len(one) >= 3 and one[2] == "few"
            }
            few_codes_by_subj[subject] = {
                c.upper() for c, one in box_countries.items() if len(one) >= 3 and one[2] == "few"
            }
            if place_steps(box):
                others.add(subject)
        direct_group = f"{rank}:{name}"
        live_places = list(facts_of(all_daughters + [direct_group], predicate="occurs_in"))
        contested_ids, _, _, _, _, _ = _daughter_conflict_state(all_daughters + [direct_group], live_places)
        zero_ids = [f.pk for f in live_places if not f.works]
        zero_sourced = (
            set(KnowledgeEvidence.objects.filter(fact_id__in=zero_ids, supports=True).values_list("fact_id", flat=True))
            if zero_ids
            else set()
        )
        blocked_subjs = set()
        fact_ids_by_subj = defaultdict(set)
        for fact in by_support(live_places):
            continent = "Ocean islands" if fact.region == OCEAN else fact.region
            f_code = (fact.target or "").partition(":")[2].split("-")[0].upper()
            matched = (
                (level == "country" and ((code and f_code == code) or (value and fact.group == value)))
                or (level == "continent" and continent == value)
            )
            if not matched:
                continue
            if fact.pk in contested_ids:
                # For country-level map popups, a doubted subdivision does not invalidate an uncontested country fact
                if level == "country" and (fact.target or "").startswith("subdivision:"):
                    continue
                blocked_subjs.add(fact.subject)
                continue
            if (fact.works or 0) <= 0 and fact.pk not in zero_sourced:
                continue
            if fact.subject == direct_group:
                matching_fact_ids.add(fact.pk)
                continue
            if fact.subject not in names:
                continue
            if (fact.group and fact.group in few_by_subj.get(fact.subject, ())) or (
                f_code and f_code in few_codes_by_subj.get(fact.subject, ())
            ):
                continue
            has.setdefault(fact.subject, fact.pk)
            fact_ids_by_subj[fact.subject].add(fact.pk)
            matching_fact_ids.add(fact.pk)
        for s in blocked_subjs:
            matching_fact_ids -= fact_ids_by_subj.get(s, set())
            if s in has:
                has.pop(s)
                others.add(s)
    else:
        pred = TRAIT if kind == "traits" else next((predicate for predicate, one in KINDS.items() if one == kind), "")
        if pred:
            if kind == "traits":
                live_facts = list(by_support(facts_of(all_daughters, predicate=TRAIT, target=character, sex=sex)))
            else:
                neg_pred = "not_a_host" if kind == "hosts" else "not_associated_with"
                live_facts = list(by_support(facts_of(all_daughters, predicate__in=[pred, neg_pred])))
            contested_ids, _, not_host_pairs, not_assoc_pairs, conflicted_trait_keys, _ = _daughter_conflict_state(
                all_daughters, live_facts
            )
            zero_ids = [f.pk for f in live_facts if not f.works]
            zero_sourced = (
                set(KnowledgeEvidence.objects.filter(fact_id__in=zero_ids, supports=True).values_list("fact_id", flat=True))
                if zero_ids
                else set()
            )
            neg_pairs = not_host_pairs if kind == "hosts" else not_assoc_pairs
            blocked_subjs = set()
            fact_ids_by_subj = defaultdict(set)
            for fact in live_facts:
                if fact.predicate != pred:
                    continue
                if fact.subject in names:
                    others.add(fact.subject)
                matched = (
                    fact.label == value
                    if kind == "traits"
                    else (level, value) in steps(fact.target, fact.label, fact.group, kind)
                )
                if not matched:
                    continue
                is_bad = (
                    fact.pk in contested_ids
                    or (kind == "traits" and (fact.subject, fact.target, fact.sex or "") in conflicted_trait_keys)
                    or (kind != "traits" and bool(fact.target and (fact.subject, fact.target) in neg_pairs))
                )
                if is_bad:
                    blocked_subjs.add(fact.subject)
                    continue
                if fact.subject not in names:
                    continue
                if (fact.works or 0) <= 0 and fact.pk not in zero_sourced:
                    continue
                has.setdefault(fact.subject, fact.pk)
                fact_ids_by_subj[fact.subject].add(fact.pk)
                matching_fact_ids.add(fact.pk)
                about = about or f"{fact.group}, {fact.aspect}"
            for s in blocked_subjs:
                matching_fact_ids -= fact_ids_by_subj.get(s, set())
                if s in has:
                    has.pop(s)

    sources = []
    if matching_fact_ids:
        ev_rows = (
            KnowledgeEvidence.objects.filter(fact_id__in=matching_fact_ids, supports=True)
            .select_related("source")
            .order_by("second_hand", F("year").desc(nulls_last=True), "pk")
        )
        by_src = {}
        for ev in ev_rows:
            src = ev.source
            url = evidence_url(ev)
            rec = by_src.get(ev.source_id)
            if rec is None:
                by_src[ev.source_id] = {
                    "citation": (src.citation if src else "") or url or ev.source_id,
                    "url": url,
                    "doi": src.doi if src else "",
                    "year": ev.year if ev.year is not None else (src.year if src else None),
                    "fact_ids": {ev.fact_id},
                    "original": False,
                }
            else:
                rec["fact_ids"].add(ev.fact_id)
                if not rec["url"] and url:
                    rec["url"] = url
        merged = _merge_publication_records(by_src.values(), match_url=False)
        for g in merged:
            link = g["explicit_url"] or _safe_doi_url(g["doi"])
            sources.append({
                "citation": g["citation"],
                "url": link,
                "year": g["year"],
                "facts": len(g["fact_ids"]),
            })
        sources.sort(key=lambda s: (-s["facts"], -(s["year"] if s["year"] is not None else -10**9), s["citation"]))

    return {
        "has": sorted(((names[s], fact) for s, fact in has.items())),
        "others": sorted(names[s] for s in others if s not in has),
        "sources": sources,
        "about": about,
    }


def inherited(species, facts, genus_shares=None):
    """Downward inheritance from genus to species is disabled; species only show their own facts."""
    return []


def hints(species, missing, genus_shares=None):
    """Downward genus hints on species pages are disabled; species only show their own facts."""
    return {}


def _flagged_facts_qs():
    """Active non-removed facts with at least one KnowledgeVote(agrees=False) since the last live correction or validation."""
    mine = KnowledgeEdit.objects.filter(fact=OuterRef("pk"))
    since = Q(corrected__isnull=True) | Q(votes__updated_at__gte=F("corrected"))
    asks = Q(votes__agrees=False) & since
    some = KnowledgeVote.objects.filter(agrees=False).values("fact")
    return (
        KnowledgeFact.objects.filter(
            ~Exists(mine.filter(kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.ACCEPTED)),
            pk__in=some,
            in_release=True,
        )
        .annotate(
            corrected=Subquery(
                mine.filter(kind__in=(KnowledgeEdit.Kind.CORRECT, KnowledgeEdit.Kind.VALIDATE), status__in=LIVE)
                .order_by("-decided_at", "-id")
                .values("decided_at")[:1]
            )
        )
        .filter(asks)
    )


def flagged_subjects():
    """Set of subject strings that currently have at least one active non-removed flagged fact (1 query)."""
    return set(_flagged_facts_qs().values_list("subject", flat=True).distinct())


def contentious_facts_and_subjects():
    """Return (contentious_fact_ids: set[str], contentious_subjects: set[str]) for active non-removed facts.

    A fact or taxon is contentious ("sources differ") when any of the following holds:
      1. An unsettled KnowledgeConflict row (subject, plus active non-removed facts in facts_a / facts_b).
      2. A live non-removed KnowledgeFact with BOTH supporting (supports=True) and contradicting (supports=False)
         KnowledgeEvidence rows.
      3. A live non-removed unedited KnowledgeFact marked disputed=True or against > 0.
      4. Opposing positive/negative live non-removed facts for the same (subject, target)
         (has_host vs not_a_host, or has_associated_organism/has_natural_enemy/has_fungal_associate vs not_associated_with).
      5. Live non-removed has_character_state facts on the same (subject, target, sex) with 2+ distinct labels.
    """
    removed_ids = set(
        KnowledgeEdit.objects.filter(
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
        ).values_list("fact_id", flat=True)
    )
    edited_ids = set(
        KnowledgeEdit.objects.filter(
            kind=KnowledgeEdit.Kind.CORRECT,
            status=KnowledgeEdit.Status.ACCEPTED,
        ).values_list("fact_id", flat=True)
    )

    fact_ids = set()
    subjects = set()

    # 1. Explicit KnowledgeConflict rows (skip conflicts already settled by removing all facts on one side)
    conflict_candidate_fact_ids = set()
    for subject, facts_a, facts_b in KnowledgeConflict.objects.values_list("subject", "facts_a", "facts_b"):
        fa = [fid for fid in (facts_a or ()) if fid]
        fb = [fid for fid in (facts_b or ()) if fid]
        if (fa and removed_ids.issuperset(fa)) or (fb and removed_ids.issuperset(fb)):
            continue
        if subject:
            subjects.add(subject)
        for fid in fa + fb:
            if fid not in removed_ids:
                conflict_candidate_fact_ids.add(fid)

    if conflict_candidate_fact_ids:
        for fid, subj in KnowledgeFact.objects.filter(
            pk__in=conflict_candidate_fact_ids,
            in_release=True,
        ).values_list("fact_id", "subject"):
            fact_ids.add(fid)
            if subj:
                subjects.add(subj)

    # 2. Active non-removed facts with BOTH supporting (supports=True) and contradicting (supports=False) evidence
    contradicted_ev_fact_ids = (
        set(
            KnowledgeEvidence.objects.filter(
                supports=False,
                fact__in_release=True,
            )
            .values_list("fact_id", flat=True)
            .distinct()
        )
        - removed_ids
    )
    if contradicted_ev_fact_ids:
        for fid, subj in (
            KnowledgeEvidence.objects.filter(
                supports=True,
                fact_id__in=contradicted_ev_fact_ids,
            )
            .values_list("fact_id", "fact__subject")
            .distinct()
        ):
            fact_ids.add(fid)
            if subj:
                subjects.add(subj)

    # 3 & 4. Live disputed / against > 0 facts (unedited) and negative-assertion pairs
    neg_host_pairs = defaultdict(list)
    neg_assoc_pairs = defaultdict(list)
    for fid, subj, pred, target, disputed, against in (
        KnowledgeFact.objects.filter(in_release=True)
        .filter(Q(disputed=True) | Q(against__gt=0) | Q(predicate__in=("not_a_host", "not_associated_with")))
        .values_list("fact_id", "subject", "predicate", "target", "disputed", "against")
    ):
        if fid in removed_ids:
            continue
        if (disputed or against > 0) and fid not in edited_ids:
            fact_ids.add(fid)
            if subj:
                subjects.add(subj)
        if target:
            if pred == "not_a_host":
                neg_host_pairs[(subj, target)].append(fid)
            elif pred == "not_associated_with":
                neg_assoc_pairs[(subj, target)].append(fid)

    if neg_host_pairs:
        host_subjs = {s for s, _ in neg_host_pairs}
        for fid, subj, target in KnowledgeFact.objects.filter(
            in_release=True,
            section=S.HOSTS,
            predicate="has_host",
            subject__in=host_subjs,
        ).values_list("fact_id", "subject", "target"):
            if fid in removed_ids:
                continue
            neg_fids = neg_host_pairs.get((subj, target))
            if neg_fids:
                fact_ids.add(fid)
                fact_ids.update(neg_fids)
                if subj:
                    subjects.add(subj)

    if neg_assoc_pairs:
        assoc_subjs = {s for s, _ in neg_assoc_pairs}
        for fid, subj, target in KnowledgeFact.objects.filter(
            in_release=True,
            predicate__in=("has_associated_organism", "has_natural_enemy", "has_fungal_associate"),
            subject__in=assoc_subjs,
        ).values_list("fact_id", "subject", "target"):
            if fid in removed_ids:
                continue
            neg_fids = neg_assoc_pairs.get((subj, target))
            if neg_fids:
                fact_ids.add(fid)
                fact_ids.update(neg_fids)
                if subj:
                    subjects.add(subj)

    # 5. Live non-removed has_character_state facts on the same (subject, target, sex) with 2+ distinct labels
    removed_subq = KnowledgeEdit.objects.filter(
        fact=OuterRef("pk"),
        kind=KnowledgeEdit.Kind.REMOVE,
        status=KnowledgeEdit.Status.ACCEPTED,
    )
    multi_char_groups = list(
        KnowledgeFact.objects.filter(
            ~Exists(removed_subq),
            in_release=True,
            section=S.TRAITS,
            predicate="has_character_state",
        )
        .exclude(target="")
        .values("subject", "target", "sex")
        .annotate(n_labels=Count("label", distinct=True))
        .filter(n_labels__gt=1)
    )
    if multi_char_groups:
        multi_keys = {(g["subject"], g["target"], g["sex"]) for g in multi_char_groups}
        multi_subjs = {g["subject"] for g in multi_char_groups}
        for fid, subj, target, sex in KnowledgeFact.objects.filter(
            in_release=True,
            section=S.TRAITS,
            predicate="has_character_state",
            subject__in=multi_subjs,
        ).values_list("fact_id", "subject", "target", "sex"):
            if fid in removed_ids:
                continue
            if (subj, target, sex) in multi_keys:
                fact_ids.add(fid)
                if subj:
                    subjects.add(subj)

    return fact_ids, subjects


def contentious_fact_ids():
    """Set of active non-removed fact_ids that are contentious (sources differ)."""
    return contentious_facts_and_subjects()[0]


def contentious_subjects():
    """Set of subject strings that currently have at least one contentious conflict or fact."""
    return contentious_facts_and_subjects()[1]


SIGNAL_CHOICES = (FactGameAnswer.Choice.YES, FactGameAnswer.Choice.NO, FactGameAnswer.Choice.ABSENT)


def counts_on_a_page(answer):
    """Whether game_signals counts this answer in Fact Check. When somebody becomes a proven reader, or no longer is,
    fact_game_scores.count_again tells the stored pages."""
    return bool(
        answer.fact_id
        and answer.choice in SIGNAL_CHOICES
        and FactGameReader.objects.filter(pk=answer.player_id, proven=True).exists()
    )


def game_signals(fact_ids):
    """Aggregate Fact Check answers from proven readers per fact_id (1 query).
    Returns {fact_id: {"yes", "no", "absent", "disagree", "total", "status", "tooltip"}} for facts with total > 0."""
    ids = list(fact_ids)
    if not ids:
        return {}
    rows = (
        FactGameAnswer.objects.filter(
            fact_id__in=ids,
            player__fact_game_reader__proven=True,
            choice__in=SIGNAL_CHOICES,
        )
        .values("fact_id")
        .annotate(
            yes=Count("id", filter=Q(choice=FactGameAnswer.Choice.YES)),
            no=Count("id", filter=Q(choice=FactGameAnswer.Choice.NO)),
            absent=Count("id", filter=Q(choice=FactGameAnswer.Choice.ABSENT)),
        )
    )
    out = {}
    for row in rows:
        yes, no, absent = row["yes"], row["no"], row["absent"]
        disagree = no + absent
        total = yes + disagree
        if total == 0:
            continue
        if disagree > 0 and (disagree >= yes or disagree >= 2):
            status = "contested"
        elif yes > 0:
            status = "confirmed"
        else:
            continue
        out[row["fact_id"]] = {
            "yes": yes,
            "no": no,
            "absent": absent,
            "disagree": disagree,
            "total": total,
            "status": status,
            "tooltip": f"Fact Check (proven readers): {yes} confirmed, {disagree} disagreed",
        }
    return out


def _safe_doi_url(doi):
    doi = (doi or "").strip()
    if not doi:
        return ""
    if doi.startswith(("https://", "http://")):
        return safe_link(doi)
    if doi.startswith("10.") and not any(c.isspace() for c in doi):
        return safe_link(f"https://doi.org/{doi}")
    return ""


def evidence_url(ev):
    """Best safe http(s):// URL for one KnowledgeEvidence row (evidence.url -> source.url -> https://doi.org/{doi})."""
    source = getattr(ev, "source", None)
    return (
        safe_link((ev.url or "").strip())
        or safe_link((source.url or "").strip() if source else "")
        or _safe_doi_url(source.doi if source else "")
    )


def primary_sources(fact_ids):
    """Pick the best safe http(s):// primary source URL per fact_id in 1 bulk query.
    Prefers non-second-hand supporting evidence, then evidence.url -> source.url -> https://doi.org/{source.doi}."""
    ids = list(fact_ids)
    if not ids:
        return {}
    rows = (
        KnowledgeEvidence.objects.filter(fact_id__in=ids, supports=True)
        .select_related("source")
        .order_by("second_hand", F("year").desc(nulls_last=True), "pk")
    )
    out = {}
    for ev in rows:
        if ev.fact_id in out:
            continue
        url = evidence_url(ev)
        if not url:
            continue
        source = ev.source
        label = ((source.citation or "").strip() if source else "") or url
        out[ev.fact_id] = (url, label)
    return out


def sections(subject, user, editing=False, species=None):
    """Everything the release says about one taxon and what people say about it, ready for includes/taxon_facts.html.
    {} when nothing is loaded. ``editing``: an editor's Edit view, which has the buttons to add facts. ``species``: the Taxon,
    for what its genus says about it."""
    loaded = release()
    if loaded is None:
        return {}
    rank, _, name = subject.partition(":")
    facts = put_on(KnowledgeFact.objects.filter(subject=subject, in_release=True).defer("statement"), keep_removed=True,
                   subject=subject)
    removed = {f.pk for f in facts if f.removed}
    facts = [f for f in facts if f.pk not in removed]
    _fill_missing_works(facts)
    n_voted = add_votes(facts, user, subject=subject)
    fact_ids = [f.pk for f in facts]
    signals = game_signals(fact_ids)
    sources_by_fact = primary_sources(fact_ids)
    contradicted_on_subject = (
        set(
            KnowledgeEvidence.objects.filter(fact_id__in=fact_ids, supports=False)
            .values_list("fact_id", flat=True)
            .distinct()
        )
        if fact_ids
        else set()
    )
    both_ev_on_subject = (
        set(
            KnowledgeEvidence.objects.filter(fact_id__in=contradicted_on_subject, supports=True)
            .values_list("fact_id", flat=True)
            .distinct()
        )
        if contradicted_on_subject
        else set()
    )
    for fact in facts:
        fact.game_signal = signals.get(fact.pk)
        src = sources_by_fact.get(fact.pk)
        fact.primary_source_url = src[0] if src else ""
        fact.primary_source_label = src[1] if src else ""
        fact.contentious = bool(fact.disputed or fact.against > 0 or fact.pk in both_ev_on_subject)
    sorted_in = defaultdict(list)
    for fact in by_support(facts):
        sorted_in[fact.section].append(fact)

    taxon = KnowledgeTaxon.objects.filter(pk=subject).first()
    member_sp = _member_species_map(rank, name) if rank in RANKS else {}
    real_member_sp = {s: v for s, v in member_sp.items() if not is_placeholder_name(v[1])}
    total_species = (
        max(len(real_member_sp), int((taxon.glance or {}).get("species") or 0))
        if taxon and rank in RANKS
        else len(real_member_sp)
    )

    enemies_facts = [f for f in sorted_in[S.ORGANISMS] if f.predicate == "has_natural_enemy"]
    associate_facts = [f for f in sorted_in[S.ORGANISMS] if f.predicate != "has_natural_enemy"]

    known_shared = taxon.glance.get("shared") if (taxon and rank in RANKS) else None
    shared_data = shared(rank, name, known_shared, total_species=total_species) if known_shared else None
    descendant_groups = _descendant_group_subjects(rank, name) if rank in RANKS else []
    verified_shared_lists = defaultdict(list)
    verified_shared_traits = []
    shared_lists_by_section = defaultdict(list)
    shared_trait_items = []
    if shared_data:
        section_for_kind = {"hosts": S.HOSTS, "fungi": S.FUNGI, "enemies": S.ORGANISMS, "places": S.PLACES}
        for row in shared_data["lists"]:
            target_sec = section_for_kind.get(row["key"])
            if target_sec:
                verified_shared_lists[target_sec].extend(row["all"])
        group_shared_link = reverse("group_shared", args=[rank, name])
        for target, sex, region, part, aspect, state, n, of in shared_data.get("traits", ()):
            verified_shared_traits.append(SimpleNamespace(
                target=target, region=region, group=part, aspect=aspect, sex=sex, label=state,
                works=0, n=n, of=of, from_species=True,
                primary_source_url="", primary_source_label="",
                link=f"{group_shared_link}?{urlencode({'kind': 'traits', 'level': 'state', 'value': state, 'character': target, 'sex': sex})}",
            ))

        _verify_and_enrich_unanimous_shared(
            rank,
            name,
            list(real_member_sp.keys()),
            descendant_groups,
            shared_data,
            verified_shared_lists,
            verified_shared_traits,
        )

        # Deduplicate against direct facts on this higher taxon for the section dropdowns below Summary
        direct_partner_sources = {S.HOSTS: sorted_in[S.HOSTS], S.FUNGI: sorted_in[S.FUNGI], S.ORGANISMS: enemies_facts}
        direct_partner_names = {
            sec: {
                key
                for f in sec_facts
                for key in ((split_name(f.label)[0] or "").strip().casefold(), (f.label or "").strip().casefold())
                if key
            }
            for sec, sec_facts in direct_partner_sources.items()
        }
        direct_place_names = {
            key
            for f in sorted_in[S.PLACES]
            for key in ((f.group or "").strip().casefold(), (f.label or "").strip().casefold())
            if key
        }
        direct_trait_keys = {
            (f.target, f.sex or "", (f.label or "").strip().casefold())
            for f in sorted_in[S.TRAITS]
        }

        filtered_lists = []
        for row in shared_data["lists"]:
            target_sec = section_for_kind.get(row["key"])
            if not target_sec:
                continue
            existing = direct_place_names if target_sec == S.PLACES else direct_partner_names[target_sec]
            kept = [item for item in row["all"] if (item["name"] or "").strip().casefold() not in existing]
            if kept:
                shared_lists_by_section[target_sec].extend(kept)
                filtered_lists.append({**row, "all": kept, "most": []})
        shared_data["lists"] = filtered_lists

        kept_trait_keys = set()
        for t in verified_shared_traits:
            tkey = (t.target, t.sex or "", (t.label or "").strip().casefold())
            if tkey in direct_trait_keys:
                continue
            kept_trait_keys.add(tkey)
            shared_trait_items.append(t)
        if len(kept_trait_keys) != len(shared_data.get("traits", ())):
            shared_data["traits"] = [
                row for row in shared_data.get("traits", ())
                if (row[0], row[1] or "", (row[5] or "").strip().casefold()) in kept_trait_keys
            ]
            filtered_parts = []
            for part_name, items in shared_data["parts"]:
                kept_part_items = [
                    it for it in items
                    if (it["character"], it["sex"] or "", (it["name"] or "").strip().casefold()) in kept_trait_keys
                ]
                if kept_part_items:
                    filtered_parts.append((part_name, kept_part_items))
            shared_data["parts"] = filtered_parts

    lists = [
        {
            "key": key,
            "edit_section": key,
            "title": key.label,
            "facts": named(sorted_in[key]),
            "shared": shared_lists_by_section.get(key, []),
            "total": len(sorted_in[key]) + len(shared_lists_by_section.get(key, [])),
        }
        for key in (S.HOSTS, S.FUNGI)
    ] + [
        {
            "key": S.ORGANISMS,
            "edit_section": S.ORGANISMS,
            "title": S.ORGANISMS.label,
            "facts": named(enemies_facts),
            "shared": shared_lists_by_section.get(S.ORGANISMS, []),
            "total": len(enemies_facts) + len(shared_lists_by_section.get(S.ORGANISMS, [])),
        },
        {
            "key": "associates",
            "edit_section": S.ORGANISMS,
            "add_predicate": "has_associated_organism",
            "title": "Associated organisms",
            "facts": named(associate_facts),
            "shared": [],
            "total": len(associate_facts),
        },
    ]
    shared_places = shared_lists_by_section.get(S.PLACES, [])
    keys = list(KnowledgeKey.objects.filter(subject=subject).order_by("-complete", "-year", "title"))
    described = descriptions_about(subject)
    differ = conflicts(
        subject,
        facts,
        removed,
        member_species=member_sp,
        user=user,
        contradicted_fact_ids=both_ev_on_subject,
    )
    differ_fact_ids = set()
    for item in differ:
        if item.get("species_id"):
            continue
        for side in item.get("sides") or ():
            for df in side.get("facts") or ():
                if getattr(df, "pk", None):
                    differ_fact_ids.add(df.pk)
            if side.get("fact_id"):
                differ_fact_ids.add(side["fact_id"])
    if differ_fact_ids:
        for fact in facts:
            if fact.pk in differ_fact_ids:
                fact.contentious = True
    n_works = works_count(subject)
    if rank == "species" and name:
        publications_url = reverse("species_publications", args=[name])
    elif rank in RANKS and name:
        publications_url = reverse("group_publications", args=[rank, name])
    else:
        publications_url = ""
    from_group = []
    of_genus = {}
    dna = sorted(sorted_in[S.DNA], key=lambda f: (["has_sequences", "has_genome_assembly"].index(f.predicate)
                                                  if f.predicate != "has_reads_in" else 2, f.label))
    has_direct_body_len = any(
        f.predicate == "has_measurement"
        and " ".join((f.aspect or "").split()).strip().lower() in ("", "length", "body length")
        for f in sorted_in[S.SIZE]
    )
    member_size_summary = (
        _unanimous_member_size_summary(list(real_member_sp.keys()), descendant_groups)
        if rank in RANKS and real_member_sp and not has_direct_body_len
        else None
    )
    size_meds = size_medians(
        sorted_in[S.SIZE],
        taxon=taxon,
        rank=rank if rank in RANKS else None,
        member_subjects=list(member_sp.keys()),
        member_size_summary=member_size_summary,
    )
    rendered_traits = traits(sorted_in[S.TRAITS] + shared_trait_items)
    glossary = morph_glossary(rendered_traits) if rendered_traits else None
    has_aggregates = bool(any(shared_lists_by_section.values()) or shared_trait_items or size_meds or differ)

    jump = [
        ("hosts", "Host plants", len(sorted_in[S.HOSTS]) + len(shared_lists_by_section[S.HOSTS])),
        ("fungi", "Fungi", len(sorted_in[S.FUNGI]) + len(shared_lists_by_section[S.FUNGI])),
        ("organisms", "Pathogens, parasites and predators", len(enemies_facts) + len(shared_lists_by_section[S.ORGANISMS])),
        ("associates", "Associated organisms", len(associate_facts)),
        ("places", "Distribution", len(sorted_in[S.PLACES]) + len(shared_places)),
        ("size", "Size", len(sorted_in[S.SIZE]) or len(size_meds)),
        ("traits", "Morphology", len(sorted_in[S.TRAITS]) + len(shared_trait_items)),
        ("differ", "Sources differ", len(differ)),
        ("keys", "Keys", len(keys)),
        ("described", "Descriptions", len(described)),
        ("dna", "Genetic resources", len(dna)),
        ("works", "Publications", n_works),
    ]
    gaps = [title for key, title, has in (
        ("hosts", "host plants", sorted_in[S.HOSTS] or shared_lists_by_section[S.HOSTS]),
        ("fungi", "fungi", sorted_in[S.FUNGI] or shared_lists_by_section[S.FUNGI]),
        ("organisms", "Pathogens, parasites and predators", enemies_facts or shared_lists_by_section[S.ORGANISMS]),
        ("associates", "Associated organisms", associate_facts),
        ("places", "distribution", sorted_in[S.PLACES] or shared_places),
        ("size", "size", sorted_in[S.SIZE] or size_meds),
        ("traits", "morphology", sorted_in[S.TRAITS] or shared_trait_items),
        ("keys", "identification keys", keys),
        ("dna", "Genetic resources", sorted_in[S.DNA])) if not has]
    validatable_edit_sections = editable_sections(user) if editing else set()
    allowed_edit_sections = scoped_access.editable_sections_for_subject(user, subject) if editing else set()
    can_add_any = bool(allowed_edit_sections & {one.section for one in ADDABLE})
    # Exclude any item that is directly contested on the higher taxon itself from Summary's unanimous fallback
    summary_shared_lists = verified_shared_lists
    summary_shared_traits = verified_shared_traits
    if rank in RANKS and (verified_shared_lists or verified_shared_traits):
        parent_contested_names = defaultdict(set)
        parent_contested_traits = set()
        for f in facts:
            if not (f.contentious or f.disputed or f.against or f.question or (f.game_signal or {}).get("status") == "contested"):
                continue
            if f.section in (S.HOSTS, S.FUNGI, S.ORGANISMS):
                for key in ((split_name(f.label)[0] or "").strip().casefold(), (f.label or "").strip().casefold(), (f.group or "").strip().casefold()):
                    if key:
                        parent_contested_names[f.section].add(key)
            elif f.section == S.PLACES:
                cont = "Ocean islands" if f.region == OCEAN else f.region
                for key in ((f.group or "").strip().casefold(), (f.label or "").strip().casefold(), (cont or "").strip().casefold()):
                    if key:
                        parent_contested_names[S.PLACES].add(key)
            elif f.section == S.TRAITS and f.predicate == TRAIT:
                parent_contested_traits.add((f.target, f.sex or ""))
        if parent_contested_names:
            summary_shared_lists = {
                sec: [
                    it for it in items
                    if (it.get("name") or "").strip().casefold() not in parent_contested_names.get(sec, ())
                ]
                for sec, items in verified_shared_lists.items()
            }
        if parent_contested_traits:
            summary_shared_traits = [
                t for t in verified_shared_traits
                if (t.target, t.sex or "") not in parent_contested_traits
            ]
    facts_by_id = {f.pk: f for f in facts}
    return {
        "release": loaded, "subject": subject, "n_facts": len(facts), "has_aggregates": has_aggregates,
        "jump": [j for j in jump if j[2]],
        "glance": glance(
            taxon,
            None if rank == "species" else rank,
            facts_by_id=facts_by_id,
            facts_by_section=sorted_in,
            shared_lists=summary_shared_lists,
            shared_traits=summary_shared_traits,
            member_size_summary=member_size_summary,
        ),
        "shared": shared_data,
        "lists": [one for one in lists if one["facts"] or one["shared"]],
        "places": places(sorted_in[S.PLACES]), "shared_places": shared_places,
        "n_places": len(sorted_in[S.PLACES]), "n_places_total": len(sorted_in[S.PLACES]) + len(shared_places),
        "size": sorted_in[S.SIZE], "size_medians": size_meds,
        "traits": rendered_traits, "n_from_group": len(from_group), "n_shared_traits": len(shared_trait_items),
        "n_traits": len(sorted_in[S.TRAITS]), "n_traits_total": len(sorted_in[S.TRAITS]) + len(shared_trait_items),
        "morph_glossary": glossary, "hints": list(of_genus.values()),
        "dna": dna, "keys": keys, "described": described,
        "n_works": n_works, "publications_url": publications_url, "conflicts": differ, "gaps": gaps, "shown": SHOWN,
        "n_voted": n_voted, "opened": opened(subject), "editing": editing, "n_waiting": waiting(subject),
        "editable_sections": allowed_edit_sections, "validatable_sections": validatable_edit_sections, "can_add_any": can_add_any,
    }


def children(rank, name):
    """A card for each taxon one step down: what it is called, what it looks like and the main things known about it."""
    below = BELOW[rank]
    taxa = Taxon.objects.filter(**{rank: name})
    if below == "species":
        rows = [(t.scientific_name, t.valid_species_id, species_subject(t.valid_species_id),
                 taxon_links.species_browser_url(t.valid_species_id),
                 " ".join(filter(None, (t.scientific_name_authority, t.authority, t.authority_year, t.original_genus))))
                for t in taxa if t.scientific_name]
    else:
        rows = [(f"{n} sp. {UNNAMED}" if placeholder(below, n, name) else n, n, f"{below}:{n}", reverse("group_page", args=[below, n]), "")
                for n in taxa.exclude(**{f"{below}__isnull": True}).exclude(**{below: ""}).order_by(below)
                .values_list(below, flat=True).distinct()]
    known = KnowledgeTaxon.objects.in_bulk([subject for _, _, subject, _, _ in rows])
    thumbs = _thumbs(rank, name)
    cards = []
    for title, key, subject, link, extra_find in rows:
        taxon = known.get(subject)
        about = taxon.glance if taxon else {}
        hosts = about.get("hosts") or about.get("collected") or {}
        fungi = about.get("fungi") or {}
        enemies = about.get("enemies") or {}
        thumb, full = thumbs.get(key, ("", ""))
        cards.append({
            "name": title, "raw_name": key, "rank": below, "species_id": key if below == "species" else "",
            "link": link, "thumb": thumb, "full": full,
            "has_photo": bool(thumb or full), "species": about.get("species", 0),
            "length": _length(taxon, None if below == "species" else below) if taxon else "",
            "hosts": [one for one, _ in hosts.get("top", [])[:2 if below == "species" else 3]],
            "continents": about.get("continents", []),
            # what the box above the cards searches in
            "find": " ".join(filter(None, [
                title, extra_find,
                *hosts.get("genera", []),
                *(one for one, _ in hosts.get("top", [])),
                *(one for one, _ in fungi.get("top", [])),
                *(one for one, _ in enemies.get("top", [])),
                *(f"{part} {' '.join(states)}" for part, states in about.get("looks", [])),
                *about.get("continents", []),
                *(one[1] for one in about.get("countries", {}).values() if one[2] != "few"),
            ])).lower(),
        })
    return sorted(cards, key=lambda c: (not c["has_photo"], UNNAMED in c["name"], c["name"]))


def beside(rank, name, taxon):
    """(the one before, the one after) in the same group, each {"name", "link"} or None: to leaf through a genus.
    The undetermined ones are passed over."""
    if rank == "species":
        rows = [(n, taxon_links.species_browser_url(i)) for i, n in Taxon.objects.filter(genus=taxon.genus).order_by("scientific_name")
                .values_list("valid_species_id", "scientific_name") if n and UNNAMED not in n]
        name = taxon.scientific_name
    else:
        above = ABOVE.get(rank)
        same = Taxon.objects.filter(**{above: getattr(taxon, above)}) if above else Taxon.objects.all()
        rows = [(n, reverse("group_page", args=[rank, n])) for n in
                same.exclude(**{f"{rank}__isnull": True}).exclude(**{rank: ""}).order_by(rank).values_list(rank, flat=True).distinct()
                if not placeholder(rank, n, above and getattr(taxon, above))]
    at = next((i for i, (n, _) in enumerate(rows) if n == name), None)
    if at is None:
        return None, None
    around = [rows[i] if 0 <= i < len(rows) else None for i in (at - 1, at + 1)]
    return tuple({"name": one[0], "link": one[1]} if one else None for one in around)


def find(query):
    """Suggestions for the search box: groups, then species, then old names. [{"name", "link", "note", "italic"}]"""
    query = " ".join(query.split())
    if len(query) < 2:
        return []
    out = []
    for rank in RANKS:
        names = Taxon.objects.filter(**{f"{rank}__istartswith": query}).order_by(rank).values_list(rank, flat=True).distinct()
        out += [{"name": n, "link": reverse("group_page", args=[rank, n]), "note": rank, "italic": rank == "genus"}
                for n in names[:FOUND]]
    out.sort(key=lambda one: (one["name"].lower() != query.lower(), one["name"]))
    species = Taxon.objects.filter(scientific_name__icontains=query).values_list("valid_species_id", "scientific_name")

    def fit(row):   # "typo": names that start with it, then species names that do, then the rest
        name = row[1].lower()
        return not name.startswith(query.lower()), f" {query.lower()}" not in name, name

    seen = set()
    for species_id, name in sorted(species, key=fit):
        seen.add(species_id)
        out.append({"name": name, "link": taxon_links.species_browser_url(species_id), "note": "", "italic": True})
        if len(out) >= FOUND:
            return out[:FOUND]
    old = (Synonym.objects.filter(described_scientific_name__icontains=query, taxon__isnull=False)
           .exclude(taxon__valid_species_id__in=seen).order_by("described_scientific_name")
           .values_list("described_scientific_name", "taxon__valid_species_id", "taxon__scientific_name")[:FOUND])
    out += [{"name": new, "link": taxon_links.species_browser_url(species_id), "note": f"described as {name}", "italic": True}
            for name, species_id, new in old]
    return out[:FOUND]


_FACT_REASON = {
    S.HOSTS: "Host",
    S.FUNGI: "Fungus",
    S.ORGANISMS: "Associate",
    S.PLACES: "Distribution",
    S.SIZE: "Size",
    S.TRAITS: "Morphology",
    S.DNA: "Genetic resource",
}


_TOKEN_STRIP = ",;()[]\"'"


def _clip(text, max_len=96):
    text = " ".join((text or "").split())
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + "…"
    return text


def _search_tokens(query):
    """Split a cleaned search query into up to 5 tokens, stripping outer punctuation like commas/parens."""
    tokens = [raw.strip(_TOKEN_STRIP) for raw in query.split()]
    tokens = [t for t in tokens if t]
    return tokens[:5] if tokens else [query]


def _all_tokens_q(tokens, per_token_q):
    q = per_token_q(tokens[0])
    for tok in tokens[1:]:
        q &= per_token_q(tok)
    return q


def _year_int(tok):
    if len(tok) == 4 and tok.isdigit():
        val = int(tok)
        if 1500 <= val <= 2200:
            return val
    return None


def _all_in(tokens_low, *parts):
    hay = " ".join(p for p in parts if p).lower()
    return bool(hay) and all(tok in hay for tok in tokens_low)


def _format_authority(full_authority, author, year):
    base = (full_authority or author or "").strip()
    yr = (year or "").strip()
    if yr and yr in base:
        return base
    return ", ".join(filter(None, (base, yr)))


def _fact_snippet(section, label, group, aspect, region, statement):
    prefix = _FACT_REASON.get(section, "Fact")
    if section == S.TRAITS:
        detail = " ".join(part for part in (group, aspect) if part)
        text = f"{detail}: {label}" if detail else label
    elif section == S.PLACES and group and group.lower() != (label or "").lower():
        text = f"{label}, {group}"
    elif label:
        text = label
    else:
        text = statement or ""
    text = _clip(text)
    return f"{prefix}: {text}" if text else prefix


def _bulk_resolve_subjects(subjects):
    """Bulk-resolve a collection of subject strings ('species:ID' / 'genus:Name') to Taxon hierarchy lookups (0 N+1)."""
    sp_ids = set()
    group_names = defaultdict(set)
    for subject in subjects:
        r_kind, _, r_val = subject.partition(":")
        if r_kind == "species" and r_val:
            sp_ids.add(r_val)
        elif r_kind in RANKS and r_val:
            group_names[r_kind].add(r_val)

    sp_lookup = {}
    if sp_ids:
        for sid, sci, sf, tr, gn in Taxon.objects.filter(valid_species_id__in=sp_ids).values_list(
            "valid_species_id", "scientific_name", "subfamily", "tribe", "genus"
        ):
            sp_lookup[sid] = (sci, sf or "", tr or "", gn or "")

    group_lookup = {}
    for g_rank, names_set in group_names.items():
        for sf, tr, gn in (
            Taxon.objects.filter(**{f"{g_rank}__in": names_set})
            .values_list("subfamily", "tribe", "genus")
            .distinct()
        ):
            val = {"subfamily": sf, "tribe": tr, "genus": gn}[g_rank]
            if val:
                group_lookup.setdefault(
                    (g_rank, val),
                    (sf or "", tr or "" if g_rank != "subfamily" else "", gn or "" if g_rank == "genus" else ""),
                )
    return sp_lookup, group_lookup


def search_all(query, limit=40, flagged_only=False, contentious_only=False):
    """
    Unified full-text search across Taxon ranks/names/authority, Synonyms (names & authority), and all loaded
    knowledge-graph text tables (facts including live accepted edits, descriptions, identification keys,
    conflicts, and publication sources/DOIs). Uses the precomputed versioned search index for fast responses,
    falling back cleanly to live DB queries for ``flagged_only``/``contentious_only`` or if the index is unavailable.
    """
    from . import taxonomy_cache
    return taxonomy_cache.search_all_fast(
        query,
        limit=limit,
        flagged_only=flagged_only,
        contentious_only=contentious_only,
    )


def _search_all_db(query, limit=40, flagged_only=False, contentious_only=False):
    """
    Live database fallback for unified full-text search (used for ``flagged_only=True``,
    ``contentious_only=True``, or if the precomputed index is unavailable).
    Returns up to ``limit`` ranked dicts:
      {"rank", "name", "species_id", "subfamily", "tribe", "genus", "match_reason", "snippet"}.
    """
    query = " ".join((query or "").split())
    if query.lower() == "flagged":
        flagged_only = True
        query = ""
    elif query and not flagged_only:
        raw_tokens = _search_tokens(query)
        if len(raw_tokens) > 1 and any(t.lower() == "flagged" for t in raw_tokens):
            remaining = [t for t in raw_tokens if t.lower() != "flagged"]
            if remaining:
                flagged_only = True
                query = " ".join(remaining)

    def make_item(rank, name, species_id, subfamily, tribe, genus, match_reason, snippet):
        if not name:
            return None
        return {
            "rank": rank,
            "name": name,
            "species_id": species_id or "",
            "subfamily": subfamily or "",
            "tribe": tribe or "",
            "genus": genus or "",
            "match_reason": match_reason,
            "snippet": snippet,
        }

    # Empty query with flagged_only=True only (or literal "flagged"): list taxa with active flagged facts directly
    if flagged_only and not contentious_only and not query:
        flagged_facts = list(_flagged_facts_qs().distinct().order_by("-works", "label")[: limit * 2])
        if not flagged_facts:
            return []
        flagged_facts = put_on(flagged_facts, fact_id__in=[f.pk for f in flagged_facts])
        sp_lookup, group_lookup = _bulk_resolve_subjects([f.subject for f in flagged_facts])
        results, seen = [], set()
        for fact in flagged_facts:
            r_kind, _, r_val = fact.subject.partition(":")
            snippet = _fact_snippet(fact.section, fact.label, fact.group, fact.aspect, fact.region, fact.statement)
            item = None
            if r_kind == "species":
                info = sp_lookup.get(r_val)
                if info:
                    sci, sf, tr, gn = info
                    item = make_item("species", sci, r_val, sf, tr, gn, "Flagged", snippet)
            elif r_kind in RANKS:
                info = group_lookup.get((r_kind, r_val))
                if info:
                    sf, tr, gn = info
                    item = make_item(r_kind, r_val, "", sf, tr, gn, "Flagged", snippet)
            if item:
                key = (item["rank"], item["species_id"] if item["rank"] == "species" else item["name"])
                if key not in seen:
                    seen.add(key)
                    results.append(item)
                    if len(results) >= limit:
                        break
        return results

    # Empty query with contentious_only=True (alone or combined with flagged_only=True): list matching taxa directly
    if contentious_only and not query:
        matching_subjects = contentious_subjects()
        if flagged_only:
            matching_subjects &= flagged_subjects()
        if not matching_subjects:
            return []
        ordered_subjects = sorted(matching_subjects)
        sp_lookup, group_lookup = _bulk_resolve_subjects(ordered_subjects)
        reason_label = "Flagged & contentious" if flagged_only else "Sources differ"
        results, seen = [], set()
        for subj in ordered_subjects:
            r_kind, _, r_val = subj.partition(":")
            item = None
            if r_kind == "species":
                info = sp_lookup.get(r_val)
                if info:
                    sci, sf, tr, gn = info
                    crumbs = " › ".join(p for p in (sf, tr, gn) if p)
                    item = make_item("species", sci, r_val, sf, tr, gn, reason_label, crumbs or "Sources differ")
            elif r_kind in RANKS:
                info = group_lookup.get((r_kind, r_val))
                if info:
                    sf, tr, gn = info
                    crumbs = " › ".join(p for p in (sf, tr) if p and p != r_val)
                    item = make_item(r_kind, r_val, "", sf, tr, gn, reason_label, crumbs or r_kind.capitalize())
            if item:
                key = (item["rank"], item["species_id"] if item["rank"] == "species" else item["name"])
                if key not in seen:
                    seen.add(key)
                    results.append(item)
                    if len(results) >= limit:
                        break
        return results

    if len(query) < 2:
        return []

    allowed_subjects = None
    if flagged_only:
        allowed_subjects = flagged_subjects()
    if contentious_only:
        c_subjs = contentious_subjects()
        allowed_subjects = c_subjs if allowed_subjects is None else (allowed_subjects & c_subjs)
    if allowed_subjects is not None and not allowed_subjects:
        return []
    allowed_species_ids = (
        {s.partition(":")[2] for s in allowed_subjects if s.startswith("species:")}
        if allowed_subjects is not None else None
    )

    q_low = query.lower()
    tokens = _search_tokens(query)
    tokens_low = [t.lower() for t in tokens]
    results = []
    seen = set()

    def add_item(item):
        if not item:
            return False
        if allowed_subjects is not None:
            subj = species_subject(item["species_id"]) if item["rank"] == "species" else f"{item['rank']}:{item['name']}"
            if subj not in allowed_subjects:
                return False
        key = (item["rank"], item["species_id"] if item["rank"] == "species" else item["name"])
        if key in seen:
            return False
        seen.add(key)
        results.append(item)
        return True

    # 1. Higher taxa (subfamily, tribe, genus)
    higher_q = _all_tokens_q(
        tokens,
        lambda t: Q(subfamily__icontains=t) | Q(tribe__icontains=t) | Q(genus__icontains=t),
    )
    higher_rows = list(
        Taxon.objects.filter(higher_q).values_list("subfamily", "tribe", "genus").distinct()[:300]
    )
    higher_candidates = {}
    rank_order = {"subfamily": 0, "tribe": 1, "genus": 2}
    for sf, tr, gn in higher_rows:
        if sf and _all_in(tokens_low, sf):
            higher_candidates.setdefault(("subfamily", sf), (sf, "", ""))
        if tr and any(t in tr.lower() for t in tokens_low) and _all_in(tokens_low, sf, tr):
            higher_candidates.setdefault(("tribe", tr), (sf or "", tr, ""))
        if gn and any(t in gn.lower() for t in tokens_low) and _all_in(tokens_low, sf, tr, gn):
            higher_candidates.setdefault(("genus", gn), (sf or "", tr or "", gn))
    for (rank, name), (sf, tr, gn) in sorted(
        higher_candidates.items(),
        key=lambda kv: (kv[0][1].lower() != q_low, not kv[0][1].lower().startswith(q_low), rank_order[kv[0][0]], kv[0][1]),
    ):
        crumbs = " › ".join(p for p in (sf, tr) if p and p != name)
        add_item(make_item(rank, name, "", sf, tr, gn, rank.capitalize(), crumbs or rank.capitalize()))
        if len(results) >= limit:
            return results[:limit]

    # 2. Species (names, subtribe, subspecies, original_genus, accepted ID, and authority/year)
    sp_q = _all_tokens_q(
        tokens,
        lambda t: (
            Q(scientific_name__icontains=t)
            | Q(species__icontains=t)
            | Q(subspecies__icontains=t)
            | Q(subtribe__icontains=t)
            | Q(original_genus__icontains=t)
            | Q(scientific_name_authority__icontains=t)
            | Q(authority__icontains=t)
            | Q(authority_year__icontains=t)
            | Q(valid_species_id__iexact=t)
            | (Q(subfamily__icontains=t) | Q(tribe__icontains=t) | Q(genus__icontains=t) if allowed_subjects is not None else Q())
        ),
    )
    sp_qs = Taxon.objects.filter(sp_q)
    if allowed_species_ids is not None:
        sp_qs = sp_qs.filter(valid_species_id__in=allowed_species_ids)
    sp_rows = list(
        sp_qs.values_list(
            "valid_species_id", "scientific_name", "subfamily", "tribe", "subtribe",
            "genus", "species", "subspecies", "original_genus",
            "scientific_name_authority", "authority", "authority_year",
        )[:120]
    )

    direct_species = []
    authority_bucket = []

    def sp_sort(row):
        sci = (row[1] or "").lower()
        name_hit = _all_in(tokens_low, sci)
        return (not name_hit, not sci.startswith(q_low), f" {q_low}" not in sci, sci)

    for sid, sci, sf, tr, subtr, gn, sp_ep, subsp, orig, sci_auth, auth, auth_yr in sorted(sp_rows, key=sp_sort):
        if not sci:
            continue
        auth_line = _format_authority(sci_auth, auth, auth_yr)
        if _all_in(tokens_low, sci, sp_ep, subsp):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Species", " › ".join(p for p in (sf, tr, gn) if p)))
        elif sid and sid.lower() == q_low:
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Accepted ID", f"ID: {sid}"))
        elif subtr and _all_in(tokens_low, subtr):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Subtribe", f"Subtribe: {subtr}"))
        elif orig and _all_in(tokens_low, orig):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Original genus", f"Original genus: {orig}"))
        elif auth_line and _all_in(tokens_low, auth_line):
            authority_bucket.append(make_item("species", sci, sid, sf, tr, gn, "Authority", f"Authority: {auth_line}"))
        elif auth_line and any(t in auth_line.lower() for t in tokens_low):
            # Multi-token match spanning both name and authority (e.g. "Ips Linnaeus")
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Authority", f"Authority: {auth_line}"))
        elif orig and any(t in orig.lower() for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Original genus", f"Original genus: {orig}"))
        elif subtr and any(t in subtr.lower() for t in tokens_low):
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Subtribe", f"Subtribe: {subtr}"))
        else:
            direct_species.append(make_item("species", sci, sid, sf, tr, gn, "Species", " › ".join(p for p in (sf, tr, gn) if p)))

    for item in direct_species:
        add_item(item)
        if len(results) >= limit:
            return results[:limit]

    # 3. Synonyms (described names, synonym ranks, and synonym authority/year)
    syn_q = _all_tokens_q(
        tokens,
        lambda t: (
            Q(described_scientific_name__icontains=t)
            | Q(described_scientific_name_authority__icontains=t)
            | Q(authority__icontains=t)
            | Q(year__icontains=t)
            | Q(genus__icontains=t)
            | Q(species__icontains=t)
            | Q(subspecies__icontains=t)
            | Q(name_id__iexact=t)
        ),
    )
    syn_qs = Synonym.objects.filter(syn_q, taxon__isnull=False)
    if allowed_species_ids is not None:
        syn_qs = syn_qs.filter(taxon__valid_species_id__in=allowed_species_ids)
    syn_rows = list(
        syn_qs.select_related("taxon")
        .order_by("described_scientific_name")
        .values_list(
            "described_scientific_name", "described_scientific_name_authority", "authority", "year",
            "taxon__valid_species_id", "taxon__scientific_name",
            "taxon__subfamily", "taxon__tribe", "taxon__genus",
        )[:60]
    )
    syn_bucket = []
    for syn_name, syn_sci_auth, syn_auth, syn_year, sid, sci, sf, tr, gn in syn_rows:
        auth_line = _format_authority(syn_sci_auth, syn_auth, syn_year)
        only_auth = bool(auth_line) and not any(t in (syn_name or "").lower() for t in tokens_low) and _all_in(tokens_low, auth_line)
        reason = "Synonym authority" if only_auth else "Synonym"
        snippet = f"Described as {syn_name}" + (f" ({auth_line})" if auth_line else "")
        syn_bucket.append(make_item("species", sci, sid, sf, tr, gn, reason, _clip(snippet, 110)))

    # 4. Knowledge graph text tables (facts + live edits, descriptions, keys, conflicts, publications/DOIs)
    fact_bucket = []
    desc_bucket = []
    key_bucket = []
    conflict_bucket = []
    pub_bucket = []

    if release() is not None:
        removed_subq = KnowledgeEdit.objects.filter(
            fact=OuterRef("pk"), kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.ACCEPTED
        )
        subj_filter = {"subject__in": allowed_subjects} if allowed_subjects is not None else {}
        fact_q = _all_tokens_q(
            tokens,
            lambda t: (
                Q(label__icontains=t)
                | Q(group__icontains=t)
                | Q(aspect__icontains=t)
                | Q(region__icontains=t)
                | Q(statement__icontains=t)
                | Q(sex__icontains=t)
                | Q(target__icontains=t)
            ),
        )
        matched_facts = list(
            KnowledgeFact.objects.filter(~Exists(removed_subq), in_release=True, **subj_filter)
            .filter(fact_q)
            .order_by("-works", "label")[:80]
        )
        # Include facts whose accepted editor correction (KnowledgeEdit.after) matches the query
        edit_q = _all_tokens_q(tokens, lambda t: Q(after_text__icontains=t))
        edited_ids = list(
            KnowledgeEdit.objects.filter(
                kind=KnowledgeEdit.Kind.CORRECT,
                status=KnowledgeEdit.Status.ACCEPTED,
                fact__in_release=True,
                **subj_filter,
            )
            .annotate(after_text=Cast("after", TextField()))
            .filter(edit_q)
            .values_list("fact_id", flat=True)
            .distinct()[:40]
        )
        have_pks = {f.pk for f in matched_facts}
        missing_pks = [pk for pk in edited_ids if pk and pk not in have_pks]
        if missing_pks:
            matched_facts.extend(
                KnowledgeFact.objects.filter(~Exists(removed_subq), pk__in=missing_pks, in_release=True, **subj_filter)
            )
        if matched_facts:
            matched_facts = put_on(matched_facts, fact_id__in=[f.pk for f in matched_facts])
            matched_facts = [
                f for f in matched_facts
                if _all_in(tokens_low, f.label, f.group, f.aspect, f.region, f.statement, f.sex, f.target)
            ]

        def _desc_tok_q(t):
            q = Q(citation__icontains=t)
            y = _year_int(t)
            return q | Q(year=y) if y is not None else q

        desc_rows = list(
            KnowledgeDescription.objects.filter(_all_tokens_q(tokens, _desc_tok_q), **subj_filter)
            .order_by("-original", "-year")
            .values_list("subject", "citation", "year")[:40]
        )

        def _key_tok_q(t):
            q = Q(title__icontains=t) | Q(citation__icontains=t)
            y = _year_int(t)
            return q | Q(year=y) if y is not None else q

        key_rows = list(
            KnowledgeKey.objects.filter(_all_tokens_q(tokens, _key_tok_q), **subj_filter)
            .order_by("-complete", "-year", "title")
            .values_list("subject", "title", "citation", "year")[:40]
        )

        conflict_q = _all_tokens_q(
            tokens,
            lambda t: Q(topic__icontains=t) | Q(side_a__icontains=t) | Q(side_b__icontains=t),
        )
        conflict_rows = list(
            KnowledgeConflict.objects.filter(conflict_q, **subj_filter)
            .values_list("subject", "topic", "side_a", "side_b")[:30]
        )

        def _src_tok_q(t):
            q = Q(citation__icontains=t) | Q(doi__icontains=t)
            y = _year_int(t)
            return q | Q(year=y) if y is not None else q

        src_rows = list(
            KnowledgeSource.objects.filter(_all_tokens_q(tokens, _src_tok_q))
            .values_list("source_id", "citation", "doi", "year")[:50]
        )
        src_map = {sid: (cit, doi, yr) for sid, cit, doi, yr in src_rows}
        ev_rows = []
        if src_map:
            removed_ev_subq = KnowledgeEdit.objects.filter(
                fact=OuterRef("fact_id"), kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.ACCEPTED
            )
            ev_subj = {"fact__subject__in": allowed_subjects} if allowed_subjects is not None else {}
            ev_rows = list(
                KnowledgeEvidence.objects.filter(
                    ~Exists(removed_ev_subq),
                    source_id__in=src_map,
                    fact__in_release=True,
                    **ev_subj,
                )
                .values_list("fact__subject", "source_id")
                .distinct()[:80]
            )

        # Resolve all matched subjects to Taxon hierarchy in bulk (0 N+1 queries)
        all_subjects = (
            [f.subject for f in matched_facts]
            + [r[0] for r in desc_rows]
            + [r[0] for r in key_rows]
            + [r[0] for r in conflict_rows]
            + [r[0] for r in ev_rows]
        )
        sp_lookup, group_lookup = _bulk_resolve_subjects(all_subjects)

        def resolve_subject(subject, reason, snippet):
            r_kind, _, r_val = subject.partition(":")
            if r_kind == "species":
                info = sp_lookup.get(r_val)
                if info:
                    sci, sf, tr, gn = info
                    return make_item("species", sci, r_val, sf, tr, gn, reason, snippet)
            elif r_kind in RANKS:
                info = group_lookup.get((r_kind, r_val))
                if info:
                    sf, tr, gn = info
                    return make_item(r_kind, r_val, "", sf, tr, gn, reason, snippet)
            return None

        for fact in matched_facts:
            reason = _FACT_REASON.get(fact.section, "Fact")
            snippet = _fact_snippet(fact.section, fact.label, fact.group, fact.aspect, fact.region, fact.statement)
            item = resolve_subject(fact.subject, reason, snippet)
            if item:
                fact_bucket.append(item)

        for subject, citation, year in desc_rows:
            snip = _clip(citation or str(year or ""))
            item = resolve_subject(subject, "Description", f"Described in: {snip}")
            if item:
                desc_bucket.append(item)

        for subject, title, citation, year in key_rows:
            if title and citation and not _all_in(tokens_low, title):
                text = f"{title} ({citation})"
            else:
                text = title or citation or str(year or "")
            item = resolve_subject(subject, "Key", f"Key: {_clip(text)}")
            if item:
                key_bucket.append(item)

        for subject, topic, side_a, side_b in conflict_rows:
            sides = " vs ".join(p for p in (side_a, side_b) if p)
            text = f"{topic}: {sides}" if (topic and sides) else (topic or sides)
            item = resolve_subject(subject, "Sources differ", _clip(text))
            if item:
                conflict_bucket.append(item)

        for subject, source_id in ev_rows:
            cit, doi, yr = src_map.get(source_id, ("", "", None))
            if doi and any(t in doi.lower() for t in tokens_low) and doi not in (cit or ""):
                text = f"{cit} ({doi})" if cit else doi
            else:
                text = cit or doi or str(yr or "")
            item = resolve_subject(subject, "Publication", f"Publication: {_clip(text)}")
            if item:
                pub_bucket.append(item)

    # Balanced merge across secondary buckets so one large category (e.g. Authority) never starves Synonyms or KG hits
    active_buckets = [
        b for b in (authority_bucket, syn_bucket, fact_bucket, desc_bucket, key_bucket, conflict_bucket, pub_bucket) if b
    ]
    if active_buckets and len(results) < limit:
        remaining = limit - len(results)
        share = max(4, remaining // len(active_buckets))
        leftovers = []
        for bucket in active_buckets:
            added = 0
            for idx, item in enumerate(bucket):
                if added >= share or len(results) >= limit:
                    leftovers.extend(bucket[idx:])
                    break
                if add_item(item):
                    added += 1
        for item in leftovers:
            if len(results) >= limit:
                break
            add_item(item)

    return results[:limit]
