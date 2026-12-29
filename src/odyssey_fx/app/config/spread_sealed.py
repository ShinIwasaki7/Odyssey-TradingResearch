"""封印の期間の幅の表の、必要な日数の設定（D50 の実装 PR 7。`configs/spread/`）。

日数と δ・z・p を 1 つのファイルに固定し、そのハッシュを関所の許可の定義に入れる（確認ページ 2 回目
の答え 2 = A）。日数が式（D50 第5.4節の 2）と合わないファイルは読込で止める。
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.domain.spread_sealed import PURPOSE_FINAL_VALIDATION, RequiredDays

__all__ = ["SEALED_REQUIRED_DAYS_PATH", "load_sealed_required_days"]

#: 必要な日数の設定の保存先（リポジトリのルートディレクトリからの相対パス）。
SEALED_REQUIRED_DAYS_PATH: Final = Path("configs") / "spread" / "sealed_required_days_v1.yaml"

_SCHEMA_VERSION: Final = 1


class _RequiredDaysModel(StrictModel):
    schema_version: int
    decision: str
    purpose: str
    required_days: int
    delta: str
    z: str
    p: str


def load_sealed_required_days(path: Path) -> RequiredDays:
    """必要な日数の設定を読む（用途は最終検証だけ。式と合わなければ `ConfigError`）。"""
    model = validate(_RequiredDaysModel, load_yaml_mapping(path), path)
    require_schema_version(model.schema_version, _SCHEMA_VERSION, path)
    if model.decision != "D50" or model.purpose != PURPOSE_FINAL_VALIDATION:
        raise ConfigError(
            f"{path}: `decision` は D50、`purpose` は {PURPOSE_FINAL_VALIDATION} でなければならない"
            "（前向き検証の日数は決まっていない。D50 の実装 PR 7 の 2 回目の答え 5）"
        )
    try:
        return RequiredDays(
            days=model.required_days,
            delta=Fraction(model.delta),
            z=Fraction(model.z),
            p=Fraction(model.p),
        )
    except (KernelValueError, ValueError, ZeroDivisionError) as error:
        raise ConfigError(f"{path}: 必要な日数が δ・z・p の式と合わない: {error}") from None
