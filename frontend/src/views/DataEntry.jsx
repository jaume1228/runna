import { useState } from "react";
import { post, postFile } from "../api.js";
import { addDays, activityLabel } from "../format.js";
import { Field, Form, Loading, Select, useAction, useGet } from "../components.jsx";

function GarminSync({ state }) {
  const submit = async (data) => {
    const result = await post("/api/garmin-sync", {
      start_date: data.get("start_date"),
      end_date: data.get("end_date"),
    });
    return (
      `Garmin sync complete: imported ${result.imported_sessions} session(s); ` +
      `skipped ${result.skipped_existing_activities} already-synced activity(ies).`
    );
  };
  return (
    <>
      <h3>Sync Garmin Connect</h3>
      <p className="caption">
        Uses the Garmin Personal API for your own account. The key is read from GARMIN_PERSONAL_API_KEY or
        Garmin's local key file; it is not shown or saved in this app.
      </p>
      <Form onSubmit={submit} submit="Sync activities">
        <Field label="Activity start date" type="date" name="start_date" defaultValue={addDays(state.today, -7)} />
        <Field label="Activity end date" type="date" name="end_date" defaultValue={state.today} />
      </Form>
    </>
  );
}

function FitImport() {
  const [files, setFiles] = useState([]);
  const [results, setResults] = useState([]);
  const { run, busy } = useAction();
  const importFiles = async () => {
    const outcomes = [];
    for (const file of files) {
      try {
        const result = await postFile(`/api/fit?name=${encodeURIComponent(file.name)}`, file);
        outcomes.push({
          name: file.name,
          ok: true,
          text: `imported ${result.imported_count}; duplicate sessions ${result.duplicate_count}.`,
        });
      } catch (e) {
        outcomes.push({ name: file.name, ok: false, text: e.message });
      }
    }
    setResults(outcomes);
  };
  return (
    <>
      <h3>Import Garmin FIT files</h3>
      <input type="file" accept=".fit" multiple onChange={(event) => setFiles([...event.target.files])} />
      <button disabled={!files.length || busy} onClick={() => run(importFiles)}>
        Import selected FIT files
      </button>
      {results.map((result) => (
        <p key={result.name} className={result.ok ? "success" : "error"}>
          {result.name}: {result.text}
        </p>
      ))}
    </>
  );
}

function ManualActivity({ state }) {
  const [sport, setSport] = useState("running");
  const submit = async (data) => {
    const result = await post("/api/activities", { ...Object.fromEntries(data), sport });
    return `Saved activity ${result.activity_id}.`;
  };
  return (
    <>
      <h3>Add a manual activity</h3>
      <Form onSubmit={submit} submit="Save activity">
        <Select label="Sport" value={sport} onChange={(event) => setSport(event.target.value)} options={state.sport_types} />
        <Field label="Date" type="date" name="date" defaultValue={state.today} required />
        <Field label="Start time" type="time" name="time" defaultValue="08:00" required />
        {sport === "strength" && <Select label="Strength type" name="strength_type" options={state.strength_types} />}
        <Field label="Duration (minutes)" type="number" name="duration_minutes" min="1" step="1" defaultValue="45" required />
        <Field label="Distance (km, optional)" name="distance_km" />
        <Field label="Average HR (bpm, optional)" name="average_hr" />
        <Field label="Session RPE (1–10, optional)" name="rpe" />
        <Field label="Notes" name="notes" />
      </Form>
    </>
  );
}

function StrengthExercise({ state }) {
  const activities = useGet("/api/activities?days=90");
  return (
    <>
      <h3>Log a strength exercise</h3>
      <Loading result={activities}>
        {(records) => {
          const sessions = records.filter((record) => record.sport_type === "strength");
          if (!sessions.length) {
            return <p className="caption">Add a strength activity first, then attach exercise details.</p>;
          }
          const submit = async (data) => {
            const result = await post("/api/strength-exercises", {
              activity_id: data.get("activity_id"),
              exercise_name: data.get("exercise_name"),
              sets: data.get("sets"),
              reps: data.get("reps"),
              exercise_rpe: data.get("exercise_rpe"),
              weight_kg: data.get("weight_kg"),
              muscle_groups: Object.fromEntries(
                state.muscle_groups.map((group) => [group, data.get(`group_${group}`)]),
              ),
            });
            return `Saved exercise ${result.exercise_id}.`;
          };
          return (
            <Form onSubmit={submit} submit="Save exercise">
              <Select
                label="Strength session"
                name="activity_id"
                options={sessions.map((session) => [session.activity_id, activityLabel(session)])}
              />
              <Field label="Exercise name" name="exercise_name" />
              <Field label="Sets" type="number" name="sets" min="1" step="1" defaultValue="3" required />
              <Field label="Reps" type="number" name="reps" min="1" step="1" defaultValue="8" required />
              <Field label="Exercise RPE" type="number" name="exercise_rpe" min="1" max="10" step="1" defaultValue="7" required />
              <Field label="Weight (kg, optional)" name="weight_kg" />
              <p className="caption">Set a contribution weight from 0 to 1 for each muscle group involved.</p>
              {state.muscle_groups.map((group) => (
                <Field
                  key={group}
                  label={`${group} contribution`}
                  type="number"
                  name={`group_${group}`}
                  min="0"
                  max="1"
                  step="0.1"
                  defaultValue="0"
                />
              ))}
            </Form>
          );
        }}
      </Loading>
    </>
  );
}

function RaceResult({ state }) {
  const submit = async (data) => {
    const result = await post("/api/race-results", Object.fromEntries(data));
    return `${result.created ? "Saved" : "Already recorded"} race result ${result.result_id}.`;
  };
  return (
    <>
      <h3>Record a race or time trial</h3>
      <Form onSubmit={submit} submit="Save race result">
        <Field label="Result date" type="date" name="date" defaultValue={state.today} required />
        <Field label="Event name" name="event_name" />
        <Select label="Result type" name="event_type" options={["race", "time_trial"]} />
        <Field label="Distance (km)" name="distance_km" />
        <Field label="Finish time (HH:MM:SS)" name="duration" />
      </Form>
    </>
  );
}

function RpeFeedback() {
  const activities = useGet("/api/activities?days=60");
  return (
    <>
      <h3>Add RPE to a completed activity</h3>
      <Loading result={activities}>
        {(records) => {
          const missing = records.filter((record) => record.session_rpe == null);
          if (!missing.length) return <p className="caption">No recent activities are missing session RPE.</p>;
          const submit = async (data) => {
            await post(`/api/activities/${data.get("activity_id")}/rpe`, { rpe: data.get("rpe") });
            return "RPE saved.";
          };
          return (
            <Form onSubmit={submit} submit="Save RPE">
              <Select
                label="Activity"
                name="activity_id"
                options={missing.map((record) => [record.activity_id, activityLabel(record)])}
              />
              <Field label="Session RPE (1–10)" type="number" name="rpe" min="1" max="10" step="any" defaultValue="5" required />
            </Form>
          );
        }}
      </Loading>
    </>
  );
}

export default function DataEntry({ state }) {
  return (
    <section>
      <GarminSync state={state} />
      <FitImport />
      <ManualActivity state={state} />
      <StrengthExercise state={state} />
      <RaceResult state={state} />
      <RpeFeedback />
    </section>
  );
}
