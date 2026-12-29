"""最終検証が幅の表を読む口のテストの、人工の後継の版（D50 の実装 PR 8）。

**値・日付・識別子はすべて作り話**。`approved_repo` は、封印の取り込みのテストと同じ人工のリポジトリ
（`tests/fixtures/spread_sealed.py`）で取り込みと承認を通し、正式の保存先に写して指し示しを
書いた物。
`handmade_successor` は、取り込みを通さずに、1 通貨の系列のファイルを直接書いた物（最終検証の通しの
テストのように、8 通貨の 1 分足が無い作業場で使う）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.spread_sealed import (
    SEALED_REQUIRED_DAYS_PATH,
    load_sealed_required_days,
)
from odyssey_fx.app.config.spread_successor import SPREAD_SUCCESSOR_PATH
from odyssey_fx.app.spread_approval import approve_sealed_spread
from odyssey_fx.app.spread_sealed import SPREAD_SEALED_TOOL, accept_sealed_spread
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import kind_of, trading_slot_of
from odyssey_fx.marketdata.domain.spread_sealed import (
    SERIES_COLUMNS,
    IngestedSpreadPart,
    SeriesFileEntry,
    SufficiencyRow,
    successor_identity,
)
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef, version_id
from tests.fixtures.spread_sealed import SpreadOf, SpreadRepo, build_repo, constant
from tests.fixtures.swap_sealed import fixed_ids, fixed_now

__all__ = ["ARTIFICIAL_SOURCE", "approved_repo", "handmade_successor", "point_to"]

#: 人工の後継の版の「読んだ 1 分足をまとめた値」。
ARTIFICIAL_SOURCE: Final = "5" * 64


def point_to(repo: Path, version: str, *, decision: str = "D50-5") -> None:
    path = repo / SPREAD_SUCCESSOR_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schema_version: 1\ndecision: {decision}\nversion_id: {version}\n", encoding="utf-8"
    )


def approved_repo(
    root: Path, *, weeks: int = 6, spread_of: SpreadOf = constant
) -> tuple[SpreadRepo, SpreadTableRef]:
    """取り込み → 承認 → 正式の保存先への写し → 指し示し、まで済ませた人工のリポジトリ。"""
    repo = build_repo(root, weeks=weeks, spread_of=spread_of)
    result = accept_sealed_spread(
        repo_root=repo.root,
        material_root=repo.root,
        successor_root=repo.place,
        base=repo.base,
        now=fixed_now,
        new_id=fixed_ids(),
        code_root=repo.root,
    )
    approve_sealed_spread(
        successor_root=repo.place, version=result.version_id, by="人工の承認者", comment="試験"
    )
    shutil.copytree(repo.place / result.version_id, repo.tables / result.version_id)
    shutil.rmtree(repo.place)
    point_to(repo.root, result.version_id)
    return repo, SpreadTableRef(
        version_id=result.version_id, research_part_digest=result.research_part_digest
    )


def _series(week: Interval, value: Fraction) -> bytes:
    lines = [",".join(SERIES_COLUMNS)]
    moment: datetime = week.start.value
    while moment < week.end.value:
        slot = trading_slot_of(UtcTime(moment))
        if kind_of("5", slot) is not None:
            lines.append(
                f"{slot.start_date.isoformat()},{slot.slot},{value.numerator}/{value.denominator}"
            )
        moment += timedelta(minutes=15)
    return ("\n".join(lines) + "\n").encode("utf-8")


def handmade_successor(
    tables: Path,
    base: str,
    repo_root: Path,
    weeks: Sequence[tuple[str, Interval]],
    *,
    symbol: str = "USDJPY",
    value: Fraction = Fraction(3, 100),
    sufficient: Mapping[int, bool] | None = None,
    calendar: tuple[str, int] = ("fx_ny17_oanda", 2),
) -> SpreadTableRef:
    """`tables` の元の版 `base` に、`symbol` の `weeks`（区分と週）の系列を足した承認済みの版。

    `sufficient` は週の番号から合否（書かない週は「足りる」）。必要な日数の設定は `repo_root` の物。
    """
    origin = tables / base
    manifest = json.loads((origin / "manifest.json").read_text(encoding="utf-8"))
    entries, rows, files = [], [], {}
    for index, (access_class, week) in enumerate(weeks):
        body = _series(week, value)
        place = (symbol, access_class, week.start.value.strftime("%Y%m%dT%H%MZ"))
        entry = SeriesFileEntry(*place, sha256=hashlib.sha256(body).hexdigest())
        entries.append(entry)
        files[entry.relative_path] = body
        rows.append(SufficiencyRow(*place, sufficient=(sufficient or {}).get(index, True)))
    part = IngestedSpreadPart(
        tool=SPREAD_SEALED_TOOL.name,
        tool_version=SPREAD_SEALED_TOOL.version,
        calendar_id=calendar[0],
        calendar_version=calendar[1],
        required=load_sealed_required_days(repo_root / SEALED_REQUIRED_DAYS_PATH),
        source_digest=ARTIFICIAL_SOURCE,
        files=tuple(entries),
        sufficiency=tuple(rows),
    )
    identity = successor_identity(manifest["identity"], part)
    version = version_id(identity)
    directory = tables / version
    for relative, body in files.items():
        (directory / relative).parent.mkdir(parents=True, exist_ok=True)
        (directory / relative).write_bytes(body)
    for name in ("table.csv", "correction.json"):
        shutil.copyfile(origin / name, directory / name)
    (directory / "manifest.json").write_text(
        json.dumps({**manifest, "id": version, "identity": identity, "base": {"id": base}}),
        encoding="utf-8",
    )
    return SpreadTableRef(version_id=version, research_part_digest=manifest["research_part_digest"])
