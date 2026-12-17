"""Offline flat-card acceptance. No camera, sockets, SDK or hardware configuration."""
import json
import math
from collections import Counter
from itertools import combinations
from pathlib import Path
from random import Random

import cv2
import numpy as np

from .dobot import execute_prepared
from .hardware import check_stack_setup
from .initialization import (CardPose, angle_delta, can_place, check_landings, footprint, median_pose,
                             opening_layout, read_layout, separation, stable_flat_layout,
                             stable_layout, validate_layout, verify_placement)
from .motion import Point
from .project import EXAMPLES, parse_project
from .registration import BOARD_IDS, TOOL_ID, StageView
from .show import Move, execution_steps, load_json
from .simulation import Simulation
from .vision import aruco_markers


def decoded_rows(rows, view):
    """Keep rejected frames as gaps. Never bridge pauses between separate recordings."""
    sessions, counts = [[]], Counter()
    last = None
    for row in rows:
        if tuple(row["size"]) != view.size:
            raise ValueError("记录的分辨率与镜头档案不一致")
        if last is not None and (row["t"] - last > 1 or row["t"] <= last):
            sessions.append([])
        last = row["t"]
        tags = {int(k): v for k, v in row["tags"].items()}
        counts["frames"] += 1
        counts["anchors"] += int(set(BOARD_IDS) <= tags.keys())
        counts["tool_with_anchors"] += int({*BOARD_IDS, TOOL_ID} <= tags.keys())
        try:
            frame = view.solve(tags)
            layout = read_layout(view.stage, view.camera(lambda: frame), partial=True)
            counts["solved"] += 1
        except ValueError:
            layout = None
        sessions[-1].append(layout)
    return sessions, dict(counts)


def camera_summary(stage, sessions):
    observed, stats = {}, {}
    for name, actor in stage.actors.items():
        poses = [l[name] for seq in sessions for l in seq if l and name in l]
        stat = stats[actor.marker_id] = {"name": name, "samples": len(poses)}
        if len(poses) < 3:
            continue
        center = median_pose(poses)
        distances = [math.hypot(p.pickup.x-center.pickup.x, p.pickup.y-center.pickup.y)
                     for p in poses]
        angles = [abs(angle_delta(center.angle, p.angle)) for p in poses]
        stat.update(x=round(center.pickup.x, 2), y=round(center.pickup.y, 2),
                    angle=round(center.angle, 2), p95_mm=round(float(np.percentile(distances, 95)), 2),
                    p95_deg=round(float(np.percentile(angles, 95)), 2))
        if stat["p95_mm"] <= 2 and stat["p95_deg"] <= 3:
            observed[name] = center
    return observed, stats


def projection_check(project, view, rows, layout):
    """Round-trip 12 modelled codes using the actual camera extrinsics and integer pixels."""
    tokens = {n for bar in project.stage.health_bars for n in bar.tokens}
    markers, points = [], []
    for n, pose in layout.items():
        card = project.cards[n]
        markers.append(card["marker_id"])
        side = min(card["print_size_mm"])
        radius = (min(12, side*.48) if n in tokens else min(18, side*.75))/2
        dx, dy = card["pickup_offset_mm"]
        a = math.radians(pose.angle)
        c, s = math.cos(a), math.sin(a)
        for u, v in ((-1,1), (1,1), (1,-1), (-1,-1)):
            x, y = radius*u - dx, radius*v - dy
            points.append((pose.pickup.x + x*c - y*s, pose.pickup.y + x*s + y*c, 0))
    errors, angles = [], []
    for row in rows:
        anchors = {int(k):v for k,v in row["tags"].items() if int(k) in BOARD_IDS}
        try:
            frame = view.solve(anchors)
        except ValueError:
            continue
        rot = frame.inverse_rotation.T
        pixels = cv2.projectPoints(np.array(points), cv2.Rodrigues(rot)[0], -rot @ frame.eye,
                                   view.k, view.dist)[0].reshape(-1,4,2).round()
        if np.any(pixels < 0) or np.any(pixels >= view.size):
            continue
        # Model corners only. No alteration of archived images or decoded observations.
        projected = view.solve({**anchors, **dict(zip(markers, pixels))})
        measured = read_layout(project.stage, view.camera(lambda: projected))
        for name, pose in measured.items():
            errors.append(distance(pose.pickup, layout[name].pickup))
            angles.append(abs(angle_delta(pose.angle, layout[name].angle)))
    if not errors:
        raise ValueError("无完整的模拟投影视角")
    return dict(views=len(errors)//len(markers), samples=len(errors),
                max_mm=round(max(errors), 3), max_deg=round(max(angles), 3),
                p95_mm=round(float(np.percentile(errors, 95)), 3),
                p95_deg=round(float(np.percentile(angles, 95)), 3))


def window_results(names, sessions):
    """A/B test on the same 36-exposure intervals of the recorded scene."""
    results = Counter(windows=0, same_frame=0, per_card=0)
    for seq in sessions:
        for i in range(0, len(seq)-35, 36):
            frames = seq[i:i+36]
            results["windows"] += 1
            for method in ("same_frame", "per_card"):
                cursor = iter(frames)

                def sample():
                    frame = next(cursor)
                    layout = {n: frame[n] for n in names if frame and n in frame}
                    if frame is None or (method == "same_frame" and len(layout) != len(names)):
                        raise ValueError("缺码")
                    return layout

                try:
                    if method == "same_frame":
                        stable_layout(sample, attempts=36)
                    else:
                        stable_flat_layout(names, sample, attempts=36)
                except ValueError:
                    continue
                results[method] += 1
    return dict(results)


def flat_scene(stage, setup, observed):
    initial, sources = {}, {}
    by_id = {a.marker_id: name for name, a in stage.actors.items()}
    for name, actor in stage.actors.items():
        key = str(actor.marker_id)
        x, y, angle = setup["initial_xy_angle"][key]
        if angle is None:
            if name not in observed:
                raise ValueError(f"「{name}」没有足够稳定的实拍角度")
            angle = observed[name].angle
        initial[name] = CardPose(Point(x, y), angle)
        sources[name] = by_id[setup["noise_source_ids"].get(key, actor.marker_id)]
        if sources[name] not in observed:
            raise ValueError(f"「{name}」没有有效的实拍误差样本")
    validate_layout(stage, initial, "散放示例")
    return initial, sources


def distance(a, b):
    return math.hypot(a.x-b.x, a.y-b.y)


class TableDriver:
    """Virtual XYZR driver. XY uses the board frame. No claim about MG400 joint limits."""
    rotation = 0.0

    def __init__(self, stage, initial, setup):
        self.stage = stage
        self.sim = Simulation(stage.width, stage.height, {n:p.pickup for n,p in initial.items()},
                              stage.health_bars, angles={n:p.angle for n,p in initial.items()},
                              park=stage.park)
        self.wait = self.sim.wait
        self.high = setup["high_z_mm"]
        self.low = setup["low_z_mm"]
        self.thickness = setup["stack_card_thickness_mm"]
        self.legs = 0
        self.pick_errors = []
        self.landings = []
        self.gaps = []
        self.check_table()

    def pose(self):
        z = self.high if self.sim.level == "high" else self.low + self.sim.offset_mm
        return self.sim.position.x, self.sim.position.y, z, self.sim.wrist

    def read_xy(self):
        return self.sim.position

    def check_segment(self, start, end):
        self.check_pose_segment((*start, 0), (*end, 0))

    def check_pose_segment(self, start, end):
        xy = Point(*end[:2])
        self.stage.check(xy)
        if not self.low <= end[2] <= self.high:
            raise ValueError("模拟 Z 超出范围")
        if end[2] < self.high and not self.stage.setup_allowed(xy):
            raise ValueError(f"低位吸点越出实验区 {xy}")
        if min(start[2], end[2]) < self.high and (start[:2] != end[:2] or start[3] != end[3]):
            raise ValueError("带卡横移及转腕必须在高位")

    def move_xyz(self, x, y, z, *, rotation=None, transit=False):
        end = (x, y, z, self.rotation if rotation is None else rotation)
        start = self.pose()
        self.check_pose_segment(start, end)
        if start == end:
            return
        self.legs += 1
        if start[2] != z:
            self.sim.set_height("high" if z == self.high else "low",
                                offset_mm=0 if z == self.high else z-self.low)
        if start[:2] != (x,y):
            self.sim.move_xy(x, y)
        if start[3] != end[3]:
            self.sim.rotate(end[3])

    def layout(self):
        return {n: CardPose(pt, self.sim.angles[n]) for n, pt in self.sim.actors.items()}

    def check_table(self):
        layout = self.layout()
        stack = self.stage.discard_stack
        tokens = {n for bar in self.stage.health_bars for n in bar.tokens}
        piled = {n for n in tokens if stack and distance(layout[n].pickup, stack) <= 1}
        heights = sorted(self.sim.elevations[n] for n in piled)
        if any(abs(z - i*self.thickness) > 1e-6 for i,z in enumerate(heights)):
            raise ValueError("模拟弃血堆层高或取回次序错误")
        feet = {}
        for n, pose in layout.items():
            feet.update(validate_layout(self.stage, {n: pose}, "模拟落位"))
        for a,b in combinations(feet, 2):
            if a in piled and b in piled:
                continue
            gap = separation(feet[a], feet[b])
            if gap < 0:
                raise ValueError(f"模拟落位「{a}」与「{b}」含余量重叠 {-gap:.2f} mm")
            self.gaps.append(gap)

    def set_pump(self, mode):
        sim = self.sim
        held = sim.held
        sim.pump(mode)
        if mode == "suck":
            self.pick_errors.append(distance(sim.position, sim.actors[sim.held]))
        if held and sim.held is None:
            self.check_table()
            self.landings.append((self.stage.actors[held].marker_id, sim.offset_mm, sim.time_s))


class RecordedNoise:
    """Transport observed per-card XY and angle residuals and dropouts to the flat scene."""
    def __init__(self, driver, sources, reference, recording, start):
        self.driver, self.sources, self.reference = driver, sources, reference
        self.recording = recording
        self.index = start
        self.bursts = []
        self.exhausted = False

    def __call__(self, stacks):
        if stacks or self.driver.sim.held or self.driver.sim.level != "high":
            raise ValueError("仅在空载停稳后观测平铺纸卡")
        truth = self.driver.layout()
        start = self.index

        def sample():
            if self.index >= len(self.recording):
                self.exhausted = True
                raise ValueError("当前录制片段已用完")
            frame = self.recording[self.index]
            self.index += 1
            if frame is None:
                raise ValueError("本帧四角或投影未通过")
            layout = {}
            for name, pose in truth.items():
                source = self.sources[name]
                if source not in frame:
                    continue
                a, b = self.reference[source], frame[source]
                point = Point(pose.pickup.x + b.pickup.x - a.pickup.x,
                              pose.pickup.y + b.pickup.y - a.pickup.y)
                layout[name] = CardPose(point, pose.angle + angle_delta(a.angle, b.angle))
            return layout

        result = stable_flat_layout(truth, sample)
        self.bursts.append(self.index-start)
        return result


def run_case(project, setup, driver, observe):
    """Run through the hardware planner in a virtual board coordinate system."""
    stage, show = project.stage, project.show
    arm = {k: v for k, v in setup.items() if k.endswith(("_mm", "_seconds"))}
    arm["pairs"] = [{"board_mm": pt, "arm_mm": pt}
                    for pt in [[0, 0], [stage.width, 0], [0, stage.height]]]
    check_stack_setup(stage, show, arm)
    sim = driver.sim
    opening = []

    def cue(text):
        if not opening:
            # Independent truth, distinct from noisy camera estimates.
            for name, goal in opening_layout(stage).items():
                verify_placement(name, driver.layout()[name], goal, 1)
            opening.append(len(driver.landings))
        sim.cue(text)

    def log(msg):
        if msg.startswith("摆放「"):
            sim.cue(msg)

    execute_prepared(driver, stage, show, {"arm": arm}, observe_layout=observe, cue=cue, log=log)
    if (sim.held or sim.pump_mode != "release" or sim.position != stage.park
            or sim.level != "high" or sim.wrist != 0 or any(sim.elevations.values())):
        raise ValueError("谢幕后未空载停靠或堆叠未拆完")
    final = driver.layout()
    goals = opening_layout(stage)
    for name, goal in goals.items():
        verify_placement(name, final[name], goal, 1)
    show_moves = sum(isinstance(s, Move) for s in show.steps)
    planned = [s for s in execution_steps(stage, show) if isinstance(s, Move)]
    actual = driver.landings[opening[0]:]
    if ([(i, round(z, 5)) for i, z, _ in actual] !=
            [(stage.actors[s.actor].marker_id, round(s.drop_layers * driver.thickness, 5))
             for s in planned]):
        raise ValueError("演出或归位顺序、叠层高度不符")
    ids = [stage.actors[s.actor].marker_id for s in planned if s.to == stage.discard_stack]
    result = dict(setup_moves=opening[0], show_moves=show_moves,
                  reset_moves=len(planned)-show_moves, stack_ids=ids,
                  min_gap_mm=round(min(driver.gaps), 3),
                  max_pick_mm=round(max(driver.pick_errors), 3),
                  final_mm=round(max(distance(final[n].pickup, g.pickup) for n,g in goals.items()), 3),
                  final_deg=round(max(abs(angle_delta(0, q.angle)) for q in final.values()), 3),
                  virtual_s=round(sim.time_s, 2), transfers=len(driver.landings))
    return result


def stress(project, setup, initial, sources, reference, sessions):
    trials = []
    replay = None
    for number, seq in enumerate(sessions, 1):
        # Overlapping test starts, deliberately including poor startup views.
        # A late entry may run out of recorded frames. Never loop them.
        for start in range(0, len(seq)-139, 36):
            driver = TableDriver(project.stage, initial, setup)
            observe = RecordedNoise(driver, sources, reference, seq, start)
            case = dict(session=number, start=start)
            try:
                case.update(run_case(project, setup, driver, observe))
                case["status"] = "completed"
                if replay is None:
                    replay = driver.sim, case
            except (ValueError, RuntimeError) as exc:
                exhausted = observe.exhausted
                case.update(status="end_of_recording" if exhausted else
                            "simulation_failed" if isinstance(exc, RuntimeError) else "stopped",
                            reason=str(exc), transfers=len(driver.landings))
            case.update(end=observe.index, bursts=observe.bursts)
            trials.append(case)
    if replay is None:
        raise ValueError("没有任何一个回放完成全流程，请核对归档记录和模拟布局")
    return trials, replay


def scatter(stage, seed):
    """Seeded, separated cards with pressure on both space and wrist direction."""
    rng = Random(seed)
    lo, hi = stage.setup_bounds
    cards = sorted(stage.actors, key=lambda n: -stage.actors[n].size.x*stage.actors[n].size.y)
    for _ in range(10):
        layout = {}
        occupied = {None: ((stage.park.x, stage.park.y), ((1,0),(0,1)), (25,25))}
        for name in cards:
            for _ in range(300):
                pose = CardPose(Point(rng.uniform(lo.x+2, hi.x-2), rng.uniform(lo.y+2, hi.y-2)),
                                rng.uniform(-180, 180))
                if can_place(stage, name, pose, occupied, gap=2):
                    layout[name] = pose
                    occupied[name] = footprint(stage.actors[name], pose)
                    break
            else:
                break
        else:
            return layout
    raise ValueError(f"随机布局 {seed} 没有足够空间")


def scatter_trials(project, setup, sources, reference, recording):
    trials = []
    for seed in range(24):
        layout = scatter(project.stage, seed)
        case = dict(seed=seed, start=4*seed)
        for mode in ("ideal", "recorded"):
            driver = TableDriver(project.stage, layout, setup)
            camera = RecordedNoise(driver, sources, reference, recording, case["start"])
            try:
                result = run_case(project, setup, driver,
                                  camera if mode == "recorded" else lambda _: driver.layout())
                case[mode] = {"status": "completed", **result}
            except (ValueError, RuntimeError) as exc:
                case[mode] = dict(status="end_of_recording" if camera.exhausted else "failed",
                                  reason=str(exc), transfers=len(driver.landings))
        trials.append(case)
    return trials


def check_historical_boundary(stage, observed, measurements):
    failures = [Point(*p["board_xy_estimated"]) for p in measurements["near_paper_motion"]["visits"]
                if "near_ik_error" in p]
    name = next(n for n,a in stage.actors.items() if a.marker_id == 10)
    pose = observed[name]
    closest = min(failures, key=lambda p: distance(pose.pickup, p))
    if any(stage.setup_allowed(pt) for pt in failures) or stage.setup_allowed(pose.pickup):
        raise ValueError("摆位范围误纳入历史低位无解点或旧的 10 号位置")
    return dict(nearest=[closest.x,closest.y], distance_mm=round(distance(pose.pickup, closest), 2))


def main():
    import argparse
    import base64
    parser = argparse.ArgumentParser(description="用本地实拍记录和分散摆放示例离线复核全场")
    parser.add_argument("--archive", type=Path, default=Path("lab.local/archive"))
    parser.add_argument("--output", type=Path, default=Path("lab.local/replay"))
    args = parser.parse_args()
    try:
        archive = args.archive
        project = parse_project(load_json(EXAMPLES / "schrade-lab.armischestra.json"))
        stage = project.stage
        setup = load_json(EXAMPLES / "schrade-flat.json")
        lens = load_json(archive / "lens.local.json")
        view = StageView(stage, lens)
        photo = (archive / "phone-board-test.jpg").read_bytes()
        frame = cv2.imdecode(np.frombuffer(photo, np.uint8), cv2.IMREAD_COLOR)
        tags = aruco_markers(frame)
        try:
            view.solve(tags)
            photo_status = "可解算"
        except ValueError as exc:
            photo_status = str(exc)
        rows = load_json(archive / "phone-observations.local.json")
        sessions, counts = decoded_rows(rows, view)
        reference, stats = camera_summary(stage, sessions)
        initial, sources = flat_scene(stage, setup, reference)
        projection = projection_check(project, view, rows, initial)
        for name, pose in initial.items():
            i = stage.actors[name].marker_id
            stats[i].update(simulated_xy=[pose.pickup.x,pose.pickup.y],
                            initial_angle=round(pose.angle, 2),
                            measured_angle=setup["initial_xy_angle"][str(i)][2] is None,
                            noise_from_id=stage.actors[sources[name]].marker_id)
        measurements = load_json(EXAMPLES.parent / "docs/schrade-lab-measurements.json")
        boundary = check_historical_boundary(stage, reference, measurements)
        ab = window_results(sorted(set(sources.values())), sessions)
        trials, (sim, run) = stress(project, setup, initial, sources, reference, sessions)
        manual = TableDriver(stage, opening_layout(stage), setup)
        fixed_run = run_case(project, setup, manual, None)
        outcomes = Counter(t["status"] for t in trials)
        scatter_cases = scatter_trials(project, setup, sources, reference, sessions[0])
        scatter_done = {mode: sum(t[mode]["status"] == "completed" for t in scatter_cases)
                        for mode in ("ideal","recorded")}
        report = dict(photo_ids=sorted(tags), photo_status=photo_status, frames=counts,
                      session_lengths=list(map(len, sessions)), lens_rms_px=round(lens["rms_px"],3),
                      cards=stats, windows=ab, boundary=boundary, simulated_projection=projection,
                      planned_gap_mm=check_landings(stage, project.show),
                      trials=trials, outcomes=outcomes, replay=run, manual_opening=fixed_run,
                      scatter_cases=scatter_cases, scatter_done=scatter_done,
                      model="所有初始 XY 均为示例。角度见 measured_angle。实拍残差及缺码按 noise_from_id 迁移。"
                            "平面几何模拟，未验证实机逆解、绝对精度、吸力或滑移。")
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output/"report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        markers = {i: (cv2.aruco.generateImageMarker(dictionary, i, 6)//255).tolist() for i in stats}
        review = dict(report, photo="data:image/jpeg;base64,"+base64.b64encode(photo).decode(),
                      markers=markers, bounds=[[p.x, p.y] for p in stage.setup_bounds])
        sim.write_replay(args.output/"index.html", cell_mm=stage.cell, title=project.show.title,
                         cards=project.cards, reserves=project.reserves, review=review)
        print(f"归档 {counts['frames']} 帧，四角齐全 {counts['anchors']}，投影通过 {counts['solved']}")
        print(f"模拟完成 {outcomes['completed']}，拦截 {outcomes['stopped']}，记录用尽 {outcomes['end_of_recording']}")
        print(f"随机散放 {len(scatter_cases)} 组，理想定位完成 {scatter_done['ideal']}，实拍误差完成 {scatter_done['recorded']}")
        print(f"回放共 {run['transfers']} 次吸放，含摆位 {run['setup_moves']}、演出 {run['show_moves']}、归位 {run['reset_moves']}")
        print(f"手动开场无相机模拟完成 {fixed_run['transfers']} 次吸放并归位")
        print((args.output/"index.html").resolve())
    except (OSError, ValueError, KeyError, RuntimeError, cv2.error) as exc:
        parser.exit(1, f"离线验收失败，{exc}\n")


if __name__ == "__main__":
    main()
