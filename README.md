# kicad2gal — KiCad Glue-Logic to PLD Consolidator

[![CI](https://github.com/lynchaj/kicad2gal/actions/workflows/ci.yml/badge.svg)](https://github.com/lynchaj/kicad2gal/actions/workflows/ci.yml)

**Status:** Functional Alpha — **Ready for Limited Alpha Testing!** See **[ALPHA_TESTER_GUIDE.md](ALPHA_TESTER_GUIDE.md)** for setup, batch scanning, and reporting instructions.

`kicad2gal` is a command-line EDA utility for retrocomputing, S-100, RC2014, and homebrew CPU builders. It reads hierarchical **KiCad schematics** across versions **v4 through v10**, finds discrete **74xx and CD4xxx** glue-logic chips, checks electrical and timing safety rules, and compiles minimized logic into programmable devices (**GAL16V8**, **GAL20V8**, **GAL22V10**, classic bipolar **PALs**, or **PROM/EPROM** lookup tables).

---

## Safety & Read-Only Guarantee

* **Your KiCad files are strictly read-only:** `kicad2gal` never edits, renames, or overwrites your `.kicad_sch`, `.sch`, `-cache.lib`, `.kicad_pro`, or PCB files.
* **No disk writes without `-o`:** Running `kicad2gal analyze` or `kicad2gal build` without `-o / --output-dir` prints everything to `stdout` without creating any files or directories.

## Why Use `kicad2gal`?

Homebrew computer boards often accumulate a "sea of 74LS/74HCT" glue logic—address decoders (`74LS138`/`139`), gating (`74LS00`/`08`/`32`), inverters (`74LS04`/`14`), multiplexers (`74LS151`/`153`/`157`), and latches (`74LS74`/`273`). `kicad2gal` automates the tedious, error-prone job of consolidating that logic:

1. **Multi-Generation KiCad Support (v4–v10):** Reads both modern S-expression schematics (`.kicad_sch` from KiCad 6, 7, 8, 9, and 10) and legacy EESchema text schematics (`.sch` + `-cache.lib` from KiCad 4 and 5).
2. **Per-Unit Absorption:** Absorbs clean gates on partially constrained chips (for example, pulling two spare inverters from a `74HCT14` into a GAL while leaving Schmitt-trigger RC/bus units on the physical IC) and only marks a package for BOM removal when 100% of its active units are absorbed or spare.
3. **Hardware-Idiom & Passive Folding:** Automatically simplifies real-world retrocomputing circuit patterns:
   - **Constant & Pull Strapping:** Folds direct `VCC`/`GND` ties, pull-up-only (`1`) and pull-down-only (`0`) undriven pins, `0`-ohm jumpers, and series damping resistors (`<= 330R`).
   - **Wired & Diode Logic:** Collapses passive **diode-OR** (cathodes + pulldown), **diode-AND** (anodes + pull-up), and multi-driver internal **open-collector wired-AND** buses (`74LS05`/`06`/`01`/`03`/`38` + pull-up) into single SOP equations.
   - **Point-to-Point Inverters:** Folds internal 5V open-collector gates and single-transistor NPN BJT (`2N3904`) inverters while preserving shared external bus drivers (`~INT`, `~BUSREQ`).
4. **Synchronous Counters & Registered State Machines:** Synthesizes next-state registered equations (`Q0.R`–`Q3.R`), combinational ripple-carry (`RCO`), feedback loops, and `GAL22V10` global asynchronous reset (`AR`) for synchronous `74LS74`/`174`/`175`/`273`/`374` registers and `74LS161`/`163` 4-bit counters.
5. **Electrical & Timing Guardrails:** Excludes bidirectional bus transceivers (`74LS245`), transparent latches (`74LS373`), ripple-clocked flip-flops, and unsafe `5V -> 3.3V` outputs.

---

## Installation (Linux / macOS / WSL)

### 1. Install `kicad2gal`
```bash
git clone https://github.com
cd kicad2gal
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Install `galasm` (for `.jed` Fuse-Map Compilation)
`kicad2gal` calls `galasm` automatically during `build` if it is on your `PATH`:
```bash
git clone https://github.com/daveho/galasm.git /tmp/galasm
make -C /tmp/galasm/src
sudo cp /tmp/galasm/src/galasm /usr/local/bin/
```

---

## Quick-Start CLI Commands

```bash
# 1. List supported PLD targets and 35+ 74xx/CD4xxx logic families
kicad2gal list-devices

# 2. Audit a KiCad 6-10 schematic (.kicad_sch) or KiCad 4-5 schematic (.sch)
kicad2gal analyze path/to/board.kicad_sch

# 3. Generate report, truth-table CSVs, .pld files, and compiled .jed fuse maps
kicad2gal build path/to/board.kicad_sch -o ./gal_consolidation

# 4. Optional: Also generate a PROM/EPROM lookup-table (.bin/.hex) or portable Verilog (.v)
kicad2gal build path/to/board.kicad_sch -o ./gal_consolidation --eprom 27C64 --emit-verilog
# 5. Target specific Tier-1 PLDs (GAL20V8, PAL16L8, or 'all')
kicad2gal build path/to/board.kicad_sch --device GAL20V8 --device PAL16L8
```

---

## Supported Devices & "Realm of the Possible"

Hobbyists work with many different programmable parts depending on what is in their parts bin or required for period-authentic restorations. `kicad2gal` organizes device support into **three clear tiers** with zero proprietary Windows dependencies:

### Tier 1 — Native Open-Source SPLDs (Full `.pld` + `.jed` Output)
Compiled directly to programmer-ready `.jed` fuse maps via `galasm`:
- **CMOS GALs (Recommended):** `GAL16V8` (`ATF16V8B/C`), `GAL20V8` (`ATF20V8B`), and `GAL22V10` (`ATF22V10B/C`).
- **Classic Bipolar PALs:** `PAL16L8`, `PAL16R4`, `PAL16R6`, `PAL16R8`, `PAL20L8`, `PAL20R4`, `PAL20R6`, and `PAL20R8` (modeled with exact registered vs. combinational pin-bank rules; binary-compatible with `GAL16V8`/`GAL20V8` sockets).

### Tier 2 — Parallel PROMs & EPROMs as Lookup Tables (`.bin` + `.hex` Output)
Using `--eprom <PART>`, `kicad2gal` writes raw binary (`.bin`) and Intel HEX (`.hex`) lookup tables directly from the synthesized truth table—no external fitter required:
- **Bipolar PROMs:** `74S288` / `82S123` (32×8, 5 inputs), `82S129` (256×4, 8 inputs), `74S472` (512×8, 9 inputs).
- **UV EPROMs & Parallel EEPROMs:** `2716` (2K×8), `2732` (4K×8), `27C64` / `28C64` (8K×8, 13 inputs), `27C256` / `28C256` (32K×8, 15 inputs).
- **Pseudo-GAL Registered Mode:** Sequential state machines can be built with a PROM/EPROM by routing registered data outputs through an external `74LS273` or `74LS374` edge-triggered latch clocked by `CLK` and feeding those latched bits back into upper EPROM address pins.
- **Speed & Glitch Caution:** Unlike an AND-OR product-term array in a GAL, changing multiple address inputs simultaneously on a PROM/EPROM can cause brief output decode glitches during address settling (`t_ACC` is ~25–45 ns on bipolar PROMs, ~70–150 ns on modern CMOS EEPROMs/Flash, and 200–450 ns on vintage NMOS UV EPROMs). Use PROM/EPROM lookup tables for slow address decoding gated by `~MREQ` / `~IORQ`, not edge-sensitive clocks.

### Tier 3 — Mid-Density CPLDs (Portable Verilog `.v` Hand-Off Only)
Complex CPLDs such as **Microchip `ATF1502AS`/`1504AS`/`1508AS`**, **Altera `MAX7000S` (`EPM7032S`/`EPM7064S`)**, and **Xilinx `XC9500`/`XC9500XL`** require closed-source, vendor-specific fitters (`fit150x.exe`, Quartus II, or ISE). `kicad2gal` intentionally avoids Wine and proprietary IP entanglements: passing `--emit-verilog` generates clean, synthesis-ready **Verilog (`<gal>.v`)** modules so operators who wish to target those CPLDs can hand the `.v` file over to their own toolchain.

---

## Configuration & Pin Locking (`kicad2gal.yaml`)

Run `kicad2gal init` (or copy `kicad2gal.example.yaml`) to customize solver weights, component overrides, voltage tolerance, and physical pin assignments:

```yaml
voltage_domains:
  allow_3v3_to_5v_gal_input: true
  5v_tolerant_components: ["U9"]
  5v_tolerant_nets: ["SD_MISO"]

components:
  exclude_refs: ["U3"]       # Force keep an IC physical
  force_include_refs:     # Override conditional exclusion rules
  ignore_unused_units:
    U14:                  # Treat unit 4 as spare

solver:
  allowed_devices: ["GAL16V8", "GAL20V8", "GAL22V10"]
  reserve_spare_inputs: 1
  reserve_spare_olmcs: 1
  weights:
    eliminated_ic_reward: 100
    gal16v8_cost: 35
    gal22v10_cost: 45
    inter_gal_bridge_cost: 5

pin_locking:
  GAL1:
    1: "CLK"
    18: "~{CS_CFG}"
    19: "~{CS_ROM}"
```

---

## Generated Output Files & Programming

Running `kicad2gal build <schematic> -o ./gal_consolidation` produces:

1. **`consolidation_report.md`** — Package-reduction summary, **Eliminated Components** (safe to remove from BOM/PCB), **Retained / Excluded Components** (including partially absorbed ICs with newly freed spare gates), and pinout tables for every synthesized PLD.
2. **`<GAL>.pld`** — `GALasm`-compatible source file (`<= 8`-character pin identifiers + full KiCad net cross-reference table in the `DESCRIPTION` footer).
3. **`<GAL>.jed`** — Standard JEDEC fuse map with embedded **JESD3-C `*QV` / `*V` test vectors** (combinational truth-table vectors plus multi-cycle sequential vectors with asynchronous reset and clock stepping) and verified ETX transmission checksums, ready to burn with `minipro` or XGecu software:
   ```bash
   minipro -p ATF16V8B -w ./gal_consolidation/GAL1.jed
   minipro -p ATF22V10C -w ./gal_consolidation/GAL2.jed
   ```
4. **`<GAL>_truth_table.csv`** — Complete input-to-output truth table for test vectors and logic-analyzer verification.

---

## Running the Test Suite
```bash
pytest -v
```
