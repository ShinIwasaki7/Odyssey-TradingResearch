"""最終検証が使う幅の表の後継の版の指し示し（D50 第6.3.1節の B6。実装 PR 8）。

置き場は `configs/spread/sealed_successor.yaml`（版管理）。最終検証が使う後継の版（封印の期間の分を
足した表の版）の識別子を 1 つだけ書き、人間が PR の merge で承認する。形はスワップの指し示し
（`app.config.swap_successor`）と同じ。版の中身の確かめは `app.spread_final` が行う。

**ファイルはまだ無い**: 封印の取り込みを走らせて後継の版を承認した後に、切り替えの PR で置く。無い間
は、幅の表を使う候補の固定も最終検証も止まる。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate

__all__ = ["SPREAD_SUCCESSOR_PATH", "load_spread_successor"]

#: 指し示しのファイルの置き場（リポジトリの根からの相対パス）。
SPREAD_SUCCESSOR_PATH: Final = Path("configs") / "spread" / "sealed_successor.yaml"

_SCHEMA_VERSION: Final = 1
_DECISION: Final = "D50-5"
_HEX64: Final = re.compile(r"[0-9a-f]{64}")


class _SpreadSuccessorModel(StrictModel):
    schema_version: int
    decision: str
    version_id: str


def load_spread_successor(path: Path) -> str:
    """後継の版の識別子（16 進 64 文字）を読む。無い・形が違うときは `ConfigError`。"""
    model = validate(_SpreadSuccessorModel, load_yaml_mapping(path), path)
    require_schema_version(model.schema_version, _SCHEMA_VERSION, path)
    if model.decision != _DECISION:
        raise ConfigError(f"{path}: `decision` は {_DECISION} でなければならない")
    if not _HEX64.fullmatch(model.version_id):
        raise ConfigError(
            f"{path}: `version_id` は表の版の識別子（小文字の 16 進 64 文字）でなければならない"
        )
    return model.version_id
