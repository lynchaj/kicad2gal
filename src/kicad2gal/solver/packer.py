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

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SolverConfig:
        sol = raw.get("solver", {}) or {}
        wts = sol.get("weights", {}) or {}
        return cls(
            allowed_devices=list(sol.get("allowed_devices", ["GAL16V8", "GAL22V10"])),
            eliminated_ic_reward=int(wts.get("eliminated_ic_reward", 100)),
            gal16v8_cost=int(wts.get("gal16v8_cost", 35)),
            gal22v10_cost=int(wts.get("gal22v10_cost", 45)),
            inter_gal_bridge_cost=int(wts.get("inter_gal_bridge_cost", 5)),
            reserve_spare_inputs=int(sol.get("reserve_spare_inputs", 1)),
            reserve_spare_olmcs=int(sol.get("reserve_spare_olmcs", 1)),
            max_solve_time_sec=int(sol.get("max_solve_time_sec", 30)),
        )


@dataclass
class _BinState:
    dev_type: str
    cones: list[LogicCone] = field(default_factory=list)

    def can_fit(self, cone: LogicCone, cfg: SolverConfig) -> bool:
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

        trial = self.cones + [cone]
        clocks = {c.clock_net for c in trial if c.clock_net}
        if len(clocks) > 1:
            return False

        out_nets = {c.output_net for c in trial}
        ext_in = {inp for c in trial for inp in c.input_nets if inp not in out_nets}
        total_pins = len(ext_in) + len(trial) + len(clocks)
        return total_pins <= max_pins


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

    best_score = 0
    best_bins: list[_BinState] = []

    # Evaluate every subset of eligible ICs to guarantee 100% whole-chip elimination
    num_ics = len(eligible_refs)
    for mask in range(1, 1 << num_ics):
        target_ics = {eligible_refs[i] for i in range(num_ics) if (mask >> i) & 1}
        required_cones = [c for c in cones if c.source_refs & target_ics]
        # Reject subset if any required cone depends on an excluded IC
        if any(not c.source_refs.issubset(target_ics) for c in required_cones):
            continue

        bins = _pack_cones_minimal_cost(required_cones, cfg)
        if bins is None:
            continue

        gal_cost = sum(
            cfg.gal16v8_cost if b.dev_type == "GAL16V8" else cfg.gal22v10_cost
            for b in bins
        )
        score = len(target_ics) * cfg.eliminated_ic_reward - gal_cost
        if score > best_score:
            best_score = score
            best_bins = bins

    synthesized_gals = [
        _assign_physical_pins(f"GAL{i + 1}", b.dev_type, b.cones, pld_specs.get(b.dev_type, {}))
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
        if all(id(c) in packed_cone_ids for c in dep_cones):
            eliminated.append(comp)
        else:
            comp.status = ConsolidationStatus.EXCLUDED_PARTIAL_CHIP
            comp.status_reason = "Retained: absorbing remaining gates yields 0 net package savings."
            retained.append(comp)

    all_out_nets = {c.output_net for g in synthesized_gals for c in g.absorbed_cones}
    bridge_nets = sorted(
        {inp for g in synthesized_gals for c in g.absorbed_cones for inp in c.input_nets} & all_out_nets
    )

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
    ordered = sorted(cones, key=lambda c: (c.clock_net or "", -c.product_term_count))
    dev_order = [d for d in ("GAL16V8", "GAL22V10") if d in cfg.allowed_devices]
    if not dev_order:
        return None

    bins: list[_BinState] = []
    for cone in ordered:
        placed = False
        for b in bins:
            if b.can_fit(cone, cfg):
                b.cones.append(cone)
                placed = True
                break
        if not placed:
            for dev in dev_order:
                new_bin = _BinState(dev_type=dev)
                if new_bin.can_fit(cone, cfg):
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
) -> SynthesizedGal:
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

    sorted_cones = sorted(cones, key=lambda c: c.product_term_count, reverse=True)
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
    for cone, pin_num in zip(sorted_cones, olmc_order):
        used_olmc_pins.add(pin_num)
        direction = "OUTPUT_REG" if cone.mode == MacrocellMode.REGISTERED else "OUTPUT_COMB"
        eq_rhs = " # ".join(cone.sop_terms)
        gal.pinout[pin_num] = GalPinAssignment(
            pin_number=pin_num,
            net_name=cone.output_net,
            direction=direction,
            equation=eq_rhs,
        )

    extra_inputs = [p for p in sorted(olmc_order) if p not in used_olmc_pins]
    all_in_pins = input_pool + extra_inputs

    output_nets = {c.output_net for c in cones}
    ext_inputs = sorted({inp for c in cones for inp in c.input_nets if inp not in output_nets})
    for net_name, pin_num in zip(ext_inputs, all_in_pins):
        gal.pinout[pin_num] = GalPinAssignment(
            pin_number=pin_num,
            net_name=net_name,
            direction="INPUT",
        )

    return gal
