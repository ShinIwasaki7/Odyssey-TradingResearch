"""比較の基準の定義（`configs/baselines/<名前>_v<版>.yaml`）の読込（D45 §5.1.2・§15.2）。

探索の実験の実行の終わりに、基準との比べ（実装 A-3）が基準の鍵（D45 §5.2）を作るために読む。読むのは
定義の名前・版・通貨の一覧だけ（宣言と格子は基準の事前登録の生成が読む。`tools/ops/baselines/
prereg.py`）。現行の定義の選び方は、基準の事前登録の生成と同じ（決定 A2-Q2）:

- `configs/baselines/` の直下の `.yaml` のうち、定義の版が最大のもの。
- 定義の名前が 2 つ以上あれば誤り（どれを使うかは設計で決まっていない）。
- 定義のファイルが 1 つも無ければ `None`（基準を作らない。比べは「基準がまだ無い」）。

形が違う・読めないときは `ConfigError`（呼び出し側が「出せない（理由）」にする。実験は止めない）。

**事前登録の時点の定義の版**（D45 §5.2、決定 A3-3 = B。実装 A-3b）: カードの事前登録の生成
（`tools/ops/hypothesis_cards/generate.py`）は、生成の時点の現行の定義の名前と版を実験設定の任意の
キー `baseline_definition` に写す（`select_baseline_definition` を同じ選び方で使う）。読込はそれを
`BaselineDefinitionRef` にし、基準との比べはその版で鍵を作る（`load_baseline_definition_version` で
その版の通貨の一覧を読む）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping

__all__ = [
    "BASELINES_DIR",
    "DEFINITION_NAME",
    "BaselineDefinition",
    "BaselineDefinitionRef",
    "definition_file_name",
    "load_baseline_definition",
    "load_baseline_definition_version",
    "select_baseline_definition",
]

#: 基準の定義の保存先（リポジトリのルートディレクトリからの相対。PR #485。D45 §5.1.2 の A1-10）。
BASELINES_DIR: Final = "configs/baselines"
#: 定義の名前の形（ファイルの名前の前半と同じ。基準の実験の識別子に入る）。
DEFINITION_NAME: Final = re.compile(r"[a-z][a-z0-9_]*")
_FILE: Final = re.compile(r"(?P<name>[a-z][a-z0-9_]*)_v(?P<version>[1-9][0-9]*)\.yaml")


@dataclass(frozen=True, slots=True)
class BaselineDefinition:
    """現行の基準の定義の、鍵に使う項目（名前・版・定義にある通貨）。"""

    name: str
    version: int
    symbols: frozenset[str]


@dataclass(frozen=True, slots=True)
class BaselineDefinitionRef:
    """事前登録の時点の基準の定義の名前と版（実験設定の `baseline_definition`。D45 §5.2、A-3b）。"""

    name: str
    version: int

    def __post_init__(self) -> None:
        if DEFINITION_NAME.fullmatch(self.name) is None:
            raise ConfigError(f"基準の定義の名前 {self.name!r} が形（英小文字・数字・_）に合わない")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ConfigError(f"基準の定義の版 {self.version!r} が 1 以上の整数でない")


def definition_file_name(name: str, version: int) -> str:
    """定義のファイルの名前（`<名前>_v<版>.yaml`）。"""
    return f"{name}_v{version}.yaml"


def _definition(file_name: str, text: str, label: Path) -> BaselineDefinition:
    data = load_yaml_mapping(label, text=text)
    name, version, strategies = (
        data.get("definition"),
        data.get("definition_version"),
        data.get("strategies"),
    )
    matched = _FILE.fullmatch(file_name)
    if (
        data.get("schema_version") != 1
        or not isinstance(name, str)
        or isinstance(version, bool)
        or not isinstance(version, int)
        or matched is None
        or (matched["name"], int(matched["version"])) != (name, version)
        or not isinstance(strategies, dict)
        or not strategies
        or not all(isinstance(symbol, str) for symbol in strategies)
    ):
        raise ConfigError(f"{label}: 基準の定義の形でない（D45 §5.1.2 の A1-10）")
    return BaselineDefinition(name=name, version=version, symbols=frozenset(strategies))


def select_baseline_definition(files: Iterable[tuple[str, str]]) -> BaselineDefinition | None:
    """`configs/baselines/` の直下の `.yaml` の（ファイルの名前, 本文）から現行の定義を選ぶ。

    選び方は決定 A2-Q2（版が最大・名前が 2 つ以上なら誤り・1 つも無ければ `None`）。ファイルの
    読み方（worktree か git のある時点か）は呼び出し側が決める。
    """
    found = [
        _definition(file_name, text, Path(BASELINES_DIR) / file_name)
        for file_name, text in sorted(files)
    ]
    if not found:
        return None
    names = {item.name for item in found}
    if len(names) != 1:
        raise ConfigError(
            f"{BASELINES_DIR}/ に基準の定義の名前が 2 つ以上ある（{', '.join(sorted(names))}）。"
            "どれを使うかは設計で決まっていない（D45 §15.2 の A2-Q2）"
        )
    return max(found, key=lambda item: item.version)


def load_baseline_definition(repo_root: Path) -> BaselineDefinition | None:
    """現行の基準の定義（決定 A2-Q2）。定義のファイルが無ければ `None`。"""
    directory = Path(repo_root) / BASELINES_DIR
    if not directory.is_dir():
        return None
    return select_baseline_definition(
        (path.name, path.read_text(encoding="utf-8"))
        for path in directory.iterdir()
        if path.suffix == ".yaml"
    )


def load_baseline_definition_version(
    repo_root: Path, ref: BaselineDefinitionRef
) -> BaselineDefinition | None:
    """事前登録の時点の版の定義のファイル（`<名前>_v<版>.yaml`）を読む。無ければ `None`。"""
    file_name = definition_file_name(ref.name, ref.version)
    path = Path(repo_root) / BASELINES_DIR / file_name
    if not path.is_file():
        return None
    return _definition(file_name, path.read_text(encoding="utf-8"), path)
