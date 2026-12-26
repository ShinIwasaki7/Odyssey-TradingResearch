"""幅の表の封印の部分（2024-01-01 以降）の取り込みの結線（D50 第6.3節・第11節の PR 7）。

承認済みの研究期間の表の版（元の版）に、封印の区分の 1 分足（取り込み済みの partition）のスプレッド
の列から作った系列と、終わりの週ごとの日数の合否を足した**後継の版**（確定・未承認）を書く。業務の
規則は `marketdata`（`spread_sealed_intake`）が持ち、ここは設定・元の版・snapshot・関所（ADR-0036）
をつなぐだけ。形はスワップの封印の部分（`app.swap_sealed`。D29 第3.9節）と同じ。

**3 つの場所**（v0.22。封印の取り込みの走りの前の確認ページの答え）:

- `repo_root`: 設定・許可の定義・閲覧の記録。走らせたコードと同じ作業フォルダに限る。
- `material_root`: 封印の 1 分足（`data/snapshots`）と元の表の版（`data/spread_tables`）。
  値も記録もここから読み、何も書かない。
- `successor_root`: 後継の版を書く、版管理の外の新しいフォルダ。版管理のフォルダの中か、もうある
  フォルダを指したら、読む前（閲覧の記録の開始の行より前）に断る。正式の置き場には書かない。

手順（fail-closed。ADR-0036 第7項）:

1. **読む前の照合**（封印の partition を 1 つも開かない）: 元の版が承認済みで封印の部分が未取り込
   み、元の版を作った道具と共通のコードの組が数え方を比べ済みの物で、
   分け方が全期間 1 つ、補正が決定どおりの形（倍
   率・全体で 1 つ・通貨ごと）で補正の値のファイルのハッシュが合う、銘柄の設定が元の版を作ったとき
   と同じ、標準の組の承認済みの partition が封印の期間の最初の週から 8 通貨で抜けなくそろう。
2. **許可**: 許可の定義 `oanda_spread_sealed_accept` の下で、閲覧の記録の開始の行を書いてから読む。
   必要な日数の設定・カレンダー・窓の設定の 1 バイトでも変われば、関所は許可を出さない。
3. **道具**（許可の下）: 系列と合否を作り、後継の版を組み立ての途中の置き場に書く。日数が足りない通
   貨があっても止めず、合否に「足りない」と書く（確認ページ 2 回目の答え 3 = A）。
4. **終了の行**を書けたときだけ、最終の名前（`<successor_root>/<後継の版の識別子>/`）に移す。

走らせたコードのコミットは、後継の版の記録の外側の欄 `built_from` に書く（識別の材料に入れない。形は
研究期間の表と同じ）。読めなければ、封印を読む前に止める。

消費の記録は書かない（決定 P14）。合否は**最終検証の分だけ**で、前向き検証には使わない。

**値も件数も出さない**（第6.3.1節の B4、決定 P9・P15）: 結果・manifest・例外の文に出すのは、ファイ
ルの数・日付の範囲・ハッシュ・合否・識別子だけ。封印の部分を読み始めた後の、本基盤が値を含めないと
決めた例外のほかは、種類と処理の名前だけの `SealedSpreadStop` に置き換える。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.sealed_window import (
    SEALED_WINDOW_PATH,
    SealedWindowConfig,
    load_sealed_window,
)
from odyssey_fx.app.config.spread_sealed import (
    SEALED_REQUIRED_DAYS_PATH,
    load_sealed_required_days,
)
from odyssey_fx.app.config.symbols import load_symbol_spec
from odyssey_fx.app.quality_check import run_quality_check
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.quality_permit import (
    SEALED_INTAKE_SYMBOLS,
    QualityCheckRequest,
)
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.adapters.spread_table_store import (
    discard_version,
    load_spread_table,
    publish_version,
    read_recorded_file,
    stage_version,
)
from odyssey_fx.marketdata.application.spread_sealed_intake import (
    MinutePartition,
    SealedSeriesBuild,
    build_sealed_series,
    choose_weeks,
)
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES, SEALED_RESEARCH_UNTIL
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.errors import SealedSpreadStop
from odyssey_fx.marketdata.domain.quality_access import (
    AccessPeriod,
    PartitionTarget,
    QualityCheckKind,
    QualityOutputKind,
    QualityReadPermit,
    ToolRef,
)
from odyssey_fx.marketdata.domain.series import PriceBasis
from odyssey_fx.marketdata.domain.spread_sealed import (
    PURPOSE_FINAL_VALIDATION,
    SEALED_INGESTED,
    spread_sealed_part_of,
    successor_identity,
)
from odyssey_fx.marketdata.domain.spread_table import (
    MANIFEST_SCHEMA,
    TABLE_FILE,
    SpreadTable,
    SpreadTableRef,
    version_id,
)
from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant

__all__ = [
    "CODE_ROOT",
    "COMPARED_RESEARCH_TOOLS",
    "SPREAD_SEALED_CALENDAR_PATH",
    "SPREAD_SEALED_CONFIG_FILES",
    "SPREAD_SEALED_OUTPUT_KINDS",
    "SPREAD_SEALED_TOOL",
    "SealedSpreadAccepted",
    "SpreadSealedRefused",
    "accept_sealed_spread",
    "require_outside_git",
    "research_code_digest",
    "spread_sealed_config_digest",
]

#: 許可の定義の道具の名前と版（`configs/quality_checks/oanda_spread_sealed_accept.yaml`）。
#: マスの数え方・欠けの扱い・補正の当て方など、合否か系列が変わる直しをしたら版を上げ、
#: 許可の定義も直す（D50 第6.3.1節）。
#: 規則のコードのハッシュは tests/unit/app/test_spread_sealed_rules.py が固定する。
SPREAD_SEALED_TOOL: Final = ToolRef(name="oanda_spread_sealed_accept", version="1")
#: 数え方を比べ済みの、研究期間の表の道具（`tools/survey/spread_table.py`）と、値を決める共通の
#: コード 7 ファイルの組。1 つの組を 1 つのハッシュ（`research_code_digest`）で書く。元の表の版を
#: 作った組がこの中に無ければ、封印を読む前に止める（PR 7 の確認ページ 5 回目の答え 2 = A と、
#: 「表の記録に共通のコードを残すか」の答え = A）。組の中身のハッシュと直し方の決まりは
#: tests/unit/app/test_spread_sealed_rules.py と D50 第6.3.1節。
COMPARED_RESEARCH_TOOLS: Final = frozenset(
    {"a0a50e012dd8beb06661868371326b9a468460b6982fe714950c0e4c85252d19"}
)
#: 封印の期間のカレンダー（`fx_ny17_oanda` 版 2。確認ページ 1 回目の軽い a）。
SPREAD_SEALED_CALENDAR_PATH: Final = Path("configs") / "calendars" / "fx_ny17_oanda_v2.yaml"
SPREAD_SEALED_CALENDAR: Final = ("fx_ny17_oanda", 2)
#: 許可の定義の設定のダイジェストの材料（必要な日数・カレンダー・窓の設定）。
SPREAD_SEALED_CONFIG_FILES: Final = (
    SEALED_REQUIRED_DAYS_PATH,
    SPREAD_SEALED_CALENDAR_PATH,
    SEALED_WINDOW_PATH,
)
#: 出してよい物。`COUNTS` はファイルの数だけに使う（確認ページ 2 回目の軽い b）。区間は出さない。
SPREAD_SEALED_OUTPUT_KINDS: Final = frozenset(
    {
        QualityOutputKind.COUNTS,
        QualityOutputKind.HASHES,
        QualityOutputKind.PASS_FAIL,
        QualityOutputKind.TIMES,
    }
)
#: 決定した補正の形（倍率・全体で 1 つ、tick のある通貨は自分の通貨で測る。D50 第0.3節の PR 1 の
#: 確認ページ 2 回目の 3・4）。これ以外の形の表の版からは作らない。
_CORRECTION_FORM: Final = "ratio_global"
_CORRECTION_POOLING: Final = "per_pair"

#: このコードのある作業フォルダ（コミットを読む所）と、依存を固定するファイル。
CODE_ROOT: Final = Path(__file__).resolve().parents[3]
_LOCK_FILE: Final = "uv.lock"

_SYMBOLS: Final = tuple(sorted(str(symbol) for symbol in SEALED_INTAKE_SYMBOLS))
_SCOPE_NOTE: Final = (
    "合否は最終検証の分だけ。区間が封印の期間の最初の週から始まるときにだけ使える。"
    "前向き検証の週と必要な日数は、前向き検証のコマンドの設計で決める（D50 の実装 PR 7 の確認ページ"
    " 2 回目の答え 5）"
)


class SpreadSealedRefused(ConfigError):
    """封印の部分の取り込みを始めない（読む前の照合に外れた。封印の partition を開かない）。"""


@dataclass(frozen=True, slots=True)
class SealedSpreadAccepted:
    """後継の版を書いた（確定・未承認）。値も件数（ファイルの数を除く）も持たない。"""

    version_id: str
    research_part_digest: str
    base: str
    access_id: str
    files: int
    first: UtcTime
    last: UtcTime
    #: 通貨ごとの、取り込んだ最後の週で終わるときの合否。
    sufficient: Mapping[str, bool]
    directory: Path

    def __post_init__(self) -> None:
        # 渡された写像の写しを、読み取り専用にして持つ（後から合否を書き換えられない）。
        object.__setattr__(self, "sufficient", MappingProxyType(dict(self.sufficient)))


@dataclass(frozen=True, slots=True)
class _Base:
    table: SpreadTable
    manifest: dict[str, Any]
    identity: dict[str, Any]
    directory: Path
    correction: bytes
    ratios: Mapping[str, Fraction]


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        raise SpreadSealedRefused(f"{path} が読めない（{type(error).__name__}）") from None


def spread_sealed_config_digest(repo_root: Path) -> str:
    """許可の定義の設定のダイジェスト（スワップの `swap_sealed_config_digest` と同じ計算）。"""
    root = Path(repo_root)
    payload = {path.as_posix(): _sha256(root / path) for path in SPREAD_SEALED_CONFIG_FILES}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def research_code_digest(inputs: Mapping[str, Any]) -> str | None:
    """表の版の記録（識別の材料の `inputs`）の、道具と共通のコードのハッシュを 1 つにまとめた値。

    ファイルの名前もハッシュに入るので、ファイルが 1 つ増えても減っても別の値になる。共通のコードの
    記録が無い（残す前の道具で作った）か、形が違えば `None`。
    """
    tool, shared = inputs.get("tool_sha256"), inputs.get("shared_code_sha256")
    if not isinstance(tool, str) or not isinstance(shared, dict) or not shared:
        return None
    text = json.dumps(
        {"tool_sha256": tool, "shared_code_sha256": shared}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def require_outside_git(folder: Path) -> Path:
    """版管理のフォルダの中を断る（まだ無いフォルダは、ある所まで上って見る）。"""
    resolved = Path(folder).resolve()
    if any((parent / ".git").exists() for parent in (resolved, *resolved.parents)):
        raise SpreadSealedRefused(
            "後継の版の置き場が、版管理のフォルダの中にある。作業フォルダの外の新しいフォルダにする"
        )
    return resolved


def _new_place(successor_root: Path) -> Path:
    """後継の版を書く置き場（まだ無いフォルダだけ。前の走りの残りに混ぜない）。"""
    place = require_outside_git(successor_root)
    if place.exists() or Path(successor_root).is_symlink():
        raise SpreadSealedRefused(
            "後継の版の置き場がもうある。走りごとに、まだ無いフォルダを渡す（何も書いていない）"
        )
    return place


def _built_from(code_root: Path) -> dict[str, Any]:
    """走らせたコードのコミットなどの手がかり（記録だけ。研究期間の表の `built_from` と同じ形）。

    読めなければ、封印を読む前に止める。版管理に入っていないファイルは、直しの有無に数えない。
    """

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=code_root, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        commit = git("rev-parse", "HEAD")
        changed = bool(git("status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.CalledProcessError):
        raise SpreadSealedRefused(
            "走らせたコードのコミットが読めない。後継の版の記録に残せないので、読む前に止めた"
        ) from None
    return {
        "git_commit": commit,
        "uncommitted_changes": changed,
        "dependency_lock": {"path": _LOCK_FILE, "sha256": _sha256(code_root / _LOCK_FILE)},
    }


def _load_base(tables_root: Path, base: str) -> _Base:
    """元の版（承認済み・封印の部分は未取り込み）と補正の値を、ハッシュを確かめて読む。"""
    directory = tables_root / base
    try:
        ref_text = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        ref = SpreadTableRef(version_id=base, research_part_digest=ref_text["research_part_digest"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SpreadSealedRefused(
            f"元の表の版 {base!r} の manifest が読めない（{type(error).__name__}）"
        ) from None
    table = load_spread_table(tables_root, ref)
    if not isinstance(table, SpreadTable):
        raise SpreadSealedRefused(f"元の表の版が使えない（承認前など）: {table.cause}")
    identity = ref_text["identity"]
    try:
        ingested = spread_sealed_part_of(identity) is not None
    except KernelValueError as error:
        raise SpreadSealedRefused(f"元の表の版の封印の部分の形が違う: {error}") from None
    if ingested:
        raise SpreadSealedRefused(
            "元の表の版に封印の部分がもうある。後継の版は、研究期間だけの表の版から作り直す"
        )
    if set(table.symbols) != set(_SYMBOLS):
        raise SpreadSealedRefused("元の表の版が 8 通貨をちょうど持っていない")
    if research_code_digest(identity.get("inputs", {})) not in COMPARED_RESEARCH_TOOLS:
        raise SpreadSealedRefused(
            "元の表の版を作った道具か共通のコードが、数え方を比べ済みの組と違う（記録が無いときも"
            "含む）。封印の期間の数え方が研究期間と同じと言えないので止めた（D50 第6.3.1節の B3）"
        )
    if any(partition.period_split != "all" for partition in table.partitions.values()):
        raise SpreadSealedRefused(
            "元の表の版に、期間を年ごとに分けた通貨がある。封印の期間の年は研究期間の表の分け方では"
            "表せないので止めた（人間に問う）"
        )
    try:
        correction = read_recorded_file(directory, ref_text.get("correction"))
    except SealedSpreadStop as stopped:
        raise SpreadSealedRefused(f"補正の値のファイルが使えない: {stopped}") from None
    return _Base(
        table=table,
        manifest=ref_text,
        identity=identity,
        directory=directory,
        correction=correction,
        ratios=_ratios(table, identity, correction),
    )


def _ratios(
    table: SpreadTable, identity: Mapping[str, Any], correction: bytes
) -> dict[str, Fraction]:
    """通貨ごとの補正の倍率（承認済みの版の補正の値から。値は表示しない）。"""
    params = identity["params"]
    if (params.get("correction_form"), params.get("correction_pooling")) != (
        _CORRECTION_FORM,
        _CORRECTION_POOLING,
    ):
        raise SpreadSealedRefused(
            "元の表の版の補正の形が、決定（倍率・全体で 1 つ・tick のある通貨は自分の通貨で"
            "測る）と違う"
        )
    own = identity.get("inputs", {}).get("tick_files")
    if not isinstance(own, dict) or not own:
        raise SpreadSealedRefused("元の表の版に、tick のある通貨の記録が無い")
    try:
        by_kind = json.loads(correction)["correction"]
        out: dict[str, Fraction] = {}
        for symbol, partition in table.partitions.items():
            scopes = by_kind[partition.kind_set]
            # tick のある通貨は自分の通貨の値だけを使い、無ければ止める（まとめた値に代えない）。
            ((key, value),) = (
                (item["key"], item["value"])
                for item in scopes[symbol if symbol in own else "pooled"]
            )
            if key is not None:
                raise ValueError
            out[symbol] = Fraction(value)
            if out[symbol] <= 0:
                raise ValueError
    except (ValueError, KeyError, TypeError, ZeroDivisionError):
        raise SpreadSealedRefused(
            "補正の値のファイルの形が違うか、使う通貨の値が無い（値は出さない）"
        ) from None
    return out


def _points(root: Path, identity: Mapping[str, Any]) -> dict[str, Decimal]:
    """銘柄の価格の刻み（元の版を作ったときと同じ設定のファイルだけを使う）。"""
    recorded = identity.get("inputs", {}).get("symbols")
    points: dict[str, Decimal] = {}
    for symbol in _SYMBOLS:
        path = root / "configs" / "symbols" / f"{symbol}.yaml"
        if not isinstance(recorded, dict) or recorded.get(symbol) != _sha256(path):
            raise SpreadSealedRefused(
                f"{symbol} の銘柄の設定が、元の表の版を作ったときの記録と違う（人間に問う）"
            )
        points[symbol] = load_symbol_spec(path).price_tick
    return points


def _calendar(root: Path) -> TradingCalendar:
    calendar = load_calendar(root / SPREAD_SEALED_CALENDAR_PATH)
    if (calendar.id, calendar.version) != SPREAD_SEALED_CALENDAR:
        raise SpreadSealedRefused(f"{SPREAD_SEALED_CALENDAR_PATH} が fx_ny17_oanda 版 2 でない")
    return calendar


def _window(root: Path) -> SealedWindowConfig:
    window = load_sealed_window(root / SEALED_WINDOW_PATH)
    if window.acquisition_start is None:
        raise SpreadSealedRefused(
            "窓の設定の取得の開始時点が空。封印の区分の境界が決まらないので読まない"
        )
    if window.symbols != SEALED_INTAKE_SYMBOLS:
        raise SpreadSealedRefused("窓の設定の通貨が 8 通貨でない")
    return window


def _found(
    store: ParquetSnapshotStore, snapshots_root: Path, window: SealedWindowConfig
) -> list[MinutePartition]:
    """承認済みの標準の組の snapshot の、封印の 1 分足の partition（manifest だけを読む）。"""
    out: list[MinutePartition] = []
    directories = sorted(snapshots_root.iterdir()) if snapshots_root.is_dir() else []
    for directory in directories:
        if not directory.is_dir() or directory.name.startswith(("_", ".")):
            continue
        try:
            manifest = store.read_manifest(directory.name)
        except Exception as error:  # noqa: BLE001 - 読めない snapshot があれば始めない
            raise SpreadSealedRefused(
                f"snapshot {directory.name} の manifest が読めない（{type(error).__name__}）"
            ) from None
        mt5 = manifest.conversion.mt5
        if (
            mt5 is None
            or manifest.approval is None
            or mt5.time_rule_table.variant is not TimeRuleVariant.STANDARD
        ):
            continue
        records = [
            record
            for record in manifest.partitions
            if record.access_class in OANDA_SEALED_CLASSES
            and record.partition_id.series.timeframe.id == "1m"
            and record.partition_id.series.basis is PriceBasis.BID
        ]
        if records and str(manifest.snapshot_id()) != directory.name:
            raise SpreadSealedRefused(f"snapshot {directory.name} の中身が識別子と合わない")
        for record in records:
            boundary = window.acquisition_start
            assert boundary is not None  # noqa: S101 - _window で確かめた
            forward = record.interval.start >= boundary
            if (record.access_class.value == "FORWARD_HOLDOUT") != forward:
                raise SpreadSealedRefused(
                    f"snapshot {directory.name} の封印の区分が、窓の設定の境目と合わない"
                )
            out.append(
                MinutePartition(
                    snapshot_id=directory.name,
                    approved_at=manifest.approval.approved_at,
                    partition_id=record.partition_id,
                    digest=record.digest.hex,
                )
            )
    return out


def _guard[T](step: str, run: Callable[[], T]) -> T:
    """封印の部分を読む処理の例外の文から値を除く（第6.3.1節の B4）。"""
    try:
        return run()
    except SealedSpreadStop:
        # 文に通貨・週・値を書かないと決めた例外だけを通す。`HoldoutAccessViolation` の文は
        # partition の名前（通貨と週）を含むので、下で置き換える。
        raise
    except Exception as error:  # noqa: BLE001 - 文を出さない置き換えのため、すべて受ける
        raise SealedSpreadStop(
            f"{type(error).__name__} while {step}; the message is withheld because it may carry"
            " values, dates or counts of the sealed period (D50 §6.3.1 B4)"
        ) from None


def _json_bytes(payload: Any) -> bytes:
    text = json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True)
    return (text + "\n").encode("utf-8")


def _manifest(
    base: _Base,
    successor: str,
    identity: Mapping[str, Any],
    weeks: Sequence[Sequence[MinutePartition]],
    build: SealedSeriesBuild,
    access_id: str,
    built_from: Mapping[str, Any],
) -> dict[str, Any]:
    """後継の版の manifest（版管理で追う。値・日数・行の数を含めない）。"""
    return {
        "schema": MANIFEST_SCHEMA,
        "id": successor,
        "research_part_digest": identity["research_part_digest"],
        "identity": identity,
        "base": {
            "id": base.table.ref.version_id,
            "research_part_digest": base.table.ref.research_part_digest,
        },
        "table": base.manifest["table"],
        "correction": base.manifest["correction"],
        "summary": base.manifest.get("summary"),
        "sealed_part": {
            "status": SEALED_INGESTED,
            "purpose": PURPOSE_FINAL_VALIDATION,
            "note": _SCOPE_NOTE,
            "files": len(build.files),
            "date_range": [str(weeks[0][0].period.start), str(weeks[-1][0].period.end)],
            "snapshots": sorted({item.snapshot_id for week in weeks for item in week}),
            "quality_access_id": access_id,
        },
        # 識別の材料の外の手がかり（コミットだけが違っても、識別子は変わらない）。
        "built_from": built_from,
        # 後継の版の承認で人間が埋める（承認前の表の版は run が読めない）。
        "approval": None,
    }


def accept_sealed_spread(
    *,
    repo_root: Path,
    material_root: Path,
    successor_root: Path,
    base: str,
    now: Callable[[], UtcTime] | None = None,
    new_id: Callable[[], str] | None = None,
    code_root: Path | None = None,
) -> SealedSpreadAccepted:
    """封印の部分を足した後継の版（確定・未承認）を書く（モジュールの説明文の手順と 3 つの場所）。

    読む前の照合に外れたら `SpreadSealedRefused` か `SealedSpreadStop`、許可が出ない・記録に失敗した
    ときは `QualityCheckRefused`、読み始めた後に止めたら `SealedSpreadStop`。どれも何も書かない。
    """
    root = Path(repo_root)
    code = CODE_ROOT if code_root is None else Path(code_root)
    tables_root = Path(material_root) / "data" / "spread_tables"
    snapshots_root = Path(material_root) / "data" / "snapshots"
    try:
        SpreadTableRef(version_id=base, research_part_digest=base)
    except KernelValueError:
        raise SpreadSealedRefused("--base は表の版の識別子（16 進 64 文字）で渡すこと") from None
    place = _new_place(successor_root)
    if root.resolve() != code.resolve():
        raise SpreadSealedRefused(
            "設定と閲覧の記録のフォルダが、走らせたコードの作業フォルダと違う。コードと設定のコミットが"
            "そろうように、同じ作業フォルダで走らせる"
        )
    built_from = _built_from(code)
    required = load_sealed_required_days(root / SEALED_REQUIRED_DAYS_PATH)
    calendar = _calendar(root)
    window = _window(root)
    found = _load_base(tables_root, base)
    points = _points(root, found.identity)
    store = ParquetSnapshotStore(root=snapshots_root)
    weeks = choose_weeks(_found(store, snapshots_root, window), _SYMBOLS)
    sources = [item for week in weeks for item in week]
    request = QualityCheckRequest(
        tool=SPREAD_SEALED_TOOL,
        config_digest=spread_sealed_config_digest(root),
        check_kind=QualityCheckKind.ACCEPTANCE,
        classes=frozenset(item.partition_id.access_class for item in sources),
        period=AccessPeriod(start=SEALED_RESEARCH_UNTIL, end=None),
        targets=tuple(
            PartitionTarget(partition_id=item.partition_id, interval=item.period)
            for item in sources
        ),
        output_kinds=SPREAD_SEALED_OUTPUT_KINDS,
    )
    staged: list[Path] = []

    def tool(permit: QualityReadPermit) -> SealedSpreadAccepted:
        build = _guard(
            "building the sealed spread series",
            lambda: build_sealed_series(
                weeks,
                lambda item: store.read_partition(item.snapshot_id, item.partition_id, permit),
                partitions=found.table.partitions,
                ratios=found.ratios,
                points=points,
                calendar=calendar,
                required=required,
                tool=(SPREAD_SEALED_TOOL.name, SPREAD_SEALED_TOOL.version),
            ),
        )
        return _guard("writing the successor version", lambda: stage(permit, build))

    def stage(permit: QualityReadPermit, build: SealedSeriesBuild) -> SealedSpreadAccepted:
        identity = successor_identity(found.identity, build.part)
        successor = version_id(identity)
        manifest = _manifest(found, successor, identity, weeks, build, permit.access_id, built_from)
        files = {
            TABLE_FILE: read_recorded_file(found.directory, found.manifest["table"]),
            found.manifest["correction"]["file"]: found.correction,
            "manifest.json": _json_bytes(manifest),
            **{item.entry.relative_path: item.data for item in build.files},
        }
        staged.append(stage_version(place, successor, files))
        return SealedSpreadAccepted(
            version_id=successor,
            research_part_digest=identity["research_part_digest"],
            base=base,
            access_id=permit.access_id,
            files=len(build.files),
            first=weeks[0][0].period.start,
            last=weeks[-1][0].period.end,
            sufficient=build.part.final_sufficiency(),
            directory=place / successor,
        )

    try:
        # 開始の行より前に作る。作れない置き場のために、封印を無駄に読まない。
        place.mkdir(mode=0o700)
    except OSError as error:
        raise SpreadSealedRefused(
            f"後継の版の置き場を作れない（{type(error).__name__}）。親のフォルダは先に作る"
        ) from None
    try:
        if now is None or new_id is None:
            result = run_quality_check(repository_root=root, request=request, tool=tool)
        else:
            result = run_quality_check(
                repository_root=root, request=request, tool=tool, now=now, new_id=new_id
            )
        publish_version(staged[0], result.directory)
    except BaseException:
        # 道具が止まった・終了の行を書けなかった・最終の名前に移せなかったときは、組み立てた置き場を
        # 消し、結果を出さない。
        for staging in staged:
            discard_version(staging)
        with suppress(OSError):
            place.rmdir()  # 空のときだけ消える
        raise
    return result
