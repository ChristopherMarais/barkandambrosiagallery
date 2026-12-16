"""
What the species and group pages show: the facts about one taxon, sorted into sections.

The tables are described in knowledge_models.py. Without a loaded release everything here is empty and the pages show
the names and the images only.
"""
import math
from collections import defaultdict
from types import SimpleNamespace

from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Subquery, TextField, Value, When
from django.db.models.functions import Cast, Coalesce
from django.urls import reverse
from django.utils.http import urlencode

from . import image_previews
from .fact_game_models import FactGameAnswer
from .knowledge_edits import LIVE, facts_of, put_on, waiting
from .knowledge_glance import LOOKS, split_name
from .knowledge_load import INTERCEPTED, RANKS, REGULATED, link as safe_link
from .knowledge_models import (KnowledgeConflict, KnowledgeDescription, KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeKey,
                               KnowledgeRelease, KnowledgeSource, KnowledgeTaxon, KnowledgeVote)
from .knowledge_people import add_votes, editable_sections, opened
from .knowledge_shared import KINDS, TRAIT, place_steps, steps
from .knowledge_words import ADDABLE
from .models import Beetles, ImageAsset, Synonym, Taxon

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
SHARED = (("hosts", "Host plants"), ("fungi", "Fungi"), ("enemies", "Enemies"), ("places", "Lives in"))
# What a species' page says about its genus where the species has no record: section -> (in "shared", relation)
HINTS = {S.HOSTS: ("hosts", "has_host"), S.FUNGI: ("fungi", "has_fungal_associate"), S.ORGANISMS: ("enemies", "has_natural_enemy"),
         S.PLACES: ("places", "occurs_in")}
SHARING_SHOWN = 200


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
    return sorted(facts, key=lambda f: (-f.works, f.label))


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
    """[(body part, [(character, [facts])])], head to tail; inside a part the best supported character first, and what the
    species has from its genus last."""
    parts = defaultdict(lambda: defaultdict(list))
    for fact in facts:
        parts[(body_order(fact.region), fact.group)][fact.aspect].append(fact)
    out = []
    for (_, part), characters in sorted(parts.items(), key=lambda kv: (kv[0][0], -sum(map(len, kv[1].values())))):
        ordered = sorted(characters.items(), key=lambda kv: (all(hasattr(f, "of") for f in kv[1]), -max(f.works for f in kv[1]), kv[0]))
        out.append((part, [(aspect, by_support(some)) for aspect, some in ordered]))
    return out


def conflicts(subject, facts, removed=frozenset()):
    """Where two sources differ, with the facts on each side (the ones on this page). An editor settles one by removing the
    facts of one side, or by correcting them: so that both say the same, or at all when it is about a size or "native"."""
    here = {f.fact_id: f for f in facts}
    out = []
    for conflict in KnowledgeConflict.objects.filter(subject=subject):
        sides = [{"says": says, "facts": [here[i] for i in ids if i in here], "gone": ids and removed.issuperset(ids)}
                 for says, ids in ((conflict.side_a, conflict.facts_a), (conflict.side_b, conflict.facts_b))]
        settled = sides[0]["gone"] or sides[1]["gone"]
        for side in sides:
            if any(f.edited for f in side["facts"]):
                side["says"] = side["facts"][0].label
                settled = settled or conflict.kind != "different character state"
        settled = settled or sides[0]["says"] == sides[1]["says"]
        if sides[0]["says"] and sides[1]["says"] and not settled:
            out.append({"topic": conflict.topic, "kind": conflict.kind, "sides": sides})
    # A plant one source calls a host and another says is not
    hosts = {f.target: f for f in facts if f.predicate == "has_host"}
    for fact in facts:
        if fact.predicate == "not_a_host" and fact.target in hosts:
            out.append({"topic": split_name(fact.label)[0] or fact.label, "kind": "host", "sides": [
                {"says": "a host", "facts": [hosts[fact.target]]}, {"says": "not a host", "facts": [fact]}]})
    return sorted(out, key=lambda c: (c["kind"] == "different character state", c["topic"]))


def works_about(subject):
    """(the publications behind most of this taxon's facts, how many there are in all). Databases are not listed."""
    found = (KnowledgeEvidence.objects.filter(fact__subject=subject, fact__in_release=True, source__kind__in=("paper", "abstract"))
             .values(citation=F("source__citation"), link=F("source__url"), doi=F("source__doi"), published=F("source__year"))
             .annotate(facts=Count("fact", distinct=True)).order_by("-facts", "-published", "citation"))
    results = list(found[:WORKS_LISTED])
    for row in results:
        row["link"] = safe_link((row.get("link") or "").strip()) or _safe_doi_url(row.get("doi") or "")
    total = len(results) if len(results) < WORKS_LISTED else found.count()
    return results, total


def _thumb(name):
    return ImageAsset._meta.get_field("thumb_small").storage.url(name) if name else ""


def _full(file, sha256, asset_id=None):
    """Web-sized (~720px WebP) preview for Taxonomy Browser cards and species pages."""
    if not file or not asset_id:
        return ""
    return image_previews.preview_url_for(asset_id, file, sha256)


PHOTO_PRIORITY_ORDER = ("pref_validated", "pref_not_single", "pref_is_label", "pref_not_dorsal", "beetles", "id")


def photo_priority_qs(qs):
    """
    Annotate a Beetles queryset with representative example-image priority fields (0 N+1 queries):
      1. Validated (image_asset__is_validated=True)
      2. Single beetle (beetles == 1 AND image_asset__image_has_multiple_individuals != True)
      3. Not a label (aspect does not contain "label", case-insensitive)
      4. Dorsal / top-down view (aspect contains "dorsal", case-insensitive)
    """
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
    rows = qs.order_by("pref_no_thumb", *PHOTO_PRIORITY_ORDER).values_list(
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
    order = (first, "pref_no_thumb", *PHOTO_PRIORITY_ORDER)
    return {
        one: (_thumb(thumb), _full(file, sha256, asset_id))
        for one, asset_id, thumb, file, sha256 in found.order_by(*order).distinct(first)
        .values_list(key, "image_asset_id", "image_asset__thumb_small", "image_asset__image_file", "image_asset__image_sha256")
    }


def subfamily_thumbs():
    """{subfamily: (its best photo small, and whole)} using the representative-photo priority."""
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
    order = ("taxon__subfamily", "pref_no_thumb", *PHOTO_PRIORITY_ORDER)
    return {
        sf: (_thumb(thumb), _full(file, sha256, asset_id))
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


def glance(taxon, rank=None, *, facts_by_id=None, facts_by_section=None):
    """KnowledgeTaxon.glance, ready for includes/taxon_glance.html."""
    if taxon is None:
        return {}
    known = taxon.glance
    facts_by_id = facts_by_id or {}
    facts_by_section = facts_by_section or {}
    lists = []
    for key, title, section in (("hosts", "Host plants", "hosts"), ("collected", "Collected on", "hosts"),
                                ("fungi", "Fungi", "fungi"), ("enemies", "Enemies", "organisms")):
        if key not in known or key == "collected" and "hosts" in known:
            continue
        top = []
        for name, more in known[key]["top"]:
            if rank:
                top.append({"name": name, "italic": bool(split_name(name)[0]), "species": more})
            else:
                entry = {"name": name, "italic": bool(split_name(name)[0]), "fact": more}
                fact = facts_by_id.get(more)
                if fact is not None:
                    entry["works"] = fact.works
                    entry["source_url"] = getattr(fact, "primary_source_url", "")
                    entry["source_label"] = getattr(fact, "primary_source_label", "")
                    entry["question"] = getattr(fact, "question", 0)
                top.append(entry)
        lists.append({"title": title, "section": section, "top": top, "more": known[key]["n"] - len(top)})

    # Structured appearance rows with clickable facts + primary source links where available
    part_by_char = dict(LOOKS)
    trait_lookup = {}
    for f in facts_by_section.get(S.TRAITS, ()):
        part = part_by_char.get(f.target)
        if not part:
            continue
        k = (part, f.label)
        prev = trait_lookup.get(k)
        if prev is None or (f.works, not f.sex) > (prev.works, not prev.sex):
            trait_lookup[k] = f
    looks_items = []
    for part, states in known.get("looks", []):
        rendered_states = []
        for st in states:
            f = trait_lookup.get((part, st))
            rendered_states.append({
                "label": st,
                "fact_id": f.fact_id if f is not None else "",
                "works": f.works if f is not None else 0,
                "source_url": getattr(f, "primary_source_url", "") if f is not None else "",
                "source_label": getattr(f, "primary_source_label", "") if f is not None else "",
            })
        looks_items.append({"part": part, "states": rendered_states})

    # Match best body-length measurement fact so Length in At a glance links directly to its fact + source
    size_facts = [f for f in facts_by_section.get(S.SIZE, ()) if f.predicate == "has_measurement"]
    length_fact = None
    if size_facts:
        length_fact = max(
            size_facts,
            key=lambda f: ("length" in (f.aspect or "").lower() or "body" in (f.aspect or "").lower(), f.works),
        )

    countries = known.get("countries", {})
    most = max((one[2] for one in countries.values()), default=1) if rank else 1
    status = {one[2] for one in countries.values()}
    return {
        "length": _length(taxon, rank),
        "length_fact_id": length_fact.fact_id if length_fact is not None else "",
        "length_works": length_fact.works if length_fact is not None else 0,
        "length_source_url": getattr(length_fact, "primary_source_url", "") if length_fact is not None else "",
        "length_source_label": getattr(length_fact, "primary_source_label", "") if length_fact is not None else "",
        "looks": "; ".join(f"{', '.join(states)} {part}" for part, states in known.get("looks", [])),
        "looks_items": looks_items,
        "lists": lists, "continents": known.get("continents", []), "n_countries": len(countries),
        "countries": [{"code": code, "name": name, "fact": fact, "species": n if rank else 0,
                       # four greys for a group: one species, ..., as many as anywhere
                       "look": f"shade-{1 + round(3 * math.log(n) / math.log(most)) if most > 1 else 4}" if rank else n or "recorded"}
                      for code, (fact, name, n, *_) in countries.items()],
        "any_introduced": "introduced" in status, "any_few": "few" in status,
    }


def _length(taxon, rank=None):
    """"4.8 mm (3.0–7.0)" for a species, "2.5–6.8 mm" for a group."""
    low, high = taxon.length_min, taxon.length_max
    spread = f"{low:.1f}–{high:.1f}" if low and high and f"{low:.1f}" != f"{high:.1f}" else ""
    if rank:
        return f"{spread} mm" if spread else f"{low:.1f} mm" if low else ""
    if not taxon.length_mm:
        return ""
    return f"{taxon.length_mm:.1f} mm" + (f" ({spread})" if spread else "")


def shared(rank, name, known):
    """What the species of a group have in common (knowledge_shared.py), ready for includes/taxon_shared.html."""
    link = reverse("group_shared", args=[rank, name])

    def shown(level, value, n, of, **more):
        return {"name": value, "italic": level in ("genus", "species"), "n": n, "of": of,
                "link": f"{link}?{urlencode({'level': level, 'value': value, **more})}"}

    lists = [{"title": title, "of": known[kind]["of"], **{
        part: [shown(level, value, n, known[kind]["of"], kind=kind) for level, value, n in known[kind][part]] for part in ("all", "most")}}
        for kind, title in SHARED if kind in known]
    parts = defaultdict(list)
    for target, sex, region, part, aspect, state, n, of in known.get("traits", ()):
        parts[(body_order(region), part)].append(
            {"aspect": aspect, "sex": sex, **shown("state", state, n, of, kind="traits", character=target, sex=sex)})
    return {"lists": lists, "parts": [(part, some) for (_, part), some in sorted(parts.items(), key=lambda kv: (kv[0][0], -len(kv[1]), kv[0][1]))]}


def sharing(rank, name, kind, level, value, character="", sex=""):
    """The species behind one line of shared(): those that have it, each with the fact that says so, and those with other
    records of that kind."""
    names = {species_subject(i): n for i, n in Taxon.objects.filter(**{rank: name}).values_list("valid_species_id", "scientific_name") if n}
    has, others, about = {}, set(), dict(SHARED).get(kind, "")
    if kind == "places":
        for subject, box in KnowledgeTaxon.objects.filter(pk__in=names).values_list("subject", "glance"):
            at = next((one[0] for one in box.get("countries", {}).values() if one[2] != "few" and value == one[1 if level == "country" else 3]), None)
            if at:
                has[subject] = at
            elif place_steps(box):
                others.add(subject)
    else:
        only = {"predicate": TRAIT, "target": character, "sex": sex} if kind == "traits" else {
            "predicate": next((predicate for predicate, one in KINDS.items() if one == kind), "")}
        for fact in by_support(facts_of(names, **only)):
            if fact.level == "doubted":
                continue
            others.add(fact.subject)
            if fact.label == value if kind == "traits" else (level, value) in steps(fact.target, fact.label, fact.group, kind):
                has.setdefault(fact.subject, fact.pk)
                about = about or f"{fact.group}, {fact.aspect}"
    return {"has": sorted(((names[s], fact) for s, fact in has.items())), "others": sorted(names[s] for s in others if s not in has), "about": about}


def inherited(species, facts, genus_shares=None):
    """Morphology the genus shares, on the characters this species has no record of. Not facts: rows made to look like them
    for traits(), with ``of``: how many species say so, of how many."""
    own = {f.target for f in facts if f.section == S.TRAITS}
    link = reverse("group_shared", args=["genus", species.genus]) if species.genus else ""
    shares = _genus_shares(species) if genus_shares is None else genus_shares
    return [SimpleNamespace(region=region, group=part, aspect=aspect, sex=sex, label=state, works=0, n=n, of=of,
                            link=f"{link}?{urlencode({'kind': 'traits', 'level': 'state', 'value': state, 'character': target, 'sex': sex})}")
            for target, sex, region, part, aspect, state, n, of in shares.get("traits", ()) if target not in own]


def _genus_shares(species):
    if not species.genus:
        return {}
    known = KnowledgeTaxon.objects.filter(pk=f"genus:{species.genus}").values_list("glance", flat=True).first()
    return (known or {}).get("shared", {})


def hints(species, missing, genus_shares=None):
    """{section: what the genus says}, for the sections a species has no record in: what its species share, else what sources
    say about the genus as a whole."""
    missing = [section for section in HINTS if section in missing]
    if not missing or not species.genus:
        return {}
    known = _genus_shares(species) if genus_shares is None else genus_shares
    stated = defaultdict(list)
    for fact in named(by_support(facts_of([f"genus:{species.genus}"], predicate__in=[HINTS[section][1] for section in missing]))):
        stated[fact.section].append(fact)
    shown_stated = []
    out = {}
    for section in missing:
        rows = known.get(HINTS[section][0], {})
        lines = [{"name": value, "italic": level in ("genus", "species"), "n": n, "of": rows["of"]}
                 for level, value, n in (rows["all"] + rows["most"])[:3]] if rows else []
        if lines or stated[section]:
            picked = [] if lines else stated[section][:4]
            shown_stated.extend(picked)
            out[section] = {"title": section.label, "key": section, "shared": lines, "stated": picked}
    if shown_stated:
        src_map = primary_sources([f.pk for f in shown_stated])
        for f in shown_stated:
            src = src_map.get(f.pk)
            f.primary_source_url = src[0] if src else ""
            f.primary_source_label = src[1] if src else ""
    return out


def _flagged_facts_qs():
    """Active non-removed facts with at least one KnowledgeVote(agrees=False) since the last live correction."""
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
                mine.filter(kind=KnowledgeEdit.Kind.CORRECT, status__in=LIVE)
                .order_by("-decided_at", "-id")
                .values("decided_at")[:1]
            )
        )
        .filter(asks)
    )


def flagged_subjects():
    """Set of subject strings that currently have at least one active non-removed flagged fact (1 query)."""
    return set(_flagged_facts_qs().values_list("subject", flat=True).distinct())


def game_signals(fact_ids):
    """Aggregate Check the Source answers from proven readers per fact_id (1 query).
    Returns {fact_id: {"yes", "no", "absent", "disagree", "total", "status", "tooltip"}} for facts with total > 0."""
    ids = list(fact_ids)
    if not ids:
        return {}
    rows = (
        FactGameAnswer.objects.filter(
            fact_id__in=ids,
            player__fact_game_reader__proven=True,
            choice__in=(FactGameAnswer.Choice.YES, FactGameAnswer.Choice.NO, FactGameAnswer.Choice.ABSENT),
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
            "tooltip": f"Check the Source (proven readers): {yes} confirmed, {disagree} disagreed",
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
    facts = put_on(KnowledgeFact.objects.filter(subject=subject, in_release=True).defer("statement"), keep_removed=True,
                   subject=subject)
    removed = {f.pk for f in facts if f.removed}
    facts = [f for f in facts if f.pk not in removed]
    n_voted = add_votes(facts, user, subject=subject)
    fact_ids = [f.pk for f in facts]
    signals = game_signals(fact_ids)
    sources_by_fact = primary_sources(fact_ids)
    for fact in facts:
        fact.game_signal = signals.get(fact.pk)
        src = sources_by_fact.get(fact.pk)
        fact.primary_source_url = src[0] if src else ""
        fact.primary_source_label = src[1] if src else ""
    sorted_in = defaultdict(list)
    for fact in by_support(facts):
        sorted_in[fact.section].append(fact)
    lists = [{"key": key, "title": key.label, "facts": named(sorted_in[key])} for key in (S.HOSTS, S.FUNGI, S.ORGANISMS)]
    keys = list(KnowledgeKey.objects.filter(subject=subject).order_by("-complete", "-year", "title"))
    described = list(KnowledgeDescription.objects.filter(subject=subject).order_by("-original", "-year"))
    taxon = KnowledgeTaxon.objects.filter(pk=subject).first()
    differ = conflicts(subject, facts, removed)
    works, n_works = works_about(subject)
    genus_shares = _genus_shares(species) if species else {}
    from_group = inherited(species, facts, genus_shares=genus_shares) if species else []
    of_genus = hints(species, {section for section in HINTS if not sorted_in[section]}, genus_shares=genus_shares) if species else {}
    dna = sorted(sorted_in[S.DNA], key=lambda f: (["has_sequences", "has_genome_assembly"].index(f.predicate)
                                                  if f.predicate != "has_reads_in" else 2, f.label))
    jump = [
        ("hosts", "Host plants", len(sorted_in[S.HOSTS])), ("fungi", "Fungi", len(sorted_in[S.FUNGI])),
        ("organisms", "Enemies and others", len(sorted_in[S.ORGANISMS])), ("places", "Distribution", len(sorted_in[S.PLACES])),
        ("size", "Size", len(sorted_in[S.SIZE])), ("traits", "Morphology", len(sorted_in[S.TRAITS]) or len(from_group)),
        ("differ", "Sources differ", len(differ)), ("keys", "Keys", len(keys)), ("described", "Descriptions", len(described)),
        ("works", "Publications", n_works), ("dna", "DNA", len(dna)),
    ]
    gaps = [title for key, title, has in (
        ("hosts", "host plants", sorted_in[S.HOSTS] or S.HOSTS in of_genus), ("fungi", "fungi", sorted_in[S.FUNGI] or S.FUNGI in of_genus),
        ("organisms", "enemies and other organisms", sorted_in[S.ORGANISMS] or S.ORGANISMS in of_genus),
        ("places", "distribution", sorted_in[S.PLACES] or S.PLACES in of_genus),
        ("size", "size", sorted_in[S.SIZE]), ("traits", "morphology", sorted_in[S.TRAITS] or from_group),
        ("keys", "identification keys", keys), ("dna", "DNA records", sorted_in[S.DNA])) if not has]
    rank, _, name = subject.partition(":")
    allowed_edit_sections = editable_sections(user) if editing else set()
    can_add_any = bool(allowed_edit_sections & {one.section for one in ADDABLE})
    facts_by_id = {f.pk: f for f in facts}
    return {
        "release": loaded, "subject": subject, "n_facts": len(facts), "jump": [j for j in jump if j[2]],
        "glance": glance(taxon, None if rank == "species" else rank, facts_by_id=facts_by_id, facts_by_section=sorted_in),
        "shared": shared(rank, name, taxon.glance["shared"]) if taxon and taxon.glance.get("shared") else None,
        "lists": [one for one in lists if one["facts"]], "places": places(sorted_in[S.PLACES]),
        "n_places": len(sorted_in[S.PLACES]), "size": sorted_in[S.SIZE],
        "traits": traits(sorted_in[S.TRAITS] + from_group), "n_from_group": len(from_group), "hints": list(of_genus.values()),
        "n_traits": len(sorted_in[S.TRAITS]), "dna": dna, "keys": keys, "described": described,
        "works": works, "n_works": n_works, "conflicts": differ, "gaps": gaps, "shown": SHOWN,
        "n_voted": n_voted, "opened": opened(subject), "editing": editing, "n_waiting": waiting(subject),
        "editable_sections": allowed_edit_sections, "can_add_any": can_add_any,
    }


def children(rank, name):
    """A card for each taxon one step down: what it is called, what it looks like and the main things known about it."""
    below = BELOW[rank]
    taxa = Taxon.objects.filter(**{rank: name})
    if below == "species":
        rows = [(t.scientific_name, t.valid_species_id, species_subject(t.valid_species_id),
                 reverse("species_page", args=[t.valid_species_id]),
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
        rows = [(n, reverse("species_page", args=[i])) for i, n in Taxon.objects.filter(genus=taxon.genus).order_by("scientific_name")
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
        out.append({"name": name, "link": reverse("species_page", args=[species_id]), "note": "", "italic": True})
        if len(out) >= FOUND:
            return out[:FOUND]
    old = (Synonym.objects.filter(described_scientific_name__icontains=query, taxon__isnull=False)
           .exclude(taxon__valid_species_id__in=seen).order_by("described_scientific_name")
           .values_list("described_scientific_name", "taxon__valid_species_id", "taxon__scientific_name")[:FOUND])
    out += [{"name": new, "link": reverse("species_page", args=[species_id]), "note": f"described as {name}", "italic": True}
            for name, species_id, new in old]
    return out[:FOUND]


_FACT_REASON = {
    S.HOSTS: "Host",
    S.FUNGI: "Fungus",
    S.ORGANISMS: "Associate",
    S.PLACES: "Distribution",
    S.SIZE: "Size",
    S.TRAITS: "Morphology",
    S.DNA: "DNA",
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


def search_all(query, limit=40, flagged_only=False):
    """
    Unified full-text search across Taxon ranks/names/authority, Synonyms (names & authority), and all loaded
    knowledge-graph text tables (facts including live accepted edits, descriptions, identification keys,
    conflicts, and publication sources/DOIs). Supports ``flagged_only=True`` (and typing "flagged" in the query)
    to narrow results to taxa with active flagged facts.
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

    # Empty query with flagged_only=True (or literal "flagged"): list taxa with active flagged facts directly
    if flagged_only and not query:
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

    if len(query) < 2:
        return []

    allowed_subjects = flagged_subjects() if flagged_only else None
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
                text = f"{title} — {citation}"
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
