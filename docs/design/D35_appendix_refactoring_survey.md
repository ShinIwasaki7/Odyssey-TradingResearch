# D35 付録 A: リファクタリング前の調査の指摘の一覧

作成日: 2026-12-03
状態: **v1.0 案**（本体 v1.0 案と同じ PR。段階 0 の PR 0-2。本体の merge で一緒に承認）。v1.0 案は、スワップ関連のコードの調べ直し（main ab0defb）の指摘 SWAP-1〜SWAP-14 を第 A.12 節に足し、「読み方」と目次に注を足しただけで、第 A.1〜A.11 節の本文は v0.2 案のまま。以下は v0.2 案の状態の行（記録として残す）。
v0.2 の状態: **v0.2 案**（本体 [D35_refactoring_plan.md](D35_refactoring_plan.md) と同じ PR。本体の merge で一緒に承認）。v0.2 案は「読み方」に D35-1 の決定の注を 1 つ足しただけで、各指摘の本文と「D35 での扱い」の欄は v0.1 案のまま（調査の整理の時点の仕分けとして残す）

**この付録の役目**: 2026-12-02〜03 に 9 つの調査役が読むだけで行った調査（報告 01〜09）の指摘を、ID つきで写す。元の報告は一時の作業場所（再起動で消える）にあるので、後で作業を再開できる粒度で残す。範囲外になった段階 4（巨大ファイルの分割）と段階 5（長い関数の分解）の材料は、各指摘の中と第 A.11 節にまとめた。

**読み方**:

- 行番号・件数はすべて **main e71b96c の時点**。その後のスワップの PR などで動いている。各実装 PR は着手時に確かめ直す（本体 第3.2節）。
- 各指摘の「D35 での扱い」は、調査の整理の時点の仕分けである。**正本は本体の第4節（PR の一覧）・第6節（触らないもの）・第7節（決定 4 と未使用）・第7.3節（要確認の閉じ方）で、食い違えば本体が優先する**。「要確認」と書いた指摘は、本体の第7.3節の表で閉じた。
- **D35-1 の決定（v0.2 案の注）**: 「1 回限りの道具」（決定 4）の境界は、人間の決定で (a) 広く読む に決まった（本体 第0.2節）。1 回限りの道具だけが使う部品 3 本（`mt5_gap_aggregate`・`full_period_feasibility`・`research_history_gaps`）と専用のテストにも手を入れない。したがって第 A.2 節の付録 A の表の `_at_root`（「段階 2（削除）」）と `STRATEGY_TIMEFRAMES` は削除せず、未使用の削除は 12 件（本体 第7.2節）。TOOL-3 の「要確認」は「入れない」で閉じた（本体 第7.3節）。
- 「計画のページ」= 2026-12-03 に人間に見せて決定を得た計画の HTML のページ。その 4 節（計画）・5 節（同等性）・6 節（触らないもの）・8 節（別件）の中身は本体の第1.3節・第4〜6節に写した。
- 「決定 1〜6」= 本体 第0.4節の人間の決定。
- 「【SW】」「スワップの作業の後に調べ直し」= 別セッションがスワップの取り込みを変更中だったため、完了後に再確認する印（本体の始める条件 (c)、PR 0-2）。
- 調査は読むだけで行い、実データ・成績・2024 年以降の値は開いていない。**この付録に成績の値・2024 年以降の市場の値は無い**。
- 調査の方法と限界: 未使用と重複の検出は、導入済みの道具（ruff・mypy・import-linter）と `ast`・`grep` の自作の集計で行った。専用の道具より粗い（名前単位の突き合わせで、同名の別の関数・fixture を取り違えうる。本体 第7.2節の `_isolated_git` がその例）。性能とカバレッジは計測していない。スワップ関連のコードは深く読んでいない（**v1.0 案の注**: 第 A.12 節で読んだ）。
- **v1.0 案の注**: 「【SW】」「スワップの作業の後に調べ直し」と書いた指摘（ARCH-4 の (ii)、OPS-13、STAT-06・MKT-3 のスワップの道具の分、第 A.2 節の付録 A の `FRIDAY_0900`、TOOL の `conversion_staleness_scan.py`）は、第 A.12 節の調べ直しと、人間の決定 D-1〜D-4（本体 第0.2節）で閉じた。閉じ方の正本は本体の第4節・第6節・第7.3節。各指摘の「D35 での扱い」の欄は v0.2 案のまま残した。

**目次**: A.1 構成（ARCH）／A.2 静的な数え上げ（STAT）／A.3 評価（EVAL）／A.4 アプリ層（APP）／A.5 市場データと共通部品（MKT・CMN）／A.6 戦略とバックテスト（BT・STR）／A.7 運用の道具（OPS）／A.8 調査スクリプト・画面・評価の検査（TOOL）／A.9 テストと CI（TEST）／A.10 未使用のコード（報告 06〜09 の分）／A.11 段階 4・5 を再開するときの材料のまとめ／A.12 スワップ関連のコードの調べ直し（SWAP。v1.0 案）

---

#### 前半（報告 01〜05）の凡例

- 行番号・件数はすべて main e71b96c の時点。調査は読むだけで、実データ・成績・2024 年以降の値は開いていない。
- 今回の範囲は段階 0〜3（決定 1 = B）。段階 4（巨大ファイルの分割）と段階 5（長い関数の分解）は今回やらず、材料として記録する。
- 「D35 での扱い」の語: 段階 1 = テストだけ足す、段階 2 = 掃除（未使用の削除・文書・テスト補助の統合・小さな直し・2 つの検査規則の有効化）、段階 3 = 本体が同じ重複の統合。
- 用語（初出時の説明）: コードの指紋（`code_digest`）は `src/odyssey_fx/` の全 .py の「相対パスと中身」から作るハッシュで、run と snapshot の識別子に入る。src を 1 字でも変えると以後の識別子は別の値になる（指摘 APP-1 参照）。import 契約（import-linter）はパッケージ間の依存の向きを機械で検査する 15 個の規則。

---

### A.1 全体の構成と依存関係（調査報告 01、指摘 ID の接頭辞 ARCH-）

範囲の形: 依存の向きの規則（import 契約）15 個はすべて合格（302 ファイル・3056 依存。警告 2 件は設定パーサー集約ルール F5c の未使用の ignore）。`src` → `tools` の import は 0 件（逆向き無し）。`tools` → `src` は全層に及ぶ（common 約 60、marketdata.domain 約 45、app.config 約 30、adapters 約 12 回）。import 契約の対象は `odyssey_fx` だけで `tools` は契約の外。
層ごとの規模（ファイル数 / 行数）: common 10 / 2.6k、marketdata 60 / 25.1k、strategy 62 / 13.9k、backtest 35 / 10.2k、evaluation 36 / 31.8k、app 45 / 24.1k（直下 18 ファイル 13.6k、cli 2.9k、config 約 7.6k）、tools/ops 75 / 26.9k（research_runner 11.1k・hypothesis_cards 3.1k・runner_ci 1.8k・swap 系 5.8k ほか）、tools/survey 12 / 11.9k（調査用の単発スクリプト）、tools/viewer・cards・evaluation_checks 17 / 8.5k、tests 359 / 120.7k。
tools 同士の依存: ops↔ops 157、cards→ops 4、viewer→ops 3、cards↔viewer 4、survey は自己完結。

#### ARCH-1 組み立て役（`composition.py`）が「業務ロジックは持たない・受入れの配線だけ」という自己宣言と実態がずれている
- 場所: src/odyssey_fx/app/composition.py:1-18（docstring）、全 3599 行（約 130 の関数・クラス）
- 事実: 7 つのまとまりがある。
  (a) L320-750 受入れの配線（AcceptanceService・acceptance_service・code_version/env_digest/git_state・now_utc）
  (b) L750-1130 snapshot 入力を開く（SnapshotInputs・open_snapshot_inputs・_IntrabarBars・_require_matching_calendar）
  (c) L970-1410 単一 run（_RunPlan・_plan_run・_run_use_case・execute_run・evaluate_saved_run）
  (d) L1448-1700 実験の run/manifest（build_experiment_manifest・run_experiment・complexity_profiles）
  (e) L1700-2800 探索（_prepare_search・_SearchRunner・_SegmentPlanner・_SearchDailyBars・並列用の _child_*・run_search_experiment・_run_search_locked）
  (f) L2810-3350 報告・再現・審査用の配線（report_experiment・reproduce_experiment・_reproduce_search・review_run_wiring・recompute_experiment_id）
  (g) L3360-3599 補充（refill_store・prepare_refill_plan・finalize_refill_plan・_FinalizeInputs）
  (e) の _SearchDailyBars・_SegmentPlanner・_PerVariant/_OneVariant は結線というより探索の入力の供給ロジック。
- 調査の提案: (a)(b+c+d)(e)(f)(g) の境界で `app/composition/` パッケージ（またはサブモジュール）に分け、`composition.py` は再公開だけにする。`tools` と `final_run` が import している公開名（`code_version`・`refill_store`・`snapshot_manifest_payload`・`snapshot_store`・`prepare_search`・`complexity_profiles`・`trial_strategy`）は同じパスで残す。移動だけ、中身は変えない。
- 影響: なし（移動のみ）。ただしコードの指紋が変わる（APP-1）。`composition.py:330,689` の実装を割る前に読む必要がある（報告時点では未読。APP-1 で読了＝全 .py の相対パス+長さ+内容から決まる）。
- 同等性の確かめ方: tests/integration/app・tests/unit/app が composition の公開関数を叩いているはず（未確認）。割る前に公開名一覧を固定するテストを足す。
- 規模・確度: L ・確認済み（outline）。import 契約は app 内の移動なので触れない。
- D35 での扱い: 範囲外: 段階 4 の材料 — 巨大ファイルの分割は今回やらない（決定 1 = B）。計画ページ 4 節の分割表の項目 5 に対応。

#### ARCH-2 最終 run（`final_run.py`）が組み立て役の非公開名 6 つを直接 import している
- 場所: src/odyssey_fx/app/final_run.py:39-46（`_original_root` `_require_matching_calendar` `_run_use_case` `_RunPlan` `_tampering` `_unit_run_config`）
- 事実: app 内の 2 モジュール間で `_` 付きを直接 import。さらに composition ↔ final_run の循環を避けるため、final_validation.py:909 と candidate_fixation.py:1021 が `final_run` を関数内で遅延 import している（`# noqa: PLC0415`）。実質は 1 つの塊の分割漏れ。
- 調査の提案: ARCH-1 の分割で、共有する 6 つを `_` 無しの内部モジュール（例 `composition/_run_plan.py`）に移し、`final_run` から正式に import する。構造が解けたら遅延 import は普通の import に戻せる。
- 影響: なし
- 同等性の確かめ方: final_run / final_validation の既存テスト（tests/integration/app 配下。件数未確認）。
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料 — 組み立て役の分割（ARCH-1）とセットでしか解けない。

#### ARCH-3 tools/ に置かれた製品相当のロジックと、契約の外にあることによる深い結合
- 場所: tools/ops/research_runner/（24 ファイル 11.1k）、tools/ops/hypothesis_cards/（13 ファイル 3.1k）、tools/ops/runner_ci/、tools/ops/swap_ingest・swap_discrepancy、tools/viewer/research_viewer.py・trade_charts.py（3.9k）
- 事実: `tools` は import 契約の対象外（`root_packages = ["odyssey_fx"]`）で、契約なしに `odyssey_fx.marketdata.domain.*`（約 45 回）、`evaluation.domain.*`、`adapters.parquet_store`／`fs_store`、`app.composition` を直接触る。例: tools/ops/hypothesis_cards/screening.py:35 が `app.composition.complexity_profiles/trial_strategy`、tools/ops/research_runner/adapters.py が遅延で `app.composition.prepare_search`、tools/ops/runner_ci/ledgers.py:20 が `app.final_validation_records`。構成の設計書（D01）は `tools/ops` を「パッケージ外。`src` から import しない」と定めている（D01 §7.1、§10 の v2.15・v2.16 注記）ので、配置自体は意図通り。
- 調査の提案: 配置は変えない。「tools が触ってよい src のモジュール」を import 契約に足すかは D01 改訂を伴う設計判断なので、リファクタリングの範囲外として人間に確認する。tools が触る src の入口を `app` の公開関数に寄せる必要は無い。
- 影響: なし（提案が「やらない」寄り）
- 同等性の確かめ方: n/a
- 規模・確度: — ・確認済み（`tools/ops` の `from odyssey_fx...` を grep・ast で集計）
- D35 での扱い: 計画に入れない（意図された設計・配置は D01 どおり。契約を足すのは設計判断で別件）。

#### ARCH-4 tools 内の非公開名の横断 import と、ops ↔ cards ↔ viewer の相互参照
- 場所: tools/survey/full_period_final.py:62（`full_period_feasibility` の `_count_in` `_epoch` `_git_head` `_utc` `_write_csv`）、tools/ops/swap_ingest/early_r.py:74（`swap_discrepancy.stages._load_input`）、tools/cards/readback.py（ops.hypothesis_cards.repo/screening を遅延 import）、tools/viewer/（ops 3 回・cards 2 回）、tools/cards→viewer 2 回
- 事実: `_` 付き名の他モジュール import は全体で 12 件（tools 側 6 = 上の 2 モジュール分、src 側 6 は ARCH-2）。tools の層は ops ← cards ↔ viewer で、cards と viewer が互いを import している（片方は遅延でない）。
- 調査の提案: (i) `_count_in` などを `full_period_feasibility` で `_` 無しに改名するか共通の小モジュールに出す。(ii) `_load_input` も同様。(iii) cards ↔ viewer の双方向は、共有している関数がどちらにあるか確認して一方向にする。swap 系は別セッション変更中（後で再確認）。
- 影響: なし
- 同等性の確かめ方: tests/unit/test_full_period_*（survey は 1〜3 ファイルが参照）。足りなければ改名前に import 経路だけを確かめる収集テスト。
- 規模・確度: S ・確認済み（swap 側 `swap_ingest/early_r.py:74` は別セッション完了後に再確認）
- D35 での扱い: 要確認: (i) は 1 回限りの調査スクリプト（survey）なので決定 4 で手を入れない。(ii) スワップ取り込みの `_load_input` の改名を段階 2 の小さな直しに含めるか未決。(iii) カードの道具が 2 パッケージに分かれていること自体は計画ページ 6 節で触らない（D30・D31 の決定）ので、相互 import の一方向化まで含むか未決。

#### ARCH-5 同じ値・同じ意味の定数が複数箇所で別々に定義されている
- 場所と事実（AST で 648 個の定数を集計して確かめた重複）:
  - `ROLE_EXPERIMENT/STRATEGY/RESEARCH_POLICY/CALENDAR/TIMEFRAMES` が `src/odyssey_fx/app/config/experiment_v2.py:698 付近` と `src/odyssey_fx/evaluation/domain/experiment.py:90` で同値の二重定義（app は evaluation を import できる向きなのに再定義）。
  - `PHASE_P5_ORDER_INTENT / PHASE_POST_FILL_EVALUATION / PHASE_RUN_END` が `backtest/engine/phases.py:50` と `strategy/runtime/evaluator.py:231` で二重定義（strategy は backtest を import できない向き。backtest → strategy.runtime は許される向きなので、backtest 側が strategy の名前を使う形に寄せられるかは要確認）。
  - `REFILL_AGGREGATION_RULE_VERSION`（marketdata/application/refill_aggregation.py と domain/refill_manifest.py。application→domain の向きで統一可）。
  - `_PPF_BOUND`（evaluation/domain/deflated_sharpe.py と normal_distribution.py）。
  - `REPORT_FILE = "report.md"`（app/final_validation_records.py と evaluation/adapters/fs_store.py）、`_EVALUATION_DIRECTORY = "eval"`（fs_store.py と tools/ops/regression_digest.py）。
  - tools 側: `TRIAL_LEDGER`（research_runner の bundle/runner/gate の 3 重）、`REVIEW_LEDGER`、`CANDIDATE_FIXES`（runner.py と runner_ci/routine.py）、`PARALLEL/SERIAL`（resources.py と runs.py）、`EXIT_NOT_STARTED=127/EXIT_TIMED_OUT=124`（run_experiment.py と research_runner/detached.py）、`EXIT_OK/FAILED/READ_ERROR/REFUSED`（app/candidate_fixation.py と app/final_validation.py）、`USER_AGENT`・`VERSION_MANIFEST_SCHEMA`（swap 系。別セッション変更中）、`MINUTE = 60` が survey 3 本と marketdata/domain/minute_status.py、`_MINUTE_TIMEFRAME = "1m"` が app/mt5_run.py・app/conversion.py・survey/conversion_staleness_scan.py。
  - 設定ファイルの規定のパス（`configs/...` の相対パス）がコード中に 15 箇所以上（app/final_run.py:145、app/mt5.py:74,76、app/sealed_intake.py:165、app/config/{quality_checks,verified_raw,sealed_window,research_policy,forward_validation,adoption_review}.py、app/cli/main.py:780-840、tools/viewer/research_viewer.py:386）。configs/ の各ディレクトリを誰が読むかはおおむね 1 つの app/config モジュールに対応しており、散らばりは小さい。
- 調査の提案: 実害の小さい順に (1) app が evaluation から ROLE_* を import する（同値を assert するテストを先に足す）、(2) 同一 tools パッケージ内の台帳パスと終了コードを各パッケージの `paths.py`／`constants.py` 1 か所に集める。値は変えない。
- 影響: なし（値を変えない限り）。値が同じであることをテストで固定してから統一する。
- 同等性の確かめ方: 重複どうしの等値を assert するテスト（現状なし、推定）を先に足す。
- 規模・確度: S〜M ・確認済み
- D35 での扱い: 段階 1（重複した定数が等しいことの固定）→ 段階 3（定数を 1 か所に）。survey 側の `MINUTE`・`_MINUTE_TIMEFRAME` の複製は決定 4 で手を入れない。

#### ARCH-6 METRIC_SET_VERSION がバージョン違いで並存している
- 場所: src/odyssey_fx/evaluation/application/manifest.py（値 2）、tools/evaluation_checks/judge.py（値 4）
- 事実: 同名で値が違う。tools 側は評価の判別検査用で、製品側と別の意味かもしれない（推定）。同名で値が異なると取り違えやすい。
- 調査の提案: 改名（`CHECK_METRIC_SET_VERSION` など）か、意図の注記を足す。または意図された設計か評価検査の設計書（D31）を確認してから判断。
- 影響: なし（名前のみ）。値自体を統一すると結果が変わり得るので触らない。
- 同等性の確かめ方: tests/unit の tools.evaluation_checks のテスト（`checks/evaluation_discrimination` との関係は D31 を確認）。
- 規模・確度: S ・推定
- D35 での扱い: 要確認: 段階 2 の「同じ名前で意味が違うものの改名」に含めるか（計画ページ 3 節は関数 2 組を想定。定数の同名を含めるかは未決。値は触らない）。

#### ARCH-7 関数内の遅延 import 62 件（契約の検査をすり抜ける形に見えるが、すり抜けは無い）
- 場所と件数: 計 62 件・25 ファイル。大半は循環の回避か重い依存の遅延。
  - app/cli/main.py 18（サブコマンドごとの遅延。起動を軽くする意図）
  - evaluation/domain/search.py 6、evaluation/domain/path.py 2、common/canonical.py 2、common/ids.py 2（`common.refs` との循環を避けるため）
  - marketdata/domain: timeframe_def ↔ calendar の双方向、errors → integrity、evaluation/application/ports → evaluate_run、strategy/runtime/{waiting,ports} → requests、strategy/declarations/missing → read_spec（いずれも同一パッケージ内）
  - app: final_validation 3、sealed_intake 2、candidate_fixation 1（ARCH-2）、mt5.py の `datetime`（標準ライブラリなのに関数内。不要な遅延）
  - tools: research_runner/adapters.py 6、cards/readback.py 2、swap_discrepancy/stages.py 2 ほか。
  `TYPE_CHECKING` ブロックは src に 12 か所、tools に 0。
- 事実: import-linter はモジュール内部の関数内 import も検出するので、契約のすり抜けになっているものは無い（契約 15 件 KEPT。`ignore_imports` は F5c の app.config → pydantic/yaml 4 行だけで、うち 2 行は一致なしの警告）。報告は「marketdata.domain の calendar ↔ timeframe_def・errors → integrity が実際の循環」としたが、これは誤り（MKT-9 で `TYPE_CHECKING` の型注釈だけと確認済み。marketdata.domain に関数内 import は 0）。
- 調査の提案（元）: 優先は (1) marketdata.domain の循環、(2) evaluation.domain の research_policy ↔ search/path、(3) common.refs ↔ canonical/ids。`mt5.py` の標準ライブラリの遅延 import 1 件は普通の import へ。
- 影響: なし。例外型・ID の定義場所が変わると型名由来の文字列が変わらないか注意（保存物に型の完全修飾名が入っていないかは未確認）。
- 同等性の確かめ方: tests/unit/common・marketdata・evaluation の既存テスト。保存物に型名が入らないことを確認。
- 規模・確度: M ・確認済み（ast で関数内の import を集計）。ただし marketdata.domain の部分は誤り。
- D35 での扱い: 計画に入れない（市場データの domain の循環は誤りと確認済み。残る循環の解消は構造変更で範囲外）。ただし `app/mt5.py` の標準ライブラリ `datetime` の遅延 import 1 件は要確認: 段階 2 の小さな直しに含めるか（コードの指紋は段階 2 で変わるので追加の負担は無い）。

#### ARCH-8 README.md・構成の設計書（D01）のディレクトリ図・pyproject コメントが実際の構成より古い
- 場所: README.md:78-86、docs/design/D01_architecture_and_dependency_rules.md:372、README の設計文書の表（D01〜D07・T01 まで）、pyproject.toml の `[project] description`、`[project.scripts]` コメント
- 事実:
  - README の `tools/ops/` は「Codex review poller」だけ。実際は tools/{ops,survey,viewer,cards,evaluation_checks} の 5 つで、ops は実行器・仮説カード・スワップ取り込みまで含む。tests の列挙は `unit / semantics / property / golden / architecture / fixtures` で、実在の `integration` `acceptance` が無い。`configs/` `research/` `checks/` も README の図に無い。設計文書の表は D07 まで（実在は D33 まで）。
  - D01 §7.1 の木も `tools/ops/` を「Codex review poller 等」とだけ書き、tools/survey・viewer・cards・evaluation_checks と `checks/`、`.claude/agents/` が図に無い（D01 は人間承認済みの設計書で改訂が要る。リファクタリングでは触らず別途 D01 の改訂提案）。
  - pyproject の `description`「strategy / backtest / evaluation foundations」と `[project.scripts]` コメント「3コマンド（data accept / classify / approve）」は、実際のコマンド（README に run・evaluate もある）と合わない。
  - CI（.github/workflows/ci.yml）は AGENTS.md・README の 5 コマンドと同順で一致。CLAUDE.md は構成に言及せず食い違い無し。
- 調査の提案: README のディレクトリ節・設計表と pyproject のコメントを実態に直す（文書だけ）。D01 は改訂手続きが要るため別枠。
- 影響: なし。ただし pyproject の `description` を変えるとパッケージのメタデータが変わる（`composition.py:695` の `env_digest` が配布物のメタデータを読む。値が識別子に入るかは報告時点で要確認。APP-1 で「env_digest は配布物の名前と版・Python の版・OS から決まる」と確認されたので description 変更の影響は小さい見込みだが、未確認）。コメントだけなら影響なし。
- 同等性の確かめ方: tests/architecture/test_gitignore_layout.py など。文書のみは目視。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2 — README・pyproject コメントの更新（文書だけ）。D01 の図の改訂は設計書の改訂手続きが要るため要確認: D35 に含めるか別の設計書改訂にするか。`description` の変更は env_digest への影響を確かめるまで保留。

#### ARCH-9 設定の置き場: 休場例外の JSON が tools/survey に置かれ、既定値として他のスクリプトから参照される
- 場所: tools/survey/oanda_holiday_exceptions_2026-10-16.json、…_sealed_2026-10-29.json（参照: tools/survey/full_period_feasibility.py:78、mt5_gap_aggregate.py:45）
- 事実: 他の入力定義は `configs/` に置かれるが、これは tools 配下にあり、既定の入力として使われている。中身は開いていない。
- 調査の提案: 移動はせず（パスが CLI の既定値＝外部仕様）、放置が妥当。必要なら configs への移動を別 PR の検討に回す。
- 影響: あり得る（既定値のパスが変わる）
- 同等性の確かめ方: tests の survey 系
- 規模・確度: S ・確認済み
- D35 での扱い: 決定 4 で手を入れない — 1 回限りの調査スクリプト（tools/survey）の入力。

#### ARCH-10 環境変数の読み取りは tools のみ、`src` では 0 件
- 場所: tools/ops/claude_review.py:275、tools/ops/research_runner/detached.py:93、probe.py:219、adapters.py:133
- 事実: すべて子プロセスに環境を引き継ぐ用途（`dict(os.environ)` に上書き）で、設定値の読み取りではない。`src` は環境変数を読まない（D01 §2.2 規則 2 に合致）。問題なし。
- 調査の提案: なし（記録のみ）。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み
- D35 での扱い: 計画に入れない（問題なし・記録のみ）。

#### ARCH-11 app/cli/main.py の `configs/...` の既定パスが定数化されていない
- 場所: src/odyssey_fx/app/cli/main.py:780-786、834-840（`legacy_merged_csv_v1.yaml`、`timeframes_v1.yaml` が 2 回ずつ）、app/mt5.py:74,76（`DEFAULT_MT5_DATASOURCE`、`DEFAULT_TIMEFRAMES_V2` は定数化済み）
- 事実: 同じ既定パス文字列が `main.py` 内で 2 回ずつ。他の既定は定数。
- 調査の提案: main.py 冒頭に 2 定数。値は変えない。CLI の `--help` の既定値の表示は同じ。
- 影響: なし（help 文面を同じ文字列で作る限り。APP-17 参照）
- 同等性の確かめ方: tests/unit/app の CLI の `--help` を比べるテストが有るか未確認。足りなければ argparse の既定値を assert。
- 規模・確度: S ・確認済み
- D35 での扱い: 要確認: 計画ページの段階 3 の定数の列挙（役割の名前・終了コード・台帳のパス）に「既定のパスの文字列」が入るか未決。入れるなら段階 1 のコマンド表面の固定（引数の既定値・説明文）の後に行う。

#### ARCH-12 app/cli/main.py（2400 行）の構造は今回は割り方を提案しない（記録）
- 場所: src/odyssey_fx/app/cli/main.py
- 事実: ARCH-7 の遅延 import 18 件がここ。CLI のサブコマンド実装が 1 ファイルに集まる。個々の品質は別の調査役の担当（APP-4）。
- 調査の提案: 別の調査役に任せる。分けるなら cli/ 配下のサブコマンド単位（`cli/summary.py` が前例）。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: M ・推定
- D35 での扱い: 範囲外: 段階 4 の材料 — コマンドの入口の分割は計画ページ 4 節の分割表の項目 6（APP-4 参照）。

#### A.1 意図された設計（計画から外す候補）
- tools/ が `src/odyssey_fx` の外にあり契約の対象外: D01 §7.1・§10（v2.15・v2.16 の注記）。逆向き（src → tools）は 0 件で守られている。
- composition.py が唯一の構成ルートとして大きい: D01 §7・§7.2、§2.2 規則 7（ポートは構造的に満たし、結線は composition が持つ）。ただし「業務ロジックを持たない」という自己宣言とのずれは ARCH-1。
- 設定パーサー集約ルール（F5c）の `ignore_imports` と `allow_indirect_imports`・警告の許容: D01 §6、決定記録 ADR-0026（pyproject のコメントに明記）。
- app.config の v1/v2（experiment.py と experiment_v2.py）・研究ポリシーの版並存: D13/D18/D24 の方針版。個別の版ファイルを統合しない。
- `evaluation.application.ports` などでの Protocol の再公開: D01 §4（v2.4 の確定記述）。
- `PHASE_*` の二重定義は D01 §4 の「構造を下位で定義し上位が再公開」に近い可能性。経緯は D05/D06 を未確認なので ARCH-5 のこの項目は推定扱い。

#### A.1 テストの守りが薄い箇所
- `app/composition.py` の公開関数: 分割前に公開名と戻り値の型を固定するテスト（tests/integration/app の網羅は未確認）。特に `code_digest`・`env_digest`・`git_state`（識別子に入るもの）。
- 重複定数の等値テスト（ARCH-5）が無い（推定）。
- `app/cli/main.py` の `--help` の既定値の出力（外部仕様）を固定するテスト。
- tools の import 経路（ARCH-4 の改名）は survey 系 1〜3 ファイルのテストの被覆が薄い（full_period_final 2、mt5_platform_crosscheck 1、mt5_single_run_checks 1、oanda_csv_series_check 1）。

#### A.1 調べきれなかったこと
- `code_digest` / `env_digest` が何を読み識別子に入るか（報告 04 の APP-1 で確定）。
- tests/ の個別の被覆（件数・配置だけ。tools/survey が参照する数は集計したが実行はしていない）。
- research/ 配下の中身（種類のみ確認。成績は開いていない）と configs/ の各ファイルの中身。
- 別セッション変更中のスワップ系（ARCH-4・5 の該当箇所）は完了後に再確認が必要。

---

### A.2 静的な数え上げ（src / tools / tests 全体）（調査報告 02、指摘 ID の接頭辞 STAT-）

範囲の形: 調べ方は ruff の追加ルール（`--select` 一時指定・`--no-cache`・直しなし）、`ast` での集計、grep。変更・通信・テスト実行なし。スワップ関連（`tools/ops/swap_ingest/` `tools/ops/swap_discrepancy/`・src の swap 関連）は【SW】印（別セッションの完了後に再確認）。
規模（ファイル数 / 行数 / 500 行超 / 1000 行超 / 2000 行超）: src 249 / 107,721 / 55 / 24 / 11、tools 105 / 47,328 / 32 / 12 / 3、tests 359 / 120,677 / 72 / 10 / 1。最大: `evaluation/adapters/fs_store.py` 5083 行、`tools/ops/research_runner/runner.py` 4750、`evaluation/domain/search.py` 4463、`app/composition.py` 3599、`backtest/engine/loop.py` 3240、`evaluation/adapters/search_report.py` 3132、`strategy/runtime/evaluator.py` 2850。
現行の合否: `ruff check .` 合格。CI は `ruff check .` → `ruff format --check .` → `mypy`（strict。範囲 `src/odyssey_fx` `tests` `tools`）→ `lint-imports` → `pytest`。現行の選択ルールは E,F,I,B,UP のみ。

#### A.2 数え上げの事実（指摘の前提・全件写し）

ruff 追加ルールの件数（src+tools+tests 合計）:

| ルール | 件数 | src / tools / tests | 備考 |
|---|---|---|---|
| RUF001/002/003（全角文字の曖昧さ） | 5404 / 33305 / 9876 | - | 日本語の文面が原因。ノイズ。有効化するなら無効化が前提 |
| TRY003 | 3898 | 3443 / 378 / 77 | 例外メッセージを直書き。ノイズ |
| PLR0913 引数 5 超 | 230 | 125 / 52 / 53 | |
| C901 複雑度 10 超 | 211 | 125 / 85 / 1 | |
| PLR0912 分岐 12 超 | 104 | - | |
| ARG001/002/005 | 99 / 89 / 75 | ARG001 2/1/96、ARG002 1/6/82 | src+tools の実質は 10 件。残りは tests のスタブ引数 |
| RUF100（効いていない noqa） | 93 | - | 未有効ルール（S101/BLE001 など）への noqa（src 66・tools 29・tests 12 と一致） |
| PLR0911 戻り 6 超 | 75 | - | |
| PERF401 | 62 | - | |
| PLR0915 文 50 超 | 57 | 21 / 33 / 3 | |
| N818（例外名の末尾 Error） | 56 | - | |
| RUF022 / PTH201 / SIM300 | 43 / 39 / 26 | - | 機械的な直し |
| ERA001（コメントアウトされたコード） | 3 | 0 / 0 / 3 | 実質ゼロ |
| BLE001 | 2 | src 1 / tools 1 | |
| A002 | 2 | - | |
| PTH（os.path 系） | 約 61 | - | PTH201 39, PTH211 10, PTH105 7 ほか |

上位の場所（src+tools、各 20 件の抜粋）:
- C901: `marketdata/application/refill_validation.py:306 validate_refill` 57、`tools/ops/swap_ingest/checks.py:183 _run_checks` 46【SW】、`tools/survey/mt5_time_survey.py:295 evaluate` 31、`swap_ingest/early_r.py:696 early_r` 30【SW】、`evaluation/domain/search.py:3300 build_variant_outcome` 29、`evaluation/domain/final_validation.py:356 derive_final_window` 28、`evaluation/domain/deflated_downside.py:333` 27、`tools/ops/hypothesis_cards/changes.py:154 parse_change` 27、`search.py:2101 __post_init__` 26。
- PLR0915（文数）: `validate_refill` 166、`_run_checks` 155【SW】、`early_r` 141【SW】、`mt5_time_survey.evaluate` 93、`app/cli/main.py:182 build_parser` 92、`deflated_downside` 92、`oanda_csv_series_check.scan_file` 92、`trade_charts._scene_svg` 92。
- PLR0913（引数）: `backtest/application/run_backtest.py:328 RunBacktest.__init__` 31、`admission/admission.py:177 decide_entry` 21、`engine/loop.py:486 BacktestEngine.__init__` 21、`app/final_validation.py:746 _ledger_values` 17、`mt5_acceptance.py:776 build_mt5_pending` 17、`mt5_api_probe.py:1905 run_sealed_fetch` 17、`swap_ingest/early_r.py:454 _check_report` 15【SW】。
- ARG（src+tools 10 件）: `strategy/catalog/orders/market.py:147` と `protection/level_stop.py:161` の `parameters`（部品の共通の呼び口に合わせた未使用の可能性）、`app/final_run.py:278 facts`、`research_runner/runner.py` の `ctx` 5 件と `detail`。
- ERA: src / tools に 0 件。
- BLE001: `strategy/compiler/validate.py:578`、`tools/survey/mt5_single_run_checks.py:1251`。TRY301（try の中で raise）18 件（`app/candidate_fixation.py`、`app/final_validation.py` ほか）。TRY004 6 件（`app/final_pending.py:43`、`tools/evaluation_checks/generator.py:187` ほか: 型違いに TypeError を使うべき所）。

型と例外:

| 項目 | src | tools | tests |
|---|---|---|---|
| `# type: ignore` | 12（arg-type 9, union-attr 2, operator 1） | 3 | 393（arg-type 180, attr-defined 137, union-attr 18, index 15, operator 10, 他） |
| `cast(` | 0 | 0 | 16 |
| `# noqa` | 66（S101 43, BLE001 11, S603/S607 各 2, 他） | 29（S603 11, S101 9, BLE001 4, S607 4, E501 1） | 12 |
| `except Exception`/`BaseException`/素の except | 18（Exception 12, BaseException 6） | 5 | 2 |
| `pass` だけの except | 5（KeyError 2, ProcessLookupError, OSError, FileNotFoundError） | 1（OSError） | 0 |
| `assert`（実行時の検査） | 51 | - | - |
| `Any` 出現の合計と最大ファイル | `fs_store.py` 59、`marketdata/domain/refill.py` 43、`parquet_store.py` 21、`refill_manifest.py` 16、`app/final_validation.py` 15 | `mt5_api_probe.py` 60、`mt5_time_survey.py` 54、`audit_usdjpy_history.py` 44、`mt5_single_run_checks.py` 34、`full_period_final.py` 34 | `test_search_run.py` 24 ほか（合計 430） |
| `dict/Mapping[str, Any|object]` を引数・戻り値に | `fs_store.py` 45、`refill.py` 28、`parquet_store.py` 13、`final_validation.py` 12、`refill_manifest.py` 12 | `audit_usdjpy_history.py` 29、`mt5_time_survey.py` 27、`mt5_api_probe.py` 25、`research_runner/runner.py` 20、`evaluation_checks/report.py` 19 | `test_config_experiment.py` 13 ほか |

- src の `assert` 51 件のうち 43 件に `# noqa: S101`。多い所: `search.py` 7、`loop.py` 6、`evaluator.py` 6、`validate.py` 5。型の絞り込みか実行時検査かは件ごとの確認が要る（`python -O` で消える）。
- 広い except の場所（src）: `parallel_search.py:210,326,331,569,579`、`final_validation.py:1757,2064`、`final_run.py:353`、`quality_check.py:92`、`sealed_intake.py:202,342`、`violation_judgment.py:157`、`parquet_store.py:758,916`、`quality_access_log_store.py:136`、`acceptance.py:208`、`evaluator.py:1622`、`validate.py:578`。tools: `trade_charts.py:1961`、`swap_discrepancy/stages.py:183,1048`【SW】、`swap_ingest/early_r.py:797`【SW】、`mt5_single_run_checks.py:1251`。BaseException の 6 件は後始末つきで再送出する形が多いと推定（未確認）。

大きさの分布:
- 100 行超の関数: src+tools 89 件、tests 11 件。上位: `validate_refill` 409、`app/cli/main.py build_parser` 385、`early_r` 335【SW】、`_run_checks` 314【SW】、`evaluate_run._build_metrics` 255、`tools/ops/refill_report.render_report` 249、`full_period_final.render_final_summary` 229、`trade_charts._scene_svg` 214、`mt5_time_survey.evaluate` 210、`risk_assessment.assess_entry` 208、`search.build_variant_outcome` 200、`Runner._disk_candidates` 200、`RecordedFinalRunner.run` 195。
- 引数 8 個以上: 86 件（src 49・tools 21・tests 16）。
- ネスト 5 段以上: 55 件（tools 27・src 23・tests 5）。最大: `evaluate_run._parse_cell` 10、`Runner._weekly_counts` 7、`hypothesis_cards/changes._apply_strategy` 7、`full_period_final.coverage_distribution` 7、`mt5_time_survey.current_classification` 7。

命名・規約・残された印:
- 関数名の接頭辞（src / tools）: `require_` 164 / 5、`check_` 89 / 28、`read_` 78 / 38、`load_` 38 / 29、`write_` 46 / 21、`build_` 28 / 20、`parse_` 19 / 16、`create_` 10 / 5、`make_` 2 / 1、`*_payload` 系 107、`serialize` 1、`to_json` 2（tools）。`to_dict` / `as_dict` / `from_mapping` は 0 件。書式変換は `*_payload` / `*_from_payload` に統一済み。`load_`/`read_`/`parse_` は併存（意味の違いは未確認）。
- 言語: docstring は src 3553 件が日本語・英語 2 件。tools 1148 件すべて日本語。コメントは日本語が src 2984 / 英語 122、tools 1489 / 114、tests 3658 / 624。エラーメッセージは marketdata 系が英語、config 系が日本語で混在。
- 出力: `import logging` は全ツリーで 0 件。`print(` は src 0、tools 133、tests 1。
- 時刻・乱数の直接呼び出し（src）: `datetime.now` 11、`now(`（別名）5、`secrets.token_hex` 5、`uuid.uuid4` 2、`os.getpid` 8。場所: `quality_check.py`、`candidate_fixation.py`、`final_validation.py`、`final_validation_records.py`、`violation_judgment.py`、`adoption_review.py`、`composition.py`、`refill_store.py`、`quality_access_log_store.py`、`dukascopy_source.py`、`review_store.py`、`fs_store.py`。すべて `app` と `*/adapters/` で、domain・application・backtest・strategy には 0 件。tools: `datetime.now` 24（`mt5_api_probe.py` 11）、`time.perf_counter` 9、`time.monotonic` 7、`random.Random` 2。
- Path と文字列パス: `str` 型の `*path/*file/*dir` 引数 91 件（`parquet_store.py` 14、`marketdata/application/ports.py` 8、`tests/unit/app/test_composition.py` 8、`runner_ci/records.py` 6、`hypothesis_cards/screening.py` 5）。`os.path` の呼び出しは src+tools でほぼ 0。
- 印: `TODO|FIXME|XXX|HACK|deprecated|obsolete|後で消す` は 0 件。`暫定` 130・`legacy` 124・`互換` 13 は領域の用語（暫定 snapshot `_pending/`、`legacy_merged_csv_v1.yaml`、`LEGACY_HOLDOUT`）で、消し忘れの印ではない。

#### STAT-01 `validate_refill` が 409 行・複雑度 57・文 166
- 場所: src/odyssey_fx/marketdata/application/refill_validation.py:306
- 事実: ruff C901 57（全体最大）・PLR0915 166・関数長 409 行（最長）。
- 調査の提案: 検査の種類ごとの内部関数へ機械的に分ける（1 回の呼び出しの順序と報告の並びを変えない）。分ける前に報告の全行を比較する特性化テストを足す。
- 影響: あり得る（検査の並びや文面が変わると補充の検証報告のバイト列が変わる）
- 同等性の確かめ方: `tests/unit/marketdata/test_refill_validation.py` などの既存テストがあるが、全分岐を踏むかは未確認。足りなければ先に追加。
- 規模・確度: M ・確認済み（数値）／分け方は推定
- D35 での扱い: 範囲外: 段階 5 の材料 — 長い関数の分解は今回やらない（MKT-1 と同じ関数）。

#### STAT-02 巨大関数の上位（src）
- 場所: `build_parser` 385 行（src/odyssey_fx/app/cli/main.py:182）・`_build_metrics` 255（evaluation/application/evaluate_run.py:2130）・`assess_entry` 208（backtest/admission/risk_assessment.py:215）・`build_variant_outcome` 200（evaluation/domain/search.py:3300）・`RecordedFinalRunner.run` 195（app/final_run.py:481）・`derive_final_window` 186（evaluation/domain/final_validation.py:356）
- 事実: 100 行超の関数は src+tools で 89 件。上の 6 件は src の上位。`build_parser` はサブコマンドごとの `add_argument` の列（機械的に分けやすい）。
- 調査の提案: `build_parser` はサブコマンドごとの関数へ（引数定義の順序を保つ）。計算系（`_build_metrics`・`assess_entry`・`build_variant_outcome`）は結果に影響するため、分割より前に特性化テストを確認する。
- 影響: `build_parser` は `--help` の文面と引数順が変わり得る。計算系は数値が変わり得る（Decimal なら順序変更でも不変だが確認が要る）。
- 同等性の確かめ方: `build_parser` は `--help` 全サブコマンド出力の比較が足りない可能性（推定）。計算系は `tests/semantics/` と `tests/golden/`。
- 規模・確度: M（`build_parser`）／L（計算系） ・確認済み（数値）
- D35 での扱い: 範囲外: 段階 5 の材料 — 長い関数の分解。計算系（指標の組み立て・約定の判断）は計画ページ 6 節で触らないもの（数値が変わり得る）でもある。

#### STAT-03 同一本体の補助関数が 3 つの台帳ストアに重複
- 場所: marketdata/adapters/quality_access_log_store.py:107,141、evaluation/adapters/review_store.py:134,148,384、evaluation/adapters/fs_store.py:2634,4458,4567,4582
- 事実: `_lock_text` 11 行×3、`_append_bytes` 10 行×2、`ledger_line_bytes`≡`review_line_bytes`、`_keys` 7 行×2。ast 正規化で本体が一致。ロックの中身（`datetime.now`・`socket.gethostname`・`os.getpid` を JSON 化）と、末尾切り詰め・fsync つきの追記が 3 ストアで同一。文脈の分離（`marketdata.adapters` と `evaluation.adapters` は互いに import 不可: F1a/F1b）が重複の理由と推定。
- 調査の提案: `odyssey_fx.common` に置けるか確認（common は I/O を持つか。import 契約 L1 の最下層）。置けなければ「意図された重複」として据え置く。
- 影響: なし（本体が同一なら）。ロックと台帳のバイト列は不変。
- 同等性の確かめ方: `tests/unit/marketdata/test_quality_access_log.py`・`tests/unit/evaluation/test_write_once.py` が守る。
- 規模・確度: S ・確認済み（本体一致）／置き場の可否は推定
- D35 での扱い: 段階 3 — 台帳のロックと追記の補助を、市場データのパッケージに 1 つ、評価のパッケージに 1 つ置いて共有（決定 3 = A。`common` に置く案は選ばれなかった）。ハッシュの鎖を持つ台帳の符号化そのもの（`ledger_line_bytes` と `review_line_bytes` の符号化）は計画ページ 6 節で触らない。

#### STAT-04 `hashlib.sha256` を直接呼ぶ補助関数が 47 ファイルに分散
- 場所: `_sha256`（11 ファイル・本体 6 種）: app/final_validation.py、`mt5.py` 系 4 ファイル、`time_rules.py`、`tools/ops/run_experiment.py`、`swap_discrepancy/stages.py` ほか 3、`mt5_api_probe.py`（1 MiB ずつ読む版）。`_sha`（8 ファイル・4 種）: `app/candidate_fixation.py` ほか 4（bytes を受ける版）、`normalize.py`（正規化 JSON の版）、`mt5_platform_crosscheck.py`
- 事実: 本体の違い: ファイルが無い時に `""`／例外／`None` を返す版、bytes を受ける版、段階読みの版。直接呼び出しは src 31・tools 42・tests 71。`common/ids.py` に `ContentDigest`（`.sha256(...)` の構築子）がある。
- 調査の提案: 同一本体の群（bytes 版 `_sha`/`_sha256` の 7 ファイル、path 版 4 ファイル）だけを `common`（src 側）と `tools/` の共有モジュール（tools 側）へ集約。無い時の挙動が違う版は触らない。
- 影響: なし（同一本体の群のみ）。無い時の挙動を取り違えると記録の中身が変わる。
- 同等性の確かめ方: 各ファイルを使うテストが既にある（ハッシュ値の比較）。
- 規模・確度: S〜M ・確認済み
- D35 での扱い: 段階 3（ハッシュの補助）— 本体が同一の群だけ。挙動が違う版は統合しない。survey のスクリプト（`mt5_api_probe.py`・`mt5_platform_crosscheck.py` など）は決定 4 で手を入れない。置き場（common に置くか）は市場データ側のハッシュ（MKT-7）と合わせて設計書で決める。

#### STAT-05 `_now` / `_utc` / `_iso` / `_epoch` 型の小さな時刻補助が多数
- 場所: `_now`: src 5 ファイル（`candidate_fixation.py` ほか: `UtcTime(datetime.now(UTC))`）、tools 2 ファイル（文字列版 `run_experiment.py` ほか）。`_utc` 8 ファイル（本体 6 種: 例外メッセージの付け方が違う）。`_iso` 8 ファイル（書式が 6 種: 秒あり/なし・日付のみ）
- 事実: 時刻を直接取得する関数が複数ファイルにあり、テストでは差し替えにくい形（引数の `now` を取る関数と混在）。
- 調査の提案: 同一本体の `_now`（src 5 ファイル）だけ共通化の可否を見る。書式が違う `_iso` は据え置き。
- 影響: なし（書式が同一の群のみ）。書式の取り違えは保存される時刻文字列を変える。
- 同等性の確かめ方: 時刻を固定するテストがあるかは未確認（推定: 一部のみ）
- 規模・確度: S ・確認済み（本体）／効果は推定
- D35 での扱い: 段階 3（現在時刻と乱数 ID の取得）— 本体が同一の `_now` だけ。`_utc`・`_iso` は書式・文面が違うので統合しない。差し替えの有無の確認が先（APP-8）。

#### STAT-06 `_mapping` / `_text` / `_decimal` の検証補助が 6〜14 ファイルに別々の文面で存在
- 場所: `_mapping` 9 ファイル（本体 6 種）、`_text` 14 ファイル（12 種）、`_decimal` 9 ファイル（8 種）。例: `marketdata/domain/refill_manifest.py`・`time_label_correction.py`・`reference.py`（同形で例外型と文面だけ違う）、`tools/ops/swap_discrepancy/config.py`・`swap_ingest/early_r.py`（本体 7 行が同一）【SW】
- 事実: 例外の型（`MarketDataValueError`・`ValueError`・`ConfigError`・`RulesError`・`ChartInputError`）と文面（英語/日本語）がファイルごとに違う。型が違うのは文脈ごとの例外階層による（意図された分離の可能性が高い）。
- 調査の提案: 同一本体が揃う 2 組だけ（`swap_*` の `_mapping`【SW】、`refill_manifest.py` の 2 ファイル）を共通化。例外型が違うものは据え置き。
- 影響: あり得る（共通化で例外の文面・型が変わると、それを検査するテストと利用者向けの文面が変わる）
- 同等性の確かめ方: 文面を検査するテストの有無は未確認
- 規模・確度: S ・推定
- D35 での扱い: 段階 3（読み戻しの検査補助）— 文面と例外型が同じ組だけ。違うものは統合しない（エラーの文面は計画ページ 6 節で触らない）。スワップ側の組は別セッション完了後に再確認。

#### STAT-07 原子的な書き込み・読み込みの補助が `tools/` に別々に存在
- 場所: `tools/ops/swap_ingest/store.py:67 write_atomic`【SW】、`tools/survey/mt5_api_probe.py:1278 _atomic_write`、`_read_json`: `trade_charts.py:699`・`regression_digest.py:194`・`mt5_single_run_checks.py:269`、`fs_store.py:2267 _read_json_object`。`os.replace` 等を使うファイル: src 3・tools 7。`tools/ops/research_runner/` の 4 ファイル（`state.py`・`workers.py`・`runner.py`・`detached.py`）にも `replace` がある。
- 事実: 書き込み・JSON 読みの小補助が別々に実装されている。
- 調査の提案: `tools/` 内の共有の置き場に 1 つへ。まず 4 ファイルの `replace` の使い方を見比べる（未確認）。
- 影響: あり得る（fsync の有無・一時ファイル名・権限が違うと耐障害性と生成物が変わる）
- 同等性の確かめ方: 書き込み中断のテストがあるか未確認（`test_write_once.py` は fs_store 側）
- 規模・確度: M ・推定
- D35 での扱い: 計画に入れない（段階 3 の対象項目に無い。fsync などの差で挙動が変わり得て、本体が同じとは言えない）。

#### STAT-08 テストの補助関数の重複: `tests/` 内で同一本体が 25 組
- 場所: `_promote` 25 行×2（`tests/integration/app/test_experiment_review.py:127` と `test_experiment_review_conversion.py:143`）、`_kill` 19 行×2・`_inject` 17 行×2（`tests/unit/tools/test_research_runner_recovery.py:51,104` と `_disk.py:46`・`_merge.py:70`）、`_not_fetched` 17 行×2、`_replace` 16 行×2（`tests/unit/strategy/test_compiler.py:93,113` と `test_compiler_stage3.py:135,154`）、`_run`/`_call`（`tests/integration/app/test_search_v3_path.py` と `test_search_v5_regimes.py`）、`_call`（`tests/acceptance/conftest.py:121`・`fixtures/acceptance/t02_workspace.py:125`・`fixtures/mt5/workspace.py:122`）、`_relabel`（`tests/fixtures/final_conversion.py:114` と `fixtures/backtest/conversion.py:117`）
- 事実: 同名同本体が `tests/fixtures/` に既に置き場があるのに各ファイルへコピーされている。
- 調査の提案: `tests/fixtures/` の対応モジュールへ移し、各テストは import する。テスト本体は触らない。
- 影響: なし（テストコードのみ）
- 同等性の確かめ方: 移した後のテスト全体の収集と合否。
- 規模・確度: M ・確認済み
- D35 での扱い: 段階 2（テスト補助の同じ本体を共有の置き場へ）。

#### STAT-09 工程ごとのテスト（step5/8/10）が同一本体のまま複製（9 組）
- 場所: `tests/unit/app/test_step{5,8,10}_h*_preregistration.py`・`_v2_preregistration.py`・`_loop_report.py`・`_run_record.py`・`_v2_run_record.py`。同一本体: `test_every_trial_compiles_within_the_complexity_limits` 16 行×3、`test_the_grid_is_the_four_trials_of_d19..` 10 行×3、`test_section_4_carries_no_verdict_values` 16 行×2、`_line_of` 9 行×3、`_load` 6 行×3
- 事実: 工程ごとに同形のファイルが並ぶ（step5 → 8 → 10）。文書番号（D19/D22）だけが違う。過去の工程の記録を守るテストなので、意図された複製の可能性がある（未確認。`docs/design/` を step 番号で grep していない）。
- 調査の提案: 共通の検査本体を 1 つ作り、工程ごとのファイルはパラメータだけにする。ただし「工程ごとに固定する」意図が文書にあるか先に確認。
- 影響: なし（テストのみ）。テスト名が変わると既存の参照（レビュー記録）と合わなくなる。
- 同等性の確かめ方: 統合前後の収集件数と合否が同じことを確認。
- 規模・確度: M ・推定
- D35 での扱い: 要確認: 計画ページ 6 節の「工程ごとに複製されたテスト（過去の記録を守る意図の可能性）」は触らないものに入っている。報告のとおり意図の有無が未確認なので、触らないと確定してよいか。

#### STAT-10 `tests/` の `# type: ignore` が 393 件（`arg-type` 180・`attr-defined` 137）
- 場所: tests 全体（上位ファイルは別途集計していない）
- 事実: src は 12、tools は 3。tests だけが多く、わざと不正な型を渡すテストと、frozen dataclass への代入などが中心と推定。`cast(` は tests に 16。CI の mypy は `tests` にも掛かる（strict）。
- 調査の提案: 件数の多いファイルから、型付きの小さな補助（`tests/fixtures/` の構築関数）で `attr-defined` を減らす。優先度が低い。
- 影響: なし
- 同等性の確かめ方: mypy と pytest が通ること。
- 規模・確度: L ・推定（原因は未確認）
- D35 での扱い: 触らない（計画ページ 6 節「利益が小さい」: テストの中の型検査の除外 393 件）。

#### STAT-11 `except Exception` / `BaseException` が src 18・tools 5、pass だけの except が 6
- 場所: 上の「型と例外」に全件。`app/parallel_search.py`（BaseException 4・Exception 1）、`app/final_validation.py:1757,2064`、`app/sealed_intake.py:202,342`、`parquet_store.py:758,916`、`marketdata/application/asof.py:720,730`（KeyError を pass）、`refill_store.py:219,653`、`tools/ops/run_experiment.py:432`
- 事実: ruff BLE001 が実際に拾うのは 2 件だけ（残りは `# noqa: BLE001` つきで意図が明示済み。src 11・tools 4）。BaseException は子プロセスの後始末の形と推定（未確認）。
- 調査の提案: 変えない（意図が明示済み）。`asof.py` の KeyError の pass と `refill_store.py` の OSError の pass の 3 件だけ、コメントで理由があるか確認する。
- 影響: なし（確認のみ）
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み（場所）／意図は推定
- D35 での扱い: 段階 2 — 広い例外の捕捉の検査規則（BLE001）を src と tools で有効にする。既存の理由つき注記がそのまま規約になり、18 件の中身は変えない（計画ページ 6 節）。ruff が拾う 2 件（`strategy/compiler/validate.py:578`、survey の `mt5_single_run_checks.py:1251`）には注記を足す（survey 側は決定 4 で手を入れないので、規則の適用範囲の扱いは設計書で明記する）。

#### STAT-12 効いていない `# noqa` が 93 件（RUF100）
- 場所: src 66・tools 29・tests 12（S101 55、BLE001 17、S603 16、S607 7 ほか）
- 事実: 選択ルールが E,F,I,B,UP だけなので、`S`（bandit）・`BLE`・`PLC0415` への noqa は現状では何も抑えていない。過去に広いルールで運用していた名残か、将来の有効化に備えたものと推定。
- 調査の提案: 方針を決める。(a) `S101`・`BLE001`・`S603`/`S607` を有効化して noqa を活かす、(b) 全部消す。
- 影響: なし
- 同等性の確かめ方: `ruff check .` が通ること。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2 — 決定 2 = A（広い例外の捕捉と assert の 2 つの規則を製品コードと道具に有効にする。外部コマンドの注記 23 件は残す。注記の追加は 10〜20 件の見込み）。

#### STAT-13 src の `assert` 51 件が実行時の検査を兼ねている可能性
- 場所: `evaluation/domain/search.py` 7、`backtest/engine/loop.py` 6、`strategy/runtime/evaluator.py` 6、`strategy/compiler/validate.py` 5、`marketdata/application/read_readiness.py` 3、`fs_store.py` 3 ほか。43 件に `# noqa: S101`
- 事実: `python -O` で消える。型の絞り込み用か実行時の不変条件かは件ごとの確認が要る（未確認）。
- 調査の提案: 実行時の不変条件のものだけ、既存の例外型へ置き換える。型の絞り込み用は据え置き。
- 影響: あり得る（失敗時の例外の型が AssertionError から変わる）
- 同等性の確かめ方: `pytest.raises(AssertionError)` を使うテストの有無を grep で確認（未実施）
- 規模・確度: S ・推定
- D35 での扱い: 段階 2（assert の検査規則 S101 の有効化。既存の注記を規約として残す）。例外型への置き換えは挙動が変わるので計画に入れない。

#### STAT-14 `evaluation/adapters/fs_store.py` 5083 行（`Any` 59・辞書型の引数 45）
- 場所: src/odyssey_fx/evaluation/adapters/fs_store.py
- 事実: 責務のまとまりが関数名の接頭辞から見える（`*_payload`/`*_from_payload` の書式変換、`reserve_run_directory`/`create_artifact_directory` のディレクトリ管理、`ledger_line_bytes`/`append_trial_ledger_file` の台帳、`experiment_*` と `search_*` の探索記録）。`_lock_text`/`_append_bytes` は STAT-03 の重複元。
- 調査の提案: 書式変換（payload 系）・台帳・ディレクトリ管理の 3 ファイルへ移すだけの分割。公開名は `__init__` で再エクスポートして import 先を変えない。`evaluation.adapters` 内なので F1b に触れない。
- 影響: なし（移すだけ）。保存ファイルのバイト列は不変。
- 同等性の確かめ方: `tests/unit/evaluation/`・`tests/unit/backtest/test_fs_store.py` ほか多数が直接 import。再エクスポートで守る。
- 規模・確度: L ・推定（まとまりは名前からの推定。EVAL-01 で 7 つに精査済み）
- D35 での扱い: 範囲外: 段階 4 の材料 — 分け方は EVAL-01 に詳しい。

#### STAT-15 `evaluation/domain/search.py` 4463 行・`app/composition.py` 3599 行・`backtest/engine/loop.py` 3240 行
- 場所: 同左。`search.py` は C901 の `build_variant_outcome` 29・`__post_init__` 26 を含む。`composition.py` は `reproduce_experiment` 163 行・`_reproduce_search` 151 行。`loop.py` は `BacktestEngine.__init__` 引数 22・`_settle` 146 行・`_fill_entry` 144 行
- 事実: 各ファイルに複数の責務。`search.py` は版（v3/v5 の探索標準）の名前（`_V5_SCOPES` など）を持つ。版の並存は設計で決められている可能性。
- 調査の提案: まず `search.py` の版別の部分と共通部分を設計文書で確認し、計算ロジックには触れず移すだけの分割から。`loop.py` は数値に直結するので最後。
- 影響: 移すだけなら なし。`loop.py` の分割は数値が変わり得るため特性化テスト先行。
- 同等性の確かめ方: `tests/semantics/backtest/` `tests/golden/`
- 規模・確度: L ・推定（分割線は未確認）
- D35 での扱い: 範囲外: 段階 4 の材料。主ループ（`loop.py`）と戦略の実行の本体は計画ページ 6 節で触らない（数値が変わり得る）。

#### STAT-16 未使用の定数・関数（確かめ済みの (a) 件）
- 場所: src: `app/sealed_intake.py:868 refusal_detail`、`marketdata/domain/minute_status.py:55 IMPLEMENTED_STATUS_ORDER`（docstring に名前が出るだけ）、`evaluation/domain/adoption_review.py:1177 needed_capabilities`・`:1183 variants_of`、`evaluation/domain/search.py:1568 _V5_SCOPES`。tools: `evaluation_checks/grid.py:143 _SIDE_EDGE`、`ops/refill_report.py:153 RESULT_LABELS`、`ops/runner_ci/records.py:67 _STRATEGY_KEYS`、`survey/mt5_gap_aggregate.py:77 STRATEGY_TIMEFRAMES`、`survey/mt5_api_probe.py:634 TIME_SURVEY_BASE_REQUESTS`、`survey/oanda_csv_series_check.py:97 CSV_PAIRS`
- 事実: `src/ tools/ tests/ configs/ .github/ pyproject.toml docs/design/` を grep しても定義以外に参照がない（付録 A）。
- 調査の提案: 1 件ずつ削除。ただし `survey/` の単発の調査道具の定数は、再実行の予定があるかを人間に確認。
- 影響: なし（参照がないため）
- 同等性の確かめ方: ruff・mypy・pytest の収集が通ること。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2（未使用の削除）。src 5 件と tools の `_SIDE_EDGE`・`_STRATEGY_KEYS` は削除。survey の 3 件は決定 4 で手を入れない。`RESULT_LABELS`（`refill_report.py`＝補充の報告の道具）も決定 4 の対象と推定。計画ページの「道具 6 件を削除」とは食い違う（要確認は付録 A の表の注を参照）。

#### STAT-17 テスト補助の未使用（報告は 13 件と記載）
- 場所: `tests/integration/app/` の `_isolated_git`（4 ファイル: `test_violation_judgment.py:66`、`test_final_validation.py:76`、`test_candidate_fixation.py:94`、`test_sealed_intake.py:208`）、`tests/unit/test_full_period_final.py:35 _at_root`、`tests/semantics/strategy/test_confirmation_t02_routes.py:699 _replacing`、`tests/fixtures/final_conversion.py:340 copy_tree`、`tests/fixtures/backtest/harness.py:552 compiled_symbol`、定数 `FRIDAY_0900`・`SIGNAL_CLOSE`
- 事実: 付録 A のとおり。`_isolated_git` は 4 ファイルが同名を定義して未使用（fixture 経由の可能性は `pytest` の `usefixtures` を未確認）。上の列挙を数えると 10 件（`_isolated_git` を 4 と数えて）。報告本文の「13 件」と付録 A の表の合計が合わない（計画ページの「テスト 13」は報告本文の数）。
- 調査の提案: fixture でないことを確かめてから削除。
- 影響: なし
- 同等性の確かめ方: テストの収集件数が変わらないこと。
- 規模・確度: S ・確認済み（参照なし）／fixture の可能性は未確認
- D35 での扱い: 段階 2（未使用の削除）。要確認: 件数の食い違い（報告 13 対 列挙 10）と、`_isolated_git` が fixture 経由で使われていないこと。削除の前に件数を数え直す。

#### STAT-18 「テストからだけ使われる」公開関数・クラス・定数が src に 274、tools に 409
- 場所: 件数は名前単位の集計（02_raw/unused2.json の `testonly`）。信頼できる (b) の例: `app/parallel_search.py:106 parse_vm_stat`、`marketdata/application/refill_plan.py:376 hour_chunks`・`:428 reference_hour_for`、`evaluation/domain/deflated_sharpe.py:71 normal_cdf`・`:92 normal_ppf`、`backtest/execution/fill_model.py:64 adverse_fill_excess`・`:73 is_adverse_fill_excessive`、`common/ids.py:146 short_digest`、`strategy/catalog/conditions/logic.py:116 evaluate_all`・`:126 evaluate_any`
- 事実: 名前単位の突き合わせなので、`_inputs`・`_hex` のような一般的な私的名は別ファイルの同名と衝突して誤検出する。上の例は固有名で、実際に tests だけが使う。
- 調査の提案: 削除ではなく、「公開 API かテスト用か」を 1 件ずつ決める作業に回す。計算の部品（`normal_cdf` 等）は計算経路から外れているかの確認が要る。
- 影響: なし（確認のみ）。削除すると tests が落ちる。
- 同等性の確かめ方: —
- 規模・確度: M ・推定
- D35 での扱い: 計画に入れない（削除すると tests が落ちる。公開 API かテスト用かの判断は別件）。

#### STAT-19 import されないモジュールは 0（`__main__.py` 5 つを除く）
- 場所: `src/odyssey_fx/__main__.py` ほか `__main__.py` 5 つ（`python -m` の入口）
- 事実: 全モジュールが src / tools / tests のどこかから import されている。孤立ファイルは無い。
- 調査の提案: 対応不要。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（記録のみ。ファイル単位の削除候補なし）。

#### STAT-20 `tools/` の `main` 29 個・`build_parser` 6〜7 個がそれぞれ別本体
- 場所: `tools/` 30 ファイルが `def main` か `__main__` を持つ。`build_parser` は 7 ファイル（本体 7 種・平均 71 行）
- 事実: 引数の定義は個別。共通化できるのは終了コードの扱いなどの外側だけで、本体は別物。
- 調査の提案: 触らない（CLI の引数と出力は外部仕様）。
- 影響: あり得る（CLI の仕様）
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節: 外部仕様＝コマンドの引数名・終了コードの値・標準出力の文面）。

#### STAT-21 `tools/survey/` の巨大関数と `Any` の多さ（調査用の使い捨て寄り）
- 場所: `mt5_api_probe.py`（2267 行・`Any` 60・`run_sealed_fetch` 184 行・17 引数）、`mt5_time_survey.py`（`evaluate` 210 行・`Any` 54）、`mt5_single_run_checks.py`、`full_period_final.py`（`render_final_summary` 229 行）、`full_period_feasibility.py`（`render_summary` 175 行）
- 事実: `survey/` は工程の調査用。既に終えた調査の道具かは文書で確認が要る（未確認）。
- 調査の提案: 終了済みの道具かを `docs/design/` の対応で確認し、終了済みなら構造を直さず据え置く候補にする。
- 影響: なし
- 同等性の確かめ方: 対応する `tests/unit/test_mt5_*.py` が守る。
- 規模・確度: — ・推定
- D35 での扱い: 決定 4 で手を入れない（`mt5_api_probe.py` は計画ページ 6 節でも触らない。1 ファイルで Windows へ配備するため、割ると配備物のハッシュが変わる）。

#### STAT-22 `tools/ops/research_runner/runner.py` 4750 行・`ctx` 未使用の引数 5 件
- 場所: tools/ops/research_runner/runner.py:991,1101,1118,1765,2830,2910（ARG002）、`_apply_card` C901 24、`_disk_candidates` 200 行、`_weekly_counts` ネスト 7
- 事実: `ctx` の未使用は同じ呼び口（段階ごとのメソッド）に合わせた引数の可能性。`runner_ci/` など周辺に分割済みの例がある。
- 調査の提案: 未使用の `ctx` は呼び口の揃えなので据え置き。ファイル分割は `research_runner/` の既存の分け方（`state.py`・`workers.py`・`lock.py`）に沿って、段階ごとのメソッド群を移す。
- 影響: なし（移すだけ）。実行器は順 11 の運用中のため、動作中の実行器と同時に変えない。
- 同等性の確かめ方: `tests/unit/tools/test_research_runner_*.py`
- 規模・確度: L ・推定
- D35 での扱い: 範囲外: 段階 4 の材料 — 計画ページの分割表の項目 1。

#### STAT-23 戻り値・引数の `dict[str, Any]` が `fs_store.py`・`refill.py` に集中
- 場所: `fs_store.py` 45、`marketdata/domain/refill.py` 28、`parquet_store.py` 13、`app/final_validation.py` 12、`refill_manifest.py` 12。tools: `audit_usdjpy_history.py` 29、`mt5_time_survey.py` 27、`mt5_api_probe.py` 25
- 事実: 保存書式（JSON）の境界で `Any` を使うのは自然。ただし `TypedDict` 化されていない境界の辞書が多い（推定）。
- 調査の提案: `*_from_payload` の入口の型だけを `Mapping[str, object]` に統一（受ける側で検証済み）。内部の辞書は変えない。
- 影響: なし（型注釈のみ）
- 同等性の確かめ方: mypy
- 規模・確度: M ・推定
- D35 での扱い: 計画に入れない（型注釈だけの変更で効果が小さく、保存書式の境界は意図された形）。

#### STAT-24 引数が 5 個超の関数 230 件のうち `RunBacktest.__init__`（32）・`BacktestEngine.__init__`（22）・`decide_entry`（21）が突出
- 場所: backtest/application/run_backtest.py:328、backtest/engine/loop.py:486、backtest/admission/admission.py:177
- 事実: 引数の束が `app/composition.py` で組み立てられ渡される形。設定値の束ねは `dataclass` 化されていない部分がある（推定）。
- 調査の提案: 触るのは「同じ引数の組が 3 か所以上で渡し回されている」ものだけ。まず呼び出し元の数を数える（未実施）。
- 影響: なし（内部の署名）。ただし多数のテストが直接呼ぶ。
- 同等性の確かめ方: `tests/fixtures/backtest/harness.py`（`build_run` 14 引数）の経由で守られる。
- 規模・確度: L ・推定
- D35 での扱い: 計画に入れない（主ループと戦略の実行の本体に触れる署名の変更で、計画ページ 6 節の触らないものに近い。利益も小さい）。

#### STAT-25 英語と日本語の例外メッセージの混在
- 場所: 英語: `marketdata/domain/refill_manifest.py`（`must be a mapping`）、`mt5_csv_source.py`、`evaluate_run.py _text`。日本語: `app/config/*.py`、`quality_access_log` 周辺
- 事実: docstring は 100% 日本語・コメントの英語は約 4〜15%。メッセージだけ層ごとに言語が違う（`must be ...` 対 `〜であること`）。
- 調査の提案: 変えない（例外メッセージは出力の文面で、テストが検査する可能性が高い）。
- 影響: あり（文面）
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み（混在の事実）
- D35 での扱い: 触らない（計画ページ 6 節: エラーと報告の文面、文面の言語）。

#### A.2 意図された設計（計画から外す候補）
- `marketdata.adapters` と `evaluation.adapters` の間の重複（STAT-03）: import 契約 F1a/F1b で adapters は他の文脈から import できない。共通化先が `common` でなければ重複は契約の帰結。決定 3 = A でパッケージ内共有に決まった。
- `tools/` の `main` 29 個・`build_parser` 7 個（STAT-20）: CLI の引数と出力は外部仕様。
- `暫定`・`legacy` の語: 暫定 snapshot（`_pending/`）・`legacy_merged_csv_v1.yaml`・`LEGACY_HOLDOUT` は領域の用語（D03 ほか、決定記録 ADR-0014 が出典）。残された印ではない。
- `__all__` にだけ現れる公開定数・関数（`LEDGER_SCHEMA_VERSION`・`CONSUMPTION_PURPOSE`・`category_lines`・`SnapshotCatalog`・`Alignment`・`sum_sizes`・`Answer`）: 公開 API の宣言か、ポート（`SnapshotCatalog` は D01 §146 の表で定義された契約）。
- 版の並存（`search.py` の v3/v5 など）: 設計文書で版を並べる決まりがあるかは今回 grep していない。

#### A.2 テストの守りが薄い箇所
- 特性化テストが要る候補: `validate_refill`（全分岐を踏むか未確認）、`build_parser`（`--help` の全出力）、`fs_store.py` の書式変換（書式の変更を検出する golden が payload ごとにあるか未確認）、`loop.py`（`tests/golden/` の範囲）。
- src の `assert` 51 件: 失敗時の例外の型を検査するテストがあるか未確認。
- `except Exception`/`BaseException` の後始末（`parallel_search.py`）: 中断時の挙動のテストの有無は未確認。
- `tools/ops/research_runner/` の `replace` 系の書き込み: 中断のテストは未確認。

#### A.2 調べきれなかったこと
- 未使用の判定は名前単位。同名の私的関数が別ファイルにあると「使われている」と誤判定し（selfonly の 2393 件は参照が自ファイル内のみで削除候補ではない）、固有名でない `testonly` は誤検出が混じる。上位 60 件の grep 確認は、`unref` と `stringonly` の全 32 件と `testonly` の固有名 10 件にとどめた。
- 動的参照（`getattr`・設定ファイルの文字列からの登録）は、`ast` の文字列定数の一致と `configs/ .github/ pyproject.toml docs/design/` の grep の範囲でのみ確認。entry points は `pyproject.toml` の `odyssey-fx = odyssey_fx.app.cli.main:main` の 1 つのみ。
- 同名の小さな補助関数 15 組のうち、中身を見比べたのは 10 組（`_sha256` `_sha` `_utc` `_now` `_mapping` `_decimal` `_text` `_iso` `_epoch` `_digest`）。
- `tests` の `type: ignore` 393 件の内訳、`str` 型パス引数の多い所の使い方、`load_`/`read_`/`parse_` の意味の違い、BaseException の再送出の有無は未確認。
- `docs/design/` と `docs/decisions/` の grep は 2 件（STAT-03 の補助関数名・D01 の `SnapshotCatalog`）のみ。
- 【SW】別セッションが変更中: STAT-01 の類似（`swap_ingest/checks.py _run_checks`・`early_r.py early_r`）、STAT-06 の `_mapping`、STAT-07 の `write_atomic`。完了後に再確認が要る。

#### A.2 付録 A（未使用のコードの候補。報告の全件）
分類: (a) どこからも使われない / (b) テストからだけ / (c) 動的・誤検出（`__all__` での公開宣言など）

| 分類 | 場所 | 名前 | 種類 | 根拠 | D35 での扱い |
|---|---|---|---|---|---|
| a | src/odyssey_fx/app/sealed_intake.py:868 | refusal_detail | 関数 | grep で定義のみ | 段階 2（削除） |
| a | src/.../marketdata/domain/minute_status.py:55 | IMPLEMENTED_STATUS_ORDER | 定数 | docstring（:338）に名前が出るだけ | 段階 2（削除。docstring の言及も直す） |
| a | src/.../evaluation/domain/adoption_review.py:1177 | needed_capabilities | 関数 | 定義のみ | 段階 2（削除） |
| a | src/.../evaluation/domain/adoption_review.py:1183 | variants_of | 関数 | 定義のみ | 段階 2（削除） |
| a | src/.../evaluation/domain/search.py:1568 | _V5_SCOPES | 定数 | 定義のみ | 段階 2（削除） |
| a | tools/evaluation_checks/grid.py:143 | _SIDE_EDGE | 定数 | 定義のみ | 段階 2（削除） |
| a | tools/ops/refill_report.py:153 | RESULT_LABELS | 定数 | 定義のみ | 要確認: 補充の報告の道具なら決定 4 で手を入れない。計画ページは道具 6 件を削除とするため食い違い |
| a | tools/ops/runner_ci/records.py:67 | _STRATEGY_KEYS | 定数 | 定義のみ | 段階 2（削除） |
| a | tools/survey/mt5_gap_aggregate.py:77 | STRATEGY_TIMEFRAMES | 定数 | 定義のみ | 決定 4 で手を入れない |
| a | tools/survey/mt5_api_probe.py:634 | TIME_SURVEY_BASE_REQUESTS | 定数 | 定義のみ | 決定 4 で手を入れない（かつ触らない: 計画ページ 6 節） |
| a | tools/survey/oanda_csv_series_check.py:97 | CSV_PAIRS | 定数 | 定義のみ | 決定 4 で手を入れない |
| a | tests/unit/test_full_period_final.py:35 | _at_root | テスト補助 | 定義のみ | 段階 2（削除） |
| a | tests/unit/backtest/test_swap_accrual.py:100 | FRIDAY_0900 | テスト定数 | 定義のみ | 段階 2（削除） |
| a | tests/integration/app/test_violation_judgment.py:66 / test_final_validation.py:76 / test_candidate_fixation.py:94 / test_sealed_intake.py:208 | _isolated_git（4 ファイル） | テスト補助 | 定義のみ（fixture 経由は未確認） | 段階 2（削除。fixture でないことの確認が先） |
| a | tests/integration/strategy/test_strategy_a_trace.py:81 | SIGNAL_CLOSE | テスト定数 | 定義のみ | 段階 2（削除） |
| a | tests/semantics/strategy/test_confirmation_t02_routes.py:699 | _replacing | テスト補助 | 定義のみ | 段階 2（削除） |
| a | tests/fixtures/final_conversion.py:340 | copy_tree | テスト補助 | 定義のみ | 段階 2（削除） |
| a | tests/fixtures/backtest/harness.py:552 | compiled_symbol | テスト補助 | 定義のみ | 段階 2（削除） |
| c | tests/integration/marketdata/test_refill_network.py:17 / test_realdata_experiment.py:32 / tests/architecture/test_gitignore_layout.py:110 | pytestmark | テスト変数 | pytest が読む名前（誤検出） | 計画に入れない（誤検出） |
| c | app/final_validation_records.py:77 | LEDGER_SCHEMA_VERSION | 定数 | `__all__` のみ（公開宣言） | 計画に入れない（公開宣言） |
| c | app/violation_judgment.py:86 | CONSUMPTION_PURPOSE | 定数 | `__all__` のみ | 計画に入れない（公開宣言） |
| c | app/cli/summary.py:374 | category_lines | 関数 | `__all__` のみ（報告 04 では呼び出し 0 で削除候補とも記載） | 要確認: 報告 02 は (c)、報告 04 の APP-10 は削除候補。段階 2 で消すか |
| c | marketdata/domain/timeframe_def.py:54 | Alignment | Protocol | `__all__` のみ | 計画に入れない（公開宣言） |
| c | evaluation/application/ports.py:576 | SnapshotCatalog | ポート | `__all__` と D01 の契約表 | 計画に入れない（設計書が決めた境界） |
| c | tools/ops/research_runner/disk.py:270 | sum_sizes | 関数 | `__all__` のみ | 計画に入れない（公開宣言） |
| c | tools/ops/research_runner/texts.py:365 | Answer | 型 | `__all__` のみ | 計画に入れない（公開宣言） |
| c | tests/fixtures/backtest/conversion.py:94 | AUDJPY | 定数 | 文字列 `"AUDJPY"` 側で使われる（誤検出） | 計画に入れない（誤検出） |
| b（固有名の例） | app/parallel_search.py:106 `parse_vm_stat`、marketdata/application/refill_plan.py:376 `hour_chunks`・:428 `reference_hour_for`、evaluation/domain/deflated_sharpe.py:71 `normal_cdf`・:92 `normal_ppf`、backtest/execution/fill_model.py:64 `adverse_fill_excess`・:73 `is_adverse_fill_excessive`、common/ids.py:146 `short_digest`、strategy/catalog/conditions/logic.py:116 `evaluate_all`・:126 `evaluate_any` | （左に同じ） | 関数 | tests からのみ参照 | 計画に入れない（削除すると tests が落ちる。STAT-18） |

表の注: (a) の件数は src 5・tools 6・tests 10（`_isolated_git` を 4 と数えて）。計画ページ 3 節は「製品 5、道具 6、テスト 13（計 24）」で、テストの数が合わない（STAT-17）。import されないモジュールは `__main__.py` 5 つのみ。

#### A.2 付録 B（重複コード。同一本体 6 行以上・上位。全 36 組は報告の中間ファイルにあり、そちらは消える）

| 行数×組 | 場所 | 名前 | D35 での扱い |
|---|---|---|---|
| 25×2 | tests/integration/app/test_experiment_review{,_conversion}.py | `_promote` | 段階 2（テスト補助の統合） |
| 19×2 | tests/unit/tools/test_research_runner_{recovery,disk}.py | `_kill` | 段階 2 |
| 17×2 | test_research_runner_{recovery,merge}.py | `_inject` | 段階 2 |
| 17×2 | tests/unit/marketdata/test_refill_{validation,bilateral}.py | `_not_fetched` | 段階 2 |
| 16×3 | tests/unit/app/test_step{5,8,10}_*_preregistration.py | `test_every_trial_compiles_within_the_complexity_limits` | 要確認（STAT-09: 工程ごとの複製を守る意図の可能性） |
| 11×3 | src: quality_access_log_store.py:107 / review_store.py:384 / fs_store.py:4567 | `_lock_text` | 段階 3（台帳のロックの補助。パッケージ内共有） |
| 16×2 | tests/unit/strategy/test_compiler{,_stage3}.py | `_replace` | 段階 2 |
| 15×2 | 同上 | `_swap`/`_swap_component` | 段階 2 |
| 14×2 | tests/integration/app/test_search_{v5_regimes,v3_path}.py | `_run` | 段階 2 |
| 10×2 | src: quality_access_log_store.py:141 / fs_store.py:4582 | `_append_bytes` | 段階 3（追記の補助。市場データと評価は別々に 1 つずつ） |
| 10×2 | src: review_store.py:134 / fs_store.py:4458 | `review_line_bytes`/`ledger_line_bytes` | 触らない（計画ページ 6 節: 台帳の符号化）。評価パッケージ内の補助の共有の範囲は設計書で決める |
| 7×2 | src: review_store.py:148 / fs_store.py:2634 | `_keys` | 段階 3（読み戻しの検査補助 4 つ） |
| 7×2 | tools: swap_discrepancy/config.py:149 / swap_ingest/early_r.py:160【SW】 | `_mapping` | 段階 3（本体が同じ。別セッション完了後に再確認） |
| 6×3 | tests: acceptance/conftest.py:121 / fixtures/acceptance/t02_workspace.py:125 / fixtures/mt5/workspace.py:122 | `_call` | 段階 2 |

同名の補助関数（モジュール直下・3 ファイル以上）の定義数（上位）: `main` 31 ファイル（本体 31 種）、`_run` 26（25 種）、`_load` 20（16 種）、`workspace` 17、`_text` 14（12 種）、`_at` 14（12 種）、`_price` 13（2 種。12 ファイルが同一）、`evaluate` 13、`_rows` 13、`_bars` 13、`_sha256` 11（6 種）、`_row` 11、`_record` 11、`_decimal` 9（8 種）、`_mapping` 9（6 種）、`_sha` 8（4 種）、`_utc` 8（6 種）、`_now` 7（2 種。5 ファイルが同一）、`_money` 7（3 種）。
`tests/` 内の補助・fixture の同一本体は 25 組。`test_` 関数で同一本体（6 行以上）が 9 組（工程ごとの複製。STAT-09）。

---

### A.3 評価パッケージ（`src/odyssey_fx/evaluation/`）（調査報告 03、指摘 ID の接頭辞 EVAL-）

範囲の形: 調べ方は静的な読み取りのみ（grep・ast・部分読み）。スワップ関連（`tools/ops/swap_*`）は範囲外。
| 層 | ファイル数 | 行数 | 主な責務 |
|---|---|---|---|
| domain | 21 | 約 14.7k | 研究の規則と判定（search 4463・metrics 1192・adoption_review 1187・final_validation 1024・regimes 984・path 785・experiment 751） |
| application | 9 | 約 7.3k | 1 回の run の評価（evaluate_run 2623）、実験の実行（run_experiment 2265）、ポート定義（ports 702）、最終の再計算、開放門 |
| adapters | 5 | 約 9.7k | 保存と読み戻し（fs_store 5083）、探索のレポート（search_report 3132）、単発のレポート（report 1014）、審査台帳（review_store 499）。fs_store が最下層で他 3 つが import |
契約: L2a（adapters > application > domain）、F1b（adapters は evaluation と app だけが import 可）、F4/F7/F8（他パッケージへの向き）、F5a/F5b（domain と application は pandas/polars/pyarrow/pydantic/yaml/duckdb/numpy 禁止）。ポート 8 本（`ResultRepository` `ExperimentStore` `SegmentPlanner` `BacktestRunner` `SnapshotCatalog` `QualityAccessLog` `HoldoutAccessLog` `DailyBarSource`）と application 内の 2 本（`SearchVariants` `SegmentConfigs`）の実装は、すべて app か marketdata.adapters にある。広い `except Exception`／裸の `except:` は 0 件。`raise KernelValueError` 1113 件で例外の使い方は一貫。

#### EVAL-01 `fs_store.py`（5083 行）は 7 つのまとまりが 1 ファイルに入っている
- 場所: `adapters/fs_store.py` の行範囲:
  A. run の置き場所の規則と書き込み口 357〜1030（`reserve_run_directory`・`FileSystemTraceSink`・`FileSystemResultWriter`・manifest/result の dict 化）
  B. run の manifest/result の読み戻し 1040〜1440、`FileSystemResultRepository` 1444〜1780
  C. 実験の記録票・結末記録の書き出しと読み戻し 1786〜2580（`FileSystemExperimentStore` 含む）
  D. 探索の記録の読み戻し用デコーダ 2577〜4030（全体の 4 割の約 1450 行。`_evaluation_standard_of`・`_condition_result_of`・`_variant_outcome_of`・`_basis_of`・`ledger_entry_of` など）
  E. 探索の記録の書き出し・集計表 4030〜4450
  F. 試行台帳（ハッシュの鎖）の読み書き 4454〜4720、退避（retreat）4724〜4810
  G. 再現の記録 4811〜4880、局面レポートの読み戻し 4880〜5083
- 事実: 外から使われる公開名は app（`composition`・`final_run`・`candidate_fixation`・`final_validation`・`adoption_review`）、`review_store`・`search_report`・`report`、`tools/viewer/trade_charts.py`・`tools/ops/research_runner/adapters.py`、tests 約 20 ファイル。テストが非公開名 `_evaluation_standard_of` `_exact` `_metric_record_of` `_run_config_of` `_search_outcome_of` を直接 import している（`tests/unit/app/test_research_policy_v5_loading.py:32`・`tests/unit/evaluation/test_loss_side_judgement.py:520`・`test_metric_record_duration.py:14`・`tests/unit/backtest/test_run_config_sealed_reads.py:24`）。
- 調査の提案: `adapters/fs_store/` をパッケージにして A〜G を別ファイルへ「移すだけ」。`__init__.py` で今の公開名とテストが使う非公開名 5 つを再 export し、import パスを変えない。デコーダ共通部（`_keys` `_int_of` `_str_of` `_list_of` `_cdigest_of` `_exact` `_READ_ERRORS`）は先頭の 1 ファイルにまとめる。
- 影響: コードの移動だけなら保存物・識別子は変わらない。ただしコードの指紋（パッケージ全 .py の内容のダイジェスト。`common/canonical.py` の `code_digest_hex`、`app/composition.py:689`）はファイルの内容と相対パスに依存するため、リファクタリング後に新しく走らせる run の `run_id` と `run_evaluation_id` は必ず変わる（EVAL-15、APP-1）。
- 同等性の確かめ方: `tests/unit/evaluation/test_result_store.py`（21）・`test_write_once.py`（30）・`test_search_manifest.py`（10）・`test_search_retreat.py`（9）・`tests/integration/app/test_search_v5_regimes.py`。デコーダ群（D）は個別の読み戻し試験が薄い。
- 規模・確度: L（移動のみ・機械的）・確認済み。import 契約: 新しいサブモジュールはすべて `evaluation.adapters` 内なので L2a・F1b・F4/F7/F8 に触れない。F5a は adapters を対象外にしている。`review_store.py:33` と `search_report.py:55` の `from ...adapters.fs_store import` は再 export で温存できる。
- D35 での扱い: 範囲外: 段階 4 の材料 — 計画ページの分割表の項目 2（保存役を 7 つに）。

#### EVAL-02 `domain/search.py`（4463 行）のうち台帳の部分約 850 行は別ファイルにできる
- 場所: `domain/search.py:3614〜4463`（`TrialStartRecord` `TrialRunRecord` `ComparisonBasis` `TrialLedgerEntry` `ledger_line_digest` `TrialLedgerLine` `TrialLedgerBinding` `TrialLedgerDefect` `ledger_defect` `finished_entry` `count_prior_executions` `lineage_of` など）。
- 事実: 台帳以外の塊は、評価基準の型 258〜960（`EvaluationStandard`・`ValidationRule`・各 V5 サブクラス）、探索計画と試行 963〜1300、単位の評価と fold の選定 1294〜2400、判定の関数 2410〜3520（`select_trial` `build_variant_outcome` `build_search_outcome`）。台帳の塊は後ろの判定の関数を使っていない。
- 調査の提案: `domain/trial_ledger.py` へ台帳の塊を移し、`search.py` から再 export する（`TRIAL_LEDGER_SCHEMA_VERSION` を含め名前は変えない）。評価基準の型の塊（約 700 行）も次の候補。
- 影響: なし（移動のみ）。ただしデータクラスの名前・フィールド名・フィールドの順は `digest()`（キーはフィールド名）に入るため、移動中に変えない（EVAL-15）。
- 同等性の確かめ方: `tests/semantics/evaluation/test_trial_ledger_semantics.py`（447 行）・`tests/unit/evaluation/test_search_manifest.py`・`tests/fixtures/evaluation/trial_ledger.py`。
- 規模・確度: M ・確認済み。domain 内の移動なので L2a・F5a/F5b に触れない。
- D35 での扱い: 範囲外: 段階 4 の材料 — 計画ページの分割表の項目 3（試行台帳の約 850 行と評価基準の型の約 700 行）。

#### EVAL-03 `adapters/search_report.py`（3132 行）はレポートの節ごとに割れ、同じ式の複製がある
- 場所: 形: 表示の部品 271〜470、入力の読み込み `_Holdings`/`_LedgerView`/`_Inputs` 476〜700、節ごとの行の生成（`_verdict_lines` 1021・`_reason_lines` 1164・`_fold_lines` 1402・`_aggregate_lines` 1628・`_ledger_lines` 1905・`_spread_lines` 1975・`_neighbour_lines` 2049）、取引の診断 2134〜2650（約 520 行）、局面 2647〜2800、組み立て `build_search_report` 2909〜3010。
- 事実: ① `_is_v5` による分岐が 6 か所（406・1074・1094・1188・1424・1700）。② `_path_annualized`（2360〜2400）の日次資産の組み立て（`equities = [initial]` から `while position < len(points) ...` のループ）は `application/evaluate_run.py:2427 _daily_equities` と同じ処理の複製。③ アダプターの中で `FileSystemResultRepository(root=...)` を作って結果を読み、年率・シャープを再計算している（2381 行付近）。
- 調査の提案: 節ごとのファイル（`search_report/` パッケージ）へ移すだけにする。②は `_daily_equities` を公開の関数にして共用するか、複製をそのまま残して分割のあとで別 PR にする。
- 影響: 移動のみならなし。②を共通化する場合は同じ入力で同じ数列になることの確認が要る（レポートの文面が変わらないこと）。
- 同等性の確かめ方: `tests/semantics/evaluation/test_search_report_semantics.py`（138 行）と `tests/unit/evaluation/test_search_report_display.py`（167 行）は 3132 行に対して薄い。レポート全文のバイト比較の試験（人工データ）を先に足すのが前提。
- 規模・確度: L（分割）・S（②の共通化）・確認済み。すべて adapters 内。
- D35 での扱い: 分割は範囲外: 段階 4 の材料（計画ページの分割表の項目 4）。報告全文を固定するテストは段階 1（項目 2）。要確認: ②の日次資産の組み立ての複製を段階 3 の「本体が同じ重複」に含めるか（数値を作る処理なので、同じ入力で同じ数列になる確認が先）。

#### EVAL-04 型ごとの読み戻し（デコーダ）の部品が 3 か所に同じ形で複製されている
- 場所: `adapters/fs_store.py:2634〜2681`（`_keys` `_int_of` `_str_of` `_list_of` `_cdigest_of` `_wrapped_digest`）と `adapters/review_store.py:148〜185`（`_keys` `_int` `_str` `_list` `_digest` `_wrapped`）。さらに `marketdata/domain/refill_manifest.py:177〜`・`time_label_correction.py:79〜` に同名の別実装がある（範囲外・MKT-3）。
- 事実: `_keys` は完全に同じ本体（キー集合がちょうど `names` かを確かめる）。`_int*` `_str*` `_list*` も同じ検査とメッセージ。`fs_store.py` 内でも `_digest_of`（1040）・`_cdigest_of`（2667）・`_hex_id`（2679）・`_wrapped_digest`（2674）が似た役で並ぶ。`_interval_of`（1060）と `_interval_c`（2684）、`_money_of`（1094）と `_money_c`（3441）、`_policy_ref_of`（1085）と `_policy_ref_c`（3829）、`_close_line_of`（1009）と `_close_line_c`（3635）、`_policy_check_of`（1959）と `_policy_check_c`（3763）、`_policy_check_payload` も、run 側（`_of`、緩い読み）と探索側（`_c`、`_keys` で厳密）で別々に存在する。
- 調査の提案: まず `_keys`/`_int_of`/`_str_of`/`_list_of` の 4 つを 1 か所（`adapters/_decode.py` 等）へ置き、`review_store` も使う。`_of`/`_c` の対は検査の厳しさが違うので統合せず、対の存在をコメントで残す。
- 影響: 4 部品だけなら同じ本体なので影響なし。`_of`/`_c` の対を統合すると読み戻しの許容範囲が変わり得る（キーの過不足を受け入れるか）のでやらない。
- 同等性の確かめ方: `tests/unit/evaluation/test_review_store.py`（9）・`test_result_store.py`・`test_experiment_records.py`。エラー文言を確かめる試験は未確認（部品をそのまま移せば文言は保てる）。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 3（読み戻しの検査補助 4 つ）。`_of`/`_c` の対は触らない（計画ページ 6 節: 厳しい読み方と緩い読み方の関数の対）。

#### EVAL-05 ハッシュの鎖の台帳の読み書きが、試行台帳と審査台帳で並行に 2 組ある
- 場所: 試行台帳 `adapters/fs_store.py:4458〜4665`（`ledger_line_bytes` `_raw_line` `read_trial_ledger_file` `parse_trial_ledger_bytes` `_lock_text` `_append_bytes` `append_trial_ledger_file`）と審査台帳 `adapters/review_store.py:134〜470`（`review_line_bytes` `_raw_line` `read_review_ledger_file` `parse_review_ledger_bytes` `_lock_text` `_sync` `append_review_ledger_file`）。ドメイン側も `domain/search.py:4003 ledger_line_digest` と `domain/adoption_review.py:580` が `digest({"entry": entry, "prev": ...})` を別々に持つ。
- 事実: 行の符号化（`{digest, entry, prev}`＋改行）、1 行の検査（`_raw_line` は 2 つでほぼ同じ。試行台帳側は `digest` の再計算を `_raw_line` の中で行い、審査台帳側は呼び出し側で行う）、ロックの作り方、追記の手順が同じ形。
- 調査の提案: 計画から外す候補。統合すると読み込み検査の順序（D09 §10.12.2 の L1〜L10）と、エラーの文言・失敗の種類（`TrialLedgerDefect` と `ReviewDefect`）が変わり得る。やるなら「行の符号化 `_line_bytes` と `_lock_text`」だけの共通化。
- 影響: 台帳は保存物でハッシュの鎖を持つので、符号化が 1 バイトでも変わると既存の台帳が読めなくなる。
- 同等性の確かめ方: `tests/semantics/evaluation/test_trial_ledger_semantics.py`・`tests/unit/evaluation/test_review_store.py`（166 行）。
- 規模・確度: M ・確認済み（重複の存在）／推定（統合の安全性）
- D35 での扱い: 段階 3 は台帳のロックと追記の補助だけ（評価のパッケージ内で 1 つに共有。決定 3 = A）。ハッシュの鎖を持つ 2 種類の台帳の符号化と検査順は触らない（計画ページ 6 節）。

#### EVAL-06 `_sample_variance` が 2 つあり、数値の文脈が違う。平均・分散の手書きループが 4 か所
- 場所: `domain/deflated_downside.py:266`（`localcontext(kernel_context())` の下でループ）と `domain/deflated_sharpe.py:224`（文脈を作らず `sum(...)` を使う。呼び出し側の文脈に依存）。同様の平均・不偏分散のループが `domain/metrics.py:1006〜1047`（`annualized_sharpe_ratio`）、`domain/metrics.py:1150〜1192`（下側偏差）、`domain/deflated_downside.py:209〜263`（`_ratio`）。`domain/search.py:2496 median_of` と `2510 _median`（本体は同じ処理で検証だけ違う。`_median` は `median_of` からのみ呼ばれる）。
- 事実: `sum()` は初期値 0 から順に足すので、ループと順序は同じ。ただし `deflated_sharpe` の呼び出し元（271 行付近）が `kernel_context()` の下にあるかは未確認。
- 調査の提案: 統計の共通化は「結果に影響」の恐れが最も高い領域。やるなら `_sample_variance` を 1 つにするのではなく、2 つが同じ文脈で呼ばれていること・同じ入力で同じ `Decimal` を返すことを性質テストで確かめてからにする。`_median` の 1 つ化（`median_of` の中に畳む）は安全。
- 影響: あり得る（`Decimal` の桁数・丸めは文脈依存。数値が変わり得る）。
- 同等性の確かめ方: `tests/unit/evaluation/test_deflated_sharpe.py`（167）・`test_deflated_downside.py`（209）・`test_metrics.py`（418）は値を固定しているが、文脈違いの差を検出する入力かは未確認。
- 規模・確度: S（`_median`）・M（分散）・確認済み（重複）／推定（文脈の差）
- D35 での扱い: 触らない（計画ページ 6 節: 分散の計算が 2 つあることの統合。丸めの文脈が違う）。要確認: `_median` を `median_of` に畳む小さな直しを段階 2 に含めるか（計画ページ 6 節は分散だけを挙げており `_median` は明記が無い）。

#### EVAL-07 完全に未使用の公開関数が 2 つ
- 場所: `domain/adoption_review.py:1177 needed_capabilities`、`:1183 variants_of`。
- 事実: `src/ tools/ tests/` の全体の語の出現が定義の 1 回だけ（`__all__` にも入っていない）。ast で `evaluation` 配下の全トップレベル関数・クラスを突き合わせた結果、他に「定義のみ」の項目は無かった。
- 調査の提案: 削除（約 10 行）。
- 影響: なし（`getattr` や文字列での参照が無いことを grep で確認済み）
- 同等性の確かめ方: 既存のテストで十分（呼び元が無い）。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2（未使用の削除）。

#### EVAL-08 `fs_store.py` の例外のタプルが 4 回インラインで複製され、`_READ_ERRORS` と別に存在する
- 場所: `adapters/fs_store.py:1483・1534・1585・1635` の `except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError)`。同じ集合が 2264 行に `_READ_ERRORS` として定義済み（以降の 8 か所で使用）。
- 事実: 定義が使用箇所より後ろにある（関数の中なので動く）。
- 調査の提案: `_READ_ERRORS` をファイルの先頭の定数にして 4 か所を置き換える。
- 影響: なし
- 同等性の確かめ方: `tests/unit/evaluation/test_result_store.py`。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2（小さな直し: 例外の組を定数に）。

#### EVAL-09 `report.py` と `search_report.py` に Markdown の表の部品が複製されている
- 場所: `adapters/report.py:306・310・315`（`_code` `_cell` `_table`）と `adapters/search_report.py:271・275・280`。
- 事実: `_code`・`_cell` は同じ本体。`_table` は `search_report` 側だけヘッダーも `_cell` を通す（`report.py:315〜319` は通さない）。ヘッダーに `|` を含む列名があると出力が違う。小数の表示も `report.py:_ratio_text`（325）と `search_report.py:_fixed`（289）が別の実装（末尾 0 の落とし方などが違う）。
- 調査の提案: `_code`・`_cell` だけを共通にする。`_table` と丸めは文面が変わるので統合しない。
- 影響: `_code`/`_cell` のみなら影響なし。`_table` を統合すると、ヘッダーに特殊文字がある場合にレポートの文面が変わり得る。
- 同等性の確かめ方: `tests/unit/evaluation/test_report_parts.py`（89 行）・`test_search_report_display.py`。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 3（表の部品。`_code`・`_cell` のみ。`_table` と小数の表示は統合しない）。

#### EVAL-10 長い関数の中身が単純な列挙で、分けると読みやすい箇所
- 場所: `application/evaluate_run.py:2130 _build_metrics`（255 行。指標を `make(...)` で 1 つずつ作る）、`domain/search.py:3300 build_variant_outcome`（200 行）、`domain/final_validation.py:356 derive_final_window`（186 行）、`application/run_experiment.py:638 execute_search`（167 行）・`1689 _reproduce_path`（132 行）、`adapters/fs_store.py:2774 _evaluation_standard_of`（129 行。V5 の分岐と入れ子の `_keys`）。
- 事実: 長さのみ（ast 集計）。内容の読みは `_build_metrics` と `_evaluation_standard_of` だけ確認した。
- 調査の提案: 優先度は低い。`_build_metrics` は指標群（取引系・資産系・コスト系）ごとの小関数に分ける案が機械的だが、分割の前に値固定のテストを足すこと。
- 影響: 分け方次第で指標の出力順（`MetricRecord` の並び）が変わり得る（評価結果のダイジェストが変わる）。
- 同等性の確かめ方: `tests/unit/evaluation/test_metrics.py`・`test_metric_set_v4.py`・`tests/golden/evaluation/test_evaluation_golden.py`（120 行）。
- 規模・確度: M ・確認済み（長さ）／推定（分割の有益さ）
- D35 での扱い: 範囲外: 段階 5 の材料。指標の組み立ての長い関数は計画ページ 6 節で触らない（指標の並び順が結果のハッシュに入る）。

#### EVAL-11 台帳の読み直しが追記のたびに全行の検査を繰り返す
- 場所: `adapters/fs_store.py:4599 append_trial_ledger_file`（ロックの下で `read_trial_ledger_file` で全読みして全行を検査し、そのあと `path.read_bytes()` を最大 2 回再読み）、`4524 parse_trial_ledger_bytes`（1 行ごとに `encode` 4 回）、`application/run_experiment.py:934・1010`（`_start_ledger`・`_finish_ledger` が毎回台帳全体を読む）。
- 事実: 台帳は行が増える一方なので追記 1 回あたりの費用が行数に比例する。ただし台帳は試行ごとに数回しか追記しない設計（D09 §10.12）で、高速化の設計書（D26 §1.4）の計測表にも台帳は上がっていない。
- 調査の提案: 計画に入れない（計測で台帳が上位に出たときだけ）。`path.read_bytes()` の 2 回の再読みだけは 1 回にできる（S）。
- 影響: 再読みの削減のみなら影響なし。台帳の検査の省略はロックの下の再検査（D09 §10.12.1 の W2）の意味が変わるので禁止。
- 同等性の確かめ方: `tests/semantics/evaluation/test_trial_ledger_semantics.py`。
- 規模・確度: S ・確認済み（読み取り回数）／推定（影響の小ささ）
- D35 での扱い: 別件（計画ページ 8 節: 記録の書き出しの高速化と同じ扱い。計測が先）。

#### EVAL-12 `_exact` と `_canonical_json` が、読むたび・書くたびに 2 回エンコードする
- 場所: `adapters/fs_store.py:3211 _exact`（型へ直し、`encode(typed)` と `encode(raw)` を比較）、`2629 _canonical_json`、`fs_store.py:2445〜2489` の `write_*` 7 つ。
- 事実: 書き出しで「エンコード → loads → dumps」の 3 段を通すのは、保存形を正規化エンコードと一致させる設計（D02 §9.3、`_exact` のコメント）。計測はしていない。
- 調査の提案: 計画に入れない。保存物・識別子に直結し、`_exact` は読み戻しの検証の要。
- 影響: 変えると保存物のバイト列・検証の挙動が変わる。
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み（形）
- D35 での扱い: 触らない（計画ページ 6 節: 読み戻しのときの再エンコードの一致検査）。

#### EVAL-13 `domain` に近い計算が application と adapters に置かれている
- 場所: `application/evaluate_run.py:2013 union_minutes`・`1995 _history_reset_minutes`・`1739 _build_trades`・`1919 _build_categories`・`2387〜2527`（年率・下側偏差・exposure 等の指標の組み立て）、`adapters/search_report.py:2360 _path_annualized`（EVAL-03）。
- 事実: 層の契約（L2a）には違反していない。ただし純粋な計算が application の私的関数に入り、`tests/unit/evaluation/test_history_reset_minutes.py` が非公開の `_history_reset_minutes` を直接試している。
- 調査の提案: 計画から外す候補。動かすと差分が大きく、利益は小さい。
- 影響: 移動のみなら影響なし。
- 同等性の確かめ方: —
- 規模・確度: M ・推定（構成の好み）
- D35 での扱い: 計画に入れない（構成の好みで利益が小さい）。

#### EVAL-14 `adapters/fs_store.py` の docstring が実際の責務を表していない
- 場所: `adapters/fs_store.py:1〜15`。
- 事実: 冒頭は「`TraceSink` と `ResultWriter` を実装する。判断履歴と結果の保存」と書くが、実際は実験・探索・台帳・局面のすべての保存を含む（EVAL-01）。名前も `fs_store` のまま。
- 調査の提案: EVAL-01 の分割のときに、各ファイルの冒頭に責務を書き直す。単独の変更としては意味が薄い。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（EVAL-01 の分割とセット）。

#### EVAL-15 結果の同等性に関わる識別子・ハッシュの計算箇所の一覧（触ると保存物が変わり得る）
- 場所と入力:
  1. コードの指紋（`common/canonical.py code_digest_hex`、`app/composition.py:689`）: `odyssey_fx` パッケージ全体の `.py` ファイルの相対パスと内容。リファクタリングで 1 ファイルでも動かすと変わる。`run_id`・`run_evaluation_id`（`application/manifest.py:166 digest(...)` の入力に `evaluation_code_digest`）・各記録票の `code_digest` に入る。同等性の試験は `tests/integration/app/test_mt5_run_identity.py` のように「コードのダイジェストを固定」して比べる（D26 §2.3 と同じ手順）。
  2. 実験の識別子 `ExperimentId`（`domain/experiment.py:540〜570`）: `digest(payload)`。payload の `search_plan`・`split`・`evaluation_standard`・`trials` などは dataclass で、`encode` は dataclass のフィールド名をキーにする（`common/canonical.py` 冒頭の規則）。データクラスのフィールド名の変更・追加・型の変更で `experiment_id` が変わる。`conversion_*` は円の実験では項目ごと省く（同ファイルの注釈）ので、省く条件を変えない。
  3. `domain/search.py:998`（`ParameterAxis` の値の重複検査）・`:1197`（`compile_rejections_of`: 文言を入れず `check_id`・区分・場所だけ）・`:4003 ledger_line_digest`（`{entry, prev}`）。
  4. `domain/adoption_review.py:580`（審査台帳の行の digest）。
  5. `application/evaluate_run.py:1102 _result_digest`: 5 表の全行を `evaluation_row_columns` で平坦化した列の辞書の digest。表の列の順序・名前・行の整列キーに依存。`EvaluationTable` の宣言順にも依存（`for table in EvaluationTable`）。
  6. `application/run_experiment.py:864`（局面レポートの `digest(report)`）・`:970`（`search_plan_digest`）。`adapters/search_report.py:1908・2051〜2080・2796` も `digest(plan)`・`digest(assignment)` を比較に使う。
  7. `adapters/fs_store.py`: `json.dumps(..., ensure_ascii=False, indent=2)` は `sort_keys` なし（`:736・748・1713・4063`、`_json_text` は `sort_keys=False` を明記 `:1946`）。manifest・result・評価の記録票のバイト列は dict リテラルのキーの挿入順（`_manifest_payload` 753〜、`_result_payload` 966〜、`_evaluation_payload` 1728〜、`experiment_manifest_payload` 2013〜、`_search_manifest_items` 4034〜）に依存する。キーの順を並べ替える整理をすると保存物のバイト列が変わる。`review_store.py:496` は `sort_keys=True`。
  8. `adapters/fs_store.py:4416`（`trial_units_rows` の `assignment` を `encode(...)` で文字列化）、`4458 ledger_line_bytes`・`:3211 _exact`（再エンコードの一致を要求）。
  9. `adapters/review_store.py:499`: 審査記録の `hashlib.sha256(data)`（`indent=2, sort_keys=True` のテキスト）。
  10. `domain/experiment.py:121 file_sha256`: 本文（UTF-8）の SHA-256。改行や末尾の空白の扱いを変えない。
- 調査の提案: 保存物の同等性の確認は (a) 人工データで run を 1 回走らせた `manifest.json`・`result.json`・評価の表・探索の各記録票を、分割前と分割後でバイト比較する、(b) コードのダイジェストの固定、の 2 本立てにする。
- 影響: 上記のとおり。
- 同等性の確かめ方: 上の (a)(b)
- 規模・確度: — ・確認済み
- D35 での扱い: 計画に入れない（記録。段階 1 の保存物の固定（項目 1・2）と、計画ページ 6 節の触らないもの（JSON の項目の並び順・台帳の符号化）の根拠）。

#### EVAL-16 テストが薄い、またはテストから直接参照が無い製品モジュール
- 場所: `application/final_recompute.py`（519 行）、`adapters/search_report.py`（3132 行）、`adapters/report.py`（1014 行）
- 事実: `final_recompute.py` は `tests/` の中で `evaluation.application.final_recompute` を直接 import する試験が無く、`app/final_run.py` を通る統合試験 `tests/integration/app/test_final_run.py` でのみ動く。`search_report.py` の直接の試験は約 300 行（`test_search_report_display.py` 167・`test_search_report_semantics.py` 138）。`report.py` は `test_report_parts.py`（89）と `test_swap_evaluation.py`。
- 調査の提案: 第 4 節のとおり、分割の前にバイト比較の試験を足す。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み（import 関係）／推定（実効のカバー率は未計測）
- D35 での扱い: 段階 1（報告全文の固定＝項目 2 で `search_report.py`・`report.py` を守る）。`final_recompute.py` の振る舞いの固定は項目 5 にあたり今回は足さない（決定 6 = A）。

#### A.3 意図された設計（計画から外す候補）
- 版ごとの型の並存（`EvaluationStandard`/`EvaluationStandardV5`、`ValidationRule`/`ValidationRuleV5`、`PathRule`/`PathRuleV5`、`PathSummary`/`PathSummaryV5`、`_is_v5`、`_V5_VALIDATION_KEYS`、`_V5_RESULT_KEYS`）: 版 4 以下の記録票の形を変えずに読み戻すため。根拠: D24（研究ポリシー版 5 の設計書）§2.1・§9.3、同 E6。`configs/policies/` に旧版の方針が残り、旧い記録票を読む必要があるため削らない。
- 旧い run manifest/result の読み戻し（`legacy_config_digest_of`、`"run_end" not in raw_config`、明細の無い旧い結果、`_LEGACY_REPLACED_MANIFEST`）: `adapters/fs_store.py:508・1221・1309・1394`。2026-10-21 改訂前の run を読み戻す経路（D07 の 2026-10-21 改訂、仮置き 62）。`tests/unit/evaluation/test_result_store.py` が試している。保存済みの run を読めなくなるので外す。
- ポート 8 本と実装 1 つの構造: `application/ports.py`（D01 の層の規則）。application 内の `SearchVariants`（D26 §3.2 の並列の仕組み）・`SegmentConfigs`（`final_recompute.py:95`）も実装は 1 つずつだが、依存の向きを守るための境界。
- 試行台帳と審査台帳の符号化が別実装: 台帳の符号化・検査順・失敗の種類は D09 §10.12 / D16 の保存物の仕様（EVAL-05）。
- 読み戻しで `_exact`（再エンコードの一致）を強制する: D07 §19.2・D02 §9.3。識別子の再計算の保証。
- `ArtifactAlreadyExists` と「存在すれば書かない」規則: 決定記録 ADR-0006、R4。`require_absent` `reserve_run_directory` `keep_previous_*` の分岐の多さはこの規則の帰結。
- D26 で決めた速度の対策: 記録の書き出しの 2 回の重複を 1 回にする（`FileSystemResultWriter.write` で既に反映済み。`fs_store.py:740〜750`）。

#### A.3 テストの守りが薄い箇所
1. `adapters/fs_store.py` 探索の記録の読み戻し群（行 2577〜4030、約 1450 行）: 往復試験（書き出し → 読み戻し → 同じ値、かつ再エンコードが一致）が型ごとにあるか未確認。`test_search_manifest.py`（10 関数）・`test_experiment_records.py` が一部。型ごとに 1 件ずつ、人工データでの往復試験を足す。
2. `adapters/search_report.py`（3132 行）: 全文のバイト比較（人工データ 1〜2 件。標準・候補・版 4・版 5・失敗の経路）の golden が無い。
3. `adapters/report.py`（1014 行）: `test_report_parts.py`（89 行）が部品のみ。単発のレポート全文の golden を足す。
4. `application/final_recompute.py`（519 行）: 直接の試験が無く、統合試験 `test_final_run.py` のみ。
5. `application/regimes.py`（167 行）・`application/loss_side.py`（301 行）: 直接 import する試験が各 1 ファイル。`domain/regimes.py`（984 行）は `tests/unit/evaluation/test_regimes_*.py` が 4 ファイル。
6. `domain/diagnostics.py`（335 行）・`domain/deflated_sharpe.py`（347 行）・`domain/candidate_fixation.py`（374 行）・`application/holdout_gate.py`（433 行）: tests からの参照が各 2 ファイル。
7. `domain/normal_distribution.py`（144 行）: 試験は `test_normal_distribution.py`（88 行）のみで、`Decimal` の桁・端の値を固定しているかは未確認。
8. `tests/property/evaluation` は探索と分割以外の統計の関数に性質テストが無い。
- 注: `tests/unit/app/test_step*_run_record.py` 系は実データの run の記録を読む試験の可能性があり、中身は開いていない。

#### A.3 調べきれなかったこと
- 各 `test_*.py` が本当に往復・値の固定をしているか（関数名のみ見て内容は開いていない）。実効のカバー率は未計測。
- EVAL-06: `deflated_sharpe.py:271` の呼び出しが `kernel_context()` の下にあるか。
- `application/evaluate_run.py` と `run_experiment.py` の内部の重複（`_reproduce_*` と `_run_*` の対）の中身の比較。
- `domain/regimes.py`・`domain/path.py`・`domain/final_validation.py`・`domain/adoption_review.py` の内部の責務分けは outline のみ。
- 実際の速度（計測しない制約）。台帳の再読み（EVAL-11）の相対的な重さは D26 の計測表からの推測。
- `tools/` からの `fs_store` の非公開名の使用（`search_report`・`report` の `_read_trades` `_trade_diagnosis_rows` `_swap_lines` 等を `tools/viewer/trade_charts.py` などが使っている可能性）。別セッション変更中のスワップに近いため再確認が要る。

---

### A.4 アプリ層（`src/odyssey_fx/app/`）（調査報告 04、指摘 ID の接頭辞 APP-）

範囲の形: ルート直下 18 ファイル約 1.36 万行（composition 3599、final_validation 2311、candidate_fixation 1185、final_run 1114、adoption_review 892、sealed_intake 872 ほか）、config/ 24 ファイル約 0.76 万行（pydantic の設定型 → domain の型への詰め替え。experiment_v2 1536、research_policy 1143）、cli/ 3 ファイル約 0.29 万行（main.py 2400＝argparse + 20 ハンドラ、summary.py 532）。依存の向きは app → evaluation / marketdata / backtest / adapters / common（逆向き無し）。設定パーサー集約ルール（F5c）で app.config だけが pydantic/yaml を直接 import 可。app 内の移動は契約に触れない。

#### APP-1 コードの指紋は odyssey_fx の全 .py の「相対パス + 長さ + バイト列」から決まる。ファイルを割る・移す・コメント 1 字直すだけで値が変わる
- 場所: src/odyssey_fx/app/composition.py:689-692（code_digest）、:330-338（code_version）、:695-716（env_digest）、src/odyssey_fx/common/canonical.py:198-242（code_digest_hex・_source_files）、common/refs.py:203-210
- 事実:
  - `code_digest()` は `odyssey_fx.__file__` の親ディレクトリ配下の `*.py`（`__pycache__` を除く）すべてを、相対パス（POSIX）の順に、`path + \0 + 長さ + \0 + 内容バイト列` で sha256 に入れる。改行・空白の正規化なし。ファイルの移動・改名・分割・コメントや docstring の修正・import の並べ替えのどれでも値が変わる。`tests/` や `tools/` の変更は入らない。
  - 値の行き先: (1) run の識別子（`RunId`）と結果ダイジェスト（ADR-0006、D07 §21.1。tests/unit/tools/test_regression_digest.py の docstring が「コードが変われば run の識別子は必ず変わる」と明記）、(2) 実験の結末記録の `code_digest`、(3) `composition.code_version()`（同じ sha を hex にしたもの）が snapshot の `ConversionRecord.code_version` に入り `identity_payload()` 経由で `SnapshotId` を決める（marketdata/domain/snapshot.py:360-380）、(4) `reproduce`・`review` 系は「現在の code/lock/env のダイジェスト」を保存済みの結末記録と比べ、違えば `ENVIRONMENT_MISMATCH` で再現を実行しない（composition.py:3067-3080、3179 付近）。
  - `env_digest()` は導入済みの配布物の名前と版・Python の版・OS から決まる（`odyssey-trading-research` 自身は除外）。ファイルの構成には依存しない。`lock_digest()` は `uv.lock` のバイト列で、ソースの構成に依存しない。
  - 結論: 「ファイルを割って値が変わらない」道は無い。ソースを 1 バイトでも変えれば、以後の新しい run・snapshot の識別子は全部新しくなり、過去の run の `reproduce` はコード版の不一致で止まる。設計どおり（D02 §9.4）で、「保存される識別子が変わらない」ことは同等性の基準にできない。
  - 同等性の基準として使えるもの: `tools/ops/regression_digest.py`（D06 v1.20 §19.15、CT-18。run の識別子・コード・環境・設定のダイジェストとそれを写した列を除いて評価 5 表と判断履歴表のダイジェストを作る。順 7 の G1 で同じ目的で実績あり）。リファクタ前後の main で同じ設定を 1 本ずつ走らせ、この道具の値が一致することを確かめる。1 本約 25 分（D17）。
  - 試験の側の注意: 固定値の試験は実際の code_digest を使わず `monkeypatch.setattr(composition, "code_digest", ...)` で固定している（tests/unit/tools/test_regression_digest.py:325、tests/integration/app/test_mt5_run_identity.py:141、`env_digest` も同様）。composition をパッケージに割ると、この差し替えは「`composition` 名前空間の名前」にだけ効く。`code_digest()` を呼ぶ関数が別のサブモジュールに移り、そこが `from ... import code_digest` で名前を束縛していると、差し替えが効かず固定値試験が失敗する（または実際のダイジェストで識別子が変わる）。`final_run.py:49-50` は既にその形で名前を束縛している（差し替えの対象外）。
- 調査の提案: composition を割る前に (a) `code_digest`・`env_digest`・`lock_digest`・`code_version`・`now_utc` を差し替え点として 1 モジュールに残し、他は `composition.code_digest()` を属性参照で呼ぶ（またはテスト側の差し替え先を新しい置き場に直す）、(b) 全ソースが変わるので「識別子が変わらない」ではなく regression_digest の一致と、固定値試験が差し替えで通ることを基準にする、と計画に明記する。
- 影響: あり（リファクタリング後の新しい run・snapshot の識別子・結果ダイジェストは必ず別の値になる。計算結果の中身は変わらない）。過去の run の `reproduce` はコード差で拒否される（設計どおり）。
- 同等性の確かめ方: 既存の `tests/unit/tools/test_regression_digest.py`（人工データ）、`tests/integration/app/test_mt5_run_identity.py`（固定値）。足りないもの: 割った後も差し替え点が効くことを確かめる試験は無い。
- 規模・確度: —（方針）・確認済み
- D35 での扱い: 計画に入れない（計画ページ 2 節に前提として反映済み。段階 2・3 でも src を変えるので指紋は変わる。同等性は結果の中身の比較＝実データの前後比較 2 本と、人工データの固定値で確かめる）。

#### APP-2 組み立て役は 7 つのまとまりに割れるが、試験が非公開名と差し替えに直接依存している
- 場所: src/odyssey_fx/app/composition.py（全体）。試験側が使う名前（下の一覧）。
- 事実: ARCH-1 の 7 つのまとまり（受入れ・snapshot 入力・単一 run・実験 run・探索・報告/再現・補充）の分け方は ARCH-1 の行番号のとおり。追加で確かめたこと: (1) 試験は `composition.<名前>` の属性差し替えを約 20 か所持ち、差し替えた名前を同じモジュール内の関数が使う前提で書かれている。分割後は「その名前を使う側の関数がどのモジュールにあるか」で差し替えの効き方が変わる。(2) APP-1 の 5 名に加え、`FileSystemExperimentStore` を 3 つの試験が差し替える（tests/integration/app 配下）ので、`run_experiment` の本体が移ると同時に差し替え先も移す必要がある。
  - 【テストが差し替える・直接参照する名前の一覧】
    - 非公開名の直接参照: `composition._SearchDailyBars`（tests で 4 回）、`_prepare_search`、`_search_wiring`、`_load_work`、`_lineage_request`、`_IntrabarBars`
    - `monkeypatch.setattr(composition, X)` の X: `tick_archive_source`、`write_search_report`、`readable_surface`、`load_research_policy_registry`、`load_refills_for_acceptance`、`_run_use_case`、`FileSystemExperimentStore`、`SnapshotInputs.verified_bars`、`env_digest`、`code_digest`
    - 差し替えの置き場: tests/unit/tools/test_regression_digest.py:325、tests/integration/app/test_mt5_run_identity.py:141（7 ファイル 22 か所と、計画ページ 9 節にまとめてある。計画ページの表では「テストが差し替える 10 個の名前は元の場所に残す」）
  - 参考（EVAL-01 の同種）: `fs_store` の非公開名 5 つ（`_evaluation_standard_of` `_exact` `_metric_record_of` `_run_config_of` `_search_outcome_of`）をテストが直接 import（EVAL-01 参照）。
- 調査の提案: 分割は「移すだけ・公開名は composition に再公開」。再公開だけでは差し替えが効かない名前（上の一覧）は、試験側を新しい置き場に直す変更を同じ PR に含める（試験の変更は機械的）。割る順は依存の少ない順: (g) 補充 → (f) 報告・再現 → (a)(b) 受入れ・snapshot 入力 → (c)(d)(e) run・探索。
- 影響: なし（識別子は APP-1 のとおり別の値になるが、中身は同じ）。
- 同等性の確かめ方: tests/unit/app/test_composition.py（222 行・8 件と薄い）、tests/integration/app/test_search_*.py、test_mt5_run_identity.py、test_experiment_commands.py。足りない: composition の公開名の一覧を固定する試験。
- 規模・確度: L ・確認済み（grep）
- D35 での扱い: 範囲外: 段階 4 の材料（上の一覧は分割時の必須の入力として保存）。

#### APP-3 終了コードの定数が 3 か所に別々に定義されている（値の意味も部分的に食い違う）
- 場所: src/odyssey_fx/app/cli/main.py:148-166（`_EXIT_OK`〜`_EXIT_EXECUTION_LOCKED`、0・1・2・3・4・5・6・7・8・10）、src/odyssey_fx/app/final_validation.py:196-204（`EXIT_OK` 0・`EXIT_FAILED` 1・`EXIT_READ_ERROR` 2・`EXIT_REFUSED` 7・`EXIT_GATE_REFUSED` 8・`EXIT_FAILED_AFTER_CONSUMPTION` 9）、src/odyssey_fx/app/candidate_fixation.py:163-170（`EXIT_OK` 0・1・2・`EXIT_REFUSED` 7・`EXIT_DEFERRED` 8）
- 事実: 同じ名前 `EXIT_REFUSED` が final_validation では 7（最終検証の拒否）、cli/main.py の `_EXIT_REFUSED` は 5（experiment run の拒否）で意味が違う。7・8 は採用審査では「進めない・保留」（main.py:161-162）、最終検証では「拒否・関所の拒否」、fix では「拒否・保留」。番号はコマンドごとの表（D07 §21.3、D09 §9.10.7、D16 §11.2）で、一覧が無く、CLI は final/fixation の定数を `final.EXIT_*` で参照し main.py の `_EXIT_*` と混在している。
- 調査の提案: 値は変えない。コマンドごとの終了コード表（コマンド → 値 → 意味）を cli 側の 1 か所（例 `cli/exit_codes.py`）にまとめ、final_validation・candidate_fixation の定数はそこから import する（または現状維持で表だけを docstring に集約）。
- 影響: なし（値は同じに保つ）。終了コードは外部仕様なので、値の取り違えを防ぐ試験が前提。
- 同等性の確かめ方: 終了コードを直接見る試験はある（tests/integration/app/test_final_validation.py 等）が、全コマンドの表を固定する試験は無い（足す。人工データでよい）。
- 規模・確度: S〜M ・確認済み
- D35 での扱い: 段階 1（項目 3: コマンドの終了コードの表の固定）→ 段階 3（終了コードの定数を 1 か所に。値は変えない）。同名の `EXIT_REFUSED`（7 と 5）は取り違えやすいので、改名するかは設計書で決める（要確認ではなく段階 2 の「同じ名前で意味が違うものの改名」の候補）。

#### APP-4 cli/main.py（2400 行）は引数定義・設定の読込・組み立て・出力が混ざり、20 のハンドラが同じ形を繰り返す
- 場所: src/odyssey_fx/app/cli/main.py:182-850（パーサー定義 約 670 行）、:887-2320（ハンドラ 約 1400 行）、:2344-2397（main）
- 事実:
  - サブコマンド（ハンドラ辞書 `handlers` のキー、main.py:2354-2375）: data {accept, accept-mt5（`--sealed` で `_run_accept_mt5_sealed` へ分岐）, verify-raw-mt5, classify, approve, refill {plan, fetch, finalize}}、run、evaluate、experiment {run, report, ledger, review, reproduce, final-validate, fix, fix-check（`_run_experiment_fix` を共用）, fix-show}、gate judge-violation。計 20 キー。
  - 形は共通: `args` → パス組み立て（`args.repo_root` が 47 回、`Path(...)` の既定が 14 か所）→ 設定の読込 → `composition.*` 呼び出し → `out.line(...)` で整形 → 数値の終了コード。`sys.stderr.write(f"失敗: ...")`（10 か所）、`_notice` が繰り返される。
  - エラー処理は `main()` の 1 か所に集約（:2377-2397）: `TrialLedgerStop`・`ParallelVariantsFailed` → 標準エラー「失敗: …」・1、`ExecutionLocked` → 「拒否: …」・10、`ConfigError/KernelValueError/FileNotFoundError/ValueError` → 「失敗: …」・1（ただし group が experiment の `ConfigError` は 2）。ハンドラ側の個別 `except` は 13 か所（`QualityCheckRefused` 4、`HoldoutAccessLogStop`・`ViolationJudgmentStopped`・`ArtifactBindingMismatch`・`ReviewNotRecorded` 各 1 ほか）。広い `except Exception` は cli には無い。
  - ハンドラは `repo_root`・`snapshots`・`out` の既定の組み立てを各自で書いている。`configs/...`・`data/...` の既定パスの文字列が 14 か所（main.py:201,371,756,774,780,786,828,834,840,1495 ほか。ARCH-11 と同じ）。
- 調査の提案: 外部仕様を変えないまま、(a) `cli/` を `parser.py`（build_parser と `_add_*`）・`commands/<group>.py`（ハンドラ）・`main.py`（辞書と `main()`）に機械的に分ける、(b) 既定のパスと終了コードを定数に寄せる（APP-3）。ハンドラ内の共通化は文面を変えやすいので、まず移動だけ。
- 影響: なし（移動のみ）。ヘルプ文・引数名・終了コード・標準出力の文面は変えない。
- 同等性の確かめ方: 引数名と help の全体を固定する試験が無い（`tests/unit/app/test_cli_run_evaluate.py` が `build_parser` を一部使うだけ）。先に `build_parser()` の全サブコマンドの引数名・既定値・必須性を JSON 化して固定する試験（人工）を足す。
- 規模・確度: M〜L ・確認済み
- D35 での扱い: 分割は範囲外: 段階 4 の材料（計画ページの分割表の項目 6）。コマンドの引数名・既定値・説明文の固定は段階 1（項目 3）。

#### APP-5 CLI の「変えてはいけない外部仕様」の一覧（計画の凍結リスト）
- 場所: src/odyssey_fx/app/cli/main.py 全体、final_validation.py:196-204、candidate_fixation.py:163-170
- 事実: 次の面は外部仕様（実験の記録票・実行器 tools/ops/research_runner・運用手順が読む）なので固定する。
  1. サブコマンドと引数名: APP-4 の 20 キーと各 `add_argument`（`--snapshots` `--out` `--repo-root` `--experiment` `--experiment-dir` `--execution` `--variant-mode` `--dry-run` `--resume` `--close-failed` `--withdraw` `--by` `--symbols` `--sealed` ほか）。
  2. 終了コード: 0 成功、1 失敗、2 読込の誤り（experiment のみ。`evaluate` の保存結果が読めない場合も）、3 方針で拒否（experiment run の結末）、4 事後検査の不合格、5 拒否（experiment run）、6 再現できず、7 審査で進めない／最終検証・fix の拒否、8 保留／関所の拒否、9 消費後の失敗（最終検証）、10 実行の印のロックで拒否。実行器は 10 を「run の失敗に数えない」（D25 仮置き 36）。
  3. 標準出力の文面の核: `experiment run` の「実験: 名 v版」「記録票の識別子（experiment_id）: …」「実行の識別子（run_id）: …」「結果のダイジェスト（result_digest）: …」「別プロセスで再現するには `odyssey-fx experiment reproduce …` を実行すること」、final-validate の「理由: …」「詳細: …」「終了コード: N」、標準エラーの「失敗: …」「拒否: …」。tools（実行器・viewer）が文面や識別子の行を読むかは別の調査の範囲（`tools/ops/research_runner` を grep して確かめること）。
  4. 保存される成果物の書式・ハッシュ・識別子（APP-1 のとおり識別子は構成変更で変わるが、算出式は変えない）。
- 調査の提案: この一覧を先に特性試験にする（APP-4 の同等性の欄）。
- 影響: なし（固定する側）。
- 同等性の確かめ方: 現在は一部のコマンドだけ。tests/integration/app/test_data_cli.py は終了コード中心（出力の文面の assert は 0 件）、test_experiment_review.py は文面と終了コードの両方（12 件）、test_final_validation.py・test_candidate_fixation.py は両方。
- 規模・確度: M（試験の追加）・確認済み
- D35 での扱い: 段階 1（項目 3）。コマンドの引数名・終了コードの値・標準出力の文面そのものは触らない（計画ページ 6 節: 外部仕様）。

#### APP-6 最終 run が組み立て役の非公開名 6 つを import し、最終検証・候補固定が最終 run を遅延 import している
- 場所: src/odyssey_fx/app/final_run.py:39-50（`_original_root` `_require_matching_calendar` `_run_use_case` `_RunPlan` `_tampering` `_unit_run_config` と `code_digest`・`env_digest`）、final_validation.py:909、candidate_fixation.py:1021
- 事実: ARCH-2 のとおり。追加の確認: final_run は `from composition import code_digest, env_digest` と名前で束縛しているので、tests が `composition.code_digest` を差し替えても final_run には効かない（APP-1 の落とし穴の既存例。final_run の試験は別の固定の仕方をしているはず。未確認）。
- 調査の提案: ARCH-2 のとおり。分割時に `_run_plan` 系を `_` 無しの内部モジュールへ。
- 影響: なし
- 同等性の確かめ方: tests/integration/app/test_final_run.py（7 件）・test_final_validation.py（52 件）
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（ARCH-2 と同じ）。

#### APP-7 final_validation.py（2311 行）は手順・表示・台帳の行・記録の組み立て（JSON の dict）が 1 ファイルに入っている
- 場所: src/odyssey_fx/app/final_validation.py の節（`# ---` の見出し: 候補の事実 L301、最終検証の run L452、origin の記録 L513、表示 L694、台帳の行 L743、手順 L818〜、記録 L2143-2311）
- 事実: 割れる単位は (1) 候補の事実の読込（L301-450 `ExperimentCandidates` など）、(2) origin の既定ブランチ上の記録の読込（L513-690）、(3) 手順（`final_validate`・`_final_validate`・`_resume`・`_eligibility`・`_consume`・`_publish_and_evaluate`、L818-2130）、(4) 記録の書式（`_permit_payload`・`_record_payload`・`_condition_payload`・`_interval_payload`・`_v5_variant_payload`・`_report_text`、L1907-2311。`dict[str, Any]` を返す。15 か所）。(4) は保存される JSON の書式そのもの（外部仕様）。広い `except Exception`（`# noqa: BLE001`）が 2 か所（L1757 能力検査、L2064 段 5 の失敗を状態 C に倒す）あるが、どちらも理由つきの意図的な倒し方。`_covers`（L697）は半開区間の包含で、marketdata/common に区間同士の包含は見当たらず重複とは言えない。
- 調査の提案: (3) を残し、(1)(2)(4) を `final_validation_*.py` に移す（既に `final_validation_records.py` 382 行がある。そこへ (4) を寄せる）。(4) は移動の前後で生成される JSON のバイト列を比べる試験を先に足す。
- 影響: あり得る（(4) の移動で dict の鍵の順・文字列化が変わると保存物のバイト列が変わる）。移動のみなら無し。
- 同等性の確かめ方: tests/integration/app/test_final_validation.py（52 件）が記録の中身を見ているが、バイト列の固定かは未確認 → 先に確認。
- 規模・確度: M ・確認済み（構成）／推定（バイト列の固定の有無）
- D35 での扱い: 分割は範囲外: 段階 4 の材料（計画ページの分割表の項目 7）。最終検証と採用審査の記録を固定するテストは段階 1（項目 4）。

#### APP-8 同じ小道具の複製（現在時刻・乱数 ID・sha256・パスの組み立て）が app 内に散らばる
- 場所: `_now()` が quality_check.py:53・final_validation.py:735・candidate_fixation.py:263・violation_judgment.py:138 の 4 つ（本文は `UtcTime(datetime.now(UTC))` で同一）、composition.py:320 の `now_utc()` が 5 つ目。`_new_id()`（`secrets.token_hex(16)`）が quality_check.py:57・final_validation.py:739・violation_judgment.py:142 の 3 つ。sha256 の小関数が final_validation.py:340（`_sha256(path)`、無ければ ""）・mt5.py:95・candidate_fixation.py:267（`_sha(bytes)`）。
- 事実: 本文は同一か同等。ただしテストが各モジュールの `_now`／`_new_id` を差し替えているか未確認（`_now` を試験が差し替えていれば移動できない）。
- 調査の提案: `app/_clock.py`（`now_utc`・`new_id`）に寄せる。差し替えの有無を先に確認。
- 影響: なし
- 同等性の確かめ方: 既存の各モジュールの試験。差し替えの名前の確認が先。
- 規模・確度: S ・確認済み（本文）／推定（差し替えの有無）
- D35 での扱い: 段階 3（現在時刻と乱数 ID の取得。ハッシュの補助は STAT-04 とあわせて、無い時の挙動が同じ版だけ）。

#### APP-9 実験の設定の書式 v1（schema_version 1）を読む経路は 1 つの YAML のためだけに残っている
- 場所: src/odyssey_fx/app/config/experiment.py（592 行）、cli/main.py:1624-1760（`_load_run_configs` の v1 分岐 L1644、`_run_run`・`_run_evaluate`・`_with_declaration_record`）、composition.py:38（`ExperimentConfig, RunBody`）
- 事実: `configs/experiments/` の 31 ファイル中、`schema_version: 1` は `strategy_a_t01.yaml` の 1 つだけで、残り 30 は v2。`load_experiment`（v1 の読込）の呼び出しは cli/main.py:1678 のみ。ただし experiment.py の `RunBody` などの型は v2 も共用している（experiment_v2.py:58 が import）ので、ファイル全体は消せない。`run`／`evaluate` は外部仕様（引数名は固定）。
- 調査の提案: 削除ではなく計画から外す候補。v1 は D07 §18.5 が「v2 には仮説と研究ポリシーの参照がある、v1 には無い」と区別している意図された並存。やるなら設計変更なので人間に確認（要決定）。
- 影響: あり（`run` の v1 入力の拒否に変わる）。
- 同等性の確かめ方: tests/unit/app/test_cli_run_evaluate.py（13 件）、test_config_experiment.py。
- 規模・確度: M ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節: 実験設定の書式 1 と 2 の並存）。

#### APP-10 未使用・試験からだけ使われる公開関数
- 場所と事実（`src/ tools/ tests/ configs/ .github/ pyproject.toml` を grep。動的参照・エントリポイントの文字列参照は無い）:
  - 完全に未使用: `sealed_intake.refusal_detail`（L868。docstring のみ。呼び出し 0）、`cli/summary.py:category_lines`（L374。`__all__` にあるが呼び出し 0）。
  - 試験からだけ使われる: `mt5.check_calendar_derivation`（L196）、`composition.search_variant_work`（L2483。`reproduce_variant_work` は composition.py:3258 から使われる）、`parallel_search.start_child`・`parse_vm_stat`、`config.forward_validation.candidate_fix_path`。
  - `*_SCHEMA_VERSION` 定数（calendars・datasources・decisions・refill・symbols の 6 個）は定義と `require_schema_version` への 1 回の使用だけ（未使用ではない）。
- 調査の提案: `refusal_detail`・`category_lines` は削除の候補（行数は少ない。`__all__` からも外す）。試験専用の関数は、試験が検証したい対象の公開 API なので残してよい。
- 影響: なし
- 同等性の確かめ方: grep と ruff（F401・未使用）。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2（`refusal_detail`・`category_lines` の削除。`category_lines` は報告 02 では「`__all__` のみの公開宣言（c）」とされており分類が割れる → 要確認として付録 A の表に記載）。試験専用の関数は削除しない。

#### APP-11 config/ の小道具の複製（列挙型の変換・UTC の読み・秒の読み）
- 場所: `_member`（列挙型の文字列→型）が config/research_policy.py:477・config/forward_validation.py:210・config/adoption_review.py:141 の 3 つ。`_utc`（UTC の時刻の読み）が research_policy.py:506 と forward_validation.py:252 の 2 つ。`_seconds`（research_policy.py:486）は scalars の `parse_duration`（scalars.py:51）と役割が近いが `positive` 引数つきで別物。
- 事実: `_utc` はエラーの文面が違う（research_policy 版: `"{label}: UTC の時刻として読めない: {exc}"`、forward_validation 版: `"{label}: {exc}"`）。`_member` の型引数が型の列挙（forward_validation は 10 型、adoption_review は 5 型の制約つき）で、ConfigError の文面も確かめる必要がある。
- 調査の提案: 文面を揃えると外部仕様（エラー文）が変わるので、`config/scalars.py` に「文面の接頭辞を引数で受ける」共通版を作るか、見送る。得るものは約 40 行で小さい。
- 影響: あり得る（ConfigError の文面）
- 同等性の確かめ方: tests/unit/app/test_config_*.py の文面 assert（件数は未確認）
- 規模・確度: S ・確認済み（本文）
- D35 での扱い: 計画に入れない（エラーの文面が違い、統合すると外部仕様が変わる。得るものも小さい）。

#### APP-12 research_policy.py の版ごとの詰め替え（v1〜v5）は意図されたもの。ただし版 4 の 2 関数と版 3 の 2 関数は形が並行
- 場所: config/research_policy.py:596-693（`_basis_of`/`_basis_v4_of`、`_comparison_basis_of`/`_comparison_basis_v4_of`）、:421-441（`_ResearchPolicyV1Model`〜`V5Model` の継承）
- 事実: v3 は通貨が 1 本の固定コスト（`FixedComparisonBasis`）、v4 以降は通貨ごと（`PerSymbolComparisonBasis`）。共通の欄（account・risk_policy）は v3/v4 で同じ 3 行を複製している（約 10 行）。登録簿（configs/policies/research/registry.yaml）は「要素は書き換えも削除もしない」と明記なので、版 1〜5 の読込コードは捨てられない。
- 調査の提案: 共通の欄だけを小関数に出す程度に留め、版の並存は意図された設計として残す。
- 影響: なし（文面を保てば）
- 同等性の確かめ方: tests/unit/app/test_research_policy_v3_file.py・v4_file・v5_file・v5_loading。
- 規模・確度: S ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節: 研究の方針の版 1〜5 の並存）。

#### APP-13 config/ のうち読み手のコードはあるが、試験が直接触れていないモジュール
- 場所: config/strategy_parts.py（310 行）、config/mt5_datasource.py（103 行）、config/models.py（69 行）、app/candidate_fix_records.py（159 行）
- 事実: tests 全体で名前（`strategy_parts`・`mt5_datasource`・`candidate_fix_records`）が出現しない。ただしいずれも他の読込を通して間接的に使われる。直接の単体試験が無い。
- 調査の提案: 割る・動かす前に、読込の特性試験（人工の YAML → 得られた型の等価）を足す。
- 影響: なし
- 同等性の確かめ方: 間接的には tests/unit/app/test_config_files.py（configs/ の実ファイルを読む）などが守る。
- 規模・確度: S〜M（試験）・確認済み（grep の出現の有無）
- D35 での扱い: 計画に入れない（段階 1 の表に該当項目が無い。割る・動かす予定のモジュールでもない）。

#### APP-14 configs/ の YAML と読み込みコードの対応
- 場所と事実（ファイル名で grep。実験の YAML は CLI 引数・実行器の組み立てで渡すため、名前の参照が無いこと = 不要ではない）:
  - ファイル名の参照が 0 件: configs/calendars/classification_fx_ny17_v4.yaml、configs/policies/forward_validation/forward_validation_v1.yaml（登録簿経由で版を探すので名前は出ない可能性）、configs/experiments の 9 ファイル（c_a20261125_channel_trail_long_gbpjpy（無印・_v2・_v3）、c_h20261117_daily_up_dip_turn_usdjpy（無印・_v2）、strategy_a_eurusd_mt5_candidate_v2、strategy_a_eurusd_mt5_standard_v2、strategy_b_eurusd_mt5_candidate_v2、strategy_b_eurusd_mt5_standard_v2）。実験の YAML は過去の run の記録票が指す設定の控えで、削除すると過去の実験の再現が止まる可能性が高い。
  - classification_fx_ny17_v4.yaml は tests が v2・v3 だけを読む。v4 を読む本番のコードがあるか未確認（tools/ や runner の動的組み立てを要確認）。
  - 版の並存で「現在も使われる」: 研究ポリシー v1〜v5 が登録簿にあり現行は v5。experiments は v2 形式が 30、v1 が 1（APP-9）。データソースは legacy_merged_csv_v1〜v3（cli の既定は v1・説明は v2/v3 を指す）と oanda_mt5_m1_v1・verified_raw。
  - 時刻規則表・数え方の規則は `docs/design/` 配下の YAML を製品コードが読む（mt5.py:69,72、mt5_run.py:58、research_raw_verify.py:88-89、final_validation.py:212）。設定が configs/ と docs/design/ の 2 か所に分かれている（意図は D03 §15 / 決定記録で未確認）。
- 調査の提案: YAML の削除は計画に入れない。docs/design/ の YAML を configs/ に寄せるのは外部仕様（パス）の変更なので「やらない」。
- 影響: 削除すれば あり。
- 同等性の確かめ方: n/a
- 規模・確度: — ・推定（名前の grep のみ。動的な参照は実行器の調査で確認）
- D35 での扱い: 触らない（計画ページ 6 節: configs/ と設計書の下の設定ファイルの場所。過去の記録の再現のため）。

#### APP-15 遅延 import（関数内 import）の app 内の内訳と、組み立て役 ↔ 最終 run の循環
- 場所: cli/main.py に多数（ARCH-7 の 18 件。サブコマンドごとに関所・最終検証を読まないための意図。main.py:2022-2030 の注記）、final_validation.py:909 ほか、candidate_fixation.py:1021
- 事実: cli の遅延 import は試験（tests/integration/app/test_search_run.py の test_8）が「import で関所を読まない」ことを固定している。普通の import に戻すとこの試験が落ちる。つまり意図された遅延。composition ↔ final_run の循環は APP-6 で解ける。
- 調査の提案: cli の遅延 import は残す。APP-6 で構造を解いた後に final_validation・candidate_fixation の 2 件を普通の import に戻す。mt5.py の標準ライブラリ `datetime` の関数内 import（ARCH-7）は普通の import へ。
- 影響: なし
- 同等性の確かめ方: tests/integration/app/test_search_run.py（test_8）
- 規模・確度: S ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節: コマンドの入口の関数内 import）。final_validation・candidate_fixation の 2 件は範囲外: 段階 4 の材料（APP-6 の分割が前提）。`mt5.py` の 1 件は要確認（ARCH-7 と同じ）。

#### APP-16 広い except と型の弱い箇所は少なく、理由つきで意図的
- 場所: `except Exception`（`# noqa: BLE001` つき）: final_run.py:353、final_validation.py:1757・2064、violation_judgment.py:157、sealed_intake.py:202・342、parallel_search.py:569。`except BaseException`: parallel_search.py:210・326・331・579、quality_check.py:92。
- 事実: どれも「失敗を確かめられない／能力検査の不合格／状態を導けない」に倒す、または子プロセスから例外の型と文言を親へ返す（parallel_search の E4・E13）ためのコメントがある。quality_check.py:92 と parallel_search.py:210・579 の `BaseException` は後始末のあとで再送出する形か未確認（確度: 推定）。`dict[str, Any]`／`Mapping[str, Any]` は final_validation 15・final_validation_records 7・experiment_v2 7・composition 1 など（保存される JSON と YAML の素の dict）。
- 調査の提案: 計画に入れない（意図的）。`BaseException` 5 か所の再送出だけ別途確認。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: S ・推定
- D35 での扱い: 触らない（計画ページ 6 節: 理由つきの広い例外の捕捉 18 件。決定 2 = A の検査規則は既存の注記を規約にするだけ）。

#### APP-17 設定の既定値がコードと YAML の両方にある
- 場所: 既定パス: cli/main.py の `configs/datasources/legacy_merged_csv_v1.yaml`・`configs/calendars/timeframes_v1.yaml`（各 2 回: refill fetch と finalize）・`data/snapshots`（3 回）・`Path("data/raw/market/refill")`（main.py:1495）。製品コード側の定数: mt5.py:69-76、sealed_intake.py:165（symbols）、final_run.py:145（calendars）、config/*.py の `*_DIRECTORY`（6 定数）。
- 事実: 既定のパスが `app/` 内に十数か所の文字列／`Path(...)` として散在し、一覧が無い。cli の help 文にも同じパスを写している（main.py:781・787・835・841）ため、定数化すると help の文面（外部仕様）が変わらないよう f-string で同じ文字列を作る必要がある。
- 調査の提案: `app/paths.py`（既定パスの定数のみ。値は変えない）を作るのは任意。得るものは小さい。リスクは help 文面の差。
- 影響: あり得る（help の文面）
- 同等性の確かめ方: APP-4 の parser の固定試験
- 規模・確度: S ・確認済み
- D35 での扱い: 要確認: 段階 3 の定数の列挙に既定のパスを含めるか（ARCH-11 と同じ論点）。含めるなら段階 1 のコマンド表面の固定（引数の既定値と説明文）を先に。

#### A.4 意図された設計（計画から外す候補）
| 見かけ | 根拠 |
|---|---|
| 研究ポリシーの v1〜v5 を読む型・詰め替え・YAML・登録簿が全て並存 | configs/policies/research/registry.yaml の冒頭コメント（「要素は書き換えも削除もしない。過去の実験の記録票が指す版を後から変えないため」）、D09 §10.9、D07 §20.2、D18・D24 |
| 書式 v1 と v2 の実験設定の並存（v1 の読込は 1 YAML のため） | D07 §18.5。捨てるのは設計変更（APP-9） |
| cli の関数内 import（関所・最終検証を読み込まない） | main.py:2022-2030 の注記、tests/integration/app/test_search_run.py の test_8 |
| コードの指紋がソースのバイト列そのものから決まる | D02 §9.4、ADR-0006。構成を変えると値が変わるのは設計どおり（APP-1） |
| `except Exception`／`BaseException` の「失敗を別の状態へ倒す」形 | 各所のコメント（D09 §9.10 の状態 C、D26 の E4・E13 など） |
| experiments の旧版 YAML・旧ポリシー版 YAML が残る | 過去の run の再現・登録簿の整合のため（APP-14） |

#### A.4 テストの守りが薄い箇所
- cli の parser 全体の固定（引数名・既定値・必須性・help）: `build_parser` を直接固定する試験が無い。
- 全コマンドの終了コード表: コマンドごとに分散。`data accept`・`classify`・`approve`・`refill` 系は終了コード中心で出力の文面の assert が少ない（test_data_cli.py は `in out` 系 0 件）。
- `verify-raw-mt5`・`gate judge-violation`・`accept-mt5 --sealed` は CLI 経由の試験が 0〜1 ファイルだけ。
- composition: tests/unit/app/test_composition.py は 8 件（222 行）。公開名の一覧・差し替え点（APP-1、APP-2）の固定が無い。
- final_validation の記録 JSON のバイト列の固定の有無が未確認（APP-7）。
- config: strategy_parts・mt5_datasource・models・candidate_fix_records の直接試験が無い（APP-13）。
- adoption_review（892 行）は直接の単体試験が無く、test_experiment_review*.py（統合）に頼る。

#### A.4 調べきれなかったこと
- 下の層（evaluation / marketdata の application・domain）に同じ計算が既にあるか: final_validation の `_covers` が唯一確かめた例（重複なし）。`_digest_of`・`_count_lines` などは未確認。
- tools 側（実行器・viewer）が CLI の標準出力の文面・終了コードに何を依存しているか（外部仕様の凍結範囲の確定）。
- composition の 62 件の遅延 import のうち app 内の個別内訳（ARCH-7 の数字を流用）。
- `BaseException` を受ける 5 か所の再送出の有無（APP-16）。
- docs/design/ の YAML を製品コードが読む配置の意図（APP-14）。
- スワップ関連の app コード（sealed_intake 周辺は別セッションが変更中の可能性。APP-10 の `refusal_detail` などは完了後に再確認）。

---

### A.5 市場データ（marketdata）と共通部品（common）（調査報告 05、指摘 ID の接頭辞 MKT-／CMN-）

範囲の形:
| 範囲 | ファイル数 | 行数 | 主な責務 | 依存の向き |
|---|---|---|---|---|
| marketdata/domain | 27 | 約 1.1 万 | 足・カレンダー・snapshot・補充の値型と規則 | common のみ |
| marketdata/application | 24 | 約 1.1 万 | 受入れ・分類・補充の取得/検証/確定・読み出しの関所 | domain, common |
| marketdata/adapters | 8 | 約 0.28 万 | parquet 保存・補充の保存・MT5/Dukascopy/CSV の読み込み | application, domain |
| common | 10 | 約 0.26 万 | 時刻・ID・参照・お金・正規化とダイジェスト・理由コード | なし（最下層） |
契約: L1（app > evaluation > backtest > strategy > marketdata > common）、L2a、F1a（common などは marketdata.adapters を import 不可）、F5a/F5b。大きいファイル: domain/refill.py 2289、domain/refill_manifest.py 1287、application/acceptance.py 1228、adapters/parquet_store.py 1107、application/asof.py 968。
前提の訂正: marketdata.domain に「関数内の遅延 import」は 1 つも無い。calendar と timeframe_def の循環は `if TYPE_CHECKING:` の型注釈だけ（MKT-9）。実行時の循環は ast で 0 件。関数内 import があるのは common の ids.py:104（refs への遅延）と marketdata/application/mt5_acceptance.py:478（`import bisect`）の 2 つだけ。
snapshot の識別子の入力: `SnapshotManifest.snapshot_id()`（domain/snapshot.py:882）は `identity_payload()` のダイジェストで、入力に `conversion.code_version`（= コードの指紋）が入る。よって marketdata のどのファイルを動かしても、これから新しく作る snapshot の識別子と manifest のバイト列は変わる。保存済みの snapshot は `code_version` を記録として持つだけで変わらない（`tests/unit/marketdata/test_tracked_snapshots_unchanged.py` が守る）。他の入力が変わらなければ partition のダイジェスト・報告のダイジェスト・補充の計画と manifest の中身は変わらない（文字列化の手順を 1 字でも変えると別）。

#### MKT-1 `validate_refill` を段ごとに分ける
- 場所: src/odyssey_fx/marketdata/application/refill_validation.py:306-714（409 行）
- 事実: 1 つの関数が次の段を順に実行し、`failures`・`reconciled`・`unreconciled_hours` などの可変の入れ物を、入れ子の関数 4 つ（`ticks_of`・`build`・`add_reconciled`・`reconcile`）で共有している。段は (a) tick の範囲と bid/ask の数え上げ（324-340）、(b) 配置の再計算と計画との照合（370-378）、(c) 塊ごとの照合ループ（442-542。有効な分岐 5 つ: 両側/片側、未照合、足を作れない、配信元の差、無し）、(d) 不合格の判定（546-560）、(e) 対象足を作る（563-616）、(f) 重複と出所（618-638）、(g) 前後の足（647-671）、(h) 1 時間足と 15 分足 4 本の一致（673-694）、(i) 結果の組み立て（696-714）。`failures` の文字列の追加が 5 か所に散らばる。(c) の中の「未照合」の `UnreconciledChunk` の作り方が 2 回、「塊ごとの `by_series` を回して記録を作る」型が 3 回出る。
- 調査の提案: (a)(g)(h) はそのまま関数に抜ける（入力が `hours`・`plan`・`raw` だけ）。次に (e)(f) を「照合の結果 + hours + plan」を受ける関数へ。(c) は塊 1 つの結果を返す関数（結果の小さな frozen dataclass）にする。`failures` は引数で渡して追記する形のまま維持し、文言と順序は変えない。1 回に 1 段ずつ機械的に抜く。
- 影響: なし（`RefillValidation` の内容・文言・順序を保つ限り）。`failures` の追加順と各 `sorted(...)` の並びは保存物に入る（検証の記録）ので、順序を変えると差が出る。
- 同等性の確かめ方: tests/unit/marketdata/test_refill_validation.py（19 テスト）、test_refill_bilateral.py（711 行）、tests/semantics/marketdata/test_refill_semantics.py。足りない: (g) 前後の足の全 8 状態、(h) 一致、(c) の「未照合の原因が複数重なる」場合の網羅。分割の前に、戻り値全体（`RefillValidation`）を人工データで固定する特性化テストを 1 本足す。
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 5 の材料 — 長い関数の分解（STAT-01 と同じ関数）。固定のテストは決定 6 = A で今回足さない。

#### MKT-2 補充の「ドメイン」2 ファイルの責務の混在
- 場所: src/odyssey_fx/marketdata/domain/refill.py（2289）、domain/refill_manifest.py（1287）
- 事実: refill.py には (1) 値の検査の補助（`require_hex_digest`・`_require_int`・`_mapping` など 15 個前後、122-205）、(2) 取得の値型（`HourKey`・`Tick`・`HttpResult`・`ProviderSettings` など、236-815）、(3) 照合の値型（`SideRecord`・`ChunkReconciliation` など、931-1220）、(4) 計画（`RefillPlan`、1404-1650）、(5) 取得結果と記録（`FinalResult`・`AttemptRecord`・`RetryMark`…、1654-2110）、(6) manifest の核（2110-2185）、(7) 記録の読み戻し（2185-）が同居する。refill_manifest.py にも `_mapping`・`_sequence`・`_optional_int`・`_optional_str`・`_time`・`_series_payload` が refill.py と別に再定義されている（refill_manifest.py:165-224）。
- 調査の提案: 層は変わらない（同じ domain 内）ので契約には触れない。切れ目は (1) → `domain/_payload_checks.py` のような内部モジュール、(2) 取得、(3) 照合、(4)(5)(6) 計画と記録。refill.py の公開名（`__all__`）は再輸出で維持する。
- 影響: なし（コードの指紋は変わる）
- 同等性の確かめ方: tests/unit/marketdata/test_refill_domain.py・test_refill_manifest.py・test_refill_plan.py。足りない: 読み戻し（`journal_entry_from_payload` など）の拒否の経路の網羅
- 規模・確度: L ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料 — 計画ページの分割表の項目 8（市場データの 3 本のうち補充の型）。(1) の検査補助の重複だけは MKT-3 で段階 3。

#### MKT-3 記録の読み戻し用の検査補助が 5 か所で複製
- 場所: domain/refill.py:134-197（`_require_int`・`_optional_int`・`_optional_str`・`_mapping`・`_sequence`）、domain/refill_manifest.py:165-224、domain/time_label_correction.py:55-95、application/quality_access_log.py:221、adapters/mt5_csv_source.py:188
- 事実: `_mapping` は 4 か所、`_optional_int` は 3 か所、`_series_payload`/`_interval_payload` は 4 か所（parquet_store.py:141,157、report_digest.py:34,42、quality_access_log.py:103,111、refill_manifest.py:224）にある。本体はほぼ同じだが、エラー文言が違う（例: "must be a mapping, got X" と "must be an object"）。
- 調査の提案: 文言が同一の組だけを 1 つにまとめる（refill.py と refill_manifest.py の `_mapping`・`_sequence` は文言が同じ）。文言が違う組は、文言を保ったまま残すか、変えてよいか人間に問う。`_series_payload` の 2 種は戻り値型（`Mapping` と `dict`）が違うだけで、キーは同じかを確かめてから。
- 影響: あり得る（例外の文言。文言をテストが照合していれば失敗する。保存物には出ない）
- 同等性の確かめ方: `match=` で文言を縛るテストが何件あるか未集計。まとめる前に grep で確認
- 規模・確度: S ・確認済み（文言差）、推定（文言を縛るテストの有無）
- D35 での扱い: 段階 3（読み戻しの検査補助。文面が同じ組だけ。違う組は統合しない。計画ページ 9 節も同じ方針）。

#### MKT-4 受入れの「足が揃った後」の組み立てが 2 つの経路で別実装
- 場所: application/acceptance.py:952-1025 `_assemble_pending` と application/mt5_acceptance.py:697-773 `_assemble`
- 事実: どちらも「系列ごとに整列 → partition に分ける → `PartitionRecord`（ダイジェストは足から計算）→ `SeriesManifest` → `SnapshotManifest` → `PendingSnapshot`」。重複は `PartitionRecord` の作成（同じ 6 行）と `SnapshotManifest(...)` の組み立て。違い: acceptance 側は `check_all` で検査し、MT5 側は検査済みの findings を使う。MT5 側は封印の区分の初期状態を扱い、系列の `covered_interval` の取り方（最初と最後の足 / partition の最小・最大）と `coverage_counts` が違う。
- 調査の提案: `PartitionRecord` を作る小関数（足の group から 1 件）だけを共有する。全体を 1 つにまとめない。
- 影響: なし
- 同等性の確かめ方: tests/unit/marketdata/test_acceptance.py（10 テスト）、test_mt5_acceptance.py（6 テスト）、tests/property/marketdata/test_acceptance_properties.py、golden の確定値。MT5 側の守りは件数から見て薄い（MKT-12）
- 規模・確度: S ・確認済み
- D35 での扱い: 要確認: 6 行の同一本体の共有を段階 3 に含めるか。受入れの経路は直接のテストが薄く（MKT-12）、守りの固定は決定 6 = A で今回足さないため、触らないのが安全側。

#### MKT-5 acceptance.py の責務のまとまり
- 場所: application/acceptance.py（1228 行）
- 事実: (a) 原行の正規化（`normalize_rows`・`normalize_rows_with_correction`・`recheck_corrected_bars`・`correction_record`、212-405）、(b) partition 分けと補充の足の統合（414-500）、(c) 暫定→確定→承認（`PendingSnapshot`・`finalize`・`approve`、501-674）、(d) カレンダー改版の検査（675-880）、(e) 受入れの組み立てとカレンダーを変えた再実行（878-1228）。呼び出し元は app と tools。
- 調査の提案: (a)(b) を `acceptance_rows.py`、(c) を残し、(d)(e) を `acceptance_calendar.py` に出す。`acceptance` からの再輸出で呼び出し元は変えない。同じ application 層内なので L2a・F1a・F5a に触れない。
- 影響: なし（コードの指紋は変わる）
- 同等性の確かめ方: test_acceptance.py の 10 テストは薄い。分割前に、再実行（`reaccept_with_calendar`）と `requires_rerun` の特性化テストを足す
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（計画ページの分割表の項目 8: 受入れ 5 つ）。

#### MKT-6 追記・ロック・同期の補助が marketdata の外と複製（common に置ける）
- 場所: marketdata/adapters/quality_access_log_store.py:107-152（`_lock_text`・`_create_lock`・`_append_bytes`）、adapters/refill_store.py:74（`_lock_content`）・:645（`_fsync_directory`）・:211-221・:420、さらに marketdata の外の evaluation/adapters/fs_store.py:4567,4582、evaluation/adapters/review_store.py:384、app/final_validation_records.py:232（参照のみ）
- 事実: 「排他作成するロックに host・pid・時刻を書き、追記は切り詰め→書く→fsync」の同じ手順が marketdata 内で 2 種（quality_access_log_store と refill_store）、全体で 4 種ある。ロックの中身は人間が読むだけで道具は判断に使わない（コメント）が、refill_store 側の `_lock_content` が同じ書式かは未確認。
- 調査の提案: 標準ライブラリだけの `common/atomic_io.py` を置く。common が I/O を持ってよいかは設計判断（人間に問う。D02 §2 の「共通部品は業務ロジックと I/O を持たない」）。置き場所の代案: marketdata/adapters 内の共有モジュールにして marketdata の中だけ共通化する（契約の変更なし、evaluation 側とは別のまま）。
- 影響: なし（ロックの書式と書く順序を保つ限り）。ロックの中身の書式を変えない
- 同等性の確かめ方: tests/unit/marketdata/test_quality_access_log.py（追記・ロックのテスト 11 参照）、tests/integration/marketdata/test_refill_store_files.py
- 規模・確度: S〜M ・確認済み（複製）、推定（refill_store 側が同書式か）
- D35 での扱い: 段階 3 — 市場データのパッケージの中に 1 つ置いて共有（決定 3 = A。`common` に置く案は選ばれなかった）。refill_store 側がロックの書式まで同じかは実装前に確認（要確認の確認事項。同じでなければ同じ本体の組だけ共有）。

#### MKT-7 sha256 の直接呼びが marketdata と common の中で 6 種
- 場所: domain/refill.py:129 `sha256_hex`、adapters/mt5_csv_source.py:178 `file_sha256`、adapters/csv_source.py:74、adapters/mt5_csv_source.py:248,272-273,338、adapters/swap_table_store.py:137、common/canonical.py:202,234,254（`lock_digest_hex`）、application/report_digest.py:79、application/partition_digest.py:143
- 事実: 「バイト列の sha256 の 16 進」は 7 か所以上で `hashlib.sha256(x).hexdigest()` を直に呼ぶ。`domain/refill.py:sha256_hex` はその薄い包みで、marketdata の中で他に使われているのは数か所（`content_digest_of` は `canonical.digest` 経由で別物）。ファイルのバイト列版は 2 か所。ハッシュ計算は設計上 1 つの算法（D02 の DIGEST_ALGORITHM）。
- 調査の提案: `common/canonical.py` に `sha256_hex(bytes)` と `file_sha256_hex(path)` を 1 つずつ公開し、marketdata 内の直呼びを置き換える。`partition_digest_hex` のように逐次 `update` する箇所は触らない（性能と区切りの意味を守る）。
- 影響: なし（同じ算法）。`domain/refill.py:sha256_hex` を消す場合は呼び出し元（tools・app・tests）の確認が必要
- 同等性の確かめ方: tests/unit/common/test_canonical.py と各ダイジェストの固定値テスト
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 3（ハッシュの補助。STAT-04 とあわせる。逐次 `update` する箇所は触らない）。要確認: ファイルを読む版を `common` に置くと「共通部品はファイルの入出力を持たない」方針（D02）と衝突しうるため、置き場は設計書で決める。

#### MKT-8 parquet_store.py の責務のまとまり
- 場所: adapters/parquet_store.py（1107 行）
- 事実: (1) manifest と報告の dict 変換（`_series_payload`〜`_report_from_payload`、136-580。約 450 行。ファイルの約 4 割）、(2) `_MissingColumn` と partition 読み（582-940）、(3) `ParquetSnapshotStore` の書き込み・存在確認（633-740）、(4) 報告・アクセスログ（1025-1107）。`read_partition` と `read_partition_times` は「旧データの凍結区分の検査 → 許可の検査 → 存在確認」の 12 行が同一（758-770 と 916-928）。広い `except Exception`（`# noqa: BLE001`）がその 2 か所にあり、理由はコメントで「期間を確かめられなければ読まない」と明示。
- 調査の提案: (1) を `adapters/manifest_codec.py` に出す（`manifest_payload`・`manifest_from_bytes` は他から使われる公開名なので再輸出）。2 つの読み込みの共通の前処理を 1 つの private メソッドへ。広い except は意図された安全側の設計なので触らない。
- 影響: なし（JSON のキーと順序・`ensure_ascii` 設定を保つ限り。manifest のバイト列は保存物）
- 同等性の確かめ方: tests/unit/marketdata/test_adapters.py（45 テスト）、test_snapshot.py、test_tracked_snapshots_unchanged.py（バイト列の固定）。manifest の往復の網羅は件数から十分に見える
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（計画ページの分割表の項目 8: Parquet の保存 4 つ）。

#### MKT-9 domain の「循環」は型注釈だけ。1 つの Protocol で解ける
- 場所: domain/timeframe_def.py:36-37、domain/calendar.py:33-34、domain/errors.py:31-32、common/ids.py:104、common/canonical.py:39-40
- 事実: calendar ↔ timeframe_def は `if TYPE_CHECKING:` だけで、実行時の import は一方向（ast で確認）。timeframe_def が calendar を使うのは `expected_interval(self, calendar: TradingCalendar, ...)` の引数の型と、そこで呼ぶ `calendar.sessions(aligned)` だけ。calendar 側が使うのは `TimeframeDefinition` の `boundaries`・`expected_interval`（calendar.py:656-673）。errors → integrity も型注釈だけ。common の ids → refs（ids.py:104）は実際の関数内の遅延 import（コメントに「refs → ids の import 方向を保つため」）。canonical の `ContentDigest` は TYPE_CHECKING のみ。
- 調査の提案: 実行時の循環は無いので「直すべき」ではない。直したい場合は timeframe_def.py に `class _Sessions(Protocol)` を置いて `TradingCalendar` の注釈を置き換える（1 か所）。ids.py の遅延 import は `DigestId` の検査を `refs` 側へ動かさない限り残る。優先度は低い。
- 影響: なし
- 同等性の確かめ方: mypy・lint-imports。実行時の変化なし
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（意図された設計・誤り: 「市場データの domain の循環」は型注釈だけと確認済み。計画ページ 9 節で訂正済み）。

#### MKT-10 `_price` 内の広い except と検証エラーの表し方の混在
- 場所: application/acceptance.py:202-210、domain/errors.py（例外クラス 24 種）、application/ports.py と各ユースケースの理由列挙（marketdata 内の Enum 39 個、うち理由・欠陥・拒否の名前のもの 7 個）
- 事実: 検証失敗の表し方が 3 系統ある。(a) 例外（`MarketDataValueError` 系 24 種）、(b) 結果オブジェクトの理由の Enum（`QualityLogAppendRefusal`・`RawVerifyReason`・`NotBuiltReason`・`UnreconciledCause`…）、(c) `validate_refill` の `failures: list[str]`（自由文）。(c) は `RefillValidationFailed` の理由に文字列で入る。`_price` の `except Exception` は、`Price` が `KernelValueError` しか出さない（コメントの pragma: no cover）ので、実質は `KernelValueError` に絞れる。他の広い except は parquet_store の 2 か所（意図あり）のみで、marketdata 内の広い except は計 3 か所と少ない。
- 調査の提案: `_price` の `except Exception` を `except KernelValueError` と `decimal` の例外（`decimal_from_str` が何を出すか確認後）に絞る。(a)(b)(c) の統一はやらない（保存物の文言に出るため）。
- 影響: あり得る（例外の変換の範囲が変わる。`decimal_from_str` が `KernelValueError` 以外を出す場合のメッセージ）
- 同等性の確かめ方: test_acceptance.py の不正な価格のテストの有無は未確認。先に特性化テストを足す
- 規模・確度: S ・推定
- D35 での扱い: 計画に入れない（絞り込みは例外の変換の範囲が変わり得る。決定 2 = A の検査規則は既存の注記を規約として残すだけ）。

#### MKT-11 同じファイルを読み直す箇所と行ごとのループ
- 場所: adapters/parquet_store.py:741-895（`read_partition`）、application/partition_digest.py:128-157、application/mt5_acceptance.py:376-470 `convert_minutes`、application/refill_validation.py:324-340・:675-694
- 事実（計測はしていない）: `read_partition` は列を一度 Python の list に写し、文字列→値の変換を辞書で使い回す最適化がすでに入っている（コメントに理由）。`partition_digest_hex` も時刻の文字列化を使い回している。`validate_refill` の tick 走査（331-335）は tick ごとの Python ループ。`read_manifest` は `read_partition` の凍結区分の検査のたびに manifest を読み直す（758-760）。
- 調査の提案: 性能の変更は同等性の確認が重く、すでに意図的な最適化がある箇所が多い。計測前に手を入れない。
- 影響: 数値は変えない前提
- 同等性の確かめ方: tests/property/marketdata/test_asof_index_equivalence.py など
- 規模・確度: S ・推定
- D35 での扱い: 別件（計画ページ 8 節: 性能は計測が先）。

#### MKT-12 テストが薄い、または直接のテストが無い製品モジュール
- 場所: tests/ 全体（ファイル名・参照数の集計）
- 事実: marketdata の製品モジュール 59 本のうち、tests/ から名前で参照されるファイル数が 0〜2 のもの:
  - application/m1_aggregation.py（0。mt5_acceptance 経由の間接のみ）
  - adapters/csv_source.py（1）、application/raw_verification.py（1）、domain/counting_rules.py（1）、domain/minute_status.py（1）、application/quality_access_log.py（1）
  - application/integrity.py（2）、application/refill_aggregation.py（2）、adapters/swap_table_store.py（2）、application/read_readiness.py（2）
  - test_mt5_acceptance.py は 6 テスト、test_acceptance.py は 10 テストで、1228 行・953 行のファイルを対象にする
- 調査の提案: 分割の対象（MKT-1・MKT-4・MKT-5）の前に、`m1_aggregation`・`mt5_acceptance`・`acceptance` の特性化テスト（人工データ）を足す。
- 影響: なし
- 同等性の確かめ方: （テストを足す側の提案）
- 規模・確度: M ・推定（ファイル名の参照数の集計であり、間接に守られている可能性がある）
- D35 での扱い: 範囲外: 段階 4 の材料 — これらのテストは分割・分解のための守り（段階 1 の項目 5）で、決定 6 = A により今回は足さない。段階 2・3 はこれらのファイルの計算に触れない。

#### MKT-13 テストからだけ使われる関数
- 場所: src/tools からの参照が 0 で tests だけが使う公開名: application/integrity.py:374 `severity_counts`、`check_series`（integrity.py:284。tests 19 件）、refill_finalize.py:123 `bars_csv`・:267 `build_refill_output`、refill_plan.py:376 `hour_chunks`・:428 `reference_hour_for`、refill_aggregation.py:38 `ticks_in`、refill_fetch.py:254 `classify_status`、refill_inventory.py:146 `rejection_of`、access_log.py:133 `derive_holdout_state`
- 事実: 集計は「src/ と tools/ の他ファイルに単語として現れない」ことだけで判定した。同じファイル内で使われているものも含む。`severity_counts` は定義だけでファイル内でも使われていないテスト専用。本物の「どこからも使われない」コードは見つからなかった。
- 調査の提案: 消すのではなく、テスト専用のものを見直すだけ。`severity_counts` は人間に確認してから。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・推定
- D35 での扱い: 計画に入れない（削除すると tests が落ちる。STAT-18 と同じ扱い）。

#### MKT-14 補充の「再取得」と「確定」の同じ形のロック付き実行
- 場所: application/refill_fetch.py:743-748 `_fetch_locked`、application/refill_finalize.py:551-563 `_finalize_locked`
- 事実: どちらも「計画のロックを取る → `_..._locked` を呼ぶ → 解放」の同じ前後処理。ロックの取得・解放は `ports.py` の `RefillStore` で共有。差は中身だけ。
- 調査の提案: 重複は小さい（各 5 行程度）。まとめる価値は低い。見送り候補。
- 影響: なし
- 同等性の確かめ方: tests/integration/marketdata/test_refill_fetch_flow.py・test_refill_finalize_flow.py
- 規模・確度: S ・推定
- D35 での扱い: 計画に入れない（価値が低い）。

#### CMN-1 common の公開名は設計文書の表どおり。未使用の公開名は見つからなかった
- 場所: src/odyssey_fx/common/*.py
- 事実: 10 ファイル。公開名のうち src/tools の他ファイルから参照が 0 のものは、`KERNEL_DECIMAL_CONTEXT`（money.py:77）、`FloatConversion`・`price_from_float`・`_quantize_to_step` の周辺（tests からのみ。money.py:586,631）だけ。`price_from_float`（tests 26 件）が src から使われていない点は、浮動小数を受ける境界の経路として残された公開 API の可能性が高い（要確認）。marketdata は `KernelValueError` を継承した `MarketDataError` を持つ（D01 §8 の指定どおり）。「common にあるのに各パッケージが自前で持っている」ものは、ハッシュ（MKT-7）、追記・ロック（MKT-6）、検査補助（MKT-3）の 3 種類。時刻・通貨・丸めの自前実装は marketdata 内で見つからなかった。
- 調査の提案: 触らない。`price_from_float` は削除せず、人間に用途を確認する。
- 影響: なし
- 同等性の確かめ方: tests/unit/common/test_money.py（`price_from_float` 26 参照）
- 規模・確度: S ・推定
- D35 での扱い: 計画に入れない（記録のみ。`price_from_float` は削除しない）。

#### CMN-2 canonical.py にダイジェスト以外の責務（コード/ロック/環境の指紋）が同居
- 場所: common/canonical.py:205-303
- 事実: 303 行のうち、値の正規化エンコード（77-195）と、`code_digest_hex`・`lock_digest_hex`・`env_digest_input`（205-298。ファイル読み・`uv.lock` 読み・インストール済み配布の列挙）が同居する。common の docstring は「I/O を持たない」としているが、ここだけファイル I/O がある。
- 調査の提案: ファイル I/O のある 3 関数を `common/fingerprints.py` に出す。`code_digest_hex` はパッケージ配下の全 `.py` の内容から決まり、ファイルを増やすと全 run の識別子が変わる（前提のとおり許容）。優先度は低い。
- 影響: コードの指紋が変わる以外はなし。`canonical.code_digest_hex` の import 元（app など）の書き換えが要る
- 同等性の確かめ方: tests/unit/common/test_canonical.py
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（優先度が低く、段階 2・3 の項目に無い。分割の一種なので入れるなら段階 4 の材料）。

#### A.5 意図された設計（計画から外す候補）
- marketdata の 3 層（domain / application / adapters）と ports: L2a の契約と D01 §3・§133 の表（`RawBarSource` の ports と csv_source の対応）が決めた形。
- 週の区切りが 2 種（domain/access.py:188-225 の取引週 = NY 日曜 17:00 と、application/mt5_acceptance.py:485-507 の `_week_of` = NY 日曜 0:00〜次の日曜 0:00）: 後者は D12-123（集計 PR と同じ暦の週）。前者は ADR-0037 第 2 項の 2。目的が違うので統合しない。タイムゾーン変換は他に time_label_correction.py:344（夏時間/標準時間の規則）、calendar.py の `TradingCalendar.tz`、timeframe_def.py:172。common/time.py の `UtcTime.from_local` が曖昧・不存在時刻の判定を持つ。規則（目的）がそれぞれ別。D03 と time_rules の設計の確認は未実施（grep の当たりのみ）。
- 補充の計画の旧形式（`is_legacy`・`PLAN_FORMAT_V1`）: 計画の形式 v1.22 より前の計画を読み戻すための分岐。domain/refill.py:1499、refill_validation.py:372・712、refill_inventory.py:169。D03 §14.4.1・§14.7.1。削らない（計画ページ 6 節: 旧い補充計画を読む経路）。
- `parquet_store` の広い `except Exception`（2 か所）: 期間を確かめられなければ読まないための安全側の設計（ADR-0038 第 8 項の 1）。
- `partition_digest_hex` と `read_partition` の手書き最適化: 実データの照合時間の大半を占める処理の最適化。同等性を確かめるテスト（asof の index equivalence など）が既にある。
- 各パッケージが `KernelValueError` を継承した自前の基底例外を持つ: D01 §8。
- Dukascopy・CSV・MT5 CSV の 3 提供元の adapters: app/composition.py と app/mt5.py・sealed_intake.py などから使われる。使われなくなった提供元は見つからなかった。

#### A.5 テストの守りが薄い箇所
- `application/mt5_acceptance.py`（953 行）: 6 テストのみ。`convert_minutes`・`_build_series`・`reaccept_mt5` の特性化が要る
- `application/m1_aggregation.py`: 専用のテストが無い（間接のみ）
- `application/acceptance.py` の再実行（`reaccept_with_calendar`・`requires_rerun`）: 10 テストで薄い
- `application/refill_validation.py` の `validate_refill` の戻り値全体（MKT-1）
- `application/read_readiness.py`・`application/raw_verification.py`・`domain/minute_status.py`・`domain/counting_rules.py`: 参照するテストファイルが 1〜2
- `application/snapshot_access.py`（774 行）・`application/asof.py`（968 行）: 専用の unit のファイルが無い（semantics と property のみ）。守りの有無は関数名で確認していない
- `common/money.py` の `price_from_float`: src 側の呼び出し元が無く、テストだけが守る

#### A.5 調べきれなかったこと
- 文言を縛るテスト（`match=`）の数（MKT-3 の前提）
- `refill_store._lock_content` と `quality_access_log_store._lock_text` が同じ書式か（MKT-6）
- D03・time_rules の「意図された設計」の通読（週・夏時間の規則が複数ある理由は grep の当たりだけ）
- `acceptance.py`・`snapshot_access.py`・`asof.py` の関数ごとの重複の詳細（構造だけ）
- 別セッションが変更中のスワップ関連（domain/swap_table.py・adapters/swap_table_store.py）は触れていない。完了後に再確認が要る

---

#### 後半（報告 06〜09）の凡例

凡例と前提（この付録の読み方）:
- 行番号は main の e71b96c の時点。元の調査報告（06〜09）は一時の作業場所にあり再起動で消えるため、ここに写す。
- 「D35 での扱い」は、計画ページ（4 節 計画、6 節 触らないもの、8 節 別件）と決定の控え（決定 1〜6）に照らした仕分け。段階 0〜3 が今回の範囲。
- 「決定 4」= 役目を終えた 1 回限りの道具には手を入れない（tools/survey の調査スクリプトと、tools/ops の監査・補充の報告の道具）。
- 「スワップの作業の後に調べ直し」= 別セッションがスワップの取り込みを変更中のため、完了後に再確認する印。
- 2024-01-01 以降の市場の値・成績の値は、元の報告に含まれていなかった（落としたものは無い）。
- 元の報告の番号の欠け: 06 に STR-6 は無い。06 の BT-1 と BT-4 の本文は「BT-8」「BT 5」を参照するが、その指摘本体は報告に無い（BT-8 は「engine 単体で表全体を固定する試験が無い」という趣旨の参照）。

---

### A.6 戦略（strategy）とバックテスト（backtest）の調査（調査報告 06、指摘 ID の接頭辞 BT-・STR-）

範囲の形: 調べ方は wc / grep / ast / 該当箇所の読みのみ。成績と実データは開いていない。
- 戦略の実行（strategy/runtime）9 ファイル約 4.8k 行（evaluator 2850、requests 528、opportunities 396、waiting 376、ports 299）、検査と実行計画の組み立て（strategy/compiler）6 ファイル約 3.0k 行（validate 1652、compiled 533、capability 351、graph 329）、部品（strategy/catalog）25 ファイル約 3.0k 行（registry 349、inputs 280、部品 15 登録・13 ファイル。numpy 不使用、Decimal のみ）、宣言・記録の型（declarations・records）約 2.6k 行。依存は runtime > compiler > catalog > records > declarations。
- 主ループ（backtest/engine）5 ファイル約 3.5k 行（loop.py 3240 行。クラス 1 つ `BacktestEngine` が約 2700 行、15 フェーズ）、判断履歴（backtest/trace）4 ファイル約 1.65k 行（recorder 1105、manifest 359）、発注の可否・約定・換算・口座・実行入口の各層（admission / execution / portfolio / domain / application）約 3.0k 行。依存は application > engine > admission|execution|portfolio|trace > domain（exhaustive=true）。依存の規則 F3（catalog 参照禁止）・F6（marketdata は domain のみ）。
- 数の事実: `float` を使うのは宣言側（`declarations/specs.py` の FloatValue と数値の範囲）だけ。実行側は Decimal のみ。float から Decimal への変換は `compiler/validate.py:680 _decimal_value`（`repr` 経由）の 1 か所。乱数・現在時刻・uuid・hash()・perf_counter は strategy / backtest の中に 0 件。

#### BT-1 主ループ loop.py はクラス 1 つに 15 フェーズ。割るなら「状態を持たない部分」だけ
- 場所: `src/odyssey_fx/backtest/engine/loop.py`:258-370（ポート用 Protocol 7 個）、:3182-3240（自由関数 `decision_times` `mid_bar_resumption_minutes` `_gap_reaches_take_profit` など）、:787-826（`_group_events`）、:3052-3170（市場参照 `_evidence` `_*_market_refs`）、:2973-3050（`_finalize_tables` `_emit_resumptions`）、:1072-1310（保護の判定 `_resolve_protection` `_scan_minutes` `_gap_close`）
- 事実: `BacktestEngine`（483-3180）は `self._context` `self._rows` `self._cost_totals` `self._opportunities` などを全メソッドで共有する。メソッドはフェーズごと（`_phase_*` 10 個）と補助に分かれ、決済系は 4 つ（`_fill_strategy_close` 2216・`_close_at_open` 2260・`_emergency_close` 2295・`_engine_close` 2328）が `_settle`（2405、約 150 行）に集まる。
- 分け方の提案（報告のまま）: 状態を持たないもの（Protocol 7 個 → `engine/ports.py`、自由関数 → `engine/decision_points.py`）だけを別ファイルに移す。メソッドの mixin 化・フェーズごとのクラス化はやらない（共有状態と実行順が崩れる）。
- 調査の提案: 上記。移すだけなら数値への影響なし。ただし odyssey_fx 配下のファイルの内容と相対パスが「コードの指紋（code_digest）」の材料なので run の識別子は変わる（既知）。全て engine 層の中の移動なので依存の規則 L2c は触れない。F3・F6 は loop.py の import を引き継ぐ限り触れない。`backtest` 直下に新しい最上位パッケージを作ると exhaustive=true に引っかかる（作らない）。
- 影響: なし（移すだけの場合）。識別子は変わる。
- 同等性の確かめ方: `tests/integration/app/test_mt5_run_identity.py`（コードの指紋を固定した上で run_id・結果のダイジェスト・判断履歴の全表のダイジェストを比べる。人工データ）。engine 単体で表全体を固定する試験は無い（報告の「BT-8」参照）。
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（巨大ファイルの分割。主ループの本体は計画ページ 6 節でも触らない）。

#### BT-2 演算の順序に依存する箇所の一覧（「触らない」か「先に固定の試験」の材料）
- 場所と事実（すべて Decimal。float の足し算はこの範囲に無い）:
  1. `loop.py:2198 _apply_costs`: 費用を `costs` の並び順に残高から引き、区分ごとの合計（`self._cost_totals`、辞書の挿入順）にも足す。Decimal の精度の丸めが入りうるので、足す順と丸めの場所が結果になる。
  2. `domain/account.py:134 consumed()`: 予約（`reservations` 辞書の挿入順）→ 建玉割当（`allocations` 辞書の挿入順）の順で Decimal を足す。
  3. `loop.py:2553 _allocation_for` と `loop.py:2998-3004`: 割当辞書の先頭の一致を返す（挿入順依存）。
  4. `loop.py:1504 stamped.sort(key=(phase.rank, sequence))` と `loop.py:2982, 2998`（`seq` で整列）: 安定ソートの前提。同じ鍵の行の相対順は元の並び（transitions → wait_events → validity_rechecks）。
  5. `loop.py:787-826 _group_events`: 公開フィードの走査順で `bucket["publications"]` に積む（フィードの順序が契約）。
  6. `loop.py:3226 decision_times` と `execution/protection_hits.py:371-380`（区間の整列と重なりの `cursor`）。
  7. `admission/request_assembly.py:151`: `(request_class.rank, strategy_priority, origin_seq)` で整列。
  8. `admission/risk_assessment.py` と `execution/cost_model.py:67`: `localcontext(kernel_context())` の中で計算（桁数・丸めはこの文脈が決める）。文脈の外に出すと値が変わる。
  9. strategy 側: `runtime/evaluator.py:1122` は `sorted(by_interval, key=str(item.start))`、`:1126` は `key=str(key.series)`（文字列の辞書順。書式が変わると順が変わる）。`:409, 430, 721, 795, 865, 902, 1166` は `seq` 整列で決定的。`catalog/features/atr.py:175` と `ema.py:220` は `sum(values[:period], start=...)/period` の後に平滑化（ローリング順そのもの）。
- 調査の提案: 上記のうち 1・2・6・8・9 の周辺は計画で「触らない」に分類。触るなら先に engine 単体の固定試験を足す。
- 影響: あり得る（金額の丸め・約定順・記録の行の並び）
- 同等性の確かめ方: 結果・全表のダイジェスト比較（test_mt5_run_identity）。取引 0 件の run では 1・2 の経路を通らないので、約定のある人工データの run が前提（同テストは `test_the_run_exercises_fills_and_intrabar_resolution` で「約定と足内解決を通る」と明記）。
- 規模・確度: S（調査済みの一覧） ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節「数値が変わり得る」: 費用の差し引き順・口座の足し算の順・丸めの文脈・並べ替えの前提）。

#### BT-3 判断履歴の書き出し（recorder）は行ごとに型の反射を繰り返している
- 場所: `src/odyssey_fx/backtest/trace/recorder.py`:409-432（`_is_optional` `_variants`）、:567-640（`_expand`）、:685-720（`flatten_union` `flatten_composite`）、:453-480（`canonical_text` `_canonical_payload`）
- 事実: 高速化の設計 D26（`docs/design/D26_run_speedup.md` 第 2・5 節）の対策は実施済み（`_hints` の型ごとの覚え書き recorder.py:432-450・PR #184、能力検査の結果の文字列を 1 回にする・足の窓の開始時刻の再計算（いずれも #184）、組の並列（PR-B #194）、効果の報告（#225、第 3.10 節））。未着手: `flatten_union` は行ごとに全変種を `_expand(hint, None, ...)` で空の列として作り直し、続けて実際の変種を作り直す。`_expand` は毎回 `typing.get_origin` `get_args` `_is_optional` `_variants` を呼び、列名を `_join` で f-string 連結する。型ごとの「列の計画」を覚えられない作り。`canonical_text` は dataclass を 1 件ずつ dict に落としてから `encode` する。書き込み（parquet）は `evaluation/adapters/fs_store.py` で担当外。
- 調査の提案: 型ごとの列名リストと各列の扱い（スカラ / union / 列挙 / 列表）を `_hints` と同じ要領で型ごとに 1 回だけ作る。出力は同じ辞書（キーの順序も同じ）にする。
- 影響: あり得る（列の順序・値が 1 つでも変われば判断履歴の全表と結果のダイジェストが変わる。バイト列は外部仕様）
- 同等性の確かめ方: test_mt5_run_identity（全表のダイジェスト・run_id 以外の列の一致）。`tests/unit/backtest/test_trace.py` は flatten の単体。計測は行っていない（D26 の割合は cProfile の目安）。
- 規模・確度: M ・推定（計測なし）
- D35 での扱い: 別件（計画ページ 8 節「記録の書き出しの高速化。計測が先」）。

#### STR-1 evaluator.py: 実行 1 回分のクラス `_StepRun` が 2100 行
- 場所: `src/odyssey_fx/strategy/runtime/evaluator.py`:609-2700（`_StepRun`）。まとまり: 入力の解決 1718-2060（`_resolve_*` `_substitute` `_check_alignment`）、待機 1373-1570、機会の受け入れ 2367-2610（`_admit_opportunity` `_open` `_reject` `_recheck`）、ライフサイクル 852-1050、要求の組み立て 1079-1240、提案の組み立て 2648-2700
- 事実: 部品の種類ごとの分岐は無い（`isinstance` 77 回は型の絞り込みで、部品 ID による match は 0）。`self._lifecycles` `self._waiting` `self._positions` を共有する。
- 分け方の提案（報告のまま）: 割るなら「入力の解決」だけを `runtime/input_resolution.py` の関数群にして `_StepRun` の状態を引数で渡す。ほかは共有状態が深いので触らない。
- 影響: なし（移すだけの場合。runtime 層の中の移動なので依存の規則 L2b は触れない）
- 同等性の確かめ方: `tests/semantics/strategy/*`（入力の読み取り・欠損方針）、`tests/unit/strategy/test_runtime_waiting_rules.py`、`test_runtime_confirmation_rules.py`、`tests/integration/strategy/test_strategy_a_trace.py`
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（計画ページ 4 節の表「主ループと戦略の実行: 状態を持たない部分だけ」）。

#### STR-2 検査 validate.py: 10 段の検査が 1 ファイル。段ごとに割れる
- 場所: `src/odyssey_fx/strategy/compiler/validate.py`: stage1 276、stage2 329、stage3 537、stage4 772、stage5 882、stage6 1071、stage7 1322、stage8 1507、stage10 1540（段 9 は無い）
- 事実: `_error(` 53 回、`assert` 5 回（型の絞り込み、S101 の noqa つき）。段をまたぐ共有は `_resolved_window`（1034）や `_resolve_window`（1057）。同名の `_resolved_window` が evaluator.py:541 にもあり、意味が違う（コンパイラ側は窓を具体値に置換、ランタイム側は受け口の形に包む）。
- 分け方の提案（報告のまま）: 段ごとの関数群をそのまま `compiler/stages/` に移す。同名の関数は名前を変える（STR-8）。
- 影響: なし（検査の文面とエラーの順序は維持。エラーの列の並びは段の順が決めるので関数の呼び出し順を変えない）。契約の識別子（compiled_strategy_ref のダイジェスト）は `compiler/hashing.py` が決めるのでそこは触らない。
- 同等性の確かめ方: `tests/unit/strategy/test_compiler.py`・`test_compiler_stage3.py`（エラーの文面を比べているかは未確認）
- 規模・確度: M ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（計画ページ 4 節の表 9 番）。同名の関数の改名だけは STR-8 で段階 2。

#### STR-3 部品を 1 つ足すときに触るファイルは 1〜2 つ（4 か所に手書きの一覧は無い）
- 場所: 一覧は `strategy/catalog/initial.py` の `INITIAL_CATALOG`（21 登録）だけ。`evaluator.py` と `validate.py` は契約の宣言（`ComponentContract`）を読んで動き、部品 ID での分岐は無い。ID の文字列は strategy の外では `configs/strategies/*.yaml`（カード側）と `tools/viewer/trade_charts.py` に出るのみ。
- 事実: 共通化の対象になる「同じ形の if / match の列」は見つからなかった。
- 調査の提案: やらない（意図された設計）。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み（grep: `component_id ==` が catalog 外に 0）
- D35 での扱い: 計画に入れない（意図された設計・記録のみ）。

#### STR-4 部品の間の重複（小さい）
- 場所: `catalog/features/atr.py:64 _window_input`、`extreme.py:67`、`ema.py:168`（`HistoryWindow(window=BarsWindow(ParameterRef(...)), max_age=None, on_missing=SkipEvaluation(), exclude_latest_bars=0)` の組み立てが 3 回）。`_description(version)` / `_contract(version, on_missing)` の v1・v2 組み立てが `breakout.py:110,133`、`ema.py:142,158`、`from_condition.py:101,114`、`compare.py:94,112`、`logic.py:79` に同じ形で並ぶ。ATR と EMA は `sum(values[:period], start=0)/period` で種を作る同じ作り（atr.py:175、ema.py:220）。移動平均・高値安値の窓の計算が複数部品に重複しているわけではない（部品ごとに 1 実装）。numpy は strategy に 0 件（F5 が禁止）。
- 調査の提案: `HistoryWindow` の入力仕様を作る 1 関数を `catalog/inputs.py` に置く程度。種の作り方は共通化しない（各部品の `localcontext` と丸めの順を保つため）。
- 影響: 入力仕様の組み立てだけなら契約のダイジェストは同じ（同じ値の dataclass を作る限り不変）。計算部の共通化は数値に影響し得る。
- 同等性の確かめ方: `tests/unit/strategy/test_catalog_stage3.py`（EMA の紙の追跡値・ATR の Wilder 平滑・契約の登録）、`test_component_descriptions.py`（契約の指紋 31 個の固定値）
- 規模・確度: S ・確認済み
- D35 での扱い: 要確認: 「本体が同じ重複だけ 1 か所に」（段階 3）に当たるか。入力仕様の組み立て 3 回だけなら段階 3 候補だが、部品ファイルを変えると契約の指紋と code_digest に触れうる。計算部（種の作り方）は触らない（計画ページ 6 節）。

#### BT-4 決済の 4 経路と `_settle` の重なり
- 場所: `loop.py`:2216-2405（`_fill_strategy_close` `_close_at_open` `_emergency_close` `_engine_close`）、:2405-2552（`_settle`）
- 事実: 4 経路は最後に `_settle` へ集まる。入口の違い（戦略の決済注文・始値での決済・緊急・エンジンの決済）は意図されたもの（D06 の決済経路）の可能性が高いが未確認（文書は未読）。
- 調査の提案: 変更の価値は小さい。計画では「触らない」候補。
- 影響: あり得る（費用の差し引き順。BT-2 の 1）
- 同等性の確かめ方: —
- 規模・確度: M ・推定
- D35 での扱い: 触らない（計画ページ 6 節「費用の差し引き順」「主ループの本体」）。

#### BT-5 テストからしか使われない製品コードと、1 か所だけから呼ばれるもの（未使用の指摘）
- 場所: `src/odyssey_fx/backtest/domain/account.py:151 has_processed`（src と tools に呼び出し元なし。tests に 7 回。エラー文面 account.py:178 が言及）。`src/odyssey_fx/backtest/domain/policies.py:275 budget_per_unit`（同じファイル内の :296 だけから呼ばれる）。
- 事実: ast と grep で、strategy と backtest の公開の関数・クラスのうち src / tools から 1 度も参照されないもの（自分のファイル以外で）は上記以外に見つからなかった（`__all__` と定義のみを除く）。
- 調査の提案: `has_processed` は D06 §4.4 の契約（確定単位の二重適用の防止）の公開 API かもしれない。削除せず、文書の確認後に判断。
- 影響: なし
- 同等性の確かめ方: 呼び出し元の有無の grep
- 規模・確度: S ・確認済み（呼び出し元の有無）
- D35 での扱い: `has_processed` = 要確認: 未使用の削除（段階 2）に含めるか。テストが 7 回使い、設計 D06 §4.4 の公開 API の可能性があるため、文書確認後に判断。`budget_per_unit` = 計画に入れない（同じファイル内から使われているので未使用ではない）。

#### BT-6 スワップ（swap）関連のコード
- 場所: `loop.py`:947-1055（`_swap_unavailable` `_swap_reason` `_accrue_swaps` `_accrue_one`）、:654 `swap_assumed_count`、`trace/recorder.py:215 SwapAccrualRow` と `trace_tables_for(swap_modeled=...)`、`trace/manifest.py` `trace/result.py` `engine/run_end.py` `domain/policies.py`
- 事実: スワップ分岐が loop.py に直に入っている。分離候補だが D29 の変更中。
- 調査の提案: 別セッションの完了後に再確認。それまで指摘を計画に入れない。
- 影響: あり得る
- 同等性の確かめ方: —
- 規模・確度: M ・推定
- D35 での扱い: 計画に入れない（スワップの作業の後に調べ直し）。

#### STR-5 広い except と assert の位置
- 場所: `strategy/runtime/evaluator.py:1622`（`except Exception` → `_EvaluationFailure(_data_error(...))`）、`strategy/compiler/validate.py:578`（`except Exception`、コメントに D05 §5.6 検査 e）。`assert` は loop.py 6、evaluator 6、validate 5、compiled 1。すべて `# noqa: S101` つきで型の絞り込み用。`type: ignore` は evaluator.py:2057（`max_age: object` の引き算）、:2642（`action=action`）、recorder.py:601 の 3 つ。
- 事実: except は文書で決められた扱い（部品の例外を失敗として記録）。assert は不変条件の表明だが `python -O` で消える。
- 調査の提案: 例外は触らない。`loop.py:787-826` の `dict[str, object]` + assert 4 回は、小さな dataclass のバケットにすると assert と型の絞り込みを消せる（S）。
- 影響: なし
- 同等性の確かめ方: `tests/semantics/backtest/test_engine_semantics.py`（公開イベントのまとめ方）
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2（広い例外の捕捉 BLE001 と assert S101 の規則を有効にするとき、既存の注記がそのまま規約になる。決定 2）。dataclass のバケット化（loop.py の assert 除去）は計画に入れない（loop.py の本体に触る。任意の小改善）。

#### STR-7 `dict[str, Any]` / `dict[str, object]` で運ぶ構造
- 場所: strategy / backtest で `dict[str, object]` 18、`Any` は recorder.py に 4（注釈解析のため）。`loop.py:789 bucket: dict[str, object]`、`evaluator.py:358 _initial_states -> dict[str, object]`（部品の状態は部品ごとの型で、ランタイムは中身を知らない作り）。
- 調査の提案: 部品の状態は意図された設計（`state_spec` が型を宣言）。loop.py の 1 か所だけ直す（STR-5 と同じ件）。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（意図された設計。loop.py の 1 か所は STR-5 の扱いと同じ）。

#### STR-8 命名の揺れ（同名で意味が違う）
- 場所: `_resolved_window` が `strategy/runtime/evaluator.py:541` と `strategy/compiler/validate.py:1034`。
- 事実: コンパイラ側は窓を具体値に置換、ランタイム側は受け口の形に包む。意味が違う。
- 調査の提案: 名前を変える（片方を `_as_view_window` など）。
- 影響: なし
- 同等性の確かめ方: 既存の試験・mypy・ruff（非公開名なので参照は同じファイル内）
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 2（同じ名前で意味が違う関数の改名。計画ページが挙げる「2 組」の 1 組と推定）。

#### 06 の 3 節 意図された設計（計画から外す候補）
- 境界の型（Protocol）: loop.py の Protocol 7 個（`PublicationFeed` `ExecutionSeries` `IntrabarSeries` `MinuteObservation` など）、`application/ports.py`（`TraceSink` `ResultWriter`）、`strategy/runtime/ports.py` の `MarketDataView` `OutputSink` `StrategyRuntime` など。根拠 D06 第 2 節と §3。F6（backtest は marketdata.domain のみ）のためフィード等はポート経由。実装が 1 つでも維持。
- `catalog/inputs.py` の `*View` Protocol 7 個: catalog が runtime の型を import しないための境界（L2b の層順）。
- evaluator と validate が部品 ID を知らず契約を読む（D05）。部品追加は catalog + initial.py のみ。
- 部品の v1 / v2 並存（`ema.REGISTRATION_V2` など）: `catalog/initial.py` の docstring（D05 §9.2）。`test_a_v2_contract_shares_the_implementation_of_its_v1` が守る。
- `except Exception`（部品の失敗の変換、制約関数の失敗の変換）: D05 §6.2 と §5.6 の検査 e。
- `localcontext(kernel_context())` の局所文脈: ADR-0012・D02 §4.6（桁数 28・ROUND_HALF_EVEN）。`test_the_ema_does_not_depend_on_the_process_decimal_context` が守る。
- 記録の `_hints` の覚え書きを `functools.cache` でなく自前の辞書で書いている: recorder.py:442 のコメント。D26 §2.1 の対策そのもの。
- 判断履歴の「行ごとに平坦化」: D06 §9.1 の規則 1〜3。列の並びは外部仕様（BT-3）。

#### 06 の 4 節 テストの守りが薄い箇所
(a) エンジンの出力を固定している試験
- 全表のダイジェストで固定: `tests/integration/app/test_mt5_run_identity.py`（run_id・結果のダイジェスト・判断履歴の全表のダイジェスト。コードの指紋は `patch.setattr(composition, "code_digest", ...)` で固定し、人工の作業場 `tests/fixtures/mt5/workspace.py` を使う。取引と足内解決を通ることを確認する試験つき）。D26 の PR で作られた。最も強い同等性の守り。
- 手計算の値で固定: `tests/integration/backtest/test_t01_paths.py`（21 試験、約定価格・予約額・残高・最大ドローダウン・費用の内訳・15 表の出力・同じ入力は同じ記録）、`tests/acceptance/backtest/test_conversion_acceptance.py`（20 試験、換算）。
- 意味の固定: `tests/semantics/backtest/*`（7 ファイル 65 試験: 隙間・足内・遅延・コミット・先読み・段階 3）。
- 判断履歴の全文固定は backtest 配下には無い（ダイジェストは上の統合試験のみ）。

(b) 部品と直接の試験
- extreme_price / breakout_trigger / market_order_intent / level_stop_loss / fixed_rr_take_profit: `test_catalog.py`・`test_catalog_stage3.py`（v2）・`test_t02_market.py`・`test_strategy_a_trace.py`
- ema: `test_catalog_stage3.py`（種・紙の追跡値・窓長・文脈独立）、`test_t02_market.py`
- atr: `test_catalog_stage3.py`（Wilder・整列）、`test_observation_and_missing_policies.py`
- price_compare / all_conditions / any_condition / condition_transition: `test_catalog_stage3.py`
- permission_from_condition / constant_condition / condition_filter / trailing_stop: `test_catalog_stage3.py`（trailing は買い・売り・緩めない・同値の 4 試験）
- 入力が欠けたときの部品ごとの動き（`on_missing` の各方針）を網羅する試験は ATR と price_compare だけに見えた（`test_observation_and_missing_policies.py`）。

(c) 守りが無い・薄い製品モジュール
- 直接 import する試験 0 本: `strategy/compiler/capability.py`（`test_compiler_stage3.py` が `check_output_history_windows` だけ呼ぶ。他は間接）、`strategy/compiler/hashing.py`（88 行。契約の識別子の材料。専用の固定値試験は見えない）、`strategy/declarations/validation.py`（150 行）、`backtest/application/ports.py`。
- 1 本のみ: `backtest/execution/cost_model.py`、`fill_model.py`、`emergency.py`、`spread.py`、`admission/request_assembly.py`。
- 取引 0 件の run でも通る経路に偏りがない確認は未了。

前後比較の道具 `tools/ops/regression_digest.py`（463 行）の要約
1. 比べるもの: 2 本の run の成果物（評価 5 表と判断履歴の表の parquet）を、run の識別子・コード・環境・設定のダイジェストなどコードが変われば必ず変わる列を除いて正規化し、SHA-256 を比べる。
2. 手順: 主キーで整列 → 識別子の列を落とし、残りの列の文字列中の識別子を置換 → 前の run に無い列は恒等換算の既定値だけかを別に確認 → 正規化エンコードしてダイジェスト（docstring の手順 1〜5）。
3. 引数: `--before runs/<id> --after runs/<id>`（任意で `--before-evaluation-id` `--after-evaluation-id`）。終了コード 0 一致・1 不一致または失敗・2 入力の誤り。
4. 出力: 2 つのダイジェストと判定、失敗時は表と列の名前だけ。成績の値・価格は出さない。成果物を読むだけで何も書かない。
5. 人工データだけで動かせるか: 動く（人工の作業場 `tests/fixtures/mt5/workspace.py` と `tests/fixtures/synthetic/` で run を 2 本作る。`tests/unit/tools/test_regression_digest.py` が 370 行で自分の入力を作る）。ただし本来の用途は「換算の実装の前後の USDJPY の再現」で、コードのダイジェストを固定しない run 同士を比べるためのもの。リファクタリング前後の比較には `test_mt5_run_identity.py` の固定方式（コードのダイジェストを patch で固定）のほうが安く済む。

#### 06 の 5 節 調べきれなかったこと
- 実際の時間の計測（プロファイルは禁止）。BT-3 の効果は推定。
- `evaluation/adapters/fs_store.py` の parquet 書き込み（担当外）と、manifest の書き出し側。
- 各エラーの文面を固定している試験の有無（STR-2 の同等性）。
- `backtest/domain/policies.py` `portfolio/conversion.py` の細部（Decimal の足し算の順の洗い出しは loop.py・account.py・execution までで、conversion.py は min / max のみ確認）。
- スワップ関連の指摘（BT-6）は別セッションの完了後に再確認。
- 決済 4 経路が文書で決められた分割かの確認（D06 の該当節は未読）。

---

### A.7 運用の道具 tools/ops/ の調査（調査報告 07、指摘 ID の接頭辞 OPS-）

範囲の形: 調べ方は静的な読みのみ。tools に依存の規則（import-linter の契約）は無い（契約はすべて src 内）。src から tools への import は 0 件（src の `refill_report` は docstring の言及だけ）。`launchctl` を呼ぶコードは無い（`cli.py` の `launchd-plist` は定義の文字列を作るだけ）。

| 区画 | ファイル / 行 | 責務 | 主な依存 |
|---|---|---|---|
| 実行器（research_runner/） | 24 / 約 1.11 万（runner.py 4750） | 研究の一巡を無人で進める | hypothesis_cards、runner_ci の model / routine（片方向） |
| ops 直下 | 約 0.51 万（refill_report 1545、audit_usdjpy_history 1199、research_history_gaps 627、run_experiment 549、claude_review 519、regression_digest 463、codex_review_poll 244） | 補充の報告・監査・前後比較・レビュー補助 | src の app / marketdata |
| カードの道具（hypothesis_cards/） | 13 / 約 0.31 万 | カードの書式検査・生成・待ち行列 | src の strategy.compiler と app.config.loader |
| CI の台帳検査（runner_ci/） | 8 / 約 0.18 万 | CI でのカード・台帳の機械検査 | hypothesis_cards.card を再利用 |
| swap_ingest/・swap_discrepancy/ | 各 11 | 別セッション変更中。中身は読んでいない | - |

- 実行器（`runner.py`）は `Runner` 1 クラスにメソッド 171 個（4374 行）。外の世界は `ports.py` の Protocol（Git・GitHub・Processes・System・Evaluation・Workers・GateCheck・Clock）経由で、実体は `adapters.py`。試験は FakeGit・FakeGitHub を差す形。import は一方向（`streaks.py` だけ runner を import し、`runner.step` は lock を関数内 import）。他に循環は見つからなかった。

#### OPS-1 実行器 runner.py の `Runner` は責務 9 群を 1 クラスに持つ
- 場所: `tools/ops/research_runner/runner.py`:351-4732。メソッド行の目安（報告は 9 群と題するが範囲の記載は次の 8 つ。残り 1 群の記載は報告に無い）:
  1. 432-966: PR の merge 依頼・監視・止まり
  2. 966-1480: 止める・問う・答えを適用
  3. 1510-2790: 段 C1〜C14 の進行
  4. 1905-2090: 作業役の起動・回収
  5. 2862-3390: 実行記録 PR の送付
  6. 3387-4290: 空きの配分とディスク
  7. 4291-4626: 取り出し・発想役・カード PR
  8. 4627-4732: 週の要約
- 事実: 長いメソッドは `_disk_candidates` 200 行、`_worker` 118 行、`_clear_place` 107 行、`_apply_card` 106 行。全メソッドが `self.store`・`self.ports`・`self.paths` と `_Context` を共有する。直接の import 先は 20 前後の自前モジュール。
- 調査の提案: 同じ `_Context` を受ける関数群を、mixin ではなく「関数を別ファイルへ移して `Runner` から呼ぶ」形で切る。最小の第一歩は、状態に触れないブロック（ディスクの候補選び 3487-4290 と週の要約 4627-4732）。
- 影響: なし（移すだけ。状態ファイルの JSON と文面は不変）
- 同等性の確かめ方: `tests/unit/tools/test_research_runner_*.py`（16 ファイル・約 390 関数。`Runner.step()` と Fake ポート経由が中心で分割に強い。ただし OPS-12 の 3 か所は内部名に結びつく）
- 規模・確度: L ・確認済み（outline 実測）
- D35 での扱い: 範囲外: 段階 4 の材料（計画ページ 4 節の表 1 番）。

#### OPS-2 外部コマンドの呼び出しが 10 種の包みに分かれ、期限・失敗の扱いが揺れる
- 場所: tools/ops 内の `subprocess` は 10 ファイル 12 か所（adapters.py:92・692・727、gate.py:52、probe.py:223、runs.py:98、queue.py:125、runner_ci/model.py:58、codex_review_poll.py:78、claude_review.py:104、run_experiment.py 4 か所）
- 事実: `adapters._run` だけが `OSError` を終了コード 127 に変える。`gate.run_quietly` も 127 だが `TimeoutExpired` を含む。`claude_review.run_command` と `codex_review_poll.run_gh` は例外化（`ReviewError`/`GhError`）。`queue.py:125` と `runner_ci/model.py:_git` は `FileNotFoundError` を処理しない。期限（timeout）は `claude_review` 1800 秒・`gate` 20 分・`probe` 15 分だけ。実行器の `adapters._run`（git・gh・sysctl・vm_stat）と `LocalEvaluation` は期限なし。`text=True` と bytes が混在。
- 調査の提案: (a) `hypothesis_cards/queue.py` の git 呼び出しを `adapters._run` と同形の 127 変換に揃える。(b) 期限なしの呼び出しの扱いは設計判断なので別途「要決定」にする。
- 影響: (a) 失敗時のメッセージだけ変わり得る。(b) 無人実行の止まり方に影響（安全に関わるため単独では直さない）。
- 同等性の確かめ方: `tests/unit/tools/test_research_runner_adapters.py`（44 関数）が `_gh`・`_git` の差し替えで守る。queue.py と model.py の失敗系は薄い（OPS-13 の項ではなく 07 の 4 節）。
- 規模・確度: M ・確認済み（期限の有無は grep）
- D35 での扱い: (b) 別件（計画ページ 8 節「実行器の外部コマンドに時間切れが無い」）。(a) は要確認: 失敗時の文面が変わり得て外部仕様（6 節「エラーと報告の文面」）に当たる可能性があり、段階 2 の小さな直しに入れるか判断が要る。

#### OPS-3 台帳のパスと終了コードの定数が tools 内で重複（ARCH-5 の tools 側の確認）
- 場所:
  - `TRIAL_LEDGER`: gate.py:43・runner.py:200・bundle.py:93
  - `REVIEW_LEDGER`: runner.py:201・bundle.py:94
  - `FINAL_LEDGER` 相当の文字列: runner.py:202・bundle.py:157（直書き）・routine.py:41-43・ledgers.py:61-63
  - `CANDIDATE_FIXES`: runner.py:207・routine.py:37
  - `ODYSSEY = ("uv","run","--frozen","odyssey-fx")`: gate.py:44・adapters.py:723（commands.py:33 は文中）
  - `EXIT_NOT_STARTED=127`/`EXIT_TIMED_OUT=124`: detached.py:34・36 と run_experiment.py:73・96。`adapters._run` と `gate` の `127` は数の直書き
- 調査の提案: research_runner 内は `bundle.py`（または新規の小さな `paths.py`）の 1 か所へ集め、他は import。runner_ci は別パッケージなので routine.py の分も import で寄せるか、等値を assert する試験を足す。値は変えない。
- 影響: なし（値同一。文字列の同値を先に試験で固定する）
- 同等性の確かめ方: 等値試験が無い（推定）。先に足す。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 3（定数・終了コード・台帳のパスの統合）。先に段階 1 の「重複した定数が等しいことの固定」。注: ODYSSEY を gate と adapters で別に持つのは意図（gate.py:84 のコメント）で、等値を固定してなければこの指摘に含める。

#### OPS-4 原子的書き込みが research_runner 内だけで 4 通り、台帳追記の fsync は runner.py 内に直書き
- 場所: state.py:311 `write_json`（`.tmp`＋`os.replace`、fsync なし）、workers.py:718（`.{name}.tmp`＋replace）、detached.py:155（`exit_code.txt.tmp`＋replace）、runner.py:472（`_create_issue`。`.tmp`＋replace）、runner.py:3958（追記＋fsync）。tools 全体では swap_ingest/store.py:73 と survey/mt5_api_probe.py:1282 を加え 6 通り。
- 事実: src 側にも 3 系統（`fs_store.py` の mkstemp＋fsync＋link、`final_validation_records.py`、`refill_store.py`）。fsync の有無・一時名・symlink 検査がそれぞれ違う。tools が src のものを使わない理由（app 内の私的関数を使うことになる）は設計上妥当で、src に寄せるのは非推奨。
- 調査の提案: research_runner 内の `.tmp`＋replace 3 か所（state・runner の issue 控え・detached）だけ `state.write_json` 系 1 関数に寄せる。fsync を足す・消すのはしない。
- 影響: あり得る（一時ファイルの名前が変わると、途中で止まった時の残骸の名前が変わる。`.tmp` の名で掃除や照合をしているコードが無いかを先に確認）
- 同等性の確かめ方: 書き込み中断の試験は見当たらない（推定）。
- 規模・確度: S ・確認済み（箇所）／影響は推定
- D35 での扱い: 要確認: 段階 3 の項目一覧（定数・時刻と乱数 ID・読み戻し補助・ハッシュ・表の部品）に原子的書き込みは無い。入れるなら項目の追加が要る。入れないなら計画に入れない。

#### OPS-5 sha256 のバイト列ハッシュ補助が tools/ops 内に 8 通り
- 場所: runner.py:328 `_sha`、workers.py:209 `_sha`、bundle.py:615 `_sha`、runner_ci/model.py:179 `sha256_hex`、run_experiment.py:242 `_sha256(path)`、disk.py:224 `file_digest`（分割読み）、audit_usdjpy_history.py:93、swap_*/stages.py（別セッション）
- 事実: bytes を受けて hex を返す同形が runner・workers・bundle・model の 4 つ。path 版は無い時の戻り値が違う（`None`／例外／タプル）。
- 調査の提案: bytes 版 4 つだけを `runner_ci/model.sha256_hex` か research_runner 内 1 か所へ。path 版は据え置き。
- 影響: なし（同一本体のみ）
- 同等性の確かめ方: ハッシュ値の比較を行う既存試験が多数。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 3（ハッシュの補助。bytes 版 4 つのみ）。audit_usdjpy_history.py:93 は決定 4 で手を入れない。swap_*/stages.py は別セッション。

#### OPS-6 runner.py だけが yaml を直接 import し、カードの再解析が二重
- 場所: runner.py:49・4458・4747。他の tools（`hypothesis_cards/card.py:35`、`runner_ci/records.py:34`）は `odyssey_fx.app.config.loader.load_yaml_mapping`（pyproject の F5c 方針。yaml は app.config だけ）経由。`tools/ops/run_experiment.py:65`・`tools/evaluation_checks`・`tools/viewer` も直接 yaml。
- 事実: F5c は `odyssey_fx.app` だけが対象で tools には効かない。runner.py 4458 は発想役のカードの先頭 2 項目を読むだけの軽い再解析、4747 は id と title の 2 行置換後の確認。`parse_card` に任せられるかは、入力が検査前の生バイトである点が違うので推定。
- 調査の提案: 優先度は低い。やるなら `load_yaml_mapping(path, text=...)` に寄せる（重複キー検出など挙動が違う）。据え置きも可。
- 影響: あり得る（重複キー・タグの扱いで、受理するカードの集合が変わる）
- 同等性の確かめ方: `tests/unit/tools/test_research_runner_intake.py`・flow の発想役まわり。
- 規模・確度: S ・推定
- D35 での扱い: 計画に入れない（挙動が変わり得て優先度が低い。据え置き）。

#### OPS-7 止まりの理由は文字列の識別子を表引き（型検査が効かない）
- 場所: `reasons.py:605-610`（`REASONS: dict[str, Reason]`、`reason()` は `KeyError`）、runner.py の `_stop_card(ctx, card, "CI_FAILED")` 型の直書き（`"[A-Z_]{5,}"` のリテラルが 124 個）、状態は `phase: str = CardPhase.C0.name` と文字列で保存（state.py:130-135）。
- 事実: 理由 30 個のうち、単体試験に名前が出ないのは `WORKER_FAILED` だけ（grep）。誤字は実行時に初めて `KeyError`（無人実行で致命的）。
- 調査の提案: 値は変えず `Final` の定数名か `Literal` の型で誤字を mypy で捕まえる。または「runner.py に現れる全理由の文字列が `REASONS` に在る」ことを静的に確かめる試験を足す（こちらが最小）。保存される文字列は不変。
- 影響: なし（試験の追加のみなら）
- 同等性の確かめ方: 新規の試験で担保。
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 1（計画ページの項目 7「実行器の止まり理由の文字列がすべて表にあることの検査」）。型の導入は計画に入れない。

#### OPS-8 ops 直下の 1 回限りの調査の道具（役目を終えた候補）
- 場所: tools/ops/regression_digest.py（463）、audit_usdjpy_history.py（1199）、refill_report.py（1545）、research_history_gaps.py（627）
- 事実:
  - `regression_digest`: 順 7 の終了条件 G1 の確認用（docstring 冒頭）。呼び出しは自身の試験だけ（`.github`・policy・`.claude`・他 tools から無し。docs/design は D06 の CT-18 表と D08 の言及のみ）。順 7 は 2026-11-06 に終了済み。
  - `audit_usdjpy_history`: 記録文書 `docs/data/audit_usdjpy_2026-10.md` の再現用。D12・D29 に言及。呼び出し元は自身の試験のみ。
  - `refill_report`: `research_history_gaps` を import。src の `composition.py:358`・`refill_inventory.py:3` が docstring で言及。呼び出し元は自身の試験と `tests/unit/marketdata/test_refill_bilateral.py`。
  - `research_history_gaps`: 上の 2 つが import（活きている依存）。
  - 実装は「再現可能な記録」を目的とする設計のため、単純に未使用とは言えない（D12 の表の「欠落一覧の道具」「監査の再現の道具」）。
- 調査の提案: 削除せず、人間に「今後も再現するか」を問う（要決定）。残すなら `tools/ops/archive/` 等へ移す案は import 経路が変わるので触らない。
- 影響: 削除すると docs/data の記録の再現手段が無くなる。
- 同等性の確かめ方: 各ファイルに個別試験あり。
- 規模・確度: L（行数）・推定（用途の判断）／呼び出し元は確認済み
- D35 での扱い: 決定 4 で手を入れない（audit_usdjpy_history・refill_report・research_history_gaps）。regression_digest は要確認: 報告は 1 回限りの候補とするが、計画ページ 5 節（層 3）が実データの前後比較（決定 5）にこの道具を使うので、現役として扱い手を入れない前提でよいか。

ops 直下と区画の分類表（全件。報告が分類したのは OPS-8 の 4 本。それ以外は報告に明示の分類が無く、範囲の形の記述からの推定）

| 道具 | 行数 | 区分 | 決定 4 の 1 回限りの道具に当たるか |
|---|---|---|---|
| `tools/ops/regression_digest.py` | 463 | 1 回限り（順 7 の終了条件の確認用。報告の分類）。ただし計画の実データの前後比較で使う | 境界があいまい（報告は 1 回限りだが、決定 5 の前後比較で現に使う予定。手を入れない点は同じ） |
| `tools/ops/audit_usdjpy_history.py` | 1199 | 1 回限り（記録文書の再現用。報告の分類） | 当たる |
| `tools/ops/refill_report.py` | 1545 | 1 回限り（報告の分類。`research_history_gaps` を import） | 当たる |
| `tools/ops/research_history_gaps.py` | 627 | 部品として現役（上の 2 つが import。報告の記述） | 境界があいまい（出自は補充の報告の道具だが、当たる道具が import する部品。「2〜3 本」に数えるかは決定の文面から読めない） |
| `tools/ops/run_experiment.py` | 549 | 現役（推定。実行器が使う） | 当たらない |
| `tools/ops/claude_review.py` | 519 | 現役（推定。レビューの自動化） | 当たらない |
| `tools/ops/codex_review_poll.py` | 244 | 現役（推定。レビューの自動化） | 当たらない |
| `tools/ops/research_runner/`（24 ファイル） | 約 1.11 万 | 現役 | 当たらない |
| `tools/ops/hypothesis_cards/`・`runner_ci/` | 約 0.31 万・0.18 万 | 現役 | 当たらない |
| `tools/ops/swap_ingest/`・`swap_discrepancy/` | 各 11 ファイル | 現役（別セッション変更中。中身は未読） | 当たらない（スワップの作業の後に調べ直し） |

#### OPS-9 claude の起動コマンドの組み立てが 2 か所
- 場所: `claude_review.py:254`（`claude -p ...`、`CLAUDECODE` を env から除く: 277）、`workers.py:224-260`（`worker_command`、max-turns 付き。docstring が「claude_review の前例」）、`probe.py:219-221`（`CLAUDECODE` を除く同じ処理を再実装）
- 事実: `CLAUDECODE` の除去が claude_review.py・probe.py の 2 か所（workers は包み経由）。モデル名の直書きは tools 内に無い（agents の定義側で指定と推定）。
- 調査の提案: `CLAUDECODE` 除去の 1 行だけ共通化（commands.py に定数）。コマンドの組み立ては目的が違うので据え置き。
- 影響: なし
- 同等性の確かめ方: `tests/unit/test_claude_review.py` と `test_research_runner_probe.py`
- 規模・確度: S ・確認済み
- D35 での扱い: 要確認: 段階 3 の「定数」に含めてよいか（claude_review.py は ops 直下の現役の道具）。小さいので含める案が自然。

#### OPS-10 runner_ci と hypothesis_cards のカード検査は再利用になっており、重複は小さい
- 場所: `runner_ci/records.py:34-43` は `hypothesis_cards.card` の関数を import、`card.py` が `CARD_SCHEMA_VERSIONS`（版 1・2）と `request` の扱いを持つ。`tools/cards/readback.py` も同じ card を import。
- 事実: 書式の版は `card.py` 1 か所。`screening.py` が `strategy.compiler.validate.compile_strategy` を呼ぶので compiler の検証を再実装していない。小さな重複は `_text` が card.py:258 と screening.py:134 で別意味（同名異義）という命名の紛れだけ。
- 調査の提案: 何もしない。名前の紛れは必要なら改名（機械的）。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み
- D35 での扱い: 要確認: `_text` の同名異義の改名を段階 2（同じ名前で意味が違う関数の改名。計画ページは「2 組」とだけ書く）に含めるか。もう 1 組が `_text` か別かは報告からは特定できない。

#### OPS-11 `dict[str, Any]` で運ぶ状態（CardState の 9 フィールド）
- 場所: state.py:142-182（`pr`・`run`・`procs`・`executions`・`checks`・`report`・`sending` ほか）、runner.py の `Any` 27 回。キー名はコメントにだけ書かれる（state.py:136-175）。
- 事実: 状態ファイルは JSON のまま運ぶ設計（docstring「入れ子の値は JSON のまま持つ」）で、`merge_watch`・`clock` など実行器の改修ごとにキーが増える。キーの綴り誤りは実行時にしか分からない。
- 調査の提案: キー名を `Final` の定数（または TypedDict）にするだけなら JSON は不変。ただし再開の互換（古い状態ファイルを読めること）を壊さないよう、型は読み側だけに付ける。
- 影響: なし（キー名・JSON 不変の場合）。誤ると再開時に古い状態が読めなくなる。
- 同等性の確かめ方: `test_research_runner_recovery.py`（47 関数）が再開を守る。状態ファイルの往復の golden は見当たらない（推定）。
- 規模・確度: M ・確認済み（型の形）／効果は推定
- D35 での扱い: 計画に入れない（キー名の型付けは計画の項目に無い）。状態ファイルの往復の固定のみ段階 1（項目 7）。

#### OPS-12 試験が内部名に結びつく箇所は少ない（分割を妨げない）
- 場所: `tests/unit/tools/test_research_runner_disk.py:203`（`Runner._cannot_enter_review` を差し替え）・:382（`runner_module.mark_deleted` を差し替え）、`test_research_runner_stages.py` の `runner._begin_end` 1 回。
- 事実: `monkeypatch.setattr` は tools の試験全体で多くが `GhGitHub._gh`・`socket`・`StateStore.save_*`。runner 内部名への依存は上の 3 か所だけ。
- 調査の提案: OPS-1 の分割時に、この 3 か所を新しい置き場の名前へ直す。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（OPS-1 と同時）。

#### OPS-13 別セッション変更中のスワップ系（再確認が要る）
- 場所: `swap_discrepancy/stages.py:183・1048`、`swap_ingest/early_r.py:797` の広い `except Exception`（`noqa: BLE001` つき）。tools/ops 全体で広い except はこの 3 か所のみ。`_sha256`・`_utc_text` が `swap_ingest/stages.py` と `swap_discrepancy/stages.py` で同名。
- 調査の提案: 別セッションの完了後に再確認。実行器側は広い except が 0 件。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: S ・推定（中身は読んでいない）
- D35 での扱い: 計画に入れない（スワップの作業の後に調べ直し）。ただし要確認: 段階 2 で BLE001 の規則を tools に有効にするとき、この 3 か所の注記が既に付いているので変更は要らない見込み。ハッシュの補助の統合（OPS-5）の対象に swap 側を含めるかは調べ直しの後。

#### 07 の 3 節 意図された設計（計画から外す候補）
- 外部との境界を Protocol（`ports.py`）に出し、実体を `adapters.py` に置く形（D25 §2。実行器の試験が Fake で書ける理由）。
- 状態の保存が JSON のままで入れ子を持つこと（state.py docstring、D25 §2.4）。
- 台帳に書くのはコマンドだけで、実行器は台帳に書かない（runner.py docstring、D25）。台帳パスを別パッケージ（runner_ci）に持つのも検査側の独立のため、と推定。
- 止まりの理由を表 `REASONS` に集める（D25 §4.6・4.7。正本はコード）。
- `tools` に import-linter の契約を課さないこと（pyproject は src のみ）。
- `ODYSSEY = (uv run --frozen odyssey-fx)` を gate と adapters で別に持つのは、gate の確かめが「実行器の Ports.odyssey と同じ」であることを明示するため（gate.py:84 のコメント）。ただし試験で等値を固定していなければ OPS-3 に含める。
- 原子的書き込みを src に寄せない件（tools が app の私的関数を使う方向は契約と設計上避けるべき）。

#### 07 の 4 節 テストの守りが薄い箇所
- `hypothesis_cards/queue.py` の git 呼び出し（コマンドが無い・失敗の経路）: OPS-2 の前に失敗系を足す。
- `runner_ci/model.py` の `_git`・`GitSnapshot`: 同上。
- reasons.py の `WORKER_FAILED`: 名前で参照する試験が無い。
- 台帳パス・終了コードの重複の等値（OPS-3）: 無い（推定）。
- 状態ファイルの往復（古い版の JSON を読んで同じ内容で書き戻す golden）: 無い（推定）。OPS-11・OPS-1 の前に足す。
- runner.py の `_disk_candidates`・`_clear_place`: 試験は `test_research_runner_disk.py`（27 関数）にあるが、分岐の網羅は未確認。
- `codex_review_poll.py`・`claude_review.py` は試験あり（tests/unit/ 直下）。regression_digest・audit・refill_report にも試験あり。

#### 07 の 5 節 調べきれなかったこと
- runner.py の各段（C1〜C14）が「前提の確認→外部コマンド→検査→保存→止まりの記録」をどれだけ同形に繰り返すか。メソッド名の outline までで、本体は `_step`・`_worker` 周辺しか読んでいない。
- `configs/runner/` の YAML（workers.yaml・intake.yaml）とコード内の既定値の二重の定義の全件確認（workers.py 内の既定値は未確認）。
- 環境変数の読み取り（`os.environ` を子の起動の env に渡す 3 か所は確認。設定としての読み取りは見つからなかった）。
- 未使用関数の網羅（ops の全関数について `src tools tests` の grep は未実施。vulture 等の静的解析ツールは使えない制約）。
- `.claude/worktrees/` に 49 個の旧作業木が残り、grep の結果を汚す（git 管理外）。
- swap_ingest・swap_discrepancy の中身（別セッション）。

---

### A.8 調査スクリプト・画面・評価の検査の道具の調査（調査報告 08、指摘 ID の接頭辞 TOOL-）

範囲の形: tools/survey（12 ファイル 11.9k 行 + `aws_mt5_probe/` のシェル 14 本と JSON 2）、tools/viewer（4 / 3.9k）、tools/cards（4 / 1.5k）、tools/evaluation_checks（9 / 3.1k。評価の見分ける力の検査 D31。人工データのみ）、checks/（版管理外。`.gitignore` の `/checks/`。リファクタの対象外）、docs/data の `.py` 2 本（`step7_mechanism_check/count_conversion_records.py` 119 行、`count_staleness_exclusion.py` 150 行。順 7 の機構確認の 1 回限りの数え上げ。中身は開いていない。src/tools/tests からの参照なし）。
- 依存: survey は odyssey_fx の app / marketdata / common を使い、`mt5_api_probe` だけ標準ライブラリのみ（Windows へ単体配備）。他 10 本は `mt5_api_probe` を import。viewer と cards は相互参照（TOOL-5）。
- import-linter の契約は tools を見ない。tools 内の分割・統合は契約に触れない。ruff / mypy の対象には tools が入っている。

#### TOOL-1 survey の 12 本の使われ方の分類（全件の表）
- 場所: `tools/survey/` 12 ファイル。「テスト」は対応する試験の行数。

| ファイル（行） | 目的と根拠 | 今も使う手順 | 区分（報告） | 対応テスト | 決定 4 の 1 回限りの道具に当たるか |
|---|---|---|---|---|---|
| `mt5_api_probe.py`（2267） | MT5 API で過去 tick・1 分足が取れるかの確認（D12 §11.5）。のち time survey・全期間取得・封印取得を同居 | `aws_mt5_probe/*.sh` が Windows に base64 で配備（20_prepare.sh:91-98）。`sealedfetch`/`sealedverify` は封印の定期取得の本番手順（39_sealed_fetch.sh）。`src/app/sealed_intake.py:150` の定数が `SEALED_KIND` を参照（コメント上） | 一部は現役（sealedfetch・fullverify）、probe/compare/timesurvey/fullfetch は役目を終えた | test_mt5_api_probe 315 + test_mt5_full_fetch 559 + test_mt5_final_survey 398 + test_sealed_fetch 535 + test_sealed_fetch_scripts 194 + test_aws_probe_scripts 1183（シェル側） | 境界があいまい（一部現役・一部 1 回限りの同居。どちらにせよ配備物の SHA-256 を検査しているので触らない） |
| `mt5_time_survey.py`（1505） | 時刻の規則の調査（D12 §11.7） | 35_time_survey.sh・37_final_survey.sh から呼ぶ。時刻の規則の表は承認済み | 1 回限り（根拠の再現用） | test_mt5_time_survey 562 + test_mt5_final_survey（共有） | 当たる |
| `mt5_gap_aggregate.py`（922） | 代表 112 週の空白集計（D12 §11.9） | full_period_feasibility・full_period_final・oanda_csv_series_check が `expected_minutes` 等を import | 他の道具の部品として現役 | 456 | 境界があいまい（出自は 1 回限りの調査だが、当たる道具が import する部品） |
| `full_period_feasibility.py`（1249） | 全期間の実行可能性の先行統計（D12、人間の指示 2026-10-17 B） | full_period_final・mt5_platform_crosscheck・mt5_single_run_checks が import | 部品として現役。単体の実行は終了 | 328 | 境界があいまい（同上） |
| `full_period_final.py`（1552） | 最終集計 9 項目（D12 §3-B。規則ファイルを読む） | docs/design の手順（D12）で出力が main の docs/data に置かれる | 1 回限り。規則ファイルの正本は src 側 | 520 | 当たる |
| `mt5_platform_crosscheck.py`（636） | 基盤の受入れと集計の突き合わせ（D12 §11.13 の 15） | 他から参照なし | 1 回限り | 114（薄い） | 当たる |
| `mt5_single_run_checks.py`（1297） | 順 3 の整合判定（D12 §12.5.1 決定）。D17 で順 7 の機構確認にも使用 | 他から参照なし。D17 の手順が名指し | 1 回限りだが D17 の再実行手順に残る可能性 | 1312（本体より長い） | 当たる（D17 の再実行手順に残る可能性があるが、手を入れない結論は同じ） |
| `mt5_full_fetch_estimate.py`（459） | 全期間取得の見積もり（付録 K-16） | aws_mt5_probe/README.md が言及 | 1 回限り（取得は完了済み） | 102（+ test_mt5_full_fetch 共有） | 当たる |
| `oanda_csv_series_check.py`（954） | 配布 CSV の検査（D12-67、付録 K-15） | 他から参照なし | 1 回限り | 309 | 当たる |
| `conversion_staleness_scan.py`（676） | 研究ポリシー第 4 版の事前確認（D18 §4.2）。本番の関数を呼ぶ（D18 の仮置き 9） | `tools/ops/swap_discrepancy/prices.py` と `src/backtest/portfolio/conversion.py` が名前に言及。D29 が参照 | 現役の可能性が最も高い（スワップ作業の根拠） | 517 | 当たらない（スワップの作業の後に調べ直し） |
| `sealed_fetch_plan.py`（398） | 封印取得の要求の一覧（ADR-0037 第 4 項、D03 §16.5） | 39_sealed_fetch.sh が呼ぶ | 現役（定期取得） | test_sealed_fetch 535 | 当たらない |

「決定 4 の約 6 本」の対応（推定）: 報告の「1 回限り」に分類された 6 本（mt5_time_survey・full_period_final・mt5_platform_crosscheck・mt5_single_run_checks・mt5_full_fetch_estimate・oanda_csv_series_check）が、決定 4 の「データ提供元の調査スクリプト約 6 本」と数が一致する。
tools 外の 1 回限り: `docs/data/step7_mechanism_check/` の `.py` 2 本。決定 4 は tools の道具を名指すため、これらは境界があいまい（tools 外。docs/data は開かない約束なので手を入れない）。

- 根拠: 各ファイルの docstring、`grep -rl <モジュール名> docs/design docs/decisions src tools tests .github .claude`（worktrees 除く）。「再現のために残す」と明記した文書は見つからなかった（D12 の本文は巨大で grep の語に当たらず）。
- 調査の提案: 区分「1 回限り」を `tools/survey/` のまま残すか `tools/survey/archive/` のような保管場所へ移すかは要決定。移すときは `tools.survey.xxx` の import 文字列と docs の起動コマンドが変わる。
- 影響: 移動のみなら数値は変わらない。docs/design の `python -m tools.survey.<名前>` の記載と再現手順の文字列は変わる。
- 同等性の確かめ方: 対応試験が一緒に動く（約 5.9k 行）。`ruff`・`mypy`・pytest の収集で確かめる。
- 規模・確度: M ・推定（現役の線引きは人間の判断）
- D35 での扱い: 決定 4 で手を入れない（保管へ移す案 B と削除の案 C は不採用）。分類の表は決定 4 の対象範囲の記録として残す。

#### TOOL-2 mt5_api_probe.py は 1 ファイルの配備単位（意図された設計。割らない）
- 場所: `tools/survey/aws_mt5_probe/20_prepare.sh:26,91-98`、`tools/survey/mt5_api_probe.py:557-566`
- 事実: Windows 側へ単体ファイルを base64 で送り、SHA-256 を照合して配備する。標準ライブラリだけで書かれている（odyssey_fx を import しない。「Windows の Python には時刻帯のデータが無い場合がある」）。2267 行に probe / compare / timesurvey / synctrigger / fullfetch / sealedfetch の 6 段が同居。
- 調査の提案: 割る場合は配備スクリプト・SHA の照合・`tools.survey.mt5_api_probe` を import する 10 ファイルとシェル（37_final_survey.sh:75、39_sealed_fetch.sh:49）をすべて直す必要がある。やらない候補。内部の整理（段ごとのコメント・節）だけなら可能。
- 影響: 割ると配備物の SHA-256 が変わる（記録票・取得記録に残る道具の版の識別が変わる）。
- 同等性の確かめ方: test_aws_probe_scripts（1183 行）が配備手順を守る。
- 規模・確度: L ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節「Windows へ 1 ファイルで配備する調査スクリプト」）。

#### TOOL-3 survey 内の時刻・統計の補助の重複
- 場所（同名・同形の関数）:
  - `_utc` + `_epoch`（epoch 秒 ⇄ UtcTime）: full_period_feasibility.py:350-354、mt5_gap_aggregate.py:318,361、oanda_csv_series_check.py:164-168（`_epoch` は引数が文字列/UtcTime で形が違う箇所あり。mt5_api_probe.py:104 の `_utc(text)` は別物）
  - `expected_minutes`: mt5_gap_aggregate.py:377（TradingCalendar 引数）と oanda_csv_series_check.py:178（セッション引数）。形が違うので統一は不可
  - `write_csv` / `_write_csv`: mt5_gap_aggregate.py:761、oanda_csv_series_check.py:808、full_period_feasibility.py:837、mt5_platform_crosscheck.py:327
  - `sha256_of` / `_sha256`: mt5_gap_aggregate.py:772、oanda_csv_series_check.py:818、mt5_api_probe.py:294 他計 6 か所。`src/marketdata/adapters/mt5_csv_source.py:176 file_sha256` も同じ機能
  - `_git_head`: full_period_feasibility.py と mt5_platform_crosscheck.py
  - 定数の重複: `MINUTE`・`NEW_YORK`・`CALENDAR_DEFAULT`・`TIMEFRAMES_DEFAULT` が 3〜4 ファイルに、`TOOL_VERSION`・`DOCS_MANIFEST_DEFAULT`・`OUT_DIR_DEFAULT` が feasibility と final に
  - `trading_day_label`: full_period_final.py と mt5_single_run_checks.py に別実装（8 行 / 3 行）
  - `_next_month`・`_pairs`・`_iso`: 小さな重複
- 調査の提案: 共通部品を `tools/survey/_common.py` に集めるのは、現役の 3 本（gap_aggregate・feasibility・final。報告の文面のまま。final は TOOL-1 では 1 回限りの分類で矛盾がある）が使う分だけに絞る。1 回限りの道具に手を入れない。
- 影響: なし（同一実装の統合だけ）。ただし `_epoch` 等は形が違う箇所があり、同一性の確認が要る。
- 同等性の確かめ方: 各 test_*.py が関数単位で守る。統合の前に同じ入力の出力比較を 1 本足すと安全。
- 規模・確度: M ・確認済み
- D35 での扱い: 決定 4 で手を入れない（重複の大半は 1 回限りの道具の中・間）。要確認: 部品として現役の 2 本（mt5_gap_aggregate・full_period_feasibility）だけの統合なら決定 4 の外だが、1 回限りの道具（full_period_final など）と同じ定数・関数を共有するため、片側だけを直すと重複が残る。統合する場合は決定 4 の読み方の確認が要る。

#### TOOL-4 viewer・cards・evaluation_checks の HTML 骨組みの 4 重持ち
- 場所: `research_viewer.py:1302-`（`_PAGE` 289 行）、`trade_charts.py:1973-2060`（`_COLORS`/`_SVG_CSS`/`_PAGE_CSS`）、`cards/readback.py:583`（`_PAGE` 82 行）、`evaluation_checks/report.py:721`（`_STYLE` 70 行）
- 事実: 色の変数（`:root{--bg …}`）、`prefers-color-scheme: dark` のブロック、`--accent: #2f6fdb` が 3 か所（research_viewer・readback・report）で別々に持たれている（trade_charts は別の変数名）。
- エスケープ関数 `_esc` の場所（全 5 か所）: `research_viewer.py:467`、`trade_charts.py:1264`、`cards/readback.py:134`、`cards/wiring.py:36`、`evaluation_checks/report.py:204`。report.py だけ `quote=True` を明示（html.escape の既定も True なので挙動は同じ）。`timeframe_name` が research_viewer と trade_charts に重複。`viewer_href` が readback と trade_charts に別の形で存在。
- 調査の提案: 出力の HTML を 1 バイトも変えないなら、共通は `_esc`・`timeframe_name` のような小さな関数だけ。CSS の共通化は出力が変わりうるので「やらない」。
- 影響: 関数の統合だけなら出力は同一。CSS を統合すると HTML 差分が出る。画面は人間が確認済みなので避ける。
- 同等性の確かめ方: HTML 全文の golden が無い（TOOL-9）。先に golden を足す。
- 規模・確度: S（関数のみ）〜M ・確認済み
- D35 での扱い: CSS の統合は触らない（計画ページ 6 節「研究の画面の見た目（CSS）」）。`_esc` と `timeframe_name` の統合は要確認: 段階 3 の「本体が同じ重複」に当たりそうだが、前提の HTML 全文の固定（TOOL-9）は段階 1 の項目に入っていない。入れるなら項目の追加か、「出力が同じ」の確かめ方を別に決める必要がある。

#### TOOL-5 viewer と cards の相互参照
- 場所: `tools/cards/sentences.py:38`、`tools/cards/wiring.py:22` が `tools.viewer.research_viewer.describe_ref`・`timeframe_name` を import。`trade_charts.py:156-157` が `tools.cards.readback`・`sentences` を import。研究の画面（research_viewer）は `tools.cards.readback` の出力ファイルの有無だけ見る。
- 事実: パッケージ名の上は viewer → cards → viewer の循環（モジュール単位では循環していない）。`describe_ref`・`timeframe_name` は表示の名前表で、cards 側に置く方が自然。
- 調査の提案: 名前表を `tools/cards/` か小さな `tools/viewer/names.py` へ移す（関数の同名 re-export を残せば import 先の変更は不要）。
- 影響: なし
- 同等性の確かめ方: test_research_viewer・test_cards_readback・test_trade_charts
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（移動は段階 0〜3 の項目に無い。段階 4 の分割に近い整理）。

#### TOOL-6 tools/cards と tools/ops/hypothesis_cards の分離は意図された設計
- 場所: —
- 事実: D30 §3（仮置き 16・事実 11）に「読み戻しは `tools/ops/hypothesis_cards/` の中に置かない。`.py` を足すと生成の道具の要約値（ハッシュ）が変わる」とある。同様に D31 の 14 番に「道具は新しいパッケージ `tools/evaluation_checks/`（`tools/ops/` の外）」。区分の基準は一貫: ops = 運用・実行器・CI（版管理の台帳に触る）、survey = 調査（1 回限り中心）、viewer / cards = 人間が見る画面、evaluation_checks = 評価の検査。ただし viewer が `tools.ops.hypothesis_cards.card` を import（依存が ops へ向く）。
- 調査の提案: 統合はやらない。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節「カードの道具が 2 つのパッケージに分かれていること」）。

#### TOOL-7 trade_charts.py の関数の大きさと f-string 組み立て
- 場所: `trade_charts.py` の `build`（155 行）・`_scene_svg`（214 行）・`_scene_html`（107 行）。f-string は 161 個、`_esc` を 38 回呼ぶ。research_viewer は f-string 89 個・`_esc` 55 回。
- 事実: HTML/SVG を Python の文字列連結で組む。エスケープは `_esc` で一貫しているが、`_scene_svg` では数値・座標を直接 f-string に入れる箇所と混在。テンプレートエンジンは使っていない（外部依存を増やさない方針と整合）。
- 調査の提案: `_scene_svg` を「軸・ローソク足・線・矢印・注釈」の描画のまとまりに割る（同じファイル内で関数を分けるだけ）。出力は同一にする。
- 影響: 出力同一のはず。golden が無いと証明できない。
- 同等性の確かめ方: 全文の golden（TOOL-9）
- 規模・確度: M ・確認済み（割れ目は推定）
- D35 での扱い: 範囲外: 段階 5 の材料（長い関数の分解）。

#### TOOL-8 研究の画面の `_PAGE` はほぼ CSS と JS の文字列
- 場所: `research_viewer.py:1302-1590`（289 行）。`_CONDITION_ROWS`（765、110 行）、`HIDDEN_VERDICT_NOTES`（265）。
- 事実: ページの枠・CSS・JS を 1 つの三重引用符の文字列定数で持ち、データを JSON で差し込む。`.html` / `.css` に出す案は配備（`python -m` の起動・パッケージのデータ）を変える。
- 調査の提案: やらない。変えるなら全文の golden を先に足す。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: L ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節「研究の画面の見た目（CSS）」）。

#### TOOL-9 画面の HTML 全文を固定する試験（golden）が無い
- 場所: `tests/unit/test_research_viewer.py`（969）、`test_trade_charts.py`（2117）、`tests/unit/tools/test_cards_readback.py`（509）、`test_evaluation_discrimination_report.py`（208）
- 事実: 部分文字列の検査（`in page`）が中心。全文の一致や SHA の固定は無い。同じ入力から同じバイト列になることは readback の 391 行などで 1 回の再生成の比較で守られる（決定性だけ）。試験は人工データだけで動く。
- 調査の提案: リファクタ前に、人工の入力からの全文の SHA-256 を固定する試験を 3 画面分（research_viewer・trade_charts・readback）足す。既存の fixture を使う。
- 影響: 試験の追加のみ
- 同等性の確かめ方: 追加する golden 自体
- 規模・確度: M ・確認済み
- D35 での扱い: 要確認: 段階 1 の項目（1・2・3・4・6 の定数固定・7・8）に画面の HTML 全文の固定は無い。TOOL-4 の関数統合をするなら前提になる。足さないなら TOOL-4 の統合も外す。

#### TOOL-10 survey の起動の入口と引数の定義の揺れ
- 場所: `if __name__ == "__main__"` が survey 10 本（mt5_api_probe.py:2266 など）。`__main__.py` は無し。サブコマンド方式は mt5_api_probe・mt5_time_survey・full_period_feasibility・sealed_fetch_plan の 4 本、他は単一。`build_parser()` を切り出すのは feasibility・final・crosscheck・single_run_checks の 4 本、他は `main` の中で定義。`pragma: no cover` が 4 本の `__main__` にある。
- 事実: 共通の引数名: `--out-dir` 10、`--pairs` 8、`--out` 7、`--root` 5。`--out`/`--out-dir` が混在（viewer・cards は `--out`、survey は `--out-dir`）。
- 調査の提案: 引数名は CLI の外部仕様なので変えない。引数の定義の整理は不要。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節「コマンドの引数名・終了コード・標準出力の文面」）。

#### TOOL-11 広い except・print・未使用
- 場所・事実:
  - 広い `except Exception`: `mt5_single_run_checks.py:1251`（「判定 4 は不合格にして止めない」、コメントで意図あり）、`trade_charts.py:1961`（`noqa: BLE001`、例外の文に値が入りうるので種類だけを出す。D30 §6 の守り）。いずれも意図された設計。
  - print: survey の `print` は 1 本あたり 1〜15 回で、出力の文面は CLI の外部仕様。標準出力に成績の数値を出さない守りは trade_charts・research_viewer のコメントにある。
  - コメントアウトされたコード: 0 件（grep）。
  - 未使用（担当 26 ファイルのモジュール直下の関数・クラス・定数を src/tools/tests/.github 全体で検索し、tests 以外から参照されないもの）: `TIME_SURVEY_BASE_REQUESTS`（`tools/survey/mt5_api_probe.py:634` 定義のみ、他から 0）と `GAP_REQUESTS`（テストからだけ 1 回参照。定義場所は報告に明記が無い）の 2 つだけ。
- 調査の提案: 上の 2 定数は、削除より先に D12 で数の根拠として言及されていないかを確かめる（削除の効果は数行）。
- 影響: なし
- 同等性の確かめ方: —
- 規模・確度: S ・確認済み（検索は文字列一致。動的参照は見ていない）
- D35 での扱い: `TIME_SURVEY_BASE_REQUESTS` は触らない（mt5_api_probe.py は配備物の SHA-256 を検査しているため。計画ページ 6 節）。`GAP_REQUESTS` は要確認: 定義ファイルが mt5_api_probe.py なら同様に触らない、決定 4 の 1 回限りの道具なら手を入れない。いずれにせよ削除しない見込み。広い except の 2 か所は段階 2（検査規則の有効化。trade_charts は注記つき、mt5_single_run_checks.py:1251 の注記の有無は報告に無く、無ければ追加）。

#### TOOL-12 evaluation_checks 内の小さな重複
- 場所: `_is_within` が `output_guard.py` と `reference.py` に重複、`_ratio` が judge.py と full_period_final.py、`_percent` が report.py と research_viewer.py、`_list` が report.py と markdown_html.py（別目的）。いずれも 2〜5 行。
- 調査の提案: output_guard と reference の `_is_within` だけ統合（同パッケージ内）。他は放置。
- 影響: なし
- 同等性の確かめ方: tests/unit/tools/test_evaluation_discrimination_*.py
- 規模・確度: S ・確認済み
- D35 での扱い: 段階 3（本体が同じ重複。同パッケージ内の `_is_within` のみ。本体が同一かは実装時に確かめる）。他は計画に入れない。

#### TOOL-13 `__all__` の有無の揺れ
- 場所: survey の 4 本・cards の 3 本・evaluation_checks の 9 本が `__all__` を持つ。mt5_api_probe 等の大きい survey・viewer の 2 本は持たない。
- 調査の提案: 触らない。
- 影響: —
- 同等性の確かめ方: —
- 規模・確度: — ・確認済み
- D35 での扱い: 計画に入れない（意図された設計・記録のみ）。

#### 08 の 3 節 意図された設計（計画から外す候補）
- mt5_api_probe.py が 2267 行・標準ライブラリのみ・時刻変換を自前で持つ: Windows へ単体配備。odyssey_fx を Windows に入れない。
- survey が本番の関数を使わず自前の集計を持つ箇所: D03 §15.12 は逆（道具と本番で規則を別々に持たせない）。final・crosscheck・scan は規則ファイルや本番関数を呼ぶ。自前の分は Windows 配備の probe 側だけ。
- tools/cards と tools/ops/hypothesis_cards の分離: D30 §3 の仮置き 16 / 事実 11。
- tools/evaluation_checks が ops の外: D31 §2 の 14 番。
- checks/ が版管理外: D31-5 (a)。
- 広い `except Exception` 2 か所: コメントで意図あり。
- 画面の CSS を 4 か所で別々に持つ: 画面ごとに人間が確認済み。CSS の共通化は出力を変える。

#### 08 の 4 節 テストの守りが薄い箇所
- trade_charts.py の `_scene_svg`・`build`: 部分一致の検査のみ。全文の golden を先に足す（TOOL-9）。
- research_viewer.py の `_PAGE`（JS 部分）: 文字列の埋め込みを検査するだけで、JS の動作は検査していない。
- mt5_platform_crosscheck.py（636 行）の試験は 114 行。保管へ移すなら守りは不要だが、触るなら薄い。
- mt5_full_fetch_estimate.py（459）の専用試験は 102 行（取得本体は test_mt5_full_fetch が共有）。
- cards/wiring.py（SVG の配線図）と sentences.py の専用試験は無く、test_cards_readback（509）経由のみ。
- tools/viewer/markdown_html.py（226）の専用試験は無く、test_research_viewer 経由のみ。
- 試験の一覧: viewer 系 test_research_viewer 969 / test_trade_charts 2117（markdown_html は専用なし）。cards: tests/unit/tools/test_cards_readback 509。evaluation_checks: tests/unit/tools/test_evaluation_discrimination_*.py の 8 本（generator・grid・judge・output・report・run・summary・units）計約 1.75k 行。survey の分は TOOL-1 の表。いずれも人工データだけで動く（読む限り実データなし。実行はしていない）。

#### 08 の 5 節 調べきれなかったこと
- docs/data 配下の中身（指示により .py のファイル名と行数のみ）。2 本の .py の再実行手順の有無は不明。
- docs/design/D12（巨大）の中で、1 回限りの調査道具を「再現のため残す」と明記した節の有無。grep の語に当たらなかっただけで、文書にないとは言い切れない。
- swap_ingest・swap_discrepancy の中身（別セッション作業中）。ただし `conversion_staleness_scan` が swap_discrepancy/prices.py から言及されている（TOOL-1 の「現役」の判断は別セッションの完了後に再確認）。
- 試験の収集確認（--collect-only）と ruff は実行していない（静的な数え上げのみ）。
- 報告者がパスの打ち間違いで、リポジトリの外の一時の場所に不要なファイルを 1 つ作った（害なし。パスは省いた）。

---

### A.9 テスト tests/ と CI の調査（調査報告 09、指摘 ID の接頭辞 TEST-）

範囲の形: ast と grep の集計と `pytest --collect-only -q` 1 回（19 秒）。pytest 本体の実行・成績と実データの閲覧はしていない。
- 収集 6371 件（実行 6368・除外 3）。層ごと: unit 5253（うち unit/tools 1244、unit 直下 24 ファイル）、integration 542、semantics 318、acceptance 129、property 63、architecture 56、golden 7。359 ファイル・121,036 行（fixtures 10,948 行を含む）。
- conftest は 2 本（`tests/conftest.py` 5 行、`tests/acceptance/conftest.py` 319 行）。共有部品の置き場は `tests/fixtures/`（`@pytest.fixture` 99 個を 67 ファイルが各自で定義）。
- 巨大ファイル上位: `test_trade_charts.py` 2118 行（89 テスト）、`test_final_validation.py` 1671（60）、`test_evaluate_run.py` 1432（104）、`test_research_runner_recovery.py` 1398、`test_mt5_single_run_checks.py` 1313（94）。テスト関数で 100 行超は 0 本、60 行超は 11 本（最長 92 行 `test_search_run.py`）。
- CI: `ci.yml` は ruff check → ruff format --check → mypy（strict。src・tests・tools）→ lint-imports → `pytest`（1 ジョブ・全件直列）。`ledger.yml` は台帳と定型 PR の検査（`python -m tools.ops.runner_ci`。pytest は走らせない）。所要時間の記載無し。カバレッジ計測・並列実行（xdist）・タイムアウトの設定は無い。
- 実データ・通信の印: `realdata` 2 テスト（`tests/integration/app/test_realdata_experiment.py`）、`network` 1 テスト（`tests/integration/marketdata/test_refill_network.py`）。既定で除外（`addopts`）。除外が外れないことは `tests/architecture/test_pytest_markers.py` が固定。

#### (A) の結論: リファクタリングの前に足すべき守り（報告の優先順・最大 8 件）
「いま main で通っている値」を固定値として写す（設計の値を変えるのではなく、現状を特性化する）。どれも人工データだけで作れる。

1. 保存物の全ファイルの前後比較（既存の同一性試験の拡張）: `test_mt5_run_identity.py` と同じ仕組み（コードと環境のダイジェストを固定、`tests/fixtures/mt5/workspace.py` の人工の作業場、`experiment run`）で、run が書く全ファイル（`experiment_manifest.json`・`experiment_outcome.json`・`report.md`・`manifest.json`・評価の表と `evaluation.json`・判断履歴 22 表）の 1 ファイルごとの SHA-256 の一覧を `tests/golden/` に固定する。parquet はバイト列でなく内容（列名・型・全行。既存の `_trace_digest` と同じ）で比べる。足す場所: `tests/integration/app/test_artifact_tree_identity.py`（新規）。現状は run_id・result_digest・判断履歴の 3 値だけ（TEST-01）。
2. 探索の実験の全体の前後比較: `tests/fixtures/acceptance/t02_workspace.py` で、標準・候補・版 4・版 5・失敗・途中停止の探索を `experiment run` し、`report.md` の全文と版のディレクトリの全ファイルの SHA-256 を固定する。実行ごとに変わる値は `secrets.token_hex`（実行の連番 `execution_nonce`。既存の試験が差し替えている）・`created_at`・ホスト名・PID・絶対パス（`out_base`）。台帳の行は連鎖のハッシュを持つので、まず nonce を固定して台帳ごと固定できるかを確かめる。足す場所: `tests/integration/app/test_search_artifact_identity.py`（新規）、期待値は `tests/golden/evaluation/expected/search_*.md`（TEST-02）。
3. `adapters/report.py`（1014 行）の報告全文: T01 の人工の run（`tests/fixtures/evaluation/traces.py`）から作る単発レポートの全文を golden にする。既存の golden は評価 5 表の TSV までで、報告の Markdown は無い（TEST-02）。
4. CLI の表面の固定: `build_parser()` を辿って、全コマンド（葉 20）の引数名・既定値・必須・選択肢・help 文を JSON に出して `tests/golden/` に固定。あわせて各コマンドの `--help` 出力と、終了コード定数（`_EXIT_OK` 0・`_EXIT_FAILED` 1・`_EXIT_READ_ERROR` 2・`_EXIT_REJECTED_BY_POLICY` 3・`_EXIT_FAILED_POST_RUN_CHECK` 4 ほか）の表。`experiment fix-check` は試験が 0 件（TEST-03）。
5. 探索の記録の読み戻し（`fs_store`）の型ごとの往復: 型ごとに「人工の値 → 書く → 読む → 同じ値、かつ再び書いたバイト列が同じ」を試験にする。固定値のバイト列の SHA-256 も添える。足す場所: `tests/unit/evaluation/test_fs_store_roundtrip.py`（新規）。fs_store は 49 ファイルの試験が import している最大の結節点なのに型ごとの往復が無い（TEST-04）。
6. 最終検証・採用審査の記録バイト列: `final_validation_records` の記録・`adoption_review`（直接の試験 0）・`final_recompute`（直接の試験 0）。時刻（`_now`）と nonce を固定して、`tests/fixtures/final_validation.py` の作業場で記録の JSON を全文固定（TEST-06・TEST-07）。
7. ソースを走査する試験を「パッケージ全体の走査」に直す: ファイルを割ると、割った先が走査対象から外れて試験が空振りで通る（TEST-05）。割る前に、走査対象を `src/odyssey_fx` 全体の rglob + 許可リストへ直し、「対象が 1 件以上ある」ことの assert を足す。
8. 差し替え点の存在と効き目の確認: `composition` の差し替え 10 種（TEST-04）が、差し替えた値を実際に使う経路（例: `code_digest` を差し替えると run_id が固定値に一致する）を持つことの確認。分割後、再公開（re-export）だけして内部では新しいモジュールの名前を呼ぶと、差し替えが静かに効かなくなる。

報告の (A) と計画ページ 4 節の「段階 1 で足すテスト」の対応（D35 での扱いの根拠）:
- (A)1 → 計画の項目 1（段階 1）。(A)2 → 計画の項目 2（段階 1）。(A)3 の単発レポート全文 → 計画の項目 1（`report.md` を含む全ファイル）に含まれる可能性が高いが、単発レポートの全文を独立の golden にするかは要確認。
- (A)4 → 計画の項目 3（段階 1）。(A)5 → 計画の項目 4（段階 1）。
- (A)6 のうち記録バイト列の固定 → 計画の項目 4（「最終検証と採用審査の記録も固定」）。`adoption_review`・`final_recompute` の今の振る舞いの固定 → 計画の項目 5 なので足さない（決定 6）。
- (A)7 → 計画の項目 6 の「ソースを走査するテストの対象を広げる」部分。足さない（決定 6）。
- (A)8 → 段階 4（組み立て役の分割）の守り。足さない。
- 報告の (A) に無く計画に有る項目: 項目 7（止まり理由の文字列がすべて表にある検査・状態ファイルの往復。出所は OPS-7・OPS-11 の同等性の確かめ方）、項目 8（「移動だけ」を確かめる道具。出所は本付録の 4 節「不足するもの」と推定）、項目 6 の「重複した定数が等しいことの固定」（出所は OPS-3）。

#### TEST-01 同一性試験は「MT5 経路の `experiment run` 1 本」だけ
- 場所: `tests/integration/app/test_mt5_run_identity.py:1-192`
- 事実: コードと環境のダイジェストを固定（`patch.setattr(composition, "code_digest", ...)`・`env_digest`。:141-142）して `main(["experiment","run",...])` を 1 回通し、`run_id`・`result_digest`・判断履歴の全表のダイジェストを、リポジトリに書いた固定値（:46-55）と比べる。`result_digest` は評価 5 表の全行なので、受入れ後の snapshot 読み → 戦略 → バックテスト → 判断履歴 22 表 → 評価 5 表 → run 識別子が覆われる。判定: コードを動かしても、固定値と一致することを確かめられる（可）。覆っていない: `report.md`・`experiment_manifest.json`・`experiment_outcome.json`・`manifest.json`・評価の識別子（`run_evaluation_id`）、台帳、探索（版 3〜5）、最終検証、補充（refill）、CLI の標準出力と終了コード（0 以外）、評価単体の `report.py`、受入れ（`data accept`）の出力ファイル。固定値はスワップの別セッションの作業（判断履歴の表 23 の扱い。:109-111 に注記）で変わり得る。
- 調査の提案: (A)1 のとおり、同じ作業場で保存物の全ファイルの一覧を固定する。
- 影響: なし（試験の追加のみ）
- 同等性の確かめ方: このテスト自体がそれ。固定値は main の現状で取る（リファクタリング前に 1 度取り直す。スワップの完了後）。
- 規模・確度: M ・確認済み
- D35 での扱い: 段階 1（計画の項目 1）。固定値の取り直しは段階 0。

#### TEST-02 全文・バイト列の固定が評価 5 表と集約 4 表しか無い（探索の報告・単発レポートに無い）
- 場所: `tests/golden/`（evaluation 2 テスト・marketdata 5 テスト）、`tests/integration/app/test_search_report.py`
- 事実: 報告の Markdown の全文固定は 0 件。`test_search_report.py` は見出し・部分文字列の assert と「同じ成果物から 2 回作って同じ」（:341-356）だけ。`search_report.py` は 3132 行・直接の試験は約 300 行。
- 調査の提案: (A)2・3。
- 影響: なし
- 同等性の確かめ方: 追加する golden 自体
- 規模・確度: M ・確認済み
- D35 での扱い: 段階 1（計画の項目 2。固定できるかは試作で確かめる）。単発レポートの全文（`adapters/report.py`）は要確認: 項目 1 に含めるか独立に足すか。

#### TEST-03 CLI の引数定義と終了コードの表を固定する試験が無い
- 場所: `src/odyssey_fx/app/cli/main.py`（`build_parser`）、`tests/unit/app/test_cli_run_evaluate.py`（`build_parser()` を使うが `run`・`evaluate` の一部だけ）
- 事実: 葉のコマンド 20 を `build_parser()` から列挙して試験の記述と突き合わせた（`09_raw/cli_paths.txt`。字面の照合なので概算）。`main([...])` を通す字面が 0 件のもの: `experiment fix-check`（`fix-check` の語が tests 全体で 0 件）。`data refill plan/fetch/finalize` は別の書き方で `tests/integration/app/test_refill_cli.py` が通している。`data verify-raw-mt5`・`experiment fix`・`experiment fix-show`・`gate judge-violation` は 1〜2 ファイルのみ。引数の既定値・必須・help 文を一覧で固定した試験は無い。`EXIT_` を参照する試験は 9 ファイル。
- 調査の提案: (A)4。
- 影響: なし
- 同等性の確かめ方: 追加する golden 自体
- 規模・確度: S〜M ・確認済み（`fix-check` の 0 件）／推定（他は字面の概算）
- D35 での扱い: 段階 1（計画の項目 3）。

#### TEST-04 試験が `composition`（組み立て役）の内部名を直接差し替える（7 ファイル・22 か所）。fs_store（保存役）は 49 ファイルが import
- 場所（テストが差し替える名前の一覧）:
  - `composition` の差し替え 10 種:
    1. `FileSystemExperimentStore`（7 回。`tests/integration/app/test_search_run.py:238,586,615,648,685,724,754`）
    2. `write_search_report`（`test_search_report.py:820`・`test_search_parallel_variants.py:355`）
    3. `tick_archive_source`（`test_refill_cli.py:192,322`）
    4. `code_digest`・`env_digest`（`test_mt5_run_identity.py:141-142`・`tests/unit/tools/test_regression_digest.py:325-326`）
    5. `readable_surface`・`SnapshotInputs.verified_bars`（`test_search_v5_regimes.py:247-248`）
    6. `load_research_policy_registry`（`test_search_report.py:795`）
    7. `load_refills_for_acceptance`（`test_refill_cli.py:536`）
    8. `_run_use_case`（`test_search_run.py:389`）
    （名前を数えると `_run_use_case` を含めて 10。報告の提案文は「10 種と `_run_use_case`」とも書いており、数え方に揺れがある。）差し替えのファイルは 7 本（上の 6 本 + `test_search_parallel_variants.py`）。
  - `composition` の非公開名の直接参照: `_SearchDailyBars`（3）・`_search_wiring`（2）・`_prepare_search`（2）・`_load_work`・`_IntrabarBars`。公開名では `prepare_search`・`compile_experiment_strategy`・`acceptance_service`（各 4）ほか。
  - 実行器側 `tools/ops/run_experiment.py`: `tests/unit/test_ops_run_experiment.py` が 19 か所、`tests/unit/tools/test_research_runner_*.py` 群が計 約 40 か所（`re_mod.build_charts_command` 7・`spawn_child` 4 ほか）を差し替え。
- 事実: 差し替えは「呼ぶ側のモジュールの名前空間」に効く。`composition` を割って関数が別モジュールへ移ると、(1) 差し替えた名前が無くなって AttributeError（大きな音で落ちる）、(2) 再公開だけ残すと差し替えが効かず別のところで落ちるか、観察型の試験は空振りで通る。`code_digest` を差し替えられないと、同一性試験の run_id が全部変わる。
- 他のモジュールを割ったときの試験への影響の見積もり（報告のまま。確度は推定。集計は ast で、属性アクセスの追跡は module の別名だけ）:
  - `composition` 分割: 試験の直し S〜M（7 ファイル・22 行）
  - `fs_store`: 差し替え 2 か所・非公開名 7 参照（`_exact`・`_search_outcome_of`・`_metric_record_of` ほか）。公開名 54 種を 49 ファイルが import するので、公開名を `fs_store` に再公開すれば試験は無傷（S）
  - `search`（domain）: 公開名 93 種・65 ファイル。非公開参照 0。再公開で無傷、ただし TEST-05 の走査試験が空振りになる
  - `search_report`: 非公開名の参照 47 件（15 ファイル。`_EVIDENCE_NAMES` 系の 4 定数を 8 ファイル、`_read_trades`・`_trade_diagnosis_rows`・`_FIXED_NOTES` ほか）で M
  - `loop`: 9 ファイル・非公開 0（S）
  - `evaluator`: 11 ファイル・公開 2 名（S）
  - `runner`（実行器）: 7 ファイル・`_Context` を 1 か所（S）
  - `cli/main`: 31 ファイルが `main` だけ import、`_write_snapshot`（3）・`build_parser`（1）のみ非公開寄り（S）
- 調査の提案: `composition` を割るなら、差し替えられる名前（上の 10 種と `_run_use_case`）は `composition` に残す。移すなら試験の差し替え先を同じ PR で直す。(A)8 を先に足す。
- 影響: なし（試験のみ）
- 同等性の確かめ方: 差し替えを使う 7 ファイルの合否
- 規模・確度: 見積もりは上のとおり ・推定
- D35 での扱い: 範囲外: 段階 4 の材料（組み立て役の分割。決定 1 = B で今回は割らない）。段階 3 の「現在時刻と乱数 ID の取得」の統合が `code_digest`・`env_digest`・`secrets.token_hex` の差し替え先に触れるなら、差し替えが効き続けるかを段階 3 の PR で確かめる（要確認ではなく注意点）。

#### TEST-05 ファイルの構成に結びついた「ソース走査の試験」（分割・移動で空振りになる／壊れる）
- 場所と固定している内容（一覧。全件）:
  1. `tests/architecture/test_decimal_construction.py:43`: `src/odyssey_fx` を rglob し、`Decimal(` の直接構築を `common/money.py`・`common/canonical.py` だけに許可（相対パスの許可リスト）。
  2. `tests/architecture/test_contract_definitions.py`: pyproject の import-linter 契約の定義（L2c `|` 区切り・`exhaustive`・F1a〜F8 の存在・F5c の source/forbidden/ignore_imports）。パッケージを足すと契約と本試験の期待の両方を直す必要がある（D01 §12）。
  3. `tests/unit/test_package_skeleton.py:25-41`: サブパッケージ名の一覧（`odyssey_fx.app.composition` を含む）の import 可能性と docstring。
  4. `tests/unit/app/test_quality_check_entry.py:51,285-320`: 品質検査の入口が `backtest`・`strategy`・`app.composition` を import しないことを、ファイルの相対パスの一覧（`marketdata/application/raw_verification.py` ほか）と別プロセスの `sys.modules` で固定。
  5. `tests/unit/evaluation/test_regimes_not_judged.py:91` と `test_loss_side_judgement.py:602`: `inspect.getsource(search)` など指定モジュールの AST で `.regimes` の読みが無いことを確認。`domain/search.py` を割ると、割った先は走査されず空振りで通る。
  6. `tests/integration/app/test_final_validation.py:942-945`: `app/composition.py`・`evaluation/application/run_experiment.py` の本文に `final_sources`・`FinalReadGrant` が無いこと（ファイル名の固定）。
  7. `tests/unit/strategy/test_catalog.py:345`: カタログ配下の rglob。`tests/unit/common/test_immutability.py:26`: `common` のモジュール列挙（pkgutil）。`tests/unit/tools/test_runner_ci_routine.py:195`: 許されないパスの一覧に `src/odyssey_fx/app/cli/main.py` など。
  8. 文字列でのモジュール指定（patch 先・`-m`・importlib）: `test_quality_check_entry.py` 10、`test_refill_report.py`・`test_ops_run_experiment.py`・`test_stage5_completion.py` 各 2、ほか 9 ファイルが各 1。
- 空振り（何も見ずに合格する）になる箇所: 上の 5（`domain/search.py` を割ったとき）と 6（ファイル名固定のため、本文が別ファイルに移ると空振り）。4 と 3 は割ると壊れる側（失敗として見える）。
- 事実: 行数・ファイル名を固定する試験は無い（行数の上限を見る試験は見つからなかった）。`tests/unit` 等には `__init__.py` が無く（`tests/__init__.py` と `tests/acceptance` のみ）、試験ファイルの basename は全体で一意（重複 0）。新しい試験ファイルは既存と同名にできない。
- 調査の提案: (A)7。分割 PR のたびに、走査対象を「パッケージ全体 + 許可リスト」に寄せる。
- 影響: なし
- 同等性の確かめ方: 変更前に、走査試験の対象件数が 1 以上であることを assert に足す
- 規模・確度: S ・確認済み
- D35 での扱い: 範囲外: 段階 4 の材料（決定 6 = A で、走査対象を広げるテストは今回足さない）。ただし段階 2 で未使用の削除や改名をするとき、上の 1・3・4・6・7 のファイル名固定に触れないか各 PR で確かめる（要注意点）。

#### TEST-06 最終検証・採用審査・補充の記録のバイト列を固定した試験が無い
- 場所: `src/odyssey_fx/app/final_validation_records.py`（`created_at`・`host`・`pid` を記録: :237-239）、`app/final_validation.py:736,740`（`datetime.now`・`secrets.token_hex`）、`app/adoption_review.py:824`、`marketdata/adapters/refill_store.py:77-80`
- 事実: 記録の JSON を全文で比べる試験は無い。`test_final_validation.py` の 60 テストは `permit[...]` の項目・終了コード・理由の列挙で見ている（:195,321-353,1255 など）。時刻・nonce・ホスト・PID が入るので、固定するには `_now` 系の差し替えが要る。
- 調査の提案: (A)6。時刻と nonce を差し替えて JSON の項目の集合とダイジェストを固定する。
- 影響: なし
- 同等性の確かめ方: 追加する固定値
- 規模・確度: M ・確認済み
- D35 での扱い: 段階 1（計画の項目 4「最終検証と採用審査の記録も固定」）。補充（refill_store）の記録は計画ページの文面に明示が無いので要確認。段階 3 の「現在時刻と乱数 ID の取得」の統合と同じ場所（`final_validation.py:736,740`）に触れるので、固定の方式（`_now` の差し替え先）は統合の後でも効くようにする。

#### TEST-07 製品モジュールのうち「直接の試験が無い」もの（試験が import していない）と 1 本だけのもの
- 場所（`src/odyssey_fx` 250 ファイルを ast で集計。`from X import Y`・`import X`・`from pkg import X` を数えた。相対 import の試験は無い。間接に守られている場合がある）:
  - 0 本（11 ファイル）:
    1. `app/adoption_review.py`（892 行。`experiment review` の統合試験 `test_experiment_review*.py` 経由）
    2. `app/candidate_fix_records.py`
    3. `app/config/decisions.py`
    4. `app/config/models.py`
    5. `app/config/mt5_datasource.py`
    6. `app/config/strategy_parts.py`
    7. `backtest/application/ports.py`
    8. `evaluation/application/final_recompute.py`（519 行。`test_final_run.py` 経由）
    9. `marketdata/application/m1_aggregation.py`
    10. `strategy/compiler/hashing.py`（88 行。契約の識別子の材料。ただし `test_component_descriptions.py` が 21 登録の契約の指紋を固定値で見ており、実質は守られる）
    11. `strategy/declarations/validation.py`（150 行）
  - 1 本のみ（33 ファイル、うち 2 は `__init__` のパッケージ名）: `app/candidate_fixation.py`・`app/final_pending.py`・`app/final_run.py`・`app/quality_check.py`・`app/violation_judgment.py`、`app/config/` の `counting_rules`・`datasources`・`refill`・`scalars`・`symbols`・`verified_raw`、`backtest/admission/request_assembly.py`、`backtest/execution/` の `cost_model`・`emergency`・`fill_model`・`spread`（4 本とも `test_execution.py` に同居）、`evaluation/application/regimes.py`、`marketdata/` の `adapters/csv_source.py`・`application/quality_access_log.py`・`application/raw_verification.py`・`domain/counting_rules.py`・`domain/minute_status.py`、`strategy/catalog/conditions/{logic,transition}.py`・`catalog/inputs.py`・`compiler/capability.py`・`declarations/{description,duration,state_spec}.py`・`runtime/{output_history,supersession}.py`。
- 事実: 全一覧は `09_raw/modcount.json`。0 本と 1 本の合計 44 ファイル（17.6%）。
- 調査の提案: 割る・動かす予定のモジュール（`adoption_review`・`final_recompute`・`m1_aggregation`・`backtest/execution/*`）から先に、固定値の特性化試験を足す。
- 影響: なし
- 同等性の確かめ方: 追加する試験
- 規模・確度: M ・確認済み（集計）／間接の守りの有無は推定
- D35 での扱い: 範囲外: 段階 4・5 の材料（計画の項目 5。決定 6 = A で今回は足さない。段階 2・3 はこれらのファイルの計算に触らない）。

#### TEST-08 CI にカバレッジ・並列・実行時間の把握が無く、hypothesis（性質テストの道具）が決定論になっていない
- 場所: `.github/workflows/ci.yml`、`pyproject.toml [tool.pytest.ini_options]`、`tests/property/*`
- 事実: `pytest` は 1 ジョブで 6368 件を直列に走らせる。カバレッジの計測が無い。`tests/property/` の hypothesis は `@settings(max_examples=N, deadline=None)` のみで、profile・`derandomize`・seed の固定が無い（`grep -rn "register_profile\|derandomize" tests` が 0 件）ので、同じコードでも実行ごとに別の例を試す。`ledger.yml` は pytest を走らせない。
- 調査の提案: リファクタリング前後の比較用に、ローカルで 1 度だけ `coverage` を取って「モジュールごとの行カバレッジ」を控える（CI に足すのは計画の外でよい）。property は決定論の profile を足すか、前後比較の間は seed を固定。
- 影響: なし
- 同等性の確かめ方: 該当なし
- 規模・確度: S ・確認済み
- D35 での扱い: 別件（計画ページ 8 節「カバレッジの計測と、性質テストの乱数の種の固定」）。

#### TEST-09 補助関数の重複（試験間）
- 場所: 補助関数名が 3 ファイル以上で定義されるもの 105 種（`_run` 23、`_load` 18、`_at` 13、`_bars` 13、`_price` 12、`_rows` 12、`_plan` 11 ほか。`09_raw/` の ast 集計）。本体が同一のもの: `_price` 12 定義がすべて同一本体、`_t` 8 定義中 5 が同一（`T = UtcTime.parse` 形の別名は 19 ファイル）、`_load` 18 定義中 最大 3 同一、`_at` 13 中最大 3 同一、`_call` 6 中 3 同一。`_run`（23）・`_workspace`（9）・`_report`（9）・`_repo`（7）・`_write`（7）は本体がほぼ別物（共通化の利益は小さい）。前の報告（統計）の「同一本体 25 組」（`_promote`・`_kill`/`_inject`・`_relabel` ほか）と、工程ごとの同形ファイル 9 組（step5/8/10）は再確認した。
- 事実: 作業場を作る `_call`・`_accept`・`_copy` が `tests/acceptance/conftest.py:85-267`・`tests/fixtures/acceptance/t02_workspace.py:125-201`・`tests/fixtures/mt5/workspace.py` に三重に近い形で存在する。`tests/fixtures/` には既に置き場がある。
- 調査の提案: 本体が同一のものだけ（`_price` 12・`_t` 5・前の報告の 25 組）を `tests/fixtures/` へ寄せる。本体が違うものは触らない。工程ごとの試験（step5/8/10）は過去の記録を守る意図の可能性があり、文書で確認してから。
- 影響: なし
- 同等性の確かめ方: 収集件数 6371 と合否が変わらないこと
- 規模・確度: M ・確認済み
- D35 での扱い: 段階 2（テスト補助の統合。本体が同一のものだけ）。工程ごとの同形ファイル 9 組は触らない（過去の記録を守る意図の可能性。計画ページ 6 節「工程ごとに複製されたテスト」）。

#### TEST-10 非公開名を import する試験は 68 件・29 ファイル。差し替えは 164 か所・54 ファイル
- 場所（テストが差し替える・参照する名前の一覧）:
  - `from odyssey_fx.… import _name` 68 件。上位: `tests/unit/evaluation/test_swap_evaluation.py` 6【スワップの作業の後に調べ直し】、`test_metric_set_v4.py` 5、`tests/acceptance/test_tick_record_model.py` 4、工程ごとの `tests/unit/app/test_step{5,8,10}_h*_*.py` 各 4 が 9 ファイル、`tests/unit/tools/test_swap_ingest_early_r.py` 2【スワップの作業の後に調べ直し】。
  - `monkeypatch.setattr`・`patch` 164 か所の対象: `composition` 22、`re_mod`（`tools/ops/run_experiment`）18、`FakeGitHub` 13、`socket` 9、`StateStore` 7 ほか。標準ライブラリ（`socket`・`shutil`・`os`）や自作の偽物（`FakeGit*`）への差し替えは割る影響を受けない。製品モジュールの内部名への差し替えは約 80 か所と推定。
  - 非公開名の参照が多い製品モジュール: `search_report`（4 定数 + `_read_trades` ほか 47 件）、`composition` 7、`evaluate_run`（`_Rows`・`_Snapshot`・`_annualized_downside`・`_closed_out_return`・`_ordered_snapshots`・`_swap_by_position`）7、`fs_store` 7。
- 調査の提案: 分割 PR は「元のモジュールに非公開名も含めて再公開（`from .x import _name`）」を最初の足場にして、試験の直しを別 PR に分ける。
- 影響: なし
- 同等性の確かめ方: 全件の収集と合否
- 規模・確度: M ・推定（ast の集計。文字列での指定は一部のみ）
- D35 での扱い: 範囲外: 段階 4 の材料。ただし段階 2・3 で非公開名（`_sha`・`_utc_text` 等）を改名・統合する PR は、この一覧に載る試験の直しを同じ PR に入れる必要がある（要注意点）。

#### TEST-11 置き場所の揺れ: `tests/unit` 直下 24 ファイルと D08 の記述の古さ
- 場所: `tests/unit/test_*.py` 24 本（`test_trade_charts`・`test_research_viewer`・`test_refill_report`・`test_mt5_*` 7 本・`test_aws_probe_scripts`・`test_sealed_fetch*`・`test_ops_run_experiment`・`test_package_skeleton` ほか）、`tests/unit/tools/` 51 本。`docs/design/D08_test_strategy.md` §2.1（:113-121）は「単体は `tests/unit/<package>/`・パッケージ構成をミラー」で、`tools/` の置き場を決めていない。同じ表の件数は単体 47 ファイル・885 件・意味論 5・115 などで現状（単体 5253 件）と大きくずれている。
- 事実: 直下 24 本は `tools/ops/` の道具の試験が大半で、D08 の規約外。integration の 3 層（app 410 件・marketdata 98・backtest 21・strategy 13）と、受入が `tests/acceptance/` 直下と `backtest/` にあるのは D08 §2.2 の判断基準どおりに見える。契約行の基準から外れた大型の統合（`test_final_validation.py` など）が integration に置かれるのは D08 §4 の読み替えで意図された設計。
- 調査の提案: 移動はしない（basename が一意で、patch 先・`parents[N]` の相対位置に依存する試験が 114 ファイルあり、移動の利益が小さい）。D08 の件数表の更新は文書の PR に回す。
- 影響: なし
- 同等性の確かめ方: 該当なし
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（試験の移動はしない。計画ページ 6 節「テストファイルの置き場所の移動」）。D08 の件数表の更新は、段階 2 の文書の更新に含めるかを D35 で決める（要確認ではなく、文書更新の候補として記録）。

#### TEST-12 試験の `type: ignore` 393 件の内訳と原因
- 場所・事実: 106 ファイルに分散。種類: `arg-type` 180・`attr-defined` 137・`union-attr` 18・`index` 15・`operator` 10・`type-arg` 7・`assignment` 5・`method-assign` 4・`misc` 4・`comparison-overlap` 3・`override` 2・`no-untyped-def` 2・`list-item` 2・`dict-item` 1・`type-var` 1。上位ファイル: `tests/unit/evaluation/test_deflated_downside.py` 35、`tests/unit/backtest/test_admission.py` 23、`tests/unit/evaluation/test_result_store.py` 18、`tests/unit/tools/test_runner_ci_routine.py` 17、`tests/unit/backtest/test_swap_records.py` 16【スワップの作業の後に調べ直し】、`tests/unit/common/test_reason.py` 14、`tests/unit/marketdata/test_raw_verification.py` 13、`test_conversion_acceptance.py` 13。原因（上位 5 本を読んだ）: (1) 戻り値が基底型・共用体で、`.ratio`・`.budget.trial_budget` など派生の属性を直接読む（`attr-defined`。`test_deflated_downside.py:90-91`、`test_admission.py:205-207`、`test_result_store.py:71-114`）、(2) 不正な型をわざと渡す拒否の試験（`arg-type`。`test_deflated_downside.py:52`、`test_reason.py:108`）、(3) `**options` を型付きの関数へ渡す（`test_runner_ci_routine.py:69,89,154`）。`pytest.raises` は 1135 件。
- 調査の提案: 触らない。製品の型を変える分割をするときだけ、戻り値の型の絞り込みと同時に直す。
- 影響: なし
- 同等性の確かめ方: mypy の合格
- 規模・確度: S ・確認済み
- D35 での扱い: 触らない（計画ページ 6 節「テストの中の型検査の除外 393 件」）。

#### TEST-13 skip / xfail は少なく、除外の守りは固い。実データの同等性は CI の外
- 場所: skip 7 か所（`test_realdata_experiment.py` の実体が無い時、`test_trade_charts.py` と `test_research_viewer.py:562` の node 無し、`test_evaluation_discrimination_output.py` の git 無し、`test_research_runner_bundle.py` の root 実行、`test_sealed_window_config.py:79` の浅い履歴）。xfail 0 件。
- 事実: CI で走らない守り: `realdata` 2 テスト（承認済み snapshot の実体を使う実データの run。研究履歴は能力検査で止まり、一部の年は完走・評価まで。値は開いていない）と `network` 1 テスト（Dukascopy の提供元の時間ファイル）。実データでの前後比較は `tools/ops/regression_digest.py` で手動に行う運用で、CI の自動化は無い。
- 調査の提案: 触らない。リファクタリング後の実データ run との照合は人間が `regression_digest` で行う手順を計画に入れる。
- 影響: なし
- 同等性の確かめ方: 該当なし
- 規模・確度: S ・確認済み
- D35 での扱い: 計画に入れない（試験の構成は触らない。実データの前後比較は計画ページ 5 節の層 3・決定 5 で既に扱う）。

#### TEST-14 リポジトリの追跡ファイルの状態に依存する試験（動かさない前提のもの）
- 場所: `tests/unit/marketdata/test_tracked_snapshots_unchanged.py`（`data/snapshots` の追跡済み 3 件の manifest と検査報告を読み、識別子の再計算を照合。価格は読まない）、`tests/unit/app/test_research_policy_v{3,4,5}_file.py`・`test_config_research_policy.py`（設定ファイルのダイジェスト固定）、`tests/unit/strategy/test_component_descriptions.py`（21 登録の契約の指紋 31 個と戦略ファイルの定義ハッシュの固定値）、`tests/unit/app/test_step{5,8,10}_h*_*.py`（`docs/`・`research/` の記録を読む。中身は未確認）、`tests/unit/marketdata/test_mt5_negative_spread.py`・`test_mt5_rules.py`（固定のダイジェスト）。リポジトリ根の相対位置（`parents[N]`）で読む試験は 114 ファイル。
- 事実: これらは「リファクタリングで値が変わらないこと」の既存の強い守りで、とくに契約の指紋の固定値は strategy/compiler/declarations の分割の同等性を直接守る。逆に、`configs/`・`docs/`・`research/` の移動・書式整理は多数の試験を壊す。
- 調査の提案: 守りとして計画に明記する。ファイルの移動は計画から外す。
- 影響: なし
- 同等性の確かめ方: 現状のまま
- 規模・確度: S ・確認済み（`test_step*` の読む先は推定）
- D35 での扱い: 計画に入れない（意図された設計・記録のみ。守りとして D35 に明記する）。

#### 09 の 3 節 固定している試験の一覧と「前後比較として使えるか」
「前後比較」は、リポジトリに入った固定値（または固定の期待ファイル）と比べるもの。「同一実行内」は、同じ試験の中で 2 回作って一致を見るだけで、リファクタリングの前後は比べられない。

| 試験 | (a) 入力 | (b) 通る経路 | (c) 比べるもの | (d) 期待値 | 前後比較に使えるか |
|---|---|---|---|---|---|
| `tests/integration/app/test_mt5_run_identity.py`（3 テスト） | 人工の MT5 1 分足（`tests/fixtures/mt5/workspace.py`。リポジトリの設定を写す） | 受入れ → snapshot → run → 判断履歴 22 表 → 評価 5 表 → 結末記録（`experiment run`） | `run_id`・`result_digest`（評価 5 表）・判断履歴の全表の内容ダイジェスト（`run_id` 列を除いた版も） | リポジトリ内の固定値 4 つ | 可（最強） |
| `tests/golden/evaluation/test_evaluation_golden.py`（2） | T01 の人工の判断履歴（`tests/fixtures/evaluation/traces.py`） | 評価のみ（`EvaluateRun`。実行識別子は置換） | 評価 5 表の TSV の全文 | `tests/golden/evaluation/expected/*.tsv`（5 ファイル） | 可（評価単体） |
| `tests/golden/marketdata/test_aggregation_golden.py`（5） | 人工の 1 時間足 | 集約（4h・日足） | CSV 全文 | `expected/*.csv`（4 ファイル） | 可（集約単体） |
| `tests/unit/strategy/test_component_descriptions.py` | カタログの全登録（21）・戦略ファイル | 契約の構築・指紋 | 契約の指紋と戦略定義のハッシュ | 固定値 31 | 可（契約の指紋） |
| `tests/unit/app/test_research_policy_v{3,4,5}_file.py` ほか | `configs/` の方針ファイル | 設定の読込・ダイジェスト | ダイジェスト | 固定値 | 可（設定） |
| `tests/unit/marketdata/test_tracked_snapshots_unchanged.py` | 追跡済みの snapshot の manifest（3 件） | 読み戻しの照合 | 識別子の再計算 | 固定の識別子 3 | 可（読み戻し） |
| `tests/integration/backtest/test_t01_paths.py`（21）、`tests/acceptance/test_stage2_completion.py`（23）、`test_conversion_acceptance.py`（20）、`tests/semantics/backtest/*`（74） | 人工（T01・T02 の手計算） | 受入れ → バックテスト → 評価（直接呼び出しと CLI の両方） | 手計算の値（価格・残高・費用・損益）。15 表の出力 | 試験の中に値を書いた | 可（値の固定。バイト列ではない） |
| `tests/semantics/{evaluation,marketdata,strategy}/*`（計 244 テスト） | 人工 | 各層の意味論 | 契約行ごとの値・状態 | 試験の中 | 可（意味。出力の全文ではない） |
| `tests/acceptance/test_stage{3,4,5}_completion.py`・`test_tick_record_model*.py` | 人工 | 受入れ → run → 評価 →（4: `reproduce` を別プロセス、5: 探索 1 本） | 値の固定 + `reproduce` の一致 | 値は試験内。reproduce は同一実行内 | 一部のみ可。`reproduce` と「2 回作って一致」は同一実行内 |
| `tests/integration/app/test_search_report.py`（約 25） | T02 の人工の作業場 | 探索 → レポート | 見出し・部分文字列・終了コード。同じ成果物から作り直して同一バイト | 部分文字列。バイト一致は同一実行内 | 不可（全文の固定なし） |
| `tests/unit/tools/test_regression_digest.py` | 人工の run 2 本 | 道具の自己検査 | 2 本のダイジェストの一致 | 同一実行内 | 道具の試験であり、前後比較の固定値ではない |
| `tests/property/*`（63） | hypothesis の生成 | 共通・評価・市場データの不変条件 | 性質（決定論・冪等・分割） | なし（seed 固定なし） | 不可 |

#### 09 の 4 節 前後比較の道具を作るときの再利用と不足
- 既存で再利用できるもの:
  - 人工データの生成: `tests/fixtures/synthetic/{market,snapshots}.py`（決定論。乱数を使わない。D08 §9）、`tests/fixtures/mt5/{market,run,workspace,conversion_workspace}.py`（MT5 の `experiment run` が通る作業場。`build_mt5_workspace`）、`tests/fixtures/acceptance/t02_workspace.py`（探索・最終検証が通る作業場）、`tests/fixtures/final_validation.py`・`final_conversion.py`（最終検証）、`tests/fixtures/evaluation/*`（評価・探索の部品）。
  - 固定の足場: `tests/fixtures/backtest/harness.py` の `CODE_DIGEST`・`ENV_DIGEST`、`FIXED_LOCK_TEXT`（`uv.lock` の固定の文面）。
  - 比較の道具: `tools/ops/regression_digest.py`（run の識別子・コード・環境・設定のダイジェストなどを落として 5 評価表 + 判断履歴を SHA-256 で比べる。人工の run でも動く）。ただし評価表と判断履歴だけで、report.md・manifest・台帳は見ない。
- 不足するもの:
  1. pytest の外で「前の main」と「後の枝」の両方で同じ場面を作って保存物一式を書き出す起動口（現状は fixture が pytest 前提の `tmp_path_factory`）。
  2. 保存物の木全体を走査して、ファイルごとの内容ダイジェストの一覧を作る関数（parquet は列名・型・全行で、JSON は正規化して）。
  3. 実行ごとに変わる値の固定・正規化: コードのダイジェスト・環境のダイジェスト（`composition.code_digest`・`env_digest` の差し替え）、探索の実行の連番（`secrets.token_hex`。`composition.py:2727`）、`created_at`・ホスト名・PID を書く記録（`fs_store.py:4572-4573`、`final_validation_records.py:237-239`、`review_store.py:389-391`、`quality_access_log_store.py:112-114`、`refill_store.py:77-80`）、tmp の絶対パス（探索の台帳の束縛 `ledger_execution.json`・`out_base`）、受入れの `created_at`（`composition.py:327`）。これらは `fixtures` の作業場の側でまだ全部は固定されていない（推定）。
  4. コードのダイジェストは `odyssey_fx` の全 `.py` の相対パスと内容で決まる（`common/canonical.py:219-242`）ので、ファイルを動かすと run の識別子が変わる。固定値に差し替えた上で比べる必要がある（既存の同一性試験の方式）。
- 手順の案（報告のまま）: (1) main で上記の木のダイジェスト一覧を 1 度作って `tests/golden/` へ commit、(2) 各リファクタリング PR で pytest が一覧と比べる。実データの run は `regression_digest` で人間が比べる。

#### 09 の 5 節 意図された設計（計画から外す候補）
- 層ごとの置き場（unit / semantics / integration / acceptance / property / golden / architecture）と「契約行の充足は層を問わない」: D08 §2.1・§2.2・§4（Q1 決定）。
- 同一性試験が「コードのダイジェストを固定値に差し替える」方式: 同ファイルの docstring と ADR-0006（run 識別子にコードのダイジェストを含む）。
- `realdata`・`network` の印の既定除外と CI で走らせない運用: D08 §12・D07 §23.3・D03 §14.16、`test_pytest_markers.py` が固定。
- import-linter の契約定義そのものを固定する試験: D01 v2 §6・§13（契約が空でも成功してしまうため）。
- 工程ごとの試験の複製（step5/8/10）: 過去の記録を守る意図の可能性（文書での確認は未了。TEST-09）。
- 各試験が人工データの作業場を自前で組む: D08 §9（人工データ生成仕様）。

#### 09 の 6 節 テストの守りが薄い箇所（リファクタリング前に足す）
1. 保存物の全ファイルの固定（report.md・manifest・outcome・台帳・評価の識別子）: 今は 3 つの値だけ（TEST-01）
2. `search_report.py`（3132 行）の全文: 版 3・4・5・失敗・途中停止の報告の golden が無い（TEST-02）
3. `adapters/report.py`（1014 行）の全文（TEST-02）
4. `build_parser` の全定義と終了コードの表、`experiment fix-check`（試験 0）（TEST-03）
5. `fs_store` の型ごとの往復（TEST-04）
6. `app/adoption_review.py`（892 行・直接 0）・`evaluation/application/final_recompute.py`（519 行・直接 0）・`marketdata/application/m1_aggregation.py`（直接 0）（TEST-07）
7. 最終検証・補充の記録のバイト列（TEST-06）
8. `application/mt5_acceptance.py`（953 行・6 テスト）の `convert_minutes`・`_build_series`・`reaccept_mt5`（前の報告 MKT）

#### 09 の 7 節 調べきれなかったこと
- CI の所要時間（記載なし。実行していない）と、各試験の実行時間・遅い試験。
- 差し替え約 80 か所の対象のモジュール別の正確な内訳（ast は `monkeypatch.setattr(<別名>, …)` と文字列の対象だけを追った。fixture 経由・`patch.object` の引数がオブジェクトのものは概算）。
- 探索の実行・最終検証・補充の保存物に、tmp の絶対パスやホスト・時刻が何か所入るかの網羅（TEST-02・06 の固定の可否は、実際に 1 度木のダイジェストを取る試作で確かめる必要がある）。
- `tests/unit/app/test_step{5,8,10}_h*_*.py` が読む `docs/`・`research/` の中身（開かない約束のため）。
- スワップ関連の試験（`test_swap_*`・`tests/unit/tools/test_swap_*`）は別セッションの完了後に再確認が必要。

---

### A.10 未使用のコードの指摘（調査報告 06〜09 の担当分。全件）

| 名前 | 場所 | 状況 | D35 での扱い |
|---|---|---|---|
| `has_processed` | `src/odyssey_fx/backtest/domain/account.py:151` | src と tools に呼び出し元なし。tests に 7 回。エラー文面 account.py:178 が言及。D06 §4.4 の公開 API の可能性 | 要確認（BT-5 参照） |
| `budget_per_unit` | `src/odyssey_fx/backtest/domain/policies.py:275` | 未使用ではない（同じファイル内の :296 から呼ばれる） | 計画に入れない |
| `TIME_SURVEY_BASE_REQUESTS` | `tools/survey/mt5_api_probe.py:634` | 定義のみ。他から 0 | 触らない（配備物の SHA-256 を検査しているため） |
| `GAP_REQUESTS` | 定義場所は報告に明記なし（`tools/survey/` 内） | テストからだけ 1 回参照 | 要確認（TOOL-11 参照） |

- 報告 07（tools/ops）は未使用関数を網羅できていない（`src tools tests` の grep が未実施。調べきれなかったこと）。1 回限りの候補は OPS-8 の道具 4 本で、呼び出し元が自身の試験だけだが「再現可能な記録」が目的の設計。
- 報告 09 の「直接の試験が無い」製品ファイル 11 本は未使用ではない（TEST-07）。
- 計画ページの「確実な未使用 24 件（製品 5、道具 6、テスト 13）」の内訳は、本付録の 4 報告（06〜09）とは別の報告（01〜05）が主な出所で、ここに写した分は上の表の範囲。

---

### A.11 段階 4・5 を再開するときの材料のまとめ（今回は範囲外。決定 1 = B）

段階 4・5 を再開するときは、**先に決定 6 で足さなかった守り（本体 第1.3節の 3 行目）を足してから**行う。詳しい分け方と根拠は各指摘にある。ここは索引と、計画のページの表の写し。

#### A.11.1 段階 4: 分割するファイル（計画のページの表。危険の低い順）

| # | ファイル（e71b96c の時点の行数） | 分け方 | 詳しい指摘 |
|---|---|---|---|
| 1 | 実行器 `tools/ops/research_runner/runner.py`（4,750） | 状態に触れない塊から（ディスクの候補選び、週の要約）。指紋に入らない。実行器が動いていない時に行う | OPS-1（責務の群と行の範囲）、OPS-12（試験が内部名に結びつく 3 か所）、STAT-22 |
| 2 | 保存役 `src/odyssey_fx/evaluation/adapters/fs_store.py`（5,083） | 7 つ: run の書き込み / run の読み戻し / 実験の記録 / 探索の読み戻し / 探索の書き出し / 試行台帳 / 再現と局面 | EVAL-01（行の範囲）、EVAL-14、STAT-14 |
| 3 | 探索の規則 `evaluation/domain/search.py`（4,463） | 試行台帳の約 850 行と、評価基準の型の約 700 行を別ファイルへ | EVAL-02、STAT-15 |
| 4 | 探索の報告 `evaluation/adapters/search_report.py`（3,132） | 報告の節ごと | EVAL-03 |
| 5 | 組み立て役 `app/composition.py`（3,599） | 5 つ: 受入れ / run と実験 / 探索 / 報告と再現 / 補充。テストが差し替える 10 個の名前は元の場所に残す | ARCH-1（行の範囲）、ARCH-2・APP-6（最終 run が非公開名 6 つを import）、APP-1（指紋の差し替えの落とし穴）、APP-2（テストが差し替える名前の一覧） |
| 6 | コマンドの入口 `app/cli/main.py`（2,400） | 引数の定義 / コマンドの処理 / 入口 | APP-4、APP-5（変えてはいけない面の一覧）、ARCH-12 |
| 7 | 最終検証 `app/final_validation.py`（2,311） | 候補の読み込みと、記録の書式を別ファイルへ | APP-7 |
| 8 | 市場データの 3 本（補充の型・受入れ・Parquet の保存。計 4,624） | 各ファイルの責務の切れ目で 3〜4 つずつ | MKT-2、MKT-5、MKT-8 |
| 9 | 戦略の検査 `strategy/compiler/validate.py`（1,652） | 検査の段ごと | STR-2 |
| 10 | 主ループ `backtest/engine/loop.py` と戦略の実行 `strategy/runtime/evaluator.py`（計 6,090） | 状態を持たない部分だけ（境界の型 7 個、単独の関数、入力の解決）。**主ループの本体は割らない** | BT-1、STR-1、BT-2（演算の順序に依存する箇所） |

#### A.11.2 段階 5: 分解する長い関数

| 関数 | 行数 | 分け方 | 詳しい指摘 |
|---|---|---|---|
| 補充の検証 `validate_refill`（`marketdata/application/refill_validation.py:306`） | 409 | 9 つの段へ 1 段ずつ。入力が単純な 3 段から。処理の順序と報告の並び・文面を保つ | STAT-01、MKT-1 |
| 引数の定義 `build_parser`（`app/cli/main.py:182`） | 385 | コマンドごとの関数へ。引数の定義の順序を保つ | STAT-02、APP-4 |
| ほか 100 行を超える関数（src+tools で 89） | — | 計算系（`_build_metrics`・`assess_entry`・`build_variant_outcome`）は数値が変わりうるので触らない側 | STAT-02、EVAL-10、TOOL-7 |

#### A.11.3 再開の前に足す守り（決定 6 で今回は足さなかったもの）

1. 分割・分解の対象の今の振る舞いの固定（計画のページの段階 1 の項目 5）: 補充の検証、MT5 の受入れ（953 行に 6 試験）、1 分足の集約（専用の試験なし）、採用審査（直接の試験 0）、最終の再計算（直接の試験 0）。TEST-07・MKT-12・EVAL-16 の一覧。
2. ソースを走査する試験を「パッケージ全体の走査 + 許可リスト + 対象が 1 件以上の assert」に直す（項目 6 の一部）。空振り（何も見ずに合格）になる箇所は TEST-05 の 5（`domain/search.py` を割ったとき）と 6（ファイル名の固定）。割ると壊れる側（失敗として見える）は TEST-05 の 3・4。
3. 差し替え点の存在と効き目の確認（TEST の (A)8）: 組み立て役の差し替え 10 種が、差し替えた値を実際に使う経路を持つこと。分割後に再公開だけして内部で新しいモジュールの名前を呼ぶと、差し替えが静かに効かなくなる（APP-1・TEST-04）。
4. 画面の HTML の全文の固定（TOOL-9。画面まわりを触るなら）。

#### A.11.4 テストが差し替える・参照する名前（分割のときに必ず確かめるもの）

- 組み立て役（`composition`）: APP-2 と TEST-04 の一覧（差し替え 10 種、非公開名の直接参照 6 つ）。
- 保存役（`fs_store`）: 非公開名 7 参照（`_exact`・`_search_outcome_of`・`_metric_record_of`・`_evaluation_standard_of`・`_run_config_of` ほか）、公開名 54 種を 49 ファイルが import（TEST-04・EVAL-01）。
- 探索の報告（`search_report`）: 非公開名の参照 47 件・15 ファイル（TEST-04・TEST-10）。
- 実行器（`runner`）: 3 か所（OPS-12）。
- 全体: 非公開名を import する試験 68 件・29 ファイル、差し替え 164 か所・54 ファイル（TEST-10）。

---

### A.12 スワップ関連のコードの調べ直し（v1.0 案。指摘 ID の接頭辞 SWAP-）

本体の始める条件 (c) と段階 0 の PR 0-2（本体 第3.1節・第4.2節）の調べ直しの報告（版管理の外の `refactor_survey/10_swap_resurvey.md`。再起動で消える場所なので、後で作業を再開できる粒度でここに写した）。

- 基点: main **ab0defb**（調査の時点 e71b96c からの差分）。この節の行番号・件数はすべて ab0defb の時点。
- 方法: 読むだけ。`git diff e71b96c ab0defb`、`git grep -nw`（`.claude/worktrees/` は対象外）、`ruff check --select BLE001,S101 --no-cache`（読み取りだけ。設定は変えていない）、`ast` の集計、`build_parser()` を import して葉のコマンドを数えた（コマンドは実行していない）。SWAP-12b の 5 つの補助と SWAP-10 の 2 つの補助は、本体 v1.0 案の作成時に `ast` で確かめ直した。
- 開いていない場所: `runs/` `data/` `research/*.jsonl` `research/loops/` `docs/data/` `docs/status/` `docs/runs/` `docs/traces/` `.hypothesis/`。実データと 2024 年以降の値は開いていない・引用していない。
- 変わったファイルの数【事実】: `git diff --stat e71b96c ab0defb` で `src` 29 ファイル（+3,178／-81）、`tools` 5（+69／-393）、`tests` 32（+4,133／-49。うち新規 13）。計 66。`src` の中身は、封印の部分（2024 年以降）のスワップの取り込み（`app/swap_sealed.py` 578 行、`marketdata/application/swap_sealed_intake.py`、`marketdata/domain/swap_checks.py`・`swap_source.py`・`swap_table.py`、`marketdata/adapters/swap_table_store.py`）、最終検証の後継の値の版（`app/final_run.py`・`app/config/swap_successor.py`）、研究ポリシー第 6 版の読込（`app/config/research_policy.py`・`experiment_v2.py`・`experiment.py`・`evaluation/domain/policy_basis.py`）、採用審査の規則 版 3（`evaluation/domain/adoption_review.py`・`app/adoption_review.py`・`evaluation/adapters/review_store.py`）、診断・報告（`diagnostics.py`・`search_report.py`）、関所と許可（`holdout_gate.py`・`quality_permit.py`・`quality_access.py`）、画面（`cli/main.py`・`cli/summary.py`）、組み立て（`composition.py`）。`tools` は、`tools/ops/swap_ingest/{rules,source,checks}.py` の本体を `src` へ移し、道具の側は import の名前を保つだけの薄い再公開になった（-393 行）。`swap_ingest/stages.py` は +7 行（封印の部分のファイルの照合）、`tools/ops/hypothesis_cards/generate.py` は照合 C8（`swap_table` を記録票に写す）。`tools/ops/swap_discrepancy/` は変更なし。
- コードの指紋: `src` が変わったので、すでに調査の時点と別の値（本体 第2節の説明どおりで、追加の論点はない）。
- 各指摘の「本体での扱い」は v1.0 案の時点の閉じ方。正本は本体の第4節・第6節・第7.3節。

#### A.12.1 段階 1（テストを足す）への影響

##### SWAP-1 コマンドの表面が 20 から 21 の葉になった
- 場所: `src/odyssey_fx/app/cli/main.py`（`_add_swap_parsers`・`_run_swap_accept_sealed`・`_add_swap_tables`）
- 事実: `build_parser()` を辿った葉は 21（e71b96c の時点の 20 より 1 増えた）。増えたのは `swap accept-sealed`（引数 `--base`・`--fetch-date`・`--repo-root`）。`--swap-tables` が `run`・`experiment run`・`experiment review`・`experiment reproduce` の 4 つに増えた。終了コードは既存の 0 と 1 を使い、新しい値は無い。標準出力の文面が新しい（封印の部分は値を出さない約束のため、文面そのものが外部仕様）。既存の `tests/unit/app/test_swap_sealed.py` は文を固定していない。
- 確度: 確認済み
- 本体での扱い: PR 1-3 の葉の数を 21 に、`swap accept-sealed` と `--swap-tables` を固定の対象に明記、`swap accept-sealed` の出力の文を人工の入力で 1 件固定（本体 第4.3節）。

##### SWAP-2 最終検証の拒否の理由に新しい値 `SWAP_SEALED_PART_MISSING`
- 場所: `src/odyssey_fx/evaluation/domain/final_validation.py:146`、`app/final_run.py:536-575`
- 事実: 拒否の終了コードは既存の `EXIT_REFUSED`（7。`final_validation.py:200`）。新しいのは理由の文字列だけ。`tests/integration/app/test_final_run.py:643` が 1 か所で参照する。
- 確度: 確認済み
- 本体での扱い: PR 1-3 の終了コードの表は変わらない。理由の列挙の固定は本体が指していないので足さない（PR 1-4 の注）。

##### SWAP-3 単一の実験の保存物の固定（PR 1-1）に、スワップを計上する場面が無い
- 事実: スワップを計上しない run（実験設定に `swap_table` を書かない。書かなければ今と同じで識別子も変わらない）は、既存の `test_mt5_run_identity.py` と `test_policy_v6_swap_entry.py` の PV6-5 が守る。計上する run は新しい保存物を持つ: スワップの計上の表 `SWAP_ACCRUALS`（`backtest/engine/loop.py:1039`、`recorder.py:133`）、取引表のスワップの 3 列（`swap_total_amount`・`swap_accrual_count` ほか）、run の manifest の `swap_modeled` と値の版の参照。これらは `_assert_modeled`（PV6-6）が項目単位で見るだけで、全ファイルのダイジェストの固定は無い。人工の値の版は `tests/integration/app/test_policy_v6_swap_entry.py` が試験の中で作っている。
- 確度: 推定（保存物の全ファイルの一覧は PR 1-1 の試作で確定する）
- 本体での扱い: PR 1-1 に「スワップを計上する単一の実験」の場面を足す。値の版を作る補助を `tests/fixtures/` に出すかは PR 1-1 の仮置き。

##### SWAP-4 探索の報告の全文の固定（PR 1-2）に、第 6 版の場面が無い
- 場所: `evaluation/adapters/search_report.py:2134-2340`（`_RunTrades`・`_RangeTrades`・`_swap_diagnosis_rows`・`_range_trades`）
- 事実: 診断の文面が増えた（計上した run が 1 本でもあれば取引 0 件でも行を出す。計上しない run が混ざれば合計の注記を足す）。PR 1-2 の場面は「版 3・4・5、失敗、途中停止」の 5 つで、第 6 版（計上する探索）が無い。`tests/unit/evaluation/test_swap_diagnosis_runs.py` と `tests/integration/app/test_search_report.py` の +31 行は部分の文面だけ。
- 確度: 確認済み（場面の欠落）／推定（全文で固定できるかは試作）
- 本体での扱い: PR 1-2 の場面に「第 6 版の計上する探索」を足して 6 つに。計上する run が混ざる場合の注記の文を含める。

##### SWAP-5 記録の往復の固定（PR 1-4）に足す型
- 場所: `evaluation/adapters/fs_store.py:3002-3030`（`_per_symbol_comparison_v6_of`、`_any_comparison_of` が鍵 `swap` で分ける）、`evaluation/adapters/review_store.py:201-232`（`_FIT_ROW_KEYS`・`_SWAP_MODELED_KEYS`。計上した run の行だけ 3 項目を足す）、`app/adoption_review.py`（`_fit_row_payload`）
- 事実: 新しい記録の型が 2 つ。(i) 実験の記録票の比較の前提 `PerSymbolComparisonBasisV6`（`policy_basis.py`。第 5 版以前の型を継承して `swap` を足す）、(ii) 採用審査の適合の検査の行 `SwapModeledFitRow`。往復は `test_adoption_review_v3.py`・`test_policy_v6_review.py` が値として見ているが、書いた JSON のバイト列が「読んで書き戻して同じ」ことは固定されていない。
- 確度: 確認済み
- 本体での扱い: PR 1-4 の型ごとの往復に (i)(ii) を足す。(ii) は JSON の項目の並び（`row`・`outcome`・`capabilities` の後に `swap_modeled`・`swap_table_version_id`・`swap_assumed_total`）がそのまま保存物なので、バイト列で固定する。

##### SWAP-6 重複した定数が等しいことの固定（PR 1-1 の表）に足す組
- 事実（値と意味が同じで、等しいことを固定する試験が無い組）:

  | 組 | 場所 | 備考 |
  |---|---|---|
  | `SWAP_RAW_ROOT` と `SWAP_SEALED_RAW_ROOT`（`("data","raw","oanda_swap")`） | `app/swap_sealed.py:111`、`evaluation/domain/quality_permit.py:97` | `tests/unit/evaluation/test_quality_permit_swap.py:88` は後者を文字列の組と比べるだけで、両者の等しさは未固定 |
  | `VERSION_MANIFEST_SCHEMA`（`"odyssey.swap_table.manifest.v1"`） | `app/swap_sealed.py:114`、`tools/ops/swap_ingest/stages.py:47`、`tools/ops/swap_ingest/early_r.py:101` | `src` の説明が「取り込みの道具と同じ」と書くが、試験で固定していない |
  | `SWAP_SOURCE_FILE_NAME` と `SOURCE_FILE_NAME`（原ファイルの名前） | `app/swap_sealed.py:112`、`tools/ops/swap_ingest/store.py:22` | 同上 |
  | `SEALED_FROM`（`date(2024, 1, 1)`） | `marketdata/domain/swap_source.py:46`、`tools/ops/swap_discrepancy/sources.py:36` | `tools/ops/swap_ingest/source.py` は `src` のものを再公開している。`tools/viewer/trade_charts.py:171` の同じ名前は `datetime` 型で別物（組に入れない） |

- 確度: 確認済み
- 本体での扱い: PR 1-1 の表に 4 組を足す（等しいことだけを固定）。統合は 1 組目だけ（調べ直しの決定 D-4。PR 3-1）。

#### A.12.2 段階 2（掃除）への影響

##### SWAP-7 未使用の削除 12 件は、いまも呼び出し 0。行番号が動いたのは 2 件
- 方法: `git grep -nw <名前> ab0defb -- src tools tests configs pyproject.toml docs/design docs/decisions .github`（本体と付録は除く）。
- 結果: 12 件とも定義の 1 行だけ（`IMPLEMENTED_STATUS_ORDER` は同じファイルの docstring の言及 1 件で、本体の記述どおり）。`refusal_detail`（`app/sealed_intake.py:868`）・`IMPLEMENTED_STATUS_ORDER`（`marketdata/domain/minute_status.py:55`）・`_V5_SCOPES`（`evaluation/domain/search.py:1568`）・`_SIDE_EDGE`（`tools/evaluation_checks/grid.py:143`）・`_STRATEGY_KEYS`（`tools/ops/runner_ci/records.py:67`）・`FRIDAY_0900`（`tests/unit/backtest/test_swap_accrual.py:100`。スワップの試験の中。参照 0 を再確認）・`SIGNAL_CLOSE`・`_replacing`・`copy_tree`・`compiled_symbol` は行も同じ。`needed_capabilities` は 1177 → **1300**、`variants_of` は 1183 → **1306**（`evaluation/domain/adoption_review.py`）。
- 確度: 確認済み
- 本体での扱い: 削除 12 件は変わらない。PR 2-1 の表の行番号 2 つを改め、`FRIDAY_0900` を再確認済みに。

##### SWAP-8 新しいコードの中の確実な未使用は 0 件
- 方法: e71b96c に無く ab0defb にある最上位の関数・クラス・定数・クラスのメソッド（`src`・`tools`・`tests/fixtures` の変更 36 ファイル）を `ast` で集め、名前ごとに全体で `grep -w`。定義の行と `__all__` の文字列を除いた参照が 0、または参照が試験だけの `src`・`tools` の名前は 0 件。
- 限界: docstring の言及も参照に数える粗い確認。`SWAP_SEALED_CALENDAR`・`SWAP_SOURCE_FILE_NAME` などは参照が 1 件だけで、削除ではなく通常の使用。
- 本体での扱い: 削除の対象は増えない。

##### SWAP-9 2 つの検査規則（広い例外の捕捉 BLE001・`assert` の S101）の件数は本体の記載と同じ
- 実行: `ruff check --select BLE001,S101 --no-cache --statistics src tools`（設定は変えていない）→ S101 19、BLE001 2、計 21 件。
- 内訳: `src/` 9 件（`marketdata/application/refill_fetch.py:684`、`marketdata/domain/refill_manifest.py:935`、`strategy/compiler/compiled.py:437`、`strategy/compiler/validate.py:578`（BLE001）・`1063`・`1605`・`1608`・`1645`・`1646`。行番号も本体の記載と同じ）、`tools/ops/swap_discrepancy/stages.py:500` の 1 件（`assert config.tfx.product_map is not None`）、1 回限りの道具と配備物の 11 件（`refill_report.py` 4、`mt5_api_probe.py` 2、`mt5_platform_crosscheck.py` 1、`mt5_single_run_checks.py` 1（BLE001）、`mt5_time_survey.py` 3）。
- 結論: 注記を足すのは「`src/` の 9 件とスワップの道具の 1 件」で、本体の記載（計 10 件）は今も合っている。差は 0。新しいコードが足した違反は 0。
- 理由: 新しいコードは自分で注記を付けた。足された `# noqa` は 6 行（S101 5・BLE001 1: `app/swap_sealed.py:308・406・455・537`、`evaluation/domain/adoption_review.py:1183`、`marketdata/application/swap_sealed_intake.py:227`）。足された `except BaseException:` の 2 件（`app/swap_sealed.py:517`、`marketdata/adapters/swap_table_store.py:319`）は後始末をして再送出する形で、BLE001 に掛からない（ruff の出力に出ない）。`app/swap_sealed.py:308` の広い `except Exception` は、封印の値を含みうる例外の文を出さずに `SealedSwapStop` に置き換えるための意図（D29 §3.9.6、D29 の仮置き 155）で、理由つきの注記を保つ（SWAP-14 の「触らない」）。`tools/ops/swap_discrepancy/stages.py:183・1048`、`swap_ingest/early_r.py:797` の広い `except Exception` は既に `# noqa: BLE001` つき（変更なし）。OPS-13 の見込みどおり、変更は要らない。
- 確度: 確認済み
- 本体での扱い: PR 2-2 の数（10 件）はそのまま。確かめた旨を注記。

##### SWAP-10 テスト補助の重複が増えた
- 事実（`ast.dump` が一致するものだけ）: `_promote` が 2 から 3 か所に（`tests/integration/app/test_experiment_review.py:127`・`test_experiment_review_conversion.py:143` に加え、新しく `test_policy_v6_review.py:108`。本体は 3 つとも同じ）。`_trial_lines` も同じ 3 ファイル（`:121`・`:137`・`:102`）で本体が同じ（本体 v0.2 案の PR 2-3 の対象には名前が無かった）。`_replaced` が 5 か所（`test_research_policy_v4_file.py`・`v5_file.py`・`v5_loading.py`・`v6_file.py`・`v6_loading.py`）、`_load_policy`・`_refused_policy` が 2 か所（`test_research_policy_v5_loading.py` と `v6_loading.py`）で本体が同じ。後者は方針の版ごとに複製された試験で、本体の「工程ごとに複製された試験は触らない」と同じ性質。
- 確度: 確認済み
- 本体での扱い: 調べ直しの決定 D-3「3 か所の補助だけ足す」。`_promote`・`_trial_lines` を PR 2-3 に足し、版ごとの複製は触らない。

##### SWAP-11 非公開名の横断 import（ARCH-4 の (ii)）はそのまま残っている
- 場所: `tools/ops/swap_ingest/early_r.py:75`（`from tools.ops.swap_discrepancy.stages import _load_input, …`）と呼び出し `:763`。定義は `tools/ops/swap_discrepancy/stages.py:976`、同じファイルの呼び出し `:1022`・`:1023`。
- 事実: 試験からの参照は 0（`tests/` に `_load_input` は無い）。`early_r.py` は他にも `swap_discrepancy` の公開の名前を import しているので、向きは既にある。報告は参照を「定義 1・同じファイルの呼び出し 2・`early_r` 1 の計 4 行」と数えたが、`early_r.py` の import の行と呼び出しの行は別の行なので、改名で変わる行は 5 行（本体 v1.0 案で確かめた。仮置き 18）。
- 確度: 確認済み
- 本体での扱い: 調べ直しの決定 D-1「入れる」。PR 2-1 で `load_input` に改名（道具なので指紋は変わらず、本体・文面も変わらない）。

#### A.12.3 段階 3（本体が同じ重複の統合）への影響

方針: 実際に本体を並べて比べた。

##### SWAP-12 新しく持ち込まれた重複のうち、統合の対象に当たるもの・当たらないもの
1. `SWAP_RAW_ROOT` ≡ `SWAP_SEALED_RAW_ROOT`: 値・意味とも同じ（3 要素の組の定数）。`app/swap_sealed.py` は既に `evaluation.domain.quality_permit` から `QualityCheckRequest` を import しており（`:52`。報告は `:44` と書いたが、本体 v1.0 案の作成時に `:52` と確かめた）、app → evaluation.domain の向きは依存の向きの規則で許される。→ 調べ直しの決定 D-4「1 つにする」。PR 3-1（PR 1-1 の等しいことの固定が先）。
2. `VERSION_MANIFEST_SCHEMA`（`src` 1・道具 2）、`SOURCE_FILE_NAME`、`SEALED_FROM`（`swap_source.py` と `swap_discrepancy/sources.py`）: 値と意味は同じ。ただし `src` と道具をまたぎ、道具の側は別セッションの領域だった。保存物の中身（manifest の `schema` の文字列）に入る値で、書式の確かめが要る。→ 統合は入れない（SWAP-6 の等しいことの固定だけ）。
3. 本体が同じだが本体の統合の対象の外（新しい種類の重複）:
   - 正規表現 `_HEX64 = re.compile(r"[0-9a-f]{64}")`: 新しく `app/swap_sealed.py:118`、`app/config/swap_successor.py:29` が増え、既存の `app/config/adoption_review.py:67`・`candidate_fix.py:53`・`evaluation/domain/adoption_review.py:99`・`marketdata/domain/swap_table.py:101` と合わせて `src` に 6 つ（`_SHA256_HEX`・`_HEX`・`_HEX_PATTERN` の同じ式も別の名前で 5 つ）。置き場は共通部品しか無く、本体は共通部品に新しい公開の名前を足さない（D02 を変えない）ので、入れない。
   - JSON のバイト列: `app/swap_sealed.py:376 _json_bytes` ≡ `tools/ops/swap_ingest/store.py:60 json_bytes` ≡ `tools/ops/swap_discrepancy/report.py:149 report_json_bytes`（`json.dumps(..., ensure_ascii=False, indent=2, sort_keys=True) + "\n"` を UTF-8 にする。本体は 3 つとも同じ）。保存物の書式そのもの（値の版の manifest・検査の報告）で、本体の統合の対象に無い。入れない（SWAP-14 の「触らない」）。

##### SWAP-12b スワップの道具の中の重複（OPS-13。調査の時点からある。今回の増減なし）
- `_sha256(data: bytes) -> str`: `tools/ops/swap_ingest/stages.py:53`、`swap_ingest/early_r.py:588`、`tools/ops/swap_discrepancy/stages.py:94`。3 つとも本体が同じ。
- `_utc_text(moment: datetime) -> str`: `swap_ingest/stages.py:57`、`swap_discrepancy/stages.py:98`。2 つとも本体が同じ。
- 報告の見立て: `early_r.py` は既に `swap_discrepancy` から import しているが、使う名前は非公開（`_load_input`）。寄せるには公開の名前を新設するか、`swap_ingest/stages.py` に `swap_discrepancy` への向きを新しく足す必要がある。モジュールの単位で読むと寄せられるのは `early_r.py` の `_sha256` 1 件だけで、得るものが 2〜3 行の関数なので「入れない」を推奨した（問い D-2）。
- 本体 v1.0 案の確かめ直し: 5 つの定義の全文が、同じ名前どうしで 1 文字も違わない（`ast.dump` も一致）。呼び出しは `_sha256` 22 か所・`_utc_text` 6 か所。仮置き 9 の前例（`research_runner` → `runner_ci.model`）はパッケージの単位で読まれている（寄せる側の 3 つのモジュールは `runner_ci` を import していない）ので、スワップの 2 つの道具のパッケージの間には両方向の import が既にある、と読む。
- 本体での扱い: 調べ直しの決定 D-2「公開の名前を作って寄せる」（推奨と違う選択）。寄せ方は本体 第4.5節の PR 3-2 の「D-2 の寄せ方」（仮置き 19・20）。

##### SWAP-13 本体が同じでない（寄せない）と確かめたもの
- `app/swap_sealed.py` の `_file_sha256(path)`: 読めないとき `SwapSealedRefused`（文面つき）を上げる。`final_validation.py:340`（無ければ空文字）、`mt5.py:95`（例外は素通し）、`config/time_rules.py:104`（`ConfigError`）と、失敗のときの振る舞いが違う。
- `tools/ops/swap_discrepancy/prices.py:52` と `tools/survey/conversion_staleness_scan.py:377` の `require_research_partition`: 構造は同じだが、例外の型（`PriceRefused`／`ScanRefused`）と文面が違う。2024 年以降を開かないための安全の関数でもあり、触らない。
- `tools/ops/swap_discrepancy/config.py:149`・`swap_ingest/early_r.py:160` の `_mapping`（と `_text`）: 関数の中身は同じだが、どちらも `_fail` で自分の例外の型（`DiscrepancyConfigError`／`EarlyRConfigError`）を作る。上げる例外の型が違うので同じではない（STAT-06・MKT-3 の「本体 7 行が同一」は例外の型を見ていなかった）。
- `marketdata/domain/swap_checks.py:48 trading_day_end_moments`: `calendar.py:679 trading_day_ends` を呼んで日付に直す薄い包みで、重複ではない。
- 新しいコードに、現在時刻・乱数 ID の補助（`_now`・`_new_id`）は無い（封印の取り込みは `app.quality_check.run_quality_check` に任せている）。読み戻しの検査補助・表の部品・台帳のロックと追記の補助の新しい複製も無い。`marketdata/adapters/swap_table_store.py` の `publish_staged`（`os.rename`）は原子的な書き込みの補助の一種で、本体が「入れない」とした範囲（OPS-4・STAT-07）。
- 本体での扱い: どれも入れない（本体 第7.3節）。

#### A.12.4 本体が既に挙げた対象への影響

行番号が動いたもの（中身は同じ。本体 v1.0 案で表の番号を「（ab0defb）」つきで改めた）:

| 対象 | e71b96c | ab0defb |
|---|---|---|
| `adoption_review.py` の `needed_capabilities`・`variants_of` | 1177・1183 | 1300・1306 |
| `composition.py` の `now_utc` | 320 | 326 |
| `fs_store.py` の `_keys`〜`_list_of` | 2634〜2681 | 定義の行 2637・2648・2654・2664 |
| `fs_store.py` の `_READ_ERRORS` | 2264 | 2267 |
| `fs_store.py` の例外の組 4 か所 | 1483・1534・1585・1635 | 1486・1537・1588・1638 |
| `fs_store.py` の `_lock_text`・`_append_bytes` | 4567・4582 | 4599・4614 |
| `review_store.py` の `_keys`〜`_list` | 148〜185 | 定義の行 149・159・165・171 |
| `review_store.py` の `_lock_text` | 384 | 405 |
| `cli/main.py` の既定のパスの文字列（`legacy_merged_csv_v1.yaml`・`timeframes_v1.yaml`） | 行は書かれていない | 引数の既定値の行 821・827・875・881（2 回ずつ。変わらず） |

変わらないもの（確認済み）: `_now`（`quality_check.py:53`・`final_validation.py:735`・`candidate_fixation.py:263`・`violation_judgment.py:138`）、`_new_id`（`quality_check.py:57`・`final_validation.py:739`・`violation_judgment.py:142`）、`candidate_fixation.py:267 _sha`、`final_validation.py:340 _sha256`、`mt5.py:95`、`refill.py`・`refill_manifest.py` の `_mapping`・`_sequence`、`report.py` と `search_report.py` の `_code`・`_cell`（`search_report.py` は 271・275。大きく変わったが先頭の側の位置は同じ）、`quality_access_log_store.py` の `_lock_text`・`_append_bytes`（107・141）、`ROLE_*`・`PHASE_*`・`REFILL_AGGREGATION_RULE_VERSION`・`_PPF_BOUND`・`REPORT_FILE`・台帳のパス・`PARALLEL`/`SERIAL`・`EXIT_NOT_STARTED`/`EXIT_TIMED_OUT`・`_resolved_window` 2 か所・`_text` 2 か所・`category_lines`・`has_processed`。本体が「改名 2 組」とした 2 組もそのまま残っている。消えたもの・移ったものは 0 件。

件数の変化: 葉のコマンド 20 → 21（SWAP-1）、`_promote` の複製 2 → 3（SWAP-10）。BLE001・S101 の件数は変わらない（SWAP-9）。

`tools/survey/conversion_staleness_scan.py`（本体 第7.1節が「スワップの調べ直しで再確認」とした道具）: 変更なし（最終の変更は 2026-11-05）。試験 `tests/unit/test_conversion_staleness_scan.py` があり、`src/odyssey_fx/backtest/portfolio/conversion.py:175` と `swap_discrepancy/prices.py:12` が言及する。現役のまま、決定 4 の「1 回限りの道具」に当たらない。

#### A.12.5 SWAP-14 触ってはいけないものの追加（本体 第6節の表に足した）

統合・改名・整形をすると、保存物のバイト列・識別子・ハッシュ・計算の順序・封印の安全の約束が変わりうる箇所:

1. 封印の取り込みの結線と書き出し: `app/swap_sealed.py` 全体（手順の順序＝止まる側に倒す順序、`_guard` の `except Exception` の置き換え、`_json_bytes`・`_manifest`・`_report` が書く manifest と検査の報告のバイト列、`swap_sealed_config_digest`、`SWAP_SEALED_CONFIG_FILES`）。`marketdata/application/swap_sealed_intake.py`（検査の順序と区切り）、`marketdata/domain/swap_checks.py`・`swap_source.py`（行の組み立てと行のハッシュの材料）、`marketdata/adapters/swap_table_store.py`（`stage_sealed_successor`・`publish_staged`・`sealed_report_html`・最終検証の読み口）。値の版の識別子の計算（`swap_table.py` の `identity_material`・`version_id`）と `SEALED_*` の定数。理由: 版の識別子・ファイルのハッシュ・ADR-0036 の「値を出さない」約束に直結する。**例外（本体 v1.0 案）**: `SWAP_RAW_ROOT` の定義の 1 行は、調べ直しの決定 D-4 で PR 3-1 が import に置き換える（値は変えない）。
2. 第 6 版・規則 版 3 の読み書きの鍵と順序: `policy_basis.py` の `PerSymbolComparisonBasisV6`（第 5 版以前の型を継承して欄を足す形。型の正規化は dataclass の全項目を書くので、基底の型に欄を足すと既存の記録票の識別子が変わる。D34 §2 の事実）、`fs_store._per_symbol_comparison_v6_of`・`_any_comparison_of`（鍵 `swap` での分岐）、`review_store._fit_rows` と `app/adoption_review._fit_row_payload`（計上した run の行だけ 3 項目を足す。項目の並びがそのまま保存物）、`app/config/research_policy.py` の第 6 版の判定（`_FIRST_VERSION_WITH_SWAP`・`_require_swap_by_version`）、`experiment_v2.py` の照合 C8 の文面。
3. 関所と最終検証: `evaluation/application/holdout_gate.py`（`_swap_location_problem`）、`evaluation/domain/quality_permit.py` の `is_swap` 系の検査、`app/final_run.py` の `_swap_successor`（判定の順序と `SWAP_SEALED_PART_MISSING` の文面。封印を開く前に止める順序）、`configs/swap/sealed_successor.yaml` の読み口。理由: 2024 年以降の値を開かない約束（ADR-0036・ADR-0037）の実装で、順序と文面が外部仕様。
4. 診断の文面: `search_report.py` の `_swap_diagnosis_rows`・`diagnostics.py` の `swap_summary`（報告の全文に入る。PR 1-2 で固定するまで触らない）。
5. スワップの道具の本体（`tools/ops/swap_ingest/`・`swap_discrepancy/`）は、段階 2・3 では本体に挙げた 3 つ（D-1 の改名、PR 2-2 の注記 1 件、D-2 の寄せ）を除き触らない。

#### A.12.6 報告の設計判断（人間に問うた 4 件）と答え

報告が問うた 4 件（D-1〜D-4）は、2026-12-03 に人間が答えた（原文は本体 第0.4節の控えの第 7 節、決定の表は本体 第0.2節）。D-1 入れる（推奨どおり）、D-2 公開の名前を作って寄せる（推奨と違う）、D-3 3 か所の補助だけ足す（推奨どおり）、D-4 1 つにする（推奨どおり）。

#### A.12.7 確かめられなかったこと（報告の第 9 節）と、本体 v1.0 案での扱い

| 確かめられなかったこと | 本体 v1.0 案での扱い |
|---|---|
| 段階 1 の固定が全文でできるか（SWAP-3・SWAP-4） | 試作しないと分からない。PR 1-1・1-2 の共通の規則（固定できない値は製品コードを変えずに止めて要決定）で扱う |
| 層 3 の基準の実データの run が、研究ポリシーの第 5 版か第 6 版のどちらを使うか（スワップの計上の有無で基準の run の中身が変わりうる） | **決まっていた**: 仮置き 15【決定】で同じ設定ファイルを変えずに使い、その設定は研究ポリシー第 1 版を指し `swap_table` を書かないので、スワップを計上しない（本体 第5.3節）。層 3 はスワップの計上の経路を通らず、その経路は層 1・層 2 で守る |
| 別セッションが今後スワップのコードをさらに変えるか | 調べ直しの外。各実装 PR の着手時の確かめ直し（本体 第3.2節）で扱う |
