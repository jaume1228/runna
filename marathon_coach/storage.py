import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from .load import (
    calculate_session_rpe_load,
    calculate_hrr_load,
    validate_heart_rate_profile,
    validate_session_rpe,
)
from .models import Activity
from .adaptive import (
    AdaptiveEvaluation,
    RecommendationResolution,
    RecommendationSummary,
    WorkoutMatchSummary,
    assess_completion,
    build_recommendations,
)
from .performance import MarathonAssessment, build_marathon_assessment, calculate_riegel_time
from .recovery import MUSCLE_GROUPS, RecoveryReport, build_recovery_report
from .training import (
    PlanGenerationResult,
    PlannedWorkout,
    StoredTrainingPlan,
    TrainingPreferences,
    build_training_plan,
)


@dataclass(frozen=True)
class InsertResult:
    activity_id: str
    created: bool


@dataclass(frozen=True)
class RaceResultInsertResult:
    result_id: str
    created: bool


@dataclass(frozen=True)
class ImportResult:
    activity_ids: tuple[str, ...]
    imported_count: int
    duplicate_count: int


@dataclass(frozen=True)
class SportSummary:
    sport_type: str
    session_count: int
    duration_seconds: int
    distance_m: float | None
    distance_missing_count: int
    average_pace_seconds_per_km: float | None
    pace_session_count: int
    average_hr: float | None
    hr_session_count: int
    rpe_session_count: int
    session_rpe_load_au: float | None
    hrr_load_au: float | None
    hrr_load_session_count: int
    unscored_hr_session_count: int


@dataclass(frozen=True)
class WeeklySummary:
    week_start: date
    sports: tuple[SportSummary, ...]
    session_count: int
    duration_seconds: int
    rpe_session_count: int
    session_rpe_load_au: float | None
    hrr_load_au: float | None
    hrr_load_session_count: int
    heart_rate_profile_configured: bool


@dataclass(frozen=True)
class ActivityRecord:
    activity_id: str
    start_time: datetime
    sport_type: str
    duration_seconds: int
    distance_m: float | None
    avg_hr: float | None
    session_rpe: float | None
    strength_type: str | None
    notes: str | None


@dataclass(frozen=True)
class RecoveryObservationRecord:
    observation_date: date
    hrv: float | None
    hrv_type: str | None
    hrv_source: str | None
    resting_hr: float | None
    resting_hr_source: str | None
    sleep_duration_min: int | None
    sleep_duration_source: str | None
    sleep_quality: float | None
    sleep_quality_source: str | None
    subjective_fatigue: float | None
    soreness: float | None


@dataclass(frozen=True)
class MarathonGoalSettings:
    race_name: str
    race_date: date
    target_time_seconds: int


@dataclass(frozen=True)
class TrainingPlanOption:
    plan_id: str
    race_name: str
    race_date: date
    start_date: date
    target_time_seconds: int


class ActivityStore:
    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS raw_imports (
                    sha256 TEXT PRIMARY KEY,
                    file_name TEXT NOT NULL,
                    content BLOB NOT NULL,
                    imported_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS activities (
                    activity_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL CHECK (source IN ('fit', 'manual')),
                    source_id TEXT NOT NULL,
                    raw_import_sha256 TEXT REFERENCES raw_imports(sha256),
                    sport_type TEXT NOT NULL CHECK (
                        sport_type IN ('running', 'swimming', 'cycling', 'hiit', 'strength', 'other')
                    ),
                    start_time TEXT NOT NULL,
                    duration_seconds INTEGER NOT NULL CHECK (duration_seconds > 0),
                    distance_m REAL,
                    elevation_gain_m REAL,
                    avg_hr REAL,
                    max_hr REAL,
                    avg_power REAL,
                    session_rpe REAL CHECK (session_rpe IS NULL OR session_rpe BETWEEN 1 AND 10),
                    notes TEXT,
                    strength_type TEXT CHECK (
                        strength_type IS NULL OR strength_type IN ('upper_body', 'lower_body', 'full_body')
                    ),
                    created_at TEXT NOT NULL,
                    UNIQUE (source, source_id),
                    CHECK (
                        (sport_type = 'strength' AND strength_type IS NOT NULL)
                        OR (sport_type != 'strength' AND strength_type IS NULL)
                    ),
                    CHECK (
                        (source = 'fit' AND raw_import_sha256 IS NOT NULL)
                        OR (source = 'manual' AND raw_import_sha256 IS NULL)
                    )
                );

                CREATE INDEX IF NOT EXISTS idx_activities_start_time
                    ON activities(start_time);
                CREATE INDEX IF NOT EXISTS idx_activities_sport_start
                    ON activities(sport_type, start_time);

                CREATE TABLE IF NOT EXISTS activity_external_ids (
                    provider TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    activity_id TEXT NOT NULL REFERENCES activities(activity_id)
                        ON DELETE CASCADE,
                    PRIMARY KEY (provider, external_id)
                );

                CREATE TABLE IF NOT EXISTS athlete_profile (
                    profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1),
                    resting_hr REAL NOT NULL CHECK (resting_hr > 0),
                    max_hr REAL NOT NULL CHECK (max_hr > resting_hr),
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_recovery (
                    observation_date TEXT PRIMARY KEY,
                    hrv REAL CHECK (hrv IS NULL OR hrv > 0),
                    hrv_type TEXT,
                    hrv_source TEXT,
                    resting_hr REAL CHECK (resting_hr IS NULL OR resting_hr > 0),
                    resting_hr_source TEXT,
                    sleep_duration_min INTEGER CHECK (
                        sleep_duration_min IS NULL OR sleep_duration_min > 0
                    ),
                    sleep_duration_source TEXT,
                    sleep_quality REAL CHECK (
                        sleep_quality IS NULL OR sleep_quality BETWEEN 1 AND 10
                    ),
                    sleep_quality_source TEXT,
                    subjective_fatigue REAL CHECK (
                        subjective_fatigue IS NULL OR subjective_fatigue BETWEEN 1 AND 10
                    ),
                    soreness REAL CHECK (soreness IS NULL OR soreness BETWEEN 1 AND 10),
                    CHECK (
                        (hrv IS NULL AND hrv_type IS NULL AND hrv_source IS NULL)
                        OR (hrv IS NOT NULL AND hrv_type IS NOT NULL AND hrv_source IS NOT NULL)
                    ),
                    CHECK (
                        (resting_hr IS NULL AND resting_hr_source IS NULL)
                        OR (resting_hr IS NOT NULL AND resting_hr_source IS NOT NULL)
                    ),
                    CHECK (
                        (sleep_duration_min IS NULL AND sleep_duration_source IS NULL)
                        OR (sleep_duration_min IS NOT NULL AND sleep_duration_source IS NOT NULL)
                    ),
                    CHECK (
                        (sleep_quality IS NULL AND sleep_quality_source IS NULL)
                        OR (sleep_quality IS NOT NULL AND sleep_quality_source IS NOT NULL)
                    ),
                    CHECK (
                        hrv IS NOT NULL OR resting_hr IS NOT NULL
                        OR sleep_duration_min IS NOT NULL OR sleep_quality IS NOT NULL
                        OR subjective_fatigue IS NOT NULL OR soreness IS NOT NULL
                    )
                );

                CREATE TABLE IF NOT EXISTS strength_exercises (
                    exercise_id TEXT PRIMARY KEY,
                    activity_id TEXT NOT NULL REFERENCES activities(activity_id) ON DELETE CASCADE,
                    exercise_name TEXT NOT NULL,
                    sets INTEGER NOT NULL CHECK (sets > 0),
                    reps INTEGER NOT NULL CHECK (reps > 0),
                    weight_kg REAL CHECK (weight_kg IS NULL OR weight_kg > 0),
                    exercise_rpe REAL NOT NULL CHECK (exercise_rpe BETWEEN 1 AND 10),
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_strength_exercises_activity
                    ON strength_exercises(activity_id);

                CREATE TABLE IF NOT EXISTS strength_exercise_groups (
                    exercise_id TEXT NOT NULL REFERENCES strength_exercises(exercise_id)
                        ON DELETE CASCADE,
                    muscle_group TEXT NOT NULL CHECK (
                        muscle_group IN (
                            'quadriceps', 'hamstrings', 'glutes', 'calves', 'core', 'upper_body'
                        )
                    ),
                    contribution_weight REAL NOT NULL CHECK (
                        contribution_weight > 0 AND contribution_weight <= 1
                    ),
                    PRIMARY KEY (exercise_id, muscle_group)
                );

                CREATE TABLE IF NOT EXISTS marathon_goal (
                    goal_id INTEGER PRIMARY KEY CHECK (goal_id = 1),
                    race_name TEXT NOT NULL,
                    race_date TEXT NOT NULL,
                    target_time_seconds INTEGER NOT NULL CHECK (target_time_seconds > 0),
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS race_results (
                    result_id TEXT PRIMARY KEY,
                    result_date TEXT NOT NULL,
                    event_name TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK (event_type IN ('race', 'time_trial')),
                    distance_m INTEGER NOT NULL CHECK (distance_m > 0),
                    duration_seconds INTEGER NOT NULL CHECK (duration_seconds > 0),
                    created_at TEXT NOT NULL,
                    UNIQUE (result_date, distance_m, duration_seconds, event_name, event_type)
                );

                CREATE TABLE IF NOT EXISTS training_plans (
                    plan_id TEXT PRIMARY KEY,
                    race_name TEXT NOT NULL,
                    race_date TEXT NOT NULL,
                    target_time_seconds INTEGER NOT NULL CHECK (target_time_seconds > 0),
                    start_date TEXT NOT NULL,
                    baseline_weekly_km REAL NOT NULL CHECK (baseline_weekly_km > 0),
                    baseline_longest_run_km REAL NOT NULL CHECK (baseline_longest_run_km > 0),
                    baseline_source TEXT NOT NULL CHECK (baseline_source IN ('history', 'manual')),
                    preferences_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS planned_workouts (
                    workout_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL REFERENCES training_plans(plan_id) ON DELETE CASCADE,
                    scheduled_date TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    sport_type TEXT NOT NULL,
                    workout_type TEXT NOT NULL,
                    duration_target_min REAL,
                    distance_target_km REAL,
                    intensity_target TEXT NOT NULL,
                    pace_target TEXT,
                    description TEXT NOT NULL,
                    steps_json TEXT,
                    status TEXT NOT NULL CHECK (
                        status IN ('planned', 'completed', 'modified', 'skipped')
                    ),
                    UNIQUE (plan_id, scheduled_date, sport_type, workout_type)
                );

                CREATE INDEX IF NOT EXISTS idx_planned_workouts_date
                    ON planned_workouts(scheduled_date);

                CREATE TABLE IF NOT EXISTS workout_feedback (
                    feedback_id TEXT PRIMARY KEY,
                    workout_id TEXT NOT NULL UNIQUE REFERENCES planned_workouts(workout_id),
                    activity_id TEXT NOT NULL UNIQUE REFERENCES activities(activity_id),
                    match_method TEXT NOT NULL,
                    matched_at TEXT NOT NULL,
                    planned_distance_m REAL,
                    actual_distance_m REAL,
                    planned_duration_seconds INTEGER,
                    actual_duration_seconds INTEGER NOT NULL CHECK (actual_duration_seconds > 0),
                    athlete_rpe REAL CHECK (athlete_rpe IS NULL OR athlete_rpe BETWEEN 1 AND 10),
                    completed_as_planned INTEGER CHECK (
                        completed_as_planned IS NULL OR completed_as_planned IN (0, 1)
                    ),
                    feedback_notes TEXT
                );

                CREATE TABLE IF NOT EXISTS recommendations (
                    recommendation_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL REFERENCES training_plans(plan_id),
                    workout_id TEXT NOT NULL REFERENCES planned_workouts(workout_id),
                    action TEXT NOT NULL CHECK (action IN ('modify', 'skip')),
                    original_sport_type TEXT NOT NULL,
                    original_workout_type TEXT NOT NULL,
                    original_distance_target_km REAL,
                    original_duration_target_min REAL,
                    original_intensity_target TEXT NOT NULL,
                    original_pace_target TEXT,
                    original_description TEXT NOT NULL,
                    proposed_sport_type TEXT NOT NULL,
                    proposed_workout_type TEXT NOT NULL,
                    proposed_distance_target_km REAL,
                    proposed_duration_target_min REAL,
                    proposed_intensity_target TEXT NOT NULL,
                    proposed_pace_target TEXT,
                    proposed_description TEXT NOT NULL,
                    reasons_json TEXT NOT NULL,
                    indicators_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected')),
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_one_pending_recommendation_per_workout
                    ON recommendations(workout_id) WHERE status = 'pending';
                """
            )
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(planned_workouts)")}
            if "steps_json" not in columns:
                connection.execute("ALTER TABLE planned_workouts ADD COLUMN steps_json TEXT")

    def set_heart_rate_profile(self, max_hr: float, resting_hr: float) -> None:
        validate_heart_rate_profile(resting_hr, max_hr)
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO athlete_profile (profile_id, resting_hr, max_hr, updated_at)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    resting_hr = excluded.resting_hr,
                    max_hr = excluded.max_hr,
                    updated_at = excluded.updated_at
                """,
                (resting_hr, max_hr, datetime.now(timezone.utc).isoformat()),
            )

    def get_heart_rate_profile(self) -> tuple[float, float] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT resting_hr, max_hr FROM athlete_profile WHERE profile_id = 1"
            ).fetchone()
        if row is None:
            return None
        return row["resting_hr"], row["max_hr"]

    def get_marathon_goal(self) -> MarathonGoalSettings | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT race_name, race_date, target_time_seconds
                FROM marathon_goal WHERE goal_id = 1
                """
            ).fetchone()
        if row is None:
            return None
        return MarathonGoalSettings(
            race_name=row["race_name"],
            race_date=date.fromisoformat(row["race_date"]),
            target_time_seconds=row["target_time_seconds"],
        )

    def list_training_plans(self) -> tuple[TrainingPlanOption, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT plan_id, race_name, race_date, start_date, target_time_seconds
                FROM training_plans
                ORDER BY created_at DESC
                """
            ).fetchall()
        return tuple(
            TrainingPlanOption(
                plan_id=row["plan_id"],
                race_name=row["race_name"],
                race_date=date.fromisoformat(row["race_date"]),
                start_date=date.fromisoformat(row["start_date"]),
                target_time_seconds=row["target_time_seconds"],
            )
            for row in rows
        )

    def list_activities(
        self,
        start_date: date,
        end_date: date,
    ) -> tuple[ActivityRecord, ...]:
        if (
            not isinstance(start_date, date)
            or isinstance(start_date, datetime)
            or not isinstance(end_date, date)
            or isinstance(end_date, datetime)
        ):
            raise ValueError("Activity date range must use dates")
        if start_date > end_date:
            raise ValueError("start_date must be on or before end_date")
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT activity_id, start_time, sport_type, duration_seconds, distance_m,
                    avg_hr, session_rpe, strength_type, notes
                FROM activities
                WHERE substr(start_time, 1, 10) >= ? AND substr(start_time, 1, 10) <= ?
                ORDER BY start_time DESC
                """,
                (start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
        return tuple(
            ActivityRecord(
                activity_id=row["activity_id"],
                start_time=datetime.fromisoformat(row["start_time"]),
                sport_type=row["sport_type"],
                duration_seconds=row["duration_seconds"],
                distance_m=row["distance_m"],
                avg_hr=row["avg_hr"],
                session_rpe=row["session_rpe"],
                strength_type=row["strength_type"],
                notes=row["notes"],
            )
            for row in rows
        )

    def list_recovery_observations(
        self,
        start_date: date,
        end_date: date,
    ) -> tuple[RecoveryObservationRecord, ...]:
        if (
            not isinstance(start_date, date)
            or isinstance(start_date, datetime)
            or not isinstance(end_date, date)
            or isinstance(end_date, datetime)
        ):
            raise ValueError("Recovery date range must use dates")
        if start_date > end_date:
            raise ValueError("start_date must be on or before end_date")
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM daily_recovery
                WHERE observation_date >= ? AND observation_date <= ?
                ORDER BY observation_date
                """,
                (start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
        return tuple(
            RecoveryObservationRecord(
                observation_date=date.fromisoformat(row["observation_date"]),
                hrv=row["hrv"],
                hrv_type=row["hrv_type"],
                hrv_source=row["hrv_source"],
                resting_hr=row["resting_hr"],
                resting_hr_source=row["resting_hr_source"],
                sleep_duration_min=row["sleep_duration_min"],
                sleep_duration_source=row["sleep_duration_source"],
                sleep_quality=row["sleep_quality"],
                sleep_quality_source=row["sleep_quality_source"],
                subjective_fatigue=row["subjective_fatigue"],
                soreness=row["soreness"],
            )
            for row in rows
        )

    def has_external_activity(self, provider: str, external_id: str) -> bool:
        if not provider.strip() or not external_id.strip():
            raise ValueError("provider and external_id are required")
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM activity_external_ids
                WHERE provider = ? AND external_id = ?
                """,
                (provider, external_id),
            ).fetchone()
        return row is not None

    def link_external_activity(
        self,
        provider: str,
        external_id: str,
        activity_id: str,
    ) -> None:
        if not provider.strip() or not external_id.strip():
            raise ValueError("provider and external_id are required")
        with self._connection() as connection:
            activity = connection.execute(
                "SELECT 1 FROM activities WHERE activity_id = ?",
                (activity_id,),
            ).fetchone()
            if activity is None:
                raise LookupError(f"Activity not found: {activity_id}")
            cursor = connection.execute(
                """
                INSERT INTO activity_external_ids (provider, external_id, activity_id)
                VALUES (?, ?, ?)
                ON CONFLICT(provider, external_id) DO NOTHING
                """,
                (provider, external_id, activity_id),
            )
            if cursor.rowcount == 0:
                existing = connection.execute(
                    """
                    SELECT activity_id FROM activity_external_ids
                    WHERE provider = ? AND external_id = ?
                    """,
                    (provider, external_id),
                ).fetchone()
                if existing is None or existing["activity_id"] != activity_id:
                    raise ValueError(
                        f"External activity {provider}:{external_id} is already linked elsewhere"
                    )

    def record_recovery(
        self,
        observation_date: date,
        *,
        hrv: float | None = None,
        hrv_type: str | None = None,
        hrv_source: str | None = None,
        resting_hr: float | None = None,
        resting_hr_source: str | None = None,
        sleep_duration_min: int | None = None,
        sleep_duration_source: str | None = None,
        sleep_quality: float | None = None,
        sleep_quality_source: str | None = None,
        subjective_fatigue: float | None = None,
        soreness: float | None = None,
    ) -> None:
        if not isinstance(observation_date, date) or isinstance(observation_date, datetime):
            raise ValueError("observation_date must be a date")
        if hrv is not None:
            self._validate_positive_number(hrv, "hrv")
            hrv_type = self._required_label(hrv_type, "hrv_type")
            hrv_source = self._required_label(hrv_source, "hrv_source")
        elif hrv_type is not None or hrv_source is not None:
            raise ValueError("hrv_type and hrv_source require an hrv value")

        if resting_hr is not None:
            self._validate_positive_number(resting_hr, "resting_hr")
            resting_hr_source = self._required_label(resting_hr_source, "resting_hr_source")
        elif resting_hr_source is not None:
            raise ValueError("resting_hr_source requires a resting_hr value")

        if sleep_duration_min is not None:
            if (
                isinstance(sleep_duration_min, bool)
                or not isinstance(sleep_duration_min, int)
                or sleep_duration_min <= 0
            ):
                raise ValueError("sleep_duration_min must be a positive integer")
        if sleep_quality is not None:
            self._validate_rating(sleep_quality, "sleep_quality")
        if sleep_duration_min is not None:
            sleep_duration_source = self._required_label(
                sleep_duration_source, "sleep_duration_source"
            )
        elif sleep_duration_source is not None:
            raise ValueError("sleep_duration_source requires sleep duration")
        if sleep_quality is not None:
            sleep_quality_source = self._required_label(
                sleep_quality_source, "sleep_quality_source"
            )
        elif sleep_quality_source is not None:
            raise ValueError("sleep_quality_source requires sleep quality")

        if subjective_fatigue is not None:
            self._validate_rating(subjective_fatigue, "subjective_fatigue")
        if soreness is not None:
            self._validate_rating(soreness, "soreness")
        if all(
            value is None
            for value in (hrv, resting_hr, sleep_duration_min, sleep_quality, subjective_fatigue, soreness)
        ):
            raise ValueError("At least one recovery observation is required")

        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO daily_recovery (
                    observation_date, hrv, hrv_type, hrv_source, resting_hr,
                    resting_hr_source, sleep_duration_min, sleep_duration_source,
                    sleep_quality, sleep_quality_source, subjective_fatigue, soreness
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(observation_date) DO UPDATE SET
                    hrv = COALESCE(excluded.hrv, daily_recovery.hrv),
                    hrv_type = COALESCE(excluded.hrv_type, daily_recovery.hrv_type),
                    hrv_source = COALESCE(excluded.hrv_source, daily_recovery.hrv_source),
                    resting_hr = COALESCE(excluded.resting_hr, daily_recovery.resting_hr),
                    resting_hr_source = COALESCE(
                        excluded.resting_hr_source, daily_recovery.resting_hr_source
                    ),
                    sleep_duration_min = COALESCE(
                        excluded.sleep_duration_min, daily_recovery.sleep_duration_min
                    ),
                    sleep_duration_source = COALESCE(
                        excluded.sleep_duration_source, daily_recovery.sleep_duration_source
                    ),
                    sleep_quality = COALESCE(excluded.sleep_quality, daily_recovery.sleep_quality),
                    sleep_quality_source = COALESCE(
                        excluded.sleep_quality_source, daily_recovery.sleep_quality_source
                    ),
                    subjective_fatigue = COALESCE(
                        excluded.subjective_fatigue, daily_recovery.subjective_fatigue
                    ),
                    soreness = COALESCE(excluded.soreness, daily_recovery.soreness)
                """,
                (
                    observation_date.isoformat(),
                    hrv,
                    hrv_type,
                    hrv_source,
                    resting_hr,
                    resting_hr_source,
                    sleep_duration_min,
                    sleep_duration_source,
                    sleep_quality,
                    sleep_quality_source,
                    subjective_fatigue,
                    soreness,
                ),
            )

    def add_strength_exercise(
        self,
        activity_id: str,
        exercise_name: str,
        sets: int,
        reps: int,
        exercise_rpe: float,
        muscle_group_weights: dict[str, float],
        weight_kg: float | None = None,
    ) -> str:
        if not isinstance(exercise_name, str) or not exercise_name.strip():
            raise ValueError("exercise_name is required")
        name = exercise_name.strip()
        if isinstance(sets, bool) or not isinstance(sets, int) or sets <= 0:
            raise ValueError("sets must be a positive integer")
        if isinstance(reps, bool) or not isinstance(reps, int) or reps <= 0:
            raise ValueError("reps must be a positive integer")
        validate_session_rpe(exercise_rpe)
        if weight_kg is not None:
            self._validate_positive_number(weight_kg, "weight_kg")
        if not muscle_group_weights:
            raise ValueError("At least one muscle group and contribution weight is required")
        for muscle_group, contribution_weight in muscle_group_weights.items():
            if muscle_group not in MUSCLE_GROUPS:
                raise ValueError(f"Unsupported muscle group: {muscle_group}")
            if (
                isinstance(contribution_weight, bool)
                or not isinstance(contribution_weight, (int, float))
                or not isfinite(contribution_weight)
                or not 0 < contribution_weight <= 1
            ):
                raise ValueError("Muscle-group contribution weights must be greater than 0 and at most 1")

        exercise_id = str(uuid4())
        with self._connection() as connection:
            activity = connection.execute(
                "SELECT sport_type FROM activities WHERE activity_id = ?",
                (activity_id,),
            ).fetchone()
            if activity is None:
                raise LookupError(f"Activity not found: {activity_id}")
            if activity["sport_type"] != "strength":
                raise ValueError("Exercises can only be attached to a strength activity")
            connection.execute(
                """
                INSERT INTO strength_exercises (
                    exercise_id, activity_id, exercise_name, sets, reps, weight_kg,
                    exercise_rpe, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exercise_id,
                    activity_id,
                    name,
                    sets,
                    reps,
                    weight_kg,
                    exercise_rpe,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            connection.executemany(
                """
                INSERT INTO strength_exercise_groups (
                    exercise_id, muscle_group, contribution_weight
                ) VALUES (?, ?, ?)
                """,
                [
                    (exercise_id, group, weight)
                    for group, weight in muscle_group_weights.items()
                ],
            )
        return exercise_id

    def get_recovery_report(self, assessment_date: date) -> RecoveryReport:
        if not isinstance(assessment_date, date) or isinstance(assessment_date, datetime):
            raise ValueError("assessment_date must be a date")
        window_start = assessment_date - timedelta(days=28)
        with self._connection() as connection:
            current_row = connection.execute(
                "SELECT * FROM daily_recovery WHERE observation_date = ?",
                (assessment_date.isoformat(),),
            ).fetchone()
            history_rows = connection.execute(
                """
                SELECT * FROM daily_recovery
                WHERE observation_date >= ? AND observation_date < ?
                ORDER BY observation_date
                """,
                (window_start.isoformat(), assessment_date.isoformat()),
            ).fetchall()
            activity_rows = connection.execute(
                """
                SELECT activity_id, sport_type, start_time, duration_seconds, distance_m,
                    avg_hr, session_rpe, strength_type
                FROM activities
                WHERE substr(start_time, 1, 10) <= ?
                ORDER BY start_time
                """,
                (assessment_date.isoformat(),),
            ).fetchall()
            exercise_rows = connection.execute(
                """
                SELECT e.exercise_id, e.sets, e.reps, e.exercise_rpe,
                    g.muscle_group, g.contribution_weight, a.start_time
                FROM strength_exercises e
                JOIN strength_exercise_groups g ON g.exercise_id = e.exercise_id
                JOIN activities a ON a.activity_id = e.activity_id
                WHERE substr(a.start_time, 1, 10) <= ?
                ORDER BY a.start_time, e.exercise_id, g.muscle_group
                """,
                (assessment_date.isoformat(),),
            ).fetchall()
            profile_row = connection.execute(
                "SELECT resting_hr, max_hr FROM athlete_profile WHERE profile_id = 1"
            ).fetchone()

        profile = (
            None
            if profile_row is None
            else (profile_row["resting_hr"], profile_row["max_hr"])
        )
        return build_recovery_report(
            assessment_date,
            None if current_row is None else dict(current_row),
            [dict(row) for row in history_rows],
            [dict(row) for row in activity_rows],
            [dict(row) for row in exercise_rows],
            profile,
        )

    def set_marathon_goal(
        self,
        race_name: str,
        race_date: date,
        target_time_seconds: int,
    ) -> None:
        if not isinstance(race_name, str) or not race_name.strip():
            raise ValueError("race_name is required")
        if not isinstance(race_date, date) or isinstance(race_date, datetime):
            raise ValueError("race_date must be a date")
        if (
            isinstance(target_time_seconds, bool)
            or not isinstance(target_time_seconds, int)
            or target_time_seconds <= 0
        ):
            raise ValueError("target_time_seconds must be a positive integer")
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO marathon_goal (goal_id, race_name, race_date, target_time_seconds, updated_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(goal_id) DO UPDATE SET
                    race_name = excluded.race_name,
                    race_date = excluded.race_date,
                    target_time_seconds = excluded.target_time_seconds,
                    updated_at = excluded.updated_at
                """,
                (
                    race_name.strip(),
                    race_date.isoformat(),
                    target_time_seconds,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def add_race_result(
        self,
        result_date: date,
        event_name: str,
        event_type: str,
        distance_m: int,
        duration_seconds: int,
    ) -> RaceResultInsertResult:
        if not isinstance(result_date, date) or isinstance(result_date, datetime):
            raise ValueError("result_date must be a date")
        if not isinstance(event_name, str) or not event_name.strip():
            raise ValueError("event_name is required")
        if event_type not in {"race", "time_trial"}:
            raise ValueError("event_type must be 'race' or 'time_trial'")
        if isinstance(distance_m, bool) or not isinstance(distance_m, int) or distance_m <= 0:
            raise ValueError("distance_m must be a positive integer")
        if (
            isinstance(duration_seconds, bool)
            or not isinstance(duration_seconds, int)
            or duration_seconds <= 0
        ):
            raise ValueError("duration_seconds must be a positive integer")

        result_id = str(uuid4())
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO race_results (
                    result_id, result_date, event_name, event_type,
                    distance_m, duration_seconds, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(result_date, distance_m, duration_seconds, event_name, event_type)
                DO NOTHING
                """,
                (
                    result_id,
                    result_date.isoformat(),
                    event_name.strip(),
                    event_type,
                    distance_m,
                    duration_seconds,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            if cursor.rowcount:
                return RaceResultInsertResult(result_id, True)
            row = connection.execute(
                """
                SELECT result_id FROM race_results
                WHERE result_date = ? AND distance_m = ? AND duration_seconds = ?
                    AND event_name = ? AND event_type = ?
                """,
                (
                    result_date.isoformat(),
                    distance_m,
                    duration_seconds,
                    event_name.strip(),
                    event_type,
                ),
            ).fetchone()
            if row is None:
                raise RuntimeError("Race result insert conflicted but the existing result was not found")
            return RaceResultInsertResult(row["result_id"], False)

    def get_marathon_assessment(self, assessment_date: date) -> MarathonAssessment:
        if not isinstance(assessment_date, date) or isinstance(assessment_date, datetime):
            raise ValueError("assessment_date must be a date")
        current_week_start = assessment_date - timedelta(days=assessment_date.weekday())
        history_start = current_week_start - timedelta(weeks=8)
        with self._connection() as connection:
            goal = connection.execute(
                "SELECT race_name, race_date, target_time_seconds FROM marathon_goal WHERE goal_id = 1"
            ).fetchone()
            results = connection.execute(
                """
                SELECT result_date, event_name, event_type, distance_m, duration_seconds
                FROM race_results
                WHERE result_date <= ?
                ORDER BY result_date DESC, created_at DESC
                """,
                (assessment_date.isoformat(),),
            ).fetchall()
            activities = connection.execute(
                """
                SELECT sport_type, start_time, distance_m
                FROM activities
                WHERE substr(start_time, 1, 10) >= ? AND substr(start_time, 1, 10) <= ?
                ORDER BY start_time
                """,
                (history_start.isoformat(), assessment_date.isoformat()),
            ).fetchall()
        return build_marathon_assessment(
            assessment_date,
            None if goal is None else dict(goal),
            [dict(row) for row in results],
            [dict(row) for row in activities],
        )

    def generate_training_plan(
        self,
        start_date: date,
        preferences: TrainingPreferences,
        starting_weekly_km: float | None = None,
        current_longest_run_km: float | None = None,
    ) -> PlanGenerationResult:
        if start_date < date.today():
            raise ValueError("Plan start date cannot be in the past")
        if (starting_weekly_km is None) != (current_longest_run_km is None):
            raise ValueError(
                "Provide both starting_weekly_km and current_longest_run_km, or neither"
            )
        with self._connection() as connection:
            goal = connection.execute(
                """
                SELECT race_name, race_date, target_time_seconds
                FROM marathon_goal WHERE goal_id = 1
                """
            ).fetchone()
            latest_result = connection.execute(
                """
                SELECT distance_m, duration_seconds FROM race_results
                ORDER BY result_date DESC, created_at DESC LIMIT 1
                """
            ).fetchone()
        if goal is None:
            raise ValueError("Set a marathon goal before generating a training plan")

        if starting_weekly_km is not None and current_longest_run_km is not None:
            baseline_weekly = starting_weekly_km
            baseline_longest = current_longest_run_km
            baseline_source = "manual"
        else:
            endurance = self.get_marathon_assessment(date.today()).endurance
            recent_weeks = endurance.complete_weeks[-4:]
            complete_running_history = (
                len(recent_weeks) == 4
                and all(
                    week.run_count > 0
                    and week.missing_distance_runs == 0
                    and week.distance_m is not None
                    for week in recent_weeks
                )
            )
            if not complete_running_history:
                raise ValueError(
                    "Need four complete recent running weeks to derive plan volume. "
                    "Provide both --starting-weekly-km and --current-longest-run-km "
                    "to use your own baseline."
                )
            baseline_weekly = sum(week.distance_m or 0.0 for week in recent_weeks) / 4 / 1000
            baseline_longest = max(
                week.longest_known_run_m or 0.0 for week in recent_weeks
            ) / 1000
            if baseline_longest <= 0 or baseline_longest >= baseline_weekly:
                raise ValueError(
                    "Recent long-run distance is too high relative to weekly volume "
                    "for automatic baseline selection. Supply both manual baseline values."
                )
            baseline_source = "history"

        fitness_10k_pace = (
            None
            if latest_result is None
            else calculate_riegel_time(
                latest_result["duration_seconds"], latest_result["distance_m"], 10_000
            ) / 10
        )
        draft = build_training_plan(
            race_name=goal["race_name"],
            race_date=date.fromisoformat(goal["race_date"]),
            target_time_seconds=goal["target_time_seconds"],
            start_date=start_date,
            baseline_weekly_km=baseline_weekly,
            baseline_longest_run_km=baseline_longest,
            baseline_source=baseline_source,
            preferences=preferences,
            fitness_10k_pace_seconds=fitness_10k_pace,
        )
        plan_id = str(uuid4())
        preferences_json = json.dumps(
            {
                "running_days": preferences.running_days,
                "long_run_day": preferences.long_run_day,
                "quality_day": preferences.quality_day,
                "lower_strength_days": preferences.lower_strength_days,
                "upper_strength_days": preferences.upper_strength_days,
                "hiit_days": preferences.hiit_days,
                "swim_days": preferences.swim_days,
            },
            sort_keys=True,
        )
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO training_plans (
                    plan_id, race_name, race_date, target_time_seconds, start_date,
                    baseline_weekly_km, baseline_longest_run_km, baseline_source,
                    preferences_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    draft.race_name,
                    draft.race_date.isoformat(),
                    draft.target_time_seconds,
                    draft.start_date.isoformat(),
                    draft.baseline_weekly_km,
                    draft.baseline_longest_run_km,
                    draft.baseline_source,
                    preferences_json,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            connection.executemany(
                """
                INSERT INTO planned_workouts (
                    workout_id, plan_id, scheduled_date, phase, sport_type,
                    workout_type, duration_target_min, distance_target_km,
                    intensity_target, pace_target, description, steps_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned')
                """,
                [
                    (
                        str(uuid4()),
                        plan_id,
                        workout.scheduled_date.isoformat(),
                        workout.phase,
                        workout.sport_type,
                        workout.workout_type,
                        workout.duration_target_min,
                        workout.distance_target_km,
                        workout.intensity_target,
                        workout.pace_target,
                        workout.description,
                        json.dumps(workout.steps) if workout.steps else None,
                    )
                    for workout in draft.workouts
                ],
            )
        return PlanGenerationResult(
            plan_id=plan_id,
            workout_count=len(draft.workouts),
            baseline_weekly_km=draft.baseline_weekly_km,
            baseline_longest_run_km=draft.baseline_longest_run_km,
            baseline_source=draft.baseline_source,
        )

    def get_training_plan(self, plan_id: str) -> StoredTrainingPlan:
        with self._connection() as connection:
            plan = connection.execute(
                "SELECT * FROM training_plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if plan is None:
                raise LookupError(f"Training plan not found: {plan_id}")
            workouts = connection.execute(
                """
                SELECT workout_id, scheduled_date, phase, sport_type, workout_type,
                    duration_target_min, distance_target_km, intensity_target,
                    pace_target, description, status, steps_json
                FROM planned_workouts
                WHERE plan_id = ?
                ORDER BY scheduled_date, sport_type, workout_type
                """,
                (plan_id,),
            ).fetchall()
        return StoredTrainingPlan(
            plan_id=plan["plan_id"],
            race_name=plan["race_name"],
            race_date=date.fromisoformat(plan["race_date"]),
            target_time_seconds=plan["target_time_seconds"],
            start_date=date.fromisoformat(plan["start_date"]),
            baseline_weekly_km=plan["baseline_weekly_km"],
            baseline_longest_run_km=plan["baseline_longest_run_km"],
            baseline_source=plan["baseline_source"],
            workouts=tuple(
                PlannedWorkout(
                    workout_id=row["workout_id"],
                    scheduled_date=date.fromisoformat(row["scheduled_date"]),
                    phase=row["phase"],
                    sport_type=row["sport_type"],
                    workout_type=row["workout_type"],
                    duration_target_min=row["duration_target_min"],
                    distance_target_km=row["distance_target_km"],
                    intensity_target=row["intensity_target"],
                    pace_target=row["pace_target"],
                    description=row["description"],
                    status=row["status"],
                    steps=tuple(json.loads(row["steps_json"] or "[]")),
                )
                for row in workouts
            ),
        )

    def evaluate_training_plan(
        self,
        plan_id: str,
        assessment_date: date,
    ) -> AdaptiveEvaluation:
        if not isinstance(assessment_date, date) or isinstance(assessment_date, datetime):
            raise ValueError("assessment_date must be a date")
        recovery_report = self.get_recovery_report(assessment_date)
        upcoming_end = assessment_date + timedelta(days=3)
        recent_start = assessment_date - timedelta(days=2)
        matched_count = 0
        matched_workouts: list[WorkoutMatchSummary] = []
        ambiguous_count = 0
        unmatched_activity_count = 0

        with self._connection() as connection:
            plan = connection.execute(
                "SELECT plan_id FROM training_plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if plan is None:
                raise LookupError(f"Training plan not found: {plan_id}")

            planned_rows = connection.execute(
                """
                SELECT workout_id, scheduled_date, phase, sport_type, workout_type,
                    duration_target_min, distance_target_km, intensity_target,
                    pace_target, description, status
                FROM planned_workouts p
                WHERE p.plan_id = ? AND p.scheduled_date <= ?
                    AND p.status IN ('planned', 'modified')
                    AND NOT EXISTS (
                        SELECT 1 FROM workout_feedback f WHERE f.workout_id = p.workout_id
                    )
                ORDER BY p.scheduled_date
                """,
                (plan_id, assessment_date.isoformat()),
            ).fetchall()
            activity_rows = connection.execute(
                """
                SELECT a.activity_id, a.start_time, a.sport_type, a.strength_type,
                    a.duration_seconds, a.distance_m, a.session_rpe, a.notes
                FROM activities a
                WHERE substr(a.start_time, 1, 10) <= ?
                    AND NOT EXISTS (
                        SELECT 1 FROM workout_feedback f WHERE f.activity_id = a.activity_id
                    )
                ORDER BY a.start_time
                """,
                (assessment_date.isoformat(),),
            ).fetchall()

            planned_by_key: dict[tuple[str, str], list[sqlite3.Row]] = {}
            for workout in planned_rows:
                key = (workout["scheduled_date"], workout["sport_type"])
                planned_by_key.setdefault(key, []).append(workout)
            activities_by_key: dict[tuple[str, str], list[sqlite3.Row]] = {}
            for activity in activity_rows:
                key = (str(activity["start_time"])[:10], activity["sport_type"])
                activities_by_key.setdefault(key, []).append(activity)

            for key, actuals in activities_by_key.items():
                candidates = planned_by_key.get(key, [])
                if len(actuals) != 1 or len(candidates) != 1:
                    if candidates:
                        ambiguous_count += 1
                    unmatched_activity_count += len(actuals)
                    continue

                workout = candidates[0]
                activity = actuals[0]
                planned_distance_m = (
                    None
                    if workout["distance_target_km"] is None
                    else workout["distance_target_km"] * 1000
                )
                planned_duration_seconds = (
                    None
                    if workout["duration_target_min"] is None
                    else round(workout["duration_target_min"] * 60)
                )
                completed_as_planned = assess_completion(
                    planned_distance_m,
                    planned_duration_seconds,
                    activity["distance_m"],
                    activity["duration_seconds"],
                )
                connection.execute(
                    """
                    INSERT INTO workout_feedback (
                        feedback_id, workout_id, activity_id, match_method, matched_at,
                        planned_distance_m, actual_distance_m, planned_duration_seconds,
                        actual_duration_seconds, athlete_rpe, completed_as_planned, feedback_notes
                    ) VALUES (?, ?, ?, 'same_date_and_sport', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        workout["workout_id"],
                        activity["activity_id"],
                        datetime.now(timezone.utc).isoformat(),
                        planned_distance_m,
                        activity["distance_m"],
                        planned_duration_seconds,
                        activity["duration_seconds"],
                        activity["session_rpe"],
                        None if completed_as_planned is None else int(completed_as_planned),
                        activity["notes"],
                    ),
                )
                connection.execute(
                    """
                    UPDATE planned_workouts SET status = 'completed'
                    WHERE workout_id = ? AND status IN ('planned', 'modified')
                    """,
                    (workout["workout_id"],),
                )
                matched_count += 1
                matched_workouts.append(
                    WorkoutMatchSummary(
                        scheduled_date=date.fromisoformat(workout["scheduled_date"]),
                        sport_type=workout["sport_type"],
                        workout_type=workout["workout_type"],
                        activity_id=activity["activity_id"],
                        planned_distance_m=planned_distance_m,
                        actual_distance_m=activity["distance_m"],
                        planned_duration_seconds=planned_duration_seconds,
                        actual_duration_seconds=activity["duration_seconds"],
                        session_rpe=activity["session_rpe"],
                        completed_as_planned=completed_as_planned,
                    )
                )

            upcoming_rows = connection.execute(
                """
                SELECT workout_id, scheduled_date, phase, sport_type, workout_type,
                    duration_target_min, distance_target_km, intensity_target,
                    pace_target, description, status
                FROM planned_workouts
                WHERE plan_id = ? AND scheduled_date > ? AND scheduled_date <= ?
                    AND status = 'planned'
                ORDER BY scheduled_date
                """,
                (
                    plan_id,
                    assessment_date.isoformat(),
                    upcoming_end.isoformat(),
                ),
            ).fetchall()
            recent_activity_rows = connection.execute(
                """
                SELECT start_time, sport_type, strength_type, session_rpe
                FROM activities
                WHERE substr(start_time, 1, 10) >= ?
                    AND substr(start_time, 1, 10) <= ?
                ORDER BY start_time
                """,
                (recent_start.isoformat(), assessment_date.isoformat()),
            ).fetchall()
            blocked_workout_ids = {
                row["workout_id"]
                for row in connection.execute(
                    """
                    SELECT workout_id FROM recommendations
                    WHERE plan_id = ? AND status IN ('pending', 'rejected')
                    """,
                    (plan_id,),
                ).fetchall()
            }

            workouts = [
                PlannedWorkout(
                    workout_id=row["workout_id"],
                    scheduled_date=date.fromisoformat(row["scheduled_date"]),
                    phase=row["phase"],
                    sport_type=row["sport_type"],
                    workout_type=row["workout_type"],
                    duration_target_min=row["duration_target_min"],
                    distance_target_km=row["distance_target_km"],
                    intensity_target=row["intensity_target"],
                    pace_target=row["pace_target"],
                    description=row["description"],
                    status=row["status"],
                )
                for row in upcoming_rows
            ]
            drafts = build_recommendations(
                assessment_date,
                recovery_report,
                workouts,
                [dict(row) for row in recent_activity_rows],
                blocked_workout_ids,
            )
            upcoming_by_id = {row["workout_id"]: row for row in upcoming_rows}
            for draft in drafts:
                original = upcoming_by_id[draft.workout_id]
                connection.execute(
                    """
                    INSERT INTO recommendations (
                        recommendation_id, plan_id, workout_id, action,
                        original_sport_type, original_workout_type,
                        original_distance_target_km, original_duration_target_min,
                        original_intensity_target, original_pace_target, original_description,
                        proposed_sport_type, proposed_workout_type,
                        proposed_distance_target_km, proposed_duration_target_min,
                        proposed_intensity_target, proposed_pace_target, proposed_description,
                        reasons_json, indicators_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        str(uuid4()),
                        plan_id,
                        draft.workout_id,
                        draft.action,
                        original["sport_type"],
                        original["workout_type"],
                        original["distance_target_km"],
                        original["duration_target_min"],
                        original["intensity_target"],
                        original["pace_target"],
                        original["description"],
                        draft.proposed_sport_type,
                        draft.proposed_workout_type,
                        draft.proposed_distance_target_km,
                        draft.proposed_duration_target_min,
                        draft.proposed_intensity_target,
                        draft.proposed_pace_target,
                        draft.proposed_description,
                        json.dumps(draft.reasons),
                        json.dumps(
                            [
                                {"name": name, "value": value}
                                for name, value in draft.indicators
                            ]
                        ),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

            unmatched_past_workouts = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM planned_workouts p
                WHERE p.plan_id = ? AND p.scheduled_date < ?
                    AND p.status IN ('planned', 'modified')
                    AND p.sport_type != 'rest'
                    AND NOT EXISTS (
                        SELECT 1 FROM workout_feedback f WHERE f.workout_id = p.workout_id
                    )
                """,
                (plan_id, assessment_date.isoformat()),
            ).fetchone()["count"]
            recommendation_rows = connection.execute(
                """
                SELECT r.recommendation_id, p.scheduled_date, r.action,
                    r.original_workout_type, r.proposed_workout_type,
                    r.reasons_json, r.status
                FROM recommendations r
                JOIN planned_workouts p ON p.workout_id = r.workout_id
                WHERE r.plan_id = ? AND r.status = 'pending'
                ORDER BY p.scheduled_date
                """,
                (plan_id,),
            ).fetchall()

        return AdaptiveEvaluation(
            plan_id=plan_id,
            assessment_date=assessment_date,
            matched_activity_count=matched_count,
            matched_workouts=tuple(matched_workouts),
            ambiguous_match_count=ambiguous_count,
            unmatched_activity_count=unmatched_activity_count,
            unmatched_past_workout_count=unmatched_past_workouts,
            pending_recommendations=tuple(
                RecommendationSummary(
                    recommendation_id=row["recommendation_id"],
                    scheduled_date=date.fromisoformat(row["scheduled_date"]),
                    action=row["action"],
                    original_workout_type=row["original_workout_type"],
                    proposed_workout_type=row["proposed_workout_type"],
                    reasons=tuple(json.loads(row["reasons_json"])),
                    status=row["status"],
                )
                for row in recommendation_rows
            ),
        )

    def list_pending_recommendations(
        self,
        plan_id: str,
    ) -> tuple[RecommendationSummary, ...]:
        with self._connection() as connection:
            plan = connection.execute(
                "SELECT 1 FROM training_plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if plan is None:
                raise LookupError(f"Training plan not found: {plan_id}")
            rows = connection.execute(
                """
                SELECT r.recommendation_id, p.scheduled_date, r.action,
                    r.original_workout_type, r.proposed_workout_type,
                    r.reasons_json, r.status
                FROM recommendations r
                JOIN planned_workouts p ON p.workout_id = r.workout_id
                WHERE r.plan_id = ? AND r.status = 'pending'
                ORDER BY p.scheduled_date
                """,
                (plan_id,),
            ).fetchall()
        return tuple(
            RecommendationSummary(
                recommendation_id=row["recommendation_id"],
                scheduled_date=date.fromisoformat(row["scheduled_date"]),
                action=row["action"],
                original_workout_type=row["original_workout_type"],
                proposed_workout_type=row["proposed_workout_type"],
                reasons=tuple(json.loads(row["reasons_json"])),
                status=row["status"],
            )
            for row in rows
        )

    def resolve_recommendation(
        self,
        recommendation_id: str,
        decision: str,
    ) -> RecommendationResolution:
        if decision not in {"accept", "reject"}:
            raise ValueError("decision must be 'accept' or 'reject'")
        with self._connection() as connection:
            recommendation = connection.execute(
                "SELECT * FROM recommendations WHERE recommendation_id = ?",
                (recommendation_id,),
            ).fetchone()
            if recommendation is None:
                raise LookupError(f"Recommendation not found: {recommendation_id}")
            if recommendation["status"] != "pending":
                raise ValueError("Recommendation has already been resolved")

            if decision == "accept":
                workout = connection.execute(
                    "SELECT status, scheduled_date FROM planned_workouts WHERE workout_id = ?",
                    (recommendation["workout_id"],),
                ).fetchone()
                if workout is None or workout["status"] != "planned":
                    raise ValueError("Workout is no longer available for adjustment")
                if date.fromisoformat(workout["scheduled_date"]) <= date.today():
                    raise ValueError("Only future workouts can be adjusted")
                if recommendation["action"] == "skip":
                    connection.execute(
                        """
                        UPDATE planned_workouts SET
                            sport_type = 'rest', workout_type = 'rest',
                            duration_target_min = NULL, distance_target_km = NULL,
                            intensity_target = 'rest', pace_target = NULL,
                            description = ?, status = 'skipped', steps_json = NULL
                        WHERE workout_id = ?
                        """,
                        (
                            recommendation["proposed_description"],
                            recommendation["workout_id"],
                        ),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE planned_workouts SET
                            sport_type = ?, workout_type = ?,
                            duration_target_min = ?, distance_target_km = ?,
                            intensity_target = ?, pace_target = ?,
                            description = ?, status = 'modified', steps_json = NULL
                        WHERE workout_id = ?
                        """,
                        (
                            recommendation["proposed_sport_type"],
                            recommendation["proposed_workout_type"],
                            recommendation["proposed_duration_target_min"],
                            recommendation["proposed_distance_target_km"],
                            recommendation["proposed_intensity_target"],
                            recommendation["proposed_pace_target"],
                            recommendation["proposed_description"],
                            recommendation["workout_id"],
                        ),
                    )
                new_status = "accepted"
            else:
                new_status = "rejected"

            connection.execute(
                """
                UPDATE recommendations SET status = ?, resolved_at = ?
                WHERE recommendation_id = ? AND status = 'pending'
                """,
                (
                    new_status,
                    datetime.now(timezone.utc).isoformat(),
                    recommendation_id,
                ),
            )
        return RecommendationResolution(
            recommendation_id=recommendation_id,
            decision=new_status,
            action=recommendation["action"],
        )

    def add_activity(self, activity: Activity) -> InsertResult:
        if activity.source != "manual":
            raise ValueError("Use import_fit_content to store FIT activities")
        source_id = activity.source_id or str(uuid4())
        activity_id = str(uuid4())
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO activities (
                    activity_id, source, source_id, raw_import_sha256, sport_type,
                    start_time, duration_seconds, distance_m, elevation_gain_m,
                    avg_hr, max_hr, avg_power, session_rpe, notes, strength_type, created_at
                ) VALUES (?, 'manual', ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, source_id) DO NOTHING
                """,
                (
                    activity_id,
                    source_id,
                    activity.sport_type,
                    activity.start_time.isoformat(),
                    activity.duration_seconds,
                    activity.distance_m,
                    activity.elevation_gain_m,
                    activity.avg_hr,
                    activity.max_hr,
                    activity.avg_power,
                    activity.session_rpe,
                    activity.notes,
                    activity.strength_type,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            if cursor.rowcount:
                return InsertResult(activity_id, True)
            row = connection.execute(
                "SELECT activity_id FROM activities WHERE source = 'manual' AND source_id = ?",
                (source_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("Activity insert conflicted but the existing activity was not found")
            return InsertResult(row["activity_id"], False)

    def update_session_rpe(self, activity_id: str, session_rpe: float) -> None:
        validate_session_rpe(session_rpe)
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE activities SET session_rpe = ? WHERE activity_id = ?",
                (session_rpe, activity_id),
            )
            if cursor.rowcount == 0:
                raise LookupError(f"Activity not found: {activity_id}")
            connection.execute(
                "UPDATE workout_feedback SET athlete_rpe = ? WHERE activity_id = ?",
                (session_rpe, activity_id),
            )

    @staticmethod
    def _required_label(value: str | None, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} is required")
        return value.strip().casefold()

    @staticmethod
    def _validate_positive_number(value: float, name: str) -> None:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or value <= 0
        ):
            raise ValueError(f"{name} must be a positive, finite number")

    @staticmethod
    def _validate_rating(value: float, name: str) -> None:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or not 1 <= value <= 10
        ):
            raise ValueError(f"{name} must be between 1 and 10")

    def import_fit_content(
        self,
        content: bytes,
        file_name: str,
        sha256: str,
        activities: list[Activity],
    ) -> ImportResult:
        if not activities:
            raise ValueError("A FIT import must contain at least one session")
        for activity in activities:
            if activity.source != "fit" or activity.raw_import_sha256 != sha256:
                raise ValueError("FIT activities must reference the import being stored")
            if activity.source_id is None:
                raise ValueError("FIT activities require a stable source_id")

        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO raw_imports (sha256, file_name, content, imported_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(sha256) DO NOTHING
                """,
                (sha256, file_name, content, datetime.now(timezone.utc).isoformat()),
            )
            if cursor.rowcount == 0:
                raw_rows = connection.execute(
                    """
                    SELECT activity_id, start_time, sport_type, duration_seconds, distance_m
                    FROM activities WHERE raw_import_sha256 = ?
                    """,
                    (sha256,),
                ).fetchall()
                existing_by_signature: dict[tuple[object, ...], list[str]] = {}
                for row in raw_rows:
                    signature = (
                        row["start_time"],
                        row["sport_type"],
                        row["duration_seconds"],
                        row["distance_m"],
                    )
                    existing_by_signature.setdefault(signature, []).append(row["activity_id"])

                existing_ids: list[str] = []
                for activity in activities:
                    signature = (
                        activity.start_time.isoformat(),
                        activity.sport_type,
                        activity.duration_seconds,
                        activity.distance_m,
                    )
                    matching_ids = existing_by_signature.get(signature, [])
                    if matching_ids:
                        existing_ids.append(matching_ids.pop(0))
                        continue
                    row = connection.execute(
                        """
                        SELECT activity_id FROM activities
                        WHERE source = 'fit' AND source_id = ?
                        """,
                        (activity.source_id,),
                    ).fetchone()
                    if row is None:
                        raise RuntimeError(
                            "Raw FIT import exists without a matching activity record"
                        )
                    existing_ids.append(row["activity_id"])
                return ImportResult(
                    tuple(existing_ids),
                    imported_count=0,
                    duplicate_count=len(existing_ids),
                )

            activity_ids: list[str] = []
            imported_count = 0
            duplicate_count = 0
            for activity in activities:
                activity_id = str(uuid4())
                activity_cursor = connection.execute(
                    """
                    INSERT INTO activities (
                        activity_id, source, source_id, raw_import_sha256, sport_type,
                        start_time, duration_seconds, distance_m, elevation_gain_m,
                        avg_hr, max_hr, avg_power, session_rpe, notes, strength_type, created_at
                    ) VALUES (?, 'fit', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source, source_id) DO NOTHING
                    """,
                    (
                        activity_id,
                        activity.source_id,
                        sha256,
                        activity.sport_type,
                        activity.start_time.isoformat(),
                        activity.duration_seconds,
                        activity.distance_m,
                        activity.elevation_gain_m,
                        activity.avg_hr,
                        activity.max_hr,
                        activity.avg_power,
                        activity.session_rpe,
                        activity.notes,
                        activity.strength_type,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                if activity_cursor.rowcount:
                    activity_ids.append(activity_id)
                    imported_count += 1
                else:
                    existing = connection.execute(
                        "SELECT activity_id FROM activities WHERE source = 'fit' AND source_id = ?",
                        (activity.source_id,),
                    ).fetchone()
                    if existing is None:
                        raise RuntimeError(
                            "FIT activity insert conflicted but the existing activity was not found"
                        )
                    activity_ids.append(existing["activity_id"])
                    duplicate_count += 1
            return ImportResult(tuple(activity_ids), imported_count, duplicate_count)

    def has_activity_source_prefix(self, source_id_prefix: str) -> bool:
        if not isinstance(source_id_prefix, str) or not source_id_prefix:
            raise ValueError("source_id_prefix is required")
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM activities
                WHERE source = 'fit'
                    AND substr(source_id, 1, length(?)) = ?
                LIMIT 1
                """,
                (source_id_prefix, source_id_prefix),
            ).fetchone()
        return row is not None

    def get_weekly_summary(self, week_start: date) -> WeeklySummary:
        if week_start.weekday() != 0:
            raise ValueError("week_start must be a Monday")
        week_end = week_start + timedelta(days=7)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT sport_type, duration_seconds, distance_m, avg_hr, session_rpe
                FROM activities
                WHERE substr(start_time, 1, 10) >= ? AND substr(start_time, 1, 10) < ?
                ORDER BY sport_type, start_time
                """,
                (week_start.isoformat(), week_end.isoformat()),
            ).fetchall()
            profile = connection.execute(
                "SELECT resting_hr, max_hr FROM athlete_profile WHERE profile_id = 1"
            ).fetchone()

        resting_hr = None if profile is None else profile["resting_hr"]
        max_hr = None if profile is None else profile["max_hr"]
        summaries: dict[str, dict[str, float | int | None]] = {}
        for row in rows:
            summary = summaries.setdefault(
                row["sport_type"],
                {
                    "session_count": 0,
                    "duration_seconds": 0,
                    "distance_m": None,
                    "distance_missing_count": 0,
                    "pace_duration_seconds": 0,
                    "pace_distance_m": 0.0,
                    "pace_session_count": 0,
                    "hr_weighted_sum": 0.0,
                    "hr_duration_seconds": 0,
                    "hr_session_count": 0,
                    "rpe_session_count": 0,
                    "session_rpe_load_au": 0.0,
                    "hrr_load_session_count": 0,
                    "hrr_load_au": 0.0,
                },
            )
            summary["session_count"] = int(summary["session_count"]) + 1
            summary["duration_seconds"] = int(summary["duration_seconds"]) + row["duration_seconds"]
            if row["distance_m"] is not None:
                current_distance = summary["distance_m"]
                summary["distance_m"] = (0.0 if current_distance is None else current_distance) + row["distance_m"]
                if row["sport_type"] == "running" and row["distance_m"] > 0:
                    summary["pace_duration_seconds"] = (
                        int(summary["pace_duration_seconds"]) + row["duration_seconds"]
                    )
                    summary["pace_distance_m"] = (
                        float(summary["pace_distance_m"]) + row["distance_m"]
                    )
                    summary["pace_session_count"] = int(summary["pace_session_count"]) + 1
            else:
                summary["distance_missing_count"] = int(summary["distance_missing_count"]) + 1

            if row["avg_hr"] is not None:
                summary["hr_weighted_sum"] = (
                    float(summary["hr_weighted_sum"])
                    + row["avg_hr"] * row["duration_seconds"]
                )
                summary["hr_duration_seconds"] = (
                    int(summary["hr_duration_seconds"]) + row["duration_seconds"]
                )
                summary["hr_session_count"] = int(summary["hr_session_count"]) + 1

            load = calculate_session_rpe_load(row["duration_seconds"], row["session_rpe"])
            if load is not None:
                summary["rpe_session_count"] = int(summary["rpe_session_count"]) + 1
                summary["session_rpe_load_au"] = float(summary["session_rpe_load_au"]) + load
            hrr_load = calculate_hrr_load(
                row["duration_seconds"],
                row["avg_hr"],
                resting_hr,
                max_hr,
            )
            if hrr_load is not None:
                summary["hrr_load_session_count"] = (
                    int(summary["hrr_load_session_count"]) + 1
                )
                summary["hrr_load_au"] = float(summary["hrr_load_au"]) + hrr_load

        sports = tuple(
            SportSummary(
                sport_type=sport_type,
                session_count=int(values["session_count"]),
                duration_seconds=int(values["duration_seconds"]),
                distance_m=values["distance_m"],
                distance_missing_count=int(values["distance_missing_count"]),
                average_pace_seconds_per_km=(
                    int(values["pace_duration_seconds"]) / float(values["pace_distance_m"]) * 1000
                    if int(values["pace_session_count"]) > 0
                    else None
                ),
                pace_session_count=int(values["pace_session_count"]),
                average_hr=(
                    float(values["hr_weighted_sum"]) / int(values["hr_duration_seconds"])
                    if int(values["hr_session_count"]) > 0
                    else None
                ),
                hr_session_count=int(values["hr_session_count"]),
                rpe_session_count=int(values["rpe_session_count"]),
                session_rpe_load_au=(
                    float(values["session_rpe_load_au"])
                    if int(values["rpe_session_count"]) > 0
                    else None
                ),
                hrr_load_au=(
                    float(values["hrr_load_au"])
                    if int(values["hrr_load_session_count"]) > 0
                    else None
                ),
                hrr_load_session_count=int(values["hrr_load_session_count"]),
                unscored_hr_session_count=(
                    int(values["session_count"]) - int(values["hrr_load_session_count"])
                ),
            )
            for sport_type, values in sorted(summaries.items())
        )
        total_rpe_sessions = sum(sport.rpe_session_count for sport in sports)
        total_rpe_load = (
            sum(sport.session_rpe_load_au or 0.0 for sport in sports)
            if total_rpe_sessions
            else None
        )
        total_hrr_sessions = sum(sport.hrr_load_session_count for sport in sports)
        total_hrr_load = (
            sum(sport.hrr_load_au or 0.0 for sport in sports)
            if total_hrr_sessions
            else None
        )
        return WeeklySummary(
            week_start=week_start,
            sports=sports,
            session_count=sum(sport.session_count for sport in sports),
            duration_seconds=sum(sport.duration_seconds for sport in sports),
            rpe_session_count=total_rpe_sessions,
            session_rpe_load_au=total_rpe_load,
            hrr_load_au=total_hrr_load,
            hrr_load_session_count=total_hrr_sessions,
            heart_rate_profile_configured=profile is not None,
        )
