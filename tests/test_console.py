"""Local console tests. The fake SDK never opens a robot connection."""
import json
import threading
import unittest
from contextlib import nullcontext
from functools import partial
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from armischestra.console import Console, Job
from armischestra.dobot import Device, Dobot, MotionControl
from armischestra.editor import EditorHandler, EditorServer, serve
from armischestra.initialization import CardPose, opening_layout
from armischestra.project import EXAMPLES, parse_project
from armischestra.show import load_json
from test_dobot import configuration

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None


def measured():
    return [{"board_mm": q, "arm_mm": [100-q[1], 25+q[0]]}
            for q in [[0,0],[380,0],[0,296],[380,296]]]


def mock_sdk():
    sdk = Mock()
    dash, move = sdk.DobotApiDashboard.return_value, sdk.DobotApiMove.return_value
    pose = [50,75,20,30]
    dash.GetPose.side_effect = lambda: "0,{" + ",".join(map(str, pose)) + "},GetPose();"
    dash.RobotMode.return_value = "0,{5},RobotMode();"
    for cmd in ("User","Tool","ResetRobot","ToolDOExecute","DOExecute"):
        getattr(dash,cmd).return_value = "0,{},"+cmd+"();"
    dash.InverseSolution.return_value = "0,{0,0,0,0},InverseSolution();"
    move.Sync.return_value = "0,{},Sync();"

    def movl(x,y,z,r,speed):
        pose[:] = x,y,z,r
        return "0,{},MovL();"
    move.MovL.side_effect = movl
    return sdk, dash, move


class OperatorTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.console = Console(directory.name)
        self.addCleanup(self.console.close)
        self.raw = load_json(EXAMPLES/"schrade-lab.armischestra.json")
        self.project = parse_project(self.raw)
        self.cfg = dict(device=configuration(), hardware={
            "auto_xy":{"tag_height_at_low_mm":10,"sample_span_mm":15},
            "arm":{"high_z_mm":20,"low_z_mm":0,"grip_seconds":0,"release_seconds":0,
                   "blow_seconds":.04,"stack_card_thickness_mm":.5,"pairs":measured()},
        })
        self.console._write(self.cfg)
        self.sdk,self.dashboard,self.move = mock_sdk()
        sdk = patch("armischestra.dobot.load_sdk", return_value=self.sdk)
        self.sdk_load = sdk.start()
        self.addCleanup(sdk.stop)
        self.console.lens = self.console.folder/"lens.local.json"
        self.console.lens.write_text(json.dumps(dict(size_px=[640,480],
            matrix=[[300,0,320],[0,300,240],[0,0,1]],distortion=[0]*5)),encoding="utf8")

    def command(self,action):
        return dict(action=action, project=self.raw, revision=self.console.settings()["revision"],
                    last=self.console.sequence, confirmed=action)

    def execute(self,action):
        self.console.start(self.command(action))
        self.console.thread.join(8)
        result = self.console.snapshot()
        self.assertEqual(result["state"],"done",result.get("error"))
        return result

    def test_probe_does_not_prepare_or_move(self):
        result = self.execute("status")
        self.assertEqual(result["mode"],"5")
        self.assertEqual(result["pose"],(50,75,20,30))
        self.dashboard.Tool.assert_not_called()
        self.dashboard.User.assert_not_called()
        self.sdk.DobotApiMove.assert_not_called()

    def test_preflight_never_autocalibrates_and_blocks_incomplete_setup(self):
        self.cfg["hardware"]["arm"].pop("pairs")
        self.console._write(self.cfg)
        for action in ("arrange","preflight","perform","full"):
            with self.assertRaisesRegex(ValueError,"实测"):
                self.console.start(self.command(action))
        self.sdk_load.assert_not_called()
        self.cfg["hardware"]["arm"]["pairs"]=measured()
        self.console._write(self.cfg)
        self.execute("preflight")
        self.assertTrue(self.dashboard.InverseSolution.called)
        self.move.MovL.assert_not_called()
        self.dashboard.DOExecute.assert_not_called()
        self.dashboard.ToolDOExecute.assert_not_called()

    def test_confirmation_old_revision_duplicate_and_unknown_operation(self):
        with self.assertRaisesRegex(ValueError,"核对"):
            self.console.start(dict(self.command("perform"),confirmed=None))
        with self.assertRaisesRegex(ValueError,"未知"):
            self.console.start(self.command("enable"))
        with self.assertRaisesRegex(ValueError,"配置"):
            self.console.start(dict(self.command("perform"),revision="old"))
        old = self.command("perform")
        self.execute("status")
        with self.assertRaisesRegex(ValueError,"任务已更新"):
            self.console.start(old)
        self.move.MovL.assert_not_called()

    def test_reject_reuse_of_mapping_under_different_tool(self):
        payload=self.console.settings()
        payload["config"]["device"]["tool_index"]=1
        with self.assertRaisesRegex(ValueError,"旧映射"):
            self.console.save(payload)
        payload["config"]["hardware"]["arm"]["pairs"]=[]
        self.assertEqual(self.console.save(payload)["config"]["device"]["tool_index"],1)

    def test_fixed_show_and_reset_with_feedback(self):
        with patch.object(Job,"wait",lambda job,secs:job.check()):
            result = self.execute("perform")
        self.assertEqual(result["progress"],[61,61])
        self.assertEqual(result["phase"],"自动归位")
        self.assertEqual(result["pump"],"release")
        self.assertEqual(result["cup"],[330,190])
        self.assertEqual(result["predicted"][10],[130,188])
        self.assertGreater(len(result["logs"]),10)

    def test_low_start_stops_before_real_move(self):
        self.dashboard.GetPose.return_value="0,{50,75,0,30},GetPose();"
        self.dashboard.GetPose.side_effect=None
        self.console.start(self.command("perform"))
        self.console.thread.join(3)
        self.assertIn("设定高位",self.console.snapshot()["error"])
        self.move.MovL.assert_not_called()
        self.dashboard.ToolDOExecute.assert_not_called()

    @unittest.skipUnless(cv2,"requires OpenCV")
    def test_only_explicit_registration_saves_then_arrangement_uses_fresh_poses(self):
        with patch("armischestra.registration.register_xy",return_value=measured()) as register:
            self.execute("register")
            register.assert_called_once()
        self.assertEqual(self.console.config()["board_mm"],[380,296])
        self.move.MovL.assert_not_called()
        opening=opening_layout(self.project.stage)
        tilted=dict(opening)
        tilted["龙血一"]=CardPose(opening["龙血一"].pickup,-90)
        with (patch("armischestra.registration.StageView.layout",side_effect=[tilted,opening]) as layout,
              patch.object(Job,"wait",lambda job,secs:job.check())):
            result=self.execute("arrange")
        self.assertEqual(layout.call_count,2)
        self.assertEqual(result["cards"][10]["angle"],0)
        self.assertNotIn("predicted",result)
        self.assertTrue(any(c.args[3]==120 for c in self.move.MovL.call_args_list))

    @unittest.skipUnless(cv2,"requires OpenCV")
    def test_preview_stop_and_frame_identity(self):
        frame=np.zeros((480,640,3),np.uint8)
        started=threading.Event()
        def read():
            if self.console.job.image is not None:
                started.set()
            return frame
        with patch("armischestra.console.frame_stream",return_value=nullcontext(read)):
            self.console.start(self.command("preview"))
            self.assertTrue(started.wait(2))
            self.console.stop(1)
            self.console.thread.join(2)
        result=self.console.snapshot()
        self.assertEqual(result["state"],"cancelled")
        self.assertEqual(result["image"]["size"],(640,480))
        self.assertNotIn("image",self.console.snapshot("1-"+str(result["image_id"])))
        self.sdk_load.assert_not_called()

    def test_stop_during_move_prevents_all_following_motion(self):
        entered, stopped = threading.Event(), threading.Event()
        def sync():
            if self.move.MovL.called:
                entered.set()
                stopped.wait(3)
            return "0,{},Sync();"
        self.move.Sync.side_effect=sync
        def reset():
            stopped.set()
            return "0,{},ResetRobot();"
        self.dashboard.ResetRobot.side_effect=reset
        self.console.start(self.command("perform"))
        self.assertTrue(entered.wait(3))
        self.assertEqual(self.console.snapshot(resume=True)["project"],self.raw)
        self.assertNotIn("project",self.console.snapshot())
        with self.assertRaisesRegex(ValueError,"正在执行"):
            self.console.start(self.command("status"))
        with self.assertRaisesRegex(ValueError,"任务编号"):
            self.console.stop(0)
        self.console.stop(1)
        self.console.thread.join(3)
        self.assertEqual(self.console.snapshot()["state"],"cancelled")
        self.assertNotIn("project",self.console.snapshot(resume=True))
        self.dashboard.ResetRobot.assert_called_once()
        self.move.MovL.assert_called_once()
        self.dashboard.ToolDOExecute.assert_not_called()

    def test_cancellation_still_permits_ending_blow(self):
        control=MotionControl()
        robot=Dobot(self.dashboard,self.move,Device.parse(configuration()),control)
        robot.set_pump("blow")
        control.cancel()
        robot.set_pump("release")
        self.dashboard.DOExecute.assert_called_with(3,0)
        with self.assertRaises(InterruptedError):
            robot.set_pump("suck")

    def test_local_http_origin_and_methods(self):
        httpd=EditorServer(("127.0.0.1",0),partial(EditorHandler,directory="editor"))
        httpd.console=self.console
        thread=threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            headers={"Content-Type":"application/json","X-Armischestra":"console"}
            def req(method,path):
                conn=HTTPConnection("127.0.0.1",httpd.server_port)
                try:
                    conn.request(method,"/api/console/"+path,"{}",headers)
                    response=conn.getresponse()
                    response.read()
                    return response.status
                finally:
                    conn.close()
            self.assertEqual(req("GET","settings"),200)
            with (patch("webbrowser.open") as browser,
                  patch.object(EditorServer,"serve_forever",side_effect=AssertionError("重复启动服务"))):
                serve(httpd.server_port, open_control=True)
                browser.assert_called_once_with(f"http://127.0.0.1:{httpd.server_port}/#control")
            self.assertEqual(req("GET","start"),400)
            self.assertEqual(req("POST","start"),403)
            headers["Origin"]="http://127.0.0.1:"+str(httpd.server_port)
            self.assertEqual(req("POST","start"),400)
            self.sdk_load.assert_not_called()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()
