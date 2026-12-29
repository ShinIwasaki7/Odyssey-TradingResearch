"""最終検証が使うスワップの後継の値の版の指し示し（D29-26 (a)【決定】、仮置き 160。実装 PR 2b-2）。

保存先は `configs/swap/sealed_successor.yaml`（版管理）。最終検証の run が使う後継の値の版（封印の
部分を足した版）の識別子を 1 つだけ書き、人間が PR の merge で承認する。最終検証のコマンドはこの
ファイルだけを読む（D29 §3.9.7）。値の版の中身の検査（承認済み・研究の期間の部分のダイジェスト・
封印の部分の最後の日）は、最終検証の計画の段が manifest だけで行う（`app.final_run`）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate

__all__ = [
    "SEALED_SUCCESSOR_PATH",
    "SEALED_SUCCESSOR_SCHEMA_VERSION",
    "load_sealed_successor",
]

#: 指し示しのファイルの保存先（リポジトリのルートディレクトリからの相対パス。D29-26 (a) の案の
#: 名前）。
SEALED_SUCCESSOR_PATH: Final = Path("configs") / "swap" / "sealed_successor.yaml"
#: この実装が読む形式版。
SEALED_SUCCESSOR_SCHEMA_VERSION: Final = 1

_HEX64: Final = re.compile(r"[0-9a-f]{64}")


class _SealedSuccessorModel(StrictModel):
    schema_version: int
    decision: str
    version_id: str


def load_sealed_successor(path: Path) -> str:
    """指し示しのファイルから後継の値の版の識別子（16 進 64 文字）を読む。

    ファイルが無い・形が違う・識別子の綴りが違うときは `ConfigError`（最終検証は封印を開く前に
    止まる。D29 仮置き 160）。
    """
    payload = load_yaml_mapping(path)
    model = validate(_SealedSuccessorModel, payload, path)
    require_schema_version(model.schema_version, SEALED_SUCCESSOR_SCHEMA_VERSION, path)
    if model.decision != "D29-26":
        raise ConfigError(f"{path}: `decision` は D29-26 でなければならない（D29-26 (a)）")
    if not _HEX64.fullmatch(model.version_id):
        raise ConfigError(
            f"{path}: `version_id` は値の版の識別子（小文字の 16 進 64 文字）でなければならない"
        )
    return model.version_id
