from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kicad2gal.models import (
    ConsolidationPlan,
    ConsolidationStatus,
    GalPinAssignment,
    LogicCone,
    MacrocellMode,
    PhysicalComponent,
    SynthesizedGal,
)

# Hardware capability table for all Tier-1 GALasm-supported SPLDs:
# (total_pins, max_olmcs, max_pt, supports_reg, supports_comb, reg_pins, comb_pins, input_pins, device_cost)
_PLD_CAPABILITIES: dict[str, tuple[int, int, int, bool, bool, list[int], list[int], list[int], int]] = {
    "GAL16V8":  (20, 8,  8,  True,  True,  list(range(19, 11, -1)), list(range(19, 11, -1)), list(range(2, 10)), 35),
    "GAL20V8":  (24, 8,  8,  True,  True,  list(range(22, 14, -1)), list(range(22, 14, -1)), list(range(2, 12)) + list((14, 23)), 40),
    "GAL22V10": (24, 10, 16, True,  True,  list((18, 19, 17, 20, 16, 21, 15, 22, 14, 23)), list((18, 19, 17, 20, 16, 21, 15, 22, 14, 23)), list(range(2, 12)) + list((13,)), 45),
    "PAL16L8":  (20, 8,  7,  False, True,  list(), list(range(19, 11, -1)), list(range(2, 10)) + list((11,)), 38),
    "PAL16R4":  (20, 8,  7,  True,  True,  list((17, 16, 15, 14)), list((19, 18, 13, 12)), list(range(2, 10)), 40),
    "PAL16R6":  (20, 8,  7,  True,  True,  list(range(18, 12, -1)), list((19, 12)), list(range(2, 10)), 40),
    "PAL16R8":  (20, 8,  8,  True,  False, list(range(19, 11, -1)), list(), list(range(2, 10)), 40),
    "PAL20L8":  (24, 8,  7,  False, True,  list(), list(range(22, 14, -1)), list(range(2, 12)) + list((13, 14, 23)), 42),
    "PAL20R4":  (24, 8,  7,  True,  True,  list((20, 19, 18, 17)), list((22, 21, 16, 15)), list(range(2, 12)) + list((14, 23)), 44),
    "PAL20R6":  (24, 8,  7,  True,  True,  list(range(21, 15, -1)), list((22, 15)), list(range(2, 12)) + list((14, 23)), 44),
    "PAL20R8":  (24, 8,  8,  True,  False, list(range(22, 14, -1)), list(), list(range(2, 12)) + list((14, 23)), 44),
}

@dataclass
class SolverConfig:
    allowed_devices: list[str] = field(default_factory=lambda: ["GAL16V8", "GAL20V8", "GAL22V10"])
    eliminated_ic_reward: int = 100
    gal16v8_cost: int = 35
    gal22v10_cost: int = 45
    inter_gal_bridge_cost: int = 5
    reserve_spare_inputs: int = 1
    reserve_spare_olmcs: int = 1
    min_net_package_reduction: int = 1
    max_solve_time_sec: int = 30
    pin_locking: dict[str, dict[int, str]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SolverConfig:
        sol = raw.get("solver", {}) or {}
        wts = sol.get("weights", {}) or {}
        raw_locks = raw.get("pin_locking", {}) or {}
        parsed_locks: dict[str, dict[int, str]] = {}
        for gal_name, pin_map in raw_locks.items():
            if isinstance(pin_map, dict):
                parsed_locks[str(gal_name)] = {int(p): str(net) for p, net in pin_map.items()}
        return cls(
            allowed_devices=list(sol.get("allowed_devices", ["GAL16V8", "GAL20V8", "GAL22V10"])),
            eliminated_ic_reward=int(wts.get("eliminated_ic_reward", 100)),
            gal16v8_cost=int(wts.get("gal16v8_cost", 35)),
            gal22v10_cost=int(wts.get("gal22v10_cost", 45)),
            inter_gal_bridge_cost=int(wts.get("inter_gal_bridge_cost", 5)),
            reserve_spare_inputs=int(sol.get("reserve_spare_inputs", 1)),
            reserve_spare_olmcs=int(sol.get("reserve_spare_olmcs", 1)),
            max_solve_time_sec=int(sol.get("max_solve_time_sec", 30)),
            pin_locking=parsed_locks,
        )

@dataclass
class _BinState:
    dev_type: str
    cones: list[LogicCone] = field(default_factory=list)

    def can_fit(self, cone: LogicCone, cfg: SolverConfig, bin_index: int = 0) -> bool:
        cap = _PLD_CAPABILITIES.get(self.dev_type)
        if not cap:
            return False
        total_pkg_pins, raw_olmcs, max_pt, sup_reg, sup_comb, reg_pins, comb_pins, in_pins, _ = cap

        is_reg = cone.mode == MacrocellMode.REGISTERED
        if is_reg and not sup_reg:
            return False
        if not is_reg and not sup_comb:
            return False
        if cone.product_term_count > max_pt:
            return False
        if self.dev_type != "GAL22V10" and (cone.reset_net or cone.preset_net):
            return False

        trial = self.cones + [cone]
        if len(trial) > raw_olmcs - cfg.reserve_spare_olmcs:
            return False

        # Fixed-architecture PALs (16R4/16R6/20R4/20R6) have separate reg vs comb pin banks
        if reg_pins != comb_pins:
            reg_count = sum(1 for c in trial if c.mode == MacrocellMode.REGISTERED)
            comb_count = len(trial) - reg_count
            if reg_count > len(reg_pins) or comb_count > len(comb_pins):
                return False

        gal_designator = f"GAL{bin_index + 1}"
        for locked_gal, pin_map in cfg.pin_locking.items():
            if locked_gal != gal_designator and any(_net_matches(cone.output_net, n) for n in pin_map.values()):
                return False

        clocks = {c.clock_net for c in trial if c.clock_net}
        if len(clocks) > 1:
            return False
        out_nets = {c.output_net for c in trial}
        if clocks & out_nets:
            return False

        # In GAL16V8 complex mode, pins 12 & 19 cannot be inputs (16 usable signal pins total)
        usable_pins = 16 if self.dev_type == "GAL16V8" else (total_pkg_pins - 2)
        max_pins = usable_pins - (cfg.reserve_spare_inputs + cfg.reserve_spare_olmcs)

        ext_in = {inp for c in trial for inp in c.input_nets if inp not in out_nets and inp not in clocks}
        return (len(ext_in) + len(trial) + len(clocks)) <= max_pins

def _net_matches(actual_net: str, rule_net: str) -> bool:
    return actual_net == rule_net or actual_net.split(":")[-1] == rule_net.split(":")[-1]

def _is_fully_removable_ic(comp: PhysicalComponent) -> bool:
    active_units = [u for u in comp.units.values() if not u.is_unused]
    return bool(active_units) and all(u.is_eligible for u in active_units)

def _count_bridge_nets(bins: list[_BinState]) -> list[str]:
    if len(bins) <= 1:
        return []
    bin_outs = [{c.output_net for c in b.cones} for b in bins]
    bridges: set[str] = set()
    for i, b in enumerate(bins):
        other_outs = set().union(*(bin_outs[j] for j in range(len(bins)) if j != i))
        b_inputs = {inp for c in b.cones for inp in c.input_nets}
        bridges |= (b_inputs & other_outs)
    return sorted(bridges)

def solve_gal_consolidation(
    project_name: str,
    components: dict[str, PhysicalComponent],
    cones: list[LogicCone],
    pld_specs: dict[str, dict[str, Any]],
    config: SolverConfig | None = None,
    existing_plds: list[Any] | None = None,
) -> ConsolidationPlan:
    """Packs LogicCones into the optimal mix of Tier-1 GAL/PAL packages."""
    cfg = config or SolverConfig()
    eligible_refs = sorted(
        ref for ref, c in components.items() if c.status == ConsolidationStatus.ELIGIBLE
    )

    if not cones or not eligible_refs:
        return ConsolidationPlan(
            project_name=project_name,
            eliminated_components=[],
            retained_components=list(components.values()),
            synthesized_gals=[],
            bridge_nets=[],
        )

    max_supported_pt = max((_PLD_CAPABILITIES[d][2] for d in cfg.allowed_devices if d in _PLD_CAPABILITIES), default=16)
    unfit_refs = {r for c in cones if c.product_term_count > max_supported_pt for r in c.source_refs}
    candidate_refs = [r for r in eligible_refs if r not in unfit_refs] or eligible_refs
    eligible_set = set(eligible_refs)

    adj: dict[str, set[str]] = {r: set() for r in candidate_refs}
    for c in cones:
        c_refs = [r for r in c.source_refs if r in adj]
        for r1 in c_refs:
            adj[r1].update(c_refs)

    visited: set[str] = set()
    groups: list[list[str]] = []
    for r in candidate_refs:
        if r in visited:
            continue
        comp_grp: list[str] = []
        stack = [r]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp_grp.append(cur)
            stack.extend(sorted(adj[cur] - visited))
        groups.append(sorted(comp_grp))

    best_bins: list[_BinState] = []
    existing_refs: set[str] = set()
    if existing_plds:
        from kicad2gal.synthesis.boolean_expr import BoolNode, minimize_to_sop, parse_equation_rhs
        existing_out_asts: dict[str, BoolNode] = {}
        for idx, epld in enumerate(existing_plds):
            existing_refs.add(epld.ref)
            gal_key = f"GAL{idx + 1}"
            locks = cfg.pin_locking.setdefault(gal_key, {})
            synthesized_outs = {c.output_net for c in cones}
            epld_outs = {c.output_net for c in epld.cones}
            for pnum, net_n in epld.pin_to_net.items():
                if epld.device_type == "GAL22V10" and pnum in (12, 24):
                    continue
                if epld.device_type != "GAL22V10" and pnum in (10, 20):
                    continue
                # If a former input pin (e.g. Pin 3 = CSxRTC) is now synthesized by absorbed logic,
                # release the input pin so its new cone lands on a valid OLMC pin.
                if net_n in synthesized_outs and net_n not in epld_outs:
                    continue
                locks.setdefault(pnum, net_n)
            for c in epld.cones:
                rhs = " | ".join(f"({t})" for t in c.sop_terms)
                existing_out_asts[c.output_net] = parse_equation_rhs(rhs, {})
            best_bins.append(_BinState(dev_type=epld.device_type, cones=list(epld.cones)))

        if existing_out_asts:
            flattened_cones: list[LogicCone] = []
            for c in cones:
                if set(c.input_nets) & set(existing_out_asts.keys()):
                    rhs = " | ".join(f"({t})" for t in c.sop_terms)
                    ast = parse_equation_rhs(rhs, existing_out_asts)
                    in_vars, sop_terms = minimize_to_sop(ast)
                    flattened_cones.append(
                        LogicCone(
                            output_net=c.output_net,
                            mode=c.mode,
                            input_nets=in_vars,
                            sop_terms=sop_terms,
                            product_term_count=len(sop_terms),
                            clock_net=c.clock_net,
                            reset_net=c.reset_net,
                            preset_net=c.preset_net,
                            source_refs=c.source_refs,
                            combinational_depth=c.combinational_depth,
                        )
                    )
                else:
                    flattened_cones.append(c)
            cones = flattened_cones

    for grp in groups:
        grp_set = set(grp)
        grp_cones = [c for c in cones if c.source_refs & grp_set]
        if not grp_cones:
            continue

        subsets: list[set[str]] = []
        if len(grp) <= 12:
            for mask in range(1, 1 << len(grp)):
                subsets.append({grp[i] for i in range(len(grp)) if (mask >> i) & 1})
        else:
            subsets.append(set(grp))
            for idx in range(len(grp)):
                subsets.append(set(grp) - {grp[idx]})
                subsets.append({grp[idx]})

        grp_best_score = 0
        grp_best_bins: list[_BinState] = []

        for target_ics in subsets:
            required_cones = [c for c in grp_cones if c.source_refs & target_ics]
            if not required_cones:
                continue
            if any(not (c.source_refs & eligible_set).issubset(target_ics) for c in required_cones):
                continue

            bins = _pack_cones_minimal_cost(required_cones, cfg)
            if bins is None:
                continue

            removable_count = sum(1 for r in target_ics if _is_fully_removable_ic(components[r]))
            absorbed_discrete = {
                r for c in required_cones for r in c.source_refs
                if r in components and r not in eligible_set and r.upper().startswith(("Q", "D"))
            }
            if (removable_count + len(absorbed_discrete) - len(bins)) < cfg.min_net_package_reduction:
                continue
            gal_cost = sum(
                cfg.gal16v8_cost
                if b.dev_type == "GAL16V8"
                else (cfg.gal22v10_cost if b.dev_type == "GAL22V10" else _PLD_CAPABILITIES[b.dev_type][8])
                for b in bins
            )
            bridge_penalty = len(_count_bridge_nets(bins)) * cfg.inter_gal_bridge_cost
            score = removable_count * cfg.eliminated_ic_reward - gal_cost - bridge_penalty
            if score > grp_best_score:
                grp_best_score = score
                grp_best_bins = bins

        best_bins.extend(grp_best_bins)

    dev_order = sorted(
        [d for d in cfg.allowed_devices if d in _PLD_CAPABILITIES],
        key=lambda d: _bin_cost(d, cfg),
    )
    if dev_order and len(best_bins) > 1:
        if existing_plds:
            merged_any = True
            while merged_any and len(best_bins) > 1:
                merged_any = False
                for i in range(len(existing_plds)):
                    for j in range(len(existing_plds), len(best_bins)):
                        fused = _try_pack_all(best_bins[i].cones + best_bins[j].cones, best_bins[i].dev_type, cfg, bin_index=i)
                        if fused is not None:
                            best_bins[i] = fused
                            best_bins.pop(j)
                            merged_any = True
                            break
                    if merged_any:
                        break
        best_bins = _merge_sparse_bins(best_bins, dev_order, cfg)

    synthesized_gals = [
        _assign_physical_pins(
            f"GAL{i + 1}",
            b.dev_type,
            b.cones,
            pld_specs.get(b.dev_type, {}),
            cfg.pin_locking.get(f"GAL{i + 1}", {}),
        )
        for i, b in enumerate(best_bins)
    ]

    packed_cone_ids = {id(c) for b in best_bins for c in b.cones}
    eliminated: list[PhysicalComponent] = []
    retained: list[PhysicalComponent] = []

    for ref, comp in sorted(components.items()):
        if ref in existing_refs:
            comp.status = ConsolidationStatus.ELIGIBLE
            comp.status_reason = "Existing PLD upgraded/reprogrammed in-place with absorbed glue logic."
            eliminated.append(comp)
            continue
        if comp.status != ConsolidationStatus.ELIGIBLE:
            retained.append(comp)
            continue
        dep_cones = [c for c in cones if ref in c.source_refs]
        all_absorbed = bool(dep_cones) and (ref not in unfit_refs) and all(id(c) in packed_cone_ids for c in dep_cones)
        if all_absorbed and _is_fully_removable_ic(comp):
            eliminated.append(comp)
        elif not _is_fully_removable_ic(comp):
            comp.status = ConsolidationStatus.EXCLUDED_PARTIAL_CHIP
            absorbed_u = (
                sorted(u.unit_number for u in comp.units.values() if not u.is_unused and u.is_eligible)
                if packed_cone_ids
                else []
            )
            kept_u = sorted(u.unit_number for u in comp.units.values() if not u.is_unused and not u.is_eligible)
            if absorbed_u:
                comp.status_reason = (
                    f"Retained physically (units {kept_u} non-absorbable); units {absorbed_u} absorbed into GAL (freed as spares)."
                )
            else:
                comp.status_reason = (
                    f"Retained physically (units {kept_u} non-absorbable; remaining units not packed for 0 net package savings)."
                )
            retained.append(comp)
        else:
            comp.status = ConsolidationStatus.EXCLUDED_PARTIAL_CHIP
            comp.status_reason = "Retained: absorbing remaining gates yields 0 net package savings."
            retained.append(comp)

    bridge_nets = _count_bridge_nets(best_bins)
    for g in synthesized_gals:
        for assign in g.pinout.values():
            if assign.net_name in bridge_nets:
                assign.is_bridge_net = True

    return ConsolidationPlan(
        project_name=project_name,
        eliminated_components=eliminated,
        retained_components=retained,
        synthesized_gals=synthesized_gals,
        bridge_nets=bridge_nets,
    )

def _bin_cost(dev_type: str, cfg: SolverConfig) -> int:
    if dev_type == "GAL16V8":
        return cfg.gal16v8_cost
    if dev_type == "GAL22V10":
        return cfg.gal22v10_cost
    return _PLD_CAPABILITIES[dev_type][8]

def _try_pack_all(cones: list[LogicCone], dev_type: str, cfg: SolverConfig, bin_index: int) -> _BinState | None:
    cand = _BinState(dev_type=dev_type)
    for c in cones:
        if not cand.can_fit(c, cfg, bin_index=bin_index):
            return None
        cand.cones.append(c)
    return cand

def _merge_sparse_bins(bins: list[_BinState], dev_order: list[str], cfg: SolverConfig) -> list[_BinState]:
    """Iteratively fuses pairs of bins when a single PLD costs less than two separate PLDs."""
    merged = True
    while merged and len(bins) > 1:
        merged = False
        best_pair: tuple[int, int, _BinState, int] | None = None
        for i in range(len(bins)):
            for j in range(i + 1, len(bins)):
                pair_cost = _bin_cost(bins[i].dev_type, cfg) + _bin_cost(bins[j].dev_type, cfg)
                combined_cones = bins[i].cones + bins[j].cones
                for dev in dev_order:
                    dev_c = _bin_cost(dev, cfg)
                    if dev_c >= pair_cost:
                        continue
                    fused = _try_pack_all(combined_cones, dev, cfg, bin_index=i)
                    if fused is not None:
                        saving = pair_cost - dev_c
                        if best_pair is None or saving > best_pair[3]:
                            best_pair = (i, j, fused, saving)
                        break
        if best_pair is not None:
            i, j, fused_bin, _ = best_pair
            bins[i] = fused_bin
            bins.pop(j)
            merged = True
    return bins

def _pack_cones_minimal_cost(cones: list[LogicCone], cfg: SolverConfig) -> list[_BinState] | None:
    if not cones:
        return []
    locked_nets = {n for pmap in cfg.pin_locking.values() for n in pmap.values()}
    ordered = sorted(
        cones,
        key=lambda c: (
            0 if any(_net_matches(c.output_net, ln) for ln in locked_nets) else 1,
            c.clock_net or "",
            -len(c.input_nets),
            -c.product_term_count,
        ),
    )
    dev_order = sorted(
        [d for d in cfg.allowed_devices if d in _PLD_CAPABILITIES],
        key=lambda d: _bin_cost(d, cfg),
    )
    if not dev_order:
        return None

    bins: list[_BinState] = []
    for cone in ordered:
        c_ins = set(cone.input_nets) | {cone.output_net}
        best_idx = -1
        best_overlap = -1
        for idx, b in enumerate(bins):
            if b.can_fit(cone, cfg, bin_index=idx):
                b_nets = {inp for c in b.cones for inp in c.input_nets} | {c.output_net for c in b.cones}
                overlap = len(c_ins & b_nets)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_idx = idx
        if best_idx >= 0:
            bins[best_idx].cones.append(cone)
            continue

        placed = False
        new_idx = len(bins)
        for dev in dev_order:
            new_bin = _BinState(dev_type=dev)
            if new_bin.can_fit(cone, cfg, bin_index=new_idx):
                new_bin.cones.append(cone)
                bins.append(new_bin)
                placed = True
                break
        if not placed:
            return None

    return _merge_sparse_bins(bins, dev_order, cfg)

def _assign_physical_pins(
    designator: str,
    dev_type: str,
    cones: list[LogicCone],
    pld_spec: dict[str, Any],
    locks: dict[int, str] | None = None,
) -> SynthesizedGal:
    pin_locks = locks or {}
    cap = _PLD_CAPABILITIES[dev_type]
    _, _, _, _, _, reg_pins, comb_pins, base_inputs, _ = cap

    is_reg = any(c.mode == MacrocellMode.REGISTERED for c in cones)
    clk_net = next((c.clock_net for c in cones if c.clock_net), None)
    ar_net = next((c.reset_net for c in cones if c.reset_net), None)

    mode = "22v10" if dev_type == "GAL22V10" else ("registered" if is_reg else "complex")
    gal = SynthesizedGal(
        designator=designator,
        device_type=dev_type,
        mode=mode,
        clock_net=clk_net,
        global_ar_expr=f"!{ar_net}" if ar_net else None,
        absorbed_cones=cones,
    )

    input_pool = list(base_inputs)
    if dev_type in ("GAL16V8", "GAL20V8") and not is_reg:
        oe_pin = 11 if dev_type == "GAL16V8" else 13
        if oe_pin not in input_pool:
            input_pool.append(oe_pin)

    if clk_net:
        gal.pinout[1] = GalPinAssignment(pin_number=1, net_name=clk_net, direction="CLOCK")
    elif 1 not in input_pool:
        input_pool.insert(0, 1)

    used_olmc_pins: set[int] = set()
    placed_cones: set[int] = set()

    for pin_num, target_net in sorted(pin_locks.items()):
        for idx, cone in enumerate(cones):
            if idx not in placed_cones and _net_matches(cone.output_net, target_net):
                valid_bank = reg_pins if cone.mode == MacrocellMode.REGISTERED else comb_pins
                if pin_num not in valid_bank:
                    raise ValueError(f"Pin {pin_num} on {dev_type} does not support {cone.mode.value} output '{cone.output_net}'.")
                placed_cones.add(idx)
                used_olmc_pins.add(pin_num)
                direction = "OUTPUT_REG" if cone.mode == MacrocellMode.REGISTERED else "OUTPUT_COMB"
                gal.pinout[pin_num] = GalPinAssignment(
                    pin_number=pin_num,
                    net_name=cone.output_net,
                    direction=direction,
                    equation=" # ".join(cone.sop_terms),
                )
                break

    remaining = sorted(
        [(idx, c) for idx, c in enumerate(cones) if idx not in placed_cones],
        key=lambda item: item[1].product_term_count,
        reverse=True,
    )
    for (_, cone), _ in zip(remaining, range(len(remaining))):
        bank = reg_pins if cone.mode == MacrocellMode.REGISTERED else comb_pins
        pin_num = next(p for p in bank if p not in used_olmc_pins)
        used_olmc_pins.add(pin_num)
        direction = "OUTPUT_REG" if cone.mode == MacrocellMode.REGISTERED else "OUTPUT_COMB"
        gal.pinout[pin_num] = GalPinAssignment(
            pin_number=pin_num,
            net_name=cone.output_net,
            direction=direction,
            equation=" # ".join(cone.sop_terms),
        )

    all_olmc_set = set(reg_pins) | set(comb_pins)
    # On PAL16R8/20R8, all 8 OLMCs are dedicated registered outputs (cannot be used as inputs)
    extra_inputs = [] if dev_type in ("PAL16R8", "PAL20R8") else [p for p in sorted(all_olmc_set) if p not in used_olmc_pins]
    all_in_pins = [p for p in (input_pool + extra_inputs) if p not in gal.pinout]

    output_nets = {c.output_net for c in cones}
    ext_inputs = sorted({inp for c in cones for inp in c.input_nets if inp not in output_nets and inp != clk_net})
    placed_inputs: set[str] = set()

    for pin_num, target_net in sorted(pin_locks.items()):
        for inp in ext_inputs:
            if inp not in placed_inputs and _net_matches(inp, target_net):
                if pin_num in gal.pinout:
                    raise ValueError(f"Pin {pin_num} on {dev_type} is already assigned; cannot lock input '{inp}'.")
                placed_inputs.add(inp)
                gal.pinout[pin_num] = GalPinAssignment(pin_number=pin_num, net_name=inp, direction="INPUT")
                if pin_num in all_in_pins:
                    all_in_pins.remove(pin_num)
                break

    for net_name, pin_num in zip([i for i in ext_inputs if i not in placed_inputs], all_in_pins):
        gal.pinout[pin_num] = GalPinAssignment(pin_number=pin_num, net_name=net_name, direction="INPUT")

    return gal
