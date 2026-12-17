import unittest
from unittest.mock import Mock, patch

from armischestra.dobot import run_dobot
from armischestra.initialization import (CardPose, angle_delta, check_landings, opening_layout,
                                        plan_layout, stable_layout)
from armischestra.motion import Point
from armischestra.show import Actor, Move, Show, Stage
from test_dobot import configuration


class InitializationTest(unittest.TestCase):
    def setUp(self):
        self.stage = Stage(200, 150, 20, Point(95, 110), 3, {
            "甲": Actor(Point(40, 40), 1, Point(0, 0), size=Point(20, 20)),
            "乙": Actor(Point(140, 40), 2, Point(0, 0), size=Point(20, 20)),
        })

    def test_swapped_cards_use_a_temporary_spot(self):
        goal = opening_layout(self.stage)
        initial = {"甲": goal["乙"], "乙": goal["甲"]}
        steps = plan_layout(self.stage, initial, 1)
        self.assertEqual(len(steps), 3)
        self.assertNotIn(steps[0].target, goal.values())
        self.assertEqual({step.name: step.target for step in steps}, goal)
        self.assertEqual(initial["甲"], goal["乙"])

    def test_stable_measurement_wraps_angles_and_rejects_drift(self):
        samples = iter([{"甲": CardPose(Point(x, 20), a)}
                        for x, a in [(50, 10), (10, 179), (10.2, -179), (10.1, 180)]])
        pose = stable_layout(lambda: next(samples))["甲"]
        self.assertEqual(pose.pickup, Point(10.1, 20))
        self.assertEqual(angle_delta(pose.angle, 180), 0)
        drift = iter(range(0, 32, 4))
        with self.assertRaisesRegex(ValueError, "不稳定"):
            stable_layout(lambda: {"甲": CardPose(Point(next(drift), 20))})

    def test_wrong_way_up_at_correct_xy_is_still_a_move(self):
        initial = opening_layout(self.stage)
        initial["甲"] = CardPose(initial["甲"].pickup, -179)
        steps = plan_layout(self.stage, initial, 1)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].target.angle, 0)

    def test_new_overlap_fails_before_sdk_connection(self):
        show = Show("试演", (Move("甲", Point(140, 50), ()),))
        with patch("armischestra.dobot.load_sdk") as sdk:
            with self.assertRaisesRegex(ValueError, "第 1 步.*甲.*乙"):
                run_dobot(self.stage, show, {"arm": {}}, configuration(), ".")
            sdk.assert_not_called()
        with self.assertRaisesRegex(ValueError, "超出棋盘"):
            check_landings(self.stage, Show("试演", (Move("甲", Point(9, 50), ()),)))

    def test_setup_corrects_angle_before_fixed_show_and_stops_reading_frames(self):
        unit = [[0,0], [1,0], [1,1], [0,1]]
        calibration = {"camera": {"corners_px": unit, "corners_mm": unit}, "arm": {
            "pairs": [{"board_mm": xy, "arm_mm": xy} for xy in unit[:3]],
            "high_z_mm": 20, "low_z_mm": 0, "grip_seconds": 0,
            "release_seconds": 0, "blow_seconds": 0,
        }}
        show = Show("试演", (Move("甲", Point(110, 70), ()),))
        sdk = Mock()
        dashboard, move = sdk.DobotApiDashboard.return_value, sdk.DobotApiMove.return_value
        pose = [95, 110, 20, 42]

        def movl(x, y, z, rotation, speed):
            pose[:] = [x, y, z, rotation]
            return "0,{},MovL();"

        dashboard.GetPose.side_effect = lambda: "0,{" + ",".join(map(str, pose)) + "},GetPose();"
        dashboard.RobotMode.return_value = "0,{5},RobotMode();"
        dashboard.User.return_value = "0,{},User();"
        dashboard.Tool.return_value = "0,{},Tool();"
        dashboard.InverseSolution.return_value = "0,{0,0,0,0},InverseSolution();"
        dashboard.ToolDOExecute.return_value = "0,{},ToolDOExecute();"
        dashboard.DOExecute.return_value = "0,{},DOExecute();"
        move.Sync.return_value = "0,{},Sync();"
        move.MovL.side_effect = movl
        other = [(136, 44), (144, 44), (144, 36), (136, 36)]
        frames = [
            {1: [(56, 46), (56, 54), (64, 54), (64, 46)], 2: other},
            {1: [(36, 44), (44, 44), (44, 36), (36, 36)], 2: other},
        ]
        with (patch("armischestra.dobot.load_sdk", return_value=sdk),
              patch("armischestra.dobot.fresh_frame", side_effect=frames) as read,
              patch("armischestra.dobot.aruco_markers", side_effect=lambda image: image)):
            run_dobot(self.stage, show, calibration, configuration(), ".", initialize=True)
        self.assertEqual(read.call_count, 2)
        moves = [entry.args[:4] for entry in move.MovL.call_args_list]
        self.assertIn((40, 40, 0, -48), moves)
        self.assertIn((40, 40, 0, 42), moves)
        self.assertEqual(moves[-1], (110, 70, 20, 42))
