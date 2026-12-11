#!/usr/bin/env bash
# zcu111/deploy_to_board.sh -- copy this checkout's board code to a PYNQ board
# over ssh, for a board without internet access (no `git clone` on the board).
# Run it on the PC, in bash: Linux, macOS, or Git Bash on Windows.
#
#   zcu111/deploy_to_board.sh <user@board> [remote_dir] [git_ref]
#
#   user@board   ssh target, e.g. xilinx@192.168.2.99, or with an IPv6
#                link-local address 'xilinx@fe80::20a:35ff:fe12:3456%5'
#                (Windows: %<interface index>; Linux: %<interface name>)
#   remote_dir   the board's copy of this repository
#                [/home/xilinx/jupyter_notebooks/uhd-rfsoc]
#   git_ref      the commit to copy [HEAD]
#
# Copies run_daemon.sh, rfsoc/ and zcu111/ as committed at git_ref (uncommitted
# edits are not copied), with LF line endings whatever core.autocrlf says, and
# writes the commit into <remote_dir>/DEPLOYED_VERSION. Files the board keeps
# for itself are left alone: the bitstreams and uhd_rfsoc.conf in rfsoc/server/
# (gitignored). Files deleted from the repository stay on the board.
# tar -m: the board's clock is often wrong (PYNQ has no NTP without internet).
# Does not run setup_board.sh, load a bitstream or start the daemon.
set -euo pipefail
usage() { sed -n '2,/^set -e/p' "$0" | grep '^#' | sed 's/^# \{0,1\}//'; }
case ${1:-} in -h|--help) usage; exit 0 ;; esac
if [[ $# -lt 1 || $# -gt 3 ]]; then usage >&2; exit 2; fi
TARGET=$1
RDIR=${2:-/home/xilinx/jupyter_notebooks/uhd-rfsoc}
REF=${3:-HEAD}

cd "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SHA=$(git rev-parse --short "$REF^{commit}")
DESC=$(git describe --tags --always "$SHA" 2>/dev/null || echo "$SHA")
if [[ $REF == HEAD ]] && ! git diff --quiet HEAD -- run_daemon.sh rfsoc zcu111; then
    echo "note: uncommitted changes in run_daemon.sh, rfsoc/ or zcu111/ are not copied" >&2
fi
STAMP="uhd-rfsoc $DESC ($SHA), copied $(date -u +%Y-%m-%dT%H:%MZ) by zcu111/deploy_to_board.sh"

echo "copying $DESC: run_daemon.sh rfsoc/ zcu111/ -> $TARGET:$RDIR"
git -c core.autocrlf=false archive --format=tar "$SHA" run_daemon.sh rfsoc zcu111 \
    | ssh -o ConnectTimeout=10 "$TARGET" \
        "mkdir -p '$RDIR' && tar -xmf - -C '$RDIR' && echo '$STAMP' > '$RDIR/DEPLOYED_VERSION' && cat '$RDIR/DEPLOYED_VERSION'"
echo "done. First time on this board: sudo rfsoc/setup_board.sh, then the bitstreams (SETUP_GUIDE.md, step 5)."
