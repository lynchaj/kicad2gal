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

    plan = solve_gal_consolidation("test_board", components, cones, registry.plds, SolverConfig(min_net_package_reduction=0))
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

def test_pullup_and_pulldown_only_folding() -> None:
    # 74LS08 AND2 with pin 1 = SIG_A and pin 2 = pulled-up only net -> simplifies to SIG_A
    u_and = PhysicalComponent(
        ref="U1",
        value="74LS08",
        lib_id="74xx:74LS08",
        voltage_domain=VoltageDomain.V5,
        status=ConsolidationStatus.ELIGIBLE,
        units={
            1: ComponentUnit(
                unit_number=1,
                pins={
                    "1": PinConnection("1", "A", "SIG_A"),
                    "2": PinConnection("2", "B", "PU_ONLY"),
                    "3": PinConnection("3", "Y", "OUT_Y"),
                },
            )
        },
    )
    r_pu = PhysicalComponent(
        ref="R10",
        value="4.7k",
        lib_id="Device:R",
        units={
            1: ComponentUnit(
                unit_number=1,
                pins={
                    "1": PinConnection("1", "", "+5V"),
                    "2": PinConnection("2", "", "PU_ONLY"),
                },
            )
        },
    )
    u_rom = PhysicalComponent(ref="U2", value="28C256", lib_id="Memory:28C256")
    components = {"U1": u_and, "R10": r_pu, "U2": u_rom}
    nets = {
        "SIG_A": Net(name="SIG_A", receivers=[("U1", "1")]),
        "PU_ONLY": Net(name="PU_ONLY", receivers=[("U1", "2"), ("R10", "2")]),
        "+5V": Net(name="+5V", is_power=True, receivers=[("R10", "1")]),
        "OUT_Y": Net(name="OUT_Y", drivers=[("U1", "3")], receivers=[("U2", "20")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].sop_terms == ["SIG_A"]
    assert cones[0].input_nets == ["SIG_A"]

def test_open_collector_wired_and() -> None:
    # Two 74LS05 open-collector inverters tied to BUS_OC with a 4.7k pull-up to +5V -> !IN_A & !IN_B
    u_oc = PhysicalComponent(
        ref="U1",
        value="74LS05",
        lib_id="74xx:74LS05",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(1, {"1": PinConnection("1", "A", "IN_A"), "2": PinConnection("2", "Y", "BUS_OC")}),
            2: ComponentUnit(2, {"3": PinConnection("3", "A", "IN_B"), "4": PinConnection("4", "Y", "BUS_OC")}),
        },
    )
    r_pu = PhysicalComponent(
        ref="R1",
        value="4.7k",
        lib_id="Device:R",
        units={1: ComponentUnit(1, {"1": PinConnection("1", "", "+5V"), "2": PinConnection("2", "", "BUS_OC")})},
    )
    u_rom = PhysicalComponent(ref="U2", value="28C256", lib_id="Memory:28C256")
    components = {"U1": u_oc, "R1": r_pu, "U2": u_rom}
    nets = {
        "IN_A": Net(name="IN_A", receivers=[("U1", "1")]),
        "IN_B": Net(name="IN_B", receivers=[("U1", "3")]),
        "+5V": Net(name="+5V", is_power=True, receivers=[("R1", "1")]),
        "BUS_OC": Net(name="BUS_OC", drivers=[("U1", "2"), ("U1", "4")], receivers=[("R1", "2"), ("U2", "20")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].output_net == "BUS_OC"
    assert cones[0].sop_terms == ["!IN_A & !IN_B"]

def test_diode_and_network() -> None:
    # Two 1N4148 anodes tied to AND_NODE with a 4.7k pull-up to +5V -> SIG_1 & SIG_2
    d1 = PhysicalComponent(
        ref="D1",
        value="1N4148",
        lib_id="Diode:1N4148",
        units={1: ComponentUnit(1, {"1": PinConnection("1", "K", "SIG_1"), "2": PinConnection("2", "A", "AND_NODE")})},
    )
    d2 = PhysicalComponent(
        ref="D2",
        value="1N4148",
        lib_id="Diode:1N4148",
        units={1: ComponentUnit(1, {"1": PinConnection("1", "K", "SIG_2"), "2": PinConnection("2", "A", "AND_NODE")})},
    )
    r_pu = PhysicalComponent(
        ref="R2",
        value="4.7k",
        lib_id="Device:R",
        units={1: ComponentUnit(1, {"1": PinConnection("1", "", "+5V"), "2": PinConnection("2", "", "AND_NODE")})},
    )
    u_inv = PhysicalComponent(
        ref="U1",
        value="74LS04",
        lib_id="74xx:74LS04",
        voltage_domain=VoltageDomain.V5,
        units={1: ComponentUnit(1, {"1": PinConnection("1", "A", "AND_NODE"), "2": PinConnection("2", "Y", "OUT_N")})},
    )
    u_rom = PhysicalComponent(ref="U2", value="28C256", lib_id="Memory:28C256")
    components = {"D1": d1, "D2": d2, "R2": r_pu, "U1": u_inv, "U2": u_rom}
    nets = {
        "SIG_1": Net(name="SIG_1", receivers=[("D1", "1")]),
        "SIG_2": Net(name="SIG_2", receivers=[("D2", "1")]),
        "+5V": Net(name="+5V", is_power=True, receivers=[("R2", "1")]),
        "AND_NODE": Net(name="AND_NODE", receivers=[("D1", "2"), ("D2", "2"), ("R2", "2"), ("U1", "1")]),
        "OUT_N": Net(name="OUT_N", drivers=[("U1", "2")], receivers=[("U2", "20")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].output_net == "OUT_N"
    assert cones[0].sop_terms == ["!SIG_1", "!SIG_2"]

def test_series_damping_resistor_passthrough() -> None:
    # 74LS04 -> 33R damping resistor -> 74LS08 AND2 collapses cleanly across the resistor
    u_inv = PhysicalComponent(
        ref="U1",
        value="74LS04",
        lib_id="74xx:74LS04",
        voltage_domain=VoltageDomain.V5,
        units={1: ComponentUnit(1, {"1": PinConnection("1", "A", "RAW_A"), "2": PinConnection("2", "Y", "PRE_R")})},
    )
    r_damp = PhysicalComponent(
        ref="R5",
        value="33R",
        lib_id="Device:R",
        units={1: ComponentUnit(1, {"1": PinConnection("1", "", "PRE_R"), "2": PinConnection("2", "", "POST_R")})},
    )
    u_and = PhysicalComponent(
        ref="U2",
        value="74LS08",
        lib_id="74xx:74LS08",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                1,
                {
                    "1": PinConnection("1", "A", "POST_R"),
                    "2": PinConnection("2", "B", "EN_B"),
                    "3": PinConnection("3", "Y", "CS_FINAL"),
                },
            )
        },
    )
    u_rom = PhysicalComponent(ref="U3", value="28C256", lib_id="Memory:28C256")
    components = {"U1": u_inv, "R5": r_damp, "U2": u_and, "U3": u_rom}
    nets = {
        "RAW_A": Net(name="RAW_A", receivers=[("U1", "1")]),
        "PRE_R": Net(name="PRE_R", drivers=[("U1", "2")], receivers=[("R5", "1")]),
        "POST_R": Net(name="POST_R", receivers=[("R5", "2"), ("U2", "1")]),
        "EN_B": Net(name="EN_B", receivers=[("U2", "2")]),
        "CS_FINAL": Net(name="CS_FINAL", drivers=[("U2", "3")], receivers=[("U3", "20")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].output_net == "CS_FINAL"
    assert cones[0].sop_terms == ["!RAW_A & EN_B"]

def test_synchronous_74ls163_state_machine_to_gal22v10(tmp_path: Path) -> None:
    from kicad2gal.models import MacrocellMode
    # 74LS163 wired as a modulo-10 BCD counter / state machine:
    # U2 (74LS00) detects state 9 (Q3 & Q0) -> ~LOAD = !(Q3 & Q0), with D0..D3 tied to GND (0000)
    u_cnt = PhysicalComponent(
        ref="U1",
        value="74LS163",
        lib_id="74xx:74LS163",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                1,
                {
                    "1": PinConnection("1", "CLR_N", "+5V"),
                    "2": PinConnection("2", "CLK", "SYS_CLK"),
                    "3": PinConnection("3", "D0", "GND"),
                    "4": PinConnection("4", "D1", "GND"),
                    "5": PinConnection("5", "D2", "GND"),
                    "6": PinConnection("6", "D3", "GND"),
                    "7": PinConnection("7", "ENP", "CNT_EN"),
                    "9": PinConnection("9", "LOAD_N", "nLOAD_9"),
                    "10": PinConnection("10", "ENT", "CNT_EN"),
                    "11": PinConnection("11", "Q3", "ST_Q3"),
                    "12": PinConnection("12", "Q2", "ST_Q2"),
                    "13": PinConnection("13", "Q1", "ST_Q1"),
                    "14": PinConnection("14", "Q0", "ST_Q0"),
                    "15": PinConnection("15", "RCO", "TERM_CNT"),
                },
            )
        },
    )
    u_nand = PhysicalComponent(
        ref="U2",
        value="74LS00",
        lib_id="74xx:74LS00",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                1,
                {
                    "1": PinConnection("1", "A", "ST_Q3"),
                    "2": PinConnection("2", "B", "ST_Q0"),
                    "3": PinConnection("3", "Y", "nLOAD_9"),
                },
            )
        },
    )
    u_ext = PhysicalComponent(ref="U3", value="28C256", lib_id="Memory:28C256")
    components = {"U1": u_cnt, "U2": u_nand, "U3": u_ext}
    nets = {
        "+5V": Net(name="+5V", is_power=True, receivers=[("U1", "1")]),
        "GND": Net(name="GND", is_power=True, receivers=[("U1", "3"), ("U1", "4"), ("U1", "5"), ("U1", "6")]),
        "SYS_CLK": Net(name="SYS_CLK", receivers=[("U1", "2")]),
        "CNT_EN": Net(name="CNT_EN", receivers=[("U1", "7"), ("U1", "10")]),
        "nLOAD_9": Net(name="nLOAD_9", drivers=[("U2", "3")], receivers=[("U1", "9")]),
        "ST_Q3": Net(name="ST_Q3", drivers=[("U1", "11")], receivers=[("U2", "1"), ("U3", "1")]),
        "ST_Q2": Net(name="ST_Q2", drivers=[("U1", "12")], receivers=[("U3", "2")]),
        "ST_Q1": Net(name="ST_Q1", drivers=[("U1", "13")], receivers=[("U3", "3")]),
        "ST_Q0": Net(name="ST_Q0", drivers=[("U1", "14")], receivers=[("U2", "2"), ("U3", "4")]),
        "TERM_CNT": Net(name="TERM_CNT", drivers=[("U1", "15")], receivers=[("U3", "5")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    by_out = {c.output_net: c for c in cones}

    # Verify RCO equation and registered next-state equations
    assert by_out["TERM_CNT"].sop_terms == ["CNT_EN & ST_Q0 & ST_Q1 & ST_Q2 & ST_Q3"]
    assert by_out["ST_Q0"].mode == MacrocellMode.REGISTERED
    assert by_out["ST_Q0"].sop_terms == ["!CNT_EN & !ST_Q3 & ST_Q0", "!ST_Q0 & CNT_EN"]

    plan = solve_gal_consolidation("bcd_fsm", components, cones, registry.plds, SolverConfig())
    assert {c.ref for c in plan.eliminated_components} == {"U1", "U2"}
    assert len(plan.synthesized_gals) == 1
    pld_path, _ = export_cupl_and_jedec(plan.synthesized_gals[0], "bcd_fsm", tmp_path, compile_jedec=True)
    assert pld_path.exists()

def test_negated_xor_and_no_negative_package_reduction() -> None:
    from kicad2gal.models import LogicCone, MacrocellMode
    from kicad2gal.synthesis.boolean_expr import BoolNode, minimize_to_sop, var

    # !(A ^ B) must expand to (!A & !B) | (A & B), never 'b'0
    xnor_ast = BoolNode("NOT", args=(BoolNode("XOR", args=(var("A"), var("B"))),))
    _, terms = minimize_to_sop(xnor_ast)
    assert terms == ["!A & !B", "A & B"]

    # If only 1 gate on a partially constrained chip is eligible (0 removable ICs),
    # solve_gal_consolidation must NOT add a GAL for a -1 net package reduction.
    u_partial = PhysicalComponent(
        ref="U8",
        value="74LS06",
        lib_id="74xx:74LS06",
        voltage_domain=VoltageDomain.V5,
        status=ConsolidationStatus.ELIGIBLE,
        units={
            1: ComponentUnit(1, {"1": PinConnection("1", "A", "IN_1"), "2": PinConnection("2", "Y", "OUT_1")}, is_eligible=True),
            2: ComponentUnit(2, {"3": PinConnection("3", "A", "IN_2"), "4": PinConnection("4", "Y", "EXT_BUS")}, is_eligible=False),
        },
    )
    cone = LogicCone(
        output_net="OUT_1",
        mode=MacrocellMode.COMBINATIONAL,
        input_nets=["IN_1"],
        sop_terms=["!IN_1"],
        product_term_count=1,
        source_refs={"U8"},
        source_units={( "U8", 1 )},
    )
    plan = solve_gal_consolidation("no_gain", {"U8": u_partial}, [cone], {}, SolverConfig())
    assert plan.synthesized_gals == []
    assert plan.eliminated_components == []

def test_batch_a_and_b_new_logic_devices() -> None:
    # Verify 74LS133 13-input NAND, 74LS367 buffer (with ~OE tied GND), and CD4011 NAND2
    u_nand13 = PhysicalComponent(
        ref="U1",
        value="74LS133",
        lib_id="74xx:74LS133",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                1,
                {
                    "1": PinConnection("1", "A", "A15"),
                    "2": PinConnection("2", "B", "A14"),
                    "3": PinConnection("3", "C", "+5V"),
                    "4": PinConnection("4", "D", "+5V"),
                    "5": PinConnection("5", "E", "+5V"),
                    "6": PinConnection("6", "F", "+5V"),
                    "7": PinConnection("7", "G", "+5V"),
                    "10": PinConnection("10", "H", "+5V"),
                    "11": PinConnection("11", "I", "+5V"),
                    "12": PinConnection("12", "J", "+5V"),
                    "13": PinConnection("13", "K", "+5V"),
                    "14": PinConnection("14", "L", "+5V"),
                    "15": PinConnection("15", "M", "+5V"),
                    "9": PinConnection("9", "Y", "nUPPER_SEL"),
                },
            )
        },
    )
    u_buf = PhysicalComponent(
        ref="U2",
        value="74LS367",
        lib_id="74xx:74LS367",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                1,
                {
                    "1": PinConnection("1", "OE1_N", "GND"),
                    "2": PinConnection("2", "A", "nUPPER_SEL"),
                    "3": PinConnection("3", "Y", "nROM_CS"),
                },
            )
        },
    )
    u_rom = PhysicalComponent(ref="U3", value="28C256", lib_id="Memory:28C256")
    components = {"U1": u_nand13, "U2": u_buf, "U3": u_rom}
    nets = {
        "+5V": Net(name="+5V", is_power=True),
        "GND": Net(name="GND", is_power=True, receivers=[("U2", "1")]),
        "A15": Net(name="A15", receivers=[("U1", "1")]),
        "A14": Net(name="A14", receivers=[("U1", "2")]),
        "nUPPER_SEL": Net(name="nUPPER_SEL", drivers=[("U1", "9")], receivers=[("U2", "2")]),
        "nROM_CS": Net(name="nROM_CS", drivers=[("U2", "3")], receivers=[("U3", "20")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    names = {d.name for d in registry.logic_devices}
    assert "CD4011_QUAD_NAND2" in names
    assert "74xx377_OCTAL_DFF_EN" in names
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    cones = build_logic_cones(components, nets, matched)
    assert len(cones) == 1
    assert cones[0].output_net == "nROM_CS"
    assert cones[0].sop_terms == ["!A14", "!A15"]


def test_tristate_c_pin_power_rail_and_tautology_guards() -> None:
    # 1. KiCad legacy 74LS125 uses pin_name "C" for active-low OE_N; dynamically driven "C" must be excluded.
    u_125 = PhysicalComponent(
        ref="U1",
        value="74LS125",
        lib_id="74xx:74LS125",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(
                1,
                {
                    "1": PinConnection("1", "C", "~RTC_RD"),
                    "2": PinConnection("2", "A", "RTC_IN"),
                    "3": PinConnection("3", "Y", "D0"),
                },
            )
        },
    )
    # 2. Open-collector 74LS06 sharing a net with an excluded CPU (/AS) or tied to +12V must not drive totem-pole outputs.
    u_cpu = PhysicalComponent(ref="U2", value="MC68000", lib_id="Motorol:MC68000", voltage_domain=VoltageDomain.V5)
    u_oc = PhysicalComponent(
        ref="U3",
        value="74LS06",
        lib_id="74xx:74LS06",
        voltage_domain=VoltageDomain.V5,
        units={
            1: ComponentUnit(1, {"1": PinConnection("1", "A", "+5V"), "2": PinConnection("2", "Y", "/AS")}),
            2: ComponentUnit(2, {"3": PinConnection("3", "A", "+5V"), "4": PinConnection("4", "Y", "+12V")}),
        },
    )
    # 3. Complementary literals X | !X must collapse to constant 'b'1 (VCC).
    u_inv = PhysicalComponent(
        ref="U4",
        value="74LS04",
        lib_id="74xx:74LS04",
        voltage_domain=VoltageDomain.V5,
        units={1: ComponentUnit(1, {"1": PinConnection("1", "A", "STROBE"), "2": PinConnection("2", "Y", "nSTROBE")})},
    )
    u_or = PhysicalComponent(
        ref="U5",
        value="74LS32",
        lib_id="74xx:74LS32",
        voltage_domain=VoltageDomain.V5,
        units={1: ComponentUnit(1, {"1": PinConnection("1", "A", "STROBE"), "2": PinConnection("2", "B", "nSTROBE"), "3": PinConnection("3", "Y", "ALWAYS_HI")})},
    )
    components = {"U1": u_125, "U2": u_cpu, "U3": u_oc, "U4": u_inv, "U5": u_or}
    nets = {
        "+5V": Net(name="+5V", is_power=True),
        "+12V": Net(name="+12V", drivers=[("U3", "4")]),
        "~RTC_RD": Net(name="~RTC_RD", receivers=[("U1", "1")]),
        "RTC_IN": Net(name="RTC_IN", receivers=[("U1", "2")]),
        "D0": Net(name="D0", drivers=[("U1", "3")]),
        "/AS": Net(name="/AS", drivers=[("U2", "6"), ("U3", "2")]),
        "STROBE": Net(name="STROBE", receivers=[("U4", "1"), ("U5", "1")]),
        "nSTROBE": Net(name="nSTROBE", drivers=[("U4", "2")], receivers=[("U5", "2")]),
        "ALWAYS_HI": Net(name="ALWAYS_HI", drivers=[("U5", "3")]),
    }
    registry = load_device_registry(DEVICES_DIR)
    matched = evaluate_components(components, nets, registry, RuleAuditConfig())
    assert components["U1"].status != ConsolidationStatus.ELIGIBLE
    assert not components["U3"].units[1].is_eligible

    cones = build_logic_cones(components, nets, matched)
    out_map = {c.output_net: c for c in cones}
    assert "D0" not in out_map
    assert "/AS" not in out_map
    assert "+12V" not in out_map
    assert out_map["ALWAYS_HI"].sop_terms == ["'b'1"]
