from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Literal

SportType = Literal["running", "swimming", "cycling", "hiit", "strength", "other"]
StrengthType = Literal["upper_body", "lower_body", "full_body"]
ActivitySource = Literal["fit", "manual"]

SPORT_TYPES = frozenset({"running", "swimming", "cycling", "hiit", "strength", "other"})
STRENGTH_TYPES = frozenset({"upper_body", "lower_body", "full_body"})


@dataclass(frozen=True)
class Activity:
    sport_type: SportType
    start_time: datetime
    duration_seconds: int
    distance_m: float | None = None
    elevation_gain_m: float | None = None
    avg_hr: float | None = None
    max_hr: float | None = None
    avg_power: float | None = None
    session_rpe: float | None = None
    notes: str | None = None
    strength_type: StrengthType | None = None
    source: ActivitySource = "manual"
    source_id: str | None = None
    raw_import_sha256: str | None = None

    def __post_init__(self) -> None:
        if self.sport_type not in SPORT_TYPES:
            raise ValueError(f"Unsupported sport type: {self.sport_type}")
        if not isinstance(self.start_time, datetime):
            raise ValueError("start_time must be a datetime")
        if (
            isinstance(self.duration_seconds, bool)
            or not isinstance(self.duration_seconds, int)
            or self.duration_seconds <= 0
        ):
            raise ValueError("duration_seconds must be a positive integer")
        if self.source not in {"fit", "manual"}:
            raise ValueError(f"Unsupported activity source: {self.source}")
        if self.strength_type not in STRENGTH_TYPES and self.strength_type is not None:
            raise ValueError(f"Unsupported strength type: {self.strength_type}")
        if (self.sport_type == "strength") != (self.strength_type is not None):
            raise ValueError("Strength activities require a strength_type; other sports must omit it")
        if self.source == "fit" and self.raw_import_sha256 is None:
            raise ValueError("FIT activities must reference their preserved raw import")
        if self.source == "manual" and self.raw_import_sha256 is not None:
            raise ValueError("Manual activities cannot reference a FIT import")
        if self.source_id is not None and not self.source_id.strip():
            raise ValueError("source_id cannot be blank")
        if self.session_rpe is not None:
            if (
                isinstance(self.session_rpe, bool)
                or not isinstance(self.session_rpe, (int, float))
                or not isfinite(self.session_rpe)
                or not 1 <= self.session_rpe <= 10
            ):
                raise ValueError("session_rpe must be between 1 and 10")

        for field_name in ("distance_m", "elevation_gain_m", "avg_hr", "max_hr", "avg_power"):
            value = getattr(self, field_name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value < 0
            ):
                raise ValueError(f"{field_name} must be a finite, non-negative number")
