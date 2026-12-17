import math
import unittest
from unittest.mock import Mock, patch

try:
    import cv2
    import numpy as np
    from armischestra.registration import StageView, board_points, lens_profile, register_xy
except ImportError:
    cv2 = None

from armischestra.dobot import check_show
from armischestra.initialization import angle_delta, plan_layout
from armischestra.motion import Point
from armischestra.project import EXAMPLES, parse_project
from armischestra.show import Actor, Move, Show, Stage, load_json


@unittest.skipUnless(cv2, "requires OpenCV")
class RegistrationTest(unittest.TestCase):
    def setUp(self):
        self.stage = Stage(300,200,25,Point(10,10),2,
                           {"cat":Actor(Point(100,60),1,Point(0,0))})
        self.pose = [200,80,40,0]
        self.robot = Mock()
        self.robot.pose.side_effect = lambda: self.pose
        self.robot.move_xyz.side_effect = lambda x,y,z: self.pose.__setitem__(slice(3),(x,y,z))
        self.k = np.array([[1100.,0,640],[0,1100,480],[0,0,1]])
        self.lens = dict(size_px=[1280,960],matrix=self.k.tolist(),distortion=[0]*5)
        self.frame = np.zeros((960,1280),np.uint8)
        self.translation = np.array([-130.,100.,650.])
        self.rotation = np.array([2.9,.12,.1])

    def project(self, points):
        return cv2.projectPoints(np.array(points,dtype=float), self.rotation,
                                 self.translation, self.k,None)[0].reshape(-1,2)

    def tags(self, _frame):
        corners = self.project(board_points(self.stage))
        tags = dict(zip(range(45,49), corners.reshape(4,4,2)))
        for i,x,y,z in [(49,self.pose[0]-140,self.pose[1]-20,60),(1,100,60,0)]:
            tags[i] = self.project([(x+a,y+b,z) for a,b in [(-9,9),(9,9),(9,-9),(-9,-9)]])
        return tags

    def test_lens_from_rendered_markers_at_different_tilts(self):
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        src = np.float32([[0,0],[119,0],[119,119],[0,119]])
        frames = []
        for i in range(10):
            frame = np.full((960,1280),255,np.uint8)
            corners = cv2.projectPoints(board_points(self.stage),
                        np.array([2.65+i*.07, .24*math.cos(i), .38*math.sin(i)]),
                        np.array([-150.+40*math.sin(i),80.+45*math.cos(i),490.+5*i]),
                        self.k,None)[0].reshape(4,4,2)
            for tag,dst in enumerate(corners,45):
                code = cv2.aruco.generateImageMarker(dictionary,tag,120)
                warp = cv2.warpPerspective(code,cv2.getPerspectiveTransform(src,dst),
                                           (1280,960),borderValue=255)
                frame = cv2.min(frame,warp)
            frames.append(frame)
        profile = lens_profile(self.stage, frames=frames)
        self.assertLess(profile["rms_px"],1)
        self.assertLess(abs(profile["matrix"][0][0]/1100-1),.1)

    def test_oblique_camera_high_tool_registration_and_drift(self):
        with patch("armischestra.registration.aruco_markers", self.tags):
            view = StageView(self.stage,self.lens,lambda:self.frame)
            arm = dict(high_z_mm=40,low_z_mm=0,grip_seconds=0,release_seconds=0,blow_seconds=0)
            pairs = register_xy(self.robot,view,arm,dict(sample_span_mm=50,tag_height_at_low_mm=20))
            for pair in pairs:
                x,y = pair["board_mm"]
                self.assertLess(math.dist(pair["arm_mm"],(x+140,y+20)),.001)
            p = view.camera().locate("cat")
            self.assertLess(math.dist((p.x,p.y),(100,60)),.001)
            self.translation += [24, -18, 8]
            self.rotation += [.03, .05, -.05]
            self.assertLess(math.dist(view.tool(60), (60, 60)), .001)
            self.robot.check_segment.side_effect = ValueError("不可达")
            with self.assertRaisesRegex(ValueError,"第 1 步"):
                check_show(self.robot,self.stage,Show("test",(Move("cat",Point(150,50),()),)),
                           {"arm":dict(arm,pairs=pairs)},{"cat":p})

    def test_each_exposure_uses_its_own_pose_even_after_a_dropout(self):
        def jitter(frame):
            self.translation += [8, -6, 4]
            self.rotation += [.022, .016, -.025]
            tags = self.tags(frame)
            if read.call_count == 2:
                del tags[45]
            return tags

        view = StageView(self.stage, self.lens, lambda: self.frame)
        with patch("armischestra.registration.aruco_markers", side_effect=jitter) as read:
            pose = view.layout()["cat"]
        self.assertEqual(read.call_count, 4)
        self.assertLess(math.dist((pose.pickup.x, pose.pickup.y), (100, 60)), .001)
        self.assertAlmostEqual(pose.angle, 0, places=3)

    def test_bad_reference_cannot_reuse_a_previous_mapping(self):
        view = StageView(self.stage, self.lens, lambda: self.frame)
        tags = self.tags(self.frame)
        tags[46] += [25, 0]
        with patch("armischestra.registration.aruco_markers", return_value=tags):
            with self.assertRaisesRegex(ValueError, "三帧稳定观测"):
                view.layout()

    def test_handheld_lab_board_decodes_real_aruco_pixels_and_rotated_offsets(self):
        stage = parse_project(load_json(EXAMPLES / "schrade-lab.armischestra.json")).stage
        k = np.array([[1800.,0,960],[0,1800,540],[0,0,1]])
        lens = dict(size_px=[1920,1080], matrix=k.tolist(), distortion=[0]*5)
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        src = np.float32([[0,0],[119,0],[119,119],[0,119]])
        quads = dict(zip(range(45,49), board_points(stage).reshape(4,4,3)))
        angles = {1:37, 2:-60, 3:179, 7:-179}
        for a in stage.actors.values():
            angle = math.radians(angles.get(a.marker_id, 0))
            c, s = math.cos(angle), math.sin(angle)
            d = 6 if a.marker_id >= 8 else 9
            center = a.marker_offset
            quads[a.marker_id] = np.float32([
                (a.start.x+c*(u+center.x)-s*(v+center.y),
                 a.start.y+s*(u+center.x)+c*(v+center.y), 0)
                for u,v in [(-d,d),(d,d),(d,-d),(-d,-d)]])

        captures = iter(range(8))
        def render():
            i = next(captures)
            frame = np.full((1080,1920), 255, np.uint8)
            r = np.array([3.07+.045*math.sin(i), .016*math.cos(i), .02*math.sin(1.2*i)])
            t = np.array([-190.+8*math.sin(i), 148.+6*math.cos(i), 628.+4*math.cos(i)])
            for tag, quad in quads.items():
                dst = cv2.projectPoints(quad, r, t, k, None)[0].reshape(4,2)
                code = cv2.aruco.generateImageMarker(dictionary, tag, 120)
                warp = cv2.warpPerspective(code, cv2.getPerspectiveTransform(src,dst),
                                           (1920,1080), borderValue=255)
                frame = cv2.min(frame, warp)
            return frame

        layout = StageView(stage, lens, render).layout()
        for name, actor in stage.actors.items():
            pose = layout[name]
            self.assertLess(math.hypot(pose.pickup.x-actor.start.x, pose.pickup.y-actor.start.y), 1)
            self.assertLess(abs(angle_delta(pose.angle, angles.get(actor.marker_id, 0))), 3)
        steps = plan_layout(stage, layout, 1)
        self.assertEqual({stage.actors[step.name].marker_id for step in steps}, set(angles))
