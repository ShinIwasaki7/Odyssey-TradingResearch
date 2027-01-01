# D01: アーキテクチャ・依存規則・ディレクトリ構成（確定版）

作成日: 2026-09-18
改訂: 2026-09-18 v2（レビュー指摘3点の反映、仮置き4件の確定）、2026-09-19 v2.1（F5c 追加）、2026-09-20 v2.2（`common` のモジュール一覧に `canonical.py`・`errors.py` を追記、`configs/datasources/` を追加。依存規則の変更なし）、2026-09-20 v2.3（設定パーサー集約ルール F5c の禁止範囲を `app` 配下全体（`app.config` を除く）へ拡大。ADR-0026）、2026-09-22 v2.4（第4節: 利用側が application より下の層のときのポートの定義場所を明記し、下位足の供給（`IntrabarSeries`）を表に追加。依存規則の変更なし）、**2026-09-23 v2.5（第9節のテスト配置表に統合（`tests/integration/`）と受入（`tests/acceptance/`）の2層を追加。段階2 の実装で必要になって作られた2層が表に無く、テスト配置の正本が実態と食い違っていたため。人間の決定（D08 §14 Q2、選択肢1）により D08 の承認と同じ PR で改訂した。依存規則の変更なし）**、**2026-09-23 v2.6（§10.2 の snapshot ディレクトリ図に、確定 snapshot の検査報告 `integrity_report.json`（確定段階で再実行した場合は暫定報告 `integrity_report_provisional.json` も）を git 管理対象として追記。2026-09-20 の人間の決定3件を 2026-09-23 に main へ追随させて取り込んだもの。ADR-0013 改訂、D03 v1.7。依存規則の変更なし）**、2026-09-25 v2.7（§10.3 の `runs/experiments/` の下のディレクトリ名を、実験の内容のダイジェストではなく人間が付けた名前と版にした。D07 v2.0 §19.1。依存規則の変更なし）、2026-09-30 v2.8（第4節: 閲覧記録のポート `HoldoutAccessLog` の実装者を、`evaluation.adapters.fs_store` から「`marketdata` の閲覧記録の追記・導出と、git の取得・コミット・push を行う adapters を `app` が適合させる」へ改めた。段階5 の設計 D09 v0.1（2026-09-30 承認、PR #52）§16 の9、2026-09-29 の人間の決定 Q11。閲覧記録の規則を `marketdata` の1か所に保つため（D03 §1.2 の担当と揃う）。ポートの所在と依存規則の変更なし）、2026-10-01 v2.9（段階5 の設計 D09 v0.2（2026-10-01 承認、PR #54）§16.2 の7 と市場データ設計 D03 v1.15（2026-10-01 承認、PR #56）§14.20 の1 の反映。第4節: 元データの再取得（補充）のポート `TickArchiveSource`・`RefillStore` を足し（定義は `marketdata.application.ports`、実装は `marketdata.adapters`。tick・区分・補充の manifest・失敗の型は `marketdata.domain`）、`ExperimentStore` の用途に試行台帳を足した（所在と実装者は変えない）。第7.1節・第10.4節: リポジトリの根の `research/trial_ledger.jsonl`（版管理・追記専用の試行台帳）。第10.2節: `data/raw/market/refill/`（補充分の置き場）。依存規則と契約の変更なし）、2026-10-02 v2.10（段階5 の設計 D09 v0.3（2026-10-02 承認、PR #61。試行台帳の運用規則）§16.3 の3 の反映（D09 v0.3 §10.12、2026-10-02 の人間の決定 Q36〜Q39）。第10.4節: 台帳は追記で作らず、空のファイルを版管理で最初に置き、無ければ読込が止める（v2.9 の「無ければ最初の追記で作る」を改めた）。追記のロック `research/trial_ledger.lock`（版管理しない）を足し、台帳の行の列を1本の履歴で伸ばす運用の規則（D09 §10.12.5）への参照を足した。第10.3節: 探索の記録に実行番号の束縛の記録 `search/ledger_execution.json` を足した。第7.1節: `research/` の注記にロックを足した。依存規則と契約の変更なし）、2026-10-28 v2.11（順 6 の封印レーンの文書 PR S1（[D15](D15_step6_adoption_path_plan.md) §2.2）。長期評価の設計 D11 v1.0 の改訂依頼 6-17 の (b)〜(d) の反映。保留中の PR #80（2026-10-14 起草）の D01 v2.11 案を、D15 の決定（OANDA MT5 の 1 分足の経路、2024 年以降と前向きの封印）に合わせて起こし直した（D15-1 (a)）。人間の決定 P1-3（2026-10-11）・K-55（2026-10-13）、ADR-0035・ADR-0036（提案）。第10.2節: 品質確認専用の許可と原ファイルの読み取りを関所に通す規則、受入れと関所の依存関係、閲覧の記録と消費の記録を分ける書き方。第4節: `HoldoutAccessLog` の用途を消費の記録に絞り、品質確認の閲覧の記録のポート `QualityAccessLog` を足した。第10.1節・第10.4節・第7.1節: 品質確認の許可の定義 `configs/quality_checks/` と閲覧の記録 `research/quality_access_log.jsonl` とロックを足した。6-17 の (a)（補充の検証記録の版管理）は扱わない。パッケージ間の依存規則と import-linter の契約の変更なし。細部は PR #80 の仮置き 1・2・6〜9・17・20 への人間の決定（2026-10-14。すべて (a)。原文は第10.5節）による）、2026-10-29 v2.12（順 6 の封印レーンの文書 PR S2b（[D15](D15_step6_adoption_path_plan.md) §2.2・§2.6）。制約の改定文 ADR-0037 と、ADR-0014 を置き換えた封印の区分の決定記録 ADR-0038（PR #108 の merge 2026-10-29 で発効）に合わせて、第10.2節の区分の記述を直した: snapshot の partition の区分の注記に OANDA MT5 の経路の 2 つの封印の区分を足し、関所を通らない読込経路を持たない区分と、2 つの封印の区分を読む経路（受入れと最終検証のコマンドだけ）を書き、「S2a」と書いていた参照を ADR の番号に直した。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-11-01 v2.13（順 6 の審査レーンの実装 PR R3（PR #116。[D15](D15_step6_adoption_path_plan.md) §2.3）の仮置き R3-21「後続の文書 PR で D01 §10.4 に追記」への人間の決定（2026-10-30「7 件ともこのまま（推奨）」。仮置き 17〜23 への回答）の反映。第10.4節: 採用審査（[D16](D16_adoption_review_design.md)）の審査台帳 `research/adoption_reviews.jsonl`（git 管理）と追記のロック `research/adoption_reviews.lock`（git 管理外）、申告ファイル `research/declarations/<実験の識別子>_<実行番号>.yaml`（git 管理）を足した。新しいポートは作っていないので第4節は変えない。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-11-02 v2.14（最終検証の設計 [D09](D09_multi_run_evaluation.md) v0.5（PR #115、2026-10-30 merge）の第16.4節の 6 のうち v2.13 で扱わなかった残りの反映。第4節: `HoldoutAccessLog` の操作（origin の確かめ・消費の行の追記・コミットと push・取り消し）。第10.3節: 実験の版のディレクトリの `final/<execution>/`（ロック・控え・最終検証の記録・やり直しの試みの記録）。第10.4節: 最終検証の台帳 `research/final_validations.jsonl`（git 管理）とそのロック `research/final_validations.lock`（git 管理外）、最終検証の申請で渡す申告のファイルも `research/declarations/` に置くこと。どれも最終検証の実装 PR（PR #117・PR #120）で置かれた名前を写した。新しいポートは作っていない。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-11-16 v2.15（順 11 の PR 7「仮説カード」。実行器と待ち行列の設計 [D25](D25_research_runner_and_queue.md)（PR #178 で承認）第9節の D01 §10 の行のうち PR 7 の分の反映。第10.1節: 通貨ごとの実験設定の型板 `configs/runner/experiment_templates/<通貨>.yaml`（D25 の仮置き 9）。第10.4節: 仮説カードの置き場 `research/hypotheses/{queue,taken,done}/`（D25 §3.3）と一巡の記録の置き場 `research/loops/<カード>/`（D25 §2.3）。どれも git 管理。カードの道具は `tools/ops/hypothesis_cards/`（パッケージ外）。実行器の状態 `runs/runner/` と作業役の定義 `.claude/agents/` の 3 役は PR 8 で足す。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-11-16 v2.16（順 11 の PR 8a「実行器の本体」。D25 第9節の D01 §10 の行のうち PR 8a の分の反映。第10.3節: 実行器の状態・動きの記録・削除の一覧の置き場 `runs/runner/`、元の実験の再現の出力 `runs/reproductions/`、同じ版の走らせ直しの `runner_attempts/`。実行器の道具は `tools/ops/research_runner/`（パッケージ外）。作業役の定義 `.claude/agents/` の 3 役と読む束は PR 8b で足す。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-12-02 v2.17（第11節: 本体の CI の起動の条件の事実を直した。`ci.yml` の push を main だけに絞った（人間の決定「絞り込み + 止まりの検知（推奨）」の (a)。決定の原文と理由は [D25](D25_research_runner_and_queue.md) §6.4 の【2026-12-02 注記】）。検査の並びと「すべて成功しなければ merge 不可」は変えていない。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-12-04 v2.18（リファクタリングの計画 [D35](D35_refactoring_plan.md) §4.4 の PR 2-2（調査の指摘 ARCH-8）。第7.1節の構成の木を実態に合わせた: `tools/` の 5 区分（`ops`・`survey`・`viewer`・`cards`・`evaluation_checks`）、評価の仕組みの見分ける力の検査の結果の置き場 `checks/`（git 管理外。[D31](D31_evaluation_discrimination_check.md) §6.1）、作業役の定義 `.claude/agents/` を足した。どれも既にある置き場を写しただけで、新しいサブパッケージ・置き場は作っていない。この版の承認は PR 2-2 の merge による（D35 §4.4 の PR 2-2 の項の 3）。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-12-06 v2.19（重い計算と置き場を AWS に移す設計 [D37](D37_cloud_execution_aws.md)（v0.3、PR #317 で承認）第14節の改訂依頼の行「D01 §5・§6」のうち実装 PR 4（boto3 と試行台帳の S3 の置き場）の分の反映。人間の決定 20（AWS の SDK の boto3 を足す）と D37 の仮置き 58。第5節: 外部ライブラリの表に AWS の SDK（boto3・botocore）の行を足した（`src/` の中で置けるのは `evaluation.adapters` だけ。`tools/` はパッケージの外なので対象外）。第6節: 禁止の契約「F5d: AWS SDK only in evaluation.adapters」を足した（禁じる元は `common`・`marketdata`・`strategy`・`backtest`・`evaluation.domain`・`evaluation.application`・`app`。`app` → `evaluation.adapters` → boto3 の間接経路は正当なので直接 import だけを禁止する）。第10.1節: 試行台帳の置き場の宣言 `configs/ledger/trial_ledger_store.yaml`（D37 の仮置き 41・63）を足した。足すと lock と環境の要約値が変わり、以後の run の識別子が変わる（D37 §5.9。決定記録は D37 の実装 PR 0b）。パッケージ間の許可表（第3.2節）と層の契約は変えていない。第10.3節（版のディレクトリの正本が S3 になる場合）は D37 の実装 PR 5 で改める）、2026-12-06 v2.20（[D37](D37_cloud_execution_aws.md) 第14節の改訂依頼の行「D01 §10.3」のうち実装 PR 5（置き場の口と、版のディレクトリの正本を S3 に）の分の反映。人間の決定 21・24 と D37 の仮置き 51〜54・62。第10.3節: AWS のカードの版のディレクトリの正本が研究の置き場（S3）の同じ名前の下になること、Mac のカードは手元のままであること、S3 を読み書きする部品は実行器の道具に置き `src/` の版のディレクトリの読み書きは変えないこと、評価のコマンドは作業用の写しで動くこと、実行器の外の置き場の控え `runs/runner/state/cloud/` を足した。新しいポートは作っていない。パッケージ間の依存規則と import-linter の契約の変更なし）、2026-12-27 v2.21（第10.2節に `data/` の下で版管理の対象にする置き場の注記、第11節に CI の依存の入れ方と組み立ての道具の固定の注記を足した。人間の決定 2026-12-27: PR #639 の仮置き 5 = A、仮置き 4 = このまま。原文は [D02](D02_common_kernel.md) の付録 A。既存の文は消していない）
2027-01-01 の注記（版は上げない。ブランチ `docs/audit-2-notes-and-small-fixes`）: 設計文書とコードの食い違いの点検（2 回目）で見つかった点に注記を足した: 第2節・第2.1節（`backtest.trace` の参照）、第4節（`StrategyRuntime` の定義場所、`IntrabarSeries` の実装者、管理コマンドの push の失敗）、第8節（公開イベントの `kind`）、第10.2節の (b)・(d)（スワップの CSV、換算用の読み取り）。コードと既存の文は変えていない。
状態: **承認（2026-09-19）**。ADR-0016 条件1（段階1開始前に D01〜D03 を確定）のうち D01 は充足。
上位文書: [全体計画書](fx_research_platform_overall_plan.md) 第3〜4節、[ADR-0001〜0008, 0011〜0014, 0018〜0021, 0026, 0035, 0036](../decisions/README.md)
対応段階: 段階−1（骨格）で実装し、以降のすべての設計文書・実装が従う。

## 0. 本書の位置付け

全体計画書第3〜4節の提案を、決定済み ADR に基づき「確定」として書き下ろす。本書が確定するのは次の4つである。

1. パッケージと層の定義、各層に置いてよいもの・置いてはいけないもの。
2. パッケージ間・層間の依存規則と、その `import-linter` 契約。
3. ポート（抽象インターフェース）の所在と実装者。
4. ディレクトリ構成と、設定・データ・成果物の配置。

個々の型・関数・ファイルの中身は D02 以降で決める。本書に反しない範囲であれば、後続文書はサブパッケージ内にモジュールを追加できる。**新しいサブパッケージの追加、依存規則の変更は本書の改訂と ADR を要する**（第12節）。

凡例は全体計画書第0節に従う。本書内で「確定」と書いたものは承認後に正本となる。「仮置き」は未決定事項に対する暫定運用で、第14節に一覧する。

### v2 での変更点

| # | 指摘 | 反映箇所 |
|---|---|---|
| 1 | ポート設計（利用側が Protocol を定義し `app` が注入）に合わせ、他パッケージの `application` への直接依存を閉じる | 第1節の公開範囲、第2節 application 層の許可依存、第3.2節の許可表、第4節、第6節 F4/F6/F7/F8 |
| 2 | 許可表と機械検査の不一致（`evaluation → strategy.runtime/catalog` が検出されない、layers 契約が非 exhaustive） | 第6節: L1 を container 付き相対レイヤ契約にし L1〜L2c を `exhaustive = true`、F8 追加 |
| 4（v2.1） | PR #2 の Codex 指摘: `app.cli` / `app.composition` が Pydantic・YAML を import しても F5a が検出しない | 第6節: F5c を追加し、`app.config` だけを例外にする。pyproject への反映は別 PR |
| 5（v2.1） | PR #2 の Codex 指摘（round 2）: F5c が `app.cli → app.config → yaml` の間接経路まで禁止し、正当な設定読込が失敗する | F5c に `allow_indirect_imports = true` を付け、直接 import だけを禁止する |
| 6（v2.3） | PR #4 の Codex 指摘: F5c の source が `app.cli` / `app.composition` の列挙のため、`app/__init__.py` や将来 `app` 直下に追加するモジュールが YAML / Pydantic を直接 import しても検出しない | 第6節: F5c の source を `odyssey_fx.app` 全体にし、`app.config`（とその配下）からの import だけを `ignore_imports` で許可する（ADR-0026） |
| 3 | application 層の外部ライブラリ禁止と `strategy.catalog` の NumPy 許可の不整合 | 第2節の層定義、第5節の NumPy 使用条件 |
| — | 仮置き4件（B-6、B-9、hatchling、NumPy）の確定 | 第5節、第10.1節、第11節、第14節 |

## 1. パッケージと責務（確定）

import 名は `odyssey_fx`（ADR-0005）。6つのトップレベルサブパッケージを持つ。

| パッケージ | 責務 | 他パッケージへ公開するもの | 公開しないもの（`app` だけが結線のために参照できる） |
|---|---|---|---|
| `odyssey_fx.common` | 全パッケージが共有する値型・参照型・理由コード。業務ロジックと I/O を持たない | すべて（時刻、区間、`ProcessingPoint`、ID 型、`Price`/`Quantity`/`Money`、`Symbol`/`SymbolSpec`、`TimeframeRef`、`ReasonCode`、各種 `Ref`） | — |
| `odyssey_fx.marketdata` | 原データの受入れ・snapshot・足生成・カレンダー・公開スケジュール・as-of 参照・完全性検査・遅延シナリオ | `domain`（`Bar`、系列 ID、`SnapshotManifest`、`TradingCalendar`、`SeriesSchedule`、`DelayScenario`、検査結果型） | `application`（ユースケースと、他パッケージのポートを満たす実装クラス）、`adapters` |
| `odyssey_fx.strategy` | 戦略の宣言モデル、部品カタログ、コンパイラ、戦略ランタイム（部品評価・WAIT・追い越し・取引機会） | `declarations`、`records`、`compiler`（`CompiledStrategy`、`compile`）を `backtest`・`evaluation` へ。`runtime`（ランタイム API とポート定義）を `backtest` へ | `catalog`（実装解決は `compiler` 経由）。`runtime` は `evaluation` から不可 |
| `odyssey_fx.backtest` | 時刻進行・フェーズ順序・注文受付・リスク審査・執行・口座台帳・記録 | `domain`（注文・約定・予約・建玉・口座の型）、`trace`（`BacktestResult`、run manifest） | `application`（`RunBacktest` とポート）、`engine`、`admission`、`execution`、`portfolio` |
| `odyssey_fx.evaluation` | 実験定義・manifest・単一/複数実行の指標・診断・研究ポリシー・探索・分割・holdout 隔離・結果保存 | `domain`、`application` | `adapters` |
| `odyssey_fx.app` | 構成ルート（ポートと adapters の結線）、設定ファイル読込、CLI | なし（誰からも import されない） | — |

「公開しないもの」は、`import-linter` の forbidden 契約で機械的に禁止する（第6節）。許可表（第3.2節）と契約は一対一に対応させ、表にあって契約にない禁止を残さない。

## 2. 層の定義と規則（確定）

各パッケージの内部を、内側から次の層に分ける（ADR-0002）。層の名前はパッケージごとに異なるが、規則は共通である。

| 層 | 置くもの | 許可する依存 | 禁止 |
|---|---|---|---|
| **domain** | エンティティ、値オブジェクト、状態機械、ドメイン規則（予約計算、SL 単調性、丸め、理由コードの組合せ検証） | Python 標準ライブラリ、`odyssey_fx.common`、同パッケージの domain、下位パッケージの domain | I/O、外部ライブラリ、実時計、乱数、環境変数 |
| **application** | ユースケース、ポート定義（`Protocol`）、ドメイン横断のサービス、他パッケージのポートを満たす実装（I/O を伴わないもの） | domain、`common`、下位パッケージの domain。他パッケージの application は第3.2節の許可表に列挙したもの（`strategy.compiler`、`strategy.runtime` の公開 API）だけ | adapters、I/O・永続化・設定解析などのインフラライブラリ、実時計、乱数。**例外**: `strategy.catalog` に限り、承認された純粋な数値計算ライブラリ（第5.1節） |
| **adapters** | ポートの実装のうち I/O や外部ライブラリを伴うもの（CSV 読込、Parquet 保存、レポート出力） | 同パッケージの application/domain、`common`、外部ライブラリ | 他パッケージの adapters、他パッケージの application |
| **app** | 結線、CLI、設定読込 | すべて | 業務ロジック |

### 2.1 パッケージ別の層対応

| パッケージ | domain 層 | application 層 | adapters 層 |
|---|---|---|---|
| `common` | 全モジュール | — | — |
| `marketdata` | `domain` | `application` | `adapters` |
| `strategy` | `declarations`、`records` | `catalog`、`compiler`、`runtime` | —（初版では adapters を持たない。設定読込は `app.config`） |
| `backtest` | `domain` | `admission`、`execution`、`portfolio`、`trace`、`engine`、`application` | —（記録の書き出し先は `evaluation.adapters` または `app` が実装） |
| `evaluation` | `domain` | `application` | `adapters` |

`strategy.catalog` は部品実装（純粋関数＋明示状態、ADR-0008）の置き場であり、層としては application に属するが、domain 型（`declarations`、`records`）だけに依存する。

**【2027-01-01 注記（`backtest.trace` の参照）】** 上の表で application 層に置いた `backtest.trace` は、`evaluation` の domain・application・adapters のどの層からも参照してよい。第2節の表の「許可する依存」には書いていないが、第3.2節の許可表と第6節の契約 F4 が許していて、今のコードもそのとおりである（例: `evaluation.domain.metrics`、`evaluation.adapters.fs_store`）。評価は run の記録を読んで計算するので、記録の型がどの層でも要るためである。2 つの節が食い違うときは、第3.2節の許可表で読む。仮決定（merge で確定）。ブランチ `docs/audit-2-notes-and-small-fixes` の項目 12。

### 2.2 層に共通する規則

1. **境界を跨ぐのは不変の型だけ**。DataFrame や `numpy.ndarray` 等の外部ライブラリ型を domain/application の引数・戻り値・状態・記録に使わない。
2. **決定論**。domain/application は実時計・乱数・環境変数を直接読まない。実行時刻は `ProcessingPoint` として渡し、乱数は seed 付き生成器を注入する。manifest の作成日時など記録目的の実時刻は `app` で取得して渡す。
3. **宣言は不変**。domain の宣言型・記録型は `frozen=True` の dataclass（ADR-0011）。実行中の状態は実行コンテキストに置く。
4. **数値**。`Price`/`Quantity`/`Money`・台帳は Decimal、Feature 計算は float。float → `Price` の変換は `common.money` の専用関数だけが行い、`Decimal(float)` は禁止（ADR-0012）。
5. **構造エラーと欠損の区別**。型・参照・能力の違反は例外で実行を止め、入力欠損は `MissingInputPolicy` で扱う。例外を欠損に読み替えない。
6. **Pydantic は `app.config` だけ**。domain へ Pydantic モデルを流入させず、`app.config` が dataclass へ明示的に変換する（ADR-0011）。
7. **ポートは構造的に満たす**。他パッケージのポートを満たす実装は、そのポート定義を import せずに `Protocol` を構造的に満たす。型の適合は結線箇所（`app.composition`）で mypy が検査する。

## 3. パッケージ間の依存規則（確定）

### 3.1 パッケージ順序

上位から下位への一方向。下位は上位を知らない（ADR-0001）。

```text
app → evaluation → backtest → strategy → marketdata → common
```

### 3.2 サブパッケージ単位の許可表

「可」は import してよい対象。表にない組合せは不可。すべての「不可」は第6節の契約で機械検査する。

| 参照元 | `common` | `marketdata` | `strategy` | `backtest` | `evaluation` |
|---|---|---|---|---|---|
| `marketdata.*` | 可 | 同パッケージの層規則 | 不可 | 不可 | 不可 |
| `strategy.*` | 可 | `domain` のみ | 同パッケージの層規則 | 不可 | 不可 |
| `backtest.*` | 可 | `domain` のみ | `declarations`、`records`、`compiler`、`runtime`（`catalog` は不可） | 同パッケージの層規則 | 不可 |
| `evaluation.*` | 可 | `domain` のみ | `declarations`、`records`、`compiler`（`runtime`、`catalog` は不可） | `domain`、`trace` のみ（`engine`/`admission`/`execution`/`portfolio`/`application` は不可） | 同パッケージの層規則 |
| `app.*` | 可 | すべて | すべて | すべて | すべて |

補足:

- `strategy` が `marketdata.domain` を参照するのは、系列 ID・時間足定義・`Bar` 型を宣言の検証と入力 view に使うため。
- `backtest` が必要とする公開フィード・執行系列・カレンダーは、`backtest.application.ports` の `Protocol` として定義し、`marketdata.application` の実装を `app` が注入する。`backtest` は `marketdata.application` を import しない。
- `evaluation` が必要とする snapshot の取得は `evaluation.application.ports` の `Protocol`（`SnapshotCatalog`）経由、バックテストの実行は `BacktestRunner` 経由とする。`evaluation` は `marketdata.application` と `backtest.application` を import しない。
- `evaluation` が `strategy.compiler` を参照するのは、実験 manifest に `CompiledStrategy` の内容ハッシュを固定するため。`strategy.runtime` と `strategy.catalog` は評価に不要であり禁止する。
- `backtest` が `strategy.runtime` を参照するのは、戦略ランタイムの公開 API 型と、`backtest.engine` が実装するポート定義（`RuntimeContextView`、`OutputSink`）の型を使うため。

### 3.3 パッケージ内の層順序

上から下へ一方向。

| パッケージ | 順序（上 → 下） |
|---|---|
| `marketdata` | `adapters` → `application` → `domain` |
| `strategy` | `runtime` → `compiler` → `catalog` → `records` → `declarations` |
| `backtest` | `application` → `engine` → { `admission` \| `execution` \| `portfolio` \| `trace` } → `domain` |
| `evaluation` | `adapters` → `application` → `domain` |

`backtest` の中間層4つは互いに独立とし、相互 import を禁止する。相互に必要な型は `domain` に置く。`engine` がそれらを組み合わせる。

各 layers 契約は `exhaustive = true` とし、コンテナ直下のサブパッケージはすべて層として宣言する。宣言のないサブパッケージを追加すると契約が失敗する。意図的に層の外に置くモジュールは `exhaustive_ignores` に列挙し、その理由を本書に記す（現時点では該当なし）。

## 4. ポートの所在（確定）

ポートは**利用側**の application 層が `typing.Protocol` で定義し、提供側または `app` が実装する（依存性逆転）。実装者はポート定義を import せず構造的に満たし、`app.composition` が結線する（第2.2節 規則7）。

| ポート | 定義場所 | 実装者 | 用途 |
|---|---|---|---|
| `RawBarSource` | `marketdata.application.ports` | `marketdata.adapters.csv_source` | 原 CSV の読込 |
| `SnapshotStore` | `marketdata.application.ports` | `marketdata.adapters.parquet_store` | snapshot の保存・読込 |
| `MarketDataView` | `strategy.runtime.ports` | `marketdata.application.asof` | 判断時点の as-of 読み取り（最新確定足、履歴窓、期待足検査） |
| `RuntimeContextView` | `strategy.runtime.ports` | `backtest.engine` | 現在処理中の建玉・許可された口座情報 |
| `OutputSink` | `strategy.runtime.ports` | `backtest.engine`（trace へ転送） | `OutputRecord` の受け取り |
| `PublicationFeed` | `backtest.application.ports` | `marketdata.application.publication` | `available_at` 順の公開イベント列 |
| `ExecutionSeries` | `backtest.application.ports` | `marketdata.application.asof` | 執行用系列の open/high/low/close と、予定上の次の足（D03 §6.3） |
| `IntrabarSeries` | `backtest.application.ports` | `marketdata.application.asof` | 足内競合を解く下位足の供給（D06 §7.4） |
| `Calendar` | `backtest.application.ports` | `marketdata.domain.calendar`（domain 型そのもの） | 期限・候補 open・休場の判定 |
| `StrategyRuntime` | `backtest.application.ports` | `strategy.runtime.evaluator` | 公開バッチと現在状態を渡し、出力・注文意図・管理要求を受け取る |
| `TraceSink` | `backtest.application.ports` | `evaluation.adapters.fs_store` または `app` | 記録の書き出し |
| `ResultWriter` | `backtest.application.ports` | 同上 | `BacktestResult` と run manifest の保存 |
| `BacktestRunner` | `evaluation.application.ports` | `backtest.application.run_backtest`（`app` が適合させる） | 単一 run の実行 |
| `SnapshotCatalog` | `evaluation.application.ports` | `marketdata.application`（`app` が適合させる） | 実験 manifest に固定する snapshot の参照と partition のアクセス分類の取得 |
| `ResultRepository` | `evaluation.application.ports` | `evaluation.adapters.fs_store` | 結果の読み書き |
| `ExperimentStore` | `evaluation.application.ports` | `evaluation.adapters.fs_store` | 実験 manifest・探索履歴の保存、試行台帳の追記と読込（v2.9。D09 v0.2 §10.10・§16.2 の7。操作は D07 §3） |
| `TickArchiveSource` | `marketdata.application.ports` | `marketdata.adapters` | 元データの再取得（補充）で、時間ファイル1本を提供元から取得して結果を返す（v2.9。D03 v1.15 §14.16・§14.20 の1） |
| `RefillStore` | `marketdata.application.ports` | `marketdata.adapters` | 補充の作業ディレクトリ・tick の保管場所・補充分の読み書き（v2.9。同上） |
| `HoldoutAccessLog` | `evaluation.application.ports` | `marketdata` の消費の記録の追記・導出と、git の取得・コミット・push を行う adapters（`app` が適合させる。v2.8。D09 v0.1 §16 の9、2026-09-29 の人間の決定 Q11） | 封印期間の**消費の記録**（`access_log.jsonl`。ADR-0014 の許可の発行・消費と、研究・開発用途の opt-in の記録）。品質確認の閲覧の記録は持たない（v2.11。ADR-0035・ADR-0036）（~~操作は D09 の後続版~~ v2.14: 操作は D09 v0.5 §9.10.2 の段 2 (a)・段 4 と D09 §9.10.13 の 3 に当たる。ポートの型（`evaluation.application.ports`）が持つ操作は 3 つ: `require_published_base`（origin の既定ブランチに知らない追記が無いことと、作業木のこれから commit するファイルがコミット済みの内容の後ろに行を足しただけであることの確かめ。**後からの違反の判定の管理コマンド用**で、やり直しで追記を残す方式。PR #114）、`append_row`（版 1 の消費の行を 1 行追記して読み直し、一致を確かめる。D09 §9.10.4）、`publish`（指定したファイルだけを commit して origin の既定ブランチへ強制せずに push する。push の失敗では commit を取り消し、最終検証では追記したファイルもコミット済みの内容に戻す（D09 の仮置き R2-2）。push の結果が分からないときは origin に尋ね直す）。git の実装（`app.holdout_access_log.GitHoldoutAccessLog`）は、ほかに次の確かめを持ち、`app` が直接呼ぶ: `require_clean_base`（**最終検証の段 2 (a)**。作業木が既定ブランチの上にあり、先頭が origin の先頭と同じで、消費の対象を持つ snapshot の manifest が先頭にあり、その消費の記録が無視されず、作業木の内容がコミット済みの内容と同じ（追記が無い）こと。D09 の仮置き R2-20）、`require_logs_match_origin`（**受入れの初期状態の例外 2**。origin の先頭が手元の先頭の祖先で、確定済みの snapshot の消費の記録の作業木の内容が origin の既定ブランチ上と同じこと。D09 §9.10.13 の 3、仮置き R2-16）。どれも失敗したら止まる（fail-closed）。行の型は `marketdata.domain.consumption_log`）。v2.11: 後から品質確認の条件違反と判定した閲覧の消費の記録も、人間だけが使う管理コマンド（`app.cli`。関所の品質確認の許可を実装する PR（D15 §2.2 の S3）で足す）がこのポートを通して追記・コミット・push する（【決定】PR #80 の仮置き 20。ADR-0035 第3項） |
| `QualityAccessLog`【決定】 | `evaluation.application.ports` | `marketdata.adapters` の品質確認の閲覧の記録の追記を行う adapters（行の型は `marketdata.domain`。`app` が適合させる。`HoldoutAccessLog` と同じ形） | 2024 年以降の区分（封印の区分と隔離の区分。ADR-0035 第0項の 3）の**品質確認の閲覧の記録**の追記（v2.11。ADR-0035 の第4項、ADR-0036 の第9項の 4）。消費の記録とは別のポート・別の記録 |

ポート名は D02 以降で変更されうるが、**所在（どのパッケージの application が定義するか）と実装者の層**は本書で確定する。

**【2027-01-01 注記（上の表の 3 行の、今の形）】**

- `StrategyRuntime` の定義場所は `strategy.runtime.ports` で、`backtest.application.ports` には定義も再公開も無い。[D05](D05_strategy_runtime.md) 第3節の型の表が `runtime` に置くと決めた形である。使う側の `backtest.engine.loop` と `backtest.application.run_backtest` は、第3.2節が許す `strategy.runtime` から直接 import する。仮決定（merge で確定）。ブランチ `docs/audit-2-notes-and-small-fixes` の項目 11。
- `IntrabarSeries` の実装者は `marketdata.application.asof` ではなく、`app.composition` の非公開のクラス `_IntrabarBars` である。許可された partition の足だけを受け取り、区間に収まる下位足を返す。置き場所だけの違いで、返す足と run の結果は変わらない。今の形のままにして、表の実装者を `app` と読む（merge の前に人間に問う。ブランチ `docs/audit-2-notes-and-small-fixes` の項目 3）。
- `HoldoutAccessLog` の行の「後からの違反の判定の管理コマンド用で、やり直しで追記を残す方式」は、2026-11-02 に改めた。push が断られたら、最終検証と同じく、commit を取り消し、追記したファイルもコミット済みの内容に戻す（[D09](D09_multi_run_evaluation.md) 第9.10.13節の 2026-11-02 の追記。人間の決定）。

**元データの再取得（補充）の型の置き場所**（v2.9。D03 v1.15 §14.16・§14.20 の1）: tick の型・時間ファイルの結果の区分・補充の manifest の型・失敗の型は `marketdata.domain` に置く。対象足の導出・集約・検証・識別子の計算・取得の順序と中断・再開の判断・待ち時間の計算は実時計・通信・ファイルを持たない規則として書き（第2.2節の規則2）、通信・待ち・解凍・ファイルの読み書き・取得時刻の実時計は上の2つのポートの実装（`marketdata.adapters`）の側に置く。設定の読込とコマンドは `app.config`・`app.cli` に置く。

**利用側が application より下の層なら、構造は下の層で定義し application が同じ名前で再公開する**（確定。v2.4、2026-09-22 の人間の決定。PR #19）。`PublicationFeed` / `ExecutionSeries` / `IntrabarSeries` / `Calendar` を実際に使うのは `backtest.engine` であり、エンジンは1つ上の `backtest.application` を import できない（第3.3節の層順序）。そこで構造（`Protocol`）を `backtest.engine.loop` に置き、`backtest.application.ports` がそれを再公開する。**表の「定義場所」は引き続きポートの所在の正本**であり、結線するのも `app.composition` のままである（実装者はどちらの名前も import せず、構造的に満たす）。この扱いは D06 §3 にも記載する。

## 5. 外部ライブラリの配置（確定）

| ライブラリ | 許可する場所 | 備考 |
|---|---|---|
| 標準ライブラリ（`decimal`、`datetime`、`zoneinfo`、`dataclasses`、`typing`、`hashlib`、`tomllib` 等） | すべて | — |
| Pydantic v2 | `app.config` のみ | ADR-0011 |
| YAML パーサ | `app.config` のみ | ADR-0018。読込条件は第10.1節 |
| 表形式ライブラリ（pandas / polars）、pyarrow | `marketdata.adapters`、`evaluation.adapters`、`app` | B-5 は未決定。いずれにせよ adapters 限定 |
| DuckDB 等の集計 | `evaluation.adapters` のみ | 必要になった時点で追加 |
| NumPy | `strategy.catalog` の部品実装内部のみ（条件は第5.1節）、adapters、`app` | ADR-0021 |
| hypothesis、pytest | `tests/` のみ | — |
| AWS の SDK（boto3・botocore） | `evaluation.adapters` のみ（`src/` の中）。`tools/` はパッケージの外なので制限しない | v2.19。[D37](D37_cloud_execution_aws.md) の決定 20・仮置き 58。いま使うのは試行台帳の S3 の置き場（`evaluation.adapters.s3_trial_ledger`）だけ。`app` は宣言の文字（バケットとプロファイルの名前）を渡すだけで import しない。契約 F5d が機械検査する |

初版の `pyproject.toml` はランタイム依存を持たない。ライブラリは、それを使う設計文書の承認時に追加する。

### 5.1 NumPy の使用条件（確定）

`strategy.catalog` に限り、承認された純粋な数値計算ライブラリとして NumPy を使用できる。使用許可は確定、実際に使用する部品は D04/D05 で決める。条件は次のとおり。

- `numpy.ndarray` を部品の公開入出力・状態・trace に出さない。部品の入出力・状態は domain 型（`records`、`declarations` の型と Python の組込み型）だけで表す。
- NumPy の乱数やグローバル状態（`numpy.random`、`numpy.seterr` 等）を使用しない。
- NumPy は部品実装内部の決定論的計算に限定する。
- 使用版を `uv.lock` と環境 manifest（run manifest の環境情報）に記録する。
- NumPy を使わない単純な部品へ使用を強制しない。

## 6. import-linter 契約（確定）

第3節と第5節を次の契約として `pyproject.toml` に記述し、CI と `tests/architecture/` の両方で検査する（ADR-0004）。`include_external_packages = true` とする。layers 契約はすべて `exhaustive = true` とし、未宣言のサブパッケージの追加を検出する。契約名（L1、L2a〜L2c、F1a〜F8、F5c、F5d）は CI の出力で参照するため変更しない。

```toml
[tool.importlinter]
root_packages = ["odyssey_fx"]
include_external_packages = true

# (L1) パッケージ間の依存方向。container 付き相対レイヤ・exhaustive で
#      未宣言のトップレベルサブパッケージの追加を検出する。
[[tool.importlinter.contracts]]
name = "L1: package layers (app > evaluation > backtest > strategy > marketdata > common)"
type = "layers"
containers = ["odyssey_fx"]
layers = ["app", "evaluation", "backtest", "strategy", "marketdata", "common"]
exhaustive = true

# (L2) パッケージ内の層。`|` は独立（相互 import 禁止）、`:` は相互 import 許可なので使わない。
[[tool.importlinter.contracts]]
name = "L2a: clean architecture layers inside marketdata / evaluation"
type = "layers"
containers = ["odyssey_fx.marketdata", "odyssey_fx.evaluation"]
layers = ["adapters", "application", "domain"]
exhaustive = true

[[tool.importlinter.contracts]]
name = "L2b: strategy layers (runtime > compiler > catalog > records > declarations)"
type = "layers"
containers = ["odyssey_fx.strategy"]
layers = ["runtime", "compiler", "catalog", "records", "declarations"]
exhaustive = true

[[tool.importlinter.contracts]]
name = "L2c: backtest layers (application > engine > admission|execution|portfolio|trace > domain)"
type = "layers"
containers = ["odyssey_fx.backtest"]
layers = [
    "application",
    "engine",
    "admission | execution | portfolio | trace",
    "domain",
]
exhaustive = true

# (F1) adapters は app と同じパッケージ内の上位層からのみ参照できる
[[tool.importlinter.contracts]]
name = "F1a: marketdata.adapters is not importable outside marketdata and app"
type = "forbidden"
source_modules = [
    "odyssey_fx.common",
    "odyssey_fx.strategy",
    "odyssey_fx.backtest",
    "odyssey_fx.evaluation",
]
forbidden_modules = ["odyssey_fx.marketdata.adapters"]

[[tool.importlinter.contracts]]
name = "F1b: evaluation.adapters is not importable outside evaluation and app"
type = "forbidden"
source_modules = [
    "odyssey_fx.common",
    "odyssey_fx.marketdata",
    "odyssey_fx.strategy",
    "odyssey_fx.backtest",
]
forbidden_modules = ["odyssey_fx.evaluation.adapters"]

# (F2) strategy は marketdata.domain のみ参照できる
[[tool.importlinter.contracts]]
name = "F2: strategy may use marketdata.domain only"
type = "forbidden"
source_modules = ["odyssey_fx.strategy"]
forbidden_modules = ["odyssey_fx.marketdata.application"]

# (F3) backtest は戦略部品カタログを参照しない
[[tool.importlinter.contracts]]
name = "F3: backtest does not depend on the strategy component catalog"
type = "forbidden"
source_modules = ["odyssey_fx.backtest"]
forbidden_modules = ["odyssey_fx.strategy.catalog"]

# (F4) evaluation は backtest の domain / trace のみ参照できる（実行は BacktestRunner ポート経由）
[[tool.importlinter.contracts]]
name = "F4: evaluation may use backtest.domain / trace only"
type = "forbidden"
source_modules = ["odyssey_fx.evaluation"]
forbidden_modules = [
    "odyssey_fx.backtest.engine",
    "odyssey_fx.backtest.admission",
    "odyssey_fx.backtest.execution",
    "odyssey_fx.backtest.portfolio",
    "odyssey_fx.backtest.application",
]

# (F5) 外部ライブラリは adapters と app に限定する
[[tool.importlinter.contracts]]
name = "F5a: no dataframe / serialization libraries outside adapters and app"
type = "forbidden"
source_modules = [
    "odyssey_fx.common",
    "odyssey_fx.marketdata.domain",
    "odyssey_fx.marketdata.application",
    "odyssey_fx.strategy",
    "odyssey_fx.backtest",
    "odyssey_fx.evaluation.domain",
    "odyssey_fx.evaluation.application",
]
forbidden_modules = ["pandas", "polars", "pyarrow", "pydantic", "yaml", "duckdb"]

# (F5c) 設定解析ライブラリは app.config だけ（app 配下の他のすべてのモジュールから不可）
[[tool.importlinter.contracts]]
name = "F5c: config parsers only in app.config"
type = "forbidden"
source_modules = ["odyssey_fx.app"]
forbidden_modules = ["pydantic", "yaml"]
# app.config とその配下だけが設定解析ライブラリを直接 import できる
ignore_imports = [
    "odyssey_fx.app.config -> pydantic",
    "odyssey_fx.app.config.** -> pydantic",
    "odyssey_fx.app.config -> yaml",
    "odyssey_fx.app.config.** -> yaml",
]
# app.cli -> app.config -> yaml の間接経路は正当なので、直接 import だけを禁止する
allow_indirect_imports = true
# app.config が設定解析ライブラリを import するまでは ignore_imports が未使用になるため、エラーにせず警告に留める
unmatched_ignore_imports_alerting = "warn"

# (F5d) AWS の SDK は evaluation.adapters だけ（v2.19。D37 §5.9 の 5、仮置き 58）。app は宣言の
#       文字を渡すだけで import しない。app -> evaluation.adapters -> boto3 の間接経路は正当なので、
#       直接 import だけを禁止する（ほかの source からの間接経路は L1・L2a・F1b が先に塞ぐ）。
[[tool.importlinter.contracts]]
name = "F5d: AWS SDK only in evaluation.adapters"
type = "forbidden"
source_modules = [
    "odyssey_fx.common",
    "odyssey_fx.marketdata",
    "odyssey_fx.strategy",
    "odyssey_fx.backtest",
    "odyssey_fx.evaluation.domain",
    "odyssey_fx.evaluation.application",
    "odyssey_fx.app",
]
forbidden_modules = ["boto3", "botocore"]
allow_indirect_imports = true

[[tool.importlinter.contracts]]
name = "F5b: no numpy outside adapters, app and strategy.catalog"
type = "forbidden"
source_modules = [
    "odyssey_fx.common",
    "odyssey_fx.marketdata.domain",
    "odyssey_fx.marketdata.application",
    "odyssey_fx.strategy.declarations",
    "odyssey_fx.strategy.records",
    "odyssey_fx.strategy.compiler",
    "odyssey_fx.strategy.runtime",
    "odyssey_fx.backtest",
    "odyssey_fx.evaluation.domain",
    "odyssey_fx.evaluation.application",
]
forbidden_modules = ["numpy"]

# (F6) backtest は marketdata.domain のみ参照できる（フィード・執行系列・カレンダーはポート経由）
[[tool.importlinter.contracts]]
name = "F6: backtest may use marketdata.domain only"
type = "forbidden"
source_modules = ["odyssey_fx.backtest"]
forbidden_modules = ["odyssey_fx.marketdata.application"]

# (F7) evaluation は marketdata.domain のみ参照できる（snapshot 取得は SnapshotCatalog ポート経由）
[[tool.importlinter.contracts]]
name = "F7: evaluation may use marketdata.domain only"
type = "forbidden"
source_modules = ["odyssey_fx.evaluation"]
forbidden_modules = ["odyssey_fx.marketdata.application"]

# (F8) evaluation は strategy の declarations / records / compiler のみ参照できる
[[tool.importlinter.contracts]]
name = "F8: evaluation may use strategy.declarations / records / compiler only"
type = "forbidden"
source_modules = ["odyssey_fx.evaluation"]
forbidden_modules = ["odyssey_fx.strategy.runtime", "odyssey_fx.strategy.catalog"]
```

契約の追加・緩和は本書の改訂を伴う（第12節）。`tests/architecture/` には、`lint-imports` の実行に加え、契約定義そのもの（L2c の `|` 区切り、全 layers 契約の `exhaustive = true`、F1a〜F8 の存在、F5c と F5d の禁じる元・禁じる先・間接経路の扱い）を検査するテストを置く。`lint-imports` は契約が空虚でも成功するためである。

## 7. ディレクトリ構成（確定）

### 7.1 トップレベル

```text
Odyssey-TradingResearch/
├── CLAUDE.md
├── README.md
├── pyproject.toml                # 配布名 odyssey-trading-research、requires-python ">=3.12,<3.13"、hatchling
├── uv.lock
├── .python-version               # 3.12.13
├── .gitignore                    # data/raw、data/snapshots の実体、runs/、.venv 等を除外。snapshot の manifest.json と access_log.jsonl は再包含
├── .github/workflows/ci.yml
├── .claude/skills/pr-review/     # 本リポジトリ用に書き換えたレビュー手順
├── .claude/agents/               # 作業役の定義（実行器が起動する発想・分析・確かめの役、カードの書き手、レビューの役。v2.18）
├── docs/
│   ├── design/                   # 設計文書
│   ├── decisions/                # ADR
│   ├── traces/                   # 紙上トレース（T01）
│   └── pr_review_policy.md       # レビュー方針
├── tools/                        # パッケージ外の道具。src/odyssey_fx からは import しない。依存規則の契約の外（v2.18 で 5 区分を書いた）
│   ├── ops/                      # 運用スクリプト（Codex review poller、研究の実行器、仮説カード、スワップの取り込みと照合 等）
│   ├── survey/                   # データ提供元・時刻の規則の調査スクリプト（D12）
│   ├── viewer/                   # 研究の画面（実験を人間が画面で確かめる表示）
│   ├── cards/                    # 仮説カードの読み戻し（D30 §4）
│   └── evaluation_checks/        # 評価の仕組みの見分ける力の検査（D31。人工の値だけ）
├── src/odyssey_fx/               # 第7.2節
├── configs/                      # 第10節
├── data/                         # 第10節。実体は git 管理外
├── runs/                         # 第10節。git 管理外
├── research/                     # 第10.4節。試行台帳 trial_ledger.jsonl（git 管理。v2.9）と追記のロック trial_ledger.lock（git 管理外。v2.10）、
│                                 # 【決定】品質確認の閲覧の記録 quality_access_log.jsonl（git 管理）と追記のロック quality_access_log.lock（git 管理外）（v2.11）
├── checks/                       # 評価の仕組みの見分ける力の検査の結果（D31 §6.1）。人工の値だけ。git 管理外（v2.18）
└── tests/                        # 第9節
```

### 7.2 `src/odyssey_fx/`

サブパッケージ構成は確定。モジュール名（`.py`）は初期構成であり、後続文書が本書の層規則内で追加・分割できる。

```text
odyssey_fx/
├── __init__.py                   # __version__
├── py.typed
├── common/
│   ├── time.py                   # UtcTime, Interval（半開）, ProcessingPoint
│   ├── ids.py                    # 用途別 ID 型と決定論的採番（ADR-0006）
│   ├── money.py                  # Price, Quantity, Money, CurrencyCode, float→Price 変換
│   ├── symbol.py                 # Symbol, SymbolSpec
│   ├── timeframe.py              # TimeframeRef
│   ├── reason.py                 # ReasonCode, 型付き詳細
│   ├── refs.py                   # PolicyRef, EvidenceRef, ContractRef, ImplementationRef, ConfigDigest 等
│   ├── canonical.py              # 正規化エンコードとダイジェスト（D02 §9）
│   └── errors.py                 # KernelValueError（D02 §10）
├── marketdata/
│   ├── domain/                   # bar, series, calendar, schedule, snapshot, delay, aggregation, integrity
│   ├── application/              # ports, acceptance, aggregation, asof, publication, integrity
│   └── adapters/                 # csv_source, parquet_store
├── strategy/
│   ├── declarations/             # contract, instance, definition, specs, refs, read_spec, missing,
│   │                             # evaluation, entry_policy, state_spec, temporal, datatypes
│   ├── records/                  # records（OutputRecord/Observation）, payloads（役割別）
│   ├── catalog/                  # registry と部品群（features/ conditions/ permissions/ triggers/
│   │                             # filters/ orders/ protection/ exits/）
│   ├── compiler/                 # validate, graph, capability, hashing, compiled
│   └── runtime/                  # ports, evaluator, requests, waiting, supersession, opportunities
├── backtest/
│   ├── domain/                   # orders, fills, reservations, positions, account, events, policies
│   ├── engine/                   # phases, loop, clock, run_end
│   ├── admission/                # request_assembly, risk_assessment, admission
│   ├── execution/                # fill_model, spread, protection_hits, emergency, cost_model
│   ├── portfolio/                # ledger, mtm, conversion
│   ├── trace/                    # recorder, result, manifest
│   └── application/              # run_backtest, ports
├── evaluation/
│   ├── domain/                   # metrics, status, research_policy, experiment, search, splits
│   ├── application/              # evaluate_run, run_experiment, manifest, holdout_gate, ports
│   └── adapters/                 # fs_store, report
└── app/
    ├── composition.py            # 唯一の構成ルート
    ├── config/                   # 設定ファイル → 宣言型（Pydantic v2 と YAML パーサはここだけ）
    └── cli/                      # data accept / strategy compile / backtest run / eval run / experiment run
```

段階−1 ではサブパッケージの `__init__.py`（責務の docstring 付き）だけを作り、モジュールは各設計文書の承認後に追加する。

## 8. 命名・モジュール規約（確定）

- ポートは `Protocol` クラスとし、`ports.py` に集約する。名前は役割名（`MarketDataView`）で、`I` 接頭辞や `Port` 接尾辞は付けない。
- 宣言型・記録型・注文系の型は `@dataclass(frozen=True, slots=True)`。判別可能な union は区分タグ（`kind` フィールド）を持つ dataclass の `Union` で表す。
  - **【2027-01-01 注記（公開イベントの `kind`）】** `marketdata.application.publication` の公開イベントの 4 つの型（`ScheduledBoundary`・`Publication`・`ExecutionOpen`・`ExecutionBarComplete`）の `kind` は、dataclass のフィールドではなく、型ごとに固定のクラス属性である。構築の引数と正規化エンコードには入らない。この 4 つはメモリの中で受け渡すだけで、保存もダイジェストの計算もしないため、今の形のままにする。保存かダイジェストに使うときは、先に `kind` をフィールドにする（merge の前に人間に問う。ブランチ `docs/audit-2-notes-and-small-fixes` の項目 4）。
- ID 型は `NewType` ではなく、用途ごとの frozen dataclass（不透明型）。比較・ハッシュ・文字列化を明示する。
- パッケージ間で参照する型は、提供側の `__init__.py` で再エクスポートしてよい。ただし `adapters` と `application` の型は再エクスポートしない（第3.2節の許可表で不可の参照が `__init__` 経由で通らないようにする）。
- `__all__` を公開モジュールに定義する。
- 例外は各パッケージの domain に基底例外を1つ置き、構造エラー（設計・接続・能力）と実行時失敗（`DATA_ERROR` 等）をサブクラスで分ける。
- モジュール名・関数名は snake_case、型は PascalCase、定数は UPPER_SNAKE。日本語はコメント・docstring に限る。

## 9. テストの配置（確定）

| ディレクトリ | 種別 | 内容 |
|---|---|---|
| `tests/unit/` | 単体 | domain・application の純粋なテスト。パッケージ構成をミラーする |
| `tests/semantics/` | 意味論 | 上位文書 §7.2・§4.7.15E の項目を1件1テストで名前を付けて固定 |
| `tests/property/` | プロパティ | hypothesis による不変条件（先読み不変、SL 単調性、台帳整合、冪等性） |
| `tests/golden/` | golden | 人工データの固定 trace との突合 |
| `tests/integration/` | 統合 | 複数の層を通した経路を確かめる。**内部の関数を直接呼んでも、コマンドを経由してもよい**。紙上トレース T01 の経路がここに入る |
| `tests/acceptance/` | 受入 | **段階の完了条件そのもの**を、人工データを受入れから評価まで1本に通して確かめる |
| `tests/architecture/` | 依存規則 | `lint-imports` の実行と、契約定義そのものの検査（第6節） |
| `tests/fixtures/synthetic/` | 生成器 | DST 境界・週末・欠損・gap・SL/TP 同時到達を含む人工市場データ |

テストは `uv run pytest` で実行し、外部データ・ネットワークに依存しない。実データを使うテストは段階4以降に別マーカーで分ける。

各層の責務・命名・どの層に書くかの判断は [D08](D08_test_strategy.md) が定める。**本表はディレクトリと種別の対応の正本**であり、D08 はこれを参照して責務と命名を足す。

## 10. 設定・データ・成果物の配置（確定）

### 10.1 `configs/`（ADR-0018）

人間が編集する宣言は YAML、機械生成の manifest は JSON。

```text
configs/
├── strategies/     # StrategyDefinition
├── experiments/    # ExperimentSpec
├── policies/       # research / risk / execution / cost（版付き）
├── symbols/        # SymbolSpec
├── calendars/      # 取引カレンダー・時間足定義・公開スケジュール
├── datasources/    # 原データの列対応・時刻規約・宣言する価格基準（D03 §9）
├── ledger/         # 試行台帳の置き場の宣言 trial_ledger_store.yaml（v2.19。D37 §5.4・仮置き 41・63）。手元のファイル（local）か
│                   # 台帳の置き場の S3（s3）か。experiment run がこれで置き場を選ぶ。人間が PR の merge で変える（定型 PR では変えない）
├── quality_checks/ # 【決定】品質確認の許可の定義（道具の名前と版・設定のダイジェスト・対象の区分と期間・出力の種類）。
│                   # 人間が PR の merge で承認する（v2.11。ADR-0036 の第4項）
└── runner/experiment_templates/  # 順 11 の実行器が仮説カードから実験設定を作るときの通貨ごとの型板 <通貨>.yaml（v2.15。D25 §3.8・仮置き 9）。
                                  # 研究ポリシーの比較の前提に無い値（環境・執行系列・解像度の階層・乱数の種・口座の識別子・注文の有効時間・
                                  # 参照の気配の出どころ）だけを持つ。人間が PR の merge で承認する（定型 PR では変えない。D25 §6.2）
```

YAML の読込条件（`app.config` が強制する）:

- YAML 1.2 相当の安全な読込（任意オブジェクトの構築を行わないローダ）。
- カスタムタグ禁止。
- 重複キーはエラー。
- merge key（`<<`）、anchor/alias の展開など、展開後の内容がレビュー時に分かりにくい機能は禁止。
- 全設定ファイルに `schema_version` 必須。未知の版・未宣言キー・型不一致は拒否。
- Pydantic v2 で検証した後、frozen dataclass（各パッケージの宣言型）へ変換する。Pydantic モデルは `app.config` から外へ出さない。

### 10.2 `data/`（ADR-0013、ADR-0014）

```text
data/
├── raw/market/                     # 移管した20個の CSV。上書き禁止。git 管理外
│   └── refill/                     # 補充分（v2.9。D03 v1.15 §14.11、ADR-0013）。<refill_id>/ の
│                                   # refill_manifest.json と validation.json は git 管理、補充した足のファイル・
│                                   # tick の保管場所 _ticks/・作業ディレクトリ _work/ は git 管理外。一度書いたら変えない
└── snapshots/<snapshot_id>/
    ├── manifest.json               # git 管理。digest・出所・銘柄・価格基準・期間・行数・変換コード版・
    │                               # partition ごとのアクセス分類
    ├── integrity_report.json       # git 管理。完全性検査の報告（検査種別・系列・区間・重大度・構造的な詳細のみ。
    │                               # 価格統計を含めない）。manifest のダイジェスト対象（D03 v1.7、ADR-0013 改訂）。
    │                               # 確定段階で再実行した snapshot は integrity_report_provisional.json も git 管理
    ├── access_log.jsonl            # git 管理。追記専用の消費の記録（許可の発行・消費・研究用途の opt-in）。
    │                               # HoldoutState はここから導出（ADR-0014）。品質確認の閲覧の記録は置かない（v2.11。ADR-0035）
    └── <partition>/…               # 実体。git 管理外。アクセス分類ごとに分ける。旧データの snapshot は
                                    # RESEARCH_HISTORY / LEGACY_HOLDOUT / QUARANTINED_UNASSIGNED（ADR-0014）、
                                    # OANDA MT5 の経路の snapshot は RESEARCH_HISTORY と 2 つの封印の区分
                                    # （2024 年以降・前向き。名前は S3（PR #110 の S3-1 で決定済み）。ADR-0038。v2.12）
                                    # 名前は HOLDOUT_SINCE_2024 / FORWARD_HOLDOUT（PR #110 の
                                    # 仮置き S3-1 の決定）。<区分>/<取引週の始まり>/ に分ける（ADR-0038 第2項の「3 の補足」）
```

**【2026-12-27 注記（v2.21。ブランチ `fix/ci-and-build-pins`）】** `.gitignore` は、`data/` の下のうち `raw/`・`snapshots/`・`spread_tables/`・`swap_discrepancy/`・`swap_tables/` の 5 つだけを版管理の対象にし、その中で追跡するファイルはこれまでどおり決める。それ以外の置き場と、`data/` の直下のファイルは、丸ごと git 管理外になる。置き場を足すときは、`.gitignore` に戻す行と中身の規則を足し、`tests/architecture/test_gitignore_layout.py` の一覧に足す。鍵と接続の情報のファイル（どの階層に置いても、名前で見る）も、git 管理外にする。この注記の決めは、人間の決定 2026-12-27（PR #639 の仮置き 5 = A「今ある 5 つだけを入れ、ほかは丸ごと除外する」。原文は [D02](D02_common_kernel.md) の付録 A）である。

`LEGACY_HOLDOUT` と `QUARANTINED_UNASSIGNED` の partition は、`evaluation.application.holdout_gate` を通らない読込経路を持たない。**v2.12**: OANDA MT5 の経路の 2 つの封印の区分（2024 年以降の封印の区分・前向きの封印の区分。ADR-0038 第1項）の partition も同じで、読む経路は受入れ（分類・確定・承認を含む。品質確認の許可の下）と、関所を通る最終検証のコマンドだけである（ADR-0037 第1項の 3 の 3）。`CONSUMED` を研究・開発用途の opt-in で読む規則は 2024-01-01 以降の区分に当てない（ADR-0038 第8項の 1）。旧データの snapshot の 2024 年以降の partition は、どの経路でも読まない（D12-1）。`marketdata.application.asof` は、渡された partition 集合の外を読めない構造にする（D03 で具体化）。

**品質確認の読み取りと原ファイル**（v2.11。長期評価の設計 D11 の改訂依頼 6-17 の (b)〜(d)。人間の決定 P1-3（2026-10-11）・K-55（2026-10-13）。ADR-0035・ADR-0036。順 6 の S1）:

- **区分の呼び方**: 本項の**封印の区分**は `HoldoutState` を持つ区分すべて（旧データの snapshot の `LEGACY_HOLDOUT` と、OANDA MT5 の経路の 2024 年以降の封印の区分・前向きの封印の区分。ADR-0038 第1項）、**隔離の区分**は `QUARANTINED_UNASSIGNED`（旧データの snapshot にだけある。ADR-0038 第6項の 3）、**2024 年以降の区分**はその総称である（ADR-0035 第0項の 3）。上の段落の「`LEGACY_HOLDOUT` と `QUARANTINED_UNASSIGNED` の partition」は、ADR-0038 の後は 2024 年以降の区分の partition と読む（v2.12 で、「ADR-0014 を置き換える決定記録（D15 §2.2 の S2a）」と書いていた箇所を ADR-0038 に直した）。
- **(b) 品質確認専用の許可と原ファイル**: 関所（`holdout_gate`）は、最終評価の許可（ADR-0014）とは別の型・別の手順の**品質確認専用の許可**を持つ（ADR-0036 の第3項）。2024 年以降の区分の partition に加え、**原ファイル（`data/raw/` 配下のすべての原ファイル。OANDA MT5 の 1 分足の原ファイル `data/raw/oanda_mt5/`、手元の旧データの CSV `data/raw/market/` と HistData の 1 分足 `data/raw/histdata/`、今後置く原ファイルを含む）の 2024 年以降を含む読み取りも関所を通す**。関所を迂回する読み取りの経路を作らない（P1-3）。品質確認の許可から作った読み取りの範囲は、as-of ビューへ渡す許可 partition 集合に入れない（ADR-0036 の第5項）。隔離の区分は、品質確認の許可があっても隔離を保つ（ADR-0036 の第6項）。許可の定義が覆ってよいのは、制約の改定文（ADR-0037）が取得と封印の取り込みを許す範囲（OANDA MT5 の 1 分足とそれから作る partition）の中だけで、手元の旧データの CSV の 2024 年以降を含むファイルは対象にしない（ADR-0036 の第4項。凍結のまま読まない。D12-1）。【決定】原ファイルは既定で 2024 年以降を含むものとして扱い、期間の終わりが 2024-01-01T00:00Z より前と宣言され、品質確認の許可の下で一度読んで確かめ、ハッシュを記録したファイルだけを、ハッシュの一致を確かめてから許可なしで読む（ADR-0036 の第8項）。確認済みのファイルの一覧（置き場・ハッシュ・確認した閲覧の識別子）は `configs/datasources/` に版管理で置き、人間が PR の merge で足す。不一致なら読まずにエラーで止まる（【決定】PR #80 の仮置き 17）。
  - **【2027-01-01 注記（スワップの CSV）】** 許可の定義が覆ってよい範囲には、OANDA MT5 の 1 分足のほかに、人間が保存したスワップの CSV（`data/raw/oanda_swap/<取得日>/<ファイル>`）の受入れも入る。[ADR-0036](../decisions/0036-quality-check-permit-in-holdout-gate.md) 第4項の 2026-12-02 の注記と、[D29](D29_swap_accrual_design.md) 第3.9.4節・仮置き 156・165 の決定による。この注記より後に足した受入れ（幅の系列）は、同じ ADR の 2026-12-24 の注記が正本である。
- **(c) 受入れと関所の依存関係**: 受入れ（`data accept` と MT5 経路の 1 分足の受入れ。D03 §15.3）も、2024 年以降を含む原ファイルを読むなら関所の品質確認の許可を通す。受入れを理由に迂回させない（K-55）。封印の取り込みの受入れ（D15-14 (a)・D15-17 (a)）もこの許可の下で行う。【決定】依存関係（ADR-0036 の第9項）: `app`（`app.cli` の品質確認のコマンドと、`app.composition` の品質確認専用の入口。run・探索・最終検証の入口は受け取らない。ADR-0036 の第5項の 1）が関所から品質確認の許可を受け、閲覧の記録の成功の後に、`marketdata.domain` に置く**読み取りの許可の値**を `marketdata` の受入れ・品質確認の道具に渡す。`marketdata` の原ファイルと partition の読み取りは、その値が覆わない 2024 年以降を含むファイル・partition を読まず、値が無ければ研究履歴だけを読む。`evaluation` は `marketdata.domain` だけを参照し（契約 F7）、`marketdata` は `evaluation` を参照しない（第3.2節）。第3.2節の許可表と第6節の契約は変えない。
- **(d) 閲覧の記録と消費の記録を分ける**: snapshot の `access_log.jsonl` は**消費の記録**（ADR-0014 の許可の発行・消費と研究・開発用途の opt-in）だけを持ち、`HoldoutState` はここから導出する。**品質確認の閲覧の記録**（ADR-0035 の第4項）は別の記録に置き、別のポート（第4節の `QualityAccessLog`）で追記する。品質確認の記録は `HoldoutState` を変えない（P1-3）。【決定】置き場は `research/quality_access_log.jsonl`（第10.4節）。
  - **【2027-01-01 注記（換算用の読み取り）】** `access_log.jsonl` には、許可の発行・消費と opt-in のほかに、換算のためだけに読んだことを残す行（種別 `CONVERSION_READ`）も入る。この行は状態の導出に数えず、partition は `SEALED` のまま残る。上のディレクトリの図の注記も同じに読む。行の書き方と読み方の正本は [D09](D09_multi_run_evaluation.md) 第9.10.4節（[D03](D03_marketdata_and_time.md) 第3.8節の 2026-12-31 の注記も参照）。
- (a)（補充の検証記録 `validation.json` の版管理を、非公開の完全な記録と公開用の要約に分ける方針。人間の決定 R-2a・L-28）は本版では扱わない。PR #80 の仮置き 1 への決定で区間台帳・生成経路と同じ次の文書 PR（D11 §9 の順 4'）に送った事項で、旧データの補充の経路は順 6 では当面使わない（D15 §3.1・§8.1）。本版では上の図の `refill/` の注記を変えない。

### 10.3 `runs/`

```text
runs/
├── <run_id>/                       # run manifest、trace、BacktestResult
├── runner/                         # 実行器の状態・動きの記録・削除の一覧（v2.16。D25 §2.3 の仮置き 23）
│   ├── step.lock                   #   「1 歩」の排他（30 分より古く書き手が居なければ次の 1 歩が外す）
│   ├── state/                      #   全体 global.json とカードごと cards/<カード>.json、切り離した処理の procs/
│   ├── log/events.jsonl            #   動きの記録（週の要約の件数の材料。成績の数値を持たない）
│   ├── deleted/<時刻>.jsonl         #   自動で消した一覧（パス・大きさ・SHA-256。D25 §4.5）
│   └── bundles/                    #   作業役の読む束（PR 8b）
├── reproductions/<実験>/v<版>/      # 実行器が起動した元の実験の再現の出力（v2.16。自動の削除の対象）
└── experiments/<実験の名前>/v<版>/  # 実験 manifest（記録票）と結末記録、探索履歴、集計（v2.7。D07 v2.0 §19.1）
    ├── search/ledger_execution.json # 探索の実験だけ。実行番号の束縛の記録（v2.10。D09 v0.3 §10.12.3）
    └── final/<execution>/           # 最終検証の申請 1 件の置き場（v2.14。D09 v0.5 §9.10.5）
        ├── final.lock               # 申請の進行中のロック（段 3 で作り、段 5 の終わりで消す）
        ├── permit.json              # 控え（段 4 の push の成功の直後。価格・指標の値を持たない）
        ├── final_evaluation.json    # 最終検証の記録（段 5 の終わり。指標の値は評価の成果物を参照する）
        ├── report.md                # 人が読むレポート
        ├── attempts.jsonl           # やり直し（--resume）の試みの記録（仮置き R2-25）
        └── attempts/<n>/            # やり直しで退けた前の試みの途中の成果物（開かずに移す。仮置き R2-24）
```

git 管理外。形式は B-7（仮置き: Parquet ＋ JSON）。

**実験のディレクトリ名は、人間が付けた実験の名前と版**である（v2.7、D07 v2.0 §19.1）。共通カーネルの `ExperimentId`（D02 §7.1）は内容のダイジェストなので、ディレクトリ名にすると同じ版の中身を書き換えたときに別の場所になり、事前固定の検査が前の記録票を見つけられない。`ExperimentId` は記録票の中に置く。

**探索の実験の実行番号の束縛の記録**（v2.10。D09 v0.3 §10.12.3、§16.3 の3）: 探索の実験の版のディレクトリの `search/ledger_execution.json` に、その実行の試行台帳の実行番号と開始の行のダイジェストを置く。`search/` の中にあるので、同じ版の再実行の退避で探索の記録とともに `search.<n>/` へ移る。読み書きは `ExperimentStore`（第4節）経由。

**実行器の置き場**（v2.16。順 11 の PR 8a。[D25](D25_research_runner_and_queue.md) §2.3・§2.4・§4.5・§9 の D01 §10 の行のうち PR 8a の分）: 実行器（「1 歩進める」の道具 `tools/ops/research_runner/`。パッケージ外。`src/odyssey_fx` からは import しない）は、状態・動きの記録・削除の一覧を `runs/runner/` に置く（git 管理外。成績の数値を持たない。仮置き 23）。探索の run・再現・審査は実行用の作業木 `.claude/worktrees/runner-exec`（枝 `runner/exec`。D25-7 (a)）の上で走らせ、成果物は従来どおり主の作業木の `runs/` に置く。元の実験の再現の出力の基点は `runs/reproductions/<実験>/v<版>/`（PR 8a の仮置き。自動の削除の対象で、`runs/runner/` の外に置く）。同じ版を走らせ直すときは、実行の包みが書いたファイルを版のディレクトリの `runner_attempts/<試みの番号>/` に移す（D25 §4.7）。作業役の読む束 `runs/runner/bundles/` と作業役の定義 `.claude/agents/` の 3 役は PR 8b で足す。

**版のディレクトリの正本が研究の置き場（S3）になる場合**（v2.20。[D37](D37_cloud_execution_aws.md) の決定 21・24、§5.3、仮置き 51〜54・62）: AWS のカード（D37 §5.7 のカードの実行の場所が `aws`）の版のディレクトリ `runs/experiments/<実験の名前>/v<版>/` の正本は、研究の置き場（AWS 東京リージョンの S3）の同じ名前の下に置く（上の木の名前と中身は変えない）。Mac のカードは、いまどおり主の作業木の `runs/` が正本（仮置き 54）。S3 を読み書きする部品（置き場の口・反映の規則・作業用の写し）は実行器の道具 `tools/ops/research_runner/`（パッケージ外）に置き、`src/odyssey_fx` の版のディレクトリの読み書き（`ExperimentStore`・`ResultRepository` の手元のファイルの実装）は変えない。評価のコマンドは、S3 から取ってきた使い捨ての作業用の写し（リポジトリの外）を手元のパスとして読み書きし、実行器か計算機の係が、足した・変えたファイルだけを書き手の規則（同時に 1 者。控えと反映の計画。食い違えば `VERSION_DIR_CONFLICT`）で正本に戻す。実行器の外の置き場の控え（反映の計画・束縛の記録の写しの控え）は `runs/runner/state/cloud/` に置く（git 管理外。カードの状態のファイルとは別。仮置き 62）。新しいポートは作っていない（第4節は変えない）。パッケージ間の依存規則と import-linter の契約の変更なし。研究の置き場の名前とカードの場所の固定は D37 の実装 PR 6 で足す。

**最終検証の申請の置き場**（v2.14。D09 v0.5 §9.10.5、§16.4 の 6。仮置き R2-5 の決定）: 最終検証のコマンド（`odyssey-fx experiment final-validate`）は、探索の実験の版のディレクトリの `final/<execution>/` に、申請 1 件（候補の実行番号ごと）のロック・控え・最終検証の記録・レポート・やり直しの記録を置く。どれも git 管理外で、数値は版管理に入れない。`final/` は同じ版の再実行の退避の対象にしない（D09 §11.3）。同じ版の `experiment run` は、ロックがある、または控えがあり記録も台帳の行も無い実行があれば拒否する（D07 §19.4 の v2.16）。読み書きは `app`（`app.final_validation_records`）が行う。中身の正本は D09 §9.10.5。

### 10.4 `research/`（v2.9。v2.10 で改めた）

```text
research/
├── trial_ledger.jsonl              # git 管理。探索の実験の全実行の開始と結末を追記専用で残す試行台帳（D09 §10.10）
├── trial_ledger.lock               # git 管理外。台帳の追記の1回ごとに作って消すロック（v2.10。D09 v0.3 §10.12.1）
├── quality_access_log.jsonl        # 【決定】git 管理。2024 年以降の区分の品質確認の閲覧の記録（追記専用。v2.11。ADR-0035 の第4項）
├── quality_access_log.lock         # 【決定】git 管理外。品質確認の記録の追記の1回ごとに作って消すロック（v2.11）
├── adoption_reviews.jsonl          # git 管理。採用審査の審査台帳（1 審査 1 行。成績の数値を持たない。追記専用。v2.13。D16 §10.1・§10.2）
├── adoption_reviews.lock           # git 管理外。審査台帳の追記の1回ごとに作って消すロック（v2.13。D16 §10.2）
├── declarations/                   # git 管理。研究の外の相場の申告ファイル <実験の識別子>_<実行番号>.yaml（v2.13。D16 §8.1・§10.1）。最終検証の申請で渡す申告のファイルも置く（v2.14。D09 §9.10.10 の 6）
├── final_validations.jsonl         # git 管理。最終検証の台帳（1 申請の終わりに 1 行。指標の値を持たない。追記専用。v2.14。D09 §9.10.5）
├── final_validations.lock          # git 管理外。最終検証の台帳の追記の1回ごとに作って消すロック（v2.14。D09 §9.10.5）
├── hypotheses/                     # git 管理。仮説カード（研究仮説 1 件の YAML）の置き場（v2.15。D25 §3.3）
│   ├── queue/<カード>.yaml         #   待ち行列。人間の口は定型でない PR、AI の口は実行器の定型 PR で入る
│   ├── taken/<カード>.yaml         #   一巡の途中（事前登録の定型 PR の merge で凍結。中身を変えない）
│   └── done/<カード>.yaml          #   一巡が終わった。終わり方の短い追記 <カード>.outcome.yaml を並べる
└── loops/<カード>/                 # git 管理。一巡の数値なしの記録（v2.15。D25 §2.3）: 事前登録の注記 prereg_v<版>.yaml、
                                    # 変更の提案 change_v<版>.yaml、実行記録 run_v<版>.yaml、一巡の報告 report.yaml
```

**仮説カードと一巡の記録**（v2.15。順 11 の PR 7。[D25](D25_research_runner_and_queue.md) §2.3・§3・§9）: `research/hypotheses/` は仮説カードの置き場で、`queue/`（待ち）・`taken/`（一巡の途中）・`done/`（一巡が終わった）の 3 つに分ける。カードを置くのは人間（定型でない PR）と実行器（発想役のカードを定型 PR で）、移動は実行器の定型 PR だけで、移動ではカードのバイト列を変えない（凍結。カードの SHA-256 を事前登録の注記に残し、CI がカードから事前登録を作り直してバイト単位で一致を確かめる。決定 172）。`research/loops/<カード>/` は一巡の数値なしの記録で、成績の数値・判定の値を持たない（数値の記録は `runs/` の下で git 管理外）。カードから事前登録を作る・検査する道具は `tools/ops/hypothesis_cards/`（パッケージ外。`src/odyssey_fx` からは import しない）で、生成した事前登録は既存と同じ `configs/strategies/`・`configs/experiments/` に置く（D25 の仮置き 8）。実行器の状態・読む束・動きの記録・削除の一覧の置き場 `runs/runner/`（git 管理外）と、作業役の定義 `.claude/agents/` の発想役・分析役・確かめ役は、実行器の実装 PR（D25 §8 の PR 8a・8b）で足す。

**品質確認の閲覧の記録**【決定】（v2.11。ADR-0035 の第4項の 5）: 2024 年以降の区分（原ファイルを含む）の品質確認の閲覧を 1 行 1 JSON で追記する。消費の記録（snapshot の `access_log.jsonl`）とは別で、`HoldoutState` の導出に使わない。原ファイルの閲覧は snapshot に属さないので、リポジトリの根の 1 本に置く。既存の行を書き換えない・消さない・並べ替えない。追記した行を読み直して一致したことをもって記録の成功とし、その後にだけ読み取りを始める。コミットと push は人間が行う（試行台帳と同じ）。追記は 1 回ごとに作って消すロック `research/quality_access_log.lock`（版管理しない。`.gitignore` への追加は関所の品質確認の許可を実装する PR（D15 §2.2 の S3）か別の実装 PR。記録を追記する前に入れる）の下で行い、記録を伸ばす作業木は同時に 1 つだけ、合流の衝突では両方の行を残し、足した行を push するまで作業木を消さない。ファイルは追記で作らず（空のファイルを S3 が版管理で置く。無ければ止める）、末尾の断片は試行台帳の W3 と同じに扱う。1 回の閲覧は読み取りの前の開始の行と後の終了の行の 2 行で記録する（ADR-0035 の第4項の 5・6）。追記は第4節の `QualityAccessLog` 経由。試行台帳（戦略選定の記録）とは別のファイルである。

**採用審査の審査台帳と申告ファイル**（v2.13。順 6 の審査レーン R3（PR #116）の仮置き R3-21。[D16](D16_adoption_review_design.md) §8.1・§10）: 審査台帳 `research/adoption_reviews.jsonl` は、採用審査の 1 回の審査を 1 行で残す版管理の台帳で、結果・理由・合否・件数・ハッシュだけを持ち、成績の数値を持たない（数値の記録は `runs/experiments/<実験の名前>/v<版>/review/<審査の乱数>/` の下で git 管理外。D16 §10.1 の 2 層、要決定 R1-1 (a)）。書き込みの規約は試行台帳と同じで（追記だけ、書き換え・削除・並べ替えをしない、行のダイジェストと直前の行のダイジェストで鎖にする、記録時刻を入れない。D16 §10.2）、ファイルは追記で作らない（空のファイルを R3 が版管理で置いた。無ければ読込が止める）。追記は 1 回ごとに作って消すロック `research/adoption_reviews.lock`（版管理しない。`.gitignore` への追加は R3）の下で行う。コミットと push は人間が行う（試行台帳と同じ）。申告ファイル `research/declarations/<実験の識別子>_<実行番号>.yaml` は、審査の前に司令塔が人間に問うた「研究の外で見た相場を使ったか」の回答の原文を記録する版管理のファイルで、人間がコミットする（要決定 R1-8 (a)）。項目は `schema_version: 1`・`experiment_id`・`execution`・`question`・`answer`・`recorded_by`・`used_outside_viewing`（真偽値）で（仮置き R3-15）、審査の道具は必須の入力として読み、無い・形が違えば判定できない（保留。理由 `DECLARATION_MISSING`）として扱う。審査台帳の読み書きは `app` が `evaluation.adapters` を直接使い、申告ファイルの読込は `app.config` が行う。新しいポートは作っていない（第4節の表は変えない。`experiment ledger` と同じ形。仮置き R3-21）。最終検証の設計 D09 v0.5 の改訂依頼 D09 §16.4 の 6 のうち、本版が足したのは `research/declarations/` の置き場だけである（採用審査の入力としての説明。最終検証の申請で渡す申告のファイル（D09 第9.10.10節の 6）は書いていない）。最終検証の台帳 `research/final_validations.jsonl` とそのロック、第4節・第10.3節の分は本版では扱わない（v2.14 で下の段落・第4節・第10.3節に足した）。

**最終検証の台帳と申告のファイル**（v2.14。D09 v0.5 §9.10.5・§9.10.10 の 6、§16.4 の 6。仮置き R2-5・R2-6 の決定）: 最終検証の台帳 `research/final_validations.jsonl` は、最終検証の申請 1 件の終わり（最終検証済み・消費の後の失敗で閉じた・取り下げ・申告で使用済み）に 1 行を残す版管理の台帳で、判定の値（4 値のコード）・件数・ダイジェスト・識別子だけを持ち、指標の値を持たない。書き込みの規約は試行台帳と同じで（追記だけ・行の鎖・ロック・空のファイルを先に版管理に置く・コミットと push は人間。D09 §10.12.1・§10.12.6）、空のファイルは最終検証の実装 PR（PR #117）が版管理で置いた。追記のロック `research/final_validations.lock` は版管理しない（`.gitignore` に入っている）。申請の状態の正本は snapshot の消費の記録（origin の既定ブランチ）で、台帳の行が無くても消費の行がある候補は消費済みとして扱う（D09 §9.10.5）。最終検証の申請の `--declaration` で渡す申告のファイルも `research/declarations/` の版管理の YAML（`used_outside_viewing`（真偽。必須）・対象の期間・質問の文・回答の原文・記録者。仮置き R2-6）。台帳の読み書きは `app`（`app.final_validation_records`）が行い、新しいポートは作っていない。

**【2026-11-16 注記（申告の撤去の PR 4b）】** 上の段落の、最終検証の申請で `--declaration` として渡す申告のファイルは、人間の決定 150「申告を無くす」（ADR-0045）で無くなった。今は `--declaration` を渡すと引数の誤り（終了コード 2）になり、`research/declarations/` の既存のファイルは記録として残すだけで読まない。詳しくは D09 §9.10.10 の 6 の注記。上の段落の文は記録として残す。

段階5 の設計 D09 v0.2 §10.10（§16.2 の7）による。実験の記録（`runs/experiments/`）は git 管理外で消せるので、同じ検証区間を見た回数を実験をまたいで数えられるよう、台帳は**リポジトリの根の版管理するファイル**に置く。既存の行を書き換えない・消さない・並べ替えない。**台帳は追記で作らない**: 空のファイル `research/trial_ledger.jsonl` を版管理で最初に置き（実装 PR が置く）、無ければ読込が止める（v2.10。v2.9 の「無ければ最初の追記で作る」を改めた）。読み書きは `ExperimentStore`（第4節）経由で、追記の後のコミットと push は人間が行う。追記のロック `research/trial_ledger.lock` は**版管理しない**（`.gitignore` に足す。v2.10）。`.gitignore` への追加は実装 PR（段階5 PR 4）で行う（2026-10-02 の人間の決定）。台帳の行の列は**1本の履歴で伸ばす**（探索の `experiment run` で台帳を伸ばす作業木は同時に1つだけとし、足した行を `main` に取り込んで push してから別の作業木で伸ばす。運用の規則。D09 v0.3 §10.12.5）。追記・読込の規則の細部は **D09 v0.3 §10.12**（v2.10。v2.9 の「D09 の後続版」を改めた）（D09 v0.3 §10.12、2026-10-02 の人間の決定 Q36〜Q39）。

### 10.5 PR #80 の仮置きへの人間の決定（v2.11）

決定の原文は、PR #80 の本文の仮置き一覧の「決定済み」の行と、PR #80 のブランチ `docs/lrd-order4-holdout-access-adrs`（head `e0d6080`）の D11 §7.13 の表から写した（原文の全体は人間の回答を記録した scratchpad `pr80_decisions.md`。問いは PR #80 本文の仮置き一覧で、1〜14 は head `5984910`、15〜18 は head `9e6800f`、19〜21 は head `4821cb3`（2026-10-15））。第4節・第7.1節・第10.1節・第10.2節・第10.4節で「【決定】」と書いた箇所がこれらの決定による。「何を決めたか」は問いの題で、人間の文ではない。決定の原文の「順 4a」は、順 6 では D15 §2.2 の S3（関所の品質確認の許可と閲覧の記録）と読む（PR #107 の仮置き S1-1。2026-10-28 に人間が「このまま」と決定。原文は ADR-0035 の「決定の記録（PR #107 …）」）。

| 仮置き | 何を決めたか | 決定（原文） |
|---|---|---|
| 1 | 順 4 を 2 本に分けるか | 「(a) 2 本に分ける（推奨）」 |
| 2 | 閲覧記録の置き場と「記録に成功」の意味 | 「(a) research/quality_access_log.jsonl 1 本（推奨）」 |
| 6 | 承認された道具・版・設定・期間の承認の形 | 「(a) 許可の定義ファイルを PR の merge で承認（推奨）」 |
| 7 | 関所と受入れ・品質確認の道具の依存関係 | 「(a) app の品質確認専用の入口が関所から許可を受け、許可の値を marketdata に渡す（推奨）」 |
| 8 | 原ファイルが 2024 年以降を含むかの判定 | 「(a) 既定で「含む」と扱い、確認済みでハッシュが一致するものだけ許可なしで読む（推奨）」 |
| 9 | 戦略の成績を計算しない経路の保証 | 「(a) 既存の依存規則と順 4a のテストで守る（推奨）」 |
| 17 | 確認済みハッシュの置き場と不一致時の扱い | 「(a) configs/datasources/ の一覧に人間が merge で足す。不一致は読まずにエラーで止まる（推奨）」 |
| 20 | 後からの違反判定時の消費の記録の書き手 | 「(a) 順 4a で人間だけが使う管理コマンドを足す（推奨）」 |

仮置き 1 の決定は、PR #80 で D11 §9 の順 4 を、閲覧と許可の分（PR #80。本版）と残り（区間台帳・価格を含む記録の版管理・生成経路。順 4'）に分けたもの。順 4' は順 6 の範囲の外である（D15 §8.1）。

## 11. ビルド・CI・品質ゲート（確定）

- ビルドバックエンドは hatchling（ADR-0020）。wheel 対象は `[tool.hatch.build.targets.wheel] packages = ["src/odyssey_fx"]` と明示する。
- 品質ツールは ruff、mypy（strict）、pytest、hypothesis、import-linter（ADR-0019）。
- `.github/workflows/ci.yml` で main への push と pull_request のたびに次を実行する（main 以外の枝への push では走らない。PR で走る。2026-12-02 v2.17）。すべて成功しなければ merge 不可。

1. `uv sync --frozen`
2. `uv run ruff check .`、`uv run ruff format --check .`
3. `uv run mypy`（strict）
4. `uv run lint-imports`
5. `uv run pytest`

**【2026-12-27 注記（v2.21。ブランチ `fix/ci-and-build-pins`）】** 上の 1 は、静的検査のジョブでは `uv sync --locked` に変えた（`uv.lock` が `pyproject.toml` と合っていなければ落とす。[D02](D02_common_kernel.md) §9.4）。CI のいまのジョブと並びは [D08](D08_test_strategy.md) §12 の注記にある。組み立ての道具（hatchling と、それが引く部品）は `[build-system] requires` に `==` で固定した（人間の決定 2026-12-27。PR #639 の仮置き 4 = このまま。原文は [D02](D02_common_kernel.md) の付録 A）。

Python は `.python-version`（3.12.13）に固定する。3.13 への更新は依存と golden trace の検証を伴う別変更とする（ADR-0009）。

## 12. 変更手順（確定）

| 変更 | 必要な手続き |
|---|---|
| サブパッケージ内へのモジュール追加 | 該当設計文書の承認。本書の改訂不要 |
| サブパッケージの追加・削除・改名 | 本書第7節の改訂、ADR、該当する layers 契約（exhaustive）の更新 |
| パッケージ間の許可表（第3.2節）の変更 | 本書の改訂と ADR。対応する forbidden 契約を同時に更新 |
| 外部ライブラリの追加 | それを使う設計文書で明記し、第5節と F5 契約を更新 |
| import-linter 契約の緩和 | 本書の改訂と ADR。CI で一時的に無効化しない |

## 13. 段階−1 の実装に対する適合検査項目

段階−1 の PR を本書に照らしてレビューする際の確認項目。

- [ ] `pyproject.toml` の配布名・`requires-python`・`src/` レイアウト・hatchling の wheel 対象が ADR-0005/0009/0020 と一致する
- [ ] `.python-version` が 3.12.13、`uv.lock` が存在し `uv sync --frozen` が通る
- [ ] ランタイム依存がない。dev 依存が第11節のツールに限られる
- [ ] `src/odyssey_fx/` のサブパッケージが第7.2節と一致し、ロジックを含まない
- [ ] `import-linter` 契約が第6節と同一（契約名を含む）で、全 layers 契約が `exhaustive = true`、F1a〜F8 が存在し、`lint-imports` が通る
- [ ] 各 forbidden 契約と L2c の独立性が、違反 import の注入で実際に BROKEN になる（レビュー時に実測）
- [ ] `.gitignore` が `data/raw/`、`data/snapshots/` の実体、`runs/` を除外し、`data/snapshots/*/manifest.json` と `data/snapshots/*/access_log.jsonl` を再包含する（`git check-ignore -v` で確認）
- [ ] `tests/` の構成が第9節と一致し、`tests/architecture/` が `lint-imports` の実行と契約定義の検査を行う
- [ ] CI が第11節の順序で実行される
- [ ] `docs/pr_review_policy.md`、`.claude/skills/pr-review/SKILL.md`、`tools/ops/codex_review_poll.py` が ADR-0017 の構成（旧リポジトリ固有語彙なし、参照先が実在）である
- [ ] 設計文書・データ・CLAUDE.md を変更していない

## 14. 確定した事項と残る未決定

### 14.1 v2 で確定した事項（旧・仮置き）

| 項目 | 確定内容 | ADR |
|---|---|---|
| B-6 設定形式 | 人間編集は YAML（第10.1節の読込条件付き）、機械生成 manifest は JSON | ADR-0018 |
| B-9 品質ツール | ruff、mypy strict、pytest、hypothesis、import-linter | ADR-0019 |
| ビルドバックエンド | hatchling。wheel 対象は `packages = ["src/odyssey_fx"]` | ADR-0020 |
| NumPy | `strategy.catalog` の部品実装内部だけ使用可（第5.1節の条件）。使用許可は確定、具体的に使用する部品は D04/D05 で決定 | ADR-0021 |

### 14.2 残る未決定

| 項目 | 仮置き | 決定時期 |
|---|---|---|
| B-5 表形式ライブラリ | 未定。adapters 限定は確定 | 段階1（D03） |
| B-7 成果物形式 | Parquet ＋ JSON | 段階2（D06/D07） |
| B-8 CLI ライブラリ | argparse | 段階2 |
