#!/bin/bash
# tx_demos.sh -- plays the transmit demos of TRANSMIT_DEMO.md section 7 one
# after another, out of XM500 J26/J27, for a scope or a spectrum analyzer.
#
#   ./tx_demos.sh                every demo around 915 MHz, 10 s each (about 4 minutes)
#   ./tx_demos.sh 30             every demo, 30 s each
#   ./tx_demos.sh 10 pulse am    only these; the names are:
#                                tone amp freq pulse chirp twotone am bpsk ofdm rates
#   TX_MHZ=100 ./tx_demos.sh     every demo around 100 MHz instead (60 to 1850)
#
# Run it on the board, from ~/replay, with the replay bitstream loaded
# (TRANSMIT_DEMO.md step 6.1). It makes the waveform files in /tmp/tx_demos,
# checks every replay.py run (playing=True, underflow=False, loop counter
# advancing), stops the transmitter at the end (also on Ctrl-C) and prints
# a summary. It uses sudo, which asks for the password on a board where
# sudo is not passwordless.
set -u
SEC=${1:-10}
[ $# -gt 0 ] && shift
DEMOS=${*:-tone amp freq pulse chirp twotone am bpsk ofdm rates}
F=${TX_MHZ:-915}       # the centre frequency of every demo, in MHz
DIR=$(cd "$(dirname "$0")" && pwd)
PY=/usr/local/share/pynq-venv/bin/python
REPLAY="sudo $PY $DIR/replay.py"
OUT=/tmp/tx_demos
STEP=$(( SEC / 2 > 2 ? SEC / 2 : 2 ))      # each step of amp / freq / rates
FAILS=()

# The widest demos reach from F - 50 to F + 100 MHz. That has to stay above
# 0 Hz and below 2000 MHz (half the DAC's 4000 MS/s), where the DAC's copy
# at 4000 - f would meet the signal.
if ! [[ $F =~ ^[0-9]+(\.[0-9]+)?$ ]] || ! awk "BEGIN { exit !($F >= 60 && $F <= 1850) }"; then
    echo "TX_MHZ=$F: give a frequency from 60 to 1850 MHz"
    exit 2
fi
mhz() { awk "BEGIN { printf \"%.${2:-6}g\", $1 }"; }   # mhz <expression> [digits]
mkdir -p "$OUT"

trap 'echo; $REPLAY stop > /dev/null 2>&1; echo "Ctrl-C: transmitter stopped"; exit 130' INT

play() {   # play <label> <seconds> <replay.py arguments...>: plays, checks, waits
    local label=$1 secs=$2 out
    shift 2
    out=$($REPLAY "$@" 2>&1)
    if grep -q "playing=True tready=True underflow=False loop counter advancing=True" <<< "$out"; then
        echo "  on   $label"
    else
        echo "  FAIL $label:"
        tail -n 4 <<< "$out" | sed 's/^/         /'
        FAILS+=("$label")
    fi
    sleep "$secs"
}

wave() {   # wave <script> <arguments...>: makes a file in $OUT
    if ! $PY "$DIR/$1" "${@:2}" > "$OUT/last_make.log" 2>&1; then
        echo "  FAIL making: $*"
        tail -n 3 "$OUT/last_make.log" | sed 's/^/         /'
        FAILS+=("make $1")
        return 1
    fi
}

for d in $DEMOS; do
    case $d in
    tone)
        echo "== tone: a steady $F MHz tone. Scope: a sine with a $(mhz "1000/$F" 3) ns period. Analyzer: a peak at $F MHz, and a weaker copy at $(mhz "4000-$F") MHz"
        play "tone at $F MHz" "$SEC" tone 0 --rate 2000 --tx-mhz "$F" ;;
    amp)
        echo "== amp: $F MHz at 0.1, 0.25, 0.5, 1.0 of full scale. Scope: the height in proportion. Analyzer: -14, -6, 0, +6 dB from 0.5"
        for a in 0.1 0.25 0.5 1.0; do play "amplitude $a" "$STEP" tone 0 --rate 2000 --tx-mhz "$F" --amp "$a"; done ;;
    freq)
        FS="$(mhz "$F-50") $F $(mhz "$F+50") $(mhz "$F+100")"
        echo "== freq: the tone at ${FS// /, } MHz. Scope: the period getting shorter. Analyzer: the peak moving"
        for f in $FS; do play "tone at $f MHz" "$STEP" tone 0 --rate 2000 --tx-mhz "$f"; done ;;
    pulse)
        echo "== pulse: 1 us bursts of $F MHz every 10 us. Scope: 2 us/div. Analyzer: lines 100 kHz apart, nulls every 1 MHz"
        wave make_waves.py pulse -o "$OUT/pulse.npy" &&
            play "pulse" "$SEC" play "$OUT/pulse.npy" --rate 2000 --tx-mhz "$F" ;;
    chirp)
        echo "== chirp: $(mhz "$F-4") to $(mhz "$F+4") MHz every 10 us, then $(mhz "$F-50") to $(mhz "$F+50") MHz. Scope: constant height. Analyzer: a flat block for each"
        wave make_waves.py chirp -o "$OUT/chirp.npy" &&
            play "chirp $(mhz "$F-4")-$(mhz "$F+4") MHz" "$SEC" play "$OUT/chirp.npy" --rate 2000 --tx-mhz "$F"
        wave make_waves.py chirp --bw 100 -o "$OUT/chirp100.npy" &&
            play "chirp $(mhz "$F-50")-$(mhz "$F+50") MHz" "$SEC" play "$OUT/chirp100.npy" --rate 2000 --tx-mhz "$F" ;;
    twotone)
        echo "== twotone: $(mhz "$F-2.5") and $(mhz "$F+2.5") MHz. Scope: 50 ns/div, swelling every 200 ns. Analyzer: two peaks, distortion at $(mhz "$F-7.5") / $(mhz "$F+7.5")"
        wave make_waves.py twotone -o "$OUT/twotone.npy" &&
            play "two tones" "$SEC" play "$OUT/twotone.npy" --rate 2000 --tx-mhz "$F" ;;
    am)
        echo "== am: $F MHz with a 1 MHz envelope, depth 0.5. Scope: 200 ns/div. Analyzer: sidebands at $(mhz "$F-1") / $(mhz "$F+1") MHz, 12 dB down"
        wave make_waves.py am -o "$OUT/am.npy" &&
            play "AM" "$SEC" play "$OUT/am.npy" --rate 2000 --tx-mhz "$F" ;;
    bpsk)
        echo "== bpsk: random bits at 10 Msymbol/s on $F MHz. Scope: 20 ns/div, phase flips. Analyzer: a hump with nulls at $(mhz "$F-10") / $(mhz "$F+10") MHz"
        wave make_waves.py bpsk -o "$OUT/bpsk.npy" &&
            play "BPSK" "$SEC" play "$OUT/bpsk.npy" --rate 2000 --tx-mhz "$F" ;;
    ofdm)
        echo "== ofdm: 64 subcarriers in 20 MHz around $F MHz. Scope: noise-like, a 2 us gap every frame. Analyzer: a flat block from $(mhz "$F-10") to $(mhz "$F+10") MHz"
        wave make_ofdm.py -o "$OUT/ofdm.npy" &&
            play "OFDM" "$SEC" play "$OUT/ofdm.npy" --rate 500 --tx-mhz "$F" ;;
    rates)
        echo "== rates: the same OFDM file at 500, 1000, 2000 MS/s. Analyzer: the block around $F MHz 20, 40, 80 MHz wide"
        [ -f "$OUT/ofdm.npy" ] || wave make_ofdm.py -o "$OUT/ofdm.npy"
        for r in 500 1000 2000; do play "OFDM at $r MS/s" "$STEP" play "$OUT/ofdm.npy" --rate "$r" --tx-mhz "$F"; done ;;
    *)
        echo "unknown demo '$d' (names: tone amp freq pulse chirp twotone am bpsk ofdm rates)"
        FAILS+=("$d") ;;
    esac
done

$REPLAY stop > /dev/null 2>&1 && echo "== transmitter stopped"
if [ ${#FAILS[@]} -eq 0 ]; then
    echo "== all demos played"
else
    echo "== FAILED: ${FAILS[*]}"
    exit 1
fi
