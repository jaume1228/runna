"""Local JSON API and static file server for the React dashboard."""

import argparse
import hashlib
import json
import mimetypes
import os
import re
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fitparse import FitParseError

from marathon_coach.fit_import import parse_fit_content
from marathon_coach.garmin_sync import GarminSyncError, sync_garmin_activities
from marathon_coach.models import Activity, SPORT_TYPES, STRENGTH_TYPES
from marathon_coach.recovery import MUSCLE_GROUPS
from marathon_coach.storage import ActivityStore
from marathon_coach.training import TrainingPreferences
from marathon_coach.workouts import format_steps

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAY_INDEX = {day: index for index, day in enumerate(WEEKDAYS)}
STATIC_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}


def parse_duration(value: str) -> int:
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


def optional_float(value: object, label: str) -> float | None:
    if value is None or not str(value).strip():
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a number") from exc


def optional_int(value: object, label: str) -> int | None:
    if value is None or not str(value).strip():
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a whole number") from exc


def optional_text(value: object) -> str | None:
    return value or None


def weekday_indexes(names: list[str]) -> tuple[int, ...]:
    return tuple(DAY_INDEX[name] for name in names)


def encode(value: object) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"Cannot serialise {type(value).__name__}")


class Api:
    def __init__(self, store: ActivityStore, database_path: Path):
        self.store = store
        self.database_path = database_path
        self.routes = [
            ("GET", "/api/state", self.state),
            ("GET", "/api/overview", self.overview),
            ("GET", "/api/activities", self.activities),
            ("GET", "/api/fitness", self.fitness),
            ("GET", "/api/recovery", self.recovery),
            ("GET", r"/api/plans/([^/]+)", self.plan),
            ("POST", "/api/plans", self.generate_plan),
            ("POST", r"/api/plans/([^/]+)/evaluate", self.evaluate_plan),
            ("POST", r"/api/recommendations/([^/]+)/(accept|reject)", self.resolve_recommendation),
            ("POST", "/api/fit", self.import_fit),
            ("POST", "/api/garmin-sync", self.garmin_sync),
            ("POST", "/api/activities", self.add_activity),
            ("POST", r"/api/activities/([^/]+)/rpe", self.update_rpe),
            ("POST", "/api/strength-exercises", self.add_strength_exercise),
            ("POST", "/api/race-results", self.add_race_result),
            ("POST", "/api/recovery", self.record_recovery),
            ("POST", "/api/goal", self.set_goal),
            ("POST", "/api/heart-rate-profile", self.set_heart_rate_profile),
        ]

    def state(self, today, query, body):
        return {
            "database": str(self.database_path),
            "today": today,
            "goal": self.store.get_marathon_goal(),
            "heart_rate_profile": self.store.get_heart_rate_profile(),
            "plans": self.store.list_training_plans(),
            "weekdays": WEEKDAYS,
            "sport_types": sorted(SPORT_TYPES),
            "strength_types": sorted(STRENGTH_TYPES),
            "muscle_groups": sorted(MUSCLE_GROUPS),
        }

    def overview(self, today, query, body):
        return self.store.get_weekly_summary(today - timedelta(days=today.weekday()))

    def activities(self, today, query, body):
        days = int(query.get("days", ["13"])[0])
        return self.store.list_activities(today - timedelta(days=days), today)

    def fitness(self, today, query, body):
        return self.store.get_marathon_assessment(today)

    def recovery(self, today, query, body):
        report = self.store.get_recovery_report(today)
        observations = self.store.list_recovery_observations(today - timedelta(days=27), today)
        hrv_source = next(
            (
                (record.hrv_type, record.hrv_source)
                for record in reversed(observations)
                if record.hrv is not None
            ),
            None,
        )
        hrv_history = None
        if hrv_source is not None:
            hrv_history = {
                "type": hrv_source[0],
                "source": hrv_source[1],
                "records": [
                    {"date": record.observation_date, "hrv": record.hrv}
                    for record in observations
                    if record.hrv is not None
                    and (record.hrv_type, record.hrv_source) == hrv_source
                ],
            }
        return {"report": report, "hrv_history": hrv_history}

    def plan(self, today, query, body, plan_id):
        plan = self.store.get_training_plan(plan_id)
        data = asdict(plan)
        for workout, row in zip(plan.workouts, data["workouts"]):
            row["session"] = " · ".join(line.strip() for line in format_steps(list(workout.steps)))
        data["recommendations"] = self.store.list_pending_recommendations(plan_id)
        return data

    def generate_plan(self, today, query, body):
        if not body["long_run_day"]:
            raise ValueError("Select the preferred long-run day")
        preferences = TrainingPreferences(
            running_days=weekday_indexes(body["running_days"]),
            long_run_day=DAY_INDEX[body["long_run_day"]],
            quality_day=DAY_INDEX[body["quality_day"]] if body["quality_day"] else None,
            lower_strength_days=weekday_indexes(body["lower_days"]),
            upper_strength_days=weekday_indexes(body["upper_days"]),
            hiit_days=weekday_indexes(body["hiit_days"]),
            swim_days=weekday_indexes(body["swim_days"]),
        )
        weekly_km = float(body["weekly_km"]) if body["manual_baseline"] else None
        longest_km = float(body["longest_run_km"]) if body["manual_baseline"] else None
        return self.store.generate_training_plan(
            date.fromisoformat(body["start_date"]), preferences, weekly_km, longest_km
        )

    def evaluate_plan(self, today, query, body, plan_id):
        return self.store.evaluate_training_plan(plan_id, today)

    def resolve_recommendation(self, today, query, body, recommendation_id, decision):
        return self.store.resolve_recommendation(recommendation_id, decision)

    def import_fit(self, today, query, body):
        content = body
        digest = hashlib.sha256(content).hexdigest()
        activities = parse_fit_content(content, digest)
        return self.store.import_fit_content(content, query["name"][0], digest, activities)

    def garmin_sync(self, today, query, body):
        return sync_garmin_activities(
            self.store,
            date.fromisoformat(body["start_date"]),
            date.fromisoformat(body["end_date"]),
        )

    def add_activity(self, today, query, body):
        distance_km = optional_float(body["distance_km"], "Distance")
        activity = Activity(
            sport_type=body["sport"],
            start_time=datetime.fromisoformat(f"{body['date']}T{body['time']}"),
            duration_seconds=round(float(body["duration_minutes"]) * 60),
            distance_m=None if distance_km is None else distance_km * 1000,
            avg_hr=optional_float(body["average_hr"], "Average HR"),
            session_rpe=optional_float(body["rpe"], "Session RPE"),
            strength_type=body["strength_type"] if body["sport"] == "strength" else None,
            notes=optional_text(body["notes"]),
        )
        return self.store.add_activity(activity)

    def update_rpe(self, today, query, body, activity_id):
        self.store.update_session_rpe(activity_id, float(body["rpe"]))
        return {}

    def add_strength_exercise(self, today, query, body):
        weights = {group: float(value) for group, value in body["muscle_groups"].items() if float(value) > 0}
        exercise_id = self.store.add_strength_exercise(
            body["activity_id"],
            body["exercise_name"],
            int(body["sets"]),
            int(body["reps"]),
            float(body["exercise_rpe"]),
            weights,
            optional_float(body["weight_kg"], "Weight"),
        )
        return {"exercise_id": exercise_id}

    def add_race_result(self, today, query, body):
        return self.store.add_race_result(
            date.fromisoformat(body["date"]),
            body["event_name"],
            body["event_type"],
            round(float(body["distance_km"]) * 1000),
            parse_duration(body["duration"]),
        )

    def record_recovery(self, today, query, body):
        self.store.record_recovery(
            date.fromisoformat(body["date"]),
            hrv=optional_float(body["hrv"], "HRV"),
            hrv_type=optional_text(body["hrv_type"]),
            hrv_source=optional_text(body["hrv_source"]),
            resting_hr=optional_float(body["resting_hr"], "Resting HR"),
            resting_hr_source=optional_text(body["resting_hr_source"]),
            sleep_duration_min=optional_int(body["sleep_duration"], "Sleep duration"),
            sleep_duration_source=optional_text(body["sleep_duration_source"]),
            sleep_quality=optional_float(body["sleep_quality"], "Sleep quality"),
            sleep_quality_source=optional_text(body["sleep_quality_source"]),
            subjective_fatigue=optional_float(body["fatigue"], "Fatigue"),
            soreness=optional_float(body["soreness"], "Soreness"),
        )
        return {}

    def set_goal(self, today, query, body):
        self.store.set_marathon_goal(
            body["race_name"],
            date.fromisoformat(body["race_date"]),
            parse_duration(body["target_time"]),
        )
        return {}

    def set_heart_rate_profile(self, today, query, body):
        self.store.set_heart_rate_profile(
            max_hr=float(body["max_hr"]), resting_hr=float(body["resting_hr"])
        )
        return {}


def make_handler(api: Api) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def send_json(self, status: HTTPStatus, payload: object) -> None:
            data = json.dumps(payload, default=encode).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def dispatch(self, method: str) -> None:
            # Rejecting foreign Host headers blocks DNS rebinding against the local server.
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in LOCAL_HOSTS:
                self.send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host"})
                return
            url = urlparse(self.path)
            if not url.path.startswith("/api/"):
                self.serve_static(url.path)
                return
            body = b""
            if method == "POST":
                # Non-simple content types force a CORS preflight, which this server never grants.
                content_type = self.headers.get("Content-Type", "")
                if content_type not in ("application/json", "application/octet-stream"):
                    self.send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Unsupported content type"})
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if content_type == "application/json":
                    try:
                        body = json.loads(body)
                    except ValueError:
                        self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
                        return
            for route_method, pattern, handler in api.routes:
                match = re.fullmatch(pattern, url.path)
                if route_method == method and match:
                    try:
                        result = handler(date.today(), parse_qs(url.query), body, *match.groups())
                    except (ValueError, LookupError, FitParseError, GarminSyncError) as exc:
                        self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    else:
                        self.send_json(HTTPStatus.OK, result)
                    return
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def serve_static(self, request_path: str) -> None:
            target = STATIC_DIR / (request_path.lstrip("/") or "index.html")
            if not target.resolve().is_relative_to(STATIC_DIR) or not target.is_file():
                self.send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "Not found. Build the frontend with 'npm install && npm run build' in frontend/."},
                )
                return
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Runna Coach dashboard.")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args()
    database_path = Path(os.environ.get("RUNNA_DATABASE", "runna.sqlite3"))
    store = ActivityStore(database_path)
    store.initialize()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(Api(store, database_path)))
    print(f"Runna Coach dashboard: http://127.0.0.1:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
