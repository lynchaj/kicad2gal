from __future__ import annotations

import math

Point = tuple[float, float]


def snap_point(x: float, y: float, precision: int = 3) -> Point:
    """Rounds coordinates to avoid floating-point drift on KiCad grid points."""
    return (round(x, precision), round(y, precision))


def transform_pin_to_sheet(
    pin_x: float,
    pin_y: float,
    sym_x: float,
    sym_y: float,
    angle_deg: float,
    mirror_x: bool = False,
    mirror_y: bool = False,
) -> Point:
    """Transforms a lib_symbol pin coordinate into KiCad sheet coordinates."""
    lx = -pin_x if mirror_y else pin_x
    ly = -pin_y if mirror_x else pin_y

    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rx = lx * cos_a - ly * sin_a
    ry = lx * sin_a + ly * cos_a

    return snap_point(sym_x + rx, sym_y - ry)


def _point_on_segment(pt: Point, a: Point, b: Point, tol: float = 0.05) -> bool:
    if max(abs(a[0]), abs(a[1]), abs(b[0]), abs(b[1])) > 500:
        tol = 2.0
    px, py = pt
    ax, ay = a
    bx, by = b
    if px < min(ax, bx) - tol or px > max(ax, bx) + tol:
        return False
    if py < min(ay, by) - tol or py > max(ay, by) + tol:
        return False
    dx, dy = bx - ax, by - ay
    seg_len = math.hypot(dx, dy)
    if seg_len < 1e-6:
        return math.hypot(px - ax, py - ay) <= tol
    dist = abs(dy * px - dx * py + bx * ay - by * ax) / seg_len
    return dist <= tol


class ConnectivityGraph:
    """Disjoint-set (Union-Find) resolver with 2D spatial wire indexing."""

    _CELL = 500.0

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._labels: dict[str, set[str]] = {}
        self._global_labels: dict[str, set[str]] = {}
        self._wire_grid: dict[tuple[int, int], list[tuple[Point, Point]]] = {}
        self._snapped: set[str] = set()

    def find(self, node: str) -> str:
        if node not in self._parent:
            self._parent[node] = node
            return node
        while self._parent[node] != node:
            self._parent[node] = self._parent[self._parent[node]]
            node = self._parent[node]
        return node

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        self._parent[rb] = ra
        if rb in self._labels:
            self._labels.setdefault(ra, set()).update(self._labels.pop(rb))
        if rb in self._global_labels:
            self._global_labels.setdefault(ra, set()).update(self._global_labels.pop(rb))

    def add_wire(self, p1: Point, p2: Point) -> None:
        self.union(self.pt_key(p1), self.pt_key(p2))
        tol = 2.0 if max(abs(p1[0]), abs(p1[1]), abs(p2[0]), abs(p2[1])) > 500 else 0.05
        x0 = int(math.floor((min(p1[0], p2[0]) - tol) / self._CELL))
        x1 = int(math.floor((max(p1[0], p2[0]) + tol) / self._CELL))
        y0 = int(math.floor((min(p1[1], p2[1]) - tol) / self._CELL))
        y1 = int(math.floor((max(p1[1], p2[1]) + tol) / self._CELL))
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                self._wire_grid.setdefault((cx, cy), []).append((p1, p2))

    def _snap_to_wires(self, pt: Point) -> None:
        key = self.pt_key(pt)
        if key in self._snapped:
            return
        self._snapped.add(key)
        cell = (int(math.floor(pt[0] / self._CELL)), int(math.floor(pt[1] / self._CELL)))
        for w1, w2 in self._wire_grid.get(cell, ()):
            if _point_on_segment(pt, w1, w2):
                self.union(key, self.pt_key(w1))

    def add_local_label(self, pt: Point, name: str) -> None:
        self._snap_to_wires(pt)
        root = self.find(self.pt_key(pt))
        self._labels.setdefault(root, set()).add(name)

    def add_global_label(self, pt: Point, name: str) -> None:
        self._snap_to_wires(pt)
        root = self.find(self.pt_key(pt))
        self._global_labels.setdefault(root, set()).add(name)

    def resolve_net_name(self, pt: Point, sheet_prefix: str) -> str:
        self._snap_to_wires(pt)
        root = self.find(self.pt_key(pt))
        globals_found = sorted(self._global_labels.get(root, ()))
        if globals_found:
            return globals_found[0]

        locals_found = sorted(self._labels.get(root, ()))
        if locals_found:
            return f"{sheet_prefix}:{locals_found[0]}" if sheet_prefix else locals_found[0]

        return f"Net-({root.replace(',', '_')})"

    @staticmethod
    def pt_key(pt: Point) -> str:
        return f"{pt[0]:.3f},{pt[1]:.3f}"
