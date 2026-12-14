"""
Check the Source: the statements (docs/fact_game.md).

A player gets one statement about a species ("Host plant = Picea abies") with one source, opens the source and says
what it states: yes, it says this; no, it says something else; or it does not mention this. Most statements are facts
of ours that nobody has settled. Some are checks, and nothing tells them apart before the answer: a statement we made
up on purpose (no source gives it for that species), or a fact that is settled already.

Only what the pages show is asked, about species of the groups that are open for votes (knowledge_people.opened), with
sources a person can open and read. Every statement handed out is a FactGameAnswer row with exactly what was shown.
fact_game_scores.py judges the answers, and judges them again whenever the facts are updated.
"""
import hashlib
import random
from collections import Counter, defaultdict

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import fact_game_rules as rules
from . import fact_game_scores as scores
from . import knowledge_people
from .fact_game_models import FactGameAnswer, FactGameReader
from .knowledge_edits import LIVE, put_on
from .knowledge_load import RANKS
from .knowledge_load import SECTIONS as SECTION_OF
from .knowledge_models import KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from .knowledge_people import Refused
from .models import Taxon

JUDGED = rules.JUDGED
YES, NO, ABSENT = rules.YES, rules.NO, rules.ABSENT
REAL, MADE, SETTLED, SURE = rules.REAL, rules.MADE, rules.SETTLED, rules.SURE
KNOWN = "known"   # what next_question asks _make for when it wants a check whose answer is yes: SETTLED, else SURE
Choice, Flag = FactGameAnswer.Choice, FactGameAnswer.Flag
# What a player can choose to read about, in the order of the pages
FOCUS = [(section, dict(KnowledgeFact.Section.choices)[section]) for section in ("hosts", "places", "fungi", "organisms", "size")]
# The share of statements that are checks: for a reader with fewer than NEW_READER checks behind them (or whose latest
# checks went badly), and for everybody else. Half of the checks are made up, half are facts we know
CHECKS_NEW, CHECKS_KNOWN = 0.30, 0.15
NEW_READER = 10
INDEX_SECONDS = 600   # how long the list of open species with facts is kept
TRIES = 6             # taxa looked at for one statement before giving up
LOOK_AT = 12          # facts of one taxon whose sources are looked up, a few at a time
AT_A_TIME = 4
CITED = 1500          # facts of one source looked at: a large work backs thousands
NEARBY = 400          # names read from one source, or from other species, to make a statement up from
SISTERS = 80          # species of the same genus looked at
ANYWHERE = 30         # other open species looked at when those do not give enough
POOL = 200            # the latest answers of other readers, or updates of editors, that a statement can be taken from
LONGEST = 3600        # seconds; nobody reads a source longer in one go
LONGEST_NOTE = 300    # characters of "it says something else: ..."

# By predicate: what stands before the "=" of a statement. A size names what was measured instead
SAYS = {
    "has_host": "Host plant",
    "recorded_on_plant": "Recorded on plant",
    "has_fungal_associate": "Associated fungus",
    "has_natural_enemy": "Natural enemy",
    "has_associated_organism": "Associated organism",
    "occurs_in": "Occurs in",
    "has_measurement": "Size",
}


class Gone(Exception):
    """The question is no longer there: the facts were updated since it was handed out."""


# --- which species can be asked about --------------------------------------------------------------------------------------

def _open_species(groups):
    """The subjects of the species in these open groups."""
    which = Q()
    for group in groups:
        rank, _, name = group.partition(":")
        if rank in RANKS:
            which |= Q(**{rank: name})
        elif rank == "species":
            which |= Q(valid_species_id=name)
    if not which:
        return []
    return [f"species:{one}" for one in Taxon.objects.filter(which).values_list("valid_species_id", flat=True) if one]


class _Index:
    """{section: the open species that have facts of that section}, kept in the cache for a few minutes: a question
    starts from one of these at random, so no question ever looks through all the facts."""

    def __init__(self):
        groups = sorted(KnowledgeOpenGroup.objects.values_list("pk", flat=True))
        self.sections, self._sets = {}, {}
        if not groups:
            return   # nothing is open: nothing is asked, and nothing was looked up
        stamp = "|".join([str(cache.get(scores.RELEASE_SEEN)), *groups])
        key = "fact_game:index:" + hashlib.sha1(stamp.encode()).hexdigest()[:20]
        found = cache.get(key)
        if found is None:
            found = defaultdict(list)
            pairs = KnowledgeFact.objects.filter(in_release=True, predicate__in=rules.PREDICATES, subject__in=_open_species(groups))
            for subject, section in pairs.values_list("subject", "section").distinct():
                found[section].append(subject)
            found = {section: tuple(sorted(subjects)) for section, subjects in found.items() if section in rules.SECTIONS}
            cache.set(key, found, INDEX_SECONDS)
        self.sections = found

    def __bool__(self):
        return bool(self.sections)

    def has(self, subject, section):
        if section not in self._sets:
            self._sets[section] = set(self.sections.get(section, ()))
        return subject in self._sets[section]

    def somewhere(self, focus=""):
        """(subject, section) at random, each open species with facts of a section as likely as any other."""
        sections = [focus] if focus else list(self.sections)
        sections = [section for section in sections if self.sections.get(section)]
        if not sections:
            return None
        section = random.choices(sections, weights=[len(self.sections[one]) for one in sections])[0]
        return random.choice(self.sections[section]), section


def available():
    """Whether there is anything to ask: a release, an open group, and facts about its species."""
    return bool(_Index())


# --- what one player was asked ---------------------------------------------------------------------------------------------

class _Asked:
    def __init__(self, player):
        rows = list(FactGameAnswer.objects.filter(player=player).order_by("pk")
                    .values_list("pk", "question", "fact_id", "source_id", "section", "choice", "proof"))
        self.pending = [(pk, section) for pk, _, _, _, section, choice, _ in rows if not choice]
        self.questions = {row[1] for row in rows}
        self.facts = {row[2] for row in rows if row[2]}                           # never the same fact twice
        self.closed = {row[3] for row in rows if row[5] == Choice.NO_ACCESS}     # sources they could not open
        checks = [row[6] for row in rows if row[6] is not None]
        last, share, grace = scores.guard()
        self.checks, self.reliable = len(checks), rules.reliable(checks[-last:], grace, share)


# --- one taxon's facts -----------------------------------------------------------------------------------------------------

def _base(fact):
    """How sure the release and the editors are of a fact, before anybody read the source."""
    if fact.by_people or fact.corrected_at:
        return 1.0
    return rules.release_confidence(fact.level, fact.disputed, fact.against)


def _link(evidence):
    """Where a person can read the source; "" when we have no web address for it."""
    source = evidence.source
    for url in (evidence.url, source.url, f"https://doi.org/{source.doi}" if source.doi else ""):
        if url.startswith(("https://", "http://")):
            return url
    return ""


class _Taxon:
    """One species: the facts that can be asked about it, and every name that a made-up statement must never use. That
    is any name a fact of this species ever had: in the release or corrected by an editor, shown or removed, with any
    relation ("not a host" too)."""

    def __init__(self, subject):
        self.subject, self._named = subject, None
        taxon = Taxon.objects.filter(valid_species_id=subject.partition(":")[2]).values("scientific_name", "genus").first() or {}
        self.name, self.genus = taxon.get("scientific_name") or "", taxon.get("genus") or ""
        self.taken, self.genera, self.countries, self.words = set(), set(), set(), set()
        every = list(KnowledgeFact.objects.filter(subject=subject, section__in=rules.SECTIONS))
        for fact in every:
            self._record(fact)   # what the release says...
        self.facts = put_on([fact for fact in every if fact.in_release], subject=subject)
        for fact in self.facts:
            self._record(fact)   # ...and what editors made of it

    def _record(self, fact):
        self.taken.update(rules.name_keys(fact.section, fact.label, fact.target, fact.group))
        if fact.section == "places":
            if fact.target.startswith("subdivision:"):
                self.countries.add(fact.group.casefold())   # a state says its country too
        elif fact.section != "size":
            name = rules.scientific(fact.label) if fact.target.startswith("gbif:") else ""
            if name:
                self.genera.add(name.split()[0].casefold())   # a species says its genus too
            else:   # a name the release could not match: anything that shares a word with it is too close
                self.words.update(word.strip(".,;:()[]").casefold() for word in fact.label.split())

    def askable(self, section, asked, known=False, fact_id=""):
        """The facts of one section this player can be asked, those that most need a reader first. ``known``: only
        those we are sure of, for a check, the ones an editor settled first."""
        found = [fact for fact in self.facts
                 if fact.section == section and fact.predicate in rules.PREDICATES and fact.pk not in asked.facts
                 and rules.grain(section, fact.label, fact.target, fact.aspect) and (not fact_id or fact.pk == fact_id)
                 and (not known or fact_id or _base(fact) >= rules.SURE_FROM)]
        random.shuffle(found)
        if known:
            found.sort(key=lambda fact: _base(fact) < 1.0)
        else:
            found.sort(key=lambda fact: _base(fact) >= rules.SURE_FROM and fact.works > 1)
        return found

    def by_editor(self, fact, evidence):
        """An editor's accepted update made this fact what it is, or gave it this source: it is settled."""
        if fact.by_people or fact.corrected_at or evidence.edit_id:
            return True
        if self._named is None:   # the sources that updates name for a fact the release has with that source already
            named = KnowledgeEdit.objects.filter(status__in=LIVE, subject=self.subject).exclude(kind=KnowledgeEdit.Kind.REMOVE)
            self._named = set(named.exclude(source_id="").values_list("fact_id", "source_id"))
        return (fact.pk, evidence.source_id) in self._named

    def with_sources(self, facts, closed, source_id=""):
        """(fact, a source of it that a person can open) for those of these facts that have one. The evidence that
        says where in the source it is comes first."""
        for start in range(0, len(facts), AT_A_TIME):   # the first few nearly always have one
            some = facts[start:start + AT_A_TIME]
            rows = KnowledgeEvidence.objects.filter(fact__in=[fact.pk for fact in some], supports=True, source__kind__in=rules.READABLE)
            readable = defaultdict(list)
            for one in rows.select_related("source"):
                if one.source_id not in closed and _link(one) and (not source_id or one.source_id == source_id):
                    readable[one.fact_id].append(one)
            for fact in some:
                if found := readable.get(fact.pk):
                    yield fact, random.choice([one for one in found if one.where] or found)

    def fits(self, section, grain, label):
        """Whether a name no fact of this species has is far enough from those it has."""
        if section == "places":
            return grain != "country" or label.casefold() not in self.countries
        if section == "size":
            return True
        words = rules.scientific(label).casefold().split()
        return not self.words.intersection(words) and (grain != "genus" or words[0] not in self.genera)


# --- made-up statements ----------------------------------------------------------------------------------------------------

def _near(section, grain, like, label, group, region):
    """A made-up name that is harder to rule out without reading: a state of the same country, a country of the same
    continent, a plant of the same family, a size not far off."""
    if section == "places":
        return group == like.group if grain == "subdivision" else region == like.region
    if section == "size":
        return rules.mm(like.label) / 2 <= rules.mm(label) <= rules.mm(like.label) * 2
    return bool(group) and group == like.group


def _apart(label, others):
    """Sizes far enough from each other to be told apart in a text."""
    size = rules.mm(label)
    return all(abs(size - rules.mm(other)) >= 0.1 * max(size, rules.mm(other)) for other in others)


def _option(section, grain, label, target, group):
    if section == "places":
        text = f"{label}, {group}" if grain == "subdivision" and group else label
    else:
        text = label if section == "size" else rules.scientific(label)
    return {"label": label, "target": target, "group": group, "text": text}


def _wrong_names(page, like, source_id, n, index):
    """
    ``n`` names of the same kind as the fact ``like`` that no source gives for this species; None when there are not
    that many good ones.

    First the names the same source gives for other taxa, then those of sister species, then those of any open
    species. Only names as fine as the fact's own (a species beside species, a state beside states), and no two that
    mean the same.
    """
    section = like.section
    grain = rules.grain(section, like.label, like.target, like.aspect)
    which = {"section": section, "in_release": True, "predicate__in": rules.PREDICATES}
    if section == "size":
        which["aspect"] = like.aspect
    else:
        which["target__startswith"] = f"{grain}:" if section == "places" else "gbif:"
    parts = ("label", "target", "group", "region", "aspect")

    def of_species(subjects):
        subjects = [subject for subject in subjects if subject != page.subject]
        return KnowledgeFact.objects.filter(subject__in=subjects, **which).values_list(*parts)[:NEARBY]

    def same_source():
        cited = KnowledgeEvidence.objects.filter(source=source_id, supports=True).values("fact")[:CITED]
        return KnowledgeFact.objects.filter(pk__in=cited, **which).exclude(subject=page.subject).values_list(*parts)[:NEARBY]

    def sisters():
        if not page.genus:
            return ()
        species = Taxon.objects.filter(genus=page.genus).values_list("valid_species_id", flat=True)[:SISTERS]
        return of_species([f"species:{one}" for one in species if one])

    def anywhere():
        others = index.sections.get(section, ())
        return of_species(random.sample(others, min(ANYWHERE, len(others))))

    chosen, used, sizes = [], set(rules.name_keys(section, like.label, like.target, like.group)), [like.label]
    for names in (same_source, sisters, anywhere):
        near, far = [], []
        for label, target, group, region, aspect in dict.fromkeys(names()):
            keys = set(rules.name_keys(section, label, target, group))
            if rules.grain(section, label, target, aspect) == grain and not keys & page.taken and page.fits(section, grain, label):
                (near if _near(section, grain, like, label, group, region) else far).append((label, target, group, keys))
        random.shuffle(near)
        random.shuffle(far)
        for label, target, group, keys in near + far:
            if keys & used or (section == "size" and not _apart(label, sizes)):
                continue
            chosen.append(_option(section, grain, label, target, group))
            used |= keys
            sizes.append(label)
            if len(chosen) == n:
                return chosen
    return None


# --- handing out a statement -----------------------------------------------------------------------------------------------

def _key(subject, section, source_id, aspect, name):
    """The key of a statement: what is said (the first of its name's keys) about which species, by which source."""
    return hashlib.sha1("\x1f".join((subject, section, source_id, aspect, name)).encode()).hexdigest()


def _readers_settled(key, player):
    """True when enough proven readers agree that the source says this statement, False that it does not, None while
    they have not settled it. The player's own answer never counts."""
    others = list(FactGameAnswer.objects.filter(question=key, choice__in=JUDGED, source_shown=True).exclude(player=player)
                  .values_list("player_id", "choice"))
    if len(others) < rules.SETTLE_READERS:
        return None
    proven = set(FactGameReader.objects.filter(proven=True, player__in={one for one, _ in others}).values_list("player_id", flat=True))
    said = [choice == YES for one, choice in others if one in proven]
    for says in (True, False):
        if rules.settled_by(said.count(says), len(said)):
            return says
    return None


def _kind(page, fact, evidence, key, player, want):
    """What a fact is with this source, for somebody who wants a REAL statement or a KNOWN one; None when it is
    neither. A settled fact is never handed out as an open one: its answer is known."""
    readers = None if page.by_editor(fact, evidence) else _readers_settled(key, player)
    if readers is False:
        return None   # readers agree that it is not there: nobody needs to read that again
    if readers is None and not page.by_editor(fact, evidence):
        if want == REAL:
            return REAL
        return SURE if _base(fact) >= rules.SURE_FROM else None
    return SETTLED if want == KNOWN else None


def _make(player, asked, index, subject, section, want, fact_id="", source_id=""):
    """A statement about this species' facts of one section, saved; None when there is none to hand out. ``want``:
    REAL, a fact of ours that is not settled; MADE, a statement made up from one; KNOWN, a fact that is settled or
    that the release is sure of. ``fact_id`` and ``source_id``: that fact with that source."""
    page = _Taxon(subject)
    facts = page.askable(section, asked, want == KNOWN, fact_id)[:LOOK_AT]
    if not facts or not page.name:
        return None
    size = section == "size"
    for fact, evidence in page.with_sources(facts, asked.closed, source_id):
        if want == MADE:   # a real source of this species' facts, and something it does not say about it
            names = _wrong_names(page, fact, evidence.source_id, 1, index)
            if names is None:
                continue
            said = names[0]
        else:
            said = _option(section, rules.grain(section, fact.label, fact.target, fact.aspect), fact.label, fact.target, fact.group)
        key = _key(subject, section, evidence.source_id, fact.aspect if size else "",
                   rules.name_keys(section, said["label"], said["target"], said["group"])[0])
        if key in asked.questions:
            continue
        kind = MADE if want == MADE else _kind(page, fact, evidence, key, player, want)
        if kind is None:
            continue
        source = evidence.source
        row = FactGameAnswer(
            player=player, question=key, kind=kind, fact_id="" if kind == MADE else fact.pk, subject=subject, section=section,
            predicate=fact.predicate, source_id=evidence.source_id,
            shown={"name": page.name, "statement": said, "citation": source.citation or source.doi or source.pk,
                   "where": evidence.where, "link": _link(evidence), "source_kind": source.kind,
                   "aspect": fact.aspect if size else "", "sex": fact.sex if size else ""})
        try:
            with transaction.atomic():
                row.save()
        except IntegrityError:   # handed out a moment ago, in another tab
            row = FactGameAnswer.objects.filter(player=player, question=key, choice="").first()
        return row
    return None


def _from(waiting, player, asked, index, focus, want):
    """A statement from a list of (fact, source, subject, section) that are worth asking, if this player can get one."""
    waiting = [(fact_id, source_id, subject, section) for fact_id, source_id, subject, section in dict.fromkeys(waiting)
               if fact_id and fact_id not in asked.facts and source_id not in asked.closed and (not focus or section == focus)
               and index.has(subject, section)]
    random.shuffle(waiting)
    for fact_id, source_id, subject, section in waiting[:2]:
        if row := _make(player, asked, index, subject, section, want, fact_id, source_id):
            return row
    return None


def _from_pool(player, asked, index, focus):
    """A statement another reader answered and that is not settled yet: with more readers it can settle."""
    latest = (FactGameAnswer.objects.filter(kind=REAL, choice__in=JUDGED, settled="").exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    return _from(latest, player, asked, index, focus, REAL)


def _from_settled(player, asked, index, focus):
    """A settled fact, for a check: one that an editor's update made what it is, or that readers agree on."""
    Kind = KnowledgeEdit.Kind
    updates = (KnowledgeEdit.objects.filter(status__in=LIVE, fact__isnull=False).exclude(kind=Kind.REMOVE).order_by("-pk")
               .values_list("fact_id", "source_id", "subject", "predicate", "kind")[:POOL])
    agreed = (FactGameAnswer.objects.filter(settled=rules.READERS, right=True, choice=YES).exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    waiting = [(fact_id, source_id if kind == Kind.SOURCE else "", subject, SECTION_OF.get(predicate, ""))
               for fact_id, source_id, subject, predicate, kind in updates]   # another source settles it for that source only
    return _from(waiting + list(agreed), player, asked, index, focus, KNOWN)


def next_question(player, focus=""):
    """
    The statement this player answers next: the one they were handed and have not answered, else a new one. None when
    there is nothing to ask.

    A new one is a check now and then, more often for a new reader: half of the checks are made up, half are facts we
    know (settled ones when there are any, else ones the release is sure of). Otherwise it is what most needs a
    reader: a statement another reader answered that is not settled, then facts we are less sure of or that only one
    work states.
    """
    index = _Index()
    if not index:
        return None
    focus = focus if focus in rules.SECTIONS else ""
    asked = _Asked(player)
    for pk, section in asked.pending:
        if not focus or section == focus:
            row = FactGameAnswer.objects.filter(pk=pk, choice="").first()
            if row is not None and index.has(row.subject, row.section):
                return row
            FactGameAnswer.objects.filter(pk=pk, choice="").delete()   # its group was closed since
    share = CHECKS_NEW if asked.checks < NEW_READER or not asked.reliable else CHECKS_KNOWN
    draw = random.random()
    want = REAL if draw >= share else MADE if draw < share / 2 else KNOWN
    row = _from_pool(player, asked, index, focus) if want == REAL else _from_settled(player, asked, index, focus) if want == KNOWN else None
    if row is not None:
        return row
    for want in dict.fromkeys((want, REAL)):   # checks alone are no game: without a fact to read there is nothing
        for _ in range(TRIES):
            where = index.somewhere(focus)
            if where is None:
                return None
            if row := _make(player, asked, index, *where, want):
                return row
    return None


# --- answering -------------------------------------------------------------------------------------------------------------

def _tell_editors(row, player):
    """A denial of a fact of ours is a "Question this" on the fact's page, with the reader's note as a comment.
    Returns Flag.SENT, or "" when the page did not take it (the group was closed since, say)."""
    fact = KnowledgeFact.objects.filter(pk=row.fact_id).first() if row.fact_id else None
    if fact is None:
        return ""
    fact = put_on([fact], keep_removed=True, fact=fact.pk)[0]
    Reason = KnowledgeVote.Reason
    ways = [(Reason.OTHER, f"The source says: {row.text}")] if row.choice == NO and row.text else []
    for reason, text in (*ways, (Reason.NOT_IN_SOURCE, "")):   # without the note when the page will not take another comment
        try:
            knowledge_people.vote(fact, player, "question", reason, text)
            return Flag.SENT
        except Refused:
            continue
    return ""


def answer(player, row_id, pick, text="", seconds=None):
    """
    Save what a player answered to a statement they were handed, judge it, and judge the other answers to that
    statement again. Returns (the row, whether this was the answer): answering a second time changes nothing, the
    first stands.

    A "no" or "not mentioned" on a fact of ours that is not settled is at once a "Question this" on the fact's page.
    Not on a settled fact (the reader can still flag it after the result), and not while too many of the reader's
    latest checks were wrong: then the answer earns nothing and the flag is kept in the row, not sent.
    """
    question = FactGameAnswer.objects.filter(pk=row_id, player=player).values_list("question", flat=True).first()
    if question is None:
        raise Gone()
    if pick not in Choice.values:
        raise Refused("Please pick one of the answers.")
    paid = pick not in JUDGED or scores.reliable(player, but=row_id)
    with transaction.atomic():
        # Every answer to the statement, always in the same order: two players who answer it at once wait for each other
        rows = list(FactGameAnswer.objects.select_for_update().filter(question=question).order_by("pk"))
        row = next((one for one in rows if one.pk == row_id and one.player_id == player.pk), None)
        if row is None:
            raise Gone()
        if row.choice:
            return row, False
        row.choice, row.paid = pick, paid
        row.text = " ".join(str(text).replace("\x00", "").split())[:LONGEST_NOTE] if pick == NO else ""
        row.answered_at = timezone.now()
        if str(seconds).isdigit():
            row.seconds = min(int(seconds), LONGEST)
        if pick in (NO, ABSENT) and row.kind in (REAL, SURE):
            row.flag = _tell_editors(row, player) if paid else Flag.HELD
        row.save(update_fields=["choice", "paid", "text", "flag", "answered_at", "seconds"])
        proved = scores.count_again(scores.score(rows, others=rows) | {player.pk}) if pick in JUDGED else ()
    scores.follow(proved)
    return row, True


def flag(player, row_id, reason, text=""):
    """Question the fact of an answered statement on its page ("Question this"), with why. Never before answering,
    which would tell a fact from a made-up statement; not on a made-up one, there is no fact; and not while the
    reader's flags are held back."""
    row = FactGameAnswer.objects.filter(pk=row_id, player=player).first()
    if row is None or row.choice not in JUDGED:
        raise Refused("Please answer first.")
    fact = KnowledgeFact.objects.filter(pk=row.fact_id).first() if row.fact_id and row.kind != MADE else None
    if fact is None:
        raise Refused("There is no fact to flag here.")
    if not row.paid:
        raise Refused("Your flags are not sent just now. You can still question the fact on its species page.")
    fact = put_on([fact], keep_removed=True, fact=fact.pk)[0]
    knowledge_people.vote(fact, player, "question", reason, text)
    FactGameAnswer.objects.filter(pk=row.pk).update(flag=Flag.SENT)
    scores.rescore(questions=[row.question])   # the vote moves how sure we are, for the other readers
    return row


# --- what the pages of the game show ---------------------------------------------------------------------------------------

def statement(row):
    """What a row says, for a page: {"what": "Host plant", "value": "Picea abies", "italic": True}."""
    shown = row.shown
    what = SAYS[row.predicate]
    if row.section == "size" and shown.get("aspect"):
        what = shown["aspect"].capitalize() + (f" ({shown['sex']})" if shown.get("sex") else "")
    return {"what": what, "value": (shown.get("statement") or {}).get("text", ""), "italic": row.section not in ("places", "size")}


def question(row):
    """What a player sees of a statement. Nothing in it says whether it is a fact of ours, settled, or made up."""
    shown = row.shown
    return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": statement(row),
            "citation": shown["citation"], "where": shown["where"], "link": shown["link"]}


def species_link(row):
    """The species page, at the section the statement was about."""
    return reverse("species_page", args=[row.subject.partition(":")[2]]) + f"#kg-{row.section}"


def look(row):
    """What the result card says about an answered statement, as the pages are now."""
    pages = scores.Pages([row])
    pages.load_votes([row])
    others = list(FactGameAnswer.objects.filter(question=row.question, choice__in=JUDGED, source_shown=True)
                  .exclude(player=row.player_id).only("player", "choice"))
    proven = set(FactGameReader.objects.filter(proven=True, player__in={other.player_id for other in others}).values_list("player_id", flat=True))
    outcome = pages.judge(row, others, proven)
    said = Counter(other.choice for other in others)
    denied = row.choice in (NO, ABSENT)
    has_fact = bool(row.fact_id) and row.kind != MADE and row.fact_id in pages.by_id
    _, share, _ = scores.guard()
    if outcome.check:   # a check: passed; failed, which costs; or missed, which does not
        verdict = "passed" if outcome.right else "failed" if outcome.check == rules.CERTAIN else "missed"
    else:               # settled the way they answered, or the other way; or open
        verdict = "open" if not outcome.settled else "matched" if outcome.right else "other"
    return {
        "row": row, "question": question(row), "verdict": verdict, "settled": outcome.settled, "denied": denied,
        "made": row.kind == MADE and bool(outcome.check), "bonus": round(scores.settled_bonus()),
        "counts": [(label, said.get(value, 0), value == row.choice) for value, label in Choice.choices[:3]], "readers": len(others),
        "species": species_link(row), "sent": row.flag == Flag.SENT, "held": row.flag == Flag.HELD,
        "can_flag": has_fact and row.paid and row.flag != Flag.SENT, "reasons": KnowledgeVote.Reason.choices,
        "reason": KnowledgeVote.Reason.NOT_IN_SOURCE if denied else "", "needs": f"{share:.0%}",
    }


def _line(row):
    """One answer in "Your reading"."""
    judged = row.choice in JUDGED
    moved = judged and row.points_first is not None and round(row.points_first) != round(row.points)
    state = "" if not judged else "check" if row.proof is not None else "settled" if row.settled else "open"
    return {"name": row.shown.get("name", ""), "says": statement(row), "said": dict(Choice.choices).get(row.choice, row.choice),
            "judged": judged, "state": state, "right": row.right, "paid": row.paid, "held": row.flag == Flag.HELD, "points": row.points,
            "first": row.points_first if moved else None, "why": dict(FactGameAnswer.Why.choices).get(row.why, "") if moved else ""}


def reading(player, last=10):
    """A player's totals, how their latest checks went, and their last answers."""
    reader = FactGameReader.objects.filter(pk=player.pk).first() or FactGameReader(player=player)
    answered = FactGameAnswer.objects.filter(player=player).exclude(choice="")
    least, _ = scores.trust()
    recent = scores.latest_checks(player)
    _, share, grace = scores.guard()
    return {"reader": reader, "answers": answered.count(), "least": least, "recent": len(recent), "recent_right": sum(recent),
            "reliable": rules.reliable(recent, grace, share), "needs": f"{share:.0%}",
            "last": [_line(row) for row in answered.order_by("-answered_at", "-pk")[:last]]}
