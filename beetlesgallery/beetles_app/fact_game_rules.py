"""
The rules of Check the Source (docs/fact_game.md): which answer is right, how sure we are of it, and what it pays.

No database here. fact_game_scores.py reads the pages as they are now and hands these functions what they need, so an
answer can be judged again, the same way, whenever a fact is updated.

One rule gives the first score and every later one. Of the names a player was shown, those that the pages now list for
that taxon with that source are right; when there are none, "the source does not say any of these" is. How sure we are
of that (the confidence, 0 to 1) comes from the release, moved by what other proven readers answered and by the votes on
the fact's page. An editor's accepted update, or enough proven readers who agree, settles a question: confidence 1.
A right answer earns the full points times the confidence; a wrong one costs only where we are more sure than not.
"""
import re
from collections import namedtuple

from .knowledge_glance import split_name

# Which facts are asked: those that plainly say something is so. Not the "not ..." ones, comparisons, interceptions or
# pest lists, and never morphology or DNA
PREDICATES = ("has_host", "recorded_on_plant", "has_fungal_associate", "has_natural_enemy", "has_associated_organism",
              "occurs_in", "has_measurement")
SECTIONS = ("hosts", "places", "fungi", "organisms", "size")
READABLE = ("paper", "abstract", "website")   # the kinds of source a person can open and read

JUDGED = ("same", "other", "absent")   # skip and no_access are never judged
# How sure we are before anybody read the source: the release's level of the fact; "disputed" when sources differ or
# records say otherwise; "not there" that a source does not say a name we have no record of (a decoy); "dropped" that it
# does not say a name we did have, until a release left the fact out: nobody decided that, so nobody is charged for it
CONFIDENCE = {"high": 0.8, "medium": 0.6, "low": 0.4, "doubted": 0.25, "disputed": 0.25, "not there": 0.9, "dropped": 0.5}
SURE = 0.8               # from here a question helps to prove a reader
RELEASE_COUNTS_AS = 2    # answers
VOTE = 0.5               # an Agree or Question this on the fact's page, beside a reader's answer
SETTLE_READERS, SETTLE_SHARE = 3, 0.8
EDITOR, READERS = "editor", "readers"   # who settled a question
DROPPED = "dropped"

# A name among those shown that the pages now list for the taxon with this source. ``base``: release_confidence of its
# fact; ``editor``: an editor's accepted update made the fact what it is, or gave it this source; ``agree`` and
# ``question``: other people's votes on the fact's page
Stated = namedtuple("Stated", "base editor agree question", defaults=(False, 0, 0))
# How an answer stands. ``sure`` and ``proof`` leave other readers out: whether the release and the editors alone are
# sure of the right answer, and whether the answer is right by them (None when they are not sure, or it is not judged)
Outcome = namedtuple("Outcome", "right confidence settled sure proof")


def release_confidence(level, disputed=False, against=0):
    if disputed or against:
        return CONFIDENCE["disputed"]
    return CONFIDENCE.get(level, CONFIDENCE["low"])


def moved(base, agree, against):
    """A running average in which what we had counts as two answers."""
    return (RELEASE_COUNTS_AS * base + agree) / (RELEASE_COUNTS_AS + agree + against)


def settled_by(same, readers):
    """Enough proven readers answered, and nearly all of them the same."""
    return readers >= SETTLE_READERS and same + 1e-9 >= SETTLE_SHARE * readers


def not_there(gone=""):
    """How sure the release and the editors alone are that the source says none of the names, when the pages list none."""
    return 1.0 if gone == EDITOR else CONFIDENCE[DROPPED if gone == DROPPED else "not there"]


def sureness(stated, gone=""):
    """How sure the release and the editors alone are of the right answer."""
    if stated:
        return max(1.0 if name.editor else name.base for name in stated.values())
    return not_there(gone)


def judge(choice, picked, stated, readers=(), gone=""):
    """
    How an answer stands now.

    ``choice``    same, other or absent; anything else is not judged
    ``picked``    the key of the name picked, "" for "the source does not say any of these"
    ``stated``    {key: Stated}: the names shown that the pages now list for the taxon with this source
    ``readers``   what each other proven reader answered to the same question: the key picked, "" for "does not say"
    ``gone``      why nothing is stated, when the question was about a fact we had: EDITOR, an editor removed it or
                  corrected it to another name; DROPPED, it is no longer on the pages and no editor decided so
    """
    sure = sureness(stated, gone) >= SURE
    if choice not in JUDGED:
        return Outcome(None, None, "", sure, None)
    says_absent = choice == "absent"
    proof = (picked in stated if stated else says_absent) if sure else None
    absent = sum(1 for one in readers if not one)
    if not stated:
        if gone == EDITOR:
            confidence, how = 1.0, EDITOR
        elif settled_by(absent, len(readers)):
            confidence, how = 1.0, READERS
        else:   # every reader who found a name speaks against "not there"
            confidence, how = moved(not_there(gone), absent, len(readers) - absent), ""
        return Outcome(says_absent, confidence, how, sure, proof)
    if settled_by(absent, len(readers)) and not any(name.editor for name in stated.values()):
        return Outcome(says_absent, 1.0, READERS, sure, proof)   # readers settled it against what we have
    each = {key: _how_sure(key, name, readers, absent) for key, name in stated.items()}
    if picked in each:
        return Outcome(True, *each[picked], sure, proof)
    # wrong: as sure as we are of the surest name that is there
    return Outcome(False, *max(each.values(), key=lambda one: (one[0], one[1] == EDITOR)), sure, proof)


def _how_sure(key, name, readers, absent):
    """(confidence, how it was settled) of one name the source states."""
    if name.editor:
        return 1.0, EDITOR
    same = sum(1 for one in readers if one == key)
    if settled_by(same, len(readers)):
        return 1.0, READERS
    return moved(name.base, same + VOTE * name.agree, absent + VOTE * name.question), ""


def points(right, confidence, full, wrong_cost):
    """A right answer earns in proportion to how sure we are; a wrong one costs only where we are more sure than not."""
    if right is None:
        return 0.0
    if right:
        return round(full * confidence, 2)
    return -round(wrong_cost * full * max(0.0, 2 * confidence - 1), 2) or 0.0   # never -0.0


def why(cause, settled, flipped):
    """Why the points of an answer changed. ``cause`` when the caller knows (an update, a release); else from how it
    stands now, and whether right turned into wrong or back."""
    if cause:
        return cause
    if settled == READERS:
        return "readers"
    if settled == EDITOR:
        return "updated"
    return "release" if flipped else "moved"


def proven(sure, sure_right, least, accuracy):
    """A reader whose answers count for others: enough answers on questions we are sure of, nearly all right."""
    return sure >= least and sure_right + 1e-9 >= accuracy * sure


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
    """How fine a name is: one question only has names of the same grain (countries, or states; species, or genera;
    sizes of the same thing). None for a name that is not asked: one the release could not match to a known plant,
    fungus or animal, a family, a size that is not a number."""
    if section == "places":
        kind = target.partition(":")[0]
        return kind if kind in ("country", "subdivision") else None
    if section == "size":
        return f"size:{aspect}" if aspect and SIZE.match(label) else None
    name = scientific(label) if target.startswith("gbif:") else ""
    return ("species" if " " in name else "genus") if name else None


def name_keys(section, label, target="", group=""):
    """What a name goes by. Two names with a key in common mean the same; answers are counted by the first key."""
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
