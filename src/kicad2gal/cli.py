from __future__ import annotations

from pathlib import Path
import shutil
import typer
import yaml

from kicad2gal.exporters.cupl_jedec import export_cupl_and_jedec
from kicad2gal.exporters.report import export_markdown_report
from kicad2gal.exporters.truth_table import export_truth_table_csv
from kicad2gal.models import ConsolidationStatus
from kicad2gal.parser.schematic import parse_kicad_project
from kicad2gal.rules.device_loader import load_device_registry
from kicad2gal.rules.exclusion_engine import RuleAuditConfig, evaluate_components
from kicad2gal.solver.packer import SolverConfig, solve_gal_consolidation
from kicad2gal.synthesis.graph_builder import build_logic_cones

app = typer.Typer(
    name="kicad2gal",
    help="Consolidate KiCad (v4-v10) discrete 74xx/CD4xxx glue logic into GAL16V8 and GAL22V10 PLDs.",
    no_args_is_help=True,
)

DEFAULT_DEVICES_DIR = Path(__file__).resolve().parents[2] / "devices"


@app.command("init")
def init_config(
    output: Path = typer.Option(Path("kicad2gal.yaml"), "--output", "-o", help="Config file path"),
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing config"),
) -> None:
    """Generates a starter kicad2gal.yaml configuration file in the current directory."""
    if output.exists() and not force:
        typer.secho(f"Error: {output} already exists. Use --force to overwrite.", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    example = DEFAULT_DEVICES_DIR.parent / "kicad2gal.example.yaml"
    if example.exists():
        shutil.copyfile(example, output)
    else:
        output.write_text("project:\n  name: my_project\n  output_dir: ./gal_consolidation\n", encoding="utf-8")
    typer.secho(f"Created configuration file: {output}", fg=typer.colors.GREEN)


@app.command("list-devices")
def list_devices(
    devices_dir: Path = typer.Option(DEFAULT_DEVICES_DIR, "--devices-dir", help="Path to devices/"),
) -> None:
    """Displays all loaded target PLDs and 74xx/CD4xxx logic definitions."""
    registry = load_device_registry(devices_dir)
    typer.secho("=== Target PLDs ===", bold=True)
    for name, data in registry.plds.items():
        typer.echo(f"  - {name} ({data.get('package', 'DIP')}, {data.get('vcc_nominal', 5.0)}V)")

    typer.secho("\n=== Supported Logic Families ===", bold=True)
    for spec in registry.logic_devices:
        typer.echo(f"  - {spec.name:<32} policy={spec.consolidation_policy:<11} category={spec.category}")


@app.command("analyze")
def analyze_schematic(
    schematic: Path = typer.Argument(..., exists=True, help="Root KiCad schematic (.kicad_sch for v6-v10, or .sch for v4-v5)"),
    config_path: Path = typer.Option(Path("kicad2gal.yaml"), "--config", "-c", help="Project YAML config"),
    devices_dir: Path = typer.Option(DEFAULT_DEVICES_DIR, "--devices-dir", help="Path to devices/"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show non-logic components too"),
) -> None:
    """Parses a KiCad 10 schematic, audits logic ICs, and prints synthesized Boolean cones."""
    registry = load_device_registry(devices_dir)
    raw_cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    rule_cfg = RuleAuditConfig.from_dict(raw_cfg or {})

    parsed = parse_kicad_project(schematic)
    matched_specs = evaluate_components(parsed.components, parsed.nets, registry, rule_cfg)
    cones = build_logic_cones(parsed.components, parsed.nets, matched_specs)

    typer.secho(f"Project: {parsed.project_name} | Nets: {len(parsed.nets)} | Components: {len(parsed.components)}", bold=True)
    typer.secho("\n--- Component Eligibility Audit ---", bold=True)
    for ref in sorted(parsed.components.keys()):
        comp = parsed.components[ref]
        if not verbose and ref not in matched_specs and comp.status != ConsolidationStatus.EXCLUDED_USER_OVERRIDE:
            continue
        color = typer.colors.GREEN if comp.status == ConsolidationStatus.ELIGIBLE else typer.colors.YELLOW
        typer.secho(f"  {ref:<6} {comp.value:<15} [{comp.status.value}] {comp.status_reason}", fg=color)

    typer.secho(f"\n--- Synthesized Logic Cones ({len(cones)}) ---", bold=True)
    for cone in cones:
        terms = " # ".join(cone.sop_terms)
        clk_info = f" (CLK={cone.clock_net}, AR={cone.reset_net})" if cone.clock_net else ""
        typer.echo(f"  {cone.output_net} [{cone.mode.value}, {cone.product_term_count} PT]{clk_info} <= {terms}")


@app.command("build")
def build_consolidation(
    schematic: Path = typer.Argument(..., exists=True, help="Root KiCad schematic (.kicad_sch for v6-v10, or .sch for v4-v5)"),
    config_path: Path = typer.Option(Path("kicad2gal.yaml"), "--config", "-c", help="Project YAML config"),
    output_dir: Path = typer.Option(Path("./gal_consolidation"), "--output-dir", "-o", help="Output folder"),
    devices_dir: Path = typer.Option(DEFAULT_DEVICES_DIR, "--devices-dir", help="Path to devices/"),
    no_jedec: bool = typer.Option(False, "--no-jedec", help="Skip invoking galasm for .jed compilation"),
) -> None:
    """Runs full synthesis, multi-GAL partitioning, and file generation."""
    registry = load_device_registry(devices_dir)
    raw_cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    rule_cfg = RuleAuditConfig.from_dict(raw_cfg or {})
    solver_cfg = SolverConfig.from_dict(raw_cfg or {})
    out_cfg = (raw_cfg or {}).get("output", {}) or {}

    parsed = parse_kicad_project(schematic)
    matched_specs = evaluate_components(parsed.components, parsed.nets, registry, rule_cfg)
    cones = build_logic_cones(parsed.components, parsed.nets, matched_specs)
    plan = solve_gal_consolidation(parsed.project_name, parsed.components, cones, registry.plds, solver_cfg)

    report_path = export_markdown_report(plan, output_dir)
    typer.secho(f"Wrote report: {report_path}", fg=typer.colors.GREEN)

    for gal in plan.synthesized_gals:
        csv_path = export_truth_table_csv(gal, output_dir)
        pld_path, jed_path = export_cupl_and_jedec(
            gal,
            parsed.project_name,
            output_dir,
            compile_jedec=not no_jedec and bool(out_cfg.get("generate_jedec", True)),
            galasm_bin=str(out_cfg.get("jedec_compiler", "galasm")),
        )
        typer.secho(f"Generated {gal.designator} ({gal.device_type}): {pld_path.name}, {csv_path.name}", fg=typer.colors.CYAN)
        if jed_path:
            typer.secho(f"Compiled JEDEC: {jed_path}", fg=typer.colors.GREEN)


if __name__ == "__main__":
    app()

