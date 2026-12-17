"""Plan vision-guided setup and verify each card in board coordinates."""

import math
from dataclasses import dataclass
from statistics import median

from .motion import Point
from .show import Move, execution_steps
from .vision import MarkerMissing


@dataclass(frozen=True)
class CardPose:
    pickup: Point
    angle: float = 0


@dataclass(frozen=True)
class Placement:
    name: str
    target: CardPose
    pick_layers: int = 0


def angle_delta(source, target):
    return (target - source + 180) % 360 - 180


def within(actual, target, tolerance):
    return (math.hypot(actual.pickup.x - target.pickup.x, actual.pickup.y - target.pickup.y) <= tolerance
            and abs(angle_delta(actual.angle, target.angle)) <= 3)


def median_pose(poses):
    ref = poses[0].angle
    point = Point(median(p.pickup.x for p in poses), median(p.pickup.y for p in poses))
    angle = ref + median(angle_delta(ref, p.angle) for p in poses)
    return CardPose(point, angle_delta(0, angle))


def steady_pick(current, previous):
    """Damp XY jitter only on a currently visible card that has stayed still."""
    if not previous or any(not within(current, old, .8) for old in previous):
        return current
    prior = median_pose(previous).pickup
    xy = current.pickup
    if math.hypot(prior.x-xy.x, prior.y-xy.y) > .8:
        return current
    return CardPose(Point((xy.x+prior.x)/2, (xy.y+prior.y)/2), current.angle)


def stable_flat_layout(names, sample, *, partial=False, attempts=90):
    """One stationary capture only. Each tag needs three recent, mutually consistent poses."""
    tracks = {name: [] for name in names}
    reason = "纸卡识别不稳定"
    best = {}
    for i in range(attempts):
        try:
            # The caller independently solves all four board anchors on every frame.
            layout = sample()
        except ValueError as exc:
            reason = str(exc)
            continue
        ready = {}
        for name, track in tracks.items():
            track[:] = [(j, p) for j, p in track if i-j < 12]
            if name in layout:
                current = layout[name]
                if any(not within(p, current, 1.0) for _, p in track):
                    track.clear()
                track.append((i, current))
            if len(track) >= 3 and i-track[-1][0] <= 3:
                ready[name] = median_pose([p for _, p in track])
        if len(ready) == len(tracks):
            return ready
        if len(ready) >= len(best):
            best = ready
    if partial and best:
        return best
    missing = "、".join(n for n in tracks if n not in best)
    raise ValueError(f"未取得三帧稳定观测，未复核「{missing}」。{reason}")


def stable_layout(sample, *, attempts=8):
    """Fuse only consistent full observations, never piece a scene together across frames."""
    window = []
    reason = "纸卡位置或角度仍在变化"
    for _ in range(attempts):
        try:
            layout = sample()
        except ValueError as exc:
            reason = str(exc)
            continue
        if not layout:
            reason = "未看到纸卡"
            continue
        if any(old.keys() != layout.keys() or
               any(not within(old[name], pose, 1.0) for name, pose in layout.items())
               for old in window):
            window.clear()
            reason = "纸卡位置、角度或可见编号不稳定"
        window.append(layout)
        if len(window) == 3:
            return {name: median_pose([frame[name] for frame in window]) for name in layout}
    raise ValueError(f"未取得三帧稳定观测，{reason}")


def read_layout(stage, camera, *, partial=False, heights=None):
    layout, missing = {}, []
    tags = camera.markers.read_markers()
    for name in stage.actors:
        try:
            observed = tags
            if heights and heights.get(name):
                marker = stage.actors[name].marker_id
                observed = camera.read_elevated(marker, heights[name])
            pickup, angle = camera.markers.locate_pose(name, observed=observed)
            layout[name] = CardPose(Point(*pickup), angle)
        except MarkerMissing:
            missing.append(name)
    if missing and not partial:
        raise ValueError("请让这些纸卡正面朝上、彼此分开且标记入镜：" + "、".join(missing))
    return layout


def footprint(card, pose):
    if card.size is None or min(card.size.x, card.size.y) <= 0:
        raise ValueError("自动摆位需要每张纸卡的印刷宽高")
    angle = math.radians(pose.angle)
    c, s = math.cos(angle), math.sin(angle)
    dx = card.pickup_offset.x + card.marker_offset.x
    dy = card.pickup_offset.y + card.marker_offset.y
    center = (pose.pickup.x - dx*c + dy*s, pose.pickup.y - dx*s - dy*c)
    return center, ((c, s), (-s, c)), (card.size.x / 2, card.size.y / 2)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _radius(foot, axis):
    _, axes, half_sizes = foot
    return sum(abs(_dot(direction, axis)) * half for direction, half in zip(axes, half_sizes))


def separation(first, second):
    a, axes_a, _ = first
    b, axes_b, _ = second
    delta = (b[0] - a[0], b[1] - a[1])
    return max(abs(_dot(delta, axis)) - _radius(first, axis) - _radius(second, axis)
               for axis in (*axes_a, *axes_b))


def overlaps(first, second, gap=0):
    return separation(first, second) < gap


def _fits(stage, foot):
    center, _, _ = foot
    for dim, axis, bound in ((0, (1, 0), stage.width), (1, (0, 1), stage.height)):
        radius = _radius(foot, axis)
        if not radius <= center[dim] <= bound - radius:
            return False
    return True


def opening_layout(stage):
    return {name: CardPose(card.start) for name, card in stage.actors.items()}


def check_landings(stage, show, *, gap=1):
    """Check every upright landing including reset. Only the explicit discard stack may overlap."""
    occupied = {}
    minimum = math.inf

    def land(name, point, label):
        nonlocal minimum
        foot = footprint(stage.actors[name], CardPose(point))
        if not _fits(stage, foot):
            raise ValueError(f"{label}「{name}」含余量超出棋盘")
        for other, (position, prior) in occupied.items():
            if other == name or point == position == stage.discard_stack:
                continue
            distance = separation(foot, prior)
            if distance < gap:
                raise ValueError(f"{label}「{name}」与「{other}」含余量间隙 {distance:g} mm，至少需要 {gap:g} mm")
            minimum = min(minimum, distance)
        occupied[name] = point, foot

    for name, actor in stage.actors.items():
        land(name, actor.start, "开场")
    for i, step in enumerate(execution_steps(stage, show), 1):
        if isinstance(step, Move):
            land(step.actor, step.to, f"第 {i} 步")
    return minimum


def validate_layout(stage, layout, label):
    feet = {}
    for name, pose in layout.items():
        if not stage.setup_allowed(pose.pickup):
            raise ValueError(f"{label}「{name}」吸点 ({pose.pickup.x:.1f}, {pose.pickup.y:.1f})"
                             " 超出摆位范围，请向棋盘中部移动")
        foot = footprint(stage.actors[name], pose)
        if not _fits(stage, foot):
            raise ValueError(f"{label}「{name}」的纸卡超出棋盘")
        for other, prior in feet.items():
            if overlaps(foot, prior):
                raise ValueError(f"{label}「{name}」与「{other}」重叠")
        feet[name] = foot
    return feet


def can_place(stage, name, target, occupied, *, gap=1):
    proposed = footprint(stage.actors[name], target)
    return stage.setup_allowed(target.pickup) and _fits(stage, proposed) and all(
        name == other or not overlaps(proposed, foot, gap=gap)
        for other, foot in occupied.items())


def plan_layout(stage, initial, tolerance):
    """Fill clear targets first. Use a temporary spot when cards block each other."""
    if initial.keys() != stage.actors.keys():
        raise ValueError("摆位前必须识别全部纸卡")
    goals = opening_layout(stage)
    goal_feet = validate_layout(stage, goals, "开场编排")
    occupied = validate_layout(stage, initial, "当前摆位")
    pending = [name for name in goals if not within(initial[name], goals[name], tolerance)]
    steps, uses = [], {}
    while pending:
        name = next((name for name in pending if can_place(stage, name, goals[name], occupied)), None)
        if name is not None:
            target = goals[name]
            pending.remove(name)
        elif stage.setup_bounds:
            choice = _choose_buffer(stage, pending, occupied, goal_feet, uses)
            if choice is None:
                raise ValueError("未找到可行周转路线，请分散纸卡并在棋盘中间留出空位")
            name, target = choice
            uses[name] = uses.get(name, 0) + 1
        else:
            for name in sorted(pending, key=lambda n: math.prod(occupied[n][2])):
                if name not in uses:
                    target = find_buffer(stage, name, initial[name].angle, occupied, goal_feet)
                    if target is not None:
                        uses[name] = 1
                        break
            else:
                raise ValueError("开场落位被挡住，棋盘上没有足够的临时空位。请把互相挡住的纸卡稍微分开")
        steps.append(Placement(name, target))
        occupied[name] = footprint(stage.actors[name], target)
    return steps


def _buffer_gaps(cx, cy, w, h, other):
    """Vectorized separating-axis test for an upright or quarter-turned candidate."""
    import numpy as np
    (u, v), (a, b), (r, s) = other
    dx, dy = cx-u, cy-v
    return np.maximum.reduce((
        np.abs(dx)-w-r*abs(a[0])-s*abs(b[0]),
        np.abs(dy)-h-r*abs(a[1])-s*abs(b[1]),
        np.abs(a[0]*dx+a[1]*dy)-r-w*abs(a[0])-h*abs(a[1]),
        np.abs(b[0]*dx+b[1]*dy)-s-w*abs(b[0])-h*abs(b[1])))


def _choose_buffer(stage, pending, occupied, goals, uses):
    """Borrow even a future goal when no permanent slot is clear yet."""
    import numpy as np
    lo, hi = stage.setup_bounds
    step = max(2, stage.width/200, stage.height/200)
    x, y = np.meshgrid(np.arange(lo.x+2, hi.x-1.99, step), np.arange(lo.y+2, hi.y-1.99, step))
    park = ((stage.park.x, stage.park.y), ((1, 0), (0, 1)), (25, 25))
    blocked = {n: {other for other, f in occupied.items()
                   if n != other and overlaps(goals[n], f, 1)} for n in pending}
    best = None
    for name in pending:
        affected = {n for n in pending if name in blocked[n]}
        # Limit re-buffering so unsolvable or crowded layouts always terminate.
        if not affected or uses.get(name, 0) >= 3:
            continue
        alone = {n for n in affected if len(blocked[n]) == 1}
        for angle in (0, 90, -90):
            (ox, oy), _, halves = footprint(stage.actors[name], CardPose(Point(0, 0), angle))
            w, h = halves if angle == 0 else halves[::-1]
            if angle and (angle == -90 or w == h) and abs(ox)+abs(oy) < 1e-6:
                continue
            cx, cy = x+ox, y+oy
            gap = np.minimum.reduce((cx-w, stage.width-cx-w, cy-h, stage.height-cy-h))
            gap = np.minimum(gap, _buffer_gaps(cx, cy, w, h, park))
            for other, foot in occupied.items():
                if name != other:
                    gap = np.minimum(gap, _buffer_gaps(cx, cy, w, h, foot))
            viable = gap >= 1.1
            if not np.any(viable):
                continue
            cx, cy, gap = cx[viable], cy[viable], gap[viable]
            freed, cost = np.zeros_like(gap), np.zeros_like(gap)
            for n in pending:
                if n == name:
                    continue
                sep = _buffer_gaps(cx, cy, w, h, goals[n])
                obstruct = sep < 2
                cost += obstruct
                if n in alone:
                    freed += ~obstruct
                gap = np.where(obstruct, gap, np.minimum(gap, sep))
            # Prefer unlocking a move, then fewer blocked slots and wider margins.
            score = 80*freed + 10*(len(affected)-cost) + np.minimum(gap, 6) - 3*uses.get(name, 0)
            idx = int(np.argmax(score))
            if best is None or score[idx] > best[0]:
                pt = Point(float(cx[idx]-ox), float(cy[idx]-oy))
                pose = CardPose(pt, angle)
                if can_place(stage, name, pose, occupied):
                    best = score[idx], name, pose
    return best[1:] if best else None


def find_buffer(stage, name, angle, occupied, goals):
    # Prefer the central rows and leave the edge of the board to the card margins.
    spacing = max(5, min(20, stage.cell / 2), stage.width / 50, stage.height / 50)
    xs = sorted(range(0, math.ceil(stage.width / spacing)), key=lambda i: abs(i*spacing - stage.width/2))
    ys = sorted(range(0, math.ceil(stage.height / spacing)), key=lambda i: abs(i*spacing - stage.height/2))
    obstacles = occupied.copy()
    obstacles.update({(other, "goal"): foot for other, foot in goals.items()})
    if stage.setup_bounds:
        obstacles[("park",)] = ((stage.park.x, stage.park.y), ((1, 0), (0, 1)), (25, 25))
    for gap in (3, 1):
        for j in ys:
            for i in xs:
                pose = CardPose(Point(i*spacing, j*spacing), angle)
                if can_place(stage, name, pose, obstacles, gap=gap):
                    return pose
    return None


def verify_placement(name, actual, target, tolerance):
    if not within(actual, target, tolerance):
        distance = math.hypot(actual.pickup.x - target.pickup.x, actual.pickup.y - target.pickup.y)
        angle = abs(angle_delta(actual.angle, target.angle))
        raise ValueError(f"「{name}」摆位未通过复核，偏差 {distance:.2f} mm、{angle:.1f}°")
