"""カードごとの実行の場所の設定と固定（D37 §5.7、決定 17、仮置き 34・62）。

- **設定**: 版管理の `configs/runner/compute.yaml`（人間の PR の merge）。`place: mac | aws | auto`
  と、AWS の計算機の設定（研究の保存先の名前・名乗りのプロファイル・起動の型板・台数・審査の本数・
  月の上限・単価・作業用の写しのルートディレクトリ）。Voyager Research Engine は 1 歩ごとに
  `origin/main` のこのファイルを読む（`configs/runner/intake.yaml` と同じ扱い）。
  ファイルが無ければ `place: mac` で研究の保存先なし（いまの動き）。形が違えば `ToolFailure`
  （その 1 歩では取り出さない。`mac` に倒さない）。
- **`place: auto`**（D40 §3.2、D40 の仮置き 3）: 取り出しのときに振り分けの決まり（D40 §3.1、
  `placement.py`）で場所を選ぶ 3 つ目の値。項目 `auto: {rule: aws_first}` と研究の保存先の名前が
  必須（名前は `aws` と同じ）。`mac`・`aws` の意味は変えない。項目 `auto` を読むのは `place: auto`
  のときだけで、`mac`・`aws` のときはあっても読まない。項目 `auto` の無い、いまの形の設定は
  いまと同じに読む（D40 §8.2「新しい項目は無くてもよい形」）。`auto` で Mac を選ぶのは判定の
  ときだけで、形が違うときは Mac に倒さない（D37 §5.8.1 の 1 への D40 の注記）。
  Voyager Research Engine が `auto` を使うのは D40 の実装 PR 3 から（取り出しの段で判定を呼ぶ。
  `runner.py` の `_intake`）。
- **固定する場所**は `mac` か `aws` だけ（`PLACES`）。`auto` はカードの場所の記録に書かない。
  `auto` で固定したカードの記録には、監査の項目（決まりの名前・理由・入力の値）を足す（D40
  §3.1.4）。
- **固定**: カードを取り出したとき（段 1）の `place` を
  `runs/runner/state/cloud/places/<カード>.json` に書く（カードの状態のファイルには足さない。
  仮置き 62）。記録の無いカード（この PR の前に取り出したもの）は Mac（仮置き 54）。そのカードの
  全版・再現・審査・関門のレポートは同じ場所で実行する。
- **Mac の結果の写し**（D40 §4、実装 PR 4）: 項目 `aws.mirror_mac_results`（既定は偽。項目が無い
  いまの形の設定は偽と読む。D40 §8.2「新しい項目は無くてもよい形」）。真の間に取り出して Mac に
  固定したカードの場所の記録に「写しの対象」の印（`mirror_results`）を書く（`place` の値に
  依らない。D40 §4.5 の注）。カードが終わって正本を S3 に切り替えたら、同じ記録に「結果の
  置き場: S3」（`results_store: s3`）を書く（D40 §4.2）。`place_of` は `place` だけを読むので、
  いまの読み手は変わらない。
- **持ち帰ったこと**（D71 §3.3 の 6・7、仮決定 7・45・46）: 研究の保存先にある物を手元に戻した
  カードの場所の記録には、`brought_home`（時刻 `at` と、戻した版のディレクトリの名前
  `version_dirs`）がある（書いた持ち帰りのツールは、切り替えの後に消した。D71 §3.11.5）。
  `place`（実行した場所）は書き換えない。研究の保存先の設定が無いときだけ、このカードを手元の
  カードと同じに扱う（`working_place`）。設定がある間の動きは変わらない。

macOS の前提を入れない（D37 §11 の 1）。パスは設定と引数から受け取る。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.placement import RULES
from tools.ops.research_runner.state import parse_time, write_json

__all__ = [
    "BROUGHT_HOME",
    "COMPUTE_PATH",
    "MAC_ONLY",
    "MIRROR_MARK",
    "PLACE_AUTO",
    "PLACE_AWS",
    "PLACE_MAC",
    "PLACES",
    "RESULTS_S3",
    "RESULTS_STORE",
    "SETTING_PLACES",
    "AwsSettings",
    "BroughtHome",
    "ComputeSettings",
    "PlaceStore",
    "Prices",
    "compute_from_view",
    "load_compute",
    "parse_compute",
]

COMPUTE_PATH: Final = "configs/runner/compute.yaml"
PLACE_MAC: Final = "mac"
PLACE_AWS: Final = "aws"
PLACE_AUTO: Final = "auto"
#: カードに固定する場所（場所の記録に書く値）。
PLACES: Final = (PLACE_MAC, PLACE_AWS)
#: 設定の `place` に書ける値（D40 §3.2。`auto` は取り出しのときに `PLACES` のどちらかに決める）。
SETTING_PLACES: Final = (PLACE_MAC, PLACE_AWS, PLACE_AUTO)
#: S3 のバケットの名前の形（3〜63 字の小文字・数字・`-`）。
_BUCKET: Final = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
_PROFILE: Final = re.compile(r"[A-Za-z0-9._-]{1,64}")
_TEMPLATE: Final = re.compile(r"[A-Za-z0-9()./_-]{3,128}")
_TOP_KEYS: Final = frozenset({"schema_version", "place", "aws", "auto"})
_AUTO_KEYS: Final = frozenset({"rule"})
#: `aws` の中の、無くてもよい項目（D40 §8.2「新しい項目は無くてもよい形」）。
_AWS_OPTIONAL_KEYS: Final = frozenset({"mirror_mac_results"})
#: 場所の記録の「写しの対象」の印と「結果の置き場」の項目（D40 §4.2・§4.5、実装 PR 4）。
MIRROR_MARK: Final = "mirror_results"
RESULTS_STORE: Final = "results_store"
RESULTS_S3: Final = "s3"
#: 場所の記録の「持ち帰ったこと」の項目（D71 §3.3 の 6。仮決定 45）。
BROUGHT_HOME: Final = "brought_home"
_AWS_KEYS: Final = frozenset(
    {
        "research_bucket",
        "profile",
        "launch_template",
        "max_machines",
        "max_reviews",
        "monthly_budget_usd",
        "prices_usd",
        "workcopy_root",
    }
)
_PRICE_KEYS: Final = frozenset(
    {"instance_hour", "disk_gb_month", "public_ip_hour", "storage_month"}
)


@dataclass(frozen=True, slots=True)
class Prices:
    """単価（ドル。D37 §9 の公開の料金。仮置き 29）。"""

    instance_hour: float
    disk_gb_month: float
    public_ip_hour: float
    #: 研究の保存先の保管などの月の見込み（D37 §9.2 の「置き場とその他」の上の端）。
    storage_month: float


@dataclass(frozen=True, slots=True)
class AwsSettings:
    """AWS の計算機の設定（`place: aws` のカードと、研究の保存先があるときだけ使う）。"""

    research_bucket: str | None
    profile: str | None
    launch_template: str
    max_machines: int
    max_reviews: int
    monthly_budget_usd: float
    prices: Prices
    workcopy_root: Path | None
    #: Mac の結果の写し（D40 §4、実装 PR 4）。項目が無ければ偽（いまの動き: 束縛の記録だけ写す）。
    mirror_mac_results: bool = False


@dataclass(frozen=True, slots=True)
class ComputeSettings:
    place: str
    aws: AwsSettings | None
    #: 振り分けの決まりの名前（項目 `auto.rule`）。読むのは `place: auto` のときだけで、
    #: `mac`・`aws` のときはいつも `None`。
    rule: str | None = None

    @property
    def research_bucket(self) -> str | None:
        return None if self.aws is None else self.aws.research_bucket

    @property
    def mirror_mac_results(self) -> bool:
        """Mac の結果の写しの項目（`aws` が無い・項目が無いときは偽）。"""
        return self.aws is not None and self.aws.mirror_mac_results


#: ファイルが無いとき（いまの動き: Mac だけ・研究の保存先なし）。
MAC_ONLY: Final = ComputeSettings(place=PLACE_MAC, aws=None)


def _fail(where: str, message: str) -> ToolFailure:
    return ToolFailure(f"{where}: {message}")


def _number(value: object, where: str, name: str, *, positive: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _fail(where, f"{name} は数")
    number = float(value)
    if number < 0 or (positive and number == 0) or number != number:
        raise _fail(where, f"{name} は正の数")
    return number


def _count(value: object, where: str, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 20:
        raise _fail(where, f"{name} は 1〜20 の整数")
    return value


def _aws(data: object, where: str) -> AwsSettings:
    if not isinstance(data, dict) or not _AWS_KEYS <= set(data) <= _AWS_KEYS | _AWS_OPTIONAL_KEYS:
        raise _fail(
            where,
            f"aws の項目は {sorted(_AWS_KEYS)}（無くてもよい項目: {sorted(_AWS_OPTIONAL_KEYS)}）",
        )
    mirror = data.get("mirror_mac_results", False)
    if not isinstance(mirror, bool):
        raise _fail(where, "aws.mirror_mac_results は true か false")
    bucket = data["research_bucket"]
    if bucket in ("", None):
        bucket = None
    elif not isinstance(bucket, str) or not _BUCKET.fullmatch(bucket) or ".." in bucket:
        raise _fail(where, "aws.research_bucket が S3 のバケットの名前として成立しない")
    profile = data["profile"]
    if profile is not None and (not isinstance(profile, str) or not _PROFILE.fullmatch(profile)):
        raise _fail(where, "aws.profile はプロファイルの名前か null")
    template = data["launch_template"]
    if not isinstance(template, str) or not _TEMPLATE.fullmatch(template):
        raise _fail(where, "aws.launch_template は起動の型板の名前")
    prices = data["prices_usd"]
    if not isinstance(prices, dict) or set(prices) != _PRICE_KEYS:
        raise _fail(where, f"aws.prices_usd の項目は {sorted(_PRICE_KEYS)}")
    root = data["workcopy_root"]
    if root not in ("", None) and not isinstance(root, str):
        raise _fail(where, "aws.workcopy_root はパスの文字列か null")
    return AwsSettings(
        research_bucket=bucket,
        profile=profile,
        launch_template=template,
        max_machines=_count(data["max_machines"], where, "aws.max_machines"),
        max_reviews=_count(data["max_reviews"], where, "aws.max_reviews"),
        monthly_budget_usd=_number(data["monthly_budget_usd"], where, "aws.monthly_budget_usd"),
        prices=Prices(
            instance_hour=_number(prices["instance_hour"], where, "instance_hour"),
            disk_gb_month=_number(prices["disk_gb_month"], where, "disk_gb_month"),
            public_ip_hour=_number(prices["public_ip_hour"], where, "public_ip_hour"),
            storage_month=_number(prices["storage_month"], where, "storage_month", positive=False),
        ),
        workcopy_root=Path(root).expanduser() if isinstance(root, str) and root else None,
        mirror_mac_results=mirror,
    )


def _rule(data: object, where: str) -> str:
    """項目 `auto`（振り分けの決まり。D40 §3.2）。"""
    if not isinstance(data, dict) or set(data) != _AUTO_KEYS:
        raise _fail(where, f"auto の項目は {sorted(_AUTO_KEYS)}")
    rule = data["rule"]
    if rule not in RULES:
        raise _fail(where, f"auto.rule は {' か '.join(RULES)}（{rule!r} が与えられた）")
    return str(rule)


def parse_compute(data: dict[str, Any], where: str = COMPUTE_PATH) -> ComputeSettings:
    """設定の対応表を読む（形が違えば `ToolFailure`）。"""
    if not set(data) <= _TOP_KEYS or data.get("schema_version") != 1 or "place" not in data:
        raise _fail(where, f"項目は {sorted(_TOP_KEYS)}（schema_version は 1、place は必須）")
    place = data["place"]
    if place not in SETTING_PLACES:
        raise _fail(where, f"place は {' か '.join(SETTING_PLACES)}（{place!r} が与えられた）")
    aws = _aws(data["aws"], where) if data.get("aws") is not None else None
    # 振り分けの決まりの項目 `auto` は `place: auto` のときだけ読む（D40 §3.2、D40 の仮置き 3）。
    # `mac`・`aws` のときは、あってもよいが読まない（形も確かめない。機能を切るだけの戻し方で
    # 残せる。D40 §8.2 の「戻し方」の 1）。
    rule = (
        _rule(data["auto"], where) if place == PLACE_AUTO and data.get("auto") is not None else None
    )
    if place in (PLACE_AWS, PLACE_AUTO) and (aws is None or aws.research_bucket is None):
        raise _fail(where, f"place が {place} のときは aws.research_bucket を書く")
    if place == PLACE_AUTO and rule is None:
        raise _fail(where, "place が auto のときは auto.rule を書く（D40 §3.2）")
    if aws is not None and aws.research_bucket is not None and aws.workcopy_root is None:
        raise _fail(where, "研究の保存先を書くときは aws.workcopy_root も書く（D37 の仮置き 53）")
    return ComputeSettings(place=str(place), aws=aws, rule=rule)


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
    """手元のファイルの設定（Voyager Research Engine のコマンドが口を組み立てるとき。
    無ければ `MAC_ONLY`）。"""
    if not path.is_file():
        return MAC_ONLY
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{path} を読めない: {exc}") from exc
    return _from_text(text, str(path))


#: 場所の記録の土台の項目（`fix` の `details` では上書きできない）。
_RECORD_KEYS: Final = frozenset({"card_id", "place", "fixed_at"})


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

    記録の土台は `card_id`・`place`・`fixed_at`。`place: auto` の振り分けで固定したカードには、
    監査の項目（決まりの名前 `rule`・理由 `reason`・入力の値 `inputs`。D40 §3.1.4、仮置き 4）を
    足す。読み手は知らない項目を読み飛ばすので、項目を足しても（D40 の実装 PR 4 の写しの印など）
    いまの読み手は変わらない。項目の無い、いまの形の記録もいまと同じに読む。
    """

    root: Path

    def _path(self, card_id: str) -> Path:
        return self.root / "places" / f"{card_id}.json"

    def fix(
        self,
        card_id: str,
        place: str,
        at: str,
        details: Mapping[str, Any] | None = None,
        *,
        mirror: bool = False,
    ) -> None:
        """取り出したときの場所を書く（既にあれば変えない。固定した後は項目も変えない）。

        `details` は土台の後に足す項目（監査の項目など）。土台の項目の名前は使えない。
        `mirror` が真なら「写しの対象」の印（`mirror_results`）も同じ書き込みで書く（D40 §4.5。
        Mac に固定するときだけ。D40 の実装 PR 4）。偽なら記録は印の無い中身。
        """
        if place not in PLACES:
            raise ValueError(f"place は {PLACES} のどれか: {place!r}")
        if mirror and place != PLACE_MAC:
            raise ValueError("写しの対象の印は Mac に固定するカードだけ")
        extra = dict(details or {})
        if _RECORD_KEYS & set(extra):
            raise ValueError(f"土台の項目は足す項目にできない: {sorted(_RECORD_KEYS & set(extra))}")
        if MIRROR_MARK in extra or RESULTS_STORE in extra:
            raise ValueError("写しの印と結果の保存先は `mirror`・`switch_results` で書く")
        if BROUGHT_HOME in extra:
            raise ValueError("持ち帰ったことは `mark_brought_home` で書く")
        if mirror:
            extra[MIRROR_MARK] = True
        if self._path(card_id).is_file():
            return
        write_json(
            self._path(card_id), {"card_id": card_id, "place": place, "fixed_at": at, **extra}
        )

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
        """`place: auto` の振り分けで固定したときの決まりの名前（それ以外の固定・記録の無い
        カードは `None`）。読めない記録は `ToolFailure`。"""
        data = self.record(card_id)
        rule = None if data is None else data.get("rule")
        return rule if isinstance(rule, str) and rule else None

    def _mac_record(self, card_id: str) -> dict[str, Any] | None:
        """Mac に固定したカードの場所の記録（記録が無い・AWS のカードは `None`。`place` が違う・
        読めない記録は `ToolFailure`）。"""
        if self.place_of(card_id) != PLACE_MAC:
            return None
        return self.record(card_id)

    def mirror_target(self, card_id: str) -> bool:
        """「写しの対象」の印のある Mac のカードか（D40 §4.5。記録の無い古いカードは偽）。"""
        record = self._mac_record(card_id)
        return record is not None and record.get(MIRROR_MARK) is True

    def results_on_s3(self, card_id: str) -> bool:
        """版のディレクトリの正本を S3 に切り替えた Mac のカードか（D40 §4.2・§4.5 の M2）。"""
        record = self._mac_record(card_id)
        return (
            record is not None
            and record.get(MIRROR_MARK) is True
            and record.get(RESULTS_STORE) == RESULTS_S3
        )

    def switch_results(self, card_id: str, at: str) -> None:
        """「結果の置き場: S3」を書く（D40 §4.2 の正本の切り替え）。印のあるカードだけ。既に
        書いてあれば変えない。ほかの項目（監査の項目など）はそのまま残す。"""
        record = self._mac_record(card_id)
        if record is None or record.get(MIRROR_MARK) is not True:
            raise ValueError(f"写しの対象の印の無いカードは切り替えない: {card_id}")
        if record.get(RESULTS_STORE) == RESULTS_S3:
            return
        record[RESULTS_STORE] = RESULTS_S3
        record["results_switched_at"] = at
        write_json(self._path(card_id), record)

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

    def working_place(self, card_id: str, *, store: bool) -> str:
        """いま、そのカードの物を読み書きし、処理を実行する場所（D71 §3.3 の 7）。

        `store` は研究の保存先の設定があるか。ある間は固定した場所のまま（持ち帰りの記録を
        見ない）。無ければ、持ち帰ったカードは `mac`。持ち帰っていない AWS のカードは `aws` のまま
        （読めないことをツールの失敗として知らせる、いままでの動き）。
        """
        place = self.place_of(card_id)
        if store or place == PLACE_MAC or self.brought_home(card_id) is None:
            return place
        return PLACE_MAC

    def results_away(self, card_id: str, *, store: bool) -> bool:
        """正本を S3 に切り替えた Mac のカードで、S3 の記録を見ないと確かめられないか。研究の
        保存先の設定が無く、持ち帰ったカードは、手元だけで確かめられる（D71 §3.3 の 7）。"""
        if not self.results_on_s3(card_id):
            return False
        return store or self.brought_home(card_id) is None
