import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from marathon_coach.storage import ActivityStore
from marathon_coach.models import Activity
from marathon_coach.training import (
    TrainingPreferences,
    build_training_plan,
    validate_training_preferences,
)


def sample_preferences() -> TrainingPreferences:
    return TrainingPreferences(
        running_days=(0, 2, 5, 6),
        long_run_day=6,
        quality_day=2,
        lower_strength_days=(4,),
        upper_strength_days=(1,),
        swim_days=(0,),
    )


class PhaseFiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.temp_dir.name) / "activities.sqlite3")
        self.store.initialize()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_schedule_includes_phases_rest_and_doubles_on_easy_run_days(self) -> None:
        start = date(2026, 12, 7)
        race = date(2027, 3, 28)
        plan = build_training_plan(
            "Spring Marathon",
            race,
            4 * 3600,
            start,
            40,
            16,
            "manual",
            sample_preferences(),
        )

        self.assertEqual(len(plan.workouts), 16 * 8)
        self.assertEqual(plan.workouts[-1].workout_type, "race")
        self.assertEqual(plan.workouts[-1].scheduled_date, race)
        self.assertEqual(plan.workouts[-1].distance_target_km, 42.195)
        self.assertEqual(plan.workouts[-1].pace_target, "5:41/km")
        phases = {workout.phase for workout in plan.workouts}
        self.assertEqual(
            phases,
            {"base", "development", "marathon_specific", "peak", "taper"},
        )
        monday_sessions = [
            workout
            for workout in plan.workouts
            if workout.scheduled_date == start
        ]
        self.assertEqual({workout.sport_type for workout in monday_sessions}, {"running", "swimming"})

        weekly_running = []
        for week_index in range(4):
            week_start = start + timedelta(weeks=week_index)
            week_total = sum(
                workout.distance_target_km or 0
                for workout in plan.workouts
                if week_start <= workout.scheduled_date < week_start + timedelta(days=7)
                and workout.sport_type == "running"
                and workout.workout_type != "race"
            )
            weekly_running.append(week_total)
        self.assertAlmostEqual(weekly_running[0], 42)
        self.assertAlmostEqual(weekly_running[1], 44.1)
        self.assertAlmostEqual(weekly_running[2], 46.305)
        self.assertAlmostEqual(weekly_running[3], weekly_running[2] * 0.85)
        planned_long_runs = [
            next(
                workout.distance_target_km
                for workout in plan.workouts
                if workout.scheduled_date == start + timedelta(weeks=week_index, days=6)
                and workout.workout_type == "long_run"
            )
            for week_index in range(4)
        ]
        self.assertAlmostEqual(planned_long_runs[0], 17.5)
        self.assertAlmostEqual(planned_long_runs[1], 19.0)
        self.assertAlmostEqual(planned_long_runs[2], 20.5)
        self.assertAlmostEqual(planned_long_runs[3], planned_long_runs[2] * 0.85)

    def test_long_run_keeps_building_through_cutback_weeks(self) -> None:
        plan = build_training_plan(
            "London", date(2027, 4, 24), 4 * 3600, date(2026, 12, 7), 30, 13, "manual",
            sample_preferences(),
        )
        long_runs = [w.distance_target_km for w in plan.workouts if w.workout_type == "long_run"]
        self.assertGreaterEqual(max(long_runs), 30)

    def test_running_workouts_have_steps_matching_distance_and_paces(self) -> None:
        plan = build_training_plan(
            "London", date(2027, 4, 24), 4 * 3600, date(2026, 12, 7), 30, 13, "manual",
            sample_preferences(), fitness_10k_pace_seconds=270,
        )

        def total(steps) -> float:
            return sum(
                step["count"] * total(step["steps"]) if step["kind"] == "repeat" else step["distance_km"]
                for step in steps
            )

        runs = [w for w in plan.workouts if w.sport_type == "running" and w.workout_type != "race"]
        for workout in runs:
            self.assertAlmostEqual(total(workout.steps), workout.distance_target_km)
        interval = next(w for w in runs if w.workout_type == "intervals")
        self.assertEqual([step["kind"] for step in interval.steps], ["warmup", "repeat", "cooldown"])
        self.assertEqual(interval.pace_target, "4:30/km")
        self.assertTrue(any(w.workout_type == "long_run" and len(w.steps) == 3 for w in runs))

    def test_plan_steps_are_persisted_and_retrievable(self) -> None:
        start = date.today() - timedelta(days=date.today().weekday()) + timedelta(days=7)
        self.store.set_marathon_goal("Spring Marathon", start + timedelta(weeks=16), 4 * 3600)
        result = self.store.generate_training_plan(
            start, sample_preferences(), starting_weekly_km=40, current_longest_run_km=16
        )
        plan = self.store.get_training_plan(result.plan_id)
        self.assertTrue(all(w.steps for w in plan.workouts if w.workout_type == "long_run"))
        self.assertFalse(any(w.steps for w in plan.workouts if w.sport_type != "running"))

    def test_schedule_rejects_back_to_back_hard_days_and_missing_rest_day(self) -> None:
        with self.assertRaises(ValueError):
            validate_training_preferences(
                TrainingPreferences(
                    running_days=(2, 5, 6),
                    long_run_day=6,
                    quality_day=5,
                )
            )
        with self.assertRaises(ValueError):
            validate_training_preferences(
                TrainingPreferences(
                    running_days=(0, 1, 2, 3, 4, 5),
                    long_run_day=5,
                    quality_day=2,
                    upper_strength_days=(6,),
                )
            )

    def test_schedule_rejects_lower_body_strength_on_a_run_day(self) -> None:
        with self.assertRaises(ValueError):
            validate_training_preferences(
                TrainingPreferences(
                    running_days=(0, 2, 5, 6),
                    long_run_day=6,
                    quality_day=2,
                    lower_strength_days=(0,),
                )
            )

    def test_plan_requires_eight_weeks_and_valid_start_weekday(self) -> None:
        with self.assertRaises(ValueError):
            build_training_plan(
                "Spring Marathon",
                date(2027, 1, 1),
                4 * 3600,
                date(2026, 12, 7),
                40,
                16,
                "manual",
                sample_preferences(),
            )
        with self.assertRaises(ValueError):
            build_training_plan(
                "Spring Marathon",
                date(2027, 4, 18),
                4 * 3600,
                date(2026, 12, 8),
                40,
                16,
                "manual",
                sample_preferences(),
            )

    def test_manual_baseline_plan_is_persisted_and_retrievable(self) -> None:
        week_start = date.today() - timedelta(days=date.today().weekday())
        start = week_start + timedelta(days=7)
        race = start + timedelta(weeks=16)
        self.store.set_marathon_goal("Spring Marathon", race, 4 * 3600)

        result = self.store.generate_training_plan(
            start,
            sample_preferences(),
            starting_weekly_km=40,
            current_longest_run_km=16,
        )
        plan = self.store.get_training_plan(result.plan_id)

        self.assertEqual(result.baseline_source, "manual")
        self.assertEqual(result.workout_count, len(plan.workouts))
        self.assertEqual(plan.race_name, "Spring Marathon")
        self.assertEqual(plan.baseline_weekly_km, 40)
        self.assertEqual(plan.baseline_longest_run_km, 16)
        self.assertEqual(plan.workouts[-1].workout_type, "race")
        self.assertTrue(all(workout.workout_id for workout in plan.workouts))

    def test_plan_uses_four_complete_recent_weeks_when_available(self) -> None:
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())
        for week_offset in range(4, 0, -1):
            week_start = this_monday - timedelta(weeks=week_offset)
            for day_offset, distance in ((1, 16000), (5, 24000)):
                self.store.add_activity(
                    Activity(
                        sport_type="running",
                        start_time=datetime.combine(week_start + timedelta(days=day_offset), datetime.min.time()),
                        duration_seconds=3600,
                        distance_m=distance,
                    )
                )
        start = this_monday + timedelta(days=7)
        race = start + timedelta(weeks=16)
        self.store.set_marathon_goal("Spring Marathon", race, 4 * 3600)

        result = self.store.generate_training_plan(start, sample_preferences())

        self.assertEqual(result.baseline_source, "history")
        self.assertAlmostEqual(result.baseline_weekly_km, 40)
        self.assertAlmostEqual(result.baseline_longest_run_km, 24)

    def test_plan_requires_manual_baseline_when_recent_history_is_incomplete(self) -> None:
        start = date.today() - timedelta(days=date.today().weekday()) + timedelta(days=7)
        race = start + timedelta(weeks=16)
        self.store.set_marathon_goal("Spring Marathon", race, 4 * 3600)

        with self.assertRaisesRegex(ValueError, "four complete recent running weeks"):
            self.store.generate_training_plan(start, sample_preferences())
        with self.assertRaisesRegex(ValueError, "Provide both"):
            self.store.generate_training_plan(
                start,
                sample_preferences(),
                starting_weekly_km=40,
            )


if __name__ == "__main__":
    unittest.main()
