import datetime
import json
import tempfile
import unittest
from pathlib import Path
from studio_cloud_gradio import CloudTab, install, patch_interface, parse_schedule, VN
from cloud_approval import is_approved

SAMPLE_CONTROLLER = """class CustomStudio:
    def create_custom(self, url, rights, fps): pass
    def start_persistent_creation(self, *args): pass
    def persistent_snapshot(self, seen): pass
"""
SAMPLE_INTERFACE = """class CustomInterface:
    def build_simple(self):
        with gr.Blocks() as app:
            with gr.Tabs():
                with gr.Tab("✨ Tạo Shorts"):
                    create.click(self.start_persistent_creation, inputs=[url, rights, fps], outputs=create_status)
                with gr.Tab("📋 Lịch sử đăng"):
                    pass
        return app
"""
class CloudTabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root/"output/demo/batch_v2/clip_001.mp4"
        self.video.parent.mkdir(parents=True)
        self.video.write_bytes(b"mock")
        self.project = self.root/"projects/demo"
        self.project.mkdir(parents=True)
        (self.project/"content_manager.json").write_text(json.dumps({"clips":{"clip_001":{"title":"Test title","description":"Test description","hashtags":["#Shorts"],"video":str(self.video)}}}))
        cloud=self.root/"cloud_publisher"
        cloud.mkdir()
        self.queue=cloud/"queue.json"
        self.state=cloud/"publisher_state.json"
        self.queue.write_text('{"schema_version":1,"jobs":[]}')
        self.state.write_text('{"schema_version":1,"records":{}}')
        self.accounts={"youtube":"UC-test","facebook":"123"}
        self.tab=CloudTab(self.root,self.accounts)
        t=datetime.datetime.now(VN)+datetime.timedelta(hours=1)
        self.date,self.time=t.strftime("%Y-%m-%d"),t.strftime("%H:%M")
    def create(self,approve=False,ai="yes",rights=True):
        return self.tab.create("demo",str(self.video),"Test title","Test description","#Shorts",
          ["youtube","facebook"],"public","no",ai,rights,self.date,self.time,approve=approve)
    def test_project_and_metadata(self):
        self.assertEqual(self.tab.video_choices("demo"),[("batch_v2/clip_001.mp4",str(self.video))])
        self.assertEqual(self.tab.load("demo",str(self.video))[:3],("Test title","Test description","#Shorts"))
        with self.assertRaises(ValueError): self.tab.require_video("different",str(self.video))
    def test_explicit_draft_approval(self):
        self.create()
        jobs=self.tab.approval.list_jobs()
        self.assertEqual(len(jobs),2)
        self.assertTrue(all(j["approved"] is False for j in jobs))
        target=self.tab.draft_choices()[0][1]
        with self.assertRaises(ValueError):self.tab.approve_draft(target,False,self.date,self.time)
        self.tab.approve_draft(target,True,self.date,self.time)
        self.assertEqual(len(self.tab.draft_choices()),1)
    def test_schedule_and_dedup(self):
        before=self.state.read_bytes()
        self.assertIn("Đã đặt lịch 2",self.create(approve=True))
        jobs=json.loads(self.queue.read_text())["jobs"]
        self.assertTrue(all(is_approved(j) for j in jobs))
        self.assertEqual(self.state.read_bytes(),before)
        with self.assertRaises(ValueError):self.create(approve=True)
        self.assertEqual(len(self.tab.table()),2)
    def test_missing_declarations(self):
        with self.assertRaises(ValueError):self.create(ai=None)
        with self.assertRaises(ValueError):self.create(rights=False)
        self.assertEqual(self.tab.table(),[])
    def test_past(self):
        with self.assertRaises(ValueError):parse_schedule("2000-01-01","12:00")
    def test_installer(self):
        (self.root/"src").mkdir()
        (self.root/"launcher").mkdir()
        (self.root/"launcher/start.py").write_text("pass\n")
        c=self.root/"src/studio_custom.py";i=self.root/"src/studio_custom_interface.py"
        c.write_text(SAMPLE_CONTROLLER);i.write_text(SAMPLE_INTERFACE)
        before_queue=self.queue.read_bytes();before_state=self.state.read_bytes()
        install(self.root,self.accounts)
        self.assertIn("V491_PROCESSING_QUEUE",c.read_text())
        self.assertIn("V500_CLOUD_TAB",i.read_text())
        self.assertIn("with gr.Tab(\"📅 Đặt lịch đăng\")",i.read_text())
        self.assertEqual(len(list((self.root/"backups").glob("V500_FINAL_*"))),1)
        saved=i.read_bytes()
        install(self.root,self.accounts)
        self.assertEqual(saved,i.read_bytes())
        self.assertEqual(len(list((self.root/"backups").glob("V500_FINAL_*"))),1)
        self.assertEqual(before_queue,self.queue.read_bytes());self.assertEqual(before_state,self.state.read_bytes())
    def test_unsupported_interface(self):
        with self.assertRaises(ValueError):patch_interface("pass\n")
