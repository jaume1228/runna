import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from marathon_coach.models import Activity
from marathon_coach.storage import ActivityStore


class PhaseThreeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.temp_dir.name) / "activities.sqlite3")
        self.store.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_daily_recovery_upsert_preserves_partial_metrics_and_sources(self) -> None:
        observed = date(2026, 12, 1)
        self.store.record_recovery(
            observed,
            hrv=55,
            hrv_type="RMSSD",
            hrv_source="Garmin",
            resting_hr=48,
            resting_hr_source="Garmin",
        )
        self.store.record_recovery(
            observed,
            sleep_duration_min=450,
            sleep_duration_source="Garmin",
            sleep_quality=7,
            sleep_quality_source="Manual",
            subjective_fatigue=3,
        )

        with self.store._connection() as connection:
            row = connection.execute(
                "SELECT * FROM daily_recovery WHERE observation_date = ?",
                (observed.isoformat(),),
            ).fetchone()
        self.assertEqual(row["hrv"], 55)
        self.assertEqual(row["hrv_type"], "rmssd")
        self.assertEqual(row["hrv_source"], "garmin")
        self.assertEqual(row["resting_hr"], 48)
        self.assertEqual(row["sleep_duration_min"], 450)
        self.assertEqual(row["sleep_duration_source"], "garmin")
        self.assertEqual(row["sleep_quality"], 7)
        self.assertEqual(row["sleep_quality_source"], "manual")
        self.assertEqual(row["subjective_fatigue"], 3)

    def test_hrv_baseline_only_uses_matching_source_and_measurement_type(self) -> None:
        assessment_date = date(2026, 12, 1)
        for offset in range(1, 8):
            self.store.record_recovery(
                assessment_date - timedelta(days=offset),
                hrv=49 + offset,
                hrv_type="RMSSD",
                hrv_source="Garmin",
            )
        self.store.record_recovery(
            assessment_date - timedelta(days=8),
            hrv=500,
            hrv_type="SDNN",
            hrv_source="Garmin",
        )
        self.store.record_recovery(
            assessment_date - timedelta(days=29),
            hrv=1000,
            hrv_type="RMSSD",
            hrv_source="Garmin",
        )
        self.store.record_recovery(
            assessment_date,
            hrv=60,
            hrv_type="rmssd",
            hrv_source="garmin",
        )

        report = self.store.get_recovery_report(assessment_date)
        hrv = report.metrics[0]

        self.assertEqual(hrv.value, 60)
        self.assertEqual(hrv.baseline, 53)
        self.assertEqual(hrv.baseline_observations, 7)
        self.assertAlmostEqual(hrv.difference_percent, (60 - 53) / 53 * 100)

    def test_personal_baseline_stays_unavailable_with_fewer_than_seven_samples(self) -> None:
        assessment_date = date(2026, 12, 1)
        for offset in range(1, 7):
            self.store.record_recovery(
                assessment_date - timedelta(days=offset),
                resting_hr=50,
                resting_hr_source="Garmin",
            )
        self.store.record_recovery(
            assessment_date,
            resting_hr=55,
            resting_hr_source="Garmin",
        )

        rhr = self.store.get_recovery_report(assessment_date).metrics[1]

        self.assertIsNone(rhr.baseline)
        self.assertEqual(rhr.baseline_observations, 6)

    def test_recovery_report_keeps_four_load_dimensions_separate(self) -> None:
        assessment_date = date(2026, 12, 1)
        self.store.set_heart_rate_profile(max_hr=190, resting_hr=50)
        activities = (
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 1, 7),
                duration_seconds=3600,
                distance_m=10000,
                avg_hr=150,
                session_rpe=6,
            ),
            Activity(
                sport_type="strength",
                strength_type="lower_body",
                start_time=datetime(2026, 12, 1, 12),
                duration_seconds=3600,
                session_rpe=7,
            ),
            Activity(
                sport_type="hiit",
                start_time=datetime(2026, 12, 1, 18),
                duration_seconds=1800,
                session_rpe=8,
            ),
        )
        for activity in activities:
            self.store.add_activity(activity)

        report = self.store.get_recovery_report(assessment_date)
        loads = {load.dimension: load for load in report.loads}

        self.assertAlmostEqual(loads["cardiovascular"].daily_load, 60 * 100 / 140)
        self.assertAlmostEqual(loads["muscular"].daily_load, 804)
        self.assertAlmostEqual(loads["neuromuscular"].daily_load, 648)
        self.assertEqual(loads["running-specific"].daily_load, 10)
        for load in report.loads:
            self.assertAlmostEqual(load.acute_ewma, load.daily_load)
            self.assertAlmostEqual(load.chronic_ewma, load.daily_load)
        self.assertEqual(loads["cardiovascular"].today_scored_sessions, 1)
        self.assertEqual(loads["cardiovascular"].today_total_sessions, 3)
        self.assertEqual(loads["cardiovascular"].scored_sessions, 1)
        self.assertEqual(loads["cardiovascular"].total_sessions, 3)

    def test_unscored_sessions_do_not_create_zero_load_ewmas(self) -> None:
        observed = date(2026, 12, 1)
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 1, 8),
                duration_seconds=1800,
            )
        )

        report = self.store.get_recovery_report(observed)
        loads = {load.dimension: load for load in report.loads}

        self.assertIsNone(loads["cardiovascular"].daily_load)
        self.assertIsNone(loads["cardiovascular"].acute_ewma)
        self.assertEqual(loads["cardiovascular"].scored_sessions, 0)
        self.assertEqual(loads["cardiovascular"].total_sessions, 1)
        self.assertIsNone(loads["running-specific"].daily_load)

    def test_exercise_groups_use_explicit_contributions_and_track_ewma(self) -> None:
        observed = date(2026, 12, 1)
        strength = self.store.add_activity(
            Activity(
                sport_type="strength",
                strength_type="lower_body",
                start_time=datetime(2026, 12, 1, 18),
                duration_seconds=3600,
            )
        )
        self.store.add_strength_exercise(
            strength.activity_id,
            "Back squat",
            sets=3,
            reps=8,
            exercise_rpe=8,
            muscle_group_weights={"quadriceps": 1.0, "glutes": 0.5},
            weight_kg=80,
        )

        report = self.store.get_recovery_report(observed)
        groups = {group.muscle_group: group for group in report.muscle_groups}

        self.assertAlmostEqual(groups["quadriceps"].daily_load, 19.2)
        self.assertAlmostEqual(groups["glutes"].daily_load, 9.6)
        self.assertEqual(groups["quadriceps"].exercise_count, 1)
        self.assertAlmostEqual(groups["quadriceps"].acute_ewma, 19.2)

    def test_strength_exercises_reject_non_strength_activities(self) -> None:
        run = self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 1, 8),
                duration_seconds=1800,
            )
        )

        with self.assertRaises(ValueError):
            self.store.add_strength_exercise(
                run.activity_id,
                "Squat",
                sets=3,
                reps=8,
                exercise_rpe=7,
                muscle_group_weights={"quadriceps": 1.0},
            )

    def test_recovery_rejects_hrv_without_type_and_source(self) -> None:
        with self.assertRaises(ValueError):
            self.store.record_recovery(date(2026, 12, 1), hrv=50)

    def test_initialization_adds_new_tables_without_removing_activity_data(self) -> None:
        activity = self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 1, 8),
                duration_seconds=1800,
                distance_m=5000,
            )
        )

        self.store.initialize()
        report = self.store.get_recovery_report(date(2026, 12, 1))

        self.assertTrue(activity.created)
        self.assertEqual(report.loads[3].daily_load, 5)


if __name__ == "__main__":
    unittest.main()
