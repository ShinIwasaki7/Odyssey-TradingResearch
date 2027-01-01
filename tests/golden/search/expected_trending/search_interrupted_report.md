# 実験レポート: interrupted 版 1

保存済みの成果物だけから作った表示である（記録票・結末記録・探索の記録・評価と run の成果物と、試行台帳・研究ポリシーの版の登録簿。D09 §11.5、D07 §22）。正本はそれらの成果物であり、このファイルは結果のダイジェストに入らない。比率は小数第6位まで、期間は日・時間・分・秒の単位を明示して表示する（保存値は丸めていない）。1 回の実行で標準・候補の両組を評価し、順 1 に組の判定、順 2〜7・9 は組ごとに出す（D09 §11.5 の2026-10-21 改訂。改訂 PR の仮置き 41 (a)）。

## 1. 判定

用途: 機構の確認（共通基準の判定ではない。最終検証に進めない）

- 組の判定: 未確定（途中で止まった）
- 研究ポリシー: `research_policy` 版 3（機構確認用）
- この判定は仕組みの動作を確かめたもので、共通基準の判定ではなく、実運用で利益が出ることも示さない。
- 全体の結果は fold ごとに選び直す手続きの結果で、最後に選んだ試行を 4.8 年運用した結果ではない。
- 方針上の最低件数は「この件数より少ない結果は研究候補として扱わない」という研究の方針の条件であり、統計的な十分性の保証ではない。
- 最終検証に進める条件（実験の状態 COMPLETED・判定 MEETS_STANDARD・現行の版。D09 §9.3）: 満たさない（結末記録が無い＝途中で止まった）（レポートを作った時点の登録簿での表示であり、最終検証の申請の判断ではない）

### 標準の組（standard）

- 判定: 未確定（途中で止まった）

### 候補の組（candidate）

- 判定: 未確定（途中で止まった）

## 2. 判定の理由

### 標準の組（standard）

未確定（途中で止まった）。

### 候補の組（candidate）

未確定（途中で止まった）。

## 3. fold ごとの成績

- 評価範囲: [2015-01-04T22:00:00Z, 2015-01-16T22:00:00Z)（fold 2 個。分割は両組で共通）
- 端数の fold: なし（範囲が検証区間の長さで割り切れる）
- 全期間の使用の確認（D13 §2.4 の U1: 選定区間・空白・検証区間の和集合が評価範囲に等しい／U2: 検証区間の和が最初の選定区間の後ろの全体に等しく重ならない）: 一致

### 標準の組（standard）

結末記録が無い＝途中で止まった実行である（D07 §19.4）。記録票・開始記録・試行記録・選定記録から各 fold と各単位の状態を導いて表示する（D09 §10.4・§6.6）。fold の判定は出さない。

#### 各 fold の状態

| fold | 選定区間 | 検証区間 | 状態 | 選んだ試行（割当） | 最低条件の結果 | 検証区間の取引件数（TRADE_COUNT の写し） | 注記 |
|---|---|---|---|---|---|---|---|
| 0 | [2015-01-04T22:00:00Z, 2015-01-08T22:00:00Z) | [2015-01-08T22:00:00Z, 2015-01-12T22:00:00Z) | 検証済み | 試行 0（m15_ema.period=10） | MAX_DRAWDOWN_MTM_RATE LE 0.2: 0.01751 → `MET` | 1 | 証拠の要件は未確定（頻度区分が決まっていない） |
| 1 | [2015-01-08T22:00:00Z, 2015-01-12T22:00:00Z) | [2015-01-12T22:00:00Z, 2015-01-16T22:00:00Z) | 中断 | 対象外 | 対象外 | 対象外 | なし |

#### 各単位の状態

| 単位 | 割当 | 状態 | 評価の状態 |
|---|---|---|---|
| f0_TRAIN_t0 | m15_ema.period=10 | 試行済み（`COMPLETED`） | `COMPLETED` |
| f0_TRAIN_t1 | m15_ema.period=20 | 試行済み（`COMPLETED`） | `COMPLETED` |
| f0_VALIDATION_t0 | m15_ema.period=10 | 試行済み（`COMPLETED`） | `COMPLETED` |
| f1_TRAIN_t0 | m15_ema.period=10 | 中断（`ABORTED`） | `ABORTED` |
| f1_TRAIN_t1 | m15_ema.period=20 | 未試行（`NOT_STARTED`） | なし |

### 候補の組（candidate）

結末記録が無い＝途中で止まった実行である（D07 §19.4）。記録票・開始記録・試行記録・選定記録から各 fold と各単位の状態を導いて表示する（D09 §10.4・§6.6）。fold の判定は出さない。

#### 各 fold の状態

| fold | 選定区間 | 検証区間 | 状態 | 選んだ試行（割当） | 最低条件の結果 | 検証区間の取引件数（TRADE_COUNT の写し） | 注記 |
|---|---|---|---|---|---|---|---|
| 0 | [2015-01-04T22:00:00Z, 2015-01-08T22:00:00Z) | [2015-01-08T22:00:00Z, 2015-01-12T22:00:00Z) | 未着手 | 対象外 | 対象外 | 対象外 | なし |
| 1 | [2015-01-08T22:00:00Z, 2015-01-12T22:00:00Z) | [2015-01-12T22:00:00Z, 2015-01-16T22:00:00Z) | 未着手 | 対象外 | 対象外 | 対象外 | なし |

#### 各単位の状態

| 単位 | 割当 | 状態 | 評価の状態 |
|---|---|---|---|
| f0_TRAIN_t0 | m15_ema.period=10 | 未試行（`NOT_STARTED`） | なし |
| f0_TRAIN_t1 | m15_ema.period=20 | 未試行（`NOT_STARTED`） | なし |
| f1_TRAIN_t0 | m15_ema.period=10 | 未試行（`NOT_STARTED`） | なし |
| f1_TRAIN_t1 | m15_ema.period=20 | 未試行（`NOT_STARTED`） | なし |

## 4. 指標の計算可否

### 標準の組（standard）

- fold 1: 検証区間の単位が終わっていない（未確定（途中で止まった））
値なしの指標は無い（判定に使う指標と順3 の表の指標）。

### 候補の組（candidate）

- fold 0: 検証区間の単位が終わっていない（未確定（途中で止まった））
- fold 1: 検証区間の単位が終わっていない（未確定（途中で止まった））
値なしの指標は無い（判定に使う指標と順3 の表の指標）。

## 5. fold 全体の水準

### 標準の組（standard）

未確定（途中で止まった）。

### 候補の組（candidate）

未確定（途中で止まった）。

## 6. 証拠の十分さ

### 標準の組（standard）

未確定（途中で止まった）（頻度区分が決まっていない）。

### 候補の組（candidate）

未確定（途中で止まった）（頻度区分が決まっていない）。

## 7. 比較の前提

### 標準の組（standard）

台帳のこの実行の開始の行の、この組の比較の前提（D09 §12 の伝播。項目名と順序は固定。2026-10-21 改訂で組ごとの写像）:

| 項目 | 値 |
|---|---|
| research_policy_ref | research:research_policy v3（e0803a0ab614daf98172fea65f618b785722597351f01af5e02674bb74649d3b） |
| metric_set_version | 2 |
| snapshot_ref | 08c71b6ef1dd68fbb1e639ea3f0cbd36bb4031a3e4a0c28ce237f363229f2390 |
| strategy_ref | strategy_b v1（faad0dc3f1c15bc6f7792576139fbeaf849d16ca03e066217e57644bb470c6a4） |
| execution_series | USDJPY/15m/bid |
| seed | 0 |
| account | ACC1・JPY・1000000 JPY |
| risk_policy_ref | risk:risk_v1 v1（ac4085da7a902b34891dd098a5747284e3518c8ea24d2e332aea19c26adb9247） |
| execution_policy_ref | execution:execution_v1 v1（ce3d63e800f5ef82328ab2f0688af603bf77943b5287386aa4096afaa134ff82） |
| cost_model_ref | cost:cost_v1 v1（597fe0852e84c42fe27d09dcbf14a6327bfb4a74c05153c4281081f2c49ec005） |
| conversion_policy_ref | conversion:conversion_v1 v1（9c70472a32c95a3c87b93cff0761aa3a3d2eb4602b57bf8c671daba0761936ad） |
| delay_scenario_ref | delay:delay_v1 v1（cf1d2d3874c8e7476c72aca991475c9a7e721961deb6cca4c37359f9ee83176a） |
| symbol_spec_ref | USDJPY v1（d4efa889123e6d67a7fd1e7dbc93eb22d558dcf50fa55178a0f237dc921cd511） |
| calendar_ref | fx_ny17@v1 |
| timeframe_def_refs | 15m v1、1d_ny17 v1、1h v1、4h_ny17 v1 |
| code_digest | 5694d08a2e53ffcae0c3103e5ad6f6076abd960eb1f8a56577040bc1028f702b |
| lock_digest | 0c030586945fe504b604ecc2e875c38ede400cd5cd73da9730302162e6b02c6f |
| env_digest | b77349bf1fa9b26d45d545d7d64dad96737e9cfbb3cbb5f5d10fb77b0fcc44ad |
| variant | Variant.STANDARD |
| time_rule_table_ref | None |
| run_end | RunEndMode.MARK_TO_MARKET |
| conversion_snapshot_ref | なし（使っていない） |
| swap_table_ref | なし（使っていない） |
| spread_table_ref | なし（使っていない） |

### 候補の組（candidate）

台帳のこの実行の開始の行の、この組の比較の前提（D09 §12 の伝播。項目名と順序は固定。2026-10-21 改訂で組ごとの写像）:

| 項目 | 値 |
|---|---|
| research_policy_ref | research:research_policy v3（e0803a0ab614daf98172fea65f618b785722597351f01af5e02674bb74649d3b） |
| metric_set_version | 2 |
| snapshot_ref | a41e2db0d85985c6373510e5a46c1138def419dabb67b7e8a393f6dc05d2622c |
| strategy_ref | strategy_b v1（faad0dc3f1c15bc6f7792576139fbeaf849d16ca03e066217e57644bb470c6a4） |
| execution_series | USDJPY/15m/bid |
| seed | 0 |
| account | ACC1・JPY・1000000 JPY |
| risk_policy_ref | risk:risk_v1 v1（ac4085da7a902b34891dd098a5747284e3518c8ea24d2e332aea19c26adb9247） |
| execution_policy_ref | execution:execution_v1 v1（ce3d63e800f5ef82328ab2f0688af603bf77943b5287386aa4096afaa134ff82） |
| cost_model_ref | cost:cost_v1 v1（597fe0852e84c42fe27d09dcbf14a6327bfb4a74c05153c4281081f2c49ec005） |
| conversion_policy_ref | conversion:conversion_v1 v1（9c70472a32c95a3c87b93cff0761aa3a3d2eb4602b57bf8c671daba0761936ad） |
| delay_scenario_ref | delay:delay_v1 v1（cf1d2d3874c8e7476c72aca991475c9a7e721961deb6cca4c37359f9ee83176a） |
| symbol_spec_ref | USDJPY v1（d4efa889123e6d67a7fd1e7dbc93eb22d558dcf50fa55178a0f237dc921cd511） |
| calendar_ref | fx_ny17@v1 |
| timeframe_def_refs | 15m v1、1d_ny17 v1、1h v1、4h_ny17 v1 |
| code_digest | 5694d08a2e53ffcae0c3103e5ad6f6076abd960eb1f8a56577040bc1028f702b |
| lock_digest | 0c030586945fe504b604ecc2e875c38ede400cd5cd73da9730302162e6b02c6f |
| env_digest | b77349bf1fa9b26d45d545d7d64dad96737e9cfbb3cbb5f5d10fb77b0fcc44ad |
| variant | Variant.CANDIDATE |
| time_rule_table_ref | None |
| run_end | RunEndMode.MARK_TO_MARKET |
| conversion_snapshot_ref | なし（使っていない） |
| swap_table_ref | なし（使っていない） |
| spread_table_ref | なし（使っていない） |

## 8. 試行台帳

- 実行番号: 1
- 探索計画のダイジェスト（search_plan_digest）: `60af7b5cf9f78890aec65d76e8667dc79ad4c4c7c66b7b599c0ae2f17925acf8`
- この番号の結末の行: なし（結末の行なし）
- (a) この実行より前に同じ検証区間を見た実行: 0 件、試行の累計 0（用途によらず数える。D09 §10.10）
- (b) 同じ戦略（`strategy_b`）の先行の実行:
  なし。

数えるのはこの実行の開始の行より前の完全な行だけである（D09 §10.10）。

## 9. 診断（判定に使わない）

### 標準の組（standard）

判定には使わない表示である（D09 §8・§7.10）。

頑健性の表（fold 間のばらつき・近傍）: 未確定（途中で止まった）。頑健性の表は出さない。

#### 試行の状態の件数（単位で数える）

| 状態 | 件数 |
|---|---|
| 未試行（`NOT_STARTED`） | 1 |
| 試行済み（`COMPLETED`） | 3 |
| 失敗（`FAILED`） | 0 |
| 中断（`ABORTED`） | 1 |

#### fold ごとの選定

| fold | 選んだ試行 | 選定の指標（NET_RETURN_RATE）の値 | 候補の区分の件数 |
|---|---|---|---|
| 0 | 0 | 0.000987 | CANDIDATE 2 件 |
| 1 | 選定記録なし | なし | なし |

fold の独立な run という方式の注記: 各 fold の選定区間と検証区間は、それぞれ独立な run として実行した。run の中で積み上がる状態（取引機会・Trigger の記憶・評価要求）は各 run の開始時に空であり、採点区間の最初のしばらくは、区間の外から続く連続した run と違う判断をしうる（D09 §6.5・§6.4）。

#### 取引の診断（判定に使わない）

取引の診断は、負けた原因を切り分けて次の仮説を作る材料で、判定には使わない。表と決まりの値（件数の下限など）は結果を見る前に決めたもので、結果を見て変えない（D44 §5.1）。

この版には取引の診断が無い（実行が途中で止まった。結末記録の無い成果物は表示しない。D44 §6.2）

#### 段の比較（判定に使わない）

段の比較なし（実行が途中で止まった）

#### 基準との比べ（判定に使わない）

同じ通貨・同じ期間（fold）・同じ費用とリスク量で実行した単純なブレイクアウトの戦略（基準）と、この版を同じ組どうしで並べた表で、判定には使わない（D45 §5.6、決定 D45-8）。基準との差は「この版 − 基準」。

この版には基準との比べが無い（実行が途中で止まった。結末記録の無い成果物は表示しない）

### 候補の組（candidate）

判定には使わない表示である（D09 §8・§7.10）。

頑健性の表（fold 間のばらつき・近傍）: 未確定（途中で止まった）。頑健性の表は出さない。

#### 試行の状態の件数（単位で数える）

| 状態 | 件数 |
|---|---|
| 未試行（`NOT_STARTED`） | 4 |
| 試行済み（`COMPLETED`） | 0 |
| 失敗（`FAILED`） | 0 |
| 中断（`ABORTED`） | 0 |

#### fold ごとの選定

| fold | 選んだ試行 | 選定の指標（NET_RETURN_RATE）の値 | 候補の区分の件数 |
|---|---|---|---|
| 0 | 選定記録なし | なし | なし |
| 1 | 選定記録なし | なし | なし |

fold の独立な run という方式の注記: 各 fold の選定区間と検証区間は、それぞれ独立な run として実行した。run の中で積み上がる状態（取引機会・Trigger の記憶・評価要求）は各 run の開始時に空であり、採点区間の最初のしばらくは、区間の外から続く連続した run と違う判断をしうる（D09 §6.5・§6.4）。

#### 取引の診断（判定に使わない）

取引の診断は、負けた原因を切り分けて次の仮説を作る材料で、判定には使わない。表と決まりの値（件数の下限など）は結果を見る前に決めたもので、結果を見て変えない（D44 §5.1）。

この版には取引の診断が無い（実行が途中で止まった。結末記録の無い成果物は表示しない。D44 §6.2）

#### 段の比較（判定に使わない）

段の比較なし（実行が途中で止まった）

#### 基準との比べ（判定に使わない）

同じ通貨・同じ期間（fold）・同じ費用とリスク量で実行した単純なブレイクアウトの戦略（基準）と、この版を同じ組どうしで並べた表で、判定には使わない（D45 §5.6、決定 D45-8）。基準との差は「この版 − 基準」。

この版には基準との比べが無い（実行が途中で止まった。結末記録の無い成果物は表示しない）
