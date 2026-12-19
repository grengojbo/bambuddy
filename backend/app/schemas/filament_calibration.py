"""Schemas for filament calibration."""

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.app.schemas.slicer import BED_TYPES, PresetRef, canonical_bed_type


class PAPatternSpec(BaseModel):
    """The K range of a PA pattern. Defaults are Bambu Studio's for a direct drive extruder."""

    start: float = Field(default=0.0, ge=0)
    end: float = Field(default=0.08, gt=0)
    step: float = Field(default=0.005, gt=0)
    print_numbers: bool = True
    print_axis_titles: bool = True

    @model_validator(mode="after")
    def _end_after_start(self) -> "PAPatternSpec":
        if self.end <= self.start:
            raise ValueError("end must be greater than start")
        return self


class PAPatternStartRequest(BaseModel):
    """Slice a PA pattern for one filament slot and queue it on that printer."""

    printer_id: int
    ams_id: int = Field(description="AMS unit id; 255 for the external spool.")
    tray_id: int = Field(description="Slot in the unit; 0 for a single external spool.")
    printer_preset: PresetRef
    process_preset: PresetRef
    filament_preset: PresetRef
    bed_type: str = "Textured PEI Plate"
    spec: PAPatternSpec = Field(default_factory=PAPatternSpec)

    @field_validator("bed_type")
    @classmethod
    def _known_bed_type(cls, value: str) -> str:
        name = canonical_bed_type(value)
        if name not in BED_TYPES:
            raise ValueError(f"Unknown bed type. Expected one of: {', '.join(sorted(BED_TYPES))}")
        return name


class ReplaceCandidate(BaseModel):
    """A profile in the printer's K table that could make room for a new one."""

    slot_id: int
    name: str
    filament_id: str
    k_value: str
    suggested: bool = Field(description="The one to offer first: its filament is in no slot right now.")
