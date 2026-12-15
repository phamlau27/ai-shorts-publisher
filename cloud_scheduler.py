"""Bounded periodic publishing worker. Read-only unless both gates and a schedule or explicit fallback request."""
import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from cloud_approval import is_approved
from cloud_engine import (DriveStore, make_drive, eligible_jobs, refresh_statuses,
                          submit_one, adapter_for, CheckError)
from publisher import require, utc_time

MAX_LATENESS = timedelta(hours=24)

def live_allowed(event, live, auto, fallback=None):
    authorized_event = event == "schedule" or (event == "workflow_dispatch" and fallback == "true")
    return authorized_event and live == "true" and auto == "true"

def plan(queue, files, state, accounts, now):
    eligible, stats = eligible_jobs(queue, files, state, accounts, now)
    ready = [job for job in eligible if is_approved(job)
             and now - utc_time(job["scheduled_at"]) <= MAX_LATENESS]
    stats["blocked_approval_fingerprint"] = sum(not is_approved(job) for job in eligible)
    stats["blocked_overdue"] = sum(is_approved(job) and
                                 now - utc_time(job["scheduled_at"]) > MAX_LATENESS for job in eligible)
    safe = [job for job in ready if not job.get("title", "").lstrip().lstrip('"').lstrip().startswith(("{", "["))]
    stats["blocked_metadata"] = len(ready) - len(safe)
    ready = safe
    stats["scheduled_ready"] = len(ready)
    return ready, stats

def tick(store, files, queue, state, accounts, now, live, adapter_factory):
    if live:
        state = refresh_statuses(store, state, adapter_factory, max_checks=10)
    jobs, stats = plan(queue, files, state, accounts, now)
    print("SCHEDULER PLAN:", json.dumps(stats, sort_keys=True), flush=True)
    if not live:
        print("SCHEDULER DRY RUN: PASS | PLATFORM UPLOAD REQUESTS: 0 | DRIVE WRITES: 0")
        return 0
    if not jobs:
        print("SCHEDULED UPLOADS: 0 (no ready job)")
        return 0
    count = 0
    started = time.monotonic()
    for job in jobs[:12]:
        if count >= 4 or time.monotonic() - started >= 360:
            break
        try:
            with tempfile.TemporaryDirectory(prefix="scheduled-publisher-") as tmp:
                state = submit_one(store, state, job, files[job["video"]][0], adapter_factory(job["platform"]),
                           Path(tmp) / "video.mp4")
        except CheckError as exc:
            if str(exc) not in ("Video outside conservative Facebook Reel format.",
                                "Video outside YouTube Shorts format.",
                                "Invalid video properties.",
                                "Cannot validate video media properties with ffprobe."):
                raise
            print("JOB SKIPPED (pre-upload media validation):", job["job_id"], str(exc), flush=True)
            continue
        count += 1
    print("SCHEDULED SUBMISSIONS:", count)
    return count

def main():
    import requests
    live = live_allowed(os.environ.get("GITHUB_EVENT_NAME"), os.environ.get("LIVE_PUBLISHING_ENABLED"),
                        os.environ.get("CLOUD_SCHEDULED_UPLOADS_ENABLED"),
                        os.environ.get("CLOUD_FALLBACK_REQUESTED"))
    try:
        session, folder = make_drive(live)
        state_id = os.environ.get("DRIVE_STATE_FILE_ID", "").strip()
        require(state_id, "Configure durable state file.")
        accounts = {p: os.environ.get(k, "").strip() for p, k in
                    (("youtube", "YOUTUBE_CHANNEL_ID"), ("facebook", "FACEBOOK_PAGE_ID"))}
        with session, requests.Session() as http:
            store = DriveStore(session, folder, state_id, live)
            files = store.files()
            state = store.load_state(files)
            item = store.unique(files, "queue.json")
            store.queue_id = item["id"]
            queue = store.get_json(item)
            adapters = {}
            def factory(platform):
                if platform not in adapters:
                    adapters[platform] = adapter_for(http, platform)
                return adapters[platform]
            tick(store, files, queue, state, accounts, datetime.now(timezone.utc), live, factory)
        return 0
    except CheckError as exc:
        print("SCHEDULER STOPPED:", exc)
    except Exception:
        print("SCHEDULER STOPPED: network or validation error; review before retry.")
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
