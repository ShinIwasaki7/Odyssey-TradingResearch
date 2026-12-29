"""仮説カードを人間が確かめるためのツール（D30 §4。カードの読み戻し）。

- `sentences`: カードの戦略と部品の説明から、機械的に日本語の文を組み立てる（AI を呼ばない）。
- `wiring`: 配線の図（SVG）。
- `readback`: 読み戻しの HTML とコマンド（`python -m tools.cards.readback`）。
- `figure_script`: 規則の模式図の台本の形と機械の検査（D41 §4.2・§4.4。AI を呼ばない）。
- `figures`: 規則の模式図を描くツールとコマンド（`python -m tools.cards.figures`。D41 §4.3）。

読み戻しは `tools/ops/hypothesis_cards/` の中に置かない（その中の `.py` を足すと、生成のツールの
要約値が変わる。D30 の仮置き 16・事実 11）。
"""
