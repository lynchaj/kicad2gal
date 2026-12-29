from __future__ import annotations

import shutil
from pathlib import Path

from kicad2gal.exporters.cupl_jedec import export_cupl_and_jedec
from kicad2gal.models import GalPinAssignment, LogicCone, MacrocellMode, SynthesizedGal


def test_cupl_preserves_parenthetical_and_trailing_hash_nets(tmp_path: Path) -> None:
    gal = SynthesizedGal(
        designator="GAL1",
        device_type="GAL22V10",
        mode="22v10",
        pinout={
            1: GalPinAssignment(pin_number=1, net_name="Net-(37.465_90.170)", direction="INPUT"),
            2: GalPinAssignment(pin_number=2, net_name="uPD7220:2xWCLK#", direction="INPUT"),
            3: GalPinAssignment(pin_number=3, net_name="BOARD_CS#", direction="INPUT"),
            18: GalPinAssignment(
                pin_number=18,
                net_name="~{CS_OUT}",
                direction="OUTPUT_COMB",
                equation="!Net-(37.465_90.170) & uPD7220:2xWCLK# # !BOARD_CS#",
            ),
        },
        absorbed_cones=[
            LogicCone(
                output_net="~{CS_OUT}",
                mode=MacrocellMode.COMBINATIONAL,
                sop_terms=["!Net-(37.465_90.170) & uPD7220:2xWCLK#", "!BOARD_CS#"],
                input_nets=["Net-(37.465_90.170)", "uPD7220:2xWCLK#", "BOARD_CS#"],
                product_term_count=2,
                source_refs={"U1"},
            )
        ],
    )

    pld_path, jed_path = export_cupl_and_jedec(
        gal=gal,
        project_name="tok_test",
        output_dir=tmp_path,
        compile_jedec=True,
    )
    pld_text = pld_path.read_text(encoding="utf-8")

    assert "Net_ (" not in pld_text
    assert "nCS_OUT = /NET_D4E3 * n2xWCLK + /nBOAR_87" in pld_text

    if shutil.which("galasm"):
        assert jed_path is not None and jed_path.exists()
        raw = jed_path.read_bytes()
        stx = raw.index(b"\x02")
        etx = raw.index(b"\x03")
        assert f"{sum(raw[stx : etx + 1]) & 0xFFFF:04x}" == raw[etx + 1 : etx + 5].decode("ascii").lower()
        jed_text = raw.decode("ascii", errors="replace")
        assert "*QF5892" in jed_text
        assert "*QV8" in jed_text
        assert "*V0001 000NNNNNNNNNNNNNNHNNNNNN" in jed_text


def test_multi_cycle_sequential_vectors_with_async_reset(tmp_path: Path) -> None:
    gal = SynthesizedGal(
        designator="GAL1",
        device_type="GAL22V10",
        mode="22v10",
        clock_net="CLK",
        global_ar_expr="!~{RESET}",
        pinout={
            1: GalPinAssignment(pin_number=1, net_name="CLK", direction="CLOCK"),
            2: GalPinAssignment(pin_number=2, net_name="EN", direction="INPUT"),
            3: GalPinAssignment(pin_number=3, net_name="~{RESET}", direction="INPUT"),
            18: GalPinAssignment(
                pin_number=18,
                net_name="Q0",
                direction="OUTPUT_REG",
                equation="!Q0 & EN # Q0 & !EN",
            ),
            19: GalPinAssignment(
                pin_number=19,
                net_name="Q1",
                direction="OUTPUT_REG",
                equation="!Q1 & Q0 & EN # Q1 & !Q0 # Q1 & !EN",
            ),
            20: GalPinAssignment(
                pin_number=20,
                net_name="TC",
                direction="OUTPUT_COMB",
                equation="Q0 & Q1",
            ),
        },
        absorbed_cones=[
            LogicCone(
                output_net="Q0",
                mode=MacrocellMode.REGISTERED,
                sop_terms=["!Q0 & EN", "Q0 & !EN"],
                input_nets=["Q0", "EN"],
                clock_net="CLK",
                reset_net="~{RESET}",
                product_term_count=2,
                source_refs={"U1"},
            ),
            LogicCone(
                output_net="Q1",
                mode=MacrocellMode.REGISTERED,
                sop_terms=["!Q1 & Q0 & EN", "Q1 & !Q0", "Q1 & !EN"],
                input_nets=["Q1", "Q0", "EN"],
                clock_net="CLK",
                reset_net="~{RESET}",
                product_term_count=3,
                source_refs={"U1"},
            ),
            LogicCone(
                output_net="TC",
                mode=MacrocellMode.COMBINATIONAL,
                sop_terms=["Q0 & Q1"],
                input_nets=["Q0", "Q1"],
                product_term_count=1,
                source_refs={"U2"},
            ),
        ],
    )

    _, jed_path = export_cupl_and_jedec(
        gal=gal,
        project_name="seq_cnt",
        output_dir=tmp_path,
        compile_jedec=True,
    )
    if shutil.which("galasm"):
        assert jed_path is not None and jed_path.exists()
        raw = jed_path.read_bytes()
        stx = raw.index(b"\x02")
        etx = raw.index(b"\x03")
        assert f"{sum(raw[stx : etx + 1]) & 0xFFFF:04x}" == raw[etx + 1 : etx + 5].decode("ascii").lower()
        lines = raw.decode("ascii", errors="replace").splitlines()
        v_lines = [ln for ln in lines if ln.startswith("*V")]
        assert v_lines[0] == "*V0001 000NNNNNNNNNNNNNNLLLNNNN"
        states = [(ln.split()[1][17], ln.split()[1][18], ln.split()[1][19]) for ln in v_lines]
        assert ("L", "L", "L") in states
        assert ("H", "L", "L") in states
        assert ("L", "H", "L") in states
        assert ("H", "H", "H") in states


def test_constant_vcc_and_gnd_equations_assemble_in_galasm(tmp_path: Path) -> None:
    gal = SynthesizedGal(
        designator="GAL1",
        device_type="GAL16V8",
        mode="complex",
        pinout={
            1: GalPinAssignment(pin_number=1, net_name="A0", direction="INPUT"),
            18: GalPinAssignment(pin_number=18, net_name="CONST_HI", direction="OUTPUT_COMB", equation="'b'1"),
            19: GalPinAssignment(pin_number=19, net_name="CONST_LO", direction="OUTPUT_COMB", equation="'b'0"),
        },
        absorbed_cones=[
            LogicCone(output_net="CONST_HI", mode=MacrocellMode.COMBINATIONAL, sop_terms=["'b'1"], input_nets=[], product_term_count=1, source_refs={"U1"}),
            LogicCone(output_net="CONST_LO", mode=MacrocellMode.COMBINATIONAL, sop_terms=["'b'0"], input_nets=[], product_term_count=1, source_refs={"U1"}),
        ],
    )
    pld_path, jed_path = export_cupl_and_jedec(gal=gal, project_name="const_test", output_dir=tmp_path, compile_jedec=True)
    pld_txt = pld_path.read_text(encoding="utf-8")
    assert "CONST_HI = VCC" in pld_txt
    assert "CONST_LO = GND" in pld_txt
    if shutil.which("galasm"):
        assert jed_path is not None and jed_path.exists()


def test_net_and_sheet_names_with_spaces_assemble_in_galasm(tmp_path: Path) -> None:
    gal = SynthesizedGal(
        designator="GAL1",
        device_type="GAL16V8",
        mode="complex",
        pinout={
            1: GalPinAssignment(pin_number=1, net_name="CPU chip:/BGACK", direction="INPUT"),
            2: GalPinAssignment(pin_number=2, net_name="CLK_25.1750 MHz", direction="INPUT"),
            18: GalPinAssignment(
                pin_number=18,
                net_name="PIX_OUT",
                direction="OUTPUT_COMB",
                equation="CPU chip:/BGACK & !CLK_25.1750 MHz",
            ),
        },
        absorbed_cones=[
            LogicCone(
                output_net="PIX_OUT",
                mode=MacrocellMode.COMBINATIONAL,
                sop_terms=["CPU chip:/BGACK & !CLK_25.1750 MHz"],
                input_nets=["CPU chip:/BGACK", "CLK_25.1750 MHz"],
                product_term_count=1,
                source_refs={"U1"},
            ),
        ],
    )
    pld_path, jed_path = export_cupl_and_jedec(gal=gal, project_name="space_test", output_dir=tmp_path, compile_jedec=True)
    pld_txt = pld_path.read_text(encoding="utf-8")
    assert "PIX_OUT = nBGACK * /CLK_2_74" in pld_txt
    if shutil.which("galasm"):
        assert jed_path is not None and jed_path.exists()
