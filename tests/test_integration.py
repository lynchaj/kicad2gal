from __future__ import annotations

from pathlib import Path

from kicad2gal.exporters.cupl_jedec import export_cupl_and_jedec
from kicad2gal.exporters.report import export_markdown_report
from kicad2gal.models import ConsolidationStatus
from kicad2gal.parser.schematic import parse_kicad_project
from kicad2gal.rules.device_loader import load_device_registry
from kicad2gal.rules.exclusion_engine import RuleAuditConfig, evaluate_components
from kicad2gal.solver.packer import SolverConfig, solve_gal_consolidation
from kicad2gal.synthesis.graph_builder import build_logic_cones

DEVICES_DIR = Path(__file__).resolve().parents[1] / "devices"

_MINI_LIB_SYMBOLS = """
  (lib_symbols
    (symbol "74xx:74HC14"
      (symbol "74HC14_1_0"
        (pin input line (at -7.62 0 0) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin output inverted (at 7.62 0 180) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
      )
      (symbol "74HC14_2_0"
        (pin input line (at -7.62 0 0) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "3" (effects (font (size 1.27 1.27)))))
        (pin output inverted (at 7.62 0 180) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "4" (effects (font (size 1.27 1.27)))))
      )
      (symbol "74HC14_7_0"
        (pin power_in line (at 0 -12.7 90) (length 5.08) (name "GND" (effects (font (size 1.27 1.27)))) (number "7" (effects (font (size 1.27 1.27)))))
        (pin power_in line (at 0 12.7 270) (length 5.08) (name "VCC" (effects (font (size 1.27 1.27)))) (number "14" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "74xx:74LS06"
      (symbol "74LS06_1_0"
        (pin input line (at -7.62 0 0) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin open_collector line (at 7.62 0 180) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
      )
      (symbol "74LS06_2_0"
        (pin input line (at -7.62 0 0) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "3" (effects (font (size 1.27 1.27)))))
        (pin open_collector line (at 7.62 0 180) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "4" (effects (font (size 1.27 1.27)))))
      )
      (symbol "74LS06_7_0"
        (pin power_in line (at 0 -12.7 90) (length 5.08) (name "GND" (effects (font (size 1.27 1.27)))) (number "7" (effects (font (size 1.27 1.27)))))
        (pin power_in line (at 0 12.7 270) (length 5.08) (name "VCC" (effects (font (size 1.27 1.27)))) (number "14" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "74xx:74LS08"
      (symbol "74LS08_1_0"
        (pin input line (at -7.62 2.54 0) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin input line (at -7.62 -2.54 0) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
        (pin output line (at 7.62 0 180) (length 3.81) (name "" (effects (font (size 1.27 1.27)))) (number "3" (effects (font (size 1.27 1.27)))))
      )
      (symbol "74LS08_5_0"
        (pin power_in line (at 0 -12.7 90) (length 5.08) (name "GND" (effects (font (size 1.27 1.27)))) (number "7" (effects (font (size 1.27 1.27)))))
        (pin power_in line (at 0 12.7 270) (length 5.08) (name "VCC" (effects (font (size 1.27 1.27)))) (number "14" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "Device:R"
      (symbol "R_1_1"
        (pin passive line (at 0 3.81 270) (length 1.27) (name "" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin passive line (at 0 -3.81 90) (length 1.27) (name "" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "Transistor_BJT:2N3904"
      (symbol "2N3904_1_1"
        (pin passive line (at 2.54 -5.08 90) (length 2.54) (name "E" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin input line (at -5.08 0 0) (length 2.54) (name "B" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
        (pin passive line (at 2.54 5.08 270) (length 2.54) (name "C" (effects (font (size 1.27 1.27)))) (number "3" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "Connector_Generic:Conn_01x02"
      (symbol "Conn_01x02_1_1"
        (pin passive line (at -5.08 0 0) (length 3.81) (name "Pin_1" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin passive line (at -5.08 -2.54 0) (length 3.81) (name "Pin_2" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
      )
    )
  )
"""

def _placed_sym(lib_id: str, ref: str, val: str, x: float, y: float, unit: int = 1) -> str:
    return f"""
  (symbol (lib_id "{lib_id}") (at {x} {y} 0) (unit {unit})
    (property "Reference" "{ref}" (at {x} {y} 0))
    (property "Value" "{val}" (at {x} {y} 0))
  )"""

def _glabel(name: str, x: float, y: float) -> str:
    return f'(global_label "{name}" (shape bidirectional) (at {x} {y} 0))'

def test_multisheet_partial_74hc14_and_point_to_point_74ls06(tmp_path: Path) -> None:
    """Verifies per-unit 74HC14 absorption and point-to-point vs external 74LS06 handling."""
    root_sch = tmp_path / "root.kicad_sch"
    sub_sch = tmp_path / "decode.kicad_sch"

    root_content = f"""(kicad_sch (version 20260306) (generator "eeschema") (generator_version "10.0")
{_MINI_LIB_SYMBOLS}
  {_placed_sym("74xx:74HC14", "U1", "74HC14", 50.0, 50.0, unit=7)}
  {_glabel("+5V", 50.0, 37.3)}
  {_glabel("GND", 50.0, 62.7)}

  {_placed_sym("74xx:74HC14", "U1", "74HC14", 100.0, 50.0, unit=1)}
  {_glabel("CLEAN_IN", 92.38, 50.0)}
  {_glabel("NET_A", 107.62, 50.0)}

  {_placed_sym("74xx:74HC14", "U1", "74HC14", 100.0, 80.0, unit=2)}
  {_glabel("EXT_IN", 92.38, 80.0)}
  {_glabel("EXT_BUF", 107.62, 80.0)}

  {_placed_sym("Connector_Generic:Conn_01x02", "J1", "EXT_CONN", 150.0, 80.0, unit=1)}
  {_glabel("EXT_IN", 144.92, 80.0)}
  {_glabel("EXT_OC", 144.92, 82.54)}

  (sheet (at 20 20) (size 30 30)
    (property "Sheetname" "decode" (at 20 19 0))
    (property "Sheetfile" "decode.kicad_sch" (at 20 51 0))
  )
)"""

    sub_content = f"""(kicad_sch (version 20260306) (generator "eeschema") (generator_version "10.0")
{_MINI_LIB_SYMBOLS}
  {_placed_sym("74xx:74LS06", "U2", "74LS06", 50.0, 50.0, unit=7)}
  {_glabel("+5V", 50.0, 37.3)}
  {_glabel("GND", 50.0, 62.7)}

  {_placed_sym("74xx:74LS06", "U2", "74LS06", 100.0, 50.0, unit=1)}
  {_glabel("NET_A", 92.38, 50.0)}
  {_glabel("NET_B", 107.62, 50.0)}

  {_placed_sym("74xx:74LS06", "U2", "74LS06", 100.0, 80.0, unit=2)}
  {_glabel("NET_A", 92.38, 80.0)}
  {_glabel("EXT_OC", 107.62, 80.0)}

  {_placed_sym("74xx:74LS08", "U3", "74LS08", 150.0, 50.0, unit=5)}
  {_glabel("+5V", 150.0, 37.3)}
  {_glabel("GND", 150.0, 62.7)}

  {_placed_sym("74xx:74LS08", "U3", "74LS08", 150.0, 90.0, unit=1)}
  {_glabel("NET_B", 142.38, 87.46)}
  {_glabel("GATE_EN", 142.38, 92.54)}
  {_glabel("FINAL_CS", 157.62, 90.0)}
)"""

    root_sch.write_text(root_content, encoding="utf-8")
    sub_sch.write_text(sub_content, encoding="utf-8")

    registry = load_device_registry(DEVICES_DIR)
    parsed = parse_kicad_project(root_sch)
    evaluate_components(parsed.components, parsed.nets, registry, RuleAuditConfig())

    # U1 Unit 1 (CLEAN_IN -> NET_A) is eligible; Unit 2 (EXT_IN on J1) is excluded
    assert parsed.components["U1"].units[1].is_eligible is True
    assert parsed.components["U1"].units[2].is_eligible is False

    # U2 Unit 1 (NET_A -> NET_B, point-to-point) is eligible; Unit 2 (EXT_OC on J1) is excluded
    assert parsed.components["U2"].units[1].is_eligible is True
    assert parsed.components["U2"].units[2].is_eligible is False

    matched = {ref: registry.match_logic_device(c.value, c.lib_id) for ref, c in parsed.components.items()}
    matched = {k: v for k, v in matched.items() if v is not None}
    cones = build_logic_cones(parsed.components, parsed.nets, matched)

    by_net = {c.output_net: c for c in cones}
    # Double inversion (U1A -> U2A) collapses to CLEAN_IN & GATE_EN on FINAL_CS
    assert "FINAL_CS" in by_net
    assert by_net["FINAL_CS"].sop_terms == ["CLEAN_IN & GATE_EN"]
    # NET_A must also exist as a boundary output because U2B (retained) reads it
    assert "NET_A" in by_net
    assert by_net["NET_A"].sop_terms == ["!CLEAN_IN"]

    plan = solve_gal_consolidation("multisheet_test", parsed.components, cones, registry.plds, SolverConfig(min_net_package_reduction=0))
    # U3 is 100% eliminated; U1 and U2 are partially consolidated (retained physically)
    assert [c.ref for c in plan.eliminated_components] == ["U3"]
    assert parsed.components["U1"].status == ConsolidationStatus.EXCLUDED_PARTIAL_CHIP
    assert parsed.components["U2"].status == ConsolidationStatus.EXCLUDED_PARTIAL_CHIP

def test_bjt_inverter_point_to_point_vs_external_bus(tmp_path: Path) -> None:
    """Folds internal 5V 2N3904 inverter (Q1) while keeping external-bus 2N3904 (Q2) intact."""
    sch = tmp_path / "bjt_test.kicad_sch"
    content = f"""(kicad_sch (version 20260306) (generator "eeschema") (generator_version "10.0")
{_MINI_LIB_SYMBOLS}
  {_placed_sym("74xx:74LS08", "U1", "74LS08", 50.0, 50.0, unit=5)}
  {_glabel("+5V", 50.0, 37.3)}
  {_glabel("GND", 50.0, 62.7)}

  {_placed_sym("Device:R", "R1", "1k", 80.0, 50.0, unit=1)}
  {_glabel("SIG_IN", 80.0, 46.19)}
  {_glabel("Q1_B", 80.0, 53.81)}

  {_placed_sym("Transistor_BJT:2N3904", "Q1", "2N3904", 100.0, 50.0, unit=1)}
  {_glabel("GND", 102.54, 55.08)}
  {_glabel("Q1_B", 94.92, 50.0)}
  {_glabel("Q1_C", 102.54, 44.92)}

  {_placed_sym("Device:R", "R2", "4.7k", 110.0, 40.0, unit=1)}
  {_glabel("+5V", 110.0, 36.19)}
  {_glabel("Q1_C", 110.0, 43.81)}

  {_placed_sym("Transistor_BJT:2N3904", "Q2", "2N3904", 100.0, 90.0, unit=1)}
  {_glabel("GND", 102.54, 95.08)}
  {_glabel("IRQ_RAW", 94.92, 90.0)}
  {_glabel("EXT_IRQ", 102.54, 84.92)}

  {_placed_sym("Device:R", "R3", "4.7k", 110.0, 80.0, unit=1)}
  {_glabel("+5V", 110.0, 76.19)}
  {_glabel("EXT_IRQ", 110.0, 83.81)}

  {_placed_sym("Connector_Generic:Conn_01x02", "J1", "BUS", 140.0, 90.0, unit=1)}
  {_glabel("EXT_IRQ", 134.92, 90.0)}
  {_glabel("EXT_IRQ", 134.92, 92.54)}

  {_placed_sym("74xx:74LS08", "U1", "74LS08", 150.0, 50.0, unit=1)}
  {_glabel("Q1_C", 142.38, 47.46)}
  {_glabel("EXT_IRQ", 142.38, 52.54)}
  {_glabel("BOARD_OUT", 157.62, 50.0)}
)"""
    sch.write_text(content, encoding="utf-8")

    registry = load_device_registry(DEVICES_DIR)
    parsed = parse_kicad_project(sch)
    matched = evaluate_components(parsed.components, parsed.nets, registry, RuleAuditConfig())
    cones = build_logic_cones(parsed.components, parsed.nets, matched)

    assert len(cones) == 1
    assert cones[0].output_net == "BOARD_OUT"
    # Q1 is folded into !SIG_IN, while Q2 (connected to J1) remains an external input EXT_IRQ
    assert cones[0].sop_terms == ["!SIG_IN & EXT_IRQ"]
    assert "Q1" in cones[0].source_refs
    assert "Q2" not in cones[0].source_refs

    out_dir = tmp_path / "out"
    plan = solve_gal_consolidation("bjt_board", parsed.components, cones, registry.plds, SolverConfig())
    export_markdown_report(plan, out_dir)
    pld_path, _ = export_cupl_and_jedec(plan.synthesized_gals[0], "bjt_board", out_dir, compile_jedec=False)
    assert "BOARD_73 = /SIG_IN * EXT_IRQ" in pld_path.read_text(encoding="utf-8")

def test_legacy_kicad5_sch_and_cache_lib(tmp_path: Path) -> None:
    """Verifies KiCad 4/5 .sch + -cache.lib parsing, hierarchical sub-sheets, and GAL synthesis."""
    root_sch = tmp_path / "s100_legacy.sch"
    sub_sch = tmp_path / "io_decode.sch"
    cache_lib = tmp_path / "s100_legacy-cache.lib"

    cache_lib.write_text(
        """EESchema-LIBRARY Version 2.4
#encoding utf-8
DEF 74LS00 U 0 30 Y Y 4 F N
F0 "U" 0 150 50 H V C CNN
F1 "74LS00" 0 -150 50 H V C CNN
DRAW
X ~ 1 -300 100 100 R 50 50 1 1 I
X ~ 2 -300 -100 100 R 50 50 1 1 I
X ~ 3 300 0 100 L 50 50 1 1 O
X GND 7 0 -300 100 U 50 50 0 1 W
X VCC 14 0 300 100 D 50 50 0 1 W
ENDDRAW
ENDDEF
DEF 28C256 U 0 40 Y Y 1 F N
F0 "U" 0 150 50 H V C CNN
F1 "28C256" 0 -150 50 H V C CNN
DRAW
X ~{CE} 20 -400 0 100 R 50 50 1 1 I
ENDDRAW
ENDDEF
#End Library
""",
        encoding="utf-8",
    )

    root_sch.write_text(
        """EESchema Schematic File Version 4
LIBS:s100_legacy-cache
EELAYER 30 0
EELAYER END
$Sheet
S 1000 1000 800 600
F0 "IODecode" 60
F1 "io_decode.sch" 60
$EndSheet
$Comp
L Memory_EEPROM:28C256 U2
U 1 1 5E123456
P 4000 3000
F 0 "U2" H 4000 3200 50 0000 C CNN
F 1 "28C256" H 4000 2800 50 0000 C CNN
	1    0    0   -1
$EndComp
Text GLabel 3600 3000 0 50 BiDi ~ 0
~{ROM_SEL}
$EndSCHEMATC
""",
        encoding="utf-8",
    )

    sub_sch.write_text(
        """EESchema Schematic File Version 4
LIBS:s100_legacy-cache
EELAYER 30 0
EELAYER END
$Comp
L 74xx:74LS00 U1
U 1 1 5E123457
P 2000 2000
F 0 "U1" H 2000 2200 50 0000 C CNN
F 1 "74LS00" H 2000 1800 50 0000 C CNN
	1    0    0   -1
$EndComp
Text GLabel 2000 1700 0 50 Input ~ 0
+5V
Text GLabel 2000 2300 0 50 Input ~ 0
GND
Text GLabel 1700 1900 0 50 BiDi ~ 0
A15_INV
Text GLabel 1700 2100 0 50 BiDi ~ 0
MREQ_INV
Text GLabel 2300 2000 0 50 BiDi ~ 0
~{ROM_SEL}
$EndSCHEMATC
""",
        encoding="utf-8",
    )

    registry = load_device_registry(DEVICES_DIR)
    parsed = parse_kicad_project(root_sch)
    matched = evaluate_components(parsed.components, parsed.nets, registry, RuleAuditConfig())
    cones = build_logic_cones(parsed.components, parsed.nets, matched)

    assert len(cones) == 1
    assert cones[0].output_net == "~{ROM_SEL}"
    assert cones[0].sop_terms == ["!A15_INV", "!MREQ_INV"]

    plan = solve_gal_consolidation("s100_legacy", parsed.components, cones, registry.plds, SolverConfig(min_net_package_reduction=0))
    assert [c.ref for c in plan.eliminated_components] == ["U1"]

def test_kicad6_sheet_file_with_space(tmp_path: Path) -> None:
    """Verifies KiCad 6/7 'Sheet file' property with space resolves sub-sheets."""
    root_sch = tmp_path / "k6_root.kicad_sch"
    sub_sch = tmp_path / "k6_sub.kicad_sch"

    root_sch.write_text(
        f"""(kicad_sch (version 20211123) (generator eeschema)
{_MINI_LIB_SYMBOLS}
  (sheet (at 20 20) (size 30 30)
    (property "Sheet name" "SubSheet" (id 0) (at 20 19 0))
    (property "Sheet file" "k6_sub.kicad_sch" (id 1) (at 20 51 0))
  )
)""",
        encoding="utf-8",
    )
    sub_sch.write_text(
        f"""(kicad_sch (version 20211123) (generator eeschema)
{_MINI_LIB_SYMBOLS}
  {_placed_sym("74xx:74LS08", "U1", "74LS08", 50.0, 50.0, unit=5)}
  {_glabel("+5V", 50.0, 37.3)}
  {_glabel("GND", 50.0, 62.7)}
  {_placed_sym("74xx:74LS08", "U1", "74LS08", 100.0, 50.0, unit=1)}
  {_glabel("IN_A", 92.38, 47.46)}
  {_glabel("IN_B", 92.38, 52.54)}
  {_glabel("OUT_Y", 107.62, 50.0)}
)""",
        encoding="utf-8",
    )

    parsed = parse_kicad_project(root_sch)
    assert "U1" in parsed.components
