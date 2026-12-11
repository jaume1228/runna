import { useState } from "react";
import { AppContext, Loading, useGet } from "./components.jsx";
import Overview from "./views/Overview.jsx";
import Plan from "./views/Plan.jsx";
import Fitness from "./views/Fitness.jsx";
import Recovery from "./views/Recovery.jsx";
import DataEntry from "./views/DataEntry.jsx";
import Settings from "./views/Settings.jsx";

const TABS = ["Overview", "Plan & calendar", "Fitness", "Recovery", "Import & log", "Settings"];

export default function App() {
  const [version, setVersion] = useState(0);
  const [flash, setFlash] = useState(null);
  const refresh = (message) => {
    setFlash(message ?? null);
    setVersion((current) => current + 1);
  };
  return (
    <AppContext.Provider value={{ version, refresh }}>
      <Dashboard flash={flash} />
    </AppContext.Provider>
  );
}

function Dashboard({ flash }) {
  const state = useGet("/api/state");
  const [tab, setTab] = useState(TABS[0]);
  const [selectedPlanId, setSelectedPlanId] = useState(null);
  return (
    <main>
      <h1>Runna Coach</h1>
      <Loading result={state}>
        {(appState) => {
          const planId = appState.plans.some((plan) => plan.plan_id === selectedPlanId)
            ? selectedPlanId
            : appState.plans[0]?.plan_id ?? null;
          return (
            <>
              <p className="caption">Local training dashboard | SQLite database: {appState.database}</p>
              {flash && <p className="success flash">{flash}</p>}
              <div className="plan-picker">
                {appState.plans.length ? (
                  <label>
                    Training plan
                    <select value={planId} onChange={(event) => setSelectedPlanId(event.target.value)}>
                      {appState.plans.map((plan) => (
                        <option key={plan.plan_id} value={plan.plan_id}>
                          {plan.race_name} · {plan.race_date} · {plan.plan_id.slice(0, 8)}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : (
                  <p className="info">No saved training plans.</p>
                )}
              </div>
              <nav>
                {TABS.map((name) => (
                  <button key={name} className={name === tab ? "active" : ""} onClick={() => setTab(name)}>
                    {name}
                  </button>
                ))}
              </nav>
              {tab === "Overview" && <Overview state={appState} planId={planId} />}
              {tab === "Plan & calendar" && <Plan state={appState} planId={planId} />}
              {tab === "Fitness" && <Fitness />}
              {tab === "Recovery" && <Recovery state={appState} />}
              {tab === "Import & log" && <DataEntry state={appState} />}
              {tab === "Settings" && <Settings state={appState} />}
            </>
          );
        }}
      </Loading>
    </main>
  );
}
