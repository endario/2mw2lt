#!/bin/sh
# Runs one of the plugin's Python hooks: python.sh <script>, the hook's input on stdin.
# The interpreter is the one the 2mw2lt agent names for its sessions, or python3 (#10540).
# A script an update has removed is no reason to refuse a tool call, so its absence exits 0.
[ -f "$1" ] || exit 0
exec "${STEERING_PYTHON:-python3}" "$1"
