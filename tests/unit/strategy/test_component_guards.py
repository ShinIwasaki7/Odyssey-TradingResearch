"""すべての部品に当たる共通の守りのテスト（D49 §5.4、決定 D49-P4・通知 6。実装 PR 1）。

部品のカタログの全登録（今ある 30 件と、これから足すもの）を列挙して、次の守りを当てる。
部品を足すと、ここが自動でその部品にも当たる。

- 1 先読みが無い（`test_no_registration_reads_the_future`）: 足 t で切った列・足 t より後を
  書き換えた列・全部の列の 3 通りで、足 t までの出力と状態が完全に同じ。
- 2 既存の版が変わらない・一覧に無い登録を通さない
  （`test_the_pinned_contract_list_matches_the_catalog`）: 契約の指紋の固定の一覧
  （`component_contract_pins.txt`）とカタログが行ごとに一致する。
- 5 形の守り: 説明がある（`test_component_descriptions.py` の R2。全登録に当たる）、NumPy を
  使わない（`test_no_registration_uses_numpy`）、2 回呼んで同じ・10 進数の文脈に依らない
  （`test_every_registration_is_deterministic`）。
- 材料（`test_every_registration_has_a_guard_material`）: 材料の無い登録は落ちる（書き忘れを
  merge まで届かせない）。

守り 3（今ある戦略が変わらない）は `test_existing_strategies_guard.py`、守り 4（ゴールデン）は
`tests/golden/` の今のテストそのもの（`tests/golden/README.md` の注記）。

後半は、守りのテストそのものが効くことの検証（D49 §8 の PR 1 の行）: わざと未来を読む人工の
部品・固定の一覧の行の書き換え・材料の無い登録・呼ぶたびに変わる部品・10 進数の文脈に依る部品・
NumPy を import する部品で、それぞれの守りが落ちること。人工の部品はテストの中だけのもの。
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.common.money import Price, decimal_from_str
from odyssey_fx.strategy.catalog.features import ema
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.inputs import ResolvedInputsView, ResolvedParameterView
from odyssey_fx.strategy.catalog.registry import (
    ComponentOutputs,
    ComponentRegistration,
    ContractKey,
    StatelessImplementation,
)
from odyssey_fx.strategy.declarations.digest import contract_digest
from odyssey_fx.strategy.declarations.specs import (
    BoolValue,
    FloatValue,
    IntValue,
    NumericBounds,
    ParameterType,
    StrValue,
)
from odyssey_fx.strategy.runtime.requests import ResolvedInputs, ValueWindow
from tests.fixtures.git_origin import git, isolate_git
from tests.fixtures.strategy.component_guard import (
    BASE_SERIES,
    CONTRACT_PINS,
    BaseUnreadable,
    ContractPin,
    GuardBar,
    Material,
    contract_pin_problems,
    determinism_problems,
    int_param,
    kept_row_problems,
    load_contract_pins,
    lookahead_problems,
    material_contract_problems,
    material_problems,
    module_closure,
    numpy_imports,
    numpy_problems,
    parse_contract_pins,
    read_base_text,
    rewrite_after,
)
from tests.fixtures.strategy.component_materials import MATERIALS
from tools.ops.research_runner.bundle import catalog_document

#: カタログの全登録（部品の名前と版の順）。部品を足すと、ここに自動で入る。
KEYS: Final = sorted(INITIAL_CATALOG.registrations, key=lambda key: (key.component_id, key.version))

#: リポジトリのルートディレクトリと、そこからの固定の一覧の場所（git で main の一覧を読むため）。
REPO_ROOT: Final = Path(__file__).resolve().parents[3]
CONTRACT_PINS_RELATIVE: Final = CONTRACT_PINS.relative_to(REPO_ROOT).as_posix()


def _registration(key: ContractKey) -> ComponentRegistration:
    registration = INITIAL_CATALOG.get(key)
    assert registration is not None
    return registration


def _material(key: ContractKey) -> Material:
    material = MATERIALS.get(key)
    assert material is not None, (
        f"{key} has no guard material: add one to tests/fixtures/strategy/component_materials.py"
    )
    return material


def _digests() -> dict[ContractKey, str]:
    return {
        key: contract_digest(registration.contract).hex
        for key, registration in INITIAL_CATALOG.registrations.items()
    }


# --- 材料がそろっている -----------------------------------------------------------------


def test_every_registration_has_a_guard_material() -> None:
    """全登録に材料があり、材料が登録の無い鍵を指していない（D49 §5.4 の前文）。"""
    assert material_problems(set(INITIAL_CATALOG.registrations), MATERIALS) == []


def _within(bounds: NumericBounds, value: float) -> bool:
    low, high = bounds.minimum, bounds.maximum
    low_ok = low is None or (value >= low if bounds.minimum_inclusive else value > low)
    high_ok = high is None or (value <= high if bounds.maximum_inclusive else value < high)
    return low_ok and high_ok


#: パラメータの型ごとの値の型。
_VALUE_TYPES: Final = {
    ParameterType.INT: IntValue,
    ParameterType.FLOAT: FloatValue,
    ParameterType.STR: StrValue,
    ParameterType.BOOL: BoolValue,
}


@pytest.mark.parametrize("key", KEYS, ids=str)
def test_every_material_uses_parameters_the_contract_accepts(key: ContractKey) -> None:
    """材料のパラメータは契約のとおり（名前・型・範囲・許す値・パラメータどうしの関係）。

    契約が拒む値で呼んで「先読みが無い」と言っても検証にならないため。
    """
    registration = _registration(key)
    material = _material(key)
    contract = registration.contract
    assert set(material.parameters) == set(contract.parameters)
    for name, spec in contract.parameters.items():
        value = material.parameters[name].value
        assert isinstance(value, _VALUE_TYPES[spec.value_type]), (name, value)
        if spec.allowed_values is not None:
            assert value in spec.allowed_values, (name, value)
        if spec.bounds is not None:
            assert isinstance(value, (IntValue, FloatValue))
            assert _within(spec.bounds, value.value), (name, value)
    constraint = registration.parameter_constraint
    if constraint is not None:
        assert constraint.check(material.parameters), constraint.message


@pytest.mark.parametrize("key", KEYS, ids=str)
def test_every_material_reads_as_the_contract_says(key: ContractKey) -> None:
    """材料の入力が契約の読み方どおり（入力の名前・接続の数・窓の本数・今の足を除く本数）で、
    足 t より後に観測した値を含まない。"""
    assert material_contract_problems(_registration(key), _material(key)) == []


# --- 守り 1: 先読みが無い ---------------------------------------------------------------


@pytest.mark.parametrize("key", KEYS, ids=str)
def test_no_registration_reads_the_future(key: ContractKey) -> None:
    """足 t より後を切っても書き換えても、足 t までの出力と状態が変わらない（D49 §5.4 の 1）。

    足 t は列の最初から最後の 1 本前まで、すべて確かめる。
    """
    assert lookahead_problems(_registration(key), _material(key)) == []


def test_the_rewritten_tail_differs_in_every_bar() -> None:
    """書き換えた足は、どの値も元の足と違う（書き換えが空回りしない）。"""
    rewritten = rewrite_after(BASE_SERIES, 0)
    assert rewritten[0] == BASE_SERIES[0]
    for before, after in zip(BASE_SERIES[1:], rewritten[1:], strict=True):
        for name in ("open", "high", "low", "close"):
            assert getattr(before, name) != getattr(after, name)
        assert after.low.value <= min(after.open.value, after.close.value)
        assert after.high.value >= max(after.open.value, after.close.value)


# --- 守り 2: 契約の指紋の固定の一覧 ------------------------------------------------------


def test_the_pinned_contract_list_matches_the_catalog() -> None:
    """固定の一覧とカタログが一致する（D49 §5.4 の 2）。

    今ある行の指紋が変われば落ちる。カタログにあって一覧に行の無い登録も落ちる（部品を足す
    PR は、同じ PR で一覧の末尾に行を足す）。登録の件数を数えるテストの代わり（通知 6）。
    """
    assert contract_pin_problems(_digests(), load_contract_pins()) == []


def test_the_pinned_contract_list_keeps_every_row_of_main() -> None:
    """固定の一覧の今ある行が、main の一覧から変わっていない（D49 §8.2 の仮置き 1 = B）。

    比べる相手は、CI では取り出したコミットの最初の親（PR を重ねる先の main）、手元では今の作業と
    main（`origin/main`）の分かれ目の一覧。行を足すのは通り、main の行の書き換え・削除は落ちる。
    同じ PR で部品の決まりと一覧の行を両方書き換えると、上の突き合わせは通るが、ここで落ちる。
    main を読めないとき・main に一覧が無いときは、黙って通さずに落ちる。
    """
    base_text = read_base_text(REPO_ROOT, CONTRACT_PINS_RELATIVE)
    base = parse_contract_pins(base_text, f"main:{CONTRACT_PINS_RELATIVE}")
    assert kept_row_problems(base, load_contract_pins()) == []


def test_the_bundle_catalog_lists_every_registration_once() -> None:
    """発想役と図の書き手のエージェント入力用ディレクトリの部品の一覧
    （`catalog/components.json`）に、全登録が 1 行ずつ載る。"""
    document = json.loads(catalog_document())
    rows = [(item["name"], item["version"]) for item in document["components"]]
    assert len(rows) == len(set(rows))
    assert set(rows) == {(key.component_id, key.version) for key in KEYS}


# --- 守り 5: 形の守り -----------------------------------------------------------------


@pytest.mark.parametrize("key", KEYS, ids=str)
def test_every_registration_is_deterministic(key: ContractKey) -> None:
    """同じ入力から 2 回呼んで同じ出力・実行時の 10 進数の文脈に依らない（D49 §5.4 の 5）。"""
    assert determinism_problems(_registration(key), _material(key)) == []


@pytest.mark.parametrize("key", KEYS, ids=str)
def test_no_registration_uses_numpy(key: ContractKey) -> None:
    """実装と、そこから import でたどれる `odyssey_fx` のモジュールが NumPy を使わない。

    D05 §4.1・D49 §5.4 の 5。
    """
    assert numpy_problems(_registration(key)) == []


# --- 守りのテストそのものが効くことの検証（人工の部品） -------------------------------------


def _last_price(inputs: ResolvedInputsView) -> Price:
    (element,) = inputs.by_name["prices"]
    assert isinstance(element, ValueWindow)
    payload = element.samples[-1].payload
    assert isinstance(payload, Price)
    return payload


def _probe(evaluate: object) -> ComponentRegistration:
    """EMA の契約を借りた人工の部品（テストの中だけ。カタログには載らない）。"""
    assert callable(evaluate)
    return ComponentRegistration(
        contract=ema.CONTRACT,
        implementation=StatelessImplementation(evaluate=evaluate),
        implementation_ref=ema.IMPLEMENTATION_REF,
    )


def _echo(
    inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
) -> ComponentOutputs:
    del parameters
    return ComponentOutputs(outputs={"value": _last_price(inputs)})


def test_the_lookahead_guard_catches_inputs_that_include_the_next_bar() -> None:
    """材料（契約の読み方）が次の足まで渡すと、先読みの守りが落ちる。"""
    honest = MATERIALS[ContractKey("ema", 1)]

    def peeking(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
        return honest.inputs_at(series, t + 1 if t + 1 < len(series) else t)

    material = Material(honest.parameters, peeking)
    problems = lookahead_problems(_probe(_echo), material, cuts=(20,))
    assert problems and all("bar 20" in problem or "after 20" in problem for problem in problems)
    assert lookahead_problems(_probe(_echo), honest, cuts=(20,)) == []
    contract_problems = material_contract_problems(_probe(_echo), material)
    assert any("must end at bar" in problem for problem in contract_problems)


def test_the_material_check_catches_a_window_of_the_wrong_length() -> None:
    """契約の本数と違う窓を渡す材料は落ちる。"""
    honest = MATERIALS[ContractKey("ema", 1)]
    short = Material(
        {**honest.parameters, "window_bars": int_param("window_bars", 6)}, honest.inputs_at
    )
    problems = material_contract_problems(_probe(_echo), short)
    assert problems and all("the contract reads 6" in problem for problem in problems)


def test_the_lookahead_guard_catches_a_part_that_reads_past_its_inputs() -> None:
    """渡された入力の外（列の全体）を読む部品は、先読みの守りが落ちる。"""
    seen: dict[str, Sequence[GuardBar]] = {}
    honest = MATERIALS[ContractKey("ema", 1)]

    def remembering(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
        seen["series"] = series
        return honest.inputs_at(series, t)

    def reads_the_last_bar(
        inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
    ) -> ComponentOutputs:
        del inputs, parameters
        return ComponentOutputs(outputs={"value": seen["series"][-1].close})

    problems = lookahead_problems(
        _probe(reads_the_last_bar), Material(honest.parameters, remembering), cuts=(20,)
    )
    assert problems


def test_the_lookahead_guard_rejects_a_material_without_any_output() -> None:
    """1 度も出力の無い材料は、検証にならないので落ちる。"""

    def never(series: Sequence[GuardBar], t: int) -> ResolvedInputs | None:
        del series, t
        return None

    problems = lookahead_problems(_probe(_echo), Material({}, never))
    assert problems == ["the material never produced an output on the full series"]


def test_the_material_guard_catches_a_registration_without_material() -> None:
    probe = ContractKey("guard_probe", 1)
    keys = {*INITIAL_CATALOG.registrations, probe}
    assert material_problems(keys, MATERIALS) == [f"{probe} has no guard material"]
    stale = {**MATERIALS, probe: MATERIALS[ContractKey("ema", 1)]}
    assert material_problems(set(INITIAL_CATALOG.registrations), stale) == [
        f"the guard material for {probe} has no registration"
    ]


def test_the_contract_pin_guard_catches_a_changed_row() -> None:
    pins = load_contract_pins()
    changed = (replace(pins[0], digest="0" * 64), *pins[1:])
    problems = contract_pin_problems(_digests(), changed)
    assert len(problems) == 1 and "changed" in problems[0]


def test_the_contract_pin_guard_catches_a_registration_without_a_row() -> None:
    pins = load_contract_pins()
    problems = contract_pin_problems(_digests(), pins[:-1])
    assert problems == [f"{pins[-1].key} is registered but has no row in the pinned list"]


def test_the_contract_pin_guard_catches_a_removed_registration_and_a_repeated_row() -> None:
    pins = load_contract_pins()
    gone = replace(pins[0], component_id="guard_probe")
    problems = contract_pin_problems(_digests(), (*pins, gone, pins[1]))
    assert any("no longer registered" in problem for problem in problems)
    assert any("pinned twice" in problem for problem in problems)


def test_the_pinned_list_rejects_a_malformed_row(tmp_path: Path) -> None:
    path = tmp_path / "pins.txt"
    path.write_text("# 注記\nema v1 abc\n", encoding="utf-8")
    with pytest.raises(ValueError, match="pins.txt:2"):
        load_contract_pins(path)


def _pins(*rows: tuple[str, int, str]) -> tuple[ContractPin, ...]:
    return tuple(
        ContractPin(number, name, version, digest)
        for number, (name, version, digest) in enumerate(rows, start=1)
    )


def test_the_main_comparison_catches_a_rewritten_row() -> None:
    """main の行の指紋を書き換えると落ちる（同じ PR で部品の決まりと行を両方変えた形）。"""
    base = _pins(("ema", 1, "a" * 64), ("atr", 1, "b" * 64))
    head = _pins(("ema", 1, "c" * 64), ("atr", 1, "b" * 64))
    assert kept_row_problems(base, head) == [
        f"ema@v1: the row of main was rewritten (main {'a' * 64}, now {'c' * 64} at line 1)"
    ]


def test_the_main_comparison_catches_a_removed_row() -> None:
    base = _pins(("ema", 1, "a" * 64), ("atr", 1, "b" * 64))
    head = _pins(("ema", 1, "a" * 64))
    assert kept_row_problems(base, head) == ["atr@v1: the row of main was removed"]


def test_the_main_comparison_lets_rows_be_added_and_reordered() -> None:
    """行を足すのは通る。並びは見ない。"""
    base = _pins(("ema", 1, "a" * 64), ("atr", 1, "b" * 64))
    head = _pins(("atr", 1, "b" * 64), ("ema", 1, "a" * 64), ("sma", 1, "d" * 64))
    assert kept_row_problems(base, head) == []
    assert kept_row_problems((), head) == []


def test_reading_main_stops_when_main_cannot_be_found() -> None:
    """手元で比べる相手が求められないときは、黙って通さずに止める。"""
    with pytest.raises(BaseUnreadable, match="cannot find where HEAD"):
        read_base_text(
            REPO_ROOT,
            CONTRACT_PINS_RELATIVE,
            upstream="origin/no-such-branch-d49",
            environ={},
        )


# --- 比べる相手の main の求め方（人工の git の履歴。CI の取り出しを模す） --------------------

_LIST = "pins.txt"


def _commit(repo: Path, home: Path, text: str, message: str) -> str:
    (repo / _LIST).write_text(text, encoding="utf-8")
    git(repo, "add", _LIST, home=home)
    git(repo, "commit", "--quiet", "--allow-empty", "-m", message, home=home)
    return git(repo, "rev-parse", "HEAD", home=home)


def _pr_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pr_text: str) -> Path:
    """CI が PR で取り出す形を人工の履歴で作る。

    main の先端 M0 に PR のブランチ P を重ねた merge 用のコミットを取り出し、その後に main が M1 へ
    進む（M1 は一覧を変えない）。取り出しは 2 世代（`fetch-depth: 2`）なので、M0 と P は手元に
    あり、M1 は無い。
    """
    home = tmp_path / "home"
    isolate_git(monkeypatch, home)
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "--quiet", home=home)
    git(origin, "symbolic-ref", "HEAD", "refs/heads/main", home=home)
    git(origin, "config", "user.name", "test", home=home)
    git(origin, "config", "user.email", "test@example.invalid", home=home)
    git(origin, "config", "commit.gpgsign", "false", home=home)
    m0 = _commit(origin, home, "ema 1 " + "a" * 64 + "\n", "M0")
    git(origin, "checkout", "--quiet", "-b", "pr", home=home)
    _commit(origin, home, pr_text, "P")
    git(origin, "checkout", "--quiet", "main", home=home)
    git(origin, "merge", "--quiet", "--no-ff", "--no-commit", "pr", home=home)
    git(origin, "commit", "--quiet", "-m", "merge pr into M0", home=home)
    merge = git(origin, "rev-parse", "HEAD", home=home)
    git(origin, "branch", "--quiet", "merged", merge, home=home)
    git(origin, "reset", "--quiet", "--hard", m0, home=home)
    _commit(origin, home, "ema 1 " + "a" * 64 + "\n# main moved on\n", "M1")
    checkout = tmp_path / "checkout"
    git(
        tmp_path,
        "clone",
        "--quiet",
        "--depth=2",
        "--branch",
        "merged",
        f"file://{origin}",
        str(checkout),
        home=home,
    )
    return checkout


def test_ci_compares_with_the_main_the_pr_is_merged_onto_even_after_main_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main が進んだ後でも、CI は PR を重ねた先の main（M0）と比べ、落ちない。"""
    added = "ema 1 " + "a" * 64 + "\nsma 1 " + "d" * 64 + "\n"
    checkout = _pr_checkout(tmp_path, monkeypatch, added)
    ci = {"GITHUB_ACTIONS": "true"}
    text = read_base_text(checkout, _LIST, environ=ci)
    base = parse_contract_pins(text, _LIST)
    head = parse_contract_pins((checkout / _LIST).read_text(encoding="utf-8"), _LIST)
    assert kept_row_problems(base, head) == []
    # 手元の求め方（origin/main との分かれ目）は、浅い取り出しでは求められず、黙って通さない。
    with pytest.raises(BaseUnreadable):
        read_base_text(checkout, _LIST, environ={})


def test_ci_catches_a_rewritten_row_against_the_main_the_pr_is_merged_onto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = _pr_checkout(tmp_path, monkeypatch, "ema 1 " + "c" * 64 + "\n")
    text = read_base_text(checkout, _LIST, environ={"GITHUB_ACTIONS": "true"})
    head = parse_contract_pins((checkout / _LIST).read_text(encoding="utf-8"), _LIST)
    assert kept_row_problems(parse_contract_pins(text, _LIST), head) == [
        f"ema@v1: the row of main was rewritten (main {'a' * 64}, now {'c' * 64} at line 1)"
    ]


def test_reading_main_stops_when_main_has_no_such_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一覧の名前や保存先を変えた PR は、main にその一覧が無いので、比べずに通らず止まる。"""
    checkout = _pr_checkout(tmp_path, monkeypatch, "ema 1 " + "a" * 64 + "\n")
    with pytest.raises(BaseUnreadable, match="main has no such file"):
        read_base_text(checkout, "renamed_pins.txt", environ={"GITHUB_ACTIONS": "true"})


def test_the_determinism_guard_catches_a_part_that_changes_between_calls() -> None:
    calls: list[int] = []

    def counting(
        inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
    ) -> ComponentOutputs:
        del parameters
        calls.append(1)
        bump = decimal_from_str("0.01") * len(calls)
        return ComponentOutputs(outputs={"value": Price(_last_price(inputs).value + bump)})

    problems = determinism_problems(_probe(counting), MATERIALS[ContractKey("ema", 1)])
    assert problems and "second call" in problems[0]


def test_the_determinism_guard_catches_a_part_that_uses_the_ambient_decimal_context() -> None:
    def ambient(
        inputs: ResolvedInputsView, parameters: Mapping[str, ResolvedParameterView]
    ) -> ComponentOutputs:
        del parameters
        third: Decimal = decimal_from_str("1") / decimal_from_str("3")
        return ComponentOutputs(outputs={"value": Price(_last_price(inputs).value + third)})

    problems = determinism_problems(_probe(ambient), MATERIALS[ContractKey("ema", 1)])
    assert problems == [problems[0]] and "decimal context" in problems[0]


def test_numpy_imports_finds_every_form_of_import() -> None:
    source = (
        "import os\n"
        "import numpy as np\n"
        "from numpy.linalg import norm\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import numpy.typing\n"
        "from . import numpy_like\n"
    )
    assert numpy_imports(source) == ["numpy", "numpy.linalg", "numpy.typing"]


def test_the_numpy_guard_catches_a_part_module_that_imports_numpy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実装のモジュールが NumPy を import していれば落ちる。

    NumPy が無い環境でも、ソースを読むだけで分かる。
    """
    (tmp_path / "guard_probe_numpy.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import numpy\n"
        "def evaluate(inputs, parameters):\n"
        "    raise NotImplementedError\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    module = __import__("guard_probe_numpy")
    try:
        problems = numpy_problems(_probe(module.evaluate))
    finally:
        sys.modules.pop("guard_probe_numpy", None)
    assert problems == ["guard_probe_numpy imports numpy"]


def test_the_numpy_guard_follows_the_imports_of_the_part() -> None:
    """守りは実装のモジュールだけでなく、そこから import でたどれるモジュールも読む。"""
    closure = module_closure((ema.evaluate.__module__,))
    assert ema.evaluate.__module__ in closure
    assert "odyssey_fx.common.money" in closure
    assert "odyssey_fx.strategy.catalog.inputs" in closure
