"""
What people say about the facts: True or Untrue, and comments.

Anyone with an account can vote and comment on the facts of a group that is open (KnowledgeOpenGroup). Votes are shown
beside a fact and never change it. Editors (the "facts" area, areas.py) open groups and hide comments; nothing is deleted.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .areas import FACTS, has_area
from .knowledge_models import KnowledgeComment, KnowledgeOpenGroup, KnowledgeVote
from .models import Taxon
from .player_names import shown_name

RANKS = ("subfamily", "tribe", "subtribe", "genus")
COMMENTS_PER_HOUR = 30
LONGEST_COMMENT = 2000


class Refused(Exception):
    """Not saved; the message says why."""


def is_editor(user):
    return has_area(user, FACTS)


# --- which groups are open -------------------------------------------------------------------------------------------

def groups_of(subject):
    """A taxon and the groups it is in: "species:1733" -> ["subfamily:Scolytinae", "tribe:Ipini", "genus:Ips"]."""
    kind, _, name = subject.partition(":")
    if kind != "species" and kind not in RANKS:
        return []
    taxon = Taxon.objects.filter(**{"valid_species_id" if kind == "species" else kind: name}).first()
    ranks = RANKS if kind == "species" else RANKS[:RANKS.index(kind) + 1]
    return [f"{rank}:{getattr(taxon, rank)}" for rank in ranks if taxon and getattr(taxon, rank)]


def opened(subject):
    """The group through which people may vote on this taxon's facts, or None while it is closed."""
    return KnowledgeOpenGroup.objects.filter(pk__in=groups_of(subject)).first()


# --- voting and commenting -------------------------------------------------------------------------------------------

@transaction.atomic
def vote(fact, user, says, reason="", text=""):
    """Save "true" or "untrue" (with why), or take the vote back with "". Text sent with a vote becomes a comment."""
    _check_open(fact)
    if says not in ("true", "untrue", ""):
        raise Refused("Please pick True or Untrue.")
    if says == "untrue":
        if reason not in KnowledgeVote.Reason.values:
            raise Refused("Please say why it is untrue.")
        if reason == KnowledgeVote.Reason.OTHER and not text.strip():
            raise Refused("Please write what is untrue about it.")
    if says and text.strip():
        comment(fact, user, text)
    if says:
        KnowledgeVote.objects.update_or_create(
            fact=fact, user=user, defaults={"true": says == "true", "reason": reason if says == "untrue" else ""})
    else:
        KnowledgeVote.objects.filter(fact=fact, user=user).delete()


def comment(fact, user, text):
    _check_open(fact)
    text = text.replace("\x00", "").strip()
    if not text:
        raise Refused("The comment is empty.")
    if len(text) > LONGEST_COMMENT:
        raise Refused(f"Please keep it under {LONGEST_COMMENT} characters.")
    lately = KnowledgeComment.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(hours=1)).count()
    if lately >= COMMENTS_PER_HOUR:
        raise Refused("That is a lot of comments in one hour. Please try again later.")
    return KnowledgeComment.objects.create(fact=fact, user=user, text=text)


def _check_open(fact):
    if not fact.in_release or opened(fact.subject) is None:
        raise Refused("This fact is not open for votes and comments.")


def hide(comment, user, reason=""):
    """Writers can take their own comment away; an editor can hide anyone's, and says why."""
    if comment.hidden_at:
        return
    if comment.user_id != user.pk:
        if not is_editor(user):
            raise Refused("Only an editor can hide somebody else's comment.")
        if not reason.strip():
            raise Refused("Please say why you hide it.")
    comment.hidden_at, comment.hidden_by, comment.hidden_reason = timezone.now(), user, reason.strip()[:200]
    comment.save(update_fields=["hidden_at", "hidden_by", "hidden_reason"])


def show_again(comment, user):
    if not is_editor(user):
        raise Refused("Only an editor can show a hidden comment again.")
    comment.hidden_at, comment.hidden_by, comment.hidden_reason = None, None, ""
    comment.save(update_fields=["hidden_at", "hidden_by", "hidden_reason"])


# --- showing it ------------------------------------------------------------------------------------------------------

def add_votes(facts, user, **which):
    """Put the votes on each fact: fact.yes, fact.no, and fact.mine (True, False or None). Returns how many of these
    facts have a vote. ``which`` picks the facts: subject="species:1733"."""
    where = {f"fact__{key}": value for key, value in which.items()}
    counts = {row["fact"]: row for row in KnowledgeVote.objects.filter(**where).values("fact").annotate(
        yes=Count("id", filter=Q(true=True)), no=Count("id", filter=Q(true=False)))}
    mine = dict(KnowledgeVote.objects.filter(user=user, **where).values_list("fact", "true")) if user else {}
    for fact in facts:
        row = counts.get(fact.pk, {})
        fact.yes, fact.no, fact.mine = row.get("yes", 0), row.get("no", 0), mine.get(fact.pk)
    return sum(1 for fact in facts if fact.pk in counts)


def said(fact, user):
    """Everything people said about one fact, for its pop-up (includes/fact_people.html)."""
    votes = list(KnowledgeVote.objects.filter(fact=fact).select_related("user").order_by("created_at"))
    editor = is_editor(user)
    by_user = {v.user_id: v for v in votes}
    comments = []
    for one in KnowledgeComment.objects.filter(fact=fact).select_related("user", "hidden_by"):
        one.own = one.user_id == user.pk
        if one.hidden_at and not (one.hidden_reason or editor):
            continue   # the writer removed it
        one.name = shown_name(one.user.username) if one.user else "a former member"
        one.hider = shown_name(one.hidden_by.username) if one.hidden_by else ""
        one.vote = by_user.get(one.user_id)
        comments.append(one)
    for v in votes:
        v.name = shown_name(v.user.username)
    mine = by_user.get(user.pk)
    fact.yes, fact.no = sum(v.true for v in votes), sum(not v.true for v in votes)
    fact.mine = mine.true if mine else None
    return {"open": fact.in_release and opened(fact.subject) is not None, "mine": mine, "editor": editor,
            "said_true": [v for v in votes if v.true], "said_untrue": [v for v in votes if not v.true],
            "comments": comments, "n_comments": sum(not c.hidden_at for c in comments),
            "reasons": KnowledgeVote.Reason.choices, "my_name": shown_name(user.username)}
