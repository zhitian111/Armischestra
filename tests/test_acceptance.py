"""Offline-only tests. The optional archive is kept out of version control."""
import math
import unittest
from pathlib import Path
from unittest.mock import patch

from armischestra.initialization import (CardPose, angle_delta, can_place, footprint,
                                        opening_layout, plan_layout, stable_flat_layout,
                                        steady_pick, validate_layout)
from armischestra.motion import Point
from armischestra.project import EXAMPLES, parse_project
from armischestra.show import load_json
from armischestra.simulation import Simulation

try:
    import cv2
    from armischestra.acceptance import (RecordedNoise, StageView, TableDriver, camera_summary,
                                        check_historical_boundary, decoded_rows, flat_scene,
                                        projection_check, run_case, scatter, window_results)
except ImportError:
    cv2 = None


class FlatObservationTest(unittest.TestCase):
    def test_intermittent_ids_and_wrap(self):
        frames = iter([{k:CardPose(Point(10, 20), a)} for a in (179,-179,180) for k in "AB"])
        layout = stable_flat_layout("AB", lambda: next(frames), attempts=6)
        for pose in layout.values():
            self.assertAlmostEqual(angle_delta(180, pose.angle), 0)

    def test_no_stale_or_moving_card(self):
        a, b = {"A": CardPose(Point(10,10))}, {"B": CardPose(Point(20,20))}
        for layouts in [[a]*3 + [{}]*5 + [b]*3, [a,b]*2,
                        [dict(a, B=CardPose(Point(20+i,10))) for i in range(9)]]:
            with self.assertRaisesRegex(ValueError, "未复核"):
                stable_flat_layout("AB", iter(layouts).__next__, attempts=len(layouts))
        self.assertEqual(stable_flat_layout("AB", lambda:a, partial=True, attempts=3), a)

    def test_unmoved_pick_uses_only_close_history_and_fresh_angle(self):
        current = CardPose(Point(50,50), 179)
        self.assertIs(steady_pick(current, []), current)
        self.assertIs(steady_pick(current, [CardPose(Point(51,50),179)]), current)
        self.assertIs(steady_pick(current, [CardPose(Point(50,50),0)]), current)
        smoothed = steady_pick(current, [CardPose(Point(50.6,50),-179)])
        self.assertEqual(smoothed, CardPose(Point(50.3,50),179))

    def test_rotation_pivots_around_cup(self):
        sim = Simulation(100,100, {"A":Point(51,50)}, angles={"A":-90}, park=Point(50,50))
        sim.set_height("low")
        sim.pump("suck")
        with self.assertRaisesRegex(RuntimeError,"高位"):
            sim.rotate(90)
        sim.set_height("high")
        sim.rotate(90)
        self.assertEqual(sim.actors["A"], Point(50,51))
        self.assertEqual(sim.angles["A"], 0)


@unittest.skipUnless(cv2, "requires OpenCV")
class AcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project = parse_project(load_json(EXAMPLES/"schrade-lab.armischestra.json"))
        cls.stage = cls.project.stage
        cls.setup = load_json(EXAMPLES/"schrade-flat.json")

    def test_missing_overlapping_or_outside_layout_cannot_start(self):
        goals = opening_layout(self.stage)
        self.assertFalse(self.stage.setup_allowed(Point(173.58,197.88)))
        for pose, reason in [(CardPose(Point(173.58,197.88)), "超出摆位范围"),
                             (goals["猫血一"], "重叠")]:
            with self.assertRaisesRegex(ValueError, reason):
                plan_layout(self.stage, dict(goals, 龙血一=pose), 1)
        goals.pop("龙血一")
        with self.assertRaisesRegex(ValueError, "全部纸卡"):
            plan_layout(self.stage, goals, 1)

    def test_crowded_board_buffers_stay_inside_and_finish(self):
        initial = scatter(self.stage, 0)
        occupied = validate_layout(self.stage, initial, "分散")
        plan = plan_layout(self.stage, initial, 1)
        self.assertGreater(len(plan), 12)
        for step in plan:
            self.assertTrue(can_place(self.stage, step.name, step.target, occupied))
            occupied[step.name] = footprint(self.stage.actors[step.name], step.target)
        self.assertEqual({s.name:s.target for s in plan}, opening_layout(self.stage))

    def test_dry_full_run_no_camera_during_show_and_stack_in_reverse(self):
        d = TableDriver(self.stage, scatter(self.stage, 1), self.setup)
        def capture(_):
            self.assertTrue(all(evt["detail"].startswith("摆放「")
                                for evt in d.sim.events if evt["action"] == "cue"))
            return d.layout()
        with patch("armischestra.dobot.load_sdk", side_effect=AssertionError("live SDK")):
            result = run_case(self.project, self.setup, d, capture)
        self.assertEqual((result["show_moves"],result["reset_moves"]), (54,7))
        self.assertEqual(result["stack_ids"], [12,9,11,10])
        self.assertEqual([z for _,z,_ in d.landings if z > 0], [.5,1,1.5])
        self.assertEqual(result["final_mm"], 0)
        self.assertEqual(d.sim.position, self.stage.park)
        self.assertEqual(d.sim.pump_mode,"release")
        events = d.sim.events
        pulses = [events[i+1]["time_s"]-e["time_s"] for i,e in enumerate(events)
                  if e["action"] == "pump" and e["detail"] == "blow"]
        self.assertEqual(len(pulses), result["transfers"])
        self.assertTrue(all(math.isclose(dt,.04) for dt in pulses))

    def test_incomplete_calibration_cannot_connect(self):
        from armischestra.dobot import run_dobot
        from test_dobot import configuration
        cfg = {"arm":dict(self.setup, blow_seconds=0), "auto_xy":{}}
        with patch("armischestra.dobot.load_sdk") as sdk:
            with self.assertRaisesRegex(ValueError, "tag_height_at_low_mm"):
                run_dobot(self.stage,self.project.show,cfg,configuration(),".",lens={})
            sdk.assert_not_called()

    def test_manual_opening_fallback_needs_no_camera(self):
        d = TableDriver(self.stage, opening_layout(self.stage), self.setup)
        with patch("armischestra.dobot.fresh_frame", side_effect=AssertionError("camera")):
            result = run_case(self.project, self.setup, d, None)
        self.assertEqual(result["setup_moves"], 0)
        self.assertEqual(result["transfers"], 61)
        self.assertEqual(result["final_mm"], 0)
        self.assertEqual(result["min_gap_mm"], 3)

    @unittest.skipUnless(Path("lab.local/archive/phone-observations.local.json").exists(),
                         "local phone archive absent")
    def test_real_archive(self):
        folder = Path("lab.local/archive")
        view = StageView(self.stage, load_json(folder/"lens.local.json"))
        rows = load_json(folder/"phone-observations.local.json")
        sessions,counts = decoded_rows(rows,view)
        self.assertEqual(counts["anchors"],846)
        self.assertGreater(counts["solved"],600)
        reference,stats = camera_summary(self.stage,sessions)
        self.assertEqual(len(reference),8)
        self.assertEqual(stats[1]["samples"],0)
        initial,sources = flat_scene(self.stage,self.setup,reference)
        projection = projection_check(self.project, view, rows[:100], initial)
        self.assertEqual(projection["samples"], projection["views"] * 12)
        self.assertLess(projection["max_mm"], 1)
        self.assertLess(projection["max_deg"], 3)
        result = window_results(set(sources.values()),sessions)
        self.assertGreater(result["per_card"],result["same_frame"])
        test = check_historical_boundary(self.stage, reference,
                                        load_json(EXAMPLES.parent/"docs/schrade-lab-measurements.json"))
        self.assertLess(test["distance_mm"],4)
        d = TableDriver(self.stage,initial,self.setup)
        camera = RecordedNoise(d,sources,reference,sessions[0],0)
        result = run_case(self.project,self.setup,d,camera)
        self.assertLessEqual(result["final_mm"],1)
        self.assertLessEqual(result["final_deg"],3)
        self.assertGreater(result["min_gap_mm"],0)
        self.assertFalse(camera.exhausted)
