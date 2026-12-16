"""
Fact Check: the statements (docs/fact_game.md).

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
from datetime import timedelta

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone

from . import fact_game_rules as rules
from . import fact_game_scores as scores
from . import knowledge_people
from .fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from .game import game_setting
from .knowledge_edits import LIVE, put_on
from .knowledge_load import RANKS
from .knowledge_load import SECTIONS as SECTION_OF
from .knowledge_models import KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from .knowledge_people import Refused
from .models import PlayerSkill, Taxon

JUDGED = rules.JUDGED
YES, NO, ABSENT, WRONG_OPT = rules.YES, rules.NO, rules.ABSENT, rules.WRONG_OPT
SETTLING_CHOICES = (YES, NO, ABSENT)   # answers that vote yes/no on the candidate fact (excludes MCQ distractor picks)
REAL, MADE, SETTLED, SURE = rules.REAL, rules.MADE, rules.SETTLED, rules.SURE
KNOWN = "known"   # what next_question asks _make for when it wants a check whose answer is yes: SETTLED, else SURE
Choice, Flag = FactGameAnswer.Choice, FactGameAnswer.Flag
SUBMODES = ("", "verify", "spot")
SPOT_SHARE = 0.5   # chance a reading card is Spot the Fact (MCQ) when submode is "All" ("")
# What a player can choose to read about, in the order of the pages
FOCUS = [(section, dict(KnowledgeFact.Section.choices)[section]) for section in ("hosts", "places", "fungi", "organisms", "size")]
# Progressive unlocks by fact kind (G5): start with hosts & places; L2 opens size; L3 opens fungi, other organisms,
# and picking a focus group; L4 prioritizes harder (disputed / low-confidence) questions.
KIND_LEVELS = {"hosts": 1, "places": 1, "size": 2, "fungi": 3, "organisms": 3}
GROUP_FOCUS_LEVEL = 3
HARDER_LEVEL = 4
RECALL_SHARE = 0.25   # chance a due recall check is mixed into Fact Check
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
PROMPT_WHAT = {
    "has_host": "host plant",
    "recorded_on_plant": "plant",
    "has_fungal_associate": "associated fungus",
    "has_natural_enemy": "natural enemy",
    "has_associated_organism": "associated organism",
    "occurs_in": "place",
    "has_measurement": "size",
}


class Gone(Exception):
    """The question is no longer there: the facts were updated since it was handed out."""


# --- which species can be asked about --------------------------------------------------------------------------------------

def _open_species(groups):
    """The subjects of the species in these open groups."""
    which = Q()
    for group in groups:
        rank, _, name = group.partition(":")
        if rank in RANKS and name:
            which |= Q(**{f"{rank}__iexact": name})
        elif rank == "species" and name:
            which |= Q(valid_species_id=name)
    if not which:
        return []
    return [f"species:{one}" for one in Taxon.objects.filter(which).values_list("valid_species_id", flat=True) if one]


_READABLE_URL_Q = (
    Q(url__startswith="https://")
    | Q(url__startswith="http://")
    | Q(source__url__startswith="https://")
    | Q(source__url__startswith="http://")
    | ~Q(source__doi="")
)


class _Index:
    """{section: the open species that have readable-source facts of that section}, kept in the cache for a few minutes:
    a question starts from one of these at random, so no question ever looks through all the facts."""

    def __init__(self):
        groups = sorted(KnowledgeOpenGroup.objects.values_list("pk", flat=True))
        self.sections, self._sets = {}, {}
        if not groups:
            return   # nothing is open: nothing is asked, and nothing was looked up
        stamp = "|".join([str(cache.get(scores.RELEASE_SEEN)), *groups])
        key = "fact_game:index:v2:" + hashlib.sha1(stamp.encode()).hexdigest()[:20]
        found = cache.get(key)
        if found is None:
            found = defaultdict(list)
            pairs = KnowledgeEvidence.objects.filter(
                _READABLE_URL_Q,
                supports=True,
                source__kind__in=rules.READABLE,
                fact__in_release=True,
                fact__predicate__in=rules.PREDICATES,
                fact__subject__in=_open_species(groups),
            ).values_list("fact__subject", "fact__section").distinct()
            for subject, section in pairs:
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
    def __init__(self, player, extra_closed=None):
        rows = list(FactGameAnswer.objects.filter(player=player).order_by("pk")
                    .values_list("pk", "question", "fact_id", "source_id", "section", "choice", "proof",
                                 "round", "source_shown", "answered_at"))
        self.pending = [(pk, section) for pk, _, _, _, section, choice, _, _, _, _ in rows if not choice]
        self.questions = {row[1] for row in rows}
        self.facts = {row[2] for row in rows if row[2]}                           # never the same fact twice
        self.closed = {row[3] for row in rows if row[5] == Choice.NO_ACCESS}     # sources they could not open
        if extra_closed:
            self.closed.update(extra_closed)
        checks = [row[6] for row in rows if row[6] is not None]
        last, share, grace = scores.guard()
        self.checks, self.reliable = len(checks), rules.reliable(checks[-last:], grace, share)
        cutoff = timezone.now() - timedelta(days=recall_delay_days())
        recalled_q = {row[1] for row in rows if row[7] >= 2}
        self.has_due_recall = any(
            row[7] == 1 and row[8] and row[5] in JUDGED and row[9] is not None and row[9] <= cutoff and row[1] not in recalled_q
            for row in rows
        )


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

    def askable(self, section, asked, known=False, fact_id="", harder=False):
        """The facts of one section this player can be asked, those that most need a reader first. ``known``: only
        those we are sure of, for a check, the ones an editor settled first. ``harder``: Level 4+ prioritizes
        disputed or lower-confidence facts."""
        found = [fact for fact in self.facts
                 if fact.section == section and fact.predicate in rules.PREDICATES and fact.pk not in asked.facts
                 and rules.grain(section, fact.label, fact.target, fact.aspect) and (not fact_id or fact.pk == fact_id)
                 and (not known or fact_id or _base(fact) >= rules.SURE_FROM)]
        random.shuffle(found)
        if known:
            found.sort(key=lambda fact: _base(fact) < 1.0)
        elif harder:
            found.sort(key=lambda fact: (not fact.disputed, _base(fact), fact.works > 1))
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


def _wrong_names(page, like, source_id, n, index, level=None):
    """
    ``n`` names of the same kind as the fact ``like`` that no source gives for this species; None when there are not
    that many good ones.

    First the names the same source gives for other taxa, then those of sister species, then those of any open
    species. Only names as fine as the fact's own (a species beside species, a state beside states), and no two that
    mean the same.

    When ``level`` is passed, distractors adapt to the player's level:
      - Levels 1–2: prefer ``far`` (easier to exclude) distractors first, falling back to ``near`` only if needed.
      - Level 3: mix roughly half ``near`` and half ``far`` distractors.
      - Level 4+: prefer ``near`` (harder to exclude) distractors first, falling back to ``far`` only if needed.
    When ``level`` is None, preserves the original ordering for backwards compatibility.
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

    def take_from(pool, limit):
        taken = 0
        for label, target, group, keys in pool:
            if taken >= limit or len(chosen) >= n:
                break
            if keys & used or (section == "size" and not _apart(label, sizes)):
                continue
            chosen.append(_option(section, grain, label, target, group))
            used.update(keys)
            sizes.append(label)
            taken += 1
        return taken

    if level is None:
        for names in (same_source, sisters, anywhere):
            near, far = [], []
            for label, target, group, region, aspect in dict.fromkeys(names()):
                keys = set(rules.name_keys(section, label, target, group))
                if rules.grain(section, label, target, aspect) == grain and not keys & page.taken and page.fits(section, grain, label):
                    (near if _near(section, grain, like, label, group, region) else far).append((label, target, group, keys))
            random.shuffle(near)
            random.shuffle(far)
            take_from(near + far, n - len(chosen))
            if len(chosen) == n:
                return chosen
        return None

    # Adaptive level-based selection: bucket valid candidates by trait proximity (_near) and source proximity.
    hard_near, mid_near, mid_far, easy_far = [], [], [], []
    seen_keys = set()

    def collect(fetcher, source_near):
        for label, target, group, region, aspect in dict.fromkeys(fetcher()):
            keys = set(rules.name_keys(section, label, target, group))
            if keys & seen_keys:
                continue
            if rules.grain(section, label, target, aspect) != grain or keys & page.taken or not page.fits(section, grain, label):
                continue
            seen_keys.update(keys)
            item = (label, target, group, keys)
            trait_near = _near(section, grain, like, label, group, region)
            if trait_near:
                (hard_near if source_near else mid_near).append(item)
            else:
                (mid_far if source_near else easy_far).append(item)

    collect(same_source, True)
    collect(sisters, True)
    # Level 4+ can return immediately if same-source/sister near distractors already satisfy n valid distinct picks.
    if level >= 4 and len(hard_near) >= n:
        random.shuffle(hard_near)
        take_from(hard_near, n)
        if len(chosen) == n:
            return chosen
        chosen.clear()
        used.clear()
        used.update(rules.name_keys(section, like.label, like.target, like.group))
        sizes[:] = [like.label]

    collect(anywhere, False)
    for bucket in (hard_near, mid_near, mid_far, easy_far):
        random.shuffle(bucket)

    if level <= 2:
        take_from(easy_far + mid_far + mid_near + hard_near, n)
    elif level == 3:
        near_pool = hard_near + mid_near
        far_pool = easy_far + mid_far
        if not near_pool:
            near_pool, far_pool = mid_far, easy_far
        elif not far_pool:
            near_pool, far_pool = hard_near, mid_near
        want_near = random.choice((n // 2, (n + 1) // 2))
        want_far = n - want_near
        take_from(near_pool, want_near)
        take_from(far_pool, want_far)
        if len(chosen) < n:
            take_from(far_pool + near_pool, n - len(chosen))
    else:
        take_from(hard_near + mid_near + mid_far + easy_far, n)

    return chosen if len(chosen) == n else None


# --- handing out a statement -----------------------------------------------------------------------------------------------

def _key(subject, section, source_id, aspect, name):
    """The key of a statement: what is said (the first of its name's keys) about which species, by which source."""
    return hashlib.sha1("\x1f".join((subject, section, source_id, aspect, name)).encode()).hexdigest()


def _readers_settled(key, player, subject=None):
    """True when enough distinct proven readers agree that the source says this statement, False that it does not,
    None while they have not settled it. The player's own answer never counts. Uses Literature-expert weights.
    Excludes WRONG_OPT distractor picks so they never count as NO votes."""
    others = list(FactGameAnswer.objects.filter(question=key, choice__in=SETTLING_CHOICES, source_shown=True).exclude(player=player)
                  .values_list("player_id", "choice", "subject"))
    if len(others) < rules.SETTLE_READERS:
        return None
    proven = set(FactGameReader.objects.filter(proven=True, player__in={one for one, _, _ in others}).values_list("player_id", flat=True))
    if len(proven) < rules.SETTLE_READERS:
        return None
    subj = subject or others[0][2]
    weights = scores.lit_weights_for(proven, [subj]).get(subj, {})
    yes = total = 0.0
    distinct = 0
    seen = set()
    for pid, choice, _ in others:
        if pid in proven and pid not in seen:
            seen.add(pid)
            w = weights.get(pid, 1.0)
            total += w
            distinct += 1
            if choice == YES:
                yes += w
    no = total - yes
    if rules.settled_by(yes, total, distinct):
        return True
    if rules.settled_by(no, total, distinct):
        return False
    return None


def _kind(page, fact, evidence, key, player, want):
    """What a fact is with this source, for somebody who wants a REAL statement or a KNOWN one; None when it is
    neither. A settled fact is never handed out as an open one: its answer is known."""
    readers = None if page.by_editor(fact, evidence) else _readers_settled(key, player, subject=page.subject)
    if readers is False:
        return None   # readers agree that it is not there: nobody needs to read that again
    if readers is None and not page.by_editor(fact, evidence):
        if want == REAL:
            return REAL
        return SURE if _base(fact) >= rules.SURE_FROM else None
    return SETTLED if want == KNOWN else None


def _make(player, asked, index, subject, section, want, fact_id="", source_id="", harder=False, style="verify", level=None):
    """A statement about this species' facts of one section, saved; None when there is none to hand out. ``want``:
    REAL, a fact of ours that is not settled; MADE, a statement made up from one; KNOWN, a fact that is settled or
    that the release is sure of. ``style``: "verify" (single statement) or "mcq" (Spot the Fact 4 options + None,
    falling back cleanly to "verify" if not enough valid distractors can be built)."""
    page = _Taxon(subject)
    facts = page.askable(section, asked, want == KNOWN, fact_id, harder=harder)[:LOOK_AT]
    if not facts or not page.name:
        return None
    size = section == "size"
    for fact, evidence in page.with_sources(facts, asked.closed, source_id):
        row_style = style if style in ("verify", "mcq") else "verify"
        options = None
        candidate_index = None
        if want == MADE:   # a real source of this species' facts, and something it does not say about it
            said = None
            key = ""
            if row_style == "mcq":
                names = _wrong_names(page, fact, evidence.source_id, 4, index, level=level)
                if names is not None:
                    options = list(names)
                    random.shuffle(options)
                    for opt in options:
                        cand_key = _key(subject, section, evidence.source_id, fact.aspect if size else "",
                                        rules.name_keys(section, opt["label"], opt["target"], opt["group"])[0])
                        if cand_key not in asked.questions:
                            said, key = opt, cand_key
                            break
                    if said is None:
                        continue
                else:
                    row_style = "verify"
            if row_style == "verify":
                names = _wrong_names(page, fact, evidence.source_id, 1, index, level=level)
                if names is None:
                    continue
                said = names[0]
                key = _key(subject, section, evidence.source_id, fact.aspect if size else "",
                           rules.name_keys(section, said["label"], said["target"], said["group"])[0])
                if key in asked.questions:
                    continue
            kind = MADE
        else:
            said = _option(section, rules.grain(section, fact.label, fact.target, fact.aspect), fact.label, fact.target, fact.group)
            key = _key(subject, section, evidence.source_id, fact.aspect if size else "",
                       rules.name_keys(section, said["label"], said["target"], said["group"])[0])
            if key in asked.questions:
                continue
            kind = _kind(page, fact, evidence, key, player, want)
            if kind is None:
                continue
            if row_style == "mcq":
                distractors = _wrong_names(page, fact, evidence.source_id, 3, index, level=level)
                if distractors is not None:
                    tagged = [(said, True)] + [(opt, False) for opt in distractors]
                    random.shuffle(tagged)
                    options = [opt for opt, _ in tagged]
                    candidate_index = next(i for i, (_, is_cand) in enumerate(tagged) if is_cand)
                else:
                    row_style = "verify"
        source = evidence.source
        shown = {
            "name": page.name,
            "statement": said,
            "citation": source.citation or source.doi or source.pk,
            "where": evidence.where,
            "link": _link(evidence),
            "source_kind": source.kind,
            "aspect": fact.aspect if size else "",
            "sex": fact.sex if size else "",
            "style": row_style,
        }
        if row_style == "mcq":
            shown["options"] = options
            shown["candidate_index"] = candidate_index
        row = FactGameAnswer(
            player=player, question=key, kind=kind, fact_id="" if kind == MADE else fact.pk, subject=subject, section=section,
            predicate=fact.predicate, source_id=evidence.source_id, shown=shown)
        try:
            with transaction.atomic():
                row.save()
        except IntegrityError:   # handed out a moment ago, in another tab
            row = FactGameAnswer.objects.filter(player=player, question=key, choice="").first()
        return row
    return None


def _from(waiting, player, asked, index, focus, want, allowed=None, group_subjects=None, style="verify", level=None):
    """A statement from a list of (fact, source, subject, section) that are worth asking, if this player can get one."""
    waiting = [(fact_id, source_id, subject, section) for fact_id, source_id, subject, section in dict.fromkeys(waiting)
               if fact_id and fact_id not in asked.facts and source_id not in asked.closed and (not focus or section == focus)
               and (allowed is None or section in allowed)
               and (group_subjects is None or subject in group_subjects)
               and index.has(subject, section)]
    random.shuffle(waiting)
    for fact_id, source_id, subject, section in waiting[:2]:
        if row := _make(player, asked, index, subject, section, want, fact_id, source_id, style=style, level=level):
            return row
    return None


def _from_pool(player, asked, index, focus, allowed=None, group_subjects=None, style="verify", level=None):
    """A statement another reader answered and that is not settled yet: with more readers it can settle."""
    latest = (FactGameAnswer.objects.filter(kind=REAL, choice__in=JUDGED, settled="").exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    return _from(latest, player, asked, index, focus, REAL, allowed=allowed, group_subjects=group_subjects, style=style, level=level)


def _from_settled(player, asked, index, focus, allowed=None, group_subjects=None, style="verify", level=None):
    """A settled fact, for a check: one that an editor's update made what it is, or that readers agree on."""
    Kind = KnowledgeEdit.Kind
    updates = (KnowledgeEdit.objects.filter(status__in=LIVE, fact__isnull=False).exclude(kind=Kind.REMOVE).order_by("-pk")
               .values_list("fact_id", "source_id", "subject", "predicate", "kind")[:POOL])
    agreed = (FactGameAnswer.objects.filter(settled=rules.READERS, right=True, choice=YES).exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    waiting = [(fact_id, source_id if kind == Kind.SOURCE else "", subject, SECTION_OF.get(predicate, ""))
               for fact_id, source_id, subject, predicate, kind in updates]   # another source settles it for that source only
    return _from(waiting + list(agreed), player, asked, index, focus, KNOWN, allowed=allowed, group_subjects=group_subjects, style=style, level=level)


def recall_delay_days():
    """Days after reading a source before it can return as a scored memory check (G2)."""
    return int(game_setting("GAME_SOURCE_RECALL_DAYS", rules.RECALL_DELAY_DAYS))


def player_focus_group(player, info=None):
    """The player's GamePreference taxonomic focus as 'rank:value', or '' when unset or locked."""
    from . import game

    found = game.player_focus(player, info=info)
    return f"{found[0]}:{found[1]}" if found else ""


def group_label(group):
    """Display label for a 'rank:value' taxon focus subject, e.g. 'Ips (genus)'."""
    if not group:
        return ""
    rank, _, name = group.partition(":")
    return f"{name} ({rank})" if rank in RANKS and name else ""


def unlocks_for(player, info=None):
    """Progressive Fact Check unlocks based on the player's unified level (G5)."""
    from . import game_levels

    if info is None:
        info = game_levels.for_player(player)
    level = info["level"]
    granted_all = bool(info.get("granted")) and set(info.get("granted", ())) == set(game_levels.PERKS)
    kinds = []
    unlocked_sections = set()
    for key, label in FOCUS:
        need = KIND_LEVELS.get(key, 1)
        ok = granted_all or level >= need
        if ok:
            unlocked_sections.add(key)
        kinds.append({"key": key, "label": label, "unlocked": ok, "level": need})
    focus_ranks = [
        {"rank": r, "unlocked": perk in info["perks"], "level": game_levels.perk_level(perk)}
        for r, perk in game_levels.FOCUS_PERK.items()
    ]
    has_focus_perk = any(r["unlocked"] for r in focus_ranks)
    return {
        "level": level,
        "kinds": kinds,
        "unlocked_sections": unlocked_sections,
        "can_pick_group": granted_all or level >= GROUP_FOCUS_LEVEL or has_focus_perk,
        "has_focus_perk": has_focus_perk,
        "focus_ranks": focus_ranks,
        "harder": granted_all or level >= HARDER_LEVEL,
    }


def open_groups_for_picker():
    """Open beetle groups players at Level 3+ can focus on."""
    out = []
    for subject in KnowledgeOpenGroup.objects.order_by("subject").values_list("subject", flat=True):
        rank, _, name = subject.partition(":")
        if rank in RANKS and name:
            out.append((subject, f"{name} ({rank})"))
    return out


def _group_subjects(group):
    """Set of species:<id> subjects in a focus group (e.g. 'genus:Ips'), or None if no group filter."""
    if not group:
        return None
    rank, _, name = group.partition(":")
    if rank not in RANKS or not name:
        return None
    return set(_open_species([group]))


def _next_recall(player, focus="", allowed_sections=None, group_subjects=None):
    """
    G2 recall: pick a statement this player read with its source at least ``recall_delay_days()`` ago that is
    currently settled or firmly known, and has not been asked as round=2 yet. Returns a saved FactGameAnswer
    with round=2 and source_shown=False, or None if none is due.
    """
    cutoff = timezone.now() - timedelta(days=recall_delay_days())
    already_recalled = set(
        FactGameAnswer.objects.filter(player=player, round__gte=2).values_list("question", flat=True)
    )
    qs = FactGameAnswer.objects.filter(
        player=player, round=1, source_shown=True, choice__in=JUDGED, answered_at__lte=cutoff,
    ).order_by("answered_at", "pk")
    if focus:
        qs = qs.filter(section=focus)
    elif allowed_sections is not None:
        qs = qs.filter(section__in=list(allowed_sections))
    if group_subjects is not None:
        qs = qs.filter(subject__in=list(group_subjects))
    candidates = [r for r in qs[:60] if r.question not in already_recalled]
    if not candidates:
        return None
    pages = scores.Pages(candidates)
    pages.load_votes(candidates)
    others_by_q = defaultdict(list)
    other_players = set()
    for other in FactGameAnswer.objects.filter(
        question__in={c.question for c in candidates}, choice__in=SETTLING_CHOICES, source_shown=True,
    ).only("question", "player", "choice", "source_shown"):
        others_by_q[other.question].append(other)
        if other.player_id != player.pk:
            other_players.add(other.player_id)
    proven = (
        set(FactGameReader.objects.filter(proven=True, player__in=other_players).values_list("player_id", flat=True))
        if other_players else set()
    )
    lit_w = scores.lit_weights_for(proven, {c.subject for c in candidates})

    random.shuffle(candidates)
    for orig in candidates:
        stated, readers, gone = pages.case(
            orig, [o for o in others_by_q[orig.question] if o.player_id != player.pk], proven,
            weights=lit_w.get(orig.subject),
        )
        outcome = rules.judge(orig.choice, orig.kind, stated, readers, gone)
        # Recall only asks statements whose truth we know (settled, made-up still absent, or firm release fact)
        knowable = bool(outcome.settled) or (orig.kind == MADE and stated is None) or rules.firm(stated)
        if not knowable:
            continue
        shown = {
            "name": orig.shown.get("name", ""),
            "statement": orig.shown.get("statement", {}),
            "aspect": orig.shown.get("aspect", ""),
            "sex": orig.shown.get("sex", ""),
            "citation": orig.shown.get("citation", ""),
            "where": orig.shown.get("where", ""),
            "link": orig.shown.get("link", ""),
            "source_kind": orig.shown.get("source_kind", ""),
        }
        row = FactGameAnswer(
            player=player, question=orig.question, round=2, source_shown=False,
            kind=orig.kind, fact_id=orig.fact_id, subject=orig.subject, section=orig.section,
            predicate=orig.predicate, source_id=orig.source_id, shown=shown,
        )
        try:
            with transaction.atomic():
                row.save()
        except IntegrityError:
            row = FactGameAnswer.objects.filter(player=player, question=orig.question, round=2, choice="").first()
        return row
    return None


def _fallback_where(asked, index, sections_pool, group_subjects=None):
    """When random draws miss (a group or section is nearly exhausted), find remaining (subject, section) pairs in one
    query so players are not shown a false empty queue."""
    eligible_subjects = set()
    for sec in sections_pool:
        for subj in index.sections.get(sec, ()):
            if group_subjects is None or subj in group_subjects:
                eligible_subjects.add(subj)
    if not eligible_subjects:
        return []
    qs = KnowledgeEvidence.objects.filter(
        _READABLE_URL_Q,
        supports=True,
        source__kind__in=rules.READABLE,
        fact__in_release=True,
        fact__predicate__in=rules.PREDICATES,
        fact__section__in=sections_pool,
        fact__subject__in=list(eligible_subjects),
    ).exclude(fact_id__in=asked.facts)
    if asked.closed:
        qs = qs.exclude(source_id__in=asked.closed)
    pairs = list(qs.values_list("fact__subject", "fact__section").distinct()[:24])
    random.shuffle(pairs)
    return pairs


def _pick_style(submode):
    """Reading card style for a sub-mode: "verify", "mcq" (Spot the Fact), or ~50/50 mix for "" (All)."""
    if submode == "verify":
        return "verify"
    if submode == "spot":
        return "mcq"
    return "mcq" if random.random() < SPOT_SHARE else "verify"


def _matches_submode(row, submode):
    """Whether an unanswered pending row fits the selected Fact Check sub-mode."""
    if not submode:
        return True
    if not row.source_shown:
        return False
    is_mcq = (row.shown or {}).get("style") == "mcq"
    return is_mcq if submode == "spot" else not is_mcq


def next_question(player, focus="", group=None, mode="", enforce_unlocks=False, submode="", extra_closed=None, info=None):
    """
    The statement this player answers next: the one they were handed and have not answered, a due memory recall
    check (G2), or a new reading statement (Verify a Fact or Spot the Fact). None when there is nothing to ask.

    When ``group`` is None, the player's GamePreference taxonomic focus (subfamily, tribe, or genus) applies
    automatically. Pass ``group=""`` to ask across all open groups explicitly.

    ``submode``: "" (All — mixes Verify a Fact and Spot the Fact ~50/50 plus due recall checks), "verify"
    (Verify a Fact only), or "spot" (Spot the Fact MCQ only, falling back to verify when < 3 distractors exist).

    ``extra_closed``: optional iterable of source_ids skipped during the current session to avoid re-offering.

    When ``enforce_unlocks`` is True (web play), sections follow the player's progressive level unlocks (G5),
    focus group requires Level 3+ (or a focus perk), Level 4+ prioritizes harder disputed/low-confidence facts,
    and client-supplied ``mode`` overrides (e.g. direct ``mode=recall`` farming) are ignored.
    """
    index = _Index()
    if not index:
        return None
    if enforce_unlocks:
        mode = ""
    submode = submode if submode in SUBMODES else ""
    unlocks = None
    if enforce_unlocks or (submode == "spot" and info is None):
        from . import game_levels

        if info is None:
            info = game_levels.for_player(player)
        if enforce_unlocks:
            unlocks = unlocks_for(player, info=info)
    allowed = unlocks["unlocked_sections"] if unlocks else set(rules.SECTIONS)
    harder = unlocks["harder"] if unlocks else False
    if group is None:
        group = player_focus_group(player, info=info)
    if unlocks and not unlocks["can_pick_group"]:
        group = ""
    group_subjects = _group_subjects(group)

    focus = focus if focus in rules.SECTIONS and focus in allowed else ""
    asked = _Asked(player, extra_closed=extra_closed)
    for pk, section in asked.pending:
        if (not focus or section == focus) and section in allowed:
            row = FactGameAnswer.objects.filter(pk=pk, choice="").first()
            if row is not None and (not row.source_shown or index.has(row.subject, row.section)):
                if row.source_shown and row.source_id in asked.closed:
                    continue
                if group_subjects is None or row.subject in group_subjects:
                    if not mode or (mode == "recall" and not row.source_shown) or (mode == "read" and row.source_shown):
                        if mode == "recall" or _matches_submode(row, submode):
                            return row
            elif row is not None:
                FactGameAnswer.objects.filter(pk=pk, choice="").delete()   # its group was closed since

    # G2: hand out a memory recall check when explicitly requested or mixed in under "All" (skip queries when none are due)
    if mode == "recall" or (mode != "read" and not submode and asked.has_due_recall and random.random() < RECALL_SHARE):
        recalled = _next_recall(player, focus=focus, allowed_sections=allowed, group_subjects=group_subjects)
        if recalled is not None or mode == "recall":
            return recalled

    share = CHECKS_NEW if asked.checks < NEW_READER or not asked.reliable else CHECKS_KNOWN
    draw = random.random()
    want = REAL if draw >= share else MADE if draw < share / 2 else KNOWN
    style = _pick_style(submode)
    if unlocks is not None:
        level = unlocks["level"]
    elif info is not None:
        level = info["level"]
    elif style == "mcq":
        from . import game_levels

        level = game_levels.for_player(player)["level"]
    else:
        level = None
    row = (_from_pool(player, asked, index, focus, allowed=allowed, group_subjects=group_subjects, style=style, level=level) if want == REAL
           else _from_settled(player, asked, index, focus, allowed=allowed, group_subjects=group_subjects, style=style, level=level) if want == KNOWN else None)
    if row is not None:
        return row
    sections_pool = [focus] if focus else [s for s in index.sections if s in allowed and index.sections.get(s)]
    if not sections_pool:
        return None
    group_pairs = None
    if group_subjects is not None:
        group_pairs = [(s, sec) for sec in sections_pool for s in index.sections.get(sec, ()) if s in group_subjects]
        if not group_pairs:
            return None
    fallback = None
    for want in dict.fromkeys((want, REAL)):   # checks alone are no game: without a fact to read there is nothing
        tried = set()
        if group_pairs is not None:
            pool = list(group_pairs)
            random.shuffle(pool)
            for where in pool[:TRIES]:
                tried.add(where)
                if row := _make(player, asked, index, *where, want, harder=harder, style=style, level=level):
                    return row
        else:
            for _ in range(TRIES):
                if not enforce_unlocks:
                    where = index.somewhere(focus)
                    if where is None:
                        return None
                else:
                    sec = random.choices(sections_pool, weights=[len(index.sections[s]) for s in sections_pool])[0]
                    where = (random.choice(index.sections[sec]), sec)
                if where in tried:
                    continue
                tried.add(where)
                if row := _make(player, asked, index, *where, want, harder=harder, style=style, level=level):
                    return row
        if fallback is None:
            fallback = _fallback_where(asked, index, sections_pool, group_subjects=group_subjects)
        for where in fallback:
            if where in tried:
                continue
            tried.add(where)
            if row := _make(player, asked, index, *where, want, harder=harder, style=style, level=level):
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
            knowledge_people.vote(fact, player, "question", reason, text, require_open=True)
            return Flag.SENT
        except Refused:
            continue
    return ""


def _is_mcq(row):
    return bool(row.source_shown and (row.shown or {}).get("style") == "mcq" and (row.shown or {}).get("options"))


def answer(player, row_id, pick, text="", seconds=None):
    """
    Save what a player answered to a statement they were handed, judge it, and judge the other answers to that
    statement again. Returns (the row, whether this was the answer): answering a second time changes nothing, the
    first stands.

    A "no" or "not mentioned" (or "none" in Spot the Fact) on a fact of ours that is not settled is at once a
    "Question this" on the fact's page. Not on a settled fact (the reader can still flag it after the result), and
    not while too many of the reader's latest checks were wrong: then the answer earns nothing and the flag is kept
    in the row, not sent.
    """
    question = FactGameAnswer.objects.filter(pk=row_id, player=player).values_list("question", flat=True).first()
    if question is None:
        raise Gone()
    pick = str(pick or "")
    is_skip_pick = pick in (Choice.SKIP, Choice.NO_ACCESS)
    is_opt_pick = pick.startswith("opt:") and pick[4:].isdigit()
    if pick not in (YES, NO, ABSENT, Choice.SKIP, Choice.NO_ACCESS, "none") and not is_opt_pick:
        raise Refused("Please pick one of the answers.")
    paid = is_skip_pick or scores.reliable(player, but=row_id)
    with transaction.atomic():
        # Every answer to the statement, always in the same order: two players who answer it at once wait for each other
        rows = list(FactGameAnswer.objects.select_for_update().filter(question=question).order_by("pk"))
        row = next((one for one in rows if one.pk == row_id and one.player_id == player.pk), None)
        if row is None:
            raise Gone()
        if row.choice:
            return row, False
        note = " ".join(str(text).replace("\x00", "").split())[:LONGEST_NOTE]
        update_fields = ["choice", "paid", "text", "flag", "answered_at", "seconds"]
        if not row.source_shown:
            if pick not in (YES, NO, Choice.SKIP):
                raise Refused("Please answer Yes, No, or Skip.")
            row.choice, row.paid = pick, paid
            row.text = ""
        elif _is_mcq(row):
            options = row.shown.get("options") or []
            if is_skip_pick:
                row.choice, row.paid, row.text = pick, True, ""
            elif pick == "none":
                row.picked = "none"
                row.text = note
                row.choice = Choice.NO if note else Choice.ABSENT
                row.paid = paid
                update_fields.append("picked")
                if row.kind in (REAL, SURE):
                    row.flag = _tell_editors(row, player) if paid else Flag.HELD
            elif is_opt_pick:
                idx = int(pick[4:])
                if idx < 0 or idx >= len(options):
                    raise Refused("Please pick one of the answers.")
                row.picked = str(options[idx].get("text", ""))[:500]
                row.shown = {**row.shown, "picked_index": idx}
                cand_idx = row.shown.get("candidate_index")
                row.choice = Choice.YES if (cand_idx is not None and idx == cand_idx) else Choice.WRONG_OPT
                row.paid = paid
                row.text = ""
                update_fields.extend(["picked", "shown"])
            else:
                raise Refused("Please pick one of the answers.")
        else:
            if pick not in (YES, NO, ABSENT, Choice.SKIP, Choice.NO_ACCESS):
                raise Refused("Please pick one of the answers.")
            row.choice, row.paid = pick, paid
            row.text = note if pick == NO else ""
            if pick in (NO, ABSENT) and row.kind in (REAL, SURE):
                row.flag = _tell_editors(row, player) if paid else Flag.HELD
        row.answered_at = timezone.now()
        if str(seconds).isdigit():
            row.seconds = min(int(seconds), LONGEST)
        row.save(update_fields=update_fields)
        proved = scores.count_again(scores.score(rows, others=rows) | {player.pk}) if row.choice in JUDGED else ()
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
    knowledge_people.vote(fact, player, "question", reason, text, require_open=True)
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


def _prompt_what(row):
    """Lowercase noun phrase for 'Which <what> does this source state?' in Spot the Fact."""
    shown = row.shown or {}
    if row.section == "size" and shown.get("aspect"):
        return shown["aspect"].lower() + (f" ({shown['sex']})" if shown.get("sex") else "")
    return PROMPT_WHAT.get(row.predicate, SAYS.get(row.predicate, "fact").lower())


def question(row):
    """What a player sees of a statement. Nothing in it says whether it is a fact of ours, settled, or made up.
    For recall (source_shown=False), the source citation and link are omitted.
    For Spot the Fact (style='mcq'), ONLY option indices 0..3 and display text are exposed (zero leakage)."""
    shown = row.shown
    says = statement(row)
    if not row.source_shown:
        return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": says,
                "source_shown": False, "is_recall": True, "style": "recall", "options": [],
                "citation": "", "where": "", "link": ""}
    if _is_mcq(row):
        italic = says["italic"]
        opts = [
            {"index": i, "text": opt.get("text", ""), "italic": italic}
            for i, opt in enumerate(shown["options"])
        ]
        mcq_says = {"what": says["what"], "value": "", "italic": italic}
        return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": mcq_says,
                "prompt_what": _prompt_what(row), "source_shown": True, "is_recall": False, "style": "mcq",
                "options": opts, "citation": shown["citation"], "where": shown["where"], "link": shown["link"]}
    return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": says,
            "source_shown": True, "is_recall": False, "style": "verify", "options": [],
            "citation": shown["citation"], "where": shown["where"], "link": shown["link"]}


def species_link(row):
    """The species page, at the section the statement was about."""
    return reverse("species_page", args=[row.subject.partition(":")[2]]) + f"#kg-{row.section}"


def look(row):
    """What the result card says about an answered statement, as the pages are now."""
    pages = scores.Pages([row])
    pages.load_votes([row])
    others = list(FactGameAnswer.objects.filter(question=row.question, choice__in=SETTLING_CHOICES, source_shown=True)
                  .exclude(player=row.player_id).only("player", "choice"))
    proven = set(FactGameReader.objects.filter(proven=True, player__in={other.player_id for other in others}).values_list("player_id", flat=True))
    weights = scores.lit_weights_for(proven, [row.subject]).get(row.subject)
    outcome = pages.judge(row, others, proven, weights=weights)
    said = Counter(other.choice for other in others)
    denied = row.choice in (NO, ABSENT)
    has_fact = bool(row.fact_id) and row.kind != MADE and row.fact_id in pages.by_id
    _, share, _ = scores.guard()
    if not row.source_shown:
        verdict = "recall_right" if outcome.right else "recall_wrong"
    elif outcome.check:   # a check: passed; failed, which costs; or missed, which does not
        verdict = "passed" if outcome.right else "failed" if outcome.check == rules.CERTAIN else "missed"
    elif row.choice == WRONG_OPT:
        verdict = "wrong_opt"
    else:               # settled the way they answered, or the other way; or open
        verdict = "open" if not outcome.settled else "matched" if outcome.right else "other"
    says = statement(row)
    is_mcq = _is_mcq(row)
    made_check = row.kind == MADE and bool(outcome.check)
    mcq_options = []
    if is_mcq:
        shown = row.shown or {}
        opts = shown.get("options") or []
        cand_idx = shown.get("candidate_index")
        picked_idx = shown.get("picked_index")
        italic = says["italic"]
        for i, opt in enumerate(opts):
            mcq_options.append({
                "text": opt.get("text", ""),
                "italic": italic,
                "mine": picked_idx == i and row.choice in (YES, WRONG_OPT),
                "is_candidate": cand_idx is not None and i == cand_idx and row.kind != MADE,
            })
        mcq_options.append({
            "text": "None of these are in the source",
            "italic": False,
            "mine": row.choice in (NO, ABSENT),
            "is_candidate": made_check,
            "is_none": True,
        })
    return {
        "row": row, "question": question(row), "says": says, "verdict": verdict, "settled": outcome.settled,
        "denied": denied, "is_recall": not row.source_shown, "is_mcq": is_mcq, "mcq_options": mcq_options,
        "is_wrong_opt": row.choice == WRONG_OPT, "picked_text": row.picked if row.choice == WRONG_OPT else "",
        "truth_says": outcome.says,
        "made": made_check, "bonus": round(scores.settled_bonus()),
        "counts": [(label, said.get(value, 0), value == row.choice) for value, label in Choice.choices[:3]], "readers": len(others),
        "species": species_link(row), "sent": row.flag == Flag.SENT, "held": row.flag == Flag.HELD,
        "can_flag": row.source_shown and has_fact and row.paid and row.flag != Flag.SENT,
        "reasons": KnowledgeVote.Reason.choices,
        "reason": KnowledgeVote.Reason.NOT_IN_SOURCE if denied else "", "needs": f"{share:.0%}",
    }


def _line(row):
    """One answer in "Your reading"."""
    judged = row.choice in JUDGED
    moved = judged and row.points_first is not None and round(row.points_first) != round(row.points)
    if not judged:
        state = ""
    elif not row.source_shown:
        state = "recall"
    else:
        state = "check" if row.proof is not None else "settled" if row.settled else "open"
    if _is_mcq(row) and row.choice == WRONG_OPT and row.picked:
        said_text = f"Picked {row.picked}"
    elif _is_mcq(row) and row.choice == YES and row.picked:
        said_text = f"Picked {row.picked}"
    elif _is_mcq(row) and row.choice == ABSENT:
        said_text = "None of these are in the source"
    else:
        said_text = dict(Choice.choices).get(row.choice, row.choice)
    return {"name": row.shown.get("name", ""), "says": statement(row), "said": said_text,
            "judged": judged, "state": state, "right": row.right, "paid": row.paid, "held": row.flag == Flag.HELD, "points": row.points,
            "first": row.points_first if moved else None, "why": dict(FactGameAnswer.Why.choices).get(row.why, "") if moved else ""}


def accuracy_by_kind(player, since=None):
    """G4: reading check accuracy and recall accuracy broken down by kind of fact (hosts, places, fungi, organisms, size)."""
    qs = FactGameAnswer.objects.filter(player=player, choice__in=JUDGED)
    if since is not None:
        qs = qs.filter(answered_at__gte=since)
    rows = {
        r["section"]: r
        for r in qs.values("section").annotate(
            sources=Count("id", filter=Q(source_shown=True)),
            reading_n=Count("id", filter=Q(source_shown=True, proof__isnull=False)),
            reading_ok=Count("id", filter=Q(source_shown=True, proof=True)),
            recall_n=Count("id", filter=Q(source_shown=False, right__isnull=False)),
            recall_ok=Count("id", filter=Q(source_shown=False, right=True)),
        )
    }
    out = []
    for key, label in FOCUS:
        r = rows.get(key) or {}
        rn, ro = r.get("reading_n", 0), r.get("reading_ok", 0)
        mn, mo = r.get("recall_n", 0), r.get("recall_ok", 0)
        out.append({
            "section": key,
            "label": label,
            "sources_checked": r.get("sources", 0),
            "reading_ok": ro,
            "reading_n": rn,
            "reading_accuracy": ro / rn if rn else None,
            "recall_ok": mo,
            "recall_n": mn,
            "recall_accuracy": mo / mn if mn else None,
        })
    return out


def flags_that_led_to_update(player_ids=None, since=None):
    """{player_id: count} of flagged facts (flag=SENT) whose fact later received a live editor update."""
    qs = FactGameAnswer.objects.filter(flag=Flag.SENT, source_shown=True, answered_at__isnull=False).exclude(fact_id="")
    if player_ids is not None:
        qs = qs.filter(player_id__in=list(player_ids))
    if since is not None:
        qs = qs.filter(answered_at__gte=since)
    flagged = list(qs.values_list("player_id", "fact_id", "answered_at"))
    if not flagged:
        return {}
    fact_ids = {fid for _, fid, _ in flagged}
    latest_edit = {}
    for fid, decided_at, created_at in (
        KnowledgeEdit.objects.filter(fact_id__in=fact_ids, status__in=LIVE)
        .values_list("fact_id", "decided_at", "created_at")
    ):
        when = decided_at or created_at
        if when is not None and (fid not in latest_edit or when > latest_edit[fid]):
            latest_edit[fid] = when
    counts = Counter()
    seen = set()
    for pid, fid, answered_at in flagged:
        when = latest_edit.get(fid)
        if when is not None and answered_at is not None and when > answered_at and (pid, fid) not in seen:
            seen.add((pid, fid))
            counts[pid] += 1
    return dict(counts)


def literature_experts(player):
    """Groups where this player holds the Literature expert mark (from PlayerFactSkill, never PlayerSkill)."""
    return list(
        PlayerFactSkill.objects.filter(player=player, proven=True)
        .order_by("rank", "branch")
        .values("rank", "branch", "checked", "proven_at")
    )


def complete_experts(player):
    """
    G6: beetle groups (subfamily, tribe, or genus) where this player holds all three marks:
    Naming expert (PlayerSkill.proven), Distinction expert (game_trust.distinction_experts),
    and Literature expert (PlayerFactSkill.proven).
    """
    from . import game_trust

    branch_to_child = {"subfamily": "tribe", "tribe": "genus", "genus": "species"}
    naming = {
        (s.rank, s.branch.lower())
        for s in PlayerSkill.objects.filter(player=player, proven=True)
    }
    distinction = {(rank, branch.lower()) for rank, branch in game_trust.distinction_experts(player)}
    lit = list(PlayerFactSkill.objects.filter(player=player, proven=True).order_by("rank", "branch"))
    out = []
    for skill in lit:
        child_rank = branch_to_child.get(skill.rank)
        key = (child_rank, skill.branch.lower())
        if child_rank and key in naming and key in distinction:
            out.append({"rank": skill.rank, "branch": skill.branch})
    return out


def reading_summary(player, since=None):
    """Compact Fact Check summary for the report, game home, and profile (G3, G4, G6)."""
    reader = FactGameReader.objects.filter(pk=player.pk).first() or FactGameReader(player=player)
    qs = FactGameAnswer.objects.filter(player=player, choice__in=JUDGED)
    if since is not None:
        qs = qs.filter(answered_at__gte=since)
    agg = qs.aggregate(
        sources=Count("id", filter=Q(source_shown=True)),
        checks=Count("id", filter=Q(source_shown=True, proof__isnull=False)),
        checks_right=Count("id", filter=Q(source_shown=True, proof=True)),
        recall=Count("id", filter=Q(source_shown=False, right__isnull=False)),
        recall_right=Count("id", filter=Q(source_shown=False, right=True)),
        pts=Sum("points"),
    )
    checks, checks_right = agg["checks"] or 0, agg["checks_right"] or 0
    recall, recall_right = agg["recall"] or 0, agg["recall_right"] or 0
    return {
        "sources_checked": agg["sources"] or 0,
        "checks": checks,
        "checks_right": checks_right,
        "check_accuracy": checks_right / checks if checks else None,
        "recall": recall,
        "recall_right": recall_right,
        "recall_accuracy": recall_right / recall if recall else None,
        "points": round(agg["pts"] or 0.0),
        "proven": bool(reader.proven),
        "flags_updated": flags_that_led_to_update([player.pk], since=since).get(player.pk, 0),
        "by_kind": accuracy_by_kind(player, since=since),
        "lit_experts": literature_experts(player),
        "complete_experts": complete_experts(player),
    }


def reading(player, last=10):
    """A player's totals, how their latest checks went, recall stats, unlocks, and their last answers."""
    reader = FactGameReader.objects.filter(pk=player.pk).first() or FactGameReader(player=player)
    answered = FactGameAnswer.objects.filter(player=player).exclude(choice="")
    least, _ = scores.trust()
    recent = scores.latest_checks(player)
    _, share, grace = scores.guard()
    recall_qs = answered.filter(source_shown=False, right__isnull=False)
    recall_total = recall_qs.count()
    recall_right = recall_qs.filter(right=True).count()
    return {
        "reader": reader, "answers": answered.count(), "least": least, "recent": len(recent),
        "recent_right": sum(recent), "reliable": rules.reliable(recent, grace, share), "needs": f"{share:.0%}",
        "recall_total": recall_total, "recall_right": recall_right,
        "by_kind": accuracy_by_kind(player),
        "lit_experts": literature_experts(player),
        "last": [_line(row) for row in answered.order_by("-answered_at", "-pk")[:last]],
    }
