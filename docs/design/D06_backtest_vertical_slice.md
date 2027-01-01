# D06: バックテスト基盤の最小縦断設計（`odyssey_fx.backtest`: engine / domain.orders / admission / execution / portfolio / trace）

作成日: 2026-09-21
状態: **承認（2026-09-21、PR #16）**。**v1.16 案（2026-10-17。配布 tick 記録を再現するモデルの規則 0〜2（D12-75〜D12-77）と、2026-10-17 の人間の指示で追加承認された方針（D12-80〜D12-89。原文は D12 §0.1.26）を反映する設計 PR `docs/tick-record-model-design`。人間の承認待ち）: 第18節を新設した。MT5 経路の解像度階層 `[15m, 1m]` と「下位足の不足」を取得不足だけとする読み方、無記録の分では判定しないこと、再開の分の処理の順序（期限切れ → 既存の建玉のギャップ → 待っていた成行 → 新規の建玉の初期化と gap → 約定ずれ → 高値・安値）、執行足の途中の再開、再開の分の bid・ask・スプレッド・スリッページと既存規則の関係、準備のやり直しの間の建玉と注文、能力検査（取得不足だけで実行不可、時刻の規則の表の承認済みのハッシュ、被覆の報告）、判断履歴の表20 の列と表21・表22、run の状態×出来事表に足す行、要決定 1 件（D12-95。第 20 回で (a) に決定。D12 §0.1.27）。HistData の経路の規則（第1〜17節）は変えていない。第1.2節に行 8 を足し、第5.3節・第7.1節・第7.4節・第7.5節・第10.5節・第10.6節に MT5 経路への注記を足した**。**v1.12（2026-09-25、成果物の書き込みを「存在すれば失敗」に統一する根本対処 R4 の PR）: 必須表に残っていた最後の空欄（保存先 `runs/<run_id>/` が既にあるときの扱い、R1-D06-2）を、R4 の規則で埋めた**。(1) 既定は**存在すれば、run を始めずに何も書かずに失敗する**（空のディレクトリも、前の実行が途中で残したディレクトリも同じ。失敗は `ArtifactAlreadyExists`）。(2) 検査は run の識別子が決まった時点（実行前）と、書き出しの直前（書き出し先を新しく作ること自体で確かめる）の2回行う。(3) 置換は明示の指示 `odyssey-fx run --replace` でだけ行い、評価の成果物（`eval/`）を畳む（ADR-0006。段階2 からの実装どおり）。**旧 manifest は置換の世代ごとに別名 `manifest.replaced.<NNN>.json`（001 から欠番なく）で残し、既存の世代は上書きしない**（2026-09-25 の人間の決定。段階2 の実装は `manifest.replaced.json` 1つを置換のたびに上書きしており、R4 と ADR-0006 の「旧 manifest を記録に残す」に反していたため改めた）。(4) 書き込み前検査の置き場（層の規則により `evaluation.adapters.fs_store` と `marketdata.adapters.parquet_store` の2か所に同じ規則で置く）、失敗の型、run の検査を2回行うこと、書き出し先の名前と識別子の一致を snapshot だけで検査することは、PR #46 の仮置きを人間が承認した（2026-09-25）。第9.1節・第9.3節・第10.6節を改めた。**成果物の根 `runs/` そのものは利用者が指す置き場の一部で、シンボリックリンクでもよい（検査は根の下だけ）**（2026-09-28 の人間の決定。第9.1節）。**実行の意味論・判断履歴・識別子は変えていない**。v1.11（2026-09-25、必須表の空欄を埋める文書 PR）: 必須表の空欄のうち本書の2件と、戦略ランタイム（D05 v2.10）・市場データ（D03 v1.11）の決定が本書の判断履歴に及ぶ3件に、**人間が決定した（2026-09-25、すべて推奨案）**ので、【確定】として書いた。(1) 公開バッチの識別子 `batch_id` は**判断履歴に記録しない**。注文イベントの識別子 `event_id` に欠番が出ることを明記した（R1-D06-1。第4.3節・第9.5節・第10.2節。いまの実装どおり）。(2) `BacktestResult` は **`runs/<run_id>/result.json`（JSON）** に保存する（R1-D06-3。第9.1節・第9.4節・第9.5節。いまの実装どおり）。(3) 判断履歴に**表20「公開記録」**を足し、**表3 の生成の行に確認の開始足と期限の列**、**表16 の「待機に入った」行に固定した足の列**を足す。表19 に生成時点の行が並ぶことも書いた（第9.2節・第9.4節・第9.5節。D03 の R1-D03-3、D05 の R1-D05-3・5・6。**実装は後続の実装 PR**）。保存先 `runs/<run_id>/` が既にあるときの扱い（R1-D06-2）は、成果物の書き込み統一（R4）の PR で決めるので、本版でも要決定のまま残した。v1.10（2026-09-25、PR #40）: 設計文書の必須表（R1（PR #26 承認）。全体計画書 §8.5）を加えた。状態×出来事表を4つ（第5.1.1節 注文、第8.1.1節 予約、第8.3.1節 建玉と保護水準、第10.6節 run）、値の伝播表を1つ（第9.5節）足し、第1.2節に置き場所の一覧を置いた。表は既存の本文の規則を並べ替えたもので、本文から埋められなかったマス3件（公開バッチの識別子の記録先 R1-D06-1、保存先 `runs/<run_id>/` が既にあるときの扱い R1-D06-2、`BacktestResult` を保存するファイル R1-D06-3）は「要決定」と書いた。**本文の規則は変えていない**。v1.9（2026-09-25、段階3 の文書整合 PR）: 第6.4節の手順3 の表と第17節の #13 が「段階3 で再判断する」としていた**参照価格の鮮度の上限**について、段階3 完了の点検を受けた人間の決定（2026-09-25）を記録した。**段階3 では上限を変えない**（検証戦略 B で必要にならなかった。2026-09-25 の人間の決定、v1.9）。次の再判断は、段階4 以降で必要が出たときに行う。上限を置かない規則そのものは変えていない。v1.8（2026-09-25、段階3 完了の文書 PR）: 段階3 実装 PR 5/5（エンジン＋受入、PR #35）が置いた**仮置き8件を人間が承認した（2026-09-25）**ので、該当する節へ【確定】として書き足した（第3節の型表・第8.3節・第9.2節の表12: 丸めた後の損切り水準の記録先＝1、第8.3節の損切り水準の更新の表: 「不利」の境界＝2・次の執行足の求め方＝3・次の執行足が予定に無いとき＝4・根拠記録＝5、第4.4節: 処理点の振り直しの順＝6、第3節の型表・第9.2節の表17: 行の形＝7。8 の受入テストの経路はテスト戦略 D08 v1.7 §2.2 が受け取る）。あわせて、記述の追随を2件行った（新しい規則ではない）: 第1.2節の「受け取るもの」の表の `ManagementAction` を、D04 §11.2（v1.9）が段階3 で足した `UPDATE_STOP` を含む3種別に揃えた。第1.2節の行6 の段階3 の表の件数を、第9.2節と同じ4件に正した。**新しい規則は置いていない**（8件は実装が既に採っていた解釈であり、段階2 の実行結果も検証戦略 A の固定出力も変わらない）。v1.7（2026-09-24、段階3 実装 PR 4/5）: 戦略ランタイムの待機の出来事の種類に `OPPORTUNITY_ENDED`（受け取った取引機会が待機のあいだに終わったので閉じた）が足されたこと（2026-09-24 の人間の決定。D05 v2.5 §3・§6.8 の手順2）を、判断履歴の表16（`WAIT_EVENTS`）の語彙として第9.2節に追記した。表の列と主キーは変えない（種類の列の値が1つ増えるだけである）。**段階2 の挙動は変えていない**（段階2 の run は待機の出来事を1件も出さない）。v1.6（2026-09-23、PR #24）: 検証戦略 B の紙上トレース [T02](../traces/T02_paper_trace_strategy_b.md) が立てた要決定に人間の決定が出たので、段階3 の範囲で反映した（**段階2 の挙動は変えていない**）。あわせて独立レビューの指摘を反映した: run 末尾の呼び出しでも段階3 の3列を判断履歴へ渡すこと（第4.2節の手順11・第10.1節・第10.2節。空であることを検査する列も正した）、第1回の `step` が返した全数量決済を受付（rank 10）へ渡すこと（第4.2節の手順6・7）である。(1) **足の確定で生まれた損切り水準の更新（トレーリング）を、受付（rank 10）の直前に建玉へ適用する**（Q25 決定、選択肢1。第4.2節の手順6・第8.3節）。同じ手順で、**第1回の `step` が返した全数量決済を受付（rank 10）へ渡す**ことも明記した（第6.2節の表が既に定めていた経路であり、手順の側に書き落としていた）。従来の「適用フェーズは約定後の評価（`POST_FILL_EVALUATION`）」では、受付通知も約定通知も無い判断時点で第2回の `step` を呼ばないため、足の確定で出た更新を適用する場所が無かった。**新しいフェーズは足さず**、処理点のフェーズを受付（`ADMISSION`）にする。更新を受付より前に効かせるので、同じ判断時点の新しい注文のリスク審査が更新後の水準を見る。(2) **取引機会の有効性の再検査が失敗した（`MISSING_FAILED`）場合も、評価の失敗と同じ経路で run を止める**（独立レビューの指摘。第4.2節）。再検査は評価の外側で走るため評価記録が作られず、従来の停止条件（評価記録の `Failed`）では止まらないまま注文が受け付けられる経路が残っていた。(3) **確認試行（表18）を、戦略ランタイムの戻り値に足した列（`RuntimeStepResult.confirmation_attempts`）から主キー `(opportunity_id, bar_key)` で置き換えて書く**（Q26 決定、選択肢1。第4.2節の手順5・9・第9.2節）。従来は確認試行がランタイムの内部状態にしか無く、エンジンが表18 を書く経路が存在しなかった。v1.5（2026-09-22、PR #22）: 戦略ランタイム設計（D05 v2.0）の要決定 Q10〜Q18 に対する人間の決定を受け、**D05 §12.1 が挙げた本書への改訂依頼5件をすべて反映した**（段階3 の範囲。段階2 の確定は変えていない）。(1) 第4.1節の rank 4「取引機会のライフサイクル検査」の内容に、**待機中の評価要求の期限と追い越しの検査**を足した（新しいフェーズは足さない）。(2) 第4.4節の「戦略ランタイムが返した記録の処理点はエンジンの時計で番号を振り直す」の対象に、**待機の出来事**（`WaitEvent.at`）と**有効性の再検査**（`ValidityRecheck.at`）を足した。(3) 第8.3節に**損切り水準の更新（トレーリング、`UpdateStop`）の適用意味論**を足した。(4) 第9.2節の判断履歴の表に**段階3 の4表**（待機の出来事・遡った入力・確認試行・取引機会の有効性の再検査）を足した。上流の出力の履歴読み取りについては、D05 §6.12 の決定により**新しい表を足さない**。(5) 第10.1節の末尾処理に、**run 末尾に残った待機要求の終端**を足した。v1.4（2026-09-22、PR #19）: 独立レビュー（Codex）7巡目の保留1件を人間が決定した。(1) **週末持ち越し禁止の判定は週末だけに効かせる**。カレンダーに「休場を適用する前の週の開場区間を返す操作」を足し、受付側はそれで週末境界だけを判定する（第5.3節。同じ PR で D03 §3.4 を改訂）。祝日・短縮セッションをまたぐ候補は有効時間の問題（`NO_CANDIDATE`）として扱う。(2) 判断履歴の数値表記は末尾ゼロを落とす現在の規則のままとし、紙上トレース T01 の `149.500` は値としての等価を示す書き方であって保存文字列は `149.5` であることを第9.1節に明記した。v1.3（2026-09-22、PR #19）: 段階2 のバックテスト基盤の実装で残った11件の仮置きを人間がすべて決定し、本文へ反映した（**未決の項目は残っていない**）。主なものは、(1) 保護水準の更新を決済要求との衝突で捨てた理由に新しい理由コード `SUPERSEDED_BY_EXIT` を置く（第8.3節。同じ PR で上位設計書 §4.7.14 と D02 §8.1 を改訂）、(2) 判断履歴の数値列を人が読める固定小数表記にし、同じ値が常に同じ文字列になる4つの規則を定めた（第9.1節）、(3) 候補の始値を実在する足ではなく**足のスケジュール**から決めるため、執行系列のポートに4つ目の操作を足した（第5.3節。同じ PR で D03 §6.3 を改訂）、(4) 公開が1件も無い判断時点では戦略ランタイムを呼ばない（第4.2節）、(5) 予約と建玉の表は run の終わりに最終状態を1行ずつ書く（第9.2節）、(6) 「診断として残す」の残す先は run manifest の警告群とする（第9.3節）、(7) 層規則に合わせた型の置き場所5件を第3節に確定した。v1.2（2026-09-21、PR #17）: D07 §15 の改訂依頼1〜3 に対する人間の決定（Q12〜Q14、いずれも選択肢1）を反映した。(1) 約定1件ごとの費用を区分別の金額列として読めるようにした（第9.2節の表9、Q12）。(2) run 中の台帳 snapshot の含み損益を、直前に完了した執行足の終値で評価すると定めた（第8.1節、Q13。受付時の参照価格 Q10 と同じ出どころ）。(3) 平坦化の規則の3つの穴（複合表の接頭辞・入れ子レコード・区分タグ付き union）を埋めた（第9.1節、Q14）。あわせて `Reason` の列名の例を一般規則に合わせて `*_code` / `*_detail` に直した（D07 §4.2 が既に使っている列名と一致させるため）。v1.1（2026-09-21、PR #17）: D07 §15 の改訂依頼4 を受け、`BacktestResult` から資産推移の2項目（`balance_series` / `equity_series`）を落とした（第9.4節）。要素の型が定義されておらず、同じ推移が台帳 snapshot の表（表14）と結果 DTO の2経路で読める状態だったためである。**第9.4節が既に定めた「集計前のレコードは `trace_tables` 経由で渡し、`BacktestResult` の中で集計しない」の適用であり、設計の選択は伴わない**（D07 は表14 を直接読むため、段階2の指標・集計・trace はどれも変わらない）。v1.0（2026-09-21）: 第16節の要決定 Q1〜Q11 を人間がすべて決定し（Q7 のみ選択肢2、他の10件は提示時の推奨案である選択肢1）、本文へ反映した。**未決の項目は残っていない**。決定に伴い、**同じ PR で正本を改訂した**: 処理段階の名前に数字を許す規則（D02 §3.3、v1.5）、公開バッチに run 末尾の合図を足す項目（D05 §6.1、v1.1）、保護水準の置き方が不正なときの受付前拒否の理由コード `PROTECTION_INVALID`（上位設計書 §4.7.14 と D02 §8.1、v1.5）、発注の根拠になった出力の識別子を戦略ランタイムの戻り値へ足す改訂（D05 §3・§6.2、v1.2。第6.1節の阻害要因の解消）。あわせて紙上トレース [T01](../traces/T01_paper_trace.md) を書き（置き場所は D01 §7.1 に従い `docs/traces/`）、そこで洗い出した未記述を本書へ反映した（第17節に一覧）。段階2（最小縦断＝戦略定義→注文→約定→単一評価）と紙上トレース T01 に必要な範囲だけを扱う。検証戦略 A（1時間足の高値突破→後続確認なしの成行→初期損切り＋固定リスクリワード比の利確、上位設計書 §7.1）が動くことを必要十分条件とする。ADR-0016 条件2 のうち「D06 の最小縦断範囲」を本書で充足する。全体計画 §6 D-2 が「骨子だけで実装へ進めない」と列挙した5点（注文状態、フェーズ順、原子性、run_end、trace 型）は、最小縦断の範囲でもすべて本書で確定させる。第16節に決定の一覧を置く。

**v1.24 案（2026-12-01、スワップの計上の設計 [D29](D29_swap_accrual_design.md) §12 の改訂依頼のうち実装 PR 3（エンジン）の分。設計と実装を 1 つの PR に入れる。人間の merge で承認）**: スワップ（swap / rollover。日をまたいで建玉を持つと生じる 2 通貨の金利差の受け払い）を計上する run の規則を、D29 の決定（D29-5〜D29-7・D29-12、仮置き 2〜8・10・15・16・19・24・26【決定】）のとおりに本書へ写した。**計上するのは、run の設定が値の版の参照（`RunConfig.swap_table_ref`）を持つ run だけ**で、計上しない run（今までのすべての run）の識別子・判断履歴・結果・フェーズ集合は変わらない（D29 §7.4）。中身は新しい第20節にまとめ、D29 §12 が挙げた節（第4.2節・第4.4節・第7.6節・第8.1節・第8.3.1節・第8.5節・第9.2節・第9.3節・第9.4節・第9.5節・第10.3節・第12節・第18.5節・第18.10節）には第20節への短い注記だけを足した（既決の文は書き換えていない）。**v1.24 案のレビュー対象範囲**は、v1.24 案と印を付けた箇所と第20節、同じ PR の実装と試験だけである。

**v1.23 案（2026-11-05、順 7 の換算レーンの追補 C5（換算の古さとずれの上限の値）。設計と実装を 1 つの PR に入れる。人間の merge で承認）**: 機構確認 M1 の 2 回目（PR #143）で、検証戦略 A の 2 本が日曜の週の始まり（2020-10-25）の時価評価で、新しい測り方（決定 (31)）でも換算の古さの上限 15 分を超えて規則どおり止まったことを受け、人間の決定 (32)「上限を 30 分に延ばす（推奨）」（2026-11-05。原文は第19.19節の追加の決定 7）により、**D17-3b (a)（質問 (3b) の「古さにも上限」）の上限の値だけを 15 分から 30 分に変えた**。根拠は「執行足 1 本分」から「執行足（15 分）2 本分」に改めた。上限を置くこと・超えたときの扱い（受付は受付前の拒否、費用・確定損益・時価評価は run の失敗）・上限ちょうどを許すこと・測り方（決定 (25) (a)・(31) (a)）・検査の順は変えていない。上限の項目は足さず、既存の `max_observation_skew` の値を変える（仮置き C1-6 のまま）ので、2 本の脚のずれ（規則 6）の上限も同じ 30 分になる（仮置き C5-1）。値は実験設定に書くので、円以外の決済通貨の実験設定（EURUSD の 4 本）に版 2 のファイルを足して `PT30M` とし、版 1 と円の実験設定は変えていない（仮置き C5-2・C5-3）。第19.5節に決定 (32) の段落、第19.16節に受入テスト CT-34、第19.17節に (32) の行と仮置き C5-1〜C5-6、第19.18節に D08・D17 の行、第19.19節に原文と根拠の時刻・分数を足した。**v1.23 案のレビュー対象範囲**は、v1.23 案と印を付けた箇所（本段落、第8.5.1節の規則 6・9 の行の末尾、第19節の短い名前の表の古さの行、第19.1節の D17-3b (a) の行と規則 5・6 の行の末尾、第19.5節の規則 9 の行の末尾と「上限の置き場」「事前に件数を数える方法」の箇条の末尾と決定 (32) の段落、第19.16節の件数の文と CT-34 の行、第19.17節の (32) の行と v1.23 案の仮置きの表、第19.18節の v1.23 案の行、第19.19節の追加の決定 7）と、同じ PR の実装（実験設定の版 2 の 4 本、テスト）だけである。

**v1.22 案（2026-11-04、順 7 の換算レーンの追補（規則 9 の古さの測り方の見直し）。文書 PR。実装は C4。人間の merge で承認）**: 機構確認 M1（EURUSD、PR #140）の 4 本の run が、EURUSD にも記録の無い時間の時価評価で換算の古さの上限を超えて止まったことを受け、人間の決定 (31)「取引する通貨ペアにも記録が無い時間は、古さに数えない（推奨）」（2026-11-04。原文は第19.19節）により、第8.5.1節の規則 9 の古さを、**休場の時間に加えて、換算を要する取引の通貨ペア（今の run では執行系列の通貨ペア）の 1 分足に記録の無い分も除いて**測るように改めた（第19.5節）。上限 15 分（`max_observation_skew`）・超えたときの扱い（受付は受付前の拒否、費用・確定損益・時価評価は run の失敗）・閉場の時刻から測る規則（決定 (20) (a)・(25) (a)）・上限を置くこと（D17-3b (a)）は変えていない。新しい測り方の古さは今の測り方の古さを超えないので、結果は「止まる」から「続く」の向きにだけ変わる。恒等換算の run（USDJPY と円のペア）と、取引の通貨ペアがセッションの毎分に記録を持つ run の結果は変わらない。第19.5節に決定 (31) の段落、第19.16節に受入テスト CT-31〜CT-33、第19.17節に (31) の行と仮置き C4-1〜C4-8、第19.18節に D08 の行、第19.19節に原文と調べた件数の要点を足した。2 本の脚のずれ（規則 6。決定 (28) (a)）にも同じ除き方を当てるかは仮置き C4-6（推奨は当てる）で、人間が merge で決める。**v1.22 案のレビュー対象範囲**は、v1.22 案と印を付けた箇所（本段落、第8.5.1節の規則 9 の行の末尾、第19節の短い名前の表の古さの行、第19.1節の規則 5・6 の行の末尾、第19.5節の規則 9 の行の末尾と決定 (31) の段落と「事前に件数を数える方法」の箇条の末尾、第19.6節の休場をまたぐ処理点の箇条の末尾、第19.7節の古さの行、第19.9節の行、第19.14節の古さの行、第19.16節の件数の文と CT-31〜CT-33 の行、第19.17節の (31) の行と v1.22 案の仮置きの表、第19.18節の v1.22 案の行、第19.19節の追加の決定 6）だけである。

**v1.21 案（2026-11-04、順 7 の換算レーンの追補 C3（2 本の脚のずれの測り方）。設計と実装を 1 つの PR に入れる。人間の merge で承認）**: 人間の決定 (28) (a)「ずれも休場を除いて測る（推奨）」（2026-11-04。原文は第19.19節）により、第8.5.1節の規則 6 のずれ（2 本の脚の観測時刻の差）の判定を、規則 9 の古さ（決定 (25) (a)）と同じく**休場の時間を除いて**測るように改めた（第19.5節）。上限 15 分・超えたときの扱い・検査の順（仮置き C1-20）・記録の `ConversionPath.skew` の値（実際の差。規則 5）は変えていない。恒等換算の run（USDJPY と円のペア）の判断履歴は変わらない。第19.16節に受入テスト CT-30、第19.17節に (28) の行と仮置き C3-1〜C3-3、第19.18節に D08 の行、第19.19節に原文を足した。**v1.21 案のレビュー対象範囲**は、v1.21 案と印を付けた箇所（本段落、第8.5.1節の規則 6 の行の末尾、第19節の短い名前の表のずれの行、第19.1節の規則 5・6 の行、第19.5節の決定 (28) の段落、第19.16節の件数の文と CT-30 の行、第19.17節の (28) の行と v1.21 案の仮置きの表、第19.18節の D08 の v1.21 案の行、第19.19節の追加の決定 5）だけである。

**v1.20 案（2026-11-03、順 7 の換算レーンの設計文書 PR C1（[D17](D17_step7_eight_pairs_plan.md) §2.3）。人間の merge で承認）**: 円以外の決済通貨のペア（EURUSD・GBPUSD・AUDUSD・USDCHF）の数量と損益を口座の通貨（円）へ換算する設計を、第8.5節・第8.5.1節の改訂として第19節に書いた（D17 の仮置き 2）。根拠は D17 の要決定への人間の決定 D17-3a (a)・3b (a)・4 (a)・9 (a)・11 (a)・13 (b)・14 (a)（原文は D17 §0.5.1）。run が執行の snapshot に加えて**換算の snapshot**（同じ組の承認済みの USDJPY）を読む形と同じ組の照合（第19.2節）、経路の解決（第19.3節）、脚の足（第19.4節。1 分足。決定 (18) (a)）、古さの上限の規則 9（第19.5節。休場をまたぐ処理点では休場の時間を除いて測る。決定 (20) (a) を一般化した決定 (25) (a)）、数量・費用・時価評価・決済の確定損益の 4 か所の式（第19.6節）、記録・能力検査・状態×出来事表・値の伝播表に足す行（第19.7節〜第19.10節）、費用の値を pip の数で写す規則（第19.11節）、数量の仕様の確かめとの関係（第19.12節）、採用審査の行 5 の版 2（第19.13節。本文は D16 v0.4 案）、最終検証の run での換算（第19.14節。決定 (19) (c) と、換算用の読み取りを消費に数えない決定 (21) (b)。ADR-0038 の注記）、回帰確認用のダイジェスト（第19.15節）、人工データの受入テスト 29 件（第19.16節）を置いた。換算の snapshot を持たない run（USDJPY と円のペア）の識別子・判断履歴・結果は変えない。第1.2節・第3節・第8.5節・第8.5.1節・第9.3節・第9.5節・第10.5節・第10.6節に第19節への参照を足した（「v1.20 案」と印を付けた）。実装は C2。

**v1.19（2026-11-02、最終検証の設計 D09 v0.5 の改訂依頼を反映する文書 PR）**: [D09](D09_multi_run_evaluation.md) v0.5（PR #115、2026-10-30 merge。最終検証の手順）の第16.4節の 5 を写した。最終検証では、実行前のデータ能力検査を、実行の可否を決める部分（取得不足の区間・検査報告の ERROR・時刻の規則の表の承認済みのハッシュ・系列の被覆）と報告に出すだけの部分に分け、可否の部分を partition の足を読まずに snapshot の manifest と検査報告 `integrity_report.json` だけで消費の前に run の外から行い、報告の部分を公開の後に数える（第10.5節・第18.9節。D09 v0.6 §9.10.15 の 4 の戦略に依存する部分を含む）。**規則の中身の正本は D09 §9.10.2 の段 2 (e) であり、本書は決定を写しただけで新しい規則を足していない**。可否の部分の実装は `app`（PR #117・PR #120。2026-10-30 merge）で、本パッケージの `RunBacktest.run` の手順と第3節の型は変えていない。

**v1.18 案（2026-10-30、最終検証の run の実行設定。順 6 の審査レーン R4b の文書 PR（[D15](D15_step6_adoption_path_plan.md) §2.3）。人間の merge で承認）**: 最終検証の実装 PR（PR #117。D15 の R4a）の要決定 A への人間の決定「(a) RunConfig に封印の並びの参照を足す（推奨）」（2026-10-30。原文は [D09](D09_multi_run_evaluation.md) 第17.9.1節の 3 回目と D15 §0.5.10）により、run の設定（`RunConfig`）に任意の項目「**封印の snapshot と partition の並び**」（最終検証の run が読む、2024 年以降の封印の partition と、それを読む snapshot の組の並び）を足した（第3節・第9.3節）。**並びが空のときは run の識別子の材料（`ConfigDigest`）に入れない**ので、既存のすべての run の `ConfigDigest`・`RunId`・run manifest は変わらない。空でないとき（最終検証の run だけ）は材料に入れ、run manifest の入力の群に記録する。項目の名前・型・並びの形・読み取りの組み立て・設定ファイル・manifest での書き方は仮置き R4b-1〜R4b-5（D09 第17.10節。2026-10-30 に人間がすべて「このまま」と決定。原文は D09 第17.9.1節の 4 回目）。改訂した箇所には「v1.18 案」と付けた。実行の意味論・判断履歴・他の項目の識別子の規則は変えていない。最終検証の run の他の項目の決め方は D09 第9.10.14節。

**2026-10-22 の改訂（版は上げない。順 4 の実装 PR の仮置き 45 への人間の決定）**: `CLOSE_ALL` の run の区間の終わりの決済の方式を (ii)「仮に閉じた損益で決める」とした（原文は [D13](D13_research_policy_v3.md) §0.3 の 22 回目）。第10.1節・第10.3節・第10.6節の「方式を選ぶ実装 PR が足す」とした箇所に、選んだ方式の手順と記録を足した。`MARK_TO_MARKET` の run の振る舞いと 3 集計の値の定義は変えていない。

**v1.17 案（2026-10-21、研究ポリシー第 3 版の方針変更に対応する改訂。人間の merge で承認）**: 2026-10-21 の人間の方針（順 4。原文は [D13](D13_research_policy_v3.md) §0.1）と、研究ポリシー第 3 版の設計 D13（v0.14、PR #96 で merge 済み。要決定と仮置きは人間の決定。原文は D13 §0.3）の改訂案 R-9 を反映した。run の設定（`RunConfig`）と run manifest の入力の群に **run の終わり方**（`MARK_TO_MARKET` 時価評価で止める（既定。今の振る舞い）／`CLOSE_ALL` 全決済する）を足し、既定値も含めて常に `ConfigDigest` の入力にする（第3節・第9.3節）。`CLOSE_ALL` の run の終わり（第10.1節・第10.3節）と、帰結（固定値テストの期待値、既存の実験の版の再実行、`ConfigDigest` による前後の比較。第9.3節）を書いた。改訂箇所には「【2026-10-21 改訂】」と出典を付けた。`MARK_TO_MARKET` の run の振る舞いは変えていない。
v1.15（2026-10-01、市場データ設計 D03 v1.15 の改訂依頼を反映する文書 PR）: [D03](D03_marketdata_and_time.md) v1.15（2026-10-01 承認、PR #56）の第14.20節の8（2026-10-01 の人間の決定）を第10.5節の手順2b として写し、拒否の根拠（出所の内訳）の保存先として `DataCapabilityReport` に `sources` を足した（第3節・第9.3節）。**出来高が「出来高不明」を意味する足の出来高を実際の出来高として使わず、出来高を参照する戦略・指標・約定の規則は、参照する範囲に出来高不明の足が1本でもあれば実行前に拒否する**。規則の中身の正本は D03 §14.6・§14.20 の8 であり、本書は新しい規則を足していない。他の手順は変えていない。第1〜17節の番号は変えていない。
v1.14（2026-09-30、段階5 の設計 D09 v0.1 の改訂依頼を反映する文書 PR）: D09 v0.1（2026-09-30 承認、PR #52）の第16節が本書へ出した改訂依頼2件のうち、実行前のデータ能力検査を run を始めずに呼べる操作として外に出すか（#12）は D09 の後続版が決めるので、第10.5節に注記だけ置いた。使用済み期間の opt-in の記録（#11、第9.3節）は D09 の決定 Q10（opt-in を作らない。2026-09-29）で不要になったので触れていない。規則は変えていない。第1〜17節の番号は変えていない。
v1.13（2026-09-29、段階4 実装 PR 4（PR #48）の仮置き 1 への人間の決定）: 第10.5節の手順2 で照合する執行系列の欠落を、**run 区間と重なるもの**に限ると【確定】として書いた（「要求した期間」の文言の具体化。規則は変えていない）。第1〜14節の番号は変えていない。
上位文書: [上位設計書](fx_research_platform_greenfield_design.md) §4.3.12・§4.5・§4.7（全節）、[全体計画書](fx_research_platform_overall_plan.md) §5.4・§6 B/C/D/E・§7.4・§8.1・§8.2、[D01](D01_architecture_and_dependency_rules.md) §3・§4・§7.2、[D02](D02_common_kernel.md) §3.3・§4・§5.2・§7・§8・§9、[D03](D03_marketdata_and_time.md) §3・§6・§7、[D04](D04_strategy_declarations.md) §1.2・§5・§11、[D05](D05_strategy_runtime.md) §1.2・§6.1・§7・§8・§11・§12、ADR-0006（決定論的 ID）、ADR-0012（Decimal / float 境界）、ADR-0015（初版の縦断実行範囲）、ADR-0016（実装開始条件）、ADR-0027（成果物は Parquet 表＋JSON マニフェスト）、ADR-0029（swap 未計上）、ADR-0030（足内競合解決契約）、ADR-0031・ADR-0032・ADR-0033（取引機会の語彙）
対応段階: 段階2で実装。

## 0. 本書の位置付けと凡例

戦略ランタイムが返した注文意図・保護水準・管理要求を、**因果順序を守って注文・約定・建玉・口座・記録へ変換する**手順と型を決める。戦略の意味（部品の計算規則・取引機会の状態機械）と評価指標は決めない。

凡例は全体計画書第0節に従い、本書は各項目に次のいずれかを付ける。

| 印 | 意味 |
|---|---|
| 【合意済み】 | 上位文書・ADR・承認済み設計文書（D01〜D05）で確定済み。本書で再議論しない |
| 【提案】 | 本書が推奨する設計。承認で確定 |
| 【要決定】 | 承認時にユーザーが選択する事項。**Q1〜Q11 は 2026-09-21 にすべて決定済み**で、本文は決定後の内容になっている。**未決の項目は残っていない**。第16節に決定の一覧を置く |

## 1. 責務と境界

| 項目 | 内容 | 印 |
|---|---|---|
| 提供するもの | `domain`（注文・約定・予約・建玉・口座の型）、`engine`（時刻進行とフェーズ順）、`admission`（要求組立・審査・受付）、`execution`（約定モデル）、`portfolio`（台帳）、`trace`（記録・run manifest・`BacktestResult`） | 【合意済み】D01 §1・全体計画 §5.4 |
| 依存できるもの | Python 標準ライブラリ、`odyssey_fx.common`、`marketdata.domain`、`strategy` の `declarations` / `records` / `compiler` / `runtime`（`catalog` は不可）。公開フィード・執行系列・カレンダーは `backtest.application.ports` の `Protocol` 経由 | 【合意済み】D01 §3.2（契約 F3・F6）・§4 |
| 決めないもの | 宣言の構造（D04）、部品の計算規則と取引機会の状態機械（D05）、評価指標・実験 manifest・診断の集計（D07） | 【合意済み】 |
| 層順序 | `application` → `engine` → { `admission` \| `execution` \| `portfolio` \| `trace` } → `domain`。中間層4つは相互 import しない | 【合意済み】D01 §3.3 |

型はすべて `@dataclass(frozen=True, slots=True)`、コレクションは `tuple` か凍結 `Mapping`、区分タグ付き union は `kind` フィールドを持つ dataclass の `Union` とする【合意済み】D01 §8・ADR-0011。**唯一の例外**は `IdAllocator`（D02 §7.3）と、`engine` が1 run に1つ持つ可変の実行コンテキスト参照で、第4.4節で範囲を限定する。

### 1.1 語彙と規則の正本がどの文書にあるか【提案】

D04・D05 と同じ方針を引き継ぐ。同じ語彙を2か所に定義しない。

| 事項 | 正本 | 本書の扱い |
|---|---|---|
| 理由コードの語彙 | 上位設計書 §4.7.14（実装側の列挙は D02 §8.1 がその写し） | 参照のみ。本書の Q6 の決定で加えた `PROTECTION_INVALID` は、同じ PR で §4.7.14 と D02 §8.1 の両方へ反映済み |
| 取引機会の終端理由と状態機械 | 上位設計書 §4.5（状態と遷移は D05 §7 が正本） | 参照のみ。本書は受付結果を通知するだけで、機会の状態を自分で変えない（第6.6節） |
| 4型（注文要求・受付済み注文・約定・予約）の全体構成 | 上位設計書 §4.7.15 | 補助型のフィールドを本書が埋める（第5節・第6節・第7節）。既に書かれたフィールドは再定義しない |
| リスク率・口座予算の式 | 上位設計書 §4.7.10 | 参照のみ。本書は適用の時点と丸めの順だけを足す（第6.4節） |
| 足内競合解決契約 | ADR-0030・上位設計書 §4.7.7 | 参照のみ。本書は宣言形・検査・手順・記録項目を埋める（第7.4節） |
| 価格・数量・金額の型と丸めの機構 | D02 §4 | 参照のみ。**丸めの方向と適用時点**だけ本書が決める（第6.5節。D05 §1.2 の行7 が本書へ委ねた） |
| 銘柄仕様（価格刻み・数量刻み） | D02 §5.2、実体は `configs/symbols/` | 参照のみ |
| 足・系列・カレンダー・公開イベント | D03 §3・§7 | 参照のみ。本書は公開イベントを `PublicationBatch` へ変換する規則だけを足す（第4.3節） |
| フェーズの正式な列挙と順位 | **本書 §4.1** | D02 §3.3 と D05 §6.1 が本書へ委ねた。以後は本書を参照する |
| `position_context@v1` / `account_context@v1` の項目 | **本書 §8.4** | D04 §5 と D05 §4.2 が本書へ委ねた。クラスの置き場所は `strategy.records`（第8.4節の理由） |
| 部品の状態・評価記録・取引機会の遷移の内容 | D05 §6・§7 | 参照のみ。本書は trace の表として保存する形だけを決める（第9.2節） |

### 1.2 本書が決めること・後続に委ねること・D04 / D05 から受け取ること【提案】（**レビュー対象範囲の正本**）

**本書のレビューの対象範囲は下表の第3列と、紙上トレース [T01](../traces/T01_paper_trace.md) である**（T01 は本書の型で経路を1件ずつ追う文書であり、本書と同じ範囲を扱う）。第4列に属する指摘は「対象外（担当へ）」として記録し、本書では直さない。ただし D04 §1.2・D05 §1.2 と同じ例外を置く。**本書の文が第4列の挙動を暗示していて誤解を招く場合は、その暗示を消す修正だけ行う**。第4列の内容を本書に書き足すことはしない。

**v1.18 案のレビュー対象範囲**（2026-10-30）: 「v1.18 案」と印を付けた箇所（冒頭の v1.18 案の説明文、本段落、第3節の `RunConfig` の行と表の下の v1.18 案の段落、第9.3節の表の行と v1.18 案の段落）だけである。決定の文（要決定 A (a)）は D09 第17.9.1節の原文が正本で、指摘の対象は、本書の書き方が決定と食い違う場合と、既存の規則（`ConfigDigest` の対象、D13-23 (a)、置換の規則）と食い違ったまま残る場合に限る。最終検証の run の他の項目の決め方（D09 第9.10.14節）、as-of ビュー・執行系列ビューが並びを読む形（D03 §6.1、D09 第9.10.3節の 4。PR #117 で実装）、関所の手順（D09 第9.10節）は対象外である。

**v1.20 案のレビュー対象範囲**（2026-11-03）: 「v1.20 案」と印を付けた箇所（冒頭の v1.20 案の説明文、本段落、下の表の行 9、第3節の表の下の v1.20 案の段落、第8.5節・第8.5.1節・第9.3節・第9.5節・第10.5節・第10.6節の v1.20 案の行と段落）と第19節だけである。人間の決定の文（D17-3a・3b・4・9・11・13・14）は D17 §0.5.1 の原文が正本で、指摘の対象は、本書の書き方が決定と食い違う場合、既存の規則（第8.5節・第8.5.1節の規則 1〜8、`ConfigDigest` の対象、第8.1節の予約額の固定、第18節の MT5 経路の規則）と食い違ったまま残る場合、要決定・仮置きにすべき判断を本文で決めている場合に限る。研究ポリシー第 4 版の比較の前提の形（V1）、受入れの文書（A1）、最終検証の手順そのもの（D09 §9.10 の段・状態・終了コード。第19.14節が足す換算の部分を除く）、採用審査の規則の他の行（D16）は対象外である。人間の決定の文（(18)〜(25)。第19.19節）も正本は原文である。

| # | 領域 | 本書 v0.1 が決めること（対象内） | 後続が決めること（対象外・担当） |
|---|---|---|---|
| 1 | フェーズと処理順 | フェーズ集合の列挙・順位・名前、1つの判断時点の処理順、**D05 が要求した約定後の評価起動点を挿す位置**、戦略ランタイムを呼ぶ回数、冪等性の確定単位（第4節） | 遅延シナリオ4ケース別の処理順の検証（**段階3・D08**）、高速化版と参照実装の同値性検証（**段階6**） |
| 2 | 注文 | 注文の状態機械（4状態・6遷移・発火条件・フェーズ・記録する理由）、発注試行と受付前拒否の記録、有効期限の計算と候補 open との競合（第5節） | 指値・逆指値・部分約定・増し玉・分割決済・週末持ち越し（**段階6・D10**）、再審査の型・配置・回数上限（**段階6・D10**） |
| 3 | 受付 | 要求組立、全順序化の鍵と優先度の向きと ID 比較規則、リスク審査と数量決定の順、**審査・予約・受付の原子性**、受付結果を戦略へ返す通知（第6節） | 戦略別リスク配分と `strategy_priority` の設定値（**D10**）、口座強制縮小の対象と優先順位（**D10**） |
| 4 | 執行 | 候補 open の選び方、約定価格、保護水準の到達判定、**足内競合解決契約（ADR-0030）の宣言形・検査・手順・記録**、gap・約定ずれ超過・緊急決済、費用モデル（第7節） | 期間 Exit（**段階4 以降・D05 §10.2**）、約定直後以外の緊急決済の実行時点（**D10**）。トレーリング（`UPDATE_STOP`）は、評価をどの足で起動するかが D05 §6.11（v2.0）で、適用の意味論が**本書 §8.3（v1.5）**で決まった |
| 5 | 口座・建玉 | 台帳、balance と equity の区別、建玉と保護水準の管理権、`position_context@v1` / `account_context@v1` の項目、通貨換算の適用時点（第8節） | 複数建玉・複数銘柄の台帳と配分（**D10**）、equity 基準の予算へ切り替える拡張（**D10**） |
| 6 | 記録 | trace の行の種類（段階2 の15件と、**v1.5 で足した段階3 の4件**）とフィールド、run manifest の項目、`BacktestResult` の項目、保存形式（第9節） | 指標の算出、終端理由別・診断理由別の集計、実験 manifest への固定（**D07**）、swap 未計上をユーザーへ伝える出力の形（**D07**、ADR-0029） |
| 7 | run_end とデータ能力 | 末尾処理の順序、残存注文・残存取引機会・残存建玉の扱い、末尾3集計の定義、実行前のデータ能力検査と実行可否（第10節・第7.5節） | 3集計の費用区分を指標へどう使うか（**D07**）、snapshot の受入れ検査そのもの（**D03 が正本**） |
| 8 | MT5 経路の約定（v1.16） | 解像度階層 `[15m, 1m]` と下位足の不足の読み方、無記録の分での判定、再開の分の処理の順序、執行足の途中の再開、再開の分の価格の規則と既存規則の関係、準備のやり直しの間の建玉・注文、能力検査の照合と報告、判断履歴・run manifest に足す記録（第18節） | 足・被覆・1 分ごとの区分・時刻の規則の表（**D03 §15**）、評価（**D07 §28**）、長期間の評価（**D11 §12**）、D12-91・D12-95 の決定は第 20 回で済み（D12 §0.1.27） |
| 9 | 円以外の決済通貨の換算（v1.20 案） | 換算の snapshot の指定と同じ組の照合、経路の解決、脚の足、古さの上限、4 か所の換算の式、記録・能力検査・状態×出来事表・値の伝播表の行、費用の値を pip で写す規則、採用審査の行 5 の版 2 の規則、最終検証の run での換算（換算の snapshot・並び・照合・窓と消費の対象への当て方・記録。決定 (19) (c)）、回帰確認用のダイジェストの定義、人工データの受入テストの一覧（第19節） | 研究ポリシー第 4 版の比較の前提に換算の snapshot と通貨ごとの費用を持たせる形（**V1**）、数量の仕様の確かめの記録（**A1**）、最終検証の手順そのもの（関所の段・状態・終了コード。**D09 §9.10**。本節の換算の部分の写しは C2）、実装（**C2**） |

前提として **D04 / D05 から受け取るもの**は次のとおりで、本書はこれらを再定義しない。

| 出どころ | 受け取るもの |
|---|---|
| D04 §5・§11 | データ型識別子13件の登録、役割出力の型要求、`ManagementAction` の種別（段階2 の `SET_TAKE_PROFIT` / `CLOSE_POSITION` に、D04 §11.2（v1.9）が段階3 で足した `UPDATE_STOP` を加えた3種別。v1.8 で表記を追随） |
| D04 §10.3 | `OpportunityConcurrencySpec` の3フィールド（`max_active` / `on_new_trigger` / `on_order_accepted`） |
| D05 §3 | `EntryProposal` / `ManagementRequest` / `PublicationBatch` / `AdmissionNotice` / `RuntimeEventNotice` / `RuntimeStepResult` のフィールド |
| D05 §6.1 | `StrategyRuntime.step` の呼び出し形、`MarketDataView` / `RuntimeContextView` / `OutputSink` の実装責務 |
| D05 §7.2 | 取引機会の遷移5〜7・9 が、エンジンからの通知または末尾処理で起きること |
| D05 §8 | 約定後の利確の評価を「同じ判断時点の約定処理の後」に置くこと。**約定処理より前に置く構成は D05 が排除済み** |
| D05 §11・§12 | `position_context@v1` に有効な損切り水準を含める要求、`OrderIntent.expiry=None` の既定の有効時間、`AdmissionNotice` を返すフェーズ、`PhaseSet` への登録 |

**必須表（[全体計画書](fx_research_platform_overall_plan.md) §8.5、R1）の置き場所**。本書は状態機械と実行時の値の伝播を定めるので、境界表（上の表）に加えて次の2種類の表を持つ。いずれも本文の規則を並べ替えたもので、規則を足さない。

| 表 | 置き場所 |
|---|---|
| 状態×出来事表: 注文（`PENDING` / `FILLED` / `CANCELED` / `EXPIRED`。受付前の発注試行は「生成前」の行） | 第5.1.1節 |
| 状態×出来事表: 予約（`HELD` / `TRANSFERRED` / `RELEASED`） | 第8.1.1節 |
| 状態×出来事表: 建玉（`OPEN` / `CLOSED`）と保護水準 | 第8.3.1節 |
| 状態×出来事表: run（実行前・実行中・`RunStatus` の3値） | 第10.6節（要決定のマスは v1.12 で無くなった。R1-D06-2 は根本対処 R4 で決定） |
| 値の伝播表 | 第9.5節（v1.10 の要決定のマス2件 R1-D06-1・R1-D06-3 は v1.11 で決定済み） |

## 2. モジュール構成【提案】

D01 §7.2 の一覧のうち、段階2で作るものと作らないものを分ける。

| サブパッケージ | 段階2で作る | 段階3以降で作る |
|---|---|---|
| `domain` | `orders.py`、`fills.py`、`reservations.py`、`positions.py`、`account.py`、`events.py`、`policies.py` | — |
| `engine` | `phases.py`、`loop.py`、`clock.py`、`run_end.py` | — |
| `admission` | `request_assembly.py`、`risk_assessment.py`、`admission.py` | — |
| `execution` | `fill_model.py`、`spread.py`、`protection_hits.py`、`emergency.py`、`cost_model.py` | — |
| `portfolio` | `ledger.py`、`mtm.py`、`conversion.py` | — |
| `trace` | `recorder.py`、`result.py`、`manifest.py` | — |
| `application` | `run_backtest.py`、`ports.py` | — |

D01 §7.2 の一覧をそのまま使い、モジュールの追加・分割はしない。段階2で中身が最小になるモジュール（`conversion.py` は換算率1の恒等換算だけ、`spread.py` は固定 spread だけ）も、置き場所を先に決めておく方が、段階3で式を足すときに層をまたぐ移動が起きない。

**【2026-12-28 注記（D65 の PR 3）】** `trace` に `hierarchy_summary.py`（階層の検査の全件を、件数と照合値に畳む）を足した（D65 第4.6節）。

**【2027-01-01 注記】** `trace` に `failed_unit.py`（確定単位の検査に落ちた run の失敗診断の型。第4.4節）を足した。台帳（`domain`）を参照する記録の型で、`engine` が作り `application` が保存に渡すので、`trace` に置く。保存は、新しい口を作らず `ResultWriter` に操作 `write_failed_unit` を足した（書き先が結果・run manifest と同じ `runs/<run_id>/` で、合成の結線を増やさずに済むため）。決定（2027-01-01、人間）。

## 3. 本書が定義する型の一覧【提案】

本文に出る型名を、区分（enum / `kind` タグ付き union / レコード / `Protocol` / 定数）とフィールドまで一覧する。**この表にない型名を本文で使わない**。節を足すときは必ずこの表も更新する。D02・D03・D04・D05 が定義した型はそのまま使い、ここには載せない。上位設計書 §4.7.15 が既にフィールドを確定した `OrderRequest` / `AcceptedOrder` / `FillRecord` / `RiskReservation` の4型は、**本書が埋める補助型だけ**をここに載せる。

| 型 | 置き場所 | 区分 | フィールド / 値 | 詳細 |
|---|---|---|---|---|
| `BACKTEST_PHASES` | `engine.phases` | 定数（`PhaseSet`） | 第4.1節の15フェーズ（rank 0〜14） | §4.1 |
| `RunConfig` | `domain.policies` | レコード | `run_interval: Interval` / `snapshot_ref: SnapshotRef` / `compiled_ref: CompiledStrategyRef` / `account: AccountSpec` / `risk_policy_ref: PolicyRef` / `execution_policy_ref: PolicyRef` / `cost_model_ref: PolicyRef` / `conversion_policy_ref: PolicyRef` / `delay_scenario_ref: PolicyRef` / `execution_series: SeriesId` / `seed: int` / run の終わり方（2026-10-21 改訂。値は `MARK_TO_MARKET`（時価評価で止める。既定。今の振る舞い）/ `CLOSE_ALL`（全決済する）。値の名前は D13 の仮置き 22。項目名と型名は実装 PR で確定。第9.3節・第10.1節の改訂） / 封印の snapshot と partition の並び（v1.18 案。最終検証の run だけが空でない値を持つ任意の項目。既定は空で、空のときは `ConfigDigest` の材料に入れない。表の下の v1.18 案の段落） | §4.2・§8.5・§9.3 |
| `AccountSpec` | `domain.account` | レコード | `account_id: AccountId` / `currency: CurrencyCode` / `initial_balance: Money` | §8.1 |
| `RiskPolicy` | `domain.policies` | レコード | `trial_risk_rate: Decimal` / `account_risk_cap: Decimal`（費用予算 `C(Q)` は数量に比例するため `CostModel` から計算する。§7.6） | §6.4 |
| `ExecutionPolicy` | `domain.policies` | レコード | `entry_delay_bars: int` / `adverse_fill_limits: Mapping[Symbol, PriceOffset]` / `entry_valid_for: timedelta` / `close_valid_for: timedelta` / `resolution_hierarchy: ResolutionHierarchy` / `reference_quote_source: ReferenceQuoteSource` | §7.1・§7.1.1・§7.4・§6.4 |
| `ReferenceQuoteSource` | `domain.policies` | enum | `EXECUTION_SERIES_LAST_CLOSE`（段階2の唯一の値。Q10 決定、選択肢1） | §6.4 |
| `ConversionPolicy` | `domain.policies` | レコード | `pivot_currency: CurrencyCode` / `max_observation_skew: timedelta` | §8.5・Q7・Q9 |
| `ConversionPath` | `domain.policies` | レコード | `legs: tuple[ConversionLeg, ...]`（**0本＝恒等換算 / 1本＝直接 / 2本＝基軸通貨経由**）/ `rate: Decimal`（各 leg の積。0本なら1）/ `observed_at: UtcTime`（各 leg の `observed_at` の**最も古いもの**。0本なら判断時刻）/ `skew: timedelta`（0本・1本なら0） | §8.5 |
| `ConversionLeg` | `domain.policies` | レコード | `series: SeriesId` / `bar_key: BarKey` / `rate: Decimal` / `observed_at: UtcTime` / `inverted: bool` | §8.5 |
| `CostModel` | `domain.policies` | レコード | `commission_per_unit: Money` / `entry_slippage: PriceOffset` / `close_slippage: PriceOffset` / `spread_model: SpreadModel` / `swap_modeled: bool`（段階2は常に `False`） | §7.6 |
| `SpreadModel` | `domain.policies` | union | `FixedSpread(offset: PriceOffset)`（段階2の唯一の値） | §7.2 |
| `ResolutionHierarchy` | `domain.policies` | レコード | `levels: tuple[SeriesId, ...]`（粗い順。先頭は執行系列） | §7.4 |
| `OrderStatus` | `domain.orders` | enum | `PENDING` / `FILLED` / `CANCELED` / `EXPIRED` | §5.1 |
| `OrderSide` | `domain.orders` | enum | `BUY` / `SELL` | §5.2 |
| `RequestOrigin` | `domain.orders` | enum | `STRATEGY` / `ENGINE` | §6.1 |
| `RequestClass` | `domain.orders` | enum | `CLOSE`（順位0） / `ENTRY`（順位1） | §6.3 |
| `CloseCause` | `domain.orders` | enum | `STRATEGY_EXIT` / `EMERGENCY` / `STOP_LOSS` / `TAKE_PROFIT` | §7.3・§7.5 |
| `InitialProtectionPlan` | `domain.orders` | レコード | `stop_loss: Price` / `take_profit: Price \| None`（段階2は常に `None`） / `source_output_id: OutputId` | §6.1 |
| `ExitPlanRef` | `domain.orders` | レコード | `compiled_ref: CompiledStrategyRef` / `exit_instance_id: str \| None` | §6.1 |
| `EntryRequest` | `domain.orders` | レコード | 上位 §4.7.15 の7項目（`opportunity_id` / `symbol` / `side` / `order_type` / `protection: InitialProtectionPlan` / `exit_plan_ref` / `valid_for`）＋ `intent_output_id: OutputId` | §6.1 |
| `CloseRequest` | `domain.orders` | レコード | `position_id: PositionId` / `cause: CloseCause` / `valid_for: timedelta` / `source_output_id: OutputId \| None` | §6.1 |
| `AdmissionKey` | `admission` | レコード | `decision_time: UtcTime` / `request_class: RequestClass` / `strategy_priority: int` / `origin_seq: int` / `attempt_seq: int` | §6.3 |
| `ReferenceQuote` | `domain.orders` | レコード | `price: Price` / `basis: PriceBasis` / `observed_at: UtcTime` / `source_bar: BarKey \| None` / `derived_from_spread: bool` | §6.4 |
| `AcceptedEntryTerms` | `domain.orders` | レコード | `initial_stop: Price` / `exit_plan_ref: ExitPlanRef` / `reservation_id: ReservationId` / `reference_quote: ReferenceQuote` / `adverse_fill_limit: Price` | §6.5 |
| `AcceptedCloseTerms` | `domain.orders` | レコード | `position_id: PositionId` / `cause: CloseCause` | §6.5 |
| `ExecutionCommitment` | `domain.orders` | レコード | `policy_ref: PolicyRef` / `execution_series: SeriesId` / `eligibility: Eligibility` | §7.1 |
| `Eligibility` | `domain.orders` | union | `ScheduledOpen(bar_key: BarKey, open_time: UtcTime)` / `ImmediateAfterFill(trigger_fill_id: FillId, open_event_id: EventId)` / `ProtectionHit(position_id: PositionId, protection_version: int, execution_bar_key: BarKey)` | §7.1・§7.3・§7.5 |
| `OrderState` | `domain.orders` | レコード | `order_id: OrderId` / `status: OrderStatus` / `last_event_id: EventId` / `last_processed_at: ProcessingPoint` / `terminal_reason: Reason \| None` | §5.1 |
| `OrderEvent` | `domain.events` | レコード | `event_id: EventId` / `order_id: OrderId` / `from_status: OrderStatus \| None` / `to_status: OrderStatus` / `at: ProcessingPoint` / `reason: Reason \| None` / `fill_id: FillId \| None` | §5.1 |
| `AttemptDecision` | `admission` | union | `AttemptAccepted(attempt_id, order_id, assessment_ref: RiskAssessmentRef \| None)` / `AttemptRejected(attempt_id, reason: Reason, assessment_ref: RiskAssessmentRef \| None)`。発端の識別子は同じ `attempt_id` を持つ `OrderRequest`（表4）から辿る | §6.2 |
| `AdmissionBudget` | `admission` | レコード | `balance: Money` / `trial_budget: Money` / `account_remaining: Money` / `admission_budget: Money` / `consumed: Money` | §6.4 |
| `RiskAssessment` | `admission` | レコード | `assessment_id: EvidenceId` / `attempt_id: AttemptId` / `policy_ref` / `reached_step: int`（3〜8）/ `budget: AdmissionBudget` / `reference_quote: ReferenceQuote` / `stop_before_rounding: Price` / `stop_after_rounding: Price \| None` / `adverse_fill_limit: Price \| None` / `quantity_step: Decimal \| None` / `quantity: Quantity \| None` / `conversion: ConversionRate \| None` / `cost_budget: Money \| None` / `reservation_amount: Money \| None` / `checks: tuple[RiskCheckResult, ...]` | §6.4 |
| `RiskCheckResult` | `admission` | レコード | `check: str` / `passed: bool` / `limit: Money \| Decimal` / `observed: Money \| Decimal` | §6.4 |
| `ReservationStatus` | `domain.reservations` | enum | `HELD` / `TRANSFERRED` / `RELEASED` | §6.5 |
| `ReservationState` | `domain.reservations` | レコード | `reservation_id: ReservationId` / `status: ReservationStatus` / `last_event_id: EventId` / `last_processed_at: ProcessingPoint` | §6.5 |
| `ExecutionTime` | `domain.fills` | union | `ExactExecutionTime(time: UtcTime)` / `BarExecutionInterval(bar_key: BarKey, interval: Interval)` | §7.3 |
| `CostEntry` | `domain.fills` | レコード | `kind: CostKind` / `native: Money` / `account: Money` / `conversion: ConversionRate` | §7.6 |
| `CostKind` | `domain.fills` | enum | `COMMISSION` / `SLIPPAGE_IN_PRICE` / `SPREAD_IN_PRICE`（後2者は価格反映済みの記録用。金額は控除しない） | §7.6 |
| `ResolutionMethod` | `execution` | enum | `SINGLE_HIT` / `RESOLVED_BY_CHILD` / `UNRESOLVED_SL_PRIORITY` | §7.4 |
| `EvidenceKind` | `trace.recorder` | enum | `ORDER_REQUEST` / `ADMISSION` / `FILL` / `PROTECTION_UPDATE` | §9.2 |
| `MarketObservationRef` | `trace.recorder` | レコード | `snapshot_ref: SnapshotRef` / `series: SeriesId` / `interval: Interval` / `field: MarketDataField`（D04 §5 の市場データ項目） | §9.2 |
| `EvidenceRecord` | `trace.recorder` | レコード | `evidence_id: EvidenceId` / `at: ProcessingPoint` / `kind: EvidenceKind` / `output_ids: tuple[OutputId, ...]` / `evaluation_ids: tuple[EvaluationId, ...]` / `attempt_id: AttemptId \| None` / `position_id: PositionId \| None` / `market_refs: tuple[MarketObservationRef, ...]` / `conversion_paths: tuple[ConversionPath, ...]` / `ledger_snapshot_at: ProcessingPoint \| None` / `policy_refs: tuple[PolicyRef, ...]` | §9.2・§8.5.1 |
| `IntrabarResolution` | `execution` | レコード | `position_id: PositionId` / `parent_bar_key: BarKey` / `method: ResolutionMethod` / `series_used: tuple[SeriesId, ...]` / `resolved_child_bar_key: BarKey \| None` / `verdict: CloseCause` / `fill_id: FillId` | §7.4 |
| `ProtectionState` | `domain.positions` | レコード | `version: int` / `stop_loss: Price` / `take_profit: Price \| None` / `effective_from: BarKey` / `owner_instance_id: str \| None` | §8.3 |
| `PositionStatus` | `domain.positions` | enum | `OPEN` / `CLOSED` | §8.2 |
| `Position` | `domain.positions` | レコード | `position_id` / `account_id` / `strategy_id` / `symbol` / `side: OrderSide` / `quantity: Quantity` / `entry_fill_id: FillId` / `entry_price: Price` / `opened_at: ProcessingPoint` / `protection: ProtectionState` / `status: PositionStatus` / `close_fill_id: FillId \| None` / `realized: Money \| None` | §8.2 |
| `PositionRiskAllocation` | `domain.positions` | レコード | `allocation_id: AllocationId` / `position_id` / `source_reservation_id: ReservationId` / `amount: Money` / `created_event_id: EventId` / `released_event_id: EventId \| None` | §8.1 |
| `RiskMeasurement` | `domain.positions` | レコード | `position_id` / `at: ProcessingPoint` / `measured: Money` / `allocated: Money` / `basis: str` | §8.1 |
| `PositionContext` | **`strategy.records.payloads`** | レコード | `position_id` / `symbol` / `direction: TradeDirection` / `quantity: Quantity` / `entry_price: Price` / `effective_stop_loss: Price` / `effective_take_profit: Price \| None` / `opened_at: ProcessingPoint` | §8.4 |
| `AccountContext` | **`strategy.records.payloads`** | レコード | `account_id: AccountId` / `currency: CurrencyCode` / `balance: Money` / `equity: Money` / `consumed_risk: Money` | §8.4 |
| `AccountLedger` | `domain.account` | レコード | `account_id` / `balance: Money` / `orders: Mapping[OrderId, AcceptedOrder]` / `positions: Mapping[PositionId, Position]` / `allocations: Mapping[AllocationId, PositionRiskAllocation]` / `reservations: Mapping[ReservationId, RiskReservation]` / `reservation_states: Mapping[ReservationId, ReservationState]` / `order_states: Mapping[OrderId, OrderState]` / `processed_event_ids: frozenset[EventId]` | §4.4・§8.1 |
| `LedgerSnapshot` | `portfolio.ledger` | レコード | `at: ProcessingPoint` / `balance: Money` / `equity: Money` / `consumed: Money` / `open_position_ids: tuple[PositionId, ...]` | §8.1・§9.2 |
| `FinalSummaries` | `trace.result` | レコード | `realized: Money` / `equity_with_mtm: Money` / `hypothetical_closed: Money` / `cost_breakdown: Mapping[CostKind, Money]` | §10.3 |
| `RunStatus` | `trace.result` | enum | `COMPLETED` / `FAILED_DATA_ERROR` / `FAILED_CAPABILITY` | §9.4・§10.4 |
| `HierarchyCheckResult` | `domain.policies` | レコード | `check: str` / `passed: bool` / `parent_series: SeriesId` / `child_series: SeriesId \| None` / `parent_bar: BarKey \| None` / `child_bar: BarKey \| None` / `expected_interval: Interval \| None` / `child_intervals: tuple[Interval, ...]` / `coverage_gaps: tuple[Interval, ...]` / `coverage_overlaps: tuple[Interval, ...]` / `expected_boundary: UtcTime \| None` / `observed_boundary: UtcTime \| None` / `expected_basis: PriceBasis \| None` / `observed_basis: PriceBasis \| None` / `expected_available_at: UtcTime \| None` / `observed_available_at: UtcTime \| None` | §7.4 |
| `DataCapabilityReport` | `trace.manifest` | レコード | `compiled_match: bool` / `integrity: IntegrityReport` / `hierarchy_checks: tuple[HierarchyCheckResult, ...]` / `runnable: bool` / `reason: Reason \| None`。**【2026-12-28 注記（D65 の PR 3）】** `hierarchy_checks` は、件数と照合値 `hierarchy_summary: HierarchySummary` と、不合格の記録 `hierarchy_failures: tuple[HierarchyCheckResult, ...]` に替えた（D65 第4.6節）。`trace.hierarchy_summary` に置いた型は 3 つ: `HierarchySummary`（`levels: tuple[HierarchyLevelSummary, ...]` / `digest: ContentDigest`）、`HierarchyLevelSummary`（足の組 1 つ。`parent_series: str` / `child_series: str` / `checks: tuple[HierarchyCheckCount, ...]` / `parent_bars: int` / `first_parent_bar: str` / `last_parent_bar: str` / `child_bars: int`）、`HierarchyCheckCount`（検査の種類 1 つ。`check: str` / `count: int` / `passed: int`） | §7.5・§10.5 |
| `RunManifest` | `trace.manifest` | レコード | 第9.3節の項目 | §9.3 |
| `BacktestResult` | `trace.result` | レコード | 第9.4節の項目 | §9.4 |
| `TraceSink` | `application.ports` | Protocol | `write(table: TraceTable, rows: tuple[object, ...]) -> None` | §9.1 |
| `TraceTable` | `trace.recorder` | enum | 第9.2節の表（段階2 の15件と、**段階3 の4件**＝`WAIT_EVENTS` / `INPUT_SUBSTITUTIONS` / `CONFIRMATION_ATTEMPTS` / `VALIDITY_RECHECKS`。合計19件。v1.5） | §9.2 |
| `CompositeRow` | `trace.recorder` | レコード | `primary: object` / `parts: tuple[tuple[str, type, object], ...]`（接頭辞・従の型・値）。複合表と区分タグ付き union の行を、記録層が受付層・執行層・台帳層を import せずに運ぶための入れ物 | §9.1・§9.2 |
| `SubstitutionOwner` | `trace.recorder` | レコード | `evaluation_id: EvaluationId`。表17（`INPUT_SUBSTITUTIONS`）の複合行の主（v1.8。第9.2節） | §9.2 |
| `ManagementApplication` | `trace.recorder` | レコード | `at: ProcessingPoint` / `applied: bool` / `reason: Reason \| None` / `protection_version: int \| None` / `rounded_take_profit: Price \| None` / `realized_reward_risk: Decimal \| None` / `rounded_stop_loss: Price \| None`（v1.8。損切り水準の更新を適用したときの丸めた後の水準。第8.3節） | §8.3・§9.2 |
| `PublicationFeed` | `engine.loop` で構造を定義し `application.ports` が再公開 | Protocol | **反復できること**だけを要求する（`__iter__`）。要素は D03 §7.1 の4イベント。run 区間で絞るのはエンジン側で行う | §4.3 |
| `ExecutionSeries` | `engine.loop` で構造を定義し `application.ports` が再公開 | Protocol | D03 §6.3 の4操作（`open_of` / `bar` / `next_bar_key_after` / `next_scheduled_open_after`） | §5.3・§7.1 |
| `IntrabarSeries` | `engine.loop` で構造を定義し `application.ports` が再公開 | Protocol | `bars_in(series, interval)`。足内競合を下位足で解く段でだけ使う（階層が2段以上のとき） | §7.4 |
| `Calendar` | `engine.loop` で構造を定義し `application.ports` が再公開 | Protocol | `marketdata.domain` の `TradingCalendar` を受ける（D01 §4）。期限・候補 open・休場の判定に使う。使う操作は `sessions`（休場を取り除いた取引セッション）と `weekly_session_at`（**休場を適用する前の**週の開場区間。週末持ち越し禁止の判定だけに使う。D03 §3.4） | §5.3 |
| `ResultWriter` | `application.ports` | Protocol | `write(result: BacktestResult, manifest: RunManifest) -> None`。**【2027-01-01 注記】** `write_failed_unit(diagnostics: FailedRunDiagnostics) -> str` を足した（確定単位の検査に落ちた run の失敗診断を保存し、保存先を返す） | §4.4・§9.1 |
| `CommitUnit` / `FailedCommitUnit` / `FailedRunDiagnostics` | `trace.failed_unit` | enum / レコード / レコード | 確定単位の種類 / 落ちた単位と直前の台帳 / それに run の識別の群を添えた失敗診断（2027-01-01 に足した） | §4.4 |
| `RiskAssessmentRef` | `admission` | レコード | `assessment_id: EvidenceId`（`RiskAssessment.assessment_id` と同じ値。`RISK_ASSESSMENTS` の行を指す） | §6.4 |
| `RunBacktest` | `application.run_backtest` | Protocol | `run(config: RunConfig, compiled: CompiledStrategy) -> BacktestResult`。構築時に**実行の出どころ**（`CodeDigest` / `LockDigest` / `EnvDigest` / git の状態）も受け取る（第9.3節の識別の群。実際に算出して渡すのは `app`） | §4.2・§9.3 |

**v1.15 で改める型**（D03 v1.15 §14.20 の8。第10.5節の手順2b）: `DataCapabilityReport` に `sources: tuple[SourceFile, ...]` を足す（snapshot の manifest の `sources` をそのまま写したもの。型は D03 §3.7。各要素の `provenance_counts` が出所の内訳で、出来高不明の足による拒否の根拠になる）。他のフィールドは変えない。

**【2026-12-31 注記】** `sources` と、第10.5節の手順2b の出来高の検査は、**まだ実装していない**。出来高を入力に取る部品がカタログに 1 つも無く、出来高を読む run が作れないためである。**この 2 つは、別の PR で今すぐ作る**（決定。2026-12-31、人間）。その PR が入るまでは、出来高を受け取る部品がカタログに入ると落ちるテストが守る（`tests/unit/strategy/test_no_volume_input_yet.py`）。出所の内訳は、それまでも snapshot の manifest から読める。

**【2027-01-01 注記】** 上の注記の「別の PR」で、`sources` と、第10.5節の手順2b の検査を**実装した**（決めた点は、手順2b の 2027-01-01 の注記の 1〜9）。出来高を受け取る部品がカタログに入ると落ちるテストは、役目を終えたので消した。代わりに、手順2b の検査のテスト（`tests/semantics/backtest/test_unknown_volume.py`）と、足の出来高を読むモジュールの一覧を固定するテスト（`tests/architecture/test_volume_readers.py`）が守る。

**v1.18 案で改める型**（2026-10-30。要決定 A (a)。仮置き R4b-1〜R4b-4。D09 第17.10節）: `RunConfig` に、最終検証の run が読む**封印の snapshot と partition の並び**を持つ任意の項目を足す。
- **名前と型**（仮置き R4b-1）: 案は `sealed_reads: tuple[GrantedRead, ...]`（既定は空の `()`）。要素の型は、最終検証の実装（PR #117）が `marketdata.domain.final_grant` に置いた `GrantedRead`（読む snapshot の識別子 `snapshot_id` と partition の識別子 `partition_id` の組。OANDA MT5 の経路の 2 つの封印の区分の partition だけを受け付ける）をそのまま使う。`RunConfig` の置き場 `domain.policies` は既に `marketdata.domain` の型（`SeriesId`・`BarKey`）を使っているので、層の向きは変わらない。
- **並びの形**（仮置き R4b-2）: 系列の順、同じ系列の中は期間の始まりの順に並べ、partition の識別子は重ならない（1 つの partition を読む snapshot は 1 つ。D09 仮置き R2-9）。関所の許可の並び（`FinalReadGrant.reads`）と同じ規則で、外れた並びでは `RunConfig` を作れない（`KernelValueError`）。
- **許可の識別子を持たない**【導出】: 許可の識別子は関所の段 3 で作られ、`RunId` の予測（D09 第9.10.2節の段 2 (g)）はその前に行う。許可の識別子を材料に入れると、予測と実際の `RunId` の照合（検査 P4F。D09 第9.10.8節）が成り立たない。したがって項目は並び（snapshot と partition）だけを持つ。同じ許可の続きのやり直し（D09 の要決定 R2-8 (b)）は同じ並びになり、同じ `RunId` を予測する（D09 仮置き R2-22 の照合のまま）。
- **研究履歴の partition は入れない**【導出】: 研究履歴の partition（研究履歴にあるウォームアップの足を含む）は、今のまま `snapshot_ref`（記録票の snapshot）から読む（D09 第9.10.3節の 8）。並びに入るのは封印の区分の partition だけである。採点の始まりを後ろにずらしたときの、消費する範囲の中のウォームアップの足（D09 第9.10.3節の 7。ずらした分も消費の対象）は、並びの partition から読む。ウォームアップの足は、研究履歴にあれば `snapshot_ref` から、消費する範囲にあれば並びから読み、それ以外からは読まない。
- **読む許可ではない**【導出】（ADR-0037 第8項、D03 §6.1）: この項目は、run が読んだ封印データを run の識別子と記録に残すための参照である。封印の partition を読ませるのは関所の最終評価の許可だけである。合成は、as-of ビュー・執行系列ビュー・`SnapshotStore.read_partition` に渡す並びをこの項目から組み立て、それが関所の許可の並びのうちその組の run が読む部分と一致することを、組ごとに検査 P2F (1) で確かめる（D09 第9.10.8節の v0.6 案の注記。PR #117 の仮置き 16。仮置き R4b-3）。
- **設定のファイルにはキーを足さない**（仮置き R4b-4）: 単一実行の設定と実験設定（D07 §18）にこの項目のキーを置かない。空でない並びを作るのは最終検証のコマンド（D09 第9.10.7節）の合成だけで、`odyssey-fx run` と `experiment run` の run は常に空である。

**v1.20 案で改める型**（2026-11-03。順 7 の換算レーン C1。第19節）:
- `RunConfig` に任意の項目「換算の snapshot」（案 `conversion_snapshot_ref: SnapshotRef | None`、既定 `None`。仮置き C1-1）を足す。`None` のときは `ConfigDigest` の材料に入れない（上の封印の並びと同じ作り方）ので、既存のすべての run の識別子は変わらない。決済通貨が口座通貨と違う run では必須、同じ run では書けば拒否する（仮置き C1-3）。
- `EvidenceKind` に値 `MARK_TO_MARKET`（時価評価の換算の根拠記録。恒等換算だけの処理点では使わない）を足す（仮置き C1-10。第19.7節）。
- `DataCapabilityReport` に換算の検査の結果の任意の項目を足す（`None` のときは run manifest に書かない。仮置き C1-11。第19.8節）。項目の名前と型は C2。
- `ConversionPolicy`・`ConversionPath`・`ConversionLeg`・`ConversionRate`（D02）・`CostEntry` は変えない（古さは記録済みの値から導く。仮置き C1-6・C1-7）。

**中間の4層（受付・執行・台帳・記録）は相互に import できないため、2つ以上の層から参照される型は置き場所を下げる**【確定】（2026-09-22 の人間の決定。PR #19。D01 §3.3 の契約 L2c）。解像度階層の適合検査の結果（`HierarchyCheckResult`）と換算経路（`ConversionPath` / `ConversionLeg`）は、執行層・台帳層だけでなく run manifest と根拠記録にも入るため `domain.policies` に置く（経路を決める規則そのものは `portfolio.conversion` に残す）。データ能力検査の報告（`DataCapabilityReport`）は run manifest と結果 DTO の項目であり、記録層はエンジンを import できないため `trace.manifest` に置く。公開フィード・執行系列・下位足・カレンダーの受け口は、使うのが `engine` でありエンジンは1つ上の `application` を import できないため、**`engine.loop` で構造を定義し `application.ports` が同じ名前で再公開する**（D01 §4 の「ポートは利用側の application が定義する」の、層順序に合わせた実現である）。予約（`RiskReservation`）が持つ審査記録への参照は、参照型（受付層の `RiskAssessmentRef`）ではなく**同じ値の識別子**（`assessment_id: EvidenceId`）とする（`domain` から受付層を参照できないため）。

`PositionContext` と `AccountContext` の2件だけが `strategy` 側に置かれる（理由は第8.4節）。`Symbol` / `Price` / `PriceOffset` / `Quantity` / `Money` / `ConversionRate` / `UtcTime` / `Interval` / `Reason` / `PhaseRank` / `PhaseSet` / `ProcessingPoint` と各 ID 型は D02、`SeriesId` / `BarKey` / `PriceBasis` / `IntegrityReport` は D03、`CompiledStrategy` / `EntryProposal` / `ManagementRequest` / `PublicationBatch` / `AdmissionNotice` / `RuntimeEventNotice` は D04・D05 が正本である。

## 4. エンジン（`engine`）

### 4.1 フェーズ集合【提案】＋【合意済み】（Q1 決定、選択肢1）

D02 §3.3 は「フェーズの具体的な一覧は `backtest.engine` が定義する」とし、`PhaseSet` の構築時に `rank` と `name` の一意性を検査する。D05 §6.1 は、取引機会の記録に押す `ProcessingPoint` のフェーズ順位を `PublicationBatch.phases.by_name(...)` で引く。**したがって本書がフェーズ名を確定させないと、D05 のランタイムは記録を組み立てられない。**

1つの判断時刻 T に属するフェーズを、因果順に次の15件（rank 0〜14）とする。`RUN_END` も `BACKTEST_PHASES` に含め、run 末尾の判断時点でだけ使う。フェーズ集合は run 全体で1つであり、判断時点ごとに変えない（D02 §3.3 の `PhaseSet` は run 内で固定される）。

| rank | 名前 | 内容 | 戦略ランタイムの関与 |
|---|---|---|---|
| 0 | `EXECUTION_BAR_COMPLETE` | 直前の執行足が終了し、その足の開始前に有効だった保護水準による内部約定を解決（第7.3節） | なし |
| 1 | `LEDGER_UPDATE` | rank 0 で確定した台帳に対する MTM（equity）の再評価と、台帳 snapshot の記録（第8.1節） | なし |
| 2 | `ORDER_EXPIRY` | `expires_at <= T` の PENDING 注文を EXPIRED にし予約を解放（第5.3節） | なし |
| 3 | `PUBLICATION` | 同じ `available_at=T` の確定足をまとめて戦略へ公開（上位 §4.3.12 の P0） | `PublicationBatch` の組み立て |
| 4 | `OPPORTUNITY_LIFECYCLE` | 取引機会の期限・失効のライフサイクル検査（上位 §4.3.14。D05 §7.2 の遷移8・11 のうち検査由来のもの）と、**待機中の評価要求の期限・追い越し・再開の検査**（v1.5。D05 §6.8・§6.10） | 第1回 `step` の内部 |
| 5 | `P1_FEATURE` | Feature の評価（上位 §4.3.12 の P1） | 第1回 `step` の内部 |
| 6 | `P2_MARKET_STATE` | MarketState の評価（P2） | 同上 |
| 7 | `P3_TRIGGER` | Trigger の評価と取引機会の生成（P3） | 同上 |
| 8 | `P4_CONFIRMATION` | 後続確認の評価（P4。段階2では起動しない） | 同上 |
| 9 | `P5_ORDER_INTENT` | 注文意図と保護水準の生成（P5） | 同上 |
| 10 | `ADMISSION` | 要求組立・全順序化・リスク審査・予約・受付（第6節） | なし |
| 11 | `EXECUTION_OPEN` | 次の執行足の始値処理: gap 保護決済 → 適格な成行注文の約定 → 新規建玉初期化 → 約定直後の緊急決済（第7.1節・第7.5節） | なし |
| 12 | `POST_FILL_EVALUATION` | 約定後の評価起動点（D05 §8）と受付結果の通知（第6.6節） | 第2回 `step` |
| 13 | `POST_FILL_ADMISSION` | rank 12 で生まれた管理要求のうち、注文になるもの（全数量決済）の要求組立・審査・予約・受付（第6.2節） | なし |
| 14 | `RUN_END` | 末尾処理（run_end の判断時点だけ。第10節） | 第3回 `step`（`is_run_end=True` の公開バッチ。Q2 決定） |

- rank 0〜2 が rank 3 より前にあるのは「終値評価より先に足内約定を反映する」【合意済み】上位 §4.7.12。
- **rank 1 は台帳を書き換えるフェーズではない**【提案】。保護水準の到達による決済は、受付と約定と損益反映を rank 0 の1つの確定単位でまとめて確定する（第4.4節の「エンジン生成の即時決済」）。したがって rank 1 に残るのは、確定後の台帳に対する含み損益の再評価（equity）と `LedgerSnapshot` の記録だけである。rank 1 でもう一度「約定を台帳へ適用する」と書くと、同じ約定を2つのフェーズで反映する読み方ができてしまう。フェーズ名 `LEDGER_UPDATE` は上位 §4.7.12 の「建玉・損益・balance・消費済み枠を更新」に対応する位置として残す。
- rank 10 が rank 9 の直後にあるのは「同時刻 close → 判断/受付 → open」【合意済み】上位 §4.7.11。
- rank 12 が rank 11 の後にあるのは D05 §8 の決定（約定処理より前に置く構成は排除済み）。D05 が本書へ委ねたのは**順位と挿す位置**だけであり、本書はそれを rank 12 として確定する。
- rank 2 が rank 11 より前にあるのは「期限処理フェーズを open 約定フェーズより前に置き、同時刻なら EXPIRED を先に確定する」【合意済み】上位 §4.7.13 B。
- rank 13 を置くのは、rank 12 の評価が返した管理要求のうち**全数量決済**が注文になるためである【提案】。受付フェーズ（rank 10）は既に過ぎており、受け口が無いとこの要求が注文にならないまま消える。rank 13 で受け付けた注文の最初の適格な始値は、rank 11 を過ぎているため**次の執行足の始値**になり、「因果順序上まだ到来していない最初の執行足の始値で約定する」【合意済み】上位 §4.7.11 を満たす。**不採用**: 次の判断時点の受付フェーズまで要求を保持する案（保持する仕組みと有効期限の起算点をもう1つ決めることになり、約定できる最初の始値は同じである）、rank 12 の中で受け付ける案（受付の処理点（`ProcessingPoint`）が評価と同じフェーズになり、判断履歴で評価と受付を区別できなくなる）。

**フェーズ名に数字を使う**【合意済み】（Q1 決定、選択肢1）。D02 §3.3 は `PhaseRank.name` を `^[A-Z_]+$` と定めており数字を許さなかったが、D05 §6.1 は `P1_FEATURE`〜`P5_ORDER_INTENT` という名前で順位を引くと書いていた。2026-09-21 の決定により**共通カーネルの名前規則を `^[A-Z][A-Z0-9_]*$` へ緩め**、上表の名前をそのまま使う。D02 §3.3 は同じ PR で改訂済み（v1.5）。上位設計書 §4.3.12 が確定した P0〜P5 という呼び方が全文書で使われており、名前に数字を残すと判断履歴（trace）のフェーズ列から因果順が名前だけで読める。**不採用**: フェーズ名から数字を除く案（D05 §6.1 の名前の列挙を改訂することになり、trace のフェーズ名から因果順が読めなくなる）、数字を英単語に置き換える案（`PHASE_ONE_FEATURE`。どの文書も改訂せずに済むが、名前が長く上位設計書の呼び方とも一致しない）。

`BACKTEST_PHASES` は `engine.phases` の定数 `PhaseSet` とし、run manifest に記録する【合意済み】D02 §3.3。

### 4.2 1つの判断時点で行うこと【提案】

`RunBacktest.run` は、公開フィードが生成するイベント列（D03 §7.1）を `available_at` 順に読み、**同じ時刻のイベントを1つの判断時点にまとめて**次を行う。

1. rank 0: 執行足の終了通知（`ExecutionBarComplete`）があれば、その足について保護水準の到達判定を行う（第7.3節）。
   - **v1.24 案（D29 実装 PR 3。スワップの計上）**: スワップを計上する run では、rank 0 の中で日替わり（取引日の終わり）ごとの付与を行う。順は「足の開始までの未処理の日替わり → 保護水準の到達判定 → 足の中の日替わり」で、完了した執行足の無い判断時点でも未処理の日替わりを済ませる（第20.2節。D29-6【決定】: 15 フェーズのまま）。計上しない run は今のまま。
2. rank 1: 1 で確定した台帳について含み損益（equity）を再評価し、`LedgerSnapshot` を1件残す（第8.1節）。約定そのものの台帳への反映は 1 の確定単位で済んでいる。
3. rank 2: `expires_at <= T` の PENDING 注文を EXPIRED にする。
4. rank 3: `available_at = T` の `Publication` と、`bar_end = T` の `ScheduledBoundary` から `PublicationBatch` を組み立てる（第4.3節）。
5. rank 4〜9: **第1回の `step(batch)`** を呼ぶ。`evaluations` と `transitions` を trace へ渡し、**`wait_events` / `validity_rechecks` / `confirmation_attempts` も同じように trace へ渡す**（段階3。第9.2節の表16・18・19）。**下記の「停止判定」に当たれば、ここで run を止める**（条件の正本は下段落。ここには写さない）。当たらなければ `proposals` と `management_requests` を 6 へ渡す。
6. **rank 10 の直前**: **5（第1回の `step`）が返した** `management_requests` のうち**保護水準の更新（`UpdateStop`）を建玉へ適用する**（第8.3節）【確定】（Q25 決定、2026-09-23、選択肢1。紙上トレース T02 §14 #5）。**第2回の `step` が返した更新はここでは扱わない**（9 で `POST_FILL_EVALUATION` に適用する）。適用の内容と `effective_from` は第8.3節のままで、**新しいフェーズは足さない**。処理点は `ADMISSION`（rank 10）であり、表12（`MANAGEMENT_APPLICATIONS`）の主キー `(position_id, at)` はそのまま使える。**同じ判断時点の決済要求との競合は、この適用より前に解決する**（決済が勝ち、更新は `SUPERSEDED_BY_EXIT` で適用しない。第8.3節）。**5 が返した全数量決済（`ClosePosition()`）は、競合を解決したあと 7（rank 10）の受付へ渡す**（第6.2節の表の「それを返した `step` の直後の受付フェーズ。第1回なら rank 10」）。第2回が返した決済だけが rank 13 へ回る（10）。段階2 では足の確定で起動する `exit` が無いため第1回から決済要求は出ないが、段階3 のトレーリングと同じ起動条件で決済を返す部品を書けるので、経路を空けておく。
7. rank 10: 要求組立から受付までを行い、`AttemptDecision` と `AdmissionNotice` を作る（第6節）。受け付けるのは **5 の `proposals`（新規エントリー）と、6 が渡した第1回の全数量決済**である（第6.2節の表）。リスク審査（第6.4節）は、6 で適用し終えた保護水準を読む。
8. rank 11: 執行系列の始値処理を行う（第7.1節）。
9. rank 12: 7 の `AdmissionNotice` と 8 で生まれた `POSITION_OPENED` の通知があれば、**第2回の `step`** を呼ぶ。**第1回と同じく `evaluations` と `transitions`、および段階3 の `wait_events` / `validity_rechecks` / `confirmation_attempts` を trace へ渡す**（第2回で出る固定リスクリワード比の評価記録と、受付通知による取引機会の終端の遷移は、ここで保存しないと表2・表3から落ちる）。**停止判定は第1回とまったく同じ**（条件の正本は下段落）で、当たれば下記の第2回の停止範囲に従う。当たらなければ、`management_requests` のうち保護水準の更新は建玉へ適用し（第8.3節）、全数量決済は rank 13 へ渡す。通知が1件もなければ呼ばない。
10. rank 13: **9（第2回の `step`）が返した** `management_requests` のうち全数量決済を要求へ組み立て、第6節と同じ手順で受け付ける（第1回が返した決済は 6 で 7 へ渡してある）。要求が1件も無ければ何もしない。
11. run_end の判断時点だけ rank 14 を行う（第10節）。**第3回の `step`** を `is_run_end=True` の公開バッチで呼び、残存する取引機会の終端（`RUN_END`）を受け取って trace へ渡す（Q2 決定、D05 §6.1 v1.1）。**第1回・第2回と同じく、`evaluations` と段階3 の3つの列（`wait_events` / `validity_rechecks` / `confirmation_attempts`）も trace へ渡す**（v1.6。独立レビューの指摘）。この `step` は残った待機中の評価要求を見送り（`Skipped`）で決着させる（第10.1節）ので、**その要求が確認評価のものなら確認試行の結末も `WAITING` から `SKIPPED` へ置き換わる**。差分を受け取らないと、正常終了した判断履歴の表18 に**決着していない試行が残る**。停止判定はこの回には当たらない（`is_run_end=True` の `step` は起動判定も評価も行わないため `Failed` も `MISSING_FAILED` も生じない。D05 §6.1）。

**停止判定（失敗は受付より前で run を止める）**【提案】。**本段落が停止判定の正本である**（v1.6 で1か所に集約した。上の手順5・手順9 はここを参照するだけで、条件を写さない）。条件を手順の側に写すと、条件を1つ足したときに片方だけ直る。

> **停止判定**: その `step` の `RuntimeStepResult` について、次のどちらかが成り立つこと。
> **(a) `evaluations` に `Failed` が1件以上ある**、**(b) `validity_rechecks` に `MISSING_FAILED` が1件以上ある**。

(a) の根拠: D05 §6.2 は、部品の失敗・`on_missing=Error` の欠損・戻り値の検査違反を `Failed(Reason(DATA_ERROR, ...))` として評価記録に残し、**以降の評価を行わずに結果を返す**と定め、「run を終了させるのはエンジンの責務」と本書へ委ねている【合意済み】。

(b) の根拠【提案】（v1.6。独立レビューの指摘。D05 §7.3 の `MISSING_FAILED` は「run を失敗させる」と定めている）: 取引機会の有効性の再検査は**評価の外側**（確認評価の直前と、注文意図を作る直前）で走るため、失敗しても評価記録（`EvaluationRecord`）は作られず、`validity_rechecks` に `ValidityRecheck(outcome=MISSING_FAILED)` が1件残るだけである。(a) だけを見ると、**発注要求まで有効であり続けることを求める束縛に `Error` を書いた宣言**（D04 §6.3 が段階2 で拒否し、D05 §7.3 の記録ができたことで段階3 で解除するもの）で、run が止まらないまま `proposals` が受付へ渡り、**失敗した判断で注文が受け付けられる**。この経路は段階3 で初めて宣言でき、テスト戦略（D08 §13.2 の未整備6）が意味論テストで通す対象でもある。`MISSING_FAILED` の `reason` は `Reason(DATA_ERROR, ...)` なので、第10.4節の実行失敗の扱いも (a) と同じである。**段階2 の挙動は変わらない**（段階2 の `validity_rechecks` は常に空である）。

停止判定に当たったとき、どちらの `step` でも共通に行うことが2つある。

1. その `RuntimeStepResult` の `evaluations` / `transitions` と、**段階3 の3つの列**（`wait_events` / `validity_rechecks` / `confirmation_attempts`）を trace へ保存する（失敗の診断を判断履歴から消さない。v1.6 で3列を明示した）。**`outputs` は保存しない**。失敗より前に出た出力は、ランタイムが `OutputSink.emit` を呼んだ時点で既に表1 へ入っている（次段落）ので、戻り値からもう一度書くと同じ `output_id` の行が二重に入り、主キーが壊れる。成功した判断時点と同じ扱いであり、失敗時に例外を置かない。
2. その `step` が返した `proposals` と `management_requests` は**一切使わない**。同じ `step` の中で失敗より前に生まれたものも使わない（どこまでが有効な判断だったかが宣言から読めないため）。**第1回で失敗したときは、手順6 が行うこと（保護水準の更新の適用と、全数量決済を受付へ渡すこと）も行わない**（管理要求を一切使わないので、適用する対象も渡す対象も無い）。

その先は、**どちらの呼び出しで失敗したかで分ける**。すでに確定した処理は巻き戻さない（第4.4節の確定単位は差し替え済みであり、シミュレーションであっても確定した約定を取り消さない【合意済み】上位 §4.7.13 A）。

| 失敗した呼び出し | 確定済みの処理 | 停止する範囲 |
|---|---|---|
| 第1回（rank 4〜9） | rank 0〜2 の内部約定・台帳更新・期限切れ | **手順6（保護水準の更新の適用と決済要求の引き渡し）と rank 10 以降をすべて実行しない**（更新の適用・受付・始値処理・第2回の `step`・rank 13） |
| 第2回（rank 12） | rank 0〜2 に加え、rank 10 の受付と rank 11 の約定 | rank 13 を実行しない。保護水準の更新も適用しない |

どちらの場合も、その判断時点で止めて第10.4節の実行失敗として扱う（未約定注文を `CANCELED` / `DATA_ERROR`、`status = FAILED_DATA_ERROR`）。第2回で失敗した建玉は**初期の利確を持たないまま**残るが、その状態のまま最終 snapshot に保存し、架空の利確水準を埋めない。

**不採用**: 失敗した使用箇所だけを飛ばして続ける案（D05 が「以降の評価を行わない」と決めた範囲をエンジンが広げ直すことになる）、判断時点の末尾まで進めてから止める案（失敗後に受け付けた注文が約定し、失敗した run の成果物に取引が含まれる）。

**出力記録（`OutputRecord`）は `OutputSink` から受け取った分だけを表1へ書き、`RuntimeStepResult.outputs` を再送しない**【提案】。D05 §6.2 の手順7 はランタイム自身が `OutputSink.emit` を呼んでから結果を返すと定めており【合意済み】、戻り値をもう一度書き出すと同じ `output_id` の行が二重に入り、主キーが重複して出力件数が水増しになる。エンジンは `OutputSink` の実装（D01 §4）として受け取った時点で表1へ書き、戻り値の `outputs` は後続の処理と件数の検算にだけ使う。

**公開も足の終了も無い判断時点では `step` を呼ばない**【確定】（2026-09-22 の人間の決定。PR #19）。執行足の始値だけが来る判断時点（rank 11 しか仕事が無い時点）では、`PublicationBatch` に入れるものが `available_bars` も `scheduled_closes` も無く、部品が読むものが1つも無い。それでも呼ぶと、入力の無い評価記録と空の `step` の呼び出しが判断時点の数だけ判断履歴に並び、「評価を見送った」（`Skipped`）と「そもそも渡すものが無かった」を読む側が区別できなくなる。**不採用**: 空のバッチで毎回呼ぶ案（上記のとおり記録が読めなくなる。D05 §6.1 は空のバッチを拒まないので実行はできるが、意味が無い）。

**戦略ランタイムを1つの判断時点で最大2回（run_end では最大3回）呼ぶ**【提案】。D05 §6.1 は同じ `batch_id` での再呼び出しを `KernelValueError` で拒むため、2回目・3回目は**新しい `EventId` を持つ別の `PublicationBatch`** として渡す。3回とも `decision_time` は同じ T、`phases` は `BACKTEST_PHASES` である。

| 呼び出し | フェーズ | `available_bars` / `scheduled_closes` | `runtime_events` / `admissions` | `is_run_end` |
|---|---|---|---|---|
| 第1回 | rank 4〜9 | その判断時点の公開と足の終了（第4.3節） | 空 | `False` |
| 第2回 | rank 12 | 空 | 受付結果の通知と `POSITION_OPENED` の通知 | `False` |
| 第3回（run_end のみ） | rank 14 | 空 | 空 | `True` |

`RuntimeEventNotice(POSITION_OPENED, position_id, opportunity_id)` の `opportunity_id` は、**約定した注文の `EntryRequest.opportunity_id`**（`AcceptedOrder.attempt_id` から表4 の要求を辿って得る）とする【提案】。同じ判断時点の rank 10 で受け付けた通知によって、その取引機会は既に `FULFILLED_BY_ORDER_ACCEPTANCE` で終端しているが（D05 §7.2 の遷移5）、通知はどの機会から生まれた建玉かを判断履歴に残すためのものであり、機会の状態を再び変えない。終端済みの機会の識別子を入れることが、D05 §6.2 の「終端した取引機会のイベントは下流へ配送しない」に反しないのは、そこで配送を禁じているのが**取引機会の `EVENT` 出力**であり、実行時イベントの通知ではないためである。エンジン生成の決済による建玉終了には対応する機会が無いが、`POSITION_OPENED` 以外の実行時イベントは段階2では配送しない（第12節）。**不採用**: 受付結果を次の判断時点まで持ち越す案（取引機会が `ORDER_PENDING` のまま次の足へ渡り、同時保持上限の数え方が判断時点をまたいで変わる）、受付結果用に別のポート操作を足す案（D05 §6.1 の `StrategyRuntime` は `step` 1操作であり、入口が2つになると呼び出し順の規則がもう1本要る）。

### 4.3 公開イベントから `PublicationBatch` への変換【提案】

`strategy` は `marketdata.application` を参照できない【合意済み】D01 §3.2（契約 F2・F6）。そこでエンジンが D03 §7.1 のイベントを D05 §6.1 の型へ変換する。

| D03 のイベント | `PublicationBatch` の項目 | 変換規則 |
|---|---|---|
| `Publication(series, bar_key, available_at)` | `available_bars` | `available_at = T` のものを `bar_key` の列にする。並びは D03 §7.1 の系列順（`(symbol, 名目長の降順, basis)`）に従う |
| `ScheduledBoundary(series, bar_key, bar_end)` | `scheduled_closes` | `bar_end = T` のものを `BarClosure(bar_key, interval)` にする。`interval` は `TimeframeDefinition.expected_interval`（D03 §3.2）が返す**実際の区間**で、名目の長さから再計算しない |
| `ExecutionOpen` / `ExecutionBarComplete` | 渡さない | 執行モデルだけが消費する【合意済み】D03 §7.3 |

`BarClosure.interval` に実際の区間を入れるのは、夏時間の切替日や短縮セッションで区間が名目と異なり、取引機会の対象区間（`signal_interval`）がそこから決まるためである【合意済み】D05 §6.1。

`batch_id` は `IdAllocator.next(EventId)` で採番する。再配送される同一通知は同じ `EventId` を持つ【合意済み】ADR-0006。

**`batch_id` は判断履歴に記録しない**【確定】（v1.11、2026-09-25 の人間の決定。R1-D06-1。いまの実装どおり）。役目は、戦略ランタイムが同じ値での2度目の呼び出しを実行時に拒むこと（D05 §6.1）だけであり、二重呼び出しはその検査で止まる。バッチそのものは処理点（判断時刻・フェーズ・通し番号）で既に特定できる。`batch_id` は注文イベントと同じ採番列（`EventId`）から取るので、**表8 の `event_id` には欠番が出る**。欠番は記録の欠落ではなく、公開バッチに使った番号である。**不採用**: 表20（公開記録）に列を足す案、公開バッチ専用の表を足す案（どちらも読む側がいない）。

### 4.4 原子性と冪等性【提案】

「審査・予約・受付を不可分に確定する」【合意済み】上位 §4.7.4・全体計画 §5.4.2 を、frozen dataclass の設計で実現する方法を決める。

- **戦略ランタイムが返した記録の処理点は、エンジンの時計で番号を振り直す**【確定】（v1.3。D02 §3.3）。ランタイムは自分の `step` の中で 0 から数えるため、そのまま残すと、エンジンが同じフェーズで刻んだ記録（受付の判断・保護水準の適用・台帳 snapshot・末尾の取消）と `(時刻, フェーズ, 通し番号)` が重なり、判断履歴を処理点の順に読み直したときにどちらが先だったのかが決まらない。フェーズはランタイムが選んだものをそのまま使い、**番号だけ**をエンジンの採番列へ載せ替える。対象は取引機会の遷移（`OpportunityTransition.at`）で、これが段階2で処理点を持つ唯一のランタイム側の記録である。**段階3 では待機の出来事（`WaitEvent.at`）と取引機会の有効性の再検査（`ValidityRecheck.at`）も対象に入る**（v1.5。D05 §6.8・§7.3 が `RuntimeStepResult` に2つの列を足したため）。待機の開始・入力の到着・再開・期限到達・追い越しと、再検査の結果は、いずれもランタイムが `step` の中で刻む処理点であり、取引機会の遷移と同じ理由で番号を振り直さないとエンジン側の記録と順序が決まらない。フェーズはランタイムが選んだものをそのまま使う規則も同じである。
  **振り直す順は、ランタイムが刻んだ `(フェーズ順位, 通し番号)` の順である**【確定】（v1.8、2026-09-25 の人間の承認。PR #35 の仮置き6）。エンジンは1回の `step` が返した遷移・待機の出来事・再検査の3列を1本に合わせ、ランタイムが刻んだ処理点の `(phase.rank, sequence)` で並べてから、その順にエンジンの採番列へ載せ替える。D05 §6.6 はこの3つの記録に `step` 内の1本の通し番号を共有させており、列ごとに順に載せ替えると、その前後関係（例: 同じ `step` の待機の出来事と遷移のどちらが先か）が判断履歴から失われるためである。
- 台帳の現在状態は `AccountLedger` 1つの**不変値**で表し、エンジンは可変参照を1つだけ持つ（第1節の例外）。
- **受付済み注文の本体（`AcceptedOrder`）も台帳が持つ**【提案】。受付と候補の始値は別の判断時点になりうるため（`entry_delay_bars=1`、遅延シナリオ、期限が次の足に及ぶ場合）、約定の時点で数量・期限・固定した候補（`ExecutionCommitment.eligibility`）・エントリー条件を引けなければならない。`OrderState` だけではこれらを復元できず、`TraceSink` は書き出し専用（第9.1節）で検索元にならない。終端した注文は `order_states` に残したまま `orders` から外さず、run 中は保持する（第9.1節の書き出しと台帳は別物）。
- **確定単位**は「検査 → 新しい `AccountLedger` の組み立て → 参照の差し替え」の3段で行い、差し替えが起きるまで外へ公開しない。差し替えは1文であり、途中まで更新した状態は観測できない。
- 1つの確定単位に含めるものを次のとおり固定する。`processed_event_ids` への追加を同じ単位に含めるのが冪等性の実装である【合意済み】上位 §4.7.13 A。

各確定単位は `OrderEvent` そのものを含める【提案】。第5.1節は `OrderEvent` の列から `OrderState` を投影すると定めており、識別子だけを残すと `from_status` / `to_status` / 処理点 / 理由 / `fill_id` を復元できず、表8（`ORDER_EVENTS`）と注文状態が食い違う。

**v1.24 案（D29 実装 PR 3。スワップの計上）**: スワップを計上する run では、決済約定の確定単位（下の表の決済約定・エンジン生成の即時決済）で、その建玉のスワップの付与の累計を確定損益に足して `balance` へ入れる（第20.3節。D29-5【決定】）。付与そのものは `balance` を変えないので、新しい確定単位は足さない。

| 確定単位 | 含める変更 |
|---|---|
| **エントリーの受付**（第6.5節） | `OrderRequest` ／ `AttemptDecision` ／ `AcceptedOrder` ／ `OrderEvent(None → PENDING)` ＋ そこから投影した `OrderState` ／ `RiskReservation` ＋ `ReservationState(HELD)` ／ `processed_event_ids` への `event_id` の追加 |
| **決済の受付**（第6.5節） | `OrderRequest` ／ `AttemptDecision`（`assessment_ref` は `None`）／ `AcceptedOrder`（`AcceptedCloseTerms`）／ `OrderEvent(None → PENDING)` ＋ `OrderState` ／ `processed_event_ids` への追加。**予約は作らない**（`AcceptedCloseTerms` は予約 ID を持たず、決済は新規予約を作らない【合意済み】上位 §4.7.15 B）。既存建玉の割当は決済の約定まで保持する |
| エントリー約定（第7.1節） | `FillRecord` ／ `Position`（作成、初期損切り有効化）／ `OrderEvent(PENDING → FILLED, fill_id)` ＋ `OrderState` ／ `ReservationState(TRANSFERRED)` ＋ `PositionRiskAllocation` ／ `RiskMeasurement` ／ `processed_event_ids` への追加 |
| 決済約定（第7.3節） | `FillRecord` ／ `Position`（終了）／ `OrderEvent(PENDING → FILLED, fill_id)` ＋ `OrderState` ／ 実現損益・費用・balance ／ `PositionRiskAllocation`（解放）／ `processed_event_ids` への追加 |
| **エンジン生成の即時決済**（第7.3節・第7.5節） | 上の「決済の受付」と「決済約定」を**1つの差し替えにまとめる**。`OrderRequest` ／ `AttemptDecision` ／ `AcceptedOrder`（`eligibility` は `ProtectionHit` または `ImmediateAfterFill`）／ `OrderEvent(None → PENDING)` と `OrderEvent(PENDING → FILLED, fill_id)` の2件 ／ `FillRecord` ／ `Position`（終了）／ 実現損益・費用・balance ／ `PositionRiskAllocation`（解放）／ `processed_event_ids` への追加 |
| 終端（期限・取消） | `OrderEvent(PENDING → EXPIRED \| CANCELED, reason)` ＋ そこから投影した `OrderState`（`terminal_reason` を含む）／ `ReservationState(RELEASED)` ／ `processed_event_ids` への追加 |

- **エンジンが生成する即時決済は、受付と約定を1つの確定単位にまとめる**【提案】。保護水準の到達（第7.3節）と約定直後の緊急決済（第7.5節）は候補の始値を待たず、受付と約定が同じ処理点で確定する【合意済み】上位 §4.7.15 B。受付の単位と約定の単位を順に適用すると、その間で失敗したときに「即時に約定するはずのエンジン注文が `PENDING` のまま残る」状態が保存されてしまう。
- 受付前拒否は台帳を変えない。`OrderRequest` と `AttemptRejected` を trace へ残す【合意済み】上位 §4.7.15 A（「受付前拒否もこの記録に紐付く」）。**`RiskAssessment` を残すのは、第6.4節の手順3（参照価格の固定）まで到達した試行だけ**とする【提案】。期限内に候補が無い（`NO_CANDIDATE`）・末尾（`RUN_END`）・週末持ち越し禁止（`CARRY_NOT_ALLOWED`）・参照価格が取れない（`DATA_ERROR`）・残高が非正（`RISK`、手順1）のように手順3 より前で終わる拒否では、`ReferenceQuote` も予算も存在しないため、行を作れば架空の値を書くことになる。その場合 `AttemptRejected.assessment_ref` は `None` とし、拒否の理由は `Reason` だけが持つ。**手順3 以降で拒否した場合は行を作り**、到達しなかった手順の項目を `None`、`reached_step` に到達した手順の番号を入れる（第6.4節の手順8）。
- 同じ `event_id` が2度来たら、`processed_event_ids` に含まれることを見て**何もしない**（確定単位を実行しない）。異なる `event_id` で同じ終端効果を要求されたら、注文状態の検査（終端状態からの遷移は表に無い）で拒否する【合意済み】上位 §4.7.13 A。
  - **【2026-12-31 注記】** 「何もしない」を行うのは**呼ぶ側**で、`AccountLedger.has_processed` を見て確定単位を組み立てずに飛ばす。台帳の側（`AccountLedger.committed`）は、処理済みの `event_id` を渡されたら `KernelValueError` を送出する（黙って飛ばすと、呼ぶ側の誤りが見えないため）。今のエンジンは毎回新しい `event_id` を採番し、イベントを再配送する経路が無いので、呼ぶ側の確認はまだ 1 か所も無い。再配送の経路を足す PR が入れる。第5.1.1節・第8.1.1節の「再配送」の列も、この読み方とする。決定（2026-12-31、人間）。
- 確定単位の内部で検査に失敗した場合は、**差し替えを行わず** run を失敗させ、直前の整合状態と失敗診断を保存する【合意済み】上位 §4.7.13 A・C。部分的に約定した状態で継続しない。
  - **【2026-12-31 注記】** 今の実装は、差し替えを行わずに**例外（`KernelValueError`）で止まり、run の成果物（判断履歴・run manifest・結果）を 1 つも書かない**。直前の整合状態と失敗診断は保存しない。台帳の不変条件の破れだけでなく、値の型の検査の例外でも同じ止まり方になる。エンジンが実行失敗として扱うデータの不整合（第10.4節）は、今までどおり成果物に残る。**上の文の決まり（保存する）は変えず、直前の整合状態と失敗の理由の保存を、別の PR で実装する**（決定。2026-12-31、人間）。その PR が入るまでは、本注記が今の動きである。
  - **【2027-01-01 注記】** 上の注記の「別の PR」で、直前の整合状態と失敗の理由の保存を実装した。元の決まりは、最終検証の run に当てない部分（9）のほかは変えていない。下の 1〜11 は、2027-01-01 に人間が決定した。
    1. **run の結末**: `RunStatus` に値を足さない。不変条件の破れはプログラムの誤りなので、run は今までどおり**例外（`KernelValueError`）で終わり**、画面の「失敗: …」の行と終了コード 1 は変わらない。`FAILED_DATA_ERROR`（データの不整合。第10.4節）とも呼ばない。結末の値にして結果を返すと、探索がその run を「失敗した試行」として記録して先へ進み、プログラムの誤りが見えなくなるためである。
    2. **判断履歴**: 書かない。落ちた単位の途中の行（要求・根拠記録など）が混じり、直前の台帳と合わないためである。保存するのは直前の台帳の全体（注文・建玉・割当・予約とその状態・`balance`・処理済みの `event_id`）、最後に時価評価した資産とその処理点、スワップの付与の累計である。
    3. **混ざらない印**: 結果（`result.json`）・run manifest・判断履歴の**どれも書かない**ことを印にする。読む側（評価・探索の再利用・採用の審査）は、この 3 つが無い run を今までも「読めない」として扱う。読めない理由の文に、失敗診断のファイルの名前を添える。`runs/<run_id>/` が残るので、**同じ `run_id` の再実行は、既にある成果物として拒否される**（第9.1節・第10.6節、D07 §19.6 の今の決まりのまま）。コードを直せば `CodeDigest` が変わり、別の `run_id` になる。AWS の計算機では `runs/<run_id>/` に上げない（下の 8）ので、同じコードの再実行は計算まで進む。
    4. **受ける範囲**: 確定単位に入れる記録（要求・注文・約定・建玉・残高など）を作り始めてから台帳を差し替えるまでの間に出た `KernelValueError` だけを、確定単位の検査の失敗とする。値の型の検査の例外も、この間に出た物は含む。確定単位の外（差し替えが済んだ後に、記録の行を出す所を含む）で出た `KernelValueError` と、ほかの例外では、今までどおり何も書かない。差し替えの後を含めると、保存する「直前の台帳」が実際の台帳とずれるためである。どの場合も、同じ例外をそのまま送出し直す。
    5. **ファイル**: `runs/<run_id>/failed_unit.<NNN>.json`（番号は 001 から）。前からあるファイルは消さず、上書きもしない。`--replace` の run が落ちたときも、前の成果物はそのまま残る。中身は、run の識別の群（第9.3節）、単位の種類（`commit_unit`）、例外の型の名前（`error_type`）、例外が通った場所（`error_frames`。モジュール・関数・行番号）、値を書かなかった印（`values_withheld`。9）と、run 区間（`run_interval`）、`failure`（始めた処理点・例外の文。実行失敗の後始末の途中で落ちたときは、元の `Reason` も）、`state_before`（2 の状態。列の名前と書き方は第9.1節の表と同じ）である。後ろの 3 つは、9 の run では書かない。
    6. **保護水準の差し替え**（第8.3節）は下の表に無いが、台帳を差し替える処理なので同じに扱う。
    7. **保存できなかったとき**: 元の例外をそのまま届け、保存できなかった理由（例外の型の名前と、OS の理由の文だけ）を例外に書き添える。保存できたときは、保存先を書き添える。書き添えは、**例外がコマンドまで届く経路では**画面の「失敗: …」の次の行に出る。採用の審査は例外を型の名前に置き換えて先へ進むので、書き添えだけを「注意」の行に出す（審査の記録には入れない）。最終検証は、今までどおり型の名前だけを出し、保存先は出さない（ファイルは `runs/<run_id>/` にある）。
    8. **AWS の計算機の run**: 失敗診断を仕事の保存先 `jobs/<id>/failed_units/` に残し、`runs/<run_id>/` には上げない（D37 第5.2.1節の 2027-01-01 の注記）。
    9. **封印の期間（2024 年以降）を読みうる run**【2027-01-01 に人間が決定】: **上の「直前の整合状態を保存する」は、最終検証の run では当てない。** 値を除き、止まった場所だけを残す。書くのは、run の識別の群・単位の種類・例外の型の名前・通った場所だけで、`values_withheld` を真にする。残高・建玉・注文・例外の文・元の `Reason`・処理点の時刻・run 区間は書かない。前は最終検証の run が落ちても何も残らず、画面にも例外の型の名前しか出ないので、値を書くと、封印の期間の値が入る保存先が新しく増えるためである。値を書くのは、封印の partition の並び（`RunConfig.sealed_reads`）が空で、かつ run 区間が 2024-01-01T00:00Z までに終わる run だけである（どちらかでも言えなければ書かない）。
    10. **AWS の計算機で落ちたときの、本当の保存先の知らせ**: 書き添えが指す `runs/<run_id>/` は計算機と一緒に消えるので、計算機の係が `time.log` に `failed commit unit diagnostics: jobs/<id>/failed_units/…` の 1 行を足す。`time.log` は版のディレクトリ（ほかの種類の仕事では `jobs/<id>/records/`）に反映される。`done.json` の形は変えない。
    11. **モジュールと口**: 型は `trace.failed_unit` に置き、保存は `ResultWriter` の操作 `write_failed_unit` にする（第2節の 2027-01-01 の注記）。
- 採番順は `ProcessingPoint` の順に一致させる【合意済み】D02 §7.3。同一入力の再実行で同じ ID 列・同じ trace になることを再現性テストで検証する。段階2の許容誤差は**完全一致**とする【提案】（Decimal 演算と決定論的採番だけで構成され、浮動小数の非決定性が入らないため）。**不採用**: 金額に許容誤差を置く案（段階2で誤差が出るなら原因は非決定性であり、閾値で隠すべきではない）。

## 5. 注文（`domain.orders`）

### 5.1 注文の状態機械【提案】

受付済み注文の状態は `PENDING` / `FILLED` / `CANCELED` / `EXPIRED` の4つ【合意済み】上位 §4.7.13 A。受付前の拒否は発注試行の終端であり、注文を作らない。遷移は次の6本ですべてである。

| # | 遷移 | 発火条件 | フェーズ | 記録する理由 | 段階 |
|---|---|---|---|---|---|
| 1 | （受付）→ `PENDING` | 審査を通過し数量が確定し、エントリーなら予約を確保した | `ADMISSION` | なし（受付は `AttemptAccepted` に記録） | 2 |
| 2 | `PENDING` → `FILLED` | 適格な始値、または保護水準の到達で約定した | `EXECUTION_OPEN` ／ `EXECUTION_BAR_COMPLETE` | なし（決済の契機は `CloseCause`） | 2 |
| 3 | `PENDING` → `EXPIRED` | `expires_at <= T` | `ORDER_EXPIRY` | `EXPIRED` | 2 |
| 4 | `PENDING` → `CANCELED` | run 末尾に残った | `RUN_END` | `RUN_END` | 2 |
| 5 | `PENDING` → `CANCELED` | 実行中のデータ不整合で run が失敗した | 失敗を検出したフェーズ | `DATA_ERROR` | 2 |
| 6 | `PENDING` → `CANCELED` | 対象建玉が先に閉じた決済注文 | `EXECUTION_OPEN` ／ `EXECUTION_BAR_COMPLETE` | `POSITION_CLOSED` | 2（戦略が決済要求を出したときだけ） |

- **遷移3（期限切れ）は、段階2ではどの実行ポリシーの設定でも発生しない**【提案】。受付時に「期限内に候補の始値があること」を検査したうえで候補を固定するため（第5.3節）、受付が成立した時点で `open_time < expires_at` が成り立っている。候補の始値の時刻には必ず判断時点があり（D03 §7.1 の `ExecutionOpen`）、その時点では rank 2 の判定 `expires_at <= T` が成り立たないまま rank 11 で約定する。候補足が実際には無ければ実行失敗（`DATA_ERROR`、遷移5）になる。有効時間を短くしても、候補が期限外になって**受付前拒否**（`NO_CANDIDATE`）になるだけで、注文が作られないため期限切れも起きない（[T01](../traces/T01_paper_trace.md) 経路6 の表）。
  - したがって**段階2の意味論テストは、受付を経由せずに `AcceptedOrder` を直接組み立てて状態機械だけを検証する単体テスト**として書く。実行の中で期限切れが起きるようになるのは、価格条件を待つ注文（指値・逆指値）を入れる段階6（第12節）である。「検証戦略 A では通常発生しない」とだけ書くと、どう検証すればよいか分からない遷移が表に残る。
- **遷移4（末尾の取消）が起きるのは、約定後の受付（rank 13）で受け付けた決済注文の候補の始値が run_end と一致した場合だけ**である【提案】。理由と、候補が run_end 以降になる注文を受け付ける規則（Q11 決定、選択肢1）は第5.3節に書く。
- **【2026-12-31 注記】** 遷移6 の取消は、エンジン生成の決済（保護水準の到達・始値の gap）の確定単位のすぐ後に、**決済と同じフェーズ**で行う。`PositionClosedDetail.closed_at` に入れるのは、取消の処理点である（前から同じ。決済の処理点は約定の記録から読む）。同じ始値で別の決済注文が先に約定した場合は、待っていた注文の番が来た rank 11 で取り消す。決定（2026-12-31、人間）。
- 現在状態は `AcceptedOrder` を書き換えず、`OrderEvent` の列から `OrderState` へ投影する【合意済み】上位 §4.7.15 B。
- 終端状態からの遷移は表に無い。終端済みの注文への遷移要求は `KernelValueError` で拒否する【提案】（D05 §7.2 の取引機会と同じ扱いに揃える）。
- `ACCEPTED` は状態ではなく受付イベントであり、直後の状態は `PENDING`【合意済み】上位 §4.7.13 A。
- エントリー・戦略の決済要求・エンジンの緊急決済・保護水準の到達による決済は、**すべて同じ状態機械を通す**【合意済み】上位 §4.7.13 A。約定できる時点と会計処理だけが目的によって異なる。
- 遷移6の `POSITION_CLOSED` は D02 §8.1 に登録済みの語である【合意済み】。

#### 5.1.1 状態×出来事表（必須表。R1）

上の遷移表（遷移1〜6）を正本とし、それを状態×出来事に並べ替えて、**遷移表に無い組み合わせ**を本文の根拠つきで埋めたものである（[全体計画書](fx_research_platform_overall_plan.md) §8.5 の表2）。本表は規則を足さない。本文と食い違えば本文の節を正本として本表を直す。受付前の発注試行（注文がまだ無い状態）は「生成前」の行で扱う。`PENDING` はエントリー注文と決済注文で届く出来事が違うため2行に分ける。3つの終端状態は、どの出来事についても同じ扱いなので1行にまとめる。

| 状態 ＼ 出来事 | 1. 受付の審査を通過（rank 10・13） | 2. 受付前拒否 | 3. エンジン生成の即時決済（保護水準の到達 rank 0、始値の gap・緊急決済 rank 11）で対象建玉が閉じる | 4. 固定した候補の始値が来る（rank 11） | 5. 期限到達 `expires_at <= T`（rank 2） | 6. 予定の始値を過ぎても実データに候補足が無い（判断時点の先頭の検査） | 7. その他の実行中のデータ不整合で run が失敗 | 8. run_end の末尾処理（rank 14 の手順5） | 9. 同じ `event_id` の再配送 |
|---|---|---|---|---|---|---|---|---|---|
| 生成前（発注試行） | → `PENDING`（遷移1。`AttemptAccepted`。§5.1・§6.5）。エンジン生成の決済は出来事3 の列 | 変化なし: 注文も予約も作らず、`OrderRequest` と `AttemptRejected` だけを残す（§4.4・§5.2） | → `PENDING` → `FILLED` を1つの確定単位で行う（遷移1・2。§4.4 の「エンジン生成の即時決済」・§6.2） | 到達しない: 候補の始値は受付時に注文へ固定されるもので、注文の無い試行には届かない（§7.1） | 到達しない: 期限は受付時刻から計算され、注文が無ければ存在しない（§5.3） | 到達しない: 検査の対象は `PENDING` の注文だけ（§10.4） | 到達しない: 取り消す対象は未約定注文だけ（§10.4） | 到達しない: 手順5 の対象は残った受付済み `PENDING` だけ。末尾の新しい要求は手順4 で受付前拒否（`RUN_END`）になる（§10.1） | 変化なし: `processed_event_ids` に含まれていれば確定単位を実行しない（§4.4） |
| `PENDING`（エントリー注文） | 到達しない: 受付は常に新しい注文を生成前から作り、同じ `attempt_id` で再試行しない（§5.2・§6.1） | 到達しない: 同左（拒否は発注試行の終端で、既存の注文に届かない。§5.2） | 到達しない: 1建玉の制限は未約定のエントリー注文による枠の占有を含み、エントリー注文と開いた建玉は同時に存在しない（§8.2） | → `FILLED`（遷移2。予約は `TRANSFERRED`、建玉を作る。§4.4・§7.1） | → `EXPIRED`（遷移3。理由 `EXPIRED`、予約を解放。§5.1・§5.3）。段階2 の実行ポリシーでは発生しない（§5.1） | → `CANCELED`（遷移5。理由 `DATA_ERROR`。期限切れより前に検査して run を失敗させる。§10.4） | → `CANCELED`（遷移5。理由 `DATA_ERROR`、予約を解放。§10.4） | → `CANCELED`（遷移4。理由 `RUN_END`、予約を解放。§10.1 の手順5）。段階2 の既定値（`entry_delay_bars=0`）ではエントリー注文は同じ判断時点で約定するため起きない（§5.3） | 変化なし（§4.4） |
| `PENDING`（戦略の決済注文。rank 10・13 で受付） | 到達しない: 生成前の行と同じ理由（§5.2） | 到達しない: 同左（§5.2） | → `CANCELED`（遷移6。理由 `POSITION_CLOSED`。対象建玉が先に閉じた決済注文。§5.1） | → `FILLED`（遷移2。建玉を終える。§4.4・§7.1） | → `EXPIRED`（遷移3。§5.1・§5.3）。段階2 では発生しない（§5.1） | → `CANCELED`（遷移5。`DATA_ERROR`。§10.4） | → `CANCELED`（遷移5。`DATA_ERROR`。§10.4） | → `CANCELED`（遷移4。`RUN_END`。rank 13 で受け付けた決済注文の候補が run_end と一致した場合。§5.1・§5.3・§10.1） | 変化なし（§4.4） |
| `FILLED` / `CANCELED` / `EXPIRED`（終端） | 到達しない: 生成前の行と同じ理由（§5.2） | 到達しない: 同左（§5.2） | 変化なし: 閉じる建玉の決済は新しい注文として作る（§4.4）。終端した注文には作用しない | 拒否: 終端状態からの遷移は無く、遷移要求は `KernelValueError`（§5.1・§4.4） | 変化なし: 対象は `PENDING` の注文だけ（§4.1 の rank 2・§4.2 の手順3） | 変化なし: 対象は `PENDING` の注文だけ（§10.4） | 変化なし: 対象は未約定注文だけ（§10.4） | 変化なし: 対象は残った受付済み `PENDING` だけ（§10.1 の手順5） | 変化なし（§4.4）。異なる `event_id` で同じ終端効果を求められた場合は拒否（`KernelValueError`。§4.4） |

### 5.2 発注試行と受付前拒否【提案】

- `AttemptId` は要求組立で採番し、1つの `OrderRequest` に1つ対応する【合意済み】上位 §4.7.15 A。
- 拒否は `AttemptRejected(attempt_id, reason, assessment_ref)` として記録し、注文も予約も作らない。同じ `attempt_id` で再試行しない【合意済み】同節。
- 段階2で使う拒否の理由コードは `RISK` / `NO_CANDIDATE` / `RUN_END` / `DATA_ERROR` / `CARRY_NOT_ALLOWED` / **`PROTECTION_INVALID`** の6件である【合意済み】D02 §8.1。最後の1件は**保護水準の妥当性違反**（買いの損切りが判断時の売却側価格以上など、上位 §4.7.9 B）のために 2026-09-21 の Q6 決定（選択肢1）で加えた語で、上位設計書 §4.7.14 と D02 §8.1 を同じ PR で改訂済みである。損切りの向きの違反は戦略の宣言の誤りであり、口座のリスク上限の違反（`RISK`）と原因も対処も違うため集計で分ける。**不採用**: `RISK` に畳んで詳細で区別する案（リスク上限の違反率に設計ミスが混ざる）、`DATA_ERROR` を使う案（データの問題と宣言の問題が区別できなくなる）。
- **6件のうち、検証戦略 A の宣言から実行中に起きるのは3件だけ**である【提案】（[T01](../traces/T01_paper_trace.md) 経路4〜8）。残り3件は単体テストで検証する。これを書かないと、意味論テストで再現できない理由コードが表に残る。

| 理由コード | 検証戦略 A の実行で起きるか | 検証の仕方 |
|---|---|---|
| `RISK` | 起きる（建玉枠に当たる2件目のエントリー） | 意味論テスト |
| `CARRY_NOT_ALLOWED` | 起きる（週の終わりの判断時点） | 意味論テスト |
| `RUN_END` | 起きる（末尾の判断時点） | 意味論テスト |
| `NO_CANDIDATE` | **T01 の8経路では代表理由として現れない**。`entry_delay_bars=0` では候補が判断時点と同じ執行足の始値になり、有効時間20分の内側に必ず入る。週末境界では成立するが、そこでは `CARRY_NOT_ALLOWED` が代表理由になる（下の順位表）。**平日の休場（祝日・短縮セッション）をまたいで候補が有効時間の外になる場合はこれが代表理由**になる（第5.3節。週末だけが `CARRY_NOT_ALLOWED`） | 単体テスト（`entry_delay_bars=1` と短い有効時間を与えた受付） |
| `PROTECTION_INVALID` | **起きる**。損切りは評価系列（1時間足）の安値から作られ、妥当性の検査は執行系列（15分足）の終値と比べる。両者は**別々の入力ファイル**であり、1時間足は15分足から集約していない（D03 §2・§5.1）。同じ時刻の終値が一致する保証は無く、食い違って損切りが執行系列の終値以上になれば発生する | 意味論テスト（2系列の終値を意図的にずらした人工データ）＋ 単体テスト |
| `DATA_ERROR` | 起きない。参照価格は直前に完了した執行足から引け、執行足が欠けていればそれは実行失敗になる（第10.4節） | 単体テスト |

- **同じ試行に2つ以上の拒否理由が同時に成立したときの代表理由**を次の順で決める【提案】。上位 §4.7.14 は「複数理由が成立した場合の代表理由と診断一覧の扱い」を後続の具体化に委ねており、T01 で週末持ち越し禁止と候補なしが同時成立する経路が見つかったため（[T01](../traces/T01_paper_trace.md) 経路7）ここで固定する。

| 順位 | 理由コード | 先に判定する理由 |
|---|---|---|
| 1 | `RUN_END` | 末尾では他の検査の結果によらず受け付けない【合意済み】上位 §4.7.13 F（「run_end で新たに受付を試みた場合は `NO_CANDIDATE` へ丸めず `RUN_END` を記録する」） |
| 2 | `CARRY_NOT_ALLOWED` | 週末持ち越し禁止は「有効時間を長くしても回避できない」規則であり【合意済み】上位 §4.7.13 B、有効時間の問題（`NO_CANDIDATE`）へ丸めると設定を延ばせば通ると読めてしまう |
| 3 | `NO_CANDIDATE` | 期限内に候補の始値が無い |
| 4 | `PROTECTION_INVALID` | 保護水準の妥当性（第6.4節の手順4） |
| 5 | `RISK` | 予算・数量・同時保持枠（第6.4節の手順1〜7） |
| — | `DATA_ERROR` | 上のどの判定も行えない（参照価格が取れないなど）ときにだけ使う |

代表理由は `AttemptRejected.reason` に1件だけ入れ、同時に成立した他の検査の結果は `RiskAssessment.checks`（審査に入れた場合）と表15 の根拠記録に残す。**不採用**: 理由を複数持てる形にする案（D02 §8.2 の `Reason` は1コードであり、集計の主キーが2つになる）。

**【2026-12-31 注記】** 順位5 の `RISK` のうち、**第6.4節の手順1（残高が非正）だけは例外で、順位3 の次、`PROTECTION_INVALID` と `DATA_ERROR` より先に判定する**。残高だけで決まり、参照価格も保護水準も見ない検査だからである（第4.4節・第6.4節の手順1 と同じ。コードは前からこの順）。残高が非正で保護水準も不正なら、代表理由は `RISK` になる。決定（2026-12-31、人間）。

- 受付前拒否は取引機会側の `ORDER_ATTEMPT_REJECTED` で終端させる【合意済み】D05 §7.2 の遷移6。エンジンは `AdmissionNotice(accepted=False, reason=...)` を返すだけで、機会の状態は変えない（第6.6節）。

### 5.3 有効期限と候補 open【提案】

- `expires_at = accepted_at.time + valid_for`（UTC 絶対時刻）【合意済み】上位 §4.7.13 B。`valid_for` は `ExecutionPolicy` の `entry_valid_for` / `close_valid_for` から取る。D05 §4.3(3) の `OrderIntent.expiry=None` は「この既定値に従う」を意味する【合意済み】D05 §12。初版値は第7.1.1節（エントリー20分・決済20分、Q5 決定）。
- 約定可能条件は `open_time < expires_at`。同時刻なら期限切れを先に確定する（rank 2 < rank 11）【合意済み】同節。
- 期限は足の到着に依存せず休場中も進む。受付後の延長は行わない【合意済み】同節。
- **v1.16（MT5 経路）**: 期限は無記録の分の中でも進む。無記録の中で期限が来た注文は再開の後に約定しない（第18.4節の順 0。D12-86）。
- **受付時点で期限内に候補 open が無ければ受付前拒否**（`NO_CANDIDATE`）。候補はカレンダー（`backtest.application.ports` の `Calendar`）と執行系列の足スケジュールから決め、将来価格や実ファイルの欠損を候補選択に使わない【合意済み】同節。
- **足スケジュールは執行系列のポートの操作として受け取る**【確定】（2026-09-22 の人間の決定。PR #19）。`ExecutionSeries` に4つ目の操作 `next_scheduled_open_after(t)` を置き、候補の始値はこれで選ぶ（D03 §6.3 を同じ PR で改訂した）。実在する足を辿る操作（`next_bar_key_after`）で選ぶと、休場でない区間で足が1本欠けているだけで候補が次の足へずれ、**データの欠損が受付結果を変える**。実在する足を辿る操作は、実際に読んだ足を根拠記録へ載せるときにだけ使う。**不採用**: 実在する足から探し続ける案（上記のとおり本節の規則に反する）、受付層がカレンダーと時間足定義を直接持って予定を計算する案（同じ計算が市場データ側と受付層の2か所に割れる）。
- 候補が週末休場をまたぐ場合は `CARRY_NOT_ALLOWED` で受付前拒否する。有効時間を長くしても回避できない【合意済み】同節。週末をまたぐ候補は有効時間の外にもなるため `NO_CANDIDATE` も同時に成立するが、**代表理由は `CARRY_NOT_ALLOWED`** とする（第5.2節の代表理由の順位）。
- **この規則が効くのは週末だけである**【確定】（2026-09-22 の人間の決定。PR #19）。週末境界の判定には、カレンダーの**休場を適用する前の週の開場区間**を返す操作（`Calendar.weekly_session_at(t)`、D03 §3.4 を同じ PR で改訂）を使い、判断時点を含む週の開場区間の終わりより後に候補があるときだけ `CARRY_NOT_ALLOWED` にする。休場を取り除いた取引セッション（`Calendar.sessions`）で判定すると、**祝日を1日宣言しただけで週が2つに割れ**、祝日や短縮セッションをまたぐ候補まで週末持ち越しとして拒否される。平日の休場をまたいで期限内に候補が無いのは有効時間の問題なので `NO_CANDIDATE` であり、有効時間を延ばせば通る。判断時点がどの週の開場区間にも入らない場合（週の終わりちょうど、または週と週のあいだ）は週末持ち越しとして扱い、診断に載せる週の終わりは観測できる直前のセッション終端を使う。**不採用**: 受付側が曜日と時刻から週の開閉を計算し直す案（同じ計算が市場データ側と受付側の2か所に割れる。D03 §6.3 で足のスケジュールについて退けたのと同じ理由）、祝日も週末と同じに扱う案（有効時間を延ばせば通る拒否に「延ばしても回避できない」理由コードが付き、集計で設計上の制約と設定の問題が混ざる）。
- **候補の始値が run_end 以降になる注文は、そのまま受け付け、末尾で `CANCELED`（理由 `RUN_END`）にする**【合意済み】（Q11 決定、選択肢1）。上位 §4.7.13 F は「候補が run_end 以降と受付時に分かる場合の早期拒否」を詳細設計へ委ねているが、同節の時刻表は「run_end=22:15、期限22:20 → 末尾 open は実行せず、**受付済みなら CANCELED/RUN_END**」と書いており、受け付けたうえで末尾に取り消す経路を前提にしている。本書はその読み方を採り、早期拒否を入れない。早期拒否を入れると、末尾手順5（残存する受付済み注文の取消、第10.1節）が段階2で一度も起きなくなる。**不採用**: 受付時に `RUN_END` で受付前拒否する案（Q11 の選択肢2。約定できない注文を作らずに済むが、末尾手順5 が段階2で常に空になり、テストの書けない手順が残る）、実験設定で選べるようにする案（Q11 の選択肢3。両方を比較できるが、段階2で使わない設定が1つ増える）。
- **この規則の下で、判断時点をまたいで `PENDING` のまま残る注文は次の1種類だけ**である【提案】。`entry_delay_bars=0` では rank 10 で受け付けた注文は同じ判断時点の rank 11 で約定するため、残るのは**約定後の受付（rank 13）で受け付けた決済注文**（最初の適格な始値が次の執行足になる）だけである。その注文が run_end の直前の判断時点で受け付けられ、候補の始値が run_end と一致した場合に、第5.1節の遷移4 が起きる。
- **【2026-12-31 注記】** rank 13 で受け付ける決済の候補は、**始値をまだ処理していない**最初の予定上の執行足から選ぶ。判断時刻が執行足の開始と同じで、その始値を rank 11 で処理し終えていれば、次の執行足になる。MT5 経路で始値の分が無記録なら、その足の始値はまだ来ていないので、同じ時刻に始まる足が候補になる（約定は最初の観測の分。第18.4節）。前のコードは同じ時刻の始値を候補に固定し、HistData 経路では、次の判断時点で「候補の足が来なかった」として run を失敗させていた。MT5 経路ではこの検査をしないので、run は失敗せず、次に来る始値で約定していた。rank 10 の候補（同じ時刻の始値を含む）は変えない。

## 6. 受付（`admission`）

### 6.1 要求組立【提案】

`EntryProposal`（D05 §6.2）から `OrderRequest` を作る。

| `OrderRequest` の項目 | 値の出どころ |
|---|---|
| `run_id` | `RunConfig` から解決した `RunId` |
| `attempt_id` | 第6.3節の順に並べてから `IdAllocator.next(AttemptId)` |
| `previous_attempt_id` | 段階2は常に `None`（再審査なし）【合意済み】上位 §4.3.14 |
| `account_id` | `RunConfig.account` |
| `strategy_id` | `CompiledStrategy.strategy_ref.strategy_id` |
| `created_at` | `ProcessingPoint(T, その要求を組み立てたフェーズ, 連番)`。フェーズは第6.2節の表の「受け付けるフェーズ」と同じ（エントリーは `ADMISSION`、保護水準の到達は `EXECUTION_BAR_COMPLETE`、緊急決済は `EXECUTION_OPEN`、約定後の決済は `POST_FILL_ADMISSION`）。常に `ADMISSION` を刻むと、保護決済で「要求 rank 10・約定 rank 0」と因果順が逆転し、約定後の決済が rank 12 の評価より前に生まれたように見える |
| `origin` | 戦略由来は `STRATEGY`、保護到達・緊急決済は `ENGINE`。戦略が `ENGINE` を自己申告する経路は作らない【合意済み】上位 §4.7.15 A |
| `payload` | `EntryProposal` からは `EntryRequest`、`ManagementRequest(ClosePosition)` からは `CloseRequest` |
| `evidence_ref` | trace へ保存した根拠記録の参照（第9.2節） |

`EntryRequest` の各項目は `EntryProposal` から次のとおり埋める。`symbol` と `side` は `OrderIntent`、`protection.stop_loss` は `ProtectionLevels.stop_loss`、`exit_plan_ref` は `ExitPlanRef(compiled.compiled_ref, compiled.roles.exit の instance_id)`、`valid_for` は `OrderIntent.expiry` が `None` なら `ExecutionPolicy.entry_valid_for`。

**根拠の出力 ID の出どころ**【合意済み】（D05 v1.2 として本 PR で改訂済み）。上位 §4.7.8 は「注文意図・SL 算定について、使った出力 ID を記録する」ことを要求する。改訂前の D05 §3 の `EntryProposal` は `opportunity_id` / `order_intent` / `protection` / `decision_time` の4項目だけで `OutputId` を持たず、**エンジンは正常経路でも `OrderRequest` を組み立てられなかった**（[T01](../traces/T01_paper_trace.md) 経路1 で判明した阻害要因）。これは設計の選択ではなく欠落の補完であるため、**D05 §3・§6.2（v1.2）を本 PR で改訂し**、`EntryProposal` に `intent_output_id: OutputId` / `protection_output_id: OutputId`、`ManagementRequest` に `source_output_id: OutputId` を足した（第15節）。本書はそれを次のとおり受け取る。

| 本書の項目 | D05 の出どころ |
|---|---|
| `EntryRequest.intent_output_id` | `EntryProposal.intent_output_id`（`roles.order` の出力の `OutputId`） |
| `InitialProtectionPlan.source_output_id` | `EntryProposal.protection_output_id`（`roles.protection` の出力の `OutputId`） |
| `CloseRequest.source_output_id` | 戦略由来（`STRATEGY_EXIT`）は `ManagementRequest.source_output_id`（`roles.exit` の出力の `OutputId`）。エンジンが生成する決済（保護水準の到達・緊急決済）は戦略の出力を根拠に持たないため `None` |

**不採用**: trace の評価記録と出力記録を後から突き合わせて復元する案（同じ判断時点に同じ役割の出力が2件出た場合、機会 ID だけでは一意に決まらず、「名前だけ同じ指標の最新値を後から読み直して根拠を再構成しない」（上位 §4.7.8）に反する）、改訂が済むまで段階2の実装で受付の経路を「完了済み」として扱わない案（正常経路が実装できないまま段階2に入ることになる）。

### 6.2 段階2で組み立てる要求の種類【提案】

| 要求 | 出どころ | 受け付けるフェーズ | `origin` | `payload` |
|---|---|---|---|---|
| 新規エントリー | 第1回の `step` の `proposals` | `ADMISSION`（rank 10） | `STRATEGY` | `EntryRequest` |
| 戦略の全数量決済 | `ManagementRequest(ClosePosition())` | **それを返した `step` の直後の受付フェーズ**（第1回なら rank 10、第2回なら `POST_FILL_ADMISSION`（rank 13）） | `STRATEGY` | `CloseRequest(STRATEGY_EXIT)` |
| 保護水準の到達による決済 | 第7.3節 | `EXECUTION_BAR_COMPLETE`（rank 0）の中で組み立て、同じ確定単位で受け付ける | `ENGINE` | `CloseRequest(STOP_LOSS \| TAKE_PROFIT)` |
| 約定直後の緊急決済 | 第7.5節 | `EXECUTION_OPEN`（rank 11）の中で組み立て、同じ確定単位で受け付ける | `ENGINE` | `CloseRequest(EMERGENCY)` |

エンジンが生成する決済（保護水準の到達・緊急決済）が通常の受付フェーズを通らないのは、候補の始値を探す規則の対象外だからである【合意済み】上位 §4.7.15 B。`eligibility` が `ProtectionHit` / `ImmediateAfterFill` で固定されており、受付と約定が同じ確定単位で確定する（第4.4節）。

`ManagementRequest(SetTakeProfit(price))` は注文ではなく**建玉の保護水準の更新**であり、この表に入らない（第8.3節）。検証戦略 A が出すのはこれだけである。

### 6.3 全順序化【提案】（上位 §4.7.12 の鍵の具体化）

因果的に準備できた要求の集合を作り、その中を全順序で処理する【合意済み】上位 §4.7.4。本書は鍵・向き・比較規則を確定する。

`AdmissionKey = (decision_time, request_class, strategy_priority, origin_seq, attempt_seq)` の**辞書式昇順**で処理する。

| 要素 | 向きと比較規則 | 理由 |
|---|---|---|
| `decision_time` | 早い方が先（`UtcTime` の昇順） | 因果順。未完成の上流を時間キーで追い越さない【合意済み】上位 §4.7.4 |
| `request_class` | `CLOSE`（0）が `ENTRY`（1）より先 | 決済は新規リスク予算の審査対象ではなく（上位 §4.7.15 A）、同じ判断時点でエントリーと予算を奪い合わない。先後を決めておかないと `max_active` 到達時の挙動が実装依存になる |
| `strategy_priority` | **小さい値が先**（昇順）。段階2は単一戦略で常に 0 | 「1が最優先」という自然な読み方に合わせる。設定値の意味は D10 |
| `origin_seq` | エントリーは `opportunity_id.seq`、決済は `position_id.seq` の昇順 | 上位 §4.7.12 の鍵は `opportunity_id` だが、決済要求は機会を持たない。同じ位置に「発端となった対象の連番」を置いて型を揃える |
| `attempt_seq` | `attempt_id.seq` の昇順 | 最終的な一意化 |

- **ID の比較は連番 `seq`（`int`）で行い、文字列表現では比較しない**【提案】。D02 §7.2 の `__str__` は8桁ゼロ詰めであり、99,999,999 を超えると文字列順と数値順が食い違う。
- **`AttemptId` は順序を決めた後に採番する**【提案】。鍵に `attempt_seq` が入るのに採番が先だと循環する。先に `(decision_time, request_class, strategy_priority, origin_seq)` で並べ、その順に `IdAllocator.next(AttemptId)` を採番するため、`attempt_seq` は常に同順位内の決着にだけ効き、採番順と処理順が一致する。
- 審査・予約・受付は**逐次確定**し、次の要求は更新済みの台帳を見る【合意済み】上位 §4.7.4。
- **不採用**: 決済を後に回す案（決済で枠が空くのは約定時であり順序を変えても予算は増えないが、受付済み注文の数の上限に両者が同時に当たる構成で挙動が読みにくくなる）、`strategy_priority` を降順にする案（段階2で観測できず、D10 で設定値を足すときに読み替えが要る）。

### 6.4 リスク審査と数量決定【提案】

式と数値は上位 §4.7.9 C・§4.7.10 で確定済み【合意済み】。本書が足すのは**適用の順**と、各段で記録する値である。

1. 受付判断時の `balance` を読む。`B <= 0` または口座状態を検証できなければ拒否（`RISK`）。
2. `trial_budget = B × 0.02`、`account_remaining = max(0, B × 0.20 − U)`、`admission_budget = min(...)`。`U` は HELD 予約額と未解放の建玉割当額の合計（`TRANSFERRED` の予約は加算しない）。
3. 参照価格を固定する。買いは ask、売りは bid。初版データは bid のみのため、ask は `SpreadModel` から導き、`ReferenceQuote.derived_from_spread=True` を立てる【合意済み】上位 §4.7.9 C。**どの足から bid を取るかは `ExecutionPolicy.reference_quote_source` が決め、段階2は `EXECUTION_SERIES_LAST_CLOSE`（直前に完了した執行足＝15分足の終値）とする**【合意済み】（Q10 決定、選択肢1）。上位 §4.7.9 B は「利用可能な観測または明示した発注判断時の参照価格を使う」とだけ定めており、系列と項目を特定していなかった（[T01](../traces/T01_paper_trace.md) 経路1 で判明）。執行系列を採るのは、約定の判定に使う価格と同じ系列から参照価格を取れば、参照価格と約定価格の差（約定ずれ）が系列差を含まなくなるためである。

`EXECUTION_SERIES_LAST_CLOSE` の具体的な引き方を次のとおり固定する【提案】。

| 事項 | 規則 |
|---|---|
| どの足か | **エンジンがその判断時点までに rank 0（`EXECUTION_BAR_COMPLETE`）で処理し終えた最新の執行足**。エンジンは `ExecutionBarComplete` を受けた `BarKey` を保持しており、`ExecutionSeries.bar(bar_key)`（D03 §6.3）で足を引ける |
| なぜ `MarketDataView` を使わないか | `MarketDataView.latest_available` は**戦略向け**のビューであり、期待足が未到着なら `LATEST_BAR_UNAVAILABLE` を返して古い足へ戻らない（D03 §6.2）。エンジンの参照価格は戦略向けの公開遅延とは別の可用性に従う【合意済み】上位 §4.7.12（「執行用データの可用性と戦略向け公開遅延の区別」） |
| 鮮度 | 直前に完了した執行足に限られるため、鮮度は**構造的に執行足1本分以内**に収まる。別の鮮度上限を置かない【提案】。段階2 の仮置きとして「段階3 で再判断する」としていた（第17節の #13）が、**段階3 では上限を変えない**（検証戦略 B で必要にならなかった。2026-09-25 の人間の決定、v1.9）。次の再判断は、段階4 以降で必要が出たときに行う【確定】 |
| 記録 | `ReferenceQuote.source_bar` にその足の `BarKey`、`observed_at` にその足の `interval.end` を入れる |
| 取れない場合 | 完了した執行足が1本も無い判断時点（run の先頭）では参照価格を構築できないため `DATA_ERROR` で受付前拒否する（手順3より前の拒否として `RiskAssessment` を作らない）。執行足のデータ自体が欠損していた場合は受付の問題ではなく**実行失敗**である（第10.4節） |
| 系列をまたぐこと | **参照価格は、戦略が判断に使った系列とは別の系列から来る**。初版データでは15分足と1時間足が別々の入力ファイルであり、1時間足は15分足から集約していない（D03 §2・§5.1）。したがって同じ時刻でも終値が食い違いうる。戦略の側では妥当な保護水準でも、執行系列の終値と比べると手順4 で違反になることがある（`PROTECTION_INVALID`、第5.2節）。**これは不具合ではなく、約定の判定に使う系列で検査するという規則の帰結**であり、`ReferenceQuote.source_bar` にどの系列のどの足を使ったかが残る |**不採用**: 戦略が判断に使った評価系列の終値を使う案（評価系列と執行系列の粒度が違うと、約定ずれに系列差が混ざる）、判断時点の執行足の始値を使う案（rank 11 はまだ処理していないため先読みになる）。
4. 保護水準の妥当性を検査する。買いの損切りは判断時の bid より下、売りは ask より上。違反・不正数値・価格情報の不足は `PROTECTION_INVALID` で拒否する（Q6 決定、選択肢1）。ここでいう判断時の bid / ask は手順3で固定した `ReferenceQuote` と同じ足から取り、買いの検査には bid（売却側）、売りの検査には ask（購入側）を使う。
5. 損切りを価格刻みで丸める（第6.5節）。`P_limit = P_ref + d × Δ`、`R(Q) = d × (P_limit − S) × Q × X + C(Q)`。`d × (P_limit − S) > 0` を要求する。`C(Q)` は `CostModel` から計算した数量比例の費用予算である（第7.6節）。
6. `R(Q) <= admission_budget` を満たす最大の数量を数量刻みで**切り下げ**て求める。最小数量未満なら拒否（`RISK`）。切り上げない。
7. 丸め後の数量で `R(Q)` を再計算し、口座制約（総量・数量上限）を再検査する。
8. **到達した段までの入力と結果**を `RiskAssessment` に残し、`reached_step` にどの手順まで進んだかを入れる【提案】。審査は途中の手順で拒否して終わることがあり（手順4 の保護水準の妥当性違反、手順6 の最小数量未満）、その先の手順が作る値は**存在しない**。そこで `stop_after_rounding` / `adverse_fill_limit`（手順5）、`quantity_step` / `quantity` / `cost_budget` / `conversion`（手順6）、`reservation_amount`（手順7）を省略可能にし、到達しなかった手順の項目は `None` にする。`reached_step` があるため、`None` が「計算できなかった」のか「計算したが値が無い」のかを読み分けられる。**不採用**: 必須のままにして架空の値を入れる案（拒否の記録が実際に使った値を持たなくなり、ADR-0012 の「実際に使用した値を保持する」に反する）、途中で拒否した審査は記録しない案（どの検査で落ちたかの実値が消え、`checks` の診断価値が無くなる）、段ごとに別の型を作る案（表6 の主キーが型ごとに分かれ、試行から審査を1件で引けなくなる）。**手順1〜8 はエントリー要求にだけ適用する**【提案】。決済要求は新規リスク予算の審査対象ではなく（上位 §4.7.15 A）、参照価格・丸め前後の損切り・予約額といった `RiskAssessment` の必須項目がそもそも存在しない。したがって決済の受付では `AttemptAccepted.assessment_ref` を `None` とし、代わりに対象建玉の存否・数量・競合・期限・執行条件を検査する【合意済み】同節。この検査の結果は `AttemptRejected.reason` と表15 の根拠記録に残す。**不採用**: 決済用に空の `RiskAssessment` を作る案（架空の参照価格と予約額を記録することになる）、受付結果をエントリー用と決済用の2つの union 要素に分ける案（受付済み注文の側が既に `AcceptedEntryTerms` / `AcceptedCloseTerms` で目的を区別しており、試行結果まで分けると区別が2か所になる）。`assessment_id` は `IdAllocator.next(EvidenceId)` で採番し、`RiskAssessmentRef` はこの値だけを持つ（参照と実体で識別子を二重に持たない）。`attempt_id` を `RiskAssessment` 自身にも持たせるのは、拒否された試行でも審査の記録から試行へ戻れるようにするためである。`checks` には各検査の名前・上限・観測値を `RiskCheckResult` で入れる。D02 §8.2 の `RiskRejectionDetail` は `limit` と `observed` の型一致を要求するため、同じ組で作る。
   **【2026-12-31 注記】** 手順6 の最小数量未満で拒否した記録には、数量の計算に使った `conversion` を残す（前のコードは `None` にしていた）。`quantity` と `cost_budget` は `None` のままにする。採れる数量が無く、費用予算 `C(Q)` を計算する数量も無いためである。切り下げた結果の数量は `checks` の `min_quantity` の実値にある。決定（2026-12-31、人間）。

段階2はレバレッジ・証拠金の検査を行わない【提案】（ADR-0015 の縦断範囲に証拠金モデルが無く、検査に使う値が存在しないため）。`checks` に「未実施」を入れず、検査そのものを持たない。**不採用**: 仮の証拠金率を置いて検査する案（実験前に固定すべき値を設計が勝手に決めることになる）。

### 6.5 丸めの方向と適用時点【提案】（D05 §1.2 の行7 の引き受け）

D02 §4.3 は機構（`round_to_tick(tick, direction)`）だけを提供し、方向の選択は本書の責務である【合意済み】。

| 対象 | 方向 | 適用時点 | 理由 |
|---|---|---|---|
| 初期の損切り水準 | 買いは `DOWN`、売りは `UP` | `ADMISSION`（審査の前、上記の手順5）。以後は凍結 | 意図より近い損切りへ黙って変更しない【合意済み】上位 §4.7.3 |
| 利確水準 | 買いは `DOWN`、売りは `UP` | `POST_FILL_EVALUATION`（管理要求を建玉へ適用する時点、第8.3節） | 利益を上方に丸めない。丸め後の実リスクリワード比を記録する【合意済み】同節 |
| 数量 | `round_down_to_step`（切り下げのみ） | `ADMISSION`（手順6） | 切り上げてリスク上限を超えさせない【合意済み】同節 |
| 許容不利約定幅 Δ | 値幅を**広げない**向き（絶対価格幅として `DOWN`） | `ADMISSION`（手順5） | 有利に縮めない【合意済み】上位 §4.7.9 C |

刻みの値は `SymbolSpec`（D02 §5.2）の `price_tick` / `quantity_step` / `min_quantity` から取り、`SymbolSpecRef` で版を固定する。丸め前の値・規則・丸め後の値を `RiskAssessment` に残す【合意済み】ADR-0012。

### 6.6 受付結果の通知【提案】（D05 §12 の引き受け）

D05 §7.2 の遷移5〜7 は、エンジンからの `AdmissionNotice` を次の `step` の入口で適用する【合意済み】。

- 通知を作るのは `ADMISSION` フェーズ、配送するのは同じ判断時点の `POST_FILL_EVALUATION` フェーズ（第4.2節）とする【提案】。これにより、受付・拒否から取引機会の終端までが同じ判断時点で閉じ、次の足へ `ORDER_PENDING` のまま持ち越さない。
- `AdmissionNotice(opportunity_id, attempt_id, accepted, reason)` は**エントリー要求についてだけ**作る。決済要求は取引機会を持たないため通知しない。
- `accepted=True` の通知が1件でもあれば、`on_order_accepted=CLOSE_OTHERS` の判定材料になる（D05 §7.2 の遷移7）。**その判定を行うのはランタイムであり、エンジンは他の機会を終わらせる指示を出さない**【合意済み】D05 §7.2。
- 受付前拒否では `reason` に第6.4節の `Reason` をそのまま入れる。ランタイムはそれを機会の終端理由に読み替えず、`ORDER_ATTEMPT_REJECTED` を使う【合意済み】D05 §7.2 の遷移6。

## 7. 執行（`execution`）

### 7.1 成行の候補と約定【提案】

**方式は確定済み**: 受付後、因果順序上まだ到来していない最初の執行足の始値で約定する【合意済み】上位 §4.7.11。本書が足すのは候補の固定と `entry_delay_bars` の適用である。

- 受付時に候補を `ExecutionCommitment.eligibility = ScheduledOpen(bar_key, open_time)` として**固定**する。欠損時に後続の足へ置換しない【合意済み】上位 §4.7.15 B。
- **v1.16（MT5 経路）**: 候補の始値の分が無記録のときは、期限の前の次に記録のある分の始値で約定する（第18.4節の順 2）。無記録は欠損（取得不足）ではないので、上の「欠損時に後続の足へ置換しない」の対象ではない。取得不足は実行前に止まる（第18.9節）。
- `entry_delay_bars = 1` のときは、最初の適格 open を1回見送り、次の執行足の始値を候補にする。**新規エントリーにだけ適用し**、決済要求・保護水準の到達判定・約定直後の緊急決済には適用しない【合意済み】上位 §4.7.12。見送った分だけ予約は保持し、有効期限は延長しない。候補足の欠損を1足見送りとして数えない。
- 約定価格の基準は買いが ask、売りが bid【合意済み】上位 §4.7.11・§4.7.12。bid のみの系列では `SpreadModel` で ask を導く。**slippage は注文の目的で使い分け、常に不利な方向へ適用する**【提案】。

| 目的 | 基準価格 | 適用する slippage | 不利な方向 |
|---|---|---|---|
| 新規エントリー（買い） | 対象 open の ask | `entry_slippage` | 価格を上げる |
| 新規エントリー（売り） | 対象 open の bid | `entry_slippage` | 価格を下げる |
| 決済（買い建玉を閉じる＝売り） | bid | `close_slippage` | 価格を下げる |
| 決済（売り建玉を閉じる＝買い） | ask | `close_slippage` | 価格を上げる |

決済側の規則は、戦略の全数量決済・保護水準の到達による決済（第7.3節）・始値の gap による損切り決済と約定直後の緊急決済（第7.5節）の**すべて**に同じく適用する。基準価格は、始値で約定する決済は対象 open の価格、保護水準の到達による決済はその保護水準とする。ただし始値が既に保護水準を越えている場合は始値を基準にし、**到達不能な保護水準の価格で約定させない**【合意済み】上位 §4.7.12。`entry_slippage` を決済に流用すると、設定が異なるときに決済価格・実現損益・MTM がすべてずれる。
- `FillRecord.execution_time` は始値約定なら `ExactExecutionTime(open_time)`。
- 約定ずれの判定は `max(0, d × (P_fill − P_ref)) > Δ` で行い、上限一致は許容する【合意済み】上位 §4.7.9 C。超過しても約定は記録し、第7.5節へ進む。
### 7.1.1 実行ポリシーの初版値【合意済み】（Q3・Q4・Q5 決定、いずれも選択肢1）

2026-09-21 に決定した `ExecutionPolicy` の初版値。いずれも実験前に固定し、実行中に変更しない【合意済み】上位 §4.7.9 A。run manifest の `execution_policy_ref` から辿れる（第9.3節）。

| 項目 | 初版値 | 決定 | 根拠 |
|---|---|---|---|
| `entry_delay_bars` | `0`（受付後の最初の適格な始値で約定） | Q3 | 上位 §4.7.11 が基本モデルとして確定したのが0であり、1は保守的な変種として実験設定で切り替える位置付け。T の受付が `[T, T+15m)` の始値で約定し、[T01](../traces/T01_paper_trace.md) の時刻表と一致する |
| `adverse_fill_limits[USDJPY]`（許容不利約定幅 Δ） | `0.05`（円） | Q4 | 上位 §4.7.9 C の数値例と同じ幅。T01 の手計算をそのまま検算に使える |
| `entry_valid_for` | 20分 | Q5 | 執行足15分より長く、2本目には届かない。上位 §4.7.13 F の時刻表（22:00:02 受付・候補22:15・`expires_at=22:20`）と同じ幅 |
| `close_valid_for` | 20分 | Q5 | 同上。エントリーと決済で同じ幅にし、末尾付近の挙動を1つの規則で読めるようにする |

- **銘柄が `adverse_fill_limits` に無ければ run を開始しない**【提案】。`RunConfig.execution_series.symbol` が表に無い状態で受付に入ると、Δ が無いまま予約額を計算することになる。実行前のデータ能力検査（第10.5節）で照合し、不足は `FAILED_CAPABILITY` とする。**不採用**: 既定値を置く案（実験前に固定すべき値を設計が決めることになる）、受付時に拒否する案（設定の不足で全試行が拒否される run が「正常完走」になる）。
- `entry_delay_bars=1` は保守的な変種として実験設定で選べるが、段階2の検証戦略 A の基準実行では使わない【合意済み】上位 §4.7.12。

### 7.2 spread モデル【提案】

段階2の受入れデータは bid のみである【合意済み】D03 §3.1。`FixedSpread(offset)` だけを持ち、`ask = bid + offset` とする。spread を価格にも費用にも重複して加算しない【合意済み】上位 §4.7.9 C。`offset` の値は `ExecutionPolicy` ではなく `CostModel` に置き、実験前に固定する。可変 spread・時間帯別 spread は段階6（第12節）。

- **D50 実装 PR 3 の注記（2026-12-21。D50 第4.3節・第13節の改訂依頼）**: 時刻と曜日のマスごとの幅の表（D50 の決定 D50-2 (a)）を、費用モデルの幅の 2 つ目の種類として足した。費用モデルが持つのは表の版の参照だけ（`TimeTableSpread`。値は持たない）で、run の設定も同じ参照（`RunConfig.spread_table_ref`）を持つ。実験設定ではスワップと同じく最上位の `spread_table` に書く（D50 の PR 3 の確認ページの答え 問い 1 = B）。幅は「その場面で bid を取った足（または約定の分）が入っているマス」で決める 1 つの規則で、エンジンはその時刻のマスの固定の幅を作ってから本節の `ask = bid + offset` を使う（約定・費用の記録・含み損益・保護水準の到達判定・始値の gap・run の終わりの決済・受付の参照価格と保護水準の向きの検査・損切り水準の更新の検査。D50 第4.3節の表）。マスはニューヨーク時刻の 15 分 × 曜日の種類（`common.trading_slot`）。表を使う run は実行前の能力検査（D50 第4.3節の (1)〜(4)）を満たさなければ実行不可で、固定の幅に落として走らせない。固定の幅の run は結果・記録・識別子を変えない。

### 7.3 保護水準の到達判定【提案】

- 判定は `EXECUTION_BAR_COMPLETE` フェーズで、**その足の開始前に有効だった**保護水準について行う【合意済み】上位 §4.7.7。終値で計算した更新をその足の過去の高値・安値へ適用しない。
- **新規建玉の初期保護水準（初期の損切りと、同じ判断時点で設定される初期の利確）は、約定した執行足の開始時点から有効**とする【提案】。`ProtectionState.effective_from` に約定した足の `BarKey` を入れ、その足の到達判定の対象に含める。初期の利確が `POST_FILL_EVALUATION`（rank 12）で設定されるのに対し、その足の到達判定は次の判断時点の `EXECUTION_BAR_COMPLETE`（rank 0）で行われるため、判定の時点には既に設定済みである。上位 §4.7.7 が「新規約定直後の初期 SL/TP に既存建玉の規則を一律適用してはいけない」と述べているのはこの点であり、`effective_from` を持つことで既存建玉（次の執行足から有効）と新規建玉（約定した足から有効）を同じ1つの規則で扱える。**不採用**: 新規建玉だけ別の判定経路を作る案（同じ到達判定が2か所になる）。
- 判定価格は買い建玉が bid、売り建玉が ask【合意済み】上位 §4.7.12。
- 到達したら、エンジンが `CloseRequest(cause=STOP_LOSS | TAKE_PROFIT)` → `AcceptedOrder`（`eligibility=ProtectionHit(...)`）→ `FillRecord` を生成する【合意済み】上位 §4.7.15 B。通常の候補 open 規則は通さない。
- `FillRecord.execution_time` は `BarExecutionInterval(bar_key, interval)`。足内の正確な到達時刻を観測できないため、終値時刻を到達時刻として記録しない【合意済み】同節。
- 片側だけに触れた場合は `ResolutionMethod.SINGLE_HIT` として記録し、両側に触れた場合は第7.4節へ進む。
- **エンジンが生成する決済要求の `valid_for` には `ExecutionPolicy.close_valid_for` をそのまま入れる**【提案】。`CloseRequest.valid_for` は型として必須であり（上位 §4.7.15 A）、`eligibility` が `ProtectionHit` / `ImmediateAfterFill` の決済は受付と約定が同じ確定単位で終わるため `expires_at` が判定に使われることはない。専用の値や0を入れると、表7 の `expires_at` 列に「約定済みなのに既に期限切れ」という読み方のできる行ができる。**不採用**: `valid_for` を省略可能にする案（上位 §4.7.15 A が確定したフィールドを本書が緩めることになる）。

### 7.4 足内競合解決契約【提案】（ADR-0030 の実施）

契約そのものは確定済み【合意済み】ADR-0030・上位 §4.7.7。本書は宣言形・検査・手順・記録・能力検査を埋める。

**宣言形**: `ResolutionHierarchy(levels: tuple[SeriesId, ...])` を粗い順に持ち、`levels[0]` は `RunConfig.execution_series` と一致しなければならない。**置き場所は `ExecutionPolicy` の項目とする**【合意済み】（Q8 決定、選択肢1）。階層は「どの足で約定を判定するか」という約定の意味そのものであり、執行足の指定と同じ版で固定される方が、両者が食い違った組み合わせを作れない。参照が1つ増えないのも利点である。**不採用**: 独立したポリシー（`IntrabarResolutionPolicy`）にして別の版参照を持つ案（階層だけを差し替える実験はやりやすいが、参照が1つ増える）、実験設定の直下に置く案（版として固定されず、再現性の識別から漏れる）。

**適合検査**（run 開始前。結果は `HierarchyCheckResult` として `DataCapabilityReport.hierarchy_checks` に残す）。検査が比べるのは区間・価格基準・足境界・利用可能時刻であり、金額でも比率でもないため、リスク審査の `RiskCheckResult`（`limit` と `observed` が `Money \| Decimal`）を流用せず専用の型を置く【提案】。流用すると不一致の実値を型どおり記録できず、架空の数値を入れるか診断を捨てることになる。

**【2026-12-28 注記（D65 の PR 3）】** 検査は今までどおり 1 本ごとに全件走らせる。残すのは、全件の件数と照合値（`hierarchy_summary`）と、不合格の記録の全部（`hierarchy_failures`）で、合格の記録は 1 件ずつ残さない（D65 の決定 1・2）。

**【2026-12-29 注記（D67 の PR 2）】** 検査は 1 件ずつ行い、数えたらすぐ捨てる。全件を並べて持たず、不合格の記録だけを残す（D67 第3.2節の 1）。検査の中身・順番・件数・照合値は変えない。

| # | 検査 | 不合格のとき |
|---|---|---|
| 1 | 隣り合う階層で、下位足が上位足の区間を**完全に被覆**する（区間の和が親の区間に等しく、隙間も食み出しもない） | 実行不可 |
| 2 | 価格基準（`PriceBasis`）が階層内で一致する | 実行不可 |
| 3 | 下位足の境界が親足の境界に整列する（親の `interval` の両端が子の境界と一致する） | 実行不可 |
| 4 | 下位足の `available_at` が親足の `available_at` 以下である（親を解決する時点で子が見えている） | 実行不可 |
| 5 | run 区間と銘柄について、階層の各系列が snapshot に欠損なく存在する（D03 §3.9 の `IntegrityReport`） | 実行不可 |

各検査が `HierarchyCheckResult` に埋める項目は次のとおりとする【提案】。不合格の実値を型どおり残せるようにするためで、どの検査でも埋まらない項目は `None` にする。

| 検査 | 埋める項目 |
|---|---|
| 1（被覆） | `parent_bar`、`expected_interval`（親足の区間）、`child_intervals`（子足の区間を古い順に全件）、`coverage_gaps`（親の区間のうち子足が覆っていない区間）、`coverage_overlaps`（2つ以上の子足が重なった区間）。子足の区間の和は単一の半開区間にならないため、1つの `Interval` に畳まない |
| 2（価格基準） | `expected_basis`（親の `PriceBasis`）、`observed_basis` |
| 3（足境界） | `parent_bar`、**`child_bar`**（ずれた子足）、`expected_boundary`（親の境界時刻）、`observed_boundary`（その子足の対応する端の時刻） |
| 4（利用可能時刻） | `parent_bar`、`child_bar`、`expected_available_at`（親の `available_at`）、`observed_available_at` |
| 5（存在） | `parent_bar`、`expected_interval`（期待した区間）、`child_intervals`（実際に存在した足の区間）、`coverage_gaps`（存在しなかった区間） |

**【2026-12-31 注記】**

- **検査3**: ずれた端が開始なら開始どうし、終わりなら終わりどうしの時刻を入れる。両端ともずれていれば開始の端を入れる。子足が 1 本も無いときは、`expected_boundary` に親の終わり、`child_bar` と `observed_boundary` に `None` を入れる（比べる子足が無い。不足は検査1 の `coverage_gaps` にある）。**合格の記録は変えない**（`expected_boundary` は親の終わり、`observed_boundary` は先頭の子足の開始）。合格の記録もハッシュ値の入力で、変えると古い記録と照合できなくなるためである。決定（2026-12-31、人間）。
- **検査5**: `HierarchyCheckResult` を作らない。階層の各系列の欠落は、完全性検査の報告（`DataCapabilityReport.integrity` の `MISSING_EXPECTED_BAR`。snapshot 全体の物）と、実行不可の理由の文（`diagnostics`）に残す。区間は報告だけに、系列は報告と理由の文の両方に残る。MT5 経路の取得不足は、被覆の報告（`coverage`）と理由の文に残す（第18.9節）。したがって `hierarchy_summary` と `hierarchy_failures` が数えるのは検査1〜4 だけで、階層が 1 段の run では 0 件になる。欠落があれば実行不可にすることは変えない。上の「`HierarchyCheckResult` として残す」を、検査5 についてこの形に改める（決定。2026-12-31、人間）。


**不足時は実行不可とし、暗黙に親足の4本値へ落とさない**【合意済み】ADR-0030。検査1〜5 は「下位足が宣言されている場合」にだけ走る。階層が1段だけなら検査は5だけになる。

**解決の手順**:

1. 親足で損切りと利確の両方に触れたら、階層の次の解像度で親足の区間を覆う子足を**時系列順**に走査する。
2. 片方だけに触れる最初の子足が見つかれば、その側を採用し `RESOLVED_BY_CHILD` として記録する。走査はそこで打ち切る。
3. 同じ子足で両方に触れたら、その子足を親としてさらに次の解像度へ降りる（再帰）。
4. 最小解像度でもなお両方に触れて順序が観測できなければ `UNRESOLVED_SL_PRIORITY` とし、**損切りを採用**する。
5. どの経路でも `IntrabarResolution` を1件残し、`FillRecord` と run manifest から辿れるようにする。

**記録項目**: `IntrabarResolution(position_id, parent_bar_key, method, series_used, resolved_child_bar_key, verdict, fill_id)`。run manifest には `resolution_hierarchy` と、`UNRESOLVED_SL_PRIORITY` の件数・全競合に対する割合を入れる【合意済み】ADR-0030。

**段階2の帰結**: ADR-0015 の縦断範囲では執行足が15分足で、それより下位の解像度は引き渡されていない。したがって段階2の階層は1段であり、**15分足の中で両方に触れた場合は常に `UNRESOLVED_SL_PRIORITY`** になる【提案】。損切り優先が「既定の規則」ではなく「階層を降りきった結果の裁定」であることは、記録の `method` から読める。人工データの生成器には、子足で解決できる場合と `UNRESOLVED` になる場合の両方を作る【合意済み】ADR-0030。

**v1.16（MT5 経路）**: 階層は `[<通貨>/15m/bid, <通貨>/1m/bid]` の 2 段で、適合検査 1・5 の「不足」は取得不足だけを指す（第18.2節。ADR-0030 の 2026-10-17 改訂）。

### 7.5 gap・約定ずれ超過・緊急決済【提案】

`EXECUTION_OPEN` フェーズの中の順序を固定する【合意済み】上位 §4.7.12。

1. 既存建玉について、始値が保護水準を飛び越えていれば、同じ始値で通常の損切り決済として処理する（買いは open bid、売りは open ask に決済側の slippage を適用）。到達不能な価格では約定させない。
2. 適格な成行注文を約定させる（第7.1節）。
3. 新規建玉を初期化し、初期の損切り水準を有効化する。
4. 新規約定の直後に損切り水準を越える gap が成立していれば、**同じ始値で通常の損切り決済**として処理する。分類は緊急決済ではなく損切り到達。
5. gap が無く、約定ずれが Δ を超えていれば、同じ始値で緊急決済（`CloseCause.EMERGENCY`、`eligibility=ImmediateAfterFill(...)`）を実行する。
6. 4 と 5 が同時に成立する場合は 4 を実行し、約定ずれ超過は診断として残すが2件目の決済を実行しない【合意済み】上位 §4.7.12。

- エントリー約定は必ず記録し、「無かったこと」にしない【合意済み】同節。
- 閉鎖状態と `PositionId` で二重決済を防ぐ【合意済み】同節。
- **同じ始値で決済された建玉については `POSITION_OPENED` を配送しない**【提案】。利確水準を設定する対象が残っていないためで、上位 §4.7.12 が「初期 TP 算定省略等は明示した初期化分岐」と呼ぶ分岐がこれに当たる。約定と決済の順序は trace に残る。**不採用**: 通知してからランタイムの管理要求を破棄する案（閉じた建玉への要求の拒否（`POSITION_CLOSED`）が、正常な初期化分岐の中で常時発生することになり、異常の診断と区別できなくなる）。
- 約定直後**以外**の時点での口座保護処理（強制縮小）の実行時点は対象外（第12節）【合意済み】全体計画 §7.4。
- **v1.16（MT5 経路）**: 再開の分（無記録の後の最初の記録のある分）にも手順 1〜6 を当てる。執行足の途中の再開を含む（第18.4節・第18.5節。D12-77）。

### 7.6 費用モデル【提案】

- `CostModel` は手数料・slippage・spread だけを扱い、**swap / rollover は計上しない**【合意済み】ADR-0029。`swap_modeled` は段階2で常に `False` とし、`BacktestResult` と run manifest に記録して、未計上であることが結果から読めるようにする。政策金利差による近似も行わない。
- **v1.24 案（D29 実装 PR 3。スワップの計上）**: `swap_modeled` は「スワップを計上する run か」を表す値になった（ADR-0047。「常に `False`」の拒否は外した）。計上する run は値の版の参照を持ち `swap_modeled=True` の費用モデルを使い、計上しない run は参照を持たず `False`。揃っていることは run の組み立て（`RunBacktest`）が確かめる（第20.5節）。スワップは費用の区分に入れない（仮置き 16【決定】）。受付の予約額 `C(Q)` にも入れない（仮置き 8【決定】）。
- 価格に反映済みの費用（slippage・spread）を金額として二重計上しない【合意済み】全体計画 §5.4.3。記録のために `CostEntry` を残すが、`amount` は balance に反映させない参考値であることを `CostEntry` の区分で表す。**区分は執行モデルの滑り（`SLIPPAGE_IN_PRICE`）と提示価格の幅（`SPREAD_IN_PRICE`）に分ける**【提案】。両方を1つの区分に畳むと、D07 が「執行モデルを変えたときに動く費用」と「データの提示価格に由来する費用」を分けて集計できない（[T01](../traces/T01_paper_trace.md) 経路8 で判明）。bid のみの系列では、買い側の約定にだけ `SPREAD_IN_PRICE` が立つ。
- **費用予算 `C(Q)` は `CostModel` から計算する**【提案】。`C(Q) = commission_per_unit × Q × 2 ＋ close_slippage × Q`（往復手数料と損切り決済の slippage）であり、数量に比例する。`RiskPolicy` に固定額の費用予算を持たせない（T01 経路1 の手順6 で、固定額では表せないことが判明した）。計算結果は `RiskAssessment.cost_budget` に `Money` として残す。**不採用**: `RiskPolicy` に固定額の上乗せを置く案（数量に比例する部分と固定額の2か所に費用予算の定義が分かれる）。
- `CostEntry` は原通貨額・口座通貨計上額・換算根拠を持つ【合意済み】上位 §4.7.15 C。
- 費用予算 `C(Q)`（予約に含める分）は往復手数料と損切り決済の slippage とし、Δ に含めたエントリーの slippage を重複加算しない【合意済み】上位 §4.7.9 C。
- **D50 実装 PR 3 の注記（2026-12-21）**: 幅の表を使う run の `SPREAD_IN_PRICE` の参考値は、約定に使ったマスの幅 × 数量（区分と立つ条件は変えない）。費用予算 `C(Q)` には今までどおり幅を入れない（D50 第11.1節の (1) の 13）。表で幅を付けた約定の件数を `BacktestResult.spread_table_fill_count` に書く（表を使う run だけ。D50 第6.1節の「仮定付きの印」の材料。軽い確認 問い 8）。

## 8. 口座・建玉（`portfolio`）

### 8.1 台帳【提案】

- `balance` は実現損益・費用を反映した口座残高で、未実現損益を含めない。`equity` は含み損益込みの MTM 資産【合意済み】上位 §4.7.10。予算の分母は `balance`。
- **v1.24 案（D29 実装 PR 3。スワップの計上）**: スワップを計上する run では、`equity` = `balance` ＋ 価格の含み損益 ＋ 開いている建玉のスワップの付与の累計（第20.3節。D29-5【決定】）。付与は決済まで `balance` を変えない。
- **run 中の `LedgerSnapshot.equity` の含み損益は、その判断時点の直前に完了した執行足（`RunManifest.execution_series`）の終値で評価する**【合意済み】（Q13 決定、選択肢1）。買い建玉は決済が売りであるため終値（bid）をそのまま使い、売り建玉は決済が買いであるため第7.2節の spread モデルで導いた ask を使う（買いは bid・売りは ask という向きは第10.3節の `equity_with_mtm` と同じである）。**受付時の参照価格（第6.4節の手順3、`ReferenceQuoteSource.EXECUTION_SERIES_LAST_CLOSE`、Q10 決定）と同じ出どころ**にすることで、同じ判断時点に「約定ずれを測る基準の価格」と「含み損益を評価する価格」の2つが並ばない。評価価格が取れない判断時点は第10.4節の `DATA_ERROR` として扱い、架空の価格で含み損益を埋めない。**不採用**: 執行中の足の始値を使う案（選択肢2。判断時点には最も近いが、参照価格と別の出どころになり、同じ時点の2つの価格が食い違う）、判断時点ごとに決済側の価格を取得し直す案（選択肢3。規則は1つで済むが、台帳の更新そのものが市場データの取得経路を持つことになる）。
- この規則が無いと**最大ドローダウンが判断履歴から一意に決まらない**【合意済み】D07 §5.4。同じ snapshot でも執行足の終値と始値のどちらを使うかで含み損益が変わるため、評価側（D07）が値を再現できない。
- 消費済み枠 `U` = HELD の予約額 ＋ 未解放の建玉割当額。`TRANSFERRED` の予約は加算しない【合意済み】上位 §4.7.15 D。
- 受付時に確定した枠を決済まで保持し、約定価格・残高変化で再計算しない【合意済み】上位 §4.7.4。約定時の実リスクとの差は `RiskMeasurement` として別に記録する。
- 台帳 snapshot（`LedgerSnapshot`）は、各判断時点の `LEDGER_UPDATE` と `EXECUTION_OPEN` の後に1件ずつ残す【提案】。約定の前後で残高と枠がどう動いたかを追えるようにするためで、フェーズごとに全件残すと段階2の trace が判断回数の13倍になる。**不採用**: 全フェーズで残す案（記録量に見合う情報が無い）、run 末尾だけ残す案（手計算との照合ができない、全体計画 §8.2 の完了条件）。

#### 8.1.1 予約の状態×出来事表（必須表。R1）

予約（`RiskReservation`）の状態 `HELD` / `TRANSFERRED` / `RELEASED`（第3節の `ReservationStatus`）について、第4.4節の確定単位の表と本節の規則を状態×出来事に並べたもの（[全体計画書](fx_research_platform_overall_plan.md) §8.5 の表2）。本表は規則を足さない。

| 状態 ＼ 出来事 | 1. エントリーの受付 | 2. 決済の受付 | 3. エントリー約定 | 4. エントリー注文の終端（期限切れ・取消。`RUN_END` / `DATA_ERROR`） | 5. 決済約定（建玉の終了） | 6. run_end の最終 snapshot（§10.1 の手順7） | 7. 同じ `event_id` の再配送 |
|---|---|---|---|---|---|---|---|
| 生成前 | → `HELD`（`RiskReservation` を作る。§4.4 の「エントリーの受付」） | 変化なし: 決済は予約を作らない（§4.4 の「決済の受付」） | 到達しない: 約定するのは受付で予約を確保した注文だけ（§4.4・§5.1 の遷移1） | 到達しない: 同左 | 変化なし: 予約を作らない（§4.4） | 変化なし（§10.1） | 変化なし（§4.4） |
| `HELD` | 到達しない: 受付は注文ごとに新しい予約を作る（§4.4） | 到達しない: 1建玉の制限により、`HELD` の予約（未約定のエントリー注文）と決済の対象になる開いた建玉は同時に存在しない（§8.2） | → `TRANSFERRED`（`PositionRiskAllocation` を作る。§4.4 の「エントリー約定」・§8.1） | → `RELEASED`（§4.4 の「終端」・§10.1 の手順5・§10.4） | 到達しない: 出来事2 と同じ理由（§8.2） | 到達しない: 手順5 で残った `PENDING` を取り消し、予約は解放済み（§10.1） | 変化なし（§4.4） |
| `TRANSFERRED` | 到達しない（§4.4） | 変化なし: 既存建玉の割当は決済の約定まで保持する（§4.4 の「決済の受付」） | 到達しない: 注文は1回だけ全数量で約定する（§5.1・§8.2。部分約定は対象外、§12） | 到達しない: 約定した注文は `FILLED` で終端済み（§5.1） | 変化なし: 解放するのは建玉割当（`PositionRiskAllocation`）で、予約の状態は変えない（§4.4 の「決済約定」） | 変化なし: 建玉割当も解放しない（§10.1 の手順7） | 変化なし（§4.4） |
| `RELEASED` | 到達しない（§4.4） | 変化なし（§4.4） | 到達しない: 対応する注文は `EXPIRED` / `CANCELED` で終端済み（§5.1） | 到達しない: 同左 | 到達しない: 建玉は作られていない（§4.4） | 変化なし（§10.4 の「取消で予約が解放された状態を最後の snapshot に残す」） | 変化なし（§4.4） |

### 8.2 建玉と保護水準の管理権【提案】

- 約定時に建玉を作り、保護水準の管理権を**単一の Exit 部品**へ移す【合意済み】上位 §4.7.6。`ProtectionState.owner_instance_id` に `CompiledRoles.exit` の使用箇所 ID を入れる。`None` は Exit を持たない戦略。
- 複数の更新元を同じ建玉へ接続した構成は設計エラーであり、コンパイル時に拒否される（`exit` は `OutputRef` 1件のみ）【合意済み】D04 §11.3。
- 段階2は同時1建玉・全数量決済。部分決済・増し玉は対象外（第12節）【合意済み】上位 §4.7.1。
- 1建玉の制限は「建玉が無いこと」だけで判断せず、**受付済みの未約定エントリー注文による枠の占有も含める**【合意済み】上位 §4.7.12。段階2の実装は、受付時に「未終端のエントリー注文数 ＋ 開いている建玉数 < 1」を検査し、違反は `RISK` で受付前拒否する。

### 8.3 管理要求の適用【提案】

`ManagementRequest`（D05 §6.2）を建玉へ適用する規則。

| 要求 | 適用 | 検査 |
|---|---|---|
| `SetTakeProfit(price)` | `ProtectionState` の `take_profit` を設定し `version` を1増やす | 価格刻みへ丸め（第6.5節）、買いなら `entry < take_profit`、売りなら `take_profit < entry`。丸め後の実リスクリワード比を記録する |
| `ClosePosition()` | `CloseRequest(STRATEGY_EXIT)` を組み立て、その `step` の直後の受付フェーズへ回す（第6.2節の表） | 対象建玉が開いていること |

- 適用フェーズは、**その管理要求がどちらの `step` から来たかで決まる**【確定】（Q25 決定、2026-09-23、選択肢1）。第2回の `step`（rank 12）が返した要求は `POST_FILL_EVALUATION` で適用する（段階2 はこれだけである）。**足の確定で起動した第1回の `step`（rank 4〜9）が返した保護水準の更新は、受付（rank 10）の直前に適用し、処理点のフェーズは `ADMISSION` とする**（第4.2節の手順6。段階3 のトレーリングがこれに当たる）。新しいフェーズは足さない。更新を受付より前に効かせるのは、**同じ判断時点で新しい注文を受け付ける場合に、その注文のリスク審査が更新後の保護水準を見るべきだから**である。約定の後（rank 12）へ回すと、同じ判断時点の約定が古い損切り水準で判定される。**不採用**: 保護水準の更新だけのために rank 9 と rank 10 のあいだへ新しいフェーズを足す案（フェーズ集合が15件から16件に増え、run manifest に記録するフェーズ集合と D07 が読む `at_phase` の値域が変わる）、rank 12 を通知の有無によらず毎判断時点で実行する案（rank 11 の約定処理の後に適用されるので `effective_from`＝次の執行足の意味が1本ずれる）。
- `effective_from` は次の2つに分ける【提案】。

| 区分 | 条件 | `effective_from` |
|---|---|---|
| **初期の保護水準** | 対象建玉が**同じ判断時点の `EXECUTION_OPEN` で約定**し、`take_profit` がまだ未設定である | **約定した執行足**（初期の損切り水準と同じ、第7.3節） |
| それ以降の更新 | 上記以外（段階3のトレーリングなど） | 次の執行足 |

**【2026-12-31 注記】** 前のコードは、`SetTakeProfit` の `effective_from` をこの表で分けず、いつも今の水準の値を引き継いでいた。表のとおりに直した。「次の執行足」の求め方と、**次の執行足が予定に無いとき**の扱い（適用せず `DATA_ERROR` で表12 に残す）は、下の `UpdateStop` の表と同じにする（無いときの扱いは決定。2026-12-31、人間）。今の部品が利確を置くのは約定の直後だけなので、今ある戦略の結果は変わらない。


初期の利確を約定した足から有効にするのは、上位 §4.7.7 が「新規建玉は約定 → 初期損切りの有効化 → Exit による初期利確の算定を行い、**同じ足のその後の値動きに対する保護判定の対象にする**」と定めているためである。D05 §8 も「次の足まで利確が無い」構成を排除している。次足からにすると、約定した足の中で利確に触れた取引を見逃し損益が変わる。既存建玉への更新だけが「終値で計算した更新はその足の過去の高値・安値へ適用しない」（上位 §4.7.7）の対象である。
- **保護水準の更新の検査に失敗した場合は、その要求だけを適用せずに記録し、run は止めない**【提案】。丸めの結果 `take_profit` が約定価格と同値以下（買い）になる場合や、対象建玉が方向と合わない場合がこれに当たる。理由は `PROTECTION_INVALID`（第5.2節で加えた語）とし、表12（`MANAGEMENT_APPLICATIONS`）に「適用しなかった要求」として残す。建玉は利確を持たないまま損切りだけで継続する。**不採用**: run を失敗させる案（戦略の宣言の誤りは判断履歴に残して診断する対象であり、データ誤りと同じ扱いにしない。第4.2節が run を止めるのは部品の評価が `Failed` になった場合に限る）、丸め方向を反転して通す案（利益を上方に丸めない規則（第6.5節）に反する）。
- **管理要求が1件も返らなかった建玉は、初期の利確を持たないまま継続する**【提案】。`fixed_rr_take_profit` の評価が `Skipped`（入力欠損）で終わる場合がこれに当たる。架空の利確水準を埋めず、`ProtectionState.take_profit` を `None` のままにする。評価が `Skipped` であったことは表2（`EVALUATIONS`）に残る。`Failed` の場合は第4.2節の失敗の規則に従って run を止める。
- 同じ建玉への更新と決済要求が同時なら決済を優先し、更新は理由を記録して破棄する【合意済み】上位 §4.7.6。**run 末尾の規則が衝突の規則より優先する**【確定】（v1.3）。末尾では決済要求も `RUN_END` で受付前拒否されるため（第10.1節の手順3）、更新を `SUPERSEDED_BY_EXIT` にすると「押しのけた決済」が存在しないまま記録が残る。末尾では衝突の有無にかかわらず `RUN_END` で適用しない。**破棄の理由は `SUPERSEDED_BY_EXIT`**【確定】（2026-09-22 の人間の決定。PR #19。同じ PR で上位設計書 §4.7.14 と D02 §8.1 の表を改訂した）。既存の語はどれも意味が合わない（`POSITION_CLOSED` は閉じた建玉への要求、`RUN_END` は末尾、`PROTECTION_INVALID` は宣言の誤りであり、ここでは建玉は開いていて宣言も正しい）。取引機会が終端する `SUPERSEDED` と混同しないよう、決済（Exit）に押しのけられたことを名前に入れる。適用を試みてから捨てるのではなく**適用そのものを行わない**（建玉は決済されるので、その更新は一度も有効にならない）。表12（`MANAGEMENT_APPLICATIONS`）に `applied=False` とこの理由で残す。**不採用**: `POSITION_CLOSED` を流用する案（まだ閉じていない建玉に「閉鎖済み」と記録され、集計で本来の閉鎖済み拒否と混ざる）、理由を持たせずに記録だけ残す案（`ManagementApplication` は適用しなかった要求に必ず理由を要求する）。
- 閉じた建玉への要求は `POSITION_CLOSED` で拒否し、run 全体は止めない【合意済み】同節。
- **損切り水準の更新（トレーリング、`UpdateStop(stop_loss)`）の適用意味論**【提案】（v1.5、2026-09-22。D05 §12.1 の依頼3。段階3 の範囲で、段階2 の挙動は変えない）。D04 §11.2 が `UPDATE_STOP` を段階3 の要求種別として確定し（v1.9）、D05 §4.10 が「不利な向きへは動かさない」判定を部品側に置いた。エンジン側は次のとおり扱う。

| 事項 | 規則 |
|---|---|
| 適用先 | `ProtectionState` の `stop_loss` を置き換え、`version` を1増やす。既存の利確（`take_profit`）は触らない |
| 参照価格 | **受付が使うものと同じ `ReferenceQuote`**（第6.4節 手順3）を使う。すなわち、その判断時点までに rank 0 で処理し終えた**最新の執行足**から作り、**買いの損切りの検査には bid、売りの損切りの検査には ask** を読む（第6.4節 手順4 の保護水準の検査と同じ向き）。評価系列（戦略が見た足）ではなく執行系列から取るのは、水準に触れたかどうかを判定するのが執行系列だからである（第7.3節）。参照価格を作れない判断時点（完了した執行足が1本も無い）では**更新を適用せず**、理由 `DATA_ERROR` で表12 に残す |
| 検査 | 価格刻みへ丸め（第6.5節）、買いなら `stop_loss < 参照価格の bid`、売りなら `参照価格の ask < stop_loss`。**丸めた結果が現在の水準より不利になる更新は適用しない**（部品が有利な向きだけを返すのに、丸めで不利側へ動くことがあるため）。適用しなかった要求は表12 に理由 `PROTECTION_INVALID` で残し、run は止めない（上の保護水準の検査と同じ扱い）。**丸めた結果が現在の水準と同じ更新は「不利ではない」として適用する**（`version` は1つ進む）【確定】（v1.8、2026-09-25 の人間の承認。PR #35 の仮置き2）。部品は現在の水準より有利な値だけを返す（D05 §4.10）が、丸めで現在の水準と同じ値に戻ることがあり、そのときも適用しない理由にしない |
| 丸めの方向 | **建玉にとって不利にならない側へ丸める**。買いの損切りは切り下げ、売りの損切りは切り上げる。損切りを有利側へ丸めると、実際には触れていない水準で決済したことになる（第6.5節の「利益を上方に丸めない」と同じ向きの規則） |
| 適用の処理点 | **その要求を返した `step` で分ける**【確定】（Q25 決定、2026-09-23、選択肢1。上の「適用フェーズ」の規則と同じ分け方であり、`UpdateStop` にも例外を置かない）。**第1回の `step`（rank 4〜9、足の確定で起動する `exit`）が返した更新は受付（rank 10）の直前**に適用し、フェーズは `ADMISSION`。**第2回の `step`（rank 12、約定通知で起動する `exit`）が返した更新は `POST_FILL_EVALUATION`** に適用する（rank 10 は既に過ぎているため）。段階3 のトレーリング（第1回）を受付より前に効かせるのがこの決定の狙いであり、約定通知で起動する `exit` の扱いは段階2 から変えていない |
| `effective_from` | **次の執行足**。初期の保護水準の例外（上表の「初期の保護水準」）は当たらない。終値で計算した更新をその足の過去の高値・安値へ適用しない【合意済み】上位 §4.7.7。**次の執行足は、判断時刻以降に始まる最初の予定上の執行足**とする（受付の候補の始値と同じ求め方。第5.3節）【確定】（v1.8、2026-09-25 の人間の承認。PR #35 の仮置き3）。第2回の `step`（約定後の評価起動点）が返した更新も同じ足を使う。その足の高値・安値はまだ観測していないので、終値で計算した更新を過去へ当てることにはならない。1本後ろにすると、その足のあいだ建玉がどの損切りでも判定されなくなる。段階3 の宣言では第2回の `step` から更新は出ない。**次の執行足が予定に無いとき**（予定表の探索範囲を越えた場合だけ到達しうる）は、参照価格を作れないときと同じく**適用せず、理由 `DATA_ERROR` で表12 に残す**【確定】（v1.8、PR #35 の仮置き4） |
| 同じ判断時点の決済要求との競合 | 決済を優先し、更新は `SUPERSEDED_BY_EXIT` で適用しない（上の規則をそのまま使う。新しい理由コードは作らない） |
| 同じ判断時点に更新が2件 | 起こらない。`exit` 役割は `OutputRef` 1件のみ【合意済み】D04 §11.3 で、さらに**その使用箇所の足の確定の系列が1つであること**をコンパイル時に検査する（D04 §12 #14、D05 §5.6 の検査 g）。区間の違う起動条件を2件宣言すると同じ建玉に2件の更新が出て、最終的な水準が処理順に依存するため、その宣言を通さない |
| 適用結果の記録 | 表12 の適用結果（`ManagementApplication`）に**丸めた後の水準 `rounded_stop_loss`** を残す（列名は `application_rounded_stop_loss`）【確定】（v1.8、2026-09-25 の人間の承認。PR #35 の仮置き1）。初期の利確の `rounded_take_profit` と同じ扱いである。要求の値（列 `action_stop_loss`）と実際に建玉へ入った水準は丸めで違いうるので、両方を判断履歴から読めるようにする。適用しなかった要求では `None` |
| 根拠記録 | 適用した更新ごとに、利確と同じ種別 `PROTECTION_UPDATE` の根拠記録（表15）を1件残す。載せるのは、要求の根拠になった出力（`output_ids`）に加えて、**検査に使った参照価格の足**（`market_refs`）である【確定】（v1.8、2026-09-25 の人間の承認。PR #35 の仮置き5）。初期の利確の検査は約定価格だけを読むが、損切り水準の更新の検査は執行足の bid / ask を読むためである |

  **不採用**: 更新を約定した足から有効にする案（初期の損切りと同じ扱いにすると、終値で計算した水準をその足の過去の値動きへ適用することになり、上位 §4.7.7 に反する）、不利な向きの更新をエンジン側で有利側へ読み替える案（戦略の意図とエンジンの補正が判断履歴で区別できなくなる）。

#### 8.3.1 建玉の状態×出来事表（必須表。R1）

建玉（`Position`）の状態 `OPEN` / `CLOSED`（第3節の `PositionStatus`）と、それに付く保護水準（`ProtectionState`）について、第4.4節・第7節・本節の規則を状態×出来事に並べたもの（[全体計画書](fx_research_platform_overall_plan.md) §8.5 の表2）。保護水準の更新は建玉の状態を変えず、`ProtectionState.version` を進めるだけなので「変化なし」の欄に書く。本表は規則を足さない。

| 状態 ＼ 出来事 | 1. エントリー約定（rank 11） | 2. 保護水準の到達（rank 0。片側・足内競合） | 3. 既存建玉の始値 gap（rank 11 の手順1） | 4. 約定直後の gap・約定ずれ超過（rank 11 の手順4・5） | 5. 戦略の決済注文の約定（rank 11） | 6. 利確の設定 `SetTakeProfit` | 7. 損切りの更新 `UpdateStop` | 8. 全数量決済の要求 `ClosePosition()` | 9. 同じ判断時点の更新と決済要求の競合 | 10. 同じ判断時点の2件目の保護水準の更新 | 11. run_end の判断時点 | 12. 実行中の失敗（`DATA_ERROR`。停止判定を含む） |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 生成前 | → `OPEN`（初期の損切りを有効化、`effective_from` は約定した執行足。§4.4・§7.3・§7.5 の手順3） | 到達しない: 対象の建玉が無い（§7.3） | 到達しない: 同左（§7.5） | 到達しない: 手順4・5 は手順3 で初期化した新規建玉に対して行う（§7.5） | 到達しない: 決済注文は開いた建玉に対してだけ受け付ける（§8.3 の `ClosePosition()` の検査） | 到達しない: 管理要求は建玉を対象とする評価から生まれ、開いた建玉が無ければ `position_context` は `None` でランタイムの `on_missing` に従う（§8.4） | 到達しない: 同左（§8.4） | 到達しない: 同左（§8.4） | 到達しない: 同左 | 到達しない: `exit` は1件で足の確定の系列も1つに限る（§8.3、D04 §12 #14） | 変化なし（§10.1） | 変化なし（§10.4） |
| `OPEN` | 到達しない: 1建玉の制限により、開いた建玉があるあいだはエントリー注文が受け付けられない（§8.2） | → `CLOSED`（`CloseCause` は `STOP_LOSS` / `TAKE_PROFIT`、`IntrabarResolution` を残す。両側なら第7.4節の手順で決め、降りきれなければ損切り。§4.4・§7.3・§7.4） | → `CLOSED`（通常の損切り決済。§7.5 の手順1） | → `CLOSED`（gap なら通常の損切り、gap が無く約定ずれ超過なら `EMERGENCY`。両方なら損切りだけを実行し、約定ずれ超過は run manifest の警告に残す。`POSITION_OPENED` は配送しない。§7.5・§9.3） | → `CLOSED`（`STRATEGY_EXIT`。§4.4 の「決済約定」・§7.1） | 変化なし（`OPEN` のまま）: `take_profit` を設定し `version` を1増やす。`effective_from` は初期なら約定した足、それ以外は次の執行足。検査に失敗すれば適用せず `PROTECTION_INVALID` を表12 に残し、run は止めない（§8.3） | 変化なし（`OPEN` のまま）: `stop_loss` を置き換え `version` を1増やす。`effective_from` は次の執行足。不利になる丸めは `PROTECTION_INVALID`、参照価格か次の執行足が無ければ `DATA_ERROR` で適用しない（§8.3） | 変化なし（`OPEN` のまま）: `CloseRequest(STRATEGY_EXIT)` を直後の受付フェーズへ回す。建玉は決済約定まで開いている（§6.2・§8.3） | 変化なし: 決済を優先し、更新は `SUPERSEDED_BY_EXIT` で適用しない（§8.3） | 到達しない: 生成前の行と同じ理由（§8.3） | 変化なし（`OPEN` のまま）: 更新は `RUN_END` で適用せず、決済要求は `RUN_END` で受付前拒否する。未決済のまま含み損益を評価し最終 snapshot に残す。建玉割当も解放しない（§8.3・§10.1 の手順4・7） | 変化なし（`OPEN` のまま）: 架空の価格で閉じない。第2回の `step` で失敗した建玉は初期の利確を持たないまま残る（§4.2・§10.4） |
| `CLOSED` | 到達しない: 約定は新しい建玉を作る（§4.4） | 到達しない: 閉鎖状態と `PositionId` で二重決済を防ぐ（§7.5） | 到達しない: 同左（§7.5） | 到達しない: 同左（§7.5） | 到達しない: 対象建玉が先に閉じた決済注文は `POSITION_CLOSED` で取り消される（§5.1 の遷移6） | 拒否（run は止めない）: `POSITION_CLOSED` で拒否する（§8.3）。同じ始値で閉じた建玉には `POSITION_OPENED` を配送しないので、正常な経路では起きない（§7.5） | 拒否（run は止めない）: `POSITION_CLOSED`（§8.3） | 拒否（run は止めない）: `POSITION_CLOSED`（§8.3） | 到達しない: 開いた建玉への更新と決済の競合を扱う規則であり、閉じた建玉には出来事6〜8 の拒否が当たる（§8.3） | 到達しない: 生成前の行と同じ理由（§8.3） | 変化なし（§10.1） | 変化なし（§10.4） |

**v1.24 案（D29 実装 PR 3。スワップの計上）**: この表に足す列（日替わり・run の末尾・計上しない run の日替わり）は第20.9節（D29 §4.7 の表を写した）。

### 8.4 `position_context@v1` と `account_context@v1` の項目【提案】（D04 §5・D05 §4.2 の引き受け）

**クラスの置き場所は `strategy.records.payloads`**【提案】。この payload を読むのは `strategy.catalog` の部品（D05 §4.3(5) の `fixed_rr_take_profit`）であり、`strategy` は `backtest` を参照できない【合意済み】D01 §3.2。したがって型そのものを `backtest.domain` に置くことはできない。**項目を決めるのは本書**（エンジンが評価時点に供給してよい情報の範囲そのものだから、D04 §5 が本書へ委ねた）だが、**クラスは `strategy.records` に置き、`backtest.engine` が `RuntimeContextView` の実装としてその型の値を作って渡す**。**不採用**: `backtest.domain` に置いて部品から参照する案（依存規則違反）、`object` のまま渡して部品が属性名で読む案（D05 §6.2 の戻り値検査が実行時クラスを照合できない）。

`PositionContext`（`position_context@v1`）:

| 項目 | 型 | 供給の根拠 |
|---|---|---|
| `position_id` | `PositionId` | どの建玉についての評価かを部品が確認できる |
| `symbol` | `Symbol` | — |
| `direction` | `TradeDirection` | D04 §5 が挙げた項目 |
| `quantity` | `Quantity` | 同上 |
| `entry_price` | `Price` | 同上。固定リスクリワード比の起点 |
| `effective_stop_loss` | `Price` | **D05 §11 の差異1 が要求した項目**。リスク幅 `entry − sl` の計算に要る |
| `effective_take_profit` | `Price \| None` | 既に利確が設定済みかを部品が判別できる（段階3の再設定の抑止に要る） |
| `opened_at` | `ProcessingPoint` | 保有期間を読む部品（段階3の期間 Exit）の前提 |

`direction` に `TradeDirection`（D05 §3）を使い台帳側の `OrderSide` を渡さないのは、部品が読むのは戦略側の語彙であり、`OrderSide` は「買い建玉を決済する売り注文」のように建玉の方向と一致しない場面があるためである【提案】。対応は `LONG ↔ BUY`・`SHORT ↔ SELL` の1対1で、エンジンが `RuntimeContextView` の実装で変換する。

`AccountContext`（`account_context@v1`、段階2では使わない）:

| 項目 | 型 |
|---|---|
| `account_id` | `AccountId` |
| `currency` | `CurrencyCode` |
| `balance` | `Money` |
| `equity` | `Money` |
| `consumed_risk` | `Money` |

- 未約定注文の一覧・状態は**どちらにも含めない**【合意済み】上位 §4.7.12。`RuntimeInputRef(PENDING_ORDER)` は段階2の能力検査で拒否される【合意済み】D05 §5.2。
- `RuntimeContextView.position_context(at, position_id)` は、`position_id` が `None` なら開いている唯一の建玉を返す。開いている建玉が無ければ `None` を返し、ランタイムは `on_missing` に従う【合意済み】D05 §6.3。
- 読み取り時点 `at` より後に確定した値を含めない（先読みの禁止）。段階2の項目はいずれも約定または管理要求の適用で確定済みの値である。

### 8.5 通貨換算【提案】＋【合意済み】（Q7 決定、選択肢2。Q9 決定、選択肢1）

- 換算は**判断時点で利用可能な系列**から取り、不足時は拒否する【合意済み】全体計画 §5.4.4。将来の換算率を使わない。
- 換算率と観測時点は `ConversionRate`（D02 §4.5）で保持し、`RiskAssessment` と `CostEntry` に残す【合意済み】上位 §4.7.9 C。
- 適用時点は、予約額の計算（`ADMISSION`）、費用の口座通貨計上（約定の確定単位）、MTM 評価（`LEDGER_UPDATE` と末尾）の3か所【提案】。
- **段階2は換算が不要**である。ADR-0015 の縦断範囲は USDJPY・JPY 口座で、決済通貨（JPY）と口座通貨（JPY）が一致するため `ConversionRate` は率1の恒等換算になる。恒等換算でも経路を通すのは、段階3以降で経路を足すときに呼び出し側が変わらないようにするためである。
- **v1.20 案**（順 7。D17-4 (a)）: 適用時点に**決済の確定損益の計上**を加えて 4 か所にする。確定損益は決済約定の確定単位（第4.4節）の中で計上されるので、同じ単位の費用の計上と同じ処理点・同じ経路・同じ率で換算する。円以外の決済通貨の換算の実施（換算の snapshot・経路・式・記録）は第19節。
- **v1.24 案（D29 実装 PR 3。スワップの計上）**: スワップを計上する run では、適用時点に**スワップの付与**を加える（付与の処理点の率で口座通貨に直して固定する。仮置き 6【決定】）。古さとずれの上限は時価評価と同じで、換算できなければ run の失敗（第20.4節）。

#### 8.5.1 換算経路と観測時点のずれ【合意済み】（Q7 決定、選択肢2。Q9 決定、選択肢1）＋【提案】

2026-09-21 の決定により、**基軸通貨（`ConversionPolicy.pivot_currency`、初版は USD）を経由する2ホップまでの換算を許す**。直接のペアだけを許す案（提示時の推奨）より扱えるペアが広がる代わりに、**2本の系列の観測時点のずれを結果に残す規則**が要る。その規則を次のとおり定める。段階2（USDJPY・JPY 口座）は決済通貨と口座通貨が一致するため換算は率1の恒等換算であり、**本項の規則によって段階2の結果は変わらない**。

| # | 規則 |
|---|---|
| 1 | **経路の選び方は決定論的に固定する**。(a) 決済通貨と口座通貨が同じなら**恒等換算**（`legs=()`、`rate=1`、`observed_at=判断時刻`、`skew=0`）、(b) 直接のペア（`Symbol(from+to)` またはその逆）が snapshot にあればそれを1本使う、(c) 無ければ `pivot_currency` を経由する2本を使う、(d) それも無ければ換算不可として拒否する。同じ通貨対に対して常に同じ経路を選ぶ（先に見つかった方を使う、といった探索順依存にしない）。**恒等換算を `legs` が空の経路で表す**のは、`ConversionLeg` が `series` / `bar_key` / `observed_at` を必須にしており、参照する市場系列が存在しない恒等換算では架空の観測を書くことになるためである。**v1.20 案の読み替え**（D17-3a (a)）: (b) の「snapshot にあれば」を「run が読む承認済みの snapshot の集合（執行の snapshot と換算の snapshot）にあれば」と読む。向きは変えない（第19.2節・第19.3節） |
| 2 | **各ホップは判断時点で利用可能な最新の確定足から取る**。系列・足・項目の選び方は参照価格と同じ規則（第6.4節の手順3、`ExecutionPolicy.reference_quote_source`）に従う。将来の足を使わない【合意済み】全体計画 §5.4.4。**v1.20 案**: 脚は換算の通貨ペアの 1 分足の、処理点までに終わった最後に記録のある分から取る（決定 (18) (a)。15 分の境目では 15 分足の終値と同じ値。第19.4節） |
| 3 | **逆向きのペアは逆数を取り、`ConversionLeg.inverted=True` を立てる**。逆数化は丸めずに `Decimal` のまま保持し、丸めは最終的な `Money` への換算時に1回だけ行う（D02 §4.1 のカーネル精度で計算する） |
| 4 | **合成した換算率の観測時点は、各ホップの `observed_at` のうち最も古いもの**とする。換算率はいちばん古い脚と同じだけしか新しくないためであり、新しい方を採ると、古い脚の情報が「その時点で観測された」と読める記録になる |
| 5 | **ずれの大きさを `ConversionPath.skew`（各ホップの `observed_at` の最大差）として必ず記録する**。1ホップなら0。この値は根拠記録（表15）と `RiskAssessment` / `CostEntry` から辿れる |
| 6 | **ずれが `ConversionPolicy.max_observation_skew` を超えたら換算不可とし、その用途に応じて拒否する**。受付時（予約額の計算）なら `DATA_ERROR` で受付前拒否、費用の計上と MTM 評価なら run の失敗（第10.4節）。**上限の置き場所は換算ポリシーの項目 `max_observation_skew` とし、初版値は執行足1本分（15分）とする**【合意済み】（Q9 決定、選択肢1）。換算固有の設定を実行ポリシーやリスクポリシーに混ぜると、換算を変えたい実験が約定やリスクの版まで動かすことになる。初版値を執行足1本分にするのは、それより大きいずれを許すことが執行足1本分の値動きを見落とすことと同じだからである。**v1.21 案**（決定 (28) (a)）: ずれは**休場の時間を除いて**測る（2 本の脚の観測時刻の間のうち、取引カレンダーのセッションの中の時間だけを数える。規則 9 の古さと同じ測り方）。記録する `skew`（規則 5）は実際の差のまま。詳細は第19.5節。**v1.23 案**（決定 (32)）: 上限の値は実験設定の換算のポリシーに書く。円以外の決済通貨の実験設定は `PT30M`（執行足 2 本分）とし、ずれと古さが同じ項目を使う（仮置き C1-6・C5-1）。上の「初版値は執行足1本分」は初版値の記録として残す |
| 7 | **`ConversionRate`（D02 §4.5）は1本の率として持ち、経路は `ConversionPath` が持つ**。`ConversionRate(from_currency, to_currency, rate, observed_at, evidence)` の `rate` に合成後の率、`observed_at` に規則4の値、`evidence` に根拠記録への参照を入れる。D02 の型は改訂しない |
| 8 | **経路そのものは根拠記録に永続化する**。`EvidenceRecord.conversion_paths` に、その処理点で使ったすべての `ConversionPath`（各 leg の系列・足・率・観測時点・逆数化の有無を含む）を入れ、表15（`EVIDENCE`）として保存する。`ConversionRate` は合成後の1つの率しか持たないため、これを入れないと**規則4・5 が要求する情報が15表のどこにも残らず**、`RiskAssessment` と `CostEntry` から経路を再現できない |
| 9 | **v1.20 案**（D17-3b (a)）: **古さ（処理点の時刻 − `ConversionPath.observed_at`）が `max_observation_skew` を超えたら換算不可とし、規則6 と同じく用途に応じて扱う**（受付は `DATA_ERROR` の受付前拒否、費用の計上・決済の確定損益・時価評価は run の失敗）。恒等換算の古さは 0。上限ちょうどは許す。古さは休場の時間を除いて測る（観測時刻から処理点までのうち、取引カレンダーのセッションの中の時間だけを数える。週明け・run の末尾・祝日の休場をまたぐ処理点に同じく当たる。決定 (25) (a)。決定 (20) (a) はこれに統合した）。詳細は第19.5節。**v1.22 案**（決定 (31)）: 休場の時間に加えて、取引の通貨ペアの 1 分足に記録の無い分も古さに数えない（第19.5節）。**v1.23 案**（決定 (32)）: 上限は 30 分（執行足 2 本分。`max_observation_skew` = `PT30M`）。30 分ちょうどは許し、31 分は換算不可（第19.5節） |

**不採用**: 直接のペアだけを許す案（Q7 の選択肢1。実装は最小だが扱えるペアが狭く、段階3以降で JPY 以外の口座を試すたびに設計へ戻ることになる）、経路を実験設定で明示宣言させる案（Q7 の選択肢3。意図しない経路は避けられるが、段階2で使わない宣言型が増える）、3ホップ以上を許す案（ずれの合成が経路の本数だけ増え、上限の意味が経路ごとに変わる）、新しい方の観測時点を採る案（規則4の逆。記録が実態より新しく見える）。

段階2の実装では、(a) の恒等換算だけを通す経路を作り、(b)(c) の分岐と規則3〜6 は段階3で JPY 以外の口座を扱うときに使う。ただし `ConversionPath` と `ConversionLeg` の型、および規則4・5・8 の記録項目は段階2から置く（恒等換算でも `legs=()`・`skew=0` の経路として表15 に記録し、段階3で項目が増えないようにする）。

## 9. 記録（`trace`）

### 9.1 保存形式と書き出し【提案】

- 表形式データは Parquet、manifest は JSON【合意済み】ADR-0027。保存先は `runs/<run_id>/`。
- **`BacktestResult`（第9.4節）は `runs/<run_id>/result.json`（JSON）に保存する**【確定】（v1.11、2026-09-25 の人間の決定。R1-D06-3。いまの実装どおり）。`ResultWriter` が run manifest（`manifest.json`、第9.3節）と同じディレクトリに書き、別プロセスで評価するとき D07 はここを読む。読むときは同じディレクトリの `manifest.json` の時間足の定義も使う。JSON にするのは ADR-0027 の「manifest は JSON」に合わせるためである。**不採用**: run manifest に統合する案（実行条件の記録と実行結果が1つのファイルに混ざり、manifest の役割がぼやける）。
- 書き出しは `TraceSink`（`backtest.application.ports`）経由で、実装は `evaluation.adapters` または `app` が持つ【合意済み】D01 §4。`backtest` は polars も Parquet も直接触らない。
- **保存先 `runs/<run_id>/` は「存在すれば、何も書かずに失敗する」**【確定】（v1.12。成果物の書き込みを統一する根本対処 R4、R1-D06-2）。空のディレクトリも、前の実行が途中で落ちて残した書きかけのディレクトリも「ある」と数える（中身を見て続きを書くと新旧の表が混ざる）。検査は2回行う。(1) **実行前**: 構成ルート（`app.composition.execute_run`）が run の識別子を計算した直後、run を始める前に保存先が無いことを確かめる（`fs_store.require_run_directory_absent`）。(2) **書き出しの直前**: 判断履歴の書き出し口（`FileSystemTraceSink`）が最初の表を書く前に、保存先を**新しく作ること自体で**確かめる（`runs/` から保存先の親までにシンボリックリンクや別の種類のものがあれば、リンク先に書かずに失敗する）（`fs_store.reserve_run_directory` → `create_artifact_directory`。確かめた後に別の実行が作る隙間を残さない）。**成果物の根 `runs/`（`--out` の下の `runs`）そのものは利用者が指す置き場の一部であり、別ディスクへのシンボリックリンクでもよい**【確定】（2026-09-28 の人間の決定。PR #46）。リンクの検査は根の下（`<run_id>` 以降）だけに掛かる。根がリンクなら run と評価はリンク先に書き、置換（第9.3節）もリンク先の旧成果物を片付ける（リンク先が run の置き場そのものだからである）。**不採用**: 根のリンクも拒否する案（別ディスクに置く運用を `--out` で根ごと指す形に限ることになり、置き場の指し方を制限する）。根が既にあるなら（リンクの先が）ディレクトリでなければならず、根がまだ無いなら、根を作るときに通る**最も近い既存の祖先**（`--out` そのものなど）を同じ条件で見る。通常ファイルや先の無いリンクなら、実行前検査と書き出し前検査のどちらも同じ型付きの失敗で止まる（その下に成果物を書けない。未捕捉の例外にはしない）（v1.12、続行第6巡・続行 2 回目の指摘）。どちらの失敗も**型付きの構造エラー `ArtifactAlreadyExists`**【確定】（2026-09-25 の人間の決定。検査の置き場・2回の検査も同じ）（`evaluation.domain.errors`。基底は `EvaluationError` → `KernelValueError`）で、CLI は1行の失敗として表示し終了コード 1 で終える。案内には置換の指示（下）を書く。置換の指示（`--replace`）があるときは検査せず、第9.3節の置換の手順に従う。評価の保存先（D07 §8.2）も同じ書き込み前検査を通る。
- **行は平坦化して保存する**【提案】。各表の列は本書・D05 の型のフィールドに1対1で対応させ、入れ子の値は次の規則で開く。`ProcessingPoint` は `*_time` / `*_phase` / `*_sequence` の3列、`Reason` は `*_code` と `*_detail`（正規化エンコード文字列、D02 §9.3）の2列、`Money` は `*_amount`（文字列）と `*_currency`、`Decimal` と `Price` と `Quantity` は文字列、`UtcTime` は D02 §3.1 の文字列、ID 型は `__str__`。Decimal を浮動小数として保存すると再現性が壊れるため文字列にする【合意済み】ADR-0012。期間（`timedelta`）は**秒数の十進文字列**（D02 §9.3 v1.7 の注記。段階2で現れるのは換算経路のずれだけ）。
- **十進数の単一の列は、人が読める固定小数で書く**【確定】（2026-09-22 の人間の決定。PR #19）。ダイジェスト用の正規化エンコード（D02 §9.3）は `149.500` を `1495e-1`、`1000000` を `1e6` と書くため、判断履歴を人が読み下せない。そこで**数値の列だけ**を次の4つの規則で書く。

  1. **末尾ゼロを落とす**（スケールの決め方）。`Decimal("149.500")` も `Decimal("149.5")` も `149.5` になる。落とさないと、**同じ値が書き手の持っていた桁数によって別の文字列になり**、再実行の判断履歴を文字列のまま比べられない（第4.4節の「許容誤差は完全一致」）。
  2. **指数表記を使わない**。`Decimal("1E+6")` は `1000000`、`Decimal("5E-4")` は `0.0005`。小数点の前が空にならないよう `0` を補う。
  3. **負号は値が負のときだけ**先頭に付ける。ゼロは符号も桁も捨てて `0`（`-0` も `0.00` も `0`）。
  4. 固定小数で書くと長さが上限（1000 文字）を超える値は**書き出しを失敗させる**。固定小数で書けない大きさは人が読む形にならず、黙って別表記へ落とすと規則1 が崩れる（既定は失敗、ADR-0006）。段階2 の値（価格・数量・金額・率）はいずれも 30 文字に満たない。

  紙上トレース [T01](../traces/T01_paper_trace.md) が価格を `149.500` のように書くのは**値としての等価**（刻み4桁での読み合わせ）を示すためであり、保存される文字列は規則1 により `149.5` である【確定】（2026-09-22 の人間の決定。PR #19。末尾ゼロを落とす規則は変えない）。T01 の表記と判断履歴の文字列を直接比べるときは、`Decimal` に読み戻してから比べる。

  読み戻しは `Decimal(文字列)` で厳密に往復する（D07 §4.3 の `ColumnValueKind` による解釈がこれに当たる）。**この表記を使うのは数値の単一の列だけ**で、理由の型付き詳細（`*_detail`）と可変長の入れ子の列は、復号せずに文字列のまま比べる列なので**正規化エンコードのまま**にする。**不採用**: すべての列を正規化エンコードにする案（同じ値が常に同じ文字列になる利点はあるが、価格表を人が読めず、紙上トレースとの突き合わせが手作業でできない）、列ごとに固定のスケールを決める案（`149.500` のように桁数を揃えられるが、率や比のように刻みを持たない列のスケールを一般に定義できず、規則が列ごとの例外表になる）。
- **可変長の入れ子（`market_refs` / `conversion_paths` / `checks` / `hierarchy_checks` など、レコードの `tuple`）は、要素ごとに D02 §9.3 の正規化エンコード文字列にし、その文字列の `list` 列として保存する**【提案】。要素数が行ごとに変わるため固定の列へ開けず、かといって落とすと診断の実値が消える。ID の `tuple`（`output_ids` など）は `__str__` の `list` 列とする。正規化エンコードを使うのは、同じ内容から常に同じ文字列が出て再現性の比較ができるためである。**不採用**: 子表へ分ける案（表が15を超え、D07 が開く表が増える）、JSON 文字列にする案（`Decimal` の表現が正規化エンコードと二重になる）。
  - **【2026-12-28 注記（D65 の PR 3）】** 例の `hierarchy_checks` は `hierarchy_failures`（不合格の記録）と読む。文字列の作り方は変えない。件数の照合値も、合格・不合格の全件の同じ文字列から作る。
- **入れ子・複合・区分タグ付き union の列名の規則**【合意済み】（Q14 決定、選択肢1）。上の3例（`ProcessingPoint` / `Reason` / `Money`）は、いずれも次の規則1 の適用である。D07 §4.2 が読む列名は、この3件でちょうど確定する。

  1. **行そのものの型のフィールドには接頭辞を付けず、入れ子は `<フィールド名>_` を接頭辞として再帰的に開く**。`Position.opened_at`（`ProcessingPoint`）は `opened_at_time` / `opened_at_phase` / `opened_at_sequence`、`Position.realized`（`Money`）は `realized_amount` / `realized_currency`、`AttemptRejected.reason`（`Reason`）は `reason_code` / `reason_detail` になる。2段の入れ子も同じで、`AcceptedOrder.terms.reference_quote.price` は `terms_reference_quote_price` である。
  2. **区分タグ付き union は、規則1 のもとで `kind` フィールドがそのまま列になる**（D01 §8・ADR-0011 が union を `kind` フィールドを持つ dataclass の `Union` と定めているため、特別扱いを足さない）。列は**全変種のフィールドの和集合**とし、その行の変種に無い列は `None` にする。`EvaluationRecord.outcome` は `outcome_kind` ＋ `outcome_diagnoses` / `outcome_reason_code` など、`OrderRequest.payload` は `payload_kind` ＋ `payload_opportunity_id` / `payload_position_id` になる。**行そのものが union である表**（表5 `ATTEMPT_DECISIONS` の `AttemptDecision`）では接頭辞が付かないため、区分の列は `kind`、変種のフィールドは `order_id` / `reason_code` のように接頭辞なしで並ぶ。
  3. **複合表**（1行が複数の型からなる表10・11・12）は、**第9.2節の「正本の型」欄の先頭に書いた型を主**として接頭辞なしで開き、**従の型は `<型名のスネークケース>_` を接頭辞**にする。表10 は `RiskReservation` が主で `ReservationState.status` は `reservation_state_status`、表11 は `Position` が主で `PositionRiskAllocation.amount`（`Money`）は `position_risk_allocation_amount_amount` / `position_risk_allocation_amount_currency`、`RiskMeasurement.measured`（`Money`）は `risk_measurement_measured_amount` / `risk_measurement_measured_currency`、表12 は `ManagementRequest` が主で適用結果（第8.3節）の項目は `application_` を接頭辞にする。主と従が同名のフィールドを持つ場合も接頭辞で区別される（表11 の `position_id` と `position_risk_allocation_position_id`）。**接頭辞と子のフィールド名が同じ語になっても畳まない**（`amount` という名前の `Money` は `<接頭辞>_amount_amount` / `<接頭辞>_amount_currency` になる）。畳む例外を置くと、`Money` の2列のうち一方だけが短くなって対にならず、列名から型を復元できなくなる。

  **不採用**: union を正規化エンコード1列に畳む案（列は増えないが、区分別に集計するたびに復号が要り、D02 §9.3 が復号を定義していない）、複合表を型ごとの子表に分ける案（第9.2節が既に退けたとおり、表が15を超えて D07 が開く表が増える）。
- 全行が `run_id` を持つ【合意済み】上位 §4.7.15。

### 9.2 trace の行の種類【提案】

段階2で書き出す表は次の15件。**段階3 で足す表は本節の末尾にまとめる**（v1.5）。

**v1.24 案（D29 実装 PR 3。スワップの計上）**: 表23 スワップの付与（`SWAP_ACCRUALS`）を足した。**スワップを計上する run だけが書き、`BacktestResult.trace_tables` にも計上する run だけが載せる**（列の形は第20.6節）。計上しない run の表 1〜22 は今と同じ。

| # | `TraceTable` | 正本の型 | 主キー | 辿れる先 |
|---|---|---|---|---|
| 1 | `OUTPUTS` | `OutputRecord`（上位 §4.3.15） | `output_id` | `evaluation_id` |
| 2 | `EVALUATIONS` | `EvaluationRecord`（D05 §3） | `evaluation_id` | `request_id` / `opportunity_id` / `position_id` |
| 3 | `OPPORTUNITY_TRANSITIONS` | `OpportunityTransition`（D05 §3） | `(opportunity_id, at)` | `counterpart` / `attempt_id` |
| 4 | `ORDER_REQUESTS` | `OrderRequest`（上位 §4.7.15 A） | `attempt_id` | `opportunity_id`（エントリー）/ `position_id`（決済）/ `intent_output_id` |
| 5 | `ATTEMPT_DECISIONS` | `AttemptDecision` | `attempt_id` | `order_id`（受付時のみ）/ `assessment_ref` |
| 6 | `RISK_ASSESSMENTS` | `RiskAssessment` | `assessment_id` | `attempt_id` |
| 7 | `ORDERS` | `AcceptedOrder` | `order_id` | `attempt_id` / `reservation_id` |
| 8 | `ORDER_EVENTS` | `OrderEvent` | `event_id` | `order_id` / `fill_id` |
| 9 | `FILLS` | `FillRecord` | `fill_id` | `order_id` / `position_id`。**費用は区分別の金額列としても保存する**（下記、Q12 決定） |
| 10 | `RESERVATIONS` | `RiskReservation` ＋ `ReservationState` | `reservation_id` | `order_id` / `allocation_id` |
| 11 | `POSITIONS` | `Position` ＋ `PositionRiskAllocation` ＋ `RiskMeasurement` | `position_id` | `entry_fill_id` / `close_fill_id` |
| 12 | `MANAGEMENT_APPLICATIONS` | `ManagementRequest`（D05 §3）＋ 適用結果 | `(position_id, at)` | `position_id` / 元の `output_id` |
| 13 | `INTRABAR_RESOLUTIONS` | `IntrabarResolution` | `fill_id` | `position_id` / `parent_bar_key` |
| 14 | `LEDGER_SNAPSHOTS` | `LedgerSnapshot` | `at` | `open_position_ids` |
| 15 | `EVIDENCE` | `EvidenceRecord` | `evidence_id` | `output_ids` / `evaluation_ids` / `attempt_id` / `position_id` / `market_refs` / `conversion_paths` |

**約定1件ごとの費用を、区分別の金額列としても保存する**【合意済み】（Q12 決定、選択肢1）。`FillRecord.costs`（`CostEntry` の `tuple`）は第9.1節の可変長の規則により正規化エンコード文字列の `list` 列 `costs` になるが、D02 §9.3 は符号化だけを定義して復号を定義していないため、**その列からは区分別の金額を復元できない**（D07 §4.2）。そこで `CostKind` の3区分それぞれについて、**口座通貨での計上額**を `Money` の平坦化規則で2列ずつ足す。

| 列 | 内容 |
|---|---|
| `cost_commission_amount` / `cost_commission_currency` | 手数料（`COMMISSION`）。balance に反映済み |
| `cost_slippage_in_price_amount` / `cost_slippage_in_price_currency` | 執行モデルの滑り（`SLIPPAGE_IN_PRICE`）。価格に反映済みの参考値で balance から控除しない（第7.6節） |
| `cost_spread_in_price_amount` / `cost_spread_in_price_currency` | 提示価格の幅（`SPREAD_IN_PRICE`）。同じく参考値 |

`costs` 列は**そのまま残す**。原通貨額と換算根拠（第7.6節）は区分別の列に入らず、正規化エンコード列が引き続きその正本である。該当する区分の `CostEntry` が無い約定では、その区分の2列を**どちらも `None`** にする（金額 0 の `CostEntry` が記録された場合と区別するため）。読む側は D07 v2.0（段階4。他文書が「D07 v0.2」と呼んでいた版）で、取引単位の費用と入場費用を含む取引損益に使う（D07 §7.3）。段階2 の D07 は run 単位の集計（第10.3節の `cost_breakdown`）だけを使うため、この列が増えても段階2 の指標は変わらない。**不採用**: 正規化エンコード列の復号規則を D02 §9.3 に足す案（符号化の正本に復号の責務が増え、区分別に読むたびに文字列の解析が要る）、費用を子表に分ける案（表が15を超える。第9.1節と同じ理由）。

**予約の表（表10）と建玉の表（表11）は、run の終わりに最終状態を1行ずつ書く**【確定】（2026-09-22 の人間の決定。PR #19）。主キーは `reservation_id` / `position_id` であり、状態が変わるたびに行を足すと同じ主キーの行が複数でき、主キーとして読めなくなる。状態の移り変わりそのものは注文イベントの表（表8）と約定の表（表9）が処理点付きで持っており、そこから復元できる。**不採用**: 状態が変わるたびに行を足す案（主キーが一意でなくなり、D07 §10.2 の整合検査が書けない）、状態遷移用の子表を足す案（表が15を超え、D07 が開く表が増える。第9.1節と同じ理由）。

**ID 連鎖で辿れること**（機会 → 試行 → 注文 → 約定 → 建玉 → 管理要求、および予約）を、表3・4・7・9・11・12・10 の外部キーで満たす。**受付前拒否でも連鎖が切れない**のは、`OrderRequest` を表4として必ず保存するためである（上位 §4.7.15 A が「受付前拒否もこの記録に紐付く」と定めている）。`AttemptRejected` は `AcceptedOrder` を作らないため、発端の取引機会は表4の `opportunity_id` からだけ辿れる【合意済み】全体計画 §5.4.5。**根拠記録は表15 `EVIDENCE` に置く**【提案】。`EvidenceRef`（D02 §9.2）は `evidence_id: EvidenceId` だけを持ち、表1・2・4 の主キーは `OutputId` / `EvaluationId` / `AttemptId` であるため、`EvidenceRef` から直接それらの行を引くことはできない。そこで上位 §4.7.15 が定める根拠記録の内容（入力の出力 ID、市場データの snapshot・系列・区間・項目、読取時点、口座 snapshot、使用した設定の版）を `EvidenceRecord` として型付きで保持し、**そこから表1・2・4・12・14 へ自然キーで辿る**。`EvidenceId` の採番は `backtest.trace`【合意済み】D02 §7.1。`RiskAssessment.assessment_id` も同じ `EvidenceId` の採番列から取り、審査記録それ自体が1件の根拠記録であることを表す。**不採用**: 表1・2 の行に `EvidenceId` を足す案（`OutputRecord` と `EvaluationRecord` は D05 が正本であり、記録の都合で戦略側の型にエンジン側の識別子を足すことになる）、自由記述のログにする案（型付きで辿れない記録が増え、上位 §4.7.15 の「説明文だけのログではない」に反する）。

**段階3 で足す表（v1.5、2026-09-22。D05 §12.1 の依頼4）**【提案】。D05 v2.0 が待機・遡り・確認の意味論を確定したので、その記録の置き場所を決める。段階2 の15表は**1つも変えない**。

| # | `TraceTable` | 正本の型 | 主キー | 辿れる先 |
|---|---|---|---|---|
| 16 | `WAIT_EVENTS` | `WaitEvent`（D05 §3） | `(request_id, at)` | `request_id` → 表2 の評価記録 |
| 17 | `INPUT_SUBSTITUTIONS` | `SubstitutedInput`（D05 §3）＋ その要求の `evaluation_id` | `(evaluation_id, input_name, source_index)` | `evaluation_id` → 表2、`used_output_id` → 表1 |
| 18 | `CONFIRMATION_ATTEMPTS` | `ConfirmationAttempt`（D05 §3） | `(opportunity_id, bar_key)` | `opportunity_id` → 表3、`request_id` → 表2 |
| 19 | `VALIDITY_RECHECKS` | `ValidityRecheck`（D05 §3） | `(opportunity_id, at)` | `opportunity_id` → 表3、`output_id` → 表1 |

- **待機の出来事（表16）の種類の語彙は D05 §3 の `WaitEventKind` が正本である**（v1.7）。待機に入った・入力が届いた・再開した・期限に到達した・追い越された・run 末尾で閉じた、に加えて、**受け取った取引機会が待機のあいだに終わったので閉じた（`OPPORTUNITY_ENDED`）**の7種類である（2026-09-24 の人間の決定。D05 v2.5 §6.8 の手順2）。閉じた要求の評価記録（表2）は見送り（`Skipped`）であり、「なぜ閉じたか」は表16 の種類で読む。
- **待機の出来事（表16）を評価記録と別の表にする**【提案】。1つの評価要求が待機・到着・再開・期限到達・追い越しで複数の出来事を持つため、表2 の1行に畳めない。主キーを `(request_id, at)` にするのは、同じ要求の出来事が処理点で一意に並ぶからである（処理点の番号はエンジンが振り直す。第4.4節）。
- **遡った入力（表17）の主キーに接続元の位置を含める**【提案】。1つの入力名に複数の接続元を書けるため（D04 §4.1 の `arity`）、同じ評価で同じ入力名の2つの系列を遡ると行が2件出る。入力名までを主キーにすると片方が上書きされ、実際に代用した観測が判断履歴から消える。`SubstitutedInput` が持つ `source_index`（D05 §3）を鍵に含めて一意にする。**行の形は、`SubstitutionOwner(evaluation_id)` を主、遡った入力（`SubstitutedInput`）を接頭辞なしの従とする複合行（`CompositeRow`、第9.1節）とする**【確定】（v1.8、2026-09-25 の人間の承認。PR #35 の仮置き7）。`SubstitutedInput` 自体は `evaluation_id` を持たない（評価記録の `substitutions` の要素である）ので、表を独立させると親の評価が行から読めなくなる。エンジンが評価記録の識別子を主として組み合わせ、列は `evaluation_id` と遡った入力の項目になる。
- **遡った入力（表17）を独立させる**【提案】。表2 の `EvaluationRecord.substitutions` は可変長の入れ子であり、第9.1節の規則なら正規化エンコード文字列の `list` 列になる。遡りは「どの足を代わりに読んだか」を区分別に集計する対象（D07）なので、復号せずに読める形が要る。表9 の費用を区分別の列へ開いたのと同じ理由である。
- **確認試行（表18）を独立させる**【提案】。`OpportunityLifecycle.attempts` は機会1件につき期限までの本数だけ並ぶため、表3（取引機会の遷移）の行には収まらない。主キーを `(opportunity_id, bar_key)` にできるのは、**同じ機会・同じ確認足について作る評価要求が1件だけで、試行も1件だけだから**である【合意済み】D05 §7.7。入力が足りずに待機へ入った試行は `WAITING` で始まり、再開して決着したときに**同じ1件の結末が置き換わる**（D05 §7.7）。したがって待機をはさんでも行は増えず、表18 には**その確認足についての最後の結末**が1行だけ残る。待機の経過は表16（待機の出来事）と表2（評価記録）が処理点付きで持つ。**エンジンは `RuntimeStepResult.confirmation_attempts` を受け取って表18 を書く**【確定】（Q25 と同じ日の Q26 決定、2026-09-23、選択肢1。D05 §3・§6.2 の手順10）。戦略ランタイムが返すのは**その `step` で作った・書き換えた試行だけ**なので、エンジンは主キー `(opportunity_id, bar_key)` で**既存の行を置き換える**（同じ鍵の行を足さない）。run 末尾にまとめて受け取る形にしないのは、run が途中で失敗したときに確認の経過が1行も残らないためである。
- **損切り水準の更新は表12 をそのまま使う**【提案】。`UpdateStop` は `ManagementAction` の区分であり、表12 は既に区分タグ付き union を全変種のフィールドの和集合として開く規則を持つ（第9.1節の規則2）。新しい表を足すと、同じ建玉への保護水準の要求が2つの表に分かれる。列は、区分タグ付き union の規則で要求の側に `action_stop_loss` が、適用結果の側に丸めた後の水準 `application_rounded_stop_loss` が増える（後者は v1.8、PR #35 の仮置き1。第8.3節）。
- **取引機会の有効性の再検査（表19）を独立させる**【提案】。再検査は**評価の外側**（確認評価の P4 と、注文意図を作る直前の P5）で走るため、評価記録（表2）の行にならない。遷移記録（表3）にも収まらない。遷移記録は条件が**不成立になった**場合にしか作られず、「読めなかったので今回は見送った」「読めなかったので run を失敗させた」を表せないからである。この表が無いと、D04 §6.3 が段階2 で禁じていた「発注要求まで有効であり続けることを求める束縛に `Error` を書いた宣言」を解除したときに、**判断履歴のどこにも残らないまま run が止まる**経路が戻ってくる（D05 §7.3）。主キーを `(opportunity_id, at)` にできるのは、同じ機会について同じ処理点で同じ束縛を2回読まないからである。
- **上流の出力を履歴窓で読んだことは新しい表に残さない**【合意済み】D05 §6.12（2026-09-22 の人間の決定 Q18、選択肢2）。読んだ上流の出力はすべて表1 に `output_id` 付きで残っており、保持と打ち切りの規則が決定論であるため、評価記録の判断時刻と保持本数の計画から読んだ窓を復元できる。**段階3 の表は16〜19 の4件で、合計19件になる**。

**表の件数の上限について**【提案】。第9.1節と第9.2節は「表が15を超える」ことを子表への分割の不採用の理由にしていたが、それは**段階2 の同じ内容を親子に割る**ことへの理由であり、段階3 で新しく生まれる記録に表を足すことを禁じるものではない。表16〜19 はいずれも段階2 に存在しない記録である。

**v1.11 で足す表と列**【確定】（2026-09-25 の人間の決定。D03 v1.11 の R1-D03-3、D05 v2.10 の R1-D05-3・5・6）。**実装は後続の実装 PR（判断履歴に表と列を足す PR）で行う**。本版の時点の実装は、表20 を書かず、下の列も書き出さない。

| # | `TraceTable` | 正本の型 | 主キー | 辿れる先 |
|---|---|---|---|---|
| 20 | `PUBLICATIONS`（公開記録） | `PublicationRecord`（D03 §3.6。`bar_key` / `bar_end` / `scheduled_at` / `available_at`） | `bar_key` | `bar_key` → 足の自然キーを持つ列（表18 の `bar_key` など） |

- **表20（公開記録）**: 遅延シナリオを当てた結果、各足が実際にいつ見えるようになったかを足1本につき1行残す（上位 §4.3.13、D03 §3.6）。予定の公開時刻と実際の公開時刻の差が遅延の効果であり、判断履歴だけで確かめられる。確認の開始足（D05 §7.7）の検算にも使う。`BarKey` は第9.1節の規則1 で開く。追加後、判断履歴の表は**20件**になる。
- **表3 の生成の行に2列を足す**: 確認の開始足 `confirmation_start_bar` と確認期限 `confirmation_deadline_at`（D05 v2.10 §3 の `OpportunityTransition` の改訂）。生成の行（`from_state=None`）だけが値を持ち、他の行は `None`。期限は区分タグ付き union（`WaitDeadline`）なので第9.1節の規則2 で開く。これで期限切れ（`EXPIRED`）と開始足の除外を判断履歴だけで検算できる。
- **表16 の「待機に入った」行に1列を足す**: 固定した足 `pinned_bars`（D05 v2.10 §3 の `WaitEvent` の改訂。入力名と足の組）。要素数が行ごとに変わるので、第9.1節の可変長の入れ子の規則で正規化エンコード文字列の `list` 列にする。`Mapping` を要素に分ける単位と並び順は次のとおり決める（第9.1節の規則はレコードの `tuple` だけを対象にしているため）。**要素は入力名と足の組1つ**で、2要素の配列 `[入力名, BarKey]` を D02 §9.3 の正規化エンコードで文字列にする。**並び順は入力名の Unicode コードポイント昇順**（D02 §9.3 がオブジェクトのキーを整列する順と同じ）。実装の辞書の挿入順に依存させないためである。`WAIT_STARTED` 以外の行では空。**待機期限は足さない**（表2 の `outcome_deadline_at_*` に既にある）。
- **表19 には生成時点の行も並ぶ**: 取引機会を作る時点で値を固定する束縛が読めず、見送りの方針で機会を作った場合、`MISSING_SKIPPED` の行が生成の処理点で1件残る（D05 v2.10 §7.3）。行は読めなかった束縛1つにつき1件で、束縛ごとに新しい処理点を振る（D05 v2.10 §7.3）ので、主キー `(opportunity_id, at)` は変わらない。

### 9.3 run manifest【提案】

JSON。項目は次のとおり【合意済み】全体計画 §5.4.5 を具体化する。

**v1.24 案（D29 実装 PR 3。スワップの計上）**: 入力の群（`RunConfig`）に値の版の参照 `swap_table_ref` を足した。**`None` のときはキーを書かず `ConfigDigest` の材料にも入れない**（換算の snapshot と同じ作り方。D29 §3.6）。`swap_modeled` は値の版の参照の有無と一致する（第20.7節）。

| 群 | 項目 |
|---|---|
| 識別 | `run_id`、`config_digest`、`code_digest`、`lock_digest`、`env_digest`、git commit と dirty 状態（識別子には含めない、ADR-0006） |
| 入力 | `snapshot_ref`、`strategy_ref`、`compiled_ref`、`run_interval`、`execution_series`、`seed`、**`account`（`AccountSpec` の3項目。特に `initial_balance`）** |
| 入力（2026-10-21 改訂で足す項目） | **run の終わり方**（`MARK_TO_MARKET` / `CLOSE_ALL`。下の改訂の段落） |
| 入力（v1.18 案で足す項目） | **封印の snapshot と partition の並び**（空でないときだけ書く。最終検証の run だけ。下の v1.18 案の段落） |
| 入力（v1.20 案で足す項目） | **換算の snapshot**（`None` でないときだけ書き、そのときだけ `ConfigDigest` の材料に入れる。決済通貨が口座通貨と違う run だけ。第19.2節） |
| ポリシー | `risk_policy_ref`、`execution_policy_ref`（`entry_delay_bars`・Δ・有効時間・`resolution_hierarchy`・`reference_quote_source` を含む）、`cost_model_ref`（`swap_modeled=False`）、`conversion_policy_ref`（`pivot_currency`・`max_observation_skew`）、`delay_scenario_ref`、`symbol_spec_ref`、`calendar_ref`、`timeframe_def_refs` |
| 実行の構造 | `BACKTEST_PHASES` のフェーズ集合（D02 §3.3 の要求）、`IdAllocator.snapshot()`（D02 §7.3） |
| 足内競合 | `resolution_hierarchy`、`UNRESOLVED_SL_PRIORITY` の件数と割合（ADR-0030） |
| 能力検査 | **`DataCapabilityReport` の全体**（`compiled_match`、`IntegrityReport`、`HierarchyCheckResult` の全件、`runnable`、`reason`、v1.15 で足した `sources`（出所の内訳））。要約に畳まない。**【2026-12-28 注記（D65 の PR 3）】** `HierarchyCheckResult` の全件は、件数と照合値（`hierarchy_summary`）と不合格の全部（`hierarchy_failures`）に替えた（D65 の決定 1・2、第4.6節）。報告に書式の番号 `schema_version`（2）を足し、番号の無い報告は、全件を持つ古い書式として読む。ほかの項目は、今までどおり要約に畳まない。**【2027-01-01 注記】** `sources` を足して、番号を 3 にした（第10.5節の手順2b の注記の 6） |
| 診断 | **`warnings`（文章の列）**。理由コードの語彙に当てはまらない診断をここに残す |
| 状態 | `RunStatus`、失敗時の `Reason` |

**【2027-01-01 注記（失敗した run の理由の種類。ブランチ `fix/audit-2-engine-and-aws`。仮決定（merge で確定））】** 上の表の「状態」の群に、項目 `reason_kind` を足す。`RunStatus` が `FAILED_DATA_ERROR` の run だけが書き、ほかの run の記録票の形は変わらない。値は、換算が原因なら `CONVERSION_<種類>`（第19.5節の検査の種類: `NO_ROUTE`・`NO_OBSERVATION`・`SKEW_EXCEEDED`・`STALENESS_EXCEEDED`）、ほかの原因なら `OTHER`。時刻・長さ・率は書かない。今までの `reason` は理由コード（`DATA_ERROR`）だけで、換算が原因かを後から見分けられなかった。読むのは Voyager Research Engine の `CONVERSION_STALE` の検査（[D25](D25_research_runner_and_queue.md) 第4.6節）。`run_id` の材料には入らない。

**「診断として残す」の残す先は run manifest の警告群とする**【確定】（2026-09-22 の人間の決定。PR #19）。第7.5節の手順6 は、始値の gap による損切りと約定ずれ超過が重なったとき「約定ずれ超過は診断として残す」と定めるが、残す先を特定していなかった。理由コード（D02 §8.1）はどれも意味が合わず、判断履歴の表に列を足すと、その列を持つ表がこの1件のためだけに広がる。警告群は**実行ごとに0件以上の文章**を持つ項目で、run 全体の診断を読む側が1か所で拾える。なお段階2 の算術ではこの重なりは成立しない（買い建玉では、gap 損切りは始値が損切り水準以下であることを要し、約定ずれ超過は始値が参照価格＋許容幅より上であることを要する。損切り水準は受付時の妥当性検査で参照価格より下と決まっているため両立しない）。設計が定める分岐なので実装は残す。**不採用**: 新しい理由コードを足す案（理由コードは状態遷移の理由の語彙であり、どの遷移にも紐付かない診断を入れると「状態と理由は別フィールド」の体系が崩れる。上位 §4.7.14）、判断履歴の表に列を足す案（1件の診断のために表の列が増え、D07 の入力契約が広がる）。

**実行の出どころ（コード・依存 lock・環境のダイジェストと git の状態）は、実行ユースケースの必須の入力とする**【確定】（2026-09-22 の人間の決定。PR #19）。これらは設定ではなく実行環境の事実であり、`RunId` がこの4つのダイジェストから決まる以上（ADR-0006）、空のままでは識別子が成り立たない。実際に算出して渡すのは `app`（段階2 の3本目の CLI）である。

**置換（明示の指示があるときだけ）**【確定】（v1.12、R1-D06-2。ADR-0006 の具体化。段階2 の実装どおり）: 置換の指示は **`odyssey-fx run --replace`**（実行ユースケースへは書き出し口の `replace=True` として渡る）で、既定は失敗である（第9.1節）。置換するときは書き出しの直前に、(1) 旧 run manifest（`manifest.json`）を**次の世代の名前 `manifest.replaced.<NNN>.json`**（3桁以上の世代番号。001 から欠番なく増え、次の番号は「既に残っている世代の数 + 1」）として同じディレクトリへ写し、(2) 旧ディレクトリ直下のファイル（残した世代と、v1.12 より前の置換が残した番号の無い `manifest.replaced.json` を除く）を消し、(3) **評価の成果物（`eval/`）を畳む**。判断履歴だけを書き直すと、同じ実行の識別子の下に前の判断履歴から作った指標が残るためである。**旧 manifest はすべての世代を残し、既存の世代ファイルは決して上書きしない**【確定】（v1.12、2026-09-25 の人間の決定）。**置換の手順の先頭で、現在の `manifest.json` の有無に依らず必ず1回**、残っている世代が 001 から欠番なく並んでいる（`manifest.replaced` で始まる名前が、番号の無い旧形式を除いてちょうど `001`〜`N` の正規の名前である。`01`・`abc` など表記の崩れた名前も候補に数える）ことを確かめ（manifest の無い書きかけの run も同じ。2026-09-25 の人間の決定）、成果物の根 `runs/` が既にあるのにディレクトリでない（第9.1節）か、`runs/<run_id>` 自体がシンボリックリンク、またはディレクトリでないものなら、置換はそれに触れずに失敗し、**run ディレクトリ直下のすべての項目**が「リンクでない通常のファイル（旧 manifest・残した世代・番号の無い旧形式 `manifest.replaced.json`・19表・`result.json`）」か「リンクでないディレクトリの評価の成果物（`eval`）」のどちらでもないとき（リンク、`eval` 以外のディレクトリ、その他の種類）も、何も作らず何も消さずに失敗し（名前を知っている項目だけを見ると、表の名前のディレクトリなどを片付けの途中で書き込みが失敗して新旧の混ざった run が残る。v1.12、続行 2 回目の指摘）、欠番・表記の崩れがあれば**何も作らず何も消さずに `ArtifactAlreadyExists` で失敗する**（壊れた履歴に次の世代を足さない）。(1) の作成と存在の確認は1つの操作（排他的な作成）で行い、次の世代の名前のファイルが既にあれば（確かめた後に別の置換が作った場合）、**何も消さず何も上書きせずに `ArtifactAlreadyExists` で失敗する**（R4 の「存在すれば失敗」）。**同じ run を2つのプロセスが同時に置換すること（`--replace` の並行実行）は設計の対象外である**【確定】（2026-09-25 の人間の決定。PR #46）。置換の開始から書き終わりまでの排他は行わず、並行した置換の結果（成果物の混在や、同じ旧 manifest を記録した2つの世代）は保証しない。排他的な作成が守るのは、既存の世代ファイルを上書きしないことだけである。(1) を (2)・(3) より先に行うので、旧 manifest を残せなければ旧成果物は消えない。置換の指示を持つのは run の成果物だけで、評価の成果物（D07 §8.2）と snapshot（D03 §3.7.2）は持たない（R4）。

`ConfigDigest` の対象は「識別」を除く上表の**入力とポリシーの群**とする【提案】（D02 §9.2 が「項目は D06」と委ねた範囲）。口座仕様（`AccountSpec`）を入力群に含めるのは、初期残高だけを変えた実行は数量・損益・資産推移がすべて変わるのに、含めないと同じ `ConfigDigest` と `RunId` になり、別の結果が同じ `runs/<run_id>/` を指すためである。`RunId = digest(ConfigDigest, CodeDigest, LockDigest, EnvDigest)`【合意済み】ADR-0006。

**【2026-10-21 改訂】****run の終わり方**（2026-10-21 の人間の方針変更に対応する改訂（[D13](D13_research_policy_v3.md) §4.5・§4.6、R-9、決定 D13-5 (b)・D13-22 (a)・D13-23 (a)、仮置き 6・22・28））: `RunConfig` と run manifest の入力の群に run の終わり方を足し、`ConfigDigest` の入力にする。**既定値（`MARK_TO_MARKET`）も含めて常に入れる**（D13-23 (a)。上の「入力とポリシーの群の全項目」の規則を例外なく保つ）。口座仕様を入力の群に入れたのと同じ理由で、終わり方だけが違う run（例: 連続口座の検証経路の区間の run と、同じ区間・同じ試行・同じ初期残高の独立口座の run）が同じ `RunId` になり、決済していない run の成果物を区間の run として再利用したり、保存先が既にあるとして止まったりすることを防ぐ（D13 §4.5 の「run の識別子」の行）。独立口座の run（D09 の単位の run）と単一実行の実験の run は `MARK_TO_MARKET` で今のまま、連続口座の検証経路の区間の run（D09 §6.4 の改訂）は `CLOSE_ALL` で、合成が単位の種類から決める（D13 §4.6 の表 3）。run の間で状態を渡す終わり方・始まり方は足さない（D13-22 (a)）。

**帰結**（実装 PR で扱う。D13 §6.5 の R-9）: (1) PR #93 の固定値テスト（`tests/integration/app/test_mt5_run_identity.py`）の期待値 3 つ（`run_id`・結果のダイジェスト・判断履歴のダイジェスト）が変わるので取り直し、判断履歴が `run_id` 列以外で変わらないことを同時に確かめる。(2) 記録票は実験の `ConfigDigest` を事前に固定する（D07 §19.2）ので、既存の実験の版（順 2・順 3 のもの）は記録票の `ConfigDigest` が合わず、同じ版番号では再実行できなくなる（記録票の保存で「同じ版で内容違い」として止まる。D07 §19.3・§19.4、検査 P3 `PREREGISTRATION_UNCHANGED`、`MANIFEST_CONFLICT`、終了コード 5）。再実行は新しい版番号で行う。(3) ADR-0006 が言う `ConfigDigest` によるコード版をまたいだ比較は、変更の前後で同じ設定の run が別の値に分かれる。前後を比べるときは終わり方の項目を除いて比べる。対処の細部は実装 PR の範囲である。

**【v1.18 案】封印の snapshot と partition の並び**（2026-10-30。PR #117 の要決定 A への人間の決定「(a) RunConfig に封印の並びの参照を足す（推奨）」。原文は D09 第17.9.1節の 3 回目。最終検証の run での使い方は D09 第9.10.14節）:
1. **`ConfigDigest` の材料**: 並びが**空でないときだけ**入れる。空のときは、正規化エンコード（D02 §9.3。dataclass をフィールド名の mapping にする）の mapping からこの項目のキーを除いてダイジェストを取る（終わり方の項目を除いて旧い形のダイジェストを作る照合と同じ作り方）。除いた mapping は v1.18 案より前の `RunConfig` の mapping と同じなので、**既存のすべての run（単一実行の run、探索の単位の run、連続口座の経路の区間の run）の `ConfigDigest`・`RunId` は変わらない**（人間が選んだ候補 (a) の、PR #117 の本文の説明「空のときは識別子の材料に入れないので、既存の run の識別子は変わりません」）。旧い run manifest の照合（終わり方の項目の無い形。上の改訂の段落の帰結）も、空の並びのキーを同じく除いた mapping で取るので、値は変わらない。
2. **上の「入力とポリシーの群」の規則と D13-23 (a)「既定値も含めて常に入れる」との関係**: 本項目は人間の決定による例外で、ほかの項目の扱いは変えない。例外にしても識別子は衝突しない。空の並びの run と空でない並びの run は mapping のキーの有無が違うのでダイジェストが別になり、空でない並びどうしは中身が違えば別になる。D13-23 (a) が防いだ「違う run が同じ `RunId` になる」ことは起きない。
3. **空でないとき**: 並びの全体（要素ごとの snapshot の識別子と partition の識別子）を材料に入れる。同じ候補・同じ試行・同じ区間でも、読んだ封印データ（snapshot と partition）が違えば `RunId` が違う。run の識別子が読んだ封印データまで覆い、再現できる（要決定 A の (a) の説明）。
4. **run manifest**（仮置き R4b-5）: 空でないときは入力の群に並びの全体を書く。空のときは項目を書かない（既存の run manifest と、これから作る並びの無い run の manifest の形を変えない）。
5. **変えないもの**: 置換（`--replace`）の規則、成果物の置き場、能力検査の報告の形。最終検証の run の成果物の置き場と、やり直しで前の試みの途中の成果物を退ける規則は D09 第9.10.2節・仮置き R2-24 のまま。

**帰結**（実装 PR（D15 の R4b）で扱う）: (1) 固定値テスト（`tests/integration/app/test_mt5_run_identity.py` ほか、`run_id` を固定値で持つテスト）の期待値が**変わらない**ことを確かめる。(2) 並びだけが違う 2 つの `RunConfig` の `ConfigDigest` が違うこと、空の並びの `ConfigDigest` が項目を足す前の値と同じことをテストする。(3) run manifest の読込は、並びの項目が無い manifest を空の並びとして読む。

### 9.4 `BacktestResult`【提案】

**【2026-12-21 注記】D50（スプレッドを時間で変える）の実装 PR 4**（本節の表と文は変えない）: 表を読めた幅の表を使う run だけ、項目 `spread_table_materials`（`{tick, column, both}`）を持つ。執行の通貨の表の全部のマスの、観測のある取引日を材料（tick だけ・1 分足のスプレッドの列（補正つき）だけ・両方）で分けた数の和（マスと取引日の組の数。値ではない）で、仮定付きの印の材料の行に使う（D50 第6.1節・第14.4節。D50 の実装 PR 4 の確認ページ 2 回目の答え 3 = B、3 回目の 14 = A、4 回目の 19 = A）。研究期間の表の分だけで、封印の期間の部分の件数は持たない（3 回目の 12 = A）。run の識別子と run manifest には入れない（run の識別子は変わらない）。固定の幅の run と、表が読めずに止まった run は持たない（`result.json` にもキーを書かない）。

評価基盤へ渡す正規化 DTO。評価側はこれを改変しない【合意済み】全体計画 §5.4.5。

| 項目 | 内容 |
|---|---|
| `run_id` / `manifest_ref` | run manifest への参照。`BacktestResult` 自体は `runs/<run_id>/result.json` に保存する（第9.1節、v1.11） |
| `status: RunStatus` | 正常完走か失敗か |
| `trace_tables: Mapping[TraceTable, str]` | **第9.2節の表すべての Parquet パス**（段階2 は15表、段階3 は19表。v1.5。v1.11 の表20 を実装した後は20表）。D07 は必要な表をここから開く。段階3 で足した4表も同じ `TraceTable` の列挙値で公開し、読む側が段階で場合分けしなくて済むようにする |
| `summaries: FinalSummaries \| None` | 末尾3集計（第10.3節）。**`status` が `COMPLETED` のときだけ非 `None`** |
| `swap_modeled: bool` | 常に `False`（ADR-0029）。D07 がユーザーへの明記に使う |
| `swap_assumed_count: int \| None`（v1.24 案） | 仮定付きの値を使った付与の件数の合計（理由は持たない。仮置き 24【決定】）。スワップを計上する run だけが持ち、計上しない run は `None` で `result.json` にキーを書かない。**v1.24 案**: `swap_modeled` は「常に `False`」ではなく、値の版の参照を持つ run で `True`（第20.7節） |
| `unresolved_intrabar_count: int` | `UNRESOLVED_SL_PRIORITY` の件数（ADR-0030） |
| `capability_report: DataCapabilityReport` | 能力検査の全結果。`status` が `FAILED_CAPABILITY` の run では trace 表が空になりうるため、結果 DTO からも直接読めるようにする。**【2026-12-28 注記（D65 の PR 3）】** 階層の検査の合格の記録は、件数と照合値だけになった（第9.3節の注記）。run manifest と同じ中身を持つことは変えない |
| `trade_count` / `opportunity_count` | 完了取引数と生成された取引機会の総数（`status` の検証と手計算の照合に使う最小の件数） |

**資産推移（balance と equity の系列）を結果 DTO に持たせない**【提案】（v1.1）。`LEDGER_SNAPSHOTS`（表14）が各判断時点の `balance` と `equity` を全件持っており、そこから導いた系列を DTO にも置くと、同じ推移が2つの経路で読めて正本がどちらか決める規則がもう1つ要る。要素の型も定義できていなかった。**不採用**: 要素の型を定義して2項目を残す案（読む側が表14 と DTO のどちらを使ってもよくなり、最大ドローダウンの算出元が実装ごとに分かれる）。

**集計前のレコードは `trace_tables` 経由で渡し、`BacktestResult` の中で集計しない**【提案】。取引機会の終端理由別・評価見送りの診断理由別の集計は D07 の責務であり（第1.2節の行6）、件数に畳んだ値だけを渡すと D07 が集計規則を持てず、集計が両方の文書に割れる。そのため表3（取引機会の遷移）と表2（評価記録）を含む全表のパスを公開する。**不採用**: 必要な表だけを選んで公開する案（D07 が指標を足すたびに D06 の DTO を変えることになる）。

**失敗した run の結果を正常完走の結果と同じ扱いにしない**【合意済み】上位 §4.7.13 C。`status` が `COMPLETED` でなければ、D07 は採用評価に混ぜない。

### 9.5 値の伝播表（必須表。R1）

複数の部品・層・成果物をまたいで運ばれる値について、生成元・渡り方・記録先・主キーを1行ずつ並べたもの（[全体計画書](fx_research_platform_overall_plan.md) §8.5 の表3）。本文の節（主に第4.4節・第6.1節・第9.2節）を正本とし、本表は規則を足さない。表番号は第9.2節の表1〜19、列名は第9.1節の平坦化の規則による。本書の外（D05）で生成される値は、本書が受け取って運ぶ範囲だけを書く。

| 値 | 生成元 | 渡り方 | 記録先 | 主キー |
|---|---|---|---|---|
| `run_id`（`RunId`） | `RunId = digest(ConfigDigest, CodeDigest, LockDigest, EnvDigest)`。実行の出どころの3ダイジェストは `app` が算出して実行ユースケースへ渡す（§9.3、ADR-0006） | `RunConfig` から解決し `OrderRequest.run_id` へ（§6.1）。全行が持つ（§9.1）。`BacktestResult.run_id`（§9.4） | 全表の `run_id` 列、run manifest の識別の群、保存先 `runs/<run_id>/`（§9.1・§9.3） | run manifest は run に1件。各表では主キーに含めない（全行が同じ値） |
| （v1.24 案）値の版の参照（`swap_table_ref`） | 合成（`app`）が run の設定に入れる（PR 3 では実験設定の項目を足していない。第20.10節の仮置き） | `RunConfig` → `ConfigDigest`（計上する run だけ）→ `RunId` | run manifest の入力の群 | run に 1 件 |
| （v1.24 案）付与 1 件 | エンジンの rank 0（第20.2節） | 建玉の付与の累計へ | 表23 | `(position_id, rollover_at)` |
| （v1.24 案）付与の累計 | エンジンの中の状態 | `equity`（rank 1）、決済の確定損益、仮に閉じた損益 | 表11 の確定損益、表14、末尾の 3 集計（列は足さない） | `position_id` |
| （v1.24 案）`swap_modeled`・`swap_assumed_count` | エンジン | `BacktestResult` | `result.json`（件数は計上する run だけ）、run manifest（`swap_modeled`） | run に 1 件 |
| `config_digest` | run manifest の入力とポリシーの群から計算（§9.3） | `RunId` の入力（§9.3） | run manifest の識別の群（§9.3） | run manifest は run に1件 |
| 実行の出どころのダイジェスト `code_digest`（`CodeDigest`）・`lock_digest`（`LockDigest`）・`env_digest`（`EnvDigest`） | `app` が算出して実行ユースケースへ必須の入力として渡す（§9.3【確定】、D02 §9.4、ADR-0006） | `RunId` の入力（§9.3）。`code_digest` は D07 が評価 manifest の `run_code_digest` へ写す（D07 §8.3） | run manifest の識別の群（§9.3） | run manifest は run に1件 |
| git commit と dirty 状態 | `app` が実行の出どころとして渡す（§9.3【確定】） | 識別子には含めない（§9.3、ADR-0006） | run manifest の識別の群（§9.3） | run manifest は run に1件 |
| run の状態 `RunStatus` と失敗時の `Reason` | エンジン。能力検査の不合格で `FAILED_CAPABILITY`、停止判定・データ末尾・最終評価価格の欠如で `FAILED_DATA_ERROR`、それ以外は `COMPLETED`（§4.2・§10.3〜§10.5。第10.6節の表） | `BacktestResult.status`（§9.4）→ D07 が評価の状態 `REJECTED` を決める（D07 §10.1） | run manifest の状態の群（§9.3） | run manifest は run に1件 |
| 能力検査の結果 `DataCapabilityReport` | 実行前のデータ能力検査（§10.5） | `BacktestResult.capability_report`（§9.4） | run manifest の能力検査の群に**全体のまま**（§9.3・§10.5 の手順6）。**【2026-12-28 注記（D65 の PR 3）】** 階層の検査の合格の記録だけは、件数と照合値（第9.3節の注記） | run manifest は run に1件 |
| 末尾3集計 `FinalSummaries` | run_end の手順の後に計算（§10.3）。`status` が `COMPLETED` のときだけ作る | `BacktestResult.summaries` → D07 の整合検査 C5・指標（D07 §10.2） | `ResultWriter` が run manifest と一緒に保存する `BacktestResult` の `summaries`（D01 §4、§3 の `ResultWriter.write`、§9.4）。別プロセスの評価は保存したものを読む（D07 §10.2 の C5）。保存先は `runs/<run_id>/result.json`（JSON。第9.1節、v1.11【確定】、R1-D06-3） | `run_id`（run に1件） |
| 件数 `trade_count` / `opportunity_count`・`unresolved_intrabar_count`・`swap_modeled` | エンジンが run の終わりに数える（§9.4）。`swap_modeled` は常に `False`（ADR-0029） | `BacktestResult` → D07 の整合検査 C3・C6 と評価 manifest（D07 §8.3・§10.2） | `UNRESOLVED_SL_PRIORITY` の件数と割合は run manifest の足内競合の群（§9.3）。他は `ResultWriter` が保存する `BacktestResult` の項目（D01 §4、§9.4。ファイルは `runs/<run_id>/result.json`、§9.1） | `run_id`（run manifest・`BacktestResult` とも run に1件） |
| 判断履歴の表のパス `trace_tables` | `TraceSink` の実装が書き出す（§9.1） | `BacktestResult.trace_tables` → D07 の `ResultRepository.read_table`（§9.4、D07 §4.3） | `runs/<run_id>/` の Parquet（§9.1） | `TraceTable` の列挙値 |
| 診断 `warnings` | エンジンが理由コードに当てはまらない診断を足す（§9.3・§7.5 の手順6） | — | run manifest の診断の群（§9.3） | run manifest は run に1件 |
| 処理点 `ProcessingPoint`（時刻・フェーズ・通し番号） | エンジンの時計が刻む。戦略ランタイムが刻んだ取引機会の遷移・待機の出来事・有効性の再検査は、`(フェーズ順位, 通し番号)` の順にエンジンの採番列へ**番号だけ**載せ替える（§4.4） | `OrderRequest.created_at`（受け付けるフェーズで刻む。§6.1）、`OrderEvent.at`、`LedgerSnapshot.at`、`ManagementApplication.at`、`EvidenceRecord.at`、`Position.opened_at` → `PositionContext.opened_at`（§8.4）、`OpportunityTransition.at` / `WaitEvent.at` / `ValidityRecheck.at`（D05 の型。§4.4） | `*_time` / `*_phase` / `*_sequence` の3列（§9.1） | 表3 `(opportunity_id, at)`、表12 `(position_id, at)`、表14 `at`、表16 `(request_id, at)`、表19 `(opportunity_id, at)`（§9.2） |
| `batch_id`（`EventId`） | `IdAllocator.next(EventId)`。第2回・第3回の `step` は別の値（§4.2・§4.3・§10.2） | `PublicationBatch.batch_id` → `StrategyRuntime.step`（D05 §6.1 が同じ値での再呼び出しを拒否する） | 記録しない（§4.3、v1.11【確定】、R1-D06-1）。同じ採番列の表8 `event_id` に欠番が出る | — |
| `opportunity_id` | D05 のランタイムが採番（本書は受け取る。§1.2 の受け取るもの） | `EntryProposal.opportunity_id` → `EntryRequest.opportunity_id`（§6.1）→ `AdmissionKey.origin_seq`（§6.3）、`AdmissionNotice.opportunity_id`（§6.6）、`RuntimeEventNotice(POSITION_OPENED).opportunity_id`（表4 の要求から `attempt_id` で辿る。§4.2） | 表4 の `payload_opportunity_id`（§9.1 の規則2）。表3・18・19 は D05 の型の列（§9.2） | 表4 は `attempt_id` |
| `attempt_id`（`AttemptId`） | 要求を全順序で並べた**後に** `IdAllocator.next(AttemptId)`（§6.1・§6.3）。受け付けるフェーズ（rank 10・13、エンジン生成の決済は rank 0・11。§6.2） | `OrderRequest` → `AttemptDecision` → `RiskAssessment.attempt_id`（§6.4 の手順8）、`AcceptedOrder.attempt_id`、`AdmissionNotice.attempt_id`（§6.6）、`EvidenceRecord.attempt_id`、`OpportunityTransition.attempt_id`（D05 §7.2） | 表4・表5 の主キー、表6・表7・表15 の列、表3 の列（§9.2） | 表4・表5 `attempt_id` |
| `assessment_id`（`EvidenceId`） | 受付の手順3 まで到達した試行でだけ `IdAllocator.next(EvidenceId)`（§4.4・§6.4 の手順8） | `RiskAssessmentRef` として `AttemptDecision.assessment_ref` へ。予約は同じ値の識別子を持つ（§3） | 表6 の主キー、表5 の `assessment_ref`（§9.2） | 表6 `assessment_id` |
| `evidence_id`（`EvidenceId`） | `backtest.trace` が採番（§9.2、D02 §7.1）。`assessment_id` と同じ採番列 | `OrderRequest.evidence_ref`（§6.1）、`ConversionRate.evidence`（§8.5.1 の規則7） | 表15 の主キー、表4 の `evidence_ref`（§9.2） | 表15 `evidence_id` |
| `order_id`（`OrderId`） | 受付の確定単位で作る（エントリー・決済の受付、エンジン生成の即時決済。§4.4）。採番順は処理点の順（§4.4、D02 §7.3） | `AttemptAccepted.order_id` → `AcceptedOrder` → `OrderEvent.order_id` / `OrderState`、`FillRecord`（§3・§4.4） | 表7 の主キー、表5・表8・表9・表10 の列（§9.2） | 表7 `order_id` |
| 注文の `event_id`（`EventId`） | 注文を変える確定単位ごとに作る（§4.4） | `OrderEvent.event_id`、`OrderState.last_event_id`、`ReservationState.last_event_id`、`PositionRiskAllocation.created_event_id` / `released_event_id`、台帳の `processed_event_ids`（冪等性。§4.4） | 表8 の主キー、表10・表11 の列（§9.2）。`processed_event_ids` は台帳の中だけで記録しない（§4.4。判断履歴は表8 に全件ある）。公開バッチの `batch_id` と同じ採番列なので欠番が出る（§4.3） | 表8 `event_id` |
| `reservation_id`（`ReservationId`） | エントリーの受付の確定単位（§4.4） | `AcceptedEntryTerms.reservation_id`（§3）→ `ReservationState`、`PositionRiskAllocation.source_reservation_id`（§8.1） | 表10 の主キー、表7 の `terms_reservation_id`、表11 の `position_risk_allocation_source_reservation_id`（§9.1 の規則1・3） | 表10 `reservation_id`（run の終わりに最終状態を1行。§9.2） |
| `fill_id`（`FillId`） | 約定の確定単位（§4.4） | `FillRecord` → `OrderEvent.fill_id`、`Position.entry_fill_id` / `close_fill_id`、`IntrabarResolution.fill_id`（§7.4）、`ImmediateAfterFill.trigger_fill_id`（§7.5） | 表9 の主キー、表8・表11 の列、表13 の主キー（§9.2） | 表9 `fill_id`、表13 `fill_id` |
| `position_id`（`PositionId`） | エントリー約定の確定単位で建玉を作るとき（§4.4） | `Position` → `CloseRequest.position_id` / `AcceptedCloseTerms`（§6.1）、`AdmissionKey.origin_seq`（決済。§6.3）、`ProtectionHit.position_id`（§3）、`RuntimeEventNotice(POSITION_OPENED)`（§4.2）、`PositionContext.position_id`（§8.4）、`EvidenceRecord.position_id`、`IntrabarResolution.position_id` | 表11 の主キー、表4 の `payload_position_id`、表9・表13・表15 の列、表12 の主キーの一部（§9.2） | 表11 `position_id`（最終状態を1行。§9.2）、表12 `(position_id, at)` |
| `allocation_id`（`AllocationId`） | エントリー約定の確定単位で `PositionRiskAllocation` を作るとき（§4.4・§8.1） | `PositionRiskAllocation` → 台帳の `allocations`（§3） | 表11 の従の型の列 `position_risk_allocation_allocation_id`、表10 の辿れる先（§9.1 の規則3・§9.2） | 表11 `position_id` |
| 保護水準の版 `ProtectionState.version` | 建玉を作るときに初期の損切りで始まり、更新を適用するたびに1増える（§8.3） | `ProtectionHit.protection_version`（§3）、`ManagementApplication.protection_version`（§3・§8.3） | 表11 の建玉の列、表12 の `application_protection_version`、表7 の受付条件の列（§9.1） | 表11 `position_id`、表12 `(position_id, at)` |
| 出力 ID（`OutputId`） | D05 のランタイムが採番（本書は受け取る） | `EntryProposal.intent_output_id` / `protection_output_id` → `EntryRequest.intent_output_id` / `InitialProtectionPlan.source_output_id`、`ManagementRequest.source_output_id` → `CloseRequest.source_output_id`（§6.1）、`EvidenceRecord.output_ids` | 表1 の主キー（`OutputSink` で受けた時点で書く。§4.2）、表4・表12・表15 の列（§9.2） | 表1 `output_id` |
| `evaluation_id` / `request_id` | D05 のランタイムが採番（本書は受け取る） | `RuntimeStepResult` の各列、`EvidenceRecord.evaluation_ids`、`SubstitutionOwner.evaluation_id`（§9.2） | 表2 の主キー、表16 の主キーの一部（`request_id`）、表17 の主キーの一部（`evaluation_id`）、表18 の列（§9.2） | 表2 `evaluation_id`、表16 `(request_id, at)`、表17 `(evaluation_id, input_name, source_index)` |
| 候補の執行足 `BarKey` | 受付時に予定から選んで固定する（`next_scheduled_open_after`。§5.3・§7.1） | `ExecutionCommitment.eligibility`（`ScheduledOpen`）、`ReferenceQuote.source_bar`（§6.4）、`ProtectionState.effective_from`（§7.3・§8.3） | 表7・表6・表11 の列（§9.1 の規則1） | 各表の主キー（`order_id` / `assessment_id` / `position_id`） |
| 入力と設定の参照（`snapshot_ref` / `strategy_ref` / `compiled_ref` / `run_interval` / `execution_series` / `seed` / `account`、各ポリシーの参照。遅延シナリオの `delay_scenario_ref`・`symbol_spec_ref`・`calendar_ref`・`timeframe_def_refs` を含む） | `RunConfig`（§3）。実行前に `compiled.compiled_ref == config.compiled_ref` などを照合（§10.5） | `ExitPlanRef.compiled_ref`（§6.1）、`MarketObservationRef.snapshot_ref`（§3）、`EvidenceRecord.policy_refs` | run manifest の入力とポリシーの群（§9.3）、表7 の `terms_exit_plan_ref_*`、表15 の列 | run manifest は run に1件、表15 `evidence_id` |
| 実現した公開時刻 `PublicationRecord`（`bar_key` / `bar_end` / `scheduled_at` / `available_at`） | 公開フィードが遅延シナリオを当てて決める（D03 §3.6・§7.1） | `TraceSink` で表20 へ書く。公開記録をエンジンへ渡す経路は後続の実装 PR が決める | 表20 `PUBLICATIONS`（§9.2、v1.11【確定】。D03 の R1-D03-3） | 表20 `bar_key` |
| 採番器の状態 `IdAllocator.snapshot()` | run の終わりの採番器（D02 §7.3） | — | run manifest の実行の構造の群（§9.3） | run manifest は run に1件 |

**v1.20 案で足す行**（換算の snapshot の参照・経路と脚・換算率・円建ての金額）は第19.10節にある。

**v1.10 で要決定としたマスと、その決定**（v1.11、2026-09-25 の人間の決定）:

- **R1-D06-1（`batch_id` の記録先）: 記録しない**【確定】（v1.11、2026-09-25 の人間の決定。推奨案）。理由と欠番の扱いは §4.3。実装変更なし。
- **R1-D06-3（`BacktestResult` を保存するファイル）: `runs/<run_id>/result.json`（JSON）**【確定】（v1.11、2026-09-25 の人間の決定。推奨案）。§9.1。実装変更なし。

## 10. run_end と失敗時の扱い

### 10.1 予定した run_end の手順【提案】

順序は確定済み【合意済み】上位 §4.7.13 D。本書はフェーズを割り当てる。

| # | 手順 | フェーズ |
|---|---|---|
| 1 | run_end で終了する足までの内部約定・口座更新を解決する | `EXECUTION_BAR_COMPLETE` / `LEDGER_UPDATE` |
| 2 | run_end までに期限到達した PENDING を EXPIRED にする（run_end と同時刻なら期限切れを優先） | `ORDER_EXPIRY` |
| 3 | 通常の評価スケジュールに従って戦略評価を行い判断履歴を残す | `PUBLICATION` 〜 `P5_ORDER_INTENT` |
| 4 | この評価から出た注文意図を**受付前に `RUN_END` で拒否**する。注文を作ってから取り消す方式にしない | `ADMISSION`。rank 11 を行わないため rank 12 の評価は通知の配送だけで、rank 13 で出た決済要求も同じく `RUN_END` で拒否する |
| 5 | 残った受付済み PENDING を CANCELED（理由 `RUN_END`）にし、未約定予約を解放する。run_end から始まる足の始値処理（rank 11）は行わない | `RUN_END`（rank 14） |
| 6 | 残存する取引機会と、**残った待機中の評価要求**を `is_run_end=True` の `step` で終端する（第10.2節） | `RUN_END`（rank 14） |
| 7 | 残存建玉は未決済のまま MTM 評価して最終 snapshot を保存する。建玉割当も解放しない | `RUN_END`（rank 14） |

**run 末尾に残った待機要求も同じ `step` で決着させる**【提案】（v1.5、2026-09-22。D05 §12.1 の依頼5）。`is_run_end=True` の `step` は起動判定も評価も行わない（D05 §6.1）ので、待機中の評価要求はそのままでは何の記録も残さずに run が終わる。そこで、残存する取引機会を終端するのと同じ `step` の中で決着させる。**記録の形は D05 §6.1 が確定する**（v2.0）。本書が要求するのは次の3点である。

1. 決着した評価記録を `RuntimeStepResult.evaluations` で返すこと。したがって**末尾のバッチの戻り値は `evaluations` が空ではない**（第10.2節の表）。
2. その結末が、まだ足りていなかった入力の診断を持つ見送り（`Skipped(diagnoses)`）であること。期限には到達していないので、期限切れ（`on_deadline` に従った `Error`）としては扱わない。データ誤りとして集計されてしまう。
3. 「run が終わったから閉じた」ことが**待機の出来事**（`WaitEvent`）の側に残ること。D05 §6.1 がそのための値（`RUN_END_CLOSED`）を足した。
4. **決着した要求が確認評価のものなら、その確認試行の結末も同じ `step` で置き換えること**（v1.6。独立レビューの指摘）。待機に入った試行は `WAITING` で積まれており（D05 §7.7）、決着に合わせて `SKIPPED` へ置き換わる。エンジンはその差分を `RuntimeStepResult.confirmation_attempts` で受け取り、主キー `(opportunity_id, bar_key)` で表18 の行を置き換える（第4.2節の手順11・第9.2節）。置き換えないと、**正常に終わった run の判断履歴に、決着していない試行が残る**。

決着の順序は、取引機会の終端（`opportunity_id.seq` の昇順）の後に `request_id` の昇順とする。順序を決めないと、同じ判断時点の通し番号が run ごとに変わり、「同一入力の再実行で trace が一致」（全体計画 §8.2）を満たせない。**不採用**: 待機要求を記録せずに捨てる案（何を待ったまま run が終わったのかが判断履歴に残らない）、`on_deadline` に従って `Error` で決着させる案（期限には到達しておらず、run が終わっただけである）。

手順5〜7 は rank 14 の中でこの順に行う【提案】。注文の取消を機会の終端より先に置くのは、機会の終端理由が注文の状態に依存しないためであり（D05 §7.2 の遷移9 は「run 末尾に残った」だけを発火条件にする）、順序を逆にすると、終端済みの機会に対応する注文が後から取り消される記録になる。最終 snapshot を最後に置くのは、取消と終端の結果を含んだ台帳を保存するためである。

**【2026-10-21 改訂】****`CLOSE_ALL` の run の終わり**（2026-10-21 の人間の方針変更に対応する改訂（[D13](D13_research_policy_v3.md) §4.5・§4.6、R-9、決定 D13-5 (b)・D13-22 (a)・D13-23 (a)、仮置き 6・22・28））: 上の手順 1〜7 は `MARK_TO_MARKET` の run（今の振る舞い。手順 7 で残存建玉を未決済のまま時価評価する）のものである。`CLOSE_ALL` の run（連続口座の検証経路の区間の run）は、区間の終わり（run の終わり。土曜 12:00Z の閉場の中）で未終端の注文を取り消し、建玉を全決済し、決済の費用（手数料・滑り）を通常の決済と同じモデルで計上する。参照する価格は区間の終わりの直前に完了した最後の執行足の終値（閉場の中では次の開場まで価格が無いため）。**決済の方式は実装 PR で選ぶ**（仮置き 6）: 方式 (i) は run の終わりに決済の注文を出す新しい終わり方で、決済は完了取引として取引表に残り、台帳の最後の snapshot が費用を引いた後の資産になる。方式 (ii) は仮に閉じた損益（第10.3節）で次の区間の残高を決める方式で、台帳を変えない。どちらの方式でも、(a) 決済の事実（時刻・数量・参照価格・費用）と決済理由「境界の決済」が run の成果物から辿れること（記録の要件。D13 §4.5）、(b) 区間の終わりの**費用を引いた後の資産**（方式 (ii) では「台帳の最後の時価の資産 − 決済の費用」）を、経路の資産の系列のその区間の最後の点と、次の区間に渡す残高の両方に使うこと（仮置き 28）を満たす。方式を選んだ実装 PR が、本節の手順の表と第10.6節の状態×出来事表に足す行を書く。上の「終了だから未公開情報を解禁することはしない」は `CLOSE_ALL` でも同じである。

**【2026-10-22 改訂】選んだ方式は (ii)**（順 4 の実装 PR の仮置き 45 への人間の決定「(ii) 仮に閉じた損益で決める」。原文は D13 §0.3 の 22 回目）: `CLOSE_ALL` の run の手順は上の表の手順 1〜7 と同じで、手順 7 で残存建玉を未決済のまま時価評価する（エンジンの手順は `MARK_TO_MARKET` と変わらない。終わり方は run の識別子を分けるために `RunConfig` と `ConfigDigest` に入る）。区間の終わりの全決済は、末尾の 3 集計の仮に閉じた損益とその建玉ごとの明細（第10.3節の改訂の `hypothetical_close_lines`）から、D09 の経路の関数が行い、区間の終端の記録（D13 §4.7）に決済の事実（建玉ごとの数量・参照価格・決済の価格・手数料・滑り）と費用を引いた後の資産を書く。決済の事実は、run manifest の終わり方 `CLOSE_ALL`（区間の終わりの決済の run であること）と `result.json` の仮決済の明細から辿れる（D13 §4.5 の記録の要件）。取引表には境界の決済は入らない（証拠の要件に数えない。D13-20 (a)）。

- 手順4の拒否も `AdmissionNotice(accepted=False, reason=RUN_END)` として `POST_FILL_EVALUATION` で配送し、取引機会を `ORDER_ATTEMPT_REJECTED` で終端させる【提案】。末尾でだけ通知経路を変えない。
- 手順3で生成された管理要求は、**種類で分ける**【提案】。

| 管理要求 | 末尾での扱い |
|---|---|
| 保護水準の更新（`SetTakeProfit`、段階3の `UPDATE_STOP`） | 記録するが**適用しない**。適用しない理由は `RUN_END`【合意済み】上位 §4.7.13 D |
| 全数量決済（`ClosePosition`） | `CloseRequest` へ組み立て、`AttemptRejected(RUN_END)` として**受付前拒否を記録する**。注文と予約は作らない |

全数量決済だけ要求まで作るのは、上位 §4.7.13 D の手順4 が「新規エントリーだけでなく戦略の決済注文も末尾で約定させない」「注文を生成してから取り消す方式にはしない」と定めており、**受付前拒否として試行の連鎖に残る**のが決済注文の正しい終わり方だからである。適用しない記録に畳むと、表4・表5 に試行が現れず、機会 → 試行の連鎖から末尾の決済意図が消える。
- 終了だから未公開情報を解禁することはしない【合意済み】同節。

### 10.2 残存した取引機会の終端【合意済み】（Q2 決定、選択肢1）

D05 §7.2 の遷移9 は「run 末尾に残った取引機会を `RUN_END` で終端する」と定め、フェーズを「末尾処理」としている【合意済み】。取引機会の状態を変えられるのはランタイムだけであり（D05 §7）、その入口は `step(batch)` 1つだけである。2026-09-21 の決定により、**公開バッチに「これが末尾である」ことを示す項目 `is_run_end: bool` を足し、`RUN_END` フェーズ（rank 14）の `step` 呼び出しで立てる**。D05 §6.1 は同じ PR で改訂済み（v1.1）。

| 項目 | 値 |
|---|---|
| `batch_id` | `IdAllocator.next(EventId)` で採番した新しい値（第1回・第2回とは別）。判断履歴には記録しない（第4.3節、v1.11） |
| `decision_time` | run_end の判断時刻（`RunConfig.run_interval.end`） |
| `phases` | `BACKTEST_PHASES` |
| `available_bars` / `scheduled_closes` / `runtime_events` / `admissions` | すべて空（D05 §6.1 の構築時不変条件） |
| 戻り値 | `transitions`（残存機会の終端）に加えて、**残っていた待機要求の決着**として `evaluations` と `wait_events` が非空になりうる（D05 §6.1 v2.0）。その要求が確認評価のものなら `confirmation_attempts` も非空になりうる（v1.6。第4.2節の手順11・第10.1節の要求4）。**`outputs` / `proposals` / `management_requests` は空のままである**（末尾では新しい判断が生まれないため） |
| `is_run_end` | `True` |

- エンジンは戻り値を表へ書き、**新しい判断が生まれていないこと**を検査する【確定】（検査する列を v1.6 で正した）。書くのは `transitions`（残存機会の `RUN_END` 終端）→ 表3、`evaluations` → 表2、`wait_events` → 表16、`confirmation_attempts` → 表18（置き換え）である。**検査するのは `outputs` / `proposals` / `management_requests` が空であること**で、空でなければ `KernelValueError`（末尾で新しい判断が生まれない規則、上位 §4.7.13 D の「終了だから未公開情報を解禁することはしない」の実施箇所）。**`evaluations` を検査の対象から外す**のは、待機要求の決着が評価記録として残ると v1.5 で決めたためである（第10.1節の要求1。v1.5 の改訂が本項の列挙に届いていなかった）。
- この呼び出しは1 run に1回だけ行う。失敗した run（第10.4節）では行わない。取引機会は最後に観測された状態のまま最終 snapshot に残り、架空の終端理由を付けない。
- **不採用**: 戦略ランタイムに末尾専用の操作を足す案（ポートの操作が2つになり、呼び出し順の規則がもう1本要る）、エンジンが残存機会を直接終端させる案（取引機会の状態の所有者がランタイムとエンジンに割れる）。

### 10.3 末尾の3集計【提案】

定義は確定済み【合意済み】上位 §4.7.13 E。`FinalSummaries` に次を入れる。

| 項目 | 内容 |
|---|---|
| `realized` | 確定した決済損益と計上済み費用の内訳（`cost_breakdown`）。未決済分の入場費用の所属を二重計上なく示す |
| `equity_with_mtm` | 終了 balance ＋ 未決済建玉の含み損益（買いは bid、売りは ask の決済側価格で評価） |
| `hypothetical_closed` | 残存建玉を終了時の価格・費用モデルで仮に閉じた場合の損益。**計算だけ**行い、注文・約定・完了取引数・balance・リスク枠を変更しない |
| `hypothetical_close_lines`（2026-10-22 改訂。順 4 の実装 PR の仮置き 45） | `hypothetical_closed` の建玉ごとの明細（建玉・売買方向・数量・参照価格（最終評価価格の bid）・決済の価格（滑りを当てた後）・手数料・滑りの金額・その建玉の仮決済の損益）。`hypothetical_closed` と同じ式の内訳で、値を変えない。どの run でも計算する（`MARK_TO_MARKET` の run でも）。`CLOSE_ALL` の run の区間の終わりの決済の事実の出どころ（第10.1節の改訂） |

**v1.24 案（D29 実装 PR 3。スワップの計上）**: スワップを計上する run では、`equity_with_mtm` は付与の累計を含む資産（第8.1節）、`hypothetical_closed` と明細の `profit` は残存建玉の付与の累計を含む（D29 §4.5）。`realized` は決済で確定した付与を含む。

最終評価価格が無い場合は、正常な最終集計として扱わない（`status` を `FAILED_DATA_ERROR` にする）【合意済み】同節。この場合は `FinalSummaries` を組み立てず、`BacktestResult.summaries` を `None` にする【提案】。含み損益を評価できないまま `equity_with_mtm` と `hypothetical_closed` を埋めると、第10.4節の「保有建玉を架空価格で閉じない」に反する。**不採用**: 3集計の各項目を省略可能にする案（どの項目が算出できたかの組み合わせが増え、D07 が状態ごとに分岐することになる）。費用区分を指標へどう使うかは D07（第14節）。

**【2026-10-21 改訂】**（2026-10-21 の人間の方針変更に対応する改訂（[D13](D13_research_policy_v3.md) §4.5・§4.6、R-9、決定 D13-5 (b)・D13-22 (a)・D13-23 (a)、仮置き 6・22・28））: 上の `hypothetical_closed` は `MARK_TO_MARKET` の run では今のとおり計算だけで、注文・約定・完了取引数・balance・リスク枠を変更しない。`CLOSE_ALL` の run で区間の終わりの決済を方式 (ii)（仮に閉じた損益で次の区間の残高を決める）で行うときも台帳は変えないが、次の区間に渡す残高は「台帳の残高 + 仮に閉じた損益（費用を引いた後）」とし、経路の資産の系列の最後には「台帳の最後の時価の資産 − 決済の費用」の点を足す（仮置き 28。人間のレビュー 1 の指摘: 費用を系列から抜くと 30% の条件の合否が変わりうる。D13 §4.5 の確認例）。この点と残高は D09 の経路の関数が区間の終端の記録に書く（run の成果物の 3 集計の定義は変えない）。

### 10.4 予期しないデータ末尾と実行失敗【提案】

- 必要データが run_end より前に尽きれば `DATA_ERROR` であり、run_end を短縮も延長もしない【合意済み】上位 §4.7.13 D。
- 実行中の失敗では、未約定注文を CANCELED（理由 `DATA_ERROR`）として予約を解放し、注文・建玉・予約・口座状態と欠損の詳細（系列・区間・項目）を保存する。保有建玉を架空価格で閉じない【合意済み】同節 C。
- **予定した候補の足が実データに無いまま過ぎた場合も実行失敗とする**【確定】（v1.3。第5.3節で候補をスケジュールから決めると定めたことの帰結）。公開フィードは存在しない足の始値を知らせないため、始値の処理（rank 11）そのものが起きず、その中の「始値が無い」検査には到達しない。判断時点ごとに、**予定の始値がすでに過ぎているのに `PENDING` のまま残っている注文**があれば `DATA_ERROR` で止める。放置すると、注文は期限切れか末尾の取消で終わり、**データの欠損が「取引が成立しなかっただけ」として静かに通る**。
- **この検査は判断時点の先頭、期限切れ（rank 2）より前に行う**【確定】（v1.4）。期限切れや末尾の取消より後に置くと、検査の対象になるはずの注文が先に畳まれ、欠損が普通の `EXPIRED` / `RUN_END` として記録に残る。候補の時刻と期限のあいだに公開イベントが1件も無い場合（欠けた足がその区間の唯一のイベント源である場合）に実際に起きる。**run_end の判断時点でも行う**。ただし末尾では始値を実行しないので（第10.1節）、欠損として扱うのは候補が **run_end より前**の注文だけであり、候補が run_end ちょうどの注文は末尾の取消（`RUN_END`）で終わる。末尾で検査ごと飛ばすと、最後の公開イベントと run_end のあいだで欠けた足が一度も検査されない。
- **取消で予約が解放された状態を、最後の台帳 snapshot に残す**【確定】（v1.3）。残さないと、予約の表は `RELEASED` なのに最後の snapshot はその額を消費済みとして数えたままになり、失敗した run の記録が口座の状態について食い違う。
- `status` は `FAILED_DATA_ERROR`。診断は保存するが、正常完走の採用評価に混ぜない【合意済み】同節。

### 10.5 実行前のデータ能力検査【提案】

run 開始前に必須で行い、`DataCapabilityReport` を残す【合意済み】上位 §4.7.13 C・ADR-0030。

1. **`compiled.compiled_ref == config.compiled_ref` を検査する**【提案】。`RunBacktest.run` は解決済み戦略とその参照を別々に受け取るため、照合しないと、実行 ID と manifest は設定側の参照を指しながら実際の評価と `ExitPlanRef` は引数側の戦略を使い、別の戦略の結果が同じ `runs/<run_id>/` に保存される。不一致は `FAILED_CAPABILITY` とする。同じ理由で `compiled.strategy_ref` と `config` が指す戦略参照、`compiled.symbol` と `config.execution_series.symbol` も照合する。
2. 要求した期間・系列・ウォームアップ・必要な価格項目をカレンダーと照合する（D03 §3.9 の `IntegrityReport`）。**執行に使う系列（執行系列と解像度階層の各段）の「カレンダー上存在すべき足の欠落」は、重大度が警告でも実行不可とする**【確定】（v1.3）。完全性検査はこの欠落を警告に分類する（受入れの段では人間が休場かデータ欠損かを分けるため、D03 §3.9）が、執行モデルはそれらの系列の足を1本ずつ読んで保護水準の到達を決めるので、欠落したまま run を続けられない。重大度だけを見ていると、欠落を知りながら実行可能と判定し、**建玉が開いたまま欠落区間の高値・安値が判定されず、古い評価価格のまま run が完走する**。あわせて、run 区間に予定の執行足がある場合は**その最初の1本が実データにあること**も確かめる（系列が空のときは比べる相手が無く、完全性検査に欠落が1件も載らないため）。run 区間全体が休場で予定が1本も無い場合は、実行するものが無いだけなので実行可能とする（第5.3節の末尾の取消に委ねる）。
   **照合する欠落は run 区間と重なるものに限る**【確定】（v1.13、2026-09-29 の人間の決定。段階4 実装 PR 4（PR #48）の仮置き 1）。完全性検査の報告は snapshot 全体（封印期間・隔離期間・他の年を含む）のものなので、「要求した期間」を run 区間と読み、欠落の区間が run 区間と重なるものだけで実行不可とする（区間の境界に接するだけの欠落は重ならない）。報告そのものは手順6 のとおり全体のまま残す。**不採用**: snapshot 全体の欠落で判定する案（欠落の無い期間の run まで止まり、D07 §23.2 の Q9 決定の 2018 年の1本が実行できない）、run 区間に戦略の warmup の区間まで足す案（warmup の足は執行モデルが読まない）。
2a. **ポリシーが銘柄別の値を持つ項目について、対象銘柄の値があることを照合する**【提案】。段階2で該当するのは `ExecutionPolicy.adverse_fill_limits[execution_series.symbol]`（第7.1.1節）と `SymbolSpec`（価格刻み・数量刻み・最小数量）である。不足は `FAILED_CAPABILITY`。
2b. **出来高不明の足の出来高を実際の出来高として使わない**（v1.15。D03 v1.15 §14.20 の8、2026-10-01 の人間の決定）。出来高が「出来高不明」を意味する足（出所 `dukascopy_refill`。原データの `histdata` の 0 も同じく真の出来高ではない。D03 §2・§14.6）の出来高を、約定・指標・戦略の入力で実際の出来高として使わない。**出来高を参照する戦略・指標・約定の規則は、参照する範囲に出来高不明の足が1本でもあれば実行前に必ず拒否する**（`FAILED_CAPABILITY`。報告に出すだけで実行を続ける扱いは認めない）。足の出所は `source` 列と snapshot の manifest の `provenance_counts` で区別できる（D03 §14.6）。**出所の内訳（`provenance_counts`）は拒否の根拠として `DataCapabilityReport.sources`（第3節の v1.15 の段落）に残し、報告にも出す**（手順6。D07 §22.1）。
   **【2027-01-01 注記（手順2b の実装）】** 上の決まりは変えずに実装した（人間の決定 2026-12-31）。検査は `backtest.application.volume_capability`、範囲の計算は `app.volume_reads`。今のカタログに出来高を読む部品は無いので、**今ある戦略の run で変わるのは、報告に `sources` が増えることだけ**である（取引・損益・合否・`experiment_id`・試行台帳は変わらない）。1〜9 は設計に無かった点で、2027-01-01 に人間が決定した。
     1. **最終検証の run の `sources`**: 記録票の snapshot の分に、読む封印の snapshot の分を続けて写す（`integrity` と同じ合わせ方。換算のためだけに読む封印の snapshot も入る）。封印の原ファイルの名前・ハッシュ値・行数が run manifest に入る。どれも、git で管理している snapshot の manifest にある値で、価格と出来高の値は無い。研究の run では、換算の snapshot の分は入れない（出来高を読まないため）。
     2. **実際の出来高を持つ出所**: 今は 1 つも無い。`histdata`・`dukascopy_refill`・`oanda_mt5` のほか、`dukascopy`（D03 第2節は「HistData 由来は 0」とだけ書くが、第14.6節が、原データの出来高も真の出来高と解釈しないと書く）と、それらから作る上位足 `aggregated` も不明とする。これから足す出所も、一覧（`marketdata.domain.bar` の `VOLUME_KNOWN_PROVENANCE`）に入れるまでは不明と読む。一覧に足すときは、上位足を構成足の出所で分ける決まりも要る。
     3. **「参照する」の判定**: 解決済みの戦略の入力の接続元が、市場データの項目 `VOLUME` を指すこと。部品には足そのものは渡らず、宣言した項目の値だけが渡る（D05 第6.3節）ので、これで全部になる。出来高から作った値を読む部品も、その上流にこの入力がある。約定・費用・リスクの規則と評価の指標は出来高を読まない。読むモジュールが増えたら落ちるテストで固定した。
     4. **「参照する範囲」**: 入力ごとに、run の開始の時点の読み取りが遡る一番古い足から、run の終わりの時点の読み取りの一番新しい足まで。as-of ビューと同じ予定の計算で求め、履歴窓・末尾から除く本数・過去値へ遡る上限を含む。一番古い足を決められないときは系列の最初の足から、足か公開予定が渡されていないときは拒否する。
     5. **最終検証**: 封印を開く前（戦略に依存する可否の部分）にも止める。足は読めないので、読む通貨ペアの原ファイルの出所の内訳だけを見て、範囲を分けずに、不明の出所が 1 つでもあれば止まる（終了コード 7、`DATA_CAPABILITY_NOT_MET`）。run の中の検査だけだと、必ず拒否される run のために封印を使ってしまう。
     6. **書式**: 報告の `schema_version` を 3 にする。`sources` の要素は、snapshot の manifest と同じ形で書く。2 と、番号の無い報告は、`sources` が空の報告として読む。3 なのに `sources` が無い報告は、読めない記録とする。
     7. **理由の文**: 使用箇所と入力の名前・系列・出所の名前だけを書く。足の本数と時刻は書かない（最終検証では、封印の期間の件数と時刻になるため）。
     8. **レポート**: この理由で止まった run だけに、銘柄 × 時間足 × 出所ごとの行数の表を出す。ほかの run のレポートは変わらない。
     9. **レポートでの見分け方**: 保存した理由の文の書き出し（`backtest.trace.manifest` の `UNKNOWN_VOLUME_REASON`）で見分ける。書き出しを変えると、前に保存した記録で 8 の表が出なくなるので変えない。テストで固定した。専用の欄は持たない。
     MT5 経路（第18.9節）も同じ検査を通る。並列の探索も同じ結線を使うので、同じ理由で止まる。
3. 執行系列が run 区間を覆うことを確認する。
4. 解像度階層の適合検査（第7.4節の検査1〜5）を行う。
   **【2026-12-29 注記（D67 の PR 2）】** 検査1〜4 は、数えながら行い、その件数と不合格の記録で、始めてよいかを決める。止まる条件と理由の文は変えない。
5. 既知の欠損・無効値・末尾不足があれば**開始前に失敗**させる（`status = FAILED_CAPABILITY`）。検査結果は戦略へ渡さず、欠損付近だけを取引対象から外すこともしない。
6. `DataCapabilityReport` を**全体のまま** run manifest と `BacktestResult.capability_report` に保存する（第9.3節・第9.4節）。合格・不合格のどちらでも保存し、不合格の個別結果を落とさない。
   **【2026-12-28 注記（D65 の PR 3）】** 階層の検査だけは、始めてよいかを決めた後で、合格の記録を件数と照合値に畳んで保存する（D65 第4.6節）。合格・不合格のどちらでも保存することと、不合格の個別結果を落とさないことは変えない。第10.6節・第18.9節の 1・第19.8節・第19.9節の「全体のまま」も、この読み方とする。
   **【2026-12-29 注記（D67 の PR 2）】** 上の「始めてよいかを決めた後で…畳んで」は、「手順 4 で検査しながら件数と照合値にまとめて」に替えた（D67 第3.2節の 1）。保存する物は変えない。

公開遅延シナリオは元データの欠損とは区別する【合意済み】同節。

**v1.16（MT5 経路）**: 手順 2 は「存在すべき足の欠落」の代わりに取得不足を照合し、無記録では実行不可にしない。手順 2c（時刻の規則の表の承認済みのハッシュ）を足し、手順 6 の報告に被覆を足す（第18.9節）。

**v1.20 案（換算）**: 手順 2d（決済通貨が口座通貨と違うときの経路の組み立てと、換算に使う系列の取得不足の照合）を足し、今の「決済通貨が口座通貨と違えば一律に実行不可」をそれに置き換える（第19.8節）。換算の snapshot と執行の snapshot が同じ組かの照合は、能力検査より前の run の組み立ての段で行う（第19.2節）。

**run を始めずにこの検査だけを呼べる操作として外に出すか**（v1.14、注記のみ）: 段階5 の最終検証（封印期間を読む検証）で、閲覧記録へ消費を書く前にデータ能力を確かめる候補として、段階5 の設計 D09 v0.1 が改訂依頼を出している（D09 §9.3 の原則6・§16 の12・§19 の5）。出すかどうかと操作の形は **D09 の後続版**が決め、本書への改訂依頼として出す。本版では本節の手順も `RunBacktest.run` の中で行うことも変えていない。

**最終検証での実行の可否の部分と報告の部分**（v1.19。D09 v0.5 §9.10.2 の段 2 (e)・§16.4 の 5（仮置き R2-11 の決定）、D09 v0.6 §9.10.15 の 4（仮置き R4b-8 の決定）。上の v1.14 の注記への D09 の答え）: 最終検証（封印の partition を消費して読む検証。D09 §9.10）では、本節の検査を、**実行の可否を決める部分**（取得不足の区間・検査報告の ERROR・時刻の規則の表の承認済みのハッシュ・系列の被覆）と、**報告に出すだけの部分**（run 区間の無記録の分数・部分観測の足の数・被覆率など。第18.9節の 4）に分ける。可否の部分は、消費の記録を書く前に、partition の足を読まずに、snapshot の manifest と承認済みの snapshot の検査報告 `integrity_report.json`（取得不足の区間などを区間・件数・時刻だけで持ち、価格を含まない。D03 §3.9・§15.6）だけで行う。戦略に依存しない部分は最終検証の段 2 (e)、戦略が読む系列（コンパイル済みの戦略が宣言する系列と執行系列。解像度階層の下位足を含む）に依存する部分は段 2 (g) で run の設定を組み立てた後に、並びが指す snapshot と記録票の snapshot について行い、不合格なら何も書かずに止まる（`odyssey-fx experiment final-validate` の終了コード 7、理由 `DATA_CAPABILITY_NOT_MET`。D07 §21.3）。検査報告が無い・読めない snapshot があれば止まる。報告の部分は足から数えるので、消費の後のデータの公開（段 5）の後に、run の中の本節の手順で数える（可否には使わない）。**置き場**: 可否の部分を run の外から行う操作は `app` にある（段 2 (e) は `app.final_validation`、戦略に依存する部分は `app.final_run`。PR #117・PR #120）。本パッケージの `RunBacktest.run` の本節の手順と第3節の型（`DataCapabilityReport` など）は変えていない。単一実行・探索の実験の run は今までどおり本節の手順を run の中で行う。

### 10.6 run の状態×出来事表（必須表。R1）

1回の run の状態を、出来事ごとに並べたもの（[全体計画書](fx_research_platform_overall_plan.md) §8.5 の表2）。終わった状態は `RunStatus`（第3節）の3値である。規則の正本は第4.2節（停止判定）・第10.1節・第10.3〜10.5節であり、本表は規則を足さない。

| 出来事 ＼ 状態 | 実行前（能力検査） | 実行中 | `COMPLETED` | `FAILED_DATA_ERROR` / `FAILED_CAPABILITY` |
|---|---|---|---|---|
| **通常の開始**: 実行前のデータ能力検査がすべて合格した | **遷移**: 実行中へ。検査結果を全体のまま run manifest と `BacktestResult` に残す（第10.5節の手順6） | 到達しない（能力検査は開始前に1回だけ行う。第10.5節） | 到達しない（同左） | 到達しない（同左） |
| 能力検査の不合格（戦略の参照の不一致、執行系列の欠落、銘柄別の値の不足、執行系列が run 区間を覆わない、解像度階層の不適合、既知の欠損） | **遷移**: `FAILED_CAPABILITY`。開始前に失敗し、検査結果を全体のまま保存する（第10.5節の手順1〜6） | 到達しない（同左） | 到達しない（同左） | 到達しない（同左） |
| **通常の判断時点**: 1つの判断時点の処理が停止判定に当たらずに終わった | 到達しない（判断時点は開始後に来る。第4.2節） | **変化なし**: 次の判断時点へ進む（第4.2節） | 到達しない（終わった run に判断時点は来ない） | 到達しない（同左） |
| 停止判定に当たった（評価の失敗、または有効性の再検査の `MISSING_FAILED`） | 到達しない（`step` は開始後に呼ぶ） | **遷移**: `FAILED_DATA_ERROR`。その `step` の記録を保存し、要求を使わず、未約定注文を `CANCELED`（`DATA_ERROR`）にして予約を解放する（第4.2節の停止判定・第10.4節） | 到達しない | 到達しない |
| 必要データが run_end より前に尽きた、または予定した候補の足が無いまま過ぎた | 到達しない（開始前の既知の欠損は能力検査の不合格。第10.5節の手順5） | **遷移**: `FAILED_DATA_ERROR`（第10.4節）。保有建玉を架空価格で閉じない | 到達しない | 到達しない |
| **通常の終了**: run_end に到達し、最終評価価格がある | 到達しない | **遷移**: 第10.1節の手順1〜7 を行い、末尾3集計を作って `COMPLETED`（第10.1節・第10.3節）。第3回の `step` は1回だけ呼ぶ（第10.2節） | 到達しない | 到達しない |
| run_end に到達したが最終評価価格が無い | 到達しない | **遷移**: `FAILED_DATA_ERROR`。`FinalSummaries` を作らず `summaries=None`（第10.3節） | 到達しない | 到達しない |
| 確定単位の検査に落ちた（2027-01-01 に足した行。第4.4節） | 到達しない（確定単位は開始後にだけある） | **例外で終わる**（`RunStatus` の値を付けない）。台帳を差し替えず、直前の台帳と失敗の理由を `failed_unit.<NNN>.json` に保存する（最終検証の run では値を除き、止まった場所だけ。第4.4節の 2027-01-01 の注記 9。2027-01-01 に人間が決定）。結果・run manifest・判断履歴は書かない | 到達しない | 到達しない |
| 保存先 `runs/<run_id>/` が既にある（空・書きかけを含む） | **拒否**: 置換の指示が無ければ、run を始めずに何も書かずに `ArtifactAlreadyExists` で失敗する。置換の指示（`--replace`）があれば実行中へ進み、書き出しの直前に第9.3節の置換の手順を行う【確定】（v1.12、R1-D06-2。第9.1節・第9.3節） | **拒否**: 実行前の検査の後、書き出しまでの間に別の実行が保存先を作った場合に限り起こる。書き出しの直前の確保（作ること自体で確かめる）で、1表も書かずに `ArtifactAlreadyExists` で失敗し、この run の結果は保存しない。置換の指示があれば置換する（第9.1節） | 到達しない（終わった run は保存先を検査しない。同じ識別子での再実行は新しい run の「実行前」として扱う） | 到達しない（同左） |

失敗した run では第3回の `step` を呼ばない（第10.2節）。取引機会は最後に観測された状態のまま残り、架空の終端理由を付けない。

**【2026-10-21 改訂】**（2026-10-21 の人間の方針変更に対応する改訂（[D13](D13_research_policy_v3.md) §4.5・§4.6、R-9、決定 D13-5 (b)・D13-22 (a)・D13-23 (a)、仮置き 6・22・28））: 本表は `MARK_TO_MARKET` の run の表である。`CLOSE_ALL` の run の「通常の終了」の行（区間の終わりの全決済と費用の計上）は、決済の方式（仮置き 6）を選ぶ実装 PR で足す。**【2026-10-22 改訂】** 方式 (ii)（順 4 の実装 PR の仮置き 45）では `CLOSE_ALL` の run の状態と遷移は本表と同じで、足す行は無い（「通常の終了」で末尾の 3 集計と仮決済の明細を残す。全決済と費用の計上は run の状態ではなく、D09 の経路の関数が区間の終端の記録で行う）。区間の終わりの残高が 0 以下になった場合に次の区間を始めないこと（資金喪失。仮置き 29）は run の状態ではなく、D09 の経路の状態（D13 §4.6 の表 2）で扱う。

**v1.16（MT5 経路）**: 上の表に足す行は第18.11節（取得不足・時刻の規則の表・無記録の分・準備のやり直し）。「予定した候補の足が無いまま過ぎた」は、MT5 経路では取得不足の場合だけで、能力検査で実行前に止まる。

**v1.20 案（換算）**: 上の表に足す行は第19.9節（換算の snapshot の照合・経路・換算不可）。

**要決定だったマスの決定**（v1.12、根本対処 R4 の PR。下の起草時の問いの後ろに決定を書く）:

- **R1-D06-2**: 保存先 `runs/<run_id>/` が既にあるときの扱い。ADR-0006 は「既定は失敗し、置換は明示の指示でのみ行い、旧成果物の manifest を残す」と定め、衝突検査と置換の指示を「D06/D07 の CLI 設計に含める」と委ねたが、本書にはどの時点で検査するか・置換の指示の名前・旧 manifest の残し方が書かれていない。起草時には承認済み・未実施だった根本対処 R4（v1.12 で実施済み。成果物の書き込みを「存在すれば失敗」に統一する。改訂先は第9.1節・第9.3節）の対象である。→ **決定（v1.12、R4）【確定】: 存在すれば、何も書かずに失敗する**（暫定 snapshot の R1-D03-1、評価の成果物の R1-D07-3 と同じ規則。失敗は `ArtifactAlreadyExists`）。検査の時点は実行前と書き出しの直前の2回（第9.1節）、置換の指示の名前は `--replace`、旧 manifest は置換の世代ごとに `manifest.replaced.<NNN>.json` として残し、既存の世代は上書きしない（第9.3節。2026-09-25 の人間の決定）。置換の指示の名前は段階2 の実装が ADR-0006 に従って既に持っていたもので、本版はそれを正本として書いた。

## 11. 段階2の最小範囲（検証戦略 A）と T01

D05 §9 の使用箇所に対して、エンジン側で起きることを時刻順に並べる。執行足は15分【合意済み】ADR-0015。

| 時点 | フェーズ | 起きること |
|---|---|---|
| T（1時間足の確定） | `EXECUTION_BAR_COMPLETE` 〜 `LEDGER_UPDATE` | 直前の15分足について、開いている建玉の保護水準の到達判定。段階2の1建玉目より前は対象なし |
| T | `ORDER_EXPIRY` | `expires_at <= T` の PENDING を EXPIRED。段階2では発生しない（理由は第5.1節） |
| T | `PUBLICATION` 〜 `P5_ORDER_INTENT` | 第1回の `step`。取引機会1件の生成（D05 の遷移1）と `EntryProposal` 1件（遷移4） |
| T | `ADMISSION` | `OrderRequest` を1件組み立て、参照価格を固定し、損切りを丸め、数量を決め、予約を確保して受付。`AdmissionNotice(accepted=True)` を作る |
| T | `EXECUTION_OPEN` | `[T, T+15m)` の始値で約定。建玉を作り初期の損切りを有効化（`effective_from` はこの足） |
| T | `POST_FILL_EVALUATION` | 第2回の `step`。受付の通知で機会が `FULFILLED_BY_ORDER_ACCEPTANCE` で終端（遷移5）。`POSITION_OPENED` で `fixed_rr_take_profit` が評価され `SetTakeProfit` を1件返す。丸めて建玉へ適用（初期の利確なので `effective_from` は約定した足、第8.3節） |
| T+15m | `EXECUTION_BAR_COMPLETE` | `[T, T+15m)` の足について到達判定。初期の損切りも初期の利確も約定した足から有効なので、どちらも対象。両方に触れたら第7.4節へ |
| 到達日 | `EXECUTION_BAR_COMPLETE` | 片側だけなら `SINGLE_HIT`。両側なら階層1段のため `UNRESOLVED_SL_PRIORITY` で損切りを採用（第7.4節） |
| run_end | `RUN_END` | 残存注文の取消 → 残存機会の終端（`is_run_end=True` の第3回 `step`）→ 残存建玉の MTM 最終 snapshot（第10.1節の手順5〜7） |

**具体的な値まで追った紙上トレースは [T01](../traces/T01_paper_trace.md) にある**。上の表は時刻とフェーズの骨格であり、T01 は同じ経路を「どの文書のどの型のどのフィールドに何が入るか」まで書き、正常エントリーからの利確・損切り、足内競合の2通り、受付前拒否、同時保持上限、有効時間切れ、週末持ち越し禁止、run 末尾の残存処理の8経路を1件ずつ通している。T01 で見つかった未記述と本書での対処は第17節に一覧する。

**テスト**【提案】: 単体（全順序化の鍵、丸めの方向、予算の式、足内解決の再帰）、意味論（受付拒否で注文と予約が残らない、受付と約定の原子性、同じ `event_id` の再配送、終端後の別イベント、予約移管の二重計上、期限と始値の同時刻、保護決済と通常決済の競合、末尾の非執行、warmup 中の注文ゼロ）、プロパティ（同一入力の再実行で trace が完全一致、`balance` と `equity` と枠の恒等式が全 snapshot で成立）、golden（検証戦略 A の1取引分の trace を固定）【合意済み】上位 §4.7.15 E・全体計画 §8.2。

## 12. 対象外（段階3以降）

本節は**時期**の線引き（段階2で作らないもの）であり、第1.2節は**担当**の線引き（本書 v0.1 が決めないもの）である。

- 指値・逆指値・実行可能な価格制限付き注文 → 段階6・D10。段階2は能力検査で拒否。
- 部分約定・増し玉・分割決済 → 段階6・D10。
- 複数建玉・複数銘柄の台帳とリスク配分、`strategy_priority` の設定値 → 段階6・D10。
- 期間 Exit と、初期利確の算定時点の変種 → 段階4 以降（D05 §10.2）。損切り水準の更新（トレーリング、`UPDATE_STOP`）と待機・追い越し・遡り・確認試行の判断履歴の表は、**v1.5（2026-09-22）で第8.3節・第9.2節に反映済み**。
- 未約定注文の週末持ち越しと、その設定の型名 → 段階6・D10。
- 受付前拒否の再審査（回数上限・設定の置き場所） → 段階6・D10。
- 距離型の保護水準（実約定価格を起点に損切りを置く） → 段階6・D10。段階2は拒否し、価格水準型へ暗黙変換しない。
- 証拠金・レバレッジ検査、口座強制縮小の対象と優先順位、約定直後以外の緊急決済の実行時点 → D10。
- 可変 spread・時間帯別 spread・詳細な費用内訳 → 段階6・D10。
  - **D50 実装 PR 3 の注記（2026-12-21）**: 時間帯別 spread（時刻と曜日のマスごとの幅の表）は D50 で前倒しした（D50 の決定 D50-1 (a)。第7.2節の注記）。判定に効くのは研究ポリシー第 7 版の登録（D50 の PR 6）から。可変 spread（1 分ごとの値）と指標の発表の上乗せは今も対象外（D50 第4.1節の (b)・(c)）。
- swap / rollover の計上 → ADR-0029 の改訂を要する別決定。
  - **v1.24 案（D29 実装 PR 3。スワップの計上）**: ADR-0029 は ADR-0047 で改訂され、計上する run の規則を第20節に写した。研究ポリシーの第 6 版・採用審査の規則の版 3・評価の側（取引の記録・注記・診断・レポート・評価 manifest）・封印の部分の値の取り込みは、D29 の実装 PR 4・PR 6・PR 2b に残る（本書の対象外）。
- 遅延シナリオ4ケースの処理順の検証 → 段階3・D08。
- 高速化版エンジンと参照実装の同値性検証、並列化 → 段階6。
- run の途中再開・実験間の状態引き継ぎ → 段階5以降。

## 13. 上位文書との差異

1. **受付の全順序の鍵に2項目を足した**。上位 §4.7.12 の鍵は `(decision_time, strategy_priority, opportunity_id, attempt_id)` だが、決済要求は取引機会を持たないため `opportunity_id` の位置が埋まらない。本書は先頭に `request_class`（決済が先）を足し、`opportunity_id` の位置を「発端となった対象の連番」（エントリーは機会、決済は建玉）に一般化した（第6.3節）。**4項目の相対順序そのものは変えていない**。
2. **`position_context@v1` に有効な損切り水準を加えた**。D04 §5 は段階2で読む項目を「約定価格・方向・数量」と例示しているが、固定リスクリワード比の利確にはリスク幅が要る【合意済み】D05 §11 の差異1。本書が項目の正本であり、D04 §5 の例示の追記を第15節で依頼する。
3. **フェーズ名の規則の食い違いを、共通カーネル側の改訂で解消した**（解消済み）。D02 は `^[A-Z_]+$`（数字不可）、D05 §6.1 は `P1_FEATURE` を使うと書いていた。Q1 の決定（選択肢1）により D02 §3.3 の正規表現を `^[A-Z][A-Z0-9_]*$` へ緩め、同じ PR で改訂した（D02 v1.5）。
4. **run 末尾の合図を渡す項目を公開バッチに足した**（解消済み）。D05 §7.2 の遷移9 が要求する末尾終端を起こす入口が `StrategyRuntime` に無かった。Q2 の決定（選択肢1）により `PublicationBatch.is_run_end` を足し、同じ PR で D05 §6.1 を改訂した（D05 v1.1。第10.2節）。
5. **`EntryProposal` に根拠の出力 ID が無い**。上位 §4.7.8 が要求する ID 連鎖を満たせないため、D05 への改訂依頼として第15節に挙げる（第6.1節）。
6. **段階2でレバレッジ・証拠金検査を行わない**。上位 §4.7.9 A は「数量上限、証拠金/レバレッジ、同時保有・未約定枠を合わせて検査」としているが、ADR-0015 の縦断範囲に証拠金モデルが無く、検査に使う値が存在しない（第6.4節）。同時保有・未約定枠の検査は行う（第8.2節）。
7. **複数の拒否理由が同時に成立したときの代表理由を固定した**。上位 §4.7.14 は「複数理由が成立した場合の代表理由と診断一覧の扱い」を後続へ委ねている。本書は受付前拒否についてだけ順位を定め（第5.2節）、`RUN_END` と `CARRY_NOT_ALLOWED` を他へ丸めないという同節の既存規則を満たす形にした。執行側の複数理由（gap と約定ずれ超過の同時成立）は上位 §4.7.12 が既に確定している（第7.5節の手順6）。
8. **クロス通貨の換算を基軸通貨経由の2ホップまで許す**（Q7 決定、選択肢2）。全体計画 §5.4.4 は「判断時点で利用可能な系列から取り、不足時は拒否する」とだけ定めている。本書は経路の選び方と、2本の系列の観測時点のずれの扱い（最も古い観測時点を採る・ずれを記録する・上限を超えたら拒否する）を第8.5.1節で足した。段階2（USDJPY・JPY 口座）の結果は変わらない。

上記以外に、上位設計書・全体計画書・ADR・D01〜D05 と食い違う提案はない。

## 14. D07 への引き渡し事項

| 項目 | 内容 |
|---|---|
| 指標と集計 | `BacktestResult.trace_tables` が指す表から計算する指標、取引機会の終端理由別（表3）・評価見送りの診断理由別（表2）の集計（全体計画 §7.5）。D06 は集計しない |
| swap 未計上の明記 | `swap_modeled=False` をユーザーへ伝わる形で出力に含める（ADR-0029） |
| 足内競合の診断 | `unresolved_intrabar_count` と割合の提示（ADR-0030） |
| 末尾3集計の使い分け | 採用指標と参考値の区別、費用区分の集計式（上位 §4.7.13 E） |
| 失敗 run の扱い | `status != COMPLETED` の run を採用評価に混ぜない規則の実装箇所 |
| 実験 manifest | run manifest の項目をどう実験側で固定するか（全体計画 §5.5） |
| holdout の許可 | `AsOfView` の `allowed_partitions` を決める `holdout_gate`（D03 §6.1） |

## 15. 既存文書への改訂依頼

Q1・Q2・Q6 の決定に伴う改訂と、紙上トレース T01 が見つけた阻害要因（発注の根拠になった出力の識別子が戦略ランタイムの戻り値に無い件）の解消は**本 PR で実施済み**である。残りは承認後に依頼する。

**実施済み（2026-09-21、本 PR）**

| 宛先 | 改訂内容 | 由来 |
|---|---|---|
| D02 §3.3（v1.5） | `PhaseRank.name` の正規表現を `^[A-Z_]+$` から `^[A-Z][A-Z0-9_]*$` へ緩めた | Q1 決定 |
| D05 §3・§6.1・§7.2（v1.1） | `PublicationBatch` に run 末尾を示す項目 `is_run_end` を足し、その扱いと遷移9 の発火条件を書いた | Q2 決定 |
| 上位設計書 §4.7.14・D02 §8.1（v1.5） | 保護水準の妥当性違反の理由コード `PROTECTION_INVALID` を両方の表へ足した（**同じ PR で更新する**【合意済み】D02 §8.1） | Q6 決定 |
| D05 §3・§6.2（v1.2） | `EntryProposal` に `intent_output_id` / `protection_output_id`、`ManagementRequest` に `source_output_id` を足した。**無ければ正常経路でも `OrderRequest` を組み立てられない**阻害要因であり、設計の選択ではなく欠落の補完のため本 PR で実施した（第6.1節） | T01 経路1 |

**未実施（承認後に依頼する）**

| 宛先 | 依頼 |
|---|---|
| D04 §5 | `position_context@v1` の例示に**有効な損切り水準**を足す（第13節の2。D05 §12 が既に依頼済みの項目を、本書が項目表として確定させた） |
| 上位設計書 §4.7.12 | 受付の全順序の鍵に決済要求を含める一般化（第13節の1）を追記する |
| 上位設計書 §4.7.14 | 受付前拒否で複数の理由が同時に成立したときの代表理由の順位（第5.2節、第13節の7）を、同節が「後続で具体化する」としている箇所へ追記する |

## 16. 決定事項（Q1〜Q14、すべて決定済み）

### 16.1 決定の一覧（2026-09-21）

起草時に選択式で提示した11項目（Q1〜Q11）と、D07 の承認時に D07 §15 から差し戻された3項目（Q12〜Q14、v1.2 で追加）。人間が 2026-09-21 にすべて決定し、本文へ反映済みで、**未決の項目は残っていない**。「選択肢 n」は起草時に並べた番号で、1 が起草時の推奨案である。**Q7 だけ推奨と異なる選択肢2 が選ばれた**。採らなかった案は、いずれも本文の該当節に「不採用」として1行ずつ残してある。

| # | 決めたこと | 決定 | 反映先 |
|---|---|---|---|
| Q1 | 処理段階の名前に数字を使えるようにするか | **選択肢1（推奨）**: 共通カーネルの名前規則を `^[A-Z][A-Z0-9_]*$` へ緩め、`P1_FEATURE` などをそのまま使う | §4.1、**D02 §3.3（v1.5、本 PR で改訂）** |
| Q2 | run 末尾に残った取引機会を終端させる合図をどう渡すか | **選択肢1（推奨）**: 公開バッチに「これが末尾である」ことを示す項目（`is_run_end`）を足す | §4.2、§10.2、**D05 §3・§6.1・§7.2（v1.1、本 PR で改訂）** |
| Q3 | 受付した成行注文を最初の始値で約定させるか1本見送るか | **選択肢1（推奨）**: `entry_delay_bars = 0` | §7.1.1 |
| Q4 | 許容できる不利な約定ずれの幅（USDJPY の初版値） | **選択肢1（推奨）**: 0.05 円 | §7.1.1 |
| Q5 | 注文の有効時間の初版値 | **選択肢1（推奨）**: エントリー20分・決済20分 | §7.1.1 |
| Q6 | 損切りの置き方が不正だった場合の受付前拒否の理由コード | **選択肢1（推奨）**: 専用の語 `PROTECTION_INVALID` を正本2文書に足す | §5.2、§6.4、§8.3、**上位設計書 §4.7.14・D02 §8.1（v1.5、本 PR で改訂）** |
| Q7 | 口座通貨と決済通貨が違う場合の換算経路 | **選択肢2（推奨ではない）**: 基軸通貨（USD）を経由する2ホップまで許す | §8.5.1、§3 の型表（`ConversionPolicy` / `ConversionPath` / `ConversionLeg`）、§9.3 |
| Q8 | 足内の競合を解決する解像度階層をどの設定に置くか | **選択肢1（推奨）**: 実行ポリシー（`ExecutionPolicy`）の項目にする | §7.4、§3 の型表、§9.3 |
| Q9 | 2ホップ換算で、2本の系列の観測時点のずれをどこまで許すか | **選択肢1（推奨）**: 上限を換算ポリシーの項目（`ConversionPolicy.max_observation_skew`）に置き、初版値を執行足1本分（15分）とする | §8.5.1 の規則6、§3 の型表、§9.3 |
| Q10 | 受付時の参照価格をどの足から取るか | **選択肢1（推奨）**: 直前に完了した執行足（15分足）の終値（bid）。ask は spread モデルで導く（`EXECUTION_SERIES_LAST_CLOSE`） | §6.4 の手順3、§3 の型表（`ReferenceQuoteSource`）、§7.1.1 |
| Q11 | 候補の始値が run 末尾以降になる注文を、受付時に拒否するか受け付けて末尾で取り消すか | **選択肢1（推奨）**: 受け付けて、末尾で `CANCELED`（理由 `RUN_END`）にする | §5.1 の遷移4、§5.3、§10.1 の手順5 |
| Q12 | 約定1件ごとの費用を区分別の金額列として持つか、符号化された1列の復号規則を定めるか | **選択肢1（推奨）**: 区分別の金額列（`cost_commission_amount` など3区分×2列）を表9 に足し、`costs` 列も残す | §9.2（v1.2、PR #17）。由来: D07 §15 の改訂依頼1 |
| Q13 | run 中の含み損益の評価に使う価格の出どころ | **選択肢1（推奨）**: 直前に完了した執行足の終値。買いは bid、売りは spread モデルで導く ask（受付時の参照価格 Q10 と同じ出どころ） | §8.1（v1.2、PR #17）。由来: D07 §15 の改訂依頼2 |
| Q14 | 平坦化の規則の3つの穴（複合表の接頭辞・入れ子レコード・区分タグ付き union） | **選択肢1（推奨）**: 行そのものの型は接頭辞なし・入れ子は `<フィールド名>_` を接頭辞に再帰的に開く・union は `kind` 列＋全変種の和集合・複合表の従の型は型名を接頭辞にする | §9.1（v1.2、PR #17）。由来: D07 §15 の改訂依頼3 |

### 16.2 Q7・Q9〜Q11 の決定が本書に与えた影響

**Q7（換算経路）から派生した作業**。「2本の系列の観測時点のずれを結果に残す規則」が必要になったため、第8.5.1節に経路の選び方と8つの規則を書いた（最も古い観測時点を採る・ずれを `ConversionPath.skew` として必ず記録する・上限を超えたら拒否する・経路を根拠記録に残す）。段階2（USDJPY・JPY 口座）は決済通貨と口座通貨が一致するため換算は率1の恒等換算であり、**この決定によって段階2の結果は変わらない**。

**Q9（観測時点のずれの上限）**。上限の置き場所を換算ポリシー（`ConversionPolicy.max_observation_skew`）とし、初版値を執行足1本分（15分）に確定した（第8.5.1節の規則6）。ずれの許容量は「約定の意味」でも「リスク上限」でもなく換算固有の設定であり、実行ポリシーやリスクポリシーに混ぜると、換算を変えたい実験が約定やリスクの版まで動かすことになる。初版値を執行足1本分にするのは、それより大きいずれを許すことが、執行足1本分の値動きを見落とすことと同じだからである。上限値は run manifest の `conversion_policy_ref` から読める（第9.3節）。段階2の結果は変わらない（恒等換算のため）。**不採用**: 上限を置かず `skew` の記録だけにする案（選択肢2。何時間ずれた換算率でも受け付けてしまい、結果を見るまで気付けない）、2本の観測時点が完全に一致する場合だけ許す案（選択肢3。規則は最も単純だが、粒度の違う系列を組み合わせた瞬間に換算が常に失敗する）。

**Q10（受付時の参照価格の出どころ）**。直前に完了した執行足（15分足）の終値（bid）に確定した（第6.4節の手順3、`ReferenceQuoteSource.EXECUTION_SERIES_LAST_CLOSE`）。参照価格は「約定がどれだけ不利にずれたか」を測る基準であり（上位 §4.7.9 C）、測る対象と同じ系列から取らないと、ずれの中に系列の粒度差が入り込む。**この決定は段階2でも結果を変える**: 初版データでは15分足と1時間足が別々の入力ファイルで、1時間足を15分足から集約していないため（D03 §2・§5.1）、同じ時刻でも終値が食い違いうる。食い違った場面では、戦略から見て妥当な損切りが執行系列との比較で `PROTECTION_INVALID` になって受付前拒否されることがある（第6.4節の手順3の「系列をまたぐこと」の行、[T01](../traces/T01_paper_trace.md) 経路4）。これは規則の帰結であって不具合ではなく、`ReferenceQuote.source_bar` にどの系列のどの足を使ったかが残る。**不採用**: 戦略が判断に使った評価系列の最新確定足の終値を使う案（選択肢2。戦略の判断と参照価格の出どころは揃うが、約定は執行系列で起きるため約定ずれの数値に系列差が入り込み、評価系列が粗い構成では参照価格が最大で評価足1本分古くなる）、実験設定で参照価格の系列を明示指定する案（選択肢3。執行系列と食い違う組合せを作れてしまい、段階2で使わない設定が1つ増える）。

**Q12〜Q14（D07 から差し戻された3件）**。いずれも D07 v1.0 の承認時に「設計の選択を含むため D06 で決める」として残した項目である（D07 §15）。**Q13 の決定は段階2 の結果を変える**: run 中の `equity` が一意に定まるため、D07 の最大ドローダウン（含み損益込み）が紙上トレース [T01](../traces/T01_paper_trace.md) の数値で検算できるようになり（`1,312 JPY`、率 `0.001312`。T01 §9.4）、D07 §5.2 の15指標がすべて手で確かめられる。**Q12 と Q14 は段階2 の指標を変えない**: Q12 が足す列を読むのは D07 v0.2（段階4）であり、Q14 は既に使われていた列名（D07 §4.2）を規則として書き下ろしたものである。Q14 に伴い `Reason` の列名の例を `*_reason_code` から `*_code` に直したのは、一般規則と D07 §4.2 の双方に合わせるためで、**列名が変わるのは規則の文面だけであり、実装済みのコードは無い**。

**Q11（候補の始値が run 末尾以降になる注文）**。受け付けて末尾で `CANCELED`（理由 `RUN_END`）にすることに確定した（第5.3節）。上位設計書 §4.7.13 F の時刻表（run_end=22:15、期限22:20 →「受付済みなら CANCELED/RUN_END」）とそのまま一致し、末尾手順5（残存する受付済み注文の取消、第10.1節）に段階2で通る経路ができるため、意味論テストを書ける。この経路が起きるのは、約定後の受付（rank 13）で受け付けた決済注文の候補の始値が run_end と一致した場合である（第5.1節の遷移4）。**不採用**: 受付時に `RUN_END` で受付前拒否する案（選択肢2）、実験設定で選べるようにする案（選択肢3）。理由は第5.3節に書いた。

## 17. 紙上トレース T01 で洗い出した未記述と、その反映

[T01](../traces/T01_paper_trace.md) は検証戦略 A の8経路と検証戦略 B を、D03 → D04 → D05 → D06 の型とフィールド名で1判断時点ずつ追った文書である。そこで「書けない＝本書に記述が無い」箇所として見つかったものと、本書での対処を次に示す。

| # | 未記述だった点 | 対処 | 反映先 |
|---|---|---|---|
| 1 | 受付時の参照価格をどの系列・どの足・どの項目から取るかが決まっていない | 実行ポリシーの項目（`reference_quote_source`）にし、段階2は直前に完了した執行足の終値とした（Q10 決定、選択肢1） | §6.4 の手順3、§3、§16 |
| 2 | 台帳更新フェーズ（rank 1）の内容が、保護決済を1つの確定単位でまとめる規則（§4.4）と重複していた | rank 1 を「確定後の含み損益の再評価と台帳 snapshot の記録」に限定した | §4.1、§4.2 の手順2 |
| 3 | 建玉が開いたことを知らせる通知の `opportunity_id` の出どころが書かれていない | 約定した注文の `EntryRequest.opportunity_id` から取ると明記し、その機会が同じ判断時点で終端していても矛盾しない理由を書いた | §4.2 |
| 4 | 期限切れ（遷移3）と末尾の取消（遷移4）が段階2で起きる条件が書かれていない | 遷移3 はどの設定でも発生しないこととその原因・テストの書き方を明記し、遷移4 は約定後の受付で受け付けた決済注文の候補が run 末尾と一致した場合に起きることを明記した | §5.1、§5.3 |
| 5 | 週末持ち越し禁止と「期限内に候補なし」が同時に成立したときの代表理由が無い | 受付前拒否の代表理由の順位表を置いた（`RUN_END` → `CARRY_NOT_ALLOWED` → `NO_CANDIDATE` → `PROTECTION_INVALID` → `RISK`） | §5.2、§13 の7 |
| 6 | 候補の始値が run 末尾以降になる注文の扱いが未決（上位設計書 §4.7.13 F が「詳細設計対象」としたまま） | 受け付けて末尾で `CANCELED`（理由 `RUN_END`）にすることに確定した（Q11 決定、選択肢1） | §5.3、§16 |
| 7 | エンジンが生成する決済要求の `valid_for` に何を入れるかが書かれていない | `close_valid_for` をそのまま入れると明記した | §7.3 |
| 8 | 利確水準の検査に失敗した場合と、管理要求が返らなかった場合の建玉の扱いが書かれていない | 前者はその要求だけ適用せず `PROTECTION_INVALID` で記録、後者は利確を持たないまま継続すると明記した | §8.3 |
| 9 | 銘柄別の実行ポリシー（許容不利約定幅）に対象銘柄が無い場合の扱いが書かれていない | 実行前のデータ能力検査で照合し、不足は `FAILED_CAPABILITY` とした | §7.1.1、§10.5 の手順2a |
| 10 | run 末尾の3つの処理（注文の取消・機会の終端・最終 snapshot）の順序が書かれていない | 手順5〜7 としてこの順に行うことと、その理由を書いた | §10.1 |
| 11 | spread の価格反映分を記録する費用区分が無い（執行モデルの滑りと提示価格の幅を分けて集計できない） | 費用区分に `SPREAD_IN_PRICE` を足した | §3、§7.6 |
| 12 | リスクポリシーの費用予算が固定額（`Money`）で、数量に比例する費用予算 `C(Q)` を表せない | リスクポリシーから固定額の項目を外し、`C(Q)` は費用モデルから計算すると明記した | §3、§6.4 の手順5、§7.6 |
| 13 | 参照価格に鮮度の上限を置くかどうか（仮置き） | 段階2は置かない。直前に完了した執行足に限るため鮮度が構造的に1本分以内に収まる。段階3で再判断する。→ **段階3 では上限を変えない**（検証戦略 B で必要にならなかった。2026-09-25 の人間の決定、v1.9）。次の再判断は、段階4 以降で必要が出たときに行う | §6.4 の手順3、T01 §5.3 |
| 14 | 参照価格を**どのポートから**引くかが書かれていない（戦略向けビューは期待足が未到着なら古い足へ戻らない） | エンジンが rank 0 で処理し終えた最新の執行足を `ExecutionSeries.bar` で引くと明記した | §6.4 の手順3 |
| 15 | 6件の受付前拒否の理由コードそれぞれについて、実行で起きるか・どう検証するかが書かれていない | 理由コードごとの到達可否と検証の仕方の表を新設した | §5.2 |
| 21 | 審査の途中（手順4 の保護水準の妥当性など）で拒否すると、審査記録の必須項目（許容不利価格・丸め後の損切り・換算率・費用予算）を構築できない | どこまで進んだかを示す `reached_step` を足し、手順5 以降が作る項目を省略可能にした。審査記録を残す条件も「手順3 まで到達した試行」に一般化した | §3、§4.4、§6.4 の手順8 |
| 20 | 保護水準が**戦略の見ていない系列**と比べて検査されること（評価系列と執行系列は別々の入力ファイルで、終値が一致する保証が無い）が書かれていない | 手順3 に「系列をまたぐこと」の行を足し、規則の帰結であって不具合ではないことを明記した。Q10 の影響欄も「段階2でも結果が変わる」に直した（Q10 は選択肢1 で決定済み） | §6.4 の手順3、§16.2 |
| 16 | 換算の経路（各 leg の系列・率・観測時点・ずれ）を保存する場所が15表のどこにも無い | `EvidenceRecord` に `conversion_paths` を足し、規則8 として明記した | §3、§8.5.1、§9.2 |
| 17 | 恒等換算では参照する市場系列が無く、`ConversionLeg` を1本も作れない | `ConversionPath.legs` を0本（恒等）・1本（直接）・2本（基軸通貨経由）とした | §3、§8.5.1 の規則1 |
| 18 | 可変長の入れ子（レコードの `tuple`）を Parquet へ保存する規則が無い | 要素ごとに正規化エンコード文字列にし、その `list` 列として保存すると明記した | §9.1 |
| 19 | `EntryProposal` に根拠の出力 ID が無く、正常経路でも `OrderRequest` を組み立てられない（阻害要因） | D05 §3・§6.2 を本 PR で改訂し（v1.2）、`intent_output_id` / `protection_output_id` / `source_output_id` を足して解消した | §6.1、§15、D05 §3・§6.2 |

T01 が「本書の範囲では追えない」と記録したもの（検証戦略 B の後続確認・待機、複数建玉の台帳など）は、いずれも第1.2節の第4列または第12節で担当と時期が決まっているものであった。**このうちエンジン側の担当だった4件（待機中の評価要求の検査・待機の出来事の処理点・トレーリングの適用意味論・段階3 の判断履歴の表）は v1.5（2026-09-22）で埋めた**（第4.1節・第4.4節・第8.3節・第9.2節）。複数建玉の台帳は段階6・D10 のままである。

## 18. 配布 tick 記録を再現するモデルの約定（OANDA MT5 API の 1 分足の経路）（v1.16 案。2026-10-17）

本節は、配布 tick 記録を再現するモデルの規則 0〜2（D12-75〜D12-77。D12 §11.12）と、2026-10-17 の人間の指示で追加承認された方針（D12-80〜D12-89。原文は D12 §0.1.26）を、約定・能力検査・記録の規則として書く。足の生成・1 分ごとの区分（休場・取得不足・記録あり・無記録）・被覆の属性・時刻の規則の表は D03 §15 が正本で、本節は再定義しない。単一 run の評価は D07 §28、長期間の評価は D11 §12。**無記録の扱い・再開時のギャップ・上位足の生成・能力検査は 4 文書で一体に改訂する**（D12-36、2026-10-17 の指示 3-A）。

### 18.1 適用範囲と、既存の規則との関係

- **適用範囲**: MT5 経路（D03 §15.1）の snapshot を使う run。HistData 経路の snapshot を使う run の規則は変えない（第7節・第10.5節のまま）。どちらの経路の snapshot かは snapshot の manifest の `conversion` の経路で決まる（D03 §15.6 の 4）。

| 既存の規則（節） | 本節での関係 | 根拠の決定 |
|---|---|---|
| 解像度階層は 15 分足 1 段（第7.4節の「段階2の帰結」） | **追加**: MT5 経路の階層は `[<通貨>/15m/bid, <通貨>/1m/bid]` の 2 段（第18.2節） | D12-28（§11.8.1 の A-4〜A-9） |
| 適合検査 1・5「下位足が親を完全に被覆」「欠損なく存在」（第7.4節） | **変更**（MT5 経路）: 「下位足の不足」は取得不足だけ。無記録の分は不足に数えない（第18.2節） | D12-75・D12-76・D12-80 |
| 保護水準の到達は足の高値・安値で判定（第7.3節） | **変更**: 無記録の分では判定しない。次に記録のある分で判定する（第18.3節） | D12-76 |
| 始値の gap の処理は執行足の始値の段だけ（第7.5節の手順 1〜6）。始値が保護水準を越えていれば始値を基準にする（第7.1節の但し書き） | **変更**: 再開の分（無記録の後の最初の記録のある分）の始値にも同じ手順を当てる。執行足の途中の再開を含む（第18.4節・第18.5節）。利確を越えた始値では利確の水準を基準にし、但し書きを当てない（第18.7節） | D12-77 |
| 成行は候補の始値で約定し、欠損時に後続の足へ置換しない（第7.1節） | **変更**（MT5 経路）: 候補の始値の分が無記録なら、期限の前の次に記録のある分の始値で約定する（無記録は欠損（取得不足）ではない。第18.4節） | D12-76・D12-86 |
| 有効期限は足の到着に依存せず進む。同時刻なら期限切れが先（第5.3節） | **そのまま**。無記録の中でも期限は進み、無記録の中で期限が来た注文は再開の後に約定しない（第18.4節の手順 0） | D12-86 |
| 予定した候補の足が無いまま過ぎたら `FAILED_DATA_ERROR`（第10.4節・第10.6節） | **変更**（MT5 経路）: 無記録の足では run を止めない。取得不足は実行前に止まる（第18.9節） | D12-76・D12-80・D12-85 |
| 実行前のデータ能力検査（第10.5節） | **変更**（MT5 経路）: 取得不足だけで実行不可にする。時刻の規則の表の承認済みのハッシュを検査する。報告に被覆を載せる（第18.9節） | D12-48・D12-80 |
| 判断履歴（第9.2節）・run manifest（第9.3節） | **追加**: 被覆・再開・準備のやり直しの記録（第18.10節） | 2026-10-17 の指示 3-A |
| 足内競合の損切り優先（第7.4節の手順 4、ADR-0030） | **そのまま**。最小解像度（1 分足）の同じ分で両方に届けば損切り。再開の分とその後の分にも同じ（第18.6節） | ADR-0030（2026-10-17 改訂） |

### 18.2 解像度階層と「下位足の不足」（D12-28・D12-75・D12-80）

- MT5 経路の実験設定では、`ExecutionPolicy.resolution_hierarchy` を `[<通貨>/15m/bid, <通貨>/1m/bid]` とする（宣言の置き場は Q8 決定のまま）。15 分足は 1 分足から作られた足（D03 §15.4）。
- **「下位足の不足」は取得不足（D03 §15.2 の順 2）だけを指す**。無記録の分は不足に数えない（ADR-0030 の 2026-10-17 改訂）。適合検査は次のように読む。

| # | 検査 | MT5 経路での合格の条件 |
|---|---|---|
| 1 | 被覆 | 親の足の区間のうち、カレンダーのセッションの分が、**記録のある 1 分足と、無記録と記録された分（D03 §15.6 の `UNRECORDED_MINUTES`）で隙間なく覆われる**こと。取得不足の分があれば不合格 |
| 2 | 価格基準 | 今のまま（bid で一致） |
| 3 | 足境界 | 今のまま（1 分足の境界が親の境界に整列）。**MT5 経路では、子の 1 分足が親の区間に収まり分の境目に揃っていれば合格とし、端の無記録の分は検査 1 と同じく欠けに数えない**（D12-110。人間の決定の原文は D12 §0.1.30） |
| 4 | 利用可能時刻 | 今のまま |
| 5 | 存在 | run 区間で、階層の各系列に**取得不足が無い**こと（無記録の分・無記録の足は合格） |

- 親の 15 分足が全分無記録で作られていない場合（`NO_RECORD_BAR`）は、検査 1〜4 の対象の親足が無いだけで、不合格にしない（その 15 分間は判定する価格が無い。第18.3節）。
- **1 分足の系列の公開**（D12-111。人間の決定の原文は D12 §0.1.30）: 階層の 1 分足の系列は、戦略が入力として 1 分足を宣言していなければ公開フィードの公開・予定境界のイベントを出さない（約定の解決だけに使い、1 分ごとの判断時点を作らない）。宣言していれば公開する（その戦略は毎分評価される。表20 にも載る）。

### 18.3 無記録の分の中での約定（規則 1。D12-76）

- **無記録の分では、新規約定・利確・損切りを判定しない**。その分は「触れなし」として次の記録のある分へ進む。直前の価格で判定しない（前値で埋めるのと同じ働きになるため。D12 §11.12.2 の「選択肢にしなかった案」）。
- 待っている注文（受付済みで未約定の成行）と有効な保護水準は、**次に記録のある分**で判定する（第18.4節）。
- 時間は進む: 判断時点（`ScheduledBoundary` に結び付く。D03 §7.2）・有効期限・待機の期限・週末の判定は、記録の有無と関係なく予定どおり進む（D12-85「時間と注文のライフサイクルは進める」）。
- **建玉と注文を消さない。架空の決済をしない**（D12-85）。無記録が続いても、最後に記録のある価格で建玉を閉じたり、注文を取り消したりしない。注文が終わるのは、期限切れ・約定・既存の取消（run の末尾など）のどれかだけ。

### 18.4 再開の分での処理の順序（規則 2。D12-77・D12-86）

**再開の分**とは、取引カレンダーのセッションの中で、1 つ以上の無記録の分の直後にある最初の記録のある分（`m`。1 分足の開始時刻）である。執行足の始値の分 `T` が無記録なら、その執行足の最初の記録のある分が再開の分になる（第18.5節）。

再開の分 `m` では、次の順に処理する（第7.5節の手順 1〜6 を 1 分の解像度に広げたもの。新しい約定の考え方は足さない。D12 §11.12.3 の (a) の根拠）。

| 順 | 処理 | 価格 | 既存の規則 |
|---|---|---|---|
| 0 | **期限切れの確定**: `expires_at <= m` の受付済みの注文は、`expires_at` の時点で期限切れ（`EXPIRED`）であり、`m` でも以後も約定しない。無記録の中で期限が来た注文を再開の後に約定させない（D12-86） | — | 第5.3節（約定の条件 `open_time < expires_at`、同時刻なら期限切れが先）。`open_time` を `m` と読む |
| 1 | **既存の建玉のギャップ**: `m` の始値が、`m` より前から有効な損切りを越えていれば、その始値で損切りの約定（不利な側に滑った扱い。決済側の slippage を不利な向きに足す）。利確を越えていれば、利確の水準を基準価格として約定（有利な側の滑りは取らない） | 損切り: 買い建玉は `m` の始値の bid、売り建玉は ask。利確: 水準 | 第7.5節の手順 1、第7.1節の決済側の slippage の規則 |
| 2 | **待っていた成行の約定**: 受付済みの成行（新規・戦略の決済）のうち、**受付時に固定した候補の始値の時刻 `open_time`（`ScheduledOpen`。`entry_delay_bars` を当てた後）以後**で（`open_time <= m`）、かつ `m < expires_at` のもの（第7.5節の手順 2 の「適格な」）を `m` の始値で約定する。候補の始値より前の再開の分では約定しない | 新規の買いは ask、売りは bid に `entry_slippage`。決済は第7.1節の表 | 第7.1節。候補 `ScheduledOpen` は受付時に固定したまま記録し、実際の約定の分を `ExactExecutionTime(m)` に書く |
| 3 | 新規の建玉を初期化し、初期の損切りを有効にする | — | 第7.5節の手順 3 |
| 4 | 同じ始値が新しい損切りを越えていれば、同じ始値で損切り（緊急決済ではない） | 同じ始値 | 第7.5節の手順 4 |
| 5 | ギャップが無く、約定ずれが Δ を超えていれば、同じ始値で緊急決済。4 と 5 が同時なら 4 だけ | 同じ始値 | 第7.5節の手順 5・6 |
| 6 | その後、`m` の高値・安値と、続く分の高値・安値で、保護水準の到達を判定する（1 分足の走査。同じ分で両方なら第18.6節） | 水準 | 第7.3節・第7.4節 |

- 始値は 1 つの側にしか無いので、順 1 で 1 つの建玉の損切りと利確を同時に越えることは無い（越えた側を処理する）。順 1 で決済した建玉に順 6 は当てない。
- **ギャップの記録**: 再開の分ごとに、無記録の長さ（分）・直前の記録のある分の終値・再開の分の始値・その差を判断履歴に残す（第18.10節の表21）。
- **再開の分での約定の後の処理の時点**: **再開の分 `m` を処理点にし、約定の後の処理（約定通知・初期の利確の設定のための約定の後の評価・約定の後の受付。rank 11〜13）をその時点で行う**（Y6（D12-95）= (a)。第 20 回の決定。D12 §0.1.27）。戦略は `m` の時点で公開済みの足だけを読み（`m` を含む足はまだ公開されていない）、初期の利確は `m` から有効。

### 18.5 執行足の途中の再開

**v1.24 案（D29 実装 PR 3。スワップの計上）**: 完了した執行足の無い判断時点（全分無記録の足の後と、執行足の途中の再開の判断時点）でも、スワップを計上する run は rank 0 で未処理の日替わりを済ませる（第20.2節。D29 §4.4）。


- 再開の分が執行足 `[T, T+15分)` の途中（`T < m < T+15分`）にある場合も、第18.4節の順で処理する。**損切りを飛び越えた始値は、執行足の途中でも、その始値で処理する**（2026-10-17 の指示 3-C の 4）。
- 執行足の始値の分 `T` が無記録の場合、`EXECUTION_OPEN` の段（`T`）では約定・ギャップの処理をしない（`T` の始値の価格が無いため）。執行足の始値（D03 §15.4 の 4 値の始値）は最初の記録のある分の始値だが、それは `T` の時点ではまだ起きていないので、`T` の段で使わない。待っていた注文と建玉は再開の分 `m` で処理する。
- 執行足に無記録の分が 1 つでもあるとき、またはその足の中で再開の分の約定があったときは、保護水準の判定を親の 15 分足の高値・安値で始めず、**1 分足を時刻の順に走査する**（再開の分では第18.4節の順、その他の記録のある分では高値・安値の到達）。親の 4 本値の高値・安値は、無記録の分の前後の価格の飛びを含むので、どちらに先に届いたかも、ギャップの始値も表せないためである（ADR-0030「暗黙に親足の4本値へ落とさない」）。執行足の全分が記録ありで、足の中に約定が無いときは、今の第7.3節・第7.4節のまま（親で両方に届いたときだけ 1 分足を走査する）。
- 執行足の途中で約定した新規の建玉の保護水準は、約定した分から有効とする（第7.3節の「約定した執行足の開始時点から有効」を 1 分の解像度で読む。約定より前の分の高値・安値では判定しない）。
- 執行足が全分無記録（`NO_RECORD_BAR`）なら、その 15 分間は判定する価格が無い。予定の判断時点は来る（D03 §7.2）。`ExecutionBarComplete` で判定するものは無く、建玉と注文はそのまま次の記録のある分へ持ち越す。

- **処理する判断時点**（D12-115。人間の決定の原文は D12 §0.1.30.1）: 執行足の途中の再開の分（執行足の最初の観測の分ではない再開の分）は、**再開の分の判断時点で処理する（建玉だけでも判断時点を作る）**。その判断時点では、その分より前の確定した 1 分足の到達を時刻の順に見て（届いていればその分で決済）、届いていなければ再開の分の始値のギャップを見る（順 1）。処理点は始値の段（rank 11）。再開の分の高値・安値は、その分が確定した後（執行足の終わりの走査）で見る。建玉が無いときは判断時点を作らない。

### 18.6 再開の後の最小足で順序が分からない場合（ADR-0030）

- 再開の分を含め、1 分足（最小解像度）の同じ分の中で損切りと利確の両方に届き、順序が観測できなければ、今の規則どおり `UNRESOLVED_SL_PRIORITY` とし、**損切りを採用**する（2026-10-17 の指示 3-C の 5）。新しい裁定は足さない。
- 再開の分の始値が水準を越えていた場合は順 1 のギャップで決まり、競合として数えない（始値は 1 つの側にしかない）。

- **到達の方法の印の意味**（D12-117。人間の決定の原文は D12 §0.1.30.1）: 1 分足の走査で決まった到達は既存の語彙を使い、意味を固定する。**同じ 1 分足で損切り・利確の両方に到達したら `UNRESOLVED_SL_PRIORITY`（順序不明として損切り優先）、別々の分で到達順を解決できたら `RESOLVED_BY_CHILD`（下位足で解決）、片側だけなら `SINGLE_HIT`（片側到達）**。印はその処理点で確定している分だけから決める（未来の分を読まない）。

### 18.7 再開の分の bid・ask・スプレッド・スリッページ（既存の規則との関係）

| 項目 | 再開の分での扱い | 既存の規則との関係 |
|---|---|---|
| bid | 1 分足（bid の足）の始値・高値・安値 | 変えない（D12-26） |
| ask | bid ＋ 固定の幅（`FixedSpread`） | 変えない（第7.2節、D12-27「固定の幅を維持し、API の値は診断にだけ使う」）。API の `spread` 列は約定に使わない |
| 新規約定の slippage | `entry_slippage` を不利な向きに | 変えない（第7.1節） |
| ギャップの損切り | 再開の分の始値を基準に、`close_slippage` を不利な向きに | 変えない（第7.1節の「始値が既に保護水準を越えている場合は始値を基準にし、到達不能な保護水準の価格で約定させない」、第7.5節の手順 1） |
| ギャップの利確 | 利確の水準を基準価格にする（有利な側の滑りは取らない）。`close_slippage` の適用は既存の保護水準の到達による決済と同じ | **変更**（D12-77 (a)「利確は指値の価格」による）: 第7.1節の但し書き「始値が既に保護水準を越えている場合は始値を基準にし」は、利確（指値）のギャップには当てない。損切りのギャップには今のまま当てる。利確の水準は再開の分では取引されていない価格だが、指値の約定として有利な側の滑りを取らない保守側に倒した人間の決定である（D12 §11.12.3 の (a)） |
| 許容不利約定幅 Δ | 受付時に固定した参照価格と比べる。直前の執行足が全分無記録のときの参照価格は、最後に記録のある分の終値（観測時刻付き。Y2（D12-91）= (a)。第18.9節の 5） | 比べ方は変えない（第7.1節・第7.5節の手順 5） |
| 無記録の長さに応じた約定の禁止・追加の幅 | **置かない** | D12-77 で (c)（長い無記録の後の新規約定の禁止）を採らなかった。D12-75 で長さ・時間帯によらない |
| 費用の区分 | 今のまま（`SLIPPAGE_IN_PRICE`・`SPREAD_IN_PRICE`） | 変えない（第7.6節） |

- **利確のギャップを当てる分**（D12-116。人間の決定の原文は D12 §0.1.30.1）: 再開の分でだけ当てる。再開の分でない執行足の始値は従来どおり損切りのギャップだけ（利確は高値・安値の到達で水準）。

### 18.8 準備のやり直しと、建玉・注文（D12-84・D12-85）

- 全分無記録の日足（D03 §15.7）の後、日足を読む指標は準備不足（`WARMUP_INSUFFICIENT`）になる。評価の扱いはデータの開始前の準備不足と同じで、戦略の欠損の方針に従う（D05 §6.8。待機の方針でも待機に入らず見送りで決着する。検証戦略 B の日足を読む入力は待機（`WaitForInput`）を宣言しているが、準備不足では待機に入らず `Skipped` が記録される。D03 §15.7 のとおり最新足の読み取りも準備不足を返すので、作られない日足の公開を待つ経路に入らない）。**このとき建玉・注文・予約・保護水準は消さず、時間と注文のライフサイクルを進める**（D12-85）。保護水準の到達・期限切れ・約定は第18.3〜18.6節のとおり続く。
- 準備のやり直しそのものは run を止めない（基盤が `FAILED_DATA_ERROR` にしない。戦略が準備不足で失敗（`Error`）を宣言していれば、データの開始前と同じくその宣言に従う）。
- 建玉の管理の評価（`OnPositionUpdate` など、日足を読む評価）も同じく見送りになる。管理の評価が見送られても、すでに有効な保護水準は残る（第8.2節のまま）。

### 18.9 実行前のデータ能力検査（第10.5節の MT5 経路での読み方。D12-48・D12-80）

第10.5節の手順を次のように読む。

1. 手順 1・2a・2b・3・4・6 は今のまま。手順 4 の適合検査は第18.2節の読み方。**手順 5 の「既知の欠損・無効値・末尾不足」は、MT5 経路では取得不足（手順 2 で照合するもの）と検査報告の ERROR だけを指す**。無記録の区間（`UNRECORDED_MINUTES`）・無記録の足（`NO_RECORD_BAR`）・部分観測の足は既知の欠損に数えない（D12-75・D12-76）。第10.6節の表の「開始前の既知の欠損」も同じ読み方。
2. **手順 2（欠落の照合）**: 「カレンダー上存在すべき足の欠落」の代わりに、**取得不足**（D03 §15.6 の `ACQUISITION_SHORTFALL`）を照合する。
   - 執行に使う系列（執行系列と解像度階層の各段）: run 区間と重なる取得不足があれば実行不可。
   - 戦略が読む系列: run 区間と、その前の最長の履歴窓の分（窓の本数を取引カレンダーで数えた区間）に重なる取得不足があれば実行不可（第10.5節の手順 2「要求した期間・系列・ウォームアップ」）。取得の範囲の最初より前は、データの開始前（準備不足）として扱い、取得不足に数えない（D03 §15.2）。
   - **無記録の分・無記録の足・部分観測の足では実行不可にしない**（D12-75・D12-76）。**取得不足を無記録に読み替えない**（D12-80。2026-10-17 の指示 3-C の 6）。
   - 「run 区間の最初の予定の執行足が実データにあること」は、MT5 経路では「run 区間に取得不足が無いこと」と読む（最初の執行足が無記録の足であることは正当にありうるため）。**run 区間の予定の執行足がすべて全分無記録で、作られた足が 0 本でも、取得不足が無ければ実行可能**とする（実行するものが無いだけで、run 区間全体が休場のときと同じ扱い。第10.5節の手順 2）。
3. **手順 2c（追加。時刻の規則の表）**: snapshot の manifest の時刻の規則の表の SHA-256 が、承認済みの表の一覧（`docs/design/time_rules/approved_time_rule_tables.yaml`。D03 §15.9）に無いか、一覧の行の `revoked` が null でなければ（承認を取り消した表）実行不可（D12-48「run は承認済みハッシュの表しか受け付けない」）。一覧は run の開始の時に読み、run manifest の能力検査の群に一覧の SHA-256 を記録だけとして残す（識別子に入れない。第18.10節）。
4. **手順 6 の報告に足す項目**（全体のまま保存。合格・不合格のどちらでも）: 系列ごと（執行系列・階層の各段・戦略が読む系列）に、run 区間（読む系列は履歴の分を含む）の無記録の分数、無記録の区間の数と最長（分と区間）、時間足ごとの部分観測の足の数・無記録の足の数・被覆率の最小値、取得不足の区間（あれば）、時刻の規則の表の識別・版・SHA-256・変換の組、区分の印ごとの日数（確認済み／仮定付き（同じ）／仮定付き（違う））。価格は載せない。
   **【2026-12-28 注記（D65 の PR 3）】** ここで足した被覆の項目は、今までどおり全部を保存する。畳むのは、階層の検査の合格の記録だけである（第10.5節の手順 6 の注記）。

5. **全分無記録の執行足の後の「最新の執行足の終値」**（Y2（D12-91）= (a)。第 20 回の決定。D12 §0.1.27）: 直前の執行足が全分無記録なら、最後に記録のある分の終値を、その観測時刻（1 分足の開始時刻）とともに使う。当てる用途は、建玉の評価価格（口座の記録）、run の末尾の最終評価価格、受付の参照価格（第6.4節の手順 3 の `EXECUTION_SERIES_LAST_CLOSE`。許容不利約定幅 Δ の基準）、損切り水準の更新の検査の参照価格（第8.3節）。**約定には使わない**（約定は第18.4節）。第6.4節の「鮮度は執行足 1 本分以内」は、MT5 経路では観測時刻の記録（`terms_reference_quote_observed_at` など）に置き換える。

- **実装 PR #87 で確定した読み方（人間の決定の原文は D12 §0.1.30.1）**:
  - run の開始の直前の執行足が全分無記録のときの「最新の執行足」は、最後に記録のある分を含む執行足（終値はその分の終値、観測時刻はその分の開始）を使う。D12-91 (a) を run の最初の判断時点にも当てる。約定には使わない（D12-114）。
  - 区分の印ごとの日数（4）は「**実行通貨・run区間のUTC暦日数**」と明示し、全入力の確実性を表す数とは扱わない（D12-126。定義付きで採用）。研究上の補足は別途設計する。

6. **最終検証の run**（v1.19。D09 v0.5 §9.10.2 の段 2 (e)・§16.4 の 5）: 上の 2・3 と手順 5 の検査報告の ERROR（実行の可否の部分）は、最終検証では消費の前に run の外で manifest と検査報告だけで当てる（第10.5節の v1.19 の段落）。4 の報告に足す項目は、公開の後の run の中で数える。

### 18.10 記録（判断履歴と run manifest）

**判断履歴に足す表と列**（第9.2節の表20 の後ろ。主キーと辿り先の規則は第9.2節のまま）:

**v1.24 案（D29 実装 PR 3。スワップの計上）**: 表23（`SWAP_ACCRUALS`）は第20.6節。表21・22 と違い、**計上する run だけが書く**（行が 0 でも書く表21・22 の規則は表23 には当てない。D29 §5.1。「表の形は経路によらず同じ」は列の規則で、表の有無の規則ではない）。


| # | `TraceTable` | 正本の型 | 主キー | 辿れる先 |
|---|---|---|---|---|
| 20 の列 | `PUBLICATIONS`（公開記録。戦略へ公開した足。1 分足の系列は戦略が宣言したときだけ。D12-111）に列を足す | `expected_minutes`・`recorded_minutes`・`first_observed_at`・`last_observed_at`・`time_rule_row`（D03 §15.4） | `bar_key` | 戦略が読んだ足の被覆が判断履歴に残る（2026-10-17 の指示 3-C の 1「被覆情報が成果物まで残る」） |
| 21 | `RESUMPTIONS`（再開の記録） | 再開の分 1 つにつき 1 行: 系列・再開の分 `m`・無記録の始まり・無記録の分数・直前の記録のある分の終値・再開の分の始値・その差 | `(series, m)` | 同じ `m` の約定（表9 の `execution_time`）と注文の出来事（表8） |
| 22 | `HISTORY_RESETS`（準備のやり直し） | 戦略が読む系列の無記録の足 1 本 × **読み取りの窓 1 つ**ごとに 1 行: 系列・無記録の足の `bar_key`・**窓の種類**（`window_kind`: `BARS` 本数窓・`DURATION` 経過時間の窓・`LATEST` 最新足だけ）・**本数**（`window_bars`。本数窓だけ）・**末尾から除く本数**（`exclude_latest_bars`）・**経過時間**（`window_duration`。経過時間の窓だけ）・**準備不足になる時刻**（`insufficient_from`）・準備が再び整う足の `bar_key` とその時刻（`ready_at`）。経過時間の窓を本数に換算しない（D12-127） | `(series, bar_key, window_kind, window_bars, exclude_latest_bars, window_duration, insufficient_from)`（D12-127・D12-128） | 表2 の見送り（`WARMUP_INSUFFICIENT`）の評価 |

- 表21 は run 区間の執行系列の再開の分をすべて載せる（建玉・注文が無かった分も。後から件数を数え直せるようにする）。
- 表22 の各行の「準備が再び整う足」は、**実際に準備が整う足**（後に続く全分無記録の足も考えた結果。窓の中に 2 本目の全分無記録の足が来れば、その後の足で数え直した結果）を指す。同じ足を指す行がありうる。「準備の期間の合計」は期間の和集合で数え、重ねて数えない（D07 §28.3）。
- 表22 は run の開始の時に、snapshot と戦略の宣言の窓から決定的に作る（全分無記録の日足。日中の時間足の全分無記録の足も同じ。D12-90 (a)）。
- **表の形は経路によらず同じにする**: 下で足す列（表8・表9・表20）は HistData の経路の run にも置き、値は `None`（無記録が無いので該当しない）とする。表の形を経路で変えない（D07 §8.1 の固定の表の形）。HistData の経路の規則（約定・判定）は変えないが、判断履歴と評価の表の列が増えるので、HistData の経路の run の成果物の形・評価の `result_digest`・固定出力（golden）は実装 PR で変わる（語彙の追加で旧 run の固定出力が変わった D07 §6.1 と同じ扱い。実装 PR で固定出力を更新し、変わった理由を記録する）。
- 表9（約定）に列 `resumed_after_unrecorded_minutes`（再開の分での約定なら無記録の分数、そうでなければ `None`）と `gap_kind`（`STOP_GAP`・`TAKE_PROFIT_GAP`・`DEFERRED_FILL`・`None`）を足す。表8（注文の出来事）の期限切れの行に列 `expired_in_unrecorded`（期限が無記録の中で来たか）を足す。

**run manifest に足す項目**（第9.3節の表）:

| 群 | 項目 |
|---|---|
| 入力 | `time_rule_table_ref`（識別・版・SHA-256・変換の組。snapshot の識別子から決まるので `ConfigDigest` を変えない） |
| 能力検査 | 承認済みの表の一覧の SHA-256（**記録だけ**。`ConfigDigest`・`RunId` の対象にしない。無関係な版の承認・取り消しで一覧が変わっても、同じ設定の run の識別子を変えないため） |
| 能力検査 | 第18.9節の 4 の項目（`DataCapabilityReport` の全体の中） |
| 再開 | 再開の分の数、再開の分での約定の数（ギャップの損切り・ギャップの利確・待っていた成行）、無記録の中で期限切れになった注文の数、準備のやり直しの数 |

- **実装 PR #87 で確定した読み方（人間の決定の原文は D12 §0.1.30.1）**:
  - 表8 の `expired_in_unrecorded` は、期限の直前の分（`expires_at` の 1 マイクロ秒前を含む分）が無記録なら真（D12-118）。
  - 表22 の対象と窓（D12-112・D12-119・D12-127）: 「本数窓・経過時間窓・最新足の読み取りについて、実際の読み取りが準備不足になる条件と記録を一致させる。run開始前に起き、run中まで影響するものも含める。」経過時間の窓だけで読む系列も表22・run manifest の件数・評価の集計に載せる。窓は「窓の種類・本数・末尾から除く本数・経過時間を区別し、主キーも対応させ」、「準備不足になる時刻と復帰する時刻は、実際の読み取り条件・カレンダー・公開遅延に一致させ」る（D12-127）: 準備不足になる時刻は、その無記録の足を必要とする読み取り（`latest_available` は期待される最新足、`history` は窓の足と基準の足。D03 §15.7）が、その足の予定の公開時刻（遅延シナリオ込み）以後に初めて準備不足を返す時刻。復帰する時刻は、読み取りが実際に足を返すようになる時刻（窓の足がすべて作られて公開済み。後に続く無記録の足も考える）。**不足期間 1 つに 1 行**（D12-128「(a) 不足期間 1 つに 1 行。主キーに「不足になる時刻」を加える」）: 同じ無記録の足・同じ窓でも、間に読める期間を挟めば別の行にし、読める期間は不足にしない（例: 1 時間足 10:00〜11:00 だけが無記録で 3 本窓・末尾 2 本除外なら、11:00〜12:00 と 13:00〜16:00 の 2 行）。どちらも as-of ビューと同じ関数（`window_starts`）から導き、実行時の判定と記録の整合をテストする（本数窓・末尾から除く本数のある本数窓・経過時間の窓・最新足だけの 4 種）。

### 18.11 run の状態×出来事表（第10.6節）に足す行

| 出来事 ＼ 状態 | 実行前（能力検査） | 実行中 | `COMPLETED` | `FAILED_DATA_ERROR` / `FAILED_CAPABILITY` |
|---|---|---|---|---|
| （MT5 経路）run 区間に取得不足がある、または時刻の規則の表が承認済みでない | **遷移**: `FAILED_CAPABILITY`（第18.9節） | 到達しない（実行前に止まる） | 到達しない | 到達しない |
| （MT5 経路）無記録の分・無記録の足・再開の分（約定の側） | 到達しない（実行可否に影響しない） | **変化なし**: 第18.3〜18.6節で処理し、run を続ける（基盤は無記録を理由に止めない） | 到達しない | 到達しない |
| （MT5 経路）戦略が読む足が無記録の足で、その入力の欠損の方針が `Error` | 到達しない | **遷移**: 今の停止判定のとおり `FAILED_DATA_ERROR`（第4.2節・第10.4節、D05 §6）。日足の全分無記録は準備不足（`WARMUP_INSUFFICIENT`）として、日中の時間足の全分無記録も日足と同じく準備不足（`WARMUP_INSUFFICIENT`。D12-90 (a)）として、戦略の宣言に従う（D03 §15.7。準備不足で `Error` を宣言した戦略もデータの開始前と同じく止まる） | 到達しない | 到達しない |
| （MT5 経路）全分無記録の日足による準備のやり直し | 到達しない | **変化なし**: 評価は見送り、建玉・注文は持ち越す（第18.8節） | 到達しない | 到達しない |
| （MT5 経路）run の末尾の執行足が全分無記録で、建玉がある | 到達しない | **遷移**: 最後に記録のある分の終値を最終評価価格とし（観測時刻を記録）、第10.1節の手順で `COMPLETED`（Y2（D12-91）= (a)。第 20 回の決定。D12 §0.1.27） | 到達しない | 到達しない |

### 18.12 本節の要決定の記録（D12-95・D12-91。**第 20 回（2026-10-17）で決定済み**: Y6 (a)・Y2 (a)。原文は D12 §0.1.27。下の表は判断のときの記録）

| 番号 | 何を決めるか（状態・出来事・影響） | 選択肢 |
|---|---|---|
| **Y6**（D12-95） | **執行足の途中の再開の分で約定した新規の建玉の、約定の後の処理（約定通知・初期の利確の設定・約定の後の受付）をいつ行うか**。状態: 今の設計は約定を執行足の始値の段（`EXECUTION_OPEN`）にだけ置き、約定の後の処理（rank 12・13）を同じ判断時点で行う。出来事: 執行足の始値の分が無記録で、待っていた成行が足の途中の再開の分 `m` で約定する（検証戦略 B は NY 17:00 の判断の直後に約定するので、日替わりの直後の無記録で多く起きる見込み）。影響: (a) は戦略が `m` の時点の公開済みの足だけで約定の後の評価を行い、初期の利確が `m` から有効になる（判断の時点が 15 分の格子の外にできる）。(b) は約定の後の処理を執行足の終わり（`T+15分`）の判断時点で行い、`m` から足の終わりまでは初期の損切りだけが有効（利確が数分遅れて有効になる） | **(a) 再開の分 `m` を処理点にし、約定の後の処理（rank 11〜13）をその時点で行う**／(b) 執行足の終わりの判断時点で行う |
| Y2（D12-91） | 直前の執行足が全分無記録のときの「最新の執行足の終値」（評価価格・最終評価価格・受付の参照価格（第6.4節の手順 3）・損切り水準の更新の検査（第8.3節）） | D03 §15.10 |

### 18.13 テスト（D08 の分け方に従う。受入検証の全体は D12 §11.13）

| 種別 | 内容 |
|---|---|
| 人工データの受入検証（2026-10-17 の指示 3-C） | (2) 休場では準備が途切れず、予定取引日の全日無記録では準備をやり直す（建玉・注文は残る）、(3) 無記録の中で期限切れになった注文は再開の後に約定しない、(4) 執行足の途中の再開でも損切りを飛び越えた始値で処理する、(5) 再開の後の 1 分足で利確・損切りの順序が不明なら損切り優先、(6) 取得不足は無記録に読み替えられず `FAILED_CAPABILITY` で拒否される、(7) 足の公開時刻より前に指標や判断へ使われない。(1) の部分観測の足の被覆情報が成果物（表20・run manifest）まで残ることも確かめる |
| 単体 | 再開の分の判定（無記録の直後の最初の記録のある分、執行足の始値の分が無記録の場合）、第18.4節の順 0〜6 の順序（同じ分の期限切れが約定より先、ギャップの損切りが待っていた成行の約定より先）、価格の表（第18.7節）、適合検査 1・5 の読み方、能力検査の取得不足の照合（run 区間・履歴の分・取得の範囲の前）、表の承認済みハッシュの検査 |
| 意味論 | 無記録の分の価格を変えても（入力に無いので）結果が変わらない、記録のある分を 1 本足すと、その分より前の約定・判定は変わらない（未来の足を読まない）、人工データで、全分記録ありの 1 分足から作った 15 分足を執行足にした MT5 経路の run と、同じ 15 分足を 15 分足 1 段（第7節）で回した run は、執行足の中で損切りと利確の両方に届く足が無ければ、約定（時刻・価格）と損益が同じ（両方に届く足では 1 分足で解決されるので `RESOLVED_BY_CHILD` が現れうる）。比べるのは同じ人工データから同じ PR で作る 2 つの run で、既存の固定出力（golden）とは比べない（表の形は第18.10節で変わる） |

## 19. 円以外の決済通貨の換算（順 7 の換算レーン C1。v1.20 案。2026-11-03）

本節は、順 7 の計画書 [D17](D17_step7_eight_pairs_plan.md)（v0.4、2026-11-02 に人間が条件付きで承認。PR #128）の第2.3節が換算の設計文書 PR（C1）に割り当てた事項を、第8.5節・第8.5.1節の改訂として書く（D17 の仮置き 2「換算の設計は D06 の改訂として書く」）。**実装は書かない**（実装は C2）。本節を書くために、戦略の成績・封印データ（2024 年以降）・手元の旧データの CSV・研究期間の原データの価格は読んでいない。出てくる数は、設定ファイルの値（銘柄の設定の刻み・pip の大きさ、研究ポリシー第 3 版の費用の値）と、それらからの計算だけである。

**本節で使う短い名前**（初出の説明。以後はこの名前で書く）:

| 短い名前 | 何を指すか | 正式な識別子・出典 |
|---|---|---|
| 決済通貨 | 銘柄の損益が生じる通貨（銘柄の後ろ側の通貨。EURUSD なら米ドル、USDCHF ならスイスフラン、USDJPY なら円） | `Symbol.quote` |
| 口座通貨 | 口座の通貨。順 7 では 8 通貨とも円（D17-9 (a)） | `AccountSpec.currency` |
| 執行の snapshot | run が執行系列（取引する通貨ペアの足）を読む承認済みの snapshot。今までの `snapshot_ref` | `RunConfig.snapshot_ref` |
| 換算の snapshot | run が換算の率（USDJPY の足）を読むための、もう 1 つの承認済みの snapshot（D17-3a (a)） | 本節で足す `RunConfig.conversion_snapshot_ref`（仮置き C1-1） |
| 組（変換の組） | 時刻の規則の表の標準仮説だけで作った snapshot（`standard`）か、候補の変換で作った snapshot（`candidate`）か | D03 §15.9 の 6 の `variant` |
| 脚 | 換算の経路を作る 1 本の通貨ペアの観測（系列・足・率・観測時刻・逆数かどうか） | `ConversionLeg` |
| 古さ | 換算に使った観測が、換算する処理点の時刻からどれだけ前か（処理点の時刻 − 経路の観測時刻）。上限の判定は休場の時間と、取引の通貨ペアに記録の無い分を除いて測る（**v1.22 案**、決定 (31)）。上限は 30 分（**v1.23 案**、決定 (32)） | 本節の規則 9 |
| ずれ | 2 本の脚の観測時刻の差。記録は実際の差、上限の判定は休場の時間を除いて測る（**v1.21 案**、決定 (28) (a)） | `ConversionPath.skew`（第8.5.1節の規則 5・6） |
| 回帰確認用のダイジェスト | 換算の実装の前と後で USDJPY の計算が変わっていないことを確かめるための、コードが変われば必ず変わる項目を除いたダイジェスト | 本節の第19.15節（D17 の仮置き 8） |

### 19.1 正本と、本節が既決に対して行うこと

**根拠の人間の決定**（原文は D17 §0.5.1。本節は要約で、原文が正本）:

| 決定 | 内容 | 本節で当てる場所 |
|---|---|---|
| D17-3a (a) | 換算の率は、同じ組の承認済みの USDJPY の snapshot の、判断の時点で使える最新の確定足から取る。1 回の run が 2 つの snapshot を読む。2 つが同じ組であることを照合する | 第19.2節〜第19.4節 |
| D17-3b (a) | 換算の足の古さにも同じ上限（執行足 1 本分の 15 分）を置き、超えたら受付は受付前の拒否、費用の計上と時価評価は run の失敗。古さを記録する。**v1.23 案**: 上限の値は人間の決定 (32) で 30 分（執行足 2 本分）に変えた（原文は第19.19節の追加の決定 7） | 第19.5節 |
| D17-4 (a) | 換算を数量の決め方・費用・時価評価・決済の損益の 4 か所に当てる。最大ドローダウンは円建ての資産の推移から作り、別に換算しない | 第19.6節・第19.7節 |
| D17-9 (a) | 口座は円・初期残高 1,000,000 円・1 取引の損失予算 2%・口座全体の上限 20% を 8 通貨で同じにする | 第19.6節（式はこの値をそのまま使う） |
| D17-11 (a) | 価格の単位で書く費用（スプレッド・滑り・許容する不利約定の幅）は USDJPY の値を pip の数で写す。1 単位の手数料は円建てのまま | 第19.6節・第19.11節 |
| D17-13 (b) | 数量の仕様（pip の大きさ・数量の刻み・最小数量）は作業役が OANDA の公開ページを閲覧して確かめ、人間が結果を確認する | 第19.12節（記録の正本は受入れの文書 A1） |
| D17-14 (a) | 採用審査の「換算は率 1 だけ」の行（D16 §7.2 の行 5）の版 2 を換算レーンに含める | 第19.13節、D16 v0.4 案 |

**既決との関係**（第8.5節・第8.5.1節は【合意済み】のまま。下の表の「読み替え」「追加」だけを本節で行う）:

| 既決（節） | 本節での関係 | 根拠 |
|---|---|---|
| 換算は判断時点で利用可能な系列から取り、不足時は拒否する（第8.5節） | **そのまま** | 全体計画 §5.4.4 |
| 適用時点は受付の予約額・費用の口座通貨の計上・時価評価の 3 か所（第8.5節） | **追加**: 決済の確定損益の計上を加えて 4 か所にする。確定損益は「決済約定」の確定単位（第4.4節の表: 実現損益・費用・balance を同じ単位に含める）の中で計上されるので、**費用の計上と同じ処理点・同じ経路・同じ率**で換算する（第19.6節の (4)）【導出】 | D17-4 (a) |
| 規則 1 (b)「直接のペアが snapshot にあれば」（第8.5.1節） | **読み替え**: 「run が読む承認済みの snapshot の集合（執行の snapshot と換算の snapshot）に直接のペアの系列があれば」。経路の選び方の向き（恒等 → 直接 → 基軸通貨経由 → 換算不可）は変えない | D17-3a (a)。D17 §0.3 の整合の欄（決定記録は要らないと設計役は見る。本 PR の承認で確定） |
| 規則 2「各ホップは判断時点で利用可能な最新の確定足から取る。系列・足・項目の選び方は参照価格と同じ規則」（第8.5.1節） | **改訂**（決定 (18) (a)。第19.4節）: 脚は換算の通貨ペアの 1 分足の、処理点までに終わった最後に記録のある分から取る。15 分の境目の処理点では 15 分足の終値と同じ値・同じ観測時刻になる | D17-3a (a) の「最新の確定足」の具体化、(18) (a) |
| 規則 5・6（ずれの上限は脚の間だけ。超えたら用途に応じて拒否か run の失敗）（第8.5.1節） | **追加**: 規則 9（古さの上限。第19.5節）。上限の値と、超えたときの扱いは規則 6 と同じ。**v1.21 案の改訂**: 規則 6 のずれも、規則 9 と同じく休場の時間を除いて測る（第19.5節）。**v1.22 案の改訂**: 規則 9 の古さは、取引の通貨ペアに記録の無い分も除いて測る（第19.5節）。**v1.23 案の改訂**: 上限の値を 30 分にする（ずれと古さで同じ。第19.5節、仮置き C5-1） | D17-3b (a)、(28) (a)、(31)、(32) |
| 「段階2は換算が不要」「(b)(c) の分岐と規則3〜6 は段階3で使う」（第8.5節・第8.5.1節の末尾） | **実施**: (b)(c) と規則 3〜6・9 を C2 で実装する。段階2 の恒等換算の経路と記録の形は変えない | D17 §1.3 の表 |
| 予約額 `R(Q) = d × (P_limit − S) × Q × X + C(Q)`（第6.4節の手順5。上位 §4.7.10） | **具体化**: `X` と `C(Q)` の通貨を第19.6節の (1) で定める。式の形は変えない | 上位 §4.7.10、D17-4 (a)・D17-11 (a) |
| 費用予算 `C(Q) = commission_per_unit × Q × 2 ＋ close_slippage × Q`（第7.6節） | **具体化**: 手数料の項は円建てのまま、滑りの項（価格の単位）に `X` を掛ける（第19.6節の (1)）。`X = 1` なら今の式と同じ | D17-11 (a) |
| 受付時に確定した枠を決済まで保持し、価格・残高・換算率で再計算しない（第8.1節、上位 §4.7.10） | **そのまま**。予約額は受付の時点の率で決まり、後の率で計算し直さない | 上位 §4.7.10 |
| 金額の指標はすべて口座通貨建てで、評価の側では換算しない（D07 §7.1） | **そのまま**（D07 v2.17 案で注記だけ足す） | D07 §7.1 |
| 採用審査の行 5「換算は率 1 だけ」（D16 §7.2） | **版 2 を足す**（D16 v0.4 案。第19.13節） | D17-14 (a) |
| 研究の前提の表の「換算は率 1 だけ」の行（D13 §8.2） | **解除の注記を足す**（D13 v0.21 案） | D17 §2.3 |

### 19.2 換算の snapshot の指定と、同じ組であることの照合

**run の設定の形**【提案】（仮置き C1-1）: `RunConfig` に任意の項目「換算の snapshot」（案の名前 `conversion_snapshot_ref: SnapshotRef | None`。既定は `None`）を足す。

- **`None` のときは run の識別子の材料（`ConfigDigest`）に入れない**（正規化エンコードの mapping からこの項目のキーを除いてダイジェストを取る。第9.3節の v1.18 案の封印の並びと同じ作り方）。この扱いは D17 の仮置き 8（2026-11-02 に人間が「このまま」と決定）が「C1 は、換算の snapshot の参照が空の run では run の識別子の材料に入れない形にする」と定めたもので、第9.3節の「既定値も含めて常に入れる」（D13-23 (a)）に対する、封印の並びと同じ種類の例外である。空と空でない run はキーの有無で別のダイジェストになるので、違う run が同じ `RunId` になることは起きない。したがって、換算の snapshot を持たない既存のすべての run（USDJPY と円のペアの run）の `ConfigDigest`・`RunId`・run manifest は変わらない（D17 の仮置き 8 の (i)「既存の固定値テストが C2 の差分で書き換わらずに通る」の前提）。
- `None` でないときは材料に入れ、run manifest の入力の群に書く（第9.3節の表に足す行）。換算の snapshot だけが違う 2 つの run は別の `RunId` になる。
- **要る・要らないの規則**【提案】（仮置き C1-3）: 決済通貨が口座通貨と違う run では**必須**、同じ run では**書けば拒否**する。決済通貨が口座通貨と同じ run は恒等換算だけを使い、換算の snapshot を読まないので、意味の無い参照で識別子だけが変わることを防ぐ。

**実験設定のキー**【提案】（仮置き C1-2。書式の正本は D07 §18.2。D07 v2.17 案で行を足す）:

| 実験の種類 | キー | 形 | 解決先 |
|---|---|---|---|
| 単一実行（`split: NONE`） | `conversion_snapshot` | 承認済み snapshot の識別子（64 桁）1 つ。`snapshot` と同じ書き方 | `RunConfig.conversion_snapshot_ref` |
| 探索（`split` が `NONE` でない） | `conversion_snapshots` | `{standard: <USDJPY の標準の組>, candidate: <USDJPY の候補の組>}`。`snapshots` と同じ形 | 組ごとの `RunConfig.conversion_snapshot_ref`（`snapshots.standard` の run には `conversion_snapshots.standard`、`candidate` には `candidate`） |

単一実行の実験で `conversion_snapshots` を、探索の実験で `conversion_snapshot` を書けば拒否する（`snapshot`／`snapshots` と同じ規則。D07 §18.2）。研究ポリシーの比較の前提（basis）に換算の snapshot を足す形は、研究ポリシー第 4 版の設計文書 V1 が決める（D17 §2.6。本節の対象外）。

**同じ組であることの照合**【提案】（仮置き C1-4）: run を組み立てるときに、執行の snapshot の manifest と換算の snapshot の manifest（どちらも価格を含まない。D03 §3.7・§15.6 の 4）を次の項目で照合する。

| # | 照合する項目 | 合格の条件 | 理由 |
|---|---|---|---|
| 1 | 経路 | どちらも MT5 経路（`conversion.mt5` がある） | 組（`variant`）は MT5 経路の snapshot だけが持つ。HistData 経路の snapshot は換算の snapshot に使えない（HistData 経路で決済通貨が口座通貨と違う run は、換算の snapshot を書けばこの照合で、書かなければ要否の規則（仮置き C1-3）で、どちらも組み立ての段で止まる。第19.9節の 1 行目） |
| 2 | 組 | `time_rule_table.variant` が同じ | D17-3a (a) の「同じ組」そのもの |
| 3 | 時刻の規則の表 | 識別・版・SHA-256 が同じ | 同じ組の名前でも、表の版が違えば UTC への直し方が違いうる（D17 の指示書の「同じ版」） |
| 4 | 取引カレンダー | 識別と版が同じで、run に渡したカレンダーとも同じ（**最終検証の run では、研究期間の側について「run に渡したカレンダー」を記録票のカレンダー（版 1）と読み、研究履歴の期間の取引セッションが run のカレンダー（版 2）と同じことの確かめを換算の snapshot にも当てる**。決定 (22) (a)。第19.14節） | 今の執行の snapshot の照合（`_require_matching_calendar`。D03 §3.7）を換算の snapshot にも当てる。違うと休場と無記録の分の意味が 2 つの snapshot で食い違う |
| 5 | 集約規則の版 | `aggregation_rule_version` が同じ | 15 分足を 1 分足から作る規則（D03 §15.4）が同じでないと、第19.4節の「15 分の境目で 1 分足と 15 分足の終値が同じ」が成り立たない |
| 6 | 承認と読める区分 | 換算の snapshot が承認済みで、研究履歴の partition だけを読む（`open_readable` の許可集合。封印・隔離の partition は読まない） | 執行の snapshot と同じ関門。順 7 は 2024 年以降を読まない（D17 §6） |

**照合に入れないもの（能力検査で扱う）**: 換算の snapshot に第19.3節の経路が要る通貨ペアの系列（1 分足。決定 (18) (a)）があるか、経路を組めるかは、上の照合に入れない。これらは run の実行前のデータ能力検査（第19.8節の 1）で確かめ、不合格は `FAILED_CAPABILITY` として検査結果を run manifest に残す（第19.9節の 2 行目、受入テスト CT-12）。照合（組み立ての段）は「2 つの snapshot が同じ組・同じ版か」だけを決め、経路と系列の不足は「この run が実行できるか」の記録として残す。失敗の経路を 1 つに決めるためである（同じ入力が組み立ての段の拒否と能力検査の不合格の両方に当たらない）。

**照合しない項目**【提案】（仮置き C1-4 の一部）: 変換のコード版（`code_version`）・取得記録の SHA-256・列対応の宣言の版・取得の範囲。USDJPY の研究期間の snapshot は順 2 で受け入れたもので、7 通貨の snapshot（順 7 の A3b）は後の変換のコードで作られうる。これらの一致を求めると USDJPY を受け入れ直すことになり、研究ポリシー第 3 版の basis と別の USDJPY の snapshot ができる（D17-3a で人間が選ばなかった (b) と同じ帰結）。違いは run manifest の入力の群に両方の snapshot の識別子が残るので追える。

**照合の時点と失敗の扱い**【提案】: 照合は `app` が run の設定を組み立てる段で、run の識別子の保存先を作る前に行う（今のカレンダーの照合と同じ段。`app.composition`）。不合格なら **run を始めず、何も書かずに止める**（型付きの構造エラー。型の名前と CLI の終了コードは C2 が既存の設定の誤りの扱いにそろえて決める）。理由には、どの項目がどう食い違ったか（識別子・版・組の名前だけ。価格は出さない）を出す。

### 19.3 経路の解決（第8.5.1節の規則 1 の (b)(c) の実施）

**経路を探す集合**【導出】（規則 1 (b) の読み替え）: 執行の snapshot の系列の通貨ペアと、換算の snapshot の系列の通貨ペアの和集合。探す順は規則 1 のとおり固定する: (a) 恒等 → (b) 直接のペア（`<決済通貨><口座通貨>`、無ければその逆 `<口座通貨><決済通貨>` を逆数で）→ (c) 基軸通貨（`pivot_currency`、初版は USD）を経由する 2 本（各脚も直接 → 逆の順）→ (d) 換算不可。同じ入力に対して常に同じ経路を選ぶ。

順 7 の 8 通貨での結果（口座通貨は円。どれも上の規則から一意に決まる）:

| 通貨ペア | 決済通貨 | 経路 | 脚（系列の出どころ・逆数） |
|---|---|---|---|
| USDJPY・EURJPY・GBPJPY・AUDJPY | JPY | (a) 恒等（`legs=()`、率 1） | なし。換算の snapshot は書かない（第19.2節） |
| EURUSD・GBPUSD・AUDUSD | USD | (b) 直接 `USDJPY` | 1 本: 換算の snapshot の `USDJPY`、逆数でない |
| USDCHF | CHF | (c) 基軸通貨経由（`CHFJPY` も `JPYCHF` も集合に無いため） | 2 本: 執行の snapshot の `USDCHF` の逆数（CHF → USD。`inverted=True`）と、換算の snapshot の `USDJPY`（USD → JPY） |

- 合成した率は各脚の率の積（規則 3。逆数は丸めずにカーネルの精度で保持する）。合成の観測時刻は各脚の観測時刻の最も古いもの（規則 4）、ずれは脚の観測時刻の最大差（規則 5）。
- USDCHF の 1 本目の脚は執行系列と同じ通貨ペアだが、**脚は第19.4節の規則で別に引く**（受付の参照価格や執行足の値を流用しない）。脚の規則を 1 つにして、どの経路でも同じ方法で引けるようにするためである【提案】（仮置き C1-19）。
- **【2026-12-29 注記（D67 の PR 3）】** 脚の 1 分足を返す所（`ConversionQuotes.last_minute`）が返す物を、足そのものから、開始・終わりの時刻と終値だけに狭めた（`ObservedMinute`。[D67](D67_backtest_speed_stage2.md) 第3.3節）。系列は、同じ所の `series_of` から取る。経路の選び方も、合成の規則も変えない。

### 19.4 各脚の足と率（第8.5.1節の規則 2。**決定 (18) (a): 1 分足**）

**前提の事実**: 規則 2 は「各ホップは判断時点で利用可能な最新の確定足から取る。系列・足・項目の選び方は参照価格と同じ規則（`EXECUTION_SERIES_LAST_CLOSE`＝直前に完了した執行足＝15 分足の終値）」と書いている。MT5 経路の 15 分足は 1 分足から作られ、終値はその足の中で最後に記録のある 1 分足の終値、終値の観測時刻（`close_observed_at`）はその 1 分足の開始時刻である（D03 §15.4、D06 §18.9 の 5、D12-91 (a)）。一方、MT5 経路では、執行足の途中の再開の分（無記録の分の後の最初の記録のある分）にも判断時点ができ、そこで約定と費用の計上が起きる（第18.5節の D12-115）。そこでは「直前に完了した 15 分足」は 1 本前の足になるので、USDJPY に記録があっても、その足の最後の記録から最大で約 29 分前の率になり、規則 9（古さ 15 分）を超えて run が失敗しうる。規則 2 の字句はこの場面を想定していない（段階2 は換算が不要だった）。

**(18): 換算の脚に使う時間足**（判断のときの記録。**決定（2026-11-03）: (a) 1 分足（推奨）**。原文は第19.19節）

| 候補 | 内容 | 影響 |
|---|---|---|
| **(a) 1 分足【推奨】** | 脚は、その通貨ペアの 1 分足（bid）の系列のうち、**処理点の時刻までに終わった最後に記録のある分**から取る。率はその分の終値、観測時刻はその分の開始時刻 | 15 分の境目の処理点（受付・始値の約定・台帳の更新）では、15 分足の終値とその観測時刻と**同じ値**になる（15 分足は 1 分足から作るので、最後に記録のある分が同じ）。直前の 15 分足が全分無記録のときの D12-91 (a)（最後に記録のある分の終値と観測時刻）とも同じ値になる。違いが出るのは執行足の途中の判断時点だけで、そこでも古さが数分に収まる。as-of の読み取りが 1 分足の系列に及ぶ（換算の snapshot に 1 分足の系列が要る。有無は第19.8節の能力検査で確かめる） |
| (b) 執行系列と同じ時間足（15 分足） | 規則 2 の字句どおり、直前に完了した 15 分足の終値（観測時刻は `close_observed_at`） | 規則 2 を変えない。執行足の途中の再開の分で建玉を決済・評価するとき、USDJPY に記録があっても古さが 15 分を超えて run が `FAILED_DATA_ERROR` になりうる。その fold は「判定できない」（D09 §17.8.3 の換算系列の行） |
| (c) 15 分足を基本にし、執行足の途中の判断時点だけ 1 分足 | 処理点が 15 分の境目かどうかで引き方を分ける | (a) と同じ値になるが、規則が 2 本になる |

- 推奨の根拠: (a) は、15 分の境目では今の規則 2 と同じ値を返し、規則を 1 本のまま、D17-3b (a) の「古い率で数量や損益を測らない」を時間足の粒度のせいで破らない。(b) で増える失敗は USDJPY のデータの欠けではなく設計の粒度から来る。
- 整合: (a)(c) は規則 2 の「系列・足の選び方は参照価格と同じ」を「最後に記録のある分」と読み替える改訂（規則の向き「判断時点で利用可能な最新の確定した観測、将来の足を使わない」は変えない）。(b) は既決のまま。どれも D17-3a (a)・D17-3b (a) と矛盾しない。
- **決定 (a) による規則 2 の改訂**: 換算の各脚は、その通貨ペアの 1 分足（bid）の系列のうち、処理点の時刻までに終わった最後に記録のある分の終値を率とし、その分の開始時刻を観測時刻とする。執行の参照価格（第6.4節の手順3、`EXECUTION_SERIES_LAST_CLOSE`）の規則は変えない。15 分足との関係: 15 分の境目の処理点では、ここで選ぶ分は 15 分足の終値を決めた分と同じなので、率も観測時刻も 15 分足の終値・`close_observed_at` と一致する。違いは執行足の途中の処理点（再開の分。第18.5節）だけに出る。換算の snapshot に要る系列は 1 分足である（第19.2節）。

**脚の引き方の規則（決定 (a) の具体化）**【導出】:

- **公開遅延（遅延シナリオ）を当てない**。換算の率はエンジンが使う執行用のデータで、戦略向けの公開の遅延とは別の可用性に従う（第6.4節の「なぜ `MarketDataView` を使わないか」、上位 §4.7.12）。足の区間の終わりが処理点の時刻以下であることだけを条件にし、処理点の時刻を含む分（まだ終わっていない分）は使わない（将来の足を使わない。全体計画 §5.4.4）。
- **bid の終値を使う**【提案】（仮置き C1-5）。データは bid だけで、換算には売り・買いの向きが無い。ask（bid ＋ 固定の幅）や中値を使うと、費用のモデル（固定の幅。D12-27）が換算の率にも入る。
- 脚の記録は `ConversionLeg`（系列・足の `bar_key`・率・観測時刻・逆数かどうか）にそのまま入れる。型は変えない。
- **【2026-12-29 注記（D67 の PR 3）】** 研究の run では、換算の snapshot の 1 分足を足に直さず、開始の時刻と終値だけを持つ（[D67](D67_backtest_speed_stage2.md) 第3.3節）。上の規則と、`ConversionLeg` に書く値は、どれも変えない。`bar_key` は、通貨ペアの系列と開始の時刻から作る。値は、保存された列の文字列のまま計算した内容ダイジェストが manifest の記録と合ったときだけ、同じ行から取る（D03 第3.7.1節の注記）。終わりの時刻は開始の 1 分後とし、1 分でない足があるファイルは使えないとする。1 分足でない系列は、実験の準備で中身を照合するだけで、読まない。**執行の snapshot から引く脚（USDCHF の 1 本目）と、最終検証の run の脚は、今までどおり、足に直して照合した物から引く**。

### 19.5 古さとずれ（規則 5・6 と、新しい規則 9）

第8.5.1節の規則の表に次の 1 行を足す（v1.20 案）。

| # | 規則 |
|---|---|
| 9 | **古さ（処理点の時刻 − `ConversionPath.observed_at`）が `ConversionPolicy.max_observation_skew` を超えたら換算不可とし、規則 6 と同じく用途に応じて扱う**。受付（予約額の計算）なら `DATA_ERROR` で受付前拒否、費用の計上・決済の確定損益の計上・時価評価なら run の失敗（`FAILED_DATA_ERROR`。第10.4節）。恒等換算の古さは 0 で、この規則に当たらない。上限ちょうど（15 分）は許す（規則 6 の「超えたら」と同じ読み方）。**古さは休場の時間を除いて測る**: 観測時刻から処理点の時刻までのうち、取引カレンダー（run のカレンダー）のセッションの中の時間だけを数える（決定 (25) (a)「休場をまたぐときは常に閉場時刻から測る」。下の段落）。休場をまたがない処理点では処理点の時刻 − 観測時刻と同じ。休場の中の処理点（run の末尾）では直前の閉場の時刻まで、週明け・祝日明けの処理点では直前の閉場の時刻までと開場から処理点までの和になる。**v1.22 案**（決定 (31)）: さらに、取引の通貨ペアの 1 分足に記録の無い分も数えない（下の決定 (31) の段落）。**v1.23 案**（決定 (32)）: 上限は 30 分（執行足 2 本分）。上限ちょうど（30 分）は許し、31 分は換算不可（下の決定 (32) の段落） |

- **上限の置き場**【提案】（仮置き C1-6）: 新しい項目を足さず、既存の `max_observation_skew`（初版値 `PT15M`）を古さの上限にも使う。D17-3b (a) は「同じ上限（執行足 1 本分の 15 分）」と決めている。項目を足すと換算のポリシーの版参照が変わり、既存のすべての run の `ConfigDigest` が変わる（仮置き 8 の (i) に反する）。**v1.23 案**（決定 (32)）: 項目は足さず、円以外の決済通貨の実験設定の値を `PT30M` にする（仮置き C5-1・C5-2）。
- **検査の順**【提案】（仮置き C1-20）: (1) 経路を組めるか（規則 1）→ (2) 各脚の観測があるか（その時刻までに記録のある分が 1 つも無ければ換算不可）→ (3) ずれ（規則 6）→ (4) 古さ（規則 9）。最初に当たった理由を記録する（理由の詳細の形は C2。系列・観測時刻・古さかずれの長さだけを書き、価格を書かない）。
- **換算が要らない処理点では換算しない**【導出】: 時価評価で換算が要るのは、決済通貨が口座通貨と違う建玉が開いているときだけである。建玉が無ければ資産は残高と同じで、換算しない（したがって USDJPY に長い無記録があっても、建玉が無い間は run は止まらない）。
- **古さの記録**【提案】（仮置き C1-7）: 古さは新しい列にせず、**記録済みの 2 つの値から導ける形**にする。根拠記録（表15）の処理点の時刻 `at` と、同じ行の `conversion_paths` の各経路の `observed_at` の差が古さである。受付の審査記録（表6）と約定の費用（表9 の `costs`）の換算率も、`ConversionRate.evidence` で同じ根拠記録へ辿れる。`ConversionPath` に項目を足すと、恒等換算の経路の正規化エンコードが変わり、USDJPY の run の判断履歴のダイジェストが変わる（仮置き 8 の (i) に反する）。
- 事前に件数を数える方法（D17-3b (a) の「件数は受入れの記録で事前に数えられる」）: USDJPY の受入れの記録の無記録の区間（区間・分数。価格を含まない。D03 §15.6）のうち 15 分より長いものが、run の失敗になりうる時間帯の上限である。実際に失敗するのは、その時間帯に円以外の決済通貨の建玉が開いているか、受付が起きたときだけである。**v1.22 案**（決定 (31)）: 数える長さは、その区間のうち取引の通貨ペア（執行の snapshot）の検査報告で無記録でない分（記録のある分）だけにする。研究期間の EURUSD での数は第19.19節の追加の決定 6 の要点にある。**v1.23 案**（決定 (32)）: 数える長さの下限は上限の値（30 分）とする。最終検証の段 2 の件数（仮置き C1-15）の扱いは仮置き C5-5。

**休場をまたぐ処理点（決定 (20) (a) を決定 (25) (a) で一般化: 休場の時間を除いて測る）**

**前提の事実**: 処理点の多くはセッションの中にあるが、run の末尾はセッションの外にありうる。探索の実験の fold と連続口座の検証経路の区間の境目は、週末の閉場の中（土曜 12:00Z）に置かれる（D13 §2.1・§2.2）。その時点で建玉が残っていれば、末尾の時価評価（第10.1節の手順 7）と仮決済（第10.3節。`CLOSE_ALL` の区間の残高の受け渡し。第10.1節の 2026-10-22 改訂）に換算が要る。データに欠けが無くても、最後の USDJPY の観測は金曜の閉場の前なので、古さは 1 日以上になり、規則 9 の 15 分を必ず超える。執行の価格の側は、閉場の中では「区間の終わりの直前に完了した最後の執行足の終値」を使うと既に決めてある（第10.1節の `CLOSE_ALL` の改訂）が、換算の古さの測り方は D17-3b (a) の決定に書かれていない。上限 15 分そのものは人間の決定なので、本節では緩めない。

| 候補 | 内容 | 影響 |
|---|---|---|
| **(a) 休場の中の処理点では、古さを直前のセッションの終わり（閉場の時刻）から測る【推奨】** | 処理点がカレンダーのセッションの外にあるとき、規則 9 の「処理点の時刻」を「その処理点の直前のセッションの終わりの時刻」に読み替える。上限 15 分は変えない。セッションの中の処理点は今のまま | 執行の価格（閉場の直前の最後の執行足の終値）と同じ時点の考え方になる。閉場の直前 15 分に USDJPY の記録があれば換算でき、無ければ今の規則どおり run の失敗。週末をまたぐ区間の末尾が欠けの無いデータで必ず失敗する、ということが無くなる。記録の古さ（`at − observed_at`）は実際の差のまま残るので、読み替えたことは処理点がセッションの外にあることから分かる |
| (b) run の末尾の評価にだけ古さの上限を当てない（古さは記録する） | 末尾の時価評価と仮決済では規則 9 を当てない | run は止まらないが、閉場の直前に長い無記録があっても古い率で末尾の資産を測る。D17-3b (a) の「古い率で数量や損益を測らない」の例外が末尾に生まれる |
| (c) 上限をそのまま当てる | 休場の中の処理点でも、処理点の時刻から測る | 建玉を残して週末の境目に着く円以外の区間の run は必ず `FAILED_DATA_ERROR` になり、その fold・経路は「判定できない」。週をまたいで保有する戦略は円以外の通貨で評価できない |

- 推奨の根拠: (a) は、閉場の中では新しい観測が生まれないという事実を、執行の価格と同じ形で換算にも当てる。上限の値と「超えたら止める」規則は変えない。
- 整合: (a) は規則 9 の「処理点の時刻」の読み替えで、D17-3b (a) の上限（15 分）と扱い（拒否・失敗）は変えない。ただし決定の字句「足の古さにも 15 分の上限」の読み方を補うので、人間の確認が要る。(b) は D17-3b (a) の例外を作る。(c) は字句どおりだが、既存の区間の境目（D13 §2.1・§2.2）との組み合わせで円以外の区間の run が構造的に失敗する。
- **決定（2026-11-03）: (a) 閉場の時刻から測る（推奨）**。原文は第19.19節。上の表は判断のときの記録。規則 9 の「処理点の時刻」は、処理点がカレンダーのセッションの外にあるとき「その処理点の直前のセッションの終わりの時刻」と読む。上限 15 分と、超えたときの扱い（受付は受付前の拒否、費用・損益・時価評価は run の失敗）は変えない。末尾の時価評価・仮決済・`CLOSE_ALL` の区間の残高の受け渡し（第10.1節・第10.3節）と、最終検証の run の末尾（第19.14節）に同じく当たる。受入テストは CT-21。
- **決定 (25)（2026-11-03）: (a)「休場をまたぐときは常に閉場時刻から測る（推奨）」による一般化**（原文は第19.19節。設計適合レビューの P1 から）: 上の (20) (a) は run の末尾（セッションの外の処理点）だけを扱っていたが、週明けの最初の処理点（セッションの中）でも、最後の USDJPY の観測が金曜の閉場の前なので古さが約 48 時間になり、金曜から持ち越した円以外の建玉の窓開けの決済で費用の計上が run の失敗になっていた。(25) (a) により、規則 9 の古さは**休場の時間を除いて**測る（観測時刻から処理点までのうち、run の取引カレンダーのセッションの中の時間だけを数える）。週明け・祝日明け・run の末尾のどれにも同じ規則が当たり、(20) (a) の読み替えはこの規則に統合した（(20) の決定の記録は上に残す）。上限 15 分と、超えたときの扱いは変えない。記録の古さ（`at − observed_at`）は実際の差のまま残り、休場を除いた古さは記録した 2 つの時刻とカレンダーから導ける（仮置き C1-7 のまま）。受入テストは CT-21・CT-29。

**ずれも休場の時間を除いて測る（決定 (28) (a)。v1.21 案。2026-11-04）**

**前提の事実**: 換算の実装 C2（PR #137）は、規則 6 のずれを記録の `ConversionPath.skew`（2 本の脚の観測時刻の実際の差。規則 5）で判定していた（第8.5.1節の字句どおり）。一方、規則 9 の古さは決定 (25) (a) で休場の時間を除いて測る。2 本の脚の経路（USDCHF。第19.3節）では、週明け・祝日明けの直後に片方の脚だけが開場の後の分を持ち、もう片方の脚の最後の観測が閉場の直前のとき、実際の差が休場の長さ（週末なら約 48 時間）を含むので、古さが上限内でもずれが上限を超えて換算不可になる。PR #137 の要決定 (27) で人間は「今回は現状のまま、機構確認前に設計で決める」とし、機構確認（M1）の前に (28) を問うた。

| 候補（質問の選択肢） | 内容 | 影響 |
|---|---|---|
| **(a) ずれも休場を除いて測る【推奨】** | 2 本の脚の観測時刻の間のうち、run の取引カレンダーのセッションの中の時間だけを数える（規則 9 の古さと同じ測り方） | 週明け・祝日明けの直後に、休場の時間のせいでずれが超えることが無くなる。休場をまたがない 2 本の脚では今と同じ値 |
| (b) 壁時計のまま | 今の実装（PR #137）のまま、実際の差で判定する | 週明け・祝日明けの直後の 2 本の脚の経路は、古さが上限内でも換算不可（受付は拒否、建玉があれば run の失敗） |
| (c) ずれの上限を別の値にする | ずれだけ上限を変える | 上限の項目を足すと換算のポリシーの版参照が変わり、既存の run の識別子が変わる（仮置き C1-6 の理由）。休場の長さに合わせた値は執行足 1 本分の意味（Q9）を失う |

上の表は判断のときの記録で、候補の名前だけが質問の選択肢の原文である（内容と影響の列は設計役の要約）。

- **決定（2026-11-04）: (a) ずれも休場を除いて測る（推奨）**。原文は第19.19節。規則 6 のずれは、2 本の脚の観測時刻の古い方（`ConversionPath.observed_at`）から新しい方までのうち、run の取引カレンダーのセッションの中の時間だけを数えた長さとする。古さ（規則 9）と同じ数え方の関数を使う（実装は `session_skew` と `session_staleness` が 1 つの数え方を共有する）。上限 15 分（`max_observation_skew`）、超えたときの扱い（受付は受付前の拒否、費用・確定損益・時価評価は run の失敗）、検査の順（ずれ → 古さ。仮置き C1-20）は変えない。脚が 1 本以下の経路のずれは 0 のまま。
- **記録**【提案】（仮置き C3-1）: 記録のずれ `ConversionPath.skew`（規則 5）は実際の差のまま残し、休場を除いたずれは記録した各脚の観測時刻とカレンダーから導く（古さの仮置き C1-7 と同じ作り方）。型と正規化エンコードを変えないので、恒等換算の run の判断履歴と回帰確認用のダイジェスト（第19.15節）は変わらない。
- **理由の長さ**【提案】（仮置き C3-2）: ずれの超過の理由（`ConversionUnavailable.length` と理由の文）には、判定に使った休場を除いたずれを書く（古さの超過で休場を除いた古さを書くのと同じ）。
- **ずれと古さの関係**【導出】: 新しい方の脚の観測時刻は処理点より前なので、休場を除いたずれは、同じ処理点の休場を除いた古さを超えない。したがって (a) の下では、ずれの超過は古さの超過が同時に起きる処理点でだけ起き、検査の順（ずれが先）で理由がずれになる。
- **結果が変わる場面**【導出】: 15 分の境目の処理点で片方の脚が開場の後の分を持たないとき、休場を除いた古さは閉場の前の 1 分と開場からの 15 分で 16 分になり、上限を超える。そこでは結果（拒否・失敗）は変わらず、理由がずれの超過から古さの超過に変わるだけである。結果が「換算できる」に変わるのは、開場から 15 分未満の処理点（MT5 経路の執行足の途中の再開の分。第18.5節）である。受入テストは CT-30。


**取引の通貨ペアにも記録の無い時間は古さに数えない（決定 (31)。v1.22 案。2026-11-04）**

**前提の事実**（研究期間の承認済みの snapshot の受入れの検査報告の無記録の区間（時刻と分数だけ。価格を含まない）から数えた。数え方と件数の要点は第19.19節の追加の決定 6）:

- 機構確認 M1（EURUSD、PR #140）の 4 本の run は、どれも開いた建玉の時価評価で古さが 15 分を超えて `FAILED_DATA_ERROR` になった（16〜21 分）。止まった 3 か所（2017-03-12・2017-03-17・2017-07-06）の USDJPY の無記録の区間は、前の 2 か所では全体が、2017-07-06 では 16 分のうち 15 分が、EURUSD も無記録だった。
- MT5 経路では、取引の通貨ペアに記録の無い足でも 15 分足の区切りに処理点があり（第18節）、建玉があれば時価評価に換算が要る。執行の価格（参照価格）には古さの上限が無い（第17節の #13。直前に完了した執行足の終値）ので、両方に記録の無い時間に止まる原因は換算の古さの上限だけだった。
- USDJPY の 15 分以上の無記録の区間（休場を除く）は標準の組 61・候補の組 71 で、そのうち EURUSD もその区間の全体で無記録だったものが 33・44。6〜24 時間の 4 区間（年末年始）はすべて EURUSD も無記録だった。

| 候補 | 内容 | 影響 |
|---|---|---|
| **(a) 取引の通貨ペアにも記録が無い時間は古さに数えない【推奨】** | 規則 9 の古さを、休場の時間に加えて、取引の通貨ペアに記録の無い分も除いて測る | 決定 (25) (a) の測り方を広げる。上限 15 分と止め方は変えない。M1 の 4 本（3 か所）は止まらなくなる |
| (b) 時価評価だけは直前の率で続け、件数を記録票に足す | 時価評価では規則 9 を当てず、古い換算の件数と最大の古さを記録する | D17-3b (a) の「時価評価では run を失敗」を変える。費用・確定損益での停止は残る |
| (c) 上限の値を分布から決め直す | 例: 90 分 | D17-3b (a) の値と根拠（執行足 1 本分。Q9）を変え、換算のポリシーの版が変わる。年末年始の 4 区間では止まる |

上の表は判断のときの記録である。(a) の名前は回答の原文（第19.19節）、(b)・(c) は質問の前に設計役が司令塔へ渡した報告の案 2・案 3 の要旨で、質問の選択肢の原文は保存先に無い。内容と影響の列は設計役の要約である。

- **決定（2026-11-04）: (a) 取引の通貨ペアにも記録が無い時間は古さに数えない（推奨）**。原文は第19.19節。
- **測り方**【提案】（仮置き C4-1・C4-2）: 古さは、観測時刻 `ConversionPath.observed_at` から処理点の時刻 `at` までの 1 分ごとの区間 `[m, m + 1 分)` のうち、(i) run の取引カレンダーのセッションの中にあり、かつ (ii) 取引の通貨ペアの 1 分足（執行の snapshot の `<通貨ペア>/1m/bid`）にその分の記録があるものの数（分）とする。数える分はどれも処理点より前に終わっている（`m + 1 分 ≤ at`）ので、将来の足を見ない。取引の通貨ペアは、換算を要する建玉・注文・約定の通貨ペアで、今の run（執行系列が 1 つ）では執行系列の通貨ペアである（仮置き C4-1）。記録の有無は D03 §15.2 の 1 分ごとの区分の「記録あり」で、取得不足の分は能力検査が run を止めるので、ここには現れない。
- **変えないこと**【導出】: 上限 15 分（`max_observation_skew`。仮置き C1-6）、上限ちょうどを許すこと、超えたときの扱い（受付は `DATA_ERROR` の受付前拒否、費用の計上・決済の確定損益・時価評価は run の失敗）、検査の順（仮置き C1-20）、休場の中の処理点を閉場の時刻から測ること（決定 (20) (a)・(25) (a)。休場の分は (i) で除かれる）、恒等換算の古さが 0 であること、記録の古さ（`at − observed_at`）が実際の差のまま残ること。
- **結果が変わる向き**【導出】: (ii) は数える分を減らすだけなので、新しい古さは決定 (25) (a) の古さを超えない。結果は「換算不可（拒否・失敗）」から「換算できる」の向きにだけ変わり、逆は起きない。取引の通貨ペアがセッションの毎分に記録を持つ区間、恒等換算の run（USDJPY と円のペア）では今と同じ値になる。
- **意味**: 取引の通貨ペアにも記録の無い時間は、その通貨ペアの価格（参照価格）も同じだけ古いままである。換算の率だけに新しさを求めないことで、建玉の価格と換算の率を同じ時点の考え方で扱う（決定 (25) (a) が休場について行ったことを、記録の無い時間に広げる）。取引の通貨ペアに記録があるのに USDJPY に記録が無い分は今と同じく数えるので、「古い率で数量や損益を測らない」（D17-3b (a)）は、取引の通貨ペアの価格が動いている時間について保たれる。
- **再現性**【導出】: 新しい古さは、記録した 2 つの時刻（`at`・`observed_at`）、run のカレンダー、執行の snapshot の 1 分足の記録の有無だけで決まる。どれも run の入力として固定されているので、同じ入力なら同じ結果になる。
- **記録**【提案】（仮置き C4-3・C4-4・C4-8）: 新しい列を足さない。換算のポリシーの版も上げない（仮置き C4-8）。新しい古さは上の 4 つから導ける（仮置き C1-7 の作り方のまま）。記録票（実験の記録票。D09 §10）にも件数の欄を足さない（推奨。仮置き C4-4）。
- **理由の長さ**【提案】（仮置き C4-5）: 古さの超過の理由（`ConversionUnavailable.length` と理由の文）には、判定に使った新しい古さを書く（仮置き C3-2 と同じ考え方）。
- **ずれへの当て方**【提案】（仮置き C4-6。人間が merge で決める）: 2 本の脚のずれ（規則 6。決定 (28) (a)）にも同じ (ii) を当て、2 本の脚の観測時刻の間のうち、セッションの中でかつ取引の通貨ペアに記録のある分だけを数える（推奨）。当てないと、取引の通貨ペア（USDCHF。それ自身が 1 本目の脚）に記録が無く USDJPY だけが動く時間に、古さは上限内なのにずれが上限を超えて換算不可になり、決定 (31) の趣旨と食い違う。当てれば「ずれは同じ処理点の古さを超えない」（決定 (28) の段落の導出）が保たれる。当てない場合は、ずれは今の（休場だけを除く）測り方のままで、CT-33 を除く。
- **残る止まりうる時間帯の目安**【導出、仮定付き】: 研究期間の EURUSD で、USDJPY が無記録で EURUSD に記録のある分が 15 分以上ある区間は、標準の組・候補の組とも 3 区間（どれも日曜の週明け。2020-10-25・2021-07-18・2021-09-26）と、上限ちょうどになる 1 区間（2020-10-25）である。区間ごとに数えた目安で、実際に止まるのはその時間に建玉が開いているか受付が起きたときだけである。
- 受入テストは CT-31〜CT-33。実装は C4（D17 §2.3）。

**上限を 30 分に延ばす（決定 (32)。v1.23 案。2026-11-05）**

**前提の事実**（価格・成績を読まずに、M1 の記録と受入れの検査報告の無記録の区間の時刻と分数だけから数えた。原文と根拠の要点は第19.19節の追加の決定 7）:

- 機構確認 M1 の 2 回目（PR #143。main に merge 済み）で、検証戦略 B の 2 本は全区間を完走し、検証戦略 A の 2 本は 2020-10-25（日曜の週の始まり）の開いた建玉の時価評価で、新しい測り方（決定 (31) (a)）でも古さが上限 15 分を超えて規則どおり `FAILED_DATA_ERROR` で止まった。
- 新しい測り方で 15 分を超える区間は、研究期間に標準の組・候補の組とも 3 つだけで、すべて日曜の週の始まりにある（2020-10-25 は標準の組 18 分・候補の組 18 分、2021-07-18 は両組 16 分、2021-09-26 は両組 16 分。区間ごとに数えた長さ）。M1 の記録の数え方（処理点まで数える）では最大 19 分。
- 上限が 15 分のままでは、週末をまたいで建玉を持つ戦略がこの 3 か所で止まる。

- **決定（2026-11-05）: 上限を 30 分に延ばす（推奨）**。原文は第19.19節（追加の決定 7）。質問の他の選択肢の原文は保存先から渡されていない。人間に示した案の説明は「決定『古さにも上限』の値だけ変える（根拠『執行足 1 本分』→『2 本分』）。止め方・測り方はそのまま」である。
- **変えること**: D17-3b (a)（D17 の質問 (3b) の回答「古さにも上限（推奨）」= 足の古さにも 15 分の上限）の**上限の値**を 15 分から 30 分にする。根拠は「それより大きいずれを許すことが執行足 1 本分の値動きを見落とすことと同じ」（Q9 の理由を D17-3b (a) が古さに当てたもの）から、「**執行足（15 分）2 本分**」に改める。D17-3b (a) の決定の記録（D17 §0.5.1 の原文）は書き換えず、値の変更は本段落と第19.19節の追加の決定 7 に記録する。
- **変えないこと**【導出】: 上限を置くこと（D17-3b (a)）、超えたときの扱い（受付は `DATA_ERROR` の受付前拒否、費用の計上・決済の確定損益・時価評価は run の失敗）、上限ちょうどを許すこと（30 分は換算でき、31 分は換算不可）、古さとずれの測り方（休場の時間と、取引の通貨ペアに記録の無い分を除く。決定 (25) (a)・(28) (a)・(31) (a)、仮置き C4-6）、検査の順（仮置き C1-20）、記録（新しい列を足さない。仮置き C1-7・C4-3）、恒等換算の古さが 0 であること。上の決定 (20)・(25)・(28)・(31) の段落の「上限 15 分は変えない」は、それぞれの決定のときの値の記録として残す。
- **上限の置き場**【提案】（仮置き C5-1）: 項目を足さず、既存の `max_observation_skew` の値を変える（仮置き C1-6 のまま）。したがって**ずれ（規則 6）の上限も同じ 30 分になる**。第8.5.1節の規則 6 の「初版値は執行足1本分（15分）」（Q9 決定）は初版値の記録として残す。理由: 休場と取引の通貨ペアに記録の無い分を除いたずれは、同じ処理点の古さを超えない（決定 (28) の段落の導出。仮置き C4-6 の下で保たれる）ので、同じ上限ならずれの判定が古さの判定より厳しくなることは無い。ずれだけ 15 分に残すと、USDCHF の run（2 本の脚）では、日曜の週の始まりに USDJPY だけが 16〜30 分無記録のとき、古さは上限内なのにずれの超過で止まり、決定 (32) の趣旨（週末をまたいで建玉を持つ戦略をそこで止めない）と食い違う。**不利益**: 2 本の脚の観測時刻の離れを 30 分まで許す（Q9 の「執行足 1 本分の値動きを見落とさない」の幅が 2 本分になる）。ずれの上限を 15 分に残すなら、項目を分ける別の要決定になる（項目の足し方によっては既存の run の `ConfigDigest` を変えずに済むが、それ自体が設計判断なので本 PR では行わない）。
- **値を書く場所**【提案】（仮置き C5-2）: 上限の値は実験設定の `conversion_policy.max_observation_skew` に書く（コードに既定値は無い）。円以外の決済通貨の実験設定（M1 の EURUSD の 4 本: 検証戦略 A・B × 標準・候補の組）は、**版 2 のファイル**（`configs/experiments/<名前>_v2.yaml`、`version: 2`）を足して `PT30M` とし、版 1 のファイルは変えない。同じ名前・同じ版の記録票に違う内容を書くと保存時の検査 P3 で拒否される（D07 §19.3）ことと、版 1 のファイルは M1 の 1 回目・2 回目の記録票の事前登録の照合と再現が読むことによる（研究仮説 H2 の版 2 と同じ作り方）。M1 の 3 回目は版 2 で走らせる。
- **円の実験設定**【提案】（仮置き C5-3）: 円の決済通貨の実験設定（USDJPY の既存の設定と、テストの恒等換算の固定値）は `PT15M` のまま変えない。恒等換算の古さとずれは 0 で、上限の値は結果に効かない。値を変えると `ConfigDigest` と run の識別子が変わり、承認済みの記録の再現と回帰確認用のダイジェスト（第19.15節）の照合の前提が変わる。研究ポリシー第 4 版の 8 通貨の実験設定（V1・V2）で円のペアにどちらの値を書くかは V1 で決める。
- **換算のポリシーの版**【導出＋提案】（仮置き C5-4）: 換算のポリシーの版参照の名前と版の番号はコードで固定（`conversion_v1`・1）で、ダイジェストは実験設定に書いた宣言から作る（`odyssey_fx.app.config.experiment.policy_ref_of`）。値を変えた版 2 の設定では版参照のダイジェストだけが変わり、`ConfigDigest`・run の識別子・記録票の識別子（`experiment_id`）が版 1 と違う値になる。版の番号は上げない（本書に版を上げる規定は無く、仮置き C4-8 と同じ扱い。ダイジェストが内容を区別する）。
- **既存の記録票との照合**【導出】: M1 の 1 回目・2 回目の記録票（`runs/experiments/<名前>/v1/`）は版 1 のまま残り、版 1 の設定で照合と再現ができる。版 2 は別の保存先（`runs/experiments/<名前>/v2/`）に新しい記録票を書くので、検査 P3 に当たらない。M1 の 3 回目の記録は 2 回目と記録票の識別子と run の識別子が違う（比べるのは結末と再現の一致）。
- **最終検証の段 2 の件数**【提案】（仮置き C5-5）: 最終検証の段 2 の画面と控えに出す「換算用の読み取りの対象の 15 分より長い無記録の区間の数」（仮置き C1-15。控えの項目名 `conversion_unrecorded_over_15m`）は本 PR では変えない。止める条件ではなく表示だけで、項目名と控えの形を変えると最終検証の記録の形が変わるため。上限に合わせて 30 分にするかは、円以外の候補の最終検証を使う前に決める。
- **結果が変わる向き**【導出】: 上限を上げるだけなので、結果は「換算不可（拒否・失敗）」から「換算できる」の向きにだけ変わり、逆は起きない。研究期間の EURUSD で新しい測り方で 15 分を超えた 3 区間（最大 19 分）は 30 分以下なので、そこでは止まらなくなる見込みである（区間ごとに数えた目安。仮定付き。M1 の 3 回目で確かめる）。
- 受入テストは CT-34。上限の値に依る既存の受入テスト（CT-8・CT-21・CT-29〜CT-33 など）は、上限 30 分の換算のポリシーで書き直した（第19.16節）。

### 19.6 4 か所の換算の定義式

**記号**: `Q` は数量（建玉の基軸通貨の単位数）、価格 `P`・損切り `S`・許容する不利約定の幅 `Δ`・滑り `s_entry`・`s_close`・スプレッドの幅 `w` は**価格の単位**（決済通貨 ÷ 基軸通貨 1 単位）、`c` は 1 単位の手数料（**口座通貨＝円**。D17-11 (a)）、`d` は向き（買い +1、売り −1）、`X_t` は処理点の時刻 `t` の換算の経路の率（決済通貨 → 円。恒等なら 1）。金額は丸めずにカーネルの精度で計算する（D02 §4.5 の `Money` は丸めない。規則 3 の「丸めは最終的な `Money` への換算時に 1 回だけ」は、今の `Money` の規則（丸めない）のまま途中で丸めの段を足さない意味に読む。仮置き C1-18）。

| # | 場所（処理点） | 式（すべて円） | 記録 |
|---|---|---|---|
| (1) | **受付（数量の決め方）**。`ADMISSION`。手順5 で損切りを丸めた後、`R(Q)` を計算する前に `X_a` を取る | 1 単位の予約額 `r = (d × (P_limit − S) + s_close) × X_a + 2 × c`、`R(Q) = r × Q`。数量は `Q = round_down(admission_budget ÷ r, quantity_step)`、`Q < min_quantity` なら拒否（`RISK`）。予約額 `R(Q)` は決済まで変えない（第8.1節） | 審査記録（表6）の `conversion` に `X_a`（`rate_of`。根拠記録への参照付き）。受付の根拠記録（表15、種別 `ADMISSION`）の `conversion_paths` に経路 |
| (2) | **費用の計上**。各約定の確定単位（入場・決済。`EXECUTION_OPEN`・`EXECUTION_BAR_COMPLETE` ほか約定の処理点） | 手数料 `c × Q`（円のまま。換算しない）。滑り `s × Q × X_f`、スプレッド `w × Q × X_f`（どちらも価格に反映済みの参考値で balance から引かない。第7.6節） | `CostEntry` の `native`（手数料は円、滑り・スプレッドは決済通貨）と `account`（円）。`conversion` は、手数料には恒等の率（円 → 円、率 1）、滑り・スプレッドには `X_f`（仮置き C1-9）。約定の根拠記録（種別 `FILL`）の `conversion_paths` に経路 |
| (3) | **時価評価**。台帳の snapshot を残す処理点（`LEDGER_UPDATE`・`EXECUTION_OPEN` の後）と run の末尾 | 1 建玉の含み損益 `d × (P_exit − P_entry) × Q × X_m`（`P_exit` は第8.1節の決済側の価格）。`equity = balance + Σ 含み損益`。末尾の 3 集計の `equity_with_mtm` と `hypothetical_closed`（とその明細）は run の末尾の `X_end` を使う。仮決済の損益は、価格の差（滑りを当てた後の決済の価格と入場の価格の差）に `X_end` を掛け、手数料は円のまま引く。明細の滑りの金額（参考値）も `× X_end` | 根拠記録（表15）に種別 `MARK_TO_MARKET` の行を 1 件（`ledger_snapshot_at` に台帳の snapshot の処理点、`conversion_paths` に使った経路、`market_refs` に脚の観測）。**恒等換算だけの処理点では行を作らない**（仮置き C1-10） |
| (4) | **決済の確定損益**。決済約定の確定単位の中 | `realized = d × (P_close − P_entry) × Q × X_c − c × Q`（`X_c` は同じ確定単位の費用の計上と同じ率）。`balance` に足す | `Position.realized`（円）。率は同じ約定の根拠記録（種別 `FILL`）の経路で辿れる（行を足さない） |

- **休場をまたぐ処理点**（決定 (25) (a)。(20) (a) を統合）: (2)〜(4) の換算の古さは休場の時間を除いて測る（第19.5節の規則 9）。run の末尾がセッションの外にあれば (3) の `X_end` の古さは閉場の時刻まで、週明けの最初の処理点（金曜から持ち越した建玉の窓開けの決済など。第18.4節の順 1）の費用・確定損益の換算の古さは、閉場の前の最後の観測から閉場までと、開場から処理点までの和になる。執行の価格を閉場の直前の最後の執行足の終値で取るのと同じ時点の考え方である。**v1.22 案**（決定 (31)）: どの処理点でも、取引の通貨ペアに記録の無い分も古さに数えない（第19.5節）。
- **入場約定の実リスクの記録**（`RiskMeasurement`。第8.1節）【導出】: 価格の差に由来する項に、その入場約定の費用と同じ率 `X_e` を掛ける（手数料の項には掛けない）。同じ確定単位の中の値なので、新しい適用時点ではない。
- **最大ドローダウン**: 台帳の snapshot（表14）の円建ての `equity` から作り、評価の側で換算しない（D17-4 (a)、D07 §5.4・§7.1）。
- **`X = 1` のとき**（恒等換算）、(1)〜(4) は今の式と項ごとに一致する【導出】。これが受入テスト CT-1・CT-2 の根拠である。
- **口座の予算の式は変えない**: `trial_budget = B × 0.02`、`account_remaining = max(0, B × 0.20 − U)`（第6.4節の手順2）。どれも円で、換算は 1 単位の予約額 `r` の中にだけ入る（D17-9 (a)）。
- **受付で換算できないとき**【提案】（仮置き C1-8）: 受付前拒否（`DATA_ERROR`）とし、審査記録は手順5 まで到達した記録として残す（`reached_step=5`、`conversion` 以降の項目は `None`。第6.4節の手順8 の規則のまま）。どの段で落ちたかが審査記録から読める。

### 19.7 記録の項目（まとめ）

| 置き場 | 入れるもの | 恒等換算（USDJPY・円のペア）の run で変わるか |
|---|---|---|
| 審査記録（表6）の `conversion` | 率・観測時刻・根拠記録への参照（既存の型） | 変わらない |
| 根拠記録（表15）の `conversion_paths` | 経路（脚ごとの系列・足・率・観測時刻・逆数、合成の率・観測時刻・ずれ）（既存の型） | 変わらない（今も恒等の経路を 1 件入れている） |
| 根拠記録（表15）の `market_refs` | 脚ごとの観測の参照（`MarketObservationRef`: snapshot・系列・足の区間・項目 `close`）（既存の型） | 変わらない（恒等換算には脚が無い） |
| 根拠記録（表15）の種別 `MARK_TO_MARKET`（新しい値） | 時価評価の経路（第19.6節の (3)） | 変わらない（恒等換算だけの処理点では行を作らない） |
| 約定（表9）の `costs` と区分別の金額列 | 原通貨額・円の計上額・換算率（既存の型と列） | 変わらない |
| run manifest の入力の群 | 換算の snapshot の識別子（`None` なら書かない） | 変わらない |
| run manifest の能力検査の群 | 換算の検査の結果（第19.8節。`None` なら書かない）（仮置き C1-11） | 変わらない |
| 古さ | 記録しない（`at` と `observed_at` から導く。仮置き C1-7。**v1.22 案**: 判定に使う古さは、これに run のカレンダーと執行の snapshot の 1 分足の記録の有無を加えて導く。仮置き C4-3） | ― |

**根拠記録の種別に値を足す理由**【導出】: 第8.5.1節の規則 8 は「その処理点で使ったすべての `ConversionPath` を根拠記録に永続化する」と決めている。時価評価は換算を使う処理点なので規則 8 が当たるが、今の種別（`ORDER_REQUEST`・`ADMISSION`・`FILL`・`PROTECTION_UPDATE`）のどれにも当たらない。台帳の snapshot（表14）に列を足すと、恒等換算の run の判断履歴の形が変わる。値の名前は仮置き C1-10。

### 19.8 実行前のデータ能力検査（第10.5節に足す手順 2d）

第10.5節の手順に次を足す（v1.20 案）。結果は `DataCapabilityReport` の換算の項目（仮置き C1-11。`None` のときは書かない）に全体のまま残す（手順 6）。

1. **決済通貨が口座通貨と違うとき**: 第19.3節の経路が、執行の snapshot と換算の snapshot の系列の集合から組めること。組めなければ `FAILED_CAPABILITY`。今ある検査「段階2 は口座通貨で決済する銘柄だけ」（決済通貨が違えば一律に実行不可）は、この検査に置き換える。
2. **換算に使う系列**（経路の各脚の 1 分足の系列。USDCHF の 1 本目の脚のように執行の snapshot の系列も含む）: run 区間と重なる取得不足（D03 §15.6 の `ACQUISITION_SHORTFALL`）があれば実行不可（第18.9節の 2 を執行に使う系列と同じく当てる）【導出】。取得不足の分では無記録と区別できず、規則 9 の古さを正しく測れないためである。無記録の分・無記録の足では実行不可にしない（D12-75・D12-76。古さは run の中で規則 9 が測る）。
3. **時刻の規則の表の承認**（第18.9節の 3。手順 2c）: 換算の snapshot の manifest の表の SHA-256 にも当てる（第19.2節の照合 3 で執行の snapshot と同じ表なので、結果は同じになる）。
4. **手数料の通貨**: 今の検査「手数料の通貨が口座通貨と違えば実行不可」は変えない（D17-11 (a)。手数料は円建て）。

### 19.9 run の状態×出来事表（第10.6節）に足す行

| 出来事 ＼ 状態 | 実行前（能力検査） | 実行中 | `COMPLETED` | `FAILED_DATA_ERROR` / `FAILED_CAPABILITY` |
|---|---|---|---|---|
| 換算の snapshot が同じ組でない、要るのに無い、要らないのにある（第19.2節） | **拒否**: run を始めず、何も書かずに止める（組み立ての段。run の保存先を作らない） | 到達しない | 到達しない | 到達しない |
| 決済通貨が口座通貨と違い、経路が組めない／換算に使う系列に run 区間と重なる取得不足がある（第19.8節） | **遷移**: `FAILED_CAPABILITY`。検査結果を全体のまま残す | 到達しない（実行前に止まる） | 到達しない | 到達しない |
| 受付で換算不可（観測が無い・ずれ・古さの超過） | 到達しない | **変化なし**: その試行を `DATA_ERROR` で受付前拒否し、run を続ける（第19.6節の (1)） | 到達しない | 到達しない |
| 費用の計上・決済の確定損益・時価評価で換算不可（古さは休場の時間を除いて測った上で超えたとき。決定 (25) (a)。**v1.22 案**: 取引の通貨ペアに記録の無い分も除く。決定 (31)） | 到達しない | **遷移**: `FAILED_DATA_ERROR`（第10.4節の実行失敗の扱い。未約定注文を `DATA_ERROR` で取り消し、建玉を架空の価格で閉じない） | 到達しない | 到達しない |
| 時価評価の処理点で、円以外の決済通貨の建玉が開いていない | 到達しない | **変化なし**: 換算しない（第19.5節） | 到達しない | 到達しない |

### 19.10 値の伝播表（第9.5節）に足す行

| 値 | 生成元 | 渡り方 | 記録先 | 主キー |
|---|---|---|---|---|
| 換算の snapshot の参照 | 実験設定（`conversion_snapshot`／`conversion_snapshots` の組ごと）→ `RunConfig.conversion_snapshot_ref`（第19.2節） | 照合（第19.2節）→ as-of の読み取り（脚の 1 分足）→ `MarketObservationRef.snapshot_ref` | run manifest の入力の群（`None` なら書かない）、`ConfigDigest` の材料（`None` なら入れない）、表15 の `market_refs` | run manifest は run に 1 件 |
| 脚 `ConversionLeg` と経路 `ConversionPath` | `portfolio.conversion` の経路の解決（第19.3節・第19.4節）。処理点ごとに作る | 合成の率を `rate_of` で `ConversionRate` にまとめる（規則 7） | 表15 の `conversion_paths`（種別 `ADMISSION`・`FILL`・`MARK_TO_MARKET`） | 表15 `evidence_id` |
| 換算率 `ConversionRate` | 上の経路から（規則 7） | `RiskAssessment.conversion`（受付）、`CostEntry.conversion`（約定）。`evidence` で根拠記録へ | 表6 の `conversion_*`、表9 の `costs`（正規化エンコード） | 表6 `assessment_id`、表9 `fill_id` |
| 円建ての金額（予約額・費用・確定損益・資産） | 第19.6節の (1)〜(4) | 予約 → 建玉の割当（第8.1節）、`balance`・`equity` → 台帳の snapshot → D07 の指標・最大ドローダウン | 表10・表11・表9 の区分別の列・表14 | 各表の主キー |

### 19.11 費用の値を pip の数で写す規則（D17-11 (a)）

**規則**【導出】: 通貨ペア `p` の価格の単位の費用の値 `v_p = (v_USDJPY ÷ pip_USDJPY) × pip_p`。`pip` は銘柄の設定の `pip_size`（D02 §5.2、`configs/symbols/`）。USDJPY の値は研究ポリシー第 3 版の比較の前提の値（`research_policy_v3.yaml`）で、pip の数にするとスプレッド 2 pip、入場・決済の滑り各 1 pip、許容する不利約定の幅 5 pip。1 単位の手数料 `c = 0.001` 円は**写さない**（円建てのまま 8 通貨で同じ）。

**検査**【提案】（仮置き C1-21）: `v_p` が通貨ペア `p` の価格の刻み（`price_tick`）の整数倍でなければ止めて報告する（値を丸めない）。

今の銘柄の設定（各版 1）での値（価格を読まない計算。数量の仕様の確かめ（第19.12節）で `pip_size` が改められたら計算し直す）:

| 通貨ペア | `pip_size` | `price_tick` | スプレッド（2 pip） | 滑り（各 1 pip） | 許容する不利約定の幅（5 pip） | 刻みの整数倍か |
|---|---|---|---|---|---|---|
| USDJPY・EURJPY・GBPJPY・AUDJPY | 0.01 | 0.001 | 0.02 | 0.01 | 0.05 | はい |
| EURUSD・GBPUSD・AUDUSD・USDCHF | 0.0001 | 0.00001 | 0.0002 | 0.0001 | 0.0005 | はい |

- この値を置く場所は、機構確認の実験設定（M1。`cost_model` と `execution_policy.adverse_fill_limits`）と研究ポリシー第 4 版の比較の前提（V1）である。比較の前提を通貨ごとの値を持つ形にする設計は V1 が決める（D17-11 の決定の行。本節の対象外）。
- 円以外の決済通貨のペアでは、滑りとスプレッドの円の額は `X` で変わる（第19.6節の (2)）。pip の数は同じでも、円の費用は通貨ペアと時点で違う（D17-11 (a) の影響の欄「実際の費用の差は表さない」のとおり）。

### 19.12 数量の仕様の確かめ（D17-13 (b)）と換算の関係

- **換算が使う銘柄の設定の項目**: 数量の刻み（`quantity_step`）と最小数量（`min_quantity`）は第19.6節の (1) の数量の切り下げと拒否に、価格の刻み（`price_tick`）は損切りの丸めと第19.11節の検査に、pip の大きさ（`pip_size`）は第19.11節の写しに使う。
- **確かめの手順**【既決】（D17-13 (b)。記録の正本は受入れの文書 A1。本節は手順の要点だけを書く）:
  1. 作業役が OANDA の公開の銘柄仕様のページを閲覧し、7 通貨の pip の大きさ・数量の刻み・最小数量を読む（公開情報の読み取りだけ。ログイン・登録・同意・入力・問い合わせを求められたら操作せずに止めて報告する。D17 §2.9）。
  2. 項目ごとに `configs/symbols/` との一致・不一致（項目名だけ）と、閲覧したページの URL と日付を A1 に記録する。
  3. 人間が記録を確認する。
  4. 不一致なら、銘柄の設定の新しい版を受入れの実装 A2 で足し、人間が承認する。
  5. 機構確認（M1）は確認済みの版の銘柄の設定で走らせる。
- **C2 は確かめを待たない**【導出】: C2 の受入テストは人工の銘柄の設定を使い、実データの銘柄の設定を読まない。
- 本 PR では公開ページを閲覧していない（閲覧は A1 の作業）。

### 19.13 採用審査の行 5 の版 2（D17-14 (a)）

設計の本文は D16 v0.4 案の第7.2節・第10.3節・第13節に置く。要点:

- 版 2 の行 5 の規則【提案】: 決済通貨が口座通貨と同じなら `FITS`（版 1 と同じ）。違っても、決済通貨が「換算の能力が実装された決済通貨の一覧」にあれば `FITS`、無ければ `NEEDS_CAPABILITY`（`CURRENCY_CONVERSION`）。一覧は審査の規則のファイルに固定し、版 2 では `[CHF, USD]`（順 7 の 8 通貨の、円以外の決済通貨。経路は第19.3節で受入テストが確かめる）（仮置き C1-13）。
- 他の行と値は版 1 と同じ。版 2 は C2 で、審査の規則のファイル `adoption_review_v2.yaml` と登録簿の 1 行（同じコミット。`effective_after` は登録の時点の試行台帳の末尾の行のダイジェスト）で足す。D16 の R1-10 (a) により、版 2 は登録より後に開始した実行にだけ当たる。
- 最終検証の run での換算も順 7 で実装される（決定 (19) (c)。第19.14節）。版 2 の行 5 は、研究の run と最終検証の run のどちらでも換算できる決済通貨を「合う」とする。

### 19.14 最終検証の run での換算（決定 (19) (c)「順 7 に含める」と、決定 (21) (b)「読むが消費しない」）

**前提の事実**: 最終検証（封印の partition を消費して 1 回だけ読む検証。D09 §9.10）の run は、研究期間の snapshot（記録票の snapshot、組ごと）に加えて封印の snapshot と partition の並び（`sealed_reads`。第3節の v1.18 案、D09 §9.10.14）を読む。読ませるのは関所（`evaluation.application.holdout_gate`）の最終評価の許可だけで、許可は**消費の対象**（D09 §9.10.3）を 1 回だけ読む許可である。消費の対象の銘柄・時間足・組の範囲は D09 の要決定 R2-2 (a)「最終検証の run が読む銘柄の、窓の期間の、すべての時間足・両組・すべての承認済みの OANDA MT5 の経路の snapshot の partition」で決まっている。最終検証では、実行の可否を決める能力検査を消費の前に run の外で manifest と検査報告だけで行う（第10.5節の v1.19 の段落）。

**判断のときの記録（(19)）**: 起草時の候補は (a) 最終検証の換算は後続に送り、それまでは消費の前に止める【推奨】、(b) 採用審査の版 2 でも円以外を通さない、(c) 順 7 に含める、の 3 つで、**人間の決定（2026-11-03）は (c)「順 7 に含める」（推奨と異なる選択）**。原文は第19.19節。帰結として計画書 D17 を v0.5 に改め、「順 7 の run は研究期間（2017〜2023）だけ。封印データの読み取りは最終検証の関所の下に限り、順 7 では封印データを閲覧しない」とした（D17 §2.8・§5.1・§6）。**順 7 の run（研究期間の run と機構確認）は封印データを読まない**ことは変えない。順 7 では研究候補が出ないので、最終検証での換算は人工データの受入テスト（第19.16節の CT-22〜CT-26）でだけ動く。

**最終検証の run の換算の形**【提案】（D09 §9.10.14 の表への追加。実装は C2）:

| 項目 | 最終検証の run での値 | 根拠 |
|---|---|---|
| 換算の snapshot（`conversion_snapshot_ref`） | 記録票の実験設定の `conversion_snapshots` のその組の snapshot（研究期間の USDJPY）。研究履歴の期間の換算（ウォームアップの足を含む）はここから読む | 第19.2節、D09 §9.10.3 の 8 と同じ考え方【導出】 |
| 封印の並び（`sealed_reads`） | 執行の通貨ペアの partition に加えて、**換算の脚の通貨ペア（USDJPY。USDCHF ではそれに加えて執行の通貨ペア自身）の、その組の run が読む partition**（1 分足）と、それを読む snapshot。並べ方は今の規則（系列の順、同じ系列の中は期間の始まりの順。D06 v1.18 案の仮置き R4b-2） | 第19.3節・第19.4節、D09 §9.10.14【導出】 |
| 経路の解決 | 第19.3節と同じ規則。経路を探す集合は、執行の snapshot・換算の snapshot・並びが指す封印の snapshot の系列の和集合 | 第19.3節【導出】 |
| 古さ・ずれ・4 か所の式・記録 | 第19.4節〜第19.7節と同じ。run の末尾（`CLOSE_ALL`。D09 §9.10.14）が閉場の中でも、古さは休場の時間を除いて測る（決定 (25) (a)）。**v1.22 案**: 取引の通貨ペアに記録の無い分も除く（決定 (31)） | 第19.5節 |
| run の識別子 | 並びに USDJPY の partition が入るので、予測 `ConfigDigest`・予測 `RunId` の材料に入る（並びの規則のまま。D06 v1.18 案 §9.3） | 【導出】 |

**同じ組・同じ取得の照合**【提案】（仮置き C1-14）: 段 2 (g) で `RunConfig` を組み立てた時点で、並びの各週について、換算に使う USDJPY の partition の snapshot と、同じ週の執行の通貨ペアの partition の snapshot の manifest（価格を含まない）を次で照合する。不合格なら**何も書かずに消費の前に止まる**（終了コード 7。理由の識別子は C2。案 `CONVERSION_PARTITION_MISMATCH`）。

| # | 項目 | 合格の条件 |
|---|---|---|
| 1 | 組 | 時刻の規則の表の `variant` が同じ（その組の run が読むのはその組の partition だけ） |
| 2 | 時刻の規則の表 | 識別・版・SHA-256 が同じ |
| 3 | 取得の回（取得日） | 同じ取得の回の snapshot である（封印の snapshot は取得の回 × 通貨 × 組ごとに作られる。D03 §16.3.3。manifest の取得記録の SHA-256 か、取得の回の識別で確かめる。どちらで確かめるかは C2 が実際の manifest の項目で決める）。同じ週の 2 つの通貨ペアの足を、違う取得の回の足で組み合わせない |
| 4 | カレンダー・集約規則の版 | 同じ（D09 §9.10.14 のカレンダーの行と同じく、並びが指す snapshot がすべて同じ版） |
| 5 | 承認 | 承認済み（関所が読む snapshot の条件のまま） |

**研究期間の側の照合**（決定 (22) = (a)。原文は第19.19節）: 換算の snapshot（研究期間の USDJPY）と記録票の snapshot は第19.2節の照合で比べる。ただし最終検証の run の取引カレンダーは封印の snapshot の版（2026-10-30 の時点で `fx_ny17_oanda` 版 2）なので、第19.2節の照合の行 4 の「run に渡したカレンダー」は、研究期間の側については**記録票のカレンダー（研究期間の snapshot の版 1）**と読む。そのうえで、D09 §9.10.14 のカレンダーの行が記録票の snapshot に当てている確かめ（研究履歴の期間の取引セッションが、記録票のカレンダーと run のカレンダーとで同じこと）を、換算の snapshot にも同じ形で当てる。違えば段 2 (g) で何も書かずに止まる（終了コード 7）。研究期間の snapshot は取得の回が 1 つ（2026-10-16）なので、取得の回は照合しない。

**判断のときの記録（(21)。換算のために読む USDJPY の封印の partition を消費として数えるか）**: 起草時の候補は (a) 消費として数える（D09 の要決定 R2-2 (a) の字句どおり。関所・許可・P2F・ADR-0038 を変えない。影響: 消費は使える窓の全部に及ぶ（要決定 R2-1 (a)）ので、円以外の候補の最終検証のたびに同じ期間の USDJPY も消費され、USDJPY を換算に使う他の候補と USDJPY の候補が 1 本の USDJPY の窓を順に使うことになる）【推奨】、(b) 読むが消費しない（読んだことは別の区分で記録する。**要 ADR**）、(c) 読む 1 分足とその組だけを消費する（R2-2 の改訂）の 3 つで、**人間の決定（2026-11-03）は (b)（推奨と異なる選択）**。原文は第19.19節。ADR-0038 第8項の 1 に、範囲を換算用の読み取りに限った注記を足した。

**窓・状態・消費への当て方**（決定 (21) = (b)「読むが消費しない」。原文は第19.19節。ADR-0038 第8項の 1 の 2026-11-03 の注記）【導出】＋【提案】:

- **換算用の読み取りの対象**: 並びに入れる換算の脚の通貨ペアの partition のうち、候補の執行の通貨ペアでないもの（EURUSD・GBPUSD・AUDUSD・USDCHF の候補では USDJPY）を「換算用の読み取りの対象」と呼ぶ。執行の通貨ペアの partition（USDCHF の候補の USDCHF の脚を含む）は、今までどおり消費の対象である（D09 の要決定 R2-2 (a)）。
- **消費に数えない**: 換算用の読み取りの対象は `SEALED` のまま残る（`CONSUMED` にしない）。R2-2 (a) の「最終検証の run が読む銘柄」の消費は、換算用の読み取りの対象には当てない（ADR-0038 の注記で範囲をこれだけに限る）。
- **`CONSUMED` の partition は換算にも読まない**【導出】: ADR-0038 第8項の 1 の「`CONSUMED` は最終評価に永久に使えない」は変えないので、他の候補が消費した USDJPY の週は換算にも使えない。窓（D09 §9.10.3 の 1・5）は、**執行の通貨ペアの partition が `SEALED` で、かつ同じ週の換算用の読み取りの対象が `SEALED` の週**だけで作る。換算用の読み取りの対象が `CONSUMED` の週は、理由の分かる抜けとして窓を区切る。 この順序依存（USDJPY の候補が先に最終検証すると、その期間は円以外の候補の窓に使えない）は仮置き C1-22 で、扱いは人間が最終検証の順を決める（設計は変えない）。
- **同じ週を複数の候補が換算に読める**【導出】: 換算用の読み取りは状態を変えないので、2 つの円以外の候補が同じ週の USDJPY を換算に読める。後で USDJPY の候補がその週を消費してもよい（消費の前に換算用の読み取りがあったことは記録に残る）。
- 系列ごと・組ごとに、使える窓のすべての取引週に承認済みの partition があること（D09 §9.10.3 の 5）を、換算用の読み取りの対象にも当てる。無ければ消費の前に止まる（`WINDOW_HAS_MISSING_WEEK`）。
- 消費の前の能力検査（段 2 (e)。取得不足の区間・検査報告の ERROR・時刻の規則の表の承認済みのハッシュ・系列の被覆）を、換算用の読み取りの対象にも manifest と検査報告だけで当てる（第19.8節の 2 を消費の前に行う形。足は読まない）。
- **消費の前に分からないこと**: 古さの超過（規則 9）は足を読まないと分からないので、消費の前には判定できない。消費の後の run で古さが超えれば、今の規則どおり段 5 の失敗（終了コード 9、状態 C）になる。段 2 で、換算用の読み取りの対象の検査報告の無記録の区間（区間・分数。価格を含まない）のうち 15 分より長いものの数を数え、**段 2 の画面に件数だけを出し**（ファイルは書かない。D09 §9.10.2 の「段 1 と段 2 では何も書かない」）、段 4 の push の後に控え（`permit.json`）にも書く。止める条件にはしない（建玉が開いていなければ失敗しないため）（仮置き C1-15）。

**記録の区分**（仮置き C1-16。決定 (21) の「別区分で必ず残す」の具体化。人間の読みを超えないよう、候補を 2 つ置いた）:

| 候補 | 形 | 影響 |
|---|---|---|
| **(a) 消費の記録の行の種別に `CONVERSION_READ` を足す【推奨】** | 換算用の読み取りの対象の各 partition について、その snapshot の `access_log.jsonl` に版 1 の行（D09 §9.10.4）を書く。`kind` = `CONVERSION_READ`、`reason` = `FINAL_EVALUATION`、`permit_id` = 同じ許可、`candidate` = 同じ候補、`purpose` = 記録票の目的の写し。消費の行と同じ 1 つのコミットで段 4 に push し、push の成功の後でだけ読む（fail-closed の手順のまま）。状態の導出は `CONVERSION_READ` を数えない（`SEALED` のまま） | 今の読込（知らない `kind` は構造の誤り。D09 §9.10.4）は、この行を読むと止まる側に倒れる（古い道具が黙って `CONSUMED` や `SEALED` と読み違えない）。行の鍵 `(partition, permit_id)` はそのまま使える |
| (b) 種別は `CONSUMED` のまま、理由に `CONVERSION_READ` を足す | `kind` = `CONSUMED`、`reason` = `CONVERSION_READ` とし、状態の導出で理由が `CONVERSION_READ` の行を除く | 行の種別を増やさないが、今の状態の導出（`CONSUMED` の行が 1 行でもあれば `CONSUMED`）のままの道具は、この行を `CONSUMED` と読み違える |

- **閲覧の記録の扱い**（仮置き C1-17）: 換算用の読み取りは最終評価の許可の下の読み取りで、品質確認の閲覧（ADR-0035・ADR-0036）ではない。品質確認の閲覧の記録には書かず、上の消費の記録の行（換算用の読み取りの区分）を「閲覧の記録」として扱う。最終検証の控え・最終検証の台帳には、換算用の読み取りの対象の partition の一覧と数を、消費の対象とは別の項目で書く（数を合わせて数えない）。
- **関所の許可**: 許可の値（控え）に、消費の対象とは別に換算用の読み取りの対象を持たせる。許可は両方を 1 回だけ読ませる。
- **検査 P2F**（D09 §9.10.8）: (3) の「研究履歴の partition は記録票の snapshot のものだけ」の記録票の snapshot は、取引する通貨ペアの snapshot と記録票の換算の snapshot の両方（人間の決定 (23) (a)。D09 v0.7 案で改訂し、記録票の項目は D07 §19.2 の `conversion_snapshot_id`）。(1) の許可集合を「研究履歴の partition ＋ 消費の対象のうちその組の run が読む部分 ＋ 換算用の読み取りの対象のうちその組の run が読む部分」と読み、(2) に「換算用の読み取りの対象のすべての partition に、この許可の換算用の読み取りの行が origin の既定ブランチ上にあること」を足す。
- **後からの違反の判定**（理由 `VIOLATION_JUDGMENT`。ADR-0035 第3項）: 換算用の読み取りの行は違反の判定の対象にしない（関所の許可の下の読み取りであるため）。その partition の状態は `SEALED` のままなので、他の理由の違反の判定は今までどおり当たる。
- **やり直し**（`--resume`。D09 の要決定 R2-8 (b)）: 同じ許可の並び（換算用の読み取りの対象を含む）から同じ `RunConfig` と予測 `RunId` を組み立て直す（仮置き R2-22 の照合のまま）。換算用の読み取りの行は増やさない。**人間の決定 (24) (a)「同じ許可のやり直しなら読める」**（原文は第19.19節）: やり直しの間に、換算用の読み取りの対象の週を他の候補が消費して `CONSUMED` になっていても、この許可の換算用の読み取りの行がある partition は、この許可のやり直しでだけ換算に読める（同じ 1 回の最終評価の続き。ADR-0038 第8項の 1 の 2026-10-30 の注記と同じ読み）。窓の導出（D09 §9.10.3 の 1 の 4）では、この許可の換算用の読み取りの行がある partition も含めて控えと照合する。この許可の行が無い `CONSUMED` の partition は読まない。受入テストは CT-28。
**順 7 の範囲**（D17 v0.5）: C1（本節）で設計し、C2 で実装と人工データの受入テストを行う。順 7 の中で実データの最終検証は行わない（研究候補が出ないため）。D09 §9.10.3・§9.10.4・§9.10.8・§9.10.14 への写しは第19.18節の改訂依頼。

### 19.15 回帰確認用のダイジェスト（D17 の仮置き 8 の定義）

**目的**: 順 7 の終了条件 G1 の「既存の USDJPY の再現が一致」を、換算の実装の前と後の main で走らせた 2 本の run で確かめる。結果ダイジェスト（`result_digest`。D07 §9.2）は run の識別子を含む評価 5 表から作られ、run の識別子にはコードのダイジェストが入る（D07 §21.1）ので、USDJPY の計算が同じでもコードが変われば必ず変わる。そこで、コードが変われば必ず変わる項目を除いたダイジェストを別に定義する。**`result_digest` の契約は変えない**。

**定義**【提案】（仮置き C1-12。除く列の一覧は C2 が実際の表の列から作り、PR 本文に書く）:

1. 対象: 評価 5 表（D07 §8.1）と、判断履歴の表のうち比べる 2 本の run の両方にある表（D06 §9.2・§18.10）。
2. 各表を整列鍵（D07 §8.1、D06 §9.2 の主キー）で並べる。
3. 除く列: run の識別子（`run_id`）、評価の識別子（`run_evaluation_id`）、コード・依存・環境・設定のダイジェスト（`code_digest`・`lock_digest`・`env_digest`・`config_digest` と、それを写した列）、識別子を含むパス（`runs/<run_id>/` の下のパス）。
3a. **値に埋め込まれた識別子の正規化**: 除いた列の外にも、その run の識別子・評価の識別子・上のダイジェストの値が文字列として埋め込まれる列がある（例: 評価の整合検査の表 `CONSISTENCY_CHECKS` の run の識別子の一致検査（C2）の `expected`・`observed` は、run の識別子を正規化エンコードした文字列）。残した列のすべての文字列の値について、比べる run 自身の `run_id`・`run_evaluation_id`・`code_digest`・`lock_digest`・`env_digest`・`config_digest` の値の出現を、種類ごとに決まった置き換えの文字列（例 `<RUN_ID>`）に置き換えてからエンコードする。置き換えは値の一致だけで行い（列の名前に依らない）、他の run の識別子は置き換えない。
4. 前の run に無く後の run にだけある列は除いてダイジェストを取り、その列の値が恒等換算の既定の値（`None`、または恒等の経路）だけであることを別に確かめる（列の追加で比較が成り立たなくなることを防ぐ）。
5. 残りを D02 §9.3 の正規化エンコードにしてダイジェスト（SHA-256、16 進 64 文字）を取る。

**使い方**（D17 §3 の G1 の (4)）: 順 3 の検証戦略 A・標準の組の設定を新しい版番号で、C2 の merge の前と後の main で 1 本ずつ走らせ、2 本の回帰確認用のダイジェストが一致すること。値は C2 の PR 本文に書く（成績の値は書かない。ダイジェストだけ）。

### 19.16 受入テストの一覧（人工データ。D08 の形式）

どれも人工データの snapshot・銘柄の設定・換算の snapshot で確かめ、実データ・成績・価格を読まない（D17 §6）。状態はすべて**未整備**（C2 で書く）。置き場所は予定で、C2 が D08 の層の判断（D08 §2.2）で確定する。D08 の対応表（第7節）への行の追加は C2 で行う（第19.18節）。終了条件 G1 の (2) の「C1 の一覧の件数」は下の表の行数（29 件）である。**v1.21 案**: 決定 (28) の追補で CT-30 を足し、表は 30 行になった（G1 の (2) の件数を 30 と読むことは仮置き C3-3）。**v1.22 案**: 決定 (31) の追補で CT-31〜CT-33 を足し、表は 33 行になった（CT-33 は仮置き C4-6 を当てるときだけ。件数の読み方は仮置き C4-7）。**v1.23 案**: 決定 (32) の追補で CT-34 を足し、表は 34 行になった（件数の読み方は仮置き C5-6）。上限の値を書いた行（CT-6〜CT-8・CT-21・CT-29〜CT-33 の「15 分」「16 分」）は、決定 (32) の後は上限（30 分）と上限を 1 分超えた長さ（31 分）と読み、テストは上限 30 分の換算のポリシーで書いた（恒等換算の run の固定値テストが使う換算のポリシーは 15 分のまま。仮置き C5-3）。

| # | 契約行 | 状態 | 置き場所（予定） |
|---|---|---|---|
| CT-1 | **率 1・恒等**: 換算の snapshot を持たない USDJPY の人工データの run の `run_id`・判断履歴のダイジェスト・`result_digest` が、C2 の前と同じ（既存の固定値テストの期待値を書き換えずに通る） | 未整備 | `tests/integration/app/test_mt5_run_identity.py`（既存） |
| CT-2 | **率 1・換算あり**: 同じ人工の価格で、決済通貨が円の通貨ペアの run と、決済通貨が米ドルで換算の snapshot の USDJPY の率が常に 1 の run の、数量・予約額・費用（円）・確定損益・台帳の snapshot の `balance`・`equity`・末尾の 3 集計が一致する（通貨の名前と経路の記録だけが違う） | 未整備 | `tests/acceptance/backtest/test_conversion_acceptance.py` |
| CT-3 | **率 ≠ 1・一定**: USDJPY の率が常に 150 のとき、数量が第19.6節の (1) の式（`r = (d × (P_limit − S) + s_close) × 150 + 2c` で割って刻みで切り下げ）どおり、確定損益の価格の差の項・滑り・スプレッドの円の額が 150 倍で、手数料は円のまま引かれる（確定損益の全体は 150 倍にならない。手計算の値と一致） | 未整備 | 同上 |
| CT-4 | **率が時間で変わる**: 予約額は受付の時点の率のまま決済まで変わらない、確定損益は決済の時点の率、各台帳の snapshot の含み損益はその処理点の率、最大ドローダウンは円建ての `equity` から作られる | 未整備 | 同上 |
| CT-5 | **2 本の経路（USDCHF 型）**: 1 本目の脚が `inverted=True`、合成の率が `(1 ÷ USDCHF) × USDJPY`、合成の観測時刻が古い方の脚、ずれが脚の観測時刻の差として記録される | 未整備 | 同上 |
| CT-6 | **ずれの超過**: 2 本の脚の観測時刻の差が 15 分を超える時点の受付は `DATA_ERROR` の受付前拒否、建玉の時価評価・約定ではその時点で `FAILED_DATA_ERROR` | 未整備 | 同上 |
| CT-7 | **古さの超過（1 本の経路）**: USDJPY に 15 分を超える無記録がある時点の受付は `DATA_ERROR` の受付前拒否（審査記録の `reached_step=5`）、その間に円以外の建玉が開いていれば `FAILED_DATA_ERROR`、建玉が無ければ run は続く | 未整備 | 同上 |
| CT-8 | **古さちょうど 15 分**は換算できる（境界は「超えたら」） | 未整備 | `tests/unit/backtest/portfolio/test_conversion.py` |
| CT-9 | **組の不一致**: 換算の snapshot の組・時刻の規則の表の版・カレンダー・集約規則の版のどれかが執行の snapshot と違う、承認されていない、HistData 経路のとき、run を始めず何も書かずに止まり、理由にその項目が出る | 未整備 | `tests/integration/app/test_conversion_snapshot_pairing.py` |
| CT-10 | **要否**: 決済通貨が口座通貨と違うのに換算の snapshot が無い設定、同じなのにある設定、単一実行で `conversion_snapshots`・探索で `conversion_snapshot` を書いた設定を拒否する。探索の実験では組ごとに対応する換算の snapshot が使われる | 未整備 | 同上 |
| CT-11 | **識別子**: 換算の snapshot が `None` の `RunConfig` の `ConfigDigest` が項目を足す前と同じ、換算の snapshot だけが違う 2 つの `RunConfig` の `ConfigDigest` が違う | 未整備 | `tests/unit/backtest/domain/test_run_config_digest.py` |
| CT-12 | **能力検査**: 経路を組めない（集合に USDJPY が無い）、換算に使う系列に run 区間と重なる取得不足がある run は `FAILED_CAPABILITY` で、検査結果が run manifest に残る。無記録の分だけなら実行できる | 未整備 | `tests/acceptance/backtest/test_conversion_acceptance.py` |
| CT-13 | **経路の決定論**: 同じ入力で常に同じ経路（直接 → 逆 → 基軸通貨経由の順）。`CHFJPY` が無ければ基軸通貨経由になる | 未整備 | `tests/unit/backtest/portfolio/test_conversion.py` |
| CT-14 | **先読みしない**: 処理点の時刻を含む分（終わっていない分）の USDJPY を使わない。処理点より後の USDJPY の足を書き換えても、それより前の数量・損益・資産が変わらない | 未整備 | `tests/semantics/backtest/test_conversion_semantics.py` |
| CT-15 | **執行足の途中の判断時点**（決定 (18) (a)）: 執行足の途中の再開の分の約定・評価で、脚が処理点の直前に終わった記録のある 1 分足から取られ、古さが 15 分以内に収まる。15 分の境目の処理点では 15 分足の終値と同じ率・観測時刻になる | 未整備 | 同上 |
| CT-16 | **記録**: 受付・約定・時価評価の根拠記録に経路（脚ごとの系列・足・率・観測時刻・逆数）と脚の観測の参照（換算の snapshot）があり、古さが `at − observed_at` で読める。恒等換算だけの処理点には `MARK_TO_MARKET` の行が無い | 未整備 | `tests/acceptance/backtest/test_conversion_acceptance.py` |
| CT-17 | **費用の通貨**: 手数料の `CostEntry` は原通貨も計上も円で恒等の率、滑り・スプレッドは原通貨が決済通貨で計上が円。評価の整合検査 C8（すべての `Money` 列が口座通貨）が円以外の決済通貨の run でも合格する | 未整備 | 同上 |
| CT-18 | **回帰確認用のダイジェスト**: run の識別子とコードのダイジェストだけが違う 2 つの成果物で同じ値（整合検査の表の C2 の `expected`・`observed` に埋め込まれた run の識別子を含めて）、金額の列を 1 つ変えると違う値、後の run にだけある列が既定の値でなければ失敗を返す | 未整備 | `tests/unit/tools/test_regression_digest.py` |
| CT-19 | **採用審査の版 2**: 決済通貨が米ドル・スイスフランの候補は版 2 で行 5 が `FITS`、版 1 で `NEEDS_CAPABILITY`。版 2 の登録より前に開始した実行には版 1 が当たる（D16 の T4・T7c に足す行） | 未整備 | `tests/integration/app/test_adoption_review.py`（既存に足す） |
| CT-20 | **pip の写し**: 8 通貨の銘柄の設定から第19.11節の表の値が出る。刻みの整数倍でない `pip_size` の人工の設定では止まる | 未整備 | `tests/unit/app/config/test_pip_copy.py` |
| CT-21 | **休場の中の run の末尾**（決定 (20) (a)・(25) (a)）: 円以外の決済通貨の建玉を残して土曜の閉場の中で run が終わるとき、閉場の直前 15 分以内に USDJPY の記録があれば末尾の時価評価と仮決済が換算されて `COMPLETED`、無ければ `FAILED_DATA_ERROR`。根拠記録の古さ（`at − observed_at`）は実際の差のまま残る | 未整備 | `tests/acceptance/backtest/test_conversion_acceptance.py` |
| CT-22 | **最終検証の並び**（決定 (19) (c)）: 円以外の決済通貨の人工の候補の最終検証で、その組の `RunConfig` の並びに執行の通貨ペアと USDJPY（USDCHF 型では両方の脚）の partition が入り、換算の snapshot は記録票のその組の研究期間の USDJPY、予測 `RunId` が実際の `run_id` と一致する（P4F） | 未整備 | `tests/integration/app/test_final_run.py`（既存に足す） |
| CT-23 | **換算用の読み取り**（決定 (21) (b)）: 換算に読む USDJPY の partition に、同じ許可の識別子の換算用の読み取りの行（仮置き C1-16 の区分）が消費の行と同じコミットで書かれ、状態は `SEALED` のまま。控え・最終検証の台帳に消費の対象と別の項目で一覧と数が入る。P2F の (1)(2) が換算用の読み取りの対象を含めて合格する。同じ週の USDJPY を後で別の円以外の候補が換算に読め、USDJPY の候補が消費できる | 未整備 | `tests/integration/app/test_final_run.py`（既存に足す） |
| CT-24 | **窓**: 他の候補が USDJPY のある週を消費（`CONSUMED`）していると、その週は円以外の候補の窓の抜けになる（換算にも読まない）。USDJPY の partition が無い週が窓の中にあれば、何も書かずに消費の前に止まる（`WINDOW_HAS_MISSING_WEEK`）。古い読込の道具は換算用の読み取りの行を読むと構造の誤りとして止まる | 未整備 | 同上 |
| CT-25 | **同じ組・同じ取得の照合**: 同じ週の USDJPY の partition の組・時刻の規則の表・取得の回・カレンダーのどれかが執行の通貨ペアの partition と違えば、何も書かずに消費の前に止まる（終了コード 7）。USDJPY の partition の取得不足・検査報告の ERROR も消費の前に止める | 未整備 | 同上 |
| CT-26 | **研究期間の run は封印を読まない**: 単一実行・探索の run（`odyssey-fx run`・`experiment run`）は、換算の snapshot があっても並びが空で、封印の区分の partition を許可集合に入れない（今の P2 のまま）。研究期間の換算の snapshot は研究履歴の partition だけを読む | 未整備 | `tests/integration/app/test_conversion_snapshot_pairing.py` |
| CT-27 | **研究側のカレンダーの確かめ**（人間の決定 (22) (a)）: 最終検証の段 2 (g) で、換算の snapshot を記録票のカレンダー（版 1）と照合し、研究履歴の期間の取引セッションが run のカレンダー（版 2）と違う人工のカレンダーでは何も書かずに止まる（終了コード 7）。同じなら合格する。記録票に換算の snapshot が無い円以外の候補、記録票と違う換算の snapshot を読もうとする並びは P2F の (3) で止まる（人間の決定 (23) (a)） | 未整備 | `tests/integration/app/test_final_run.py`（既存に足す） |
| CT-28 | **やり直しの間に換算用の週が消費された場合**（人間の決定 (24) (a)）: 円以外の候補が状態 C の間に USDJPY の候補が同じ週を消費しても、同じ許可の `--resume` は控えと一致して続き、その週の USDJPY を換算に読める。別の許可（別の候補・新しい申請）はその週を読まず、窓の抜けになる | 未整備 | `tests/integration/app/test_final_run.py`（既存に足す） |
| CT-29 | **週明けの持ち越しの決済**（決定 (25) (a)）: 金曜から持ち越した円以外の建玉が、日曜の開場の最初の分の窓開けで損切りされるとき（第18.4節の順 1）、USDJPY の最後の観測が金曜の閉場の直前なら、休場を除いた古さが 15 分以内で費用と確定損益が換算され、run が続く。閉場の前 15 分に USDJPY の記録が無ければ `FAILED_DATA_ERROR`。祝日の休場をまたぐ処理点でも同じ | 未整備 | `tests/acceptance/backtest/test_conversion_acceptance.py` |
| CT-30 | **週明け直後の 2 本の脚のずれ**（決定 (28) (a)。v1.21 案）: 金曜の閉場の直前に観測した脚（USDCHF）と、週明けの開場の後に観測した脚（USDJPY）のずれは休場の時間を除いて数え、上限内なら換算できる（記録の `skew` は実際の差のまま）。休場を除いても 15 分を超えれば `SKEW_EXCEEDED` で、理由の長さは休場を除いたずれ。15 分の境目の処理点では理由が古さの超過になる。祝日の休場をまたぐ脚でも同じ、休場をまたがない脚では今と同じ値 | v1.21 案の PR で整備（状態の正本は D08 §7.5 の #83） | `tests/acceptance/backtest/test_conversion_acceptance.py`、`tests/unit/backtest/portfolio/test_conversion.py` |
| CT-31 | **両方に記録の無い時間の時価評価**（決定 (31)。v1.22 案）: 円以外の建玉が開いている間に、セッションの中で USDJPY と取引の通貨ペアの両方が 60 分続けて無記録のとき、その間の 15 分足の区切りの時価評価は、取引の通貨ペアに記録のある分だけを数えた古さが 15 分以内なので換算され、run が続く（記録の `at − observed_at` は実際の差のまま）。取引の通貨ペアがセッションの毎分に記録を持つ人工データでは、古さと結果が決定 (25) (a) の測り方と同じ。執行の snapshot に取引の通貨ペアの 1 分足が無い人工の run では、(ii) を当てず決定 (25) (a) の測り方のまま（仮置き C4-2） | v1.22 案の実装 PR（C4）で整備 | `tests/acceptance/backtest/test_conversion_acceptance.py`、`tests/unit/backtest/portfolio/test_conversion.py` |
| CT-32 | **取引の通貨ペアだけが動く時間**（決定 (31)。v1.22 案）: USDJPY が無記録の間に取引の通貨ペアが記録を持ち続け、取引の通貨ペアに記録のある分だけを数えた古さが 15 分ちょうどなら換算でき、16 分なら時価評価は `FAILED_DATA_ERROR`、受付は `DATA_ERROR` の受付前拒否（今の規則のまま）。理由の長さは取引の通貨ペアに記録のある分だけを数えた古さ（仮置き C4-5）。観測の分そのもの（`observed_at` から始まる 1 分）も、取引の通貨ペアに記録があれば数える（境界）。間に休場をはさんでも同じ数え方 | 同上 | 同上 |
| CT-33 | **2 本の脚のずれ**（仮置き C4-6 を当てるとき。v1.22 案）: USDCHF の run で、USDCHF（取引の通貨ペア・1 本目の脚）が無記録の間に USDJPY だけが記録を持つとき、ずれは USDCHF に記録のある分だけを数えて上限内になり、換算できる。USDCHF に記録があり USDJPY が無記録の分が 15 分を超えれば、今の規則どおり換算不可（検査の順でずれが先） | 同上 | 同上 |
| CT-34 | **上限 30 分の境界**（決定 (32)。v1.23 案）: 金曜から持ち越した円以外の建玉を日曜の開場の後も持つ run で、休場を除いた古さがちょうど 30 分の時価評価は換算されて run が続き、31 分なら `FAILED_DATA_ERROR`。日曜の開場から USDJPY だけが 19 分無記録の形（M1 の 2 回目で止まった形）は、上限 30 分では続き、上限 15 分では止まる。実験設定の版 2 は、版 1 から `version` と上限だけが変わる | 整備済み（本 PR） | `tests/acceptance/backtest/test_conversion_acceptance.py`、`tests/unit/app/test_step7_c5_conversion_limit_configs.py` |

最終検証の受入テスト CT-22〜CT-25・CT-27・CT-28 は、D09 §9.10.11 の受入テストの表にも C2 で行を足す（D09 への写しは第19.18節）。

（2026-12-23 の注記。[D55](D55_final_run_tests_with_trades.md) の決定 1〜4）CT-22 の通しのテスト（`tests/integration/app/test_final_run.py`）は、EURUSD の人工の値動きで完了した取引と仮決済が起きる。スワップの計上は通さない（D55 の決定 8）。本書の決まりと期待の文は変えていない。

### 19.17 本節の要決定と仮置き

**要決定**（番号は司令塔の通し番号。起草時の番号 D17-16〜D17-19 は、受入れの文書 A1（PR #131）の D17-16 と重なるので改めた（(18)＝旧 D17-16、(19)＝旧 D17-17、(20)＝旧 D17-18、(21)＝旧 D17-19）。(22)・(23) は設計適合レビューから。すべて 2026-11-03 に決定済み。原文は第19.19節）:

| 番号 | 何を決めるか | 推奨 | 決定 | 節 |
|---|---|---|---|---|
| (18) | 換算の脚に使う時間足 | (a) 1 分足（15 分の境目では 15 分足と同じ値） | **(a)**（2026-11-03） | 第19.4節 |
| (19) | 円以外の決済通貨の候補の最終検証の扱い | (a) 最終検証の換算は後続に送り、その間は消費の前に止める | **(c) 順 7 に含める**（推奨外。2026-11-03） | 第19.14節 |
| (20) | 休場の中の処理点（週末の区間の末尾など）での換算の古さの測り方 | (a) 直前のセッションの終わり（閉場の時刻）から測る。上限 15 分は変えない | **(a)**（2026-11-03） | 第19.5節 |
| (21) | 最終検証で換算のために読む USDJPY の封印の partition を消費として数えるか | (a) 消費として数える（R2-2 (a) の字句どおり） | **(b) 読むが消費しない**（推奨外。2026-11-03。ADR-0038 に注記） | 第19.14節 |
| (22) | 最終検証での換算の snapshot のカレンダー照合（設計適合レビューの P1） | (a) 研究側は版 1 と照合し、版 1・2 の一致確認も当てる | **(a)**（2026-11-03） | 第19.2節・第19.14節 |
| (23) | 最終検証で研究側の換算の snapshot を読むことと D09 の許可集合の確かめ (3) の食い違い（設計適合レビューの P1） | (a) 記録票に換算の snapshot も載せ、D09 を改訂 | **(a)**（2026-11-03） | 第19.14節、D09 v0.7 案、D07 §19.2 |
| (24) | やり直し待ちの間に換算用の週を他の候補が消費したときの扱い | (a) 同じ許可のやり直しなら読める | **(a)**（2026-11-03） | 第19.14節、ADR-0038 第8項の 1 の注記 (ii) |
| (25) | 週明けの最初の処理点での換算の率の古さ（設計適合レビューの P1） | (a) 休場をまたぐときは常に閉場時刻から測る | **(a)**（2026-11-03。(20) を一般化して統合） | 第19.5節 |
| (28) | 2 本の脚（USDCHF）のずれの測り方（**v1.21 案**。PR #137 の (27) で機構確認の前に決めるとした事項） | (a) ずれも休場を除いて測る | **(a)**（2026-11-04） | 第19.5節 |
| (31) | 換算の古さの規則（規則 9）の見直し（**v1.22 案**。M1 の 4 本が両方に記録の無い時間の時価評価で止まったことを受けた人間の決定 (29) による） | (a) 取引の通貨ペアにも記録が無い時間は古さに数えない | **(a)**（2026-11-04） | 第19.5節 |
| (32) | 戦略 A の停止の扱い（**v1.23 案**。M1 の 2 回目で、新しい測り方でも日曜の週の始まりの 3 区間（最大 19 分）で古さが 15 分を超えたことによる） | 上限を 30 分に延ばす | **上限を 30 分に延ばす（推奨）**（2026-11-05） | 第19.5節 |

**仮置き**（設計役が置いた暫定の前提。人間が「このまま」か「直す」を決める。番号は本節で C1-1 から）:

| 番号 | 仮置き | 理由 | 節 |
|---|---|---|---|
| C1-1 | `RunConfig` の換算の snapshot の項目（案 `conversion_snapshot_ref: SnapshotRef \| None`）。`None` のときは `ConfigDigest` の材料に入れない。記録票（実験の識別子 `experiment_id` の材料）も同じ考え方に揃え、換算の snapshot を持つ実験（円以外。単一実行・探索とも）は識別の入力に入れ、持たない実験（円）は項目ごと省く（D07 §19.2 の行に D09 §10.2 を揃えた） | 既存の run の識別子を変えない（D17 の仮置き 8 の (i)）。封印の並び（v1.18 案）と同じ作り方 | 19.2 |
| C1-2 | 実験設定のキー `conversion_snapshot`（単一実行）・`conversion_snapshots`（探索。`{standard, candidate}`） | `snapshot`／`snapshots` と同じ形にそろえる | 19.2 |
| C1-3 | 決済通貨が口座通貨と違えば換算の snapshot は必須、同じなら書けば拒否 | 意味の無い参照で識別子だけが変わるのを防ぐ | 19.2 |
| C1-4 | 同じ組の照合の 6 項目（経路と系列の有無は能力検査）と、照合しない項目（変換のコード版・取得記録の SHA-256 など） | 「同じ組・同じ版」の具体化。USDJPY を受け入れ直さないため | 19.2 |
| C1-5 | 脚の率は bid の終値 | データは bid だけで、換算に売り買いの向きが無い | 19.4 |
| C1-6 | 古さの上限は既存の `max_observation_skew` を使い、項目を足さない | D17-3b (a) の「同じ上限」。項目を足すと既存の run の識別子が変わる | 19.5 |
| C1-7 | 古さは新しい列にせず、`at − observed_at` で導く | 恒等換算の run の判断履歴を変えない | 19.5 |
| C1-8 | 受付で換算できないときは手順5 まで到達した審査記録を残す | どの段で落ちたかを記録に残す（第6.4節の手順8 の規則） | 19.6 |
| C1-9 | 手数料の `CostEntry.conversion` は恒等の率（円 → 円） | 手数料は円建て（D17-11 (a)）で、換算していないことを記録で示す | 19.6 |
| C1-10 | 時価評価の根拠記録の種別の値 `MARK_TO_MARKET`。恒等換算だけの処理点では行を作らない | 規則 8 を時価評価にも当てる。恒等換算の run の判断履歴を変えない | 19.6・19.7 |
| C1-11 | run manifest と `DataCapabilityReport` の換算の項目は、`None` のとき書かない | 既存の run manifest の形を変えない | 19.7・19.8 |
| C1-12 | 回帰確認用のダイジェストの定義（対象・除く列・値に埋め込まれた識別子の置き換え・後にだけある列の扱い） | D17 の仮置き 8 が C1 に定義を委ねた | 19.15 |
| C1-13 | 採用審査の版 2 の「換算の能力が実装された決済通貨の一覧」は `[CHF, USD]` | 順 7 の 8 通貨の円以外の決済通貨。経路を受入テストで確かめる | 19.13 |
| C1-14 | 最終検証の並びの各週で、USDJPY と執行の通貨ペアの partition の組・時刻の規則の表・取得の回・カレンダー・集約規則の版・承認を照合し、違えば消費の前に止める | 決定 (19) (c) の「同じ組・同じ取得日の照合」の具体化。違う取得の回の足を組み合わせない | 19.14 |
| C1-15 | 段 2 で、USDJPY の検査報告の 15 分より長い無記録の区間の数を画面に出し（ファイルは書かない）、段 4 の後に控えにも書く。止める条件にしない | 古さの超過は足を読まないと分からず、建玉が開いていなければ失敗しないため。段 1・2 では何も書かない（D09 §9.10.2） | 19.14 |
| C1-16 | 換算用の読み取りの記録の区分: (a) 消費の記録の行の種別 `CONVERSION_READ` を足す【推奨。本文はこれで書いた】／(b) 種別は `CONSUMED` のまま理由 `CONVERSION_READ` を足す | 決定 (21) (b) の「別区分で必ず残す」の形。(a) は古い道具が読み違えず止まる側に倒れる | 19.14 |
| C1-17 | 換算用の読み取りは品質確認の閲覧の記録に書かず、消費の記録の換算用の区分を閲覧の記録とする。控え・台帳には消費の対象と別の項目で書く | 最終評価の許可の下の読み取りで、品質確認の閲覧ではないため | 19.14 |
| C1-18 | 規則 3 の「丸めは最終的な `Money` への換算時に 1 回だけ」を、今の `Money`（丸めない）のまま途中で丸めの段を足さない意味に読む | 今の実装の `Money` の規則を変えない | 19.6 |
| C1-19 | USDCHF の 1 本目の脚（USDCHF の逆数）も、執行足・参照価格を流用せず第19.4節の規則で別に引く | 脚の規則を 1 つにする | 19.3 |
| C1-20 | 換算の検査の順（経路 → 脚の観測 → ずれ → 古さ）と、最初に当たった理由を記録すること | 理由を一意にする | 19.5 |
| C1-21 | pip で写した値が価格の刻みの整数倍でなければ、丸めずに止める | 値を黙って変えない | 19.11 |
| C1-22 | 最終検証の順による窓の消滅: `CONSUMED` の週は換算にも読まない（ADR-0038 第8項の 1。第19.14節）ので、USDJPY の候補が先に最終検証してある期間の USDJPY を消費すると、その期間は円以外の候補の窓の抜けになり、窓が無くなれば円以外の候補は最終検証できない（`WINDOW_HAS_MISSING_WEEK` などで消費の前に止まる）。**設計は変えず、扱いは「人間が最終検証の順を決める」**（候補が複数あるときの審査の順・申請の順は人間が決める。D09 §9.10.10） | 順序依存を黙って残さない（設計適合レビューの P2）。換算用の読み取りは消費しない（決定 (21)）が、消費された週は読まない（(24) の同じ許可のやり直しを除く） | 19.14 |

**v1.21 案の仮置き**（決定 (28) の追補で置いた暫定の前提。番号は C3-1 から）:

| 番号 | 仮置き | 理由 | 節 |
|---|---|---|---|
| C3-1 | 記録のずれ `ConversionPath.skew` は実際の差のまま残し、休場を除いたずれは各脚の観測時刻とカレンダーから導く | 古さの仮置き C1-7 と同じ作り方。型とエンコードを変えず、恒等換算の run の判断履歴を変えない | 19.5 |
| C3-2 | ずれの超過の理由の長さ（`ConversionUnavailable.length`・理由の文）は休場を除いたずれ | 判定に使った値を書く。古さの超過と同じ | 19.5 |
| C3-3 | 終了条件 G1 の (2) の「C1 の一覧の件数」を、CT-30 を含めた 30 件と読む | 追補の受入テストも同じ一覧で数える | 19.16 |

**v1.22 案の仮置き**（決定 (31) の追補で置いた暫定の前提。番号は C4-1 から。人間が merge で決める）:

| 番号 | 仮置き | 理由 | 節 |
|---|---|---|---|
| C4-1 | 「取引の通貨ペア」は換算を要する建玉・注文・約定の通貨ペアで、今の run（執行系列が 1 つ）では執行系列の通貨ペアとする | 換算が要るのはその通貨ペアの価格を口座通貨に直すときだけ。複数の銘柄の run（D10）で読み替えずに済む | 19.5 |
| C4-2 | 記録の有無は、執行の snapshot の取引の通貨ペアの 1 分足（`<通貨ペア>/1m/bid`）の「記録あり」の分で決める。その 1 分足を持たない run では (ii) を当てず、決定 (25) (a) の測り方のままとする | MT5 経路の 1 分ごとの区分（D03 §15.2）をそのまま使う。1 分足を持たない経路（HistData）の run は今 USDJPY だけで、換算を使わない（恒等換算） | 19.5 |
| C4-3 | 新しい古さは新しい列にせず、`at`・`observed_at`・run のカレンダー・執行の snapshot の 1 分足の記録から導く | 仮置き C1-7 と同じ作り方。型と正規化エンコードを変えず、恒等換算の run の判断履歴と回帰確認用のダイジェスト（第19.15節）を変えない | 19.5・19.7 |
| C4-4 | 記録票（D09 §10）に「取引の通貨ペアに記録の無い分を除いたことで換算できた件数」の欄を足さない【推奨】。件数は M1 のやり直しの記録で、価格を読まない道具で数えて書く（`docs/data/step7_mechanism_check/count_conversion_records.py` と同じ置き方） | 件数は判断履歴（表15 の `at`・`observed_at`）と snapshot から導ける。記録票に欄を足すと D09 §10 と D07 §19.2 の改訂と、記録票の識別の材料の判断が要る。足すなら別の要決定にする | 19.5 |
| C4-5 | 古さの超過の理由の長さ（`ConversionUnavailable.length`・理由の文）は、取引の通貨ペアに記録のある分だけを数えた古さ | 判定に使った値を書く（仮置き C3-2 と同じ） | 19.5 |
| C4-6 | 2 本の脚のずれ（規則 6）にも同じ (ii) を当てる【推奨】。当てないなら、ずれは決定 (28) (a) の測り方のままにし、CT-33 を除く | 当てないと、取引の通貨ペア（USDCHF）が無記録で USDJPY だけが動く時間に、古さは上限内でもずれで換算不可になる。当てれば「ずれは古さを超えない」が保たれる。**当てたときの不利益**: USDCHF が長く無記録で USDJPY だけが動く間は、2 本の脚の実際の観測時刻が上限より離れていても換算でき、時刻の離れた 2 つの率を合成した円の率を使う（USDCHF の脚の古さは USDCHF の建玉の価格の古さと揃うが、合成した率には USDJPY の新しい観測も混ざる） | 19.5 |
| C4-7 | 終了条件 G1 の (2) の「C1 の一覧の件数」を、CT-31〜CT-33 を含めた 33 件（C4-6 を当てないなら 32 件）と読む | 追補の受入テストも同じ一覧で数える（仮置き C3-3 と同じ） | 19.16 |
| C4-8 | 換算のポリシーの版（`max_observation_skew` を持つファイルの版）を上げず、項目も足さない。測り方の変更はコードの版（run manifest のコードのダイジェスト）にだけ現れる | 値（15 分）は変わらない。版を上げたり項目を足したりすると、既存のすべての run の `ConfigDigest` が変わる（仮置き C1-6 の理由）。決定 (25)・(28) の測り方の変更でも版を上げていない | 19.5 |

**v1.23 案の仮置き**（決定 (32) の追補で置いた暫定の前提。番号は C5-1 から。人間が merge で決める）:

| 番号 | 仮置き | 理由 | 節 |
|---|---|---|---|
| C5-1 | 上限の項目を足さず、`max_observation_skew` の値を 30 分にする。ずれ（規則 6）の上限も同じ 30 分になる【推奨】。ずれだけ 15 分に残すなら、項目を分ける別の要決定にする | ずれは同じ処理点の古さを超えないので、同じ上限ならずれが古さより厳しくならない。ずれだけ 15 分なら、USDCHF の run が日曜の週の始まりにずれの超過で止まり、決定 (32) の趣旨と食い違う。不利益は 2 本の脚の離れを 30 分まで許すこと | 19.5 |
| C5-2 | 円以外の決済通貨の実験設定（M1 の EURUSD の 4 本）は版 2 のファイル（`<名前>_v2.yaml`、`version: 2`）を足して `PT30M` とし、版 1 のファイルは変えない | 同じ名前・同じ版で内容が違う記録票は検査 P3 で拒否される。版 1 は M1 の 1 回目・2 回目の記録票の照合と再現が読む（研究仮説 H2 の版 2 と同じ作り方） | 19.5 |
| C5-3 | 円の決済通貨の実験設定と、恒等換算の run の固定値テストの換算のポリシーは `PT15M`（15 分）のまま変えない。8 通貨の第 4 版の実験設定の値は V1 で決める | 恒等換算では上限が結果に効かない。値を変えると `ConfigDigest` と run の識別子が変わり、承認済みの記録の再現と回帰確認用のダイジェストの前提が変わる | 19.5 |
| C5-4 | 換算のポリシーの版参照の名前と版の番号（`conversion_v1`・1）は上げない。値の違いはダイジェストに現れる | 本書に版を上げる規定が無い（仮置き C4-8 と同じ扱い）。版参照のダイジェストは宣言から作るので、内容は区別される | 19.5 |
| C5-5 | 最終検証の段 2 の「15 分より長い無記録の区間の数」（仮置き C1-15、控えの項目名 `conversion_unrecorded_over_15m`）は変えない。30 分に合わせるかは円以外の候補の最終検証を使う前に決める | 表示だけで止める条件ではない。項目名と控えの形を変えると最終検証の記録の形が変わる | 19.5・19.14 |
| C5-6 | 終了条件 G1 の (2) の「C1 の一覧の件数」を、CT-34 を含めた 34 件（仮置き C4-6 を当てないなら 33 件）と読む | 追補の受入テストも同じ一覧で数える（仮置き C3-3・C4-7 と同じ） | 19.16 |

### 19.18 既存文書への改訂依頼・同じ PR で直す文書

| 宛先 | 内容 | 時期 |
|---|---|---|
| D07 | §7.1 に注記（決済通貨建ての額は `CostEntry.native` の中にだけ現れ、C8 の対象の列は円のまま）、§18.2 に実験設定のキー `conversion_snapshot`・`conversion_snapshots` の行 | 本 PR（D07 v2.17 案） |
| D13 | §8.2 の「換算は率 1 だけ」の行に、順 7 で解除される注記 | 本 PR（D13 v0.21 案） |
| D16 | §7.2 の行 5 の版 2、§10.3 の版 2 のファイルの形、§13 の受入テストの行 | 本 PR（D16 v0.4 案） |
| D08 | 第7節の対応表に第19.16節の CT-1〜CT-29 の行を足す | C2（D09 の行と同じく実装 PR で足す） |
| D08 | **v1.21 案**: 第7.5節に CT-30 の行（#83）を足す | v1.21 案の PR（設計と実装を 1 つの PR に入れる） |
| D08 | **v1.22 案**: 第7.5節に CT-31〜CT-33 の行を足す（CT-33 は仮置き C4-6 を当てるときだけ） | C4（v1.22 案の実装 PR） |
| D09 | **v1.22 案**: 改訂しない。記録票の列も、§17.8.3 の換算系列の行（欠けたら受付前の拒否か run の失敗）の扱いも変わらない（仮置き C4-4） | ― |
| D17 | **v1.22 案**: 第2.3節の換算レーンに、本追補の文書 PR・実装 PR C4・M1 のやり直しの行を足す | 本 PR（D17 v0.6 案） |
| D08 | **v1.23 案**: 第7.5節に CT-34 の行（#87）を足し、上限の値を書いた #61（CT-8）・#85（CT-32）・#86（CT-33）の行の値を 30 分・31 分に改める | 本 PR（D08 v1.24。設計と実装を 1 つの PR に入れる） |
| D17 | **v1.23 案**: 第2.3節の換算レーンに「C5（上限 30 分、決定 (32)）→ M1 の 3 回目」の行を足す | 本 PR（D17 v0.8 案） |
| D09 | 決定 (19) (c)・(21) (b)・(22) (a)・(23) (a) により、第19.14節の最終検証の run の換算を写す（(23) の §9.10.3 の 8・§9.10.8 の (3)・§10.2・§9.10.14 の換算の snapshot の行は本 PR の D09 v0.7 案で改訂済み）: §9.10.3（窓は執行の通貨ペアと換算用の読み取りの対象がどちらも `SEALED` の週で作る。換算用の読み取りの対象は消費の対象に入れない）、§9.10.4（行の種別 `CONVERSION_READ`。仮置き C1-16）、§9.10.5（控え・台帳の別の項目）、§9.10.8（P2F の (1)(2)）、§9.10.14（換算の snapshot と並びの行、カレンダーの確かめを換算の snapshot にも当てる）、§9.10.11（受入テストの行 CT-22〜CT-25・CT-27・CT-28）。本 PR では §9.10 の冒頭に、本節を指す注記だけを足した | 注記は本 PR。本文への写しは C2 の PR（本節の写しだけで規則を足さない） |
| ADR-0038 | 第8項の 1 に注記（2026-11-03）: 円以外の候補の最終検証で換算のためだけに読む USDJPY の封印の partition は消費に数えない（決定 (21) (b) の原文を写し、範囲を換算用の読み取りに限る） | 本 PR |
| D09 §17.8.3 | 換算系列の行（欠けたら受付前の拒否か run の失敗、その fold は判定できない）は本節と同じ扱いで、改訂は要らない | ― |

### 19.19 人間の決定（原文の記録欄）

司令塔が質問ツール（AskUserQuestion）で 1 件ずつ問い、scratchpad の `human_decisions_2026-11-02_step7.md` の「換算の設計 PR #132 の要決定」の節に保存した回答を、そのまま写す。原文が正本である。質問の (18)〜(20) は本節の (18)〜(20) に当たる。回答の行の「=」より後は、司令塔が選択肢の中身を書き添えたもので、原文のファイルにあるとおり写した。

> ## 換算の設計 PR #132 の要決定（2026-11-03、AskUserQuestion、逐語）
> ### (18) 換算の率をどの時間足から取るか（設計役の D17-16）
> 回答（逐語）: 「1 分足（推奨）」= (a)
> ### (19) 円以外の候補の最終検証での換算の扱い（設計役の D17-17）
> 選択肢: 「後続の設計に送り、それまでは止める（推奨）」/「審査の版 2 でも円以外を通さない」/「順 7 に含める」
> 回答（逐語）: 「順 7 に含める」= (c)（推奨以外）。司令塔の読み: 最終検証での換算（関所の下で USDJPY の封印データを換算に使う）の設計と実装を順 7 の換算レーンに加える。計画書 D17 の「順 7 は 2024 年以降に触れない」の文言を「封印データの読み取りは最終検証の関所の下に限る。順 7 の run は研究期間のみ」に改訂（D17 の改訂が要る）。封印データを順 7 で閲覧することは引き続き禁止。
> ### (20) 休場中に終わる run の末尾での古さの測り方（設計役の D17-18）
> 回答（逐語）: 「閉場の時刻から測る（推奨）」= (a): 末尾の時価評価では直前の閉場の時刻から古さを測る。上限 15 分は変えない。
> ### 安全弁の延長（PR #132、2026-11-03）
> 回答（逐語）: 「反映後に Codex 2 巡まで許可（推奨）」= 回答 18〜20 の反映後、Codex 最大 2 巡（P0/P1 0 の巡で終了）と設計適合レビュー 1 巡。

**この原文から本書に反映したこと**: 第19.4節（規則 2 の改訂。1 分足）、第19.5節（規則 9 の休場の中の読み方）、第19.6節・第19.9節の末尾の扱い、第19.13節の版 2 の最終検証の行、第19.14節（最終検証の run での換算の設計と、新しい要決定 (21)）、第19.16節の CT-15・CT-21〜CT-26、第19.17節の決定の列と仮置き C1-14・C1-15、第19.18節の D09 の行、第8.5.1節の規則 2・9 の行、冒頭の v1.20 案の説明。決定 (19) の帰結として D17 を v0.5 に改めた（D17 §0.5.4）。安全弁の延長は本 PR のレビューの回数の許可で、本文には反映しない。

**追加の決定（2026-11-03。同じ節に保存された質問 (21)・(22) の原文）**:

> ### (21) 最終検証で換算のために読む USDJPY の封印データを消費済みに数えるか（設計役の D17-19）
> 選択肢: 「数える（推奨）」/「読むが消費しない（要 ADR 改訂）」/「読んだ 1 分足とその組だけ消費（要 R2-2 改訂）」
> 回答（逐語）: 「読むが消費しない（要 ADR 改訂）」= (b)（推奨以外）。司令塔の読み: 換算用の読み取りは消費に数えない。決定記録 ADR-0038 の改訂（追補）が要る。閲覧記録・消費の記録には「換算用の読み取り」として別区分で残す（人間の読みを超えないよう、区分の形は設計役が候補を出す）。
> ### (22) 最終検証での換算 snapshot のカレンダー照合（設計適合レビュー P1）
> 選択肢: 「研究側は版 1 と照合し、版 1・2 の一致確認も当てる（推奨）」/「最終検証は封印の USDJPY（版 2）だけから換算」/「研究側の USDJPY を版 2 で受け入れ直す」
> 回答（逐語）: 「研究側は版 1 と照合し、版 1・2 の一致確認も当てる（推奨）」= (a): D09 §9.10.14 の確かめを換算 snapshot にも同じ形で当てる。D06 §19.2 の照合の行 4 の文言を直す。既決の改訂は不要。

**この原文から本書に反映したこと（追加）**: (21) は第19.14節（判断の記録、窓・状態・消費への当て方、記録の区分の仮置き C1-16・C1-17）、第19.16節の CT-23・CT-24、第19.17節の (21) の決定の列、第19.18節の D09・ADR-0038 の行、ADR-0038 第8項の 1 の注記、D09 §9.10 の冒頭の注記。(22) は第19.2節の照合の行 4 と第19.14節の研究期間の側の照合。

**追加の決定 2（2026-11-03。同じ節に保存された質問 (23) の原文）**:

> ### (23) 最終検証で研究側の換算 snapshot を読むことと D09 の許可集合の食い違い（設計適合レビュー P1）
> 選択肢: 「記録票に換算 snapshot も載せ、D09 を改訂（推奨）」/「最終検証は封印の USDJPY だけから換算」/「後続の設計に送る」
> 回答（逐語）: 「記録票に換算 snapshot も載せ、D09 を改訂（推奨）」= (a): 実験の記録票に換算 snapshot の識別子を含め、D09 §9.10.3 の 8 と §9.10.8 (3) を「記録票の snapshot（取引通貨と換算）」に広げる。同じ PR #132 で D09 を改訂。

**この原文から本書と他の文書に反映したこと（追加 2）**: 第19.14節の P2F の箇条、第19.16節の CT-27、第19.17節の (23) の行、第19.18節の D09 の行。D09 v0.7 案（第9.10.3節の 8、第9.10.8節の (3)、第9.10.14節の換算の snapshot の行、第10.2節、第16.6節）と D07 §19.2 の記録票の行。

**番号について**: 本節の (18)〜(25) は司令塔の通し番号である。起草時に本書で使った番号 D17-16〜D17-19 は、受入れの文書 A1（PR #131）の D17-16 と重なるので、本書・D07・D09・D13・D16・D17・ADR-0038 の本文では (18)〜(21) に改めた。原文の引用の中の「設計役の D17-16」などは原文のまま残す。

**追加の決定 3（2026-11-03。同じ節に保存された質問 (24) の原文）**:

> ### (24) やり直し待ちの間に換算用の週を他の候補が消費したときの扱い
> 選択肢: 「同じ許可のやり直しなら読める（推奨）」/「やり直さずに閉じる」/「やり直し待ちの間はその週を他の候補が消費できないよう止める」
> 回答（逐語）: 「同じ許可のやり直しなら読める（推奨）」= (a): ADR-0038 の注記に例外を 1 文足す。

**この原文から反映したこと（追加 3）**: 第19.14節の「やり直し」の箇条、第19.16節の CT-28、第19.17節の (24) の行、ADR-0038 第8項の 1 の 2026-11-03 の注記の (ii) の例外の 1 文。

**追加の決定 4（2026-11-03。同じ節に保存された質問 (25) の原文）**:

> ### (25) 週明けの最初の処理点での換算の率の古さ（設計適合レビュー P1）
> 選択肢: 「休場をまたぐときは常に閉場時刻から測る（推奨）」/「週明けは新しい USDJPY の足を待ってから処理」/「週明けの最初の処理点だけ上限を外す」
> 回答（逐語）: 「休場をまたぐときは常に閉場時刻から測る（推奨）」= (a): 決定 20 を一般化。直前の閉場から新しい USDJPY の足が来るまでの間は、古さを休場の時間を除いて測る。週明けも末尾も同じ規則。上限 15 分は変えない。

**この原文から反映したこと（追加 4）**: 第8.5.1節と第19.5節の規則 9（古さは休場の時間を除いて測る。決定 (20) はこれに統合）、第19.5節の決定の箇条、第19.6節の休場をまたぐ処理点の箇条、第19.9節・第19.14節の当てはめ、第19.16節の CT-29、第19.17節の (25) の行。

**追加の決定 5（2026-11-04。v1.21 案。保存先は同じファイルの「換算の実装 PR #137（C2）の要決定」の節と、A3b の質問の後の (28) の節）**:

> ### (27) 2 本脚（USDCHF）のずれを休場をまたいでも壁時計で測るか
> 選択肢: 「今回は現状のまま、機構確認前に設計で決める（推奨）」/「今直す: ずれも休場を除いて測る」
> 回答（逐語）: 「今回は現状のまま、機構確認前に設計で決める（推奨）」
> 司令塔の読み: PR #137 は設計どおり。機構確認（M1）の前に D06 §19.5 の追補で「ずれも休場を除いて測るか」を要決定として扱う（記録: 順 7 の残作業）。
>
> ### (28) 2 本脚（USDCHF）のずれの測り方（D06 §19.5 の追補、機構確認の前）
> 選択肢: 「ずれも休場を除いて測る（推奨）」/「壁時計のまま」/「ずれの上限を別の値にする」
> 回答（逐語）: 「ずれも休場を除いて測る（推奨）」
> 司令塔の読み: 決定 25 と同じ考え方を「ずれ」にも当てる。D06 §19.5 の追補（設計）と実装の修正を 1 つの小さな PR で。上限 15 分は不変。

保存されている質問の形は、見出しの行（質問の要旨）と選択肢と回答である（質問の本文は見出しの行として保存されている）。(27) は (28) を問う理由になった記録として写した。

**この原文から反映したこと（追加 5）**: 冒頭の v1.21 案の説明、第8.5.1節の規則 6 の行の末尾、第19節の短い名前の表のずれの行、第19.1節の規則 5・6 の行、第19.5節の決定 (28) の段落、第19.16節の CT-30、第19.17節の (28) の行と仮置き C3-1〜C3-3、第19.18節の D08 の行。実装は `odyssey_fx.backtest.portfolio.conversion`（`session_skew` と `require_usable`）。

**追加の決定 6（2026-11-04。v1.22 案。保存先は scratchpad の `human_decisions_2026-11-02_step7.md` の「2026-11-04 M1（EURUSD 機構確認）作業役の最終報告」と「設計役の報告: 規則 9（換算の古さ）の見直し案」の節。質問の全文は司令塔が設計役へ渡した逐語）**:

> - 決定 29（2026-11-04、逐語）: 質問「換算の古さの規則（D06 §19.5 規則 9）をどう扱いますか？」→ 回答「設計役が規則 9 の見直し案を作り、人間が決めてから M1 をやり直す（推奨）」
> - 決定 30（2026-11-04、逐語）: 質問「照合の道具が USDJPY を固定で持っているため判定 4 は未判定のまま。この修正をどこで行いますか？」→ 回答「M1 をやり直す PR で直す（推奨）」
>
> 人間の決定 31（2026-11-04、逐語）:
> 質問「換算の古さの規則（D06 §19.5 規則 9）の見直し。調べた結果: USDJPY の無記録区間（15 分以上、休場除く）は標準 61・候補 71。その大半は EURUSD も同時に無記録（市場全体が静かな時間）ですが、今の実装は EURUSD が無記録でも 15 分ごとに建玉の時価評価を行い、そこで換算が古いと止まります。どの案にしますか？」
> → 回答「取引する通貨ペアにも記録が無い時間は、古さに数えない（推奨）」

保存先のファイルでは決定 31 の質問の後半が「…」で省かれている。上の質問の全文は、司令塔が設計役に渡した逐語である。(29) は (31) を問う理由になった記録として、(30) は D17 §2.5 の M1 のやり直しの行の出典として写した。

**質問の前に設計役が調べた件数の要点**（研究期間の承認済みの snapshot 4 個（USDJPY 標準 `ecaaf53f…`・候補 `f5214ed8…`、EURUSD 標準 `4e6eb8d4…`・候補 `9c03bc12…`）の受入れの検査報告 `integrity_report.json` の 1 分足の無記録の区間（`UNRECORDED_MINUTES`。区間と分数だけ）を読んだ。価格・成績・封印データは読んでいない。休場だけをはさんで接する区間は 1 つにまとめ、長さは休場を除いた分数。数えた道具は版管理の外）:

| 項目 | USDJPY 標準の組 | USDJPY 候補の組 |
|---|---|---|
| 15 分以上の無記録の区間（15 分ちょうどでも古さは 16 分になりうるので「以上」で数えた） | 61 | 71 |
| うち 16 分以上 / 30 分以上 / 60 分以上 / 120 分以上 | 55 / 27 / 17 / 4 | 65 / 37 / 27 / 4 |
| 最長 | 1,445 分（2022-12-23 の 21:55Z から） | 同じ |
| 年別（15 分以上） | 2017 年 40、2018 年 6、2019 年 8、2020 年 2、2021 年 3、2022 年 2、2023 年 0 | 2017 年 40、2018 年 6、2019 年 7、2020 年 6、2021 年 6、2022 年 5、2023 年 1 |
| 長さの内訳 | 15〜32 分 42（主に NY 17 時（20:45〜21:15Z）の前後）、58〜89 分 15（主に夏時間の切り替えの週の金曜の閉場の前・日曜の開場の後）、6〜24 時間 4（2017-12-25、2018-12-24、2018-12-31、2022-12-23） | 15〜32 分 42、58〜89 分 25、6〜24 時間 4（同じ 4 区間） |
| 時刻の分類（始まりの時刻だけによる仮定付きの分類） | 日曜の開場 9、NY 17 時の前後（20:00〜22:10Z） 45、その他 7 | 12、47、12 |
| 同じ区間に EURUSD も無記録だった分（全体 / 一部 / なし） | 33 / 26 / 2 | 44 / 25 / 2 |
| USDJPY が無記録で EURUSD に記録のある分が 15 分以上の区間（決定 (31) の下で止まりうる区間の目安） | 3（ほかに 14 分の 1 区間） | 3（ほかに 14 分の 1 区間） |

- EURUSD 自身の 15 分以上の無記録の区間は標準の組 61・候補の組 73 で、長さの分布は USDJPY とほぼ同じ（6〜24 時間の 4 区間も同じ日）。
- M1 の報告の「15 分超が 57・67」とは数え方が違う（M1 は休場をはさむ区間をまとめず、時刻の分類も別）。どちらも目安で、厳密な上限ではない。

**この原文から反映したこと（追加 6）**: 冒頭の v1.22 案の説明、第8.5.1節の規則 9 の行の末尾、第19節の短い名前の表の古さの行、第19.1節の規則 5・6 の行、第19.5節の規則 9 の行の末尾と決定 (31) の段落と「事前に件数を数える方法」の箇条、第19.6節・第19.7節・第19.9節・第19.14節の当てはめ、第19.16節の CT-31〜CT-33、第19.17節の (31) の行と仮置き C4-1〜C4-8、第19.18節の D08・D09・D17 の行。実装は C4（`odyssey_fx.backtest.portfolio.conversion` の `session_staleness` と、仮置き C4-6 を当てるなら `session_skew`）。

**追加の決定 7（2026-11-05。v1.23 案。保存先は司令塔が設計役＋実装役へ渡した指示書の「人間の決定 32（2026-11-05、逐語）」の節）**:

> 質問「戦略 A の停止の扱い。新しい測り方でも 15 分を超える区間は研究期間に各組 3 つだけ（すべて日曜の週始まり、長さ 16〜19 分、最大 19 分）。このままでは週末をまたいで建玉を持つ戦略がそこで止まります。どうしますか？」→ 回答「上限を 30 分に延ばす（推奨）」
> 提示した案の説明: 決定「古さにも上限」の値だけ変える（根拠「執行足 1 本分」→「2 本分」）。止め方・測り方はそのまま。

**根拠の記録**（指示書の「根拠の記録（価格なし）」をそのまま写す。M1 の記録と、受入れの検査報告の時刻と分数だけで、価格・成績・封印データは読んでいない）:

> - M1 2 回目（PR #143、main に merge 済み）: 戦略 A が 2020-10-25（日曜の週始まり）で規則どおり停止。
> - 調査（検査報告の時刻と分数のみ）: 新しい測り方で 15 分超は各組 3 区間。2020-10-25 標準 18 分/候補 18 分、2021-07-18 両組 16 分、2021-09-26 両組 16 分。README の数え方（処理点まで）では最大 19 分。

質問文の「決定『古さにも上限』」は D17-3b (a)（D17 の質問 (3b) の回答「古さにも上限（推奨）」。D17 §0.5.1 の原文）を指す。本追補はその決定の値だけを変え、D17 §0.5.1 の原文は書き換えない。

**この原文から反映したこと（追加 7）**: 冒頭の v1.23 案の説明、第8.5.1節の規則 6・9 の行の末尾、第19節の短い名前の表の古さの行、第19.1節の D17-3b (a) の行と規則 5・6 の行、第19.5節の規則 9 の行と箇条の末尾と決定 (32) の段落、第19.16節の CT-34、第19.17節の (32) の行と仮置き C5-1〜C5-6、第19.18節の D08・D17 の行。実装は実験設定の版 2 の 4 本（`configs/experiments/strategy_{a,b}_eurusd_mt5_{standard,candidate}_v2.yaml`）とテストで、`odyssey_fx` のコードは変えていない（上限の値は実験設定から読む）。

## 20. スワップの計上（v1.24 案。D29 実装 PR 3。2026-12-01）

本節は、スワップ（swap / rollover。日をまたいで建玉を持つと生じる 2 通貨の金利差の受け払い）を計上する run の規則を、スワップの計上の設計 [D29](D29_swap_accrual_design.md)（v1.3 案）の決定のとおりに本書へ写したものである。**正本は D29**（第4節 付け方の規則・第5節 記録と評価）で、本節は D29 §12 の改訂依頼の D06 の行の分だけを書く。決定記録は [ADR-0047](../decisions/0047-swap-accrual-revising-adr-0029.md)（ADR-0029 の改訂）。

### 20.1 範囲と、計上しない run を変えないこと

- **計上するのは、run の設定が値の版の参照（`RunConfig.swap_table_ref`）を持つ run だけ**である（D29 §3.6、仮置き 10【決定】）。値の版は、取り込みの道具（`tools/ops/swap_ingest/`）が作り人間が承認した、日付 × 通貨ペア × 向き（買い・売り）ごとの値（1 万通貨あたり・決済通貨建て）の表である。
- 計上しない run（今までのすべての run）は、識別子（`ConfigDigest`・`RunId`）・判断履歴の表 1〜22・`result.json`・run manifest・フェーズ集合（15 件）のどれも変わらない（D29 §7.4）。方法は、値の版の参照を `None` のとき `ConfigDigest` の材料に入れないこと（第9.3節の注記）、表23 を計上する run だけが書くこと（第20.6節）、処理点と採番を計上する run の付与のときだけ増やすことの 3 つ。
- 研究ポリシーの第 6 版・採用審査の規則の版 3・評価の側（取引の記録の `swap_total`・注記・診断・レポート・評価 manifest）・封印の部分（2024 年以降）の値の取り込みは、D29 の実装 PR 4・PR 6・PR 2b に残る。

### 20.2 rank 0 の中の付与の手順（第4.2節・第18.5節。D29 §4.1・§4.4、D29-6【決定】）

- **日替わり**は、run の取引カレンダーの取引日の終わり（ニューヨーク 17 時）の列で、`trading_day_ends`（D07 §5.5 と同じ関数。`marketdata.domain.calendar` へ移した）が run 区間 `(start, end]` について返すもの。週末と取引日単位の休場は数えない。日替わり `r` の値の版の行の日付は、`r` のニューヨークの暦の日付（D29 §2.3 の K2）。
- エンジンは「付与を済ませた最後の日替わり」`R` を状態として持つ（run の始めは run の開始の時刻）。判断時点 `T` の rank 0（`EXECUTION_BAR_COMPLETE`）で次の順に行う。
  1. 完了した執行足 `[s, T)` がある判断時点: (1) 未処理で `r ≤ s` の日替わりについて、開いている建玉に付与する。(2) 保護水準の到達を解く（第7.3節。今のまま）。(3) 未処理で `s < r ≤ T` の日替わりについて、まだ開いている建玉に付与する（(2) で閉じた建玉は付けない）。
  2. 完了した執行足が無い判断時点（全分無記録の足の後・執行足の途中の再開・執行足の開始だけの判断時点）: 未処理で `r ≤ T` の日替わりについて、開いている建玉に付与する。
  3. 済ませたら `R` を進める。同じ日替わりは二度と付けない。
- 付与の対象は、約定の実行時刻で `入場 < r`（開いている建玉は `r` より後に閉じる）の建玉（仮置き 3【決定】）。入場がちょうど `r`（その足の始値）なら付けず、`r` より後に閉じる建玉（`r` に始まる足の中の決済など）には付ける。
- 処理点は付与 1 件ごとに `EXECUTION_BAR_COMPLETE` の処理点を 1 つ取る。フェーズ集合は変えない。

### 20.3 台帳と確定単位（第4.4節・第8.1節・第10.3節。D29 §4.5、D29-5【決定】）

- 付与の金額（口座通貨）は建玉の「付与の累計」に積み、**`balance` は変えない**。`equity` = `balance` ＋ 価格の含み損益 ＋ 開いている建玉の付与の累計。
- 決済の確定単位（決済約定・エンジン生成の即時決済）で、その建玉の付与の累計を確定損益に足して `balance` へ入れる。建玉の表（表11）の `realized` に入る。約定の表（表9）の列と費用の区分は変えない（仮置き 16【決定】）。
- run の末尾に残った建玉は、付与の累計を含めて時価評価し、`hypothetical_closed` と明細の `profit` にも含める。
- 受付の予約額 `C(Q)` にはスワップを入れない（仮置き 8【決定】）。

### 20.4 金額と換算（第8.5節。D29 §4.2・§4.3、仮置き 4〜7【決定】）

- 決済通貨建ての金額 = 数量 ÷ 10,000 × 値（買い建玉は買いの値、売り建玉は売りの値）。水曜の 3 日分などの日数は値に含まれているとみなし、日数を掛けない。丸めない。
- 口座通貨への換算は、付与の処理点の率で行い固定する（既存の換算の経路。円の通貨ペアは率 1）。古さとずれの規則は時価評価と同じで、換算できなければ run の失敗。値 0 の付与も同じ経路を通す。
- 換算が恒等でない付与には、根拠記録（表15）を 1 件残す（種別 `SWAP_ACCRUAL`。時価評価の根拠と同じく、恒等換算の付与では作らない）。

### 20.5 費用モデルと、計上の入力の検査（第7.6節。D29 §5.4）

- `swap_modeled` が `False` 以外なら構築で拒否していた 3 つの型（`CostModel`・`BacktestResult`・run manifest）の検査を、「**計上する run では値の版の参照が必ずあり、計上しない run では無い**」の検査に置き換えた。評価 manifest の検査の置き換えは D29 の実装 PR 4。
- `RunBacktest` は、設定の値の版の参照・費用モデルの `swap_modeled`・合成が渡した値の版（または読めなかったこと）が揃っていることを確かめ、揃っていなければ組み立ての誤りとして例外にする。

### 20.6 表23 スワップの付与（第9.2節・第18.10節。D29 §5.1、D29-7【決定】）

| # | `TraceTable` | 正本の型 | 主キー | 辿れる先 |
|---|---|---|---|---|
| 23 | `SWAP_ACCRUALS`（スワップの付与） | `SwapAccrualRow`（`backtest.trace.recorder`） | `(position_id, rollover_at)` | `position_id`（表11）、`conversion_evidence_id`（表15） |

- 列: 建玉 `position_id`、日替わりの時刻 `rollover_at`、向き `side`、数量 `quantity`、値の版の行の日付 `table_date`（`YYYY-MM-DD`）、値 `value`（1 万通貨あたり・決済通貨建て）、仮定付きの印 `assumed`（理由の列は持たない。仮置き 24【決定】）、決済通貨建ての金額 `amount_settlement_*`、口座通貨建ての金額 `amount_account_*`、処理点 `at_*`、換算の根拠 `conversion_evidence_id`（恒等換算なら空）。
- **計上する run だけが書き、`BacktestResult.trace_tables` にも計上する run だけが載せる**。計上しない run には空の表のファイルも作らない（表21・22 の「行が 0 でも書く」規則は当てない）。

### 20.7 run manifest と `BacktestResult`（第9.3節・第9.4節）

- run manifest: 入力の群（`config`）に `swap_table_ref`（値の版の識別子と研究の期間の部分のダイジェスト）を、計上する run だけ書く。`swap_modeled` は `swap_table_ref` の有無と一致する。
- `BacktestResult`: `swap_modeled` は計上する run で `True`。`swap_assumed_count`（仮定付きの値を使った付与の件数の合計）を計上する run だけが持ち、`result.json` にも計上する run だけ書く。

### 20.8 run の失敗（第10.4節・第10.6節。D29 §4.6）

計上する run は、次のときに `FAILED_DATA_ERROR`（理由は `DATA_ERROR`、詳細の項目名は `swap`。値は書かない）で止まる。架空の値で埋めない。

1. 2017-01〜2019-03 の日替わりの付与で、値の版の作り方が「未選択」のとき（D29 §4.6 の (1)、D29-3）。その期間の行が値の版にあっても使わない。
2. 値の版の最初の日より前の日替わりの付与（上の 1 に当たらないもの）。
3. 値の版の最後の日より後の日替わりの付与（D29-12【決定】。値の表を取り直してから走らせる）。
4. 値の版の期間の中なのに、その日付・通貨ペア・向きの行が無い（通貨ペアが値の版に無いなど）。
5. 付与の換算ができない（第20.4節）。
6. 参照する値の版が無い・承認前・中身が識別子と合わない（D29 §3.7）。このときは最初の判断時点の前に止まり、判断履歴の表は空になる。

値が無い日・0 の日は、値の版の中に付与 0 の行（仮定付き）として既にあるので、run は失敗せずに付与 0 を表23 に書く（D29-4【決定】。エンジンは埋めない）。

### 20.9 建玉の状態×出来事表（第8.3.1節）に足す列（D29 §4.7 を写した）

| 状態 ＼ 出来事 | A. 日替わり `r`（値の版に行あり。0 の行を含む） | B. 日替わり `r`（値の版の外・行なし） | C. `r = T` の足の中で保護水準に到達 | D. 決済の約定（確定単位） | E. run の末尾 | F. 計上しない run の日替わり |
|---|---|---|---|---|---|---|
| 生成前 | 変化なし（付与の対象が無い） | 変化なし | 到達しない（建玉が無い） | 到達しない | 変化なし | 変化なし |
| `OPEN` | 変化なし（`OPEN` のまま）: 付与の累計に積み、表23 に 1 行（0 の行は仮定付き） | → run の失敗（`FAILED_DATA_ERROR`。第20.8節） | → `CLOSED`（手順 1 の (2)）。`r` の付与はしない | → `CLOSED`。付与の累計を確定損益に足して `balance` へ | 変化なし: 未決済のまま付与の累計を含めて時価評価 | 変化なし（付与しない） |
| `CLOSED` | 変化なし（`r` は決済より後） | 変化なし（値を読まない） | 到達しない | 到達しない | 変化なし | 変化なし |

### 20.10 実装 PR 3 で置いた前提（仮置き。番号は S3-1 から。人間が merge で決める）

| # | 仮置き | 理由・影響 |
|---|---|---|
| S3-1 | 値の版の形と識別子の計算は `marketdata.domain.swap_table` に、承認済みの値の版を読む口は `marketdata.adapters.swap_table_store` に置く | D29-16 (a) が「PR 3 で `src/` へ移す」とし、置く層を決めていなかった。値の版は価格と同じく市場の取引条件のデータで、`backtest` は `marketdata.domain` だけを読める（契約 F6）。ファイルを読む口は adapters（契約 F1a により `backtest` からは読めず、合成（`app`）が使う） |
| S3-2 | 実験設定の項目と合成（`app`）の結線は足さない。計上する run は、`RunConfig.swap_table_ref` と値の版を直接渡す組み立て（試験）だけで作れる | 実験設定と研究ポリシーの比較の前提の照合（D29 §7.1 の C8）は PR 6 の範囲。PR 3 で実験設定の項目を足すと、第 6 版の前に実験ごとに計上を選べてしまう（D13 §6.6 の「実験ごとに有利な基準を選ぶ仕組みを作らない」）。既存の設定は 1 バイトも変わらない |
| S3-3 | 値の版の参照 `SwapTableRef` は、全体の識別子と研究の期間の部分のダイジェストの両方を持ち、両方が `ConfigDigest` の材料に入る | 第 6 版の照合（PR 6）が run manifest だけから研究の期間の部分を確かめられるようにする。後者は前者から決まるので、識別子の区別は変わらない |
| S3-4 | `CostModel.swap_modeled` は残し、値の版の参照の有無と一致しなければ `RunBacktest` が例外にする | D06 §3 の型表が `CostModel` に `swap_modeled` を持たせている。費用モデルの版で計上の有無も分かれる |
| S3-5 | 値の版が読めない run は、最初の判断時点の前に `FAILED_DATA_ERROR` で止まる（判断履歴の表は空） | D29 §4.6 の (4) は「run の失敗」とだけ書き、どの時点かを決めていない。能力検査の不合格（`FAILED_CAPABILITY`）にはしない（D29 の表記どおり `FAILED_DATA_ERROR`） |
| S3-6 | 値の版の最初の日より前の付与も、値を埋めずに失敗にする（2017-01〜2019-03 で作り方が未選択の付与は、行の有無によらず失敗。上の 1） | D29 §4.6 は (1)（未選択の期間）と (2)（最後の日より後）だけを挙げ、最初の日より前で未選択の期間でない日を書いていない。架空の値で埋めない考え方（D06 §10.4）に合わせた。v1.24 案の突き合わせで、(1) を値の版の最初の日に頼らず作り方の項目で判定するよう直した |
| S3-7 | 付与の対象の判定に、開いていることに加えて `入場の処理点の時刻 < r` を確かめる | D29 §4.1 の `入場 < r` を文字どおりに当てる守り。今の判断時点の進め方では、開いている建玉はいつも `r` より前に入場している |
| S3-8 | 手順 1 の (3) は `s < r ≤ T` をそのまま当てる（15 分より長い執行足で `r` が足の中にあっても、保護水準の判定の後に付与する） | D29 §4.4 は 15 分足を前提に「つまり `r = T`」と書いた。15 分足では同じ結果 |
| S3-9 | 画面の出力（`app/cli`）は変えない | D29 §5.4 の画面の表示は評価の側の表示とまとめて PR 4 で行う。計上しない run の表示「なし（ADR-0029）」は今と同じ |

### 20.11 試験（D08 の形式。人工データだけ）

- 意味論の試験（D29 §9.1 の S1〜S16）: `tests/unit/backtest/test_swap_accrual.py`（S1〜S14・S16 と、値の版が読めないとき）、`tests/unit/backtest/test_swap_accrual_mt5.py`（S15。MT5 経路の人工の 1 分足）。手計算は「同じ設定の計上しない run」との差で照らす。S8 の注記 `SWAP_ASSUMED_PERIOD` と取引の記録の `swap_assumed_count`、S16 の第 6 版の読込の照合は PR 4・PR 6 の試験。
- 記録と識別子: `tests/unit/backtest/test_swap_records.py`（`ConfigDigest`・`RunId`、表23 の列と型、保存と読み戻し、入力の検査）。
- 読む口: `tests/unit/marketdata/test_swap_table_store.py`（承認前・無い・識別子と合わない値の版を読まない。D29 §9.2 の後半）。
- 既存の再現が変わらないこと（D29 §9.3）: `tests/integration/app/test_mt5_run_identity.py` の固定値（`RunId`・結果のダイジェスト・判断履歴のダイジェスト）は変えずに通る。判断履歴のダイジェストは計上しない run が書く表（表1〜22）で取る。
- 形と識別子の計算を移す前後で同じ（D29-16 (a)）: `tests/unit/tools/test_swap_ingest_table.py` の固定値は変えずに通る。
