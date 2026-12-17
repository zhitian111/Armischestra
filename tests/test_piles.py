import math
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from armischestra.dobot import run_dobot
from armischestra.hardware import build_camera
from armischestra.initialization import CardPose, opening_layout
from armischestra.motion import Point
from armischestra.piles import Piles
from armischestra.show import Actor, Show, Stage
from test_dobot import configuration

try:
    import cv2
    import numpy as np
    from armischestra.registration import board_points
except ImportError:
    cv2 = None


class PileTest(unittest.TestCase):
    def setUp(self):
        self.stage = Stage(220, 160, 20, Point(185, 120), 2, {
            name: Actor(Point(60*i, 35), i, Point(2, -2), size=Point(30, 25),
                        marker_offset=Point(-2, 2))
            for i, name in enumerate(["甲", "乙", "丙"], 1)})
        unit = [[0,0], [1,0], [1,1], [0,1]]
        self.calibration = {"camera": {"corners_px": unit, "corners_mm": unit}, "arm": {
            "pairs": [{"board_mm": xy, "arm_mm": xy} for xy in unit[:3]],
            "high_z_mm": 20, "low_z_mm": 0, "grip_seconds": 0, "stack_card_thickness_mm": .5,
            "release_seconds": 0, "blow_seconds": 0,
        }}
        self.zone = {"bounds_mm": [[65, 75], [145, 145]], "count": 3}

    def piles(self, **kwargs):
        return Piles(self.stage, self.calibration["arm"], [dict(self.zone, **kwargs)])

    def test_cannot_pick_an_ambiguous_stack_or_use_an_incorrect_count(self):
        tags = {1: [(94,116), (106,116), (106,104), (94,104)],
                2: [(108,116), (120,116), (120,104), (108,104)]}
        camera = build_camera(self.stage, self.calibration, lambda: tags,
                              read_elevated=lambda i, height: {i: tags[i]})
        with self.assertRaisesRegex(ValueError, "无法唯一"):
            self.piles().observe(camera)
        with self.assertRaisesRegex(ValueError, "看不到顶层"):
            self.piles(top_to_bottom=[3, 2, 1]).observe(camera)
        with self.assertRaisesRegex(ValueError, "张数不符"):
            self.piles(top_to_bottom=[1, 2], count=2).observe(camera)
        visible = self.piles(top_to_bottom=[1, 2, 3]).observe(camera)
        self.assertEqual(set(visible), {"甲"})
        self.assertEqual(visible["甲"].pickup, Point(102, 108))
        tags[2] = [(154,41), (166,41), (166,29), (154,29)]
        with self.assertRaisesRegex(ValueError, "顺序不符"):
            self.piles(top_to_bottom=[1, 2], count=2).observe(camera)
        self.calibration["arm"]["high_z_mm"] = 1.5
        with self.assertRaisesRegex(ValueError, "高位"):
            self.piles()

    def test_buffer_when_the_hidden_pile_blocks_the_top_cards_own_slot(self):
        piles = self.piles(bounds_mm=[[20, 5], [100, 75]])
        initial = {"甲": CardPose(Point(60, 35), 90)}
        step = piles.next_step(initial)
        self.assertEqual(step.pick_layers, 2)
        self.assertNotIn(step.target, opening_layout(self.stage).values())
        self.assertFalse(piles.zones[0].contains(step.target.pickup))

    @unittest.skipUnless(cv2, "requires OpenCV")
    def test_jittering_phone_hidden_ids_height_angle_and_final_layout(self):
        sdk = Mock()
        dashboard, move = sdk.DobotApiDashboard.return_value, sdk.DobotApiMove.return_value
        pose = [185, 120, 20, 0]

        def movl(x, y, z, rotation, speed):
            pose[:] = [x, y, z, rotation]
            return "0,{},MovL();"

        dashboard.GetPose.side_effect = lambda: "0,{" + ",".join(map(str, pose)) + "},GetPose();"
        dashboard.RobotMode.return_value = "0,{5},RobotMode();"
        for command in ["User", "Tool", "ToolDOExecute", "DOExecute"]:
            getattr(dashboard, command).return_value = f"0,{{}},{command}();"
        # The initial grip angle cannot make a 90 degree turn. A centered turn can.
        dashboard.InverseSolution.side_effect = lambda x,y,z,r,*_: (
            "0,{0,0,0,0},InverseSolution();" if abs(r) < 60 else "-1,{},InverseSolution();")
        move.Sync.return_value = "0,{},Sync();"
        move.MovL.side_effect = movl
        k = np.array([[1100.,0,640],[0,1100,480],[0,0,1]])
        lens = dict(size_px=[1280,960],matrix=k.tolist(),distortion=[0]*5)
        frame = np.zeros((960,1280),np.uint8)
        images = []

        def capture(_):
            index = len(images)
            images.append(index)
            placed = index // 3
            def project(points):
                return cv2.projectPoints(np.array(points,dtype=float), np.array([2.9,.12,.02*index]),
                                         np.array([-130.+5*index,100.-index,470.]), k,None)[0].reshape(-1,2)
            tags = dict(zip(range(45,49), project(board_points(self.stage)).reshape(4,4,2)))
            for i in range(1, min(4, placed+2)):
                x,y,z,angle = (60*i,35,0,0) if i <= placed else (105,110,(3-i)*.5,[0,90,-30,45][i])
                c,s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
                tags[i] = project([(x+c*(a-2)-s*(b+2), y+s*(a-2)+c*(b+2), z)
                                   for a,b in [(-9,9),(9,9),(9,-9),(-9,-9)]])
            return tags

        with (patch("armischestra.dobot.load_sdk", return_value=sdk),
              patch("armischestra.dobot.frame_stream", side_effect=lambda *_: nullcontext(lambda:frame)),
              patch("armischestra.registration.aruco_markers", side_effect=capture)):
            run_dobot(self.stage, Show("摆位", ()), self.calibration, configuration(), ".",
                      lens=lens, initialize_only=True, piles=[self.zone])
        self.assertEqual(len(images), 12)
        low = [m.args[:4] for m in move.MovL.call_args_list if m.args[2] < 2]
        self.assertEqual([p[2] for p in low], [1,0,.5,0,0,0])
        for i, expected in enumerate([-90, 30, -45]):
            pick, drop = low[2*i:2*i+2]
            self.assertLess(math.dist(pick[:2], (105,110)), .001)
            self.assertEqual(drop[:2], (60*(i+1),35))
            self.assertAlmostEqual(drop[3]-pick[3], expected, places=3)
        self.assertEqual(pose, [185, 120, 20, 0])
