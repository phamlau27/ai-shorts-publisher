import unittest
from unittest.mock import Mock
from facebook_visibility_check import audit, APP, PAGE, AuditError

TOKEN = "dummy_page_token_for_offline_tests"
APP_TOKEN = "dummy_app_access_token_for_offline_tests"

def response(body, code=200):
    r=Mock(status_code=code)
    r.json.return_value=body
    return r

class AuditTest(unittest.TestCase):
    def run_audit(self, app_id=APP, privacy="EVERYONE", app_token=APP_TOKEN):
        from facebook_visibility_check import TEST_REEL
        s=Mock()
        replies=[response({"id":PAGE,"is_published":True})]
        if app_token:
            replies.append(response({"data":{"app_id":app_id,"type":"PAGE","is_valid":True,"profile_id":PAGE,
                                   "scopes":["pages_manage_posts","pages_read_engagement"]}}))
        replies.append(response({"id":TEST_REEL,"published":True,"privacy":{"value":privacy},
                    "status":{"video_status":"ready","publishing_phase":{"status":"complete","publish_status":"published"}}}))
        s.get.side_effect=replies
        result=audit(s,TOKEN,PAGE,app_token)
        s.post.assert_not_called()
        s.put.assert_not_called()
        s.delete.assert_not_called()
        return result
    def test_match(self):
        self.assertTrue(self.run_audit())
    def test_wrong_app(self):
        self.assertFalse(self.run_audit(app_id="1450333527267546"))
    def test_private(self):
        self.assertFalse(self.run_audit(privacy="SELF"))
    def test_missing_app(self):
        self.assertFalse(self.run_audit(app_token=""))
    def test_wrong_page(self):
        s=Mock()
        with self.assertRaises(AuditError):
            audit(s,TOKEN,"99999999",APP_TOKEN)
        s.get.assert_not_called()

if __name__ == "__main__":
    unittest.main()
