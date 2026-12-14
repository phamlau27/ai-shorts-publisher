import contextlib
import io
import unittest
from unittest.mock import Mock

from facebook_check import CheckError, GRAPH_URL, parse_config, get_graph, check_facebook

PAGE = "123456789012345"
TOKEN = "dummy_token_for_unit_tests_only"


def response(code, body):
    value = Mock(status_code=code)
    value.json.return_value = body
    return value


class FacebookCheckTests(unittest.TestCase):
    def session(self, posts=None):
        s = Mock()
        if posts is None:
            posts = [{"id": "private_test_post"}]
        s.get.side_effect = [response(200, {"id": PAGE}),
                             response(200, {"data": posts,
                                            "paging": {"next": "https://example.invalid/"}})]
        return s

    def check(self, s):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            check_facebook(s, TOKEN, PAGE)
        self.assertNotIn(TOKEN, out.getvalue())
        self.assertNotIn(PAGE, out.getvalue())
        self.assertNotIn("private_test_post", out.getvalue())

    def test_config(self):
        self.assertEqual(parse_config(TOKEN, PAGE), (TOKEN, PAGE))

    def test_bad_config(self):
        for token, page in [(None, PAGE), ("", PAGE), ("short", PAGE),
                            (TOKEN + "\nvalue", PAGE), (TOKEN, "not-a-page"),
                            (TOKEN, None)]:
            with self.assertRaises(CheckError):
                parse_config(token, page)

    def test_read_only_requests(self):
        s = self.session()
        self.check(s)
        self.assertEqual([c[0] for c in s.mock_calls if "()" not in c[0]], ["get", "get"])
        for call in s.get.call_args_list:
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertNotIn("access_token", call.kwargs["params"])
        self.assertEqual(s.get.call_args_list[0].args[0], GRAPH_URL + "/me")
        self.assertEqual(s.get.call_args_list[1].args[0], GRAPH_URL + "/me/published_posts")
        self.assertEqual(s.get.call_args_list[1].kwargs["params"], {"fields": "id", "limit": 1})

    def test_empty_page_ok(self):
        self.check(self.session(posts=[]))

    def test_wrong_page_stops(self):
        s = Mock()
        s.get.return_value = response(200, {"id": "987654321098765"})
        with self.assertRaisesRegex(CheckError, "does not match"):
            self.check(s)
        s.get.assert_called_once()

    def test_revoked_token(self):
        s = Mock()
        s.get.return_value = response(400, {"error": {"code": 190, "message": TOKEN}})
        with self.assertRaisesRegex(CheckError, "expired, invalid, or revoked"):
            self.check(s)
        s.get.assert_called_once()

    def test_permission_denied(self):
        s = Mock()
        s.get.side_effect = [response(200, {"id": PAGE}),
                             response(403, {"error": {"code": 200, "message": TOKEN}})]
        with self.assertRaisesRegex(CheckError, "permissions"):
            self.check(s)

    def test_error_even_if_http_success(self):
        s = Mock()
        s.get.return_value = response(200, {"id": PAGE, "error": {"code": 190}})
        with self.assertRaises(CheckError):
            self.check(s)

    def test_non_json(self):
        s = Mock()
        s.get.return_value = response(502, None)
        s.get.return_value.json.side_effect = ValueError("private text")
        with self.assertRaisesRegex(CheckError, "non-JSON"):
            self.check(s)

    def test_no_other_endpoints(self):
        s = Mock()
        with self.assertRaises(CheckError):
            get_graph(s, TOKEN, "/me/video_reels", {})
        s.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
