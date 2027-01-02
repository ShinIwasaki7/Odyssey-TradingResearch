"""段 1 つを軽い形で実行する結線（D45 §20.6）を、人工の探索で最初から最後まで通す。

場面は `guard_scenes.build_search`（検証戦略 B・1 分足・3 fold。約定と無記録の足がある）。カードの
最初の版を `experiment run` で実行してから、同じ保存先で段を実行する。

確かめること:

1. 条件を 1 つも減らさない段は、最初の版の検証区間・経路・取引の診断と同じ結果になる（標準の組だけの
   版と、両方の組を実行した版）。
2. 段は最初の版の記録を 1 バイトも変えず、run の判断履歴を残さず、台帳に 2 行だけ足す。
3. 条件を減らした段は、外した軸を使わずに、カードと同じ試行の番号・区切りで実行される。
4. プログラムが違う・選定の記録が違う・カードの行をまだ実行し直していないときは、何も書かずに理由を
   返す。
5. 途中で失敗した段は、台帳の始めの行だけが残り、やり直せる。

人工データだけを使う（値の中身は、最初の版と等しいかだけを見る）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition, stage_run
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from odyssey_fx.app.stage_run import StageRequest, StageRunOutcome, run_stage
from odyssey_fx.common.canonical import digest
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.refs import CodeDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    read_experiment_manifest,
    read_experiment_outcome,
    read_path_records,
    read_trade_diagnostics,
    read_trial_ledger_file,
    read_unit_records,
)
from odyssey_fx.evaluation.adapters.stage_artifact import card_outcome_digest, read_stage_result
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.application.run_experiment import TrialLedgerStop
from odyssey_fx.evaluation.domain.path import PathSummary
from odyssey_fx.evaluation.domain.search import (
    LedgerRowKind,
    StageLedgerResult,
    TrialLedgerEntryV7,
    TrialLedgerEvent,
    TrialPhase,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.stage_run import (
    CARD_RERUN,
    StageRefusal,
    StageRefusalReason,
    StageRow,
    StageVariantResult,
)
from odyssey_fx.evaluation.domain.status import EvaluationStatus
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.declarations.digest import strategy_ref_for
from tests.fixtures.evaluation import fake_s3
from tests.fixtures.evaluation.search_experiments import write_search_experiment
from tests.fixtures.git_origin import git, isolate_git
from tests.fixtures.mt5 import guard_scenes as scenes
from tests.fixtures.mt5.market import TIMEFRAME_DEFS
from tools.ops.hypothesis_cards import run_stage as run_stage_tool

FIRST: Final = StageRow(0)
_ALWAYS: Final = """
  - instance_id: "always"
    component: "constant_condition"
    component_version: 1
    parameters:
      value: {type: "BOOL", value: true}
    triggers:
      - {name: "m15", when: "bar_close", series: "USDJPY/15m/bid"}
"""


@dataclass(frozen=True)
class _Card:
    """最初の版を実行した作業場（`out` が成果物の基点）。"""

    workspace: scenes.SearchWorkspace
    out: Path
    name: str

    @property
    def repo(self) -> Path:
        return self.workspace.repo

    @property
    def directory(self) -> Path:
        return self.out / "runs/experiments" / self.name / "v1"

    @property
    def strategy_text(self) -> str:
        return read_experiment_manifest(self.directory).file("strategy").text

    def files(self) -> dict[str, str]:
        """段の保存先のほかの全ファイル（相対パス → SHA-256）。"""
        return {
            path.relative_to(self.out).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(self.out.rglob("*"))
            if path.is_file() and (self.directory / "stages") not in path.parents
        }

    def entries(self) -> list[Any]:
        contents = read_trial_ledger_file(self.workspace.ledger)
        assert isinstance(contents, TrialLedgerContents), contents
        return [line.entry for line in contents.lines]

    def request(self, row: StageRow = FIRST, **changed: Any) -> StageRequest:
        """条件を 1 つも減らさない段（戦略はカードのまま）。"""
        given: dict[str, Any] = {
            "experiment_name": self.name,
            "row": row,
            "strategy_text": self.strategy_text,
            "strategy_digest": read_experiment_manifest(self.directory).strategy_ref.digest.hex,
        }
        return StageRequest(**(given | changed))

    def rerun(self) -> StageRequest:
        return StageRequest(self.name, CARD_RERUN, compare_with_rerun=True)

    def run(self, request: StageRequest) -> StageRunOutcome | StageRefusal:
        return run_stage(
            request,
            artifacts_root=self.out,
            snapshots_root=self.repo / "data/snapshots",
            repo_root=self.repo,
            ledger_switched=True,
        )

    def ran(self, request: StageRequest) -> StageRunOutcome:
        found = self.run(request)
        assert isinstance(found, StageRunOutcome), found
        return found


def _card(root: Path, *, meets: bool, axes: str | None = None) -> _Card:
    workspace = scenes.build_search(root, lengths=scenes.PARALLEL_LENGTHS, meets=meets)
    name = scenes.SEARCH_EXPERIMENT_ID
    if axes is not None:
        name = "mt5_stage_axes"
        experiment = write_search_experiment(
            workspace.repo,
            f"{name}.yaml",
            experiment_id=name,
            axes=axes,
            max_trials=2,
            candidate_snapshot=workspace.candidate,
        )
        workspace = replace(workspace, experiment=experiment)
    out = root / "out"
    scenes.run_command(workspace.run_argv(out, "serial"))
    return _Card(workspace, out, name)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, _Card]:
    """標準の組だけの版（格子は入る条件の軸も持つ）と、両方の組を実行した版。"""
    axes = (
        "    - {instance: m15_ema, parameter: period, values: [20, 10]}\n"
        "    - {instance: stop_level, parameter: lookback, values: [20]}"
    )
    return {
        "standard": _card(tmp_path_factory.mktemp("stage-one"), meets=False, axes=axes),
        "both": _card(tmp_path_factory.mktemp("stage-both"), meets=True),
    }


@pytest.fixture
def card(built: dict[str, _Card], request: pytest.FixtureRequest) -> Iterator[_Card]:
    """テストごとに、段の保存先と台帳を最初の版の直後の状態に戻す。"""
    found = built[getattr(request, "param", "standard")]
    ledger = found.workspace.ledger.read_bytes()
    yield found
    found.workspace.ledger.write_bytes(ledger)
    shutil.rmtree(found.directory / "stages", ignore_errors=True)


def _path(summary: PathSummary) -> PathSummary:
    """計算の中身だけを比べる形（同じ保存先の run を使い回した印は、実行の仕方なので外す）。"""
    return replace(
        summary,
        segments=tuple(
            replace(row, run_reused=None if row.run_id is None else False)
            for row in summary.segments
        ),
    )


@pytest.mark.parametrize("card", ["standard", "both"], indirect=True)
@pytest.mark.parametrize("rerun", [False, True], ids=["stage", "card_rerun"])
def test_a_stage_that_drops_nothing_gives_the_result_of_the_card(card: _Card, rerun: bool) -> None:
    outcome = read_experiment_outcome(card.directory)
    assert outcome is not None and outcome.search is not None
    before = card.files()
    result = card.ran(card.rerun() if rerun else card.request()).result
    assert result.failure is None
    sides = dict(outcome.search.variants.items())
    assert [item.variant for item in result.variants] == list(sides)
    repository = FileSystemResultRepository(root=card.out)
    traded = 0
    for item in result.variants:
        side = sides[item.variant]
        assert _path(item.path) == _path(side.path)
        ends = read_path_records(card.directory, item.variant)[1]
        assert [replace(end, run_reused=False) for end in item.segments] == [
            replace(ends[index], run_reused=False) for index in sorted(ends)
        ]
        records = read_unit_records(card.directory, item.variant)[1]
        for fold, selection in zip(item.folds, side.selections, strict=True):
            trial = selection.selected_trial_index
            assert fold.trial_index == trial
            if trial is None:
                continue
            unit = TrialUnitKey(item.variant, fold.fold_index, TrialPhase.VALIDATION, trial)
            assert fold.run == replace(records[unit], run_reused=False)
            assert records[unit].run_evaluation_id is not None
            stored = repository.read_evaluation_metrics(
                records[unit].run_id, RunEvaluationId(records[unit].run_evaluation_id)
            )
            assert fold.metrics == stored
            assert fold.open_opportunities is not None
        assert item.trade_diagnostics == read_trade_diagnostics(card.directory, item.variant)
        traded += sum(end.trade_count or 0 for end in item.segments)
    assert traded > 0  # 比べる中身が空でない。
    # 最初の版の記録・run・レポートは 1 バイトも変わらず、新しい run も残らない。
    assert card.files() == before


@pytest.mark.parametrize("card", ["standard", "both"], indirect=True)
def test_a_stage_adds_two_ledger_lines_and_one_file(card: _Card) -> None:
    already = card.entries()
    outcome = card.ran(card.request())
    opening, closing = card.entries()[len(already) :]
    assert isinstance(opening, TrialLedgerEntryV7) and isinstance(closing, TrialLedgerEntryV7)
    assert [opening.event, closing.event] == [TrialLedgerEvent.STARTED, TrialLedgerEvent.FINISHED]
    assert closing.kind is LedgerRowKind.STAGE and closing.verdict is None
    assert closing.experiment_name == f"stage_{card.name}" and closing.trial_count == 1
    ran = tuple(item.variant for item in outcome.result.variants)
    assert opening.stage_variants == closing.stage_variants == ran
    # 比べの前提は、実行しない組の値も書く（決定 B2-3）。
    assert [variant for variant, _ in closing.basis.items()] == list(VARIANTS)
    assert closing.stage_result_digest is not None
    assert closing.stage_result_digest.hex == hashlib.sha256(outcome.path.read_bytes()).hexdigest()
    stages = card.directory / "stages"
    assert [path for path in stages.rglob("*") if path.is_file()] == [outcome.path]
    assert outcome.path.stem == card_outcome_digest(card.directory).hex
    assert sorted(path.name for path in stages.iterdir()) == ["stage0"]
    assert read_stage_result(card.directory, FIRST) == outcome.result
    with pytest.raises(FileExistsError, match="既にある"):
        card.run(card.request())
    assert len(card.entries()) == len(already) + 2
    listed = "\n".join(
        composition.experiment_ledger(repo_root=card.repo, out_base=card.out, strategy=None)
    )
    assert closing.stage_result is StageLedgerResult.AVAILABLE and opening.stage_result is None
    assert "段の比較: 結果がある（判定しない）" in listed


def _reduced(card: _Card) -> StageRequest:
    """15 分足の移動平均の確認を「いつも成り立つ条件」に替えた段（軸 `m15_ema.period` を外す）。"""
    text = card.strategy_text
    begin = text.index('  - instance_id: "m15_ema"')
    end = text.index('  - instance_id: "entry_filter"')
    text = text[:begin] + _ALWAYS.lstrip("\n") + "\n" + text[end:]
    text = text.replace("output:m15_above_ema.condition", "output:always.condition")
    text = text.replace('strategy_id: "strategy_b"', 'strategy_id: "mt5_stage_axes_stage0"')
    loaded = load_strategy_file(
        card.directory / "stage.yaml",
        INITIAL_CATALOG,
        TIMEFRAME_DEFS,
        text=text,
    )
    return card.request(
        strategy_text=text,
        strategy_digest=strategy_ref_for(loaded).digest.hex,
        dropped_axes=(("m15_ema", "period"),),
    )


def test_a_reduced_stage_keeps_the_trials_and_the_segments_of_the_card(card: _Card) -> None:
    outcome = read_experiment_outcome(card.directory)
    assert outcome is not None and outcome.search is not None
    request = _reduced(card)
    result = card.ran(request).result
    (item,) = result.variants
    side = outcome.search.variants.standard
    assert [fold.trial_index for fold in item.folds] == [
        selection.selected_trial_index for selection in side.selections
    ]
    assert result.strategy_digest.hex == request.strategy_digest
    assert [(row.fold_indices, row.trial_index, row.interval) for row in item.path.segments] == [
        (row.fold_indices, row.trial_index, row.interval) for row in side.path.segments
    ]
    ran = {fold.run.run_id for fold in item.folds if fold.run is not None}
    cards = {
        record.run_id for record in read_unit_records(card.directory, item.variant)[1].values()
    }
    assert ran and not ran & cards
    assert card.entries()[-1].strategy_id == "mt5_stage_axes_stage0"


def test_a_stage_whose_digest_is_not_the_registered_one_is_not_run(card: _Card) -> None:
    already = card.entries()
    with pytest.raises(ConfigError, match="事前登録の値と違う"):
        card.run(card.request(strategy_digest="0" * 64))
    assert card.entries() == already
    assert not (card.directory / "stages").exists()


def _refused(card: _Card, request: StageRequest) -> StageRefusalReason:
    """何も書かずに断った理由。"""
    already, before = card.entries(), card.files()
    found = card.run(request)
    assert isinstance(found, StageRefusal), found
    assert card.entries() == already and card.files() == before
    return found.reason


def test_another_program_than_the_card_is_refused(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stage_run, "code_digest", lambda: CodeDigest(digest("later program")))
    assert _refused(card, card.request()) is StageRefusalReason.PROGRAM_DIFFERS
    assert not (card.directory / "stages").exists()


def test_a_frozen_card_compares_its_stages_with_the_rerun_of_the_card(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """固定済みの押し目のカードだけの道（決定 B2-1）: 最初の版と違うプログラムでも、カードの行を
    実行し直してから、それと同じプログラムの段だけを実行する。"""
    later = CodeDigest(digest("later program"))
    for module in (stage_run, composition):
        monkeypatch.setattr(module, "code_digest", lambda: later)
    stage = card.request(compare_with_rerun=True)
    assert _refused(card, stage) is StageRefusalReason.CARD_RERUN_MISSING
    assert card.ran(card.rerun()).result.program.code == later
    assert card.ran(stage).result.failure is None
    monkeypatch.setattr(stage_run, "code_digest", lambda: CodeDigest(digest("even later")))
    other = card.request(StageRow(1), compare_with_rerun=True)
    assert _refused(card, other) is StageRefusalReason.PROGRAM_DIFFERS


def _failing(monkeypatch: pytest.MonkeyPatch) -> None:
    """最初の検証区間の評価が完了しなかった結果にする（計算はそのまま実行する）。"""
    compute = stage_run.run_stage_variant  # type: ignore[attr-defined]

    def failed(*given: Any) -> StageVariantResult:
        side: StageVariantResult = compute(*given)
        fold = side.folds[0]
        assert fold.run is not None
        run = replace(fold.run, evaluation_status=EvaluationStatus.FAILED)
        return replace(side, folds=(replace(fold, run=run, metrics=()), *side.folds[1:]))

    monkeypatch.setattr(stage_run, "run_stage_variant", failed)


def test_a_failed_rerun_of_the_card_keeps_its_stages_from_running(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """失敗した行も、終わり方「出せない」の終わりの行を残す。比べる相手が無いので、段は台帳に何も
    書く前に断る。失敗した行は、同じ場所ではやり直せない（やり直しの決まりは B-3）。"""
    with monkeypatch.context() as patch:
        _failing(patch)
        outcome = card.ran(card.rerun())
    assert outcome.result.failure is not None
    closing = card.entries()[-1]
    assert closing.event is TrialLedgerEvent.FINISHED
    assert closing.stage_result is StageLedgerResult.UNAVAILABLE
    stage = card.request(compare_with_rerun=True)
    assert _refused(card, stage) is StageRefusalReason.CARD_RERUN_FAILED
    with pytest.raises(FileExistsError):
        card.run(card.rerun())


def test_a_rerun_without_its_finished_line_is_not_compared_with(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わりの行を書けなかったカードの行は、結果のファイルが残っていても比べる相手に使わない。"""

    def stop(*_: Any, **__: Any) -> None:
        raise TrialLedgerStop("人工の失敗")

    with monkeypatch.context() as patch:
        patch.setattr(stage_run, "finish_stage", stop)
        with pytest.raises(TrialLedgerStop, match="人工の失敗"):
            card.run(card.rerun())
    assert card.entries()[-1].event is TrialLedgerEvent.STARTED
    found = read_stage_result(card.directory, CARD_RERUN)
    assert found is not None and found.failure is None
    stage = card.request(compare_with_rerun=True)
    assert _refused(card, stage) is StageRefusalReason.CARD_RERUN_NOT_RECORDED


def test_a_rerun_whose_file_is_not_the_recorded_one_is_not_compared_with(card: _Card) -> None:
    path = card.ran(card.rerun()).path
    # 値は同じで、バイト列だけが違うファイル。
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")
    assert read_stage_result(card.directory, CARD_RERUN) is not None
    stage = card.request(compare_with_rerun=True)
    assert _refused(card, stage) is StageRefusalReason.CARD_RERUN_NOT_RECORDED


def test_nothing_runs_without_the_mark_of_the_ledger_switch(card: _Card) -> None:
    already, before = card.entries(), card.files()
    with pytest.raises(ConfigError, match="切り替えの手順"):
        run_stage(
            card.request(),
            artifacts_root=card.out,
            snapshots_root=card.repo / "data/snapshots",
            repo_root=card.repo,
            ledger_switched=False,
        )
    assert card.entries() == already and card.files() == before
    assert not (card.directory / "stages").exists()


@pytest.fixture
def executing(card: _Card, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """実行用の worktree（宣言は手元。台帳は、段の worktree より新しい正本）。`card.repo` は、台帳の
    古い段の worktree になる。"""
    isolate_git(monkeypatch, tmp_path / "home")
    root = tmp_path / "runner-exec"
    declared = root / TRIAL_LEDGER_STORE_PATH
    declared.parent.mkdir(parents=True)
    declared.write_text("schema_version: 1\nstore: local\ns3: null\n", encoding="utf-8")
    (root / "research").mkdir()
    git(root, "init", "-q")
    git(root, "checkout", "-q", "-b", "runner/exec")
    git(
        root,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@x.invalid",
        "commit",
        "-qm",
        "x",
        "--allow-empty",
    )
    git(card.repo, "init", "-q")
    git(card.repo, "checkout", "-q", "-b", "stage")
    yield root
    shutil.rmtree(card.repo / ".git")


def test_a_stage_writes_its_lines_to_the_given_ledger_only(card: _Card, executing: Path) -> None:
    """D71 §7.6: 台帳と宣言だけを渡した場所から読み書きし、段の worktree の台帳は変えない。"""
    ledger = executing / "research/trial_ledger.jsonl"
    before = card.workspace.ledger.read_bytes()
    ledger.write_bytes(before)
    # 2 回目は、正本にだけある行（1 回目の終わりの行）も読んで比べる（決定 B2-1）。
    for count, request in enumerate((card.rerun(), card.request(compare_with_rerun=True)), start=1):
        found = run_stage(
            request,
            artifacts_root=card.out,
            snapshots_root=card.repo / "data/snapshots",
            repo_root=card.repo,
            ledger_switched=True,
            ledger_root=executing,
        )
        assert isinstance(found, StageRunOutcome), found
        assert card.workspace.ledger.read_bytes() == before
        assert ledger.read_bytes().startswith(before)
        contents = read_trial_ledger_file(ledger)
        assert isinstance(contents, TrialLedgerContents)
        assert len(contents.lines) == len(card.entries()) + 2 * count
        assert [line.entry.event for line in contents.lines[-2:]] == [
            TrialLedgerEvent.STARTED,
            TrialLedgerEvent.FINISHED,
        ]


def test_a_stage_without_the_place_of_the_ledger_writes_nothing(
    card: _Card, executing: Path
) -> None:
    before, files = card.workspace.ledger.read_bytes(), card.files()
    with pytest.raises(ConfigError, match="正本でない"):
        card.run(card.request())
    assert card.workspace.ledger.read_bytes() == before and card.files() == files
    assert not (card.directory / "stages").exists()


@pytest.fixture
def closed_s3(card: _Card, monkeypatch: pytest.MonkeyPatch) -> Iterator[fake_s3.FakeS3Client]:
    """切り替えの前のコミットの段の worktree（宣言は S3）と、書き込みを止めた S3 の偽物。"""
    client = fake_s3.FakeS3Client(fake_s3.FakeLedgerObject(card.workspace.ledger.read_bytes()))
    client.put_faults = [fake_s3.client_error("AccessDenied", 403, "PutObject")]
    monkeypatch.setattr(composition, "s3_client", lambda *, profile: client)
    declared = card.repo / TRIAL_LEDGER_STORE_PATH
    declared.parent.mkdir(parents=True, exist_ok=True)
    declared.write_text(
        f"schema_version: 1\nstore: s3\ns3:\n  bucket: {fake_s3.BUCKET}\n  profile: null\n",
        encoding="utf-8",
    )
    yield client
    declared.unlink()


def test_an_old_stage_worktree_without_the_place_writes_nothing_but_asks_the_closed_s3(
    card: _Card,
    executing: Path,
    closed_s3: fake_s3.FakeS3Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D71 §7.6 の限界: 段の worktree の宣言が S3 のままなら、正本の検査は当たらず、S3 へ書きに
    行く。書き込みを止めてあれば、段を始めずに終了コード 2 で終わる。"""
    before = card.workspace.ledger.read_bytes()
    monkeypatch.setattr(run_stage_tool, "_request", lambda *_: card.request())
    code = run_stage_tool.run_card_stage(
        card.repo,
        "h-20270102-x",
        None,
        artifacts_root=card.out,
        snapshots_root=card.repo / "data/snapshots",
        swap_tables_root=None,
        ledger_switched=True,
    )
    assert code == 2
    assert "put_object" in [name for name, _ in closed_s3.calls]
    assert len(closed_s3.target.versions) == 1 and card.workspace.ledger.read_bytes() == before
    assert not (card.directory / "stages").exists()


def test_the_given_place_wins_over_the_s3_declaration_of_an_old_stage_worktree(
    card: _Card, executing: Path, closed_s3: fake_s3.FakeS3Client
) -> None:
    """場所を渡せば、宣言もそこから読むので、S3 には触らない。"""
    ledger = executing / "research/trial_ledger.jsonl"
    ledger.write_bytes(card.workspace.ledger.read_bytes())
    lines = len(ledger.read_bytes().splitlines())
    found = run_stage(
        card.request(),
        artifacts_root=card.out,
        snapshots_root=card.repo / "data/snapshots",
        repo_root=card.repo,
        ledger_switched=True,
        ledger_root=executing,
    )
    assert isinstance(found, StageRunOutcome), found
    assert closed_s3.calls == [] and len(ledger.read_bytes().splitlines()) == lines + 2


def test_a_card_that_cannot_be_rebuilt_is_refused(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = composition._prepare_search

    def other(**given: Any) -> Any:
        parts = prepare(**given)
        trials = (*parts.prepared.trials[:-1], replace_index(parts.prepared.trials[-1]))
        manifest = replace(parts.prepared.manifest, trials=tuple(trial.plan for trial in trials))
        return replace(parts, prepared=replace(parts.prepared, manifest=manifest, trials=trials))

    monkeypatch.setattr(stage_run, "_prepare_search", other)
    assert _refused(card, card.request()) is StageRefusalReason.CARD_NOT_REBUILT


def replace_index(trial: Any) -> Any:
    """予測の識別子だけが違う試行（今のプログラムで別の形に組み立った場面の代わり）。"""
    digests = tuple(
        (unit, type(value)(digest(f"other {unit}")))
        for unit, value in trial.plan.expected_config_digests
    )
    return replace(trial, plan=replace(trial.plan, expected_config_digests=digests))


def test_a_selection_record_that_differs_or_is_missing_is_refused(card: _Card) -> None:
    path = card.directory / "search/standard/selection_f0.json"
    kept = path.read_bytes()
    try:
        for body in (None, b"{}"):
            path.unlink()
            if body is not None:
                path.write_bytes(body)
            reason = _refused(card, card.request())
            assert reason is StageRefusalReason.SELECTION_RECORDS_DIFFER
            path.touch()
    finally:
        path.write_bytes(kept)


def test_an_altered_manifest_stops_the_stage(card: _Card) -> None:
    path = card.directory / "experiment_manifest.json"
    kept = path.read_text(encoding="utf-8")
    payload = json.loads(kept)
    payload["hypothesis"] = "別の仮説"
    try:
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ConfigError, match="最初の版の記録"):
            card.run(card.request())
    finally:
        path.write_text(kept, encoding="utf-8")


def test_a_stage_that_stops_midway_leaves_its_first_line_and_can_be_run_again(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    already, before = card.entries(), card.files()
    with monkeypatch.context() as patch:

        def stop(*_: Any) -> None:
            raise KernelValueError("人工の失敗")

        patch.setattr(stage_run, "run_stage_variant", stop)
        with pytest.raises(KernelValueError, match="人工の失敗"):
            card.run(card.request())
    assert [entry.event for entry in card.entries()[len(already) :]] == [TrialLedgerEvent.STARTED]
    assert list((card.directory / "stages").iterdir()) == []
    assert card.files() == before
    assert card.ran(card.request()).ledger_execution == 2


def test_a_ledger_that_refuses_the_first_line_starts_nothing(
    card: _Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stage_run, "_compute", lambda *_, **__: pytest.fail("計算を始めた"))
    ledger = card.workspace.ledger
    kept = ledger.read_bytes()
    ledger.write_bytes(b"broken\n")
    try:
        with pytest.raises(TrialLedgerStop, match="did not start"):
            card.run(card.request())
        assert not (card.directory / "stages").exists()
    finally:
        ledger.write_bytes(kept)


def test_only_the_variants_the_card_ran_are_computed(card: _Card) -> None:
    """標準の組だけの版（高速化の第3段の記録）では、段も標準の組だけ（決定 B2-2）。"""
    assert [item.variant for item in card.ran(card.request()).result.variants] == [Variant.STANDARD]
