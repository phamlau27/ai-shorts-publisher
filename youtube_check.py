"""Read-only check of YouTube OAuth credentials and expected channel."""
import json
import os
import re
import sys

TOKEN_URL = "https://oauth2.googleapis.com/token"
CHANNEL_URL = "https://www.googleapis.com/youtube/v3/channels"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
READ_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
REQUIRED_SCOPES = {UPLOAD_SCOPE, READ_SCOPE}
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
TIMEOUT = (15, 30)


class CheckError(Exception):
    """Fixed, non-sensitive message suitable for public CI logs."""


def require(condition, message):
    if not condition:
        raise CheckError(message)


def scope_set(value):
    if isinstance(value, str):
        return set(value.split())
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return set(value)
    return set()


def parse_config(raw, channel_id):
    require(isinstance(raw, str) and bool(raw.strip()), "Missing YOUTUBE_TOKEN_JSON.")
    require(isinstance(channel_id, str) and CHANNEL_ID.fullmatch(channel_id.strip()),
            "Missing or invalid YOUTUBE_CHANNEL_ID.")
    try:
        key = json.loads(raw)
    except ValueError:
        raise CheckError("YOUTUBE_TOKEN_JSON is not valid JSON.") from None
    require(isinstance(key, dict), "Expected an OAuth authorized-user JSON object.")
    for field in ("client_id", "client_secret", "refresh_token"):
        require(isinstance(key.get(field), str) and bool(key[field].strip()),
                "OAuth user JSON missing required credential field: " + field)
    require(key.get("token_uri", TOKEN_URL) == TOKEN_URL, "Unexpected OAuth token endpoint.")
    require(REQUIRED_SCOPES <= scope_set(key.get("scopes")),
            "OAuth user JSON must declare youtube.upload and youtube.readonly scopes.")
    return key, channel_id.strip()


def authorize_youtube(session, key, expected_channel):
    # Always use the refresh token, even when a cached access token exists.
    response = session.post(
        TOKEN_URL,
        data={"client_id": key["client_id"], "client_secret": key["client_secret"],
              "refresh_token": key["refresh_token"], "grant_type": "refresh_token"},
        timeout=TIMEOUT, allow_redirects=False,
    )
    if response.status_code != 200:
        try:
            err = response.json().get("error")
        except Exception:
            err = None
        if err == "invalid_grant":
            raise CheckError("Refresh token invalid/expired/revoked; authorize again.")
        if err in ("invalid_client", "unauthorized_client"):
            raise CheckError("OAuth client credentials rejected.")
        raise CheckError("OAuth refresh failed (HTTP %d)." % response.status_code)
    body = response.json()
    require(isinstance(body, dict), "Invalid OAuth refresh response.")
    token = body.get("access_token")
    require(isinstance(token, str) and bool(token) and
            str(body.get("token_type", "")).lower() == "bearer", "No valid refreshed access token.")
    print("YOUTUBE TOKEN REFRESH: PASS", flush=True)

    # Some refresh responses omit scope; do not claim independent grant verification in that case.
    scopes_reported = "scope" in body
    if scopes_reported:
        require(REQUIRED_SCOPES <= scope_set(body["scope"]),
                "Refreshed access token lacks a required YouTube scope.")
        print("YOUTUBE GRANTED SCOPES: PASS", flush=True)
    else:
        print("YOUTUBE GRANTED SCOPES: NOT RETURNED; declaration only", flush=True)

    channel_result = session.get(
        CHANNEL_URL,
        headers={"Authorization": "Bearer " + token},
        params={"part": "id", "mine": "true", "fields": "items(id),nextPageToken",
                "maxResults": 50},
        timeout=TIMEOUT, allow_redirects=False,
    )
    require(channel_result.status_code == 200,
            "YouTube channel lookup failed (HTTP %d)." % channel_result.status_code)
    result = channel_result.json()
    require(isinstance(result, dict) and isinstance(result.get("items"), list),
            "Invalid YouTube channel lookup response.")
    require(len(result["items"]) == 1 and not result.get("nextPageToken") and
            isinstance(result["items"][0], dict) and
            result["items"][0].get("id") == expected_channel,
            "Authenticated channel does not uniquely match YOUTUBE_CHANNEL_ID.")
    print("YOUTUBE CHANNEL MATCH: PASS", flush=True)
    return token, scopes_reported


def check_youtube(session, key, expected_channel):
    return authorize_youtube(session, key, expected_channel)[1]


def main():
    try:
        import requests
        key, expected = parse_config(os.environ.get("YOUTUBE_TOKEN_JSON"),
                                     os.environ.get("YOUTUBE_CHANNEL_ID"))
        print("YOUTUBE SECRET FORMAT: PASS", flush=True)
        with requests.Session() as session:
            check_youtube(session, key, expected)
        print("YOUTUBE API READ-ONLY CHECK: PASS")
        print("UPLOAD REQUESTS: 0 | YOUTUBE WRITES: 0 | DRIVE WRITES: 0")
        return 0
    except CheckError as exc:
        print("CHECK FAILED:", exc, file=sys.stderr)
    except Exception:
        # Never print raw provider responses, request objects, or exceptions.
        print("CHECK FAILED: Unexpected API or network error.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
