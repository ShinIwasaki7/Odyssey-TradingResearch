"""自由文の検査の小さな関数（カードの自由文・理由の欄・段の一覧が同じ決まりを使う）。"""

from __future__ import annotations

import unicodedata

__all__ = ["has_digit", "same_text_key"]


def has_digit(text: str) -> bool:
    """数字（Unicode の数字の分類 N。半角・全角を含む）を含むか（D25 の仮置き 6）。"""
    return any(unicodedata.category(character).startswith("N") for character in text)


def same_text_key(text: str) -> str:
    """「同じ文」の比べ方（D47 §3.3、§11.2 の PR1-4）: NFKC で全角と半角をそろえ、前後と途中の空白の
    並びを 1 つにまとめて比べる。言い換え・句読点の違いは別の文として扱う。"""
    return " ".join(unicodedata.normalize("NFKC", text).split())
