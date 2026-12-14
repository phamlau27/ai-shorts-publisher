import copy
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from publisher import CheckError
from cloud_engine import eligible_jobs, create_entry, submit_one, validate_state, refresh_statuses
from publish_adapters import (youtube_metadata, youtube_location, FacebookAdapter, YouTubeAdapter,
                              YT_UPLOAD, YT_VIDEOS)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
FILES = {"test.mp4": [{"id": "file", "mimeType": "video/mp4", "size": "10"}]}
JOB = {"job_id": "job-1", "status": "queued", "approved": True,
       "rights_confirmed": True, "platform": "youtube", "account_id": "test-account",
       "video": "test.mp4", "video_sha256": "a"*64, "title": "Test only",
       "description": "test", "hashtags": ["#Shorts"], "scheduled_at": "2025-12-31T23:00:00Z",
       "privacy": "private", "made_for_kids": False, "made_with_ai": True}
ACCOUNTS = {"youtube": "test-account", "facebook": "123456789012345"}
EMPTY = {"schema_version": 1, "records": {}}


def plan(job, state=EMPTY):
    return eligible_jobs({"schema_version": 1, "jobs": [job]}, FILES, state, ACCOUNTS, NOW)


class FakeStore:
    def __init__(self):
        self.saved = copy.deepcopy(EMPTY)
        self.fail_save = False
        self.writes = 0

    def save(self, old, new):
        if self.fail_save or self.saved != old:
            raise CheckError("write failed")
        self.saved = copy.deepcopy(new)
        self.writes += 1
        return copy.deepcopy(new)

    def download(self, item, job, path):
        path.write_bytes(b"fake")

    def verify_job(self, job):
        pass


class EngineTests(unittest.TestCase):
    def test_due(self):
        self.assertEqual(len(plan(JOB)[0]), 1)

    def test_not_authorized(self):
        for change in [{"approved": False}, {"rights_confirmed": False},
                       {"imported_history": True}, {"account_id": "other"},
                       {"scheduled_at": "2026-02-01T00:00:00Z"}, {"status": "published"}]:
            self.assertEqual(len(plan(dict(JOB, **change))[0]), 0)

    def test_reservation_blocks_same_id_or_content(self):
        for status in ("submitting", "submitted", "published", "review_required"):
            record = dict(create_entry(JOB), status=status, remote_id="abc12345678")
            state = {"schema_version": 1, "records": {JOB["job_id"]: record}}
            self.assertEqual(len(plan(JOB, state)[0]), 0)
            self.assertEqual(len(plan(dict(JOB, job_id="job-2"), state)[0]), 0)

    def test_invalid_state(self):
        with self.assertRaises(CheckError):
            validate_state({"schema_version": 1, "records": {"bad": {}}})

    def test_declared_metadata(self):
        meta = youtube_metadata(JOB)
        self.assertEqual(meta["status"], {"privacyStatus": "private",
            "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True})
        self.assertIn("#Shorts", meta["snippet"]["description"])

    def test_url_allowlist(self):
        youtube_location(YT_UPLOAD + "?upload_id=test")
        for url in ("http://www.googleapis.com/upload/youtube/v3/videos?upload_id=x",
                    "https://evil.test/upload/youtube/v3/videos?upload_id=x",
                    "https://www.googleapis.com/other?upload_id=x"):
            with self.assertRaises(CheckError):
                youtube_location(url)

    @patch("cloud_engine.inspect_video")
    def test_reservation_before_upload_and_acceptance(self, probe):
        store = FakeStore()
        api = Mock(account=JOB["account_id"])
        def upload(job, path, checkpoint):
            self.assertEqual(store.saved["records"][JOB["job_id"]]["status"], "submitting")
            checkpoint("remote-started", "abc12345678")
            return "abc12345678"
        api.upload.side_effect = upload
        with tempfile.TemporaryDirectory() as d:
            state = submit_one(store, EMPTY, JOB, FILES["test.mp4"][0], api, Path(d)/"v.mp4")
        self.assertEqual(state["records"][JOB["job_id"]]["status"], "submitted")
        self.assertEqual(state["records"][JOB["job_id"]]["remote_id"], "abc12345678")

    @patch("cloud_engine.inspect_video")
    def test_failed_reservation_never_uploads(self, probe):
        store = FakeStore()
        store.fail_save = True
        api = Mock(account=JOB["account_id"])
        with tempfile.TemporaryDirectory() as d, self.assertRaises(CheckError):
            submit_one(store, EMPTY, JOB, FILES["test.mp4"][0], api, Path(d)/"v.mp4")
        api.upload.assert_not_called()

    @patch("cloud_engine.inspect_video")
    def test_ambiguous_upload_blocks_retry(self, probe):
        store = FakeStore()
        api = Mock(account=JOB["account_id"])
        api.upload.side_effect = TimeoutError()
        with tempfile.TemporaryDirectory() as d, self.assertRaises(CheckError):
            submit_one(store, EMPTY, JOB, FILES["test.mp4"][0], api, Path(d)/"v.mp4")
        self.assertEqual(store.saved["records"][JOB["job_id"]]["status"], "review_required")
        self.assertEqual(len(plan(dict(JOB, job_id="new-id"), store.saved)[0]), 0)
        api.upload.assert_called_once()

    def test_refresh_status_not_reupload(self):
        store = FakeStore()
        store.saved["records"]["job-1"] = dict(create_entry(JOB), status="submitted", remote_id="abc12345678")
        api = Mock()
        api.status.return_value = "private_ready"
        state = refresh_statuses(store, copy.deepcopy(store.saved), lambda p: api)
        self.assertEqual(state["records"]["job-1"]["status"], "private_ready")
        api.upload.assert_not_called()

    @patch("cloud_engine.inspect_video")
    def test_changed_queue_never_uploads(self, probe):
        store = FakeStore()
        store.verify_job = Mock(side_effect=CheckError("cancelled"))
        api = Mock(account=JOB["account_id"])
        with tempfile.TemporaryDirectory() as d, self.assertRaises(CheckError):
            submit_one(store, EMPTY, JOB, FILES["test.mp4"][0], api, Path(d)/"v.mp4")
        self.assertEqual(store.writes, 0)
        api.upload.assert_not_called()

    def test_youtube_upload_protocol(self):
        api = YouTubeAdapter.__new__(YouTubeAdapter)
        api.account = JOB["account_id"]
        api.headers = {"Authorization": "Bearer dummy"}
        api.session = Mock()
        api.session.post.return_value = Mock(status_code=200, headers={"Location": YT_UPLOAD + "?upload_id=test"})
        api.session.put.return_value = Mock(status_code=201)
        api.session.put.return_value.json.return_value = {"id": "abc12345678"}
        checkpoint = Mock()
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"v.mp4"
            p.write_bytes(b"test")
            self.assertEqual(api.upload(JOB, p, checkpoint), "abc12345678")
        api.session.post.assert_called_once()
        api.session.put.assert_called_once()
        self.assertEqual(api.session.post.call_args.kwargs["json"]["status"]["privacyStatus"], "private")
        self.assertEqual([x.args for x in checkpoint.call_args_list],
                         [("youtube_upload_started", None), ("youtube_upload_returned", "abc12345678")])

    def test_facebook_upload_protocol(self):
        api = FacebookAdapter.__new__(FacebookAdapter)
        api.account = ACCOUNTS["facebook"]
        api.token = "dummy"
        api.headers = {"Authorization": "Bearer dummy"}
        api.session = Mock()
        video_id = "123456789012345"
        url = "https://rupload.facebook.com/video-upload/v27.0/" + video_id
        def response(body):
            r = Mock(status_code=200)
            r.json.return_value = body
            return r
        api.session.post.side_effect = [response({"video_id": video_id, "upload_url": url}),
                                        response({"success": True}), response({"success": True})]
        checkpoint = Mock()
        job = dict(JOB, platform="facebook", account_id=api.account, privacy="public")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"v.mp4"
            p.write_bytes(b"test")
            self.assertEqual(api.upload(job, p, checkpoint), video_id)
        first, second, third = api.session.post.call_args_list
        self.assertEqual(first.kwargs["data"]["upload_phase"], "start")
        self.assertEqual(second.args[0], url)
        self.assertEqual(second.kwargs["headers"]["file_size"], "4")
        self.assertEqual(third.kwargs["data"]["video_state"], "PUBLISHED")
        self.assertEqual(third.kwargs["data"]["is_ai_generated"], "true")
        self.assertEqual([x.args for x in checkpoint.call_args_list],
                         [("facebook_upload_started", video_id), ("facebook_finish_pending", video_id),
                          ("facebook_finish_returned", video_id)])

    def test_youtube_status_mismatch(self):
        api = YouTubeAdapter.__new__(YouTubeAdapter)
        api.account = JOB["account_id"]
        api.headers = {}
        api.session = Mock()
        api.session.get.return_value = Mock(status_code=200)
        api.session.get.return_value.json.return_value = {"items": [{"id": "abc12345678",
             "snippet": {"channelId": api.account}, "status": {"uploadStatus": "processed", "privacyStatus": "private"}}]}
        entry = dict(create_entry(JOB), remote_id="abc12345678")
        self.assertEqual(api.status(entry), "private_ready")
        self.assertEqual(api.status(dict(entry, privacy="public")), "review_required")

    def test_facebook_status_waits_for_publish(self):
        api = FacebookAdapter.__new__(FacebookAdapter)
        api.account = ACCOUNTS["facebook"]
        api.headers = {}
        api.session = Mock()
        api.session.get.return_value = Mock(status_code=200)
        entry = {"remote_id": "123456789012345", "account_id": api.account}
        response = {"id": entry["remote_id"], "status": {"video_status": "ready",
                     "publishing_phase": {"status": "not_started"}}}
        api.session.get.return_value.json.return_value = response
        self.assertEqual(api.status(entry), "submitted")
        response["status"]["publishing_phase"]["status"] = "complete"
        self.assertEqual(api.status(entry), "published")


if __name__ == "__main__":
    unittest.main()
