"""
calc_cell_area.py — Compute total cell area from a DEF using ASAP7 LEFs.
Usage: openroad -exit -python calc_cell_area.py <def_file> [<def_file>...]
"""
from openroad import Tech, Design
from pathlib import Path
import os, sys

# ICCAD 2024 Gate Sizing Contest benchmark root. Set via ICCAD_BENCH env var.
ICCAD_BASE = Path(os.environ.get("ICCAD_BENCH", "/path/to/2024_ICCAD_Contest_Gate_Sizing_Benchmark"))
LEF_DIR = ICCAD_BASE / "platform/ASAP7/lef"


def load_tech():
    tech = Tech()
    for techLefFile in LEF_DIR.glob("*tech*.lef"):
        tech.readLef(techLefFile.as_posix())
    for lefFile in LEF_DIR.glob("*.lef"):
        tech.readLef(lefFile.as_posix())
    return tech


def calc_area(def_path):
    tech = load_tech()
    design = Design(tech)
    design.readDef(def_path)
    block = design.getBlock()
    units = block.getDefUnits()  # DBU per micron

    total_area_dbu = 0  # in DBU^2
    cell_count = 0
    buffer_count = 0
    macro_area_dbu = 0
    for inst in block.getInsts():
        master = inst.getMaster()
        # Master width/height are in DBU
        w = master.getWidth()
        h = master.getHeight()
        area = w * h
        if master.isBlock():
            macro_area_dbu += area
        else:
            total_area_dbu += area
            cell_count += 1
            mname = master.getName()
            if "BUF" in mname or "INV" in mname:
                buffer_count += 1

    # Convert DBU^2 → um^2: divide by units^2
    total_area_um2 = total_area_dbu / (units * units)
    macro_area_um2 = macro_area_dbu / (units * units)
    return cell_count, buffer_count, total_area_um2, macro_area_um2


def main():
    if len(sys.argv) < 2:
        print("Usage: openroad -exit -python calc_cell_area.py <def_file>...")
        sys.exit(1)

    print("\n%-60s %10s %10s %14s %14s" % (
        "DEF", "Cells", "Buffers", "StdCellArea(um2)", "MacroArea(um2)"))
    print("-" * 115)
    for def_path in sys.argv[1:]:
        try:
            cells, bufs, area, macro = calc_area(def_path)
            name = Path(def_path).name
            print("%-60s %10d %10d %14.1f %14.1f" % (name, cells, bufs, area, macro))
        except Exception as e:
            print("ERROR on %s: %s" % (def_path, e))


if __name__ == "__main__":
    main()
