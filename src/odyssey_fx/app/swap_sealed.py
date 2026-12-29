"""スワップの値の封印の部分（2024-01-01 以後の行）の取り込みの結線（D29 §3.9。実装 PR 2b-1）。

承認済みの値の版（元の版。研究ポリシー第 6 版に固定する `4bcdcbb1…`。仮置き 150【決定】）と、それを
作った原ファイル（人間が保存した CSV。`data/raw/oanda_swap/<取得日>/`）から、封印の部分を足した
**後継の版**（確定・未承認）を書く。業務の規則は持たず、`marketdata`（検査・区切り・書き出し）と関所
（`evaluation.application.holdout_gate`）を、品質確認専用の入口（`app.quality_check.run_quality_check`）
でつなぐだけ（D29 §3.9.4、仮置き 157【決定】、ADR-0036 第5項〜第10項）。

手順（fail-closed。ADR-0036 第7項）:

1. **読む前の照合**（何も読まない。W3）: 元の版が承認済みで中身が識別子と合う（研究の run の読む口
   `load_swap_table` と同じ検査）、封印の部分が未取り込み、取得の記録の写し
   （`docs/data/oanda_swap_fetch_<取得日>/manifest.json`）の SHA-256・行の数・日付の範囲が元の版の
   記録と同じ、取り込みの規則（`configs/swap/oanda_tokyo_v1.yaml`）が元の版の規則と同じ、カレンダーが
   `fx_ny17_oanda` 版 2（仮置き 26【決定】）、窓の設定に取得の開始時点がある。
2. **許可**: 承認済みの許可の定義 `oanda_swap_sealed_accept`（`configs/quality_checks/`）の下で、
   原ファイル 1 本（保存先と SHA-256）だけを対象に、閲覧の記録の開始の行を書いてから読む。
3. **ツール**（許可の下）: 原ファイルを読み（許可が覆うことを読む前に確かめる）、封印の部分の行の
   ハッシュを元の版の記録と照らし（仮置き 151）、検査と区切り
   （`marketdata.application.swap_sealed_intake`）、後継の版のファイルを組み立ての途中のフォルダに
   書く。検査 1・2・3・10 に失敗すれば何も書かない。
4. **終了の行**を書けたときだけ、組み立てたフォルダを最終の名前
   （`data/swap_tables/<後継の版の識別子>/`）に移す。書けなければ組み立てたフォルダを消し、結果を
   出さない（W2）。

消費の記録は書かない（仮置き 157）。研究の run は後継の版の `sealed/` を開かない（
`load_swap_table`）。

**値を出さない**（D29 §3.9.6、仮置き 154・155【決定】）: 結果・報告・manifest・例外の文に出すのは、
封印の部分について検査の番号と合否・警告の有無・行の数・日付の範囲（元の版の記録）・ハッシュ・partition
の数だけ。封印の部分を読む処理の中の、本基盤が値を含めないと決めた例外（`SealedSwapStop`・
`HoldoutAccessViolation`）のほかは、文を出さずに種類と処理の名前だけの `SealedSwapStop` に置き換え
る。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.sealed_window import SEALED_WINDOW_PATH, load_sealed_window
from odyssey_fx.app.config.swap_rules import Rules, RulesError, load_rules
from odyssey_fx.app.quality_check import run_quality_check
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.quality_permit import SWAP_SEALED_RAW_ROOT as SWAP_RAW_ROOT
from odyssey_fx.evaluation.domain.quality_permit import QualityCheckRequest
from odyssey_fx.marketdata.adapters.swap_table_store import (
    discard_staged,
    load_swap_table,
    publish_staged,
    read_permitted_raw,
    read_table_bytes,
    sealed_report_html,
    stage_sealed_successor,
)
from odyssey_fx.marketdata.application.swap_sealed_intake import (
    SealedBuild,
    SealedCheckResults,
    build_sealed_part,
)
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES, SEALED_RESEARCH_UNTIL
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, SealedSwapStop
from odyssey_fx.marketdata.domain.quality_access import (
    SWAP_SEALED_OUTPUT_KINDS,
    AccessPeriod,
    QualityCheckKind,
    QualityReadPermit,
    RawFileTarget,
    ToolRef,
)
from odyssey_fx.marketdata.domain.swap_table import (
    SEALED_INGESTED,
    SEALED_NOT_INGESTED,
    SwapTable,
    SwapTableRef,
    TableRow,
    identity_material,
    version_id,
)

__all__ = [
    "SWAP_RAW_ROOT",
    "SWAP_RULES_PATH",
    "SWAP_SEALED_CALENDAR_PATH",
    "SWAP_SEALED_CONFIG_FILES",
    "SWAP_SEALED_TOOL",
    "SealedSwapAccepted",
    "SealedSwapFailed",
    "SwapSealedRefused",
    "accept_sealed_swap",
    "swap_raw_location",
    "swap_sealed_config_digest",
]

#: 許可の定義のツールの名前と版（`configs/quality_checks/oanda_swap_sealed_accept.yaml`）。
SWAP_SEALED_TOOL: Final = ToolRef(name="oanda_swap_sealed_accept", version="1")
#: 取り込みの規則（研究の期間の取り込みと同じファイル。D29 §3.8.3）。
SWAP_RULES_PATH: Final = Path("configs") / "swap" / "oanda_tokyo_v1.yaml"
#: 封印の部分の日替わりを数えるカレンダー（`fx_ny17_oanda` 版 2。仮置き 26【決定】）。
SWAP_SEALED_CALENDAR_PATH: Final = Path("configs") / "calendars" / "fx_ny17_oanda_v2.yaml"
SWAP_SEALED_CALENDAR: Final = ("fx_ny17_oanda", 2)
#: 設定のダイジェストの材料（D29 §3.9.4。取り込みの規則・カレンダー版 2・封印の窓の設定）。
SWAP_SEALED_CONFIG_FILES: Final = (SWAP_RULES_PATH, SWAP_SEALED_CALENDAR_PATH, SEALED_WINDOW_PATH)
#: 原ファイルの名前（D29 §3.2。取り込みのツールの `tools/ops/swap_ingest/store.py` と同じ）。保存先
#: `SWAP_RAW_ROOT` は品質の許可の `SWAP_SEALED_RAW_ROOT` の import の別名（D35 の PR 3-1。別名の
#: まま参照できるよう `__all__` に載せる）。
SWAP_SOURCE_FILE_NAME: Final = "Tokyo-mt4-and-mt5swaps.csv"
#: 値の版の manifest の形（取り込みのツールと同じ。`tools/ops/swap_ingest/stages.py`）。
VERSION_MANIFEST_SCHEMA: Final = "odyssey.swap_table.manifest.v1"
#: 封印の部分の検査の報告の形。
SEALED_REPORT_SCHEMA: Final = "odyssey.swap_table.sealed_check_report.v1"

_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_FETCH_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")

#: 封印の部分を読む処理の中で、文をそのまま出してよい例外（文に値・日付・行番号・形を含めない）。
_VALUE_FREE_ERRORS: Final = (SealedSwapStop, HoldoutAccessViolation)


class SwapSealedRefused(ConfigError):
    """封印の部分の取り込みを始めない（読む前の照合に外れた。何も読まない・書かない）。"""


@dataclass(frozen=True, slots=True)
class SealedSwapAccepted:
    """後継の版を書いた（確定・未承認）。値は持たない。"""

    version_id: str
    research_part_digest: str
    base: str
    access_id: str
    checks: SealedCheckResults
    partitions: int
    sealed_rows: int
    directory: Path


@dataclass(frozen=True, slots=True)
class SealedSwapFailed:
    """検査 1・2・3・10 のどれかに失敗し、何も書かなかった（番号と合否だけ）。"""

    base: str
    access_id: str
    checks: SealedCheckResults


def swap_raw_location(fetch_date: str) -> str:
    """原ファイルの保存先（リポジトリのルートディレクトリからの POSIX 相対パス）。"""
    if not _FETCH_DATE.fullmatch(fetch_date):
        raise SwapSealedRefused(f"取得日 {fetch_date!r} は YYYY-MM-DD で渡すこと")
    return "/".join((*SWAP_RAW_ROOT, fetch_date, SWAP_SOURCE_FILE_NAME))


def _file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        raise SwapSealedRefused(f"{path} が読めない（{type(error).__name__}）") from None


def swap_sealed_config_digest(repo_root: Path) -> str:
    """許可の定義の設定のダイジェスト（D29 §3.9.4。価格の受入れと同じ形）。

    固定したファイル（取り込みの規則・カレンダー版 2・封印の窓の設定）の保存先と SHA-256 の正規化
    JSON の SHA-256。1 バイトでも変われば値が変わり、許可の定義（人間が merge で承認したもの）と一致
    しなくなる（ADR-0036 第4項）。
    """
    root = Path(repo_root)
    payload = {path.as_posix(): _file_sha256(root / path) for path in SWAP_SEALED_CONFIG_FILES}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SwapSealedRefused(f"{label}が読めない: {path}（{type(error).__name__}）") from None
    if not isinstance(payload, dict):
        raise SwapSealedRefused(f"{label}の形が違う: {path}")
    return payload


@dataclass(frozen=True, slots=True)
class _Base:
    table: SwapTable
    manifest: dict[str, Any]
    identity: dict[str, Any]
    sealed_record: dict[str, Any]


def _load_base(tables_root: Path, base: str) -> _Base:
    """W3: 元の版が承認済みで中身が識別子と合い、封印の部分が未取り込み（D29 §3.9.5）。"""
    if not _HEX64.fullmatch(base):
        raise SwapSealedRefused("--base は値の版の識別子（16 進 64 文字）で渡すこと")
    manifest = _read_json(tables_root / base / "manifest.json", "元の版の manifest ")
    try:
        ref = SwapTableRef(
            version_id=base, research_part_digest=str(manifest.get("research_part_digest"))
        )
    except KernelValueError as error:
        raise SwapSealedRefused(f"元の版の参照が作れない: {error}") from None
    loaded = load_swap_table(tables_root, ref)
    if not isinstance(loaded, SwapTable):
        raise SwapSealedRefused(
            f"元の版が読めない（承認前・識別子と中身が合わないなど）: {loaded.cause}"
        )
    identity = manifest["identity"]
    if identity.get("sealed_part") != {"status": SEALED_NOT_INGESTED}:
        raise SwapSealedRefused(
            "元の版の封印の部分が未取り込みでない。後継の版は封印の部分が未取り込みの版から作る"
            "（D29 仮置き 151）"
        )
    record = manifest.get("sealed_part")
    if (
        not isinstance(record, dict)
        or record.get("status") != SEALED_NOT_INGESTED
        or not isinstance(record.get("sha256"), str)
        or not _HEX64.fullmatch(record["sha256"])
        or not isinstance(record.get("rows"), int)
        or record["rows"] < 1
    ):
        raise SwapSealedRefused(
            "元の版の manifest に封印の部分の行のハッシュと行の数の記録が無い（D29 仮置き 151）"
        )
    return _Base(table=loaded, manifest=manifest, identity=identity, sealed_record=record)


def _require_fetch_record(repo_root: Path, base: _Base, fetch_date: str) -> str:
    """W3: 取得の記録の写しと元の版の記録が同じ原ファイルを指す。原ファイルの SHA-256 を返す。

    取得の記録の写しは封印の部分の行のハッシュを持たないので、封印の部分の行のハッシュは元の版の
    manifest の記録（取り込みのツールが同じ原ファイルから作ったもの）と照らす（ツールの中）。取得の
    記録の写しとは、ファイル全体の SHA-256 と、封印の部分の行の数・日付の範囲を照らす（PR 2b-1 の仮
    置き）。
    """
    source = base.manifest.get("source")
    if not isinstance(source, dict) or source.get("fetch_date") != fetch_date:
        raise SwapSealedRefused(
            f"元の版の原ファイルの取得日が {fetch_date} でない（D29 仮置き 151。元の版を作った"
            "原ファイルから作る）"
        )
    path = repo_root / "docs" / "data" / f"oanda_swap_fetch_{fetch_date}" / "manifest.json"
    record = _read_json(path, "取得の記録の写し ")
    digest = record.get("sha256")
    if (
        not isinstance(digest, str)
        or digest != base.identity.get("source_sha256")
        or digest != source.get("sha256")
    ):
        raise SwapSealedRefused(
            "原ファイルの SHA-256 が、取得の記録の写しと元の版の記録とで違う（D29 仮置き 151）"
        )
    # 受け取りの段は保存先をリポジトリのルートディレクトリからの相対パスで書くが、ルートディレクトリ
    # の外に解決されたときは絶対パスで書く（`tools/ops/swap_ingest/store.py` の
    # `Layout.relative`）。どちらも末尾が保存先と同じなら合う。
    location = swap_raw_location(fetch_date)
    raw_copy = record.get("raw_copy")
    if not isinstance(raw_copy, str) or not (
        raw_copy == location or raw_copy.endswith("/" + location)
    ):
        raise SwapSealedRefused(f"取得の記録の写しの原ファイルの保存先が違う: {path}")
    rows = record.get("rows")
    sealed = rows.get("from_2024_01_01") if isinstance(rows, dict) else None
    keys = ("rows", "first_date", "last_date")
    if not isinstance(sealed, dict) or any(
        sealed.get(key) != base.sealed_record.get(key) for key in keys
    ):
        raise SwapSealedRefused(
            "封印の部分の行の数か日付の範囲が、取得の記録の写しと元の版の記録とで違う"
            "（D29 仮置き 151）"
        )
    return digest


def _require_rules(rules: Rules, base: _Base) -> Mapping[str, Any]:
    if rules.symbol_map is None or rules.abs_limits is None:
        raise SwapSealedRefused(
            "取り込みの規則の通貨ペアの対応の表か検査 7 の上限が未設定（D29 §3.8.6）"
        )
    if base.identity.get("rules") != {"id": rules.rules_id, "version": rules.version}:
        raise SwapSealedRefused("取り込みの規則の識別と版が、元の版の規則と違う")
    if base.identity.get("symbol_map") != dict(rules.symbol_map):
        raise SwapSealedRefused("取り込みの規則の通貨ペアの対応の表が、元の版と違う")
    return rules.symbol_map


def _load_calendar(repo_root: Path) -> TradingCalendar:
    calendar = load_calendar(repo_root / SWAP_SEALED_CALENDAR_PATH)
    if (calendar.id, calendar.version) != SWAP_SEALED_CALENDAR:
        raise SwapSealedRefused(
            f"{SWAP_SEALED_CALENDAR_PATH} が fx_ny17_oanda 版 2 でない（D29 仮置き 26）"
        )
    return calendar


def _guard[T](step: str, run: Callable[[], T]) -> T:
    """封印の部分を読む処理の例外の文から値を除く（D29 §3.9.6、仮置き 155【決定】）。"""
    try:
        return run()
    except _VALUE_FREE_ERRORS:
        raise
    except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
        raise SealedSwapStop(
            f"{type(error).__name__} while {step}; the message is withheld because it may carry"
            " values, dates or lines of the rows from 2024-01-01 (D29 仮置き 155)"
        ) from None


def _rows_of(table: SwapTable) -> list[TableRow]:
    return [
        TableRow(
            trade_date=key[0],
            symbol=key[1],
            side=key[2],
            value=value.value,
            assumed=value.assumed,
        )
        for key, value in table.values.items()
    ]


def _report(
    *,
    base: _Base,
    base_id: str,
    fetch_date: str,
    access_id: str,
    calendar: TradingCalendar,
    build: SealedBuild,
    successor: str | None,
    successor_digest: str | None,
) -> dict[str, Any]:
    """検査の報告（値を含めない。D29 §3.9.6）。"""
    record = base.sealed_record
    partitions = build.ingested.partitions if build.ingested is not None else ()
    return {
        "schema": SEALED_REPORT_SCHEMA,
        "verdict": "PASSED" if build.checks.passed else "FAILED",
        "failed_checks": list(build.checks.failed_checks()),
        "checks": build.checks.record(),
        "base": {
            "id": base_id,
            "research_part_digest": base.manifest["research_part_digest"],
        },
        "successor": None
        if successor is None
        else {"id": successor, "research_part_digest": successor_digest},
        "research_part_digest_unchanged": None
        if successor_digest is None
        else successor_digest == base.manifest["research_part_digest"],
        "source": {
            "fetch_date": fetch_date,
            "sha256": base.identity["source_sha256"],
        },
        "sealed_source": {
            "rows": record["rows"],
            "first_date": record.get("first_date"),
            "last_date": record.get("last_date"),
            "sha256": record["sha256"],
        },
        "calendar": {"id": calendar.id, "version": calendar.version},
        "partitions": {
            "files": len(partitions),
            "rows": sum(entry.rows for entry in partitions),
        },
        "quality_access_id": access_id,
    }


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def accept_sealed_swap(
    *,
    repo_root: Path,
    base: str,
    fetch_date: str,
    now: Callable[[], UtcTime] | None = None,
    new_id: Callable[[], str] | None = None,
) -> SealedSwapAccepted | SealedSwapFailed:
    """封印の部分を足した後継の版（確定・未承認）を書く（モジュールの説明文の手順）。

    許可が出ない・記録に失敗したときは何も読まずに `QualityCheckRefused` を送出する。読む前の照合に
    外れたら `SwapSealedRefused`、封印の部分を読んだ後に止めたら `SealedSwapStop`（どちらも何も書
    かない）。
    """
    root = Path(repo_root)
    tables_root = root / "data" / "swap_tables"
    location = swap_raw_location(fetch_date)
    found = _load_base(tables_root, base)
    source_sha256 = _require_fetch_record(root, found, fetch_date)
    try:
        rules = load_rules(root / SWAP_RULES_PATH)
    except RulesError as error:
        raise SwapSealedRefused(f"取り込みの規則の誤り: {error}") from None
    symbol_map = _require_rules(rules, found)
    assert rules.abs_limits is not None  # noqa: S101 - _require_rules で確かめた
    calendar = _load_calendar(root)
    window = load_sealed_window(root / SEALED_WINDOW_PATH)
    if window.acquisition_start is None:
        raise SwapSealedRefused(
            "窓の設定の取得の開始時点が空。封印の区分の境界が決まらないので読まない"
            "（ADR-0038 第1項）"
        )
    request = QualityCheckRequest(
        tool=SWAP_SEALED_TOOL,
        config_digest=swap_sealed_config_digest(root),
        check_kind=QualityCheckKind.ACCEPTANCE,
        classes=OANDA_SEALED_CLASSES,
        period=AccessPeriod(start=SEALED_RESEARCH_UNTIL, end=None),
        targets=(RawFileTarget(location=location, sha256=source_sha256, symbol=None),),
        output_kinds=SWAP_SEALED_OUTPUT_KINDS,
    )
    table_entry = found.manifest.get("table")
    if not isinstance(table_entry, dict) or not isinstance(table_entry.get("sha256"), str):
        raise SwapSealedRefused("元の版の manifest に table.csv のハッシュの記録が無い")
    base_rows = _rows_of(found.table)
    staged: list[Path] = []

    def tool(permit: QualityReadPermit) -> SealedSwapAccepted | SealedSwapFailed:
        data = _guard(
            "reading the raw file",
            lambda: read_permitted_raw(root, location, source_sha256, permit),
        )
        build = _guard(
            "checking and splitting the rows from 2024-01-01",
            lambda: build_sealed_part(
                data,
                expected_sealed_sha256=found.sealed_record["sha256"],
                symbols=rules.symbols,
                symbol_map=symbol_map,
                abs_limits=rules.abs_limits or {},
                assumed_until=rules.assumed_period_end,
                calendar=calendar,
                boundaries=window.boundaries,
            ),
        )
        if build.ingested is None:
            return SealedSwapFailed(base=base, access_id=permit.access_id, checks=build.checks)
        return _guard(
            "writing the successor version",
            lambda: _stage(permit, build),
        )

    def _stage(permit: QualityReadPermit, build: SealedBuild) -> SealedSwapAccepted:
        assert build.ingested is not None  # noqa: S101 - 呼び出し側で確かめた
        identity = found.identity
        new_identity = identity_material(
            base_rows,
            source_sha256=identity["source_sha256"],
            rules_id=identity["rules"]["id"],
            rules_version=identity["rules"]["version"],
            calendar_id=identity["calendar"]["id"],
            calendar_version=identity["calendar"]["version"],
            symbol_map=identity["symbol_map"],
            periods=identity["period_table"],
            early_period_method=identity["early_period_method"],
            sealed_status=SEALED_INGESTED,
            sealed_part=build.ingested,
        )
        successor = version_id(new_identity)
        digest = new_identity["research_part_digest"]
        if digest != found.manifest["research_part_digest"]:
            raise SealedSwapStop(
                "the research-period digest of the successor differs from the base version"
                " (D29 §3.9.5); nothing was written"
            )
        table_bytes = read_table_bytes(tables_root, base, table_entry["sha256"])
        report = _report(
            base=found,
            base_id=base,
            fetch_date=fetch_date,
            access_id=permit.access_id,
            calendar=calendar,
            build=build,
            successor=successor,
            successor_digest=digest,
        )
        report_bytes = _json_bytes(report)
        manifest = _manifest(found, base, successor, new_identity, build, report_bytes, permit)
        files: dict[str, bytes] = {
            "table.csv": table_bytes,
            "check_report.json": report_bytes,
            "check_report.html": sealed_report_html(report).encode("utf-8"),
            "manifest.json": _json_bytes(manifest),
        }
        for item in build.files:
            files[item.entry.relative_path] = item.data
        staged.append(stage_sealed_successor(tables_root, successor, files=files))
        return SealedSwapAccepted(
            version_id=successor,
            research_part_digest=digest,
            base=base,
            access_id=permit.access_id,
            checks=build.checks,
            partitions=len(build.ingested.partitions),
            sealed_rows=found.sealed_record["rows"],
            directory=tables_root / successor,
        )

    try:
        if now is None or new_id is None:
            result = run_quality_check(repository_root=root, request=request, tool=tool)
        else:
            result = run_quality_check(
                repository_root=root, request=request, tool=tool, now=now, new_id=new_id
            )
    except BaseException:
        # ツールが止まった・終了の行を書けなかったときは、組み立てたフォルダを消し結果を出さない
        # （W2）。
        for staging in staged:
            discard_staged(staging)
        raise
    if isinstance(result, SealedSwapAccepted):
        publish_staged(staged[0], result.directory)
    return result


def _manifest(
    found: _Base,
    base: str,
    successor: str,
    identity: dict[str, Any],
    build: SealedBuild,
    report_bytes: bytes,
    permit: QualityReadPermit,
) -> dict[str, Any]:
    """後継の版の manifest（D29 §3.9.5、仮置き 154【決定】。値・0 で埋めた件数・比を含めない）。"""
    assert build.ingested is not None  # noqa: S101 - 呼び出し側で確かめた
    base_manifest = found.manifest
    record = found.sealed_record
    manifest: dict[str, Any] = {
        "schema": VERSION_MANIFEST_SCHEMA,
        "id": successor,
        "identity": identity,
        "research_part_digest": identity["research_part_digest"],
        "source": base_manifest.get("source"),
        "base": {"id": base, "research_part_digest": base_manifest["research_part_digest"]},
        "table": base_manifest.get("table"),
        "zero_filled_counts": base_manifest.get("zero_filled_counts"),
        "period_table": base_manifest.get("period_table"),
        "early_period_method": base_manifest.get("early_period_method"),
        "sealed_part": {
            "status": SEALED_INGESTED,
            "source": {
                "rows": record["rows"],
                "first_date": record.get("first_date"),
                "last_date": record.get("last_date"),
                "sha256": record["sha256"],
            },
            "calendar": {
                "id": build.ingested.calendar_id,
                "version": build.ingested.calendar_version,
            },
            "partitions": {
                "files": len(build.ingested.partitions),
                "rows": sum(entry.rows for entry in build.ingested.partitions),
            },
            "checks": build.checks.record(),
            "quality_access_id": permit.access_id,
        },
        "check_report": {
            "file": "check_report.json",
            "sha256": hashlib.sha256(report_bytes).hexdigest(),
        },
        "approval": None,
    }
    if "early_period" in base_manifest:
        manifest["early_period"] = base_manifest["early_period"]
    return manifest
