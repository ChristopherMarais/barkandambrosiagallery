"""
Validate and load bulk taxonomy facts (.csv, .csv.gz) or legacy knowledge-graph release ZIPs from the website.

Uploaded files and any temporary extraction live inside a private dot-folder under MEDIA_ROOT
(``MEDIA_ROOT / ".knowledge_uploads"``) so both web and Celery worker containers share the same
volume in staging and production, while ``urls.PRIVATE_MEDIA`` blocks every dot-prefixed media path
with HTTP 404. Staged files and temporary folders are always deleted once loading finishes, fails,
or is discarded.
"""
import csv
import gzip
import io
import logging
import os
import re
import shutil
import stat
import tempfile
import uuid
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from . import knowledge_edge_csv, knowledge_load
from .knowledge_models import KnowledgeLoadJob, KnowledgeRelease

logger = logging.getLogger(__name__)

EXPECTED_FILES = {f"{table}.csv.gz": table for table in knowledge_load.TABLES}
MAX_ZIP_BYTES = 2 * 1024 * 1024 * 1024       # 2 GiB compressed upload
MAX_UNPACKED_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB total decompressed CSV bytes
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$")
LOCK_KEY = "knowledge_load:active"
LOCK_TTL = 3600
CHUNK_SIZE = 64 * 1024


def stage_cache_key(job_id):
    return f"knowledge_load:stage:{job_id}"


def live_stage(job):
    """Return the latest stage label, reading Redis during active atomic transactions."""
    if job.status in (KnowledgeLoadJob.Status.QUEUED, KnowledgeLoadJob.Status.LOADING):
        try:
            cached = cache.get(stage_cache_key(job.pk))
            if cached:
                return str(cached)
        except Exception:
            pass
    return job.stage


PUBLIC_ERROR_MESSAGES = {
    "incomplete_upload": "The upload did not arrive completely. Please upload it again.",
    "missing_version": "Enter a label or version name (for example v2.29 or Host plants 2026).",
    "invalid_version": "Label may contain only letters, digits, spaces, dots, underscores and hyphens (up to 40 characters).",
    "invalid_mode": "Bulk uploads always add or update facts (existing facts are not removed).",
    "missing_file": "Choose a .csv, .csv.gz, or .zip file to upload.",
    "invalid_extension": "Unsupported file type. Upload a .csv, .csv.gz, or .zip file.",
    "zip_too_large": "The uploaded file exceeds the maximum allowed size.",
    "invalid_zip": "This file is not a valid ZIP archive.",
    "empty_zip": "The ZIP archive is empty.",
    "has_folders": "ZIP must contain flat .csv.gz files with no folders.",
    "invalid_filename": "Invalid filename inside the ZIP archive.",
    "symlink": "Links are not allowed in the ZIP archive.",
    "encrypted": "Encrypted files are not allowed in the ZIP archive.",
    "unexpected_file": "Unexpected file in ZIP. Only the release's .csv.gz tables are allowed.",
    "duplicate_file": "Duplicate file found inside the ZIP archive.",
    "unpacked_too_large": "Unpacked data exceeds the size limit.",
    "unreadable_table": "A .csv.gz table inside the ZIP could not be read. Please verify the file and try again.",
    "empty_csv": "The CSV file is empty or has no data rows.",
    "bad_columns": "The CSV contains unknown column names. Open 'What do the columns mean?' to check the supported columns.",
    "duplicate_columns": "The CSV repeats a column or uses two aliases for the same column.",
    "missing_columns": "The CSV must include predicate, value, and taxon_id (or taxon_name) columns.",
    "unknown_predicate": "The CSV contains an unrecognized predicate. Open 'What do the columns mean?' to check supported predicates.",
    "unreadable_csv": "Could not read the CSV file. Save it as UTF-8 (.csv or .csv.gz) and try again.",
    "not_waiting": "This upload is no longer waiting to be loaded.",
    "missing_tables": "This release ZIP is missing required tables or facts and cannot be loaded.",
    "staged_missing": "The staged upload file is no longer available. Please upload it again.",
    "busy": "Another bulk facts upload is already running. Wait for it to finish first.",
}
DEFAULT_CHECK_ERROR = "Unable to process the uploaded file. Please verify the file and try again."


class CheckError(Exception):
    """The uploaded file or request cannot be loaded; nothing was changed."""

    def __init__(self, message, code="generic"):
        super().__init__(message)
        self.code = code


def private_upload_dir():
    """
    Private dot-folder inside MEDIA_ROOT for staged uploads and temporary unpacking.
    Shared between web and Celery worker containers; blocked with HTTP 404 by urls.PRIVATE_MEDIA.
    """
    configured = getattr(settings, "KNOWLEDGE_UPLOAD_DIR", None)
    root = Path(configured) if configured else Path(settings.MEDIA_ROOT) / ".knowledge_uploads"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _limits():
    return (
        int(getattr(settings, "KNOWLEDGE_MAX_ZIP_BYTES", MAX_ZIP_BYTES)),
        int(getattr(settings, "KNOWLEDGE_MAX_UNPACKED_BYTES", MAX_UNPACKED_BYTES)),
    )


def clean_version(raw):
    version = re.sub(r"\s+", " ", (raw or "").strip())
    if not version:
        raise CheckError(PUBLIC_ERROR_MESSAGES["missing_version"], code="missing_version")
    if not VERSION_RE.match(version):
        raise CheckError(PUBLIC_ERROR_MESSAGES["invalid_version"], code="invalid_version")
    return version


def clean_mode(raw):
    mode = (raw or "merge").strip().lower()
    if mode != "merge":
        raise CheckError(PUBLIC_ERROR_MESSAGES["invalid_mode"], code="invalid_mode")
    return mode


def _detect_upload_format(filename):
    lower = os.path.basename(filename or "").lower()
    if lower.endswith(".csv.gz"):
        return "edge_csv_gz", ".csv.gz"
    if lower.endswith(".csv"):
        return "edge_csv", ".csv"
    if lower.endswith(".zip"):
        return "release_zip", ".zip"
    raise CheckError(PUBLIC_ERROR_MESSAGES["invalid_extension"], code="invalid_extension")


def _safe_unlink(path):
    if not path:
        return
    try:
        p = Path(path)
        if p.is_file():
            p.unlink()
    except OSError:
        logger.warning("Could not delete staged release file %s", path, exc_info=True)


def _validate_member(info):
    """Refuse folders, symlinks, encrypted files, path tricks, and unexpected filenames."""
    name = info.filename
    if info.is_dir() or name.endswith("/") or name.endswith("\\"):
        raise CheckError(f"ZIP must contain flat .csv.gz files with no folders (found '{name}').", code="has_folders")
    if "/" in name or "\\" in name or ".." in name or ":" in name or "\x00" in name:
        raise CheckError(f"Invalid filename in ZIP: '{name}'.", code="invalid_filename")
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise CheckError(f"Links are not allowed in the ZIP ('{name}').", code="symlink")
    if info.flag_bits & 0x1:
        raise CheckError(f"Encrypted files are not allowed in the ZIP ('{name}').", code="encrypted")
    if name not in EXPECTED_FILES:
        raise CheckError(f"Unexpected file in ZIP: '{name}'. Only the release's .csv.gz tables are allowed.", code="unexpected_file")
    return EXPECTED_FILES[name]


class _ByteBudgetStream(io.RawIOBase):
    """Wraps a readable binary stream and raises CheckError if total bytes read cross the cap."""

    def __init__(self, wrapped, counter, limit):
        self._wrapped = wrapped
        self._counter = counter
        self._limit = limit

    def readable(self):
        return True

    def read(self, size=-1):
        data = self._wrapped.read(size)
        self._counter[0] += len(data)
        if self._counter[0] > self._limit:
            raise CheckError(PUBLIC_ERROR_MESSAGES["unpacked_too_large"], code="unpacked_too_large")
        return data

    def readinto(self, b):
        n = self._wrapped.readinto(b)
        if n:
            self._counter[0] += n
            if self._counter[0] > self._limit:
                raise CheckError(PUBLIC_ERROR_MESSAGES["unpacked_too_large"], code="unpacked_too_large")
        return n


def inspect_zip(zip_path, version):
    """
    Validate a staged ZIP and count rows per table without unpacking to disk or touching the database.
    """
    version = clean_version(version)
    max_zip, max_unpacked = _limits()
    zip_path = Path(zip_path)
    if not zip_path.is_file() or zip_path.stat().st_size > max_zip:
        raise CheckError(PUBLIC_ERROR_MESSAGES["zip_too_large"], code="zip_too_large")

    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile:
        raise CheckError(PUBLIC_ERROR_MESSAGES["invalid_zip"], code="invalid_zip")

    seen = {}
    csv.field_size_limit(2 ** 27)
    unpacked_counter = [0]
    with zf:
        infos = zf.infolist()
        if not infos:
            raise CheckError(PUBLIC_ERROR_MESSAGES["empty_zip"], code="empty_zip")
        total_gz_size = 0
        for info in infos:
            table = _validate_member(info)
            if table in seen:
                raise CheckError(f"Duplicate file in ZIP: '{info.filename}'.", code="duplicate_file")
            total_gz_size += info.file_size
            if total_gz_size > max_unpacked:
                raise CheckError(PUBLIC_ERROR_MESSAGES["unpacked_too_large"], code="unpacked_too_large")
            try:
                with zf.open(info, "r") as member_raw:
                    with gzip.GzipFile(fileobj=member_raw, mode="rb") as gz:
                        guarded = io.BufferedReader(_ByteBudgetStream(gz, unpacked_counter, max_unpacked))
                        text = io.TextIOWrapper(guarded, encoding="utf-8-sig", newline="")
                        reader = csv.reader(text)
                        next(reader, None)  # header row
                        row_count = sum(1 for _ in reader)
            except CheckError:
                raise
            except (OSError, EOFError, UnicodeDecodeError, csv.Error) as exc:
                raise CheckError(f"Could not read '{info.filename}': {exc}", code="unreadable_table")
            seen[table] = row_count

    tables = [{"table": t, "present": t in seen, "rows": seen.get(t, 0)} for t in knowledge_load.TABLES]
    missing = [t["table"] for t in tables if not t["present"]]
    latest = KnowledgeRelease.objects.first()
    already_loaded = KnowledgeRelease.objects.filter(version=version).exists()
    facts_rows = seen.get("facts", 0)
    return {
        "format": "release_zip",
        "mode": "replace",
        "version": version,
        "tables": tables,
        "missing": missing,
        "total_rows": sum(seen.values()),
        "facts_rows": facts_rows,
        "already_loaded": already_loaded,
        "current_version": latest.version if latest else "",
        "ok": not missing and facts_rows > 0,
    }


def _stream_to_private(uploaded_file, dest, max_bytes):
    written = 0
    with open(dest, "wb") as out:
        for chunk in uploaded_file.chunks():
            written += len(chunk)
            if written > max_bytes:
                raise CheckError(PUBLIC_ERROR_MESSAGES["zip_too_large"], code="zip_too_large")
            out.write(chunk)


def stage_upload(uploaded_file, version, user):
    """Legacy helper: save an uploaded ZIP to the private folder, check it, and create a CHECKED job."""
    version = clean_version(version)
    if uploaded_file is None:
        raise CheckError(PUBLIC_ERROR_MESSAGES["missing_file"], code="missing_file")
    max_zip, _ = _limits()
    if getattr(uploaded_file, "size", 0) > max_zip:
        raise CheckError(PUBLIC_ERROR_MESSAGES["zip_too_large"], code="zip_too_large")

    job_id = uuid.uuid4()
    dest = private_upload_dir() / f"release-{job_id}.zip"
    try:
        _stream_to_private(uploaded_file, dest, max_zip)
        summary = inspect_zip(dest, version)
    except Exception:
        _safe_unlink(dest)
        raise

    return KnowledgeLoadJob.objects.create(
        id=job_id,
        version=version,
        original_filename=os.path.basename(getattr(uploaded_file, "name", "") or "release.zip")[:255],
        status=KnowledgeLoadJob.Status.CHECKED,
        stage="Checked. Ready to load." if summary["ok"] else "Checked. Missing required tables or facts.",
        summary=summary,
        zip_path=str(dest),
        uploaded_by=user,
    )


def stage_and_queue_upload(uploaded_file, version, user, *, mode="merge"):
    """
    Save an uploaded .csv, .csv.gz, or legacy .zip into the shared private dot-folder,
    run immediate format/header validation, and atomically create a QUEUED job ready for Celery.
    """
    version = clean_version(version)
    mode = clean_mode(mode)
    if uploaded_file is None:
        raise CheckError(PUBLIC_ERROR_MESSAGES["missing_file"], code="missing_file")

    max_zip, max_unpacked = _limits()
    if getattr(uploaded_file, "size", 0) > max_zip:
        raise CheckError(PUBLIC_ERROR_MESSAGES["zip_too_large"], code="zip_too_large")

    original_name = os.path.basename(getattr(uploaded_file, "name", "") or "")
    fmt, ext = _detect_upload_format(original_name)

    job_id = uuid.uuid4()
    dest = private_upload_dir() / f"upload-{job_id}{ext}"
    try:
        _stream_to_private(uploaded_file, dest, max_zip)
        if fmt in ("edge_csv", "edge_csv_gz"):
            try:
                summary = knowledge_edge_csv.quick_validate(
                    dest,
                    is_gzip=(fmt == "edge_csv_gz"),
                    max_unpacked_bytes=max_unpacked,
                )
            except knowledge_edge_csv.EdgeCSVError as exc:
                raise CheckError(str(exc), code=exc.code) from exc
            summary["mode"] = mode
            summary["version"] = version
        else:
            summary = inspect_zip(dest, version)
            if not summary.get("ok"):
                raise CheckError(PUBLIC_ERROR_MESSAGES["missing_tables"], code="missing_tables")

        with transaction.atomic():
            active = KnowledgeLoadJob.objects.select_for_update().filter(
                status__in=(KnowledgeLoadJob.Status.QUEUED, KnowledgeLoadJob.Status.LOADING)
            ).exists()
            if active:
                raise CheckError(PUBLIC_ERROR_MESSAGES["busy"], code="busy")
            job = KnowledgeLoadJob.objects.create(
                id=job_id,
                version=version,
                original_filename=original_name[:255],
                status=KnowledgeLoadJob.Status.QUEUED,
                stage="Queued for background load...",
                summary=summary,
                zip_path=str(dest),
                uploaded_by=user,
            )
    except Exception:
        _safe_unlink(dest)
        raise

    return job


def discard_job(job):
    """Delete the staged file and mark a CHECKED job as discarded."""
    if job.status != KnowledgeLoadJob.Status.CHECKED:
        return False
    _safe_unlink(job.zip_path)
    job.zip_path = ""
    job.status = KnowledgeLoadJob.Status.DISCARDED
    job.stage = "Discarded."
    job.finished_at = timezone.now()
    job.save(update_fields=["zip_path", "status", "stage", "finished_at"])
    return True


def is_busy():
    return KnowledgeLoadJob.objects.filter(
        status__in=(KnowledgeLoadJob.Status.QUEUED, KnowledgeLoadJob.Status.LOADING)
    ).exists()


def start_load_job(job_id):
    """Atomically mark a CHECKED job as QUEUED if valid and no other load is active."""
    with transaction.atomic():
        job = KnowledgeLoadJob.objects.select_for_update().get(pk=job_id)
        if job.status != KnowledgeLoadJob.Status.CHECKED:
            raise CheckError(PUBLIC_ERROR_MESSAGES["not_waiting"], code="not_waiting")
        if not (job.summary or {}).get("ok"):
            raise CheckError(PUBLIC_ERROR_MESSAGES["missing_tables"], code="missing_tables")
        if not job.zip_path or not Path(job.zip_path).is_file():
            raise CheckError(PUBLIC_ERROR_MESSAGES["staged_missing"], code="staged_missing")
        if is_busy():
            raise CheckError(PUBLIC_ERROR_MESSAGES["busy"], code="busy")
        job.status = KnowledgeLoadJob.Status.QUEUED
        job.stage = "Queued for background load..."
        job.save(update_fields=["status", "stage"])
    return job


def _extract_safely(zip_path, dest_dir):
    """Extract only validated expected .csv.gz members directly into dest_dir with size cap."""
    _, max_unpacked = _limits()
    total_written = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            _validate_member(info)
            target = Path(dest_dir) / info.filename
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_unpacked:
                        raise CheckError("Unpacked data exceeds the size limit.", code="unpacked_too_large")
                    dst.write(chunk)


def run_load_job(job_id):
    """Background worker entry point: load edge-list CSV/CSV.GZ or legacy release ZIP atomically, then clean up."""
    job = KnowledgeLoadJob.objects.filter(pk=job_id).first()
    if job is None or job.status not in (KnowledgeLoadJob.Status.QUEUED, KnowledgeLoadJob.Status.CHECKED):
        return job

    locked = False
    try:
        locked = bool(cache.add(LOCK_KEY, str(job.id), LOCK_TTL))
    except Exception:
        locked = True  # fall back to DB status check if Redis is unavailable

    if not locked:
        job.status = KnowledgeLoadJob.Status.FAILED
        job.error = PUBLIC_ERROR_MESSAGES["busy"]
        job.stage = "Failed."
        job.finished_at = timezone.now()
        _safe_unlink(job.zip_path)
        job.zip_path = ""
        job.save(update_fields=["status", "error", "stage", "finished_at", "zip_path"])
        return job

    extract_dir = None
    zip_path = job.zip_path
    summary = job.summary or {}
    fmt = summary.get("format", "release_zip")
    mode = summary.get("mode", "replace")
    _, max_unpacked = _limits()

    try:
        job.status = KnowledgeLoadJob.Status.LOADING
        job.started_at = timezone.now()
        job.stage = "Reading uploaded CSV..." if fmt in ("edge_csv", "edge_csv_gz") else "Unpacking release..."
        job.save(update_fields=["status", "started_at", "stage"])

        if not zip_path or not Path(zip_path).is_file():
            raise CheckError("Staged upload file not found.", code="staged_missing")

        def say(message):
            msg = str(message)[:120]
            try:
                cache.set(stage_cache_key(job.pk), msg, LOCK_TTL)
            except Exception:
                pass
            KnowledgeLoadJob.objects.filter(pk=job.pk).update(stage=msg)

        if fmt in ("edge_csv", "edge_csv_gz"):
            release, hidden, n_facts, n_sources = knowledge_edge_csv.load(
                zip_path,
                job.version,
                mode=mode,
                is_gzip=(fmt == "edge_csv_gz"),
                say=say,
                max_unpacked_bytes=max_unpacked,
            )
            facts_loaded = n_facts
            sources_loaded = n_sources
        else:
            extract_dir = tempfile.mkdtemp(prefix="unpack-", dir=str(private_upload_dir()))
            _extract_safely(zip_path, extract_dir)
            release, hidden = knowledge_load.load(extract_dir, job.version, say=say)
            facts_loaded = release.facts
            sources_loaded = release.sources

        job.refresh_from_db()
        job.status = KnowledgeLoadJob.Status.DONE
        job.stage = "Loaded."
        job.facts_loaded = facts_loaded
        job.sources_loaded = sources_loaded
        job.facts_hidden = hidden
        job.error = ""
        job.finished_at = timezone.now()
    except (CheckError, knowledge_edge_csv.EdgeCSVError, knowledge_load.LoadError, zipfile.BadZipFile) as exc:
        job.status = KnowledgeLoadJob.Status.FAILED
        job.stage = "Failed."
        message = str(exc)
        if extract_dir and str(extract_dir) in message:
            message = PUBLIC_ERROR_MESSAGES["missing_tables"]
        job.error = message
        job.finished_at = timezone.now()
    except Exception:
        logger.exception("Bulk facts / knowledge release load %s failed", job.id)
        job.status = KnowledgeLoadJob.Status.FAILED
        job.stage = "Failed."
        job.error = "Loading failed unexpectedly. Nothing was changed."
        job.finished_at = timezone.now()
    finally:
        _safe_unlink(zip_path)
        if extract_dir and Path(extract_dir).exists():
            shutil.rmtree(extract_dir, ignore_errors=True)
        job.zip_path = ""
        job.save(update_fields=[
            "status", "stage", "facts_loaded", "sources_loaded", "facts_hidden", "error", "finished_at", "zip_path",
        ])
        try:
            cache.delete(LOCK_KEY)
            cache.delete(stage_cache_key(job.pk))
        except Exception:
            pass
    return job
