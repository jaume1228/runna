import { formatKm, round } from "../format.js";
import { Loading, Metric, Metrics, Table, useGet } from "../components.jsx";

const activityRows = (activities) =>
  activities.map((record) => ({
    Date: record.start_time.slice(0, 16).replace("T", " "),
    Sport: record.sport_type,
    "Duration (min)": round(record.duration_seconds / 60, 1),
    "Distance (km)": round(record.distance_m == null ? null : record.distance_m / 1000, 2),
    "Avg HR": record.avg_hr,
    RPE: record.session_rpe,
    Strength: record.strength_type,
  }));

export default function Overview({ state, planId }) {
  const summary = useGet("/api/overview");
  const activities = useGet("/api/activities?days=13");
  const plan = useGet(planId && `/api/plans/${planId}`);
  return (
    <section>
      <h2>This week</h2>
      <Loading result={summary}>
        {(week) => {
          const running = week.sports.find((sport) => sport.sport_type === "running");
          return (
            <>
              <Metrics>
                <Metric label="Running distance" value={formatKm(running?.distance_m)} />
                <Metric label="Sessions" value={week.session_count} />
                <Metric
                  label="Session-RPE load"
                  value={week.session_rpe_load_au == null ? null : `${week.session_rpe_load_au.toFixed(0)} AU`}
                />
                <Metric
                  label="HRR load"
                  value={week.hrr_load_au == null ? null : `${week.hrr_load_au.toFixed(1)} AU`}
                />
              </Metrics>
              {running?.distance_missing_count > 0 && (
                <p className="caption">
                  Running distance is partial: {running.distance_missing_count} session(s) have no distance.
                </p>
              )}
            </>
          );
        }}
      </Loading>

      <h3>Today's plan</h3>
      {planId === null ? (
        <p className="info">
          No training plan yet. Set a marathon goal and generate a plan in the Plan &amp; calendar tab.
        </p>
      ) : (
        <Loading result={plan}>
          {(data) => {
            const today = data.workouts.filter((workout) => workout.scheduled_date === state.today);
            return today.length ? (
              <Table
                rows={today.map((workout) => ({
                  Sport: workout.sport_type,
                  Workout: workout.workout_type,
                  "Distance (km)": workout.distance_target_km,
                  "Duration (min)": workout.duration_target_min,
                  Intensity: workout.intensity_target,
                  Status: workout.status,
                }))}
              />
            ) : (
              <p className="caption">No session scheduled for today.</p>
            );
          }}
        </Loading>
      )}

      <h3>Recent activity</h3>
      <Loading result={activities}>
        {(records) =>
          records.length ? (
            <Table rows={activityRows(records)} />
          ) : (
            <p className="info">No activities recorded in the last 14 days.</p>
          )
        }
      </Loading>
    </section>
  );
}
