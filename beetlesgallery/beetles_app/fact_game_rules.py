"""
The rules of Fact Check (docs/fact_game.md): what an answer means, and what it pays.

No database here. fact_game_scores.py reads the pages as they are now and hands these functions what they need, so an
answer can be judged again, the same way, whenever a fact is updated.

A reader gets one statement about a species with one source and says: yes, the source says this; no, it says something
else; or it does not mention this. Reading pays for the work, a flat amount, whatever the answer. It costs points only
on a check answered wrong, and only where we are certain: a statement we made up on purpose and that was confirmed, or
a settled fact that was denied. When a statement is settled later, by an editor or by enough proven readers, those who
answered that way get a bonus; nobody loses anything then.

One rule gives the first points and every later ones: judge() looks at how the statement stands now.
"""
import re
from collections import namedtuple

from . import game_agreement
from .knowledge_glance import split_name

# Which facts are asked: those that plainly say something is so. Not the "not ..." ones, comparisons, interceptions or
# pest lists, and never morphology or DNA
PREDICATES = ("has_host", "recorded_on_plant", "has_fungal_associate", "has_natural_enemy", "has_associated_organism",
              "occurs_in", "has_measurement")
SECTIONS = ("hosts", "places", "fungi", "organisms", "size")
READABLE = ("paper", "abstract", "website")   # the kinds of source a person can open and read

YES, NO, ABSENT, WRONG_OPT = "yes", "no", "absent", "wrong_opt"
JUDGED = (YES, NO, ABSENT, WRONG_OPT)   # answers that say something about the source; skip and no_access never count
# What a statement was when it was handed out. REAL: a fact of ours that is not settled. The others are checks.
# MADE: made up on purpose, no source gives it for that species. SETTLED: a fact that an editor or enough proven
# readers settled. SURE: a fact the release is sure of, used while there is no settled one to show; the release can be
# wrong, so denying it costs nothing
REAL, MADE, SETTLED, SURE = "real", "made", "settled", "sure"
# How sure we are before anybody read the source: the release's level of the fact; "disputed" when sources differ or
# records say otherwise; "not there" that a source does not say a statement we made up; "dropped" that it does not say
# one we did have, until a release left the fact out (nobody decided that)
CONFIDENCE = {"high": 0.8, "medium": 0.6, "low": 0.4, "doubted": 0.25, "disputed": 0.25, "not there": 0.9, "dropped": 0.5}
SURE_FROM = 0.8          # from here the release is sure enough of a fact for it to be a check
RELEASE_COUNTS_AS = 2    # answers
VOTE = 0.5               # an Agree or Question this on the fact's page, beside a reader's answer
SETTLE_READERS, SETTLE_SHARE = 3, 0.8
RECALL_DELAY_DAYS = 3
EDITOR, READERS = "editor", "readers"   # who settled a statement
DROPPED = "dropped"
CERTAIN, FAIRLY = "certain", "fairly"   # a check that costs points when it is missed, and one that does not

# The statement, when the pages now list it for the taxon with this source. ``base``: release_confidence of its fact;
# ``editor``: an editor's accepted update made the fact what it is, or gave it this source; ``agree`` and ``question``:
# other people's votes on the fact's page
Stated = namedtuple("Stated", "base editor agree question", defaults=(False, 0, 0))
# How an answer stands.
#   says        whether the source says the statement, as far as we know
#   confidence  how sure we are of that, 0 to 1
#   settled     who settled it: EDITOR, READERS, or "" while it is open
#   check       whether the statement stands as a check now: CERTAIN, FAIRLY or ""
#   right       whether the answer agrees with the check, or with how the statement was settled; None while it is open
#   proof       for a check, right or wrong by the release and the editors alone (never by other readers): what a
#               reader's check rate and a proven reader are made of. None for anything else
Outcome = namedtuple("Outcome", "says confidence settled check right proof")


def release_confidence(level, disputed=False, against=0):
    if disputed or against:
        return CONFIDENCE["disputed"]
    return CONFIDENCE.get(level, CONFIDENCE["low"])


def moved(base, agree, against):
    """A running average in which what we had counts as two answers."""
    return (RELEASE_COUNTS_AS * base + agree) / (RELEASE_COUNTS_AS + agree + against)


def settled_by(same, total, distinct=None):
    """Enough distinct proven readers answered, and nearly all of their weighted answers agree."""
    count = total if distinct is None else distinct
    return count >= SETTLE_READERS and total > 0 and same + 1e-9 >= SETTLE_SHARE * total


def not_there(gone=""):
    """How sure the release and the editors alone are that the source does not say a statement the pages do not list."""
    return 1.0 if gone == EDITOR else CONFIDENCE[DROPPED if gone == DROPPED else "not there"]


def firm(stated):
    """Whether the release and the editors alone are sure that the source says it."""
    return stated is not None and (stated.editor or stated.base >= SURE_FROM)


def judge(choice, kind, stated, readers=(), gone=""):
    """
    How an answer stands now.

    ``choice``    YES, NO, ABSENT or WRONG_OPT; anything else is not judged
    ``kind``      what the statement was when it was handed out: REAL, MADE, SETTLED or SURE
    ``stated``    a Stated when the pages now list the statement for the taxon with this source, else None
    ``readers``   what each other proven reader answered to the same statement: True for yes, False for no or absent
    ``gone``      why it is not stated, when it was a fact of ours: EDITOR, an editor removed it or corrected it to
                  something else; DROPPED, it is no longer on the pages and no editor decided so. "" for a made-up one

    An editor's decision always wins over readers. Readers can settle a fact of ours either way, and that a statement
    we do not have is not in the source; they cannot settle that it is, there is no fact to settle.
    """
    yes = 0.0
    total = 0.0
    distinct = 0
    for one in readers:
        if isinstance(one, tuple):
            agrees, weight = one
        else:
            agrees, weight = one, 1.0
        distinct += 1
        total += weight
        if agrees:
            yes += weight
    no = total - yes
    if stated is not None:
        if stated.editor:
            says, confidence, settled = True, 1.0, EDITOR
        elif settled_by(yes, total, distinct):
            says, confidence, settled = True, 1.0, READERS
        elif settled_by(no, total, distinct):
            says, confidence, settled = False, 1.0, READERS   # against what we have
        else:
            says, confidence, settled = True, moved(stated.base, yes + VOTE * stated.agree, no + VOTE * stated.question), ""
    elif gone == EDITOR:
        says, confidence, settled = False, 1.0, EDITOR
    elif settled_by(no, total, distinct):
        says, confidence, settled = False, 1.0, READERS
    else:   # every reader who found it speaks against "not there"
        says, confidence, settled = False, moved(not_there(gone), no, yes), ""

    # Whether it still stands as the check it was handed out as. A check that no longer holds (the made-up statement
    # became a fact, the settled fact was removed or is open again) is judged like any other statement: no cost
    check = ""
    if kind == MADE:
        check = CERTAIN if stated is None else ""
    elif kind in (SETTLED, SURE) and says:
        if settled and kind == SETTLED:
            check = CERTAIN
        elif settled or firm(stated):
            check = FAIRLY
    if choice not in JUDGED:
        return Outcome(says, confidence, settled, check, None, None)
    made_picked_stated = kind == MADE and choice == WRONG_OPT and stated is not None
    agrees = (says if made_picked_stated else False) if choice == WRONG_OPT else (choice == YES) == says
    proof = None
    if kind == MADE and stated is None:
        proof = choice not in (YES, WRONG_OPT)
    elif kind in (SETTLED, SURE) and firm(stated):
        proof = choice == YES
    if made_picked_stated:
        right = agrees if settled else None
    elif choice == WRONG_OPT:
        right = False
    else:
        right = agrees if check or settled else None
    return Outcome(says, confidence, settled, check, right, proof)


def peer_agreement_weights(choice, readers):
    """
    Compute weighted ``(agree, disagree)`` for ``choice`` (YES, NO, ABSENT) against an iterable of
    peer reader stances (each ``agrees_bool`` or ``(agrees_bool, weight)``).
    """
    if choice not in (YES, NO, ABSENT):
        return 0.0, 0.0
    want_yes = choice == YES
    agree = 0.0
    disagree = 0.0
    for one in readers or ():
        if isinstance(one, tuple):
            agrees_flag, weight = one
        else:
            agrees_flag, weight = one, 1.0
        w = max(0.0, float(weight or 0.0))
        if w <= 1e-12:
            continue
        if bool(agrees_flag) == want_yes:
            agree += w
        else:
            disagree += w
    return agree, disagree


def points(choice, outcome, paid, work, bonus, wrong_cost, *, peer_agreement=None, agreement_cap=game_agreement.DEFAULT_AGREEMENT_CAP):
    """
    What an answer is worth now.

    ``paid``         whether the reader's checks were good enough when they answered (reliable)
    ``work``         the flat points for reading a source and answering
    ``bonus``        what is added when the statement was settled the way the reader answered
    ``wrong_cost``   what a wrong claim costs for each point it earns when right (capped at 1.0x work so a missed
                     certain check stays firmly negative-EV against random guessing without wiping out hours of reading)
    ``peer_agreement`` optional ``(agree_w, disagree_w)`` from other proven readers on an open unsettled statement;
                     credits up to ``agreement_cap * bonus`` progressively before full settlement (never negative).

    A check answered right earns the work points; missed, it costs where we are certain and earns nothing where we are
    only fairly sure. Picking a distractor on an unsettled statement (WRONG_OPT) earns nothing and costs nothing,
    except when a MADE decoy pick is later confirmed in the pages (earning work + bonus when settled).
    Anything else earns the work points whatever the answer, plus progressive agreement credit from proven readers
    while open and the full bonus once settled that way. An answer given while the reader's checks were bad earns
    nothing, but a missed check still costs.
    """
    if choice not in JUDGED:
        return 0.0
    if outcome.check and not outcome.right:
        return -round(min(wrong_cost, 1.0) * work, 2) if outcome.check == CERTAIN else 0.0
    if choice == WRONG_OPT and outcome.right is False:
        return 0.0
    if not paid:
        return 0.0
    if outcome.settled and outcome.right and not outcome.check:
        return round(work + bonus, 2)
    if not outcome.settled and not outcome.check and choice in (YES, NO, ABSENT) and peer_agreement is not None:
        agree_w, disagree_w = peer_agreement
        early = game_agreement.agreement_credit(bonus, agree_w, disagree_w, cap=agreement_cap)
        return round(work + early, 2)
    return round(work, 2)


def judge_recall(choice, kind, stated, readers=(), gone=""):
    """
    Judge a memory recall answer (round >= 2, source_shown=False).
    Uses the same truth determination as judge(), never sets proof (so check-rate / proven-reader status
    stays strictly on reading checks with the source), and scores yes/no against what holds.
    """
    base = judge(YES if choice == YES else NO if choice == NO else "", kind, stated, readers, gone)
    if choice not in (YES, NO):
        return Outcome(base.says, base.confidence, base.settled, "", None, None)
    return Outcome(base.says, base.confidence, base.settled, "recall", (choice == YES) == base.says, None)


def recall_points(choice, outcome, recall_worth, wrong_cost=0.0, paid=True):
    """Points for a memory recall answer: +recall_worth when right and reliable (paid), 0 otherwise (costs nothing)."""
    if not paid or choice not in (YES, NO) or outcome.right is None:
        return 0.0
    return round(recall_worth, 2) if outcome.right else 0.0


def lit_expert(is_proven_reader, checked, judged, right, min_checked, min_judged, accuracy):
    """Whether a player earns the Literature expert mark in one beetle group."""
    return (
        bool(is_proven_reader)
        and checked >= min_checked
        and judged >= min_judged
        and right + 1e-9 >= accuracy * judged
    )


def why(cause, settled):
    """Why the points of an answer changed. ``cause`` when the caller knows (an update, a release); else from how it
    stands now."""
    if cause:
        return cause
    return {READERS: "readers", EDITOR: "updated"}.get(settled, "moved")


def reliable(recent, grace, share):
    """Whether a reader's answers earn points and their flags are sent just now. ``recent``: how their latest checks
    went, True for right. The first few checks are a grace period."""
    return len(recent) < grace or sum(1 for one in recent if one) + 1e-9 >= share * len(recent)


def proven(checks, right, least, accuracy):
    """A reader whose answers count toward settling a fact: enough checks, nearly all right."""
    return checks >= least and right + 1e-9 >= accuracy * checks


# --- names ---------------------------------------------------------------------------------------------------------------

# Families, orders and the like: too coarse to ask beside genera and species
HIGHER = ("aceae", "idae", "inae", "ales", "oidea", "mycetes", "mycota", "mycotina", "phyta", "opsida", "ptera", "formes",
          "bacteria", "ineae")
PARTICLES = {"van", "von", "der", "den", "des", "del", "della", "ter"}   # the start of an author, not of a species name
SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)(?:\s*[–-]\s*(\d+(?:\.\d+)?))?\s*mm\s*$")   # "2 mm", "2–2.5 mm"


def scientific(label):
    """"Picea abies (L.) H.Karst." -> "Picea abies"; "" when it is not the name of a genus or species."""
    words = split_name(label)[0].split()
    while len(words) > 1 and words[-1] in PARTICLES:
        words.pop()
    return "" if not words or words[0].lower().endswith(HIGHER) else " ".join(words)


def grain(section, label, target, aspect=""):
    """How fine a name is: a made-up statement has a name as fine as the fact it stands in for (a country, or a state;
    a species, or a genus; a size of the same thing). None for a name that is not asked: one the release could not
    match to a known plant, fungus or animal, a family, a size that is not a number."""
    if section == "places":
        kind = target.partition(":")[0]
        return kind if kind in ("country", "subdivision") else None
    if section == "size":
        return f"size:{aspect}" if aspect and SIZE.match(label) else None
    name = scientific(label) if target.startswith("gbif:") else ""
    return ("species" if " " in name else "genus") if name else None


def name_keys(section, label, target="", group=""):
    """What a name goes by. Two names with a key in common mean the same; a statement is known by the first key."""
    if section == "places":
        named = f"place:{label}, {group}".casefold()
        return (target, named) if target.startswith(("country:", "subdivision:")) else (named,)
    if section == "size":
        low, high = span(label)
        return ("mm:" + "".join(label.split()).casefold(),) if low is None else (f"mm:{low:g}–{high:g}",)
    name = " ".join((scientific(label) or label).split()).casefold()
    return (f"name:{name}", target) if target.startswith("gbif:") else (f"name:{name}",)


def span(label):
    """(smallest, largest) of a size, "2–2.5 mm" -> (2.0, 2.5); (None, None) when it is not a size."""
    found = SIZE.match(label)
    if not found:
        return None, None
    low = float(found.group(1))
    return low, float(found.group(2) or low)


def mm(label):
    """The middle of a size, "2–2.5 mm" -> 2.25; None when it is not a size."""
    low, high = span(label)
    return None if low is None else (low + high) / 2
