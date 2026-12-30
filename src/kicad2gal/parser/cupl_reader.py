from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from kicad2gal.models import LogicCone, MacrocellMode, PhysicalComponent
from kicad2gal.synthesis.boolean_expr import minimize_to_sop, parse_equation_rhs


@dataclass
class ExistingPldSpec:
    ref: str
    pld_path: Path
    device_type: str
    pin_to_net: dict[int, str]
    cones: list[LogicCone]


def _normalize_cupl_rhs(rhs: str, sig_to_net: dict[str, str]) -> str:
    """Translates WinCUPL operators (#, &, !, /, +, *) and signal names into BoolNode syntax."""
    s = rhs.strip().rstrip(";").strip()
    s = s.replace("#", " | ").replace("+", " | ").replace("*", " & ")
    s = re.sub(r"(?<![A-Za-z0-9_])/([A-Za-z_][A-Za-z0-9_]*)", r"!\1", s)

    def repl_ident(match: re.Match[str]) -> str:
        tok = match.group(0)
        return sig_to_net.get(tok, tok)

    return re.sub(r"[A-Za-z_][A-Za-z0-9_]*", repl_ident, s)


def load_existing_pld(
    ref: str,
    pld_path: Path,
    components: dict[str, PhysicalComponent],
) -> ExistingPldSpec:
    """Parses a WinCUPL .PLD file and binds its pins and equations to schematic nets on `ref`."""
    comp = components.get(ref)
    if not comp:
        raise ValueError(f"Existing PLD reference '{ref}' not found in schematic components.")

    raw_text = pld_path.read_text(encoding="utf-8", errors="replace")
    clean_text = re.sub(r"/\*.*?\*/", "", raw_text, flags=re.S)

    dev_match = re.search(r"^\s*Device\s+([A-Za-z0-9_]+)\s*;", clean_text, flags=re.I | re.M)
    raw_dev = dev_match.group(1).upper() if dev_match else "G22V10"
    if "22V10" in raw_dev:
        device_type = "GAL22V10"
    elif "20V8" in raw_dev:
        device_type = "GAL20V8"
    else:
        device_type = "GAL16V8"

    sch_pin_to_net: dict[int, str] = {}
    for unit in comp.units.values():
        for pnum_str, pconn in unit.pins.items():
            if pnum_str.isdigit() and pconn.net_name and not pconn.is_no_connect:
                sch_pin_to_net[int(pnum_str)] = pconn.net_name

    sig_to_net: dict[str, str] = {}
    pin_to_net: dict[int, str] = {}
    for m in re.finditer(r"^\s*PIN\s+(\d+)\s*=\s*([A-Za-z_][A-Za-z0-9_]*)\s*;", clean_text, flags=re.I | re.M):
        pnum = int(m.group(1))
        sig = m.group(2)
        net_name = sch_pin_to_net.get(pnum, sig)
        sig_to_net[sig] = net_name
        pin_to_net[pnum] = net_name

    cones: list[LogicCone] = []
    skip_lhs = {
        "ar", "sp", "name", "partno", "date", "revision",
        "designer", "company", "assembly", "location", "device",
    }
    for m in re.finditer(r"^\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z]+)?)\s*=\s*([^;]+);", clean_text, flags=re.M):
        lhs_raw = m.group(1).strip()
        rhs_raw = m.group(2).strip()
        base_lhs = lhs_raw.split(".")[0]
        suffix = lhs_raw.split(".")[1].upper() if "." in lhs_raw else ""
        if base_lhs.lower() in skip_lhs or suffix in ("AR", "SP", "OE", "E"):
            continue

        out_net = sig_to_net.get(base_lhs, base_lhs)
        expr_norm = _normalize_cupl_rhs(rhs_raw, sig_to_net)
        ast = parse_equation_rhs(expr_norm, {})
        in_vars, sop_terms = minimize_to_sop(ast)
        is_reg = suffix in ("D", "R")
        clk_net = pin_to_net.get(1) if is_reg else None
        cones.append(
            LogicCone(
                output_net=out_net,
                mode=MacrocellMode.REGISTERED if is_reg else MacrocellMode.COMBINATIONAL,
                input_nets=in_vars,
                sop_terms=sop_terms,
                product_term_count=len(sop_terms),
                clock_net=clk_net,
                source_refs={ref},
            )
        )

    return ExistingPldSpec(
        ref=ref,
        pld_path=pld_path,
        device_type=device_type,
        pin_to_net=pin_to_net,
        cones=cones,
    )
