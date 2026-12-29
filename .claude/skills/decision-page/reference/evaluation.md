# 評価の段と、3 つの控え（司令塔）

Skill `decision-page` の第9節・第10節の詳細。設計は D51 第20節と D66 第5節・第6節。何を・いつ問うかは PR レビューの方針 第6節。

**版 3 で作った置き場の続きの回**と、**部品の仕様票の go**（D49。新しい置き場でも）は、版 3 のまま前の手順で作る: `git show 082bfa97:.claude/skills/decision-page/reference/evaluation.md`（依頼の文は `assets/eval_task_v2.md`）。新しい置き場は版 4 で作る。

## 1. 評価の段

### 1.1 いつ・どちらの呼び方で呼ぶか

| 場面 | 呼び方 | 見る物 |
|---|---|---|
| 始める前の確認の前（個別に問う項目があるときだけ） | **探索つき**（`--search`） | 個別に問う項目の全部と、その時点の仮決定 |
| コードレビューに出す前 | 上で探索していれば**探索なし**（`--no-search`）、していなければ**探索つき** | まだ評価を受けていない個別に問う項目と仮決定 |
| 足した重要な項目の再評価（してもよい。1 回） | **探索なし** | 仮決定から上げた項目（`raised`）・抜けた問いから足した項目（`added`） |
| レビューの間に増えた物があるとき、merge の前の確認の前 | **探索なし** | 増えた分だけ |

- 個別に問う項目も仮決定も 0 件なら呼ばない。既定の基準を当てた点は渡さない。
- **探索つきは、1 つの PR で 1 回だけ**。道具が、同じ置き場で 2 回目の `--search` を止める。止まった・答えの形が違うときのやり直しは、同じ評価のフォルダで行うので数えない。
- 探索なしの評価で新しい問いが返っても、受け取らない（道具が数だけを知らせる）。

### 1.2 手順

1. **下書き** `draft_<回>.json`（版 4）を `--check` に通す。コードレビューに出す前の下書きは、人間に見せるページの下書きを兼ねる（`page.stage` は `merge`）。
2. **評価のフォルダを作る**（`<EVAL>` = `~/odyssey_eval_inputs/<置き場のフォルダの名前>_<回か短い印>`。既にあれば道具が止める）:

   ```
   uv run python .claude/skills/decision-page/scripts/decision_page.py \
     --blind <置き場>/draft_<回>.json <EVAL> --search --answers <この件に関わる人間の答えの控え> ...
   ```

   `in/` に評価役に渡す物（推奨・採点・理由・重い理由を消し、選択肢の並びを混ぜた物）、`sent/` に渡した材料の控え（評価役は読まない）を書く。
3. **依頼の文を作る**: `assets/eval_task.md` を `<EVAL>/in/task.md` に写し、`<…>` の所（確かめに読む設計書の節とコードのパス）だけを埋める。書いた人の推奨・考えを書かない。
4. **評価役を起動する**（main の作業場所（リポジトリの根）から。PR の作業木から起動しない）:

   ```
   CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 \
   claude -p "確認ページの評価役として、<EVAL>/in/task.md の依頼を行う。" \
     --agent decision-evaluator --permission-mode dontAsk --output-format json --no-session-persistence \
     --setting-sources project --strict-mcp-config --add-dir <EVAL> \
     --tools "Read,Glob,Grep,Write" \
     --allowedTools "Read(./**),Read(<EVAL>/in/**),Edit(<EVAL>/out/**)" \
     --disallowedTools "Read(./runs/**),Read(./data/**),Read(./research/*.jsonl),Read(./research/loops/**),Read(./docs/data/**),Read(./docs/status/**),Read(./.claude/worktrees/**),Read(<置き場のフォルダ>/**),Read(<EVAL>/codex/**),Read(<EVAL>/sent/**)" \
     --max-turns 80
   ```

   - 結果の JSON は `result`・`permission_denials` と、使用量の控えに写す欄だけを読む。止まった・答えの形が違うときは、もう 1 回だけ起動する。2 回とも失敗したら、人間に「待つ」か「書いた人の推奨のまま出す（`rec_by: writer`。「評価役は動かなかった」の札が付く）」かを、その場で短く伺う。勝手に書いた人の推奨のまま出さない（D51 第20.10節）。
   - `<EVAL>` と `<置き場のフォルダ>` は `~/` で始まる形で書く（読めなくする指定を確かめた形）。指定を変えたら、効くことを確かめ直す（D51 第20.13節）。
5. **評価を読む**: `opened` を見て、読まない場所を開いていたら評価を使わず人間に伝える。
6. **1 回だけ書き直す**（書いた人。`draft_<回>_fixed.json`。元の下書きは残す）:
   - 条件に当たるとされた仮決定 → 個別に問う項目にし、`unevaluated: "raised"` を付ける。**変えるのをやめて承認済みの決まりのままに戻せるなら、戻して `withdrawn` に書く**（問いが 1 つ減る。作った物も同じに戻す）。
   - 抜けた問い → 条件に当たる物は個別に問う項目（`unevaluated: "added"`）、当たらない物は仮決定にする。条件に当たる物でも、承認済みの決まりのままにすれば決めることが無いなら、評価役の題のまま `withdrawn` に書く。`page.reverted` が `true` の間は、当たらない物も `added` で足す（`conditions` は `[]`）。
   - 推奨が割れた仮決定 → **評価役の側に直し**、`mark: "split"` と評価役の理由（`view`）を付け、印の無い項目より前に置く。作った物（コード・設計文書）も同じに直す。
   - 評価役に渡した個別に問う項目の説明と推奨は変えない。
7. **合わせる**:

   ```
   uv run python .claude/skills/decision-page/scripts/decision_page.py \
     --merge <置き場>/draft_<回>_fixed.json <EVAL> <置き場>/data_<回>.json [--codex-skipped "読む範囲を絞れない"]
   ```

   上げ忘れ・足し忘れ・割れの直し忘れ・渡した材料との違いがあれば、道具が止める。
8. **「当たる」とされた物を直したとき**: 条件に当たらない厳しい側に作り直したか、人間がもう決めていた物に出どころを足したときは、7 で合わせる代わりに、直した下書きの**全部**を `--no-search` で新しい評価のフォルダに渡してよい（1 回だけ）。抜けた問いから足した項目も入れる。評価役がもう 1 度「当たる」とした物は、直さずに個別に問う項目にして合わせる。1 回目の答えと、直した所は PR に残す。
9. **再評価をするとき**: 合わせた結果を下書きにして、新しい評価のフォルダに `--no-search` で渡し、2〜7 をもう 1 度だけ行う。しなければ、札「評価役は見ていない」のまま出す。
10. **ページの外の文**（結論・やること・全体の図）を書く。結論に推奨を書くときは、印の付いた推奨を書く。

**回をまたぐとき**: 中身の変わらない項目は評価し直さず、前の回の評価の欄を写す（個別に問う項目は `rec_by` が `evaluator` のまま、仮決定は `reviewed: true` のまま。道具が評価役に渡さない）。

**人間の頼み**: 人間が「もう 1 回評価役に」と頼んだら、探索なしで渡す。

## 2. Codex の段

**動かさない**（人間の決定 2026-12-19。D51 第0.10節・第20.8節）。特に重要な項目も評価役だけで評価し、`--merge` に `--codex-skipped "読む範囲を絞れない"` を渡す。外に何も送らない。**`codex exec` は打たない**（`.claude/settings.json` が止める）。動かすかを見直すときの条件と形は D51 第20.8節。

## 3. 3 つの控え

**効果の記録**（`~/odyssey_decision_pages/confirmation_log.jsonl`。PR ごと。方針 §6.6）: 手で書かず、道具で書く。`<件>` は置き場のフォルダの名前。

```
uv run python .claude/skills/decision-page/scripts/confirmation_log.py <命令> …
```

| いつ | 命令 |
|---|---|
| 問うた直後（ページもチャットも） | `ask --topic <件> --pr <番号> --stage start\|merge\|midway\|other --individual <個別に問う項目の数> --provisional <仮決定の数>` |
| 返事を控えた直後 | `answer --topic <件> --changed-individual <違う答えの数> --changed-provisional <変えられた仮決定の数>`。そのうち言葉の選び方だけの変更があれば `--changed-provisional-wording <数>` を足す（内数） |
| もう書いた返事の分を、言葉の選び方の変更として数えから外すとき | `reclassify --topic <件> --items <数> --reason wording --source <フォルダ>/answers_….md` |
| 外した物を、人間が「数える」と答えたとき | `recount --topic <件> --items <数> --source <フォルダ>/answers_….md` |
| 仮決定の変更を直して push した後 | `rework --topic <件> --items <件数> --minutes <分>` |
| レビューが「不要な確認」と指摘したとき | `unneeded --topic <件> --items <数>` |
| main に入った不具合の原因が仮決定だったとき | `defect --topic <件>` |
| merge の後・見直しのとき | `summary` |

- `other` は、上限に数えない問い（安全弁・代替レビューの失敗）。同じ時に出したページとチャットは、合わせて 1 回だけ `ask` を書く。返事の前に問い直した分は、1 回の返事待ちとして数える。
- **言葉の選び方の変更**（方針 §6.6 の 2026-12-29 の注記。迷えば数える側）は、「すぐ戻す条件」の「人間が変えた物」に数えない。`--changed-provisional` には、外す物も含めた全部の数を書く。`--source` は、数えから外す（戻す）ことの元になった人間の答えの記録で、`~/odyssey_decision_pages/` からの相対のパス（無ければ書かずに断る）。前の行は書き換えない。`summary` は、外した件数・理由・人間の答えの記録のパスと、外さないときの割合を必ず出すので、次の merge の前の確認で、件数と短い名前を人間に見せる。
- `summary` が「すぐ戻す条件」に当たると出したら、方針 §6.6 のとおり、次の PR から仮決定をすべて個別に問う項目として扱う（ページの `page.reverted` を `true` にする。条件に当たらない物の `conditions` は `[]`、`weight` は「すぐ戻す条件が働いている間なので、個別に問う」。条件に当たる物は、今までどおり番号を書く）。

**使用量の控え**（`~/odyssey_decision_pages/evaluator_usage.md`）: 評価役を起動するたびに（やり直しと失敗を含む）1 行足す。列は今のまま（日付・ページの名前と回・評価のフォルダ・始まり・何回目の起動か・渡した項目・成否・掛かった時間・やり取りの数・入力 3 つ・出力・目安の額・拒まれた呼び出し・書き直しの回数）。「渡した項目」に、探索つきか探索なしかを書く。

**割れの控え**（`~/odyssey_decision_pages/evaluator_log.md`）: 人間の答えを控えた後、個別に問う項目 1 件につき 1 行、割れた仮決定 1 件につき 1 行を足す。列は今のまま。仮決定の行は、備考に「仮決定」と書く。
