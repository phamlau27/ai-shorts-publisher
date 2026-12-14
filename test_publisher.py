import copy
import unittest
from datetime import datetime, timezone
from publisher import CheckError, plan_queue

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
VIDEO = {"clip.mp4": [{"mimeType": "video/mp4", "size": "123"}]}
JOB = {
    "job_id": "test-1", "status": "queued", "approved": True,
    "platform": "youtube", "account_id": "test-channel",
    "video": "clip.mp4", "video_sha256": "a"*64,
    "title": "Dry run only", "description": "",
    "made_for_kids": False, "made_with_ai": True,
    "privacy": "private", "scheduled_at": "2025-12-31T23:00:00Z",
}


def queue(*jobs):
    return {"schema_version": 1, "jobs": list(jobs)}


class PlannerTests(unittest.TestCase):
    def plan(self, *jobs, files=VIDEO):
        return plan_queue(queue(*jobs), files, NOW)

    def test_empty(self):
        self.assertEqual(self.plan()["due"], 0)

    def test_due(self):
        self.assertEqual(self.plan(JOB)["due"], 1)

    def test_future(self):
        self.assertEqual(self.plan(dict(JOB, scheduled_at="2026-01-02T00:00:00+07:00"))["future"], 1)

    def test_unapproved(self):
        self.assertEqual(self.plan(dict(JOB, approved="true"))["unapproved"], 1)

    def test_old_and_ambiguous_submission(self):
        for status in ("published", "submitted", "submitting", "cancelled", "failed", "review_required"):
            self.assertEqual(self.plan(dict(JOB, status=status))["due"], 0)

    def test_duplicate_id(self):
        with self.assertRaises(CheckError):
            self.plan(JOB, copy.deepcopy(JOB))

    def test_duplicate_target(self):
        with self.assertRaises(CheckError):
            self.plan(JOB, dict(JOB, job_id="test-2"))

    def test_missing_video(self):
        self.assertEqual(self.plan(JOB, files={})["missing_video"], 1)

    def test_ambiguous_video(self):
        self.assertEqual(self.plan(JOB, files={"clip.mp4": VIDEO["clip.mp4"]*2})["missing_video"], 1)

    def test_timezone_required(self):
        with self.assertRaises(CheckError):
            self.plan(dict(JOB, scheduled_at="2025-12-31T23:00:00"))

    def test_no_legacy_queue(self):
        with self.assertRaises(CheckError):
            plan_queue([JOB], VIDEO, NOW)

    def test_path_rejected(self):
        with self.assertRaises(CheckError):
            self.plan(dict(JOB, video="../clip.mp4"))

    def test_declarations_required(self):
        with self.assertRaises(CheckError):
            self.plan(dict(JOB, made_for_kids="false"))

    def test_invalid_privacy(self):
        with self.assertRaises(CheckError):
            self.plan(dict(JOB, platform="facebook", privacy="private"))

    def test_distinct_platform(self):
        self.assertEqual(self.plan(JOB, dict(JOB, job_id="fb", platform="facebook", privacy="public"))["due"], 2)


if __name__ == "__main__":
    unittest.main()
