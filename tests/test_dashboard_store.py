import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from marathon_coach.models import Activity
from marathon_coach.storage import ActivityStore
from marathon_coach.training import TrainingPreferences


class DashboardStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.temp_dir.name) / "dashboard.sqlite3")
        self.store.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_activity_and_recovery_history_queries_return_date_filtered_records(self) -> None:
        observed = date.today()
        activity_result = self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime.combine(observed, time(8)),
                duration_seconds=1800,
                distance_m=5000,
                session_rpe=5,
            )
        )
        self.store.record_recovery(
            observed,
            hrv=55,
            hrv_type="RMSSD",
            hrv_source="Garmin",
            subjective_fatigue=3,
        )

        activities = self.store.list_activities(observed, observed)
        recovery = self.store.list_recovery_observations(observed, observed)

        self.assertEqual(len(activities), 1)
        self.assertEqual(activities[0].activity_id, activity_result.activity_id)
        self.assertEqual(activities[0].distance_m, 5000)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].hrv_type, "rmssd")
        self.assertEqual(recovery[0].hrv_source, "garmin")

    def test_training_plan_options_list_saved_plan_metadata(self) -> None:
        week_start = date.today() - timedelta(days=date.today().weekday())
        start = week_start + timedelta(days=7)
        race = start + timedelta(weeks=16)
        self.store.set_marathon_goal("Dashboard Marathon", race, 4 * 3600)
        preferences = TrainingPreferences(
            running_days=(1, 3, 5, 6),
            long_run_day=6,
            quality_day=3,
        )
        result = self.store.generate_training_plan(start, preferences, 40, 16)

        plans = self.store.list_training_plans()

        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].plan_id, result.plan_id)
        self.assertEqual(plans[0].race_name, "Dashboard Marathon")
        self.assertEqual(plans[0].race_date, race)


if __name__ == "__main__":
    unittest.main()
