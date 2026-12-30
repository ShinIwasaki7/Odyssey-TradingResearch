"""高速化の守りのテスト（D65 第5.5節の表の 1〜3 行目）が使う、MT5 経路の人工の場面と比べ方。

場面は 3 つ。どれも人工の 1 分足から受け入れ・承認した snapshot と、作業場の実験設定を作る。

- `build_pullback`: 部品 16 の押し目買いの戦略（`tests/fixtures/strategy/pullback_path.py`）の
  単一の実験。値動きは `PATH_A`（11 回目の押しで買い、4 時間足が押し安値を割って手仕舞う）。
- `build_history_resets`: 検証戦略 A の単一の実験。1 時間足が 1 本まるごと無記録の足を 5 か所・
  6 本置き、準備のやり直しの表（表22 `HISTORY_RESETS`）に行が出る。
- `build_search`: 検証戦略 B の小さな探索（2 試行 × 2 fold）。標準の組と候補の組で snapshot の
  中身が違う。`build_converted_search` は、その EURUSD の形（円に直す足と、遅れて届く足がある）。

無記録の足を窓の中に置くのは、窓の読み取りと表22 の計算の直し（D65 第3.1節の 1・2・5）が、
「無記録の足が無い窓」と「ある窓」で道を分けるためである。どちらの道も通る場面にしてある。

値はすべて人工（実データ・成績ではない。2024-01-01 以降の相場の値でもない）。
"""

from __future__ import annotations

import io
import json
import re
import shutil
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant
from tests.fixtures.acceptance.t02_workspace import SNAPSHOT_PLACEHOLDER
from tests.fixtures.backtest.harness import CODE_DIGEST, ENV_DIGEST
from tests.fixtures.evaluation.search_experiments import (
    BASE_EXPERIMENT,
    install_policy_v3,
    write_search_experiment,
)
from tests.fixtures.mt5 import conversion_workspace as conversion
from tests.fixtures.mt5 import market as m5
from tests.fixtures.mt5.workspace import REPO_ROOT, Mt5Workspace, build_mt5_workspace
from tests.fixtures.strategy import pullback_path as pp
from tests.fixtures.synthetic import market

__all__ = [
    "NOT_COMPARED",
    "SEARCH_EXPERIMENT_ID",
    "SearchWorkspace",
    "build_history_resets",
    "build_pullback",
    "PARALLEL_LENGTHS",
    "build_converted_search",
    "build_search",
    "first_search_hour",
    "fixed_fingerprints",
    "run_command",
    "tree_difference",
    "without_run_records",
]

_CALENDAR: Final = market.calendar()
#: 1 時間足の番号 0 から順の始まりの時刻（週末を除く。番号 0 は 2025-12-07 の週の始まり）。
_STARTS: Final = pp.hour_starts(_CALENDAR)


def _earlier(shift: timedelta) -> tuple[UtcTime, ...]:
    """1 時間足の始まりの時刻を `shift`（週の整数倍）だけ前へずらした並び。

    足の終わりを、取得の要求の月の終わりに寄せるために使う。月の残りはぜんぶ無記録の足になり、
    表22 の計算が、戻らない窓の分だけ月の終わりまで続くためである（テストの時間を短くする）。
    """
    return tuple(start - shift for start in _STARTS)


def _prices(
    path: pp.PricePath, shift: timedelta = timedelta(0)
) -> dict[UtcTime, tuple[str, str, str, str]]:
    """`path` の 1 分足の 4 値（時刻は `_earlier(shift)` に合わせる）。"""
    return {moment - shift: values for moment, values in pp.minute_prices(_CALENDAR, path).items()}


def _part_of_hour(starts: Sequence[UtcTime], hour: int, start: int, end: int) -> Interval:
    """1 時間足 `hour` の始まりから `start` 分〜`end` 分の区間。"""
    return Interval(
        start=starts[hour] + timedelta(minutes=start), end=starts[hour] + timedelta(minutes=end)
    )


def _edit(path: Path, *replacements: tuple[str, str]) -> None:
    """作業場のファイルの文を差し替える（どれもちょうど 1 か所にあることを確かめる）。"""
    text = path.read_text(encoding="utf-8")
    for old, new in replacements:
        assert text.count(old) == 1, f"{path}: {old!r} が {text.count(old)} か所ある"
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


# --- 場面 1: 部品 16 の戦略の単一の実験 --------------------------------------------------------

#: run の区間（1 時間足の番号）。入り（880）と手仕舞い（979 の足の確定）を含む最小に近い長さ。
_PULLBACK_RUN: Final = (872, 986)
#: 足を作る区間の始まり。一番長い窓（4 時間足 180 本 = 720 時間）が run の始まりで満ちる。
_PULLBACK_DATA: Final = 144
_PULLBACK_SHIFT: Final = timedelta(weeks=1)
_PULLBACK_STARTS: Final = _earlier(_PULLBACK_SHIFT)
#: 無記録の分。どれも取引の成否を変えない所に置く:
#: - 854 の 15 分足 1 本: run の始まりより前の無記録が、run の中（15 分足の窓 96 本）まで効く。
#: - 890 の 2 分: 建玉がある間の再開（`RESUMPTIONS`）。足は無くならない。
#: - 983 の 1 時間足 1 本: 手仕舞いの後。1 時間足の窓 56 本・240 本は、データの終わりまで戻らない。
_PULLBACK_UNRECORDED: Final = (
    _part_of_hour(_PULLBACK_STARTS, 854, 15, 30),
    _part_of_hour(_PULLBACK_STARTS, 890, 34, 36),
    _part_of_hour(_PULLBACK_STARTS, 983, 0, 60),
)


def build_pullback(root: Path) -> Mt5Workspace:
    """部品 16 の戦略の作業場（戦略の宣言は D36 §8.1 の配線・窓の本数のまま）。"""
    starts = _PULLBACK_STARTS
    workspace = build_mt5_workspace(
        root,
        data=Interval(start=starts[_PULLBACK_DATA], end=starts[len(pp.PATH_A.hours)]),
        run=Interval(start=starts[_PULLBACK_RUN[0]], end=starts[_PULLBACK_RUN[1]]),
        unrecorded=_PULLBACK_UNRECORDED,
        prices=_prices(pp.PATH_A, _PULLBACK_SHIFT),
        months=((2025, 12), (2026, 1)),
    )
    strategy = "configs/strategies/pullback_check_v1.yaml"
    (workspace.repo / strategy).write_bytes(pp.strategy_document())
    _edit(workspace.experiment, ("configs/strategies/strategy_a_v1.yaml", strategy))
    return workspace


# --- 場面 2: 準備のやり直しの表に行が出る単一の実験 --------------------------------------------

_UP: Final[pp.Hour] = (10, 10, 10, 10)
_DOWN: Final[pp.Hour] = (-10, -10, -10, -10)


def _resets_path() -> pp.PricePath:
    """窓 20 本の高値を 1 回上抜ける値動き（178 本。週末を 1 回またぐ）。"""
    path = pp.PricePath()
    for _ in range(7):
        path.add(_UP, 6).add(_DOWN, 6)
    path.add(_UP, 6).add(_DOWN, 2).add(_UP, 4)
    path.add(_UP, 8).add(_DOWN, 4).add(_UP, 16)
    for _ in range(9):
        path.add(_DOWN, 3).add(_UP, 3)
    return path


_RESETS_PATH: Final = _resets_path()
_RESETS_RUN: Final = (40, 150)
#: 無記録の分（1 時間足の番号）。30 = run の始まりより前から効く、60・61 = 2 本続き、
#: 97 の 2 分 = 建玉がある間の再開、119 = 週末の直前の 1 本（準備不足が週末をまたぐ）、
#: 148 = 戻るのが run の終わりより後。
_RESETS_UNRECORDED: Final = (
    _part_of_hour(_STARTS, 30, 0, 60),
    _part_of_hour(_STARTS, 60, 0, 120),
    _part_of_hour(_STARTS, 97, 34, 36),
    _part_of_hour(_STARTS, 119, 0, 60),
    _part_of_hour(_STARTS, 148, 0, 60),
)
#: 遅れて届く足: 無記録の足 61（準備不足になる時刻が遅れる）と、その次の足 62（戻る時刻が遅れる）。
_RESETS_DELAYS: Final = ((61, "150m"), (62, "150m"))


def build_history_resets(
    root: Path, delays: Sequence[tuple[int, str]] = _RESETS_DELAYS
) -> Mt5Workspace:
    """1 時間足が 1 本まるごと無記録の足と、遅れて届く足がある、検証戦略 A の作業場。

    `delays` は、遅れて届く 1 時間足の番号と遅れ。
    """
    workspace = build_mt5_workspace(
        root,
        data=pp.data_for(_RESETS_PATH),
        run=Interval(start=_STARTS[_RESETS_RUN[0]], end=_STARTS[_RESETS_RUN[1]]),
        unrecorded=_RESETS_UNRECORDED,
        prices=_prices(_RESETS_PATH),
    )
    evaluation = "evaluation: {metric_set_version: 2}\n"
    rules = "".join(
        '    - {kind: "INJECTED_BAR_DELAY", series: "USDJPY/1h/bid",'
        f' bar_start: "{_STARTS[hour]}", delay: "{delay}"}}\n'
        for hour, delay in delays
    )
    _edit(
        workspace.experiment,
        (
            evaluation,
            'delay_scenario:\n  id: "h1_two_bars_late"\n  version: 1\n  rules:\n'
            f"{rules}\n{evaluation}",
        ),
    )
    return workspace


# --- 場面 3: 標準と候補でデータの版が違う、1 分足の小さな探索 ----------------------------------

SEARCH_EXPERIMENT_ID: Final = "mt5_guard_search"
_DAY_HOURS: Final = 24
#: 評価範囲は研究期間（2024 年より前）に置く決まり（D09 §6.1 の検査6）なので、人工の時刻を
#: 155 週前（同じ曜日・同じ冬時間）へずらす。足は 2022-12-20 の火曜の NY 17 時から 12 月 29 日まで。
_SEARCH_SHIFT: Final = timedelta(weeks=155)
_SEARCH_STARTS: Final = _earlier(_SEARCH_SHIFT)
#: 足の始まりと評価範囲の始まり（1 時間足の番号。番号 0 は日曜の NY 17 時）。日足の窓 4 本（週末を
#: またぐ）が範囲の始まりちょうどで満ち、1 日目から買いの条件が成り立つ。
_SEARCH_DATA: Final = 2 * _DAY_HOURS
_SEARCH_FIRST: Final = 6 * _DAY_HOURS
_SEARCH_DAYS: Final = 3
#: 無記録の分（評価範囲の始まりからの 1 時間足の番号と分）。−12 = 範囲の始まりより前から効く、
#: 14 の 2 分 = 1 日目の建玉がある間の再開、39 = 2 日目の建玉がある間に 1 本まるごと無くなる。
_SEARCH_HOLES: Final = ((-12, 0, 60), (14, 34, 36), (39, 0, 60))
#: 人工の時刻の規則の表の対象の期間。
_SEARCH_COVERAGE: Final = ("2022-11-27", "2023-01-29")


def first_search_hour(hour: int) -> UtcTime:
    """探索の評価範囲の始まりから数えた 1 時間足 `hour` の始まり。"""
    return _SEARCH_STARTS[_SEARCH_FIRST + hour]


def _search_path() -> pp.PricePath:
    """毎日、前の日の高値を 1 回上抜け、その後に損切りの水準まで下がる値動き。

    長さは評価範囲の終わりの 2 時間後まで（最後の足の確定の分の余裕）。
    """
    path = pp.PricePath()
    for _ in range(_SEARCH_FIRST // _DAY_HOURS + _SEARCH_DAYS):
        path.add(_UP, 13).add(_DOWN, 11)
    return path.add(_UP, 2)


@dataclass(frozen=True)
class SearchWorkspace:
    """2 つの組の snapshot を持つ作業場と、探索の実験設定。"""

    repo: Path
    experiment: Path
    standard: str
    candidate: str

    @property
    def ledger(self) -> Path:
        return self.repo / "research/trial_ledger.jsonl"

    def empty_ledger(self) -> None:
        """試行台帳を空にする（空のファイルは要る。D09 §10.12.2 の L0）。"""
        self.ledger.write_bytes(b"")

    def run_argv(self, out: Path, variant_mode: str) -> list[str]:
        return [
            "experiment",
            "run",
            "--experiment",
            str(self.experiment),
            "--snapshots",
            str(self.repo / "data/snapshots"),
            "--out",
            str(out),
            "--repo-root",
            str(self.repo),
            "--variant-mode",
            variant_mode,
        ]


def _search_snapshot(
    root: Path,
    path: pp.PricePath,
    *,
    hours_earlier: int,
    variant: TimeRuleVariant,
    rule_pairs: tuple[str, ...] | None,
) -> Mt5Workspace:
    """探索の組 1 つぶんの snapshot を受け入れて承認した作業場。"""
    starts = _SEARCH_STARTS
    first = _SEARCH_FIRST
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(m5, "build_pending", partial(m5.build_pending, variant=variant))
        return build_mt5_workspace(
            root,
            data=Interval(start=starts[_SEARCH_DATA], end=starts[len(path.hours)]),
            run=Interval(start=starts[first], end=starts[first + _SEARCH_DAYS * _DAY_HOURS]),
            unrecorded=_search_unrecorded(hours_earlier),
            prices=_prices(path, _SEARCH_SHIFT),
            rule_coverage=_SEARCH_COVERAGE,
            rule_pairs=rule_pairs,
        )


def _search_unrecorded(hours_earlier: int) -> tuple[Interval, ...]:
    return tuple(
        _part_of_hour(_SEARCH_STARTS, _SEARCH_FIRST + hour - hours_earlier, start, end)
        for hour, start, end in _SEARCH_HOLES
    )


def _an_hour_earlier(path: pp.PricePath) -> pp.PricePath:
    """同じ値動きを 1 時間早めたもの（候補の組の足）。"""
    return pp.PricePath(hours=[*path.hours[1:], _DOWN])


#: 並列で実行する場面の、選定の区間と検証の区間の長さ（端数の fold を入れて 3 fold）。`build_search`
#: の既定は、検証の区間が別の fold の選定の区間と同じなので、
#: 並列を頼んでも順番で実行される（D68 第3.2節
#: の 4）。既定の 2 つの検証の区間はそのまま残り、閉じた取引がある。
PARALLEL_LENGTHS: Final = ("18h", "1d")


def build_search(
    root: Path,
    *,
    lengths: tuple[str, str] = ("1d", "1d"),
    rule_pairs: tuple[str, ...] | None = None,
    meets: bool = False,
) -> SearchWorkspace:
    """探索の作業場。候補の組の足は、標準の組と同じ値動きを 1 時間早めたもの。

    時刻の規則の候補（同じ記録を 1 時間ずらして読む）をまねる。値も無記録の足も変わるので、
    片方の組の足をもう片方で使うと、必ず保存物が変わる。`meets` なら、標準の組が条件をすべて
    満たし、候補の組も計算する（既定では計算しない。D68 §3.1）。
    """
    path = _search_path()
    standard = _search_snapshot(
        root / "standard",
        path,
        hours_earlier=0,
        variant=TimeRuleVariant.STANDARD,
        rule_pairs=rule_pairs,
    )
    candidate = _search_snapshot(
        root / "candidate",
        _an_hour_earlier(path),
        hours_earlier=1,
        variant=TimeRuleVariant.CANDIDATE,
        rule_pairs=rule_pairs,
    )
    repo = standard.repo
    shutil.copytree(
        candidate.snapshots / candidate.snapshot_id, standard.snapshots / candidate.snapshot_id
    )
    strategy = "configs/strategies/strategy_b_v1.yaml"
    for name in (strategy, BASE_EXPERIMENT):
        (repo / name).write_bytes((REPO_ROOT / name).read_bytes())
    # 日足の指数移動平均だけ、期間 2・窓 4 本に縮める（人工の 1 分足を 7 日あまりで済ませる）。
    daily = (
        '      period: {{type: "INT", value: {0}}}\n'
        '      window_bars: {{type: "INT", value: {1}}}\n'
        '    triggers:\n      - {{name: "d1"'
    )
    _edit(repo / strategy, (daily.format(20, 60), daily.format(2, 4)))
    levels = 'resolution_hierarchy:\n  - "USDJPY/15m/bid"\n'
    _edit(
        repo / BASE_EXPERIMENT,
        (SNAPSHOT_PLACEHOLDER, standard.snapshot_id),
        ("timeframes_v1.yaml", "timeframes_v2.yaml"),
        (levels, f'{levels}  - "USDJPY/1m/bid"\n'),
    )
    start = _SEARCH_STARTS[_SEARCH_FIRST]
    train, validation = lengths
    install_policy_v3(
        repo,
        split=(
            "  split:\n"
            f'    range: {{start: "{start}", end: "{start + timedelta(days=_SEARCH_DAYS)}"}}\n'
            f'    train_length: "{train}"\n'
            f'    validation_length: "{validation}"\n'
            "    window: ROLLING\n"
            '    purge: "0s"\n'
            "    partial_fold: AT_START\n"
            "    min_folds: 2"
        ),
        meets=meets,
    )
    workspace = SearchWorkspace(
        repo=repo,
        experiment=write_search_experiment(
            repo,
            f"{SEARCH_EXPERIMENT_ID}.yaml",
            experiment_id=SEARCH_EXPERIMENT_ID,
            axes="    - {instance: stop_level, parameter: lookback, values: [10, 20]}",
            max_trials=2,
            candidate_snapshot=candidate.snapshot_id,
        ),
        standard=standard.snapshot_id,
        candidate=candidate.snapshot_id,
    )
    workspace.ledger.parent.mkdir(parents=True)
    workspace.empty_ledger()
    return workspace


#: 円建てでない場面で、遅れて届く 1 時間足（評価範囲の始まりからの番号）と遅れ。
_CONVERTED_DELAYS: Final = ((9, "30m"), (10, "75m"), (33, "45m"), (34, "90m"), (58, "50m"))


def build_converted_search(root: Path, *, meets: bool = False) -> SearchWorkspace:
    """`build_search` と同じ値動きの EURUSD を取引し、USDJPY の足で円に直す探索の作業場。

    値は 1/100（1.5 前後）で、1 時間足が 5 本、遅れて届く。期間の分け方は、並列で実行できる
    `PARALLEL_LENGTHS`。円に直すための snapshot は、`build_search` の 2 つの組の物を使う。
    """
    yen = build_search(
        root, lengths=PARALLEL_LENGTHS, rule_pairs=conversion.RULE_PAIRS, meets=meets
    )
    path = _search_path()
    data = Interval(start=_SEARCH_STARTS[_SEARCH_DATA], end=_SEARCH_STARTS[len(path.hours)])
    traded = [
        conversion.accept_snapshot(
            yen.repo,
            conversion.EURUSD,
            variant,
            conversion.scaled_prices(_prices(prices, _SEARCH_SHIFT)),
            _search_unrecorded(hours_earlier),
            data=data,
            rule_coverage=_SEARCH_COVERAGE,
        )
        for variant, prices, hours_earlier in (
            (TimeRuleVariant.STANDARD, path, 0),
            (TimeRuleVariant.CANDIDATE, _an_hour_earlier(path), 1),
        )
    ]
    symbol = "configs/symbols/EURUSD.yaml"
    (yen.repo / symbol).write_bytes((REPO_ROOT / symbol).read_bytes())
    for file in (yen.repo / "configs/strategies/strategy_b_v1.yaml", yen.experiment):
        file.write_text(
            file.read_text(encoding="utf-8").replace("USDJPY", "EURUSD"), encoding="utf-8"
        )
    evaluation = "evaluation: {metric_set_version: 2}\n"
    rules = "".join(
        '    - {kind: "INJECTED_BAR_DELAY", series: "EURUSD/1h/bid",'
        f' bar_start: "{first_search_hour(hour)}", delay: "{delay}"}}\n'
        for hour, delay in _CONVERTED_DELAYS
    )
    _edit(
        yen.experiment,
        (yen.standard, traded[0]),
        (yen.candidate, traded[1]),
        ('EURUSD: "0.05"', 'EURUSD: "0.0005"'),
        ('entry_slippage: "0.01"', 'entry_slippage: "0.0001"'),
        ('close_slippage: "0.01"', 'close_slippage: "0.0001"'),
        ('spread_offset: "0.02"', 'spread_offset: "0.0002"'),
        (
            evaluation,
            f'conversion_snapshots:\n  standard: "{yen.standard}"\n'
            f'  candidate: "{yen.candidate}"\n'
            f'delay_scenario:\n  id: "h1_late"\n  version: 1\n  rules:\n{rules}{evaluation}',
        ),
    )
    return replace(yen, standard=traded[0], candidate=traded[1])


# --- コマンドの実行 ----------------------------------------------------------------------------


@contextmanager
def fixed_fingerprints() -> Iterator[pytest.MonkeyPatch]:
    """コードと環境の指紋を固定する（どの変更でも変わる値を、期待値から外す）。"""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(composition, "code_digest", lambda: CODE_DIGEST)
        patch.setattr(composition, "env_digest", lambda: ENV_DIGEST)
        yield patch


def run_command(argv: list[str]) -> str:
    """コマンドを通し、画面へ出た内容を返す（終了コードが 0 でなければ失敗させる）。"""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    output = out.getvalue() + err.getvalue()
    assert code == 0, output
    return output


# --- 比べ方 ------------------------------------------------------------------------------------

#: 中身を比べないファイルの、ダイジェストの代わりの印（ファイルがあることだけを固定する）。
NOT_COMPARED: Final = "not compared (D65 5.5)"
_RUN_RECORD: Final = re.compile(r"runs/[0-9a-f]{64}/(?:manifest|result)\.json")


def without_run_records(tree: Mapping[str, str]) -> dict[str, str]:
    """バックテスト 1 本ごとの記録票と結果のダイジェストを、`NOT_COMPARED` に替えた一覧。"""
    return {
        path: NOT_COMPARED if _RUN_RECORD.fullmatch(path) else value for path, value in tree.items()
    }


def tree_difference(observed: Mapping[str, str], golden: Path) -> str | None:
    """観測した一覧と期待値のファイルの違いの説明（同じなら `None`）。"""
    expected: dict[str, str] = json.loads(golden.read_text(encoding="utf-8"))
    if observed == expected:
        return None
    lines = [
        f"保存物の全ファイルが期待値（{golden.name}）と違う（同じ実験の出力が変わったということ。"
        "期待値を取り直してよい条件は、この試験のファイルの説明にある）:"
    ]
    lines += [f"  無くなった: {path}" for path in sorted(expected.keys() - observed.keys())]
    lines += [f"  増えた: {path}" for path in sorted(observed.keys() - expected.keys())]
    lines += [
        f"  中身が違う: {path}"
        for path in sorted(expected.keys() & observed.keys())
        if expected[path] != observed[path]
    ]
    lines += ["観測値:", json.dumps(observed, ensure_ascii=False, indent=2, sort_keys=True)]
    return "\n".join(lines)
