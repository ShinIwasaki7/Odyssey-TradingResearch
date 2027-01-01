# 今の Mac から Mac Studio への引っ越しの手順書

研究の計算と記録を Mac Studio 1 台に移す手順。**何をするか・順番の正本は [D71](../design/D71_mac_studio_unification.md) 第4節**で、この文書は、だれが・どのコマンドを・どの順で実行するかを書く。食い違ったら D71 に従う。

- 作成: 2027-01-01（D71 第6節の順 5 の PR）。まだ 1 回も通しで実行していない。
- 「順 N の PR のツール」は、D71 第6節の表の順 N の PR が作るツール。コマンドの名前は、その PR が main に入ったら書き足す。
- 【人間】【Claude】は、実行する人。AWS の命令、launchd、認証、macOS の設定、封印のイメージを開く操作、写す操作は、人間だけが行う。
- コマンドは、断りが無ければリポジトリのフォルダ（`/Users/sanchez/Desktop/Odyssey-TradingResearch`）で実行する。2 台とも同じ場所にする。

## 守ること

1. Voyager Research Engine は、最後（順 10）まで、人間の停止（`HUMAN_PAUSE`）のままにする。引っ越しが終わるまで、新しいカードを取り出さない。
2. 2 台で同時に launchd に登録しない（同じ issue と同じブランチを触る）。
3. 不合格・確かめられない項目が 1 つでもあれば、次へ進まずに止める。
4. 引っ越しのツールは、写さない・消さない・登録しない。今の Mac の物を消すか・初期化するかは、引っ越しの後に人間が決める。**バックアップは持たない決まり（D71-3 = C）なので、今の Mac の物は、消すまでは、ただ 1 つの予備になる。**
5. 2024 年以降のデータのファイルは、暗号化したイメージの中でだけ運ぶ。

## 順 1〜5b: Mac Studio が届く前に、今の Mac で行うこと

**順 1〜4 を始める前に、次の全部を確かめる**（D71 第3.2節・第3.3節の 1。1 つでも違えば始めない）。

1. Voyager Research Engine が全体の停止中（`uv run python -m tools.ops.research_runner status --repo .` に `HUMAN_PAUSE` が出る）。
2. 1 歩が実行中でない（`runs/runner/step.lock` が無い）。
3. 探索の実行が、今の Mac にも AWS にも 0 本。
4. AWS の計算機が 0 台（【人間】が AWS の画面で見る）。

**順 5b は、順 8 の PR が main に入り、作業をするチェックアウトで `git pull` した後に行う。** イメージを初めて開く前に、開く場所を Claude に読ませない設定が入っている必要がある（D71 第3.12節の 5）。

| 順 | すること | だれが | コマンド |
|---|---|---|---|
| 1 | S3 の一覧を保存し、研究の保存先を `~/odyssey_s3_return/` に下ろす。試行台帳の最新を下ろす。順 3 の PR を main に入れ、`git pull` した後に行う | 人間 | 順 3・順 4 の PR のツールが出す命令 |
| 2 | 下ろした物を照合し、`data/` と `runs/` に戻し、場所の記録に書く | Claude | 順 3 の PR のツール |
| 3 | 試行台帳が、S3 の最新・origin/main・実行用の worktree で同じことを確かめる | Claude（足りない行の PR の merge は人間） | 順 4 の PR のツール |
| 4 | 台帳の保存先への書き込みを止め、もう一度順 3 の比べをする。試行台帳の宣言の PR、計算の場所の PR の順に merge する | 人間 | 順 4 の PR のツールが出す命令 |
| 5 | AWS と S3 を呼ばないことを、組み立てた Voyager Research Engine を通すテストで確かめる（本物の 1 歩は実行しない） | Claude | 計算の場所の PR に書く |
| 5b | 封印のイメージを作り、写して照合する。S3 の `sealed/` を手元と照合する。**この後、引っ越しが終わるまで、封印の取得と受入れを行わない**（行ったら、この順をやり直す） | 人間 | 順 8 の PR のツール |

順 5b の後に、次を行っておくと、当日の待ちが減る。

1. 【人間か Claude】写す物の名前と大きさだけを調べる（中身は読まない。写す命令は出ない）。

   ```
   git fetch --prune origin
   uv run python -m tools.ops.mac_migration plan --names-only --out ~/odyssey_mac_migration/names_<日付>
   ```

2. 【人間】出たレポート（`report.md`）を見て、次を決める。
   - origin に無いコミットを持つブランチ・stash・未コミットの変更のある worktree を、push するか捨てるか。
   - ほかの `~/odyssey_*` のうち、写す物（`--also odyssey_…` で足す）。見分けられる範囲は 2 つに分かれる。中に `data/` というフォルダがあれば、その下には、リポジトリの `data/` と同じ見分けが当たる（下の 4）。**それ以外の中身は、封印の形の名前を除くだけで、2024 年以降の値があるかをツールは見分けられない。** 含む物は `--also` で足さず、封印のイメージに入れる。

3. 【人間】リポジトリの `data/` の中の「2024 年以降を含まないと確かめられない」物は、全部、封印のイメージに入れる（順 8 の PR のツールの一覧に入る）。**リポジトリの `data/` に、イメージの一覧に無いその種類の物が 1 つでも残ると、写す前の一覧は作れない。** 暗号化しない形で写す道は無い。イメージの一覧に、ふだんの研究が読む研究期間の物が入っていても止まる（イメージを閉じると欠けるため）。止まったら、人間に知らせる（D71 第3.12節の 2）。
4. 退避の写し（`~/odyssey_s3_return/`）と、`--also` で足したフォルダの中の `data/` の下にも、同じ見分けが当たる。研究期間だけと確かめられた物のほかは写らず、`not_copied.tsv` に出る（こちらは、あっても止まらない）。

**大きさの注意**（2027-01-01 に名前と大きさだけを調べた値）: run の詳細は、今の Mac ではファイルシステムの圧縮が効いていて 14.5 GB だが、中身の長さは 114.6 GB ある。`rsync` はこの圧縮を引き継がないので、Mac Studio では 115 GB 前後を使う見込み。

下見のレポートの「合計」に、封印のイメージのファイルの大きさは入らない。順 6 の検査には、`ls -l <封印のイメージのファイル>` の大きさを足した数を渡す。

## 順 6: Mac Studio を用意する

### 6.1 最初の設定【人間】

1. アカウント名（ホームフォルダの名前）を **`sanchez`** にする。違う名前にすると、Claude に読ませない設定が、知らせずに効かなくなる。
2. iCloud の「デスクトップと書類」の同期を切る（システム設定 → Apple アカウント → iCloud → iCloud Drive）。リポジトリが iCloud に上がるのを防ぐ。
3. macOS の自動の更新を切る（システム設定 → 一般 → ソフトウェアアップデート → 自動アップデート の全部の項目）。理由は、下の「更新するときの決まり」。

2 と 3 は、6.4 の検査が設定を読んで見る。読めなければ「人間が目で確かめる」と出るので、上の画面で見る。

### 6.2 ソフトウェア【人間】

版は、今の Mac と同じか新しい物にする（今の Mac の版は、それぞれ `--version` で見る）。

1. `xcode-select --install`（git が入る）
2. Homebrew（公式のページの命令）
3. `brew install uv gh awscli node`
4. Claude Code（公式のページの命令）

どれも Apple シリコン用を入れる（Homebrew の場所が `/opt/homebrew`）。AWS の CLI は、封印の定期取得のためだけに使う。

### 6.3 認証【人間】

値は写さずに、Mac Studio で登録し直す。

1. `gh auth login`、続けて `gh auth setup-git`
2. `git config --global user.name …`、`git config --global user.email …`（今の Mac と同じ値）
3. `claude` を起動してログインする
4. キーチェーンの API キー 2 つ。値は、聞かれたときに貼る（命令の行に書かない）:

   ```
   security add-generic-password -a odyssey -s odyssey-claude-evaluator -w
   security add-generic-password -a odyssey -s odyssey-claude-audit -w
   ```

5. AWS のプロファイルは、封印の定期取得用の `odyssey-mt5-probe` だけを入れる。**Voyager Research Engine 用の `odyssey-runner` と、移行用の `odyssey-migrator` は入れない。**

### 6.4 clone と、写す前の検査【人間】

```
mkdir -p ~/Desktop && cd ~/Desktop
git clone https://github.com/ShinIwasaki7/Odyssey-TradingResearch.git
cd Odyssey-TradingResearch
uv sync
uv run python -m tools.ops.mac_migration preflight --copy-bytes <下見のレポートの「合計」の大きさ ＋ 封印のイメージのファイルの大きさ>
```

**不合格が 1 つでもあれば、写さない。**「人間が目で確かめる」が残ったら（終了コード 3）、その画面を見て、切れていると確かめてから進む。見る項目: ソフトウェアの場所、arm64、Python の版、ユーザー名とリポジトリの場所、clone の状態、認証（あるかどうかだけ。`git push --dry-run` は何も送らない）、ディスクの空き、launchd に登録していないこと、macOS の自動の更新と iCloud の同期が切れていること。

手元だけの Claude Code の設定（`.claude/settings.local.json`）は写らない。要る物を、人間が Mac Studio で入れ直す。

## 順 7: 写して、照合する

### 7.1 今の Mac の launchd の登録を外す【人間・今の Mac】

```
launchctl bootout gui/$(id -u)/local.odyssey.research-runner
launchctl bootout gui/$(id -u)/local.odyssey.research-progress
mkdir -p ~/odyssey_launchd_old
mv ~/Library/LaunchAgents/local.odyssey.research-*.plist ~/odyssey_launchd_old/
```

定義のファイルも移すのは、残すと次のログインでまた登録されるため。

### 7.2 一覧を作る【人間・今の Mac】

封印のイメージを閉じてから実行する。

```
git fetch --prune origin && git pull --ff-only
uv run python -m tools.ops.mac_migration plan \
  --out ~/odyssey_mac_migration/<日付> \
  --image <封印のイメージのファイル> \
  --sealed-list <順 8 の PR のツールが出した一覧の JSON> \
  --target sanchez@<Mac Studio の名前>.local \
  [--also <足して写す物>]...
```

- `--sealed-list` と `--image` が無ければ止まる。
- git で管理する `data/` の記録（snapshot の閲覧の記録など）が main と違うか main に無いときも止まる。PR で main に入れてからやり直す。
- `runs/viewer/` は写さない。画面は作り直せる。段の記録の「初めて見た時刻」は数え直しになるが、進行状況の画面の経過の表示だけに効く。
- 「止める理由」が 1 つでもあれば、一覧も命令も出ない。直してから、別の `--out` でやり直す。
- 通ると、`before.json`（写す物の名前・大きさ・SHA-256）、`not_copied.tsv`（写さない物の全部）、`report.md`、`rsync_commands.txt` ができる。115 GB を読むので時間がかかる（未計測）。
- **この後、照合が終わるまで、今の Mac で研究のファイルを変えない。**

### 7.3 写す【人間】

1. 2 台を同じネットワークにつなぐ（有線が速い）。
2. Mac Studio で、システム設定 → 一般 → 共有 → リモートログイン をオンにし、「リモートユーザにフルディスクアクセスを許可」もオンにする（写し先が `~/Desktop` の下なので要る見込み。未確認）。
3. 今の Mac で、`rsync_commands.txt` の 4 つの命令を上から順に実行する（リポジトリ、ホームフォルダ、封印のイメージ、一覧のフォルダ）。途中で切れたら、同じ命令をもう一度実行する（写し終えた物は飛ばす）。
4. リモートログインは、7.4 の照合が合格するまでオンのままにし、7.5 でイメージを開く前に切る。

**リモートログインを切った後で、また写すとき**（写し直し、順 8 の 3 の出力の写しなど）は、いつもこの順で行う:

1. 封印のイメージを閉じる（閉じていることを確かめる）。
2. リモートログインと「リモートユーザにフルディスクアクセスを許可」を入れ直す。
3. 今の Mac から `rsync` で写す。一覧にある物を写し直したときは、7.4 の照合が合格するまでやり直す。
4. 両方を切る。
5. イメージを開き、7.5 の 4 の写した後の検査をもう一度実行する（`--after` に渡す一覧も、そこに書いたとおり）。終わったらイメージを閉じる。

### 7.4 照合する【人間か Claude・Mac Studio】

```
D=~/odyssey_mac_migration/<日付>
uv run python -m tools.ops.mac_migration hash --before $D/before.json --out $D/after.json
uv run python -m tools.ops.mac_migration compare --before $D/before.json --after $D/after.json --recopy $D/recopy
```

不合格なら、出た命令で合わない物だけを写し直し、`--out` と `--recopy` を別の名前にして `hash` からやり直す。リモートログインをもう切っていたら、7.3 の「また写すとき」の順で行う。

### 7.5 実行用の worktree、封印のリンク、写した後の検査【人間・Mac Studio】

1. 実行用の worktree を作る: `git fetch origin && git worktree add -B runner/exec .claude/worktrees/runner-exec origin/main`
2. **封印のイメージを開く前に、リモートログインをオフにする**（「リモートユーザにフルディスクアクセスを許可」もオフにする）。
3. 封印のイメージを開き、リンクを張る（順 8 の PR のツール）。
4. イメージを開いたまま、写した後の検査を実行する:

   ```
   uv run python -m tools.ops.mac_migration postcheck --before $D/before.json --after $D/after.json
   ```

   **`--after` には、7.4 の照合が合格した方の一覧を渡す。** 写し直して `hash` をやり直したときは、別の名前になっている。

5. イメージを閉じる。

**全部が合格してから、順 8 へ進む。** リモートログインが入ったままイメージを開いていると、検査はその組み合わせを不合格の理由に出す。リンクの先は、`configs/sealed/disk_image.yaml` の `mount_point`（人間が決める、イメージの開く場所）の下かを見る。設定が無ければ不合格になる。

「イメージを閉じても、ふだんの研究が読む物が欠けない」は、写した `data/` の物と git で管理する目録が、リンクを通らない実物かどうかで見る。イメージを開いたままで確かめられる。

launchd に登録するのは、最後に実行した検査が全部合格した後（順 9）。「今の Mac の launchd の登録が外れている」は、一覧を作った時点の記録で見る。順 9 の直前に、今の Mac でもう一度確かめる。

## 順 8: 同じ結果が出るかを確かめる【Claude・Mac Studio】

1. 人工のデータの固定値のテスト:

   ```
   uv run --frozen pytest -q tests/integration/app/test_mt5_run_identity.py \
     tests/integration/app/test_artifact_tree_identity.py \
     tests/integration/app/test_search_artifact_identity.py \
     tests/integration/app/test_search_artifact_identity_trending.py tests/golden
   ```

   落ちたら、期待値を変えずに止め、人間に問う（D71-1 の問い直し）。
2. 全部のテスト: `uv run --frozen pytest -q`。落ちたら、原因を調べて人間に報告する。
3. **人間の go の後に**、本物のデータの 1 本を照合する（やり方の正本は [D37](../design/D37_cloud_execution_aws.md) 第8.2節）。2 台とも、同じコミットの、未コミットの変更の無いチェックアウトで、次を 1 回ずつ実行する。試行台帳は書かない形で、前と後に `git status --short research/` が空であることを見る。

   ```
   uv run --frozen odyssey-fx experiment run \
     --experiment configs/experiments/strategy_a_usdjpy_mt5_standard.yaml \
     --snapshots data/snapshots --out ~/odyssey_arm64_check/<intel か arm64> --repo-root .
   ```

   今の Mac の出力を、7.3 の「また写すとき」の 1〜4 の順で Mac Studio へ写す【人間】。写した後に比べる:

   ```
   uv run python -m tools.ops.regression_digest \
     --before ~/odyssey_arm64_check/intel/<run_id> --after ~/odyssey_arm64_check/arm64/<run_id>
   ```

   見るのは「一致・不一致・失敗」だけ。出力のフォルダを開いて成績を読まない。一致でなければ、切り替えずに止め、原因を調べた結果を添えて人間に報告する。
4. 【人間】7.3 の「また写すとき」の 5 を行う。**全部が合格になってから、順 9 へ進む。**
5. 1〜3 の結果と macOS の版を、D71 の追補に記録する（値は書かない）。

## 順 9: launchd に登録する【人間】

1. **今の Mac で**、どちらも「Could not find service」になることを見る:

   ```
   launchctl print gui/$(id -u)/local.odyssey.research-runner
   launchctl print gui/$(id -u)/local.odyssey.research-progress
   ```

2. **Mac Studio で**、定義を出し直して登録する（今の Mac の定義は写さない。絶対パスが違うため）:

   ```
   mkdir -p ~/Library/LaunchAgents runs/runner/log runs/viewer
   uv run python -m tools.ops.research_runner launchd-plist --repo "$PWD" > ~/Library/LaunchAgents/local.odyssey.research-runner.plist
   uv run python -m tools.viewer.progress_page launchd-plist --repo "$PWD" > ~/Library/LaunchAgents/local.odyssey.research-progress.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.odyssey.research-runner.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.odyssey.research-progress.plist
   ```

3. 最初の起動（5 分以内）で、`uv` が「デスクトップフォルダ」に触れる許可を macOS が求めたら、許可する。窓が出ない・拒んだときは、システム設定 → プライバシーとセキュリティ → ファイルとフォルダ で `uv` をオンにする。`runs/runner/log/launchd.err.log` に「Current directory does not exist」が増えなければ効いている（詳しくは [D25](../design/D25_research_runner_and_queue.md) 第2.4節の 2026-12-02 の注記）。
4. macOS の自動の更新が切れていることを、もう一度見る。
5. `uv run python -m tools.ops.research_runner status --repo .` が、人間の停止（`HUMAN_PAUSE`）を出すことを見る。

## 順 10: 再開する【人間】

再開の前に、順 8 の PR（封印のイメージ）が main に入っていることを確かめる。Voyager Research Engine の停止の issue に「続ける」と答える。

再開の後の片づけ（D71 第3.11節）: AWS の資源は、Mac Studio で最初のカードが終わりの段に着いた後に、人間が消す。

## 止まったとき

| 場面 | すること |
|---|---|
| 写している途中で切れた | 同じ `rsync` の命令をもう一度実行する |
| 一覧を作った後に、今の Mac のファイルが変わった | 7.2 からやり直す（`--out` は別の名前） |
| 今の Mac で Voyager Research Engine を再開した | 取り出したカードが全部終わりの段に着くまで待ち、順 7 を初めからやり直す。Mac Studio では登録しない |
| 封印の取得か受入れを行った | 順 5b からやり直す |
| 写した後の検査に落ちた | その項目を直して、検査をやり直す。登録しない。写し直すときは、7.3 の「また写すとき」の順で行う |

ほかの場面は D71 第5.1節の表による。

## Mac Studio の到着が遅れたとき・確認が通らないとき（D71 の仮決定 22）

- 順 5 まで終わっていれば、今の Mac で再開してよい（計算の場所は Mac だけになっている）。再開するかは人間が決める。
- 順 7.1 で外した登録は、今の Mac で `launchd-plist` の定義を出し直して戻す。**Mac Studio に登録していないことを先に確かめる。**
- 再開したら、取り出したカードが全部終わりの段に着くまで、引っ越しを始めない。

## macOS と実行環境を更新するときの決まり（D71 第3.13節、D71-7 = A）

対象は、Mac Studio の macOS・`uv`・Python・依存。自動の更新は切ったままにする。macOS の更新は実行環境の要約値に出ないので、この手順を守らないと、計算の環境が変わったことに気づけない。

1. 【人間】Voyager Research Engine を止め、進行中のカードが 0 枚になるのを待つ。
2. 【Claude】更新の前に、順 8 の 1 の固定値のテストを実行し、`sw_vers -productVersion` の版と一緒に記録する。
3. 【人間】更新する。
4. 【Claude】更新の後に、同じテストを実行し、版と結果を記録する。
5. 通れば、人間が再開する。通らなければ、再開せずに止めて、人間に知らせる。

安全上の緊急の更新が要るときは、進行中のカードをどう扱うかを、そのときに人間に問う。`uv` を更新すると、デスクトップフォルダの許可を求め直される見込みがある（D25 の注記。未確認）。

記録する所（1 回に 1 行）:

| 日 | 更新した物 | 前の版 | 後の版 | 前のテスト | 後のテスト |
|---|---|---|---|---|---|

## 確かめていないこと

1. 新しい macOS に入っている `rsync`（openrsync）が受け側のとき、`--files-from` の命令が通ること。通らなければ、Mac Studio に Homebrew の `rsync` を入れ、命令に `--rsync-path=/opt/homebrew/bin/rsync` を足す。
2. 写す時間と、SHA-256 の計算の時間。
3. リモートログインの許可だけで `~/Desktop` の下に書けること。
4. 通しの実行（人工のフォルダのテストだけを行った）。
