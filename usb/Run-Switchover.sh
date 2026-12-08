#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
#
# Starts Switchover on Linux. In the file manager (Dolphin), right-click this
# file > Open With > Konsole, or open a terminal here and run:
#
#     bash Run-Switchover.sh             # opens the picker in your browser
#     bash Run-Switchover.sh --help      # command-line options
#
# Needs only Python 3, which every Kubuntu/Ubuntu has.

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="$here/switchover${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
if ! command -v python3 >/dev/null 2>&1; then
    echo "Switchover needs Python 3. Install it with: sudo apt install python3"
    exit 1
fi
exec python3 -m swmigrate "$@"
