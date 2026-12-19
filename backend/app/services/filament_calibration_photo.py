"""The photo kept with a calibration result: the user's own, or the printer camera's."""

import asyncio
import logging

from fastapi import HTTPException

from backend.app.api.routes.camera import _snapshot_response
from backend.app.core.config import settings
from backend.app.models.printer import Printer
from backend.app.services.camera_light import camera_light
from backend.app.utils.safe_path import safe_join_under

logger = logging.getLogger(__name__)

PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
PHOTO_DIR = "calibrations"


def validate_photo(content_type: str, data: bytes) -> str:
    """The extension to store the photo under, read from its bytes. 413 / 415 when it is no good."""
    if len(data) > PHOTO_MAX_BYTES:
        raise HTTPException(413, "The photo is larger than 10 MB")
    if content_type in PHOTO_TYPES:
        if data.startswith(b"\xff\xd8\xff"):
            return ".jpg"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return ".png"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
    raise HTTPException(415, "The photo must be a JPEG, PNG or WebP image")


async def store_photo(cal_id: int, data: bytes, ext: str) -> str:
    """Write the photo under the data directory; returns its path relative to it."""
    relative = f"{PHOTO_DIR}/{cal_id}{ext}"
    target = safe_join_under(settings.base_dir, relative)

    def _write() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    await asyncio.to_thread(_write)
    return relative


async def camera_fallback(printer: Printer) -> bytes | None:
    """A frame from the printer's camera, or None. A calibration is saved without one too."""
    try:
        async with camera_light(printer):
            return (await _snapshot_response(printer.id, printer)).body
    except Exception as e:
        logger.info("No camera photo for the calibration on printer %s: %s", printer.id, e)
        return None
