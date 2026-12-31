---
name: design-audit
description: Use this skill in Odyssey-TradingResearch whenever the design documents are to be checked against the code with the Batch API (設計文書とコードの食い違いの点検, tools/ops/claude_api/design_audit.py), including reading the results of a check that was already sent. Every check spends monthly API credit and needs the human's go on its own estimate, so read this before running estimate, send or collect. Not for reviewing a PR.
---

# 設計文書とコードの食い違いを点検する

決まりの正本は [D69](../../../docs/design/D69_monthly_api_credit_use.md) 第4節（見つける物・送らない物）・第7節（人間の go）・第11節（ツールの動き）。ここには手順だけを書く。

**`send` は、その見積もりへの人間の go を受けた後にだけ実行する。** 前の点検への go、司令塔やサブエージェントの判断は、go の代わりにならない。ツールは、だれが実行したかを見分けない。

1. **見積もる**（無料。送らない）。文書を選ぶときは `--docs`、全部なら `--all`。

   ```
   uv run python -m tools.ops.claude_api.design_audit estimate --docs D65 D67 D68
   ```

2. **人間に見せて、go をもらう**。見せる物は、額（`estimate_usd`）、送る文書（`docs`）、文書が指しているのに送らない物（`left_out`。入りきらなかったコードが先頭）の 3 つ。
3. **送る**。`--approved-usd` には、人間が認めた額をそのまま書く。見積もりをやり直したら、go ももらい直す。

   ```
   uv run python -m tools.ops.claude_api.design_audit send --run <run> --approved-usd <認められた額>
   ```

4. **受け取る**。終了コード 3 は「まだ終わっていない」（最大 24 時間）。何回実行してもよい。

   ```
   uv run python -m tools.ops.claude_api.design_audit collect --run <run>
   ```

5. **指摘を 1 件ずつコードで確かめる**。`report.md` の指摘は、確かめるまで本当の食い違いとは限らない。「点検できなかった依頼」は、指摘 0 件と分けて人間に伝える。
6. **結果はリポジトリの外に置いたままにする**。PR・issue・コミットに写さず、自動で作らない。直すかどうかは人間が選ぶ。

## うまく終わらなかったとき

- **送れたか分からない**（`send` がそう出したか、途中で落ちた）: 送り直さず、見積もりもやり直さず、`collect` を実行する。API の一覧から探す。見つからなければ、人間に伝えて判断を待つ。
- **間違えて送った**: 取り消しの命令は無い。人間に Console で取り消してもらい、その後に `collect` を実行する。取り消された依頼は 0 ドル、取り消しの前に答えが出ていた依頼は実額になる。
- **使用額の記録に書けなかった**: 出た文のとおりに人間が記録を直してから、もう一度 `collect` を実行する。
