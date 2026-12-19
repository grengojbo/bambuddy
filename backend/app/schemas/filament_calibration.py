"""Schemas for filament calibration."""

from pydantic import BaseModel, Field, model_validator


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
