"""最終検証が後継の値の版を読む口（D29 §3.9.7・§3.9.10 の W8・W9。実装 PR 2b-2）。人工データだけ。

封印の部分の取り込み（PR 2b-1）のテストと同じ人工のリポジトリ
（`tests/fixtures/swap_sealed.py`。研究の期間の行と、値の列に目印の値を持つ封印の部分の行。
人工の取得の開始時点 2024-01-14T22:00Z）から、承認済みの後継の版を作って使う。
実際のスワップの値・実物の CSV・`data/` の中身は読まない。

- W8 最終検証の読む口: 許可の並びの週だけを開く。並びに無い週・別の通貨ペア・換算用にだけ読む
  partition の週のファイルは開かない。許可を渡さない読み取りは何も開かずに拒む。1 バイト違う
  ファイル・記録に無い週は読めない（理由に値・日付を書かない）。
- W9 版の選び方: 指し示しのファイルの読込と、計画の段の検査（(1) 承認済み・(2) 研究の期間の部分の
  ダイジェスト・(3) 封印の部分の最後の日、保存先の有無、使う週のファイルのハッシュ。中身は解釈
  しない。D50 の実装 PR 8 の確認ページ 3 回目の答え 4 = A）。どれかを満たさなければ理由を返す（最終
  検証の手順の中で封印の利用の記録が増えないことは`tests/integration/app/test_final_run.py`）。
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.swap_successor import SEALED_SUCCESSOR_PATH, load_sealed_successor
from odyssey_fx.app.swap_sealed import SealedSwapAccepted, accept_sealed_swap
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.adapters.swap_table_store import (
    final_successor_problems,
    granted_swap_partitions,
    load_final_swap_table,
)
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant, GrantedRead
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.marketdata.domain.swap_table import (
    SwapLookupMiss,
    SwapTable,
    SwapTableRef,
    SwapTableUnavailable,
    SwapValue,
)
from tests.fixtures.swap_ingest import NOW, SEALED_MARKER
from tests.fixtures.swap_sealed import FETCH_DATE, fixed_ids, fixed_now, sealed_repo
from tools.ops.swap_ingest.stages import approve

REPO_ROOT = Path(__file__).resolve().parents[3]

#: 人工の封印の部分の週（人工の取得の開始時点 2024-01-14T22:00Z で区分が変わる）。
WEEK_A = ("HOLDOUT_SINCE_2024", "2024-01-01T00:00:00Z")
WEEK_B = ("HOLDOUT_SINCE_2024", "2024-01-07T22:00:00Z")
WEEK_C = ("FORWARD_HOLDOUT", "2024-01-14T22:00:00Z")
WEEK_D = ("FORWARD_HOLDOUT", "2024-01-21T22:00:00Z")
#: 人工の封印の部分に無い週（人工の行の最後の日 2024-01-26 より後）。
WEEK_LATER = ("FORWARD_HOLDOUT", "2024-01-28T22:00:00Z")


def _partition(
    symbol: str, week: tuple[str, str], timeframe: str = "1m", basis: PriceBasis = PriceBasis.BID
) -> PartitionId:
    access_class, start = week
    return PartitionId(
        series=SeriesId(
            symbol=Symbol(symbol), timeframe=TimeframeRef(id=timeframe, version=1), basis=basis
        ),
        access_class=AccessClass(access_class),
        period_start=UtcTime.parse(start),
    )


def _grant(*partitions: PartitionId) -> FinalReadGrant:
    reads = sorted(
        (GrantedRead(snapshot_id="artificial-sealed", partition_id=item) for item in partitions),
        key=lambda item: (
            str(item.partition_id.series),
            item.partition_id.period_start.value.isoformat()
            if item.partition_id.period_start
            else "",
        ),
    )
    return FinalReadGrant(permit_id="artificial-permit", reads=tuple(reads))


class _Successor:
    """承認済みの人工の後継の版（`tables` は値の版の保存先。書き換えるテストは写しを使う）。"""

    def __init__(self, tables: Path, version: str, digest: str) -> None:
        self.tables = tables
        self.version = version
        self.digest = digest

    @property
    def ref(self) -> SwapTableRef:
        return SwapTableRef(version_id=self.version, research_part_digest=self.digest)

    def copy(self, target: Path) -> _Successor:
        shutil.copytree(self.tables, target)
        return _Successor(target, self.version, self.digest)


@pytest.fixture(scope="module")
def successor(tmp_path_factory: pytest.TempPathFactory) -> _Successor:
    repo = sealed_repo(tmp_path_factory.mktemp("final-swap"))
    result = accept_sealed_swap(
        repo_root=repo.root,
        base=repo.base,
        fetch_date=FETCH_DATE,
        now=fixed_now,
        new_id=fixed_ids(),
    )
    assert isinstance(result, SealedSwapAccepted)
    out: list[str] = []
    assert (
        approve(
            repo.workspace.layout,
            version=result.version_id,
            by="tester",
            comment=None,
            now=NOW,
            out=out.append,
        )
        == 0
    ), out
    return _Successor(repo.tables, result.version_id, result.research_part_digest)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """`sealed/` の下で開いたファイル（値の版のディレクトリからの相対パス）を記録する。"""
    seen: list[str] = []
    real_read_bytes = Path.read_bytes
    real_read_text = Path.read_text
    real_open = Path.open

    def note(path: Path) -> None:
        parts = path.parts
        if "sealed" in parts:
            seen.append("/".join(parts[parts.index("sealed") :]))

    def read_bytes(self: Path) -> bytes:
        note(self)
        return real_read_bytes(self)

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        note(self)
        return real_read_text(self, *args, **kwargs)

    def open_(self: Path, *args: Any, **kwargs: Any) -> Any:
        note(self)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "open", open_)
    yield seen


def _file(symbol: str, week: tuple[str, str]) -> str:
    access_class, start = week
    stamp = UtcTime.parse(start).value.strftime("%Y%m%dT%H%MZ")
    return f"sealed/{symbol}/{access_class}/{stamp}.csv"


def _no_values(text: str) -> None:
    assert SEALED_MARKER not in text
    assert "2024-01-" not in text


# --- W8 最終検証の読む口 -----------------------------------------------------------------------


def test_w8_reads_only_the_granted_weeks_of_the_execution_pair(
    successor: _Successor, opened: list[str]
) -> None:
    grant = _grant(
        _partition("USDJPY", WEEK_A),
        _partition("USDJPY", WEEK_A, timeframe="1h"),
        _partition("USDJPY", WEEK_A, basis=PriceBasis.ASK),
        _partition("USDJPY", WEEK_C),
        _partition("EURUSD", WEEK_B),
    )
    table = load_final_swap_table(successor.tables, successor.ref, grant, symbol="USDJPY")
    assert isinstance(table, SwapTable), table
    # 同じ週の複数の系列は 1 つのファイル。並びに無い週・別の通貨ペアのファイルは開かない。
    assert set(opened) == {_file("USDJPY", WEEK_A), _file("USDJPY", WEEK_C)}
    assert table.ref == successor.ref
    marker = Decimal(SEALED_MARKER)
    # 研究の期間の付与は後継の版の table.csv から（研究の run と同じ行）。
    research = table.lookup(date(2023, 12, 29), "USDJPY", "LONG")
    assert isinstance(research, SwapValue) and research.value != marker
    # 許可の週の封印の行は引ける（人工の目印の値）。
    for day in (date(2024, 1, 2), date(2024, 1, 16)):
        found = table.lookup(day, "USDJPY", "SHORT")
        assert isinstance(found, SwapValue) and found.value == marker, day
    # 並びに無い週・別の通貨ペアは引けない（値を埋めない）。
    assert table.lookup(date(2024, 1, 9), "USDJPY", "LONG") is SwapLookupMiss.NO_ROW
    assert table.lookup(date(2024, 1, 2), "EURUSD", "LONG") is SwapLookupMiss.NO_ROW
    assert table.lookup(date(2024, 1, 23), "USDJPY", "LONG") is SwapLookupMiss.AFTER_LAST_DATE


def test_w8_conversion_only_partitions_are_not_read(
    successor: _Successor, opened: list[str]
) -> None:
    """円以外の決済通貨の候補: 換算用にだけ読む USDJPY の週のスワップは読まない（仮置き 159）。"""
    conversion = (_partition("USDJPY", WEEK_A), _partition("USDJPY", WEEK_C))
    grant = _grant(_partition("EURUSD", WEEK_A), _partition("EURUSD", WEEK_C), *conversion)
    table = load_final_swap_table(
        successor.tables, successor.ref, grant, symbol="EURUSD", exclude=conversion
    )
    assert isinstance(table, SwapTable), table
    assert set(opened) == {_file("EURUSD", WEEK_A), _file("EURUSD", WEEK_C)}
    assert table.lookup(date(2024, 1, 2), "USDJPY", "LONG") is SwapLookupMiss.NO_ROW
    # 除く partition は週ではなく partition の単位（同じ通貨ペアでも並びの別の partition は読む）。
    assert granted_swap_partitions(
        grant.reads, "USDJPY", exclude=(_partition("USDJPY", WEEK_C),)
    ) == (("USDJPY", "HOLDOUT_SINCE_2024", "20240101T0000Z"),)


@pytest.mark.parametrize("grant", [None, "a quality-check permit", object()])
def test_w8_a_read_without_the_final_grant_opens_nothing(
    successor: _Successor, opened: list[str], grant: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    touched: list[Path] = []
    real_is_file = Path.is_file

    def is_file(self: Path) -> bool:
        touched.append(self)
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", is_file)
    with pytest.raises(HoldoutAccessViolation):
        load_final_swap_table(successor.tables, successor.ref, grant, symbol="USDJPY")
    assert opened == []
    assert touched == []


def test_w8_a_changed_partition_file_cannot_be_read_and_the_cause_has_no_values(
    successor: _Successor, tmp_path: Path
) -> None:
    copy = successor.copy(tmp_path / "tables")
    path = copy.tables / copy.version / _file("USDJPY", WEEK_A)
    data = bytearray(path.read_bytes())
    data[-2] = ord("0") if data[-2] != ord("0") else ord("1")
    path.write_bytes(bytes(data))
    table = load_final_swap_table(
        copy.tables, copy.ref, _grant(_partition("USDJPY", WEEK_A)), symbol="USDJPY"
    )
    assert isinstance(table, SwapTableUnavailable)
    assert "does not match its recorded SHA-256" in table.cause
    _no_values(table.cause)


def test_w8_a_malformed_partition_that_matches_its_hash_gives_no_line_or_date(
    successor: _Successor, tmp_path: Path
) -> None:
    """記録のハッシュと合っても行の形が違えば読めない（理由に行番号・日付・値を書かない）。"""
    import hashlib
    import json

    copy = successor.copy(tmp_path / "tables")
    directory = copy.tables / copy.version
    relative = _file("USDJPY", WEEK_A)
    lines = (directory / relative).read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace("USDJPY", "EURUSD")
    body = ("\n".join(lines) + "\n").encode("utf-8")
    (directory / relative).write_bytes(body)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["identity"]["sealed_part"]["partitions"]:
        if f"sealed/{entry[0]}/{entry[1]}/{entry[2]}.csv" == relative:
            entry[4] = hashlib.sha256(body).hexdigest()
    from odyssey_fx.marketdata.domain.swap_table import version_id

    new_id = version_id(manifest["identity"])
    manifest["id"] = new_id
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    directory.rename(copy.tables / new_id)
    table = load_final_swap_table(
        copy.tables,
        SwapTableRef(version_id=new_id, research_part_digest=copy.digest),
        _grant(_partition("USDJPY", WEEK_A)),
        symbol="USDJPY",
    )
    assert isinstance(table, SwapTableUnavailable)
    assert table.cause.endswith("is malformed")
    assert "line" not in table.cause
    _no_values(table.cause)


def test_w8_a_granted_week_the_successor_lacks_cannot_be_read(successor: _Successor) -> None:
    table = load_final_swap_table(
        successor.tables,
        successor.ref,
        _grant(_partition("USDJPY", WEEK_A), _partition("USDJPY", WEEK_LATER)),
        symbol="USDJPY",
    )
    assert isinstance(table, SwapTableUnavailable)
    assert "records no swap partition" in table.cause


def test_w8_a_grant_without_the_execution_pair_reads_nothing(
    successor: _Successor, opened: list[str]
) -> None:
    table = load_final_swap_table(
        successor.tables, successor.ref, _grant(_partition("EURUSD", WEEK_A)), symbol="USDJPY"
    )
    assert isinstance(table, SwapTableUnavailable)
    assert opened == []


# --- W9 版の選び方 -------------------------------------------------------------------------


def test_w9_the_pointer_of_the_repository_names_the_approved_successor() -> None:
    """版管理の指し示しのファイル（人間が merge で承認する。D29-26 (a)）。値の版は読まない。"""
    assert load_sealed_successor(REPO_ROOT / SEALED_SUCCESSOR_PATH) == (
        "11e8d89c385bf1c6b6da5b6b51c2e2965d2445d78d8085e0028b22e5b6e06e66"
    )


@pytest.mark.parametrize(
    "text",
    [
        None,
        "schema_version: 1\ndecision: D29-26\n",
        "schema_version: 2\ndecision: D29-26\nversion_id: " + "a" * 64 + "\n",
        "schema_version: 1\ndecision: D29-25\nversion_id: " + "a" * 64 + "\n",
        "schema_version: 1\ndecision: D29-26\nversion_id: " + "A" * 64 + "\n",
        "schema_version: 1\ndecision: D29-26\nversion_id: " + "a" * 64 + "\nextra: 1\n",
    ],
)
def test_w9_a_missing_or_malformed_pointer_is_a_config_error(
    tmp_path: Path, text: str | None
) -> None:
    path = tmp_path / "sealed_successor.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_sealed_successor(path)


def _problems(
    successor: _Successor,
    *,
    digest: str | None = None,
    last: date | None = date(2024, 1, 26),
    weeks: tuple[tuple[str, str], ...] = (WEEK_A, WEEK_D),
) -> str | None:
    return final_successor_problems(
        successor.tables,
        successor.version,
        research_part_digest=successor.digest if digest is None else digest,
        required_last_date=last,
        partitions=granted_swap_partitions(
            _grant(*(_partition("USDJPY", week) for week in weeks)).reads, "USDJPY"
        ),
    )


def test_w9_an_approved_successor_that_covers_the_window_passes_reading_only_the_used_files(
    successor: _Successor, opened: list[str]
) -> None:
    assert _problems(successor) is None
    assert _problems(successor, last=None) is None
    # ハッシュを照らすのは、run が読む通貨ペアと週のファイルだけ。
    assert set(opened) == {_file("USDJPY", WEEK_A), _file("USDJPY", WEEK_D)}


def test_w9_a_broken_file_is_refused_before_the_seal_and_only_if_it_is_used(
    successor: _Successor, tmp_path: Path
) -> None:
    copy = successor.copy(tmp_path / "tables")
    directory = copy.tables / copy.version
    (directory / _file("USDJPY", WEEK_B)).write_bytes(b"broken")
    (directory / _file("EURUSD", WEEK_A)).write_bytes(b"broken")
    assert _problems(copy) is None
    (directory / _file("USDJPY", WEEK_D)).write_bytes(b"broken")
    problem = _problems(copy)
    assert problem is not None and "does not match its recorded SHA-256" in problem
    assert "USDJPY" not in problem
    _no_values(problem)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("unapproved", "not approved yet"),
        ("digest", "research-period digest"),
        ("last_date", "仮置き 160 の (3)"),
        ("unrecorded_week", "records no swap partition"),
        ("absent_file", "not present here"),
        ("absent_table", "the table file"),
        ("no_version", "does not exist"),
        ("not_ingested", "no ingested sealed part"),
    ],
)
def test_w9_a_successor_that_fails_a_check_is_refused_before_any_seal_is_opened(
    successor: _Successor, tmp_path: Path, opened: list[str], change: str, expected: str
) -> None:
    import json

    copy = successor.copy(tmp_path / "tables")
    directory = copy.tables / copy.version
    kwargs: dict[str, Any] = {}
    if change == "unapproved":
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        manifest["approval"] = None
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    elif change == "digest":
        kwargs["digest"] = "0" * 64
    elif change == "last_date":
        kwargs["last"] = date(2024, 1, 29)
    elif change == "unrecorded_week":
        kwargs["weeks"] = (WEEK_A, WEEK_LATER)
    elif change == "absent_file":
        (directory / _file("USDJPY", WEEK_D)).unlink()
    elif change == "absent_table":
        (directory / "table.csv").unlink()
    elif change == "no_version":
        shutil.rmtree(directory)
    elif change == "not_ingested":
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        manifest["sealed_part"]["status"] = "NOT_INGESTED"
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    opened.clear()
    problem = _problems(copy, **kwargs)
    assert problem is not None and expected in problem, problem
    assert opened == []
    _no_values(problem.replace("2024-01-26", "").replace("2024-01-29", ""))


def test_w9_a_changed_identity_is_refused(successor: _Successor, tmp_path: Path) -> None:
    import json

    copy = successor.copy(tmp_path / "tables")
    path = copy.tables / copy.version / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["identity"]["sealed_part"]["partitions"].pop()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    problem = _problems(copy)
    assert problem is not None and "does not hash to its identifier" in problem
