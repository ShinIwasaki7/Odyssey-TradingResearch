"""Voyager Research Engine の動きの記録 `runs/runner/log/events.jsonl`（版管理の外。週の要約の件数の
材料。D25 §7）。

1 行が 1 つの出来事（`at`・`kind` と、識別子・件数・時間だけ）。成績の数値・判定の値を書かない。
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from tools.ops.research_runner.state import format_time, parse_time

__all__ = ["EVENT_KINDS", "EventLog"]

#: 出来事の種類（週の要約の行に対応する）。
EVENT_KINDS: Final = frozenset(
    {
        "card_taken",
        "card_finished",
        "card_rejected",
        "run_done",
        "run_failed",
        "run_paused",
        "gate_pass",
        "gate_fail",
        # 関門の不合格の原因が、事前登録のコミットの記録の空だった（カードの識別子と版だけ。
        # `gate_fail` に足して書く。件数に数えない。決定 D46-U37）。
        "gate_prereg_missing",
        "entrance_pass",
        "entrance_fail",
        "review_advance",
        "review_not",
        "review_deferred",
        # 最終検証の起動の直前の、判定待ちの記録の検査に通った（カードの識別子と版だけ。記録の
        # 中身は書かない。件数に数えない。D25 §6.5 の 2026-12-28 の注記）。
        "pending_judgment_clear",
        "stop_new",
        # main の実行の見張り（D33 第14.9節）: 止まり `MAIN_CI_FAILED` が外れた・待ちに入った。
        "main_ci_released",
        "main_ci_waited",
        # 止まりの問いの issue が無い（消された・移された）ので、同じ止まりを新しい issue で
        # 問い直した（新しい止まりではないので `stop_new` に数えない。後片付けの PR）。
        "stop_reasked",
        "ideator_run",
        "cards_written",
        "cards_discarded",
        "deleted",
        # 人間のコマンド `reset-streaks` が失敗の連続の数を 0 に戻した（種類と前の値。D32 の決定 9、
        # 仮置き 13）。Voyager Research Engine の 1 歩は書かない。
        "streaks_reset",
        # merge の頼みと、merge の後の規則の評価の記録の検査（D33 の決定 1・6・11）。
        "merge_requested",
        "merge_verified",
        "merge_bypassed",
        "merge_unverified",
        # AWS の計算機を起こした・外の仕事の状態×出来事表の起きない組に当たった（D37 §5.8。
        # 週の要約の月の費用の行は実装 PR 7）。
        "cloud_launched",
        "cloud_invalid",
        # 研究の保存先（S3）の run の詳細・再現の出力を消した（物の数と大きさ。D37 の仮置き 33）、
        # 取り残しの計算機を消した・知らせた（D37 の仮置き 28）。D37 の実装 PR 7。
        "s3_deleted",
        "cloud_stray_terminated",
        "cloud_stray_noticed",
        # Mac の結果の写し（D40 §4、実装 PR 4）: カードの写しを食い違いで止めて知らせた（H9 (a)）・
        # 版のディレクトリの正本を S3 に切り替えた（§4.2）。カードの識別子と物の数だけ。
        "results_mirror_stopped",
        "results_switched",
        # 図の書き手（D41 §4.8 の表 2-4）: 起動した・台本を置いた・失敗した（結果の識別子と試みの
        # 番号）。人間のコマンド `figures-reset` が台本と記録を消した（仮置き 28。1 歩は書かない）。
        "figure_run",
        "figure_done",
        "figure_failed",
        "figures_reset",
        # 比較の基準（D45 §5.2 の表 2-B、実装 A-2）: 試みを始めた（やり直しを含む）・試みが失敗・
        # 中断した・試みの段が終わった（カードの `card_finished` に数えない）・基準ができた・失敗を
        # 数えた（B3・B4）・B4 の問いに答えがあった。基準の実験の識別子・理由の識別子・番号だけ。
        "baseline_started",
        # 基準の試みの run が終わった・失敗した・止まった（週の要約の run の件数と時間に数えない。
        # D45 §15.2 の A2-Q9）。
        "baseline_run_done",
        "baseline_run_failed",
        "baseline_run_paused",
        "baseline_attempt_failed",
        "baseline_attempt_finished",
        "baseline_done",
        "baseline_failed",
        "baseline_answered",
        # 事前スクリーニング（D46 §8.2、実装 PR 4）: 試みを起動した・正常に終わった（分類の名前・
        # 試行の数・時間・最大メモリ。成績の数値は書かない）・試みが失敗した（やり直す）・
        # 2 回失敗して事前スクリーニングなしで起動待ちへ進めた。カードの識別子・試みの番号・理由の
        # 文だけ。
        "screening_started",
        "screening_done",
        "screening_failed",
        "screening_skipped",
        # 段の比較（D45 §22）: 段を起動した・段が終わった（終わり方・理由の識別子・終了コード・秒・
        # 結果のファイルの大きさ）・起動せずに「出せない」に決めた・表とレポートの作り直しが
        # 終わった。段の成績は書かない。
        "stage_started",
        "stage_ended",
        "stages_not_launched",
        "stage_table_ended",
        "stage_report_ended",
    }
)


@dataclass(frozen=True, slots=True)
class EventLog:
    path: Path

    def add(self, at: datetime, kind: str, **fields: Any) -> None:
        if kind not in EVENT_KINDS:
            raise ValueError(f"出来事の種類でない: {kind}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": format_time(at), "kind": kind, **fields}, ensure_ascii=False)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def between(self, start: datetime, end: datetime) -> Iterator[Mapping[str, Any]]:
        """`[start, end)` の出来事（読めない行は飛ばす）。"""
        if not self.path.is_file():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
                at = parse_time(item["at"])
            except (ValueError, KeyError, TypeError):
                continue
            if start <= at < end:
                yield item
