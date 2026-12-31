"""基準の実験の鍵・識別子・保存先と、事前登録の生成・作り直し（D45 §5.2・§7.1・§7.4、実装 A-2）。

**判断を入れず、写す・決まった値を入れるだけ**（カードの事前登録の生成と同じ。D25-1 (a)）。同じ
入力（その時点のリポジトリの基準の定義・研究ポリシー・登録簿・型板）からは同じバイト列が出る。
CI の検査 4（作り直しの一致）は `regenerate_from_note` を呼んで、生成物とバイト単位で比べる。

本 PR の仮置き（問い A2-Q）と決まりに沿った細部（通知 A2-N）（D45 §15.2。番号は PR 本文と同じ）:

- **A2-N1 基準の鍵と識別子**: 鍵は D45 §5.2 の 4 つ（通貨・研究ポリシーの版・研究用 snapshot の組・
  基準の定義の版）に、定義の名前を足した組。実験の識別子は
  `baseline_<定義の名前>_<通貨の小文字>_p<研究ポリシーの版>_d<定義の版>_<snapshot の組の 8 桁>`
  （8 桁は「標準の snapshot の識別子・改行・候補の snapshot の識別子」の SHA-256 の先頭 8 文字）。
  Voyager Research Engine の状態の識別子もこの名前を使う。頭 `baseline_` は基準だけが使う（カードの
  実験の識別子は `c_` で始まる。D25 §3.2）。
- **A2-N2 保存先**: 実験設定は `configs/experiments/<識別子>.yaml`（版 1。カードと同じ保存先）、
  戦略の宣言は基準の定義が指す宣言（PR #485 の 8 本。新しく作らない）、事前登録の注記は
  `research/baselines/<識別子>/prereg.yaml`、数値なしの実行記録は
  `research/baselines/<識別子>/run.yaml`（カードの記録の保存先 `research/loops/` には置かない）。
  run の結果は `runs/experiments/<識別子>/v1/`（カードと同じ形。AWS で実行すれば研究の保存先が
  正本）。
- **A2-N3 最終検証の書き方**: `final_holdout: NONE`（最終検証を予定しない。D45 §7.4・仮置き 13 の
  決定「研究期間だけ」）。Voyager Research Engine は基準の実験を審査の入口に送らない（予約を
  作らない）。
- **A2-Q2 現行の定義**: `configs/baselines/` の定義のファイルのうち、定義の版が最大のもの
  （定義の名前が 2 つ以上あればツールの失敗。設計は 1 つの定義だけを決めている）。定義の
  ファイルが 1 つも無ければ基準を作らない（`None`。今の Voyager Research Engine の動き）。

成績の数値を書かない。値は研究ポリシー・型板・定義から写すだけ。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.card import Axis
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.hypothesis_cards.generate import (
    _comparison_values,
    _metric_set_version,
    experiment_path,
    generator_digest,
    load_template,
    select_policy,
)
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure

__all__ = [
    "BASELINES_DIR",
    "EXPERIMENT_PREFIX",
    "RECORDS_DIR",
    "ROW_KIND_BASELINE",
    "ROW_KIND_NAMES",
    "ROW_KIND_SCREENING",
    "ROW_KIND_STAGE",
    "ROW_KIND_SEARCH",
    "BaselineKey",
    "BaselinePrereg",
    "Definition",
    "baseline_generator_digest",
    "generate_baseline",
    "header_line",
    "is_baseline_experiment",
    "ledger_row_kind",
    "key_for",
    "key_from_note",
    "load_definition",
    "note_path",
    "prereg_note",
    "read_note",
    "regenerate_from_note",
    "run_record",
    "run_record_path",
    "snapshot_tag",
]

#: 基準の定義の保存先（PR #485。D45 §5.1.2 の A1-10）。
BASELINES_DIR: Final = "configs/baselines"
#: 基準の事前登録の注記と数値なしの実行記録の保存先（通知 A2-N2）。
RECORDS_DIR: Final = "research/baselines"
#: 基準の実験の識別子の頭（通知 A2-N1。台帳の行の種類もこの頭で決める。仮置き A2-Q3）。
EXPERIMENT_PREFIX: Final = "baseline_"
#: 実験設定の `hypothesis`（研究の候補ではないことを書く。数値を書かない）。
HYPOTHESIS: Final = (
    "比較の基準の戦略（D45。研究の候補ではなく、同じ通貨のカードと並べて比べるためだけに使う）"
)
_DEFINITION_KEYS: Final = frozenset(
    {"schema_version", "definition", "definition_version", "timeframe", "strategies", "grid"}
)
_NAME: Final = re.compile(r"[a-z][a-z0-9_]*")
_FILE: Final = re.compile(r"(?P<name>[a-z][a-z0-9_]*)_v(?P<version>[1-9][0-9]*)\.yaml")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MODULE: Final = Path(__file__).resolve()
_POLICY_ID: Final = "research_policy"


# --- 保存先 -------------------------------------------------------------------------


def note_path(experiment_id: str) -> str:
    """事前登録の注記の保存先（通知 A2-N2）。"""
    return f"{RECORDS_DIR}/{experiment_id}/prereg.yaml"


def run_record_path(experiment_id: str) -> str:
    """数値なしの実行記録の保存先（通知 A2-N2）。"""
    return f"{RECORDS_DIR}/{experiment_id}/run.yaml"


def is_baseline_experiment(name: str) -> bool:
    """実験（か戦略）の識別子が基準のものか（頭 `baseline_`。通知 A2-N1・A2-Q3）。"""
    return name.startswith(EXPERIMENT_PREFIX)


# --- 試行台帳の行の種類（決定 D45-9、仮置き A2-Q3。D46 の S-9 と形をそろえる） ------------

#: 台帳の行の種類（表示の名前）。今の探索の実験の行・比較の基準の行・事前スクリーニング（D46）の
#: 行・段の比較（D45 第20.6節）の行。
ROW_KIND_SEARCH: Final = "探索"
ROW_KIND_BASELINE: Final = "基準"
ROW_KIND_SCREENING: Final = "事前スクリーニング"
ROW_KIND_STAGE: Final = "段の比較"
#: 形式の版 3 以上の行の種類の欄 `kind` の値と表示の名前（`evaluation.domain.search.LedgerRowKind`
#: の値の写し。テストが同じことを確かめる）。
ROW_KIND_NAMES: Final[Mapping[str, str]] = {
    "SEARCH": ROW_KIND_SEARCH,
    "BASELINE": ROW_KIND_BASELINE,
    "SCREENING": ROW_KIND_SCREENING,
    "STAGE": ROW_KIND_STAGE,
}


def ledger_row_kind(row: Mapping[str, Any]) -> str:
    """試行台帳の 1 行（`{entry, prev, digest}` か `entry` そのもの）の種類（仮置き A2-Q3）。

    形式の版 3 以上の行は種類の欄 `kind` を読む（人間の決定 2026-12-24。D46 の決定 D46-R1）。もう
    書いてある形式の版 2 の行は、実験の識別子（`experiment_name`）か戦略の識別子（`strategy_id`）
    の予約した頭で決める（基準は `baseline_`。決定 D46-R7）。

    累計の表示（同じ検証区間と重なる実行の数と試行の数。D09 §10.10）は種類によらず数え、カードの
    割り引きの試行の数（その実験の試行だけ）には、別の実験である基準の行は初めから入らない
    （決定 D45-9）。
    """
    entry = row.get("entry")
    body = entry if isinstance(entry, Mapping) else row
    kind = body.get("kind")
    if isinstance(kind, str) and kind in ROW_KIND_NAMES:
        return ROW_KIND_NAMES[kind]
    names = (body.get("experiment_name"), body.get("strategy_id"))
    if any(isinstance(name, str) and is_baseline_experiment(name) for name in names):
        return ROW_KIND_BASELINE
    return ROW_KIND_SEARCH


# --- 定義 -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Definition:
    """現行の基準の定義（`configs/baselines/<名前>_v<版>.yaml`）。"""

    name: str
    version: int
    path: str
    sha256: str
    timeframe: str
    strategies: Mapping[str, str]
    axes: tuple[Axis, ...]


def _read_mapping(view: RepoView, path: str) -> tuple[bytes, dict[str, Any]]:
    raw = view.read(path)
    if raw is None:
        raise ToolFailure(f"{path} が無い")
    try:
        return raw, load_yaml_mapping(Path(path), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{path} を読めない: {exc}") from exc


def _definition(view: RepoView, path: str) -> Definition:
    raw, data = _read_mapping(view, path)
    name, version = data.get("definition"), data.get("definition_version")
    strategies, grid = data.get("strategies"), data.get("grid")
    axes_raw = grid.get("axes") if isinstance(grid, dict) else None
    matched = _FILE.fullmatch(path.rsplit("/", 1)[-1])
    if (
        set(data) != _DEFINITION_KEYS
        or data["schema_version"] != 1
        or not isinstance(name, str)
        or not _NAME.fullmatch(name)
        or isinstance(version, bool)
        or not isinstance(version, int)
        or matched is None
        or (matched["name"], int(matched["version"])) != (name, version)
        or not isinstance(data["timeframe"], str)
        or not isinstance(strategies, dict)
        or not strategies
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in strategies.items())
        or not isinstance(axes_raw, list)
        or not axes_raw
    ):
        raise ToolFailure(f"{path}: 基準の定義の形でない（D45 §5.1.2 の A1-10）")
    axes: list[Axis] = []
    for item in axes_raw:
        values = item.get("values") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or set(item) != {"instance", "parameter", "values"}
            or not isinstance(item["instance"], str)
            or not isinstance(item["parameter"], str)
            or not isinstance(values, list)
            or not values
        ):
            raise ToolFailure(f"{path}: 格子の軸の形でない")
        axes.append(Axis(item["instance"], item["parameter"], tuple(values)))
    return Definition(
        name=name,
        version=version,
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        timeframe=data["timeframe"],
        strategies=MappingProxyType(dict(strategies)),
        axes=tuple(axes),
    )


def load_definition(view: RepoView) -> Definition | None:
    """現行の基準の定義（仮置き A2-Q2）。定義のファイルが無ければ `None`（基準を作らない）。"""
    paths = [
        path
        for path in view.list(f"{BASELINES_DIR}/")
        if path.endswith(".yaml") and "/" not in path[len(BASELINES_DIR) + 1 :]
    ]
    if not paths:
        return None
    found = [_definition(view, path) for path in sorted(paths)]
    names = {item.name for item in found}
    if len(names) != 1:
        raise ToolFailure(
            f"{BASELINES_DIR}/ に基準の定義の名前が 2 つ以上ある（{', '.join(sorted(names))}）。"
            "どれを使うかは設計で決まっていない"
        )
    return max(found, key=lambda item: item.version)


# --- 鍵と識別子 -------------------------------------------------------------------------


def snapshot_tag(standard: str, candidate: str) -> str:
    """研究用 snapshot の組の短い印（標準・改行・候補の SHA-256 の先頭 8 文字。通知 A2-N1）。"""
    return hashlib.sha256(f"{standard}\n{candidate}".encode()).hexdigest()[:8]


@dataclass(frozen=True, slots=True)
class BaselineKey:
    """基準の鍵（D45 §5.2、仮置き 8 の決定。通知 A2-N1 で定義の名前を足した）。"""

    symbol: str
    policy_version: int
    standard_snapshot: str
    candidate_snapshot: str
    definition: str
    definition_version: int

    @property
    def experiment_id(self) -> str:
        tag = snapshot_tag(self.standard_snapshot, self.candidate_snapshot)
        return (
            f"{EXPERIMENT_PREFIX}{self.definition}_{self.symbol.lower()}"
            f"_p{self.policy_version}_d{self.definition_version}_{tag}"
        )

    def as_mapping(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "research_policy_version": self.policy_version,
            "snapshots": {
                "standard": self.standard_snapshot,
                "candidate": self.candidate_snapshot,
            },
            "definition": self.definition,
            "definition_version": self.definition_version,
        }


def key_for(view: RepoView, symbol: str) -> BaselineKey | None:
    """その通貨の、いまの鍵（定義が無い・定義にその通貨が無ければ `None`）。"""
    definition = load_definition(view)
    if definition is None or symbol not in definition.strategies:
        return None
    choice = select_policy(view)
    snapshots = _comparison_values(choice, symbol)["snapshots"]
    return BaselineKey(
        symbol=symbol,
        policy_version=choice.version,
        standard_snapshot=str(snapshots["standard"]),
        candidate_snapshot=str(snapshots["candidate"]),
        definition=definition.name,
        definition_version=definition.version,
    )


def key_from_note(note: Mapping[str, Any]) -> BaselineKey:
    """事前登録の注記の `key` から鍵を読む（形が違えば `ToolFailure`）。"""
    key = note.get("key")
    snapshots = key.get("snapshots") if isinstance(key, Mapping) else None
    if (
        not isinstance(key, Mapping)
        or set(key)
        != {"symbol", "research_policy_version", "snapshots", "definition", "definition_version"}
        or not isinstance(snapshots, Mapping)
        or set(snapshots) != {"standard", "candidate"}
        or not all(isinstance(value, str) for value in snapshots.values())
        or not isinstance(key["symbol"], str)
        or not isinstance(key["definition"], str)
        or any(
            isinstance(key[name], bool) or not isinstance(key[name], int)
            for name in ("research_policy_version", "definition_version")
        )
    ):
        raise ToolFailure("事前登録の注記の `key` が基準の鍵の形でない")
    return BaselineKey(
        symbol=key["symbol"],
        policy_version=key["research_policy_version"],
        standard_snapshot=snapshots["standard"],
        candidate_snapshot=snapshots["candidate"],
        definition=key["definition"],
        definition_version=key["definition_version"],
    )


# --- 生成 ------------------------------------------------------------------------------


def baseline_generator_digest() -> str:
    """基準の生成のツールのダイジェスト（カードの生成のツールのダイジェストと、このファイルの
    SHA-256 の組の SHA-256）。ツールを直すと値が変わる（過去の生成物は作り直さない）。"""
    own = hashlib.sha256(_MODULE.read_bytes()).hexdigest()
    return hashlib.sha256(f"{generator_digest()}\n{own}\n".encode()).hexdigest()


def header_line(experiment_id: str, definition_sha256: str, generator: str) -> str:
    """生成物の先頭の生成の印（`# ` を除いた形。CI の検査 4 と同じ字面）。"""
    return (
        f"generated-by: research_runner baseline={experiment_id}"
        f" definition_sha256={definition_sha256} generator={generator}"
    )


@dataclass(frozen=True, slots=True)
class BaselinePrereg:
    """基準の実験の事前登録の生成の結果。`files` は足す生成物（実験設定だけ）。"""

    key: BaselineKey
    experiment_id: str
    experiment_path: str
    strategy_path: str
    strategy_sha256: str
    definition_path: str
    definition_sha256: str
    generator_digest: str
    trial_count: int
    files: Mapping[str, bytes]


def generate_baseline(view: RepoView, key: BaselineKey) -> BaselinePrereg:
    """鍵の基準の実験設定を作る（いまの定義・研究ポリシー・snapshot が鍵と違えばツールの失敗）。"""
    definition = load_definition(view)
    if definition is None:
        raise ToolFailure(f"{BASELINES_DIR}/ に基準の定義が無い")
    current = key_for(view, key.symbol)
    if current != key:
        raise ToolFailure(
            "いまの基準の定義・研究ポリシー・研究用 snapshot が、基準の鍵と違う"
            "（別の鍵の基準になる）"
        )
    strategy_file = definition.strategies[key.symbol]
    strategy_raw, strategy = _read_mapping(view, strategy_file)
    strategy_id = strategy.get("strategy_id")
    if not isinstance(strategy_id, str) or not is_baseline_experiment(strategy_id):
        raise ToolFailure(
            f"{strategy_file}: 基準の戦略の識別子が `{EXPERIMENT_PREFIX}` で始まらない"
        )
    template = load_template(view, key.symbol)
    choice = select_policy(view)
    values = _comparison_values(choice, key.symbol)
    experiment_id = key.experiment_id
    data: dict[str, Any] = {"schema_version": 2, "id": experiment_id, "version": 1}
    data["hypothesis"] = HYPOTHESIS
    data["research_policy"] = {"id": _POLICY_ID, "version": choice.version}
    data["strategy"] = strategy_file
    data["environment"] = dict(template.environment)
    data["snapshots"] = values["snapshots"]
    # 決済通貨が口座通貨と違う実験だけが換算の snapshot を書く（カードの生成と同じ）。
    if key.symbol[3:] != values["account_currency"]:
        data["conversion_snapshots"] = values["conversion_snapshots"]
    if values["swap_table"] is not None:
        data["swap_table"] = values["swap_table"]
    # 幅の表の版（第 7 版以降。カードの生成と同じ。D50 の実装 PR 3）。
    if values["spread_table"] is not None:
        data["spread_table"] = values["spread_table"]
    data["execution_series"] = template.execution_series
    data["resolution_hierarchy"] = list(template.resolution_hierarchy)
    data["seed"] = template.seed
    data["account"] = {
        "account_id": template.account_id,
        "currency": values["account_currency"],
        "initial_balance": values["initial_balance"],
    }
    data["risk_policy"] = values["risk_policy"]
    data["execution_policy"] = {
        "entry_delay_bars": values["entry_delay_bars"],
        "entry_valid_for": template.execution_policy["entry_valid_for"],
        "close_valid_for": template.execution_policy["close_valid_for"],
        "adverse_fill_limits": {key.symbol: values["adverse_fill_limit"]},
        "reference_quote_source": template.execution_policy["reference_quote_source"],
    }
    data["cost_model"] = values["cost_model"]
    data["conversion_policy"] = values["conversion_policy"]
    data["evaluation"] = {"metric_set_version": _metric_set_version(choice.policy)}
    trials = 1
    for axis in definition.axes:
        trials *= len(axis.values)
    data["search_plan"] = {
        "kind": "GRID",
        "max_trials": trials,
        "axes": [axis.as_mapping() for axis in definition.axes],
    }
    data["split"] = "STANDARD"
    # 最終検証を予定しない（通知 A2-N3。D45 §7.4）。
    data["final_holdout"] = "NONE"
    generator = baseline_generator_digest()
    comments = [
        header_line(experiment_id, definition.sha256, generator),
        f"研究の実行器が基準の定義 {definition.path} から生成した比較の基準の実験設定"
        "（D45 §5.2。研究の候補ではない）。",
        "手で直さない（CI が定義から作り直してバイト単位で一致を確かめる）。",
        "成績の数値を書かない。",
    ]
    document = dump_document(data, comments=comments)
    path = experiment_path(experiment_id, 1)
    return BaselinePrereg(
        key=key,
        experiment_id=experiment_id,
        experiment_path=path,
        strategy_path=strategy_file,
        strategy_sha256=hashlib.sha256(strategy_raw).hexdigest(),
        definition_path=definition.path,
        definition_sha256=definition.sha256,
        generator_digest=generator,
        trial_count=trials,
        files=MappingProxyType({path: document}),
    )


def regenerate_from_note(note: Mapping[str, Any], head: RepoView) -> Mapping[str, bytes]:
    """CI の検査 4 の呼び口: 注記の鍵から、PR の先頭の時点の材料で生成物を作り直す。"""
    return generate_baseline(head, key_from_note(note)).files


# --- 注記と実行記録 ------------------------------------------------------------------------


def prereg_note(
    prereg: BaselinePrereg,
    *,
    code_commit: str,
    trial_count: int,
    rejected_count: int,
    seconds: int,
    max_rss_bytes: int,
) -> bytes:
    """事前登録の注記 `research/baselines/<識別子>/prereg.yaml`（通知 A2-N2・A2-N4）。

    `code_commit` は生成した時点の `origin/main`（基準を作ったコードの版。D45 §5.2 の「コードの
    変更だけでは作り直さず、基準を作ったコードの版を表に出す」の材料）。合否は通ったものだけを
    書く。成績の数値を持たない。
    """
    data: dict[str, Any] = {
        "schema_version": 1,
        "experiment_id": prereg.experiment_id,
        "key": prereg.key.as_mapping(),
        "definition": {"path": prereg.definition_path, "sha256": prereg.definition_sha256},
        "strategy": {"path": prereg.strategy_path, "sha256": prereg.strategy_sha256},
        "code_commit": code_commit,
        "generator_digest": prereg.generator_digest,
        "generated": [
            {"path": path, "sha256": hashlib.sha256(body).hexdigest()}
            for path, body in sorted(prereg.files.items())
        ],
        "checks": {
            "load": "PASS",
            "compile": "PASS",
            "prepare": "PASS",
            "trial_count": trial_count,
            "rejected_count": rejected_count,
            "seconds": seconds,
            "max_rss_bytes": max_rss_bytes,
        },
    }
    return dump_document(data)


def read_note(raw: bytes, path: str) -> dict[str, Any]:
    """事前登録の注記を読み、形を確かめる（形が違えば `ToolFailure`）。"""
    try:
        data = load_yaml_mapping(Path(path), text=raw.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{path} を読めない: {exc}") from exc
    keys = {
        "schema_version",
        "experiment_id",
        "key",
        "definition",
        "strategy",
        "code_commit",
        "generator_digest",
        "generated",
        "checks",
    }
    if set(data) != keys or data["schema_version"] != 1:
        raise ToolFailure(f"{path}: 基準の事前登録の注記の形でない")
    if not isinstance(data["generator_digest"], str) or not _HEX64.fullmatch(
        data["generator_digest"]
    ):
        raise ToolFailure(f"{path}: `generator_digest` が 64 桁の 16 進でない")
    key = key_from_note(data)
    if data["experiment_id"] != key.experiment_id:
        raise ToolFailure(f"{path}: `experiment_id` が鍵から作る識別子と違う（通知 A2-N1）")
    return data


def run_record(
    *,
    experiment_id: str,
    execution: int,
    started_at: str,
    finished_at: str,
    exit_code: int,
    max_rss_bytes: int | None,
    record_id: str,
    place: str,
    artifacts: list[dict[str, str]],
) -> bytes:
    """数値なしの実行記録 `research/baselines/<識別子>/run.yaml`（カードの実行記録と同じ項目に、
    実行した場所を足した形。通知 A2-N2）。"""
    return dump_document(
        {
            "schema_version": 1,
            "experiment_id": experiment_id,
            "version": 1,
            "execution": execution,
            "started_at": started_at,
            "finished_at": finished_at,
            "exit_code": exit_code,
            "max_rss_bytes": max_rss_bytes,
            "record_id": record_id,
            "place": place,
            "artifacts": artifacts,
        }
    )
