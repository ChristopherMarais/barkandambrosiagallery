"""
Fact Check: judging the answers again (docs/fact_game.md).

No answer is judged once and for all. rescore() looks at the pages as they are now and applies the one rule of
fact_game_rules.py to the answers it is given. It runs after every new answer (for the other answers to that statement),
when an editor accepts or undoes an update or a release is loaded (facts_changed, which knowledge_edits.refresh calls),
and every night for all of them (recompute_game_scores).

It gives the same result however often and in whatever order it runs. An answer is worked out from the pages, from the
other answers to its statement and from what was decided when it was given (what was shown, and whether the reader's
checks were good then), never from the points it had before. A player's totals are counted from their rows. What makes
a check right or wrong depends on the release and the editors only, not on other readers, so nothing goes in a circle.
"""
import logging
from collections import defaultdict
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from . import fact_game_rules as rules
from . import game_agreement
from .fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from .game import game_setting
from .game_scoring import wrong_cost
from .knowledge_edits import LIVE, put_on
from .knowledge_models import KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeRelease, KnowledgeVote
from .models import Taxon

logger = logging.getLogger(__name__)
JUDGED = rules.JUDGED
CHUNK = 200                          # taxa judged in one transaction
RELEASE_SEEN = "fact_game:release"   # cache: the release the answers were last judged against
FACTS_EDITED = "fact_game:edited"    # cache: bumped when live ADD/CORRECT edits change distinct target values
ADJACENCY_WARM = "fact_game:adj_warm"  # cache: set while _Adjacency is cached, avoiding extra edit queries when cold
JUST_NOW = timedelta(minutes=2)
SCORED = ["right", "confidence", "settled", "proof", "points", "points_first", "why"]
COUNTED = ["answers", "checks", "checks_right", "points", "proven"]


def work_points():
    """What reading a source and answering earns, whatever the answer."""
    return float(game_setting("GAME_POINTS_SOURCE_READ", 45))


def settled_bonus():
    """What is added when a statement is settled the way the reader answered."""
    return float(game_setting("GAME_POINTS_SOURCE_SETTLED", 15))


def recall_points_worth():
    """What answering a recall check correctly without the source earns."""
    return float(game_setting("GAME_POINTS_SOURCE_RECALL", 12))


def agreement_cap():
    """Share of settled bonus available via progressive proven-reader agreement before settlement."""
    return float(game_setting("GAME_POINTS_CONSENSUS_CAP", game_agreement.DEFAULT_AGREEMENT_CAP))


def lit_expert_thresholds():
    """(min_checked_in_group, min_judged_in_group, min_accuracy) for Literature expertise per group."""
    return (
        int(game_setting("GAME_LIT_EXPERT_MIN_CHECKED", 20)),
        int(game_setting("GAME_LIT_EXPERT_MIN_JUDGED", 10)),
        float(game_setting("GAME_TRUST_MIN_ACCURACY", 0.9)),
    )


def trust():
    """(checks answered, share of them right) that make a proven reader."""
    return int(game_setting("GAME_TRUST_MIN_JUDGED", 10)), float(game_setting("GAME_TRUST_MIN_ACCURACY", 0.9))


def guard():
    """(how many of a reader's latest checks are looked at, the share of them that must be right, how many checks a
    new reader answers before that is asked of them)."""
    return (int(game_setting("GAME_SOURCE_CHECKS_LAST", 20)), float(game_setting("GAME_SOURCE_CHECKS_RIGHT", 0.8)),
            int(game_setting("GAME_SOURCE_CHECKS_GRACE", 5)))


def latest_checks(player, but=None):
    """How this reader's latest checks went, the newest first: True for right."""
    last, _, _ = guard()
    checks = FactGameAnswer.objects.filter(player=player, proof__isnull=False)
    if but is not None:
        checks = checks.exclude(pk=but)
    return list(checks.order_by("-answered_at", "-pk").values_list("proof", flat=True)[:last])


def reliable(player, but=None):
    """Whether what this reader answers now earns points, and their flags are sent (fact_game_rules.reliable)."""
    _, share, grace = guard()
    return rules.reliable(latest_checks(player, but), grace, share)


def _checked_opt(row):
    """The option dict a MADE MCQ row is judged against: the picked option if one was chosen, else statement."""
    shown = row.shown or {}
    if shown.get("style") == "mcq" and row.kind == rules.MADE:
        idx = shown.get("picked_index")
        opts = shown.get("options") or []
        if isinstance(idx, int) and 0 <= idx < len(opts):
            return opts[idx]
    return shown.get("statement") or {}


def statement_keys(row):
    """What the statement a row showed goes by (fact_game_rules.name_keys)."""
    said = _checked_opt(row)
    section = (said.get("section") if row.kind == rules.MADE else None) or row.section
    return rules.name_keys(section, said.get("label", ""), said.get("target", ""), said.get("group", ""))


class Pages:
    """What the pages say now about the taxa of some answers: enough to judge those answers."""

    def __init__(self, rows):
        subjects = {row.subject for row in rows}
        sections = {row.section for row in rows}
        for row in rows:
            if row.kind == rules.MADE:
                opt = _checked_opt(row)
                if opt.get("subject"):
                    subjects.add(opt["subject"])
                if opt.get("section"):
                    sections.add(opt["section"])
        subjects = sorted(subjects)
        facts = put_on(KnowledgeFact.objects.filter(subject__in=subjects, in_release=True, predicate__in=rules.PREDICATES,
                                                    section__in=sections), subject__in=subjects)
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
        # What editors decided, also where a later release says the same: the facts they removed, validated, and the
        # sources their updates name for a fact
        self.removed, self.named, self.validated = set(), set(), set()
        edits = KnowledgeEdit.objects.filter(status__in=LIVE, subject__in=subjects).values_list("fact_id", "kind", "source_id")
        for fact_id, kind, source_id in edits:
            if kind == KnowledgeEdit.Kind.REMOVE:
                self.removed.add(fact_id)
            elif kind == KnowledgeEdit.Kind.VALIDATE:
                self.validated.add(fact_id)
            elif source_id:
                self.named.add((fact_id, source_id))
        self.votes, self._states = defaultdict(list), {}

    def states(self, row):
        """The facts that say the row's statement now, with the row's source behind them."""
        if row.pk not in self._states:
            opt = _checked_opt(row) if row.kind == rules.MADE else None
            subject = (opt.get("subject") if opt else None) or row.subject
            section = (opt.get("section") if opt else None) or row.section
            aspect = (opt.get("aspect") if opt and "aspect" in opt else (row.shown or {}).get("aspect", ""))
            keys = statement_keys(row)
            self._states[row.pk] = [
                fact for fact in self.facts.get((subject, section), ())
                if row.source_id in self.sources.get(fact.pk, ()) and fact.keys.intersection(keys)
                and (section != "size" or fact.aspect == aspect)]
        return self._states[row.pk]

    def by_editor(self, fact, source_id):
        """An editor's accepted update made this fact what it is, validated it, or gave it this source."""
        return bool(fact.by_people or fact.corrected_at or fact.validated or fact.pk in self.validated
                    or (fact.pk, source_id) in self.named
                    or self.sources[fact.pk].get(source_id))

    def gone(self, row):
        """Why the pages no longer say, with this source, the fact a statement was."""
        fact = self.by_id.get(row.fact_id)
        renamed = fact is not None and fact.corrected_at and row.source_id in self.sources.get(fact.pk, ())
        return rules.EDITOR if renamed or row.fact_id in self.removed else rules.DROPPED

    def load_votes(self, rows):
        """The votes on the pages of the facts that these rows are judged by. An editor's fact needs none."""
        facts = {fact.pk for row in rows for fact in self.states(row) if not self.by_editor(fact, row.source_id)}
        if facts:
            for fact_id, user_id, agrees in KnowledgeVote.objects.filter(fact__in=facts).values_list("fact_id", "user_id", "agrees"):
                self.votes[fact_id].append((user_id, agrees))

    def case(self, row, others, proven, weights=None):
        """What an answer to this row's statement is judged by now, for fact_game_rules.judge: (how the pages state it,
        what the other proven readers answered, why it is not stated). ``others``: the other players' answers to the
        same statement; ``proven``: the players among them whose answers count; ``weights``: optional {player_id: weight}
        giving Literature experts in the taxon's group extra weight."""
        readers, counted = [], {row.player_id}   # nobody counts twice: not with an answer and a vote, and never for themselves
        for other in others:
            if other.choice == rules.WRONG_OPT:
                continue
            if other.player_id in proven and other.player_id not in counted:
                counted.add(other.player_id)
                w = (weights or {}).get(other.player_id, 1.0)
                readers.append((other.choice == rules.YES, w))
        facts = self.states(row)
        if not facts:
            return None, readers, self.gone(row) if row.fact_id else ""
        editor = any(self.by_editor(fact, row.source_id) for fact in facts)
        votes = [] if editor else [agrees for fact in facts for user, agrees in self.votes.get(fact.pk, ()) if user not in counted]
        base = max(rules.release_confidence(fact.level, fact.disputed, fact.against) for fact in facts)
        return rules.Stated(base, editor, sum(votes), len(votes) - sum(votes)), readers, ""

    def judge(self, row, others, proven, weights=None):
        """How this answer stands now (reading with source or recall without source)."""
        stated, readers, gone = self.case(row, others, proven, weights=weights)
        if not row.source_shown:
            return rules.judge_recall(row.choice, row.kind, stated, readers, gone)
        return rules.judge(row.choice, row.kind, stated, readers, gone)


def _subject_groups(subjects):
    """{subject: [(rank, branch), ...]} for species subjects."""
    species_ids = [s.partition(":")[2] for s in subjects if s.startswith("species:")]
    if not species_ids:
        return {}
    taxa = Taxon.objects.filter(valid_species_id__in=species_ids).values("valid_species_id", "subfamily", "tribe", "genus")
    out = {}
    for t in taxa:
        groups = [(rank, t[rank]) for rank in ("subfamily", "tribe", "genus") if t.get(rank)]
        out[f"species:{t['valid_species_id']}"] = groups
    return out


def _lit_weights(players, subject_groups):
    """{subject: {player_id: 2.0}} for players who are Literature experts in any group covering that subject."""
    if not players or not subject_groups:
        return {}
    branches = {branch for groups in subject_groups.values() for _, branch in groups}
    if not branches:
        return {}
    experts = set(
        PlayerFactSkill.objects.filter(player_id__in=players, proven=True, branch__in=branches)
        .values_list("player_id", "rank", "branch")
    )
    if not experts:
        return {}
    by_group = defaultdict(set)
    for pid, rank, branch in experts:
        by_group[(rank, branch)].add(pid)
    out = defaultdict(dict)
    for subject, groups in subject_groups.items():
        for group in groups:
            for pid in by_group.get(group, ()):
                out[subject][pid] = 2.0
    return out


def lit_weights_for(players, subjects):
    """{subject: {player_id: 2.0}} for Literature experts among ``players`` in any group covering ``subjects``."""
    if not players or not subjects:
        return {}
    return _lit_weights(players, _subject_groups(subjects))


def peer_agreement_scores_for_rows(rows):
    """
    Batch-compute normalized peer agreement scores in ``[0.0, 1.0]`` (or ``None`` when no peers)
    for open reading FactGameAnswer rows (keyed by ``row.pk``) in 2 queries total.
    """
    settling = (rules.YES, rules.NO, rules.ABSENT)
    open_rows = [
        r for r in rows
        if r.source_shown and r.choice in settling and r.proof is None and r.right is None
    ]
    if not open_rows:
        return {}
    questions = sorted({r.question for r in open_rows if r.question})
    if not questions:
        return {}
    peers_by_q = defaultdict(list)
    peer_pids = set()
    for other in (
        FactGameAnswer.objects.filter(question__in=questions, choice__in=settling, source_shown=True)
        .only("question", "player_id", "choice")
    ):
        peers_by_q[other.question].append(other)
        peer_pids.add(other.player_id)
    proven = (
        set(FactGameReader.objects.filter(proven=True, player_id__in=peer_pids).values_list("player_id", flat=True))
        if peer_pids
        else set()
    )
    lit_w = lit_weights_for(proven, {r.subject for r in open_rows if r.subject}) if proven else {}
    out = {}
    for row in open_rows:
        weights = lit_w.get(row.subject) or {}
        visual_peers = []
        seen = {row.player_id}
        for other in peers_by_q.get(row.question, ()):
            if other.player_id in seen:
                continue
            seen.add(other.player_id)
            w = weights.get(other.player_id, 1.0) if other.player_id in proven else 0.5
            visual_peers.append((other.choice == rules.YES, w))
        p_agree, p_disagree = rules.peer_agreement_weights(row.choice, visual_peers)
        out[row.pk] = game_agreement.agreement_score(p_agree, p_disagree)
    return out


def score(rows, cause="", others=None):
    """Judge these answers again and save what changed. The caller holds their rows (select_for_update), so two runs at
    once cannot write over each other. ``others``: every answer to their statements, when the caller has them at hand.
    Returns the players whose answers changed."""
    rows = [row for row in rows if row.choice in JUDGED]
    if not rows:
        return set()
    pages = Pages(rows)
    pages.load_votes(rows)
    if others is None:
        others = FactGameAnswer.objects.filter(question__in={row.question for row in rows}, choice__in=JUDGED).only(
            "question", "player", "choice", "source_shown")
    answers = defaultdict(list)
    for other in others:
        if other.choice in JUDGED and other.source_shown:   # only who had the source to read says what it states
            answers[other.question].append(other)
    others = answers
    players = {other.player_id for each in others.values() for other in each}
    proven = set(FactGameReader.objects.filter(proven=True, player__in=players).values_list("player_id", flat=True))
    sub_groups = _subject_groups({row.subject for row in rows})
    lit_w = _lit_weights(proven, sub_groups)
    work, bonus, recall_worth, cost, cap, changed = (
        work_points(),
        settled_bonus(),
        recall_points_worth(),
        wrong_cost(),
        agreement_cap(),
        [],
    )
    for row in rows:
        stated, readers, gone = pages.case(
            row,
            [other for other in others[row.question] if other.player_id != row.player_id],
            proven,
            weights=lit_w.get(row.subject),
        )
        outcome = (
            rules.judge(row.choice, row.kind, stated, readers, gone)
            if row.source_shown
            else rules.judge_recall(row.choice, row.kind, stated, readers, gone)
        )
        peer_agr = rules.peer_agreement_weights(row.choice, readers) if row.source_shown else None
        pts = (
            rules.points(
                row.choice,
                outcome,
                row.paid,
                work,
                bonus,
                cost,
                peer_agreement=peer_agr,
                agreement_cap=cap,
            )
            if row.source_shown
            else rules.recall_points(row.choice, outcome, recall_worth, cost, paid=row.paid)
        )
        new = {"right": outcome.right, "confidence": round(outcome.confidence, 4), "settled": outcome.settled,
               "proof": outcome.proof, "points": pts}
        if row.points_first is None:
            new["points_first"] = new["points"]
        elif new["points"] != row.points:
            new["why"] = rules.why(cause, outcome.settled)
        if any(getattr(row, name) != value for name, value in new.items()):
            for name, value in new.items():
                setattr(row, name, value)
            changed.append(row)
    FactGameAnswer.objects.bulk_update(changed, SCORED, batch_size=500)
    return {row.player_id for row in changed}


def refresh_fact_skills(players, proven_readers=None):
    """Recompute PlayerFactSkill (Literature expertise per group) strictly from Fact Check answers."""
    players = sorted(set(players))
    if not players:
        return
    if proven_readers is None:
        proven_readers = set(FactGameReader.objects.filter(pk__in=players, proven=True).values_list("pk", flat=True))
    min_checked, min_judged, min_acc = lit_expert_thresholds()
    rows = list(
        FactGameAnswer.objects.filter(player_id__in=players, choice__in=JUDGED)
        .values("player_id", "subject", "source_shown", "proof", "right")
    )
    sub_groups = _subject_groups({r["subject"] for r in rows})
    tallies = defaultdict(lambda: [0, 0, 0, 0, 0])  # checked, checks, checks_right, recall, recall_right
    for r in rows:
        for rank, branch in sub_groups.get(r["subject"], ()):
            slot = tallies[(r["player_id"], rank, branch)]
            if r["source_shown"]:
                slot[0] += 1
                if r["proof"] is not None:
                    slot[1] += 1
                    slot[2] += int(bool(r["proof"]))
            elif r["right"] is not None:
                slot[3] += 1
                slot[4] += int(bool(r["right"]))

    existing = {
        (s.player_id, s.rank, s.branch): s
        for s in PlayerFactSkill.objects.filter(player_id__in=players)
    }
    now = timezone.now()
    to_create, to_update = [], []
    seen_keys = set()
    for (pid, rank, branch), (checked, checks, checks_right, recall, recall_right) in tallies.items():
        seen_keys.add((pid, rank, branch))
        # Literature-expert trust uses source-verified reading checks only (never binary memory recall guesses);
        # recall and recall_right remain stored for stats/display.
        is_expert = rules.lit_expert(pid in proven_readers, checked, checks, checks_right, min_checked, min_judged, min_acc)
        prev = existing.get((pid, rank, branch))
        if prev is None:
            to_create.append(PlayerFactSkill(
                player_id=pid, rank=rank, branch=branch,
                checked=checked, checks=checks, checks_right=checks_right,
                recall=recall, recall_right=recall_right,
                proven=is_expert, proven_at=now if is_expert else None,
            ))
        else:
            was = prev.proven
            prev.checked, prev.checks, prev.checks_right = checked, checks, checks_right
            prev.recall, prev.recall_right = recall, recall_right
            prev.proven = is_expert
            if is_expert and not was:
                prev.proven_at = now
            elif not is_expert:
                prev.proven_at = None
            to_update.append(prev)
    stale_ids = [s.pk for key, s in existing.items() if key not in seen_keys]
    if stale_ids:
        PlayerFactSkill.objects.filter(pk__in=stale_ids).delete()
    if to_create:
        PlayerFactSkill.objects.bulk_create(to_create, ignore_conflicts=True)
    if to_update:
        PlayerFactSkill.objects.bulk_update(
            to_update, ["checked", "checks", "checks_right", "recall", "recall_right", "proven", "proven_at"],
            batch_size=500,
        )


def _sync_player_scores(players):
    """
    Refresh PlayerScore.score for these players using per-player row locks instead of game_scoring's global
    advisory lock, leaving image-only rating/accuracy/judged/viewed/labelled untouched.
    """
    from .game_scoring import _chronological_score
    from .models import AnswerPoints, PlayerScore
    from .morph_game_models import MorphGameAnswer
    from .morph_game_rules import JUDGED as MORPH_JUDGED
    from .orient_game_models import OrientGameAnswer
    from .orient_game_rules import JUDGED as ORIENT_JUDGED

    pids = sorted(set(players))
    if not pids:
        return
    existing = sorted(get_user_model().objects.filter(id__in=pids).values_list("id", flat=True))
    if not existing:
        return

    # Lock PlayerScore rows BEFORE reading answer tables to avoid lost updates under concurrency.
    score_rows = list(PlayerScore.objects.select_for_update().filter(player_id__in=existing).order_by("player_id"))
    if len(score_rows) < len(existing):
        PlayerScore.objects.bulk_create([PlayerScore(player_id=pid) for pid in existing], ignore_conflicts=True)
        score_rows = list(PlayerScore.objects.select_for_update().filter(player_id__in=existing).order_by("player_id"))

    img_by_player = defaultdict(list)
    for pid, when, idx, pts in (
        AnswerPoints.objects.filter(answer__player_id__in=existing)
        .order_by("answer__player_id", "answer__answered_at", "answer__index")
        .values_list("answer__player_id", "answer__answered_at", "answer__index", "points")
    ):
        img_by_player[pid].append((when, idx, pts))

    fact_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        FactGameAnswer.objects.filter(player_id__in=existing, choice__in=JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        fact_by_player[pid].append((when or created, pk, pts))

    morph_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        MorphGameAnswer.objects.filter(player_id__in=existing, choice__in=MORPH_JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        morph_by_player[pid].append((when or created, pk, pts))

    orient_by_player = defaultdict(list)
    for pid, when, created, pk, pts in (
        OrientGameAnswer.objects.filter(player_id__in=existing, choice__in=ORIENT_JUDGED)
        .order_by("player_id", "answered_at", "pk")
        .values_list("player_id", "answered_at", "created_at", "pk", "points")
    ):
        orient_by_player[pid].append((when or created, pk, pts))

    now = timezone.now()
    for row in score_rows:
        row.score = _chronological_score(
            img_by_player.get(row.player_id, ()),
            fact_by_player.get(row.player_id, ()),
            morph_by_player.get(row.player_id, ()),
            orient_by_player.get(row.player_id, ()),
        )
        row.updated_at = now
    PlayerScore.objects.bulk_update(score_rows, ["score", "updated_at"], batch_size=500)


def count_again(players):
    """Count these players' totals again from their answers, update Literature skills and unified PlayerScore.
    Returns those who became proven readers, or no longer are."""
    players = sorted(set(players))
    if not players:
        return set()
    least, accuracy = trust()
    flipped = set()
    proven_now = set()
    with transaction.atomic():   # rows of answers are always locked before these, never after
        readers = list(FactGameReader.objects.select_for_update().filter(pk__in=players).order_by("pk"))
        if len(readers) < len(players):
            FactGameReader.objects.bulk_create([FactGameReader(player_id=pk) for pk in players], ignore_conflicts=True)
            readers = list(FactGameReader.objects.select_for_update().filter(pk__in=players).order_by("pk"))
        sums = {one["player"]: one for one in FactGameAnswer.objects.filter(player__in=players, choice__in=JUDGED).values("player").annotate(
            n_answers=Count("id", filter=Q(source_shown=True)),
            n_checks=Count("id", filter=Q(source_shown=True, proof__isnull=False)),
            n_checks_right=Count("id", filter=Q(source_shown=True, proof=True)),
            total=Sum("points"))}
        for reader in readers:
            found = sums.get(reader.pk, {})
            was = reader.proven
            for name in ("answers", "checks", "checks_right"):
                setattr(reader, name, found.get(f"n_{name}") or 0)
            reader.points = round(found.get("total") or 0.0, 2)
            reader.proven = rules.proven(reader.checks, reader.checks_right, least, accuracy)
            if reader.proven:
                proven_now.add(reader.pk)
            if reader.proven != was:
                flipped.add(reader.pk)
        FactGameReader.objects.bulk_update(readers, COUNTED, batch_size=500)
        refresh_fact_skills(players, proven_now)
        _sync_player_scores(players)
    if flipped:
        from . import taxonomy_cache
        taxonomy_cache.bump_facts_version(warm=False)
        transaction.on_commit(taxonomy_cache.bump_facts_version)
    return flipped


def rescore(cause="", *, subjects=None, questions=None, players=None, facts=None, _again=True):
    """
    Judge answers again against the pages as they are now, and count their players' totals again.

    Which answers: those about these taxa, to these statements, of these players, about these facts; all of them when
    nothing is given. ``cause`` is why, when the caller knows: "updated" (an editor's update) or "release". It is
    written beside an answer whose points changed. Returns how many answers changed.
    """
    which = Q(choice__in=JUDGED)
    if subjects is not None:
        subj_list = list(subjects)
        which &= Q(subject__in=subj_list) | Q(kind=rules.MADE, choice=rules.WRONG_OPT, shown__picked_subject__in=subj_list)
    for name, values in (("question", questions), ("player", players), ("fact_id", facts)):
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
    out = changed + (follow(proved) if _again else 0)
    if _again:
        from . import game_board, taxonomy_cache
        game_board.forget_board_cache()
        if out:
            taxonomy_cache.bump_facts_version(warm=False)
            transaction.on_commit(taxonomy_cache.bump_facts_version)
    return out


def follow(proved):
    """When a reader became proven, or no longer is, their answers start or stop counting for other readers: the
    statements they answered are judged once more. That cannot prove or disprove anybody (see the top of this file), so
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
        logger.exception("Fact Check could not plan to judge its answers again")


def _after_update(subjects):
    try:
        if _new_release():
            cache.set(FACTS_EDITED, timezone.now().isoformat(), None)
            FactGameAnswer.objects.filter(choice="").delete()   # questions handed out before it are asked anew
            rescore("release")
        elif subjects:
            if cache.get(ADJACENCY_WARM):
                Kind = KnowledgeEdit.Kind
                latest_kind = (
                    KnowledgeEdit.objects.filter(subject__in=subjects)
                    .order_by("-decided_at", "-created_at", "-pk")
                    .values_list("kind", flat=True)
                    .first()
                )
                if latest_kind in (Kind.ADD, Kind.CORRECT):
                    cache.set(FACTS_EDITED, timezone.now().isoformat(), None)
            present_choices = set(
                FactGameAnswer.objects.filter(
                    Q(choice="")
                    | Q(subject__in=subjects)
                    | Q(kind=rules.MADE, choice=rules.WRONG_OPT, shown__picked_subject__in=subjects)
                ).values_list("choice", flat=True).distinct()
            )
            if "" in present_choices:
                subj_set = set(subjects)
                # Invalidate pending rows on edited subjects AND any pending MCQ card whose options reference them
                stale_pending = []
                for pk, subj, src_shown, shown in (
                    FactGameAnswer.objects.filter(choice="").values_list("pk", "subject", "source_shown", "shown")
                ):
                    if subj in subj_set:
                        stale_pending.append(pk)
                    elif src_shown and isinstance(shown, dict):
                        if any(isinstance(opt, dict) and opt.get("subject") in subj_set for opt in (shown.get("options") or ())):
                            stale_pending.append(pk)
                if stale_pending:
                    FactGameAnswer.objects.filter(pk__in=stale_pending, choice="").delete()
            if present_choices.intersection(JUDGED):
                rescore("updated", subjects=subjects)
    except Exception:
        logger.exception("Fact Check could not judge its answers again")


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
