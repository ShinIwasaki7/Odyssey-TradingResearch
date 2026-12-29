# Odyssey-TradingResearch

FX 戦略研究のための基盤。戦略基盤・バックテスト基盤・評価基盤と、それらが共有する
共通カーネル・市場データ/時刻基盤を、境界付きコンテキストごとのパッケージとして構築する。

**現状は段階2（最小縦断）**。市場データの受入れから、戦略定義・注文・約定・単一実行の評価
までがコマンドとして通る。実データでの実行と複数実行の比較は段階4以降であり、まだ無い。
各型と計算規則は設計文書の承認後に実装する（CLAUDE.md）。

## セットアップ

Python は uv 管理の 3.12.13 に固定している（ADR-0009 / ADR-0010）。
シェル既定の `python3` は使わず、すべて `uv run` 経由で実行する。

```bash
uv sync
```

## コマンド

入口は `odyssey-fx`（`uv run odyssey-fx --help`）。市場データの受入れ3つと、単一実行の
実行・評価2つがある。

```bash
# 1. 原ファイルを受け入れて暫定 snapshot を作る（D03 §4 の 1〜8）
uv run odyssey-fx data accept \
    --datasource configs/datasources/legacy_merged_csv_v1.yaml \
    --calendar configs/calendars/fx_ny17_v1.yaml \
    --timeframes configs/calendars/timeframes_v1.yaml \
    --symbols configs/symbols --out data/snapshots

# 2. 分類対象の警告（存在すべき足の欠落・休場帯の足）の分類を記入して確定する
#    （D03 §4 の 9。分類ファイルは形式版 2、D03 §10）
uv run odyssey-fx data classify --pending <暫定 ID> \
    --decisions <分類ファイル> \
    --timeframes configs/calendars/timeframes_v1.yaml --out data/snapshots

# 3. 承認を記入する。承認するまで読み取り対象にならない（D03 §3.7.1）
uv run odyssey-fx data approve --snapshot <最終 ID> --by <名前> --out data/snapshots

# 4. 実験設定から1回の run を実行する（D06 §4.2）。判断履歴と manifest を
#    runs/<run_id>/ へ書く。実験設定の `snapshot` は 3 で承認した識別子に書き換える
#    書式 v1（段階2）は取引カレンダー・時間足定義・銘柄仕様を引数で渡す
uv run odyssey-fx run --experiment configs/experiments/strategy_a_t01.yaml \
    --calendar configs/calendars/fx_ny17_v1.yaml \
    --timeframes configs/calendars/timeframes_v1.yaml \
    --symbols configs/symbols --snapshots data/snapshots
#    書式 v2（D07 §18）は実験設定の `environment` がそれらを指し、戦略は
#    configs/strategies/ の戦略ファイルを指す。遅延シナリオも実験設定に書ける
uv run odyssey-fx run --experiment configs/experiments/strategy_b_t02_d1_2s.yaml \
    --snapshots data/snapshots

# 5. 保存済みの run を評価する（D07 §4・§8）。指標・集計・取引・診断・整合検査の5表と
#    評価 manifest を runs/<run_id>/eval/<評価 ID>/ へ書く
uv run odyssey-fx evaluate --run <run_id>
```

**評価は run を実行し直さない**。保存された判断履歴と実行条件だけを読むので、同じ run を
別の指標集合の版で評価し直しても `runs/` の下の判断履歴は変わらない（D07 §4.1）。

## 検査

CI（`.github/workflows/ci.yml`）と同じ並び。

```bash
uv run ruff check .          # lint
uv run ruff format --check . # 整形
uv run mypy                  # 型検査（strict）
uv run lint-imports          # 依存規則の契約検査（ADR-0004）
uv run pytest                # テスト
```

依存規則の契約は `pyproject.toml` の `[tool.importlinter]` にある。
パッケージ間の依存方向とクリーンアーキテクチャの層、外部ライブラリの
adapters/app 限定を機械検査する。

## ディレクトリ

```text
src/odyssey_fx/   common / marketdata / strategy / backtest / evaluation / app
tests/            unit / semantics / property / golden / integration / acceptance / architecture / fixtures
tools/            パッケージ外のツール（src/odyssey_fx からは import しない。依存規則の契約の外）
  ops/              リポジトリ運用（レビューの取得、Voyager Research Engine、仮説カード、スワップの取り込みと照合 ほか）
  survey/           データ提供元・時刻の規則の調査スクリプト（D12）
  viewer/           研究の画面（実験を人間が画面で確かめる表示）
  cards/            仮説カードの読み戻し（D30 §4）
  evaluation_checks/ 評価の仕組みの見分ける力の検査（D31。人工の値だけ）
configs/          設定ファイル（データ源・カレンダー・銘柄・実験・戦略・研究ポリシーと審査の規則・Voyager Research Engine・スワップ ほか）
docs/             設計文書・決定記録
data/             原データと snapshot（実体は git 管理外。manifest.json と access_log.jsonl を追跡）
research/         試行・審査・最終検証の台帳、品質確認の閲覧の記録、申告、仮説カードと一巡の記録（git 管理）
runs/             実行成果物（git 管理外）
checks/           評価の仕組みの見分ける力の検査の結果（git 管理外。D31 §6.1）
```

## 設計文書

実装の前に設計文書を書き、人間の合意を得る（CLAUDE.md）。
D08 以降の行の内容は各文書の見出しの要約で、状態（承認・案）と版は各文書の冒頭が正本である。
D10 は全体構築計画書 §8.1 が拡張能力設計に予約した番号で、文書はまだ無い。

| 場所 | 内容 |
|---|---|
| [docs/design/fx_research_platform_greenfield_design.md](docs/design/fx_research_platform_greenfield_design.md) | 上位設計書（要件と意味論） |
| [docs/design/fx_research_platform_overall_plan.md](docs/design/fx_research_platform_overall_plan.md) | 全体構築計画書（アーキテクチャ・構成・段階計画） |
| [docs/design/D01_architecture_and_dependency_rules.md](docs/design/D01_architecture_and_dependency_rules.md) | アーキテクチャ・依存規則・ディレクトリ構成（承認 2026-09-19） |
| [docs/design/D02_common_kernel.md](docs/design/D02_common_kernel.md) | 共通カーネル型設計（承認 2026-09-20） |
| [docs/design/D03_marketdata_and_time.md](docs/design/D03_marketdata_and_time.md) | 市場データ・時刻基盤設計（承認 2026-09-20） |
| [docs/design/D04_strategy_declarations.md](docs/design/D04_strategy_declarations.md) | 戦略宣言の型設計（承認 2026-09-21） |
| [docs/design/D05_strategy_runtime.md](docs/design/D05_strategy_runtime.md) | 戦略ランタイム設計（承認 2026-09-21） |
| [docs/design/D06_backtest_vertical_slice.md](docs/design/D06_backtest_vertical_slice.md) | バックテストの最小縦断設計（承認 2026-09-21） |
| [docs/design/D07_single_run_evaluation.md](docs/design/D07_single_run_evaluation.md) | 単一実行の評価境界設計（承認 2026-09-21） |
| [docs/design/D08_test_strategy.md](docs/design/D08_test_strategy.md) | テスト戦略（`tests/` の層・意味論テスト一覧・人工データ生成仕様・golden の運用） |
| [docs/design/D09_multi_run_evaluation.md](docs/design/D09_multi_run_evaluation.md) | 複数実行の評価設計（探索・期間分割・関所） |
| [docs/design/D11_long_range_data_and_evaluation.md](docs/design/D11_long_range_data_and_evaluation.md) | 長期間のデータ追跡と欠落がある期間の評価の設計 |
| [docs/design/D12_data_source_strategy_review.md](docs/design/D12_data_source_strategy_review.md) | 研究用データの提供元の再検討（付録: [提供元の調査の記録](docs/design/D12_appendix_provider_survey.md)） |
| [docs/design/D13_research_policy_v3.md](docs/design/D13_research_policy_v3.md) | 研究ポリシー第 3 版の設計 |
| [docs/design/D14_step5_research_loop_plan.md](docs/design/D14_step5_research_loop_plan.md) | 順 5 の計画書（研究仮説 1 件で、探索 → 原因分析 → 改善を一巡する） |
| [docs/design/D15_step6_adoption_path_plan.md](docs/design/D15_step6_adoption_path_plan.md) | 順 6 の計画書（採用判断への経路。封印 → 審査 → 前向き検証） |
| [docs/design/D16_adoption_review_design.md](docs/design/D16_adoption_review_design.md) | 採用審査の設計 |
| [docs/design/D17_step7_eight_pairs_plan.md](docs/design/D17_step7_eight_pairs_plan.md) | 順 7 の計画書（8 通貨で研究を回せる状態にする） |
| [docs/design/D18_research_policy_v4.md](docs/design/D18_research_policy_v4.md) | 研究ポリシー第 4 版の設計 |
| [docs/design/D19_step8_research_round2_plan.md](docs/design/D19_step8_research_round2_plan.md) | 順 8 の計画書（研究 2 巡目） |
| [docs/design/D20_step9_candidates.md](docs/design/D20_step9_candidates.md) | 次の順（順 9・順 10）の候補の整理（相談用） |
| [docs/design/D21_step9_adoption_path_plan.md](docs/design/D21_step9_adoption_path_plan.md) | 順 9 の計画書（採用への経路を実データで通す） |
| [docs/design/D22_step10_research_round3_plan.md](docs/design/D22_step10_research_round3_plan.md) | 順 10 の計画書（研究 3 巡目） |
| [docs/design/D23_step11_research_automation_plan.md](docs/design/D23_step11_research_automation_plan.md) | 順 11 の計画書（研究の自動化） |
| [docs/design/D24_research_policy_v5.md](docs/design/D24_research_policy_v5.md) | 研究ポリシー第 5 版の設計 |
| [docs/design/D25_research_runner_and_queue.md](docs/design/D25_research_runner_and_queue.md) | 実行器と待ち行列の設計 |
| [docs/design/D26_run_speedup.md](docs/design/D26_run_speedup.md) | 実行時間の短縮 |
| [docs/design/D27_step11_end_to_end_check.md](docs/design/D27_step11_end_to_end_check.md) | 順 11 の通しの確かめの手順書 |
| [docs/design/D28_trading_realism_tobe.md](docs/design/D28_trading_realism_tobe.md) | 実際の取引に近づける目標の形（ToBe）（付録: [外部データの調査](docs/design/D28_appendix_external_data_survey.md)） |
| [docs/design/D29_swap_accrual_design.md](docs/design/D29_swap_accrual_design.md) | スワップの計上の設計 |
| [docs/design/D30_card_authoring_and_trade_charts.md](docs/design/D30_card_authoring_and_trade_charts.md) | 仮説カードの書き口・読み戻しと、トレードの図示の設計 |
| [docs/design/D31_evaluation_discrimination_check.md](docs/design/D31_evaluation_discrimination_check.md) | 評価の仕組みの見分ける力の検査 |
| [docs/design/D32_runner_disk_and_failure_streak.md](docs/design/D32_runner_disk_and_failure_streak.md) | 実行器のディスク不足の止まりと、失敗の連続の数え |
| [docs/design/D33_runner_merge_guard.md](docs/design/D33_runner_merge_guard.md) | 実行器の merge の守り |
| [docs/design/D34_research_policy_v6.md](docs/design/D34_research_policy_v6.md) | 研究ポリシー第 6 版（スワップの計上と手数料 0）と採用審査の規則 版 3 |
| [docs/design/D35_refactoring_plan.md](docs/design/D35_refactoring_plan.md) | リファクタリングの計画（段階 0〜3）（付録: [調査の指摘の一覧](docs/design/D35_appendix_refactoring_survey.md)） |
| [docs/traces/T01_paper_trace.md](docs/traces/T01_paper_trace.md) | 紙上トレース（検証戦略 A・B の期待値の正本） |
| [docs/decisions/](docs/decisions/README.md) | ADR。技術選定・構成・運用の決定を1件1ファイルで記録 |
| [docs/pr_review_policy.md](docs/pr_review_policy.md) | PR レビュー方針（Codex review の運用、指摘の分類） |
