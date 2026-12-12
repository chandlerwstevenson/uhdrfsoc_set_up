# zcu111/: scripts for bringing up uhd-rfsoc on a ZCU111

The walkthrough is [SETUP_GUIDE.md](../SETUP_GUIDE.md) at the top of the
repository. These scripts go with it:

| file | runs on | what it does |
|---|---|---|
| [`deploy_to_board.sh`](deploy_to_board.sh) | PC (bash, incl. Git Bash) | copies `run_daemon.sh`, `rfsoc/` and `zcu111/` to a board without internet, over SSH, with LF line endings |
| [`board_status.py`](board_status.py) | board | asks the running daemon for its info and every sensor (no host PC needed; changes nothing) |
| [`loopback_test.sh`](loopback_test.sh) | board (sudo) | 100G near-end loopback test: link bring-up, a 12 s read-only watch, daemon restart |
| [`watch_link.py`](watch_link.py) | board (root) | watches the 100G link status once a second; used by `loopback_test.sh` |
| [`pynq-sd-over-jtag/`](pynq-sd-over-jtag/README.md) | Windows PC | writes PYNQ to the SD card over JTAG and Ethernet, for a board nobody can touch |
| [`test-vm/`](test-vm/Vagrantfile) | PC (VirtualBox + Vagrant) | an Ubuntu 24.04 VM that builds the host module, runs the CI checks and controls the board through UHD, without streaming ([guide section 6.3](../SETUP_GUIDE.md#63-try-the-host-software-in-a-vm)) |

The board scripts expect to live in the board's copy of this repository
(`~/jupyter_notebooks/uhd-rfsoc/zcu111/`), next to `run_daemon.sh` and
`rfsoc/`. `deploy_to_board.sh` puts them there.
