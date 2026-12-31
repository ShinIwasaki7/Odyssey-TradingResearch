"""研究の画面の見直し D43 の実装 PR 3 のテスト（計算の見込みを進行状況の画面に出す）。

照合表（D43 §11.2）の P4 の 3 つ目の箱「実行基盤の計算（いま）」・P5 と P6 の計算費用の列を、
人工の外の仕事の記録（`tools.viewer.demo_screens` と、このテストが一時のフォルダに書く架空の記録）で
確かめる。金額・単価はすべて架空。本物の `runs/`・作業用の写し・AWS には触れない（D43 §10）。

期待の金額は、記録の時刻と架空の単価（1 時間ちょうど 1 ドル）から手で数えた値（Voyager Research
Engine の数えの関数を通さずに決めた値）と比べる。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tools.ops.research_runner.cloud import JobRecord, JobStore, job_id_for, month_spend
from tools.ops.research_runner.compute import PlaceStore, load_compute
from tools.ops.research_runner.state import CardState, GlobalState, StateStore, format_time
from tools.viewer import demo_screens
from tools.viewer.progress_data import (
    COSTS_UNREADABLE_RECORDS,
    COSTS_UNREADABLE_SETTINGS,
    Costs,
    Paths,
    collect,
)
from tools.viewer.progress_page import render

NOW = datetime(2026, 12, 14, 11, 34, tzinfo=UTC)

#: 架空の計算機の設定（1 時間 1 ドル。保存先の月の見込み 2 ドル。月の上限 50 ドル）。
_SETTINGS = """schema_version: 1
place: mac
aws:
  research_bucket: __BUCKET__
  profile: null
  launch_template: test-template
  max_machines: 3
  max_reviews: 1
  monthly_budget_usd: __BUDGET__
  prices_usd:
    instance_hour: 0.95
    disk_gb_month: 0.08
    public_ip_hour: 0.05
    storage_month: 2
  workcopy_root: __ROOT__
"""


def _settings(repo: Path, *, bucket: str | None = "test-research", budget: str = "50") -> None:
    configs = repo / "configs" / "runner"
    configs.mkdir(parents=True, exist_ok=True)
    root = f'"{repo / "workcopy"}"' if bucket is not None else "null"
    text = (
        _SETTINGS.replace("__BUCKET__", bucket or "null")
        .replace("__BUDGET__", budget)
        .replace("__ROOT__", root)
    )
    (configs / "compute.yaml").write_text(text, encoding="utf-8")


def _job(
    card_id: str,
    kind: str,
    version: int,
    launched: datetime | None,
    *,
    ended: datetime | None = None,
    deadline: datetime | None = None,
    attempt: int = 1,
) -> JobRecord:
    return JobRecord(
        job_id=job_id_for(card_id, kind, version, attempt),
        card_id=card_id,
        kind=kind,
        version=version,
        attempt=attempt,
        launched_at=None if launched is None else format_time(launched),
        ended_at=None if ended is None else format_time(ended),
        deadline_at=None if deadline is None else format_time(deadline),
    )


def _jobs(repo: Path, *records: JobRecord) -> None:
    store = JobStore(repo / "runs" / "runner" / "state" / "cloud")
    for record in records:
        store.save(record)


def _state(repo: Path, *cards: CardState) -> None:
    store = StateStore(repo / "runs" / "runner" / "state")
    store.save_global(GlobalState(cards=[card.card_id for card in cards]))
    for card in cards:
        store.save_card(card)


def _page(repo: Path) -> str:
    snapshot, _ = collect(Paths(repo), NOW, None)
    return render(snapshot, results_href=None, issue_base=None)


def _box(page: str) -> str:
    found = re.search(r"<section class='costs'>.*?</section>", page)
    assert found is not None, "費用の欄が無い"
    return found.group(0)


# --- 人工のデータの見本の画面（照合表 P4 の 3 つ目の箱・P5・P6） ---------------------------


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    demo_screens.build(out, now=NOW)
    return out


def test_p4_the_compute_box_matches_the_records(demo: Path) -> None:
    """見本の記録（`demo_screens._write_jobs`）から手で数えた額と一致する（仮置き 28）。

    今月（UTC 12 月）に起こした仕事: 動いている run 1 時間 12 分（1.20）・終わった run 2 時間
    30 分（2.50）・審査 36 分（0.60）→ 使った分 4.30。動いている run の残りの予約 1 時間 48 分
    （1.80）。保存先 2.00。合計 8.10。先月の run（1.00）は今月の数えに入らない。
    """
    box = _box((demo / "progress.html").read_text(encoding="utf-8"))
    assert "<h2>今月（12 月）の AWS の費用</h2>" in box
    assert "<div class='k'>Voyager Research Engine の計算（いま）</div>" in box
    assert "<div class='v'>$8.10 <span class='cap'>/ 上限 $50</span></div>" in box
    assert "aria-label='上限の 16%'><span style='width: 16%'></span>" in box
    assert "<div class='s'>稼働時間 × 単価。5 分ごとに更新</div>" in box
    assert "使った分 $4.30・実行中の仕事の残り $1.80・保存先 $2.00" in box
    # 実際の請求の 2 つの箱（実装 PR 4）は、この箱の前に並ぶ（テストは test_d43_bill.py）。
    engine = box.index("Voyager Research Engine の計算")
    assert box.index("実際の請求") < box.index("月末の請求見込み") < engine


def test_p4_box_is_the_same_count_as_the_monthly_budget_check(tmp_path: Path) -> None:
    """箱の数は、月の上限の判定（`plan_launch`）が使う `month_spend(...).total` と同じ数え。"""
    _settings(tmp_path)
    records = (
        _job("a-20261210-x-y", "run", 1, NOW - timedelta(hours=2),
             deadline=NOW + timedelta(hours=1)),
        _job("h-20261201-p-q", "review", 1, NOW - timedelta(days=3),
             ended=NOW - timedelta(days=2)),
    )  # fmt: skip
    _jobs(tmp_path, *records)
    settings = load_compute(tmp_path / "configs" / "runner" / "compute.yaml")
    assert settings.aws is not None
    total = month_spend(records, month="2026-12", now=NOW, prices=settings.aws.prices).total
    # 2 時間 ＋ 24 時間 ＋ 予約 1 時間 ＋ 保存先 2 = 29.00（手で数えた値とも一致する）。
    assert round(total, 2) == 29.0
    assert f"<div class='v'>${total:,.2f} <span class='cap'>" in _box(_page(tmp_path))


def test_p5_running_card_shows_its_cost(demo: Path) -> None:
    page = (demo / "progress.html").read_text(encoding="utf-8")
    assert (
        "<span class='chip aws'>AWS</span><span class='ver'>版 1</span><span>立案者 AI</span>"
        "<span class='cost'>計算費用 $1.20（見込み）</span>"
    ) in page
    # 並び: 見出し → 費用の欄 → いま動いているカード（見本の順）。
    assert page.index("<h1>") < page.index("section class='costs'") < page.index("いま動いている")


def test_p6_finished_table_has_the_cost_column(demo: Path) -> None:
    """最近終わったカードの計算費用（全部の版・全部の月の使った分の合計。仮置き 29）。"""
    page = (demo / "progress.html").read_text(encoding="utf-8")
    assert (
        "<th scope='col'>終わった時刻</th><th scope='col' class='num'>計算費用（見込み）</th>"
    ) in page
    # 版 2 の run 2.50 ＋ 審査 0.60 ＋ 先月の版 1 の run 1.00 = 4.10。
    assert re.search(r">trend_reclaim（EURJPY）</th><td>AI</td><td>AWS</td><td>[^<]*</td>"
                     r"<td class='num'>\$4\.10</td>", page)  # fmt: skip
    # 記録の無い Mac のカードは「$0（Mac）」。
    assert re.search(r">dow_fib_sample（AUDUSD）</th><td>岩﨑</td><td>Mac</td><td>[^<]*</td>"
                     r"<td class='num'>\$0（Mac）</td>", page)  # fmt: skip


def test_p4_unreadable_records_say_so_and_keep_other_sections(demo: Path) -> None:
    page = (demo / "variants" / "cost_unreadable.html").read_text(encoding="utf-8")
    box = _box(page)
    assert "<div class='v'>— <span class='cap'>/ 上限 $50</span></div>" in box
    assert "<div class='s warn'>数えられません（記録を読めない）</div>" in box
    assert "class='bar'" not in box
    # カードごとの計算費用は「—」。ほかの欄は出る。
    assert "<span class='cost'>計算費用 —</span>" in page
    assert "<td class='num'>—</td>" in page
    assert "いま動いているカード" in page and "最近終わったカード" in page


def test_without_aws_settings_the_box_is_hidden(demo: Path) -> None:
    """研究の保存先が設定に無い（設定のファイルが無い = Mac だけ）ときは欄を出さない（§7.2）。"""
    page = (demo / "variants" / "runner_missing.html").read_text(encoding="utf-8")
    assert "<section class='costs'>" not in page and "AWS の費用" not in page


# --- 数え方の細部（仮置き 28・29） -------------------------------------------------------------


def test_month_is_utc_and_previous_month_is_left_out(tmp_path: Path) -> None:
    """月は UTC（`month_of`）。Mac の時刻帯で翌月でも、UTC の月で数える。"""
    _settings(tmp_path)
    moment = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)  # 日本の時刻では 12 月 1 日 08:00
    _jobs(
        tmp_path,
        _job("a-20261101-x-y", "run", 1, moment - timedelta(hours=3), ended=moment),
        _job("a-20261101-x-y", "run", 2, datetime(2026, 10, 31, 12, tzinfo=UTC),
             ended=datetime(2026, 10, 31, 13, tzinfo=UTC)),
    )  # fmt: skip
    snapshot, _ = collect(Paths(tmp_path), moment, None)
    assert snapshot.costs is not None and snapshot.costs.month == "2026-11"
    box = _box(render(snapshot, results_href=None, issue_base=None))
    assert "<h2>今月（11 月）の AWS の費用</h2>" in box
    assert "使った分 $3.00・実行中の仕事の残り $0.00・保存先 $2.00" in box
    # カードの計算費用は月をまたいで足す（3.00 ＋ 先々月の 1.00）。
    by_card = dict(snapshot.costs.by_card or {})
    assert by_card.keys() == {"a-20261101-x-y"}
    assert by_card["a-20261101-x-y"] == pytest.approx(4.0)


def test_card_costs_leave_out_the_reservation(tmp_path: Path) -> None:
    """カードごとの計算費用は使った分だけ（予約は足さない。仮置き 29）。起こす前の仕事は 0。"""
    _settings(tmp_path)
    running = CardState(card_id="a-20261210-x-y", mouth="ai", phase="C4", symbol="USDJPY")
    _state(tmp_path, running)
    PlaceStore(tmp_path / "runs" / "runner" / "state" / "cloud").fix(
        running.card_id, "aws", format_time(NOW)
    )
    _jobs(
        tmp_path,
        _job(running.card_id, "run", 1, NOW - timedelta(minutes=30),
             deadline=NOW + timedelta(hours=5)),
        _job(running.card_id, "run", 1, None, attempt=2),  # 起こす前（launched_at が無い）
    )  # fmt: skip
    page = _page(tmp_path)
    assert "<span class='cost'>計算費用 $0.50（見込み）</span>" in page
    assert "実行中の仕事の残り $5.00" in _box(page)


def test_aws_card_without_records_shows_zero_dollars(tmp_path: Path) -> None:
    """記録の無いカード: 場所が Mac なら「$0（Mac）」、AWS なら「$0.00」（仮置き 29）。"""
    _settings(tmp_path)
    aws = CardState(card_id="a-20261210-aws-card", mouth="ai", phase="C2", symbol="USDJPY")
    mac = CardState(card_id="h-20261210-mac-card", mouth="human", phase="C4", symbol="EURJPY")
    _state(tmp_path, aws, mac)
    places = PlaceStore(tmp_path / "runs" / "runner" / "state" / "cloud")
    places.fix(aws.card_id, "aws", format_time(NOW))
    places.fix(mac.card_id, "mac", format_time(NOW))
    page = _page(tmp_path)
    assert "<span class='cost'>計算費用 $0.00（見込み）</span>" in page
    assert "<span class='cost'>計算費用 $0（Mac）</span>" in page
    box = _box(page)
    assert "<div class='v'>$2.00 <span class='cap'>/ 上限 $50</span></div>" in box
    assert "aria-label='上限の 4%'" in box


def test_stopped_and_queued_cards_have_no_cost(tmp_path: Path) -> None:
    """計算費用を出すのは動いているカードの行と最近終わったカードの表だけ（§7.2）。"""
    _settings(tmp_path)
    stopped = CardState(card_id="a-20261210-stop-card", mouth="ai", phase="C13", symbol="USDJPY")
    waiting = CardState(card_id="a-20261211-wait-card", mouth="ai", phase="C0", symbol="USDJPY")
    _state(tmp_path, stopped, waiting)
    _jobs(tmp_path, _job(stopped.card_id, "run", 1, NOW - timedelta(hours=1), ended=NOW))
    page = _page(tmp_path)
    assert "止まっているカード" in page and "計算費用" not in page


def test_over_budget_fills_the_bar_and_budget_keeps_cents(tmp_path: Path) -> None:
    _settings(tmp_path, budget="12.5")
    _jobs(tmp_path, _job("a-20261210-x-y", "run", 1, NOW - timedelta(hours=20), ended=NOW))
    box = _box(_page(tmp_path))
    assert "<div class='v'>$22.00 <span class='cap'>/ 上限 $12.50</span></div>" in box
    assert "aria-label='上限の 100%'><span style='width: 100%'></span>" in box


def test_research_bucket_null_hides_the_box_but_keeps_card_costs(tmp_path: Path) -> None:
    """AWS の設定はあるが研究の保存先が無い（AWS を使わない設定）: 欄は出さないが、カードの
    計算費用は記録から出す。"""
    _settings(tmp_path, bucket=None)
    card = CardState(card_id="a-20261210-x-y", mouth="ai", phase="C4", symbol="USDJPY")
    _state(tmp_path, card)
    _jobs(tmp_path, _job(card.card_id, "run", 1, NOW - timedelta(hours=1), ended=NOW))
    page = _page(tmp_path)
    assert "<section class='costs'>" not in page
    assert "<span class='cost'>計算費用 $1.00（見込み）</span>" in page


def test_records_without_aws_prices_cannot_be_counted(tmp_path: Path) -> None:
    """設定のファイルが無い（Mac だけ）のに外の仕事の記録がある: 単価が無いので数えられない。"""
    card = CardState(card_id="a-20261210-x-y", mouth="ai", phase="C4", symbol="USDJPY")
    _state(tmp_path, card)
    _jobs(tmp_path, _job(card.card_id, "run", 1, NOW - timedelta(hours=1), ended=NOW))
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.costs is not None
    assert (snapshot.costs.shown, snapshot.costs.problem) == (False, COSTS_UNREADABLE_SETTINGS)
    assert "<span class='cost'>計算費用 —</span>" in render(
        snapshot, results_href=None, issue_base=None
    )


def test_unreadable_settings_show_the_box_with_the_reason(tmp_path: Path) -> None:
    """設定を読めないときは AWS を使うかが分からないので、箱を出して理由を書く。"""
    configs = tmp_path / "configs" / "runner"
    configs.mkdir(parents=True)
    (configs / "compute.yaml").write_text("schema_version: 1\nplace: nowhere\n", encoding="utf-8")
    _state(tmp_path)
    box = _box(_page(tmp_path))
    assert "<div class='v'>—</div>" in box
    assert "数えられません（設定を読めない）" in box


def test_bad_time_in_a_record_counts_as_unreadable(tmp_path: Path) -> None:
    _settings(tmp_path)
    record = _job("a-20261210-x-y", "run", 1, NOW)
    record.launched_at = "not-a-time"
    _jobs(tmp_path, record)
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.costs is not None
    assert snapshot.costs.problem == COSTS_UNREADABLE_RECORDS
    assert snapshot.costs.spend is None and snapshot.costs.by_card is None


def test_costs_are_shown_even_when_the_runner_state_is_missing(tmp_path: Path) -> None:
    """研究の実行基盤の状態が無い・読めないときも、外の仕事の記録から箱を出す。"""
    _settings(tmp_path)
    _jobs(tmp_path, _job("a-20261210-x-y", "run", 1, NOW - timedelta(hours=1), ended=NOW))
    assert "<div class='v'>$3.00 " in _box(_page(tmp_path))
    state = tmp_path / "runs" / "runner" / "state" / "global.json"
    state.write_text("{", encoding="utf-8")
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.runner_unreadable
    assert "<div class='v'>$3.00 " in _box(render(snapshot, results_href=None, issue_base=None))


def test_card_costs_cannot_be_changed_after_collect(tmp_path: Path) -> None:
    """`Costs` は frozen。カードごとの対応表も読むだけ（渡した辞書を後で変えても効かない）。"""
    _settings(tmp_path)
    _jobs(tmp_path, _job("a-20261210-x-y", "run", 1, NOW - timedelta(hours=1), ended=NOW))
    snapshot, _ = collect(Paths(tmp_path), NOW, None)
    assert snapshot.costs is not None and snapshot.costs.by_card is not None
    with pytest.raises(TypeError):
        snapshot.costs.by_card["a-20261210-x-y"] = 0.0  # type: ignore[index]
    source = {"a-20261210-x-y": 1.0}
    costs = Costs(True, "2026-12", None, None, None, source)
    source.clear()
    assert dict(costs.by_card or {}) == {"a-20261210-x-y": 1.0}
