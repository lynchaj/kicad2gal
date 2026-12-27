KiCad-to-GAL Logic Consolidator (kicad2gal)


1. Overview

kicad2gal is a command-line EDA utility that analyzes a KiCad 10 schematic (.kicad_sch), identifies discrete glue logic (74xx TTL and CD4xxx CMOS families), and synthesizes an optimized consolidation plan using GAL16V8 and GAL22V10 Programmable Logic Devices (PLDs).
The primary objective is to minimize total physical IC package count by aggregating discrete logic across a heterogeneous mix of GAL16V8 and GAL22V10 devices while strictly respecting electrical, timing, asynchronous, and PLD architectural constraints.

2. Core Objectives & Rules

1. Package-Count Minimization: Optimize for the elimination of complete physical IC packages rather than individual gates.
2. Whole-Chip Elimination Rule: A source IC may only be marked for elimination if 100% of its functional units are either absorbed into one or more GALs or are genuinely unused in the schematic. Partial chip absorption is rejected.
3. Strict Electrical & Asynchronous Safety: Automatically detect and exclude ICs performing electrical interface functions (open-collector, level-shifting, high-current drive) or asynchronous sequential behaviors that GAL macrocells cannot safely replicate.
4. Multi-GAL Logic Aggregation: Allow large, interconnected logic networks (combinational and synchronous sequential) to be partitioned and spanned across multiple GALs (e.g., 2 × GAL22V10 + 1 × GAL16V8) via synthesized inter-GAL bridge nets.
5. Full GAL Feature Exploitation: Dynamically assign bidirectional I/O (OLMC) pins as inputs, combinational outputs, or registered outputs, and utilize dedicated clock inputs, /OE pins, and GAL22V10 global Asynchronous Reset (AR) / Synchronous Preset (SP) terms.

3. System Architecture & Pipeline


Stage 1: Schematic Ingestion & Netlist Extraction

• Parse KiCad 10 .kicad_sch files (including hierarchical sub-sheets).
• Resolve connectivity across wires, junctions, global labels, local labels, and power rails (VCC, GND, +5V, +3V3, etc.).
• Group multi-unit symbols (e.g., U4A–U4D of a 74LS00) under their physical reference designator (U4) and identify any unused units.

Stage 2: Logic Library & Exclusion Filtering

Match component Value and Lib_ID against a Standard Logic Cell Library and run a two-tier exclusion pass:
• Tier A — Device-Level Electrical Exclusions:
	• Open-collector / open-drain buffers & gates (74LS05, 74LS06, 74LS07, 74LS01, 74LS03, 74LS38).
	• High-current bidirectional bus transceivers (74LS245, 74HCT245) and Schmitt-trigger devices (74LS14, 74LS132) wired to RC timing networks or external connectors.
	• Cross-voltage domain components (e.g., 74HCT541 powered by 3.3V interfacing with 5V nets).
• Tier B — Topological / Asynchronous Exclusions:
	• Flip-flops (74LS74, 74LS112, 74LS174, 74LS273) operating in true asynchronous mode (e.g., ripple counters where output Q drives the next CLK, gated/data-derived clocks, or independent per-flip-flop PRE/CLR lines that violate GAL global AR/SP limits).
	• Combinational feedback loops (e.g., cross-coupled NAND/NOR SR latches or ring oscillators).

Stage 3: Logic Graph Aggregation & Boolean Synthesis

• Merge all remaining candidate logic gates, decoders, multiplexers, and synchronous flip-flops into unified Connected Logic Graphs.
• Collapse multi-level combinational logic into flat Sum-of-Products (SOP) equations and minimize product terms (Quine-McCluskey / Espresso heuristic).
• Cluster synchronous flip-flops by shared Clock and Reset/Preset domains.

Stage 4: Multi-GAL Partitioning & Heterogeneous Packing (Solver)

• Use a constrained optimization solver (Google OR-Tools CP-SAT) to pack logic graphs into the minimum number of GAL16V8 and GAL22V10 chips.
• Multi-GAL Spanning (Min-Cut Decomposition):
	• When a unified logic graph exceeds a single GAL's pin budget or product-term capacity, partition the graph across multiple GALs.
	• Minimize cut-set edges (inter-GAL bridge signals) so pin overhead stays as low as possible.
	• Track cascading combinational depth across GAL boundaries and flag paths exceeding 2 GAL propagation delays (\(2 \times t_{PD}\)).
• Hard Architectural Constraints per GAL:
	• GAL16V8: Max 18 logic pins (up to 16 inputs, up to 8 OLMCs), 1 global clock (Pin 1), 1 global /OE (Pin 11) in Registered mode, max 7–8 product terms per output.
	• GAL22V10: Max 22 logic pins (up to 22 inputs, up to 10 OLMCs), 1 global clock (Pin 1), variable product terms per output (8 to 16 depending on pin), 1 global AR product term, 1 global SP product term.
• Objective Function:
\(\text{Maximize\ }(\text{Eliminated\ Source\ ICs})-w_{1}(\text{GAL16V8\ Count})-w_{2}(\text{GAL22V10\ Count})-w_{3}(\text{Inter-GAL\ Cut\ Nets})\)

Stage 5: Pin Assignment & Output Generation

• Map outputs to physical OLMC pins based on required product-term counts (matching wide equations to the center pins of a GAL22V10 that support 14–16 product terms).
• Assign descriptive net labels to every GAL pin, naming internal bridge nets clearly (e.g., GAL1_TO_GAL2_ADDR_DEC).

4. Input & Output Artifacts


Input

• <project>.kicad_sch (KiCad 10 root schematic file)
• Optional kicad2gal.yaml configuration file (to force-exclude specific reference designators, set max cascading GAL delay, or weight GAL16V8 vs. GAL22V10 preference).

Outputs

1. Consolidation Report (consolidation_report.md)
	• Executive Summary: Before/after physical IC count, net package reduction, and GAL utilization breakdown (e.g., Eliminated 9 ICs; Added 2 × GAL22V10 + 1 × GAL16V8; Net reduction: 6 ICs).
	• Eliminated Components Table: Reference designators (U2, U4, U6...) confirmed 100% absorbed or unused.
	• Retained / Excluded Components Table: Reference designators kept, categorized by reason (Open-Collector Driver, Asynchronous Flip-Flop Mode, Partial Chip Utilization — 0 Net Savings, etc.).
	• Multi-GAL Architecture & Pinout Map: Pin-by-pin net label tables for each GAL, explicitly highlighting inter-GAL bridge nets and propagation-delay warnings.
2. Logic Truth Table (<gal_name>_truth_table.csv)
	• Exhaustive or compressed input-to-output state table (0, 1, X, C, Z) for verification and simulation.
3. CUPL Source File (<gal_name>.pld)
	• Clean, commented WinCUPL / GALasm-compatible source file with pin assignments, intermediate logic terms, and minimized equations.
4. JEDEC Fuse Map (<gal_name>.jed)
	• Standard JESD3-C fuse map compiled via galasm ready for hardware programming.

5. Recommended Tech Stack

• Language: Python 3.11+
• KiCad 10 S-Expression Parser: kiutils / sexpdata
• Logic Synthesis & Minimization: pyeda / espresso
• Partitioning & Packing Solver: Google OR-Tools (CP-SAT)
• JEDEC Compiler Backend: galasm