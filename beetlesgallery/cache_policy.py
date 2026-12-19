"""Cache-Control rules for static files (WhiteNoise) and uploaded media.

Kept free of Django imports so settings.py can use it.
"""

import posixpath
import re

ONE_YEAR = 365 * 24 * 60 * 60
FIVE_MINUTES = 5 * 60

# WhiteNoise's ManifestStaticFilesStorage names: "css/style.3f2a9c1b8d7e.css"
HASHED_STATIC_NAME = re.compile(r"\.[0-9a-f]{12}\.")

# Content-addressed public image derivatives: safe to cache on browser and CDN for a year.
PUBLIC_CONTENT_ADDRESSED_MEDIA = ("thumbnails/", "crops/", "previews/")
# High-resolution originals and TIFF display JPEGs are access-gated: NEVER "public", so CDNs cannot leak them.
GATED_MEDIA = ("originals/", "display/")
# Private user-owned downloads, logs, and upload staging areas: NEVER CDN-cached, NEVER publicly accessible.
PRIVATE_NO_STORE_MEDIA = (
    "downloads/",
    "upload_error_logs/",
    "uploads/",
    "updates/",
    "prediction_uploads/",
    "tmp_uploads/",
)
MEDIA_IMAGE_CACHE = f"public, max-age={ONE_YEAR}, immutable"
MEDIA_PRIVATE_IMAGE_CACHE = f"private, max-age={ONE_YEAR}, immutable"
MEDIA_PRIVATE_NO_STORE_CACHE = "private, no-store"
MEDIA_OTHER_CACHE = "public, max-age=2592000, immutable"


def normalize_media_path(path: str) -> str:
    """Normalize slashes and dot-segments in a /media/ path before prefix checks."""
    cleaned = posixpath.normpath(str(path or "").replace("\\", "/")).lstrip("/")
    return "" if cleaned == "." else cleaned


def is_gated_media(path: str) -> bool:
    """Return True when the normalized /media/ path targets originals/ or display/."""
    rel = normalize_media_path(path).lower()
    return rel in ("originals", "display") or rel.startswith(GATED_MEDIA)


def is_private_no_store_media(path: str) -> bool:
    """Return True when the normalized /media/ path targets private download, log, or upload dirs."""
    rel = normalize_media_path(path).lower()
    roots = tuple(prefix.rstrip("/") for prefix in PRIVATE_NO_STORE_MEDIA)
    return rel in roots or rel.startswith(PRIVATE_NO_STORE_MEDIA)


def media_cache_control(path: str) -> str:
    """The Cache-Control value for a file served from MEDIA_ROOT, given its path under /media/."""
    rel = normalize_media_path(path).lower()
    if rel in ("originals", "display") or rel.startswith(GATED_MEDIA):
        return MEDIA_PRIVATE_IMAGE_CACHE
    if is_private_no_store_media(rel):
        return MEDIA_PRIVATE_NO_STORE_CACHE
    if rel.startswith(PUBLIC_CONTENT_ADDRESSED_MEDIA):
        return MEDIA_IMAGE_CACHE
    return MEDIA_OTHER_CACHE


def whitenoise_add_headers(headers, path, url):
    """WhiteNoise's WHITENOISE_ADD_HEADERS_FUNCTION: hashed files for a year, everything else for five minutes.

    A hashed name changes whenever the file does, so a year (and immutable) is safe. Other static files get a
    short cache so a redeploy shows up quickly.
    """
    if HASHED_STATIC_NAME.search(url):
        headers["Cache-Control"] = f"public, max-age={ONE_YEAR}, immutable"
    else:
        headers["Cache-Control"] = f"public, max-age={FIVE_MINUTES}"
