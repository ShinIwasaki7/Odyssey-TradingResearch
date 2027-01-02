"""計算の場所の設定と、カードごとの実行の場所の記録（D37 §5.7、D71 §3.1・§3.3）。

- **設定**: 版管理の `configs/runner/compute.yaml`（人間の PR の merge）。計算は Mac だけなので、
  書けるのは `place: mac` だけ（D71 §3.1）。Voyager Research Engine は取り出しのたびに
  `origin/main` のこのファイルを読む。ファイルが無ければ `mac`。形が違えば `ToolFailure`（その
  1 歩では取り出さない。`mac` に倒さない）。AWS を使っていた頃の値（`place: aws`・`place: auto`、
  項目 `aws`・`auto`）も、形の違いとして断る。
- **固定**: カードを取り出したときの場所を `runs/runner/state/cloud/places/<カード>.json` に書く
  （カードの状態のファイルには足さない。仮置き 62）。記録の無いカードは Mac（仮置き 54）。
- **過去に AWS で実行したカードの記録**（D71 の仮決定 139）: `place` が `aws` の記録と、正本を研究の
  保存先（S3）に切り替えた Mac のカードの記録（`mirror_results`・`results_store`）を、今も読む。
  書く側は消した。手元に持ち帰ったカードの記録には `brought_home`（時刻 `at` と、戻した版の
  ディレクトリの名前 `version_dirs`）がある（書いた持ち帰りのツールは、切り替えの後に消した。
  D71 §3.11.5）。`place`（実行した場所）は書き換えない。持ち帰ったカードは手元のカードと同じに
  扱う（`working_place`）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.state import parse_time, write_json

__all__ = [
    "BROUGHT_HOME",
    "COMPUTE_PATH",
    "MAC_ONLY",
    "MIRROR_MARK",
    "PLACE_AWS",
    "PLACE_MAC",
    "PLACES",
    "RESULTS_S3",
    "RESULTS_STORE",
    "BroughtHome",
    "ComputeSettings",
    "PlaceStore",
    "compute_from_view",
    "load_compute",
    "parse_compute",
]

COMPUTE_PATH: Final = "configs/runner/compute.yaml"
PLACE_MAC: Final = "mac"
PLACE_AWS: Final = "aws"
#: 場所の記録の `place` に書いてある値（`aws` は過去のカードだけ）。
PLACES: Final = (PLACE_MAC, PLACE_AWS)
_TOP_KEYS: Final = frozenset({"schema_version", "place"})
#: 場所の記録の「写しの対象」の印と「結果の置き場」の項目（D40 §4.2・§4.5。過去のカードだけ）。
MIRROR_MARK: Final = "mirror_results"
RESULTS_STORE: Final = "results_store"
RESULTS_S3: Final = "s3"
#: 場所の記録の「持ち帰ったこと」の項目（D71 §3.3 の 6。仮決定 45）。
BROUGHT_HOME: Final = "brought_home"


@dataclass(frozen=True, slots=True)
class ComputeSettings:
    """計算の場所の設定（`place` は `mac` だけ）。"""

    place: str


#: ファイルが無いときの設定。
MAC_ONLY: Final = ComputeSettings(place=PLACE_MAC)


def parse_compute(data: dict[str, Any], where: str = COMPUTE_PATH) -> ComputeSettings:
    """設定の対応表を読む（形が違えば `ToolFailure`）。"""
    if set(data) != _TOP_KEYS or data["schema_version"] != 1 or data["place"] != PLACE_MAC:
        raise ToolFailure(
            f"{where}: 書けるのは schema_version: 1 と place: mac だけ（計算は Mac だけ。D71 §3.1）"
        )
    return ComputeSettings(place=PLACE_MAC)


def _from_text(text: str, where: str) -> ComputeSettings:
    try:
        data = load_yaml_mapping(Path(where), text=text)
    except ConfigError as exc:
        raise ToolFailure(f"{where} を読めない: {exc}") from exc
    return parse_compute(data, where)


def compute_from_view(view: RepoView) -> ComputeSettings:
    """`origin/main` の時点の設定（無ければ `MAC_ONLY`）。"""
    raw = view.read(COMPUTE_PATH)
    if raw is None:
        return MAC_ONLY
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolFailure(f"{COMPUTE_PATH} を読めない: {exc}") from exc
    return _from_text(text, COMPUTE_PATH)


def load_compute(path: Path) -> ComputeSettings:
    """手元のファイルの設定（進行状況の画面が読む。無ければ `MAC_ONLY`）。"""
    if not path.is_file():
        return MAC_ONLY
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{path} を読めない: {exc}") from exc
    return _from_text(text, str(path))


@dataclass(frozen=True, slots=True)
class BroughtHome:
    """研究の保存先から手元に持ち帰ったことの記録（D71 §3.3 の 6）。"""

    #: 持ち帰った時刻（UTC の `YYYY-MM-DDTHH:MM:SSZ`）。
    at: str
    #: 手元に戻した版のディレクトリの名前（`runs/experiments/<実験>/v<版>`）。
    version_dirs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlaceStore:
    """カードの実行の場所の固定（`runs/runner/state/cloud/places/<カード>.json`）。

    記録の土台は `card_id`・`place`・`fixed_at`。過去のカードの記録には、場所を自動で選んだときの
    監査の項目（決まりの名前 `rule`・理由 `reason`・入力の値 `inputs`。D40 §3.1.4）や、写しの印が
    ある。読み手は、使わない項目を読み飛ばす。
    """

    root: Path

    def _path(self, card_id: str) -> Path:
        return self.root / "places" / f"{card_id}.json"

    def fix(self, card_id: str, place: str, at: str) -> None:
        """取り出したときの場所を書く（既にあれば変えない）。"""
        if place not in PLACES:
            raise ValueError(f"place は {PLACES} のどれか: {place!r}")
        if self._path(card_id).is_file():
            return
        write_json(self._path(card_id), {"card_id": card_id, "place": place, "fixed_at": at})

    def record(self, card_id: str) -> dict[str, Any] | None:
        """場所の記録の全部（無ければ `None`）。読めない・対応表でない記録は `ToolFailure`。"""
        path = self._path(card_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ToolFailure(f"{path} を読めない: {exc}") from exc
        if not isinstance(data, dict):
            raise ToolFailure(f"{path} が対応表でない")
        return data

    def place_of(self, card_id: str) -> str:
        """固定した場所（記録が無いカードは Mac。仮置き 54）。読めない記録は `ToolFailure`。

        読むのは `place` だけ（足した項目は見ない）。
        """
        data = self.record(card_id)
        if data is None:
            return PLACE_MAC
        place = data.get("place")
        if place not in PLACES:
            raise ToolFailure(f"{self._path(card_id)} の place が違う: {place!r}")
        return str(place)

    def rule_of(self, card_id: str) -> str | None:
        """場所を自動で選んで固定した、過去のカードの決まりの名前（それ以外の固定・記録の無い
        カードは `None`）。読めない記録は `ToolFailure`。"""
        data = self.record(card_id)
        rule = None if data is None else data.get("rule")
        return rule if isinstance(rule, str) and rule else None

    def results_on_s3(self, card_id: str) -> bool:
        """版のディレクトリの正本を S3 に切り替えた Mac のカードか（D40 §4.2。過去の物だけ）。"""
        if self.place_of(card_id) != PLACE_MAC:
            return False
        record = self.record(card_id) or {}
        return record.get(MIRROR_MARK) is True and record.get(RESULTS_STORE) == RESULTS_S3

    # --- 研究の保存先からの持ち帰り（D71 §3.3） ----------------------------------------------

    def on_research_store(self, card_id: str) -> bool:
        """正本が研究の保存先（S3）のカードか（AWS で実行したカードと、正本を S3 に切り替えた Mac の
        カード）。持ち帰ったかどうかは見ない。"""
        return self.place_of(card_id) == PLACE_AWS or self.results_on_s3(card_id)

    def brought_home(self, card_id: str) -> BroughtHome | None:
        """手元に持ち帰ったことの記録（書いていなければ `None`）。形が違う記録は `ToolFailure`
        （書きかけ・壊れた記録を「持ち帰った」と読まない。D71 §5.1）。"""
        data = self.record(card_id)
        if data is None or BROUGHT_HOME not in data:
            return None
        value = data[BROUGHT_HOME]
        at = value.get("at") if isinstance(value, dict) else None
        names = value.get("version_dirs") if isinstance(value, dict) else None
        try:
            if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
                raise ValueError("version_dirs")
            parse_time(str(at))
        except ValueError as exc:
            raise ToolFailure(f"{self._path(card_id)} の {BROUGHT_HOME} の形が違う") from exc
        return BroughtHome(str(at), tuple(names))

    def mark_brought_home(self, card_id: str, at: str, version_dirs: Iterable[str]) -> None:
        """持ち帰ったことを書く（前の記録があれば置き換える）。ほかの項目（実行した場所など）は
        そのまま残す。正本が研究の保存先でないカードには書かない。"""
        record = self.record(card_id)
        if record is None or not self.on_research_store(card_id):
            raise ValueError(f"正本が研究の保存先でないカードには書かない: {card_id}")
        record[BROUGHT_HOME] = {"at": at, "version_dirs": sorted(version_dirs)}
        write_json(self._path(card_id), record)

    def working_place(self, card_id: str) -> str:
        """いま、そのカードの物を読み書きし、処理を実行する場所（D71 §3.3 の 7）: 持ち帰ったカードは
        `mac`。持ち帰っていない AWS のカードは `aws` のまま（呼び手が、読めないことをツールの失敗と
        して知らせる）。"""
        place = self.place_of(card_id)
        if place == PLACE_MAC or self.brought_home(card_id) is None:
            return place
        return PLACE_MAC

    def results_away(self, card_id: str) -> bool:
        """正本を S3 に切り替えた Mac のカードで、手元に持ち帰っていないか（手元の記録だけでは、
        run をほかのカードと共にしているかを確かめられない。D71 §3.3 の 7）。"""
        return self.results_on_s3(card_id) and self.brought_home(card_id) is None
