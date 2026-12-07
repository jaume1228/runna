import hashlib
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

import streamlit as st
from fitparse import FitParseError

from marathon_coach.fit_import import parse_fit_content
from marathon_coach.garmin_sync import GarminSyncError, sync_garmin_activities
from marathon_coach.models import Activity, SPORT_TYPES, STRENGTH_TYPES
from marathon_coach.recovery import MUSCLE_GROUPS
from marathon_coach.storage import (
    ActivityRecord,
    ActivityStore,
    TrainingPlanOption,
)
from marathon_coach.training import StoredTrainingPlan, TrainingPreferences
from marathon_coach.workouts import format_steps

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_DAY_INDEX = {day: index for index, day in enumerate(_WEEKDAYS)}


def _flash_success(message: str) -> None:
    st.session_state["runna_flash_success"] = message
    st.rerun()


def _format_duration(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _parse_duration(value: str) -> int:
    parts = value.split(":")
    if len(parts) != 3:
        raise ValueError("Use HH:MM:SS, for example 03:45:00")
    try:
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError("Use HH:MM:SS, for example 03:45:00") from exc
    if hours < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise ValueError("Enter a valid non-negative HH:MM:SS duration")
    duration = hours * 3600 + minutes * 60 + seconds
    if duration <= 0:
        raise ValueError("Duration must be greater than zero")
    return duration


def _optional_float(value: str, label: str) -> float | None:
    if not value.strip():
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a number") from exc


def _optional_int(value: str, label: str) -> int | None:
    if not value.strip():
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a whole number") from exc


def _format_km(metres: float | None) -> str:
    return "-" if metres is None else f"{metres / 1000:.1f} km"


def _plan_label(plan: TrainingPlanOption) -> str:
    return f"{plan.race_name} · {plan.race_date.isoformat()} · {plan.plan_id[:8]}"


def _activity_rows(records: tuple[ActivityRecord, ...]) -> list[dict[str, object]]:
    return [
        {
            "Date": record.start_time.strftime("%Y-%m-%d %H:%M"),
            "Sport": record.sport_type,
            "Duration (min)": round(record.duration_seconds / 60, 1),
            "Distance (km)": (
                None if record.distance_m is None else round(record.distance_m / 1000, 2)
            ),
            "Avg HR": record.avg_hr,
            "RPE": record.session_rpe,
            "Strength": record.strength_type,
        }
        for record in records
    ]


def _workout_rows(plan: StoredTrainingPlan) -> list[dict[str, object]]:
    return [
        {
            "Date": workout.scheduled_date.isoformat(),
            "Phase": workout.phase,
            "Sport": workout.sport_type,
            "Workout": workout.workout_type,
            "Distance (km)": workout.distance_target_km,
            "Duration (min)": workout.duration_target_min,
            "Intensity": workout.intensity_target,
            "Pace": workout.pace_target,
            "Status": workout.status,
            "Description": workout.description,
            "Session": " · ".join(line.strip() for line in format_steps(list(workout.steps))),
        }
        for workout in plan.workouts
    ]


def _render_overview(store: ActivityStore, today: date, plan_id: str | None) -> None:
    st.header("This week")
    week_start = today - timedelta(days=today.weekday())
    summary = store.get_weekly_summary(week_start)
    running = next((sport for sport in summary.sports if sport.sport_type == "running"), None)
    columns = st.columns(4)
    columns[0].metric(
        "Running distance",
        "-" if running is None or running.distance_m is None else f"{running.distance_m / 1000:.1f} km",
    )
    columns[1].metric("Sessions", summary.session_count)
    columns[2].metric(
        "Session-RPE load",
        "-" if summary.session_rpe_load_au is None else f"{summary.session_rpe_load_au:.0f} AU",
    )
    columns[3].metric(
        "HRR load",
        "-" if summary.hrr_load_au is None else f"{summary.hrr_load_au:.1f} AU",
    )
    if running is not None and running.distance_missing_count:
        st.caption(
            f"Running distance is partial: {running.distance_missing_count} session(s) have no distance."
        )

    st.subheader("Today's plan")
    if plan_id is None:
        st.info("No training plan yet. Set a marathon goal and generate a plan in the Plan & calendar tab.")
    else:
        plan = store.get_training_plan(plan_id)
        today_workouts = [
            workout for workout in plan.workouts if workout.scheduled_date == today
        ]
        if today_workouts:
            st.dataframe(
                [
                    {
                        "Sport": workout.sport_type,
                        "Workout": workout.workout_type,
                        "Distance (km)": workout.distance_target_km,
                        "Duration (min)": workout.duration_target_min,
                        "Intensity": workout.intensity_target,
                        "Status": workout.status,
                    }
                    for workout in today_workouts
                ],
                hide_index=True,
            )
        else:
            st.caption("No session scheduled for today.")

    st.subheader("Recent activity")
    activities = store.list_activities(today - timedelta(days=13), today)
    if activities:
        st.dataframe(_activity_rows(activities), hide_index=True)
    else:
        st.info("No activities recorded in the last 14 days.")


def _render_fitness(store: ActivityStore, today: date) -> None:
    st.header("Fitness and marathon assessment")
    assessment = store.get_marathon_assessment(today)
    if assessment.race_name is None:
        st.info("Set a marathon goal in Settings to compare performance with a target.")
    elif assessment.target_time_seconds is not None:
        columns = st.columns(3)
        columns[0].metric("Target", _format_duration(assessment.target_time_seconds))
        columns[1].metric(
            "Race date",
            "-" if assessment.race_date is None else assessment.race_date.isoformat(),
        )
        columns[2].metric(
            "Days to race",
            "-" if assessment.days_to_race is None else assessment.days_to_race,
        )

    if assessment.latest_result is None:
        st.info("Add a race result or time trial in the CLI to calculate a current performance estimate.")
    else:
        result = assessment.latest_result
        columns = st.columns(3)
        columns[0].metric(
            "Current marathon estimate",
            _format_duration(result.projected_marathon_seconds),
        )
        columns[1].metric(
            "Latest result",
            f"{result.distance_m / 1000:.1f} km · {_format_duration(result.duration_seconds)}",
        )
        columns[2].metric(
            "Current estimate age",
            f"{result.age_days} days",
        )
        if assessment.target_gap_seconds is not None:
            st.caption(
                f"Current estimate vs target: "
                f"{_format_duration(abs(assessment.target_gap_seconds))} "
                f"{'slower' if assessment.target_gap_seconds > 0 else 'faster'} than target. "
                "This is not a future-training prediction."
            )

    endurance = assessment.endurance
    columns = st.columns(4)
    columns[0].metric(
        "Recorded running weeks",
        f"{endurance.weeks_with_runs}/{len(endurance.complete_weeks)}",
    )
    columns[1].metric(
        "Longest known run",
        "-" if endurance.longest_run_m is None else _format_km(endurance.longest_run_m),
    )
    columns[2].metric(
        "Average weekly distance",
        (
            "-"
            if endurance.average_weekly_distance_m is None
            else _format_km(endurance.average_weekly_distance_m)
        ),
    )
    columns[3].metric(
        "Current week to date",
        "-" if endurance.current_week_distance_m is None else _format_km(endurance.current_week_distance_m),
    )

    chart_data: dict[str, list[object]] = {
        "Week": [week.week_start.isoformat() for week in endurance.complete_weeks]
    }
    weekly_distances = [
        None if week.distance_m is None else week.distance_m / 1000
        for week in endurance.complete_weeks
    ]
    longest_runs = [
        None
        if week.longest_known_run_m is None
        else week.longest_known_run_m / 1000
        for week in endurance.complete_weeks
    ]
    if endurance.known_distance_m is not None:
        chart_data["Weekly distance (km)"] = weekly_distances
    if sum(value is not None for value in longest_runs) >= 2:
        chart_data["Longest run (km)"] = longest_runs
    if "Weekly distance (km)" in chart_data:
        st.subheader("Eight completed weeks")
        st.bar_chart(chart_data, x="Week", y="Weekly distance (km)")
    if "Longest run (km)" in chart_data:
        st.subheader("Longest known run by week")
        st.bar_chart(chart_data, x="Week", y="Longest run (km)")
    if len(chart_data) == 1:
        st.info("No completed-week running history to chart.")
    if endurance.missing_distance_runs:
        st.caption(
            f"{endurance.missing_distance_runs} run(s) have unknown distance; "
            "the average weekly distance is withheld when the period is incomplete."
        )
    st.caption(
        f"Riegel estimate uses exponent {assessment.riegel_exponent:.2f}; "
        "it is a rough current-performance estimate, not a guarantee."
    )


def _render_recovery(store: ActivityStore, today: date) -> None:
    st.header("Recovery")
    report = store.get_recovery_report(today)
    if not report.has_observation:
        st.info("No recovery observations recorded for today.")
    st.caption(
        f"Baselines use the previous {report.baseline_window_days} days and require "
        f"{report.minimum_baseline_observations} matching observations."
    )
    st.dataframe(
        [
            {
                "Metric": metric.name,
                "Today": metric.value,
                "Unit": metric.unit,
                "Source": metric.source,
                "Type": metric.measurement_type,
                "Baseline": metric.baseline,
                "Change": (
                    None
                    if metric.difference_percent is None
                    else f"{metric.difference_percent:+.1f}%"
                ),
                "Baseline n": metric.baseline_observations,
            }
            for metric in report.metrics
        ],
        hide_index=True,
    )

    st.subheader("Separate training-load estimates")
    st.dataframe(
        [
            {
                "Dimension": load.dimension,
                "Today": load.daily_load,
                "Acute EWMA": load.acute_ewma,
                "Chronic EWMA": load.chronic_ewma,
                "Unit": load.unit,
                "Today's coverage": f"{load.today_scored_sessions}/{load.today_total_sessions}",
                "History coverage": f"{load.scored_sessions}/{load.total_sessions}",
            }
            for load in report.loads
        ],
        hide_index=True,
    )
    if report.muscle_groups:
        st.subheader("Exercise-logged muscle-group stress")
        st.dataframe(
            [
                {
                    "Muscle group": group.muscle_group,
                    "Today (AU)": group.daily_load,
                    "Acute EWMA": group.acute_ewma,
                    "Chronic EWMA": group.chronic_ewma,
                    "Exercises": f"{group.today_exercise_count}/{group.exercise_count}",
                }
                for group in report.muscle_groups
            ],
            hide_index=True,
        )

    observations = store.list_recovery_observations(today - timedelta(days=27), today)
    hrv_source = next(
        (
            (record.hrv_type, record.hrv_source)
            for record in reversed(observations)
            if record.hrv is not None
        ),
        None,
    )
    if hrv_source is not None:
        hrv_records = [
            record
            for record in observations
            if record.hrv is not None
            and (record.hrv_type, record.hrv_source) == hrv_source
        ]
        if hrv_records:
            st.subheader(f"HRV history ({hrv_source[0]}, {hrv_source[1]})")
            st.bar_chart(
                {
                    "Date": [record.observation_date.isoformat() for record in hrv_records],
                    "HRV": [record.hrv for record in hrv_records],
                },
                x="Date",
                y="HRV",
            )


def _render_plan_generator(
    store: ActivityStore,
    goal_exists: bool,
    today: date,
) -> None:
    st.subheader("Generate a plan")
    if not goal_exists:
        st.info("Set a marathon goal in Settings before generating a plan.")
        return
    days = list(_WEEKDAYS)
    offset = (7 - today.weekday()) % 7
    start_default = today + timedelta(days=offset)
    if start_default < today:
        start_default += timedelta(days=7)

    with st.form("generate_training_plan"):
        start_date = st.date_input("Plan start (Monday)", value=start_default)
        running_days = st.multiselect("Running days", options=days)
        long_run_options = ["Choose a day", *days]
        long_run_day_name = st.selectbox("Long-run day", options=long_run_options)
        quality_options = ["None", *days]
        quality_day_name = st.selectbox("Quality-run day", options=quality_options, index=0)
        lower_days = st.multiselect("Lower-body strength days", options=days)
        upper_days = st.multiselect("Upper-body strength days", options=days)
        hiit_days = st.multiselect("HIIT days", options=days)
        swim_days = st.multiselect("Swimming days", options=days)
        manual_baseline = st.checkbox("Enter a manual mileage baseline")
        baseline_columns = st.columns(2)
        starting_weekly_km = baseline_columns[0].text_input("Current weekly running (km)")
        longest_run_km = baseline_columns[1].text_input("Current longest run (km)")
        submitted = st.form_submit_button("Generate and save plan")

    if submitted:
        try:
            if long_run_day_name == "Choose a day":
                raise ValueError("Select the preferred long-run day")
            preferences = TrainingPreferences(
                running_days=tuple(_DAY_INDEX[day] for day in running_days),
                long_run_day=_DAY_INDEX[long_run_day_name],
                quality_day=(
                    None
                    if quality_day_name == "None"
                    else _DAY_INDEX[quality_day_name]
                ),
                lower_strength_days=tuple(_DAY_INDEX[day] for day in lower_days),
                upper_strength_days=tuple(_DAY_INDEX[day] for day in upper_days),
                hiit_days=tuple(_DAY_INDEX[day] for day in hiit_days),
                swim_days=tuple(_DAY_INDEX[day] for day in swim_days),
            )
            weekly_km = float(starting_weekly_km) if manual_baseline else None
            longest_km = float(longest_run_km) if manual_baseline else None
            result = store.generate_training_plan(
                start_date,
                preferences,
                weekly_km,
                longest_km,
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            _flash_success(
                f"Saved plan {result.plan_id}; baseline {result.baseline_weekly_km:.1f} km/week "
                f"({result.baseline_source})."
            )


def _render_plan(
    store: ActivityStore,
    plan: StoredTrainingPlan | None,
    today: date,
    goal_exists: bool,
) -> None:
    st.header("Training plan and calendar")
    if plan is not None:
        st.subheader(f"{plan.race_name} · race day {plan.race_date.isoformat()}")
        if st.button("Run adaptive review", key=f"adapt_{plan.plan_id}"):
            result = store.evaluate_training_plan(plan.plan_id, today)
            st.success(
                f"Matched {result.matched_activity_count} session(s); "
                f"{result.unmatched_activity_count} activity(ies) unmatched."
            )
            if result.ambiguous_match_count:
                st.warning(
                    f"{result.ambiguous_match_count} date/sport group(s) were ambiguous and left unmatched."
                )
            if result.unmatched_past_workout_count:
                st.info(
                    f"{result.unmatched_past_workout_count} past workout(s) remain unmatched; "
                    "no make-up sessions were added."
                )
            for match in result.matched_workouts:
                comparison = (
                    "within target tolerance"
                    if match.completed_as_planned is True
                    else (
                        "outside target tolerance"
                        if match.completed_as_planned is False
                        else "not enough metrics to compare"
                    )
                )
                st.write(
                    f"{match.scheduled_date}: {match.workout_type} — {comparison}; "
                    f"RPE {match.session_rpe if match.session_rpe is not None else 'not recorded'}"
                )
            if result.pending_recommendations:
                st.info(f"{len(result.pending_recommendations)} pending recommendation(s) need review.")

        st.dataframe(
            _workout_rows(store.get_training_plan(plan.plan_id)),
            hide_index=True,
        )

        pending = store.list_pending_recommendations(plan.plan_id)
        if pending:
            st.subheader("Pending recommendations")
            for recommendation in pending:
                with st.container(border=True):
                    st.write(
                        f"{recommendation.scheduled_date}: "
                        f"{recommendation.original_workout_type} → "
                        f"{recommendation.proposed_workout_type} ({recommendation.action})"
                    )
                    for reason in recommendation.reasons:
                        st.caption(reason)
                    accept_col, reject_col = st.columns(2)
                    if accept_col.button(
                        "Accept",
                        key=f"accept_{recommendation.recommendation_id}",
                    ):
                        try:
                            store.resolve_recommendation(
                                recommendation.recommendation_id,
                                "accept",
                            )
                        except ValueError as exc:
                            st.error(str(exc))
                        else:
                            _flash_success("Recommendation accepted; plan updated.")
                    if reject_col.button(
                        "Reject",
                        key=f"reject_{recommendation.recommendation_id}",
                    ):
                        store.resolve_recommendation(
                            recommendation.recommendation_id,
                            "reject",
                        )
                        _flash_success("Recommendation rejected; the plan is unchanged.")
    else:
        st.info("No saved plan selected.")
    _render_plan_generator(store, goal_exists, today)


def _render_fit_import(store: ActivityStore) -> None:
    st.subheader("Import Garmin FIT files")
    uploads = st.file_uploader(
        "Choose FIT files",
        type=["fit"],
        accept_multiple_files=True,
        key="fit_upload",
    )
    if st.button("Import selected FIT files", disabled=not uploads, key="import_fit"):
        for uploaded in uploads or []:
            content = uploaded.getvalue()
            digest = hashlib.sha256(content).hexdigest()
            try:
                activities = parse_fit_content(content, digest)
                result = store.import_fit_content(
                    content,
                    uploaded.name,
                    digest,
                    activities,
                )
            except (FitParseError, ValueError) as exc:
                st.error(f"{uploaded.name}: {exc}")
            else:
                st.success(
                    f"{uploaded.name}: imported {result.imported_count}; "
                    f"duplicate sessions {result.duplicate_count}."
                )


def _render_garmin_sync(store: ActivityStore, today: date) -> None:
    st.subheader("Sync Garmin Connect")
    st.caption(
        "Uses the Garmin Personal API for your own account. The key is read from "
        "GARMIN_PERSONAL_API_KEY or Garmin's local key file; it is not shown or saved in this app."
    )
    with st.form("garmin_sync"):
        start_date = st.date_input(
            "Activity start date",
            value=today - timedelta(days=7),
        )
        end_date = st.date_input("Activity end date", value=today)
        submitted = st.form_submit_button("Sync activities")
    if submitted:
        try:
            with st.spinner("Contacting Garmin and importing FIT activity files..."):
                result = sync_garmin_activities(store, start_date, end_date)
        except (GarminSyncError, ValueError) as exc:
            st.error(str(exc))
        else:
            _flash_success(
                f"Garmin sync complete: imported {result.imported_sessions} session(s); "
                f"skipped {result.skipped_existing_activities} already-synced activity(ies)."
            )


def _render_manual_activity(store: ActivityStore, today: date) -> None:
    st.subheader("Add a manual activity")
    sport_options = sorted(SPORT_TYPES)
    sport = st.selectbox(
        "Sport",
        sport_options,
        index=sport_options.index("running"),
        key="manual_activity_sport",
    )
    with st.form("manual_activity"):
        columns = st.columns(3)
        activity_date = columns[0].date_input("Date", value=today)
        activity_time = columns[1].time_input("Start time", value=time(8, 0))
        strength_type = (
            st.selectbox("Strength type", sorted(STRENGTH_TYPES))
            if sport == "strength"
            else None
        )
        duration_minutes = st.number_input("Duration (minutes)", min_value=1.0, value=45.0, step=1.0)
        distance_km = st.text_input("Distance (km, optional)")
        average_hr = st.text_input("Average HR (bpm, optional)")
        rpe = st.text_input("Session RPE (1–10, optional)")
        notes = st.text_input("Notes")
        submitted = st.form_submit_button("Save activity")

    if submitted:
        try:
            distance_value = _optional_float(distance_km, "Distance")
            activity = Activity(
                sport_type=sport,
                start_time=datetime.combine(activity_date, activity_time),
                duration_seconds=round(duration_minutes * 60),
                distance_m=None if distance_value is None else distance_value * 1000,
                avg_hr=_optional_float(average_hr, "Average HR"),
                session_rpe=_optional_float(rpe, "Session RPE"),
                strength_type=strength_type,
                notes=notes or None,
            )
            result = store.add_activity(activity)
        except ValueError as exc:
            st.error(str(exc))
        else:
            _flash_success(f"Saved activity {result.activity_id}.")


def _render_strength_exercise(store: ActivityStore, today: date) -> None:
    st.subheader("Log a strength exercise")
    strength_activities = tuple(
        record
        for record in store.list_activities(today - timedelta(days=90), today)
        if record.sport_type == "strength"
    )
    if not strength_activities:
        st.caption("Add a strength activity first, then attach exercise details.")
        return
    by_id = {record.activity_id: record for record in strength_activities}
    with st.form("strength_exercise"):
        activity_id = st.selectbox(
            "Strength session",
            list(by_id),
            format_func=lambda value: (
                f"{by_id[value].start_time:%Y-%m-%d} {by_id[value].strength_type} "
                f"({by_id[value].duration_seconds // 60} min)"
            ),
        )
        exercise_name = st.text_input("Exercise name")
        columns = st.columns(4)
        sets = columns[0].number_input("Sets", min_value=1, value=3, step=1)
        reps = columns[1].number_input("Reps", min_value=1, value=8, step=1)
        exercise_rpe = columns[2].number_input(
            "Exercise RPE",
            min_value=1.0,
            max_value=10.0,
            value=7.0,
            step=1.0,
        )
        weight_kg = st.text_input("Weight (kg, optional)")
        st.caption("Set a contribution weight from 0 to 1 for each muscle group involved.")
        group_weights: dict[str, float] = {}
        group_columns = st.columns(3)
        for index, group in enumerate(sorted(MUSCLE_GROUPS)):
            contribution = group_columns[index % len(group_columns)].number_input(
                f"{group} contribution",
                min_value=0.0,
                max_value=1.0,
                value=0.0,
                step=0.1,
                key=f"exercise_group_{group}",
            )
            if contribution > 0:
                group_weights[group] = contribution
        submitted = st.form_submit_button("Save exercise")
    if submitted:
        try:
            exercise_id = store.add_strength_exercise(
                activity_id,
                exercise_name,
                sets,
                reps,
                exercise_rpe,
                group_weights,
                _optional_float(weight_kg, "Weight"),
            )
        except (ValueError, LookupError) as exc:
            st.error(str(exc))
        else:
            _flash_success(f"Saved exercise {exercise_id}.")


def _render_race_result(store: ActivityStore, today: date) -> None:
    st.subheader("Record a race or time trial")
    with st.form("race_result"):
        result_date = st.date_input("Result date", value=today)
        event_name = st.text_input("Event name")
        event_type = st.selectbox("Result type", ("race", "time_trial"))
        distance_km = st.text_input("Distance (km)")
        duration = st.text_input("Finish time (HH:MM:SS)")
        submitted = st.form_submit_button("Save race result")
    if submitted:
        try:
            distance_metres = round(float(distance_km) * 1000)
            result = store.add_race_result(
                result_date,
                event_name,
                event_type,
                distance_metres,
                _parse_duration(duration),
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            status = "Saved" if result.created else "Already recorded"
            _flash_success(f"{status} race result {result.result_id}.")


def _render_recovery_entry(store: ActivityStore, today: date) -> None:
    st.subheader("Record recovery")
    with st.form("recovery_entry"):
        observed_date = st.date_input("Observation date", value=today)
        hrv = st.text_input("HRV value (optional)")
        hrv_type = st.text_input("HRV measurement type")
        hrv_source = st.text_input("HRV source")
        resting_hr = st.text_input("Resting HR (bpm, optional)")
        resting_hr_source = st.text_input("Resting HR source")
        sleep_duration = st.text_input("Sleep duration (minutes, optional)")
        sleep_duration_source = st.text_input("Sleep duration source")
        sleep_quality = st.text_input("Sleep quality (1–10, optional)")
        sleep_quality_source = st.text_input("Sleep quality source")
        subjective_fatigue = st.text_input("Fatigue (1–10, optional)")
        soreness = st.text_input("Soreness (1–10, optional)")
        submitted = st.form_submit_button("Save recovery observations")

    if submitted:
        try:
            store.record_recovery(
                observed_date,
                hrv=_optional_float(hrv, "HRV"),
                hrv_type=hrv_type or None,
                hrv_source=hrv_source or None,
                resting_hr=_optional_float(resting_hr, "Resting HR"),
                resting_hr_source=resting_hr_source or None,
                sleep_duration_min=_optional_int(sleep_duration, "Sleep duration"),
                sleep_duration_source=sleep_duration_source or None,
                sleep_quality=_optional_float(sleep_quality, "Sleep quality"),
                sleep_quality_source=sleep_quality_source or None,
                subjective_fatigue=_optional_float(subjective_fatigue, "Fatigue"),
                soreness=_optional_float(soreness, "Soreness"),
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            _flash_success(f"Saved recovery observations for {observed_date.isoformat()}.")


def _render_rpe_feedback(store: ActivityStore, today: date) -> None:
    activities = tuple(
        record
        for record in store.list_activities(today - timedelta(days=60), today)
        if record.session_rpe is None
    )
    st.subheader("Add RPE to a completed activity")
    if not activities:
        st.caption("No recent activities are missing session RPE.")
        return
    activity_ids = [record.activity_id for record in activities]
    activity_by_id = {record.activity_id: record for record in activities}
    with st.form("activity_rpe_feedback"):
        activity_id = st.selectbox(
            "Activity",
            activity_ids,
            format_func=lambda value: (
                f"{activity_by_id[value].start_time:%Y-%m-%d} "
                f"{activity_by_id[value].sport_type} "
                f"({activity_by_id[value].duration_seconds // 60} min)"
            ),
        )
        rpe = st.number_input("Session RPE (1–10)", min_value=1.0, max_value=10.0, value=5.0)
        submitted = st.form_submit_button("Save RPE")
    if submitted:
        try:
            store.update_session_rpe(activity_id, rpe)
        except (ValueError, LookupError) as exc:
            st.error(str(exc))
        else:
            _flash_success("RPE saved.")


def _render_settings(store: ActivityStore) -> None:
    st.header("Settings")
    st.warning(
        "This local SQLite database is not encrypted. Keep it in a protected location "
        "and run the dashboard only on your own computer."
    )
    current_goal = store.get_marathon_goal()
    with st.form("marathon_goal"):
        race_name = st.text_input(
            "Marathon name",
            value="" if current_goal is None else current_goal.race_name,
        )
        race_date = st.date_input(
            "Race date",
            value=date.today() + timedelta(days=120) if current_goal is None else current_goal.race_date,
        )
        target_time = st.text_input(
            "Target finish time (HH:MM:SS)",
            value=(
                ""
                if current_goal is None
                else _format_duration(current_goal.target_time_seconds)
            ),
        )
        goal_submitted = st.form_submit_button("Save marathon goal")
    if goal_submitted:
        try:
            target_seconds = _parse_duration(target_time)
            store.set_marathon_goal(race_name, race_date, target_seconds)
        except ValueError as exc:
            st.error(str(exc))
        else:
            _flash_success("Marathon goal saved.")

    st.subheader("Heart-rate profile")
    profile = store.get_heart_rate_profile()
    current_resting = "" if profile is None else f"{profile[0]:g}"
    current_max = "" if profile is None else f"{profile[1]:g}"
    with st.form("heart_rate_profile"):
        resting_hr = st.text_input("Resting HR (bpm)", value=current_resting)
        max_hr = st.text_input("Maximum HR (bpm)", value=current_max)
        profile_submitted = st.form_submit_button("Save heart-rate profile")
    if profile_submitted:
        try:
            store.set_heart_rate_profile(
                max_hr=float(max_hr),
                resting_hr=float(resting_hr),
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            _flash_success("Heart-rate profile saved.")


def main() -> None:
    st.set_page_config(page_title="Runna Coach", layout="wide")
    database_path = Path(os.environ.get("RUNNA_DATABASE", "runna.sqlite3"))
    store = ActivityStore(database_path)
    store.initialize()
    today = date.today()

    st.title("Runna Coach")
    st.caption(f"Local training dashboard | SQLite database: {database_path}")
    flash_message = st.session_state.pop("runna_flash_success", None)
    if flash_message:
        st.success(flash_message)
    plans = store.list_training_plans()
    if plans:
        plan_by_id = {plan.plan_id: plan for plan in plans}
        selected_plan_id = st.sidebar.selectbox(
            "Training plan",
            [plan.plan_id for plan in plans],
            format_func=lambda plan_id: _plan_label(plan_by_id[plan_id]),
            key="selected_training_plan",
        )
        selected_plan = store.get_training_plan(selected_plan_id)
    else:
        selected_plan_id = None
        selected_plan = None
        st.sidebar.info("No saved training plans.")

    overview_tab, plan_tab, fitness_tab, recovery_tab, data_tab, settings_tab = st.tabs(
        ["Overview", "Plan & calendar", "Fitness", "Recovery", "Import & log", "Settings"]
    )
    with overview_tab:
        _render_overview(store, today, selected_plan_id)
    with plan_tab:
        _render_plan(store, selected_plan, today, store.get_marathon_goal() is not None)
    with fitness_tab:
        _render_fitness(store, today)
    with recovery_tab:
        _render_recovery(store, today)
        _render_recovery_entry(store, today)
    with data_tab:
        _render_garmin_sync(store, today)
        _render_fit_import(store)
        _render_manual_activity(store, today)
        _render_strength_exercise(store, today)
        _render_race_result(store, today)
        _render_rpe_feedback(store, today)
    with settings_tab:
        _render_settings(store)


if __name__ == "__main__":
    main()
