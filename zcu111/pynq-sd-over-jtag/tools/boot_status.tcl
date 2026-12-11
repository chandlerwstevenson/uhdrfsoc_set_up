# READ-ONLY: report where the ZynqMP is after a reset (no writes, no halts).
connect -url tcp:127.0.0.1:3121
puts "== targets"
puts [targets]
targets -set -nocase -filter {name =~ "*PSU*"}
foreach {name addr} {
    BOOT_MODE_POR      0xFF5E0204
    BOOT_MODE_USER     0xFF5E0200
    CSU_MULTI_BOOT     0xFFCA0010
    PMU_CSU_BR_ERROR   0xFFD80528
    PMU_ERROR_STATUS_1 0xFFD80520
    PMU_GLOBAL_GEN_STORAGE0 0xFFD80030
    RST_FPD_APU        0xFD1A0104
    CRL_RESET_REASON   0xFF5E0220
    CSU_STATUS         0xFFCA0000
} {
    if {[catch {set v [mrd -force -value $addr]} err]} {
        puts [format "%-24s %s  read failed: %s" $name $addr $err]
    } else {
        puts [format "%-24s %s  0x%08X" $name $addr $v]
    }
}
disconnect
