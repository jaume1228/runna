import { post } from "../api.js";
import { BarChart, Field, Form, Loading, Table, useGet } from "../components.jsx";

function RecoveryEntry({ state }) {
  const submit = async (data) => {
    const body = Object.fromEntries(data);
    await post("/api/recovery", body);
    return `Saved recovery observations for ${body.date}.`;
  };
  return (
    <>
      <h3>Record recovery</h3>
      <Form onSubmit={submit} submit="Save recovery observations">
        <Field label="Observation date" type="date" name="date" defaultValue={state.today} />
        <Field label="HRV value (optional)" name="hrv" />
        <Field label="HRV measurement type" name="hrv_type" />
        <Field label="HRV source" name="hrv_source" />
        <Field label="Resting HR (bpm, optional)" name="resting_hr" />
        <Field label="Resting HR source" name="resting_hr_source" />
        <Field label="Sleep duration (minutes, optional)" name="sleep_duration" />
        <Field label="Sleep duration source" name="sleep_duration_source" />
        <Field label="Sleep quality (1–10, optional)" name="sleep_quality" />
        <Field label="Sleep quality source" name="sleep_quality_source" />
        <Field label="Fatigue (1–10, optional)" name="fatigue" />
        <Field label="Soreness (1–10, optional)" name="soreness" />
      </Form>
    </>
  );
}

function Report({ report, hrvHistory }) {
  return (
    <>
      {!report.has_observation && <p className="info">No recovery observations recorded for today.</p>}
      <p className="caption">
        Baselines use the previous {report.baseline_window_days} days and require{" "}
        {report.minimum_baseline_observations} matching observations.
      </p>
      <Table
        rows={report.metrics.map((metric) => ({
          Metric: metric.name,
          Today: metric.value,
          Unit: metric.unit,
          Source: metric.source,
          Type: metric.measurement_type,
          Baseline: metric.baseline,
          Change: metric.difference_percent == null ? null : `${metric.difference_percent >= 0 ? "+" : ""}${metric.difference_percent.toFixed(1)}%`,
          "Baseline n": metric.baseline_observations,
        }))}
      />

      <h3>Separate training-load estimates</h3>
      <Table
        rows={report.loads.map((load) => ({
          Dimension: load.dimension,
          Today: load.daily_load,
          "Acute EWMA": load.acute_ewma,
          "Chronic EWMA": load.chronic_ewma,
          Unit: load.unit,
          "Today's coverage": `${load.today_scored_sessions}/${load.today_total_sessions}`,
          "History coverage": `${load.scored_sessions}/${load.total_sessions}`,
        }))}
      />

      {report.muscle_groups.length > 0 && (
        <>
          <h3>Exercise-logged muscle-group stress</h3>
          <Table
            rows={report.muscle_groups.map((group) => ({
              "Muscle group": group.muscle_group,
              "Today (AU)": group.daily_load,
              "Acute EWMA": group.acute_ewma,
              "Chronic EWMA": group.chronic_ewma,
              Exercises: `${group.today_exercise_count}/${group.exercise_count}`,
            }))}
          />
        </>
      )}

      {hrvHistory && (
        <>
          <h3>
            HRV history ({hrvHistory.type}, {hrvHistory.source})
          </h3>
          <BarChart rows={hrvHistory.records.map((record) => ({ label: record.date, value: record.hrv }))} unit="" />
        </>
      )}
    </>
  );
}

export default function Recovery({ state }) {
  const result = useGet("/api/recovery");
  return (
    <section>
      <h2>Recovery</h2>
      <Loading result={result}>{(data) => <Report report={data.report} hrvHistory={data.hrv_history} />}</Loading>
      <RecoveryEntry state={state} />
    </section>
  );
}
