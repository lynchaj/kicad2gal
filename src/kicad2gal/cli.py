from __future__ import annotations

from pathlib import Path
from rich.console import Console
import tempfile
import typer
import yaml

from kicad2gal.exporters.cupl_jedec import export_cupl_and_jedec
from kicad2gal.exporters.eprom_verilog import export_eprom_lut, export_portable_verilog
from kicad2gal.exporters.report import export_markdown_report
from kicad2gal.exporters.truth_table import export_truth_table_csv
from kicad2gal.models import ConsolidationStatus
from kicad2gal.parser.cupl_reader import load_existing_pld
from kicad2gal.parser.schematic import parse_kicad_project
from kicad2gal.rules.device_loader import load_device_registry
from kicad2gal.rules.exclusion_engine import RuleAuditConfig, evaluate_components
from kicad2gal.solver.packer import SolverConfig, solve_gal_consolidation
from kicad2gal.synthesis.graph_builder import build_logic_cones

app = typer.Typer(
    name="kicad2gal",
    help="Consolidate KiCad (v4-v10) discrete 74xx/CD4xxx glue logic into GAL/PAL PLDs, PROM/EPROM LUTs, or Verilog.",
    no_args_is_help=True,
)

status_console = Console(stderr=True)

DEFAULT_DEVICES_DIR = Path(__file__).resolve().parents[2] / "devices"


@app.command("init")
def init_config(
    output: Path | None = typer.Option(None, "--output", "-o", help="Output YAML path (prints to stdout if omitted)"),
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing config"),
) -> None:
    """Outputs a starter kicad2gal.yaml configuration (writes to disk only when -o is given)."""
    example = DEFAULT_DEVICES_DIR.parent / "kicad2gal.example.yaml"
    template = (
        example.read_text(encoding="utf-8")
        if example.exists()
        else "project:\n  name: my_project\nsolver:\n  allowed_devices: [\"GAL16V8\", \"GAL20V8\", \"GAL22V10\"]\n"
    )
    if output is None:
        typer.echo(template)
        return
    if output.exists() and not force:
        typer.secho(f"Error: {output} already exists. Use --force to overwrite.", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    output.write_text(template, encoding="utf-8")
    typer.secho(f"Created configuration file: {output}", fg=typer.colors.GREEN)


@app.command("list-devices")
def list_devices(
    devices_dir: Path = typer.Option(DEFAULT_DEVICES_DIR, "--devices-dir", help="Path to devices/"),
) -> None:
    """Displays all loaded target PLDs and 74xx/CD4xxx logic definitions."""
    registry = load_device_registry(devices_dir)
    typer.secho("=== Target PLDs (Tier 1) ===", bold=True)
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
    """Read-only schematic audit: evaluates logic ICs and prints synthesized Boolean cones to stdout."""
    registry = load_device_registry(devices_dir)
    raw_cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    rule_cfg = RuleAuditConfig.from_dict(raw_cfg or {})

    with status_console.status(f'[cyan]Analyzing {schematic.name}...[/cyan]') as st:
        parsed = parse_kicad_project(schematic)
        st.update(f'[cyan]Auditing {len(parsed.components)} components...[/cyan]')
        matched_specs = evaluate_components(parsed.components, parsed.nets, registry, rule_cfg)
        st.update('[cyan]Synthesizing logic cones...[/cyan]')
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
    output_dir: Path | None = typer.Option(None, "--output-dir", "-o", help="Write files to this folder (prints to stdout if omitted)"),
    device: list[str] | None = typer.Option(None, "--device", "-d", help="Tier-1 target PLD(s), e.g. GAL16V8, GAL20V8, GAL22V10, PAL16L8, or 'all'"),
    eprom: str | None = typer.Option(None, "--eprom", help="Tier-2 PROM/EPROM LUT target (e.g. 74S288, 82S129, 27C64, 28C256)"),
    emit_verilog: bool = typer.Option(False, "--emit-verilog", help="Tier-3 portable Verilog (.v) hand-off for CPLDs"),
    devices_dir: Path = typer.Option(DEFAULT_DEVICES_DIR, "--devices-dir", help="Path to devices/"),
    existing_pld: list[str] | None = typer.Option(None, "--existing-pld", help="Reprogram/absorb into existing PLD, e.g. U11:path/to/CUPL.PLD"),
    no_jedec: bool = typer.Option(False, "--no-jedec", help="Skip invoking galasm for .jed compilation"),
) -> None:
    """Synthesizes consolidation plan; writes files ONLY when -o/--output-dir is specified."""
    registry = load_device_registry(devices_dir)
    raw_cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    rule_cfg = RuleAuditConfig.from_dict(raw_cfg or {})
    solver_cfg = SolverConfig.from_dict(raw_cfg or {})
    out_cfg = (raw_cfg or {}).get("output", {}) or {}

    if device:
        expanded: list[str] = []
        for item in device:
            for tok in item.split(","):
                t = tok.strip().upper()
                if t == "ALL":
                    expanded.extend(registry.plds.keys())
                elif t:
                    expanded.append(t)
        solver_cfg.allowed_devices = expanded

    with status_console.status(f'[cyan]Analyzing {schematic.name}...[/cyan]') as st:
        parsed = parse_kicad_project(schematic)
        st.update(f'[cyan]Auditing {len(parsed.components)} components...[/cyan]')
        matched_specs = evaluate_components(parsed.components, parsed.nets, registry, rule_cfg)
        st.update('[cyan]Synthesizing logic cones...[/cyan]')
        cones = build_logic_cones(parsed.components, parsed.nets, matched_specs)
    loaded_existing = []
    for entry in (raw_cfg or {}).get("existing_plds") or []:
        if isinstance(entry, dict) and entry.get("ref") and entry.get("pld_file"):
            p = Path(entry["pld_file"])
            if not p.is_absolute() and config_path.exists():
                p = config_path.parent / p
            loaded_existing.append(load_existing_pld(str(entry["ref"]), p, parsed.components))
    for spec_str in existing_pld or []:
        if ":" in spec_str:
            eref, epath = spec_str.split(":", 1)
            loaded_existing.append(load_existing_pld(eref.strip(), Path(epath.strip()), parsed.components))
    plan = solve_gal_consolidation(
        parsed.project_name,
        parsed.components,
        cones,
        registry.plds,
        solver_cfg,
        existing_plds=loaded_existing or None,
    )

    if output_dir is None:
        # Read-only stdout mode: render everything in a temporary directory and print to stdout
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            rpt = export_markdown_report(plan, tmp_dir)
            typer.echo(rpt.read_text(encoding="utf-8"))
            for gal in plan.synthesized_gals:
                pld_path, _ = export_cupl_and_jedec(gal, parsed.project_name, tmp_dir, compile_jedec=False)
                typer.secho(f"\n=== {pld_path.name} ({gal.device_type}) ===", bold=True)
                typer.echo(pld_path.read_text(encoding="utf-8"))
                if emit_verilog:
                    v_path = export_portable_verilog(gal, parsed.project_name, tmp_dir)
                    typer.secho(f"\n=== {v_path.name} (Verilog CPLD Hand-off) ===", bold=True)
                    typer.echo(v_path.read_text(encoding="utf-8"))
        return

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
        if eprom:
            bin_path, hex_path, note = export_eprom_lut(gal, output_dir, eprom_part=eprom)
            typer.secho(f"Generated EPROM LUT ({eprom.upper()}): {bin_path.name}, {hex_path.name} — {note}", fg=typer.colors.CYAN)
        if emit_verilog:
            v_path = export_portable_verilog(gal, parsed.project_name, output_dir)
            typer.secho(f"Generated Verilog CPLD module: {v_path.name}", fg=typer.colors.CYAN)


if __name__ == "__main__":
    app()
