"""
test_iccad_baseline.py — OpenROAD baseline flow for ICCAD 2024 benchmarks.

Reproduces the "OpenROAD Buffering + Sizing" baseline from DPO (ICCAD 2025).
Flow:
  1. Load design (post-placement DEF from ICCAD benchmark)
  2. Estimate parasitics (placement-based)
  3. repair_design (buffer insertion for max slew/cap/fanout)
  4. repair_timing (gate sizing + buffer insertion for setup timing)
  5. DPL (legalization) + GRT (M1-M7)
  6. Export DEF + SPEF for Innovus signoff
"""
from openroad import Tech, Design, Timing
import odb
import openroad as ord
from pathlib import Path
import os, argparse, sys, time

# Path to your utils.py (providing get_score helper). Set via LRF_UTILS_PATH env var.
_utils_path = os.environ.get("LRF_UTILS_PATH")
if _utils_path:
    sys.path.insert(0, _utils_path)
from utils import get_score

# ICCAD 2024 Gate Sizing Contest benchmark root. Set via ICCAD_BENCH env var.
ICCAD_BASE = Path(os.environ.get("ICCAD_BENCH", "/path/to/2024_ICCAD_Contest_Gate_Sizing_Benchmark"))


def iccad_score(design, design_name):
    """Compute ICCAD official score: leakage_diff + 10*|TNS| + 20*slew + 20*cap"""
    timing = Timing(design)
    corner = timing.getCorners()[0]
    db = ord.get_db()

    tmp_file = "/tmp/%s_iccad_eval.txt" % design_name
    design.evalTclString("report_tns > %s" % tmp_file)
    with open(tmp_file) as f:
        for line in f:
            tns = float(line.split()[-1]) / 1000
    os.remove(tmp_file)

    design.evalTclString("report_wns > %s" % tmp_file)
    with open(tmp_file) as f:
        for line in f:
            wns = float(line.split()[-1]) / 1000
    os.remove(tmp_file)

    slew, cap = 0.0, 0.0
    import re
    for pin_ in design.getBlock().getITerms():
        net = pin_.getNet()
        if net is None:
            continue
        if net.getSigType() in ('POWER', 'GROUND', 'CLOCK'):
            continue
        name = pin_.getName()
        if re.match(r".*/SETN$", name) or re.match(r".*/RESETN$", name):
            continue
        library_pin = None
        for mt in pin_.getInst().getMaster().getMTerms():
            if (pin_.getInst().getName() + "/" + mt.getName()) == name:
                library_pin = mt
                break
        if library_pin is None:
            continue
        if timing.getMaxSlewLimit(library_pin) < timing.getPinSlew(pin_):
            slew += abs(timing.getMaxSlewLimit(library_pin) - timing.getPinSlew(pin_)) * 1e9
        if pin_.isOutputSignal():
            if timing.getMaxCapLimit(library_pin) < timing.getNetCap(net, corner, timing.Max):
                cap += abs(timing.getMaxCapLimit(library_pin) - timing.getNetCap(net, corner, timing.Max)) * 1e15

    leakage = 0.0
    swapped = {}
    for inst in design.getBlock().getInsts():
        leakage += timing.staticPower(inst, corner)
        if not inst.getMaster().isBlock() and design.isSequential(inst.getMaster()):
            swapped[inst.getName()] = inst.getMaster().getName()
    leakage *= 1e6

    size_file = ICCAD_BASE / "design" / design_name / ("%s.size" % design_name)
    original_types = {}
    if size_file.exists():
        with open(size_file) as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) == 2:
                    original_types[parts[0]] = parts[1]

    leakage_before = 0.0
    for inst_name, cur_master in swapped.items():
        orig = original_types.get(inst_name)
        if orig and orig != cur_master:
            inst = design.getBlock().findInst(inst_name)
            if inst:
                inst.swapMaster(db.findMaster(orig))
    for inst in design.getBlock().getInsts():
        leakage_before += timing.staticPower(inst, corner)
    leakage_before *= 1e6
    for inst_name, cur_master in swapped.items():
        inst = design.getBlock().findInst(inst_name)
        if inst and inst.getMaster().getName() != cur_master:
            inst.swapMaster(db.findMaster(cur_master))

    leakage_diff = leakage - leakage_before
    tnsPenalty = 0 if tns >= 0.0 else 10
    slewPenalty = 0 if slew == 0.0 else 20
    capPenalty = 0 if cap == 0.0 else 20
    score = leakage_diff + tnsPenalty * abs(tns) + slewPenalty * slew + capPenalty * cap

    print("===================================================")
    print("[ICCAD Official Score]")
    print("WNS: %f ps" % (wns * 1000))
    print("TNS: %f ns" % tns)
    if slewPenalty:
        print("Total slew violation: %f ns" % slew)
    else:
        print("No slew violation")
    if capPenalty:
        print("Total cap violation: %f fF" % cap)
    else:
        print("No cap violation")
    print("Leakage diff: %f uW" % leakage_diff)
    print("Score: %f (= %.2f + %d*%.2f + %d*%.2f + %d*%.2f)" % (
        score, leakage_diff, tnsPenalty, abs(tns), slewPenalty, slew, capPenalty, cap))
    print("===================================================")
    sys.stdout.flush()
    return score


def load_design(design_name):
    tech = Tech()
    libDir = ICCAD_BASE / "platform/ASAP7/lib/"
    lefDir = ICCAD_BASE / "platform/ASAP7/lef/"
    rcFile = ICCAD_BASE / "platform/ASAP7/setRC.tcl"
    designDir = ICCAD_BASE / "design" / design_name

    for libFile in libDir.glob("*.lib"):
        tech.readLiberty(libFile.as_posix())
    for techLefFile in lefDir.glob("*tech*.lef"):
        tech.readLef(techLefFile.as_posix())
    for lefFile in lefDir.glob("*.lef"):
        tech.readLef(lefFile.as_posix())

    design = Design(tech)
    defFile = "%s/%s.def" % (designDir.as_posix(), design_name)
    design.readDef(defFile)

    sdcFile = "%s/%s.sdc" % (designDir.as_posix(), design_name)
    design.evalTclString("read_sdc %s" % sdcFile)
    design.evalTclString("source %s" % rcFile.as_posix())

    block = design.getBlock()
    for net_name, sig_type in [("VDD", "POWER"), ("VSS", "GROUND")]:
        net = block.findNet(net_name)
        if net is None:
            net = odb.dbNet_create(block, net_name)
        net.setSpecial()
        net.setSigType(sig_type)
    block.addGlobalConnect(None, ".*", "VDD", block.findNet("VDD"), True)
    block.addGlobalConnect(None, ".*", "VSS", block.findNet("VSS"), True)
    block.globalConnect(False, True)

    return tech, design


def main():
    parser = argparse.ArgumentParser(description="ICCAD 2024 — OpenROAD Baseline (repair_design + repair_timing)")
    parser.add_argument("--design_name", type=str, required=True)
    parser.add_argument("--thread_count", type=int, default=10)
    parser.add_argument("--write_spef", action="store_true", help="Write SPEF after GRT for Innovus signoff")
    args = parser.parse_args()

    start_time = time.time()
    out_dir = os.environ.get("LRF_OUTPUT_DIR", ".")

    # Step 1: Load design
    tech, design = load_design(args.design_name)
    timing = Timing(design)
    timing.makeEquivCells()

    # Step 2: Estimate parasitics
    design.evalTclString("estimate_parasitics -placement")
    design.evalTclString("set_thread_count %d" % args.thread_count)
    print("Thread count: %d" % args.thread_count)

    print("\n[Initial state (before optimization)]")
    design.evalTclString("report_wns")
    design.evalTclString("report_tns")
    get_score(design, args.design_name)

    # Step 3: repair_design (buffer insertion for max slew/cap/fanout violations)
    print("\n### Running repair_design (buffering for DRC) ###")
    sys.stdout.flush()
    design.evalTclString("repair_design -verbose")
    design.evalTclString("estimate_parasitics -placement")
    print("\n[After repair_design]")
    design.evalTclString("report_wns")
    design.evalTclString("report_tns")
    get_score(design, args.design_name)

    # Step 4: repair_timing (sizing + buffer insertion for setup timing)
    print("\n### Running repair_timing (sizing + buffering for setup) ###")
    sys.stdout.flush()
    design.evalTclString("repair_timing -setup -verbose")
    design.evalTclString("estimate_parasitics -placement")
    print("\n[After repair_timing]")
    design.evalTclString("report_wns")
    design.evalTclString("report_tns")
    get_score(design, args.design_name)

    # Write post-repair DEF + verilog
    post_repair_def = os.path.join(out_dir, "%s_post_repair.def" % args.design_name)
    design.evalTclString("write_def %s" % post_repair_def)
    print("Wrote post-repair DEF: %s" % post_repair_def)

    repair_v = os.path.join(out_dir, "%s_post_repair.v" % args.design_name)
    design.evalTclString("write_verilog %s" % repair_v)
    print("Wrote post-repair netlist: %s" % repair_v)

    # Step 5: DPL (legalization) + GRT (global routing)
    print("\n### Running DPL (legalization) ###")
    site = design.getBlock().getRows()[0].getSite()
    bbox = design.getBlock().getBBox()
    max_disp_x = int((bbox.xMax() - bbox.xMin()) / site.getWidth())
    max_disp_y = int((bbox.yMax() - bbox.yMin()) / site.getHeight())
    design.getOpendp().detailedPlacement(max_disp_x, max_disp_y, "")
    print("### DPL Done ###")

    print("\n### Running GRT (global routing M1-M7) ###")
    design.evalTclString("set_routing_layers -signal M1-M7 -clock M1-M7")
    design.evalTclString("set_global_routing_layer_adjustment * 0.5")
    design.evalTclString("global_route -allow_congestion")
    design.evalTclString("estimate_parasitics -global_routing")
    print("### GRT Done ###")

    print("\n[After DPL + GRT]")
    design.evalTclString("report_wns")
    design.evalTclString("report_tns")
    get_score(design, args.design_name)

    # ICCAD official score
    print("\n[ICCAD Official Score]")
    iccad_score(design, args.design_name)

    # Step 6: Export DEF + SPEF + verilog
    post_gr_def = os.path.join(out_dir, "%s_post_gr.def" % args.design_name)
    design.evalTclString("write_def %s" % post_gr_def)
    print("Wrote post-GR DEF: %s" % post_gr_def)

    if args.write_spef:
        post_gr_spef = os.path.join(out_dir, "%s_post_gr.spef" % args.design_name)
        design.evalTclString("estimate_parasitics -global_routing -spef_file %s" % post_gr_spef)
        print("Wrote post-GR SPEF: %s" % post_gr_spef)

    final_v = os.path.join(out_dir, "%s_final.v" % args.design_name)
    design.evalTclString("write_verilog %s" % final_v)
    print("Wrote final netlist: %s" % final_v)

    end_time = time.time()
    print("\nTotal time: %.1f seconds" % (end_time - start_time))


if __name__ == "__main__":
    main()
