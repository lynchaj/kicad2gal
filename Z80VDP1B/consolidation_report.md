# KiCad-to-GAL Consolidation Report — `Z80VDP1B`

## 1. Executive Summary
- **Eliminated Discrete ICs:** 0
- **Synthesized GAL Packages:** 1
- **Net IC Package Reduction:** -1 packages
- **Inter-GAL Bridge Nets:** None

## 2. Eliminated Components (Safe to Remove)
| Reference | Value | Voltage Domain | Absorbed Into |
| :--- | :--- | :--- | :--- |

## 3. Retained / Excluded Components
| Reference | Value | Status | Reason |
| :--- | :--- | :--- | :--- |
| `U10` | 74LS174 | `excluded_topology_async` | Unit 1: Clock net 'ACRWR#' driven by discrete logic (U6). |
| `U2` | 74LS245 | `excluded_device_rule` | Bidirectional data-bus transceiver cannot be safely absorbed into GAL OLMCs. |
| `U4` | 74LS688 | `excluded_partial_chip` | Retained: absorbing remaining gates yields 0 net package savings. |
| `U6` | 74LS02 | `excluded_partial_chip` | Retained: absorbing remaining gates yields 0 net package savings. |
| `U7` | 74LS32 | `excluded_partial_chip` | Retained: absorbing remaining gates yields 0 net package savings. |
| `U8` | 74LS06 | `excluded_partial_chip` | Retained physically (units [3] non-absorbable); units [1, 2, 4, 5, 6] absorbed into GAL (freed as spares). |

## 4. Synthesized GAL Pinouts & Net Labels

### GAL1 (`GAL16V8`, mode: `complex`)
| Pin | KiCad Net Label | Direction | Minimized Equation |
| :--- | :--- | :--- | :--- |
| 1 | `Net-(19000.000_6700.000)` | INPUT | — |
| 2 | `NC` | SPARE | — |
| 3 | `NC` | SPARE | — |
| 4 | `NC` | SPARE | — |
| 5 | `NC` | SPARE | — |
| 6 | `NC` | SPARE | — |
| 7 | `NC` | SPARE | — |
| 8 | `NC` | SPARE | — |
| 9 | `NC` | SPARE | — |
| 10 | `GND` | POWER_GND | — |
| 11 | `NC` | SPARE | — |
| 12 | `NC` | SPARE | — |
| 13 | `NC` | SPARE | — |
| 14 | `NC` | SPARE | — |
| 15 | `NC` | SPARE | — |
| 16 | `NC` | SPARE | — |
| 17 | `NC` | SPARE | — |
| 18 | `NC` | SPARE | — |
| 19 | `RESVDP#` | OUTPUT_COMB | `!Net-(19000.000_6700.000)` |
| 20 | `+5V` | POWER_VCC | — |
