"""階層の検査の件数・ハッシュ値と、新旧の書式の読み方（D65 第4.6節・第5.5節の表の最後の行）。

古い書式の見本 `tests/fixtures/backtest/old_capability_report.json` は、書式を変える前のプログラム
（266a819e）で、下の `_run(children=5)` と同じ人工の run を実行した `manifest.json` から、能力検査の
報告だけを切り出した物。15 分足 2 本を 5 分足 5 本で覆い、最後の 5 分（09:25〜09:30）が足りない。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.backtest.application import run_backtest as run_backtest_module
from odyssey_fx.backtest.domain.policies import HierarchyCheckResult, ResolutionHierarchy
from odyssey_fx.backtest.execution.protection_hits import hierarchy_checks
from odyssey_fx.backtest.trace.hierarchy_summary import (
    HierarchyCheckCount,
    HierarchyLevelSummary,
    HierarchySummary,
    summarize_hierarchy_checks,
)
from odyssey_fx.backtest.trace.manifest import DataCapabilityReport, RunManifest
from odyssey_fx.backtest.trace.recorder import canonical_text
from odyssey_fx.backtest.trace.result import BacktestResult, RunStatus
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.reason import Reason, ReasonCode
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters import report as run_report
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    FileSystemResultWriter,
    run_directory,
)
from odyssey_fx.evaluation.application.ports import ManifestReadFailure, ResultReadFailure
from odyssey_fx.marketdata.domain.bar import Bar
from odyssey_fx.marketdata.domain.integrity import IntegrityReport
from odyssey_fx.marketdata.domain.series import SeriesId
from tests.fixtures.backtest import harness
from tests.fixtures.backtest.harness import (
    EXECUTION_POLICY,
    EXECUTION_SERIES,
    FakeIntrabarSeries,
    RunOutput,
    bars,
    run_backtest,
)
from tests.fixtures.backtest.paths import DECISION_TIME, execution_bars, signal_bars
from tests.fixtures.synthetic.market import USDJPY, series

FIVE_MINUTES: Final = series(USDJPY, "5m")
ONE_MINUTE: Final = series(USDJPY, "1m")
HALF_HOUR: Final = Interval(start=DECISION_TIME, end=DECISION_TIME + timedelta(minutes=30))
OLD_REPORT: Final = Path(__file__).parents[2] / "fixtures/backtest/old_capability_report.json"
#: 空の文字列の SHA-256。
EMPTY_DIGEST: Final = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _at(text: str) -> UtcTime:
    return UtcTime.parse(f"2026-01-06T{text}:00Z")


def _flat(target: SeriesId, minutes: int, count: int) -> Any:
    """09:00 から値の動かない足を `count` 本。"""
    price = ("150", "150", "150", "150")
    return bars(target, DECISION_TIME, timedelta(minutes=minutes), [price] * count)


def _run_with(
    monkeypatch: pytest.MonkeyPatch, intrabar: Mapping[SeriesId, Sequence[Bar]]
) -> RunOutput:
    """`intrabar` の系列の順を足の階層にした、15 分足 2 本ぶんの run（古いデータの経路）。"""
    children = tuple(intrabar)[1:]
    refs = (*harness.TIMEFRAME_REFS, *(child.timeframe for child in children))
    monkeypatch.setattr(harness, "TIMEFRAME_REFS", refs)
    hierarchy = ResolutionHierarchy(levels=tuple(intrabar))
    return run_backtest(
        signal_bars=signal_bars(),
        execution_bars=execution_bars(),
        run_interval=HALF_HOUR,
        execution_policy=replace(EXECUTION_POLICY, resolution_hierarchy=hierarchy),
        intrabar=intrabar,
    )


def _run(monkeypatch: pytest.MonkeyPatch, *, children: int) -> RunOutput:
    """15 分足 2 本を 5 分足 `children` 本で覆う run（6 本なら全部合格）。"""
    return _run_with(
        monkeypatch,
        {
            EXECUTION_SERIES: execution_bars(),
            FIVE_MINUTES: _flat(FIVE_MINUTES, 5, children),
        },
    )


def _write(root: Path, output: RunOutput) -> Path:
    FileSystemResultWriter(root=root).write(output.result, output.manifest)
    return run_directory(root, output.result.run_id)


def _payload(directory: Path) -> dict[str, Any]:
    """書かれた能力検査の報告（記録票と結果で同じ中身）。"""
    stored = [
        json.loads((directory / name).read_text(encoding="utf-8"))["capability_report"]
        for name in ("manifest.json", "result.json")
    ]
    assert stored[0] == stored[1]
    payload: dict[str, Any] = stored[0]
    return payload


def _replace_payload(directory: Path, payload: dict[str, Any]) -> None:
    for name in ("manifest.json", "result.json"):
        whole = json.loads((directory / name).read_text(encoding="utf-8"))
        whole["capability_report"] = payload
        (directory / name).write_text(json.dumps(whole, ensure_ascii=False), encoding="utf-8")


def _old_payload(payload: dict[str, Any], *, children: int) -> dict[str, Any]:
    """同じ run を書式を変える前のプログラムで書いた形（検査の全件を持ち、書式の番号が無い）。"""
    checks = hierarchy_checks(
        ResolutionHierarchy(levels=(EXECUTION_SERIES, FIVE_MINUTES)),
        tuple(bar for bar in execution_bars() if bar.bar_start in (_at("09:00"), _at("09:15"))),
        FakeIntrabarSeries({FIVE_MINUTES: _flat(FIVE_MINUTES, 5, children)}).bars_in,
    )
    added = ("schema_version", "hierarchy_summary", "hierarchy_failures", "sources")
    return {
        **{key: value for key, value in payload.items() if key not in added},
        "hierarchy_checks": [canonical_text(check) for check in checks],
    }


def _read(root: Path, output: RunOutput) -> tuple[RunManifest, BacktestResult]:
    repository = FileSystemResultRepository(root=root)
    manifest = repository.read_manifest(output.result.run_id)
    result = repository.read_result(output.result.run_id)
    assert isinstance(manifest, RunManifest), manifest
    assert isinstance(result, BacktestResult), result
    return manifest, result


def _counts(coverage: int, basis: int, boundary: int, available: int, *, of: int) -> Any:
    passed = {
        "coverage": coverage,
        "price_basis": basis,
        "bar_boundary": boundary,
        "available_at": available,
    }
    return tuple(HierarchyCheckCount(check=name, count=of, passed=n) for name, n in passed.items())


# --- 件数とハッシュ値 -----------------------------------------------------------------


def test_the_old_format_is_folded_into_counts_a_digest_and_the_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """古い書式の見本を読む。親の足 2 本 × 検査 4 種類の 8 件のうち、2 本目の覆いと境目が不合格。"""
    output = _run(monkeypatch, children=5)
    old = json.loads(OLD_REPORT.read_text(encoding="utf-8"))
    assert "schema_version" not in old and len(old["hierarchy_checks"]) == 8
    _replace_payload(_write(tmp_path, output), old)

    manifest, result = _read(tmp_path, output)

    report = manifest.capability_report
    assert report.hierarchy_summary == HierarchySummary(
        levels=(
            HierarchyLevelSummary(
                parent_series="USDJPY/15m/bid",
                child_series="USDJPY/5m/bid",
                checks=_counts(1, 2, 1, 2, of=2),
                parent_bars=2,
                first_parent_bar="2026-01-06T09:00:00Z",
                last_parent_bar="2026-01-06T09:15:00Z",
                child_bars=5,
            ),
        ),
        digest=ContentDigest.sha256(
            hashlib.sha256("\n".join(old["hierarchy_checks"]).encode("utf-8")).hexdigest()
        ),
    )
    coverage, boundary = report.hierarchy_failures
    assert (coverage.check, boundary.check) == ("coverage", "bar_boundary")
    assert coverage.coverage_gaps == (Interval(start=_at("09:25"), end=_at("09:30")),)
    assert boundary.expected_boundary == _at("09:30")
    assert boundary.observed_boundary == _at("09:25")
    # 同じ run を今のプログラムで実行した報告とも、結果のファイルから読んだ報告とも等しい。
    assert report == output.manifest.capability_report == result.capability_report


@pytest.mark.parametrize("children", [6, 5])
def test_the_old_and_the_new_format_read_as_the_same_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, children: int
) -> None:
    """同じ run を、新しい書式で書いて読んだ報告と、古い書式を読んだ報告が等しい
    （ハッシュ値も）。"""
    output = _run(monkeypatch, children=children)
    directory = _write(tmp_path, output)
    new = _payload(directory)
    from_new, _ = _read(tmp_path, output)

    old = _old_payload(new, children=children)
    if children == 5:  # 古い書式の作り方が、前のプログラムの書いた見本と同じ
        assert old == json.loads(OLD_REPORT.read_text(encoding="utf-8"))
    _replace_payload(directory, old)
    from_old, _ = _read(tmp_path, output)

    assert from_new.capability_report == output.manifest.capability_report
    assert from_old.capability_report == from_new.capability_report

    # 書式 2（原ファイルの記録 `sources` を足す前）も、`sources` が空の報告として読む。
    second = {key: value for key, value in new.items() if key != "sources"}
    _replace_payload(directory, second | {"schema_version": 2})
    from_second, _ = _read(tmp_path, output)
    assert from_second.capability_report == from_new.capability_report


def test_each_pair_of_levels_is_counted_but_the_digest_is_one() -> None:
    """15 分足 1 本 → 5 分足 3 本 → 1 分足 15 本（最後の 1 分が無い 14 本）。"""
    levels = (EXECUTION_SERIES, FIVE_MINUTES, ONE_MINUTE)
    series_bars = {FIVE_MINUTES: _flat(FIVE_MINUTES, 5, 3), ONE_MINUTE: _flat(ONE_MINUTE, 1, 14)}
    checks = hierarchy_checks(
        ResolutionHierarchy(levels=levels),
        _flat(EXECUTION_SERIES, 15, 1),
        FakeIntrabarSeries(series_bars).bars_in,
    )
    texts = [canonical_text(check) for check in checks]

    summary, failed = summarize_hierarchy_checks(iter(texts))

    first, second = summary.levels
    assert (first.parent_series, first.child_series) == ("USDJPY/15m/bid", "USDJPY/5m/bid")
    assert first.checks == _counts(1, 1, 1, 1, of=1)
    assert (first.parent_bars, first.child_bars) == (1, 3)
    assert first.first_parent_bar == first.last_parent_bar == "2026-01-06T09:00:00Z"
    assert (second.parent_series, second.child_series) == ("USDJPY/5m/bid", "USDJPY/1m/bid")
    assert second.checks == _counts(2, 3, 2, 3, of=3)
    assert (second.parent_bars, second.child_bars) == (3, 14)
    assert second.first_parent_bar == "2026-01-06T09:00:00Z"
    assert second.last_parent_bar == "2026-01-06T09:10:00Z"
    assert summary.digest.hex == hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()
    # 親 1 本の 4 件、5 分足 2 本の 8 件の後の、3 本目の覆い（12）と境目（14）。
    assert failed == (12, 14)
    assert summary.failed == 2


def test_the_checks_of_one_parent_are_counted_before_the_next_children_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """親の足 1 本ごとに、子の足を読み、検査の 4 件を数えてから、次の親へ進む（D67 第3.2節の 1）。

    検査する側か受け取る側が全件を抱えても、出力は同じで、崩れるのはこの順番だけである。
    """
    log: list[object] = []
    bars_in = FakeIntrabarSeries.bars_in

    def read(self: FakeIntrabarSeries, target: SeriesId, interval: Interval) -> tuple[Bar, ...]:
        log.append((target, interval))
        return bars_in(self, target, interval)

    def text_of(check: HierarchyCheckResult) -> str:
        log.append(check.check)
        return canonical_text(check)

    monkeypatch.setattr(FakeIntrabarSeries, "bars_in", read)
    monkeypatch.setattr(run_backtest_module, "canonical_text", text_of)

    _run(monkeypatch, children=5)  # 不合格の run は計算を始めないので、読むのは検査だけ

    kinds = ("coverage", "price_basis", "bar_boundary", "available_at")
    first, second = (parent.interval for parent in _flat(EXECUTION_SERIES, 15, 2))
    assert log == [
        (EXECUTION_SERIES, HALF_HOUR),
        (FIVE_MINUTES, first),
        *kinds,
        (FIVE_MINUTES, second),
        *kinds,
    ]


def test_a_run_without_checks_has_no_counts_and_the_digest_of_nothing(tmp_path: Path) -> None:
    """足の階層が 1 段なら検査は 0 件。書いて読んでも、古い書式を読んでも、同じ形になる。"""
    output = run_backtest(
        signal_bars=signal_bars(), execution_bars=execution_bars(), run_interval=HALF_HOUR
    )
    directory = _write(tmp_path, output)
    payload = _payload(directory)

    assert payload["hierarchy_summary"] == {"levels": [], "digest": EMPTY_DIGEST}
    assert payload["hierarchy_failures"] == []
    assert output.manifest.capability_report.hierarchy_summary == HierarchySummary()
    from_new, _ = _read(tmp_path, output)
    assert from_new.capability_report == output.manifest.capability_report
    _replace_payload(directory, _old_payload(payload, children=0) | {"hierarchy_checks": []})
    from_old, _ = _read(tmp_path, output)
    assert from_old.capability_report == output.manifest.capability_report


# --- 書く物 -----------------------------------------------------------------------


def test_a_run_whose_checks_all_pass_runs_and_keeps_only_the_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """古いデータの経路で全部合格なら、「足が無い」と止まらずに実行し、合格の記録は書かない。"""
    output = _run(monkeypatch, children=6)

    assert output.result.status is RunStatus.COMPLETED
    assert output.manifest.capability_report.diagnostics == ()
    payload = _payload(_write(tmp_path, output))
    assert payload["schema_version"] == 3
    assert "hierarchy_checks" not in payload
    assert payload["hierarchy_failures"] == []
    (level,) = payload["hierarchy_summary"]["levels"]
    assert [(item["count"], item["passed"]) for item in level["checks"]] == [(2, 2)] * 4
    assert (level["parent_bars"], level["child_bars"]) == (2, 6)


def test_a_run_stopped_by_the_checks_keeps_every_failure_and_the_same_report_lines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """検査で止まった run の不合格の記録は、今までと同じ文字列で 1 件ずつ全部残る。レポートの行は、
    書式を変える前のプログラム（266a819e）が古い記録票から出した行と同じ。"""
    output = _run(monkeypatch, children=5)
    assert output.result.status is RunStatus.FAILED_CAPABILITY
    directory = _write(tmp_path, output)

    old = json.loads(OLD_REPORT.read_text(encoding="utf-8"))
    failed = [text for text in old["hierarchy_checks"] if '"passed":false' in text]
    assert len(failed) == 2
    assert _payload(directory)["hierarchy_failures"] == failed
    manifest, _ = _read(tmp_path, output)
    assert run_report._capability_lines(manifest)[-3:] == [
        "- 下位足の階層の検査で合格でないもの: 2 件",
        "- 不合格の理由（能力検査の診断）:",
        "  - the resolution hierarchy does not fit the data",
    ]


def test_a_run_of_three_levels_is_stopped_by_a_gap_in_the_last_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """15 分足 2 本 → 5 分足 6 本 → 1 分足（最後の 1 分が無い 29 本）。"""
    output = _run_with(
        monkeypatch,
        {
            EXECUTION_SERIES: execution_bars(),
            FIVE_MINUTES: _flat(FIVE_MINUTES, 5, 6),
            ONE_MINUTE: _flat(ONE_MINUTE, 1, 29),
        },
    )

    assert output.result.status is RunStatus.FAILED_CAPABILITY
    report = output.manifest.capability_report
    assert report.diagnostics == ("the resolution hierarchy does not fit the data",)
    first, second = report.hierarchy_summary.levels
    assert (first.checks, second.checks) == (_counts(2, 2, 2, 2, of=2), _counts(5, 6, 5, 6, of=6))
    assert (first.child_bars, second.child_bars) == (6, 29)
    coverage, boundary = report.hierarchy_failures
    assert (coverage.check, boundary.check) == ("coverage", "bar_boundary")
    assert coverage.child_series == boundary.child_series == ONE_MINUTE
    assert coverage.coverage_gaps == (Interval(start=_at("09:29"), end=_at("09:30")),)


def test_a_run_without_parent_bars_is_stopped_because_nothing_was_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """親の足が 0 本なら検査は 0 件。不合格が無くても、古いデータの経路では「足が無い」で止まる。"""
    output = _run_with(monkeypatch, {EXECUTION_SERIES: (), FIVE_MINUTES: _flat(FIVE_MINUTES, 5, 6)})

    assert output.result.status is RunStatus.FAILED_CAPABILITY
    report = output.manifest.capability_report
    assert report.diagnostics == (
        "the execution series has no bars in the run interval to check the hierarchy",
    )
    assert report.hierarchy_summary == HierarchySummary()
    assert report.hierarchy_failures == ()


# --- 読めない記録 -----------------------------------------------------------------


def _assert_unreadable(root: Path, output: RunOutput) -> None:
    repository = FileSystemResultRepository(root=root)
    assert isinstance(repository.read_manifest(output.result.run_id), ManifestReadFailure)
    assert isinstance(repository.read_result(output.result.run_id), ResultReadFailure)


@pytest.mark.parametrize("version", [1, 4, 0, True, "2", 2.0, None])
def test_an_unknown_schema_version_is_not_read_as_the_old_format(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: object
) -> None:
    """番号が 2 か 3 でなければ、古い書式の全件が入っていても読めない記録とする。"""
    output = _run(monkeypatch, children=5)
    directory = _write(tmp_path, output)
    old = _old_payload(_payload(directory), children=5)
    _replace_payload(directory, _payload(directory) | old | {"schema_version": version})
    _assert_unreadable(tmp_path, output)


@pytest.mark.parametrize(
    "missing",
    ["schema_version", "hierarchy_summary", "hierarchy_failures", "levels", "digest", "sources"],
)
def test_a_new_record_without_a_required_field_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    """番号だけを失った新しい記録も、検査が 0 件だった古い記録とは読まない。"""
    output = _run(monkeypatch, children=5)
    directory = _write(tmp_path, output)
    payload = _payload(directory)
    del (payload if missing in payload else payload["hierarchy_summary"])[missing]
    _replace_payload(directory, payload)
    _assert_unreadable(tmp_path, output)


def test_a_record_that_lost_a_failure_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """不合格の件数と、残っている不合格の記録の数が合わない記録は読まない。"""
    output = _run(monkeypatch, children=5)
    directory = _write(tmp_path, output)
    payload = _payload(directory)
    payload["hierarchy_failures"].pop()
    _replace_payload(directory, payload)
    _assert_unreadable(tmp_path, output)


@pytest.mark.parametrize(
    "counts", [{"passed": True}, {"count": 2.0}, {"passed": "1"}], ids=["bool", "float", "text"]
)
def test_a_count_that_is_not_an_integer_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, counts: dict[str, object]
) -> None:
    """合格数が 1 の行の `true` のように、計算では合う値も読まない。"""
    output = _run(monkeypatch, children=5)
    directory = _write(tmp_path, output)
    payload = _payload(directory)
    coverage = payload["hierarchy_summary"]["levels"][0]["checks"][0]
    assert (coverage["count"], coverage["passed"]) == (2, 1)
    coverage.update(counts)
    _replace_payload(directory, payload)
    _assert_unreadable(tmp_path, output)


def test_a_passed_check_among_the_failures_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """不合格の記録の欄に、合格の記録が混ざった記録は読まない。"""
    output = _run(monkeypatch, children=5)
    directory = _write(tmp_path, output)
    payload = _payload(directory)
    first = payload["hierarchy_failures"][0]
    payload["hierarchy_failures"][0] = first.replace('"passed":false', '"passed":true')
    assert payload["hierarchy_failures"][0] != first
    _replace_payload(directory, payload)
    _assert_unreadable(tmp_path, output)


def test_passed_checks_do_not_explain_why_a_run_was_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """始めさせない報告の理由は、不合格の記録か診断の文だけが示す（合格の件数では足りない）。"""
    passed = _run(monkeypatch, children=6).manifest.capability_report.hierarchy_summary
    with pytest.raises(KernelValueError, match="individual findings"):
        DataCapabilityReport(
            compiled_match=True,
            integrity=IntegrityReport(),
            hierarchy_summary=passed,
            runnable=False,
            reason=Reason(ReasonCode.DATA_ERROR),
        )
