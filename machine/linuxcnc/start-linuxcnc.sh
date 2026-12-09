#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Start LinuxCNC after rebuilding its tool table from the central tool bench.
#   start-linuxcnc.sh ~/linuxcnc/configs/printnc-fraese/printnc.ini
# Needs toolbench.py next to this script (a copy of camcore/toolbench.py) and git.
# Tool lengths (Z) stay in tool.tbl for unchanged tools; see the docstring of toolbench.py.
# If the sync fails (offline, bad tools.json), LinuxCNC starts with the old tool.tbl.
set -u
INI="${1:?usage: start-linuxcnc.sh CONFIG.ini}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TBL="$(sed -n 's/^[[:space:]]*TOOL_TABLE[[:space:]]*=[[:space:]]*//p' "$INI" | head -n 1 | tr -d '\r')"
if [ -z "$TBL" ]; then
    echo "toolbench: no TOOL_TABLE in $INI; tool.tbl not synced" >&2
else
    case "$TBL" in /*) ;; *) TBL="$(dirname "$INI")/$TBL" ;; esac
    python3 "$HERE/toolbench.py" sync-tbl "$TBL" \
        || echo "toolbench: sync failed, LinuxCNC starts with the old tool table" >&2
fi
exec linuxcnc "$@"
