"""
Postgres COPY-backed edge-list CSV (.csv or .csv.gz) bulk facts loader.

Loads any flat collection of taxonomy facts, DNA links, descriptions, keys,
conflicts, and taxon size summaries from a single self-describing CSV into the
knowledge tables in either ``merge`` (add/update without hiding unrelated facts)
or ``replace`` (full release replacement, hiding absent release-only facts while
preserving user edits, votes, comments, and flags) mode.
"""
import csv
import gzip
import hashlib
import io
import json
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from django.db import IntegrityError, connection, transaction
from django.db.models import Count

from . import knowledge_load
from .knowledge_glance import LOOKS_ORDER, Glances
from .knowledge_models import (
    KnowledgeConflict,
    KnowledgeDescription,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeKey,
    KnowledgeRelease,
    KnowledgeSource,
    KnowledgeTaxon,
)
from .knowledge_shared import COLUMNS as SHARED_COLUMNS, Shared, is_placeholder_name
from .knowledge_words import DOI as DOI_RE, SENTENCES
from .models import Synonym, Taxon

S = KnowledgeFact.Section
RANKS = knowledge_load.RANKS
VALID_SUBJECT_PREFIXES = ("species", *RANKS)
VALID_MODES = ("merge", "replace")
VALID_SECTIONS = set(S.values)
VALID_LEVELS = {"", "high", "medium", "low", "doubted"}
VALID_SEXES = {"", "female", "male"}

META_PREDICATES = {
    "has_description",
    "has_key",
    "has_conflict",
    "has_size_summary",
}
FACT_PREDICATES = set(knowledge_load.SECTIONS)
DNA_PREDICATES = set(knowledge_load.DNA)
ALL_PREDICATES = FACT_PREDICATES | DNA_PREDICATES | META_PREDICATES

# Canonical column names and case-insensitive aliases
COLUMN_ALIASES = {
    "taxon_id": "taxon_id",
    "subject": "taxon_id",
    "taxon_name": "taxon_name",
    "predicate": "predicate",
    "relation": "predicate",
    "value": "value",
    "label": "value",
    "object_label": "value",
    "fact_id": "fact_id",
    "section": "section",
    "target": "target",
    "object": "target",
    "group": "group",
    "region": "region",
    "aspect": "aspect",
    "sex": "sex",
    "statement": "statement",
    "level": "level",
    "works": "works",
    "against": "against",
    "disputed": "disputed",
    "source_id": "source_id",
    "source_citation": "source_citation",
    "citation": "source_citation",
    "source_year": "source_year",
    "year": "source_year",
    "source_doi": "source_doi",
    "doi": "source_doi",
    "source_url": "source_url",
    "url": "source_url",
    "source_kind": "source_kind",
    "supports": "supports",
    "where": "where",
    "second_hand": "second_hand",
    "by_computer": "by_computer",
    "extra": "extra",
}

EVIDENCE_RELATION_PREDICATES = {
    "occurs_in",
    "has_host",
    "recorded_on_plant",
    "has_fungal_associate",
    "has_natural_enemy",
    "has_associated_organism",
}

EXTRA_SENTENCES = {
    "intercepted_in": "{name} was intercepted in {label}",
    "regulated_in": "{name} is regulated in {label}",
    "larger_than": "{name} is larger than {label}",
    "smaller_than": "{name} is smaller than {label}",
    "similar_size_to": "{name} is about the size of {label}",
    "has_sequences": "{name} has DNA sequences ({label})",
    "has_genome_assembly": "{name} has genome assembly ({label})",
    "has_reads_in": "{name} has sequencing reads ({label})",
}

EXAMPLE_COLUMNS = [
    "taxon_id", "taxon_name", "predicate", "value", "target", "group", "region",
    "aspect", "sex", "level", "source_citation", "source_year", "source_doi",
    "source_url", "where",
]

# Tiny synthetic 4-row template (no real KG data or counts)
EXAMPLE_ROWS = [
    {
        "taxon_id": "species:1001",
        "taxon_name": "Exampleus primus",
        "predicate": "has_host",
        "value": "Pinus example",
        "target": "gbif:1000001",
        "group": "Pinaceae",
        "region": "",
        "aspect": "breeding host",
        "sex": "",
        "level": "high",
        "source_citation": "Author A. (2024). Synthetic host record. Example Journal 1(1): 1-10.",
        "source_year": "2024",
        "source_doi": "10.1000/example.host",
        "source_url": "https://example.org/host-paper",
        "where": "p. 4",
    },
    {
        "taxon_id": "species:1001",
        "taxon_name": "Exampleus primus",
        "predicate": "occurs_in",
        "value": "Mexico",
        "target": "country:MX",
        "group": "Mexico",
        "region": "North America",
        "aspect": "native",
        "sex": "",
        "level": "medium",
        "source_citation": "Author B. (2023). Synthetic distribution note. Example Bulletin 2: 5-8.",
        "source_year": "2023",
        "source_doi": "",
        "source_url": "https://example.org/distribution",
        "where": "p. 6",
    },
    {
        "taxon_id": "species:1001",
        "taxon_name": "Exampleus primus",
        "predicate": "has_measurement",
        "value": "2.1-2.4 mm",
        "target": "",
        "group": "",
        "region": "",
        "aspect": "body length",
        "sex": "female",
        "level": "medium",
        "source_citation": "Author A. (2024). Synthetic host record. Example Journal 1(1): 1-10.",
        "source_year": "2024",
        "source_doi": "10.1000/example.host",
        "source_url": "https://example.org/host-paper",
        "where": "p. 2",
    },
    {
        "taxon_id": "species:1001",
        "taxon_name": "Exampleus primus",
        "predicate": "has_character_state",
        "value": "flat",
        "target": "frons.shape",
        "group": "frons",
        "region": "head",
        "aspect": "shape",
        "sex": "",
        "level": "high",
        "source_citation": "Author A. (2024). Synthetic host record. Example Journal 1(1): 1-10.",
        "source_year": "2024",
        "source_doi": "10.1000/example.host",
        "source_url": "https://example.org/host-paper",
        "where": "p. 3",
    },
]

MAX_UNPACKED_DEFAULT = 4 * 1024 * 1024 * 1024  # 4 GiB
CHUNK = 500


class EdgeCSVError(knowledge_load.LoadError):
    """Validation or parsing failure for an edge-list CSV upload."""

    def __init__(self, message, code="unreadable_csv"):
        super().__init__(message)
        self.code = code


class _ByteBudgetStream(io.RawIOBase):
    """Stream wrapper enforcing a hard decompressed byte budget."""

    def __init__(self, wrapped, limit):
        self._wrapped = wrapped
        self._limit = limit
        self._seen = 0

    def readable(self):
        return True

    def read(self, size=-1):
        data = self._wrapped.read(size)
        self._seen += len(data)
        if self._seen > self._limit:
            raise EdgeCSVError("Unpacked data exceeds the size limit.", code="unpacked_too_large")
        return data

    def readinto(self, b):
        n = self._wrapped.readinto(b)
        if n:
            self._seen += n
            if self._seen > self._limit:
                raise EdgeCSVError("Unpacked data exceeds the size limit.", code="unpacked_too_large")
        return n


def example_csv_bytes():
    """Return a tiny 4-row UTF-8 synthetic edge-list CSV template."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=EXAMPLE_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(EXAMPLE_ROWS)
    return buf.getvalue().encode("utf-8")


def normalize_header(raw_columns):
    """Map raw CSV column names to canonical names; raise EdgeCSVError on unknown/duplicate/missing columns."""
    if not raw_columns or not any((c or "").strip() for c in raw_columns):
        raise EdgeCSVError("The CSV file is empty or missing a header row.", code="empty_csv")

    canonical = []
    seen = set()
    unknown = []
    for raw in raw_columns:
        key = re.sub(r"[\s-]+", "_", (raw or "").strip().lower())
        if not key:
            canonical.append("")
            continue
        mapped = COLUMN_ALIASES.get(key)
        if mapped is None:
            unknown.append(raw.strip())
            continue
        if mapped in seen:
            raise EdgeCSVError(f"Duplicate column '{mapped}' in CSV header.", code="duplicate_columns")
        seen.add(mapped)
        canonical.append(mapped)

    if unknown:
        raise EdgeCSVError(f"Unknown column(s): {', '.join(unknown[:5])}.", code="bad_columns")

    if ("taxon_id" not in seen and "taxon_name" not in seen) or "predicate" not in seen or "value" not in seen:
        raise EdgeCSVError(
            "CSV must include predicate, value, and taxon_id (or taxon_name) columns.",
            code="missing_columns",
        )
    return canonical


def _open_csv_reader(path, *, is_gzip, max_unpacked_bytes):
    """Context manager yielding (raw_fh, gz_fh, text_fh, csv.reader) with byte budget enforcement."""
    csv.field_size_limit(2 ** 27)
    raw = open(path, "rb")
    gz = None
    try:
        stream = raw
        if is_gzip:
            gz = gzip.GzipFile(fileobj=raw, mode="rb")
            stream = gz
        guarded = io.BufferedReader(_ByteBudgetStream(stream, max_unpacked_bytes))
        text = io.TextIOWrapper(guarded, encoding="utf-8-sig", newline="")
        return raw, gz, text, csv.reader(text)
    except Exception:
        if gz is not None:
            try:
                gz.close()
            except Exception:
                pass
        raw.close()
        raise


def _close_handles(*handles):
    for fh in handles:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass


def quick_validate(path, *, is_gzip=False, max_unpacked_bytes=MAX_UNPACKED_DEFAULT):
    """
    Fast O(1)-memory validation run synchronously during the HTTP upload request:
    checks gzip/UTF-8 readability, header columns, required columns, at least one
    non-empty data row, and that the first data row's predicate is recognized.
    """
    raw = gz = text = None
    try:
        raw, gz, text, reader = _open_csv_reader(path, is_gzip=is_gzip, max_unpacked_bytes=max_unpacked_bytes)
        header = next(reader, None)
        canonical = normalize_header(header)
        pred_idx = canonical.index("predicate")

        first_row = None
        for row in reader:
            if any((cell or "").strip() for cell in row):
                first_row = row
                break
        if first_row is None:
            raise EdgeCSVError("The CSV file contains no data rows.", code="empty_csv")

        first_pred = (first_row[pred_idx] if pred_idx < len(first_row) else "").strip().lower()
        if first_pred and first_pred not in ALL_PREDICATES:
            raise EdgeCSVError(f"Unrecognized predicate '{first_pred}'.", code="unknown_predicate")
    except EdgeCSVError:
        raise
    except (gzip.BadGzipFile, OSError, EOFError, UnicodeDecodeError, csv.Error) as exc:
        raise EdgeCSVError(f"Could not read CSV file: {exc}", code="unreadable_csv") from exc
    finally:
        _close_handles(text, gz, raw)

    return {
        "format": "edge_csv_gz" if is_gzip else "edge_csv",
        "columns": [c for c in canonical if c],
        "ok": True,
    }


def _safe_url(raw):
    url = (raw or "").strip()
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return ""
    return url if url.lower().startswith(("https://", "http://")) else ""


def _clean_doi(raw):
    text = (raw or "").strip()
    if not text:
        return ""
    match = DOI_RE.match(text)
    if match:
        return match.group(1).rstrip(".,;").lower()
    return text[:255]


def _safe_smallint(raw):
    val = knowledge_load.number(raw)
    if val is None or val < -32768 or val > 32767:
        return None
    return val


def _optional_nonneg_int(raw, row_num, field_name):
    text = (raw or "").strip()
    if not text:
        return None
    val = knowledge_load.number(text)
    if val is None or val < 0:
        raise EdgeCSVError(f"Row {row_num}: '{field_name}' must be a non-negative integer.", code="unreadable_csv")
    return val


def _optional_bool(raw):
    text = (raw or "").strip().lower()
    if not text:
        return None
    return text in ("true", "1", "yes")


def make_fact_id(subject, predicate, target, label, group, region, aspect, sex):
    """Deterministic 21-char fact_id so re-uploading the same CSV is idempotent."""
    payload = "\x1f".join((subject, predicate, target, label, group, region, aspect, sex))
    return "edge:" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def derive_source_id(raw_source_id, doi, url, citation):
    if raw_source_id:
        return raw_source_id[:300]
    if doi:
        return f"doi:{doi}"[:300]
    if url:
        return "src:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    if citation:
        return "src:" + hashlib.sha1(citation.lower().encode("utf-8")).hexdigest()[:20]
    return ""


def generate_statement(name, predicate, label, group, aspect, sex):
    """Auto-generate a clean sentence when statement is blank."""
    subject_name = name or "This taxon"
    if predicate == "has_comparison":
        base = f"{subject_name} {group}: {label}" if group else f"{subject_name}: {label}"
        return f"{base} ({sex})" if sex else base
    if predicate in SENTENCES:
        parts = {"label": label, "group": group, "aspect": aspect, "sex": sex}
        if predicate.startswith("has_character"):
            details = [sex]
        elif predicate in ("not_a_host", "not_associated_with", "recorded_on_plant"):
            details = [aspect if aspect not in ("not a host", "not associated", "recorded on the plant") else "", sex]
        else:
            details = [aspect, sex]
        detail_str = ", ".join(d for d in details if d)
        return SENTENCES[predicate].format(name=subject_name, **parts) + (f" ({detail_str})" if detail_str else "")
    if predicate in EXTRA_SENTENCES:
        base = EXTRA_SENTENCES[predicate].format(name=subject_name, label=label)
        if predicate in knowledge_load.SIZE_WORDS:
            details = [sex]
        else:
            details = [aspect, sex]
        detail_str = ", ".join(d for d in details if d)
        return base + (f" ({detail_str})" if detail_str else "")
    return label


class _TaxonLookup:
    """Fast in-memory lookup from Taxon (+ lazy Synonym fallback) for taxon_id / taxon_name resolution."""

    def __init__(self):
        self.species_rows = list(Taxon.objects.values_list("valid_species_id", "scientific_name", *RANKS))
        self.names = {}
        self._by_name = {}
        self._synonyms = None

        for idx, rank in enumerate(RANKS, 2):
            for rank_name in {row[idx] for row in self.species_rows if row[idx]}:
                subj = f"{rank}:{rank_name}"
                self.names[subj] = rank_name
                self._by_name.setdefault(rank_name.lower(), subj)

        for sid, sci_name, *_ in self.species_rows:
            subj = f"species:{sid}"
            self.names[subj] = sci_name or sid
            if sci_name:
                key = sci_name.lower()
                existing = self._by_name.get(key, "")
                self._by_name[key] = None if existing is None or existing.startswith("species:") else subj

    def _lookup_name(self, name, row_num):
        key = name.lower()
        found = self._by_name.get(key, "")
        if found == "":
            if self._synonyms is None:
                self._synonyms = defaultdict(set)
                for old_name, sid in Synonym.objects.values_list("described_scientific_name", "taxon__valid_species_id"):
                    if old_name and sid:
                        self._synonyms[old_name.lower()].add(sid)
            sids = self._synonyms.get(key, ())
            if len(sids) == 1:
                found = f"species:{next(iter(sids))}"
            elif sids:
                found = None
        if found == "":
            raise EdgeCSVError(f"Row {row_num}: unknown taxon_name '{name}'.", code="unreadable_csv")
        if found is None:
            raise EdgeCSVError(
                f"Row {row_num}: taxon_name '{name}' matches multiple taxa; provide taxon_id.",
                code="unreadable_csv",
            )
        return found

    def resolve(self, raw_id, raw_name, row_num):
        raw_id = (raw_id or "").strip()
        raw_name = (raw_name or "").strip()
        if raw_id:
            if ":" in raw_id:
                prefix, _, rest = raw_id.partition(":")
                prefix = prefix.strip().lower()
                rest = rest.strip()
                if prefix not in VALID_SUBJECT_PREFIXES or not rest:
                    raise EdgeCSVError(f"Row {row_num}: invalid taxon_id '{raw_id}'.", code="unreadable_csv")
                subject = f"{prefix}:{rest}"[:120]
            else:
                subject = f"species:{raw_id}"[:120]
            display = raw_name or self.names.get(subject) or subject.partition(":")[2]
            return subject, display[:255]
        if raw_name:
            subject = self._lookup_name(raw_name, row_num)
            display = self.names.get(subject) or raw_name
            return subject, display[:255]
        raise EdgeCSVError(f"Row {row_num}: missing both taxon_id and taxon_name.", code="unreadable_csv")


def _copy_file(cursor, table, columns, tmp_file, *, force_null_cols=()):
    tmp_file.seek(0)
    names = ", ".join(f'"{c}"' for c in columns)
    force_clause = ""
    if force_null_cols:
        fn = ", ".join(f'"{c}"' for c in force_null_cols)
        force_clause = f", FORCE_NULL ({fn})"
    cursor.cursor.copy_expert(
        f"COPY {table} ({names}) FROM STDIN WITH (FORMAT csv, NULL '\\N'{force_clause})",
        tmp_file,
    )


def _merge_descriptions(descriptions_map):
    if not descriptions_map:
        return
    subjects = {subj for subj, _, _, _ in descriptions_map}
    existing = {}
    for obj in KnowledgeDescription.objects.filter(subject__in=subjects):
        existing[(obj.subject, obj.citation, obj.year, obj.url)] = obj
    to_create = []
    to_update = []
    for key, original in descriptions_map.items():
        subj, citation, year, url = key
        found = existing.get(key)
        if found is None:
            to_create.append(KnowledgeDescription(
                subject=subj, citation=citation, year=year, url=url, original=original,
            ))
        elif original and not found.original:
            found.original = True
            to_update.append(found)
    if to_create:
        KnowledgeDescription.objects.bulk_create(to_create, batch_size=2000)
    if to_update:
        KnowledgeDescription.objects.bulk_update(to_update, ["original"], batch_size=CHUNK)


def _merge_keys(keys_map):
    if not keys_map:
        return
    subjects = {subj for subj, _, _ in keys_map}
    existing = {}
    for obj in KnowledgeKey.objects.filter(subject__in=subjects):
        existing[(obj.subject, obj.title, obj.citation)] = obj
    to_create = []
    to_update = []
    for (subj, title, citation), info in keys_map.items():
        year, url, complete = info
        found = existing.get((subj, title, citation))
        if found is None:
            to_create.append(KnowledgeKey(
                subject=subj, title=title, year=year, citation=citation, url=url, complete=complete,
            ))
        else:
            changed = False
            if complete and not found.complete:
                found.complete = True
                changed = True
            if year is not None and found.year is None:
                found.year = year
                changed = True
            if url and not found.url:
                found.url = url
                changed = True
            if changed:
                to_update.append(found)
    if to_create:
        KnowledgeKey.objects.bulk_create(to_create, batch_size=2000)
    if to_update:
        KnowledgeKey.objects.bulk_update(to_update, ["complete", "year", "url"], batch_size=CHUNK)


def _merge_conflicts(conflicts_map):
    if not conflicts_map:
        return
    KnowledgeConflict.objects.bulk_create(
        list(conflicts_map.values()),
        batch_size=2000,
        update_conflicts=True,
        unique_fields=["conflict_id"],
        update_fields=["subject", "kind", "topic", "side_a", "side_b", "facts_a", "facts_b"],
    )


def _rebuild_all_taxa(lookup, size_summaries, subject_names):
    """Replace mode: rebuild KnowledgeTaxon (lengths, glance, shared) across all in_release facts."""
    glances, shared = Glances(), Shared()
    shared_idx = [knowledge_load.FACT_COLUMNS.index(col) for col in SHARED_COLUMNS]
    place_fact_ids = set()
    active_subjects = set()

    fact_qs = KnowledgeFact.objects.filter(in_release=True).values_list(*knowledge_load.FACT_COLUMNS)
    for row in fact_qs.iterator(chunk_size=5000):
        active_subjects.add(row[1])
        if row[3] != "occurs_in" or ":" in row[4]:
            glances.add(row)
        shared.add_row(tuple(row[i] for i in shared_idx))
        if row[3] == "occurs_in" and ":" in row[4]:
            place_fact_ids.add(row[0])

    supporting_fids = set(
        KnowledgeEvidence.objects.filter(fact__in_release=True, supports=True)
        .values_list("fact_id", flat=True)
        .distinct()
    )
    disputing_fids = set(
        KnowledgeEvidence.objects.filter(fact__in_release=True, supports=False)
        .values_list("fact_id", flat=True)
        .distinct()
    )
    conflict_fids = {
        fid
        for fa, fb in KnowledgeConflict.objects.values_list("facts_a", "facts_b")
        for fid in (*(fa or ()), *(fb or ()))
        if fid
    }
    glances.mark_sourced(supporting_fids)
    glances.mark_contested(disputing_fids | conflict_fids)
    shared.mark_sourced(supporting_fids)
    shared.mark_contested(disputing_fids | conflict_fids)

    if place_fact_ids:
        ev_qs = KnowledgeEvidence.objects.filter(
            fact_id__in=place_fact_ids, supports=True,
        ).values_list("fact_id", "relation")
        for fid, rel in ev_qs.iterator(chunk_size=5000):
            glances.source(fid, rel)

    members = defaultdict(dict)
    daughter_groups = defaultdict(set)
    taxa_objects = []
    seen_subjects = set()

    for sid, sci_name, *ranks in lookup.species_rows:
        subj = f"species:{sid}"
        seen_subjects.add(subj)
        glance = glances.species(subj)
        if not is_placeholder_name(sci_name):
            present = [(rank, rname) for rank, rname in zip(RANKS, ranks) if rname]
            for idx, (rank, rname) in enumerate(present):
                parent_subj = f"{rank}:{rname}"
                members[parent_subj][subj] = glance
                for sub_rank, sub_name in present[idx + 1:]:
                    daughter_groups[parent_subj].add(f"{sub_rank}:{sub_name}")
        sz = size_summaries.get(subj, (None, None, None))
        taxa_objects.append(KnowledgeTaxon(
            subject=subj,
            name=(sci_name or subject_names.get(subj) or sid)[:255],
            length_mm=sz[0],
            length_min=sz[1],
            length_max=sz[2],
            glance=glance,
        ))

    # Any species in CSV / active facts not listed in Taxon
    for subj in sorted(active_subjects | set(size_summaries)):
        if subj in seen_subjects or not subj.startswith("species:"):
            continue
        seen_subjects.add(subj)
        glance = glances.species(subj)
        sz = size_summaries.get(subj, (None, None, None))
        taxa_objects.append(KnowledgeTaxon(
            subject=subj,
            name=(subject_names.get(subj) or subj.partition(":")[2])[:255],
            length_mm=sz[0],
            length_min=sz[1],
            length_max=sz[2],
            glance=glance,
        ))

    # Higher taxa from Taxon hierarchy + any directly referenced higher taxa
    higher_subjects = sorted(
        set(members)
        | {s for s in (active_subjects | set(size_summaries)) if not s.startswith("species:")}
    )
    for subj in higher_subjects:
        if subj in seen_subjects:
            continue
        seen_subjects.add(subj)
        species_boxes = members.get(subj, {})
        sz = size_summaries.get(subj, (None, None, None))
        taxa_objects.append(KnowledgeTaxon(
            subject=subj,
            name=(lookup.names.get(subj) or subject_names.get(subj) or subj.partition(":")[2])[:255],
            length_mm=sz[0],
            length_min=sz[1],
            length_max=sz[2],
            glance={
                **glances.group(subj, species_boxes.values()),
                "shared": shared.group(species_boxes, daughter_subjects=daughter_groups.get(subj)),
            },
        ))

    knowledge_load.replace(KnowledgeTaxon, taxa_objects)


def _refresh_merged_taxa(affected_subjects, affected_looks, size_summaries, subject_names, lookup):
    """Merge mode: update size summaries and recompute glance & shared only for affected taxa + ancestor groups."""
    from . import knowledge_edits

    if not affected_subjects:
        return

    existing_taxa = KnowledgeTaxon.objects.in_bulk(affected_subjects)
    to_create = []
    to_update_sizes = []
    for subj in sorted(affected_subjects):
        sz = size_summaries.get(subj)
        taxon = existing_taxa.get(subj)
        if taxon is None:
            taxon = KnowledgeTaxon(
                subject=subj,
                name=(lookup.names.get(subj) or subject_names.get(subj) or subj.partition(":")[2])[:255],
                length_mm=sz[0] if sz else None,
                length_min=sz[1] if sz else None,
                length_max=sz[2] if sz else None,
                glance={},
            )
            to_create.append(taxon)
            existing_taxa[subj] = taxon
        elif sz is not None:
            taxon.length_mm, taxon.length_min, taxon.length_max = sz
            to_update_sizes.append(taxon)

    if to_create:
        KnowledgeTaxon.objects.bulk_create(to_create, batch_size=CHUNK, ignore_conflicts=True)
    if to_update_sizes:
        KnowledgeTaxon.objects.bulk_update(
            to_update_sizes, ["length_mm", "length_min", "length_max"], batch_size=CHUNK,
        )

    # Recompute species glances for affected species.
    # For full/large datasets (>= 500 species), a single streaming rebuild pass is much faster
    # while still preserving size summaries for any untouched taxa.
    affected_species = sorted(s for s in affected_subjects if s.startswith("species:"))
    if len(affected_species) >= 500:
        merged_sizes = {
            subj: (l_mm, l_min, l_max)
            for subj, l_mm, l_min, l_max in KnowledgeTaxon.objects.values_list(
                "subject", "length_mm", "length_min", "length_max",
            )
            if l_mm is not None or l_min is not None or l_max is not None
        }
        merged_sizes.update(size_summaries)
        _rebuild_all_taxa(lookup, merged_sizes, subject_names)
        return

    usual_looks = None
    for start in range(0, len(affected_species), CHUNK):
        batch = affected_species[start:start + CHUNK]
        contested_ids, sourced_ids = knowledge_edits._live_contested_and_sourced(batch)
        glances = Glances(contested_fact_ids=contested_ids, sourced_fact_ids=sourced_ids)
        place_fact_ids = set()
        has_looks = False
        for row in KnowledgeFact.objects.filter(
            subject__in=batch, in_release=True,
        ).values_list(*knowledge_load.FACT_COLUMNS):
            if row[3] != "occurs_in" or ":" in row[4]:
                glances.add(row)
            if row[3] == "occurs_in" and ":" in row[4]:
                place_fact_ids.add(row[0])
            if row[3] == "has_character_state" and row[4] in LOOKS_ORDER:
                has_looks = True
        if place_fact_ids:
            for fid, rel in KnowledgeEvidence.objects.filter(
                fact_id__in=place_fact_ids, supports=True,
            ).values_list("fact_id", "relation"):
                glances.source(fid, rel)
        if has_looks:
            if usual_looks is None:
                usual_looks = Counter({
                    (target, label): n
                    for target, label, n in KnowledgeFact.objects.filter(
                        predicate="has_character_state", target__in=LOOKS_ORDER, in_release=True,
                    ).values_list("target", "label").annotate(n=Count("pk"))
                })
            glances.usual = usual_looks
        taxa_batch = KnowledgeTaxon.objects.in_bulk(batch)
        for subj in batch:
            taxa_batch[subj].glance = glances.species(subj)
        KnowledgeTaxon.objects.bulk_update(taxa_batch.values(), ["glance"], batch_size=CHUNK)

    # Recompute ancestor groups and any directly affected higher taxa
    knowledge_edits.refresh_groups(sorted(affected_subjects), sorted(affected_looks))


def load(path, version, *, mode="merge", is_gzip=None, say=lambda text: None, max_unpacked_bytes=MAX_UNPACKED_DEFAULT):
    """
    Stream and load an edge-list CSV (or .csv.gz) into the knowledge tables via Postgres COPY.
    Returns (release, hidden_count, facts_upserted, sources_upserted).
    """
    if mode not in VALID_MODES:
        raise EdgeCSVError(f"Invalid load mode '{mode}'.", code="invalid_mode")

    path = Path(path)
    if is_gzip is None:
        is_gzip = path.name.lower().endswith(".gz")

    say("Reading CSV rows...")
    lookup = _TaxonLookup()

    descriptions_map = {}   # (subject, citation, year, url) -> original bool
    keys_map = {}           # (subject, title, citation) -> [year, url, complete]
    conflicts_map = {}      # conflict_id -> KnowledgeConflict
    size_summaries = {}     # subject -> (length_mm, length_min, length_max)
    subject_names = {}      # subject -> display name
    affected_subjects = set()
    affected_looks = set()

    raw_fact_rows = 0
    raw_source_rows = 0
    raw_evidence_rows = 0

    facts_tmp = tempfile.TemporaryFile("w+", encoding="utf-8", newline="")
    sources_tmp = tempfile.TemporaryFile("w+", encoding="utf-8", newline="")
    evidence_tmp = tempfile.TemporaryFile("w+", encoding="utf-8", newline="")

    raw = gz = text = None
    try:
        facts_writer = csv.writer(facts_tmp, quoting=csv.QUOTE_NONNUMERIC)
        sources_writer = csv.writer(sources_tmp, quoting=csv.QUOTE_NONNUMERIC)
        evidence_writer = csv.writer(evidence_tmp, quoting=csv.QUOTE_NONNUMERIC)

        raw, gz, text, reader = _open_csv_reader(path, is_gzip=is_gzip, max_unpacked_bytes=max_unpacked_bytes)
        header = next(reader, None)
        canonical = normalize_header(header)
        col_index = {name: i for i, name in enumerate(canonical) if name}

        def get(cells, col):
            idx = col_index.get(col)
            if idx is None or idx >= len(cells):
                return ""
            return (cells[idx] or "").replace("\x00", "").strip()

        for row_num, cells in enumerate(reader, 2):
            if not any((c or "").strip() for c in cells):
                continue

            subject, display_name = lookup.resolve(get(cells, "taxon_id"), get(cells, "taxon_name"), row_num)
            subject_names.setdefault(subject, display_name)
            affected_subjects.add(subject)

            predicate = get(cells, "predicate").lower()
            if predicate not in ALL_PREDICATES:
                raise EdgeCSVError(f"Row {row_num}: unknown predicate '{predicate}'.", code="unknown_predicate")

            value = get(cells, "value")
            extra_raw = get(cells, "extra")
            extra = {}
            if extra_raw:
                try:
                    parsed = json.loads(extra_raw)
                except ValueError as exc:
                    raise EdgeCSVError(f"Row {row_num}: invalid JSON in 'extra' column.", code="unreadable_csv") from exc
                if not isinstance(parsed, dict):
                    raise EdgeCSVError(f"Row {row_num}: 'extra' column must be a JSON object.", code="unreadable_csv")
                extra = parsed

            # --- Metadata edge rows ---
            if predicate == "has_description":
                citation = knowledge_load.plain(value or get(cells, "source_citation"))
                if not citation:
                    raise EdgeCSVError(f"Row {row_num}: has_description requires 'value' (citation).", code="unreadable_csv")
                year = _safe_smallint(get(cells, "source_year"))
                url = _safe_url(get(cells, "source_url"))
                original = bool(extra.get("original"))
                key = (subject, citation, year, url)
                descriptions_map[key] = descriptions_map.get(key, False) or original
                continue

            if predicate == "has_key":
                title = value
                if not title:
                    raise EdgeCSVError(f"Row {row_num}: has_key requires 'value' (title).", code="unreadable_csv")
                citation = knowledge_load.plain(get(cells, "source_citation"))
                year = _safe_smallint(get(cells, "source_year"))
                url = _safe_url(get(cells, "source_url"))
                complete = bool(extra.get("complete"))
                key = (subject, title, citation)
                prev = keys_map.get(key)
                if prev is None:
                    keys_map[key] = [year, url, complete]
                else:
                    if prev[0] is None and year is not None:
                        prev[0] = year
                    if not prev[1] and url:
                        prev[1] = url
                    prev[2] = prev[2] or complete
                continue

            if predicate == "has_conflict":
                topic = value[:300]
                if not topic:
                    raise EdgeCSVError(f"Row {row_num}: has_conflict requires 'value' (topic).", code="unreadable_csv")
                kind = str(extra.get("kind") or "different character state")[:60]
                side_a = str(extra.get("side_a") or "")
                side_b = str(extra.get("side_b") or "")
                facts_a = extra.get("facts_a") or []
                facts_b = extra.get("facts_b") or []
                if not isinstance(facts_a, list) or not isinstance(facts_b, list):
                    raise EdgeCSVError(
                        f"Row {row_num}: has_conflict 'facts_a' and 'facts_b' must be JSON lists.",
                        code="unreadable_csv",
                    )
                cid = str(extra.get("conflict_id") or "").strip()[:120]
                if not cid:
                    cid_payload = "\x1f".join((subject, kind, topic, side_a, side_b))
                    cid = "conflict:" + hashlib.sha1(cid_payload.encode("utf-8")).hexdigest()[:16]
                conflicts_map[cid] = KnowledgeConflict(
                    conflict_id=cid,
                    subject=subject,
                    kind=kind,
                    topic=topic,
                    side_a=side_a,
                    side_b=side_b,
                    facts_a=[str(x) for x in facts_a],
                    facts_b=[str(x) for x in facts_b],
                )
                continue

            if predicate == "has_size_summary":
                l_mm = knowledge_load.decimal(extra.get("length_mm"))
                l_min = knowledge_load.decimal(extra.get("length_min"))
                l_max = knowledge_load.decimal(extra.get("length_max"))
                if l_mm is None and l_min is None and l_max is None and value:
                    l_mm = knowledge_load.decimal(value)
                size_summaries[subject] = (l_mm, l_min, l_max)
                continue

            # --- Standard fact & DNA rows ---
            if not value:
                raise EdgeCSVError(f"Row {row_num}: missing required 'value' for predicate '{predicate}'.", code="unreadable_csv")

            section = get(cells, "section").lower()
            if section:
                if section not in VALID_SECTIONS:
                    raise EdgeCSVError(f"Row {row_num}: invalid section '{section}'.", code="unreadable_csv")
            elif predicate in DNA_PREDICATES:
                section = S.DNA
            else:
                section = knowledge_load.SECTIONS[predicate]

            target = get(cells, "target")[:300]
            label = value[:500]
            group = get(cells, "group")[:160]
            region = get(cells, "region")[:40]
            aspect = get(cells, "aspect")[:400]
            sex = get(cells, "sex").lower()[:12]
            if sex not in VALID_SEXES:
                raise EdgeCSVError(f"Row {row_num}: 'sex' must be female, male, or blank.", code="unreadable_csv")
            level = get(cells, "level").lower()[:10]
            if level not in VALID_LEVELS:
                raise EdgeCSVError(f"Row {row_num}: invalid level '{level}'.", code="unreadable_csv")

            # Clean defaults matching knowledge_load.py conventions
            if predicate == "occurs_in" and target.startswith("country:") and not group:
                group = label[:160]
            elif predicate == "intercepted_in" and not region:
                region = knowledge_load.INTERCEPTED
            elif predicate == "regulated_in" and not region:
                region = knowledge_load.REGULATED
            elif predicate in knowledge_load.SIZE_WORDS and not aspect:
                aspect = knowledge_load.SIZE_WORDS[predicate]
            elif predicate == "recorded_on_plant" and not aspect:
                aspect = "recorded on the plant"
            elif predicate == "not_a_host" and not aspect:
                aspect = "not a host"
            elif predicate == "not_associated_with" and not aspect:
                aspect = "not associated"

            raw_fact_id = get(cells, "fact_id")
            if raw_fact_id:
                fact_id = (
                    raw_fact_id
                    if len(raw_fact_id) <= 80
                    else "edge:" + hashlib.sha1(raw_fact_id.encode("utf-8")).hexdigest()[:16]
                )
            else:
                fact_id = make_fact_id(subject, predicate, target, label, group, region, aspect, sex)

            statement = get(cells, "statement") or generate_statement(display_name, predicate, label, group, aspect, sex)
            works_given = _optional_nonneg_int(get(cells, "works"), row_num, "works")
            against_given = _optional_nonneg_int(get(cells, "against"), row_num, "against")
            disputed_given = _optional_bool(get(cells, "disputed"))

            facts_writer.writerow([
                fact_id, subject, section, predicate, target, label, group, region, aspect, sex,
                statement, level,
                "\\N" if works_given is None else works_given,
                "\\N" if against_given is None else against_given,
                "\\N" if disputed_given is None else disputed_given,
                row_num,
            ])
            raw_fact_rows += 1

            if predicate == "has_character_state":
                affected_looks.add(subject)

            # Optional source & evidence on this row
            raw_src_id = get(cells, "source_id")
            src_citation = knowledge_load.plain(get(cells, "source_citation"))
            src_doi = _clean_doi(get(cells, "source_doi"))[:255]
            src_url = _safe_url(get(cells, "source_url"))
            src_year = _safe_smallint(get(cells, "source_year"))
            src_kind = (get(cells, "source_kind") or "paper")[:40]

            source_id = derive_source_id(raw_src_id, src_doi, src_url, src_citation)
            if source_id:
                sources_writer.writerow([
                    source_id, src_citation,
                    "\\N" if src_year is None else src_year,
                    src_doi, src_url, src_kind, row_num,
                ])
                raw_source_rows += 1

                raw_supports = get(cells, "supports")
                supports = True if not raw_supports else knowledge_load.true(raw_supports)
                where_loc = get(cells, "where")[:120]
                ev_rel = str(extra.get("evidence_relation") or "").strip()[:160]
                if not ev_rel and predicate in EVIDENCE_RELATION_PREDICATES and aspect.lower() not in knowledge_load.PLAIN:
                    ev_rel = aspect.replace("_", " ")[:160]
                second_hand = knowledge_load.true(get(cells, "second_hand"))
                by_computer = knowledge_load.true(get(cells, "by_computer"))

                evidence_writer.writerow([
                    fact_id, source_id, supports, src_url,
                    "\\N" if src_year is None else src_year,
                    where_loc, ev_rel, second_hand, by_computer, row_num,
                ])
                raw_evidence_rows += 1

        if mode == "replace" and raw_fact_rows == 0:
            raise EdgeCSVError("The file has no facts; nothing was changed.", code="empty_csv")
        if raw_fact_rows == 0 and not (descriptions_map or keys_map or conflicts_map or size_summaries):
            raise EdgeCSVError("The file has no facts or metadata rows; nothing was changed.", code="empty_csv")

        fact_table = KnowledgeFact._meta.db_table
        source_table = KnowledgeSource._meta.db_table
        evidence_table = KnowledgeEvidence._meta.db_table

        from . import knowledge_edits

        with transaction.atomic(), connection.cursor() as cursor:
            shown = knowledge_edits.shown_before()
            n_facts = 0
            n_sources = 0
            hidden = 0

            if raw_fact_rows > 0:
                say("Loading facts via Postgres COPY...")
                cursor.execute("DROP TABLE IF EXISTS raw_edge_facts")
                cursor.execute("DROP TABLE IF EXISTS raw_edge_sources")
                cursor.execute("DROP TABLE IF EXISTS raw_edge_evidence")
                cursor.execute("DROP TABLE IF EXISTS new_edge_facts")
                cursor.execute("DROP TABLE IF EXISTS new_edge_sources")
                cursor.execute("DROP TABLE IF EXISTS new_edge_evidence")

                cursor.execute("""
                    CREATE TEMP TABLE raw_edge_facts (
                        fact_id varchar(80) NOT NULL,
                        subject varchar(120) NOT NULL,
                        section varchar(10) NOT NULL,
                        predicate varchar(40) NOT NULL,
                        target varchar(300) NOT NULL,
                        label varchar(500) NOT NULL,
                        "group" varchar(160) NOT NULL,
                        region varchar(40) NOT NULL,
                        aspect varchar(400) NOT NULL,
                        sex varchar(12) NOT NULL,
                        statement text NOT NULL,
                        level varchar(10) NOT NULL,
                        works_given integer,
                        against_given integer,
                        disputed_given boolean,
                        row_num integer NOT NULL
                    ) ON COMMIT DROP
                """)
                _copy_file(
                    cursor,
                    "raw_edge_facts",
                    [
                        "fact_id", "subject", "section", "predicate", "target", "label",
                        "group", "region", "aspect", "sex", "statement", "level",
                        "works_given", "against_given", "disputed_given", "row_num",
                    ],
                    facts_tmp,
                    force_null_cols=("works_given", "against_given", "disputed_given"),
                )

                cursor.execute("""
                    CREATE TEMP TABLE raw_edge_sources (
                        source_id varchar(300) NOT NULL,
                        citation text NOT NULL,
                        year smallint,
                        doi varchar(255) NOT NULL,
                        url text NOT NULL,
                        kind varchar(40) NOT NULL,
                        row_num integer NOT NULL
                    ) ON COMMIT DROP
                """)
                if raw_source_rows > 0:
                    _copy_file(
                        cursor,
                        "raw_edge_sources",
                        ["source_id", "citation", "year", "doi", "url", "kind", "row_num"],
                        sources_tmp,
                        force_null_cols=("year",),
                    )

                cursor.execute("""
                    CREATE TEMP TABLE raw_edge_evidence (
                        fact_id varchar(80) NOT NULL,
                        source_id varchar(300) NOT NULL,
                        supports boolean NOT NULL,
                        url text NOT NULL,
                        year smallint,
                        "where" varchar(120) NOT NULL,
                        relation varchar(160) NOT NULL,
                        second_hand boolean NOT NULL,
                        by_computer boolean NOT NULL,
                        row_num integer NOT NULL
                    ) ON COMMIT DROP
                """)
                if raw_evidence_rows > 0:
                    _copy_file(
                        cursor,
                        "raw_edge_evidence",
                        [
                            "fact_id", "source_id", "supports", "url", "year",
                            "where", "relation", "second_hand", "by_computer", "row_num",
                        ],
                        evidence_tmp,
                        force_null_cols=("year",),
                    )

                cursor.execute("""
                    CREATE TEMP TABLE new_edge_evidence ON COMMIT DROP AS
                    SELECT DISTINCT ON (fact_id, source_id, supports)
                           fact_id, source_id, supports, url, year, "where", relation, second_hand, by_computer
                    FROM raw_edge_evidence
                    ORDER BY fact_id, source_id, supports, (url = ''), (year IS NULL), ("where" = ''), row_num
                """)

                cursor.execute("""
                    CREATE TEMP TABLE new_edge_sources ON COMMIT DROP AS
                    SELECT DISTINCT ON (source_id)
                           source_id, citation, year, doi, url, kind
                    FROM raw_edge_sources
                    ORDER BY source_id, (citation = ''), (year IS NULL), (doi = ''), (url = ''), row_num
                """)

                cursor.execute("""
                    CREATE TEMP TABLE new_edge_facts ON COMMIT DROP AS
                    WITH ev_counts AS (
                        SELECT fact_id,
                               COUNT(DISTINCT source_id) FILTER (WHERE supports) AS auto_works,
                               COUNT(DISTINCT source_id) FILTER (WHERE NOT supports) AS auto_against
                        FROM new_edge_evidence
                        GROUP BY fact_id
                    ),
                    picked AS (
                        SELECT DISTINCT ON (fact_id)
                               fact_id, subject, section, predicate, target, label, "group", region, aspect, sex,
                               statement, level
                        FROM raw_edge_facts
                        ORDER BY fact_id, (statement = ''), (level = ''), (target = ''), ("group" = ''), (region = ''), row_num
                    ),
                    agg AS (
                        SELECT fact_id,
                               MAX(works_given) AS works_given,
                               MAX(against_given) AS against_given,
                               BOOL_OR(disputed_given) AS disputed_given,
                               BOOL_OR(works_given IS NOT NULL) AS has_explicit_works,
                               BOOL_OR(against_given IS NOT NULL) AS has_explicit_against,
                               BOOL_OR(disputed_given IS NOT NULL) AS has_explicit_disputed
                        FROM raw_edge_facts
                        GROUP BY fact_id
                    )
                    SELECT p.fact_id, p.subject, p.section, p.predicate, p.target, p.label, p."group", p.region,
                           p.aspect, p.sex, p.statement, p.level,
                           COALESCE(a.works_given, ev.auto_works, 0)::integer AS works,
                           COALESCE(a.against_given, ev.auto_against, 0)::integer AS against,
                           COALESCE(a.disputed_given, COALESCE(a.against_given, ev.auto_against, 0) > 0, FALSE) AS disputed,
                           TRUE AS in_release,
                           a.has_explicit_works,
                           a.has_explicit_against,
                           a.has_explicit_disputed
                    FROM picked p
                    JOIN agg a ON a.fact_id = p.fact_id
                    LEFT JOIN ev_counts ev ON ev.fact_id = p.fact_id
                """)

                fact_names = ", ".join(f'"{c}"' for c in knowledge_load.FACT_COLUMNS)
                fact_update = ", ".join(f'"{c}" = EXCLUDED."{c}"' for c in knowledge_load.FACT_COLUMNS if c != "fact_id")
                cursor.execute(
                    f"INSERT INTO {fact_table} ({fact_names}) "
                    f"SELECT {fact_names} FROM new_edge_facts "
                    f'ON CONFLICT ("fact_id") DO UPDATE SET {fact_update}'
                )
                n_facts = cursor.rowcount

                if mode == "replace":
                    cursor.execute(
                        f"UPDATE {fact_table} f SET in_release = FALSE "
                        f"WHERE in_release AND NOT by_people "
                        f"AND NOT EXISTS (SELECT 1 FROM new_edge_facts n WHERE n.fact_id = f.fact_id)"
                    )
                    hidden = cursor.rowcount

                say("Linking sources and evidence...")
                if raw_source_rows > 0:
                    cursor.execute(f"""
                        INSERT INTO {source_table} ("source_id", "citation", "year", "doi", "url", "kind")
                        SELECT source_id, citation, year, doi, url, kind FROM new_edge_sources
                        ON CONFLICT ("source_id") DO UPDATE SET
                            "citation" = CASE WHEN EXCLUDED."citation" <> '' THEN EXCLUDED."citation" ELSE {source_table}."citation" END,
                            "year" = COALESCE(EXCLUDED."year", {source_table}."year"),
                            "doi" = CASE WHEN EXCLUDED."doi" <> '' THEN EXCLUDED."doi" ELSE {source_table}."doi" END,
                            "url" = CASE WHEN EXCLUDED."url" <> '' THEN EXCLUDED."url" ELSE {source_table}."url" END,
                            "kind" = CASE WHEN EXCLUDED."kind" <> '' THEN EXCLUDED."kind" ELSE {source_table}."kind" END
                    """)
                    n_sources = cursor.rowcount
                    cursor.execute(
                        f"UPDATE {source_table} s SET by_people = FALSE "
                        f"FROM new_edge_sources n WHERE s.by_people AND s.source_id = n.source_id"
                    )

                ev_names = ", ".join(f'"{c}"' for c in knowledge_load.EVIDENCE_COLUMNS)
                try:
                    if mode == "replace":
                        cursor.execute(
                            f"DELETE FROM {evidence_table} e USING new_edge_facts n "
                            f"WHERE e.fact_id = n.fact_id AND e.edit_id IS NULL"
                        )
                        if raw_evidence_rows > 0:
                            cursor.execute(
                                f"INSERT INTO {evidence_table} ({ev_names}) "
                                f"SELECT {ev_names} FROM new_edge_evidence"
                            )
                    else:
                        if raw_evidence_rows > 0:
                            cursor.execute(f"""
                                UPDATE {evidence_table} e
                                SET url = CASE WHEN n.url <> '' THEN n.url ELSE e.url END,
                                    year = COALESCE(n.year, e.year),
                                    "where" = CASE WHEN n."where" <> '' THEN n."where" ELSE e."where" END,
                                    relation = CASE WHEN n.relation <> '' THEN n.relation ELSE e.relation END,
                                    second_hand = n.second_hand,
                                    by_computer = n.by_computer
                                FROM new_edge_evidence n
                                WHERE e.fact_id = n.fact_id
                                  AND e.source_id = n.source_id
                                  AND e.supports = n.supports
                                  AND e.edit_id IS NULL
                            """)
                            cursor.execute(f"""
                                INSERT INTO {evidence_table} ({ev_names})
                                SELECT n.fact_id, n.source_id, n.supports, n.url, n.year,
                                       n."where", n.relation, n.second_hand, n.by_computer
                                FROM new_edge_evidence n
                                WHERE NOT EXISTS (
                                    SELECT 1 FROM {evidence_table} e
                                    WHERE e.fact_id = n.fact_id
                                      AND e.source_id = n.source_id
                                      AND e.supports = n.supports
                                      AND e.edit_id IS NULL
                                )
                            """)
                        # Recompute works/against/disputed across merged release evidence when omitted
                        cursor.execute(f"""
                            UPDATE {fact_table} f
                            SET works = CASE WHEN n.has_explicit_works THEN n.works ELSE COALESCE(ev.cnt_sup, 0) END,
                                against = CASE WHEN n.has_explicit_against THEN n.against ELSE COALESCE(ev.cnt_dis, 0) END,
                                disputed = CASE
                                    WHEN n.has_explicit_disputed THEN n.disputed
                                    ELSE (CASE WHEN n.has_explicit_against THEN n.against ELSE COALESCE(ev.cnt_dis, 0) END) > 0
                                END
                            FROM new_edge_facts n
                            LEFT JOIN (
                                SELECT e.fact_id,
                                       COUNT(DISTINCT e.source_id) FILTER (WHERE e.supports) AS cnt_sup,
                                       COUNT(DISTINCT e.source_id) FILTER (WHERE NOT e.supports) AS cnt_dis
                                FROM {evidence_table} e
                                JOIN new_edge_facts nf ON nf.fact_id = e.fact_id
                                WHERE e.edit_id IS NULL
                                GROUP BY e.fact_id
                            ) ev ON ev.fact_id = n.fact_id
                            WHERE f.fact_id = n.fact_id
                              AND (NOT n.has_explicit_works OR NOT n.has_explicit_against OR NOT n.has_explicit_disputed)
                        """)
                    cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                except IntegrityError as exc:
                    raise EdgeCSVError(
                        "The CSV references a fact or source that could not be linked; nothing was changed.",
                        code="unreadable_csv",
                    ) from exc

            say("Updating keys, descriptions, conflicts...")
            if mode == "replace":
                knowledge_load.replace(
                    KnowledgeDescription,
                    [
                        KnowledgeDescription(subject=s, citation=c, year=y, url=u, original=orig)
                        for (s, c, y, u), orig in descriptions_map.items()
                    ],
                )
                knowledge_load.replace(
                    KnowledgeKey,
                    [
                        KnowledgeKey(subject=s, title=t, citation=c, year=info[0], url=info[1], complete=info[2])
                        for (s, t, c), info in keys_map.items()
                    ],
                )
                knowledge_load.replace(KnowledgeConflict, list(conflicts_map.values()))
            else:
                _merge_descriptions(descriptions_map)
                _merge_keys(keys_map)
                _merge_conflicts(conflicts_map)

            say("Refreshing taxon summaries...")
            if mode == "replace":
                _rebuild_all_taxa(lookup, size_summaries, subject_names)
            else:
                _refresh_merged_taxa(affected_subjects, affected_looks, size_summaries, subject_names, lookup)

            say("Preserving community edits...")
            knowledge_edits.after_load(shown)

            if mode == "replace":
                release_facts = n_facts
                release_sources = n_sources
            else:
                release_facts = KnowledgeFact.objects.filter(in_release=True).count()
                release_sources = KnowledgeSource.objects.count()
            release = KnowledgeRelease.objects.create(
                version=version, facts=release_facts, sources=release_sources,
            )
            from . import knowledge_key_builder, taxonomy_cache
            taxonomy_cache.bump_facts_version(warm=False)
            transaction.on_commit(taxonomy_cache.bump_facts_version)
            knowledge_key_builder.bump_key_version(warm=False)
            transaction.on_commit(knowledge_key_builder.bump_key_version)

        with connection.cursor() as cursor:
            cursor.execute(f"ANALYZE {fact_table}, {evidence_table}")

        return release, hidden, n_facts, n_sources
    except EdgeCSVError:
        raise
    except (gzip.BadGzipFile, OSError, EOFError, UnicodeDecodeError, csv.Error) as exc:
        raise EdgeCSVError(f"Could not read CSV file: {exc}", code="unreadable_csv") from exc
    finally:
        _close_handles(text, gz, raw, facts_tmp, sources_tmp, evidence_tmp)
