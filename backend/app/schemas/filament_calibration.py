"""Schemas for filament calibration."""

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.schemas.print_queue import UTCDatetime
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
    cost_center_id: int | None = Field(default=None, description="Required when billing is enabled.")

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


class FilamentCalibrationResponse(BaseModel):
    """One calibration. ``status`` follows the queue until a result is saved."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    printer_id: int
    mode: str
    material_type: str
    filament_id: str
    filament_preset: str | None
    spool_id: int | None
    ams_id: int
    tray_id: int
    nozzle_diameter: str
    params_json: str
    library_file_id: int | None
    queue_item_id: int | None
    status: str = Field(
        description="queued, printing, printed, failed, cancelled, saved, saved_not_selected or discarded"
    )
    queue_status: str | None = None
    result_value: float | None
    result_json: str | None
    has_photo: bool = False
    photo_source: str | None
    kprofile_name: str | None
    created_by_id: int | None
    created_at: UTCDatetime
    completed_at: UTCDatetime


class KSuggestions(BaseModel):
    """Saved K values for a material and nozzle, newest first."""

    values: list[float]
