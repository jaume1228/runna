import hashlib
import io
import zipfile
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

from fitparse import FitParseError

from marathon_coach.fit_import import parse_fit_content
from marathon_coach.storage import ActivityStore

PAGE_SIZE = 20


class GarminSyncError(RuntimeError):
    """A safe-to-display Garmin Personal API or activity import error."""


@dataclass(frozen=True)
class GarminSyncResult:
    listed_activities: int
    downloaded_activities: int
    imported_sessions: int
    duplicate_sessions: int
    skipped_existing_activities: int


def _activity_list(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = next(
            (
                payload[key]
                for key in ("activities", "activityList", "data")
                if isinstance(payload.get(key), list)
            ),
            None,
        )
        if items is None:
            raise GarminSyncError("Garmin returned an unrecognized activity-list response.")
    else:
        raise GarminSyncError("Garmin returned an unrecognized activity-list response.")
    if any(not isinstance(item, dict) for item in items):
        raise GarminSyncError("Garmin returned an invalid activity entry.")
    return items


def _activity_id(item: dict[str, Any]) -> str:
    value = item.get("activityId")
    if isinstance(value, bool) or value is None:
        raise GarminSyncError("Garmin returned an activity without an activityId.")
    activity_id = str(value)
    if not activity_id.isascii() or not activity_id.isdecimal() or int(activity_id) <= 0:
        raise GarminSyncError("Garmin returned an invalid activityId.")
    return activity_id


def _fit_file_from_zip(content: bytes, activity_id: str) -> bytes:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            fit_members = [
                member
                for member in archive.infolist()
                if not member.is_dir() and member.filename.lower().endswith(".fit")
            ]
            if len(fit_members) != 1:
                raise GarminSyncError(
                    f"Garmin activity {activity_id} contained {len(fit_members)} FIT files; "
                    "expected exactly one."
                )
            member = fit_members[0]
            if member.file_size > 100 * 1024 * 1024:
                raise GarminSyncError(
                    f"Garmin activity {activity_id} FIT file exceeds the 100 MB import limit."
                )
            return archive.read(member)
    except zipfile.BadZipFile as exc:
        raise GarminSyncError(f"Garmin activity {activity_id} download was not a valid ZIP file.") from exc


def sync_garmin_activities(
    store: ActivityStore,
    start_date: date,
    end_date: date,
) -> GarminSyncResult:
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise ValueError("start_date must be a date")
    if not isinstance(end_date, date) or isinstance(end_date, datetime):
        raise ValueError("end_date must be a date")
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date")

    try:
        from garmin_personal_api import (
            GarminPersonalApiClient,
            GarminPersonalApiError,
            PersonalApiAuthenticator,
            resolve_api_key,
        )
        import requests
    except ImportError as exc:
        raise GarminSyncError(
            "Garmin API support requires Python 3.12+ and the optional dependency. "
            'Install it with: python -m pip install -e ".[garmin]"'
        ) from exc

    listed = 0
    downloaded = 0
    imported_sessions = 0
    duplicate_sessions = 0
    skipped_existing = 0
    seen_activity_ids: set[str] = set()

    try:
        with PersonalApiAuthenticator() as authenticator:
            token = authenticator.obtain_token(resolve_api_key())
        with GarminPersonalApiClient(token.access_token) as client:
            offset = 0
            while True:
                page = _activity_list(
                    client.search_activities(
                        start=offset,
                        limit=PAGE_SIZE,
                        start_date=start_date.isoformat(),
                        end_date=end_date.isoformat(),
                    )
                )
                if not page:
                    break
                listed += len(page)
                for item in page:
                    activity_id = _activity_id(item)
                    if activity_id in seen_activity_ids:
                        continue
                    seen_activity_ids.add(activity_id)
                    if store.has_external_activity("garmin_personal", activity_id):
                        skipped_existing += 1
                        continue

                    archive = client.download_activity(activity_id)
                    fit_content = _fit_file_from_zip(archive, activity_id)
                    fit_sha256 = hashlib.sha256(fit_content).hexdigest()
                    try:
                        activities = parse_fit_content(fit_content, fit_sha256)
                    except (FitParseError, ValueError) as exc:
                        raise GarminSyncError(
                            f"Could not parse FIT data for Garmin activity {activity_id}: {exc}"
                        ) from exc
                    source_prefix = f"garmin:{activity_id}:"
                    garmin_activities = [
                        replace(activity, source_id=f"{source_prefix}{index}")
                        for index, activity in enumerate(activities)
                    ]
                    result = store.import_fit_content(
                        fit_content,
                        f"garmin-{activity_id}.fit",
                        fit_sha256,
                        garmin_activities,
                    )
                    if not result.activity_ids:
                        raise GarminSyncError(
                            f"Garmin activity {activity_id} produced no stored sessions."
                        )
                    store.link_external_activity(
                        "garmin_personal",
                        activity_id,
                        result.activity_ids[0],
                    )
                    downloaded += 1
                    imported_sessions += result.imported_count
                    duplicate_sessions += result.duplicate_count
                if len(page) < PAGE_SIZE:
                    break
                offset += len(page)
    except GarminPersonalApiError as exc:
        raise GarminSyncError(f"Garmin Personal API request failed: {exc}") from exc
    except requests.RequestException as exc:
        raise GarminSyncError(f"Garmin Personal API network request failed: {exc}") from exc

    return GarminSyncResult(
        listed_activities=listed,
        downloaded_activities=downloaded,
        imported_sessions=imported_sessions,
        duplicate_sessions=duplicate_sessions,
        skipped_existing_activities=skipped_existing,
    )
