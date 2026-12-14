import json
import tempfile
import unittest
from pathlib import Path
from studio_cloud_bridge import StudioCloudBridge, _hash

class StudioBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "output").mkdir()
        cloud = self.root / "cloud_publisher"
        cloud.mkdir()
        self.video = self.root / "output" / "sample.mp4"
        self.video.write_bytes(b"mock video bytes")
        self.queue = cloud / "queue.json"
        self.state = cloud / "publisher_state.json"
        self.queue.write_text('{"schema_version":1,"jobs":[]}')
        self.state.write_text('{"schema_version":1,"records":{}}')
        self.bridge = StudioCloudBridge(self.root, {"youtube":"UC-test", "facebook":"123"})
    def stage(self, **kwargs):
        fields = dict(video=self.video, platforms=["youtube","facebook"], title="Sample",
                      description="Sample", scheduled_at="2027-01-01T12:00:00+07:00",
                      made_for_kids=False, made_with_ai=True, rights_confirmed=True)
        fields.update(kwargs)
        return self.bridge.stage_draft(**fields)
    def test_drafts_are_not_approved_and_original_untouched(self):
        before = self.state.read_bytes()
        jobs = self.stage()
        self.assertEqual(len(jobs),2)
        self.assertTrue(all(j["approved"] is False for j in jobs))
        self.assertEqual(jobs[0]["privacy"], "private")
        self.assertEqual(jobs[1]["privacy"], "public")
        self.assertEqual(_hash(self.video), jobs[0]["video_sha256"])
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(self.bridge.status()["drafts"],2)
        self.assertEqual(_hash(self.queue.parent / jobs[0]["video"]), _hash(self.video))
    def test_duplicate_rejected(self):
        self.stage()
        before = self.queue.read_bytes()
        with self.assertRaises(ValueError): self.stage()
        self.assertEqual(self.queue.read_bytes(),before)
    def test_rights_required(self):
        with self.assertRaises(ValueError): self.stage(rights_confirmed=False)
        self.assertEqual(self.bridge.status()["queue_jobs"],0)
    def test_timezone_required(self):
        with self.assertRaises(ValueError): self.stage(scheduled_at="2027-01-01T12:00:00")
    def test_not_output_rejected(self):
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"mock")
        with self.assertRaises(ValueError): self.stage(video=outside)
    def test_invalid_queue_rejected(self):
        self.queue.write_text('{"schema_version":2,"jobs":[]}')
        with self.assertRaises(ValueError): self.stage()
    def test_history_rejected(self):
        from studio_cloud_bridge import _identity
        fp = _identity("youtube", "UC-test", _hash(self.video))
        self.state.write_text(json.dumps({"schema_version":1,"records":{"old":{"fingerprint":fp}}}))
        with self.assertRaises(ValueError): self.stage()
        self.assertEqual(self.bridge.status()["queue_jobs"],0)
