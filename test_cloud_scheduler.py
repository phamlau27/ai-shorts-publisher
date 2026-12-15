import copy
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch
from cloud_approval import approval_fingerprint, is_approved
from cloud_scheduler import live_allowed, plan, tick, CheckError
from test_cloud_engine import JOB, FILES, ACCOUNTS, EMPTY, NOW

class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.job = copy.deepcopy(JOB)
        self.job["scheduled_at"] = (NOW - timedelta(minutes=5)).isoformat()
        self.job["approval_fingerprint"] = approval_fingerprint(self.job)
        self.q = {"schema_version":1,"jobs":[self.job]}
    def test_gates(self):
        self.assertTrue(live_allowed("schedule","true","true"))
        for event, a, b in (("push","true","true"),("workflow_dispatch","true","true"),
                            ("schedule","true",""),("schedule","","true"),("schedule","false","false")):
            self.assertFalse(live_allowed(event,a,b))
    def test_explicit_fallback_gates(self):
        for event in ("push", "pull_request", "repository_dispatch", "workflow_dispatch", "schedule"):
            for live in ("true", "false", ""):
                for auto in ("true", "false", ""):
                    for fallback in (None, "false", "true", "TRUE"):
                        expected = live == auto == "true" and (event == "schedule" or (event == "workflow_dispatch" and fallback == "true"))
                        self.assertEqual(live_allowed(event, live, auto, fallback), expected)
    def test_exact_metadata_approval(self):
        self.assertTrue(is_approved(self.job))
        self.assertEqual(len(plan(self.q,FILES,EMPTY,ACCOUNTS,NOW)[0]),1)
        self.job["title"] = "Different"
        self.assertFalse(is_approved(self.job))
        self.assertEqual(len(plan(self.q,FILES,EMPTY,ACCOUNTS,NOW)[0]),0)
    def test_missing_fingerprint_blocks(self):
        self.job.pop("approval_fingerprint")
        self.assertEqual(len(plan(self.q,FILES,EMPTY,ACCOUNTS,NOW)[0]),0)
    def test_old_schedule_blocks(self):
        self.job["scheduled_at"] = (NOW - timedelta(days=2)).isoformat()
        self.job["approval_fingerprint"] = approval_fingerprint(self.job)
        self.assertEqual(plan(self.q,FILES,EMPTY,ACCOUNTS,NOW)[1]["blocked_overdue"],1)
    @patch("cloud_scheduler.submit_one")
    @patch("cloud_scheduler.refresh_statuses")
    def test_dry_run_never_calls_upload_or_status(self, status, submit):
        store, factory = Mock(), Mock()
        self.assertEqual(tick(store,FILES,self.q,EMPTY,ACCOUNTS,NOW,False,factory),0)
        status.assert_not_called(); submit.assert_not_called(); factory.assert_not_called()
        store.save.assert_not_called()
    @patch("cloud_scheduler.submit_one")
    @patch("cloud_scheduler.refresh_statuses", return_value=EMPTY)
    def test_live_multiple(self, status, submit):
        job2 = dict(self.job, job_id="another", video="another.mp4", video_sha256="b"*64)
        job2["approval_fingerprint"] = approval_fingerprint(job2)
        self.q["jobs"].append(job2)
        files = dict(FILES, **{"another.mp4":[dict(FILES[self.job["video"]][0],id="another")]})
        submit.return_value = EMPTY
        self.assertEqual(tick(Mock(),files,self.q,EMPTY,ACCOUNTS,NOW,True,Mock()),2)
        self.assertEqual(submit.call_count,2)

    def test_structured_title_blocked(self):
        self.job["title"] = '{"source_language": "en"'
        self.job["approval_fingerprint"] = approval_fingerprint(self.job)
        ready, stats = plan(self.q, FILES, EMPTY, ACCOUNTS, NOW)
        self.assertEqual(ready, [])
        self.assertEqual(stats["blocked_metadata"], 1)

    @patch("cloud_scheduler.submit_one")
    @patch("cloud_scheduler.refresh_statuses", return_value=EMPTY)
    def test_media_failure_isolated(self, status, submit):
        job2 = dict(self.job, job_id="another", video="another.mp4", video_sha256="b"*64)
        job2["approval_fingerprint"] = approval_fingerprint(job2)
        self.q["jobs"].append(job2)
        files = dict(FILES, **{"another.mp4":[dict(FILES[self.job["video"]][0],id="another")]})
        submit.side_effect = [CheckError("Video outside conservative Facebook Reel format."), EMPTY]
        self.assertEqual(tick(Mock(),files,self.q,EMPTY,ACCOUNTS,NOW,True,Mock()),1)
        self.assertEqual(submit.call_count,2)
