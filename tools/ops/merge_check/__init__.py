"""merge の前の確かめの道具（PR レビュー方針 §7.1 の条件 1〜7）。

PR が merge の条件を満たすかを、GitHub から読める範囲で確かめて言うだけの道具である。merge はしない
（merge の命令を持たない）。条件 8・9 は司令塔が確かめる。

条件の正本は PR レビュー方針（`docs/pr_review_policy.md`）の §7.1、結果ごとの次の動きの正本は
同じ文書の §4.6.3 の表。決めた経緯と、記録の書式・終了コードは D54
（`docs/design/D54_fewer_waits.md`）。

- `records`: PR に残す記録（予約・予約の取り消し・2 種類のレビューの分類）と、PR の本文の
  仮置きの行の、書き方と読み方。
- `github`: `gh` を呼ぶ所（この道具ではここだけ）。
- `judge`: 条件ごとの合否と、方針 §4.6.3 の表のどの行に当たるか。
- `cli`: 命令と出力。使い方は `uv run python -m tools.ops.merge_check --help`。
"""
