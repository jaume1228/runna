# Runna Coach foundation

This is the local-first foundation for the marathon-training assistant: an SQLite activity store, Garmin FIT import and optional Garmin Personal API sync, manual activity entry, and weekly multi-sport summaries.

## Setup

```powershell
python -m pip install -e .
```

Create the database:

```powershell
python -m marathon_coach init-db
```

By default, the database is `runna.sqlite3` in the current directory. Use `--database <path>` before the command to choose another location.

## Import and record activities

Import a FIT file:

```powershell
python -m marathon_coach import-fit .\activities\morning-run.fit
```

Add a manual lower-body strength session:

```powershell
python -m marathon_coach add-activity --sport strength --strength-type lower_body --start-time 2026-11-30T18:00:00 --duration-seconds 3600 --rpe 7
```

Add or update RPE after importing a FIT activity:

```powershell
python -m marathon_coach set-rpe <activity-id> --rpe 6
```

Configure personal heart rates before viewing HR-reserve load estimates:

```powershell
python -m marathon_coach set-heart-rate-profile --max-hr 190 --resting-hr 50
```

Show a Monday-starting weekly summary:

```powershell
python -m marathon_coach weekly-summary --week-start 2026-11-30
```

The weekly summary reports distance and duration by sport, distance-weighted average running pace, duration-weighted average HR, session-RPE load, and a basic HR-reserve load estimate. Session-RPE load is duration in minutes multiplied by RPE, in arbitrary units. The HR-reserve estimate is duration in minutes multiplied by `(average HR - resting HR) / (max HR - resting HR)`. It uses session-average HR, not time-in-zone data or nonlinear intensity weighting, and is not a formal TRIMP calculation. For strength sessions it represents only cardiovascular stress, not muscular or neuromuscular load. Sessions without a configured profile or usable average HR are left unscored. Neither load measure is a medical or injury-risk assessment, and they should not be added together: report them as separate trends.

Running pace uses only running sessions with recorded distance. Distance totals are flagged as partial when one or more sessions have no distance. Weekly periods start Monday and use the activity's recorded local date.

## Phase 3: recovery and fatigue

Record daily recovery metrics as they are available. HRV values require both a measurement type and source; resting HR and each sleep metric retain their own source. Partial updates to the same date preserve metrics already recorded.

```powershell
python -m marathon_coach record-recovery --date 2026-12-01 --hrv 55 --hrv-type RMSSD --hrv-source Garmin --resting-hr 48 --resting-hr-source Garmin
python -m marathon_coach record-recovery --date 2026-12-01 --sleep-duration-min 450 --sleep-duration-source Garmin --sleep-quality 7 --sleep-quality-source Manual --fatigue 3 --soreness 2
python -m marathon_coach recovery-report --date 2026-12-01
```

The report compares HRV and resting HR only against prior observations from the same source (and, for HRV, the same measurement type). Sleep metrics also match their source. Personal baselines are medians over the preceding 28 days and are shown only after at least 7 comparable observations. Fatigue, soreness and sleep-quality ratings use a 1–10 scale. The report shows each signal separately and does not produce a medical assessment, readiness score, or workout recommendation.

Record strength exercises against an existing strength activity to estimate local muscle-group stress:

```powershell
python -m marathon_coach add-exercise <activity-id> --name "Back squat" --sets 3 --reps 8 --rpe 8 --weight-kg 80 --muscle-group quadriceps:1.0 --muscle-group glutes:0.5
```

Each muscle-group contribution weight must be greater than 0 and no more than 1. The initial exercise stress estimate is `sets × reps × (exercise RPE / 10) × contribution weight`; weight in kilograms is retained as exercise history but is not part of this initial estimate. Muscle-group EWMAs are calculated from logged exercises only.

The report also shows cardiovascular, muscular, neuromuscular, and running-specific load streams with 7-day and 42-day exponentially weighted averages. Cardiovascular load uses the configured HR-reserve estimate; running-specific load uses recorded running kilometres. Muscular and neuromuscular streams use session-RPE load multiplied by starter sport-specific factors in `marathon_coach/recovery.py`; these are explicit, unvalidated modelling assumptions, not physiological conversion factors. They can be calibrated later from training and recovery observations. Load units remain separate, and session coverage is shown so missing RPE, HR, or distance is not silently treated as a measured value.

## Phase 4: fitness and marathon assessment

Set a marathon goal, record a recent race or time trial, then request an assessment:

```powershell
python -m marathon_coach set-marathon-goal --race-name "Spring Marathon" --race-date 2027-04-18 --target-time 04:00:00
python -m marathon_coach add-race-result --date 2026-11-01 --event-name "Autumn 10K" --event-type race --distance-km 10 --time 00:45:00
python -m marathon_coach marathon-readiness --date 2026-12-04
```

The current marathon performance estimate uses the latest recorded result on or before the assessment date and the Riegel formula with the generic exponent `1.06`. This is a starting estimate, not a personalised or guaranteed prediction; the result date and exponent are shown. The assessment compares that current estimate with the goal but does not estimate improvement from future training or assign a probability. A future target projection remains unavailable until a training block and validated individual-response data exist.

Endurance evidence covers the 8 completed calendar weeks before the current week and reports recorded running frequency, mileage, longest known run, and current-week-to-date mileage. Missing run distances are shown, and the 8-week average is withheld if any run in that period has unknown distance. These are descriptive indicators, not a composite readiness score. No VO2-max, threshold, medical, or injury-risk estimate is inferred from the available summary data.

## Phase 5: training-plan generator

After setting a marathon goal, generate a saved plan by providing a Monday start date and preferred sport days. Non-training days become rest days. This example uses a manual baseline:

```powershell
python -m marathon_coach generate-plan --start-date 2026-12-07 --running-days Mon,Wed,Sat,Sun --long-run-day Sun --quality-day Wed --lower-strength-days Fri --upper-strength-days Tue --swim-days Mon --starting-weekly-km 40 --current-longest-run-km 16
python -m marathon_coach show-plan --plan-id <plan-id>
```

If you omit both baseline values, the generator derives them only when each of the latest 4 completed weeks has recorded running distance and a run. Otherwise, provide both `--starting-weekly-km` and `--current-longest-run-km`. The start date must be a Monday at least 8 weeks before the goal race.

The deterministic plan uses base, development, marathon-specific, peak, and taper phases according to the time available; shorter blocks may omit earlier phases. Weekly running volume builds by 5% per build week and the long run by 1.5 km per build week (capped at 32 km and at roughly 55% of the week's volume, unless your current longest run is already above that). Every fourth plan week is a 15% cutback; cutbacks do not reset the build, so the next week continues from the last build week. The final two weeks taper to 65% and 45% of peak planned running volume, with the long run tapering to 65% and 40%. Lower-body strength and HIIT are kept away from key run days, and the scheduler preserves at least one full rest day. Easy runs may share a day with swimming or upper-body strength.

Each run is a structured session whose step distances add up to the planned distance: easy runs, progression runs (easy then goal pace), tempo and goal-pace sessions (warm-up, main block, cool-down), intervals (warm-up, repeated reps with jog recoveries, cool-down; rep length scales with session size), and long runs (with a goal-pace block in the marathon-specific and peak phases, except cutback and taper weeks). `show-plan` and the dashboard list the steps. Paces come from your goal: easy is 40-70 s/km slower than goal marathon pace, and tempo/interval paces come from a 10K pace derived from the goal. If you have recorded a race result, its Riegel-equivalent 10K pace is used instead when it is faster. Existing databases gain a `steps_json` column automatically; plans generated before this change have no steps, so regenerate them to get structured sessions. Accepting an adaptive recommendation removes the steps from that workout.

These are starter rules, not a clinically validated prescription. Review the saved plan before following it; the plan is not adaptive and does not change itself based on completed workouts or recovery.

## Phase 6: adaptive review

After importing or manually entering completed activities, review a saved plan:

```powershell
python -m marathon_coach adapt-plan --plan-id <plan-id> --date 2026-12-10
```

An activity is matched only when exactly one unmatched activity and one unmatched planned workout share the same local date and sport. Ambiguous matches are left untouched. Matched sessions record actual and planned distance/duration, session RPE, and whether measured targets were within 15% for distance or 20% for duration. Missing measurements remain unscored. Past workouts without a match stay unmatched; the engine never adds make-up sessions.

The engine considers recovery observations for the assessment date and high-RPE HIIT/lower-body or full-body strength in the prior 2 days. It can suggest modifying a key run or skipping HIIT/lower-body strength for an upcoming session within 3 days when at least two indicators are present: fatigue or soreness of 7/10 or higher, HRV at least 10% below its matching personal baseline, resting HR at least 5% above baseline, sleep at least 60 minutes below baseline, or recent HIIT/lower-body or full-body strength RPE of 8/10 or higher. Soreness is a general self-report, not muscle-specific. These are conservative, initial heuristics, not medical or injury-risk thresholds.

Recommendations are saved as pending and do not change the plan unless you accept them:

```powershell
python -m marathon_coach resolve-recommendation --recommendation-id <recommendation-id> --decision accept
```

Use `--decision reject` to keep the original workout. Accepted changes and original prescriptions remain in the recommendation audit record. Review each suggestion yourself; this is not a diagnosis or automatic training prescription.

## Phase 7: local dashboard and imports

The dashboard is a React app (built with Vite) served by a small local Python API. Build it once (requires Node.js):

```powershell
cd frontend
npm install
npm run build
cd ..
```

Start the dashboard on the local machine and open http://127.0.0.1:8501:

```powershell
python -m marathon_coach.web
```

Use `--port <number>` to change the port. By default, it uses `runna.sqlite3` in the current directory. To use another database:

```powershell
$env:RUNNA_DATABASE = "C:\path\to\runna.sqlite3"
python -m marathon_coach.web
```

For frontend development, run `python -m marathon_coach.web` and `npm run dev` (in `frontend/`) together; Vite proxies `/api` to the Python server. The server binds to 127.0.0.1 only and rejects non-local `Host` headers.

The dashboard provides weekly overview, saved-plan calendar and approval of pending recommendations, fitness and recovery views, multi-file FIT upload, manual activity and recovery entry, RPE feedback, strength-exercise logging, race-result entry, and heart-rate/goal settings. FIT files are processed locally and deduplicated by content hash.

Garmin Personal API synchronization is supported for your own account. The dashboard reads a local credential and does not request, display, or store the API key.

### Connect a Garmin Personal API key

The official Garmin Personal API client requires Python 3.12 or newer. Install the optional integration:

```powershell
python -m pip install -e ".[garmin]"
```

You do not need to put the key in source code or an environment variable. The official SDK reads its per-user key file at `%USERPROFILE%\.config\garmin\connect-personal-api-key` by default. Create it from PowerShell without echoing the key:

```powershell
$secureKey = Read-Host "Garmin Personal API key" -AsSecureString
$key = [System.Net.NetworkCredential]::new("", $secureKey).Password
$keyPath = Join-Path $HOME ".config\garmin\connect-personal-api-key"
New-Item -ItemType Directory -Force -Path (Split-Path $keyPath) | Out-Null
[System.IO.File]::WriteAllText($keyPath, $key, [System.Text.UTF8Encoding]::new($false))
Remove-Variable key, secureKey
```

The key file is plain text in your user profile, outside the project. Protect your Windows account and do not copy this file into the repository or OneDrive. Alternatively, the SDK also reads `GARMIN_PERSONAL_API_KEY` from the process environment.

Sync a chosen date range (after installing the optional SDK):

```powershell
python -m marathon_coach garmin-sync --start-date 2026-11-25 --end-date 2026-12-04
```

The sync searches activities, downloads each new activity's ZIP, extracts the FIT bytes in memory, then uses the existing FIT parser. Garmin activity IDs are linked to local activity rows, so repeat syncs skip previously imported activities, including a FIT file imported manually before the API sync. Sync is user-triggered; no background polling is configured. The official SDK caches its 24-hour bearer token in the current user's configuration directory as a plain-text file; protect that directory. The personal API key itself is read from the environment variable or the SDK's default per-user key file, not from the application database.

The Personal API is intended for access to your own Garmin data, not a multi-user service. API key expiry and access remain controlled by Garmin; revoke or regenerate the key from Garmin Connect if it is compromised.

FIT files are deduplicated by content hash. The original FIT bytes are retained in the local SQLite database, while parsed session summaries are stored separately. FIT files may contain GPS and other sensitive information; the application does not encrypt the database, so keep it in a suitably protected location.

## Current boundaries

Garmin synchronization requires the optional Python 3.12+ extra and a locally configured Personal API key. It is manual, reads only the user's own activity data, and does not import daily health endpoints yet. FIT files remain available as a fallback. The app does not parse FIT time-series samples or learn individual response factors. Workout changes require explicit acceptance of a pending recommendation. Recovery observations, race results, and exercise logs can be entered manually. Maximum and resting heart rates must be configured by the athlete; no defaults are assumed.

Run the focused tests with:

```powershell
python -m unittest discover -s tests -v
```
