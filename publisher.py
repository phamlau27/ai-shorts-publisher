"""AI Shorts Publisher: read-only Drive preflight and queue planning."""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

VERSION = "0.1.0"
FOLDER_MIME = "application/vnd.google-apps.folder"
DRIVE_API = "https://www.googleapis.com/drive/v3/files"
MAX_QUEUE_BYTES = 2 * 1024 * 1024
MAX_FILES = 3000
MAX_JOBS = 1000
ID = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")


class CheckError(Exception):
    """Only raise with a fixed message safe for a public workflow log."""


def require(condition, message):
    if not condition:
        raise CheckError(message)


def utc_time(value):
    require(isinstance(value, str), "Invalid scheduled_at.")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(result.utcoffset() is not None, "scheduled_at requires a timezone.")
        return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise CheckError("Invalid scheduled_at.") from None


def plan_queue(queue, files, now):
    """Validate a new dedicated queue; never import legacy publishing history."""
    require(isinstance(queue, dict) and type(queue.get("schema_version")) is int
            and queue["schema_version"] == 1, "Unsupported cloud queue schema.")
    jobs = queue.get("jobs")
    require(isinstance(jobs, list) and len(jobs) <= MAX_JOBS, "Invalid jobs list.")
    counts = dict(total=len(jobs), due=0, future=0, unapproved=0,
                  inactive=0, missing_video=0, youtube=0, facebook=0)
    seen = set()
    targets = set()
    for job in jobs:
        require(isinstance(job, dict), "Invalid job.")
        job_id = job.get("job_id")
        require(isinstance(job_id, str) and ID.fullmatch(job_id), "Invalid job ID.")
        require(job_id not in seen, "Duplicate job ID.")
        seen.add(job_id)
        status = job.get("status")
        require(status in ("queued", "submitting", "submitted", "published",
                           "failed", "cancelled", "review_required"), "Invalid job status.")
        if status != "queued":
            counts["inactive"] += 1
            continue
        if job.get("approved") is not True:
            counts["unapproved"] += 1
            continue
        platform = job.get("platform")
        require(platform in ("youtube", "facebook"), "Unsupported platform.")
        account = job.get("account_id")
        require(isinstance(account, str) and ID.fullmatch(account), "Invalid account ID.")
        name = job.get("video")
        require(isinstance(name, str) and name.lower().endswith(".mp4")
                and not any(c in name for c in ("/", "\\", "\n", "\r"))
                and name not in (".", ".."), "Video must be a local folder MP4 filename.")
        checksum = job.get("video_sha256")
        require(isinstance(checksum, str) and SHA256.fullmatch(checksum), "Missing video SHA-256.")
        dedup = (platform, account, checksum)
        require(dedup not in targets, "Duplicate video/platform/account among approved queued jobs.")
        targets.add(dedup)
        require(isinstance(job.get("title"), str) and job["title"].strip()
                and len(job["title"]) <= 100, "Invalid title.")
        require(isinstance(job.get("description", ""), str), "Invalid description.")
        require(type(job.get("made_for_kids")) is bool
                and type(job.get("made_with_ai")) is bool, "Content declarations must be boolean.")
        require(job.get("privacy") in (("private", "unlisted", "public") if platform == "youtube"
                                       else ("public",)), "Invalid target privacy.")
        scheduled = utc_time(job.get("scheduled_at"))
        if scheduled > now:
            counts["future"] += 1
            continue
        matches = files.get(name, [])
        if len(matches) != 1:
            counts["missing_video"] += 1
            continue
        item = matches[0]
        require(item.get("mimeType") == "video/mp4" or
                item.get("mimeType") == "application/octet-stream", "Unexpected video MIME type.")
        size = item.get("size", "")
        require(isinstance(size, str) and size.isdecimal() and int(size) > 0,
                "Empty or invalid video.")
        counts["due"] += 1
        counts[platform] += 1
    return counts


def drive_session():
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import AuthorizedSession
    raw = os.environ.get("DRIVE_SERVICE_ACCOUNT_JSON", "")
    folder = os.environ.get("DRIVE_FOLDER_ID", "").strip()
    require(bool(raw) and bool(ID.fullmatch(folder)), "Missing or invalid Drive secrets.")
    try:
        key = json.loads(raw)
        require(isinstance(key, dict) and key.get("type") == "service_account",
                "Expected a service account JSON key.")
        require(key.get("token_uri") == "https://oauth2.googleapis.com/token",
                "Unexpected token endpoint.")
        creds = Credentials.from_service_account_info(
            key, scopes=["https://www.googleapis.com/auth/drive.readonly"])
        return AuthorizedSession(creds), folder
    except CheckError:
        raise
    except Exception:
        raise CheckError("Could not load Drive service account credentials.") from None


def drive_json(session, url, params):
    with session.get(url, params=params, timeout=(15, 60), allow_redirects=False) as response:
        require(response.status_code == 200, f"Drive API request failed (HTTP {response.status_code}).")
        return response.json()


def drive_check():
    with_session, folder = drive_session()
    with with_session as session:
        metadata = drive_json(session, f"{DRIVE_API}/{folder}",
                              {"fields": "id,mimeType,trashed", "supportsAllDrives": "true"})
        require(metadata.get("mimeType") == FOLDER_MIME and not metadata.get("trashed"),
                "Configured ID is not an active Drive folder.")
        print("DRIVE FOLDER ACCESS: PASS", flush=True)
        files = {}
        count = 0
        token = None
        while True:
            params = {"q": f"'{folder}' in parents and trashed = false",
                      "fields": "nextPageToken,files(id,name,mimeType,size)",
                      "pageSize": 1000, "supportsAllDrives": "true",
                      "includeItemsFromAllDrives": "true"}
            if token:
                params["pageToken"] = token
            payload = drive_json(session, DRIVE_API, params)
            for item in payload.get("files", []):
                count += 1
                require(count <= MAX_FILES, "Cloud folder has too many files.")
                files.setdefault(item["name"], []).append(item)
            token = payload.get("nextPageToken")
            if not token:
                break
        matches = files.get("queue.json", [])
        require(len(matches) == 1, "Create exactly one queue.json in the dedicated folder.")
        item = matches[0]
        require(item.get("mimeType") in ("application/json", "application/octet-stream", "text/plain"),
                "queue.json must be an uploaded JSON file, not a Google Doc.")
        require(str(item.get("size", "")).isdigit()
                and 0 < int(item["size"]) <= MAX_QUEUE_BYTES, "Invalid queue size.")
        with session.get(f"{DRIVE_API}/{item['id']}", params={"alt": "media", "supportsAllDrives": "true"},
                         stream=True, timeout=(15, 60), allow_redirects=False) as response:
            require(response.status_code == 200, f"Queue read failed (HTTP {response.status_code}).")
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                require(len(data) <= MAX_QUEUE_BYTES, "Queue exceeds size limit.")
        try:
            queue = json.loads(data)
        except (ValueError, UnicodeError):
            raise CheckError("queue.json contains invalid JSON.") from None
        counts = plan_queue(queue, files, datetime.now(timezone.utc))
        print("QUEUE READ: PASS")
        print(json.dumps(counts, sort_keys=True))
        require(not counts["missing_video"], "Due job video is missing or ambiguous.")
        print("DRIVE DRY RUN: PASS")
        print("VIDEO DOWNLOADS: 0 | PUBLISHING REQUESTS: 0 | DRIVE WRITES: 0")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["drive-check"])
    parser.parse_args()
    print(f"AI SHORTS CLOUD PUBLISHER {VERSION}", flush=True)
    try:
        drive_check()
    except CheckError as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    except Exception:
        # Do not leak provider responses, personal names, paths or credentials.
        print("CHECK FAILED: Unexpected API or network error.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
