import { createContext, useContext, useEffect, useState } from "react";
import { get } from "./api.js";

export const AppContext = createContext(null);
export const useApp = () => useContext(AppContext);

// Reloads whenever any action calls refresh(); keeps the previous data while reloading.
export function useGet(path) {
  const { version } = useApp();
  const [result, setResult] = useState({ data: null, error: null });
  useEffect(() => {
    if (!path) return;
    let current = true;
    get(path).then(
      (data) => current && setResult({ data, error: null }),
      (error) => current && setResult({ data: null, error: error.message }),
    );
    return () => {
      current = false;
    };
  }, [path, version]);
  return result;
}

export function useAction() {
  const { refresh } = useApp();
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  async function run(action) {
    setBusy(true);
    try {
      const message = await action();
      setError(null);
      refresh(message);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return { run, error, busy };
}

export function Loading({ result, children }) {
  if (result.error) return <p className="error">{result.error}</p>;
  if (!result.data) return <p className="caption">Loading…</p>;
  return children(result.data);
}

export function Form({ onSubmit, submit, children }) {
  const { run, error, busy } = useAction();
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        run(() => onSubmit(data));
      }}
    >
      {children}
      <button disabled={busy}>{busy ? "Working…" : submit}</button>
      {error && <p className="error">{error}</p>}
    </form>
  );
}

export function ActionButton({ action, children, disabled }) {
  const { run, error, busy } = useAction();
  return (
    <>
      <button disabled={busy || disabled} onClick={() => run(action)}>
        {children}
      </button>
      {error && <p className="error">{error}</p>}
    </>
  );
}

export function Field({ label, ...props }) {
  return (
    <label>
      {label}
      <input {...props} />
    </label>
  );
}

export function Select({ label, options, ...props }) {
  return (
    <label>
      {label}
      <select {...props}>
        {options.map((option) => {
          const [value, text] = Array.isArray(option) ? option : [option, option];
          return (
            <option key={value} value={value}>
              {text}
            </option>
          );
        })}
      </select>
    </label>
  );
}

export function Checks({ label, name, options }) {
  return (
    <fieldset>
      <legend>{label}</legend>
      {options.map((option) => (
        <label key={option} className="check">
          <input type="checkbox" name={name} value={option} /> {option}
        </label>
      ))}
    </fieldset>
  );
}

export function Metric({ label, value }) {
  return (
    <div className="metric">
      <div className="caption">{label}</div>
      <div className="value">{value ?? "-"}</div>
    </div>
  );
}

export const Metrics = ({ children }) => <div className="metrics">{children}</div>;

export function Table({ rows }) {
  if (!rows.length) return null;
  const columns = Object.keys(rows[0]);
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column}>{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {columns.map((column) => (
                <td key={column}>{row[column]}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function BarChart({ rows, unit }) {
  const max = Math.max(...rows.map((row) => row.value ?? 0), 0);
  return (
    <div className="chart">
      {rows.map((row) => (
        <div key={row.label} className="bar-column" title={`${row.label}: ${row.value ?? "-"} ${unit}`}>
          <div className="bar" style={{ height: `${max && row.value ? (row.value / max) * 100 : 0}%` }} />
          <div className="caption">{row.label.slice(5)}</div>
        </div>
      ))}
    </div>
  );
}
