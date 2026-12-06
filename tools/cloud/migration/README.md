# データを移す道具（D37 の実装 PR 2）: 人間の手順書

手元の Mac の価格データ（`data/`）と実行の結果（`runs/`）を、AWS の研究の置き場（S3）へ移す道具
（設計書 `docs/design/D37_cloud_execution_aws.md` の第6節。以下「設計書」）。

**人間が go の後に手で使う。** AI の作業役はこの道具を本物のデータや AWS に対して走らせない。

## 最初に: 前提の確かめ（人間）

1. **データの提供元（OANDA・HistData）の保存の条件を、人間が読んだこと。** 取得したデータを自分専用の
   クラウドの置き場に保存してよいかを確かめる（設計書 第6.1節の 1。決定記録 ADR-0013 では未確認のまま）。
   AI は提供元のページを開かない。**「よい」と確かめられなければ、ここで止める。** 上げ込み
   （手順 11）は、この確かめの印 `--provider-terms-confirmed` が無いと動かない。
2. AWS の土台の配備（`tools/cloud/aws/README.md` の A〜D）が済んでいる。
3. boto3 と台帳の置き場の PR（#323）と、この道具の PR が main に入っている。

## 道具がすること・しないこと

| する | しない |
|---|---|
| ファイルの名前・場所・版の manifest の区分だけで、置き先（研究の場所か封印の場所 `sealed/` か）を決める。決められないものは `sealed/` | ファイルの中身を開く・解釈する（数えるのはバイト列の SHA-256 だけ） |
| 移すものの一覧（置き先・大きさ・SHA-256）を作る | **手元のファイルを消す**（消すのは手順 16 で人間が名前で） |
| 「無ければ作る」で上げる。同じ中身が既にあれば飛ばす | 既にある物を上書きする・S3 の物を消す（移す係の役割は消せない） |
| 上げた物を S3 から読み直して SHA-256 で照らし、消してよい手元のファイルの一覧を書く | `runs/runner/`（実行器の状態）を移す |

置き先の決め方（設計書 第6.3節。規則の名前は一覧と画面に出る）:

| 手元のもの | 置き先 | 規則 |
|---|---|---|
| snapshot の `manifest.json`・検査の報告・閲覧の記録 | 研究の場所と `sealed/` の写し | `snapshot-meta` |
| snapshot の `RESEARCH_HISTORY` の区分のディレクトリ | 研究の場所 | `snapshot-research` |
| snapshot のほかの区分（2024 年以降）・暫定の snapshot（`_pending/`） | `sealed/` | `default-sealed` |
| スワップの値の版のうち研究期間だけの版（版の manifest の表の最後の日が 2023-12-31 以前・封印の部分を取り込んでいない・版の中に `sealed/` が無い）の直下のファイル | 研究の場所 | `swap-research` |
| スワップの値の版のうち 2024 年以降を含む版（上の 3 つのどれかが確かめられない版）のまるごと | `sealed/` | `default-sealed` |
| 研究期間の取得 `data/raw/oanda_mt5/2026-10-16/` の月のファイル（名前の年が 2023 以前）と取得の `manifest.json` | 研究の場所 | `raw-mt5-research` |
| 封印の取得 `data/raw/oanda_mt5_sealed/`・旧データの CSV（`oanda`・`histdata`・`market` など）・そのほかの `data/` の下すべて | `sealed/` | `default-sealed` |
| `runs/` の下（`runs/runner/` を除く） | 研究の場所 | `runs` |
| `runs/runner/` | 移さない | `runner-state` |

## 手順（1 回目のまとまり: 合わせて手を動かす時間 約 40 分 ＋ 待ち時間）

待ち時間は送り出しの速さで大きく変わる。目安（上げ込みの時間。照合は受け取りの速さで、ふつうはもっと短い）:

| 送り出しの速さ | 研究期間の snapshot ほか（約 1 GB） | 全部（約 28 GB） |
|---|---|---|
| 33 KB/秒（観測が 1 回ある） | 約 9 時間 | 約 10 日 |
| 1 MB/秒 | 約 17 分 | 約 8 時間 |
| 10 MB/秒 | 約 2 分 | 約 50 分 |

コマンドは、主の作業木（`git fetch` 済みで main の版）の中で実行する。`<研究の置き場>` は配備の手順 8 で
決めた研究の置き場の名前。一覧と報告は**リポジトリの外**（例 `~/odyssey_migration/`）に置く。

### A. 移す係の役割で名乗る用意（約 10 分。2 回目からは不要）

1. 管理者の利用者（IAM の利用者。ルートでない）の名乗りのプロファイルが Mac にあるかを確かめる。
   無ければ、IAM → ユーザー → 自分 → 「セキュリティ認証情報」→「アクセスキーを作成」で鍵を作り、
   `aws configure --profile odyssey-admin` で入れる（5 分。鍵はチャット・PR・ファイルに貼らない。
   移行が終わったら手順 18 で消す）
2. CloudFormation → スタック `odyssey-foundation` →「出力」の `OutMigratorRoleArn` の値を控える（1 分）
3. `~/.aws/config` の末尾に次の 5 行を足す（2 分。`<…>` は手順 1・2 の値）:

   ```
   [profile odyssey-migrator]
   role_arn = <手順 2 の値>
   source_profile = odyssey-admin
   region = ap-northeast-1
   duration_seconds = 43200
   ```

4. `aws sts get-caller-identity --profile odyssey-migrator` の `Arn` に `assumed-role/odyssey-migrator/` が
   入っていることを確かめる（1 分）

### B. 送り出しの速さを測る（設計書 第6.2節の 1。約 5 分 ＋ 上げる時間）

5. 下見: `uv run --frozen python -m tools.cloud.migration speedtest --bucket <研究の置き場> --megabytes 10`
   （1 分。AWS は呼ばない）
6. 同じコマンドの最後に `--go` を足す（10 MiB は 33 KB/秒で約 5 分、1 MB/秒で約 10 秒）。出た
   「1 GiB あたり」の時間を控える。速ければ `--megabytes 100` でもう一度測ってよい（設計書の 100 MB）
7. 全部に何時間かかるかを見て、1 回目のまとまり（次のカードに要るもの）と、残りを夜に分けるかを決める
   （2 分）

### C. 1 回目のまとまり: 次のカードに要るもの（設計書 第6.2節の 2・3）

8. 一覧を作る（約 1〜5 分。ファイルのバイト列を数えるだけで AWS は呼ばない）:

   ```
   uv run --frozen python -m tools.cloud.migration plan --root "$(pwd)" \
       --out ~/odyssey_migration/<今日の日付>-1/inventory.json \
       data/snapshots/<snapshot の識別子> data/swap_tables/<値の版の識別子>
   ```

   （次のカードの snapshot と値の版の識別子は、そのカードの実験の設定ファイルにある）
9. 画面の「研究の場所」「封印の場所」の件数と大きさ、規則ごとの件数を見て、思ったものが入っているかを
   確かめる（2 分）
10. 下見: `uv run --frozen python -m tools.cloud.migration upload --bucket <研究の置き場> --inventory <手順 8 の一覧> --root "$(pwd)"`
    （1 分）
11. 前提の確かめ（最初の節の 1）が済んでいれば、同じコマンドの最後に `--go --provider-terms-confirmed`
    を足して上げる（待ち時間は上の表）。画面の行は `uploaded`（上げた）・`present`（同じ中身が既に
    あった）。最後に `全部が置き場にある` と出れば済み。**途中で切れたら、同じコマンドをもう一度
    実行する**（上げ済みの物は飛ばして続きから）
12. 照合: `uv run --frozen python -m tools.cloud.migration verify --bucket <研究の置き場> --inventory <手順 8 の一覧> --report ~/odyssey_migration/<今日の日付>-1/verify.json --root "$(pwd)" --go`
    （上げた量を受け取る時間）。`結果:` の行で `ok` のほかが 0 件なら合格

### D. 残りのまとまり（設計書 第6.2節の 4）

13. 原データと、終わったカードの `runs/` を、手順 8〜12 と同じ形で移す（一覧のファイル名は
    `<今日の日付>-2` などに変える）。指定の例: `data/raw data/snapshots data/swap_tables runs/<run_id> runs/experiments/<実験> runs/reproductions/<実験>`。
    `runs` 全体を指定してもよい（`runs/runner/` は自動で外れる）。**走っているカード（Mac で
    実行中のもの）の `runs/experiments/<実験>/` は入れない**（そのカードが終わってから。設計書 仮置き 54）
14. 量が多ければ、夜の間に手順 11 を走らせる。Mac が眠ると止まるので、電源につなぎ、蓋を開けたままにする

### E. 手元を消す（人間が名前で。設計書 第6.2節の 6）

15. 照合の報告の隣の `verify_deletable.txt`（報告の名前 ＋ `_deletable.txt`）を開いて読む（5 分）。
    入っているのは「照合が全部 ok」で「手元に残すものでない」ファイルだけ。研究期間の snapshot と
    スワップの値の版（Mac の段 2・固定のコマンドが読む。設計書 仮置き 31）と、版管理のファイルは
    入らない
16. 消すと決めたものを名前で消す（道具は消さない）。一覧のまま消すなら、主の作業木の根で
    `tr '\n' '\0' < <手順 15 のファイル> | xargs -0 rm --`（1 分）。消した後に `git status` が
    きれいなことを確かめる
17. 速さの測りの物（`migration/<日時>/speedtest.bin`）は移す係では消せない。消すなら S3 の画面で管理者が
    消す（残しても月 1 円未満）
18. 移行がすべて終わったら、手順 1 で作った管理者の鍵を IAM の画面で「無効化」→「削除」する（2 分）

結果（手順 6 の速さ、手順 12 の `結果:` の行、消した件数）を司令塔に伝える。鍵・ARN・アカウント番号は
伝えない。

## 道具の細部

- 部分命令: `plan`（一覧。AWS を呼ばない）・`speedtest`・`upload`・`verify`。後の 3 つは `--go` が
  無ければ下見だけで AWS を呼ばない。
- 名乗りは `--profile`（既定 `odyssey-migrator`）。名指しのプロファイルが環境変数の鍵より先に使われる。
- 終了コード: 0 = 済み（下見を含む）、1 = 上げられない・合わない物がある・置き場に届かない、
  2 = 引数・一覧・前提の誤り。
- 研究の置き場に残る記録: `migration/<一覧の日時>/inventory.json`（一覧）と `verify-<照合の日時>.json`
  （照合の報告）。物の名前・大きさ・SHA-256・結果の種類だけで、値は入らない。
- 16 MiB を超えるファイルは 16 MiB ずつ分けて上げる。上げながら数えた SHA-256 が一覧と違えば完成させ
  ない（一覧を作った後に手元が変わった。手順 8 から作り直す）。
- `runs/<run_id>/`・snapshot・スワップの値の版は、まとまりの完成の印（`manifest.json`・
  `evaluation.json`）を最後に上げる。まとまりの中で上げられない物があれば、印を上げない（`held`）。
- 試験は `tests/unit/tools/test_cloud_migration_*.py`（偽物の S3 と botocore の Stubber。AWS を呼ばない）。
- 照合は、消してよい一覧に入れる前に手元のファイルの大きさと SHA-256 を数え直す。一覧を作った後に
  手元が変わった・消えた・途中にシンボリックリンクがあるファイルは入れず、`local_changed` と出す
  （一覧を作り直して上げ直す）。
- 指定した名前の途中（祖先のディレクトリ）か末尾にシンボリックリンクがあれば、一覧に入れない。
