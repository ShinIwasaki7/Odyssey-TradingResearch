# golden テスト

人工データでの固定 trace との突合（全体計画書 §8.4）。
検証戦略 A・B の trace を保存し、変更時に差分を検査する。

`experiment/expected/` は、単一の実験の保存物の全ファイルの内容のダイジェストの一覧（D35 §4.3 の
PR 1-1。幅の表を使う run の 1 本は D50 の実装 PR 3）。比べる試験は `tests/integration/app/test_artifact_tree_identity.py`。

**部品を足すだけの PR では、ここの期待値を取り直さない**（D49 §5.4 の 4・§6 の 3・§12）。部品を
カタログに足すだけなら、今ある戦略と人工データの run・評価の成果物は変わらないはずである。取り直しが
要るなら、その部品はカタログだけで足せる部品（D49 §5.1 の型 A）ではないので、速い道を止めて長い道
（設計文書）へ移す。部品の守りの試験は `tests/unit/strategy/test_component_guards.py` と
`test_existing_strategies_guard.py`。

## 更新の記録

- 2027-01-01（棄却された版のレポートにも小見出し「取引の診断（判定に使わない）」を出す PR。D44 第6.2節の表 2 の S0 × E10）: `search/expected/` と `search/expected_trending/` の、事前検査で止めた `rejected` の 4 ファイルだけを取り直した。違いは 2 種類だけ:
  - 報告 `search_rejected_report.md`（2 ファイル）: 「9. 診断」の節の両組に、空行・小見出し・空行・取引の診断が無い理由の 1 文の 4 行が増えた（1 ファイルに 8 行。消えた行と変わった行は無い）。
  - 保存物の一覧 `search_rejected.json`（2 ファイル）: `report.md` のダイジェスト 1 つずつ。ほかのファイルのダイジェストと試行台帳は変わっていない。
  前の期待値に 4 行ずつを足した報告とダイジェストを先に作り、プログラムの出力がそれと一致することを確かめた。
- 2027-01-01（試行台帳の比較の前提に、換算の snapshot・スワップの値の版・幅の表の版の 3 項目を足す PR。人間の決定 2026-12-31。D09 第3節・第10.12.6節）: `search/` の 34 ファイル（事前検査で止めた `rejected` を除く全場面）を取り直した。違いは 3 種類だけ:
  - 報告 `*_report.md`（16 ファイル）: 「比較の前提」の表に 3 行（組ごとに 1 つずつの表なので、両組を出す報告は 6 行）増えた。消えた行・変わった行は無い。
  - 保存物の一覧（`.json` の 18 ファイル）: `report.md`・`search/ledger_execution.json`（始めの行のハッシュ値を持つ）・試行台帳の 3 つのダイジェスト。
  - 試行台帳そのもの（ダイジェストだけを固定している）: 行の形式の版が 4 から 6 になり、比較の前提の両組に 3 項目が増えた。
  変更の前（main 1a4d206a）と後のプログラムで 20 場面を実行し、スクリプトで確かめた: (1) 後の台帳から 3 項目を除き、版の番号を戻して鎖を計算し直すと、全場面で前の台帳と 1 バイトも違わない。(2) 後の報告から 3 項目の行を除き、`ledger_execution.json` のハッシュ値を (1) の値に戻すと、前のファイルと 1 バイトも違わない。(3) ほかの 1,086 ファイルは同じ（run の識別子と記録票を含む）。
  - 新しく足した期待値（取り直しではない）: `records/expected/trial_ledger_v5.jsonl`（形式の版 5。変更の前のプログラムで書いた）と `trial_ledger_v6_v7.jsonl`（版 6・7）。前からある `trial_ledger.jsonl`・`trial_ledger_v3.jsonl`・`trial_ledger_v4.jsonl` は変えていない。
- 2027-01-01（出来高不明の足を止める検査と、能力検査の報告の `sources` を作る PR。D06 第10.5節の手順2b）: `experiment/expected/` の `artifact_tree_plain.json`・`artifact_tree_swap.json`・`artifact_tree_table.json` の、記録票 `manifest.json` と結果 `result.json` のダイジェスト（3 場面・計 6 つ）だけを取り直した。違いは、能力検査の報告 `capability_report` に原ファイルの記録 `sources` が増え、書式の番号 `schema_version` が 2 から 3 になったことだけ。新しい 6 ファイルから `sources` を除き、番号を 2 に戻すと、前のダイジェストと一致することをスクリプトで確かめた。探索の期待値（`search/`）を含むほかの期待値は変えていない。
- 2026-12-31（最終検証の記録に、抜けていた予測と読む並びを足す PR。D09 第9.10.5節）: `records/final_validation/final_evaluation.json` だけを取り直した。違いは、項目 `predicted` と `reads` が増えたことだけ。ほかの項目の値は前と同じで、足した 2 項目は同じ場面の `permit.json` の値と同じことを、スクリプトで確かめた。
- 2026-12-31（D45 の実装 B-3 の 1 本目の PR #705。レポートの小見出し「段の比較（判定に使わない）」。人間の承認 2026-12-31）: `search/` の 34 ファイルを取り直した。違いは 2 種類だけ:
  - 報告 `*_report.md`（16 ファイル。`rejected` を除く）: 実行した組と途中で止めた組ごとに、小見出し・空行・段の比較が無い理由の 1 文・空行の 4 行が増えた（合わせて 80 行。消えた行と変わった行は無い）。
  - 保存物の一覧（`.json` の 18 ファイル）: `report.md` のダイジェスト 1 つずつ。ほかのファイルのダイジェストと試行台帳は変わっていない。
  前の期待値に 4 行を足した報告とダイジェストを先に作り、プログラムの出力がそれと一致することを確かめた。`expected_mt5/` の 2 ファイルは、報告の全文を持たないので、違うファイルが `report.md` だけであることを確かめてから、プログラムの出力のダイジェストを書いた。
- 2026-12-29（エージェントの定義と Voyager Research Engine の文の古い呼び名を、用語辞書 `docs/glossary.md` の語に置き換える PR。人間の決定 2026-12-29）: 探索の報告の行の名前「得意な局面の確かめ」を「得意な局面の検証」に変えたので、`search/expected/` と `search/expected_trending/` の `search_v5`・`search_v6_swap`・`search_v6_swap_mixed` の 12 ファイルと、`search/expected_both/` の `search_meets` の 2 ファイルを取り直した。違いは 2 種類だけ:
  - 報告 `*_report.md`（7 ファイル）: この行の名前（1 ファイルに 1 行ずつ。両方の組を計算する `search_meets` だけ 2 行）。
  - 保存物の一覧（`.json` の 7 ファイル）: `report.md` のダイジェスト 1 つずつ。ほかのファイルのダイジェストと試行台帳は変わっていない。
  前の期待値の行の名前だけを置き換えて、報告の全文とダイジェストを先に作り、プログラムの出力がそれと一致することを確かめた。
- 2026-12-29（`src/` の古い呼び名を、用語辞書 `docs/glossary.md` の語に置き換える PR。人間の決定 2026-12-29）: 出力の文の呼び名だけが変わったので、36 ファイルを取り直した。違いは 3 種類だけ:
  - `cli/expected/surface.json` と `cli/expected/help.txt`: 引数とコマンドの help の文 35 個（と、それに伴う help.txt の折り返し）。引数の名前・既定値・終了コードは変わっていない。
  - `search/expected/` と `search/expected_trending/` の報告 `*_report.md`（14 ファイル）: 「走り終えた」→「実行し終えた」、「走らせた」→「実行した」の 2 種類。
  - 保存物の一覧（`experiment/expected/` の 5 ファイル、`search/` の 15 ファイル）: `report.md` のダイジェスト 1 つずつ。ほかのファイルのダイジェストと試行台帳は変わっていない。
  新しい報告の文の呼び名を元に戻すと、前の期待値の全文かダイジェストと一致することを、全部のファイルで確かめた。
- 2026-12-29（D68 の実装 PR 3。標準の組が「満たす」の版と比較の基準の版だけ、候補の組を計算する。D68 第5.2節が取り直しを許した所。人間の決定 D68-1 = A・D68-2 = A）: 下の 3 種類を取り直した。取り直しの前に、変更の前のプログラム（main e1ff5374）が今の期待値と 1 バイトも違わない出力を作ることを確かめ、前と後の全ファイルの違いがどれも D68 第3.3節の表か、引数の説明文の直しに当たることをスクリプトで確かめた。**標準の組のファイルは 1 つも変わっていない。**
  - `search/expected/` と `search/expected_trending/`（どちらも同じ 7 場面で同じ数。事前検査で止めた `rejected` は変わらない）: (1) 途中で止めた `interrupted` を除く 6 場面で、候補の組のファイルが無くなった（合わせて 117 個ずつ）。(2) 同じ 6 場面の `experiment_outcome.json`（候補の組の欄が空になり、候補の組のダイジェストが消えた）と、`report.md`（候補の組の節が 1 行になり、組の判定の行・組の保留の印・前書きの文が替わった。標準の組の節で消えたのは「もう 1 つの組にも同じ表がある。」の 1 文だけ）。(3) `interrupted` も含む 7 場面で、試行台帳のハッシュ値（行の形式版が 3 から 4 になり、終わりの行の候補の組の欄が空になった）と、始めの行のハッシュ値を持つ `search/ledger_execution.json`。
  - `search/expected_mt5/search_tree.json`: 同じ理由で、候補の組のバックテストの成果物 210 個と記録 22 個が無くなり、`experiment_outcome.json`・`report.md`・`search/ledger_execution.json`・試行台帳の 4 つの中身が変わった。
  - `cli/expected/surface.json`・`cli/expected/help.txt`: `experiment run` と `experiment reproduce` の `--variant-mode` の説明文だけ（2 か所ずつ）。引数・既定値・ほかのコマンドの説明は変わっていない。
  - 新しく足した期待値（取り直しではない）: 両方の組を計算する版の `search/expected_both/`（標準の組が「満たす」の版と、比較の基準の版。4 ファイル）と `search/expected_mt5/search_tree_meets.json`。変更の前と後の両方のプログラムで作り、違いが試行台帳のハッシュ値と `search/ledger_execution.json` の 2 つだけであることを確かめた。`records/expected/trial_ledger_v4.jsonl`（行の形式版 4）と `experiment_outcome_standard_only.json`（候補の組の欄が空の結末記録）は、書き口と読み口の往復の固定。
- 2026-12-28（D65 の実装 PR 3。階層の検査の合格の記録を、件数と照合値に替える。D65 の仮置き 14 = A）: `experiment/expected/` の `artifact_tree_plain.json`・`artifact_tree_swap.json`・`artifact_tree_table.json` の、記録票 `manifest.json` と結果 `result.json` のダイジェスト（3 場面・計 6 つ）だけを取り直した。差分の種類は 1 つだけ: 2 つのファイルの能力検査の報告 `capability_report` から、検査の全件 `hierarchy_checks` が無くなり、書式の番号 `schema_version`・件数と照合値 `hierarchy_summary`・不合格の記録 `hierarchy_failures` の 3 項目が増えた。変更の前（266a819e）と後のプログラムで 3 場面を走らせて比べ、報告のこの 4 項目を除く全部の値と並びが同じこと、ほかの全ファイルのダイジェストが同じことを確かめた。増えた・無くなったファイルは無く、探索の期待値（`search/`）を含むほかの期待値は変えていない。
- 2026-12-27（D50 v0.28。閲覧の記録に「違反でない」の行を足す PR）: `cli/expected/surface.json` と `cli/expected/help.txt` を取り直した。差分は、コマンド `gate judge-no-violation` が増えたことと、それに伴うまとまり `gate` の一覧と字下げだけ（1 回目の確認ページの 1 = A・軽い a）。葉のコマンドの数は 24 から 25。ほかのコマンドの引数と help は変わっていない。

- 2026-12-28（D50 の実装 PR 8。最終検証が幅を読む口）: `cli/expected/surface.json` と `cli/expected/help.txt` を直した。差分は、`experiment fix` と `experiment fix-check` の説明の「固定の前の確かめ（8 項目）」が「（9 項目）」になったことだけ（確認ページ 1 回目の 9 = A。D09 第9.11.10節の項目 9）。引数・終了コード・ほかのコマンドの説明は変わっていない。
- 2026-12-28（D65 の実装 PR 1。バックテストの高速化の守り。D65 第5.5節の表の 1〜3 行目）: 新しい場面の期待値を 3 つ足した。**取り直しではない**（既存の期待値は 1 つも変えていない）。どれも、計算の直しを入れる前のプログラム（main 68613aba）で取った。
  - `experiment/expected/artifact_tree_pullback.json`（部品 16 の戦略の run。33 ファイル）と `artifact_tree_history_resets.json`（表22 `HISTORY_RESETS` に行が出る run。33 ファイル）。比べる試験は `tests/integration/app/test_artifact_tree_identity_guard.py`。
  - `search/expected_mt5/search_tree.json`（1 分足・無記録の足・2 試行 × 2 fold、標準と候補でデータの版が違う探索。バックテスト 14 本と版のディレクトリの 469 ファイル、試行台帳）。比べる試験は `tests/integration/app/test_search_tree_identity_mt5.py`。前のプログラムは時刻の規則の一覧を今いるフォルダから読んでいたので、人工の作業場へ移ってから取った。
  - バックテストごとの記録票 `manifest.json` と結果 `result.json` は中身を固定せず、あることだけを `not compared (D65 5.5)` の印で固定した。D65 の実装 PR 3 がこの 2 つの書式を変えるときに、取り直すファイルを今ある 3 場面の 6 つだけに保つため（D65 第5.5節）。

- 2026-12-26（D50 v0.22。封印の取り込みの道具を直す PR）: `cli/expected/surface.json` と `cli/expected/help.txt` を取り直した。差分は 2 つのコマンドの引数だけ: `spread accept-sealed` に必ず要る引数 `--material-root`・`--successor-root` が増え、`--repo-root` の説明が変わった。`spread approve-sealed` の `--repo-root` が、必ず要る `--successor-root` に替わった（走りの前の確認ページ 1 回目の 2 = B、2 回目の 1〜3 = A）。ほかのコマンドの引数と help は変わっていない。

- 2026-12-24（D50 の実装 PR 7。幅の表の封印の部分の取り込み）: `cli/expected/surface.json` と `cli/expected/help.txt` を取り直した。差分は、コマンド `spread accept-sealed`・`spread approve-sealed` とそのまとまり `spread` が増えたことだけ（D50 第0.3節の PR 7 の 1 回目の軽い c・3 回目の 4）。ほかのコマンドの引数と help は変わっていない。

- 2026-12-21（D50 の実装 PR 4。評価の側）: `experiment/expected/artifact_tree_table.json`（幅の表を使う run）だけを
  取り直した。中身が変わったのは 4 ファイルで、差分の種類は人間が承認した 3 つだけ:
  (a) D50 第11節の PR 4 の行が決めた変更（PR 3 の仮置き 22 = A）: 評価の記録 `evaluation.json` に表の版の参照
  `spread_table_ref`・表で幅を付けた約定の件数 `spread_table_fill_count`・材料ごとの件数 `spread_table_materials`
  の 3 項目が増えた（評価の記録の欄。確認ページ 1 回目の軽い確認 c、2 回目の答え 3 = B）。レポート `report.md` の
  「4. 指標」の節に仮定付きの印の段（小見出しと 4 行）が増えた（印のレポートの行。1 回目の答え 1 = A・軽い確認 a、
  材料の行は 2 回目の答え 3 = B）。
  (b) 確認ページ 2 回目の答え 2 = A: 結末記録 `experiment_outcome.json` に `spread_table`（表の版と件数）の欄が
  増えた。
  (c) 確認ページ 2 回目の答え 3 = B: run の結果 `result.json` に材料ごとの件数 `spread_table_materials` の欄が
  増えた（run の識別子と run manifest には入れない。run のディレクトリ名（run の識別子）は変わっていない）。
  増えた・無くなったファイルは無く、ほかの 29 ファイル（run manifest・run の記録の表・評価の表・記録票）の
  ダイジェストは同じ。固定の幅の 2 本（`artifact_tree_plain.json`・`artifact_tree_swap.json`）と探索の固定の
  期待値、評価の固定の表は変えていない（試験で同じことを確かめた）。

- 2026-12-21（D50 の実装 PR 3。幅の表を使う run。D50 第7.1節の 2 (b)、PR 3 の確認ページの 2 回目の答え 仮置き 20 = B）: `experiment/expected/artifact_tree_table.json`（幅の表を使う run。33 ファイル）を足した。場面 1 の筋書きを 157 週前（2023-01-20）へずらし、実験設定の最上位に人工の承認済みの表の版を書いた run（`tests/integration/app/test_artifact_tree_identity.py` の場面 3。表の値はすべて作り話）。既存の期待値（`artifact_tree_plain.json`・`artifact_tree_swap.json` と、ほかのすべての期待値）は変えていない。

- 2026-12-17（D44 の実装 PR 4。ストップロスと利確の幅の近似。D44 §8.2 の予告どおり、司令塔の指示で PR 1〜3 と同じ手順で取り直した）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した。取り直しの作業場所は git の作業木の外に置き、main の期待値（実装 PR 3 までの形）と比べた。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、`search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` の中身が変わった（成果物の形の版 4・診断の版 2 と、項目 10 の欄 `widths`。人工データには 1 分足の系列が無いので、取引のある組は「出せない（理由）」、取引の無い組は 0 件の表）、(2) 同じ場面の `experiment_outcome.json` の取引の診断のダイジェストが変わった、(3) `report.md` の「取引の診断（判定に使わない）」の小見出しの中で、診断の版の行が「1」から「2」に変わり（各場面 2 行）、項目 10 の行が足された（各場面 8〜58 行）。増えたファイル・消えたファイル・消えた行と、診断の版の行のほかに変わった行は無い（元の報告の行の並びは、診断の版の行を置き換えると新しい報告の部分列で、足された行はすべてその小見出しの中）。試行台帳のバイト列、`experiment_manifest.json`、run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）と途中で止めた場面（`interrupted`）は変わらない。**同じ PR の中でもう 1 回取り直した（2026-12-17、PR #483 の仮置き 1 への人間の決定の後）**: 項目 10 の表を出す組（取引の無い組）の報告で、「狭める」の意味の注記が 1 行増え、「損益は R で数える」の注記が 1 行変わった（各組 2 行。7 場面の報告と、その報告のダイジェストだけが変わった）。成果物・結末記録・試行台帳は変わらない。
- 2026-12-17（D44 の実装 PR 3、PR #479。時間帯・決済の理由・売買の向き・曜日ごとの損益と、取引機会から約定までの通過件数。D44 §8.2 の予告どおり、司令塔の指示で取り直した。D44 v0.7 の人間の決定（区分の 4 つの表で列をそろえる）の後に取り直し直した）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した。取り直しの作業場所は git の作業木の外に置き、main の期待値（実装 PR 2 までの形）と比べた。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、`search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` の中身が変わった（成果物の形の版 3 と、項目 5・6・7・9 の欄 `segments`・項目 8 の欄 `funnel`）、(2) 同じ場面の `experiment_outcome.json` の取引の診断のダイジェストが変わった、(3) `report.md` の「取引の診断（判定に使わない）」の小見出しの中に、項目 5〜9 の表（区分の 4 つの表はどれも件数・合計・平均（R）・勝率・保有時間の中央値の列）と並べた区分の数の注記の行が足された（各場面 118〜126 行。計 1,496 行）。増えたファイル・消えたファイル・消えた行・変わった行は無い（元の報告の行の並びは新しい報告の部分列で、足された行はすべてその小見出しの中）。試行台帳のバイト列、`experiment_manifest.json`、run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）と途中で止めた場面（`interrupted`）は変わらない。
- 2026-12-17（D44 の実装 PR 2、PR #478。最大含み益・最大含み損・入場の後の値動き。人間の許可 2026-12-17）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した（D44 §8.2 の予告どおり）。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、`search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` の中身が変わった（成果物の形の版 2 と、項目 2・3・4 の欄 `excursions`。人工データには 1 分足の系列が無いので、取引のある組は「出せない（理由）」、取引の無い組は 0 件の表）、(2) 同じ場面の `experiment_outcome.json` の取引の診断のダイジェストが変わった、(3) `report.md` の「取引の診断（判定に使わない）」の小見出しの中に、項目 2・3・4 の行が足された。増えたファイル・消えたファイル・消えた行・変わった行は無い（元の報告の行の並びは新しい報告の部分列で、足された行はすべてその小見出しの中）。試行台帳のバイト列、`experiment_manifest.json`、run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）と途中で止めた場面（`interrupted`）は変わらない。

- 2026-12-17（D44 の実装 PR 1、PR #476。取引の診断の土台と費用の前と後の損益。人間の許可 2026-12-17）: `search/expected/` と `search/expected_trending/` の探索の固定の期待値を取り直した（D44 §8.2 の予告どおり）。差分の種類は 3 つだけ: (1) 事前検査で止めた場面と途中で止めた場面を除く各場面で、版のディレクトリに `search/trade_diagnostics_standard.json` と `search/trade_diagnostics_candidate.json` が増えた、(2) 同じ場面の `experiment_outcome.json` に取引の診断の成果物のダイジェストの欄 `trade_diagnostics` が増えた、(3) `report.md` の「9. 診断（判定に使わない）」の組ごとの本文に小見出し「取引の診断（判定に使わない）」と項目 1 の表の行が足された（途中で止めた場面は「取引の診断が無い（実行が途中で止まった）」の行だけ）。消えたファイル・消えた行・変わった行は無い（元の報告の行の並びは新しい報告の部分列）。試行台帳のバイト列と run・評価の成果物は変わらない。事前検査で止めた場面（`rejected`）は変わらない。

- 2026-12-03（D35 の PR 1-1、main c93dbb6 で取得）: `experiment/expected/artifact_tree_plain.json`（スワップを計上しない run。33 ファイル）と `artifact_tree_swap.json`（スワップを計上する run。34 ファイル）を足した。JSON と Markdown は内容のバイト列の SHA-256、parquet は列名・列の型・全行の SHA-256（JSON をバイト列で比べるのは PR 1-1 の仮置き 3 の決定。同じ PR の中で期待値を取り直した）。

- 2026-10-17（実装 PR-C、配布 tick 記録を再現するモデル）: 評価の入力表に判断履歴の表20〜22 を足し（D07 §28.3）、`FILL_DIAGNOSTICS` に列 `resumed_after_unrecorded_minutes`・`gap_kind`、集計に `PARTIAL_COVERAGE_PUBLICATION`・`RESUMPTION_FILL`・`UNRECORDED_EVENT` の 3 種を足した。HistData の経路の run でも表の形は同じ（D06 §18.10・D07 §28.3）なので、`category_counts.tsv`（0 件の鍵 8 行）・`fill_diagnostics.tsv`（空の 2 列）・`consistency_checks.tsv`（必須列の検査が読む表の一覧）を更新した。指標・取引・費用の値は変わっていない。
