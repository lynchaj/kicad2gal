kicad2gal/
├── README.md
├── SPECIFICATION.md
├── LICENSE                        # MIT or GPL-3.0
├── pyproject.toml                 # Dependencies & CLI entrypoint (`kicad2gal`)
├── kicad2gal.example.yaml         # Sample user configuration & voltage overrides
├── devices/
│   ├── plds/
│   │   ├── gal16v8.yaml
│   │   └── gal22v10.yaml
│   └── logic/
│       ├── 74xx_gates.yaml        # 00, 02, 04, 08, 10, 11, 20, 21, 27, 30, 32, 86
│       ├── 74xx_decoders_mux.yaml # 138, 139, 151, 153, 154, 157, 688
│       ├── 74xx_sequential.yaml   # 74, 161, 163, 174, 175, 273, 374
│       └── 74xx_exclusions.yaml   # 05, 06, 07, 14, 123, 245, 373
├── src/
│   └── kicad2gal/
│       ├── __init__.py
│       ├── parser/                # KiCad 10 S-expression & netlist extraction
│       ├── rules/                 # Voltage domain & electrical/async exclusion checks
│       ├── synthesis/             # Logic graph extraction & SOP minimization
│       ├── solver/                # Multi-GAL CP-SAT partitioning & pin assignment
│       └── exporters/             # Markdown report, CSV truth table, CUPL, JEDEC
├── examples/                      # Sample KiCad 10 schematics & expected outputs
└── tests/                         # Unit tests for parser, rules, and solver
