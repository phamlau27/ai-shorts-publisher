import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from cloud_approval import CloudApproval, is_approved, _target_fingerprint
from test_cloud_engine import JOB

class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        folder = self.root / "cloud_publisher"
        folder.mkdir()
        self.q = folder / "queue.json"
        self.state = folder / "publisher_state.json"
        self.job = dict(copy.deepcopy(JOB), approved=False)
        self.q.write_text(json.dumps({"schema_version":1,"jobs":[self.job]}))
        self.state.write_text('{"schema_version":1,"records":{}}')
        self.control = CloudApproval(self.root)
        self.schedule = (datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    def approve(self, confirmation="APPROVE", schedule=None):
        return self.control.change(self.job["job_id"],"approve",confirmation=confirmation,
                                   scheduled_at=schedule or self.schedule)
    def test_approve_exact_and_preserve_state(self):
        before = self.state.read_bytes()
        result = self.approve()
        self.assertTrue(is_approved(result))
        self.assertTrue(self.control.list_jobs()[0]["approval_valid"])
        self.assertEqual(self.state.read_bytes(),before)
        self.assertEqual(len(list((self.root/"backups"/"cloud_queue").glob("*.json"))),1)
    def test_explicit_confirmation(self):
        before = self.q.read_bytes()
        with self.assertRaises(ValueError): self.approve("NO")
        self.assertEqual(self.q.read_bytes(),before)
    def test_past_schedule_rejected(self):
        with self.assertRaises(ValueError): self.approve(schedule="2020-01-01T00:00:00+00:00")
    def test_cancel_no_file_delete(self):
        self.approve()
        result = self.control.change(self.job["job_id"],"cancel",confirmation="CANCEL")
        self.assertEqual(result["status"],"cancelled")
        self.assertFalse(result["approved"])
        self.assertFalse(is_approved(result))
    def test_existing_submission_blocks_approval(self):
        self.state.write_text(json.dumps({"schema_version":1,"records":
            {"old":{"fingerprint":_target_fingerprint(self.job)}}}))
        with self.assertRaises(ValueError): self.approve()
