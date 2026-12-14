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
- YouTube, Facebook và chạy theo lịch: chưa bật. Sẽ kết nối OAuth/Page token, kiểm tra đúng kênh, chuẩn bị cơ chế lưu trạng thái chống đăng lặp và thử một video được duyệt rõ ràng trước khi bật cron.
- Không cần chạy Colab để worker hoạt động sau khi hoàn tất các bước tích hợp.
