"""
Check the Source: judging the answers again (docs/fact_game.md).

No answer is judged once and for all. rescore() looks at the pages as they are now and applies the one rule of
fact_game_rules.py to the answers it is given. It runs after every new answer (for the other answers to that question),
when an editor accepts or undoes an update or a release is loaded (facts_changed, which knowledge_edits.refresh calls),
and every night for all of them (recompute_game_scores).

It gives the same result however often and in whatever order it runs. An answer is worked out from the pages and from
the other answers to its question, never from what it was before, and a player's totals are counted from their rows.
What proves a reader depends on the release and the editors only, not on other readers, so nothing goes in a circle.
"""
import logging
from collections import defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from . import fact_game_rules as rules
from .fact_game_models import FactGameAnswer, FactGameReader
from .game import game_setting
from .game_scoring import wrong_cost
from .knowledge_edits import LIVE, put_on
from .knowledge_models import KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeRelease, KnowledgeVote

logger = logging.getLogger(__name__)
JUDGED = rules.JUDGED
CHUNK = 200                          # taxa judged in one transaction
RELEASE_SEEN = "fact_game:release"   # cache: the release the answers were last judged against
JUST_NOW = timedelta(minutes=2)
SCORED = ["right", "confidence", "settled", "sure", "proof", "points", "points_first", "why"]
COUNTED = ["judged", "right", "sure", "sure_right", "points", "proven"]


def full_points():
    """What a right answer earns when we are certain of it."""
    return float(game_setting("GAME_POINTS_SOURCE", 100))


def trust():
    """(judged answers on questions we are sure of, share of them right) that make a proven reader."""
    return int(game_setting("GAME_TRUST_MIN_JUDGED", 10)), float(game_setting("GAME_TRUST_MIN_ACCURACY", 0.9))


def option_keys(section, option):
    """What a name that was shown goes by (fact_game_rules.name_keys)."""
    return rules.name_keys(section, option.get("label", ""), option.get("target", ""), option.get("group", ""))


def pick_keys(row):
    """What the name a player picked goes by; () for "the source does not say any of these"."""
    if row.choice == FactGameAnswer.Choice.ABSENT:
        return ()
    for option in row.shown.get("options", ()):
        if option.get("label") == row.picked:
            return option_keys(row.section, option)
    return rules.name_keys(row.section, row.picked)


def as_shown(mine, keys):
    """The key an answer is counted by: that of the name it means among those a row was shown, else its own."""
    if not keys:
        return ""
    for own in mine:
        if set(own).intersection(keys):
            return own[0]
    return keys[0]


class Pages:
    """What the pages say now about the taxa of some answers: enough to judge those answers."""

    def __init__(self, rows):
        subjects = sorted({row.subject for row in rows})
        facts = put_on(KnowledgeFact.objects.filter(subject__in=subjects, in_release=True, predicate__in=rules.PREDICATES,
                                                    section__in={row.section for row in rows}), subject__in=subjects)
        self.facts, self.by_id = defaultdict(list), {}   # the facts the pages show: removed ones are not among them
        for fact in facts:
            fact.keys = set(rules.name_keys(fact.section, fact.label, fact.target, fact.group))
            self.facts[fact.subject, fact.section].append(fact)
            self.by_id[fact.pk] = fact
        # {fact: {a source that supports it: whether an accepted update gave it}}
        self.sources = defaultdict(dict)
        evidence = KnowledgeEvidence.objects.filter(fact__in=list(self.by_id), source__in={row.source_id for row in rows}, supports=True)
        for fact_id, source_id, edit_id in evidence.values_list("fact_id", "source_id", "edit_id"):
            self.sources[fact_id][source_id] = self.sources[fact_id].get(source_id, False) or edit_id is not None
        # What editors decided, also where a later release says the same: the facts they removed, and the sources their
        # updates name for a fact
        self.removed, self.named = set(), set()
        edits = KnowledgeEdit.objects.filter(status__in=LIVE, subject__in=subjects).values_list("fact_id", "kind", "source_id")
        for fact_id, kind, source_id in edits:
            if kind == KnowledgeEdit.Kind.REMOVE:
                self.removed.add(fact_id)
            elif source_id:
                self.named.add((fact_id, source_id))
        self.votes, self._states = defaultdict(list), {}

    def states(self, row):
        """{key of a name the row was shown: the facts that say it now with the row's source behind them}"""
        if row.pk not in self._states:
            found, aspect = {}, row.shown.get("aspect", "")
            for option in row.shown.get("options", ()):
                keys = option_keys(row.section, option)
                for fact in self.facts.get((row.subject, row.section), ()):
                    if (row.source_id in self.sources.get(fact.pk, ()) and fact.keys.intersection(keys)
                            and (row.section != "size" or fact.aspect == aspect)):
                        found.setdefault(keys[0], []).append(fact)
            self._states[row.pk] = found
        return self._states[row.pk]

    def stated(self, row):
        """The names the row was shown that are right now, as they were shown."""
        states = self.states(row)
        return [option for option in row.shown.get("options", ()) if option_keys(row.section, option)[0] in states]

    def by_editor(self, fact, source_id):
        """An editor's accepted update made this fact what it is, or gave it this source."""
        return bool(fact.by_people or fact.corrected_at or (fact.pk, source_id) in self.named
                    or self.sources[fact.pk].get(source_id))

    def gone(self, row):
        """Why the pages no longer say, with this source, the name a question was about."""
        fact = self.by_id.get(row.fact_id)
        renamed = fact is not None and fact.corrected_at and row.source_id in self.sources.get(fact.pk, ())
        return rules.EDITOR if renamed or row.fact_id in self.removed else rules.DROPPED

    def load_votes(self, rows):
        """The votes on the pages of the facts that these rows are judged by. An editor's fact needs none."""
        facts = {fact.pk for row in rows for facts in self.states(row).values() for fact in facts
                 if not self.by_editor(fact, row.source_id)}
        if facts:
            for fact_id, user_id, agrees in KnowledgeVote.objects.filter(fact__in=facts).values_list("fact_id", "user_id", "agrees"):
                self.votes[fact_id].append((user_id, agrees))

    def case(self, row, others, proven):
        """What an answer to this row's question is judged by now, for fact_game_rules.judge: (the names stated, what
        the other proven readers answered, why nothing is stated). ``others``: the other players' answers to the same
        question; ``proven``: the players among them whose answers count."""
        mine = [option_keys(row.section, option) for option in row.shown.get("options", ())]
        readers, counted = [], {row.player_id}   # nobody counts twice: not with an answer and a vote, and never for themselves
        for other in others:
            if other.player_id in proven:
                counted.add(other.player_id)
                readers.append(as_shown(mine, pick_keys(other)))
        stated = {}
        for key, facts in self.states(row).items():
            editor = any(self.by_editor(fact, row.source_id) for fact in facts)
            votes = [] if editor else [agrees for fact in facts for user, agrees in self.votes.get(fact.pk, ()) if user not in counted]
            base = max(rules.release_confidence(fact.level, fact.disputed, fact.against) for fact in facts)
            stated[key] = rules.Stated(base, editor, sum(votes), len(votes) - sum(votes))
        return stated, readers, self.gone(row) if not stated and row.fact_id else ""

    def judge(self, row, others, proven):
        """How this answer stands now."""
        mine = [option_keys(row.section, option) for option in row.shown.get("options", ())]
        return rules.judge(row.choice, as_shown(mine, pick_keys(row)), *self.case(row, others, proven))


def score(rows, cause="", others=None):
    """Judge these answers again and save what changed. The caller holds their rows (select_for_update), so two runs at
    once cannot write over each other. ``others``: every answer to their questions, when the caller has them at hand.
    Returns the players whose answers changed."""
    rows = [row for row in rows if row.choice in JUDGED]
    if not rows:
        return set()
    pages = Pages(rows)
    pages.load_votes(rows)
    if others is None:
        others = FactGameAnswer.objects.filter(question__in={row.question for row in rows}, choice__in=JUDGED).only(
            "question", "player", "section", "choice", "picked", "shown", "source_shown")
    answers = defaultdict(list)
    for other in others:
        if other.choice in JUDGED and other.source_shown:   # only who had the source to read says what it states
            answers[other.question].append(other)
    others = answers
    players = {other.player_id for each in others.values() for other in each}
    proven = set(FactGameReader.objects.filter(proven=True, player__in=players).values_list("player_id", flat=True))
    full, cost, changed = full_points(), wrong_cost(), []
    for row in rows:
        outcome = pages.judge(row, [other for other in others[row.question] if other.player_id != row.player_id], proven)
        new = {"right": outcome.right, "confidence": round(outcome.confidence, 4), "settled": outcome.settled, "sure": outcome.sure,
               "proof": outcome.proof, "points": rules.points(outcome.right, outcome.confidence, full, cost)}
        if row.points_first is None:
            new["points_first"] = new["points"]
        elif new["points"] != row.points:
            new["why"] = rules.why(cause, outcome.settled, row.right != outcome.right)
        if any(getattr(row, name) != value for name, value in new.items()):
            for name, value in new.items():
                setattr(row, name, value)
            changed.append(row)
    FactGameAnswer.objects.bulk_update(changed, SCORED, batch_size=500)
    return {row.player_id for row in changed}


def count_again(players):
    """Count these players' totals again from their answers. Returns those who became proven readers, or no longer are."""
    players = sorted(set(players))
    if not players:
        return set()
    least, accuracy = trust()
    flipped = set()
    with transaction.atomic():   # rows of answers are always locked before these, never after
        readers = list(FactGameReader.objects.select_for_update().filter(pk__in=players).order_by("pk"))
        if len(readers) < len(players):
            FactGameReader.objects.bulk_create([FactGameReader(player_id=pk) for pk in players], ignore_conflicts=True)
            readers = list(FactGameReader.objects.select_for_update().filter(pk__in=players).order_by("pk"))
        sums = {one["player"]: one for one in FactGameAnswer.objects.filter(player__in=players, choice__in=JUDGED).values("player").annotate(
            n_judged=Count("id"), n_right=Count("id", filter=Q(right=True)), n_sure=Count("id", filter=Q(proof__isnull=False)),
            n_sure_right=Count("id", filter=Q(proof=True)), total=Sum("points"))}
        for reader in readers:
            found = sums.get(reader.pk, {})
            was = reader.proven
            for name in ("judged", "right", "sure", "sure_right"):
                setattr(reader, name, found.get(f"n_{name}") or 0)
            reader.points = round(found.get("total") or 0.0, 2)
            reader.proven = rules.proven(reader.sure, reader.sure_right, least, accuracy)
            if reader.proven != was:
                flipped.add(reader.pk)
        FactGameReader.objects.bulk_update(readers, COUNTED, batch_size=500)
    return flipped


def rescore(cause="", *, subjects=None, questions=None, players=None, facts=None, _again=True):
    """
    Judge answers again against the pages as they are now, and count their players' totals again.

    Which answers: those about these taxa, to these questions, of these players, about these facts; all of them when
    nothing is given. ``cause`` is why, when the caller knows: "updated" (an editor's update) or "release". It is
    written beside an answer whose points changed. Returns how many answers changed.
    """
    which = Q(choice__in=JUDGED)
    for name, values in (("subject", subjects), ("question", questions), ("player", players), ("fact_id", facts)):
        if values is not None:
            which &= Q(**{f"{name}__in": list(values)})
    pairs = set(FactGameAnswer.objects.filter(which).values_list("subject", "player_id").distinct())
    if not pairs:
        return 0
    about, changed = sorted({subject for subject, _ in pairs}), 0
    for start in range(0, len(about), CHUNK):
        with transaction.atomic():
            rows = FactGameAnswer.objects.select_for_update().filter(which, subject__in=about[start:start + CHUNK]).order_by("pk")
            changed += len(score(list(rows), cause))
    proved = count_again({player for _, player in pairs})
    return changed + (follow(proved) if _again else 0)


def follow(proved):
    """When a reader became proven, or no longer is, their answers start or stop counting for other readers: the
    questions they answered are judged once more. That cannot prove or disprove anybody (see the top of this file), so
    one more round is the end of it. Never inside a transaction that holds readers' totals. Returns how many answers
    changed."""
    if not proved:
        return 0
    moved = FactGameAnswer.objects.filter(player__in=proved, choice__in=JUDGED).values_list("question", flat=True).distinct()
    return rescore(questions=list(moved), _again=False)


# --- when the facts are updated ------------------------------------------------------------------------------------------

def facts_changed(subjects):
    """knowledge_edits.refresh calls this when updates were accepted or undone, or a release was loaded: the answers
    about these taxa are judged again once that is saved. It never raises: the game must not break an editor's action."""
    try:
        subjects = sorted(set(subjects))
        transaction.on_commit(lambda: _after_update(subjects))
    except Exception:
        logger.exception("Check the Source could not plan to judge its answers again")


def _after_update(subjects):
    try:
        if _new_release():
            FactGameAnswer.objects.filter(choice="").delete()   # questions handed out before it are asked anew
            rescore("release")
        elif subjects:
            about = FactGameAnswer.objects.filter(subject__in=subjects)
            there = set(about.values_list("choice", flat=True).distinct())   # nothing, on most days: one small query
            if "" in there:
                about.filter(choice="").delete()
            if there.intersection(JUDGED):
                rescore("updated", subjects=subjects)
    except Exception:
        logger.exception("Check the Source could not judge its answers again")


def _new_release():
    """Whether a release was loaded since the answers were last judged against one. Which one that was is kept in the
    cache. When the cache was emptied we cannot tell from it: then a release loaded this very minute is new, and for an
    older one the nightly run sees to it."""
    latest = KnowledgeRelease.objects.values_list("pk", "loaded_at").first()
    seen = cache.get(RELEASE_SEEN)
    if latest is None or seen == latest[0]:
        return False
    cache.set(RELEASE_SEEN, latest[0], None)
    return seen is not None or timezone.now() - latest[1] < JUST_NOW
