# 決定記録（ADR）

全体計画書第6節の要決定事項に対する決定を、1件1ファイルで記録する。形式は `NNNN-<slug>.md`、状態は 提案 / 承認 / 廃止。運用形式は ADR-0023 で確定した。

| ADR | 題名 | 計画書 |
|---|---|---|
| [0001](0001-five-package-split.md) | パッケージ分割は5つとする | A-1 |
| [0002](0002-context-first-layout.md) | パッケージ内はコンテキスト優先で層化する | A-2 |
| [0003](0003-strategy-runtime-ownership.md) | 戦略ランタイムは strategy に置く | A-3 |
| [0004](0004-import-linter-in-ci.md) | 依存規則は import-linter で CI 必須検査にする | A-4 |
| [0005](0005-src-layout-and-package-name.md) | src レイアウトと odyssey_fx を採用する | A-5 |
| [0006](0006-deterministic-ids.md) | ID は決定論的に生成する | A-6 |
| [0007](0007-event-driven-reference-engine.md) | 単一スレッドのイベント駆動参照実装を先に作る | A-7 |
| [0008](0008-pure-function-components.md) | 部品実装は純粋関数＋明示状態とする | A-8 |
| [0009](0009-python-312.md) | Python は 3.12 系に固定する | B-1 |
| [0010](0010-uv.md) | パッケージ管理は uv とする | B-2 |
| [0011](0011-frozen-dataclass-domain.md) | domain は frozen dataclass、設定境界だけ Pydantic v2 | B-3 |
| [0012](0012-decimal-float-boundary.md) | 台帳系は Decimal、Feature は float | B-4 |
| [0013](0013-data-layout-and-gitignore.md) | データは data/raw/market へ移し実体を git 管理外にする（AWS の置き場の行を ADR-0050 で足す（提案）） | C-1 |
| [0014](0014-period-access-classification.md) | 期間はアクセス状態で三分類する（廃止。ADR-0038 で置き換え） | C-2 |
| [0015](0015-initial-vertical-slice-scope.md) | 初版の縦断実行範囲は USDJPY・JPY 口座・判断 1h・執行 15m | C-3 |
| [0016](0016-implementation-start-conditions.md) | 実装開始は最小縦断の契約確定を条件とする | D-2 |
| [0017](0017-codex-review-tooling.md) | pr-review スキルを書き換え、最小 poller を新規作成する | D-3 |
| [0018](0018-config-format-yaml-json.md) | 設定は YAML、機械生成 manifest は JSON | B-6 |
| [0019](0019-quality-tools.md) | 品質ツールは ruff / mypy strict / pytest / hypothesis / import-linter | B-9 |
| [0020](0020-hatchling-build-backend.md) | ビルドバックエンドは hatchling | D01 §14 |
| [0021](0021-numpy-in-strategy-catalog.md) | NumPy は strategy.catalog の部品実装内部に限り使用可 | D01 §14 |
| [0022](0022-design-doc-approval-unit.md) | 設計文書は1文書ずつ承認する | D-1 |
| [0023](0023-adr-format.md) | ADR は1決定1ファイルで、必須項目と廃止規則を持つ | D-4 |
| [0024](0024-no-legacy-aggregation-reproduction.md) | 上位足の集約は新規則のみとし、旧集約の再現版は作らない | C-4 |
| [0025](0025-polars-in-adapters.md) | adapters の表形式ライブラリは polars | B-5 |
| [0026](0026-config-parser-rule-covers-whole-app.md) | 設定解析ライブラリの禁止範囲は `app` 配下全体（`app.config` を除く） | D01 §6 F5c |
| [0027](0027-fs-parquet-json-artifacts.md) | 成果物保存はファイルシステムに Parquet（表）＋ JSON（manifest） | B-7 |
| [0028](0028-argparse-cli.md) | CLI ライブラリは argparse | B-8 |
| [0029](0029-swap-rollover-not-modeled-in-initial-version.md) | swap / rollover は初版で未計上とし結果に明記する（研究ポリシー第 6 版からは ADR-0047 で改める（提案）） | C-5 |
| [0030](0030-sl-priority-on-intrabar-sl-tp-conflict.md) | 足内の SL/TP 競合は下位足で再帰的に解決し、観測不能な場合だけ SL 優先 | E-1 |
| [0031](0031-opportunity-validity-spec-for-waiting-conditions.md) | 確認待ち中の条件は固定／継続要求に明示分類し `OpportunityValiditySpec` を必須にする | E-2 |
| [0032](0032-opportunity-concurrency-spec-for-retrigger.md) | 再発火は常に新しい Opportunity を生成し `OpportunityConcurrencySpec` を必須にする | E-3 |
| [0033](0033-rename-request-side-supersession.md) | 評価要求側の追い越しを `REQUEST_SUPERSEDED` へ改名する | E-3 |
| [0034](0034-review-rules-in-agents-md.md) | レビュー観点は AGENTS.md を正本とし両レーンで共有する | PR レビュー方針 §5 |
| [0035](0035-quality-check-access-vs-strategy-selection-access.md) | 2024 年以降のデータの閲覧は品質確認と戦略選定に分け、品質確認の閲覧は必ず記録する | D11 §6 の 6-7a、D15 §2.2 の S1 |
| [0036](0036-quality-check-permit-in-holdout-gate.md) | 2024 年以降のデータの品質確認の読み取りは、読み取りの関所の品質確認専用の許可を通す | D11 §6 の 6-7c、D15 §2.2 の S1 |
| [0037](0037-revised-constraint-on-data-from-2024.md) | 2024-01-01 以降のデータは OANDA MT5 の 1 分足の取得と関所の下での封印の取り込みだけを許し、閲覧は引き続き禁止する（制約の改定文。第3項の 3〜5 は ADR-0045 で撤回（提案）。第1項の 2 に 2024 年以降の取引条件の値を ADR-0046 で足す（提案）。第1項の 3 の 3 の読む経路に照合の専用のコマンドを ADR-0048 で足す（提案）。AWS の封印の場所へ写すことと最終検証の前に取ってくることの読み方は ADR-0050 第2項（提案）） | D15 §2.2 の S2a（D15-2） |
| [0038](0038-sealed-classes-from-2024-replacing-adr-0014.md) | ADR-0014 を置き換える。新たに取得する OANDA MT5 の 1 分足の 2024-01-01 以降は封印の区分として取り込み、封印で始める（第5項の 5・第8項の 1 の読む経路に照合の専用のコマンドを ADR-0048 で足す（提案）） | D15 §2.2 の S2a |
| [0039](0039-mt5-route-replaces-d11-expansion-prerequisites.md) | OANDA MT5 の経路では、他の通貨へ広げる前提（D11 §9 の順 14）を、USDJPY と同じ最小の規則で置き換える（提案） | D17 §2.4 の A1（D17-2） |
| [0040](0040-quality-check-permit-extended-to-research-raw-files.md) | 品質確認の許可の定義が覆ってよい範囲を、研究期間の原ファイルの確認の読み取りへ広げる（ADR-0036 第4項の追補。提案） | D17 §2.4 の A1（D17-12・D17-15） |
| [0041](0041-workers-may-read-research-period-results.md) | 作業役が研究期間の成績を読むことを許し、仮説を選ぶ前に人間が見た成績の範囲の記録をやめる（絶対制約の第 1 項の改定文。提案。改定文は決定 156 で案 A） | D23 §4.4 の W2・W3（D23-14、決定 144） |
| [0042](0042-two-human-gates-per-research-loop.md) | 研究の一巡の人間の関所を、審査の入口を通った候補（固定の記録の merge）と止まる条件の 2 つにする（提案） | D23 §4.1・§4.4 の W4・W6〜W10（D23-13・D23-14、決定 143・144） |
| [0043](0043-ledger-and-routine-prs-merged-by-ci.md) | 台帳の行と、実行器が作る定型の PR は、CI の機械の検査で main に入れる（候補の固定の記録は除く。提案） | D23 §4.3・§4.4 の W1・W5（D23-14・D23-15、決定 144・145） |
| [0044](0044-research-policy-v5-loss-side-judgement.md) | 研究ポリシー第 5 版で、過剰最適化を損失の側の判定で扱い、局面は表示・分析に使う（提案） | D23 §3（D23-1〜D23-12、決定 130〜142） |
| [0045](0045-withdraw-outside-viewing-declaration.md) | 研究の外の相場の申告を無くす（ADR-0037 第3項の 3〜5 の改訂。提案） | D23 §4.4 の決定 150 による撤回（D23-20） |
| [0046](0046-trading-condition-values-from-2024-sealed.md) | 2024-01-01 以降の日ごとに変わる取引条件の値は、封印と同じ扱いにする（ADR-0037 第1項の改訂。提案。番号は merge の時点で確定） | D28（PR #223）の D28-4・D28-5・D28-10・D28-11、決定記録の PR #226 の仮置きへの回答 |
| [0047](0047-swap-accrual-revising-adr-0029.md) | スワップを、研究ポリシー第 6 版から、基準の取引の場の公開の値で計上する（ADR-0029 の改訂。提案。番号は merge の時点で確定） | D29（PR #224）の D29-1〜D29-13、D28-3 |
| [0048](0048-execution-reconciliation-as-cost-measurement-channel.md) | 実際の約定との照合は、デモ口座で検証戦略 A・B だけを動かす費用の測定の専用の口とし、道具は研究のエンジンの外に置く。要約を読むのは人間と設計の役だけ、照合の専用のコマンドで封印の価格を読み使用済みにしない（提案。番号は merge の時点で確定） | D28（PR #223）の D28-6・D28-7・仮置き 13、決定記録の PR #226 の要決定への回答 |
| [0049](0049-swing-components-remember-with-warmup-rebuild.md) | スイングの山と谷を使う 3 つの部品に限り、足をまたいで山と谷を覚えさせ、run の最初の評価で履歴窓から作り直す（D05 §4.5 の例外。提案。番号は merge の時点で確定） | D36（PR #303）の D36-6 |
| [0050](0050-heavy-compute-and-stores-on-aws.md) | 重い計算と研究の置き場と試行台帳の正本を AWS に置く。計算の環境は固定し、変えるのはカードの切れ目（ADR-0013 の置き場に AWS の行を足す。ADR-0037 に注記を足す。提案。番号は merge の時点で確定） | D37（PR #317）の D37-12（第0.1節の 19）・第13節、決定記録の PR #320 の要決定への回答 |
| [0051](0051-research-on-one-mac-revising-adr-0050.md) | 研究の計算と記録を 1 台の Mac に置く。AWS の計算機と S3 を研究の流れから外す（ADR-0050 の第1・2・3・5・7項を改め、第4項の 1・2 を引き継ぐ。ADR-0013・ADR-0037 に注記を足す。AWS の資源とコードを消す時期は ADR-0052 で改める。提案。番号は merge の時点で確定） | D71 の D71-1〜D71-9（人間の答え 2027-01-01） |
| [0052](0052-remove-research-aws-before-resume-revising-adr-0051.md) | 研究用の AWS の資源・コード・設計文書を、新しい Mac で再開する前に消す（ADR-0051 の片づけの時期を改める。封印の取得用は残す。提案。番号は merge の時点で確定） | D71 の 130〜141（人間の答え 2027-01-02） |
| [0053](0053-compaction-keeps-what-cannot-be-refetched.md) | コンテキストを圧縮するときは、取り直せない物を原文のまま残し、取り直せる物は場所だけ残す（`CLAUDE.md` の「Compact Instructions」の節。提案。番号は merge の時点で確定） | PR #736 の 1・6・8（人間の答え 2027-01-02） |
