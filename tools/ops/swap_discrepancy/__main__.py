"""`uv run python -m tools.ops.swap_discrepancy …` の入口。"""

from __future__ import annotations

import sys

from tools.ops.swap_discrepancy.cli import main

sys.exit(main())
