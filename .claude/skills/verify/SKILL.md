---
name: verify
description: Use this skill in Odyssey-TradingResearch before committing a change to code, configs, tools, skills or screens, and whenever the user asks to verify or check that a change works (動作確認・確かめて). It picks the tests for what changed, runs them in parallel with the static checks and the guard tests (about 1.5 minutes), and shows how to look at the research screens with artificial data. It never runs the full test suite, the research runner, or anything that reads real results.
---

# verify

変えた物が動くことを、手元で確かめる手順。実行する物の正本は [PR レビューの方針](../../../docs/pr_review_policy.md) §4 の 2026-12-24 の注記。**全部のテストは実行しない**（push すれば CI が実行する）。

**この Skill の名前は変えない**（人間の決定 2026-12-28）。Claude Code は `verify` という名前のプロジェクト Skill があるとき、文書とテストだけの変更を除き、コミットの前に使うよう Claude に伝える（[公式の説明](https://code.claude.com/docs/en/skills)）。別の名前にすると、この働きが無くなる。

## 1. どこまで実行するか

| 場面 | 実行する物 |
|---|---|
| PR を作る前の 1 回 | 静的検査 4 つ・変えた所のテスト・ガードテスト（第3節の全部）と、第4節の「動かして見る」 |
| 途中のコミット・レビューの直し | 静的検査 4 つと、変えた所のテスト。`src/`・`tools/` の動きを変えたらガードテストも |

## 2. 変えた所のテストを選ぶ

変えたファイル（`git diff --name-only origin/main...HEAD` と、まだコミットしていない `git status --short`）ごとに、次を合わせる（決まりの正本は方針 §4）。

- 足した・直したテストのファイル。
- 変えたモジュールを読み込むテスト。名前で探す。`--include` は引用符で囲む（zsh は囲まないと落ちる）:

  ```
  grep -rlw --include='test_*.py' '<モジュールの名前>' tests .claude/skills
  ```

  `main`・`models` のようなありふれた名前は、`cli.main` のように親の名前も付けて探す。
- 変えたモジュールと同じ名前のフォルダの単体テスト。
- 文書・Skill・エージェントの定義（`.claude/agents/`）・設定を変えたら、そのファイルの名前で同じように探す（文面を確かめるテストがある）。

1 つも見つからなければ、間接に届くテストをツールに聞き、その中から、変えた所の振る舞いを見る物を選ぶ:

```
uv run python -c "import sys; from pathlib import Path; from tools.ci.reach import ReachGraph as G; p = sys.argv[1]; print(*sorted(G(Path.cwd(), [p]).tests_reaching(p)), sep='\n')" <変えたファイル>
```

ファイルごとの秒は `tools/ci/test_times.tsv` にある。合わせて 1 分を超えるなら、`pytest -q` の代わりに並列の命令を使う: `uv run --frozen --with pytest-xdist==3.9.0 --with execnet==2.1.2 pytest -q -n 4 --dist loadfile`。

## 3. 並べて実行する

新しい worktree では、先に `uv sync` を 1 回。`<O>` は scratchpad の下のフォルダ。

```
O=<O>; mkdir -p "$O"
run() { n=$1; shift; perl -e '$SIG{INT} = "DEFAULT"; exec @ARGV or die "exec: $!"' "$@" > "$O/$n.txt" 2>&1; echo "$n exit=$?"; }
run ruff uv run ruff check . &
run format uv run ruff format --check . &
run imports uv run lint-imports &
run mypy uv run mypy &
run changed uv run pytest -q <変えた所のテスト> &
run guard1 uv run pytest -q tests/architecture tests/golden tests/acceptance/test_stage5_completion.py &
run guard2 uv run pytest -q tests/integration/app/test_search_artifact_identity.py tests/integration/app/test_search_artifact_identity_trending.py &
wait
```

- `run` の中の `perl -e '…'` は消さない。シェルは、`&` で並べた命令に Ctrl-C のシグナル（`SIGINT`）を無視させる。そのままだと、`SIGINT` で中断を確かめるテスト（`tests/unit/app/test_parallel_search.py` など）が落ちるので、`SIGINT` の扱いを元に戻してから命令を実行している。
- 変えた所のテストが 0 件なら、`run changed` の行を消す（ファイルを渡さない `pytest` は、全部のテストを実行してしまう）。
- 全部で約 1 分半（2026-12-28 の実測）。mypy だけは、キャッシュの無い 1 回目に数分かかることがある。
- 落ちたら `$O/<名前>.txt` を読み、直してから、落ちた物と変えた所のテストだけをやり直す。
- 変えていない所が落ちたら、直す前に main の CI の結果（`gh run list --branch main --workflow CI --limit 3`）を見る。
- `tests/golden` が落ちたら、期待値を取り直さない。意図した変化かを先に確かめる（取り直しの条件は `tests/golden/README.md`）。

## 4. 動かして見る

テストの合格だけで終わらせず、変えた物を 1 回動かして、出た物を自分の目で見る。

| 変えた物 | 見方 |
|---|---|
| 研究の画面（`tools/viewer/`・`tools/cards/`） | 下の命令で、架空のデータの画面を作って画像を見る。見比べる見本は `docs/design/D43_mockup/` |
| 確認ページ（Skill `decision-page` のツール・ひな形） | `examples/` のデータを `<O>` に組み立てて画像を見る |
| コマンド・ツール（手元で完結する物） | 変えた命令を、`<O>` に置いた架空の材料で 1 回打ち、終了コードと出力を見る。誤った入力も 1 つ試す |
| 外に出るツール（GitHub への書き込み・merge・ネットからの取得・`claude` の起動） | **打たない**。偽物の返事を使うテストで確かめる |
| Voyager Research Engine・AWS・launchd | **動かさない**。`tests/fixtures/research_runner.py` を使うテストだけで確かめる |
| 計算（`src/`） | 変えた所のテストで、期待の値を手で計算できる小さな例を見る |

```
O=<O>
uv run python -m tools.viewer.demo_screens --out "$O/screens"
perl -e 'alarm 40; exec @ARGV' "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless=new --disable-gpu --no-first-run --hide-scrollbars --user-data-dir="$O/chrome" \
  --window-size=1200,1600 --screenshot="$O/progress.png" "file://$O/screens/progress.html"
```

画面の一覧は `tools/viewer/demo_screens.py` の先頭にある。長い画面は `--window-size` の高さを増やす。画像は Read で開き、崩れ・切れた文字・空の欄を見る。

## 5. 触らない物

- 成績（`runs/`・台帳・評価の結果）と 2024 年以降の値を、検証のために開かない（ADR-0041・ADR-0037）。画面は必ず架空のデータで作る。
- 本物の `data/`・`research/`・`runs/` に書く命令を打たない。書き先は `<O>` にする。

## 6. 報告

実行した物とテストのファイルの名前、合否、動かして見た物を、作業の報告と PR の本文に書く。実行していない物は「実行していない」と書く。
