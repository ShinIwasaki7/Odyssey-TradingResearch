"""取り込みの規則（`configs/swap/oanda_tokyo_v1.yaml`）の読込（D29 §3.8.3、仮置き 34【決定】）。

**コードの場所**: 取り込みのツールの PR（PR 2）では `tools/ops/swap_ingest/rules.py` に置き、封印の
部分の取り込みの PR（PR 2b-1。D29 §3.9.4）で、その入口（`app.swap_sealed`）も同じ規則を
読むようにここへ移した。本体は移す前と同じで、ツールは `tools/ops/swap_ingest/rules.py` の置き
換えから同じ関数を使う。

`symbol_map`・`check7_abs_limits`・`check8_ratio_band` は null で「未設定」を表す（D29 §3.8.6）。未
設定のまま値の版を作ろうとすると、取り込みは失敗する（`Rules.unset_items`）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.common.money import decimal_from_str

__all__ = ["RULES_SCHEMA_VERSION", "Band", "Rules", "RulesError", "load_rules"]

#: 規則のファイルの `schema_version`。
RULES_SCHEMA_VERSION = 1

_DECIMAL_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_KNOWN_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "version",
        "symbols",
        "symbol_map",
        "check7_abs_limits",
        "check8_ratio_band",
        "public_period_start",
        "assumed_period_end",
        "calendar",
        "site_terms",
    }
)


class RulesError(Exception):
    """規則のファイルの誤り（ツールの誤り。終了コード 2）。"""


@dataclass(frozen=True, slots=True)
class Band:
    """検査 8 の幅（週ごとの比の中央値が `low` 以上 `high` 以下なら合う）。"""

    low: Decimal
    high: Decimal


@dataclass(frozen=True, slots=True)
class Rules:
    """取り込みの規則。`None` は「未設定」。"""

    path: Path
    rules_id: str
    version: int
    symbols: tuple[str, ...]
    symbol_map: Mapping[str, str] | None
    abs_limits: Mapping[str, Decimal] | None
    ratio_band: Band | None
    public_period_start: date
    assumed_period_end: date
    calendar: str
    site_terms: Mapping[str, Any]

    def unset_items(self, *, measure_only: bool) -> tuple[str, ...]:
        """その回に要るのに未設定の項目の名前。

        「測るだけ」の回は通貨ペアの対応の表だけが要る（比と散らばりを通貨ペアごとに出すため）。値
        の版を作る取り込みは、対応の表・検査 7 の上限・検査 8 の幅のすべてが要る。
        """
        missing: list[str] = []
        if self.symbol_map is None:
            missing.append("symbol_map")
        if not measure_only:
            if self.abs_limits is None:
                missing.append("check7_abs_limits")
            if self.ratio_band is None:
                missing.append("check8_ratio_band")
        return tuple(missing)


def _decimal(text: object, where: str) -> Decimal:
    if not isinstance(text, str) or not _DECIMAL_TEXT.fullmatch(text):
        raise RulesError(f"{where} は十進数の文字列（指数の表記は不可）で書くこと")
    return decimal_from_str(text)


def _date(text: object, where: str) -> date:
    if not isinstance(text, str):
        raise RulesError(f"{where} は 'YYYY-MM-DD' の文字列で書くこと")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise RulesError(f"{where} は 'YYYY-MM-DD' の文字列で書くこと") from None


def load_rules(path: Path) -> Rules:
    """規則のファイルを読む。形の誤りは `RulesError`。"""
    try:
        payload = load_yaml_mapping(path)
    except ConfigError as exc:
        raise RulesError(str(exc)) from None
    unknown = sorted(set(payload) - _KNOWN_KEYS)
    if unknown:
        raise RulesError(f"{path}: 未知のキー {unknown}")
    if payload.get("schema_version") != RULES_SCHEMA_VERSION:
        raise RulesError(f"{path}: schema_version は {RULES_SCHEMA_VERSION} であること")
    rules_id = payload.get("id")
    version = payload.get("version")
    if not isinstance(rules_id, str) or not rules_id:
        raise RulesError(f"{path}: id が無い")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise RulesError(f"{path}: version は 1 以上の整数であること")
    raw_symbols = payload.get("symbols")
    if (
        not isinstance(raw_symbols, list)
        or not raw_symbols
        or not all(isinstance(s, str) and s for s in raw_symbols)
        or len(set(raw_symbols)) != len(raw_symbols)
    ):
        raise RulesError(f"{path}: symbols は重なりの無い銘柄名の並びであること")
    symbols = tuple(str(s) for s in raw_symbols)

    symbol_map: dict[str, str] | None = None
    raw_map = payload.get("symbol_map")
    if raw_map is not None:
        if not isinstance(raw_map, dict) or not all(
            isinstance(k, str) and k and isinstance(v, str) for k, v in raw_map.items()
        ):
            raise RulesError(f"{path}: symbol_map は 'CSV の綴り: 銘柄名' の mapping であること")
        symbol_map = {str(k): str(v) for k, v in raw_map.items()}

    abs_limits: dict[str, Decimal] | None = None
    raw_limits = payload.get("check7_abs_limits")
    if raw_limits is not None:
        if not isinstance(raw_limits, dict) or set(raw_limits) != set(symbols):
            raise RulesError(f"{path}: check7_abs_limits は 8 通貨すべての上限を持つこと")
        abs_limits = {
            str(k): _decimal(v, f"{path}: check7_abs_limits.{k}") for k, v in raw_limits.items()
        }
        if any(limit <= 0 for limit in abs_limits.values()):
            raise RulesError(f"{path}: check7_abs_limits は正の値であること")

    band: Band | None = None
    raw_band = payload.get("check8_ratio_band")
    if raw_band is not None:
        if not isinstance(raw_band, dict) or set(raw_band) != {"low", "high"}:
            raise RulesError(f"{path}: check8_ratio_band は low と high を持つこと")
        band = Band(
            low=_decimal(raw_band["low"], f"{path}: check8_ratio_band.low"),
            high=_decimal(raw_band["high"], f"{path}: check8_ratio_band.high"),
        )
        if not band.low < band.high:
            raise RulesError(f"{path}: check8_ratio_band は low < high であること")

    start = _date(payload.get("public_period_start"), f"{path}: public_period_start")
    assumed_end = _date(payload.get("assumed_period_end"), f"{path}: assumed_period_end")
    if not start <= assumed_end:
        raise RulesError(f"{path}: assumed_period_end は public_period_start 以後であること")
    calendar = payload.get("calendar")
    if not isinstance(calendar, str) or not calendar:
        raise RulesError(f"{path}: calendar が無い")
    site_terms = payload.get("site_terms")
    if not isinstance(site_terms, dict):
        raise RulesError(f"{path}: site_terms が無い")
    return Rules(
        path=path,
        rules_id=rules_id,
        version=version,
        symbols=symbols,
        symbol_map=symbol_map,
        abs_limits=abs_limits,
        ratio_band=band,
        public_period_start=start,
        assumed_period_end=assumed_end,
        calendar=calendar,
        site_terms=dict(site_terms),
    )
