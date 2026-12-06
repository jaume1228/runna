import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from marathon_coach.performance import (
    MARATHON_DISTANCE_M,
    calculate_riegel_time,
)
from marathon_coach.models import Activity
from marathon_coach.storage import ActivityStore


class PhaseFourTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.temp_dir.name) / "activities.sqlite3")
        self.store.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_riegel_projection_uses_distance_ratio_and_exponent(self) -> None:
        self.assertEqual(
            calculate_riegel_time(3600, 10000, target_distance_m=20000, exponent=1.0),
            7200,
        )
        self.assertGreater(
            calculate_riegel_time(3600, 10000, target_distance_m=20000),
            7200,
        )
        self.assertEqual(
            calculate_riegel_time(3600, MARATHON_DISTANCE_M),
            3600,
        )

    def test_riegel_projection_rejects_non_positive_inputs(self) -> None:
        with self.assertRaises(ValueError):
            calculate_riegel_time(0, 10000)
        with self.assertRaises(ValueError):
            calculate_riegel_time(3600, 10000, exponent=float("inf"))

    def test_marathon_assessment_compares_latest_result_and_goal(self) -> None:
        as_of = date(2026, 12, 4)
        self.store.set_marathon_goal("Spring Marathon", date(2027, 4, 18), 4 * 3600)
        older = self.store.add_race_result(
            date(2026, 10, 1), "5K", "race", 5000, 22 * 60
        )
        duplicate = self.store.add_race_result(
            date(2026, 10, 1), "5K", "race", 5000, 22 * 60
        )
        self.assertTrue(older.created)
        self.assertFalse(duplicate.created)
        self.assertEqual(older.result_id, duplicate.result_id)
        self.store.add_race_result(
            date(2026, 11, 1), "10K", "race", 10000, 45 * 60
        )
        self.store.add_race_result(
            date(2026, 12, 5), "Future 5K", "race", 5000, 20 * 60
        )

        assessment = self.store.get_marathon_assessment(as_of)

        self.assertEqual(assessment.race_name, "Spring Marathon")
        self.assertEqual(assessment.target_time_seconds, 4 * 3600)
        self.assertEqual(assessment.days_to_race, (date(2027, 4, 18) - as_of).days)
        self.assertEqual(assessment.latest_result.event_name, "10K")
        self.assertEqual(assessment.latest_result.age_days, 33)
        self.assertEqual(
            assessment.target_gap_seconds,
            assessment.latest_result.projected_marathon_seconds - 4 * 3600,
        )
        self.assertIsNone(assessment.future_target_projection_seconds)

    def test_endurance_summary_reports_consistency_long_run_and_missing_distance(self) -> None:
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 10, 6, 8),
                duration_seconds=3600,
                distance_m=10000,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 10, 7, 8),
                duration_seconds=1800,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 11, 20, 8),
                duration_seconds=7200,
                distance_m=20000,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 2, 8),
                duration_seconds=1800,
                distance_m=5000,
            )
        )

        endurance = self.store.get_marathon_assessment(date(2026, 12, 4)).endurance

        self.assertEqual(len(endurance.complete_weeks), 8)
        self.assertEqual(endurance.weeks_with_runs, 2)
        self.assertEqual(endurance.total_runs, 3)
        self.assertEqual(endurance.known_distance_m, 30000)
        self.assertEqual(endurance.missing_distance_runs, 1)
        self.assertIsNone(endurance.average_weekly_distance_m)
        self.assertEqual(endurance.longest_run_m, 20000)
        self.assertEqual(endurance.longest_run_date, date(2026, 11, 20))
        november_week = next(
            week for week in endurance.complete_weeks if week.week_start == date(2026, 11, 16)
        )
        self.assertEqual(november_week.longest_known_run_m, 20000)
        self.assertEqual(endurance.current_week_distance_m, 5000)
        self.assertEqual(endurance.current_week_run_count, 1)
        self.assertEqual(endurance.current_week_longest_known_run_m, 5000)

    def test_assessment_without_goal_or_race_returns_no_performance_prediction(self) -> None:
        assessment = self.store.get_marathon_assessment(date(2026, 12, 4))

        self.assertIsNone(assessment.race_name)
        self.assertIsNone(assessment.latest_result)
        self.assertIsNone(assessment.target_gap_seconds)
        self.assertIsNone(assessment.endurance.known_distance_m)
        self.assertIsNone(assessment.endurance.average_weekly_distance_m)


if __name__ == "__main__":
    unittest.main()
