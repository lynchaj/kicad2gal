from __future__ import annotations

import shutil
from pathlib import Path
import pytest

from kicad2gal.exporters.cupl_jedec import export_cupl_and_jedec
from kicad2gal.models import GalPinAssignment, SynthesizedGal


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
        jed_text = jed_path.read_text(encoding="utf-8")
        assert "*QF5892" in jed_text
