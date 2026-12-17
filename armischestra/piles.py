"""Uncover flat piles one card per observation. Never guess Z from marker area."""

from dataclasses import dataclass

from .initialization import (Placement, can_place, find_buffer, footprint, opening_layout,
                             overlaps, read_layout, validate_layout)
from .motion import Point
from .show import number, xy


@dataclass
class Pile:
    lower: Point
    upper: Point
    count: int
    order: tuple[str, ...]

    def contains(self, point):
        return (self.lower.x <= point.x <= self.upper.x and
                self.lower.y <= point.y <= self.upper.y)

    def area(self):
        a, b = self.lower, self.upper
        return (((a.x + b.x)/2, (a.y + b.y)/2), ((1, 0), (0, 1)),
                ((b.x - a.x)/2, (b.y - a.y)/2))

    def covers(self, foot):
        (x, y), axes, halves = foot
        center, _, size = self.area()
        for i, value in enumerate((x, y)):
            radius = sum(abs(axis[i]) * half for axis, half in zip(axes, halves))
            if abs(value - center[i]) + radius > size[i]:
                return False
        return True


class Piles:
    def __init__(self, stage, settings, entries):
        self.stage = stage
        self.thickness = number(settings.get("stack_card_thickness_mm"), "单张厚度")
        clearance = number(settings["high_z_mm"], "高位") - number(settings["low_z_mm"], "低位")
        by_id = {card.marker_id: name for name, card in stage.actors.items()}
        if not isinstance(entries, list) or not entries or self.thickness <= 0:
            raise ValueError("请提供非空纸堆列表及正的单张厚度")
        self.zones = []
        assigned = set()
        for entry in entries:
            lo, hi = (xy(c, "纸堆区域") for c in entry["bounds_mm"])
            stage.check(lo)
            stage.check(hi)
            count = entry["count"]
            if lo.x >= hi.x or lo.y >= hi.y or type(count) is not int or count < 2:
                raise ValueError("纸堆须给出左下、右上坐标和至少两张的数量")
            if clearance <= count * self.thickness:
                raise ValueError("运输高位不足以越过纸堆")
            ids = entry.get("top_to_bottom", [])
            if (not isinstance(ids, list) or any(type(i) is not int or i not in by_id for i in ids)
                    or ids and (len(ids) != count or len(set(ids)) != count or assigned.intersection(ids))):
                raise ValueError("top_to_bottom 应按从上到下的顺序列出本堆所有不同的标记 ID")
            assigned.update(ids)
            pile = Pile(lo, hi, count, tuple(by_id[i] for i in ids))
            if any(overlaps(pile.area(), z.area()) for z in self.zones):
                raise ValueError("纸堆区域不能相互重叠")
            self.zones.append(pile)
        if sum(z.count for z in self.zones) > len(by_id):
            raise ValueError("纸堆张数超过工程纸卡总数")

    def pending(self):
        return any(zone.count > 1 for zone in self.zones)

    def observe(self, camera):
        # Classify in the board plane first, then reproject the top of each pile
        # at its actual height using this same exposure.
        visible = read_layout(self.stage, camera, partial=True)
        tops, heights = {}, {}
        for zone in self.zones:
            inside = [name for name, pose in visible.items() if zone.contains(pose.pickup)]
            if zone.order:
                top = zone.order[0]
                expected = set(zone.order)
                if top not in inside or set(inside) != expected.intersection(visible):
                    raise ValueError(f"纸堆顺序不符或看不到顶层「{top}」")
            elif len(inside) == 1:
                top = inside[0]
            else:
                raise ValueError("无法唯一确认纸堆顶层，请检查遮挡或提供 top_to_bottom")
            tops[top] = zone
            heights[top] = (zone.count - 1) * self.thickness
            for name in inside:
                if name != top:
                    del visible[name]
        if len(visible) + sum(z.count - 1 for z in self.zones) != len(self.stage.actors):
            raise ValueError("堆外纸卡未读齐或纸堆张数不符")
        corrected = read_layout(self.stage, camera, partial=True, heights=heights)
        for name, zone in tops.items():
            visible[name] = corrected[name]
            if not zone.covers(footprint(self.stage.actors[name], visible[name])):
                raise ValueError(f"「{name}」超出纸堆区域")
        for name in visible.keys() - tops.keys():
            foot = footprint(self.stage.actors[name], visible[name])
            if any(overlaps(foot, z.area()) for z in self.zones):
                raise ValueError(f"「{name}」碰到纸堆预留区")
        validate_layout(self.stage, visible, "顶层观测")
        return visible

    def next_step(self, layout):
        goals = opening_layout(self.stage)
        goal_feet = validate_layout(self.stage, goals, "开场编排")
        occupied = validate_layout(self.stage, layout, "顶层观测")
        # Reserve even the invisible parts of lower cards until all stacks are flat.
        occupied.update({("pile", i): zone.area() for i, zone in enumerate(self.zones)})
        buffered = None
        for zone in self.zones:
            if zone.count == 1:
                continue
            name, = [n for n, p in layout.items() if zone.contains(p.pickup)]
            if can_place(self.stage, name, goals[name], occupied):
                return Placement(name, goals[name], zone.count - 1)
            if buffered is None:
                spot = find_buffer(self.stage, name, 0, occupied, goal_feet)
                if spot:
                    buffered = Placement(name, spot, zone.count - 1)
        if buffered is None:
            raise ValueError("纸堆挡住开场位，找不到空闲周转位")
        return buffered

    def removed(self, source):
        zone = next(z for z in self.zones if z.contains(source.pickup))
        zone.count -= 1
        zone.order = zone.order[1:]
