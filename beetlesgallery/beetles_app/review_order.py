"""
"Most useful first": which images to review next (owner, 25 Dec 2026; #508, #374). docs/review_order.md says why.

The goal is an IBBI-AI that names pests, tells species apart and knows when it does not know a beetle, and a validated
photo of as many species, genera and tribes as possible. So the order is:

1. one image for each genus that has no validated beetle, a genus of a tribe without one first;
2. pests that have fewer than PEST_FIRST validated specimens, the one with the fewest first;
3. all species in turns: the one with the fewest validated specimens first, and pests PEST_TIMES as often as others.
   Of species with the same number, the one with the most images waiting comes first.

A beetle that nobody named counts for the species IBBI-AI says, when it is sure enough (AI_SURE). Without a name from
either it has no place, and pages list it after the others.

It only puts images in order. It never names or validates a beetle. The order is worked out every night (manage.py
recompute_game_scores) and kept in ReviewOrder; what the pages say about it (explain) is counted when they are shown.
Multi-validate stores the name people gave, so it leaves out what goes by IBBI-AI's species (without_ai).
"""
from collections import Counter, defaultdict, deque
from heapq import heapify, heappop, heappush
from typing import NamedTuple

from django.db import connection, transaction
from django.db.models import Case, CharField, Count, Exists, F, OuterRef, Q, Value, When
from django.db.models.functions import Cast, Coalesce, Lower, NullIf, Trim
from django.utils import timezone

from . import knowledge_edits, orient_game_rules
from .game import LABEL_PHOTO
from .game_taxa import is_placeholder_genus, is_placeholder_species
from .models import Beetles, GameReport, KnowledgeFact, ModelPrediction, ReviewOrder, ReviewPest, Taxon
from .templatetags.beetle_tags import digit_groups_text

PEST_FIRST = 5       # validated specimens a pest gets before the other species join in...
PEST_TIMES = 3       # ...and then it comes this many times as often as they do
ENOUGH = 25          # from this many validated specimens on, one more photo adds little (#374)
AI_SURE = 0.5        # below this IBBI-AI's species is no name to go by
PEST, STOPPED = 1.0, 0.5   # how much a species counts: a pest, and one that was only intercepted at a border
SMALL = 200          # a beetle less than this many pixels long is hard to name from

SORT = "most_useful"
WHY_CHOICES = (
    ("genus", "Genus without a validated photo"),
    ("pest", "Pest"),
    ("border", "Intercepted at a border"),
    ("none", "Species without a validated photo"),
    ("few", "Species with few validated photos"),
)
WHY_KEYS = {key for key, _ in WHY_CHOICES}


# ---------------------------------------------------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------------------------------------------------
class Waiting(NamedTuple):
    """An image that waits, seen as the beetle on it that is needed most."""
    image: object
    roi: object
    tribe: str = ""
    genus: str = ""
    species: str = ""       # genus and species; empty when only the genus is known
    specimen: str = ""      # the same for photos of the same beetle
    side: str = ""          # dorsal, lateral... (orient_game_rules), empty when nobody said
    ready: bool = False     # validating it on Multi-validate gives this species a photo: it has every name and aspect
    small: bool = False     # few pixels
    by_ai: bool = False     # the species is IBBI-AI's, not a person's
    named: str = ""         # valid_species_id of the name people gave


class Known(NamedTuple):
    """What is validated already."""
    specimens: Counter      # {species: validated specimens}
    genera: set
    tribes: set
    seen: set               # specimens with a validated photo
    sides: dict             # {species: Counter of the sides of its validated photos}


NOTHING = Known(Counter(), set(), set(), set(), {})
SIDE_ORDER = {"dorsal": 0, "lateral": 1, "frontal": 2, "posterior": 2, "": 3, "ventral": 5}   # the tilted ones: 4


def turn(species, have, pests):
    """When a species' next photo is due: the more it has the later, and a pest PEST_TIMES as often."""
    return (have + 1) / (1 + (PEST_TIMES - 1) * pests.get(species, 0))


def in_order(waiting, known=NOTHING, pests=None):
    """
    The same images, most useful first. waiting: one Waiting per image. pests: {species: PEST or STOPPED}.
    Each image counts as if it had been validated when the next one is chosen, so the list goes from species to
    species and not through a hundred photos of one.
    """
    pests = pests or {}
    piles = defaultdict(list)
    for w in waiting:
        piles[w.species or f"{w.genus} sp."].append(w)
    unknown = {name for name, pile in piles.items() if not pile[0].species}
    piles = {name: deque(_best_photos_first(pile, known.sides.get(name, {}), known.seen)) for name, pile in piles.items()}
    size = {name: len(pile) for name, pile in piles.items()}
    have, out = Counter(known.specimens), []

    def take(name):
        out.append(piles[name].popleft())
        have[name] += 1

    # 1. One image for each genus without a validated beetle: a pest if it has one, else its species with the most images
    genera, old_tribes = defaultdict(list), {"", *known.tribes}
    for name, pile in piles.items():
        if pile[0].genus and pile[0].genus not in known.genera:
            genera[pile[0].genus].append(name)
    for _, _, genus in sorted((piles[names[0]][0].tribe in old_tribes, -sum(size[n] for n in names), genus)
                              for genus, names in genera.items()):
        take(min(genera[genus], key=lambda n: (n in unknown, piles[n][0].by_ai, -pests.get(n, 0), not piles[n][0].ready, -size[n], n)))

    def in_turns(names, due, stop=None):
        def waits(name):
            return piles[name] and (stop is None or have[name] < stop)
        heap = [(due(name), -size[name], name) for name in names if waits(name)]
        heapify(heap)
        while heap:
            _, big, name = heappop(heap)
            take(name)
            if waits(name):
                heappush(heap, (due(name), big, name))

    # 2. Pests until each has PEST_FIRST, 3. every species in turns, and last what has no species
    in_turns([n for n in piles if n in pests], lambda n: have[n] / pests[n], PEST_FIRST)
    in_turns([n for n in piles if n not in unknown], lambda n: turn(n, have[n], pests))
    in_turns(unknown, lambda n: have[n])
    return out


def _best_photos_first(pile, sides, seen):
    """
    One species' images: first what Multi-validate can take, a specimen that has no validated photo yet, and the side
    the species has the fewest photos of. Beyond ENOUGH images it no longer matters, so those only go by the first two.
    """
    def plain(w):
        return (not w.ready, w.by_ai, bool(w.specimen) and w.specimen in seen, w.small, SIDE_ORDER.get(w.side, 4), str(w.image))
    left, out = sorted(pile, key=plain), []
    specimens, had = Counter(), Counter(sides)
    while left and len(out) < ENOUGH:
        best = min(range(len(left)), key=lambda i: (
            not left[i].ready, left[i].by_ai, specimens[left[i].specimen] + (ENOUGH if left[i].specimen in seen else 0) if left[i].specimen else 0,
            left[i].small, had[left[i].side], i))
        w = left.pop(best)
        specimens[w.specimen] += 1
        had[w.side] += 1
        out.append(w)
    return out + left


# ---------------------------------------------------------------------------------------------------------------------
# What it needs from the site
# ---------------------------------------------------------------------------------------------------------------------
class Name(NamedTuple):
    """How far a beetle is named. Empty: nobody said."""
    subfamily: str = ""
    tribe: str = ""
    genus: str = ""
    species: str = ""   # genus and species


def species_of(genus, species):
    """"Ips typographus", or "" for a name that stops at the genus ("Ips sp. undetermined")."""
    genus, species = (genus or "").strip(), (species or "").strip()
    return f"{genus} {species}" if genus and species and not is_placeholder_species(species) else ""


def name_of(subfamily, tribe, subtribe, genus, species):
    """A row of the species list as a Name. "Ipini sp. undetermined" has the tribe in the column of the genus too: no genus."""
    row = tuple((value or "").strip() for value in (subfamily, tribe, subtribe, genus, species))
    genus = "" if is_placeholder_genus(row) else row[3]
    return Name(row[0], row[1], genus, species_of(genus, row[4]))


RANKS = ("subfamily", "tribe", "subtribe", "genus", "species")   # what name_of needs of a row


def names():
    """{valid_species_id: Name} of the whole species list."""
    return {key: name_of(*row) for key, *row in Taxon.objects.values_list("valid_species_id", *RANKS)}


PEST_FACTS = {"regulated_in": PEST, "intercepted_in": STOPPED}


def pest_facts():
    """[(valid_species_id, fact)]: what the site says now, without the facts that editors removed."""
    facts = KnowledgeFact.objects.filter(in_release=True, subject__startswith="species:", predicate__in=PEST_FACTS).defer("statement")
    return [(fact.subject.split(":", 1)[1], fact) for fact in knowledge_edits.put_on(facts, fact__predicate__in=PEST_FACTS)]


def pests(facts=None):
    """
    {species: PEST} for the species on a pest list and the ones people added (ReviewPest), {species: STOPPED} for those
    that were only intercepted at a border. From the facts on the site (pest_facts): no species is written in the code.
    """
    weight = {}
    for key, fact in pest_facts() if facts is None else facts:
        weight[key] = max(weight.get(key, 0), PEST_FACTS[fact.predicate])
    weight.update(dict.fromkeys(ReviewPest.objects.values_list("species_id", flat=True), PEST))
    out = {}
    for key, genus, species in Taxon.objects.filter(valid_species_id__in=weight).values_list("valid_species_id", "genus", "species"):
        name = species_of(genus, species)
        if name:
            out[name] = max(out.get(name, 0), weight[key])
    return out


def validated_beetles():
    """The beetles whose name somebody validated. A photo of a label shows no beetle."""
    return Beetles.objects.filter(
        is_deleted=False, bbox_is_validated=True, image_asset__is_deleted=False, taxon__isnull=False).exclude(LABEL_PHOTO)


def specimen_id(written):
    """The same for "S1 " and "s1", as in the game (game.same_specimen)."""
    return (written or "").strip().lower()


# Photos of one beetle count once (specimen_id). Without a specimen ID every image is a beetle of its own.
SPECIMEN = Coalesce(NullIf(Lower(Trim("depicts_specimen")), Value("")), Cast("image_asset_id", CharField()), output_field=CharField())


def known():
    """Known: what is validated now."""
    specimens, out = defaultdict(set), Known(Counter(), set(), set(), set(), defaultdict(Counter))
    listed = names()
    rows = validated_beetles().annotate(beetle=SPECIMEN).values_list("taxon__valid_species_id", "beetle", "depicts_specimen", "aspect")
    for key, beetle, specimen, aspect in rows.iterator(chunk_size=5000):
        name = listed.get(key, Name())
        out.genera.add(name.genus)
        out.tribes.add(name.tribe)
        if specimen_id(specimen):
            out.seen.add(specimen_id(specimen))
        if name.species:
            specimens[name.species].add(beetle)
            out.sides[name.species][orient_game_rules.canonical_orientation(aspect)] += 1
    out.specimens.update({name: len(beetles) for name, beetles in specimens.items()})
    out.genera.discard("")
    out.tribes.discard("")
    return out


def waiting_images(what_is_known, pest_weights):
    """[Waiting]: every image that is not validated and has a name to go by, as the beetle on it that is needed most."""
    from . import orient_game_scores, predictions
    from .bulk_validate import _eligible_unvalidated_images

    ready = set(_eligible_unvalidated_images().values_list("pk", flat=True))
    sides = {roi: entry["aspect"] for roi, entry in orient_game_scores.orient_proposals().items()}
    reported = set(GameReport.objects.filter(status=GameReport.Status.OPEN).values_list("roi_id", flat=True))
    listed = names()
    beetles = Beetles.objects.filter(
        is_deleted=False, bbox_is_validated=False, image_asset__is_deleted=False, image_asset__is_validated=False).exclude(LABEL_PHOTO)
    unnamed = beetles.filter(Q(taxon__isnull=True) | Q(taxon__species__isnull=True) | Q(taxon__species="") | Q(taxon__species__istartswith="sp."))
    says = {roi: p.valid_species_id for roi, p in predictions.best_predictions(
        ModelPrediction.objects.filter(roi__in=unnamed).only("roi_id", "valid_species_id", "confidence", "model_name", "created_at")
    ).items() if p.confidence >= AI_SURE}

    def need(w):
        """Smaller: needed more. In the order of the rule: a gap, a pest that has too few, the fewest validated."""
        have = what_is_known.specimens[w.species]
        return (w.genus in what_is_known.genera, not w.tribe or w.tribe in what_is_known.tribes, not w.species,
                not (w.species in pest_weights and have < PEST_FIRST), turn(w.species, have, pest_weights), str(w.roi))

    best = {}
    rows = beetles.values_list("pk", "image_asset_id", "taxon__valid_species_id", "depicts_specimen", "aspect",
                               "bbox_width", "bbox_height", "image_asset__image_width", "image_asset__image_height")
    for roi, image, key, specimen, aspect, w, h, wide, high in rows.iterator(chunk_size=5000):
        if roi in reported:
            continue
        name, by_ai = listed.get(key, Name()), False
        ai = listed.get(says.get(roi))
        if ai and ai.species and all(said in ("", its) for said, its in zip(name, ai)):   # it goes on where people stopped
            name, by_ai = ai, True
        if not name.genus:
            continue
        side = orient_game_rules.canonical_orientation(aspect) or orient_game_rules.canonical_orientation(sides.get(roi))
        pixels = max((w or 1) * wide, (h or 1) * high) if wide and high else SMALL
        this = Waiting(image, roi, name.tribe, name.genus, name.species, specimen_id(specimen), side,
                       ready=image in ready and not by_ai, small=pixels < SMALL, by_ai=by_ai, named=key or "")
        if image not in best or need(this) < need(best[image]):
            best[image] = this
    return list(best.values())


def refresh():
    """
    Work the order out again and store it, all at once. Returns how many images have a place. One at a time, and it reads
    when it has its turn: what the last one stores knows everything. The pages can read the old order in the meantime.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("LOCK TABLE review_order IN SHARE ROW EXCLUSIVE MODE")
        what_is_known, weights, now = known(), pests(), timezone.now()
        rows = [
            ReviewOrder(image_asset_id=w.image, roi_id=w.roi, place=place, species=w.species, genus=w.genus, named=w.named,
                        by_ai=w.by_ai, new_genus=w.genus not in what_is_known.genera, pest=weights.get(w.species, 0),
                        validated=what_is_known.specimens[w.species], ready=w.ready, worked_out_at=now)
            for place, w in enumerate(in_order(waiting_images(what_is_known, weights), what_is_known, weights), 1)
        ]
        ReviewOrder.objects.all().delete()
        ReviewOrder.objects.bulk_create(rows, batch_size=2000)
    from .bulk_validate import bump_bulk_validate_cache
    bump_bulk_validate_cache()
    return len(rows)


# ---------------------------------------------------------------------------------------------------------------------
# What the pages use
# ---------------------------------------------------------------------------------------------------------------------
def most_useful_first(without_ai=False):
    """What an ImageAsset queryset is ordered by. Last come images without a place or validated since, the newest first."""
    rows = {"review_order__by_ai": False} if without_ai else {}
    return Case(When(is_validated=False, **rows, then=F("review_order__place"))).asc(nulls_last=True), "-created_at", "pk"


def standing(without_ai=False):
    """The rows whose beetle still waits, under the name it had last night, and that nobody flagged since."""
    reported = GameReport.objects.filter(roi=OuterRef("roi"), status=GameReport.Status.OPEN)
    rows = (ReviewOrder.objects.alias(name_now=Coalesce("roi__taxon__valid_species_id", Value("")))
            .filter(~Exists(reported), image_asset__is_deleted=False, image_asset__is_validated=False, roi__is_deleted=False,
                    roi__bbox_is_validated=False, named=F("name_now")))
    return rows.filter(by_ai=False) if without_ai else rows


def because(images, why, without_ai=False):
    """The images of an ImageAsset queryset that wait with this reason (WHY_CHOICES), as it was last night."""
    if why not in WHY_KEYS:
        return images
    return images.filter(pk__in=standing(without_ai).filter({
        "genus": Q(new_genus=True),
        "pest": Q(pest=PEST),
        "border": Q(pest=STOPPED),
        "none": Q(validated=0) & ~Q(species=""),
        "few": Q(validated__gt=0, validated__lt=ENOUGH),
    }[why]).values("image_asset_id"))


def explain(image_ids, without_ai=False):
    """
    {image id: why it is worth reviewing, in a few words}. Counted now, so it stays right after a photo of the same
    species was validated today. Not in it: species with ENOUGH validated specimens, unless reason() says they are pests,
    and what changed since (standing).
    """
    orders = list(standing(without_ai).filter(image_asset_id__in=list(image_ids))
                  .values_list("image_asset_id", "genus", "species", "pest", "by_ai"))
    genera = {genus for _, genus, *_ in orders}
    now = {}
    if genera:
        now = {(genus, species): n for genus, species, n in validated_beetles().filter(taxon__genus__in=genera)
               .values_list("taxon__genus", "taxon__species").annotate(n=Count(SPECIMEN, distinct=True))}
    have, begun = Counter(), {genus for genus, _ in now}
    for (genus, species), n in now.items():
        have[species_of(genus, species)] += n
    out = {}
    for image, genus, species, pest, by_ai in orders:
        text = reason(have[species] if species else None, genus in begun, pest)
        if text:
            out[image] = text + (" (name by IBBI-AI)" if by_ai else "")
    return out


def reason(have, genus_begun, pest):
    """
    In words. have: validated specimens of the species, None when the species is not known. pest: PEST, STOPPED or 0.
    A pest is one however many photos it has: whoever filters by pests sees that on every image.
    """
    kind = {PEST: "Pest: ", STOPPED: "Intercepted at a border: "}.get(pest, "")
    if not genus_begun:
        text = "no validated photo of its genus yet" if kind else "no validated photo of this genus yet"
    elif have == 0:
        text = "no validated photo yet" if kind else "no validated photo of this species yet"
    elif have and (have < ENOUGH or kind):
        text = f"{digit_groups_text(have)} validated specimen{'' if have == 1 else 's'} so far"
    else:
        return ""
    return kind + text if kind else text[0].upper() + text[1:]
