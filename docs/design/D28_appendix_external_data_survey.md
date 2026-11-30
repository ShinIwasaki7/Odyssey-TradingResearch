# D28 付録: 外部データの調査（写し）

本付録は「実際の取引に近づける目標の形（D28）」の付録で、外部データの調査役の記録（版管理の外の `external_data_survey.md`）の全文を写したものである。

**注記（設計役。2026-11-30。v0.2 で 3〜5 を直した）**:

1. 調査役は要約の道具（WebFetch。ページ本文を小型のモデルが要約して返す道具）ごしにページを読んだ。**利用条件の文言と数値は、設計に使う前に人間が原ページで見直す**（D28 §4.1、仮置き 12）。
2. 調査の日付は 2026-11-30。
3. 調査役は、OANDA 証券 東京サーバーの公開の CSV の**先頭の行（2026-11-27 の値）と末尾の行（2019-04-01）を読んだ**。調査の指示に 2024 年以降の期間の確認を入れたのは司令塔で、値は調査のファイルに残り、司令塔と、この付録を写した D28 v0.1 の設計役も読んだ。設計役は CSV そのものは開いていない。事実の全体と分類は D28 §4.2 に記録した（D28-10 の決定により「規則が決まる前の読み取り」）。
4. 写すとき、**2024 年以降の日付のスワップの個別の値を伏せた**（「値は省略」と書いた）。同じ扱いで、2024 年以降の日付のスプレッドの実績と約定の質の統計の値も伏せた（v0.1 の仮置き 9。v0.2 で D28-4 の決定「封印と同じ扱い」の対象の取引条件の値に当たるとして仮置きを外した）。伏せたのは 5 か所（A-1 の 1・1b の行、A-3 の売りと買いの非対称の行、B-1b、B-2）で、ほかの文と URL は変えていない。
5. 業者の決まり（付与の時刻・証拠金の倍率・数量の上限・手数料の有無・海外の管理手数料の年率など）は、日付ごとの値ではないので残した。これらを D28-4 の対象に入れるかは D28 の要決定 D28-11 で問う（入れると決まれば、2024 年以降の日付の決まりの記述を伏せる）。

---

## 調査の本文（写し。題: FX バックテストを実際の取引に近づけるための外部データの出どころ 調査）

調査日: 2026-11-30。公開ページを読むだけ（登録・ログイン・問い合わせなし）。
凡例: 無印＝ページを開いて確かめた事実。【推測】＝推測・一般知識。【未確認】＝確かめられなかった。
注意: 本調査の閲覧は WebFetch（ページ本文を小型モデルが要約して返す道具）経由。表の「該当箇所」は要約を介した引用で、原文との完全一致は保証しない。設計に使う前に、重要な条文は人間が原ページで見直すこと。
読んだ範囲の補足: OANDA 東京サーバーの CSV は約 226 万文字あり、先頭と末尾だけ読んだ（保存・全件取得はしていない）。

---

## A. スワップ（日をまたぐ保有の金利差の受け払い）の履歴

### A-1. 出どころ一覧

| # | 提供者 | URL | 何が取れるか | さかのぼれる期間 | 形式 | 取得に要るもの | 利用条件 | 単位 | 確からしさ |
|---|---|---|---|---|---|---|---|---|---|
| 1 | OANDA 証券（東京サーバー）スワップポイントカレンダー | https://www.oanda.jp/fx/ty3/swap | 通貨ペアごとの買い・売り、日ごと。東京サーバー（裁量・スタンダード共通） | ページ本文は「2020年5月2日以降」と記載。ただし CSV の末尾の行は 2019-04-01 だった（下記 A-2 参照） | ウェブの表＋CSV | 登録なし（公開ページ。ログイン不要で読めた） | 専用の利用規約は見つからず【未確認】 | 「0.1Lot（10,000通貨）単位」、決済通貨（通貨ペアの右側）建て。円建てではない（ページ記載。例: EUR/GBP の値はポンド建て。値は省略） | 高（発行元の公式。ただしカレンダーの値が MT5 の実際の受け払いと一致するかは【未確認】） |
| 1b | 同 CSV | https://storage.googleapis.com/oanda-prod-asne1-oj-jp-hp/downloads/swaps/Tokyo-mt4-and-mt5swaps.csv | 列は TradeDate, Symbol, SwapLong, SwapShort。約 40 ペアが 1 日ずつ並ぶ。ファイル名に mt4-and-mt5 とある | 最新 2026-11-27、末尾（最古側）で 2019-04-01 を確認（読んだのは先頭と末尾のみ。途中の抜けは【未確認】） | CSV（約 226 万文字） | 登録なし | 同上【未確認】 | ファイルには単位の記載なし。値の大きさ（AUD/JPY の買い・売り。値は省略）はページの「1 万通貨あたり」と整合する【推測】。一部の行は特別な値だった（値は省略。無効の日か実際の値かは不明）【未確認】 | 中〜高 |
| 2 | OANDA 証券（NY サーバー）スワップポイントカレンダー | https://www.oanda.jp/fx/ny4/swap | 買い・売り、日ごと | 期間の記載なし【未確認】。CSV のリンクもページ内で見つからず【未確認】 | ウェブの表 | 登録なし | 【未確認】 | 10,000 通貨あたり、円建て表示（ZAR/JPY と HKD/JPY のみ 10 万通貨）（ページ記載。東京サーバーのページと円建て・決済通貨建ての扱いが異なる点に注意） | 中 |
| 3 | OANDA 証券 マイページ（口座の持ち主の分） | https://help.oanda.jp/oanda/faq/show/228?site_domain=default ほか | 自分の口座で実際に受け払いされたスワップ（取引履歴のスワップ欄） | 口座の履歴の保存期間次第。MT4/MT5 の画面上の履歴は数か月で消える旨の説明あり（https://www.oanda.jp/trade/htdocs/pdf/how-to-read-transaction-histories.pdf、検索要約。原文は未精読）。帳票は PDF で最大 1 か月ごと、取引履歴は CSV で最大 1000 件（検索要約。確認は【未確認】） | PDF・CSV | 実口座（ログイン） | 自分の口座の記録 | 円（実際の受払額） | 高（実際の値）。ただし自分が持った期間・ペアだけ |
| 4 | OANDA（海外、v20 REST API）財務の年率 | https://developer.oanda.com/rest-live-v20/primitives-df/ | `Instrument.financing` に longRate / shortRate（小数の年率。5% は 0.05）と financingDaysOfWeek（どの曜日に何日分か） | 履歴の取得口は見つからず。現在値のみに見える。口座の銘柄一覧エンドポイントの例には financing の項目がなかった（https://developer.oanda.com/rest-live-v20/account-ep/） | API（要 API キー） | OANDA 海外口座（登録・口座が必要。デモ可かは【未確認】） | 【未確認】 | 年率（小数） | 高（仕様）／履歴は取れない可能性が高い【推測】 |
| 5 | OANDA（海外）ウェブの財務の表 | https://oanda.com/au-en/trading/financing-fees ほか（uk-en, ca-en, us-en, sg-en） | 「historic funding rates」を計算ページで見せるとの記載 | 期間・形式・ダウンロードの記載なし【未確認】 | ウェブ（計算ツール）【推測】 | 【未確認】（ツールの利用に口座が要るか不明） | 規約は別ページで未確認 | 年率 | 低〜中（記載のみ。中身は未確認） |
| 6 | IG 証券（日本） | https://www.ig.com/jp/forex/swap-point | 全通貨ペアのスワップ実績。日ごと・売り買い・付与日数 | ページの表は 2026 年 3〜11 月分。Excel の期間はページに記載なし【未確認】 | ウェブの表＋Excel | 登録なし | ページに利用条件の記載なし | 多くは 1 万通貨あたり（一部は別の数量。HUF/JPY など） | 中（OANDA の値ではない） |
| 7 | 楽天証券 FX | https://www.rakuten-sec.co.jp/web/fx/charm/swap_archive.html | 月ごとのスワップカレンダー PDF | 2013 年 2 月〜2023 年（ページの一覧）。2024 年以降の有無は【未確認】 | PDF（月 1 枚、A4 横。Excel から作成されたもの） | 登録なし | 記載なし【未確認】 | 記載なし【未確認】。PDF の中身は文字を読み取れず未確認 | 中（業者別の値） |
| 8 | 外為どっとコム | https://www.gaitame.com/service/fx/swap-cal.html | 「直近」と「月ごと」の切替表。買・売・付与日数 | 明記なし【未確認】 | ウェブの表（ダウンロードの記載なし） | 登録なし | 【未確認】 | 10Lot=1 万通貨あたり、円（クロス円以外は前営業日終値で円換算）。RUB/JPY・HUF/JPY は 10 万通貨 | 中 |
| 9 | くりっく 365（東京金融取引所） | 要約データ: https://www.tfx.co.jp/historical/fx/ ／ カレンダー: https://www.click365.jp/service/service03.html ／ 説明: https://www.click365.jp/service/service07.html | 取引所のヒストリカルデータに「スワップポイント」が含まれると記載。通貨ペアと期間を選び、画面表示または CSV ダウンロード | 2005-07-01 以降（上場日から。通貨ペアごとに上場日が違う）。1 回の照会は最長 1 年 | CSV（テキスト）／画面／日報は PDF・CSV | 登録なし（ページ上の操作で CSV） | tfx.co.jp の免責事項ページ（https://www.tfx.co.jp/disclaimer/）に「当サイトに関する著作権は…TFX にあります」「一部又は全部を無断で転用・複製することはできません」とある。データ個別の利用条件は記載なし【未確認】 | スワップポイントの単位（1 枚=1 万通貨あたりの円か等）はページ記載なし【未確認】。click365 のカレンダーページには金額はなく「スワップポイント日数」（0〜3）のみ | 高（取引所の公表）。ただし OANDA の値とは別物（取引所の値） |
| 10 | 第三者のまとめ（参考） | https://www.fxnav.net/swap-2023/ ほか | 比較サイトが各社の日次を収集したと称するもの | 年別【推測】 | ウェブ | 登録なし | 【未確認】 | 【未確認】 | 低（二次情報。中身は精読していない） |

### A-2. OANDA 証券（東京サーバー）の期間について（食い違い）
- カレンダーの本文は「2020年5月2日以降のデータがダウンロードできます」と書く（https://www.oanda.jp/fx/ty3/swap）。
- 実際の CSV を末尾まで読むと、最後の行は 2019-04-01（USD/TRY・USD/ZAR・ZAR/JPY）だった。ページの記載より古い日付が含まれている可能性がある。
- 2017〜2018 年は、この CSV では読んだ範囲で見つからなかった。研究期間 2017〜2023 年の前半はカバーされない【推測を含む。末尾しか読んでいないので、途中の日の欠けは未確認】。
- OANDA 証券は 2026 年に MT4／MT5 の証拠金算出方法を変えている（https://www.oanda.jp/info/1395）。東京サーバーのスワップが「MT5 の実際の値」と CSV で一致するかは別の確認が要る【未確認】。

### A-3. 付与の決まり（OANDA 証券）

| 項目 | 内容 | 根拠 URL |
|---|---|---|
| 付与の時刻 | 発生は NY 時間 17 時時点の保有に対して。取引口座への反映は表示日の NY 時間 17 時以降（日本時間: 米国標準時 7:00、夏時間 6:00） | https://www.oanda.jp/fx/ty3/swap ／ https://www.oanda.jp/indices/financing |
| 東京サーバー（MT5）の計上 | ロールオーバーした建玉に対し、日本時間 7 時（夏時間 6 時）に含み損益として計上、決済時に確定。NY サーバーは未決済でも確定損益 | https://help.oanda.jp/oanda/faq/show/810?site_domain=default 付近の検索結果（要約。原文の精読は【未確認】）／ https://www.oanda.jp/fx/ty3/about（「7:00 JST に…含み損益…決済時に確定」） |
| 3 倍の曜日 | 水曜日に土日分と合わせて 3 日分が付く（T+2 決済のため）。料率が 3 倍になるのではなく 3 日分。祝日や休場で日数は変則的（0 日の日もある） | https://help.oanda.jp/oanda/faq/show/1759?site_domain=default |
| 通貨ペアごとの違い | 3 倍デーは通貨ペアごとに違いうるとの説明（MT5 アプリで確認できる）。具体的な一覧は【未確認】 | 検索結果の要約（https://www.oanda.jp/lab-education/blog_mt5/android/terms_trade_android/ 付近。原文未精読） |
| 計算に使う価格 | NY クローズ時点の終値レート | https://help.oanda.jp/oanda/faq/show/1759?site_domain=default |
| 計算式（CFD の例） | 取引数量 × NY17 時の価格 × 年利 ÷ 360 × 付与日数 × 決済通貨の対円レート（株価指数 CFD のページ。FX の式そのものは未確認） | https://www.oanda.jp/indices/financing |
| 売りと買いの非対称 | 東京サーバーの CSV では買いと売りが別の値（例: AUD/CAD の買い・売り。値は省略）で、値は対称でない。通貨ペアによっては両方マイナスもありうる（海外の説明: 手数料に当たる上乗せを両側に不均等に配分し、平均すると公表の値になる） | CSV ／ https://www.oanda.com/ca-en/trading/financing-costs |
| 祝日 | 祝日・休場日は付与日数が変則になる。祝日の具体的な日付は公式カレンダーで見るよう案内 | https://help.oanda.jp/oanda/faq/show/1759?site_domain=default |

### A-4. MT5 の仕様とストラテジーテスター
| 項目 | 内容 | URL |
|---|---|---|
| 銘柄の仕様 | `SYMBOL_SWAP_MODE`（単位の方式。ポイント・通貨金額・年率など多数）、`SYMBOL_SWAP_LONG`／`SYMBOL_SWAP_SHORT`（値）、`SYMBOL_SWAP_ROLLOVER3DAYS`（3 倍の曜日）。値は「現在の値」で、履歴を取る関数は文書に見当たらない | https://www.mql5.com/en/docs/constants/environment_state/marketinfoconstants |
| テスターのスワップの扱い | 公式ヘルプ（testing・test_preparation）にスワップの扱いの記載はなかった。第三者の MQL5 の書き込みは、「テスターは銘柄仕様の現在値を期間全体に当てる」と述べる（公式の裏付けなし）。https://mql5.com/en/forum/364242 ほか。公式の確認は【未確認】 | https://www.metatrader5.com/en/terminal/help/algotrading/testing ／ https://www.metatrader5.com/en/terminal/help/algotrading/test_preparation |
| 備考 | 7 日分を課す・パーセント建てのスワップがレポートに出ない、という不具合報告が掲示板にある（二次情報） | https://www.mql5.com/en/forum/ 上の各スレッド（検索結果の要約） |

### A-5. OANDA 以外の海外業者
- Dukascopy: 夜間の方針のページ（https://www.dukascopy.com/swiss/english/forex/forex-trading-accounts/overnight/）。スワップは銀行間の夜間スワップに基づき、同社の上乗せが加わる。利用者の取引活動の割合で 3 段階（Premium 90% 超・Advanced 20% 超・Regular）の料率が変わる。ロールオーバーの時刻は GMT 21:00/22:00（米国夏時間で切替）。3 倍の曜日の記載なし。**スワップの履歴を公表しているかは記載なし**。利用者の画面の「Rollovers」レポートで自分の分は見られる。現在値の閲覧ページは掲示板でたどれるが（ https://www.dukascopy.com/plugins/fxMarketWatch/?overnight_policy 、掲示板の言及で、開いて確認はしていない【未確認】）、履歴は【未確認】。

### A-6. 金利から作る方法の材料
| 材料 | URL | 内容・期間 | 形式 | 利用条件 |
|---|---|---|---|---|
| BIS 政策金利データ | https://data.bis.org/topics/CBPOL | 40 超の経済、日次と月次。多くは 1980 年以降（1946 年からのものもある）。日・米・ユーロ圏・英・豪の収録は【未確認】 | 一括ダウンロードと API あり（ページ記載。形式は未確認） | 利用規約は https://data.bis.org/help/legal（未読）。BIS の一般規約（https://www.bis.org/terms_conditions.htm）では、非商用のダウンロード・再配布は可。BIS データポータルの統計は一般の「限定抜粋」の対象から除かれる、との記載 |
| FRED（米国連銀セントルイス） | https://fred.stlouisfed.org/docs/api/terms_of_use.html | SOFR（系列 ID: SOFR）、SONIA（IUDSOIA。1997 年〜。ALFRED のカテゴリページ https://alfred.stlouisfed.org/category?cid=34003）などを検索で確認。TONA・€STR の ID と開始日は【未確認】 | API／CSV | API の規約: 第三者の著作権の系列は個人利用を超える場合に権利者へ連絡が必要。キャッシュの可否の明記なし。API 利用時は所定の表示文が必要 |
| 各国中央銀行 | 日本銀行、FRB、ECB、BOE、RBA など | 各行の統計サイト。今回は個別には読んでいない【未確認】 | - | - |
| 外為どっとコムの政策金利一覧 | https://www.gaitame.com/（政策金利の推移のページ。具体的な URL は検索結果で確認できず） | 【未確認】 | - | - |
| tom-next（トムネ。翌日物のフォワードポイント）の履歴 | 公開の無料の出どころは見つからず | Bloomberg・LSEG 等の有料データ【推測】。今回の検索では確認できなかった | - | - |
| 理論スワップの式 | 公開の説明としては OANDA の海外ページの式: FX は「数量 × 年率 ÷ 365」（https://www.oanda.com/ca-en/trading/financing-costs）、MT5 の年率方式は「360 日」（https://www.mql5.com/en/docs/constants/environment_state/marketinfoconstants の `INTEREST_CURRENT`/`INTEREST_OPEN`）。金利差から作る式そのものは各社の説明の合成で、本調査では一次文書を未確認 | | |
| 業者の上乗せ（マークアップ）の大きさ | OANDA 海外: 管理手数料（admin fee）が年率で通貨ペアの種別ごとに平均 1.00%（TRY は 4.00%、CZK・HUF・SAR・THB・ZAR は 2.00%）。両側に不均等に配分されうる（https://www.oanda.com/ca-en/trading/financing-costs）。OANDA 証券（日本）の上乗せは公開の説明を見つけられず【未確認】。くりっく 365 は買い・売り同値という説明（証券会社の記載。https://www.click365.jp/service/service07.html は「実際の値は金利差と異なり、逆転もありうる」と説明） | |

### A の確かめられなかった点
1. OANDA 証券の東京サーバー CSV の途中の日の欠け、2019-04-01 より前の有無、および値の単位の明記（CSV 自体には単位の記載がない）。
2. カレンダーの値が MT5 の実際の受払額（口座に記録される額）と一致するか。
3. OANDA 証券のスワップの利用条件（保存・再配布・自動取得）。専用の規約は見つからなかった。
4. OANDA 証券（NY サーバー）の過去期間と CSV の有無。
5. OANDA 海外の v20 API に財務の年率の履歴を返す口があるか（見つからなかった）。ウェブの「historic funding rates」の期間・形式。
6. 3 倍デーの通貨ペアごとの違いの一覧（OANDA 証券）、祝日の日付ごとの付与日数。
7. MT5 ストラテジーテスターがスワップに現在値を使うことの公式文書での裏付け。
8. Dukascopy のスワップ履歴の公開有無。
9. tom-next の履歴の無料の出どころ、TONA・€STR の FRED の ID と開始日。
10. くりっく 365 のスワップの単位とデータ別の利用条件。
11. 外為どっとコム・GMO クリック証券・みんなのFX・SBI FXトレード・セントラル短資 FX のスワップ履歴の公開範囲（外為どっとコム以外は専用ページに到達できず）。

---

## B. 実際の取引に近づけるためのほかの外部データ

| # | 項目 | 出どころ・要点 | URL | 確からしさ・注意 |
|---|---|---|---|---|
| B-1a | MT5 の足の `spread` の意味 | 公式の MqlRates の説明は「int spread; // Spread」のみ。掲示板では、モデレーターが「M1 の足では足の最小スプレッド（過去は最大だった）」と述べ、上位の足では M1 の最大という観測も出ているが「未確認」と本人が述べる。別の参加者は「最小ではない別のもの」と書く。MetaQuotes 公式の説明はなし | https://www.mql5.com/en/docs/constants/structures/mqlrates ／ https://mql5.com/en/forum/266519 | 公式は未確認。単位は MT5 のポイント（掲示板）。本物の売り買い差は tick（CopyTicks）で取る、という掲示板の助言あり |
| B-1b | OANDA 証券が公表するスプレッドの実績 | 8 ペア（USD/JPY・EUR/USD・EUR/JPY・AUD/JPY・GBP/USD・GBP/JPY・AUD/USD・ZAR/JPY）の範囲（例: 東京裁量プラン MT5 の USD/JPY の範囲。値は省略）と配信率。測定は日本時間 9:00〜翌 4:00 の 1 区間のみ。時間帯別・平均・過去分は載っていない。期間は 2026-11-16〜20 の 1 週間 | https://www.oanda.jp/fx/spread/ | 過去のスプレッドの履歴は公表されていない。「原則固定」の定義も記載なし |
| B-1c | Dukascopy の tick（bid/ask） | 検索の要約では、無料の履歴データ取得ツールで bid/ask・出来高、.csv/.hst、tick からの時間枠。日別の .bi5（LZMA 圧縮バイナリ）。**公式の履歴ページ本文は取得できず**、開始日・利用規約は未確認 | https://www.dukascopy.com/wiki/en/development/data-export/ ／ https://www.dukascopy.com/wiki/en/development/strategy-api/historical-data/history-ticks/ ／ https://www.dukascopy.com/swiss/english/marketwatch/historical/ | 【未確認】多数。OANDA の約定とは別の流動性の価格 |
| B-1d | 早朝（NY17 時前後）・指標時刻のスプレッド拡大 | OANDA 証券が一般的な注意として「相場急変時にスプレッドが拡大する」と記載（https://www.oanda.jp/fx/ty3/swap の注意書き）。時間帯別の実績の公表は見つからず | | 【未確認】 |
| B-2 | 約定の質（スリッページ・約定の速さ） | OANDA 証券（東京サーバー）が毎週更新で公表: 約定スピードと、スリッページ（有利／不利の別）。新規の成行注文の約定率、スリッページなしの割合、新規の逆指値の不利側の割合、約定の速さの割合の記載あり（2026 年 11 月第 3 週。検索要約。値は省略）。**集計対象期間と過去分の閲覧は記載なし**。1 秒に 5 件を超える注文の拒否は集計対象外 | https://www.oanda.jp/lab-education/infradata/ ／ https://widget.oanda.jp/infrastructure-data/slippage | 履歴としての長期の蓄積は【未確認】 |
| B-3 | 手数料 | OANDA 証券（東京サーバー）の FX 取引手数料は ¥0（口座開設・維持も無料）。MT5 の裁量プラン・スタンダードプランとも無料（検索要約: https://help.oanda.jp/oanda/faq/show/907?site_domain=default 付近）。一部コースで手数料が発生するとの注意書きもある（Core＋手数料型。海外向けの説明） | https://www.oanda.jp/fx/ty3/about | 日本の MT5 でコース別の手数料の有無は上記ページの範囲では無料。他のコースは【未確認】 |
| B-4 | 証拠金・強制決済 | 個人は最大 25 倍（証拠金率 4%）、法人は 50 倍→2026 年 5 月から 25 倍（https://www.oanda.jp/info/1398 の検索要約）。ロスカットは証拠金維持率 100% 以下で、損失の大きい建玉から成行で決済。マージンコールなし。東京サーバー MT5 は証拠金率の変更なしで、日次の時価計算に変更（2026 年 6 月）。東京サーバー MT4 だけ一律 10% | https://www.oanda.jp/fx/ty3/about ／ https://www.oanda.jp/info/1395 | 通貨ペアごとの証拠金率の履歴の一覧は見つからず【未確認】。過去のお知らせ（2016-12 の変更: https://www.oanda.jp/info/402 など）を積み上げれば手作業で復元できる【推測】 |
| B-5 | 取引時間・メンテナンス・週末 | 東京サーバー主要ペア: 月 7:05〜土 6:59（米国標準時。夏時間は 1 時間早い）。メンテナンス: 火〜金 6:59〜7:05（夏時間 5:59〜6:05）、NZD 絡みは別の追加枠。2026-06-08 から MT5 のメンテナンスは標準時 6:55〜7:05 に変更（https://www.oanda.jp/info/1395）。両ページで分が食い違う（6:59 と 6:55） | https://www.oanda.jp/fx/ty3/about ／ https://www.oanda.jp/info/1395 | どちらが現在の正か【未確認】。2017〜2023 年当時の時間は別途確認が要る |
| B-6 | 最小数量・刻み・注文の上限 | 最小 1,000 通貨・1,000 通貨刻み（MXN/JPY・CNH/JPY は 10,000）。1 回の最大 100 万通貨（MT4 サブ口座の一部は 300 万）。最大建玉は USD 3,000 万相当で停止。1 秒に 5 件まで（裁量プランの成行は 1 秒 1 件） | https://www.oanda.jp/fx/ty3/about | MT5 のロットとの換算（0.01 ロット＝1,000 通貨）は【推測】 |

### B の確かめられなかった点
1. MT5 の足の `spread` が最小・最大・最後のどれか（公式文書での定義）。
2. OANDA 証券の時間帯別・過去のスプレッドの統計（公表されていない可能性が高い）。
3. Dukascopy の tick の開始日・利用条件・登録の要否。
4. 約定の質の統計の過去分と、約定拒否の統計。
5. 通貨ペアごとの証拠金率の履歴の一覧。
6. MT5 のメンテナンスの正確な分と、2017〜2023 年当時の値。
7. OANDA 証券の取引説明書（https://www.oanda.jp/pdf/transaction/derivative_manual.pdf、2026-09-10 版）は本文を読み取れず、手数料・証拠金・スワップの式の確認は未了。

---

## C. ほかのバックテストの道具のモデル化

| 道具 | スワップ | スプレッド | スリッページ・手数料 | 公式文書 URL |
|---|---|---|---|---|
| MT5 ストラテジーテスター | 公式ヘルプにスワップの扱いの記載なし。第三者の記載は「現在の銘柄仕様の値を全期間に当てる」。「math-only」モードでは計算を行わない | 公式ヘルプのページでスプレッドの方式の記載は見つからず（テスター設定ページは 404 で未読）。履歴の足と tick に入っている値を使う【推測】 | 約定の遅延（固定・測定した ping に基づく）と再提示を設定可。手数料は設定で指定（即時・日次・月次、数量基準・回転基準など） | https://www.metatrader5.com/en/terminal/help/algotrading/testing ／ https://www.metatrader5.com/en/terminal/help/algotrading/test_preparation |
| QuantConnect（LEAN） | OANDA の証券会社モデルは NullMarginInterestRateModel（金利なし）。FX のロールオーバー金利は組み込まれておらず、自前で金利データから計算する、というスタッフの返答（フォーラム。古い）。マージン金利モデルのページに FX・スワップの記載なし | OANDA のスプレッド型データを使うので、スプレッド価格を反映 | 即時約定（ImmediateFillModel）、スリッページなし（NullSlippageModel）、手数料はゼロ固定（ConstantFeeModel）。Core＋手数料型は自前のモデルで近似するよう案内 | https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/brokerages/supported-models/oanda ／ https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/margin-interest-rate/key-concepts ／ https://www.quantconnect.com/forum/discussion/5234/forex-carry-rollover-interests/ |
| Backtrader | FX のスワップの専用機能は記載なし。手数料の仕組みに「空売りの年利」（式: 日数 × 価格 × 数量 × 年利 ÷ 365、`interest`、`interest_long`）があり、上書きで応用できる可能性があるが文書は株の空売り向け | スプレッドの記載なし | スリッページ: 割合（`slip_perc`）か固定（`slip_fixed`）、既定は 0 | https://www.backtrader.com/docu/slippage/slippage/ ／ https://www.backtrader.com/docu/commission-schemes/commission-schemes/ |
| NautilusTrader | `FXRolloverInterestModule`（Rust の API 文書）: 米東部時間 17 時に毎日、2 通貨の金利差で口座残高を調整。水・金の 3 倍。金利レコード（InterestRateRecord）を渡す方式。レコードの項目・出どころ・式は文書のそのページで未確認 | 未確認 | 未確認 | https://nautilustrader.io/docs/rust-api-latest/nautilus_backtest/modules/fx_rollover/struct.FXRolloverInterestModule.html |

### C の確かめられなかった点
1. MT5 テスターの公式なスワップ・スプレッドの扱い。
2. LEAN の最新版でのロールオーバー金利の対応状況（古いフォーラムの返答のみ）。
3. NautilusTrader の金利レコードの項目と式、スプレッド・スリッページの扱い。
4. Backtrader の FX 向けの公式な推奨の方法。

---

## スワップの履歴の出どころの候補の比較

| 候補 | 期間 | 費用・取得に要るもの | 利用条件 | 実際の取引（OANDA 東京・MT5）との近さ |
|---|---|---|---|---|
| 1. OANDA 証券 東京サーバー カレンダー＋CSV | 本文は 2020-05-02 以降、CSV の末尾は 2019-04-01 まで確認。2017〜2018 年は読んだ範囲でなし。最新は 2026-11-27 | 無料・登録なし | 専用の規約は見つからず【未確認】。保存・再配布・自動取得の可否は不明 | 最も近い。業者本人の公表値で、ファイル名に MT4/MT5。ただし MT5 の実受払との一致は未確認 |
| 2. 口座の取引履歴（OANDA 証券マイページ） | 持った期間のみ。保存期間は口座の仕様 | 実口座・ログイン | 自分の口座の記録 | 実際の受払額なので最も正確だが、網羅性がない（持った期間・ペアのみ）ため全期間の復元には使えない |
| 3. くりっく 365 ヒストリカルデータ（東京金融取引所） | 2005-07-01 以降（通貨ペアごとの上場日から）。1 回の照会は最長 1 年 | 無料・登録なし（CSV ダウンロード） | サイト全体の無断転用・複製の禁止。データ個別の条件は【未確認】 | 取引所の値で OANDA とは別物（業者の上乗せがない）。2017〜2023 年を全部カバーでき、公式性は高い。差の大きさは未確認 |
| 4. 他社の公開データ（楽天証券の PDF 2013〜2023、IG 証券の Excel、外為どっとコム） | 楽天 2013-02〜2023、IG は不明、外為どっとコムは不明 | 無料・登録なし | 記載なし【未確認】 | 各社の値で OANDA とは別。OANDA の値との差を測る参考になる程度 |
| 5. 金利から作る（BIS・FRED・各中央銀行の政策金利・短期金利＋業者の上乗せ） | BIS は多くの国で 1980 年以降。FRED の SOFR は 2018 年以降【推測。開始日未確認】 | 無料（API あり） | BIS は非商用の再配布可、FRED は第三者の著作権の系列に注意 | 理論値で、業者の上乗せ（OANDA 海外の説明では平均年 1% 前後）との差が出る。OANDA 証券の上乗せは未確認。3 倍の日・祝日の扱いは自前で実装が要る |
