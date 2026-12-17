"""
Bulk upload of Morphology Alignments (body-part pin coordinates on specimen ROIs) under Taxonomy -> Data.

Supports CSV, CSV.gz, and JSON uploads that are 100% round-trip compatible with the Morphology alignments
scientific exports (``/game/morphology/export.csv`` and ``/game/morphology/export.json``), plus forgiving
header aliases. Validates every row in batches (zero N+1 queries), supports dry-run preview vs atomic apply,
rescores affected Morphology game answers, and clears Morphology caches.
"""
import csv
import gzip
import io
import json
import logging
import math
import re
import uuid
from collections import Counter, defaultdict

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import morph_game
from . import morph_game_rules as rules
from . import morph_game_scores as scores
from .areas import BULK_FACTS, LOAD_DATA, area_required
from .knowledge_models import KnowledgeFact
from .models import Beetles
from .morph_game_models import MorphGameAnswer, MorphPartConsensus

logger = logging.getLogger(__name__)

DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB (tracks settings.MAX_UPLOAD_SIZE_CSV)
MAX_DECOMPRESSED_BYTES = 50 * 1024 * 1024    # Hard cap against gzip decompression bombs
MAX_ROWS = 100_000
MAX_ERRORS_SHOWN = 25
LOOKUP_BATCH_SIZE = 2000
WRITE_BATCH_SIZE = 500
COORD_EPS = 1e-6

TEMPLATE_FIELDS = (
    "beetle_id",
    "body_part",
    "region",
    "x",
    "y",
    "not_visible",
    "curator_verified",
)

TEMPLATE_EXAMPLE_ROWS = (
    ("00000000-0000-0000-0000-000000000001", "pronotum", "thorax", "0.50", "0.35", "false", "true"),
    ("00000000-0000-0000-0000-000000000002", "frons", "head", "", "", "true", "true"),
)

# Priority-ordered canonical column aliases (round-trip compatible with morph_game.EXPORT_FIELDS).
FIELD_PRIORITIES = {
    "beetle_id": ("beetle_id", "roi_id", "specimen_id", "beetle_uuid", "id"),
    "body_part": ("body_part", "part", "part_name", "landmark", "structure", "anatomy", "group"),
    "region": ("region", "body_region", "anatomical_region"),
    "x": ("x", "pin_x_roi", "pin_x", "roi_x", "x_roi"),
    "y": ("y", "pin_y_roi", "pin_y", "roi_y", "y_roi"),
    "not_visible": ("not_visible", "is_not_visible", "hidden", "occluded"),
    "curator_verified": ("curator_verified", "verified", "gold", "is_curator_verified"),
    "spread": ("spread", "pin_spread"),
    "n_pins": ("n_pins",),
    "n_not_visible": ("n_not_visible",),
    "species_id": ("species_id",),
}

_TRUTHY = frozenset({"1", "true", "t", "yes", "y", "on"})
_FALSY = frozenset({"0", "false", "f", "no", "n", "off"})

# Deterministic anatomical keyword -> KnowledgeFact.region fallback (aligned with morph_game_rules.VISIBLE_REGIONS).
_PART_REGION_RULES = (
    ("scutellum", ("scutell",)),
    ("antenna", ("antenn", "scape", "funicl", "pedicel", "club")),
    (
        "head",
        (
            "head",
            "frons",
            "eye",
            "epistom",
            "mandib",
            "clype",
            "vertex",
            "occiput",
            "gena",
            "rostr",
            "gula",
            "mentum",
            "maxill",
            "labi",
            "palp",
        ),
    ),
    (
        "thorax",
        (
            "pronot",
            "thorax",
            "prothor",
            "mesothor",
            "metathor",
            "prostern",
            "mesostern",
            "metastern",
            "hypomer",
            "epistern",
            "epimer",
            "pleur",
            "postnot",
        ),
    ),
    ("elytra", ("elytr", "decliv", "stria", "interstri", "suture", "humer", "epipleur")),
    ("abdomen", ("abdom", "sternit", "ventrit", "tergit", "pygid")),
    ("legs", ("leg", "tibia", "tars", "femur", "coxa", "trochant", "claw", "uncus")),
    ("body", ("body", "habitus")),
)

UPDATE_FIELDS = [
    "subject",
    "body_region",
    "x",
    "y",
    "spread",
    "not_visible",
    "n_pins",
    "n_not_visible",
    "curator_verified",
    "curator",
    "settled",
    "updated_at",
]

# Strictly static public error messages (CodeQL-safe: never reflects raw exception text).
PUBLIC_ERROR_MESSAGES = {
    "missing_file": "Please choose a .csv, .csv.gz, or .json file.",
    "unsupported_format": "Unsupported file type. Upload a .csv, .csv.gz, or .json file.",
    "too_large": "The file exceeds the maximum upload size limit.",
    "decompressed_too_large": "The compressed file expands beyond the maximum allowed size.",
    "corrupt_gzip": "The .gz file could not be decompressed. Please verify it is a valid gzip CSV.",
    "bad_encoding": "The file could not be decoded as UTF-8 text. Save it as CSV UTF-8 and try again.",
    "bad_csv": "The CSV file could not be parsed. Please check quotes and delimiters.",
    "missing_header": "The CSV file has no header row.",
    "missing_columns": "The file is missing required columns (beetle_id and body_part).",
    "bad_json": "The JSON file could not be parsed. Please check the JSON syntax.",
    "bad_json_shape": "JSON must be a list of alignment objects or an object containing an 'annotations' list.",
    "empty_rows": "The file contains no alignment rows.",
    "too_many_rows": f"The file exceeds the maximum of {MAX_ROWS:,} rows per upload. Please split it into smaller files.",
}
DEFAULT_PUBLIC_ERROR = "Could not process this alignments file. Please check the format and try again."


class UploadError(Exception):
    """Controlled file-level validation error mapped to a static user-facing message."""

    def __init__(self, code):
        self.code = code
        super().__init__(PUBLIC_ERROR_MESSAGES.get(code, DEFAULT_PUBLIC_ERROR))


def max_upload_bytes():
    """Configured upload byte limit for morphology alignment files (defaults to MAX_UPLOAD_SIZE_CSV = 10 MB)."""
    return int(getattr(settings, "MAX_UPLOAD_SIZE_CSV", DEFAULT_MAX_UPLOAD_BYTES))


def template_csv_bytes():
    """Return a UTF-8 BOM CSV template with required/optional headers and 2 synthetic example rows."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(TEMPLATE_FIELDS)
    for row in TEMPLATE_EXAMPLE_ROWS:
        writer.writerow(row)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _normalize_header(name):
    cleaned = str(name or "").replace("\x00", "").lstrip("\ufeff").strip().lower()
    return re.sub(r"[\s\-]+", "_", cleaned)


def _clean_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace("\x00", "").strip()
    return str(value).replace("\x00", "").strip()


def _parse_bool(raw, *, default=None):
    """Parse boolean cell/value; return ``(bool_value, valid)``."""
    if raw is None:
        return default, True
    if isinstance(raw, bool):
        return raw, True
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw == 1:
            return True, True
        if raw == 0:
            return False, True
        return default, False
    text = _clean_text(raw).lower()
    if text == "":
        return default, True
    if text in _TRUTHY:
        return True, True
    if text in _FALSY:
        return False, True
    return default, False


def _parse_float(raw):
    """Parse finite float (rejecting booleans, NaN, and Inf); return ``(float_or_None, valid)``."""
    if raw is None:
        return None, True
    if isinstance(raw, bool):
        return None, False
    if isinstance(raw, (int, float)):
        val = float(raw)
        return (val, True) if math.isfinite(val) else (None, False)
    text = _clean_text(raw)
    if text == "":
        return None, True
    try:
        val = float(text)
    except ValueError:
        return None, False
    if not math.isfinite(val):
        return None, False
    return val, True


def _parse_nonneg_int(raw):
    """Parse optional non-negative integer; return ``(int_or_None, valid)``."""
    if raw is None or isinstance(raw, bool):
        return (None, True) if raw is None else (None, False)
    if isinstance(raw, int):
        return (raw, True) if raw >= 0 else (None, False)
    text = _clean_text(raw)
    if text == "":
        return None, True
    if text.isdigit():
        return int(text), True
    return None, False


def _parse_uuid(raw):
    text = _clean_text(raw)
    if not text:
        return None
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


def infer_region_from_part(body_part):
    """Deterministic anatomical region inference from canonical body part name via morph_game_rules regions."""
    part = rules.canonical_part(body_part)
    if not part:
        return ""
    if part in rules.VISIBLE_REGIONS:
        return part
    for region, keywords in _PART_REGION_RULES:
        if any(kw in part for kw in keywords):
            return region
    return ""


def _read_gzip_bounded(raw_bytes):
    """Decompress gzip bytes with a hard ceiling against decompression bombs."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes), mode="rb") as gz:
            chunks = []
            total = 0
            while True:
                piece = gz.read(65536)
                if not piece:
                    break
                total += len(piece)
                if total > MAX_DECOMPRESSED_BYTES:
                    raise UploadError("decompressed_too_large")
                chunks.append(piece)
            return b"".join(chunks)
    except UploadError:
        raise
    except (OSError, EOFError, ValueError) as exc:
        logger.warning("Corrupt gzip upload rejected: %s", exc)
        raise UploadError("corrupt_gzip") from exc


def _detect_format(filename, raw_bytes):
    """Determine upload format ('csv', 'csv.gz', or 'json') from filename and magic bytes."""
    low = (filename or "").strip().lower()
    if low.endswith(".csv.gz") or low.endswith(".gz"):
        return "csv.gz"
    if low.endswith(".json"):
        return "json"
    if low.endswith(".csv"):
        return "csv"
    if not low:
        if raw_bytes[:2] == b"\x1f\x8b":
            return "csv.gz"
        stripped = raw_bytes.lstrip()
        if stripped.startswith((b"{", b"[")):
            return "json"
        return "csv"
    raise UploadError("unsupported_format")


def _extract_fields(raw_dict):
    """Resolve canonical keys from a normalized-key row dict using FIELD_PRIORITIES."""
    resolved = {}
    for canonical, aliases in FIELD_PRIORITIES.items():
        val = None
        for alias in aliases:
            if alias in raw_dict:
                candidate = raw_dict[alias]
                if candidate is not None and (not isinstance(candidate, str) or candidate.strip() != ""):
                    val = candidate
                    break
                if val is None:
                    val = candidate
        resolved[canonical] = val
    return resolved


def _parse_csv_bytes(data_bytes):
    try:
        text = data_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UploadError("bad_encoding") from exc

    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header = next(reader, None)
    except csv.Error as exc:
        raise UploadError("bad_csv") from exc

    if not header:
        raise UploadError("missing_header")

    norm_headers = [_normalize_header(col) for col in header]
    header_set = set(norm_headers)
    has_beetle = any(alias in header_set for alias in FIELD_PRIORITIES["beetle_id"])
    has_part = any(alias in header_set for alias in FIELD_PRIORITIES["body_part"])
    if not (has_beetle and has_part):
        raise UploadError("missing_columns")

    records = []
    try:
        for row_num, raw_row in enumerate(reader, start=2):
            if not raw_row or not any(str(cell or "").strip() for cell in raw_row):
                continue
            if len(records) >= MAX_ROWS:
                raise UploadError("too_many_rows")
            row_map = {}
            for idx, col in enumerate(norm_headers):
                if col and idx < len(raw_row):
                    if col not in row_map or not str(row_map[col]).strip():
                        row_map[col] = raw_row[idx]
            records.append((row_num, _extract_fields(row_map)))
    except csv.Error as exc:
        raise UploadError("bad_csv") from exc

    if not records:
        raise UploadError("empty_rows")
    return records


def _parse_json_bytes(data_bytes):
    try:
        text = data_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UploadError("bad_encoding") from exc
    try:
        payload = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise UploadError("bad_json") from exc

    items = None
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("annotations", "alignments", "rows"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
    if items is None:
        raise UploadError("bad_json_shape")
    if not items:
        raise UploadError("empty_rows")
    if len(items) > MAX_ROWS:
        raise UploadError("too_many_rows")

    records = []
    for idx, entry in enumerate(items, start=1):
        if not isinstance(entry, dict):
            records.append((idx, None))
            continue
        norm = {_normalize_header(k): v for k, v in entry.items()}
        records.append((idx, _extract_fields(norm)))
    return records


def parse_payload(raw_bytes, filename=""):
    """Parse raw uploaded CSV, CSV.gz, or JSON bytes into ``[(row_number, field_dict_or_None), ...]``."""
    fmt = _detect_format(filename, raw_bytes)
    if fmt == "csv.gz":
        raw_bytes = _read_gzip_bounded(raw_bytes)
        return _parse_csv_bytes(raw_bytes)
    if fmt == "json":
        return _parse_json_bytes(raw_bytes)
    return _parse_csv_bytes(raw_bytes)


def _lookup_beetles_batch(uuids):
    """Fetch all referenced Beetles rows in batched queries (zero N+1)."""
    out = {}
    unique = list(dict.fromkeys(uuids))
    for start in range(0, len(unique), LOOKUP_BATCH_SIZE):
        chunk = unique[start : start + LOOKUP_BATCH_SIZE]
        for b in Beetles.objects.filter(id__in=chunk).only(
            "id",
            "is_deleted",
            "bbox_x",
            "bbox_y",
            "bbox_width",
            "bbox_height",
            "depicts_valid_name_id",
        ):
            out[str(b.id)] = b
    return out


def _lookup_trait_regions(subjects, body_parts):
    """
    Batch lookup of canonical anatomical regions from existing KnowledgeFact trait records.
    Returns ``(by_subject_part, by_part)`` maps for O(1) region resolution.
    """
    by_subject_part = {}
    by_part_counts = defaultdict(Counter)
    if not body_parts:
        return by_subject_part, {}

    part_set = set(body_parts)
    subj_list = sorted({s for s in subjects if s})
    if subj_list:
        for start in range(0, len(subj_list), LOOKUP_BATCH_SIZE):
            chunk = subj_list[start : start + LOOKUP_BATCH_SIZE]
            qs = (
                KnowledgeFact.objects.filter(
                    section=KnowledgeFact.Section.TRAITS,
                    in_release=True,
                    subject__in=chunk,
                )
                .exclude(region="")
                .values_list("subject", "group", "region")
            )
            for subj, grp, reg in qs:
                part = rules.canonical_part(grp)
                creg = rules.canonical_part(reg)
                if part in part_set and creg:
                    by_subject_part.setdefault((subj, part), creg)
                    by_part_counts[part][creg] += 1

    missing_parts = [p for p in part_set if p not in by_part_counts]
    if missing_parts:
        qs = (
            KnowledgeFact.objects.filter(
                section=KnowledgeFact.Section.TRAITS,
                in_release=True,
            )
            .exclude(region="")
            .exclude(group="")
            .values("group", "region")
            .annotate(n=Count("pk"))
            .values_list("group", "region", "n")
        )
        missing_set = set(missing_parts)
        for grp, reg, count in qs:
            part = rules.canonical_part(grp)
            creg = rules.canonical_part(reg)
            if part in missing_set and creg:
                by_part_counts[part][creg] += int(count or 1)

    by_part = {part: counter.most_common(1)[0][0] for part, counter in by_part_counts.items() if counter}
    return by_subject_part, by_part


def _beetle_has_valid_bbox(beetle):
    return (
        beetle.bbox_x is not None
        and beetle.bbox_y is not None
        and beetle.bbox_width is not None
        and beetle.bbox_height is not None
        and beetle.bbox_width > 0
        and beetle.bbox_height > 0
    )


def _float_differs(old, new):
    if old is None and new is None:
        return False
    if old is None or new is None:
        return True
    return abs(float(old) - float(new)) > COORD_EPS


def _row_needs_update(existing, spec):
    """Determine whether an existing MorphPartConsensus row differs from the uploaded spec."""
    target_region = spec["body_region"] or existing.body_region
    target_subject = spec["subject"] or existing.subject
    if not existing.settled:
        return True
    if existing.subject != target_subject:
        return True
    if existing.body_region != target_region:
        return True
    if bool(existing.not_visible) != spec["not_visible"]:
        return True
    if bool(existing.curator_verified) != spec["curator_verified"]:
        return True
    if spec["not_visible"]:
        if existing.x is not None or existing.y is not None or existing.spread is not None:
            return True
        if existing.n_not_visible == 0:
            return True
    else:
        if _float_differs(existing.x, spec["x"]) or _float_differs(existing.y, spec["y"]):
            return True
        if _float_differs(existing.spread, spec["spread"]):
            return True
        if existing.n_pins == 0:
            return True
    return False


def _build_consensus_create(spec, user, now):
    is_nv = spec["not_visible"]
    n_pins = 0 if is_nv else max(1, spec["n_pins"] or 1)
    n_nv = max(1, spec["n_not_visible"] or 1) if is_nv else (spec["n_not_visible"] or 0)
    curator = user if (spec["curator_verified"] and user is not None and getattr(user, "is_authenticated", False)) else None
    return MorphPartConsensus(
        beetle_id=spec["beetle_id"],
        subject=spec["subject"],
        body_part=spec["body_part"],
        body_region=spec["body_region"],
        x=None if is_nv else spec["x"],
        y=None if is_nv else spec["y"],
        spread=None if is_nv else spec["spread"],
        not_visible=is_nv,
        n_pins=n_pins,
        n_not_visible=n_nv,
        curator_verified=spec["curator_verified"],
        curator=curator,
        settled=True,
        updated_at=now,
    )


def _apply_consensus_update(existing, spec, user, now):
    is_nv = spec["not_visible"]
    if spec["subject"]:
        existing.subject = spec["subject"]
    if spec["body_region"]:
        existing.body_region = spec["body_region"]
    existing.not_visible = is_nv
    if is_nv:
        existing.x = None
        existing.y = None
        existing.spread = None
        existing.n_not_visible = max(existing.n_not_visible, spec["n_not_visible"] or 1, 1)
    else:
        existing.x = spec["x"]
        existing.y = spec["y"]
        existing.spread = spec["spread"]
        existing.n_pins = max(existing.n_pins, spec["n_pins"] or 1, 1)
    existing.curator_verified = spec["curator_verified"]
    if spec["curator_verified"]:
        if user is not None and getattr(user, "is_authenticated", False):
            existing.curator = user
    else:
        existing.curator = None
    existing.settled = True
    existing.updated_at = now
    return existing


def _rescore_affected_pairs(affected_pairs, cons_map):
    """
    Rescore only judged MorphGameAnswer rows touching affected ``(beetle_id, body_part)`` pairs,
    sync MorphGamePlayer and unified PlayerScore in one batch, and clear caches.
    """
    if not affected_pairs:
        return 0
    affected_bids = sorted({bid for bid, _ in affected_pairs})
    answered_pairs = set()
    for start in range(0, len(affected_bids), LOOKUP_BATCH_SIZE):
        chunk = affected_bids[start : start + LOOKUP_BATCH_SIZE]
        answered_pairs.update(
            MorphGameAnswer.objects.filter(
                format=MorphGameAnswer.Format.CHECK_PHOTO,
                beetle_id__in=chunk,
                choice__in=rules.JUDGED,
            )
            .values_list("beetle_id", "body_part")
            .distinct()
        )
    to_rescore = sorted(affected_pairs & answered_pairs)
    total_changed = 0
    changed_players = set()
    for bid, part in to_rescore:
        n_changed, players = scores.rescore_part(
            bid,
            part,
            consensus_row=cons_map.get((bid, part)),
            sync_players=False,
        )
        total_changed += n_changed
        changed_players |= players
    if changed_players:
        flipped = scores.count_again(changed_players)
        scores.follow(flipped)
        from . import game_board

        game_board.forget_board_cache()
    return total_changed


def process_upload(raw_bytes, *, filename="", user=None, dry_run=False, default_curator_verified=True):
    """
    Validate and optionally apply a bulk Morphology Alignments upload (CSV, CSV.gz, or JSON).

    Returns a JSON-serializable summary dict with:
    ``success``, ``dry_run``, ``applied``, ``rows_read``, ``valid_rows``, ``created``, ``updated``,
    ``skipped``, ``error_count``, ``errors`` (first 25), ``more_errors``, and ``rescored_answers``.
    """
    records = parse_payload(raw_bytes, filename=filename)
    rows_read = len(records)

    # First pass: collect all syntactically valid UUIDs for a single batched Beetles lookup (zero N+1)
    parsed_uuids = {}
    for row_num, fields in records:
        if fields is None:
            continue
        uid = _parse_uuid(fields.get("beetle_id"))
        if uid is not None:
            parsed_uuids[row_num] = uid
    beetles_by_id = _lookup_beetles_batch(parsed_uuids.values())

    errors = []
    error_count = 0

    def add_error(row_num, reason):
        nonlocal error_count
        error_count += 1
        if len(errors) < MAX_ERRORS_SHOWN:
            errors.append({"row_number": row_num, "reason": reason})

    # Second pass: validate every row against the fetched Beetles map and geometry/field rules
    staged = []
    seen_keys = {}
    need_region_subjects = set()
    need_region_parts = set()

    for row_num, fields in records:
        if fields is None:
            add_error(row_num, "Row must be a JSON object.")
            continue

        raw_bid = _clean_text(fields.get("beetle_id"))
        if not raw_bid:
            add_error(row_num, "Missing required beetle_id.")
            continue
        uid = parsed_uuids.get(row_num)
        if uid is None:
            add_error(row_num, "Invalid beetle_id (expected a UUID).")
            continue
        bid_str = str(uid)
        beetle = beetles_by_id.get(bid_str)
        if beetle is None:
            add_error(row_num, "Unknown beetle_id (specimen ROI not found).")
            continue
        if beetle.is_deleted:
            add_error(row_num, "Specimen ROI is deleted.")
            continue
        if not _beetle_has_valid_bbox(beetle):
            add_error(row_num, "Specimen ROI has no bounding box.")
            continue

        part = rules.canonical_part(_clean_text(fields.get("body_part")))
        if not part:
            add_error(row_num, "Missing required body_part.")
            continue
        if len(part) > 80:
            add_error(row_num, "body_part must be 80 characters or fewer.")
            continue

        not_visible, nv_ok = _parse_bool(fields.get("not_visible"), default=False)
        if not nv_ok:
            add_error(row_num, "Invalid not_visible value (use true/false or 1/0).")
            continue

        curator_verified, cv_ok = _parse_bool(fields.get("curator_verified"), default=bool(default_curator_verified))
        if not cv_ok:
            add_error(row_num, "Invalid curator_verified value (use true/false or 1/0).")
            continue

        raw_region = rules.canonical_part(_clean_text(fields.get("region")))
        if len(raw_region) > 40:
            add_error(row_num, "region must be 40 characters or fewer.")
            continue

        x_val = y_val = spread_val = None
        if not not_visible:
            x_parsed, x_ok = _parse_float(fields.get("x"))
            y_parsed, y_ok = _parse_float(fields.get("y"))
            if not x_ok or not y_ok:
                add_error(row_num, "x and y must be finite numbers.")
                continue
            if x_parsed is None or y_parsed is None:
                add_error(row_num, "x and y coordinates are required unless not_visible is true.")
                continue
            if not rules.in_roi_bounds(x_parsed, y_parsed):
                add_error(
                    row_num,
                    f"x and y coordinates must be within [{rules.PIN_ROI_MIN:g}, {rules.PIN_ROI_MAX:g}].",
                )
                continue
            x_val = round(x_parsed, 6)
            y_val = round(y_parsed, 6)

            sp_parsed, sp_ok = _parse_float(fields.get("spread"))
            if not sp_ok or (sp_parsed is not None and (sp_parsed < 0.0 or sp_parsed > 10.0)):
                add_error(row_num, "spread must be a non-negative number (0 to 10).")
                continue
            spread_val = round(sp_parsed, 6) if sp_parsed is not None else 0.0

        n_pins, np_ok = _parse_nonneg_int(fields.get("n_pins"))
        if not np_ok:
            add_error(row_num, "n_pins must be a non-negative integer.")
            continue
        n_nv, nnv_ok = _parse_nonneg_int(fields.get("n_not_visible"))
        if not nnv_ok:
            add_error(row_num, "n_not_visible must be a non-negative integer.")
            continue

        key = (bid_str, part)
        if key in seen_keys:
            add_error(row_num, f"Duplicate beetle_id and body_part in this file (first seen on row {seen_keys[key]}).")
            continue
        seen_keys[key] = row_num

        sp_id = (beetle.depicts_valid_name_id or "").strip() or _clean_text(fields.get("species_id"))
        subject = f"species:{sp_id}" if sp_id else ""
        if not raw_region:
            need_region_parts.add(part)
            if subject:
                need_region_subjects.add(subject)

        staged.append({
            "beetle_id": bid_str,
            "body_part": part,
            "subject": subject,
            "body_region": raw_region,
            "x": x_val,
            "y": y_val,
            "spread": spread_val,
            "not_visible": bool(not_visible),
            "curator_verified": bool(curator_verified),
            "n_pins": n_pins,
            "n_not_visible": n_nv,
        })

    # Batch-infer missing regions from KnowledgeFact trait rows, then deterministic rules fallback
    if need_region_parts:
        by_subj_part, by_part = _lookup_trait_regions(need_region_subjects, need_region_parts)
        for spec in staged:
            if not spec["body_region"]:
                spec["body_region"] = (
                    by_subj_part.get((spec["subject"], spec["body_part"]))
                    or by_part.get(spec["body_part"])
                    or infer_region_from_part(spec["body_part"])
                )[:40]

    valid_rows = len(staged)
    more_errors = max(0, error_count - len(errors))

    # Fetch existing MorphPartConsensus rows in batches to compute created / updated / skipped
    staged_bids = sorted({spec["beetle_id"] for spec in staged})
    existing_map = {}
    for start in range(0, len(staged_bids), LOOKUP_BATCH_SIZE):
        chunk = staged_bids[start : start + LOOKUP_BATCH_SIZE]
        for cons in MorphPartConsensus.objects.filter(beetle_id__in=chunk):
            existing_map[(cons.beetle_id, cons.body_part)] = cons

    if dry_run or error_count > 0:
        would_create = would_update = would_skip = 0
        for spec in staged:
            existing = existing_map.get((spec["beetle_id"], spec["body_part"]))
            if existing is None:
                would_create += 1
            elif _row_needs_update(existing, spec):
                would_update += 1
            else:
                would_skip += 1
        return {
            "success": error_count == 0,
            "dry_run": bool(dry_run),
            "applied": False,
            "rows_read": rows_read,
            "valid_rows": valid_rows,
            "created": would_create if dry_run else 0,
            "updated": would_update if dry_run else 0,
            "skipped": would_skip if dry_run else 0,
            "error_count": error_count,
            "errors": errors,
            "more_errors": more_errors,
            "rescored_answers": 0,
            **(
                {
                    "error": (
                        f"{error_count} row has a validation error. Fix it and upload again."
                        if error_count == 1
                        else f"{error_count} rows have validation errors. Fix them and upload again."
                    )
                }
                if error_count > 0 and not dry_run
                else {}
            ),
        }

    # Apply atomically: lock affected MorphPartConsensus rows in deterministic order, then bulk upsert
    now = timezone.now()
    to_create = []
    to_update = []
    skipped = 0
    affected_pairs = set()
    final_cons_map = {}

    with transaction.atomic():
        locked_existing = {}
        for start in range(0, len(staged_bids), LOOKUP_BATCH_SIZE):
            chunk = staged_bids[start : start + LOOKUP_BATCH_SIZE]
            for cons in (
                MorphPartConsensus.objects.select_for_update()
                .filter(beetle_id__in=chunk)
                .order_by("beetle_id", "body_part")
            ):
                locked_existing[(cons.beetle_id, cons.body_part)] = cons

        for spec in staged:
            key = (spec["beetle_id"], spec["body_part"])
            existing = locked_existing.get(key)
            if existing is None:
                obj = _build_consensus_create(spec, user, now)
                to_create.append(obj)
                affected_pairs.add(key)
                final_cons_map[key] = obj
            elif _row_needs_update(existing, spec):
                _apply_consensus_update(existing, spec, user, now)
                to_update.append(existing)
                affected_pairs.add(key)
                final_cons_map[key] = existing
            else:
                skipped += 1

        if to_create:
            MorphPartConsensus.objects.bulk_create(to_create, batch_size=WRITE_BATCH_SIZE)
        if to_update:
            MorphPartConsensus.objects.bulk_update(to_update, UPDATE_FIELDS, batch_size=WRITE_BATCH_SIZE)

    rescored = _rescore_affected_pairs(affected_pairs, final_cons_map)
    morph_game.clear_cache()
    if to_create or to_update:
        from . import taxonomy_cache
        taxonomy_cache.bump_facts_version(warm=False)

    return {
        "success": True,
        "dry_run": False,
        "applied": True,
        "rows_read": rows_read,
        "valid_rows": valid_rows,
        "created": len(to_create),
        "updated": len(to_update),
        "skipped": skipped,
        "error_count": 0,
        "errors": [],
        "more_errors": 0,
        "rescored_answers": rescored,
        "morph_export": morph_game.export_summary(user),
    }


def _read_request_bool(request, key, *, default, json_body=None):
    raw = request.POST.get(key)
    if raw is None:
        raw = request.GET.get(key)
    if raw is None and isinstance(json_body, dict) and key in json_body:
        raw = json_body.get(key)
    val, ok = _parse_bool(raw, default=default)
    return val if ok else default


def _format_limit(limit_bytes):
    if limit_bytes >= 1024 * 1024:
        return f"{limit_bytes // (1024 * 1024)} MB"
    if limit_bytes >= 1024:
        return f"{limit_bytes // 1024} KB"
    return f"{limit_bytes} bytes"


@area_required((BULK_FACTS, LOAD_DATA), on_denied="json")
@require_POST
def upload_view(request):
    """POST endpoint for dry-run preview (dry_run=1) or atomic apply (dry_run=0) of Morphology Alignments."""
    limit = max_upload_bytes()
    uploaded = request.FILES.get("file") or request.FILES.get("data_file")
    json_meta = None

    if uploaded is not None:
        if uploaded.size is not None and uploaded.size > limit:
            return JsonResponse(
                {"success": False, "error": f"The file is too large. The limit is {_format_limit(limit)}."},
                status=400,
            )
        raw_bytes = uploaded.read(limit + 1)
        if len(raw_bytes) > limit:
            return JsonResponse(
                {"success": False, "error": f"The file is too large. The limit is {_format_limit(limit)}."},
                status=400,
            )
        filename = uploaded.name or ""
    elif (request.content_type or "").startswith("application/json") and request.body:
        if len(request.body) > limit:
            return JsonResponse(
                {"success": False, "error": f"The file is too large. The limit is {_format_limit(limit)}."},
                status=400,
            )
        raw_bytes = request.body
        filename = "upload.json"
        try:
            parsed_top = json.loads(raw_bytes.decode("utf-8-sig"))
            if isinstance(parsed_top, dict):
                json_meta = parsed_top
        except Exception:
            json_meta = None
    else:
        return JsonResponse(
            {"success": False, "error": PUBLIC_ERROR_MESSAGES["missing_file"]},
            status=400,
        )

    dry_run = _read_request_bool(request, "dry_run", default=False, json_body=json_meta)
    default_curator_verified = _read_request_bool(
        request,
        "curator_verified",
        default=True,
        json_body=json_meta,
    )

    try:
        summary = process_upload(
            raw_bytes,
            filename=filename,
            user=request.user,
            dry_run=dry_run,
            default_curator_verified=default_curator_verified,
        )
    except UploadError as exc:
        logger.warning("Morphology alignments upload rejected (%s)", exc.code)
        msg = PUBLIC_ERROR_MESSAGES.get(exc.code, DEFAULT_PUBLIC_ERROR)
        return JsonResponse({"success": False, "error": msg}, status=400)

    status_code = 200 if (dry_run or summary["success"]) else 400
    return JsonResponse(summary, status=status_code)


@area_required((BULK_FACTS, LOAD_DATA))
@require_GET
def template_csv(request):
    """Download a sample CSV template for bulk uploading Morphology Alignments."""
    response = HttpResponse(template_csv_bytes(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="morphology_alignments_template.csv"'
    return response
