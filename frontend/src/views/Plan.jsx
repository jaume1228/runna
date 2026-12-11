import { useState } from "react";
import { post } from "../api.js";
import { addDays, weekday } from "../format.js";
import { ActionButton, Checks, Field, Form, Loading, Select, Table, useGet } from "../components.jsx";

function comparison(completed) {
  if (completed === true) return "within target tolerance";
  if (completed === false) return "outside target tolerance";
  return "not enough metrics to compare";
}

function AdaptiveReview({ planId }) {
  const [result, setResult] = useState(null);
  return (
    <>
      <ActionButton action={async () => setResult(await post(`/api/plans/${planId}/evaluate`, {}))}>
        Run adaptive review
      </ActionButton>
      {result && (
        <div>
          <p className="success">
            Matched {result.matched_activity_count} session(s); {result.unmatched_activity_count}{" "}
            activity(ies) unmatched.
          </p>
          {result.ambiguous_match_count > 0 && (
            <p className="warning">
              {result.ambiguous_match_count} date/sport group(s) were ambiguous and left unmatched.
            </p>
          )}
          {result.unmatched_past_workout_count > 0 && (
            <p className="info">
              {result.unmatched_past_workout_count} past workout(s) remain unmatched; no make-up sessions
              were added.
            </p>
          )}
          {result.matched_workouts.map((match) => (
            <p key={match.activity_id}>
              {match.scheduled_date}: {match.workout_type} — {comparison(match.completed_as_planned)}; RPE{" "}
              {match.session_rpe ?? "not recorded"}
            </p>
          ))}
          {result.pending_recommendations.length > 0 && (
            <p className="info">{result.pending_recommendations.length} pending recommendation(s) need review.</p>
          )}
        </div>
      )}
    </>
  );
}

function Recommendation({ recommendation }) {
  const decide = (decision, message) => async () => {
    await post(`/api/recommendations/${recommendation.recommendation_id}/${decision}`, {});
    return message;
  };
  return (
    <div className="card">
      <p>
        {recommendation.scheduled_date}: {recommendation.original_workout_type} →{" "}
        {recommendation.proposed_workout_type} ({recommendation.action})
      </p>
      {recommendation.reasons.map((reason) => (
        <p key={reason} className="caption">
          {reason}
        </p>
      ))}
      <ActionButton action={decide("accept", "Recommendation accepted; plan updated.")}>Accept</ActionButton>
      <ActionButton action={decide("reject", "Recommendation rejected; the plan is unchanged.")}>
        Reject
      </ActionButton>
    </div>
  );
}

function PlanGenerator({ state }) {
  if (!state.goal) return <p className="info">Set a marathon goal in Settings before generating a plan.</p>;
  const nextMonday = addDays(state.today, (7 - weekday(state.today)) % 7);
  const days = state.weekdays;
  const submit = async (data) => {
    const result = await post("/api/plans", {
      start_date: data.get("start_date"),
      running_days: data.getAll("running_days"),
      long_run_day: data.get("long_run_day"),
      quality_day: data.get("quality_day"),
      lower_days: data.getAll("lower_days"),
      upper_days: data.getAll("upper_days"),
      hiit_days: data.getAll("hiit_days"),
      swim_days: data.getAll("swim_days"),
      manual_baseline: data.get("manual_baseline") === "on",
      weekly_km: data.get("weekly_km"),
      longest_run_km: data.get("longest_run_km"),
    });
    return (
      `Saved plan ${result.plan_id}; baseline ${result.baseline_weekly_km.toFixed(1)} km/week ` +
      `(${result.baseline_source}).`
    );
  };
  return (
    <>
      <h3>Generate a plan</h3>
      <Form onSubmit={submit} submit="Generate and save plan">
        <Field label="Plan start (Monday)" type="date" name="start_date" defaultValue={nextMonday} />
        <Checks label="Running days" name="running_days" options={days} />
        <Select label="Long-run day" name="long_run_day" options={[["", "Choose a day"], ...days]} />
        <Select label="Quality-run day" name="quality_day" options={[["", "None"], ...days]} />
        <Checks label="Lower-body strength days" name="lower_days" options={days} />
        <Checks label="Upper-body strength days" name="upper_days" options={days} />
        <Checks label="HIIT days" name="hiit_days" options={days} />
        <Checks label="Swimming days" name="swim_days" options={days} />
        <label className="check">
          <input type="checkbox" name="manual_baseline" /> Enter a manual mileage baseline
        </label>
        <Field label="Current weekly running (km)" name="weekly_km" />
        <Field label="Current longest run (km)" name="longest_run_km" />
      </Form>
    </>
  );
}

export default function Plan({ state, planId }) {
  const plan = useGet(planId && `/api/plans/${planId}`);
  return (
    <section>
      <h2>Training plan and calendar</h2>
      {planId === null ? (
        <p className="info">No saved plan selected.</p>
      ) : (
        <Loading result={plan}>
          {(data) => (
            <>
              <h3>
                {data.race_name} · race day {data.race_date}
              </h3>
              <AdaptiveReview key={planId} planId={planId} />
              <Table
                rows={data.workouts.map((workout) => ({
                  Date: workout.scheduled_date,
                  Phase: workout.phase,
                  Sport: workout.sport_type,
                  Workout: workout.workout_type,
                  "Distance (km)": workout.distance_target_km,
                  "Duration (min)": workout.duration_target_min,
                  Intensity: workout.intensity_target,
                  Pace: workout.pace_target,
                  Status: workout.status,
                  Description: workout.description,
                  Session: workout.session,
                }))}
              />
              {data.recommendations.length > 0 && <h3>Pending recommendations</h3>}
              {data.recommendations.map((recommendation) => (
                <Recommendation key={recommendation.recommendation_id} recommendation={recommendation} />
              ))}
            </>
          )}
        </Loading>
      )}
      <PlanGenerator state={state} />
    </section>
  );
}
