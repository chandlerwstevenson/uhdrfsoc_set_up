#!/bin/bash
# tx_demos.sh -- plays the transmit demos of TRANSMIT_DEMO.md section 7 one
# after another, out of XM500 J26/J27, for a scope or a spectrum analyzer.
#
#   ./tx_demos.sh                every demo, 10 s each (about 4 minutes)
#   ./tx_demos.sh 30             every demo, 30 s each
#   ./tx_demos.sh 10 pulse am    only these; the names are:
#                                tone amp freq pulse chirp twotone am bpsk ofdm rates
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
DIR=$(cd "$(dirname "$0")" && pwd)
PY=/usr/local/share/pynq-venv/bin/python
REPLAY="sudo $PY $DIR/replay.py"
OUT=/tmp/tx_demos
STEP=$(( SEC / 2 > 2 ? SEC / 2 : 2 ))      # each step of amp / freq / rates
FAILS=()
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
        echo "== tone: a steady 100 MHz tone. Scope: 5 ns/div. Analyzer: a peak at 100 MHz, and a weaker copy at 3900 MHz"
        play "tone at 100 MHz" "$SEC" tone 0 --rate 2000 --tx-mhz 100 ;;
    amp)
        echo "== amp: 100 MHz at 0.1, 0.25, 0.5, 1.0 of full scale. Scope: the height in proportion. Analyzer: -14, -6, 0, +6 dB from 0.5"
        for a in 0.1 0.25 0.5 1.0; do play "amplitude $a" "$STEP" tone 0 --rate 2000 --tx-mhz 100 --amp "$a"; done ;;
    freq)
        echo "== freq: the tone at 50, 100, 150, 200 MHz. Scope: the period 20, 10, 6.7, 5 ns. Analyzer: the peak moving"
        for f in 50 100 150 200; do play "tone at $f MHz" "$STEP" tone 0 --rate 2000 --tx-mhz "$f"; done ;;
    pulse)
        echo "== pulse: 1 us bursts of 100 MHz every 10 us. Scope: 2 us/div. Analyzer: lines 100 kHz apart, nulls every 1 MHz"
        wave make_waves.py pulse -o "$OUT/pulse.npy" &&
            play "pulse" "$SEC" play "$OUT/pulse.npy" --rate 2000 --tx-mhz 100 ;;
    chirp)
        echo "== chirp: 1 to 9 MHz every 10 us (for a scope, 1 us/div), then 50 to 150 MHz (for an analyzer: a flat block)"
        wave make_waves.py chirp -o "$OUT/chirp.npy" &&
            play "chirp 1-9 MHz" "$SEC" play "$OUT/chirp.npy" --rate 2000 --tx-mhz 5
        wave make_waves.py chirp --bw 100 -o "$OUT/chirp100.npy" &&
            play "chirp 50-150 MHz" "$SEC" play "$OUT/chirp100.npy" --rate 2000 --tx-mhz 100 ;;
    twotone)
        echo "== twotone: 97.5 and 102.5 MHz. Scope: 50 ns/div, swelling every 200 ns. Analyzer: two peaks, distortion at 92.5 / 107.5"
        wave make_waves.py twotone -o "$OUT/twotone.npy" &&
            play "two tones" "$SEC" play "$OUT/twotone.npy" --rate 2000 --tx-mhz 100 ;;
    am)
        echo "== am: 100 MHz with a 1 MHz envelope, depth 0.5. Scope: 200 ns/div. Analyzer: sidebands at 99 / 101 MHz, 12 dB down"
        wave make_waves.py am -o "$OUT/am.npy" &&
            play "AM" "$SEC" play "$OUT/am.npy" --rate 2000 --tx-mhz 100 ;;
    bpsk)
        echo "== bpsk: random bits at 10 Msymbol/s on 100 MHz. Scope: 20 ns/div, phase flips. Analyzer: a hump with nulls at 90 / 110 MHz"
        wave make_waves.py bpsk -o "$OUT/bpsk.npy" &&
            play "BPSK" "$SEC" play "$OUT/bpsk.npy" --rate 2000 --tx-mhz 100 ;;
    ofdm)
        echo "== ofdm: 64 subcarriers in 20 MHz around 100 MHz. Scope: noise-like, a 2 us gap every frame. Analyzer: a flat 20 MHz block"
        wave make_ofdm.py -o "$OUT/ofdm.npy" &&
            play "OFDM" "$SEC" play "$OUT/ofdm.npy" --rate 500 --tx-mhz 100 ;;
    rates)
        echo "== rates: the same OFDM file at 500, 1000, 2000 MS/s. Analyzer: the block 20, 40, 80 MHz wide"
        [ -f "$OUT/ofdm.npy" ] || wave make_ofdm.py -o "$OUT/ofdm.npy"
        for r in 500 1000 2000; do play "OFDM at $r MS/s" "$STEP" play "$OUT/ofdm.npy" --rate "$r" --tx-mhz 100; done ;;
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
