import { post } from "../api.js";
import { Field, Form } from "../components.jsx";
import { formatDuration, addDays } from "../format.js";

export default function Settings({ state }) {
  const { goal, heart_rate_profile: profile } = state;
  const saveGoal = async (data) => {
    await post("/api/goal", Object.fromEntries(data));
    return "Marathon goal saved.";
  };
  const saveProfile = async (data) => {
    await post("/api/heart-rate-profile", Object.fromEntries(data));
    return "Heart-rate profile saved.";
  };
  return (
    <section>
      <h2>Settings</h2>
      <p className="warning">
        This local SQLite database is not encrypted. Keep it in a protected location and run the dashboard only
        on your own computer.
      </p>
      <Form onSubmit={saveGoal} submit="Save marathon goal">
        <Field label="Marathon name" name="race_name" defaultValue={goal?.race_name ?? ""} />
        <Field
          label="Race date"
          type="date"
          name="race_date"
          defaultValue={goal?.race_date ?? addDays(state.today, 120)}
          required
        />
        <Field
          label="Target finish time (HH:MM:SS)"
          name="target_time"
          defaultValue={goal ? formatDuration(goal.target_time_seconds) : ""}
        />
      </Form>

      <h3>Heart-rate profile</h3>
      <Form onSubmit={saveProfile} submit="Save heart-rate profile">
        <Field label="Resting HR (bpm)" name="resting_hr" defaultValue={profile ? profile[0] : ""} />
        <Field label="Maximum HR (bpm)" name="max_hr" defaultValue={profile ? profile[1] : ""} />
      </Form>
    </section>
  );
}
