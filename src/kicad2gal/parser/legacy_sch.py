from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from kicad2gal.models import (
    ComponentUnit,
    Net,
    PhysicalComponent,
    PinConnection,
    VoltageDomain,
)
from kicad2gal.parser.geometry import ConnectivityGraph, Point, snap_point

@dataclass
class LegacyPinDef:
    number: str
    name: str
    x: float
    y: float
    unit: int
    etype: str

@dataclass
class LegacySymbolDef:
    name: str
    pins: list[LegacyPinDef] = field(default_factory=list)

def load_legacy_cache_libs(root_dir: Path) -> dict[str, LegacySymbolDef]:
    """Parses all *-cache.lib (and *.lib) files in the project folder for pin geometry."""
    symbols: dict[str, LegacySymbolDef] = {}
    lib_files = sorted(root_dir.glob("*-cache.lib")) + sorted(root_dir.glob("*.lib"))
    seen: set[Path] = set()
    for lib_path in lib_files:
        if lib_path in seen or not lib_path.is_file():
            continue
        seen.add(lib_path)
        _parse_lib_file(lib_path, symbols)
    return symbols

def _parse_lib_file(lib_path: Path, symbols: dict[str, LegacySymbolDef]) -> None:
    cur: LegacySymbolDef | None = None
    in_draw = False
    for raw_line in lib_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("DEF "):
            parts = line.split()
            if len(parts) >= 2:
                sym_name = parts[1].lstrip("~")
                cur = LegacySymbolDef(name=sym_name)
                in_draw = False
        elif line == "DRAW" and cur is not None:
            in_draw = True
        elif line == "ENDDRAW":
            in_draw = False
        elif line == "ENDDEF" and cur is not None:
            symbols[cur.name] = cur
            symbols[cur.name.upper()] = cur
            cur = None
        elif in_draw and cur is not None and line.startswith("X "):
            # X name num x y length orientation sizenum sizename unit convert etype [shape]
            parts = line.split()
            if len(parts) >= 12:
                pname = "" if parts[1] == "~" else parts[1]
                pnum = parts[2]
                px = float(parts[3])
                py = float(parts[4])
                unit = int(parts[9]) if parts[9].isdigit() else 1
                etype = parts[11]
                cur.pins.append(LegacyPinDef(number=pnum, name=pname, x=px, y=py, unit=unit, etype=etype))

def _transform_legacy_pin(
    px: float,
    py: float,
    cx: float,
    cy: float,
    matrix: tuple[int, int, int, int],
) -> Point:
    """Applies KiCad 4/5 2x2 transformation matrix [a, b, c, d] in mils."""
    a, b, c, d = matrix
    # In KiCad 4/5 .sch, symbol Y is +up while sheet Y is +down, transformed via [a b; c d]
    sx = cx + (a * px + b * py)
    sy = cy + (c * px + d * py)
    return snap_point(sx, sy, precision=1)

@dataclass
class _LegacyPlacement:
    ref: str
    value: str
    lib_id: str
    footprint: str
    unit: int
    x: float
    y: float
    matrix: tuple[int, int, int, int]
    sheet_prefix: str

def parse_legacy_sch_project(root_sch: Path) -> tuple[str, dict[str, PhysicalComponent], dict[str, Net], list[Path]]:
    """Parses a KiCad 4/5 .sch root schematic and all hierarchical sub-sheets."""
    root_dir = root_sch.parent
    lib_symbols = load_legacy_cache_libs(root_dir)
    conn = ConnectivityGraph()
    placements: list[_LegacyPlacement] = []
    no_connects: set[Point] = set()
    visited_sheets: list[Path] = []

    def walk_sheet(sch_path: Path, prefix: str) -> None:
        resolved = sch_path.resolve()
        if resolved in visited_sheets or not resolved.exists():
            return
        visited_sheets.append(resolved)
        lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        sheet_local_anchors: dict[str, Point] = {}
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            if line == "Wire Wire Line" and i + 1 < len(lines):
                coords = lines[i + 1].strip().split()
                if len(coords) >= 4:
                    p1 = snap_point(float(coords[0]), float(coords[1]), precision=1)
                    p2 = snap_point(float(coords[2]), float(coords[3]), precision=1)
                    conn.add_wire(p1, p2)
                i += 2
                continue
            if line.startswith("Connection ~ "):
                parts = line.split()
                if len(parts) >= 4:
                    pt = snap_point(float(parts[2]), float(parts[3]), precision=1)
                    conn._snap_to_wires(pt)
                i += 1
                continue
            if line.startswith("NoConn ~ "):
                parts = line.split()
                if len(parts) >= 4:
                    no_connects.add(snap_point(float(parts[2]), float(parts[3]), precision=1))
                i += 1
                continue
            if line.startswith("Text ") and i + 1 < len(lines):
                parts = line.split()
                if len(parts) >= 5 and parts[1] in ("Label", "GLabel", "HLabel"):
                    pt = snap_point(float(parts[2]), float(parts[3]), precision=1)
                    lbl_text = lines[i + 1].strip()
                    if lbl_text:
                        if parts[1] == "Label":
                            conn.add_local_label(pt, lbl_text)
                            sheet_local_anchors.setdefault(lbl_text, pt)
                            conn.union(conn.pt_key(sheet_local_anchors[lbl_text]), conn.pt_key(pt))
                        else:
                            conn.add_global_label(pt, lbl_text)
                i += 2
                continue
            if line == "$Sheet":
                sub_file = ""
                sub_name = ""
                i += 1
                while i < len(lines) and lines[i].strip() != "$EndSheet":
                    sline = lines[i].strip()
                    m0 = re.match(r'^F0\s+"([^"]+)"', sline)
                    m1 = re.match(r'^F1\s+"([^"]+)"', sline)
                    if m0:
                        sub_name = m0.group(1)
                    elif m1:
                        sub_file = m1.group(1)
                    i += 1
                if sub_file:
                    child_prefix = f"{prefix}/{sub_name}" if prefix else sub_name
                    walk_sheet(resolved.parent / sub_file, child_prefix)
                i += 1
                continue
            if line == "$Comp":
                comp_lines: list[str] = []
                i += 1
                while i < len(lines) and lines[i].strip() != "$EndComp":
                    comp_lines.append(lines[i].strip())
                    i += 1
                pl = _parse_comp_block(comp_lines, prefix)
                if pl:
                    placements.append(pl)
                i += 1
                continue
            i += 1

    walk_sheet(root_sch, "")
    for key in list(conn._parent.keys()):
        parts = key.split(",")
        if len(parts) == 2:
            conn._snap_to_wires((float(parts[0]), float(parts[1])))

    components: dict[str, PhysicalComponent] = {}
    nets: dict[str, Net] = {}

    for pl in placements:
        if pl.ref.startswith("#PWR") and pl.value:
            conn.add_global_label(snap_point(pl.x, pl.y, precision=1), pl.value)
        if pl.ref.startswith("#PWR") or pl.ref.startswith("#FLG"):
            continue
        comp = components.setdefault(
            pl.ref,
            PhysicalComponent(
                ref=pl.ref,
                value=pl.value,
                lib_id=pl.lib_id,
                footprint=pl.footprint,
            ),
        )
        cunit = comp.units.setdefault(pl.unit, ComponentUnit(unit_number=pl.unit))
        short_name = pl.lib_id.split(":")[-1]
        sym_def = lib_symbols.get(short_name) or lib_symbols.get(short_name.upper()) or lib_symbols.get(pl.value.upper())
        if not sym_def:
            continue

        for pdef in sym_def.pins:
            if pdef.unit != 0 and pdef.unit != pl.unit:
                continue
            pt = _transform_legacy_pin(pdef.x, pdef.y, pl.x, pl.y, pl.matrix)
            is_nc = pt in no_connects
            net_name = None if is_nc else conn.resolve_net_name(pt, pl.sheet_prefix)
            cunit.pins[pdef.number] = PinConnection(
                pin_number=pdef.number,
                pin_name=pdef.name,
                net_name=net_name,
                is_no_connect=is_nc,
            )
            if not net_name:
                continue
            net_obj = nets.setdefault(net_name, Net(name=net_name))
            clean_up = net_name.split(":")[-1].upper()
            if clean_up in ("+5V", "VCC", "VDD", "VDD_5V"):
                net_obj.is_power = True
                net_obj.voltage_domain = VoltageDomain.V5
                comp.voltage_domain = VoltageDomain.V5
            elif clean_up in ("+3V3", "+3.3V", "VDD_3V3"):
                net_obj.is_power = True
                net_obj.voltage_domain = VoltageDomain.V3_3
                comp.voltage_domain = VoltageDomain.V3_3
            elif clean_up in ("GND", "VSS"):
                net_obj.is_power = True

            # EESchema etype: O=output, T=tristate, C=open_collector, E=open_emitter, I=input, B=bidir, P=passive, W=power_in
            if pdef.etype in ("O", "T", "C", "E"):
                net_obj.drivers.append((pl.ref, pdef.number))
            elif pdef.etype in ("I", "B", "P"):
                net_obj.receivers.append((pl.ref, pdef.number))

    # Flag external connectors and passive RC nets
    for ref, comp in components.items():
        is_conn = "CONN" in comp.lib_id.upper() or ref.startswith(("J", "P"))
        for unit in comp.units.values():
            for pconn in unit.pins.values():
                if pconn.net_name and pconn.net_name in nets and is_conn:
                    nets[pconn.net_name].connects_to_external_io = True

    return root_sch.stem, components, nets, visited_sheets

def _parse_comp_block(lines: list[str], prefix: str) -> _LegacyPlacement | None:
    lib_id = ""
    ref = ""
    value = ""
    footprint = ""
    unit = 1
    x = 0.0
    y = 0.0
    matrix = (1, 0, 0, -1)

    for line in lines:
        if line.startswith("L "):
            parts = line.split()
            if len(parts) >= 3:
                lib_id = parts[1]
                ref = parts[2]
        elif line.startswith("U "):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                unit = int(parts[1])
        elif line.startswith("P "):
            parts = line.split()
            if len(parts) >= 3:
                x = float(parts[1])
                y = float(parts[2])
        elif line.startswith("F 0 "):
            m = re.match(r'^F 0 "([^"]*)"', line)
            if m and m.group(1):
                ref = m.group(1)
        elif line.startswith("F 1 "):
            m = re.match(r'^F 1 "([^"]*)"', line)
            if m:
                value = m.group(1)
        elif line.startswith("F 2 "):
            m = re.match(r'^F 2 "([^"]*)"', line)
            if m:
                footprint = m.group(1)
        else:
            parts = line.split()
            if len(parts) == 4 and all(p.lstrip("-").isdigit() for p in parts):
                matrix = (int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]))

    if not ref:
        return None
    return _LegacyPlacement(
        ref=ref,
        value=value or lib_id.split(":")[-1],
        lib_id=lib_id,
        footprint=footprint,
        unit=unit,
        x=x,
        y=y,
        matrix=matrix,
        sheet_prefix=prefix,
    )
