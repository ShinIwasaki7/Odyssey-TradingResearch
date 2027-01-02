---
name: pr-review
description: Use this skill when creating a PR in Odyssey-TradingResearch, running the Codex independent review loop on one, classifying review findings, or reporting whether a PR is ready for a human merge decision. It keeps code review separate from the merge decision, which always stays with the human.
---

# PR Review

このリポジトリの PR レビューのレーン。**規則の正本は
[docs/pr_review_policy.md](../../../docs/pr_review_policy.md) だけ**であり、本スキルは
**手順の並びと、各手順で読む節の番号**を示す。規則そのものをここに写さない（写すと片方が古くなる）。
Codex 応答の取得は [tools/ops/codex_review_poll.py](../../../tools/ops/codex_review_poll.py)。

## When to use

- PR を作る / PR 完了報告を作るとき。
- Codex の独立レビューを依頼し、その応答を待って修正するとき。
- レビュー指摘を分類し、merge 可否の判断材料を人間へ渡すとき。

## 手順

サブエージェントに任せるとき、どの手順を誰が行い、どこで終わるか（応答待ちは司令塔）は Skill `model-routing` 第3.1節。

1. **PR 種別を判定する**（設計文書のみ / 骨格・ツール / 実装）。**Codex review はどの種別でも必須**。
   例外は 2 つだけ: Voyager Research Engine の定型 PR（ブランチが `runner/`）は Codex を求めず CI の合格で merge
   （ADR-0043）。候補の固定の記録の PR（ブランチが `candidate-fix/`）は Codex を求めず人間が merge
   （決定 187）。どちらもこの手順の 2 以降を当てない。→ 方針文書 §2・§7 の 2026-11-15・2026-11-16 の例外
2. **PR を作る**。`gh pr create --base main`。本文に成果物一覧・検証結果・仮置き事項・レビュー対象範囲と、
   機械が読む `仮置きの一覧:` の 1 行を書く。→ 方針文書 §3.1（範囲の書き方）・§6（仮置き）・§7.1（ツールの使い方）
3. **検証を通す**。`uv sync` → `uv run ruff check .` → `uv run ruff format --check .`
   → `uv run mypy` → `uv run lint-imports` → 変えた所のテストとガードテスト。
   全部のテストは手元で実行せず、CI に任せる。並べて実行する命令と、動かして見る検証は Skill `verify`。
   → 方針文書 §4 の 2026-12-24 の注記（選び方・命令・例外）
4. **Codex にレビューを依頼する**。`gh pr comment <PR#> --body "@codex review <対象範囲の1文>"` を投稿し、
   投稿時刻（UTC, ISO8601）を記録する。→ 方針文書 §3.1（対象範囲の正本の選び方と添える1文）
5. **応答を待つ**。

   ```
   uv run python tools/ops/codex_review_poll.py \
       --pr <PR#> --since <投稿時刻> --interval 240 --timeout 1200
   ```

   exit 0 = 応答あり（JSON。`status: rate_limited` なら利用上限なので手順 8 へ）、1 = gh の失敗（報告して停止）、
   2 = 20分無応答（「Codex 未応答（GitHub App 未設定の可能性）」として報告し、待たない）。
   動作確認だけしたいときは `--once`。→ 方針文書 §4 の終了コード表
6. **指摘を分類する**（対象内 / 対象外 / 不採用 → 対象内に P0 / P1 / P2）。3分類とも PR コメントに残し、
   件数をツールの `review` で記録する（→ 方針文書 §7.1）。
   → 方針文書 §3（優先度の定義）・§3.1（3分類）
7. **対象内の P0 / P1 が 1 件でもあれば、直して push し、再依頼する。0件なら Codex はそこで終わり**で、
   その後の直しでは依頼し直さない（やり直すのは、範囲が変わったときと、人間の答えで作り直したときだけ）。
   毎巡の傾向の1行、同種の指摘への根本対処、設計を曲げないこと。→ 方針文書 §4.1・§4.2・§4.3
8. **レビュー回数上限と利用上限**。4巡で収束しなければ止めて、次を回してよいかを「要決定」として問う（merge は問わない）。
   利用上限の応答が返ったら `uv run python tools/ops/claude_review.py --pr <PR#> --round <巡番号>` で
   Claude 敵対レビューに切り替え、その結果を手順6以降に流す。→ 方針文書 §4.4・§4.6・§7
9. **設計適合レビュー**を別レーンとして行う。Codex が clean でも省略しない。件数をツールの `conformance` で記録する。
   直しを push したら、このレビューだけを最新 head でやり直す（続けて4回直しを生んだら止まる）。→ 方針文書 §5・§4.6.4・§7.1
10. **仮置きを分けて、一覧を固める**。個別に問う項目・仮決定・既定の基準を当てた点の 3 つに分ける。分け方は §6.1・§6.3、
    書き方と確定は §6.4。4 の依頼の前に、評価担当が仮決定を見る（Skill `decision-page` 第9節）。途中では止まらない（例外は §6.2）。→ 方針文書 §6
11. **報告する**。巡数と各巡の件数、残った P2、仮置き事項、head を書く。
    手順 9・10 で PR を変えたら、設計適合レビューが最終 head で新たな修正を生まなくなるまで戻る。
    → 方針文書 §4.1（最終 head）・無人運転プロトコル §3（報告様式）
12. **merge の前の確認を 1 通で問う・merge する**。個別に問う項目・仮決定の一覧・merge の問いを 1 通に入れる（§6.2）。
    レビューが終わっていれば、CI の終わりを待たずに問う。
    人間の答え（予約を含む）の後の操作は司令塔が行う。直前にツールの `check` を当て、終了コード 0 のときだけ、
    出たコミットを指定して merge する。→ 方針文書 §7・§7.1

## 規律

- 4 の依頼から 7 の再依頼までのループは、**4 巡までは承認停止なしで自走する**。
  ふつうに止めて確認を取るのは **merge の前だけ**（CLAUDE.md。ほかに止まる場面は方針文書 §4.5）。
- **人間の答えの無い merge はしない**。merge 可否は人間が判断する。操作をするのは司令塔だけで、
  サブエージェントは merge しない。→ 方針文書 §7.1
- 3チャネル（review / inline comment / issue comment）の照会は poller が正本。
  `gh` を手で叩いて再実装しない。
- 承認済みの設計を変える判断が必要になったら、その場で変えない。設計のまま進めて merge の前に問う。止まるのは方針文書 §6.2 の例外だけ。
- 「不要な確認」の指摘（§6.5）では、人間に問わず、止まらず、Codex に依頼し直さない。
- **規則の中身を本スキルに書き足さない**。手順が足りないと感じたら方針文書を直し、ここは参照を増やすだけにする。
