"""Colab scheduling panel; reads the Studio's existing project metadata."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re
from studio_cloud_bridge import StudioCloudBridge
from cloud_approval import CloudApproval

VERSION = "0.5.0"
VN = timezone(timedelta(hours=7))


def projects(root):
    output = Path(root) / "output"
    result = {}
    if not output.is_dir():
        return result
    for folder in sorted(output.iterdir()):
        if not folder.is_dir() or folder.name.startswith(("_", ".")) or folder.name == "cpu_benchmark":
            continue
        clips = sorted(p for p in folder.rglob("*.mp4") if p.is_file() and
                       p.resolve().is_relative_to(folder.resolve()) and
                       not any(part.startswith(("_", ".")) for part in p.relative_to(folder).parts))
        if clips:
            result[folder.name] = clips
    return result


def _read(path):
    if not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _clip(data, cid):
    items = data.get("clips", data)
    if isinstance(items, dict):
        item = items.get(cid, {})
    elif isinstance(items, list):
        item = next((x for x in items if isinstance(x, dict) and x.get("clip_id") == cid), {})
    else:
        item = {}
    return item if isinstance(item, dict) else {}


def _tags(value):
    if isinstance(value, str):
        value = re.split(r"[\s,]+", value)
    if not isinstance(value, (list, tuple)):
        return []
    result = []
    for v in value:
        if isinstance(v, str):
            t = "#" + v.strip().lstrip("#")
            if re.fullmatch(r"#[\w-]{1,80}", t) and t.casefold() not in {x.casefold() for x in result}:
                result.append(t)
    return result[:20]


def metadata(root, project, video):
    root = Path(root)
    video = Path(video)
    project_folder = root / "projects" / project
    cid = video.stem
    # Manual/current Content Manager values take precedence. Avoid applying
    # batch_v2 metadata from another render variant to an unrelated file.
    manager = _clip(_read(project_folder / "content_manager.json"), cid)
    declared_video = manager.get("video")
    if declared_video and Path(declared_video).as_posix() != video.as_posix():
        # Allow moved project roots when the relative output path is identical.
        try:
            declared = Path(declared_video)
            relative = video.relative_to(root / "output")
            if tuple(declared.parts[-len(relative.parts):]) != relative.parts:
                manager = {}
        except (ValueError, TypeError):
            manager = {}
    seo = _clip(_read(project_folder / "seo_metadata.json"), cid)
    seo = seo.get("metadata", {}) if seo.get("status") == "completed" else {}
    if not isinstance(seo, dict):
        seo = {}
    clip = _clip(_read(project_folder / "clips.json"), cid)
    title_cache = _clip(_read(project_folder / "smart_titles.json"), cid)
    export = _clip(_read(project_folder / "batch_export_v2.checkpoint.json"), cid) if video.parent.name == "batch_v2" else {}
    sources = [(manager, "Content Manager"), (seo, "SEO"), (title_cache, "Smart Titles"),
               (export, "Render"), (clip, "Clips")]
    title = description = None
    hashtags = None
    used = []
    for item, name in sources:
        before = (title, description, hashtags)
        if title is None and isinstance(item.get("title"), str) and item["title"].strip():
            title = item["title"].strip()
        if description is None:
            value = item.get("description", item.get("hook"))
            if isinstance(value, str):
                description = value
        if hashtags is None and "hashtags" in item:
            hashtags = _tags(item["hashtags"])
        if before != (title, description, hashtags):
            used.append(name)
    return {"title": title or "", "description": description or "", "hashtags": hashtags or [],
            "source": " + ".join(used) if used else "Chưa tìm thấy metadata – nhập thủ công"}


def show_panel(root, accounts):
    import ipywidgets as w
    from IPython.display import display, clear_output
    root = Path(root)
    bridge = StudioCloudBridge(root, accounts)
    approval = CloudApproval(root)
    index = projects(root)
    width = w.Layout(width="95%")
    project = w.Dropdown(description="Dự án:", options=[("Chọn dự án...", None)] + [(k, k) for k in index], layout=width)
    video = w.Dropdown(description="Video:", options=[("Chọn video...", None)], layout=width)
    title = w.Text(description="Tiêu đề:", layout=width)
    desc = w.Textarea(description="Mô tả:", layout=w.Layout(width="95%", height="100px"))
    tags = w.Text(description="Hashtag:", layout=width)
    info = w.Label()
    yt = w.Checkbox(value=True, description="YouTube Shorts", indent=False)
    fb = w.Checkbox(value=True, description="Facebook Reels", indent=False)
    privacy = w.Dropdown(description="YouTube:", options=[("Công khai", "public"), ("Riêng tư", "private"), ("Không công khai", "unlisted")], value="public")
    kids = w.Dropdown(description="Trẻ em:", options=[("Không", False), ("Có", True)], value=False)
    ai = w.Dropdown(description="Nội dung AI:", options=[("Chọn đúng nội dung...", None), ("Có", True), ("Không", False)], value=None)
    rights = w.Checkbox(value=True, description="Tôi có quyền xuất bản video đã chọn", indent=False, layout=width)
    initial = datetime.now(VN) + timedelta(minutes=20)
    day = w.DatePicker(description="Ngày:", value=initial.date())
    clock = w.Text(description="Giờ VN:", value=initial.strftime("%H:%M"), placeholder="HH:MM (UTC+7)")
    restore = w.Button(description="Khôi phục metadata", icon="undo")
    refresh = w.Button(description="Làm mới", icon="refresh")
    draft = w.Button(description="Lưu bản nháp", button_style="info")
    schedule = w.Button(description="Xác nhận đặt lịch", button_style="success")
    result = w.Output()
    history = w.Output()

    def load(_=None):
        m = metadata(root, project.value, video.value) if project.value and video.value else {"title":"", "description":"", "hashtags":[], "source":""}
        title.value, desc.value, tags.value = m["title"], m["description"], " ".join(m["hashtags"])
        info.value = "Nguồn: " + m["source"] if m["source"] else ""
        # Per-video AI declaration must reflect the actual video.
        ai.value = None

    def choose(_=None):
        options = [("Chọn video...", None)]
        if project.value:
            folder = root / "output" / project.value
            options += [(str(p.relative_to(folder)), str(p)) for p in index.get(project.value, [])]
        video.options = options
        video.value = None
        load()

    def reload(_):
        old = project.value
        index.clear()
        index.update(projects(root))
        project.options = [("Chọn dự án...", None)] + [(k,k) for k in index]
        project.value = old if old in index else None
        choose()
        show_jobs()

    def show_jobs():
        with history:
            clear_output(wait=True)
            try:
                for j in approval.list_jobs():
                    when = datetime.fromisoformat(j["scheduled_at"].replace("Z","+00:00")).astimezone(VN)
                    state = j.get("remote_state") or ("đã duyệt" if j.get("approval_valid") else j.get("status"))
                    print(f"{when:%d/%m %H:%M} | {j['platform']} | {state} | {j['title']}")
            except Exception as e:
                print("Không đọc được lịch:", e)

    def save(live):
        with result:
            clear_output(wait=True)
            draft.disabled = schedule.disabled = True
            created = []
            try:
                if not project.value or not video.value:
                    raise ValueError("Hãy chọn dự án và video.")
                if not rights.value:
                    raise ValueError("Bạn phải thực sự có quyền đăng video.")
                if ai.value is None:
                    raise ValueError("Chọn khai báo AI đúng với video.")
                if not day.value or not re.fullmatch(r"[0-2]\d:[0-5]\d", clock.value.strip()):
                    raise ValueError("Nhập ngày và giờ HH:MM hợp lệ.")
                when = datetime.combine(day.value, datetime.strptime(clock.value.strip(), "%H:%M").time(), tzinfo=VN)
                if when < datetime.now(VN) + timedelta(minutes=6):
                    raise ValueError("Chọn giờ ít nhất 6 phút trong tương lai.")
                platforms = [p for p, field in [("youtube", yt), ("facebook", fb)] if field.value]
                if not title.value.strip():
                    raise ValueError("Chưa có tiêu đề. Hãy nhập tiêu đề.")
                created = bridge.stage_draft(video.value, platforms, title.value, desc.value, when.isoformat(),
                    made_for_kids=kids.value, made_with_ai=ai.value, rights_confirmed=rights.value,
                    privacy=privacy.value, hashtags=_tags(tags.value))
                if live:
                    for j in created:
                        approval.change(j["job_id"], "approve", confirmation="APPROVE", scheduled_at=when.isoformat())
                print(f"{'Đã đặt lịch' if live else 'Đã lưu nháp'}: {len(created)} job | {when:%d/%m/%Y %H:%M} giờ VN")
                print("Không upload trực tiếp từ Colab; GitHub xử lý job đã duyệt khi lịch tự động được bật.")
            except Exception as e:
                print("Chưa hoàn tất:", e)
                if created:
                    print("Đã tạo nháp; kiểm tra danh sách lịch trước khi thử lại.")
            finally:
                draft.disabled = schedule.disabled = False
                show_jobs()

    project.observe(choose, names="value")
    video.observe(load, names="value")
    restore.on_click(load)
    refresh.on_click(reload)
    draft.on_click(lambda _: save(False))
    schedule.on_click(lambda _: save(True))
    display(w.VBox([w.HTML("<h3>AI Shorts Studio — Cloud Publisher</h3>"), project, video, info, title, desc, tags, restore,
        w.HBox([yt, fb]), privacy, kids, ai, rights, w.HTML("Chỉ xác nhận nếu bạn thực sự có quyền đăng. Khai báo AI và trẻ em đúng nội dung."),
        w.HBox([day, clock]), w.HBox([draft, schedule, refresh]), result,
        w.HTML("<h4>Lịch Cloud hiện có</h4>"), history]))
    show_jobs()
    return {"version": VERSION, "projects": len(index), "videos": sum(map(len,index.values()))}
