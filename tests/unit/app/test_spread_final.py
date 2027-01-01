"""最終検証が幅の表の後継の版を確かめて読む口（D50 第6.3.1節の B6・B7・P13・P15。実装 PR 8）。

材料は人工（値・日付・識別子は作り話）。本物の封印のデータ・表・閲覧の記録は読まない。例外は、版管理
の指し示しのファイルと、それが指す版の記録（`manifest.json`）を確かめる 2 件だけ（比べる研究期間の
表の版は、研究ポリシー第 7 版のファイルから読む）。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import ROUND_UP, Context, Decimal, localcontext
from fractions import Fraction
from pathlib import Path

import polars as pl
import pytest

from odyssey_fx.app import spread_final as module
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.research_policy import load_research_policy, research_policy_path
from odyssey_fx.app.config.spread_sealed import SEALED_REQUIRED_DAYS_PATH
from odyssey_fx.app.config.spread_successor import SPREAD_SUCCESSOR_PATH, load_spread_successor
from odyssey_fx.app.holdout_access_log import GitHoldoutAccessLog
from odyssey_fx.app.spread_final import (
    SPREAD_TABLES_DIRECTORY,
    SpreadStop,
    SpreadStopKind,
    SpreadSuccessor,
    confirm_days,
    confirm_successor,
    spread_refusal,
)
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import UtcTime
from odyssey_fx.common.timeframe import TimeframeRef
from odyssey_fx.common.trading_slot import TradingSlot
from odyssey_fx.evaluation.domain.final_validation import FinalReason
from odyssey_fx.evaluation.domain.policy_basis import PerSymbolComparisonBasisV7
from odyssey_fx.marketdata.adapters.spread_final_store import (
    SpreadWeekKey,
    granted_spread_weeks,
    load_final_spread_table,
    read_successor_record,
    series_files_problem,
)
from odyssey_fx.marketdata.domain import spread_sealed_series
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, SealedSpreadStop
from odyssey_fx.marketdata.domain.final_grant import FinalReadGrant, GrantedRead
from odyssey_fx.marketdata.domain.quality_access import ToolRef
from odyssey_fx.marketdata.domain.series import PriceBasis, SeriesId
from odyssey_fx.marketdata.domain.snapshot import PartitionId
from odyssey_fx.marketdata.domain.spread_table import (
    SpreadTable,
    SpreadTableRef,
    SpreadTableUnavailable,
)
from tests.fixtures.git_origin import git, isolate_git, publish_repo
from tests.fixtures.spread_final import approved_repo, point_to
from tests.fixtures.spread_sealed import (
    ACQUISITION_START,
    OWN_RATIO,
    SpreadRepo,
    bars_of,
    periods,
    write_sealed_snapshot,
)
from tools.ops.successor_differences import facts_of
from tools.survey import spread_table as research_tool

WEEKS = 6
POINT = Decimal("0.001")
REPO_ROOT = Path(__file__).resolve().parents[3]
#: 版管理の指し示しが指す後継の版（承認の記録は PR #662）。
APPROVED_SUCCESSOR = "314a67f5f6085122dbf048fb7e6f335551ce0c8969a6561346514d5d80bf524a"


def _research_table() -> SpreadTableRef:
    """研究ポリシー第 7 版が固定する研究期間の表の版（D50 第6.3.1節の 2026-12-29 の注記）。

    全通貨が同じ版を指すことは、読込の検査 E14 が確かめるので、1 通貨だけを見る。
    """
    policy = load_research_policy(
        research_policy_path(REPO_ROOT, "research_policy", 7),
        policy_id="research_policy",
        version=7,
    )
    assert policy.evaluation_standard is not None
    basis = policy.evaluation_standard.comparison_basis
    assert isinstance(basis, PerSymbolComparisonBasisV7)
    table = basis.spread_table_of("USDJPY")
    assert table is not None
    return table.ref


def _uneven(symbol: str, moment: datetime) -> int | None:
    """通貨と時刻で変わる人工の幅（欠け・負・0 も混ざる。日数は 6 週で足りる）。"""
    if (moment.day, moment.hour) == (9, 12):
        return None
    if (moment.day, moment.hour) == (10, 5):
        return -5
    return (moment.day * 7 + moment.hour * 3 + moment.minute // 15 + ord(symbol[0])) % 97 * 13


class _Case:
    def __init__(self, repo: SpreadRepo, ref: SpreadTableRef) -> None:
        self.repo = repo
        self.ref = ref

    @property
    def log(self) -> GitHoldoutAccessLog:
        log = GitHoldoutAccessLog(self.repo.root, self.repo.root / "data" / "snapshots")
        log.fetch_origin()
        return log

    @property
    def directory(self) -> Path:
        return self.repo.tables / self.ref.version_id

    def commit(self) -> None:
        git(self.repo.root, "add", "-A")
        git(self.repo.root, "commit", "--quiet", "-m", "change")
        git(self.repo.root, "push", "--quiet", "origin", "main")

    def confirm(self, ref: SpreadTableRef | None = None) -> SpreadSuccessor | SpreadStop:
        return confirm_successor(self.repo.root, self.repo.tables, self.log, ref or self.ref)

    def stop(self) -> SpreadStop:
        found = self.confirm()
        assert isinstance(found, SpreadStop), found
        return found


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> _Case:
    root = tmp_path_factory.mktemp("spread_final")
    return _Case(*approved_repo(root / "repo", weeks=WEEKS, spread_of=_uneven))


@pytest.fixture
def case(template: _Case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Case:
    isolate_git(monkeypatch, tmp_path / "home")
    root = tmp_path / "repo"
    shutil.copytree(template.repo.root, root)
    publish_repo(root, tmp_path / "origin.git")
    return _Case(SpreadRepo(root=root, base=template.repo.base), template.ref)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`sealed/` の下で中身を読んだファイル。"""
    seen: list[str] = []
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if "sealed" in self.parts:
            seen.append("/".join(self.parts[self.parts.index("sealed") :]))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return seen


def _read(symbol: str, start: UtcTime, timeframe: str = "15m") -> GrantedRead:
    forward = start >= ACQUISITION_START
    return GrantedRead(
        snapshot_id="artificial",
        partition_id=PartitionId(
            series=SeriesId(Symbol(symbol), TimeframeRef(timeframe, 1), PriceBasis.BID),
            access_class=AccessClass.FORWARD_HOLDOUT if forward else AccessClass.HOLDOUT_SINCE_2024,
            period_start=start,
        ),
    )


def _grant(*reads: GrantedRead) -> FinalReadGrant:
    ordered = sorted(
        reads, key=lambda item: (str(item.partition_id.series), str(item.partition_id.period_start))
    )
    return FinalReadGrant(permit_id="artificial", reads=tuple(ordered))


def _weeks(count: int, symbol: str = "USDJPY", first: int = 0) -> tuple[SpreadWeekKey, ...]:
    return granted_spread_weeks(
        [_read(symbol, item.start) for item in periods(count)[first:]], symbol
    )


# --- 指し示しのファイル ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        None,
        "schema_version: 1\ndecision: D50-5\n",
        "schema_version: 2\ndecision: D50-5\nversion_id: " + "a" * 64 + "\n",
        "schema_version: 1\ndecision: D29-26\nversion_id: " + "a" * 64 + "\n",
        "schema_version: 1\ndecision: D50-5\nversion_id: " + "A" * 64 + "\n",
        "schema_version: 1\ndecision: D50-5\nversion_id: " + "a" * 64 + "\nextra: 1\n",
    ],
)
def test_a_missing_or_malformed_pointer_is_a_config_error(tmp_path: Path, text: str | None) -> None:
    path = tmp_path / "sealed_successor.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_spread_successor(path)


def test_the_pointer_names_one_version(tmp_path: Path) -> None:
    point_to(tmp_path, "a" * 64)
    assert load_spread_successor(tmp_path / SPREAD_SUCCESSOR_PATH) == "a" * 64


def test_the_pointer_of_the_repository_names_the_approved_successor() -> None:
    """版管理の指し示しのファイル（人間が merge で承認する。D50 第6.3.1節の B6）。"""
    assert load_spread_successor(REPO_ROOT / SPREAD_SUCCESSOR_PATH) == APPROVED_SUCCESSOR


def test_the_record_of_the_version_the_repository_points_to_is_an_approved_successor() -> None:
    """版の記録だけで見る。値の表・系列は開かず、週・通貨・件数は、落ちたときの文にも出さない。

    `read_successor_record` が、識別子・承認・研究期間のダイジェスト・封印の部分の有無を確かめる
    （1 つでも外れれば例外）。
    """
    version = load_spread_successor(REPO_ROOT / SPREAD_SUCCESSOR_PATH)
    tables = REPO_ROOT / SPREAD_TABLES_DIRECTORY
    research = _research_table()
    read_successor_record(
        tables,
        SpreadTableRef(version_id=version, research_part_digest=research.research_part_digest),
    )
    assert facts_of(tables, version)["元の表の版"] == research.version_id


# --- 記録の照らし（版管理の記録だけ）----------------------------------------------------------


def test_an_approved_successor_on_main_is_confirmed_without_opening_the_series(
    case: _Case, opened: list[str]
) -> None:
    found = case.confirm()
    assert isinstance(found, SpreadSuccessor), found
    assert found.ref == case.ref
    # 元の表の版の識別子が違っても、研究期間の部分の値が同じなら使える（2 回目の答え 3 = A）。
    other = SpreadTableRef(version_id="9" * 64, research_part_digest=case.ref.research_part_digest)
    assert isinstance(case.confirm(other), SpreadSuccessor)
    # 版管理の外のファイル（値の表・系列）が無い作業フォルダでも、記録だけで確かめられる。
    shutil.rmtree(case.directory / "sealed")
    (case.directory / "table.csv").unlink()
    assert isinstance(case.confirm(), SpreadSuccessor)
    assert opened == []


def _no_pointer(case: _Case) -> None:
    (case.repo.root / SPREAD_SUCCESSOR_PATH).unlink()


def _uncommitted_pointer(case: _Case) -> None:
    path = case.repo.root / SPREAD_SUCCESSOR_PATH
    path.write_text(path.read_text(encoding="utf-8") + "# 手元だけの 1 行\n", encoding="utf-8")


def _uncommitted_record(case: _Case) -> None:
    path = case.directory / "manifest.json"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")


def _change_manifest(change: Callable[[dict[str, object]], None]) -> Callable[[_Case], None]:
    def apply(case: _Case) -> None:
        path = case.directory / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        change(manifest)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        case.commit()

    return apply


def _required_days(case: _Case) -> None:
    (case.repo.root / SEALED_REQUIRED_DAYS_PATH).write_text(
        "schema_version: 1\ndecision: D50\npurpose: FINAL_VALIDATION\n"
        'required_days: 16\ndelta: "1/4"\nz: "2"\np: "1/2"\n',
        encoding="utf-8",
    )
    case.commit()


@pytest.mark.parametrize(
    ("change", "kind", "expected"),
    [
        (_no_pointer, SpreadStopKind.RECORD, "指し示しのファイルが読めない"),
        (_uncommitted_pointer, SpreadStopKind.RECORD, "指し示しのファイルが main と違う"),
        (_uncommitted_record, SpreadStopKind.RECORD, "の記録が main と違う"),
        (
            _change_manifest(lambda manifest: manifest.update(approval=None)),
            SpreadStopKind.RECORD,
            "not approved yet",
        ),
        (
            _change_manifest(lambda manifest: manifest.update(research_part_digest="0" * 64)),
            SpreadStopKind.RECORD,
            "research-period digest",
        ),
        (
            _change_manifest(lambda manifest: manifest["identity"].update(rows=1)),  # type: ignore[attr-defined]
            SpreadStopKind.RECORD,
            "does not hash to its identifier",
        ),
        (_required_days, SpreadStopKind.RULES, "必要な日数が今の設定と違う"),
    ],
)
def test_a_defect_of_the_record_is_named(
    case: _Case,
    opened: list[str],
    change: Callable[[_Case], None],
    kind: SpreadStopKind,
    expected: str,
) -> None:
    change(case)
    stop = case.stop()
    assert stop.kind is kind and expected in stop.detail
    assert stop.next_step == "作り直しと切り替えの後に、「検査をやり直す」を選ぶ"
    assert opened == []


def test_the_base_version_is_not_a_successor(case: _Case) -> None:
    point_to(case.repo.root, case.repo.base)
    case.commit()
    stop = case.stop()
    assert stop.kind is SpreadStopKind.RECORD and "not a successor" in stop.detail


def test_a_version_of_an_older_tool_is_not_used(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        module, "SPREAD_SEALED_TOOL", ToolRef(name="oanda_spread_sealed_accept", version="2")
    )
    stop = case.stop()
    assert stop.kind is SpreadStopKind.RULES and "ツールの版が古い" in stop.detail


# --- 1 分足と main の記録の照らし ---------------------------------------------------------------


def test_weeks_after_the_ingestion_and_a_second_equal_snapshot_do_not_matter(case: _Case) -> None:
    """取り込みの後に週や同じ中身の snapshot が増えても、値は同じ（最後の週までで比べる）。"""
    write_sealed_snapshot(
        case.repo.root,
        "USDJPY",
        periods(WEEKS + 1),
        spread_of=_uneven,
        approved_at="2026-12-01T00:00:00Z",
    )
    case.commit()
    assert isinstance(case.confirm(), SpreadSuccessor)


def _snapshot_of(case: _Case, symbol: str) -> Path:
    root = case.repo.root / "data" / "snapshots"
    (found,) = [path for path in root.iterdir() if (path / f"{symbol}_1m_bid").is_dir()]
    return found


def test_a_difference_in_any_currency_pair_stops_every_candidate(case: _Case) -> None:
    """main の 1 分足が、取り込みが読んだ物と違う（1 通貨だけでも全部止まる）。"""
    shutil.rmtree(_snapshot_of(case, "AUDUSD"))
    write_sealed_snapshot(case.repo.root, "AUDUSD", periods(WEEKS), spread_of=lambda _s, _m: 1)
    case.commit()
    stop = case.stop()
    assert stop.kind is SpreadStopKind.SOURCE
    assert "AUDUSD" not in stop.text and "2024" not in stop.text


def test_a_missing_or_doubled_week_on_main_stops(case: _Case) -> None:
    write_sealed_snapshot(case.repo.root, "EURUSD", periods(1), spread_of=lambda _s, _m: 1)
    case.commit()
    assert case.stop().kind is SpreadStopKind.SOURCE  # 同じ週の中身が 2 通り
    root = case.repo.root / "data" / "snapshots"
    for path in list(root.iterdir()):
        if (path / "EURUSD_1m_bid").is_dir():
            shutil.rmtree(path)
    case.commit()
    assert case.stop().kind is SpreadStopKind.SOURCE  # 通貨が無い


# --- 日数の合否 ---------------------------------------------------------------------------------


def test_only_the_traded_pair_and_the_last_week_decide(case: _Case) -> None:
    found = case.confirm()
    assert isinstance(found, SpreadSuccessor)
    assert confirm_days(found.part, "USDJPY", _weeks(WEEKS)) is None
    short = confirm_days(found.part, "USDJPY", _weeks(2))
    assert short is not None and short.kind is SpreadStopKind.INSUFFICIENT
    # 出すのは理由・通貨ペア・区間の終わりの週だけ（1 回目の答え 2 = A）。
    assert short.text == (
        "理由: 日数が足りない。通貨ペア: USDJPY。区間の終わりの週: 2024-01-07 に始まる週"
    )
    assert short.next_step is None


def test_a_missing_verdict_is_split_by_its_cause(case: _Case) -> None:
    found = case.confirm()
    assert isinstance(found, SpreadSuccessor)
    late = confirm_days(found.part, "USDJPY", _weeks(WEEKS + 1))
    assert late is not None and late.kind is SpreadStopKind.NOT_REACHED
    assert late.next_step is not None and "取り込みの go" in late.next_step
    # 始まりが違う区間は、終わりの週の行があっても使わない。
    other = confirm_days(found.part, "USDJPY", _weeks(WEEKS, first=1))
    assert other is not None and other.kind is SpreadStopKind.OTHER_START
    assert other.next_step is not None and "D50 第0.3節" in other.next_step


@pytest.mark.parametrize("kind", list(SpreadStopKind))
def test_the_screen_offers_two_choices_and_says_the_later_ones_wait(kind: SpreadStopKind) -> None:
    refusal = spread_refusal(SpreadStop(kind, "人工"))
    assert refusal.reason is (
        FinalReason.SPREAD_DAYS_INSUFFICIENT
        if kind is SpreadStopKind.INSUFFICIENT
        else FinalReason.SPREAD_SEALED_PART_MISSING
    )
    numbered = [line for line in refusal.screen if line[:2] in ("1.", "2.", "3.")]
    assert len(numbered) == 2
    assert "後の候補も待つ" in numbered[0] and "取り下げる" in numbered[1]


# --- 系列のファイルの照らし（封印を開く前）と、許可の下の読み -------------------------------------
# ---


def test_only_the_files_the_run_will_read_are_checked(case: _Case, opened: list[str]) -> None:
    found = case.confirm()
    assert isinstance(found, SpreadSuccessor)
    weeks = _weeks(3)
    # 使わない週と、使わない通貨のファイルが壊れていても止まらない。
    for name in (_weeks(4)[3], _weeks(1, "EURUSD")[0]):
        (case.directory / "sealed" / name[0] / name[1] / f"{name[2]}.csv").write_bytes(b"broken")
    assert series_files_problem(case.directory, found.part, weeks) is None
    assert set(opened) == {f"sealed/{a}/{b}/{c}.csv" for a, b, c in weeks}
    target = case.directory / "sealed" / weeks[1][0] / weeks[1][1] / f"{weeks[1][2]}.csv"
    body = target.read_bytes()
    problems = []
    target.write_bytes(body + b" ")
    problems.append(series_files_problem(case.directory, found.part, weeks))
    target.unlink()
    problems.append(series_files_problem(case.directory, found.part, weeks))
    (case.directory / "copy.csv").write_bytes(body)
    target.symlink_to(case.directory / "copy.csv")
    problems.append(series_files_problem(case.directory, found.part, weeks))
    problems.append(series_files_problem(case.directory, found.part, _weeks(WEEKS + 1)))
    for problem in problems:
        assert problem is not None
        # どの通貨と週のファイルかも、値も書かない。
        assert "USDJPY" not in problem and "2024" not in problem


def _load(case: _Case, grant: FinalReadGrant | None, symbol: str = "USDJPY") -> object:
    return load_final_spread_table(case.repo.tables, case.ref, grant, symbol=symbol, point=POINT)


def _into_image(case: _Case, image: Path) -> Path:
    """封印の部分のフォルダを、人工のイメージの場所へ移し、リンクに置き換える（移した先を返す）。"""
    folder = case.directory / "sealed"
    target = image / "data" / "spread_tables" / case.ref.version_id / "sealed"
    target.parent.mkdir(parents=True)
    shutil.move(folder, target)
    folder.symlink_to(target, target_is_directory=True)
    return target


def _problem(case: _Case, image_mount: Path | None) -> str | None:
    found = case.confirm()
    assert isinstance(found, SpreadSuccessor)
    return series_files_problem(case.directory, found.part, _weeks(3), image_mount=image_mount)


def test_a_linked_sealed_part_is_read_only_inside_the_disk_image(
    case: _Case, tmp_path: Path
) -> None:
    """D71-8 = A: フォルダのリンクは、解いた先がイメージの開く場所の下のときだけ通す。"""
    plain = _problem(case, None)
    assert plain is None and _problem(case, tmp_path / "image") is None  # 実体のフォルダ
    image = tmp_path / "image"
    _into_image(case, image)
    grant = _grant(_read("USDJPY", periods(1)[0].start))

    def load(mount: Path | None) -> object:
        return load_final_spread_table(
            case.repo.tables, case.ref, grant, symbol="USDJPY", point=POINT, image_mount=mount
        )

    assert _problem(case, image) is None
    assert isinstance(load(image), SpreadTable)
    # 場所が決まっていなければ、どこを指すリンクも断る。
    assert _problem(case, None) == "the folder of the sealed part is a symbolic link"
    refused = load(None)
    assert isinstance(refused, SpreadTableUnavailable) and "symbolic link" in refused.cause
    # ほかの場所（名前の頭が同じだけの場所を含む）を指すリンクは断る。
    for other in (tmp_path / "other", tmp_path / "imag", image / "data" / "swap_tables"):
        assert "outside the encrypted disk image" in str(_problem(case, other))
    # 開く場所そのものがリンクなら断る。
    alias = tmp_path / "alias"
    alias.symlink_to(image, target_is_directory=True)
    assert "outside the encrypted disk image" in str(_problem(case, alias))


def test_a_closed_image_a_changed_file_and_inner_links_are_refused(
    case: _Case, tmp_path: Path
) -> None:
    image = tmp_path / "image"
    target = _into_image(case, image)
    week = _weeks(3)[1]
    file = target / week[0] / week[1] / f"{week[2]}.csv"
    body = file.read_bytes()
    # ファイルごとの SHA-256 の照合は変わらない。
    file.write_bytes(body + b" ")
    assert "does not match the record" in str(_problem(case, image))
    # ファイルごとのリンクは、イメージの中を指していても断る。
    file.unlink()
    (image / "copy.csv").write_bytes(body)
    file.symlink_to(image / "copy.csv")
    assert "does not match the record" in str(_problem(case, image))
    file.unlink()
    file.write_bytes(body)
    assert _problem(case, image) is None
    # 中のフォルダのリンクも断る。
    inner = target / week[0]
    shutil.move(inner, image / "moved")
    inner.symlink_to(image / "moved", target_is_directory=True)
    assert "a folder inside the sealed part is a symbolic link" in str(_problem(case, image))
    # イメージが閉じている（リンクの先が無い）。
    shutil.rmtree(image)
    closed = str(_problem(case, image))
    assert "not open" in closed and "USDJPY" not in closed and "2024" not in closed


def test_a_folder_inside_a_plain_sealed_part_is_not_a_link(case: _Case, tmp_path: Path) -> None:
    inner = case.directory / "sealed" / "USDJPY"
    shutil.move(inner, tmp_path / "moved")
    inner.symlink_to(tmp_path / "moved", target_is_directory=True)
    assert "a folder inside the sealed part is a symbolic link" in str(_problem(case, None))


def test_a_read_without_the_grant_opens_nothing(case: _Case, opened: list[str]) -> None:
    with pytest.raises(HoldoutAccessViolation):
        _load(case, None)
    assert opened == []


def test_the_granted_weeks_give_the_values_of_the_research_tool(
    case: _Case, opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """許可の週だけの平均が、研究期間の表のツールと同じ数え方・同じ桁になる（B3）。"""
    weeks = periods(WEEKS)
    granted = weeks[:5]
    grant = _grant(
        *(_read("USDJPY", item.start, frame) for item in granted for frame in ("15m", "1h")),
        _read("EURUSD", weeks[0].start),
    )
    table = _load(case, grant)
    assert isinstance(table, SpreadTable), table
    assert set(opened) == {f"sealed/{a}/{b}/{c}.csv" for a, b, c in _weeks(5)}
    bars = [bar for item in granted for bar in bars_of("USDJPY", item, _uneven)]
    frame = pl.DataFrame(
        {
            "minute": [int(bar.bar_start.value.timestamp()) for bar in bars],
            "spread": [bar.minute.spread for bar in bars if bar.minute is not None],
        }
    )
    from odyssey_fx.app.config.calendars import load_calendar
    from odyssey_fx.app.spread_sealed import SPREAD_SEALED_CALENDAR_PATH

    calendar = load_calendar(case.repo.root / SPREAD_SEALED_CALENDAR_PATH)
    start, end = (int(moment.value.timestamp()) for moment in (granted[0].start, granted[-1].end))
    monkeypatch.setattr(research_tool, "RESEARCH_START", start)
    monkeypatch.setattr(research_tool, "RESEARCH_END", end)
    material = research_tool.collect(
        "USDJPY",
        frame,
        POINT,
        None,
        {},
        sessions=research_tool.open_sessions(calendar, start, end),
    )
    expected: dict[tuple[str, int], list[Fraction]] = {}
    for slot, day in material.days.items():
        if day.observed:
            _, kind, number = research_tool.cell_key("all", "5", slot)
            expected.setdefault((kind, number), []).append(Fraction(day.sum_col, day.n_col))
    quantum = POINT.scaleb(-research_tool.VALUE_EXTRA_DIGITS)
    rounded = research_tool.__dict__["_frac_to_decimal"]
    scale = Fraction(OWN_RATIO) * Fraction(POINT)
    assert table.sealed is not None
    assert dict(table.sealed.values) == {
        cell: rounded(sum(values, Fraction(0)) / len(values) * scale, quantum)
        for cell, values in expected.items()
    }
    assert spread_sealed_series.TABLE_EXTRA_DIGITS == research_tool.VALUE_EXTRA_DIGITS


def test_the_values_do_not_depend_on_the_decimal_context_of_the_caller() -> None:
    """呼び出し元の Decimal の精度を下げても、丸め方を変えても、同じ値になる（人工の値）。"""
    rows = {TradingSlot(date(2030, 1, 7), 3): Fraction(3123456, 100000000)}

    def values() -> dict[tuple[str, int], Decimal]:
        return spread_sealed_series.cell_values([rows], kind_set="5", point=POINT)

    expected = {("mon", 3): Decimal("0.0312346")}
    assert values() == expected
    for context in (Context(prec=3), Context(prec=1, rounding=ROUND_UP)):
        with localcontext(context):
            assert values() == expected


def test_each_period_uses_its_own_part_of_the_table(case: _Case) -> None:
    weeks = periods(5)
    table = _load(case, _grant(*(_read("USDJPY", item.start) for item in weeks)))
    assert isinstance(table, SpreadTable) and table.sealed is not None
    moment = UtcTime.parse("2024-01-24T12:00:00Z")
    sealed = table.cell_at("USDJPY", moment)
    research = table.cell_at("USDJPY", UtcTime.parse("2023-12-20T12:00:00Z"))
    assert sealed is not None and research is not None
    assert research.value == Decimal("0.02") != sealed.value  # 0.02 は人工の研究期間の値
    assert (sealed.tick_days, sealed.column_days, sealed.both_days) == (0, 0, 0)
    # 境目: 研究期間の最後の分と、封印の期間の最初の分。
    border = weeks[0].start
    assert not table.in_sealed_part("USDJPY", UtcTime(border.value - timedelta(minutes=1)))
    assert table.in_sealed_part("USDJPY", border)
    # 許可の週の後・別の通貨は引けない（値を埋めない）。
    assert table.cell_at("USDJPY", UtcTime(weeks[-1].end.value + timedelta(hours=1))) is None
    assert table.cell_at("EURUSD", moment) is None
    # 材料の件数は研究期間の部分だけ（人工の表は 1 マス 1 日）。値は表示の文字列に出ない。
    assert table.material_days("USDJPY") == (0, 5 * 96, 0)
    assert str(sealed.value) not in repr(table)


def test_weeks_with_a_gap_and_broken_files_cannot_be_read(case: _Case) -> None:
    weeks = periods(4)
    gap = _load(case, _grant(_read("USDJPY", weeks[0].start), _read("USDJPY", weeks[2].start)))
    assert isinstance(gap, SpreadTableUnavailable) and "not consecutive" in gap.cause
    none = _load(case, _grant(_read("EURUSD", weeks[0].start)))
    assert isinstance(none, SpreadTableUnavailable)
    key = _weeks(1)[0]
    (case.directory / "sealed" / key[0] / key[1] / f"{key[2]}.csv").write_bytes(b"x")
    broken = _load(case, _grant(_read("USDJPY", weeks[0].start)))
    assert isinstance(broken, SpreadTableUnavailable) and "does not match" in broken.cause
    assert "2024" not in broken.cause and "USDJPY" not in broken.cause


@pytest.mark.parametrize(
    "body",
    [
        "start_date,slot\n",
        "start_date,slot,value\n2030-01-07,3,7/2",
        "start_date,slot,value\n2030-01-07,96,7/2\n",
        "start_date,slot,value\n2030-13-07,3,7/2\n",
        "start_date,slot,value\n2030-01-07,3,-7/2\n",
        "start_date,slot,value\n2030-01-07,3,7/0\n",
        "start_date,slot,value\n2030-01-07,3,7/2\n2030-01-07,3,7/2\n",
    ],
)
def test_a_malformed_series_names_no_row(body: str) -> None:
    with pytest.raises(SealedSpreadStop) as caught:
        spread_sealed_series.series_rows(body.encode())
    assert str(caught.value) == "a series file of the sealed part is malformed"
