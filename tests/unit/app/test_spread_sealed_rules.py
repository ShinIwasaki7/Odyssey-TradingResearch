"""封印の幅の取り込みの規則のコードを、道具の版に結ぶ試験（D50 第6.3.1節）。

この試験が落ちたら、規則のコードが変わっている。次のどちらかをする:

1. **マスの数え方・欠けの扱い・補正の当て方など、合否か系列が変わる直し**: 道具の版
   （`app/spread_sealed.py` の `SPREAD_SEALED_TOOL`）と許可の定義
   （`configs/quality_checks/oanda_spread_sealed_accept.yaml`）の版を上げ、下の `PINNED_VERSION` と
   ハッシュを直す。許可の定義は、人間が PR の merge で承認し直す。
2. **動きが同じ直し**（注釈・整理）: 下のハッシュだけを直し、動きが同じと言える理由を PR に書く。

研究期間の表の道具（`tools/survey/spread_table.py`）を直したときも落ちる。数え方の比べの試験
（`test_spread_sealed.py`）を新しい道具で通してから、`COMPARED_BY_VERSION` と
`app/spread_sealed.py` の `COMPARED_RESEARCH_TOOLS` を直す（5 回目の答え 2 = A）:

- 動きが同じ直し: 今の版の行に、新しい道具のハッシュを足す。前の道具で作った表も使える。
- 道具の版を上げる直し: 新しい版の行を作り、新しい道具のハッシュだけを書く。前の版の行のハッシュは
  1 つも写さない（写すと落ちる）。直す前の道具で作った表は、作り直すまで取り込めない。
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
from odyssey_fx.marketdata.domain import access, calendar
from odyssey_fx.marketdata.domain import spread_sealed as record
from tools.survey import spread_table as research_tool

#: ハッシュを固定したときの道具の版。
PINNED_VERSION: Final = "1"
#: 規則のコードのファイルと SHA-256。
PINNED: Final[tuple[tuple[ModuleType, str], ...]] = (
    # 欠けの扱い・観測の数え方・合否・週の選び方。
    (spread_sealed_intake, "72f1b2cb436e8ed365db2d7830b389b8a45fcdf5325fc52cf10b4c4ed1fac512"),
    # 必要な日数の式と、合否の記録の形。
    (record, "6a8e8251603ae36c675a59b329ded6866dc7b0efbdc824e5aea9c67679f1afd9"),
    # 分け方・補正の倍率・価格の刻みの選び方。
    (wiring, "ca02c2acc2449dda835823d7be188ba6b867c95a02e636c08aa8adaeeb5b631b"),
    # 封印の期間の最初の週と、取引週の区切り。
    (access, "2c02171fd72f977291ddfc7d34879efa5e925a6776d5cdd3cf544166bdec3a59"),
    # 開場の時間。
    (calendar, "f20c6184c0847f019df7c8aab9a8235ec9c9430d428e6bac0b242112555d6af4"),
    # 時刻からマスを決める関数（研究期間の表の道具とエンジンも使う）。
    (trading_slot, "7389b7f4602f1a90d947219585c7d2579ae0e7b81e0cdbfb87a01912341cf2dc"),
)

#: 取り込みの道具の版ごとの、数え方を比べ済みの研究期間の道具の SHA-256。前の版の行は消さない。
COMPARED_BY_VERSION: Final[dict[str, frozenset[str]]] = {
    "1": frozenset({"5de87d61b364740763c9edc97a9c89bf0cc04cf76b058d3de776b660d41fa40f"}),
}


def test_the_research_tool_of_today_has_been_compared() -> None:
    assert research_tool.__file__ is not None
    today = hashlib.sha256(Path(research_tool.__file__).read_bytes()).hexdigest()
    assert today in wiring.COMPARED_RESEARCH_TOOLS, __doc__
    # 前の版の行を消す・書き換えると、前の道具のハッシュを残しても気づけない。1 から全部そろえる。
    every = {str(number) for number in range(1, int(PINNED_VERSION) + 1)}
    assert set(COMPARED_BY_VERSION) == every, __doc__
    assert COMPARED_BY_VERSION[PINNED_VERSION] == wiring.COMPARED_RESEARCH_TOOLS, __doc__


def carried_over(compared: dict[str, frozenset[str]]) -> set[str]:
    """2 つ以上の版の行にあるハッシュ（前の版の規則で作った表を、新しい規則に通してしまう物）。"""
    listed = [found for row in compared.values() for found in row]
    return {found for found in listed if listed.count(found) > 1}


def test_a_new_tool_version_never_accepts_a_table_of_the_old_rules() -> None:
    assert not carried_over(COMPARED_BY_VERSION), __doc__
    # 人工: 両方の道具を直して版を上げたのに、前の道具のハッシュを残した場合は見つかる。
    assert carried_over({"1": frozenset({"old"}), "2": frozenset({"old", "new"})}) == {"old"}


def test_the_pinned_version_is_the_version_of_the_tool() -> None:
    assert wiring.SPREAD_SEALED_TOOL.version == PINNED_VERSION, __doc__


@pytest.mark.parametrize(("module", "expected"), PINNED, ids=lambda x: getattr(x, "__name__", ""))
def test_the_rule_code_changes_only_with_a_decision_on_the_tool_version(
    module: ModuleType, expected: str
) -> None:
    assert module.__file__ is not None
    found = hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    assert found == expected, f"{module.__name__} の中身が変わった。\n{__doc__}"
