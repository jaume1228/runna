from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from typing import Mapping, Sequence

MARATHON_DISTANCE_M = 42_195
RIEGEL_EXPONENT = 1.06
ENDURANCE_WEEKS = 8


@dataclass(frozen=True)
class RaceResult:
    result_date: date
    event_name: str
    event_type: str
    distance_m: int
    duration_seconds: int
    projected_marathon_seconds: int
    age_days: int


@dataclass(frozen=True)
class WeeklyMileage:
    week_start: date
    distance_m: float | None
    run_count: int
    missing_distance_runs: int
    longest_known_run_m: float | None


@dataclass(frozen=True)
class EnduranceSummary:
    complete_weeks: tuple[WeeklyMileage, ...]
    weeks_with_runs: int
    total_runs: int
    known_distance_m: float | None
    missing_distance_runs: int
    average_weekly_distance_m: float | None
    longest_run_m: float | None
    longest_run_date: date | None
    current_week_distance_m: float | None
    current_week_run_count: int
    current_week_missing_distance_runs: int
    current_week_longest_known_run_m: float | None


@dataclass(frozen=True)
class MarathonAssessment:
    assessment_date: date
    race_name: str | None
    race_date: date | None
    target_time_seconds: int | None
    target_pace_seconds_per_km: float | None
    days_to_race: int | None
    latest_result: RaceResult | None
    target_gap_seconds: int | None
    future_target_projection_seconds: int | None
    endurance: EnduranceSummary
    riegel_exponent: float = RIEGEL_EXPONENT
    future_projection_note: str = (
        "Not estimated: no planned training block or validated individual-response model."
    )


def calculate_riegel_time(
    result_time_seconds: int,
    result_distance_m: int,
    target_distance_m: int = MARATHON_DISTANCE_M,
    exponent: float = RIEGEL_EXPONENT,
) -> int:
    if (
        isinstance(result_time_seconds, bool)
        or not isinstance(result_time_seconds, int)
        or result_time_seconds <= 0
    ):
        raise ValueError("result_time_seconds must be a positive integer")
    if (
        isinstance(result_distance_m, bool)
        or not isinstance(result_distance_m, int)
        or result_distance_m <= 0
    ):
        raise ValueError("result_distance_m must be a positive integer")
    if (
        isinstance(target_distance_m, bool)
        or not isinstance(target_distance_m, int)
        or target_distance_m <= 0
    ):
        raise ValueError("target_distance_m must be a positive integer")
    if (
        isinstance(exponent, bool)
        or not isinstance(exponent, (int, float))
        or not isfinite(exponent)
        or exponent <= 0
    ):
        raise ValueError("exponent must be a positive, finite number")
    projected = result_time_seconds * (target_distance_m / result_distance_m) ** exponent
    return round(projected)


def _day(value: object) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise TypeError(f"Expected ISO date, got {type(value).__name__}")


def _endurance_summary(
    activities: Sequence[Mapping[str, object]],
    assessment_date: date,
) -> EnduranceSummary:
    current_week_start = assessment_date - timedelta(days=assessment_date.weekday())
    history_end = current_week_start
    history_start = history_end - timedelta(weeks=ENDURANCE_WEEKS)
    weekly_stats: dict[date, dict[str, float | int]] = {
        history_start + timedelta(weeks=index): {
            "distance_m": 0.0,
            "run_count": 0,
            "missing_distance_runs": 0,
        }
        for index in range(ENDURANCE_WEEKS)
    }
    weekly_longest_runs: dict[date, float] = {}
    longest_run_m: float | None = None
    longest_run_date: date | None = None
    current_week_distance = 0.0
    current_week_longest_run: float | None = None
    current_week_run_count = 0
    current_week_missing = 0
    total_runs = 0
    known_distance = 0.0
    known_distance_runs = 0
    missing_distance_runs = 0

    for activity in activities:
        activity_date = _day(activity["start_time"])
        if activity_date > assessment_date or activity["sport_type"] != "running":
            continue
        distance = activity["distance_m"]
        if history_start <= activity_date < history_end:
            total_runs += 1
            week_start = activity_date - timedelta(days=activity_date.weekday())
            stats = weekly_stats[week_start]
            stats["run_count"] = int(stats["run_count"]) + 1
            if distance is None:
                stats["missing_distance_runs"] = int(stats["missing_distance_runs"]) + 1
                missing_distance_runs += 1
            else:
                metres = float(distance)
                stats["distance_m"] = float(stats["distance_m"]) + metres
                known_distance += metres
                known_distance_runs += 1
                if week_start not in weekly_longest_runs or metres > weekly_longest_runs[week_start]:
                    weekly_longest_runs[week_start] = metres
                if longest_run_m is None or metres > longest_run_m:
                    longest_run_m = metres
                    longest_run_date = activity_date
        elif current_week_start <= activity_date <= assessment_date:
            current_week_run_count += 1
            if distance is None:
                current_week_missing += 1
            else:
                metres = float(distance)
                current_week_distance += metres
                if current_week_longest_run is None or metres > current_week_longest_run:
                    current_week_longest_run = metres

    weeks = tuple(
        WeeklyMileage(
            week_start=week_start,
            distance_m=(
                None
                if int(values["run_count"]) > 0
                and int(values["missing_distance_runs"]) == int(values["run_count"])
                else float(values["distance_m"])
            ),
            run_count=int(values["run_count"]),
            missing_distance_runs=int(values["missing_distance_runs"]),
            longest_known_run_m=weekly_longest_runs.get(week_start),
        )
        for week_start, values in sorted(weekly_stats.items())
    )
    weeks_with_runs = sum(week.run_count > 0 for week in weeks)
    distance_complete = total_runs > 0 and missing_distance_runs == 0
    return EnduranceSummary(
        complete_weeks=weeks,
        weeks_with_runs=weeks_with_runs,
        total_runs=total_runs,
        known_distance_m=(
            known_distance if known_distance_runs else None
        ),
        missing_distance_runs=missing_distance_runs,
        average_weekly_distance_m=(
            known_distance / ENDURANCE_WEEKS if distance_complete else None
        ),
        longest_run_m=longest_run_m,
        longest_run_date=longest_run_date,
        current_week_distance_m=(
            None
            if current_week_run_count > 0 and current_week_missing == current_week_run_count
            else current_week_distance
        ),
        current_week_run_count=current_week_run_count,
        current_week_missing_distance_runs=current_week_missing,
        current_week_longest_known_run_m=current_week_longest_run,
    )


def build_marathon_assessment(
    assessment_date: date,
    goal: Mapping[str, object] | None,
    results: Sequence[Mapping[str, object]],
    activities: Sequence[Mapping[str, object]],
) -> MarathonAssessment:
    eligible_results = [
        row for row in results if _day(row["result_date"]) <= assessment_date
    ]
    latest_result: RaceResult | None = None
    if eligible_results:
        row = max(eligible_results, key=lambda item: _day(item["result_date"]))
        result_date = _day(row["result_date"])
        duration_seconds = int(row["duration_seconds"])
        distance_m = int(row["distance_m"])
        latest_result = RaceResult(
            result_date=result_date,
            event_name=str(row["event_name"]),
            event_type=str(row["event_type"]),
            distance_m=distance_m,
            duration_seconds=duration_seconds,
            projected_marathon_seconds=calculate_riegel_time(
                duration_seconds,
                distance_m,
            ),
            age_days=(assessment_date - result_date).days,
        )

    race_name = None if goal is None else str(goal["race_name"])
    race_date = None if goal is None else _day(goal["race_date"])
    target_time = None if goal is None else int(goal["target_time_seconds"])
    target_gap = (
        None
        if latest_result is None or target_time is None
        else latest_result.projected_marathon_seconds - target_time
    )
    target_pace = (
        None
        if target_time is None
        else target_time / (MARATHON_DISTANCE_M / 1000)
    )
    return MarathonAssessment(
        assessment_date=assessment_date,
        race_name=race_name,
        race_date=race_date,
        target_time_seconds=target_time,
        target_pace_seconds_per_km=target_pace,
        days_to_race=None if race_date is None else (race_date - assessment_date).days,
        latest_result=latest_result,
        target_gap_seconds=target_gap,
        future_target_projection_seconds=None,
        endurance=_endurance_summary(activities, assessment_date),
    )
