"""基準との比べで、カードの実験の鍵に当たる基準の実験を探す口（D45 §5.2・§7.1、実装 A-3）。

`evaluation.application.baseline_comparison.BaselineSource` を、成果物のルートディレクトリ
（`runs/`）の上で満たす。

- **鍵**（D45 §5.2、仮置き 8 の決定）: 通貨・研究ポリシーの版・研究用 snapshot の組・基準の
  定義の版。カードの実験の記録票（研究ポリシーの版・組ごとの snapshot）と執行の系列の通貨から作る。
  基準の定義の名前と版は、**その版を事前登録した時点の現行の定義**（実験設定の
  `baseline_definition`。記録票の実験設定の本文に残る）から取る（D45 §5.2、決定 A3-3 = B。
  実装 A-3b）。通貨の有無はその版の定義のファイルで確かめる（ファイルが無ければ確かめずに鍵を
  作る。基準の実験の有無で決まる）。`baseline_definition` の無い実験（A-3b より前に事前登録した
  版・生成の時点に定義が無かった版）は、実行の時点に定義が 1 つも無ければ今までどおり「基準がまだ
  無い（基準の定義が無い）」、定義があれば比べを作らず「出せない（事前登録の記録に版が無い）」
  （D45 §17.2 の決定 A3b-2 = B・仮置き 9 = B。現行の版で代えない）。
- **基準の実験の識別子**: 基準の事前登録の生成と同じ形（D45 §15.2 の通知 A2-N1。
  `tools/ops/baselines/prereg.py` の `BaselineKey.experiment_id`。テストが同じ字になることを
  確かめる）。
- **探す場所**: この実験と同じ成果物のルートディレクトリの `experiments/<基準の実験>/v1/`（基準の
  実験は版 1 だけ。通知 A2-N2）。鍵が完全に一致する基準とだけ比べ、別の鍵の基準で代えない
  （D45 §5.2）。`baseline_source_for` に `baseline_root` を渡すと、そのルートディレクトリの下で探す
  （Mac で実行するカードに、Voyager Research Engine が AWS で実行した基準を使い捨ての写しで渡す。
  D45 第18節、2026-12-19 の人間の決定）。
- **状態**（D45 §5.2 の表 2-B の F5）: 版のディレクトリが無い・あっても記録票のファイルが無い
  （AWS の計算機は全実験の束縛の記録だけを落とすので、記録票の無いディレクトリがありうる）→ 基準が
  まだ無い（B0）、結末記録が無い → 作っている途中（B1）、結末が完了でない → 作れない（B3・B4）、
  完了 → 比べる（B2）。
  読めない・記録票が鍵と合わない → 出せない（理由）。どれも例外を投げない（カードを止めない。
  仮置き 15 の決定）。
- **基準の実験を渡せなかった印**（D45 第18節、人間の決定 2026-12-20）: AWS の計算機の係は、
  仕事の書式で渡すはずの基準の実験を渡せなかった（ダイジェストの違い・run の詳細の欠け・保存先の
  失敗・準備の枠の超過・一覧が空）とき、版のディレクトリに理由のファイル
  （`NOT_DELIVERED_FILE`）を置く。Mac で実行するカードの Voyager Research Engine も、AWS で実行した
  基準の写しを決まった回数だけ試しても取ってこられないとき、使い捨ての写しのルートディレクトリに同じ
  形の理由のファイルだけを置いて渡す（D45 第18節の仮置き A3a-20 = B）。あれば記録票を読む前に
  「出せない（基準の実験を渡せなかった（理由））」を返す（「まだ無い」と区別する）。どちらの道かは
  理由の文が自分で言う（計算機の係の理由・Voyager Research Engine の理由）。理由のファイルは
  作業用・使い捨ての写しにだけ置かれ、研究の保存先には上げない。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.baselines import (
    BaselineDefinitionRef,
    load_baseline_definition,
    load_baseline_definition_version,
)
from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_MANIFEST_FILE,
    FileSystemResultRepository,
    experiment_directory,
    read_experiment_manifest,
    read_experiment_outcome,
    read_path_records,
    read_trial_metrics,
)
from odyssey_fx.evaluation.application.baseline_comparison import (
    BaselineFound,
    BaselineMissing,
    path_profile,
)
from odyssey_fx.evaluation.domain.baseline_comparison import (
    BASELINE_EXPERIMENT_PREFIX,
    NO_RECORDED_VERSION,
    BaselineKeyView,
    BaselineState,
)
from odyssey_fx.evaluation.domain.experiment import (
    ROLE_CALENDAR,
    ExperimentManifest,
    ExperimentStatus,
)
from odyssey_fx.evaluation.domain.path import PathEnd
from odyssey_fx.evaluation.domain.variant import Paired, Variant
from odyssey_fx.marketdata.domain.calendar import TradingCalendar

__all__ = [
    "baseline_is_complete",
    "NOT_DELIVERED_FILE",
    "FileSystemBaselineSource",
    "baseline_experiment_name",
    "baseline_path_run_ids",
    "baseline_source_for",
]

#: 基準の実験の版（基準の実験は版 1 だけ。D45 §15.2 の通知 A2-N2）。
BASELINE_VERSION: Final = 1
#: 基準の実験を渡せなかったときに、その版のディレクトリに置く理由のファイルの名前
#: （中身は `{"schema_version": 1, "experiment": <基準の実験>, "reason": <理由>}`。上の説明）。
#: 計算機の係（`tools.cloud.compute_agent.agent`）と Voyager Research Engine
#: （`tools.ops.research_runner.runner`。D45 第18節の仮置き A3a-20 = B）もこの名前を使う。
NOT_DELIVERED_FILE: Final = "baseline_not_delivered.json"
#: 理由のファイルが読めない・形が違うときの理由。
_UNREADABLE_REASON: Final = "理由を読めない"


def _not_delivered_reason(path: Path) -> str:
    """理由のファイルの `reason`（読めない・形が違えば `_UNREADABLE_REASON`）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return _UNREADABLE_REASON
    reason = payload.get("reason") if isinstance(payload, dict) else None
    if not isinstance(reason, str) or not reason:
        return _UNREADABLE_REASON
    return reason


def baseline_experiment_name(
    *,
    definition: str,
    symbol: str,
    policy_version: int,
    definition_version: int,
    standard_snapshot: str,
    candidate_snapshot: str,
) -> str:
    """基準の実験の識別子（通知 A2-N1 と同じ字。8 桁は「標準・改行・候補」の SHA-256 の先頭）。"""
    tag = hashlib.sha256(f"{standard_snapshot}\n{candidate_snapshot}".encode()).hexdigest()[:8]
    return (
        f"{BASELINE_EXPERIMENT_PREFIX}{definition}_{symbol.lower()}"
        f"_p{policy_version}_d{definition_version}_{tag}"
    )


def _calendar_of(manifest: ExperimentManifest) -> TradingCalendar | None:
    try:
        return load_calendar(
            Path("resolved_files[calendar]"), text=manifest.file(ROLE_CALENDAR).text
        )
    except (ConfigError, KernelValueError):
        return None


class FileSystemBaselineSource:
    """成果物のルートディレクトリの上の基準の実験を探す口（`BaselineSource` を構造的に満たす）。

    `problem` は鍵を作る前に分かった「比べられない理由」（定義が無い・定義にこの通貨が無い・定義が
    読めない）。あれば基準の実験を探さずにそれを返す。
    """

    __slots__ = ("_key", "_problem", "_root")

    def __init__(
        self,
        *,
        artifacts_root: Path,
        key: BaselineKeyView,
        problem: tuple[BaselineState, str] | None = None,
    ) -> None:
        self._root = Path(artifacts_root)
        self._key = key
        self._problem = problem

    @property
    def key(self) -> BaselineKeyView:
        return self._key

    def _missing(self, state: BaselineState, detail: str) -> BaselineMissing:
        return BaselineMissing(key=self._key, state=state, detail=detail)

    def lookup(self, variant: Variant) -> BaselineFound | BaselineMissing:
        if self._problem is not None:
            return self._missing(*self._problem)
        name = self._key.experiment_name
        if name is None:  # pragma: no cover - 定義が無いときは problem がある
            return self._missing(BaselineState.NO_BASELINE, "基準の定義が無い")
        directory = experiment_directory(self._root, name, BASELINE_VERSION)
        if not directory.is_dir():
            return self._missing(
                BaselineState.NO_BASELINE,
                "この実験の成果物の置き場に、鍵の一致する基準の実験が無い（まだ作っていないか、"
                "作っている途中か、届いていない）",
            )
        not_delivered = directory / NOT_DELIVERED_FILE
        if not_delivered.exists() or not_delivered.is_symlink():
            return self._missing(
                BaselineState.UNAVAILABLE,
                f"基準の実験を渡せなかった（{_not_delivered_reason(not_delivered)}）",
            )
        manifest_file = directory / EXPERIMENT_MANIFEST_FILE
        if not (manifest_file.exists() or manifest_file.is_symlink()):
            # AWS の計算機は全実験の束縛の記録（`search/ledger_execution.json`）だけを落とすので、
            # 版のディレクトリがあっても記録票が無いことがある。読めないのではなく、まだ無い。
            return self._missing(
                BaselineState.NO_BASELINE,
                "この実験の成果物の置き場に、鍵の一致する基準の実験の記録票が無い（まだ作って"
                "いないか、別の計算機で走って届いていない）",
            )
        try:
            return self._read(directory, variant)
        except (ConfigError, KernelValueError, OSError, ValueError) as exc:
            return self._missing(
                BaselineState.UNAVAILABLE,
                f"基準の実験の記録を読めない（{type(exc).__name__}）",
            )

    def _read(self, directory: Path, variant: Variant) -> BaselineFound | BaselineMissing:
        manifest = read_experiment_manifest(directory)
        key = self._key
        snapshots = manifest.snapshot_id
        if (
            manifest.experiment_name != key.experiment_name
            or manifest.research_policy_ref.version != key.research_policy_version
            or not isinstance(snapshots, Paired)
            or (snapshots.standard.hex, snapshots.candidate.hex)
            != (key.standard_snapshot, key.candidate_snapshot)
        ):
            return self._missing(
                BaselineState.UNAVAILABLE,
                "基準の実験の記録票が鍵（研究ポリシーの版・研究用 snapshot の組）と合わない",
            )
        outcome = read_experiment_outcome(directory)
        if outcome is None:
            return self._missing(
                BaselineState.IN_PROGRESS,
                "基準の実験の結末記録がまだ無い（作っている途中か、途中で止まった）",
            )
        if outcome.status is not ExperimentStatus.COMPLETED or outcome.search is None:
            return self._missing(
                BaselineState.NOT_MADE,
                f"基準の実験の結末が完了でない（{outcome.status.value}）",
            )
        found = outcome.search.variants.of(variant)
        if found is None:
            return self._missing(
                BaselineState.UNAVAILABLE,
                "基準の実験の記録に候補の組の結果が無い（基準は必ず両方の組を走らせる決まり）",
            )
        _, ends = read_path_records(directory, variant)
        profile = path_profile(
            variant=variant,
            summary=found.path,
            ends=ends,
            selections=found.selections,
            metrics=read_trial_metrics(directory, variant),
            repository=FileSystemResultRepository(root=self._root),
            calendar=_calendar_of(manifest),
        )
        return BaselineFound(key=key, git_commit=manifest.git_commit, profile=profile)


def baseline_is_complete(directory: Path) -> bool:
    """基準の実験の版のディレクトリの結末記録が完了で、両組の結果を持つか（D45 第18節。候補の組の
    結果が無い記録は、基準としては完了にしない。D68 §3.3）。

    経路の区間の run が 1 本も無い完了した基準（両組の全区間で試行が選ばれなかったなど）も完了と
    する（比べの材料は run を読まずに作れる。`baseline_path_run_ids` が空でも渡してよい）。
    結末記録が読めないときは読込の例外をそのまま上げる。
    """
    outcome = read_experiment_outcome(directory)
    return (
        outcome is not None
        and outcome.status is ExperimentStatus.COMPLETED
        and outcome.search is not None
        and outcome.search.variants.candidate is not None
    )


def baseline_path_run_ids(directory: Path) -> tuple[str, ...]:
    """基準の実験の版のディレクトリから、比べの材料が読む経路の区間の run の識別子を返す。

    `path_profile` が資産の点と取引（`equity_points`・`segment_trade_facts`）を読む
    `runs/<run_id>/` の run_id を、実行した組について重複なく昇順で返す（Voyager Research Engine が
    AWS で実行した基準の使い捨ての写しを作るときに、写す run を決める。D45 第18節）。

    選び方は比べの材料の取引日の点（`baseline_comparison._days`）と同じにする: 経路が判定できない
    で終えた・区間が無い組は読まないので含めず、区間の行のうち試行の無い行（`trial_index` が
    `None`）は飛ばし、終端の記録の無い区間も含めない（その組は比べで「出せない」になる。写すものは
    無い）。暦が読めない組も `_days` は読まないが、ここは記録票を読まないので含める（余分に写す
    だけ）。

    結末記録が無い・完了でない・探索の部分が無いときは `()`。結末記録・経路の区間の記録が読めない
    ときは読込の例外（`KernelValueError` など）をそのまま上げる。
    """
    outcome = read_experiment_outcome(directory)
    if outcome is None or outcome.status is not ExperimentStatus.COMPLETED:
        return ()
    search = outcome.search
    if search is None:
        return ()
    found: set[str] = set()
    for variant, item in search.variants.items():
        summary = item.path
        if summary.end is PathEnd.INCOMPLETE or not summary.segments:
            continue
        _, ends = read_path_records(directory, variant)
        for row in summary.segments:
            if row.trial_index is None:
                continue
            end = ends.get(row.segment_index)
            if end is not None:
                found.add(str(end.run_id))
    return tuple(sorted(found))


def baseline_source_for(
    *,
    repo_root: Path,
    artifacts_root: Path,
    manifest: ExperimentManifest,
    symbol: str,
    recorded: BaselineDefinitionRef | None = None,
    baseline_root: Path | None = None,
) -> FileSystemBaselineSource | None:
    """カードの実験の基準を探す口。基準の実験そのものには `None`（比べを作らない）。

    鍵の通貨・研究ポリシーの版・snapshot の組は記録票と執行の系列から取る。基準の定義の名前と版は、
    `recorded`（事前登録の時点の定義。実験設定の `baseline_definition`）から取る（D45 §5.2、実装
    A-3b）。`recorded` が無いときは、定義が 1 つも無ければ「基準がまだ無い」、あれば「出せない
    （事前登録の記録に版が無い）」（現行の版で代えない。決定 A3b-2 = B・仮置き 9 = B）。

    `baseline_root` を渡すと、基準の実験（`runs/experiments/<基準>/v1/`）と経路の区間の run
    （`runs/<run_id>/`）を `artifacts_root` ではなくそのルートディレクトリの下で探す
    （Voyager Research Engine が AWS で実行した基準の使い捨ての写しを渡す。D45 第18節）。省くと
    今までどおり `artifacts_root` の下で探す。
    """
    if manifest.experiment_name.startswith(BASELINE_EXPERIMENT_PREFIX):
        return None
    if baseline_root is not None:
        artifacts_root = baseline_root
    snapshots = manifest.snapshot_id
    if not isinstance(snapshots, Paired):  # pragma: no cover - 探索の実験は組の snapshot を持つ
        return None
    policy = manifest.research_policy_ref.version
    standard, candidate = snapshots.standard.hex, snapshots.candidate.hex
    unknown = BaselineKeyView(
        symbol=symbol,
        research_policy_version=policy,
        standard_snapshot=standard,
        candidate_snapshot=candidate,
        definition=None,
        definition_version=None,
        experiment_name=None,
    )
    symbols: frozenset[str] | None
    if recorded is not None:
        # 事前登録の時点の版（D45 §5.2）。その版のファイルが無くても鍵は作れる（基準の実験の
        # 有無で決まる）ので、通貨の有無はファイルがあるときだけ確かめる。
        name, version = recorded.name, recorded.version
        try:
            found = load_baseline_definition_version(repo_root, recorded)
        except (ConfigError, OSError) as exc:
            return FileSystemBaselineSource(
                artifacts_root=artifacts_root,
                key=_key(unknown, name, version),
                problem=(
                    BaselineState.UNAVAILABLE,
                    f"事前登録の時点の基準の定義を読めない（{type(exc).__name__}）",
                ),
            )
        symbols = None if found is None else found.symbols
    else:
        try:
            definition = load_baseline_definition(repo_root)
        except (ConfigError, OSError) as exc:
            return FileSystemBaselineSource(
                artifacts_root=artifacts_root,
                key=unknown,
                problem=(
                    BaselineState.UNAVAILABLE,
                    f"基準の定義を読めない（{type(exc).__name__}）",
                ),
            )
        if definition is None:
            return FileSystemBaselineSource(
                artifacts_root=artifacts_root,
                key=unknown,
                problem=(BaselineState.NO_BASELINE, "基準の定義（configs/baselines/）が無い"),
            )
        # 定義はあるのに事前登録の記録に版が無い（A-3b より前に事前登録した版か、生成の時点に定義が
        # 無かった版）。事前登録の時点の版が分からないので比べない（現行の版で代えない）。
        return FileSystemBaselineSource(
            artifacts_root=artifacts_root,
            key=unknown,
            problem=(BaselineState.UNAVAILABLE, NO_RECORDED_VERSION),
        )
    key = _key(unknown, name, version)
    if symbols is not None and symbol not in symbols:
        return FileSystemBaselineSource(
            artifacts_root=artifacts_root,
            key=key,
            problem=(BaselineState.NO_BASELINE, "基準の定義にこの通貨が無い"),
        )
    return FileSystemBaselineSource(artifacts_root=artifacts_root, key=key)


def _key(unknown: BaselineKeyView, name: str, version: int) -> BaselineKeyView:
    """定義の名前と版の分からない鍵に、名前・版・基準の実験の識別子を入れる。"""
    return BaselineKeyView(
        symbol=unknown.symbol,
        research_policy_version=unknown.research_policy_version,
        standard_snapshot=unknown.standard_snapshot,
        candidate_snapshot=unknown.candidate_snapshot,
        definition=name,
        definition_version=version,
        experiment_name=baseline_experiment_name(
            definition=name,
            symbol=unknown.symbol,
            policy_version=unknown.research_policy_version,
            definition_version=version,
            standard_snapshot=unknown.standard_snapshot,
            candidate_snapshot=unknown.candidate_snapshot,
        ),
    )
