import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from marathon_coach.fit_import import import_fit_file
from marathon_coach.load import calculate_hrr_load, calculate_session_rpe_load
from marathon_coach.models import Activity
from marathon_coach.storage import ActivityStore


class FakeSession:
    def __init__(self, values: dict[str, object]):
        self.values = values

    def get_value(self, field_name: str) -> object | None:
        return self.values.get(field_name)


class FakeFitFile:
    sessions: list[FakeSession] = []

    def __init__(self, _source: object):
        pass

    def get_messages(self, message_type: str) -> list[FakeSession]:
        if message_type != "session":
            return []
        return self.sessions


class PhaseOneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_dir.name) / "activities.sqlite3"
        self.store = ActivityStore(self.database)
        self.store.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_session_rpe_load_and_missing_rpe(self) -> None:
        self.assertEqual(calculate_session_rpe_load(2700, 8), 360)
        self.assertIsNone(calculate_session_rpe_load(2700, None))
        with self.assertRaises(ValueError):
            calculate_session_rpe_load(2700, True)

    def test_hrr_load_uses_average_heart_rate_reserve_and_rejects_bad_data(self) -> None:
        self.assertAlmostEqual(calculate_hrr_load(3600, 145, 45, 195), 40)
        self.assertIsNone(calculate_hrr_load(3600, None, 45, 195))
        self.assertIsNone(calculate_hrr_load(3600, 200, 45, 195))
        with self.assertRaises(ValueError):
            calculate_hrr_load(3600, 145, 195, 195)

    def test_manual_activities_keep_strength_type_and_missing_metrics(self) -> None:
        lower = Activity(
            sport_type="strength",
            strength_type="lower_body",
            start_time=datetime(2026, 11, 30, 18),
            duration_seconds=3600,
            session_rpe=7,
        )
        result = self.store.add_activity(lower)

        self.assertTrue(result.created)
        with self.store._connection() as connection:
            row = connection.execute(
                "SELECT sport_type, strength_type, avg_hr FROM activities WHERE activity_id = ?",
                (result.activity_id,),
            ).fetchone()
        self.assertEqual(row["sport_type"], "strength")
        self.assertEqual(row["strength_type"], "lower_body")
        self.assertIsNone(row["avg_hr"])

    def test_duplicate_manual_source_id_is_not_inserted_twice(self) -> None:
        activity = Activity(
            sport_type="running",
            start_time=datetime(2026, 11, 30, 8),
            duration_seconds=1800,
            source_id="manual-import-1",
        )
        first = self.store.add_activity(activity)
        second = self.store.add_activity(activity)

        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(first.activity_id, second.activity_id)

    def test_weekly_summary_groups_sports_and_does_not_invent_rpe(self) -> None:
        monday = datetime(2026, 11, 30, 8)
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=monday,
                duration_seconds=3600,
                distance_m=10000,
                session_rpe=6,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="swimming",
                start_time=datetime(2026, 12, 2, 8),
                duration_seconds=1800,
                distance_m=1000,
            )
        )

        summary = self.store.get_weekly_summary(date(2026, 11, 30))

        self.assertEqual(summary.session_count, 2)
        self.assertEqual(summary.duration_seconds, 5400)
        self.assertEqual(summary.session_rpe_load_au, 360)
        by_sport = {sport.sport_type: sport for sport in summary.sports}
        self.assertEqual(by_sport["running"].distance_m, 10000)
        self.assertIsNone(by_sport["swimming"].session_rpe_load_au)
        self.assertEqual(by_sport["swimming"].rpe_session_count, 0)

    def test_weekly_summary_reports_running_metrics_and_hr_load_when_profile_exists(self) -> None:
        self.store.set_heart_rate_profile(max_hr=190, resting_hr=50)
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 11, 30, 8),
                duration_seconds=3600,
                distance_m=10000,
                avg_hr=150,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 2, 8),
                duration_seconds=1500,
                distance_m=5000,
                avg_hr=170,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="swimming",
                start_time=datetime(2026, 12, 3, 8),
                duration_seconds=1800,
                distance_m=1000,
            )
        )

        summary = self.store.get_weekly_summary(date(2026, 11, 30))
        running = next(sport for sport in summary.sports if sport.sport_type == "running")
        swimming = next(sport for sport in summary.sports if sport.sport_type == "swimming")

        self.assertTrue(summary.heart_rate_profile_configured)
        self.assertEqual(running.distance_m, 15000)
        self.assertEqual(running.average_pace_seconds_per_km, 340)
        self.assertAlmostEqual(running.average_hr, (150 * 3600 + 170 * 1500) / 5100)
        self.assertAlmostEqual(running.hrr_load_au, 64.2857142857)
        self.assertEqual(running.hrr_load_session_count, 2)
        self.assertIsNone(swimming.hrr_load_au)
        self.assertEqual(swimming.unscored_hr_session_count, 1)

    def test_weekly_summary_marks_running_distance_as_partial(self) -> None:
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 11, 30, 8),
                duration_seconds=1800,
                distance_m=5000,
            )
        )
        self.store.add_activity(
            Activity(
                sport_type="running",
                start_time=datetime(2026, 12, 1, 8),
                duration_seconds=1800,
            )
        )

        running = self.store.get_weekly_summary(date(2026, 11, 30)).sports[0]

        self.assertEqual(running.distance_m, 5000)
        self.assertEqual(running.distance_missing_count, 1)
        self.assertEqual(running.average_pace_seconds_per_km, 360)
        self.assertEqual(running.pace_session_count, 1)

    def test_heart_rate_profile_requires_resting_below_maximum(self) -> None:
        with self.assertRaises(ValueError):
            self.store.set_heart_rate_profile(max_hr=50, resting_hr=50)
        self.assertIsNone(self.store.get_heart_rate_profile())

    def test_fit_import_preserves_source_and_skips_duplicate_file(self) -> None:
        FakeFitFile.sessions = [
            FakeSession(
                {
                    "sport": "running",
                    "start_time": datetime(2026, 11, 30, 7),
                    "total_timer_time": 1800.4,
                    "total_distance": 5000,
                    "avg_heart_rate": None,
                    "max_heart_rate": 170,
                }
            )
        ]
        fit_path = Path(self.temp_dir.name) / "run.fit"
        fit_path.write_bytes(b"test-fit-content")

        with patch("marathon_coach.fit_import.FitFile", FakeFitFile):
            first = import_fit_file(self.store, fit_path)
            second = import_fit_file(self.store, fit_path)

        self.assertEqual(first.imported_count, 1)
        self.assertEqual(second.imported_count, 0)
        self.assertEqual(second.duplicate_count, 1)
        self.assertEqual(first.activity_ids, second.activity_ids)
        with self.store._connection() as connection:
            activity = connection.execute(
                "SELECT avg_hr, duration_seconds, source FROM activities"
            ).fetchone()
            raw_import = connection.execute("SELECT content FROM raw_imports").fetchone()
        self.assertIsNone(activity["avg_hr"])
        self.assertEqual(activity["duration_seconds"], 1800)
        self.assertEqual(activity["source"], "fit")
        self.assertEqual(raw_import["content"], b"test-fit-content")

    def test_strength_requires_a_body_region(self) -> None:
        with self.assertRaises(ValueError):
            Activity(
                sport_type="strength",
                start_time=datetime(2026, 11, 30, 18),
                duration_seconds=3600,
            )


if __name__ == "__main__":
    unittest.main()
