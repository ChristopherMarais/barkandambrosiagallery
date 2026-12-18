"""
What people say about the facts: they agree with one or question it, and comment.

Anyone with an account can vote and comment on the facts of a group that is open (KnowledgeOpenGroup). Votes are shown
beside a fact and never change it. After an editor corrects a fact, only votes given since then count: the others were
about what it said before. Editors (the "facts" area, areas.py) open groups and hide comments; nothing is deleted.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .areas import (
    FACTS, FACTS_DNA, FACTS_FUNGI, FACTS_HOSTS, FACTS_ORGANISMS, FACTS_PLACES, FACTS_SIZE, FACTS_TRAITS, has_area,
)
from .knowledge_load import RANKS
from .knowledge_models import KnowledgeComment, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from .models import Taxon
from .player_names import shown_name

COMMENTS_PER_HOUR = 30
LONGEST_COMMENT = 2000


# What each reason to question a fact means, shown under it
HINTS = {
    KnowledgeVote.Reason.NOT_IN_SOURCE: "The source says something else",
    KnowledgeVote.Reason.DOUBTFUL: "The source says it, but it does not look right",
    KnowledgeVote.Reason.NEEDS_DETAIL: "For example, only one sex or one region",
    KnowledgeVote.Reason.BETTER_SOURCE: "It may be right, but this source is weak",
    KnowledgeVote.Reason.OTHER: "Please explain in the comment",
}

# Canonical (value, label, hint) options shared across Taxonomy Browser, Fact Check, and Morphology
REASONS = tuple((r.value, r.label, HINTS[r]) for r in KnowledgeVote.Reason)


class Refused(Exception):
    """Not saved; the message says why."""


SECTION_AREAS = {
    KnowledgeFact.Section.HOSTS: FACTS_HOSTS,
    KnowledgeFact.Section.FUNGI: FACTS_FUNGI,
    KnowledgeFact.Section.ORGANISMS: FACTS_ORGANISMS,
    KnowledgeFact.Section.PLACES: FACTS_PLACES,
    KnowledgeFact.Section.SIZE: FACTS_SIZE,
    KnowledgeFact.Section.TRAITS: FACTS_TRAITS,
    KnowledgeFact.Section.DNA: FACTS_DNA,
}


def is_editor(user):
    return has_area(user, FACTS)


def can_edit_section(user, section):
    """Whether this user may add, correct, or remove facts in ``section``."""
    area = SECTION_AREAS.get(section)
    if area is not None:
        return has_area(user, area)
    return has_area(user, FACTS)


def editable_sections(user):
    """Set of KnowledgeFact.Section values this user is permitted to edit."""
    return {section for section in SECTION_AREAS if can_edit_section(user, section)}


def can_edit_any_facts(user):
    """Whether this user can edit facts in at least one KG category (or holds umbrella FACTS)."""
    return has_area(user, FACTS) or any(has_area(user, area) for area in SECTION_AREAS.values())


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
def flag_fact(fact, user, reason="", text=""):
    """Flag any active fact for editor review (no open-group prerequisite). Optional text is stored as a flag note."""
    _check_active(fact)
    if reason not in KnowledgeVote.Reason.values:
        raise Refused("Please say why you are flagging this fact.")
    if reason == KnowledgeVote.Reason.OTHER and not text.strip():
        raise Refused("Please explain it in a note.")
    if text.strip():
        _save_comment(fact, user, text)
    KnowledgeVote.objects.update_or_create(
        fact=fact, user=user, defaults={"agrees": False, "reason": reason}
    )
    from . import taxonomy_cache
    taxonomy_cache.bump_facts_version(warm=False)
    transaction.on_commit(taxonomy_cache.bump_facts_version)


@transaction.atomic
def vote(fact, user, says, reason="", text="", *, require_open=False):
    """Save a flag for review ("question"/"flag"), legacy "agree", or withdraw with ""."""
    if says in ("question", "flag"):
        if require_open:
            _check_open(fact)
        flag_fact(fact, user, reason=reason, text=text)
        return
    if says == "":
        _check_active(fact)
        KnowledgeVote.objects.filter(fact=fact, user=user).delete()
        from . import taxonomy_cache
        taxonomy_cache.bump_facts_version(warm=False)
        transaction.on_commit(taxonomy_cache.bump_facts_version)
        return
    _check_open(fact)
    if says != "agree":
        raise Refused("Please pick a reason to flag this fact.")
    if text.strip():
        _save_comment(fact, user, text)
    KnowledgeVote.objects.update_or_create(
        fact=fact, user=user, defaults={"agrees": True, "reason": ""}
    )
    from . import taxonomy_cache
    taxonomy_cache.bump_facts_version(warm=False)
    transaction.on_commit(taxonomy_cache.bump_facts_version)


def _save_comment(fact, user, text):
    text = text.replace("\x00", "").replace("\r\n", "\n").strip()   # browsers send a line break as two characters
    if not text:
        raise Refused("The comment is empty.")
    if len(text) > LONGEST_COMMENT:
        raise Refused(f"Please keep it under {LONGEST_COMMENT} characters.")
    lately = KnowledgeComment.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(hours=1)).count()
    if lately >= COMMENTS_PER_HOUR:
        raise Refused("That is a lot of comments in one hour. Please try again later.")
    return KnowledgeComment.objects.create(fact=fact, user=user, text=text)


def comment(fact, user, text):
    _check_open(fact)
    return _save_comment(fact, user, text)


def _check_active(fact):
    if not fact.in_release or getattr(fact, "removed", None):
        raise Refused("This fact is no longer shown.")


def _check_open(fact):
    if not fact.in_release or getattr(fact, "removed", None) or opened(fact.subject) is None:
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
    """Undo an editor's hiding. A comment its writer took away stays away."""
    if not is_editor(user):
        raise Refused("Only an editor can show a hidden comment again.")
    if not comment.hidden_reason:
        raise Refused("The writer removed this comment.")
    comment.hidden_at, comment.hidden_by, comment.hidden_reason = None, None, ""
    comment.save(update_fields=["hidden_at", "hidden_by", "hidden_reason"])


# --- showing it ------------------------------------------------------------------------------------------------------

def add_votes(facts, user, **which):
    """Put the votes on each fact: fact.agree, fact.question, and fact.mine (True, False or None). Returns how many of these
    facts have a vote. ``which`` picks the facts: subject="species:1733"."""
    where = {f"fact__{key}": value for key, value in which.items()}
    counts = {row["fact"]: row for row in KnowledgeVote.objects.filter(**where).values("fact").annotate(
        agree=Count("id", filter=Q(agrees=True)), question=Count("id", filter=Q(agrees=False)))}
    mine = dict(KnowledgeVote.objects.filter(user=user, **where).values_list("fact", "agrees")) if user else {}
    corrected = {fact.pk: fact for fact in facts if _corrected_at(fact)}
    for fact_id in corrected:
        counts.pop(fact_id, None)
        mine.pop(fact_id, None)
    for one in KnowledgeVote.objects.filter(fact__in=corrected) if corrected else ():
        if one.updated_at >= _corrected_at(corrected[one.fact_id]):
            row = counts.setdefault(one.fact_id, {"agree": 0, "question": 0})
            row["agree" if one.agrees else "question"] += 1
            if user and one.user_id == user.pk:
                mine[one.fact_id] = one.agrees
    for fact in facts:
        row = counts.get(fact.pk, {})
        fact.agree, fact.question, fact.mine = row.get("agree", 0), row.get("question", 0), mine.get(fact.pk)
    return sum(1 for fact in facts if fact.pk in counts)


def _corrected_at(fact):
    """When an editor last corrected or validated it (knowledge_edits.put_on), or None."""
    times = [t for t in (getattr(fact, "corrected_at", None), getattr(fact, "validated_at", None)) if t is not None]
    return max(times) if times else None


def said(fact, user):
    """Everything people said about one fact, for its pop-up (includes/fact_people.html)."""
    every = list(KnowledgeVote.objects.filter(fact=fact).select_related("user").order_by("created_at"))
    since = _corrected_at(fact)
    votes = [v for v in every if since is None or v.updated_at >= since]
    by_user = {v.user_id: v for v in votes}
    comments = []
    for one in KnowledgeComment.objects.filter(fact=fact).select_related("user", "hidden_by"):
        one.own = one.user_id == user.pk
        if one.hidden_at and not one.hidden_reason:
            continue   # the writer removed it
        one.name = _name(one.user)
        one.hider = _name(one.hidden_by)
        one.vote = by_user.get(one.user_id)
        comments.append(one)
    for v in votes:
        v.name = _name(v.user)
    mine = by_user.get(user.pk)
    fact.agree, fact.question = sum(v.agrees for v in votes), sum(not v.agrees for v in votes)
    fact.mine = mine.agrees if mine else None
    active = bool(fact.in_release and not getattr(fact, "removed", None))
    return {"open": active and opened(fact.subject) is not None, "can_flag": active, "mine": mine,
            "flagged_by_me": bool(mine and not mine.agrees),
            "agreeing": [v for v in votes if v.agrees], "questioning": [v for v in votes if not v.agrees],
            "n_before": len(every) - len(votes),
            "comments": comments, "n_comments": sum(not c.hidden_at for c in comments),
            "flag_notes": [c for c in comments if not c.hidden_at],
            "my_flag_notes": [c for c in comments if not c.hidden_at and c.own],
            "reasons": list(REASONS), "my_name": _name(user)}


def _name(user):
    return shown_name(user.username) if user else "a former member"
