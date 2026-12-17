"""Compare the planned tool path against a manually surveyed board."""

from .motion import Motion, Point
from .show import Move, execution_steps, xy


def read_survey(raw, stage):
    if xy(raw["size_mm"], "size_mm") != Point(stage.width, stage.height):
        raise ValueError("测绘表和工程的棋盘尺寸不一致")
    layers = {}
    for level in ("high", "low"):
        layer = layers[level] = {}
        for status in ("reachable", "blocked"):
            rectangles = layer[status] = []
            regions = raw[level][status]
            if not isinstance(regions, list):
                raise ValueError(f"{level}.{status} 应为区域列表")
            for corners in regions:
                if not isinstance(corners, list) or len(corners) != 2:
                    raise ValueError("区域应写为 [[左下 X, 左下 Y], [右上 X, 右上 Y]]")
                lower, upper = (xy(p, f"{level}.{status}") for p in corners)
                stage.check(lower)
                stage.check(upper)
                if lower.x >= upper.x or lower.y >= upper.y:
                    raise ValueError("区域的右上角必须在左下角的右上方")
                rectangles.append((lower, upper))
    return layers


def _intersection(source, target, rectangle):
    """Return the parameter interval where the closed segment meets a rectangle."""
    lower, upper = rectangle
    start, end = 0.0, 1.0
    for a, b, lo, hi in ((source.x, target.x, lower.x, upper.x),
                         (source.y, target.y, lower.y, upper.y)):
        if a == b:
            if not lo <= a <= hi:
                return None
            continue
        bounds = sorted(((lo - a) / (b - a), (hi - a) / (b - a)))
        start, end = max(start, bounds[0]), min(end, bounds[1])
        if start > end:
            return None
    return start, end


def segment_status(layer, start, end):
    if any(_intersection(start, end, box) is not None for box in layer["blocked"]):
        return "触及死区"
    intervals = sorted(hit for box in layer["reachable"]
                       if (hit := _intersection(start, end, box)) is not None)
    covered = 0.0
    for left, right in intervals:
        if left > covered:
            break
        covered = max(covered, right)
        if covered >= 1:
            return None
    return "经过未确认区域"


class _ToolPath:
    def __init__(self):
        self.position = None
        self.level = "high"
        self.segments = []

    def move_xy(self, x, y):
        target = Point(x, y)
        self.segments.append((self.level, self.position or target, target))
        self.position = target

    def push_xy(self, x, y, *, object_at):
        self.move_xy(x, y)

    def set_height(self, level, *, offset_mm=0):
        if self.position is not None and level != self.level:
            self.segments.append((level, self.position, self.position))
        self.level = level

    def pump(self, mode):
        pass


def check_routes(stage, show, layers):
    path = _ToolPath()
    motion = Motion(path, stage.width, stage.height, wait=lambda _: None)
    positions = {name: actor.start for name, actor in stage.actors.items()}
    plans = [("备用停靠点", [("high", stage.park, stage.park)])]
    for index, step in enumerate(execution_steps(stage, show), 1):
        if not isinstance(step, Move):
            continue
        source = positions[step.actor]
        path.segments = []
        if step.method == "push":
            motion.push(source, step.to, step.push_back_mm)
        else:
            motion.carry(source, step.to, via=step.via)
        positions[step.actor] = step.to
        plans.append((f"第 {index} 步「{step.actor}」", path.segments))

    for label, segments in plans:
        for level, start, end in dict.fromkeys(segments):
            status = segment_status(layers[level], start, end)
            if status:
                height = "高位" if level == "high" else "低位"
                yield (f"{label} {height} {status} "
                       f"({start.x:g}, {start.y:g}) → ({end.x:g}, {end.y:g}) mm")


def survey_svg(stage, layers):
    """Draw two reference maps using the coordinates of the existing checkerboard."""
    w, h, cell = stage.width, stage.height, stage.cell
    gap = 24
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {2*w+3*gap:g} {h+66:g}"'
             ' font-family="sans-serif" font-size="8" fill="#222">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<text x="24" y="15" font-size="10">棋盘测绘　绿：已确认可达　红：已知死区　灰：未确认</text>']
    for i, (level, title) in enumerate((("high", "高位"), ("low", "低位"))):
        left, top = gap + i * (w + gap), 36
        parts.append(f'<g transform="translate({left:g} {top:g})">')
        parts.append(f'<text y="-6" font-size="9">{title}</text>')
        parts.append(f'<rect width="{w:g}" height="{h:g}" fill="#e1e4e7"/>')
        for status, color in (("reachable", "#a6d5ab"), ("blocked", "#eeb0a6")):
            for lower, upper in layers[level][status]:
                parts.append(f'<rect x="{lower.x:g}" y="{h-upper.y:g}" width="{upper.x-lower.x:g}"'
                             f' height="{upper.y-lower.y:g}" fill="{color}"/>')
        # Cap line density while keeping the overlay aligned with the existing grid.
        spacing = cell * max(1, round(max(w, h) / cell / 40))
        for col in range(1, int(w / spacing) + 1):
            x = col * spacing
            parts.append(f'<path d="M{x:g} 0V{h:g}" stroke="#7e878c" stroke-width=".35"/>')
            if col % 3 == 0 and x < w - 12:
                parts.append(f'<text x="{x:g}" y="{h+11:g}" text-anchor="middle">{x:g}</text>')
        for row in range(1, int(h / spacing) + 1):
            y = h - row * spacing
            parts.append(f'<path d="M0 {y:g}H{w:g}" stroke="#7e878c" stroke-width=".35"/>')
            if row % 3 == 0 and y > 8:
                parts.append(f'<text x="-3" y="{y+2:g}" text-anchor="end">{row*spacing:g}</text>')
        parts.append(f'<text y="{h+11:g}">(0, 0)</text><text x="{w:g}" y="{h+11:g}"'
                     f' text-anchor="end">X → {w:g} mm</text><text x="{w:g}" y="-6"'
                     f' text-anchor="end">Y ↑ {h:g} mm</text>')
        for actor in stage.actors.values():
            x, y = actor.start.x, h - actor.start.y
            parts.append(f'<circle cx="{x:g}" cy="{y:g}" r="1.7" fill="#222"/>'
                         f'<text x="{x+3:g}" y="{y-2:g}" font-size="6">{actor.marker_id}</text>')
        parts.append('</g>')
    parts.append('</svg>')
    return "\n".join(parts) + "\n"
