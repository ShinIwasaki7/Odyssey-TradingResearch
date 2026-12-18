"""比較の基準の定義（`configs/baselines/<名前>_v<版>.yaml`）の読込（D45 §5.1.2・§15.2）。

探索の実験の実行の終わりに、基準との比べ（実装 A-3）が基準の鍵（D45 §5.2）を作るために読む。読むのは
定義の名前・版・通貨の一覧だけ（宣言と格子は基準の事前登録の生成が読む。`tools/ops/baselines/
prereg.py`）。現行の定義の選び方は、基準の事前登録の生成と同じ（決定 A2-Q2）:

- `configs/baselines/` の直下の `.yaml` のうち、定義の版が最大のもの。
- 定義の名前が 2 つ以上あれば誤り（どれを使うかは設計で決まっていない）。
- 定義のファイルが 1 つも無ければ `None`（基準を作らない。比べは「基準がまだ無い」）。

形が違う・読めないときは `ConfigError`（呼び出し側が「出せない（理由）」にする。実験は止めない）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping

__all__ = ["BASELINES_DIR", "BaselineDefinition", "load_baseline_definition"]

#: 基準の定義の置き場（リポジトリの根からの相対。PR #485。D45 §5.1.2 の A1-10）。
BASELINES_DIR: Final = "configs/baselines"
_FILE: Final = re.compile(r"(?P<name>[a-z][a-z0-9_]*)_v(?P<version>[1-9][0-9]*)\.yaml")


@dataclass(frozen=True, slots=True)
class BaselineDefinition:
    """現行の基準の定義の、鍵に使う項目（名前・版・定義にある通貨）。"""

    name: str
    version: int
    symbols: frozenset[str]


def _definition(path: Path) -> BaselineDefinition:
    data = load_yaml_mapping(path)
    name, version, strategies = (
        data.get("definition"),
        data.get("definition_version"),
        data.get("strategies"),
    )
    matched = _FILE.fullmatch(path.name)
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
        raise ConfigError(f"{path}: 基準の定義の形でない（D45 §5.1.2 の A1-10）")
    return BaselineDefinition(name=name, version=version, symbols=frozenset(strategies))


def load_baseline_definition(repo_root: Path) -> BaselineDefinition | None:
    """現行の基準の定義（決定 A2-Q2）。定義のファイルが無ければ `None`。"""
    directory = Path(repo_root) / BASELINES_DIR
    if not directory.is_dir():
        return None
    paths = sorted(path for path in directory.iterdir() if path.suffix == ".yaml")
    if not paths:
        return None
    found = [_definition(path) for path in paths]
    names = {item.name for item in found}
    if len(names) != 1:
        raise ConfigError(
            f"{BASELINES_DIR}/ に基準の定義の名前が 2 つ以上ある（{', '.join(sorted(names))}）。"
            "どれを使うかは設計で決まっていない（D45 §15.2 の A2-Q2）"
        )
    return max(found, key=lambda item: item.version)
