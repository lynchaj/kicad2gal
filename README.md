kicad2gal — KiCad 10 Glue-Logic to GAL16V8 / GAL22V10 Consolidator

[![CI](https://github.com/lynchaj/kicad2gal/actions/workflows/ci.yml/badge.svg)](https://github.com/lynchaj/kicad2gal/actions/workflows/ci.yml)
Status: Prototyping and Early Implementation Phase (Alpha, pre-release)
kicad2gal is a command-line EDA tool that parses KiCad 10 schematics (.kicad_sch), identifies discrete 74xx/CD4xxx glue logic, and synthesizes an optimized consolidation plan using GAL16V8 and GAL22V10 Programmable Logic Devices (PLDs).
Instead of manually translating dozens of gates, decoders, and flip-flops into Boolean equations, kicad2gal analyzes your entire schematic netlist, respects electrical and voltage-domain boundaries, partitions complex logic across one or more GALs, and generates programmer-ready JEDEC files.

Key Design Goals

• Minimize Physical Package Count: Optimizes for the complete elimination of discrete ICs. A chip is only marked for removal if 100% of its functional units are absorbed into GALs or unused.
• Multi-GAL Logic Spanning: Aggregates large, interconnected logic networks and partitions them across multiple GALs (e.g., 2 × GAL22V10 + 1 × GAL16V8) using synthesized inter-GAL bridge nets.
• Full PLD Feature Utilization: Automatically assigns bidirectional OLMC pins as inputs, combinational outputs, or registered outputs, while exploiting dedicated clocks, /OE controls, and GAL22V10 global AR/SP terms.
• Electrical, Asynchronous & Voltage-Domain Safety:
	• Automatically excludes open-collector drivers (74LS06, 74LS07), bidirectional bus transceivers (74LS245), transparent latches (74LS373), and RC Schmitt-trigger networks (74LS14).
	• Distinguishes synchronous flip-flops (74LS74, 74LS273) from non-synthesizable asynchronous ripple/gated-clock circuits.
	• Enforces 3.3V / 5V interfacing safety (allowing 3.3V outputs to feed 5V GAL inputs while blocking unsafe 5V GAL outputs from driving non-5V-tolerant 3.3V receivers).

Planned Outputs

Running kicad2gal project.kicad_sch generates:
1. consolidation_report.md — Summary of eliminated ICs, retained ICs (with exact exclusion reasons), propagation-delay warnings, and pin-by-pin net label maps for each new GAL.
2. <gal_name>_truth_table.csv — Complete state/truth table for verification and test vectors.
3. <gal_name>.pld — Clean, commented CUPL / galasm-compatible logic source file.
4. <gal_name>.jed — Standard JEDEC fuse map ready for TL866II+ / T48 / XGecu programmers.

Documentation

• See SPECIFICATION.md for the full pipeline architecture, solver constraints, and synthesis rules.
• See devices/ for the declarative YAML schema used to model PLDs and 74xx/CD4xxx logic families.# kicad2gal
