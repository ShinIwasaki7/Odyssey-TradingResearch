"""基準との比べで基準の実験を探す口（D45 §5.2・表 2-B の F5、実装 A-3）。

1. 基準の実験の識別子は、基準の事前登録の生成（`tools/ops/baselines/prereg.py`）と同じ字になる
   （同じリポジトリの定義・研究ポリシー・snapshot から作る）。
2. 現行の定義の選び方は生成と同じ（版が最大、名前が 2 つなら誤り、無ければ `None`）。
3. 表 2-B の F5 の列: 定義が無い・通貨が無い・版のディレクトリが無い → 基準がまだ無い、結末記録が
   無い → 作っている途中、結末が完了でない → 作れない、記録票が鍵と合わない・読めない → 出せない。
   どれも例外を投げない。基準の実験そのものには口を作らない。版のディレクトリがあっても記録票の
   ファイルが無い（AWS の計算機が束縛の記録だけを落とした）ときは基準がまだ無い。記録票のファイルが
   あって読めないときは今までどおり出せない。基準の実験を渡せなかった理由のファイル（計算機の係か
   Mac のカードの Voyager Research Engine が置く）があれば、
   記録票より先に見て「出せない（基準の実験を渡せなかった
   （理由））」（D45 第18節の仮置き A3a-20 = B で、文をどちらの道にも当てはまる形にした）。
4. 事前登録の時点の基準の定義の版（実験設定の `baseline_definition`。D45 §5.2、実装 A-3b）があれば
   その版で鍵を作り、定義の版が上がった後もその版の基準だけを探す。通貨の有無はその版のファイルで
   確かめる（ファイルが無ければ確かめない）。記録の無い実験は、定義が 1 つも無ければ「基準がまだ
   無い」、定義があれば「出せない（事前登録の記録に版が無い）」（現行の版で代えない）。
5. 基準のルートディレクトリ（`baseline_root`。Voyager Research Engine が AWS で
   実行した基準の使い捨ての写しを渡す。D45 第18節）を
   渡すと、基準の実験と経路の区間の run をそのルートディレクトリの下で探す。
   省くと成果物のルートディレクトリの下で探す。
6. `baseline_path_run_ids` は、比べの材料が読む経路の区間の run の識別子（両組・重複なし・昇順）を
   返す。結末記録が無い・完了でない・探索の部分が無いときは空。

値はどれも人工の値（成績を読まない）。比べた場合（B2）は結合テスト
`tests/integration/app/test_search_baseline_comparison.py` が確かめる。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.app import baseline_source
from odyssey_fx.app.baseline_source import (
    NOT_DELIVERED_FILE,
    FileSystemBaselineSource,
    baseline_experiment_name,
    baseline_path_run_ids,
    baseline_source_for,
)
from odyssey_fx.app.config.baselines import BaselineDefinitionRef, load_baseline_definition
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import EXPERIMENT_MANIFEST_FILE
from odyssey_fx.evaluation.application.baseline_comparison import BaselineFound, BaselineMissing
from odyssey_fx.evaluation.domain.baseline_comparison import NO_RECORDED_VERSION, BaselineState
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.path import PathEnd
from odyssey_fx.evaluation.domain.variant import Paired, RunVariants, Variant
from tests.fixtures.hypothesis_cards import REPO_ROOT
from tools.ops.baselines.prereg import key_for
from tools.ops.hypothesis_cards.repo import DirView

STANDARD = "1" * 64
CANDIDATE = "2" * 64


def test_the_experiment_name_is_the_one_the_prereg_tool_makes() -> None:
    key = key_for(DirView(REPO_ROOT), "USDJPY")
    assert key is not None
    definition = load_baseline_definition(REPO_ROOT)
    assert definition is not None
    assert (definition.name, definition.version) == (key.definition, key.definition_version)
    assert "USDJPY" in definition.symbols
    assert (
        baseline_experiment_name(
            definition=definition.name,
            symbol="USDJPY",
            policy_version=key.policy_version,
            definition_version=definition.version,
            standard_snapshot=key.standard_snapshot,
            candidate_snapshot=key.candidate_snapshot,
        )
        == key.experiment_id
    )


def _write_definition(root: Path, name: str, version: int, symbols: list[str]) -> None:
    directory = root / "configs/baselines"
    directory.mkdir(parents=True, exist_ok=True)
    strategies = "".join(
        f'  {symbol}: "configs/strategies/x_{symbol}.yaml"\n' for symbol in symbols
    )
    (directory / f"{name}_v{version}.yaml").write_text(
        f'schema_version: 1\ndefinition: "{name}"\ndefinition_version: {version}\n'
        f'timeframe: "1h"\nstrategies:\n{strategies}grid:\n  axes: []\n',
        encoding="utf-8",
    )


def test_the_current_definition_is_the_highest_version(tmp_path: Path) -> None:
    assert load_baseline_definition(tmp_path) is None
    _write_definition(tmp_path, "breakout_both_h1", 1, ["USDJPY"])
    _write_definition(tmp_path, "breakout_both_h1", 2, ["USDJPY", "EURJPY"])
    found = load_baseline_definition(tmp_path)
    assert found is not None and found.version == 2
    assert found.symbols == frozenset({"USDJPY", "EURJPY"})
    _write_definition(tmp_path, "other_def", 1, ["USDJPY"])
    with pytest.raises(ConfigError):
        load_baseline_definition(tmp_path)


@dataclass
class _Snapshot:
    hex: str


def _manifest(name: str, *, policy: int = 6, standard: str = STANDARD) -> Any:
    return SimpleNamespace(
        experiment_name=name,
        research_policy_ref=SimpleNamespace(version=policy),
        snapshot_id=Paired(standard=_Snapshot(standard), candidate=_Snapshot(CANDIDATE)),
        git_commit="a" * 40,
    )


def _source(tmp_path: Path, *, symbols: list[str] | None = None) -> FileSystemBaselineSource:
    repo = tmp_path / "repo"
    if symbols is not None:
        _write_definition(repo, "breakout_both_h1", 1, symbols)
    # 定義を置いた作業場のカードは、事前登録の時点の版 1 を記録に持つ（実装 A-3b の後の生成）。
    found = baseline_source_for(
        repo_root=repo,
        artifacts_root=tmp_path / "out",
        manifest=_manifest("c_20261218_card"),
        symbol="USDJPY",
        recorded=None if symbols is None else BaselineDefinitionRef("breakout_both_h1", 1),
    )
    assert found is not None
    return found


def _missing(source: FileSystemBaselineSource) -> BaselineMissing:
    found = source.lookup(Variant.STANDARD)
    assert isinstance(found, BaselineMissing)
    return found


def test_no_source_is_made_for_a_baseline_experiment(tmp_path: Path) -> None:
    assert (
        baseline_source_for(
            repo_root=tmp_path,
            artifacts_root=tmp_path,
            manifest=_manifest("baseline_breakout_both_h1_usdjpy_p6_d1_abcdef12"),
            symbol="USDJPY",
        )
        is None
    )


def test_no_definition_or_no_symbol_means_no_baseline_yet(tmp_path: Path) -> None:
    found = _missing(_source(tmp_path / "a"))
    assert found.state is BaselineState.NO_BASELINE
    assert found.key.definition is None and found.key.experiment_name is None
    other = _missing(_source(tmp_path / "b", symbols=["EURJPY"]))
    assert other.state is BaselineState.NO_BASELINE
    assert other.key.experiment_name is not None


def test_a_missing_version_directory_means_no_baseline_yet(tmp_path: Path) -> None:
    found = _missing(_source(tmp_path, symbols=["USDJPY"]))
    assert found.state is BaselineState.NO_BASELINE
    # 基準が別の計算機で実行されても、届けば比べる（D45 第18節）ので、文は「届いていない」と言う。
    assert found.detail == (
        "この実験の成果物の置き場に、鍵の一致する基準の実験が無い（まだ作っていないか、"
        "作っている途中か、届いていない）"
    )


def _with_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest: Any, outcome: Any
) -> BaselineMissing:
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    directory = tmp_path / "out/runs/experiments" / name / "v1"
    directory.mkdir(parents=True)
    # 記録票のファイルがあること（中身は差し替えた読み手が返す）。
    (directory / EXPERIMENT_MANIFEST_FILE).write_text("{}", encoding="utf-8")

    def read_manifest(directory: Path) -> Any:
        if isinstance(manifest, Exception):
            raise manifest
        return manifest

    monkeypatch.setattr(baseline_source, "read_experiment_manifest", read_manifest)
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda directory: outcome)
    return _missing(source)


def _baseline_name(tmp_path: Path) -> str:
    name = _source(tmp_path / "probe", symbols=["USDJPY"]).key.experiment_name
    assert name is not None
    return name


def test_no_outcome_means_in_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = _with_directory(tmp_path, monkeypatch, _manifest(_baseline_name(tmp_path)), None)
    assert found.state is BaselineState.IN_PROGRESS


def test_an_outcome_that_did_not_complete_means_not_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = SimpleNamespace(status=ExperimentStatus.FAILED_POST_RUN_CHECK, search=object())
    found = _with_directory(tmp_path, monkeypatch, _manifest(_baseline_name(tmp_path)), outcome)
    assert found.state is BaselineState.NOT_MADE
    assert "FAILED_POST_RUN_CHECK" in found.detail


def test_a_baseline_without_the_candidate_variant_cannot_be_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D68 §3.3: 基準は必ず両方の組を実行する。候補の組の結果が無い記録は、候補の組の比べを
    「出せない（理由）」にする（例外で止めない）。"""
    path = SimpleNamespace(end=PathEnd.COMPLETED, segments=())
    outcome = _ran(RunVariants(standard=SimpleNamespace(path=path), candidate=None))
    name = _baseline_name(tmp_path)
    monkeypatch.setattr(
        baseline_source, "read_experiment_manifest", lambda directory: _manifest(name)
    )
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda directory: outcome)
    directory = tmp_path / "out/runs/experiments" / name / "v1"
    directory.mkdir(parents=True)
    (directory / EXPERIMENT_MANIFEST_FILE).write_text("{}", encoding="utf-8")
    found = _source(tmp_path, symbols=["USDJPY"]).lookup(Variant.CANDIDATE)
    assert isinstance(found, BaselineMissing)
    assert found.state is BaselineState.UNAVAILABLE
    assert "候補の組の結果が無い" in found.detail
    assert baseline_path_run_ids(directory) == ()


def test_a_manifest_that_does_not_match_the_key_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _manifest(_baseline_name(tmp_path), standard="3" * 64)
    found = _with_directory(tmp_path, monkeypatch, manifest, None)
    assert found.state is BaselineState.UNAVAILABLE


def test_an_unreadable_baseline_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = _with_directory(tmp_path, monkeypatch, KernelValueError("broken"), None)
    assert found.state is BaselineState.UNAVAILABLE


# --- 事前登録の時点の基準の定義の版（D45 §5.2、決定 A3-3 = B。実装 A-3b） ----------------------


def _recorded_source(
    tmp_path: Path, recorded: BaselineDefinitionRef | None
) -> FileSystemBaselineSource:
    found = baseline_source_for(
        repo_root=tmp_path / "repo",
        artifacts_root=tmp_path / "out",
        manifest=_manifest("c_20261218_card"),
        symbol="USDJPY",
        recorded=recorded,
    )
    assert found is not None
    return found


def test_after_the_definition_is_raised_the_recorded_version_is_still_used(
    tmp_path: Path,
) -> None:
    """定義の版が上がった後も、事前登録の時点の版の基準を探す（別の版の基準と混ぜない）。"""
    _write_definition(tmp_path / "repo", "breakout_both_h1", 1, ["USDJPY"])
    _write_definition(tmp_path / "repo", "breakout_both_h1", 2, ["USDJPY"])
    recorded = _recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 1))
    raised = _recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 2))
    assert (recorded.key.definition, recorded.key.definition_version) == ("breakout_both_h1", 1)
    assert recorded.key.experiment_name is not None
    assert "_d1_" in recorded.key.experiment_name
    assert raised.key.experiment_name is not None and "_d2_" in raised.key.experiment_name
    # 事前登録の時点の版の基準の実験だけを探す（新しい版の基準があっても代えない）。
    (tmp_path / "out/runs/experiments" / raised.key.experiment_name / "v1").mkdir(parents=True)
    found = _missing(recorded)
    assert found.state is BaselineState.NO_BASELINE
    assert "鍵の一致する基準の実験が無い" in found.detail


def test_the_recorded_version_is_used_when_its_file_is_gone(tmp_path: Path) -> None:
    """記録の版のファイルが消えても鍵は作れる（通貨は確かめず、基準の実験の有無で決まる）。"""
    _write_definition(tmp_path / "repo", "breakout_both_h1", 2, ["EURJPY"])
    source = _recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 1))
    assert source.key.definition_version == 1
    found = _missing(source)
    assert found.state is BaselineState.NO_BASELINE
    assert "鍵の一致する基準の実験が無い" in found.detail


def test_the_symbol_is_checked_against_the_recorded_version(tmp_path: Path) -> None:
    _write_definition(tmp_path / "repo", "breakout_both_h1", 1, ["EURJPY"])
    _write_definition(tmp_path / "repo", "breakout_both_h1", 2, ["USDJPY", "EURJPY"])
    found = _missing(_recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 1)))
    assert found.state is BaselineState.NO_BASELINE
    assert found.detail == "基準の定義にこの通貨が無い"
    assert found.key.definition_version == 1


def test_an_unreadable_recorded_definition_does_not_raise(tmp_path: Path) -> None:
    directory = tmp_path / "repo/configs/baselines"
    directory.mkdir(parents=True)
    (directory / "breakout_both_h1_v1.yaml").write_text("schema_version: 9\n", encoding="utf-8")
    found = _missing(_recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 1)))
    assert found.state is BaselineState.UNAVAILABLE
    assert "事前登録の時点の基準の定義を読めない" in found.detail
    assert found.key.definition_version == 1


def test_a_reference_with_a_wrong_shape_is_refused() -> None:
    with pytest.raises(ConfigError):
        BaselineDefinitionRef("Breakout", 1)
    with pytest.raises(ConfigError):
        BaselineDefinitionRef("breakout_both_h1", 0)


# --- 記録に版の無い実験（D45 §17.2 の決定 A3b-2 = B・仮置き 9 = B） ----------------------------


def test_no_definition_and_no_record_means_no_baseline_yet(tmp_path: Path) -> None:
    """定義が 1 つも無い × 記録が無い: 今までどおり「基準がまだ無い（基準の定義が無い）」。"""
    found = _missing(_recorded_source(tmp_path, None))
    assert found.state is BaselineState.NO_BASELINE
    assert found.detail == "基準の定義（configs/baselines/）が無い"
    assert found.key.definition is None and found.key.experiment_name is None
    # フォルダはあっても直下に定義のファイルが 1 つも無いときも同じ。
    (tmp_path / "repo/configs/baselines").mkdir(parents=True)
    again = _missing(_recorded_source(tmp_path, None))
    assert again.state is BaselineState.NO_BASELINE


def test_a_definition_without_a_record_is_not_compared(tmp_path: Path) -> None:
    """定義がある × 記録が無い: 比べず「出せない（事前登録の記録に版が無い）」。

    現行の版で代えない。
    """
    _write_definition(tmp_path / "repo", "breakout_both_h1", 1, ["USDJPY"])
    source = _recorded_source(tmp_path, None)
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == NO_RECORDED_VERSION
    assert found.key.definition is None and found.key.experiment_name is None
    # 現行の版の基準の実験があっても探さない。
    current = _recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 1))
    assert current.key.experiment_name is not None
    (tmp_path / "out/runs/experiments" / current.key.experiment_name / "v1").mkdir(parents=True)
    assert _missing(source).detail == NO_RECORDED_VERSION


def test_a_definition_with_a_record_uses_the_recorded_key(tmp_path: Path) -> None:
    """定義がある × 記録がある: 記録の版で鍵を作り、基準の実験を探す。

    基準の実験が無ければ「基準がまだ無い」。
    """
    _write_definition(tmp_path / "repo", "breakout_both_h1", 1, ["USDJPY"])
    source = _recorded_source(tmp_path, BaselineDefinitionRef("breakout_both_h1", 1))
    assert source.key.definition_version == 1
    found = _missing(source)
    assert found.state is BaselineState.NO_BASELINE
    assert "鍵の一致する基準の実験が無い" in found.detail


# --- 記録票の無い版のディレクトリ（AWS の計算機が束縛の記録だけを落とした。D45 第18節） --------

#: 版のディレクトリがあっても記録票のファイルが無いときの文。
NO_MANIFEST_DETAIL = (
    "この実験の成果物の置き場に、鍵の一致する基準の実験の記録票が無い（まだ作っていないか、"
    "別の計算機で走って届いていない）"
)


def _baseline_directory(root: Path, name: str) -> Path:
    directory = root / "runs/experiments" / name / "v1"
    directory.mkdir(parents=True)
    return directory


def test_a_directory_with_only_the_binding_record_means_no_baseline_yet(tmp_path: Path) -> None:
    """AWS の計算機は全実験の束縛の記録だけを落とす。

    記録票が無ければ「読めない」でなく「まだ無い」。
    """
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    binding = _baseline_directory(tmp_path / "out", name) / "search/ledger_execution.json"
    binding.parent.mkdir(parents=True)
    binding.write_text("{}", encoding="utf-8")
    found = _missing(source)
    assert found.state is BaselineState.NO_BASELINE
    assert found.detail == NO_MANIFEST_DETAIL


def test_a_manifest_file_that_cannot_be_read_is_still_unavailable(tmp_path: Path) -> None:
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    directory = _baseline_directory(tmp_path / "out", name)
    (directory / EXPERIMENT_MANIFEST_FILE).write_text("not json", encoding="utf-8")
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == "基準の実験の記録を読めない（KernelValueError）"


# --- 計算機が基準の実験を渡せなかった印（理由のファイル。D45 第18節、人間の決定 2026-12-20） -----


def _not_delivered(directory: Path, text: str) -> None:
    (directory / NOT_DELIVERED_FILE).write_text(text, encoding="utf-8")


def test_the_not_delivered_file_name_is_shared_with_the_compute_agent() -> None:
    assert NOT_DELIVERED_FILE == "baseline_not_delivered.json"


@pytest.mark.parametrize("with_binding", [False, True])
def test_a_reason_file_means_unavailable_with_the_reason(
    tmp_path: Path, with_binding: bool
) -> None:
    """理由のファイルがあれば「出せない（基準の実験を渡せなかった（理由））」。

    束縛の記録だけのディレクトリ（ふだんは「まだ無い」）でも、理由のファイルを先に見る。
    """
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    directory = _baseline_directory(tmp_path / "out", name)
    if with_binding:
        (directory / "search").mkdir()
        (directory / "search/ledger_execution.json").write_text("{}", encoding="utf-8")
    payload = {"schema_version": 1, "experiment": name, "reason": "一覧のダイジェストが違う"}
    _not_delivered(directory, json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == "基準の実験を渡せなかった（一覧のダイジェストが違う）"


def test_a_reason_file_from_the_mac_runner_reads_the_same_way(tmp_path: Path) -> None:
    """Mac のカードの Voyager Research Engine が写しのルートディレクトリに置く理由のファイル
    （同じ形。D45 第18節の仮置き
    A3a-20 = B）も、同じ文で「出せない」になる。理由の文がどちらの道かを自分で言う。"""
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    reason = "Mac のカードに基準の写しを取ってこられなかった: 置き場に届かない"
    payload = {"schema_version": 1, "experiment": name, "reason": reason}
    _not_delivered(
        _baseline_directory(tmp_path / "out", name),
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == f"基準の実験を渡せなかった（{reason}）"
    assert "計算機に" not in found.detail


def test_a_reason_file_is_read_before_the_manifest(tmp_path: Path) -> None:
    """記録票のファイルがあっても、理由のファイルがあればそれを返す（記録票を読まない）。"""
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    directory = _baseline_directory(tmp_path / "out", name)
    (directory / EXPERIMENT_MANIFEST_FILE).write_text("not json", encoding="utf-8")
    _not_delivered(directory, json.dumps({"schema_version": 1, "reason": "準備の枠を超えた"}))
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == "基準の実験を渡せなかった（準備の枠を超えた）"


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"schema_version": 1}),
        json.dumps({"reason": 3}),
        json.dumps({"reason": ""}),
    ],
)
def test_an_unreadable_reason_file_is_still_unavailable(tmp_path: Path, text: str) -> None:
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    _not_delivered(_baseline_directory(tmp_path / "out", name), text)
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == "基準の実験を渡せなかった（理由を読めない）"


def test_a_reason_file_that_is_not_a_file_is_unreadable(tmp_path: Path) -> None:
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    (_baseline_directory(tmp_path / "out", name) / NOT_DELIVERED_FILE).mkdir()
    found = _missing(source)
    assert found.state is BaselineState.UNAVAILABLE
    assert found.detail == "基準の実験を渡せなかった（理由を読めない）"


def test_without_a_reason_file_a_directory_without_manifest_is_still_no_baseline(
    tmp_path: Path,
) -> None:
    """理由のファイルも記録票も無い版のディレクトリは、今までどおり「まだ無い」。"""
    source = _source(tmp_path, symbols=["USDJPY"])
    name = source.key.experiment_name
    assert name is not None
    _baseline_directory(tmp_path / "out", name)
    found = _missing(source)
    assert found.state is BaselineState.NO_BASELINE
    assert found.detail == NO_MANIFEST_DETAIL


# --- 基準のルートディレクトリ（`baseline_root`。D45 第18節） --------------------------------------


def _rooted_source(tmp_path: Path, baseline_root: Path | None) -> FileSystemBaselineSource:
    _write_definition(tmp_path / "repo", "breakout_both_h1", 1, ["USDJPY"])
    found = baseline_source_for(
        repo_root=tmp_path / "repo",
        artifacts_root=tmp_path / "out",
        manifest=_manifest("c_20261218_card"),
        symbol="USDJPY",
        recorded=BaselineDefinitionRef("breakout_both_h1", 1),
        baseline_root=baseline_root,
    )
    assert found is not None
    return found


def _completed_baseline(monkeypatch: pytest.MonkeyPatch, name: str) -> list[Path]:
    """完了した基準の実験の読み手に差し替え、
    比べの材料の経路の run を読むルートディレクトリを記録する。"""
    item = SimpleNamespace(path=object(), selections=())
    outcome = SimpleNamespace(
        status=ExperimentStatus.COMPLETED,
        search=SimpleNamespace(variants=RunVariants(standard=item, candidate=item)),
    )
    roots: list[Path] = []

    def profile(**kwargs: Any) -> object:
        roots.append(kwargs["repository"].root)
        return object()

    monkeypatch.setattr(baseline_source, "read_experiment_manifest", lambda d: _manifest(name))
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda d: outcome)
    monkeypatch.setattr(baseline_source, "read_path_records", lambda d, v: ({}, {}))
    monkeypatch.setattr(baseline_source, "read_trial_metrics", lambda d, v: {})
    monkeypatch.setattr(baseline_source, "path_profile", profile)
    monkeypatch.setattr(baseline_source, "_calendar_of", lambda manifest: None)
    return roots


def test_the_baseline_root_is_searched_instead_of_the_artifacts_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """成果物のルートディレクトリに基準が無く、基準のルートディレクトリにある → 見つかる（経路の run
    も基準のルートディレクトリから読む）。"""
    other = tmp_path / "baseline_copy"
    source = _rooted_source(tmp_path, other)
    name = source.key.experiment_name
    assert name is not None
    (_baseline_directory(other, name) / EXPERIMENT_MANIFEST_FILE).write_text("{}", "utf-8")
    roots = _completed_baseline(monkeypatch, name)
    found = source.lookup(Variant.STANDARD)
    assert isinstance(found, BaselineFound)
    assert roots == [other]


def test_with_a_baseline_root_the_artifacts_root_is_not_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """成果物のルートディレクトリに基準があっても、基準のルートディレクトリに無ければ「基準がまだ無い」（混ぜない）。"""
    plain = _rooted_source(tmp_path, None)
    name = plain.key.experiment_name
    assert name is not None
    (_baseline_directory(tmp_path / "out", name) / EXPERIMENT_MANIFEST_FILE).write_text(
        "{}", "utf-8"
    )
    roots = _completed_baseline(monkeypatch, name)
    # 基準のルートディレクトリを省くと今までどおり成果物のルートディレクトリの下で見つかる。
    assert isinstance(plain.lookup(Variant.STANDARD), BaselineFound)
    assert roots == [tmp_path / "out"]
    found = _missing(_rooted_source(tmp_path, tmp_path / "baseline_copy"))
    assert found.state is BaselineState.NO_BASELINE
    assert "鍵の一致する基準の実験が無い" in found.detail


# --- 比べの材料が読む経路の区間の run（`baseline_path_run_ids`。D45 第18節） ---------------------


def _row(segment: int, trial: int | None) -> Any:
    return SimpleNamespace(segment_index=segment, trial_index=trial)


def _path(end: PathEnd, *rows: Any) -> Any:
    return SimpleNamespace(end=end, segments=rows)


def _search_outcome(paths: dict[Variant, Any], status: ExperimentStatus) -> Any:
    return SimpleNamespace(
        status=status,
        search=SimpleNamespace(
            variants=RunVariants(
                standard=SimpleNamespace(path=paths[Variant.STANDARD]),
                candidate=SimpleNamespace(path=paths[Variant.CANDIDATE]),
            )
        ),
    )


def test_the_path_run_ids_are_the_runs_the_comparison_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """両組の試行のある区間の終端の run を、重複なく昇順で返す。

    試行の無い行・終端の無い区間は除く。
    """
    paths = {
        Variant.STANDARD: _path(PathEnd.COMPLETED, _row(0, 0), _row(1, None), _row(2, 1)),
        Variant.CANDIDATE: _path(PathEnd.COMPLETED, _row(0, 0), _row(1, 2)),
    }
    ends = {
        Variant.STANDARD: {0: "c" * 64, 1: "f" * 64},  # 区間 2 の終端は無い
        Variant.CANDIDATE: {0: "a" * 64, 1: "c" * 64},
    }

    def read_ends(directory: Path, variant: Variant) -> Any:
        return {}, {index: SimpleNamespace(run_id=run) for index, run in ends[variant].items()}

    outcome = _search_outcome(paths, ExperimentStatus.COMPLETED)
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda d: outcome)
    monkeypatch.setattr(baseline_source, "read_path_records", read_ends)
    assert baseline_path_run_ids(tmp_path) == ("a" * 64, "c" * 64)


def test_an_incomplete_path_contributes_no_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """判定できないで終えた組は比べの材料が run を読まないので含めない。"""
    paths = {
        Variant.STANDARD: _path(PathEnd.INCOMPLETE, _row(0, 0)),
        Variant.CANDIDATE: _path(PathEnd.COMPLETED, _row(0, 0)),
    }
    read: list[Variant] = []

    def read_ends(directory: Path, variant: Variant) -> Any:
        read.append(variant)
        return {}, {0: SimpleNamespace(run_id="b" * 64)}

    outcome = _search_outcome(paths, ExperimentStatus.COMPLETED)
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda d: outcome)
    monkeypatch.setattr(baseline_source, "read_path_records", read_ends)
    assert baseline_path_run_ids(tmp_path) == ("b" * 64,)
    assert read == [Variant.CANDIDATE]


@pytest.mark.parametrize(
    "outcome",
    [
        None,
        SimpleNamespace(status=ExperimentStatus.FAILED_POST_RUN_CHECK, search=object()),
        SimpleNamespace(status=ExperimentStatus.COMPLETED, search=None),
    ],
    ids=["no-outcome", "not-completed", "no-search"],
)
def test_no_path_run_ids_without_a_completed_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: Any
) -> None:
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda d: outcome)
    assert baseline_path_run_ids(tmp_path) == ()


def test_the_path_run_ids_of_a_missing_directory_are_empty(tmp_path: Path) -> None:
    assert baseline_path_run_ids(tmp_path / "missing") == ()


def test_an_unreadable_outcome_raises(tmp_path: Path) -> None:
    (tmp_path / "experiment_outcome.json").write_text("not json", encoding="utf-8")
    with pytest.raises(KernelValueError):
        baseline_path_run_ids(tmp_path)


def _ran(variants: RunVariants[Any]) -> Any:
    return SimpleNamespace(
        status=ExperimentStatus.COMPLETED, search=SimpleNamespace(variants=variants)
    )


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (None, False),
        (SimpleNamespace(status=ExperimentStatus.FAILED_POST_RUN_CHECK, search=object()), False),
        (SimpleNamespace(status=ExperimentStatus.COMPLETED, search=None), False),
        (_ran(RunVariants(standard=object(), candidate=object())), True),
        (_ran(RunVariants(standard=object(), candidate=None)), False),
    ],
    ids=["no-outcome", "not-completed", "no-search", "completed", "no-candidate"],
)
def test_baseline_is_complete_follows_the_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: Any, expected: bool
) -> None:
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda d: outcome)
    assert baseline_source.baseline_is_complete(tmp_path) is expected


def test_a_completed_baseline_without_path_runs_is_complete_with_no_run_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """両組の全区間で試行が選ばれなかった基準は、完了していて run の識別子は空（PR #517 の Codex
    1 巡目の指摘: 完了と、写す run の有無を分けて判定する）。"""
    paths = {
        Variant.STANDARD: _path(PathEnd.COMPLETED, _row(0, None)),
        Variant.CANDIDATE: _path(PathEnd.COMPLETED, _row(0, None)),
    }
    outcome = _search_outcome(paths, ExperimentStatus.COMPLETED)
    monkeypatch.setattr(baseline_source, "read_experiment_outcome", lambda d: outcome)
    monkeypatch.setattr(baseline_source, "read_path_records", lambda d, v: ({}, {}))
    assert baseline_source.baseline_is_complete(tmp_path) is True
    assert baseline_path_run_ids(tmp_path) == ()
