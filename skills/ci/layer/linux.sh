#!/usr/bin/env bash
# What this repository's CI jobs need beyond the base image, which holds Docker, gh, Node and what GitHub's ubuntu-24.04
# installs with apt. Run as root in that image, from the repository's root without its .git. What it leaves elsewhere is in
# the layer, for every job to read: no secret.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -q

# The tools, at the versions this repository pins, each where a job's PATH finds it (/usr/local/bin). Check a download's
# digest. A file read from outside .2mw2lt/ci goes in .2mw2lt/ci/inputs, so that the layer is built again when it changes.

apt-get clean
rm -rf /var/lib/apt/lists/*
mkdir -p /etc/2mw2lt
bash .2mw2lt/ci/recipe.sh > /etc/2mw2lt/recipe
