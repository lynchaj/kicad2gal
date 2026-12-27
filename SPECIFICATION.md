KiCad-to-GAL Logic Consolidator (kicad2gal)


1. Overview

kicad2gal is a command-line EDA utility that analyzes a KiCad 10 schematic (.kicad_sch), identifies discrete glue logic (74xx TTL and CD4xxx CMOS families), and synthesizes an optimized consolidation plan using GAL16V8 and GAL22V10 Programmable Logic Devices (PLDs).
The primary objective is to minimize total physical IC package count by aggregating discrete logic across a heterogeneous mix of GAL16V8 and GAL22V10 devices while strictly respecting electrical, voltage-domain, timing, asynchronous, and PLD architectural constraints.

2. Core Objectives & Rules

1. Package-Count Minimization: Optimize for the elimination of complete physical IC packages rather than individual gates.
2. Whole-Chip Elimination Rule: A source IC may only be marked for elimination if 100% of its functional units are either absorbed into one or more GALs or are genuinely unused in the schematic. Partial chip absorption is rejected.
3. Voltage-Domain Safety (3.3V / 5V Rules):
	• Standard GAL16V8 and GAL22V10 devices operate at 5V VCC with TTL input thresholds (\(V_{IH} \ge 2.0\text{V}\)).
	• 3.3V Output → 5V GAL Input: Allowed by default (3.3V > 2.0V).
	• 5V GAL Output → 3.3V Input: Forbidden unless the target IC or net is explicitly marked 5v_tolerant in kicad2gal.yaml. Any logic cone driving a non-tolerant 3.3V receiver must retain its discrete level-shifting buffer.
	• Any discrete IC powered by a 3.3V rail (3V3, +3V3, VDD_3V3) is treated as a 3.3V domain boundary and excluded from absorption.
4. Strict Electrical & Asynchronous Safety:
	• Automatically exclude open-collector/open-drain drivers (74xx05, 74xx06, 74xx07, 74xx38), bidirectional bus transceivers (74xx245), transparent level-sensitive latches (74xx373, 74xx573), monostables (74xx121, 74xx123), and Schmitt-trigger gates (74xx14, 74xx132) connected to passive RC timing networks.
	• Absorb flip-flops (74xx74, 74xx174, 74xx175, 74xx273, 74xx374) only when wired in synchronous edge-triggered mode with a clean clock net and global-compatible reset/preset lines. Reject ripple counters, gated clocks, and combinational feedback loops.
5. Multi-GAL Logic Aggregation: Allow large, interconnected logic networks (combinational and synchronous sequential) to be partitioned across multiple GALs (e.g., 2 × GAL22V10 + 1 × GAL16V8) via synthesized inter-GAL bridge nets.
6. Full GAL Feature Exploitation: Dynamically assign bidirectional I/O (OLMC) pins as inputs, combinational outputs, or registered outputs, and utilize dedicated clock inputs, /OE pins, and GAL22V10 global Asynchronous Reset (AR) / Synchronous Preset (SP) terms.
7. Non-Destructive Workflow: The tool never overwrites the user's schematic; it outputs reports, truth tables, CUPL files, and programmer-ready JEDEC files.

3. System Architecture & Pipeline


Stage 1: Schematic Ingestion & Netlist Extraction

• Parse KiCad 10 .kicad_sch files (including hierarchical sub-sheets).
• Resolve connectivity across wires, junctions, global labels, local labels, and power rails (VCC, GND, +5V, +3V3, etc.).
• Detect the VCC voltage rail connected to each physical IC to classify its voltage domain (5V vs. 3.3V).
• Group multi-unit symbols (e.g., U4A–U4D of a 74LS00) under their physical reference designator (U4) and flag unused units.

Stage 2: Logic Library & Exclusion Filtering

Match component Value and Lib_ID against the devices/logic/ YAML library and run a three-tier exclusion pass:
• Tier A — Device-Level Electrical Exclusions: Open-collector outputs (06, 07), bus transceivers (245), transparent latches (373), analog/RC timers (123).
• Tier B — Voltage-Domain Exclusions: 3.3V-powered ICs or 5V logic cones driving non-5V-tolerant 3.3V inputs.
• Tier C — Topological / Asynchronous Exclusions: Ripple clocks, gated clocks, independent per-flip-flop PRE/CLR lines that violate GAL global AR/SP limits, RC networks on Schmitt triggers, and combinational feedback loops.

Stage 3: Logic Graph Aggregation & Boolean Synthesis

• Merge all eligible logic gates, decoders, multiplexers, and synchronous flip-flops into unified Connected Logic Graphs.
• Collapse multi-level combinational paths into flat Sum-of-Products (SOP) equations and minimize product terms (Quine-McCluskey / Espresso heuristic).
• Cluster synchronous flip-flops by shared Clock and Reset/Preset domains.

Stage 4: Multi-GAL Partitioning & Heterogeneous Packing (Solver)

• Solve a constrained optimization problem using Google OR-Tools (CP-SAT) to pack logic graphs into the minimum number of GAL16V8 and GAL22V10 chips.
• Multi-GAL Spanning (Min-Cut Decomposition):
	• When a unified logic graph exceeds a single GAL's pin or product-term budget, partition the graph across multiple GALs.
	• Minimize cut-set edges (inter-GAL bridge nets) to preserve I/O pins.
	• Track cascading combinational depth across GAL boundaries and emit timing warnings if a path exceeds max_combinational_gal_depth (default: 2 GAL delays, ~30 ns).
• Hard Architectural Constraints per GAL:
	• GAL16V8: Max 18 logic pins (up to 16 inputs, up to 8 OLMCs), 1 global clock (Pin 1), 1 global /OE (Pin 11) in Registered mode, max 7–8 product terms per output.
	• GAL22V10: Max 22 logic pins (up to 22 inputs, up to 10 OLMCs), 1 global clock (Pin 1), variable product terms per output (8 to 16 depending on pin), 1 global AR product term, 1 global SP product term.
• Objective Function:
\(\text{Maximize\ }(\text{Eliminated\ Source\ ICs})-w_{1}(\text{GAL16V8\ Count})-w_{2}(\text{GAL22V10\ Count})-w_{3}(\text{Inter-GAL\ Cut\ Nets})\)

Stage 5: Pin Assignment & Output Generation

• Map outputs to physical OLMC pins based on required product-term counts (matching wide equations to center pins 17–20 of a GAL22V10 that support 14–16 product terms).
• Assign descriptive net labels to every GAL pin, naming internal bridge nets clearly (e.g., GAL1_TO_GAL2_MEMSEL).

4. Command-Line Interface (CLI)

Entrypoint: kicad2gal <command> <schematic.kicad_sch> [options]

Subcommands

• kicad2gal analyze <schematic.kicad_sch>: Runs Stages 1–4 and prints/writes consolidation_report.md without generating .pld or .jed files (fast dry-run for exploring schematic partitioning).
• kicad2gal build <schematic.kicad_sch>: Runs the full pipeline (Stages 1–5) and generates all report, .csv, .pld, and .jed artifacts.
• kicad2gal init: Generates a starter kicad2gal.yaml configuration file in the current directory.
• kicad2gal list-devices: Displays all supported PLD targets and 74xx/CD4xxx logic models loaded from devices/, along with their consolidation policy (always, conditional, never).

Common Flags

• -c, --config <file>: Path to project configuration YAML (default: ./kicad2gal.yaml).
• -o, --output-dir <dir>: Output directory for generated files (default: ./gal_consolidation).
• --device <GAL16V8|GAL22V10|AUTO>: Restrict target PLD family (default: AUTO, allowing any mix).
• --prefer-22v10: Adjusts solver weights to favor fewer GAL22V10 packages over GAL16V8 packages.
• --max-depth <int>: Override max_combinational_gal_depth (default: 2).
• --no-jedec: Skip invoking galasm (useful when inspecting .pld equations on systems without galasm installed).
• -v, --verbose: Print detailed netlist extraction, excluded IC reasons, and solver statistics.

5. Input & Output Artifacts


Inputs

• <project>.kicad_sch (KiCad 10 root schematic file)
• kicad2gal.yaml (Optional configuration file)

Outputs

1. Consolidation Report (consolidation_report.md)
	• Executive summary: Before/after physical IC count, net package reduction, and GAL utilization breakdown.
	• Eliminated Components Table: Exact reference designators (U2, U4, U6...) confirmed 100% absorbed or unused.
	• Retained / Excluded Components Table: Reference designators kept, categorized by exact reason (Open-Collector Driver, 3.3V Domain Boundary, Asynchronous Flip-Flop Mode, Partial Chip Utilization — 0 Net Savings, etc.).
	• Multi-GAL Architecture & Pinout Map: Pin-by-pin net label tables for each GAL, explicitly highlighting inter-GAL bridge nets and propagation-delay warnings.
2. Logic Truth Table (<gal_name>_truth_table.csv)
	• State/truth table (0, 1, X, C, Z) for verification and test vectors.
3. CUPL Source File (<gal_name>.pld)
	• WinCUPL / galasm-compatible source file with device header, pin assignments, intermediate terms, and minimized equations.
4. JEDEC Fuse Map (<gal_name>.jed)
	• Standard JESD3-C fuse map compiled via galasm ready for hardware programming.

6. Recommended Tech Stack

• Language: Python 3.11+
• CLI Framework: typer or argparse
• KiCad 10 S-Expression Parser: kiutils / sexpdata
• Logic Synthesis & Minimization: pyeda / espresso
• Partitioning & Packing Solver: Google OR-Tools (CP-SAT)
• JEDEC Compiler Backend: galasm