"""
Check the Source: the questions (docs/fact_game.md).

A player gets one fact with one of its sources, three names and "the source does not say any of these", and says what
the source states. A real question shows the name we have beside two that no source gives for that taxon. A decoy shows
three such names, so its right answer is "does not say". The two look the same until they are answered.

Only what the pages show is asked, about species of the groups that are open for votes (knowledge_people.opened), with
sources a person can open and read. Every question handed out is a FactGameAnswer row with exactly what was shown.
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
from django.utils.html import format_html

from . import fact_game_rules as rules
from . import fact_game_scores as scores
from . import knowledge_people
from .fact_game_models import FactGameAnswer, FactGameReader
from .knowledge_edits import put_on
from .knowledge_load import RANKS
from .knowledge_models import KnowledgeEvidence, KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from .knowledge_people import Refused
from .models import Taxon

JUDGED = rules.JUDGED
Choice = FactGameAnswer.Choice
# What a player can choose to read about, in the order of the pages
FOCUS = [(section, dict(KnowledgeFact.Section.choices)[section]) for section in ("hosts", "places", "fungi", "organisms", "size")]
DECOY_NEW, DECOY_KNOWN = 0.30, 0.15   # the share of decoys for a new reader, and from NEW_READER judged answers on
NEW_READER = 10
INDEX_SECONDS = 600   # how long the list of open species with facts is kept
TRIES = 6             # taxa looked at for one question before giving up
LOOK_AT = 12          # facts of one taxon whose sources are looked up, a few at a time
AT_A_TIME = 4
CITED = 1500          # facts of one source looked at: a large work backs thousands
NEARBY = 400          # names read from one source, or from other species, to find wrong names among
SISTERS = 80          # species of the same genus looked at
ANYWHERE = 30         # other open species looked at when those do not give enough
POOL = 200            # the latest open answers of other readers that a question can be taken from
LONGEST = 3600        # seconds; nobody reads a source longer in one go

# By predicate: the kind of fact, and the question after "According to this source, "
ASKS = {
    "has_host": ("Host plant", "which is a host plant of {name}?"),
    "recorded_on_plant": ("Plant it was recorded on", "on which plant was {name} recorded?"),
    "has_fungal_associate": ("Fungus", "which fungus is associated with {name}?"),
    "has_natural_enemy": ("Natural enemy", "which is a natural enemy of {name}?"),
    "has_associated_organism": ("Associated organism", "which organism is associated with {name}?"),
    "occurs_in": ("Distribution", "where does {name} occur?"),
    "has_measurement": ("Size", "what is the {aspect} of {name}{sex}?"),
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
                    .values_list("pk", "question", "fact_id", "source_id", "section", "choice", "decoy", "sure"))
        self.pending = [(pk, section) for pk, _, _, _, section, choice, _, _ in rows if not choice]
        self.questions = {row[1] for row in rows}
        self.facts = {row[2] for row in rows if row[2]}                           # never the same fact twice
        self.closed = {row[3] for row in rows if row[5] == Choice.NO_ACCESS}     # sources they could not open
        self.judged = sum(1 for row in rows if row[5] in JUDGED)
        real = [row for row in rows if not row[6]]
        self.real, self.sure = len(real), sum(1 for row in real if row[7])


# --- one taxon's facts -----------------------------------------------------------------------------------------------------

def _base(fact, evidence=None):
    """How sure the release and the editors are of a fact, before anybody read the source."""
    if fact.by_people or fact.corrected_at or (evidence is not None and evidence.edit_id):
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
    """One species: the facts that can be asked about it, and every name that must never stand beside them as a wrong
    one. That is any name a fact of this species ever had: in the release or corrected by an editor, shown or removed,
    with any relation ("not a host" too)."""

    def __init__(self, subject):
        self.subject = subject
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

    def askable(self, section, asked, sure=False, fact_id=""):
        """The facts of one section this player can be asked, those that most need a reader first."""
        found = [fact for fact in self.facts
                 if fact.section == section and fact.predicate in rules.PREDICATES and fact.pk not in asked.facts
                 and rules.grain(section, fact.label, fact.target, fact.aspect) and (not fact_id or fact.pk == fact_id)
                 and (not sure or _base(fact) >= rules.SURE)]
        random.shuffle(found)
        if not sure:
            found.sort(key=lambda fact: _base(fact) >= rules.SURE and fact.works > 1)
        return found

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


# --- wrong names -----------------------------------------------------------------------------------------------------------

def _near(section, grain, like, label, group, region):
    """A wrong name that is harder to rule out without reading: a state of the same country, a country of the same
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
    that many good ones, and then the fact is not asked.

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


# --- handing out a question ------------------------------------------------------------------------------------------------

def _key(*parts):
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()


def _make(player, asked, index, subject, section, *, decoy=False, sure=False, fact_id="", source_id=""):
    """A question about this species' facts of one section, saved; None when there is none to ask. ``sure``: only a
    fact we are sure of; ``fact_id`` and ``source_id``: that fact with that source."""
    page = _Taxon(subject)
    facts = page.askable(section, asked, sure, fact_id)[:LOOK_AT]
    if not facts or not page.name:
        return None
    for fact, evidence in page.with_sources(facts, asked.closed, source_id):
        names = _wrong_names(page, fact, evidence.source_id, 3 if decoy else 2, index)
        if names is None:
            continue
        ours = _option(section, rules.grain(section, fact.label, fact.target, fact.aspect), fact.label, fact.target, fact.group)
        options = names if decoy else [*names, ours]
        random.shuffle(options)
        if decoy:   # a real source of this species' facts, and names it does not give for it
            key = _key("decoy", subject, section, evidence.source_id, *sorted(option["label"] for option in options))
        else:
            key = _key(fact.pk, evidence.source_id)
        if key in asked.questions:
            continue
        source, size = evidence.source, section == "size"
        row = FactGameAnswer(
            player=player, question=key, fact_id="" if decoy else fact.pk, subject=subject, section=section, predicate=fact.predicate,
            source_id=evidence.source_id, decoy=decoy, sure=decoy or _base(fact, evidence) >= rules.SURE,
            shown={"name": page.name, "options": options, "ours": "" if decoy else fact.label, "citation": source.citation or source.doi or source.pk,
                   "where": evidence.where, "link": _link(evidence), "kind": source.kind,
                   "aspect": fact.aspect if size else "", "sex": fact.sex if size else ""})
        try:
            with transaction.atomic():
                row.save()
        except IntegrityError:   # handed out a moment ago, in another tab
            row = FactGameAnswer.objects.filter(player=player, question=key, choice="").first()
        return row
    return None


def _from_pool(player, asked, index, focus):
    """A question another reader answered and that is not settled yet: with more readers it can settle."""
    latest = (FactGameAnswer.objects.filter(decoy=False, choice__in=JUDGED, settled="").exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    waiting = [(fact_id, source_id, subject, section) for fact_id, source_id, subject, section in dict.fromkeys(latest)
               if fact_id not in asked.facts and source_id not in asked.closed and (not focus or section == focus)
               and index.has(subject, section)]
    random.shuffle(waiting)
    for fact_id, source_id, subject, section in waiting[:2]:
        if row := _make(player, asked, index, subject, section, fact_id=fact_id, source_id=source_id):
            return row
    return None


def next_question(player, focus=""):
    """
    The question this player answers next: the one they were handed and have not answered, else a new one. None when
    there is nothing to ask.

    A new one is a decoy now and then (more often for a new reader). A new reader gets a fact we are sure of at least
    every third time. Otherwise it is what most needs a reader: a question another reader answered that is not settled,
    then facts we are less sure of or that only one work states.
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
    new = asked.judged < NEW_READER
    decoy = random.random() < (DECOY_NEW if new else DECOY_KNOWN)
    sure = not decoy and new and asked.sure * 3 < asked.real + 1
    if not decoy and not sure:
        if row := _from_pool(player, asked, index, focus):
            return row
    for decoy, sure in dict.fromkeys(((decoy, sure), (False, False))):
        for _ in range(TRIES):
            where = index.somewhere(focus)
            if where is None:
                return None
            if row := _make(player, asked, index, *where, decoy=decoy, sure=sure):
                return row
    return None


# --- answering -------------------------------------------------------------------------------------------------------------

def _read(row, pick):
    """(choice, the name picked) from what the page sent: the place of a name among those shown, or a word."""
    if pick in (Choice.ABSENT, Choice.SKIP, Choice.NO_ACCESS):
        return pick, ""
    options = row.shown.get("options", ())
    if not str(pick).isdigit() or int(pick) >= len(options):
        raise Refused("Please pick one of the answers.")
    label = options[int(pick)]["label"]
    return (Choice.SAME if label == row.shown.get("ours") else Choice.OTHER), label


def answer(player, row_id, pick, seconds=None):
    """
    Save what a player answered to a question they were handed, judge it, and judge the other answers to that question
    again. Returns (the row, whether this was the answer): answering a second time changes nothing, the first stands.
    """
    question = FactGameAnswer.objects.filter(pk=row_id, player=player).values_list("question", flat=True).first()
    if question is None:
        raise Gone()
    with transaction.atomic():
        # Every answer to the question, always in the same order: two players who answer it at once wait for each other
        rows = list(FactGameAnswer.objects.select_for_update().filter(question=question).order_by("pk"))
        row = next((one for one in rows if one.pk == row_id and one.player_id == player.pk), None)
        if row is None:
            raise Gone()
        if row.choice:
            return row, False
        row.choice, row.picked = _read(row, pick)
        row.answered_at = timezone.now()
        if str(seconds).isdigit():
            row.seconds = min(int(seconds), LONGEST)
        row.save(update_fields=["choice", "picked", "answered_at", "seconds"])
        proved = scores.count_again(scores.score(rows, others=rows) | {player.pk}) if row.choice in JUDGED else ()
    scores.follow(proved)
    return row, True


def flag(player, row_id, reason, text=""):
    """Question the fact of an answered question on its page ("Question this"), with why. Never before answering, which
    would tell a real question from a decoy, and not on a decoy: there is no fact."""
    row = FactGameAnswer.objects.filter(pk=row_id, player=player).first()
    if row is None or row.choice not in JUDGED:
        raise Refused("Please answer the question first.")
    fact = KnowledgeFact.objects.filter(pk=row.fact_id).first() if row.fact_id and not row.decoy else None
    if fact is None:
        raise Refused("There is no fact to flag here.")
    fact = put_on([fact], keep_removed=True, fact=fact.pk)[0]
    knowledge_people.vote(fact, player, "question", reason, text)
    scores.rescore(questions=[row.question])   # the vote moves how sure we are, for the other readers
    return row


# --- what the pages of the game show ---------------------------------------------------------------------------------------

def question(row):
    """What a player sees of a question. Nothing in it says which name we have, or whether it is a decoy."""
    kind, ask = ASKS[row.predicate]
    shown = row.shown
    sex = f" ({shown['sex']})" if shown.get("sex") else ""
    return {"id": row.pk, "kind": kind, "citation": shown["citation"], "where": shown["where"], "link": shown["link"],
            "ask": format_html("According to this source, " + ask, name=format_html("<i>{}</i>", shown["name"]),
                               aspect=shown.get("aspect", ""), sex=sex),
            "options": [{"text": option["text"], "italic": row.section not in ("places", "size")} for option in shown["options"]]}


def species_link(row):
    """The species page, at the section the question was about."""
    return reverse("species_page", args=[row.subject.partition(":")[2]]) + f"#kg-{row.section}"


def look(row):
    """What the result card says about an answered question, as the pages are now."""
    pages = scores.Pages([row])
    pages.load_votes([row])
    have = pages.stated(row)
    mine = [scores.option_keys(row.section, option) for option in row.shown["options"]]
    others = list(FactGameAnswer.objects.filter(question=row.question, choice__in=JUDGED).exclude(player=row.player_id)
                  .only("player", "section", "choice", "picked", "shown"))
    chose = Counter(scores.as_shown(mine, scores.pick_keys(other)) for other in others)
    readers = len(others)
    proven = set(FactGameReader.objects.filter(proven=True, player__in={other.player_id for other in others}).values_list("player_id", flat=True))
    nothing = rules.judge(Choice.ABSENT, "", *pages.case(row, others, proven)).right   # "does not say" is right now
    italic = row.section not in ("places", "size")
    options = [{"text": option["text"], "italic": italic, "n": chose.pop(keys[0], 0), "have": option in have,
                "mine": row.choice != Choice.ABSENT and option["label"] == row.picked} for option, keys in zip(row.shown["options"], mine)]
    absent = chose.pop("", 0)
    fact = pages.by_id.get(row.fact_id) if not row.decoy else None
    return {
        "row": row, "question": question(row), "have": [option["text"] for option in have], "italic": italic, "options": options,
        "nothing": nothing, "against": nothing and bool(have),   # readers settled it against what we have
        "absent": {"n": absent, "mine": row.choice == Choice.ABSENT, "have": not have}, "elsewhere": sum(chose.values()), "readers": readers,
        "species": species_link(row), "sure": row.confidence is not None and row.confidence >= rules.SURE,
        "can_flag": fact is not None, "flagged": fact is not None and KnowledgeVote.objects.filter(fact=fact.pk, user=row.player_id, agrees=False).exists(),
        "reasons": KnowledgeVote.Reason.choices,
        "reason": KnowledgeVote.Reason.NOT_IN_SOURCE if row.choice == Choice.ABSENT else "",
    }


def _line(row):
    """One answer in "Your reading"."""
    said = {Choice.ABSENT: "Does not say any of them", Choice.SKIP: "Skipped", Choice.NO_ACCESS: "Could not open the source"}.get(row.choice)
    named = said is None
    if named:
        said = next((option["text"] for option in row.shown.get("options", ()) if option["label"] == row.picked), row.picked)
    moved = row.points_first is not None and round(row.points_first) != round(row.points)
    return {"name": row.shown.get("name", ""), "kind": ASKS[row.predicate][0], "said": said, "italic": named and row.section not in ("places", "size"),
            "judged": row.choice in JUDGED, "right": row.right, "settled": bool(row.settled), "points": row.points,
            "first": row.points_first if moved else None, "why": dict(FactGameAnswer.Why.choices).get(row.why, "") if moved else ""}


def reading(player, last=10):
    """A player's totals and their last answers."""
    reader = FactGameReader.objects.filter(pk=player.pk).first() or FactGameReader(player=player)
    answered = FactGameAnswer.objects.filter(player=player).exclude(choice="")
    least, _ = scores.trust()
    return {"reader": reader, "answers": answered.count(), "least": least,
            "last": [_line(row) for row in answered.order_by("-answered_at", "-pk")[:last]]}
