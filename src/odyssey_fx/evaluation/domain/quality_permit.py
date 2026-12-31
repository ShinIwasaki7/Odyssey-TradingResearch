"""品質確認専用の許可の定義と要求（ADR-0036 第3項・第4項）。

関所（`evaluation.application.holdout_gate`）は、最終評価の許可（ADR-0014・D09 の後続版）とは
**別の型・別の手順**として品質確認専用の許可を持つ（ADR-0036 第3項。P1-3 の「最終評価用の
許可に目的名だけを追加する設計では不十分」）。

**許可の定義**（`QualityCheckDefinition`）: 品質確認のツールごとに版管理の定義ファイル
（`configs/quality_checks/<ツールの名前>.yaml`）を置き、人間が PR の merge で承認する（ADR-0036
第4項。PR #80 の仮置き 6 の決定）。定義が覆ってよいのは、制約の改定文（ADR-0037）が取得と封印の
取り込みを許す範囲（OANDA MT5 の 1 分足と、それから作る partition）の中だけで、許す品質確認は
封印の取り込みの受入れの検査だけ（ADR-0037 第9項、D03 §3.8.1 の注記）。出力は件数・時刻の範囲・
区間・ハッシュ・合否だけ（ADR-0037 第1項の 4）。本モジュールの型はこれらを構築時に確かめる。

**研究期間の定義**（ADR-0040 第1項・第2項。D03 §17.5・§17.6 の 1）: 研究期間の原ファイル
（`data/raw/oanda_mt5/<取得日>/<通貨>/`）の確認の読み取り（`RAW_FILE_VERIFICATION`）だけを覆う
定義も置ける。1 つの定義は研究履歴の区分だけか、2 つの封印の区分だけのどちらかを覆い、混ぜた定義と
隔離の区分を含む定義は拒む。研究履歴の定義は、期間が [2016-01-01T00:00Z, 2024-01-01T00:00Z) の
内側、種類が確認の読み取り、対象が原ファイル、出力が件数・ハッシュ・合否の部分集合に限る。封印の
定義の規則は変えない。原ファイルの保存先のルートディレクトリは区分で決まる
（`QualityCheckDefinition.raw_root`）。

**スワップの CSV の封印の部分の定義**（ADR-0036 第4項の 2026-12-02 の注記、D29 §3.9.4・仮置き
156【決定】）: データ源 `oanda_tokyo_swap_csv`（OANDA 東京サーバーの公開のスワップの CSV を人間が
ブラウザで保存したもの）の定義も置ける。区分は 2 つの封印の区分の中だけ、種類は受入れだけ、期間は
2024-01-01T00:00Z から、対象は原ファイル（保存先 `data/raw/oanda_swap/<取得日>/<ファイル>`。通貨ご
との階層は無く、1 本が 8 通貨を含むので対象の銘柄は書かない。SHA-256 が必須）、時間足は持たない、
出力は件数・ハッシュ・合否・時刻（日付の範囲）だけ（区間は出さない）。MT5 の 1 分足の定義の規則は
変えない。

**要求**（`QualityCheckRequest`）: 実行しようとするツールの名前と版・設定のダイジェスト・要求する
区分と期間・対象。関所は要求が承認済みの定義と一致することを確かめてから許可を出す。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Final

from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.domain.errors import EvaluationError
from odyssey_fx.marketdata.domain.access import (
    OANDA_SEALED_CLASSES,
    SEALED_RESEARCH_UNTIL,
    AccessClass,
)
from odyssey_fx.marketdata.domain.quality_access import (
    RESEARCH_QUALITY_CLASSES,
    RESEARCH_VERIFY_OUTPUT_KINDS,
    SEALED_INTAKE_OUTPUT_KINDS,
    SWAP_SEALED_OUTPUT_KINDS,
    AccessPeriod,
    PartitionTarget,
    QualityCheckKind,
    QualityOutputKind,
    QualityTarget,
    RawFileTarget,
    ToolRef,
)
from odyssey_fx.marketdata.domain.verified_raw import RESEARCH_RAW_ROOT

__all__ = [
    "RESEARCH_PERIOD",
    "RESEARCH_RAW_ROOT",
    "SEALED_INTAKE_DATASOURCE",
    "SEALED_INTAKE_SYMBOLS",
    "SEALED_RAW_ROOT",
    "SWAP_SEALED_DATASOURCE",
    "SWAP_SEALED_RAW_ROOT",
    "QualityCheckDefinition",
    "QualityCheckRequest",
    "QualityPermitRefusal",
    "QualityReadRefused",
    "QualityTargetKind",
]

#: 許可の定義が覆ってよいデータ源（OANDA MT5 API の 1 分足の列対応の宣言。ADR-0037 第1項の 2）。
SEALED_INTAKE_DATASOURCE: Final = "oanda_mt5_m1"

#: スワップの CSV の封印の部分の受入れのデータ源（ADR-0036 第4項の 2026-12-02 の注記、D29 §3.9.4・
#: 仮置き 156【決定】。ADR-0046 の承認で改定文の許す範囲に入った）。
SWAP_SEALED_DATASOURCE: Final = "oanda_tokyo_swap_csv"

#: 改定文が取得と取り込みを許す 8 通貨（ADR-0037 第1項の 2 の 1）。許可の定義の銘柄はこの中に限る。
SEALED_INTAKE_SYMBOLS: Final = frozenset(
    Symbol(code)
    for code in ("USDJPY", "USDCHF", "AUDJPY", "EURUSD", "EURJPY", "GBPJPY", "GBPUSD", "AUDUSD")
)

#: 封印の原ファイルの保存先（`data/raw/oanda_mt5_sealed/<取得日>/<通貨>/`。D03 §16 の
#: PR #109 の仮置き S2b-6）。品質確認の許可が覆う原ファイルはこの下に限る（旧データの CSV
#: `data/raw/market/` などを許可の対象にしない。ADR-0036 第4項）。
SEALED_RAW_ROOT: Final = ("data", "raw", "oanda_mt5_sealed")

#: スワップの CSV の原ファイルの保存先（`data/raw/oanda_swap/<取得日>/<ファイル>`。通貨ごとの階層は
#: 無い。D29 §3.2・§3.9.4）。スワップの定義が覆う原ファイルはこの下に限る。
SWAP_SEALED_RAW_ROOT: Final = ("data", "raw", "oanda_swap")

#: 研究履歴の区分の期間 `[2016-01-01T00:00Z, 2024-01-01T00:00Z)`（D03 §3.8）。研究期間の定義の
#: 期間はこの内側に限る（ADR-0040 第1項の 1）。
RESEARCH_PERIOD: Final = AccessPeriod(
    start=UtcTime.from_components(2016, 1, 1), end=SEALED_RESEARCH_UNTIL
)


class QualityTargetKind(Enum):
    """許可の定義が覆う対象の種類（ADR-0036 第4項の「partition か原ファイルか」）。"""

    RAW_FILE = "RAW_FILE"
    PARTITION = "PARTITION"


def _require_hex64(value: object, label: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
    ):
        raise EvaluationError(f"{label} must be 64 lowercase hex digits")


def _require_classes(classes: object, label: str) -> None:
    if (
        not isinstance(classes, frozenset)
        or not classes
        or not all(isinstance(item, AccessClass) for item in classes)
    ):
        raise EvaluationError(f"{label} must be a non-empty frozenset of AccessClass")


@dataclass(frozen=True, slots=True)
class QualityCheckDefinition:
    """承認済みの品質確認のツールの許可の定義（ADR-0036 第4項）。

    `source` は定義ファイルの保存先（拒否の理由に示すためのもの。照合には使わない）。

    区分が研究履歴だけなら研究期間の定義（確認の読み取り）、2 つの封印の区分の中なら封印の定義
    として、それぞれの規則を確かめる（ADR-0040 第2項。モジュールの説明文）。
    """

    tool: ToolRef
    config_digest: str
    datasource: str
    check_kind: QualityCheckKind
    classes: frozenset[AccessClass]
    period: AccessPeriod
    target_kind: QualityTargetKind
    symbols: frozenset[Symbol]
    timeframes: frozenset[str]
    output_kinds: frozenset[QualityOutputKind]
    source: str

    def __post_init__(self) -> None:
        if not isinstance(self.tool, ToolRef):
            raise EvaluationError("QualityCheckDefinition.tool must be a ToolRef")
        _require_hex64(self.config_digest, "QualityCheckDefinition.config_digest")
        if self.datasource not in (SEALED_INTAKE_DATASOURCE, SWAP_SEALED_DATASOURCE):
            raise EvaluationError(
                f"a quality-check permit may only cover the OANDA MT5 one-minute data"
                f" ({SEALED_INTAKE_DATASOURCE}) or the sealed part of the swap CSV"
                f" ({SWAP_SEALED_DATASOURCE}), got {self.datasource!r} (ADR-0036 第4項と同項の"
                " 2026-12-02 の注記、ADR-0037 第1項の 2。旧データの CSV の 2024 年以降は対象に"
                "しない)"
            )
        if not isinstance(self.check_kind, QualityCheckKind):
            raise EvaluationError("QualityCheckDefinition.check_kind must be a QualityCheckKind")
        _require_classes(self.classes, "QualityCheckDefinition.classes")
        if AccessClass.RESEARCH_HISTORY in self.classes and not self.is_research:
            raise EvaluationError(
                "a quality-check permit covers the research-history class alone or the two OANDA"
                f" MT5 sealed classes only; got {sorted(item.value for item in self.classes)}"
                " (混ぜた定義は拒む。ADR-0040 第2項の 1)"
            )
        if not isinstance(self.period, AccessPeriod):
            raise EvaluationError("QualityCheckDefinition.period must be an AccessPeriod")
        if not isinstance(self.target_kind, QualityTargetKind):
            raise EvaluationError("QualityCheckDefinition.target_kind must be a QualityTargetKind")
        if self.is_swap:
            self._require_swap_scope()
        if self.is_research:
            self._require_research_scope()
        else:
            self._require_sealed_scope()
        if (
            not isinstance(self.symbols, frozenset)
            or not self.symbols
            or not all(isinstance(item, Symbol) for item in self.symbols)
        ):
            raise EvaluationError("QualityCheckDefinition.symbols must be a non-empty frozenset")
        outside_symbols = sorted(
            str(item) for item in self.symbols if item not in SEALED_INTAKE_SYMBOLS
        )
        if outside_symbols:
            raise EvaluationError(
                f"a quality-check permit may only cover the 8 currencies of the revised"
                f" constraint, got {outside_symbols} (ADR-0037 第1項の 2 の 1)"
            )
        if not isinstance(self.timeframes, frozenset) or not all(
            isinstance(item, str) and item for item in self.timeframes
        ):
            raise EvaluationError("QualityCheckDefinition.timeframes must be a frozenset of str")
        if self.is_swap and self.timeframes:
            raise EvaluationError(
                "a quality-check permit on the swap CSV has no timeframes (D29 仮置き 156)"
            )
        if not self.is_swap and not self.timeframes:
            raise EvaluationError("QualityCheckDefinition.timeframes must be a non-empty frozenset")
        if (
            not isinstance(self.output_kinds, frozenset)
            or not self.output_kinds
            or not all(isinstance(item, QualityOutputKind) for item in self.output_kinds)
        ):
            raise EvaluationError("QualityCheckDefinition.output_kinds must be a non-empty set")
        if self.is_research:
            allowed = RESEARCH_VERIFY_OUTPUT_KINDS
        elif self.is_swap:
            allowed = SWAP_SEALED_OUTPUT_KINDS
        else:
            allowed = SEALED_INTAKE_OUTPUT_KINDS
        extra = sorted(kind.value for kind in self.output_kinds if kind not in allowed)
        if extra:
            if self.is_swap:
                raise EvaluationError(
                    "the acceptance of the sealed part of the swap CSV may only output counts,"
                    f" hashes, pass/fail and times (date ranges), got {extra} (D29 仮置き 156)"
                )
            if self.is_research:
                raise EvaluationError(
                    "the verification read of the research raw files may only output counts,"
                    f" hashes and pass/fail, got {extra} (ADR-0040 第1項の 5)"
                )
            raise EvaluationError(
                f"the sealed intake may only output counts, times, intervals, hashes and"
                f" pass/fail, got {extra} (ADR-0037 第1項の 4)"
            )
        if not isinstance(self.source, str) or not self.source:
            raise EvaluationError("QualityCheckDefinition.source must be a non-empty str")

    @property
    def is_research(self) -> bool:
        """研究期間の定義（区分が研究履歴だけ）か。"""
        return self.classes == RESEARCH_QUALITY_CLASSES

    @property
    def is_swap(self) -> bool:
        """スワップの CSV の封印の部分の定義（データ源が `oanda_tokyo_swap_csv`）か。"""
        return self.datasource == SWAP_SEALED_DATASOURCE

    @property
    def raw_root(self) -> tuple[str, ...]:
        """原ファイルの保存先のルートディレクトリ（区分とデータ源で決まる。ADR-0040 第2項の 2、
        D29 §3.9.4）。"""
        if self.is_swap:
            return SWAP_SEALED_RAW_ROOT
        return RESEARCH_RAW_ROOT if self.is_research else SEALED_RAW_ROOT

    def _require_research_scope(self) -> None:
        """研究期間の定義の規則（ADR-0040 第1項、D03 §17.6 の 1）。"""
        if self.check_kind is not QualityCheckKind.RAW_FILE_VERIFICATION:
            raise EvaluationError(
                "a quality-check permit on the research-history class only covers the"
                f" verification read of raw files (RAW_FILE_VERIFICATION), got {self.check_kind}"
                " (ADR-0040 第1項の 4・6)"
            )
        if not RESEARCH_PERIOD.contains_period(self.period):
            raise EvaluationError(
                f"the period of a research-history quality-check permit must lie inside"
                f" [{RESEARCH_PERIOD.start}, {RESEARCH_PERIOD.end}), got"
                f" [{self.period.start}, {self.period.end}) (ADR-0040 第1項の 1)"
            )
        if self.target_kind is not QualityTargetKind.RAW_FILE:
            raise EvaluationError(
                "a research-history quality-check permit only covers raw files"
                f" (RAW_FILE), got {self.target_kind.value} (ADR-0040 第1項の 5)"
            )

    def _require_sealed_scope(self) -> None:
        """封印の定義の規則（ADR-0036 第4項・ADR-0037。今までのまま）。"""
        if self.check_kind is not QualityCheckKind.ACCEPTANCE:
            raise EvaluationError(
                "the only quality check allowed on data from 2024 is the acceptance of the"
                f" sealed intake, got {self.check_kind} (ADR-0037 第9項、D03 §3.8.1)"
            )
        outside = sorted(item.value for item in self.classes if item not in OANDA_SEALED_CLASSES)
        if outside:
            raise EvaluationError(
                f"a quality-check permit may only cover the two OANDA MT5 sealed classes or the"
                f" research-history class alone, got {outside} (隔離の区分は隔離を保つ。混ぜた"
                " 定義は拒む。ADR-0036 第4項・第6項、ADR-0038 第6項、ADR-0040 第2項の 1・4)"
            )
        if self.period.start < SEALED_RESEARCH_UNTIL:
            raise EvaluationError(
                f"the period of a quality-check permit starts at {SEALED_RESEARCH_UNTIL} or"
                f" later, got {self.period.start} (ADR-0037 第2項の 1)"
            )

    def _require_swap_scope(self) -> None:
        """スワップの CSV の封印の部分の定義の規則（D29 §3.9.4・仮置き 156【決定】）。

        区分が研究履歴だけの定義と、対象が原ファイルでない定義をここで拒む。区分（2 つの封印の区分の
        中だけ）・種類（受入れだけ）・期間（2024-01-01T00:00Z から）は、続けて封印の定義の規則
        （`_require_sealed_scope`）で確かめる。
        """
        if self.is_research:
            raise EvaluationError(
                "a quality-check permit on the swap CSV covers the two sealed classes only"
                " (D29 仮置き 156)"
            )
        if self.target_kind is not QualityTargetKind.RAW_FILE:
            raise EvaluationError(
                "a quality-check permit on the swap CSV only covers raw files (RAW_FILE), got"
                f" {self.target_kind.value} (D29 仮置き 156)"
            )


@dataclass(frozen=True, slots=True)
class QualityCheckRequest:
    """品質確認の読み取りの要求（ツールの名前と版・設定のダイジェスト・区分と期間・対象）。"""

    tool: ToolRef
    config_digest: str
    check_kind: QualityCheckKind
    classes: frozenset[AccessClass]
    period: AccessPeriod
    targets: tuple[QualityTarget, ...]
    output_kinds: frozenset[QualityOutputKind]

    def __post_init__(self) -> None:
        if not isinstance(self.tool, ToolRef):
            raise EvaluationError("QualityCheckRequest.tool must be a ToolRef")
        _require_hex64(self.config_digest, "QualityCheckRequest.config_digest")
        if not isinstance(self.check_kind, QualityCheckKind):
            raise EvaluationError("QualityCheckRequest.check_kind must be a QualityCheckKind")
        _require_classes(self.classes, "QualityCheckRequest.classes")
        if not isinstance(self.period, AccessPeriod):
            raise EvaluationError("QualityCheckRequest.period must be an AccessPeriod")
        if (
            not isinstance(self.targets, tuple)
            or not self.targets
            or not all(isinstance(item, PartitionTarget | RawFileTarget) for item in self.targets)
        ):
            raise EvaluationError("QualityCheckRequest.targets must be a non-empty tuple")
        if (
            not isinstance(self.output_kinds, frozenset)
            or not self.output_kinds
            or not all(isinstance(item, QualityOutputKind) for item in self.output_kinds)
        ):
            raise EvaluationError("QualityCheckRequest.output_kinds must be a non-empty set")


class QualityPermitRefusal(Enum):
    """品質確認の許可を出さなかった・記録に失敗した理由（ADR-0036 第7項）。"""

    #: 要求のツールの名前と版に一致する承認済みの定義が無い。
    NO_DEFINITION = "NO_DEFINITION"
    #: 設定のダイジェスト・品質確認の種類・出力の種類が定義と一致しない。
    DEFINITION_MISMATCH = "DEFINITION_MISMATCH"
    #: 要求の区分・期間・対象が定義の外にある。
    OUTSIDE_DEFINITION = "OUTSIDE_DEFINITION"
    #: 隔離の区分を要求した（品質確認の許可があっても隔離を保つ。ADR-0036 第6項）。
    QUARANTINED = "QUARANTINED"
    #: 閲覧の記録が読めない・構造の誤りがある・追記に失敗した（読み取りを始めない）。
    RECORD_FAILED = "RECORD_FAILED"


@dataclass(frozen=True, slots=True)
class QualityReadRefused:
    """品質確認の読み取りを始めない（または終了の行を書けなかった）こと。"""

    kind: QualityPermitRefusal
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, QualityPermitRefusal):
            raise EvaluationError("QualityReadRefused.kind must be a QualityPermitRefusal")
        if not isinstance(self.detail, str) or not self.detail:
            raise EvaluationError("QualityReadRefused.detail must be a non-empty str")
