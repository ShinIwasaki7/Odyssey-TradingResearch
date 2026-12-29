---
name: write-card
description: Use this skill in Odyssey-TradingResearch when the human gives a trading strategy in their own Japanese words and wants it turned into a hypothesis card (仮説カード), or wants an existing human-mouth card corrected. It launches the card-writer agent as a separate process, checks its output, and prepares the card's PR. Not for cards the research runner's ideator writes.
---

# カードの書き手を起動する（D30 §3.1、D30-1 (a)）

人間が日本語で書いた戦略の文から、人間の口の仮説カード（書式の版 3。人間の文を項目 `request` にそのまま写し、理由の欄と種類の札を書く。D47 §3）を 1 枚書く役。
**成績を読まない**（Voyager Research Engine が起動する発想役・分析役・確かめ役とは違う）。Voyager Research Engine は起動しない。

| 役割 | 定義 | モデル | 起動する者 | やること |
|---|---|---|---|---|
| **カードの書き手** | `card-writer` | Opus | 司令塔か人間（Voyager Research Engine ではない） | 既存の部品だけでカードを `research/hypotheses/queue/` に 1 枚書き、カードの機械の検査（`check`）を当て、補ったこと・足りない部品・問いを返す |

起動の手順（カードは PR になるので、カードの PR のための worktree のルートディレクトリで行う。CLAUDE.md の隔離）:

1. 人間の文を、一字も変えずにリポジトリの外のファイル（例: scratchpad の `request.txt`。末尾は改行 1 つ）に保存する。worktree で `uv sync` を 1 回済ませる。
2. 書き手を別プロセスで起動する（ツールを `check` の 1 コマンドと `queue/` への書き込みに絞る。`<REQ>` は 1 のファイル、`<NOW>` はいまの UTC の時刻）:

   ```
   CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 \
   claude -p "カードの書き手として、人間の文のファイル <REQ> からカードを書く。いまの UTC の時刻: <NOW>。" \
     --agent card-writer --permission-mode dontAsk --output-format json --no-session-persistence \
     --setting-sources project --strict-mcp-config --add-dir "$(dirname <REQ>)" \
     --tools "Read,Glob,Grep,Write,Bash" \
     --allowedTools "Read(./**),Edit(./research/hypotheses/queue/**),Bash(uv run python -m tools.ops.hypothesis_cards check:*)" \
     --disallowedTools "Read(./runs/**),Read(./data/**),Read(./research/*.jsonl),Read(./research/loops/**),Read(./docs/data/**),Read(./docs/status/**)" \
     --max-turns 60
   ```

   直しのときは、人間の直しの言葉を別のファイルに一字も変えずに保存し、起動の文に「直しの指示のファイル <FIX>、前のカード research/hypotheses/queue/<カード>.yaml」を足す（`request` は変わらない）。
3. 結果の JSON の `result`（書き手の最後のメッセージ）を読む。「書けない」「問いがある」なら、その中身を人間に問う（カードは作られていない）。
   **【2026-12-21 注記（D49 の通知 10。D49 実装 PR 2 の選択 13）】**「書けない」の「足りない部品」は、1 つにつき「足りない部品」「何に使いたいか」「近い代わり」の 3 行で返る。
   司令塔は出どころ（カードの書き手）・識別子（例: 人間の文のファイル名）・日付を付けて、足りない部品の一覧の正本 `docs/components/requests.yaml`（`docs/components/README.md` の第3節）に週 1 回の docs の PR で写す。
   「検査に通らない」「止まった」なら、書かれたカードのファイルを消し、理由を人間に伝える。
4. 「カードを書いた」なら、まず `git status --porcelain research/hypotheses` の行が 1 つだけで、そのパスが、新しく書いたときは書き手が返したカード
   （状態は新しいファイルの `??`）、直しのときは渡したカード（まだコミットしていなければ `??`、コミット済みなら ` M`）であることを確かめる
   （違えば既存のカードを上書きしたので、コミット済みのカードは `git checkout` で戻して人間に伝える）。
   次に、`request` が人間の文と一字も違わないことを機械で確かめ、読み戻しを作る:

   ```
   uv run python -c "import sys,yaml,pathlib; c=yaml.safe_load(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8')); r=pathlib.Path(sys.argv[2]).read_text(encoding='utf-8'); sys.exit(0 if c['request'].rstrip('\n')==r.rstrip('\n') else 1)" research/hypotheses/queue/<カード>.yaml <REQ>
   uv run python -m tools.cards.readback research/hypotheses/queue/<カード>.yaml --check
   ```

   1 つ目が終了コード 1 なら、カードを消して書き手を起動し直す（人間に出さない。2 回続けば止めて人間に伝える）。2 つ目は `runs/viewer/cards/<カード>.html` を書く（git 管理外）。
5. 読み戻しの HTML と、書き手が返した「補ったこと」を人間に見せる（人間は YAML を読まない）。人間が「直す」と言えば 2 の直しに戻る。
   「良い」と言えば、カード 1 ファイルだけを定型でない PR にする（本文に読み戻しの要約と補ったことの一覧。D30 §3.3）。人間の merge が確かめた印（D30 の仮置き 3）。
