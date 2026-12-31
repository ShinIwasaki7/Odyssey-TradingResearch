"""事前登録の生成と作り直し（D25 §3.4・§3.8、決定 172・174）と、生成物の読込と全試行のコンパイルの
テスト（人工のカードで）。

- 生成物はテストの中のリポジトリのルートディレクトリ（`configs/` と研究ポリシーの前提のファイルの
  写し）に書き、`experiment run` と同じ読込（`load_experiment_v2`。照合 C1〜C7・登録簿・前提の
  ファイルの照合を含む）に通し、格子の全試行をコンパイルする。
- 作り直し（`regenerate`。PR 6 の CI の検査 4 の呼び口）は、同じ入力から同じバイト列を出す。
- 改善の版（版 2・3）は、変更の提案と前の版の実行記録（人工）から作る。

snapshot も成績も読まない。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app.composition import trial_strategy
from odyssey_fx.app.config.baselines import BaselineDefinitionRef
from odyssey_fx.app.config.experiment_v2 import ExperimentV2, load_experiment_v2
from odyssey_fx.app.config.loader import load_yaml_mapping
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.search import ChangeKind, enumerate_assignments
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.compiler.compiled import CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from tests.fixtures.hypothesis_cards import (
    card_bytes,
    card_data,
    install_policy_v5,
    run_record,
    with_rationale,
    with_request,
    workspace,
)
from tools.ops.hypothesis_cards.changes import CHANGE_OUT_OF_RULES, CHANGE_PREREG_REJECTED
from tools.ops.hypothesis_cards.generate import (
    FINAL_HOLDOUT_START,
    PreregChecks,
    generate,
    generator_digest,
    header_line,
    prereg_note,
    regenerate,
)
from tools.ops.hypothesis_cards.repo import DictView, DirView, OverlayView, ToolFailure
from tools.ops.hypothesis_cards.screening import check_change, verify_preregistration

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

CARD_ID = "h-20261120-dual-ema"
EXPERIMENT_ID = "c_h20261120_dual_ema_gbpusd"
MEMO = "cd" * 32


def _load(root: Path, relative: str) -> ExperimentV2:
    return load_experiment_v2(
        root / relative,
        repo_root=root,
        registry=INITIAL_CATALOG,
        metric_set_versions=METRIC_SET_VERSIONS,
    )


def _write(root: Path, files: dict[str, bytes]) -> None:
    for path, body in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)


def _compile_all(loaded: ExperimentV2) -> int:
    search = loaded.search
    assert search is not None
    timeframes = {d.ref: d for d in loaded.environment.timeframe_defs.values()}
    assignments = enumerate_assignments(search.plan)
    for assignment in assignments:
        outcome = compile_strategy(
            trial_strategy(loaded.body.strategy, assignment), INITIAL_CATALOG, timeframes
        )
        assert isinstance(outcome, CompileSucceeded), outcome
    return len(assignments)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return workspace(tmp_path)


@pytest.mark.parametrize("symbol", ["GBPUSD", "USDJPY", "AUDJPY", "USDCHF"])
def test_version_1_loads_with_the_policy_checks_and_every_trial_compiles(
    root: Path, symbol: str
) -> None:
    """円の組は換算の snapshot を書かず、それ以外は書く（読込が要否を確かめる）。"""
    raw = card_bytes(card_data(symbol=symbol))
    prereg = generate(DirView(root), card=raw, version=1)
    assert set(prereg.files) == {prereg.strategy_path, prereg.experiment_path}
    _write(root, dict(prereg.files))
    loaded = _load(root, prereg.experiment_path)
    # 登録簿の現行の版（第 7 版。D50 第11節の PR 6）と、その条件の指標を持つ指標集合 v4 を選ぶ。
    assert loaded.policy.version == 7 and loaded.metric_set_version == 4
    assert _compile_all(loaded) == 4
    search = loaded.search
    assert search is not None and search.final_holdout is not None
    assert str(search.final_holdout.interval.start).startswith(FINAL_HOLDOUT_START[:10])
    assert search.lineage is None
    payload = load_yaml_mapping(root / prereg.experiment_path)
    assert ("conversion_snapshots" in payload) is (symbol[3:] != "JPY")
    assert payload["hypothesis"].endswith("は、費用を引いた後も、両組で共通基準を満たす")


def test_the_first_line_is_the_generation_mark(root: Path) -> None:
    raw = card_bytes(card_data())
    prereg = generate(DirView(root), card=raw, version=1)
    expected = "# " + header_line(CARD_ID, hashlib.sha256(raw).hexdigest(), generator_digest())
    for body in prereg.files.values():
        assert body.split(b"\n", 1)[0].decode() == expected
    assert expected.startswith(f"# generated-by: research_runner card={CARD_ID} card_sha256=")


def test_regeneration_is_byte_identical_and_reads_only_the_given_view(root: Path) -> None:
    raw = card_bytes(card_data())
    first = generate(DirView(root), card=raw, version=1).files
    again = regenerate(card=raw, change=None, version=1, head=DirView(root))
    assert again == first
    # 同じファイルを辞書で持つ時点（git のコミットの代わり）からも同じバイト列になる。
    needed = [
        "configs/policies/research/registry.yaml",
        "configs/policies/research/research_policy_v7.yaml",
        "configs/runner/experiment_templates/GBPUSD.yaml",
        # 事前登録の時点の基準の定義（D45 §5.2、実装 A-3b）。
        "configs/baselines/breakout_both_h1_v1.yaml",
    ]
    snapshot = DictView({path: (root / path).read_bytes() for path in needed})
    assert regenerate(card=raw, change=None, version=1, head=snapshot) == first


def test_a_changed_card_byte_changes_the_generated_bytes(root: Path) -> None:
    raw = card_bytes(card_data())
    first = generate(DirView(root), card=raw, version=1).files
    edited = generate(DirView(root), card=raw + b"\n", version=1).files
    assert first.keys() == edited.keys() and first != edited


def test_the_request_of_a_version_2_card_does_not_reach_the_generated_files(root: Path) -> None:
    """版 2 の `request` は生成物に写さない（D30 §3.2）。生成物は、先頭の生成の印の行（カードの
    バイト列の SHA-256 を含む）のほかは、同じ戦略と格子の版 1 のカードとバイト単位で同じ。"""
    version_1 = generate(DirView(root), card=card_bytes(card_data()), version=1)
    raw = card_bytes(with_request(card_data()))
    version_2 = generate(DirView(root), card=raw, version=1)
    assert version_2.card_sha256 == hashlib.sha256(raw).hexdigest()
    assert version_2.files.keys() == version_1.files.keys()
    for path, body in version_2.files.items():
        first, rest = body.split(b"\n", 1)
        assert first.decode() == "# " + header_line(
            CARD_ID, version_2.card_sha256, generator_digest()
        )
        assert rest == version_1.files[path].split(b"\n", 1)[1]
        assert b"request" not in body


@pytest.mark.parametrize("mouth", ["human", "ai"])
def test_the_rationale_of_a_version_3_card_does_not_reach_the_generated_files(
    root: Path, mouth: str
) -> None:
    """版 3 の理由の欄・種類の札（と人間の口の `request`）は生成物に写さない（D47 §3.2）。生成物は、
    先頭の生成の印の行のほかは、同じ戦略と格子の版 1 のカードとバイト単位で同じ。"""
    version_1 = generate(DirView(root), card=card_bytes(card_data(mouth=mouth)), version=1)
    raw = card_bytes(with_rationale(card_data(mouth=mouth)))
    version_3 = generate(DirView(root), card=raw, version=1)
    assert version_3.files.keys() == version_1.files.keys()
    for path, body in version_3.files.items():
        assert body.split(b"\n", 1)[1] == version_1.files[path].split(b"\n", 1)[1]
        assert b"rationale" not in body and b"idea_kind" not in body


def test_policy_version_five_selects_metric_set_four_and_copies_favored_regimes(
    root: Path,
) -> None:
    # 第 6 版・第 7 版の登録（D34 §13.3、D50 第11節の PR 6）の後も第 5 版の形を確かめるため、
    # 作業場の登録簿を版 5 までにする。
    registry = root / "configs/policies/research/registry.yaml"
    lines = registry.read_text(encoding="utf-8").splitlines(keepends=True)
    dropped = ("{id: research_policy, version: 6,", "{id: research_policy, version: 7,")
    kept = [line for line in lines if not any(item in line for item in dropped)]
    assert len(kept) == len(lines) - 2
    registry.write_text("".join(kept), encoding="utf-8")
    install_policy_v5(root)
    data = card_data()
    data["favored_regimes"] = ["UP_HIGH", "UP_LOW"]
    prereg = generate(DirView(root), card=card_bytes(data), version=1)
    _write(root, dict(prereg.files))
    loaded = _load(root, prereg.experiment_path)
    assert (loaded.policy.version, loaded.metric_set_version) == (5, 4)
    assert loaded.search is not None and loaded.search.favored_regimes is not None
    assert [label.value for label in loaded.search.favored_regimes] == ["UP_HIGH", "UP_LOW"]
    assert verify_preregistration(DirView(root), prereg).passed


def test_a_missing_template_is_a_tool_failure(root: Path) -> None:
    (root / "configs/runner/experiment_templates/GBPUSD.yaml").unlink()
    with pytest.raises(ToolFailure):
        generate(DirView(root), card=card_bytes(card_data()), version=1)


def test_the_eight_templates_are_well_formed() -> None:
    from tests.fixtures.hypothesis_cards import REPO_ROOT
    from tools.ops.hypothesis_cards.card import SYMBOLS
    from tools.ops.hypothesis_cards.generate import load_template

    for symbol in sorted(SYMBOLS):
        template = load_template(DirView(REPO_ROOT), symbol)
        assert template.execution_series == f"{symbol}/15m/bid"


# --- 改善の版 -------------------------------------------------------------------------


def _change(from_version: int, kind: str, operations: list[dict[str, Any]]) -> bytes:
    from tools.ops.hypothesis_cards.emit import dump_document

    return dump_document(
        {
            "schema_version": 1,
            "card": CARD_ID,
            "from_version": from_version,
            "decision": "CHANGE",
            "change_kind": kind,
            "operations": operations,
            "reason": "長い側の移動平均を広げると取引の数がどう変わるかを見る",
            "prediction": "取引が減り、横ばいの局面での負けが減る",
            "memo_sha256": MEMO,
        }
    )


def _taken(root: Path, raw: bytes) -> None:
    """版 1 の事前登録と実行記録が main にある状態（カードは taken/）を作る。"""
    prereg = generate(DirView(root), card=raw, version=1)
    files = dict(prereg.files)
    files[f"research/hypotheses/taken/{CARD_ID}.yaml"] = raw
    files[f"research/loops/{CARD_ID}/run_v1.yaml"] = run_record(CARD_ID, EXPERIMENT_ID, 1)
    _write(root, files)


def test_a_parameters_change_makes_only_the_next_experiment(root: Path) -> None:
    raw = card_bytes(card_data())
    _taken(root, raw)
    change = _change(
        1,
        "PARAMETERS",
        [
            {
                "op": "set_axis_values",
                "instance": "slow_ema",
                "parameter": "period",
                "values": [100, 150],
            }
        ],
    )
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.passed, result.problems
    prereg = result.prereg
    assert prereg is not None
    assert set(prereg.files) == {f"configs/experiments/{EXPERIMENT_ID}_v2.yaml"}
    assert prereg.strategy_path == f"configs/strategies/{EXPERIMENT_ID}_v1.yaml"
    _write(root, dict(prereg.files))
    _write(root, {f"research/loops/{CARD_ID}/change_v2.yaml": change})
    loaded = _load(root, prereg.experiment_path)
    search = loaded.search
    assert search is not None and search.lineage is not None
    assert search.lineage.change_kinds == (ChangeKind.PARAMETERS,)
    assert search.lineage.derived_from is not None
    assert search.lineage.derived_from.execution == 1
    assert loaded.values["version"] == 2
    assert _compile_all(loaded) == 4
    head = DirView(root)
    assert regenerate(card=raw, change=change, version=2, head=head) == prereg.files


def test_a_strategy_code_change_bumps_the_strategy_version(root: Path) -> None:
    raw = card_bytes(card_data())
    _taken(root, raw)
    change = _change(
        1,
        "STRATEGY_CODE",
        [
            {
                "op": "set_parameter",
                "instance": "stop_level",
                "parameter": "lookback",
                "value": {"type": "INT", "value": 30},
            }
        ],
    )
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.passed, result.problems
    prereg = result.prereg
    assert prereg is not None
    assert set(prereg.files) == {
        f"configs/strategies/{EXPERIMENT_ID}_v2.yaml",
        f"configs/experiments/{EXPERIMENT_ID}_v2.yaml",
    }
    _write(root, dict(prereg.files))
    loaded = _load(root, prereg.experiment_path)
    assert loaded.body.strategy.version == 2
    assert _compile_all(loaded) == 4


_EXTRA_EMA: dict[str, Any] = {
    "instance_id": "new_ema",
    "component": "ema",
    "component_version": 1,
    "inputs": {"prices": ["market:GBPUSD/1h/bid:CLOSE"]},
    "parameters": {
        "period": {"type": "INT", "value": 30},
        "window_bars": {"type": "INT", "value": 90},
    },
    "triggers": [{"name": "h1", "when": "bar_close", "series": "GBPUSD/1h/bid"}],
}
_ADD_EMA: dict[str, Any] = {"op": "add_component", "component": _EXTRA_EMA}
_USE_NEW_EMA: dict[str, Any] = {
    "op": "rewire_input",
    "instance": "entry_trigger",
    "input": "price",
    "sources": ["output:new_ema.value"],
}


@pytest.mark.parametrize(
    ("operations", "left", "remedy"),
    [
        ([_ADD_EMA], "new_ema", {"op": "remove_component", "instance": "new_ema"}),
        (
            [_ADD_EMA, _USE_NEW_EMA],
            "fast_ema",
            {"op": "remove_component", "instance": "fast_ema"},
        ),
    ],
)
def test_a_change_that_leaves_an_unconnected_component_is_out_of_rules(
    root: Path, operations: list[dict[str, Any]], left: str, remedy: dict[str, Any]
) -> None:
    """足しただけの部品と、つなぎ替えで使わなくなった部品は `CHANGE_OUT_OF_RULES`（検査 5b。D25
    §3.5.1 の 7 の (6)、仮置き 41）。同じ提案で外せば通る。"""
    raw = card_bytes(card_data())
    _taken(root, raw)
    refused = check_change(
        DirView(root), card=raw, change=_change(1, "STRATEGY_CODE", operations), from_version=1
    )
    assert refused.reason == CHANGE_OUT_OF_RULES
    assert refused.problems == (f"使用箇所 {left}（部品 ema）がどこにもつながっていない",)
    fixed = _change(1, "STRATEGY_CODE", [*operations, remedy])
    result = check_change(DirView(root), card=raw, change=fixed, from_version=1)
    assert result.passed, result.problems


@pytest.mark.parametrize(
    "component",
    [
        {"instance_id": "new_ema"},
        {**_EXTRA_EMA, "component": None},
        {**_EXTRA_EMA, "component": ["ema"]},
        {**_EXTRA_EMA, "component_version": "1"},
    ],
)
def test_adding_an_incomplete_component_is_out_of_rules_not_an_error(
    root: Path, component: dict[str, Any]
) -> None:
    """部品の名前や版が欠けた・型の違う追加は、例外でなく部品の検査で落ち、つながりは見ない
    （カードの検査 2 → 5b と同じ順。Codex 2 巡目の指摘）。"""
    raw = card_bytes(card_data())
    _taken(root, raw)
    change = _change(1, "STRATEGY_CODE", [{"op": "add_component", "component": component}])
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.reason == CHANGE_OUT_OF_RULES
    assert len(result.problems) == 1 and "カタログに無い" in result.problems[0]


@pytest.mark.parametrize("inputs", [None, [], "x", {"prices": None}, {"prices": [None]}])
def test_adding_a_component_with_malformed_inputs_is_a_preregistration_rejection(
    root: Path, inputs: object
) -> None:
    """入力の欄の型が違う追加は接続が壊れているので、今までどおり読込の側で落ちる（仮置き 40）。"""
    raw = card_bytes(card_data())
    _taken(root, raw)
    added = {"op": "add_component", "component": {**_EXTRA_EMA, "inputs": inputs}}
    change = _change(1, "STRATEGY_CODE", [added])
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.reason == CHANGE_PREREG_REJECTED


def test_adding_a_component_with_a_misspelled_item_name_is_a_preregistration_rejection(
    root: Path,
) -> None:
    """足す部品の項目の名前の書き間違い（`input`）は、カードの検査と同じく読込の側で落ちる
    （D25 §3.5.1 の 3 の人間の答え A）。"""
    raw = card_bytes(card_data())
    _taken(root, raw)
    added = {key: value for key, value in _EXTRA_EMA.items() if key != "inputs"}
    added["input"] = _EXTRA_EMA["inputs"]
    change = _change(1, "STRATEGY_CODE", [{"op": "add_component", "component": added}])
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.reason == CHANGE_PREREG_REJECTED


def test_a_change_with_broken_wiring_is_still_a_preregistration_rejection(root: Path) -> None:
    """接続が壊れた変更の提案は、つながない部品があっても今までどおり生成・読込の側で落ちる
    （仮置き 40）。"""
    raw = card_bytes(card_data())
    _taken(root, raw)
    broken = {**_USE_NEW_EMA, "sources": ["output:nowhere.value"]}
    change = _change(1, "STRATEGY_CODE", [_ADD_EMA, broken])
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.reason == CHANGE_PREREG_REJECTED


def test_version_three_reads_the_version_two_change_and_record(root: Path) -> None:
    raw = card_bytes(card_data())
    _taken(root, raw)
    first = _change(
        1,
        "PARAMETERS",
        [
            {
                "op": "set_axis_values",
                "instance": "slow_ema",
                "parameter": "period",
                "values": [100, 150],
            }
        ],
    )
    v2 = check_change(DirView(root), card=raw, change=first, from_version=1).prereg
    assert v2 is not None
    _write(root, dict(v2.files))
    _write(
        root,
        {
            f"research/loops/{CARD_ID}/change_v2.yaml": first,
            f"research/loops/{CARD_ID}/run_v2.yaml": run_record(CARD_ID, EXPERIMENT_ID, 2),
        },
    )

    def second_change(values: list[int]) -> bytes:
        return _change(
            2,
            "PARAMETERS",
            [
                {"op": "remove_axis", "instance": "take_profit", "parameter": "reward_risk"},
                {
                    "op": "set_axis_values",
                    "instance": "slow_ema",
                    "parameter": "period",
                    "values": values,
                },
            ],
        )

    # 長い EMA の窓 300 は期間 200 の 2 倍より短いので、コンパイルが拒否する（停止の型）。
    refused = check_change(
        DirView(root), card=raw, change=second_change([100, 150, 200, 250]), from_version=2
    )
    assert refused.reason == CHANGE_PREREG_REJECTED
    second = second_change([60, 80, 100, 150])
    result = check_change(DirView(root), card=raw, change=second, from_version=2)
    assert result.passed, result.problems
    assert result.prereg is not None
    assert set(result.prereg.files) == {f"configs/experiments/{EXPERIMENT_ID}_v3.yaml"}
    assert regenerate(card=raw, change=second, version=3, head=DirView(root)) == result.prereg.files


def test_the_lineage_needs_the_previous_run_record(root: Path) -> None:
    raw = card_bytes(card_data())
    change = _change(
        1,
        "PARAMETERS",
        [
            {
                "op": "set_axis_values",
                "instance": "slow_ema",
                "parameter": "period",
                "values": [100, 150],
            }
        ],
    )
    with pytest.raises(ToolFailure):
        generate(DirView(root), card=raw, version=2, changes={2: change})


# --- 事前登録の注記 -------------------------------------------------------------------


def test_the_preregistration_note_lists_the_hashes(root: Path) -> None:
    raw = card_bytes(card_data())
    prereg = generate(DirView(root), card=raw, version=1)
    note = load_yaml_mapping(
        Path("prereg_v1.yaml"),
        text=prereg_note(prereg, PreregChecks(4, 0, 12, 1024)).decode(),
    )
    assert list(note) == [
        "schema_version",
        "card",
        "version",
        "experiment_id",
        "card_sha256",
        "change_sha256",
        "generator_digest",
        "generated",
        "checks",
    ]
    assert note["card_sha256"] == hashlib.sha256(raw).hexdigest()
    assert note["change_sha256"] is None
    assert {item["path"]: item["sha256"] for item in note["generated"]} == {
        path: hashlib.sha256(body).hexdigest() for path, body in prereg.files.items()
    }
    assert note["checks"]["trial_count"] == 4


def test_verification_reports_a_compile_rejection_without_writing(root: Path) -> None:
    data = card_data()
    data["strategy"]["components"][1]["parameters"]["window_bars"]["value"] = 120
    prereg = generate(DirView(root), card=card_bytes(data), version=1)
    result = verify_preregistration(OverlayView(DirView(root), {}), prereg)
    assert not result.passed
    assert not (root / prereg.experiment_path).exists()


# --- 事前登録の時点の基準の定義の版（D45 §5.2、決定 A3-3 = B。実装 A-3b。D25 §3.8 の注記） ------

_BASELINE = "configs/baselines/breakout_both_h1_v1.yaml"
_BASELINE_BLOCK = b'baseline_definition:\n  definition: "breakout_both_h1"\n  definition_version: '


def _raise_baseline_version(root: Path, version: int) -> None:
    """人工の新しい版の定義（版の数字だけを変えた写し。値と格子はテストに関わらない）。"""
    text = (root / _BASELINE).read_text(encoding="utf-8")
    assert text.count("definition_version: 1\n") == 1
    target = root / f"configs/baselines/breakout_both_h1_v{version}.yaml"
    target.write_text(
        text.replace("definition_version: 1\n", f"definition_version: {version}\n"),
        encoding="utf-8",
    )


def test_the_current_baseline_definition_is_written_and_read_back(root: Path) -> None:
    raw = card_bytes(card_data())
    prereg = generate(DirView(root), card=raw, version=1)
    body = prereg.files[prereg.experiment_path]
    assert body.endswith(_BASELINE_BLOCK + b"1\n")
    _write(root, dict(prereg.files))
    search = _load(root, prereg.experiment_path).search
    assert search is not None
    assert search.baseline_definition == BaselineDefinitionRef("breakout_both_h1", 1)


def test_without_a_baseline_definition_the_key_is_not_written(root: Path) -> None:
    raw = card_bytes(card_data())
    written = generate(DirView(root), card=raw, version=1)
    (root / _BASELINE).unlink()
    plain = generate(DirView(root), card=raw, version=1)
    # 定義が無ければ書かない（ほかのバイト列は同じ。今までの生成物と同じ形）。
    assert (
        plain.files[plain.experiment_path] + _BASELINE_BLOCK + b"1\n"
        == (written.files[written.experiment_path])
    )
    assert plain.files[plain.strategy_path] == written.files[written.strategy_path]


def test_each_version_records_the_definition_current_at_its_own_preregistration(
    root: Path,
) -> None:
    """版 1 の後に定義の版が上がると、改善の版 2 は新しい版を、版 1 の生成物は古い版を持つ。"""
    raw = card_bytes(card_data())
    _taken(root, raw)
    first = (root / f"configs/experiments/{EXPERIMENT_ID}.yaml").read_bytes()
    assert first.endswith(_BASELINE_BLOCK + b"1\n")
    _raise_baseline_version(root, 2)
    change = _change(
        1,
        "PARAMETERS",
        [
            {
                "op": "set_axis_values",
                "instance": "slow_ema",
                "parameter": "period",
                "values": [100, 150],
            }
        ],
    )
    result = check_change(DirView(root), card=raw, change=change, from_version=1)
    assert result.passed, result.problems
    prereg = result.prereg
    assert prereg is not None
    assert prereg.files[prereg.experiment_path].endswith(_BASELINE_BLOCK + b"2\n")
    assert (root / f"configs/experiments/{EXPERIMENT_ID}.yaml").read_bytes() == first


@pytest.mark.parametrize("broken", ["two_names", "wrong_shape", "no_file"])
def test_an_unreadable_baseline_definition_writes_no_key_and_generation_goes_on(
    root: Path, broken: str
) -> None:
    """定義が読めない・名前が 2 つ以上・定義のファイルが 1 つも無い: ツールの失敗にせず、
    項目を書かずに生成を続ける（D45 §17.2 の決定 A3b-5 = B）。

    ほかのバイト列は定義が無いときと同じ。
    """
    raw = card_bytes(card_data())
    written = generate(DirView(root), card=raw, version=1)
    if broken == "no_file":
        (root / _BASELINE).unlink()
    elif broken == "two_names":
        text = (root / _BASELINE).read_text(encoding="utf-8")
        (root / "configs/baselines/other_def_v1.yaml").write_text(
            text.replace('definition: "breakout_both_h1"', 'definition: "other_def"'),
            encoding="utf-8",
        )
    else:
        (root / _BASELINE).write_text("schema_version: 9\n", encoding="utf-8")
    plain = generate(DirView(root), card=raw, version=1)
    body = plain.files[plain.experiment_path]
    assert b"baseline_definition" not in body
    assert body + _BASELINE_BLOCK + b"1\n" == written.files[written.experiment_path]


@pytest.mark.parametrize("failing", ["list", "read"])
def test_a_baseline_definition_that_cannot_be_read_from_the_view_writes_no_key(
    root: Path, failing: str
) -> None:
    """一覧の取得や読み取りが `OSError`（権限が無いなど）でも、項目を書かずに生成を続ける（決定
    A3b-5 = B。Codex の 4 巡目の指摘）。"""
    raw = card_bytes(card_data())
    plain_root = root / "plain"
    plain_root.mkdir()
    base = DirView(root)

    class Failing:
        def read(self, path: str) -> bytes | None:
            if failing == "read" and path.startswith("configs/baselines/"):
                raise PermissionError(path)
            return base.read(path)

        def list(self, prefix: str) -> tuple[str, ...]:
            if failing == "list" and prefix.startswith("configs/baselines"):
                raise PermissionError(prefix)
            return base.list(prefix)

    written = generate(base, card=raw, version=1)
    failed = generate(Failing(), card=raw, version=1)
    body = failed.files[failed.experiment_path]
    assert b"baseline_definition" not in body
    assert body + _BASELINE_BLOCK + b"1\n" == written.files[written.experiment_path]
