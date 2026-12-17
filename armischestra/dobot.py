"""MG400/M1Pro adapter for the official TCP-IP-4Axis-Python SDK."""

from __future__ import annotations

import importlib.util
import math
import re
import time
import threading
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .hardware import arm_mapping, build_camera, build_motion, check_stack_setup
from .initialization import (angle_delta, can_place, check_landings, opening_layout, plan_layout,
                             read_layout, steady_pick, validate_layout, verify_placement, within)
from .motion import Point
from .piles import Piles
from .show import Move, check_push_capability, execution_steps, number, perform
from .vision import aruco_markers


def _integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} 必须是 {low} 到 {high} 之间的整数")
    return value


@dataclass(frozen=True)
class Valve:
    bank: str
    index: int
    active_level: int

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or raw.get("bank") not in ("controller", "tool"):
            raise ValueError("请填写阀门的输出类型 controller 或 tool")
        return cls(raw["bank"], _integer(raw.get("index"), 1, 24, "阀门输出编号"),
                   _integer(raw.get("active_level"), 0, 1, "阀门有效电平"))

    def switch(self, dashboard, on):
        write = dashboard.ToolDOExecute if self.bank == "tool" else dashboard.DOExecute
        _result(write(self.index, self.active_level if on else 1 - self.active_level),
                "ToolDOExecute" if self.bank == "tool" else "DOExecute")


@dataclass(frozen=True)
class Device:
    host: str
    source: int | str | None
    camera_size: tuple[int, int] | None
    user: int
    tool: int
    speed: int
    timeout: float
    suction: Valve
    blow: Valve | None
    transit_speed: int

    @classmethod
    def parse(cls, raw, *, require_camera=True):
        host = raw["host"]
        if not isinstance(host, str) or not host.strip():
            raise ValueError("请填写 Dobot 控制器地址 host")
        source = raw.get("camera_source") if require_camera else None
        usb = type(source) is int and source >= 0
        url = (isinstance(source, str) and urlsplit(source).scheme in ("rtsp", "http", "https")
               and urlsplit(source).hostname)
        if require_camera and not (usb or url):
            raise ValueError("camera_source 应为摄像头编号或实时视频流 URL")
        suction = Valve.parse(raw["suction"])
        blow = Valve.parse(raw["blow"]) if raw.get("blow") is not None else None
        if blow and (suction.bank, suction.index) == (blow.bank, blow.index):
            raise ValueError("吸气和吹气阀门不能共用一个输出")
        timeout = number(raw["command_timeout_s"], "command_timeout_s")
        if timeout <= 0:
            raise ValueError("command_timeout_s 必须大于零")
        size = raw.get("camera_size_px")
        if size is not None and (not isinstance(size, list) or len(size) != 2 or
                                 not all(type(n) is int and n > 0 for n in size)):
            raise ValueError("camera_size_px 应为 [标定图像宽度, 标定图像高度]")
        return cls(host.strip(), source, tuple(size) if size else None,
                   _integer(raw["user_index"], 0, 9, "user_index"),
                   _integer(raw["tool_index"], 0, 9, "tool_index"),
                   _integer(raw["speed_l_percent"], 1, 100, "speed_l_percent"),
                   timeout, suction, blow,
                   _integer(raw.get("transit_speed_l_percent", raw["speed_l_percent"]),
                            1, 100, "transit_speed_l_percent"))


def _result(reply, command):
    # The SDK returns the raw controller string and can return an empty value
    # on socket errors. Match a complete reply, including the echoed command.
    pattern = r"\s*(-?\d+),\s*\{([^{}]*)\},\s*(\w+)\([^;]*\)\s*;\s*"
    match = re.fullmatch(pattern, reply) if isinstance(reply, str) else None
    if not match or match[3].lower() != command.lower():
        raise RuntimeError(f"Dobot {command} 应答无效：{reply!r}")
    if int(match[1]) != 0:
        raise RuntimeError(f"Dobot {command} 返回错误码 {match[1]}")
    return match[2].strip()


def load_sdk(sdk_dir):
    file = Path(sdk_dir) / "dobot_api.py"
    if not file.is_file():
        raise ValueError(f"在 SDK 目录中找不到 {file}")
    spec = importlib.util.spec_from_file_location("armischestra_dobot_sdk", file)
    sdk = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(sdk)
    except ImportError as exc:
        raise RuntimeError(f"Dobot SDK 需要 NumPy 和 Python Tk 支持：{exc}") from exc
    return sdk


class MotionControl:
    """Cooperative cancellation plus a dashboard stop during a blocking move Sync."""

    def __init__(self):
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self._moving = None
        self.stop_error = None

    def check(self):
        if self.cancelled.is_set():
            raise InterruptedError("已请求停止，不再发送后续动作")

    def wait(self, seconds):
        if self.cancelled.wait(seconds):
            self.check()

    def _stop_motion(self):
        if self._moving is not None:
            try:
                _result(self._moving.ResetRobot(), "ResetRobot")
            except Exception as exc:
                self.stop_error = str(exc)
            finally:
                self._moving = None

    def cancel(self):
        self.cancelled.set()
        with self._lock:
            self._stop_motion()

    def sync(self, dashboard, move):
        # Only this window permits a second thread to use the dashboard socket.
        with self._lock:
            self._moving = dashboard
            if self.cancelled.is_set():
                self._stop_motion()
                self.check()
        try:
            _result(move.Sync(), "Sync")
        finally:
            with self._lock:
                self._moving = None
        self.check()

    def update(self, **values):
        pass


class Dobot:

    def __init__(self, dashboard, move, device, control=None):
        self.dashboard = dashboard
        self.move = move
        self.device = device
        self.control = control or MotionControl()
        self.wait = self.control.wait
        self.rotation = None
        self._reachable = set()

    def pose(self):
        fields = _result(self.dashboard.GetPose(), "GetPose").rstrip(",").split(",")
        pose = tuple(float(v) for v in fields)
        # Some MG400 firmware returns XYZR followed by two zero placeholders.
        if len(pose) == 6 and pose[4:] == (0.0, 0.0):
            pose = pose[:4]
        if len(pose) != 4 or not all(math.isfinite(v) for v in pose):
            raise ValueError("GetPose 应返回有限的 X、Y、Z、R")
        self.control.update(pose=pose)
        return pose

    def prepare(self):
        self.control.check()
        self._reachable.clear()
        mode = _result(self.dashboard.RobotMode(), "RobotMode")
        if mode != "5":
            raise RuntimeError(f"控制器须处于已使能且空闲状态，当前 RobotMode={mode}")
        _result(self.dashboard.User(self.device.user), "User")
        _result(self.dashboard.Tool(self.device.tool), "Tool")
        _result(self.move.Sync(), "Sync")
        self.rotation = self.pose()[3]
        self.control.update(mode=mode)

    def read_xy(self):
        x, y, _, _ = self.pose()
        return Point(x, y)

    def move_xyz(self, x, y, z, *, rotation=None, transit=False):
        rotation = self.rotation if rotation is None else rotation
        if rotation is None:
            raise RuntimeError("尚未读取吸盘的初始朝向")
        self.control.check()
        try:
            speed = self.device.transit_speed if transit else self.device.speed
            _result(self.move.MovL(x, y, z, rotation, f"SpeedL={speed}"), "MovL")
            self.control.sync(self.dashboard, self.move)
        except (Exception, KeyboardInterrupt) as exc:
            # A missing reply does not tell us whether the move was accepted.
            # Stop via the independent dashboard channel before ending the show.
            if self.control.cancelled.is_set() and isinstance(exc, InterruptedError):
                raise
            try:
                _result(self.dashboard.ResetRobot(), "ResetRobot")
            except Exception as stop_error:
                raise RuntimeError(f"移动中断，控制器未确认停止：{stop_error}") from exc
            raise

    def check_segment(self, start, end):
        self.check_pose_segment((*start, self.rotation), (*end, self.rotation))

    def check_pose_segment(self, start, end):
        count = max(1, math.ceil(math.dist(start[:3], end[:3]) / 10),
                    math.ceil(abs(start[3] - end[3]) / 10))
        for i in range(count+1):
            self.control.check()
            pose = tuple(start) if i == 0 else tuple(end) if i == count else tuple(
                a+(b-a)*i/count for a,b in zip(start,end))
            # Cache successes only for the exact XYZR and coordinate systems
            # of this prepared connection. Never round a measured pose to fit.
            key = (*pose, self.device.user, self.device.tool)
            if key in self._reachable:
                continue
            reply = self.dashboard.InverseSolution(*pose, self.device.user, self.device.tool)
            try:
                joints = [float(v) for v in _result(reply, "InverseSolution").split(",")]
                if len(joints) != 4 or not all(math.isfinite(v) for v in joints):
                    raise ValueError("关节解无效")
            except (RuntimeError, ValueError) as exc:
                raise ValueError(f"无法确认位姿 {pose} 可达：{exc}") from exc
            self._reachable.add(key)

    def set_pump(self, mode):
        if mode != "release":
            self.control.check()
        if mode not in ("suck", "release", "blow"):
            raise ValueError(f"未知气泵模式 {mode}")
        if mode == "blow" and not self.device.blow:
            raise ValueError("吹气需要配置吹气阀门")
        # Deactivate the opposing valve before energizing a valve.
        if mode == "suck":
            if self.device.blow:
                self.device.blow.switch(self.dashboard, False)
            self.device.suction.switch(self.dashboard, True)
        elif mode == "blow":
            self.device.suction.switch(self.dashboard, False)
            self.device.blow.switch(self.dashboard, True)
        else:
            if self.device.blow:
                self.device.blow.switch(self.dashboard, False)
            self.device.suction.switch(self.dashboard, False)
        self.control.update(pump=mode)


@contextmanager
def frame_stream(source, size=None):
    """Open one stream per stationary observation, never across arm movements."""
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("读取设备摄像头需要 OpenCV") from exc
    capture = cv2.VideoCapture(source)
    try:
        if not capture.isOpened():
            raise RuntimeError("无法打开实时相机")
        if size and isinstance(source, int):
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
        # Drop the first frame from USB/phone startup buffers.
        if not capture.grab():
            raise RuntimeError("实时相机未提供画面")
        def read():
            ok, frame = capture.read()
            if not ok or frame is None:
                raise RuntimeError("实时相机未提供新画面")
            if size and frame.shape[:2] != (size[1], size[0]):
                raise RuntimeError(f"实时画面为 {frame.shape[1]}×{frame.shape[0]}，与标定图像 {size} 不符")
            return frame
        yield read
    finally:
        capture.release()


def fresh_frame(source, size=None):
    with frame_stream(source, size) as read:
        return read()


def check_show(robot, stage, show, calibration, positions, *, start_xyz=None):
    current = robot.pose()[:3] if start_xyz is None else start_xyz

    def check_move(x, y, z):
        nonlocal current
        robot.check_segment(current, (x,y,z))
        current = (x,y,z)

    motion = build_motion(stage, calibration, read_xy=lambda: Point(*current[:2]),
                          move_xyz=check_move, set_pump=lambda mode: None, wait=lambda t: None)
    positions = positions.copy()
    for i, step in enumerate(execution_steps(stage, show), 1):
        if isinstance(step, Move):
            try:
                if step.method == "push":
                    motion.push(positions[step.actor], step.to, step.push_back_mm)
                else:
                    motion.carry(positions[step.actor], step.to, step.via,
                                 pick_layers=step.pick_layers, drop_layers=step.drop_layers)
            except ValueError as exc:
                raise ValueError(f"预检第 {i} 步「{step.actor}」：{exc}") from exc
            positions[step.actor] = step.to
    if show.reset_after_show:
        motion.park(stage.park)


def _is_transit(start, end, high):
    return (end[2] == high and abs(start[2] - high) <= .1
            and abs(start[3] - end[3]) <= .1 and math.dist(start[:2], end[:2]) > .1)


def _place_card(robot, stage, calibration, source, step, start, grip_rotation, *, preview):
    """Use identical position and wrist paths in preflight and on the arm."""
    current = start
    target = step.target
    drop_rotation = grip_rotation + angle_delta(source.angle, target.angle)

    def command(pose):
        nonlocal current
        before = current if preview else robot.pose()
        robot.check_pose_segment(before, pose)
        if not preview:
            transit = _is_transit(before, pose, calibration["arm"]["high_z_mm"])
            robot.move_xyz(*pose[:3], rotation=pose[3], transit=transit)
            actual = robot.pose()
            if math.dist(actual[:3], pose[:3]) > 0.5 or abs(angle_delta(actual[3], pose[3])) > 1:
                raise RuntimeError(f"摆位未到达指定位姿 {pose}，机械臂反馈 {actual}")
        current = pose

    def move_xyz(x, y, z):
        command((x, y, z, current[3]))

    def orient(rotation):
        return lambda: command((*current[:3], rotation))

    motion = build_motion(
        stage, calibration, read_xy=lambda: Point(*current[:2]) if preview else robot.read_xy(),
        move_xyz=move_xyz, set_pump=(lambda mode: None) if preview else robot.set_pump,
        wait=(lambda seconds: None) if preview else robot.wait,
    )
    mapping = motion.arm.mapping
    if mapping.xx * mapping.yy - mapping.xy * mapping.yx < 0:
        raise ValueError("棋盘 XY 到机械臂坐标的标定发生了镜像，请核对标定点顺序")
    motion.carry(source.pickup, target.pickup, pick_layers=step.pick_layers,
                 orient_for_pick=orient(grip_rotation) if grip_rotation != robot.rotation else None,
                 orient_for_drop=orient(drop_rotation) if drop_rotation != grip_rotation else None)
    if drop_rotation != robot.rotation:
        command((*current[:3], robot.rotation))
    motion.park(stage.park)
    return current


def _arrange_one(robot, stage, calibration, source, step, start, *, preview):
    # If the drop angle reaches a wrist limit, pre-rotate the empty cup above
    # the source and make the same relative turn with the card attached.
    delta = angle_delta(source.angle, step.target.angle)
    for grip in dict.fromkeys((robot.rotation, robot.rotation - delta / 2, robot.rotation - delta)):
        try:
            end = _place_card(robot, stage, calibration, source, step, start, grip, preview=True)
            break
        except ValueError as exc:
            failure = exc
    else:
        raise ValueError(f"摆位预检「{step.name}」转动 {delta:.1f}° 失败，{failure}") from failure
    if preview:
        return end
    return _place_card(robot, stage, calibration, source, step, start, grip, preview=False)


def read_status(device, sdk_dir):
    """A one-shot read without setting User, Tool or enabling the controller."""
    settings = Device.parse(device, require_camera=False)
    sdk = load_sdk(sdk_dir)
    with closing(sdk.DobotApiDashboard(settings.host, 29999)) as dashboard:
        dashboard.socket_dobot.settimeout(settings.timeout)
        return dict(mode=_result(dashboard.RobotMode(), "RobotMode"),
                    pose=Dobot(dashboard, None, settings).pose())


def run_dobot(stage, show, calibration, device, sdk_dir, *, lens=None, preflight_only=False,
              initialize=False, initialize_only=False, piles=None, register_only=False,
              monitor=None):
    """Optionally arrange paper cards with vision, then play the fixed show."""
    arrange = initialize or initialize_only or lens is not None
    arm = calibration["arm"]
    if register_only and (lens is None or arm.get("pairs")):
        raise ValueError("单独标定需要镜头档案和未设置映射的配置")
    if piles is not None and lens is None:
        raise ValueError("分层取卡需要 --lens 镜头档案")
    stacks = Piles(stage, arm, piles) if piles is not None else None
    if arrange:
        validate_layout(stage, opening_layout(stage), "开场编排")
    if not initialize_only and not register_only:
        check_landings(stage, show)
        check_push_capability(show, arm.get("contact_push_enabled", False))
        check_stack_setup(stage, show, arm)
    settings = Device.parse(device, require_camera=arrange)

    def read_frame():
        return fresh_frame(settings.source, settings.camera_size)

    if arm["blow_seconds"] and not settings.blow:
        raise ValueError("启用吹气时，请先配置 blow 阀门")
    if not arm.get("pairs") and lens is None:
        raise ValueError("请提供已实测的 arm.pairs，或使用 --lens 建立棋盘到机械臂的 XY 标定")
    # Catch incomplete on-site templates before opening any controller connection.
    if number(arm["high_z_mm"], "arm.high_z_mm") <= number(arm["low_z_mm"], "arm.low_z_mm"):
        raise ValueError("高位 Z 须大于低位 Z")
    for key in ("grip_seconds", "release_seconds", "blow_seconds"):
        if number(arm[key], "arm."+key) < 0:
            raise ValueError(f"arm.{key} 不能为负")
    if not arm.get("pairs"):
        for key in ("tag_height_at_low_mm", "sample_span_mm"):
            if number(calibration.get("auto_xy", {}).get(key), "auto_xy."+key) <= 0:
                raise ValueError(f"请现场核对 auto_xy.{key}")
    else:
        mapping = arm_mapping(arm)
        if mapping.xx * mapping.yy - mapping.xy * mapping.yx <= 0:
            raise ValueError("实测 XY 映射发生镜像，请核对标定点顺序")
    sdk = load_sdk(sdk_dir)
    with ExitStack() as connections:
        def connect(client, port):
            try:
                channel = connections.enter_context(closing(client(settings.host, port)))
            except Exception as exc:
                raise RuntimeError(f"无法连接 Dobot {settings.host}:{port}：{exc}") from exc
            channel.socket_dobot.settimeout(settings.timeout)
            return channel

        robot = Dobot(connect(sdk.DobotApiDashboard, 29999),
                      connect(sdk.DobotApiMove, 30003), settings, monitor)
        robot.prepare()
        if monitor and not preflight_only:
            actual_z = robot.pose()[2]
            if abs(actual_z-arm["high_z_mm"]) > .5:
                raise ValueError(f"当前 Z 为 {actual_z:.2f} mm，设定高位为 {arm['high_z_mm']:g} mm。"
                                 "请先将空载吸盘停在已核对的高位，偏差需在 0.5 mm 内")
        if lens is not None:
            from .registration import StageView, register_xy

            view = StageView(stage, lens, read_frame,
                             burst=lambda: frame_stream(settings.source, settings.camera_size))
            if monitor:
                view.on_capture = monitor.capture
            if not arm.get("pairs"):
                pairs = register_xy(robot, view, arm, calibration["auto_xy"])
                calibration = {**calibration, "arm": {**arm, "pairs": pairs}}
                if register_only:
                    return calibration

        def observe_layout(stacks):
            if lens is not None:
                if monitor:
                    monitor.begin_capture()
                try:
                    layout = view.layout(stacks, partial=bool(monitor and not stacks))
                finally:
                    if monitor:
                        monitor.finish_capture()
                if monitor:
                    monitor.observed(layout)
                    if not stacks and len(layout) != len(stage.actors):
                        raise ValueError("复核缺卡，请检查画面遮挡及纸卡间距")
                return layout
            snapshot = aruco_markers(read_frame())
            camera = build_camera(stage, calibration, lambda: snapshot)
            return read_layout(stage, camera)

        callbacks = dict(cue=monitor.cue, log=monitor.log, on_landing=monitor.landed,
                         on_start=monitor.show_started) if monitor else {}
        return execute_prepared(robot, stage, show, calibration, **callbacks,
                                observe_layout=observe_layout if arrange else None, stacks=stacks,
                                initialize_only=initialize_only, preflight_only=preflight_only)


def execute_prepared(robot, stage, show, calibration, *, observe_layout=None, stacks=None,
                     initialize_only=False, preflight_only=False, cue=print, log=print,
                     on_landing=None, on_start=None):
    """Run the same verified placement and fixed choreography on a prepared driver or a simulator."""
    arm = calibration["arm"]
    arrange = observe_layout is not None

    def preview_show(start):
        if not initialize_only:
            check_show(robot, stage, show, calibration,
                       {name: a.start for name, a in stage.actors.items()}, start_xyz=start[:3])
            log("演前运动学采样预检通过")

    start = robot.pose()
    tolerance = min(stage.tolerance, 1.0)
    planned = []
    if arrange:
        observed = observe_layout(stacks)
        if stacks:
            # A hidden marker has no known pose. Only preview a newly exposed
            # layer after the preceding placement has been verified.
            step = stacks.next_step(observed)
            end = _arrange_one(robot, stage, calibration, observed[step.name], step,
                               start, preview=True)
            preview_show(end)
            log(f"已预检首张顶层「{step.name}」，被遮挡的纸卡将在露出后逐步预检")
            if preflight_only:
                return calibration
            while stacks.pending():
                step = stacks.next_step(observed)
                source = observed[step.name]
                _arrange_one(robot, stage, calibration, source, step, robot.pose(), preview=False)
                stacks.removed(source)
                updated = observe_layout(stacks)
                if not observed.keys() < updated.keys():
                    raise ValueError("分层后未确认新露出的纸卡或已有标记消失，请检查粘连和遮挡")
                verify_placement(step.name, updated[step.name], step.target, tolerance)
                observed = updated
                log(f"顶层「{step.name}」已转正并复核，当前可见 {len(observed)} 张")
            stacks = None
            start = robot.pose()
        predicted = observed.copy()
        planned = plan_layout(stage, predicted, tolerance)
        log(f"识别到全部 {len(observed)} 张纸卡，计划摆放 {len(planned)} 次")
        for step in planned:
            start = _arrange_one(robot, stage, calibration, predicted[step.name], step,
                                 start, preview=True)
            predicted[step.name] = step.target
        log("自动摆位运动学采样预检通过")
    preview_show(start)
    if preflight_only:
        return calibration
    if arrange:
        previous = {name: [] for name in stage.actors}
        for step in planned:
            for attempt in range(2):
                occupied = validate_layout(stage, observed, "当前摆位")
                if not can_place(stage, step.name, step.target, occupied):
                    raise ValueError(f"「{step.name}」的目标位已被挡住，请重新初始化")
                actual = robot.pose()
                source = steady_pick(observed[step.name], previous[step.name])
                log(f"摆放「{step.name}」至 ({step.target.pickup.x:g}, {step.target.pickup.y:g}) mm，"
                    f"转动 {angle_delta(source.angle, step.target.angle):+.1f}°，第 {attempt+1} 次")
                _arrange_one(robot, stage, calibration, source, step, actual, preview=False)
                # Never use earlier observations of a card after picking it up.
                for name, pose in observed.items():
                    previous[name] = [] if name == step.name else (previous[name]+[pose])[-4:]
                observed = observe_layout(stacks)
                if within(observed[step.name], step.target, tolerance):
                    break
            verify_placement(step.name, observed[step.name], step.target, tolerance)
            log(f"「{step.name}」摆位已复核")
        # If a previously verified card drifts outside tolerance, take one new
        # stationary burst. Never merge snapshots or move on the older result.
        goals = opening_layout(stage)
        if planned and any(not within(observed[n], goal, tolerance) for n, goal in goals.items()):
            log("最终位置有偏差，保持停靠并重新复核全场")
            observed = observe_layout(stacks)
        validate_layout(stage, observed, "最终摆位")
        for name, target in goals.items():
            verify_placement(name, observed[name], target, tolerance)
        log("开场摆位完成，所有纸卡均已复核")
    if initialize_only:
        return calibration

    def move_xyz(x, y, z):
        before = robot.pose()
        robot.check_pose_segment(before, (x,y,z,robot.rotation))
        transit = _is_transit(before, (x,y,z,robot.rotation), arm["high_z_mm"])
        robot.move_xyz(x,y,z, transit=transit)
        actual = robot.pose()
        if math.dist(actual[:3], (x,y,z)) > .5 or abs(angle_delta(actual[3], robot.rotation)) > 1:
            raise RuntimeError(f"演出到位复核失败，目标 {(x,y,z,robot.rotation)}，反馈 {actual}")

    motion = build_motion(stage, calibration, read_xy=robot.read_xy,
                          move_xyz=move_xyz, set_pump=robot.set_pump, wait=robot.wait)
    if on_start:
        on_start()
    perform(show, stage, motion=motion, camera=None, cue=cue, wait=motion.wait, on_landing=on_landing)
    if show.reset_after_show:
        motion.park(stage.park)
    return calibration
