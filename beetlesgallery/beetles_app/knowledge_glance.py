"""
The "at a glance" box: the few things that say what a beetle is, worked out from its facts when a release is loaded
and kept on KnowledgeTaxon.glance, so a genus page can show a card for each of its species without reading all facts.

A species:
    {"looks": [["body", ["brown", "cylindrical"]], ...],
     "hosts": {"n": 12, "top": [["Picea abies", <fact id>], ...], "genera": ["Picea", ...]}, "collected": the same,
     "fungi": ..., "enemies": ..., "continents": ["Europe"], "countries": {"DE": [<fact id>, "Germany", "" / "few" / "introduced"]}}
A genus, tribe or subfamily: its own "looks", and for the rest how many of its species have it:
    {"species": 48, "hosts": {"top": [["Pinus", 38], ...]}, ..., "countries": {"DE": ["", "Germany", 12]}}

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
        self.works, self.fact_id, self.whole = 0, "", False

    def add(self, fact_id, works, whole):
        if whole and not self.whole or not self.fact_id:   # the fact about the country, else one about a state
            self.fact_id, self.whole = fact_id, whole
        self.works = max(self.works, works)


def main(counts):
    """The names that matter, most first, from a Counter."""
    top = max(counts.values(), default=0)
    return [name for name, n in counts.most_common() if n >= MAIN * top]


class Glances:
    """Give it every fact (add), then ask for a taxon's glance (species) or a group's (group)."""

    def __init__(self):
        self.looks = defaultdict(lambda: defaultdict(list))       # subject -> character -> [(works, not one sex only, state)]
        self.usual = Counter()                                    # (character, state) -> how many taxa have it
        self.lists = defaultdict(lambda: defaultdict(list))       # subject -> "hosts" -> [(works, label, group, name, fact id)]
        self.places = defaultdict(dict)                           # subject -> country code -> Place
        self.status = defaultdict(Counter)                        # fact id -> "introduced", "native" and how many sources in all

    def add(self, fact):
        """A fact as a tuple in knowledge_load.FACT_COLUMNS order."""
        fact_id, subject, _, predicate, target, label, group, region, aspect, sex, _, _, works = fact[:13]
        if predicate == "has_character_state" and target in LOOKS_ORDER:
            self.looks[subject][target].append((works, not sex, label))
            self.usual[(target, label)] += 1
        elif predicate in LISTS:
            self.lists[subject][LISTS[predicate]].append((
                works, label, group, split_name(label)[0] if target.startswith("gbif:") else "", fact_id))
        elif predicate == "occurs_in":
            code = target.partition(":")[2].split("-")[0]
            place = self.places[subject].setdefault(code, Place(group, region))
            place.add(fact_id, works, target.startswith("country:"))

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
            # the state most works give; when they tie, one that is not about one sex only, then the most usual one
            state = max(found, key=lambda one: (one[0], one[1], self.usual[(character, one[2])]))[2]
            states = parts.setdefault(LOOKS[LOOKS_ORDER[character]][1], [])
            if state not in states:
                states.append(state)
        return [[part, states] for part, states in parts.items()]

    def _list(self, rows):
        rows = sorted(rows, key=lambda r: (-r[0], r[1]))
        named = [(name, fact_id) for _, _, _, name, fact_id in rows]
        # "Picea abies" says more than "Picea": whole names first, then genera, then "conifers"
        best = ([n for n in named if " " in n[0]] or [n for n in named if n[0]]
                or [(label, fact_id) for _, label, _, _, fact_id in rows])
        genera = list(dict.fromkeys(name.split()[0] for name, _ in named if name))
        return {"n": len(rows), "top": [list(one) for one in best[:TOP]], "genera": genera[:40]}

    def species(self, subject):
        out = {}
        if looks := self._looks(subject):
            out["looks"] = looks
        for key, rows in self.lists.get(subject, {}).items():
            out[key] = self._list(rows)
        if places := self.places.get(subject):
            ordered = sorted(places.items(), key=lambda kv: (-kv[1].works, kv[1].name))
            few = self._few(places)
            out["countries"] = {code: [place.fact_id, place.name, "few" if code in few else "introduced" if self._introduced(place) else ""]
                                for code, place in ordered}
            works = Counter()
            for place in places.values():
                works[place.continent] += place.works
            out["continents"] = [c for c in main(works) if c]
        return out

    def _few(self, places):
        """The country codes that few works name, beside the best known ones."""
        top = max(place.works for place in places.values())
        return {code for code, place in places.items() if place.works < FEW * top or place.works <= 1 and top >= 3}

    def group(self, subject, members):
        """``members`` are the subjects of its species."""
        out = {"species": len(members)}
        if looks := self._looks(subject):
            out["looks"] = looks
        for key in LISTS.values():
            counts = Counter()
            for member in members:
                rows = self.lists.get(member, {}).get(key, ())
                # plants and fungi by genus; enemies by kind ("mites"), which says more than a hundred names
                counts.update({group for _, _, group, _, _ in rows if group} if key == "enemies" else
                              {name.split()[0] for _, _, _, name, _ in rows if name})
            if counts:
                top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
                out[key] = {"n": len(counts), "top": [list(one) for one in top[:TOP + 1]], "genera": [n for n, _ in top[:40]]}
        countries, continents, names = Counter(), Counter(), {}
        for member in members:
            if not (places := self.places.get(member)):
                continue
            few = self._few(places)
            known = {code: place for code, place in places.items() if code not in few}
            countries.update(known.keys())
            continents.update({place.continent for place in known.values() if place.continent})
            names.update({code: place.name for code, place in known.items()})
        if countries:
            out["countries"] = {code: ["", names[code], n] for code, n in countries.most_common()}
            out["continents"] = main(continents)
        return out
