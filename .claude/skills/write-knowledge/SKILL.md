---
name: write-knowledge
description: Use this skill in Odyssey-TradingResearch when the human hands over a local file of outside material (a book passage or a saved page, published in 2023 or earlier) and wants a short summary added to research/knowledge/ for the ideator to read. It launches the knowledge-writer agent as a separate process, checks its output, and prepares the summary's PR. Not for fetching material from the web.
---

# 要約の書き手を起動する（D47 §4.3、決定 D47-3）

人間が選んで利用条件を確かめ、手元のファイルにした外部の資料（発行が 2023 年以前）から、発想役が読む外部知識の要約を
`research/knowledge/` に 1 本書く役。**成績を読まない**・**ネットにつながない**（Voyager Research Engine が起動する発想役・分析役・確かめ役とは違う）。Voyager Research Engine は起動しない。

| 役割 | 定義 | モデル | 起動する者 | やること |
|---|---|---|---|---|
| **要約の書き手** | `knowledge-writer` | Opus | 司令塔か人間（Voyager Research Engine ではない） | 渡された資料のファイルだけから要約を 1 本書き、要約集の機械の検査（`check`）を当て、補ったこと・気づいたことを返す |

起動の手順（要約は PR になるので、要約の PR のための worktree のルートディレクトリで行う。CLAUDE.md の隔離）:

1. 人間が資料を選び、利用条件（自動の取得の禁止の有無・引用の範囲）を確かめ、手元のファイル（本の節の書き写し・ブラウザで保存したページ）にする。
   2024 年以降の値を含む資料は渡さない（ADR-0037 第7項。渡すかは人間が先に確かめる）。worktree で `uv sync` を 1 回済ませる。
2. 書き手を別プロセスで起動する（ツールを `check` の 1 コマンドと `research/knowledge/` への書き込みに絞る。`<SRC>` は資料のファイル）:

   ```
   CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 \
   claude -p "要約の書き手として、資料のファイル <SRC> から要約を書く。出典: <著者・題・出版元・発行年・章>。入手の仕方: <人間が持っている本 / 保存したファイル / 書き写した抜粋>。人間が確かめた利用条件: <確かめたこと>。" \
     --agent knowledge-writer --permission-mode dontAsk --output-format json --no-session-persistence \
     --setting-sources project --strict-mcp-config --add-dir "$(dirname <SRC>)" \
     --tools "Read,Glob,Grep,Write,Bash" \
     --allowedTools "Read(./**),Edit(./research/knowledge/**),Bash(uv run python -m tools.ops.knowledge check)" \
     --disallowedTools "Read(./runs/**),Read(./data/**),Read(./research/*.jsonl),Read(./research/loops/**),Read(./research/hypotheses/**),Read(./docs/data/**),Read(./docs/status/**)" \
     --max-turns 40
   ```

3. 結果の JSON の `result`（書き手の最後のメッセージ）を読む。「書けない」「止まった」なら、理由を人間に伝える（要約は作られていない）。
   「検査に通らない」なら、書かれた要約のファイルを消し、理由を人間に伝える（利用条件が未確認のときは、人間に確かめるよう頼む）。
4. 「要約を書いた」なら、`git status --porcelain research/knowledge` の行が 1 つだけで、書き手が返した新しいファイル（`??`）であることを確かめる
   （違えば既存のファイルを書き換えたので、`git checkout` で戻して人間に伝える）。`uv run python -m tools.ops.knowledge check` が合格であることを確かめる。
5. 要約 1 ファイルだけを定型でない PR にする（本文に出典・利用条件を確かめた結果・補ったこと。Codex のレビューは通常の PR のまま）。
   人間が PR で読み（1 本あたり 15〜30 分の見込み）、merge で承認する。merge した後の発想役の起動から、エージェント入力用ディレクトリの `knowledge/` に入る。
