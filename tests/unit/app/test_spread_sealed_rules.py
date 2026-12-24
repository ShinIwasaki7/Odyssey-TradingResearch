"""封印の幅の取り込みの規則のコードを、道具の版に結ぶ試験（D50 第6.3.1節）。

この試験が落ちたら、規則のコードが変わっている。次のどちらかをする:

1. **マスの数え方・欠けの扱い・補正の当て方など、合否か系列が変わる直し**: 道具の版
   （`app/spread_sealed.py` の `SPREAD_SEALED_TOOL`）と許可の定義
   （`configs/quality_checks/oanda_spread_sealed_accept.yaml`）の版を上げ、下の `PINNED_VERSION` と
   ハッシュを直す。許可の定義は、人間が PR の merge で承認し直す。
2. **動きが同じ直し**（注釈・整理）: 下のハッシュだけを直し、動きが同じと言える理由を PR に書く。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import ModuleType
from typing import Final

import pytest

from odyssey_fx.app import spread_sealed as wiring
from odyssey_fx.common import trading_slot
from odyssey_fx.marketdata.application import spread_sealed_intake
from odyssey_fx.marketdata.domain import spread_sealed as record

#: ハッシュを固定したときの道具の版。
PINNED_VERSION: Final = "1"
#: 規則のコードのファイルと SHA-256。
PINNED: Final[tuple[tuple[ModuleType, str], ...]] = (
    # 欠けの扱い・観測の数え方・合否・週の選び方。
    (spread_sealed_intake, "72f1b2cb436e8ed365db2d7830b389b8a45fcdf5325fc52cf10b4c4ed1fac512"),
    # 必要な日数の式と、合否の記録の形。
    (record, "6a8e8251603ae36c675a59b329ded6866dc7b0efbdc824e5aea9c67679f1afd9"),
    # 分け方・補正の倍率・価格の刻みの選び方。
    (wiring, "b1bfb0d1bd842282fc2aa64ac02a4f8c4fb5b08d06600c319058dc0bddf53f68"),
    # 時刻からマスを決める関数（研究期間の表の道具とエンジンも使う）。
    (trading_slot, "7389b7f4602f1a90d947219585c7d2579ae0e7b81e0cdbfb87a01912341cf2dc"),
)


def test_the_pinned_version_is_the_version_of_the_tool() -> None:
    assert wiring.SPREAD_SEALED_TOOL.version == PINNED_VERSION, __doc__


@pytest.mark.parametrize(("module", "expected"), PINNED, ids=lambda x: getattr(x, "__name__", ""))
def test_the_rule_code_changes_only_with_a_decision_on_the_tool_version(
    module: ModuleType, expected: str
) -> None:
    assert module.__file__ is not None
    found = hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    assert found == expected, f"{module.__name__} の中身が変わった。\n{__doc__}"
