import copy
import unittest
from unittest.mock import Mock
from studio_draft_check import check_drafts
from publisher import CheckError

class DraftCheckTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.inspect = Mock()
        self.files = {"clip.mp4": [{"id":"example", "size":"100", "name":"clip.mp4", "mimeType":"video/mp4"}]}
        job = {"job_id":"yt1","approved":False,"rights_confirmed":True,"platform":"youtube",
               "account_id":"UC-test","video":"clip.mp4","video_sha256":"a"*64,
               "title":"Test","description":"Test","hashtags":["#Shorts"],
               "scheduled_at":"2027-01-01T12:00:00+07:00","status":"queued",
               "privacy":"private","made_for_kids":False,"made_with_ai":True}
        fb = dict(job,job_id="fb1",platform="facebook",account_id="123",privacy="public")
        self.queue = {"schema_version":1,"jobs":[job,fb]}
        self.state = {"schema_version":1,"records":{}}
        self.accounts = {"youtube":"UC-test","facebook":"123"}
    def test_read_only_two_drafts_one_video(self):
        original = copy.deepcopy(self.queue)
        self.assertEqual(check_drafts(self.store,self.files,self.queue,self.state,self.accounts,self.inspect),(2,1))
        self.assertEqual(self.queue,original)
        self.store.download.assert_called_once()
        self.store.save.assert_not_called()
        self.assertEqual(self.inspect.call_count,2)
    def test_missing_file_no_download(self):
        with self.assertRaises(CheckError):
            check_drafts(self.store,{},self.queue,self.state,self.accounts,self.inspect)
        self.store.download.assert_not_called()
    def test_wrong_account_no_download(self):
        self.queue["jobs"][0]["account_id"]="wrong"
        with self.assertRaises(CheckError):
            check_drafts(self.store,self.files,self.queue,self.state,self.accounts,self.inspect)
        self.store.download.assert_not_called()
    def test_no_drafts_no_download(self):
        for j in self.queue["jobs"]: j["approved"]=True
        with self.assertRaises(CheckError):
            check_drafts(self.store,self.files,self.queue,self.state,self.accounts,self.inspect)
        self.store.download.assert_not_called()
