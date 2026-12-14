# AI Shorts Cloud Publisher

Bộ chạy độc lập với Colab/AI Shorts Studio. Giai đoạn 0.1 chỉ kiểm tra hàng đợi riêng trên Google Drive; không đăng video, không sửa Drive, không đọc lịch sử Postiz. Chưa có adapter đăng bài hoặc lịch cron cho tới khi xác nhận tài khoản và quyền API.

## Thiết lập Drive (một lần)

1. Tạo thư mục riêng `AI_Shorts_Studio/cloud_publisher` trên Drive, tạo một tệp văn bản `queue.json` với nội dung `{"schema_version":1,"jobs":[]}`. Không sao chép hàng đợi cũ.
2. Trong [Google Cloud Console](https://console.cloud.google.com/), chọn project riêng, bật Google Drive API. Tạo service account riêng, không cấp IAM Owner/Editor của project. Tạo JSON key. Chỉ chia sẻ **thư mục cloud_publisher** với email service account dưới quyền Viewer. Không chia sẻ toàn bộ Drive hoặc chuyển sang public.
3. Tại repo Settings → Secrets and variables → Actions → New repository secret, tạo `DRIVE_SERVICE_ACCOUNT_JSON` bằng nội dung đầy đủ của JSON key và `DRIVE_FOLDER_ID` bằng ID thư mục (phần sau /folders/ trong URL). Tuyệt đối không commit khóa JSON, token, tên video thực hay ID thư mục vào repo; không gửi qua chat. Sau khi lưu, xóa bản sao key không cần thiết. Thu hồi key nếu lộ.
4. Actions → AI Shorts Publisher - Safe Check → Run workflow → chọn drive_check → Run workflow. Kỳ vọng DRIVE FOLDER ACCESS: PASS, QUEUE READ: PASS, DRIVE DRY RUN: PASS.

## Hàng đợi riêng

Mỗi job có status, approved, platform, account_id, video (tên MP4 duy nhất trong cùng thư mục), video_sha256, title, description, scheduled_at (ISO 8601 có offset), privacy, made_for_kids, made_with_ai, job_id. Chỉ các job queued được approved=true và đến giờ mới được tính là due. Bản này chỉ đếm, không tải video hoặc xác minh nội dung SHA-256, không tự thay đổi status, không gửi bất kỳ yêu cầu đăng bài.

Mẫu cấu trúc trống: `{"schema_version":1,"jobs":[]}`.

## Trạng thái

- Test offline chạy khi push vào main.
- Kiểm tra Drive thủ công, chỉ đọc dữ liệu, log chỉ số lượng và trạng thái.
- YouTube và Facebook: có workflow kiểm tra kết nối chỉ đọc. Đăng video thật và chạy theo lịch: chưa bật. Sẽ chuẩn bị cơ chế lưu trạng thái chống đăng lặp và thử một video được duyệt rõ ràng trước khi bật cron.
- Không cần chạy Colab để worker hoạt động sau khi hoàn tất các bước tích hợp.

## Kiểm tra YouTube API (AP.4)

- Dùng OAuth Desktop app và quyền `youtube.readonly`, `youtube.upload`.
- Lưu JSON authorized-user có refresh token vào secret `YOUTUBE_TOKEN_JSON` và ID kênh dự kiến vào `YOUTUBE_CHANNEL_ID`. Không lưu token trong repo.
- Workflow **YouTube API - Read-only Check** chạy khi cập nhật mã kiểm tra trên main hoặc khi chạy thủ công. Chỉ làm mới token tại Google và gọi channels.list với mine=true. Kết quả không in token, thông tin kênh hoặc ID kênh.
- Nếu response làm mới token không trả scope, chỉ xác nhận cấu hình scope và đọc kênh, chưa xác nhận độc lập quyền upload.
- Không gửi yêu cầu upload, không sửa YouTube hoặc Google Drive. Không có cron. Token từ OAuth External Testing cần được xử lý trước khi vận hành dài hạn.

## Kiểm tra Facebook API (AP.5)

- Dùng Page Access Token của Fanpage quản lý, không dùng User Access Token.
- Tạo secret `FACEBOOK_PAGE_ACCESS_TOKEN` và `FACEBOOK_PAGE_ID`. Không lưu token hoặc ID thật trong repo hay log.
- Workflow **Facebook API - Read-only Check** sử dụng Graph API v27.0, chỉ gọi GET /me và GET /me/published_posts (tối đa một ID, không phân trang). Xác minh đúng Page và khả năng đọc.
- Kiểm tra quyền `pages_manage_posts` và hạn truy cập dữ liệu trong Meta Access Token Debugger riêng. Workflow không xác minh độc lập quyền tạo bài, không gọi endpoint đăng Reels. Token không có hạn hết hiệu lực vẫn có thể bị thu hồi hoặc hết hạn truy cập dữ liệu.
- Không đăng video, không sửa Facebook hoặc Drive, không bật cron.

## Cloud Publishing Engine (AP.6)

- Tách `queue.json` (Studio ghi, worker đọc) và `publisher_state.json` (worker ghi, không chỉnh sửa đồng thời). Tạo state file với nội dung `{"schema_version":1,"records":{}}`; lấy ID file chính xác và đặt secret `DRIVE_STATE_FILE_ID`. Chỉ cấp Editor cho **file state**, giữ cả folder Viewer. Không tạo hoặc xóa file Drive bằng service account. Không reset/đổi state file ID, vì đây là nhật ký chống đăng trùng.
- Mỗi job phải có `approved: true`, `rights_confirmed: true` (chủ sở hữu có quyền đăng), `status: "queued"`, đúng account, thời gian có timezone, SHA-256, nội dung và khai báo thật. Không nhập lịch sử Postiz hoặc tái sử dụng video đã đăng. Engine kiểm tra hash, kích thước, ffprobe trước khi gửi; giới hạn pilot 256 MiB; Facebook dùng 9:16, 540x960 trở lên, 4–60 giây, 23 FPS trở lên; YouTube dọc/vuông ≤180 giây. Không chuyển mã. Hashtag được nối vào description, mặc định YouTube category 22 nếu không có category_id. Khai báo AI đúng nội dung; YouTube containsSyntheticMedia và Facebook is_ai_generated được lấy từ made_with_ai.
- Workflow **Cloud Publishing Engine** chạy dry-run trên push; không tải video và không ghi Drive. Chạy thủ công `state-check` sau khi thêm state secret để xác minh ghi/đọc lại state; không gửi video. `status-check` chỉ đồng bộ trạng thái job submitted có ID, không upload lại.
- `publish-one` chỉ hoạt động khi đặt repository variable `LIVE_PUBLISHING_ENABLED=true`, chọn job_id và confirm=PUBLISH. Giữ biến chưa đặt/tắt đến AP.8. Không có cron. Mỗi run tối đa một job upload. YouTube dùng resumable session, Facebook dùng start/local upload/finish. Không tự retry upload: reservation ghi/readback trước mọi upload, checkpoint sau khi nhận ID, trạng thái ambiguous/review_required không tự gửi lại. State file cập nhật tuần tự dưới concurrency group của GitHub. Không sửa state bằng công cụ khác trong lúc chạy. Không bảo đảm exactly-once khi người dùng xóa/reset ledger hoặc đăng từ công cụ khác.
- `submitted` chỉ là API nhận; cần `status-check` để xác nhận processing và privacy/publication. Lỗi không chắc chắn phải đối chiếu thủ công trên nền tảng. Chưa kiểm thử upload thật, chưa kích hoạt lịch production. Tắt token/variable khi khẩn cấp và không chạy Postiz song song cho cùng video.

## Studio bridge (AP.7 staging)

`studio_cloud_bridge.py` is a standalone, dependency-free Colab/Linux module. Install a reviewed pinned revision in Studio/src; instantiate `StudioCloudBridge(root, accounts)` using locally configured account IDs. The bridge is staging-only: `status()` reads queue/state, and `stage_draft(...)` requires explicit output file, target platforms, metadata, timezone-aware schedule, content declarations and rights confirmation. It stages a SHA-256 named MP4 copy (max 256 MiB), refuses duplicates in cloud queue/ledger, backs up queue outside shared folder and creates only `approved: false` jobs. It never calls platform APIs, never edits the ledger, and has no approve or publish method. An actual media-format test is still performed by the cloud engine before any permitted upload.

No Postiz history import, no existing Studio app/launcher modification in this phase. Only one Studio writer runtime at a time; don't edit queue concurrently from Drive UI or another runtime. The local lock does not coordinate separate Colab VMs. Real Drive-mount staging, user-interface wiring, approvals and scheduled cloud execution require later verification. Keep live publishing disabled.

### Read-only draft verification
Workflow **Studio Cloud Draft - Read-only Check** validates 1–10 unapproved drafts, account IDs, content declarations, deduplication and matching media hashes and format using read-only Drive access. It downloads each unique video once to a temporary runner path, with a combined 256 MiB limit, and discards it after verification. Metadata eligibility is simulated in memory only; the on-Drive queue remains unapproved. This workflow receives no platform access tokens, never invokes an upload, and never writes Drive. Run manually after staging additional drafts; it also runs on edits to its own verification code.

## AP.8 scheduled worker (disabled for live submission by default)

**Cloud Publisher - Scheduled Worker** runs every 15 minutes (UTC minutes 7, 22, 37, 52). Push and manual dispatch always plan read-only, even if both variables are true. Scheduled runs plan read-only unless BOTH repository variables `LIVE_PUBLISHING_ENABLED=true` and `CLOUD_SCHEDULED_UPLOADS_ENABLED=true` are set. Do not create or enable either until the owner explicitly authorizes live publishing and an end-to-end pilot is verified. The read-only job receives no platform access tokens.

Local `cloud_approval.py` is installed separately in Studio/src; `CloudApproval(root).list_jobs()` reads queue and ledger. `change(job_id, "approve", confirmation="APPROVE", scheduled_at=ISO_TIME)` approves exactly one job for a new timezone-aware schedule at least 5 minutes in the future. Each approval binds all current fields via SHA-256; changing the job invalidates it. This is an integrity check, not a signature against the Drive owner. `change(job_id, "cancel", confirmation="CANCEL")` cancels only a queued, unreserved job. Disable scheduled upload and wait for all publishing workflows to stop before editing or cancelling approved jobs; local locks cannot stop in-flight remote uploads. No state file deletion, no Postiz history import, no video deletion.

After live gates are explicitly enabled, each scheduled tick reconciles up to 10 submitted jobs and submits at most one ready job, using the same durable ledger and shared concurrency group. It blocks changed approvals, submissions already recorded, and schedules more than 24 hours overdue. Ambiguous submissions require manual review; no retry of reserved uploads. GitHub scheduling can be delayed or disabled, so this is periodic best-effort service, not guaranteed exact-minute dispatch. OAuth Testing refresh tokens and Facebook token/data expiry need review before production. Live upload and automatic scheduled execution still require a user-approved pilot.
