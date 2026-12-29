"""ズレの測定の設定（`configs/swap/discrepancy_v1.yaml`）の読込（D29 §6.3.3、仮置き 59）。

要求の終わりの日の上限 2023-12-31 は、設定ではなくこのモジュールの定数
`REQUEST_END_LIMIT`（仮置き 60
）。設定の `input_period.end` がそれより後なら、読込で止まる（どの段も何も送らない・書かない）。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping

__all__ = [
    "INPUT_START_LIMIT",
    "REQUEST_END_LIMIT",
    "BisConfig",
    "Config",
    "DiscrepancyConfigError",
    "TfxConfig",
    "load_config",
]

#: 要求と入力の終わりの日の上限（ADR-0037 第1項・ADR-0047 第3項の 4 の (a)。設定では変えられない）。
REQUEST_END_LIMIT: Final = date(2023, 12, 31)
#: 入力の始まりの下限（研究の期間の始まり）。
INPUT_START_LIMIT: Final = date(2017, 1, 1)
CONFIG_SCHEMA_VERSION: Final = 1

_DECIMAL_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_TOP_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "version",
        "symbols",
        "currency_areas",
        "calendar",
        "input_period",
        "measure",
        "bis",
        "tfx",
    }
)
_MEASURE_KEYS = frozenset(
    {
        "start",
        "assumed_period_end",
        "end",
        "wednesday_days",
        "other_days",
        "year_days",
        "broker_markup_annual_percent",
        "price_window_minutes",
        "usd_assumed_symbols",
    }
)
_BIS_KEYS = frozenset(
    {
        "url_base",
        "key",
        "response_format",
        "timeout_seconds",
        "columns",
        "unit_column",
        "unit_expected",
        "attribution",
        "terms",
    }
)
_TFX_KEYS = frozenset({"columns", "product_map", "attribution", "terms"})


class DiscrepancyConfigError(Exception):
    """設定のファイルの誤り（ツールの誤り。終了コード 2）。"""


@dataclass(frozen=True, slots=True)
class BisConfig:
    """BIS の要求と応答の列（D29 §6.3.3・§6.3.9 の B-1〜B-3）。"""

    url_base: str
    key: str
    response_format: str
    timeout_seconds: int
    date_column: str
    area_column: str
    value_column: str
    unit_column: str | None
    unit_expected: str | None
    attribution: str
    terms: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class TfxConfig:
    """くりっく 365 の CSV の見出しと商品名の対応（仮置き 75・76）。

    `product_map` が `None` なら未設定。
    """

    columns: tuple[str, ...]
    product_map: Mapping[str, str] | None
    attribution: str
    terms: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Config:
    """ズレの測定の設定。`sha256` はファイルのバイト列の SHA-256（記録と識別子の材料）。"""

    path: Path
    sha256: str
    config_id: str
    version: int
    symbols: tuple[str, ...]
    currency_areas: Mapping[str, str]
    calendar: str
    input_start: date
    input_end: date
    measure_start: date
    assumed_period_end: date
    measure_end: date
    wednesday_days: int
    other_days: int
    year_days: int
    markup_percent: Decimal
    price_window_minutes: int
    usd_assumed_symbols: tuple[str, ...]
    bis: BisConfig
    tfx: TfxConfig

    def areas_of(self, symbol: str) -> tuple[str, str]:
        """通貨ペアの（基準通貨の経済, 決済通貨の経済）。"""
        return self.currency_areas[symbol[:3]], self.currency_areas[symbol[3:]]


def _fail(path: Path, message: str) -> DiscrepancyConfigError:
    return DiscrepancyConfigError(f"{path}: {message}")


def _mapping(value: object, keys: frozenset[str], path: Path, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(path, f"{where} は mapping であること")
    unknown = sorted(set(value) - keys)
    missing = sorted(keys - set(value))
    if unknown or missing:
        raise _fail(path, f"{where} の未知のキー {unknown}・無いキー {missing}")
    return value


def _text(value: object, path: Path, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(path, f"{where} は空でない文字列であること")
    return value


def _optional_text(value: object, path: Path, where: str) -> str | None:
    return None if value is None else _text(value, path, where)


def _date(value: object, path: Path, where: str) -> date:
    if not isinstance(value, str):
        raise _fail(path, f"{where} は 'YYYY-MM-DD' の文字列で書くこと")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise _fail(path, f"{where} は 'YYYY-MM-DD' の文字列で書くこと") from None


def _positive_int(value: object, path: Path, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _fail(path, f"{where} は 1 以上の整数であること")
    return value


def _decimal(value: object, path: Path, where: str) -> Decimal:
    if not isinstance(value, str) or not _DECIMAL_TEXT.fullmatch(value):
        raise _fail(path, f"{where} は十進数の文字列（指数の表記は不可）で書くこと")
    return Decimal(value)


def _symbols(value: object, path: Path, where: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not all(isinstance(s, str) and re.fullmatch(r"[A-Z]{6}", s) for s in value)
        or len(set(value)) != len(value)
    ):
        raise _fail(path, f"{where} は重なりの無い 6 文字の銘柄名の並びであること")
    return tuple(str(s) for s in value)


def load_config(path: Path) -> Config:
    """設定のファイルを読む。形の誤りは `DiscrepancyConfigError`。"""
    try:
        data = path.read_bytes()
        payload = load_yaml_mapping(path)
    except OSError as exc:
        raise _fail(path, f"読めない（{exc.strerror}）") from None
    except ConfigError as exc:
        raise DiscrepancyConfigError(str(exc)) from None
    _mapping(payload, _TOP_KEYS, path, "最上位")
    if payload["schema_version"] != CONFIG_SCHEMA_VERSION:
        raise _fail(path, f"schema_version は {CONFIG_SCHEMA_VERSION} であること")
    config_id = _text(payload["id"], path, "id")
    version = _positive_int(payload["version"], path, "version")
    symbols = _symbols(payload["symbols"], path, "symbols")
    if not symbols:
        raise _fail(path, "symbols が空")

    areas = payload["currency_areas"]
    if not isinstance(areas, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and v for k, v in areas.items()
    ):
        raise _fail(path, "currency_areas は '通貨: 経済の符号' の mapping であること")
    needed = {s[:3] for s in symbols} | {s[3:] for s in symbols}
    if not needed <= set(areas):
        raise _fail(path, f"currency_areas に無い通貨 {sorted(needed - set(areas))}")
    if len(set(areas.values())) != len(areas):
        raise _fail(path, "currency_areas の経済の符号が重なる")

    calendar = _text(payload["calendar"], path, "calendar")
    period = _mapping(payload["input_period"], frozenset({"start", "end"}), path, "input_period")
    input_start = _date(period["start"], path, "input_period.start")
    input_end = _date(period["end"], path, "input_period.end")
    if input_end > REQUEST_END_LIMIT:
        raise _fail(
            path,
            f"input_period.end は {REQUEST_END_LIMIT} 以前であること（2024-01-01 以後の値は要求も"
            "受け取りもしない。ADR-0037 第1項・D29 仮置き 60）",
        )
    if input_start < INPUT_START_LIMIT or not input_start <= input_end:
        raise _fail(path, f"input_period は {INPUT_START_LIMIT} 以後で start ≤ end であること")

    measure = _mapping(payload["measure"], _MEASURE_KEYS, path, "measure")
    measure_start = _date(measure["start"], path, "measure.start")
    assumed_end = _date(measure["assumed_period_end"], path, "measure.assumed_period_end")
    measure_end = _date(measure["end"], path, "measure.end")
    if not (input_start <= measure_start <= assumed_end < measure_end <= input_end):
        raise _fail(
            path,
            "measure は input_period の中で start ≤ assumed_period_end < end であること",
        )
    usd_assumed = _symbols(measure["usd_assumed_symbols"], path, "measure.usd_assumed_symbols")
    if not set(usd_assumed) <= set(symbols):
        raise _fail(path, "measure.usd_assumed_symbols は symbols の中の銘柄であること")

    bis = _mapping(payload["bis"], _BIS_KEYS, path, "bis")
    columns = _mapping(bis["columns"], frozenset({"date", "area", "value"}), path, "bis.columns")
    url_base = _text(bis["url_base"], path, "bis.url_base")
    if not url_base.startswith("https://") or not url_base.endswith("/"):
        raise _fail(path, "bis.url_base は https:// で始まり / で終わること（D29 仮置き 62）")
    terms = bis["terms"]
    if not isinstance(terms, dict):
        raise _fail(path, "bis.terms は mapping であること")
    bis_config = BisConfig(
        url_base=url_base,
        key=_text(bis["key"], path, "bis.key"),
        response_format=_text(bis["response_format"], path, "bis.response_format"),
        timeout_seconds=_positive_int(bis["timeout_seconds"], path, "bis.timeout_seconds"),
        date_column=_text(columns["date"], path, "bis.columns.date"),
        area_column=_text(columns["area"], path, "bis.columns.area"),
        value_column=_text(columns["value"], path, "bis.columns.value"),
        unit_column=_optional_text(bis["unit_column"], path, "bis.unit_column"),
        unit_expected=_optional_text(bis["unit_expected"], path, "bis.unit_expected"),
        attribution=_text(bis["attribution"], path, "bis.attribution"),
        terms=dict(terms),
    )
    if (bis_config.unit_column is None) != (bis_config.unit_expected is None):
        raise _fail(path, "bis.unit_column と bis.unit_expected は両方書くか両方 null にすること")
    if bis_config.timeout_seconds > 60:
        raise _fail(path, "bis.timeout_seconds は 60 以下であること（D29 仮置き 62）")

    tfx = _mapping(payload["tfx"], _TFX_KEYS, path, "tfx")
    raw_columns = tfx["columns"]
    if (
        not isinstance(raw_columns, list)
        or len(raw_columns) != 4
        or not all(isinstance(c, str) and c for c in raw_columns)
    ):
        raise _fail(path, "tfx.columns は 4 つの列名の並びであること（D29 仮置き 76）")
    product_map: dict[str, str] | None = None
    raw_map = tfx["product_map"]
    if raw_map is not None:
        if not isinstance(raw_map, dict) or not all(
            isinstance(k, str) and k and isinstance(v, str) for k, v in raw_map.items()
        ):
            raise _fail(path, "tfx.product_map は '商品名: 銘柄名' の mapping であること")
        values = list(raw_map.values())
        if not set(values) <= set(symbols) or len(set(values)) != len(values):
            # くりっく 365 に無い通貨ペアは対応の表に書かない（その通貨ペアは「C 無し」。仮置き 65）
            raise _fail(path, "tfx.product_map は銘柄名に重ならずに対応させること（8 通貨の中）")
        product_map = {str(k): str(v) for k, v in raw_map.items()}
    tfx_terms = tfx["terms"]
    if not isinstance(tfx_terms, dict):
        raise _fail(path, "tfx.terms は mapping であること")
    tfx_config = TfxConfig(
        columns=tuple(str(c) for c in raw_columns),
        product_map=product_map,
        attribution=_text(tfx["attribution"], path, "tfx.attribution"),
        terms=dict(tfx_terms),
    )

    return Config(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        config_id=config_id,
        version=version,
        symbols=symbols,
        currency_areas={str(k): str(v) for k, v in areas.items()},
        calendar=calendar,
        input_start=input_start,
        input_end=input_end,
        measure_start=measure_start,
        assumed_period_end=assumed_end,
        measure_end=measure_end,
        wednesday_days=_positive_int(measure["wednesday_days"], path, "measure.wednesday_days"),
        other_days=_positive_int(measure["other_days"], path, "measure.other_days"),
        year_days=_positive_int(measure["year_days"], path, "measure.year_days"),
        markup_percent=_decimal(
            measure["broker_markup_annual_percent"], path, "measure.broker_markup_annual_percent"
        ),
        price_window_minutes=_positive_int(
            measure["price_window_minutes"], path, "measure.price_window_minutes"
        ),
        usd_assumed_symbols=usd_assumed,
        bis=bis_config,
        tfx=tfx_config,
    )
