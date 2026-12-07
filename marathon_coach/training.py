from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from typing import Sequence

from .workouts import build_run_steps, main_pace, training_paces

MARATHON_DISTANCE_KM = 42.195
MAX_LONG_RUN_KM = 32.0
LONG_RUN_BUILD_KM = 1.5
MAX_LONG_RUN_WEEKLY_FRACTION = 0.55
MAX_WEEKLY_BUILD_FRACTION = 0.05
RECOVERY_WEEK_FACTOR = 0.85
TAPER_FACTORS = (0.65, 0.45)
LONG_RUN_TAPER_FACTORS = (0.65, 0.4)


@dataclass(frozen=True)
class TrainingPreferences:
    running_days: tuple[int, ...]
    long_run_day: int
    quality_day: int | None
    lower_strength_days: tuple[int, ...] = ()
    upper_strength_days: tuple[int, ...] = ()
    hiit_days: tuple[int, ...] = ()
    swim_days: tuple[int, ...] = ()


@dataclass(frozen=True)
class PlannedWorkout:
    scheduled_date: date
    phase: str
    sport_type: str
    workout_type: str
    duration_target_min: float | None
    distance_target_km: float | None
    intensity_target: str
    pace_target: str | None
    description: str
    workout_id: str | None = None
    status: str = "planned"
    steps: tuple[dict, ...] = ()


@dataclass(frozen=True)
class TrainingPlanDraft:
    race_name: str
    race_date: date
    target_time_seconds: int
    start_date: date
    baseline_weekly_km: float
    baseline_longest_run_km: float
    baseline_source: str
    preferences: TrainingPreferences
    workouts: tuple[PlannedWorkout, ...]


@dataclass(frozen=True)
class PlanGenerationResult:
    plan_id: str
    workout_count: int
    baseline_weekly_km: float
    baseline_longest_run_km: float
    baseline_source: str


@dataclass(frozen=True)
class StoredTrainingPlan:
    plan_id: str
    race_name: str
    race_date: date
    target_time_seconds: int
    start_date: date
    baseline_weekly_km: float
    baseline_longest_run_km: float
    baseline_source: str
    workouts: tuple[PlannedWorkout, ...]


@dataclass(frozen=True)
class WorkoutTemplate:
    sport_type: str
    workout_type: str
    intensity: str
    duration_min: float | None
    description: str


WORKOUT_LIBRARY: dict[str, WorkoutTemplate] = {
    "easy_run": WorkoutTemplate(
        "running", "easy_run", "easy", None, "Comfortable aerobic effort; keep the pace controlled."
    ),
    "recovery_run": WorkoutTemplate(
        "running", "recovery_run", "easy", None, "Very easy effort; shorten or skip if recovery is poor."
    ),
    "long_run": WorkoutTemplate(
        "running", "long_run", "easy", None, "Relaxed endurance effort; do not add missed distance."
    ),
    "progression": WorkoutTemplate(
        "running", "progression", "easy to moderate", None,
        "Start easy and finish only moderately; avoid an all-out effort.",
    ),
    "tempo": WorkoutTemplate(
        "running", "tempo", "moderate to hard", None,
        "Controlled threshold-style effort with an easy warm-up and cool-down.",
    ),
    "intervals": WorkoutTemplate(
        "running", "intervals", "hard but controlled", None,
        "Controlled repetitions with easy recoveries; stop if pain develops.",
    ),
    "marathon_pace": WorkoutTemplate(
        "running", "marathon_pace", "goal marathon pace", None,
        "Use the goal pace only for a controlled segment; run the remainder easily.",
    ),
    "strength_lower": WorkoutTemplate(
        "strength", "strength_lower", "moderate", 45,
        "Lower-body strength; leave repetitions in reserve and avoid training to failure.",
    ),
    "strength_upper": WorkoutTemplate(
        "strength", "strength_upper", "moderate", 40,
        "Upper-body strength; keep the session controlled.",
    ),
    "hiit": WorkoutTemplate(
        "hiit", "hiit", "hard but controlled", 30,
        "Keep impact and effort appropriate to recovery; do not add extra intervals.",
    ),
    "swimming": WorkoutTemplate(
        "swimming", "swimming", "easy to moderate", 45,
        "Relaxed cross-training; this should not compromise key running sessions.",
    ),
    "rest": WorkoutTemplate(
        "rest", "rest", "rest", None, "Rest day; no compensatory training."
    ),
}


def validate_training_preferences(preferences: TrainingPreferences) -> None:
    def validate_days(name: str, days: Sequence[int], allow_empty: bool = True) -> None:
        if not allow_empty and not days:
            raise ValueError(f"{name} must include at least one day")
        if len(set(days)) != len(days):
            raise ValueError(f"{name} cannot contain duplicate days")
        if any(isinstance(day, bool) or not isinstance(day, int) or not 0 <= day <= 6 for day in days):
            raise ValueError(f"{name} values must be weekdays from 0 (Monday) to 6 (Sunday)")

    validate_days("running_days", preferences.running_days, allow_empty=False)
    if not 2 <= len(preferences.running_days) <= 6:
        raise ValueError("A marathon plan requires 2 to 6 running days per week")
    validate_days("lower_strength_days", preferences.lower_strength_days)
    validate_days("upper_strength_days", preferences.upper_strength_days)
    validate_days("hiit_days", preferences.hiit_days)
    validate_days("swim_days", preferences.swim_days)
    validate_days("long_run_day", (preferences.long_run_day,), allow_empty=False)
    if preferences.quality_day is not None:
        validate_days("quality_day", (preferences.quality_day,), allow_empty=False)

    session_tags: dict[int, list[str]] = {day: [] for day in range(7)}
    for day in preferences.running_days:
        session_tags[day].append("running")
    for day in preferences.lower_strength_days:
        session_tags[day].append("lower_strength")
    for day in preferences.upper_strength_days:
        session_tags[day].append("upper_strength")
    for day in preferences.hiit_days:
        session_tags[day].append("hiit")
    for day in preferences.swim_days:
        session_tags[day].append("swimming")

    occupied_days = [day for day, tags in session_tags.items() if tags]
    if len(occupied_days) > 6:
        raise ValueError("Keep at least one full rest day each week")
    if preferences.long_run_day not in preferences.running_days:
        raise ValueError("long_run_day must be one of running_days")
    if preferences.quality_day is not None and preferences.quality_day not in preferences.running_days:
        raise ValueError("quality_day must be one of running_days")

    demanding_days = [preferences.long_run_day]
    if preferences.quality_day is not None:
        demanding_days.append(preferences.quality_day)
    demanding_days.extend(preferences.lower_strength_days)
    demanding_days.extend(preferences.hiit_days)
    if len(set(demanding_days)) != len(demanding_days):
        raise ValueError("Demanding sessions must be on different days")
    for index, first in enumerate(demanding_days):
        for second in demanding_days[index + 1 :]:
            distance = min((first - second) % 7, (second - first) % 7)
            if distance == 1:
                raise ValueError(
                    "Avoid back-to-back demanding days for long runs, quality runs, "
                    "lower-body strength, and HIIT"
                )

    hard_run_days = {preferences.long_run_day}
    if preferences.quality_day is not None:
        hard_run_days.add(preferences.quality_day)
    for day, tags in session_tags.items():
        if "lower_strength" in tags and len(tags) > 1:
            raise ValueError("Schedule lower-body strength on its own day")
        if "hiit" in tags and len(tags) > 1:
            raise ValueError("Schedule HIIT on its own day")
        if "running" in tags and day in hard_run_days and len(tags) > 1:
            raise ValueError("Do not stack another sport on a long-run or quality-run day")
        if len(tags) > 2:
            raise ValueError("At most two sessions may be scheduled on one day")
        if len(tags) == 2 and "running" not in tags and set(tags) != {"upper_strength", "swimming"}:
            raise ValueError(
                "The only supported same-day cross-training combination is upper-body "
                "strength and swimming"
            )


def _phase_for_remaining_weeks(remaining_weeks: int) -> str:
    if remaining_weeks <= 2:
        return "taper"
    if remaining_weeks <= 4:
        return "peak"
    if remaining_weeks <= 9:
        return "marathon_specific"
    if remaining_weeks <= 13:
        return "development"
    return "base"


def _goal_pace(target_time_seconds: int) -> str:
    seconds_per_km = target_time_seconds / MARATHON_DISTANCE_KM
    minutes, seconds = divmod(round(seconds_per_km), 60)
    return f"{minutes}:{seconds:02d}/km"


def _quality_workout(phase: str, week_index: int, taper_index: int) -> str:
    if phase == "base":
        return "progression"
    if phase == "development":
        return "tempo" if week_index % 2 == 0 else "intervals"
    if phase == "marathon_specific":
        return "tempo" if week_index % 2 == 0 else "marathon_pace"
    if phase == "peak":
        return "marathon_pace"
    if taper_index == 0:
        return "marathon_pace"
    return "recovery_run"


def build_training_plan(
    race_name: str,
    race_date: date,
    target_time_seconds: int,
    start_date: date,
    baseline_weekly_km: float,
    baseline_longest_run_km: float,
    baseline_source: str,
    preferences: TrainingPreferences,
    fitness_10k_pace_seconds: float | None = None,
) -> TrainingPlanDraft:
    validate_training_preferences(preferences)
    if not isinstance(race_date, date):
        raise ValueError("race_date must be a date")
    if not isinstance(start_date, date) or start_date.weekday() != 0:
        raise ValueError("Plan start date must be a Monday")
    if (race_date - start_date).days < 56:
        raise ValueError("Start the plan at least 8 weeks before race day")
    if not race_name.strip():
        raise ValueError("race_name is required")
    if (
        isinstance(target_time_seconds, bool)
        or not isinstance(target_time_seconds, int)
        or target_time_seconds <= 0
    ):
        raise ValueError("target_time_seconds must be a positive integer")
    for name, value in (
        ("baseline_weekly_km", baseline_weekly_km),
        ("baseline_longest_run_km", baseline_longest_run_km),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a positive, finite number")
    if baseline_longest_run_km >= baseline_weekly_km:
        raise ValueError("Starting weekly distance must exceed the current longest run")

    plan_weeks = (race_date - start_date).days // 7 + 1
    phases = [
        _phase_for_remaining_weeks(plan_weeks - week_index)
        for week_index in range(plan_weeks)
    ]
    weekly_targets: list[float] = []
    long_run_targets: list[float] = []
    cutback_weeks: list[bool] = []
    taper_index = 0
    # Cutback weeks reduce the volume but do not feed back into the build progression.
    build_weekly = baseline_weekly_km
    build_long_run = baseline_longest_run_km
    peak_long_run_target = baseline_longest_run_km

    for week_index, phase in enumerate(phases):
        cutback = phase != "taper" and (week_index + 1) % 4 == 0
        if phase == "taper":
            weekly_target = build_weekly * TAPER_FACTORS[min(taper_index, len(TAPER_FACTORS) - 1)]
            long_run_target = peak_long_run_target * LONG_RUN_TAPER_FACTORS[
                min(taper_index, len(LONG_RUN_TAPER_FACTORS) - 1)
            ]
            taper_index += 1
        elif cutback:
            weekly_target = build_weekly * RECOVERY_WEEK_FACTOR
            long_run_target = peak_long_run_target * RECOVERY_WEEK_FACTOR
        else:
            build_weekly *= 1 + MAX_WEEKLY_BUILD_FRACTION
            build_long_run = min(build_long_run + LONG_RUN_BUILD_KM, MAX_LONG_RUN_KM)
            weekly_target = build_weekly
            long_run_target = min(
                build_long_run,
                max(MAX_LONG_RUN_WEEKLY_FRACTION * weekly_target, baseline_longest_run_km),
                weekly_target,
            )
            peak_long_run_target = long_run_target
        weekly_targets.append(weekly_target)
        long_run_targets.append(long_run_target)
        cutback_weeks.append(cutback)

    workouts: list[PlannedWorkout] = []
    target_pace = _goal_pace(target_time_seconds)
    paces = training_paces(target_time_seconds / MARATHON_DISTANCE_KM, fitness_10k_pace_seconds)
    for week_index, phase in enumerate(phases):
        week_start = start_date + timedelta(weeks=week_index)
        weekly_target = weekly_targets[week_index]
        long_run_target = long_run_targets[week_index]
        taper_week_index = max(0, week_index - (plan_weeks - 2))
        run_days = sorted(preferences.running_days)
        easy_days = [day for day in run_days if day != preferences.long_run_day]
        has_quality = preferences.quality_day is not None
        easy_days = [day for day in easy_days if day != preferences.quality_day]
        remaining_km = max(0.0, weekly_target - long_run_target)
        if has_quality:
            quality_km = remaining_km * (0.4 if easy_days else 1.0)
            easy_km = (
                (remaining_km - quality_km) / len(easy_days)
                if easy_days
                else 0.0
            )
        else:
            quality_km = 0.0
            easy_km = remaining_km / len(easy_days) if easy_days else 0.0

        day_workouts: dict[int, list[PlannedWorkout]] = {}
        for day in run_days:
            scheduled = week_start + timedelta(days=day)
            if scheduled >= race_date:
                continue
            if day == preferences.long_run_day:
                if phase == "base":
                    description = "Easy aerobic long run; focus on relaxed consistency."
                elif phase == "development":
                    description = "Easy long run; only progress within the scheduled distance."
                elif phase == "marathon_specific":
                    description = "Long run with a controlled goal-pace segment if well tolerated."
                elif phase == "peak":
                    description = "Race-specific long run; keep goal-pace work controlled."
                else:
                    description = "Reduced taper long run at relaxed effort; no make-up mileage."
                template = WORKOUT_LIBRARY["long_run"]
                distance = long_run_target
            elif day == preferences.quality_day:
                template_name = _quality_workout(phase, week_index, taper_week_index)
                template = WORKOUT_LIBRARY[template_name]
                description = template.description
                distance = quality_km
            else:
                template_name = (
                    "recovery_run"
                    if (day - preferences.long_run_day) % 7 == 1
                    else "easy_run"
                )
                template = WORKOUT_LIBRARY[template_name]
                description = template.description
                distance = easy_km
            pace = main_pace(template.workout_type, paces)
            steps = build_run_steps(
                template.workout_type, distance, paces, phase, cutback_weeks[week_index]
            )
            day_workouts.setdefault(day, []).append(PlannedWorkout(
                scheduled_date=scheduled,
                phase=phase,
                sport_type=template.sport_type,
                workout_type=template.workout_type,
                duration_target_min=template.duration_min,
                distance_target_km=distance,
                intensity_target=template.intensity,
                pace_target=pace,
                description=description,
                steps=tuple(steps),
            ))

        for day in preferences.lower_strength_days:
            scheduled = week_start + timedelta(days=day)
            race_week = week_index == plan_weeks - 1
            if scheduled < race_date and not (phase == "taper" and race_week):
                template = WORKOUT_LIBRARY["strength_lower"]
                taper_week = phase == "taper"
                day_workouts.setdefault(day, []).append(PlannedWorkout(
                    scheduled_date=scheduled,
                    phase=phase,
                    sport_type=template.sport_type,
                    workout_type=template.workout_type,
                    duration_target_min=30 if taper_week else template.duration_min,
                    distance_target_km=None,
                    intensity_target="light" if taper_week else template.intensity,
                    pace_target=None,
                    description=(
                        "Light lower-body strength; avoid soreness before race day."
                        if taper_week
                        else template.description
                    ),
                ))

        for day in preferences.upper_strength_days:
            scheduled = week_start + timedelta(days=day)
            if scheduled < race_date:
                template = WORKOUT_LIBRARY["strength_upper"]
                day_workouts.setdefault(day, []).append(PlannedWorkout(
                    scheduled_date=scheduled,
                    phase=phase,
                    sport_type=template.sport_type,
                    workout_type=template.workout_type,
                    duration_target_min=30 if phase == "taper" else template.duration_min,
                    distance_target_km=None,
                    intensity_target="light" if phase == "taper" else template.intensity,
                    pace_target=None,
                    description=(
                        "Light upper-body strength; keep the session brief."
                        if phase == "taper"
                        else template.description
                    ),
                ))

        for day in preferences.hiit_days:
            scheduled = week_start + timedelta(days=day)
            if scheduled < race_date and phase != "taper":
                template = WORKOUT_LIBRARY["hiit"]
                day_workouts.setdefault(day, []).append(PlannedWorkout(
                    scheduled_date=scheduled,
                    phase=phase,
                    sport_type=template.sport_type,
                    workout_type=template.workout_type,
                    duration_target_min=template.duration_min,
                    distance_target_km=None,
                    intensity_target=template.intensity,
                    pace_target=None,
                    description=template.description,
                ))

        for day in preferences.swim_days:
            scheduled = week_start + timedelta(days=day)
            if scheduled < race_date:
                template = WORKOUT_LIBRARY["swimming"]
                day_workouts.setdefault(day, []).append(PlannedWorkout(
                    scheduled_date=scheduled,
                    phase=phase,
                    sport_type=template.sport_type,
                    workout_type=template.workout_type,
                    duration_target_min=30 if phase == "taper" else template.duration_min,
                    distance_target_km=None,
                    intensity_target="easy" if phase == "taper" else template.intensity,
                    pace_target=None,
                    description=template.description,
                ))

        for day in range(7):
            scheduled = week_start + timedelta(days=day)
            if scheduled >= race_date:
                continue
            day_items = day_workouts.get(day)
            if day_items is None:
                day_items = [
                    PlannedWorkout(
                        scheduled_date=scheduled,
                        phase=phase,
                        sport_type="rest",
                        workout_type="rest",
                        duration_target_min=None,
                        distance_target_km=None,
                        intensity_target="rest",
                        pace_target=None,
                        description=WORKOUT_LIBRARY["rest"].description,
                    )
                ]
            workouts.extend(day_items)

    workouts.append(
        PlannedWorkout(
            scheduled_date=race_date,
            phase="taper",
            sport_type="running",
            workout_type="race",
            duration_target_min=target_time_seconds / 60,
            distance_target_km=MARATHON_DISTANCE_KM,
            intensity_target="race",
            pace_target=target_pace,
            description=f"Target marathon: {race_name}.",
        )
    )
    workouts.sort(key=lambda workout: workout.scheduled_date)
    return TrainingPlanDraft(
        race_name=race_name,
        race_date=race_date,
        target_time_seconds=target_time_seconds,
        start_date=start_date,
        baseline_weekly_km=baseline_weekly_km,
        baseline_longest_run_km=baseline_longest_run_km,
        baseline_source=baseline_source,
        preferences=preferences,
        workouts=tuple(workouts),
    )
