"""外部知識の要約集のツール（D47 §4、実装 PR 2。決定 D47-3・D47-4・D47-P7・D47-P8）。

人間が承認した外部知識の要約（1 本 1 ファイル。`research/knowledge/<識別子>.md`）の書式と量を
機械で検査する。要約の書き手（`.claude/agents/knowledge-writer.md`）の検査のコマンドと、CI のテスト
（`tests/unit/tools/test_knowledge_summaries.py` の版管理の中の要約集の検査）が同じ関数を当てる。

| モジュール | 中身 |
|---|---|
| `summary` | 保存先・前付けの項目と語彙・本文の 3 つの節・年の語と数字の検査・字数と本数の上限 |
| `cli` | `uv run python -m tools.ops.knowledge check`（保存先の全部を検査する） |

内容の正しさは見ない（人が PR で読む）。成績（`runs/`）・台帳・snapshot を読まない。
"""
