#!/usr/bin/env python3
"""
parse_signoff.py — Parse Innovus signoff reports and compute cell area.

Parses per-design reports from a signoff directory:
  {design}_timing.rpt        → WNS
  {design}_all_slack.rpt     → TNS, violated endpoints
  {design}_power.rpt         → internal / switching / leakage / total power
  {design}_max_trans.rpt     → max transition violation count
  {design}_max_cap.rpt       → max capacitance violation count
  {design}_max_fanout.rpt    → max fanout violation count (minus clock nets)

Also computes cell count / buffer count / stdcell area from a DEF file
(requires OpenROAD in path; falls back to DEF-only parsing if unavailable).

Usage:
  # Parse a single experiment's signoff directory
  python3 parse_signoff.py <exp_dir> [--signoff-subdir invs_dpo_aligned]

  # Multiple experiments → combined CSV
  python3 parse_signoff.py <exp_a> <exp_b> -o results.csv

  # Include cell area from DEFs
  python3 parse_signoff.py <exp_dir> --def-suffix post_gr.def
"""
import argparse
import csv
import os
import re
import sys
from pathlib import Path


# ─── Innovus report parsers ───────────────────────────────────────────────────

def parse_timing_rpt(path):
    """Parse {design}_timing.rpt → WNS (ps)."""
    if not os.path.exists(path):
        return None
    with open(path) as f:
        content = f.read()
    m = re.search(r"Slack Time\s+(-?[\d.]+)", content)
    return float(m.group(1)) if m else None


def parse_all_slack_rpt(path):
    """Parse {design}_all_slack.rpt → (TNS_ps, violated_endpoint_count)."""
    if not os.path.exists(path):
        return None, None
    tns = 0.0
    count = 0
    with open(path) as f:
        for line in f:
            if "VIOLATED" not in line:
                continue
            # Extract the first negative float field between | separators
            for field in line.split("|"):
                field = field.strip()
                if re.match(r"^-\d+\.\d+$", field):
                    tns += float(field)
                    count += 1
                    break
    return tns, count


def parse_power_rpt(path):
    """Parse {design}_power.rpt → dict {internal, switching, leakage, total} in mW."""
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        content = f.read()
    # Match VDD summary row: "VDD  voltage internal switching leakage total percentage"
    m = re.search(
        r"VDD\s+[\d.]+\s+([\d.]+)\s+([\d.]+)\s+([\d.e+-]+)\s+([\d.]+)",
        content,
    )
    if not m:
        return {}
    return {
        "internal_mw": float(m.group(1)),
        "switching_mw": float(m.group(2)),
        "leakage_mw": float(m.group(3)),
        "total_mw": float(m.group(4)),
    }


def count_erc_violations(path, exclude_clock=True):
    """
    Count violation rows in a report_constraint output.
    A violation row looks like: "     | <pin>  | <req>  | <actual>  | -<slack>  | setup |"
    When exclude_clock is True, skip clock top-level ports (pin name without '/',
    e.g. "nvdla_core_clk", "clk") since clocks legitimately have huge fanout.
    """
    if not os.path.exists(path):
        return 0
    count = 0
    with open(path) as f:
        for line in f:
            if not re.match(r"^\s+\| .* -\d+\.\d+ ", line):
                continue
            if exclude_clock:
                # First column is the pin name; skip pure top-level clock ports
                fields = [x.strip() for x in line.split("|")]
                if len(fields) >= 2:
                    pin = fields[1]
                    if "/" not in pin and re.search(r"(clk|clock)", pin, re.I):
                        continue
            count += 1
    return count


# ─── Cell area via OpenROAD (optional) ────────────────────────────────────────

def calc_cell_area(def_path, tech_cache=[None]):
    """Compute (cells, buffers, stdcell_area_um2) for a DEF."""
    try:
        from openroad import Tech, Design
    except ImportError:
        return None, None, None

    ICCAD_BASE = Path(os.environ.get("ICCAD_BENCH", "/path/to/2024_ICCAD_Contest_Gate_Sizing_Benchmark"))
    LEF_DIR = ICCAD_BASE / "platform/ASAP7/lef"

    tech = Tech()
    for lef in LEF_DIR.glob("*tech*.lef"):
        tech.readLef(lef.as_posix())
    for lef in LEF_DIR.glob("*.lef"):
        tech.readLef(lef.as_posix())
    design = Design(tech)
    design.readDef(def_path)
    block = design.getBlock()
    units = block.getDefUnits()

    total_dbu = 0
    cells = 0
    bufs = 0
    for inst in block.getInsts():
        master = inst.getMaster()
        if master.isBlock():
            continue
        total_dbu += master.getWidth() * master.getHeight()
        cells += 1
        mname = master.getName()
        if "BUF" in mname or "INV" in mname:
            bufs += 1
    area = total_dbu / (units * units)
    return cells, bufs, area


# ─── Main parsing logic ───────────────────────────────────────────────────────

FIELDS = [
    "experiment",
    "design",
    "wns_ps",
    "tns_ns",
    "viol_eps",
    "total_mw",
    "internal_mw",
    "switching_mw",
    "leakage_mw",
    "max_trans_viol",
    "max_cap_viol",
    "max_fanout_viol",
    "cells",
    "buffers",
    "stdcell_area_um2",
]


def parse_design(exp_dir, design, signoff_subdir, def_suffix=None, compute_area=False):
    sdir = Path(exp_dir) / signoff_subdir
    row = {"experiment": Path(exp_dir).name, "design": design}

    wns = parse_timing_rpt(sdir / f"{design}_timing.rpt")
    tns_ps, viol = parse_all_slack_rpt(sdir / f"{design}_all_slack.rpt")
    power = parse_power_rpt(sdir / f"{design}_power.rpt")

    row["wns_ps"] = wns
    row["tns_ns"] = tns_ps / 1000 if tns_ps is not None else None
    row["viol_eps"] = viol
    row.update(power)

    row["max_trans_viol"] = count_erc_violations(sdir / f"{design}_max_trans.rpt")
    row["max_cap_viol"] = count_erc_violations(sdir / f"{design}_max_cap.rpt")
    row["max_fanout_viol"] = count_erc_violations(sdir / f"{design}_max_fanout.rpt")

    if compute_area and def_suffix:
        def_path = Path(exp_dir) / f"{design}_{def_suffix}"
        if def_path.exists():
            cells, bufs, area = calc_cell_area(def_path.as_posix())
            row["cells"] = cells
            row["buffers"] = bufs
            row["stdcell_area_um2"] = area
    return row


def discover_designs(exp_dir, signoff_subdir):
    """Find all designs that have a timing.rpt in the signoff dir."""
    sdir = Path(exp_dir) / signoff_subdir
    if not sdir.exists():
        return []
    designs = []
    for p in sorted(sdir.glob("*_timing.rpt")):
        # Exclude *_check_timing.rpt (from check_timing command)
        if p.name.endswith("_check_timing.rpt"):
            continue
        name = p.stem[:-len("_timing")]
        designs.append(name)
    return designs


def main():
    ap = argparse.ArgumentParser(description="Parse Innovus signoff reports")
    ap.add_argument("exp_dirs", nargs="+", help="Experiment directories")
    ap.add_argument("--signoff-subdir", default="invs_dpo_aligned",
                    help="Sub-directory holding Innovus reports (default: invs_dpo_aligned)")
    ap.add_argument("--def-suffix", default="post_gr.def",
                    help="DEF suffix for cell-area computation (default: post_gr.def)")
    ap.add_argument("--no-area", action="store_true",
                    help="Skip cell-area computation (faster, no OpenROAD required)")
    ap.add_argument("-o", "--output", help="Write CSV to this file instead of stdout")
    args = ap.parse_args()

    all_rows = []
    for exp in args.exp_dirs:
        designs = discover_designs(exp, args.signoff_subdir)
        if not designs:
            print(f"[warn] no signoff reports found in {exp}/{args.signoff_subdir}",
                  file=sys.stderr)
            continue
        for d in designs:
            row = parse_design(
                exp, d, args.signoff_subdir,
                def_suffix=args.def_suffix,
                compute_area=not args.no_area,
            )
            all_rows.append(row)

    if args.output:
        with open(args.output, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
            writer.writeheader()
            for row in all_rows:
                writer.writerow(row)
        print(f"Wrote {len(all_rows)} rows to {args.output}")
    else:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in all_rows:
            writer.writerow(row)


if __name__ == "__main__":
    main()
