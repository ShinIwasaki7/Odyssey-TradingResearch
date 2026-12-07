"""カードごとの実行の場所の設定と固定（D37 §5.7、決定 17、仮置き 34・62）。

- **設定**: 版管理の `configs/runner/compute.yaml`（人間の PR の merge）。`place: mac | aws` と、
  AWS の計算機の設定（研究の置き場の名前・名乗りのプロファイル・起動の型板・台数・審査の本数・
  月の上限・単価・作業用の写しの根）。実行器は 1 歩ごとに `origin/main` のこのファイルを読む
  （`configs/runner/intake.yaml` と同じ扱い）。ファイルが無ければ `place: mac` で研究の置き場なし
  （いまの動き）。形が違えば `ToolFailure`（その 1 歩では取り出さない。`mac` に倒さない）。
- **固定**: カードを取り出したとき（段 1）の `place` を
  `runs/runner/state/cloud/places/<カード>.json` に書く（カードの状態のファイルには足さない。
  仮置き 62）。記録の無いカード（この PR の前に取り出したもの）は Mac（仮置き 54）。そのカードの
  全版・再現・審査・関門のレポートは同じ場所で走る。

macOS の前提を入れない（D37 §11 の 1）。パスは設定と引数から受け取る。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.state import write_json

__all__ = [
    "COMPUTE_PATH",
    "MAC_ONLY",
    "PLACE_AWS",
    "PLACE_MAC",
    "PLACES",
    "AwsSettings",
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
PLACES: Final = (PLACE_MAC, PLACE_AWS)
#: S3 のバケットの名前の形（3〜63 字の小文字・数字・`-`）。
_BUCKET: Final = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
_PROFILE: Final = re.compile(r"[A-Za-z0-9._-]{1,64}")
_TEMPLATE: Final = re.compile(r"[A-Za-z0-9()./_-]{3,128}")
_TOP_KEYS: Final = frozenset({"schema_version", "place", "aws"})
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
    #: 研究の置き場の保管などの月の見込み（D37 §9.2 の「置き場とその他」の上の端）。
    storage_month: float


@dataclass(frozen=True, slots=True)
class AwsSettings:
    """AWS の計算機の設定（`place: aws` のカードと、研究の置き場があるときだけ使う）。"""

    research_bucket: str | None
    profile: str | None
    launch_template: str
    max_machines: int
    max_reviews: int
    monthly_budget_usd: float
    prices: Prices
    workcopy_root: Path | None


@dataclass(frozen=True, slots=True)
class ComputeSettings:
    place: str
    aws: AwsSettings | None

    @property
    def research_bucket(self) -> str | None:
        return None if self.aws is None else self.aws.research_bucket


#: ファイルが無いとき（いまの動き: Mac だけ・研究の置き場なし）。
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
    if not isinstance(data, dict) or set(data) != _AWS_KEYS:
        raise _fail(where, f"aws の項目は {sorted(_AWS_KEYS)}")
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
    )


def parse_compute(data: dict[str, Any], where: str = COMPUTE_PATH) -> ComputeSettings:
    """設定の対応表を読む（形が違えば `ToolFailure`）。"""
    if not set(data) <= _TOP_KEYS or data.get("schema_version") != 1 or "place" not in data:
        raise _fail(where, f"項目は {sorted(_TOP_KEYS)}（schema_version は 1、place は必須）")
    place = data["place"]
    if place not in PLACES:
        raise _fail(where, f"place は {' か '.join(PLACES)}（{place!r} が与えられた）")
    aws = _aws(data["aws"], where) if data.get("aws") is not None else None
    if place == PLACE_AWS and (aws is None or aws.research_bucket is None):
        raise _fail(where, "place が aws のときは aws.research_bucket を書く")
    if aws is not None and aws.research_bucket is not None and aws.workcopy_root is None:
        raise _fail(where, "研究の置き場を書くときは aws.workcopy_root も書く（D37 の仮置き 53）")
    return ComputeSettings(place=str(place), aws=aws)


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
    """手元のファイルの設定（実行器のコマンドが口を組み立てるとき。無ければ `MAC_ONLY`）。"""
    if not path.is_file():
        return MAC_ONLY
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ToolFailure(f"{path} を読めない: {exc}") from exc
    return _from_text(text, str(path))


@dataclass(frozen=True, slots=True)
class PlaceStore:
    """カードの実行の場所の固定（`runs/runner/state/cloud/places/<カード>.json`）。"""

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

    def place_of(self, card_id: str) -> str:
        """固定した場所（記録が無いカードは Mac。仮置き 54）。読めない記録は `ToolFailure`。"""
        path = self._path(card_id)
        if not path.is_file():
            return PLACE_MAC
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ToolFailure(f"{path} を読めない: {exc}") from exc
        place = data.get("place") if isinstance(data, dict) else None
        if place not in PLACES:
            raise ToolFailure(f"{path} の place が違う: {place!r}")
        return str(place)
