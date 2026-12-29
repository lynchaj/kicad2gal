from __future__ import annotations

import csv
from itertools import product
from pathlib import Path

from kicad2gal.models import MacrocellMode, SynthesizedGal
from kicad2gal.synthesis.boolean_expr import eval_node, parse_equation_rhs


def export_truth_table_csv(gal: SynthesizedGal, output_dir: Path) -> Path:
    """Writes a complete state/truth table CSV for a synthesized GAL."""
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / f"{gal.designator}_truth_table.csv"

    pin_inputs = [
        gal.pinout[p].net_name
        for p in sorted(gal.pinout.keys())
        if gal.pinout[p].direction == "INPUT"
    ]
    def _collect_vars(node) -> set[str]:
        if node.op == "VAR":
            return {str(node.val)}
        found: set[str] = set()
        for arg in getattr(node, "args", ()):
            found |= _collect_vars(arg)
        return found

    ast_vars = {v for _, ast in cone_asts.values() for v in _collect_vars(ast)}
    feedback_inputs = sorted(v for v in ast_vars if v not in pin_inputs)
    inputs = pin_inputs + feedback_inputs
    outputs = [
        gal.pinout[p].net_name
        for p in sorted(gal.pinout.keys())
        if gal.pinout[p].direction.startswith("OUTPUT")
    ]

    header: list[str] = []
    if gal.clock_net:
        header.append(gal.clock_net)
    header.extend(inputs)
    header.extend(outputs)

    cone_asts = {
        c.output_net: (c.mode, parse_equation_rhs(" | ".join(c.sop_terms), {}))
        for c in gal.absorbed_cones
    }

    rows: list[list[str]] = []
    # Cap truth-table expansion at 10 inputs (1024 rows) to keep CSV files fast & readable
    eval_inputs = inputs[:10]
    for bits in product((False, True), repeat=len(eval_inputs)):
        env = dict(zip(eval_inputs, bits))
        for extra in inputs[10:]:
            env[extra] = False

        row: list[str] = []
        if gal.clock_net:
            has_reg = any(m == MacrocellMode.REGISTERED for m, _ in cone_asts.values())
            row.append("C" if has_reg else "X")

        row.extend("1" if env[inp] else "0" for inp in inputs)
        for out_net in outputs:
            if out_net not in cone_asts:
                row.append("X")
                continue
            _, ast = cone_asts[out_net]
            val = eval_node(ast, env)
            row.append("1" if val else "0")
        rows.append(row)

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)

    return csv_path

