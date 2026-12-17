"""Single local operator session shared by the editor's browser tabs."""
import base64
import hashlib
import ipaddress
import json
import threading
import time
from collections import deque
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from .dobot import Device, MotionControl, frame_stream, read_status, run_dobot
from .hardware import arm_mapping
from .initialization import plan_layout
from .project import EXAMPLES, ROOT, parse_project, rehearse
from .show import Move, execution_steps, load_json, number
from .vision import aruco_markers

LAB = ROOT / "lab.local"
SDK = ROOT.parent / "TCP-IP-4Axis-Python"
ACTIONS = {"preview", "scan", "status", "register", "preflight", "arrange", "perform", "full"}
MOTION = {"register", "arrange", "perform", "full"}
VISION = {"register", "arrange", "full", "preview", "scan"}


def _first(*paths):
    return next((p for p in paths if p.is_file()), paths[-1])


def _local_ip(host):
    addr = ipaddress.IPv4Address(host)
    if not any(addr in ipaddress.ip_network(net) for net in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")):
        raise ValueError("请使用本机或局域网内的 IPv4 地址")


def validate_settings(config):
    dev, hw = config["device"], config["hardware"]
    device = Device.parse(dev, require_camera=dev.get("camera_source") is not None)
    _local_ip(device.host)
    if isinstance(device.source, str):
        url = urlsplit(device.source)
        if url.username or url.password or url.fragment or url.port == 0:
            raise ValueError("请使用不带账号密码的视频流地址")
        _local_ip(url.hostname)
    if device.timeout > 60:
        raise ValueError("控制器超时不能超过 60 秒")
    arm = hw["arm"]
    if number(arm["high_z_mm"], "高位 Z") <= number(arm["low_z_mm"], "低位 Z"):
        raise ValueError("请检查高低位 Z")
    for key in ("grip_seconds", "release_seconds", "blow_seconds"):
        if not 0 <= number(arm[key], key) <= (.04 if key == "blow_seconds" else 60):
            raise ValueError(f"请检查 {key} 的等待时间，短吹最多 0.04 秒")
    if arm["blow_seconds"] and not device.blow:
        raise ValueError("缺少吹气阀配置")
    if number(arm["stack_card_thickness_mm"], "纸厚") <= 0:
        raise ValueError("请检查单张厚度")
    for key in ("tag_height_at_low_mm", "sample_span_mm"):
        value = hw.get("auto_xy", {}).get(key)
        if value is not None and number(value, key) <= 0:
            raise ValueError(f"{key} 必须大于零")
    if arm.get("pairs"):
        mapping = arm_mapping(arm)
        if mapping.xx*mapping.yy <= mapping.xy*mapping.yx:
            raise ValueError("XY 映射镜像，请检查点位顺序")


def _revision(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _image(raw, tags, size):
    return dict(url="data:image/jpeg;base64,"+base64.b64encode(raw).decode(),
                tags=tags, size=size)


def describe(stage, layout):
    return {a.marker_id: dict(xy=[pose.pickup.x, pose.pickup.y], angle=pose.angle,
                              inside=stage.setup_allowed(pose.pickup))
            for n, a in stage.actors.items() if (pose := layout.get(n)) is not None}


def archive_view(project, archive):
    """Keep the individual exposure and multi-frame measurements separate."""
    import cv2
    import numpy as np
    from .acceptance import camera_summary, decoded_rows
    from .registration import StageView
    jpg = (archive / "phone-board-test.jpg").read_bytes()
    frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    tags = aruco_markers(frame)
    image = _image(jpg, tags, frame.shape[1::-1])
    result = dict(image=image, cards={}, label="留存照片")
    if project.stage != parse_project(load_json(EXAMPLES/"schrade-lab.armischestra.json")).stage:
        result["notice"] = "当前舞台与归档不同，仅展示原始码框"
        return result
    view = StageView(project.stage, load_json(archive/"lens.local.json"))
    sessions, counts = decoded_rows(load_json(archive/"phone-observations.local.json"), view)
    layout, stats = camera_summary(project.stage, sessions)
    result.update(cards=describe(project.stage, layout), counts=counts, stats=stats)
    return result


def simulate(project, archive):
    """Replay the measured-noise scenario for the lab project. No device access."""
    standard = parse_project(load_json(EXAMPLES/"schrade-lab.armischestra.json"))
    if (project.stage != standard.stage or project.show != standard.show
            or not (archive/"phone-observations.local.json").exists()):
        return dict(events=rehearse(project.stage, project.show).events, label="工程预演 · 从开场位开始")
    from .acceptance import (RecordedNoise, TableDriver, camera_summary, decoded_rows,
                             flat_scene, run_case)
    from .registration import StageView
    stage = project.stage
    rows = load_json(archive/"phone-observations.local.json")
    sessions, _ = decoded_rows(rows, StageView(stage, load_json(archive/"lens.local.json")))
    observed, _ = camera_summary(stage, sessions)
    setup = load_json(EXAMPLES/"schrade-flat.json")
    initial, sources = flat_scene(stage, setup, observed)
    driver = TableDriver(stage, initial, setup)
    run = run_case(project, setup, driver, RecordedNoise(driver, sources, observed, sessions[0], 0))
    return dict(events=driver.sim.events, label="模拟散放 · 实拍抖动", result=run)


class Job(MotionControl):
    def __init__(self, seq, action, project):
        super().__init__()
        self.project = project
        self.guard = threading.Lock()
        self.messages = deque(maxlen=60)
        self.data = dict(id=seq, action=action, state="running", title=project.show.title,
                         image_id=0, board_mm=[project.stage.width, project.stage.height])
        self.image = None
        self.last_frame = None
        self.last_sent = 0
        self.mapping = None
        self.layers = {}
        self.moves = sum(isinstance(s, Move) for s in execution_steps(project.stage, project.show))
        self.done = 0

    def update(self, **values):
        if "pose" in values and self.mapping:
            m = self.mapping
            x, y = values["pose"][0]-m.tx, values["pose"][1]-m.ty
            det = m.xx*m.yy-m.xy*m.yx
            values["cup"] = [(x*m.yy-y*m.xy)/det, (y*m.xx-x*m.yx)/det]
        with self.guard:
            self.data.update(values)

    def snapshot(self, image_id=None):
        with self.guard:
            result = dict(self.data, logs=list(self.messages))
            if self.image and image_id != f"{self.data['id']}-{self.data['image_id']}":
                result["image"] = self.image
            return result

    def log(self, message):
        with self.guard:
            self.messages.append([time.strftime("%H:%M:%S"), str(message)])

    def cue(self, message):
        self.check()
        self.update(cue=message)
        self.log(message)

    def landed(self, index, step, positions):
        self.done += 1
        self.layers[self.project.stage.actors[step.actor].marker_id] = step.drop_layers
        self.update(progress=[self.done, self.moves], actor=step.actor, layers=self.layers.copy(),
                    phase="自动归位" if index > len(self.project.show.steps) else "固定演出",
                    predicted={self.project.stage.actors[n].marker_id: [p.x, p.y]
                               for n, p in positions.items()})
        self.log(f"{self.done}/{self.moves}  {step.actor}  →  ({step.to.x:g}, {step.to.y:g}) mm")

    def show_started(self):
        self.check()
        self.update(phase="固定演出", progress=[0, self.moves],
                    predicted={a.marker_id: [a.start.x, a.start.y]
                               for a in self.project.stage.actors.values()})

    def begin_capture(self):
        self.check()
        self.update(cards={}, phase="视觉复核")
        self.last_frame = None

    def capture(self, frame, tags):
        self.check()
        self.last_frame = frame, tags
        if time.monotonic()-self.last_sent >= .25:
            self.finish_capture()

    def finish_capture(self):
        if self.last_frame is None:
            return
        import cv2
        frame, tags = self.last_frame
        self.last_frame = None
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 84])
        if ok:
            image = _image(jpg.tobytes(), tags, frame.shape[1::-1])
            image["at"] = time.strftime("%H:%M:%S")
            with self.guard:
                self.image = image
                self.data["image_id"] += 1
            self.last_sent = time.monotonic()

    def observed(self, layout):
        self.check()
        self.update(cards=describe(self.project.stage, layout))
        self.log(f"稳定定位 {len(layout)} / {len(self.project.stage.actors)} 张纸卡")

    def scan(self, device, lens):
        from .registration import StageView
        settings = Device.parse(device)
        stage = self.project.stage
        view = StageView(stage, lens, burst=lambda: frame_stream(settings.source, settings.camera_size))
        view.on_capture = self.capture
        self.begin_capture()
        try:
            if self.data["action"] == "preview":
                self.update(phase="相机取景")
                with view.burst() as read:
                    while True:
                        self.check()
                        frame = read()
                        self.capture(frame, aruco_markers(frame))
            layout = view.layout(partial=True)
        finally:
            self.finish_capture()
        self.observed(layout)
        if len(layout) != len(stage.actors):
            raise ValueError("还有纸卡未稳定定位，请查看缺码并调整取景")
        plan = plan_layout(stage, layout, min(stage.tolerance, 1))
        self.update(plan=[dict(id=stage.actors[s.name].marker_id,
                               to=[s.target.pickup.x, s.target.pickup.y]) for s in plan])
        self.log(f"预计摆放 {len(plan)} 次，尚未做实机逆解检查")


class Console:
    def __init__(self, folder=LAB, sdk=SDK):
        self.folder, self.sdk = Path(folder), Path(sdk)
        self.archive = self.folder/"archive"
        self.saved = self.folder/"console.local.json"
        self.lens = _first(ROOT/"lens.local.json", self.archive/"lens.local.json")
        self.lock = threading.RLock()
        self.job = None
        self.sequence = 0
        self.thread = None

    def config(self):
        if self.saved.exists():
            return load_json(self.saved)
        device = _first(self.folder/"device.draft.local.json", ROOT/"dobot.local.json",
                        EXAMPLES/"dobot.template.json")
        hardware = _first(self.folder/"hardware.measured.local.json", ROOT/"hardware.fixed.local.json",
                          self.folder/"hardware.draft.local.json", ROOT/"hardware.auto.local.json",
                          EXAMPLES/"hardware.auto.template.json")
        return dict(device=load_json(device), hardware=load_json(hardware))

    def settings(self):
        with self.lock:
            cfg = self.config()
            return dict(config=cfg, revision=_revision(cfg), saved=self.saved.exists(),
                        sdk=(self.sdk/"dobot_api.py").is_file(), lens=self.lens.is_file(),
                        photo=(self.archive/"phone-board-test.jpg").is_file())

    def _write(self, cfg):
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.saved.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False, allow_nan=False)+"\n", encoding="utf-8")
        tmp.replace(self.saved)

    def _idle(self, revision):
        if self.job and self.job.snapshot()["state"] in ("running", "stopping"):
            raise ValueError("已有任务正在执行")
        cfg = self.config()
        if _revision(cfg) != revision:
            raise ValueError("控制配置已改变，请重新载入后核对")
        return cfg

    def save(self, body):
        with self.lock:
            old = self._idle(body.get("revision"))
            cfg = body["config"]
            validate_settings(cfg)
            pairs = cfg["hardware"]["arm"].get("pairs")
            if pairs and pairs == old["hardware"]["arm"].get("pairs") and (
                    any(cfg["device"][k] != old["device"][k] for k in ("host","user_index","tool_index"))
                    or old.get("board_mm") and cfg.get("board_mm") != old["board_mm"]):
                raise ValueError("坐标系、设备或棋盘尺寸改变后，请清空旧映射并重新标定")
            self._write(cfg)
            return self.settings()

    def snapshot(self, image_id=None, *, resume=False):
        with self.lock:
            if not self.job:
                return dict(id=0, state="idle", logs=[])
            data = self.job.snapshot(image_id)
            if resume and data["state"] in ("running", "stopping"):
                data["project"] = self.job.document
            return data

    def start(self, request):
        action = request["action"]
        if action not in ACTIONS:
            raise ValueError("未知控制操作")
        project = parse_project(request["project"])
        with self.lock:
            cfg = self._idle(request.get("revision"))
            if request.get("last") != self.sequence:
                raise ValueError("任务已更新，请刷新控制台")
            if action in MOTION | {"preflight"}:
                if request.get("confirmed") != action:
                    raise ValueError("请在本机核对操作和现场条件")
                validate_settings(cfg)
                pairs = cfg["hardware"]["arm"].get("pairs")
                if action != "register" and not pairs:
                    raise ValueError("未建立实测 XY 映射，请先标定或填写实测点")
                if action != "register" and pairs and cfg.get("board_mm") and cfg["board_mm"] != [project.stage.width, project.stage.height]:
                    raise ValueError("棋盘尺寸已变，请重新标定")
            job = Job(self.sequence+1, action, project)
            job.document = request["project"]
            self.sequence += 1
            self.job = job
            self.thread = threading.Thread(target=self._run, args=(job, cfg), name="stage-operator")
            self.thread.start()
            return job.snapshot()

    def stop(self, seq):
        with self.lock:
            job = self.job
            if not job or seq != self.sequence:
                raise ValueError("任务编号已变化，请刷新控制台")
            with job.guard:
                if job.data["state"] == "running":
                    job.data["state"] = "stopping"
                    job.cancelled.set()
        if job.cancelled.is_set():
            job.cancel()
        return job.snapshot()

    def close(self):
        if self.job:
            self.stop(self.sequence)
            self.thread.join()

    def _run(self, job, config):
        action = job.data["action"]
        device, hw = config["device"], config["hardware"]
        stage = job.project.stage
        error = None
        try:
            job.check()
            if action in ("preview", "scan"):
                job.scan(device, load_json(self.lens))
            elif action == "status":
                job.update(**read_status(device, self.sdk))
                job.log("已读取控制器模式和当前位姿，未切换坐标系")
            else:
                job.update(phase="连接控制器")
                lens = load_json(self.lens) if action in VISION else None
                if action == "register":
                    hw = deepcopy(hw)
                    hw["arm"].pop("pairs", None)
                    job.update(phase="高位标定")
                else:
                    job.update(phase="路线预检")
                    job.mapping = arm_mapping(hw["arm"])
                result = run_dobot(stage, job.project.show, hw, device, self.sdk, lens=lens,
                                   preflight_only=action == "preflight", initialize_only=action == "arrange",
                                   register_only=action == "register", monitor=job)
                if action == "register":
                    job.finish_capture()
                    with self.lock:
                        job.check()
                        self._write(dict(device=device, hardware=result, board_mm=[stage.width, stage.height]))
                    job.log("实测 XY 映射已通过复核并保存")
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            with job.guard:
                if job.stop_error:
                    error = "控制器未确认停止，请立即检查现场并使用实体急停。" + job.stop_error
                elif job.cancelled.is_set():
                    error = None
                state = "failed" if error else "cancelled" if job.cancelled.is_set() else "done"
                job.data.update(state=state, error=error)
                if error:
                    job.messages.append([time.strftime("%H:%M:%S"), error])
