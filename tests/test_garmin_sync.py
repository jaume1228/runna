import hashlib
import io
import sys
import tempfile
import types
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from marathon_coach.garmin_sync import sync_garmin_activities
from marathon_coach.models import Activity
from marathon_coach.storage import ActivityStore


def _activity_for_import(content: bytes, sha256: str) -> list[Activity]:
    return [
        Activity(
            sport_type="running",
            start_time=datetime(2026, 12, 1, 8),
            duration_seconds=1800,
            distance_m=5000,
            source="fit",
            source_id=f"{sha256}:0",
            raw_import_sha256=sha256,
        )
    ]


def _activity_archive() -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("garmin-activity.fit", b"sample fit data")
    return data.getvalue()


class FakeAuthenticator:
    def __enter__(self) -> "FakeAuthenticator":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def obtain_token(self, api_key: str) -> types.SimpleNamespace:
        if api_key != "local-test-key":
            raise AssertionError("Unexpected API key source")
        return types.SimpleNamespace(access_token="fake-bearer-token")


class FakeClient:
    download_count = 0

    def __init__(self, token: str):
        if token != "fake-bearer-token":
            raise AssertionError("Unexpected bearer token")

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def search_activities(self, **kwargs: object) -> list[dict[str, int]]:
        return [{"activityId": 123}] if kwargs["start"] == 0 else []

    def download_activity(self, activity_id: str) -> bytes:
        if activity_id != "123":
            raise AssertionError("Unexpected activity ID")
        type(self).download_count += 1
        return _activity_archive()


class GarminSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.temp_dir.name) / "activities.sqlite3")
        self.store.initialize()
        FakeClient.download_count = 0
        self.fake_api = types.ModuleType("garmin_personal_api")
        self.fake_api.GarminPersonalApiError = RuntimeError
        self.fake_api.PersonalApiAuthenticator = FakeAuthenticator
        self.fake_api.GarminPersonalApiClient = FakeClient
        self.fake_api.resolve_api_key = lambda: "local-test-key"
        self.api_patch = patch.dict(sys.modules, {"garmin_personal_api": self.fake_api})
        self.api_patch.start()
        self.fit_parser_patch = patch(
            "marathon_coach.garmin_sync.parse_fit_content",
            side_effect=_activity_for_import,
        )
        self.fit_parser_patch.start()

    def tearDown(self) -> None:
        self.fit_parser_patch.stop()
        self.api_patch.stop()
        self.temp_dir.cleanup()

    def test_sync_downloads_fit_and_deduplicates_by_garmin_activity_id(self) -> None:
        first = sync_garmin_activities(
            self.store,
            datetime(2026, 12, 1).date(),
            datetime(2026, 12, 4).date(),
        )
        second = sync_garmin_activities(
            self.store,
            datetime(2026, 12, 1).date(),
            datetime(2026, 12, 4).date(),
        )

        self.assertEqual(first.listed_activities, 1)
        self.assertEqual(first.downloaded_activities, 1)
        self.assertEqual(first.imported_sessions, 1)
        self.assertEqual(second.downloaded_activities, 0)
        self.assertEqual(second.skipped_existing_activities, 1)
        self.assertEqual(FakeClient.download_count, 1)
        self.assertTrue(self.store.has_activity_source_prefix("garmin:123:"))
        self.assertTrue(self.store.has_external_activity("garmin_personal", "123"))
        with self.store._connection() as connection:
            row = connection.execute(
                "SELECT source_id, raw_import_sha256 FROM activities"
            ).fetchone()
            raw_import = connection.execute("SELECT content FROM raw_imports").fetchone()
        self.assertEqual(row["source_id"], "garmin:123:0")
        self.assertEqual(row["raw_import_sha256"], hashlib.sha256(b"sample fit data").hexdigest())
        self.assertEqual(raw_import["content"], b"sample fit data")

    def test_api_sync_links_activity_already_imported_as_a_local_fit_file(self) -> None:
        fit_content = b"sample fit data"
        fit_hash = hashlib.sha256(fit_content).hexdigest()
        local_import = self.store.import_fit_content(
            fit_content,
            "local-run.fit",
            fit_hash,
            _activity_for_import(fit_content, fit_hash),
        )

        result = sync_garmin_activities(
            self.store,
            datetime(2026, 12, 1).date(),
            datetime(2026, 12, 4).date(),
        )

        self.assertEqual(result.downloaded_activities, 1)
        self.assertEqual(result.imported_sessions, 0)
        self.assertEqual(result.duplicate_sessions, 1)
        self.assertTrue(self.store.has_external_activity("garmin_personal", "123"))
        with self.store._connection() as connection:
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM activities"
            ).fetchone()["count"]
            link = connection.execute(
                """
                SELECT activity_id FROM activity_external_ids
                WHERE provider = 'garmin_personal' AND external_id = '123'
                """
            ).fetchone()
        self.assertEqual(count, 1)
        self.assertEqual(link["activity_id"], local_import.activity_ids[0])

    def test_fit_import_deduplicates_stable_source_ids_across_changed_content(self) -> None:
        first_content = b"first FIT bytes"
        first_hash = hashlib.sha256(first_content).hexdigest()
        existing_activity = Activity(
            sport_type="running",
            start_time=datetime(2026, 12, 1, 8),
            duration_seconds=1800,
            distance_m=5000,
            source="fit",
            source_id="garmin:123:0",
            raw_import_sha256=first_hash,
        )
        first = self.store.import_fit_content(
            first_content,
            "garmin-123.fit",
            first_hash,
            [existing_activity],
        )
        second_content = b"updated FIT bytes"
        second_hash = hashlib.sha256(second_content).hexdigest()
        duplicate_activity = Activity(
            sport_type="running",
            start_time=datetime(2026, 12, 1, 8),
            duration_seconds=1800,
            distance_m=5100,
            source="fit",
            source_id="garmin:123:0",
            raw_import_sha256=second_hash,
        )
        second = self.store.import_fit_content(
            second_content,
            "garmin-123.fit",
            second_hash,
            [duplicate_activity],
        )
        third = self.store.import_fit_content(
            second_content,
            "garmin-123.fit",
            second_hash,
            [duplicate_activity],
        )

        self.assertEqual(first.imported_count, 1)
        self.assertEqual(second.imported_count, 0)
        self.assertEqual(second.duplicate_count, 1)
        self.assertEqual(first.activity_ids, second.activity_ids)
        self.assertEqual(third.activity_ids, second.activity_ids)
        self.assertEqual(third.duplicate_count, 1)
        with self.store._connection() as connection:
            count = connection.execute("SELECT COUNT(*) AS count FROM activities").fetchone()["count"]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
