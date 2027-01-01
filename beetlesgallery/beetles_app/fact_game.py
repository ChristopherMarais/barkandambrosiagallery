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
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.utils import timezone

from . import fact_game_rules as rules
from . import fact_game_scores as scores
from . import game_agreement, knowledge_people, taxon_links
from .areas import GAME_FLAG, has_area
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
# What a player can choose to read about, in the order of the pages
FOCUS = [(section, dict(KnowledgeFact.Section.choices)[section]) for section in ("hosts", "places", "fungi", "organisms", "size")]
# Progressive unlocks by fact kind (G5): start with hosts & places; L2 opens size; L3 opens fungi, other organisms,
# and picking a focus group; L4 prioritizes harder (disputed / low-confidence) questions.
KIND_LEVELS = {"hosts": 1, "places": 1, "size": 2, "fungi": 3, "organisms": 3}
GROUP_FOCUS_LEVEL = 3
HARDER_LEVEL = 4
RECALL_SHARE = 0.25   # chance a due recall check is mixed into Fact Check
# Fallback check shares (dynamic_check_ratio in game_difficulty.py reads GAME_CHECK_RATIO_NEW/KNOWN/EXPERT)
CHECKS_NEW, CHECKS_KNOWN, CHECKS_EXPERT = 0.60, 0.20, 0.10
NEW_READER = 20
INDEX_SECONDS = 600   # how long the list of open species with facts is kept
ADJACENCY_SECONDS = 86400   # 24h TTL for cached KG adjacency graph (also kept process-local per worker)
MAX_MAKE_ATTEMPTS = 16      # cap total _make() attempts per next_question() call
SEEN_FALSE_RECENT = 200     # extract seen_false only from the player's latest reading rows
TRIES = 6             # taxa looked at for one statement before giving up
LOOK_AT = 12          # facts of one taxon whose sources are looked up, a few at a time
AT_A_TIME = 4
CITED = 1500          # facts of one source looked at: a large work backs thousands
NEARBY = 400          # names read from one source, or from other species, to make a statement up from
SISTERS = 80          # species of the same genus looked at
ANYWHERE = 30         # other open species looked at when those do not give enough
OTHER_SUBJECTS_CAP = 40   # max distinct other species truth-checked per card for cross-species distractors
ADJACENCY_TARGET_CAP = 80   # max distinct targets stored per (section, neighborhood group) in cached KG adjacency
ADJACENCY_SECTION_CAP = 200 # max distinct targets stored per section fallback pool in cached KG adjacency
ADJACENCY_SPECIES_CAP = 120 # max species stored per genus/tribe/subfamily bucket in cached KG adjacency
POPULAR_POOL = 120    # recent WRONG_OPT answers scanned for popular wrong picks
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
# Natural-language predicate verb phrases used inside full-sentence multiple-choice options
PHRASES = {
    "has_host": "has host plant",
    "recorded_on_plant": "was recorded on plant",
    "occurs_in": "occurs in",
    "has_fungal_associate": "has associated fungus",
    "has_natural_enemy": "has natural enemy",
    "has_associated_organism": "has associated organism",
    "has_measurement": "has size",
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
        self.groups = tuple(groups)
        self.sections, self._sets = {}, {}
        stamps = cache.get_many([scores.RELEASE_SEEN, scores.FACTS_EDITED])
        if groups:
            stamp = "|".join([str(stamps.get(scores.RELEASE_SEEN)), str(stamps.get(scores.FACTS_EDITED)), *groups])
            key = "fact_game:index:v3:" + hashlib.sha1(stamp.encode()).hexdigest()[:20]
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
            return

        # No explicit KnowledgeOpenGroup rows: when readable KG release facts are loaded, treat all loaded
        # species with readable-source facts as eligible so Fact Check is immediately available after KG upload.
        if not KnowledgeFact.objects.filter(in_release=True, predicate__in=rules.PREDICATES).exists():
            return
        stamp = "|".join([str(stamps.get(scores.RELEASE_SEEN)), str(stamps.get(scores.FACTS_EDITED)), "__all__"])
        key = "fact_game:index:v3:" + hashlib.sha1(stamp.encode()).hexdigest()[:20]
        found = cache.get(key)
        if found is None:
            found = defaultdict(list)
            pairs = KnowledgeEvidence.objects.filter(
                _READABLE_URL_Q,
                supports=True,
                source__kind__in=rules.READABLE,
                fact__in_release=True,
                fact__predicate__in=rules.PREDICATES,
                fact__subject__startswith="species:",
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


def _target_group_key(section, grain, group, region, aspect):
    """Neighborhood bucket key for one target value in _Adjacency.target_groups."""
    if section == "places":
        if grain == "subdivision" and group:
            return f"subdivision:{group.casefold()}"
        if grain == "country" and region:
            return f"country:{region.casefold()}"
        return grain or ""
    if section == "size":
        return (aspect or "").casefold()
    return (group or "").casefold()


_ADJACENCY_LOCAL = (None, None)   # per-worker process-local ((cache_key, ver), payload) cache


class _Adjacency:
    """
    Compact cached KG adjacency index stored in both a per-worker process-local slot and Django's Redis cache
    (24h TTL, single-flight build lock + stale-while-revalidate fallback, keyed on open groups + release/edit stamps)
    for fast, similarity-grounded 3-element (Taxon, Relationship, Target) distractor generation:
      - Taxon neighborhood: species_to_group (genus, tribe, subfamily), genus_to_species (sister species),
        tribe_to_species (nearby tribe species), higher_to_daughters (daughter species for higher-taxon facts).
      - Target neighborhood: target_groups[(section, group_key)] (plants by botanical family, fungi by family,
        enemies by organism group, countries by continent, subdivisions by country, sizes by aspect) plus
        targets_by_section[section] for cross-section relationship swaps.
    """

    def __init__(self, index=None):
        global _ADJACENCY_LOCAL
        groups = index.groups if index is not None else tuple(sorted(KnowledgeOpenGroup.objects.values_list("pk", flat=True)))
        self.species_names = {}
        self.species_to_group = {}
        self.genus_to_species = {}
        self.tribe_to_species = {}
        self.higher_to_daughters = {}
        self.target_groups = {}
        self.targets_by_section = {}
        self.from_cache = False
        self.from_local = False
        has_open_or_loaded = bool(groups) or (
            bool(index)
            if index is not None
            else KnowledgeFact.objects.filter(in_release=True, predicate__in=rules.PREDICATES).exists()
        )
        if not has_open_or_loaded:
            return
        group_keys = groups if groups else ("__all__",)
        stamps = cache.get_many([scores.RELEASE_SEEN, scores.FACTS_EDITED])
        stamp = "|".join([
            str(stamps.get(scores.RELEASE_SEEN)),
            str(stamps.get(scores.FACTS_EDITED)),
            *group_keys,
        ])
        key = "fact_game:adjacency:v3:" + hashlib.sha1(stamp.encode()).hexdigest()[:20]
        ver_key = key + ":v"
        lock_key = key + ":lock"
        stale_key = "fact_game:adjacency:stale:v3:" + hashlib.sha1("|".join(group_keys).encode()).hexdigest()[:20]

        ver = cache.get(ver_key)
        local_tag, local_payload = _ADJACENCY_LOCAL
        if ver is not None and local_tag == (key, ver) and local_payload is not None:
            self._load(local_payload)
            self.from_cache = True
            self.from_local = True
            return

        if ver is not None:
            cached = cache.get(key)
            if cached is not None:
                _ADJACENCY_LOCAL = ((key, ver), cached)
                self._load(cached)
                self.from_cache = True
                return

        # Cold miss: single-flight lock + stale-while-revalidate fallback to prevent stampedes
        got_lock = cache.add(lock_key, 1, 60)
        if not got_lock:
            stale = cache.get(stale_key)
            if stale is not None:
                self._load(stale)
                self.from_cache = True
                return

        try:
            payload = self._build()
            new_ver = timezone.now().isoformat()
            cache.set(key, payload, ADJACENCY_SECONDS)
            cache.set(stale_key, payload, ADJACENCY_SECONDS)
            cache.set(ver_key, new_ver, ADJACENCY_SECONDS)
            cache.set(scores.ADJACENCY_WARM, 1, ADJACENCY_SECONDS)
            _ADJACENCY_LOCAL = ((key, new_ver), payload)
            self._load(payload)
        finally:
            if got_lock:
                cache.delete(lock_key)

    def _load(self, payload):
        self.species_names = payload["species_names"]
        self.species_to_group = payload["species_to_group"]
        self.genus_to_species = payload["genus_to_species"]
        self.tribe_to_species = payload["tribe_to_species"]
        self.higher_to_daughters = payload["higher_to_daughters"]
        self.target_groups = payload["target_groups"]
        self.targets_by_section = payload["targets_by_section"]

    @staticmethod
    def _build():
        # 1. Taxon neighborhood map (1 lightweight query)
        species_names = {}
        species_to_group = {}
        genus_to_species = defaultdict(list)
        tribe_to_species = defaultdict(list)
        higher_to_daughters = defaultdict(list)
        for sid, sci, genus, tribe, subfamily in (
            Taxon.objects.exclude(valid_species_id="")
            .exclude(scientific_name="")
            .values_list("valid_species_id", "scientific_name", "genus", "tribe", "subfamily")
        ):
            subj = f"species:{sid}"
            if subj in species_names:
                continue
            g = (genus or "").strip()
            tr = (tribe or "").strip()
            sf = (subfamily or "").strip()
            species_names[subj] = sci
            species_to_group[subj] = (g, tr, sf)
            if g:
                gk = g.casefold()
                if len(genus_to_species[gk]) < ADJACENCY_SPECIES_CAP:
                    genus_to_species[gk].append(subj)
                hk = f"genus:{gk}"
                if len(higher_to_daughters[hk]) < ADJACENCY_SPECIES_CAP:
                    higher_to_daughters[hk].append(subj)
            if tr:
                tk = tr.casefold()
                if len(tribe_to_species[tk]) < ADJACENCY_SPECIES_CAP:
                    tribe_to_species[tk].append(subj)
                hk = f"tribe:{tk}"
                if len(higher_to_daughters[hk]) < ADJACENCY_SPECIES_CAP:
                    higher_to_daughters[hk].append(subj)
            if sf:
                hk = f"subfamily:{sf.casefold()}"
                if len(higher_to_daughters[hk]) < ADJACENCY_SPECIES_CAP:
                    higher_to_daughters[hk].append(subj)

        # 2. Target neighborhood map (1 distinct values_list query across release facts)
        target_groups = defaultdict(list)
        ungrouped = defaultdict(list)
        seen_group = defaultdict(set)
        seen_ungrouped = defaultdict(set)
        for sec, pred, lbl, tgt, grp, reg, asp, sex in (
            KnowledgeFact.objects.filter(
                in_release=True,
                section__in=rules.SECTIONS,
                predicate__in=rules.PREDICATES,
            )
            .values_list("section", "predicate", "label", "target", "group", "region", "aspect", "sex")
            .distinct()
        ):
            g_val = rules.grain(sec, lbl, tgt, asp)
            if not g_val:
                continue
            dedup_key = _option_key("", sec, lbl, tgt, grp, asp)
            entry = (pred, lbl, tgt, grp, reg, asp, sex, g_val)
            gkey = _target_group_key(sec, g_val, grp, reg, asp)
            if gkey:
                bkey = (sec, gkey)
                if dedup_key not in seen_group[bkey] and len(target_groups[bkey]) < ADJACENCY_TARGET_CAP:
                    seen_group[bkey].add(dedup_key)
                    target_groups[bkey].append(entry)
            elif dedup_key not in seen_ungrouped[sec] and len(ungrouped[sec]) < ADJACENCY_TARGET_CAP:
                seen_ungrouped[sec].add(dedup_key)
                ungrouped[sec].append(entry)

        # Build diverse per-section pools by round-robin across target neighborhood buckets
        targets_by_section = {}
        for sec in rules.SECTIONS:
            buckets = [list(entries) for (b_sec, _gkey), entries in sorted(target_groups.items()) if b_sec == sec]
            if ungrouped.get(sec):
                buckets.append(list(ungrouped[sec]))
            merged, seen_sec = [], set()
            idx = 0
            while len(merged) < ADJACENCY_SECTION_CAP and buckets:
                next_buckets = []
                for bucket in buckets:
                    if idx < len(bucket):
                        entry = bucket[idx]
                        ek = _option_key("", sec, entry[1], entry[2], entry[3], entry[5])
                        if ek not in seen_sec:
                            seen_sec.add(ek)
                            merged.append(entry)
                            if len(merged) >= ADJACENCY_SECTION_CAP:
                                break
                        if idx + 1 < len(bucket):
                            next_buckets.append(bucket)
                if len(merged) >= ADJACENCY_SECTION_CAP:
                    break
                buckets = next_buckets
                idx += 1
            if merged:
                targets_by_section[sec] = tuple(merged)

        return {
            "species_names": species_names,
            "species_to_group": species_to_group,
            "genus_to_species": {k: tuple(v) for k, v in genus_to_species.items()},
            "tribe_to_species": {k: tuple(v) for k, v in tribe_to_species.items()},
            "higher_to_daughters": {k: tuple(v) for k, v in higher_to_daughters.items()},
            "target_groups": {k: tuple(v) for k, v in target_groups.items()},
            "targets_by_section": targets_by_section,
        }

    def daughters(self, subject):
        """Daughter species subjects when ``subject`` is a higher taxon (genus/tribe/subfamily)."""
        return list(self.higher_to_daughters.get((subject or "").casefold(), ()))

    def related_species(self, subject, fallback_genus=""):
        """Return (daughters, same_genus, same_tribe) lists of closely related species subjects."""
        rank, _, _ident = (subject or "").partition(":")
        if rank in ("genus", "tribe", "subfamily"):
            return self.daughters(subject), [], []
        g, tr, _sf = self.species_to_group.get(subject, (fallback_genus, "", ""))
        g = g or fallback_genus
        same_genus = [s for s in self.genus_to_species.get(g.casefold(), ()) if s != subject] if g else []
        seen = {subject, *same_genus}
        same_tribe = [s for s in self.tribe_to_species.get(tr.casefold(), ()) if s not in seen] if tr else []
        return [], same_genus, same_tribe

    def near_targets(self, section, grain, group, region, aspect):
        """Targets sharing the same neighborhood bucket (family, organism group, continent, country, or aspect)."""
        gkey = _target_group_key(section, grain, group, region, aspect)
        return self.target_groups.get((section, gkey), ()) if gkey else ()

    def section_targets(self, section):
        """Distinct targets across the KG for ``section``."""
        return self.targets_by_section.get(section, ())


def available():
    """Whether there is anything to ask: a release, an open group, and facts about its species."""
    from . import taxonomy_cache

    avail_ver = taxonomy_cache.get_fact_avail_version()
    stamps = cache.get_many([scores.RELEASE_SEEN, scores.FACTS_EDITED])
    fast_key = (
        f"fact_game:available:v2:{avail_ver}:"
        f"{stamps.get(scores.RELEASE_SEEN)}:{stamps.get(scores.FACTS_EDITED)}"
    )
    fast_cached = cache.get(fast_key)
    if fast_cached is not None:
        return bool(fast_cached)

    groups = sorted(KnowledgeOpenGroup.objects.values_list("pk", flat=True))
    if groups:
        stamp = "|".join([str(stamps.get(scores.RELEASE_SEEN)), str(stamps.get(scores.FACTS_EDITED)), *groups])
        digest = hashlib.sha1(stamp.encode()).hexdigest()[:20]
        idx = cache.get("fact_game:index:v3:" + digest)
        if idx is not None:
            ok = bool(idx)
            cache.set(fast_key, ok, INDEX_SECONDS)
            return ok
        avail_key = "fact_game:available:v1:" + digest
        cached = cache.get(avail_key)
        if cached is not None:
            ok = bool(cached)
            cache.set(fast_key, ok, INDEX_SECONDS)
            return ok
        open_subjects = _open_species(groups)
        ok = bool(open_subjects) and KnowledgeEvidence.objects.filter(
            _READABLE_URL_Q,
            supports=True,
            source__kind__in=rules.READABLE,
            fact__in_release=True,
            fact__predicate__in=rules.PREDICATES,
            fact__section__in=rules.SECTIONS,
            fact__subject__in=open_subjects,
        ).exists()
        if ok:
            cache.set(avail_key, True, INDEX_SECONDS)
        cache.set(fast_key, bool(ok), INDEX_SECONDS)
        return ok
    if not KnowledgeFact.objects.filter(in_release=True, predicate__in=rules.PREDICATES).exists():
        cache.set(fast_key, False, INDEX_SECONDS)
        return False
    stamp = "|".join([str(stamps.get(scores.RELEASE_SEEN)), str(stamps.get(scores.FACTS_EDITED)), "__all__"])
    digest = hashlib.sha1(stamp.encode()).hexdigest()[:20]
    idx = cache.get("fact_game:index:v3:" + digest)
    if idx is not None:
        ok = bool(idx)
        cache.set(fast_key, ok, INDEX_SECONDS)
        return ok
    avail_key = "fact_game:available:v1:" + digest
    cached = cache.get(avail_key)
    if cached is not None:
        ok = bool(cached)
        cache.set(fast_key, ok, INDEX_SECONDS)
        return ok
    ok = KnowledgeEvidence.objects.filter(
        _READABLE_URL_Q,
        supports=True,
        source__kind__in=rules.READABLE,
        fact__in_release=True,
        fact__predicate__in=rules.PREDICATES,
        fact__section__in=rules.SECTIONS,
        fact__subject__startswith="species:",
    ).exists()
    if ok:
        cache.set(avail_key, True, INDEX_SECONDS)
    cache.set(fast_key, bool(ok), INDEX_SECONDS)
    return ok


# --- option formatting & canonical identity --------------------------------------------------------------------------------

def _relation_phrase(section, predicate, aspect=""):
    """Verb phrase connecting beetle species to value in a full-sentence Fact Check option."""
    if section == "size":
        return f"has {aspect.lower()}" if aspect else "has size"
    return PHRASES.get(predicate, SAYS.get(predicate, "has fact").lower())


def _option_display(opt, fallback_species="", fallback_section="", fallback_predicate="", fallback_aspect="", fallback_sex=""):
    """Structured, XSS-safe display parts for one full-sentence option (never leaks truth/internal fields)."""
    species = opt.get("species") or fallback_species
    section = opt.get("section") or fallback_section
    predicate = opt.get("predicate") or fallback_predicate
    aspect = (opt.get("aspect") if "aspect" in opt else fallback_aspect) or ""
    sex = (opt.get("sex") if "sex" in opt else fallback_sex) or ""
    value = opt.get("text", "")
    italic = section not in ("places", "size")
    return {
        "species": species,
        "sex": sex if section == "size" else "",
        "relation": _relation_phrase(section, predicate, aspect),
        "value": value,
        "italic": italic,
    }


def _sentence(opt, fallback_species="", fallback_section="", fallback_predicate="", fallback_aspect="", fallback_sex=""):
    """Plain-text full fact sentence (e.g. 'Ips pini has host plant Pinus strobus')."""
    d = _option_display(opt, fallback_species, fallback_section, fallback_predicate, fallback_aspect, fallback_sex)
    sex_part = f" ({d['sex']})" if d["sex"] else ""
    return f"{d['species']}{sex_part} {d['relation']} {d['value']}".strip()


def _option_key(subject, section, label, target="", group="", aspect=""):
    """Canonical identity of a fact claim across sources and formatting variations."""
    keys = rules.name_keys(section, label, target, group)
    first = keys[0] if keys else str(label or "").casefold()
    return f"{subject}\x1f{section}\x1f{aspect if section == 'size' else ''}\x1f{first}"


# --- what one player was asked ---------------------------------------------------------------------------------------------

class _Asked:
    def __init__(self, player, extra_closed=None):
        self.player = player
        base_qs = FactGameAnswer.objects.filter(player=player)
        # Narrow scalar query (never loads historical `shown` JSONB across all past rows)
        rows = list(
            base_qs.order_by("pk").values_list(
                "pk", "question", "fact_id", "source_id", "subject", "section",
                "choice", "proof", "round", "source_shown", "answered_at", "created_at",
            )
        )
        # Only inspect `shown` on unanswered reading rows (0-2 rows): discard stale pre-MCQ legacy rows
        # lacking options while keeping intentional style="verify" fallback cards and recall rows intact.
        pending_reading_pks = [row[0] for row in rows if not row[6] and row[9]]
        if pending_reading_pks:
            stale_set = {
                pk
                for pk, shown in FactGameAnswer.objects.filter(pk__in=pending_reading_pks, choice="").values_list("pk", "shown")
                if not (shown or {}).get("options") and (shown or {}).get("style") != "verify"
            }
            if stale_set:
                FactGameAnswer.objects.filter(pk__in=stale_set, choice="").delete()
                rows = [row for row in rows if row[0] not in stale_set]

        self.pending = [(row[0], row[5]) for row in rows if not row[6]]
        self.questions = {row[1] for row in rows}
        self.facts = {row[2] for row in rows if row[2]}                           # never the same fact twice

        # DB-persisted skip deferral: sources and rows skipped or marked inaccessible, ordered oldest-skipped first
        skip_times = {}
        skipped_row_entries = []
        for pk, _q, _fid, src, subj, sec, choice, _proof, _rnd, src_shown, ans_at, cr_at in rows:
            if choice in (Choice.SKIP, Choice.NO_ACCESS):
                when = ans_at or cr_at
                if src:
                    prev = skip_times.get(src)
                    if prev is None or (when, pk) > prev:
                        skip_times[src] = (when, pk)
                if src_shown:
                    skipped_row_entries.append((when, pk, sec, subj, src))

        self.skipped_sources = [src for src, _ in sorted(skip_times.items(), key=lambda kv: kv[1])]
        self.skipped_rows = [(pk, sec, subj, src) for _, pk, sec, subj, src in sorted(skipped_row_entries)]
        self.closed = set(self.skipped_sources)
        if extra_closed:
            self.closed.update(extra_closed)

        # Extract seen_false ONLY from the most recent SEEN_FALSE_RECENT (200) reading rows
        self.seen_false = set()
        if rows:
            for subj, sec, kind, shown in (
                base_qs.filter(source_shown=True)
                .order_by("-pk")
                .values_list("subject", "section", "kind", "shown")[:SEEN_FALSE_RECENT]
            ):
                shown = shown or {}
                opts = shown.get("options")
                if isinstance(opts, list) and opts:
                    cand_idx = shown.get("candidate_index")
                    for i, opt in enumerate(opts):
                        if isinstance(opt, dict) and (cand_idx is None or i != cand_idx):
                            o_subj = opt.get("subject") or subj
                            o_sec = opt.get("section") or sec
                            o_asp = opt.get("aspect") if "aspect" in opt else shown.get("aspect", "")
                            self.seen_false.add(_option_key(o_subj, o_sec, opt.get("label", ""), opt.get("target", ""),
                                                            opt.get("group", ""), o_asp))
                elif kind == MADE and isinstance(shown.get("statement"), dict):
                    st = shown["statement"]
                    self.seen_false.add(_option_key(st.get("subject") or subj, st.get("section") or sec,
                                                    st.get("label", ""), st.get("target", ""), st.get("group", ""),
                                                    st.get("aspect") if "aspect" in st else shown.get("aspect", "")))

        checks = [row[7] for row in rows if row[7] is not None]
        last, share, grace = scores.guard()
        self.checks, self.reliable = len(checks), rules.reliable(checks[-last:], grace, share)
        self.checks_right = sum(1 for c in checks if c)
        self.accuracy = (self.checks_right / self.checks) if self.checks else None
        self.proven = bool(
            FactGameReader.objects.filter(pk=player.pk, proven=True).exists()
            or PlayerFactSkill.objects.filter(player=player, proven=True).exists()
        )
        cutoff = timezone.now() - timedelta(days=recall_delay_days())
        recalled_q = {row[1] for row in rows if row[8] >= 2}
        self.has_due_recall = any(
            row[8] == 1 and row[9] and row[6] in SETTLING_CHOICES and row[10] is not None
            and row[10] <= cutoff and row[1] not in recalled_q
            for row in rows
        )


# --- one taxon's facts -----------------------------------------------------------------------------------------------------

def _base(fact):
    """How sure the release and the editors are of a fact, before anybody read the source."""
    if fact.by_people or fact.corrected_at or fact.validated:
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
    """One species or higher taxon: the facts that can be asked about it, and every name that a made-up statement
    must never use. That is any name a fact of this taxon ever had: in the release or corrected by an editor, shown
    or removed, with any relation ("not a host" too)."""

    def __init__(self, subject, adj=None):
        self.subject, self._named = subject, None
        rank, _, ident = subject.partition(":")
        if rank == "species":
            if adj is not None and subject in adj.species_names:
                self.name = adj.species_names[subject]
                self.genus, self.tribe, self.subfamily = adj.species_to_group.get(subject, ("", "", ""))
            else:
                taxon = (
                    Taxon.objects.filter(valid_species_id=ident)
                    .values("scientific_name", "genus", "tribe", "subfamily")
                    .first()
                    or {}
                )
                self.name = taxon.get("scientific_name") or ""
                self.genus = taxon.get("genus") or ""
                self.tribe = taxon.get("tribe") or ""
                self.subfamily = taxon.get("subfamily") or ""
        else:
            self.name = ident
            self.genus = ident if rank == "genus" else ""
            self.tribe = ident if rank == "tribe" else ""
            self.subfamily = ident if rank == "subfamily" else ""
        self.taken, self.genera, self.genus_only, self.countries, self.exact_countries, self.words = set(), set(), set(), set(), set(), set()
        self.sizes = defaultdict(list)
        every = list(KnowledgeFact.objects.filter(subject=subject, section__in=rules.SECTIONS))
        for fact in every:
            self._record(fact)   # what the release says...
        self.facts = put_on([fact for fact in every if fact.in_release], subject=subject)
        for fact in self.facts:
            self._record(fact)   # ...and what editors made of it
        # For higher taxa, also record daughter species' facts into forbidden distractor sets so we never claim
        # a daughter species' host/place/trait is false for the parent genus/tribe/subfamily.
        if rank in ("genus", "tribe", "subfamily") and adj is not None:
            daughters = adj.daughters(subject)
            if daughters:
                d_every = list(KnowledgeFact.objects.filter(subject__in=daughters, section__in=rules.SECTIONS))
                for fact in d_every:
                    self._record(fact)
                for fact in put_on([fact for fact in d_every if fact.in_release], subject__in=daughters):
                    self._record(fact)

    def _record(self, fact):
        self.taken.update(rules.name_keys(fact.section, fact.label, fact.target, fact.group))
        if fact.section == "places":
            if fact.target.startswith("subdivision:") and fact.group:
                self.countries.add(fact.group.casefold())         # a state says its country too
            elif fact.target.startswith("country:") and fact.label:
                self.exact_countries.add(fact.label.casefold())   # a country covers its subdivisions too
        elif fact.section == "size":
            if fact.aspect and rules.mm(fact.label) is not None:
                self.sizes[fact.aspect].append(fact.label)
        else:
            name = rules.scientific(fact.label) if fact.target.startswith("gbif:") else ""
            if name:
                parts = name.split()
                self.genera.add(parts[0].casefold())   # a species says its genus too
                if len(parts) == 1:
                    self.genus_only.add(parts[0].casefold())   # a genus-only record covers its species too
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
        """An editor's accepted update made this fact what it is, validated it, or gave it this source: it is validated."""
        if fact.by_people or fact.corrected_at or fact.validated or evidence.edit_id:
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

    def fits(self, section, grain, label, aspect="", group=""):
        """Whether a name no fact of this species has is far enough from those it has."""
        if section == "places":
            if grain == "country":
                return label.casefold() not in self.countries
            if grain == "subdivision":
                return not (group and group.casefold() in self.exact_countries)
            return True
        if section == "size":
            return _apart(label, self.sizes.get(aspect, ())) if aspect else True
        words = rules.scientific(label).casefold().split()
        return (
            bool(words)
            and not self.words.intersection(words)
            and (grain != "genus" or words[0] not in self.genera)
            and (grain != "species" or words[0] not in self.genus_only)
        )


class _SubjectFacts:
    """Batch truth-checker for multiple other beetle species (2 queries total): guarantees cross-species and
    same-source distractors never emit a fact already recorded in the KG or live editor updates."""

    def __init__(self, subjects, sections):
        self.taken = defaultdict(set)
        self.genera = defaultdict(set)
        self.genus_only = defaultdict(set)
        self.countries = defaultdict(set)
        self.exact_countries = defaultdict(set)
        self.words = defaultdict(set)
        self.sizes = defaultdict(lambda: defaultdict(list))
        subjects = sorted(set(subjects))
        sections = sorted(set(sections))
        if not subjects or not sections:
            return
        every = list(KnowledgeFact.objects.filter(subject__in=subjects, section__in=sections))
        for fact in every:
            self._record(fact)
        live = put_on([fact for fact in every if fact.in_release], subject__in=subjects)
        for fact in live:
            self._record(fact)

    def _record(self, fact):
        subj = fact.subject
        self.taken[subj].update(rules.name_keys(fact.section, fact.label, fact.target, fact.group))
        if fact.section == "places":
            if fact.target.startswith("subdivision:") and fact.group:
                self.countries[subj].add(fact.group.casefold())
            elif fact.target.startswith("country:") and fact.label:
                self.exact_countries[subj].add(fact.label.casefold())
        elif fact.section == "size":
            if fact.aspect and rules.mm(fact.label) is not None:
                self.sizes[subj][fact.aspect].append(fact.label)
        else:
            name = rules.scientific(fact.label) if fact.target.startswith("gbif:") else ""
            if name:
                parts = name.split()
                self.genera[subj].add(parts[0].casefold())
                if len(parts) == 1:
                    self.genus_only[subj].add(parts[0].casefold())
            else:
                self.words[subj].update(word.strip(".,;:()[]").casefold() for word in fact.label.split())

    def is_false(self, subject, section, grain, label, target, group, aspect=""):
        """True only when (subject, section, label) is definitely NOT recorded in the KG for this species."""
        keys = set(rules.name_keys(section, label, target, group))
        if keys & self.taken[subject]:
            return False
        if section == "places":
            if grain == "country":
                return label.casefold() not in self.countries[subject]
            if grain == "subdivision":
                return not (group and group.casefold() in self.exact_countries[subject])
            return True
        if section == "size":
            return _apart(label, self.sizes[subject].get(aspect, ())) if aspect else True
        words = rules.scientific(label).casefold().split()
        return (
            bool(words)
            and not self.words[subject].intersection(words)
            and (grain != "genus" or words[0] not in self.genera[subject])
            and (grain != "species" or words[0] not in self.genus_only[subject])
        )


# --- made-up statements ----------------------------------------------------------------------------------------------------

def _near(section, grain, like, label, group, region):
    """A made-up name that is harder to rule out without reading: a state of the same country, a country of the same
    continent, a plant of the same family, a size not far off."""
    if section == "places":
        return group == like.group if grain == "subdivision" else region == like.region
    if section == "size":
        like_mm, cand_mm = rules.mm(like.label), rules.mm(label)
        return like_mm is not None and cand_mm is not None and like_mm / 2 <= cand_mm <= like_mm * 2
    return bool(group) and group == like.group


def _apart(label, others):
    """Sizes far enough from each other to be told apart in a text (positive, non-overlapping spans, >=10% apart)."""
    lo, hi = rules.span(label)
    size = rules.mm(label)
    if lo is None or size is None or lo <= 0 or hi <= 0:
        return False
    for other in others:
        o_lo, o_hi = rules.span(other)
        o_size = rules.mm(other)
        if o_lo is None or o_size is None:
            continue
        if lo <= o_hi and o_lo <= hi:
            return False
        if abs(size - o_size) < 0.1 * max(size, o_size):
            return False
    return True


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
                if rules.grain(section, label, target, aspect) == grain and not keys & page.taken and page.fits(section, grain, label, aspect, group):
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
            if rules.grain(section, label, target, aspect) != grain or keys & page.taken or not page.fits(section, grain, label, aspect, group):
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


def _build_option(subject, species_name, section, predicate, label, target="", group="", aspect="", sex="", gen=""):
    """Full-sentence option dict stored in FactGameAnswer.shown['options']."""
    grain = rules.grain(section, label, target, aspect)
    base = _option(section, grain, label, target, group)
    opt = {
        **base,
        "subject": subject,
        "species": species_name,
        "section": section,
        "predicate": predicate,
        "aspect": aspect if section == "size" else "",
        "sex": sex if section == "size" else "",
    }
    if gen:
        opt["gen"] = gen
    opt["sentence"] = _sentence(opt)
    return opt


def _sample_ring(items, cap):
    """Return up to ``cap`` items without mutating the source sequence."""
    if len(items) <= cap:
        return list(items)
    return random.sample(items, cap)


def _build_distractors(
    page, like, source_id, n, index, asked=None, level=None, cand_key="",
    allowed_sections=None, focus="", group_subjects=None, is_made=False, adj=None,
):
    """
    Build up to ``n`` similarity-grounded 3-element (Taxon, Relationship, Target) false fact options (distractors)
    verified NOT to exist in the KG, using the cached KG adjacency index across five generators:
      1. same_species: closely related target swap (same family, organism group, continent, country, or size aspect).
      2. same_partner: related or daughter taxon swap (sister species in same genus/tribe, or daughter species for
         facts on higher taxa).
      3. diff_section: relationship + target swap (same beetle taxon, different unlocked section when no explicit
         topic focus is active).
      4. same_source_cross: cross-paired species/value both cited by the same source_id.
      5. popular_wrong: false facts other players previously picked (Choice.WRONG_OPT), re-verified live against KG.

    For 4-option MCQ cards (``n == 3`` for REAL/KNOWN or ``is_made=True`` for MADE), uses symmetric marginal-frequency
    card templates (2x2 Taxon x Target, 2x2 Section, 4x Same-Species, or 4x Same-Partner) around either the candidate
    fact (REAL/KNOWN) or a false decoy anchor (MADE), eliminating modal-tuple anti-cheat solves while keeping REAL,
    KNOWN, and MADE cards statistically indistinguishable.

    Enforces zero repeats of false facts previously shown to this player (asked.seen_false), falling back to
    previously seen false facts ONLY if the entire unseen distractor pool across all generators is exhausted.
    """
    section = like.section
    grain = rules.grain(section, like.label, like.target, like.aspect)
    if not grain:
        return []
    if adj is None:
        adj = _Adjacency(index)
    seen_false = asked.seen_false if asked is not None else set()
    eff_level = 1 if level is None else level
    allowed_set = set(allowed_sections) if allowed_sections else set(rules.SECTIONS)
    if focus and focus in rules.SECTIONS:
        allowed_set = {focus}
    open_set = {subj for sec_subjects in index.sections.values() for subj in sec_subjects}

    def _allowed_subject(subj):
        return subj != page.subject and (group_subjects is None or subj in group_subjects)

    def _prefer_open(items):
        return [s for s in items if s in open_set] + [s for s in items if s not in open_set]

    parts = ("subject", "section", "predicate", "label", "target", "group", "region", "aspect", "sex")
    # 1. Facts cited by the SAME source_id (feeds same_species, diff_section, same_partner, and same_source_cross)
    source_rows = list(
        KnowledgeFact.objects.filter(
            in_release=True,
            predicate__in=rules.PREDICATES,
            evidence__source=source_id,
            evidence__supports=True,
        ).values_list(*parts).distinct()[:NEARBY]
    )
    source_subjects = {r[0] for r in source_rows if _allowed_subject(r[0])}

    # 2. Taxon neighborhood from cached KG adjacency (0 DB queries on warm cache)
    daughters, same_genus, same_tribe = adj.related_species(page.subject, fallback_genus=page.genus)
    if not daughters and not same_genus and page.genus and not adj.species_names:
        for sid, sci in Taxon.objects.filter(genus=page.genus).values_list("valid_species_id", "scientific_name")[:SISTERS]:
            subj = f"species:{sid}" if sid else ""
            if subj and subj != page.subject and sci:
                same_genus.append(subj)
    if group_subjects is not None:
        daughters = [s for s in daughters if s in group_subjects]
        same_genus = [s for s in same_genus if s in group_subjects]
        same_tribe = [s for s in same_tribe if s in group_subjects]
    daughters = _prefer_open(daughters)
    same_genus = _prefer_open(same_genus)
    same_tribe = _prefer_open(same_tribe)
    daughter_set = set(daughters)
    same_genus_set = set(same_genus)
    same_tribe_set = set(same_tribe)
    related_set = daughter_set | same_genus_set | same_tribe_set

    # 3. Sample of distant open species across sections (in-memory from cached index)
    open_pool = []
    seen_open = {page.subject} | related_set
    for sec_subjects in index.sections.values():
        for subj in sec_subjects:
            if subj not in seen_open and (group_subjects is None or subj in group_subjects):
                seen_open.add(subj)
                open_pool.append(subj)
    open_sample = _sample_ring(open_pool, ANYWHERE) if open_pool else []

    # 4. Facts of daughter + sister/tribe species (1 targeted indexed query; feeds ecologically near diff_section/same_species)
    related_fetch = list(dict.fromkeys([
        *_sample_ring(daughters, 20),
        *_sample_ring(same_genus, 20),
        *_sample_ring(same_tribe, 15),
    ]))
    other_facts_rows = (
        list(
            KnowledgeFact.objects.filter(
                subject__in=related_fetch,
                in_release=True,
                predicate__in=rules.PREDICATES,
            ).values_list(*parts)[:NEARBY]
        )
        if related_fetch
        else []
    )

    # 5. Popular wrong picks from other players (1 query)
    pop_q = Q(subject=page.subject, section=section)
    if cand_key:
        pop_q = Q(question=cand_key) | pop_q
    popular_rows = list(
        FactGameAnswer.objects.filter(pop_q, choice=Choice.WRONG_OPT, source_shown=True)
        .order_by("-pk")
        .values_list("shown", "subject", "section", "predicate")[:POPULAR_POOL]
    )
    pop_counts = Counter()
    pop_sample = {}
    for p_shown, p_subj, p_sec, p_pred in popular_rows:
        p_shown = p_shown or {}
        p_idx = p_shown.get("picked_index")
        p_opts = p_shown.get("options") or []
        if not (isinstance(p_idx, int) and 0 <= p_idx < len(p_opts) and isinstance(p_opts[p_idx], dict)):
            continue
        raw = p_opts[p_idx]
        o_subj = raw.get("subject") or p_subj
        o_sec = raw.get("section") or p_sec
        o_pred = raw.get("predicate") or p_pred
        o_lbl = raw.get("label", "")
        o_tgt = raw.get("target", "")
        o_grp = raw.get("group", "")
        o_asp = raw.get("aspect") if "aspect" in raw else p_shown.get("aspect", "")
        o_sex = raw.get("sex") if "sex" in raw else p_shown.get("sex", "")
        if o_sec not in allowed_set or o_pred not in rules.PREDICATES or not o_lbl:
            continue
        if o_subj != page.subject and not _allowed_subject(o_subj):
            continue
        if not rules.grain(o_sec, o_lbl, o_tgt, o_asp):
            continue
        pkey = _option_key(o_subj, o_sec, o_lbl, o_tgt, o_grp, o_asp)
        pop_counts[pkey] += 1
        if pkey not in pop_sample:
            pop_sample[pkey] = (o_subj, raw.get("species") or p_shown.get("name", ""), o_sec, o_pred, o_lbl, o_tgt, o_grp, o_asp, o_sex)

    # Collect other beetle species to truth-check in one batch (preferring open-group + taxonomic rings)
    pop_other_subjects = [item[0] for item in pop_sample.values() if _allowed_subject(item[0])]
    cand_other_subjects = list(dict.fromkeys([
        *pop_other_subjects,
        *_sample_ring(daughters, 10),
        *_sample_ring(same_genus, 10),
        *_prefer_open(sorted(source_subjects))[:10],
        *_sample_ring(same_tribe, 8),
        *open_sample[:10],
    ]))[:OTHER_SUBJECTS_CAP]

    # Resolve scientific names from cached adjacency (0 DB queries on warm cache)
    species_names = {s: adj.species_names[s] for s in cand_other_subjects if s in adj.species_names}
    missing_ids = [s.partition(":")[2] for s in cand_other_subjects if s not in species_names and s.startswith("species:")]
    if missing_ids:
        for sid, sci in Taxon.objects.filter(valid_species_id__in=missing_ids).values_list("valid_species_id", "scientific_name"):
            if sid and sci:
                species_names[f"species:{sid}"] = sci
    cand_other_subjects = [s for s in cand_other_subjects if s in species_names and species_names[s] != page.name]

    # Batch truth-check for candidate other species (2 queries total)
    needed_sections = {section}
    for r in source_rows:
        if r[1] in allowed_set:
            needed_sections.add(r[1])
    for item in pop_sample.values():
        if item[2] in allowed_set:
            needed_sections.add(item[2])
    other_truth = _SubjectFacts(cand_other_subjects, needed_sections)

    def page_is_false(sec, g, lbl, tgt, grp, asp=""):
        keys = set(rules.name_keys(sec, lbl, tgt, grp))
        return not (keys & page.taken) and page.fits(sec, g, lbl, asp, grp)

    # Candidate pools: gen -> {"near": [...], "far": [...]} where each entry is (opt_dict, opt_key, priority)
    gens = ("same_species", "same_partner", "diff_section", "same_source_cross", "popular_wrong")
    unseen_pools = {g: {"near": [], "far": []} for g in gens}
    seen_pools = {g: {"near": [], "far": []} for g in gens}
    added_per_gen = {g: set() for g in gens}
    cand_opt_key = _option_key(page.subject, section, like.label, like.target, like.group, like.aspect if section == "size" else "")

    def register(gen, is_near, opt, priority=0):
        okey = _option_key(opt["subject"], opt["section"], opt["label"], opt["target"], opt["group"], opt["aspect"])
        if okey == cand_opt_key or okey in added_per_gen[gen]:
            return
        added_per_gen[gen].add(okey)
        bucket = "near" if is_near else "far"
        target_pool = seen_pools if okey in seen_false else unseen_pools
        target_pool[gen][bucket].append((opt, okey, priority))

    # --- Generator 1: same_species (Closely Related Target swap: keep taxon + relationship, swap target) ---
    def _try_same_species_target(lbl, tgt, grp, reg, asp, g_val, force_near=False, base_prio=0):
        if section == "size" and asp != like.aspect:
            return
        if g_val != grain:
            return
        if not page_is_false(section, grain, lbl, tgt, grp, asp):
            return
        opt = _build_option(
            page.subject, page.name, section, like.predicate, lbl, tgt, grp,
            like.aspect if section == "size" else "", like.sex if section == "size" else "",
            gen="same_species",
        )
        trait_near = _near(section, grain, like, lbl, grp, reg)
        is_near = bool(force_near) or trait_near
        prio = base_prio + (2 if trait_near else 0)
        register("same_species", is_near, opt, priority=prio)

    for subj, sec, _pred, lbl, tgt, grp, reg, asp, _sex in source_rows:
        if subj != page.subject and sec == section:
            _try_same_species_target(lbl, tgt, grp, reg, asp, rules.grain(sec, lbl, tgt, asp), force_near=True, base_prio=2)
    for _pred, lbl, tgt, grp, reg, asp, _sex, g_val in _sample_ring(
        adj.near_targets(section, grain, like.group, like.region, like.aspect), 40,
    ):
        _try_same_species_target(lbl, tgt, grp, reg, asp, g_val, force_near=False, base_prio=1)
    for subj, sec, _pred, lbl, tgt, grp, reg, asp, _sex in other_facts_rows:
        if subj != page.subject and sec == section:
            _try_same_species_target(
                lbl, tgt, grp, reg, asp, rules.grain(sec, lbl, tgt, asp),
                force_near=False, base_prio=1 if subj in related_set else 0,
            )
    for _pred, lbl, tgt, grp, reg, asp, _sex, g_val in _sample_ring(adj.section_targets(section), 48):
        _try_same_species_target(lbl, tgt, grp, reg, asp, g_val, force_near=False, base_prio=0)

    # --- Generator 2: same_partner (Related / Daughter Taxon swap: keep relationship + target, swap beetle taxon) ---
    for other_subj in cand_other_subjects:
        if not other_truth.is_false(other_subj, section, grain, like.label, like.target, like.group, like.aspect if section == "size" else ""):
            continue
        opt = _build_option(
            other_subj, species_names[other_subj], section, like.predicate, like.label, like.target,
            like.group, like.aspect if section == "size" else "", like.sex if section == "size" else "",
            gen="same_partner",
        )
        is_near = other_subj in related_set or other_subj in source_subjects
        tax_prio = 3 if other_subj in daughter_set else 2 if other_subj in same_genus_set else 1 if other_subj in same_tribe_set else 0
        prio = tax_prio + (2 if other_subj in source_subjects else 0) + (1 if other_subj in open_set else 0)
        register("same_partner", is_near, opt, priority=prio)

    # --- Generator 3: diff_section (Relationship + Target swap; suppressed when explicit topic focus is active) ---
    if not focus:
        for src_near, rows in ((True, source_rows), (False, other_facts_rows)):
            for subj, sec, pred, lbl, tgt, grp, _reg, asp, sex in rows:
                if subj == page.subject or sec == section or sec not in allowed_set:
                    continue
                g_other = rules.grain(sec, lbl, tgt, asp)
                if not g_other or not page_is_false(sec, g_other, lbl, tgt, grp, asp):
                    continue
                opt = _build_option(page.subject, page.name, sec, pred, lbl, tgt, grp, asp, sex, gen="diff_section")
                is_near = src_near or subj in related_set
                prio = 2 + (2 if src_near else 1 if subj in (daughter_set | same_genus_set) else 0)
                register("diff_section", is_near, opt, priority=prio)
        for sec in sorted(allowed_set):
            if sec == section:
                continue
            for pred, lbl, tgt, grp, _reg, asp, sex, g_other in _sample_ring(adj.section_targets(sec), 24):
                if not g_other or not page_is_false(sec, g_other, lbl, tgt, grp, asp):
                    continue
                opt = _build_option(page.subject, page.name, sec, pred, lbl, tgt, grp, asp, sex, gen="diff_section")
                register("diff_section", False, opt, priority=2)

    # --- Generator 4: same_source_cross (cross-paired species & value both cited by THIS source_id) ---
    other_src_subjects = [s for s in cand_other_subjects if s in source_subjects]
    if other_src_subjects and source_rows:
        src_fact_sample = list(source_rows)
        random.shuffle(src_fact_sample)
        for s2 in other_src_subjects[:12]:
            s2_name = species_names[s2]
            for s3, sec3, pred3, lbl3, tgt3, grp3, _reg3, asp3, sex3 in src_fact_sample[:30]:
                if s3 == s2 or sec3 not in allowed_set or (sec3 == section and lbl3 == like.label):
                    continue
                g3 = rules.grain(sec3, lbl3, tgt3, asp3)
                if not g3:
                    continue
                if not other_truth.is_false(s2, sec3, g3, lbl3, tgt3, grp3, asp3):
                    continue
                opt = _build_option(s2, s2_name, sec3, pred3, lbl3, tgt3, grp3, asp3, sex3, gen="same_source_cross")
                register("same_source_cross", True, opt, priority=2 if sec3 == section else 1)
    for s2, sec2, pred2, lbl2, tgt2, grp2, _reg2, asp2, sex2 in source_rows:
        if s2 == page.subject or sec2 not in allowed_set:
            continue
        g2 = rules.grain(sec2, lbl2, tgt2, asp2)
        if not g2 or not page_is_false(sec2, g2, lbl2, tgt2, grp2, asp2):
            continue
        opt = _build_option(page.subject, page.name, sec2, pred2, lbl2, tgt2, grp2, asp2, sex2, gen="same_source_cross")
        register("same_source_cross", True, opt, priority=2 if sec2 == section else 1)

    # --- Generator 5: popular_wrong (previously picked false options, re-verified against live KG) ---
    for pkey, count in pop_counts.most_common():
        o_subj, _o_sci, o_sec, o_pred, o_lbl, o_tgt, o_grp, o_asp, o_sex = pop_sample[pkey]
        g_pop = rules.grain(o_sec, o_lbl, o_tgt, o_asp)
        if not g_pop:
            continue
        if o_subj == page.subject:
            if not page_is_false(o_sec, g_pop, o_lbl, o_tgt, o_grp, o_asp):
                continue
            sci = page.name
        elif o_subj in species_names:
            if not other_truth.is_false(o_subj, o_sec, g_pop, o_lbl, o_tgt, o_grp, o_asp):
                continue
            sci = species_names[o_subj]
        else:
            continue
        opt = _build_option(o_subj, sci, o_sec, o_pred, o_lbl, o_tgt, o_grp, o_asp, o_sex, gen="popular_wrong")
        register("popular_wrong", True, opt, priority=count)

    def shuffled_sorted(items, by_priority=False):
        out = list(items)
        random.shuffle(out)
        if by_priority:
            out.sort(key=lambda it: it[2], reverse=True)
        return out

    def _ordered_gen(pools, gen_name):
        near = shuffled_sorted(pools[gen_name]["near"], by_priority=True)
        far = shuffled_sorted(pools[gen_name]["far"], by_priority=(gen_name == "diff_section"))
        if eff_level <= 2:
            return far + near
        if eff_level == 3:
            # Interleave near & far
            mixed = []
            for i in range(max(len(near), len(far))):
                if i < len(near):
                    mixed.append(near[i])
                if i < len(far):
                    mixed.append(far[i])
            return mixed
        return near + far

    def _ordered_other_subjects():
        near_subjs = [s for s in cand_other_subjects if s in related_set or s in source_subjects]
        far_subjs = [s for s in cand_other_subjects if s not in related_set and s not in source_subjects]
        random.shuffle(near_subjs)
        random.shuffle(far_subjs)
        near_subjs.sort(key=lambda s: (
            (3 if s in daughter_set else 2 if s in same_genus_set else 1 if s in same_tribe_set else 0)
            + (2 if s in source_subjects else 0)
            + (1 if s in open_set else 0)
        ), reverse=True)
        if eff_level <= 2:
            return far_subjs + near_subjs
        return near_subjs + far_subjs

    def _valid_pair_for_anchor(anchor_opt, items):
        """Return deduplicated, _apart-valid companion options for ``anchor_opt``."""
        a_key = _option_key(
            anchor_opt["subject"], anchor_opt["section"], anchor_opt["label"],
            anchor_opt["target"], anchor_opt["group"], anchor_opt["aspect"],
        )
        a_disp = (anchor_opt["subject"], anchor_opt["section"], anchor_opt["text"].casefold())
        used_k = {cand_opt_key, a_key}
        used_d = {a_disp}
        sizes_k = defaultdict(list)
        for asp, vals in page.sizes.items():
            sizes_k[(page.subject, asp)].extend(vals)
        if section == "size":
            sizes_k[(page.subject, like.aspect)].append(like.label)
        if anchor_opt["section"] == "size" and anchor_opt["aspect"]:
            sizes_k[(anchor_opt["subject"], anchor_opt["aspect"])].append(anchor_opt["label"])
        out = []
        for opt in items:
            ok = _option_key(opt["subject"], opt["section"], opt["label"], opt["target"], opt["group"], opt["aspect"])
            disp = (opt["subject"], opt["section"], opt["text"].casefold())
            if ok in used_k or disp in used_d:
                continue
            if opt["section"] == "size" and opt["aspect"]:
                if not _apart(opt["label"], sizes_k[(opt["subject"], opt["aspect"])]):
                    continue
                sizes_k[(opt["subject"], opt["aspect"])].append(opt["label"])
            used_k.add(ok)
            used_d.add(disp)
            out.append(opt)
        return out

    def _build_symmetric_companions(anchor_opt, pools, avoid_seen=True):
        """
        Build 3 companion false options for ``anchor_opt`` using symmetric marginal-frequency templates so every
        option on a 4-option card shares the exact same (species_freq, predicate_freq, target_freq) signature:
          - grid_2x2:       (S1,P1,T1), (S1,P1,T2), (S2,P1,T1), (S2,P1,T2)   -> (2, 4, 2)
          - sections_2x2:   (S1,P1,T1), (S1,P1,T2), (S1,P2,T3), (S1,P2,T4)   -> (4, 2, 1)
          - same_species_4: (S1,P1,T1), (S1,P1,T2), (S1,P1,T3), (S1,P1,T4)   -> (4, 4, 1)
          - same_partner_4: (S1,P1,T1), (S2,P1,T1), (S3,P1,T1), (S4,P1,T1)   -> (1, 4, 4)
        """
        a_subj = anchor_opt["subject"]
        a_sec = anchor_opt["section"]
        a_pred = anchor_opt["predicate"]
        a_lbl = anchor_opt["label"]
        a_tgt = anchor_opt["target"]
        a_grp = anchor_opt["group"]
        a_asp = anchor_opt["aspect"]
        a_sex = anchor_opt["sex"]
        a_grain = rules.grain(a_sec, a_lbl, a_tgt, a_asp)
        if not a_grain:
            return None

        pop_same = [
            it[0] for it in shuffled_sorted(pools["popular_wrong"]["near"], by_priority=True)
            if it[0]["subject"] == a_subj and it[0]["section"] == a_sec and it[0]["predicate"] == a_pred
        ]
        same_sp_raw = [it[0] for it in _ordered_gen(pools, "same_species") if it[0]["subject"] == a_subj and it[0]["section"] == a_sec]
        if eff_level >= 3 and pop_same:
            same_sp_list = _valid_pair_for_anchor(anchor_opt, pop_same + same_sp_raw)
        else:
            same_sp_list = _valid_pair_for_anchor(anchor_opt, same_sp_raw + pop_same)

        other_subjs = _ordered_other_subjects()

        def try_grid_2x2():
            if not same_sp_list or not other_subjs:
                return None
            for d_sp in same_sp_list[:8]:
                d_grain = rules.grain(a_sec, d_sp["label"], d_sp["target"], d_sp["aspect"])
                if not d_grain:
                    continue
                for s2 in other_subjs:
                    if s2 == a_subj or s2 not in species_names:
                        continue
                    if not other_truth.is_false(s2, a_sec, a_grain, a_lbl, a_tgt, a_grp, a_asp):
                        continue
                    if not other_truth.is_false(s2, a_sec, d_grain, d_sp["label"], d_sp["target"], d_sp["group"], d_sp["aspect"]):
                        continue
                    o_p1 = _build_option(s2, species_names[s2], a_sec, a_pred, a_lbl, a_tgt, a_grp, a_asp, a_sex, gen="same_partner")
                    o_p2 = _build_option(s2, species_names[s2], a_sec, a_pred, d_sp["label"], d_sp["target"], d_sp["group"], d_sp["aspect"], d_sp["sex"], gen="same_source_cross")
                    if avoid_seen:
                        k1 = _option_key(o_p1["subject"], o_p1["section"], o_p1["label"], o_p1["target"], o_p1["group"], o_p1["aspect"])
                        k2 = _option_key(o_p2["subject"], o_p2["section"], o_p2["label"], o_p2["target"], o_p2["group"], o_p2["aspect"])
                        if k1 in seen_false or k2 in seen_false:
                            continue
                    picked = _valid_pair_for_anchor(anchor_opt, [d_sp, o_p1, o_p2])
                    if len(picked) == 3:
                        return picked
            return None

        def try_sections_2x2():
            if focus or not same_sp_list:
                return None
            by_pred = defaultdict(list)
            for it in _ordered_gen(pools, "diff_section"):
                o = it[0]
                if o["subject"] == a_subj and o["section"] != a_sec and o["section"] in allowed_set:
                    by_pred[(o["section"], o["predicate"])].append(o)
            keys_pred = list(by_pred.keys())
            random.shuffle(keys_pred)
            for key_p in keys_pred:
                valid_other = _valid_pair_for_anchor(anchor_opt, by_pred[key_p])
                if len(valid_other) >= 2:
                    picked = _valid_pair_for_anchor(anchor_opt, [same_sp_list[0], valid_other[0], valid_other[1]])
                    if len(picked) == 3:
                        return picked
            return None

        def try_same_species_4():
            if len(same_sp_list) >= 3:
                return same_sp_list[:3]
            return None

        def try_same_partner_4():
            if len(other_subjs) < 3:
                return None
            cands = []
            for s2 in other_subjs:
                if s2 == a_subj or s2 not in species_names:
                    continue
                if not other_truth.is_false(s2, a_sec, a_grain, a_lbl, a_tgt, a_grp, a_asp):
                    continue
                opt = _build_option(s2, species_names[s2], a_sec, a_pred, a_lbl, a_tgt, a_grp, a_asp, a_sex, gen="same_partner")
                if avoid_seen:
                    k = _option_key(opt["subject"], opt["section"], opt["label"], opt["target"], opt["group"], opt["aspect"])
                    if k in seen_false:
                        continue
                cands.append(opt)
                if len(cands) >= 6:
                    break
            picked = _valid_pair_for_anchor(anchor_opt, cands)
            return picked[:3] if len(picked) >= 3 else None

        # When a popular wrong pick exists for this subject at L3+, prefer templates that include same_sp_list[0]
        if eff_level >= 3 and pop_same:
            builders = [try_grid_2x2, try_sections_2x2, try_same_species_4]
            random.shuffle(builders)
            builders.append(try_same_partner_4)
        else:
            builders = [try_grid_2x2, try_sections_2x2, try_same_species_4, try_same_partner_4]
            random.shuffle(builders)
        for builder in builders:
            res = builder()
            if res is not None:
                return res
        return None

    # --- Symmetric anti-cheat MCQ selection for MADE (4 options) and REAL/KNOWN (3 distractors) ---
    if is_made and n == 4:
        for avoid_seen, pools in ((True, unseen_pools), (False, {
            g: {b: unseen_pools[g][b] + seen_pools[g][b] for b in ("near", "far")} for g in gens
        })):
            pop_same = [
                it[0] for it in shuffled_sorted(pools["popular_wrong"]["near"], by_priority=True)
                if it[0]["subject"] == page.subject and it[0]["section"] == section
            ]
            sp_cands = [it[0] for it in _ordered_gen(pools, "same_species")]
            anchors = (pop_same + sp_cands) if (eff_level >= 3 and pop_same) else (sp_cands + pop_same)
            for decoy_anchor in anchors[:8]:
                companions = _build_symmetric_companions(decoy_anchor, pools, avoid_seen=avoid_seen)
                if companions is not None:
                    return [decoy_anchor, *companions]
    elif not is_made and n == 3:
        true_anchor = _build_option(
            page.subject, page.name, section, like.predicate, like.label, like.target, like.group,
            like.aspect if section == "size" else "", like.sex if section == "size" else "",
        )
        sym = _build_symmetric_companions(true_anchor, unseen_pools, avoid_seen=True)
        if sym is not None:
            return sym
        merged_pools = {
            g: {b: unseen_pools[g][b] + seen_pools[g][b] for b in ("near", "far")} for g in gens
        }
        sym = _build_symmetric_companions(true_anchor, merged_pools, avoid_seen=False)
        if sym is not None:
            return sym

    # --- General selection (wide pool n > 3, or partial-distractor fallback when symmetric templates cannot fill) ---
    chosen = []
    used_keys = {cand_opt_key}
    used_display = {(page.subject, section, _option(section, grain, like.label, like.target, like.group)["text"].casefold())}
    sizes_by_key = defaultdict(list)
    for asp, vals in page.sizes.items():
        sizes_by_key[(page.subject, asp)].extend(vals)
    if section == "size":
        sizes_by_key[(page.subject, like.aspect)].append(like.label)

    def try_add(item):
        opt, okey, _prio = item
        if len(chosen) >= n or okey in used_keys:
            return False
        disp = (opt["subject"], opt["section"], opt["text"].casefold())
        if disp in used_display:
            return False
        if opt["section"] == "size" and opt["aspect"]:
            if not _apart(opt["label"], sizes_by_key[(opt["subject"], opt["aspect"])]):
                return False
            sizes_by_key[(opt["subject"], opt["aspect"])].append(opt["label"])
        chosen.append(opt)
        used_keys.add(okey)
        used_display.add(disp)
        return True

    def round_robin(queues, limit):
        taken = 0
        active = [list(q) for q in queues if q]
        while taken < limit and len(chosen) < n and active:
            next_active = []
            for q in active:
                added = False
                while q and not added:
                    if try_add(q.pop(0)):
                        taken += 1
                        added = True
                if q and taken < limit and len(chosen) < n:
                    next_active.append(q)
                if taken >= limit or len(chosen) >= n:
                    break
            active = next_active
        return taken

    def fill_from(pools):
        need_left = n - len(chosen)
        if need_left <= 0:
            return
        q_far = [
            shuffled_sorted(pools["same_species"]["far"]),
            shuffled_sorted(pools["same_partner"]["far"]),
            shuffled_sorted(pools["diff_section"]["far"], by_priority=True),
        ]
        q_near = [
            shuffled_sorted(pools["same_source_cross"]["near"], by_priority=True),
            shuffled_sorted(pools["same_species"]["near"], by_priority=True),
            shuffled_sorted(pools["same_partner"]["near"], by_priority=True),
            shuffled_sorted(pools["diff_section"]["near"], by_priority=True),
        ]
        q_pop = shuffled_sorted(pools["popular_wrong"]["near"], by_priority=True)

        if eff_level <= 2:
            round_robin(q_far, need_left)
            if len(chosen) < n:
                round_robin(q_near + [q_pop], n - len(chosen))
        elif eff_level == 3:
            want_near = random.choice((need_left // 2, (need_left + 1) // 2))
            want_far = need_left - want_near
            if q_pop and want_near > 0:
                if round_robin([q_pop], 1):
                    want_near -= 1
            if want_near > 0:
                round_robin(q_near + [q_pop], want_near)
            if want_far > 0:
                round_robin(q_far, want_far)
            if len(chosen) < n:
                round_robin(q_far + q_near + [q_pop], n - len(chosen))
        else:
            if q_pop:
                round_robin([q_pop], 1)
            if len(chosen) < n:
                round_robin(q_near + [q_pop], n - len(chosen))
            if len(chosen) < n:
                round_robin(q_far, n - len(chosen))

    # First strictly draw from false facts this player has NEVER seen before
    fill_from(unseen_pools)
    # Only if the entire unseen distractor pool is exhausted, top up from previously seen false facts
    if len(chosen) < n:
        fill_from(seen_pools)
    return chosen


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


def _make(player, asked, index, subject, section, want, fact_id="", source_id="", harder=False, style="mcq",
          level=None, revisited=False, closed=None, allowed_sections=None, focus="", group_subjects=None, adj=None):
    """A statement about this species' facts of one section, saved; None when there is none to hand out. ``want``:
    REAL, a fact of ours that is not settled; MADE, a statement made up from one; KNOWN, a fact that is settled or
    that the release is sure of. ``style``: "mcq" (unified multiple-choice card with 1-4 full-sentence options +
    None + Skip button, falling back to "verify" ONLY when 0 valid distractors exist on a 1-fact DB) or "verify"."""
    if adj is None:
        adj = _Adjacency(index)
    page = _Taxon(subject, adj=adj)
    facts = page.askable(section, asked, want == KNOWN, fact_id, harder=harder)[:LOOK_AT]
    if not facts or not page.name:
        return None
    size = section == "size"
    closed_sources = asked.closed if closed is None else closed
    for fact, evidence in page.with_sources(facts, closed_sources, source_id):
        row_style = style if style in ("verify", "mcq") else "mcq"
        options = None
        candidate_index = None
        if want == MADE:   # a real source of this species' facts, and something it does not say about it
            said = None
            key = ""
            if row_style == "mcq":
                distractors = _build_distractors(
                    page, fact, evidence.source_id, 4, index, asked=asked, level=level,
                    allowed_sections=allowed_sections, focus=focus, group_subjects=group_subjects,
                    is_made=True, adj=adj,
                )
                if distractors:
                    options = list(distractors)
                    random.shuffle(options)
                    ordered = [o for o in options if o["subject"] == subject and o["section"] == section] + [
                        o for o in options if not (o["subject"] == subject and o["section"] == section)
                    ]
                    for opt in ordered:
                        o_sec = opt["section"]
                        cand_key = _key(opt["subject"], o_sec, evidence.source_id, opt["aspect"] if o_sec == "size" else "",
                                        rules.name_keys(o_sec, opt["label"], opt["target"], opt["group"])[0])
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
            said = _build_option(subject, page.name, section, fact.predicate, fact.label, fact.target, fact.group,
                                 fact.aspect if size else "", fact.sex if size else "")
            key = _key(subject, section, evidence.source_id, fact.aspect if size else "",
                       rules.name_keys(section, said["label"], said["target"], said["group"])[0])
            if key in asked.questions:
                continue
            kind = _kind(page, fact, evidence, key, player, want)
            if kind is None:
                continue
            if row_style == "mcq":
                distractors = _build_distractors(
                    page, fact, evidence.source_id, 3, index, asked=asked, level=level,
                    cand_key=key, allowed_sections=allowed_sections, focus=focus,
                    group_subjects=group_subjects, is_made=False, adj=adj,
                )
                if distractors:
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
        if revisited:
            shown["revisited"] = True
        row = FactGameAnswer(
            player=player, question=key, kind=kind, fact_id="" if kind == MADE else fact.pk, subject=subject, section=section,
            predicate=fact.predicate, source_id=evidence.source_id, shown=shown)
        try:
            with transaction.atomic():
                row.save()
        except IntegrityError:   # handed out a moment ago, in another tab
            row = FactGameAnswer.objects.filter(player=player, question=key, choice="").first()
            if row is None:
                continue
            if revisited and not (row.shown or {}).get("revisited"):
                row.shown = {**(row.shown or {}), "revisited": True}
                row.save(update_fields=["shown"])
        return row
    return None


def _from(waiting, player, asked, index, focus, want, allowed=None, group_subjects=None, style="mcq", level=None, adj=None, budget=None):
    """A statement from a list of (fact, source, subject, section) that are worth asking, if this player can get one."""
    waiting = [(fact_id, source_id, subject, section) for fact_id, source_id, subject, section in dict.fromkeys(waiting)
               if fact_id and fact_id not in asked.facts and source_id not in asked.closed and (not focus or section == focus)
               and (allowed is None or section in allowed)
               and (group_subjects is None or subject in group_subjects)
               and index.has(subject, section)]
    random.shuffle(waiting)
    for fact_id, source_id, subject, section in waiting[:2]:
        if budget is not None:
            if budget["left"] <= 0:
                return None
            budget["left"] -= 1
        if row := _make(player, asked, index, subject, section, want, fact_id, source_id, style=style, level=level,
                        allowed_sections=allowed, focus=focus, group_subjects=group_subjects, adj=adj):
            return row
    return None


def _from_pool(player, asked, index, focus, allowed=None, group_subjects=None, style="mcq", level=None, adj=None, budget=None):
    """A statement another reader answered and that is not settled yet: with more readers it can settle."""
    latest = (FactGameAnswer.objects.filter(kind=REAL, choice__in=JUDGED, settled="").exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    return _from(latest, player, asked, index, focus, REAL, allowed=allowed, group_subjects=group_subjects,
                 style=style, level=level, adj=adj, budget=budget)


def _from_settled(player, asked, index, focus, allowed=None, group_subjects=None, style="mcq", level=None, adj=None, budget=None):
    """A validated fact, for a check: one that an editor validated or updated, or that readers agree on."""
    Kind = KnowledgeEdit.Kind
    updates = (KnowledgeEdit.objects.filter(status__in=LIVE, fact__isnull=False).exclude(kind=Kind.REMOVE).order_by("-pk")
               .values_list("fact_id", "source_id", "subject", "predicate", "kind")[:POOL])
    agreed = (FactGameAnswer.objects.filter(settled=rules.READERS, right=True, choice=YES).exclude(player=player).order_by("-pk")
              .values_list("fact_id", "source_id", "subject", "section")[:POOL])
    waiting = [(fact_id, source_id if kind == Kind.SOURCE else "", subject, SECTION_OF.get(predicate, ""))
               for fact_id, source_id, subject, predicate, kind in updates]   # another source settles it for that source only
    return _from(waiting + list(agreed), player, asked, index, focus, KNOWN, allowed=allowed, group_subjects=group_subjects,
                 style=style, level=level, adj=adj, budget=budget)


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
    """Open beetle groups players at Level 3+ can focus on, cached by open-groups + release stamp."""
    groups = sorted(KnowledgeOpenGroup.objects.values_list("pk", flat=True))
    if not groups:
        return []
    stamp = "|".join([str(cache.get(scores.RELEASE_SEEN)), *groups])
    key = "fact_game:open_groups:v1:" + hashlib.sha1(stamp.encode()).hexdigest()[:20]
    cached = cache.get(key)
    if cached is not None:
        return list(cached)
    out = []
    for subject in groups:
        rank, _, name = subject.partition(":")
        if rank in RANKS and name:
            out.append((subject, f"{name} ({rank})"))
    cache.set(key, tuple(out), INDEX_SECONDS)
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
        player=player, round=1, source_shown=True, choice__in=SETTLING_CHOICES, answered_at__lte=cutoff,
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


def _fallback_where(asked, index, sections_pool, group_subjects=None, only_sources=None, exclude_closed=True):
    """When random draws miss (a group or section is nearly exhausted), find remaining (subject, section) pairs
    using Exists(...) rather than huge IN lists. When ``only_sources`` is passed, returns
    (subject, section, source_id) triples batched across all skipped sources in one query."""
    eligible_subjects = set()
    for sec in sections_pool:
        for subj in index.sections.get(sec, ()):
            if group_subjects is None or subj in group_subjects:
                eligible_subjects.add(subj)
    if not eligible_subjects:
        return []
    subject_filter = list(eligible_subjects)
    if len(subject_filter) > 500:
        subject_filter = random.sample(subject_filter, 200)
    already_asked = FactGameAnswer.objects.filter(player=asked.player, fact_id=OuterRef("fact_id"))
    qs = KnowledgeEvidence.objects.filter(
        _READABLE_URL_Q,
        supports=True,
        source__kind__in=rules.READABLE,
        fact__in_release=True,
        fact__predicate__in=rules.PREDICATES,
        fact__section__in=sections_pool,
        fact__subject__in=subject_filter,
    ).exclude(Exists(already_asked))
    if only_sources is not None:
        src_list = list(only_sources)
        if not src_list:
            return []
        qs = qs.filter(source_id__in=src_list)
        triples = list(qs.values_list("fact__subject", "fact__section", "source_id").distinct()[:48])
        random.shuffle(triples)
        return triples
    if exclude_closed and asked.closed:
        qs = qs.exclude(source_id__in=list(asked.closed))
    pairs = list(qs.values_list("fact__subject", "fact__section").distinct()[:24])
    random.shuffle(pairs)
    return pairs


def _row_still_live(row):
    """Whether a previously skipped reading row still has live, readable backing matching its shown statement
    and all stored MCQ distractors remain false in the live KG."""
    if not row.source_shown or not row.source_id:
        return False
    if row.fact_id:
        fact = KnowledgeFact.objects.filter(pk=row.fact_id, in_release=True).first()
        if fact is None:
            return False
        live = put_on([fact], fact=fact.pk)
        if not live:
            return False
        live_fact = live[0]
        live_keys = set(rules.name_keys(live_fact.section, live_fact.label, live_fact.target, live_fact.group))
        if not live_keys.intersection(scores.statement_keys(row)):
            return False
        if not KnowledgeEvidence.objects.filter(
            _READABLE_URL_Q, fact_id=row.fact_id, source_id=row.source_id, supports=True, source__kind__in=rules.READABLE,
        ).exists():
            return False
    else:
        if not KnowledgeEvidence.objects.filter(
            _READABLE_URL_Q,
            supports=True,
            source_id=row.source_id,
            source__kind__in=rules.READABLE,
            fact__subject=row.subject,
            fact__section=row.section,
            fact__in_release=True,
        ).exists():
            return False

    # Verify stored MCQ distractors have not become true in the live KG since the row was skipped
    if _is_mcq(row):
        shown = row.shown or {}
        opts = shown.get("options") or []
        cand_idx = shown.get("candidate_index")
        false_opts = [
            opt for i, opt in enumerate(opts)
            if isinstance(opt, dict) and (cand_idx is None or i != cand_idx)
        ]
        if false_opts:
            subjects = {opt.get("subject") or row.subject for opt in false_opts}
            sections = {opt.get("section") or row.section for opt in false_opts}
            truth = _SubjectFacts(subjects, sections)
            for opt in false_opts:
                o_subj = opt.get("subject") or row.subject
                o_sec = opt.get("section") or row.section
                o_lbl = opt.get("label", "")
                o_tgt = opt.get("target", "")
                o_grp = opt.get("group", "")
                o_asp = opt.get("aspect") if "aspect" in opt else shown.get("aspect", "")
                o_grain = rules.grain(o_sec, o_lbl, o_tgt, o_asp)
                if not o_grain or not truth.is_false(o_subj, o_sec, o_grain, o_lbl, o_tgt, o_grp, o_asp):
                    return False
    return True


def next_question(player, focus="", group=None, mode="", enforce_unlocks=False, extra_closed=None, info=None, unlocks=None, index=None):
    """
    The statement this player answers next: the one they were handed and have not answered, a due memory recall
    check (G2), or a unified multiple-choice Fact Check reading card. None when there is nothing to ask.

    When ``group`` is None, the player's GamePreference taxonomic focus (subfamily, tribe, or genus) applies
    automatically. Pass ``group=""`` to ask across all open groups explicitly.

    Skip deferral is persisted strictly in the database via FactGameAnswer:
      - Pass 1 excludes every source_id the player has ever skipped (Choice.SKIP / Choice.NO_ACCESS) plus any
        ``extra_closed``, as well as already-asked facts/questions.
      - Pass 2 (last-resort fallback, ONLY when Pass 1 finds zero questions under the current focus/group/unlocks):
        1. Try unseen facts from skipped sources in one batched query (oldest-skipped source first), marked
           shown["revisited"] = True.
        2. If even those are exhausted, reopen the player's oldest skipped reading question matching the current
           focus/group/unlocks (choice="", answered_at=None, shown["revisited"] = True) if still live.

    When ``enforce_unlocks`` is True (web play), sections follow the player's progressive level unlocks (G5),
    focus group requires Level 3+ (or a focus perk), Level 4+ prioritizes harder disputed/low-confidence facts,
    and client-supplied ``mode`` overrides (e.g. direct ``mode=recall`` farming) are ignored.
    """
    if index is None:
        index = _Index()
    if not index:
        return None
    if enforce_unlocks:
        mode = ""
        from . import game_levels

        if info is None:
            info = game_levels.for_player(player)
        if unlocks is None:
            unlocks = unlocks_for(player, info=info)
    else:
        unlocks = None
    allowed = unlocks["unlocked_sections"] if unlocks else set(rules.SECTIONS)
    harder = unlocks["harder"] if unlocks else False
    if group is None:
        group = player_focus_group(player, info=info)
    if unlocks and not unlocks["can_pick_group"]:
        group = ""
    group_subjects = _group_subjects(group)

    focus = focus if focus in rules.SECTIONS and focus in allowed else ""
    asked = _Asked(player, extra_closed=extra_closed)
    deferred_pending = []
    for pk, section in asked.pending:
        if (not focus or section == focus) and section in allowed:
            row = FactGameAnswer.objects.filter(pk=pk, choice="").first()
            if row is not None and row.source_shown and not (row.shown or {}).get("options") and (row.shown or {}).get("style") != "verify":
                FactGameAnswer.objects.filter(pk=pk, choice="").delete()   # stale pre-MCQ legacy row
                continue
            if row is not None and (not row.source_shown or index.has(row.subject, row.section)):
                if group_subjects is None or row.subject in group_subjects:
                    if not mode or (mode == "recall" and not row.source_shown) or (mode == "read" and row.source_shown):
                        if row.source_shown and row.source_id in asked.closed and not (row.shown or {}).get("revisited"):
                            deferred_pending.append(row)
                            continue
                        return row
            elif row is not None:
                FactGameAnswer.objects.filter(pk=pk, choice="").delete()   # its group was closed since

    # G2: hand out a memory recall check when explicitly requested or mixed in when due (skip queries when none are due)
    if mode == "recall" or (mode != "read" and asked.has_due_recall and random.random() < RECALL_SHARE):
        recalled = _next_recall(player, focus=focus, allowed_sections=allowed, group_subjects=group_subjects)
        if recalled is not None or mode == "recall":
            return recalled

    from . import game_difficulty

    share = game_difficulty.dynamic_check_ratio(
        asked.checks,
        asked.accuracy,
        is_proven=asked.proven,
        is_reliable=asked.reliable,
    )
    draw = random.random()
    want = REAL if draw >= share else MADE if draw < share / 2 else KNOWN
    if unlocks is not None:
        level = unlocks["level"]
    elif info is not None:
        level = info["level"]
    else:
        from . import game_levels

        level = game_levels.for_player(player)["level"]
    if asked.proven and asked.reliable:
        harder = True
        level = max(level, HARDER_LEVEL)

    adj = _Adjacency(index)
    budget = {"left": MAX_MAKE_ATTEMPTS}

    # --- Pass 1: primary selection excluding all skipped sources ---
    row = (
        _from_pool(player, asked, index, focus, allowed=allowed, group_subjects=group_subjects, style="mcq", level=level, adj=adj, budget=budget)
        if want == REAL
        else _from_settled(player, asked, index, focus, allowed=allowed, group_subjects=group_subjects, style="mcq", level=level, adj=adj, budget=budget)
        if want == KNOWN
        else None
    )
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
    for w in dict.fromkeys((want, REAL)):   # checks alone are no game: without a fact to read there is nothing
        if budget["left"] <= 0:
            break
        tried = set()
        if group_pairs is not None:
            pool = list(group_pairs)
            random.shuffle(pool)
            for where in pool[:TRIES]:
                if budget["left"] <= 0:
                    break
                tried.add(where)
                budget["left"] -= 1
                if row := _make(player, asked, index, *where, w, harder=harder, style="mcq", level=level,
                                allowed_sections=allowed, focus=focus, group_subjects=group_subjects, adj=adj):
                    return row
        else:
            for _ in range(TRIES):
                if budget["left"] <= 0:
                    break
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
                budget["left"] -= 1
                if row := _make(player, asked, index, *where, w, harder=harder, style="mcq", level=level,
                                allowed_sections=allowed, focus=focus, group_subjects=group_subjects, adj=adj):
                    return row
        if fallback is None and budget["left"] > 0:
            fallback = _fallback_where(asked, index, sections_pool, group_subjects=group_subjects)
        for where in (fallback or ()):
            if budget["left"] <= 0:
                break
            if where in tried:
                continue
            tried.add(where)
            budget["left"] -= 1
            if row := _make(player, asked, index, *where, w, harder=harder, style="mcq", level=level,
                            allowed_sections=allowed, focus=focus, group_subjects=group_subjects, adj=adj):
                return row

    # --- Pass 2: last-resort fallback ONLY when Pass 1 found zero questions under current focus/group/unlocks ---
    # 2.1: Batched single query across all skipped sources (ordered oldest-skipped source first)
    if asked.skipped_sources and budget["left"] > 0:
        src_rank = {src: i for i, src in enumerate(asked.skipped_sources)}
        skipped_triples = _fallback_where(
            asked, index, sections_pool, group_subjects=group_subjects, only_sources=asked.skipped_sources,
        )
        skipped_triples.sort(key=lambda t: src_rank.get(t[2], len(src_rank)))
        for w in dict.fromkeys((want, REAL)):
            for subj, sec, skipped_src in skipped_triples:
                if budget["left"] <= 0:
                    break
                budget["left"] -= 1
                if row := _make(
                    player, asked, index, subj, sec, w, source_id=skipped_src, harder=harder,
                    style="mcq", level=level, revisited=True, closed=set(), allowed_sections=allowed,
                    focus=focus, group_subjects=group_subjects, adj=adj,
                ):
                    return row

    # 2.2: Reopen deferred pending row or oldest skipped reading question matching current focus/group/unlocks
    for pending_row in deferred_pending:
        shown_p = pending_row.shown or {}
        if (shown_p.get("options") or shown_p.get("style") == "verify") and _row_still_live(pending_row):
            pending_row.shown = {**shown_p, "revisited": True}
            pending_row.save(update_fields=["shown"])
            return pending_row

    for pk, sec, subj, _src in asked.skipped_rows:
        if (focus and sec != focus) or sec not in allowed:
            continue
        if group_subjects is not None and subj not in group_subjects:
            continue
        if not index.has(subj, sec):
            continue
        row = FactGameAnswer.objects.filter(
            pk=pk, player=player, source_shown=True, choice__in=(Choice.SKIP, Choice.NO_ACCESS),
        ).first()
        shown_r = (row.shown or {}) if row is not None else {}
        if row is None or not (shown_r.get("options") or shown_r.get("style") == "verify") or not _row_still_live(row):
            continue
        row.choice = ""
        row.answered_at = None
        row.seconds = None
        row.shown = {**shown_r, "revisited": True}
        row.save(update_fields=["choice", "answered_at", "seconds", "shown"])
        return row
    return None


# --- answering -------------------------------------------------------------------------------------------------------------

def _tell_editors(row, player):
    """A denial of a fact of ours is a "Question this" on the fact's page, with the reader's note as a comment.
    Returns Flag.SENT, or "" when the page did not take it or the player does not have GAME_FLAG."""
    if not has_area(player, GAME_FLAG):
        return ""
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

    A "none" (or legacy "no" / "not mentioned") on a fact of ours that is not settled is at once a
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
        if row.choice in JUDGED:   # not a skip: it can be saved late, when the player has the statement back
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
                picked_opt = options[idx]
                row.picked = (
                    picked_opt.get("sentence")
                    or _sentence(
                        picked_opt,
                        row.shown.get("name", ""),
                        row.section,
                        row.predicate,
                        row.shown.get("aspect", ""),
                        row.shown.get("sex", ""),
                    )
                )[:500]
                cand_idx = row.shown.get("candidate_index")
                row.choice = Choice.YES if (cand_idx is not None and idx == cand_idx) else Choice.WRONG_OPT
                new_shown = {**row.shown, "picked_index": idx}
                if row.choice == Choice.WRONG_OPT and picked_opt.get("subject"):
                    new_shown["picked_subject"] = picked_opt["subject"]
                row.shown = new_shown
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
    which would tell a fact from a made-up statement; not on a made-up one, there is no fact; not twice; and not
    while the reader's flags are held back."""
    row = FactGameAnswer.objects.filter(pk=row_id, player=player).first()
    if row is None or row.choice not in JUDGED:
        raise Refused("Please answer first.")
    if row.flag == Flag.SENT:
        raise Refused("You already flagged this fact.")
    fact = KnowledgeFact.objects.filter(pk=row.fact_id).first() if row.fact_id and row.kind != MADE else None
    if fact is None:
        raise Refused("There is no fact to flag here.")
    if not row.paid:
        raise Refused("Your flags are not sent just now. You can still question the fact in the Taxonomy browser.")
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


def question(row):
    """What a player sees of a statement. Nothing in it says whether it is a fact of ours, settled, or made up.
    For recall (source_shown=False), the source citation and link are omitted.
    For unified multiple-choice cards (style='mcq'), ONLY option indices and display sentence parts are exposed
    (zero leakage of candidate_index, kind, fact_id, generator, or truth status)."""
    shown = row.shown
    says = statement(row)
    if not row.source_shown:
        return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": says,
                "source_shown": False, "is_recall": True, "style": "recall", "revisited": False, "options": [],
                "citation": "", "where": "", "link": ""}
    if _is_mcq(row):
        opts = [
            {
                "index": i,
                **_option_display(
                    opt,
                    fallback_species=shown.get("name", ""),
                    fallback_section=row.section,
                    fallback_predicate=row.predicate,
                    fallback_aspect=shown.get("aspect", ""),
                    fallback_sex=shown.get("sex", ""),
                ),
            }
            for i, opt in enumerate(shown["options"])
        ]
        mcq_says = {"what": says["what"], "value": "", "italic": says["italic"]}
        return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": mcq_says,
                "source_shown": True, "is_recall": False, "style": "mcq", "revisited": bool(shown.get("revisited")),
                "options": opts, "citation": shown["citation"], "where": shown["where"], "link": shown["link"]}
    return {"id": row.pk, "kind": dict(FOCUS).get(row.section, ""), "name": shown["name"], "says": says,
            "source_shown": True, "is_recall": False, "style": "verify", "revisited": bool(shown.get("revisited")),
            "options": [], "citation": shown["citation"], "where": shown["where"], "link": shown["link"]}


def species_link(row, subject=None, section=None):
    """Taxonomy Browser link opened at the species or higher taxon, anchored to the fact section."""
    subj = subject or row.subject
    sec = section or row.section
    return taxon_links.subject_browser_url(subj, anchor=f"kg-{sec}" if sec else "")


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

    agreement_score = None
    verdict_color = ""
    if verdict in ("passed", "matched", "recall_right"):
        agreement_score = 1.0
        verdict_color = game_agreement.VIBRANT_GREEN
    elif verdict in ("failed", "recall_wrong", "wrong_opt", "missed"):
        agreement_score = 0.0
        verdict_color = game_agreement.VIBRANT_RED
    elif verdict == "open" and row.choice in SETTLING_CHOICES:
        visual_peers = []
        seen_peers = {row.player_id}
        for other in others:
            if other.player_id in seen_peers:
                continue
            seen_peers.add(other.player_id)
            if other.player_id in proven:
                w = (weights or {}).get(other.player_id, 1.0)
            else:
                w = 0.5
            visual_peers.append((other.choice == YES, w))
        p_agree, p_disagree = rules.peer_agreement_weights(row.choice, visual_peers)
        agreement_score = game_agreement.agreement_score(p_agree, p_disagree)
        verdict_color = game_agreement.gradient_color(agreement_score)
    says = statement(row)
    is_mcq = _is_mcq(row)
    made_check = row.kind == MADE and bool(outcome.check)
    mcq_options = []
    picked_opt = None
    record_opt = None
    picked_species = species_link(row)
    mcq_count = 0
    if is_mcq:
        shown = row.shown or {}
        opts = shown.get("options") or []
        mcq_count = len(opts)
        cand_idx = shown.get("candidate_index")
        picked_idx = shown.get("picked_index")
        for i, opt in enumerate(opts):
            disp = _option_display(
                opt,
                fallback_species=shown.get("name", ""),
                fallback_section=row.section,
                fallback_predicate=row.predicate,
                fallback_aspect=shown.get("aspect", ""),
                fallback_sex=shown.get("sex", ""),
            )
            opt_url = (
                species_link(row, subject=opt["subject"], section=opt.get("section") or row.section)
                if opt.get("subject")
                else ""
            )
            is_mine = picked_idx == i and row.choice in (YES, WRONG_OPT)
            is_cand = cand_idx is not None and i == cand_idx and row.kind != MADE
            if is_mine and row.choice == WRONG_OPT:
                picked_opt = disp
                if opt_url:
                    picked_species = opt_url
            if is_cand:
                record_opt = {**disp, "species_url": opt_url}
            mcq_options.append({
                **disp,
                "species_url": opt_url,
                "mine": is_mine,
                "is_candidate": is_cand,
                "is_none": False,
            })
        mcq_options.append({
            "text": "None of the above are in the source",
            "species": "",
            "species_url": "",
            "sex": "",
            "relation": "",
            "value": "",
            "italic": False,
            "mine": row.choice in (NO, ABSENT),
            "is_candidate": made_check,
            "is_none": True,
        })
        if record_opt is None and row.kind != MADE:
            rec_disp = _option_display(
                shown.get("statement") or {},
                fallback_species=shown.get("name", ""),
                fallback_section=row.section,
                fallback_predicate=row.predicate,
                fallback_aspect=shown.get("aspect", ""),
                fallback_sex=shown.get("sex", ""),
            )
            record_opt = {**rec_disp, "species_url": species_link(row)}
        missing_sp = [
            ("species", o["species"])
            for o in mcq_options
            if not o.get("is_none") and o.get("species") and not o.get("species_url")
        ]
        if record_opt and record_opt.get("species") and not record_opt.get("species_url"):
            missing_sp.append(("species", record_opt["species"]))
        if missing_sp:
            sp_url_map = taxon_links.resolve_rank_urls(missing_sp, anchor=f"kg-{row.section}" if row.section else "")
            for o in mcq_options:
                if not o.get("is_none") and o.get("species") and not o.get("species_url"):
                    o["species_url"] = taxon_links.lookup_rank_url(sp_url_map, "species", o["species"])
            if record_opt and record_opt.get("species") and not record_opt.get("species_url"):
                record_opt["species_url"] = taxon_links.lookup_rank_url(sp_url_map, "species", record_opt["species"])
    if is_mcq and record_opt:
        sex_part = f" ({record_opt['sex']})" if record_opt.get("sex") else ""
        flag_fact_text = f"{record_opt['species']}{sex_part} {record_opt['relation']} {record_opt['value']}".strip()
    else:
        q_name = row.shown.get("name", "")
        flag_fact_text = f"{q_name} \u00b7 {says['what']}: {says['value']}" if q_name else f"{says['what']}: {says['value']}"
    sp_url = species_link(row)
    work = scores.work_points()
    full_bonus = scores.settled_bonus()
    early_credit = (
        verdict == "open"
        and bool(row.paid)
        and row.source_shown
        and (row.points or 0.0) > work + 1e-6
    )
    remaining_bonus = max(0.0, round(work + full_bonus - (row.points or 0.0), 1)) if early_credit else round(full_bonus)
    return {
        "row": row, "question": question(row), "says": says, "verdict": verdict, "settled": outcome.settled,
        "is_reader_consensus": outcome.settled == rules.READERS,
        "agreement_score": agreement_score, "verdict_color": verdict_color, "early_credit": early_credit,
        "denied": denied, "is_recall": not row.source_shown, "is_mcq": is_mcq, "mcq_options": mcq_options,
        "mcq_count": mcq_count, "picked_opt": picked_opt, "record_opt": record_opt, "picked_species": picked_species,
        "is_wrong_opt": row.choice == WRONG_OPT, "picked_text": row.picked if row.choice == WRONG_OPT else "",
        "truth_says": outcome.says,
        "made": made_check, "bonus": remaining_bonus,
        "counts": [(label, said.get(value, 0), value == row.choice) for value, label in Choice.choices[:3]], "readers": len(others),
        "species": sp_url, "taxonomy": None, "sent": row.flag == Flag.SENT, "held": row.flag == Flag.HELD,
        "can_flag": row.source_shown and has_fact and row.paid and row.flag != Flag.SENT,
        "flag_fact_text": flag_fact_text,
        "flag_reasons": knowledge_people.REASONS,
        "reasons": KnowledgeVote.Reason.choices,
        "reason": KnowledgeVote.Reason.NOT_IN_SOURCE if denied else "", "needs": f"{share:.0%}",
    }


def _line(row, live_fact_ids=None):
    """One answer in "Your reading"."""
    judged = row.choice in JUDGED
    moved = judged and row.points_first is not None and round(row.points_first) != round(row.points)
    if not judged:
        state = ""
    elif not row.source_shown:
        state = "recall"
    else:
        state = "check" if row.proof is not None else "settled" if row.settled else "open"
    if _is_mcq(row) and row.choice in (WRONG_OPT, YES) and row.picked:
        said_text = f"Picked: {row.picked}"
    elif _is_mcq(row) and row.choice in (ABSENT, NO):
        said_text = "None of the above are in the source"
    else:
        said_text = dict(Choice.choices).get(row.choice, row.choice)
    name = row.shown.get("name", "")
    says = statement(row)
    fact_summary = f"{name} \u00b7 {says['what']}: {says['value']}" if name else f"{says['what']}: {says['value']}"
    has_live_fact = bool(row.fact_id and row.kind != MADE and (live_fact_ids is None or row.fact_id in live_fact_ids))
    can_flag = bool(judged and row.source_shown and has_live_fact and row.paid and row.flag != Flag.SENT)
    return {
        "id": row.pk,
        "name": name,
        "says": says,
        "said": said_text,
        "judged": judged,
        "state": state,
        "right": row.right,
        "paid": row.paid,
        "held": row.flag == Flag.HELD,
        "flagged": row.flag == Flag.SENT,
        "can_flag": can_flag,
        "fact_summary": fact_summary,
        "default_reason": KnowledgeVote.Reason.NOT_IN_SOURCE if row.choice in (NO, ABSENT) else "",
        "draft_note": row.text or "",
        "points": row.points,
        "first": row.points_first if moved else None,
        "why": dict(FactGameAnswer.Why.choices).get(row.why, "") if moved else "",
    }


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


def flags_that_led_to_update(player_ids=None, since=None, subjects=None):
    """{player_id: count} of flagged facts (flag=SENT) whose fact later received a live editor update."""
    qs = FactGameAnswer.objects.filter(flag=Flag.SENT, source_shown=True, answered_at__isnull=False).exclude(fact_id="")
    if player_ids is not None:
        qs = qs.filter(player_id__in=list(player_ids))
    if since is not None:
        qs = qs.filter(answered_at__gte=since)
    if subjects is not None:
        qs = qs.filter(subject__in=subjects)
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


def complete_experts(player, *, naming=None, distinction=None):
    """
    G6: beetle groups (subfamily, tribe, or genus) where this player holds all three marks:
    Naming expert (PlayerSkill.proven), Distinction expert (game_trust.distinction_experts),
    and Literature expert (PlayerFactSkill.proven).
    """
    from . import game_trust

    branch_to_child = {"subfamily": "tribe", "tribe": "genus", "genus": "species"}
    lit = list(PlayerFactSkill.objects.filter(player=player, proven=True).order_by("rank", "branch"))
    if not lit:
        return []
    if naming is None:
        naming = {
            (s.rank, s.branch.lower())
            for s in PlayerSkill.objects.filter(player=player, proven=True)
        }
    if not naming:
        return []
    candidates = [
        (skill, branch_to_child.get(skill.rank))
        for skill in lit
        if branch_to_child.get(skill.rank) and (branch_to_child.get(skill.rank), skill.branch.lower()) in naming
    ]
    if not candidates:
        return []
    if distinction is None:
        distinction = {(rank, branch.lower()) for rank, branch in game_trust.distinction_experts(player)}
    out = []
    for skill, child_rank in candidates:
        if (child_rank, skill.branch.lower()) in distinction:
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
    answer_count = answered.count()
    least, _ = scores.trust()
    _, share, grace = scores.guard()
    if not answer_count:
        empty_kinds = [
            {
                "section": key,
                "label": label,
                "sources_checked": 0,
                "reading_ok": 0,
                "reading_n": 0,
                "reading_accuracy": None,
                "recall_ok": 0,
                "recall_n": 0,
                "recall_accuracy": None,
            }
            for key, label in FOCUS
        ]
        return {
            "reader": reader, "answers": 0, "least": least, "recent": 0,
            "recent_right": 0, "reliable": rules.reliable([], grace, share), "needs": f"{share:.0%}",
            "recall_total": 0, "recall_right": 0,
            "by_kind": empty_kinds,
            "lit_experts": literature_experts(player),
            "last": [],
        }
    recent = scores.latest_checks(player)
    recall_agg = answered.filter(source_shown=False, right__isnull=False).aggregate(
        total=Count("id"),
        right=Count("id", filter=Q(right=True)),
    )
    last_rows = list(answered.order_by("-answered_at", "-pk")[:last])
    cand_fact_ids = [r.fact_id for r in last_rows if r.fact_id and r.kind != MADE and r.source_shown]
    live_fact_ids = (
        set(KnowledgeFact.objects.filter(pk__in=cand_fact_ids, in_release=True).values_list("pk", flat=True))
        if cand_fact_ids
        else set()
    )
    return {
        "reader": reader, "answers": answer_count, "least": least, "recent": len(recent),
        "recent_right": sum(recent), "reliable": rules.reliable(recent, grace, share), "needs": f"{share:.0%}",
        "recall_total": recall_agg["total"] or 0, "recall_right": recall_agg["right"] or 0,
        "by_kind": accuracy_by_kind(player),
        "lit_experts": literature_experts(player),
        "last": [_line(row, live_fact_ids=live_fact_ids) for row in last_rows],
    }
