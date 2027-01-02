# AWS の土台（D37 の実装 PR 1）: 配備の手順書

**【2027-01-02 注記】** データを移すツール `tools/cloud/migration/` と、その手順書は、main から消した（D71 第3.11.5節）。下の本文でこのツールを指す所は、消す前の記録である。

重い計算と保存先を AWS に移す設計（`docs/design/D37_cloud_execution_aws.md`。以下「設計書」）の土台を、
CloudFormation（AWS の資源を 1 つの型板のファイルから作る仕組み）の型板 1 つで作る。

**配備・利用者の作成・鍵の作成・費用が発生する操作（計算機を起こすなど）は、人間だけが行う。**
AI は AWS を呼ばない（`aws` コマンドも boto3 も実行しない）。鍵・アカウント番号・メールアドレスを
このディレクトリのファイルに書かない（型板ではパラメータで受け取る）。

## ファイル

| ファイル | 中身 |
|---|---|
| `odyssey_foundation.yaml` | 型板。研究の保存先・台帳の保存先・権限・計算機の起動の型板・予算と動作・S3 のゲートウェイ型の口 |
| `README.md` | 本書（人間の配備の手順） |

型板の中身が設計どおりかは、テスト `tests/unit/tools/test_cloud_aws_foundation.py` が AWS を呼ばずに確かめる。

## 型板が作るもの

| 作るもの | 名前 | 設計書 |
|---|---|---|
| 研究の保存先（バケット） | パラメータ `ResearchBucketName` | 第4.3節。版の保持なし・公開を全部止める・TLS 必須・標準の暗号化・途中で切れた分割の上げ込みは 7 日で消す |
| 封印の場所の守り | 研究の保存先のバケットの決まり | 第4.4節。`sealed/` への操作と一覧を、最終検証の読み手・移す係・人間の管理者の 3 者のほかは明示の拒否 |
| 台帳の保存先（バケット） | パラメータ `LedgerBucketName` | 第4.3節・第5.4.6節。版の保持あり・古い版は 90 日で消す。管理者のほかは消す・版の保持や規則の変更ができず、`trial_ledger.jsonl` に条件つきの書き込みだけができる |
| 計算機の役割 | `odyssey-compute-role`（名乗る口 `odyssey-compute`） | 第4.4節 |
| 最終検証の読み手の役割 | `odyssey-final-reader` | 第4.4節。`sealed/` と `runs/` を読むだけ。Voyager Research Engine の利用者が最終検証のときだけ名乗る |
| 移す係の役割 | `odyssey-migrator` | 第4.4節。移すツールが名乗る。名乗れるのは下の移す係専用の利用者と人間の管理者だけ。書くと読み直しだけ（消せない） |
| 移す係専用の利用者 | `odyssey-migrator-user`（権限 `odyssey-migrator-user-assume-only`） | 第4.4節・第6.4節の 2。できるのは移す係の役割を名乗ることだけ（S3 を直接は触れない）。鍵は型板で作らず、人間が移行の間だけ作る（下の G） |
| Voyager Research Engine の利用者の権限 | `odyssey-runner-policy` | 第4.4節。人間が作った利用者 `odyssey-runner` に付ける。請求を読む 2 つの操作（`ce:GetCostAndUsage`・`ce:GetCostForecast`）を含む（D43-1 (a)。進行状況の画面が 1 日 1 回、今月の実際の額と月末の予測を読む。下の H） |
| 計算機を起こさせない決まり | `odyssey-runner-deny-launch` | 第4.6節の 4。予算の動作が 70 ドルで Voyager Research Engine の利用者に付ける。外すのは人間 |
| 月の予算と動作 | `odyssey-monthly` | 第4.6節の 4。40 ドルでメール、70 ドルで上の決まりを付ける |
| 網 | 受け入れの規則の無いセキュリティグループ `odyssey-compute`、S3 のゲートウェイ型の口 | 第4.5節 |
| 計算機の起動の型板 | `odyssey-compute` | 第4.2節。m7i.xlarge・固定の OS の像・IMDSv2 必須・止めたら消える・ディスク 30 GB（消えると一緒に消える）・鍵ペアなし |

計算機そのもの・Voyager Research Engine の利用者・鍵（アクセスキー）・NAT ゲートウェイは作らない。利用者は移す係専用の 1 つだけを作る（鍵は作らない。秘密が型板の出力に出るため）。

## 配備の前に知っておくこと

- 配備だけでは費用はほぼ 0（バケットと権限と予算は無料か月数セント）。費用が始まるのは計算機を起こしたとき（1 台 1 時間 約 0.27 ドル）。
- 2 つのバケットは、スタックを消しても残る（中身を守るため）。
- 台帳の保存先の決まりは、パラメータ `AdminPrincipalArn` の者だけを例外にする。**型板の更新は、必ずその者でサインインして行う**（ほかの者で更新すると、台帳の保存先の決まりの書き換えが拒否されて更新が失敗する）。
- 価格データの上げ込みは、この手順に入らない（設計書 第6節。データの提供元の利用条件を人間が読んだ後の別の手順。手順書は `tools/cloud/migration/README.md`）。

## 手順（合わせて約 45 分。検査の段を足すと約 1 時間 30 分）

### A. 値を記録する（約 15 分）

記録した値は手元のメモに書く。チャットや PR に貼らない。

1. AWS のコンソールに管理者でサインインし、右上のリージョンを「アジアパシフィック (東京) ap-northeast-1」にする（1 分）
2. 管理者の ARN を記録する: IAM → ユーザー → 自分の名前 → 概要の「ARN」（2 分。ルートで使っているなら `arn:aws:iam::<アカウント ID>:root`）
3. 既定の VPC の ID を記録する: VPC → お使いの VPC → 「デフォルト VPC」が「はい」の行の VPC ID（2 分）
4. 公開のサブネットの ID を 1 つ記録する: VPC → サブネット → 既定の VPC の `ap-northeast-1a` の行のサブネット ID（2 分）
5. 既定の VPC のメインのルートテーブルの ID を記録する: VPC → ルートテーブル → VPC が既定の VPC で「メイン」が「はい」の行（2 分）
6. Ubuntu 24.04 の公式の像の ID を記録する: EC2 → AMI カタログ → 「Ubuntu Server 24.04 LTS (HVM), SSD Volume Type」の「64 ビット (x86)」の AMI ID（2 分）
7. 計算機 3 台ぶんの上限があるかを確かめる: Service Quotas → Amazon EC2 → 「Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances」の適用値が 12 以上（2 分。12 未満なら「引き上げをリクエスト」で 12 にする。承認まで数時間〜1 日）
8. バケットの名前を 2 つ決める: 小文字の英数字とハイフン、世界で一意（例: `odyssey-research-` と `odyssey-ledger-` の後に任意の英数字 8 文字）（2 分）

### B. Voyager Research Engine 専用の利用者を作る（設計書の決定 18。約 5 分）

9. IAM → ユーザー → 「ユーザーの作成」で、名前 `odyssey-runner`、コンソールへのアクセスなし、権限は何も付けずに作る（3 分。権限は次の C で型板が付ける）

### C. 型板を配備する（約 20 分）

10. CloudFormation → スタック → 「スタックの作成」→「新しいリソースを使用 (標準)」→「テンプレートファイルのアップロード」で `tools/cloud/aws/odyssey_foundation.yaml` を選ぶ（2 分）
11. スタックの名前に `odyssey-foundation` を入れ、下の表のとおりにパラメータを入れる（5 分）
12. 最後の画面で「AWS CloudFormation によってカスタム名のついた IAM リソースが作成される場合があることを承認します」に印を付け、「送信」を押す（1 分）
13. 状態が `CREATE_COMPLETE` になるまで待つ（5〜10 分。`ROLLBACK` になったら「イベント」の最初の失敗の行を記録して止める）
14. スタックの「スタックアクション」→「スタックの削除保護を編集」で有効にする（1 分）

| パラメータ | 入れる値 |
|---|---|
| `AdminPrincipalArn` | 手順 2 の ARN |
| `RunnerUserName` | `odyssey-runner`（既定のまま） |
| `ResearchBucketName` | 手順 8 の研究の保存先の名前 |
| `LedgerBucketName` | 手順 8 の台帳の保存先の名前 |
| `NotifyEmail` | 予算の知らせを受けるメールアドレス |
| `DefaultVpcId` | 手順 3 |
| `ComputeSubnetId` | 手順 4 |
| `S3RouteTableId` | 手順 5 |
| `ComputeImageId` | 手順 6 |
| `RepositoryUrl` | このリポジトリの `https://github.com/<持ち主>/<名前>.git`（Mac で `git remote get-url origin` の値） |
| `UvVersion`・`PythonVersion` | 既定のまま（`0.11.24`・`3.12.13`） |
| `BudgetLimitUsd`・`NotifyThresholdUsd`・`ActionThresholdUsd` | 既定のまま（70・40・70） |

### D. Voyager Research Engine の鍵を Mac に置く（約 5 分）

15. IAM → ユーザー → `odyssey-runner` → 「セキュリティ認証情報」→「アクセスキーを作成」、用途は「AWS の外で実行されるアプリケーション」（2 分。鍵は画面からだけ写し、チャット・PR・ファイルに貼らない）
16. Mac のターミナルで `aws configure --profile odyssey-runner` を実行し、鍵の 2 つと、リージョン `ap-northeast-1` を入れる（2 分）

### E. 小さな動作の検証（設計書 第10節の 7。人間の go の後。約 45 分、費用 1 ドル未満）

17. CloudShell（コンソールの上の端末の印）で、人工の物を封印の場所に置く: `echo selfcheck > /tmp/x.txt && aws s3 cp /tmp/x.txt s3://<研究の保存先>/sealed/selfcheck/x.txt`（2 分）
18. Mac で、Voyager Research Engine の利用者が読めないことを確かめる: `aws s3 cp s3://<研究の保存先>/sealed/selfcheck/x.txt - --profile odyssey-runner` が `AccessDenied` で終わる（1 分）
19. CloudShell で人工の物を消す: `aws s3 rm s3://<研究の保存先>/sealed/selfcheck/x.txt`（1 分）
20. Mac で、Voyager Research Engine の利用者が台帳の保存先の物を消せないことを確かめる: `aws s3api delete-object --bucket <台帳の保存先> --key trial_ledger.jsonl --profile odyssey-runner` が `AccessDenied` で終わる（1 分）
21. Mac で `git fetch origin && git rev-parse origin/main` を実行し、40 桁のコミットを記録する（1 分）
22. EC2 → 起動テンプレート → `odyssey-compute` →「アクション」→「テンプレートからインスタンスを起動」で、「リソースタグ」に次の 4 つ（リソースタイプはインスタンス）を足して起動する: `Project`=`odyssey-compute`、`OdysseyJobKind`=`selfcheck`、`OdysseyJobId`=`selfcheck-<今日の日付>`、`OdysseyCommit`=手順 21 の値（3 分。**ここから費用が始まる**）
23. 15〜25 分待ち、インスタンスを選んで「アクション」→「モニタリングとトラブルシューティング」→「システムログを取得」で `odyssey-boot: selfcheck exit=0` の行を探す（25 分。`exit=0` で、要約に `passed` があり `failed` が無ければ合格。`odyssey-boot: failed` の行があれば、その行を記録する）
24. インスタンスの状態が「終了済み」になったことを確かめる（自分で 20 分後に消える。待たずに「インスタンスの状態」→「終了」で消してもよい）（1 分）

結果（合格か、記録した行）を司令塔に伝える。鍵や ARN は伝えない。

### F. 手で 1 本出して、Mac の 1 本と比べる（設計書 第8.2節。人間の go の後。約 1 時間 30 分、費用 約 0.3 ドル）

ツールは `tools/cloud/one_job.py`（Voyager Research Engine を通さない）。成果物は研究の保存先の `jobs/<仕事の識別子>/out/` にだけ置かれ、正本（`runs/`）には触れない。

前提: A〜E が済んでいる。boto3 と台帳の保存先の PR と、このツールの PR が main に入っている。比べる実験が読む snapshot が研究の保存先の `data/snapshots/<snapshot の識別子>/` にある（移すツール。設計書 第6節）。

25. Mac で `git fetch origin && git rev-parse origin/main` を実行し、40 桁のコミットを記録する（1 分）
26. そのコミットの worktree で、基準の 1 本を Mac で実行する: `uv run --frozen odyssey-fx experiment run --experiment configs/experiments/strategy_a_usdjpy_mt5_standard.yaml --snapshots <data/snapshots の場所> --out ~/odyssey_d37_check/mac/`（25〜32 分。D35 §5.3 と同じ形）
27. 下見: `uv run --frozen python -m tools.cloud.one_job submit --bucket <研究の保存先> --job-id d37-check-<今日の日付> --commit <手順 25 の値> --experiment configs/experiments/strategy_a_usdjpy_mt5_standard.yaml --snapshot <snapshot の識別子> --time-limit-hours 2`。仕事の書式と起こし方が出るだけで、AWS は呼ばない（1 分）
28. 同じコマンドの最後に `--go` を足して出す（1 分。**ここから費用が始まる**）
29. 30〜45 分後から 10 分おきに `uv run --frozen python -m tools.cloud.one_job status --bucket <研究の保存先> --job-id <同じ識別子>` を実行し、`"done"` に `exit_code` が出るまで待つ（`prepare_failed` に理由が出たら、それを記録して止める）（約 45 分）
30. `uv run --frozen python -m tools.cloud.one_job fetch --bucket <研究の保存先> --job-id <同じ識別子> --dest ~/odyssey_d37_check/aws/` で取ってくる（5 分）
31. `uv run --frozen python -m tools.ops.regression_digest --before ~/odyssey_d37_check/mac/runs/<run_id>/ --after ~/odyssey_d37_check/aws/runs/<run_id>/` で比べる（2 分。出るのは一致・不一致だけ）
32. 手順 29 の `status` で計算機の状態が `terminated` であることを確かめる。残っていれば `terminate ... --go` で消す（1 分）

結果（一致か不一致か、`done` の `status`・`exit_code`・`local_trial_ledger_changed`・`s3_trial_ledger`）を司令塔に伝える。`s3_trial_ledger` が `unverified` なら「S3 の台帳を確かめられなかった」であり、「変化なし」ではない（設計書 第5.2.1節の 12）。

### G. 移す係専用の利用者の鍵（データの移行の間だけ。設計書 第6.4節の 2「案 1」。約 25 分）

データを移すツール（`tools/cloud/migration/`）は、移す係の役割 `odyssey-migrator` を名乗って S3 に書く。名乗りの元の鍵は、何でもできる管理者の鍵ではなく、**移す係の役割を名乗ることだけができる専用の利用者 `odyssey-migrator-user` の鍵**を使う。鍵が漏れても、できるのは移す係の権限（研究の保存先の決まった場所に書く・読み直す。消せない）だけ。

**G-1. 配備の更新（この利用者が入った型板を、既に配備したスタックに反映する。約 15 分。1 回だけ）**

33. この利用者を足した型板の PR が main に入ったことを確かめ、Mac で `git fetch origin` の後に main の `tools/cloud/aws/odyssey_foundation.yaml` を用意する（2 分）
34. AWS のコンソールに `AdminPrincipalArn` の者でサインインし、リージョンを東京にする。CloudFormation → スタック `odyssey-foundation` →「更新」→「既存テンプレートを置き換える」→「テンプレートファイルのアップロード」で手順 33 のファイルを選ぶ（3 分）
35. パラメータはすべて「既存の値を使う」のまま進め、最後の画面で「カスタム名のついた IAM リソース」の承認に印を付ける。「変更セットのプレビュー」に**追加が 2 つ（`MigratorUser`・`MigratorUserAssumeOnlyPolicy`）と変更が 1 つ（`MigratorRole`）だけ**あることを確かめて「送信」を押す（5 分。ほかの資源の「置換」が出ていたら送信せずに止める）
36. 状態が `UPDATE_COMPLETE` になるまで待つ（5 分。`UPDATE_ROLLBACK` になったら「イベント」の最初の失敗の行を記録して止める）

**G-2. 鍵を作り、Mac にプロファイルを作る（約 10 分。移行を始める前）**

37. IAM → ユーザー → `odyssey-migrator-user` →「セキュリティ認証情報」→「アクセスキーを作成」、用途は「AWS の外で実行されるアプリケーション」（2 分。鍵は画面からだけ写し、チャット・PR・ファイルに貼らない）
38. Mac のターミナルで `aws configure --profile odyssey-migrator-user` を実行し、鍵の 2 つと、リージョン `ap-northeast-1` を入れる（2 分）
39. CloudFormation → スタック `odyssey-foundation` →「出力」の `OutMigratorRoleArn` の値を記録する（1 分）
40. Mac の `~/.aws/config` の末尾に、移す係の役割を名乗るプロファイルを足す（3 分。`<…>` は手順 39 の値）:

    ```
    [profile odyssey-migrator]
    role_arn = <手順 39 の値>
    source_profile = odyssey-migrator-user
    region = ap-northeast-1
    duration_seconds = 43200
    ```

41. `aws sts get-caller-identity --profile odyssey-migrator` の `Arn` に `assumed-role/odyssey-migrator/` が入っていることを確かめる（1 分）。名乗りは最長 12 時間で、切れる前にツール（boto3）がこの利用者の鍵で自動で名乗り直す（何日かかる移行でも貼り直しは要らない）

**G-3. 移行が終わったら、鍵を無効にして消す（約 5 分）**

42. 移すツールの照合（`tools/cloud/migration/README.md` の手順 12）がすべて済んだら、IAM → ユーザー → `odyssey-migrator-user` →「セキュリティ認証情報」→ 手順 37 の鍵の「アクション」→「無効化」を押す（2 分）
43. 続けて同じ鍵の「削除」を押す（1 分）。Mac の `~/.aws/credentials` の `[odyssey-migrator-user]` の 3 行と、`~/.aws/config` の `[profile odyssey-migrator]`・`[profile odyssey-migrator-user]` の行を消す（2 分）。利用者そのものは鍵が無ければ何もできないので残してよい（次に移すときは G-2 から）

### H. AWS の実際の請求を進行状況の画面に出す（D43 第7.3.3節。1 回だけ。約 20 分 ＋ 待ち 1 日）

進行状況の画面の「今月（M 月）の AWS の費用」の欄の「実際の請求」「月末の請求見込み」の 2 つの箱は、5 分ごとの処理が 1 日 1 回、Voyager Research Engine の利用者 `odyssey-runner` の鍵で AWS の Cost Explorer（請求のデータ）から読む（ツールは `tools/viewer/aws_bill.py`。問い合わせ 1 回 0.01 ドル、1 日 2 回で月 約 0.6 ドル）。そのために、人間が次の 2 つを 1 回だけ行う。H-1 と H-2 はどちらを先にしてもよい。

**H-1. Cost Explorer を有効にする（約 2 分 ＋ 待ち約 24 時間。既に有効なら飛ばす）**

44. AWS のコンソールに管理者でサインインし、「Billing and Cost Management」→「Cost Explorer」を開く。「Launch Cost Explorer」（Cost Explorer を起動）の画面が出たら押す（2 分。API では有効にできない）。既にグラフが出るなら有効になっている。有効にすると、AWS が費用の異常の検知（Cost Anomaly Detection）を自動で設定する。今月のデータが見られるまで約 24 時間かかる

**H-2. 型板の更新（請求を読む 2 つの操作を Voyager Research Engine の利用者の権限に足す。約 15 分）**

45. 請求を読む操作を足した型板の PR（D43 の実装 PR 4）が main に入ったことを確かめ、Mac で `git fetch origin` の後に main の `tools/cloud/aws/odyssey_foundation.yaml` を用意する（2 分）
46. AWS のコンソールに `AdminPrincipalArn` の者でサインインし、リージョンを東京にする。CloudFormation → スタック `odyssey-foundation` →「更新」→「既存テンプレートを置き換える」→「テンプレートファイルのアップロード」で手順 45 のファイルを選ぶ（3 分）
47. パラメータはすべて「既存の値を使う」のまま進め、最後の画面で「カスタム名のついた IAM リソース」の承認に印を付ける。「変更セットのプレビュー」に**変更が 1 つ（`RunnerPolicy`）だけ**あり、その「置換」が「False」であることを確かめて「送信」を押す（5 分。ほかの資源の変更や「置換」が出ていたら送信せずに止める）
48. 状態が `UPDATE_COMPLETE` になるまで待つ（5 分。`UPDATE_ROLLBACK` になったら「イベント」の最初の失敗の行を記録して止める）

**H-3. 画面で確かめる（次の日。約 1 分）**

49. H-1 と H-2 の次の日に、進行状況の画面（`runs/viewer/progress.html`）の「実際の請求（M/D まで）」と「月末の請求見込み」に金額が出ていることを見る（1 分）。赤い「AWS 側で、請求を読む権限の設定が要ります（手順: tools/cloud/aws/README.md の H）」が出ていたら H-1 か H-2 が済んでいない（済ませると 1 時間以内に読み直す）。「—」と「まだ取得していません」のままなら、5 分ごとの処理（launchd）が動いているかを見る

結果（金額が出たか、出た文）を司令塔に伝える。金額そのものは伝えなくてよい。

## 起動の手順（計算機の上で動くもの）

起動の型板の user-data（型板の `ComputeLaunchTemplate`）は、次の順に動く（設計書 第5.2節の手順 0）。

1. 最初の命令で電源を切る予約（70 分後。準備 1 時間 + 10 分）。止めたら消える設定なので、何が失敗しても計算機は消える
2. 目印のタグ（`OdysseyJobId`・`OdysseyJobKind`・`OdysseyCommit`）を IMDSv2 で読み、形を確かめる
3. 公開のリポジトリからそのコミットだけを取り出し、`HEAD` が同じで worktree が clean であることを確かめる（鍵は置かない）
4. 固定の版の `uv` を入れ、固定の版の Python と `uv sync --frozen` で依存を入れる
5. `selfcheck` なら人工のデータの固定値のテスト（設計書 第8.1節の 93 件）を実行し、結果の 1 行をシステムログに出して 20 分後に消える。`job` なら計算機の係（`tools.cloud.compute_agent`。実装 PR 3）を起動し、終わったら電源を切る。計算機の係は研究の保存先の名前を目印のタグ `OdysseyResearchBucket` から読む（起こす側が付ける。手順 F のツールは自動で付ける）

途中で失敗したら `odyssey-boot: failed: <理由>` をシステムログに出して直ちに電源を切る（印は上げない）。

## 型板を変えるとき

- 型板の変更は PR で行い、merge の後に人間が「スタックの更新」で反映する（手順は G-1 の 33〜36 と同じ）。必ず `AdminPrincipalArn` の者で行う。
- 計算の環境（`ComputeImageId`・`UvVersion`・`PythonVersion`・型）を変えるのはカードの切れ目で、変えた後に E の手順 21〜24 で固定値のテストを当て直す（設計書 仮置き 4、第8.2節の「以後」）。

## 予算の動作で計算機を起こせなくなったとき

- 月の実際の費用が 70 ドルを超えると、予算の動作が `odyssey-runner` に `odyssey-runner-deny-launch` を付ける（メールが届く）。
- 外すのは人間: IAM → ユーザー → `odyssey-runner` → 許可 → `odyssey-runner-deny-launch` を「削除」。翌月になっても自動では外れない。

## 限界

- 同時に起こす計算機の台数（3 台）と、Voyager Research Engine の月の費用の数え（50 ドル）は、型板では守れない。Voyager Research Engine が守る（設計書 第4.6節の 2・3。実装 PR 6）。型板の守りは、型・ディスクの上限（200 GB）・目印のタグ・東京だけ・予算の動作（70 ドル）。
- 封印の場所の守りはバケットの決まり 1 つ（設計書の決定 15）。人間の管理者の鍵か、バケットの決まりそのものを誤って変えると守りが無くなる。
- 管理者の ARN を誤って配備し、台帳の保存先の決まりを変えられなくなったときは、アカウントのルートでサインインして台帳の保存先のバケットの決まりを消し、正しい ARN で型板を更新する（ルートはバケットの決まりを消せる）。
