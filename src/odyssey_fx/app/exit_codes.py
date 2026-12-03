"""最終検証（`final_validation`）と候補の固定（`candidate_fixation`）に共通の終了コード。

D35 の PR 3-1 で、2 つのモジュールに同じ値で書かれていた 4 つをここに寄せた。

両方のモジュールが同じ名前で import し、公開の名前の一覧にも載せたままにする（`final.EXIT_*` などの
既存の参照はそのまま効く）。意味がコマンドごとに違う番号（8 など）と、`cli/main.py` の `_EXIT_*` の
表は、ここに置かない。
"""

from __future__ import annotations

from typing import Final

__all__ = ["EXIT_FAILED", "EXIT_OK", "EXIT_READ_ERROR", "EXIT_REFUSED"]

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_READ_ERROR: Final = 2
#: 拒否（最終検証では申請の拒否、候補の固定では「固定しない」。意味は各モジュールの説明）。
EXIT_REFUSED: Final = 7
