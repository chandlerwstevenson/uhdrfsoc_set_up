# How the laptop play-and-capture setup was built

This is the story of `play_capture/`: why it exists, how it works, and how
it was built and tested, in the order things happened. To use it, see
[README.md](README.md).

## The problem

The aim is to run RF experiments on the ZCU111 board from an ordinary
laptop. The laptop has one 1 Gb/s Ethernet port. There is no Linux PC and
no 100 Gb/s network card, and there won't be.

The rest of this repository, uhd-rfsoc, can't work like that. Its FPGA
design sends samples out of one place only, the board's 100 Gb/s port.
Even its slowest setting produces about 8 Gb/s, eight times what the
laptop's port can take. The design also never stores samples anywhere the
board's own processor could read them, so the processor can't forward
them over the board's normal Ethernet port either. No change to the
software can fix this. It needs a different FPGA design.

## The idea

Record now, copy later. The FPGA has fast on-chip memory. It can play a
waveform out of one memory to the transmitters while it records the
receiver into a second memory, both at full speed. When that short burst
ends, the board's processor reads the recording at its own pace and sends
it to the laptop over SSH.

This gives up continuous streaming. In return it needs only a small FPGA
design, a short program on the board, and a laptop that can run Python
and SSH.

## What the design does

One run goes like this:

1. The laptop sends a waveform to the program on the board.
2. The board writes it into the transmit memory.
3. One start signal does two things in the same clock cycle. It starts
   playing the transmit memory to the DACs (the transmitters), and it
   starts recording the ADC (the receiver) into the receive memory.
4. When the recording is full, the board reads it and sends it back to
   the laptop.

Each memory holds 1 MiB, which is 262,144 samples, or 512 µs of signal.
A full-size run takes about one second from the laptop's point of view.

The signal goes out on four transmitters at once (DAC229 channels 0–3;
any of them can be switched off). It comes back in on one receiver
(ADC224 channel 0). That receiver is the one where earlier tests on this
board picked up the most signal leaking across from the transmitters.

## Choices that matter

**Speed.** The converters run at 4.096 billion samples per second. They
slow this down by a factor of 8 inside the chip, so the memories see 512
million complex samples per second. That still covers 512 MHz of
spectrum. The FPGA logic handles 4 samples per clock tick, so it runs at
a relaxed 128 MHz.

**Clocks.** The clock chip settings come from rfsoc_sam, a spectrum
analyser that is already installed on the board and known to work. One
thing is deliberately different. rfsoc_sam runs its logic from a separate
100 MHz crystal, which slowly drifts against the converters. Here the
logic's clock is made from the transmitters' own clock, so the two can
never drift apart. A drifting clock would eventually drop or repeat
samples.

**A fixed delay.** Playing and recording start on the same clock tick,
so the time from transmitter to receiver comes out the same on every run.
Measuring distances or delays later depends on that.

**SSH only.** The program on the board accepts connections only from
inside the board itself. The laptop reaches it through an SSH tunnel, so
only someone who can log in to the board can use it. Nothing on the
laptop's network or firewall has to change.

**No installs on the laptop.** The laptop's Python has no numpy, so the
laptop client uses only Python's standard library.

## How it was built, step by step

### 1. Checking the tools

The laptop has Vivado 2026.2 (AMD's FPGA tools). It includes the ZCU111's
chip, the board's description files, and every building block the design
needs, and its license covers the chip. The one real question was
compatibility. The board runs PYNQ 3.1, which was made with an older
Vivado (2024.1). PYNQ loads a design from two files: the bitstream (the
FPGA's configuration) and a `.hwh` file that describes what is in it. So
the requirements were that PYNQ can read a `.hwh` from the newer Vivado,
and that its RF converter driver supports the converter version used.
The driver supports this version (2.6). Reading the file was tested in
step 4.

### 2. Writing the core and testing it in simulation

The heart of the design is one small module, `fpga/pc_core.v`. It holds
the two memories and the logic that starts, stops and loops a run. It
also reports status back to the processor: whether a run is busy or
done, whether the clocks are healthy, and the time each run started.

Before building anything, the module was tested in Vivado's simulator
with a test bench (`fpga/tb/tb_pc_core.sv`) that checks its own results.
The test bench writes a known pattern into the transmit memory and feeds
the module a counting signal in place of a real receiver. It then runs
three cases: play once, play in a loop, and record without playing. It
checks that:

- the transmitters get exactly the stored data, in order;
- a switched-off transmitter stays silent;
- looping lasts exactly as long as the recording;
- the recording holds every sample, in order, with none missing.

It passed.

### 3. Building the block design

The full design connects the module to the processor, the RF converters
and the clocks. A script, `fpga/build.tcl`, builds it from nothing, so
the whole design can be recreated with one command. The script also
checks its own numbers as it goes: for example, that the clock really
comes out at exactly 128 MHz. It stops if anything is off.

The first runs hit three small errors, each fixed in turn:

- Vivado placed the memories on top of the control registers. Every part
  now has a fixed address.
- The memory connection was missing a required setting (its read/write
  mode). It was added to the module.
- Vivado assumed the clock-reset signal was active-low. The module now
  says it is active-high.

### 4. Checking the board can read the design, before building it

Turning the design into a bitstream takes about an hour, so first the
`.hwh` description file was copied to the board and read there. Nothing
was loaded onto the FPGA. PYNQ read the file, found every part at the
expected address, and found both memories at 1 MiB. Its RF converter
driver read the settings correctly: both converter blocks at 4.096
billion samples per second from a 409.6 MHz reference, slowed down by 8,
and passing 4 samples per tick to the logic at 128 MHz. This answered
the compatibility question from step 1.

### 5. Building the bitstream

The second stage of the script turns the design into the bitstream. On
this 4-core laptop it took about an hour and needed about 5 GB of memory.
The test VM was shut down first to make room. Most of the hour went into
building the converter, processor and memory blocks and then placing and
wiring the design onto the chip.

The design met its timing everywhere, with 0.6 ns to spare on the
tightest of its 96,015 timing paths. So every signal arrives in time at
128 MHz, with margin. The design is small: it uses under 4% of the chip's
logic. The two memories take 512 of its 1,080 block RAMs (47%), which
leaves room to make them larger later.

### 6. Writing the board program and the laptop client

The board program, `board/pc_server.py`, needs administrator rights,
because loading a design and touching the chip's memory requires them.
It is started with `board/start.sh` using `sudo`. On start it:

1. stops uhd-rfsoc's background service, if installed, since the new
   design replaces uhd-rfsoc's;
2. sets the board's clock chips;
3. loads the design and checks the addresses against its own;
4. waits for the converters to power up;
5. starts the logic's clock and waits for it to settle;
6. tunes the transmitters and the receiver to 1000 MHz (changeable later).

Then it waits for requests from the laptop. For each run it writes the
waveform, reads it back to make sure it arrived intact, starts the run,
waits for it to finish, and returns the recording.

The laptop client, `laptop/pc_client.py`, sends those requests. Its
`tone` command makes a quick check easy: it plays a single tone, records,
and reports how loud the tone came back compared with the background
noise. It also measures the tone's mirror frequency, where the tone would
land if a tuning sign were backwards, so that mistake shows up at once.

### 7. Testing the laptop link with a simulated board

The link was tested before the bitstream existed. `board/mock_board.py`
runs the real board program with the hardware replaced by a simple model
that returns the transmitted signal 40 dB quieter, slightly delayed, with
noise added. It ran on the board without administrator rights, and the
laptop talked to it through an SSH tunnel, exactly as it will with the
hardware.

The tone came back at the right frequency (+10 MHz) and at the level the
model predicts (−46 dBFS). The mirror frequency stayed down at the noise.
A full-size run, 1 MiB recorded plus a 256 KB waveform sent, made the
round trip in 1.1 seconds.

Last came a one-command smoke test, `pc_client.py smoke`, for checking the
whole chain quickly at any time. It checks that:

- the converters are powered and the logic's clock has settled;
- the receiver is producing changing, unclipped data;
- two looped tone runs finish cleanly, each one counted and time-stamped;
- the tone comes back at the right frequency and not on its mirror;
- the tone's phase is the same on both runs, which means the delay from
  transmitter to receiver really is fixed.

Against the simulated board all 14 checks passed in under two seconds.
Afterwards the test files were removed from the board.

## What still needs the real board

These need the design loaded onto the FPGA. That needs the board's
password, typed by a person (README step 3). After that, the smoke test
answers them all at once:

- the converters power up and the logic's clock settles with these
  settings;
- the processor can write and read the FPGA memories at full size
  (every write is read back and checked, so a problem shows up as an
  error, not as bad data);
- the tuning signs are right (the `tone` command shows this);
- a tone gets from a transmitter to the receiver. With nothing plugged
  in it only leaks across the board, and earlier tests found that leak
  very weak. A cable with an attenuator, or a pair of antennas, gives a
  real signal.

## Rebuilding it yourself

```powershell
# simulation of the core (any empty folder for the work files)
play_capture\fpga\tb\run_sim.cmd <vivado>\bin <work folder>
# block design, then bitstream (keep the project folder short: Windows path limit)
vivado -mode batch -source play_capture/fpga/build.tcl -tclargs C:/pcb bd
vivado -mode batch -source play_capture/fpga/build.tcl -tclargs C:/pcb bit
```

Then follow README steps 2–4 to copy the files to the board, start the
program, and use it from the laptop.
