#!/bin/bash
# This script was written and developed by XXXXX at XXXXX. However,
# the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help
# promote and foster the next generation of innovators.
#
# run_DPO_baseline.sh — Batch pipeline: OpenROAD baseline + Innovus SPEF signoff
#
# Usage:
#   ./run_DPO_baseline.sh [-d design1,design2,...] [-j max_parallel] [-t threads]
#
# Defaults: all 3 smallest ICCAD designs, 2 parallel jobs, 10 threads

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# ── User configuration — set via env vars or edit inline ──
OPENROAD="${OPENROAD:-/path/to/OpenROAD/build/bin/openroad}"
BASELINE_SCRIPT="$SCRIPT_DIR/openroad/test_iccad_baseline.py"
INVS_SCRIPT="$SCRIPT_DIR/innovus/invs_dpo_aligned_signoff.tcl"
EXP_DIR="${EXP_DIR:-$SCRIPT_DIR/../experiment/DPO_baseline}"

ICCAD_BASE="${ICCAD_BASE:-/path/to/2024_ICCAD_Contest_Gate_Sizing_Benchmark}"
LIB_DIR="$ICCAD_BASE/platform/ASAP7/lib"
LEF_DIR="$ICCAD_BASE/platform/ASAP7/lef"
QRC_FILE="${QRC_FILE:-/path/to/ASAP7/qrc/qrcTechFile}"
# Optional wrapper (e.g. singularity / docker exec). Leave empty to run openroad directly.
WRAPPER="${WRAPPER:-}"

# Load Innovus module
source /etc/profile.d/modules.sh 2>/dev/null || true
module load innovus/21.1 2>/dev/null || true

# Default designs (3 smallest ICCAD)
DESIGNS="NV_NVDLA_partition_m,hidden1,NV_NVDLA_partition_p"
MAX_JOBS=2
THREADS=10

while getopts "d:j:t:" opt; do
    case $opt in
        d) DESIGNS="$OPTARG" ;;
        j) MAX_JOBS="$OPTARG" ;;
        t) THREADS="$OPTARG" ;;
        *) echo "Usage: $0 [-d designs] [-j max_parallel] [-t threads]"; exit 1 ;;
    esac
done

IFS=',' read -ra DESIGN_LIST <<< "$DESIGNS"
mkdir -p "$EXP_DIR"
INVS_RESULT_DIR="$EXP_DIR/invs_spef"
mkdir -p "$INVS_RESULT_DIR"

# Copy signoff script to experiment dir
cp "$INVS_SCRIPT" "$EXP_DIR/invs_spef_signoff.tcl" 2>/dev/null || true

echo "================================================"
echo "DPO Baseline Pipeline"
echo "Designs: ${DESIGN_LIST[*]}"
echo "Max parallel: $MAX_JOBS, Threads: $THREADS"
echo "Output: $EXP_DIR"
echo "================================================"

#############################
# Phase 1: OpenROAD baseline
#############################
echo ""
echo "=== Phase 1: OpenROAD Baseline (repair_design + repair_timing + DPL + GRT) ==="

run_openroad() {
    local design=$1
    echo "[OR] Starting $design ..."
    local cmd="LRF_OUTPUT_DIR=$EXP_DIR $OPENROAD -exit -python $BASELINE_SCRIPT --design_name $design --write_spef --thread_count $THREADS"
    if [ -n "$WRAPPER" ]; then
        $WRAPPER "$cmd" > "$EXP_DIR/${design}.log" 2>&1
    else
        bash -c "$cmd" > "$EXP_DIR/${design}.log" 2>&1
    fi
    local rc=$?
    if [ $rc -eq 0 ] && [ -f "$EXP_DIR/${design}_post_gr.spef" ]; then
        echo "[OR] $design DONE (success)"
    else
        echo "[OR] $design FAILED (rc=$rc)"
    fi
    return $rc
}

# Run OpenROAD jobs with concurrency control
PIDS=()
for design in "${DESIGN_LIST[@]}"; do
    # Throttle: wait if we have MAX_JOBS running
    while [ ${#PIDS[@]} -ge $MAX_JOBS ]; do
        NEWPIDS=()
        for pid in "${PIDS[@]}"; do
            if kill -0 "$pid" 2>/dev/null; then
                NEWPIDS+=("$pid")
            fi
        done
        PIDS=("${NEWPIDS[@]}")
        [ ${#PIDS[@]} -ge $MAX_JOBS ] && sleep 5
    done

    run_openroad "$design" &
    PIDS+=($!)
done

# Wait for all OpenROAD jobs
echo "[OR] Waiting for all jobs to complete..."
for pid in "${PIDS[@]}"; do
    wait "$pid" || true
done
echo "[OR] All OpenROAD baseline runs complete."

#############################
# Phase 2: Innovus SPEF signoff
#############################
echo ""
echo "=== Phase 2: Innovus SPEF Signoff ==="

run_innovus() {
    local design=$1
    local spef="$EXP_DIR/${design}_post_gr.spef"
    local def="$EXP_DIR/${design}_post_gr.def"
    local netlist="$EXP_DIR/${design}_final.v"
    local sdc="$ICCAD_BASE/design/$design/$design.sdc"

    if [ ! -f "$spef" ] || [ ! -f "$def" ] || [ ! -f "$netlist" ]; then
        echo "[INVS] $design: Missing files, skipping."
        return 1
    fi

    echo "[INVS] Starting $design ..."
    DESIGN_NAME="$design" \
    NETLIST="$netlist" \
    PLACED_DEF="$def" \
    SPEF_FILE="$spef" \
    RESULT_DIR="$INVS_RESULT_DIR" \
    SDC_FILE="$sdc" \
    LIB_DIR="$LIB_DIR" \
    LEF_DIR="$LEF_DIR" \
    QRC_FILE="$QRC_FILE" \
    innovus -no_gui -files "$EXP_DIR/invs_spef_signoff.tcl" \
        > "$EXP_DIR/${design}_invs.log" 2>&1
    local rc=$?
    if [ $rc -eq 0 ]; then
        echo "[INVS] $design DONE"
    else
        echo "[INVS] $design FAILED (rc=$rc)"
    fi
    return $rc
}

# Run Innovus jobs sequentially (Innovus is memory-heavy)
for design in "${DESIGN_LIST[@]}"; do
    run_innovus "$design" || true
done

#############################
# Phase 3: Summary
#############################
echo ""
echo "=== Results Summary ==="
echo ""
printf "%-30s %12s %12s %12s %12s\n" "Design" "OR WNS(ps)" "OR TNS(ns)" "INVS WNS(ps)" "INVS TNS(ns)"
echo "------------------------------------------------------------------------------------"

for design in "${DESIGN_LIST[@]}"; do
    # Extract OpenROAD results from log
    or_wns=$(grep -A1 "After DPL + GRT" "$EXP_DIR/${design}.log" 2>/dev/null | tail -1 || echo "")
    if [ -z "$or_wns" ]; then
        # Try extracting from score section
        or_wns=$(grep "^WNS:" "$EXP_DIR/${design}.log" 2>/dev/null | tail -1 | awk '{print $2}' || echo "N/A")
        or_tns=$(grep "^TNS:" "$EXP_DIR/${design}.log" 2>/dev/null | tail -1 | awk '{print $2}' || echo "N/A")
    else
        or_wns="N/A"
        or_tns="N/A"
    fi

    # Extract from the last score block
    or_wns=$(grep "^WNS:" "$EXP_DIR/${design}.log" 2>/dev/null | tail -1 | awk '{print $2}' || echo "N/A")
    or_tns=$(grep "^TNS:" "$EXP_DIR/${design}.log" 2>/dev/null | tail -1 | awk '{print $2}' || echo "N/A")

    # Extract Innovus WNS from timing report
    invs_wns="N/A"
    invs_tns="N/A"
    timing_rpt="$INVS_RESULT_DIR/${design}_timing.rpt"
    all_slack_rpt="$INVS_RESULT_DIR/${design}_all_slack.rpt"
    if [ -f "$timing_rpt" ]; then
        invs_wns=$(grep "Slack Time" "$timing_rpt" 2>/dev/null | head -1 | awk '{print $NF}' || echo "N/A")
    fi
    if [ -f "$all_slack_rpt" ]; then
        invs_tns=$(awk '/Slack Time/ {s=0} /^[0-9]/ || /^-/ {if(NF>=1 && $NF+0==$NF && $NF<0) s+=$NF} END{printf "%.2f", s/1000}' "$all_slack_rpt" 2>/dev/null || echo "N/A")
    fi

    printf "%-30s %12s %12s %12s %12s\n" "$design" "$or_wns" "$or_tns" "$invs_wns" "$invs_tns"
done

echo ""
echo "Logs: $EXP_DIR/"
echo "Innovus reports: $INVS_RESULT_DIR/"
echo "Done."
