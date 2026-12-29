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
    clean = re.sub(r"^~([A-Za-z0-9_]+)$", r"n\1", clean)
    clean = re.sub(r"^([A-Za-z0-9_]+)#$", r"n\1", clean)
    clean = clean.replace("/", "n").replace("+", "P").replace("-", "_")
    clean = re.sub(r"[^A-Za-z0-9_]", "_", clean)
    if clean and not clean[0].isalpha():
        clean = f"N{clean}"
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


def _append_jedec_test_vectors(jed_path: Path, gal: SynthesizedGal, total_pins: int, max_vectors: int = 256) -> None:
    """Appends JESD3-C *QV / *V combinational and multi-cycle sequential test vectors to a JEDEC file."""
    from itertools import product
    from kicad2gal.models import MacrocellMode
    from kicad2gal.synthesis.boolean_expr import BoolNode, eval_node, parse_equation_rhs

    if not gal.absorbed_cones:
        return

    def _eval_vec(node: BoolNode, env_map: dict[str, bool]) -> bool:
        if node.op == "CONST":
            return bool(node.val)
        if node.op == "VAR":
            k = str(node.val)
            if k in env_map:
                return env_map[k]
            if f"{k}*" in env_map:
                return env_map[f"{k}*"]
            return False
        if node.op == "NOT":
            return not _eval_vec(node.args[0], env_map)
        if node.op == "AND":
            return _eval_vec(node.args[0], env_map) and _eval_vec(node.args[1], env_map)
        if node.op == "OR":
            return _eval_vec(node.args[0], env_map) or _eval_vec(node.args[1], env_map)
        if node.op == "XOR":
            return _eval_vec(node.args[0], env_map) ^ _eval_vec(node.args[1], env_map)
        return False

    def _collect_vars(node: BoolNode) -> set[str]:
        if node.op == "VAR":
            return {str(node.val)}
        out: set[str] = set()
        for a in node.args:
            out |= _collect_vars(a)
        return out

    pin_inputs = [
        gal.pinout[p].net_name
        for p in sorted(gal.pinout.keys())
        if gal.pinout[p].direction == "INPUT"
    ]
    reg_nets = [
        gal.pinout[p].net_name
        for p in sorted(gal.pinout.keys())
        if gal.pinout[p].direction == "OUTPUT_REG"
    ]
    cone_asts = {
        c.output_net: (c.mode, parse_equation_rhs(" | ".join(c.sop_terms), {}))
        for c in gal.absorbed_cones
    }
    ast_vars = {v for _, ast in cone_asts.values() for v in _collect_vars(ast)}
    has_reg = bool(reg_nets) or any(m == MacrocellMode.REGISTERED for m, _ in cone_asts.values())
    has_comb_feedback = any(v not in pin_inputs and v not in reg_nets for v in ast_vars)

    ar_neg = gal.global_ar_expr.startswith("!") if gal.global_ar_expr else False
    ar_net = gal.global_ar_expr.lstrip("!") if gal.global_ar_expr else None

    def _format_vector(
        env: dict[str, bool],
        reg_state: dict[str, bool],
        known_reg: bool,
        pulse_clk: bool,
    ) -> str:
        full_env = {**env, **reg_state}
        if gal.clock_net:
            full_env.setdefault(gal.clock_net, pulse_clk)
        chars: list[str] = []
        for p in range(1, total_pins + 1):
            assign = gal.pinout.get(p)
            if assign is None or assign.direction in ("POWER_GND", "POWER_VCC", "SPARE"):
                chars.append("N")
            elif assign.direction == "CLOCK":
                chars.append("C" if pulse_clk else "0")
            elif assign.direction == "INPUT":
                chars.append("1" if env.get(assign.net_name, False) else "0")
            elif assign.direction == "OUTPUT_REG":
                if not known_reg:
                    chars.append("X")
                else:
                    chars.append("H" if reg_state.get(assign.net_name, False) else "L")
            elif assign.direction == "OUTPUT_COMB":
                if (
                    has_comb_feedback
                    or assign.net_name not in cone_asts
                    or (not known_reg and any(v in reg_nets for v in _collect_vars(cone_asts[assign.net_name][1])))
                ):
                    chars.append("X")
                else:
                    val = _eval_vec(cone_asts[assign.net_name][1], full_env)
                    chars.append("H" if val else "L")
            else:
                chars.append("N")
        return "".join(chars)

    vectors: list[str] = []
    if not has_reg:
        eval_inputs = pin_inputs[:8]
        for bits in product((False, True), repeat=len(eval_inputs)):
            if len(vectors) >= max_vectors:
                break
            env = dict(zip(eval_inputs, bits))
            for extra in pin_inputs[8:]:
                env[extra] = False
            vectors.append(_format_vector(env, {}, True, False))
    else:
        reg_state: dict[str, bool] = {rn: False for rn in reg_nets}
        known_reg = False

        def _base_env(reset_asserted: bool) -> dict[str, bool]:
            env = {inp: False for inp in pin_inputs}
            if ar_net and ar_net in env:
                env[ar_net] = (not reset_asserted) if ar_neg else reset_asserted
            return env

        if ar_net and ar_net in pin_inputs:
            rst_env = _base_env(reset_asserted=True)
            reg_state = {rn: False for rn in reg_nets}
            known_reg = True
            vectors.append(_format_vector(rst_env, reg_state, known_reg, pulse_clk=False))

        non_ar_inputs = [inp for inp in pin_inputs if inp != ar_net]
        eval_inputs = non_ar_inputs[:6]
        cycles_per_pattern = 18 if any(v in reg_nets for v in ast_vars) else 2

        for bits in product((False, True), repeat=len(eval_inputs)):
            if len(vectors) >= max_vectors:
                break
            env = _base_env(reset_asserted=False)
            for k, b in zip(eval_inputs, bits):
                env[k] = b

            for _ in range(cycles_per_pattern):
                if len(vectors) >= max_vectors:
                    break
                prev_full = {**env, **reg_state}
                if gal.clock_net:
                    prev_full.setdefault(gal.clock_net, True)
                next_reg: dict[str, bool] = {}
                for rn in reg_nets:
                    if rn in cone_asts:
                        next_reg[rn] = bool(_eval_vec(cone_asts[rn][1], prev_full))
                    else:
                        next_reg[rn] = reg_state.get(rn, False)
                reg_state = next_reg
                known_reg = True
                vectors.append(_format_vector(env, reg_state, known_reg, pulse_clk=True))

    if not vectors:
        return

    raw = jed_path.read_bytes()
    if b"\x02" not in raw or b"\x03" not in raw:
        return

    stx_idx = raw.index(b"\x02")
    etx_idx = raw.index(b"\x03")
    body = raw[stx_idx:etx_idx].decode("ascii", errors="replace").rstrip("\r\n")
    if body.endswith("*"):
        body = body[:-1].rstrip("\r\n")

    vec_lines = [f"*QV{len(vectors)}"]
    for idx, vec in enumerate(vectors, 1):
        vec_lines.append(f"*V{idx:04d} {vec}")
    vec_lines.append("*")

    new_stx_to_etx = (body + "\n" + "\n".join(vec_lines) + "\n\x03").encode("ascii")
    csum = sum(new_stx_to_etx) & 0xFFFF
    jed_path.write_bytes(raw[:stx_idx] + new_stx_to_etx + f"{csum:04x}\n".encode("ascii"))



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
        out_tokens: list[str] = []
        for part in re.split(r"\s+([&#])\s+", rhs_raw.strip()):
            tok = part.strip()
            if not tok:
                continue
            if tok == "&":
                out_tokens.append("*")
            elif tok == "#":
                out_tokens.append("+")
            elif tok in ("(", ")"):
                out_tokens.append(tok)
            elif tok == "'b'1":
                out_tokens.append("VCC")
            elif tok == "'b'0":
                out_tokens.append("GND")
            else:
                neg = tok.startswith("!")
                core = tok[1:] if neg else tok
                cupl_id = net_to_cupl.get(core) or sanitize_cupl_name(core)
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
            _append_jedec_test_vectors(jed_path, gal, total_pins)

    return pld_path, jed_path
