# 今の Mac から Mac Studio への引っ越しの手順書

研究の計算と記録を Mac Studio 1 台に移す手順。**何をするか・順番の正本は [D71](../design/D71_mac_studio_unification.md) 第4節**で、この文書は、だれが・どのコマンドを・どの順で実行するかを書く。食い違ったら D71 に従う。

- 作成: 2027-01-01（D71 第6節の順 5 の PR）。まだ 1 回も通しで実行していない。
- AWS を呼ぶ命令・イメージを作る命令・消す命令は、ツールが文として出す。**実行するのは人間だけ**で、ツールも Claude も実行しない。
- `<…>` は、自分の値に置き換える所。
- 【人間】【Claude】は、実行する人。AWS の命令、launchd、認証、macOS の設定、封印のイメージを開く操作、写す操作は、人間だけが行う。
- コマンドは、断りが無ければリポジトリのフォルダ（`/Users/sanchez/Desktop/Odyssey-TradingResearch`）で実行する。2 台とも同じ場所にする。

## 守ること

1. Voyager Research Engine は、最後（順 10）まで、人間の停止（`HUMAN_PAUSE`）のままにする。引っ越しが終わるまで、新しいカードを取り出さない。
2. 2 台で同時に launchd に登録しない（同じ issue と同じブランチを触る）。
3. 不合格・確かめられない項目が 1 つでもあれば、次へ進まずに止める。
4. 引っ越しのツールは、写さない・消さない・登録しない。今の Mac の物を消すか・初期化するかは、引っ越しの後に人間が決める。**バックアップは持たない決まり（D71-3 = C）なので、今の Mac の物は、消すまでは、ただ 1 つの予備になる。**
5. 2024 年以降のデータのファイルは、暗号化したイメージの中でだけ運ぶ。

## 順 1〜5b: Mac Studio が届く前に、今の Mac で行うこと

**【2027-01-02 注記】この節のコマンドのうち、次の物は、切り替え専用のツールを消す PR（D71 第6節の順 10）が main に入った後は、main に無い**: `tools.ops.bring_home`、`tools.ops.ledger_return`、`tools.ops.sealed_image` の `s3-commands`・`compare-s3`。その PR は、**順 5b が合格で終わった後に**、順 5d で入れる。先に入っていたら、順 1〜5b を始めずに、人間に知らせる。`tools.ops.sealed_image` のほかのコマンドは残る。順 5b をやり直すときは、順 5b の最後の「やり直すとき」に従う。

**順 1〜4 を始める前に、次の全部を確かめる**（D71 第3.2節・第3.3節の 1。1 つでも違えば始めない）。

1. Voyager Research Engine が全体の停止中（`uv run python -m tools.ops.research_runner status --repo .` に `HUMAN_PAUSE` が出る）。
2. 1 歩が実行中でない（`runs/runner/step.lock` が無い）。
3. 探索の実行が、今の Mac にも AWS にも 0 本。
4. AWS の計算機が 0 台（【人間】が AWS の画面で見る）。
5. 実行記録の PR（ブランチ `runner/exec` から main への PR）が 0 件（【人間】が GitHub で見る。D37 第5.4.5.1節の、D71 の仮決定 83）。
6. 行が正本に届かない所の直し（D71 第7.6節の PR）が main に入っている（人間の決定 107 = A）: `git fetch origin && git grep -c -e '"--ledger-root"' origin/main -- tools/ops/hypothesis_cards/cli.py` が、1 以上の数を出す。順 4 の途中で止まらないように、ここでも見る。
7. 台帳の検査の停止（`LEDGER_CHECK_FAILED`）が出ておらず、S3 の写しとの食い違いの印が無い【印を見るのは人間】。見方は、順 4 の 3 の 2 つ目と 3 つ目。宣言の PR を merge する直前に、もう一度確かめる。

**順 1〜4 の途中では再開しない**: 始めたら、順 4 の 4（計算の場所の PR の merge）まで続けて行い、その途中では、Voyager Research Engine を再開しない。とくに、順 4 の 3（試行台帳の宣言の PR）と 4（計算の場所の PR）は、続けて入れる。その間は、AWS に回ったカードの探索を起動できず、カードが止まるためである。途中で止める必要が出たら、どこまで進んだかを添えて人間に知らせる。戻り先は、設計書（D71 第5.1節）の表にある場面は表のとおりにし、表に無い場面だけ、司令塔がコードで確かめた案を添えて、人間が決める。

**順 5b は、順 8 の PR が main に入り、作業をするチェックアウトで `git pull` した後に行う（2027-01-02 に main に入った）。** イメージを初めて開く前に、開く場所を Claude に読ませない設定が入っている必要がある（D71 第3.12節の 5）。

| 順 | すること | だれが | コマンド |
|---|---|---|---|
| 1 | S3 の一覧を保存し、研究の保存先を `~/odyssey_s3_return/` に下ろす。試行台帳の最新を下ろす。作業をするチェックアウトで `git pull` した後に行う | 人間 | 下の「順 1」 |
| 2 | 下ろした物を照合し、`data/` と `runs/` に戻し、場所の記録に書く | Claude | 下の「順 2」 |
| 3 | 試行台帳が、S3 の最新・origin/main・実行用の worktree で同じことを確かめる | Claude（足りない行の PR の merge は人間） | 下の「順 3」 |
| 4 | 台帳の保存先への書き込みを止め、もう一度順 3 の比べをする。試行台帳の宣言の PR、計算の場所の PR の順に merge する | 人間 | 下の「順 4」 |
| 5 | AWS と S3 を呼ばないことを、組み立てた Voyager Research Engine を通すテストで確かめる（本物の 1 歩は実行しない） | Claude | 下の「順 5」 |
| 5b | 封印のイメージを作り、写して照合する。S3 の `sealed/` を手元と照合する。**この後、引っ越しが終わるまで、封印の取得と受入れを行わない**（行ったら、この順をやり直す） | 人間 | 下の「順 5b」 |
| 5c | 順 5b の照合が合格で終わったら、Voyager Research Engine 専用の AWS の鍵を無効にする（消さない） | 人間 | 下の「順 5c」 |
| 5d | AWS のコードを消す PR 3 本を merge する。7.2 に間に合わなければ、待たずに順 6・7 へ進む | 人間（merge） | 下の「順 5d」 |

### 順 1: S3 から下ろす【人間】

1. S3 の物を戻すツールで、始める前の検査をし、命令を出す（検査に落ちたら、命令は出ない）:

   ```
   uv run python -m tools.ops.bring_home commands --profile <人間が使う AWS のプロファイル>
   ```

2. 出た命令を、上から順に実行する。中身は、AWS の計算機が 0 台かを見る → フォルダを作る → 一覧を保存する → 大きさと空きを見る（`bring_home listing`）→ `sealed/` のほかの全部を下ろす。最初の命令は、計算機の一覧を出すだけで、自動では止まらない。**`[]` でなければ、人間がそこで止める。** `bring_home listing` が「ディスクの空きが足りない」と出したときも、そこで止める。途中で切れたら、最後の命令をもう一度実行する。
   **2027-01-02 の注記（実際に行った形）**: 出た命令のうち、バケットの全部の一覧と、全部を下ろす命令は、バケットの全部を一覧できる権限が要る。`odyssey-runner` は、`data/`・`runs/`・`jobs/` の中しか一覧できず、`AccessDenied` になった。一覧は、管理者の AWS CloudShell で同じ命令を実行して `~/odyssey_s3_return/listing.json` に置き、下ろすのは、フォルダごとに行った（`migration/` は `odyssey-migrator`）。記録は D71 の付録 D。
3. 試行台帳を戻すツールの命令を出し、**「■ 1. 台帳の最新を下ろす」だけ**を実行する（■ 2 からは順 4）:

   ```
   uv run python -m tools.ops.ledger_return commands
   ```

   下ろす先は `~/odyssey_ledger_return/`。同じ名前のファイルがあると、出た命令は止まる（上書きしない）。下ろし直すときは、`--folder <別のフォルダ>` を付けて命令を出し直し、順 3・順 4 のパスも、そのフォルダに読み替える。

   **出た命令の全部を、試行台帳の宣言の PR（順 4 の 3）を merge する前に、ファイルに残す**。merge した後は、`ledger_return commands` が「もう手元のファイルになっている」と出して終了コード 2 で止まり、書き込みを元に戻す命令（出力の最後の「■ 元に戻すとき」）を出せなくなるためである。次の命令は、同じ名前のファイルがあれば、上書きせずに止まる（`--folder` を付けて出し直したときは、`commands` の後ろに同じ `--folder` を付け、保存先もそのフォルダに変える）:

   ```
   out=$(uv run python -m tools.ops.ledger_return commands) && mkdir -p ~/odyssey_ledger_return && (set -C; printf '%s\n' "$out" > ~/odyssey_ledger_return/commands.txt)
   ```

### 順 2: 照合して、`data/` と `runs/` に戻す【Claude】

```
uv run python -m tools.ops.bring_home verify
uv run python -m tools.ops.bring_home restore
uv run python -m tools.ops.bring_home restore --go --no-aws-machines
uv run python -m tools.ops.bring_home check
```

- 2 行目は下見で、何も置かない。数と、止める理由を見てから 3 行目へ進む。途中で止まったら、3 行目をもう一度実行する（置き終えた物は、SHA-256 を確かめて飛ばす）。
- `verify` が合わないときは、順 1 の 2 の命令へ戻る。「下ろしていない」「大きさが一覧と違う」なら、最後の命令（`aws s3 sync`）をもう一度実行する。「一覧を保存した後に AWS で実行された」「下ろした物が、一覧に無い」なら、命令を全部、初めから実行し直す（一覧は新しい物に置き換わる）。このとき `bring_home listing` は、下ろし済みの分も要る空きに数えるので、足りていても「ディスクの空きが足りない」と出ることがある。`listing` は数を出すだけで、次の命令を止める仕組みは無い。出た「下ろす物」から下ろし済みの大きさ（`~/odyssey_s3_return/bucket/` の大きさ）を引いた分に 25 GB を足しても、空きに収まるかを人間が見て、収まれば次の命令へ進む。収まらなければ、そこで止める。それでも「一覧に無い」が残るのは、S3 から無くなった物の写しなので（命令は手元の物を消さない）、人間に知らせる。SHA-256 が記録と違うときも、人間に知らせる。
- **`--no-aws-machines` は、人間が AWS の計算機が 0 台であることを確かめた後にだけ付ける。**
- git で管理するファイル（snapshot の閲覧の記録など）が S3 の写しと違って止まったら、どちらが新しいかを、名前と大きさと git の履歴で**人間が見て決める**。ツールは、git で管理するファイルを置かない（D71 第3.3節の注記）。S3 の方が新しければ、その中身を PR で main に入れ、`git pull` の後に 2 行目からやり直す。**手元の方が新しいときは、今のツールでは先へ進めない**（中身が違う物が 1 つでもあると、`restore` は何も置かない）。退避の写しを書き換えて合わせることはせず、止めて人間に知らせる。
- `check` が合格（終了コード 0）になるまで、計算の場所の PR を merge しない。
- `check` が合格したら、日付・コマンド・終了コード・結果の 1 行（合格か不合格か。値は書かない）を、D71 の付録 D（main にある）に記録する【Claude】。順 4・順 5b の記録と合わせて 1 本の PR にし、順 5d の前に main に入れる。間に合わなければ、順 8 の後・順 8b の前に入れる。**7.2 から順 8 の終わりまでの間は、記録の PR も merge しない**（順 5d の 3 と同じ理由。D71 の仮決定 164）。

### 順 3: 試行台帳の 3 つが同じかを確かめる【Claude】

```
uv run python -m tools.ops.ledger_return compare --s3-file ~/odyssey_ledger_return/trial_ledger_1.jsonl
```

**`--s3-file` には、いつも、いちばん新しく下ろしたファイルを渡す**（上は 1 回目の名前。順 4 の後に戻ってきたときは違う）。「結果: 同じ」（終了コード 0）になるまで、順 4 へ進まない。ほかの結果のときの進め方（正本は [D37](../design/D37_cloud_execution_aws.md) 第5.4.5.1節の注記の、D71 の仮決定 58・82・84）。直すのはツールの外で、**人間の go の後に司令塔が行う**。台帳の行の中身は開かない。

| 出た結果 | すること |
|---|---|
| S3 が長い（origin/main に行が足りない） | 下の手順で、足りない行を足すだけの PR を main に入れてから、比べ直す |
| 実行用の worktree が古い（S3 と origin/main は同じ） | 実行用の worktree を `origin/main` まで早送りしてから、比べ直す |
| 実行用の worktree に、コミットしていない変更がある | そのファイルが S3 か `origin/main` と同じだとツールが出したときだけ、`HEAD` の版に戻し、足りない行の PR が main に入った後に早送りする。**どちらとも違うときは、戻さずに止めて人間に知らせる** |
| 止める（人間に知らせる） | 何も変えずに、人間に知らせる |

足りない行を main に入れる PR の作り方:

1. 差分のファイルを、リポジトリの外に書く:

   ```
   uv run python -m tools.ops.ledger_return patch --s3-file ~/odyssey_ledger_return/trial_ledger_1.jsonl --out ~/odyssey_ledger_return/missing_rows.patch
   ```

   `--out` のファイルがもうあると、止まる。2 回目からは別の名前（`missing_rows_2.patch` など）にし、下の 2 でもその名前を使う。

2. 人間の go の後に、`origin/main` から作った worktree で `git apply ~/odyssey_ledger_return/missing_rows.patch` を実行し、PR を作る。差分の中身は開かない。見るのは、行数と、当てた後の SHA-256 がツールの出した値と同じことと、CI の台帳の検査（追記だけ）の結果。
3. いつものレビュー（Codex と設計適合レビュー）を当て、人間の答えの後に merge する。

### 順 4: 書き込みを止めて、宣言を切り替える【人間】

1. 順 1 の 3 で出した命令の **■ 2（書き込みを止める。管理者の AWS CloudShell）→ ■ 3（止まったことを確かめる。`AccessDenied` と出れば止まっている）→ ■ 4（下ろし直す）** を、順に実行する。■ 2 の最後に出る時刻を控える。始める前に、命令を残したファイル（順 1 の 3 の `commands.txt`）があることを見る。無ければ、ここで残す（命令を出せるのは、3 の merge の前だけ）。
2. もう一度確かめる【Claude】:

   ```
   uv run python -m tools.ops.ledger_return recheck --first ~/odyssey_ledger_return/trial_ledger_1.jsonl --s3-file ~/odyssey_ledger_return/trial_ledger_2.jsonl
   ```

   終了コード 0 なら、3 へ進む。0 でなければ、merge せずに、下の「`recheck` が同じと出さないとき」へ進む。
3. 次の 3 つを確かめてから、試行台帳の宣言の PR を merge する。1 つでも満たさなければ、merge せずに、人間に知らせる（D71 第3.2節の 2027-01-02 の注記）。

   - **行が正本に届かない所の直し（D71 第7.6節の PR）が main に入っている**（もう一度確かめる）: `git fetch origin && git grep -c -e '"--ledger-root"' origin/main -- tools/ops/hypothesis_cards/cli.py` が、1 以上の数を出す。何も出なければ merge しない（人間の決定 107 = A）。
   - **台帳の検査の停止が出ていない**（もう一度確かめる）: `uv run python -m tools.ops.research_runner status --repo .` の出力の、「全体」の行にも、カードの行にも、`LEDGER_CHECK_FAILED` が無い（この出力に成績の値は出ない）。
   - **S3 の写しとの食い違いの印が無い**（もう一度確かめる）【人間】: `cat runs/runner/state/cloud/ledger_mirror.json` を実行し、`broken` が `false` であることを見る（ファイルが無いときも、印は無い）。**Claude はこのファイルを開かない**（`runs/` の中のため）。この印を出すコマンドは無い。`status` に停止が出ていなくても、印だけが残ることがある。`ledger_return` の `compare`・`recheck` も、3 つの台帳を比べるだけで、この印は見ない。

   `broken` が `true` のときは、ファイルを手で書き換えない。宣言が S3 の間なら、食い違いが無くなった後の Voyager Research Engine の 1 歩が S3 の台帳を写し直し、`false` に戻す（コードの読み）。宣言を切り替えた後は、戻す処理が動かない。

   **戻した記録の残し方**（D71 の仮決定 85）: 3 つの台帳の行数・バイト数・SHA-256、書き込みを止めた時刻、最後の `recheck` の結果を、この PR の本文に書く【Claude】。merge の後に、D37 第5.4.5.1節の「切り替えの記録」に足す【Claude】。
4. 順 2 の `bring_home check` をもう一度実行し、合格なら、計算の場所の PR を merge する。この回の合格も、順 2 と同じ形で記録する【Claude】。

**`recheck` が同じと出さないとき**。どちらの場合も、**止めた書き込みは、止めたままにする**（元に戻す命令を実行しない）。

- **「S3 の台帳が、書き込みを止める前に下ろしたファイルから変わっている」と出たとき**: 1 回目に下ろしてから書き込みを止めるまでの間に、行が足された。**止めて、変わっていたことを人間に知らせる。人間の go の後に**、後で下ろしたファイルを新しい基準にして、1 へ進む。
  1. 順 3 を、2 回目のファイルで行う【Claude】: `compare --s3-file ~/odyssey_ledger_return/trial_ledger_2.jsonl`。S3 が長ければ、`patch` も同じ `--s3-file` にし、`--out` は別の名前にする。PR が main に入り、実行用の worktree を合わせて、`compare` が「結果: 同じ」になるまで続ける。「結果: 止める」なら、人間に知らせる。
  2. 別のフォルダを指定して命令を出し直し【Claude】、**■ 1 だけ**を実行する【人間】。■ 2・■ 3 はもう済んでいるので、実行しない:

     ```
     uv run python -m tools.ops.ledger_return commands --folder ~/odyssey_ledger_return_2
     ```

     ファイルは `~/odyssey_ledger_return_2/trial_ledger_1.jsonl` にできる。この命令の出し直しも、試行台帳の宣言の PR を merge する前だけできる。
  3. 2 回目のファイルを基準にして、もう一度確かめる【Claude】:

     ```
     uv run python -m tools.ops.ledger_return recheck --first ~/odyssey_ledger_return/trial_ledger_2.jsonl --s3-file ~/odyssey_ledger_return_2/trial_ledger_1.jsonl
     ```

     終了コード 0 なら、上の 3 へ進む。書き込みを止めた後なので、ふつうは 1 回で収まる。また「変わっている」と出たら、書き込みが止まっていない。■ 3 の命令で確かめ直し、人間に知らせる。
- **S3 は変わっておらず、main か実行用の worktree だけが違うとき**: 順 3 の表のとおりに直し（`--s3-file` は 2 回目のファイル）、同じ `recheck` の命令をもう一度実行する。下ろし直しは要らない。

### 試行台帳の宣言を切り替えた後の、手で実行するコマンド

順 4 の 3 の後は、Mac Studio に移って再開した後も、試行台帳の正本は、実行用の worktree（`.claude/worktrees/runner-exec`）の台帳である。手で実行するコマンドの行も、次のようにして正本に入れる（D71 第7.6節）。

- **始める前に**、ふだん `git pull` を実行しているフォルダと、実行用の worktree を、宣言の PR を含む main に合わせる。実行用の worktree だけが古いと、後から当てるツールは 1 枚も実行せずに止まる。ふだんのフォルダが古い（宣言が S3 のまま）と、止めた S3 へ書きに行って失敗し、失敗したカードとして記録に残る。
- **引っ越しの後は、今の Mac で、探索・事前スクリーニング・段を手で実行しない**。今の Mac に残る実行用の worktree は検査に通るが、行は Mac Studio の正本に届かない（D71 の仮決定 114）。
- `uv run python -m tools.ops.screening_backfill run`: ふだん `git pull` を実行しているフォルダで、今までどおり実行する。ツールが、行を実行用の worktree の台帳に書かせる。
- `experiment run`（探索をする設定）は、**手で実行しない**。Voyager Research Engine は、手で実行した探索の行を自分から main へ送らない。行が残っている間、次の探索・事前スクリーニング・審査は、知らせも出さずに待つ（D71 第7.6節の限界の 5）。どうしても要るときは、先に人間の go をもらい、次の 2 つを守る。
  - 実行用の worktree の中で、`--out <ふだんのフォルダ>`・`--snapshots <ふだんのフォルダ>/data/snapshots` を絶対パスで渡す。`--out` を省くと、成果物が実行用の worktree の `runs/` にでき、研究の画面や審査が読む場所に入らない。価格データのファイルは git で管理していないので、実行用の worktree には無い。
  - 終わったら、足された行を main に入れるまで、Voyager Research Engine を再開しない。入れ方（台帳の行だけを足す PR）は、そのときに人間に案を見せて決める。
- `experiment screen` を手で実行するときも、実行用の worktree の中で、`--snapshots` と `--out` を絶対パスで渡す。この行は、Voyager Research Engine が main へ送る。
- 探索も事前スクリーニングも、宣言が手元のほかの worktree では、何も書かずに終了コード 2 で断る。順 8 の 3 の `experiment run` は、台帳に書かない単一実行の設定なので、これらの注意は当たらない。
- 段の `run-stage`: `--ledger-root` に実行用の worktree を渡す（形は [D45](../design/D45_comparison_baselines.md) 第20.6.3節の 2027-01-02 の注記）。**いつも渡す**。段の worktree の宣言が手元なら、渡さなければ何も書かずに終了コード 2 で断る。段の worktree のコミットが切り替えの前なら、宣言は S3 のままなので、渡さなければ、断られずに、止めた S3 へ書きに行って失敗する（段は始まらず、終了コード 2）。
- それでも、行が正本でない台帳に書かれたと気づいたら、何も消さず・写さずに止めて、人間に知らせる。その行を捨てるか正本へ写すかは、そのときに人間が決める（D71 の仮決定 106）。
- `configs/runner/stages.yaml` は、切り替えで変えない（`enabled: true` のまま）。`false` にすると、その間に決まった段は「出せない」になり、`true` に戻しても自動では実行されない。

### 順 5: AWS と S3 を呼ばないことを確かめる【Claude】

順 4 の 4 の後に、作業をするチェックアウトで `git pull` してから実行する（約 30 秒。人工のデータだけを使い、AWS は呼ばない。本物の 1 歩は実行しない）:

```
uv run pytest -q tests/unit/tools/test_research_runner_no_aws_calls.py tests/unit/tools/test_research_runner_brought_home.py
uv run pytest -q tests/unit/tools/test_research_runner_compute.py -k shipped_file
grep -n '^store:' configs/ledger/trial_ledger_store.yaml
```

- 1 行目: リポジトリの `configs/runner/compute.yaml` で組み立てた Voyager Research Engine が、D71 第2.2節の表の呼び出しを 1 つずつ動かしても、新しいカードを取り出して 1 歩を続けても、AWS と S3 を 1 回も呼ばないこと。持ち帰ったカードを手元から読むこと。
  - 【2027-01-02 注記】順 5d の、Voyager Research Engine の AWS の部分を消す PR の後は、D71 第2.2節の表の呼び出しがコードに無いので、1 つずつ動かす部分はテストから除いた。boto3 の接続を偽物に替え、1 歩の間の呼び出しが 0 回であることを見る。命令は変わらない（D71 第7.13節の 214）。
- 2 行目: リポジトリの設定が `place: mac` だけで、`aws` と `auto` の項目が無いこと。
- 3 行目: `store: local` と出ること。1 行目のテストは、試行台帳の宣言が手元である形を、テストの中で作って確かめる。本物の宣言が S3 のままだと、試行台帳の読み書きだけは S3 を呼び続ける。

2 つのテストが合格し、3 行目が `store: local` なら、順 5b へ進む。テストが落ちたら、計算の場所の PR を戻し、原因を直す（D71 第5.1節）。`store: s3` と出たら、順 4 の 3 が終わっていない。先へ進まずに、人間に知らせる。

順 4 の 4 の後は、設定に研究の保存先の名前が無いので、`bring_home commands`（順 1 の命令を出すコマンド）は「研究の保存先が無い」と出て止まる。順 1 をやり直す必要が出たら、止めて人間に知らせる（D71 の仮決定 178）。順 5b の S3 の照合の命令は、研究の保存先の名前をこの設定から読まないので、今までどおり出せる。

### 順 5b: 封印のイメージを作り、写して、照合する【人間】

1. **先に**、イメージの名前を人間が決め、`configs/sealed/disk_image.yaml` の `mount_point` を `/Volumes/<名前>` にする小さい PR を main に入れて、`git pull` する（D71 第7.4節の 70）。PR は Claude が作り、merge は人間が決める。空のままだと、下のツールは止まる。
2. 入れる物の一覧を出し、ファイルに保存する（7.2 の `--sealed-list` に渡す）:

   ```
   mkdir -p ~/odyssey_mac_migration
   uv run python -m tools.ops.sealed_image list --json ~/odyssey_mac_migration/sealed_list.json
   ```

   終了コード 0 になるまで、3 へ進まない。次のどれかが 1 つでもあると終了コード 1 になる（一覧のファイルは、そのときも書かれる）。

   | 出た物 | 後のツールの扱い | すること |
   |---|---|---|
   | 止める物（`stops`。研究が読む保存先にある、知らない物など） | `copy` は何も写さずに止まる。7.2 の `plan` も、この一覧では止まる | 人間に知らせ、どう扱うかを決めてから、`list` をやり直す |
   | Claude に読ませない設定に無い物（`readable_by_claude`・`readable_by_claude_at_main`。手元の設定と、origin/main の設定の両方で見る） | `copy` は、どちらかの設定に無い物が 1 つでもあると、何も写さずに終了コード 2 で止まる。**7.2 の `plan` と、`sealed_image` のほかの命令（`verify`・`link`・`status` など）は、これを見ないので止まらない** | 出た名前を人間が見て、`.claude/settings.json` の断りに、その物を断る行（形は下）を足す小さい PR を先に main に入れる（PR は Claude が作り、merge は人間が決める）。`git pull` の後に `list` をやり直す |
   | 「main の設定では確かめられない」（`git fetch` などの失敗） | `copy` も、何も写さずに終了コード 2 で止まる | 原因（通信など）を直して、`list` をやり直す |

   読ませない設定は、イメージを初めて開く前に入っている必要がある（D71 第3.12節の 5）。前もって規則で書けなかった物（`data/raw/oanda_mt5/` の中の確かめられない物など。D71 第7.4節の 78）も、ここで実際の名前が分かるので、行に書ける。**行の形**: 絶対パスで書く（先頭の `/` は 2 つ）。ファイルなら `Read(//Users/sanchez/…/<名前>)`、フォルダなら末尾に `/**` を付けて `Read(//Users/sanchez/…/<フォルダ>/**)`。検査は、中のファイルの 1 つずつのパスに行が当たるかを見るので、フォルダの名前だけの行では当たらない。行が足りなければ、`list` がもう一度その物を出し、`copy` も写さずに止まる。読ませない設定に無い物は、#727 が `data/raw/oanda_mt5/` の `fetch_log.jsonl` の行を足したので、0 件の見込みである（2027-01-02 に、`list` と同じ関数を呼ぶ一時のスクリプトで、今の Mac を名前と大きさだけで調べた。本物の `list` は、まだ実行していない）。

   やり直すときは、`--json` を別の名前にする（上書きしない）。
3. イメージを作る・開く・閉じる命令を出し、出たとおりに「作る」から「開く」まで実行する。ファイルは `~/<名前>.sparseimage` にできる。作った直後に 1 回、閉じて開き直し、パスフレーズで開けることを確かめる。パスフレーズは、どこにも保存しない:

   ```
   uv run python -m tools.ops.sealed_image commands
   ```

4. 写す。元は消えない:

   ```
   uv run python -m tools.ops.sealed_image copy
   ```

5. S3 の `sealed/` の一覧を保存する命令を出して実行し、手元と比べる。移行の一覧は `~/odyssey_migration/<日付>/inventory.json` で、あるだけ全部を渡す:

   ```
   uv run python -m tools.ops.sealed_image s3-commands --out ~/odyssey_mac_migration/s3_sealed.json
   uv run python -m tools.ops.sealed_image compare-s3 --listing ~/odyssey_mac_migration/s3_sealed.json --inventory <移行の一覧> [--inventory <移行の一覧>]...
   ```

   S3 にしか無い物があれば、出た命令で、開いたイメージの中へ下ろし、`copy` と `compare-s3` をもう一度実行する。違う物・確かめられない物があれば（終了コード 1）、イメージを閉じて、先へ進まずに人間に知らせる。
6. `uv run python -m tools.ops.sealed_image verify` が通ったら、3 で出た「閉じる」命令で閉じる。
7. 5 の `compare-s3` と 6 の `verify` が合格で終わったら、日付・コマンド・終了コード・結果の 1 行（合格か不合格か。値は書かない）を Claude に伝える。Claude が D71 の付録 D（main にある）に記録し、順 2・順 4 の分と合わせて、順 5d の前に PR で main に入れる。間に合わなければ、順 8 の後・順 8b の前に入れる。**7.2 から順 8 の終わりまでの間は、記録の PR も merge しない**（D71 の仮決定 164）。順 5d と順 8b は、この記録を見て始める。コードを消す PR の (1) が入ると、`bring_home check` と `compare-s3` は、main のツールでは実行し直せない。

**順 5b をやり直すとき**（途中で止まった、封印の取得か受入れを行った、など）は、次の点が 1 回目と違う。

- イメージは作り直さない。3 の「作る」は飛ばし、「開く」から行う。`copy` は、写し終えた物を SHA-256 で確かめて飛ばす。
- 一覧は、2 の `--json` も 5 の `--out` も別の名前で作り、後の命令にも新しい方を渡す。
- 写した後に元が変わった物があると、`copy` は上書きせずに止まる。イメージの中の物を自分で消さず、イメージを閉じて、人間に知らせる。
- 7.2 の一覧をもう作っていたら、イメージが変わって使えないので、7.2 からやり直す。
- **S3 との照合（5）が使えるのは、順 5c の前まで**。鍵を無効にした後（使ったプロファイルの鍵が無効なとき）、コードを消す PR の (1) が main に入った後（ツールが main に無い）、順 8b の後（バケットが無い）は、そのままでは実行できない。前の照合が合格で終わっていれば、5 のほかだけをやり直す。合格で終わっていなければ、止めて人間に知らせる（D71 第4節の 2027-01-02 の改訂）。

**ツールは元を消さない。** 今の Mac の元を消す命令の文も出さない（初回に写した物のため。D71 第7.4節の 71 = B・91）。

### 順 5c: Voyager Research Engine 専用の鍵を無効にする【人間】

順 5b の 5 と 6 が合格で終わってから行う（D71 第3.11.1節）。S3 の物と資源は、まだ何も消さない。

1. AWS の画面に管理者でサインインし、IAM → ユーザー → `odyssey-runner` →「セキュリティ認証情報」→ 鍵の「アクション」→「無効化」を押す。**「削除」は押さない**（消すのは順 8b）。
2. `odyssey-migrator-user` にも鍵が残っていれば、同じに無効にする（D71 の仮決定 147）。順 5b をやり直すときは、要れば有効に戻し、終わったらまた無効にする。
3. **`odyssey-mt5-probe-operator` の鍵には触らない**（封印の取得用。残すと決めた。131 = A）。

順 4 の設定を S3 に戻す必要が出たら、先に `odyssey-runner` の鍵を「有効化」する。

### 順 5d: AWS のコードを消す PR を merge する【人間】

1. PR は 3 本で、D71 第3.11.5節の順に入れる。**順 5b が合格で終わる前に merge しない**（順 1〜5b のツールが main から無くなるため）。(1) の PR #733 は、順 5b が合格で終わるまで、司令塔からは merge を問わない。順 2・順 4・順 5b の合格の記録が main（D71 の付録 D）に入るまでは、人間の予約が有効でも merge しない（D71 の仮決定 163・164）。
   **2027-01-02 の注記**: D71 第3.11.5節の (2) を 3 本に分けたので、PR は全部で 5 本になる（切り替え専用のツール → 研究画面 → Voyager Research Engine → `tools/cloud/` の残り → `src/` の S3 の試行台帳と boto3）。この手順書の「AWS のコードを消す PR 3 本」「3 本とも」は、5 本の全部と読む（D71 の仮決定 189）。
2. 3 本とも入ったら、作業をするチェックアウトで `git pull` する。
   **2027-01-02 の注記**: Voyager Research Engine の AWS の部分を消す PR（5 本のうちの 3 本目）は、launchd が実行しているコードを大きく変えるので、この PR だけ、入れる前と後に `status` で確かめる（D71 の仮決定 236）。入れる前: Claude が伝える場所（その PR のコードの checkout）で `uv run python -m tools.ops.research_runner status --repo <ふだんのフォルダ>` を実行し、終了コードが 0 で、「全体」の行に `HUMAN_PAUSE` が出ることを見る。入れた後: ふだんのフォルダで、先に 2 つのログの行数を控える（`wc -l runs/runner/log/launchd.err.log runs/runner/log/launchd.out.log`。ログの行には時刻が無いため）。`git pull` し、10 分ほど待ってから、次の 3 つを見る。進行状況の画面の「最後に動いた時刻」（Voyager Research Engine が状態を保存した時刻）が `git pull` より後である（1 歩が途中で落ちても進むことがあるので、次のログも必ず見る。画面の上の「更新」の時刻は、1 歩が落ちても進むので、見る物にしない）。2 つのログの、控えた行数より後に増えた行に、「ツールの失敗」や例外（`Traceback`）が無い。`uv run python -m tools.ops.research_runner status --repo .` が終了コード 0 で終わり、「全体」の行に `HUMAN_PAUSE` が出る。1 つでも違えば、Claude に伝える。
3. **7.2 を始める時に残っていたら、待たずに 7.2 へ進む。7.2 から順 8 の終わりまでの間は、この PR も、順 5b の 7 の記録の PR も、merge しない**（写す前の一覧が使えなくなり、2 台のコミットがずれるため）。残りは順 8c で入れる（記録の PR は、順 8b の前に入れる）。

この後は、設定の PR を戻すだけでは S3 を使う形に戻らない（コードを消した PR も戻す。D71 第5.1節）。

### 順 5b の後に、先に行っておくこと

順 5b の後に、次を行っておくと、当日の待ちが減る。

1. 【人間か Claude】写す物の名前と大きさだけを調べる（中身は読まない。写す命令は出ない）。

   ```
   git fetch --prune origin
   uv run python -m tools.ops.mac_migration plan --names-only --out ~/odyssey_mac_migration/names_<日付>
   ```

2. 【人間】出たレポート（`report.md`）を見て、次を決める。
   - origin に無いコミットを持つブランチ・stash・未コミットの変更のある worktree を、push するか捨てるか。
   - ほかの `~/odyssey_*` のうち、写す物（`--also odyssey_…` で足す）。見分けられる範囲は 2 つに分かれる。中に `data/` というフォルダがあれば、その下には、リポジトリの `data/` と同じ見分けが当たる（下の 4）。**それ以外の中身は、封印の形の名前を除くだけで、2024 年以降の値があるかをツールは見分けられない。** 含む物は `--also` で足さず、封印のイメージに入れる。

3. 【人間】リポジトリの `data/` の中の「2024 年以降を含まないと確かめられない」物は、全部、封印のイメージに入れる（`sealed_image list` の一覧に入る）。**リポジトリの `data/` に、イメージの一覧に無いその種類の物が 1 つでも残ると、写す前の一覧は作れない。** 暗号化しない形で写す道は無い。イメージの一覧に、ふだんの研究が読む研究期間の物が入っていても止まる（イメージを閉じると欠けるため）。止まったら、人間に知らせる（D71 第3.12節の 2）。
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

封印のイメージを閉じてから実行する。この時に残っている、AWS のコードを消す PR と、順 5b の 7 の記録の PR は、順 8 が終わるまで merge しない（順 5d の 3）。

```
git fetch --prune origin && git pull --ff-only
uv run python -m tools.ops.mac_migration plan \
  --out ~/odyssey_mac_migration/<日付> \
  --image <封印のイメージのファイル> \
  --sealed-list <順 5b の 2 で、最後に作った一覧のファイル> \
  --target sanchez@<Mac Studio の名前>.local \
  [--also <足して写す物>]...
```

- `--sealed-list` と `--image` が無ければ止まる。`--sealed-list` には、終了コード 0 で終わった、最後の `sealed_image list` の一覧を渡す（やり直した前の一覧を渡さない）。
- git で管理する `data/` の記録（snapshot の閲覧の記録など）が main と違うか main に無いときも止まる。PR で main に入れてからやり直す。
- `runs/viewer/` は写さない。画面は作り直せる。段の記録の「初めて見た時刻」は数え直しになるが、進行状況の画面の経過の表示だけに効く。
- 「止める理由」が 1 つでもあれば、一覧も命令も出ない。直してから、別の `--out` でやり直す。
- 通ると、`before.json`（写す物の名前・大きさ・SHA-256）、`not_copied.tsv`（写さない物の全部）、`report.md`、`rsync_commands.txt` ができる。115 GB を読むので時間がかかる（未計測）。
- **この後、照合が終わるまで、今の Mac で研究のファイルを変えない。**

### 7.3 写す【人間】

1. 2 台を同じネットワークにつなぐ（有線が速い）。
2. Mac Studio で、システム設定 → 一般 → 共有 → リモートログイン をオンにし、「リモートユーザにフルディスクアクセスを許可」もオンにする（写し先が `~/Desktop` の下なので要る見込み。未確認）。
3. 今の Mac で、`rsync_commands.txt` の 4 つの命令を上から順に実行する（リポジトリ、ホームフォルダ、封印のイメージ、一覧のフォルダ）。途中で切れたら、同じ命令をもう一度実行する（写し終えた物は飛ばす）。このとき、リモートログインはオンのまま、封印のイメージは 2 台とも閉じたままにする。
4. リモートログインは、7.4 の照合が合格するまでオンのままにし、7.5 でイメージを開く前に切る。

**リモートログインを切った後で、また写すとき**（写し直し、順 8 の 3 の出力の写しなど）は、いつもこの順で行う。**7.5 をまだ 1 度も終えていないとき（初回の写しの途中、新しい一覧で写すとき）は、1〜3 だけを行い、7.4 → 7.5 へ進む**（4・5 は行わない。リモートログインは 7.5 の 2 で切る）:

1. 封印のイメージを閉じる（閉じていることを確かめる）。
2. リモートログインと「リモートユーザにフルディスクアクセスを許可」を入れ直す。
3. 今の Mac から `rsync` で写す。一覧にある物を写し直したときは、7.4 の照合が合格するまでやり直す（7.4 の「不合格のとき」のとおり、別の名前で）。**イメージを 1 度でも開いた後は、イメージのファイルも「違う」と出る**（イメージを開いて `link` を実行すると、イメージのファイルの中身が変わるため）。そのときはイメージも写し直し、5 で開いた後に 7.5 の 3 をもう一度行う。
4. 両方を切る。
5. イメージを開き、7.5 の 4 の写した後の検査をもう一度実行する（`--after` に渡す一覧も、そこに書いたとおり）。終わったらイメージを閉じる。

### 7.4 照合する【人間か Claude・Mac Studio】

```
D=~/odyssey_mac_migration/<日付>
uv run python -m tools.ops.mac_migration hash --before $D/before.json --out $D/after.json
uv run python -m tools.ops.mac_migration compare --before $D/before.json --after $D/after.json --recopy $D/recopy
```

**不合格のとき**は、合わない物だけを写し直す。リモートログインをもう切っていたら、7.3 の「また写すとき」の順で行う。

1. 合わない物の一覧のフォルダ（Mac Studio にできた、**その回の `--recopy` に渡したフォルダ**。1 回目は `$D/recopy`）を、今の Mac の同じ場所に写す【人間・今の Mac】: `rsync -a sanchez@<Mac Studio の名前>.local:odyssey_mac_migration/<日付>/<その回のフォルダの名前> ~/odyssey_mac_migration/<日付>/`。2 の命令は、このフォルダの中の一覧を、絶対パスで読む。
2. その回の `compare` が出した `rsync` の命令を、`<Mac Studio の名前>` を書き換えて、今の Mac で実行する【人間】。
3. `hash` からやり直す。**`--out` も `--recopy` も、別の名前にする**（`after_2.json`・`recopy_2` など。同じ名前があると止まる）。`compare` の `--after` には、新しい方を渡す。また不合格なら、1 の命令のフォルダの名前も、その回の名前（`recopy_2` など）に替える。

### 7.5 実行用の worktree、封印のリンク、写した後の検査【人間・Mac Studio】

1. 実行用の worktree を作る: `git fetch origin && git worktree add -B runner/exec .claude/worktrees/runner-exec origin/main`。順 7 をやり直していて、もうあるときは、作らずに進める: `git fetch origin && git -C .claude/worktrees/runner-exec merge --ff-only origin/main`
2. **封印のイメージを開く前に、リモートログインをオフにする**（「リモートユーザにフルディスクアクセスを許可」もオフにする）。
3. 封印のイメージを開き（順 5b の 3 の `commands` が出す「開く」命令）、中の物を読み直し、リンクを張る。`verify`・`link`・`status` が全部、終了コード 0 になることを見る:

   ```
   uv run python -m tools.ops.sealed_image verify
   uv run python -m tools.ops.sealed_image link
   uv run python -m tools.ops.sealed_image status
   ```

   `link` が全部張り終えると、初回の写しが終わったことが、イメージの中の一覧に書かれる。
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

1. 人工のデータの固定値のテスト。実行する前に、Apple シリコンの CI の job（`.github/workflows/macos-arm64.yml`）の、`main` の直近の結果を見る（D71 第7.3節の 80）:

   ```
   gh run list --workflow macos-arm64.yml --branch main --limit 3
   ```

   落ちていたら、期待値を変えずに、理由（GitHub のランナーが割り当てられず、テストが 1 件も実行されなかった、を含む）を添えて人間に報告する。やり直すかは人間が決める。通っていたら、Mac Studio で実行する:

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

   同じ結果の出力がもうあると、上書きせずに止まる。やり直すときは、`--out` を別のフォルダにし、下の命令のパスもそろえる。

   今の Mac の出力を、7.3 の「また写すとき」の 1〜4 の順で Mac Studio へ写す【人間】。写した後に比べる:

   ```
   uv run python -m tools.ops.regression_digest \
     --before ~/odyssey_arm64_check/intel/<run_id> --after ~/odyssey_arm64_check/arm64/<run_id>
   ```

   見るのは「一致・不一致・失敗」だけ。出力のフォルダを開いて成績を読まない。一致でなければ、切り替えずに止め、原因を調べた結果を添えて人間に報告する。
4. 【人間】7.3 の「また写すとき」の 5 を行う。**全部が合格になってから、順 8b、順 8c、順 9 の順に進む。**
5. 1〜3 の結果と macOS の版を、D71 の追補に記録する（値は書かない）。**2027-01-02 の注記: 書く場所は D71 の付録 D。**

## 順 8b: 研究用の AWS の資源を消す【人間】

**消したバケットは戻せない。** 次の全部がそろうまで、始めない（D71 第3.11.1節）。

- 7.4 の照合と、7.5 の写した後の検査が合格。
- 順 8 の 1〜3 が全部合格（1 つでも不合格・未実行なら、消さずに止める）。
- 順 4 の `bring_home check` と、順 5b の `compare-s3`・`verify` が、合格で終わっている（D71 の付録 D の記録を見る。順 5b の 7）。
- AWS の計算機が 0 台（AWS の画面で見る）。

1. 消す資源と消す順番は、**D71 第3.11.2節の一覧と第3.11.4節のとおり**。命令の文は、ツールが出す（ツールも Claude も AWS を呼ばない）。ツールは今の Mac の、作業をするチェックアウトで実行する。**出た AWS の命令は、管理者（型板のパラメータ `AdminPrincipalArn` の者）でサインインした AWS CloudShell で実行する。管理者の鍵を Mac に置かない。**
   1. 数える命令を出す（今の Mac）:

      ```
      uv run python -m tools.ops.aws_removal count-commands --folder ~/odyssey_aws_removal/before
      ```

      出力の ■ 1 を CloudShell で全部実行する（読むだけで、何も変えない）。■ 2 のパスを、CloudShell の「アクション」→「ファイルのダウンロード」に入れて持ち帰る。■ 3 を今の Mac で実行して展開する。ブラウザーが自動で展開していたら、中のフォルダ `before` を `~/odyssey_aws_removal/` へ移す。
   2. 消す物の一覧と、始める条件を見る。**この時点では、消す命令は出ない**:

      ```
      uv run python -m tools.ops.aws_removal commands --folder ~/odyssey_aws_removal/before
      ```

      「止めた」と出たら、出た理由を先に片づける。「確かめられない」は、数える命令の失敗を直し、新しいフォルダに数え直す。「一覧に無い物」は、AWS の画面で何かを確かめ、**消さずに残すと決めた物だけ**、`--seen '<種類:名前>'` を 1 つずつ付ける。管理者自身の利用者や、AWS が自分で作るロールも、ここに出る見込み。
   3. 下の 2 を決め、一覧と条件を全部確かめたら、同じ命令に `--human-checked` を付けて実行する。消す命令が、計算機の 0 台の確認 →（残っていれば）ディスク → 鍵 → バケット → スタック → 利用者の順に出る。
   4. CloudShell で、**上から 1 段ずつ**実行する。失敗したら、次の段へ進まない。新しいフォルダ（`before_2` など）に数え直して、2 からやり直すと、残った物の分だけが出る。スタックを消した後の数え直しでは、`--before ~/odyssey_aws_removal/before` も付ける。**最初のフォルダ `before` は、6 まで消さない。**
   5. 「状態 DELETE_FAILED」と出たら、スタックの削除が失敗している。出た命令（読むだけ）で、失敗した物の名前と理由を見て、人間が AWS の画面で決める。画面で見るのは、CloudFormation → スタック → `odyssey-foundation` の「イベント」で、状態が `DELETE_FAILED` の行の「論理 ID」（名前）と「状況の理由」。命令が出す物と同じである。
2. 予算 `odyssey-monthly` も消えるので、AWS の費用の知らせが無くなる見込みである。封印の取得用に、費用の予算を作るかを、先に決める（D71 第3.11.3節）。
3. **封印の取得用（名前に `odyssey-mt5-probe` が入る物）は消さない**。
4. 終わったら残りを数え、一覧の全部が 0 であることを見る。1 の 1 と同じ手順で、新しいフォルダに数えて持ち帰り、判定する（1 で付けた `--seen` は、ここでも付ける）。「合格」と出たら終わり。スタックと利用者を名前で読む命令は、もう無いので失敗してよい。

   ```
   uv run python -m tools.ops.aws_removal count-commands --folder ~/odyssey_aws_removal/after
   uv run python -m tools.ops.aws_removal remaining --folder ~/odyssey_aws_removal/after --before ~/odyssey_aws_removal/before
   ```

   数えられない物は、0 と読まない。残りがある間は、順 10 へ進まない。一覧に無い物が見つかったら、消さずに、何かを確かめてから決める。`S3GatewayEndpoint` が残っていると出たら、研究用かを確かめる: CloudFormation の画面で「削除済み」の `odyssey-foundation` の「リソース」を開き、`S3GatewayEndpoint` の物理 ID と、残っている `vpce-…` を比べる。違えば研究用でないので、`--before` に消す前のフォルダを渡し、`--seen` で残す。
5. 今の Mac の `~/.aws/` から、プロファイル `odyssey-runner`・`odyssey-migrator`・`odyssey-migrator-user` の行を消す。`odyssey-mt5-probe` は残す。
6. 「合格」の後に、結果を残して、数えた出力を消す（D71 の仮決定 159）。
   - 【Claude】日付・コマンド・終了コード・結果の 1 行（合格）を、順 8 の結果と同じ D71 の追補（付録 D）に記録し、PR で main に入れる。鍵の識別子・口座の番号・ARN は書かない。
   - 【人間】記録が main に入った後に、数えた出力を消す（鍵の識別子と、口座の番号が入っている）。今の Mac の `~/odyssey_aws_removal/` と、`~/Downloads/` の `odyssey_aws_removal_*.tar.gz`、CloudShell の `~/odyssey_aws_removal/` と `~/odyssey_aws_removal_*.tar.gz`。

## 順 8c: 残っている、AWS のコードと設計文書を消す PR を入れる

順 5d でコードの 3 本とも入っていれば、1〜3 を飛ばして 4 へ進む。

1. 【人間】コードを消す PR の残りを merge する。
2. 【Claude】Mac Studio で、ふだんのフォルダを `git pull --ff-only` し、実行用の worktree を 7.5 の 1 の「もうあるとき」の命令で進める。両方で `uv sync --frozen` を実行する（boto3 が `.venv` に残ると、実行環境の要約値が変わるため）。
3. 【Claude】順 8 の 1 の固定値のテストを、もう一度実行する。落ちたら、期待値を変えずに止め、人間に知らせる。
4. 【人間】設計文書 D37・D40 を消す PR を merge する（順 8b の後だけ。D71 第3.11.6節）。

順 9 が終わっても、コードか設計文書を消す PR が残っていたら、再開せずに、残りの作業と見込みを人間に知らせる。先に再開するかは人間が決める（D71 の仮決定 142・145）。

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

Voyager Research Engine の停止の issue に「続ける」と答える。再開の後に手でコマンドを実行するときは、「試行台帳の宣言を切り替えた後の、手で実行するコマンド」（順 4 の後の節）のとおりにする。

**再開の前に、次の 3 つを確かめる**（D71 第3.11節。2027-01-02 に改めた。前は「最初のカードが終わりの段に着いた後に消す」だった）: 順 8b で研究用の AWS の資源の残りが 0 になっている。AWS のコードを消す PR 3 本が main に入り、順 8c の 2・3 が済んでいる（順 5d で入れたときは、順 8 が代わりになる）。設計文書 D37・D40 を消す PR が main に入っている。後の 2 つが残っているときは、順 8c の終わりのとおり、人間が決める。

## 引っ越しの後に、封印の物を新しく受け入れたとき【人間】

受け入れた物は、暗号化していない形でできるので、イメージへ移す（D71 第7.4節の「使う順」の 8）。幅の表の版は、承認の記録をコミットした後に行う。

1. イメージを開き、`uv run python -m tools.ops.sealed_image copy` で写す。
2. 元と写しを比べ直し、消す命令の文を出す: `uv run python -m tools.ops.sealed_image removal-commands --unit <名前>`
3. **ツールは元を消さない。** 出た一覧を見て、出た命令を人間が自分で実行する（D71 第7.4節の 71 = B）。時間を空けたら、2 からやり直す。
4. `link`、`status` の順に実行し、イメージを閉じる。

## 止まったとき

| 場面 | すること |
|---|---|
| 写している途中で切れた | 同じ `rsync` の命令をもう一度実行する（7.3 の 3） |
| 試行台帳の書き込みを止めた後に、`recheck` が同じと出さない | 書き込みは止めたまま、順 4 の「`recheck` が同じと出さないとき」へ |
| 途中で日をまたぐなど、しばらく止める | 封印のイメージを閉じ、リモートログインを切る。試行台帳の書き込みを止めた後なら、止めたままにする。初回の写しの途中だったら、7.3 の「また写すとき」の 1〜3 を行い、7.4 へ進む（4・5 は行わず、リモートログインは 7.5 の 2 で切る） |
| 一覧を作った後に、今の Mac のファイルが変わった | 7.2 からやり直す。`--out` は別の名前にし、7.4 の `D` と後の命令も、新しいフォルダに合わせる。Mac Studio でリモートログインを切った後なら、7.3 の「また写すとき」の 1〜3 で写す。その後は、新しい一覧で 7.4 → 7.5 の順に、初めから行う。前に写して、新しい一覧に無い物は、Mac Studio に残る（`hash` が数を出す。消すかは人間が決める） |
| 順 1〜4 の途中で、止める・再開する必要が出た | 「順 1〜4 の途中では再開しない」（順 1〜5b の節の初め）のとおり、どこまで進んだかを添えて人間に知らせる |
| 順 4 の 4（計算の場所の PR の merge）の後に、今の Mac で Voyager Research Engine を再開した（人間が決める。D71 の仮決定 22） | S3 には何も書かれないので、順 1〜4 はやり直さない。順 5b は、ふだんの研究が封印の保存先を読まないので、再開の前でも後でも行える（D71 第5.1節）。Mac Studio が届いたら、取り出したカードが全部終わりの段に着くのを待ってから、順 6 から行う（D71 第4節）。順 7 を始めていたら、Mac Studio の封印のイメージを閉じてから、7.1 からやり直す（一覧のフォルダと命令は、上の「今の Mac のファイルが変わった」の行と同じに新しくする。Mac Studio でも `git pull --ff-only` してから写す）。Mac Studio では登録しない |
| 順 8b の途中で止まった、残りが 0 にならない | 残りを数え直し、残った物だけを、同じ順番で続ける。0 になるまで、Mac Studio で再開しない |
| 順 8 が不合格で、切り替えない | 順 8b を始めない。S3 と資源は残す。鍵は無効のままでよい |
| 封印の取得か受入れを行った | 順 5b の「やり直すとき」のとおりに行う。7.2 の一覧を作った後なら、続けて、上の「今の Mac のファイルが変わった」の行も行う |
| 写した後の検査に落ちた | その項目を直して、検査をやり直す。登録しない。直す間は、イメージを閉じておく。写し直すときは、7.3 の「また写すとき」の順で行う。main が進んで試行台帳が違うと出たら、7.5 の 1 の「もうあるとき」の命令で進める |

ほかの場面は D71 第5.1節の表による。

## Mac Studio の到着が遅れたとき・確認が通らないとき（D71 の仮決定 22）

- 順 5 まで終わっていれば、今の Mac で再開してよい（計算の場所は Mac だけになっている）。再開するかは人間が決める。
- **AWS の資源は、順 8 が合格するまで消さない**（順 8b はまだ行わない）。AWS のコードを消す PR 3 本は、再開の前に main に入れ、ふだんのフォルダと実行用の worktree で `uv sync --frozen` を実行する。待てないときは、人間が決める。再開した後に残った PR は、進行中のカードが 0 枚のときだけ merge する（D71 の仮決定 143）。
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
