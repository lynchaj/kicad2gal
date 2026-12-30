from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kicad2gal.models import (
    ComponentUnit,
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
    """Classifies components and individual units as eligible or excluded."""
    cfg = config or RuleAuditConfig()
    matched_specs: dict[str, LogicDeviceSpec] = {}

    for ref, comp in components.items():
        if ref in cfg.exclude_refs:
            comp.status = ConsolidationStatus.EXCLUDED_USER_OVERRIDE
            comp.status_reason = "Explicitly excluded in kicad2gal.yaml (exclude_refs)."
            _set_all_units(comp, False, comp.status_reason)
            continue

        spec = registry.match_logic_device(comp.value, comp.lib_id)
        if not spec:
            comp.status = ConsolidationStatus.EXCLUDED_DEVICE_RULE
            comp.status_reason = f"Non-glue-logic or unsupported device ({comp.value})."
            _set_all_units(comp, False, comp.status_reason)
            continue

        matched_specs[ref] = spec
        _apply_user_unused_overrides(comp, cfg)

        if ref in cfg.force_include_refs:
            comp.status = ConsolidationStatus.ELIGIBLE
            comp.status_reason = "Force-included by user configuration."
            _set_all_units(comp, True, comp.status_reason)
            continue

        if spec.consolidation_policy == "never":
            comp.status = ConsolidationStatus.EXCLUDED_DEVICE_RULE
            comp.status_reason = spec.exclusion_reason or f"{spec.name} is never consolidatable."
            _set_all_units(comp, False, comp.status_reason)
            continue

        if not _check_voltage_safety(comp, nets, cfg):
            _set_all_units(comp, False, comp.status_reason)
            continue

        if spec.consolidation_policy == "conditional":
            _evaluate_units_conditionally(comp, spec, nets, components)
            continue

        comp.status = ConsolidationStatus.ELIGIBLE
        comp.status_reason = f"Eligible ({spec.name}, {comp.voltage_domain.value})."
        _set_all_units(comp, True, comp.status_reason)

    return matched_specs

def _set_all_units(comp: PhysicalComponent, eligible: bool, reason: str) -> None:
    for unit in comp.units.values():
        if not unit.is_unused:
            unit.is_eligible = eligible
            unit.exclusion_reason = "" if eligible else reason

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

def _evaluate_units_conditionally(
    comp: PhysicalComponent,
    spec: LogicDeviceSpec,
    nets: dict[str, Net],
    components: dict[str, PhysicalComponent],
) -> None:
    """Evaluates each functional unit independently so clean gates can be absorbed."""
    conds = spec.conditions
    is_open_collector = spec.electrical.get("output_type") == "open_collector"
    eligible_units: list[int] = []
    excluded_reasons: list[str] = []

    for unum, unit in sorted(comp.units.items()):
        sig_pins = [p for p in unit.pins.values() if p.pin_name.upper() not in ("VCC", "VDD", "GND", "VSS")]
        if not sig_pins or unit.is_unused:
            unit.is_unused = True
            unit.is_eligible = False
            continue

        unit_ok, reason = _audit_single_unit(comp, unit, spec, conds, is_open_collector, nets, components)
        unit.is_eligible = unit_ok
        unit.exclusion_reason = "" if unit_ok else reason
        if unit_ok:
            eligible_units.append(unum)
        else:
            excluded_reasons.append(f"Unit {unum}: {reason}")

    if eligible_units:
        comp.status = ConsolidationStatus.ELIGIBLE
        if excluded_reasons:
            comp.status_reason = (
                f"Partially eligible (units {eligible_units} absorbed; " + "; ".join(excluded_reasons) + ")"
            )
        else:
            comp.status_reason = f"Eligible ({spec.name}, {comp.voltage_domain.value})."
    else:
        comp.status = (
            ConsolidationStatus.EXCLUDED_TOPOLOGY_ASYNC
            if conds.get("require_synchronous_clock")
            else ConsolidationStatus.EXCLUDED_RC_OR_ANALOG
        )
        comp.status_reason = "; ".join(excluded_reasons) or spec.exclusion_reason

def _audit_single_unit(
    comp: PhysicalComponent,
    unit: ComponentUnit,
    spec: LogicDeviceSpec,
    conds: dict[str, Any],
    is_open_collector: bool,
    nets: dict[str, Net],
    components: dict[str, PhysicalComponent],
) -> tuple[bool, str]:
    for pin in unit.pins.values():
        if not pin.net_name or pin.net_name not in nets:
            continue
        net = nets[pin.net_name]
        is_driver = (comp.ref, pin.pin_number) in net.drivers
        is_receiver = (comp.ref, pin.pin_number) in net.receivers

        if is_receiver:
            if conds.get("forbid_passive_rc_on_inputs") and net.has_passive_rc:
                return False, f"Input net '{net.name}' connects to passive RC network."
            if conds.get("forbid_external_connector_inputs") and net.connects_to_external_io:
                return False, f"Input net '{net.name}' connects to external I/O connector."

        if is_driver and (is_open_collector or conds.get("require_point_to_point_output")):
            if net.connects_to_external_io:
                return False, f"Open-collector output '{net.name}' is exposed on external connector."
            if len(net.drivers) > 1 and not is_open_collector:
                return False, f"Output '{net.name}' has multiple non-open-collector drivers."
            if len(net.drivers) > 1 and is_open_collector:
                for drv_ref, drv_pin in net.drivers:
                    drv_comp = components.get(drv_ref)
                    if not drv_comp:
                        continue
                    if drv_comp.status == ConsolidationStatus.EXCLUDED_DEVICE_RULE or drv_comp.status == ConsolidationStatus.EXCLUDED_USER_OVERRIDE:
                        return False, f"Open-collector output '{net.name}' shares net with non-absorbable driver ({drv_ref})."

    if conds.get("require_constant_enable"):
        pin_to_yaml_role: dict[str, str] = {}
        for pkg in (spec.packages or {}).values():
            raw_units = pkg.get("units") or []
            iter_units = raw_units.values() if isinstance(raw_units, dict) else raw_units
            for u in iter_units:
                if u.get("unit") == unit.unit_number:
                    for rname, pnum in (u.get("inputs") or {}).items():
                        pin_to_yaml_role[str(pnum)] = str(rname).upper()
        for pconn in unit.pins.values():
            yaml_role = pin_to_yaml_role.get(str(pconn.pin_number), "")
            role = (pconn.pin_name or "").upper()
            is_oe_pin = (
                yaml_role.startswith("OE")
                or role.startswith("OE")
                or role in ("C", "~{C}", "E", "~{E}", "G", "~{G}", "EN", "~{EN}", "~{OE}", "~{1OE}", "~{2OE}", "1G", "2G", "~{1G}", "~{2G}")
            )
            if is_oe_pin:
                en_label = pconn.pin_name or yaml_role
                if not pconn.net_name or pconn.is_no_connect:
                    return False, f"Tri-state enable '{en_label}' is floating."
                clean_en = _resolve_jumper_power_net(pconn.net_name, nets, components)
                if clean_en not in ("GND", "VSS", "+5V", "VCC", "VDD", "VDD_5V"):
                    return False, f"Tri-state enable '{en_label}' ('{pconn.net_name}') is dynamically driven."
                is_act_low = yaml_role.endswith("_N") or role.endswith("_N") or role.startswith("~")
                if is_act_low and clean_en not in ("GND", "VSS"):
                    return False, f"Active-low tri-state enable '{pconn.pin_name}' is tied HIGH (permanently disabled)."
                if not is_act_low and clean_en not in ("+5V", "VCC", "VDD", "VDD_5V"):
                    return False, f"Active-high tri-state enable '{pconn.pin_name}' is tied LOW (permanently disabled)."

    if conds.get("require_synchronous_clock"):
        for pin in unit.pins.values():
            if pin.pin_name.upper() in ("CLK", "CP") and pin.net_name:
                net = nets.get(pin.net_name)
                if not net:
                    continue
                for drv_ref, _ in net.drivers:
                    drv_comp = components.get(drv_ref)
                    if drv_comp and any(tag in drv_comp.value.upper() for tag in ("74", "CD40")):
                        if not any(osc in drv_comp.lib_id.upper() for osc in ("OSCILLATOR", "CXO")):
                            return False, f"Clock net '{pin.net_name}' driven by discrete logic ({drv_ref})."

    return True, ""


def _resolve_jumper_power_net(
    net_name: str,
    nets: dict[str, Net],
    components: dict[str, PhysicalComponent],
) -> str:
    """Resolves direct power rails or single-hop 0-ohm jumper nets (e.g. ZERO->GND, ONE->+5V)."""
    clean = net_name.split(":")[-1].upper()
    power_rails = {"GND", "VSS", "+5V", "VCC", "VDD", "VDD_5V"}
    if clean in power_rails:
        return clean
    net = nets.get(net_name)
    if not net:
        return clean
    for ref, _ in net.drivers + net.receivers:
        comp = components.get(ref)
        if not comp:
            continue
        val_up = comp.value.strip().upper()
        is_res = comp.lib_id.endswith(":R") or "-R-" in comp.lib_id or "JUMPER" in comp.lib_id.upper()
        if is_res and val_up in ("0", "0R", "0OHM", "0.0", "JUMPER", "SHORT"):
            u1 = comp.units.get(1)
            if not u1:
                continue
            others = [p.net_name for p in u1.pins.values() if p.net_name and p.net_name != net_name]
            if len(others) == 1:
                other_clean = others[0].split(":")[-1].upper()
                if other_clean in power_rails:
                    return other_clean
    return clean
