"""判断履歴の表と平坦化（D06 §9.1・§9.2）。

判断履歴の表は19件（段階2 の15件と段階3 の4件）で、行は**平坦化**して保存する。列は本書・
D05 の型のフィールドに1対1で対応させ、入れ子は次の規則で開く（D06 §9.1、Q14 決定）。

1. 行そのものの型のフィールドには接頭辞を付けず、入れ子は `<フィールド名>_` を接頭辞として
   再帰的に開く。
2. 区分タグ付き union は `kind` がそのまま列になり、列は**全変種のフィールドの和集合**、
   その行の変種に無い列は `None` にする。区分が列挙で表されている union では、他の列挙の
   列と同じく**列挙の値**を書く（列の型が union だけ列挙のオブジェクトになると、行のある表と
   行の無い表で列の型が食い違う）。
3. 複合表は「正本の型」欄の先頭の型を主として接頭辞なしで開き、従の型は
   `<型名のスネークケース>_` を接頭辞にする。

値の書き方は、`ProcessingPoint` が `*_time` / `*_phase` / `*_sequence`、`Reason` が
`*_code` / `*_detail`、`Money` が `*_amount` / `*_currency`、`Decimal` と `Price` と
`Quantity` は文字列、`UtcTime` は D02 §3.1 の文字列、ID 型は `__str__` である。**Decimal を
浮動小数で保存すると再現性が壊れる**ため文字列にする（ADR-0012）。

十進数の**単一の列**には、人が読める固定小数表記（`plain_decimal`）を使う。`Decimal("1E+6")`
は `1000000`、`Decimal("149.500")` は `149.5` になる。末尾ゼロを落とし、指数表記を使わず、
負号は値が負のときだけ付けるので、同じ値からは常に同じ文字列が出る（D06 §4.4 の「許容誤差は
完全一致」）。読み戻しは `Decimal(文字列)` で厳密に往復する。

**ダイジェスト用の正規化エンコード**（D02 §9.3 の `encode_decimal`）は、理由の型付き詳細
（`*_detail`）と可変長の入れ子の列でだけ使う。これらは復号せずに文字列のまま比べる列であり、
ダイジェストの正本と同じ表現にしておく必要があるためである。

可変長の入れ子（レコードの `tuple`）も、要素ごとに D02 §9.3 の正規化エンコード文字列にし、
その文字列の `list` 列として保存する。正規化エンコードを使うのは、同じ内容から常に同じ
文字列が出て再現性の比較ができるためである。
"""

from __future__ import annotations

import types
import typing
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, is_dataclass
from datetime import timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Final

from odyssey_fx.backtest.domain.events import OrderEvent
from odyssey_fx.backtest.domain.fills import CostKind, FillRecord
from odyssey_fx.backtest.domain.orders import AcceptedOrder, OrderRequest, OrderSide
from odyssey_fx.backtest.domain.policies import ConversionPath
from odyssey_fx.backtest.domain.positions import (
    Position,
    PositionRiskAllocation,
    RiskMeasurement,
)
from odyssey_fx.backtest.domain.reservations import ReservationState, RiskReservation
from odyssey_fx.common.canonical import CanonicalScalar, text_rule
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.ids import (
    AttemptId,
    EvaluationId,
    EvidenceId,
    OutputId,
    PositionId,
)
from odyssey_fx.common.money import Money, Price, PriceOffset, Quantity
from odyssey_fx.common.reason import Reason
from odyssey_fx.common.refs import PolicyRef, SnapshotRef
from odyssey_fx.common.time import Interval, PhaseRank, ProcessingPoint, UtcTime
from odyssey_fx.marketdata.domain.bar import BarKey
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.strategy.declarations.refs import MarketDataField
from odyssey_fx.strategy.records.records import OutputRecord

__all__ = [
    "CompositeRow",
    "EvidenceKind",
    "EvidenceRecord",
    "ManagementApplication",
    "MarketObservationRef",
    "SWAP_ONLY_TABLES",
    "SubstitutionOwner",
    "SwapAccrualRow",
    "TraceTable",
    "canonical_text",
    "cost_columns",
    "column_kinds",
    "column_names",
    "table_column_kinds",
    "table_columns",
    "flatten",
    "flatten_composite",
    "flatten_row",
    "flatten_union",
    "plain_decimal",
    "trace_tables_for",
]


class TraceTable(Enum):
    """判断履歴の19表（D06 §9.2）。段階2 の15表に、段階3 の4表（16〜19）を足した。

    段階3 の4表は戦略ランタイムの記録（待機の出来事・遡った入力・確認試行・有効性の再検査）
    の置き場所であり、段階2 の宣言では常に空である（段階2 の15表は1つも変えない）。
    """

    OUTPUTS = "OUTPUTS"
    EVALUATIONS = "EVALUATIONS"
    OPPORTUNITY_TRANSITIONS = "OPPORTUNITY_TRANSITIONS"
    ORDER_REQUESTS = "ORDER_REQUESTS"
    ATTEMPT_DECISIONS = "ATTEMPT_DECISIONS"
    RISK_ASSESSMENTS = "RISK_ASSESSMENTS"
    ORDERS = "ORDERS"
    ORDER_EVENTS = "ORDER_EVENTS"
    FILLS = "FILLS"
    RESERVATIONS = "RESERVATIONS"
    POSITIONS = "POSITIONS"
    MANAGEMENT_APPLICATIONS = "MANAGEMENT_APPLICATIONS"
    INTRABAR_RESOLUTIONS = "INTRABAR_RESOLUTIONS"
    LEDGER_SNAPSHOTS = "LEDGER_SNAPSHOTS"
    EVIDENCE = "EVIDENCE"
    WAIT_EVENTS = "WAIT_EVENTS"
    INPUT_SUBSTITUTIONS = "INPUT_SUBSTITUTIONS"
    CONFIRMATION_ATTEMPTS = "CONFIRMATION_ATTEMPTS"
    VALIDITY_RECHECKS = "VALIDITY_RECHECKS"
    #: 表20 公開記録（D06 §9.2 v1.11、MT5 経路の被覆の列は §18.10）。
    PUBLICATIONS = "PUBLICATIONS"
    #: 表21 再開の記録（D06 §18.10）。HistData の経路の run では 0 行。
    RESUMPTIONS = "RESUMPTIONS"
    #: 表22 準備のやり直し（D06 §18.10）。HistData の経路の run では 0 行。
    HISTORY_RESETS = "HISTORY_RESETS"
    #: 表23 スワップの付与（D29 §5.1、D29-7【決定】）。**スワップを計上する run だけ**が書き、
    #: 結果の `trace_tables` にも計上する run だけが載せる（`trace_tables_for`）。計上しない run の
    #: 記録（表1〜22 と `result.json`）は、この表を足す前と同じ。
    SWAP_ACCRUALS = "SWAP_ACCRUALS"


#: スワップを計上する run だけが書く表（D29 §5.1）。
SWAP_ONLY_TABLES: Final = frozenset({TraceTable.SWAP_ACCRUALS})


def trace_tables_for(*, swap_modeled: bool) -> tuple[TraceTable, ...]:
    """run が書き出し、結果の `trace_tables` に載せる表（列挙の順）。

    スワップを計上しない run は表1〜22（今までと同じ）、計上する run はそれに表23 を足す
    （D29 §5.1、D29-7【決定】の「計上しない実行の記録は変わりません」）。
    """
    return tuple(table for table in TraceTable if swap_modeled or table not in SWAP_ONLY_TABLES)


@dataclass(frozen=True, slots=True)
class PublicationRow:
    """表20 の 1 行（D06 §9.2 v1.11 の `PublicationRecord` ＋ D06 §18.10 の被覆の列）。

    戦略へ公開した足 1 本につき 1 行。被覆の列は MT5 経路の上位足だけが持ち、HistData の経路では
    `None`（表の形は経路によらず同じ。D06 §18.10）。
    """

    bar_key: BarKey
    bar_end: UtcTime
    scheduled_at: UtcTime
    available_at: UtcTime
    expected_minutes: int | None = None
    recorded_minutes: int | None = None
    first_observed_at: UtcTime | None = None
    last_observed_at: UtcTime | None = None
    time_rule_row: int | None = None


@dataclass(frozen=True, slots=True)
class ResumptionRow:
    """表21 の 1 行（D06 §18.10）: 執行系列の再開の分 1 つ。

    `previous_close` は直前に記録のある分の終値、`resume_open` は再開の分の始値、`gap` はその差
    （始値 − 終値）。直前に記録のある分が無ければ（データの最初）`None`。価格は run 成果物（版管理の
    外）にだけ残る（D07 §28.3）。
    """

    series: SeriesId
    minute: UtcTime
    unrecorded_from: UtcTime
    unrecorded_minutes: int
    resume_open: Price
    previous_close: Price | None = None
    gap: Decimal | None = None


@dataclass(frozen=True, slots=True)
class HistoryResetRow:
    """表22 の 1 行（D06 §18.10、D12-127）: 戦略が読む系列の無記録の足 1 本 × 読み取りの窓 1 つ。

    窓は種類（`window_kind`: `BARS` 本数窓・`DURATION` 経過時間の窓・`LATEST` 最新足だけ）・本数
    （`window_bars`。本数窓だけ）・末尾から除く本数（`exclude_latest_bars`）・経過時間
    （`window_duration`。経過時間の窓だけ）で区別する。経過時間の窓を本数に換算しない。
    主キーは `(series, no_record_bar_key, window_kind, window_bars, exclude_latest_bars,
    window_duration, insufficient_from)`（D12-128: 同じ無記録の足・同じ窓から不足期間が 2 つ以上
    生じうるので、不足期間 1 つに 1 行）。

    `insufficient_from` はこの無記録の足のせいで読み取りが初めて準備不足を返す時刻、`ready_bar_key`
    / `ready_at` は読み取りが実際に足を返すようになる時の期待される最新足とその時刻（後に続く無記録
    の足も考えた結果。データの終わりまで復帰しなければ `None`）。どちらも as-of ビューの読み取りの
    条件・カレンダー・公開遅延から導く。
    """

    series: SeriesId
    no_record_bar_key: BarKey
    window_kind: str
    insufficient_from: UtcTime
    window_bars: int | None = None
    exclude_latest_bars: int = 0
    window_duration: timedelta | None = None
    ready_bar_key: BarKey | None = None
    ready_at: UtcTime | None = None


@dataclass(frozen=True, slots=True)
class SwapAccrualRow:
    """表23 の 1 行（D29 §5.1）: 1 つの建玉 × 1 回の日替わりの付与。

    主キーは `(position_id, rollover_at)`。

    - `rollover_at`: 日替わりの時刻（取引日の終わり。ニューヨーク 17 時。D29 §4.1）。
    - `table_date`: 値の版の行の日付（`YYYY-MM-DD`。日替わりのニューヨークの暦の日付。K2）。
    - `value`: 値の版の値（1 万通貨あたり・決済通貨建て）。
    - `assumed`: 仮定付きの印（理由は持たない。仮置き 24【決定】）。
    - `amount_settlement` / `amount_account`: 決済通貨建て・口座通貨建ての金額
      （丸めない。仮置き 7【決定】）。
    - `conversion_evidence_id`: 換算の根拠（表15）。恒等換算の付与では `None`。
    - `at`: 付与の処理点（rank 0「執行足の終了」。D29-6【決定】）。
    """

    position_id: PositionId
    rollover_at: UtcTime
    side: OrderSide
    quantity: Quantity
    table_date: str
    value: Decimal
    assumed: bool
    amount_settlement: Money
    amount_account: Money
    at: ProcessingPoint
    conversion_evidence_id: EvidenceId | None = None

    def __post_init__(self) -> None:
        for name, expected in (
            ("position_id", PositionId),
            ("rollover_at", UtcTime),
            ("side", OrderSide),
            ("quantity", Quantity),
            ("table_date", str),
            ("value", Decimal),
            ("assumed", bool),
            ("amount_settlement", Money),
            ("amount_account", Money),
            ("at", ProcessingPoint),
        ):
            if not isinstance(getattr(self, name), expected):
                raise KernelValueError(f"SwapAccrualRow.{name} must be a {expected.__name__}")
        if self.conversion_evidence_id is not None and not isinstance(
            self.conversion_evidence_id, EvidenceId
        ):
            raise KernelValueError("SwapAccrualRow.conversion_evidence_id must be an EvidenceId")


class EvidenceKind(Enum):
    """根拠記録の種別（D06 §9.2）。

    `MARK_TO_MARKET` は時価評価の換算の経路（D06 v1.20 案 §19.6 の (3)・§19.7。仮置き C1-10）。
    決済通貨が口座通貨と違う建玉を評価した台帳の snapshot ごとに 1 件で、恒等換算だけの処理点では
    作らない。
    """

    ORDER_REQUEST = "ORDER_REQUEST"
    ADMISSION = "ADMISSION"
    FILL = "FILL"
    PROTECTION_UPDATE = "PROTECTION_UPDATE"
    MARK_TO_MARKET = "MARK_TO_MARKET"
    #: スワップの付与の換算の経路（D29 §4.3・§5.5。決済通貨が口座通貨と違う付与だけ。恒等換算
    #: の付与では作らない。時価評価の根拠と同じ扱い）。
    SWAP_ACCRUAL = "SWAP_ACCRUAL"


@dataclass(frozen=True, slots=True)
class MarketObservationRef:
    """根拠になった市場データの観測（D06 §9.2）。"""

    snapshot_ref: SnapshotRef
    series: SeriesId
    interval: Interval
    field: MarketDataField

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_ref, SnapshotRef):
            raise KernelValueError("MarketObservationRef.snapshot_ref must be a SnapshotRef")
        if not isinstance(self.series, SeriesId):
            raise KernelValueError("MarketObservationRef.series must be a SeriesId")
        if not isinstance(self.interval, Interval):
            raise KernelValueError("MarketObservationRef.interval must be an Interval")
        if not isinstance(self.field, MarketDataField):
            raise KernelValueError("MarketObservationRef.field must be a MarketDataField")


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    """型付きの根拠記録（D06 §9.2 の表15）。説明文だけのログにはしない。

    `EvidenceRef` は識別子1件しか持たないため、根拠の中身をここへ型付きで残し、表1・2・4・
    12・14 へは自然キーで辿る。換算の経路（各脚の系列・率・観測時点・逆数化の有無）を
    `conversion_paths` に入れるのは、`ConversionRate` が合成後の1つの率しか持たず、
    D06 §8.5.1 の規則4・5 が要求する情報が他のどの表にも残らないためである。
    """

    evidence_id: EvidenceId
    at: ProcessingPoint
    kind: EvidenceKind
    output_ids: tuple[OutputId, ...] = ()
    evaluation_ids: tuple[EvaluationId, ...] = ()
    attempt_id: AttemptId | None = None
    position_id: PositionId | None = None
    market_refs: tuple[MarketObservationRef, ...] = ()
    conversion_paths: tuple[ConversionPath, ...] = ()
    ledger_snapshot_at: ProcessingPoint | None = None
    policy_refs: tuple[PolicyRef, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_id, EvidenceId):
            raise KernelValueError("EvidenceRecord.evidence_id must be an EvidenceId")
        if not isinstance(self.at, ProcessingPoint):
            raise KernelValueError("EvidenceRecord.at must be a ProcessingPoint")
        if not isinstance(self.kind, EvidenceKind):
            raise KernelValueError("EvidenceRecord.kind must be an EvidenceKind")


@dataclass(frozen=True, slots=True)
class ManagementApplication:
    """管理要求を建玉へ適用した結果（D06 §8.3・§9.2 の表12 の「適用結果」）。

    D06 §3 の型表には「適用結果」としか書かれていないため、その項目を表12 の列として
    保存できる形にしたものである。適用しなかった要求も**記録は残す**（`applied=False` と
    理由）。建玉は利確を持たないまま損切りだけで継続する。

    段階3 の損切り水準の更新（`UpdateStop`、D06 §8.3）を適用したときは、丸めた後の水準を
    `rounded_stop_loss` に残す（初期の利確の `rounded_take_profit` と同じ扱い）。要求の値
    （表12 の `action_stop_loss`）と丸めた後の値が違いうるので、実際に建玉へ入った水準を
    判断履歴から読めるようにするためである。
    """

    at: ProcessingPoint
    applied: bool
    reason: Reason | None = None
    protection_version: int | None = None
    rounded_take_profit: Price | None = None
    realized_reward_risk: Decimal | None = None
    rounded_stop_loss: Price | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.at, ProcessingPoint):
            raise KernelValueError("ManagementApplication.at must be a ProcessingPoint")
        if not isinstance(self.applied, bool):
            raise KernelValueError("ManagementApplication.applied must be a bool")
        if self.applied and self.reason is not None:
            raise KernelValueError(
                "a reason is recorded only when the request was not applied (D06 §8.3)"
            )
        if not self.applied and self.reason is None:
            raise KernelValueError("a request that was not applied must record why (D06 §8.3)")


@dataclass(frozen=True, slots=True)
class SubstitutionOwner:
    """表17（`INPUT_SUBSTITUTIONS`）の行が属する評価（D06 §9.2）。

    遡った入力の記録（`SubstitutedInput`、D05 §3）そのものは `evaluation_id` を持たない
    （評価記録 `EvaluationRecord.substitutions` の要素である）。表17 を独立させると親の評価が
    行から読めなくなるので、エンジンが評価記録の識別子を組み合わせて1行にする。この型は
    その組み合わせの主の側で、行は `CompositeRow(primary=SubstitutionOwner(...),
    parts=(("", SubstitutedInput, 値),))` として運ぶ（接頭辞が空なので遡った入力の項目は
    接頭辞なしで並ぶ）。
    """

    evaluation_id: EvaluationId

    def __post_init__(self) -> None:
        if not isinstance(self.evaluation_id, EvaluationId):
            raise KernelValueError("SubstitutionOwner.evaluation_id must be an EvaluationId")


# --- 平坦化 -----------------------------------------------------------------


#: 単一の列へ落とす型（`canonical_str()` を持つ型はこの表を引かずに文字列化する）。
_SCALAR_TYPES: Final = (Decimal, str, bool, int)

#: 固定小数で書ける長さの上限（符号を含む文字数）。段階2 の値（価格・数量・金額・率）は
#: いずれも 30 文字に満たない。これを超える大きさは人が読む表記にならないので、黙って
#: 別の表記へ落とさずに書き出しを失敗させる（D06 §9.1）。
_PLAIN_DECIMAL_LIMIT: Final = 1000


def _join(prefix: str, child: str) -> str:
    return child if not prefix else f"{prefix}_{child}"


def _is_optional(annotation: Any) -> tuple[bool, Any]:
    """`X | None` を剥がす。戻り値は `(省略可能か, 中身の型)`。"""
    origin = typing.get_origin(annotation)
    if origin is types.UnionType or origin is typing.Union:
        args = [arg for arg in typing.get_args(annotation) if arg is not type(None)]
        optional = len(args) != len(typing.get_args(annotation))
        rebuilt: Any = args[0]
        for arg in args[1:]:
            rebuilt = rebuilt | arg
        return optional, rebuilt
    return False, annotation


def _variants(annotation: Any) -> tuple[type, ...]:
    """区分タグ付き union の変種（union でなければ空）。"""
    origin = typing.get_origin(annotation)
    if origin is types.UnionType or origin is typing.Union:
        args = tuple(arg for arg in typing.get_args(annotation) if arg is not type(None))
        if len(args) > 1 and all(is_dataclass(arg) for arg in args):
            return args
    return ()


#: 型ごとに解決した注釈（`_hints` の覚え書き）。
_RESOLVED_HINTS: dict[type, Mapping[str, Any]] = {}


def _hints(cls: type) -> Mapping[str, Any]:
    """型の注釈を解決した結果（型ごとに 1 回だけ求める。D26 §2.1 の 2）。

    判断履歴の表の各行で同じ型を調べ直すと、`typing.get_type_hints` が文字列の注釈を毎回
    評価し直す。型の定義は実行中に変わらないので、答えは毎回同じである。

    働きは `functools.cache` と同じで、型を鍵にした辞書で書いている（`functools.cache` の型の
    定義では、`type(value)` を渡す呼び出しが mypy の検査を通らないため）。覚えた辞書を呼び出し側が
    書き換えられないよう、読み取り専用の写しで返す。解決できない注釈の例外は覚えず、毎回送出する。
    """
    cached = _RESOLVED_HINTS.get(cls)
    if cached is None:
        cached = types.MappingProxyType(typing.get_type_hints(cls))
        _RESOLVED_HINTS[cls] = cached
    return cached


#: 型ごとに決めた正規化エンコードの規則（`_text` の覚え書き。`_RESOLVED_HINTS` と同じ扱いで、
#: 型ごとに1つなので数は型の数で頭打ちになる。D65 第3.5節）。
_TEXT_RULES: dict[type, Callable[[Any], str]] = {}


def canonical_text(value: object) -> str:
    """1つのレコードを D02 §9.3 の正規化エンコード文字列にする（D06 §9.1）。

    規則は `common` の `text_rule` の物をそのまま使い、D02 §9.3 の対象型に無い `timedelta` の
    規則だけをここで足す（**秒数の十進文字列**。D06 §9.1）。`common` の `encode` と `digest` は
    期間を拒んだままである。段階2で `timedelta` を持つのは換算経路のずれ
    （`ConversionPath.skew`）だけで、値の取りうる範囲も符号化の規則も1か所で閉じている。

    UTF-8 を往復させるのは、UTF-8 で書けない文字列（片割れのサロゲート）を `encode` と同じく
    ここで止めるためである。
    """
    return _text(value).encode("utf-8").decode("utf-8")


def _text(value: Any) -> str:
    """1つの値の正規化エンコード（入れ子の中の値にも使う）。規則は型ごとに1回だけ決める。"""
    cls = type(value)
    rule = _TEXT_RULES.get(cls)
    if rule is None:
        rule = _seconds_literal if issubclass(cls, timedelta) else text_rule(cls, _text)
        _TEXT_RULES[cls] = rule
    return rule(value)


def _seconds(value: timedelta) -> str:
    """期間の書き方（秒数の十進文字列。D06 §9.1）。"""
    return f"{value.total_seconds():.6f}"


def _seconds_literal(value: timedelta) -> str:
    """レコードの中の期間（秒数の十進文字列を、文字列リテラルとして書く）。"""
    return _text(_seconds(value))


def plain_decimal(value: Decimal) -> str:
    """判断履歴の数値列に入れる十進表記（D06 §9.1）。

    人が読める固定小数で書き、**同じ値からは常に同じ文字列**が出るようにする。規則は4つ。

    1. **末尾ゼロは落とす**（スケールの決め方）。`Decimal("149.500")` と `Decimal("149.5")` は
       同じ値なので、同じ `"149.5"` になる。落とさないと、同じ値が書き手の持っていた桁数に
       よって別の文字列になり、再実行の判断履歴を文字列のまま比べられない。
    2. **指数表記を使わない**。`Decimal("1E+6")` は `"1000000"`、`Decimal("5E-4")` は
       `"0.0005"`。小数点より前が空にならないよう `0` を補う。
    3. **負号は値が負のときだけ**先頭に付ける。ゼロは符号も桁も捨てて `"0"`（`-0` と
       `0.00` も `"0"`）。
    4. 展開した文字列が `_PLAIN_DECIMAL_LIMIT` 文字を超える値は書かない
       （`KernelValueError`）。固定小数で書けない大きさは人が読む形にならず、黙って別表記へ
       落とすと規則1 が崩れるため、書き出す前に失敗させる（既定は失敗、ADR-0006）。

    読み戻しは `Decimal(文字列)` で厳密に往復する。ダイジェスト用の正規化エンコード
    （D02 §9.3 の `encode_decimal`）とは別物で、ダイジェストにこの表記は使わない。
    """
    if not isinstance(value, Decimal):  # pragma: no cover - 呼び出し側で保証する
        raise KernelValueError(f"plain_decimal requires a Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise KernelValueError(f"cannot write a non-finite Decimal to a trace column: {value!r}")
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):  # pragma: no cover - is_finite() で除外済み
        raise KernelValueError(f"cannot write a special Decimal to a trace column: {value!r}")

    end = len(digits)
    while end > 1 and digits[end - 1] == 0:
        end -= 1
        exponent += 1
    kept = digits[:end]
    if kept == (0,):
        return "0"

    if exponent >= 0:
        length = len(kept) + exponent
    else:
        length = max(len(kept), -exponent + 1) + 1
    if length + sign > _PLAIN_DECIMAL_LIMIT:
        raise KernelValueError(
            f"a trace column cannot hold a fixed-point decimal of {length} characters"
            f" (limit {_PLAIN_DECIMAL_LIMIT}, D06 §9.1)"
        )

    text = "".join(str(digit) for digit in kept)
    if exponent >= 0:
        body = text + "0" * exponent
    else:
        point = len(text) + exponent  # 小数点より前の桁数（0 以下なら `0.` で始まる）
        body = f"0.{'0' * -point}{text}" if point <= 0 else f"{text[:point]}.{text[point:]}"
    return f"-{body}" if sign else body


#: 型ごとに決めた単一の列の書き方（`_scalar_column` の覚え書き。`_TEXT_RULES` と同じ扱い）。
_COLUMN_RULES: dict[type, Callable[[Any], object]] = {}


def _scalar_column(value: object) -> object:
    """単一の列に入れる値へ落とす。書き方は型ごとに1回だけ決める。"""
    cls = type(value)
    rule = _COLUMN_RULES.get(cls)
    if rule is None:
        rule = _column_rule(cls)
        _COLUMN_RULES[cls] = rule
    return rule(value)


def _column_rule(cls: type) -> Callable[[Any], object]:
    """型 `cls` の値を単一の列に入れるときの書き方。"""
    if issubclass(cls, (types.NoneType, bool)):
        return _unchanged
    if issubclass(cls, (Price, PriceOffset)):
        return lambda value: plain_decimal(value.value)
    if issubclass(cls, Quantity):
        return lambda value: plain_decimal(value.units)
    if issubclass(cls, Decimal):
        return plain_decimal
    if issubclass(cls, Enum):
        return lambda value: value.value
    if issubclass(cls, timedelta):
        return _seconds
    if issubclass(cls, (int, str)):
        return _unchanged
    if issubclass(cls, CanonicalScalar):
        return lambda value: value.canonical_str()
    if is_dataclass(cls):
        # 型が注釈から決まらない値（出力記録の中身など）。正規化エンコードにしておけば、
        # 同じ内容から常に同じ文字列になり、再実行の判断履歴を文字列のまま比べられる。
        return canonical_text
    return str


def _unchanged(value: object) -> object:
    return value


#: 1つの値を、決めてある名前の列へ書く処理。
_ColumnWriter = Callable[[dict[str, object], Any], None]


@dataclass(frozen=True, slots=True)
class _ColumnPlan:
    """1つの型のフィールドを列へ開く手順（列の名前と物理的な型と、値の書き方）。

    列の名前・並び・物理的な型は型の注釈だけで決まり、行の値では変わらない。値の型で書き方が
    分かれるのは、理由・処理の順番・区分タグ付き union だけで、それは書くときに見分ける。

    - `kinds`: 列の名前から物理的な型（`string` / `int` / `bool` / `list`）。並びは列の並び。
      行が1件も無い表でも、行のある表と同じ型で書けるようにするために持つ。
    - `writers`: フィールドの名前と、その値を列へ書く処理。
    """

    kinds: Mapping[str, str]
    writers: tuple[tuple[str, _ColumnWriter], ...]

    def write(self, columns: dict[str, object], record: object | None) -> None:
        """レコードの各フィールドを列へ書く（レコードが `None` でも列の集合は変わらない）。"""
        for field_name, write_field in self.writers:
            write_field(columns, None if record is None else getattr(record, field_name))


def _build_plan(cls: type, prefix: str, variant: bool) -> _ColumnPlan:
    """型 `cls` のフィールドを `<prefix>_` の列へ開く手順を作る（入れ子の型の手順も中に含む）。

    `variant` は区分タグ付き union の変種として開くとき。区分の列は union の側が書くので、変種の
    `kind` は開かない（D06 §9.1 の規則2）。
    """
    kinds: dict[str, str] = {}
    writers = tuple(
        (field_name, _writer(hint, _join(prefix, field_name), kinds))
        for field_name, hint in _hints(cls).items()
        if not (variant and field_name == "kind")
    )
    return _ColumnPlan(types.MappingProxyType(kinds), writers)


#: 行の型ごとに決めた列の手順と、その手順を作ったときの接頭辞・変種かどうか（`_plan` の覚え書き。
#: `_RESOLVED_HINTS` と同じ扱いで、型ごとに1つなので数は型の数で頭打ちになる。D65 第3.5節）。
_COLUMN_PLANS: dict[type, tuple[str, bool, _ColumnPlan]] = {}


def _plan(cls: type, prefix: str = "", *, variant: bool = False) -> _ColumnPlan:
    """行（複合表の従の型と、行そのものが union である表の変種を含む）の型の、列の手順。

    1つの型は、いつも同じ接頭辞で同じ表に現れるので、型ごとに1回だけ作れば足りる。別の接頭辞で
    呼ばれたら作り直す（答えは変わらない）。
    """
    held = _COLUMN_PLANS.get(cls)
    if held is None or held[:2] != (prefix, variant):
        held = (prefix, variant, _build_plan(cls, prefix, variant))
        _COLUMN_PLANS[cls] = held
    return held[2]


def _writer(annotation: Any, name: str, kinds: dict[str, str]) -> _ColumnWriter:
    """1つのフィールドの値を列へ書く処理を作り、その列の物理的な型を `kinds` へ控える。"""
    _, inner = _is_optional(annotation)

    variants = _variants(inner)
    if variants:
        plans = {variant: _build_plan(variant, name, True) for variant in variants}
        _mark(kinds, _union_kinds(plans.values(), name))
        return lambda columns, value: _write_union(
            columns,
            value,
            name,
            plans.values(),
            lambda cls: plans.get(cls) or _build_plan(cls, name, True),
        )

    if typing.get_origin(inner) in (tuple, list, Sequence):
        _mark(kinds, {name: "list"})

        def write_list(columns: dict[str, object], value: Any) -> None:
            columns[name] = [] if value is None else [_list_item(item) for item in value]

        return write_list

    code, detail = _join(name, "code"), _join(name, "detail")

    def write_reason(columns: dict[str, object], value: Any) -> None:
        reason = value if isinstance(value, Reason) else None
        columns[code] = None if reason is None else reason.code.value
        columns[detail] = (
            None if reason is None or reason.detail is None else canonical_text(reason.detail)
        )

    if inner is Reason:
        _mark(kinds, {code: "string", detail: "string"})
        return write_reason

    is_phase = inner is PhaseRank
    nested = _build_plan(inner, name, False) if not is_phase and _is_nested_record(inner) else None
    _mark(kinds, {name: _scalar_kind(inner)} if nested is None else nested.kinds)

    def write_value(columns: dict[str, object], value: Any) -> None:
        if isinstance(value, Reason):
            write_reason(columns, value)
        elif value is not None and (is_phase or isinstance(value, PhaseRank)):
            columns[name] = str(value)
        elif nested is None:
            columns[name] = _scalar_column(value)
        else:
            nested.write(columns, value)

    return write_value


def _union_kinds(variants: Iterable[_ColumnPlan], name: str) -> dict[str, str]:
    """区分タグ付き union の列（区分の列と、全変種のフィールドの列の和集合）。"""
    kinds = {_join(name, "kind"): "string"}
    for variant in variants:
        _mark(kinds, variant.kinds)
    return kinds


def _write_union(
    columns: dict[str, object],
    value: object | None,
    name: str,
    variants: Iterable[_ColumnPlan],
    plan_of: Callable[[type], _ColumnPlan],
) -> None:
    """区分タグ付き union の値を列へ書く（その行の変種に無い列は `None`。D06 §9.1 の規則2）。"""
    kind = _join(name, "kind")
    columns[kind] = None
    for variant in variants:
        variant.write(columns, None)
    if value is not None:
        columns[kind] = _scalar_column(getattr(value, "kind", type(value).__name__))
        plan_of(type(value)).write(columns, value)


def _mark(kinds: dict[str, str], added: Mapping[str, str]) -> None:
    """列の物理的な型を控える（既に控えてあれば上書きしない）。"""
    for name, kind in added.items():
        kinds.setdefault(name, kind)


def _scalar_kind(annotation: Any) -> str:
    """単一の列の物理的な型。`Decimal` は文字列で保存する（ADR-0012）。"""
    if isinstance(annotation, type) and issubclass(annotation, int):
        return "bool" if issubclass(annotation, bool) else "int"
    return "string"


def _is_nested_record(annotation: Any) -> bool:
    """フィールドごとの列へ開くレコードか。

    `canonical_str()` を持つ型（ID 型・`UtcTime`・`SeriesId` など）と、`Decimal` 1つを包んだ
    価格・数量の型は、開かずに単一の列にする。D06 §9.1 は「`Decimal` と `Price` と `Quantity` は
    文字列」と定めており、`Price.value` のような内部のフィールド名を列名に出さない。
    """
    return (
        isinstance(annotation, type)
        and is_dataclass(annotation)
        and not hasattr(annotation, "canonical_str")
        and not issubclass(annotation, (*_SCALAR_TYPES, Enum, Price, PriceOffset, Quantity))
    )


def _list_item(item: Any) -> object:
    """可変長の入れ子の1要素（レコードは正規化エンコード文字列、ID は `__str__`）。"""
    if hasattr(type(item), "canonical_str"):
        return item.canonical_str()
    if is_dataclass(item) and not isinstance(item, type):
        return canonical_text(item)
    scalar = _scalar_column(item)
    return scalar if isinstance(scalar, str) else str(scalar)


def flatten(row: object, prefix: str = "") -> dict[str, object]:
    """1行を列の辞書へ開く（D06 §9.1 の規則1）。"""
    if not is_dataclass(row) or isinstance(row, type):
        raise KernelValueError(f"flatten requires a dataclass row, got {row!r}")
    columns: dict[str, object] = {}
    _plan(type(row), prefix).write(columns, row)
    return columns


def flatten_union(row: object, variants: Sequence[type]) -> dict[str, object]:
    """行そのものが区分タグ付き union である表を開く（D06 §9.1 の規則2）。

    接頭辞が付かないので、区分の列は `kind`、変種のフィールドは接頭辞なしで並ぶ。列は
    全変種のフィールドの和集合とし、その行の変種に無い列は `None` にする（表5）。
    """
    columns: dict[str, object] = {}
    _write_union(
        columns,
        row,
        "",
        [_plan(variant, variant=True) for variant in variants],
        lambda cls: _plan(cls, variant=True),
    )
    return columns


def flatten_composite(
    primary: object, secondaries: Sequence[tuple[str, type, object | None]]
) -> dict[str, object]:
    """複合表の1行を開く（D06 §9.1 の規則3）。

    `secondaries` は `(接頭辞, 型, 値)` の並びで、値が `None` でも型から列を作る（その行の
    列が欠けると表の形が行ごとに変わってしまう）。
    """
    columns = flatten(primary)
    for prefix, secondary_type, value in secondaries:
        _plan(secondary_type, prefix).write(columns, value)
    return columns


@dataclass(frozen=True, slots=True)
class CompositeRow:
    """複合表・union の行を運ぶ入れ物（D06 §9.1 の規則2・3）。

    D06 §3 の型表には無い**書き出しのための運び手**である。表10・11・12 は1行が複数の型
    からなり、表5 は行そのものが区分タグ付き union である。`trace` は `admission` /
    `execution` / `portfolio` を import できないため（D01 §3.3）、行の型をここで知ることが
    できない。そこで行を作る側（`engine`）が、従の型と変種を値と一緒に渡す。
    """

    primary: object
    parts: tuple[tuple[str, type, object | None], ...] = ()
    variants: tuple[type, ...] = ()


def column_names(
    row_type: type,
    *,
    secondaries: Sequence[tuple[str, type]] = (),
    variants: Sequence[type] = (),
) -> tuple[str, ...]:
    """その表の列名（行が1件も無くても表の形を保つために使う）。

    値を持たない `None` の行を開いたときの列と同じ並びになる。平坦化の規則が「その行の
    変種に無い列は `None`」と定めているので、行ごとに列が増減することはない。
    """
    if variants:
        return tuple(_union_kinds([_plan(variant, variant=True) for variant in variants], ""))
    return tuple(column_kinds(row_type, secondaries=secondaries))


def column_kinds(row_type: type, *, secondaries: Sequence[tuple[str, type]] = ()) -> dict[str, str]:
    """行の型から、各列の**物理的な型**（`string` / `int` / `bool` / `list`）を求める。

    `column_names` と対になる。行が1件も無い表でも、行のある表と同じ型で書けるように
    するために使う（列の型が行の有無で変わると、両方を読み込むときに食い違う）。
    """
    kinds = dict(_plan(row_type).kinds)
    for prefix, secondary_type in secondaries:
        _mark(kinds, _plan(secondary_type, prefix).kinds)
    return kinds


def flatten_row(row: object) -> dict[str, object]:
    """表の1行を列の辞書へ開く（書き出し側の唯一の入口）。

    `CompositeRow` なら複合表・union の規則を、素のレコードなら規則1 を適用する。約定の行
    には区分別の費用列を足す（D06 §9.2、Q12 決定）。
    """
    if isinstance(row, CompositeRow):
        if row.variants:
            return flatten_union(row.primary, row.variants)
        return flatten_composite(row.primary, row.parts)
    columns = flatten(row)
    if isinstance(row, FillRecord):
        columns.update(cost_columns(row))
    return columns


#: 記録層から型を参照できる8表の「正本の型」（D06 §9.2 の表）。複合表は従の型を接頭辞と
#: 一緒に並べる（規則3）。
_TABLE_TYPES: Final[Mapping[TraceTable, tuple[type, tuple[tuple[str, type], ...]]]] = {
    TraceTable.OUTPUTS: (OutputRecord, ()),
    TraceTable.ORDER_REQUESTS: (OrderRequest, ()),
    TraceTable.ORDERS: (AcceptedOrder, ()),
    TraceTable.ORDER_EVENTS: (OrderEvent, ()),
    TraceTable.FILLS: (FillRecord, ()),
    TraceTable.RESERVATIONS: (
        RiskReservation,
        (("reservation_state", ReservationState),),
    ),
    TraceTable.POSITIONS: (
        Position,
        (
            ("position_risk_allocation", PositionRiskAllocation),
            ("risk_measurement", RiskMeasurement),
        ),
    ),
    TraceTable.EVIDENCE: (EvidenceRecord, ()),
    TraceTable.PUBLICATIONS: (PublicationRow, ()),
    TraceTable.RESUMPTIONS: (ResumptionRow, ()),
    TraceTable.HISTORY_RESETS: (HistoryResetRow, ()),
    TraceTable.SWAP_ACCRUALS: (SwapAccrualRow, ()),
}

#: 型をここから参照できない11表の列。理由は2つある。
#:
#: 1. `admission` / `execution` / `portfolio` は記録層と同じ中間層で、相互に import できない
#:    （D01 §3.3 の契約 L2c）: 表5・6・13・14
#: 2. `strategy.runtime` は記録層からは見えるが、この表を読む書き出し実装
#:    （`evaluation.adapters`）が `strategy.runtime` を参照できない（契約 F8）: 表2・3・12 と、
#:    段階3 の表16〜19
#:
#: `tests/unit/backtest/test_fs_store.py` が、実際の行の列と一致することを機械検査する。
_BORROWED_COLUMNS: Final[Mapping[TraceTable, tuple[str, ...]]] = {
    TraceTable.EVALUATIONS: (
        "request_id",
        "evaluation_id",
        "instance_id",
        "trigger_names",
        "decision_time",
        "outcome_kind",
        "outcome_output_ids",
        "outcome_diagnoses",
        "outcome_reason_code",
        "outcome_reason_detail",
        # 段階3 の2つの結末（待機・追い越し）の項目（D05 §3・§6.8・§6.10）。区分タグ付き
        # union は全変種のフィールドの和集合を列にする（D06 §9.1 の規則2）。
        "outcome_deadline_at_kind",
        "outcome_deadline_at_at",
        "outcome_deadline_at_series",
        "outcome_deadline_at_remaining",
        "outcome_by_request_id",
        "target_interval_start",
        "target_interval_end",
        "opportunity_id",
        "position_id",
        # 段階3 の遡った入力（D05 §6.9）。評価記録の項目なので平坦化の規則どおり可変長の
        # 入れ子の列として残る。区分別に読める形は表17（`INPUT_SUBSTITUTIONS`）が持つ。
        "substitutions",
    ),
    TraceTable.OPPORTUNITY_TRANSITIONS: (
        "opportunity_id",
        "from_state",
        "to_state",
        "at_time",
        "at_phase",
        "at_sequence",
        "phase",
        "reason_code",
        "reason_detail",
        "counterpart",
        "attempt_id",
    ),
    TraceTable.MANAGEMENT_APPLICATIONS: (
        "position_id",
        "action_kind",
        "action_price",
        # 段階3 の損切り水準の更新（`UpdateStop`、D06 §8.3）。管理要求の区分が3つになった
        # ので、union の和集合の列が1つ増える（D06 §9.1 の規則2）。
        "action_stop_loss",
        "decision_time",
        "source_output_id",
        "application_at_time",
        "application_at_phase",
        "application_at_sequence",
        "application_applied",
        "application_reason_code",
        "application_reason_detail",
        "application_protection_version",
        "application_rounded_take_profit",
        "application_realized_reward_risk",
        "application_rounded_stop_loss",
    ),
    # --- 段階3 の4表（D06 §9.2 の表16〜19）。正本の型は `strategy.runtime` にある ---
    TraceTable.WAIT_EVENTS: (
        "request_id",
        "kind",
        "at_time",
        "at_phase",
        "at_sequence",
        "reason_code",
        "reason_detail",
        "arrived",
    ),
    TraceTable.INPUT_SUBSTITUTIONS: (
        "evaluation_id",
        "input_name",
        "source_index",
        "source_kind",
        "source_instance_id",
        "source_output_name",
        "source_series",
        "source_field",
        "source_target",
        "freshness_time",
        "reason",
        "used_bar_key_series",
        "used_bar_key_bar_start",
        "used_output_id",
    ),
    TraceTable.CONFIRMATION_ATTEMPTS: (
        "opportunity_id",
        "bar_key_series",
        "bar_key_bar_start",
        "request_id",
        "outcome",
    ),
    TraceTable.VALIDITY_RECHECKS: (
        "opportunity_id",
        "source_instance_id",
        "source_output_name",
        "source_kind",
        "mode",
        "at_time",
        "at_phase",
        "at_sequence",
        "outcome",
        "output_id",
        "reason_code",
        "reason_detail",
    ),
    TraceTable.ATTEMPT_DECISIONS: (
        "kind",
        "attempt_id",
        "order_id",
        "assessment_ref_assessment_id",
        "reason_code",
        "reason_detail",
    ),
    TraceTable.RISK_ASSESSMENTS: (
        "assessment_id",
        "attempt_id",
        "policy_ref_policy_kind",
        "policy_ref_policy_id",
        "policy_ref_version",
        "policy_ref_digest_algorithm",
        "policy_ref_digest_hex",
        "reached_step",
        "budget_balance_amount",
        "budget_balance_currency",
        "budget_trial_budget_amount",
        "budget_trial_budget_currency",
        "budget_account_remaining_amount",
        "budget_account_remaining_currency",
        "budget_admission_budget_amount",
        "budget_admission_budget_currency",
        "budget_consumed_amount",
        "budget_consumed_currency",
        "reference_quote_price",
        "reference_quote_basis",
        "reference_quote_observed_at",
        "reference_quote_derived_from_spread",
        "reference_quote_source_bar_series",
        "reference_quote_source_bar_bar_start",
        "stop_before_rounding",
        "checks",
        "stop_after_rounding",
        "adverse_fill_limit",
        "quantity_step",
        "quantity",
        "conversion_from_currency",
        "conversion_to_currency",
        "conversion_rate",
        "conversion_observed_at",
        "conversion_evidence_evidence_id",
        "cost_budget_amount",
        "cost_budget_currency",
        "reservation_amount_amount",
        "reservation_amount_currency",
    ),
    TraceTable.INTRABAR_RESOLUTIONS: (
        "position_id",
        "parent_bar_key_series",
        "parent_bar_key_bar_start",
        "method",
        "series_used",
        "verdict",
        "fill_id",
        "resolved_child_bar_key_series",
        "resolved_child_bar_key_bar_start",
    ),
    TraceTable.LEDGER_SNAPSHOTS: (
        "at_time",
        "at_phase",
        "at_sequence",
        "balance_amount",
        "balance_currency",
        "equity_amount",
        "equity_currency",
        "consumed_amount",
        "consumed_currency",
        "open_position_ids",
    ),
}


def table_columns(table: TraceTable) -> tuple[str, ...]:
    """表の列（行が1件も無くても同じ形で保存するために使う、D06 §9.2）。

    行の無い表を列の無いファイルとして書くと、取引が1件も無かった正常な run と、必須の列を
    欠いた壊れた表とを読む側が区別できない。すべての行が持つ `run_id`（上位設計書 §4.7.15）
    を先頭に置く。
    """
    if table in _BORROWED_COLUMNS:
        return _with_run_id(_BORROWED_COLUMNS[table])
    row_type, secondaries = _TABLE_TYPES[table]
    names = column_names(row_type, secondaries=secondaries)
    if table is TraceTable.FILLS:
        names = (*names, *(name for kind in CostKind for name in _cost_column_names(kind)))
    return _with_run_id(names)


def _with_run_id(names: Sequence[str]) -> tuple[str, ...]:
    """`run_id` を先頭に置く（行そのものが持つ表では重ねない）。"""
    return ("run_id", *(name for name in names if name != "run_id"))


#: 書き写した11表のうち、文字列にならない列。ここに無い列は文字列である。
#: `tests/unit/backtest/test_fs_store.py` が、実際の行の型と一致することを機械検査する。
_BORROWED_KINDS: Final[Mapping[TraceTable, Mapping[str, str]]] = {
    TraceTable.EVALUATIONS: {
        "trigger_names": "list",
        "outcome_output_ids": "list",
        "outcome_diagnoses": "list",
        "outcome_deadline_at_remaining": "int",
        "substitutions": "list",
    },
    TraceTable.OPPORTUNITY_TRANSITIONS: {"at_sequence": "int"},
    TraceTable.RISK_ASSESSMENTS: {
        "policy_ref_version": "int",
        "reached_step": "int",
        "reference_quote_derived_from_spread": "bool",
        "checks": "list",
    },
    TraceTable.MANAGEMENT_APPLICATIONS: {
        "application_at_sequence": "int",
        "application_applied": "bool",
        "application_protection_version": "int",
    },
    TraceTable.INTRABAR_RESOLUTIONS: {"series_used": "list"},
    TraceTable.LEDGER_SNAPSHOTS: {"at_sequence": "int", "open_position_ids": "list"},
    TraceTable.WAIT_EVENTS: {"at_sequence": "int", "arrived": "list"},
    TraceTable.INPUT_SUBSTITUTIONS: {"source_index": "int"},
    TraceTable.VALIDITY_RECHECKS: {"at_sequence": "int"},
}


def table_column_kinds(table: TraceTable) -> Mapping[str, str]:
    """表の各列の物理的な型（`string` / `int` / `bool` / `list`）。

    行が1件も無い表を書くときに使う。すべて文字列にしてしまうと、行のある表では
    `list` や `int` だった列が空の表では文字列になり、両方を読み込むときに型が食い違う。
    """
    names = table_columns(table)
    if table in _BORROWED_COLUMNS:
        declared = _BORROWED_KINDS.get(table, {})
        return {name: declared.get(name, "string") for name in names}
    row_type, secondaries = _TABLE_TYPES[table]
    kinds = column_kinds(row_type, secondaries=secondaries)
    return {name: kinds.get(name, "string") for name in names}


def _cost_column_names(kind: CostKind) -> tuple[str, str]:
    base = f"cost_{kind.value.lower()}"
    return (f"{base}_amount", f"{base}_currency")


def cost_columns(fill: FillRecord) -> dict[str, object]:
    """約定1件の費用を区分別の金額列にする（D06 §9.2、Q12 決定）。

    符号化された `costs` 列からは区分別の金額を復元できない（D02 §9.3 は復号を定義して
    いない）ため、口座通貨での計上額を区分ごとに2列ずつ足す。該当する区分の費用が無い約定
    では**どちらの列も `None`** にし、金額 0 の費用が記録された場合と区別する。
    """
    columns: dict[str, object] = {}
    for kind in CostKind:
        entry = fill.cost_of(kind)
        base = f"cost_{kind.value.lower()}"
        amount: Money | None = None if entry is None else entry.account
        columns[f"{base}_amount"] = None if amount is None else plain_decimal(amount.amount)
        columns[f"{base}_currency"] = None if amount is None else str(amount.currency)
    return columns
