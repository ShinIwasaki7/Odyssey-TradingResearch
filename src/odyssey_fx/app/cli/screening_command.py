"""`experiment screen` のコマンド（安い事前スクリーニング。D46 §3.1・§9.1。実装 PR 2）。

引数の定義と入口だけを持つ。結線は `app.screening`、計算は `evaluation` が持つ。標準出力には
成果物の保存先・状態（出せた／出せない）・分類の名前だけを出し、平均・順位のような成績の値は出さない
（ADR-0041 第2項。値は `screening.json`・`screening.md` にだけ書く）。所要時間と最大メモリは標準
エラーに 1 行出す（D46 §3.7 の測り方）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Protocol

from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.experiment_v2 import experiment_schema_version, load_experiment_v2
from odyssey_fx.app.screening import run_screening
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG

__all__ = ["add_screen_parser", "run_experiment_screen"]

_EXIT_OK = 0
_EXIT_FAILED = 1


class _Lines(Protocol):
    def line(self, text: str) -> None: ...


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"1 以上の整数を渡す（{text}）")
    return value


def add_screen_parser(experiment: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """`experiment screen` の引数（D46 §3.1。Voyager Research Engine への組み込みは実装 PR 4）。"""
    screen = experiment.add_parser(
        "screen",
        help=(
            "版 1 の探索の実験設定から、合図の後の値動きを同じ条件のランダムな時刻と比べる"
            "事前スクリーニングを実行し、screening.json と screening.md を書く"
            "（判定に使わない。D46）"
        ),
    )
    screen.set_defaults(command="experiment_screen")
    screen.add_argument(
        "--experiment", type=Path, required=True, help="版 1 の探索の実験設定（YAML。書式 v2 だけ）"
    )
    screen.add_argument(
        "--snapshots", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    screen.add_argument(
        "--out",
        type=Path,
        required=True,
        help=(
            "成果物を書くディレクトリ（Voyager Research Engine は"
            " runs/experiments/<実験>/v1/screening/attempts/<試み>/ を渡す）。事前スクリーニングの"
            " run の判断履歴はこの下の一時の保存先に書き、読んだら消す"
        ),
    )
    screen.add_argument("--card", required=True, help="カードの識別子（乱数の種の材料）")
    screen.add_argument(
        "--screening-version",
        type=_positive_int,
        default=1,
        help=(
            "事前スクリーニングの版（乱数の種の材料。既定 1。Voyager Research Engine は"
            "設定ファイルの値を渡す）"
        ),
    )
    screen.add_argument(
        "--attempt",
        type=_positive_int,
        default=None,
        help="Voyager Research Engine の試みの番号（成果物に写す）",
    )
    screen.add_argument(
        "--launch-id",
        default=None,
        help="Voyager Research Engine の起動の記録の識別子（成果物に写す）",
    )
    screen.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="実験設定のパスを解決し、`uv.lock` と作業ツリーの状態を読むリポジトリの位置",
    )
    screen.add_argument(
        "--swap-tables",
        type=Path,
        default=None,
        help=(
            "スワップの値の版の保存先（data/swap_tables/）。実験設定が swap_table を書くときだけ"
            "読む。既定は --snapshots の親の下の swap_tables"
        ),
    )


def _notice(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def run_experiment_screen(args: argparse.Namespace, out: _Lines) -> int:
    """事前スクリーニングを実行して成果物と試行台帳の行を書く。成果物が既にあれば何も実行せずに終了
    コード 1。

    試行台帳の行を書けないとき（`TrialLedgerStop`）は `app.cli.main` が終了コード 1 にする
    （事前スクリーニングの失敗。D46 第6.3節の決定 D46-Q8・D46-R5）。
    """
    if experiment_schema_version(args.experiment) != 2:
        raise ConfigError(
            f"{args.experiment}: `experiment screen` は書式 v2 の実験設定だけを受ける"
        )
    loaded = load_experiment_v2(
        args.experiment,
        repo_root=args.repo_root,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    try:
        outcome = run_screening(
            loaded=loaded,
            snapshots_root=args.snapshots,
            out_dir=args.out,
            repo_root=args.repo_root,
            card_id=args.card,
            screening_version=args.screening_version,
            attempt=args.attempt,
            launch_id=args.launch_id,
            swap_tables_root=args.swap_tables,
            notify=_notice,
        )
    except FileExistsError as exc:
        sys.stderr.write(f"拒否: {exc}\n")
        return _EXIT_FAILED
    artifact = outcome.artifact
    result = artifact.result
    out.line(f"事前スクリーニング: カード {artifact.card_id}（実験 {artifact.experiment_name}）")
    out.line(f"期間: {artifact.period.start}〜{artifact.period.end}（最初の選定区間）")
    if result is None:
        out.line("状態: 出せない（理由は screening.json と screening.md）")
    else:
        out.line(f"状態: 出せた（分類: {result.verdict.value}）")
    if outcome.ledger_execution is not None:
        out.line(f"試行台帳の実行番号: {outcome.ledger_execution}")
    out.line(f"成果物: {outcome.json_path}")
    out.line(f"表示: {outcome.markdown_path}")
    _notice(
        f"前さばきの時間: {outcome.elapsed_seconds:.1f} 秒、最大メモリ:"
        f" {outcome.peak_memory_bytes / (1 << 20):.0f} MiB"
    )
    return _EXIT_OK
