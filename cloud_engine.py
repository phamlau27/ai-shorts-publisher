"""Private Drive-backed publishing engine. Dry run by default; no blind retries."""
import argparse
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from publisher import (CheckError, require, plan_queue, utc_time, ID, SHA256, FOLDER_MIME,
                       DRIVE_API, MAX_FILES, MAX_QUEUE_BYTES, drive_json)
from publish_adapters import adapter_for, description, youtube_metadata
from youtube_check import CheckError as YouTubeError
from facebook_check import CheckError as FacebookError

STATE_NAME = "publisher_state.json"
MAX_VIDEO_BYTES = 256 * 1024 * 1024
MAX_STATE_RECORDS = 5000
STATUSES = {"submitting", "submitted", "published", "private_ready", "unlisted_ready", "review_required"}
JSON_MIMES = {"application/json", "application/octet-stream", "text/plain"}
ENGINE_VERSION = "0.2.0"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def fingerprint(job):
    key = [job["platform"], job["account_id"], job["video_sha256"]]
    return hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()


def validate_state(state):
    require(isinstance(state, dict) and type(state.get("schema_version")) is int
            and state["schema_version"] == 1, "Invalid state schema.")
    records = state.get("records")
    require(isinstance(records, dict) and len(records) <= MAX_STATE_RECORDS, "Invalid state records.")
    used = set()
    for job_id, entry in records.items():
        require(isinstance(job_id, str) and ID.fullmatch(job_id) and isinstance(entry, dict),
                "Invalid state record.")
        fp = entry.get("fingerprint")
        require(isinstance(fp, str) and SHA256.fullmatch(fp) and fp not in used,
                "State contains invalid or duplicate fingerprint.")
        used.add(fp)
        require(entry.get("status") in STATUSES and entry.get("platform") in ("youtube", "facebook")
                and isinstance(entry.get("account_id"), str) and ID.fullmatch(entry["account_id"])
                and entry.get("privacy") in ("private", "public", "unlisted"),
                "Invalid state record status or target.")
        if entry.get("status") == "submitted":
            require(isinstance(entry.get("remote_id"), str) and ID.fullmatch(entry["remote_id"]),
                    "Submitted state missing remote ID.")
    return records


def eligible_jobs(queue, files, state, accounts, now):
    counts = plan_queue(queue, files, now)
    require(not counts["missing_video"], "Due job video missing or ambiguous.")
    records = validate_state(state)
    seen = {x["fingerprint"] for x in records.values()}
    due = []
    stats = {"eligible": 0, "blocked_history": 0, "blocked_rights": 0,
             "blocked_account": 0, "blocked_size": 0}
    for job in queue["jobs"]:
        if job["status"] != "queued" or job.get("approved") is not True:
            continue
        if utc_time(job["scheduled_at"]) > now:
            continue
        if job["job_id"] in records or fingerprint(job) in seen:
            stats["blocked_history"] += 1
            continue
        if job.get("rights_confirmed") is not True or job.get("imported_history") is True:
            stats["blocked_rights"] += 1
            continue
        if job["account_id"] != accounts.get(job["platform"]):
            stats["blocked_account"] += 1
            continue
        if int(files[job["video"]][0]["size"]) > MAX_VIDEO_BYTES:
            stats["blocked_size"] += 1
            continue
        # Validate metadata before any state write or network upload.
        if job["platform"] == "youtube":
            youtube_metadata(job)
        else:
            description(job)
        due.append(job)
    due.sort(key=lambda j: (utc_time(j["scheduled_at"]), j["job_id"]))
    stats["eligible"] = len(due)
    return due, counts | stats


def create_entry(job):
    return {"fingerprint": fingerprint(job), "platform": job["platform"],
            "account_id": job["account_id"], "privacy": job["privacy"],
            "status": "submitting", "phase": "reserved", "remote_id": None,
            "created_at": now_iso(), "updated_at": now_iso()}


def make_drive(writable=False):
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import AuthorizedSession
    raw = os.environ.get("DRIVE_SERVICE_ACCOUNT_JSON", "")
    folder = os.environ.get("DRIVE_FOLDER_ID", "").strip()
    require(raw and ID.fullmatch(folder), "Missing Drive configuration.")
    try:
        key = json.loads(raw)
        require(key.get("type") == "service_account" and key.get("token_uri") ==
                "https://oauth2.googleapis.com/token", "Invalid service account.")
        scope = "https://www.googleapis.com/auth/drive" + ("" if writable else ".readonly")
        credentials = Credentials.from_service_account_info(key, scopes=[scope])
        return AuthorizedSession(credentials), folder
    except CheckError:
        raise
    except Exception:
        raise CheckError("Could not initialize Drive credentials.") from None


class DriveStore:
    def __init__(self, session, folder, state_id=None, writable=False):
        self.session = session
        self.folder = folder
        self.state_id = state_id
        self.writable = writable
        self.queue_id = None

    def files(self):
        metadata = drive_json(self.session, DRIVE_API + "/" + self.folder,
                              {"fields": "id,mimeType,trashed", "supportsAllDrives": "true"})
        require(metadata.get("mimeType") == FOLDER_MIME and not metadata.get("trashed"),
                "Cloud Drive folder unavailable.")
        found, count, token = {}, 0, None
        while True:
            params = {"q": f"'{self.folder}' in parents and trashed = false",
                      "fields": "nextPageToken,files(id,name,mimeType,size,capabilities(canEdit,canDownload))",
                      "pageSize": 1000, "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
            if token:
                params["pageToken"] = token
            data = drive_json(self.session, DRIVE_API, params)
            for item in data.get("files", []):
                count += 1
                require(count <= MAX_FILES and ID.fullmatch(item["id"]), "Invalid or oversized Drive listing.")
                found.setdefault(item["name"], []).append(item)
            next_token = data.get("nextPageToken")
            if not next_token:
                return found
            require(next_token != token, "Drive pagination did not advance.")
            token = next_token

    @staticmethod
    def unique(files, name):
        items = files.get(name, [])
        require(len(items) == 1, "Required Drive file missing or ambiguous.")
        return items[0]

    def get_json(self, item):
        require(item.get("mimeType") in JSON_MIMES and str(item.get("size", "")).isdigit()
                and 0 < int(item["size"]) <= MAX_QUEUE_BYTES, "Invalid Drive JSON file.")
        return self.read_json_id(item["id"])

    def read_json_id(self, file_id):
        require(ID.fullmatch(file_id), "Invalid Drive file ID.")
        with self.session.get(DRIVE_API + "/" + file_id,
                              params={"alt": "media", "supportsAllDrives": "true"},
                              stream=True, timeout=(15, 60), allow_redirects=False) as response:
            require(response.status_code == 200, "Drive JSON read failed (HTTP %d)." % response.status_code)
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                require(len(data) <= MAX_QUEUE_BYTES, "Drive JSON size exceeded.")
        try:
            return json.loads(data)
        except (ValueError, UnicodeError):
            raise CheckError("Invalid JSON on Drive.") from None

    def load_state(self, files):
        if not self.state_id:
            require(not self.writable, "Configure DRIVE_STATE_FILE_ID first.")
            print("STATE STORE: NOT CONFIGURED (dry run only)", flush=True)
            return {"schema_version": 1, "records": {}}
        require(ID.fullmatch(self.state_id), "Invalid DRIVE_STATE_FILE_ID.")
        item = self.unique(files, STATE_NAME)
        require(item["id"] == self.state_id, "State file ID mismatch; refusing to proceed.")
        if self.writable:
            require(item.get("capabilities", {}).get("canEdit") is True, "State file needs Editor permission.")
        state = self.get_json(item)
        validate_state(state)
        print("STATE STORE: VERIFIED", flush=True)
        return state

    def save(self, old_state, new_state):
        require(self.writable and self.state_id and ID.fullmatch(self.state_id),
                "State write disabled.")
        validate_state(new_state)
        # One GitHub worker at a time. Additional read-back checks fail closed if
        # another writer changes the state; owner must not edit while a worker runs.
        require(self.read_json_id(self.state_id) == old_state, "State changed concurrently.")
        raw = json.dumps(new_state, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        require(len(raw) <= MAX_QUEUE_BYTES, "State capacity reached.")
        response = self.session.patch("https://www.googleapis.com/upload/drive/v3/files/" + self.state_id,
                                      params={"uploadType": "media", "supportsAllDrives": "true",
                                              "fields": "id"},
                                      data=raw, headers={"Content-Type": "application/json"},
                                      timeout=(15, 60), allow_redirects=False)
        require(response.status_code == 200 and response.json().get("id") == self.state_id,
                "State write not confirmed; no further upload allowed.")
        require(self.read_json_id(self.state_id) == new_state, "State readback mismatch.")
        return new_state

    def verify_job(self, job):
        require(self.queue_id, "Queue ID not established.")
        queue = self.read_json_id(self.queue_id)
        require(isinstance(queue, dict) and isinstance(queue.get("jobs"), list), "Queue changed or invalid.")
        matches = [x for x in queue["jobs"] if isinstance(x, dict) and x.get("job_id") == job["job_id"]]
        require(len(matches) == 1 and matches[0] == job, "Job changed since planning; no upload.")

    def download(self, item, job, target):
        expected_size = int(item["size"])
        require(0 < expected_size <= MAX_VIDEO_BYTES, "Video size exceeds pilot limit.")
        digest = hashlib.sha256()
        size = 0
        with self.session.get(DRIVE_API + "/" + item["id"],
                              params={"alt": "media", "supportsAllDrives": "true"},
                              stream=True, timeout=(15, 90), allow_redirects=False) as response:
            require(response.status_code == 200, "Video download failed (HTTP %d)." % response.status_code)
            with target.open("wb") as out:
                for chunk in response.iter_content(1024*1024):
                    size += len(chunk)
                    require(size <= expected_size and size <= MAX_VIDEO_BYTES, "Video changed or too large.")
                    digest.update(chunk)
                    out.write(chunk)
        require(size == expected_size and digest.hexdigest() == job["video_sha256"],
                "Video checksum or size mismatch.")


def inspect_video(path, platform):
    # ffprobe reads metadata only; no render. Path never comes from user input.
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                 "stream=codec_type,width,height,avg_frame_rate:format=duration",
                                 "-of", "json", str(path)], capture_output=True, text=True,
                                timeout=30, check=True)
        meta = json.loads(result.stdout)
        video = next(x for x in meta["streams"] if x["codec_type"] == "video")
        w, h = int(video["width"]), int(video["height"])
        duration = float(meta["format"]["duration"])
        fps = float(Fraction(video["avg_frame_rate"]))
    except Exception:
        raise CheckError("Cannot validate video media properties with ffprobe.") from None
    require(w > 0 and h > 0 and 0 < duration <= 180 and fps > 0, "Invalid video properties.")
    if platform == "facebook":
        require(w >= 540 and h >= 960 and abs(w/h - 9/16) < 0.015 and
                4 <= duration <= 60.05 and fps >= 23, "Video outside conservative Facebook Reel format.")
    else:
        require(h >= w and duration <= 180, "Video outside YouTube Shorts format.")


def update_entry(store, state, job_id, **changes):
    new = copy.deepcopy(state)
    new["records"][job_id].update(changes, updated_at=now_iso())
    return store.save(state, new)


def submit_one(store, state, job, item, adapter, path):
    job_id = job["job_id"]
    records = validate_state(state)
    require(job_id not in records and fingerprint(job) not in
            {r["fingerprint"] for r in records.values()}, "Submission already reserved.")
    require(job.get("approved") is True and job.get("rights_confirmed") is True and
            job.get("imported_history") is not True and job["status"] == "queued",
            "Job not approved for upload.")
    require(len(records) < MAX_STATE_RECORDS, "State capacity reached.")
    require(job["account_id"] == adapter.account, "Account mismatch.")
    store.download(item, job, path)
    inspect_video(path, job["platform"])
    print("MEDIA SHA256 AND FORMAT: PASS", flush=True)
    store.verify_job(job)
    # Reserve before any external upload call and verify persisted state.
    new = copy.deepcopy(state)
    new["records"][job_id] = create_entry(job)
    state = store.save(state, new)
    print("DURABLE SUBMISSION RESERVATION: PASS", flush=True)

    def checkpoint(phase, remote_id):
        nonlocal state
        changes = {"phase": phase}
        if remote_id is not None:
            changes["remote_id"] = remote_id
        state = update_entry(store, state, job_id, **changes)

    try:
        remote_id = adapter.upload(job, path, checkpoint)
        state = update_entry(store, state, job_id, remote_id=remote_id,
                             phase="api_accepted", status="submitted")
    except Exception:
        # Best effort. If state cannot be written now, the durable reservation still blocks retry.
        try:
            state = update_entry(store, state, job_id, status="review_required",
                                 phase="ambiguous_submission")
        except Exception:
            pass
        raise CheckError("Submission uncertain or failed; reserved job will not be retried. Review remotely.") from None
    print("SUBMISSION ACCEPTED: processing status pending", flush=True)
    return state


def refresh_statuses(store, state, adapter_factory, max_checks=10):
    adapters = {}
    checks = 0
    ordered = sorted(validate_state(state).items(), key=lambda x: x[1].get("last_checked_at", ""))
    for job_id, entry in ordered:
        if checks >= max_checks:
            break
        if entry["status"] != "submitted":
            continue
        platform = entry["platform"]
        if platform not in adapters:
            adapters[platform] = adapter_factory(platform)
        new_status = adapters[platform].status(entry)
        require(new_status in STATUSES, "Invalid remote status.")
        state = update_entry(store, state, job_id, status=new_status, phase="status_checked",
                             last_checked_at=now_iso())
        checks += 1
    print("SUBMITTED STATUS CHECKS:", checks)
    return state


def run(mode, job_id, confirm):
    import requests
    writable = mode != "dry-run"
    if mode == "publish-one":
        require(os.environ.get("LIVE_PUBLISHING_ENABLED") == "true" and confirm == "PUBLISH",
                "Live publishing is disabled.")
        require(isinstance(job_id, str) and ID.fullmatch(job_id), "Specify one approved job ID.")
    session, folder = make_drive(writable)
    state_id = os.environ.get("DRIVE_STATE_FILE_ID", "").strip() or None
    accounts = {"youtube": os.environ.get("YOUTUBE_CHANNEL_ID", "").strip(),
                "facebook": os.environ.get("FACEBOOK_PAGE_ID", "").strip()}
    with session, requests.Session() as http:
        store = DriveStore(session, folder, state_id, writable)
        files = store.files()
        state = store.load_state(files)
        if mode == "state-check":
            new = copy.deepcopy(state)
            new["last_check_at"] = now_iso()
            store.save(state, new)
            print("STATE WRITE AND READBACK: PASS")
            print("VIDEO DOWNLOADS: 0 | PLATFORM UPLOAD REQUESTS: 0")
            return
        if mode == "status-check":
            refresh_statuses(store, state, lambda p: adapter_for(http, p))
            print("STATUS CHECK: PASS | PLATFORM UPLOAD REQUESTS: 0")
            return
        queue_item = store.unique(files, "queue.json")
        store.queue_id = queue_item["id"]
        queue = store.get_json(queue_item)
        jobs, stats = eligible_jobs(queue, files, state, accounts, datetime.now(timezone.utc))
        print("QUEUE PLAN:", json.dumps(stats, sort_keys=True), flush=True)
        if mode == "dry-run":
            print("ENGINE DRY RUN: PASS")
            print("VIDEO DOWNLOADS: 0 | PLATFORM UPLOAD REQUESTS: 0 | DRIVE WRITES: 0")
        else:
            selected = [j for j in jobs if j["job_id"] == job_id]
            require(len(selected) == 1, "Requested job is not eligible; no upload.")
            job = selected[0]
            adapter = adapter_for(http, job["platform"])
            with tempfile.TemporaryDirectory(prefix="shorts-publisher-") as tmp:
                submit_one(store, state, job, files[job["video"]][0], adapter, Path(tmp)/"video.mp4")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["dry-run", "state-check", "status-check", "publish-one"])
    parser.add_argument("--job-id", default="")
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    print("AI SHORTS CLOUD ENGINE", ENGINE_VERSION, flush=True)
    try:
        run(args.mode, args.job_id, args.confirm)
        return 0
    except (CheckError, YouTubeError, FacebookError) as exc:
        print("ENGINE STOPPED:", exc, file=sys.stderr)
    except Exception:
        print("ENGINE STOPPED: unexpected network or validation error.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
