"""封印の幅の取り込みの規則のコードを、ツールの版に結ぶテスト（D50 第6.3.1節）。

このテストが落ちたら、規則のコードが変わっている。次のどちらかをする:

1. **マスの数え方・欠けの扱い・補正の当て方など、合否か系列が変わる直し**: ツールの版
   （`app/spread_sealed.py` の `SPREAD_SEALED_TOOL`）と許可の定義
   （`configs/quality_checks/oanda_spread_sealed_accept.yaml`）の版を上げ、下の `PINNED_VERSION` と
   ハッシュを直す。許可の定義は、人間が PR の merge で承認し直す。
2. **動きが同じ直し**（注釈・整理）: 下のハッシュだけを直し、動きが同じと言える理由を PR に書く。

研究期間の表のツール（`tools/survey/spread_table.py`）か、値を決める共通のコード 7 ファイル
（そのツールの `SHARED_CODE`）のどれかを直したときも落ちる。数え方の比べのテスト
（`test_spread_sealed.py`）を新しいコードで通してから、`COMPARED_BY_VERSION` と
`app/spread_sealed.py` の `COMPARED_RESEARCH_TOOLS` を直す（PR 7 の 5 回目の答え 2 = A と、「表の
記録に共通のコードを残すか」の答え = A）。ツールと 7 ファイルのハッシュをまとめた 1 組を単位にする:

- 動きが同じ直し: 今の版の行に、新しい組を足す（前の組は消さない）。前の組で作った表も使える。
- ツールの版を上げる直し: 新しい版の行を作り、新しい組だけを書く。前の版の行の組は 1 つも写さない
  （写すと落ちる）。直す前の組で作った表は、作り直すまで取り込めない。取り込みの側だけの直しで版を
  上げたときは組が変わらないので、研究期間のツールのファイルに規則の版を書き足して新しい組にする。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import pytest

from odyssey_fx.app import spread_sealed as wiring
from odyssey_fx.common import trading_slot
from odyssey_fx.marketdata.application import spread_sealed_intake
from odyssey_fx.marketdata.domain import access, calendar
from odyssey_fx.marketdata.domain import spread_sealed as record
from tools.survey import spread_table as research_tool

#: ハッシュを固定したときのツールの版。
PINNED_VERSION: Final = "1"
#: 規則のコードのファイルと SHA-256。
PINNED: Final[tuple[tuple[ModuleType, str], ...]] = (
    # 欠けの扱い・観測の数え方・合否・週の選び方。
    (spread_sealed_intake, "72f1b2cb436e8ed365db2d7830b389b8a45fcdf5325fc52cf10b4c4ed1fac512"),
    # 必要な日数の式と、合否の記録の形。
    (record, "6a8e8251603ae36c675a59b329ded6866dc7b0efbdc824e5aea9c67679f1afd9"),
    # 分け方・補正の倍率・価格の刻みの選び方。
    (wiring, "8026fb6af17f0cdde185b73c0ddcd1602056d4f64674ed417d90de60db011bbd"),
    # 封印の期間の最初の週と、取引週の区切り。
    (access, "2c02171fd72f977291ddfc7d34879efa5e925a6776d5cdd3cf544166bdec3a59"),
    # 開場の時間。
    (calendar, "f20c6184c0847f019df7c8aab9a8235ec9c9430d428e6bac0b242112555d6af4"),
    # 時刻からマスを決める関数（研究期間の表のツールとエンジンも使う）。
    (trading_slot, "7389b7f4602f1a90d947219585c7d2579ae0e7b81e0cdbfb87a01912341cf2dc"),
)

#: 取り込みのツールの版ごとの、数え方を比べ済みの組（研究期間のツールと共通のコード 7 ファイルの
#: SHA-256）。前の版の行は消さない。
COMPARED_BY_VERSION: Final[dict[str, tuple[dict[str, Any], ...]]] = {
    "1": (
        {
            "tool_sha256": "191ff8cf520d99372eb668ec0785aa498173a1338f581ef1dac4a107cf4a0c90",
            "shared_code_sha256": {
                "tools/survey/tick_time_table.py": (
                    "cd1b55570fa5fffa625a3d0ab0dcff2dea2f91a26729560c33e3c1983434e25b"
                ),
                "src/odyssey_fx/marketdata/domain/time_rule.py": (
                    "32c4162676a74ce2c899c3fd2c519af5d87d1ca33062cff6a332dd9f98825059"
                ),
                "src/odyssey_fx/app/config/time_rules.py": (
                    "4aa9c1518016cf7f055278ffa74a84c0a345de6763927324ce8e7ba07d200671"
                ),
                "src/odyssey_fx/app/config/calendars.py": (
                    "88fa14776330e1d6dbdb2b4fb51d6e4a003ebbb5ecb316ae1b699216291eef3e"
                ),
                "src/odyssey_fx/marketdata/domain/calendar.py": (
                    "f20c6184c0847f019df7c8aab9a8235ec9c9430d428e6bac0b242112555d6af4"
                ),
                "src/odyssey_fx/app/config/symbols.py": (
                    "5fe9758eca28a84d7b3e72fc9cfae6c8a537542be4ad9f584c88388929ea840c"
                ),
                "src/odyssey_fx/common/trading_slot.py": (
                    "7389b7f4602f1a90d947219585c7d2579ae0e7b81e0cdbfb87a01912341cf2dc"
                ),
            },
        },
    ),
}


def digests(rows: tuple[dict[str, Any], ...]) -> frozenset[str]:
    found = [wiring.research_code_digest(row) for row in rows]
    assert None not in found
    return frozenset(item for item in found if item is not None)


def changed_files(today: dict[str, Any], latest: dict[str, Any]) -> list[str]:
    """最後に比べた組とハッシュが違うファイル（落ちたときに、どれを直したかを出す）。"""
    before, after = (
        {"tools/survey/spread_table.py": row["tool_sha256"], **row["shared_code_sha256"]}
        for row in (latest, today)
    )
    return sorted(name for name in before | after if before.get(name) != after.get(name))


def test_the_research_code_of_today_has_been_compared() -> None:
    today = research_tool.code_hashes()
    changed = changed_files(today, COMPARED_BY_VERSION[PINNED_VERSION][-1])
    assert wiring.research_code_digest(today) in wiring.COMPARED_RESEARCH_TOOLS, (
        f"中身が変わったファイル: {changed}\n今の組: {today}\n{__doc__}"
    )
    # 前の版の行を消す・書き換えると、前の組を残しても気づけない。1 から全部そろえる。
    every = {str(number) for number in range(1, int(PINNED_VERSION) + 1)}
    assert set(COMPARED_BY_VERSION) == every, __doc__
    assert digests(COMPARED_BY_VERSION[PINNED_VERSION]) == wiring.COMPARED_RESEARCH_TOOLS, __doc__


def test_the_shared_code_of_the_record_is_the_seven_files_the_human_was_told() -> None:
    # 名前と、ツールが実際に読み込んだファイルが同じ（別のファイルのハッシュを残さない）。
    root = Path(__file__).resolve().parents[3]
    assert set(research_tool.SHARED_CODE) == {
        "tools/survey/tick_time_table.py",
        "src/odyssey_fx/marketdata/domain/time_rule.py",
        "src/odyssey_fx/app/config/time_rules.py",
        "src/odyssey_fx/app/config/calendars.py",
        "src/odyssey_fx/app/config/symbols.py",
        "src/odyssey_fx/marketdata/domain/calendar.py",
        "src/odyssey_fx/common/trading_slot.py",
    }
    recorded = research_tool.code_hashes()["shared_code_sha256"]
    for name, module in research_tool.SHARED_CODE.items():
        assert module.__file__ is not None
        assert Path(module.__file__).resolve() == root / name
        assert recorded[name] == hashlib.sha256((root / name).read_bytes()).hexdigest()


def test_the_digest_of_a_set_changes_with_every_file_and_needs_the_record() -> None:
    code = {"tool_sha256": "a" * 64, "shared_code_sha256": {"x.py": "b" * 64, "y.py": "c" * 64}}
    others = [
        {**code, "tool_sha256": "d" * 64},
        {**code, "shared_code_sha256": {"x.py": "d" * 64, "y.py": "c" * 64}},
        {**code, "shared_code_sha256": {"x.py": "b" * 64}},
        {**code, "shared_code_sha256": {"x.py": "b" * 64, "z.py": "c" * 64}},
    ]
    values = [wiring.research_code_digest(item) for item in (code, *others)]
    assert None not in values
    assert len(set(values)) == len(values)
    # 記録に手がかりの欄や材料のハッシュが並んでいても、組の値は変わらない。
    assert wiring.research_code_digest({**code, "calendar": {}}) == values[0]
    for broken in ({"tool_sha256": "a" * 64}, {**code, "shared_code_sha256": {}}, {}):
        assert wiring.research_code_digest(broken) is None


def carried_over(compared: dict[str, frozenset[str]]) -> set[str]:
    """2 つ以上の版の行にある組（前の版の規則で作った表を、新しい規則に通してしまう物）。"""
    listed = [found for row in compared.values() for found in row]
    return {found for found in listed if listed.count(found) > 1}


def test_a_new_tool_version_never_accepts_a_table_of_the_old_rules() -> None:
    compared = {version: digests(rows) for version, rows in COMPARED_BY_VERSION.items()}
    assert not carried_over(compared), __doc__
    # 人工: 両方のツールを直して版を上げたのに、前の組を残した場合は見つかる。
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
