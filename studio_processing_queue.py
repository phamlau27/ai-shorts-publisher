"""FIFO creation queue for AI Shorts Studio's existing persistent progress worker."""
import ast
import copy
import inspect
import re
import shutil
import textwrap
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

VERSION = "1.0"
MARKER = "V491_PROCESSING_QUEUE"
_INIT_LOCK = threading.Lock()


class ProcessingQueue:
    def __init__(self, owner):
        self.owner = owner
        self.lock = threading.RLock()
        self.pending = deque()
        self.history = deque(maxlen=20)
        self.active = None
        self.worker = None
        self.number = 0

    def busy(self):
        with self.owner.progress_lock:
            return self.owner.progress_running or self.owner.simple_lock.locked()

    def submit(self, *args):
        # Existing form is URL, rights, then the per-video controls.
        try:
            inspect.signature(self.owner.create_custom).bind(*args)
            if len(args) < 2 or not isinstance(args[0], str) or not args[0].strip():
                raise ValueError("Nhập link video.")
            if args[1] is not True:
                raise ValueError("Cần xác nhận quyền sử dụng video.")
            args = copy.deepcopy(args)
        except (TypeError, ValueError) as e:
            return "Chưa thêm: " + str(e)
        with self.lock:
            if len(self.pending) >= 30:
                return "Hàng đợi đã đầy (30 việc)."
            self.number += 1
            item = {"id": self.number, "args": args, "status": "Đang chờ"}
            self.pending.append(item)
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._run, name="studio-fifo", daemon=True)
                self.worker.start()
            return f"Đã nhận việc #{item['id']}. Sẽ chạy theo thứ tự."

    def _run(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.worker = None
                    return
                item = self.pending.popleft()
                self.active = item
                item["status"] = "Chờ Studio rảnh"
            try:
                while self.busy():
                    time.sleep(0.25)
                with self.owner.progress_lock:
                    revision = self.owner.progress_revision
                with self.lock:
                    item["status"] = "Đang xử lý"
                self.owner._start_persistent_creation_now(*item["args"])
                # Existing worker is asynchronous; never start the next item
                # until both the persistent progress flag and pipeline lock clear.
                while self.busy():
                    time.sleep(0.25)
                with self.owner.progress_lock:
                    changed = self.owner.progress_revision != revision
                    frame = str(self.owner.progress_html or "")
                    project = self.owner.progress_project
                if not changed:
                    item["status"] = "Không khởi chạy — kiểm tra Studio"
                elif any(word in frame.casefold() for word in ("thất bại", "lỗi:", "error:", "đã hủy", "đã huỷ", "đã dừng")):
                    item["status"] = "Lỗi hoặc đã dừng — xem tiến độ"
                elif project:
                    item["status"] = "Đã trả kết quả: " + str(project)
                else:
                    item["status"] = "Đã kết thúc — kiểm tra kết quả"
            except Exception as exc:
                item["status"] = "Lỗi: " + type(exc).__name__
            finally:
                with self.lock:
                    self.history.append(item)
                    self.active = None

    def clear_waiting(self):
        with self.lock:
            count = len(self.pending)
            while self.pending:
                item = self.pending.popleft()
                item["status"] = "Đã hủy chờ"
                self.history.append(item)
            return f"Đã bỏ {count} việc đang chờ. Việc hiện tại không bị dừng."

    def snapshot(self):
        with self.lock:
            lines = [f"Đang xử lý: {int(self.active is not None)} | Đang chờ: {len(self.pending)}"]
            if self.active:
                item = self.active
                lines.append(f"#{item['id']} | {item['status']} | {item['args'][0]}")
            for item in self.pending:
                lines.append(f"#{item['id']} | Đang chờ | {item['args'][0]}")
            if self.history:
                lines.append("\nGẦN ĐÂY:")
                for item in reversed(self.history):
                    lines.append(f"#{item['id']} | {item['status']} | {item['args'][0]}")
            return "\n".join(lines)


def get_queue(owner):
    with _INIT_LOCK:
        if not hasattr(owner, "_processing_fifo"):
            owner._processing_fifo = ProcessingQueue(owner)
        return owner._processing_fifo


def patch_controller(source):
    if MARKER in source:
        return source
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CustomStudio")
    methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
    for name in ("start_persistent_creation", "persistent_snapshot", "create_custom"):
        if name not in methods:
            raise ValueError(f"Không tìm thấy CustomStudio.{name}")
    node = methods["start_persistent_creation"]
    lines = source.splitlines(keepends=True)
    original = lines[node.lineno-1]
    assert re.search(r"\bdef start_persistent_creation\(", original)
    lines[node.lineno-1] = original.replace("def start_persistent_creation(", "def _start_persistent_creation_now(", 1)
    methods_code = '''
# V491_PROCESSING_QUEUE
def start_persistent_creation(self, *args):
    from studio_processing_queue import get_queue
    return get_queue(self).submit(*args)

def processing_queue_snapshot(self):
    from studio_processing_queue import get_queue
    return get_queue(self).snapshot()

def processing_queue_clear(self):
    from studio_processing_queue import get_queue
    return get_queue(self).clear_waiting()
'''
    lines[cls.end_lineno:cls.end_lineno] = ["\n" + textwrap.indent(methods_code.strip()+"\n", " " * node.col_offset)+"\n"]
    result = "".join(lines)
    compile(result, "studio_custom.py", "exec")
    return result


def patch_interface(source):
    if MARKER in source:
        return source
    tree = ast.parse(source)
    candidates = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Expr) or not isinstance(n.value, ast.Call):
            continue
        call = n.value
        if (isinstance(call.func, ast.Attribute) and call.func.attr == "click"
            and isinstance(call.func.value, ast.Name) and call.func.value.id == "create"
            and call.args and ast.unparse(call.args[0]) == "self.start_persistent_creation"):
            candidates.append(n)
    if len(candidates) != 1:
        raise ValueError("Không tìm thấy đúng nút tạo video hiện tại; không vá.")
    node = candidates[0]
    kw = {k.arg:k.value for k in node.value.keywords}
    inputs = kw.get("inputs")
    if not isinstance(inputs, (ast.List, ast.Tuple)) or len(inputs.elts) < 2:
        raise ValueError("Không nhận diện được toàn bộ thông số form.")
    values = ast.unparse(inputs)
    if ast.unparse(inputs.elts[0]) != "url" or ast.unparse(inputs.elts[1]) != "rights":
        raise ValueError("Thứ tự link/quyền không khớp; không vá.")
    addition = f'''
# V491_PROCESSING_QUEUE
with gr.Accordion("Hàng đợi xử lý video", open=True):
    queue_submit_btn = gr.Button("Thêm vào hàng đợi", variant="secondary")
    queue_notice = gr.Textbox(label="Thông báo", interactive=False)
    queue_waiting = gr.Textbox(label="Hàng đợi và kết quả gần đây", lines=8, interactive=False)
    queue_clear_btn = gr.Button("Hủy các việc đang chờ")
    queue_timer = gr.Timer(1)
queue_submit_btn.click(
    self.start_persistent_creation, inputs={values}, outputs=queue_notice,
    queue=False, api_name=False
)
queue_clear_btn.click(
    self.processing_queue_clear, outputs=queue_notice,
    queue=False, api_name=False
)
queue_timer.tick(
    self.processing_queue_snapshot, outputs=queue_waiting,
    queue=False, api_name=False
)
'''
    lines = source.splitlines(keepends=True)
    lines[node.end_lineno:node.end_lineno] = ["\n" + textwrap.indent(addition.strip()+"\n", " "*node.col_offset) + "\n"]
    result = "".join(lines)
    compile(result, "studio_custom_interface.py", "exec")
    return result


def install(root):
    """Patch both source files atomically per file; rollback on any write failure."""
    src = Path(root) / "src"
    paths = [src/"studio_custom.py", src/"studio_custom_interface.py"]
    original = [p.read_text(encoding="utf-8") for p in paths]
    # Both transformations and syntax checks complete before modifying any source.
    updated = [patch_controller(original[0]), patch_interface(original[1])]
    for p, content in zip(paths, updated):
        compile(content, str(p), "exec")
    if updated == original:
        print("PROCESSING QUEUE: ALREADY INSTALLED")
        return
    backup = Path(root)/"backups"/("V491_PROCESSING_QUEUE_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    backup.mkdir(parents=True)
    for p in paths:
        shutil.copy2(p, backup/p.name)
    try:
        for p, content in zip(paths, updated):
            temp = p.with_suffix(".queue.tmp")
            temp.write_text(content, encoding="utf-8")
            temp.replace(p)
    except Exception:
        for p in paths:
            shutil.copy2(backup/p.name, p)
        raise
    print("BACKUP:", backup)
    print("CONTROLLER: PASS | INTERFACE: PASS")
    print("PROCESSING QUEUE: INSTALLED | FIFO | ONE ACTIVE VIDEO")
