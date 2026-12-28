---
paths:
  - "src/**/*.py"
---

# src/ を変えるとき

正本は `AGENTS.md`。Claude Code は自動では読まないので、変える前に「Repository expectations」と、「Code Review Rules」のうち変える所に当たる節を読む。独立レビューも同じ節で見る。

機械の検査（ruff・mypy・lint-imports）だけでは止まりきらない決まり:

- domain / application で実時計・乱数・環境変数を読まない。同じ入力から同じ結果を作れなくなる（D01 §2.2）。
- DataFrame や `numpy.ndarray` を、domain / application の引数・戻り値・状態・記録に出さない（D01 §2.2）。import は検査が止めるが、`strategy.catalog` だけは NumPy を使えるので、部品の状態や戻り値に出しても検査は通る（D01 §5.1）。
- 例外を入力の欠損に読み替えない。構造の誤りは例外で止める（D01 §2.2）。
- 設計文書に無い振る舞いを決めたら、PR 本文の「仮置き」に番号付きで書く（`docs/pr_review_policy.md` §6）。

落とし穴: `Decimal(...)` を直接書いてよいのは `common/money.py` と `common/canonical.py` だけ。ほかでは `money.decimal_from_str` / `money.decimal_from_int` を使う（見張りのテスト `tests/architecture/test_decimal_construction.py` が落とす。ADR-0012）。
