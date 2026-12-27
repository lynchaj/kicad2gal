from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kicad2gal.models import (
    ConsolidationStatus,
    Net,
    PhysicalComponent,
    VoltageDomain,
)
from kicad2gal.rules.device_loader import DeviceRegistry, LogicDeviceSpec


@dataclass
class RuleAuditConfig:
    """User configuration settings extracted from kicad2gal.yaml."""

    exclude_refs: set[str] = field(default_factory=set)
    force_include_refs: set[str] = field(default_factory=set)
    ignore_unused_units: dict[str, set[int]] = field(default_factory=dict)
    allow_3v3_to_5v_gal_input: bool = True
    tolerant_5v_components: set[str] = field(default_factory=set)
    tolerant_5v_nets: set[str] = field(default_factory=set)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RuleAuditConfig:
        vdom = raw.get("voltage_domains", {})
        comps = raw.get("components", {})
        unused_raw = comps.get("ignore_unused_units", {}) or {}
        return cls(
            exclude_refs=set(comps.get("exclude_refs", []) or []),
            force_include_refs=set(comps.get("force_include_refs", []) or []),
            ignore_unused_units={k: set(v) for k, v in unused_raw.items()},
            allow_3v3_to_5v_gal_input=bool(vdom.get("allow_3v3_to_5v_gal_input", True)),
            tolerant_5v_components=set(vdom.get("5v_tolerant_components", []) or []),
            tolerant_5v_nets=set(vdom.get("5v_tolerant_nets", []) or []),
        )


def evaluate_components(
    components: dict[str, PhysicalComponent],
    nets: dict[str, Net],
    registry: DeviceRegistry,
    config: RuleAuditConfig | None = None,
) -> dict[str, LogicDeviceSpec]:
    """Classifies all schematic components as eligible or excluded with reasons."""
    cfg = config or RuleAuditConfig()
    matched_specs: dict[str, LogicDeviceSpec] = {}

    for ref, comp in components.items():
        if ref in cfg.exclude_refs:
            comp.status = ConsolidationStatus.EXCLUDED_USER_OVERRIDE
            comp.status_reason = "Explicitly excluded in kicad2gal.yaml (exclude_refs)."
            continue

        spec = registry.match_logic_device(comp.value, comp.lib_id)
        if not spec:
            comp.status = ConsolidationStatus.EXCLUDED_DEVICE_RULE
            comp.status_reason = f"Non-glue-logic or unsupported device ({comp.value})."
            continue

        matched_specs[ref] = spec
        _apply_user_unused_overrides(comp, cfg)

        if ref in cfg.force_include_refs:
            comp.status = ConsolidationStatus.ELIGIBLE
            comp.status_reason = "Force-included by user configuration."
            continue

        if spec.consolidation_policy == "never":
            comp.status = ConsolidationStatus.EXCLUDED_DEVICE_RULE
            comp.status_reason = spec.exclusion_reason or f"{spec.name} is never consolidatable."
            continue

        if not _check_voltage_safety(comp, nets, cfg):
            continue

        if spec.consolidation_policy == "conditional":
            if not _check_conditional_topology(comp, spec, nets, components):
                continue

        comp.status = ConsolidationStatus.ELIGIBLE
        comp.status_reason = f"Eligible ({spec.name}, {comp.voltage_domain.value})."

    return matched_specs


def _apply_user_unused_overrides(comp: PhysicalComponent, cfg: RuleAuditConfig) -> None:
    ignored_units = cfg.ignore_unused_units.get(comp.ref, set())
    for unit_num in ignored_units:
        if unit_num in comp.units:
            comp.units[unit_num].is_unused = True


def _check_voltage_safety(
    comp: PhysicalComponent,
    nets: dict[str, Net],
    cfg: RuleAuditConfig,
) -> bool:
    if comp.voltage_domain == VoltageDomain.V3_3:
        comp.status = ConsolidationStatus.EXCLUDED_VOLTAGE_DOMAIN
        comp.status_reason = "IC is powered by 3.3V domain; cannot be absorbed into a 5V GAL."
        return False

    # Check if any active output of this IC feeds a 3.3V receiver without 5V tolerance
    for unit in comp.units.values():
        if unit.is_unused:
            continue
        for pin in unit.pins.values():
            if not pin.net_name or pin.net_name not in nets:
                continue
            net = nets[pin.net_name]
            if (comp.ref, pin.pin_number) not in net.drivers:
                continue
            if net.name in cfg.tolerant_5v_nets or net.is_5v_tolerant:
                continue
            for rx_ref, _ in net.receivers:
                if rx_ref in cfg.tolerant_5v_components:
                    continue
                if net.voltage_domain == VoltageDomain.V3_3:
                    comp.status = ConsolidationStatus.EXCLUDED_VOLTAGE_DOMAIN
                    comp.status_reason = (
                        f"Output net '{net.name}' drives 3.3V logic; 5V GAL output requires level translation."
                    )
                    return False
    return True


def _check_conditional_topology(
    comp: PhysicalComponent,
    spec: LogicDeviceSpec,
    nets: dict[str, Net],
    components: dict[str, PhysicalComponent],
) -> bool:
    conds = spec.conditions

    if conds.get("forbid_passive_rc_on_inputs") or conds.get("forbid_external_connector_inputs"):
        for unit in comp.units.values():
            if unit.is_unused:
                continue
            for pin in unit.pins.values():
                if not pin.net_name or pin.net_name not in nets:
                    continue
                net = nets[pin.net_name]
                if (comp.ref, pin.pin_number) not in net.receivers:
                    continue
                if conds.get("forbid_passive_rc_on_inputs") and net.has_passive_rc:
                    comp.status = ConsolidationStatus.EXCLUDED_RC_OR_ANALOG
                    comp.status_reason = (
                        f"Schmitt-trigger input on net '{net.name}' connects to passive RC network."
                    )
                    return False
                if conds.get("forbid_external_connector_inputs") and net.connects_to_external_io:
                    comp.status = ConsolidationStatus.EXCLUDED_RC_OR_ANALOG
                    comp.status_reason = (
                        f"Schmitt-trigger input on net '{net.name}' connects directly to external I/O connector."
                    )
                    return False

    if conds.get("require_synchronous_clock"):
        if not _has_clean_synchronous_clock(comp, nets, components):
            return False

    return True


def _has_clean_synchronous_clock(
    comp: PhysicalComponent,
    nets: dict[str, Net],
    components: dict[str, PhysicalComponent],
) -> bool:
    clk_nets: set[str] = set()
    for unit in comp.units.values():
        if unit.is_unused:
            continue
        for pin in unit.pins.values():
            if pin.pin_name.upper() in ("CLK", "CP") and pin.net_name:
                clk_nets.add(pin.net_name)

    if len(clk_nets) > 1:
        comp.status = ConsolidationStatus.EXCLUDED_TOPOLOGY_ASYNC
        comp.status_reason = f"Multiple independent clock nets ({sorted(clk_nets)}) cannot share single GAL clock."
        return False

    for clk_name in clk_nets:
        net = nets.get(clk_name)
        if not net:
            continue
        for drv_ref, _ in net.drivers:
            drv_comp = components.get(drv_ref)
            if drv_comp and any(tag in drv_comp.value.upper() for tag in ("74", "CD40")):
                # Driven by discrete logic (gated clock or ripple counter)
                if not any(osc in drv_comp.lib_id.upper() for osc in ("OSCILLATOR", "CXO")):
                    comp.status = ConsolidationStatus.EXCLUDED_TOPOLOGY_ASYNC
                    comp.status_reason = (
                        f"Clock net '{clk_name}' is driven by discrete logic ({drv_ref}), indicating gated/ripple clocking."
                    )
                    return False
    return True
