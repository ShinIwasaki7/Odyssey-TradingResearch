"""足の出来高 `Bar.volume` を読む所を固定する（D06 §10.5 の手順2b、D07 §4.4）。

出来高不明の足を止める検査は、戦略の入力の宣言だけを見る。約定・費用・リスクの規則や評価の指標が
出来高を直に読むようになると、その検査を通らない。だから、読む所をここに並べて固定する。

**このテストが落ちたら**: 足した所が戦略の入力の射影（`strategy/runtime/evaluator.py`）でないなら、
その規則も検査の対象にしてから、ここに足す。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

SRC: Final = Path(__file__).resolve().parents[2] / "src" / "odyssey_fx"

#: `volume` という属性を読んでよいモジュール。
READERS: Final = {
    "app/config/datasources.py",  # 列対応の宣言の列の名前（足の値ではない）
    "marketdata/application/aggregation.py",  # 上位足の合計
    "marketdata/application/integrity.py",  # 出来高 0 の連続区間の検査
    "marketdata/application/partition_digest.py",  # partition のダイジェスト
    "marketdata/domain/bar.py",  # 不変条件
    "strategy/runtime/evaluator.py",  # 宣言した項目への射影（手順2b の検査が見る入力）
}


def test_only_the_listed_modules_read_the_volume_of_a_bar() -> None:
    found = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute) and node.attr == "volume"
    }
    assert found == READERS
