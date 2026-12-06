from dataclasses import dataclass
from datetime import date, timedelta
from typing import Mapping, Sequence

from .recovery import RecoveryReport
from .training import PlannedWorkout

MIN_RECOVERY_SIGNALS = 2
HIGH_SUBJECTIVE_SCORE = 7
HRV_DROP_PERCENT = -10.0
RESTING_HR_RISE_PERCENT = 5.0
SLEEP_DROP_MINUTES = -60.0
HIGH_CROSS_TRAINING_RPE = 8.0
RECENT_ACTIVITY_DAYS = 2
UPCOMING_WINDOW_DAYS = 3
REDUCED_SESSION_FACTOR = 0.8
DISTANCE_TOLERANCE = 0.15
DURATION_TOLERANCE = 0.20

_KEY_WORKOUTS = frozenset(
    {"tempo", "intervals", "marathon_pace", "long_run", "hiit", "strength_lower"}
)


@dataclass(frozen=True)
class RecommendationDraft:
    workout_id: str
    action: str
    proposed_sport_type: str
    proposed_workout_type: str
    proposed_distance_target_km: float | None
    proposed_duration_target_min: float | None
    proposed_intensity_target: str
    proposed_pace_target: str | None
    proposed_description: str
    reasons: tuple[str, ...]
    indicators: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class RecommendationSummary:
    recommendation_id: str
    scheduled_date: date
    action: str
    original_workout_type: str
    proposed_workout_type: str
    reasons: tuple[str, ...]
    status: str


@dataclass(frozen=True)
class WorkoutMatchSummary:
    scheduled_date: date
    sport_type: str
    workout_type: str
    activity_id: str
    planned_distance_m: float | None
    actual_distance_m: float | None
    planned_duration_seconds: int | None
    actual_duration_seconds: int
    session_rpe: float | None
    completed_as_planned: bool | None


@dataclass(frozen=True)
class AdaptiveEvaluation:
    plan_id: str
    assessment_date: date
    matched_activity_count: int
    matched_workouts: tuple[WorkoutMatchSummary, ...]
    ambiguous_match_count: int
    unmatched_activity_count: int
    unmatched_past_workout_count: int
    pending_recommendations: tuple[RecommendationSummary, ...]


@dataclass(frozen=True)
class RecommendationResolution:
    recommendation_id: str
    decision: str
    action: str


def assess_completion(
    planned_distance_m: float | None,
    planned_duration_seconds: int | None,
    actual_distance_m: float | None,
    actual_duration_seconds: int,
) -> bool | None:
    comparisons: list[bool] = []
    if planned_distance_m is not None and actual_distance_m is not None and planned_distance_m > 0:
        comparisons.append(
            abs(actual_distance_m - planned_distance_m) / planned_distance_m
            <= DISTANCE_TOLERANCE
        )
    if planned_duration_seconds is not None and planned_duration_seconds > 0:
        comparisons.append(
            abs(actual_duration_seconds - planned_duration_seconds)
            / planned_duration_seconds
            <= DURATION_TOLERANCE
        )
    return all(comparisons) if comparisons else None


def _recovery_signals(report: RecoveryReport) -> tuple[tuple[str, float], ...]:
    if not report.has_observation:
        return ()
    metrics = {metric.name: metric for metric in report.metrics}
    signals: list[tuple[str, float]] = []

    fatigue = metrics["Subjective fatigue"].value
    if fatigue is not None and fatigue >= HIGH_SUBJECTIVE_SCORE:
        signals.append(("subjective_fatigue", fatigue))

    soreness = metrics["Soreness"].value
    if soreness is not None and soreness >= HIGH_SUBJECTIVE_SCORE:
        signals.append(("soreness", soreness))

    hrv_change = metrics["HRV"].difference_percent
    if hrv_change is not None and hrv_change <= HRV_DROP_PERCENT:
        signals.append(("hrv_drop_percent", hrv_change))

    resting_hr_change = metrics["Resting HR"].difference_percent
    if (
        resting_hr_change is not None
        and resting_hr_change >= RESTING_HR_RISE_PERCENT
    ):
        signals.append(("resting_hr_rise_percent", resting_hr_change))

    sleep_change = metrics["Sleep duration"].difference
    if sleep_change is not None and sleep_change <= SLEEP_DROP_MINUTES:
        signals.append(("sleep_drop_minutes", sleep_change))
    return tuple(signals)


def _recent_high_effort_cross_training(
    activities: Sequence[Mapping[str, object]],
    assessment_date: date,
) -> tuple[tuple[str, float], ...]:
    signals: list[tuple[str, float]] = []
    first_date = assessment_date - timedelta(days=RECENT_ACTIVITY_DAYS)
    for activity in activities:
        activity_date = date.fromisoformat(str(activity["start_time"])[:10])
        rpe = activity["session_rpe"]
        if (
            first_date <= activity_date <= assessment_date
            and rpe is not None
            and float(rpe) >= HIGH_CROSS_TRAINING_RPE
            and (
                activity["sport_type"] == "hiit"
                or (
                    activity["sport_type"] == "strength"
                    and activity["strength_type"] in {"lower_body", "full_body"}
                )
            )
        ):
            signal_name = (
                "high_rpe_hiit"
                if activity["sport_type"] == "hiit"
                else f"high_rpe_strength_{activity['strength_type']}"
            )
            signals.append((signal_name, float(rpe)))
    return tuple(signals)


def _signal_reason(name: str, value: float) -> str:
    if name == "subjective_fatigue":
        return f"Reported fatigue is high ({value:.0f}/10)."
    if name == "soreness":
        return f"Reported soreness is high ({value:.0f}/10)."
    if name == "hrv_drop_percent":
        return f"HRV is {abs(value):.1f}% below its matching personal baseline."
    if name == "resting_hr_rise_percent":
        return f"Resting HR is {value:.1f}% above its matching personal baseline."
    if name == "sleep_drop_minutes":
        return f"Sleep duration is {abs(value):.0f} minutes below its matching baseline."
    if name.startswith("high_rpe_hiit"):
        return f"Recent HIIT session RPE was high ({value:.0f}/10)."
    if name.endswith("full_body"):
        return f"Recent full-body strength session RPE was high ({value:.0f}/10)."
    return f"Recent lower-body strength session RPE was high ({value:.0f}/10)."


def build_recommendations(
    assessment_date: date,
    recovery_report: RecoveryReport,
    upcoming_workouts: Sequence[PlannedWorkout],
    recent_activities: Sequence[Mapping[str, object]],
    blocked_workout_ids: set[str],
) -> tuple[RecommendationDraft, ...]:
    signals = (
        *_recovery_signals(recovery_report),
        *_recent_high_effort_cross_training(recent_activities, assessment_date),
    )
    if len(signals) < MIN_RECOVERY_SIGNALS:
        return ()

    reasons = tuple(_signal_reason(name, value) for name, value in signals)
    recommendations: list[RecommendationDraft] = []
    last_recommendation_date = assessment_date + timedelta(days=UPCOMING_WINDOW_DAYS)
    for workout in upcoming_workouts:
        if (
            workout.workout_id is None
            or workout.workout_id in blocked_workout_ids
            or workout.scheduled_date <= assessment_date
            or workout.scheduled_date > last_recommendation_date
            or workout.status != "planned"
            or workout.workout_type not in _KEY_WORKOUTS
        ):
            continue

        reduced_distance = (
            None
            if workout.distance_target_km is None
            else round(workout.distance_target_km * REDUCED_SESSION_FACTOR, 2)
        )
        reduced_duration = (
            None
            if workout.duration_target_min is None
            else round(workout.duration_target_min * REDUCED_SESSION_FACTOR, 1)
        )
        if workout.workout_type in {"hiit", "strength_lower"}:
            recommendations.append(
                RecommendationDraft(
                    workout_id=workout.workout_id,
                    action="skip",
                    proposed_sport_type="rest",
                    proposed_workout_type="rest",
                    proposed_distance_target_km=None,
                    proposed_duration_target_min=None,
                    proposed_intensity_target="rest",
                    proposed_pace_target=None,
                    proposed_description=(
                        "Skip this demanding session and recover; do not add it to another day."
                    ),
                    reasons=reasons,
                    indicators=signals,
                )
            )
        else:
            workout_type = (
                "recovery_run"
                if workout.workout_type in {"tempo", "intervals", "marathon_pace"}
                else "long_run"
            )
            description = (
                "Reduce the session by 20% and keep the effort easy; reassess after recovery."
            )
            recommendations.append(
                RecommendationDraft(
                    workout_id=workout.workout_id,
                    action="modify",
                    proposed_sport_type=workout.sport_type,
                    proposed_workout_type=workout_type,
                    proposed_distance_target_km=reduced_distance,
                    proposed_duration_target_min=reduced_duration,
                    proposed_intensity_target="easy",
                    proposed_pace_target=None,
                    proposed_description=description,
                    reasons=reasons,
                    indicators=signals,
                )
            )
    return tuple(recommendations)
