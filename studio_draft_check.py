"""AP.7: check staged drafts on Drive, without publishing or changing Drive."""
import copy
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from cloud_engine import (DriveStore, make_drive, eligible_jobs, inspect_video,
                          MAX_VIDEO_BYTES, STATE_NAME, CheckError)
from publisher import require, utc_time

MAX_DRAFTS = 10
MAX_TOTAL_BYTES = 256 * 1024 * 1024

def check_drafts(store, files, queue, state, accounts, inspector=inspect_video):
    require(isinstance(queue, dict) and isinstance(queue.get("jobs"), list)
            and all(isinstance(j, dict) for j in queue["jobs"]), "Invalid draft queue.")
    drafts = [j for j in queue["jobs"]
              if j.get("status") == "queued" and j.get("approved") is False]
    require(0 < len(drafts) <= MAX_DRAFTS, "Expected 1-10 explicitly unapproved drafts.")
    # Validate exact metadata via existing engine, on private in-memory copies only.
    simulated = copy.deepcopy(drafts)
    for job in simulated:
        job["approved"] = True
    now = max([datetime.now(timezone.utc)] + [utc_time(j.get("scheduled_at")) for j in simulated])
    candidates, _ = eligible_jobs({"schema_version": queue.get("schema_version"), "jobs": simulated},
                                  files, state, accounts, now)
    require(len(candidates) == len(drafts), "A draft would not be eligible even after approval.")
    groups = {}
    for job in candidates:
        groups.setdefault(job["video"], []).append(job)
    require(sum(int(files[name][0]["size"]) for name in groups) <= MAX_TOTAL_BYTES,
            "Draft verification size limit exceeded.")
    with tempfile.TemporaryDirectory(prefix="studio-draft-check-") as tmp:
        for i, (name, jobs) in enumerate(groups.items()):
            item = files[name][0]
            target = Path(tmp) / f"sample_{i}.mp4"
            store.download(item, jobs[0], target)
            for job in jobs:
                require(job["video_sha256"] == jobs[0]["video_sha256"], "Inconsistent video hash.")
                inspector(target, job["platform"])
    print("DRAFT JOBS VERIFIED:", len(drafts), flush=True)
    print("UNIQUE VIDEOS VERIFIED:", len(groups), flush=True)
    print("VIDEO SHA256 AND FORMAT: PASS", flush=True)
    print("DRAFT APPROVALS CHANGED: 0 | PLATFORM UPLOAD REQUESTS: 0 | DRIVE WRITES: 0")
    return len(drafts), len(groups)

def main():
    try:
        session, folder = make_drive(False)
        accounts = {p: os.environ.get(key, "").strip() for p, key in (
            ("youtube", "YOUTUBE_CHANNEL_ID"), ("facebook", "FACEBOOK_PAGE_ID"))}
        with session:
            store = DriveStore(session, folder, os.environ.get("DRIVE_STATE_FILE_ID", "").strip(), False)
            require(store.state_id, "Configure state file ID.")
            files = store.files()
            state = store.load_state(files)
            queue = store.get_json(store.unique(files, "queue.json"))
            check_drafts(store, files, queue, state, accounts)
        print("STUDIO CLOUD DRAFT CHECK: PASS")
        return 0
    except CheckError as exc:
        print("DRAFT CHECK STOPPED:", exc)
    except Exception:
        print("DRAFT CHECK STOPPED: unexpected network or validation error.")
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
