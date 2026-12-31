"""段の比較の表（D45 §21）を、人工の探索と段の実行の後に作り、レポートに出すまでを通す。

カードの最初の版と段は `test_stage_run_command.py` と同じ人工の場面。段の一覧と事前登録の記録は、
作業場の中に人工のカードとして書く。

確かめること:

1. 表は、最初の版の記録・段の結果・台帳を 1 バイトも変えない。条件を減らさない段とカードの行は同じ
   値になる（段の結果に足した年率化下側偏差比率と、最初の版の記録から計算した値が同じ）。
2. レポートの小見出しに表が出る。段の結果・表・事前登録の記録のどれかが違えば、表を出さない。
3. 結果も理由も無い段があれば表を作らない。台帳に終わりの行の無い結果は使わない。
4. 計算の詳細が片づけられた後は、計算し直せない値だけを「記録に無い」にする。
5. 実行し直したカードの行（固定済みの押し目のカードの形）と、比べに使えない版。

人工データだけを使う（値の中身は、等しいかだけを見る）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from odyssey_fx.app.composition import manifest_calendar, report_experiment
from odyssey_fx.app.stage_registration import stage_table_sources
from odyssey_fx.app.stage_table import StageTablesWritten, write_stage_tables
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters import stage_table
from odyssey_fx.evaluation.adapters.fs_store import _canonical_json, read_trial_ledger_file
from odyssey_fx.evaluation.adapters.stage_table import (
    StageCard,
    StagesNotSettled,
    checked_stage_table,
    read_stage_card,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.domain import stage_comparison
from odyssey_fx.evaluation.domain.stage_comparison import (
    ListedStage,
    StageCaution,
    StageListing,
    StageRowState,
    StageTable,
    UnavailableReason,
)
from odyssey_fx.evaluation.domain.stage_run import CARD_RERUN, StageRefusalReason
from odyssey_fx.evaluation.domain.variant import Variant
from tests.integration.app.test_stage_run_command import _Card, _card
from tools.ops.hypothesis_cards.stage_table import stage_listing
from tools.ops.hypothesis_cards.stages import StageResult, stages_record

CARD_ID: Final = "a-20261231-artificial"
NAMES: Final = ("条件を減らさない段", "作れない段")
NOT_BUILDABLE: Final = "STAGE_SAME_AS_OTHER"
HEADING: Final = "#### 段の比較（判定に使わない）"


@dataclass(frozen=True)
class _Scene:
    card: _Card

    @property
    def directory(self) -> Path:
        return self.card.directory

    def listing(self, *, rerun: bool = False) -> StageListing:
        first = ListedStage(0, NAMES[0], ("条件ア",), self.card.request().strategy_digest, None)
        second = ListedStage(1, NAMES[1], ("作れない",), None, NOT_BUILDABLE)
        return StageListing(CARD_ID, rerun, (first, second), ("条件イ",))

    def register_separately(self) -> None:
        """段の一覧を、カードの中でなく別のファイルに置いた形（固定済みの押し目のカードの形）。"""
        place = self.card.repo / "research/hypotheses/stages"
        place.mkdir(parents=True)
        raw = (self.card.repo / f"research/hypotheses/taken/{CARD_ID}.yaml").read_bytes()
        (place / f"{CARD_ID}.yaml").write_bytes(raw)
        body = json.loads(self.record_path.read_text(encoding="utf-8"))
        body["stages_sha256"] = hashlib.sha256(raw).hexdigest()
        (place / f"{CARD_ID}.digests.yaml").write_text(json.dumps(body), encoding="utf-8")

    def register(self) -> None:
        """段の一覧と事前登録の記録（JSON は YAML としても読める）。"""
        listed = self.card.repo / f"research/hypotheses/taken/{CARD_ID}.yaml"
        record = self.record_path
        for path in (listed, record):
            path.parent.mkdir(parents=True, exist_ok=True)
        stages = [{"name": name} for name in NAMES]
        listed.write_text(json.dumps({"schema_version": 4, "stages": stages}), encoding="utf-8")
        items: list[dict[str, Any]] = [
            {
                "number": item.number,
                "strategy_id": f"{self.card.name}_stage{item.number}",
                "reason": item.not_buildable,
                "digest": item.strategy_digest,
                "stale_sources": [],
                "confirmation_changed": False,
            }
            for item in self.listing().stages
        ]
        body = {"schema_version": 1, "stages": {"items": items}}
        record.write_text(json.dumps(body), encoding="utf-8")

    @property
    def record_path(self) -> Path:
        return self.card.repo / f"research/loops/{CARD_ID}/prereg_v1.yaml"

    def write(self, *declared: tuple[str, str], rerun: bool = False) -> StageTablesWritten:
        found = write_stage_tables(
            self.card.name,
            self.listing(rerun=rerun),
            declared,
            artifacts_root=self.card.out,
            repo_root=self.card.repo,
        )
        assert isinstance(found, StageTablesWritten), found
        return found

    def drop_lines(self, count: int) -> None:
        """試行台帳の終わりから `count` 行を除く（段の行は、始めと終わりの 2 行）。"""
        ledger = self.card.workspace.ledger
        lines = ledger.read_bytes().splitlines(keepends=True)
        ledger.write_bytes(b"".join(lines[:-count]))

    def stage_card(self) -> StageCard:
        found = read_stage_card(self.card.out, self.directory)
        assert found is not None
        return found

    def table(self, variant: Variant = Variant.STANDARD) -> StageTable:
        card = self.stage_card()
        contents = read_trial_ledger_file(self.card.workspace.ledger)
        assert isinstance(contents, TrialLedgerContents)
        return checked_stage_table(
            card,
            variant,
            lines=contents.lines,
            calendar=manifest_calendar(card.manifest),
            sources=stage_table_sources(self.card.repo, card.manifest),
        ).table

    def report(self) -> str:
        report_experiment(experiment_dir=self.directory, repo_root=self.card.repo)
        return (self.directory / "report.md").read_text(encoding="utf-8")

    def section(self) -> str:
        """標準の組の小見出し「段の比較」の本文。"""
        after = self.report().split(HEADING)[1]
        return after.split("#### 基準との比べ")[0]


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, _Scene]:
    """標準の組だけの版と、両方の組を実行した版（どちらも、段 0 を実行してある）。"""
    scenes = {
        "standard": _Scene(_card(tmp_path_factory.mktemp("table-one"), meets=False)),
        "both": _Scene(_card(tmp_path_factory.mktemp("table-both"), meets=True)),
    }
    for scene in scenes.values():
        scene.register()
        scene.card.ran(scene.card.request())
    return scenes


@pytest.fixture
def scene(
    built: dict[str, _Scene], request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[_Scene]:
    """テストごとに、作業場の全部を元に戻す。"""
    found = built[getattr(request, "param", "standard")]
    root = found.card.out.parent
    kept = tmp_path / "kept"
    shutil.copytree(root, kept, symlinks=True)
    yield found
    shutil.rmtree(root)
    shutil.copytree(kept, root, symlinks=True)


def _files(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("scene", ["standard", "both"], indirect=True)
def test_the_table_is_written_without_touching_anything_else(scene: _Scene) -> None:
    root = scene.card.out.parent
    before = _files(root)
    written = scene.write()
    after = _files(root)
    new = {path.relative_to(root).as_posix() for path in written.paths}
    assert set(after) - set(before) == new and written.refusal is None
    assert {name: after[name] for name in before} == before
    search = scene.stage_card().outcome.search
    assert search is not None
    variants = [variant for variant, _ in search.variants.items()]
    assert [path.name.split(".")[1:] for path in written.paths] == [
        [variant.value, "1", "json"] for variant in variants
    ]
    # 中身が同じなら、次の番号を作らない。
    assert scene.write().paths == written.paths and _files(root) == after


@pytest.mark.parametrize("scene", ["standard", "both"], indirect=True)
def test_a_stage_that_drops_nothing_has_the_values_of_the_card(
    scene: _Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人工の探索は取引が少ないので、件数の下限を外して値を見る。"""
    monkeypatch.setattr(stage_comparison, "MIN_SEGMENT_TRADES", 0)
    written = scene.write()
    for path in written.paths:
        table = scene.table(Variant(path.name.split(".")[1]))
        stage, unbuildable, card = table.rows
        assert stage.found.figures is not None and stage.found.figures == card.found.figures
        assert (stage.found.figures.trade_count or 0) > 0
        assert isinstance(stage.found.figures.path[2], Decimal)
        assert stage.found.figures.path_open is not None
        assert stage.found.figures.validation_open is not None
        assert unbuildable.found.state is StageRowState.NOT_BUILDABLE
        assert set(card.differences) == {"PREVIOUS_MISSING"}
        assert table.same_as_first is None


def test_the_report_shows_the_table_in_the_diagnosis_only(scene: _Scene) -> None:
    text = scene.report()
    assert text.count("段の比較なし（この版の表が無い") == 1  # まだ表が無い版
    scene.write()
    section = scene.section()
    for expected in (
        "| 段 0「条件を減らさない段」 | 条件ア |",
        "| 段 1「作れない段」 | 作れない | 作れない（カードか前の段とまったく同じです） |",
        "| カード（版 1） | 条件イ |",
        "件数が少ない（30 件未満）",
        "候補の組: 最初の版が実行していないので、段も実行していない",
        "段の一覧は、結果を見る前にカードと一緒に書いた",
        "並べた差の数: 0 個",
        "「出せない」の理由（試行台帳か結果のファイルから確かめられる物を除く）、作れない理由の"
        "「事前登録と違う」とその段の注意の印は、表を作った時に書いた物で、レポートを作る時に照合"
        "していない",
        "経路の値の表では、経路の取引が 30 件未満の行は",
    ):
        assert expected in section
    assert "計算し直して確かめられない値" not in section
    whole = scene.report()
    assert whole.count("段の比較（判定に使わない）") == 1
    assert whole.index("#### 取引の診断") < whole.index(HEADING) < whole.index("#### 基準との比べ")
    # 判定から通過件数までの節（順 1〜8）は、表が無い時と同じ。
    judged = "## 9. "
    assert whole.split(judged)[0] == text.split(judged)[0]


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _altered_result(scene: _Scene, table: Path) -> None:
    (path,) = (scene.directory / "stages/stage0").iterdir()
    _edit(path, '"observation_count": ', '"observation_count":  ')


def _altered_value(scene: _Scene, table: Path) -> None:
    payload = json.loads(table.read_text(encoding="utf-8"))
    payload["table"]["rows"][0]["found"]["figures"]["trade_count"] += 1
    table.write_text(json.dumps(payload), encoding="utf-8")


def _altered_measure(scene: _Scene, table: Path) -> None:
    payload = json.loads(table.read_text(encoding="utf-8"))
    payload["table"]["inputs"]["measured"]["path_open"]["other"] += 1
    payload["table"]["rows"][2]["found"]["figures"]["path_open"]["other"] += 1
    table.write_text(json.dumps(payload), encoding="utf-8")


def _altered_name(scene: _Scene, table: Path) -> None:
    text = table.read_text(encoding="utf-8")
    table.write_text(text.replace(NAMES[0], "別の名前"), encoding="utf-8")


def _altered_reason(scene: _Scene, table: Path) -> None:
    text = table.read_text(encoding="utf-8")
    assert text.count(NOT_BUILDABLE) == 2
    table.write_text(text.replace(NOT_BUILDABLE, "STAGE_BUILD_REJECTED"), encoding="utf-8")


def _altered_record(scene: _Scene, table: Path) -> None:
    _edit(scene.record_path, f"{scene.card.name}_stage0", "another_stage0")


def _broken_table(scene: _Scene, table: Path) -> None:
    table.write_text('{"schema_version": 1}', encoding="utf-8")


def _missing_record(scene: _Scene, table: Path) -> None:
    scene.record_path.unlink()


@pytest.mark.parametrize(
    "alter",
    [
        _altered_result,
        _altered_value,
        _altered_measure,
        _altered_name,
        _altered_reason,
        _altered_record,
        _broken_table,
        _missing_record,
    ],
)
def test_a_table_that_does_not_match_its_sources_is_not_shown(
    scene: _Scene, alter: Callable[[_Scene, Path], None]
) -> None:
    (path,) = scene.write().paths
    alter(scene, path)
    section = scene.section()
    assert "段の比較を出せない: 段の結果か記録と一致しない（" in section
    assert "| 段 0" not in section and str(scene.card.out) not in section


def test_the_table_waits_until_every_stage_is_settled(scene: _Scene) -> None:
    stages = scene.directory / "stages"
    shutil.rmtree(stages)
    with pytest.raises(StagesNotSettled, match="段 0 .*結果のファイルが無い"):
        scene.write()
    assert not stages.exists()
    stopped = ("0", UnavailableReason.STOPPED_MIDWAY.value)
    # 終わりの行のある段を「途中で止まった」とは書けない。始めの行だけなら書ける。
    with pytest.raises(KernelValueError, match="始めの行だけ"):
        scene.write(stopped)
    scene.drop_lines(1)
    scene.write(stopped)
    assert "出せない（計算が途中で止まった）" in scene.section()


def test_a_stage_that_never_started_is_not_called_stopped(scene: _Scene) -> None:
    """まだ実行していない段が残れば、全段の決着ではない（D45 §7.2・§21.2 の 30）。"""
    shutil.rmtree(scene.directory / "stages")
    scene.drop_lines(2)
    for reason, message in (
        (UnavailableReason.STOPPED_MIDWAY, "始めの行だけ"),
        (UnavailableReason.RESULT_NOT_RECORDED, "結果のファイルが無いことと食い違う"),
    ):
        with pytest.raises(KernelValueError, match=message):
            scene.write(("0", reason.value))
    assert not (scene.directory / "stages").exists()
    # 段を実行する命令が台帳に書く前に断った理由は、そのまま書ける。
    scene.write(("0", StageRefusalReason.PROGRAM_DIFFERS.value))
    assert "出せない（環境が違う）" in scene.section()


def test_a_result_without_its_finished_line_is_not_used(scene: _Scene) -> None:
    """終わりの行を書けなかった（か、まだ手元の台帳に届いていない）段。"""
    ledger = scene.card.workspace.ledger
    lines = ledger.read_bytes().splitlines(keepends=True)
    ledger.write_bytes(b"".join(lines[:-1]))
    with pytest.raises(StagesNotSettled, match="終わりの行が、読んだ試行台帳に無い"):
        scene.write()
    for reason in (UnavailableReason.STOPPED_MIDWAY, StageRefusalReason.PROGRAM_DIFFERS):
        with pytest.raises(KernelValueError, match="結果のファイルがあることと食い違う"):
            scene.write(("0", reason.value))
    scene.write(("0", UnavailableReason.RESULT_NOT_RECORDED.value))
    assert "| 段 0「条件を減らさない段」 | 条件ア | 出せない（結果のファイルに" in scene.section()
    # 終わりの行が届いた後は、前の表をそのまま信じない。
    ledger.write_bytes(b"".join(lines))
    assert "段の比較を出せない" in scene.section()


def test_a_stage_with_a_result_cannot_be_declared_unavailable(scene: _Scene) -> None:
    with pytest.raises(KernelValueError, match="結果があるので"):
        scene.write(("0", UnavailableReason.STOPPED_MIDWAY.value))
    assert not (scene.directory / "stages/table").exists()


def test_a_new_table_gets_the_next_number_and_is_the_one_shown(
    scene: _Scene,
) -> None:
    result = scene.directory / "stages/stage0"
    kept = scene.card.out / "kept"
    result.rename(kept)
    ledger = scene.card.workspace.ledger.read_bytes()
    scene.drop_lines(1)
    (first,) = scene.write(("0", UnavailableReason.STOPPED_MIDWAY.value)).paths
    body = first.read_bytes()
    kept.rename(result)
    scene.card.workspace.ledger.write_bytes(ledger)
    (second,) = scene.write().paths
    assert (first.name.split(".")[2], second.name.split(".")[2]) == ("1", "2")
    assert first.read_bytes() == body
    assert "計算が途中で止まった" not in scene.section()


def test_values_that_cannot_be_checked_after_the_clean_up_are_not_shown(
    scene: _Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """計算の詳細が片づけられた後は、そこからだけ計算できる値を「記録に無い」にする（D45 §21.2 の
    33）。残る記録と照合できる値と差は出し続ける。"""
    monkeypatch.setattr(stage_comparison, "MIN_SEGMENT_TRADES", 0)
    # カードの 1 つ前を、値のある段にする（差も見るため）。
    monkeypatch.setattr(_Scene, "listing", _one_stage)
    monkeypatch.setattr(sys.modules[__name__], "NAMES", NAMES[:1])
    scene.register()
    (path,) = scene.write().paths
    full = scene.table()
    assert all(isinstance(value, Decimal) for value in full.rows[-1].differences)
    for run in (scene.card.out / "runs").iterdir():
        if run.name != "experiments":
            shutil.rmtree(run)
    # 確かめられない値を書き換えても、レポートには出ない。
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["table"]["inputs"]["measured"]["downside_ratio"] = "77e0"
    figures = payload["table"]["rows"][-1]["found"]["figures"]
    figures["path"][2] = "77e0"
    stage = full.rows[0].found.figures
    assert stage is not None and isinstance(stage.path[2], Decimal)
    changed = _canonical_json(Decimal(77) - stage.path[2])
    payload["table"]["rows"][-1]["differences"][2] = changed
    path.write_text(json.dumps(payload), encoding="utf-8")

    shown = scene.table()
    stage_row, card_row = shown.rows
    before = full.rows[-1]
    assert stage_row == full.rows[0]
    assert card_row.found.figures is not None and before.found.figures is not None
    assert card_row.found.figures == replace(
        before.found.figures,
        path=(*before.found.figures.path[:2], "NOT_RECORDED"),
        path_open=None,
        validation_open=None,
    )
    assert card_row.differences == (*before.differences[:2], "NOT_RECORDED")
    section = scene.section()
    assert "計算し直して確かめられない値" in section and "77" not in section
    (row,) = (line for line in section.splitlines() if line.startswith("| カード（版 1） | 条件イ"))
    assert row.count("値なし（記録に無い）") == 2 and row.count("| 記録に無い ") == 2


def _one_stage(self: _Scene, *, rerun: bool = False) -> StageListing:
    first = ListedStage(0, NAMES[0], ("条件ア",), self.card.request().strategy_digest, None)
    return StageListing(CARD_ID, rerun, (first,), ("条件イ",))


def test_the_row_of_the_rerun_card_uses_the_rerun(scene: _Scene) -> None:
    """固定済みの押し目のカードの形: カードの行も実行し直した結果を使う（決定 B2-1）。"""
    scene.register_separately()
    with pytest.raises(StagesNotSettled, match="カードの行（実行し直し）"):
        scene.write(rerun=True)
    scene.card.ran(scene.card.rerun())
    scene.write(rerun=True)
    table = scene.table()
    assert table.same_as_first is True and table.inputs.measured is None
    assert table.rows[-1].found.result_sha256 is not None
    section = scene.section()
    assert "カードの行も実行し直した" in section
    assert "実行し直したカードの経路の結果は、最初の版と同じ" in section
    assert "段の一覧は、最初の版の結果が出た後に書いた" in section
    assert (scene.directory / "stages" / CARD_RERUN.name).is_dir()


def test_a_version_that_cannot_be_compared_says_why(scene: _Scene) -> None:
    """最初の版の選定の記録が欠けた版は、行の無い表になる（段の結果も理由も求めない）。"""
    (scene.directory / "search/standard/selection_f0.json").unlink()
    written = scene.write()
    assert written.refusal is not None
    assert written.refusal.reason.value == "SELECTION_RECORDS_DIFFER"
    assert "- 出せない（最初の版の結末の記録と選定の記録が違うか" in scene.section()


def _other_experiment(scene: _Scene) -> None:
    _edit(scene.record_path, f"{scene.card.name}_stage0", "another_stage0")


def _other_name(scene: _Scene) -> None:
    listed = scene.card.repo / f"research/hypotheses/taken/{CARD_ID}.yaml"
    body = json.loads(listed.read_text(encoding="utf-8"))
    body["stages"][0]["name"] = "another"
    listed.write_text(json.dumps(body), encoding="utf-8")


@pytest.mark.parametrize("scene", ["standard", "both"], indirect=True)
@pytest.mark.parametrize("alter", [_other_experiment, _other_name])
@pytest.mark.parametrize("existing", [False, True], ids=["first", "after-a-good-table"])
def test_nothing_is_written_when_the_registration_does_not_match(
    scene: _Scene, alter: Callable[[_Scene], None], existing: bool
) -> None:
    """事前登録の記録との照合は、どの組の表を書くよりも前に終わる。正常な表があれば、それが残る。"""
    kept = scene.record_path.read_bytes()
    listed = scene.card.repo / f"research/hypotheses/taken/{CARD_ID}.yaml"
    names = listed.read_bytes()
    if existing:
        scene.write()
        # 前の表と中身が違う（次の番号で書こうとする）形にする。
        for path in (scene.directory / "stages/table").iterdir():
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace("条件ア", "前の条件"), encoding="utf-8")
    before = _files(scene.directory)
    alter(scene)
    with pytest.raises(KernelValueError, match="事前登録の記録"):
        scene.write()
    assert _files(scene.directory) == before
    scene.record_path.write_bytes(kept)
    listed.write_bytes(names)
    if existing:
        assert "| 段 0「条件を減らさない段」 | 前の条件 |" in scene.section()


@pytest.mark.parametrize("separate", [False, True], ids=["in-the-card", "separate-file"])
def test_the_mark_of_the_rerun_is_checked_even_without_a_computed_stage(
    scene: _Scene, separate: bool
) -> None:
    """計算に成功した段が 1 つも無い表でも、カードの行も実行し直すカードかの印の書き換えを見つける
    （D45 §21.2 の 38）。行の値もそろえて書き換えるので、作り直しの検査だけでは見つからない。"""
    shutil.rmtree(scene.directory / "stages")
    scene.drop_lines(2)
    refused = StageRefusalReason.PROGRAM_DIFFERS.value
    declared = {False: (("0", refused),), True: (("0", refused), ("card", refused))}
    (path,) = scene.write(*declared[False]).paths
    ordinary = scene.table().inputs
    if separate:
        scene.register_separately()
        with pytest.raises(KernelValueError, match="実行し直すカードかの印"):
            scene.write(*declared[False])
        (path,) = scene.write(*declared[True], rerun=True).paths
    assert "| 段 0" in scene.section()
    forged = replace(
        ordinary,
        listing=scene.listing(rerun=not separate),
        declared=declared[not separate],
        measured=ordinary.measured if separate else None,
    )
    table = stage_table.assemble_stage_table(scene.stage_card(), Variant.STANDARD, forged, ())
    payload = {"schema_version": 1, "table": _canonical_json(table)}
    path.write_text(json.dumps(payload), encoding="utf-8")
    section = scene.section()
    assert "実行し直すカードかの印が、事前登録の記録" in section and "| 段 0" not in section


def test_marks_that_were_changed_later_do_not_stop_the_table(scene: _Scene) -> None:
    """作り直した段の印が事前登録の記録の印と違っても、表ができ、記録の印がレポートに出る（D45
    §21.2 の 29）。印の違う表に書き換えれば、レポートは今までどおり出さない。"""
    strategy = yaml.safe_load(scene.card.strategy_text)
    digest = scene.card.request().strategy_digest
    results = [
        StageResult(
            0, NAMES[0], f"{scene.card.name}_stage0", None, digest=digest, strategy=strategy
        ),
        StageResult(1, NAMES[1], f"{scene.card.name}_stage1", NOT_BUILDABLE),
    ]
    record = stages_record(results)
    record["items"][0]["stale_sources"] = ["stop_level"]
    body = {"schema_version": 1, "stages": record}
    scene.record_path.write_text(json.dumps(body), encoding="utf-8")
    listing = stage_listing(CARD_ID, strategy, results, record)
    written = write_stage_tables(
        scene.card.name, listing, (), artifacts_root=scene.card.out, repo_root=scene.card.repo
    )
    assert isinstance(written, StageTablesWritten)
    assert scene.table().inputs.listing.stages[0].cautions == (StageCaution.STALE_SOURCES,)
    assert "- 段 0 の注意: 損切りか決済の元の値が古いことがある" in scene.section()
    _edit(written.paths[0], '"STALE_SOURCES"', '"CONFIRMATION_CHANGED"')
    assert "事前登録の記録と違う" in scene.section()


def test_a_table_is_written_only_for_the_first_version(scene: _Scene) -> None:
    card = scene.stage_card()
    scene.write()
    other = replace(card, directory=card.directory.with_name("v2"))
    with pytest.raises(KernelValueError, match="最初の版のディレクトリ"):
        stage_table.write_checked_tables(
            other,
            [scene.table()],
            lines=(),
            calendar=None,
            sources=stage_table_sources(scene.card.repo, card.manifest),
        )
