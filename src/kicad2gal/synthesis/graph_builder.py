from __future__ import annotations

from dataclasses import dataclass

from kicad2gal.models import (
    ConsolidationStatus,
    LogicCone,
    MacrocellMode,
    Net,
    PhysicalComponent,
)
from kicad2gal.rules.device_loader import LogicDeviceSpec
from kicad2gal.synthesis.boolean_expr import (
    BoolNode,
    const,
    minimize_to_sop,
    parse_equation_rhs,
    var,
)

@dataclass
class UnitDriver:
    ref: str
    unit_num: int
    spec: LogicDeviceSpec
    unit_def: dict
    out_pin_role: str

def build_logic_cones(
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    matched_specs: dict[str, LogicDeviceSpec],
) -> list[LogicCone]:
    """Synthesizes minimized LogicCones from eligible IC units."""
    net_drivers: dict[str, list[UnitDriver]] = {}
    sequential_cones: list[LogicCone] = []

    for ref, comp in components.items():
        if comp.status != ConsolidationStatus.ELIGIBLE:
            continue
        spec = matched_specs.get(ref)
        if not spec:
            continue

        pkg_def = _select_package(spec, comp)
        if not pkg_def:
            continue

        for udef in pkg_def.get("units", []):
            unum = int(udef.get("unit", 1))
            cunit = comp.units.get(unum)
            if not cunit or cunit.is_unused or not cunit.is_eligible:
                continue

            if spec.category == "sequential_dff":
                sequential_cones.extend(_extract_dff_cones(comp, cunit, udef))
            elif spec.category == "sequential_counter":
                sequential_cones.extend(_extract_counter_cones(comp, cunit, udef, spec.name))
            else:
                for role, pin_num in (udef.get("outputs") or {}).items():
                    pconn = cunit.pins.get(str(pin_num))
                    if pconn and pconn.net_name and not pconn.is_no_connect:
                        net_drivers.setdefault(pconn.net_name, []).append(
                            UnitDriver(ref=ref, unit_num=unum, spec=spec, unit_def=udef, out_pin_role=role)
                        )

    boundary_nets = _find_boundary_outputs(net_drivers, components, nets, sequential_cones)

    cones: list[LogicCone] = []
    for out_net in sorted(boundary_nets):
        visited_nets: set[str] = set()
        used_refs: set[str] = set()
        ast, depth = _expand_net_ast(
            out_net, net_drivers, components, nets, visited_nets, used_refs
        )
        in_vars, sop_terms = minimize_to_sop(ast)
        # Reject asynchronous combinational feedback loops (e.g., cross-coupled NAND/NOR SR latches)
        if out_net in in_vars:
            continue
        cones.append(
            LogicCone(
                output_net=out_net,
                mode=MacrocellMode.COMBINATIONAL,
                input_nets=in_vars,
                sop_terms=sop_terms,
                product_term_count=len(sop_terms),
                source_refs=used_refs,
                combinational_depth=depth,
            )
        )

    for dff in sequential_cones:
        if dff.input_nets:
            raw_expr = " | ".join(f"({t})" for t in dff.sop_terms) if len(dff.sop_terms) > 1 or "&" in dff.sop_terms[0] or "!" in dff.sop_terms[0] else dff.input_nets[0]
            visited_nets = set()
            used_refs = set(dff.source_refs)
            ast, depth = _expand_net_ast(
                raw_expr, net_drivers, components, nets, visited_nets, used_refs
            ) if raw_expr in nets or raw_expr in net_drivers else (
                _expand_formula_ast(raw_expr, net_drivers, components, nets, visited_nets, used_refs)
            )
            in_vars, sop_terms = minimize_to_sop(ast)
            dff.input_nets = in_vars
            dff.sop_terms = sop_terms
            dff.product_term_count = len(sop_terms)
            dff.source_refs = used_refs
            dff.combinational_depth = depth

    return cones + sequential_cones

def _expand_net_ast(
    net_name: str,
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited: set[str],
    used_refs: set[str],
) -> tuple[BoolNode, int]:
    clean = net_name.split(":")[-1].upper()
    if clean in ("GND", "VSS"):
        return const(False), 0
    if clean in ("+5V", "VCC", "VDD", "VDD_5V"):
        return const(True), 0

    if net_name in visited:
        return var(net_name), 0

    zero_ohm_ast = _try_expand_zero_ohm_jumper(net_name, net_drivers, components, nets, visited, used_refs)
    if zero_ohm_ast is not None:
        return zero_ohm_ast

    diode_ast = _try_expand_diode_or(net_name, net_drivers, components, nets, visited, used_refs)
    if diode_ast is not None:
        return diode_ast

    bjt_ast = _try_expand_bjt_inverter(net_name, net_drivers, components, nets, visited, used_refs)
    if bjt_ast is not None:
        return bjt_ast

    pull_ast = _try_expand_pull_resistor(net_name, components, nets, used_refs)
    if pull_ast is not None:
        return pull_ast

    if net_name not in net_drivers:
        return var(net_name), 0

    drvs = net_drivers[net_name]
    if len(drvs) > 1:
        sub_nodes: list[BoolNode] = []
        max_d = 0
        visited_next = visited | {net_name}
        for d_item in drvs:
            n_i, d_i = _eval_single_driver(d_item, net_drivers, components, nets, visited_next, used_refs)
            sub_nodes.append(n_i)
            max_d = max(max_d, d_i)
        combined = sub_nodes[0]
        for nxt in sub_nodes[1:]:
            combined = BoolNode("AND", args=(combined, nxt))
        return combined, max_d

    sub_used: set[str] = set()
    node, depth = _eval_single_driver(drvs[0], net_drivers, components, nets, visited | {net_name}, sub_used)
    # Do not inline oversized sub-cones (>16 PT, e.g. 74LS688 with 8 DIP switches) into downstream gates;
    # keep that IC physical and treat its output net as a single clean GAL input variable.
    if visited:
        _, sub_terms = minimize_to_sop(node)
        if len(sub_terms) > 16:
            return var(net_name), 0
    used_refs.update(sub_used)
    return node, depth

def _eval_single_driver(
    drv: UnitDriver,
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited_next: set[str],
    used_refs: set[str],
) -> tuple[BoolNode, int]:
    comp = components[drv.ref]
    cunit = comp.units[drv.unit_num]
    used_refs.add(drv.ref)

    eq_map = drv.unit_def.get("equations") or {}
    raw_eq = eq_map.get(drv.out_pin_role) or drv.unit_def.get("equation", "")
    rhs = raw_eq.split("=", 1)[1].strip() if "=" in raw_eq else raw_eq
    pin_ast_map: dict[str, BoolNode] = {}
    max_child_depth = 0

    for role, pin_num in (drv.unit_def.get("inputs") or {}).items():
        pconn = cunit.pins.get(str(pin_num))
        if not pconn or not pconn.net_name:
            pin_ast_map[role] = const(False)
            continue
        child_ast, child_depth = _expand_net_ast(
            pconn.net_name, net_drivers, components, nets, visited_next, used_refs
        )
        pin_ast_map[role] = child_ast
        max_child_depth = max(max_child_depth, child_depth)

    return parse_equation_rhs(rhs, pin_ast_map), max_child_depth + 1

def _try_expand_bjt_inverter(
    net_name: str,
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited: set[str],
    used_refs: set[str],
) -> tuple[BoolNode, int] | None:
    """Folds single-transistor NPN inverters when collector is strictly point-to-point 5V."""
    net = nets.get(net_name)
    if not net or net.connects_to_external_io or len(net.drivers) > 1:
        return None

    attached_refs = {r for r, _ in net.drivers + net.receivers}
    npn_comps: list[PhysicalComponent] = []
    has_5v_pullup = False

    for ref in attached_refs:
        comp = components.get(ref)
        if not comp:
            continue
        if "TRANSISTOR_BJT" in comp.lib_id.upper() or comp.value.upper() in ("2N3904", "2N2222", "BC547"):
            u1 = comp.units.get(1)
            # Pin 3 = Collector, Pin 1 = Emitter (must be GND)
            if u1 and "3" in u1.pins and u1.pins["3"].net_name == net_name:
                em_net = u1.pins["1"].net_name if "1" in u1.pins else ""
                if em_net and em_net.split(":")[-1].upper() in ("GND", "VSS"):
                    npn_comps.append(comp)
        elif comp.lib_id.endswith(":R"):
            u1 = comp.units.get(1)
            if u1:
                other_nets = {p.net_name for p in u1.pins.values() if p.net_name != net_name}
                if any(n and n.split(":")[-1].upper() in ("+5V", "VCC", "VDD") for n in other_nets):
                    has_5v_pullup = True

    if len(npn_comps) != 1 or not has_5v_pullup:
        return None

    q_comp = npn_comps[0]
    base_net = q_comp.units[1].pins["2"].net_name if "2" in q_comp.units[1].pins else None
    if not base_net or base_net not in nets:
        return None

    # Trace through series base resistor if present
    input_net = base_net
    base_attached = {r for r, _ in nets[base_net].drivers + nets[base_net].receivers}
    for bref in base_attached:
        bcomp = components.get(bref)
        if bcomp and bcomp.lib_id.endswith(":R") and 1 in bcomp.units:
            others = [p.net_name for p in bcomp.units[1].pins.values() if p.net_name and p.net_name != base_net]
            if len(others) == 1:
                input_net = others[0]
                break

    used_refs.add(q_comp.ref)
    child_ast, depth = _expand_net_ast(
        input_net, net_drivers, components, nets, visited | {net_name}, used_refs
    )
    return BoolNode("NOT", args=(child_ast,)), depth + 1

def _try_expand_diode_or(
    net_name: str,
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited: set[str],
    used_refs: set[str],
) -> tuple[BoolNode, int] | None:
    """Detects passive diode-OR networks (cathodes + pulldown resistor) and expands anodes."""
    net = nets.get(net_name)
    if not net:
        return None

    attached_refs = {r for r, _ in net.drivers + net.receivers}
    cathode_diodes: list[PhysicalComponent] = []
    has_pulldown = False

    for ref in attached_refs:
        comp = components.get(ref)
        if not comp:
            continue
        if comp.lib_id.startswith("Diode:"):
            u1 = comp.units.get(1)
            if u1 and "1" in u1.pins and u1.pins["1"].net_name == net_name:
                cathode_diodes.append(comp)
        elif comp.lib_id.endswith(":R"):
            u1 = comp.units.get(1)
            if u1:
                other_nets = {p.net_name for p in u1.pins.values() if p.net_name != net_name}
                if any(n and n.split(":")[-1].upper() in ("GND", "VSS") for n in other_nets):
                    has_pulldown = True

    anode_diodes = [
        components[r] for r in attached_refs
        if r in components and components[r].lib_id.startswith("Diode:")
        and 1 in components[r].units and "2" in components[r].units[1].pins
        and components[r].units[1].pins["2"].net_name == net_name
    ]
    has_pullup = any(
        r in components and components[r].lib_id.endswith(":R") and 1 in components[r].units
        and any(p.net_name and p.net_name.split(":")[-1].upper() in ("+5V", "VCC", "VDD") for p in components[r].units[1].pins.values() if p.net_name != net_name)
        for r in attached_refs
    )
    if anode_diodes and has_pullup:
        cath_nodes: list[BoolNode] = []
        max_d = 0
        for d in anode_diodes:
            c_net = d.units[1].pins["1"].net_name if "1" in d.units[1].pins else None
            if c_net:
                nd, dp = _expand_net_ast(c_net, net_drivers, components, nets, visited | {net_name}, used_refs)
                cath_nodes.append(nd)
                max_d = max(max_d, dp)
        if cath_nodes:
            comb = cath_nodes[0]
            for nxt in cath_nodes[1:]:
                comb = BoolNode("AND", args=(comb, nxt))
            return comb, max_d

    if not cathode_diodes or not has_pulldown:
        return None

    anode_nodes: list[BoolNode] = []
    max_depth = 0
    visited_next = visited | {net_name}
    for diode in cathode_diodes:
        u1 = diode.units.get(1)
        anode_net = u1.pins["2"].net_name if u1 and "2" in u1.pins else None
        if not anode_net:
            continue
        node, depth = _expand_net_ast(
            anode_net, net_drivers, components, nets, visited_next, used_refs
        )
        anode_nodes.append(node)
        max_depth = max(max_depth, depth)

    if not anode_nodes:
        return None

    combined = anode_nodes[0]
    for nxt in anode_nodes[1:]:
        combined = BoolNode("OR", args=(combined, nxt))
    return combined, max_depth

def _find_boundary_outputs(
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    sequential_cones: list[LogicCone],
) -> set[str]:
    boundaries: set[str] = set()
    seq_clocks = {c.clock_net for c in sequential_cones if c.clock_net}

    _POWER_NAMES = {"+12V", "-12V", "+5V", "-5V", "+3.3V", "+3V3", "VCC", "VDD", "VDD_5V", "GND", "VSS", "VPP"}

    for net_name in net_drivers:
        net = nets.get(net_name)
        if not net:
            continue
        clean_upper = net_name.split(":")[-1].upper()
        if net.is_power or clean_upper in _POWER_NAMES:
            continue
        # Never drive a net with a totem-pole GAL output if an un-absorbed physical driver remains on that net
        has_retained_driver = False
        for drv_ref, drv_pin in net.drivers:
            drv_comp = components.get(drv_ref)
            if not drv_comp:
                continue
            if drv_comp.status != ConsolidationStatus.ELIGIBLE:
                has_retained_driver = True
                break
            drv_unit_ok = any(u.is_eligible for u in drv_comp.units.values() if drv_pin in u.pins)
            if not drv_unit_ok:
                has_retained_driver = True
                break
        if has_retained_driver:
            continue
        if net_name in seq_clocks or (not net.receivers and not net_name.startswith("Net-(")):
            boundaries.add(net_name)
            continue
        for rx_ref, rx_pin in net.receivers:
            rx_comp = components.get(rx_ref)
            if not rx_comp or rx_comp.lib_id.startswith("Diode:"):
                continue
            if (rx_comp.lib_id.endswith(":R") or "-R-" in rx_comp.lib_id) and _is_series_pass_resistor(rx_comp.value):
                continue
            if rx_comp.status != ConsolidationStatus.ELIGIBLE:
                boundaries.add(net_name)
                break
            # Check if receiving unit on a partially-eligible IC is retained physically
            rx_unit_eligible = any(
                u.is_eligible for u in rx_comp.units.values() if rx_pin in u.pins
            )
            if not rx_unit_eligible:
                boundaries.add(net_name)
                break
    return boundaries

def _extract_dff_cones(
    comp: PhysicalComponent,
    cunit,
    udef: dict,
) -> list[LogicCone]:
    inputs = udef.get("inputs") or {}
    outputs = udef.get("outputs") or {}

    def net_of(role: str) -> str | None:
        pnum = inputs.get(role)
        pconn = cunit.pins.get(str(pnum)) if pnum is not None else None
        return pconn.net_name if pconn and not pconn.is_no_connect else None

    clk_net = net_of("CLK") or net_of("CP")
    clr_net = net_of("CLR_N") or net_of("MR_N")
    pre_net = net_of("PRE_N")

    if clr_net and clr_net.split(":")[-1].upper() in ("+5V", "VCC", "VDD"):
        clr_net = None
    if pre_net and pre_net.split(":")[-1].upper() in ("+5V", "VCC", "VDD"):
        pre_net = None

    dff_cones: list[LogicCone] = []
    pairs: list[tuple[str, str]] = [("D", "Q")] + [(f"D{i}", f"Q{i}") for i in range(8)]
    for d_role, q_role in pairs:
        if q_role not in outputs:
            continue
        q_conn = cunit.pins.get(str(outputs[q_role]))
        if not q_conn or not q_conn.net_name or q_conn.is_no_connect:
            continue
        d_net = net_of(d_role)
        dff_cones.append(
            LogicCone(
                output_net=q_conn.net_name,
                mode=MacrocellMode.REGISTERED,
                input_nets=[d_net] if d_net else [],
                sop_terms=[d_net] if d_net else ["'b'0"],
                product_term_count=1,
                clock_net=clk_net,
                reset_net=clr_net,
                preset_net=pre_net,
                source_refs={comp.ref},
            )
        )
    return dff_cones

def _select_package(spec: LogicDeviceSpec, comp: PhysicalComponent) -> dict | None:
    pkgs = spec.packages or {}
    if not pkgs:
        return None
    for pkg_name, pkg_data in pkgs.items():
        if pkg_name.replace("-", "") in comp.footprint.replace("-", ""):
            return pkg_data
    return next(iter(pkgs.values()))

def _try_expand_zero_ohm_jumper(
    net_name: str,
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited: set[str],
    used_refs: set[str],
) -> tuple[BoolNode, int] | None:
    """Traces through 0-ohm jumper resistors (e.g. ONE->VCC, ZERO->GND)."""
    net = nets.get(net_name)
    if not net:
        return None
    for ref, _ in net.drivers + net.receivers:
        comp = components.get(ref)
        if not comp:
            continue
        is_resistor = comp.lib_id.endswith(":R") or "-R-" in comp.lib_id or comp.lib_id.endswith(":R-HC3-rescue")
        if is_resistor and _is_series_pass_resistor(comp.value):
            u1 = comp.units.get(1)
            if not u1:
                continue
            others = [p.net_name for p in u1.pins.values() if p.net_name and p.net_name != net_name]
            if len(others) == 1:
                target_n = others[0]
                is_pwr = target_n.split(":")[-1].upper() in ("+5V", "VCC", "VDD", "VDD_5V", "GND", "VSS")
                if target_n in net_drivers or is_pwr:
                    used_refs.add(ref)
                    return _expand_net_ast(target_n, net_drivers, components, nets, visited | {net_name}, used_refs)
    return None

def _try_expand_pull_resistor(
    net_name: str,
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    used_refs: set[str],
) -> tuple[BoolNode, int] | None:
    """Folds undriven internal nets tied exclusively via pull-up (1) or pull-down (0) resistors."""
    net = nets.get(net_name)
    if not net or net.drivers or net.connects_to_external_io:
        return None

    pull_high_refs: list[str] = []
    pull_low_refs: list[str] = []

    for ref, _ in net.receivers:
        comp = components.get(ref)
        if not comp:
            continue
        lib_up = comp.lib_id.upper()
        val_up = comp.value.upper()
        is_resistor = comp.lib_id.endswith(":R") or "-R-" in comp.lib_id or "R_NETWORK" in lib_up
        if not is_resistor:
            # Only allow standard 74xx/CD4xxx logic gate inputs alongside a pull resistor;
            # any bus connector, DIN41612 header, switch, or external IC means the net is externally driven!
            if not (val_up.startswith(("74", "CD40")) or "74" in lib_up or "CD40" in lib_up):
                return None
            continue
        for unit in comp.units.values():
            other_nets = [p.net_name for p in unit.pins.values() if p.net_name and p.net_name != net_name]
            for onet in other_nets:
                clean_o = onet.split(":")[-1].upper()
                if clean_o in ("+5V", "VCC", "VDD", "VDD_5V"):
                    pull_high_refs.append(ref)
                elif clean_o in ("GND", "VSS"):
                    pull_low_refs.append(ref)

    if pull_high_refs and not pull_low_refs:
        used_refs.update(pull_high_refs)
        return const(True), 0
    if pull_low_refs and not pull_high_refs:
        used_refs.update(pull_low_refs)
        return const(False), 0
    return None

def _is_series_pass_resistor(val: str) -> bool:
    s = val.strip().upper().replace("OHM", "").replace("Ω", "")
    if s in ("0", "0R", "0.0"):
        return True
    if s.endswith("R"):
        s = s[:-1]
    try:
        ohms = float(s)
        return 0.0 <= ohms <= 330.0
    except ValueError:
        return False

def _expand_formula_ast(
    formula: str,
    net_drivers: dict[str, list[UnitDriver]],
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    visited: set[str],
    used_refs: set[str],
) -> tuple[BoolNode, int]:
    import re
    tokens = re.findall(r"Net-\([^)]+\)|[A-Za-z0-9_~{}:/.#+-]+|[!&|^()]", formula)
    leaf_map: dict[str, BoolNode] = {}
    max_d = 0
    for tok in tokens:
        if tok in ("!", "&", "|", "^", "(", ")"):
            continue
        if tok not in leaf_map:
            node, d = _expand_net_ast(tok, net_drivers, components, nets, visited, used_refs)
            leaf_map[tok] = node
            max_d = max(max_d, d)
    return parse_equation_rhs(formula, leaf_map), max_d

def _extract_counter_cones(
    comp: PhysicalComponent,
    cunit,
    udef: dict,
    spec_name: str,
) -> list[LogicCone]:
    """Synthesizes next-state registered cones (Q0..Q3) and combinational RCO for 74xx161/163."""
    inputs = udef.get("inputs") or {}
    outputs = udef.get("outputs") or {}

    def net_of(role: str, default: str) -> str:
        pnum = inputs.get(role)
        pconn = cunit.pins.get(str(pnum)) if pnum is not None else None
        return pconn.net_name if pconn and pconn.net_name and not pconn.is_no_connect else default

    clk_net = net_of("CLK", "CLK")
    clr_net = net_of("CLR_N", "+5V")
    load_net = net_of("LOAD_N", "+5V")
    enp_net = net_of("ENP", "+5V")
    ent_net = net_of("ENT", "+5V")

    is_async_clr = "161" in comp.value.upper()
    sync_clr_prefix = "" if is_async_clr else f"({clr_net}) & "
    ar_net = None if (is_async_clr and clr_net.split(":")[-1].upper() in ("+5V", "VCC", "VDD")) else (clr_net if is_async_clr else None)

    q_nets = {
        f"Q{i}": (
            cunit.pins[str(outputs[f"Q{i}"])].net_name
            if f"Q{i}" in outputs and str(outputs[f"Q{i}"]) in cunit.pins and cunit.pins[str(outputs[f"Q{i}"])].net_name
            else f"{comp.ref}_Q{i}"
        )
        for i in range(4)
    }
    d_nets = {f"D{i}": net_of(f"D{i}", "GND") for i in range(4)}

    en_expr = f"({enp_net}) & ({ent_net})"
    cones: list[LogicCone] = []

    for i in range(4):
        qi = q_nets[f"Q{i}"]
        di = d_nets[f"D{i}"]
        carry = en_expr if i == 0 else f"({en_expr}) & " + " & ".join(f"({q_nets[f'Q{j}']})" for j in range(i))
        count_expr = f"(({qi}) ^ ({carry}))"
        next_expr = f"{sync_clr_prefix}((!({load_net}) & ({di})) | (({load_net}) & {count_expr}))"
        cones.append(
            LogicCone(
                output_net=qi,
                mode=MacrocellMode.REGISTERED,
                input_nets=[qi],
                sop_terms=[next_expr],
                product_term_count=1,
                clock_net=clk_net,
                reset_net=ar_net,
                source_refs={comp.ref},
            )
        )

    if "RCO" in outputs and str(outputs["RCO"]) in cunit.pins:
        rco_conn = cunit.pins[str(outputs["RCO"])]
        if rco_conn.net_name and not rco_conn.is_no_connect:
            rco_expr = f"({ent_net}) & ({q_nets['Q0']}) & ({q_nets['Q1']}) & ({q_nets['Q2']}) & ({q_nets['Q3']})"
            cones.append(
                LogicCone(
                    output_net=rco_conn.net_name,
                    mode=MacrocellMode.COMBINATIONAL,
                    input_nets=[ent_net],
                    sop_terms=[rco_expr],
                    product_term_count=1,
                    source_refs={comp.ref},
                )
            )
    return cones
