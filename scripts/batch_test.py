#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_PROJECTS = [
    Path("~/projects/nhyodyne"),
    Path("~/projects/rhyophyre"),
    Path("~/projects/duodyne"),
    Path("~/projects/kilby"),
    Path("~/projects/floptini"),
]

def find_top_level_schematics(root_dir: Path) -> list[Path]:
    """Finds top-level .kicad_sch or .sch files across nested folders (including !development / !retired)."""
    all_sch = sorted(
        list(root_dir.rglob("*.kicad_sch")) + list(root_dir.rglob("*.sch"))
    )
    # Collect any sub-sheet filenames explicitly referenced by a parent schematic
    referenced_subsheets: set[Path] = set()
    for sch in all_sch:
        if sch.name.startswith("_autosave-"):
            continue
        txt = sch.read_text(encoding="utf-8", errors="replace")
        for cand in all_sch:
            if cand != sch and cand.name in txt:
                referenced_subsheets.add(cand.resolve())

    top_level: list[Path] = []
    for sch in all_sch:
        if sch.name.startswith("_autosave-"):
            continue
        if any(part.startswith(".") or "backup" in part.lower() for part in sch.parts):
            continue
        if sch.suffix == ".sch" and sch.with_suffix(".kicad_sch").exists():
            continue
        if sch.resolve() in referenced_subsheets:
            continue
        top_level.append(sch)
    return top_level

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Multi-project batch runner for kicad2gal analyze + build."
    )
    parser.add_argument(
        "source_dirs",
        nargs="*",
        type=Path,
        default=DEFAULT_PROJECTS,
        help="One or more project folders (defaults to nhyodyne, rhyophyre, duodyne, kilby, floptini)",
    )
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("../galtests"), help="Output directory")
    parser.add_argument("--zip", action="store_true", help="Create a .zip archive of the output directory")
    args = parser.parse_args()

    out_root = args.output_dir.expanduser().resolve()
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    summary_lines = [
        "# kicad2gal Multi-Project Regression Suite Summary",
        "",
        "| Project | Board | Schematic | Status | Synthesized GALs (.jed) |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    total_passed = 0
    total_failed = 0

    for raw_dir in args.source_dirs:
        src_root = raw_dir.expanduser().resolve()
        if not src_root.exists():
            print(f"[SKIP] Directory not found: {src_root}")
            continue

        proj_name = src_root.name
        schematics = find_top_level_schematics(src_root)
        print(f"\n==================== {proj_name} ({len(schematics)} board(s)) ====================")

        for sch in schematics:
            siblings = [s for s in schematics if s.parent == sch.parent]
            rel_parent = "__".join(sch.parent.relative_to(src_root).parts) if sch.parent != src_root else ""
            board_label = f"{rel_parent}__{sch.stem}" if (len(siblings) > 1 and rel_parent) else (rel_parent or sch.stem)
            board_out = out_root / proj_name / board_label
            board_out.mkdir(parents=True, exist_ok=True)
            log_path = board_out / "analysis_and_build.log"

            log_lines: list[str] = [f"Project: {proj_name}\nSchematic: {sch}\n"]
            ok = True
            for subcmd, extra in [("analyze", []), ("build", ["-o", str(board_out)])]:
                cmd = [sys.executable, "-m", "kicad2gal.cli", subcmd, str(sch), *extra]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                log_lines.append(f"$ {' '.join(cmd)}\n{proc.stdout}{proc.stderr}\n")
                if proc.returncode != 0:
                    ok = False
                    break

            log_path.write_text("\n".join(log_lines), encoding="utf-8")
            jed_count = len(list(board_out.glob("*.jed")))
            status_str = "PASS" if ok else "FAIL"
            print(f"  [{status_str}] {proj_name}/{board_label} ({sch.name}) -> {jed_count} .jed")
            summary_lines.append(
                f"| `{proj_name}` | `{board_label}` | `{sch.name}` | {status_str} | {jed_count} |"
            )
            if ok:
                total_passed += 1
            else:
                total_failed += 1

    (out_root / "SUMMARY.md").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    print(f"\nSuite complete: {total_passed} passed, {total_failed} failed.")
    print(f"Summary table written to: {out_root / 'SUMMARY.md'}")

    if args.zip:
        zip_file = shutil.make_archive(str(out_root), "zip", root_dir=out_root.parent, base_dir=out_root.name)
        print(f"Created archive: {zip_file}")

if __name__ == "__main__":
    main()
