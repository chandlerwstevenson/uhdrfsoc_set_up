#!/bin/bash
# Vagrant provisioner for the test VM (runs once, as root, at the first
# `vagrant up`): Ubuntu's UHD 4.6 and DPDK 23.11 packages (the versions
# upstream's CI uses), then clone and build uhd-rfsoc as the vagrant user.
#
#   provision.sh <repo-url> [git-ref=main]
set -euo pipefail
REPO=${1:?usage: provision.sh <repo-url> [git-ref]}
REF=${2:-main}

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends \
    git ca-certificates cmake g++ make pkg-config libboost-dev \
    libuhd-dev uhd-host python3-uhd libdpdk-dev dpdk python3-numpy

sudo -u vagrant -H bash -s "$REPO" "$REF" <<'EOF'
set -euo pipefail
cd ~
[ -d uhd-rfsoc/.git ] || git clone --branch "$2" "$1" uhd-rfsoc
cd uhd-rfsoc
cmake -S host -B host/build -DCMAKE_BUILD_TYPE=Release
cmake --build host/build -j"$(nproc)"
# the module must use Ubuntu's libuhd 4.6 (host/README.md)
ldd host/build/libuhd_rfsoc.so | grep -q 'libuhd\.so\.4\.6\.0'
echo "built uhd-rfsoc $(git describe --tags --always): ~/uhd-rfsoc/host/build/libuhd_rfsoc.so"
EOF
