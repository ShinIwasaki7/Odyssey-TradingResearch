"""AWS の実際の請求を 1 日 1 回取ってくる小さなツール（D43 §7.3、仮置き 33〜36、実装 PR 4）。

進行状況の画面の 5 分ごとの処理（`progress_page.tick`）の中から呼ぶ。Voyager Research
Engine からは呼ばない。AI を使わない。

- **呼ぶ時機**（仮置き 33。`due`）: 記録が無いとき、または「最後に成功した取得の UTC の日付が
  今日より前（成功が一度も無いときを含む）」かつ「最後の試みから 1 時間以上たった」とき。成功した
  日には 1 日 1 回だけ、失敗したら 1 時間ごとにやり直す。
- **問い合わせ**（`fetch`。仮置き 36）: 今月の実際は `GetCostAndUsage`（今月 1 日〜今日（今日は
  含まない）、粒度 `MONTHLY`、指標 `UnblendedCost`）。今日が 1 日なら問い合わせず 0。今日から
  月末までの予測は `GetCostForecast`（今日〜翌月 1 日、粒度 `MONTHLY`、指標 `UNBLENDED_COST`）。
  データが足りない予測（`DataUnavailableException`）は「予測なし」として成功に数える。
- **AWS の口**（`CostExplorer`）: 許した操作だけを通す包み（`cloud.GuardedClient`）で
  `get_cost_and_usage`・`get_cost_forecast` の 2 つだけを通す。窓口は `us-east-1`。鍵は
  Voyager Research Engine の利用者のプロファイル（`compute.yaml` の `aws.profile`。D43-1 (a)
  【決定】）。
- **記録**（仮置き 35）: `runs/viewer/aws_bill.json`（git 管理外）。項目は D43 §7.3.1 のとおり。
  遷移は表 2-3（D43 §7.3.4）。読めない・壊れた記録は無いものとして扱い、次の回に書き直す。
- **画面の形**（`bill_view`。D43 §7.1 の表と優先の順、仮置き 34）: 実際の請求と月末の請求見込みの
  2 つの箱の数・小さな文・色。

読むのはアカウントの費用の合計のドルだけ（成績でも市場の値でもない。D43 §10）。テストは偽物の口
だけで行う（AWS を呼ばない）。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol

from tools.ops.research_runner.cloud import GuardedClient, month_of
from tools.ops.research_runner.state import format_time, parse_time, write_json

__all__ = [
    "BILL_FILE",
    "COST_OPERATIONS",
    "ERROR_DENIED",
    "ERROR_OTHER",
    "ERROR_THROTTLED",
    "ERROR_UNREACHABLE",
    "FORECAST_UNAVAILABLE",
    "BillBox",
    "BillFailure",
    "BillRecord",
    "BillView",
    "CostExplorer",
    "CostSource",
    "bill_view",
    "client_config",
    "due",
    "fetch",
    "load_record",
    "save_record",
]

#: 記録のファイルの名前（進行状況の画面の隣。仮置き 35）。
BILL_FILE: Final = "aws_bill.json"
#: 請求を読む 2 つの操作（boto3 の名前。D43 §7.3.1。型板の権限では `ce:GetCostAndUsage`・
#: `ce:GetCostForecast`）。
COST_OPERATIONS: Final = frozenset({"get_cost_and_usage", "get_cost_forecast"})
#: Cost Explorer の窓口（公式の文書。D43 §7.3.1）。
CE_REGION: Final = "us-east-1"
#: 失敗した後にやり直すまでの長さ（仮置き 33）。
RETRY_AFTER: Final = timedelta(hours=1)
#: 最後の成功がこれより前なら「取得が止まっている」（仮置き 34）。
STOPPED_AFTER: Final = timedelta(days=2)
#: 1 回の呼び出しの時間の上限（つなぐ 5 秒・読む 10 秒・やり直しなし。2 つで 30 秒。仮置き 33。
#: `client_config`）。
CONNECT_TIMEOUT: Final = 5
READ_TIMEOUT: Final = 10
#: 取得の失敗の理由の識別子（D43 §7.3.1）。
ERROR_DENIED: Final = "denied"
ERROR_UNREACHABLE: Final = "unreachable"
ERROR_THROTTLED: Final = "throttled"
ERROR_OTHER: Final = "other"
ERRORS: Final = frozenset({ERROR_DENIED, ERROR_UNREACHABLE, ERROR_THROTTLED, ERROR_OTHER})
#: 予測が出ない理由（`DataUnavailableException`。D43 §7.3.2）。
FORECAST_UNAVAILABLE: Final = "data_unavailable"
_FORECAST_PROBLEMS: Final = frozenset({FORECAST_UNAVAILABLE})

_DENIED_CODES: Final = frozenset({"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"})
_THROTTLED_CODES: Final = frozenset(
    {"LimitExceededException", "ThrottlingException", "Throttling", "RequestLimitExceeded"}
)
_UNAVAILABLE_CODE: Final = "DataUnavailableException"
_TRANSIENT_STATUS: Final = frozenset({500, 502, 503, 504})
_DOLLARS: Final = "USD"


# --- 記録 -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BillRecord:
    """請求の取得の記録（D43 §7.3.1 の項目。表 2-3 の状態）。

    - `month`: 値の月（UTC の `YYYY-MM`）。値が無い（成功が一度も無い・月が替わって捨てた）ときは
      `None`。
    - `actual_usd`・`actual_through`: 今月の実際の額と、実際の分の最後の日（UTC の `YYYY-MM-DD`。
      月の 1 日は問い合わせないので `None`）。
    - `forecast_usd`・`forecast_problem`: 今日から月末までの予測（出なければ `None` と理由）。
    - `fetched_at`: 最後に成功した時刻。`last_attempt_at`: 最後に問い合わせた時刻。
    - `last_error`: 最後の試みの失敗の理由（`ERRORS`。成功なら `None`）。
    """

    month: str | None = None
    actual_usd: float | None = None
    actual_through: str | None = None
    forecast_usd: float | None = None
    forecast_problem: str | None = None
    fetched_at: str | None = None
    last_attempt_at: str | None = None
    last_error: str | None = None

    @property
    def has_values(self) -> bool:
        return self.month is not None and self.actual_usd is not None


def _optional_text(data: Mapping[str, Any], key: str) -> str | None:
    value = data[key]
    if value is not None and not isinstance(value, str):
        raise TypeError(key)
    return value


def _optional_number(data: Mapping[str, Any], key: str) -> float | None:
    value = data[key]
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise TypeError(key)
    return float(value)


def _optional_time(data: Mapping[str, Any], key: str) -> str | None:
    value = _optional_text(data, key)
    return None if value is None else format_time(parse_time(value))


def load_record(path: Path) -> BillRecord | None:
    """記録（無い・読めない・壊れているときは `None`: 表 2-3 の「記録が無い」）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        month = _optional_text(data, "month")
        if month is not None:
            datetime.strptime(month, "%Y-%m")  # noqa: DTZ007  形だけを確かめる
        through = _optional_text(data, "actual_through")
        if through is not None:
            date.fromisoformat(through)
        problem = _optional_text(data, "forecast_problem")
        error = _optional_text(data, "last_error")
        if (problem is not None and problem not in _FORECAST_PROBLEMS) or (
            error is not None and error not in ERRORS
        ):
            return None
        return BillRecord(
            month=month,
            actual_usd=_optional_number(data, "actual_usd"),
            actual_through=through,
            forecast_usd=_optional_number(data, "forecast_usd"),
            forecast_problem=problem,
            fetched_at=_optional_time(data, "fetched_at"),
            last_attempt_at=_optional_time(data, "last_attempt_at"),
            last_error=error,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_record(path: Path, record: BillRecord) -> None:
    write_json(
        path,
        {
            "month": record.month,
            "actual_usd": record.actual_usd,
            "actual_through": record.actual_through,
            "forecast_usd": record.forecast_usd,
            "forecast_problem": record.forecast_problem,
            "fetched_at": record.fetched_at,
            "last_attempt_at": record.last_attempt_at,
            "last_error": record.last_error,
        },
    )


# --- 呼ぶ時機と問い合わせ（表 2-3） ---------------------------------------------------------------


def _today(now: datetime) -> date:
    return parse_time(format_time(now)).date()


def due(record: BillRecord | None, now: datetime) -> bool:
    """問い合わせる回か（仮置き 33。表 2-3 の「呼ぶ時機」）。"""
    if record is None:
        return True
    if record.fetched_at is not None and parse_time(record.fetched_at).date() >= _today(now):
        return False  # 今日はもう成功した
    if record.last_attempt_at is None:
        return True
    return now - parse_time(record.last_attempt_at) >= RETRY_AFTER


class BillFailure(Exception):
    """問い合わせの失敗。`reason` は `ERRORS` の 1 つ。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class CostSource(Protocol):
    """請求の口（実物は `CostExplorer`。テストは偽物）。失敗は `BillFailure`。"""

    def actual(self, start: date, end: date) -> float:
        """`start`〜`end`（`end` は含まない）の実際の額（ドル）。"""
        ...

    def forecast(self, start: date, end: date) -> float | None:
        """`start`〜`end` の予測（ドル）。データが足りなければ `None`。"""
        ...


def _next_month(day: date) -> date:
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def _failed(record: BillRecord | None, month: str, now: datetime, reason: str) -> BillRecord:
    """失敗の遷移（表 2-3）。同じ月なら前回の値は残す。月が替わっていれば値を捨てる。"""
    stamp = format_time(now)
    if record is None:
        return BillRecord(last_attempt_at=stamp, last_error=reason)
    if record.month != month:
        return BillRecord(fetched_at=record.fetched_at, last_attempt_at=stamp, last_error=reason)
    return replace(record, last_attempt_at=stamp, last_error=reason)


def fetch(record: BillRecord | None, source: CostSource, now: datetime) -> BillRecord:
    """問い合わせて、次の記録を返す（表 2-3 の問い合わせの 4 つの列）。

    呼ぶ側が `due` を確かめてから呼ぶ。失敗はすべて記録にし、例外を外へ出さない（失敗が続いても
    1 時間に 1 回より多く問い合わせないように。仮置き 33）。
    """
    today = _today(now)
    first = today.replace(day=1)
    month = month_of(now)
    try:
        if today == first:
            actual, through = 0.0, None  # 月の 1 日は問い合わせない（仮置き 36）
        else:
            actual = source.actual(first, today)
            through = (today - timedelta(days=1)).isoformat()
        forecast = source.forecast(today, _next_month(today))
    except BillFailure as exc:
        return _failed(record, month, now, exc.reason)
    except Exception:  # noqa: BLE001  口の思わぬ誤りも「そのほか」として記録する
        return _failed(record, month, now, ERROR_OTHER)
    stamp = format_time(now)
    return BillRecord(
        month=month,
        actual_usd=actual,
        actual_through=through,
        forecast_usd=forecast,
        forecast_problem=FORECAST_UNAVAILABLE if forecast is None else None,
        fetched_at=stamp,
        last_attempt_at=stamp,
        last_error=None,
    )


# --- AWS の実物の口 ------------------------------------------------------------------------------


def _amount(value: Any) -> float:
    """`{"Amount": "1.23", "Unit": "USD"}` のドルの額。ドルでない・数でなければ `BillFailure`。"""
    if not isinstance(value, Mapping) or value.get("Unit") != _DOLLARS:
        raise BillFailure(ERROR_OTHER, "請求の額の単位がドルでない")
    try:
        number = float(str(value["Amount"]))
    except (KeyError, ValueError) as exc:
        raise BillFailure(ERROR_OTHER, "請求の額が数でない") from exc
    if not math.isfinite(number):
        raise BillFailure(ERROR_OTHER, "請求の額が数でない")
    return number


def _classify(error: BaseException) -> str:
    """boto3 の誤りを理由の識別子に直す（D43 §7.3.1）。"""
    from botocore.exceptions import (
        ClientError,
        ConnectionClosedError,
        ConnectTimeoutError,
        EndpointConnectionError,
        ReadTimeoutError,
    )

    if isinstance(error, ClientError):
        response = error.response or {}
        code = str(response.get("Error", {}).get("Code", ""))
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in _DENIED_CODES:
            return ERROR_DENIED
        if code in _THROTTLED_CODES:
            return ERROR_THROTTLED
        if status in _TRANSIENT_STATUS:
            return ERROR_UNREACHABLE
        return ERROR_OTHER
    unreachable = (
        EndpointConnectionError,
        ConnectTimeoutError,
        ReadTimeoutError,
        ConnectionClosedError,
    )
    if isinstance(error, unreachable):
        return ERROR_UNREACHABLE
    return ERROR_OTHER


def _error_code(error: BaseException) -> str:
    response = getattr(error, "response", None) or {}
    return str(response.get("Error", {}).get("Code", ""))


def client_config() -> Any:
    """Cost Explorer の client の設定（仮置き 33 の 30 秒）。

    やり直しをしない: botocore の `retries` の `max_attempts` は初回を除くやり直しの回数なので、
    初回を含む回数 `total_max_attempts` を 1 にする。つなぐ 5 秒・読む 10 秒で、2 つの問い合わせ
    でも 30 秒に収まる（失敗は 1 時間後にやり直す）。
    """
    from botocore.config import Config

    return Config(
        retries={"mode": "standard", "total_max_attempts": 1},
        connect_timeout=CONNECT_TIMEOUT,
        read_timeout=READ_TIMEOUT,
    )


@dataclass
class CostExplorer:
    """Cost Explorer の実物（boto3。名乗りは Voyager Research Engine の利用者のプロファイル。
    D43-1 (a)）。

    client は最初に呼ぶときに 1 回だけ作る（作るだけでは AWS を呼ばない）。許した 2 つの操作の
    ほかは呼ぶ前に断る（`GuardedClient`）。
    """

    client_factory: Callable[[], Any]
    _client: GuardedClient | None = None

    @classmethod
    def for_profile(cls, profile: str | None) -> CostExplorer:
        def factory() -> Any:
            import boto3

            session = boto3.session.Session(profile_name=profile, region_name=CE_REGION)
            return session.client("ce", region_name=CE_REGION, config=client_config())

        return cls(client_factory=factory)

    @property
    def client(self) -> GuardedClient:
        if self._client is None:
            self._client = GuardedClient(self.client_factory(), COST_OPERATIONS)
        return self._client

    def _call(self, name: str, **request: Any) -> Any:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return getattr(self.client, name)(**request)
        except (ClientError, BotoCoreError) as exc:
            if name == "get_cost_forecast" and _error_code(exc) == _UNAVAILABLE_CODE:
                return None
            raise BillFailure(_classify(exc), f"{name}: {type(exc).__name__}") from exc

    def actual(self, start: date, end: date) -> float:
        response = self._call(
            "get_cost_and_usage",
            TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
            Granularity="MONTHLY",
            Metrics=["UnblendedCost"],
        )
        results = (response or {}).get("ResultsByTime")
        if not isinstance(results, list) or not results:
            raise BillFailure(ERROR_OTHER, "get_cost_and_usage: 結果が無い")
        total = 0.0
        for item in results:
            if not isinstance(item, Mapping):
                raise BillFailure(ERROR_OTHER, "get_cost_and_usage: 結果の形が違う")
            total += _amount(item.get("Total", {}).get("UnblendedCost"))
        return total

    def forecast(self, start: date, end: date) -> float | None:
        response = self._call(
            "get_cost_forecast",
            TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
            Granularity="MONTHLY",
            Metric="UNBLENDED_COST",
        )
        if response is None:
            return None
        if not isinstance(response, Mapping):
            raise BillFailure(ERROR_OTHER, "get_cost_forecast: 結果の形が違う")
        return _amount(response.get("Total"))


# --- 画面の形（D43 §7.1、仮置き 34） --------------------------------------------------------------

#: 小さな文の色（`""` は灰、`red` は赤、`orange` は橙）。
TONE_PLAIN: Final = ""
TONE_RED: Final = "red"
TONE_ORANGE: Final = "orange"

_NOTE_ACTUAL: Final = "AWS の請求データ。1 日 1 回取得"
_NOTE_FORECAST: Final = "AWS が出す月末の予測"
_NOTE_FIRST_DAY: Final = "今月の請求はまだ無い（月の 1 日）"
_NOTE_NONE: Final = "まだ取得していません（1 日 1 回）"
_NOTE_NEW_MONTH: Final = "今月はまだ取得していません"
#: 権限が無いときの文（D43 §9 の 2026-12-16 の人間の決定）。設計書の番号を画面に出さず、人間が次に
#: することを手順書の見出し（`tools/cloud/aws/README.md` の「H. AWS の実際の請求を進行状況の画面に
#: 出す」）で示す。
_NOTE_DENIED: Final = (
    "AWS 側で、請求を読む権限の設定が要ります（手順: tools/cloud/aws/README.md の H）"
)
_NOTE_NO_FORECAST: Final = "AWS の予測はまだ出ません"


@dataclass(frozen=True, slots=True)
class BillBox:
    """1 つの箱（`value` が `None` なら大きな数は「—」）。"""

    label: str
    value: float | None
    note: str
    tone: str = TONE_PLAIN


@dataclass(frozen=True, slots=True)
class BillView:
    actual: BillBox
    forecast: BillBox


def _clock(text: str) -> str:
    moment = parse_time(text).astimezone()
    return f"{moment.month}/{moment.day} {moment:%H:%M}"


def _day(text: str) -> str:
    moment = parse_time(text).astimezone()
    return f"{moment.month}/{moment.day}"


def bill_view(record: BillRecord | None, now: datetime) -> BillView:
    """実際の請求と月末の請求見込みの 2 つの箱（D43 §7.1 の表と優先の順。仮置き 34）。

    優先の順: (1) 月が替わり今月の取得がまだ → (2) 権限が無い（赤） → (3) 最後の成功が 2 日より前
    （橙） → (4) 届かない・一時の誤り → (5) 予測だけ出ない。大きな数は、今月の値があれば前回の
    値、無ければ「—」。
    """
    if record is None:
        return BillView(
            BillBox("実際の請求", None, _NOTE_NONE), BillBox("月末の請求見込み", None, _NOTE_NONE)
        )
    current = record.has_values and record.month == month_of(now)
    actual = record.actual_usd if current else None
    through = record.actual_through if current else None
    label = "実際の請求"
    if through is not None:
        day = date.fromisoformat(through)
        label = f"実際の請求（{day.month}/{day.day} まで）"
    total = None if actual is None or record.forecast_usd is None else actual + record.forecast_usd

    def both(note: str, tone: str = TONE_PLAIN) -> BillView:
        return BillView(
            BillBox(label, actual, note, tone), BillBox("月末の請求見込み", total, note, tone)
        )

    if not current and record.fetched_at is not None:
        return both(_NOTE_NEW_MONTH)
    if record.last_error == ERROR_DENIED:
        return both(_NOTE_DENIED, TONE_RED)
    if (
        current
        and record.fetched_at is not None
        and (now - parse_time(record.fetched_at) > STOPPED_AFTER)
    ):
        return both(f"{_day(record.fetched_at)} 時点（取得が止まっている）", TONE_ORANGE)
    if record.last_error is not None:
        at = record.fetched_at if current else record.last_attempt_at
        note = f"{_clock(at)} 時点（次の 1 時間でやり直す）" if at else "次の 1 時間でやり直す"
        return both(note)
    first_day = actual is not None and through is None
    box = BillBox(label, actual, _NOTE_FIRST_DAY if first_day else _NOTE_ACTUAL)
    if record.forecast_usd is None:
        return BillView(box, BillBox("月末の請求見込み", None, _NOTE_NO_FORECAST))
    return BillView(box, BillBox("月末の請求見込み", total, _NOTE_FORECAST))
