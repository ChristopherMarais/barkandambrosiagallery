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
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_GET, require_POST

from . import knowledge_edits as edits
from .areas import FACTS, TAXONOMY_BROWSE, area_required
from .knowledge_models import KnowledgeEdit, KnowledgeVote
from .knowledge_people import Refused, is_editor, shown_name
from .knowledge_sheet import cell
from .knowledge_views import Echo, card, get_fact, tree_at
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


@area_required(FACTS, IN_POPUP)
@require_POST
def fact_edit(request, fact_id):
    """An editor corrects a fact, adds a source to it or removes it. It is on the page at once."""
    fact, kind = get_fact(fact_id), request.POST.get("kind", "")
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


@area_required(FACTS, IN_POPUP)
def fact_add(request):
    """An editor adds a fact. Two steps in one pop-up: which kind of fact, then the form for it."""
    sent = _plain(request.POST if request.method == "POST" else request.GET)
    subject = sent.get("taxon", "")
    name = edits.taxon_name(subject)
    if name is None:
        raise Http404("No such species or group")
    kind = ADD.get(sent.get("predicate", ""))
    context = {"subject": subject, "name": name, "kind": kind, "kinds": ADDABLE}
    if request.method == "POST":
        try:
            edit = edits.suggest(request.user, KnowledgeEdit.Kind.ADD, subject=subject, predicate=sent.get("predicate", ""),
                                 typed=_typed(request), **{one: sent.get(one, "") for one in TYPED})
        except Refused as e:
            context.update(error=str(e), draft=sent)
        else:
            return card(request, get_fact(edit.fact_id), done="Added.", changed=True)
    if kind:
        context["boxes"] = boxes(kind.predicate, kind.section, context.get("draft"))
    return render(request, "beetles/includes/fact_add.html", context, status=400 if context.get("error") else 200)


@area_required(TAXONOMY_BROWSE)
@require_GET
def changes(request):
    """Like the recent changes of Wikipedia: everyone can see who changed what, and why."""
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
    tabs = [("waiting", "Waiting", count.get("waiting", 0)), ("accepted", "Accepted", count.get("accepted", 0) + count.get("taken", 0)),
            ("declined", "Declined", count.get("declined", 0)), ("undone", "Undone", count.get("undone", 0))]
    if n := again.count():
        tabs.insert(1, ("again", "Check again", n))
    asked = Paginator(edits.questioned(**({"subject": taxon} if taxon else {})), PER_PAGE)
    if editor and not mine:   # not an update: what people question on the pages, for an editor to look into
        tabs.append(("questioned", "Questioned", asked.count))
    status = request.GET.get("status", "")
    if status not in [key for key, _, _ in tabs]:
        status = next((key for key, _, n in tabs if n), "waiting")
    if status == "again":
        rows = again
    else:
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
    return render(request, "beetles/fact_changes.html", {
        # The section's tabs (site_sections.py): Browse leads to the browser at the taxon these updates are about. Edit
        # is the editors' tab; for everybody else this list is something to read, so Browse stays the current one.
        TAB_URLS_KEY: {"browse": f"{reverse('taxonomy_browser')}?{tree_at(taxon)}" if link else ""},
        TAB_CURRENT_KEY: "edit" if editor else "browse",
        "page_obj": page, "edits": page.object_list, "editor": editor, "status": status, "taxon": taxon, "mine": mine,
        "tabs": [(key, label, n, urlencode({**keep, "status": key})) for key, label, n in tabs],
        "base_params": urlencode({**keep, "status": status}), "taxon_name": taxon_name or "",
        "taxon_link": link, "here": request.get_full_path()})


def _questioned(facts):
    """Ready for the list: each fact as the pages word it now, its reasons as [(words, how many)], and the address that
    opens its taxon's page on the Edit side at this fact (taxon_facts.js reads #fact=)."""
    for fact in edits.put_on(facts, fact__in=[fact.pk for fact in facts]):
        fact.says = fact.statement or fact.label
        fact.reasons = [(words, n) for key, words in KnowledgeVote.Reason.choices if (n := getattr(fact, f"q_{key}"))]
        fact.link = f"{page_of(fact.subject)}?edit=1#fact={quote(fact.pk, safe='')}"


def page_of(subject):
    kind, _, name = subject.partition(":")
    return reverse("species_page", args=[name]) if kind == "species" else reverse("group_page", args=[kind, name])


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
        yield writer.writerow([cell(str(one)) for one in [
            _minute(edit.created_at), shown_name(edit.user.username) if edit.user else "", edit.get_kind_display(),
            edit.get_status_display(), edit.fact_id or "", edit.subject, edit.name, edit.predicate, edits.says(edit),
            *(which.get(part, "") for part in WRITTEN for which in (before, edit.after)),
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
