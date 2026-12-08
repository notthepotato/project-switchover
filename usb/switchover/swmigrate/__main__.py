# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 notthepotato and contributors
import sys

if sys.version_info < (3, 8):
    sys.exit("Switchover needs Python 3.8 or newer.")

from .cli import main  # noqa: E402

sys.exit(main())
