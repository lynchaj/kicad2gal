#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


def find_top_level_schematics(root_dir: Path) -> list[Path]:
    """Finds top-level .kicad_sch or .sch files across nested folders, skipping autosaves, backups, and sub-sheets."""
    all_sch = sorted(
        list(root_dir.rglob("*.kicad_sch")) + list(root_dir.rglob("*.sch"))
    )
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
        description="Read-only batch scanner for kicad2gal across any KiCad project folder(s)."
    )
    parser.add_argument(
        "source_dirs",
        nargs="+",
        type=Path,
        help="One or more directories containing KiCad schematics to scan",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=None,
        help="Write reports, logs, and .jed files to this folder (prints summary to stdout if omitted)",
    )
    parser.add_argument(
        "--zip",
        action="store_true",
        help="Create a .zip archive of --output-dir (requires -o/--output-dir)",
    )
    args = parser.parse_args()

    if args.zip and args.output_dir is None:
        parser.error("--zip requires -o / --output-dir so no files are written without explicit permission.")

    out_root: Path | None = None
    if args.output_dir is not None:
        out_root = args.output_dir.expanduser().resolve()
        if out_root.exists():
            shutil.rmtree(out_root)
        out_root.mkdir(parents=True, exist_ok=True)

    summary_lines = [
        "# kicad2gal Multi-Project Consolidation Scan Summary",
        "",
        "| Project | Board | Schematic | Status | Synthesized PLDs |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    total_passed = 0
    total_failed = 0

    for raw_dir in args.source_dirs:
        src_root = raw_dir.expanduser().resolve()
        if not src_root.exists():
            print(f"[SKIP] Directory not found: {src_root}", file=sys.stderr)
            continue

        proj_name = src_root.name
        schematics = find_top_level_schematics(src_root)
        print(f"\n==================== {proj_name} ({len(schematics)} board(s)) ====================")

        for sch in schematics:
            siblings = [s for s in schematics if s.parent == sch.parent]
            rel_parent = "__".join(sch.parent.relative_to(src_root).parts) if sch.parent != src_root else ""
            board_label = (
                f"{rel_parent}__{sch.stem}"
                if (len(siblings) > 1 and rel_parent)
                else (rel_parent or sch.stem)
            )

            log_lines: list[str] = [f"Project: {proj_name}\nSchematic: {sch}\n"]
            ok = True
            board_out: Path | None = (out_root / proj_name / board_label) if out_root else None
            if board_out:
                board_out.mkdir(parents=True, exist_ok=True)

            cmds = [("analyze", [])]
            if board_out is not None:
                cmds.append(("build", ["-o", str(board_out)]))
            else:
                cmds.append(("build", []))

            jed_count = 0
            for subcmd, extra in cmds:
                cmd = [sys.executable, "-m", "kicad2gal.cli", subcmd, str(sch), *extra]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                log_lines.append(f"$ {' '.join(cmd)}\n{proc.stdout}{proc.stderr}\n")
                if subcmd == "build" and board_out is None:
                    jed_count = proc.stdout.count("- **Synthesized GAL Packages:**") and sum(
                        1 for ln in proc.stdout.splitlines() if ln.startswith("### GAL")
                    )
                if proc.returncode != 0:
                    ok = False
                    break

            if board_out is not None:
                (board_out / "analysis_and_build.log").write_text("\n".join(log_lines), encoding="utf-8")
                jed_count = len(list(board_out.glob("*.jed")))

            status_str = "PASS" if ok else "FAIL"
            print(f"  [{status_str}] {proj_name}/{board_label} ({sch.name}) -> {jed_count} PLD(s)")
            summary_lines.append(
                f"| `{proj_name}` | `{board_label}` | `{sch.name}` | {status_str} | {jed_count} |"
            )
            if ok:
                total_passed += 1
            else:
                total_failed += 1

    summary_md = "\n".join(summary_lines) + "\n"
    if out_root is not None:
        (out_root / "SUMMARY.md").write_text(summary_md, encoding="utf-8")
        print(f"\nSuite complete: {total_passed} passed, {total_failed} failed.")
        print(f"Summary table written to: {out_root / 'SUMMARY.md'}")
        if args.zip:
            zip_file = shutil.make_archive(str(out_root), "zip", root_dir=out_root.parent, base_dir=out_root.name)
            print(f"Created archive: {zip_file}")
    else:
        print(f"\nScan complete (read-only stdout mode; pass -o <dir> to save files): {total_passed} passed, {total_failed} failed.\n")
        print(summary_md)


if __name__ == "__main__":
    main()
