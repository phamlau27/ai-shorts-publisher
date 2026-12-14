"""Explicit local approval/cancellation of one Studio cloud draft; no network calls."""
import copy
import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "0.4.0"
MAX_JSON = 2 * 1024 * 1024

def approval_fingerprint(job):
    payload = {k: v for k, v in job.items() if k != "approval_fingerprint"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()

def is_approved(job):
    return (job.get("approved") is True and isinstance(job.get("approval_fingerprint"), str)
            and approval_fingerprint(job) == job["approval_fingerprint"])

def _require(ok, message):
    if not ok:
        raise ValueError(message)

def _read(path, key):
    _require(path.is_file() and 0 < path.stat().st_size <= MAX_JSON, "Missing or oversized JSON.")
    data = json.loads(path.read_text(encoding="utf-8"))
    _require(type(data.get("schema_version")) is int and data["schema_version"] == 1
             and isinstance(data.get(key), list if key == "jobs" else dict), "Invalid schema.")
    return data

def _target_fingerprint(job):
    return hashlib.sha256(json.dumps([job["platform"], job["account_id"], job["video_sha256"]],
                                      separators=(",", ":")).encode()).hexdigest()

class CloudApproval:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.folder = self.root / "cloud_publisher"
        self.queue = self.folder / "queue.json"
        self.state = self.folder / "publisher_state.json"

    def list_jobs(self):
        q, state = _read(self.queue, "jobs"), _read(self.state, "records")["records"]
        # Return actionable local metadata; nothing is sent to a platform.
        return [dict(copy.deepcopy(j), remote_state=state.get(j["job_id"], {}).get("status"),
                     approval_valid=is_approved(j)) for j in q["jobs"]]

    def change(self, job_id, action, *, confirmation, scheduled_at=None):
        _require(action in ("approve", "cancel") and confirmation == {"approve": "APPROVE", "cancel": "CANCEL"}[action],
                 "Explicit confirmation required.")
        lock_name = Path(tempfile.gettempdir()) / ("studio_cloud_" + hashlib.sha256(str(self.root).encode()).hexdigest() + ".lock")
        with open(lock_name, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            q, state = _read(self.queue, "jobs"), _read(self.state, "records")["records"]
            matches = [j for j in q["jobs"] if j.get("job_id") == job_id]
            _require(len(matches) == 1, "Job not found or ambiguous.")
            job = matches[0]
            _require(job.get("status") == "queued", "Only queued jobs can be changed.")
            _require(job_id not in state and _target_fingerprint(job) not in
                     {r.get("fingerprint") for r in state.values()}, "Job already reserved or submitted.")
            if action == "approve":
                _require(job.get("approved") is False or is_approved(job), "Invalid existing approval.")
                _require(job.get("rights_confirmed") is True and job.get("imported_history") is not True,
                         "Publishing rights not confirmed.")
                _require(isinstance(scheduled_at, str), "Set a new explicit schedule.")
                t = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
                _require(t.utcoffset() is not None and
                         t >= datetime.now(timezone.utc) + timedelta(minutes=5),
                         "Choose a timezone-aware time at least five minutes in the future.")
                job["scheduled_at"] = t.astimezone(timezone.utc).isoformat()
                job["approved"] = True
                job["approval_fingerprint"] = approval_fingerprint(job)
            else:
                job["approved"] = False
                job["status"] = "cancelled"
                job.pop("approval_fingerprint", None)
            raw = json.dumps(q, indent=2, ensure_ascii=False).encode("utf-8")
            _require(len(raw) <= MAX_JSON, "Queue exceeds limit.")
            # Re-read ledger before writing. For cancellation, stop scheduled runs
            # and wait for in-flight uploads; a local lock cannot stop a remote runner.
            latest = _read(self.state, "records")["records"]
            _require(job_id not in latest and _target_fingerprint(job) not in
                     {r.get("fingerprint") for r in latest.values()}, "Remote state changed; stop.")
            backup = self.root / "backups" / "cloud_queue"
            backup.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            shutil.copyfile(self.queue, backup / (stamp + ".json"))
            fd, tmp = tempfile.mkstemp(prefix=".cloud-approval-", dir=self.folder)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, self.queue)
                _require(_read(self.queue, "jobs") == q, "Queue readback failed.")
            finally:
                Path(tmp).unlink(missing_ok=True)
            return copy.deepcopy(job)
