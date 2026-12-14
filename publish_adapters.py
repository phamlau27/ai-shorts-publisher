"""Official API adapters. Call only after durable reservation; no automatic upload retries."""
import os
import re
from urllib.parse import urlsplit, parse_qs

import youtube_check as yt
import facebook_check as fb
from publisher import CheckError, require

YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
YT_VIDEOS = "https://www.googleapis.com/youtube/v3/videos"
YT_ID = re.compile(r"[A-Za-z0-9_-]{11}")
FB_ID = re.compile(r"[0-9]{5,32}")
TIMEOUT = (15, 180)


def checked_body(response, label, codes=(200,)):
    require(response.status_code in codes, label + " failed (HTTP %d)." % response.status_code)
    try:
        data = response.json()
    except Exception:
        raise CheckError(label + " returned invalid JSON.") from None
    require(isinstance(data, dict) and "error" not in data, label + " rejected.")
    return data


def description(job):
    text = job.get("description", "").strip()
    tags = job.get("hashtags", [])
    require(isinstance(tags, list) and len(tags) <= 30 and
            all(isinstance(x, str) and re.fullmatch(r"#[^\s#<>]{1,100}", x) for x in tags),
            "Invalid hashtags.")
    missing = [x for x in dict.fromkeys(tags) if x not in text.split()]
    if missing:
        text = (text + "\n\n" + " ".join(missing)).strip()
    require(len(text.encode("utf-8")) <= 5000, "Description too long.")
    return text


def youtube_metadata(job):
    title = job["title"].strip()
    require(not any(x in title for x in "<>") and 0 < len(title) <= 100, "Invalid YouTube title.")
    desc = description(job)
    require(not any(x in desc for x in "<>"), "Invalid YouTube description.")
    category = str(job.get("category_id", "22"))
    require(re.fullmatch(r"[0-9]{1,3}", category), "Invalid YouTube category.")
    return {"snippet": {"title": title, "description": desc, "categoryId": category},
            "status": {"privacyStatus": job["privacy"],
                       "selfDeclaredMadeForKids": job["made_for_kids"],
                       "containsSyntheticMedia": job["made_with_ai"]}}


def youtube_location(url):
    require(isinstance(url, str), "Missing YouTube upload session.")
    try:
        value = urlsplit(url)
        valid = (value.scheme == "https" and value.netloc == "www.googleapis.com" and
                 value.path == "/upload/youtube/v3/videos" and not value.fragment and
                 len(parse_qs(value.query).get("upload_id", [])) == 1)
    except ValueError:
        valid = False
    require(valid, "Unexpected YouTube upload session endpoint.")
    return url


class YouTubeAdapter:
    def __init__(self, session, raw_token, channel):
        self.session = session
        key, self.account = yt.parse_config(raw_token, channel)
        self.token, scopes = yt.authorize_youtube(session, key, self.account)
        require(scopes, "YouTube upload grant was not confirmed in refresh response.")
        self.headers = {"Authorization": "Bearer " + self.token}

    def upload(self, job, path, checkpoint):
        require(job["account_id"] == self.account, "YouTube account mismatch.")
        metadata = youtube_metadata(job)
        length = path.stat().st_size
        start = self.session.post(
            YT_UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"},
            headers={**self.headers, "X-Upload-Content-Length": str(length),
                     "X-Upload-Content-Type": "video/mp4"},
            json=metadata, timeout=TIMEOUT, allow_redirects=False)
        require(start.status_code == 200, "YouTube upload session failed (HTTP %d)." % start.status_code)
        location = youtube_location(start.headers.get("Location"))
        # Session URL is sensitive. Do not store it in logs or ledger.
        checkpoint("youtube_upload_started", None)
        with path.open("rb") as file:
            result = self.session.put(location, data=file,
                                      headers={**self.headers, "Content-Type": "video/mp4",
                                               "Content-Length": str(length)},
                                      timeout=TIMEOUT, allow_redirects=False)
        body = checked_body(result, "YouTube video upload", (200, 201))
        video_id = body.get("id")
        require(isinstance(video_id, str) and YT_ID.fullmatch(video_id), "Missing YouTube video ID.")
        # Store the ID before interpreting metadata; never re-upload on an ambiguous response.
        checkpoint("youtube_upload_returned", video_id)
        if isinstance(body.get("snippet"), dict):
            require(body["snippet"].get("channelId", self.account) == self.account,
                    "YouTube returned a different channel.")
        return video_id

    def status(self, entry):
        video_id = entry["remote_id"]
        require(YT_ID.fullmatch(video_id) and entry["account_id"] == self.account,
                "Invalid YouTube status target.")
        result = self.session.get(YT_VIDEOS,
                                  params={"part": "snippet,status", "id": video_id,
                                          "fields": "items(id,snippet(channelId),status(uploadStatus,privacyStatus))"},
                                  headers=self.headers, timeout=(15, 30), allow_redirects=False)
        data = checked_body(result, "YouTube video status").get("items")
        if not isinstance(data, list) or len(data) != 1:
            return "review_required"
        item = data[0]
        if item.get("id") != video_id or item.get("snippet", {}).get("channelId") != self.account:
            return "review_required"
        status = item.get("status", {})
        if status.get("uploadStatus") in ("failed", "rejected", "deleted"):
            return "review_required"
        if status.get("uploadStatus") == "processed":
            if status.get("privacyStatus") != entry["privacy"]:
                return "review_required"
            return {"public": "published", "private": "private_ready",
                    "unlisted": "unlisted_ready"}[entry["privacy"]]
        return "submitted"


class FacebookAdapter:
    def __init__(self, session, token, page):
        self.session = session
        self.token, self.account = fb.parse_config(token, page)
        fb.check_facebook(session, self.token, self.account)
        self.headers = {"Authorization": "Bearer " + self.token}

    def upload(self, job, path, checkpoint):
        require(job["account_id"] == self.account and job["privacy"] == "public",
                "Facebook Page or privacy mismatch.")
        desc = description(job)
        endpoint = fb.GRAPH_URL + "/" + self.account + "/video_reels"
        start = self.session.post(endpoint, data={"upload_phase": "start"},
                                  headers=self.headers, timeout=TIMEOUT, allow_redirects=False)
        info = checked_body(start, "Facebook Reel start")
        video_id = info.get("video_id")
        require(isinstance(video_id, str) and FB_ID.fullmatch(video_id), "Missing Facebook video ID.")
        checkpoint("facebook_upload_started", video_id)
        # Meta's official local-upload endpoint. Accept only the known host/path and returned ID.
        expected = "https://rupload.facebook.com/video-upload/v27.0/" + video_id
        require(info.get("upload_url") == expected, "Unexpected Facebook upload endpoint.")
        size = path.stat().st_size
        with path.open("rb") as file:
            uploaded = self.session.post(
                expected, data=file, headers={"Authorization": "OAuth " + self.token,
                    "offset": "0", "file_size": str(size), "Content-Type": "application/octet-stream",
                    "Content-Length": str(size)},
                timeout=TIMEOUT, allow_redirects=False)
        require(checked_body(uploaded, "Facebook Reel upload").get("success") is True,
                "Facebook binary upload not confirmed.")
        checkpoint("facebook_finish_pending", video_id)
        finished = self.session.post(endpoint, headers=self.headers,
                                    data={"upload_phase": "finish", "video_id": video_id,
                                          "video_state": "PUBLISHED", "title": job["title"].strip(),
                                          "description": desc,
                                          "is_ai_generated": str(job["made_with_ai"]).lower()},
                                    timeout=TIMEOUT, allow_redirects=False)
        require(checked_body(finished, "Facebook Reel finish").get("success") is True,
                "Facebook publish request not confirmed.")
        checkpoint("facebook_finish_returned", video_id)
        return video_id

    def status(self, entry):
        video_id = entry["remote_id"]
        require(FB_ID.fullmatch(video_id) and entry["account_id"] == self.account,
                "Invalid Facebook status target.")
        result = self.session.get(fb.GRAPH_URL + "/" + video_id,
                                  headers=self.headers, params={"fields": "id,status"},
                                  timeout=(15, 30), allow_redirects=False)
        data = checked_body(result, "Facebook Reel status")
        require(data.get("id") == video_id, "Facebook video ID mismatch.")
        status = data.get("status", {})
        if status.get("video_status") in ("error", "failed"):
            return "review_required"
        phases = [status.get(x, {}) for x in ("uploading_phase", "processing_phase", "publishing_phase")]
        if any(p.get("status") in ("error", "failed") for p in phases):
            return "review_required"
        if status.get("video_status") == "ready" and phases[-1].get("status") == "complete":
            return "published"
        return "submitted"


def adapter_for(session, platform):
    if platform == "youtube":
        return YouTubeAdapter(session, os.environ.get("YOUTUBE_TOKEN_JSON"),
                              os.environ.get("YOUTUBE_CHANNEL_ID"))
    if platform == "facebook":
        return FacebookAdapter(session, os.environ.get("FACEBOOK_PAGE_ACCESS_TOKEN"),
                               os.environ.get("FACEBOOK_PAGE_ID"))
    raise CheckError("Unsupported adapter.")
