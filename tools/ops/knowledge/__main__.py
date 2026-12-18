"""`uv run python -m tools.ops.knowledge …` の入口。"""

from __future__ import annotations

import sys

from tools.ops.knowledge.cli import main

sys.exit(main())
