"""カードの機械の検査（D25 §3.5）と、改善の変更の提案の検査（D25 §3.9）。

**カード**（段 1 の取り出しの直後と、発想役のカードを仮説カードキューに入れる前。
第3.5節・第5.3節の 5）は、次をこの順に当て、最初の不合格の理由の識別子で棄却する（棄却の型）。

| 順 | 検査 | 理由の識別子 |
|---|---|---|
| 1 | 書式（`card.parse_card`）、同じ識別子のカード・実験・戦略が無い（第3.2節） | `CARD_FORMAT` |
| 2 | 部品がカタログにあり、版が合う | `CARD_COMPONENT_UNKNOWN` |
| 3 | 履歴窓が日足 60 本以下（格子のすべての点で。`history`） | `CARD_HISTORY_TOO_LONG` |
| 4 | 格子が 4〜6 試行（決定 99）、研究ポリシーの試行の上限以下 | `CARD_GRID_SIZE` |
| 5 | 証拠の見込みが `UNLIKELY` でない | `CARD_EVIDENCE_UNLIKELY` |
| 5b | つながらない部品が無い（第3.5.1節） | `CARD_COMPONENT_UNCONNECTED` |
| 6 | 既出の規則と重ならない（`normalize`。通貨の違いは数える。決定 173） | `CARD_DUPLICATE_RULE` |
| 7 | 生成・読込（照合 C1〜C7 を含む）・全試行のコンパイル・複雑さ | `CARD_PREREG_REJECTED` |

- 3 はコンパイルした試行の窓を測る。コンパイルに通らない試行は 3 では測らずに 4〜6 へ進み、7 で
  落ちる（本 PR の仮置き）。
- 7 の「準備の確かめ」（`composition.prepare_search`。snapshot を開く）は Voyager Research Engine
  （PR 8a）が行う。本モジュールは CI と同じく snapshot を読まない範囲（読込とコンパイル）だけを
  確かめる（D25 §3.8）。
- 5b は役割（`roles`）と取引機会を有効に保つ条件（`opportunity_validity.bindings`）の両方から入力を
  遡る（決定 D25-18 = (b)）。説明のページの欄「どの役割からも辿れない部品」
  （`tools/cards/sentences.py`。役割からだけ辿る）とは数え方が違う。
  接続そのものが壊れた戦略には当てず、7 で落とす（仮置き 40）。
  戦略のコンパイラには置かない（第3.5.1節の 4）。
- 6 の相手から外れるのは、取り下げの一覧に載って終わったカードと、その実験の宣言だけ。それも、同じ
  内容の人間の口のカードを調べるときに限る（`withdrawn`。D38 第13節）。
- 型板・研究ポリシー・既存の宣言が読めないなど、カードの中身でない原因は `ToolFailure` を投げる
  （棄却にしない。`TOOL_FAILURE`）。

**変更の提案**（段 6）は `changes.parse_change` の静的な検査の後に操作を当て、(5) 部品・どこにも
つながない部品（5b）・履歴窓・試行 4〜6・既出の規則（同じカードの前の版を除く）を
`CHANGE_OUT_OF_RULES`、生成・読込・コンパイル・複雑さを `CHANGE_PREREG_REJECTED` で
落とす（どれも停止の型。第3.5節の注記）。

**段の一覧**（書式の版 4 のカード。D45 §19）は、カードが 1〜7・5b を通った後に
`build_stages` で当てる。作れない段があってもカードは合格のままで、結果は
`Screening.stages` と版 1 の事前登録の注記に残す。
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.composition import complexity_profiles, trial_strategy
from odyssey_fx.app.config.experiment_v2 import (
    ExperimentV2,
    experiment_v2_from_texts,
)
from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.research_policy import load_research_policy_registry, verify_registered
from odyssey_fx.app.config.strategy_file import load_strategy_file
from odyssey_fx.app.config.strategy_parts import ComponentModel
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.domain.metrics import METRIC_SET_VERSIONS
from odyssey_fx.evaluation.domain.research_policy import (
    check_complexity,
    check_trial_count,
    measure_complexity,
)
from odyssey_fx.evaluation.domain.search import ParameterAssignment, enumerate_assignments
from odyssey_fx.evaluation.domain.status import CheckOutcome
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.compiler.compiled import CompiledStrategy, CompileSucceeded
from odyssey_fx.strategy.compiler.validate import compile_strategy
from odyssey_fx.strategy.declarations.definition import StrategyDefinition
from odyssey_fx.strategy.declarations.refs import RuntimeTarget
from tools.ops.hypothesis_cards.card import Card, CardFormatError, parse_card
from tools.ops.hypothesis_cards.changes import (
    CHANGE_OUT_OF_RULES,
    CHANGE_PREREG_REJECTED,
    Change,
    ChangeRejected,
    LoopState,
    apply_change,
    parse_change,
)
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.frozen import thaw
from tools.ops.hypothesis_cards.generate import (
    Preregistration,
    change_path,
    experiment_path,
    generate,
    select_policy,
    state_at,
)
from tools.ops.hypothesis_cards.history import HISTORY_LIMIT_DAILY_BARS, measure_history
from tools.ops.hypothesis_cards.normalize import NormalizationError, rule_digest
from tools.ops.hypothesis_cards.repo import (
    CARD_PLACES,
    EXPERIMENTS_DIR,
    HYPOTHESES_DIR,
    POLICY_DIR,
    STRATEGIES_DIR,
    RepoView,
    ToolFailure,
)
from tools.ops.hypothesis_cards.stage_format import Stage
from tools.ops.hypothesis_cards.stages import (
    STAGE_BUILD_REJECTED,
    STAGE_COMPONENT_UNCONNECTED,
    STAGE_COMPONENT_UNKNOWN,
    STAGE_HISTORY_TOO_LONG,
    StageDraft,
    StageFile,
    StageResult,
    draft_stages,
    frozen_stages_record,
    parse_stage_file,
    stage_file_path,
)
from tools.ops.hypothesis_cards.withdrawn import Released, released_for

__all__ = [
    "CARD_COMPONENT_UNCONNECTED",
    "CARD_COMPONENT_UNKNOWN",
    "CARD_DUPLICATE_RULE",
    "CARD_EVIDENCE_UNLIKELY",
    "CARD_FORMAT",
    "CARD_GRID_SIZE",
    "CARD_HISTORY_TOO_LONG",
    "CARD_PREREG_REJECTED",
    "GRID_TRIALS",
    "KnownRules",
    "ChangeScreening",
    "Screening",
    "Verification",
    "build_stages",
    "check_change",
    "FrozenStages",
    "frozen_card",
    "frozen_card_stages",
    "rebuild_frozen_stages",
    "known_rule_digests",
    "preregistered_stages",
    "stage_strategy_file",
    "screen_card",
    "verify_preregistration",
]

CARD_FORMAT: Final = "CARD_FORMAT"
CARD_COMPONENT_UNKNOWN: Final = "CARD_COMPONENT_UNKNOWN"
CARD_HISTORY_TOO_LONG: Final = "CARD_HISTORY_TOO_LONG"
CARD_GRID_SIZE: Final = "CARD_GRID_SIZE"
CARD_EVIDENCE_UNLIKELY: Final = "CARD_EVIDENCE_UNLIKELY"
CARD_COMPONENT_UNCONNECTED: Final = "CARD_COMPONENT_UNCONNECTED"
CARD_DUPLICATE_RULE: Final = "CARD_DUPLICATE_RULE"
CARD_PREREG_REJECTED: Final = "CARD_PREREG_REJECTED"
#: 取引機会を有効に保つ条件（`opportunity_validity`）の欄の項目の名前（D04 §10.2）。
_VALIDITY_FIELDS: Final = frozenset({"bindings"})
#: 1 実験の試行の数（決定 99。格子 4〜6）。
GRID_TRIALS: Final = range(4, 7)


# --- 読込と全試行のコンパイル ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Verification:
    """生成物の読込と全試行のコンパイルの結果（`problems` が空なら合格）。"""

    problems: tuple[str, ...]
    trial_count: int = 0
    rejected_count: int = 0
    compiled: tuple[CompiledStrategy, ...] = ()
    loaded: ExperimentV2 | None = field(default=None, compare=False)

    @property
    def passed(self) -> bool:
        return not self.problems


def _read_text(view: RepoView, extra: Mapping[str, bytes], path: str) -> str:
    raw = extra.get(path)
    if raw is None:
        raw = view.read(path)
    if raw is None:
        raise ToolFailure(f"{path} が無い")
    return raw.decode("utf-8")


def _compile_trials(
    strategy: StrategyDefinition, assignments: Sequence[ParameterAssignment], loaded: ExperimentV2
) -> tuple[list[str], list[CompiledStrategy]]:
    """割当ごとにコンパイルし、複雑さを研究ポリシーの上限と比べる（食い違いと、通った試行）。"""
    timeframes = {
        definition.ref: definition for definition in loaded.environment.timeframe_defs.values()
    }
    problems: list[str] = []
    compiled: list[CompiledStrategy] = []
    for index, assignment in enumerate(assignments):
        try:
            outcome = compile_strategy(
                trial_strategy(strategy, assignment), INITIAL_CATALOG, timeframes
            )
        except KernelValueError as exc:
            problems.append(f"試行 {index} の宣言を組み立てられない: {exc}")
            continue
        if not isinstance(outcome, CompileSucceeded):
            problems.append(f"試行 {index} がコンパイルに通らない")
            continue
        profiles, unmeasured, causes = complexity_profiles(outcome.compiled, INITIAL_CATALOG)
        measures = measure_complexity(profiles, unmeasured_outputs=unmeasured)
        result = check_complexity(measures, loaded.policy.limits, unmeasured_causes=causes)
        if result.outcome is not CheckOutcome.PASSED:
            problems.append(f"試行 {index} の複雑さが上限の外（事前検査 P6）")
        compiled.append(outcome.compiled)
    return problems, compiled


def verify_preregistration(view: RepoView, prereg: Preregistration) -> Verification:
    """生成物を書式 v2 の読込に通し、格子の全試行をコンパイルし、複雑さと試行の数を確かめる。

    ファイルに書き出さずに、記録票の本文から組み立て直すときと同じ読込
    （`experiment_v2_from_texts`）を使う。研究ポリシーは版の登録簿とも照合する。前提のファイルの
    実ファイルとの照合と準備の検査（snapshot を開く）は、Voyager Research Engine が実行用の
    worktree で `load_experiment_v2` と `prepare_search` で行う。
    """
    files = prereg.files
    experiment_text = files[prereg.experiment_path].decode("utf-8")
    try:
        payload = load_yaml_mapping(Path(prereg.experiment_path), text=experiment_text)
    except ConfigError as exc:  # pragma: no cover - 生成のツールが読み直して検査済み
        raise ToolFailure(str(exc)) from exc
    environment = payload["environment"]
    policy = select_policy(view)
    texts = {
        "experiment": experiment_text,
        "strategy": _read_text(view, files, prereg.strategy_path),
        "research_policy": _read_text(view, files, policy.path),
        "calendar": _read_text(view, files, environment["calendar"]),
        "timeframes": _read_text(view, files, environment["timeframes"]),
    }
    prefix = environment["symbols"].rstrip("/") + "/"
    symbol_texts = {
        Path(path).stem: _read_text(view, files, path)
        for path in view.list(prefix)
        if path.endswith(".yaml") and "/" not in path[len(prefix) :]
    }
    try:
        loaded = experiment_v2_from_texts(
            texts, symbol_texts, registry=INITIAL_CATALOG, metric_set_versions=METRIC_SET_VERSIONS
        )
    except (ConfigError, KernelValueError) as exc:
        return Verification(problems=(f"読込に通らない: {exc}",))
    registry_path = f"{POLICY_DIR}/registry.yaml"
    try:
        entries = load_research_policy_registry(
            Path(registry_path), text=_read_text(view, files, registry_path)
        )
        verify_registered(loaded.policy, entries, registry_path=Path(registry_path))
    except ConfigError as exc:
        raise ToolFailure(f"研究ポリシーが版の登録簿と合わない: {exc}") from exc
    search = loaded.search
    if search is None:
        return Verification(problems=("探索の実験として読めない",))
    problems: list[str] = []
    limit = loaded.policy.trial_limit
    count = search.plan.trial_count
    if limit is None or check_trial_count(count, limit).outcome is not CheckOutcome.PASSED:
        # 上限を超える格子は列挙もコンパイルもしない（直積を作らない）。
        return Verification(
            problems=("試行の数が研究ポリシーの上限を超える（事前検査 P7）",),
            trial_count=count,
            loaded=loaded,
        )
    assignments = enumerate_assignments(search.plan)
    found, compiled = _compile_trials(loaded.body.strategy, assignments, loaded)
    problems += found
    rejected = len(assignments) - len(compiled)
    return Verification(
        problems=tuple(problems),
        trial_count=len(assignments),
        rejected_count=rejected,
        compiled=tuple(compiled),
        loaded=loaded,
    )


# --- 個々の検査 ------------------------------------------------------------------------


def _in_catalog(name: object, version: object) -> bool:
    """部品の名前と版がカタログにあるか（鍵として成り立たない値は「無い」。例外にしない）。"""
    if not isinstance(name, str) or isinstance(version, bool) or not isinstance(version, int):
        return False
    try:
        return ContractKey(name, version) in INITIAL_CATALOG
    except KernelValueError:
        return False


def _unknown_components(strategy: Mapping[str, Any]) -> list[str]:
    unknown: list[str] = []
    for item in strategy.get("components") or []:
        name = item.get("component") if isinstance(item, Mapping) else None
        version = item.get("component_version") if isinstance(item, Mapping) else None
        if not _in_catalog(name, version):
            unknown.append(f"部品 {name!r} の版 {version!r} がカタログに無い")
    return unknown


def _instance_of(reference: object) -> str:
    """出力の参照 `<instance>.<port>` の使用箇所の名前（参照の形でなければ空文字列）。"""
    if not isinstance(reference, str):
        return ""
    instance, _, port = reference.partition(".")
    return instance if port else ""


def _source_instance(source: object) -> str | None:
    """入力の参照元 1 つが指す使用箇所の名前。

    部品の出力でなければ（市場データ・実行時の文脈）`None`、読込が受けない書き方（接頭辞の
    書き間違いなど。D04 §4.3 の 3 区分の外）なら空文字列。
    """
    if not isinstance(source, str):
        return ""
    kind, _, body = source.partition(":")
    if kind == "output":
        return _instance_of(body)
    if kind == "market" and ":" in body:
        return None
    if kind == "runtime" and body in {target.value for target in RuntimeTarget}:
        return None
    return ""


def _unconnected_components(strategy: Mapping[str, Any]) -> list[str]:
    """検査 5b（第3.5.1節）: どの役割にも、取引機会を有効に保つ条件にもつながらない部品。

    役割と有効に保つ条件の接続元の部品から、部品の入力を接続元へ遡り、着かなかった部品を宣言の順に
    返す。見るのは部品の単位のつながりだけ（仮置き 42）。接続そのものが壊れた戦略（宣言に無い名前を
    指す・接続が輪になる・参照の接頭辞や形の書き間違い）には当てず空を返す。部品か有効に保つ条件の
    欄に知らない項目の名前がある戦略（`inputs` を `input` と書いたなど。第3.5.1節の 3）も同じ。
    そのような戦略は、読込か接続の検査（検査 7）が必ず落とす（仮置き 40）。項目がただ無い・空の
    部品は、本当につながっていないので落とす。
    """
    body = thaw(strategy)
    listed = body["components"]
    if any(item.keys() - ComponentModel.model_fields.keys() for item in listed):
        return []
    if body["opportunity_validity"].keys() - _VALIDITY_FIELDS:
        return []
    components = {
        item["instance_id"]: item for item in listed if isinstance(item.get("instance_id"), str)
    }
    if len(components) != len(listed):
        return []
    wiring: dict[str, set[str]] = {}
    for instance, item in components.items():
        inputs = item.get("inputs", {})
        if not isinstance(inputs, dict):
            return []
        wiring[instance] = {
            name
            for sources in inputs.values()
            for source in (sources if isinstance(sources, list) else [sources])
            if (name := _source_instance(source)) is not None
        }
    bindings = body["opportunity_validity"].get("bindings", [])
    if not isinstance(bindings, list):
        return []
    starts = {_instance_of(role) for role in body["roles"].values() if role is not None}
    starts |= {_instance_of(b.get("source") if isinstance(b, dict) else None) for b in bindings}
    if not starts.union(*wiring.values()) <= components.keys():
        return []
    try:
        TopologicalSorter(wiring).prepare()
    except CycleError:
        return []
    reached: set[str] = set()
    pending = list(starts)
    while pending:
        instance = pending.pop()
        if instance not in reached:
            reached.add(instance)
            pending += wiring[instance]
    return [
        f"使用箇所 {instance}（部品 {item.get('component')}）がどこにもつながっていない"
        for instance, item in components.items()
        if instance not in reached
    ]


def _history_problems(verification: Verification) -> list[str]:
    loaded = verification.loaded
    if loaded is None:
        return []
    timeframes = {
        definition.ref: definition for definition in loaded.environment.timeframe_defs.values()
    }
    problems: list[str] = []
    for compiled in verification.compiled:
        measure = measure_history(compiled, timeframes)
        if measure.unmeasured:
            problems.append(
                f"履歴窓を日足の本数に直せない入力がある（{', '.join(measure.unmeasured)}）"
            )
        elif not measure.within_limit:
            problems.append(f"履歴窓が日足 {HISTORY_LIMIT_DAILY_BARS} 本を超える試行がある")
    return list(dict.fromkeys(problems))


def _count(state: LoopState) -> int:
    count = 1
    for axis in state.axes:
        count *= len(axis.values)
    return count


def _grid_problems(state: LoopState, view: RepoView) -> list[str]:
    count = _count(state)
    problems: list[str] = []
    if count not in GRID_TRIALS:
        problems.append("格子の試行の数が 4〜6 でない（決定 99）")
    limit = select_policy(view).policy.trial_limit
    if limit is not None and count > limit:
        problems.append("格子の試行の数が研究ポリシーの試行の上限を超える")
    return problems


@dataclass(frozen=True, slots=True)
class KnownRules:
    """既出の規則のダイジェスト → 出どころのパスの並びと、照合から外した出どころ（理由つき）。"""

    digests: Mapping[str, tuple[str, ...]]
    skipped: tuple[str, ...]


def known_rule_digests(
    view: RepoView,
    *,
    exclude_card: str | None = None,
    exclude_experiment: str | None = None,
    released: Released | None = None,
) -> KnownRules:
    """既出の規則（第3.5節の 6）。

    `configs/strategies/` の全宣言と、`taken/`・`done/` の全カードの戦略。`exclude_card` の
    カードと、`exclude_experiment` の実験の戦略の宣言（`<識別子>_v<版>.yaml`）は除く（改善の版の
    検査で、同じカードの前の版に当てないため）。`released` の取り下げたカードと、その版 1 と
    同じ規則の宣言も除く（D38 第13節）。

    読めない・正規化できない出どころ（書式で棄却されて `done/` に入ったカードなど）は照合から外し、
    `skipped` に理由を残す。ツールの失敗にしない（D25 §3.5 の `TOOL_FAILURE` はツールと環境の
    失敗だけ。外した出どころは、そもそも実行する宣言にならないので重なりの相手にならない）。
    """
    found: dict[str, list[str]] = {}
    skipped: list[str] = []
    without = released or Released()
    cards = without.cards | ({exclude_card} if exclude_card is not None else set())

    def add(body: object, path: str) -> None:
        if not isinstance(body, Mapping):
            skipped.append(f"{path}: 戦略の宣言が読めない")
            return
        try:
            digest = rule_digest(body)
        except NormalizationError as exc:
            skipped.append(f"{path}: 正規化できない（{exc}）")
            return
        if not without.covers(path, digest):
            found.setdefault(digest, []).append(path)

    for path in view.list(f"{STRATEGIES_DIR}/"):
        if not path.endswith(".yaml"):
            continue
        if exclude_experiment is not None and Path(path).name.startswith(f"{exclude_experiment}_v"):
            continue
        add(_load(view, path, skipped), path)
    for place in ("taken", "done"):
        for path in view.list(f"{HYPOTHESES_DIR}/{place}/"):
            if not path.endswith(".yaml") or path.endswith(".outcome.yaml"):
                continue
            if Path(path).stem in cards:
                continue
            card = _load(view, path, skipped)
            if card is not None:
                add(card.get("strategy"), path)
    return KnownRules(
        digests={digest: tuple(paths) for digest, paths in found.items()},
        skipped=tuple(skipped),
    )


def _load(view: RepoView, path: str, skipped: list[str]) -> dict[str, Any] | None:
    raw = view.read(path)
    if raw is None:  # pragma: no cover - 一覧に出たパス
        raise ToolFailure(f"{path} が無い")
    try:
        return load_yaml_mapping(Path(path), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError):
        skipped.append(f"{path}: YAML として読めない")
        return None


@dataclass(frozen=True, slots=True)
class _Overlap:
    problems: tuple[str, ...]
    own_failure: str | None
    skipped: tuple[str, ...]


def _duplicates(body: Mapping[str, Any], view: RepoView, *, card: Card, own: bool) -> _Overlap:
    """重なりの照合。自分の戦略が正規化できない（配線が壊れている）なら `own_failure` に理由を
    書いて照合しない（検査 7 の読込・コンパイルの不合格として扱う）。`card` は変更を当てる前の
    カード（取り下げたカードと同じ内容かは、版 1 の戦略と格子で見る。D38 第13節）。"""
    try:
        digest = rule_digest(body)
    except NormalizationError as exc:
        return _Overlap((), f"戦略の接続が成り立たない（{exc}）", ())
    released = released_for(view, card)
    known = known_rule_digests(
        view,
        exclude_card=card.card_id if own else None,
        exclude_experiment=card.experiment_id if own else None,
        released=released,
    )
    problems = tuple(f"既出の規則と同じ（{path}）" for path in known.digests.get(digest, ()))
    if released.problem is None:
        return _Overlap(problems, None, known.skipped)
    # 一覧を使えないことは、重なりで落ちたときに理由の並びにも出す（出し直しのカードが、外れる
    # はずの相手に当たったのかを人間が見分けられるように）。
    return _Overlap(
        (*problems, released.problem) if problems else (),
        None,
        (*known.skipped, released.problem),
    )


def _identifier_collisions(card: Card, view: RepoView, path: str | None) -> list[str]:
    problems: list[str] = []
    for place in CARD_PLACES:
        other = f"{HYPOTHESES_DIR}/{place}/{card.card_id}.yaml"
        if other != path and view.read(other) is not None:
            problems.append(f"同じ識別子のカードが既にある（{other}）")
    if view.read(experiment_path(card.experiment_id, 1)) is not None:
        problems.append(
            f"同じ識別子の実験が既にある（{EXPERIMENTS_DIR}/{card.experiment_id}.yaml）"
        )
    if any(
        Path(item).name.startswith(f"{card.experiment_id}_v")
        for item in view.list(f"{STRATEGIES_DIR}/")
    ):
        problems.append("同じ識別子の戦略の宣言が既にある")
    return problems


# --- 段の一覧（D45 §19） ------------------------------------------------------------------


def stage_strategy_file(strategy_id: str, strategy: Mapping[str, Any]) -> bytes:
    """段の戦略を戦略の宣言のファイルの形にしたバイト列（要約値の計算と、実行する時に使う）。"""
    document = {"schema_version": 1, "strategy_id": strategy_id, "version": 1}
    return dump_document(document | thaw(strategy))


def _stage_result(draft: StageDraft, loaded: ExperimentV2) -> StageResult:
    """検査 1〜5（`stages`）を通った段に、部品・つながり・履歴窓・組み立て・複雑さを当てる。"""

    def rejected(reason: str, problems: Sequence[str]) -> StageResult:
        return StageResult(draft.number, draft.name, draft.strategy_id, reason, tuple(problems))

    if draft.reason is not None or draft.strategy is None:
        return rejected(draft.reason or STAGE_BUILD_REJECTED, draft.problems)
    if unknown := _unknown_components(draft.strategy):
        return rejected(STAGE_COMPONENT_UNKNOWN, unknown)
    if unconnected := _unconnected_components(draft.strategy):
        return rejected(STAGE_COMPONENT_UNCONNECTED, unconnected)
    text = stage_strategy_file(draft.strategy_id, draft.strategy).decode("utf-8")
    try:
        definition = load_strategy_file(
            Path(f"{draft.strategy_id}.yaml"),
            INITIAL_CATALOG,
            loaded.environment.timeframe_defs,
            text=text,
        )
    except (ConfigError, KernelValueError) as exc:
        return rejected(STAGE_BUILD_REJECTED, [f"読込に通らない: {exc}"])
    assert loaded.search is not None  # noqa: S101 - 呼び出し側が確かめた
    kept = {axis.instance for axis in draft.axes}
    axes = [axis for axis in loaded.search.plan.axes if axis.instance_id in kept]
    # 先頭の割当は、どの軸も先頭の値（カードの宣言の値）。軸が残らなければ割当は 1 つ（値なし）。
    assignments = [
        ParameterAssignment(
            tuple(
                (axis.instance_id, axis.parameter, value)
                for axis, value in zip(axes, combination, strict=True)
            )
        )
        for combination in itertools.product(*(axis.values for axis in axes))
    ]
    problems, compiled = _compile_trials(definition, assignments, loaded)
    history = _history_problems(Verification((), compiled=tuple(compiled), loaded=loaded))
    if history:
        return rejected(STAGE_HISTORY_TOO_LONG, history)
    if problems:
        return rejected(STAGE_BUILD_REJECTED, problems)
    return StageResult(
        draft.number,
        draft.name,
        draft.strategy_id,
        None,
        digest=compiled[0].strategy_ref.digest.hex,
        dropped_axes=draft.dropped_axes,
        stale_sources=draft.stale_sources,
        confirmation_changed=draft.confirmation_changed,
        strategy=draft.strategy,
        axes=draft.axes,
    )


def build_stages(
    card: Card, stages: Sequence[Stage], verification: Verification
) -> tuple[StageResult, ...]:
    """段の一覧をカードの版 1 の戦略に当て、段ごとの要約値と検査の結果を返す。

    `verification` はカードの版 1 の生成物の読込とコンパイルの結果（通っていなければツールの失敗）。
    """
    loaded = verification.loaded
    if not verification.passed or loaded is None or loaded.search is None:
        raise ToolFailure("カードの版 1 の生成物が読込とコンパイルに通らないので、段を作れない")
    drafts = draft_stages(card.strategy, card.axes, stages, experiment_id=card.experiment_id)
    return tuple(_stage_result(draft, loaded) for draft in drafts)


def _verified(view: RepoView, raw: bytes) -> Verification:
    return verify_preregistration(view, generate(view, card=raw, version=1, changes={}))


def preregistered_stages(view: RepoView, raw: bytes) -> tuple[StageResult, ...] | None:
    """カードの段を作り直す（CI の検査 4。段の一覧の無いカードは `None`）。"""
    card = parse_card(raw)
    return None if card.stages is None else build_stages(card, card.stages, _verified(view, raw))


def frozen_card_stages(view: RepoView, raw: bytes, listed: StageFile) -> tuple[StageResult, ...]:
    """固定済みのカードの段を、別のファイルの一覧から作る（カードの中身が違えばツールの失敗）。"""
    card = parse_card(raw)
    if card.card_id != listed.card_id or hashlib.sha256(raw).hexdigest() != listed.card_sha256:
        raise ToolFailure("段の一覧のファイルの `card`・`card_sha256` がカードと違う")
    if card.stages is not None or card.no_stages_reason is not None:
        raise ToolFailure("段の欄を持つカードに、別のファイルの段の一覧は使わない")
    return build_stages(card, listed.stages, _verified(view, raw))


@dataclass(frozen=True, slots=True)
class FrozenStages:
    """固定済みのカードの段を、別のファイルの一覧から作り直した結果と、要約値の記録の中身。"""

    results: tuple[StageResult, ...]
    record: Mapping[str, Any]


def frozen_card(view: RepoView, card_id: str) -> bytes:
    """固定済み（`taken/`・`done/`）のカードのバイト列（無ければツールの失敗）。"""
    for place in ("taken", "done"):
        if (raw := view.read(f"{HYPOTHESES_DIR}/{place}/{card_id}.yaml")) is not None:
            return raw
    raise ToolFailure(f"固定済みのカード {card_id} が無い")


def rebuild_frozen_stages(view: RepoView, card_id: str) -> FrozenStages:
    """`research/hypotheses/stages/<カード>.yaml` から段を作り直す（D45 §20.2）。"""
    path = stage_file_path(card_id)
    raw = view.read(path)
    if raw is None:
        raise ToolFailure(f"段の一覧のファイルが無い: {path}")
    listed = parse_stage_file(raw, path=Path(path).name)
    results = frozen_card_stages(view, frozen_card(view, card_id), listed)
    return FrozenStages(results, frozen_stages_record(listed, raw, results))


# --- カードの検査 -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Screening:
    """カードの機械の検査の結果。`reason` が `None` なら合格（`prereg` は版 1 の生成物）。"""

    reason: str | None
    problems: tuple[str, ...] = ()
    card: Card | None = None
    prereg: Preregistration | None = None
    verification: Verification | None = None
    #: 重なりの照合から外した出どころと理由（読めない・正規化できない既出の宣言やカード）。
    notes: tuple[str, ...] = ()
    #: 段の検査の結果（段の一覧を持つ合格のカードだけ。作れない段があっても合格のまま）。
    stages: tuple[StageResult, ...] | None = None

    @property
    def passed(self) -> bool:
        return self.reason is None


def screen_card(
    view: RepoView,
    raw: bytes,
    *,
    path: str | None = None,
    allowed_read_paths: Collection[str] | None = None,
    new_card: bool = False,
) -> Screening:
    """第3.5節の検査 1〜5・5b・6・7（準備の検査を除く）を順に当てる。

    `path` はカードの保存先（`research/hypotheses/queue/<カード>.yaml`。ファイル名の検査と、同じ
    識別子の検査で自分を除くのに使う）。`allowed_read_paths` は発想役のエージェント入力用
    ディレクトリの一覧（第5.2節）。`new_card` は新しく足すカードで、書式の版 3 を求める（D47 §3.2。
    `card.parse_card`）。
    """
    try:
        card = parse_card(raw, path=path, allowed_read_paths=allowed_read_paths, new_card=new_card)
    except CardFormatError as exc:
        return Screening(CARD_FORMAT, exc.problems)
    collisions = _identifier_collisions(card, view, path)
    if collisions:
        return Screening(CARD_FORMAT, tuple(collisions), card)
    unknown = _unknown_components(card.strategy)
    if unknown:
        return Screening(CARD_COMPONENT_UNKNOWN, tuple(unknown), card)
    state, _ = state_at(card, 1, {})
    grid = _grid_problems(state, view)
    limit = select_policy(view).policy.trial_limit
    if limit is not None and _count(state) > limit:
        # 研究ポリシーの上限を超える格子は、履歴窓を測るための列挙とコンパイルをせずに 4 で落とす
        # （3 は測れないので不合格にしない。検査 3 と 7 の順の仮置きと同じ扱い）。
        return Screening(CARD_GRID_SIZE, tuple(grid), card)
    prereg = generate(view, card=raw, version=1, changes={})
    verification = verify_preregistration(view, prereg)
    history = _history_problems(verification)
    if history:
        return Screening(CARD_HISTORY_TOO_LONG, tuple(history), card, prereg, verification)
    if grid:
        return Screening(CARD_GRID_SIZE, tuple(grid), card, prereg, verification)
    if card.reaches_floor == "UNLIKELY":
        return Screening(
            CARD_EVIDENCE_UNLIKELY,
            ("証拠の要件に届く見込みが UNLIKELY（仮置き 7）",),
            card,
            prereg,
            verification,
        )
    unconnected = _unconnected_components(card.strategy)
    if unconnected:
        return Screening(CARD_COMPONENT_UNCONNECTED, tuple(unconnected), card, prereg, verification)
    overlap = _duplicates(thaw(card.strategy), view, card=card, own=False)
    notes = overlap.skipped
    if overlap.problems:
        return Screening(CARD_DUPLICATE_RULE, overlap.problems, card, prereg, verification, notes)
    rejected = verification.problems + (
        (overlap.own_failure,) if overlap.own_failure is not None else ()
    )
    if rejected:
        return Screening(CARD_PREREG_REJECTED, rejected, card, prereg, verification, notes)
    stages = None if card.stages is None else build_stages(card, card.stages, verification)
    return Screening(
        None, (), card, replace(prereg, stages=stages), verification, notes, stages=stages
    )


# --- 変更の提案の検査 ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChangeScreening:
    """変更の提案の検査の結果。

    `reason` が `None` なら合格で、`decision` が `CHANGE` なら `prereg` が次の版の生成物、
    `FINISH`・`AMBIGUOUS` なら生成物は無い（Voyager Research Engine が段 7 へ進むか、停止にする）。
    """

    reason: str | None
    problems: tuple[str, ...] = ()
    change: Change | None = None
    prereg: Preregistration | None = None
    verification: Verification | None = None
    #: 重なりの照合から外した出どころと理由（読めない・正規化できない既出の宣言やカード）。
    notes: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.reason is None


def check_change(
    view: RepoView,
    *,
    card: bytes,
    change: bytes,
    from_version: int,
    previous_changes: Mapping[int, bytes] | None = None,
) -> ChangeScreening:
    """版 `from_version` の結果を読んで書いた変更の提案を検査し、通れば次の版を生成する。

    `previous_changes` は版 2〜`from_version` の材料の変更の提案（省くと `view` から読む）。生成は
    `view` の `research/loops/<カード>/run_v<from_version>.yaml`（前の版の実行記録）を系譜に使う。
    """
    parsed_card = parse_card(card)
    try:
        parsed = parse_change(
            change, card_id=parsed_card.card_id, expected_from_version=from_version
        )
    except ChangeRejected as exc:
        return ChangeScreening(exc.reason, exc.problems)
    if parsed.decision != "CHANGE":
        return ChangeScreening(None, (), parsed)
    materials: dict[int, bytes] = (
        dict(previous_changes)
        if previous_changes is not None
        else {
            version: raw
            for version in range(2, from_version + 1)
            if (raw := view.read(change_path(parsed_card.card_id, version))) is not None
        }
    )
    before, _ = state_at(parsed_card, from_version, materials)
    try:
        after = apply_change(before, parsed)
    except ChangeRejected as exc:
        return ChangeScreening(exc.reason, exc.problems, parsed)
    # カードの検査と同じ順: 部品がカタログに無ければ（不完全な部品を含む）、つながりは見ない。
    wiring = _unknown_components(after.strategy) or _unconnected_components(after.strategy)
    static = wiring + _grid_problems(after, view)
    if static:
        return ChangeScreening(CHANGE_OUT_OF_RULES, tuple(static), parsed)
    materials[parsed.to_version] = change
    prereg = generate(view, card=card, version=parsed.to_version, changes=materials)
    verification = verify_preregistration(view, prereg)
    problems = _history_problems(verification)
    overlap = _duplicates(thaw(after.strategy), view, card=parsed_card, own=True)
    problems += overlap.problems
    notes = overlap.skipped
    if problems:
        return ChangeScreening(
            CHANGE_OUT_OF_RULES, tuple(problems), parsed, prereg, verification, notes
        )
    rejected = verification.problems + (
        (overlap.own_failure,) if overlap.own_failure is not None else ()
    )
    if rejected:
        return ChangeScreening(
            CHANGE_PREREG_REJECTED, rejected, parsed, prereg, verification, notes
        )
    return ChangeScreening(None, (), parsed, prereg, verification, notes)
