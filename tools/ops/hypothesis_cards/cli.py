"""仮説カードのツールの小さなコマンド（人間がカードを置く前の検査と、取り出しの順番の表示）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.ops.hypothesis_cards check research/hypotheses/queue/<カード>.yaml
    uv run python -m tools.ops.hypothesis_cards check-stages \\
        research/hypotheses/stages/<カード>.yaml
    uv run python -m tools.ops.hypothesis_cards record-stages <カードの識別子>
    uv run python -m tools.ops.hypothesis_cards write-stage <カードの識別子> --stage 0 --out <場所>
    uv run python -m tools.ops.hypothesis_cards run-stage <カードの識別子> --stage 0 \\
        --snapshots data/snapshots --out . --ledger-switched \\
        --ledger-root <実行用の worktree>
    uv run python -m tools.ops.hypothesis_cards write-stage-table <カードの識別子> --out . \\
        --unavailable 1=STOPPED_MIDWAY
    uv run python -m tools.ops.hypothesis_cards order --ref origin/main

- `check`: D25 §3.5 の検査 1〜7・5b（準備の検査を除く）を当て、合否・理由の識別子・食い違いを
  表示する。カードを置く前の検査なので、新しく足すカードとして書式の版 3 を求める
  （D47 §3.2）。合格なら版 1 の生成物のパスと SHA-256 も表示する（ファイルは書かない）。
  段の一覧を持つカード（書式の版 4）は、段ごとの結果も表示する。作れない段があっても**カードは合格の
  まま**（終了コード 0）で、固定の前に書き手が直せるように知らせるだけ（D45 §19）。
- `check-stages`: 固定済みのカードの段の別のファイル（D45 §9）を読み、段ごとの結果を表示する。
- `record-stages`: 固定済みのカードの段の要約値と検査の結果を、段の一覧の隣の
  `<カード>.digests.yaml` に新しく書く（D45 §20.2。既にあれば書かない）。段を実行する前に、人間の
  merge で main に入れる。
- `write-stage`: 固定済みのカードの段 1 つを作り直し、要約値を事前登録の記録（段の欄のあるカードは
  版 1 の注記、別のファイルのカードは上の記録）と比べ、同じなら戦略の宣言のファイルを `--out` に
  新しく書く（D45 §20.2）。段は実行しない。作れない段と、事前登録と違う段は書かずに 1 で終わる。
- `run-stage`: 固定済みのカードの段 1 つ（`--stage`）か、実行し直すカードの行（`--card-rerun`。固定
  済みの押し目の戦略だけ）を実行し、結果のファイルを最初の版のディレクトリの `stages/` に新しく書く
  （D45 §20.6）。段の要約値は、**main に入った**事前登録の記録（手元の `origin/main`。ほかの参照は
  選べない）と比べる。実行できない段は「出せない（理由）」と書いて 1 で終わる。画面には成績を
  出さない。`--ledger-switched` は、台帳の版の切り替えの手順（D45 §20.6.3）を踏んだ印で、
  無ければ何も実行しない。`--ledger-root` は、試行台帳の宣言と台帳だけを読み書きする場所（D71
  §7.6。既定は `--repo`）。台帳の保存先が手元の間は、実行用の worktree を渡さなければ何も実行
  しない。
- `write-stage-table`: 段の結果・最初の版の記録・手元の試行台帳から、段の比較の表の成果物を最初の版
  のディレクトリの `stages/table/` に書く（D45 §21）。計算は始めず、最初の版の記録と台帳を変えない。
  段の一覧は、`run-stage` と同じに main に入った事前登録の記録と照らす。作れる段の全部に、台帳に
  合う終わりの行のある結果か、`--unavailable <段の番号か card>=<理由の識別子>` が要る。
- `order`: 仮説カードキューのカードを取り出す順に、口と識別子を表示する（決定 151、仮置き 5）。

終了コード: 0 = 合格（`order` は表示できた）、1 = 不合格（棄却の型。作れない段・出せない段・まだ
作れない表）、2 = 入力・ツールの誤り、3 = 最初の版のロックをほかの処理が持っている（`run-stage` と
`write-stage-table`。何も書いていない）。
成績の数値は扱わない。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import CardFormatError
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.queue import first_seen_times, order_cards, queue_from, queued_cards
from tools.ops.hypothesis_cards.repo import LOOPS_DIR, DirView, RepoView, ToolFailure
from tools.ops.hypothesis_cards.run_stage import run_card_stage
from tools.ops.hypothesis_cards.screening import (
    frozen_card,
    frozen_card_stages,
    preregistered_stages,
    rebuild_frozen_stages,
    screen_card,
    stage_strategy_file,
)
from tools.ops.hypothesis_cards.stage_table import write_card_stage_table
from tools.ops.hypothesis_cards.stages import (
    CONFIRMATION_NOTE,
    STAGE_BUILD_REJECTED,
    STAGE_REASON_WORDS,
    STALE_NOTE,
    StageFileError,
    StageResult,
    parse_stage_file,
    registered_problem,
    stage_digests_path,
)
from tools.ops.runner_ci.model import GitError, GitSnapshot, resolve

#: 段の要約値の記録を読む所（仮決定 g: main に入った記録だけと比べる。D45 §20.1）。
_MAIN: Final = "refs/remotes/origin/main"


def _print_stages(results: Sequence[StageResult]) -> None:
    print("段の検査（作れない段があっても、カードの合否は変わらない）:")
    for stage in results:
        if stage.reason is not None:
            words = STAGE_REASON_WORDS[stage.reason]
            print(f"  段 {stage.number}「{stage.name}」: 作れない — {words}（{stage.reason}）")
            for problem in stage.problems:
                print(f"    - {problem}")
            continue
        print(f"  段 {stage.number}「{stage.name}」: 作れる（要約値 {stage.digest}）")
        for instance, parameter in stage.dropped_axes:
            print(f"    - 使わない格子の軸: {instance}.{parameter}（部品を外したため）")
        if stage.stale_sources:
            print(f"    - 注意: {STALE_NOTE}（{'・'.join(stage.stale_sources)}）")
        if stage.confirmation_changed:
            print(f"    - 注意: {CONFIRMATION_NOTE}")


def _check(repo: Path, card: Path) -> int:
    absolute = card if card.is_absolute() else repo / card
    if not absolute.is_file():
        print(f"カードが無い: {card}", file=sys.stderr)
        return 2
    relative = absolute.resolve().relative_to(repo.resolve()).as_posix()
    try:
        result = screen_card(DirView(repo), absolute.read_bytes(), path=relative, new_card=True)
    except ToolFailure as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    if not result.passed:
        print(f"不合格: {result.reason}")
        for problem in result.problems:
            print(f"  - {problem}")
        return 1
    print("合格")
    assert result.prereg is not None  # noqa: S101 - 合格は生成物を持つ
    for path, body in sorted(result.prereg.files.items()):
        print(f"  {path} {hashlib.sha256(body).hexdigest()}")
    if result.stages is not None:
        _print_stages(result.stages)
    return 0


def _check_stages(repo: Path, path: Path) -> int:
    absolute = path if path.is_absolute() else repo / path
    if not absolute.is_file():
        print(f"段の一覧のファイルが無い: {path}", file=sys.stderr)
        return 2
    view = DirView(repo)
    try:
        listed = parse_stage_file(absolute.read_bytes(), path=absolute.name)
        results = frozen_card_stages(view, frozen_card(view, listed.card_id), listed)
    except StageFileError as exc:
        print("不合格: 段の一覧の形の誤り")
        for problem in exc.problems:
            print(f"  - {problem}")
        return 1
    except (ToolFailure, CardFormatError) as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    _print_stages(results)
    return 0


def _write_new(path: Path, body: bytes) -> bool:
    """新しいファイルとして書く（既にあれば書かずに `False`）。"""
    try:
        with path.open("xb") as stream:
            stream.write(body)
    except FileExistsError:
        print(f"既にあるので書かない: {path}", file=sys.stderr)
        return False
    return True


def _record_stages(repo: Path, card_id: str) -> int:
    try:
        built = rebuild_frozen_stages(DirView(repo), card_id)
    except (ToolFailure, StageFileError, CardFormatError) as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    path = stage_digests_path(card_id)
    if not _write_new(repo / path, dump_document(built.record)):
        return 2
    _print_stages(built.results)
    print(f"書いた: {path}")
    return 0


def _registered_stages(
    view: DirView, card_id: str, records: RepoView
) -> tuple[Sequence[StageResult], object]:
    """作り直した段の並びと、`records` の時点の事前登録の記録の `stages`（無ければツールの
    失敗）。"""
    results = preregistered_stages(view, frozen_card(view, card_id))
    if results is not None:
        path = f"{LOOPS_DIR}/{card_id}/prereg_v1.yaml"
    else:
        results, path = rebuild_frozen_stages(view, card_id).results, stage_digests_path(card_id)
    raw = records.read(path)
    if raw is None:
        raise ToolFailure(f"段の要約値の記録が無い: {path}")
    return results, load_yaml_mapping(Path(path), text=raw.decode("utf-8")).get("stages")


def _usable_stage(repo: Path, card_id: str, number: int, records: RepoView) -> StageResult | int:
    """事前登録の記録と同じで、作れる段 1 つ（そうでなければ、理由を表示して終了コードを返す）。"""
    try:
        results, registered = _registered_stages(DirView(repo), card_id, records)
        if not 0 <= number < len(results):
            raise ToolFailure(f"段 {number} が無い（段は 0 から {len(results) - 1}）")
    except (
        ToolFailure,
        StageFileError,
        CardFormatError,
        ConfigError,
        UnicodeDecodeError,
    ) as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    stage = results[number]
    problem = registered_problem(stage, registered)
    if problem is not None:
        print(f"段 {number}: 作れない — {problem}")
        return 1
    if stage.reason is not None or stage.strategy is None:
        print(f"段 {number}: 作れない — {STAGE_REASON_WORDS[stage.reason or STAGE_BUILD_REJECTED]}")
        return 1
    return stage


def _write_stage(repo: Path, card_id: str, number: int, out: Path) -> int:
    stage = _usable_stage(repo, card_id, number, DirView(repo))
    if isinstance(stage, int):
        return stage
    assert stage.strategy is not None  # noqa: S101 - 作れる段は戦略を持つ
    if not _write_new(out, stage_strategy_file(stage.strategy_id, stage.strategy)):
        return 2
    print(f"段 {number}: 書いた（{stage.strategy_id}、要約値 {stage.digest}）")
    for instance, parameter in stage.dropped_axes:
        print(f"  使わない格子の軸: {instance}.{parameter}")
    return 0


def _run_stage(args: argparse.Namespace) -> int:
    repo: Path = args.repo
    try:
        records = GitSnapshot(repo, resolve(repo, _MAIN))
    except GitError as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    stage: StageResult | None = None
    if not args.card_rerun:
        found = _usable_stage(repo, args.card, args.stage, records)
        if isinstance(found, int):
            return found
        stage = found
    return run_card_stage(
        repo,
        args.card,
        stage,
        artifacts_root=args.out,
        snapshots_root=args.snapshots,
        swap_tables_root=args.swap_tables,
        ledger_switched=args.ledger_switched,
        ledger_root=args.ledger_root,
    )


def _write_stage_table(args: argparse.Namespace) -> int:
    repo: Path = args.repo
    try:
        records = GitSnapshot(repo, resolve(repo, _MAIN))
        results, registered = _registered_stages(DirView(repo), args.card, records)
    except (
        GitError,
        ToolFailure,
        StageFileError,
        CardFormatError,
        ConfigError,
        UnicodeDecodeError,
    ) as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    return write_card_stage_table(
        repo,
        args.card,
        results,
        registered,
        unavailable=args.unavailable,
        artifacts_root=args.out,
    )


def _order(repo: Path, ref: str) -> int:
    try:
        times = first_seen_times(repo, ref, queued_cards(DirView(repo)))
    except ToolFailure as exc:
        print(f"TOOL_FAILURE: {exc}", file=sys.stderr)
        return 2
    for position, card in enumerate(order_cards(queue_from(times)), start=1):
        print(f"{position}. {card.mouth} {card.card_id}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.hypothesis_cards")
    parser.add_argument(
        "--repo", type=Path, default=Path("."), help="リポジトリのルートディレクトリ"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="カードの機械の検査（D25 §3.5）")
    check.add_argument("card", type=Path)
    stages = sub.add_parser("check-stages", help="固定済みのカードの段の一覧の検査（D45 §19）")
    stages.add_argument("stages", type=Path)
    record = sub.add_parser("record-stages", help="固定済みのカードの段の要約値の記録（D45 §20）")
    record.add_argument("card", help="カードの識別子")
    write = sub.add_parser("write-stage", help="事前登録と照らして段の戦略を書き出す（D45 §20）")
    write.add_argument("card", help="カードの識別子")
    write.add_argument("--stage", type=int, required=True, help="段の番号（0 から）")
    write.add_argument("--out", type=Path, required=True, help="書く場所（新しいファイル）")
    run = sub.add_parser("run-stage", help="固定済みのカードの段 1 つを実行する（D45 §20.6）")
    run.add_argument("card", help="カードの識別子")
    target = run.add_mutually_exclusive_group(required=True)
    target.add_argument("--stage", type=int, help="段の番号（0 から）")
    target.add_argument(
        "--card-rerun",
        action="store_true",
        help="カードの行を今のプログラムで実行し直す（固定済みの押し目の戦略だけ）",
    )
    run.add_argument(
        "--snapshots", type=Path, required=True, help="snapshot の基点（data/snapshots/）"
    )
    run.add_argument(
        "--out", type=Path, required=True, help="最初の版の成果物の基点（`runs/` の親）"
    )
    run.add_argument(
        "--swap-tables",
        type=Path,
        default=None,
        help="スワップの値の版の保存先（既定は --snapshots の親の下の swap_tables）",
    )
    run.add_argument(
        "--ledger-switched",
        action="store_true",
        help=(
            "試行台帳の版の切り替えの手順を踏んだ印（D45 §20.6.3）。次の 3 つを確かめてから付ける:"
            " Voyager Research Engine が止まって走っている計算が 0 本、送っていない台帳の行が無い、"
            "Voyager Research Engine の worktree と手で使う作業場所が、段の行を読める main。"
            "無ければ何も実行しない"
        ),
    )
    run.add_argument(
        "--ledger-root",
        type=Path,
        default=None,
        help=(
            "試行台帳の宣言と台帳だけを読み書きするルートディレクトリ（D71 §7.6。既定は --repo）。"
            "台帳の保存先が手元の間は、実行用の worktree（.claude/worktrees/runner-exec）を渡す"
        ),
    )
    table = sub.add_parser("write-stage-table", help="段の比較の表の成果物を書く（D45 §21）")
    table.add_argument("card", help="カードの識別子")
    table.add_argument(
        "--out", type=Path, required=True, help="最初の版の成果物の基点（`runs/` の親）"
    )
    table.add_argument(
        "--unavailable",
        action="append",
        default=[],
        metavar="行=理由",
        help="結果の無い段（番号）か、実行し直すカードの行（card）を「出せない」とする理由の識別子",
    )
    order = sub.add_parser("order", help="取り出しの順番（D25 §3.6）")
    order.add_argument("--ref", default="HEAD", help="main の first-parent の履歴を読む参照")
    args = parser.parse_args(argv)
    if args.command == "check":
        return _check(args.repo, args.card)
    if args.command == "check-stages":
        return _check_stages(args.repo, args.stages)
    if args.command == "record-stages":
        return _record_stages(args.repo, args.card)
    if args.command == "write-stage":
        return _write_stage(args.repo, args.card, args.stage, args.out)
    if args.command == "run-stage":
        return _run_stage(args)
    if args.command == "write-stage-table":
        return _write_stage_table(args)
    return _order(args.repo, args.ref)
