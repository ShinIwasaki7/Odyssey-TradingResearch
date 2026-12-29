# 用語辞書

人間と Claude が、同じ言葉を同じ意味で使うための辞書。`CLAUDE.md` の「人間向け説明の用語ルール」が、この文書を用語の正本として指す。

## 使い方

- **読むとき**: 設計文書・PR 本文・確認ページを書く前。
- **書く量**: 定義は 1〜2 文。計算方法などの詳しい定義は設計文書が正本で、ここには写さず、場所だけを書く。
- **書いてよい人**: 人間が承認した変更だけが入る（PR の merge が承認）。Claude は候補を出すだけで、自分で作った呼び名を正式な用語として登録しない。
- **追加の経路**: 人間が `/explain-again` と入力する → Claude が記録の候補を出す → 人間が承認する → Auto Memory に保存する（次のセッションからすぐ効く）→ 次に文書を変える PR で、この辞書へ移す。
- **対象**: 新しく書く文。既存の設計文書（`docs/design/`）と決定記録（`docs/decisions/`）は書き換えない（人間の決定 2026-12-29）。古い文書を読むときは、第1節の「使わない呼び名」と第2節の「旧:」を、新しい用語に読み替える。

## 1. 言い換えずに使う一般の用語

| 使う | 使わない呼び名 | 補足 |
|---|---|---|
| worktree | 作業木 | git の worktree |
| ブランチ | 枝 | |
| サブエージェント | 作業役 | 司令塔が、別のコンテキストで作業を任せる Claude |
| エージェント | 作業役 | Voyager Research Engine などが、別のプロセスとして起動する Claude（`.claude/agents/` の定義を使う） |
| ツール | 道具 | `tools/` 配下のコマンドなど。CI の出力の「道具だけの PR」は、プログラムが出す文字列なので、そのまま引用する |
| 実行する | 走らせる | |
| 保存先 | 置き場 | フォルダを指すときは「保存先のフォルダ」 |
| 記録、記録する、キャッシュ、ログ | 控え、控える | 人間の返信の原文などを保存したものは「記録」、書き留めることは「記録する」、計算の結果を使い回すために保存したものは「キャッシュ」、作業の経過を書いたものは「ログ」 |
| ハッシュ値 | 照合値 | ファイルの中身から計算する値 |
| テスト | 試験 | |
| エントリーポイント | 起動口 | |
| ルートディレクトリ | 根 | 例: worktree のルートディレクトリ |
| 検証、検査 | 確かめ（名詞） | 動詞の「確かめる」は使ってよい。「merge の前の確かめ」は手順の名前（第2節）。「確認」には置き換えない（方針文書は、人間に質問する「確認」と、機械が調べる「確かめ」を使い分けているため） |
| トレードの用語、統計の用語 | 日常語への言い換え | 例: 「水準の突破」ではなくブレイクアウト、「水準での損切り」ではなくストップロス |

## 2. このプロジェクト固有の用語

各行の末尾が、詳しい定義の正本。「方針文書」は `docs/pr_review_policy.md`。「旧:」は、2026-12-29 に人間が名前を決め直す前の呼び名で、新しく書く文では使わない。「Claude が書いた」の印がある行は、その文が既存の文書に無く、使われ方から Claude が書いたもの。人間が文を確認するまで、正式な定義として扱わない。

**仮置き**: 設計文書に無い振る舞いを、実装が決めた箇所。PR 本文に番号付きで並べる。PR 本文の `仮置きの一覧:` の行は、ツールが読む文字列。正本: 方針文書 §6。

**個別に問う項目**: 仮置きのうち、必ず質問する 6 つの条件のどれかに当たり、人間に 1 件ずつ質問するもの。正本: 方針文書 §6.1。

**仮決定**: 仮置きのうち、6 つの条件に当たらず、Claude が仮に決めて PR 本文の一覧に残すもの。merge の承認で確定する。正本: 方針文書 §6。

**範囲表**: PR 本文の「レビュー対象範囲」の表。正本: 方針文書 §3.1。

**確認ページ**: 人間に質問するための、決まった形式のページ（本人だけが見える Artifact）。正本: Skill `decision-page`、設計文書 D51。

**司令塔**: 人間と会話しているセッションの Claude（オーケストレーター）。正本: Skill `model-routing` 第1節。

**実装担当、調査担当、定型作業担当、評価担当**（旧: 実装役、調査・整理役、機械作業役、評価役）: 司令塔が作業を任せる先の、役割の名前。実装担当は、PR の実装とレビューへの対応を進める（方針文書が「作業役」と呼んでいた役割も、実装担当に統一した）。評価担当は、確認ページの推奨を、書いた Claude とは別に評価する。正本: Skill `model-routing` 第1節、方針文書 §4。

**Voyager Research Engine**（旧: 実行器）: 研究の一巡を自動で進めるプログラムの全体。コードの場所は `tools/ops/research_runner`。ブランチ名の `runner/` と、PR の題の `[runner]` も、このプログラムを指す。画面でも同じ名前で書く（2026-12-14 に決めた画面の言葉「研究の実行基盤」を、2026-12-29 に置き換えた）。正本: 設計文書 D25。

**Research Runner**: バックテストを実行している計算資源（コンピュータリソース）。Voyager Research Engine とは別のもの。コードの場所の名前 `research_runner` は Voyager Research Engine を指し、Research Runner を指さない。

**発想役、分析役、確かめ役、図の書き手**: Voyager Research Engine が別のプロセスとして起動する 4 つのエージェント（`ideator`、`analyst`、`verifier`、`figure-writer`）。正本: Skill `model-routing` の `reference/runner_agents.md`、設計文書 D25 §5.1。

**仮説カード**（カード）: 研究仮説 1 件を書いた YAML ファイル。正本: 設計文書 D25。

**仮説カードキュー**（旧: 待ち行列）: 仮説カードが実行を待つ並び（`research/hypotheses/queue/`）。正本: 設計文書 D25。

**エージェント入力用ディレクトリ**（旧: 読む束）: Voyager Research Engine が、起動するエージェントに読ませてよいファイルだけを写した、作業用のディレクトリ。正本: 設計文書 D25 §5.2。

**試行台帳**: 探索の実験を実行するたびに、開始の行と結末の行を書き足す、消せない記録（`research/trial_ledger.jsonl`）。正本: 設計文書 D09 §10.10・§10.12。

**封印**: 新しく取得する OANDA MT5 の 1 分足のうち、2024-01-01 以降のデータに付く区分と、その初期状態（`SEALED`）。読むには、許可と閲覧の記録が要る。Claude は 2024 年以降の値を開かず、引用しない。正本: 決定記録 ADR-0038、ADR-0037。

**関所**: 2 つの意味で使われてきた。新しく書く文では、どちらかを文で書く。(1) 封印のデータを読む前に、許可と閲覧の記録を求める仕組み（`holdout_gate`）。(2) 研究の一巡の中で、人間が答えるまで先に進まない点（関所 1 は、審査が「進める」とした候補の固定の記録の PR の merge。関所 2 は、止まる条件に当たったとき）。正本: (1) 決定記録 ADR-0036、(2) 決定記録 ADR-0042 と、設計文書 D25 の用語の表。

**事前スクリーニング**（旧: 前さばき）: 本番のバックテストの前に、エントリーの合図の後の値動きを、同じ条件のランダムな時刻と比べる検査。判定には使わない。正本: 設計文書 D46。

**ガードテスト**（旧: 見張りのテスト）: 離れた所を変えても落ちやすい、構造と固定の期待値のテスト。手元で実行するテストの一部。一覧の正本: 方針文書 §4 の 2026-12-24 の注記。

**レビュー回数上限**（旧: 安全弁）: Codex のレビューを自動で繰り返す回数の上限（4 巡）。超えたら、続けてよいかを人間に質問する。正本: 方針文書 §4.4。

**巡**（**短い説明は Claude が書いた**）: レビューを 1 回依頼して、結果が返るまでの 1 回分。どの場面で数が増え、どの場面で 0 に戻るかの正本: 方針文書 §4.6 の規則 1〜3。

**merge の前の確かめ**: merge の条件がそろったかを、ツール `tools/ops/merge_check` と司令塔の両方で確認する手順。正本: 方針文書 §7.1。

**merge の予約**: 「条件がそろったら merge してよい」と、人間が前もって答えること。正本: 方針文書 §7.1、設計文書 D54。

**部品テンプレート**（旧: 型紙）: 部品の仕様票のテンプレート。正本: `docs/components/README.md` 第2節、設計文書 D49。

## 3. 名前を付けずに、文で書くもの

作業の途中で付けた呼び名は、読み手には通じない。名前を付けずに、文で書く。

| 使われた呼び名 | 書き方の例 |
|---|---|
| 主の作業木の根 | ふだん `git pull` を実行している、リポジトリのフォルダ |
| 割れの控え | 評価役と、確認ページを書いた Claude の推奨が食い違った項目を、1 行ずつ残す記録 |
| 重い側に上げる | 「まとめて承認してよい」に分類した項目を、「1 件ずつ判断が必要」に分類し直す |

## 4. 初出で 1 文の説明を添える用語

研究手法の用語と、一般的でない技術用語は、正式名称を使い、初出で 1 文の説明を添える。ソフトウェア開発・テクニカルトレード・統計の用語には、説明は要らない。

- 書き方の例: 「パラメータを決めた期間とは別の期間のデータで成績を確認する検証（アウトオブサンプル検証）」
- 人間が「説明は要らない」と言った語と、「説明が要る」と言った語を、ここに記録する。記録された語は、まだ無い。

## 5. 古い呼び名が残っている場所

人間が決めた語（第1節・第2節）に、まだ置き換えていない場所。プログラムやテストが文字列を読んでいる、ハッシュ値が固定されている、設計文書の写しである、ほかの変更と一緒に直す必要がある、のいずれかの理由で残っている。この表は主な場所だけを並べている。全部の場所と件数は、置き換える PR を作る前に洗い出す。

| 場所 | 残っている呼び名 |
|---|---|
| `src/`（コメント・docstring・画面の文） | 置き場、道具、走らせる、根、前さばき、確かめ（名詞）など。別の PR で置き換える |
| `tools/ops/research_runner/` | 実行器、道具、走らせる、置き場、作業役、束、前さばき など。issue の題のようにプログラムが後で読む文字列を含む |
| `tools/ops/hypothesis_cards/`、`tools/ops/baselines/` | 道具、走らせる、実行器 など。生成の道具のハッシュ値と、生成する YAML の文が変わる |
| プログラムが読む・出す文字列（`tools/ops/merge_check/records.py`、`tools/ops/runner_ci/routine.py`、`tools/ci/narrowing.py`、`tools/viewer/research_viewer.py` の見出し、`.github/workflows/ledger.yml` の出力 など） | 道具、安全弁、実行器、前さばき、控え など。それを引用しているコメント・docstring・テストも、そのまま引用している |
| `.claude/agents/` のエージェントの定義と、`tools/cards/figure_script_guide.md` | 実行器、束、道具、走らせる、評価役 など。Voyager Research Engine の動きと、定義の文を読むテストに関わる |
| Skill `decision-page` の設計文書の写し（`reference/data_format.md`）と固定の見本（`assets/eval_task_v1.md`・`v2.md`、`examples/` の一部） | 作業役、評価役、道具、控え、置き場 など |
| 承認済みの部品の仕様票（`docs/components/*_v1.md`） | 型紙、控え、道具、試験 など |
| ハッシュ値がテストに固定されたファイル（`tests/unit/app/test_spread_sealed_rules.py` が並べる 12 個）と、記録にハッシュ値が残る `configs/`・取得と調査のツール（`tools/survey/`） | 置き場、道具、走らせる、控え、実行器 など |
| `tests/` の文字列（期待の文字列、`pytest.param` の `id`、`assert` のメッセージ、架空のデータの文） | 置き場、道具、走らせる など。テストの中身に当たるので、コメントの置き換えでは変えていない |
| 下の一覧のテストとフィクスチャのコメント・docstring、`tests/golden/` | 置き場、道具、試験 など |
| ルートディレクトリの `README.md` の、設計文書の題を引く行と、`configs/runner/workers.yaml` の引用 | 実行器、待ち行列、作業役 |
| 方針文書の、かぎ括弧で引用した設計文書と人間の言葉、CI の出力「道具だけの PR」の引用 | 道具 など |
| 既存の設計文書（`docs/design/`）と決定記録（`docs/decisions/`） | すべて。書き換えない（人間の決定 2026-12-29） |

コメント・docstring を残したテストのファイル（2026-12-29 の時点。後の PR で置き換える）:

- `src/` の画面の文や出力と一緒に直すもの: `tests/acceptance/test_stage5_completion.py`、`tests/fixtures/acceptance/t02_workspace.py`、`tests/fixtures/evaluation/adoption_review.py`、`tests/fixtures/evaluation/search_experiments.py`、`tests/fixtures/mt5/workspace.py`、`tests/integration/app/test_screening_command.py`、`tests/integration/app/test_search_baseline_comparison.py`、`tests/integration/app/test_search_report.py`、`tests/integration/app/test_spread_table_screens.py`、`tests/unit/app/test_baseline_source.py`、`tests/unit/app/test_config_forward_validation.py`、`tests/unit/app/test_spread_final.py`、`tests/unit/app/test_stage4_classification_files.py`、`tests/unit/evaluation/test_screening_artifact.py`、`tests/unit/evaluation/test_spread_table_evaluation.py`、`tests/unit/evaluation/test_trade_excursions.py`、`tests/unit/tools/test_d46_runner_screening_parts.py`、`tests/unit/tools/test_d46_screening_display.py`
- 開いていた別の PR が変えていたもの: `tests/integration/app/test_experiment_review_entrance.py`（#665）、`tests/unit/app/test_config_research_policy.py`（#665）、`tests/unit/app/test_research_policy_v5_loading.py`（#665）、`tests/unit/app/test_research_policy_v6_file.py`（#665）、`tests/unit/tools/test_hypothesis_cards_generate.py`（#665）、`tests/unit/tools/test_hypothesis_cards_runner_ci.py`（#665）、`tests/unit/tools/test_hypothesis_cards_screening.py`（#665）、`tests/unit/tools/test_research_runner_stages.py`（#665）、`tests/fixtures/research_runner.py`（#665）、`tests/unit/tools/test_d45_baseline_delivery.py`（#665）、`tests/unit/tools/test_research_runner_cloud_flow.py`（#665）、`tests/unit/tools/test_research_runner_intake_placement.py`（#665）、`tests/unit/tools/test_research_runner_spread_tables.py`（#665）

## 6. 定義が計算結果を変える用語

勝率・取引回数・最大ドローダウンのように、定義の違いで計算結果が変わる用語。記録された語は、まだ無い。追加するときは、1 文の定義と、計算方法を定めた設計文書の節を書く（計算方法そのものは写さない）。追加する時期は、次に評価の指標を扱う PR を作るとき。
