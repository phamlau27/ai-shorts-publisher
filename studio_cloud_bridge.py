"""Studio-side staging only. No platform API, access tokens, or approval functions."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import fcntl
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.3.0"
MAX_BYTES = 256 * 1024 * 1024
MAX_JSON = 2 * 1024 * 1024
MAX_JOBS = 1000


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, key):
    _require(path.is_file() and 0 < path.stat().st_size <= MAX_JSON, "Missing or oversized JSON")
    data = json.loads(path.read_text(encoding="utf-8"))
    _require(isinstance(data, dict) and type(data.get("schema_version")) is int
             and data["schema_version"] == 1 and isinstance(data.get(key), list if key == "jobs" else dict),
             "Unexpected cloud JSON schema")
    return data


def _hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _identity(platform, account, digest):
    return hashlib.sha256(json.dumps([platform, account, digest], separators=(",", ":")).encode()).hexdigest()


class StudioCloudBridge:
    def __init__(self, root, accounts):
        self.root = Path(root).resolve()
        self.folder = self.root / "cloud_publisher"
        self.queue = self.folder / "queue.json"
        self.state = self.folder / "publisher_state.json"
        self.accounts = dict(accounts)
        _require(self.folder.is_dir(), "Cloud publisher folder not found")

    def status(self):
        queue = _read(self.queue, "jobs")
        state = _read(self.state, "records")
        return {"queue_jobs": len(queue["jobs"]), "state_records": len(state["records"]),
                "drafts": sum(j.get("status") == "queued" and j.get("approved") is False
                              for j in queue["jobs"]), "version": VERSION}

    def stage_draft(self, video, platforms, title, description, scheduled_at, *,
                    made_for_kids, made_with_ai, rights_confirmed, privacy="private",
                    hashtags=()):
        """Copy an explicitly selected output MP4 and enqueue unapproved drafts only."""
        source = Path(video).resolve(strict=True)
        output = (self.root / "output").resolve(strict=True)
        _require(source.is_relative_to(output) and source.is_file() and source.suffix.lower() == ".mp4",
                 "Select a rendered MP4 inside Studio/output")
        _require(0 < source.stat().st_size <= MAX_BYTES, "Video outside pilot size limit")
        _require(type(made_for_kids) is bool and type(made_with_ai) is bool and rights_confirmed is True,
                 "Explicit content declarations and publishing rights required")
        _require(isinstance(title, str) and 0 < len(title.strip()) <= 100
                 and isinstance(description, str) and len(description) <= 4500, "Invalid title/description")
        _require(isinstance(platforms, (list, tuple)) and platforms and
                 all(p in ("youtube", "facebook") for p in platforms)
                 and len(set(platforms)) == len(platforms), "Select unique valid platforms")
        _require(privacy in ("private", "unlisted", "public"), "Invalid YouTube privacy")
        _require(isinstance(hashtags, (list, tuple)) and len(hashtags) <= 20
                 and all(isinstance(h, str) and re.fullmatch(r"#[\w-]{1,80}", h) for h in hashtags),
                 "Invalid hashtags")
        timestamp = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
        _require(timestamp.utcoffset() is not None, "Schedule must include timezone")
        schedule = timestamp.astimezone(timezone.utc).isoformat()
        digest = _hash(source)
        name = f"clip_{digest}.mp4"
        dest = self.folder / name
        drafts = []
        for platform in platforms:
            account = self.accounts.get(platform, "")
            _require(isinstance(account, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", account), "Invalid account")
            ident = _identity(platform, account, digest)
            drafts.append({"job_id": "studio_" + ident, "status": "queued", "approved": False,
                           "rights_confirmed": True, "platform": platform, "account_id": account,
                           "video": name, "video_sha256": digest, "title": title.strip(),
                           "description": description, "hashtags": list(hashtags),
                           "scheduled_at": schedule, "privacy": "public" if platform == "facebook" else privacy,
                           "made_for_kids": made_for_kids, "made_with_ai": made_with_ai})
        # Local process lock; never run writers from separate Colab runtimes concurrently.
        lock_name = Path(tempfile.gettempdir()) / ("studio_cloud_" + hashlib.sha256(str(self.root).encode()).hexdigest() + ".lock")
        with open(lock_name, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            queue = _read(self.queue, "jobs")
            state = _read(self.state, "records")
            history = {r.get("fingerprint") for r in state["records"].values()}
            existing = {j.get("job_id") for j in queue["jobs"]}
            targets = {(j.get("platform"), j.get("account_id"), j.get("video_sha256")) for j in queue["jobs"]}
            for job in drafts:
                _require(job["job_id"] not in existing and
                         (job["platform"], job["account_id"], digest) not in targets and
                         _identity(job["platform"], job["account_id"], digest) not in history,
                         "Video already queued or in submission history")
            _require(len(queue["jobs"]) + len(drafts) <= MAX_JOBS, "Queue full")
            queue["jobs"].extend(drafts)
            raw = json.dumps(queue, ensure_ascii=False, indent=2).encode("utf-8")
            _require(len(raw) <= MAX_JSON, "Queue exceeds engine limit")
            # Keep original output untouched; stage hash-named copy before changing queue.
            if dest.exists():
                _require(dest.is_file() and _hash(dest) == digest, "Existing staged video mismatch")
            else:
                fd, temp = tempfile.mkstemp(prefix=".cloud-video-", dir=self.folder)
                os.close(fd)
                try:
                    shutil.copyfile(source, temp)
                    _require(_hash(Path(temp)) == digest and Path(temp).stat().st_size <= MAX_BYTES, "Video copy mismatch")
                    os.replace(temp, dest)
                finally:
                    Path(temp).unlink(missing_ok=True)
            _require(_hash(dest) == digest, "Staged video verification failed")
            # Keep a backup outside shared cloud folder and never touch publisher_state.json.
            backup = self.root / "backups" / "cloud_queue"
            backup.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            shutil.copyfile(self.queue, backup / (stamp + ".json"))
            fd, temp = tempfile.mkstemp(prefix=".cloud-queue-", dir=self.folder)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, self.queue)
                _require(_read(self.queue, "jobs") == queue, "Queue readback failed; review backup")
            finally:
                Path(temp).unlink(missing_ok=True)
        return drafts
