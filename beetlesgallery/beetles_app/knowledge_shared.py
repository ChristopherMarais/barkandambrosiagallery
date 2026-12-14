"""
What a fact about one taxon says about the taxa above and below it.

Up: a group (genus, tribe, subfamily) gets what all its species with records have in common, or most of them (MOST), when
at least ENOUGH species, and a tenth of the group (SOME), have records of that kind. Records are never complete, so the number of species is always said. It
is said as exactly as they agree: one plant, else its genus, else its family.
Down: on a character a species has no record of, it has what its genus shares. Checked against the species that do have
records, that is right about nine times in ten. What sources say about a genus as a whole is right less often, and what
they say about a subfamily less than half of the time, so neither is passed on as if it were about the species (the
release's view morphology_inherited does pass it on). Hosts, places, fungi and enemies differ too much between the species
of a genus: where a species has none, its page has a line about the genus.

None of this is a fact: it is not in KnowledgeFact, has no sources of its own and cannot be voted on. What goes up is
worked out when a release is loaded and again after an update, and kept in KnowledgeTaxon.glance["shared"]:
    {"hosts": {"of": 22, "all": [["family", "Pinaceae", 22]], "most": [["genus", "Pinus", 20]]}, "fungi", "enemies", "places": the same,
     "traits": [[character, sex, region, body part, "colour", "black", 13, 15], ...]}
What goes down is put together when a page is made (knowledge.inherited and knowledge.hints).
"""
from collections import Counter, defaultdict

from .knowledge_glance import split_name

ENOUGH = 3     # species with records, before anything is said about a group
SOME = 0.1     # and this part of its species: three say nothing about a subfamily of thousands
MOST = 0.8
TRAIT = "has_character_state"
KINDS = {"has_host": "hosts", "has_fungal_associate": "fungi", "has_natural_enemy": "enemies"}
COLUMNS = ("subject", "predicate", "target", "label", "group", "region", "aspect", "sex", "level")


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


def enough(group):
    """How many species of a group of this many must have records."""
    return max(ENOUGH, SOME * group)


def common(has, least=ENOUGH):
    """``has``: for each species with records, its steps. What all of them have and what most have, or None."""
    if len(has) < least:
        return None
    counts, wider = Counter(), defaultdict(set)
    for some in has:
        counts.update({one for chain in some for one in chain})
        for chain in some:
            for i, one in enumerate(chain):
                wider[one].update(chain[i + 1:])
    found = {one: n for one, n in counts.items() if n >= MOST * len(has)}
    # "Pinaceae" says nothing more where as many species are on Pinus
    known = {up for one, n in found.items() for up in wider[one] if found.get(up) == n}
    rows = sorted(([*one, n] for one, n in found.items() if one not in known), key=lambda r: (-r[2], r[0], r[1]))
    return {"of": len(has), "all": [r for r in rows if r[2] == len(has)], "most": [r for r in rows if r[2] < len(has)]}


class Shared:
    """Give it the facts of species (add), then ask what a group of them shares."""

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
        """``boxes``: {subject: glance} of the species in the group."""
        out = {}
        for kind in KINDS.values():
            out[kind] = common([self.partners[kind][s] for s in boxes if s in self.partners[kind]], enough(len(boxes)))
        out["places"] = common([places for places in map(place_steps, boxes.values()) if places], enough(len(boxes)))
        return {kind: found for kind, found in out.items() if found and (found["all"] or found["most"])}

    def traits(self, subjects):
        known, counts, least = Counter(), Counter(), enough(len(subjects))
        for subject in subjects:
            for character, states in self.states.get(subject, {}).items():
                known[character] += 1
                counts.update((character, state) for state in states)
        rows = [[target, sex, *self.characters[target], state, n, known[(target, sex)]] for ((target, sex), state), n in counts.items()
                if known[(target, sex)] >= least and n >= MOST * known[(target, sex)]]
        return sorted(rows, key=lambda r: (-r[6], r[0], r[1], r[5]))

    def group(self, boxes):
        out = self.lists(boxes)
        if traits := self.traits(boxes):
            out["traits"] = traits
        return out
