"""換算が原因で失敗した期間のある版を、分析・報告の前に止めて問う（D25 §4.6・§4.7 の
`CONVERSION_STALE`）。人工の世界で確かめる。AWS を呼ばない。

- 読むのは、期間ごとの状態と、失敗した run の記録票の理由の種類だけ。問いに出すのは、理由の種類と
  期間の数だけ（run の識別子・日付・値は出さない）。
- 調べるのは版ごとに 1 回だけ。答え「別の変更を選ぶ」の後は止めない。前から進んでいるカードは
  調べない。
"""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest

from odyssey_fx.backtest.portfolio.conversion import ConversionFailure
from odyssey_fx.backtest.trace.result import RunStatus
from odyssey_fx.evaluation.adapters.fs_store import CONVERSION_REASON_PREFIX, OTHER_REASON_KIND
from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.fixtures.research_runner import Rig, make_rig
from tests.unit.tools import test_research_runner_cloud_flow as cloud_flow
from tests.unit.tools.test_research_runner_flow import (
    CARD_ID,
    EXPERIMENT,
    FIRST,
    QUEUE,
    REPORT,
    SECOND,
    _analysis,
    _launch,
    _phase,
    _run_version,
    _until,
)
from tests.unit.tools.test_research_runner_stages import _inject
from tools.ops.research_runner import adapters, runner, texts
from tools.ops.research_runner.ports import FailedPeriod, RunIdsUnreadable

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

STALE = "CONVERSION_STALENESS_EXCEEDED"
RUNS = tuple(character * 64 for character in "abcd")


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    made = make_rig(tmp_path)
    made.world.put_on_main({QUEUE: card_bytes(card_data())})
    return made


def _fail(rig: Rig, *kinds: str | None, same_period: bool = False) -> None:
    """期間ごとに、理由の種類 `kinds` で失敗した run と記録票を置く（`None` は種類なし）。"""
    found = []
    for index, kind in enumerate(kinds):
        run = rig.world.repo / "runs" / RUNS[index]
        run.mkdir(parents=True, exist_ok=True)
        item = {"status": "FAILED_DATA_ERROR", "reason": "DATA_ERROR"}
        item |= {} if kind is None else {"reason_kind": kind}
        (run / "manifest.json").write_text(json.dumps(item), encoding="utf-8")
        period = 0 if same_period else index
        found.append(FailedPeriod(f"standard/fold{period}/TRAIN", RUNS[index]))
    rig.evaluation.periods = tuple(found)


def _reasons(rig: Rig) -> list[str]:
    return [item["reason"] for item in rig.card(CARD_ID)["reasons"]]


def _analysts(rig: Rig) -> list[str]:
    return [item.role for item in rig.workers.launched if item.role.startswith("analyst")]


def _stopped(rig: Rig, version: int = 1) -> str:
    """版 `version` を実行し終え、分析の前に止まった問いの本文を返す。"""
    _run_version(rig, version)
    _until(rig, "C13")
    assert _reasons(rig) == ["CONVERSION_STALE"]
    return rig.world.issue_for("CONVERSION_STALE").body


def test_one_failed_period_stops_the_card_before_the_analysis(rig: Rig) -> None:
    _fail(rig, STALE, OTHER_REASON_KIND)
    _launch(rig)
    body = _stopped(rig)
    assert _analysts(rig) == []
    assert (
        "【何を決めるか】円への換算の上限を超えて失敗したバックテストの期間が 1 ある"
        "（レートの観測が古い 1）。この版の結果を" in body
    )
    assert "レートが無くて" not in body and "確かめられない" not in body
    assert not any(run in body for run in RUNS) and "fold" not in body
    assert "1. このカードを終える（推奨）" in body
    assert "2. 範囲を変えずに別の変更を選ぶ" in body


def test_the_trials_of_one_period_are_counted_once(rig: Rig) -> None:
    _fail(rig, STALE, STALE, "CONVERSION_SKEW_EXCEEDED", same_period=True)
    _launch(rig)
    body = _stopped(rig)
    assert "期間が 1 ある（レートの観測が古い 1、2 つのレートの観測の時刻がずれている 1）" in body


def test_another_change_goes_on_without_stopping_again_for_the_same_version(rig: Rig) -> None:
    """答え 2（T40）: 分析役を起動し、同じ版では止め直さない。次の版はまた調べる。"""
    _fail(rig, STALE)
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _stopped(rig)
    rig.world.answer(rig.world.issue_for("CONVERSION_STALE").number, "2")
    _until(rig, "C2")
    assert rig.card(CARD_ID)["version"] == 2 and _analysts(rig) == ["analyst_change"]
    assert dict(rig.workers.launched[-1].extra) == {"note": "CONVERSION_STALE"}
    rig.procs.finish("reproduce", 0)  # 元の実験の再現が終わり、枠が空く
    _stopped(rig, 2)
    assert _analysts(rig) == ["analyst_change"]


def test_the_first_answer_ends_the_card(rig: Rig) -> None:
    _fail(rig, STALE)
    _launch(rig)
    _stopped(rig)
    rig.world.answer(rig.world.issue_for("CONVERSION_STALE").number, "1")
    _until(rig, "C14")
    assert rig.card(CARD_ID)["outcome"] == "CONVERSION_STALE" and _analysts(rig) == []


def test_version_three_stops_before_the_report_with_one_answer(rig: Rig) -> None:
    """版 3 は分析を挟まずに報告へ進む。報告の前に止め、「別の変更を選ぶ」は出さない。"""
    for change in (FIRST, SECOND):
        rig.workers.add("analyst_change", _analysis(change))
    rig.workers.add("analyst_report", REPORT)
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C2")
    rig.procs.finish("reproduce", 0)  # 元の実験の再現が終わり、枠が空く
    _run_version(rig, 2)
    _until(rig, "C2")
    _fail(rig, STALE)
    body = _stopped(rig, 3)
    assert "analyst_report" not in _analysts(rig)
    assert "別の変更を選ぶ" not in body


@pytest.mark.parametrize("kinds", [(), (OTHER_REASON_KIND,)], ids=["no_failure", "other_cause"])
def test_a_version_without_a_conversion_failure_goes_on(rig: Rig, kinds: tuple[str, ...]) -> None:
    _fail(rig, *kinds)
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C2")
    assert rig.card(CARD_ID)["version"] == 2 and rig.evaluation.period_reads == 1
    assert runner._CONVERSION_CHECK not in rig.card(CARD_ID)["checks"]


def test_a_record_without_the_kind_is_counted(rig: Rig) -> None:
    """理由の種類を書く前のプログラムで実行した run は、換算が原因かもしれない物として止める。"""
    _fail(rig, None)
    _launch(rig)
    body = _stopped(rig)
    assert (
        "【何を決めるか】データの誤りで失敗したバックテストの期間が 1 あり、原因の記録が無いので、"
        "円への換算が原因かを確かめられない。" in body
    )
    assert "上限を超えて" not in body and "レートが無くて" not in body


def test_a_missing_rate_is_not_called_a_limit(rig: Rig) -> None:
    _fail(rig, "CONVERSION_NO_ROUTE", "CONVERSION_NO_OBSERVATION")
    _launch(rig)
    body = _stopped(rig)
    assert (
        "円への換算のレートが無くて失敗したバックテストの期間が 2 ある"
        "（換算の経路が無い 1、レートの観測が無い 1）。" in body
    )
    assert "上限" not in body


def test_a_deleted_question_is_asked_again_with_the_same_words(rig: Rig) -> None:
    _fail(rig, STALE, "CONVERSION_NO_ROUTE", None)
    _launch(rig)
    first = _stopped(rig)
    issue = rig.world.issue_for("CONVERSION_STALE")
    rig.world.gone_issues.add(issue.number)
    rig.step()
    again = rig.card(CARD_ID)["reasons"][0]["issue"]
    assert again != issue.number
    asked = [line for line in first.splitlines() if line.startswith("【何を決めるか】")]
    assert asked[0] in rig.world.issues[again].body
    assert all(word in asked[0] for word in ("上限を超えて", "レートが無くて", "確かめられない"))


def test_every_conversion_failure_has_its_own_words() -> None:
    known = {*texts._CONVERSION_LIMITS, *texts._CONVERSION_NO_RATE}
    assert known == {f"{CONVERSION_REASON_PREFIX}{item.value}" for item in ConversionFailure}


@pytest.mark.parametrize("broken", ["table", "no_manifest", "bad_manifest", "bad_kind", "bad_id"])
def test_an_unreadable_record_is_a_tool_failure(rig: Rig, broken: str) -> None:
    """読めないときは進めない: 1 回やり直し、だめならツールの失敗で止めて問う。"""
    _fail(rig, STALE)
    manifest = rig.world.repo / "runs" / RUNS[0] / "manifest.json"
    if broken == "table":
        rig.evaluation.periods = None
    elif broken == "no_manifest":
        manifest.unlink()
    elif broken == "bad_manifest":
        manifest.write_text("{", encoding="utf-8")
    elif broken == "bad_kind":
        manifest.write_text(json.dumps({"reason_kind": "1.2345"}), encoding="utf-8")
    else:
        rig.evaluation.periods = (FailedPeriod("standard/fold0/TRAIN", "../x"),)
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C13")
    assert _reasons(rig) == ["TOOL_FAILURE"] and _analysts(rig) == []
    assert "1.2345" not in rig.world.issue_for("TOOL_FAILURE").body
    # 直してやり直せば、もう一度調べて止める。
    _fail(rig, STALE)
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "1")
    for _ in range(3):
        rig.step()
    assert _reasons(rig) == ["CONVERSION_STALE"]


@pytest.mark.parametrize(
    ("phase", "version", "role"), [("C7", 2, "analyst_change"), ("C8", 3, "analyst_report")]
)
def test_a_card_already_past_the_record_is_not_checked(
    rig: Rig, phase: str, version: int, role: str
) -> None:
    """印の無いカード（この直しの前に分析・報告へ進んだ）は、止めずに進める。"""
    _fail(rig, STALE)
    _inject(rig, phase, place="taken", version=version)
    rig.workers.hold.add(role)
    for _ in range(3):
        rig.step()
    assert _phase(rig) == phase and _reasons(rig) == []
    assert rig.evaluation.period_reads == 0 and _analysts(rig) == [role]


def test_a_yen_pair_is_not_checked(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """決済通貨が口座の通貨（円）のペアは換算が要らないので、記録を読まない。"""
    monkeypatch.setattr(runner, "_ACCOUNT_CURRENCY", "USD")  # 人工のカードは GBPUSD
    _fail(rig, STALE)
    rig.workers.add("analyst_change", _analysis(FIRST))
    _launch(rig)
    _run_version(rig, 1)
    _until(rig, "C2")
    assert rig.evaluation.period_reads == 0


def test_an_aws_card_reads_the_manifest_from_the_research_store(tmp_path: Path) -> None:
    """AWS のカードは、失敗した run の記録票だけを研究の保存先から読む（一覧はしない）。"""
    world = cloud_flow._aws_world(tmp_path)
    cloud_flow._to_c4(world)
    world.rig.evaluation.periods = (FailedPeriod("standard/fold0/TRAIN", RUNS[0]),)
    world.put(f"runs/{RUNS[0]}/manifest.json", json.dumps({"reason_kind": STALE}).encode())
    world.put(f"runs/{RUNS[1]}/manifest.json", json.dumps({"reason_kind": STALE}).encode())
    world.finish()
    for _ in range(6):
        world.rig.step()
        if "CONVERSION_STALE" in world.reasons():
            break
    assert world.reasons() == ["CONVERSION_STALE"]
    keys = [
        (name, kwargs.get("Key") or kwargs.get("Prefix"))
        for name, kwargs in world.client.calls
        if str(kwargs.get("Key") or kwargs.get("Prefix")).startswith((f"runs/{RUNS[0]}", "runs/b"))
        and name != "put_object"
    ]
    assert keys == [("get_object", f"runs/{RUNS[0]}/manifest.json")]


# --- 期間ごとの状態の記録の読み（実物の口） ----------------------------------------------------


def _table(folder: Path, rows: list[tuple[int, str, str, str]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    names = ["fold_index", "phase", "run_id", "run_status"]
    pl.DataFrame(rows, schema=names, orient="row").write_parquet(folder / "trial_units.parquet")


def test_the_real_reader_lists_only_the_failed_periods(tmp_path: Path) -> None:
    version = tmp_path / EXPERIMENT / "v1"
    _table(
        version / "search" / "standard",
        [
            (0, "TRAIN", RUNS[0], "FAILED_DATA_ERROR"),
            (0, "VALIDATION", RUNS[1], "COMPLETED"),
            (1, "TRAIN", RUNS[2], "FAILED_CAPABILITY"),
        ],
    )
    path = version / "search" / "standard" / "path"
    path.mkdir()
    (path / "s0.start.json").write_text("{}", encoding="utf-8")
    (path / "s0.json").write_text(
        json.dumps({"run_id": RUNS[3], "run_status": "FAILED_DATA_ERROR"}), encoding="utf-8"
    )
    found = adapters.LocalEvaluation(snapshots=tmp_path).failed_periods(version)
    assert found == (
        FailedPeriod("standard/fold0/TRAIN", RUNS[0]),
        FailedPeriod("standard/path/s0", RUNS[3]),
    )


@pytest.mark.parametrize("broken", ["absent", "table", "path"])
def test_the_real_reader_refuses_an_unreadable_record(tmp_path: Path, broken: str) -> None:
    folder = tmp_path / "v1" / "search" / "standard"
    if broken != "absent":
        _table(folder, [(0, "TRAIN", RUNS[0], "COMPLETED")])
    if broken == "table":
        (folder / "trial_units.parquet").write_bytes(b"broken")
    if broken == "path":
        (folder / "path").mkdir()
        (folder / "path" / "s0.json").write_text("{", encoding="utf-8")
    with pytest.raises(RunIdsUnreadable):
        adapters.LocalEvaluation(snapshots=tmp_path).failed_periods(tmp_path / "v1")


def test_the_copied_values_are_the_same_as_the_originals() -> None:
    assert runner._OTHER_REASON_KIND == OTHER_REASON_KIND
    assert adapters._FAILED_DATA_ERROR == RunStatus.FAILED_DATA_ERROR.value
