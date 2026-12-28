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

@dataclass
class SolverConfig:
    allowed_devices: list[str] = field(default_factory=lambda: ["GAL16V8", "GAL22V10"])
    eliminated_ic_reward: int = 100
    gal16v8_cost: int = 35
    gal22v10_cost: int = 45
    inter_gal_bridge_cost: int = 5
    reserve_spare_inputs: int = 1
    reserve_spare_olmcs: int = 1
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
            allowed_devices=list(sol.get("allowed_devices", ["GAL16V8", "GAL22V10"])),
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
        max_olmcs = (8 if self.dev_type == "GAL16V8" else 10) - cfg.reserve_spare_olmcs
        max_pins = (18 if self.dev_type == "GAL16V8" else 22) - (
            cfg.reserve_spare_inputs + cfg.reserve_spare_olmcs
        )
        max_pt = 8 if self.dev_type == "GAL16V8" else 16

        if len(self.cones) + 1 > max_olmcs:
            return False
        if cone.product_term_count > max_pt:
            return False
        if self.dev_type == "GAL16V8" and (cone.reset_net or cone.preset_net):
            return False

        # Enforce pin-lock affinity: if cone's output is locked to another GAL, reject here
        gal_designator = f"GAL{bin_index + 1}"
        for locked_gal, pin_map in cfg.pin_locking.items():
            if locked_gal != gal_designator and any(_net_matches(cone.output_net, n) for n in pin_map.values()):
                return False

        trial = self.cones + [cone]
        clocks = {c.clock_net for c in trial if c.clock_net}
        if len(clocks) > 1:
            return False

        out_nets = {c.output_net for c in trial}
        ext_in = {inp for c in trial for inp in c.input_nets if inp not in out_nets}
        total_pins = len(ext_in) + len(trial) + len(clocks)
        return total_pins <= max_pins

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
) -> ConsolidationPlan:
    """Packs LogicCones into the optimal mix of GAL16V8 and GAL22V10 packages."""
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

    best_score = -10**9
    best_bins: list[_BinState] = []

    eligible_set = set(eligible_refs)
    num_ics = len(eligible_refs)
    for mask in range(1, 1 << num_ics):
        target_ics = {eligible_refs[i] for i in range(num_ics) if (mask >> i) & 1}
        required_cones = [c for c in cones if c.source_refs & target_ics]
        if any(not (c.source_refs & eligible_set).issubset(target_ics) for c in required_cones):
            continue

        bins = _pack_cones_minimal_cost(required_cones, cfg)
        if bins is None:
            continue

        removable_count = sum(
            1 for r in target_ics if _is_fully_removable_ic(components[r])
        )
        gal_cost = sum(
            cfg.gal16v8_cost if b.dev_type == "GAL16V8" else cfg.gal22v10_cost
            for b in bins
        )
        bridge_penalty = len(_count_bridge_nets(bins)) * cfg.inter_gal_bridge_cost
        score = removable_count * cfg.eliminated_ic_reward - gal_cost - bridge_penalty
        if score > best_score:
            best_score = score
            best_bins = bins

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
        if comp.status != ConsolidationStatus.ELIGIBLE:
            retained.append(comp)
            continue
        dep_cones = [c for c in cones if ref in c.source_refs]
        all_absorbed = all(id(c) in packed_cone_ids for c in dep_cones)
        if all_absorbed and _is_fully_removable_ic(comp):
            eliminated.append(comp)
        elif not _is_fully_removable_ic(comp):
            comp.status = ConsolidationStatus.EXCLUDED_PARTIAL_CHIP
            absorbed_u = sorted(u.unit_number for u in comp.units.values() if not u.is_unused and u.is_eligible)
            kept_u = sorted(u.unit_number for u in comp.units.values() if not u.is_unused and not u.is_eligible)
            comp.status_reason = (
                f"Retained physically (units {kept_u} non-absorbable); units {absorbed_u} absorbed into GAL (freed as spares)."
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

def _pack_cones_minimal_cost(cones: list[LogicCone], cfg: SolverConfig) -> list[_BinState] | None:
    if not cones:
        return []
    # Sort locked cones first, then by clock domain & product terms descending
    locked_nets = {n for pmap in cfg.pin_locking.values() for n in pmap.values()}
    ordered = sorted(
        cones,
        key=lambda c: (
            0 if any(_net_matches(c.output_net, ln) for ln in locked_nets) else 1,
            c.clock_net or "",
            -c.product_term_count,
        ),
    )
    dev_order = [d for d in ("GAL16V8", "GAL22V10") if d in cfg.allowed_devices]
    if not dev_order:
        return None

    bins: list[_BinState] = []
    for cone in ordered:
        placed = False
        for idx, b in enumerate(bins):
            if b.can_fit(cone, cfg, bin_index=idx):
                b.cones.append(cone)
                placed = True
                break
        if not placed:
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
    return bins

def _assign_physical_pins(
    designator: str,
    dev_type: str,
    cones: list[LogicCone],
    pld_spec: dict[str, Any],
    locks: dict[int, str] | None = None,
) -> SynthesizedGal:
    pin_locks = locks or {}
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

    if dev_type == "GAL22V10":
        olmc_order = [18, 19, 17, 20, 16, 21, 15, 22, 14, 23]
        input_pool = [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13]
    else:
        olmc_order = [19, 18, 17, 16, 15, 14, 13, 12]
        input_pool = [2, 3, 4, 5, 6, 7, 8, 9]
        if not is_reg:
            input_pool.append(11)

    if clk_net:
        gal.pinout[1] = GalPinAssignment(pin_number=1, net_name=clk_net, direction="CLOCK")
    elif 1 not in input_pool:
        input_pool.insert(0, 1)

    used_olmc_pins: set[int] = set()
    placed_cones: set[int] = set()

    # 1. Place locked output cones onto their requested OLMC pins first
    for pin_num, target_net in sorted(pin_locks.items()):
        for idx, cone in enumerate(cones):
            if idx not in placed_cones and _net_matches(cone.output_net, target_net):
                if pin_num not in olmc_order:
                    raise ValueError(f"Pin {pin_num} on {dev_type} is not a valid OLMC output pin for '{cone.output_net}'.")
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

    # 2. Place remaining unlocked cones onto free OLMC pins (widest PT first)
    free_olmcs = [p for p in olmc_order if p not in used_olmc_pins]
    remaining = sorted(
        [(idx, c) for idx, c in enumerate(cones) if idx not in placed_cones],
        key=lambda item: item[1].product_term_count,
        reverse=True,
    )
    for (_, cone), pin_num in zip(remaining, free_olmcs):
        used_olmc_pins.add(pin_num)
        direction = "OUTPUT_REG" if cone.mode == MacrocellMode.REGISTERED else "OUTPUT_COMB"
        gal.pinout[pin_num] = GalPinAssignment(
            pin_number=pin_num,
            net_name=cone.output_net,
            direction=direction,
            equation=" # ".join(cone.sop_terms),
        )

    extra_inputs = [p for p in sorted(olmc_order) if p not in used_olmc_pins]
    all_in_pins = [p for p in (input_pool + extra_inputs) if p not in gal.pinout]

    output_nets = {c.output_net for c in cones}
    ext_inputs = sorted({inp for c in cones for inp in c.input_nets if inp not in output_nets})
    placed_inputs: set[str] = set()

    # 3. Place locked inputs first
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

    # 4. Place remaining unlocked inputs
    for net_name, pin_num in zip([i for i in ext_inputs if i not in placed_inputs], all_in_pins):
        gal.pinout[pin_num] = GalPinAssignment(pin_number=pin_num, net_name=net_name, direction="INPUT")

    return gal
