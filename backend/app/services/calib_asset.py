"""Scaffold files the calibration prints are built from."""

from dataclasses import dataclass
from pathlib import Path

_ASSETS_DIR = Path(__file__).resolve().parent.parent / "data" / "calib_assets"


@dataclass(frozen=True)
class CalibAsset:
    """A scaffold file and its format (``"3mf"``)."""

    path: Path
    kind: str


def pa_pattern_asset() -> CalibAsset:
    """Bambu Studio's PA pattern project. See ``calib_assets/LICENSE.md``."""
    return CalibAsset(path=_ASSETS_DIR / "pressure_advance" / "pa_pattern.3mf", kind="3mf")
