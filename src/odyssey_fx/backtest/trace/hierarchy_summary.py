"""階層の検査の全件を、件数とハッシュ値に畳む（D65 第4.6節）。

検査は 1 本ごとに全件実行し、1 件ずつ数えて捨てる（D06 §7.4、D67 第3.2節の 1）。run manifest と
結果には**件数・ハッシュ値と、不合格の記録だけ**を残す（D65 の決定 1・2）。検査しながら
数えるときと、全件を持つ古い記録を読むときは、どちらも `summarize_hierarchy_checks` を通すので、同じ
検査からは同じ件数とハッシュ値になる。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field

from odyssey_fx.common.refs import ContentDigest

__all__ = [
    "HierarchyCheckCount",
    "HierarchyLevelSummary",
    "HierarchySummary",
    "summarize_hierarchy_checks",
]


@dataclass(frozen=True, slots=True)
class HierarchyCheckCount:
    """検査の種類 1 つの、件数と合格数。"""

    check: str
    count: int
    passed: int


@dataclass(frozen=True, slots=True)
class HierarchyLevelSummary:
    """親と子の足の組 1 つの、階層の検査の件数。

    人が確かめるための値なので、系列と時刻は記録の文字列のまま持つ。`first_parent_bar` と
    `last_parent_bar` は、最初と最後に検査した親の足の始まりの時刻。`child_bars` は、検査した
    子の足の本数の合計。
    """

    parent_series: str
    child_series: str
    checks: tuple[HierarchyCheckCount, ...]
    parent_bars: int
    first_parent_bar: str
    last_parent_bar: str
    child_bars: int


@dataclass(frozen=True, slots=True)
class HierarchySummary:
    """階層の検査の全件の、件数とハッシュ値。

    `levels` は検査の記録が 1 件以上ある足の組だけを、検査した順に持つ。`digest` は全部の組を
    またぐ 1 つのハッシュ値で、記録 1 件ずつの正規化エンコード文字列を、検査の順に改行でつないだ物の
    SHA-256（合格・不合格の全件）。検査が 0 件なら `levels` は空、`digest` は空の文字列の SHA-256。
    """

    levels: tuple[HierarchyLevelSummary, ...] = ()
    digest: ContentDigest = field(
        default_factory=lambda: ContentDigest.sha256(hashlib.sha256().hexdigest())
    )

    @property
    def failed(self) -> int:
        """不合格の件数。"""
        return sum(item.count - item.passed for level in self.levels for item in level.checks)


@dataclass(slots=True)
class _LevelTally:
    """`HierarchyLevelSummary` を作る途中の数え上げ。"""

    first_parent_bar: str
    last_parent_bar: str = ""
    parent_bars: int = 0
    child_bars: int = 0
    counts: dict[str, list[int]] = field(default_factory=dict)


def summarize_hierarchy_checks(texts: Iterable[str]) -> tuple[HierarchySummary, tuple[int, ...]]:
    """検査の全件の件数・ハッシュ値と、不合格の記録の位置（0 始まり）を返す。

    `texts` は `HierarchyCheckResult` 1 件ずつの正規化エンコード文字列（`canonical_text`）で、並びは
    検査の順（親の足 1 本の記録は続いている）。1 件ずつ読み捨てるので、全件の文字列は抱えない。
    """
    hasher = hashlib.sha256()
    tallies: dict[tuple[str, str], _LevelTally] = {}
    failed: list[int] = []
    for position, text in enumerate(texts):
        if position:
            hasher.update(b"\n")
        hasher.update(text.encode("utf-8"))
        record = json.loads(text)
        parent_bar = record["parent_bar"]["bar_start"]
        series = (record["parent_series"], record["child_series"])
        tally = tallies.get(series)
        if tally is None:
            tally = tallies[series] = _LevelTally(first_parent_bar=parent_bar)
        if parent_bar != tally.last_parent_bar:
            tally.last_parent_bar = parent_bar
            tally.parent_bars += 1
        tally.child_bars += len(record["child_intervals"])
        count = tally.counts.setdefault(record["check"], [0, 0])
        count[0] += 1
        if record["passed"]:
            count[1] += 1
        else:
            failed.append(position)
    levels = tuple(
        HierarchyLevelSummary(
            parent_series=parent_series,
            child_series=child_series,
            checks=tuple(
                HierarchyCheckCount(check=check, count=count, passed=passed)
                for check, (count, passed) in tally.counts.items()
            ),
            parent_bars=tally.parent_bars,
            first_parent_bar=tally.first_parent_bar,
            last_parent_bar=tally.last_parent_bar,
            child_bars=tally.child_bars,
        )
        for (parent_series, child_series), tally in tallies.items()
    )
    digest = ContentDigest.sha256(hasher.hexdigest())
    return HierarchySummary(levels=levels, digest=digest), tuple(failed)
