from __future__ import annotations
import io
import logging
import tempfile
from typing import BinaryIO

from django.core.files.base import File, ContentFile
from django.core.files.storage import default_storage

from PIL import Image, ImageOps
from .models import Beetles

logger = logging.getLogger(__name__)

# --- Utilities ---

def ensure_thumbnail(beetle, size: int = 96) -> str:
    """
    Build a 96px thumbnail if missing and return the relative storage path.
    Uses Beetles.path_for_thumb96() to compute the canonical location.
    Does nothing if no original image_file or no image_sha256.
    """
    if not beetle.image_file or not beetle.image_sha256:
        return ""

    # Canonical WEBP path
    rel = Beetles.path_for_thumb96(beetle.image_sha256, webp=True)

    # If thumb already exists, done
    try:
        if default_storage.exists(rel):
            return rel
    except Exception:
        pass

    # If original is missing, bail gracefully
    try:
        if not default_storage.exists(beetle.image_file.name):
            return ""
    except Exception:
        return ""

    # Open original from storage (local or S3)
    with beetle.image_file.storage.open(beetle.image_file.name, "rb") as fh, Image.open(fh) as opened:
        try:
            im = ImageOps.exif_transpose(opened)
        except Exception:
            im = opened
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGB")
        im.thumbnail((size, size), Image.LANCZOS)

        buf = io.BytesIO()
        try:
            im.save(buf, format="WEBP", quality=80, method=6)
            buf.seek(0)
            default_storage.save(rel, buf)
            return rel
        except Exception:
            # JPEG fallback
            rel_jpg = Beetles.path_for_thumb96(beetle.image_sha256, webp=False)
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=85, optimize=True)
            buf.seek(0)
            default_storage.save(rel_jpg, buf)
            return rel_jpg

def ensure_display_jpeg(beetle) -> str:
    """
    Checks if a beetle has a TIFF image. If so, generates a JPEG version
    at the path defined by Beetles.path_for_display() if it doesn't exist.
    """
    if not beetle.image_file or not beetle.image_sha256:
        return ""

    # 1. Check if it's a TIFF
    name = beetle.image_file.name.lower()
    if not (name.endswith(".tif") or name.endswith(".tiff")):
        return ""

    # 2. Check if the display JPEG already exists
    rel_path = Beetles.path_for_display(beetle.image_sha256)
    if default_storage.exists(rel_path):
        return rel_path

    # 3. Generate it
    try:
        # Open original
        with beetle.image_file.open("rb") as f:
            img = Image.open(f)
            
            # Fix orientation if needed
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass

            # Convert to RGB (essential for TIFF -> JPEG)
            if img.mode != "RGB":
                img = img.convert("RGB")

            # Save as JPEG
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            buf.seek(0)

            # Write to storage
            default_storage.save(rel_path, ContentFile(buf.getvalue()))
            return rel_path

    except Exception:
        logger.exception("Could not make a display JPEG for beetle %s", beetle.id)
        return ""

def _guess_ext_from_path_or_hdr(tmp_path: str) -> str:
    # Pillow reads the format from the file's header (imghdr, which did this before, leaves Python in 3.13)
    try:
        with Image.open(tmp_path) as probe:
            kind = (probe.format or "").lower()
    except Exception:
        kind = ""
    if kind in {"jpeg", "jpg"}:
        return "jpg"
    if kind in {"png", "bmp", "gif", "tiff", "webp"}:
        return "webp" if kind == "webp" else kind
    return "jpg"

def _ensure_rgb(img: Image.Image) -> Image.Image:
    if img.mode in ("RGB", "L"):
        return img
    if img.mode in ("RGBA", "LA"):
        return img.convert("RGBA")
    return img.convert("RGB")

def _center_crop_square(img: Image.Image) -> Image.Image:
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    return img.crop((left, top, left + side, top + side))

# --- Public entrypoint used by import ---

def write_original_and_thumb96(sha256: str, fileobj: BinaryIO) -> dict:
    """
    Stream ZIP member to temp file, then:
      - Save original to content-addressed path (streaming, no RAM copy)
      - Generate 96x96 thumb
    """
    # 1) Stream to temp file (no large RAM usage); it is deleted when the block ends
    with tempfile.NamedTemporaryFile() as tmp:
        tmp_path = tmp.name
        # Copy in chunks
        for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
            tmp.write(chunk)
        tmp.flush()

        # 2) Guess extension and build original path
        orig_ext = _guess_ext_from_path_or_hdr(tmp_path)
        orig_rel = Beetles.path_for_original(sha256, orig_ext)

        # Save original by streaming from disk to storage; keep if already exists
        if not default_storage.exists(orig_rel):
            with open(tmp_path, "rb") as src:
                default_storage.save(orig_rel, File(src))

        # 3) Open with PIL from temp (EXIF-aware), then make 96x96 thumb
        with Image.open(tmp_path) as img:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = _ensure_rgb(img)
            w, h = img.size

            # Create display JPEG for TIFFs
            if orig_ext in ("tif", "tiff"):
                display_rel = Beetles.path_for_display(sha256)
                if not default_storage.exists(display_rel):
                    buf_display = io.BytesIO()
                    # Save a high-quality JPEG version of the full image
                    img.save(buf_display, format="JPEG", quality=85, optimize=True)
                    default_storage.save(display_rel, ContentFile(buf_display.getvalue()))

            img.thumbnail((96, 96), Image.LANCZOS)
            thumb = img

            # Prefer WEBP; fallback to JPEG if WEBP not available
            thumb_rel = Beetles.path_for_thumb96(sha256, webp=True)
            buf = io.BytesIO()
            try:
                thumb.save(buf, format="WEBP", quality=80, method=4)
            except Exception:
                thumb_rel = Beetles.path_for_thumb96(sha256, webp=False)
                thumb_rgb = thumb.convert("RGB") if thumb.mode != "RGB" else thumb
                buf = io.BytesIO()
                thumb_rgb.save(buf, format="JPEG", quality=85, optimize=True)

            if not default_storage.exists(thumb_rel):
                default_storage.save(thumb_rel, ContentFile(buf.getvalue()))

        return {
            "original_path": orig_rel,
            "thumb_path": thumb_rel,
            "image_size": (w, h),
            "thumb_size": thumb.size,  # the real size: the longest side is 96, the shape follows the photo
        }


# --- The same result in two steps, for the AI page ---

def prepare_original_and_thumb96(sha256: str, data: bytes) -> dict:
    """
    Everything write_original_and_thumb96 would store for these bytes, made in memory and not stored yet. The AI page
    does this while IBBI-AI is still answering, and stores it (store_prepared) only once it knows the photo is kept.
    The files and sizes must stay the same as write_original_and_thumb96's (test_classify_save_fast compares them).
    """
    orig_ext = _guess_ext_from_path_or_hdr(io.BytesIO(data))
    orig_rel = Beetles.path_for_original(sha256, orig_ext)
    files = {orig_rel: data}

    with Image.open(io.BytesIO(data)) as img:
        try:
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass
        img = _ensure_rgb(img)
        w, h = img.size

        # Display JPEG for TIFFs
        if orig_ext in ("tif", "tiff"):
            buf_display = io.BytesIO()
            img.save(buf_display, format="JPEG", quality=85, optimize=True)
            files[Beetles.path_for_display(sha256)] = buf_display.getvalue()

        img.thumbnail((96, 96), Image.LANCZOS)
        thumb = img

        # Prefer WEBP; fallback to JPEG if WEBP not available
        thumb_rel = Beetles.path_for_thumb96(sha256, webp=True)
        buf = io.BytesIO()
        try:
            thumb.save(buf, format="WEBP", quality=80, method=4)
        except Exception:
            thumb_rel = Beetles.path_for_thumb96(sha256, webp=False)
            thumb_rgb = thumb.convert("RGB") if thumb.mode != "RGB" else thumb
            buf = io.BytesIO()
            thumb_rgb.save(buf, format="JPEG", quality=85, optimize=True)
        files[thumb_rel] = buf.getvalue()

    return {
        "original_path": orig_rel,
        "thumb_path": thumb_rel,
        "image_size": (w, h),
        "thumb_size": thumb.size,
        "files": files,  # {storage path: bytes}: the original, a TIFF's display JPEG, the thumbnail
    }


def store_prepared(prepared: dict) -> dict:
    """Store what prepare_original_and_thumb96 made. A file that is already there is kept, as above."""
    for rel, content in prepared["files"].items():
        if not default_storage.exists(rel):
            default_storage.save(rel, ContentFile(content))
    return {key: prepared[key] for key in ("original_path", "thumb_path", "image_size", "thumb_size")}
