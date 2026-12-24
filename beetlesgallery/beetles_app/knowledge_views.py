"""
The species and group (genus, tribe, subfamily) pages: images, names and what the literature says, with its sources.

    /taxonomy/species/1733/             a species            (?panel=1: the facts only, for the taxonomy browser)
    /taxonomy/genus/Ips/                a genus, tribe or subfamily
    /taxonomy/facts/<fact id>/          one fact with its sources, for the pop-up
    /taxonomy/species/1733/facts.csv    download (a genus or tribe: with all its species)

They need an account, like the taxonomy browser, which shows the same images and facts beside its tree. With ?edit=1 an editor gets
the Edit view of a page or pop-up, with everything that updates the facts; anybody else gets the page as it reads.
What people say about the facts (knowledge_people.py):

    POST /taxonomy/facts/<fact id>/vote/ and .../comment/, /taxonomy/facts/comments/<id>/hide/
    (changing them: knowledge_edit_views.py)
    POST /taxonomy/genus/Ips/open/      editors: let people vote and comment, or stop it
    /taxonomy/facts/votes.csv           editors: every vote and comment
"""
import csv

from django.db.models import Count, F
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import urlencode
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from . import knowledge, knowledge_edits as edits, knowledge_people as people, morph_game, morph_glossary, scoped_access, taxonomy_cache
from .areas import (FACTS, FACTS_COMMENT, FACTS_VOTE, TAXONOMY_BROWSE, TAXONOMY_DOWNLOAD, TAXONOMY_EDIT_AREAS, area_required,
                    no_cache_with_samples)
from .knowledge_models import (KnowledgeComment, KnowledgeConflict, KnowledgeEvidence, KnowledgeFact, KnowledgeOpenGroup,
                               KnowledgeTaxon, KnowledgeVote, TaxonEditLock)
from .knowledge_sheet import cell
from .knowledge_words import SENTENCES, boxes
from .models import Taxon
from .site_sections import TAB_CURRENT_KEY, TAB_URLS_KEY

SOURCES_SHOWN, SOURCES_SENT = 10, 50   # in a fact's pop-up; the rest is fetched when somebody asks for all of them
PUBLICATIONS_PAGE_SIZE, PUBLICATIONS_MAX_PAGE_SIZE = 20, 50
_PUB_TOKEN_STRIP = ",;()[]\"'"
CSV_COLUMNS = ["fact_id", "taxon_id", "taxon", "section", "group", "what", "how", "sex", "statement", "support",
               "independent_works", "records_against", "sources_disagree", "people_agree", "people_question", "people_changed",
               "sources", "links", "release"]
VOTES_COLUMNS = ["date", "person", "says", "reason", "comment", "hidden", "fact_id", "taxon_id", "section", "statement"]


def _group(rank, name):
    """The name as the species list writes it, or a 404."""
    taxon = Taxon.objects.filter(**{f"{rank}__iexact": name}).first() if rank in people.RANKS else None
    if taxon is None:
        raise Http404("No such group")
    return getattr(taxon, rank)


def editing(request):
    """The Edit view was asked for (?edit=1), by a global or scoped fact editor. The address alone never gives it."""
    return bool(request.GET.get("edit")) and scoped_access.can_open_taxonomy_edit(request.user)


def tree_at(subject):
    """The query that opens the taxonomy browser at a taxon: species=<id>, or subfamily=&tribe=&genus= down to a group."""
    rank, _, name = subject.partition(":")
    if rank == "species":
        return urlencode({"species": name})
    first = Taxon.objects.filter(**{rank: name}).first() if rank in people.RANKS else None
    above = [(r, getattr(first, r)) for r in ("subfamily", "tribe", "genus")
             if first and people.RANKS.index(r) < people.RANKS.index(rank) and getattr(first, r)]
    return urlencode([*above, (rank, name)])


def tabs_of(url, mode, tree):
    """For the Taxonomy section's tab strip (site_sections.py) on a taxon's own page: Browse is the taxonomy browser opened
    at this taxon (``tree``: its query there), and Updates always opens /taxonomy/edits/."""
    return {TAB_URLS_KEY: {"browse": f"{reverse('taxonomy_browser')}?{tree}"},
            TAB_CURRENT_KEY: "browse"}


def _no_store_fragment(response):
    """Prevent browser HTTP caches from storing bare HTML fragments or reusing them across full-page navigations."""
    response["Cache-Control"] = "private, no-store"
    patch_vary_headers(response, ("X-Requested-With",))
    return response


@area_required(TAXONOMY_BROWSE)
@require_GET
def species_page(request, species_id):
    mode = editing(request)   # worked out here, not read back from the sections: without a release there are none
    is_panel = bool(request.GET.get("panel"))
    if not is_panel:
        get_object_or_404(Taxon, valid_species_id=species_id)
        params = [("species", species_id)]
        if mode:
            for key in ("flagged", "contentious"):
                val = (request.GET.get(key) or "").strip().lower()
                if val in ("1", "true", "yes"):
                    params.append((key, "1"))
            target = reverse("taxonomy_edit")
        else:
            target = reverse("taxonomy_browser")
        return redirect(f"{target}?{urlencode(params)}")
    if not mode:
        base = taxonomy_cache.get_species_panel_data(species_id)
        context = taxonomy_cache.overlay_user_votes(base, request.user, knowledge.species_subject(species_id))
    else:
        taxon = get_object_or_404(Taxon, valid_species_id=species_id)
        context = {"taxon": taxon, "title": taxon.scientific_name, "authority": taxon.scientific_name_authority, "csv_args": species_id,
                   "editing": mode, **knowledge.sections(knowledge.species_subject(species_id), request.user, mode, species=taxon)}
        images, n_images = knowledge.images(species_id)
        lead = images[0] if images else None
        lead_beetle_id = lead["beetle_id"] if lead else ""
        lead_bbox = lead.get("bbox") if lead else None
        context["lead_bbox"] = lead_bbox
        context["morph_pins"] = morph_game.species_pins(species_id, lead_beetle_id) if lead_beetle_id and lead_bbox else []
        context["images"], context["n_images"] = images, n_images
        names = (("genus", taxon.genus), ("species", taxon.species), ("subspecies", taxon.subspecies))
        context["all_images"] = urlencode([(rank, name) for rank, name in names if name])
        context["tree"] = urlencode({"species": species_id})
        context["names"] = taxon.synonyms.order_by("year", "described_scientific_name")
        context["above"] = [(rank, getattr(taxon, rank)) for rank in ("subfamily", "tribe", "genus") if getattr(taxon, rank)]
        context["before"], context["after"] = knowledge.beside("species", "", taxon)
    contentious_filter = (request.GET.get("contentious") or "").strip().lower() in ("1", "true", "yes")
    return _no_store_fragment(
        render(
            request,
            "beetles/includes/taxon_facts.html",
            {**context, "panel": True, "contentious_filter": contentious_filter},
        )
    )


@area_required(TAXONOMY_BROWSE)
@require_GET
def taxon_find(request):
    """The search box on the pages. ?list=1: the suggestions; otherwise straight to the best one."""
    found = knowledge.find(request.GET.get("q", ""))
    if request.GET.get("list"):
        return _no_store_fragment(render(request, "beetles/includes/taxon_found.html", {"found": found, "q": request.GET.get("q", "")}))
    return redirect(found[0]["link"] if found else "taxonomy_browser")


@area_required(TAXONOMY_BROWSE)
@require_GET
def taxonomy_search_all(request):
    """Unified full-text search across taxa, synonyms, and loaded knowledge-graph facts/descriptions."""
    raw_flagged = (request.GET.get("flagged") or "").strip().lower()
    flagged_only = raw_flagged in ("1", "true", "yes")
    raw_contentious = (request.GET.get("contentious") or "").strip().lower()
    contentious_only = raw_contentious in ("1", "true", "yes")
    results = knowledge.search_all(
        request.GET.get("q", ""),
        flagged_only=flagged_only,
        contentious_only=contentious_only,
    )
    return JsonResponse({"results": results})


@area_required(TAXONOMY_BROWSE)
@require_GET
def morphology_glossary(request):
    """Complete searchable entomological morphology glossary (terms + authoritative sources), cached per user."""
    response = JsonResponse(morph_glossary.full_glossary_payload())
    response["Cache-Control"] = "private, max-age=3600"
    patch_vary_headers(response, ("Cookie",))
    return response


def _publication_query_tokens(query):
    tokens = []
    for raw in query.split():
        cleaned = raw.strip(_PUB_TOKEN_STRIP)
        tok = (cleaned or raw).casefold()
        if tok:
            tokens.append(tok)
    return tokens


def _publications_response(request, scope_kind, identifier):
    """Paginated, searchable JSON listing of all deduplicated publications for a species or higher taxon."""
    try:
        page_size = int(request.GET.get("page_size", PUBLICATIONS_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = PUBLICATIONS_PAGE_SIZE
    page_size = max(1, min(PUBLICATIONS_MAX_PAGE_SIZE, page_size))

    query = " ".join((request.GET.get("q") or "").split())
    data = taxonomy_cache.get_taxon_publications(scope_kind, identifier)
    all_items = data["items"]
    total = len(all_items)

    if query:
        tokens = _publication_query_tokens(query)
        filtered = []
        for item in all_items:
            hay = " ".join(
                part
                for part in (
                    item.get("citation") or "",
                    item.get("doi") or "",
                    str(item["published"]) if item.get("published") is not None else "",
                    item.get("link") or "",
                )
                if part
            ).casefold()
            if all(tok in hay for tok in tokens):
                filtered.append(item)
    else:
        filtered = all_items

    filtered_total = len(filtered)
    total_pages = max(1, (filtered_total + page_size - 1) // page_size) if filtered_total else 1
    try:
        page = int(request.GET.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    page = max(1, min(total_pages, page))

    if filtered_total:
        offset = (page - 1) * page_size
        page_items = filtered[offset : offset + page_size]
        start = offset + 1
        end = offset + len(page_items)
    else:
        page_items = []
        start = 0
        end = 0

    response = JsonResponse({
        "title": data["title"],
        "total": total,
        "filtered_total": filtered_total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "start": start,
        "end": end,
        "query": query,
        "items": page_items,
    })
    response["Cache-Control"] = "private, max-age=60"
    patch_vary_headers(response, ("Cookie",))
    return response


@area_required((TAXONOMY_BROWSE, *TAXONOMY_EDIT_AREAS))
@require_GET
def species_publications(request, species_id):
    """Paginated, searchable publications list for one species."""
    return _publications_response(request, "species", species_id)


@area_required((TAXONOMY_BROWSE, *TAXONOMY_EDIT_AREAS))
@require_GET
def group_publications(request, rank, name):
    """Paginated, searchable publications list for one higher taxon (genus, subtribe, tribe, subfamily)."""
    return _publications_response(request, rank, name)


@area_required(TAXONOMY_BROWSE)
@require_GET
def group_page(request, rank, name):
    mode = editing(request)
    is_panel = bool(request.GET.get("panel"))
    if not mode:
        base = taxonomy_cache.get_group_panel_data(rank, name)
        name = base["title"]
        context = taxonomy_cache.overlay_user_votes(base, request.user, f"{rank}:{name}")
    else:
        name = _group(rank, name)
        qs = Taxon.objects.filter(**{rank: name})
        first = qs.first()
        children = knowledge.children(rank, name)
        glance_species = qs.count()
        if rank == "subfamily":
            genera_count = qs.filter(genus__gt="").values("genus").distinct().count()
            glance_counts = [("Tribes", len(children)), ("Genera", genera_count), ("Species", glance_species)]
        elif rank in ("tribe", "subtribe"):
            glance_counts = [("Genera", len(children)), ("Species", glance_species)]
        else:
            glance_counts = [("Species", len(children))]
        context = {"rank": rank, "title": name, "children": children, "below": knowledge.BELOW[rank],
                   "below_title": {"species": "Species", "genus": "Genera", "tribe": "Tribes"}[knowledge.BELOW[rank]],
                   "glance_species": glance_species, "glance_counts": glance_counts,
                   "editing": mode, **knowledge.sections(f"{rank}:{name}", request.user, mode)}
        context["images"] = [card for card in context["children"] if card["thumb"] or card["full"]][:4]   # one of each of four of its taxa
        context["before"], context["after"] = knowledge.beside(rank, name, first)
        context["all_images"] = urlencode({rank: name})
        context["above"] = [(r, getattr(first, r)) for r in ("subfamily", "tribe", "genus")
                            if people.RANKS.index(r) < people.RANKS.index(rank) and getattr(first, r)]
        context["tree"] = urlencode([*context["above"], (rank, name)])
    contentious_filter = (request.GET.get("contentious") or "").strip().lower() in ("1", "true", "yes")
    template = "beetles/includes/taxon_group_panel.html" if is_panel else "beetles/taxon_page.html"
    response = render(request, template, {**context, "panel": is_panel, "contentious_filter": contentious_filter,
                                          **tabs_of(reverse("group_page", args=[rank, name]), mode, context["tree"])})
    if is_panel:
        return _no_store_fragment(response)
    patch_vary_headers(response, ("X-Requested-With",))
    return no_cache_with_samples(request, response)


@area_required(TAXONOMY_BROWSE)
@require_GET
def fact_card(request, fact_id):
    """One fact: what it says, every source for and against it, and what people say about it."""
    return card(request, get_fact(fact_id))


def get_fact(fact_id):
    """The fact as it reads now, with accepted edits on it (fact.edited, fact.removed), or a 404."""
    fact = get_object_or_404(KnowledgeFact, pk=fact_id.replace("\x00", ""))
    return edits.put_on([fact], keep_removed=True, fact=fact.pk)[0]


def card(request, fact, **more):
    """The pop-up of one fact. ``done`` and ``error`` say how a change went; ``changed``: the page behind it is out of date.
    In the Edit view (editing) it has the form to update the fact and an editor's buttons."""
    evidence = (KnowledgeEvidence.objects.filter(fact=fact).select_related("source", "edit__user")
                .order_by("second_hand", F("year").desc(nulls_last=True), "pk"))
    n = dict(evidence.order_by().values_list("supports").annotate(n=Count("pk")))
    every = bool(request.GET.get("all")) or max(n.values(), default=0) <= SOURCES_SENT
    listed = {supports: list(evidence.filter(supports=supports)[:None if every else SOURCES_SHOWN]) for supports in (True, False)}
    for ev_list in listed.values():
        for ev in ev_list:
            ev.best_url = knowledge.evidence_url(ev)
    # The other side, when sources differ
    other_side = set()
    for c in KnowledgeConflict.objects.filter(subject=fact.subject):
        for here, there in ((c.facts_a, c.facts_b), (c.facts_b, c.facts_a)):
            if fact.pk in here:
                other_side.update(there)
    others = KnowledgeFact.objects.filter(in_release=True, subject=fact.subject, pk__in=other_side - {fact.pk})
    if fact.predicate in ("has_host", "not_a_host"):
        others = KnowledgeFact.objects.filter(in_release=True, subject=fact.subject, target=fact.target,
                                              predicate__in=("has_host", "not_a_host")).exclude(pk=fact.pk)
    others_list = edits.put_on(others, subject=fact.subject)
    if others_list:
        other_sources = knowledge.primary_sources([f.pk for f in others_list])
        for f in others_list:
            src = other_sources.get(f.pk)
            f.primary_source_url = src[0] if src else ""
            f.primary_source_label = src[1] if src else ""
    status_code = more.pop("status_code", None)
    fact.game_signal = knowledge.game_signals([fact.pk]).get(fact.pk)
    said, mode = people.said(fact, request.user), editing(request)
    draft = more.get("edit_draft") or {}
    locked_by = ""
    if mode:
        holder = TaxonEditLock.active_holder(fact.subject)
        if holder and holder.locked_by_id != request.user.pk:
            locked_by = people.shown_name(holder.locked_by.username)
    can_validate_this = people.can_edit_section(request.user, fact.section)
    can_edit_branch = scoped_access.can_edit_subject_section(request.user, fact.subject, fact.section)
    can_edit_this = scoped_access.can_edit_fact(request.user, fact)
    can_see_flags = people.is_editor(request.user) or can_validate_this or can_edit_branch
    live_and_unlocked = mode and fact.in_release and not fact.removed and not locked_by
    can_validate = live_and_unlocked and can_validate_this
    can_edit = live_and_unlocked and can_edit_this
    validated_locked_for_user = live_and_unlocked and can_edit_branch and not can_validate_this and bool(fact.validated)
    open_flag = bool(request.GET.get("flag") or more.get("draft_reason"))
    fact_boxes = (
        boxes(fact.predicate, fact.section, {**edits.parts_of(fact), **draft})
        if can_edit and fact.predicate in SENTENCES
        else []
    )
    raw_kind = draft.get("kind", "")
    if fact_boxes:
        edit_kind = raw_kind if raw_kind in ("correct", "source", "remove") else "correct"
    else:
        edit_kind = "remove" if raw_kind == "remove" else "source"
    source_open = edit_kind == "source" or any(
        (draft.get(k) or "").strip() for k in ("source", "citation", "where")
    )
    return _no_store_fragment(render(request, "beetles/includes/fact_card.html", {
        "fact": fact, "others": others_list,
        "shown": SOURCES_SHOWN if every and not request.GET.get("all") else max(n.values(), default=0), "every": every,
        "sources": listed[True], "n_sources": n.get(True, 0), "against": listed[False], "n_against": n.get(False, 0),
        "by_computer": evidence.filter(by_computer=True).exists(), **said, "editing": mode, "edits": edits.about(fact, request.user, mode),
        "locked_by": locked_by, "can_edit": can_edit, "can_validate": can_validate,
        "validated_locked_for_user": validated_locked_for_user, "can_see_flags": can_see_flags, "open_flag": open_flag,
        "code": edits.code_of(fact),
        "boxes": fact_boxes,
        "edit_kind": edit_kind,
        "source_open": source_open,
        "sources_search_url": f"{reverse('fact_add')}?{urlencode({'taxon': fact.subject})}&sources_q=" if can_edit else "",
        **more,
    }, status=status_code if status_code is not None else (400 if more.get("error") else 200)))


def _changed(request, fact, change):
    """Try a change and answer with the fact's pop-up as it is now; when refused, with the reason and the typed text."""
    try:
        change()
    except people.Refused as e:
        return card(request, fact, error=str(e), draft=request.POST.get("text", ""), draft_reason=request.POST.get("reason", ""))
    return card(request, fact)


@area_required(FACTS_VOTE)
@require_POST
def fact_vote(request, fact_id):
    fact, sent = get_fact(fact_id), request.POST
    return _changed(request, fact, lambda: people.vote(
        fact, request.user, sent.get("says", "?"), sent.get("reason", ""), sent.get("text", "")))


@area_required(FACTS_COMMENT)
@require_POST
def fact_comment(request, fact_id):
    fact = get_fact(fact_id)
    return _changed(request, fact, lambda: people.comment(fact, request.user, request.POST.get("text", "")))


@area_required((FACTS_COMMENT, FACTS))
@require_POST
def comment_hide(request, comment_id):
    """Hide a comment (the writer, or an editor with a reason), or show it again (an editor)."""
    comment = get_object_or_404(KnowledgeComment.objects.select_related("fact"), pk=comment_id)
    fact = get_fact(comment.fact_id)
    if request.POST.get("show"):
        return _changed(request, fact, lambda: people.show_again(comment, request.user))
    return _changed(request, fact, lambda: people.hide(comment, request.user, request.POST.get("reason", "")))


@area_required(FACTS)
@require_POST
def group_open(request, rank, name):
    """Let people vote and comment on a group's facts and those of everything in it, or stop it. Votes are kept."""
    name = _group(rank, name)
    if request.POST.get("open"):
        KnowledgeOpenGroup.objects.get_or_create(subject=f"{rank}:{name}", defaults={"opened_by": request.user})
    else:
        KnowledgeOpenGroup.objects.filter(subject=f"{rank}:{name}").delete()
    taxonomy_cache.bump_facts_version()
    if request.POST.get("panel") == "1":
        return JsonResponse({"ok": True})
    return redirect(reverse("group_page", args=[rank, name]) + "?edit=1")   # the box is on the Edit side


class Echo:
    def write(self, value):
        return value


def _csv_rows(subjects, version):
    """Lines of the file, a few hundred facts at a time, so a tribe of a thousand species does not fill the memory."""
    writer = csv.writer(Echo(), lineterminator="\r\n")
    yield "﻿" + writer.writerow(CSV_COLUMNS)   # the byte order mark lets Excel read the accents
    names = dict(KnowledgeTaxon.objects.filter(pk__in=subjects).values_list("subject", "name"))
    labels = dict(KnowledgeFact.Section.choices)
    for start in range(0, len(subjects), 20):
        facts = edits.put_on(KnowledgeFact.objects.filter(subject__in=subjects[start:start + 20], in_release=True)
                             .order_by("subject", "section", "-works", "label"), subject__in=subjects[start:start + 20])
        people.add_votes(facts, None, subject__in=subjects[start:start + 20])
        sources = {}
        for fact_id, supports, citation, url in (
                KnowledgeEvidence.objects.filter(fact__in=[f.pk for f in facts], supports=True)
                .values_list("fact_id", "supports", "source__citation", "url")):
            sources.setdefault(fact_id, []).append((citation, url))
        for f in facts:
            said = sources.get(f.pk, [])
            yield writer.writerow([
                f.pk, f.subject, names.get(f.subject, ""), labels.get(f.section, f.section), cell(f.group), cell(f.label),
                cell(f.aspect), f.sex, cell(f.statement), f.level, f.works, f.against, "yes" if f.disputed else "", f.agree, f.question,
                "added" if f.by_people else "corrected" if f.edited else "validated" if f.validated else "",
                cell(" | ".join(c for c, _ in said)), " | ".join(u for _, u in said if u), version])


def _download(subjects, name):
    loaded = knowledge.release()
    if loaded is None:
        raise Http404("No facts are loaded")
    response = StreamingHttpResponse(_csv_rows(subjects, loaded.version), content_type="text/csv; charset=utf-8")
    stamp = timezone.localtime().strftime("%Y%m%d")
    response["Content-Disposition"] = f'attachment; filename="{slugify(name)}_facts_{stamp}.csv"'
    return response


@area_required(TAXONOMY_DOWNLOAD)
@require_GET
def species_csv(request, species_id):
    taxon = get_object_or_404(Taxon, valid_species_id=species_id)
    return _download([knowledge.species_subject(species_id)], taxon.scientific_name)


@area_required(TAXONOMY_BROWSE)
@require_GET
def group_shared(request, rank, name):
    """Supporting sources and species records behind a higher-taxon shared fact or map country, for the pop-up."""
    name, asked = _group(rank, name), {one: request.GET.get(one, "") for one in ("kind", "level", "value", "character", "sex", "code")}
    found = knowledge.sharing(rank, name, **asked)
    if not found["has"]:
        raise Http404("Nothing shared")
    shown = knowledge.SHARING_SHOWN
    shown_has = found["has"][:shown]
    src_map = knowledge.primary_sources([fact_id for _, fact_id in shown_has])
    has_items = [
        {
            "species": sp,
            "fact": fact_id,
            "source_url": src_map[fact_id][0] if fact_id in src_map else "",
            "source_label": src_map[fact_id][1] if fact_id in src_map else "",
        }
        for sp, fact_id in shown_has
    ]
    mode = editing(request)
    shared_section = {"hosts": "hosts", "fungi": "fungi", "enemies": "organisms", "places": "places", "traits": "traits"}.get(asked["kind"], "")
    can_edit_shared = mode and shared_section in scoped_access.editable_sections_for_subject(request.user, f"{rank}:{name}")
    return _no_store_fragment(render(request, "beetles/includes/fact_sharing.html", {
        "rank": rank, "name": name, "about": found["about"], "value": asked["value"] or asked["code"], "italic": asked["level"] in ("genus", "species"), "sex": asked["sex"],
        "sources": found["sources"], "n_sources": len(found["sources"]),
        "has": shown_has, "has_items": has_items, "n_has": len(found["has"]), "others": found["others"][:shown], "n_others": len(found["others"]),
        "editing": mode, "can_edit_shared": can_edit_shared}))


@area_required(TAXONOMY_DOWNLOAD)
@require_GET
def group_csv(request, rank, name):
    """The group and every species in it. Not for a subfamily: that is nearly the whole release."""
    if rank == "subfamily":
        raise Http404("Too large")
    name = _group(rank, name)
    species = Taxon.objects.filter(**{rank: name}).order_by("scientific_name").values_list("valid_species_id", flat=True)
    return _download([f"{rank}:{name}"] + [knowledge.species_subject(s) for s in species], name)


def _votes_rows():
    writer = csv.writer(Echo(), lineterminator="\r\n")
    yield "\ufeff" + writer.writerow(VOTES_COLUMNS)
    reasons = dict(KnowledgeVote.Reason.choices)
    for v in KnowledgeVote.objects.select_related("fact", "user").order_by("updated_at").iterator(chunk_size=500):
        yield writer.writerow([timezone.localtime(v.updated_at).strftime("%Y-%m-%d %H:%M"), cell(people.shown_name(v.user.username)),
                               "agree" if v.agrees else "question", reasons.get(v.reason, ""), "", "", *_fact_cells(v.fact)])
    comments = KnowledgeComment.objects.exclude(hidden_at__isnull=False, hidden_reason="")   # not those a writer took away
    for c in comments.select_related("fact", "user").order_by("created_at").iterator(chunk_size=500):
        yield writer.writerow([timezone.localtime(c.created_at).strftime("%Y-%m-%d %H:%M"),
                               cell(people.shown_name(c.user.username)) if c.user else "", "", "", cell(c.text), cell(c.hidden_reason),
                               *_fact_cells(c.fact)])


def _fact_cells(fact):
    return [fact.pk, fact.subject, fact.get_section_display(), fact.statement or fact.label]


@area_required(FACTS)
@require_GET
def votes_csv(request):
    """Every vote and comment: what the next release of the knowledge graph can learn from."""
    response = StreamingHttpResponse(_votes_rows(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="votes_and_comments_{timezone.localtime().strftime("%Y%m%d")}.csv"'
    return response
