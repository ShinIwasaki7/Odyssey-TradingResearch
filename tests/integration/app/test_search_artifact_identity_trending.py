"""探索の固定値を、取引が起きる人工データで強める（D35 §4.3 の PR 1-5。PR 1-2 の固定値の薄さへの
決定 A）。

PR 1-2 のテスト（`test_search_artifact_identity.py`）の人工データ（T02 の値）では、取引が全体で 1 件
しか起きず、検証区間の取引が 0 件で、損益の金額は 0 しか出ず、スワップの計上は 0 の形だけが固定
されていた。本テストは、**PR 1-2 の場面と期待値を残したまま**、同じ場面を、取引が起きる人工の
価格表（`trending_bars`）で通した固定値を足す。期待値は `tests/golden/search/expected_trending/`
（ファイル名は PR 1-2 と同じ `search_<場面>.json` と `search_<場面>_report.md`）。

固定の仕組み（場面・比べ方・差し替えた値と外した値の一覧）は PR 1-2 の決定のままで、場面の実行と
観測は PR 1-2 のテストの `_observe_all` をそのまま使う（`SUBSTITUTED`・`EXCLUDED` も同じ）。
違うのは、作業場が受け入れる素の足の 4 本値だけである。作業場の組み立て
（`t02_workspace.build_workspace` と `install_candidate`）が読む素の足の関数
`raw_bars`・`sealed_raw_bars` を、観測の間だけ `trending_bars` を当てた版に差し替える。
足の区間・系列・出来高・利用可能時刻・来歴は T02 の足の
まま（区間の数も同じ）で、4 本値だけが変わる。

人工の価格表（`trending_bars`）:

- 15 分ごとに `STEP`（0.004）ずつ上がる直線（起点は T02 の生成区間の始まり `2014-09-30T22:00Z` の
  `START` 140.000）。足の始値は始まりの時刻の値、終値は終わりの時刻の値、高値は終値、安値は始値。
- 起点からの日数が偶数の日の `00:15Z` を含む足（1 時間足と 15 分足）だけ、安値を `00:15Z` の値から
  `DIP`（0.600）下げた「ひげ」にする。日足は受入れが 1 時間足から集約する（T02 と同じ）。

この形で、検証戦略 B は毎日の最初の 1 時間足で前日の高値を上抜けて入り、ひげの日に損切りで出る。
ひげの直前に入った取引は負け、前のひげの翌日に入って取引日の終わり（NY17）をまたいだ取引は勝ち
（スワップを計上する場面では 0 でないスワップが付く）になる。値の意味はテストの対象ではなく、強めた
固定値に次の 3 つが入っていることを、**期待値のファイルの中の件数と有無**で確かめる（D35 の PR 1-5
の完了条件）:

1. 検証区間に取引が入る（fold ごとの検証区間の取引件数が 1 件以上、合計 2 件以上）。
2. 0 でない損益の金額が報告に出る（fold ごとの純損益が 0 でない。第 5 版以上の報告では勝ちの合計
   と負けの合計がどちらも 0 でない）。
3. 研究ポリシーの第 6 版の場面で、0 でないスワップの計上が報告に出る（スワップの合計と付与の回数が
   0 でない）。

人工データだけを使う（実価格・成績は読まない）。
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.common.money import Price
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.series import SeriesId
from tests.fixtures.acceptance import t02_workspace
from tests.fixtures.acceptance.t02_run import raw_bars
from tests.fixtures.strategy.strategy_b import HOURLY_SERIES, M15_SERIES
from tests.integration.app.test_search_artifact_identity import (
    _MIXED_NOTE,
    FIXED,
    SCENE_MARKS,
    _observe_all,
    _Observed,
    _tree_problems,
)

GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden/search/expected_trending"

#: 人工の価格表の値（モジュールの説明。人工の値で、実価格ではない）。
ORIGIN: Final = datetime(2014, 9, 30, 22, tzinfo=UTC)
START: Final = Decimal("140.000")
STEP: Final = Decimal("0.004")
DIP: Final = Decimal("0.600")
#: ひげの時刻（UTC の 00:15）と間隔（起点からの日数が偶数の日）。
_DIP_AT: Final = timedelta(minutes=15)
_DIP_EVERY_DAYS: Final = 2
#: 作業場が原 CSV に書く素の系列（日足は受入れが 1 時間足から集約する）。
RAW_SERIES: Final = (HOURLY_SERIES, M15_SERIES)


# --- 人工の価格表 -----------------------------------------------------------------------------


def _level(moment: datetime) -> Decimal:
    """起点から 15 分ごとに `STEP` ずつ上がる直線の値。"""
    return START + STEP * ((moment - ORIGIN) // timedelta(minutes=15))


def _dip_low(start: datetime, end: datetime) -> Decimal | None:
    """足の区間がひげの時刻を含むならひげの安値、含まないなら None。"""
    mark = datetime(start.year, start.month, start.day, tzinfo=UTC) + _DIP_AT
    if start <= mark < end and (mark - ORIGIN).days % _DIP_EVERY_DAYS == 0:
        return _level(mark) - DIP
    return None


def _repriced(bar: Bar) -> Bar:
    start, end = bar.interval.start.value, bar.interval.end.value
    opening, closing = _level(start), _level(end)
    dip = _dip_low(start, end)
    return replace(
        bar,
        open=Price(opening),
        high=Price(closing),
        low=Price(opening if dip is None else dip),
        close=Price(closing),
    )


def trending_bars(made: Mapping[SeriesId, Sequence[Bar]]) -> dict[SeriesId, tuple[Bar, ...]]:
    """T02 の素の足（1 時間足・15 分足）の 4 本値だけを人工の価格表に置き換える。"""
    return {series: tuple(_repriced(bar) for bar in made[series]) for series in RAW_SERIES}


# --- 観測 -------------------------------------------------------------------------------------


@contextmanager
def trending_workspaces() -> Iterator[None]:
    """この中で組み立てる T02 の作業場の素の足を、`trending_bars` に差し替える。"""
    sealed = t02_workspace.sealed_raw_bars
    with pytest.MonkeyPatch.context() as patch:
        # 作業場の組み立てが読む名前を差し替える（名前が無くなれば setattr が落ちる）。
        patch.setattr(t02_workspace, "raw_bars", lambda: trending_bars(raw_bars()))
        patch.setattr(t02_workspace, "sealed_raw_bars", lambda: trending_bars(sealed()))
        yield


def _observe_trending(root: Path) -> dict[str, _Observed]:
    """作業場の素の足を `trending_bars` に差し替えて、PR 1-2 の全場面を通して観測する。"""
    with trending_workspaces():
        return _observe_all(root)


@pytest.fixture(scope="module")
def observed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, _Observed]:
    return _observe_trending(tmp_path_factory.mktemp("search-artifacts-trending"))


def test_the_price_table_has_dips_and_keeps_the_t02_intervals() -> None:
    """人工の価格表が T02 の足の区間を保ち、ひげの足を持つ（場面の前提の検査）。"""
    made = raw_bars()
    priced = trending_bars(made)
    for series in RAW_SERIES:
        assert [bar.interval for bar in priced[series]] == [bar.interval for bar in made[series]]
        assert any(bar.low.value < bar.open.value for bar in priced[series]), series


# --- 期待値との比較（PR 1-2 と同じ比べ方） ------------------------------------------------------


def _golden_text(name: str) -> str:
    return (GOLDEN / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", FIXED)
def test_the_version_directory_and_the_ledger_match_the_golden(
    name: str, observed: dict[str, _Observed]
) -> None:
    """版のディレクトリの全ファイルと試行台帳が期待値（`search_<場面>.json`）と同じ。"""
    seen = observed[name].golden()
    expected: dict[str, object] = json.loads(_golden_text(f"search_{name}.json"))
    if seen == expected:
        return
    lines = [f"探索の実験の保存物が期待値（expected_trending/search_{name}.json）と違う:"]
    lines += _tree_problems(seen, expected)
    lines.append("観測値:")
    lines.append(json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True))
    pytest.fail("\n".join(lines))


@pytest.mark.parametrize("name", FIXED)
def test_the_report_matches_the_golden_text(name: str, observed: dict[str, _Observed]) -> None:
    """探索の報告 `report.md` の全文が期待値（`search_<場面>_report.md`）とバイト列で同じ。"""
    seen = observed[name].report
    expected = (GOLDEN / f"search_{name}_report.md").read_bytes()
    if seen == expected:
        return
    diff = difflib.unified_diff(
        expected.decode("utf-8").splitlines(),
        seen.decode("utf-8").splitlines(),
        fromfile=f"expected_trending/search_{name}_report.md",
        tofile="observed",
        lineterm="",
    )
    pytest.fail("探索の報告の全文が期待値と違う:\n" + "\n".join(diff))


@pytest.mark.parametrize("name", FIXED)
def test_each_scene_is_the_scene_it_names(name: str, observed: dict[str, _Observed]) -> None:
    """報告の文から、場面が名前どおりの場面であることを確かめる（PR 1-2 と同じ文。値は見ない）。"""
    text = observed[name].report.decode("utf-8")
    assert [mark for mark in SCENE_MARKS[name] if mark not in text] == [], name
    assert (_MIXED_NOTE in text) is (name == "v6_swap_mixed"), name


# --- 強めた固定値に 3 つが入っていること（期待値のファイルの件数と有無） -----------------------

#: fold ごとの取引件数と純損益の表に値が入る場面（事前検査で止めた探索と途中停止は表を持たず、
#: 事後検査の失敗は選んだ試行が無いので「候補なし」になる）。
TRADING: Final = ("v3", "v4", "v5", "v6_swap", "v6_swap_mixed")
#: 勝ちの合計と負けの合計の表（研究ポリシーの第 5 版以上の報告だけが持つ）。
WIN_LOSS: Final = ("v5", "v6_swap", "v6_swap_mixed")
#: スワップを計上する場面（研究ポリシーの第 6 版）。
SWAP: Final = ("v6_swap", "v6_swap_mixed")

_FOLD_HEADER: Final = "| fold | 検証の日数 | 取引件数 | 純損益（NET_PROFIT） |"
_WIN_LOSS_HEADER: Final = "| 勝ちの合計 W | 負けの合計の絶対値 L |"
_SWAP_CELL: Final = (
    "| スワップの合計・付与の回数・仮定付きの付与の回数（完了取引。費用の合計には入れない） | "
)
_SWAP_VALUE: Final = re.compile(r"^(-?[0-9.]+)・([0-9]+) 回・")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _rows_after(text: str, header: str) -> Iterator[list[str]]:
    """`header` で始まる表（報告の中のすべての出現）の本体の行をセルに分けて返す。"""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.startswith(header):
            continue
        for body in lines[index + 2 :]:  # 見出しと区切りの行を飛ばす
            if not body.startswith("|"):
                break
            yield _cells(body)


@pytest.mark.parametrize("name", TRADING)
def test_the_golden_has_trades_in_the_validation_folds(name: str) -> None:
    """(1) 期待値の報告で、fold ごとの検証区間の取引件数が 1 件以上、合計 2 件以上。"""
    rows = list(_rows_after(_golden_text(f"search_{name}_report.md"), _FOLD_HEADER))
    assert rows, name
    # 標準の組の表の行（fold 0・1 が 1 行ずつ）。取引が無い fold は「無取引」。
    counts = [int(row[2]) if row[2].isdigit() else 0 for row in rows]
    assert len(counts) == 2 and min(counts) >= 1 and sum(counts) >= 2, (name, counts)


@pytest.mark.parametrize("name", TRADING)
def test_the_golden_has_nonzero_profits(name: str) -> None:
    """(2) 期待値の報告で、fold ごとの純損益の金額が 0 でない。"""
    rows = list(_rows_after(_golden_text(f"search_{name}_report.md"), _FOLD_HEADER))
    amounts = [Decimal(row[3].removesuffix(" JPY")) for row in rows]
    assert amounts and all(amount != 0 for amount in amounts), (name, amounts)


@pytest.mark.parametrize("name", WIN_LOSS)
def test_the_golden_has_both_wins_and_losses(name: str) -> None:
    """(2) 第 5 版以上の期待値の報告で、経路の勝ちの合計と負けの合計がどちらも 0 でない。"""
    rows = list(_rows_after(_golden_text(f"search_{name}_report.md"), _WIN_LOSS_HEADER))
    assert rows, name
    assert all(Decimal(row[0]) > 0 and Decimal(row[1]) > 0 for row in rows), (name, rows)


@pytest.mark.parametrize("name", SWAP)
def test_the_golden_has_nonzero_swap(name: str) -> None:
    """(3) 第 6 版の期待値の報告で、スワップの合計と付与の回数がどの行でも 0 でない。"""
    values = [
        line.split(_SWAP_CELL, 1)[1]
        for line in _golden_text(f"search_{name}_report.md").splitlines()
        if _SWAP_CELL in line
    ]
    assert values, name
    for value in values:
        match = _SWAP_VALUE.match(value)
        assert match is not None, (name, value)
        assert Decimal(match.group(1)) != 0 and int(match.group(2)) > 0, (name, value)
