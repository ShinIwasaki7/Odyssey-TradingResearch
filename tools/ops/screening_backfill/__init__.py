"""終わったカードに事前スクリーニングを後から当てるツール（D46 §7.3・§10.3、決定 D46-11。
実装 PR 5）。

落とす線を決める材料（候補の線で分けた枚数と、版 1 の探索の実験の判定の突き合わせ）を作る。
Voyager Research Engine とは別の、手で動かすツールで、実行は人間の go の後（決定 D46-N12）。

    uv run python -m tools.ops.screening_backfill run
    uv run python -m tools.ops.screening_backfill table --lines <候補の線>,<候補の線>

- 相手は `research/hypotheses/done/` にあるカードの版 1 だけ（決定 D46-N13）。
- 結果は版の保存先の外の `runs/screening_backfill/<実験>/` に置く（決定 D46-N1）。カードの状態・
  版の保存先・過去のレポート・研究の保存先（S3）には何も書かない。
- 試行台帳には、起動する事前スクリーニングのコマンドが、新しいカードの事前スクリーニングと同じ行を書
  く（決定 D46-Q7。
  D46 第6.3節。台帳の保存先は宣言 `configs/ledger/trial_ledger_store.yaml` のとおり）。宣言が
  手元なら、設定と台帳は実行用の worktree（正本）を使い、ほかの物（状態・結果）は今までどおり
  ふだんのフォルダを使う（D71 第7.6節）。
- 件数の表に、成績の数値とカードの名前を出さない（決定 D46-N17）。

モジュール: `cards`（相手選びと設定の検査）・`execute`（1 枚ずつ実行する）・`table`（件数の表）・
`cli`（入口）。
"""
