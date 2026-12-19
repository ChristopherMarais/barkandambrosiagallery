"""
Upward aggregation of species-level facts onto higher taxa.

Up: a higher taxon (genus, subtribe, tribe, subfamily) aggregates a species-level fact ONLY when 100% of ALL real
daughter species in that group share that exact fact, EVERY daughter species' supporting fact has a source, AND the
fact is NOT contested or conflicted in ANY daughter taxon or species. It is stated as specifically as they agree:
one species, else its genus, else its family; one country, else its continent.

Down: a species NEVER inherits facts, traits, or hints from its genus or any higher rank.

None of this is stored as a KnowledgeFact, so it cannot be voted on and is not in CSV exports. What goes up is computed
when a release is loaded and refreshed after an update, and kept in KnowledgeTaxon.glance["shared"]:
    {"hosts": {"of": 4, "all": [["family", "Pinaceae", 4]], "most": []}, "fungi", "enemies", "places": the same,
     "traits": [[character, sex, region, body part, "colour", "black", 4, 4], ...]}
The "most" list is always empty (kept for JSON schema compatibility with existing readers).
"""
from collections import Counter, defaultdict

from .knowledge_glance import OCEAN, split_name

TRAIT = "has_character_state"
KINDS = {"has_host": "hosts", "has_fungal_associate": "fungi", "has_natural_enemy": "enemies"}
NEGATIVE_PREDICATES = ("not_a_host", "not_associated_with")
COLUMNS = ("fact_id", "subject", "predicate", "target", "label", "group", "region", "aspect", "sex", "level", "works", "against", "disputed")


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


def common(has, total=None, *, blocked=frozenset()):
    """``has``: for each species with records, its steps; ``total``: total species in the group (defaults to len(has)).
    Returns items shared by 100% of ALL species in the group (excluding any item in ``blocked``), or None."""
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
    found = {one: n for one, n in counts.items() if n == total and one not in blocked}
    if not found:
        return None
    # "Pinaceae" says nothing more where every species is already on Pinus
    known = {up for one, n in found.items() for up in wider[one] if found.get(up) == n}
    rows = sorted(([*one, n] for one, n in found.items() if one not in known), key=lambda r: (-r[2], r[0], r[1]))
    if not rows:
        return None
    return {"of": total, "all": rows, "most": []}


class Shared:
    """Give it facts (add / add_row), then ask what a group of species unanimously shares with sources & zero conflicts."""

    def __init__(self, *, contested_fact_ids=None, sourced_fact_ids=None):
        self.contested_fact_ids = set(contested_fact_ids or ())
        self.sourced_fact_ids = set(sourced_fact_ids or ())
        self._partner_facts = defaultdict(lambda: defaultdict(list))  # kind -> subject -> [(fid, target, chain, works, contested)]
        self._trait_facts = defaultdict(lambda: defaultdict(list))    # subject -> (target, sex) -> [(fid, label, works, contested)]
        self._place_facts = defaultdict(list)                         # subject -> [(fid, country, continent, works, contested)]
        self._not_host = set()                                        # (subject, target)
        self._not_assoc = set()                                       # (subject, target)
        self.characters = {}                                          # character -> (region, body part, "colour")
        self._same = {}                                               # each chain of steps once, however many species have it

    def mark_contested(self, fact_ids):
        self.contested_fact_ids.update(fid for fid in fact_ids if fid)

    def mark_sourced(self, fact_ids):
        self.sourced_fact_ids.update(fid for fid in fact_ids if fid)

    def _is_sourced(self, fact_id, works):
        return bool((works and works > 0) or (fact_id and fact_id in self.sourced_fact_ids))

    def _is_contested(self, fact_id, flagged):
        return bool(flagged or (fact_id and fact_id in self.contested_fact_ids))

    @property
    def partners(self):
        """Qualifying non-contested sourced partner chains for species (read-only view for tests/inspection)."""
        out = {}
        for kind, by_subj in self._partner_facts.items():
            neg = self._not_host if kind == "hosts" else self._not_assoc
            kind_map = {}
            for subj, entries in by_subj.items():
                if not subj.startswith("species:"):
                    continue
                chains = {
                    chain for fid, target, chain, works, contested in entries
                    if not self._is_contested(fid, contested)
                    and not (target and (subj, target) in neg)
                    and self._is_sourced(fid, works)
                }
                if chains:
                    kind_map[subj] = chains
            if kind_map:
                out[kind] = kind_map
        return out

    def add_row(self, row):
        """Add a fact tuple matching ``COLUMNS`` order."""
        fact_id, subject, predicate, target, label, group, region, aspect, sex, level, works, against, disputed = row
        self.add(
            subject, predicate, target, label, group, region, aspect, sex, level,
            works=works, against=against, disputed=disputed, fact_id=fact_id,
        )

    def add(self, subject, predicate, target, label, group, region, aspect, sex, level,
            *, works=1, against=0, disputed=False, fact_id=""):
        if predicate == "not_a_host":
            if target:
                self._not_host.add((subject, target))
            return
        if predicate == "not_associated_with":
            if target:
                self._not_assoc.add((subject, target))
            return
        contested = (level == "doubted") or bool(disputed) or bool(against)
        if predicate == TRAIT:
            self._trait_facts[subject][(target, sex)].append((fact_id, label, works, contested))
            self.characters.setdefault(target, (region, group, aspect))
        elif predicate in KINDS:
            kind = KINDS[predicate]
            chain = steps(target, label, group, kind)
            chain = self._same.setdefault(chain, chain)
            self._partner_facts[kind][subject].append((fact_id, target, chain, works, contested))
        elif predicate == "occurs_in":
            continent = "Ocean islands" if region == OCEAN else region
            self._place_facts[subject].append((fact_id, group, continent, works, contested))

    def lists(self, boxes, *, daughter_subjects=None):
        """``boxes``: {subject: glance} of ALL real species in the group."""
        total = len(boxes)
        if total == 0:
            return {}
        all_daughters = set(boxes) | set(daughter_subjects or ())
        out = {}
        for kind in KINDS.values():
            neg = self._not_host if kind == "hosts" else self._not_assoc
            blocked = set()
            for subj in all_daughters:
                for fid, target, chain, _, contested in self._partner_facts[kind].get(subj, ()):
                    if self._is_contested(fid, contested) or (target and (subj, target) in neg):
                        blocked.update(chain)
            has = []
            for subj in boxes:
                chains = set()
                for fid, target, chain, works, contested in self._partner_facts[kind].get(subj, ()):
                    if self._is_contested(fid, contested) or (target and (subj, target) in neg):
                        continue
                    if not self._is_sourced(fid, works):
                        continue
                    chains.add(chain)
                if chains:
                    has.append(chains)
            out[kind] = common(has, total, blocked=blocked)

        blocked_places = set()
        for subj in all_daughters:
            for fid, country, continent, _, contested in self._place_facts.get(subj, ()):
                if self._is_contested(fid, contested):
                    if country:
                        blocked_places.add(("country", country))
                    if continent:
                        blocked_places.add(("continent", continent))
        place_has = []
        for subj, box in boxes.items():
            psteps = place_steps(box)
            if psteps and subj in self._place_facts:
                sourced_countries = {
                    country for fid, country, _, works, contested in self._place_facts[subj]
                    if country and not self._is_contested(fid, contested) and self._is_sourced(fid, works)
                }
                psteps = {chain for chain in psteps if chain and chain[0][1] in sourced_countries}
            if psteps:
                place_has.append(psteps)
        out["places"] = common(place_has, total, blocked=blocked_places)
        return {kind: found for kind, found in out.items() if found and found["all"]}

    def traits(self, subjects, *, daughter_subjects=None):
        """Character states shared by 100% of ALL real species in ``subjects``, sourced & unconflicted in all daughters."""
        total = len(subjects)
        if total == 0:
            return []
        all_daughters = set(subjects) | set(daughter_subjects or ())
        blocked_chars = set()
        for subj in all_daughters:
            for char_key, entries in self._trait_facts.get(subj, {}).items():
                if len({lbl for _, lbl, _, _ in entries}) > 1:
                    blocked_chars.add(char_key)
                    continue
                if any(self._is_contested(fid, contested) for fid, _, _, contested in entries):
                    blocked_chars.add(char_key)

        known, counts = Counter(), Counter()
        for subject in subjects:
            for char_key, entries in self._trait_facts.get(subject, {}).items():
                if char_key in blocked_chars:
                    continue
                valid_states = {
                    lbl for fid, lbl, works, contested in entries
                    if not self._is_contested(fid, contested) and self._is_sourced(fid, works)
                }
                if not valid_states:
                    continue
                known[char_key] += 1
                counts.update((char_key, state) for state in valid_states)
        rows = [[target, sex, *self.characters[target], state, n, total] for ((target, sex), state), n in counts.items()
                if known[(target, sex)] == total and n == total]
        return sorted(rows, key=lambda r: (-r[6], r[0], r[1], r[5]))

    def group(self, boxes, *, daughter_subjects=None):
        out = self.lists(boxes, daughter_subjects=daughter_subjects)
        if traits := self.traits(boxes, daughter_subjects=daughter_subjects):
            out["traits"] = traits
        return out
