"""`uv run python -m tools.ops.screening_backfill …` の入口。"""

from __future__ import annotations

import sys

from tools.ops.screening_backfill.cli import main

sys.exit(main())
