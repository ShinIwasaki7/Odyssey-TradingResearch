"""`python -m tools.ops.sealed_image` の入口（`cli.main`）。"""

from __future__ import annotations

import sys

from tools.ops.sealed_image.cli import main

if __name__ == "__main__":
    sys.exit(main())
