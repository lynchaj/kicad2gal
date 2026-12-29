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
