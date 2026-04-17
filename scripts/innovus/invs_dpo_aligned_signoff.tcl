# This script was written and developed by XXXXX at XXXXX. However,
# the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help
# promote and foster the next generation of innovators.
##############################################################################
# invs_dpo_aligned_signoff.tcl — Innovus signoff aligned with DPO
#
# Differences from invs_egr_signoff.tcl:
#   1. Use DPO's QRC file: qrcTechFile_typ03_scaled4xV06
#   2. Use mmmc-style RC corner with explicit multipliers (preRoute_*=1.0)
#   3. Use defIn -preserveShape (matches DPO flow.tcl)
#   4. Same Innovus earlyGlobalRoute → extractRC → report flow
##############################################################################

set DESIGN $::env(DESIGN_NAME)
set netlist $::env(NETLIST)
set placed_def $::env(PLACED_DEF)
set resultDir $::env(RESULT_DIR)
set sdc $::env(SDC_FILE)
set libdir $::env(LIB_DIR)
set lefdir $::env(LEF_DIR)
set qrc_file $::env(QRC_FILE)

setDesignMode -process 7
setMultiCpuUsage -localCpu 16
setLibraryUnit -time 1ps -cap 1fF

# ── Libraries ──
set libs_ff [glob $libdir/*.lib]
set tech_lef "$lefdir/asap7_tech_1x_201209.lef"
set cell_lefs [glob $lefdir/*.lef]
set lefs "$tech_lef"
foreach f $cell_lefs {
    if {$f ne $tech_lef} { lappend lefs $f }
}

# ── DPO-style RC corner with explicit multipliers ──
create_library_set -name asap_lib -timing $libs_ff
create_rc_corner -name asap_RC \
    -preRoute_res {1.0} -preRoute_cap {1.0} \
    -preRoute_clkres {1.0} -preRoute_clkcap {1.0} \
    -postRoute_res {1.0} -postRoute_cap {1.0} -postRoute_xcap {1.0} \
    -postRoute_clkres {1.0} -postRoute_clkcap {0.0} \
    -qx_tech_file $qrc_file
create_delay_corner -name corner_max -library_set {asap_lib} -rc_corner {asap_RC}
create_delay_corner -name corner_min -library_set {asap_lib} -rc_corner {asap_RC}
create_constraint_mode -name sdc -sdc_files $sdc
create_analysis_view -name setup -constraint_mode {sdc} -delay_corner {corner_max}
create_analysis_view -name hold  -constraint_mode {sdc} -delay_corner {corner_min}

# ── Init design ──
set init_pwr_net VDD
set init_gnd_net VSS
set init_verilog "$netlist"
set init_design_netlisttype "Verilog"
set init_design_settop 1
set init_top_cell "$DESIGN"
set init_lef_file "$lefs"

init_design -setup {setup} -hold {hold}
set_analysis_view -setup {setup} -hold {hold}

# ── Power connections ──
clearGlobalNets
globalNetConnect VDD -type pgpin -pin VDD -inst * -override
globalNetConnect VSS -type pgpin -pin VSS -inst * -override
globalNetConnect VDD -type tiehi -inst * -override
globalNetConnect VSS -type tielo -inst * -override

# ── Read placed DEF (preserve shapes, matches DPO flow) ──
defIn -preserveShape $placed_def

# ── Innovus Early Global Route ──
puts "### Running Innovus earlyGlobalRoute ###"
setRouteMode -earlyGlobalRouteSecondPG false
earlyGlobalRoute
puts "### earlyGlobalRoute Done ###"

# ── Extract RC ──
puts "### Running extractRC ###"
setExtractRCMode -engine postRoute -effortLevel medium
extractRC
puts "### extractRC Done ###"

# ── Reports ──
exec mkdir -p $resultDir
redirect ${resultDir}/${DESIGN}_timing.rpt {report_timing -max_paths 5 -late}
redirect ${resultDir}/${DESIGN}_all_slack.rpt {report_timing -max_paths 99999 -late -path_type summary}
redirect ${resultDir}/${DESIGN}_power.rpt {report_power}

# ── ERC / DRC violation checks ──
redirect ${resultDir}/${DESIGN}_check_timing.rpt {check_timing -verbose}
redirect ${resultDir}/${DESIGN}_max_trans.rpt   {report_constraint -all_violators -max_transition}
redirect ${resultDir}/${DESIGN}_max_cap.rpt     {report_constraint -all_violators -max_capacitance}
redirect ${resultDir}/${DESIGN}_max_fanout.rpt  {report_constraint -all_violators -max_fanout}

# ── Extract metrics ──
set wns "N/A"
catch {
    set f [open "${resultDir}/${DESIGN}_timing.rpt" r]
    set content [read $f]
    close $f
    if {[regexp {Slack Time\s+(-?[0-9.]+)} $content -> val]} { set wns $val }
}

set tns 0.0
set viol_count 0
catch {
    set f [open "${resultDir}/${DESIGN}_all_slack.rpt" r]
    while {[gets $f line] >= 0} {
        if {[regexp {VIOLATED} $line]} {
            set fields [split $line "|"]
            foreach field $fields {
                set field [string trim $field]
                if {[regexp {^-[0-9]+\.[0-9]+$} $field]} {
                    set tns [expr {$tns + $field}]
                    incr viol_count
                    break
                }
            }
        }
    }
    close $f
}

set total_power "N/A"
set leakage "N/A"
set internal "N/A"
set switching "N/A"
catch {
    set f [open "${resultDir}/${DESIGN}_power.rpt" r]
    set content [read $f]
    close $f
    if {[regexp {VDD\s+[\d.]+\s+([\d.]+)\s+([\d.]+)\s+([\d.e-]+)\s+([\d.]+)} $content -> int sw leak tot]} {
        set internal $int
        set switching $sw
        set leakage $leak
        set total_power $tot
    }
}

set fp [open "${resultDir}/${DESIGN}_metrics.csv" w]
puts $fp "design,wns_ps,tns_ps,viol_endpoints,internal_mw,switching_mw,leakage_mw,total_power_mw"
puts $fp "${DESIGN},${wns},[format %.2f $tns],${viol_count},${internal},${switching},${leakage},${total_power}"
close $fp

puts "============================================"
puts "$DESIGN — Innovus DPO-Aligned Signoff"
puts "WNS: $wns ps"
puts "TNS: [format %.2f $tns] ps = [format %.3f [expr {$tns/1000}]] ns ($viol_count endpoints)"
puts "Power: Internal=$internal Switching=$switching Leakage=$leakage Total=$total_power mW"
puts "============================================"
exit
