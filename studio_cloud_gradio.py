"""AI Shorts Studio V5.0: Cloud Publisher tab and guarded installer.

No network/API requests from this module. Only explicit button clicks stage or
approve jobs with the existing bridge. Never alters the cloud state ledger.
"""
import ast
import json
import os
import re
import shutil
import tempfile
import textwrap
from datetime import datetime, timedelta
from pathlib import Path

from studio_cloud_panel import projects, metadata, _tags, VN
from studio_cloud_bridge import StudioCloudBridge
from cloud_approval import CloudApproval

VERSION = "5.0.0"
MARKER = "V500_CLOUD_TAB"
CONFIG = "config/cloud_ui_accounts.json"
PLATFORMS = ("youtube", "facebook")


def _accounts(value):
    if not isinstance(value, dict) or set(value) != set(PLATFORMS):
        raise ValueError("Thiếu cấu hình tài khoản Cloud Publisher.")
    for p in PLATFORMS:
        if not isinstance(value[p], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value[p]):
            raise ValueError("Account ID không hợp lệ: " + p)
    return dict(value)


def parse_schedule(date_text, time_text):
    try:
        when = datetime.strptime(str(date_text).strip() + " " + str(time_text).strip(), "%Y-%m-%d %H:%M").replace(tzinfo=VN)
    except (ValueError, TypeError):
        raise ValueError("Ngày giờ phải đúng định dạng YYYY-MM-DD và HH:MM.")
    if when < datetime.now(VN) + timedelta(minutes=6):
        raise ValueError("Chọn thời điểm ít nhất 6 phút trong tương lai.")
    return when


class CloudTab:
    def __init__(self, root, accounts):
        self.root = Path(root).resolve()
        self.accounts = _accounts(accounts)
        self.bridge = StudioCloudBridge(self.root, self.accounts)
        self.approval = CloudApproval(self.root)

    def catalog(self):
        return projects(self.root)

    def require_video(self, project, video):
        if not project or not video:
            raise ValueError("Chọn dự án và video.")
        choices = {str(p): p for p in self.catalog().get(project, [])}
        if str(video) not in choices:
            raise ValueError("Video không còn thuộc dự án. Hãy làm mới danh sách.")
        return choices[str(video)]

    def video_choices(self, project):
        paths = self.catalog().get(project, [])
        base = self.root / "output" / str(project)
        return [(str(p.relative_to(base)), str(p)) for p in paths]

    def load(self, project, video):
        if not project or not video:
            return "", "", "", ""
        p = self.require_video(project, video)
        m = metadata(self.root, project, p)
        return m["title"], m["description"], " ".join(m["hashtags"]), "Nguồn: " + m["source"]

    def table(self):
        labels = {"youtube":"YouTube", "facebook":"Facebook"}
        rows = []
        for j in self.approval.list_jobs():
            when = datetime.fromisoformat(j["scheduled_at"].replace("Z","+00:00")).astimezone(VN)
            status = j.get("remote_state") or (
                "đã duyệt" if j.get("approval_valid") and j.get("status") == "queued"
                else "bản nháp" if j.get("status") == "queued" else j.get("status"))
            rows.append([when.strftime("%d/%m/%Y %H:%M"), labels.get(j["platform"],j["platform"]),
                         j["title"], j.get("privacy", ""), status, j["job_id"]])
        return rows

    def create(self, project, video, title, desc, tags, platforms, privacy, kids, ai,
               rights, date_text, time_text, *, approve=False):
        chosen = self.require_video(project, video)
        when = parse_schedule(date_text, time_text)
        if not title or not title.strip():
            raise ValueError("Nhập tiêu đề trước khi lưu.")
        if not platforms or any(p not in PLATFORMS for p in platforms):
            raise ValueError("Chọn ít nhất một nền tảng hợp lệ.")
        if rights is not True:
            raise ValueError("Bạn cần có quyền xuất bản video.")
        if kids not in ("yes", "no") or ai not in ("yes", "no"):
            raise ValueError("Kiểm tra khai báo trẻ em và nội dung AI.")
        jobs = self.bridge.stage_draft(
            chosen, list(platforms), title, desc or "", when.isoformat(),
            made_for_kids=kids == "yes", made_with_ai=ai == "yes",
            rights_confirmed=True, privacy=privacy, hashtags=_tags(tags)
        )
        if not approve:
            return f"Đã lưu {len(jobs)} bản nháp. Chưa được duyệt, không tự đăng."
        done = 0
        try:
            for j in jobs:
                self.approval.change(j["job_id"], "approve", confirmation="APPROVE",
                                     scheduled_at=when.isoformat())
                done += 1
        except Exception as exc:
            return f"Đã duyệt {done}/{len(jobs)} job; số còn lại là nháp. Kiểm tra bảng lịch trước khi thử tiếp. Lỗi: {exc}"
        return (f"Đã đặt lịch {done} job lúc {when:%d/%m/%Y %H:%M} (giờ Việt Nam). "
                "GitHub chỉ xử lý khi lịch tự động được bật. Chưa có yêu cầu upload trực tiếp.")

    def draft_choices(self):
        return [(f"{j['platform']} | {j['title']} | {j['job_id'][-12:]}",j["job_id"])
                for j in self.approval.list_jobs()
                if j.get("status") == "queued" and j.get("approved") is False
                and not j.get("remote_state") and j.get("account_id") == self.accounts.get(j.get("platform"))]

    def draft(self, jid):
        if jid not in {x[1] for x in self.draft_choices()}:
            raise ValueError("Bản nháp không còn khả dụng.")
        return next(j for j in self.approval.list_jobs() if j["job_id"] == jid)

    def approve_draft(self, jid, confirmed, date_text, time_text):
        if confirmed is not True:
            raise ValueError("Xác nhận đã kiểm tra nội dung, khai báo và quyền đăng của bản nháp.")
        self.draft(jid)
        when = parse_schedule(date_text, time_text)
        self.approval.change(jid, "approve", confirmation="APPROVE", scheduled_at=when.isoformat())
        return f"Đã duyệt lịch bản nháp lúc {when:%d/%m/%Y %H:%M} (giờ Việt Nam)."


def build_cloud_tab(root):
    """Add content inside the existing gr.Tab context; do not create/launch Blocks."""
    import gradio as gr
    root = Path(root)
    try:
        service = CloudTab(root, json.loads((root/CONFIG).read_text(encoding="utf-8")))
        initial_projects = list(service.catalog())
        initial_rows = service.table()
        initial_drafts = service.draft_choices()
    except Exception as e:
        gr.Markdown("Cloud Publisher chưa sẵn sàng. Kiểm tra cấu hình và các tệp queue/state.")
        gr.Textbox(label="Chi tiết", value=str(e), interactive=False)
        return

    gr.Markdown("## Đặt lịch đăng YouTube Shorts & Facebook Reels")
    with gr.Row():
        project = gr.Dropdown(label="Dự án", choices=initial_projects, value=None, scale=2)
        video = gr.Dropdown(label="Video", choices=[], value=None, scale=2)
        refresh = gr.Button("↻ Làm mới", scale=1)
    source = gr.Textbox(label="Nguồn metadata", interactive=False)
    title = gr.Textbox(label="Tiêu đề", max_lines=2)
    desc = gr.Textbox(label="Mô tả", lines=4)
    tags = gr.Textbox(label="Hashtag")
    restore = gr.Button("Khôi phục metadata gốc", variant="secondary")
    with gr.Row():
        platforms = gr.CheckboxGroup(label="Nền tảng", choices=[("YouTube Shorts","youtube"),("Facebook Reels","facebook")], value=list(PLATFORMS))
        privacy = gr.Dropdown(label="Quyền riêng tư YouTube", choices=[("Công khai","public"),("Không công khai","unlisted"),("Riêng tư","private")], value="public")
    with gr.Row():
        kids = gr.Radio(label="Dành cho trẻ em?", choices=[("Không","no"),("Có","yes")], value="no")
        ai = gr.Radio(label="Khai báo nội dung AI", choices=[("Có","yes"),("Không","no")], value=None)
    rights = gr.Checkbox(label="Tôi có quyền xuất bản video đã chọn và đã kiểm tra các khai báo.", value=True)
    gr.Markdown("Kiểm tra quyền đăng và khai báo đúng nội dung trước khi xác nhận. Facebook công khai với người ngoài hiện chưa được xác minh.")
    initial = datetime.now(VN) + timedelta(minutes=20)
    with gr.Row():
        date_text = gr.Textbox(label="Ngày đăng (YYYY-MM-DD)", value=initial.strftime("%Y-%m-%d"))
        time_text = gr.Textbox(label="Giờ Việt Nam (HH:MM, UTC+7)", value=initial.strftime("%H:%M"))
    with gr.Row():
        save = gr.Button("Lưu bản nháp")
        schedule = gr.Button("Xác nhận đặt lịch", variant="primary")
    status = gr.Textbox(label="Kết quả", interactive=False)
    gr.Markdown("### Lịch Cloud hiện có")
    table = gr.Dataframe(headers=["Giờ VN", "Nền tảng", "Tiêu đề", "Quyền riêng tư", "Trạng thái", "Job ID"],
                         value=initial_rows, interactive=False, datatype=["str"]*6)
    refresh_table = gr.Button("↻ Cập nhật lịch")
    with gr.Accordion("Duyệt bản nháp đã lưu", open=False):
        draft_picker = gr.Dropdown(label="Bản nháp", choices=initial_drafts, value=None)
        details = gr.Textbox(label="Chi tiết bản nháp", lines=7, interactive=False)
        check_draft = gr.Checkbox(label="Tôi đã kiểm tra nội dung bản nháp, khai báo và quyền đăng.", value=False)
        draft_approve = gr.Button("Duyệt bản nháp theo ngày giờ ở trên", variant="primary")

    def clear_video(p):
        return gr.update(choices=service.video_choices(p), value=None), "", "", "", "", None, True

    def load_video(p, v):
        try:
            return *service.load(p,v), None, True
        except Exception as e:
            return "", "", "", "Lỗi metadata: "+str(e), None, True

    def refresh_projects(p):
        choices = list(service.catalog())
        selected = p if p in choices else None
        return gr.update(choices=choices,value=selected), *clear_video(selected)

    def refresh_history():
        try:
            return service.table(), gr.update(choices=service.draft_choices(), value=None)
        except Exception:
            return gr.skip(), gr.skip()

    def review_draft(jid):
        try:
            j = service.draft(jid)
            preview = {k:j.get(k) for k in ("platform","title","description","hashtags","privacy",
                        "made_for_kids","made_with_ai","rights_confirmed","video","scheduled_at")}
            return json.dumps(preview,ensure_ascii=False,indent=2),False
        except Exception:
            return "",False

    def submit(approved, *args):
        try:
            message = service.create(*args, approve=approved)
        except Exception as e:
            message = "Chưa hoàn tất: " + str(e)
        return message, *refresh_history()

    def approve_existing(jid, confirmed, day, clock):
        try:
            msg = service.approve_draft(jid,confirmed,day,clock)
        except Exception as e:
            msg = "Chưa hoàn tất: " + str(e)
        return msg, *refresh_history(), "", False

    project.change(clear_video, inputs=[project], outputs=[video,title,desc,tags,source,ai,rights], queue=False, api_name=False)
    video.change(load_video, inputs=[project,video], outputs=[title,desc,tags,source,ai,rights], queue=False, api_name=False)
    restore.click(load_video, inputs=[project,video], outputs=[title,desc,tags,source,ai,rights], queue=False, api_name=False)
    refresh.click(refresh_projects, inputs=[project], outputs=[project,video,title,desc,tags,source,ai,rights], queue=False, api_name=False)
    refresh_table.click(refresh_history, outputs=[table,draft_picker], queue=False, api_name=False)
    draft_picker.change(review_draft, inputs=[draft_picker], outputs=[details,check_draft], queue=False, api_name=False)
    args = [project,video,title,desc,tags,platforms,privacy,kids,ai,rights,date_text,time_text]
    # Queue=false keeps scheduling available while creation uses its own worker.
    save.click(lambda *v: submit(False,*v), inputs=args, outputs=[status,table,draft_picker], queue=False, api_name=False)
    schedule.click(lambda *v: submit(True,*v), inputs=args, outputs=[status,table,draft_picker], queue=False, api_name=False)
    draft_approve.click(approve_existing, inputs=[draft_picker,check_draft,date_text,time_text],
                        outputs=[status,table,draft_picker,details,check_draft], queue=False, api_name=False)
    return service


def _tab_label(node):
    if isinstance(node, ast.With):
        for item in node.items:
            call = item.context_expr
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in ("Tab","TabItem"):
                label = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg=="label"),None)
                if isinstance(label, ast.Constant) and isinstance(label.value,str):
                    return label.value
    return ""


def patch_interface(source):
    if MARKER in source:
        return source
    matches = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node,ast.With):
            continue
        tabs = [child for child in node.body if _tab_label(child)]
        if any("Tạo Shorts" in _tab_label(t) for t in tabs) and any("Lịch sử đăng" in _tab_label(t) for t in tabs):
            matches.append(tabs)
    if len(matches) != 1:
        raise ValueError("Không nhận diện duy nhất nhóm tab Tạo Shorts / Lịch sử đăng. Giữ nguyên mã nguồn.")
    anchor = matches[0][-1]
    addition = '''
# V500_CLOUD_TAB
with gr.Tab("📅 Đặt lịch đăng"):
    from studio_cloud_gradio import build_cloud_tab
    build_cloud_tab(self.root)
'''
    lines = source.splitlines(keepends=True)
    lines[anchor.end_lineno:anchor.end_lineno] = ["\n"+textwrap.indent(addition.strip()+"\n"," "*anchor.col_offset)+"\n"]
    patched = "".join(lines)
    compile(patched, "studio_custom_interface.py","exec")
    return patched


def _atomic(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".v500-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        Path(name).unlink(missing_ok=True)


def install(root, accounts):
    """Verify local dependencies and queue, then patch with rollback and backup."""
    from studio_processing_queue import patch_controller, patch_interface as patch_fifo_interface
    root = Path(root).resolve()
    src = root/"src"
    accounts = _accounts(accounts)
    # Read only: malformed/missing state stops installation before source changes.
    status = StudioCloudBridge(root, accounts).status()
    CloudApproval(root).list_jobs()
    start = root/"launcher/start.py"
    compile(start.read_text(encoding="utf-8"),str(start),"exec")
    controller, interface = src/"studio_custom.py", src/"studio_custom_interface.py"
    original_c = controller.read_text(encoding="utf-8")
    original_i = interface.read_text(encoding="utf-8")
    next_c = patch_controller(original_c)
    next_i = patch_interface(patch_fifo_interface(original_i))
    compile(next_c,str(controller),"exec")
    compile(next_i,str(interface),"exec")
    # The user's old launcher is deliberately unchanged.
    config = root/CONFIG
    updates = {controller:next_c.encode(),interface:next_i.encode(),
               config:json.dumps(accounts,ensure_ascii=False,indent=2).encode()}
    changes = {p:data for p,data in updates.items() if not p.is_file() or p.read_bytes()!=data}
    if changes:
        backup = root/"backups"/("V500_FINAL_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        backup.mkdir(parents=True)
        originals = {}
        for p in changes:
            originals[p] = p.read_bytes() if p.is_file() else None
            if p.is_file():
                dest = backup/p.relative_to(root)
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(p,dest)
        try:
            for p,data in changes.items():
                _atomic(p,data)
        except Exception:
            for p,raw in originals.items():
                if raw is None:
                    p.unlink(missing_ok=True)
                else:
                    _atomic(p,raw)
            raise
        print("BACKUP:",backup)
    else:
        print("V5.0: Đã cài, không thay đổi mã nguồn.")
    print("FIFO + CLOUD TAB: READY | EXISTING CLOUD JOBS:",status["queue_jobs"])
    print("OLD LAUNCHER: RETAINED | UPLOAD REQUESTS: 0")
    return status
