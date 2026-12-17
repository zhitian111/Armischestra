"""Connect a measured stage and synchronous device drivers to the show."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from .motion import AffineMap, HardwareArm, Motion, Point
from .show import Move, Stage, execution_steps, number, perform, xy
from .vision import BoardMap, MarkerCamera, MarkerReader, MarkerSpec, aruco_markers


@dataclass
class BoardCamera:
    markers: MarkerCamera
    read_elevated: Callable | None = None

    def locate(self, actor: str, *, height_mm: float = 0) -> Point:
        observed = None
        if height_mm:
            if self.read_elevated is None:
                raise ValueError("相机未标定叠放高度")
            marker_id = self.markers.specs_by_actor[actor].marker_id
            observed = self.read_elevated(marker_id, height_mm)
        return Point(*self.markers.locate(actor, observed=observed))


def _coordinates(data, key):
    if not isinstance(data.get(key), list):
        raise ValueError(f"请填写 {key} 的四个坐标")
    points = [xy(value, key) for value in data[key]]
    return [(p.x, p.y) for p in points]


def build_camera(stage: Stage, calibration: dict, read_markers: MarkerReader, *, read_elevated=None) -> BoardCamera:
    camera = calibration["camera"]
    mapping = BoardMap.from_corners(
        _coordinates(camera, "corners_px"), _coordinates(camera, "corners_mm")
    )
    specs = {
        name: MarkerSpec(actor.marker_id, (actor.pickup_offset.x, actor.pickup_offset.y))
        for name, actor in stage.actors.items()
    }
    return BoardCamera(MarkerCamera(mapping, specs, read_markers), read_elevated)


def arm_mapping(settings):
    return AffineMap.fit(
        (xy(pair["board_mm"], "board_mm"), xy(pair["arm_mm"], "arm_mm"))
        for pair in settings["pairs"]
    )


def build_motion(stage, calibration, *, read_xy, move_xyz, set_pump, wait=time.sleep):
    settings = calibration["arm"]
    arm = HardwareArm(
        arm_mapping(settings), high_z=settings["high_z_mm"], low_z=settings["low_z_mm"],
        read_xy=read_xy, move_xyz=move_xyz, set_pump=set_pump,
    )
    return Motion(
        arm, stage.width, stage.height, wait=wait, grip_seconds=settings["grip_seconds"],
        release_seconds=settings["release_seconds"], blow_seconds=settings["blow_seconds"],
        contact_push_enabled=settings.get("contact_push_enabled", False),
        stack_card_thickness_mm=settings.get("stack_card_thickness_mm") or 0,
    )


def check_stack_setup(stage, show, settings):
    if stage.discard_stack is None:
        return
    thickness = number(settings.get("stack_card_thickness_mm"), "实测血块单层厚度 arm.stack_card_thickness_mm")
    if thickness <= 0:
        raise ValueError("请填写实测血块单层厚度 arm.stack_card_thickness_mm")
    layers = max((step.drop_layers for step in execution_steps(stage, show)
                  if isinstance(step, Move)), default=0)
    high = number(settings["high_z_mm"], "high_z_mm")
    low = number(settings["low_z_mm"], "low_z_mm")
    if high <= low + (layers + 1) * thickness:
        raise ValueError("运输高位须高于最高叠层的吸放高度")


def run_hardware(stage, show, calibration, *, read_xy, move_xyz, set_pump,
                 read_frame, cue, wait=time.sleep):
    """read_frame supplies one fresh, calibrated-view image per observation."""
    if stage.discard_stack is not None:
        raise ValueError("实时相机回调未标定叠放高度。请使用固定坐标的 Dobot 演出模式")
    camera = build_camera(stage, calibration, lambda: aruco_markers(read_frame()))
    motion = build_motion(stage, calibration, read_xy=read_xy, move_xyz=move_xyz,
                          set_pump=set_pump, wait=wait)
    perform(show, stage, motion=motion, camera=camera, cue=cue, wait=wait,
            occlusion_clearance_mm=calibration["camera"].get("occlusion_clearance_mm"))
