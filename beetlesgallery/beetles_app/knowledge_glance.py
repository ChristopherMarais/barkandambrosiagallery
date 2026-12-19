"""
The "Summary" box (stored on KnowledgeTaxon.glance): the few high-confidence facts that say what a beetle is,
worked out from its facts when a release is loaded and kept on KnowledgeTaxon.glance.

A species:
    {"looks": [["body", ["brown", "cylindrical"]], ...],
     "hosts": {"n": 12, "top": [["Picea abies", <fact id>], ...], "genera": ["Picea", ...]}, "collected": the same,
     "fungi": ..., "enemies": (with "kinds", such as "mites", in place of "genera"), "continents": ["Europe"],
     "countries": {"DE": [<fact id>, "Germany", "" / "few" / "introduced", "Europe"]}}
A genus, tribe or subfamily: its own direct "looks", and for Summary lists/continents ONLY values true for 100% of ALL
member species (every daughter species has a sourced, uncontested, high-confidence record). "countries" still records
per-country species counts solely for the Distribution species-richness map (#kg-places).
Its "shared", what 100% of its species unanimously have in common, is made by knowledge_shared.py.

One stray sentence in one paper must not put a European beetle in Brazil, so places are weighed by how many works name
them: see FEW and MAIN.
"""
import re
from collections import Counter, defaultdict

TOP = 4
FEW = 0.03    # a country with under 3% of the works of the best known one (or with one work, where others have 3 or more)
MAIN = 0.05   # a continent is named when it has at least 5% of the works, or species, of the first one
OCEAN = "Seven seas (open ocean)"   # what the release calls a few islands; the page says it in words people use
# What tells beetles apart at first sight: (character, body part as it is said), in the order of the sentence
LOOKS = [("body.colour", "body"), ("body.shape", "body"), ("pronotum.shape", "pronotum"), ("elytra.shape", "elytra"),
         ("elytral_declivity.slope", "elytral declivity"), ("elytral_declivity.curvature", "elytral declivity"),
         ("elytral_declivity.relief", "elytral declivity"), ("frons.curvature", "frons")]
LOOKS_ORDER = {character: i for i, (character, _) in enumerate(LOOKS)}
LISTS = {"has_host": "hosts", "recorded_on_plant": "collected", "has_fungal_associate": "fungi", "has_natural_enemy": "enemies"}
# "Picea abies (L.) H.Karst." -> the name in italics, the author after it
NAME = re.compile(r"^([A-Z][a-zë-]+(?: [a-zë-]{3,}){0,2})(?=\s|$|,)(.*)$")


def split_name(label):
    """(scientific name, the rest) of a plant, fungus or animal; ("", label) when it is not a scientific name."""
    found = NAME.match(label)
    if not found or label.split()[0].endswith(("aceae", "idae", "inae", "ales")):
        return "", label
    return found.group(1), found.group(2).strip()


class Place:
    """One country a beetle is recorded in, from the facts about the country and about its states."""

    def __init__(self, name, continent):
        self.name, self.continent = name, "Ocean islands" if continent == OCEAN else continent
        self.works, self._best = 0, (False, 0, "")

    def add(self, fact_id, works, whole):
        # The fact about the country, else the state that most works name; the same one in whatever order they come
        self._best = max(self._best, (whole, works, fact_id))
        self.works = max(self.works, works)

    @property
    def fact_id(self):
        return self._best[2]


def main(counts):
    """The names that matter, most first, from a Counter."""
    top = max(counts.values(), default=0)
    return [name for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if n >= MAIN * top]


class Glances:
    """Give it facts (add), then ask for a taxon's glance (species), and from those for a group's (group)."""

    def __init__(self, *, contested_fact_ids=None, sourced_fact_ids=None):
        self.contested_fact_ids = set(contested_fact_ids or ())
        self.sourced_fact_ids = set(sourced_fact_ids or ())
        self.looks = defaultdict(lambda: defaultdict(list))       # subject -> character -> [(works, not one sex only, state, fact_id)]
        self.usual = Counter()                                    # (character, state) -> how many taxa have it
        self.lists = defaultdict(lambda: defaultdict(list))       # subject -> "hosts" -> [(works, label, group, name, fact_id, target)]
        self.places = defaultdict(dict)                           # subject -> country code -> Place
        self.high_places = defaultdict(dict)                      # subject -> country code -> Place (high-confidence only)
        self.status = defaultdict(Counter)                        # fact id -> "introduced", "native" and how many sources in all
        self._not_host = set()                                    # (subject, target)
        self._not_assoc = set()                                   # (subject, target)
        self._place_records = defaultdict(list)                   # subject -> [(fact_id, code, group, region, works, whole, level)]

    def mark_contested(self, fact_ids):
        self.contested_fact_ids.update(fid for fid in fact_ids if fid)

    def mark_sourced(self, fact_ids):
        self.sourced_fact_ids.update(fid for fid in fact_ids if fid)

    def _is_sourced(self, fact_id, works):
        return bool((works and works > 0) or (fact_id and fact_id in self.sourced_fact_ids))

    def _is_contested(self, fact_id):
        return bool(fact_id and fact_id in self.contested_fact_ids)

    def add(self, fact):
        """A fact as a tuple in knowledge_load.FACT_COLUMNS order."""
        fact_id, subject, _, predicate, target, label, group, region, aspect, sex, _, level, works = fact[:13]
        against = fact[13] if len(fact) > 13 else 0
        disputed = bool(fact[14]) if len(fact) > 14 else False
        if predicate == "not_a_host" and target:
            self._not_host.add((subject, target))
            return
        if predicate == "not_associated_with" and target:
            self._not_assoc.add((subject, target))
            return
        if predicate == "has_character_state" and target in LOOKS_ORDER:
            if level != "high" or disputed or against:
                return
            self.looks[subject][target].append((works, not sex, label, fact_id))
            self.usual[(target, label)] += 1
        elif predicate in LISTS:
            if level != "high" or disputed or against:
                return
            self.lists[subject][LISTS[predicate]].append((
                works, label, group, split_name(label)[0] if target.startswith(("gbif:", "people:")) else "", fact_id, target))
        elif predicate == "occurs_in":
            if level == "doubted" or disputed or against:
                return
            code = target.partition(":")[2].split("-")[0]
            self._place_records[subject].append((fact_id, code, group, region, works, target.startswith("country:"), level))
            if works and works > 0:
                place = self.places[subject].setdefault(code, Place(group, region))
                place.add(fact_id, works, target.startswith("country:"))
                if level == "high":
                    hc_place = self.high_places[subject].setdefault(code, Place(group, region))
                    hc_place.add(fact_id, works, target.startswith("country:"))

    def source(self, fact_id, relation):
        """What one source says of a place: "native", "introduced", or just "recorded"."""
        self.status[fact_id].update((relation, "all"))

    def _introduced(self, place):
        said = self.status.get(place.fact_id, {})
        n = said.get("introduced", 0)
        return n > said.get("native", 0) and (n >= 3 or n * 2 >= said["all"])

    def _looks(self, subject):
        parts = {}
        for character, found in sorted(self.looks.get(subject, {}).items(), key=lambda kv: LOOKS_ORDER[kv[0]]):
            valid = [
                one for one in found
                if self._is_sourced(one[3], one[0]) and not self._is_contested(one[3])
            ]
            if not valid:
                continue
            # the state most works give; when they tie, one that is not about one sex only, then the most usual one
            state = max(valid, key=lambda one: (one[0], one[1], self.usual[(character, one[2])], one[2]))[2]
            states = parts.setdefault(LOOKS[LOOKS_ORDER[character]][1], [])
            if state not in states:
                states.append(state)
        return [[part, states] for part, states in parts.items()]

    def _list(self, subject, rows, key):
        neg = self._not_host if key in ("hosts", "collected") else self._not_assoc
        rows = [
            r for r in rows
            if self._is_sourced(r[4], r[0])
            and not self._is_contested(r[4])
            and not (r[5] and (subject, r[5]) in neg)
        ]
        if not rows:
            return None
        rows = sorted(rows, key=lambda r: (-r[0], r[1], r[4]))
        named = [(name, fact_id) for _, _, _, name, fact_id, _ in rows]
        # "Picea abies" says more than "Picea": whole names first, then genera, then "conifers"
        best = ([n for n in named if " " in n[0]] or [n for n in named if n[0]]
                or [(label, fact_id) for _, label, _, _, fact_id, _ in rows])
        out = {"n": len(rows), "top": [list(one) for one in best[:TOP]]}
        if key == "enemies":
            out["kinds"] = sorted({group for _, _, group, _, _, _ in rows if group})
        else:
            out["genera"] = list(dict.fromkeys(name.split()[0] for name, _ in named if name))
        return out

    def _resolved_places(self, subject):
        places, high_places = {}, {}
        for fact_id, code, group, region, works, whole, level in self._place_records.get(subject, ()):
            if not self._is_sourced(fact_id, works) or self._is_contested(fact_id):
                continue
            eff_works = works if works and works > 0 else 1
            place = places.setdefault(code, Place(group, region))
            place.add(fact_id, eff_works, whole)
            if level == "high":
                hc_place = high_places.setdefault(code, Place(group, region))
                hc_place.add(fact_id, eff_works, whole)
        return places, high_places

    def species(self, subject):
        out = {}
        if looks := self._looks(subject):
            out["looks"] = looks
        for key, rows in self.lists.get(subject, {}).items():
            built = self._list(subject, rows, key)
            if built:
                out[key] = built
        places, hc_places = self._resolved_places(subject)
        if places:
            ordered = sorted(places.items(), key=lambda kv: (-kv[1].works, kv[1].name))
            few = self._few(places)
            out["countries"] = {code: [place.fact_id, place.name, "few" if code in few else "introduced" if self._introduced(place) else "",
                                       place.continent] for code, place in ordered}
            if hc_places:
                works = Counter()
                for place in hc_places.values():
                    works[place.continent] += place.works
                if hc_continents := [c for c in main(works) if c]:
                    out["continents"] = hc_continents
                if set(hc_places) != set(places):
                    out["hc_countries"] = sorted(hc_places)
        return out

    def _few(self, places):
        """The country codes that few works name, beside the best known ones."""
        top = max(place.works for place in places.values())
        return {code for code, place in places.items() if place.works < FEW * top or place.works <= 1 and top >= 3}

    def group(self, subject, members):
        """``members`` are the glances of ALL real species in the group.
        Summary lists and continents require 100% unanimity across all member species; ``countries`` holds
        per-country species counts solely for the Distribution species-richness map (#kg-places)."""
        members = list(members)
        total = len(members)
        out = {"species": total}
        if looks := self._looks(subject):
            out["looks"] = looks
        if total > 0:
            for key in LISTS.values():
                counts = Counter()
                for member in members:
                    # plants and fungi by genus; enemies by kind ("mites"), deduplicated per species
                    vals = set(member.get(key, {}).get("kinds" if key == "enemies" else "genera", ()))
                    counts.update(vals)
                unanimous = sorted(((name, n) for name, n in counts.items() if n == total), key=lambda kv: (-kv[1], kv[0]))
                if unanimous:
                    out[key] = {"n": len(unanimous), "top": [list(one) for one in unanimous[:TOP + 1]], "genera": [n for n, _ in unanimous[:40]]}
        countries, continents, hc_country_counts, names = Counter(), Counter(), Counter(), {}
        for member in members:
            known = {code: (name, continent) for code, (_, name, status, continent) in member.get("countries", {}).items()
                     if status != "few"}
            countries.update(known.keys())
            names.update(known)
            if member_continents := {c for c in member.get("continents", ()) if c}:
                continents.update(member_continents)
                member_hc = set(member["hc_countries"]) if "hc_countries" in member else set(known)
                hc_country_counts.update(member_hc)
        if countries:
            out["countries"] = {code: ["", names[code][0], n, names[code][1]]
                                for code, n in sorted(countries.items(), key=lambda kv: (-kv[1], names[kv[0]][0]))}
        if total > 0 and continents:
            unanimous_continents = sorted(c for c, n in continents.items() if n == total)
            if unanimous_continents:
                out["continents"] = unanimous_continents
                unanimous_hc = [code for code, n in hc_country_counts.items() if n == total]
                out["high_conf_countries"] = len(unanimous_hc)
        return out
