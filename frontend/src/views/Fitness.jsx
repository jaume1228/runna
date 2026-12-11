import { BarChart, Loading, Metric, Metrics, useGet } from "../components.jsx";
import { formatDuration, formatKm } from "../format.js";

export default function Fitness() {
  const result = useGet("/api/fitness");
  return (
    <section>
      <h2>Fitness and marathon assessment</h2>
      <Loading result={result}>{(assessment) => <Assessment assessment={assessment} />}</Loading>
    </section>
  );
}

function Assessment({ assessment }) {
  const { endurance, latest_result: latest } = assessment;
  const weeks = endurance.complete_weeks;
  const distances = weeks.map((week) => ({
    label: week.week_start,
    value: week.distance_m == null ? null : week.distance_m / 1000,
  }));
  const longestRuns = weeks.map((week) => ({
    label: week.week_start,
    value: week.longest_known_run_m == null ? null : week.longest_known_run_m / 1000,
  }));
  const showDistances = endurance.known_distance_m != null;
  const showLongest = longestRuns.filter((row) => row.value != null).length >= 2;
  const gap = assessment.target_gap_seconds;
  return (
    <>
      {assessment.race_name == null ? (
        <p className="info">Set a marathon goal in Settings to compare performance with a target.</p>
      ) : (
        assessment.target_time_seconds != null && (
          <Metrics>
            <Metric label="Target" value={formatDuration(assessment.target_time_seconds)} />
            <Metric label="Race date" value={assessment.race_date} />
            <Metric label="Days to race" value={assessment.days_to_race} />
          </Metrics>
        )
      )}

      {latest == null ? (
        <p className="info">Add a race result or time trial to calculate a current performance estimate.</p>
      ) : (
        <>
          <Metrics>
            <Metric label="Current marathon estimate" value={formatDuration(latest.projected_marathon_seconds)} />
            <Metric
              label="Latest result"
              value={`${(latest.distance_m / 1000).toFixed(1)} km · ${formatDuration(latest.duration_seconds)}`}
            />
            <Metric label="Current estimate age" value={`${latest.age_days} days`} />
          </Metrics>
          {gap != null && (
            <p className="caption">
              Current estimate vs target: {formatDuration(Math.abs(gap))} {gap > 0 ? "slower" : "faster"} than
              target. This is not a future-training prediction.
            </p>
          )}
        </>
      )}

      <Metrics>
        <Metric label="Recorded running weeks" value={`${endurance.weeks_with_runs}/${weeks.length}`} />
        <Metric label="Longest known run" value={formatKm(endurance.longest_run_m)} />
        <Metric label="Average weekly distance" value={formatKm(endurance.average_weekly_distance_m)} />
        <Metric label="Current week to date" value={formatKm(endurance.current_week_distance_m)} />
      </Metrics>

      {showDistances && (
        <>
          <h3>Eight completed weeks (km)</h3>
          <BarChart rows={distances} unit="km" />
        </>
      )}
      {showLongest && (
        <>
          <h3>Longest known run by week (km)</h3>
          <BarChart rows={longestRuns} unit="km" />
        </>
      )}
      {!showDistances && !showLongest && <p className="info">No completed-week running history to chart.</p>}
      {endurance.missing_distance_runs > 0 && (
        <p className="caption">
          {endurance.missing_distance_runs} run(s) have unknown distance; the average weekly distance is
          withheld when the period is incomplete.
        </p>
      )}
      <p className="caption">
        Riegel estimate uses exponent {assessment.riegel_exponent.toFixed(2)}; it is a rough current-performance
        estimate, not a guarantee.
      </p>
    </>
  );
}
