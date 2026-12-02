# D35: リファクタリングの計画（段階 0〜3）の設計案

作成日: 2026-12-03
状態: **v0.1 案（下書き。2026-12-03）**。人間が承認したリファクタリングの計画（計画のページ。範囲は段階 0〜3）と、2026-12-03 の人間の決定 1〜6（原文は第0.4節）を、実装の作業役が 1 本ずつ PR にできる形に書いた。要決定 1 件（D35-1。第0.2節）・仮置き 16 件（第0.3節）。**merge をもって承認**。承認の前に、本書に従う実装を始めない。本書は文書だけを足し、コード（`src/` `tests/` `tools/` `pyproject.toml` `uv.lock`）・設定・他の設計文書の本文を変えない。

**この文書が扱うこと**: 研究基盤のコード（製品コード `src/`、道具 `tools/`、テスト `tests/`）の読みやすさと保守のしやすさを、**計算結果と外部仕様を 1 つも変えずに**改める作業の計画。中身は 3 つ。

- **段階 1（守りを足す）**: リファクタリングの前後で「結果が同じ」を確かめられる固定値のテストと、「移動だけ」を確かめる道具を足す。製品コードは触らない。
- **段階 2（掃除）**: 未使用のコードの削除、文書の更新、テスト補助の共有、小さな直し、2 つの検査規則の有効化。
- **段階 3（重複の統合）**: 本体が同じ重複だけを 1 か所に寄せる。

**文書番号について**: `origin/main`（3e4b293）の `docs/design/` は D34 まで使っており、開いている PR（#283）にも D35 は無い（2026-12-03 に `git ls-tree` と `gh pr list` で確かめた）。次の番号として `D35` とした（仮置き 1）。

**本書で読んだもの・読まなかったもの**:

- 読んだもの: `CLAUDE.md`、`docs/pr_review_policy.md`（§1〜§3.1・§4.1〜§4.4・§5〜§7）、`.claude/skills/pr-review/SKILL.md`、D33・D32（文書の型の手本）、D28 の付録（付録の前例）、D17 の §3 の G1 と仮置き 8・17〜19（実データの前後比較の前例）、PR #137 の本文（前例の実行の記録）、`tools/ops/regression_digest.py` の冒頭の説明と引数、`src/odyssey_fx/common/canonical.py` の `code_digest_hex`、`src/odyssey_fx/app/cli/main.py` の `experiment run` の引数、`pyproject.toml` の `[tool.ruff]`、`configs/experiments/strategy_a_usdjpy_mt5_standard.yaml` の冒頭、D06 の `has_processed` の記述（エラー文の参照）、`git diff --stat e71b96c origin/main`（調査の後にスワップの PR が変えたファイルの一覧）。
- 版管理の外の資料（司令塔の一時の作業場所。再起動で消えるので、必要な内容は本書と付録に写した）: 計画のページ（`refactor_plan.html`）、人間の決定の控え（`refactor_decisions_2026-12-03_verbatim.md`。第0.4節に一字も変えずに写した）、調査の報告 9 本（`refactor_survey/01`〜`09`。付録 [D35_appendix_refactoring_survey.md](D35_appendix_refactoring_survey.md) に写した）。
- 読むだけの実行（設定ファイルは変えていない）: `ruff check --no-cache --select BLE001,S101 src tools --statistics` と `tests` の同じ数え上げ（第4.4節の PR 2-2）、未使用の候補の名前の `grep -rnw`（第7.2節）。
- 読まなかったもの: `runs/` `data/` `research/*.jsonl` `research/loops/` `docs/data/` `docs/status/` `docs/runs/` `docs/traces/` `.hypothesis/` の中身。2024-01-01 以降の市場の値（価格・スワップ・スプレッド・約定の統計）。**本書に成績の値・判定の値は無い**。数は件数・行数・分・本数だけである。

**凡例**: 【原文】人間の言葉そのもの／【既決】本書より前に人間が決めたこと（出典つき）／【事実】出典つきで確かめたこと（2026-12-03。調査は main e71b96c、本書の確かめ直しは main 3e4b293）／【推定】根拠つきの見込み（決定ではない）／【導出】既決と事実から一意に読めること／【案】設計役の案（承認で確定）／【推奨】設計役の推奨（**決定ではない**）／【要決定】人間が決める（番号 D35-n。第0.2節）／【決定】人間が選んだ選択肢（第0.4節の原文が正本）／【仮置き】設計役が置いた暫定の前提（番号 1〜。第0.3節）。

**用語**（初出の説明。以後は短い名前で書く）:

| 短い名前 | 何を指すか | 正式な識別子・出典 |
|---|---|---|
| コードの指紋 | `src/odyssey_fx/` の下の全 `.py` の「相対パスと中身」から作るハッシュ。run と snapshot の識別子に入る | `code_digest`。`common/canonical.py` の `code_digest_hex`、D02 §9.4、ADR-0006 |
| 計画のページ | 2026-12-03 に人間に見せて決定を得た、リファクタリング計画の HTML のページ（調査結果と案。決定前の題は「D34」としていたが、D34 は研究ポリシー第 6 版で使われたので本書は D35） | 第0.4節の 1 行目の URL |
| 段階 0〜5 | 計画のページの段階。0 準備・1 守りを足す・2 掃除・3 重複の統合・4 巨大ファイルの分割・5 長い関数の分解 | 計画のページ 4 節。今回は 0〜3（決定 1） |
| 1 回限りの道具 | 役目を終えた調査・監査・報告の道具。手を入れない | 決定 4。一覧は第7.1節 |
| 固定値のテスト（golden） | いまの main が出す値・ファイルの中身を、リポジトリに書いた期待値と比べるテスト | 既存の前例は `tests/integration/app/test_mt5_run_identity.py` と `tests/golden/` |
| 移動の検査 | 関数とクラスごとに、本体（中身）が前と後で同じかを比べる道具。段階 1 で足す | 計画のページの段階 1 の項目 8 |
| 実データの前後比較 | 研究期間（2017〜2023）の実データで、変更前と変更後に同じ実験を 1 本ずつ走らせ、識別子の列を除いた中身を比べること | 決定 5、D17 §3 の G1 の (4) の前例、`tools/ops/regression_digest.py` |
| 回帰確認用のダイジェスト | 評価の 5 表と判断履歴の表から、コードが変われば必ず変わる列（run の識別子など）を除いて作るハッシュ。一致・不一致だけを出す | D06 §19.15、`tools/ops/regression_digest.py` |
| 指摘 ID | 調査の報告の指摘の番号。接頭辞は ARCH（構成）・STAT（静的な数え上げ）・EVAL（評価）・APP（アプリ層）・MKT/CMN（市場データ・共通部品）・BT/STR（バックテスト・戦略）・OPS（運用の道具）・TOOL（調査スクリプト・画面）・TEST（テスト） | 付録 A |

---

## 0. 既決と、本書で人間が決める事項

### 0.1 既決の引用（本書が前提にする決定。原文は各出典が正本）

| 既決 | 何を決めたか（要旨） | 出典 | 本書で当てる節 |
|---|---|---|---|
| 決定 1 = B | 範囲は段階 0〜3。段階 4（巨大ファイルの分割）と段階 5（長い関数の分解）は行わない | 第0.4節 | 1、4 |
| 決定 2 = A | 何も抑えていない検査除外の注記（`# noqa`）93 件について、広い例外の捕捉（BLE001）と `assert`（S101）の 2 規則を製品コードと道具（`src/` `tools/`）に有効にする。外部コマンドの注記（S603・S607）23 件は残す | 第0.4節 | 4.4 の PR 2-2 |
| 決定 3 = A | 台帳のロックと追記の補助は、パッケージの中だけで共有する（市場データに 1 つ、評価に 1 つ）。依存の規則（import-linter）と設計書 D02 は変えない | 第0.4節 | 4.5 の PR 3-3 |
| 決定 4 = A | 役目を終えた 1 回限りの道具（`tools/survey/` の調査スクリプトと、`tools/ops/` の監査・補充の報告の道具）は、そのまま置き、手を入れない | 第0.4節 | 7 |
| 決定 5 = A | 実データの前後比較は計 2 本（製品コードを変える前の基準 1 本、段階 3 の完了後 1 本）。実行のたびに人間の go が要る | 第0.4節 | 5.3 |
| 決定 6 = A | 段階 1 のテストのうち、項目 5（補充の検証・MT5 の受入れ・1 分足の集約・採用審査・最終の再計算の振る舞いの固定）と、項目 6 のうち「ソースを走査するテストの対象を広げる」部分は、今回足さない | 第0.4節 | 4.3 |
| コードの指紋の定義 | `odyssey_fx` の全 `.py` を相対パスの順に `パス + \0 + 長さ + \0 + 中身` で SHA-256 に入れる。正規化しない。git の状態は使わない | D02 §9.4、`common/canonical.py` の `code_digest_hex` | 2 |
| run の識別子にコードの指紋を入れる | 同じ入力でもコードが変われば run の識別子が変わる。過去の run の再現（`experiment reproduce`）はコードの違いで止まる | ADR-0006、D07 §21.1 | 2 |
| 依存の向きの規則 | パッケージ間の import の向きを 15 の契約で機械に検査させる。`tools/` は契約の外。`src` から `tools` を import しない | D01 §3・§6・§7.1、ADR-0004 | 4.5 |
| 共通部品はファイルの入出力を持たない | `odyssey_fx.common` に I/O を置かない | D02 §2 | 4.5（決定 3 と同じ理由でハッシュの補助も共通部品に置かない。仮置き 9） |
| 実データの前後比較の前例 | 換算の実装の前と後の main で、順 3 の検証戦略 A・標準の組の設定を 1 本ずつ走らせ、回帰確認用のダイジェストの一致を確かめた（各 約 32 分。成果物は版管理の外。値は PR 本文に書いた） | D17 §3 の G1 の (4)・仮置き 8・19、PR #137 の本文と仮置き 20 | 5.3 |
| 2024 年以降の値を開かない | 2024-01-01 以降の価格・スワップ・スプレッド・約定の統計を開かない・引用しない | ADR-0037 第7項、ADR-0046 | 全体 |
| レビューの規則 | Codex のレビューは必須。3 巡の安全弁。merge は人間 | 方針文書 §2・§4・§7 | 4（各 PR） |

### 0.2 要決定の一覧（1 件。未決）

#### D35-1 「1 回限りの道具」（決定 4）の境界をどこに引くか

**何を決めるか**: 決定 4 の文は「`tools/survey/` の調査スクリプトと、`tools/ops/` の監査・補充の報告の道具」。調査（報告 07・08）は、そのうち 8 本を「1 回限り」と分類したが、**その 8 本だけが使う部品 3 本**（`tools/survey/mt5_gap_aggregate.py`・`tools/survey/full_period_feasibility.py`・`tools/ops/research_history_gaps.py`）と、**1 回限りの道具の専用のテスト**を含めるかは、決定の文から読み切れない（第7.1節の表の「境界」の行）。

**結果にどう影響するか**: 未使用の削除の件数（第7.2節）と、段階 3 で部品の間の重複（TOOL-3）を統合するかが変わる。それ以外の PR は変わらない（部品 3 本には、ほかに予定した変更が無い）。

| 選択肢 | 中身 | 影響 |
|---|---|---|
| **(a) 広く読む【推奨】** | 1 回限りの 8 本に加え、それらだけが使う部品 3 本と、これらの専用のテストにも手を入れない | 未使用の削除から `STRATEGY_TIMEFRAMES`（部品）と `_at_root`（専用テスト）も外す。削除は 12 件。調査の指示の例（`STRATEGY_TIMEFRAMES` を外す）と一致する |
| (b) 狭く読む | 調査が「1 回限り」と分類した 8 本の本体だけに手を入れない。部品 3 本と専用のテストは通常の対象 | 削除は 14 件。部品 2 本の間の時刻・統計の補助の重複（TOOL-3）が段階 3 の候補に入る（1 回限りの道具と共有する分は残る） |

推奨の理由: 部品 3 本の利用者は 1 回限りの道具だけで（報告 07 の OPS-8、報告 08 の TOOL-1）、部品だけを直しても重複は残る。専用のテストは道具の振る舞いを固定するもので、道具を残す以上テストも残すのが「そのまま置く」に合う。

どちらでも変わらないもの: `tools/survey/mt5_api_probe.py` は配備物のハッシュを検査しているので触らない（計画のページ 6 節）。`tools/ops/regression_digest.py` は層 3 で使う現役の道具として扱い、本計画の間は手を入れない（仮置き 14）。`tools/survey/sealed_fetch_plan.py`（封印の定期取得）と `tools/survey/conversion_staleness_scan.py`（スワップの作業の根拠）は現役で、1 回限りの道具ではない。

### 0.3 仮置きの一覧（設計役が置いた暫定の前提。人間が 1 件ずつ「このまま」か「直す」を決める）

| # | 仮置き | 理由・代わりの選択肢 | 節 |
|---|---|---|---|
| 1 | 文書番号は `D35`。ファイル名は `D35_refactoring_plan.md` と付録 `D35_appendix_refactoring_survey.md` | D34 まで使用済みで、開いている PR にも D35 が無い。代わり: 別の名前 | 冒頭 |
| 2 | 人間の決定の原文は、本書の第0.4節に写す（`docs/decisions/` は決定記録 ADR の置き場で、決定の控えの置き場ではない） | D33 §0.4 の前例と同じ。代わり: 別ファイルに置く | 0.4 |
| 3 | 行番号と件数は、調査の時点（main e71b96c）の値として書く。**各実装 PR は着手時に、対象を `grep` で確かめ直し、PR 本文に着手時の main の先頭 7 桁と、件数が変わった項目を書く**（第3.2節の規則） | 調査の後にスワップの PR（3e4b293 など）が `app/cli/main.py` ほか 26 ファイルを変えた。行番号は動く。代わり: 本書の段階で全件を数え直す（スワップの作業がまだ続くので、また動く） | 3.2 |
| 4 | PR の本数は 11〜13 本（段階 0 が 1〜2、段階 1 が 4、段階 2 が 3、段階 3 が 3〜4）。段階 0 の 2 本目は、スワップの調べ直しで対象が増える・減るときだけ作る本書の改訂 | 計画のページの 11〜13 本（決定 6 で 1 本減った後）に合わせた分け方。代わり: 段階 1 を 5 本に分ける | 4.1 |
| 5 | 段階 1 の固定値は、**始める条件 (b)〜(d) を満たした後の main** で取る。PR 1-1〜1-4 の固定値は、それぞれの PR を作る時点の main で取る | スワップの作業が保存物（判断履歴の表など）を変えうる（TEST-01 の注記）。代わり: 本書の merge 時点で取る | 3.1、4.3 |
| 6 | 固定値のテストは、コードの指紋に依存する値（`code_digest`・`env_digest`、経路に入るなら `code_version`）を**既存の同一性試験と同じく差し替えて**固定する。差し替えが効いていることを、PR 1-1 で「`src/` の 1 ファイルにコメント 1 行を足した作業コピーでも通る」ことで確かめる（コミットしない） | 段階 2・3 はコードの指紋を必ず変える（第2節）。差し替えが効いていないと、固定値のテストが段階 2 で全部落ちる。代わり: 差し替えずに、段階 2・3 の PR ごとに固定値を取り直す（同等性を確かめられなくなる） | 4.3 |
| 7 | 段階 1 の項目 1 は、単一の実験の保存物の全ファイル（`report.md` を含む）を固定する。単発のレポートの道具（`evaluation/adapters/report.py`）の全文を別の固定値にはしない。項目 4 の「記録」は最終検証と採用審査の記録で、補充の記録（`refill_store`）は含めない | 計画のページの項目 1・4 の文に合わせた。補充の記録の固定は項目 5 の領域（決定 6 で足さない）。代わり: どちらも足す（PR が大きくなる） | 4.3 |
| 8 | テスト補助の共有の置き場は、既存の `tests/fixtures/`。新しい置き場を作らない。工程ごとに複製されたテスト（`test_step{5,8,10}_*`）は触らない | 調査（STAT-08・TEST-09）が「既に置き場があるのに複製されている」と書いた場所。工程ごとの複製は計画のページ 6 節「触らないもの」。代わり: `tests/helpers/` を新しく作る | 4.4 |
| 9 | 段階 3 で寄せる先は**同じパッケージの中**（依存の向きの規則に合う側）にする。共通部品（`odyssey_fx.common`）に新しい公開の名前を足さない。`tools/` の側は、道具のパッケージの中で寄せる（`tools/ops/research_runner/` の中、`tools/evaluation_checks/` の中）。パッケージをまたぐ道具の重複は、既に片方向の import があるときだけ寄せる（`research_runner` → `runner_ci.model`） | 決定 3 の考え方（規則と D02 を変えない）を、台帳の補助以外にも当てた。代わり: 共通部品に置く（D02 §2 と公開名の表の改訂が要る） | 4.5 |
| 10 | 検査規則の有効化（決定 2）で、`tests/` は `per-file-ignores` で 2 規則とも除く。1 回限りの道具と `mt5_api_probe.py` の違反 11 件は、注記を足さずに `per-file-ignores` でファイルごとに除く（第4.4節の PR 2-2）。注記を足すのは `src/` の 9 件と、スワップの道具の 1 件（調べ直しで確かめる） | `tests/` の `assert` は 13,286 件で、決定 2 の対象は `src/` と `tools/`。1 回限りの道具は決定 4 で手を入れない。`mt5_api_probe.py` は 1 字でも変えると配備物のハッシュが変わる【導出】。代わり: 11 件にも注記を足す（決定 4 と衝突し、配備物のハッシュが変わる） | 4.4 |
| 11 | 「同じ名前で意味が違う関数の改名 2 組」は、`_resolved_window`（STR-8）と `_text`（OPS-10）。同じ名前で値が違う定数（`EXIT_REFUSED` の 7 と 5、`METRIC_SET_VERSION` の 2 と 4）は改名しない | 計画のページ 3 節は「関数 2 組」。定数の名前は道具や試験が import しており、改名は外部の参照を変える。代わり: 定数も改名する | 4.4 |
| 12 | 終了コードの統合は、**名前・値・意味がそろって同じもの**だけ（`src` の `final_validation.py` と `candidate_fixation.py` の `EXIT_OK`・`EXIT_FAILED`・`EXIT_READ_ERROR`・`EXIT_REFUSED`、道具の `detached.py` と `run_experiment.py` の `EXIT_NOT_STARTED`・`EXIT_TIMED_OUT`）。コマンドごとに意味が違う番号（7・8 など）の表は 1 つにまとめない | 段階 3 の「本体が同じ重複だけ」に合わせた。代わり: コマンドの終了コードの表を 1 つのモジュールにまとめる（名前の付け直しが要る） | 4.5 |
| 13 | 現在時刻と乱数 ID の補助を寄せるときは、各モジュールに同じ名前（`_now`・`_new_id`）を import の別名で残し、モジュールの中の呼び出しはその名前のままにする | テストがモジュールの名前を差し替えている場合に、差し替えが効き続ける（TEST-04・TEST-10 の落とし穴）。代わり: 呼び出しを書き換え、テストの差し替え先も同じ PR で直す | 4.5 |
| 14 | `tools/ops/regression_digest.py` は層 3 で使う道具として、本計画の間は手を入れない（`_EVALUATION_DIRECTORY` の重複も寄せない） | 基準の run と後の run を同じ道具で比べるため。代わり: 段階 3 で寄せる（比べる道具が途中で変わる） | 5.3 |
| 15 | 層 3（実データの前後比較）の実験・置き場・手順は第5.3節のとおり: 前例と同じ設定 `configs/experiments/strategy_a_usdjpy_mt5_standard.yaml`、成果物は `--out` でリポジトリの外の再起動で消えない置き場、試行の台帳を書かないことを段階 0 でコードを読んで確かめる、実行器（研究の一巡を進める道具）が run を走らせていない時に走らせる | 前例（PR #137）に合わせた。前例で決まっていない点（置き場の永続性、試行の台帳、実行器との同時実行）を補った。代わり: 新しい版番号の設定を作る（D17 の文）／`runs/` の下に置く（実行器のディスクの片付けの対象になりうる） | 5.3 |
| 16 | 調査で「要確認」とした指摘の閉じ方は第7.3節の表のとおり（多くは「今回は入れない」） | 計画のページの段階 2・3 の項目に無いもの、結果か外部仕様が変わりうるもの、守りのテストが無いものを外した。代わり: 1 件ずつ人間に問う | 7.3 |

### 0.4 人間の決定（原文の記録欄）

司令塔が人間に問い、回答の原文を控えたファイル（版管理の外の `refactor_decisions_2026-12-03_verbatim.md`）を、**一字も変えずに**次に写す（引用の印 `>` の中は控えのファイルの全文。控えの中の「計画のページ」の節番号は決定前の版のもの）。

> # リファクタリング計画の決定の控え（2026-12-03 JST、一字も変えない写し）
>
> 計画のページ: https://claude.ai/artifact/BDhb5vPtdemWD7KAJy8sqY （版 1796251299-c385 の 7 節「決めてほしいこと」）
>
> ## 1. 人間の文（08:1x JST、チャット）
>
> > 決定1はBで決定2はAで
>
> - 決定 1（計画の範囲）の選択肢 B の文面: 「段階 0〜3 まで。巨大ファイルは割らない。PR 12〜14 本、暦で約 1 週間。」
> - 決定 2（何も抑えていない検査除外の注記 93 件）の選択肢 A の文面: 「広い例外の捕捉と assert の 2 つの規則を、製品コードと道具に有効にする。既存の注記がそのまま規約になる。注記の追加は 10〜20 件の見込み。外部コマンドの注記 23 件は残す。」
>
> ## 2. 選択式の問いへの回答（08:2x JST。問いの文と、選ばれた選択肢の文面）
>
> ### 決定 3
> 問い: 「決定 3: 台帳のロックと追記の補助（同じ本体が市場データと評価のパッケージに 3〜4 組ある）を、どこにまとめますか？」
> 回答: 「A パッケージ内で共有 (Recommended)」
> 選択肢の説明: 「市場データに 1 つ、評価に 1 つ置く。依存の規則と設計書は変えない。重複は 3〜4 組から 2 組に減る。」
>
> ### 決定 4
> 問い: 「決定 4: 役目を終えた 1 回限りの道具（データ提供元の調査スクリプト約 6 本と、監査・補充の報告の道具 2〜3 本。テストは約 5,900 行）をどうしますか？」
> 回答: 「A そのまま置く (Recommended)」
> 選択肢の説明: 「手を入れない。過去の決定の根拠を再現する手段として残る。」
>
> ### 決定 5
> 問い: 「決定 5: 実データで変更前と変更後の結果を比べる実行を、何本行いますか？（1 本約 25 分、実行のたびにあなたの go が要る。範囲が段階 3 までになったので選択肢を書き直しました）」
> 回答: 「A 計 2 本 (Recommended)」
> 選択肢の説明: 「製品コードを変える前に基準を 1 本、段階 3 の完了後に 1 本。約 50 分。」
>
> ### 決定 6
> 問い: 「決定 6（範囲を段階 3 までにしたことで生じた問い）: 範囲外になった分割・分解のためだけに計画していたテスト（補充の検証・MT5 の受入れ・1 分足の集約・採用審査・最終の再計算の振る舞いの固定）を、今回足しますか？」
> 回答: 「A 今回は足さない (Recommended)」
> 選択肢の説明: 「PR が 1 本減り、合計 11〜13 本。後で分割や分解を行うときに、その前に足す。段階 2・3 はこれらのファイルの計算に触らない。」

- 本書での扱い: 決定 1 は第1節（範囲）と第4節（PR の一覧）、決定 2 は PR 2-2、決定 3 は PR 3-3、決定 4 は第7節（と要決定 D35-1）、決定 5 は第5.3節、決定 6 は PR 1-1〜1-4 の「やらないこと」。決定 1 の選択肢の文の「PR 12〜14 本」は、決定 6 で 1 本減って 11〜13 本になった（決定 6 の選択肢の説明）。

---

## 1. 目的・範囲・制約

### 1.1 目的

調査（9 つの観点から読むだけで調べた。付録 A）の結論は「コードベースは健全で、大きな設計変更は要らない」。問題は 3 つに絞られる【事実】（計画のページ 1 節）。

1. 巨大なファイル（2,000 行を超えるものが 14 本）。→ 今回は分けない（決定 1）。
2. 小さな補助関数と定数の重複（ハッシュ計算が 47 ファイル、台帳のロックと追記が 3〜4 組、現在時刻の取得が 5 か所、テスト補助の同じ本体が 25 組以上）。→ 段階 2・3。
3. リファクタリングの前後で「結果が同じ」を確かめられる固定値のテストが、1 つの経路・3 つの値しか無い。→ 段階 1 で先に足す。

本書の目的は、2 と 3 を、**計算結果と外部仕様を変えずに**片づける PR の並びを決めること。

### 1.2 本書の境界（本書が決めること／後続に委ねること／前提から受け取ること）

| 本書が決めること | 後続に委ねること（担当） | 前提から受け取ること（出典） |
|---|---|---|
| 範囲（段階 0〜3）と範囲外の一覧（第1.3節） | 各実装 PR の細部: 新しいテストのファイル名・関数名、固定値の書式、寄せた補助の名前（**各実装 PR の仮置き**として PR 本文に挙げ、merge 前に人間が決める。方針文書 §6） | 人間の決定 1〜6（第0.4節） |
| PR の分け方と、PR ごとの対象・やること・やらないこと・完了条件・同等性の層（第4節） | スワップ関連のコードの調べ直しの結果（段階 0 の PR 0-2。本書の改訂として人間が merge で承認） | コードの指紋の定義（D02 §9.4）、run の識別子（ADR-0006、D07 §21.1） |
| 同等性の確かめ方の 3 つの層と、層 3 の手順（第5節） | 段階 4・5 を再開するか（人間。材料は付録 A） | 依存の向きの規則（D01 §3・§6、`pyproject.toml` の import-linter の契約） |
| 触らないものの一覧（第6節） | 別件 4 つ（第1.3節）の設計（それぞれ別の設計文書。担当はまだ無い） | 実データの前後比較の前例（D17 §3 の G1 の (4)、PR #137）、回帰確認用のダイジェストの定義（D06 §19.15） |
| 始める条件と、着手時の確かめ直しの規則（第3節） | 層 3 の 2 本の実行の go（人間。実行のたび） | 2024 年以降の値を開かない（ADR-0037 第7項、ADR-0046） |
| 決定 4 の対象の一覧と、未使用の削除の件数（第7節） | | レビューと merge の規則（方針文書 §2・§3.1・§4・§7） |
| 検査規則の有効化の範囲（第4.4節の PR 2-2） | | |

**レビュー対象範囲**: 本書と付録 A の全体（新しい文書）。表の外（他の設計文書・コード・設定）は対象外。

### 1.3 範囲外

| 範囲外のもの | 理由 | 記録の置き場 |
|---|---|---|
| 段階 4: 巨大ファイルの分割（実行器 `runner.py`、保存役 `fs_store.py`、探索の規則 `search.py`、探索の報告 `search_report.py`、組み立て役 `composition.py`、コマンドの入口 `cli/main.py`、最終検証 `final_validation.py`、市場データの 3 本、戦略の検査 `validate.py`、主ループ `loop.py` と戦略の実行 `evaluator.py` の状態を持たない部分） | 決定 1 = B | 付録 A の第 A.11 節（分け方・テストが差し替える名前・走査するテストが空振りになる箇所） |
| 段階 5: 長い関数の分解（補充の検証 `validate_refill` 409 行、引数の定義 `build_parser` 385 行ほか） | 決定 1 = B | 付録 A の第 A.11 節 |
| 段階 1 の項目 5（分割・分解の対象の振る舞いの固定）と、項目 6 のうち「ソースを走査するテストの対象を広げる」部分 | 決定 6 = A。段階 2・3 はこれらのファイルの計算に触らない | 付録 A の TEST-05・TEST-07 |
| 別件 1: 実行器の外部コマンド（`git`・`gh`）に時間切れが無い | 直すと止まり方が変わる。リファクタリングとは別の設計判断（計画のページ 8 節） | 付録 A の OPS-2 |
| 別件 2: 記録の書き出しの高速化（行ごとの型の解析を型ごとに 1 回に） | 計測が先（計画のページ 8 節） | 付録 A の BT-3・EVAL-11・MKT-11 |
| 別件 3: 古い作業木が 49 個（`.claude/worktrees/`） | コードの問題ではない（計画のページ 8 節）。消すのは人間の確認の後に、名前を確かめた一覧だけ | — |
| 別件 4: カバレッジの計測と、性質テストの乱数の種の固定 | 計画のページ 8 節 | 付録 A の TEST-08 |
| 1 回限りの道具への変更 | 決定 4 | 第7節 |
| スワップ関連のコードの指摘（`tools/ops/swap_ingest/` `tools/ops/swap_discrepancy/`、`src` のスワップ関連） | 別セッションが作業中。始める条件 (c) の調べ直しで扱う | 第3節、PR 0-2 |

### 1.4 制約（すべての PR に当てる）

1. **外部仕様を変えない**: コマンドの引数名・既定値・help 文・終了コードの値・標準出力と標準エラーの文面、設定ファイルの書式と場所、保存されるファイルの書式とバイト列、エラーと報告の文面とその言語、研究の画面の見た目。
2. **計算ロジックと分析結果を変えない**: 演算の順序、丸めの文脈、並べ替えの前提、JSON の項目の並び順（第6節）。実データの前後比較で回帰確認用のダイジェストが一致すること（第5.3節）。
3. **不要な抽象化をしない**: 新しいクラス・基底・登録の仕組みを作らない。寄せる先は小さなモジュール 1 つ（関数か定数）。
4. **依存を足さない**: `uv.lock` と `pyproject.toml` の依存の節（`[project] dependencies` と依存のグループ）を変えない。`pyproject.toml` で変えてよいのは `[tool.ruff.lint]` の規則の選択と `per-file-ignores`、コメントだけ（PR 2-2）。
5. **依存の向きの規則と設計書 D02 を変えない**（決定 3）。各 PR で `lint-imports` が合格すること。
6. **1 回限りの道具に手を入れない**（決定 4。対象は第7.1節）。`tools/survey/mt5_api_probe.py` は 1 字も変えない。
7. **スワップの別セッションの領域**（`tools/ops/swap_ingest/` `tools/ops/swap_discrepancy/`）には、始める条件 (b)(c) を満たすまで触らない。
8. **成績の値を開かない・書かない**。実データの前後比較で出すのは、ダイジェストの一致・不一致と終了コードだけ。

---

## 2. 前提の事実: コードの指紋

【事実】（`src/odyssey_fx/common/canonical.py` の `code_digest_hex`、D02 §9.4、付録 A の APP-1）

- コードの指紋は、`odyssey_fx.__file__` の親ディレクトリの下の全 `.py`（`__pycache__` を除く）を、相対パス（POSIX 区切り）の順に、`相対パス + \0 + 長さ + \0 + 中身のバイト列` で SHA-256 に入れて作る。改行や空白の正規化はしない。git の状態は使わない。
- 値は (1) run の識別子と結果のダイジェスト（ADR-0006、D07 §21.1）、(2) 実験の結末記録、(3) snapshot の変換記録の `code_version` を通して snapshot の識別子、に入る。(4) 再現（`experiment reproduce`）と審査は、保存された指紋と今の指紋を比べ、違えば実行しない。
- したがって、**`src/` を 1 文字でも変えると（コメント・空白・ファイルの移動を含む）、それ以後に作る run と snapshot の識別子は別の値になり、それより前の run の再現はコードの違いで止まる**。これは設計どおりの動きで、`src/` を変えるどの PR でも起きる（スワップの PR でも起きている）。リファクタリングに固有の問題ではない。
- **だから「識別子が同じ」ことは同等性の基準にできない**。同等性は、識別子の列を除いた**中身**で確かめる（第5節）。
- `tests/` と `tools/` の変更は指紋に入らない。段階 1（テストと道具だけ）では識別子は変わらない。段階 2・3 の `src/` を変える PR で変わる。
- 固定値のテストは、指紋に依存する値を差し替えて固定する（既存の `tests/integration/app/test_mt5_run_identity.py` が `composition.code_digest`・`env_digest` を差し替えている）。差し替えは「呼ぶ側のモジュールの名前」に効くので、段階 3 で補助を寄せるときに差し替えが効かなくならないようにする（仮置き 6・13）。

---

## 3. 始める条件と、着手時の確かめ直し

### 3.1 始める条件（4 つとも満たしてから段階 1 の最初の PR を作る）

| # | 条件 | 確かめ方 | 満たさないとき |
|---|---|---|---|
| (a) | 本書（D35）が merge されている | `gh pr view <本書の PR> --json state` が `MERGED` | 始めない |
| (b) | 別セッションのスワップの取り込みの作業が終わっている | 司令塔が人間に確かめる（スワップの作業の PR が開いていないこと。いまは #283 が開いている） | 始めない |
| (c) | スワップ関連のコードを調べ直した | PR 0-2 の手順（第4.2節）。対象: `tools/ops/swap_ingest/`・`tools/ops/swap_discrepancy/`、調査の後に足された・変わった `src` のスワップ関連（3e4b293 の時点で `app/swap_sealed.py`・`app/config/swap_rules.py`・`marketdata/application/swap_sealed_intake.py`・`marketdata/domain/swap_checks.py`・`swap_source.py`・`swap_table.py`・`marketdata/adapters/swap_table_store.py`。その後のスワップの PR で変わったものも含める）と、スワップ関連のテスト | 段階 1 を始めない |
| (d) | 固定値を取り直す前提が整っている: 既存の固定値のテスト（`test_mt5_run_identity.py` ほか）が、その時点の main で合格している | CI の main の最新の結果 | 段階 1 を始めない（スワップの作業の後片付けを待つ） |

段階 2 の最初の PR（`src/` を変える最初の PR）を merge する前に、層 3 の基準の 1 本を走らせる（第5.3節。決定 5）。

### 3.2 着手時の確かめ直しの規則（すべての実装 PR）

調査は main **e71b96c** の時点で行った。本書を書いた時点の main は **3e4b293** で、その間にスワップの実装 PR が `src/odyssey_fx/app/cli/main.py` を含む 26 ファイルを変えている【事実】（`git diff --stat e71b96c origin/main`）。**本書と付録の行番号と件数は、すべて e71b96c の時点の値である**。

各実装 PR は、着手時に次を行い、PR 本文に書く（仮置き 3）。

1. 着手時の `origin/main` の先頭 7 桁。
2. その PR の対象（名前・ファイル）を `grep -rnw`（または ast の集計）で確かめ直した結果。件数・場所が本書と違う項目は「本書 e71b96c の時点 → 着手時」を 1 行ずつ書く。
3. 対象が増えていた（同じ形の重複が新しく足されていた）ときは、**本書の範囲の定義（第4節の表の「やること」の条件）に当てはまるものだけ**を足し、足したことを PR 本文に書く。当てはまるか決められないものは足さずに仮置きにする。
4. 対象が消えていた・形が変わっていたときは、その項目を落として PR 本文に書く（直し方を変えない）。

---

## 4. 段階ごとの PR の一覧

### 4.1 一覧（11〜13 本。仮置き 4）

| PR | 段階 | 題（短い名前） | 変えるもの | 指紋 | 同等性の層 |
|---|---|---|---|---|---|
| 0-1 | 0 | 本書（D35）と付録 | `docs/design/` | 変わらない | — |
| 0-2 | 0 | スワップ関連の調べ直しを本書に足す（必要なときだけ。0〜1 本） | `docs/design/D35*` | 変わらない | — |
| 1-1 | 1 | 単一の実験の保存物の固定 + 重複した定数が等しいことの固定 | `tests/` | 変わらない | 層 1 |
| 1-2 | 1 | 探索の実験の保存物と報告の全文の固定 | `tests/` | 変わらない | 層 1 |
| 1-3 | 1 | コマンドの表面の固定 + 実行器の止まり理由と状態ファイルの往復 | `tests/` | 変わらない | 層 1 |
| 1-4 | 1 | 記録の往復の固定 + 移動の検査の道具 | `tests/`、`tools/ops/` | 変わらない | 層 1 |
| （層 3 の基準） | — | 実データの前後比較の基準の 1 本（PR ではない。人間の go） | 版管理の外 | — | 層 3 |
| 2-1 | 2 | 未使用の削除と小さな直し | `src/` `tools/` `tests/` | **変わる** | 層 1・2 |
| 2-2 | 2 | 文書の更新と 2 つの検査規則の有効化 | `README.md`、`docs/design/D01*`、`pyproject.toml`（規則と注釈だけ）、`src/` `tools/` の注記 | **変わる** | 層 1・2 |
| 2-3 | 2 | テスト補助の共有 | `tests/` | 変わらない | 層 1・2 |
| 3-1 | 3 | 定数を 1 か所に | `src/` `tools/` | **変わる** | 層 1・2 |
| 3-2 | 3 | 現在時刻・乱数 ID・ハッシュの補助を 1 か所に | `src/` `tools/` | **変わる** | 層 1・2 |
| 3-3 | 3 | 読み戻しの検査補助・表の部品・台帳のロックと追記の補助を 1 か所に（決定 3） | `src/` `tools/` | **変わる** | 層 1・2 |
| 3-4 | 3 | （3-1〜3-3 のどれかが大きくなったときの分け。0〜1 本） | — | — | 層 1・2 |
| （層 3 の後） | — | 実データの前後比較の後の 1 本（PR ではない。人間の go） | 版管理の外 | — | 層 3 |

- 段階の中の順序は表の上から。段階 1 の 4 本は互いに独立なので、並行は 2 本まで（司令塔の規律）。段階 2・3 は 1 本ずつ merge してから次を作る（固定値と移動の検査の前提を 1 本ずつ動かすため）。
- **どの PR も merge は人間**。Codex のレビュー（方針文書 §4）と設計適合レビュー（§5）を通す。
- 各 PR の本文には、§3.1 の対象範囲の表（本書の該当の節を挙げる）、番号つきの仮置き、第3.2節の確かめ直しの結果、各層の結果を書く。

### 4.2 段階 0（準備）

**PR 0-1（本書）**: 文書だけ。完了条件は merge（人間の承認）。

**PR 0-2（スワップ関連の調べ直し。0〜1 本）**

- 対象: 始める条件 (c) の表の対象。
- やること: 調査と同じ観点で読むだけで調べる — 未使用のコード、同じ本体の重複（とくに `_mapping`・`_sha256`・`_utc_text`。付録 A の STAT-06・OPS-5・OPS-13）、`BLE001`・`S101` の違反の件数（PR 2-2 の注記の数）、ハッシュの補助、スワップの道具が他の道具の非公開名を import している箇所（ARCH-4 の `swap_discrepancy.stages._load_input`）。結果を付録 A の新しい節に足し、第4.4〜4.5節の対象に足す・足さないを書く（第4節の「やること」の条件に当てはまるものだけを足す）。
- やらないこと: スワップのコードを変えない。スワップのデータ（2024 年以降の値を含む）を開かない。
- 完了条件: 足すもの・変えるものが無ければ PR を作らず、PR 1-1 の本文に「スワップ関連の調べ直し: 追加なし（着手時の main の先頭 7 桁）」と書く。あれば本書の改訂（v1.x）の PR を作り、人間の merge で承認を得る。
- 同等性: 文書だけ。

### 4.3 段階 1（守りを足す。`src/` は触らない）

共通の規則:

- 固定値は、その PR を作る時点の main で取る（仮置き 5）。固定値はリポジトリの中の期待値（`tests/golden/` か試験の中の定数）にする。
- 人工データだけで作る（既存の作業場 `tests/fixtures/mt5/workspace.py`・`tests/fixtures/acceptance/t02_workspace.py`・`tests/fixtures/final_validation.py`・`tests/fixtures/evaluation/` を使う。TEST の 4 節）。実データ・ネットワークを使わない。
- コードの指紋に依存する値は差し替えて固定する（仮置き 6）。実行ごとに変わる値（時刻・ホスト名・PID・乱数の連番・一時ディレクトリの絶対パス）は、試験の側で固定するか、比べる対象から外し、**外したものを試験の中に列挙する**。製品コードを変えないと固定できない値があれば、その PR を止めて要決定として報告する（`src/` を変えない）。
- 既存の固定値・既存のテストを書き換えない。
- やらないこと（決定 6）: 補充の検証・MT5 の受入れ・1 分足の集約・採用審査・最終の再計算の**振る舞い**の固定（項目 5）と、ソースを走査するテストの対象を広げること（項目 6 の一部）。

**PR 1-1: 単一の実験の保存物の固定（項目 1）+ 重複した定数が等しいことの固定（項目 6 のうち）**

- 対象: 新しい試験（ファイル名の案 `tests/integration/app/test_artifact_tree_identity.py`。各 PR の仮置き）と期待値。TEST-01・TEST-02 の (A)1。定数の組は ARCH-5・OPS-3・APP-3 の重複（下の表）。
- やること:
  1. `test_mt5_run_identity.py` と同じ作業場・同じ差し替えで `experiment run` を 1 回通し、書かれた**全ファイル**（`experiment_manifest.json`・`experiment_outcome.json`・`report.md`・`manifest.json`・評価の表と `evaluation.json`・判断履歴の表）について、ファイルごとの内容のダイジェストの一覧を期待値と比べる。parquet は列名・型・全行で（既存の `_trace_digest` と同じ考え方）、JSON は正規化して、Markdown はバイト列で比べる。
  2. 重複した定数の組ごとに、値が等しいことを assert する（段階 3 で寄せる前の守り。寄せた後も残す）:

     | 組 | 場所（e71b96c の時点） |
     |---|---|
     | 役割の名前 `ROLE_EXPERIMENT`・`ROLE_STRATEGY`・`ROLE_RESEARCH_POLICY`・`ROLE_CALENDAR`・`ROLE_TIMEFRAMES` | `app/config/experiment_v2.py` と `evaluation/domain/experiment.py:90` |
     | 段の名前 `PHASE_P5_ORDER_INTENT`・`PHASE_POST_FILL_EVALUATION`・`PHASE_RUN_END` | `backtest/engine/phases.py:50` と `strategy/runtime/evaluator.py:231` |
     | `REFILL_AGGREGATION_RULE_VERSION` | `marketdata/application/refill_aggregation.py` と `marketdata/domain/refill_manifest.py` |
     | `_PPF_BOUND` | `evaluation/domain/deflated_sharpe.py` と `normal_distribution.py` |
     | `REPORT_FILE = "report.md"` | `app/final_validation_records.py` と `evaluation/adapters/fs_store.py` |
     | 終了コード `EXIT_OK`・`EXIT_FAILED`・`EXIT_READ_ERROR`・`EXIT_REFUSED` | `app/final_validation.py:196-204` と `app/candidate_fixation.py:163-170`（`cli/main.py` の `_EXIT_*` の 0・1・2 とも） |
     | 台帳のパス `TRIAL_LEDGER`・`REVIEW_LEDGER`・最終検証の台帳・`CANDIDATE_FIXES` | `tools/ops/research_runner/` の `gate.py`・`runner.py`・`bundle.py` と `tools/ops/runner_ci/` の `routine.py`・`ledgers.py` |
     | `ODYSSEY = ("uv","run","--frozen","odyssey-fx")` | `research_runner/gate.py:44` と `adapters.py:723`（別に持つのは意図。等しいことだけを固定する） |
     | `EXIT_NOT_STARTED = 127`・`EXIT_TIMED_OUT = 124` | `research_runner/detached.py:34,36` と `tools/ops/run_experiment.py:73,96` |
     | `PARALLEL`・`SERIAL` | `research_runner/resources.py` と `runs.py` |
     | 子プロセスの環境から外す `CLAUDECODE` | `tools/ops/claude_review.py:277` と `research_runner/probe.py:219-221` |
     | 既定のパスの文字列（`legacy_merged_csv_v1.yaml`・`timeframes_v1.yaml`） | `app/cli/main.py` の中で 2 回ずつ（ARCH-11） |

- やらないこと: `src/` を変えない。既存の `test_mt5_run_identity.py` の固定値を書き換えない。単発のレポートの道具の全文を別に固定しない（仮置き 7）。1 回限りの道具の定数（`MINUTE` など）を固定の対象にしない。
- 完了条件: CI 合格。指紋の差し替えが効いていること（`src/` の 1 ファイルにコメント 1 行を足した作業コピーで新しい試験が通ること。PR 本文に結果を書く。コミットしない。仮置き 6）。外した値の一覧が試験の中にあること。
- 同等性: 層 1（試験の追加だけ）。

**PR 1-2: 探索の実験の保存物と報告の全文の固定（項目 2）**

- 対象: TEST-02 の (A)2。`tests/fixtures/acceptance/t02_workspace.py` の作業場。探索の報告の道具（`evaluation/adapters/search_report.py` 3,132 行。直接の試験は約 300 行）。
- やること: 研究ポリシーの版 3・4・5 の探索、失敗した探索、途中で止めた探索を `experiment run` で通し、`report.md` の全文と、版のディレクトリの全ファイルのダイジェストを期待値と比べる。乱数の連番（`secrets.token_hex`。既存の試験が差し替えている）・作成時刻・ホスト名・PID・`out_base` の絶対パスを固定する。**まず乱数の連番を固定して、試行の台帳の行（前の行のハッシュを持つ鎖）ごと固定できるかを試作で確かめる**。
- やらないこと: `src/` を変えない。固定できない値を製品コードの変更で消さない（止めて要決定）。
- 完了条件: CI 合格。5 つの場面（版 3・4・5・失敗・途中停止）がそれぞれ全文で固定されている。固定できなかった値があれば、その一覧と理由が PR 本文にある。
- 同等性: 層 1。

**PR 1-3: コマンドの表面の固定（項目 3）+ 実行器の止まり理由と状態ファイルの往復（項目 7）**

- 対象: コマンドの入口（`app/cli/main.py` の `build_parser`）。TEST-03、APP-5。実行器（`tools/ops/research_runner/`）の止まり理由の表（`reasons.py` の `REASONS`）と状態ファイル（`state.py`）。OPS-7・OPS-11。
- やること:
  1. `build_parser()` を辿って、葉のコマンドすべて（e71b96c の時点で 20。スワップの PR で増えたものを含め、着手時に数え直す）の引数名・既定値・必須・選択肢・help 文を JSON にして期待値と比べる。各コマンドの `--help` の出力も固定する。
  2. 終了コードの表（`cli/main.py` の `_EXIT_*`、`final_validation.py` と `candidate_fixation.py` の `EXIT_*` の名前と値）を固定する。試験が 0 件の `experiment fix-check` に、終了コードと標準出力を見る最小の試験を 1 件足す。
  3. 実行器のコードに現れる止まり理由の文字列（`"[A-Z_]{5,}"` の形。e71b96c の時点で 124 か所）が、すべて `REASONS` にあることを静的に確かめる試験。名前で参照する試験が無い `WORKER_FAILED` を含める。
  4. 状態ファイルの往復: 人工の状態（古い版の項目を含む）を読み、書き戻したバイト列が同じであること。
- やらないこと: `src/` と実行器を変えない。止まり理由に型（`Literal` など）を足さない（OPS-7 の型の案は今回入れない）。状態のキーに型を付けない（OPS-11）。
- 完了条件: CI 合格。葉のコマンドの数が着手時に数えた数と一致している。
- 同等性: 層 1。

**PR 1-4: 記録の往復の固定（項目 4）+ 移動の検査の道具（項目 8）**

- 対象: 保存役（`evaluation/adapters/fs_store.py`）の読み戻し（約 1,450 行。型ごとの往復の試験が無い。EVAL-01 の D・TEST の (A)5）。最終検証の記録（`app/final_validation_records.py`）と採用審査の記録（`app/adoption_review.py`）。TEST-06。新しい道具（ファイル名の案 `tools/ops/move_check.py`。第5.2節）。
- やること:
  1. 型ごとに「人工の値 → 書く → 読む → 同じ値、かつ再び書いたバイト列が同じ」を試験にし、バイト列のダイジェストも固定する（ファイル名の案 `tests/unit/evaluation/test_fs_store_roundtrip.py`）。
  2. 最終検証の記録と採用審査の記録の JSON を、時刻（`_now`）と乱数の連番を差し替えて全文で固定する（`tests/fixtures/final_validation.py` の作業場）。差し替えは、段階 3 で時刻の補助を寄せた後も効く形にする（仮置き 13）。
  3. 移動の検査の道具とその試験（第5.2節の仕様）。
- やらないこと: `src/` を変えない。採用審査と最終の再計算の**手順の振る舞い**を固定しない（記録の中身だけ。決定 6）。補充の記録を固定しない（仮置き 7）。
- 完了条件: CI 合格。移動の検査の道具を、この PR の前後（`origin/main` と head）に当てて「`src/` の変化なし」と出ること。
- 同等性: 層 1。

### 4.4 段階 2（掃除）

共通の規則:

- 段階 1 の固定値（`tests/golden/` と PR 1-1〜1-4 の試験の期待値）を**書き換えない**。PR の差分にそれらのファイルが入っていたら、その PR は完了しない。
- 試験の収集件数が、merge の前の main より減らない（減るのは削除した試験補助・定数を使う試験が無いときだけで、その場合も試験の関数の数は減らない）。
- 移動の検査（層 2）を `origin/main` と head に当て、出力の「消えた」「名前が変わった」「本体が変わった」の一覧が、PR 本文に挙げた対象と一致すること。
- **PR 2-1 の merge の前に、層 3 の基準の 1 本を走らせ終えていること**（第5.3節）。

**PR 2-1: 未使用の削除と小さな直し**

- 対象と、やること:

  | 種類 | 対象（e71b96c の時点。指摘 ID） | やること |
  |---|---|---|
  | 未使用の削除（製品 5） | `app/sealed_intake.py:868 refusal_detail`、`marketdata/domain/minute_status.py:55 IMPLEMENTED_STATUS_ORDER`（docstring の言及も直す）、`evaluation/domain/adoption_review.py:1177 needed_capabilities`・`:1183 variants_of`、`evaluation/domain/search.py:1568 _V5_SCOPES`（STAT-16・EVAL-07・APP-10） | 削除 |
  | 未使用の削除（道具 2） | `tools/evaluation_checks/grid.py:143 _SIDE_EDGE`、`tools/ops/runner_ci/records.py:67 _STRATEGY_KEYS`（STAT-16） | 削除 |
  | 未使用の削除（テスト 5） | `tests/unit/backtest/test_swap_accrual.py:100 FRIDAY_0900`（スワップの調べ直しで再確認）、`tests/integration/strategy/test_strategy_a_trace.py:81 SIGNAL_CLOSE`、`tests/semantics/strategy/test_confirmation_t02_routes.py:699 _replacing`、`tests/fixtures/final_conversion.py:340 copy_tree`、`tests/fixtures/backtest/harness.py:552 compiled_symbol`（STAT-17） | 削除 |
  | 例外の組を定数に | `evaluation/adapters/fs_store.py:1483・1534・1585・1635` の `except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError)` を、同じ集合の既存の `_READ_ERRORS`（2264 行）に置き換え、`_READ_ERRORS` の定義をファイルの先頭の定数の位置へ移す（EVAL-08） | 置き換え |
  | 同じ名前で意味が違う関数の改名（2 組。仮置き 11） | `_resolved_window`: `strategy/runtime/evaluator.py:541`（受け口の形に包む）と `strategy/compiler/validate.py:1034`（窓を具体値に置き換える）の片方（STR-8）。`_text`: `tools/ops/hypothesis_cards/card.py:258` と `screening.py:134` の片方（OPS-10） | 片方を意味の分かる名前に改名（非公開名なので参照は同じファイルの中だけ。着手時に確かめる） |

- やらないこと: 決定 4 の道具の中の未使用（第7.2節の表の「外す」行）。`has_processed`（D06 §4.4 の契約で、エラー文が呼び出し側に使うよう求めている）と `category_lines`（`__all__` で公開を宣言している）。テストからだけ使われる公開関数（STAT-18。削除するとテストが落ちる）。定数の改名（`EXIT_REFUSED`・`METRIC_SET_VERSION`）。中身の書き換え。
- 完了条件: CI 合格。層 2 の出力が上の表と一致。`ruff check` が `F401`（使われない import）を出さない。
- 同等性: 層 1・層 2。

**PR 2-2: 文書の更新と 2 つの検査規則の有効化（決定 2）**

- 対象と、やること:
  1. `README.md` のディレクトリの節（`tools/` の 5 区分 `ops`・`survey`・`viewer`・`cards`・`evaluation_checks`、`tests/` の `integration`・`acceptance`、`configs/`・`research/`・`checks/`）と設計文書の表（いまは D07 まで。D35 まで）を実態に合わせる（ARCH-8）。
  2. `pyproject.toml` の `[project.scripts]` のコメント（「3 コマンド」の記述）を実態に合わせる。`[project] description` は変えない（パッケージの情報が変わるので、得るものに比べて確かめることが増える）。
  3. D01 §7.1 の構成の木に `tools/` の 5 区分・`checks/`・`.claude/agents/` を足す改訂（D01 §12 の変更手順に従い、版の行を足す。この PR の merge で人間が承認する）。D08 の件数の表は直さない（件数は動き続けるため。必要なら別の PR）。
  4. `pyproject.toml` の `[tool.ruff.lint]` の `select` に `BLE`（`BLE001`）と `S101` を足す（決定 2）。`per-file-ignores` で次を除く（仮置き 10）:
     - `tests/**`: `S101`・`BLE001`（`tests/` の `assert` は 13,286 件。決定 2 の対象は `src/` と `tools/`）。
     - 1 回限りの道具と配備物（決定 4、計画のページ 6 節）: `tools/ops/refill_report.py`（S101 4 件）、`tools/survey/mt5_api_probe.py`（S101 2 件）、`tools/survey/mt5_platform_crosscheck.py`（S101 1 件）、`tools/survey/mt5_single_run_checks.py`（BLE001 1 件）、`tools/survey/mt5_time_survey.py`（S101 3 件）。計 11 件。ファイルの中身は変えない。
  5. 残る違反に、既存の注記と同じ形の注記（`# noqa: S101` / `# noqa: BLE001` と理由）を足す。3e4b293 の時点の読み取りで **`src/` が 9 件**（`marketdata/application/refill_fetch.py:684`、`marketdata/domain/refill_manifest.py:935`、`strategy/compiler/compiled.py:437`、`strategy/compiler/validate.py:578`（BLE001）・`1063`・`1605`・`1608`・`1645`・`1646`）、**`tools/` が 1 件**（`tools/ops/swap_discrepancy/stages.py:500`。スワップの調べ直しの後に確かめる）。合わせて 10 件で、決定 2 の見込み（10〜20 件）の中。注記の追加は文の 1 行の末尾だけで、文そのものは変えない。外部コマンドの注記（S603・S607）23 件は残す（規則は有効にしない）。
- やらないこと: `assert` を例外に置き換えない（`python -O` での振る舞いと例外の型が変わる。STAT-13）。広い例外の捕捉の中身を変えない。`uv.lock` と依存の節を変えない。1 回限りの道具と `mt5_api_probe.py` を 1 字も変えない。
- 完了条件: CI 合格（`ruff check .` が新しい規則の下で合格）。`git diff` で `pyproject.toml` の変更が `[tool.ruff.lint]` とコメントだけであること。層 2 の出力で「本体が変わった」が、注記を足した関数だけで、その差がコメントだけであること。
- 同等性: 層 1・層 2（注記はコメントなので抽象構文木は変わらない。第5.2節の道具はコメントを見ないので「本体が同じ」と出る）。

**PR 2-3: テスト補助の共有**

- 対象（本体が同じものだけ。STAT-08・TEST-09・付録 A の付録 B）: `_promote`（`tests/integration/app/test_experiment_review.py:127` と `test_experiment_review_conversion.py:143`）、`_kill`・`_inject`（`tests/unit/tools/test_research_runner_recovery.py:51,104` と `_disk.py:46`・`_merge.py:70`）、`_not_fetched`（`tests/unit/marketdata/test_refill_{validation,bilateral}.py`）、`_replace`・`_swap`/`_swap_component`（`tests/unit/strategy/test_compiler.py:93,113` と `test_compiler_stage3.py:135,154`）、`_run`（`tests/integration/app/test_search_{v3_path,v5_regimes}.py`）、`_call`（`tests/acceptance/conftest.py:121`・`tests/fixtures/acceptance/t02_workspace.py:125`・`tests/fixtures/mt5/workspace.py:122`）、`_relabel`（`tests/fixtures/final_conversion.py:114` と `tests/fixtures/backtest/conversion.py:117`）、`_price`（12 定義が同じ本体）、`_t`（8 定義のうち同じ本体の 5）。
- やること: 1 つを `tests/fixtures/` の対応するモジュールに置き、各試験はそれを import する（仮置き 8）。試験の関数の本体は変えない。
- やらないこと: 工程ごとに複製された試験（`tests/unit/app/test_step{5,8,10}_*`。過去の記録を守る意図の可能性。計画のページ 6 節）。本体が違う同名の補助（`_run` 23 定義の大半など）。試験ファイルの置き場所の移動。1 回限りの道具の専用のテスト（D35-1 (a) の場合）。
- 完了条件: CI 合格。試験の収集件数が merge の前の main と同じ。各補助の本体が、寄せる前のどれとも同じであること（層 2 を `tests/` に当てる）。
- 同等性: 層 1・層 2。

### 4.5 段階 3（本体が同じ重複だけを 1 か所に）

共通の規則:

- **値・文面・書式・例外の型を変えない**。本体（関数の中身）が同じもの、定数の値と意味が同じものだけを寄せる。少しでも違えば寄せない（そのまま残し、PR 本文に「違うので寄せない」と書く）。
- 寄せる先は同じパッケージの中（仮置き 9）。依存の向きの規則（`lint-imports`）に合わない向きになるなら寄せない。共通部品（`odyssey_fx.common`）に新しい公開の名前を足さない（D02 を変えない）。
- 段階 1 の固定値を書き換えない。試験の収集件数が減らない。
- 層 2: 寄せた後の 1 つの本体が、寄せる前の各複製の本体と同じであること（第5.2節の道具の「同じ本体の統合」の判定）。
- 試験が差し替えている名前（TEST-04・TEST-10 の一覧）に触れるときは、差し替えが効き続ける形にする（仮置き 13）。着手時に `monkeypatch.setattr`・`patch` の対象を `grep` で確かめ、PR 本文に書く。
- 1 回限りの道具の中の重複（`MINUTE`・`_MINUTE_TIMEFRAME` の survey 側、TOOL-3）は寄せない（決定 4）。

**PR 3-1: 定数を 1 か所に**

| 組（PR 1-1 で等しいことを固定した組） | 寄せ方 |
|---|---|
| 役割の名前 `ROLE_*` | `app/config/experiment_v2.py` が `evaluation/domain/experiment.py` の定数を import する（app → evaluation の向きは許されている）（ARCH-5） |
| 段の名前 `PHASE_*` | `backtest/engine/phases.py` と `strategy/runtime/evaluator.py` の片方からもう片方へ。向きは `lint-imports` が通る側だけ。どちらの向きも通らなければ寄せない（ARCH-5 は「D01 §4 の下位で定義して上位が再公開」に近い可能性を【推定】としている） |
| `REFILL_AGGREGATION_RULE_VERSION` | `marketdata/application/refill_aggregation.py` が `marketdata/domain/refill_manifest.py` の定数を import する（application → domain） |
| `_PPF_BOUND` | `evaluation/domain/` の中で片方を正とし、もう片方が import する |
| `REPORT_FILE` | `app/final_validation_records.py` が `evaluation/adapters/fs_store.py` の定数を import する（app → evaluation.adapters は許されている。F1b） |
| 終了コード（仮置き 12） | `final_validation.py` と `candidate_fixation.py` に共通の `EXIT_OK`・`EXIT_FAILED`・`EXIT_READ_ERROR`・`EXIT_REFUSED` を `app` の中の 1 か所に置き、両方が同じ名前で import する（既存の `final.EXIT_*` の参照はそのまま効く）。`cli/main.py` の `_EXIT_*` の表と、意味が違う番号（8 など）は動かさない。道具の `EXIT_NOT_STARTED`・`EXIT_TIMED_OUT` は `research_runner/detached.py` を正とし、`run_experiment.py` は等しいことを試験で固定したまま残すか、既存の import の向きがあるときだけ寄せる（着手時に確かめる） |
| 台帳のパス | `tools/ops/research_runner/` の中の 1 か所（既存の `bundle.py` か新しい小さなモジュール）に集め、`gate.py`・`runner.py` が import する。`runner_ci/` は検査する側として独立に持つ（07 の 3 節の意図）ので寄せず、PR 1-1 の等しいことの試験で守る |
| `PARALLEL`・`SERIAL` | `research_runner/` の中で片方を正にする |
| `CLAUDECODE` の除去 | `tools/ops/claude_review.py` と `research_runner/probe.py` の 1 行を、どちらかの既存のモジュールの定数にする（OPS-9。import の向きが既にある側だけ。無ければ寄せない） |
| 既定のパスの文字列 | `app/cli/main.py` の中で 2 回ずつ書かれた 2 つを、同じファイルの中の定数 2 つにする（ARCH-11。`--help` の既定値の表示は PR 1-3 の固定値で同じことを確かめる） |
| `ODYSSEY` | 寄せない（gate の確かめが「実行器と同じ」ことを示すために別に持つ意図。07 の 3 節。等しいことだけ PR 1-1 で固定） |

- やらないこと: 値を変えない。`METRIC_SET_VERSION`（2 と 4。別の意味）を寄せない・改名しない。1 回限りの道具の定数。`regression_digest.py` の `_EVALUATION_DIRECTORY`（仮置き 14）。設定ファイルと既定値の二重（APP-17）。
- 完了条件: CI 合格。PR 1-1 の等しいことの試験が書き換えなしで合格。
- 同等性: 層 1・層 2。

**PR 3-2: 現在時刻・乱数 ID・ハッシュの補助を 1 か所に**

| 対象（e71b96c の時点。指摘 ID） | 寄せ方 |
|---|---|
| 現在時刻 `_now()`（本体 `UtcTime(datetime.now(UTC))`）: `app/quality_check.py:53`・`final_validation.py:735`・`candidate_fixation.py:263`・`violation_judgment.py:138`（APP-8・STAT-05） | `app` の中の 1 か所（小さな非公開のモジュール）に置き、各モジュールは `_now` の名前で import する（仮置き 13）。`composition.py:320 now_utc()` は公開の名前で、試験が差し替える可能性があるので動かさない（同じ本体なら新しい置き場を呼ぶ形にしてよいかは着手時の grep で決め、PR の仮置きにする） |
| 乱数 ID `_new_id()`（`secrets.token_hex(16)`）: `app/quality_check.py:57`・`final_validation.py:739`・`violation_judgment.py:142`（APP-8） | 上と同じ置き場・同じ規則 |
| バイト列のハッシュ `_sha(bytes)`: `app/candidate_fixation.py:267` ほか、本体が同じもの（STAT-04・APP-8） | `app` の中の同じ置き場。**ファイルが無いときの振る舞いが違う版（空文字・例外・`None`）は寄せない**（`final_validation.py:340 _sha256(path)` と `mt5.py:95` は本体を比べてから決める） |
| 道具のバイト列のハッシュ: `research_runner/runner.py:328`・`workers.py:209`・`bundle.py:615` の `_sha` と `runner_ci/model.py:179 sha256_hex`（OPS-5） | `research_runner` の 3 つを、既に import の向きがある `runner_ci.model.sha256_hex` を呼ぶ形にする（仮置き 9）。ファイルを読む版（`run_experiment.py:242`、`disk.py:224`）は寄せない |

- やらないこと: 書式の違う時刻の補助（`_utc`・`_iso`・`_epoch`。STAT-05 で本体 6 種）。逐次 `update` するハッシュ（`partition_digest` など。MKT-7）。`hashlib.sha256(x).hexdigest()` の直書きの置き換え（関数の重複ではない）。1 回限りの道具の中のもの（`audit_usdjpy_history.py:93`、survey）。スワップの道具の中のもの（調べ直しの結果による）。共通部品に置くこと（仮置き 9）。
- 完了条件: CI 合格。PR 1-4 の記録の固定値（時刻と乱数を差し替えたもの）が書き換えなしで合格（差し替えが効き続けている証拠）。
- 同等性: 層 1・層 2。

**PR 3-3: 読み戻しの検査補助・表の部品・台帳のロックと追記の補助を 1 か所に（決定 3）**

| 対象（e71b96c の時点。指摘 ID） | 寄せ方 |
|---|---|
| 読み戻しの検査補助 4 つ: `_keys`・`_int_of`・`_str_of`・`_list_of`（`evaluation/adapters/fs_store.py:2634〜2681`）と `review_store.py:148〜185` の `_keys`・`_int`・`_str`・`_list`（EVAL-04） | `evaluation/adapters/` の中の 1 つの小さなモジュールに置き、両方が使う。**エラーの文面が同じものだけ**。`_of`（緩い読み）と `_c`（厳しい読み）の対は触らない（計画のページ 6 節） |
| 市場データの読み戻しの検査補助: `marketdata/domain/refill.py:134-197` と `refill_manifest.py:165-224` の `_mapping`・`_sequence`（文面が同じ組だけ。MKT-3・STAT-06） | `marketdata/domain/` の中の 1 か所。文面が違う組（`time_label_correction.py`・`quality_access_log.py`・`mt5_csv_source.py`）は寄せない |
| 表の部品 `_code`・`_cell`: `evaluation/adapters/report.py:306・310` と `search_report.py:271・275`（EVAL-09） | `evaluation/adapters/` の中の 1 か所。`_table`（見出しの扱いが違う）と小数の表示（`_ratio_text` と `_fixed`）は寄せない |
| 台帳のロックと追記（決定 3）: `_lock_text`（`marketdata/adapters/quality_access_log_store.py:107`、`evaluation/adapters/review_store.py:384`、`fs_store.py:4567`）、`_append_bytes`（`quality_access_log_store.py:141`、`fs_store.py:4582`）（STAT-03・MKT-6・EVAL-05） | 評価: `evaluation/adapters/` の中に 1 つ置き、`fs_store.py` と `review_store.py` が使う。市場データ: `marketdata/adapters/` の中に 1 つ置き、`quality_access_log_store.py` が使う。`refill_store.py` の `_lock_content`・`_fsync_directory` は、本体とロックの書式が同じときだけ同じものを使う（違えば寄せない。着手時に比べて PR 本文に書く）。決定 3 の選択肢の説明「重複は 3〜4 組から 2 組に減る」のとおり、市場データと評価の間の重複は残る |
| 評価の検査の道具の `_is_within`: `tools/evaluation_checks/output_guard.py` と `reference.py`（TOOL-12） | `tools/evaluation_checks/` の中の 1 か所（本体が同じときだけ） |

- やらないこと: ハッシュの鎖を持つ 2 つの台帳（試行と審査）の行の符号化 `ledger_line_bytes`・`review_line_bytes` と 1 行の検査 `_raw_line`、読み込みの検査の順序（EVAL-05、計画のページ 6 節）。受入れの組み立ての共通化（MKT-4）。日次の資産の組み立て（EVAL-03）。原子的な書き込みの補助（STAT-07・OPS-4）。HTML のエスケープ `_esc` と時間足の名前 `timeframe_name`（TOOL-4。画面の全文の固定値が無い）。
- 完了条件: CI 合格。台帳の読み書きの試験（`tests/semantics/evaluation/test_trial_ledger_semantics.py`・`tests/unit/evaluation/test_review_store.py`・`tests/unit/marketdata/test_quality_access_log.py`・`tests/unit/evaluation/test_write_once.py`）と、PR 1-2・1-4 の固定値が書き換えなしで合格。
- 同等性: 層 1・層 2。

**PR 3-4（0〜1 本）**: 3-1〜3-3 のどれかの差分が大きくなったとき（目安: 道具の側の項目が 5 ファイルを超えるとき）に、道具の側（`tools/`）の項目を分けて出す。中身と規則は元の PR のまま。

**段階 3 の完了**: PR 3-3（3-4 があれば 3-4）の merge の後、層 3 の後の 1 本を走らせる（第5.3節）。

---

## 5. 同等性の確かめ方（3 つの層）

### 5.1 層 1: 自動のテスト（すべての PR）

- 既存の試験（e71b96c の時点で 6,371 件。`pytest --collect-only` の数）と、段階 1 で足す固定値の試験を CI で走らせる。
- コードの指紋を固定値に差し替えた上で、保存物の全ファイルを、段階 1 の PR が main で取った期待値と比べる（PR 1-1・1-2・1-4）。
- 試験の収集件数が、merge の前の main より減っていないことを PR 本文に書く（`uv run pytest --collect-only -q` の最後の行）。
- 段階 1 の期待値のファイルが段階 2・3 の PR の差分に入っていないこと（`git diff --stat origin/main -- tests/golden <段階 1 の試験のファイル>` が空）。

### 5.2 層 2: 移動の検査（「移すだけ」「寄せるだけ」の PR。段階 2・3）

道具（PR 1-4 で足す。ファイル名の案 `tools/ops/move_check.py`。仕様は【案】で、細部は PR 1-4 の仮置き）:

- 入力: 2 つの git の版（`--before <rev>` `--after <rev>`）と対象のディレクトリ（既定 `src tools`。`tests` も指定できる）。作業ツリーを変えずに `git show` で読む。
- 単位: モジュールの直下の関数・クラス・クラスのメソッド・モジュールの直下の代入（定数）。名前は「モジュール名 + 修飾名」。
- 比べ方: 各単位の抽象構文木（`ast.dump`。位置の情報を含めない）を比べる。docstring は比べる対象から外し、違えば別に「説明文だけ違う」と出す。コメントは抽象構文木に無いので比べない。
- 出力（標準出力。成績の値は扱わない）: 単位ごとに「変化なし」「移動（同じ本体が別の場所にある）」「同じ本体の統合（前の複数の単位の本体が、後の 1 つの単位と同じ）」「名前の変更（同じ本体で名前だけ違う。候補として出す）」「消えた」「足された」「本体が変わった」のどれか。最後に種類ごとの件数。
- 終了コード: 0 = 「本体が変わった」が 0 件、1 = 1 件以上、2 = 入力の誤り。
- 使い方: 段階 2・3 の各 PR で `uv run python -m tools.ops.move_check --before origin/main --after HEAD` を走らせ、出力の要約（種類ごとの件数と、「本体が変わった」「消えた」「足された」「名前の変更」の行）を PR 本文に貼る。**その一覧が PR 本文に挙げた対象と一致すること**が層 2 の合格。import 文の書き換え（モジュールの直下の `import`）は単位に入れない（呼び出し側の import だけが変わるのが寄せる PR の普通の形）。
- 限界: 寄せた先の関数が、呼び出し側から同じ名前で解決されることまでは見ない（それは層 1 の試験が見る）。

### 5.3 層 3: 実データの前後比較（決定 5。計 2 本。実行のたびに人間の go）

| 項目 | 内容 | 根拠 |
|---|---|---|
| 本数と時期 | **基準の 1 本**: 段階 1 の PR がすべて merge された後、PR 2-1 を merge する前（製品コードを変える前）の main で。**後の 1 本**: 段階 3 の最後の PR が merge された後の main で | 決定 5 |
| 使う実験 | `configs/experiments/strategy_a_usdjpy_mt5_standard.yaml`（順 3 の検証戦略 A・標準の組。研究ポリシー第 1 版の単一の実行。探索ではない）。基準と後で**同じファイルを変えずに**使う | 前例と同じ（PR #137 の本文、D17 の仮置き 8。仮置き 15） |
| 走らせる者・時期 | 実装の作業役が、**司令塔を通して人間の go を得てから**走らせる。go の問いには、走らせる main の先頭 7 桁、所要の見込み（1 本 約 25〜32 分。D17 の 約 25 分、PR #137 の実績 約 32 分）、`df -H` の空き、実行器が run を走らせているかを添える。実行器が run を走らせている間は走らせない（同じ機械の CPU とディスクを分け合うため。仮置き 15） | 決定 5、前例 |
| 置き場 | `--out` でリポジトリの外の、**再起動で消えない**置き場（例: `~/odyssey_d35_regression/before/` と `.../after/`）。`runs/`・`research/` の下には置かない（実行器のディスクの片付けの対象と混ざらない・版管理の台帳に触れない）。基準の成果物は後の 1 本との比較が終わるまで消さない。比較の後に消すかは人間に問う | 前例（成果物は版管理の外。PR #137 の仮置き 20）、`experiment run --out` |
| 走らせ方 | `uv run odyssey-fx experiment run --experiment configs/experiments/strategy_a_usdjpy_mt5_standard.yaml --snapshots <main の作業ツリーの data/snapshots/> --out <置き場>`。基準は段階 1 の後の main の作業ツリー（別の作業木）で、後は段階 3 の後の main の作業ツリーで | `app/cli/main.py` の `experiment run` |
| 比べ方 | `uv run python -m tools.ops.regression_digest --before <基準の run の runs/<run_id>/> --after <後の run の runs/<run_id>/>`。評価の 5 表と判断履歴の表を、識別子の列を除いて比べ、**一致・不一致・失敗だけ**を出す（成績の値・価格は出さない）。終了コード 0 が合格 | D06 §19.15、`tools/ops/regression_digest.py` |
| 試行の台帳への影響 | 単一の実行の実験は、探索の試行の台帳（`research/` の下）を書かない見込み【推定】（組み立て役で試行の台帳を読む・採番するのは探索の経路）。**基準の 1 本の go を問う前に、`experiment run` の単一の実行の経路が試行の台帳・審査の台帳・最終検証の台帳のどれにも書かないことを、コードを読んで確かめ**、問いの文に書く。書くと分かったら走らせずに要決定として報告する | 仮置き 15 |
| 実データの読み方 | 研究期間（2017〜2023）の承認済みの snapshot だけを読む（設定の snapshot の区間）。2024 年以降のデータを要求・閲覧しない。作業役は成果物の中身（成績の値）を開かない | ADR-0037 第7項、前例 |
| 記録 | 基準の 1 本: run が完走したこと・終了コード・run の識別子の先頭 7 桁・走らせた main の先頭 7 桁を、PR 2-1 の本文に書く。後の 1 本: 回帰確認用のダイジェストの 2 つの値の先頭 12 桁と判定を、段階 3 の最後の PR の本文に（merge の後なら、その PR へのコメントとして）書く | 前例（値は PR 本文に書く。D17 の仮置き 19） |
| 不一致・失敗のとき | 段階 4 以降へ進まず、人間に報告して止まる。原因の PR を探すときは、段階 2・3 の各 PR の merge の版で同じ実験を走らせる（そのたびに人間の go が要る。決定 5 の選択肢 B を選ばなかったことの帰結として、探す範囲は段階 2〜3 の全体） | 決定 5 |
| 基準の 1 本が完走しないとき | スワップの作業の後の main で、研究ポリシー第 1 版の単一の実行が止まる場合がありうる【推定】（設定が古い版を指すため）。止まったら段階 2 へ進まず、別の実験を選ぶかを人間に問う（代わりの候補は同じ順 3 の `strategy_b_usdjpy_mt5_standard.yaml`） | 仮置き 15 |

---

## 6. 触らないもの（計画のページ 6 節）と理由

| まとまり | 触らないもの | 理由 |
|---|---|---|
| 数値が変わりうる | 費用の差し引き順、口座の集計の足し算の順、丸めの文脈、並べ替えの前提（BT-2）／分散の計算が 2 つあることの統合（丸めの文脈が違う。EVAL-06）／指標の組み立ての長い関数（指標の並び順が結果のハッシュに入る。EVAL-10）／主ループと戦略の実行の本体（BT-1・BT-4・STR-1） | 計算結果が変わりうる。`Decimal` の文脈と順序に依存する |
| 保存されるファイルのバイト列が変わりうる | JSON の項目の並び順（並び順がそのまま保存物になる）／読み戻しのときの再エンコードの一致検査（EVAL-12）／ハッシュの鎖を持つ 2 種類の台帳（試行と審査）の符号化（EVAL-05）／厳しい読み方と緩い読み方の関数の対（`_of` と `_c`。EVAL-04） | 1 バイト変わると既存の保存物が読めなくなる・識別子が変わる |
| 設計書で決められた並存 | 研究の方針の版 1〜5（APP-12）、評価基準の版 4 と 5、実験設定の書式 1 と 2（APP-9）／旧い run や旧い補充計画を読む経路／部品の版 1 と 2／実装が 1 つしか無い境界の型（依存の向きを守るため）／カードの道具が 2 つのパッケージに分かれていること（D30・D31 の決定。TOOL-6） | 過去の記録を読み戻すため・設計の決定 |
| 外部仕様 | エラーと報告の文面、文面の言語（STAT-25）／コマンドの引数名、終了コードの値、標準出力の文面（APP-5・STAT-20・TOOL-10）／研究の画面の見た目（CSS。TOOL-4・TOOL-8）／`configs/` と設計書の下の設定ファイルの場所（APP-14・TEST-14）／Windows へ 1 ファイルで配備する調査スクリプト `mt5_api_probe.py`（割る・1 字でも変えると配備物のハッシュが変わる。TOOL-2） | 利用者・実行器・運用手順が読む |
| 利益が小さい | テストの中の型検査の除外 393 件（わざと不正な型を渡すテストが中心。STAT-10・TEST-12）／テストファイルの置き場所の移動（TEST-11）／工程ごとに複製されたテスト（過去の記録を守る意図の可能性。STAT-09）／コマンドの入口の関数内 import（テストが固定している意図された形。APP-15）／理由つきの広い例外の捕捉 18 件（STAT-11・APP-16） | 直す利益より、壊す危険と確かめる手間が大きい |
| 1 回限りの道具 | 第7.1節の一覧 | 決定 4 |

---

## 7. 決定 4 の対象と、未使用の削除の件数

### 7.1 1 回限りの道具の一覧（調査 07 の OPS-8 と 08 の TOOL-1 から）

| 道具 | 区分（調査） | 決定 4 の「1 回限りの道具」か |
|---|---|---|
| `tools/survey/mt5_time_survey.py` | 1 回限り（時刻の規則の調査の根拠の再現） | 当たる |
| `tools/survey/full_period_final.py` | 1 回限り（最終集計） | 当たる |
| `tools/survey/mt5_platform_crosscheck.py` | 1 回限り | 当たる |
| `tools/survey/mt5_single_run_checks.py` | 1 回限り（D17 の再実行の手順に残る可能性。手を入れない結論は同じ） | 当たる |
| `tools/survey/mt5_full_fetch_estimate.py` | 1 回限り（全期間の取得は完了済み） | 当たる |
| `tools/survey/oanda_csv_series_check.py` | 1 回限り | 当たる |
| `tools/ops/audit_usdjpy_history.py` | 1 回限り（監査の記録の再現） | 当たる |
| `tools/ops/refill_report.py` | 1 回限り（補充の報告） | 当たる |
| `tools/survey/mt5_gap_aggregate.py` | 1 回限りの道具の部品（上の 4 本が import） | **境界**（要決定 D35-1。(a) なら当たる） |
| `tools/survey/full_period_feasibility.py` | 1 回限りの道具の部品（上の 3 本が import） | **境界**（同上） |
| `tools/ops/research_history_gaps.py` | 補充の報告の道具の部品（`refill_report`・`audit_usdjpy_history` が import） | **境界**（同上。決定 4 の問いの「2〜3 本」の 3 本目に当たるかが読み切れない） |
| 上の道具の専用のテスト（`tests/unit/test_full_period_final.py` など） | — | **境界**（同上） |
| `tools/survey/mt5_api_probe.py` | 一部は現役（封印の定期取得 `sealedfetch`）、一部は役目を終えた | どちらでも触らない（配備物のハッシュ。計画のページ 6 節） |
| `tools/ops/regression_digest.py` | 調査は 1 回限りの候補としたが、層 3 で使う | 当たらない（現役。本計画の間は手を入れない。仮置き 14） |
| `tools/survey/conversion_staleness_scan.py` | 現役の可能性が最も高い（スワップの作業の根拠） | 当たらない（スワップの調べ直しで再確認） |
| `tools/survey/sealed_fetch_plan.py` | 現役（封印の定期取得） | 当たらない |
| `tools/ops/run_experiment.py`・`claude_review.py`・`codex_review_poll.py`、`research_runner/`・`hypothesis_cards/`・`runner_ci/` | 現役 | 当たらない |
| `docs/data/step7_mechanism_check/` の `.py` 2 本 | 1 回限り（`tools/` の外。開かない約束の場所） | 決定 4 の文の外。どちらにせよ手を入れない |

### 7.2 未使用の削除の件数

計画のページの「確実な未使用 24 件（製品 5、道具 6、テスト 13）」を、3e4b293 の時点で名前ごとに `grep -rnw`（`src` `tools` `tests` の `.py`、`configs` `pyproject.toml` `docs/design` `docs/decisions`）で確かめ直した【事実】。

| 名前（場所） | 区分 | 扱い | 理由 |
|---|---|---|---|
| `refusal_detail`・`IMPLEMENTED_STATUS_ORDER`・`needed_capabilities`・`variants_of`・`_V5_SCOPES` | 製品 5 | **削除**（PR 2-1） | 定義の外の参照 0（`IMPLEMENTED_STATUS_ORDER` は同じファイルの docstring の言及だけ） |
| `_SIDE_EDGE`（`tools/evaluation_checks/grid.py`）・`_STRATEGY_KEYS`（`tools/ops/runner_ci/records.py`） | 道具 2 | **削除** | 参照 0。現役の道具 |
| `RESULT_LABELS`（`tools/ops/refill_report.py`）・`CSV_PAIRS`（`tools/survey/oanda_csv_series_check.py`） | 道具 2 | **外す**（決定 4） | 1 回限りの道具 |
| `TIME_SURVEY_BASE_REQUESTS`（`tools/survey/mt5_api_probe.py`） | 道具 1 | **外す**（決定 4、配備物のハッシュ） | 触らない |
| `STRATEGY_TIMEFRAMES`（`tools/survey/mt5_gap_aggregate.py`） | 道具 1 | **外す**（D35-1 (a)。(b) なら削除） | 1 回限りの道具の部品 |
| `_at_root`（`tests/unit/test_full_period_final.py`） | テスト 1 | **外す**（D35-1 (a)。(b) なら削除） | 1 回限りの道具の専用のテスト |
| `FRIDAY_0900`・`SIGNAL_CLOSE`・`_replacing`・`copy_tree`・`compiled_symbol` | テスト 5 | **削除**（`FRIDAY_0900` はスワップのテストの中なので、スワップの調べ直しで再確認） | 参照 0 |
| `_isolated_git`（4 ファイル） | テスト 4 | **未使用ではない** | 4 つとも `@pytest.fixture(autouse=True)` で、pytest が名前を呼ばずに使う（調査の名前の突き合わせの誤り） |
| （残り 3 件） | テスト 3 | **確かめられない** | 調査の報告の本文は「テスト 13」だが、付録の列挙は 10 件で、残り 3 件の名前が報告に無い（STAT-17。生データは消える場所にあり、名前の一覧として残っていない） |

- **決定 4 で削除から外した件数: 5 件**（`RESULT_LABELS`・`CSV_PAIRS`・`TIME_SURVEY_BASE_REQUESTS`・`STRATEGY_TIMEFRAMES`・`_at_root`。D35-1 が (b) なら 3 件）。
- **残った削除: 12 件**（製品 5・道具 2・テスト 5。D35-1 が (b) なら 14 件）。
- 24 件の内訳: 削除 12 + 決定 4 で外す 5 + 未使用ではなかった 4 + 確かめられない 3 = 24。
- 調査の後に見つかった候補（`category_lines`。`__all__` で公開を宣言、呼び出し 0）は、24 件の外で、公開の宣言なので削除しない（APP-10 と STAT の付録 A で分類が割れていた。`has_processed` は D06 §4.4 の契約なので削除しない）。

### 7.3 調査で「要確認」とした指摘の閉じ方（仮置き 16）

| 指摘 ID | 論点 | 本書の扱い | 理由 |
|---|---|---|---|
| ARCH-4 | (i) survey の非公開名の横断 import、(ii) スワップの `_load_input`、(iii) カードと画面の相互 import | (i) 決定 4 で入れない、(ii) スワップの調べ直し（PR 0-2）で扱う、(iii) 入れない | (iii) は移動で、段階 0〜3 の項目に無い（TOOL-5 も同じ） |
| ARCH-6・APP-3 | 同じ名前で値が違う定数の改名 | 入れない | 仮置き 11 |
| ARCH-7・APP-15 | `app/mt5.py` の標準ライブラリの関数内 import 1 件 | 入れない | 計画のページの段階 2 の項目に無い |
| ARCH-8 | D01 の図の改訂 | PR 2-2 に入れる（D01 §12 の手順） | 計画のページ 3 節「README と設計書の構成図（D01）が古い → 文書を実態に合わせる（段階 2）」 |
| ARCH-11・APP-17 | 既定のパスの定数化 | ARCH-11（`cli/main.py` の中の 2 つ）だけ PR 3-1 に入れる。APP-17（設定ファイルとコードの二重の既定値）は入れない | 計画のページ 10 番の観点「既定のパスの文字列」の重複。APP-17 は値の出どころを変える |
| STAT-09 | 工程ごとに複製されたテスト | 触らない | 計画のページ 6 節 |
| STAT-16・STAT-17・付録 A | 未使用の件数と分類 | 第7.2節 | — |
| EVAL-03 | 日次の資産の組み立ての複製 | 入れない | 数値を作る処理。守りの固定値が無い |
| EVAL-06 | `_median` を `median_of` に畳む | 入れない | 計画のページの段階 2 の項目に無い |
| MKT-4 | 受入れの組み立ての 6 行の共有 | 入れない | 受入れの直接の試験が薄く（MKT-12）、守りは決定 6 で足さない |
| MKT-6 | `refill_store` のロックの書式が同じか | PR 3-3 の着手時に比べる | 同じときだけ寄せる |
| MKT-7・STAT-04 | ハッシュの補助の置き場（共通部品か） | パッケージの中（仮置き 9） | D02 §2 を変えない |
| BT-5 | `has_processed` の削除 | 削除しない | D06 §4.4 の契約（エラー文が呼び出し側に使うよう求めている） |
| STR-4 | 部品の入力の組み立ての重複 | 入れない | 部品のファイルを変えると、契約の指紋を固定値で見る試験（`test_component_descriptions.py`）に触れうる |
| OPS-2 (a) | `queue.py` の git の失敗の扱いをそろえる | 入れない | 失敗の文面が変わる（外部仕様） |
| OPS-4・STAT-07 | 原子的な書き込みの補助 | 入れない | 計画のページの段階 3 の項目に無い。一時ファイルの名前・`fsync` の有無が違い、本体が同じではない |
| OPS-8 | `regression_digest` の扱い | 現役として手を入れない | 仮置き 14 |
| OPS-9 | `CLAUDECODE` の除去 | PR 3-1 に入れる（import の向きが既にあるときだけ） | 同じ本体の 1 行 |
| OPS-10 | `_text` の改名 | PR 2-1 に入れる | 仮置き 11 |
| OPS-13 | スワップの道具の注記・ハッシュの補助 | スワップの調べ直し（PR 0-2） | — |
| TOOL-3 | survey の補助の重複 | 入れない | 決定 4（D35-1 (b) なら部品 2 本の間だけ候補） |
| TOOL-4・TOOL-9 | `_esc`・`timeframe_name` の統合と、画面の全文の固定値 | 入れない | 画面の全文の固定値が段階 1 に無く、出力が同じことを確かめられない |
| TOOL-11 | `GAP_REQUESTS`（`mt5_api_probe.py:750`。テストが 1 回参照） | 触らない | 配備物のハッシュ。未使用でもない |
| TEST-02 | 単発のレポートの全文 | PR 1-1 の `report.md` に含める | 仮置き 7 |
| TEST-06 | 補充の記録の固定 | 入れない | 仮置き 7 |

---

## 8. 見積り【推定】

- PR の本数: 11〜13 本（第4.1節）。
- 実装の作業役の時間: 1 本あたり 1〜3 時間（レビューの往復を含む）。段階 1 の PR 1-2（探索の全文の固定）は試作の結果で 3 時間を超えうる。同時に 2 本まで進めて、暦で約 1 週間（始める条件がそろってから）。
- 人間の時間: merge の判断が 1 本あたり約 5 分（合計 約 1 時間）、仮置きの決定（各 PR）、層 3 の go 2 回。
- 機械の時間: 層 3 の 2 本で 約 50〜65 分（1 本 約 25〜32 分）。各 PR の CI（全テスト）。
- これらは件数からの概算で、実績からの計算ではない（計画のページ 4 節と同じ）。

---

## 9. 他の文書への改訂依頼

| 文書 | 改訂 | いつ・誰が |
|---|---|---|
| D01 §7.1（構成の木） | `tools/` の 5 区分・`checks/`・`.claude/agents/` を足す（ARCH-8） | PR 2-2 で実装の作業役。merge で人間が承認 |
| `README.md` | ディレクトリの節・設計文書の表・テストの層（ARCH-8） | PR 2-2 |
| 本書（D35） | スワップ関連の調べ直しの結果（PR 0-2）、層 3 の結果の要約、仮置きの決定 | PR 0-2、各 PR の merge 前の仮置きの決定（方針文書 §6） |

---

## 10. 版の記録

| 版 | 日付 | 内容 |
|---|---|---|
| v0.1 案 | 2026-12-03 | 設計役（実装の作業役）が起草。計画のページと人間の決定 1〜6（第0.4節）を写し、段階 0〜3 の PR 11〜13 本、同等性の 3 つの層、触らないもの、始める条件、決定 4 の対象と未使用の削除の件数を書いた。要決定 1 件（D35-1）・仮置き 16 件。付録 A に調査の報告 9 本の指摘を写した |
