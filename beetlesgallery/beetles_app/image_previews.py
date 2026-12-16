"""
Web-sized image previews (~720px WebP) and original-image access gating.

Browsers and public views (Image Browser, Taxonomy Browser, and specimen/AI/game
views for accounts without original-image access) serve a cached ~720px WebP
preview under MEDIA_ROOT/previews/ instead of the archival original. High-resolution
originals under /media/originals/ and /media/display/ remain restricted to signed-in
accounts with download or curator image-work access.
"""
import hashlib
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from .areas import ANNOTATE, BOXES, BULK_VALIDATE, DOWNLOAD, VALIDATE, has_area

logger = logging.getLogger(__name__)

PREVIEW_MAX_SIDE = 720
PREVIEW_WEBP_QUALITY = 78
PREVIEW_JPEG_QUALITY = 82
VERSION = 1

# Areas that entitle a signed-in account to load full-resolution originals (/media/originals/ & /media/display/).
ORIGINAL_ACCESS_AREAS = (DOWNLOAD, ANNOTATE, BOXES, BULK_VALIDATE, VALIDATE)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _webp():
    from PIL import features

    return features.check("webp")


def file_format():
    """("WEBP", "webp", "image/webp"), or JPEG where this Pillow cannot write WebP."""
    return ("WEBP", "webp", "image/webp") if _webp() else ("JPEG", "jpg", "image/jpeg")


def preview_key(asset):
    """
    A strictly lowercase 64-char hex digest for this asset's preview file.
    Uses image_sha256 when it is a valid 64-char hex digest; otherwise hashes the
    validated UUID and stored filename so the path can never contain arbitrary input.
    """
    sha = (getattr(asset, "image_sha256", None) or "").strip().lower()
    if _HEX64.match(sha):
        return sha
    uid = uuid.UUID(str(asset.id))
    file_field = getattr(asset, "image_file", None)
    file_name = (getattr(file_field, "name", None) or "") if file_field else ""
    return hashlib.sha256(f"{uid}|{file_name}".encode("utf-8")).hexdigest()


def preview_name(asset):
    """Relative path under MEDIA_ROOT: previews/{a}/{b}/{key}_{PREVIEW_MAX_SIDE}_v{VERSION}.{ext}."""
    if asset is None or not getattr(asset, "id", None):
        return None
    try:
        key = preview_key(asset)
    except (ValueError, TypeError):
        return None
    ext = file_format()[1]
    return f"previews/{key[:2]}/{key[2:4]}/{key}_{PREVIEW_MAX_SIDE}_v{VERSION}.{ext}"


def preview_path(asset):
    """
    Absolute Path for this asset's cached preview, verified to remain strictly inside
    MEDIA_ROOT/previews/ (defending against any path traversal).
    """
    name = preview_name(asset)
    if name is None:
        return None
    folder = os.path.normpath(os.path.join(settings.MEDIA_ROOT, "previews"))
    path = os.path.normpath(os.path.join(settings.MEDIA_ROOT, name))
    if not path.startswith(folder + os.sep):
        return None
    return Path(path)


def _to_rgb(im):
    from PIL import Image

    if im.mode == "RGB":
        return im
    if im.mode.startswith("I;16"):
        return im.point(lambda px: px * (1.0 / 256.0), mode="L").convert("RGB")
    if im.mode == "P" and "transparency" in im.info:
        im = im.convert("RGBA")
    if im.mode in ("RGBA", "LA"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return im.convert("RGB")


def render_preview(fileobj, max_side=PREVIEW_MAX_SIDE):
    """
    Open an image file object, apply EXIF orientation, convert cleanly to RGB, and
    downscale to at most ``max_side`` px on the longest side (never upscaling).
    """
    from PIL import Image, ImageOps

    with Image.open(fileobj) as im:
        raw_w, raw_h = im.size
        if max(raw_w, raw_h) > max_side * 2:
            im.draft("RGB", (max_side * 2, max_side * 2))
        photo = ImageOps.exif_transpose(im)
        photo = _to_rgb(photo)
        if max(photo.size) > max_side:
            photo.thumbnail((max_side, max_side), Image.LANCZOS)
        else:
            photo = photo.copy()
        return photo


def _source(asset):
    """Open the source image: a TIFF's display JPEG when available (faster), else image_file."""
    name = (asset.image_file.name or "").lower()
    if name.endswith((".tif", ".tiff")) and asset.image_sha256:
        display = asset.path_for_display(asset.image_sha256)
        storage = asset.image_file.storage
        if storage.exists(display):
            return storage.open(display, "rb")
    return asset.image_file.open("rb")


def ensure_preview(asset):
    """
    Return ``(Path, content_type)`` for this asset's web preview, generating and
    atomically caching it under MEDIA_ROOT/previews/ on first request. Returns
    ``(None, None)`` if the asset has no readable source image.
    """
    path = preview_path(asset)
    if path is None:
        return None, None
    fmt, _ext, content_type = file_format()
    if path.exists():
        return path, content_type
    if asset is None or not getattr(asset, "image_file", None):
        return None, None
    try:
        with _source(asset) as fh:
            image = render_preview(fh, PREVIEW_MAX_SIDE)
    except Exception:
        logger.warning("Could not build web preview for image %s", getattr(asset, "id", None), exc_info=True)
        return None, None

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out:
            if fmt == "WEBP":
                image.save(out, format=fmt, quality=PREVIEW_WEBP_QUALITY, method=4)
            else:
                image.save(out, format=fmt, quality=PREVIEW_JPEG_QUALITY, optimize=True)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path, content_type


def preview_url_for(asset_id, file_name, sha256=""):
    """Build the cache-busted preview endpoint URL without needing a full model instance."""
    if not asset_id or not file_name:
        return ""
    try:
        uid = uuid.UUID(str(asset_id))
    except (ValueError, TypeError):
        return ""
    sha = (sha256 or "").strip().lower()
    if _HEX64.match(sha):
        version_key = f"{sha[:12]}v{VERSION}"
    else:
        digest = hashlib.sha256(f"{uid}|{file_name}|{VERSION}".encode("utf-8")).hexdigest()[:12]
        version_key = f"{digest}v{VERSION}"
    return f"{reverse('image_preview', args=[uid])}?v={version_key}"


def preview_url(asset):
    """Return /images/<asset.id>/preview/?v=<short_key>, or '' if the asset has no image_file."""
    if asset is None or not getattr(asset, "image_file", None):
        return ""
    return preview_url_for(
        asset.id,
        asset.image_file.name,
        getattr(asset, "image_sha256", "") or "",
    )


def can_access_originals(user):
    """
    True iff ``user`` is a signed-in, active account with DOWNLOAD or any curator
    image-work access switch (ANNOTATE, BOXES, BULK_VALIDATE, VALIDATE).
    """
    if user is None or not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return False
    return any(has_area(user, area) for area in ORIGINAL_ACCESS_AREAS)


def best_url_for(asset_or_beetle, user):
    """
    Return the highest-quality URL this ``user`` may load for an ImageAsset or Beetles
    record: ``display_url`` if they can access originals, otherwise ``preview_url``.
    """
    if asset_or_beetle is None:
        return ""
    asset = getattr(asset_or_beetle, "image_asset", asset_or_beetle)
    if asset is None or not getattr(asset, "image_file", None):
        return ""
    if can_access_originals(user):
        return asset.display_url
    return preview_url(asset)
