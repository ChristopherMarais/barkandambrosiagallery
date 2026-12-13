"""
The species and group (genus, tribe, subfamily) pages: images, names and what the literature says, with its sources.

    /taxonomy/species/1733/             a species            (?panel=1: the facts only, for the taxonomy browser)
    /taxonomy/genus/Ips/                a genus, tribe or subfamily
    /taxonomy/facts/<fact id>/          one fact with its sources, for the pop-up
    /taxonomy/species/1733/facts.csv    download (a genus or tribe: with all its species)

They need an account, like the taxonomy browser.
"""
import csv

from django.contrib.auth.decorators import login_required
from django.http import Http404, StreamingHttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.text import slugify
from django.views.decorators.http import require_GET

from . import knowledge
from .knowledge_models import KnowledgeConflict, KnowledgeEvidence, KnowledgeFact, KnowledgeTaxon
from .models import Taxon

SOURCES_SHOWN = 10
CSV_COLUMNS = ["fact_id", "taxon_id", "taxon", "section", "group", "what", "how", "sex", "statement", "support",
               "independent_works", "records_against", "sources_disagree", "sources", "links", "release"]


def _group(rank, name):
    """The name as the species list writes it, or a 404."""
    taxon = Taxon.objects.filter(**{f"{rank}__iexact": name}).first() if rank in knowledge.RANKS else None
    if taxon is None:
        raise Http404("No such group")
    return getattr(taxon, rank)


@login_required
@require_GET
def species_page(request, species_id):
    taxon = get_object_or_404(Taxon, valid_species_id=species_id)
    context = {"taxon": taxon, "title": taxon.scientific_name, "authority": taxon.scientific_name_authority,
               "csv_args": species_id, **knowledge.sections(knowledge.species_subject(species_id))}
    if request.GET.get("panel"):
        return render(request, "beetles/includes/taxon_facts.html", {**context, "panel": True})
    context["images"], context["n_images"] = knowledge.images(depicts_valid_name_id=species_id)
    context["all_images"] = {"genus": taxon.genus, "species": taxon.species, "subspecies": taxon.subspecies}
    context["tree"] = urlencode({"species": species_id})
    context["names"] = taxon.synonyms.order_by("year", "described_scientific_name")
    context["above"] = [(rank, getattr(taxon, rank)) for rank in ("subfamily", "tribe", "genus") if getattr(taxon, rank)]
    return render(request, "beetles/taxon_page.html", context)


@login_required
@require_GET
def group_page(request, rank, name):
    name = _group(rank, name)
    first = Taxon.objects.filter(**{rank: name}).first()
    context = {"rank": rank, "title": name, "children": knowledge.children(rank, name), "below": knowledge.BELOW[rank],
               "below_title": {"species": "Species", "genus": "Genera", "tribe": "Tribes"}[knowledge.BELOW[rank]],
               **knowledge.sections(f"{rank}:{name}")}
    context["images"], context["n_images"] = knowledge.images(**{f"taxon__{rank}": name})
    context["all_images"] = {rank: name}
    context["above"] = [(r, getattr(first, r)) for r in ("subfamily", "tribe", "genus")
                        if knowledge.RANKS.index(r) < knowledge.RANKS.index(rank) and getattr(first, r)]
    context["tree"] = urlencode([*context["above"], (rank, name)])
    template = "beetles/includes/taxon_group_panel.html" if request.GET.get("panel") else "beetles/taxon_page.html"
    return render(request, template, {**context, "panel": bool(request.GET.get("panel"))})


@login_required
@require_GET
def fact_card(request, fact_id):
    """One fact: what it says, and every source for and against it."""
    fact = get_object_or_404(KnowledgeFact, pk=fact_id)
    evidence = list(KnowledgeEvidence.objects.filter(fact=fact).select_related("source").order_by("second_hand", "-year"))
    # The other side, when sources differ
    other_side = set()
    for c in KnowledgeConflict.objects.filter(subject=fact.subject):
        for here, there in ((c.facts_a, c.facts_b), (c.facts_b, c.facts_a)):
            if fact_id in here:
                other_side.update(there)
    others = KnowledgeFact.objects.filter(in_release=True, pk__in=other_side - {fact_id})
    if fact.predicate in ("has_host", "not_a_host"):
        others = KnowledgeFact.objects.filter(in_release=True, subject=fact.subject, target=fact.target,
                                              predicate__in=("has_host", "not_a_host")).exclude(pk=fact_id)
    return render(request, "beetles/includes/fact_card.html", {
        "fact": fact, "others": others, "shown": SOURCES_SHOWN,
        "sources": [e for e in evidence if e.supports], "against": [e for e in evidence if not e.supports],
        "by_computer": any(e.by_computer for e in evidence),
    })


class _Echo:
    def write(self, value):
        return value


def _csv_rows(subjects, version):
    """Lines of the file, a few hundred facts at a time, so a tribe of a thousand species does not fill the memory."""
    writer = csv.writer(_Echo(), lineterminator="\r\n")
    yield "﻿" + writer.writerow(CSV_COLUMNS)   # the byte order mark lets Excel read the accents
    names = dict(KnowledgeTaxon.objects.filter(pk__in=subjects).values_list("subject", "name"))
    labels = dict(KnowledgeFact.Section.choices)
    for start in range(0, len(subjects), 20):
        facts = list(KnowledgeFact.objects.filter(subject__in=subjects[start:start + 20], in_release=True)
                     .order_by("subject", "section", "-works", "label"))
        sources = {}
        for fact_id, supports, citation, url in (
                KnowledgeEvidence.objects.filter(fact__in=[f.pk for f in facts], supports=True)
                .values_list("fact_id", "supports", "source__citation", "url")):
            sources.setdefault(fact_id, []).append((citation, url))
        for f in facts:
            said = sources.get(f.pk, [])
            yield writer.writerow([
                f.pk, f.subject, names.get(f.subject, ""), labels.get(f.section, f.section), f.group, f.label, f.aspect,
                f.sex, f.statement, f.level, f.works, f.against, "yes" if f.disputed else "",
                " | ".join(c for c, _ in said), " | ".join(u for _, u in said if u), version])


def _download(subjects, name):
    loaded = knowledge.release()
    if loaded is None:
        raise Http404("No facts are loaded")
    response = StreamingHttpResponse(_csv_rows(subjects, loaded.version), content_type="text/csv; charset=utf-8")
    stamp = timezone.localtime().strftime("%Y%m%d")
    response["Content-Disposition"] = f'attachment; filename="{slugify(name)}_facts_{stamp}.csv"'
    return response


@login_required
@require_GET
def species_csv(request, species_id):
    taxon = get_object_or_404(Taxon, valid_species_id=species_id)
    return _download([knowledge.species_subject(species_id)], taxon.scientific_name)


@login_required
@require_GET
def group_csv(request, rank, name):
    """The group and every species in it. Not for a subfamily: that is nearly the whole release."""
    if rank == "subfamily":
        raise Http404("Too large")
    name = _group(rank, name)
    species = Taxon.objects.filter(**{rank: name}).order_by("scientific_name").values_list("valid_species_id", flat=True)
    return _download([f"{rank}:{name}"] + [knowledge.species_subject(s) for s in species], name)
