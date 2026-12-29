from __future__ import annotations

import hashlib
from pathlib import Path
import re
import shutil
import subprocess

from kicad2gal.models import SynthesizedGal

def sanitize_cupl_name(net_name: str, max_len: int = 8) -> str:
    """Converts KiCad net labels into <=8-char GALasm-safe pin identifiers."""
    clean = net_name.split(":")[-1]
    if clean.startswith("Net-("):
        digest = hashlib.sha1(clean.encode("utf-8")).hexdigest()[:4].upper()
        return f"NET_{digest}"

    clean = re.sub(r"~\{([^}]+)\}", r"n\1", clean)
    clean = re.sub(r"^([A-Za-z0-9_]+)#$", r"n\1", clean)
    clean = clean.replace("/", "n").replace("+", "P").replace("-", "_")
    clean = re.sub(r"[^A-Za-z0-9_]", "_", clean)
    if clean and clean[0].isdigit():
        clean = f"N_{clean}"
    clean = clean or "NC"
    if len(clean) <= max_len:
        return clean
    digest = hashlib.sha1(clean.encode("utf-8")).hexdigest()[:2].upper()
    return f"{clean[: max_len - 3]}_{digest}"

def _to_galasm_expr(rhs: str) -> str:
    tokens = re.findall(r"Net-\([^)]+\)|[A-Za-z0-9_~{}:/.#-]+|[!&|#()']", rhs)
    out: list[str] = []
    for tok in tokens:
        if tok in ("|", "#"):
            out.append("+")
        elif tok == "&":
            out.append("*")
        elif tok == "!":
            out.append("/")
        elif tok == "'b'0":
            out.append("GND")
        elif tok == "'b'1":
            out.append("VCC")
        elif tok.startswith("!"):
            out.append(f"/{sanitize_cupl_name(tok[1:])}")
        elif tok in ("(", ")"):
            out.append(tok)
        else:
            out.append(sanitize_cupl_name(tok))
    return " ".join(out).replace("/ ", "/")

def export_cupl_and_jedec(
    gal: SynthesizedGal,
    project_name: str,
    output_dir: Path,
    compile_jedec: bool = True,
    galasm_bin: str = "galasm",
) -> tuple[Path, Path | None]:
    """Writes <gal>.pld in GALasm format (<=8-char pin names) and compiles <gal>.jed."""
    output_dir.mkdir(parents=True, exist_ok=True)
    pld_path = output_dir / f"{gal.designator}.pld"

    total_pins = 24 if gal.device_type in ("GAL22V10", "GAL20V8", "PAL20L8", "PAL20R4", "PAL20R6", "PAL20R8") else 20
    vcc_pin = total_pins
    gnd_pin = total_pins // 2

    if gal.global_ar_expr:
        raw_ar = gal.global_ar_expr.lstrip("!")
        ar_short = sanitize_cupl_name(raw_ar)
        existing_short = {sanitize_cupl_name(a.net_name) for a in gal.pinout.values()}
        if ar_short not in existing_short:
            for cand in (23, 13, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2):
                if cand < total_pins and cand != gnd_pin and cand not in gal.pinout:
                    from kicad2gal.models import GalPinAssignment
                    gal.pinout[cand] = GalPinAssignment(pin_number=cand, net_name=raw_ar, direction="INPUT")
                    break

    net_to_cupl: dict[str, str] = {}
    used_cupl: set[str] = {"GND", "VCC", "NC", "AR", "SP"}
    for p in sorted(gal.pinout.keys()):
        net = gal.pinout[p].net_name
        if net in net_to_cupl:
            continue
        base = sanitize_cupl_name(net)
        cand = base
        idx = 2
        while cand in used_cupl:
            suffix = f"_{idx}"
            cand = f"{base[:8 - len(suffix)]}{suffix}"
            idx += 1
        used_cupl.add(cand)
        net_to_cupl[net] = cand

    def _to_mapped_galasm_expr(rhs_raw: str) -> str:
        # Sort longest net names first so substring replacement never collides
        mapped = rhs_raw
        for net_key in sorted(net_to_cupl.keys(), key=len, reverse=True):
            mapped = mapped.replace(net_key, f"__CUPL_{net_to_cupl[net_key]}__")
        out_tokens: list[str] = []
        for tok in mapped.replace("(", " ( ").replace(")", " ) ").split():
            if tok == "&":
                out_tokens.append("*")
            elif tok == "#":
                out_tokens.append("+")
            elif tok in ("(", ")"):
                out_tokens.append(tok)
            else:
                neg = tok.startswith("!")
                core = tok[1:] if neg else tok
                if core.startswith("__CUPL_") and core.endswith("__"):
                    cupl_id = core[7:-2]
                else:
                    cupl_id = sanitize_cupl_name(core)
                out_tokens.append(f"/{cupl_id}" if neg else cupl_id)
        return " ".join(out_tokens).replace("/ ", "/")

    pin_names: list[str] = []
    pin_notes: list[str] = []
    for p in range(1, total_pins + 1):
        if p == gnd_pin:
            pin_names.append("GND")
        elif p == vcc_pin:
            pin_names.append("VCC")
        elif p in gal.pinout:
            short_name = net_to_cupl[gal.pinout[p].net_name]
            pin_names.append(short_name)
            pin_notes.append(f"Pin {p:2d}: {short_name:<8} <- {gal.pinout[p].net_name} ({gal.pinout[p].direction})")
        else:
            pin_names.append("NC")

    half = total_pins // 2
    row1 = " ".join(f"{name:<9}" for name in pin_names[:half])
    row2 = " ".join(f"{name:<9}" for name in pin_names[half:])

    lines: list[str] = [
        gal.device_type,
        f"{gal.designator}_{project_name}"[:8],
        "",
        row1,
        row2,
        "",
    ]

    if gal.global_ar_expr:
        lines.append(f"AR = {_to_mapped_galasm_expr(gal.global_ar_expr)}")

    for p in sorted(gal.pinout.keys()):
        assign = gal.pinout[p]
        if not assign.direction.startswith("OUTPUT") or not assign.equation:
            continue
        sig = net_to_cupl[assign.net_name]
        rhs = _to_mapped_galasm_expr(assign.equation)
        if assign.direction == "OUTPUT_REG":
            lines.append(f"{sig}.R = {rhs}")
        else:
            lines.append(f"{sig} = {rhs}")

    lines.extend(["", "DESCRIPTION", f"Auto-generated by kicad2gal for {project_name}"])
    lines.extend(pin_notes)
    lines.append("")
    pld_path.write_text("\n".join(lines), encoding="utf-8")

    jed_path: Path | None = None
    if compile_jedec and shutil.which(galasm_bin):
        res = subprocess.run([galasm_bin, str(pld_path)], capture_output=True, text=True)
        candidate_jed = pld_path.with_suffix(".jed")
        if res.returncode == 0 and candidate_jed.exists():
            jed_path = candidate_jed

    return pld_path, jed_path
