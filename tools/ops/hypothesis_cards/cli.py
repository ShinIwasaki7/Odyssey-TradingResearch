"""仮説カードの道具の小さなコマンド（人間がカードを置く前の確かめと、取り出しの順番の表示）。

使い方（リポジトリの根で）::

    uv run python -m tools.ops.hypothesis_cards check research/hypotheses/queue/<カード>.yaml
    uv run python -m tools.ops.hypothesis_cards check-stages \\
        research/hypotheses/stages/<カード>.yaml
    uv run python -m tools.ops.hypothesis_cards order --ref origin/main

- `check`: D25 §3.5 の検査 1〜7・5b（準備の確かめを除く）を当て、合否・理由の識別子・食い違いを
  表示する。カードを置く前の確かめなので、新しく足すカードとして書式の版 3 を求める
  （D47 §3.2）。合格なら版 1 の生成物のパスと SHA-256 も表示する（ファイルは書かない）。
  段の一覧を持つカード（書式の版 4）は、段ごとの結果も表示する。作れない段があっても**カードは合格の
  まま**（終了コード 0）で、固定の前に書き手が直せるように知らせるだけ（D45 §19）。
- `check-stages`: 固定済みのカードの段の別のファイル（D45 §9）を読み、段ごとの結果を表示する。
- `order`: 待ち行列のカードを取り出す順に、口と識別子を表示する（決定 151、仮置き 5）。

終了コード: 0 = 合格（`order` は表示できた）、1 = 不合格（棄却の型）、2 = 入力・道具の誤り。
成績の数値は扱わない。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Sequence
from pathlib import Path

from tools.ops.hypothesis_cards.card import CardFormatError
from tools.ops.hypothesis_cards.queue import first_seen_times, order_cards, queue_from, queued_cards
from tools.ops.hypothesis_cards.repo import HYPOTHESES_DIR, DirView, ToolFailure
from tools.ops.hypothesis_cards.screening import frozen_card_stages, screen_card
from tools.ops.hypothesis_cards.stages import (
    CONFIRMATION_NOTE,
    STAGE_REASON_WORDS,
    STALE_NOTE,
    StageFileError,
    StageResult,
    parse_stage_file,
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
        raw = next(
            (
                found
                for place in ("taken", "done")
                if (found := view.read(f"{HYPOTHESES_DIR}/{place}/{listed.card_id}.yaml"))
                is not None
            ),
            None,
        )
        if raw is None:
            raise ToolFailure(f"固定済みのカード {listed.card_id} が無い")
        results = frozen_card_stages(view, raw, listed)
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
    parser.add_argument("--repo", type=Path, default=Path("."), help="リポジトリの根")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="カードの機械の検査（D25 §3.5）")
    check.add_argument("card", type=Path)
    stages = sub.add_parser("check-stages", help="固定済みのカードの段の一覧の検査（D45 §19）")
    stages.add_argument("stages", type=Path)
    order = sub.add_parser("order", help="取り出しの順番（D25 §3.6）")
    order.add_argument("--ref", default="HEAD", help="main の first-parent の履歴を読む参照")
    args = parser.parse_args(argv)
    if args.command == "check":
        return _check(args.repo, args.card)
    if args.command == "check-stages":
        return _check_stages(args.repo, args.stages)
    return _order(args.repo, args.ref)
