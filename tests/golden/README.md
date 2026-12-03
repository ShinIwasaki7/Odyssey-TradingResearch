# golden テスト

人工データでの固定 trace との突合（全体計画書 §8.4）。
検証戦略 A・B の trace を保存し、変更時に差分を検査する。

`experiment/expected/` は、単一の実験の保存物の全ファイルの内容のダイジェストの一覧（D35 §4.3 の
PR 1-1）。比べる試験は `tests/integration/app/test_artifact_tree_identity.py`。

## 更新の記録

- 2026-12-03（D35 の PR 1-1、main c93dbb6 で取得）: `experiment/expected/artifact_tree_plain.json`（スワップを計上しない run。33 ファイル）と `artifact_tree_swap.json`（スワップを計上する run。34 ファイル）を足した。JSON と Markdown は内容のバイト列の SHA-256、parquet は列名・列の型・全行の SHA-256（JSON をバイト列で比べるのは PR 1-1 の仮置き 3 の決定。同じ PR の中で期待値を取り直した）。

- 2026-10-17（実装 PR-C、配布 tick 記録を再現するモデル）: 評価の入力表に判断履歴の表20〜22 を足し（D07 §28.3）、`FILL_DIAGNOSTICS` に列 `resumed_after_unrecorded_minutes`・`gap_kind`、集計に `PARTIAL_COVERAGE_PUBLICATION`・`RESUMPTION_FILL`・`UNRECORDED_EVENT` の 3 種を足した。HistData の経路の run でも表の形は同じ（D06 §18.10・D07 §28.3）なので、`category_counts.tsv`（0 件の鍵 8 行）・`fill_diagnostics.tsv`（空の 2 列）・`consistency_checks.tsv`（必須列の検査が読む表の一覧）を更新した。指標・取引・費用の値は変わっていない。
