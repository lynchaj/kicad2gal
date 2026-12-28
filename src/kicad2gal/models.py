from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

class VoltageDomain(str, Enum):
    V5 = "5V"
    V3_3 = "3.3V"
    UNKNOWN = "UNKNOWN"

class ConsolidationStatus(str, Enum):
    ELIGIBLE = "eligible"
    PARTIALLY_CONSOLIDATED = "partially_consolidated"
    EXCLUDED_DEVICE_RULE = "excluded_device_rule"
    EXCLUDED_VOLTAGE_DOMAIN = "excluded_voltage_domain"
    EXCLUDED_TOPOLOGY_ASYNC = "excluded_topology_async"
    EXCLUDED_RC_OR_ANALOG = "excluded_rc_or_analog"
    EXCLUDED_USER_OVERRIDE = "excluded_user_override"
    EXCLUDED_PARTIAL_CHIP = "excluded_partial_chip"

class MacrocellMode(str, Enum):
    COMBINATIONAL = "combinational"
    REGISTERED = "registered"
    TRISTATE = "tristate"

@dataclass
class PinConnection:
    pin_number: str
    pin_name: str
    net_name: Optional[str]
    is_no_connect: bool = False

@dataclass
class ComponentUnit:
    unit_number: int
    pins: dict[str, PinConnection] = field(default_factory=dict)
    is_unused: bool = False
    is_eligible: bool = True
    exclusion_reason: str = ""
    status: ConsolidationStatus = ConsolidationStatus.ELIGIBLE
    status_reason: str = ""

@dataclass
class PhysicalComponent:
    """Represents a single physical IC package parsed from KiCad 10."""

    ref: str
    value: str
    lib_id: str
    footprint: str = ""
    voltage_domain: VoltageDomain = VoltageDomain.UNKNOWN
    is_5v_tolerant: bool = False
    units: dict[int, ComponentUnit] = field(default_factory=dict)
    status: ConsolidationStatus = ConsolidationStatus.ELIGIBLE
    status_reason: str = ""

@dataclass
class Net:
    """Represents a resolved electrical net across all schematic sheets."""

    name: str
    is_power: bool = False
    voltage_domain: VoltageDomain = VoltageDomain.UNKNOWN
    is_5v_tolerant: bool = False
    drivers: list[tuple[str, str]] = field(default_factory=list)
    receivers: list[tuple[str, str]] = field(default_factory=list)
    has_passive_rc: bool = False
    connects_to_external_io: bool = False

@dataclass
class LogicCone:
    """Synthesized Boolean or registered output equation ready for GAL packing."""

    output_net: str
    mode: MacrocellMode
    input_nets: list[str]
    sop_terms: list[str]
    product_term_count: int
    clock_net: Optional[str] = None
    reset_net: Optional[str] = None
    preset_net: Optional[str] = None
    oe_net: Optional[str] = None
    source_refs: set[str] = field(default_factory=set)
    source_units: set[tuple[str, int]] = field(default_factory=set)
    combinational_depth: int = 1

@dataclass
class GalPinAssignment:
    pin_number: int
    net_name: str
    direction: str
    equation: Optional[str] = None
    is_bridge_net: bool = False

@dataclass
class SynthesizedGal:
    """Represents one allocated GAL16V8 or GAL22V10 in the final solution."""

    designator: str
    device_type: str
    mode: str
    clock_net: Optional[str] = None
    global_oe_net: Optional[str] = None
    global_ar_expr: Optional[str] = None
    global_sp_expr: Optional[str] = None
    pinout: dict[int, GalPinAssignment] = field(default_factory=dict)
    absorbed_cones: list[LogicCone] = field(default_factory=list)

@dataclass
class ConsolidationPlan:
    """Complete solver output used to generate reports, CSVs, CUPL, and JEDEC files."""

    project_name: str
    eliminated_components: list[PhysicalComponent]
    retained_components: list[PhysicalComponent]
    synthesized_gals: list[SynthesizedGal]
    bridge_nets: list[str]
    timing_warnings: list[str] = field(default_factory=list)
