"""
Upward aggregation of species-level facts onto higher taxa.

Up: a higher taxon (genus, subtribe, tribe, subfamily) aggregates a species-level fact ONLY when 100% of ALL species in
that group share that exact fact (every species in the group has records of that kind and agrees on that host, fungus,
natural enemy, place, or character state). It is stated as specifically as they agree: one species, else its genus, else
its family; one country, else its continent.

Down: a species NEVER inherits facts, traits, or hints from its genus or any higher rank.

None of this is stored as a KnowledgeFact, so it cannot be voted on and is not in CSV exports. What goes up is computed
when a release is loaded and refreshed after an update, and kept in KnowledgeTaxon.glance["shared"]:
    {"hosts": {"of": 4, "all": [["family", "Pinaceae", 4]], "most": []}, "fungi", "enemies", "places": the same,
     "traits": [[character, sex, region, body part, "colour", "black", 4, 4], ...]}
The "most" list is always empty (kept for JSON schema compatibility with existing readers).
"""
from collections import Counter, defaultdict

from .knowledge_glance import split_name

TRAIT = "has_character_state"
KINDS = {"has_host": "hosts", "has_fungal_associate": "fungi", "has_natural_enemy": "enemies"}
COLUMNS = ("subject", "predicate", "target", "label", "group", "region", "aspect", "sex", "level")


def is_placeholder_name(name):
    """Placeholder rows like 'Ips sp. undetermined' mark specimens identified only to a higher rank, not real species."""
    return "undetermined" in (name or "").lower()


def steps(target, label, group, kind):
    """What a partner is, from exact to wide: (("species", "Pinus radiata"), ("genus", "Pinus"), ("family", "Pinaceae"))."""
    words = split_name(label)[0].split() if target.startswith(("gbif:", "people:")) else []
    out = [("species", " ".join(words[:2]))] if len(words) > 1 else []
    if words:
        out.append(("genus", words[0]))
    if group:
        out.append(("kind" if kind == "enemies" else "family", group))
    return tuple(out)


def place_steps(glance):
    """The same for the countries in a species' box. Those that hardly any work names are left out, as on the maps."""
    return {(("country", name), *([("continent", continent)] if continent else []))
            for _, name, status, continent in glance.get("countries", {}).values() if status != "few"}


def common(has, total=None):
    """``has``: for each species with records, its steps; ``total``: total species in the group (defaults to len(has)).
    Returns items shared by 100% of ALL species in the group, or None."""
    if total is None:
        total = len(has)
    if total <= 0 or len(has) != total:
        return None
    counts, wider = Counter(), defaultdict(set)
    for some in has:
        counts.update({one for chain in some for one in chain})
        for chain in some:
            for i, one in enumerate(chain):
                wider[one].update(chain[i + 1:])
    found = {one: n for one, n in counts.items() if n == total}
    if not found:
        return None
    # "Pinaceae" says nothing more where every species is already on Pinus
    known = {up for one, n in found.items() for up in wider[one] if found.get(up) == n}
    rows = sorted(([*one, n] for one, n in found.items() if one not in known), key=lambda r: (-r[2], r[0], r[1]))
    if not rows:
        return None
    return {"of": total, "all": rows, "most": []}


class Shared:
    """Give it the facts of species (add), then ask what a group of them unanimously shares."""

    def __init__(self):
        self.partners = defaultdict(lambda: defaultdict(set))   # kind -> subject -> {steps}
        self.states = defaultdict(lambda: defaultdict(set))     # subject -> (character, sex) -> {states}
        self.characters = {}                                    # character -> (region, body part, "colour")
        self._same = {}                                         # each chain of steps once, however many species have it

    def add(self, subject, predicate, target, label, group, region, aspect, sex, level):
        if level == "doubted" or not subject.startswith("species:"):
            return
        if predicate == TRAIT:
            self.states[subject][(target, sex)].add(label)
            self.characters.setdefault(target, (region, group, aspect))
        elif predicate in KINDS:
            chain = steps(target, label, group, KINDS[predicate])
            self.partners[KINDS[predicate]][subject].add(self._same.setdefault(chain, chain))

    def lists(self, boxes):
        """``boxes``: {subject: glance} of ALL species in the group."""
        total = len(boxes)
        if total == 0:
            return {}
        out = {}
        for kind in KINDS.values():
            out[kind] = common([self.partners[kind][s] for s in boxes if s in self.partners[kind]], total)
        out["places"] = common([places for places in map(place_steps, boxes.values()) if places], total)
        return {kind: found for kind, found in out.items() if found and found["all"]}

    def traits(self, subjects):
        """Character states shared by 100% of ALL species in ``subjects``."""
        total = len(subjects)
        if total == 0:
            return []
        known, counts = Counter(), Counter()
        for subject in subjects:
            for character, states in self.states.get(subject, {}).items():
                known[character] += 1
                counts.update((character, state) for state in states)
        rows = [[target, sex, *self.characters[target], state, n, total] for ((target, sex), state), n in counts.items()
                if known[(target, sex)] == total and n == total]
        return sorted(rows, key=lambda r: (-r[6], r[0], r[1], r[5]))

    def group(self, boxes):
        out = self.lists(boxes)
        if traits := self.traits(boxes):
            out["traits"] = traits
        return out
