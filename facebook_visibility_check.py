"""Read-only diagnostic for the actual CI Page credential and existing Reel."""
import os
import re
import sys

GRAPH = "https://graph.facebook.com/v27.0"
APP = "2194345044791313"
PAGE = "582876491579257"
TEST_REEL = "2668807976890007"
ID = re.compile(r"[0-9]{5,32}")
TOKEN = re.compile(r"[A-Za-z0-9._~|\-]{20,4096}")
SCOPES = {"pages_manage_posts", "pages_read_engagement"}

class AuditError(Exception):
    pass

def read(session, path, credential, params, label):
    if not TOKEN.fullmatch(credential or ""):
        raise AuditError(label + ": missing or invalid credential format")
    try:
        reply = session.get(GRAPH + path, headers={"Authorization": "Bearer " + credential},
                            params=params, timeout=(15, 30), allow_redirects=False)
        doc = reply.json()
    except Exception:
        raise AuditError(label + ": network or JSON error") from None
    if not isinstance(doc, dict) or reply.status_code != 200 or "error" in doc:
        err = doc.get("error", {}) if isinstance(doc, dict) else {}
        code = err.get("code") if isinstance(err, dict) else None
        code = code if type(code) is int else "unknown"
        raise AuditError(f"{label}: HTTP {reply.status_code}, Graph code {code}")
    return doc

def audit(session, page_token, page, app_token, manual_reel=""):
    if page != PAGE:
        raise AuditError("PAGE CONFIG: MISMATCH")
    if manual_reel and not ID.fullmatch(manual_reel):
        raise AuditError("MANUAL REEL ID: invalid")
    owner = read(session, "/me", page_token, {"fields":"id,is_published"}, "PAGE")
    if owner.get("id") != PAGE or owner.get("is_published") is not True:
        raise AuditError("PAGE IDENTITY / PUBLISHED: FAIL")
    print("PAGE IDENTITY / PUBLISHED: PASS")
    token_ok = False
    if app_token:
        try:
            data = read(session, "/debug_token", app_token, {"input_token":page_token}, "TOKEN DEBUG").get("data", {})
            scopes = data.get("scopes", []) if isinstance(data, dict) else []
            token_ok = (isinstance(data, dict) and data.get("is_valid") is True
                        and data.get("app_id") == APP and data.get("type") == "PAGE"
                        and data.get("profile_id", PAGE) == PAGE
                        and isinstance(scopes, list) and SCOPES.issubset(scopes))
            print("ACTUAL GITHUB PAGE TOKEN / APP / SCOPES:", "PASS" if token_ok else "FAIL")
        except AuditError as exc:
            print(exc)
    else:
        print("ACTUAL GITHUB PAGE TOKEN / APP / SCOPES: NOT VERIFIED — add FACEBOOK_APP_ACCESS_TOKEN")
    results = []
    for label, vid in [("AUTO REEL", TEST_REEL)] + ([("MANUAL REEL", manual_reel)] if manual_reel else []):
        try:
            doc = read(session, "/" + vid, page_token, {"fields":"id,published,privacy,permalink_url,status"}, label)
            if doc.get("id") != vid:
                raise AuditError(label + ": ID mismatch")
            st = doc.get("status") or {}
            phase = st.get("publishing_phase") or {}
            ready = st.get("video_status") == "ready" and phase.get("status") == "complete" and phase.get("publish_status") == "published"
            public = doc.get("published") is True and (doc.get("privacy") or {}).get("value") == "EVERYONE"
            copyright_ok = (st.get("copyright_check_status") or {}).get("matches_found") is False
            print(label + " | API PUBLISHED/READY:", "PASS" if ready else "NOT CONFIRMED")
            print(label + " | API EVERYONE:", "PASS" if public else "NOT CONFIRMED")
            print(label + " | COPYRIGHT MATCH NOT REPORTED:", "YES" if copyright_ok else "UNKNOWN OR MATCH")
            results.append(ready and public)
        except AuditError as exc:
            print(exc)
            results.append(False)
    print("EXTERNAL VIEWER ACCESS: NOT VERIFIED BY ADMIN API")
    return token_ok and all(results)

def main():
    try:
        import requests
        with requests.Session() as session:
            ok = audit(session, os.environ.get("FACEBOOK_PAGE_ACCESS_TOKEN", ""),
                       os.environ.get("FACEBOOK_PAGE_ID", "").strip(),
                       os.environ.get("FACEBOOK_APP_ACCESS_TOKEN", ""),
                       os.environ.get("MANUAL_REEL_ID", "").strip())
        print("DIAGNOSTIC:", "API CHECKS PASS; EXTERNAL VISIBILITY STILL REQUIRES TEST" if ok else "ACTION REQUIRED")
        return 0 if ok else 1
    except AuditError as exc:
        print("CHECK FAILED:", exc)
        return 1
    except Exception:
        print("CHECK FAILED: unexpected response; raw details suppressed")
        return 1
    finally:
        print("UPLOAD REQUESTS: 0 | FACEBOOK WRITES: 0 | DRIVE WRITES: 0")

if __name__ == "__main__":
    sys.exit(main())
