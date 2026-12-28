from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kicad2gal.models import (
    ComponentUnit,
    Net,
    PhysicalComponent,
    PinConnection,
    VoltageDomain,
)
from kicad2gal.parser.geometry import ConnectivityGraph, Point, snap_point, transform_pin_to_sheet
from kicad2gal.parser.sexpr import SList, parse_sexpr


@dataclass
class LibPinDef:
    number: str
    name: str
    electrical_type: str
    x: float
    y: float


@dataclass
class LibSymbolDef:
    lib_id: str
    units: dict[int, list[LibPinDef]] = field(default_factory=dict)


@dataclass
class ParsedSchematic:
    project_name: str
    components: dict[str, PhysicalComponent]
    nets: dict[str, Net]


def parse_kicad_project(root_schematic: Path) -> ParsedSchematic:
    """Parses a KiCad 10 root schematic and all hierarchical sub-sheets."""
    if root_schematic.suffix.lower() == ".sch":
        from kicad2gal.parser.legacy_sch import parse_legacy_sch_project
        proj_name, comps, nets, _ = parse_legacy_sch_project(root_schematic)
        return ParsedSchematic(project_name=proj_name, components=comps, nets=nets)

    root_path = root_schematic.resolve()
    project_name = root_path.stem
    components: dict[str, PhysicalComponent] = {}
    nets: dict[str, Net] = {}
    visited: set[Path] = set()

    _parse_sheet_recursive(root_path, "", components, nets, visited)
    _classify_net_topology(components, nets)
    return ParsedSchematic(project_name=project_name, components=components, nets=nets)


def _parse_sheet_recursive(
    sheet_path: Path,
    sheet_prefix: str,
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited: set[Path],
) -> None:
    if sheet_path in visited or not sheet_path.exists():
        return
    visited.add(sheet_path)

    tree = parse_sexpr(sheet_path.read_text(encoding="utf-8"))
    lib_symbols = _extract_lib_symbols(tree)
    conn = ConnectivityGraph()
    no_connects: set[Point] = set()

    for nc in tree.find_all("no_connect"):
        at = nc.find("at")
        if at:
            no_connects.add(snap_point(at.get_float(1), at.get_float(2)))

    for wire in tree.find_all("wire"):
        pts = wire.find("pts")
        if pts:
            xys = pts.find_all("xy")
            for idx in range(len(xys) - 1):
                p1 = snap_point(xys[idx].get_float(1), xys[idx].get_float(2))
                p2 = snap_point(xys[idx + 1].get_float(1), xys[idx + 1].get_float(2))
                conn.add_wire(p1, p2)

    for jnc in tree.find_all("junction"):
        at = jnc.find("at")
        if at:
            conn._snap_to_wires(snap_point(at.get_float(1), at.get_float(2)))

    for jnc in tree.find_all("junction"):
        at = jnc.find("at")
        if at:
            conn._snap_to_wires(snap_point(at.get_float(1), at.get_float(2)))

    for lbl in tree.find_all("label"):
        at = lbl.find("at")
        if at:
            conn.add_local_label(snap_point(at.get_float(1), at.get_float(2)), lbl.get_str(1))

    for glbl in tree.find_all("global_label"):
        at = glbl.find("at")
        if at:
            conn.add_global_label(snap_point(at.get_float(1), at.get_float(2)), glbl.get_str(1))

    # Merge same-named labels on the same sheet so disconnected labels share a net
    label_anchors: dict[str, Point] = {}
    for tag, prefix in (("label", f"{sheet_prefix}:"), ("global_label", "")):
        for node in tree.find_all(tag):
            at = node.find("at")
            if not at:
                continue
            key = f"{prefix}{node.get_str(1)}"
            pt = snap_point(at.get_float(1), at.get_float(2))
            if key in label_anchors:
                conn.union(conn.pt_key(label_anchors[key]), conn.pt_key(pt))
            else:
                label_anchors[key] = pt

    for sym in tree.find_all("symbol"):
        _extract_placed_symbol(sym, lib_symbols, conn, no_connects, sheet_prefix, components, nets)

    for sheet in tree.find_all("sheet"):
        sub_file = _get_property(sheet, "Sheetfile") or _get_property(sheet, "Sheet file")
        sub_name = _get_property(sheet, "Sheetname") or _get_property(sheet, "Sheet name") or Path(sub_file).stem
        if sub_file:
            next_prefix = f"{sheet_prefix}/{sub_name}".strip("/")
            _parse_sheet_recursive(sheet_path.parent / sub_file, next_prefix, components, nets, visited)


def _extract_lib_symbols(tree: SList) -> dict[str, LibSymbolDef]:
    result: dict[str, LibSymbolDef] = {}
    lib_sec = tree.find("lib_symbols")
    if not lib_sec:
        return result

    for sym in lib_sec.find_all("symbol"):
        lib_id = sym.get_str(1)
        sym_def = LibSymbolDef(lib_id=lib_id)
        for sub in sym.find_all("symbol"):
            sub_name = sub.get_str(1)
            parts = sub_name.rsplit("_", 2)
            unit_num = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else 0
            for pin in sub.find_all("pin"):
                etype = pin.get_str(1)
                at = pin.find("at")
                num_node = pin.find("number")
                name_node = pin.find("name")
                if at and num_node:
                    sym_def.units.setdefault(unit_num, []).append(
                        LibPinDef(
                            number=num_node.get_str(1),
                            name=name_node.get_str(1) if name_node else "",
                            electrical_type=etype,
                            x=at.get_float(1),
                            y=at.get_float(2),
                        )
                    )
        result[lib_id] = sym_def
    return result


def _extract_placed_symbol(
    sym: SList,
    lib_symbols: dict[str, LibSymbolDef],
    conn: ConnectivityGraph,
    no_connects: set[Point],
    sheet_prefix: str,
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
) -> None:
    lib_id = _child_str(sym, "lib_id")
    ref = _get_property(sym, "Reference")
    if not ref or ref.startswith("#"):
        return

    value = _get_property(sym, "Value")
    footprint = _get_property(sym, "Footprint")
    unit_node = sym.find("unit")
    unit_num = int(unit_node.get_float(1, 1)) if unit_node else 1

    at = sym.find("at")
    sym_x = at.get_float(1) if at else 0.0
    sym_y = at.get_float(2) if at else 0.0
    angle = at.get_float(3) if at else 0.0
    mirror_node = sym.find("mirror")
    mirror_axis = mirror_node.get_str(1) if mirror_node else ""

    comp = components.setdefault(
        ref,
        PhysicalComponent(ref=ref, value=value, lib_id=lib_id, footprint=footprint),
    )
    unit = comp.units.setdefault(unit_num, ComponentUnit(unit_number=unit_num))

    lib_def = lib_symbols.get(lib_id)
    if not lib_def:
        return

    active_pins = lib_def.units.get(0, []) + lib_def.units.get(unit_num, [])
    for pdef in active_pins:
        pt = transform_pin_to_sheet(
            pdef.x, pdef.y, sym_x, sym_y, angle,
            mirror_x=(mirror_axis == "x"), mirror_y=(mirror_axis == "y"),
        )
        is_nc = pt in no_connects
        net_name = None if is_nc else conn.resolve_net_name(pt, sheet_prefix)
        unit.pins[pdef.number] = PinConnection(
            pin_number=pdef.number, pin_name=pdef.name, net_name=net_name, is_no_connect=is_nc
        )
        if net_name:
            net = nets.setdefault(net_name, Net(name=net_name))
            if pdef.electrical_type in ("output", "tri_state", "open_collector", "open_emitter", "power_out"):
                net.drivers.append((ref, pdef.number))
            else:
                net.receivers.append((ref, pdef.number))


def _classify_net_topology(components: dict[str, PhysicalComponent], nets: dict[str, Net]) -> None:
    power_5v = {"+5V", "VCC", "VDD_5V"}
    power_3v3 = {"+3V3", "3V3", "VDD_3V3"}

    for net_name, net in nets.items():
        clean = net_name.split(":")[-1].upper()
        if clean in power_5v:
            net.is_power = True
            net.voltage_domain = VoltageDomain.V5
        elif clean in power_3v3:
            net.is_power = True
            net.voltage_domain = VoltageDomain.V3_3
        elif clean in ("GND", "VSS"):
            net.is_power = True

        attached_refs = {ref for ref, _ in net.drivers + net.receivers}
        has_r = any(components[r].lib_id.endswith(":R") for r in attached_refs if r in components)
        has_c = any(components[r].lib_id.endswith(":C") for r in attached_refs if r in components)
        net.has_passive_rc = has_r and has_c
        net.connects_to_external_io = any(
            components[r].lib_id.startswith("Connector") for r in attached_refs if r in components
        )

    for comp in components.values():
        for unit in comp.units.values():
            for pin in unit.pins.values():
                if pin.pin_name.upper() in ("VCC", "VDD") and pin.net_name in nets:
                    comp.voltage_domain = nets[pin.net_name].voltage_domain
            # Mark logic unit unused if all signal inputs/outputs are NC or unconnected
            sig_pins = [p for p in unit.pins.values() if p.pin_name.upper() not in ("VCC", "VDD", "GND", "VSS")]
            if sig_pins and all(p.is_no_connect or (p.net_name and p.net_name.startswith("Net-(")) for p in sig_pins):
                unit.is_unused = True


def _get_property(node: SList, prop_name: str) -> str:
    for prop in node.find_all("property"):
        if prop.get_str(1) == prop_name:
            return prop.get_str(2)
    return ""


def _child_str(node: SList, tag: str) -> str:
    child = node.find(tag)
    return child.get_str(1) if child else ""
