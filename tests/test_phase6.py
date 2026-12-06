import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from marathon_coach.models import Activity
from marathon_coach.storage import ActivityStore
from marathon_coach.training import TrainingPreferences


def schedule_with_swim() -> TrainingPreferences:
    return TrainingPreferences(
        running_days=(0, 2, 5, 6),
        long_run_day=6,
        quality_day=2,
        lower_strength_days=(4,),
        upper_strength_days=(1,),
        swim_days=(0,),
    )


def schedule_with_hiit() -> TrainingPreferences:
    return TrainingPreferences(
        running_days=(0, 2, 5, 6),
        long_run_day=6,
        quality_day=2,
        upper_strength_days=(1,),
        hiit_days=(4,),
        swim_days=(0,),
    )


class PhaseSixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.temp_dir.name) / "activities.sqlite3")
        self.store.initialize()
        week_start = date.today() - timedelta(days=date.today().weekday())
        self.plan_start = week_start + timedelta(days=7)
        self.race_date = self.plan_start + timedelta(weeks=16)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def make_plan(self, preferences: TrainingPreferences | None = None) -> str:
        self.store.set_marathon_goal("Test Marathon", self.race_date, 4 * 3600)
        result = self.store.generate_training_plan(
            self.plan_start,
            preferences or schedule_with_swim(),
            starting_weekly_km=40,
            current_longest_run_km=16,
        )
        return result.plan_id

    @staticmethod
    def activity(
        sport: str,
        activity_date: date,
        distance_m: float | None = None,
        session_rpe: float | None = None,
        strength_type: str | None = None,
    ) -> Activity:
        return Activity(
            sport_type=sport,
            start_time=datetime.combine(activity_date, datetime.min.time()),
            duration_seconds=3600,
            distance_m=distance_m,
            session_rpe=session_rpe,
            strength_type=strength_type,
        )

    def test_activity_matches_only_unique_same_date_and_sport_workout(self) -> None:
        plan_id = self.make_plan()
        plan = self.store.get_training_plan(plan_id)
        planned_run = next(
            workout
            for workout in plan.workouts
            if workout.sport_type == "running"
            and workout.scheduled_date == self.plan_start
            and workout.status == "planned"
        )
        activity = self.store.add_activity(
            self.activity(
                "running",
                planned_run.scheduled_date,
                distance_m=planned_run.distance_target_km * 1000,
                session_rpe=8,
            )
        )
        self.store.add_activity(self.activity("cycling", planned_run.scheduled_date, 12000))

        evaluation = self.store.evaluate_training_plan(plan_id, planned_run.scheduled_date)

        self.assertEqual(evaluation.matched_activity_count, 1)
        self.assertEqual(evaluation.unmatched_activity_count, 1)
        self.assertEqual(evaluation.ambiguous_match_count, 0)
        self.assertTrue(evaluation.matched_workouts[0].completed_as_planned)
        with self.store._connection() as connection:
            feedback = connection.execute(
                "SELECT * FROM workout_feedback WHERE activity_id = ?",
                (activity.activity_id,),
            ).fetchone()
            status = connection.execute(
                "SELECT status FROM planned_workouts WHERE workout_id = ?",
                (planned_run.workout_id,),
            ).fetchone()["status"]
        self.assertEqual(feedback["match_method"], "same_date_and_sport")
        self.assertEqual(feedback["completed_as_planned"], 1)
        self.assertEqual(status, "completed")

        self.store.update_session_rpe(activity.activity_id, 9)
        with self.store._connection() as connection:
            updated_feedback = connection.execute(
                "SELECT athlete_rpe FROM workout_feedback WHERE activity_id = ?",
                (activity.activity_id,),
            ).fetchone()
        self.assertEqual(updated_feedback["athlete_rpe"], 9)

    def test_ambiguous_match_does_not_guess_between_duplicate_activities(self) -> None:
        plan_id = self.make_plan()
        planned_run = next(
            workout
            for workout in self.store.get_training_plan(plan_id).workouts
            if workout.sport_type == "running"
            and workout.scheduled_date == self.plan_start
        )
        for _ in range(2):
            self.store.add_activity(
                self.activity(
                    "running",
                    planned_run.scheduled_date,
                    distance_m=planned_run.distance_target_km * 1000,
                )
            )

        evaluation = self.store.evaluate_training_plan(plan_id, planned_run.scheduled_date)

        self.assertEqual(evaluation.matched_activity_count, 0)
        self.assertEqual(evaluation.ambiguous_match_count, 1)
        self.assertEqual(evaluation.unmatched_activity_count, 2)
        with self.store._connection() as connection:
            feedback_count = connection.execute(
                "SELECT COUNT(*) AS count FROM workout_feedback"
            ).fetchone()["count"]
        self.assertEqual(feedback_count, 0)

    def test_missing_actual_distance_keeps_completion_comparison_unknown(self) -> None:
        plan_id = self.make_plan()
        planned_run = next(
            workout
            for workout in self.store.get_training_plan(plan_id).workouts
            if workout.sport_type == "running"
            and workout.scheduled_date == self.plan_start
        )
        self.store.add_activity(self.activity("running", planned_run.scheduled_date))

        evaluation = self.store.evaluate_training_plan(plan_id, planned_run.scheduled_date)

        self.assertEqual(evaluation.matched_activity_count, 1)
        with self.store._connection() as connection:
            feedback = connection.execute(
                "SELECT completed_as_planned, actual_distance_m "
                "FROM workout_feedback WHERE workout_id = ?",
                (planned_run.workout_id,),
            ).fetchone()
        self.assertIsNone(feedback["actual_distance_m"])
        self.assertIsNone(feedback["completed_as_planned"])

    def test_multiple_recovery_signals_create_pending_recommendation_until_accepted(self) -> None:
        plan_id = self.make_plan()
        plan = self.store.get_training_plan(plan_id)
        key_run = next(
            workout
            for workout in plan.workouts
            if workout.workout_type in {"tempo", "intervals", "marathon_pace"}
            and workout.scheduled_date > self.plan_start
        )
        assessment_date = key_run.scheduled_date - timedelta(days=2)
        self.store.record_recovery(
            assessment_date,
            subjective_fatigue=8,
            soreness=8,
        )

        evaluation = self.store.evaluate_training_plan(plan_id, assessment_date)
        recommendation = next(
            item
            for item in evaluation.pending_recommendations
            if item.scheduled_date == key_run.scheduled_date
        )

        self.assertEqual(recommendation.action, "modify")
        self.assertEqual(recommendation.proposed_workout_type, "recovery_run")
        unchanged = self.store.get_training_plan(plan_id)
        self.assertEqual(
            next(w for w in unchanged.workouts if w.workout_id == key_run.workout_id).workout_type,
            key_run.workout_type,
        )

        resolution = self.store.resolve_recommendation(
            recommendation.recommendation_id,
            "accept",
        )
        updated = self.store.get_training_plan(plan_id)
        changed = next(w for w in updated.workouts if w.workout_id == key_run.workout_id)

        self.assertEqual(resolution.decision, "accepted")
        self.assertEqual(changed.workout_type, "recovery_run")
        self.assertEqual(changed.status, "modified")
        self.assertAlmostEqual(
            changed.distance_target_km,
            key_run.distance_target_km * 0.8,
            places=2,
        )

    def test_single_recovery_signal_does_not_create_recommendation(self) -> None:
        plan_id = self.make_plan()
        key_run = next(
            workout
            for workout in self.store.get_training_plan(plan_id).workouts
            if workout.workout_type in {"tempo", "intervals", "marathon_pace"}
        )
        assessment_date = key_run.scheduled_date - timedelta(days=2)
        self.store.record_recovery(assessment_date, subjective_fatigue=8)

        evaluation = self.store.evaluate_training_plan(plan_id, assessment_date)

        self.assertEqual(evaluation.pending_recommendations, ())

    def test_high_effort_hiit_and_fatigue_can_recommend_skipping_hiit(self) -> None:
        plan_id = self.make_plan(schedule_with_hiit())
        hiit = next(
            workout
            for workout in self.store.get_training_plan(plan_id).workouts
            if workout.workout_type == "hiit"
        )
        assessment_date = hiit.scheduled_date - timedelta(days=1)
        self.store.record_recovery(assessment_date, subjective_fatigue=7)
        self.store.add_activity(self.activity("hiit", assessment_date, session_rpe=8))

        evaluation = self.store.evaluate_training_plan(plan_id, assessment_date)
        recommendation = next(
            item
            for item in evaluation.pending_recommendations
            if item.scheduled_date == hiit.scheduled_date
        )
        result = self.store.resolve_recommendation(
            recommendation.recommendation_id,
            "accept",
        )
        updated = self.store.get_training_plan(plan_id)
        changed = next(w for w in updated.workouts if w.workout_id == hiit.workout_id)

        self.assertEqual(recommendation.action, "skip")
        self.assertEqual(result.decision, "accepted")
        self.assertEqual(changed.workout_type, "rest")
        self.assertEqual(changed.status, "skipped")

    def test_rejecting_recommendation_keeps_plan_unchanged_and_does_not_repeat_it(self) -> None:
        plan_id = self.make_plan()
        key_run = next(
            workout
            for workout in self.store.get_training_plan(plan_id).workouts
            if workout.workout_type in {"tempo", "intervals", "marathon_pace"}
            and workout.scheduled_date > self.plan_start
        )
        assessment_date = key_run.scheduled_date - timedelta(days=2)
        self.store.record_recovery(
            assessment_date,
            subjective_fatigue=8,
            soreness=8,
        )
        first = self.store.evaluate_training_plan(plan_id, assessment_date)
        recommendation = next(
            item for item in first.pending_recommendations
            if item.scheduled_date == key_run.scheduled_date
        )

        self.store.resolve_recommendation(recommendation.recommendation_id, "reject")
        second = self.store.evaluate_training_plan(plan_id, assessment_date)
        current = self.store.get_training_plan(plan_id)

        self.assertFalse(
            any(item.workout_id == key_run.workout_id for item in second.pending_recommendations)
        )
        self.assertEqual(
            next(w for w in current.workouts if w.workout_id == key_run.workout_id).workout_type,
            key_run.workout_type,
        )


if __name__ == "__main__":
    unittest.main()
