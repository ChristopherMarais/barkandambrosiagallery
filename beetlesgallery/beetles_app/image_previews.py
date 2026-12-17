"""
Web-sized image previews (~720px WebP and ~320px card WebP) and original-image access gating.

Browsers and public views (Image Browser, Taxonomy Browser, and specimen/AI/game
views for accounts without original-image access) serve cached WebP previews under
MEDIA_ROOT/previews/ instead of the archival original:
  - ~720px WebP for specimen/hero/lead photos and Image Browser cards
  - ~320px WebP for compact Taxonomy Browser cards and species thumbnail grids
Once a preview file exists on disk, URL builders point directly to /media/previews/...
so static media serving answers with 1-year immutable caching and zero database queries.
High-resolution originals under /media/originals/ and /media/display/ remain restricted
to signed-in accounts with download or curator image-work access.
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
CARD_PREVIEW_MAX_SIDE = 320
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


def _preview_key_for(asset_id, file_name, sha256=""):
    """Deterministic lowercase 64-char hex digest from valid image_sha256 or validated UUID + filename."""
    sha = (sha256 or "").strip().lower()
    if _HEX64.match(sha):
        return sha
    uid = uuid.UUID(str(asset_id))
    return hashlib.sha256(f"{uid}|{file_name or ''}".encode("utf-8")).hexdigest()


def preview_key(asset):
    """
    A strictly lowercase 64-char hex digest for this asset's preview file.
    Uses image_sha256 when it is a valid 64-char hex digest; otherwise hashes the
    validated UUID and stored filename so the path can never contain arbitrary input.
    """
    sha = (getattr(asset, "image_sha256", None) or "").strip().lower()
    if _HEX64.match(sha):
        return sha
    file_field = getattr(asset, "image_file", None)
    file_name = (getattr(file_field, "name", None) or "") if file_field else ""
    return _preview_key_for(asset.id, file_name, sha)


def _preview_name_for(asset_id, file_name, sha256="", max_side=PREVIEW_MAX_SIDE):
    """Deterministic relative path under MEDIA_ROOT: previews/{a}/{b}/{key}_{max_side}_v{VERSION}.{ext}."""
    if not asset_id:
        return None
    try:
        size = int(max_side)
        if size <= 0:
            return None
        key = _preview_key_for(asset_id, file_name, sha256)
    except (ValueError, TypeError):
        return None
    ext = file_format()[1]
    return f"previews/{key[:2]}/{key[2:4]}/{key}_{size}_v{VERSION}.{ext}"


def preview_name(asset, max_side=PREVIEW_MAX_SIDE):
    """Relative path under MEDIA_ROOT: previews/{a}/{b}/{key}_{max_side}_v{VERSION}.{ext}."""
    if asset is None or not getattr(asset, "id", None):
        return None
    try:
        size = int(max_side)
        if size <= 0:
            return None
        key = preview_key(asset)
    except (ValueError, TypeError):
        return None
    ext = file_format()[1]
    return f"previews/{key[:2]}/{key[2:4]}/{key}_{size}_v{VERSION}.{ext}"


def _safe_preview_abs_path(rel_name):
    """Resolve ``rel_name`` strictly inside MEDIA_ROOT/previews/, rejecting any path traversal."""
    if not rel_name:
        return None
    folder = os.path.normpath(os.path.join(settings.MEDIA_ROOT, "previews"))
    path = os.path.normpath(os.path.join(settings.MEDIA_ROOT, rel_name))
    if not path.startswith(folder + os.sep):
        return None
    return Path(path)


def preview_path(asset, max_side=PREVIEW_MAX_SIDE):
    """
    Absolute Path for this asset's cached preview, verified to remain strictly inside
    MEDIA_ROOT/previews/ (defending against any path traversal).
    """
    name = preview_name(asset, max_side=max_side)
    return _safe_preview_abs_path(name)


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


def ensure_preview(asset, max_side=PREVIEW_MAX_SIDE):
    """
    Return ``(Path, content_type)`` for this asset's web preview at ``max_side`` px,
    generating and atomically caching it under MEDIA_ROOT/previews/ on first request.
    When generating a smaller derivative (e.g. 320px card preview) and the 720px preview
    already exists on disk, downscales from the 720px preview instead of reopening the
    original file. Returns ``(None, None)`` if the asset has no readable source image.
    """
    path = preview_path(asset, max_side=max_side)
    if path is None:
        return None, None
    fmt, _ext, content_type = file_format()
    if path.exists():
        return path, content_type
    if asset is None or not getattr(asset, "image_file", None):
        return None, None

    image = None
    if max_side < PREVIEW_MAX_SIDE:
        larger_path = preview_path(asset, max_side=PREVIEW_MAX_SIDE)
        if larger_path is not None and larger_path.is_file():
            try:
                with open(larger_path, "rb") as fh:
                    image = render_preview(fh, max_side)
            except Exception:
                logger.warning(
                    "Could not downscale %spx preview for image %s; falling back to source",
                    PREVIEW_MAX_SIDE,
                    getattr(asset, "id", None),
                    exc_info=True,
                )

    if image is None:
        try:
            with _source(asset) as fh:
                image = render_preview(fh, max_side)
        except Exception:
            logger.warning(
                "Could not build %spx web preview for image %s",
                max_side,
                getattr(asset, "id", None),
                exc_info=True,
            )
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


def direct_preview_url_if_exists(asset_id, file_name, sha256="", max_side=PREVIEW_MAX_SIDE):
    """
    Return ``/media/previews/...`` when the cached preview file is already on disk
    (served directly with 1-year immutable Cache-Control and zero DB queries), else ``""``.
    """
    if not asset_id or not file_name:
        return ""
    rel_name = _preview_name_for(asset_id, file_name, sha256, max_side=max_side)
    abs_path = _safe_preview_abs_path(rel_name)
    if abs_path is not None and os.path.isfile(abs_path):
        return f"{settings.MEDIA_URL.rstrip('/')}/{rel_name}"
    return ""


def _version_key_for(uid, file_name, sha256=""):
    sha = (sha256 or "").strip().lower()
    if _HEX64.match(sha):
        return f"{sha[:12]}v{VERSION}"
    digest = hashlib.sha256(f"{uid}|{file_name}|{VERSION}".encode("utf-8")).hexdigest()[:12]
    return f"{digest}v{VERSION}"


def preview_url_for(asset_id, file_name, sha256="", prefer_direct=True):
    """
    Build the ~720px preview URL without needing a full model instance: direct
    ``/media/previews/...`` when already cached on disk (and ``prefer_direct=True``),
    otherwise the on-demand ``/images/<uuid>/preview/?v=...`` endpoint.
    """
    if not asset_id or not file_name:
        return ""
    try:
        uid = uuid.UUID(str(asset_id))
    except (ValueError, TypeError):
        return ""
    if prefer_direct:
        direct = direct_preview_url_if_exists(uid, file_name, sha256, max_side=PREVIEW_MAX_SIDE)
        if direct:
            return direct
    version_key = _version_key_for(uid, file_name, sha256)
    return f"{reverse('image_preview', args=[uid])}?v={version_key}"


def preview_url(asset, prefer_direct=True):
    """Return the ~720px preview URL for ``asset``, or '' if it has no image_file."""
    if asset is None or not getattr(asset, "image_file", None):
        return ""
    return preview_url_for(
        asset.id,
        asset.image_file.name,
        getattr(asset, "image_sha256", "") or "",
        prefer_direct=prefer_direct,
    )


def card_preview_url_for(asset_id, file_name, sha256="", prefer_direct=True):
    """
    Build the lightweight ~320px card preview URL without needing a full model instance:
    direct ``/media/previews/...`` when already cached on disk (and ``prefer_direct=True``),
    otherwise the on-demand ``/images/<uuid>/card/?v=...`` endpoint.
    """
    if not asset_id or not file_name:
        return ""
    try:
        uid = uuid.UUID(str(asset_id))
    except (ValueError, TypeError):
        return ""
    if prefer_direct:
        direct = direct_preview_url_if_exists(uid, file_name, sha256, max_side=CARD_PREVIEW_MAX_SIDE)
        if direct:
            return direct
    version_key = _version_key_for(uid, file_name, sha256)
    return f"{reverse('image_card_preview', args=[uid])}?v={version_key}"


def card_preview_url(asset, prefer_direct=True):
    """Return the ~320px card preview URL for ``asset``, or '' if it has no image_file."""
    if asset is None or not getattr(asset, "image_file", None):
        return ""
    return card_preview_url_for(
        asset.id,
        asset.image_file.name,
        getattr(asset, "image_sha256", "") or "",
        prefer_direct=prefer_direct,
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
