"""
Changing the facts on the species and group pages (knowledge_edits.py), and the list of changes. Only editors (the "facts"
area) change facts here; everybody with an account can read the list.

    POST /taxonomy/facts/<fact id>/edit/     editors: correct a fact, add a source to it, or remove it (from its pop-up)
    /taxonomy/edits/add/?taxon=species:1733  editors: the form for a new fact, and sending it
    /taxonomy/edits/                         every change: waiting, accepted, declined, undone (?taxon=genus:Ips: that page's)
    /taxonomy/edits/?status=questioned       editors: the facts people question, the most questioned first
    POST /taxonomy/edits/decide/             editors: accept, decline or undo one or many; writers: take one back
    /taxonomy/edits/changes.csv              editors: all changes, for the next release of the knowledge graph
"""
import csv
import json
from collections import defaultdict
from urllib.parse import quote

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import Http404, HttpResponseBadRequest, JsonResponse, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import dateformat, timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_GET, require_POST

from . import knowledge_edits as edits, scoped_access, taxon_links
from .areas import FACT_EDIT_AREAS, FACTS, LABELS, TAXONOMY_BROWSE, TAXONOMY_EDIT_AREAS, area_required
from .knowledge_models import KnowledgeComment, KnowledgeEdit, KnowledgeSource, KnowledgeVote, TaxonEditLock
from .knowledge_people import Refused, SECTION_AREAS, can_edit_any_facts, can_edit_section, is_editor, shown_name
from .knowledge_sheet import cell
from .knowledge_views import Echo, _no_store_fragment, card, get_fact, tree_at
from .knowledge_words import ADD, ADDABLE, WRITTEN, boxes
from .site_sections import TAB_CURRENT_KEY, TAB_URLS_KEY

Status = KnowledgeEdit.Status
PER_PAGE = 50
AT_ONCE = 200
IN_POPUP = "beetles/includes/fact_needs_access.html"   # what an account without the area is told, inside the pop-up
TYPED = ("source", "citation", "where", "note")
CHANGES_COLUMNS = ["date", "person", "kind", "status", "fact_id", "taxon_id", "taxon", "relation", "statement",
                   *(f"{when}_{part}" for part in WRITTEN for when in ("old", "new")),
                   "source_doi", "source_url", "citation", "page", "note", "decided", "decided_by", "decision"]


def _plain(sent):
    """What was sent, without the character that a database cannot keep."""
    return {name: value.replace("\x00", "") for name, value in sent.dict().items()}


def _typed(request):
    return {one: request.POST[one] for one in WRITTEN if one in request.POST}


def _lock_payload(request):
    """Read subject (and optional flags) from form POST or JSON body."""
    if request.POST:
        return {k: v.replace("\x00", "").strip() for k, v in request.POST.items()}
    if request.body:
        try:
            data = json.loads(request.body.decode("utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v or "").replace("\x00", "").strip() for k, v in data.items()}
        except (ValueError, UnicodeDecodeError):
            pass
    return {}


@scoped_access.area_or_scoped_required(FACT_EDIT_AREAS, scoped_access.has_any_taxon_assignment, on_denied="json")
@require_POST
def taxon_edit_lock(request):
    """Acquire or refresh an editing lock for a taxon subject, or return 409 if another editor holds it."""
    payload = _lock_payload(request)
    subject = payload.get("subject", "")
    if not can_edit_any_facts(request.user) and not scoped_access.can_edit_subject_any(request.user, subject):
        return JsonResponse({"ok": False, "error": "You do not have permission to edit this taxon."}, status=403)
    if not subject or edits.taxon_name(subject) is None:
        return JsonResponse({"ok": False, "error": "Invalid taxon."}, status=400)
    for _ in range(2):
        try:
            with transaction.atomic():
                TaxonEditLock.cleanup_expired_locks()
                lock = (
                    TaxonEditLock.objects.select_for_update()
                    .select_related("locked_by")
                    .filter(subject=subject)
                    .first()
                )
                if lock is None:
                    TaxonEditLock.objects.create(subject=subject, locked_by=request.user)
                    return JsonResponse({"ok": True, "subject": subject, "locked_by": shown_name(request.user.username), "own": True})
                if lock.is_expired():
                    lock.locked_by = request.user
                    lock.locked_at = timezone.now()
                    lock.save(update_fields=["locked_by", "locked_at", "updated_at"])
                    return JsonResponse({"ok": True, "subject": subject, "locked_by": shown_name(request.user.username), "own": True})
                if lock.locked_by_id == request.user.pk:
                    lock.save(update_fields=["updated_at"])
                    return JsonResponse({"ok": True, "subject": subject, "locked_by": shown_name(request.user.username), "own": True})
                holder = shown_name(lock.locked_by.username)
                return JsonResponse(
                    {"ok": False, "subject": subject, "locked_by": holder, "error": f"Locked for editing by {holder}."},
                    status=409,
                )
        except IntegrityError:
            continue
    return JsonResponse({"ok": False, "error": "Could not acquire editing lock. Please try again."}, status=409)


@scoped_access.area_or_scoped_required(FACT_EDIT_AREAS, scoped_access.has_any_taxon_assignment, on_denied="json")
@require_POST
def taxon_edit_unlock(request):
    """Release the current user's editing lock for a taxon subject (or all their locks)."""
    payload = _lock_payload(request)
    subject = payload.get("subject", "")
    if subject:
        TaxonEditLock.objects.filter(subject=subject, locked_by=request.user).delete()
    elif payload.get("all") == "1":
        TaxonEditLock.objects.filter(locked_by=request.user).delete()
    return JsonResponse({"ok": True})


@scoped_access.area_or_scoped_required(FACT_EDIT_AREAS, scoped_access.has_any_taxon_assignment, page=IN_POPUP)
@require_POST
def fact_edit(request, fact_id):
    """An editor (global or scoped taxon branch) corrects a fact, adds a source to it, or removes it."""
    fact, kind = get_fact(fact_id), request.POST.get("kind", "")
    if not scoped_access.can_edit_fact(request.user, fact, check_db=True):
        area_key = SECTION_AREAS.get(fact.section, FACTS)
        return _no_store_fragment(render(
            request, IN_POPUP,
            {"area": LABELS.get(area_key, area_key), "can_request": True},
            status=403,
        ))
    holder = TaxonEditLock.active_holder(fact.subject)
    if holder and holder.locked_by_id != request.user.pk:
        who = shown_name(holder.locked_by.username)
        return card(
            request, fact,
            error=f"This taxon is currently locked for editing by {who}.",
            edit_draft=request.POST.dict(),
            status_code=409,
        )
    said = {one: request.POST.get(one, "") for one in TYPED}
    if kind == KnowledgeEdit.Kind.REMOVE:
        said = {"note": said["note"]}   # the boxes for a source are not shown then
    try:
        edits.suggest(request.user, kind, fact=fact, typed=_typed(request), seen=request.POST.get("seen", ""), **said)
    except edits.OutOfDate as e:   # the boxes show what it says now; the rest of what was typed stays
        return card(request, fact, error=str(e), edit_draft={"kind": kind, **said})
    except Refused as e:
        return card(request, fact, error=str(e), edit_draft=request.POST.dict())
    return card(request, get_fact(fact_id), changed=True, done="Saved.")


def _wants_json(request, payload):
    if payload.get("card"):
        return False
    accept = request.headers.get("Accept") or ""
    ctype = request.content_type or ""
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in accept
        or ctype.startswith("application/json")
    )


@area_required(TAXONOMY_EDIT_AREAS, IN_POPUP)
@require_POST
def fact_validate(request, fact_id):
    """An editor validates or unvalidates a fact (accepts action=validate or action=unvalidate)."""
    fact = get_fact(fact_id)
    payload = _lock_payload(request)
    as_json = _wants_json(request, payload)
    if not can_edit_section(request.user, fact.section):
        area_key = SECTION_AREAS.get(fact.section, FACTS)
        area_label = LABELS.get(area_key, area_key)
        if as_json:
            return JsonResponse(
                {"ok": False, "error": f"You do not have permission to validate facts in {area_label}."},
                status=403,
            )
        return _no_store_fragment(render(
            request, IN_POPUP,
            {"area": area_label, "can_request": True},
            status=403,
        ))

    action = (payload.get("action") or "").lower()
    note = payload.get("note", "")
    if action not in ("validate", "unvalidate"):
        msg = "Please specify action=validate or action=unvalidate."
        if as_json:
            return JsonResponse({"ok": False, "error": msg}, status=400)
        return card(request, fact, error=msg, status_code=400)

    try:
        if action == "validate":
            edits.validate_fact(fact, request.user, note=note)
            done = "Validated."
        else:
            edits.unvalidate_fact(fact, request.user, note=note)
            done = "Validation removed."
    except edits.Locked as e:
        if as_json:
            return JsonResponse({"ok": False, "error": str(e)}, status=409)
        return card(request, fact, error=str(e), status_code=409)
    except Refused as e:
        if as_json:
            return JsonResponse({"ok": False, "error": str(e)}, status=400)
        return card(request, fact, error=str(e), status_code=400)

    fresh = get_fact(fact_id)
    if as_json:
        val = fresh.validated
        val_by = fresh.validated_by_name or ""
        val_at = fresh.validated_at
        val_at_display = dateformat.format(timezone.localtime(val_at), "j M Y") if val_at else ""
        title = (
            f"Validated by {val_by or 'an editor'}" + (f" on {val_at_display}" if val_at_display else "")
            if val
            else ""
        )
        return JsonResponse({
            "ok": True,
            "fact_id": fresh.fact_id,
            "validated": bool(val),
            "validated_by": val_by,
            "validated_at": val_at.isoformat() if val_at else None,
            "validated_at_display": val_at_display,
            "title": title,
            "message": done,
        })
    return card(request, fresh, changed=True, done=done)


def _search_sources_json(raw_query: str) -> JsonResponse:
    """Return up to 10 existing KnowledgeSource records matching all space-separated tokens."""
    q = " ".join((raw_query or "").replace("\x00", "").split()).strip()
    if len(q) < 2:
        return JsonResponse({"sources": []})
    qs = KnowledgeSource.objects.all()
    for token in q.split()[:4]:
        qs = qs.filter(Q(citation__icontains=token) | Q(doi__icontains=token) | Q(url__icontains=token))
    rows = qs.order_by(F("year").desc(nulls_last=True), "citation")[:10]
    return JsonResponse({
        "sources": [
            {
                "source_id": s.source_id,
                "doi": s.doi or "",
                "url": s.url or "",
                "citation": s.citation or "",
                "year": s.year,
            }
            for s in rows
        ]
    })


@scoped_access.area_or_scoped_required(FACT_EDIT_AREAS, scoped_access.has_any_taxon_assignment, page=IN_POPUP)
def fact_add(request):
    """An editor adds a fact. Two steps in one pop-up: which kind of fact, then the form for it."""
    sent = _plain(request.POST if request.method == "POST" else request.GET)
    subject = sent.get("taxon", "")
    allowed_sections = scoped_access.editable_sections_for_subject(request.user, subject)
    if not can_edit_any_facts(request.user) and not allowed_sections:
        if request.method == "GET" and "sources_q" in request.GET:
            return JsonResponse({"error": "Permission denied."}, status=403)
        return _no_store_fragment(render(
            request, IN_POPUP,
            {"area": LABELS.get(FACTS, FACTS), "can_request": True},
            status=403,
        ))
    name = edits.taxon_name(subject)
    if name is None:
        raise Http404("No such species or group")
    if request.method == "GET" and "sources_q" in request.GET:
        return _search_sources_json(sent.get("sources_q", ""))
    kind = ADD.get(sent.get("predicate", ""))
    if kind and kind.section not in allowed_sections:
        area_key = SECTION_AREAS.get(kind.section, FACTS)
        return _no_store_fragment(render(
            request, IN_POPUP,
            {"area": LABELS.get(area_key, area_key), "can_request": True},
            status=403,
        ))
    allowed_kinds = [one for one in ADDABLE if one.section in allowed_sections]
    holder = TaxonEditLock.active_holder(subject)
    locked_by = shown_name(holder.locked_by.username) if (holder and holder.locked_by_id != request.user.pk) else ""
    sources_search_url = f"{reverse('fact_add')}?{urlencode({'taxon': subject})}&sources_q="
    context = {
        "subject": subject,
        "name": name,
        "kind": kind,
        "kinds": allowed_kinds,
        "locked_by": locked_by,
        "sources_search_url": sources_search_url,
    }
    if request.method == "POST":
        if locked_by:
            context.update(error=f"This taxon is currently locked for editing by {locked_by}.", draft=sent)
            if kind:
                context["boxes"] = boxes(kind.predicate, kind.section, context.get("draft"))
            return _no_store_fragment(render(request, "beetles/includes/fact_add.html", context, status=409))
        try:
            edit = edits.suggest(request.user, KnowledgeEdit.Kind.ADD, subject=subject, predicate=sent.get("predicate", ""),
                                 typed=_typed(request), **{one: sent.get(one, "") for one in TYPED})
        except Refused as e:
            context.update(error=str(e), draft=sent)
        else:
            return card(request, get_fact(edit.fact_id), done="Added.", changed=True)
    if kind:
        context["boxes"] = boxes(kind.predicate, kind.section, context.get("draft"))
    return _no_store_fragment(render(request, "beetles/includes/fact_add.html", context, status=400 if context.get("error") else 200))


@area_required(TAXONOMY_BROWSE)
@require_GET
def changes(request):
    """Edit facts workspace: Flagged for review + Waiting queues (historical logs live on Data, still addressable via ?status=)."""
    sent = _plain(request.GET)
    editor, taxon, mine = is_editor(request.user), sent.get("taxon", ""), sent.get("mine", "")
    taxon_name = edits.taxon_name(taxon) if taxon else ""
    rows = KnowledgeEdit.objects.all()
    if taxon:
        rows = rows.filter(subject=taxon)
    if mine:
        rows = rows.filter(user=request.user)
    count = dict(rows.order_by().values_list("status").annotate(n=Count("pk")))
    again = rows.exclude(check_again="")
    again_count = again.count()
    accepted_count = count.get("accepted", 0) + count.get("taken", 0)
    asked = Paginator(edits.questioned(**({"subject": taxon} if taxon else {})), PER_PAGE)

    if editor and not mine:
        tabs = [("questioned", "Flagged for review", asked.count), ("waiting", "Waiting", count.get("waiting", 0))]
        if again_count:
            tabs.append(("again", "Check again", again_count))
        valid_statuses = {key for key, _, _ in tabs} | {"accepted", "declined", "undone"}
    else:
        tabs = [
            ("waiting", "Waiting", count.get("waiting", 0)),
            ("accepted", "Accepted", accepted_count),
            ("declined", "Declined", count.get("declined", 0)),
            ("undone", "Undone", count.get("undone", 0)),
        ]
        if again_count:
            tabs.insert(1, ("again", "Check again", again_count))
        valid_statuses = {key for key, _, _ in tabs}

    status = request.GET.get("status", "")
    if status not in valid_statuses:
        if editor and not mine:
            if asked.count:
                status = "questioned"
            elif count.get("waiting", 0):
                status = "waiting"
            elif again_count:
                status = "again"
            elif accepted_count:
                status = "accepted"
            else:
                status = "questioned"
        else:
            status = next((key for key, _, n in tabs if n), "waiting")

    is_history_view = editor and not mine and status in ("accepted", "declined", "undone")
    if status == "again":
        rows = again
    elif status != "questioned":
        rows = rows.filter(status__in=["accepted", "taken"] if status == "accepted" else [status])
    rows = rows.select_related("fact", "user", "decided_by").order_by(
        *(["created_at", "id"] if status == "waiting" else ["-decided_at", "-id"]))   # who waits longest comes first
    page = (asked if status == "questioned" else Paginator(rows, PER_PAGE)).get_page(request.GET.get("page"))
    if status == "questioned":
        _questioned(page.object_list)
    else:
        edits.described(page.object_list, request.user, editor)
    keep = {key: value for key, value in (("taxon", taxon), ("mine", mine)) if value}
    link = page_of(taxon) if taxon_name else ""
    history_tabs = [
        ("accepted", "Accepted", accepted_count, urlencode({**keep, "status": "accepted"})),
        ("declined", "Declined", count.get("declined", 0), urlencode({**keep, "status": "declined"})),
        ("undone", "Undone", count.get("undone", 0), urlencode({**keep, "status": "undone"})),
    ]
    return render(request, "beetles/fact_changes.html", {
        # The section's tabs (site_sections.py): Browse leads to the browser at the taxon these updates are about. Edit
        # is the editors' tab; for everybody else this list is something to read, so Browse stays the current one.
        TAB_URLS_KEY: {"browse": f"{reverse('taxonomy_browser')}?{tree_at(taxon)}" if link else ""},
        TAB_CURRENT_KEY: "edit" if editor else "browse",
        "page_obj": page, "edits": page.object_list, "editor": editor, "status": status, "taxon": taxon, "mine": mine,
        "tabs": [(key, label, n, urlencode({**keep, "status": key})) for key, label, n in tabs],
        "history_tabs": history_tabs, "is_history_view": is_history_view,
        "base_params": urlencode({**keep, "status": status}), "taxon_name": taxon_name or "",
        "taxon_link": link, "here": request.get_full_path()})


def _questioned(facts):
    """Ready for the Flagged for review queue: each fact as the pages word it now, its reasons, notes, and edit links."""
    facts = list(facts)
    if not facts:
        return
    fact_ids = [fact.pk for fact in facts]
    notes_by_fact = defaultdict(list)
    for c in (
        KnowledgeComment.objects.filter(fact_id__in=fact_ids, hidden_at__isnull=True)
        .select_related("user")
        .order_by("-created_at")
    ):
        notes_by_fact[c.fact_id].append((shown_name(c.user.username) if c.user else "a former member", c.text))
    for fact in edits.put_on(facts, fact__in=fact_ids):
        fact.says = fact.statement or fact.label
        fact.reasons = [(words, n) for key, words in KnowledgeVote.Reason.choices if (n := getattr(fact, f"q_{key}"))]
        fact.notes = notes_by_fact.get(fact.pk, [])
        fact.browser_link = f"{reverse('taxonomy_edit')}?{tree_at(fact.subject)}"
        if fact.subject.startswith("species:"):
            fact.link = f"{fact.browser_link}#fact={quote(fact.pk, safe='')}"
        else:
            fact.link = f"{page_of(fact.subject)}?edit=1#fact={quote(fact.pk, safe='')}"


def page_of(subject):
    kind, _, name = subject.partition(":")
    return taxon_links.species_browser_url(name) if kind == "species" else reverse("group_page", args=[kind, name])


@area_required(TAXONOMY_BROWSE)
@require_POST
def decide(request):
    """One or many edits: accept, decline (with a reason), undo, keep (after a new release), or take back one's own.
    Sent from the list, or with ``card`` from a fact's pop-up, which is then shown again."""
    what, note = request.POST.get("do", ""), request.POST.get("why", "")
    ids = [int(one) for one in request.POST.getlist("edit") if one.isdecimal() and len(one) < 16][:AT_ONCE]
    some = list(KnowledgeEdit.objects.filter(pk__in=ids).exclude(status=Status.DRAFT).select_related("fact").order_by("pk"))   # the oldest goes first
    error, done = "", ""
    try:
        if what == "take_back":
            for edit in some:
                edits.take_back(edit, request.user)
            done = "Taken back."
        elif not is_editor(request.user):
            raise Refused("Only an editor can decide about an update.")
        elif what not in ("accept", "decline", "undo", "keep"):
            return HttpResponseBadRequest("Unknown action")
        elif not some:
            raise Refused("Please tick the updates first.")
        else:
            refused = (edits.accept(some, request.user, note) if what == "accept" else edits.decline(some, request.user, note)
                       if what == "decline" else edits.undo(some, request.user, note) if what == "undo"
                       else edits.keep(some, request.user))
            n = len(some) - len(refused)
            done = {"accept": "Accepted", "decline": "Declined", "undo": "Undone", "keep": "Kept"}[what] + (f" ({n})." if len(some) > 1 else ".")
            if refused:
                error, done = " ".join(dict.fromkeys(f"{edit.name}: {why}" for edit, why in refused[:5])), done if n else ""
    except Refused as e:
        error = str(e)
    if request.POST.get("card"):
        return card(request, get_fact(request.POST["card"]), error=error, done=done, changed=bool(done) and what in ("accept", "undo"))
    if error:
        messages.error(request, error)
    if done:
        messages.success(request, done)
    back = request.POST.get("next", "")
    safe = back.startswith("/") and url_has_allowed_host_and_scheme(back, {request.get_host()})
    return redirect(back if safe else reverse("fact_changes"))


def _changes_rows():
    writer = csv.writer(Echo(), lineterminator="\r\n")
    yield "\ufeff" + writer.writerow(CHANGES_COLUMNS)
    rows = KnowledgeEdit.objects.exclude(status=Status.DRAFT).select_related("fact", "user", "decided_by").order_by("created_at", "id")
    for edit in rows.iterator(chunk_size=500):
        before = edit.before if edit.kind == "correct" else {}
        after = {} if edit.kind == "validate" else edit.after
        yield writer.writerow([cell(str(one)) for one in [
            _minute(edit.created_at), shown_name(edit.user.username) if edit.user else "", edit.get_kind_display(),
            edit.get_status_display(), edit.fact_id or "", edit.subject, edit.name, edit.predicate, edits.says(edit),
            *(which.get(part, "") for part in WRITTEN for which in (before, after)),
            edit.doi, edit.url, edit.citation, edit.where, edit.note, _minute(edit.decided_at),
            shown_name(edit.decided_by.username) if edit.decided_by else "", edit.decision_note]])


def _minute(when):
    return timezone.localtime(when).strftime("%Y-%m-%d %H:%M") if when else ""


@area_required(FACTS)
@require_GET
def changes_csv(request):
    response = StreamingHttpResponse(_changes_rows(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="updates_{timezone.localtime().strftime("%Y%m%d")}.csv"'
    return response
