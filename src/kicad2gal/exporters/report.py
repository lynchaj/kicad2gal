from __future__ import annotations

from pathlib import Path

from kicad2gal.models import ConsolidationPlan


def export_markdown_report(plan: ConsolidationPlan, output_dir: Path) -> Path:
    """Generates consolidation_report.md from a solved ConsolidationPlan."""
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "consolidation_report.md"

    elim_count = len(plan.eliminated_components)
    gal_count = len(plan.synthesized_gals)
    net_savings = elim_count - gal_count

    lines: list[str] = [
        f"# KiCad-to-GAL Consolidation Report — `{plan.project_name}`",
        "",
        "## 1. Executive Summary",
        f"- **Eliminated Discrete ICs:** {elim_count}",
        f"- **Synthesized GAL Packages:** {gal_count}",
        f"- **Net IC Package Reduction:** {net_savings:+d} packages",
        f"- **Inter-GAL Bridge Nets:** {', '.join(plan.bridge_nets) if plan.bridge_nets else 'None'}",
        "",
        "## 2. Eliminated Components (Safe to Remove)",
        "| Reference | Value | Voltage Domain | Absorbed Into |",
        "| :--- | :--- | :--- | :--- |",
    ]

    for comp in plan.eliminated_components:
        host_gals = sorted(
            {
                g.designator
                for g in plan.synthesized_gals
                for cone in g.absorbed_cones
                if comp.ref in cone.source_refs
            }
        )
        lines.append(
            f"| `{comp.ref}` | {comp.value} | {comp.voltage_domain.value} | {', '.join(host_gals)} |"
        )

    lines.extend(
        [
            "",
            "## 3. Retained / Excluded Components",
            "| Reference | Value | Status | Reason |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for comp in plan.retained_components:
        if comp.status_reason.startswith("Non-glue-logic"):
            continue
        lines.append(
            f"| `{comp.ref}` | {comp.value} | `{comp.status.value}` | {comp.status_reason} |"
        )

    lines.extend(["", "## 4. Synthesized GAL Pinouts & Net Labels"])
    for gal in plan.synthesized_gals:
        vcc_pin = 24 if gal.device_type in ("GAL22V10", "GAL20V8", "PAL20L8", "PAL20R4", "PAL20R6", "PAL20R8") else 20
        gnd_pin = vcc_pin // 2
        lines.extend(
            [
                "",
                f"### {gal.designator} (`{gal.device_type}`, mode: `{gal.mode}`)",
                "| Pin | KiCad Net Label | Direction | Minimized Equation |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for pin_num in range(1, vcc_pin + 1):
            if pin_num == gnd_pin:
                lines.append(f"| {pin_num} | `GND` | POWER_GND | — |")
            elif pin_num == vcc_pin:
                lines.append(f"| {pin_num} | `+5V` | POWER_VCC | — |")
            elif pin_num in gal.pinout:
                p = gal.pinout[pin_num]
                eq = f"`{p.equation}`" if p.equation else "—"
                lines.append(f"| {pin_num} | `{p.net_name}` | {p.direction} | {eq} |")
            else:
                lines.append(f"| {pin_num} | `NC` | SPARE | — |")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path

