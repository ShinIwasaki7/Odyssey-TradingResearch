# golden テスト

人工データでの固定 trace との突合（全体計画書 §8.4）。
検証戦略 A・B の trace を保存し、変更時に差分を検査する。

`experiment/expected/` は、単一の実験の保存物の全ファイルの内容のダイジェストの一覧（D35 §4.3 の
PR 1-1）。比べる試験は `tests/integration/app/test_artifact_tree_identity.py`。

## 更新の記録

- 2026-12-17（D44 の実装 PR 3、PR #479。時間帯・決済の理由・売買の向き・曜日ごとの損益と、取引機会から約定までの通過件数。D44 §8.2 の予告どおり、司令塔の指示で取り直した。D44 v0.7 の人間の決定（区分の 4 つの表で列をそろえる）の後に取り直し直した）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した。取り直しの作業場所は git の作業木の外に置き、main の期待値（実装 PR 2 までの形）と比べた。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、`search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` の中身が変わった（成果物の形の版 3 と、項目 5・6・7・9 の欄 `segments`・項目 8 の欄 `funnel`）、(2) 同じ場面の `experiment_outcome.json` の取引の診断のダイジェストが変わった、(3) `report.md` の「取引の診断（判定に使わない）」の小見出しの中に、項目 5〜9 の表（区分の 4 つの表はどれも件数・合計・平均（R）・勝率・保有時間の中央値の列）と並べた区分の数の注記の行が足された（各場面 118〜126 行。計 1,496 行）。増えたファイル・消えたファイル・消えた行・変わった行は無い（元の報告の行の並びは新しい報告の部分列で、足された行はすべてその小見出しの中）。試行台帳のバイト列、`experiment_manifest.json`、run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）と途中で止めた場面（`interrupted`）は変わらない。
- 2026-12-17（D44 の実装 PR 2、PR #478。最大含み益・最大含み損・入場の後の値動き。人間の許可 2026-12-17）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した（D44 §8.2 の予告どおり）。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、`search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` の中身が変わった（成果物の形の版 2 と、項目 2・3・4 の欄 `excursions`。人工データには 1 分足の系列が無いので、取引のある組は「出せない（理由）」、取引の無い組は 0 件の表）、(2) 同じ場面の `experiment_outcome.json` の取引の診断のダイジェストが変わった、(3) `report.md` の「取引の診断（判定に使わない）」の小見出しの中に、項目 2・3・4 の行が足された。増えたファイル・消えたファイル・消えた行・変わった行は無い（元の報告の行の並びは新しい報告の部分列で、足された行はすべてその小見出しの中）。試行台帳のバイト列、`experiment_manifest.json`、run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）と途中で止めた場面（`interrupted`）は変わらない。

- 2026-12-17（D44 の実装 PR 1、PR #476。取引の診断の土台と費用の前と後の損益。人間の許可 2026-12-17）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した（D44 §8.2 の予告どおり）。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、版のディレクトリに `search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` が増えた、(2) 同じ場面の `experiment_outcome.json` に取引の診断の成果物のダイジェストの欄 `trade_diagnostics` が増えた、(3) `report.md` の「9. 診断（判定に使わない）」の組ごとの本文に小見出し「取引の診断（判定に使わない）」と項目 1 の表の行が足された（途中で止めた場面は「取引の診断が無い（実行が途中で止まった）」の行だけ）。消えたファイル・消えた行・変わった行は無い（元の報告の行の並びは新しい報告の部分列）。試行台帳のバイト列と run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）は変わらない。

- 2026-12-03（D35 の PR 1-1、main c93dbb6 で取得）: `experiment/expected/artifact_tree_plain.json`（スワップを計上しない run。33 ファイル）と `artifact_tree_swap.json`（スワップを計上する run。34 ファイル）を足した。JSON と Markdown は内容のバイト列の SHA-256、parquet は列名・列の型・全行の SHA-256（JSON をバイト列で比べるのは PR 1-1 の仮置き 3 の決定。同じ PR の中で期待値を取り直した）。

- 2026-10-17（実装 PR-C、配布 tick 記録を再現するモデル）: 評価の入力表に判断履歴の表20〜22 を足し（D07 §28.3）、`FILL_DIAGNOSTICS` に列 `resumed_after_unrecorded_minutes`・`gap_kind`、集計に `PARTIAL_COVERAGE_PUBLICATION`・`RESUMPTION_FILL`・`UNRECORDED_EVENT` の 3 種を足した。HistData の経路の run でも表の形は同じ（D06 §18.10・D07 §28.3）なので、`category_counts.tsv`（0 件の鍵 8 行）・`fill_diagnostics.tsv`（空の 2 列）・`consistency_checks.tsv`（必須列の検査が読む表の一覧）を更新した。指標・取引・費用の値は変わっていない。
