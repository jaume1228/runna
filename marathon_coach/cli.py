import argparse
from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path
import sys
from typing import Sequence

from .adaptive import AdaptiveEvaluation, RecommendationResolution
from .fit_import import import_fit_file
from .garmin_sync import GarminSyncError, sync_garmin_activities
from .models import Activity, SPORT_TYPES, STRENGTH_TYPES
from .performance import MarathonAssessment
from .recovery import MUSCLE_GROUPS, RecoveryMetric, RecoveryReport
from .storage import ActivityStore
from .training import StoredTrainingPlan, TrainingPreferences
from .workouts import format_steps


def _datetime(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use an ISO timestamp, e.g. 2026-12-03T08:30:00") from exc


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use an ISO date, e.g. 2026-11-30") from exc


def _time_duration(value: str) -> int:
    parts = value.split(":")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("Use HH:MM:SS, e.g. 03:45:30")
    try:
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use HH:MM:SS, e.g. 03:45:30") from exc
    if hours < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise argparse.ArgumentTypeError("Use a valid non-negative HH:MM:SS duration")
    duration = hours * 3600 + minutes * 60 + seconds
    if duration <= 0:
        raise argparse.ArgumentTypeError("Duration must be greater than zero")
    return duration


def _positive_distance_km(value: str) -> float:
    try:
        distance = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Distance must be a positive number of kilometres") from exc
    if not isfinite(distance) or distance <= 0:
        raise argparse.ArgumentTypeError("Distance must be a positive, finite number of kilometres")
    if round(distance * 1000) <= 0:
        raise argparse.ArgumentTypeError("Distance must be at least one metre")
    return distance


def _weekday(value: str) -> int:
    weekdays = {
        "mon": 0, "monday": 0,
        "tue": 1, "tues": 1, "tuesday": 1,
        "wed": 2, "wednesday": 2,
        "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
        "fri": 4, "friday": 4,
        "sat": 5, "saturday": 5,
        "sun": 6, "sunday": 6,
    }
    weekday = weekdays.get(value.strip().lower())
    if weekday is None:
        raise argparse.ArgumentTypeError(
            "Use a weekday name such as Mon, Tue, Wed, Thu, Fri, Sat, or Sun"
        )
    return weekday


def _weekday_list(value: str) -> tuple[int, ...]:
    if value.strip().lower() in {"none", "-"}:
        return ()
    try:
        days = tuple(_weekday(part) for part in value.split(","))
    except argparse.ArgumentTypeError:
        raise
    if len(set(days)) != len(days):
        raise argparse.ArgumentTypeError("Do not list the same weekday more than once")
    return days


def _format_pace(seconds_per_km: float | None) -> str:
    if seconds_per_km is None:
        return "-"
    minutes, seconds = divmod(round(seconds_per_km), 60)
    return f"{minutes}:{seconds:02d}"


def _format_duration(duration_seconds: int | None) -> str:
    if duration_seconds is None:
        return "-"
    hours, remainder = divmod(duration_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _print_marathon_assessment(assessment: MarathonAssessment) -> None:
    print(f"Marathon readiness evidence as of {assessment.assessment_date.isoformat()}")
    if assessment.race_name is None:
        print("No marathon goal configured.")
    else:
        race_date = (
            "date unavailable"
            if assessment.race_date is None
            else assessment.race_date.isoformat()
        )
        print(
            f"Goal: {assessment.race_name} on {race_date} "
            f"at {_format_duration(assessment.target_time_seconds)} "
            f"({_format_pace(assessment.target_pace_seconds_per_km)} /km)"
        )
        if assessment.days_to_race is not None:
            if assessment.days_to_race >= 0:
                print(f"Days to race: {assessment.days_to_race}")
            else:
                print(f"Race date passed {abs(assessment.days_to_race)} day(s) ago.")

    result = assessment.latest_result
    if result is None:
        print("Current performance potential: unavailable; add a race result or time trial.")
    else:
        print(
            f"Latest result: {result.event_name} ({result.event_type}), "
            f"{result.distance_m / 1000:.2f} km in {_format_duration(result.duration_seconds)} "
            f"on {result.result_date.isoformat()} ({result.age_days} days ago)."
        )
        print(
            f"Current marathon performance estimate: "
            f"{_format_duration(result.projected_marathon_seconds)} "
            f"(Riegel exponent {assessment.riegel_exponent:.2f}; estimate, not a guarantee)."
        )

    if assessment.target_gap_seconds is not None:
        gap = assessment.target_gap_seconds
        if gap > 0:
            print(f"Current estimate is {_format_duration(gap)} slower than the target.")
        elif gap < 0:
            print(f"Current estimate is {_format_duration(abs(gap))} faster than the target.")
        else:
            print("Current estimate matches the target.")

    endurance = assessment.endurance
    print("\nRunning endurance evidence: 8 completed weeks before the current week")
    known_distance = (
        "not recorded"
        if endurance.known_distance_m is None
        else f"{endurance.known_distance_m / 1000:.1f} km"
    )
    print(
        f"Weeks with recorded runs: {endurance.weeks_with_runs}/"
        f"{len(endurance.complete_weeks)}; runs: {endurance.total_runs}; "
        f"known distance: {known_distance}"
    )
    if endurance.average_weekly_distance_m is None:
        print("Average weekly distance: unavailable (no complete distance history).")
    else:
        print(
            f"Average weekly distance: "
            f"{endurance.average_weekly_distance_m / 1000:.1f} km"
        )
    if endurance.missing_distance_runs:
        print(f"Distance missing for {endurance.missing_distance_runs} run(s).")
    if endurance.longest_run_m is None:
        print("Longest recorded run in the period: unavailable.")
    else:
        longest_run_date = (
            "date unavailable"
            if endurance.longest_run_date is None
            else endurance.longest_run_date.isoformat()
        )
        print(
            f"Longest recorded run in the period: {endurance.longest_run_m / 1000:.1f} km "
            f"on {longest_run_date}."
        )
    current_distance = (
        "-"
        if endurance.current_week_distance_m is None
        else f"{endurance.current_week_distance_m / 1000:.1f} km"
    )
    current_longest = (
        "-"
        if endurance.current_week_longest_known_run_m is None
        else f"{endurance.current_week_longest_known_run_m / 1000:.1f} km"
    )
    print(
        f"Current week to date: {endurance.current_week_run_count} run(s), "
        f"{current_distance}; missing distances: "
        f"{endurance.current_week_missing_distance_runs}; longest known run: "
        f"{current_longest}."
    )
    print("Completed-week mileage and longest known run (* means incomplete mileage):")
    for week in endurance.complete_weeks:
        distance = "-" if week.distance_m is None else f"{week.distance_m / 1000:.1f} km"
        if week.missing_distance_runs and distance != "-":
            distance += "*"
        longest = (
            "-"
            if week.longest_known_run_m is None
            else f"{week.longest_known_run_m / 1000:.1f} km"
        )
        print(
            f"  {week.week_start.isoformat()}: {week.run_count} run(s), {distance}, "
            f"longest {longest}, "
            f"{week.missing_distance_runs} missing distance(s)"
        )
    print(f"\nFuture target feasibility: {assessment.future_projection_note}")


def _print_training_plan(plan: StoredTrainingPlan) -> None:
    print(f"Training plan {plan.plan_id}")
    print(
        f"Goal: {plan.race_name} on {plan.race_date.isoformat()} "
        f"at {_format_duration(plan.target_time_seconds)}"
    )
    print(
        f"Start: {plan.start_date.isoformat()}; current weekly baseline "
        f"{plan.baseline_weekly_km:.1f} km; current longest run "
        f"{plan.baseline_longest_run_km:.1f} km (baseline: {plan.baseline_source})."
    )
    print(f"Planned entries: {len(plan.workouts)} (includes rest days and race day)")
    current_week = None
    for workout in plan.workouts:
        week_start = workout.scheduled_date - timedelta(days=workout.scheduled_date.weekday())
        if week_start != current_week:
            current_week = week_start
            print(f"\nWeek of {week_start.isoformat()}")
        distance = (
            "-"
            if workout.distance_target_km is None
            else f"{workout.distance_target_km:.1f} km"
        )
        duration = (
            "-"
            if workout.duration_target_min is None
            else f"{workout.duration_target_min:.0f} min"
        )
        pace = "-" if workout.pace_target is None else workout.pace_target
        print(
            f"  {workout.scheduled_date.isoformat()} {workout.phase:<18} "
            f"{workout.sport_type:<9} {workout.workout_type:<16} "
            f"{distance:>8} {duration:>8} {workout.intensity_target:<20} "
            f"{workout.status:<10} pace {pace}"
        )
        print(f"    {workout.description}")
        for line in format_steps(list(workout.steps)):
            print(f"      {line}")(result: AdaptiveEvaluation) -> None:
    print(f"Adaptive review for plan {result.plan_id} on {result.assessment_date.isoformat()}")
    print(f"New activity matches: {result.matched_activity_count}")
    for match in result.matched_workouts:
        comparisons: list[str] = []
        if match.planned_distance_m is not None:
            actual_distance = (
                "-"
                if match.actual_distance_m is None
                else f"{match.actual_distance_m / 1000:.1f} km"
            )
            comparisons.append(
                f"distance {match.planned_distance_m / 1000:.1f} km planned, "
                f"{actual_distance} actual"
            )
        if match.planned_duration_seconds is not None:
            comparisons.append(
                f"duration {_format_duration(match.planned_duration_seconds)} planned, "
                f"{_format_duration(match.actual_duration_seconds)} actual"
            )
        comparison = (
            "within tolerance"
            if match.completed_as_planned is True
            else (
                "outside tolerance"
                if match.completed_as_planned is False
                else "insufficient metrics to compare"
            )
        )
        rpe = "-" if match.session_rpe is None else f"{match.session_rpe:g}/10"
        print(
            f"  {match.scheduled_date.isoformat()} {match.sport_type} "
            f"{match.workout_type}: {'; '.join(comparisons) or 'no numeric target'}; "
            f"RPE {rpe}; {comparison}."
        )
    print(f"Ambiguous match groups: {result.ambiguous_match_count}")
    print(f"Unmatched completed activities: {result.unmatched_activity_count}")
    print(
        f"Past workouts still unmatched: {result.unmatched_past_workout_count} "
        "(left unchanged; no make-up sessions added)"
    )
    if not result.pending_recommendations:
        print("No pending adjustments.")
        return
    print("Pending recommendations (not applied):")
    for recommendation in result.pending_recommendations:
        print(
            f"- {recommendation.recommendation_id}: "
            f"{recommendation.scheduled_date.isoformat()} "
            f"{recommendation.original_workout_type} -> "
            f"{recommendation.proposed_workout_type} ({recommendation.action})"
        )
        for reason in recommendation.reasons:
            print(f"    {reason}")


def _print_recommendation_resolution(result: RecommendationResolution) -> None:
    if result.decision == "accepted":
        print(
            f"Accepted {result.action} recommendation {result.recommendation_id}; "
            "the future plan was updated."
        )
    else:
        print(f"Rejected recommendation {result.recommendation_id}; the plan is unchanged.")


def _muscle_group_weight(value: str) -> tuple[str, float]:
    try:
        group, weight_text = value.split(":", 1)
        weight = float(weight_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Use muscle-group:weight, e.g. quadriceps:1.0"
        ) from exc
    group = group.strip().lower()
    if group not in MUSCLE_GROUPS:
        raise argparse.ArgumentTypeError(
            f"Choose a muscle group from: {', '.join(sorted(MUSCLE_GROUPS))}"
        )
    if not 0 < weight <= 1:
        raise argparse.ArgumentTypeError("Contribution weight must be greater than 0 and at most 1")
    return group, weight


def _format_metric(metric: RecoveryMetric, minimum_baseline_observations: int) -> str:
    value = metric.value
    if value is None:
        return "not recorded"
    if metric.unit == "min":
        current = f"{value:.0f} min"
    elif metric.unit == "source units":
        current = f"{value:.1f}"
    else:
        current = f"{value:.1f} {metric.unit}"

    details: list[str] = []
    if metric.source is not None:
        source = metric.source
        if metric.measurement_type is not None:
            source = f"{metric.measurement_type}, {source}"
        details.append(source)
    if metric.baseline is None:
        details.append(
            f"baseline pending ({metric.baseline_observations}/"
            f"{minimum_baseline_observations} prior observations)"
        )
    else:
        if metric.unit == "min":
            baseline = f"{metric.baseline:.0f} min"
        elif metric.unit == "source units":
            baseline = f"{metric.baseline:.1f}"
        else:
            baseline = f"{metric.baseline:.1f} {metric.unit}"
        change = (
            f"{metric.difference_percent:+.1f}%"
            if metric.difference_percent is not None
            else (
                f"{metric.difference:+.1f} {metric.unit}"
                if metric.difference is not None
                else "change unavailable"
            )
        )
        details.append(
            f"28-day median {baseline}, change {change}, "
            f"n={metric.baseline_observations}"
        )
    return f"{current} ({'; '.join(details)})" if details else current


def _print_recovery_report(report: RecoveryReport) -> None:
    print(f"Recovery and training state for {report.assessment_date.isoformat()}")
    if not report.has_observation:
        print("No recovery observations recorded for this date.")
    print(
        f"Personal baselines use the preceding {report.baseline_window_days} days "
        f"and require {report.minimum_baseline_observations} matching observations."
    )
    for metric in report.metrics:
        print(
            f"{metric.name}: "
            f"{_format_metric(metric, report.minimum_baseline_observations)}"
        )

    print("\nTraining load (separate estimates; not a readiness score)")
    print("Dimension          Today   Acute EWMA   Chronic EWMA   Today scored   History scored")
    for load in report.loads:
        today = "-" if load.daily_load is None else f"{load.daily_load:.1f} {load.unit}"
        acute = "-" if load.acute_ewma is None else f"{load.acute_ewma:.1f} {load.unit}"
        chronic = "-" if load.chronic_ewma is None else f"{load.chronic_ewma:.1f} {load.unit}"
        today_coverage = f"{load.today_scored_sessions}/{load.today_total_sessions}"
        history_coverage = f"{load.scored_sessions}/{load.total_sessions}"
        print(
            f"{load.dimension:<18} {today:>12} {acute:>12} {chronic:>14} "
            f"{today_coverage:>14} {history_coverage:>15}"
        )

    if report.muscle_groups:
        print("\nEstimated muscle-group stress (exercise logs only)")
        print("Muscle group      Today (AU)   Acute EWMA   Chronic EWMA   Exercises")
        for group in report.muscle_groups:
            print(
                f"{group.muscle_group:<18} {group.daily_load:>10.1f} "
                f"{group.acute_ewma:>12.1f} {group.chronic_ewma:>14.1f} "
                f"{group.today_exercise_count}/{group.exercise_count}"
            )
    print(
        "Load EWMAs use 7-day and 42-day time constants; unscored sessions are "
        "excluded and shown in coverage."
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="marathon-coach")
    parser.add_argument("--database", default="runna.sqlite3", help="SQLite database path")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init-db", help="Create the local activity database")

    fit_parser = commands.add_parser("import-fit", help="Import a Garmin FIT file")
    fit_parser.add_argument("file", type=Path)

    garmin_parser = commands.add_parser(
        "garmin-sync",
        help="Sync Garmin Personal API activities for a date range",
    )
    garmin_parser.add_argument("--start-date", required=True, type=_date)
    garmin_parser.add_argument("--end-date", required=True, type=_date)

    manual_parser = commands.add_parser("add-activity", help="Add a manual activity")
    manual_parser.add_argument("--sport", required=True, choices=sorted(SPORT_TYPES))
    manual_parser.add_argument("--start-time", required=True, type=_datetime)
    manual_parser.add_argument("--duration-seconds", required=True, type=int)
    manual_parser.add_argument("--distance-m", type=float)
    manual_parser.add_argument("--elevation-gain-m", type=float)
    manual_parser.add_argument("--avg-hr", type=float)
    manual_parser.add_argument("--max-hr", type=float)
    manual_parser.add_argument("--avg-power", type=float)
    manual_parser.add_argument("--rpe", type=float)
    manual_parser.add_argument("--strength-type", choices=sorted(STRENGTH_TYPES))
    manual_parser.add_argument("--notes")

    exercise_parser = commands.add_parser(
        "add-exercise",
        help="Record a strength exercise and its muscle-group contributions",
    )
    exercise_parser.add_argument("activity_id")
    exercise_parser.add_argument("--name", required=True)
    exercise_parser.add_argument("--sets", required=True, type=int)
    exercise_parser.add_argument("--reps", required=True, type=int)
    exercise_parser.add_argument("--rpe", required=True, type=float)
    exercise_parser.add_argument("--weight-kg", type=float)
    exercise_parser.add_argument(
        "--muscle-group",
        action="append",
        type=_muscle_group_weight,
        required=True,
        metavar="GROUP:WEIGHT",
    )

    rpe_parser = commands.add_parser("set-rpe", help="Record RPE for an imported or manual activity")
    rpe_parser.add_argument("activity_id")
    rpe_parser.add_argument("--rpe", required=True, type=float)

    hr_parser = commands.add_parser(
        "set-heart-rate-profile",
        help="Set personal resting and maximum heart rates for HR-reserve load estimates",
    )
    hr_parser.add_argument("--max-hr", required=True, type=float)
    hr_parser.add_argument("--resting-hr", required=True, type=float)

    recovery_parser = commands.add_parser(
        "record-recovery",
        help="Record daily HRV, resting HR, sleep, fatigue, or soreness",
    )
    recovery_parser.add_argument("--date", required=True, type=_date)
    recovery_parser.add_argument("--hrv", type=float)
    recovery_parser.add_argument("--hrv-type")
    recovery_parser.add_argument("--hrv-source")
    recovery_parser.add_argument("--resting-hr", type=float)
    recovery_parser.add_argument("--resting-hr-source")
    recovery_parser.add_argument("--sleep-duration-min", type=int)
    recovery_parser.add_argument("--sleep-duration-source")
    recovery_parser.add_argument("--sleep-quality", type=float)
    recovery_parser.add_argument("--sleep-quality-source")
    recovery_parser.add_argument("--fatigue", type=float)
    recovery_parser.add_argument("--soreness", type=float)

    report_parser = commands.add_parser(
        "recovery-report",
        help="Show personal recovery baselines and recent training-load estimates",
    )
    report_parser.add_argument("--date", required=True, type=_date)

    goal_parser = commands.add_parser(
        "set-marathon-goal",
        help="Set the target marathon, date, and finish time",
    )
    goal_parser.add_argument("--race-name", required=True)
    goal_parser.add_argument("--race-date", required=True, type=_date)
    goal_parser.add_argument("--target-time", required=True, type=_time_duration)

    result_parser = commands.add_parser(
        "add-race-result",
        help="Record a race or time-trial result for performance estimates",
    )
    result_parser.add_argument("--date", required=True, type=_date)
    result_parser.add_argument("--event-name", required=True)
    result_parser.add_argument("--event-type", required=True, choices=["race", "time_trial"])
    result_parser.add_argument("--distance-km", required=True, type=_positive_distance_km)
    result_parser.add_argument("--time", required=True, type=_time_duration)

    readiness_parser = commands.add_parser(
        "marathon-readiness",
        help="Compare current race-derived performance with goal and endurance evidence",
    )
    readiness_parser.add_argument("--date", required=True, type=_date)

    plan_parser = commands.add_parser(
        "generate-plan",
        help="Generate and save a rule-based marathon training plan",
    )
    plan_parser.add_argument("--start-date", required=True, type=_date)
    plan_parser.add_argument("--running-days", required=True, type=_weekday_list)
    plan_parser.add_argument("--long-run-day", required=True, type=_weekday)
    plan_parser.add_argument("--quality-day", type=_weekday)
    plan_parser.add_argument("--lower-strength-days", type=_weekday_list, default=())
    plan_parser.add_argument("--upper-strength-days", type=_weekday_list, default=())
    plan_parser.add_argument("--hiit-days", type=_weekday_list, default=())
    plan_parser.add_argument("--swim-days", type=_weekday_list, default=())
    plan_parser.add_argument("--starting-weekly-km", type=_positive_distance_km)
    plan_parser.add_argument("--current-longest-run-km", type=_positive_distance_km)

    show_plan_parser = commands.add_parser(
        "show-plan",
        help="Display a saved training plan",
    )
    show_plan_parser.add_argument("--plan-id", required=True)

    adapt_parser = commands.add_parser(
        "adapt-plan",
        help="Match completed sessions and create explainable pending recommendations",
    )
    adapt_parser.add_argument("--plan-id", required=True)
    adapt_parser.add_argument("--date", required=True, type=_date)

    resolve_parser = commands.add_parser(
        "resolve-recommendation",
        help="Accept or reject a pending workout adjustment",
    )
    resolve_parser.add_argument("--recommendation-id", required=True)
    resolve_parser.add_argument("--decision", required=True, choices=["accept", "reject"])

    summary_parser = commands.add_parser("weekly-summary", help="Summarise activity for a Monday-starting week")
    summary_parser.add_argument("--week-start", required=True, type=_date)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = ActivityStore(args.database)
    store.initialize()

    if args.command == "init-db":
        print(f"Database ready: {args.database}")
    elif args.command == "import-fit":
        result = import_fit_file(store, args.file)
        print(f"Imported {result.imported_count} session(s); skipped {result.duplicate_count} duplicate(s).")
    elif args.command == "garmin-sync":
        try:
            result = sync_garmin_activities(store, args.start_date, args.end_date)
        except (GarminSyncError, ValueError) as exc:
            print(f"Garmin sync failed: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(
            f"Listed {result.listed_activities} activities; "
            f"downloaded {result.downloaded_activities}; "
            f"imported {result.imported_sessions} session(s); "
            f"duplicates {result.duplicate_sessions}; "
            f"skipped already-synced activities {result.skipped_existing_activities}."
        )
    elif args.command == "add-activity":
        activity = Activity(
            sport_type=args.sport,
            start_time=args.start_time,
            duration_seconds=args.duration_seconds,
            distance_m=args.distance_m,
            elevation_gain_m=args.elevation_gain_m,
            avg_hr=args.avg_hr,
            max_hr=args.max_hr,
            avg_power=args.avg_power,
            session_rpe=args.rpe,
            notes=args.notes,
            strength_type=args.strength_type,
        )
        result = store.add_activity(activity)
        status = "Added" if result.created else "Already recorded"
        print(f"{status}: {result.activity_id}")
    elif args.command == "add-exercise":
        muscle_group_weights = dict(args.muscle_group)
        if len(muscle_group_weights) != len(args.muscle_group):
            raise ValueError("A muscle group can be listed only once per exercise")
        exercise_id = store.add_strength_exercise(
            args.activity_id,
            args.name,
            args.sets,
            args.reps,
            args.rpe,
            muscle_group_weights,
            args.weight_kg,
        )
        print(f"Added strength exercise: {exercise_id}")
    elif args.command == "set-rpe":
        store.update_session_rpe(args.activity_id, args.rpe)
        print(f"Recorded RPE for {args.activity_id}.")
    elif args.command == "set-heart-rate-profile":
        store.set_heart_rate_profile(args.max_hr, args.resting_hr)
        print(
            "Saved heart-rate profile "
            f"(resting {args.resting_hr:g} bpm, maximum {args.max_hr:g} bpm)."
        )
    elif args.command == "record-recovery":
        store.record_recovery(
            args.date,
            hrv=args.hrv,
            hrv_type=args.hrv_type,
            hrv_source=args.hrv_source,
            resting_hr=args.resting_hr,
            resting_hr_source=args.resting_hr_source,
            sleep_duration_min=args.sleep_duration_min,
            sleep_duration_source=args.sleep_duration_source,
            sleep_quality=args.sleep_quality,
            sleep_quality_source=args.sleep_quality_source,
            subjective_fatigue=args.fatigue,
            soreness=args.soreness,
        )
        print(f"Saved recovery observations for {args.date.isoformat()}.")
    elif args.command == "recovery-report":
        _print_recovery_report(store.get_recovery_report(args.date))
    elif args.command == "set-marathon-goal":
        store.set_marathon_goal(
            args.race_name,
            args.race_date,
            args.target_time,
        )
        print(
            f"Saved goal for {args.race_name} on {args.race_date.isoformat()} "
            f"at {_format_duration(args.target_time)}."
        )
    elif args.command == "add-race-result":
        result = store.add_race_result(
            args.date,
            args.event_name,
            args.event_type,
            round(args.distance_km * 1000),
            args.time,
        )
        status = "Added" if result.created else "Already recorded"
        print(f"{status} race result: {result.result_id}")
    elif args.command == "marathon-readiness":
        _print_marathon_assessment(store.get_marathon_assessment(args.date))
    elif args.command == "generate-plan":
        preferences = TrainingPreferences(
            running_days=args.running_days,
            long_run_day=args.long_run_day,
            quality_day=args.quality_day,
            lower_strength_days=args.lower_strength_days,
            upper_strength_days=args.upper_strength_days,
            hiit_days=args.hiit_days,
            swim_days=args.swim_days,
        )
        result = store.generate_training_plan(
            args.start_date,
            preferences,
            args.starting_weekly_km,
            args.current_longest_run_km,
        )
        print(
            f"Saved plan {result.plan_id} with {result.workout_count} entries. "
            f"Baseline: {result.baseline_weekly_km:.1f} km/week, "
            f"long run {result.baseline_longest_run_km:.1f} km ({result.baseline_source})."
        )
        print(f"View it with: python -m marathon_coach show-plan --plan-id {result.plan_id}")
    elif args.command == "show-plan":
        _print_training_plan(store.get_training_plan(args.plan_id))
    elif args.command == "adapt-plan":
        _print_adaptive_evaluation(
            store.evaluate_training_plan(args.plan_id, args.date)
        )
    elif args.command == "resolve-recommendation":
        _print_recommendation_resolution(
            store.resolve_recommendation(
                args.recommendation_id,
                args.decision,
            )
        )
    elif args.command == "weekly-summary":
        summary = store.get_weekly_summary(args.week_start)
        print(f"Week starting {summary.week_start.isoformat()}")
        if not summary.sports:
            print("No activities recorded.")
            return
        print(
            "Sport       Sessions  Duration (min)  Distance (km)  Pace (/km) "
            "Avg HR  RPE load (AU)  HRR load (AU)"
        )
        for sport in summary.sports:
            distance = "-" if sport.distance_m is None else f"{sport.distance_m / 1000:.1f}"
            if sport.distance_missing_count and distance != "-":
                distance += "*"
            pace = _format_pace(sport.average_pace_seconds_per_km)
            average_hr = "-" if sport.average_hr is None else f"{sport.average_hr:.0f}"
            rpe_load = "-" if sport.session_rpe_load_au is None else f"{sport.session_rpe_load_au:.1f}"
            hrr_load = "-" if sport.hrr_load_au is None else f"{sport.hrr_load_au:.1f}"
            print(
                f"{sport.sport_type:<11} {sport.session_count:>8} "
                f"{sport.duration_seconds / 60:>14.1f} {distance:>14} {pace:>10} "
                f"{average_hr:>6} {rpe_load:>14} {hrr_load:>14}"
            )
        total_load = "-" if summary.session_rpe_load_au is None else f"{summary.session_rpe_load_au:.1f}"
        total_hrr_load = "-" if summary.hrr_load_au is None else f"{summary.hrr_load_au:.1f}"
        print(
            f"{'TOTAL':<11} {summary.session_count:>8} "
            f"{summary.duration_seconds / 60:>14.1f} {'-':>14} {'-':>10} "
            f"{'-':>6} {total_load:>14} {total_hrr_load:>14}"
        )
        if not summary.heart_rate_profile_configured:
            print("Set a heart-rate profile to calculate HRR load estimates.")
        if any(sport.distance_missing_count for sport in summary.sports):
            print("* Distance totals omit activities without a recorded distance.")
        unscored = sum(sport.unscored_hr_session_count for sport in summary.sports)
        if summary.heart_rate_profile_configured and unscored:
            print(f"HRR load omitted for {unscored} session(s) without usable average HR.")
