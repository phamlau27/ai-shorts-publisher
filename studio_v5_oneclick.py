"""Idempotent V5 startup for an existing, mounted AI Shorts Studio Drive."""
from pathlib import Path
from datetime import datetime
import hashlib
import importlib
import shutil
import socket
import sys

RELEASE = "f1879f616838f86f9483a0cd601edb0ec168aaff"
FILES = {
    "studio_cloud_gradio.py": "3bd1105d38393723f45f586dc0a20fd276e8edb430bfbac6b65eb9d3881dc220",
    "studio_cloud_panel.py": "4a67e5a510bb627b1abf2f92087ae5cb75670b6bce368954dad0132943b7ff0d",
    "studio_cloud_bridge.py": "ac81a62ff949581f81e379acb1181adb6e676269290794248636ca68a96e28b7",
    "cloud_approval.py": "784112554b42ab9210ba51ef1ee79a93ec04e1532beb83ee0f2110bf71909582",
    "studio_processing_queue.py": "fe74d4d01f2184d0b292f898c6a8aa1b37bcb6ec4b3ad5d800b2da48d85f4afd",
}
ACCOUNTS_CONFIG = "config/cloud_ui_accounts.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(root, accounts):
    from urllib.request import urlopen
    root = Path(root)
    src = root/"src"
    if not (root/"launcher/start.py").is_file() or not src.is_dir():
        raise RuntimeError("Không tìm thấy Studio/launcher gốc trên Drive.")
    download = {}
    # Download all missing or different release files and validate before writing.
    for name, expected in FILES.items():
        path=src/name
        if path.is_file() and digest(path.read_bytes()) == expected:
            continue
        url=f"https://raw.githubusercontent.com/phamlau27/ai-shorts-publisher/{RELEASE}/{name}"
        with urlopen(url, timeout=60) as response:
            data = response.read()
        if digest(data)!=expected:
            raise RuntimeError("Checksum không đúng: "+name)
        compile(data,str(path),"exec")
        download[name]=data
    backup=None
    if download:
        backup=root/"backups"/("V500_RELEASE_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        backup.mkdir(parents=True)
        for name,data in download.items():
            path=src/name
            if path.is_file():
                shutil.copy2(path,backup/name)
            staging=path.with_suffix(".v500.tmp")
            staging.write_bytes(data)
            staging.replace(path)
        print("MODULE BACKUP:",backup)
    sys.path.insert(0,str(src))
    importlib.invalidate_caches()
    # Safe because main checks no UI pipeline is running.
    for name in FILES:
        sys.modules.pop(Path(name).stem,None)
    import studio_cloud_gradio
    return studio_cloud_gradio.install(root,accounts)


def _port_ready():
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1",7860))==0


def main(root,accounts):
    from IPython import get_ipython
    shell=get_ipython()
    if shell is None:
        raise RuntimeError("Hãy chạy trong Google Colab.")
    ns=shell.user_ns
    ui=ns.get("CUSTOM_UI")
    if ui is not None:
        q=getattr(ui,"_processing_fifo",None)
        lock=getattr(ui,"simple_lock",None)
        if getattr(ui,"progress_running",False) or (lock is not None and lock.locked()) or (q is not None and (q.active or q.pending)):
            raise RuntimeError("Studio đang xử lý video hoặc còn hàng đợi. Không khởi động lại.")
        tasks=getattr(getattr(ui,"auto_publish",None),"tasks",None)
        if getattr(tasks,"unfinished_tasks",0):
            raise RuntimeError("Đang còn việc đăng từ Studio cũ. Không khởi động lại.")
    if _port_ready():
        # Re-open an already running V5; never stop a server that may have work.
        if ui is not None and hasattr(ui,"_start_persistent_creation_now") and "📅 Đặt lịch đăng" in getattr(getattr(ui.build_simple,"__code__",None),"co_consts",()):
            from google.colab import output
            print("V5.0 đang chạy. Mở lại giao diện.")
            output.serve_kernel_port_as_window(7860)
            return
        raise RuntimeError("Studio cũ đang mở. Hãy khởi động lại phiên Colab khi rảnh rồi chạy cùng cell này.")
    prepare(root,accounts)
    # Reload the patched source on a fresh or otherwise idle runtime.
    sys.modules.pop("studio_custom_interface",None)
    sys.modules.pop("studio_custom",None)
    print("AI SHORTS STUDIO V5.0 — START")
    print("NO NEW PUBLISH REQUESTS DURING STARTUP FROM V5 ADD-ON")
    shell.run_line_magic("run",str(Path(root)/"launcher/start.py"))
