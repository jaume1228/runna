from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import exp
from statistics import median
from typing import Mapping, Sequence

from .load import calculate_hrr_load, calculate_session_rpe_load

BASELINE_WINDOW_DAYS = 28
MIN_BASELINE_OBSERVATIONS = 7
ACUTE_TIME_CONSTANT_DAYS = 7
CHRONIC_TIME_CONSTANT_DAYS = 42

MUSCLE_GROUPS = frozenset(
    {"quadriceps", "hamstrings", "glutes", "calves", "core", "upper_body"}
)

# Initial session-RPE load shares by sport; these are tunable heuristics, not
# validated physiological conversion factors.
_SPORT_STRESS_FACTORS: dict[str, tuple[float, float]] = {
    "running": (0.4, 0.2),
    "hiit": (1.0, 1.0),
    "swimming": (0.35, 0.1),
    "cycling": (0.4, 0.15),
    "strength": (1.0, 0.6),
    "other": (0.5, 0.5),
}
_STRENGTH_STRESS_FACTORS: dict[str, tuple[float, float]] = {
    "upper_body": (0.45, 0.25),
    "lower_body": (1.0, 0.8),
    "full_body": (1.0, 0.6),
}


@dataclass(frozen=True)
class RecoveryMetric:
    name: str
    value: float | None
    baseline: float | None
    difference: float | None
    difference_percent: float | None
    baseline_observations: int
    unit: str
    source: str | None = None
    measurement_type: str | None = None


@dataclass(frozen=True)
class LoadEstimate:
    dimension: str
    daily_load: float | None
    acute_ewma: float | None
    chronic_ewma: float | None
    scored_sessions: int
    total_sessions: int
    today_scored_sessions: int
    today_total_sessions: int
    unit: str


@dataclass(frozen=True)
class MuscleGroupEstimate:
    muscle_group: str
    daily_load: float
    acute_ewma: float
    chronic_ewma: float
    exercise_count: int
    today_exercise_count: int


@dataclass(frozen=True)
class RecoveryReport:
    assessment_date: date
    has_observation: bool
    metrics: tuple[RecoveryMetric, ...]
    loads: tuple[LoadEstimate, ...]
    muscle_groups: tuple[MuscleGroupEstimate, ...]
    baseline_window_days: int = BASELINE_WINDOW_DAYS
    minimum_baseline_observations: int = MIN_BASELINE_OBSERVATIONS


def _day(value: object) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise TypeError(f"Expected ISO date, got {type(value).__name__}")


def _number(value: object | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Expected numeric value, got {type(value).__name__}")
    return float(value)


def _baseline_metric(
    name: str,
    current: Mapping[str, object] | None,
    history: Sequence[Mapping[str, object]],
    field: str,
    unit: str,
    source_field: str | None = None,
    type_field: str | None = None,
) -> RecoveryMetric:
    value = None if current is None else _number(current.get(field))
    source = None if current is None or value is None or source_field is None else current.get(source_field)
    measurement_type = (
        None if current is None or value is None or type_field is None else current.get(type_field)
    )
    observations: list[float] = []
    if value is not None:
        for row in history:
            historical_value = _number(row.get(field))
            if historical_value is None:
                continue
            if source_field is not None and row.get(source_field) != source:
                continue
            if type_field is not None and row.get(type_field) != measurement_type:
                continue
            observations.append(historical_value)

    baseline = (
        float(median(observations))
        if len(observations) >= MIN_BASELINE_OBSERVATIONS
        else None
    )
    difference = None if baseline is None or value is None else value - baseline
    difference_percent = (
        None
        if baseline is None or value is None or baseline == 0
        else (value - baseline) / baseline * 100
    )
    return RecoveryMetric(
        name=name,
        value=value,
        baseline=baseline,
        difference=difference,
        difference_percent=difference_percent,
        baseline_observations=len(observations),
        unit=unit,
        source=None if source is None else str(source),
        measurement_type=None if measurement_type is None else str(measurement_type),
    )


def _ewma(
    daily_loads: Mapping[date, float],
    first_activity_date: date | None,
    assessment_date: date,
    time_constant_days: int,
) -> float | None:
    if first_activity_date is None:
        return None
    alpha = 1 - exp(-1 / time_constant_days)
    value = daily_loads.get(first_activity_date, 0.0)
    current_date = first_activity_date + timedelta(days=1)
    while current_date <= assessment_date:
        value = alpha * daily_loads.get(current_date, 0.0) + (1 - alpha) * value
        current_date += timedelta(days=1)
    return value


def _load_estimate(
    dimension: str,
    unit: str,
    activities: Sequence[Mapping[str, object]],
    assessment_date: date,
    resting_hr: float | None,
    max_hr: float | None,
) -> LoadEstimate:
    daily_loads: dict[date, float] = defaultdict(float)
    total_by_day: dict[date, int] = defaultdict(int)
    scored_by_day: dict[date, int] = defaultdict(int)
    scored_sessions = 0
    relevant_sessions = 0
    first_activity_date: date | None = None

    for activity in activities:
        sport = str(activity["sport_type"])
        start_day = _day(activity["start_time"])
        if start_day > assessment_date:
            continue
        if dimension == "running-specific" and sport != "running":
            continue

        relevant_sessions += 1
        total_by_day[start_day] += 1
        first_activity_date = (
            start_day if first_activity_date is None else min(first_activity_date, start_day)
        )
        duration_seconds = int(activity["duration_seconds"])
        value: float | None

        if dimension == "cardiovascular":
            value = calculate_hrr_load(
                duration_seconds,
                _number(activity.get("avg_hr")),
                resting_hr,
                max_hr,
            )
        elif dimension == "running-specific":
            distance_m = _number(activity.get("distance_m"))
            value = None if distance_m is None else distance_m / 1000
        else:
            rpe_load = calculate_session_rpe_load(
                duration_seconds,
                _number(activity.get("session_rpe")),
            )
            if rpe_load is None:
                value = None
            else:
                factors = _SPORT_STRESS_FACTORS[sport]
                if sport == "strength":
                    factors = _STRENGTH_STRESS_FACTORS[str(activity["strength_type"])]
                factor = factors[0] if dimension == "muscular" else factors[1]
                value = rpe_load * factor

        if value is not None:
            scored_sessions += 1
            scored_by_day[start_day] += 1
            daily_loads[start_day] += value

    daily_load: float | None
    if total_by_day.get(assessment_date, 0) == 0:
        daily_load = 0.0
    elif scored_by_day.get(assessment_date, 0) == 0:
        daily_load = None
    else:
        daily_load = daily_loads[assessment_date]

    return LoadEstimate(
        dimension=dimension,
        daily_load=daily_load,
        acute_ewma=(
            _ewma(
                daily_loads,
                first_activity_date,
                assessment_date,
                ACUTE_TIME_CONSTANT_DAYS,
            )
            if scored_sessions
            else None
        ),
        chronic_ewma=(
            _ewma(
                daily_loads,
                first_activity_date,
                assessment_date,
                CHRONIC_TIME_CONSTANT_DAYS,
            )
            if scored_sessions
            else None
        ),
        scored_sessions=scored_sessions,
        total_sessions=relevant_sessions,
        today_scored_sessions=scored_by_day.get(assessment_date, 0),
        today_total_sessions=total_by_day.get(assessment_date, 0),
        unit=unit,
    )


def _muscle_group_estimates(
    exercise_rows: Sequence[Mapping[str, object]],
    assessment_date: date,
) -> tuple[MuscleGroupEstimate, ...]:
    daily_loads: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    exercise_ids: dict[str, set[str]] = defaultdict(set)
    today_exercise_ids: dict[str, set[str]] = defaultdict(set)

    for row in exercise_rows:
        exercise_day = _day(row["start_time"])
        if exercise_day > assessment_date:
            continue
        group = str(row["muscle_group"])
        exercise_id = str(row["exercise_id"])
        sets = int(row["sets"])
        reps = int(row["reps"])
        exercise_rpe = float(row["exercise_rpe"])
        weight = float(row["contribution_weight"])
        daily_loads[group][exercise_day] += sets * reps * (exercise_rpe / 10) * weight
        exercise_ids[group].add(exercise_id)
        if exercise_day == assessment_date:
            today_exercise_ids[group].add(exercise_id)

    result: list[MuscleGroupEstimate] = []
    for group in sorted(daily_loads):
        history = daily_loads[group]
        first_activity_date = min(history)
        result.append(
            MuscleGroupEstimate(
                muscle_group=group,
                daily_load=history.get(assessment_date, 0.0),
                acute_ewma=_ewma(
                    history,
                    first_activity_date,
                    assessment_date,
                    ACUTE_TIME_CONSTANT_DAYS,
                )
                or 0.0,
                chronic_ewma=_ewma(
                    history,
                    first_activity_date,
                    assessment_date,
                    CHRONIC_TIME_CONSTANT_DAYS,
                )
                or 0.0,
                exercise_count=len(exercise_ids[group]),
                today_exercise_count=len(today_exercise_ids[group]),
            )
        )
    return tuple(result)


def build_recovery_report(
    assessment_date: date,
    current: Mapping[str, object] | None,
    history: Sequence[Mapping[str, object]],
    activities: Sequence[Mapping[str, object]],
    exercise_rows: Sequence[Mapping[str, object]],
    heart_rate_profile: tuple[float, float] | None,
) -> RecoveryReport:
    resting_hr = None if heart_rate_profile is None else heart_rate_profile[0]
    max_hr = None if heart_rate_profile is None else heart_rate_profile[1]
    metrics = (
        _baseline_metric("HRV", current, history, "hrv", "source units", "hrv_source", "hrv_type"),
        _baseline_metric(
            "Resting HR", current, history, "resting_hr", "bpm", "resting_hr_source"
        ),
        _baseline_metric(
            "Sleep duration",
            current,
            history,
            "sleep_duration_min",
            "min",
            "sleep_duration_source",
        ),
        _baseline_metric(
            "Sleep quality",
            current,
            history,
            "sleep_quality",
            "/10",
            "sleep_quality_source",
        ),
        _baseline_metric("Subjective fatigue", current, history, "subjective_fatigue", "/10"),
        _baseline_metric("Soreness", current, history, "soreness", "/10"),
    )
    loads = (
        _load_estimate(
            "cardiovascular", "AU", activities, assessment_date, resting_hr, max_hr
        ),
        _load_estimate("muscular", "AU", activities, assessment_date, resting_hr, max_hr),
        _load_estimate("neuromuscular", "AU", activities, assessment_date, resting_hr, max_hr),
        _load_estimate(
            "running-specific", "km", activities, assessment_date, resting_hr, max_hr
        ),
    )
    return RecoveryReport(
        assessment_date=assessment_date,
        has_observation=current is not None,
        metrics=metrics,
        loads=loads,
        muscle_groups=_muscle_group_estimates(exercise_rows, assessment_date),
    )
