# Evaluation Flow of Innovus for LRF

> **Notice:** The scripts in this repository were written and developed by XXXXX at XXXXX. However, the underlying Cadence Innovus commands and reports are copyrighted by Cadence. We thank Cadence for granting permission to share our research to help promote and foster the next generation of innovators.

Cadence Innovus signoff flow for evaluating OpenROAD LRF (Lagrangian Relaxation) gate sizing optimization results, aligned with the methodology used in [XXXXX].

## Overview

```
┌─────────────────────────┐    ┌────────────────────────────────────────┐
│ OpenROAD LRF Optimization│    │ Innovus Signoff (DPO-aligned)           │
│  ─────────────────────  │    │ ──────────────────────────────────────  │
│  load ICCAD DEF         │    │  setLibraryUnit -time 1ps -cap 1fF       │
│  estimate_parasitics    │    │  init_design (libs + LEFs + mmmc)        │
│  LRF resize/buffering   │ ── │  defIn -preserveShape <placed.def>       │
│  repair_timing          │    │  earlyGlobalRoute                        │
│  DPL + GRT              │    │  setExtractRCMode -engine postRoute      │
│  write DEF + verilog    │    │  extractRC                               │
└─────────────────────────┘    │  report_timing / report_power            │
                                │  report_constraint -all_violators        │
                                └────────────────────────────────────────┘
                                                  │
                                                  ▼
                                ┌────────────────────────────────────────┐
                                │ Metrics Extraction (parse_signoff.py)   │
                                │ ──────────────────────────────────────  │
                                │  WNS (ps), TNS (ns), Viol. endpoints     │
                                │  Internal / Switching / Leakage / Total  │
                                │  Max transition / cap / fanout violations│
                                │  Cell count, buffer count, stdcell area  │
                                │  → CSV                                   │
                                └────────────────────────────────────────┘
```

## Prerequisites

- **OpenROAD** built from source (LRF branch or develop). Used for optimization and cell area computation.
- **Cadence Innovus 21.1+**. Used for signoff timing and power analysis.
- **ASAP7 PDK**: standard cell libraries (`*.lib`), LEFs, and a QRC tech file.
- **ICCAD 2024 Gate Sizing Contest benchmarks** (or any design with `{design}.def`, `{design}.sdc`, `{design}.size`).
- Python 3.x for analysis scripts.

## Repository Layout

```
scripts/
├── innovus/
│   └── invs_dpo_aligned_signoff.tcl    Innovus signoff TCL script
├── openroad/
│   └── test_iccad_baseline.py          OpenROAD baseline (repair_design + repair_timing)
├── analysis/
│   ├── parse_signoff.py                Extract WNS/TNS/Power/ERC/Cells/Area to CSV
│   └── calc_cell_area.py               Standalone DEF cell area computation
└── run_DPO_baseline.sh                 Pipeline: OpenROAD + Innovus + summary
```

## Quick Start

### 1. Run OpenROAD baseline (repair_design + repair_timing → DPL → GRT)

```bash
LRF_OUTPUT_DIR=/path/to/output \
openroad -exit -python scripts/openroad/test_iccad_baseline.py \
  --design_name NV_NVDLA_partition_m \
  --write_spef \
  --thread_count 10
```

Outputs:
- `{design}_post_repair.def` / `.v` / `.size` — after repair_timing, before DPL/GRT
- `{design}_post_gr.def` / `.spef` / `_final.v` — after DPL + GRT (input to Innovus)

### 2. Run Innovus signoff

Set the required environment variables, then invoke Innovus:

```bash
DESIGN_NAME=NV_NVDLA_partition_m \
NETLIST=/path/to/output/NV_NVDLA_partition_m_final.v \
PLACED_DEF=/path/to/output/NV_NVDLA_partition_m_post_gr.def \
RESULT_DIR=/path/to/output/invs_results \
SDC_FILE=/path/to/ASAP7/design/NV_NVDLA_partition_m/NV_NVDLA_partition_m.sdc \
LIB_DIR=/path/to/ASAP7/lib \
LEF_DIR=/path/to/ASAP7/lef \
QRC_FILE=/path/to/ASAP7/qrc/qrcTechFile_typ03_scaled4xV06 \
innovus -no_gui -files scripts/innovus/invs_dpo_aligned_signoff.tcl
```

Outputs (in `RESULT_DIR`):
- `{design}_timing.rpt` — top-5 critical paths
- `{design}_all_slack.rpt` — full path summary (used for TNS)
- `{design}_power.rpt` — Internal / Switching / Leakage / Total
- `{design}_check_timing.rpt` — `check_timing -verbose` output
- `{design}_max_trans.rpt` / `_max_cap.rpt` / `_max_fanout.rpt` — ERC violations
- `{design}_metrics.csv` — per-design summary

### 3. Extract metrics across all designs

```bash
# Single experiment to stdout
python3 scripts/analysis/parse_signoff.py /path/to/output \
  --signoff-subdir invs_results

# Multiple experiments → combined CSV
python3 scripts/analysis/parse_signoff.py exp_v1 exp_v2 -o comparison.csv

# Include cell/buffer/area (requires OpenROAD in PATH)
openroad -exit -python scripts/analysis/parse_signoff.py exp_v1 \
  --def-suffix post_gr.def -o results.csv
```

## Innovus Signoff Details

The Innovus script ([invs_dpo_aligned_signoff.tcl](scripts/innovus/invs_dpo_aligned_signoff.tcl)) is configured to match DPO's evaluation methodology:

| Aspect | Setting | Reason |
|---|---|---|
| `setDesignMode -process` | `7` | ASAP7 7nm |
| `setLibraryUnit` | `-time 1ps -cap 1fF` | **Critical**: ASAP7 libs use 1ps/1fF; Innovus default is 1ns/1pF, causing 1000x mismatch |
| RC corner multipliers | All `1.0` (postRoute_clkcap=`0.0`) | Matches DPO's `mmmc.view` |
| `defIn -preserveShape` | enabled | Matches DPO `flow.tcl` |
| Routing | `earlyGlobalRoute` | Innovus's own EGR (not OpenROAD GRT) |
| Extraction | `setExtractRCMode -engine postRoute -effortLevel medium` | postRoute QRC after EGR |

### ERC Violation Reporting

In addition to timing and power, the script captures `report_constraint -all_violators` for:
- Max transition (slew) violations
- Max capacitance violations
- Max fanout violations (excludes top-level clock ports)

## Metrics CSV Schema

| Field | Unit | Source |
|---|---|---|
| `wns_ps` | ps | `report_timing` Slack Time |
| `tns_ns` | ns | sum of negative slacks in `report_timing -path_type summary` |
| `viol_eps` | count | violated endpoints in all_slack report |
| `total_mw` / `internal_mw` / `switching_mw` / `leakage_mw` | mW | `report_power` VDD row |
| `max_trans_viol` / `max_cap_viol` / `max_fanout_viol` | count | `report_constraint -all_violators` |
| `cells` / `buffers` / `stdcell_area_um2` | count / um² | DEF parsing via OpenROAD |

## Known Issues

1. **Top cell name mismatch**: ICCAD `hidden1` design has top module `hidden1` in the netlist but is sometimes referred to as `NV_NVDLA_partition_a` in our flow. Pass `DESIGN_NAME=hidden1` when reading its verilog to match the actual module name.
2. **ICCAD benchmark name mapping**: The ICCAD 2024 benchmark DEFs for `ariane136`, `mempool_tile_wrap`, and `aes_256` have gate counts that don't match DPO Table II — see project docs for cross-reference.
3. **Large designs** (e.g. partition_p with 80K cells, 17K-fanout clock) may crash Innovus during `extractRC` on memory-constrained machines. Use a host with ≥16GB RAM for postRoute extraction.

## References

- [XXXXX], "Differentiable Physical Optimization"
- ICCAD 2024 CAD Contest: [Scalable Logic Gate Sizing](https://github.com/NVlabs/CAD-Contest-2024-Gate-Sizing)
- ASAP7 PDK: https://github.com/The-OpenROAD-Project/asap7
- OpenROAD: https://github.com/The-OpenROAD-Project/OpenROAD
