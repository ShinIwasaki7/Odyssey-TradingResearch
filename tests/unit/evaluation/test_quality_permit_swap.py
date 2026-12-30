"""スワップの CSV の封印の部分の受入れの許可の定義と関所の照合（D29 §3.9.4・仮置き 156【決定】、
W1）。

ADR-0036 第4項の 2026-12-02 の注記: 定義はデータ源 `oanda_tokyo_swap_csv` として MT5 の 1 分足と分
け、区分は 2 つの封印の区分だけ、種類は受入れだけ、期間は 2024-01-01T00:00Z から、対象は原ファイル
（`data/raw/oanda_swap/<取得日>/<ファイル>`。通貨ごとの階層は無い）、出力は件数・ハッシュ・合否・時刻
だけ。MT5 の 1 分足の定義の規則は変えない（既存のテストのまま）。人工の値だけを使う。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.quality_checks import load_quality_check_definition
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.application.holdout_gate import HoldoutGate
from odyssey_fx.evaluation.domain.errors import EvaluationError
from odyssey_fx.evaluation.domain.quality_permit import (
    SWAP_SEALED_DATASOURCE,
    SWAP_SEALED_RAW_ROOT,
    QualityCheckDefinition,
    QualityCheckRequest,
    QualityPermitRefusal,
    QualityTargetKind,
)
from odyssey_fx.marketdata.adapters.quality_access_log_store import QualityAccessLogFile
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES, AccessClass
from odyssey_fx.marketdata.domain.quality_access import (
    SEALED_INTAKE_OUTPUT_KINDS,
    SWAP_SEALED_OUTPUT_KINDS,
    AccessPeriod,
    QualityCheckKind,
    QualityOutputKind,
    RawFileTarget,
    ToolRef,
)

T = UtcTime.parse
DIGEST = "c" * 64
SYMBOLS = frozenset(
    Symbol(code)
    for code in ("USDJPY", "USDCHF", "AUDJPY", "EURUSD", "EURJPY", "GBPJPY", "GBPUSD", "AUDUSD")
)
TOOL = ToolRef(name="oanda_swap_sealed_accept", version="1")
SWAP_RAW = RawFileTarget(
    location="data/raw/oanda_swap/2026-12-01/Tokyo-mt4-and-mt5swaps.csv",
    sha256="d" * 64,
    symbol=None,
)
DEFINITION = QualityCheckDefinition(
    tool=TOOL,
    config_digest=DIGEST,
    datasource=SWAP_SEALED_DATASOURCE,
    check_kind=QualityCheckKind.ACCEPTANCE,
    classes=OANDA_SEALED_CLASSES,
    period=AccessPeriod(start=T("2024-01-01T00:00:00Z"), end=None),
    target_kind=QualityTargetKind.RAW_FILE,
    symbols=SYMBOLS,
    timeframes=frozenset(),
    output_kinds=SWAP_SEALED_OUTPUT_KINDS,
    source="configs/quality_checks/oanda_swap_sealed_accept.yaml",
)
REQUEST = QualityCheckRequest(
    tool=TOOL,
    config_digest=DIGEST,
    check_kind=QualityCheckKind.ACCEPTANCE,
    classes=OANDA_SEALED_CLASSES,
    period=AccessPeriod(start=T("2024-01-01T00:00:00Z"), end=None),
    targets=(SWAP_RAW,),
    output_kinds=SWAP_SEALED_OUTPUT_KINDS,
)


def _gate(tmp_path: Path, *definitions: QualityCheckDefinition) -> HoldoutGate:
    return HoldoutGate(definitions or (DEFINITION,), QualityAccessLogFile(tmp_path))


# --- 定義の規則 ------------------------------------------------------------------------------


def test_the_swap_definition_reads_the_swap_raw_root() -> None:
    assert DEFINITION.is_swap
    assert DEFINITION.raw_root == SWAP_SEALED_RAW_ROOT == ("data", "raw", "oanda_swap")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"classes": frozenset({AccessClass.RESEARCH_HISTORY})}, "two sealed classes"),
        (
            {"classes": frozenset({AccessClass.RESEARCH_HISTORY, AccessClass.FORWARD_HOLDOUT})},
            "research-history class alone",
        ),
        ({"check_kind": QualityCheckKind.GAP_LIST}, "acceptance"),
        ({"period": AccessPeriod(start=T("2023-12-01T00:00:00Z"), end=None)}, "2024-01-01"),
        ({"target_kind": QualityTargetKind.PARTITION}, "raw files"),
        ({"timeframes": frozenset({"1m"})}, "no timeframes"),
        (
            {"output_kinds": frozenset({*SWAP_SEALED_OUTPUT_KINDS, QualityOutputKind.INTERVALS})},
            "INTERVALS",
        ),
        ({"output_kinds": SEALED_INTAKE_OUTPUT_KINDS}, "INTERVALS"),
        ({"datasource": "oanda_tokyo_swap_csvx"}, "oanda_tokyo_swap_csv"),
    ],
)
def test_a_swap_definition_outside_its_scope_is_refused(
    change: dict[str, object], message: str
) -> None:
    with pytest.raises(EvaluationError, match=message):
        replace(DEFINITION, **change)  # type: ignore[arg-type]


def test_an_mt5_definition_still_needs_a_timeframe() -> None:
    with pytest.raises(EvaluationError, match="non-empty"):
        replace(DEFINITION, datasource="oanda_mt5_m1", output_kinds=SEALED_INTAKE_OUTPUT_KINDS)


def test_the_loader_reads_a_swap_definition_without_timeframes(tmp_path: Path) -> None:
    path = tmp_path / "oanda_swap_sealed_accept.yaml"
    path.write_text(
        "schema_version: 1\n"
        'tool: {name: oanda_swap_sealed_accept, version: "1"}\n'
        f"config_digest: {DIGEST}\n"
        "datasource: oanda_tokyo_swap_csv\n"
        "check_kind: ACCEPTANCE\n"
        "classes: [HOLDOUT_SINCE_2024, FORWARD_HOLDOUT]\n"
        'period: {start: "2024-01-01T00:00:00Z", end: null}\n'
        "targets: {kind: RAW_FILE, symbols: [USDJPY], timeframes: []}\n"
        "output_kinds: [COUNTS, HASHES, PASS_FAIL, TIMES]\n",
        encoding="utf-8",
    )
    definition = load_quality_check_definition(path)
    assert definition.is_swap and definition.timeframes == frozenset()
    path.write_text(
        path.read_text(encoding="utf-8").replace("timeframes: []", "timeframes: [1m]"),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="no timeframes"):
        load_quality_check_definition(path)


# --- 関所の照合（W1）---------------------------------------------------------------------------


def test_the_swap_raw_file_request_is_accepted(tmp_path: Path) -> None:
    assert _gate(tmp_path).check_quality_request(REQUEST) is None


@pytest.mark.parametrize(
    "location",
    [
        "data/raw/oanda_swap/2026-12-01/USDJPY/Tokyo-mt4-and-mt5swaps.csv",
        "data/raw/oanda_swapx/2026-12-01/Tokyo-mt4-and-mt5swaps.csv",
        "data/raw/oanda_mt5_sealed/2026-12-01/Tokyo-mt4-and-mt5swaps.csv",
        "data/raw/oanda_swap/Tokyo-mt4-and-mt5swaps.csv",
        "data/raw/oanda_swap/2026-12-01/../x.csv",
        "/data/raw/oanda_swap/2026-12-01/Tokyo-mt4-and-mt5swaps.csv",
    ],
)
def test_a_raw_file_outside_the_swap_place_is_refused(tmp_path: Path, location: str) -> None:
    request = replace(REQUEST, targets=(replace(SWAP_RAW, location=location),))
    refusal = _gate(tmp_path).check_quality_request(request)
    assert refusal is not None and refusal.kind is QualityPermitRefusal.OUTSIDE_DEFINITION


def test_a_swap_target_naming_a_symbol_is_refused(tmp_path: Path) -> None:
    request = replace(REQUEST, targets=(replace(SWAP_RAW, symbol=Symbol("USDJPY")),))
    refusal = _gate(tmp_path).check_quality_request(request)
    assert refusal is not None and refusal.kind is QualityPermitRefusal.OUTSIDE_DEFINITION


def test_a_request_for_the_research_class_is_refused(tmp_path: Path) -> None:
    request = replace(REQUEST, classes=frozenset({AccessClass.RESEARCH_HISTORY}))
    refusal = _gate(tmp_path).check_quality_request(request)
    assert refusal is not None and refusal.kind is QualityPermitRefusal.OUTSIDE_DEFINITION


def test_a_request_with_intervals_is_refused(tmp_path: Path) -> None:
    request = replace(
        REQUEST, output_kinds=frozenset({*SWAP_SEALED_OUTPUT_KINDS, QualityOutputKind.INTERVALS})
    )
    refusal = _gate(tmp_path).check_quality_request(request)
    assert refusal is not None and refusal.kind is QualityPermitRefusal.DEFINITION_MISMATCH


def test_the_mt5_definition_does_not_cover_the_swap_csv(tmp_path: Path) -> None:
    mt5 = QualityCheckDefinition(
        tool=TOOL,
        config_digest=DIGEST,
        datasource="oanda_mt5_m1",
        check_kind=QualityCheckKind.ACCEPTANCE,
        classes=OANDA_SEALED_CLASSES,
        period=AccessPeriod(start=T("2024-01-01T00:00:00Z"), end=None),
        target_kind=QualityTargetKind.RAW_FILE,
        symbols=SYMBOLS,
        timeframes=frozenset({"1m"}),
        output_kinds=SEALED_INTAKE_OUTPUT_KINDS,
        source="mt5.yaml",
    )
    refusal = _gate(tmp_path, mt5).check_quality_request(REQUEST)
    assert refusal is not None and refusal.kind is QualityPermitRefusal.OUTSIDE_DEFINITION
