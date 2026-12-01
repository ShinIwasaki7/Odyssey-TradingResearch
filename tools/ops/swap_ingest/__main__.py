"""`uv run python -m tools.ops.swap_ingest …` の入口。"""

from __future__ import annotations

import sys

from tools.ops.swap_ingest.cli import main

sys.exit(main())
