"""`uv run python -m tools.ops.components …` の入口。"""

from __future__ import annotations

import sys

from tools.ops.components.cli import main

sys.exit(main())
