"""
Read a release of the knowledge graph (its data/ folder of .csv.gz tables) into the site's own tables.

Loading is repeatable: facts keep their ids from one release to the next, so a new release updates them in place. A
fact the new release no longer has is hidden (in_release = False), never deleted. What people added or changed
(knowledge_edits.py) stays, and is compared with what the release says now. Everything happens in one
transaction: until it is done, and if anything fails, the pages keep showing the release that was there.
"""
import csv
import gzip
import html
import json
import re
import tempfile
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from django.db import IntegrityError, connection, transaction

from .knowledge_glance import Glances
from .knowledge_shared import COLUMNS, Shared, is_placeholder_name
from .knowledge_models import (KnowledgeConflict, KnowledgeDescription, KnowledgeEvidence, KnowledgeFact, KnowledgeKey,
                               KnowledgeRelease, KnowledgeSource, KnowledgeTaxon)

TABLES = ("nodes", "species", "higher_taxa", "size_estimates", "country_regions", "morph_characters", "morph_entities",
          "morph_subparts", "morph_attributes", "facts", "evidence", "sources", "edges", "conflicts", "conflict_links",
          "species_keys", "key_catalog", "descriptions")
S = KnowledgeFact.Section
RANKS = ("subfamily", "tribe", "subtribe", "genus")
SECTIONS = {
    "has_host": S.HOSTS, "recorded_on_plant": S.HOSTS, "not_a_host": S.HOSTS,
    "has_fungal_associate": S.FUNGI,
    "has_natural_enemy": S.ORGANISMS, "has_associated_organism": S.ORGANISMS, "not_associated_with": S.ORGANISMS,
    "occurs_in": S.PLACES, "intercepted_in": S.PLACES, "regulated_in": S.PLACES,
    "has_measurement": S.SIZE, "larger_than": S.SIZE, "smaller_than": S.SIZE, "similar_size_to": S.SIZE,
    "has_character_state": S.TRAITS, "has_character_value": S.TRAITS, "has_comparison": S.TRAITS,
}
SIZE_WORDS = {"larger_than": "larger than", "smaller_than": "smaller than", "similar_size_to": "about the size of"}
# Relations that say no more than the section's own heading
PLAIN = {"", "host", "recorded", "unspecified", "associated"}
INTERCEPTED, REGULATED = "Intercepted at the border", "On a pest list"
DNA = {"has_sequences": "", "has_genome_assembly": "Genome assembly", "has_reads_in": "Sequencing reads"}
# Only differences between sources are worth asking people about. The release also lists works that give two values
# themselves and species that differ from their genus, which are mostly not disagreements at all.
CONFLICTS = {"different character state", "status_native_vs_introduced", "size_outlier", "size_vs_genus"}
SEX = re.compile(r"\((female|male)\)$")
SUBDIVISIONS = Path(__file__).resolve().parent.parent / "data" / "places" / "subdivisions.json"


class LoadError(Exception):
    """The folder is not a release that can be loaded; nothing was changed."""


def rows(folder, table):
    csv.field_size_limit(2 ** 27)
    with gzip.open(Path(folder) / f"{table}.csv.gz", "rt", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def number(value):
    """1982.0, "1982" -> 1982; "" and "nan" -> None."""
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None


def decimal(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None   # nan


def tidy(value):
    """1.50 -> 1.5, 2.0 -> 2"""
    return f"{value:g}"


def plain(citation):
    """Some citations carry the journal's markup: &lt;i&gt;Ips&lt;/i&gt; -> Ips"""
    return re.sub(r"</?[a-zA-Z][^>]*>", "", html.unescape(citation)).strip()


def link(url):
    """Only web addresses: these become links on the pages."""
    return url if url.startswith(("https://", "http://")) else ""


def span(low, high, value=None):
    """"1.5–1.7", or "2" when only one number is given."""
    low, high, value = decimal(low), decimal(high), decimal(value)
    if low is not None and high is not None and low != high:
        return f"{tidy(low)}–{tidy(high)}"
    one = next((x for x in (value, low, high) if x is not None), None)
    return "" if one is None else tidy(one)


def true(value):
    return str(value).strip().lower() in ("true", "1", "yes")


@lru_cache(maxsize=1)
def subdivision_names():
    with open(SUBDIVISIONS, encoding="utf-8") as f:
        return json.load(f)


class Lookups:
    """The small tables that turn the release's ids into words."""

    def __init__(self, folder):
        self.partners, self.kingdom = {}, {}
        for row in rows(folder, "nodes"):
            if row["node_type"] in ("plant", "fungus", "organism", "fungus,organism"):
                props = json.loads(row["props"] or "{}")
                self.kingdom[row["node_id"]] = props.get("gbif_kingdom", "")
                self.partners[row["node_id"]] = (
                    (props.get("group") or "") if row["node_type"] == "organism" else (props.get("gbif_family") or ""))
        self.countries = {r["country_iso2"]: (r["country"], r["continent"]) for r in rows(folder, "country_regions")}
        self.entities = {r["entity_id"]: (r["label"], r["region"]) for r in rows(folder, "morph_entities")}
        self.subparts = {r["subpart_id"]: r["label"] for r in rows(folder, "morph_subparts")}
        self.attributes = {r["attribute_id"]: r["label"] for r in rows(folder, "morph_attributes")}
        self.characters = {r["character_id"]: (r["entity_id"], r["subpart_id"], r["attribute_id"])
                           for r in rows(folder, "morph_characters")}

    def character(self, character_id):
        """(body part, region, "interstriae colour") of a character."""
        known = self.characters.get(character_id)
        if known is None:   # comparisons name a character that is on no list: elytra.interstriae.width
            parts = character_id.split(".")
            known = (parts[0], parts[1] if len(parts) > 2 else "", parts[-1])
        entity, subpart, attribute = known
        label, region = self.entities.get(entity, (entity.replace("_", " "), ""))
        words = [self.subparts.get(subpart, subpart.replace("_", " ")).split(" (")[0] if subpart else "",
                 self.attributes.get(attribute, attribute.replace("_", " ")).split(" (")[0]]
        return label.split(" (")[0], region, " ".join(w for w in words if w)


def describe(row, look):
    """The part of a fact that is shown: {label, group, region, aspect, sex}, from a row of facts.csv."""
    predicate, target = row["predicate"], row["object"]
    out = {"label": row["object_label"], "group": "", "region": "", "aspect": "", "sex": ""}
    said = "; ".join(r for r in row["relations"].split("; ") if r not in PLAIN)
    if predicate in ("has_character_state", "has_character_value", "has_comparison"):
        out["group"], out["region"], out["aspect"] = look.character(row["relations"])
        sex = SEX.search(row["statement"])
        out["sex"] = sex.group(1) if sex else ""
        if predicate == "has_character_value":
            parts = row["measurement"].split("|")
            out["label"] = span(*parts[3:5], parts[2]) if len(parts) == 5 else row["object_label"]
            if row["statement"].removesuffix(f" ({out['sex']})").endswith(" mm"):
                out["label"] += " mm"
        elif predicate == "has_comparison":
            out["aspect"] = "comparison"
            out["label"] = (row["object_label"].replace(", ", " ").replace(" is greater than ", " > ")
                            .replace(" is less than ", " < ").replace(" is equal to ", " = "))
    elif predicate in SIZE_WORDS:
        out["aspect"] = SIZE_WORDS[predicate]
    elif predicate == "has_measurement":
        dimension, sex, value, low, high = (row["measurement"].split("|") + [""] * 5)[:5]
        out["label"] = f"{span(low, high, value)} mm"
        out["aspect"] = dimension.replace("_", " ")
        out["sex"] = sex if sex in ("female", "male") else ""
    elif SECTIONS[predicate] == S.PLACES:
        kind, _, code = target.partition(":")
        country, continent = look.countries.get(code.split("-")[0], ("", ""))
        out["group"], out["region"], out["aspect"] = country or row["object_label"], continent, said.replace("_", " ")
        if kind == "country" and country:
            out["label"] = country
        elif kind == "subdivision":
            out["label"] = subdivision_names().get(code, code)
        # Neither says the beetle lives there, so they are not listed with the continents
        if predicate == "intercepted_in":
            out["region"], out["aspect"] = INTERCEPTED, ""
        elif predicate == "regulated_in":
            out["region"] = REGULATED
    else:
        out["group"] = look.partners.get(target, "")
        out["aspect"] = said
        if predicate == "recorded_on_plant":
            out["aspect"] = said or "recorded on the plant"
        elif predicate in ("not_a_host", "not_associated_with"):
            out["aspect"] = "not a host" if predicate == "not_a_host" else "not associated"
    return out


def where(row):
    """Where in the source: "p. 12", "section 4", "abstract"... from a row of evidence.csv."""
    text = row["locator"].split(" (")[0]
    page = text.removeprefix("p. ")
    if page.startswith("sec") and page[3:].isdigit():
        return f"section {page[3:]}"
    if page.startswith("title"):
        return "abstract"
    # Some books give their year where the page should be
    return "" if number(page) and number(page) == number(row["year"]) else text


def section_of(row, look):
    if row["predicate"] == "not_associated_with" and look.kingdom.get(row["object"]) == "Fungi":
        return S.FUNGI
    return SECTIONS[row["predicate"]]


def facts(folder, look):
    """Tuples in FACT_COLUMNS order."""
    for row in rows(folder, "facts"):
        if row["predicate"] not in SECTIONS:
            raise LoadError(f"The release has a kind of fact the site does not know yet: {row['predicate']}. Nothing was changed.")
        shown = describe(row, look)
        target = row["relations"] if row["predicate"] in ("has_character_state", "has_character_value") else row["object"]
        yield (row["fact_id"], row["subject"], section_of(row, look), row["predicate"], target,
               shown["label"] or row["statement"],
               shown["group"], shown["region"], shown["aspect"], shown["sex"], row["statement"], row["level"],
               number(row["n_independent"]) or 0, number(row["n_disputing"]) or 0, true(row["disputed"]), True)


def dna(folder):
    """The DNA records are links in the release, not facts: (fact tuple, link)."""
    for row in rows(folder, "edges"):
        if row["predicate"] not in DNA:
            continue
        props = json.loads(row["props"] or "{}")
        name = row["object"].split(":", 1)[-1]
        label = f"{DNA[row['predicate']]} {name}".strip()
        n = number(props.get("n_records"))
        aspect = f"{n} sequence{'' if n == 1 else 's'}" if n else ""
        yield (f"dna:{row['subject']}:{row['object']}", row["subject"], S.DNA, row["predicate"], row["object"], label,
               "", "", aspect, "", "", "", 0, 0, False, True), row


FACT_COLUMNS = ["fact_id", "subject", "section", "predicate", "target", "label", "group", "region", "aspect", "sex",
                "statement", "level", "works", "against", "disputed", "in_release"]
SOURCE_COLUMNS = ["source_id", "citation", "year", "doi", "url", "kind"]
EVIDENCE_COLUMNS = ["fact_id", "source_id", "supports", "url", "year", "where", "relation", "second_hand", "by_computer"]


def copy(cursor, table, columns, lines):
    """COPY tuples into a table; far faster than INSERT for a million rows. Returns how many."""
    n = 0
    with tempfile.TemporaryFile("w+", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, quoting=csv.QUOTE_NONNUMERIC)
        for line in lines:
            writer.writerow(["\\N" if v is None else v for v in line])
            n += 1
        f.seek(0)
        names = ", ".join(f'"{c}"' for c in columns)
        cursor.cursor.copy_expert(
            f"""COPY {table} ({names}) FROM STDIN WITH (FORMAT csv, NULL '\\N', FORCE_NULL ({names}))""", f)
    return n


def upsert(cursor, table, key, columns, lines):
    """Load into a temporary table, then add new rows and update the ones that are there."""
    cursor.execute(f"DROP TABLE IF EXISTS new_{table}")
    cursor.execute(f"CREATE TEMP TABLE new_{table} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
    n = copy(cursor, f"new_{table}", columns, lines)
    names = ", ".join(f'"{c}"' for c in columns)
    update = ", ".join(f'"{c}" = EXCLUDED."{c}"' for c in columns if c != key)
    cursor.execute(f"INSERT INTO {table} ({names}) SELECT {names} FROM new_{table} "
                   f'ON CONFLICT ("{key}") DO UPDATE SET {update}')
    return n


def sides(row):
    """(topic, side a, side b) of a conflict, in words."""
    if row["kind"] == "status_native_vs_introduced":
        place = row["object"].split(":")[-1]
        return f"Status in {subdivision_names().get(place, row['object_name'])}", "native", "introduced"
    if row["kind"] == "different character state":
        return row["object_name"].replace(", ", " "), row["side_a_label"], row["side_b_label"]
    found = re.search(r"([\d.]+ mm) in one work,? against (.+?)(?:;|$)", row["summary"])
    return ("body length", found.group(1), found.group(2)) if found else (row["summary"], "", "")


def conflicts(folder):
    linked = defaultdict(lambda: {"a": [], "b": []})
    for row in rows(folder, "conflict_links"):
        if row["role"] in ("a", "b") and row["fact_id"] not in linked[row["conflict_id"]][row["role"]]:
            linked[row["conflict_id"]][row["role"]].append(row["fact_id"])
    for row in rows(folder, "conflicts"):
        if row["kind"] in CONFLICTS:
            topic, a, b = sides(row)
            both = linked[row["conflict_id"]]
            yield KnowledgeConflict(conflict_id=row["conflict_id"], subject=row["subject"], kind=row["kind"], topic=topic,
                                    side_a=a, side_b=b, facts_a=both["a"], facts_b=both["b"])


def descriptions(folder):
    """One row per taxon and publication that says what it looks like, however many passages were read from it."""
    found = {}
    for row in rows(folder, "descriptions"):
        original = true(row["is_original_description"])
        if not row["species_id"] or true(row["is_duplicate"]) or not (original or true(row["is_morphological"])):
            continue
        one = found.setdefault((row["species_id"], row["source_id"]), KnowledgeDescription(
            subject=row["species_id"], citation=plain(row["citation"]), year=number(row["pub_year"]), url=link(row["url"])))
        one.original = one.original or original
    return found.values()


def keys(folder):
    # A few keys are to something else, such as the mites found on a beetle
    others = {f"key:{r['key_uid']}" for r in rows(folder, "key_catalog") if not true(r["bark_beetle_key"])}
    found = {}
    for row in rows(folder, "species_keys"):
        if row["key_id"] in others:
            continue
        one = found.setdefault((row["species_id"], row["key_title"], row["citation"]), KnowledgeKey(
            subject=row["species_id"], title=row["key_title"], year=number(row["year"]), citation=plain(row["citation"]),
            url=link(row["url"])))
        one.complete = one.complete or true(row["complete_path"])
    return found.values()


def taxa(folder, glances, shared):
    members = defaultdict(dict)   # "genus:Ips" -> {species: its glance}
    daughter_groups = defaultdict(set)  # "tribe:Ipini" -> {"genus:Ips", ...}
    sizes = {r["valid_species_id"]: r for r in rows(folder, "size_estimates") if r["method"] == "measured"}
    for row in rows(folder, "species"):
        size = sizes.get(row["species_id"].split(":")[1], {})
        glance = glances.species(row["species_id"])
        if not is_placeholder_name(row.get("name")):
            present = [(rank, row[rank]) for rank in RANKS if row.get(rank)]
            for idx, (rank, name) in enumerate(present):
                parent_subj = f"{rank}:{name}"
                members[parent_subj][row["species_id"]] = glance
                for sub_rank, sub_name in present[idx + 1:]:
                    daughter_groups[parent_subj].add(f"{sub_rank}:{sub_name}")
        yield KnowledgeTaxon(subject=row["species_id"], name=row["name"], length_mm=decimal(size.get("est_mm")),
                             length_min=decimal(size.get("lo_mm")), length_max=decimal(size.get("hi_mm")),
                             glance=glance)
    for row in rows(folder, "higher_taxa"):
        species = members[row["node_id"]]
        d_groups = daughter_groups.get(row["node_id"])
        yield KnowledgeTaxon(subject=row["node_id"], name=row["name"], length_mm=decimal(row["size_median_mm"]),
                             length_min=decimal(row["size_min_mm"]), length_max=decimal(row["size_max_mm"]),
                             glance={
                                 **glances.group(row["node_id"], species.values()),
                                 "shared": shared.group(species, daughter_subjects=d_groups),
                             })


def replace(model, objects):
    model.objects.all().delete()
    return len(model.objects.bulk_create(objects, batch_size=2000))


def load(folder, version, say=lambda text: None):
    folder = Path(folder)
    missing = [t for t in TABLES if not (folder / f"{t}.csv.gz").exists()]
    if missing:
        raise LoadError(f"{folder} is not the data folder of a release. Missing: "
                        + ", ".join(f"{t}.csv.gz" for t in missing))
    look = Lookups(folder)
    fact_table, source_table, evidence_table = (m._meta.db_table for m in (KnowledgeFact, KnowledgeSource, KnowledgeEvidence))
    from . import knowledge_edits   # it uses this module
    with transaction.atomic(), connection.cursor() as cursor:
        shown = knowledge_edits.shown_before()
        say("Facts...")
        links, glances, shared = [], Glances(), Shared()
        shown_in = [FACT_COLUMNS.index(column) for column in COLUMNS]

        def all_facts():
            for fact in facts(folder, look):
                glances.add(fact)
                shared.add_row(tuple(fact[i] for i in shown_in))
                yield fact
            for fact, dna_link in dna(folder):
                links.append((fact[0], dna_link["source_id"], True, link(dna_link["url"]), None, "", "", False, False))
                yield fact

        n_facts = upsert(cursor, fact_table, "fact_id", FACT_COLUMNS, all_facts())
        if not n_facts:
            raise LoadError("The release has no facts; nothing was changed.")
        cursor.execute(f"UPDATE {fact_table} f SET in_release = FALSE WHERE in_release AND NOT by_people AND NOT EXISTS "
                       f"(SELECT 1 FROM new_{fact_table} n WHERE n.fact_id = f.fact_id)")
        hidden = cursor.rowcount
        say("The sources behind each fact...")
        kinds = {}   # paper, abstract, website, dataset...: the release says so on each record, not on the source

        supporting_ev_ids = set()
        disputing_ev_ids = set()

        def evidence():
            seen = set()   # a source read twice for one fact counts once
            places = {place.fact_id for one in glances.places.values() for place in one.values()}
            for r in rows(folder, "evidence"):
                kinds.setdefault(r["source_id"], r["source_kind"])
                is_support = r["role"] == "support"
                line = (r["fact_id"], r["source_id"], is_support)
                if line not in seen:
                    seen.add(line)
                    if is_support:
                        supporting_ev_ids.add(r["fact_id"])
                        if r["fact_id"] in places:
                            glances.source(r["fact_id"], r["relation"])
                    else:
                        disputing_ev_ids.add(r["fact_id"])
                    yield line + (link(r["url"]), number(r["year"]), where(r),
                                  "" if r["relation"] in PLAIN else r["relation"].replace("_", " "),
                                  true(r["is_second_hand"]), r["method"].startswith("llm"))
            yield from links

        names = ", ".join(f'"{c}"' for c in EVIDENCE_COLUMNS)
        cursor.execute(f"DROP TABLE IF EXISTS new_{evidence_table}")
        cursor.execute(f"CREATE TEMP TABLE new_{evidence_table} ON COMMIT DROP AS SELECT {names} FROM {evidence_table} LIMIT 0")
        copy(cursor, f"new_{evidence_table}", EVIDENCE_COLUMNS, evidence())
        n_sources = upsert(cursor, source_table, "source_id", SOURCE_COLUMNS, (
            (r["source_id"], plain(r["citation"]), number(r["year"]), r["doi"], link(r["url"]), kinds.get(r["source_id"], ""))
            for r in rows(folder, "sources")))
        cursor.execute(f"UPDATE {source_table} s SET by_people = FALSE FROM new_{source_table} n WHERE s.by_people AND s.source_id = n.source_id")
        # The sources of a hidden fact, and those people added, stay as they were; all others are the release's
        cursor.execute(f"DELETE FROM {evidence_table} e USING new_{fact_table} n WHERE e.fact_id = n.fact_id AND e.edit_id IS NULL")
        try:
            cursor.execute(f"INSERT INTO {evidence_table} ({names}) SELECT {names} FROM new_{evidence_table}")
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")   # otherwise this is only checked after the last step
        except IntegrityError as e:
            raise LoadError(f"The release names a fact or source that it does not have; nothing was changed. {e}")
        say("Keys, descriptions, disagreements...")
        conflict_objs = list(conflicts(folder))
        conflict_fids = {fid for c in conflict_objs for fid in (*c.facts_a, *c.facts_b) if fid}
        glances.mark_sourced(supporting_ev_ids)
        glances.mark_contested(disputing_ev_ids | conflict_fids)
        shared.mark_sourced(supporting_ev_ids)
        shared.mark_contested(disputing_ev_ids | conflict_fids)
        replace(KnowledgeTaxon, taxa(folder, glances, shared))
        replace(KnowledgeKey, keys(folder))
        replace(KnowledgeDescription, descriptions(folder))
        replace(KnowledgeConflict, conflict_objs)
        say("What people changed...")
        knowledge_edits.after_load(shown)
        release = KnowledgeRelease.objects.create(version=version, facts=n_facts, sources=n_sources)
        from . import knowledge_key_builder, taxonomy_cache
        taxonomy_cache.bump_facts_version(warm=False)
        transaction.on_commit(taxonomy_cache.bump_facts_version)
        knowledge_key_builder.bump_key_version(warm=False)
        transaction.on_commit(knowledge_key_builder.bump_key_version)
    with connection.cursor() as cursor:
        cursor.execute(f"ANALYZE {fact_table}, {evidence_table}")
    return release, hidden
