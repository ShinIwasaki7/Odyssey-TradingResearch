"""コマンドライン入口（D03 §10、D06 §4.2、D07 §4・§8）。

CLI ライブラリは段階2まで標準の `argparse` を使う（ADR-0028）。市場データの受入れ3
コマンドに、単一 run の実行と評価の2コマンドを足した5コマンドを提供する。

- `odyssey-fx data accept`: 受入れの 1〜8 を実行し、`data/snapshots/_pending/<暫定 ID>/`
  に暫定 manifest・検査報告・partition を書く。
- `odyssey-fx data classify`: 人間の分類を記入し、最終の識別子を計算して
  `data/snapshots/<最終 ID>/` へ確定する。
- `odyssey-fx data approve`: 確定済み snapshot に承認と価格基準の宣言記録を記入する。
- `odyssey-fx data refill plan` / `fetch` / `finalize`（D03 §14）: 承認済み snapshot でデータ
  欠損と分類した足を提供元から取り直すための取得計画を作り、時間ファイルを取得し、検証して
  補充分 `data/raw/market/refill/<refill_id>/` を書き出す。`data accept --refill <dir>` は原データ
  と補充分を合わせて暫定 snapshot を作る。
- `odyssey-fx run`: 実験設定から1回の run を実行し、`runs/<run_id>/` に判断履歴19表・
  run manifest・結果を書く。実験設定は書式 v1 と v2 の両方を受け、`schema_version` で
  分岐する（D07 §18.5、Q12 決定）。
- `odyssey-fx evaluate`: 保存済みの run を評価し、`runs/<run_id>/eval/<評価 ID>/` に
  指標・集計・取引・診断・整合検査の5表と評価 manifest を書く。
- `odyssey-fx experiment run`（段階4）: 書式 v2 の実験設定から、実験の記録票を
  `runs/experiments/<名前>/v<版>/` に保存してから run と評価を行い、研究ポリシーの事後検査の
  結果とともに結末記録を書く（D07 §19・§20）。
- `odyssey-fx experiment reproduce`（段階4）: 記録票と結末記録だけから別の基点で run と評価を
  やり直し、判定を `reproduction.json` に書く（D07 §21）。
- `odyssey-fx experiment report`（段階4）: 保存済みの成果物だけから実験の人間向けレポート
  `report.md` を作り直す（D07 §22）。`experiment run` も最後に同じレポートを書く。探索の実験は
  D09 §11.5 の書式で、`--repo-root` の試行台帳と研究ポリシーの版の登録簿も読む（段階5）。
- `odyssey-fx experiment ledger`（段階5）: 試行台帳を研究ポリシーの版ごとにまとめた一覧を
  標準出力に出す（D09 §11.4。ファイルは書かない）。
- `odyssey-fx gate judge-violation`（順 6。人間だけが使う管理コマンド）: 後から品質確認の条件違反と
  判定した閲覧について、判定の行を品質確認の閲覧の記録に追記し、違反の範囲に重なる封印の区分の
  `SEALED` の partition に消費の記録を追記して、commit・origin の既定ブランチへ push する
  （ADR-0035 第3項。`--dry-run` は何も書かない）。
- `odyssey-fx gate judge-no-violation`（D50。人間だけが使う管理コマンド）: 違反でないと判定した
  封印の閲覧について、「違反でない」の行を品質確認の閲覧の記録に 1 行足す。commit も push もせず、
  封印の状態を変えない（ADR-0035 の追補 2026-12-27）。
- `odyssey-fx experiment fix` / `fix-check` / `fix-show`（順 11 の PR 4c）: 採用審査で「進める」に
  なった候補の固定の前の検査（D09 §9.11.10 の 9 項目）を行い、通れば固定の記録
  `research/candidate_fixes/<experiment_id>/<execution>/<fix_no>.yaml` を worktree に書く。終了
  コード 0 = 合格、8 = 固定の延期（窓の長さだけ）、7 = 固定しない、2 = 読込の誤り、1 =
  書けなかった。申告は求めない（決定 150）。
- `odyssey-fx experiment review`（順 6 の R3）: 探索の実験の 1 つの実行を、事前に固定した規則で
  採用審査し、結果を審査台帳 `research/adoption_reviews.jsonl` に 1 行足す（D16 §11）。入口の検査は
  試行台帳と登録簿だけで行い、候補でない実行は何も書かずに「進めない」（終了コード 7）。標準出力には
  数値を出さない（結果の値・理由の識別子・合否・件数の累計・ハッシュだけ）。

**実行と評価を別のコマンドに分ける**（D07 §4.1）。評価は run を実行し直さず、保存された
判断履歴と manifest だけを読む。同じ run を別の指標集合の版で評価し直しても、`runs/` の
下の判断履歴は変わらない。

**業務ロジックは持たない**（D01 §7）。引数の解釈・設定の読込の呼び出し・ポート越しの
書き出し・画面への表示だけを行い、何を検査し何を識別子に含めるかは
`marketdata.application` が決める。

**承認前の snapshot はどのコマンドからも読み取り対象にならない**（D03 §3.7.1 の 3）。
暫定 snapshot（`_pending/`）は承認の対象にならず、`approve` は受け付けない。
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from odyssey_fx.app import adoption_review, composition
from odyssey_fx.app import mt5 as mt5_app
from odyssey_fx.app.cli import summary
from odyssey_fx.app.cli.screening_command import add_screen_parser, run_experiment_screen
from odyssey_fx.app.config import (
    ClassificationDecisionFile,
    ConfigError,
    load_calendar,
    load_classification_decisions,
    load_datasource,
    load_symbol_specs,
    load_timeframes,
)
from odyssey_fx.app.config.experiment import ExperimentConfig, load_experiment
from odyssey_fx.app.config.experiment_v2 import (
    ExperimentV2,
    experiment_schema_version,
    load_experiment_v2,
)
from odyssey_fx.app.config.refill import load_calendar_ref, load_refill_provider
from odyssey_fx.app.config.sealed_window import SEALED_WINDOW_PATH, load_sealed_window
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import RunId
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol, SymbolSpec
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.report import ReportWrite
from odyssey_fx.evaluation.application.manifest import METRIC_SET_VERSION
from odyssey_fx.evaluation.application.ports import ResultReadFailure
from odyssey_fx.evaluation.application.reproduction import ReproductionVerdict
from odyssey_fx.evaluation.application.run_experiment import ExperimentRefusal
from odyssey_fx.evaluation.domain.adoption_review import (
    ReviewReason,
    ReviewResult,
    SpreadTableFitRow,
)
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.marketdata.application.acceptance import (
    FinalizedSnapshot,
    PendingSnapshot,
    approve,
    finalize,
    out_of_session_exclusions,
    reaccept_with_calendar,
    requires_rerun,
)
from odyssey_fx.marketdata.application.classification import require_recorded_classification
from odyssey_fx.marketdata.application.mt5_acceptance import Mt5Boundaries, reaccept_mt5
from odyssey_fx.marketdata.application.ports import SnapshotStore
from odyssey_fx.marketdata.application.refill_fetch import fetch_plan
from odyssey_fx.marketdata.application.refill_plan import create_plan
from odyssey_fx.marketdata.application.snapshot_access import (
    PENDING_DIRECTORY,
    require_recorded_content,
)
from odyssey_fx.marketdata.domain.access import INITIAL_ACCESS_BOUNDARIES, SealedAccessBoundaries
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation
from odyssey_fx.marketdata.domain.integrity import IntegrityReport
from odyssey_fx.marketdata.domain.quality_access import QualityReadPermit
from odyssey_fx.marketdata.domain.refill import RefillFilter
from odyssey_fx.marketdata.domain.snapshot import (
    Approval,
    BasisDeclaration,
    DeclarationRecord,
    PartitionId,
    QualityReadRecord,
    SnapshotManifest,
)
from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant
from odyssey_fx.marketdata.domain.timeframe_def import TimeframeDefinition
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG

if TYPE_CHECKING:  # pragma: no cover - 型の参照だけ（結線は使うときだけ読み込む）
    from odyssey_fx.app.violation_judgment import JudgmentProgress

__all__ = ["build_parser", "main"]

#: 終了コード。0 は成功、1 は設定・データの誤り（人間が直すもの）。
_EXIT_OK = 0
_EXIT_FAILED = 1
#: 段階4 で足した終了コード（D07 §21.3 の表・§4.1）。2 は `experiment` の設定・引数・読込の
#: 誤りと、`evaluate` で保存済みの結果が読めないこと。3〜5 は `experiment run` の結末、6 は
#: `experiment reproduce` の `REPRODUCED` 以外の判定。
_EXIT_READ_ERROR = 2
_EXIT_REJECTED_BY_POLICY = 3
_EXIT_FAILED_POST_RUN_CHECK = 4
_EXIT_REFUSED = 5
_EXIT_NOT_REPRODUCED = 6
#: 採用審査の終了コード（D16 §11.2。仮置き 11）: 0 = 進める、7 = 進めない（入口の拒否を含む）、
#: 8 = 保留、2 = 引数・台帳・登録簿・規則のファイルの読込の誤りと成果物の束縛の不一致、
#: 1 = 審査台帳に完全な行を残せなかった（審査は行われていない扱い）。
_EXIT_REVIEW_DO_NOT_PROCEED = 7
_EXIT_REVIEW_DEFERRED = 8
#: 同じ版の実行中の印のロックが取れない拒否（D26 仮置き 11・§3.8 の 3。何も書かない）。既存の
#: 0〜9 と重ならない専用の値。Voyager Research Engine はこの値を run の失敗に数えず、待ってから
#: 実行し直す（D25 の仮置き 36）。
_EXIT_EXECUTION_LOCKED = 10

#: `data refill plan` と `data refill finalize` に共通の既定のパス（D35 の PR 3-1）。
_DEFAULT_REFILL_DATASOURCE = Path("configs/datasources/legacy_merged_csv_v1.yaml")
_DEFAULT_REFILL_TIMEFRAMES = Path("configs/calendars/timeframes_v1.yaml")


def _add_variant_mode(command: argparse.ArgumentParser) -> None:
    """探索の実験の実行方法の引数（D26-2 (a)。既定は順番）。"""
    command.add_argument(
        "--variant-mode",
        choices=[mode.value for mode in composition.VariantMode],
        default=composition.VariantMode.SERIAL.value,
        help=(
            "探索の実験の実行方法。どちらも標準の組 → 必要なら候補の組の順。serial = 1 つの"
            "プロセスで順番に実行する（既定）、parallel = 1 つの組の計算を 2 つの子プロセスに"
            "分ける（空きメモリが足りないか、検証の区間が別の期間の選定の区間と同じ版なら、順番に"
            "切り替える。D68 §3.2）"
        ),
    )


def _add_swap_tables(command: argparse.ArgumentParser) -> None:
    """スワップの値の版の保存先の引数（D34 §5.3）。実験設定が `swap_table` を書くときだけ読む。"""
    command.add_argument(
        "--swap-tables",
        type=Path,
        default=None,
        help=(
            "スワップの値の版の保存先（data/swap_tables/）。実験設定が swap_table を書くときだけ"
            "読む。既定は --snapshots の親の下の swap_tables"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    """3コマンドの引数定義（D03 §10）。"""
    parser = argparse.ArgumentParser(
        prog="odyssey-fx",
        description="FX 戦略研究基盤のコマンドライン入口（D03 §10）",
    )
    top = parser.add_subparsers(dest="group", required=True)
    data = top.add_parser("data", help="市場データの受入れ・分類・承認").add_subparsers(
        dest="command", required=True
    )

    accept = data.add_parser(
        "accept",
        help="原ファイルを受け入れて暫定 snapshot を作る（D03 §4 の 1〜8）",
    )
    accept.add_argument("--datasource", type=Path, required=True, help="列対応の宣言（YAML）")
    accept.add_argument("--calendar", type=Path, required=True, help="取引カレンダー（YAML）")
    accept.add_argument("--timeframes", type=Path, required=True, help="時間足定義（YAML）")
    accept.add_argument(
        "--symbols", type=Path, required=True, help="銘柄仕様のディレクトリ（configs/symbols/）"
    )
    accept.add_argument(
        "--out", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    accept.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="原データの基点を解決するリポジトリの位置（既定は現在のディレクトリ）",
    )
    accept.add_argument(
        "--refill",
        type=Path,
        action="append",
        default=[],
        help=(
            "原データと合わせる補充分のディレクトリ（data/raw/market/refill/<refill_id>。"
            "0 回以上。D03 §14.11）。指定しなければ従来の受入れ"
        ),
    )

    accept_mt5 = data.add_parser(
        "accept-mt5",
        help="OANDA MT5 API の 1 分足を受け入れて暫定 snapshot を作る（D03 §15.3）",
    )
    accept_mt5.add_argument("--fetch-date", required=True, help="取得日（例 2026-10-16）")
    accept_mt5.add_argument("--symbol", required=True, help="通貨（例 USDJPY）")
    accept_mt5.add_argument(
        "--variant",
        choices=("standard", "candidate"),
        default="standard",
        help="時刻の規則の表の変換の組（D12-92 (a)。既定は standard）",
    )
    accept_mt5.add_argument(
        "--months",
        nargs="*",
        default=None,
        help="受け入れる年月（API の時刻。例 2018-12 2019-01）。省略するとすべて",
    )
    accept_mt5.add_argument(
        "--raw-root",
        type=Path,
        default=None,
        help="原データの基点（既定は列対応の宣言の root。例 data/raw/oanda_mt5）",
    )
    accept_mt5.add_argument(
        "--out", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    accept_mt5.add_argument(
        "--repo-root", type=Path, default=Path("."), help="リポジトリの位置（規則のファイルの基点）"
    )
    accept_mt5.add_argument(
        "--sealed",
        action="store_true",
        help=(
            "2024 年以降の封印の取り込み（ADR-0037。関所の品質確認の許可の下。原データは"
            " data/raw/oanda_mt5_sealed/<取得日>/。D03 §16.3）"
        ),
    )
    accept_mt5.add_argument(
        "--manifest-copy",
        type=Path,
        default=None,
        help=(
            "--sealed のとき: 取得記録の版管理の写し"
            "（docs/data/sealed/<取得日>_<段>/manifest.json）"
        ),
    )

    verify_raw = data.add_parser(
        "verify-raw-mt5",
        help=(
            "研究期間の原ファイルを品質確認の許可の下で確かめる（確認の読み取り。確認済み"
            "ハッシュの一覧の材料。D03 §17.4、ADR-0040）"
        ),
    )
    verify_raw.add_argument("--fetch-date", required=True, help="取得日（例 2026-10-16）")
    verify_raw.add_argument("--symbol", required=True, help="通貨（例 EURJPY）。1 回で 1 通貨")
    verify_raw.add_argument(
        "--raw-root",
        type=Path,
        default=None,
        help=(
            "原データを実際に読む基点（既定は列対応の宣言の root。許可の対象と結果の保存先は"
            "正規の保存先 data/raw/oanda_mt5/<取得日>/ のまま）"
        ),
    )
    verify_raw.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリの位置（規則・許可・記録の基点）",
    )
    verify_raw.add_argument(
        "--out",
        type=Path,
        default=None,
        help=(
            "結果の JSON の書き出し先（保存先・ハッシュ・合否・閲覧の識別子だけ。省略可。"
            "既にあれば失敗）"
        ),
    )

    classify = data.add_parser(
        "classify",
        help="分類対象の警告の分類を記入して snapshot を確定する（D03 §4 の 9）",
    )
    classify.add_argument("--pending", required=True, help="暫定の識別子（provisional_id）")
    classify.add_argument(
        "--decisions", type=Path, required=True, help="分類ファイル（YAML、形式版 2）"
    )
    # 再実行（カレンダーの新版・セッション外データ異常の除外）では、上位足の生成と
    # カレンダー照合に時間足定義が要る（D03 §10 v1.7 は必須の引数として定める）。原データは
    # 読み直さない（暫定 snapshot の partition を再利用する）ので、列対応の宣言・銘柄仕様・
    # リポジトリの位置は要らない（D03 §4 の 9）。
    classify.add_argument("--timeframes", type=Path, required=True, help="時間足定義（YAML）")
    classify.add_argument(
        "--out", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    classify.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリの位置（品質確認の閲覧の記録・許可の定義・窓の設定の基点）",
    )

    approve_command = data.add_parser(
        "approve",
        help="確定済み snapshot に承認を記入する（D03 §3.7.1 の 2）",
    )
    approve_command.add_argument("--snapshot", required=True, help="最終の識別子（snapshot_id）")
    approve_command.add_argument("--by", required=True, help="承認者の名前")
    approve_command.add_argument("--comment", default="", help="承認時のコメント")
    approve_command.add_argument(
        "--out", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    approve_command.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリの位置（品質確認の閲覧の記録・許可の定義・窓の設定の基点）",
    )

    _add_refill_parsers(data)

    run_command = top.add_parser(
        "run",
        help="実験設定から1回の run を実行する（D06 §4.2）",
    )
    run_command.set_defaults(command="run")
    run_command.add_argument(
        "--experiment", type=Path, required=True, help="実験設定（YAML。書式 v1・v2）"
    )
    run_command.add_argument(
        "--calendar",
        type=Path,
        default=None,
        help="取引カレンダー（YAML）。書式 v1 だけで使う（v2 は実験設定の environment で指す）",
    )
    run_command.add_argument(
        "--timeframes",
        type=Path,
        default=None,
        help="時間足定義（YAML）。書式 v1 だけで使う（v2 は実験設定の environment で指す）",
    )
    run_command.add_argument(
        "--symbols",
        type=Path,
        default=None,
        help="銘柄仕様のディレクトリ（configs/symbols/）。書式 v1 だけで使う",
    )
    run_command.add_argument(
        "--snapshots", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    run_command.add_argument(
        "--out",
        type=Path,
        default=Path("."),
        help="成果物の基点（この下に runs/<run_id>/ を作る。既定は現在のディレクトリ）",
    )
    run_command.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help=(
            "`uv.lock` と作業ツリーの状態を読むリポジトリの位置。書式 v2 の実験設定のパスも"
            "ここを基点に解決する（既定は現在のディレクトリ）"
        ),
    )
    run_command.add_argument(
        "--replace",
        action="store_true",
        help="同じ実行の識別子の成果物が既にある場合に置き換える（既定は失敗、ADR-0006）",
    )
    _add_swap_tables(run_command)

    evaluate_command = top.add_parser(
        "evaluate",
        help="保存済みの run を評価する（D07 §4・§8）",
    )
    evaluate_command.set_defaults(command="evaluate")
    evaluate_command.add_argument("--run", required=True, help="実行の識別子（run_id、16進64文字）")
    evaluate_command.add_argument(
        "--calendar",
        type=Path,
        required=True,
        help="取引カレンダー（YAML）。run が使ったカレンダーと同じ識別と版であること（D07 §4.1）",
    )
    evaluate_command.add_argument(
        "--out",
        type=Path,
        default=Path("."),
        help="成果物の基点（runs/<run_id>/ を探す位置。既定は現在のディレクトリ）",
    )
    evaluate_command.add_argument(
        "--metric-set-version",
        type=int,
        default=METRIC_SET_VERSION,
        help=f"指標集合の版（既定は {METRIC_SET_VERSION}）",
    )

    experiment = top.add_parser(
        "experiment", help="実験の記録票を残して run・評価し、別プロセスで再現する（D07 §19〜§21）"
    ).add_subparsers(dest="experiment_command", required=True)
    experiment_run = experiment.add_parser(
        "run",
        help="書式 v2 の実験設定から、記録票を保存してから run と評価を行う（D07 §19.4）",
    )
    experiment_run.set_defaults(command="experiment_run")
    experiment_run.add_argument(
        "--experiment", type=Path, required=True, help="実験設定（YAML。書式 v2 だけ）"
    )
    experiment_run.add_argument(
        "--snapshots", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    experiment_run.add_argument(
        "--out",
        type=Path,
        default=Path("."),
        help=(
            "成果物の基点（この下に runs/experiments/<名前>/v<版>/ と runs/<run_id>/ を作る。"
            "既定は現在のディレクトリ）"
        ),
    )
    experiment_run.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="実験設定のパスを解決し、`uv.lock` と作業ツリーの状態を読むリポジトリの位置",
    )
    _add_variant_mode(experiment_run)
    _add_swap_tables(experiment_run)
    experiment_run.add_argument(
        "--baseline-root",
        type=Path,
        default=None,
        help=(
            "基準との比べで基準の実験を探すルートディレクトリ（Voyager Research Engine が AWS で"
            "実行した基準の使い捨ての写しを渡す。D45 第18節）"
        ),
    )
    add_screen_parser(experiment)
    report_command = experiment.add_parser(
        "report",
        help="保存済みの成果物だけから実験のレポート（report.md）を作り直す（D07 §22）",
    )
    report_command.set_defaults(command="experiment_report")
    report_command.add_argument(
        "--experiment-dir",
        type=Path,
        required=True,
        help="実験の版のディレクトリ（runs/experiments/<名前>/v<版>/）",
    )
    report_command.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help=(
            "試行台帳と研究ポリシーの版の登録簿を読むリポジトリのルートディレクトリ"
            "（探索の実験では必須。単一実行の実験では使わない。D09 §11.4）"
        ),
    )
    ledger_command = experiment.add_parser(
        "ledger",
        help="試行台帳を研究ポリシーの版ごとにまとめた一覧を出す（ファイルは書かない。D09 §11.4）",
    )
    ledger_command.set_defaults(command="experiment_ledger")
    ledger_command.add_argument(
        "--repo-root",
        type=Path,
        required=True,
        help=(
            "試行台帳（research/trial_ledger.jsonl）と研究ポリシーの版の登録簿を読む"
            "リポジトリのルートディレクトリ"
        ),
    )
    ledger_command.add_argument(
        "--out",
        type=Path,
        required=True,
        help=(
            "束縛の記録を集める成果物の基点（`experiment run` の --out と同じ指し方。D09 §10.12.2）"
        ),
    )
    ledger_command.add_argument("--strategy", default=None, help="1つの戦略（strategy_id）に絞る")
    review_command = experiment.add_parser(
        "review",
        help=(
            "探索の実験の1つの実行を採用審査し、審査台帳に1行足す（D16 §11。標準出力に数値を"
            "出さない）"
        ),
    )
    review_command.set_defaults(command="experiment_review")
    review_command.add_argument(
        "--experiment-id", required=True, help="審査する実験の記録票の識別子（16 進 64 文字）"
    )
    review_command.add_argument(
        "--execution", type=int, required=True, help="審査する試行台帳の実行番号（1 以上）"
    )
    review_command.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="試行台帳・登録簿・審査の規則のファイル・審査台帳を読むリポジトリのルートディレクトリ",
    )
    review_command.add_argument(
        "--experiment-dir",
        type=Path,
        default=None,
        help=(
            "実験の版のディレクトリ（runs/experiments/<名前>/v<版>/）。入口を通った後にだけ開く"
            "（入口で拒否するときは無くてよい。仮置き 13）"
        ),
    )
    review_command.add_argument(
        "--snapshots",
        type=Path,
        default=None,
        help="snapshot の基点（data/snapshots/）。固定した試行の run に使う（研究履歴だけ）",
    )
    review_command.add_argument(
        "--out",
        type=Path,
        default=None,
        help=(
            "成果物の基点（固定した試行の run と、数値の記録 runs/experiments/<名前>/v<版>/"
            "review/<乱数>/ を書く）"
        ),
    )
    _add_swap_tables(review_command)
    reproduce = experiment.add_parser(
        "reproduce",
        help="記録票と結末記録だけから run と評価をやり直し、結果が一致するかを判定する（D07 §21）",
    )
    reproduce.set_defaults(command="experiment_reproduce")
    reproduce.add_argument(
        "--experiment-dir",
        type=Path,
        required=True,
        help="実験の版のディレクトリ（runs/experiments/<名前>/v<版>/）",
    )
    reproduce.add_argument(
        "--snapshots", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    reproduce.add_argument(
        "--out",
        type=Path,
        required=True,
        help="再現の成果物の基点（元の成果物とは別の場所。直下に reproduction.json を書く）",
    )
    reproduce.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="現在の環境の `uv.lock` を読むリポジトリの位置（設定ファイルは読まない）",
    )
    _add_variant_mode(reproduce)
    _add_swap_tables(reproduce)
    _add_final_validate_parser(experiment)
    _add_fix_parsers(experiment)
    _add_gate_parsers(top)
    _add_swap_parsers(top)
    _add_spread_parsers(top)
    return parser


def _add_final_validate_parser(
    experiment: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """最終検証のコマンド（D09 v0.5 §9.10.7。仮置き R2-4 の決定「このまま」）。"""
    final = experiment.add_parser(
        "final-validate",
        help=(
            "選別を通った候補を封印期間で 1 回だけ確かめる（関所の最終評価の許可・消費の記録・"
            "判定。D09 §9.10）"
        ),
    )
    final.set_defaults(command="experiment_final_validate")
    final.add_argument(
        "--experiment-dir",
        type=Path,
        required=True,
        help="実験の版のディレクトリ（runs/experiments/<名前>/v<版>/）",
    )
    final.add_argument("--execution", type=int, required=True, help="実行番号（試行台帳の番号）")
    final.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリのルートディレクトリ（git の worktree）",
    )
    final.add_argument(
        "--snapshots",
        type=Path,
        default=None,
        help="snapshot の基点（既定は <repo-root>/data/snapshots。リポジトリの中に置く）",
    )
    final.add_argument(
        "--out", type=Path, default=Path("."), help="run の基点（この下に runs/<run_id>/ を作る）"
    )

    final.add_argument("--by", required=True, help="実行者")
    mode = final.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="段 1・段 2 だけを行い、何も書かない")
    mode.add_argument(
        "--resume",
        action="store_true",
        help=(
            "状態 C の申請を同じ許可の識別子で段 5 からやり直す（要決定 R2-8 (b)。条件は仮置き"
            " R2-21〜R2-25。回数の上限 2 回。外れれば終了コード 8）"
        ),
    )
    mode.add_argument(
        "--close-failed",
        action="store_true",
        help="状態 C の申請を、データを読まずに台帳の失敗の行で閉じる",
    )
    mode.add_argument(
        "--withdraw", action="store_true", help="状態 A の候補を取り下げる（消費しない）"
    )


def _add_fix_parsers(
    experiment: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """候補の固定の記録のコマンド（D09 §9.11.3・§9.11.10。順 11 の PR 4c）。"""
    fix = experiment.add_parser(
        "fix",
        help=(
            "採用審査で「進める」になった候補の固定の前の検査（9 項目）を行い、通れば固定の記録を"
            " worktree に書く（commit・PR・merge はしない。D09 §9.11.10）"
        ),
    )
    fix.set_defaults(command="experiment_fix")
    check = experiment.add_parser(
        "fix-check",
        help="worktree の既存の固定の記録に固定の前の検査（9 項目）を当て直す（何も書かない）",
    )
    check.set_defaults(command="experiment_fix_check")
    for parser in (fix, check):
        parser.add_argument(
            "--experiment-dir",
            type=Path,
            required=True,
            help="実験の版のディレクトリ（runs/experiments/<名前>/v<版>/）",
        )
        parser.add_argument(
            "--execution", type=int, required=True, help="実行番号（試行台帳の番号）"
        )
        parser.add_argument(
            "--repo-root",
            type=Path,
            default=Path("."),
            help="リポジトリのルートディレクトリ（git の worktree）",
        )
        parser.add_argument(
            "--snapshots",
            type=Path,
            default=None,
            help="snapshot の基点（既定は <repo-root>/data/snapshots。リポジトリの中に置く）",
        )
    fix.add_argument("--by", required=True, help="記録者（固定の記録の fixed_by）")
    fix.add_argument(
        "--supersede",
        action="store_true",
        help=(
            "この実行の有効な固定の記録を、新しい番号の記録で置き換える（最終検証の申請の前の"
            "書き誤りの直しだけ。仮置き F1-12）"
        ),
    )
    fix.add_argument("--dry-run", action="store_true", help="検査だけを行い、何も書かない")
    check.add_argument(
        "--record",
        type=Path,
        required=True,
        help="確かめ直す固定の記録（research/candidate_fixes/…）",
    )
    show = experiment.add_parser(
        "fix-show",
        help=(
            "origin の既定ブランチ上の有効な固定の記録と、固定時点・開始・前向きの期間を出す"
            "（何も書かない）"
        ),
    )
    show.set_defaults(command="experiment_fix_show")
    show.add_argument(
        "--experiment-id", required=True, help="実験の記録票の識別子（16 進 64 文字）"
    )
    show.add_argument("--execution", type=int, required=True, help="実行番号")
    show.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリのルートディレクトリ（git の worktree）",
    )


def _add_gate_parsers(top: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """人間だけが使う関所の管理コマンド（ADR-0035 第3項の「書き手と経路」）。"""
    gate = top.add_parser(
        "gate", help="関所の管理コマンド（人間だけが使う。ADR-0035 第3項）"
    ).add_subparsers(dest="gate_command", required=True)
    judge = gate.add_parser(
        "judge-violation",
        help=(
            "品質確認の条件違反の判定を記録し、重なる封印の partition に消費の記録を追記して"
            " commit・origin の既定ブランチへ push する（ADR-0035 第3項）"
        ),
    )
    judge.set_defaults(command="gate_judge_violation")
    judge.add_argument("--access-id", required=True, help="違反と判定した閲覧の識別子")
    judge.add_argument(
        "--conditions",
        type=int,
        nargs="+",
        required=True,
        choices=(1, 3, 6),
        help="違反した条件（ADR-0035 第3項の 1・3・6 の 1 つ以上）",
    )
    judge.add_argument("--by", required=True, help="判定者")
    judge.add_argument(
        "--judged-at", required=True, help="判定の日時（UTC。例 2026-10-29T12:00:00Z）"
    )
    judge.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリの位置（品質確認の閲覧の記録と git の worktree。既定は現在のディレクトリ）",
    )
    judge.add_argument(
        "--snapshots",
        type=Path,
        default=None,
        help="snapshot の基点（既定は <repo-root>/data/snapshots。リポジトリの中に置く）",
    )
    judge.add_argument(
        "--dry-run",
        action="store_true",
        help="何も書かず、git も動かさず、判定の行と重なる partition の数だけを出す",
    )
    clear = gate.add_parser(
        "judge-no-violation",
        help=(
            "封印の閲覧を違反でないと判定した事実を、品質確認の閲覧の記録に 1 行足す（commit も"
            " push もしない。main へは PR で入れる。ADR-0035 の追補 2026-12-27）"
        ),
    )
    clear.set_defaults(command="gate_judge_no_violation")
    clear.add_argument("--access-id", required=True, help="違反でないと判定した閲覧の識別子")
    clear.add_argument("--by", required=True, help="判定者")
    clear.add_argument(
        "--judged-at", required=True, help="判定の日時（UTC。例 2026-10-29T12:00:00Z）"
    )
    clear.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="行を足す作業フォルダのルートディレクトリ（既定は現在のディレクトリ）",
    )
    clear.add_argument("--dry-run", action="store_true", help="検査だけを行い、何も書かない")


def _add_swap_parsers(top: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """スワップの値の封印の部分の取り込みのコマンド（D29 §3.9.4、仮置き 157【決定】）。"""
    swap = top.add_parser(
        "swap", help="スワップの値の版（封印の部分の取り込み。D29 §3.9）"
    ).add_subparsers(dest="swap_command", required=True)
    accept = swap.add_parser(
        "accept-sealed",
        help=(
            "承認済みの値の版に、同じ原ファイルの 2024-01-01 以後の行を関所の品質確認の許可の下で"
            "足した後継の版（確定・未承認）を書く（D29 §3.9.4・§3.9.5）"
        ),
    )
    accept.set_defaults(command="swap_accept_sealed")
    accept.add_argument("--base", required=True, help="承認済みの元の値の版の識別子")
    accept.add_argument("--fetch-date", required=True, help="元の版を作った原ファイルの取得日")
    accept.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリの位置（設定・原ファイル・値の版・閲覧の記録の基点）",
    )


def _add_spread_parsers(top: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """幅の表の封印の部分の取り込みのコマンド（D50 第6.3節・第11節の PR 7）。"""
    spread = top.add_parser(
        "spread", help="スプレッドの幅の表の版（封印の部分の取り込み。D50 第6.3節）"
    ).add_subparsers(dest="spread_command", required=True)
    accept = spread.add_parser(
        "accept-sealed",
        help=(
            "承認済みの表の版に、封印の 1 分足から作った幅の系列と日数の合否を関所の品質確認の"
            "許可の下で足した後継の版（確定・未承認）を書く（D50 第6.3節）"
        ),
    )
    accept.set_defaults(command="spread_accept_sealed")
    accept.add_argument("--base", required=True, help="承認済みの元の表の版の識別子")
    accept.add_argument(
        "--material-root",
        type=Path,
        required=True,
        help="封印の 1 分足と元の表の版があるフォルダ（主の作業フォルダ。読むだけ）",
    )
    accept.add_argument(
        "--successor-root",
        type=Path,
        required=True,
        help="後継の版を書く仮の保存先（版管理の外の、まだ無いフォルダ。親は先に作る）",
    )
    accept.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="設定と閲覧の記録のフォルダ（実行するコードと同じ作業フォルダに限る）",
    )
    approve = spread.add_parser(
        "approve-sealed",
        help=(
            "後継の版のファイルが記録と合うかを確かめ、通ったときだけ承認の欄を書く"
            "（人間の承認の発言の後に 1 回だけ。D50 第6.3節）"
        ),
    )
    approve.set_defaults(command="spread_approve_sealed")
    approve.add_argument("--id", required=True, help="後継の版の識別子")
    approve.add_argument("--by", required=True, help="承認した人の名前")
    approve.add_argument("--comment", default=None, help="承認の記録に残す文")
    approve.add_argument(
        "--successor-root",
        type=Path,
        required=True,
        help="後継の版がある仮の保存先（版管理の外。取り込みに渡した物と同じ）",
    )


def _add_refill_parsers(data: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """元データの再取得（補充）のコマンド（D03 §10 の v1.15、§14.12）。

    `plan`（計画を作る）、`fetch`（取得する・再開する。`--retry-failed` で取得できなかった
    時間を取り直す）、`finalize`（検証して補充分を書き出す）。
    """
    refill = data.add_parser(
        "refill", help="欠落と分類した足を提供元から取り直して補う（D03 §14）"
    ).add_subparsers(dest="refill_command", required=True)

    plan = refill.add_parser(
        "plan", help="承認済み snapshot から取得計画を作り plan_id を表示する（D03 §14.4）"
    )
    plan.set_defaults(command="refill_plan")
    plan.add_argument("--snapshot", required=True, help="承認済み snapshot の識別子")
    plan.add_argument("--calendar", type=Path, required=True, help="取引カレンダー（YAML）")
    plan.add_argument(
        "--provider",
        type=Path,
        required=True,
        help="提供元の設定（configs/datasources/dukascopy_tick_v1.yaml）",
    )
    plan.add_argument(
        "--symbols", nargs="+", default=None, help="絞り込む銘柄（任意。代表例の試行に使う）"
    )
    plan.add_argument(
        "--interval",
        nargs=2,
        metavar=("START", "END"),
        default=None,
        help="絞り込む区間（任意。UTC の時刻 2 つ。足の区間がこの中に収まる対象足だけを残す）",
    )
    plan.add_argument(
        "--out", type=Path, required=True, help="補充の保存先（data/raw/market/refill/）"
    )
    plan.add_argument(
        "--snapshots",
        type=Path,
        default=Path("data/snapshots"),
        help="snapshot の基点（既定は data/snapshots）",
    )
    plan.add_argument(
        "--datasource",
        type=Path,
        default=_DEFAULT_REFILL_DATASOURCE,
        help="原データの列対応の宣言（既定は configs/datasources/legacy_merged_csv_v1.yaml）",
    )
    plan.add_argument(
        "--timeframes",
        type=Path,
        default=_DEFAULT_REFILL_TIMEFRAMES,
        help="時間足定義（既定は configs/calendars/timeframes_v1.yaml）",
    )
    plan.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="原データのパスを解決するリポジトリの位置（既定は現在のディレクトリ）",
    )

    fetch = refill.add_parser(
        "fetch", help="取得計画の時間ファイルを取得し、取得記録に追記する（D03 §14.9）"
    )
    fetch.set_defaults(command="refill_fetch")
    fetch.add_argument("--plan", required=True, help="取得計画の識別子（plan_id）")
    fetch.add_argument(
        "--retry-failed",
        action="store_true",
        help="取得できなかった時間ファイルを取り直しの対象に戻してから取得する（D03 §14.12）",
    )
    fetch.add_argument(
        "--out", type=Path, required=True, help="補充の保存先（data/raw/market/refill/）"
    )
    fetch.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="リポジトリの位置（既定は現在のディレクトリ。補充の保存先の検査に使う）",
    )

    finalize_command = refill.add_parser(
        "finalize",
        help="取得を終えた計画を検証し、合格なら補充分を書き出す（D03 §14.7）",
    )
    finalize_command.set_defaults(command="refill_finalize")
    finalize_command.add_argument("--plan", required=True, help="取得計画の識別子（plan_id）")
    finalize_command.add_argument(
        "--out", type=Path, required=True, help="補充の保存先（data/raw/market/refill/）"
    )
    finalize_command.add_argument(
        "--snapshots",
        type=Path,
        default=Path("data/snapshots"),
        help="snapshot の基点（既定は data/snapshots。計画の入力 snapshot を読む）",
    )
    finalize_command.add_argument(
        "--datasource",
        type=Path,
        default=_DEFAULT_REFILL_DATASOURCE,
        help="原データの列対応の宣言（既定は configs/datasources/legacy_merged_csv_v1.yaml）",
    )
    finalize_command.add_argument(
        "--timeframes",
        type=Path,
        default=_DEFAULT_REFILL_TIMEFRAMES,
        help="時間足定義（既定は configs/calendars/timeframes_v1.yaml）",
    )
    finalize_command.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="原データのパスを解決するリポジトリの位置（既定は現在のディレクトリ）",
    )


# --- accept -----------------------------------------------------------------


def _write_snapshot(
    store: SnapshotStore,
    directory: str,
    pending: PendingSnapshot,
    manifest: SnapshotManifest,
    *,
    provisional_report: IntegrityReport | None = None,
) -> None:
    """検査報告・partition の実体・manifest をこの順で書く（D03 §4 の 7〜8）。

    manifest を最後に書くのは、manifest があるのに実体や報告が無い状態を残さないため
    である。読み取りの関門は manifest と報告の両方を照合するので、manifest が先にできて
    いると「開けない snapshot」が残る。

    `provisional_report` は確定段階で 5〜7 を再実行した場合の暫定報告（人間が分類の根拠に
    した報告）。最終報告と異なるときだけ `integrity_report_provisional.json` として残す
    （D03 §3.7 v1.7。同じなら manifest の2つのダイジェストが一致し、ファイルは要らない）。

    **最初に書き出し先を新しく作る**（D03 §3.7.2、R4）。既にあれば、何も書かずに
    `SnapshotAlreadyExists` で失敗する。暫定ディレクトリも確定ディレクトリも同じ規則で、
    確定済み snapshot の承認と価格基準の宣言記録を黙って失わせない。
    """
    store.create_directory(directory, str(manifest.snapshot_id()))
    store.write_integrity_report(directory, pending.report)
    if provisional_report is not None and manifest.provisional_report_ref != (
        manifest.integrity_report_ref
    ):
        store.write_provisional_report(directory, provisional_report)
    for partition_id, bars in sorted(pending.partition_bars.items(), key=lambda pair: str(pair[0])):
        store.write_partition(directory, partition_id, bars)
    store.write_manifest(directory, manifest)


def _run_accept(args: argparse.Namespace, out: _Writer) -> int:
    """受入れの 1〜8 を実行する（D03 §4、§10 の `accept`）。"""
    datasource = load_datasource(args.datasource)
    calendar = load_calendar(args.calendar)
    timeframe_defs = load_timeframes(args.timeframes)
    symbol_specs = load_symbol_specs(args.symbols)

    service = composition.acceptance_service(
        repo_root=args.repo_root,
        snapshots_root=args.out,
        datasource=datasource,
        calendar=calendar,
        timeframe_defs=timeframe_defs,
    )

    # 受入れの対象は「銘柄仕様 × 宣言された時間足」の組。銘柄の順は仕様の読込が
    # ファイル名の昇順に固定しているので、実行ごとに同じ順になる。識別子は順に依存
    # しないが、失敗の出方を揃えるために順そのものも決めておく。
    targets = [
        (symbol, timeframe_id)
        for symbol in sorted(symbol_specs, key=str)
        for timeframe_id in datasource.timeframes
    ]
    out.line(f"受入れ対象: {len(targets)} ファイル（{len(symbol_specs)} 銘柄）")

    # 補充分は読む前にすべて検算する（保存先・識別子・ファイル・同じ計画の重複・重ねた補充分
    # の渡し漏れ。D03 §14.11・§14.11.1 の W5）。どれかが合わなければ何も書かずに失敗する。
    refills = composition.load_refills_for_acceptance(
        refill_dirs=args.refill,
        repo_root=args.repo_root,
        snapshots_root=args.out,
        correction=datasource.time_label_correction,
    )
    if refills:
        out.lines(summary.accepted_refill_lines(refills))

    created_at = composition.now_utc()
    pending = service.accept(targets, created_at=created_at, refills=refills)
    provisional = str(pending.provisional_id)
    directory = f"{PENDING_DIRECTORY}/{provisional}"

    _write_snapshot(service.store, directory, pending, pending.manifest)

    out.line("")
    out.line(f"暫定の識別子（provisional_id）: {provisional}")
    out.line(f"出力先: {args.out / PENDING_DIRECTORY / provisional}")
    out.line(f"受入れ実行時刻（識別子には含めない）: {created_at}")
    out.line("")
    out.lines(summary.series_lines(pending.manifest))
    out.line("")
    out.lines(summary.partition_lines(pending.manifest))
    out.line("")
    out.lines(summary.findings_lines(pending.report))

    warning_lines = summary.warning_summary_lines(pending.report)
    if warning_lines:
        out.line("")
        out.line("人間の分類が要る警告（分類対象の2種別）の件数規模:")
        out.lines(warning_lines)

    out.line("")
    out.line(
        "暫定 snapshot は as-of ビュー・公開フィードから読めない。"
        " 分類対象の警告（存在すべき足の欠落・休場帯の足）を分類して"
        " `odyssey-fx data classify` を実行すること（D03 §3.7.1 の 1・2、§3.9）"
    )
    return _EXIT_OK


def _run_accept_mt5(args: argparse.Namespace, out: _Writer) -> int:
    """MT5 経路の受入れの 1〜8（D03 §15.3）。規則のファイルは数え方の規則が指すものを読む。

    研究期間の受入れ（`--sealed` なし）は、区分を OANDA MT5 の経路の境界で決め（ADR-0038 第0項の
    1）、封印の区分の足が現れれば何も書かずに失敗する（D03 §16.1、PR #109 の仮置き S2b-7）。原
    ファイルは許可の値なしで読むので、封印の保存先の下と 2024-01-01 を越える要求のファイルは読まない
    （ADR-0036 第8項。`read_symbol_files`）。さらに、読む前に確認済みハッシュの一覧（取得日ごとの
    `configs/datasources/oanda_mt5_m1_verified_raw_<取得日>.yaml`）と照合し、一覧が無い・載って
    いない・ハッシュが違うファイルがあれば何も読まずに止まる（ADR-0036 第8項、D03 §17.7）。画面に
    照合の行を出す（D03 §17.9 の終了条件 6）。暫定 manifest には「品質確認の許可を要しなかった」と
    記録する（ADR-0036 第7項）。`--sealed` は封印の取り込み（`_run_accept_mt5_sealed`）。
    """
    if args.sealed:
        return _run_accept_mt5_sealed(args, out)
    if args.manifest_copy is not None:
        raise ConfigError("--manifest-copy は --sealed のときだけ使う")
    rules = mt5_app.load_mt5_rules(args.repo_root)
    datasource = mt5_app.load_datasource(args.repo_root)
    raw_root = args.raw_root if args.raw_root is not None else args.repo_root / datasource.root
    months = (
        None if args.months is None else [(int(text[:4]), int(text[5:7])) for text in args.months]
    )
    verified = mt5_app.load_verified_raw(args.repo_root, args.fetch_date)
    created_at = composition.now_utc()
    pending = mt5_app.accept_mt5_in_memory(
        rules=rules,
        datasource=datasource,
        raw_dir=raw_root / args.fetch_date,
        symbol=Symbol(args.symbol),
        variant=TimeRuleVariant(args.variant),
        created_at=created_at,
        boundaries=SealedAccessBoundaries(acquisition_start=None),
        code_version=composition.code_version(),
        verified=verified,
        months=months,
        docs_manifest_copy=args.repo_root / datasource.docs_copy_for(args.fetch_date),
    )
    sources = pending.manifest.sources
    unmatched = [item.path for item in sources if verified.sha256_of(item.path) != item.sha256]
    if unmatched:  # pragma: no cover - 読む前の照合で止まる（照合の行が事実と違わないための検査）
        raise HoldoutAccessViolation(
            f"{len(unmatched)} source file(s) of the snapshot are not in the verified hash list"
            f" {verified.source} with the same SHA-256 (first: {unmatched[0]}); nothing is written"
        )
    pending = PendingSnapshot(
        manifest=pending.manifest.with_quality_read(QualityReadRecord(permit_required=False)),
        report=pending.report,
        partition_bars=pending.partition_bars,
    )
    provisional = str(pending.provisional_id)
    store = composition.snapshot_store(args.out)
    _write_snapshot(store, f"{PENDING_DIRECTORY}/{provisional}", pending, pending.manifest)
    out.line(f"暫定の識別子（provisional_id）: {provisional}")
    out.line(
        f"時刻の規則の表: {rules.table.table_id} 版 {rules.table.version}"
        f"（{rules.table.sha256}）、変換の組 {args.variant}"
    )
    out.line(
        f"数え方の規則: {rules.counting.rules_id} 版 {rules.counting.version}"
        f"（{rules.counting.sha256}）"
    )
    out.line(f"カレンダー: {rules.calendar.id} 版 {rules.calendar.version}")
    # 省いた指示も実際に解決した値を出す（D12-125）。年月は manifest にも残る。
    mt5_record = pending.manifest.conversion.mt5
    used = () if mt5_record is None else mt5_record.months
    out.line(f"受け入れた年月（API の時刻）: {' '.join(used) if used else 'なし'}")
    out.line(f"原データの保存先: {(raw_root / args.fetch_date).as_posix()}")
    out.line(
        f"確認済みハッシュの一覧との照合: 一致（受け入れた原ファイル {len(sources)} 件がすべて"
        f"一覧 {verified.source}（SHA-256 {verified.source_sha256}）に載り、読む前のハッシュが"
        "一致した。D03 §17.7）"
    )
    out.lines(summary.series_lines(pending.manifest))
    out.lines(summary.findings_lines(pending.report))
    # 観測できない項目の一覧は画面出力にだけ毎回出す（D03 §15.6 の 5。検査報告には入れない）。
    out.lines(summary.unobservable_lines())
    return _EXIT_OK


def _run_verify_raw_mt5(args: argparse.Namespace, out: _Writer) -> int:
    """研究期間の原ファイルの確認の読み取り（D03 §17.4。関所の品質確認の許可の下。1 通貨）。

    出力は件数・保存先・ハッシュ・合否と不合格の理由の種類の名前・閲覧の識別子だけ（ADR-0040
    第1項の 5）。時刻・区間・価格を出さない。終了コードは、すべて合格なら 0、不合格のファイルが
    あれば 1、途中で止めた・許可が出ない・読む前の照合に外れたときも 1。
    """
    # 確認の読み取りの結線（関所を含む）は使うときだけ読み込む（探索・run の経路の CLI の import で
    # 関所を読み込まないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import research_raw_verify as verify
    from odyssey_fx.app.quality_check import QualityCheckRefused

    if args.out is not None and args.out.exists():
        raise ConfigError(f"--out {args.out} は既にある（上書きしない）")
    try:
        verification = verify.verify_research_raw(
            repo_root=args.repo_root,
            fetch_date=args.fetch_date,
            symbol=Symbol(args.symbol),
            raw_root=args.raw_root,
        )
    except QualityCheckRefused as refused:
        out.line(f"確認の読み取りを始めなかった（何も読んでいない）: {refused}")
        return _EXIT_FAILED
    except verify.ResearchVerifyStopped as stopped:
        verification = stopped.verification
        last = verification.result.verdicts[-1]
        out.line(
            f"確認の読み取りを途中で停止した（閲覧の識別子 {verification.access_id}。終了の行は"
            "「途中で停止」）。違反の判定に回すかは人間が決める（ADR-0040 第3項の 4）"
        )
        reason = "" if last.reason is None else last.reason.value
        out.line(f"止めたファイル: {last.location} {last.sha256} {reason}")
        out.line(f"読まなかったファイル: {verification.result.unread} 件")
        _write_verification(args.out, verify.verification_payload(verification))
        return _EXIT_FAILED
    result = verification.result
    out.line(
        f"品質確認の閲覧の識別子: {verification.access_id}（許可の下で読んだ。終了の行は「完了」）"
    )
    out.line(f"取得記録の SHA-256: {verification.fetch_manifest_sha256}")
    out.line(f"設定のダイジェスト: {verification.config_digest}")
    for item in result.verdicts:
        reason = "" if item.reason is None else f" {item.reason.value}"
        out.line(f"{'PASS' if item.passed else 'FAIL'} {item.location} {item.sha256}{reason}")
    out.line(f"合格 {result.passed} 件、不合格 {result.failed} 件")
    _write_verification(args.out, verify.verification_payload(verification))
    return _EXIT_OK if result.failed == 0 else _EXIT_FAILED


def _write_verification(path: Path | None, payload: Mapping[str, object]) -> None:
    """確認の読み取りの結果の JSON を書く（`path` が無ければ書かない。既にあれば書かない）。"""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _run_accept_mt5_sealed(args: argparse.Namespace, out: _Writer) -> int:
    """封印の取り込みの受入れ（ADR-0037 第1項の 2 の 2、D03 §16.3。関所の品質確認の許可の下）。

    出力は件数・時刻・区間・ハッシュ・合否だけ（ADR-0037 第1項の 4、D03 §16.4）。許可が出ない・
    記録に失敗したときは何も読まずに失敗する（ADR-0036 第7項）。
    """
    # 封印の取り込みの結線（関所を含む）は使うときだけ読み込む（探索・run の経路の CLI の import で
    # 関所を読み込まないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import sealed_intake
    from odyssey_fx.app.quality_check import QualityCheckRefused

    if args.raw_root is not None or args.months is not None:
        raise ConfigError(
            "--sealed では --raw-root と --months を使わない（原データは"
            " data/raw/oanda_mt5_sealed/<取得日>/ に置き、取得の回 × 通貨 × 組で 1 つの snapshot に"
            "する。D03 §16.3.3）"
        )
    if args.manifest_copy is None:
        raise ConfigError("--sealed には --manifest-copy（取得記録の版管理の写し）が要る")
    store = composition.snapshot_store(args.out)

    def write(pending: PendingSnapshot) -> str:
        directory = f"{PENDING_DIRECTORY}/{pending.provisional_id}"
        _write_snapshot(store, directory, pending, pending.manifest)
        return directory

    try:
        accepted = sealed_intake.accept_sealed(
            repo_root=args.repo_root,
            fetch_date=args.fetch_date,
            symbol=Symbol(args.symbol),
            variant=TimeRuleVariant(args.variant),
            manifest_copy=args.manifest_copy,
            snapshots_root=args.out,
            created_at=composition.now_utc(),
            code_version=composition.code_version(),
            write=write,
        )
    except QualityCheckRefused as refused:
        out.line(f"封印の取り込みの受入れを始めなかった（何も読んでいない）: {refused}")
        return _EXIT_FAILED
    pending = accepted.pending
    mt5_record = pending.manifest.conversion.mt5
    quality = pending.manifest.quality_read
    out.line(f"暫定の識別子（provisional_id）: {pending.provisional_id}")
    out.line(f"品質確認の閲覧の識別子: {quality.access_id if quality else ''}（許可の下で読んだ）")
    if mt5_record is not None:
        table = mt5_record.time_rule_table
        out.line(f"時刻の規則の表: {table}、変換の組 {args.variant}")
        out.line(f"受け入れた要求（API の時刻の年月）: {' '.join(mt5_record.months)}")
    out.line(f"原データの保存先: {accepted.raw_location}")
    out.line(
        f"銘柄の検査（D03 §16.3.1 の検査 3）: 合格（取得記録の point・digits・chart_mode と"
        f" {accepted.symbol_spec}・列対応の宣言の価格基準が一致）"
    )
    out.lines(summary.series_lines(pending.manifest))
    out.lines(summary.sealed_partition_lines(pending.manifest))
    out.lines(summary.findings_lines(pending.report))
    out.lines(summary.unobservable_lines())
    return _EXIT_OK


# --- classify ---------------------------------------------------------------


def _read_partitions(
    store: SnapshotStore,
    snapshot_dir: str,
    manifest: SnapshotManifest,
    read_permit: QualityReadPermit | None = None,
) -> dict[PartitionId, tuple[Bar, ...]]:
    """manifest に記録された partition の足をすべて読む。

    封印の区分の partition は、品質確認の許可の値が覆うときだけ読める（`read_partition` が
    確かめる。ADR-0036 第9項の 3）。
    """
    return {
        record.partition_id: tuple(
            store.read_partition(snapshot_dir, record.partition_id, read_permit=read_permit)
        )
        for record in manifest.partitions
    }


def _rerun_calendar(
    decisions_file: ClassificationDecisionFile, manifest: SnapshotManifest
) -> TradingCalendar:
    """確定段階の再実行に使うカレンダーを決める（D03 §4 の 9・除外規則）。

    分類ファイルがカレンダーを指していればそれを使う。指していないのに再実行が要る
    （セッション外データ異常の分類がある）場合は失敗させる。カレンダーを変えない再実行でも、
    暫定 snapshot と同じ版のカレンダーを分類ファイルの `calendar` に書いてもらう
    （D03 v1.8 §10、2026-09-24 の人間の決定）。
    """
    if decisions_file.calendar is None:
        raise ConfigError(
            "セッション外データ異常（OUT_OF_SESSION_DATA）の分類があるので、受入れの 5〜7 を"
            " 再実行して足を除外する必要がある（D03 §4 の除外規則）。分類ファイルの"
            " `calendar` に再実行で使うカレンダーを書くこと。カレンダーを変えない場合は"
            f" 暫定 snapshot と同じ {manifest.conversion.calendar_id} 版"
            f" {manifest.conversion.calendar_version} のファイルを指す"
        )
    # カレンダーの識別と版の検査（休場・営業例外には同じカレンダーの版の引き上げが要る）は
    # 確定（`acceptance.finalize`）が分類の内容と合わせて行う。
    return decisions_file.calendar


def _mt5_rules_for(repo_root: Path, manifest: SnapshotManifest) -> mt5_app.Mt5Rules:
    """MT5 経路の snapshot の規則（封印の snapshot は封印用の数え方の規則。D03 §16.2）。"""
    from odyssey_fx.app import sealed_intake  # 使うときだけ読み込む（関所を含むため）

    if sealed_intake.is_sealed_snapshot(manifest):
        return mt5_app.load_mt5_rules(repo_root, mt5_app.SEALED_COUNTING_RULES)
    return mt5_app.load_mt5_rules(repo_root)


def _mt5_boundaries(repo_root: Path, manifest: SnapshotManifest) -> Mt5Boundaries:
    """MT5 経路の snapshot の確定段階の再実行の区分の境界（ADR-0038 第1項）。

    封印の snapshot は窓の設定の取得の開始時点で作る。研究期間の snapshot は今までの境界のまま
    （研究期間の足だけを持つので、どちらの境界でも研究履歴になる。受入れが封印の区分の足を
    拒むので、再実行で 2024 年以降の足が現れることは無い）。
    """
    from odyssey_fx.app import sealed_intake  # 使うときだけ読み込む（関所を含むため）

    if sealed_intake.is_sealed_snapshot(manifest):
        return load_sealed_window(repo_root / SEALED_WINDOW_PATH).boundaries
    return INITIAL_ACCESS_BOUNDARIES


def _classify_compute(
    args: argparse.Namespace,
    out: _Writer,
    store: SnapshotStore,
    pending_directory: str,
    manifest: SnapshotManifest,
    report: IntegrityReport,
    read_permit: QualityReadPermit | None,
) -> tuple[PendingSnapshot, PendingSnapshot, FinalizedSnapshot]:
    """分類を当てて最終 snapshot をメモリの上に作る（書き出さない。D03 §4 の 9）。

    封印の snapshot は品質確認の許可の下で呼ばれ、暫定 partition を許可の値で読む。
    """
    # **暫定 snapshot の内容が記録どおりかを、何かを再利用する前に確かめる**（D03 §4
    # 「再実行の入力」）。分類は暫定 partition を読み戻して最終 snapshot を組み立てるので、
    # 照合しないと、書き換えられた足がそのまま正当な partition として記録される。
    provisional = PendingSnapshot(
        manifest=manifest,
        report=report,
        partition_bars=_read_partitions(store, pending_directory, manifest, read_permit),
    )
    require_recorded_content(manifest, report, provisional.partition_bars)

    # 分類の系列（`all` を含む）は、暫定 snapshot が実際に持つ系列から解決する。
    decisions_file = load_classification_decisions(
        args.decisions, [record.series_id for record in manifest.series]
    )
    decisions = decisions_file.decisions

    if requires_rerun(decisions, calendar_changed=decisions_file.calendar is not None):
        # カレンダーの新版を伴う分類、またはセッション外データ異常の分類があれば、受入れの
        # 5〜7（カレンダー照合・上位足の生成・partition 分け）を再実行する（D03 §4 の 9）。
        calendar = _rerun_calendar(decisions_file, manifest)
        excluded = out_of_session_exclusions(provisional, decisions)
        out.line(
            f"受入れの 5〜7 を再実行する（カレンダー {calendar.id} 版 {calendar.version}、"
            f"除外する休場帯の足 {len(excluded)} 本）（D03 §4 の 9）"
        )
        out.line("原ファイルは読み直さず、暫定 snapshot の足をそのまま使う")
        # **原ファイルを読み直さない**。読み直すと、人間が分類の根拠にした報告には無かった
        # 内容（原ファイルの差し替え・価格の書き換え・設定の変更）が最終 snapshot に
        # 入りうる。
        if manifest.conversion.mt5 is not None:
            # MT5 経路: 1 分足と取得の範囲を再利用して区分と上位足を作り直す（D03 §15.3 の 8）。
            final = reaccept_mt5(
                provisional,
                calendar=calendar,
                timeframe_defs=load_timeframes(args.timeframes),
                targets=_mt5_rules_for(args.repo_root, manifest).targets,
                boundaries=_mt5_boundaries(args.repo_root, manifest),
                excluded=excluded,
            )
        else:
            final = reaccept_with_calendar(
                provisional,
                calendar=calendar,
                timeframe_defs=load_timeframes(args.timeframes),
                boundaries=INITIAL_ACCESS_BOUNDARIES,
                aggregation_targets=composition.AGGREGATION_TARGETS,
                excluded=excluded,
            )
        # 突き合わせは暫定報告と再実行後の報告の和集合に対して行う。再実行が新たな警告を
        # 生んだ場合は、未分類として列挙されて失敗する（D03 §4 の反復的な分類）。
        finalized = finalize(final, decisions, provisional=provisional)
    else:
        final = provisional
        finalized = finalize(final, decisions)
    return provisional, final, finalized


def _run_classify(args: argparse.Namespace, out: _Writer) -> int:
    """分類を記入して snapshot を確定する（D03 §4 の 9、§10 の `classify`）。

    MT5 経路の snapshot は、受入れの閲覧の「完了」の終了の行を先に確かめる（ADR-0036 第7項）。
    封印の区分の partition を持つ snapshot は、分類・確定を関所の品質確認の許可の下で行い
    （ADR-0037 第1項の 3 の 3）、終了の行を書けた後にだけ最終 snapshot を書く。
    """
    # 封印の取り込みの結線（関所を含む）は使うときだけ読み込む（探索・run の経路の CLI の import で
    # 関所を読み込まないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import sealed_intake
    from odyssey_fx.app.quality_check import QualityCheckRefused, run_quality_check

    store = composition.snapshot_store(args.out)
    pending_directory = f"{PENDING_DIRECTORY}/{args.pending}"

    manifest = store.read_manifest(pending_directory)
    report = store.read_integrity_report(pending_directory)
    if str(manifest.snapshot_id()) != args.pending:
        raise ConfigError(
            f"{pending_directory} の manifest は暫定の識別子 {manifest.snapshot_id()} を"
            f" 表しており、指定された {args.pending} と一致しない（D03 §3.7.1）"
        )
    sealed_intake.require_acceptance_completed(args.repo_root, manifest, pending_directory)
    if sealed_intake.is_sealed_snapshot(manifest):
        request = sealed_intake.finalize_request(args.repo_root, manifest)
        try:
            provisional, final, finalized = run_quality_check(
                repository_root=args.repo_root,
                request=request,
                tool=lambda permit: sealed_intake.without_values(
                    "classifying the sealed partitions",
                    lambda: _classify_compute(
                        args, out, store, pending_directory, manifest, report, permit
                    ),
                ),
            )
        except QualityCheckRefused as refused:
            out.line(f"分類・確定を始めなかった・結果を出さなかった: {refused}")
            return _EXIT_FAILED
    else:
        provisional, final, finalized = _classify_compute(
            args, out, store, pending_directory, manifest, report, None
        )
    final_id = str(finalized.snapshot_id)

    # 既に確定済みの snapshot は**上書きしない**。同じ原ファイル・設定・分類なら同じ最終
    # 識別子になるので、確定をもう一度実行すると同じディレクトリを指す。そこには既に
    # 承認（`approval`）と価格基準の宣言記録（`declaration_record`）が入っているかもしれず、
    # 書き直すとそれらが消える。承認は人間の確認の記録なので、黙って失わせない。
    # 検査は書き出しの最初に書き出し先を新しく作ることで行う（`_write_snapshot`、R4）。
    # 失敗しても暫定ディレクトリは畳まないので、分類をやり直せる。
    _write_snapshot(
        store,
        final_id,
        final,
        finalized.manifest,
        provisional_report=None if final is provisional else provisional.report,
    )

    # 実体を最終ディレクトリへ書き終えてから暫定ディレクトリを畳む。先に消すと、
    # 書き出しが途中で失敗したときに暫定も確定も残らない。
    shutil.rmtree(args.out / PENDING_DIRECTORY / args.pending, ignore_errors=True)

    resolved = finalized.manifest.resolved_classifications
    out.line("")
    out.line(f"最終の識別子（snapshot_id）: {final_id}")
    out.line(f"確定先: {args.out / final_id}")
    recorded = finalized.manifest.closure_decisions
    out.line(f"記入した分類: {len(recorded)} 件（警告ごとに解決すると {len(resolved)} 件）")
    out.lines(summary.resolved_lines(finalized.manifest))
    out.line("")
    out.line(
        "確定しただけでは読めない。`odyssey-fx data approve` で承認を記入するまで、"
        " as-of ビュー・公開フィードから読み取り対象にならない（D03 §3.7.1 の 3）"
    )
    if finalized.manifest.conversion.mt5 is not None:
        # MT5 経路の snapshot だけ（D03 §15.6 の 5。一覧は MT5 経路の 1 分足についての記述）。
        out.lines(summary.unobservable_lines())
    return _EXIT_OK


# --- approve ----------------------------------------------------------------


def _run_approve(args: argparse.Namespace, out: _Writer) -> int:
    """承認と価格基準の宣言記録を記入する（D03 §3.7.1 の 2、§10 の `approve`）。"""
    # 封印の取り込みの結線（関所を含む）は使うときだけ読み込む（探索・run の経路の CLI の import で
    # 関所を読み込まないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import sealed_intake
    from odyssey_fx.app.quality_check import QualityCheckRefused, run_quality_check

    if PENDING_DIRECTORY in Path(args.snapshot).parts:
        raise ConfigError(
            f"{args.snapshot!r} は暫定 snapshot である。暫定 snapshot は承認の対象に"
            " ならず、常に読めない（D03 §3.7.1 の 1・3）"
        )

    store = composition.snapshot_store(args.out)
    manifest = store.read_manifest(args.snapshot)
    report = store.read_integrity_report(args.snapshot)
    if str(manifest.snapshot_id()) != args.snapshot:
        raise ConfigError(
            f"{args.snapshot} の manifest は識別子 {manifest.snapshot_id()} を表しており、"
            " ディレクトリ名と一致しない。確定段階を経た snapshot だけを承認できる"
            "（D03 §3.7.1 の 2）"
        )
    if manifest.is_approved:
        raise ConfigError(
            f"{args.snapshot} は既に承認されている"
            f"（承認者 {manifest.approval.approved_by if manifest.approval else ''}）"
        )
    # MT5 経路の snapshot は、受入れの閲覧の「完了」の終了の行を確かめる（ADR-0036 第7項）。
    sealed_intake.require_acceptance_completed(args.repo_root, manifest, args.snapshot)

    def verify(read_permit: QualityReadPermit | None) -> None:
        # 承認は「この内容でよい」という人間の確認なので、**承認の時点で**内容が manifest の
        # 記録どおりであることを確かめる。読み取りの関門でも同じ検査をするが、そこで初めて
        # 気づく形だと「承認済みなのに読めない snapshot」ができてしまう（D03 §3.7.1）。
        # 確定段階で再実行した snapshot は暫定報告も照合する（D03 §3.7 v1.7）。
        provisional_report = store.read_provisional_report_for(args.snapshot, manifest)
        require_recorded_content(
            manifest,
            report,
            _read_partitions(store, args.snapshot, manifest, read_permit),
            provisional_report=provisional_report,
        )

        # 確定段階を経た snapshot だけが承認できる形にする。分類を飛ばした承認を防ぐため、
        # 読み取りの関門と同じ規則で、暫定報告と最終報告の和集合の分類対象の警告に分類が過不足
        # なく対応し、解決済みの分類がそれと一致することを確かめる（D03 §4 の 9 v1.7）。
        require_recorded_classification(
            manifest,
            report,
            report if provisional_report is None else provisional_report,
            error=ConfigError,
        )

    if sealed_intake.is_sealed_snapshot(manifest):
        # 封印の区分の partition を読む承認の検算は、関所の品質確認の許可の下で行い、終了の行を
        # 書けた後にだけ承認を記入する（ADR-0037 第1項の 3 の 3、ADR-0036 第7項）。
        try:
            run_quality_check(
                repository_root=args.repo_root,
                request=sealed_intake.finalize_request(args.repo_root, manifest),
                tool=lambda permit: sealed_intake.without_values(
                    "verifying the sealed partitions", lambda: verify(permit)
                ),
            )
        except QualityCheckRefused as refused:
            out.line(f"承認の検算を始めなかった・結果を出さなかった: {refused}")
            return _EXIT_FAILED
    else:
        verify(None)

    approved_at = composition.now_utc()
    finalized = FinalizedSnapshot(manifest=manifest)
    approved = approve(
        finalized,
        Approval(approved_by=args.by, approved_at=approved_at, comment=args.comment),
    )
    # 価格基準の宣言の記録（誰がいつ宣言したか）は識別子の計算対象外である（D03 §3.7.1）。
    # 承認と同じ操作で記入するので、承認者と承認時刻をそのまま宣言の記録に使う。
    approved = _with_declaration_record(
        approved, DeclarationRecord(declared_by=args.by, declared_at=approved_at)
    )
    if str(approved.snapshot_id()) != args.snapshot:  # pragma: no cover - 対象外のはず
        raise ConfigError(
            "承認と宣言の記録が識別子を変えてしまった。どちらも識別子の計算対象では"
            " ないはずである（D03 §3.7.1）"
        )
    store.write_manifest(args.snapshot, approved)

    out.line(f"承認しました: {args.snapshot}")
    out.line(f"承認者: {args.by}")
    out.line(f"承認日時（識別子には含めない）: {approved_at}")
    if args.comment:
        out.line(f"コメント: {args.comment}")
    out.line(f"価格基準の宣言: {approved.basis_declaration.value.value}（検証済みではない）")
    return _EXIT_OK


# --- refill（D03 §14）---------------------------------------------------------


def _refill_filter(args: argparse.Namespace) -> RefillFilter:
    """絞り込みの引数を読む（D03 §14.4 の 5）。"""
    try:
        symbols = None if args.symbols is None else tuple(Symbol(code) for code in args.symbols)
        interval = (
            None
            if args.interval is None
            else Interval(
                start=UtcTime.parse(args.interval[0]), end=UtcTime.parse(args.interval[1])
            )
        )
        return RefillFilter(symbols=symbols, interval=interval)
    except (KernelValueError, ValueError) as exc:
        raise ConfigError(f"絞り込みの指定が読めない: {exc}") from exc


#: 補充の保存先（リポジトリからの相対。D03 §14.11）。
_REFILL_ROOT = Path("data/raw/market/refill")


def _refill_root(args: argparse.Namespace) -> Path:
    """`--out` が所定の補充の保存先 `<repo-root>/data/raw/market/refill` であることを確かめる。

    snapshot の下や任意の場所に補充のファイルを書かない（D03 §14.2 の原則2・§14.11）。
    リンクを解いた絶対パスで比べ、違えば何も書かずに設定の誤りとして止める。
    """
    expected = (args.repo_root / _REFILL_ROOT).resolve()
    given = args.out.resolve()
    if given != expected:
        raise ConfigError(
            f"--out は補充の保存先 {expected} でなければならない（指定: {given}。"
            "D03 §14.11）。何も書いていない"
        )
    return Path(args.out)


def _run_refill_plan(args: argparse.Namespace, out: _Writer) -> int:
    """取得計画を作る（D03 §14.4・§14.10・§14.12 の出来事1）。"""
    refill_root = _refill_root(args)
    datasource = load_datasource(args.datasource)
    timeframe_defs = load_timeframes(args.timeframes)
    calendar, calendar_ref = load_calendar_ref(args.calendar)
    provider = load_refill_provider(args.provider)
    plan = composition.prepare_refill_plan(
        snapshot_id=args.snapshot,
        snapshots_root=args.snapshots,
        repo_root=args.repo_root,
        datasource=datasource,
        timeframe_defs=timeframe_defs,
        calendar=calendar,
        calendar_ref=calendar_ref,
        provider=provider,
        refill_filter=_refill_filter(args),
    )
    plan_id = create_plan(plan, composition.refill_store(refill_root))
    out.lines(summary.refill_plan_lines(plan, plan_id))
    out.line("")
    out.line(
        "取得は `odyssey-fx data refill fetch --plan "
        f"{plan_id} --out {args.out} --repo-root {args.repo_root}` で行う"
        "（中断しても同じコマンドで再開できる）"
    )
    return _EXIT_OK


def _run_refill_fetch(args: argparse.Namespace, out: _Writer) -> int:
    """取得する・再開する（D03 §14.9・§14.12 の出来事2・9）。"""
    report = fetch_plan(
        args.plan,
        store=composition.refill_store(_refill_root(args)),
        source=composition.tick_archive_source(),
        retry_failed=args.retry_failed,
    )
    out.lines(summary.refill_fetch_lines(report))
    return _EXIT_OK


def _run_refill_finalize(args: argparse.Namespace, out: _Writer) -> int:
    """検証して補充分を書き出す（D03 §14.7・§14.11・§14.12 の出来事10・11）。

    不合格なら何も書き出さず、検証の結果を取得記録に追記して終了コード 1 で終える。
    """
    report = composition.finalize_refill_plan(
        plan_id=args.plan,
        refill_root=_refill_root(args),
        snapshots_root=args.snapshots,
        repo_root=args.repo_root,
        datasource=load_datasource(args.datasource),
        timeframe_defs=load_timeframes(args.timeframes),
    )
    out.lines(summary.refill_finalize_lines(report))
    if report.passed:
        out.line("")
        out.line(
            "受入れは `odyssey-fx data accept ... --datasource <列対応の宣言> --refill"
            f" {args.out / str(report.refill_id)}` で行う（原データと補充分を合わせる）。"
            "列対応の宣言は、補充分の入力 snapshot と同じ補正規則のものを使う（補正後の"
            " snapshot なら configs/datasources/legacy_merged_csv_v3.yaml、補正なしなら"
            " configs/datasources/legacy_merged_csv_v2.yaml。違えば受入れは失敗する。D03 §4 の"
            " v1.19）"
        )
        return _EXIT_OK
    return _EXIT_FAILED


def _with_declaration_record(
    manifest: SnapshotManifest, record: DeclarationRecord
) -> SnapshotManifest:
    """宣言の記録を記入した manifest を返す（D03 §3.7）。

    `SnapshotManifest` は識別子の計算対象になる列だけに専用の差し替え関数を持つので、
    計算対象外のこの記録はここで組み直す。識別子は変わらない。
    """
    return SnapshotManifest(
        created_at=manifest.created_at,
        basis_declaration=BasisDeclaration(
            value=manifest.basis_declaration.value,
            verified=manifest.basis_declaration.verified,
        ),
        sources=manifest.sources,
        conversion=manifest.conversion,
        series=manifest.series,
        partitions=manifest.partitions,
        integrity_report_ref=manifest.integrity_report_ref,
        closure_decisions=manifest.closure_decisions,
        legacy_access=manifest.legacy_access,
        declaration_record=record,
        approval=manifest.approval,
        provisional_report_ref=manifest.provisional_report_ref,
        resolved_classifications=manifest.resolved_classifications,
        sealed_initial_states=manifest.sealed_initial_states,
        quality_read=manifest.quality_read,
    )


# --- run -------------------------------------------------------------------


#: 書式 v1 だけが引数で受ける環境の3つ（v2 は実験設定の `environment` で指す。D07 §18.2）。
_ENVIRONMENT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("calendar", "--calendar"),
    ("timeframes", "--timeframes"),
    ("symbols", "--symbols"),
)


def _load_run_configs(
    args: argparse.Namespace,
) -> tuple[
    TradingCalendar,
    dict[str, TimeframeDefinition],
    dict[Symbol, SymbolSpec],
    ExperimentConfig,
    ExperimentV2 | None,
]:
    """run に要る設定を読む（D01 §10.1、D07 §18.5）。

    実験設定の `schema_version` で分岐する。書式 v1 は取引カレンダー・時間足定義・銘柄仕様を
    コマンドの引数で受け、書式 v2 は実験設定の `environment` から読む（D07 §18.2）。**v2 に
    引数も与えた場合は拒否する**。同じものを2か所で指せると、どちらが使われたかが実験設定
    だけからは読めなくなる。

    時間足定義を先に読むのは、系列の文字列（`USDJPY/1h/bid`）が時間足の版を持たず、版を
    定義の読込結果から解決するためである（D03 §3.1）。
    """
    given = [option for name, option in _ENVIRONMENT_OPTIONS if getattr(args, name) is not None]
    if experiment_schema_version(args.experiment) == 2:
        if given:
            raise ConfigError(
                f"書式 v2 の実験設定では {', '.join(given)} を渡さない。取引カレンダー・時間足"
                "定義・銘柄仕様は実験設定の `environment` で指す（D07 §18.2）"
            )
        loaded = load_experiment_v2(
            args.experiment,
            repo_root=args.repo_root,
            registry=INITIAL_CATALOG,
            metric_set_versions=METRIC_SET_VERSIONS,
        )
        if loaded.search is not None:
            raise ConfigError(
                f"{args.experiment}: 探索の実験（search_plan / split が NONE でない）は `run` では"
                " 実行できない。fold ごとの run は探索の実験の経路が組み立てる（D09 §6.2・§11.4）"
            )
        environment = loaded.environment
        return (
            environment.calendar,
            dict(environment.timeframe_defs),
            dict(environment.symbol_specs),
            loaded.experiment,
            loaded,
        )
    missing = [option for name, option in _ENVIRONMENT_OPTIONS if getattr(args, name) is None]
    if missing:
        raise ConfigError(
            f"書式 v1 の実験設定には {', '.join(missing)} が要る（取引カレンダー・時間足定義・"
            "銘柄仕様を引数で渡す）"
        )
    calendar = load_calendar(args.calendar)
    timeframe_defs = dict(load_timeframes(args.timeframes))
    symbol_specs = dict(load_symbol_specs(args.symbols))
    experiment = load_experiment(args.experiment, timeframe_defs, INITIAL_CATALOG)
    return calendar, timeframe_defs, symbol_specs, experiment, None


def _run_run(args: argparse.Namespace, out: _Writer) -> int:
    """実験設定から1回の run を実行する（D06 §4.2、§10 の `run`）。"""
    calendar, timeframe_defs, symbol_specs, experiment, v2 = _load_run_configs(args)

    out.line(f"実験: {experiment.experiment_id} v{experiment.version}")
    if v2 is not None:
        out.line(f"仮説: {v2.hypothesis}")
    out.line(f"snapshot: {experiment.snapshot_ref.snapshot_id}")
    out.line(f"run 区間: {experiment.run_interval}")
    out.line(f"執行系列: {experiment.execution_series}")
    scenario = experiment.delay_scenario
    out.line(
        "遅延シナリオ: なし"
        if scenario is None
        else f"遅延シナリオ: {scenario.id} v{scenario.version}（規則 {len(scenario.rules)} 件）"
    )

    outcome = composition.execute_run(
        experiment=experiment,
        calendar=calendar,
        timeframe_defs=timeframe_defs,
        symbol_specs=symbol_specs,
        snapshots_root=args.snapshots,
        artifacts_root=args.out,
        repo_root=args.repo_root,
        replace=args.replace,
        swap_tables_root=args.swap_tables,
    )
    result = outcome.result

    out.line("")
    out.line(f"実行の識別子（run_id）: {outcome.run_id}")
    out.line(f"出力先: {outcome.directory}")
    out.line(f"結末: {result.status.value}")
    out.line(f"完了した取引: {result.trade_count} 件")
    out.line(f"生成した取引機会: {result.opportunity_count} 件")
    out.line(f"解決できなかった足内競合: {result.unresolved_intrabar_count} 件")
    # 計上した run は値の版の全体の識別子（64 桁。照合しやすいよう省略しない）を出す（D34 §5.4、
    # 仮置き 14【決定】）。識別子は run の設定に渡したのと同じ実験の参照から取る。
    swap_ref = experiment.swap_table_ref
    out.line(
        "swap / rollover の計上: "
        + (
            summary.swap_modeled_text(
                None if swap_ref is None else swap_ref.version_id, result.swap_assumed_count
            )
            if result.swap_modeled
            else "なし（ADR-0029）"
        )
    )
    # 幅の表を使う run だけ 1 行（D50 第6.1節。実装 PR 4 の確認ページ 1 回目の軽い確認 b）。
    if result.spread_table_fill_count is not None:
        table_ref = experiment.spread_table_ref
        out.line(
            summary.spread_table_text(
                None if table_ref is None else table_ref.version_id, result.spread_table_fill_count
            )
        )
    summaries = result.summaries
    if summaries is not None:
        out.line("")
        out.line(f"確定損益: {summaries.realized}")
        out.line(f"含み込み資産: {summaries.equity_with_mtm}（参考値）")
        out.line(f"仮決済損益: {summaries.hypothetical_closed}（参考値）")
    if result.status is not RunStatus.COMPLETED:
        out.line("")
        out.line(
            "この run は正常完走していない。評価は指標を算出せず、状態と診断だけを出す（D07 §10.1）"
        )
    out.line("")
    # 評価は run と同じカレンダーを受け取る（D07 §4.1 v2.0。違えば C10 で不合格）。
    # パスに空白などがあってもそのまま貼り付けて動くよう、シェル向けに引用して組み立てる。
    # 書式 v2 はカレンダーを実験設定の `environment` で指すので、そのパスを案内する。
    calendar_path = args.calendar if v2 is None else v2.environment.calendar_path
    command = shlex.join(
        [
            "odyssey-fx",
            "evaluate",
            "--run",
            str(outcome.run_id),
            "--calendar",
            str(calendar_path),
            "--out",
            str(args.out),
        ]
    )
    out.line(f"評価するには `{command}` を実行すること")
    return _EXIT_OK


# --- evaluate ---------------------------------------------------------------


def _run_evaluate(args: argparse.Namespace, out: _Writer) -> int:
    """保存済みの run を評価する（D07 §4・§8、§10 の `evaluate`）。"""
    try:
        run_id = RunId(ContentDigest.sha256(args.run))
    except KernelValueError as exc:
        raise ConfigError(
            f"`--run` は実行の識別子（16進64文字）を書くこと（{args.run!r}）: {exc}"
        ) from exc

    if args.metric_set_version not in METRIC_SET_VERSIONS:
        # **式のある版だけを受ける**。版の番号だけを変えても評価は現在の版の式で実行されるので、
        # 「別の指標集合で作った」と名乗る成果物ができてしまう（D07 §9.2 は版を評価の
        # 識別子の材料にしている）。実装が持つのは版 2 と版 3（D07 §5.5・§5.6。実装 PR の
        # 仮置き 53）。
        raise ConfigError(
            f"指標集合の版 {args.metric_set_version} の式は無い。"
            f" この実装が持つのは版 {sorted(METRIC_SET_VERSIONS)} である（D07 §5.5・§5.6）"
        )
    calendar = load_calendar(args.calendar)
    outcome = composition.evaluate_saved_run(
        run_id=run_id,
        artifacts_root=args.out,
        calendar=calendar,
        metric_set_version=args.metric_set_version,
    )
    if isinstance(outcome, ResultReadFailure):
        # 結果 DTO は評価の入力1そのものなので、読めなければ評価を始めず、評価の成果物も
        # 書かない。読込の誤りとして終了コード 2 で終える（D07 §4.1 の `read_result` の (a)）。
        sys.stderr.write(f"失敗: 保存済みの結果を読めない: {outcome.detail}\n")
        return _EXIT_READ_ERROR
    report = outcome.report
    manifest = report.manifest

    out.line(f"評価の識別子（run_evaluation_id）: {manifest.run_evaluation_id}")
    out.line(f"出力先: {outcome.directory}")
    out.line(f"評価の状態: {report.status.value}")
    out.line(
        "run の結末: "
        + (
            "（run manifest を読めない）"
            if manifest.run_status is None
            else manifest.run_status.value
        )
    )
    out.line(f"指標集合の版: {manifest.metric_set_version}")
    out.line(f"取引カレンダー: {manifest.calendar_ref[0]} 版 {manifest.calendar_ref[1]}")
    out.line(f"結果のダイジェスト（result_digest）: {manifest.result_digest.hex}")
    out.line(
        "swap / rollover の計上: "
        + (
            summary.swap_modeled_text(
                None if manifest.swap_table_ref is None else manifest.swap_table_ref.version_id,
                manifest.swap_assumed_count,
            )
            if manifest.swap_modeled
            else "なし（ADR-0029。manifest の必須項目）"
        )
    )
    # 幅の表を使う run の評価だけ 1 行（D50 第6.1節。実装 PR 4 の確認ページ 1 回目の軽い確認 b）。
    if manifest.spread_table_fill_count is not None:
        out.line(
            summary.spread_table_text(
                None if manifest.spread_table_ref is None else manifest.spread_table_ref.version_id,
                manifest.spread_table_fill_count,
            )
        )
    if (
        manifest.run_code_digest is not None
        and manifest.evaluation_code_digest != manifest.run_code_digest
    ):
        out.line("")
        out.line(
            "注意: 評価したコードと run を実行したコードが違う"
            f"（評価 {manifest.evaluation_code_digest.digest.hex[:12]} /"
            f" 実行 {manifest.run_code_digest.digest.hex[:12]}）"
        )
    out.line("")
    out.lines(summary.consistency_lines(report.checks))
    if report.metrics:
        out.line("")
        out.lines(summary.metric_lines(report.metrics))
    if report.trades:
        out.line("")
        out.lines(summary.trade_lines(report.trades))
    if report.status is not EvaluationStatus.COMPLETED:
        out.line("")
        out.line(
            "指標は算出していない。正常完走していない run（拒否）と、致命の整合検査が"
            " 不合格だった評価（失敗）では、算出できた数値も出さない（D07 §10.1）"
        )
    return _EXIT_OK


# --- experiment -------------------------------------------------------------

#: `experiment run` の結末から終了コードへ（D07 §21.3 の表）。
_EXPERIMENT_EXIT: dict[ExperimentStatus, int] = {
    ExperimentStatus.COMPLETED: _EXIT_OK,
    ExperimentStatus.REJECTED_BY_POLICY: _EXIT_REJECTED_BY_POLICY,
    ExperimentStatus.FAILED_POST_RUN_CHECK: _EXIT_FAILED_POST_RUN_CHECK,
}


def _check_lines(checks: Sequence[PolicyCheckResult]) -> list[str]:
    """研究ポリシーの検査の表示（合格でないものは期待値と観測値も出す）。"""
    lines: list[str] = []
    for item in checks:
        lines.append(f"  {item.check.value}（{item.stage.value}）: {item.outcome.value}")
        if not item.passed:
            lines.append(f"    期待値: {item.expected}")
            lines.append(f"    観測値: {item.observed}")
    return lines


def _notice(text: str) -> None:
    """実行の途中の知らせ（組の実行方法・子の失敗。D26 §3.3・§3.4）を標準エラーへ1行出す。"""
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def _run_experiment_run(args: argparse.Namespace, out: _Writer) -> int:
    """書式 v2 の実験設定から1つの実験を進める（D07 §19.4、§21.3 の `experiment run`）。"""
    if experiment_schema_version(args.experiment) != 2:
        raise ConfigError(
            f"{args.experiment}: `experiment run` は書式 v2 の実験設定だけを受ける。書式 v1 には"
            " 仮説と研究ポリシーの参照が無い（D07 §18.5）"
        )
    loaded = load_experiment_v2(
        args.experiment,
        repo_root=args.repo_root,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )
    outcome = composition.run_experiment(
        loaded=loaded,
        snapshots_root=args.snapshots,
        artifacts_root=args.out,
        repo_root=args.repo_root,
        variant_mode=composition.VariantMode(args.variant_mode),
        notify=_notice,
        swap_tables_root=args.swap_tables,
        baseline_root=args.baseline_root,
    )
    manifest = outcome.manifest
    out.line(f"実験: {manifest.experiment_name} v{manifest.experiment_version}")
    out.line(f"仮説: {manifest.hypothesis}")
    out.line(f"記録票の識別子（experiment_id）: {manifest.experiment_id}")
    out.line(f"実験の版のディレクトリ: {outcome.directory}")
    if outcome.expected_run_id is not None:
        out.line(f"予測した実行の識別子（run_id）: {outcome.expected_run_id}")
    else:
        folds = getattr(manifest.split, "folds", ())
        out.line(f"探索: 試行 {len(manifest.trials)} 件 × fold {len(folds)} 個（D09 §4.1）")
    out.line("事前検査:")
    out.lines(_check_lines(manifest.pre_run_checks))
    result = outcome.result
    if isinstance(result, ExperimentRefusal):
        out.line("")
        out.line(f"拒否: {result.kind.value}")
        out.line(result.detail)
        return _EXIT_REFUSED
    out.line("")
    out.line(f"実験の結末: {result.status.value}")
    out.line("保存時・事後の検査:")
    out.lines(_check_lines(result.outcome_checks))
    if result.run_id is not None:
        out.line(f"実行の識別子（run_id）: {result.run_id}")
        out.line(f"run の結末: {None if result.run_status is None else result.run_status.value}")
        out.line(f"既存の run 成果物を再利用: {'はい' if result.run_reused else 'いいえ'}")
    if result.result_digest is not None and result.evaluation_status is not None:
        out.line(f"評価の状態: {result.evaluation_status.value}")
        out.line(f"結果のダイジェスト（result_digest）: {result.result_digest.hex}")
        command = shlex.join(
            [
                "odyssey-fx",
                "experiment",
                "reproduce",
                "--experiment-dir",
                str(outcome.directory),
                "--snapshots",
                str(args.snapshots),
                "--out",
                "<別の出力の基点>",
                "--repo-root",
                str(args.repo_root),
            ]
        )
        out.line(f"別プロセスで再現するには `{command}` を実行すること")
    search = result.search
    if search is not None:
        candidate_ran = search.variants.candidate is not None
        basis = "" if candidate_ran else "。標準の組だけで決めた"
        out.line(f"判定: {search.verdict.value}（評価基準の用途: {search.purpose.value}{basis}）")
        # 組の判定の内訳（2026-10-21 改訂。D09 §7.12）。
        for variant, item in search.variants.items():
            out.line(f"  {variant.value} の組の判定: {item.verdict.value}")
        if not candidate_ran:
            out.line("  候補の組: 実行していない（標準の組が満たさなかったため）")
        out.line(f"試行台帳の実行番号: {search.ledger_execution}")
        if result.failed_checks:
            out.line("事後検査に合格しなかった単位がある（どの単位かは試行記録にある。D09 §10.8）")
    if result.status is ExperimentStatus.REJECTED_BY_POLICY:
        out.line("研究ポリシーの事前検査に合格しなかったので run していない（D07 §20.3）")
    if outcome.report is not None:
        out.line(f"レポート: {outcome.report}")
    if outcome.report_error is not None:
        # 結末記録と台帳の行は書き終えた終端した実行で、レポートだけが無い（D09 §10.7 の (3) の
        # 後・(4) の前と同じ。§11.4 の Q37）。成果を表示した後に理由を出し、終了コード 1。
        sys.stderr.write(
            f"失敗: レポートを書けなかった（結末記録と試行台帳の行は書き終えている）: "
            f"{outcome.report_error}。原因を直してから `odyssey-fx experiment report"
            " --experiment-dir <実験の版のディレクトリ>"
            " --repo-root <リポジトリのルートディレクトリ>` で作る\n"
        )
        return _EXIT_FAILED
    return _EXPERIMENT_EXIT[result.status]


#: `experiment report` の書き込みの結果の表示（D07 §22.1）。
_REPORT_WRITE_TEXT: dict[ReportWrite, str] = {
    ReportWrite.CREATED: "レポートを書いた",
    ReportWrite.UNCHANGED: "既存のレポートと内容が同じなので何もしていない",
    ReportWrite.REPLACED: "既存のレポートと内容が違うので、退避（report.<n>.md）してから書いた",
}


def _run_experiment_report(args: argparse.Namespace, out: _Writer) -> int:
    """保存済みの成果物だけからレポートを作り直す（D07 §22.1、§21.3 の `experiment report`）。"""
    outcome = composition.report_experiment(
        experiment_dir=args.experiment_dir, repo_root=args.repo_root
    )
    out.line(_REPORT_WRITE_TEXT[outcome.written])
    out.line(f"レポート: {outcome.path}")
    return _EXIT_OK


def _run_experiment_ledger(args: argparse.Namespace, out: _Writer) -> int:
    """試行台帳を研究ポリシーの版ごとにまとめた一覧を出す（D09 §11.4 の `experiment ledger`）。"""
    out.lines(
        composition.experiment_ledger(
            repo_root=args.repo_root, out_base=args.out, strategy=args.strategy
        )
    )
    return _EXIT_OK


def _run_experiment_reproduce(args: argparse.Namespace, out: _Writer) -> int:
    """記録票と結末記録だけから別プロセスで run と評価をやり直す（D07 §21.2・§21.3）。"""
    outcome = composition.reproduce_experiment(
        experiment_dir=args.experiment_dir,
        snapshots_root=args.snapshots,
        out_root=args.out,
        repo_root=args.repo_root,
        variant_mode=composition.VariantMode(args.variant_mode),
        notify=_notice,
        swap_tables_root=args.swap_tables,
    )
    report = outcome.report
    out.line(f"記録票の識別子（experiment_id）: {report.experiment_id}")
    out.line(f"判定: {report.verdict.value}")
    out.line(f"理由: {outcome.detail}")
    if report.expected_run_id is not None and report.expected_result_digest is not None:
        out.line(f"記録の run_id: {report.expected_run_id}")
        out.line(f"再現の run_id: {report.observed_run_id}")
        out.line(f"記録の result_digest: {report.expected_result_digest.hex}")
        observed = report.observed_result_digest
        out.line(f"再現の result_digest: {None if observed is None else observed.hex}")
    else:
        # 探索の実験は単位・選定・経路の区間ごとの照合の行を報告に書く（実装 PR の仮置き 57）。
        out.line("照合の行（単位・選定・経路の区間ごと）は報告にある")
    out.line(f"報告: {outcome.path}")
    return _EXIT_OK if report.verdict is ReproductionVerdict.REPRODUCED else _EXIT_NOT_REPRODUCED


# --- experiment final-validate（D09 v0.5 §9.10）----------------------------


def _run_experiment_final_validate(args: argparse.Namespace, out: _Writer) -> int:
    """最終検証のコマンド（D09 §9.10.7）。出力は件数・時刻・識別子・終了コード・理由・判定だけ。"""
    # 関所の最終評価の許可を含む結線は使うときだけ読み込む（探索・run の経路の CLI の import で
    # 関所を読み込まないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import final_validation as final

    mode = (
        final.FinalMode.DRY_RUN
        if args.dry_run
        else final.FinalMode.RESUME
        if args.resume
        else final.FinalMode.CLOSE_FAILED
        if args.close_failed
        else final.FinalMode.WITHDRAW
        if args.withdraw
        else final.FinalMode.APPLY
    )
    repo_root = Path(args.repo_root)
    snapshots = args.snapshots if args.snapshots is not None else repo_root / "data" / "snapshots"
    outcome = final.final_validate(
        final.FinalValidationRequest(
            experiment_dir=args.experiment_dir,
            execution=args.execution,
            repo_root=repo_root,
            snapshots_root=snapshots,
            out_root=args.out,
            by=args.by,
            mode=mode,
        )
    )
    out.lines(outcome.lines)
    if outcome.reason is not None:
        out.line(f"理由: {outcome.reason.value}")
    if outcome.exit_code != final.EXIT_OK:
        out.line(f"詳細: {outcome.detail}")
        if outcome.exit_code in (
            final.EXIT_REFUSED,
            final.EXIT_GATE_REFUSED,
            final.EXIT_READ_ERROR,
        ):
            out.line("この起動では消費していない（データを読んでいない）")
    out.line(f"終了コード: {outcome.exit_code}")
    return outcome.exit_code


# --- experiment fix / fix-check / fix-show（D09 §9.11.3・§9.11.10。順 11 の PR 4c）-------


def _run_experiment_fix(args: argparse.Namespace, out: _Writer) -> int:
    """固定の前の検査と固定の記録の作成（出力は日数・件数・合否・理由の識別子だけ）。"""
    from odyssey_fx.app import candidate_fixation as fixing

    check = args.command == "experiment_fix_check"
    repo_root = Path(args.repo_root)
    snapshots = args.snapshots if args.snapshots is not None else repo_root / "data" / "snapshots"
    mode = (
        fixing.FixMode.CHECK
        if check
        else fixing.FixMode.DRY_RUN
        if args.dry_run
        else fixing.FixMode.CREATE
    )
    outcome = fixing.fix_candidate(
        fixing.FixRequest(
            experiment_dir=args.experiment_dir,
            execution=args.execution,
            repo_root=repo_root,
            snapshots_root=snapshots,
            by="fix-check" if check else args.by,
            mode=mode,
            supersede=False if check else args.supersede,
            record=args.record if check else None,
        )
    )
    out.lines(outcome.lines)
    if outcome.exit_code != fixing.EXIT_OK and outcome.verdict is None:
        out.line(f"詳細: {outcome.detail}（何も書いていない）")
    out.line(f"終了コード: {outcome.exit_code}")
    return outcome.exit_code


def _run_experiment_fix_show(args: argparse.Namespace, out: _Writer) -> int:
    """origin の既定ブランチ上の有効な固定の記録を読む（何も書かない）。"""
    from odyssey_fx.app import candidate_fixation as fixing

    outcome = fixing.show_fix(
        experiment_id=args.experiment_id, execution=args.execution, repo_root=args.repo_root
    )
    out.lines(outcome.lines)
    if outcome.exit_code == fixing.EXIT_READ_ERROR:
        out.line(f"詳細: {outcome.detail}")
    out.line(f"終了コード: {outcome.exit_code}")
    return outcome.exit_code


# --- gate judge-violation（ADR-0035 第3項）----------------------------------


def _run_swap_accept_sealed(args: argparse.Namespace, out: _Writer) -> int:
    """スワップの値の封印の部分の取り込み（D29 §3.9.4。関所の品質確認の許可の下）。

    出力は封印の部分について検査の番号と合否・警告の有無・行の数・日付の範囲・ハッシュ・識別子だけ
    （D29 §3.9.6、仮置き 154・155【決定】）。値・行番号・形は出さない。終了コードは、後継の版を書
    けば0、検査に失敗した・許可が出ない・読む前の照合に外れた・途中で止めたときは 1。
    """
    # 結線（関所を含む）は使うときだけ読み込む（探索・run の経路の CLI の import で関所を読み込ま
    # ないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import swap_sealed
    from odyssey_fx.app.quality_check import QualityCheckRefused
    from odyssey_fx.marketdata.domain.errors import SealedSwapStop

    try:
        result = swap_sealed.accept_sealed_swap(
            repo_root=args.repo_root, base=args.base, fetch_date=args.fetch_date
        )
    except QualityCheckRefused as refused:
        out.line(f"封印の部分の取り込みを始めなかった（何も読んでいない・書いていない）: {refused}")
        return _EXIT_FAILED
    except SealedSwapStop as stopped:
        out.line(f"封印の部分の取り込みを途中で止めた（何も書いていない）: {stopped}")
        return _EXIT_FAILED
    checks = " ".join(f"{number}={value}" for number, value in result.checks.record().items())
    if isinstance(result, swap_sealed.SealedSwapFailed):
        out.line(
            f"検査に失敗した。後継の版は作っていない（閲覧の識別子 {result.access_id}）。"
            "原因は人間がブラウザで CSV を開いて調べる（D29 §3.9.6）"
        )
        out.line(f"  検査: {checks}")
        return _EXIT_FAILED
    out.line(f"後継の版を作った（確定・未承認）: {result.version_id}")
    out.line(f"  元の版: {result.base}")
    out.line(f"  研究の期間の部分のダイジェスト（元の版と同じ）: {result.research_part_digest}")
    out.line(f"  品質確認の閲覧の識別子: {result.access_id}（終了の行は「完了」）")
    out.line(f"  封印の部分: 原ファイルの行 {result.sealed_rows}、partition {result.partitions}")
    out.line(f"  検査: {checks}（7・9 は警告の有無だけ）")
    out.line(f"  検査の報告: {result.directory / 'check_report.html'}（人間がブラウザで見る）")
    out.line(
        f"  承認: uv run python -m tools.ops.swap_ingest approve --id {result.version_id}"
        " --by <名前>"
    )
    return _EXIT_OK


def _run_spread_accept_sealed(args: argparse.Namespace, out: _Writer) -> int:
    """幅の表の封印の部分の取り込み（D50 第6.3節。関所の品質確認の許可の下）。

    出力は、ファイルの数・日付の範囲・ハッシュ・識別子と、通貨ごとの合否だけ（第6.3.1節の B4・決定
    P15）。値・日数・行の数は出さない。終了コードは、後継の版を書けば 0（日数が足りない通貨があって
    も 0）、始めなかった・途中で止めたときは 1。

    取り込みの間に画面へ書かれた文はすべて捨て、`Exception` の下に無い急な停止（外部の部品の内部の
    異常など）も、種類の名前だけの文に替える。行の形は `tools/survey/sealed_run_lines.py` が照らす。
    ここの文を直したら、そちらの一覧も直す（テストが落ちる）。
    """
    # 結線（関所を含む）は使うときだけ読み込む（`_run_swap_accept_sealed` と同じ理由）。
    from odyssey_fx.app import spread_sealed
    from odyssey_fx.app._silence import silenced
    from odyssey_fx.app.quality_check import QualityCheckRefused
    from odyssey_fx.marketdata.domain.errors import SealedSpreadStop

    try:
        with silenced():
            result = spread_sealed.accept_sealed_spread(
                repo_root=args.repo_root,
                material_root=args.material_root,
                successor_root=args.successor_root,
                base=args.base,
            )
    except QualityCheckRefused as refused:
        # 詳しい文は partition の名前（通貨と週）を含みうるので、理由の種類だけを出す。
        out.line("封印の部分の取り込みの結果を出さなかった（後継の版は書いていない）")
        out.line(f"  理由: {refused.refusal.kind.value}")
        return _EXIT_FAILED
    except SealedSpreadStop as stopped:
        out.line("封印の部分の取り込みを止めた（後継の版は書いていない）")
        out.line(f"  理由: {stopped}")
        return _EXIT_FAILED
    except ConfigError as refused:
        out.line("封印の部分の取り込みを始めなかった（封印を読んでいない・後継の版は書いていない）")
        out.line(f"  理由: {refused}")
        return _EXIT_FAILED
    except BaseException as error:  # noqa: BLE001 - 急な停止の文に値が入りうるので、すべて受ける
        out.line("封印の部分の取り込みが、想定していない形で止まった（後継の版は使わない）")
        out.line(f"  種類: {type(error).__name__}")
        return _EXIT_FAILED
    out.line(f"後継の版を作った（確定・未承認）: {result.version_id}")
    out.line(f"  元の版: {result.base}")
    out.line(f"  研究の期間の部分のダイジェスト（元の版と同じ）: {result.research_part_digest}")
    out.line(f"  品質確認の閲覧の識別子: {result.access_id}（終了の行は「完了」）")
    out.line(f"  封印の部分: ファイル {result.files}、期間 {result.first} 〜 {result.last}")
    out.line("  取り込んだ最後の週で終わるときの日数の合否（最終検証の分だけ）:")
    for symbol, sufficient in sorted(result.sufficient.items()):
        out.line(f"    {symbol}: {'足りる' if sufficient else '足りない'}")
    out.line(f"  終わりの週ごとの合否: {result.version_id}/manifest.json の sufficiency")
    out.line(
        "  承認: odyssey-fx spread approve-sealed --successor-root <仮の置き場>"
        f" --id {result.version_id} --by <名前>"
    )
    return _EXIT_OK


def _run_spread_approve_sealed(args: argparse.Namespace, out: _Writer) -> int:
    """後継の版の承認の欄を書く（D50 の実装 PR 7 の確認ページ 3 回目の答え 4 = A）。

    出力は識別子と承認者だけ。検査に外れたら何も書かず、終了コード 1。
    """
    from odyssey_fx.app import spread_approval  # 使うときだけ読み込む

    try:
        result = spread_approval.approve_sealed_spread(
            successor_root=args.successor_root, version=args.id, by=args.by, comment=args.comment
        )
    except spread_approval.SpreadApprovalRefused as refused:
        out.line(str(refused))
        return _EXIT_FAILED
    out.line(f"承認の欄を書いた: {result.version_id}（承認者 {result.by}）。識別子は変わらない")
    out.line(f"  次: {result.manifest} を載せた PR を人間が merge する")
    return _EXIT_OK


def _run_gate_judge_violation(args: argparse.Namespace, out: _Writer) -> int:
    """後から品質確認の条件違反と判定した閲覧を記録する（人間だけが使う管理コマンド）。

    出力は件数・識別子・時刻だけ（partition の足を読まない）。止まったら、どこまで進んだかを
    件数と識別子で出し、終了コード 1 で終える。
    """
    # 結線（関所の品質確認の入口を含む）は使うときだけ読み込む（探索・run の経路の CLI の import で
    # 関所を読み込まないため。tests/integration/app/test_search_run.py の test_8）。
    from odyssey_fx.app import violation_judgment as judging
    from odyssey_fx.app.holdout_access_log import GitHoldoutAccessLog
    from odyssey_fx.evaluation.application.ports import HoldoutAccessLogStop
    from odyssey_fx.marketdata.adapters.quality_access_log_store import (
        quality_access_line_bytes,
    )

    repo_root = Path(args.repo_root)
    snapshots = args.snapshots if args.snapshots is not None else repo_root / "data" / "snapshots"
    conditions = frozenset(args.conditions)
    judged_at = UtcTime.parse(args.judged_at)
    out.line(f"閲覧の識別子: {args.access_id}")
    try:
        if args.dry_run:
            plan = judging.plan_judgment(
                repo_root=repo_root,
                snapshots_root=snapshots,
                access_id=args.access_id,
                conditions=conditions,
                judged_by=args.by,
                judged_at=judged_at,
            )
            out.line("乾式実行: 何も書いていない（git も動かしていない）")
            if plan.existing:
                out.line(
                    f"判定の行: 既にある（行の識別子 {plan.judgment.row_id}。"
                    "やり直しでは追記しない）"
                )
            else:
                line = quality_access_line_bytes(plan.judgment).decode("utf-8").rstrip("\n")
                out.line(f"判定の行（追記する行。行の識別子は実行のときに作り直す）: {line}")
            if plan.differing:
                out.line(f"既にある判定の行と入力が違う項目: {', '.join(plan.differing)}")
            consumed = len(plan.covered) - len(plan.to_consume)
            out.line(
                f"違反の範囲に重なる封印の partition: {len(plan.covered)}"
                f"（snapshot {len(plan.snapshots)}）。消費の記録を追記するもの（SEALED）:"
                f" {len(plan.to_consume)}、既に使用済み（CONSUMED）: {consumed}"
            )
            return _EXIT_OK
        log = GitHoldoutAccessLog(repo_root, snapshots)
        progress = judging.judge_violation(
            repo_root=repo_root,
            snapshots_root=snapshots,
            access_id=args.access_id,
            conditions=conditions,
            judged_by=args.by,
            judged_at=judged_at,
            log=log,
        )
    except HoldoutAccessLogStop as stop:
        out.line(f"失敗（{stop.stage}）: {stop.detail}。何も書いていない")
        return _EXIT_FAILED
    except judging.ViolationJudgmentStopped as stopped:
        out.line(f"失敗（{stopped.stage}）: {stopped.detail}")
        out.lines(_judgment_progress_lines(stopped.progress))
        return _EXIT_FAILED
    out.lines(_judgment_progress_lines(progress))
    return _EXIT_OK


def _run_gate_judge_no_violation(args: argparse.Namespace, out: _Writer) -> int:
    """「違反でない」の行を閲覧の記録に 1 行足す（人間だけが使う管理コマンド）。

    出力は、決まった文と、識別子・時刻・名前だけ（ADR-0035 の追補 2026-12-27 の軽い b）。例外の文も
    記録の中身も写さない。断ったら終了コード 1。
    """
    from odyssey_fx.app import no_violation_judgment as judging  # 使うときだけ読み込む

    try:
        row = judging.judge_no_violation(
            repo_root=args.repo_root,
            access_id=args.access_id,
            judged_by=args.by,
            judged_at=args.judged_at,
            dry_run=args.dry_run,
        )
    except judging.NoViolationRefused as refused:
        out.line("「違反でない」の行を足せなかった")
        out.line(f"  理由: {refused.reason.value}")
        if refused.code is not None:
            out.line(f"  種類: {refused.code}")
        return _EXIT_FAILED
    if args.dry_run:
        out.line("乾式実行: 何も書いていない。足せる行の中身は次のとおり")
    else:
        out.line("「違反でない」の行を 1 行足した（封印の状態は変わらない）")
        out.line(f"  行の識別子: {row.row_id}")
    out.line(f"  閲覧の識別子: {row.access_id}")
    out.line(f"  判定の日時: {row.judged_at}")
    out.line(f"  判定者: {row.judged_by}")
    if not args.dry_run:
        out.line("  次: 人間が commit と push をし、PR で main に入れる（まだどちらもしていない）")
    return _EXIT_OK


def _judgment_progress_lines(progress: JudgmentProgress) -> list[str]:
    """管理コマンドの進み具合（件数・識別子だけ）。"""
    judgment = {
        True: "この回に追記した",
        False: "既にあったので追記しなかった（やり直し）",
        None: "追記していない",
    }[progress.judgment_appended]
    written = ", ".join(progress.written_snapshots) or "なし"
    if progress.commit is None:
        commit = "なし"
    elif progress.push_outcome_unknown:
        commit = (
            f"{progress.commit}（push の結果が分からない。手元に残した。origin に届いたかを人間が"
            "確かめる）"
        )
    else:
        commit = f"{progress.commit}（origin の既定ブランチへ push した）"
    restored = (
        [
            "push が断られたので、この回の追記（判定の行と消費の記録）を commit 済みの内容に"
            "戻した（origin には何も届いていない。やり直しは判定の行の追記から始め直す）"
        ]
        if progress.restored
        else []
    )
    differing = (
        [f"既にある判定の行と入力が違う項目（既にある行を使った）: {', '.join(progress.differing)}"]
        if progress.differing
        else []
    )
    return [
        f"判定の行: {judgment}（行の識別子 {progress.judgment_row_id or 'なし'}）",
        *differing,
        f"違反の範囲に重なる封印の partition: {progress.covered}"
        f"（snapshot {len(progress.snapshots)}）。うち既に使用済み: {progress.already_consumed}",
        f"消費の記録: この回に {progress.consumed_now} / {progress.to_consume} 件追記した"
        f"（追記した snapshot: {written}）",
        f"commit: {commit}",
        *restored,
    ]


#: 採用審査の結果から終了コードへ（D16 §11.2。仮置き 11）。
_REVIEW_EXIT: dict[ReviewResult, int] = {
    ReviewResult.PROCEED: _EXIT_OK,
    ReviewResult.DO_NOT_PROCEED: _EXIT_REVIEW_DO_NOT_PROCEED,
    ReviewResult.DEFERRED: _EXIT_REVIEW_DEFERRED,
}

#: 結果の表示（審査の保留は研究ポリシーの「保留の印」とは別物。D16 §9.1）。
_REVIEW_TEXT: dict[ReviewResult, str] = {
    ReviewResult.PROCEED: "進める",
    ReviewResult.DO_NOT_PROCEED: "進めない",
    ReviewResult.DEFERRED: "審査の保留（検査を終えられなかった。研究の保留の印とは別）",
}


def _review_lines(outcome: adoption_review.ReviewOutcome) -> list[str]:
    """審査の結果の表示（数値を出さない。結果の値・理由の識別子・合否・件数・ハッシュだけ）。"""
    lines = [
        f"結果: {outcome.result.value}（{_REVIEW_TEXT[outcome.result]}）",
        f"理由の識別子: {', '.join(item.value for item in outcome.reasons) or 'なし'}",
    ]
    entry = outcome.entry
    if entry is None:
        lines.append("審査記録: 書いていない（入口の拒否。候補でない実行は記録しない）")
        return lines
    for variant, floor in entry.evidence_floor.outcomes.items():
        lines.append(f"証拠の最低線（{variant.value}）: {floor.value}")
    lines.append(f"注記: {entry.evidence_floor.note}")
    for variant, rows in entry.cost_model_fit.items():
        shown = ", ".join(
            f"{row.row.value}={row.outcome.value}"
            + (f"[{'/'.join(item.value for item in row.capabilities)}]" if row.capabilities else "")
            for row in rows
        )
        lines.append(f"費用・約定モデルの適合（{variant.value}）: {shown}")
        # 行 2 が幅の表で合った審査だけ、注記の 1 行（D50 第6.4節。2 回目の答え 1 = B）。
        lines.extend(
            f"注記（{variant.value}）: "
            + adoption_review.spread_table_note(
                row.spread_table_version_id, row.spread_table_fill_total
            )
            for row in rows
            if isinstance(row, SpreadTableFitRow)
        )
    for variant, state in entry.deflated_sharpe.items():
        extra = [*state.reasons, *state.marks, *state.assumption_reasons]
        lines.append(
            f"割り引いた指標（{variant.value}。表示だけ）: {state.state}"
            + (f"（{', '.join(extra)}）" if extra else "")
        )
    tally = entry.ledger_tally
    lines.append(
        "台帳の累計: 系譜の実行 L1 = "
        f"{tally.lineage_executions}、系譜の試行 L2 = {tally.lineage_trials}、同じ検証区間を見た"
        f"実行 L3 = {tally.overlapping_executions}、その試行 L4 = {tally.overlapping_trials}、"
        f"同じ戦略の実行 L5 = {tally.same_strategy_executions}（候補より前だけの L3 ="
        f" {tally.prior_overlapping_executions}、L4 = {tally.prior_overlapping_trials}）"
    )

    lines.append(
        f"審査の規則: {entry.review_rules_ref.rules_id} 版 {entry.review_rules_ref.version}"
    )
    lines.append(
        f"数値の記録（版管理の外。読むのは人間と分析役）: {outcome.record_directory}"
        f"（SHA-256 {entry.numeric_record_digest.hex}）"
    )
    if outcome.line_digest is not None:
        lines.append(f"審査台帳の行のダイジェスト: {outcome.line_digest.hex}")
    lines.append("審査台帳の行のコミットと push は人間が行う（試行台帳と同じ）")
    return lines


def _run_experiment_review(args: argparse.Namespace, out: _Writer) -> int:
    """探索の実験の1つの実行を採用審査する（D16 §11、`experiment review`）。"""
    try:
        outcome = adoption_review.review_experiment(
            experiment_id=args.experiment_id,
            execution=args.execution,
            repo_root=args.repo_root,
            experiment_dir=args.experiment_dir,
            snapshots_root=args.snapshots,
            out_root=args.out,
            swap_tables_root=args.swap_tables,
        )
    except adoption_review.ArtifactBindingMismatch as exc:
        out.line(f"理由の識別子: {ReviewReason.ARTIFACT_BINDING_MISMATCH.value}")
        sys.stderr.write(f"失敗: {exc}（何も書いていない）\n")
        return _EXIT_READ_ERROR
    except adoption_review.ReviewNotRecorded as exc:
        sys.stderr.write(f"失敗: {exc}\n")
        return _EXIT_FAILED
    out.lines(_review_lines(outcome))
    for text in outcome.unusable_files:
        sys.stderr.write(f"注意: 審査に要るファイルを使えない: {text}\n")
    for note in outcome.failure_notes:
        sys.stderr.write(f"注意: 審査の run が落ちた: {note}\n")
    if outcome.sync_failed:
        sys.stderr.write(
            "注意: 審査台帳の行は書き終えたが、同期に失敗した（行は次の読込で有効。D16 §11.3）\n"
        )
    return _REVIEW_EXIT[outcome.result]


# --- 入口 -------------------------------------------------------------------


class _Writer:
    """画面への出力をまとめる小さな入れ物。

    テストが出力を捕まえられるよう、書き出し先を差し替えられる形にしておく。
    """

    __slots__ = ("_stream",)

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def line(self, text: str) -> None:
        """1行書く。"""
        self._stream.write(text + "\n")

    def lines(self, texts: Sequence[str]) -> None:
        """複数行書く。"""
        for text in texts:
            self.line(text)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI の入口（`pyproject.toml` の `[project.scripts]` が指す関数）。

    設定・データの誤り（設定の読込・検証の失敗、市場データの構造エラー、共通カーネルの
    値エラー、ファイルの不在）は行き先の分かる1行として表示し、終了コード 1 で終える。
    ただし `experiment` の2コマンドでは、設定・引数・読込の誤り（`ConfigError`）を終了
    コード 2 で終える（D07 §21.3 の表）。想定していない失敗はそのまま送出し、traceback を
    残す。
    """
    args = build_parser().parse_args(argv)
    out = _Writer(sys.stdout)
    handlers: dict[str, Callable[[argparse.Namespace, _Writer], int]] = {
        "accept": _run_accept,
        "accept-mt5": _run_accept_mt5,
        "verify-raw-mt5": _run_verify_raw_mt5,
        "classify": _run_classify,
        "approve": _run_approve,
        "refill_plan": _run_refill_plan,
        "refill_fetch": _run_refill_fetch,
        "refill_finalize": _run_refill_finalize,
        "run": _run_run,
        "evaluate": _run_evaluate,
        "experiment_run": _run_experiment_run,
        "experiment_screen": run_experiment_screen,
        "experiment_reproduce": _run_experiment_reproduce,
        "experiment_report": _run_experiment_report,
        "experiment_ledger": _run_experiment_ledger,
        "experiment_final_validate": _run_experiment_final_validate,
        "experiment_fix": _run_experiment_fix,
        "experiment_fix_check": _run_experiment_fix,
        "experiment_fix_show": _run_experiment_fix_show,
        "gate_judge_violation": _run_gate_judge_violation,
        "gate_judge_no_violation": _run_gate_judge_no_violation,
        "swap_accept_sealed": _run_swap_accept_sealed,
        "spread_accept_sealed": _run_spread_accept_sealed,
        "spread_approve_sealed": _run_spread_approve_sealed,
        "experiment_review": _run_experiment_review,
    }
    try:
        return handlers[args.command](args, out)
    except composition.TrialLedgerStop as exc:
        # 試行台帳が読めない・追記が断られた・照合が合わない（表に無い失敗。終了コード 1。
        # D09 §10.12・§11.4、D07 §21.3 の v2.10 の段落）。
        sys.stderr.write(f"失敗: {exc}\n")
        return _EXIT_FAILED
    except composition.ExecutionLocked as exc:
        # 同じ版の実行（かその子）がまだ動いている。何も書かずに拒否する（D26 仮置き 11）。
        sys.stderr.write(f"拒否: {exc}\n")
        return _EXIT_EXECUTION_LOCKED
    except composition.ParallelRunFailed as exc:
        # 並列の実行で子が失敗・停止した（D26 §3.4 の S6。表に無い失敗。終了コード 1）。
        sys.stderr.write(f"失敗: {exc}\n")
        return _EXIT_FAILED
    except (ConfigError, KernelValueError, FileNotFoundError, ValueError) as exc:
        sys.stderr.write(f"失敗: {exc}\n")
        for note in getattr(exc, "__notes__", ()):
            # 失敗診断の保存先など、例外に書き添えた説明（D06 §4.4）。
            sys.stderr.write(f"{note}\n")
        if isinstance(exc, ConfigError) and args.group == "experiment":
            return _EXIT_READ_ERROR
        return _EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover - スクリプト入口
    raise SystemExit(main())
