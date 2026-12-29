"""仮説カードのツールの小さなコマンド（人間がカードを置く前の検査と、取り出しの順番の表示）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.ops.hypothesis_cards check research/hypotheses/queue/<カード>.yaml
    uv run python -m tools.ops.hypothesis_cards check-stages \\
        research/hypotheses/stages/<カード>.yaml
    uv run python -m tools.ops.hypothesis_cards record-stages <カードの識別子>
    uv run python -m tools.ops.hypothesis_cards write-stage <カードの識別子> --stage 0 --out <場所>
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
- `order`: 仮説カードキューのカードを取り出す順に、口と識別子を表示する（決定 151、仮置き 5）。

終了コード: 0 = 合格（`order` は表示できた）、1 = 不合格（棄却の型）、2 = 入力・ツールの誤り。
成績の数値は扱わない。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Sequence
from pathlib import Path

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import CardFormatError
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.queue import first_seen_times, order_cards, queue_from, queued_cards
from tools.ops.hypothesis_cards.repo import LOOPS_DIR, DirView, ToolFailure
from tools.ops.hypothesis_cards.screening import (
    frozen_card,
    frozen_card_stages,
    preregistered_stages,
    rebuild_frozen_stages,
    screen_card,
    stage_strategy_file,
)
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


def _registered_stages(view: DirView, card_id: str) -> tuple[Sequence[StageResult], object]:
    """作り直した段の並びと、事前登録の記録の `stages`（記録が無ければツールの失敗）。"""
    results = preregistered_stages(view, frozen_card(view, card_id))
    if results is not None:
        path = f"{LOOPS_DIR}/{card_id}/prereg_v1.yaml"
    else:
        results, path = rebuild_frozen_stages(view, card_id).results, stage_digests_path(card_id)
    raw = view.read(path)
    if raw is None:
        raise ToolFailure(f"段の要約値の記録が無い: {path}")
    return results, load_yaml_mapping(Path(path), text=raw.decode("utf-8")).get("stages")


def _write_stage(repo: Path, card_id: str, number: int, out: Path) -> int:
    try:
        results, registered = _registered_stages(DirView(repo), card_id)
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
    if not _write_new(out, stage_strategy_file(stage.strategy_id, stage.strategy)):
        return 2
    print(f"段 {number}: 書いた（{stage.strategy_id}、要約値 {stage.digest}）")
    for instance, parameter in stage.dropped_axes:
        print(f"  使わない格子の軸: {instance}.{parameter}")
    return 0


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
    return _order(args.repo, args.ref)
