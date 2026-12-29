"""幅の表の封印の部分の取り込みのテストの、人工のリポジトリ（D50 の実装 PR 7）。

**値・日付・窓の設定・必要な日数はすべて作り話**（実際のスプレッドとは無関係）。本物の設定から写すのは
カレンダーと銘柄の設定だけ。必要な日数は、短い人工の期間で「足りない」と「足りる」の両方が出るように
4 日（δ = 1/2）にする。

組み立て: 承認済みの研究期間だけの表の版（補正の値つき）、8 通貨の封印の 1 分足（15 分に 1 本だけの
人工の足）を持つ承認済みの snapshot、許可の定義、空の閲覧の記録。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.quality_checks import QUALITY_CHECKS_DIRECTORY
from odyssey_fx.app.config.sealed_window import SEALED_WINDOW_PATH
from odyssey_fx.app.config.spread_sealed import SEALED_REQUIRED_DAYS_PATH
from odyssey_fx.app.spread_sealed import SPREAD_SEALED_CALENDAR_PATH, spread_sealed_config_digest
from odyssey_fx.common.money import Price
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.adapters.quality_access_log_store import QUALITY_ACCESS_LOG_PATH
from odyssey_fx.marketdata.application.partition_digest import partition_digest_hex
from odyssey_fx.marketdata.domain import spread_table as sp
from odyssey_fx.marketdata.domain.access import AccessClass, sealed_partition_period
from odyssey_fx.marketdata.domain.bar import Bar, MinuteSource, Provenance, ProvenanceKind
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import (
    Approval,
    Mt5AcquisitionRecord,
    Mt5ConversionRecord,
    PartitionId,
    PartitionRecord,
    SeriesManifest,
)
from odyssey_fx.marketdata.domain.time_rule import TimeRuleTableRef, TimeRuleVariant
from tests.fixtures.swap_sealed import WINDOW_YAML
from tests.fixtures.synthetic import snapshots as synthetic
from tools.survey import spread_table as research_tool

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
SYMBOLS: Final = (
    "AUDJPY",
    "AUDUSD",
    "EURJPY",
    "EURUSD",
    "GBPJPY",
    "GBPUSD",
    "USDCHF",
    "USDJPY",
)
#: 自分の通貨の補正の値を持つ通貨（tick のある通貨）。
OWN: Final = ("EURJPY", "EURUSD", "GBPJPY", "USDJPY")
#: 目印の幅（ポイント。あり得ない大きさの作り話）と、目印の補正の倍率。
MARKER_POINTS: Final = 7654321
POOLED_RATIO: Final = "1234577/1000003"
OWN_RATIO: Final = "7654337/1000003"
#: 人工の取得の開始時点（`WINDOW_YAML`）。
ACQUISITION_START: Final = UtcTime.parse("2024-01-14T22:00:00Z")
WEEKS: Final = 6
REQUIRED: Final = 4
DEFINITION: Final = "oanda_spread_sealed_accept.yaml"

SpreadOf = Callable[[str, datetime], int | None]


def periods(count: int = WEEKS) -> list[Interval]:
    out: list[Interval] = []
    start = UtcTime.parse("2024-01-01T00:00:00Z")
    for _ in range(count):
        out.append(sealed_partition_period(start))
        start = out[-1].end
    return out


def constant(_symbol: str, _moment: datetime) -> int | None:
    return MARKER_POINTS


def series_of(symbol: str) -> SeriesId:
    return SeriesId(Symbol(symbol), TimeframeRef("1m", 1), PriceBasis.BID)


def bar_at(symbol: str, moment: datetime, spread: int) -> Bar:
    start, end = UtcTime(moment), UtcTime(moment + timedelta(minutes=1))
    return Bar(
        series=series_of(symbol),
        interval=Interval(start=start, end=end),
        open=Price(Decimal("1")),
        high=Price(Decimal("1")),
        low=Price(Decimal("1")),
        close=Price(Decimal("1")),
        volume=Decimal("1"),
        available_at=end,
        provenance=Provenance(kind=ProvenanceKind.HISTDATA, source_ref="artificial"),
        coverage=None,
        minute=MinuteSource(api_time=int(moment.timestamp()), time_rule_row=1, spread=spread),
    )


def bars_of(symbol: str, period: Interval, spread_of: SpreadOf = constant) -> list[Bar]:
    """開場の 15 分ごとに 1 本の人工の足（`spread_of` が `None` の時刻は記録なし）。"""
    calendar = load_calendar(REPO_ROOT / SPREAD_SEALED_CALENDAR_PATH)
    out: list[Bar] = []
    for part in calendar.sessions(period):
        moment = part.start.value
        while moment < part.end.value:
            spread = spread_of(symbol, moment)
            if spread is not None:
                out.append(bar_at(symbol, moment, spread))
            second = (int(moment.timestamp()) // 900 + 1) * 900
            moment = datetime.fromtimestamp(second, UTC)
    return out


def write_sealed_snapshot(
    root: Path,
    symbol: str,
    weeks: Sequence[Interval],
    *,
    spread_of: SpreadOf = constant,
    approved_at: str | None = "2026-11-20T00:00:00Z",
    variant: TimeRuleVariant = TimeRuleVariant.STANDARD,
) -> str:
    """封印の 1 分足の partition を持つ人工の snapshot を書き、識別子を返す。"""
    series = series_of(symbol)
    bars = {week.start: bars_of(symbol, week, spread_of) for week in weeks}
    records = tuple(
        PartitionRecord(
            partition_id=PartitionId(
                series=series,
                access_class=AccessClass.FORWARD_HOLDOUT
                if week.start >= ACQUISITION_START
                else AccessClass.HOLDOUT_SINCE_2024,
                period_start=week.start,
            ),
            interval=week,
            bar_count=len(bars[week.start]),
            digest=ContentDigest.sha256(partition_digest_hex(bars[week.start])),
        )
        for week in weeks
    )
    covered = Interval(start=weeks[0].start, end=weeks[-1].end)
    base = synthetic.manifest(
        partitions=records,
        series_records=(
            SeriesManifest(
                series_id=series,
                covered_interval=covered,
                bar_count=sum(len(item) for item in bars.values()),
                partitions=tuple(record.partition_id for record in records),
            ),
        ),
        approval=None
        if approved_at is None
        else Approval(
            approved_by="試験", approved_at=UtcTime.parse(approved_at), comment="人工の封印"
        ),
    )
    mt5 = Mt5ConversionRecord(
        route="oanda_mt5_m1",
        column_mapping="oanda_mt5_m1@1",
        fetch_manifest_sha256="a" * 64,
        time_rule_table=TimeRuleTableRef(
            table_id="artificial", version=1, sha256="b" * 64, variant=variant
        ),
        acquisitions=(
            Mt5AcquisitionRecord(symbol=Symbol(symbol), data_interval=covered, acquired=(covered,)),
        ),
    )
    manifest = replace(base, conversion=replace(synthetic.CONVERSION, mt5=mt5))
    snapshot_id = str(manifest.snapshot_id())
    snapshots = root / "data" / "snapshots"
    store = ParquetSnapshotStore(root=snapshots)
    (snapshots / snapshot_id).mkdir(parents=True)
    store.write_manifest(snapshot_id, manifest)
    for record in records:
        store.write_partition(snapshot_id, record.partition_id, bars[record.interval.start])
    return snapshot_id


def write_base(
    root: Path,
    *,
    approved: bool = True,
    split: str = "all",
    form: str = "ratio_global",
    own: Sequence[str] = OWN,
    correction_change: Callable[[dict[str, Any]], None] | None = None,
    code: Mapping[str, Any] | None = None,
) -> str:
    """人工の研究期間だけの表の版（補正の値のファイルつき）を書き、識別子を返す。"""
    kinds = sp.KIND_SETS["5"]
    period = "all" if split == "all" else "2020"
    rows = [
        sp.TableRow(symbol, period, kind, slot, Decimal("0.02"), 0, 1, 0)
        for symbol in SYMBOLS
        for kind in kinds
        for slot in range(sp.SLOTS_PER_DAY)
    ]
    partitions = {symbol: sp.SymbolPartition(split, "5") for symbol in SYMBOLS}
    params = {
        "delta": "11/200",
        "z": "2",
        "p": "1/2",
        "n": 331,
        "correction_form": form,
        "correction_pooling": "per_pair",
    }
    inputs = {
        "symbols": {
            symbol: hashlib.sha256(
                (root / "configs" / "symbols" / f"{symbol}.yaml").read_bytes()
            ).hexdigest()
            for symbol in SYMBOLS
        },
        "tick_files": {symbol: [] for symbol in own},
        # 今の研究期間のツールと共通のコードのハッシュ。`code` で、別の組で作った記録にする。
        **(research_tool.code_hashes() if code is None else code),
    }
    identity = sp.identity_material(rows, partitions, params, inputs)
    version = sp.version_id(identity)
    correction = {
        "correction": {
            "5": {
                "pooled": [{"key": None, "value": POOLED_RATIO}],
                **{symbol: [{"key": None, "value": OWN_RATIO}] for symbol in OWN},
            }
        }
    }
    if correction_change is not None:
        correction_change(correction["correction"]["5"])
    table, body = sp.table_csv_bytes(rows), json.dumps(correction).encode()
    directory = root / "data" / "spread_tables" / version
    directory.mkdir(parents=True)
    (directory / sp.TABLE_FILE).write_bytes(table)
    (directory / "correction.json").write_bytes(body)
    manifest = {
        "schema": sp.MANIFEST_SCHEMA,
        "id": version,
        "research_part_digest": identity["research_part_digest"],
        "identity": identity,
        "table": {
            "file": sp.TABLE_FILE,
            "sha256": hashlib.sha256(table).hexdigest(),
            "rows": len(rows),
        },
        "correction": {
            "file": "correction.json",
            "sha256": hashlib.sha256(body).hexdigest(),
        },
        "summary": {},
        "approval": {"by": "人工の承認者", "at_utc": "2026-12-21T00:00:00Z"} if approved else None,
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return version


@dataclass
class SpreadRepo:
    """取り込みのテストの一時のリポジトリ。"""

    root: Path
    base: str

    @property
    def tables(self) -> Path:
        return self.root / "data" / "spread_tables"

    @property
    def place(self) -> Path:
        """後継の版の仮の保存先（版管理の外。取り込みが作るまで無い）。"""
        return self.root.with_name(f"{self.root.name}_place")

    def directory(self, version: str) -> Path:
        """版の保存先（仮の保存先にあればそちら、無ければ元の表の保存先）。"""
        built = self.place / version
        return built if built.is_dir() else self.tables / version

    def versions(self) -> list[str]:
        """元の表の保存先と仮の保存先にあるフォルダの名前（組み立ての途中の物も含む）。"""
        places = [place for place in (self.tables, self.place) if place.is_dir()]
        return sorted(path.name for place in places for path in place.iterdir())

    def manifest(self, version: str) -> dict[str, Any]:
        text = (self.directory(version) / "manifest.json").read_text(encoding="utf-8")
        payload: dict[str, Any] = json.loads(text)
        return payload

    def access_log(self) -> str:
        return (self.root / QUALITY_ACCESS_LOG_PATH).read_text(encoding="utf-8")

    def write_definition(self) -> None:
        """本物の許可の定義の、設定のダイジェストだけを人工の設定の値に替えて置く。"""
        text = (REPO_ROOT / QUALITY_CHECKS_DIRECTORY / DEFINITION).read_text(encoding="utf-8")
        lines = [
            f"config_digest: {spread_sealed_config_digest(self.root)}"
            if line.startswith("config_digest:")
            else line
            for line in text.splitlines()
        ]
        directory = self.root / QUALITY_CHECKS_DIRECTORY
        directory.mkdir(parents=True, exist_ok=True)
        (directory / DEFINITION).write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_configs(root: Path) -> None:
    """カレンダー・銘柄の設定（本物の写し）と、人工の窓・必要な日数の設定・空の閲覧の記録。"""
    (root / SPREAD_SEALED_CALENDAR_PATH).parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / SPREAD_SEALED_CALENDAR_PATH, root / SPREAD_SEALED_CALENDAR_PATH)
    (root / "configs" / "symbols").mkdir()
    for symbol in SYMBOLS:
        name = Path("configs") / "symbols" / f"{symbol}.yaml"
        shutil.copyfile(REPO_ROOT / name, root / name)
    (root / SEALED_WINDOW_PATH).parent.mkdir(parents=True)
    (root / SEALED_WINDOW_PATH).write_text(WINDOW_YAML, encoding="utf-8")
    (root / SEALED_REQUIRED_DAYS_PATH).parent.mkdir(parents=True)
    (root / SEALED_REQUIRED_DAYS_PATH).write_text(
        "schema_version: 1\ndecision: D50\npurpose: FINAL_VALIDATION\n"
        f'required_days: {REQUIRED}\ndelta: "1/2"\nz: "2"\np: "1/2"\n',
        encoding="utf-8",
    )
    (root / QUALITY_ACCESS_LOG_PATH).parent.mkdir(parents=True)
    (root / QUALITY_ACCESS_LOG_PATH).write_bytes(b"")


def commit_configs(root: Path) -> None:
    """設定と人工の `uv.lock` だけを版管理に入れる（取り込みがコミットを記録に残すため）。"""
    (root / "uv.lock").write_text("# 人工\n", encoding="utf-8")
    identity = ["-c", "user.name=artificial", "-c", "user.email=artificial@example.invalid"]
    for args in (
        ["init", "--quiet"],
        ["add", "configs", "uv.lock"],
        [*identity, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "artificial"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def build_repo(root: Path, *, spread_of: SpreadOf = constant, weeks: int = WEEKS) -> SpreadRepo:
    """8 通貨の封印の 1 分足と承認済みの元の版を置いた一時のリポジトリ。"""
    write_configs(root)
    for symbol in SYMBOLS:
        write_sealed_snapshot(root, symbol, periods(weeks), spread_of=spread_of)
    repo = SpreadRepo(root=root, base=write_base(root))
    repo.write_definition()
    commit_configs(root)
    return repo
