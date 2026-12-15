import re
import shlex
import uuid
from datetime import date
from django.db.models import Q

# User-visible header-model field map (searchable fields only)
FIELD_MAP = {
    # IDs / identifiers (iexact)
    "name id": "depicts_valid_name_id",
    "described name id": "depicts_described_name_id",

    # Short text (icontains)
    "alias id": "alias_id",
    "alternative id": "alias_id",   # its old name, still understood
    "image institution": "image_asset__image_institution",
    "photographer": "image_asset__photographer",
    "email": "image_asset__image_email",
    "photo usage": "image_asset__photo_usage_statement",
    "aspect": "aspect",
    "specimen": "depicts_specimen",
    "name (verbatim)": "depicts_name_verbatim",
    "country": "collection_country",
    "state/province": "collection_stateProvince",
    "type status": "specimen_type_status",
    
    # New searchable fields
    "specimen notes": "specimen_notes",
    "image notes": "image_asset__image_notes",

    # Special handling fields
    "sex": "specimen_sex",                                     
    "multiple individuals": "image_asset__image_has_multiple_individuals",
    "image date": "image_asset__image_date_taken",
    "resolution": "image_asset__resolution_in_ppmm",
}

# CSV-backed fields (reference lookups)
REF_FIELD_LABELS = {"scientific name", "genus", "species"}

# Operator precedence (no parentheses): NOT > AND > OR
OP_PRECEDENCE = {"NOT": 3, "AND": 2, "OR": 1}
OPERATORS = set(OP_PRECEDENCE.keys())

# Fields to search when user provides "free text" (not Field:Value)
# Note: Image ID (UUID) is handled separately in build_query_q() for exact matches
FREE_TEXT_FIELDS = [
    "alias_id",
    "image_asset__image_institution",
    "image_asset__photographer",
    "image_asset__image_email",
    "image_asset__photo_usage_statement",
    "image_asset__image_notes",
    "depicts_specimen",
    "depicts_valid_name_id",
    "depicts_described_name_id",
    "depicts_name_verbatim",
    "collection_country",
    "collection_stateProvince",
    "specimen_type_status",
    "specimen_notes",
    "aspect",
    "specimen_sex",
    "taxon__scientific_name",
    "taxon__subfamily",
    "taxon__tribe",
    "taxon__genus",
    "taxon__species",
    "taxon__original_genus"
]

# --- Query Parser Helpers ---

def _normalize_header(h: str) -> str:
    return (h or "").strip().lower()

def _tokenize_query(qs: str):
    if not qs:
        return []

    try:
        raw = shlex.split(qs, posix=True)
    except ValueError:
        raw = qs.split()

    out = []
    acc = []

    def flush_free_text(tokens):
        if tokens:
            out.append({"free_text": " ".join(tokens)})

    i = 0
    while i < len(raw):
        t = raw[i]
        U = t.upper()
        if not acc and U in OPERATORS:
            out.append({"op": U})
            i += 1
            continue

        if ":" in t or "=" in t:
            delim = ":" if ":" in t else "="
            left, _, right = t.partition(delim)
            header_words = acc + [left]
            acc = []
            header = " ".join(header_words).strip()
            
            if not header:
                flush_free_text(header_words)
                flush_free_text([t])
                i += 1
                continue
                
            value = right.strip()
            if value == "":
                if i + 1 < len(raw) and raw[i + 1].upper() not in OPERATORS:
                    value = raw[i + 1]
                    i += 1
            out.append({"field": header, "value": value})
            i += 1
            continue

        acc.append(t)
        i += 1

    if acc:
        flush_free_text(acc)

    return out

def _to_rpn(parts):
    output = []
    stack = []
    for p in parts:
        if "op" in p:
            op = p["op"]
            while stack and stack[-1] in OPERATORS and OP_PRECEDENCE[stack[-1]] >= OP_PRECEDENCE[op]:
                output.append({"op": stack.pop()})
            stack.append(op)
        else:
            output.append(p)
    while stack:
        output.append({"op": stack.pop()})
    return output

# A number with an optional comparison in front, e.g. ">= 10" or "-3.5". The operator and the spaces are taken off
# with string methods and the regex only checks the number, which it does in linear time: the old single pattern
# (spaces, operator, spaces, number, spaces) backtracked polynomially on long runs of spaces (CodeQL py/polynomial-redos).
_NUMBER_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
_NUM_OPS = (("<=", "lte"), (">=", "gte"), ("<", "lt"), (">", "gt"), ("=", "exact"))

def _parse_numeric(value: str):
    text = (value or "").strip()
    op = "exact"
    for symbol, name in _NUM_OPS:   # two-character operators first, so "<=" is not read as "<" and "=5"
        if text.startswith(symbol):
            op, text = name, text[len(symbol):].lstrip()
            break
    if not _NUMBER_RE.fullmatch(text):
        return None, None
    return op, float(text)

def _parse_date_prefix(v: str):
    s = (v or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            y, m, d = map(int, s.split("-"))
            return date(y, m, d), None
        if re.fullmatch(r"\d{4}-\d{2}", s):
            y, m = map(int, s.split("-"))
            start = date(y, m, 1)
            if m == 12:
                end = date(y + 1, 1, 1)
            else:
                end = date(y, m + 1, 1)
            return start, end
        if re.fullmatch(r"\d{4}", s):
            y = int(s)
            start = date(y, 1, 1)
            end = date(y + 1, 1, 1)
            return start, end
    except ValueError:
        pass
    return None, None

def _normalize_bool(v: str):
    s = (v or "").strip().lower()
    if s in {"1", "true", "yes", "y"}:
        return True
    if s in {"0", "false", "no", "n"}:
        return False
    return None

def _normalize_sex(v: str):
    s = (v or "").strip().lower()
    if s in {"m", "male"}:
        return "m"
    if s in {"f", "female"}:
        return "f"
    return None

def _clause_to_q(field_label: str, value: str, ignored):
    if not field_label:
        ignored.append("empty field")
        return None

    norm = _normalize_header(field_label)

    if norm in REF_FIELD_LABELS:
        # Map user-friendly labels natively to the Taxon table fields
        ref_map = {"scientific name": "scientific_name", "genus": "genus", "species": "species"}
        taxon_field = ref_map.get(norm)
        
        if value and value.strip().upper() == "NONE":
            return Q(taxon__isnull=True)
            
        if not value or value.strip() == "":
            ignored.append(f"empty value for '{field_label}'")
            return None
            
        # O(1) Relational JOIN lookup
        return Q(**{f"taxon__{taxon_field}__iexact": value.strip()})

    model_field = FIELD_MAP.get(norm)
    if not model_field:
        ignored.append(f"unknown field '{field_label}'")
        return None

    if value is None or value == "" or value.strip().upper() == "NONE":
        if model_field == "image_asset__image_date_taken":
            return Q(**{f"{model_field}__isnull": True})
        return (Q(**{f"{model_field}__isnull": True}) | Q(**{f"{model_field}": ""}))

    if value is None or value == "":
        if model_field == "depicts_valid_name_id":
            return (Q(depicts_valid_name_id__isnull=True) | Q(depicts_valid_name_id__exact=""))
        ignored.append(f"empty value for '{field_label}'")
        return None

    if model_field in {"depicts_valid_name_id", "depicts_described_name_id"}:
        return Q(**{f"{model_field}__iexact": value})

    if model_field == "specimen_sex":
        code = _normalize_sex(value)
        if code is None:
            ignored.append(f"unknown sex value '{value}'")
            return None
        return Q(specimen_sex__iexact=code)

    if model_field == "image_asset__image_has_multiple_individuals":
        b = _normalize_bool(value)
        if b is None:
            ignored.append(f"invalid boolean '{value}' (use yes/no/true/false/1/0)")
            return None
        return Q(**{model_field: b})

    if model_field == "image_asset__image_date_taken":
        start, end = _parse_date_prefix(value)
        if start and end is None:
            return Q(**{model_field: start})
        if start and end:
            return Q(**{f"{model_field}__gte": start, f"{model_field}__lt": end})
        ignored.append(f"invalid date '{value}' (YYYY or YYYY-MM or YYYY-MM-DD)")
        return None

    if model_field == "image_asset__resolution_in_ppmm":
        op, num = _parse_numeric(value)
        if op is None:
            ignored.append(f"invalid numeric '{value}' (try >=10, < 5.5, =12)")
            return None
        lookup = {"exact": "", "lt": "__lt", "lte": "__lte", "gt": "__gt", "gte": "__gte"}[op]
        return Q(**{f"{model_field}{lookup}": num})

    return Q(**{f"{model_field}__icontains": value})

FREE_TEXT_BEETLE_FIELDS = [f for f in FREE_TEXT_FIELDS if "__" not in f]
FREE_TEXT_IMAGE_FIELDS = [f.split("__", 1)[1] for f in FREE_TEXT_FIELDS if f.startswith("image_asset__")]
FREE_TEXT_TAXON_FIELDS = [f.split("__", 1)[1] for f in FREE_TEXT_FIELDS if f.startswith("taxon__")]


def free_text_q(val):
    """
    Specimens with ``val`` in any of FREE_TEXT_FIELDS (any letter case). The same rows as one big
    "field1 contains OR image.field2 contains OR taxon.field3 contains ..." condition, but asked of each table on its
    own: Postgres can't use indexes for an OR that spans three tables, so that read every specimen for every search.
    Each table's own OR can use its trigram indexes (models.search_index, migration 0058). Texts shorter than three
    letters are too short for the indexes and are still found, just by reading the table.
    """
    from .models import Beetles, ImageAsset, Taxon

    def any_field(fields):
        q = Q()
        for f in fields:
            q |= Q(**{f"{f}__icontains": val})
        return q

    return (Q(pk__in=Beetles.objects.filter(any_field(FREE_TEXT_BEETLE_FIELDS)).values("pk"))
            | Q(image_asset__in=ImageAsset.objects.filter(any_field(FREE_TEXT_IMAGE_FIELDS)).values("pk"))
            | Q(taxon__in=Taxon.objects.filter(any_field(FREE_TEXT_TAXON_FIELDS)).values("pk")))


def build_query_q(user_qs: str):
    parts = _tokenize_query(user_qs or "")

    # Exact UUID Check (ROI ID or Image ID)
    # If valid UUID, check both ROI id and image_asset__id
    clean_q = (user_qs or "").strip()
    try:
        uuid_val = uuid.UUID(clean_q)
        # Search by either ROI ID or Image Asset ID
        return Q(id=uuid_val) | Q(image_asset__id=uuid_val), []
    except (ValueError, TypeError):
        # Not a valid UUID, proceed to standard tokenization logic
        pass

    ignored = []
    rpn = _to_rpn(parts)
    stack = []
    
    for node in rpn:
        if "op" in node:
            op = node["op"]
            if op == "NOT":
                if not stack:
                    ignored.append("dangling NOT")
                    continue
                a = stack.pop()
                stack.append(~a)
            else:
                if len(stack) < 2:
                    ignored.append(f"dangling {op}")
                    continue
                b = stack.pop()
                a = stack.pop()
                stack.append((a & b) if op == "AND" else (a | b))

        elif "free_text" in node:
            stack.append(free_text_q(node["free_text"]))

        else:
            q = _clause_to_q(node.get("field", ""), node.get("value", ""), ignored)
            if q is not None:
                stack.append(q)

    if not stack:
        return Q(), ignored
    q = stack[0]
    for extra in stack[1:]:
        q &= extra
    return q, ignored

GAME_FILTER_CHOICES = (
    ("any", "Proposals waiting"),
    ("expert", "Expert-backed proposals"),
    ("reported", "Reported by players"),
    ("disputed", "Disputed validated labels"),
    ("applied", "Applied from the game"),
)

# --- Configuration for Faceted Search ---
FILTERS_CONFIG = [
    {"category": "Annotation Status", "param": "has_rois", "type": "custom_has_rois", "field": "", "label": "Has Bounding Boxes"},
    {"category": "Annotation Status", "param": "image_validated", "type": "bool", "field": "image_asset__is_validated", "label": "Image Validated"},
    {"category": "Annotation Status", "param": "all_rois_val", "type": "custom_all_rois_val", "field": "", "label": "Has all ROIs validated"},
    {"category": "Annotation Status", "param": "label_source", "type": "custom_label_source", "field": "label_source", "label": "Name Source"},
    {"category": "Annotation Status", "param": "game_filter", "type": "custom_game_filter", "field": "", "label": "Game Label Proposals"},
    {"category": "Taxonomy", "param": "subfamily", "type": "ref", "field": "subfamily", "label": "Subfamily"}, # <-- ADDED
    {"category": "Taxonomy", "param": "tribe", "type": "ref", "field": "tribe", "label": "Tribe"},
    {"category": "Taxonomy", "param": "subtribe", "type": "ref", "field": "subtribe", "label": "Subtribe"},
    {"category": "Taxonomy", "param": "genus", "type": "ref", "field": "genus", "label": "Genus"},
    {"category": "Taxonomy", "param": "species", "type": "ref", "field": "species", "label": "Species"},
    {"category": "Taxonomy", "param": "subspecies", "type": "ref", "field": "subspecies", "label": "Subspecies"},
    {"category": "Taxonomy", "param": "authority", "type": "ref", "field": "authority", "label": "Authority"},
    {"category": "Taxonomy", "param": "authority_year", "type": "ref", "field": "authority_year", "label": "Authority Year"},
    {"category": "Taxonomy", "param": "original_genus", "type": "ref", "field": "original_genus", "label": "Original Genus"},
    {"category": "Collection", "param": "country", "type": "db", "field": "collection_country", "label": "Country"},
    {"category": "Collection", "param": "state", "type": "db", "field": "collection_stateProvince", "label": "State/Province"},
    {"category": "Collection", "param": "sex", "type": "db", "field": "specimen_sex", "label": "Sex"},
    {"category": "Collection", "param": "type_status", "type": "db", "field": "specimen_type_status", "label": "Type Status"},
    # Any non-blank type status at all (the landing page's "Type Specimens" count links here, #618).
    {"category": "Collection", "param": "has_type_status", "type": "custom_has_type_status", "field": "", "label": "Type Specimen"},
    {"category": "Image Details", "param": "institution", "type": "db", "field": "image_asset__image_institution", "label": "Institution"},
    {"category": "Image Details", "param": "from_ai", "type": "custom_from_ai", "field": "", "label": "Added via AI identification"},
    {"category": "Image Details", "param": "photographer", "type": "db", "field": "image_asset__photographer", "label": "Photographer"},
    {"category": "Image Details", "param": "usage", "type": "db", "field": "image_asset__photo_usage_statement", "label": "Photo Usage"},
    {"category": "Image Details", "param": "aspect", "type": "db", "field": "aspect", "label": "Aspect"},
    {"category": "Image Details", "param": "date_taken", "type": "db", "field": "image_asset__image_date_taken", "label": "Image Date"},
    {"category": "Image Details", "param": "multiple", "type": "bool", "field": "image_asset__image_has_multiple_individuals", "label": "Multiple Individuals"},
]


def ai_uploaded_image_q():
    """Q matching specimens whose image was uploaded via the AI Identification page."""
    from .classify_assist import AI_PAGE_INSTITUTION
    return (
        Q(image_asset__full_path_at_import__startswith="classifier/")
        | Q(image_asset__image_institution=AI_PAGE_INSTITUTION)
    )


def filter_beetles_queryset(qs, filters_dict, size_min=None, size_max=None, res_min=None, res_max=None, exclude_param=None):
    NA = "None"
    if size_min:
        try:
            qs = qs.filter(image_asset__image_size_bytes__gte=float(size_min) * 1024 * 1024)
        except ValueError: pass
    if size_max:
        try:
            qs = qs.filter(image_asset__image_size_bytes__lte=float(size_max) * 1024 * 1024)
        except ValueError: pass
    if res_min:
        try:
            qs = qs.filter(image_asset__resolution_in_ppmm__gte=float(res_min))
        except ValueError: pass
    if res_max:
        try:
            qs = qs.filter(image_asset__resolution_in_ppmm__lte=float(res_max))
        except ValueError: pass

    for param, vals in filters_dict.items():
        if param == exclude_param: continue 
        cfg = next((c for c in FILTERS_CONFIG if c["param"] == param), None)
        if not cfg: continue
        has_na = NA in vals
        real_vals = [v for v in vals if v != NA]

        if cfg["type"] == "custom_has_rois":
            if "Yes" in vals and "No" not in vals:
                # Images that HAVE at least one ROI
                qs = qs.filter(bbox_x__isnull=False)
            elif "No" in vals and "Yes" not in vals:
                # Exclude any records whose parent image has ANY ROIs
                qs = qs.exclude(image_asset__specimens__bbox_x__isnull=False)

        elif cfg["type"] == "custom_all_rois_val":
            if "Yes" in vals and "No" not in vals:
                # Images where ALL ROIs are validated 
                # (Must have at least one ROI, and exclude any image that has an unvalidated ROI)
                qs = qs.filter(bbox_x__isnull=False).exclude(
                    image_asset__specimens__bbox_x__isnull=False, 
                    image_asset__specimens__bbox_is_validated=False
                )
            elif "No" in vals and "Yes" not in vals:
                # Images that have AT LEAST ONE unvalidated ROI
                qs = qs.filter(
                    image_asset__specimens__bbox_x__isnull=False, 
                    image_asset__specimens__bbox_is_validated=False
                )

        elif cfg["type"] == "custom_has_type_status":
            if "Yes" in vals and "No" not in vals:
                # Specimens with a type status recorded at all (Holotype, Paratype, ...)
                qs = qs.exclude(specimen_type_status__isnull=True).exclude(specimen_type_status="")
            elif "No" in vals and "Yes" not in vals:
                qs = qs.filter(Q(specimen_type_status__isnull=True) | Q(specimen_type_status=""))

        elif cfg["type"] == "custom_from_ai":
            ai_q = ai_uploaded_image_q()
            if "Yes" in vals and "No" not in vals:
                qs = qs.filter(ai_q)
            elif "No" in vals and "Yes" not in vals:
                qs = qs.exclude(ai_q)

        elif cfg["type"] == "custom_label_source":
            from .models import Beetles

            label_map = {}
            for code, display in Beetles.LabelSource.choices:
                label_map[code.lower()] = code
                label_map[display.lower()] = code

            matched_codes = [label_map[v.lower()] for v in real_vals if v.lower() in label_map]
            q_ls = Q()
            if matched_codes:
                q_ls |= Q(label_source__in=matched_codes)
            if has_na:
                q_ls |= Q(label_source__isnull=True) | Q(label_source="")
            if q_ls:
                qs = qs.filter(q_ls)
            elif vals:
                qs = qs.none()

        elif cfg["type"] == "custom_game_filter":
            from . import game_queue
            from .game_applied import applied_rois
            from .game_label_check import LABEL_CHECK_USER
            from .models import GameReport

            game_map = {}
            for code, display in GAME_FILTER_CHOICES:
                game_map[code.lower()] = code
                game_map[display.lower()] = code

            matched_modes = {game_map[v.lower()] for v in real_vals if v.lower() in game_map}
            if not matched_modes:
                if vals:
                    qs = qs.none()
                continue

            queue = game_queue.by_image() if (matched_modes & {"any", "expert"}) else None
            q_game = Q()
            if "any" in matched_modes:
                q_game |= Q(image_asset_id__in=game_queue.ranked_ids(queue, expert_only=False))
            if "expert" in matched_modes:
                q_game |= Q(image_asset_id__in=game_queue.ranked_ids(queue, expert_only=True))
            if "reported" in matched_modes:
                q_game |= Q(
                    image_asset_id__in=GameReport.objects.filter(status=GameReport.Status.OPEN)
                    .exclude(reporter__username=LABEL_CHECK_USER)
                    .values("roi__image_asset_id")
                )
            if "disputed" in matched_modes:
                q_game |= Q(
                    image_asset_id__in=GameReport.objects.filter(
                        status=GameReport.Status.OPEN,
                        reporter__username=LABEL_CHECK_USER,
                    ).values("roi__image_asset_id")
                )
            if "applied" in matched_modes:
                q_game |= Q(image_asset_id__in=applied_rois().values("image_asset_id"))
            qs = qs.filter(q_game)

        elif cfg["type"] == "db":
            q_part = Q()
            if real_vals:
                q_part |= Q(**{f"{cfg['field']}__in": real_vals})
            if has_na:
                if cfg["field"] == "image_asset__image_date_taken":
                    q_part |= Q(**{f"{cfg['field']}__isnull": True})
                else:
                    q_part |= Q(**{f"{cfg['field']}__isnull": True}) | Q(**{f"{cfg['field']}": ""})
            if q_part:
                qs = qs.filter(q_part)

        elif cfg["type"] == "bool":
            bool_vals = set()
            for v in vals:
                b = _normalize_bool(v)
                if b is not None:
                    bool_vals.add(b)
            if len(bool_vals) == 1:
                qs = qs.filter(**{cfg['field']: list(bool_vals)[0]})

        elif cfg["type"] == "ref":
            q_ref = Q()
            if real_vals:
                # Route directly to the Taxon table via the ForeignKey
                q_ref |= Q(**{f"taxon__{cfg['field']}__in": real_vals})
            if has_na:
                q_ref |= (
                    Q(taxon__isnull=True) | 
                    Q(**{f"taxon__{cfg['field']}": ""}) | 
                    Q(**{f"taxon__{cfg['field']}__isnull": True})
                )
            
            if q_ref:
                qs = qs.filter(q_ref)
            elif vals:
                qs = qs.none()
    return qs

def get_system_user(username: str = "admin"):
    from django.contrib.auth import get_user_model
    """
    Return the user used for attribution in import jobs when uploaded_by is missing.
    Prefers an existing account named `username`. If not found, creates a minimal,
    inactive service account so attribution never fails.
    """
    User = get_user_model()
    try:
        return User.objects.get(username=username)
    except User.DoesNotExist:
        # Create a minimal, non-loginable service user.
        u = User(
            username=username,
            is_staff=True,        # can view admin if you later enable it
            is_superuser=False,   # keep it limited; change if you want
            is_active=False,      # cannot log in; just used for attribution
        )
        u.set_unusable_password()
        u.save()
        return u
