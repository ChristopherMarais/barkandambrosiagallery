"""
What the species and group pages show: the facts about one taxon, sorted into sections.

The tables are described in knowledge_models.py. Without a loaded release everything here is empty and the pages show
the names and the images only.
"""
import re
from collections import defaultdict

from django.db.models import Count, F
from django.urls import reverse

from .knowledge_load import INTERCEPTED, REGULATED
from .knowledge_models import (KnowledgeConflict, KnowledgeDescription, KnowledgeEvidence, KnowledgeFact, KnowledgeKey,
                               KnowledgeRelease, KnowledgeTaxon)
from .knowledge_people import add_votes, is_editor, opened
from .models import Beetles, Taxon

S = KnowledgeFact.Section
BELOW = {"subfamily": "tribe", "tribe": "genus", "subtribe": "genus", "genus": "species"}
# From head to tail, as a description reads
BODY = ["body", "head", "antenna", "thorax", "scutellum", "elytra", "abdomen", "legs", "wings", "genitalia", "internal"]
SHOWN = 8          # rows of a list before "Show all"
WORKS_LISTED = 100
IMAGES_SHOWN = 12
# "Picea abies (L.) H.Karst." -> the name in italics, the author after it
NAME = re.compile(r"^([A-Z][a-zë-]+(?: [a-zë-]{3,}){0,2})(?=\s|$|,)(.*)$")


def release():
    return KnowledgeRelease.objects.first()


def split_name(label):
    """(scientific name, the rest) of a plant, fungus or animal; ("", label) when it is not a scientific name."""
    found = NAME.match(label)
    if not found or label.split()[0].endswith(("aceae", "idae", "inae", "ales")):
        return "", label
    return found.group(1), found.group(2).strip()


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
    """[(body part, [(character, [facts])])], head to tail; inside a part the best supported character first."""
    parts = defaultdict(lambda: defaultdict(list))
    for fact in facts:
        parts[(body_order(fact.region), fact.group)][fact.aspect].append(fact)
    out = []
    for (_, part), characters in sorted(parts.items(), key=lambda kv: (kv[0][0], -sum(map(len, kv[1].values())))):
        ordered = sorted(characters.items(), key=lambda kv: (-max(f.works for f in kv[1]), kv[0]))
        out.append((part, [(aspect, by_support(some)) for aspect, some in ordered]))
    return out


def conflicts(subject, facts):
    """Where two sources differ, with the facts on each side (the ones on this page)."""
    here = {f.fact_id: f for f in facts}
    out = []
    for conflict in KnowledgeConflict.objects.filter(subject=subject):
        sides = [{"says": says, "facts": [here[i] for i in ids if i in here]} for says, ids in
                 ((conflict.side_a, conflict.facts_a), (conflict.side_b, conflict.facts_b))]
        if sides[0]["says"] and sides[1]["says"]:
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
    return list(found[:WORKS_LISTED]), found.count()


def images(**filters):
    """(the first images, how many there are): one per photo, as in the taxonomy browser."""
    found = (Beetles.objects.filter(is_deleted=False, image_asset__isnull=False, **filters)
             .select_related("image_asset", "taxon").order_by("image_asset", "id").distinct("image_asset"))
    total = found.count()
    shown = [{"thumb": b.image_asset.thumb_small.url if b.image_asset.thumb_small else "",
              "link": reverse("beetle_detail", kwargs={"beetle_id": b.id}),
              "name": b.taxon.scientific_name if b.taxon else ""} for b in found[:IMAGES_SHOWN]]
    return shown, total


def sections(subject, user):
    """Everything the release says about one taxon and what people say about it, ready for includes/taxon_facts.html.
    {} when nothing is loaded."""
    loaded = release()
    if loaded is None:
        return {}
    facts = list(KnowledgeFact.objects.filter(subject=subject, in_release=True).defer("statement"))
    n_voted = add_votes(facts, user, subject=subject)
    sorted_in = defaultdict(list)
    for fact in by_support(facts):
        sorted_in[fact.section].append(fact)
    lists = [{"key": key, "title": key.label, "facts": named(sorted_in[key])} for key in (S.HOSTS, S.FUNGI, S.ORGANISMS)]
    keys = list(KnowledgeKey.objects.filter(subject=subject).order_by("-complete", "-year", "title"))
    described = list(KnowledgeDescription.objects.filter(subject=subject).order_by("-original", "-year"))
    taxon = KnowledgeTaxon.objects.filter(pk=subject).first()
    differ = conflicts(subject, facts)
    works, n_works = works_about(subject)
    dna = sorted(sorted_in[S.DNA], key=lambda f: (["has_sequences", "has_genome_assembly"].index(f.predicate)
                                                  if f.predicate != "has_reads_in" else 2, f.label))
    countries = {f.group for f in sorted_in[S.PLACES] if f.predicate == "occurs_in"}
    tiles = [
        ("size", f"Length ({taxon.length_min:.1f}–{taxon.length_max:.1f})" if taxon and taxon.length_min else "Length",
         f"{taxon.length_mm:.1f} mm" if taxon and taxon.length_mm else ""),
        ("hosts", "Host plants", sum(f.predicate == "has_host" for f in sorted_in[S.HOSTS])),
        ("fungi", "Fungi", sum(f.predicate != "not_associated_with" for f in sorted_in[S.FUNGI])),
        ("organisms", "Other organisms", sum(f.predicate != "not_associated_with" for f in sorted_in[S.ORGANISMS])),
        ("places", "Countries", len(countries)),
        ("traits", "Traits", len(sorted_in[S.TRAITS])),
        ("keys", "Keys", len(keys)),
        ("works", "Publications", n_works),
        ("differ", "Sources differ", len(differ)),
    ]
    gaps = [title for key, title, has in (
        ("hosts", "host plants", sorted_in[S.HOSTS]), ("fungi", "fungi", sorted_in[S.FUNGI]),
        ("organisms", "enemies and other organisms", sorted_in[S.ORGANISMS]), ("places", "distribution", sorted_in[S.PLACES]),
        ("size", "size", sorted_in[S.SIZE]), ("traits", "morphology", sorted_in[S.TRAITS]),
        ("keys", "identification keys", keys), ("dna", "DNA records", sorted_in[S.DNA])) if not has]
    return {
        "release": loaded, "subject": subject, "n_facts": len(facts), "tiles": [t for t in tiles if t[2]],
        "lists": [one for one in lists if one["facts"]], "places": places(sorted_in[S.PLACES]),
        "n_places": len(sorted_in[S.PLACES]), "size": sorted_in[S.SIZE], "traits": traits(sorted_in[S.TRAITS]),
        "n_traits": len(sorted_in[S.TRAITS]), "dna": dna, "keys": keys, "described": described,
        "works": works, "n_works": n_works, "conflicts": differ, "gaps": gaps, "shown": SHOWN,
        "n_voted": n_voted, "opened": opened(subject), "editor": is_editor(user),
    }


def children(rank, name):
    """The taxa one step down, each with how many facts are known: [{"name", "link", "facts"}]."""
    below = BELOW[rank]
    taxa = Taxon.objects.filter(**{rank: name})
    if below == "species":
        rows = [(t.scientific_name, species_subject(t.valid_species_id), reverse("species_page", args=[t.valid_species_id]))
                for t in taxa.order_by("scientific_name") if t.scientific_name]
    else:
        names = taxa.exclude(**{f"{below}__isnull": True}).exclude(**{below: ""}).order_by(below)
        rows = [(n, f"{below}:{n}", reverse("group_page", args=[below, n]))
                for n in names.values_list(below, flat=True).distinct()]
    counts = dict(KnowledgeFact.objects.filter(subject__in=[r[1] for r in rows], in_release=True)
                  .values_list("subject").annotate(n=Count("fact_id")).order_by())
    return [{"name": n, "link": url, "facts": counts.get(subject, 0)} for n, subject, url in rows]
