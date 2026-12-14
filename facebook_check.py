"""Read-only Facebook Page preflight. Never prints tokens or Page/post identifiers."""
import os
import re
import sys

GRAPH_URL = "https://graph.facebook.com/v27.0"
TIMEOUT = (15, 30)
PAGE_ID = re.compile(r"[0-9]{5,32}")
TOKEN = re.compile(r"[A-Za-z0-9._~-]{20,4096}")


class CheckError(Exception):
    """Fixed non-sensitive message for public CI logs."""


def require(condition, message):
    if not condition:
        raise CheckError(message)


def parse_config(token, page_id):
    require(isinstance(token, str) and TOKEN.fullmatch(token.strip()),
            "Missing or invalid FACEBOOK_PAGE_ACCESS_TOKEN.")
    require(isinstance(page_id, str) and PAGE_ID.fullmatch(page_id.strip()),
            "Missing or invalid FACEBOOK_PAGE_ID.")
    return token.strip(), page_id.strip()


def get_graph(session, token, path, params):
    # Fixed to Graph API only. No redirects or pagination; never log raw results.
    require(path in ("/me", "/me/published_posts"), "Unexpected Graph endpoint.")
    result = session.get(
        GRAPH_URL + path,
        headers={"Authorization": "Bearer " + token},
        params=params, timeout=TIMEOUT, allow_redirects=False,
    )
    try:
        body = result.json()
    except Exception:
        raise CheckError("Meta returned a non-JSON response.") from None
    require(isinstance(body, dict), "Invalid Meta response.")
    if result.status_code != 200 or "error" in body:
        err = body.get("error")
        code = err.get("code") if isinstance(err, dict) else None
        if code == 190:
            raise CheckError("Facebook access token expired, invalid, or revoked (code 190).")
        if code in (10, 200, 283):
            raise CheckError("Facebook permissions or app access rejected.")
        raise CheckError("Facebook Graph API request failed (HTTP %d)." % result.status_code)
    return body


def check_facebook(session, token, expected_page):
    page = get_graph(session, token, "/me", {"fields": "id"})
    require(page.get("id") == expected_page,
            "Authenticated identity does not match FACEBOOK_PAGE_ID.")
    print("FACEBOOK PAGE MATCH: PASS", flush=True)

    posts = get_graph(session, token, "/me/published_posts", {"fields": "id", "limit": 1})
    require(isinstance(posts.get("data"), list), "Invalid published posts response.")
    # We do not retain or report post metadata; an empty list is also a successful read.
    print("FACEBOOK PAGE POSTS READ: PASS", flush=True)


def main():
    try:
        import requests
        token, expected_page = parse_config(os.environ.get("FACEBOOK_PAGE_ACCESS_TOKEN"),
                                            os.environ.get("FACEBOOK_PAGE_ID"))
        print("FACEBOOK SECRET FORMAT: PASS", flush=True)
        with requests.Session() as session:
            check_facebook(session, token, expected_page)
        print("FACEBOOK API READ-ONLY CHECK: PASS")
        print("UPLOAD REQUESTS: 0 | FACEBOOK WRITES: 0 | DRIVE WRITES: 0")
        return 0
    except CheckError as exc:
        print("CHECK FAILED:", exc, file=sys.stderr)
    except Exception:
        # No provider response, token, URL, or exception details in public logs.
        print("CHECK FAILED: Unexpected API or network error.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
