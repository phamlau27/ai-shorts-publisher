import contextlib
import io
import json
import unittest
from unittest.mock import Mock
from youtube_check import (CheckError, TOKEN_URL, CHANNEL_URL, REQUIRED_SCOPES,
                           parse_config, check_youtube)

EXPECTED = "UC" + "a"*22
KEY = {"client_id": "dummy", "client_secret": "dummy",
       "refresh_token": "dummy", "token": "cached_should_not_be_used",
       "token_uri": TOKEN_URL, "scopes": sorted(REQUIRED_SCOPES)}


def response(code, body):
    value = Mock(status_code=code)
    value.json.return_value = body
    return value


class YouTubeCheckTests(unittest.TestCase):
    def session(self, scope=True):
        s = Mock()
        body = {"access_token": "fresh_dummy", "token_type": "Bearer"}
        if scope:
            body["scope"] = " ".join(REQUIRED_SCOPES)
        s.post.return_value = response(200, body)
        s.get.return_value = response(200, {"items": [{"id": EXPECTED}]})
        return s

    def check(self, session):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = check_youtube(session, KEY, EXPECTED)
        self.assertNotIn("fresh_dummy", out.getvalue())
        return result

    def test_config(self):
        self.assertEqual(parse_config(json.dumps(KEY), EXPECTED), (KEY, EXPECTED))

    def test_invalid_config(self):
        for raw, channel in [("", EXPECTED), ("{}", EXPECTED), ("not json", EXPECTED),
                             (json.dumps(KEY), "wrong"),
                             (json.dumps(dict(KEY, token_uri="https://example.com/token")), EXPECTED),
                             (json.dumps(dict(KEY, scopes=[])), EXPECTED)]:
            with self.assertRaises(CheckError):
                parse_config(raw, channel)

    def test_refresh_and_read_only(self):
        s = self.session()
        self.assertTrue(self.check(s))
        s.post.assert_called_once()
        s.get.assert_called_once()
        self.assertEqual(s.post.call_args.args[0], TOKEN_URL)
        self.assertEqual(s.post.call_args.kwargs["data"]["grant_type"], "refresh_token")
        self.assertEqual(s.get.call_args.args[0], CHANNEL_URL)
        self.assertEqual(s.get.call_args.kwargs["headers"]["Authorization"], "Bearer fresh_dummy")
        self.assertEqual(s.get.call_args.kwargs["params"]["mine"], "true")
        self.assertFalse(s.post.call_args.kwargs["allow_redirects"])
        self.assertFalse(s.get.call_args.kwargs["allow_redirects"])
        self.assertEqual([c[0] for c in s.mock_calls if '()' not in c[0]], ['post', 'get'])

    def test_omitted_granted_scope_not_claimed(self):
        self.assertFalse(self.check(self.session(scope=False)))

    def test_missing_granted_scope(self):
        s = self.session()
        s.post.return_value = response(200, {"access_token": "fresh_dummy",
                                             "token_type": "Bearer", "scope": ""})
        with self.assertRaises(CheckError):
            self.check(s)
        s.get.assert_not_called()

    def test_invalid_refresh(self):
        s = self.session()
        s.post.return_value = response(400, {"error": "invalid_grant"})
        with self.assertRaisesRegex(CheckError, "invalid/expired/revoked"):
            self.check(s)
        s.get.assert_not_called()

    def test_wrong_channel(self):
        s = self.session()
        s.get.return_value = response(200, {"items": [{"id": "UC" + "b"*22}]})
        with self.assertRaises(CheckError):
            self.check(s)

    def test_ambiguous_channel(self):
        s = self.session()
        s.get.return_value = response(200, {"items": [{"id": EXPECTED}, {"id": "UC" + "b"*22}]})
        with self.assertRaises(CheckError):
            self.check(s)

    def test_api_denied(self):
        s = self.session()
        s.get.return_value = response(403, {})
        with self.assertRaisesRegex(CheckError, "HTTP 403"):
            self.check(s)


if __name__ == "__main__":
    unittest.main()
