"""
What the species and group pages show: the facts about one taxon, sorted into sections.

The tables are described in knowledge_models.py. Without a loaded release everything here is empty and the pages show
the names and the images only.
"""
import math
from collections import Counter, defaultdict
from types import SimpleNamespace

from django.db.models import Count, F, Window
from django.urls import reverse
from django.utils.http import urlencode

from .knowledge_edits import facts_of, put_on, waiting
from .knowledge_glance import split_name
from .knowledge_load import INTERCEPTED, RANKS, REGULATED
from .knowledge_models import (KnowledgeConflict, KnowledgeDescription, KnowledgeEvidence, KnowledgeFact, KnowledgeKey,
                               KnowledgeRelease, KnowledgeTaxon)
from .knowledge_people import add_votes, opened
from .knowledge_shared import KINDS, TRAIT, place_steps, steps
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
             .values(citation=F("source__citation"), link=F("source__url"), published=F("source__year"))
             .annotate(facts=Count("fact", distinct=True)).order_by("-facts", "-published", "citation"))
    results = list(found[:WORKS_LISTED])
    total = len(results) if len(results) < WORKS_LISTED else found.count()
    return results, total


def _thumb(name):
    return ImageAsset._meta.get_field("thumb_small").storage.url(name) if name else ""


def _full(file, sha256):
    """The whole photo, as the specimen pages show it: a thumbnail is far too small for a large place (BUG-2, staging review)."""
    return ImageAsset(image_file=file, image_sha256=sha256).display_url if file else ""


def images(species_id):
    """(the first photos of a species, how many there are). Checked photos first, then those with the fewest beetles in
    them: one beetle says more about what it is than a tray of forty."""
    rows = list(Beetles.objects.filter(is_deleted=False, image_asset__isnull=False, depicts_valid_name_id=species_id)
                .order_by("id").values_list("image_asset_id", "id", "image_asset__thumb_small", "image_asset__is_validated",
                             "image_asset__image_file", "image_asset__image_sha256"))
    beetles = Counter(asset for asset, *_ in rows)
    photos = sorted({row[0]: row for row in reversed(rows)}.values(), key=lambda r: (not r[2], not r[3], beetles[r[0]], str(r[0])))
    return [{"thumb": _thumb(thumb), "full": "" if i else _full(file, sha256), "name": "",   # only the first one is shown large
             "link": reverse("beetle_detail", kwargs={"beetle_id": beetle})}
            for i, (_, beetle, thumb, _, file, sha256) in enumerate(photos[:IMAGES_SHOWN])], len(photos)


def _thumbs(rank, name):
    """{species id, genus or tribe: (its best photo small, and whole)} for everything one step below a group."""
    below = BELOW[rank]
    found = Beetles.objects.filter(is_deleted=False, image_asset__thumb_small__gt="", **{f"taxon__{rank}": name})
    if below == "species":
        key, first = "taxon__valid_species_id", "taxon_id"
        found = found.annotate(beetles=Window(Count("id"), partition_by="image_asset_id"))
        order = (first, "-image_asset__is_validated", "beetles", "id")
    else:
        key = first = f"taxon__{below}"
        order = (first, "-image_asset__is_validated", "id")
    return {one: (_thumb(thumb), _full(file, sha256)) for one, thumb, file, sha256 in found.order_by(*order).distinct(first)
            .values_list(key, "image_asset__thumb_small", "image_asset__image_file", "image_asset__image_sha256")}


def glance(taxon, rank=None):
    """KnowledgeTaxon.glance, ready for includes/taxon_glance.html."""
    if taxon is None:
        return {}
    known = taxon.glance
    lists = []
    for key, title, section in (("hosts", "Host plants", "hosts"), ("collected", "Collected on", "hosts"),
                                ("fungi", "Fungi", "fungi"), ("enemies", "Enemies", "organisms")):
        if key not in known or key == "collected" and "hosts" in known:
            continue
        top = [{"name": name, "italic": bool(split_name(name)[0]), **({"species": more} if rank else {"fact": more})}
               for name, more in known[key]["top"]]
        lists.append({"title": title, "section": section, "top": top, "more": known[key]["n"] - len(top)})
    countries = known.get("countries", {})
    most = max((one[2] for one in countries.values()), default=1) if rank else 1
    status = {one[2] for one in countries.values()}
    return {
        "length": _length(taxon, rank),
        "looks": "; ".join(f"{', '.join(states)} {part}" for part, states in known.get("looks", [])),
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
    out = {}
    for section in missing:
        rows = known.get(HINTS[section][0], {})
        lines = [{"name": value, "italic": level in ("genus", "species"), "n": n, "of": rows["of"]}
                 for level, value, n in (rows["all"] + rows["most"])[:3]] if rows else []
        if lines or stated[section]:
            out[section] = {"title": section.label, "key": section, "shared": lines, "stated": [] if lines else stated[section][:4]}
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
    return {
        "release": loaded, "subject": subject, "n_facts": len(facts), "jump": [j for j in jump if j[2]],
        "glance": glance(taxon, None if rank == "species" else rank),
        "shared": shared(rank, name, taxon.glance["shared"]) if taxon and taxon.glance.get("shared") else None,
        "lists": [one for one in lists if one["facts"]], "places": places(sorted_in[S.PLACES]),
        "n_places": len(sorted_in[S.PLACES]), "size": sorted_in[S.SIZE],
        "traits": traits(sorted_in[S.TRAITS] + from_group), "n_from_group": len(from_group), "hints": list(of_genus.values()),
        "n_traits": len(sorted_in[S.TRAITS]), "dna": dna, "keys": keys, "described": described,
        "works": works, "n_works": n_works, "conflicts": differ, "gaps": gaps, "shown": SHOWN,
        "n_voted": n_voted, "opened": opened(subject), "editing": editing, "n_waiting": waiting(subject),
    }


def children(rank, name):
    """A card for each taxon one step down: what it is called, what it looks like and the main things known about it."""
    below = BELOW[rank]
    taxa = Taxon.objects.filter(**{rank: name})
    if below == "species":
        rows = [(t.scientific_name, t.valid_species_id, species_subject(t.valid_species_id),
                 reverse("species_page", args=[t.valid_species_id])) for t in taxa if t.scientific_name]
    else:
        rows = [(f"{n} sp. {UNNAMED}" if placeholder(below, n, name) else n, n, f"{below}:{n}", reverse("group_page", args=[below, n]))
                for n in taxa.exclude(**{f"{below}__isnull": True}).exclude(**{below: ""}).order_by(below)
                .values_list(below, flat=True).distinct()]
    known = KnowledgeTaxon.objects.in_bulk([subject for _, _, subject, _ in rows])
    thumbs = _thumbs(rank, name)
    cards = []
    for title, key, subject, link in rows:
        taxon = known.get(subject)
        about = taxon.glance if taxon else {}
        hosts = about.get("hosts") or about.get("collected") or {}
        cards.append({
            "name": title, "link": link, "thumb": thumbs.get(key, ("", ""))[0], "full": thumbs.get(key, ("", ""))[1],
            "has_photo": key in thumbs, "species": about.get("species", 0),
            "length": _length(taxon, None if below == "species" else below) if taxon else "",
            "hosts": [one for one, _ in hosts.get("top", [])[:2 if below == "species" else 3]],
            "continents": about.get("continents", []),
            # what the box above the cards searches in
            "find": " ".join([title, *hosts.get("genera", []), *about.get("continents", []),
                              *(one[1] for one in about.get("countries", {}).values() if one[2] != "few")]).lower(),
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
