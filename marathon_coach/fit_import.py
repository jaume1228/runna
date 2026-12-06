import hashlib
import io
from datetime import datetime
from pathlib import Path

from fitparse import FitFile

from .models import Activity, SportType
from .storage import ActivityStore, ImportResult

_SPORT_MAP: dict[str, SportType] = {
    "running": "running",
    "trail_running": "running",
    "treadmill_running": "running",
    "track_running": "running",
    "swimming": "swimming",
    "lap_swimming": "swimming",
    "open_water": "swimming",
    "cycling": "cycling",
    "road_biking": "cycling",
    "mountain_biking": "cycling",
    "indoor_cycling": "cycling",
    "virtual_cycling": "cycling",
}


def _value(message: object, field_name: str) -> object | None:
    return message.get_value(field_name)  # type: ignore[attr-defined]


def _enum_text(value: object | None) -> str:
    if value is None:
        return ""
    name = getattr(value, "name", value)
    if isinstance(name, bytes):
        name = name.decode("utf-8", errors="replace")
    return str(name).strip().lower().replace(" ", "_")


def _sport_type(sport: object | None, sub_sport: object | None) -> SportType:
    normalized = _enum_text(sport)
    sub_normalized = _enum_text(sub_sport)
    if normalized in {"generic", "unknown", ""}:
        normalized = sub_normalized
    return _SPORT_MAP.get(normalized, "other")


def parse_fit_content(content: bytes, sha256: str) -> list[Activity]:
    fit_file = FitFile(io.BytesIO(content))
    sessions = list(fit_file.get_messages("session"))
    if not sessions:
        raise ValueError("FIT file contains no session records")

    activities: list[Activity] = []
    for index, session in enumerate(sessions):
        start_time = _value(session, "start_time")
        if isinstance(start_time, str):
            start_time = datetime.fromisoformat(start_time)
        if not isinstance(start_time, datetime):
            raise ValueError(f"FIT session {index + 1} has no valid start time")

        duration = _value(session, "total_timer_time")
        if duration is None:
            duration = _value(session, "total_elapsed_time")
        if duration is None:
            raise ValueError(f"FIT session {index + 1} has no duration")
        duration_seconds = round(float(duration))

        activities.append(
            Activity(
                sport_type=_sport_type(_value(session, "sport"), _value(session, "sub_sport")),
                start_time=start_time,
                duration_seconds=duration_seconds,
                distance_m=_optional_float(_value(session, "total_distance")),
                elevation_gain_m=_optional_float(_value(session, "total_ascent")),
                avg_hr=_optional_float(_value(session, "avg_heart_rate")),
                max_hr=_optional_float(_value(session, "max_heart_rate")),
                avg_power=_optional_float(_value(session, "avg_power")),
                source="fit",
                source_id=f"{sha256}:{index}",
                raw_import_sha256=sha256,
            )
        )
    return activities


def _optional_float(value: object | None) -> float | None:
    return None if value is None else float(value)


def import_fit_file(store: ActivityStore, file_path: str | Path) -> ImportResult:
    path = Path(file_path)
    content = path.read_bytes()
    sha256 = hashlib.sha256(content).hexdigest()
    activities = parse_fit_content(content, sha256)
    return store.import_fit_content(content, path.name, sha256, activities)
