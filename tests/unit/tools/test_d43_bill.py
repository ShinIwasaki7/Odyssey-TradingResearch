"""研究の画面の見直し D43 の実装 PR 4 のテスト（AWS の実際の請求を進行状況の画面に出す）。

照合表（D43 §11.2）の P4 の「実際の請求（M/D まで）」「月末の請求見込み」の 2 つの箱と、取れない
ときの 6 つの表示（§7.1 の表）・優先の順（仮置き 34）・呼ぶ時機（仮置き 33）・問い合わせの期間
（仮置き 36）・記録の遷移（表 2-3）を、**偽物の口だけ**で確かめる。AWS は呼ばない（boto3 の
client を作らない）。金額はすべて架空。本物の `runs/`・作業用の写しには触れない（D43 §10）。
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError

from tools.viewer import aws_bill, demo_screens
from tools.viewer.aws_bill import (
    ERROR_DENIED,
    ERROR_OTHER,
    ERROR_THROTTLED,
    ERROR_UNREACHABLE,
    FORECAST_UNAVAILABLE,
    BillFailure,
    BillRecord,
    CostExplorer,
    bill_view,
    due,
    fetch,
    load_record,
    save_record,
)
from tools.viewer.progress_data import Paths, collect
from tools.viewer.progress_page import Git, render, tick

#: 見本の世界と同じ時刻（UTC 12 月 14 日）。
NOW = datetime(2026, 12, 14, 11, 34, tzinfo=UTC)
_NOTE_DENIED = "AWS 側で、請求を読む権限の設定が要ります（手順: tools/cloud/aws/README.md の H）"


# --- 偽物の口 ---------------------------------------------------------------------------------


@dataclass
class FakeSource:
    """偽物の請求の口（呼ばれた期間を記録する）。値か `BillFailure` を返す。"""

    actual_usd: float | BillFailure = 11.82
    forecast_usd: float | None | BillFailure = 7.68
    calls: list[tuple[str, date, date]] = field(default_factory=list)

    def actual(self, start: date, end: date) -> float:
        self.calls.append(("actual", start, end))
        if isinstance(self.actual_usd, BillFailure):
            raise self.actual_usd
        return self.actual_usd

    def forecast(self, start: date, end: date) -> float | None:
        self.calls.append(("forecast", start, end))
        if isinstance(self.forecast_usd, BillFailure):
            raise self.forecast_usd
        return self.forecast_usd


@dataclass
class FakeClient:
    """偽物の boto3 の Cost Explorer の client（要求を記録し、決めた応答か誤りを返す）。"""

    usage: Any = None
    forecast: Any = None
    requests: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _answer(self, name: str, answer: Any, request: dict[str, Any]) -> Any:
        self.requests.append((name, request))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def get_cost_and_usage(self, **request: Any) -> Any:
        return self._answer("get_cost_and_usage", self.usage, request)

    def get_cost_forecast(self, **request: Any) -> Any:
        return self._answer("get_cost_forecast", self.forecast, request)

    def get_cost_and_usage_with_resources(self, **request: Any) -> Any:  # 許していない操作
        raise AssertionError("呼ばれてはいけない")


def _usage(amount: str = "11.82", unit: str = "USD") -> dict[str, Any]:
    return {"ResultsByTime": [{"Total": {"UnblendedCost": {"Amount": amount, "Unit": unit}}}]}


def _forecast(amount: str = "7.68", unit: str = "USD") -> dict[str, Any]:
    return {"Total": {"Amount": amount, "Unit": unit}}


def _client_error(code: str, status: int = 400) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "x"}, "ResponseMetadata": {"HTTPStatusCode": status}},
        "GetCostAndUsage",
    )


def _explorer(client: FakeClient) -> CostExplorer:
    return CostExplorer(client_factory=lambda: client)


def _t(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _success(at: datetime, **values: Any) -> BillRecord:
    base: dict[str, Any] = {
        "month": _t(at)[:7],
        "actual_usd": 11.82,
        "actual_through": (at.date() - timedelta(days=1)).isoformat(),
        "forecast_usd": 7.68,
        "fetched_at": _t(at),
        "last_attempt_at": _t(at),
    }
    base.update(values)
    return BillRecord(**base)


# --- 問い合わせの期間（仮置き 36）と記録の遷移（表 2-3） ---------------------------------------


def test_queries_use_this_month_until_yesterday_and_forecast_to_next_month() -> None:
    source = FakeSource()
    record = fetch(None, source, NOW)
    assert source.calls == [
        ("actual", date(2026, 12, 1), date(2026, 12, 14)),
        ("forecast", date(2026, 12, 14), date(2027, 1, 1)),
    ]
    assert record == BillRecord(
        month="2026-12",
        actual_usd=11.82,
        actual_through="2026-12-13",
        forecast_usd=7.68,
        forecast_problem=None,
        fetched_at="2026-12-14T11:34:00Z",
        last_attempt_at="2026-12-14T11:34:00Z",
        last_error=None,
    )


def test_first_day_of_the_month_does_not_ask_the_actual() -> None:
    first = datetime(2026, 11, 1, 3, 0, tzinfo=UTC)
    source = FakeSource()
    record = fetch(None, source, first)
    assert source.calls == [("forecast", date(2026, 11, 1), date(2026, 12, 1))]
    assert (record.actual_usd, record.actual_through, record.forecast_usd) == (0.0, None, 7.68)
    view = bill_view(record, first)
    assert (view.actual.label, view.actual.value) == ("実際の請求", 0.0)
    assert view.actual.note == "今月の請求はまだ無い（月の 1 日）"
    assert view.forecast.value == pytest.approx(7.68)


def test_month_is_utc() -> None:
    """日本の時刻では 12 月 1 日でも、UTC の 11 月 30 日なら 11 月を数える。"""
    moment = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    source = FakeSource()
    record = fetch(None, source, moment)
    assert record.month == "2026-11"
    assert source.calls[0] == ("actual", date(2026, 11, 1), date(2026, 11, 30))


def test_forecast_unavailable_is_a_success_without_forecast() -> None:
    record = fetch(None, FakeSource(forecast_usd=None), NOW)
    assert record.last_error is None and record.fetched_at is not None
    assert (record.forecast_usd, record.forecast_problem) == (None, FORECAST_UNAVAILABLE)


@pytest.mark.parametrize("reason", [ERROR_DENIED, ERROR_UNREACHABLE, ERROR_THROTTLED, ERROR_OTHER])
def test_failure_without_a_record_keeps_only_the_attempt(reason: str) -> None:
    record = fetch(None, FakeSource(actual_usd=BillFailure(reason, "x")), NOW)
    assert record == BillRecord(last_attempt_at=_t(NOW), last_error=reason)


def test_failure_in_the_same_month_keeps_the_previous_values() -> None:
    before = _success(NOW - timedelta(days=1))
    after = fetch(before, FakeSource(forecast_usd=BillFailure(ERROR_DENIED, "x")), NOW)
    assert (after.actual_usd, after.forecast_usd, after.fetched_at) == (
        11.82,
        7.68,
        before.fetched_at,
    )
    assert (after.last_attempt_at, after.last_error) == (_t(NOW), ERROR_DENIED)


def test_failure_after_the_month_changed_drops_last_months_values() -> None:
    before = _success(datetime(2026, 11, 30, 23, 58, tzinfo=UTC))
    moment = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
    after = fetch(before, FakeSource(forecast_usd=BillFailure(ERROR_UNREACHABLE, "x")), moment)
    assert after == BillRecord(
        fetched_at=before.fetched_at, last_attempt_at=_t(moment), last_error=ERROR_UNREACHABLE
    )


def test_success_after_a_failure_clears_the_error_and_overwrites() -> None:
    before = BillRecord(last_attempt_at=_t(NOW - timedelta(hours=1)), last_error=ERROR_DENIED)
    after = fetch(before, FakeSource(actual_usd=20.0), NOW)
    assert after.last_error is None and after.actual_usd == 20.0


def test_unexpected_errors_of_the_source_are_recorded_as_other() -> None:
    class Broken(FakeSource):
        def actual(self, start: date, end: date) -> float:
            raise RuntimeError("思わぬ誤り")

    assert fetch(None, Broken(), NOW).last_error == ERROR_OTHER


# --- 呼ぶ時機（仮置き 33。表 2-3 の「呼ぶ時機に当たらない」の列） ---------------------------


def test_due_when_there_is_no_record() -> None:
    assert due(None, NOW)


def test_not_due_after_a_success_today() -> None:
    assert not due(_success(NOW - timedelta(hours=11)), NOW)


def test_success_yesterday_waits_one_hour_after_the_last_attempt() -> None:
    """例: UTC 23:58 に成功し、00:03 に処理が来たときは呼ばない（表 2-3）。"""
    success = _success(datetime(2026, 12, 13, 23, 58, tzinfo=UTC))
    assert not due(success, datetime(2026, 12, 14, 0, 3, tzinfo=UTC))
    assert due(success, datetime(2026, 12, 14, 0, 58, tzinfo=UTC))


def test_failure_retries_after_one_hour() -> None:
    failed = BillRecord(last_attempt_at=_t(NOW), last_error=ERROR_UNREACHABLE)
    assert not due(failed, NOW + timedelta(minutes=59))
    assert due(failed, NOW + timedelta(hours=1))


# --- 記録のファイル（仮置き 35） -----------------------------------------------------------------


def test_record_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "aws_bill.json"
    record = fetch(None, FakeSource(forecast_usd=None), NOW)
    save_record(path, record)
    assert load_record(path) == record
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {
        "month",
        "actual_usd",
        "actual_through",
        "forecast_usd",
        "forecast_problem",
        "fetched_at",
        "last_attempt_at",
        "last_error",
    }


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        '{"month": "2026-12"}',
        json.dumps(
            {
                **dict.fromkeys(
                    (
                        "month",
                        "actual_usd",
                        "actual_through",
                        "forecast_usd",
                        "forecast_problem",
                        "fetched_at",
                        "last_attempt_at",
                    )
                ),
                "last_error": "unknown",
            }
        ),  # fmt: skip
        json.dumps(
            {
                **dict.fromkeys(
                    (
                        "month",
                        "actual_through",
                        "forecast_usd",
                        "forecast_problem",
                        "fetched_at",
                        "last_attempt_at",
                        "last_error",
                    )
                ),
                "actual_usd": "11.82",
            }
        ),  # fmt: skip
    ],
)
def test_unreadable_record_counts_as_missing(tmp_path: Path, text: str) -> None:
    path = tmp_path / "aws_bill.json"
    path.write_text(text, encoding="utf-8")
    assert load_record(path) is None
    assert load_record(tmp_path / "missing.json") is None


# --- AWS の口（偽物の client。boto3 の client は作らない） -------------------------------------


def test_explorer_sends_the_design_requests() -> None:
    client = FakeClient(usage=_usage(), forecast=_forecast())
    explorer = _explorer(client)
    assert explorer.actual(date(2026, 12, 1), date(2026, 12, 14)) == pytest.approx(11.82)
    assert explorer.forecast(date(2026, 12, 14), date(2027, 1, 1)) == pytest.approx(7.68)
    assert client.requests == [
        (
            "get_cost_and_usage",
            {
                "TimePeriod": {"Start": "2026-12-01", "End": "2026-12-14"},
                "Granularity": "MONTHLY",
                "Metrics": ["UnblendedCost"],
            },
        ),
        (
            "get_cost_forecast",
            {
                "TimePeriod": {"Start": "2026-12-14", "End": "2027-01-01"},
                "Granularity": "MONTHLY",
                "Metric": "UNBLENDED_COST",
            },
        ),
    ]


def test_explorer_allows_only_the_two_operations() -> None:
    assert aws_bill.COST_OPERATIONS == {"get_cost_and_usage", "get_cost_forecast"}
    explorer = _explorer(FakeClient())
    with pytest.raises(PermissionError):
        _ = explorer.client.get_cost_and_usage_with_resources


def test_explorer_does_not_create_the_client_until_asked() -> None:
    made: list[int] = []
    explorer = CostExplorer(client_factory=lambda: made.append(1))
    assert made == [] and explorer.client_factory is not None
    # 実物の口も、作るだけでは boto3 の client を作らない（AWS を呼ばない）。
    real = CostExplorer.for_profile("odyssey-runner")
    assert real._client is None


def test_client_does_not_retry_and_has_short_timeouts() -> None:
    """やり直しは初回を含めて 1 回だけ（`total_max_attempts`）。2 つの問い合わせで 30 秒以内。"""
    config = aws_bill.client_config()
    assert config.retries == {"mode": "standard", "total_max_attempts": 1}
    assert (config.connect_timeout, config.read_timeout) == (5, 10)
    assert 2 * (config.connect_timeout + config.read_timeout) <= 30


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (_client_error("AccessDeniedException"), ERROR_DENIED),
        (_client_error("AccessDenied", 403), ERROR_DENIED),
        (_client_error("LimitExceededException"), ERROR_THROTTLED),
        (_client_error("InternalError", 503), ERROR_UNREACHABLE),
        (_client_error("ValidationException"), ERROR_OTHER),
        (_client_error("DataUnavailableException"), ERROR_OTHER),  # 実際の額では「そのほか」
        (EndpointConnectionError(endpoint_url="https://ce.us-east-1.amazonaws.com"),
         ERROR_UNREACHABLE),
        (NoCredentialsError(), ERROR_OTHER),
    ],
)  # fmt: skip
def test_explorer_maps_errors_to_reasons(error: BaseException, reason: str) -> None:
    with pytest.raises(BillFailure) as caught:
        _explorer(FakeClient(usage=error)).actual(date(2026, 12, 1), date(2026, 12, 14))
    assert caught.value.reason == reason


def test_forecast_data_unavailable_means_no_forecast() -> None:
    client = FakeClient(forecast=_client_error("DataUnavailableException"))
    assert _explorer(client).forecast(date(2026, 12, 14), date(2027, 1, 1)) is None


@pytest.mark.parametrize(
    "usage",
    [_usage(unit="JPY"), _usage(amount="abc"), _usage(amount="nan"), {"ResultsByTime": []}, {}],
)
def test_explorer_rejects_non_dollar_or_broken_answers(usage: dict[str, Any]) -> None:
    with pytest.raises(BillFailure) as caught:
        _explorer(FakeClient(usage=usage)).actual(date(2026, 12, 1), date(2026, 12, 14))
    assert caught.value.reason == ERROR_OTHER
    with pytest.raises(BillFailure):
        _explorer(FakeClient(forecast=_forecast(unit="JPY"))).forecast(
            date(2026, 12, 14), date(2027, 1, 1)
        )


# --- 取れないときの表示（D43 §7.1 の表と優先の順。仮置き 34） ---------------------------------


def test_normal_boxes() -> None:
    view = bill_view(_success(NOW - timedelta(hours=1)), NOW)
    assert (view.actual.label, view.actual.value, view.actual.note) == (
        "実際の請求（12/13 まで）",
        11.82,
        "AWS の請求データ。1 日 1 回取得",
    )
    assert view.forecast.label == "月末の請求見込み"
    assert view.forecast.value == pytest.approx(19.50)
    assert view.forecast.note == "AWS が出す月末の予測"


def test_row1_no_record() -> None:
    view = bill_view(None, NOW)
    for box in (view.actual, view.forecast):
        assert (box.value, box.note) == (None, "まだ取得していません（1 日 1 回）")


def test_row2_denied_keeps_this_months_value_in_red() -> None:
    record = fetch(
        _success(NOW - timedelta(days=1)),
        FakeSource(actual_usd=BillFailure(ERROR_DENIED, "x")),
        NOW,
    )
    view = bill_view(record, NOW)
    assert (view.actual.value, view.actual.tone, view.actual.note) == (11.82, "red", _NOTE_DENIED)
    assert view.forecast.tone == "red" and view.forecast.value == pytest.approx(19.50)
    never = bill_view(BillRecord(last_attempt_at=_t(NOW), last_error=ERROR_DENIED), NOW)
    assert (never.actual.value, never.forecast.value, never.actual.tone) == (None, None, "red")


def test_denied_note_points_to_the_readme_section_without_design_numbers() -> None:
    """権限が無いときの文は設計書の番号を出さず、手順書の H を指す（D43 §9。2026-12-16 の人間の
    決定）。指した見出しが手順書にあること・手順書の検査の段が同じ文を引くことも見る。"""
    view = bill_view(BillRecord(last_attempt_at=_t(NOW), last_error=ERROR_DENIED), NOW)
    assert view.actual.note == _NOTE_DENIED
    assert "D43" not in _NOTE_DENIED and "第" not in _NOTE_DENIED and "節" not in _NOTE_DENIED
    readme = (Path(__file__).parents[3] / "tools/cloud/aws/README.md").read_text(encoding="utf-8")
    assert re.search(r"^### H\. AWS の実際の請求を進行状況の画面に出す", readme, re.MULTILINE)
    assert f"赤い「{_NOTE_DENIED}」" in readme


@pytest.mark.parametrize("reason", [ERROR_UNREACHABLE, ERROR_THROTTLED, ERROR_OTHER])
def test_row3_transient_failure_shows_the_time_of_the_value(reason: str) -> None:
    success = _success(NOW - timedelta(hours=20))
    record = fetch(success, FakeSource(actual_usd=BillFailure(reason, "x")), NOW)
    view = bill_view(record, NOW)
    local = (NOW - timedelta(hours=20)).astimezone()
    expected = f"{local.month}/{local.day} {local:%H:%M} 時点（次の 1 時間でやり直す）"
    assert (view.actual.value, view.actual.note, view.actual.tone) == (11.82, expected, "")
    assert view.forecast.note == expected
    # 値が一度も無いときは「—」と、試みた時刻。
    never = bill_view(BillRecord(last_attempt_at=_t(NOW), last_error=reason), NOW)
    assert never.actual.value is None and never.actual.note.endswith("（次の 1 時間でやり直す）")


def test_row4_only_the_forecast_is_missing() -> None:
    view = bill_view(_success(NOW, forecast_usd=None, forecast_problem=FORECAST_UNAVAILABLE), NOW)
    assert view.actual.value == 11.82 and view.actual.note == "AWS の請求データ。1 日 1 回取得"
    assert (view.forecast.value, view.forecast.note) == (None, "AWS の予測はまだ出ません")


def test_row5_new_month_hides_last_months_value() -> None:
    old = _success(datetime(2026, 11, 30, 23, 58, tzinfo=UTC))
    view = bill_view(old, datetime(2026, 12, 1, 0, 3, tzinfo=UTC))
    for box in (view.actual, view.forecast):
        assert (box.value, box.note) == (None, "今月はまだ取得していません")
    assert view.actual.label == "実際の請求"


def test_row6_success_older_than_two_days_is_orange() -> None:
    fetched = NOW - timedelta(days=2, minutes=1)
    view = bill_view(_success(fetched), NOW)
    local = fetched.astimezone()
    assert view.actual.value == 11.82 and view.actual.tone == "orange"
    assert view.actual.note == f"{local.month}/{local.day} 時点（取得が止まっている）"
    assert bill_view(_success(NOW - timedelta(days=2)), NOW).actual.tone == ""


def test_priority_order_of_the_texts() -> None:
    """(1) 月替わり → (2) 権限が無い → (3) 2 日より前 → (4) 一時の誤り → (5) 予測だけ。"""
    stale = _success(
        NOW - timedelta(days=3), forecast_usd=None, forecast_problem=FORECAST_UNAVAILABLE
    )
    # (2) が (3)・(5) より先。
    view = bill_view(_with(stale, last_error=ERROR_DENIED), NOW)
    assert view.actual.note == _NOTE_DENIED and view.forecast.note == _NOTE_DENIED
    # (3) が (4)・(5) より先。
    view = bill_view(_with(stale, last_error=ERROR_UNREACHABLE), NOW)
    assert view.actual.tone == "orange" and view.forecast.tone == "orange"
    # (4) が (5) より先。
    fresh = _with(stale, fetched_at=_t(NOW - timedelta(hours=2)), last_error=ERROR_THROTTLED)
    assert bill_view(fresh, NOW).forecast.note.endswith("（次の 1 時間でやり直す）")
    # (1) が (2) より先（月が替わって値を捨てた後の権限の失敗）。
    dropped = BillRecord(
        fetched_at=_t(NOW - timedelta(days=20)), last_attempt_at=_t(NOW), last_error=ERROR_DENIED
    )
    assert bill_view(dropped, NOW).actual.note == "今月はまだ取得していません"


def _with(record: BillRecord, **values: Any) -> BillRecord:
    return replace(record, **values)


# --- 照合表 P4 の 2 つの箱（見本の画面と、偽物の口を通した 5 分ごとの処理） ------------------


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    demo_screens.build(out, now=NOW)
    return out


def _boxes(page: str) -> list[tuple[str, str, str]]:
    """費用の欄の箱（見出し・大きな数・最初の小さな文と色の組）を並びのとおりに返す。"""
    section = re.search(r"<section class='costs'>.*?</section>", page)
    assert section is not None, "費用の欄が無い"
    return re.findall(
        r"<div class='box'><div class='k'>([^<]*)</div><div class='v'>(.*?)</div>.*?"
        r"<div class='(s[^']*)'>",
        section.group(0),
    )


def _plain(boxes: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    return [(k, re.sub(r" <span.*", "", v), cls) for k, v, cls in boxes]


def test_p4_demo_page_has_the_three_boxes_in_the_mockup_order(demo: Path) -> None:
    page = (demo / "progress.html").read_text(encoding="utf-8")
    assert _plain(_boxes(page)) == [
        ("実際の請求（12/13 まで）", "$11.82", "s"),
        ("月末の請求見込み", "$19.50", "s"),
        ("Voyager Research Engine の計算（いま）", "$8.10", "s"),
    ]
    assert "AWS の請求データ。1 日 1 回取得" in page and "AWS が出す月末の予測" in page


@pytest.mark.parametrize(
    ("name", "actual", "forecast"),
    [
        ("bill_missing", ("実際の請求", "—", "まだ取得していません（1 日 1 回）"),
         ("—", "まだ取得していません（1 日 1 回）")),
        ("bill_denied", ("実際の請求", "—", _NOTE_DENIED), ("—", _NOTE_DENIED)),
        ("bill_unreachable", ("実際の請求（12/13 まで）", "$11.82", None), ("$19.50", None)),
        ("bill_no_forecast", ("実際の請求（12/13 まで）", "$11.82",
                              "AWS の請求データ。1 日 1 回取得"),
         ("—", "AWS の予測はまだ出ません")),
        ("bill_new_month", ("実際の請求", "—", "今月はまだ取得していません"),
         ("—", "今月はまだ取得していません")),
        ("bill_stopped", ("実際の請求（12/10 まで）", "$11.82", None), ("$19.50", None)),
    ],
)  # fmt: skip
def test_p4_six_unavailable_displays_in_the_demo(
    demo: Path,
    name: str,
    actual: tuple[str, str, str | None],
    forecast: tuple[str, str | None],
) -> None:
    page = (demo / "variants" / f"{name}.html").read_text(encoding="utf-8")
    boxes = _plain(_boxes(page))
    engine = "Voyager Research Engine の計算（いま）"
    assert [box[0] for box in boxes] == [actual[0], "月末の請求見込み", engine]
    assert (boxes[0][1], boxes[1][1]) == (actual[1], forecast[0])
    for text in (actual[2], forecast[1]):
        if text is not None:
            assert f">{text}</div>" in page
    if name == "bill_denied":
        assert boxes[0][2] == "s warn" and boxes[1][2] == "s warn"
    if name == "bill_stopped":
        assert boxes[0][2] == "s stale"
        assert re.search(r">\d+/\d+ 時点（取得が止まっている）</div>", page)
    if name == "bill_unreachable":
        assert re.search(r">\d+/\d+ \d\d:\d\d 時点（次の 1 時間でやり直す）</div>", page)
    # 費用の欄のほかの欄（いま動いているカード）は出る。
    assert "いま動いているカード" in page


def test_p4_boxes_are_hidden_without_aws_settings(demo: Path) -> None:
    page = (demo / "variants" / "runner_missing.html").read_text(encoding="utf-8")
    assert "実際の請求" not in page and "月末の請求見込み" not in page


def test_render_without_bill_material_shows_only_the_compute_box(tmp_path: Path) -> None:
    """材料を手で作った（`bill` が `None`）ときは 3 つ目の箱だけ（実装 PR 3 の形のまま）。"""
    world = demo_screens._world(tmp_path / "w", NOW)
    snapshot, _ = collect(Paths(world), NOW, None)
    page = render(replace(snapshot, bill=None), results_href=None, issue_base=None)
    assert [box[0] for box in _boxes(page)] == ["Voyager Research Engine の計算（いま）"]


# --- 5 分ごとの処理からの呼び出し（偽物の口。D43 §7.3.1） ----------------------------------------


def _git() -> Git:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if "rev-parse" in command:
            return subprocess.CompletedProcess(list(command), 0, "a" * 40 + "\n", "")
        return subprocess.CompletedProcess(list(command), 1, "", "no origin")

    return Git(run)


def _rebuild(command: Sequence[str], cwd: Path) -> tuple[int, str]:
    return 0, ""


@dataclass
class Factory:
    """偽物の口を作る関数（渡されたプロファイルの名前を記録する）。"""

    source: FakeSource | None = None
    profiles: list[str | None] = field(default_factory=list)
    broken: bool = False

    def __call__(self, profile: str | None) -> FakeSource:
        self.profiles.append(profile)
        if self.broken:
            raise RuntimeError("口を作れない")
        if self.source is None:
            self.source = FakeSource()
        return self.source


def _aws_world(root: Path) -> Path:
    """見本の世界（架空の研究の保存先あり）から請求の記録を消したもの。"""
    world = demo_screens._world(root, NOW)
    Paths(world).bill.unlink()
    return world


def _tick(world: Path, factory: Factory, now: datetime = NOW) -> str:
    assert tick(world, now=now, git=_git(), rebuild=_rebuild, bill=factory) == 0
    return Paths(world).page.read_text(encoding="utf-8")


def test_tick_fetches_through_the_fake_source_and_shows_the_boxes(tmp_path: Path) -> None:
    world = _aws_world(tmp_path / "w")
    factory = Factory()
    page = _tick(world, factory)
    # 鍵は研究の実行基盤の利用者のプロファイル（見本の設定では null = 既定）。
    assert factory.profiles == [None]
    assert _plain(_boxes(page))[:2] == [
        ("実際の請求（12/13 まで）", "$11.82", "s"),
        ("月末の請求見込み", "$19.50", "s"),
    ]
    record = load_record(Paths(world).bill)
    assert record is not None and record.fetched_at == _t(NOW)
    # 同じ日の次の回は問い合わせない（1 日 1 回）。
    _tick(world, factory, NOW + timedelta(hours=5))
    assert factory.profiles == [None]
    # 次の日（UTC）の回で 1 回だけ問い合わせる。
    _tick(world, factory, NOW + timedelta(days=1))
    assert factory.profiles == [None, None]


def test_tick_failure_keeps_other_sections_and_retries_hourly(tmp_path: Path) -> None:
    world = _aws_world(tmp_path / "w")
    factory = Factory(source=FakeSource(actual_usd=BillFailure(ERROR_DENIED, "x")))
    page = _tick(world, factory)
    assert _plain(_boxes(page))[0] == ("実際の請求", "—", "s warn")
    assert "いま動いているカード" in page and "$8.10" in page
    _tick(world, factory, NOW + timedelta(minutes=55))
    assert len(factory.profiles) == 1
    factory.source = FakeSource()
    page = _tick(world, factory, NOW + timedelta(hours=1))
    assert len(factory.profiles) == 2
    assert _plain(_boxes(page))[0] == ("実際の請求（12/13 まで）", "$11.82", "s")
    log = (Paths(world).viewer / "progress.log").read_text(encoding="utf-8")
    assert "AWS の請求を取ってこられなかった（denied。1 時間後にやり直す）" in log
    assert "AWS の請求を取ってきた" in log


def test_tick_records_a_source_that_cannot_be_made_as_other(tmp_path: Path) -> None:
    world = _aws_world(tmp_path / "w")
    _tick(world, Factory(broken=True))
    record = load_record(Paths(world).bill)
    assert record is not None and record.last_error == ERROR_OTHER
    assert record.last_attempt_at == _t(NOW)


def test_tick_does_not_ask_without_aws_settings(tmp_path: Path) -> None:
    factory = Factory()
    _tick(tmp_path, factory)
    assert factory.profiles == []
    assert not Paths(tmp_path).bill.exists()


def test_tick_without_a_factory_never_asks(tmp_path: Path) -> None:
    """テストの既定（`bill` を渡さない）では問い合わせず、記録も書かない。"""
    world = _aws_world(tmp_path / "w")
    assert tick(world, now=NOW, git=_git(), rebuild=_rebuild) == 0
    assert not Paths(world).bill.exists()
    page = Paths(world).page.read_text(encoding="utf-8")
    assert _plain(_boxes(page))[0] == ("実際の請求", "—", "s")


def test_tick_uses_the_runner_profile(tmp_path: Path) -> None:
    world = _aws_world(tmp_path / "w")
    compute = Paths(world).compute
    compute.write_text(
        compute.read_text(encoding="utf-8").replace("profile: null", "profile: odyssey-runner"),
        encoding="utf-8",
    )
    factory = Factory()
    _tick(world, factory)
    assert factory.profiles == ["odyssey-runner"]


def test_tick_writes_the_page_even_if_the_bill_step_breaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """請求の 1 回分の思わぬ誤りは、進行状況の画面のほかの欄に効かない（D43 §7.3.1）。"""
    world = _aws_world(tmp_path / "w")

    def broken(path: Path) -> BillRecord | None:
        raise RuntimeError("思わぬ誤り")

    monkeypatch.setattr(aws_bill, "load_record", broken)
    page = _tick(world, Factory())
    assert "いま動いているカード" in page and "$8.10" in page
    log = (Paths(world).viewer / "progress.log").read_text(encoding="utf-8")
    assert "AWS の請求の 1 回分が失敗した: RuntimeError" in log
