from __future__ import annotations

from pathlib import Path

from kicad2gal.exporters.cupl_jedec import export_cupl_and_jedec, sanitize_cupl_name
from kicad2gal.exporters.report import export_markdown_report
from kicad2gal.exporters.truth_table import export_truth_table_csv
from kicad2gal.models import (
    ComponentUnit,
    ConsolidationStatus,
    Net,
    PhysicalComponent,
    PinConnection,
    VoltageDomain,
)
from kicad2gal.rules.device_loader import load_device_registry
from kicad2gal.rules.exclusion_engine import RuleAuditConfig, evaluate_components
from kicad2gal.solver.packer import SolverConfig, solve_gal_consolidation
from kicad2gal.synthesis.boolean_expr import const, minimize_to_sop, parse_equation_rhs, var
from kicad2gal.synthesis.graph_builder import build_logic_cones

DEVICES_DIR = Path(__file__).resolve().parents[1] / "devices"

def test_boolean_minimization_and_constant_folding() -> None:
    # !(1 & !0 & !A & B) -> A | !B
    ast = parse_equation_rhs(
        "!(G1 & !G2A_N & !A & B)",
        {"G1": const(True), "G2A_N": const(False), "A": var("A"), "B": var("B")},
    )
    active_vars, sop = minimize_to_sop(ast)
    assert active_vars == ["A", "B"]
    assert sop == ["!B", "A"]

def test_cupl_identifier_sanitization() -> None:
    assert sanitize_cupl_name("~{CS_ROM}") == "nCS_ROM"
    assert sanitize_cupl_name("04_Memory:~{CS_RAM}") == "nCS_RAM"
    assert len(sanitize_cupl_name("Net-(73.660_97.790)")) <= 8

def test_exclusion_rules_and_gal_packing(tmp_path: Path) -> None:
    registry = load_device_registry(DEVICES_DIR)
    assert "GAL16V8" in registry.plds
    assert "GAL22V10" in registry.plds

    # Synthetic 5V 74LS32 OR gate driving an external ROM chip select
    u_or = PhysicalComponent(
        ref="U1",
        value="74LS32",
        lib_id="74xx:74LS32",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                unit_number=1,
                pins={
                    "1": PinConnection("1", "A", "A15"),
                    "2": PinConnection("2", "B", "~{MREQ}"),
                    "3": PinConnection("3", "Y", "~{CS_ROM}"),
                },
            )
        },
    )
    # Synthetic 74LS06 open-collector driver (must be excluded)
    u_oc = PhysicalComponent(
        ref="U2",
        value="74LS06",
        lib_id="74xx:74LS06",
        voltage_domain=VoltageDomain.V5,
    )
    u_rom = PhysicalComponent(
        ref="U3",
        value="28C256",
        lib_id="Memory_EEPROM:28C256",
        voltage_domain=VoltageDomain.V5,
    )

    components = {"U1": u_or, "U2": u_oc, "U3": u_rom}
    nets = {
        "A15": Net(name="A15", receivers=[("U1", "1")]),
        "~{MREQ}": Net(name="~{MREQ}", receivers=[("U1", "2")]),
        "~{CS_ROM}": Net(name="~{CS_ROM}", drivers=[("U1", "3")], receivers=[("U3", "20")]),
    }

    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    assert u_or.status == ConsolidationStatus.ELIGIBLE
    assert u_oc.status != ConsolidationStatus.ELIGIBLE

    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].output_net == "~{CS_ROM}"
    assert cones[0].sop_terms == ["A15", "~{MREQ}"]

    plan = solve_gal_consolidation("test_board", components, cones, registry.plds, SolverConfig())
    assert [c.ref for c in plan.eliminated_components] == ["U1"]
    assert len(plan.synthesized_gals) == 1

    report = export_markdown_report(plan, tmp_path)
    csv_out = export_truth_table_csv(plan.synthesized_gals[0], tmp_path)
    pld_out, _ = export_cupl_and_jedec(plan.synthesized_gals[0], "test_board", tmp_path, compile_jedec=False)

    assert report.exists()
    assert csv_out.exists()
    assert "nCS_ROM = A15 + nMREQ" in pld_out.read_text(encoding="utf-8")

def test_pin_locking_configuration() -> None:
    from kicad2gal.models import LogicCone, MacrocellMode
    from kicad2gal.solver.packer import _assign_physical_pins

    cone = LogicCone(
        output_net="04_Memory:~{CS_ROM}",
        mode=MacrocellMode.COMBINATIONAL,
        input_nets=["A15", "~{MREQ}"],
        sop_terms=["A15", "~{MREQ}"],
        product_term_count=2,
        source_refs={"U1"},
    )
    gal = _assign_physical_pins(
        "GAL1",
        "GAL16V8",
        [cone],
        {},
        locks={15: "~{CS_ROM}", 4: "A15"},
    )
    assert gal.pinout[15].net_name == "04_Memory:~{CS_ROM}"
    assert gal.pinout[4].net_name == "A15"

def test_zero_ohm_jumper_folding() -> None:
    u_or = PhysicalComponent(
        ref="U1",
        value="74LS32",
        lib_id="74xx:74LS32",
        voltage_domain=VoltageDomain.V5,
        status=ConsolidationStatus.ELIGIBLE,
        units={
            1: ComponentUnit(
                unit_number=1,
                pins={
                    "1": PinConnection("1", "A", "A2"),
                    "2": PinConnection("2", "B", "ZERO"),
                    "3": PinConnection("3", "Y", "CS_OUT"),
                },
            )
        },
    )
    r_zero = PhysicalComponent(
        ref="R4",
        value="0",
        lib_id="Device:R",
        units={
            1: ComponentUnit(
                unit_number=1,
                pins={
                    "1": PinConnection("1", "", "GND"),
                    "2": PinConnection("2", "", "ZERO"),
                },
            )
        },
    )
    u_rom = PhysicalComponent(ref="U2", value="28C256", lib_id="Memory:28C256")
    components = {"U1": u_or, "R4": r_zero, "U2": u_rom}
    nets = {
        "A2": Net(name="A2", receivers=[("U1", "1")]),
        "ZERO": Net(name="ZERO", receivers=[("U1", "2"), ("R4", "2")]),
        "GND": Net(name="GND", is_power=True, receivers=[("R4", "1")]),
        "CS_OUT": Net(name="CS_OUT", drivers=[("U1", "3")], receivers=[("U2", "20")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].sop_terms == ["A2"]

def test_eprom_lut_and_verilog_handoff(tmp_path: Path) -> None:
    from kicad2gal.exporters.eprom_verilog import export_eprom_lut, export_portable_verilog
    from kicad2gal.models import LogicCone, MacrocellMode
    from kicad2gal.solver.packer import _assign_physical_pins

    cone = LogicCone(
        output_net="~{CS_ROM}",
        mode=MacrocellMode.COMBINATIONAL,
        input_nets=["A15", "~{MREQ}"],
        sop_terms=["A15", "~{MREQ}"],
        product_term_count=2,
        source_refs={"U1"},
    )
    gal = _assign_physical_pins("GAL1", "GAL16V8", [cone], {})
    b_path, h_path, summary = export_eprom_lut(gal, tmp_path, eprom_part="82S123")
    raw = b_path.read_bytes()
    assert len(raw) == 32
    # Address 0 (A15=0, ~MREQ=0) -> ~CS_ROM=0; Address 1,2,3 -> ~CS_ROM=1
    assert raw[0] == 0x00
    assert raw[1] == 0x01
    assert raw[2] == 0x01
    assert raw[3] == 0x01
    assert h_path.exists()
    assert "82S123" in summary

    v_path = export_portable_verilog(gal, "demo_sbc", tmp_path)
    v_text = v_path.read_text(encoding="utf-8")
    assert "assign nCS_ROM = A15 | nMREQ;" in v_text
