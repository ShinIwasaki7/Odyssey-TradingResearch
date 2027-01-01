"""人工のデータの見本の画面を作るコマンド（D43 §11.3、実装 PR 1。PR 2〜4 で足す）。

人間が見本（ゴール。`docs/design/D43_mockup/`）と実物を見比べる（D43 §11.2 の照合表）ために、
**すべて架空の材料**（カード 3 枚・Voyager Research Engine の状態・場所の記録・出来事の記録・
外の仕事の記録・計算機の設定・請求の記録）を一時のフォルダに作り、そこから本物のツールの関数で
画面を書く。本物の `runs/`・作業用の写し・`research/` は開かない（D43 §10）。カードの名前・通貨・
時刻・金額はすべて架空（成績・判定の値は無い）。

使い方::

    uv run python -m tools.viewer.demo_screens --out <リポジトリの外のフォルダ>

書くもの（`--out` の下。上の帯の行き先は同じフォルダの中で届く）:

- `progress.html`: 進行状況の画面（照合表の P1・P2・P4〜P7。P4 は 3 つの箱「実際の請求（M/D
  まで）」「月末の請求見込み」「Voyager Research Engine の計算（いま）」。請求は架空の記録から
  読み、AWS は呼ばない）。
- `index.html`: 戦略と結果の一覧のページ（照合表の R1〜R12・R14。架空の 45 戦略: 終わった戦略
  37 件（表示名の重なる 2 件・両組で割れた 1 件・結果なし 1 件・去年に終わった 1 件を含む）・
  カードより前の実験 3 件・見本のカード 4 枚（進行中 1・待ち 1・終わった 2）・Voyager Research
  Engine の状態にだけあるカード 1 枚。動作確認の実験 2 件は一覧に出ない）。
- `strategies/<実験の名前>.html`: 戦略のページ（照合表の S1〜S11）。「診断」のタブ（D48 §9.2 の
  照合表 G1〜G10）の見本は `c_a20261205_trend_reclaim_eurjpy` の版 2（両方の組に要点）と版 1
  （候補の組の件数が少ない）と、終わった戦略の 2〜5・7 件目の最新の版（一部だけ出せない・候補の組
  だけ読めない・候補の組だけ出せなかった・両方の組が読めない・区分の平均がすべて同じ）と、
  9〜11 件目の最新の版（費用の前提の注記: 時刻で変わる幅・混ざる・確かめられない。D48 第9.6節）と、
  13 件目の版（候補の組を実行していない。D68 第3.3節）（`DIAGNOSTICS_DEMO`）。ほかの版は「取引の
  診断を作るようになる前に実行した版」の文を出す。値はすべて架空（`tools.viewer.demo_diagnostics`）。
- `cards/<カード>.html`: 詳しい説明のページ（照合表の D1・D2）。
- `variants/*.html`: 進行状況の画面の見出しの 4 つの場合（P3）と、始めたカードの枚数の上限を
  置いたとき（P8）と、外の仕事の記録が読めないとき（P4 の 3 つ目の箱の「数えられません」）と、
  実際の請求が取れないときの 6 つの表示（P4。`bill_*.html`。D43 §7.1 の表の行の順）と、
  止まりの理由の言葉（`runner_reasons.html`。全体の理由 2 つ・AWS の起動の理由・止まっている
  カードの理由。D43 §9 の決定 16・17）。
- `variants/figure_gave_up/<カード>.html`: 図の書き手が図を作るのを諦めたときの詳しい説明の
  ページ（規則の図の場所の文。D43 §9 の決定 16・17）。
- `variants/card_check_failed/<カード>.html`・`variants/card_check_unavailable/<カード>.html`:
  機械の検査を当てた（`--check`）詳しい説明のページ。7 章の「機械の検査の結果」が、検査に落ちた
  ときと、検査を呼べなかったときの文（D43 §9.2 の決定 18・19）。
- `variants/results_fallback/`: Voyager Research Engine の状態が読めないときの一覧（R13）。
  `variants/results_stale/`: 作業用の写しを 2 時間前に取ってきた一覧（R15。開くと右端が橙）。

`--out` のフォルダにある同じ名前のファイルは上書きする。ほかのファイルには触れない。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import yaml

from tools.cards import readback
from tools.cards.figure_script import card_sha256
from tools.ops.hypothesis_cards.card import MOUTHS, SYMBOLS, experiment_id_of
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.research_runner.cloud import JobRecord, JobStore, job_id_for
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.figure_store import (
    GAVE_UP,
    MAX_ATTEMPTS,
    RESULT_CHECK_FAILED,
    FigureRecord,
    FigureStore,
)
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.viewer import demo_diagnostics, progress_page, research_viewer, style
from tools.viewer.aws_bill import (
    ERROR_DENIED,
    ERROR_UNREACHABLE,
    FORECAST_UNAVAILABLE,
    BillRecord,
    save_record,
)
from tools.viewer.diagnostics_data import DiagnosticsCache
from tools.viewer.progress_data import Paths, collect

__all__ = ["DEMO_CARDS", "build", "main"]

#: 架空のカード（識別子・口・通貨・保存先）。名前は見本の形を示すための作り物。
DEMO_CARDS: Final = (
    ("a-20261210-ema-pullback", "ai", "USDJPY", "taken"),
    ("h-20261212-range-breakout", "human", "GBPJPY", "queue"),
    ("a-20261205-trend-reclaim", "ai", "EURJPY", "done"),
)
#: 出来事の記録だけにある架空の終わったカード（通貨は `done/` のカードから読む）。
_ONLY_FINISHED: Final = (("h-20261201-dow-fib-sample", "human", "AUDUSD", "done"),)
#: 上限を置いた場合（P8）だけに足す、上限で待っている架空の AI のカード。
_CAPPED_AI_CARD: Final = "a-20261213-session-break"
#: 止まりの理由の言葉を見る場合（`variants/runner_reasons.html`）だけに足す、止まっている架空の
#: カード（D43 §9 の決定 16・17）。
_STOPPED_CARD: Final = ("a-20261211-swing-retest", "ai", "GBPUSD")
#: その場合の全体の止まりの理由と、カードの止まりの理由（どれも架空の状態。言葉を見るため）。
_DEMO_GLOBAL_REASONS: Final = (
    "SAME_FAILURE_TWICE",
    "USAGE_LIMIT",
    "CLOUD_BUDGET",
    "STAGE_FAILED_TWICE",
)
_DEMO_CARD_REASONS: Final = ("HUMAN_CARD_STOP",)

#: 架空の計算機の設定（D43 §7.2 の箱を出すため、架空の研究の保存先を書く）。単価は 1 時間
#: ちょうど 1 ドルになる架空の値（計算機 0.95 ＋ 公開の IP 0.05。ディスクは 0 GiB）で、保存先の
#: 月の見込みは 2 ドル。写しのルートディレクトリは一時のフォルダの中の、作らない場所（見本は
#: 写しを読まない）。
_COMPUTE: Final = """schema_version: 1
place: mac
aws:
  research_bucket: odyssey-demo-bucket
  profile: null
  launch_template: demo-template
  max_machines: 3
  max_reviews: 1
  monthly_budget_usd: 50
  prices_usd:
    instance_hour: 0.95
    disk_gb_month: 0.08
    public_ip_hour: 0.05
    storage_month: 2
  workcopy_root: __WORKCOPY__
"""


def _components(symbol: str) -> list[dict[str, Any]]:
    h1 = f"{symbol}/1h/bid"
    bar = [{"name": "h1", "when": "bar_close", "series": h1}]
    opportunity = [{"name": "opp", "when": "input_event", "input_name": "opportunity"}]
    return [
        {
            "instance_id": "fast_ema",
            "component": "ema",
            "component_version": 1,
            "inputs": {"prices": [f"market:{h1}:CLOSE"]},
            "parameters": {
                "period": {"type": "INT", "value": 20},
                "window_bars": {"type": "INT", "value": 60},
            },
            "triggers": list(bar),
        },
        {
            "instance_id": "slow_ema",
            "component": "ema",
            "component_version": 1,
            "inputs": {"prices": [f"market:{h1}:CLOSE"]},
            "parameters": {
                "period": {"type": "INT", "value": 50},
                "window_bars": {"type": "INT", "value": 300},
            },
            "triggers": list(bar),
        },
        {
            "instance_id": "stop_level",
            "component": "extreme_price",
            "component_version": 1,
            "inputs": {"prices": [f"market:{h1}:LOW"]},
            "parameters": {
                "lookback": {"type": "INT", "value": 20},
                "mode": {"type": "STR", "value": "MIN"},
            },
            "triggers": list(bar),
        },
        {
            "instance_id": "entry_trigger",
            "component": "breakout_trigger",
            "component_version": 1,
            "inputs": {"price": ["output:fast_ema.value"], "level": ["output:slow_ema.value"]},
            "parameters": {"direction": {"type": "STR", "value": "LONG"}},
            "triggers": list(bar),
        },
        {
            "instance_id": "entry_order",
            "component": "market_order_intent",
            "component_version": 1,
            "inputs": {"opportunity": ["output:entry_trigger.opportunity"]},
            "triggers": list(opportunity),
        },
        {
            "instance_id": "initial_stop",
            "component": "level_stop_loss",
            "component_version": 1,
            "inputs": {
                "opportunity": ["output:entry_trigger.opportunity"],
                "level": ["output:stop_level.level"],
            },
            "triggers": list(opportunity),
        },
        {
            "instance_id": "take_profit",
            "component": "fixed_rr_take_profit",
            "component_version": 1,
            "inputs": {"position": ["runtime:POSITION"]},
            "parameters": {"reward_risk": {"type": "FLOAT", "value": 1.5}},
            "triggers": [{"name": "filled", "when": "runtime_event", "event": "POSITION_OPENED"}],
        },
    ]


def _card(card_id: str, mouth: str, symbol: str) -> bytes:
    """架空のカードのバイト列（書式の版 1。部品は既存のカタログのものだけ）。"""
    _, date, title = card_id.split("-", 2)
    data: dict[str, Any] = {
        "schema_version": 1,
        "id": card_id,
        "mouth": mouth,
        "created_at": f"{date[:4]}-{date[4:6]}-{date[6:]}T03:00:00Z",
        "title": title,
        "symbol": symbol,
        "rule": (
            f"{symbol} の時間足の短い EMA が長い EMA を上抜けたら成行で買い、"
            "直近の安値に損切り、損切りの幅の R 倍に利確を置く規則（見本用の架空の規則）"
        ),
        "strategy": {
            "entry_policy": {"kind": "IMMEDIATE"},
            "opportunity_validity": {"bindings": []},
            "components": _components(symbol),
            "roles": {
                "trigger": "entry_trigger.opportunity",
                "order": "entry_order.intent",
                "protection": "initial_stop.protection",
                "exit": "take_profit.action",
            },
            "opportunity_concurrency": {
                "max_active": 1,
                "on_new_trigger": "KEEP_EXISTING",
                "on_order_accepted": "KEEP_OTHERS",
            },
        },
        "grid": {
            "axes": [
                {"instance": "slow_ema", "parameter": "period", "values": [50, 100]},
                {"instance": "take_profit", "parameter": "reward_risk", "values": [1.5, 3.0]},
            ]
        },
        "prediction": "見本用の架空の予想",
        "inspiration": "見本用の架空の発想",
        "evidence_estimate": {"frequency_band": "MEDIUM", "reaches_floor": "LIKELY"},
    }
    if mouth == "ai":
        data["read_scope"] = ["ledger/trial_ledger.jsonl"]
    return dump_document(data)


def _write_cards(repo: Path) -> None:
    for card_id, mouth, symbol, place in (*DEMO_CARDS, *_ONLY_FINISHED):
        path = repo / "research" / "hypotheses" / place / f"{card_id}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_card(card_id, mouth, symbol))


def _job(
    card_id: str,
    kind: str,
    version: int,
    launched: datetime,
    *,
    ended: datetime | None = None,
    deadline: datetime | None = None,
) -> JobRecord:
    return JobRecord(
        job_id=job_id_for(card_id, kind, version, 1),
        card_id=card_id,
        kind=kind,
        version=version,
        attempt=1,
        state="J2" if ended is None else "J5",
        launched_at=format_time(launched),
        ended_at=None if ended is None else format_time(ended),
        deadline_at=None if deadline is None else format_time(deadline),
    )


def _write_jobs(jobs: JobStore, now: datetime) -> None:
    """架空の外の仕事の記録（D43 §7.2 の材料。単価は 1 時間 1 ドル）。

    - 動いている AWS のカード: 1 時間 12 分実行している run（使った分 1.20、残りの予約 1.80）。
    - 終わった AWS のカード: 版 2 の run 2 時間 30 分（2.50）と審査 36 分（0.60）、先月（UTC）の
      版 1 の run 1 時間（1.00。今月の数えには入らず、カードの計算費用には入る）。
    - Mac のカード（`h-20261201-dow-fib-sample`）: 記録なし（「$0（Mac）」）。
    """
    running = "a-20261210-ema-pullback"
    done = "a-20261205-trend-reclaim"
    start = now - timedelta(hours=1, minutes=12)
    first = now.astimezone(UTC).replace(day=1, hour=10, minute=0, second=0, microsecond=0)
    last_month = first - timedelta(days=1)
    for record in (
        _job(running, "run", 1, start, deadline=start + timedelta(hours=3)),
        _job(done, "run", 1, last_month, ended=last_month + timedelta(hours=1)),
        _job(done, "run", 2, now - timedelta(hours=4), ended=now - timedelta(hours=1, minutes=30)),
        _job(
            done,
            "review",
            2,
            now - timedelta(hours=1, minutes=30),
            ended=now - timedelta(minutes=54),
        ),
    ):
        jobs.save(record)


def _write_state(
    repo: Path,
    now: datetime,
    *,
    reasons: Sequence[OpenReason] = (),
    step_ago: timedelta = timedelta(minutes=1),
    stopped_reasons: Sequence[str] = (),
) -> None:
    """架空の Voyager Research Engine の状態（動いているカード 1 枚・終わったカード 1 枚）と
    場所の記録。

    `stopped_reasons` があれば、その理由で止まっている架空のカード（`_STOPPED_CARD`）を 1 枚足す
    （止まりの理由の言葉を見る場合。D43 §9 の決定 16・17）。
    """
    store = StateStore(repo / "runs" / "runner" / "state")
    running = CardState(
        card_id="a-20261210-ema-pullback",
        mouth="ai",
        phase="C4",
        symbol="USDJPY",
        version=1,
        run={
            "launched_at": format_time(now - timedelta(hours=1, minutes=12)),
            "estimate_seconds": 3 * 3600,
            "slots": 0,
        },
    )
    finished = CardState(
        card_id="a-20261205-trend-reclaim", mouth="ai", phase="C14", symbol="EURJPY", version=2
    )
    cards = [running, finished]
    if stopped_reasons:
        card_id, mouth, symbol = _STOPPED_CARD
        cards.append(
            CardState(
                card_id=card_id,
                mouth=mouth,
                phase="C13",
                symbol=symbol,
                version=1,
                reasons=[OpenReason(reason=item) for item in stopped_reasons],
            )
        )
    store.save_global(GlobalState(cards=[card.card_id for card in cards], reasons=list(reasons)))
    for card in cards:
        store.save_card(card)
    places = PlaceStore(store.root / "cloud")
    places.fix("a-20261210-ema-pullback", "aws", format_time(now))
    places.fix("a-20261205-trend-reclaim", "aws", format_time(now))
    places.fix("h-20261201-dow-fib-sample", "mac", format_time(now))
    _write_jobs(JobStore(store.root / "cloud"), now)
    stamp = (now - step_ago).timestamp()
    os.utime(store.global_path, (stamp, stamp))
    events = repo / "runs" / "runner" / "log" / "events.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {"at": format_time(now - timedelta(hours=1)), "kind": "card_finished",
         "card": "a-20261205-trend-reclaim"},
        {"at": format_time(now - timedelta(days=2)), "kind": "card_finished",
         "card": "h-20261201-dow-fib-sample"},
    ]  # fmt: skip
    events.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _bill(now: datetime, *, fetched: datetime | None = None) -> BillRecord:
    """架空の請求の記録（D43 §7.3.1 の項目。金額は架空で、見本と同じ $11.82 ＋ 予測 $7.68 =
    月末の見込み $19.50）。値の月は `now` の月（UTC）、実際の分は取ってきた日（UTC）の前の日
    まで。"""
    moment = fetched or now - timedelta(hours=1)
    return BillRecord(
        month=format_time(now)[:7],
        actual_usd=11.82,
        actual_through=(moment.astimezone(UTC).date() - timedelta(days=1)).isoformat(),
        forecast_usd=7.68,
        fetched_at=format_time(moment),
        last_attempt_at=format_time(moment),
    )


def _bill_cases(now: datetime) -> dict[str, BillRecord | None]:
    """実際の請求が取れないときの 6 つの表示（D43 §7.1 の表の行の順。架空の記録）。"""
    normal = _bill(now)
    attempt = format_time(now - timedelta(minutes=20))
    last_month = now.astimezone(UTC).replace(day=1) - timedelta(days=1)
    return {
        # 1. まだ取得していない（記録が無い）。
        "bill_missing": None,
        # 2. 最後の取得が失敗（権限が無い）。成功が一度も無い（人間の作業の前の形）。
        "bill_denied": BillRecord(last_attempt_at=attempt, last_error=ERROR_DENIED),
        # 3. 最後の取得が失敗（届かない）。今月の前回の値を出す。
        "bill_unreachable": BillRecord(
            month=normal.month,
            actual_usd=normal.actual_usd,
            actual_through=normal.actual_through,
            forecast_usd=normal.forecast_usd,
            fetched_at=normal.fetched_at,
            last_attempt_at=attempt,
            last_error=ERROR_UNREACHABLE,
        ),
        # 4. 予測だけ出ない（AWS の履歴が足りない）。
        "bill_no_forecast": BillRecord(
            month=normal.month,
            actual_usd=normal.actual_usd,
            actual_through=normal.actual_through,
            forecast_usd=None,
            forecast_problem=FORECAST_UNAVAILABLE,
            fetched_at=normal.fetched_at,
            last_attempt_at=normal.last_attempt_at,
        ),
        # 5. 月が替わり今月の取得がまだ（先月の値は出さない）。
        "bill_new_month": _bill(last_month, fetched=last_month),
        # 6. 最後に成功した取得が 2 日より前（取得が止まっている）。
        "bill_stopped": _bill(now, fetched=now - timedelta(days=3)),
    }


# --- 戦略と結果の架空の材料（D43 §11.3、実装 PR 2） --------------------------------------------

#: Voyager Research Engine の状態にだけある架空のカード（カードのファイルがまだメインの worktree に
#: 無い。照合表 S11）。
_NOT_HERE_CARD: Final = ("a-20261214-gap-fade", "ai", "EURUSD")
#: 架空の戦略の題（カードの `title` の形）。2 語を組み合わせて 36 個を作る。
_TITLE_HEADS: Final = ("trend", "range", "swing", "pivot", "channel", "momentum")
_TITLE_TAILS: Final = ("pullback", "reclaim", "fade", "trail", "retest", "break")
#: 架空の判定の並び（版ごとに順に当てる。本物の判定ではない）。
_DEMO_VERDICTS: Final = (
    "BELOW_STANDARD",
    "INSUFFICIENT_EVIDENCE",
    "MEETS_STANDARD",
    "INCOMPLETE",
    "BELOW_STANDARD",
    "MEETS_STANDARD",
)
#: カードより前の実験（`tools.viewer.names.LEGACY_EXPERIMENTS` の 3 件。照合表 S10）。
_LEGACY_DEMO: Final = (
    ("h2_daily_uptrend_h1_ema_cross", "USDJPY"),
    ("h6_h1_breakout_m15_ema_confirm_eurusd", "EURUSD"),
    ("h7_h1_dual_ema_cross_eurusd", "EURUSD"),
)
#: 動作確認の実験（格子の探索でない。一覧にも戦略のページにも出ない。照合表 R8）。
_CHECK_DEMO: Final = (("strategy_a_t01", '"NONE"'), ("strategy_b_t01", None))

_DEMO_STRATEGY: Final = """# 見本用の架空の戦略宣言（D43 §11.3）。値はすべて架空。
schema_version: 1
strategy_id: "{name}"
version: 1
components:
  - instance_id: "slow_ema"
    component: "ema"
    component_version: 1
    inputs:
      prices: ["market:{symbol}/1h/bid:CLOSE"]
    parameters:
      period: {{type: "INT", value: 50}}
      window_bars: {{type: "INT", value: 300}}
    triggers:
      - {{name: "h1", when: "bar_close", series: "{symbol}/1h/bid"}}
  - instance_id: "take_profit"
    component: "fixed_rr_take_profit"
    component_version: 1
    inputs:
      position: ["runtime:POSITION"]
    parameters:
      reward_risk: {{type: "FLOAT", value: 1.5}}
    triggers:
      - {{name: "filled", when: "runtime_event", event: "POSITION_OPENED"}}
roles:
  trigger: "slow_ema.value"
  exit: "take_profit.action"
"""


def _experiment_text(name: str, version: int, symbol: str, plan: str | None = "GRID") -> str:
    """架空の実験設定の本文（`plan` が `GRID` なら格子の探索、文字列ならその値、`None` は
    項目なし）。"""
    if plan == "GRID":
        search = (
            "search_plan:\n  kind: GRID\n  max_trials: 4\n  axes:\n"
            f"    - {{instance: slow_ema, parameter: period, values: [50, {50 + 50 * version}]}}\n"
            "    - {instance: take_profit, parameter: reward_risk, values: [1.5, 3.0]}\n"
        )
    else:
        search = "" if plan is None else f"search_plan: {plan}\n"
    lineage = (
        "lineage:\n"
        '  derived_from: {experiment_id: "0123456789abcdef", execution: 1}\n'
        "  change_kinds: [PARAMETERS]\n"
        '  note: "見本用の架空の理由"\n'
        if version > 1
        else ""
    )
    return (
        f"# 見本用の架空の実験設定（D43 §11.3）。値はすべて架空。\n"
        f"schema_version: {1 if plan is None else 2}\n"
        f"id: {name}\nversion: {version}\n{lineage}"
        f'hypothesis: "見本用の架空の仮説（{name} 版 {version}）"\n'
        "research_policy: {id: research_policy, version: 6}\n"
        f'strategy: "configs/strategies/{name}_v1.yaml"\n'
        f'execution_series: "{symbol}/1h/bid"\n'
        'account: {currency: JPY, initial_balance: "1000000"}\n'
        f"{search}split: STANDARD\nfinal_holdout: NONE\n"
    )


def _write_version(
    repo: Path,
    name: str,
    version: int,
    symbol: str,
    *,
    verdict: str | None,
    finished: datetime | None,
    split: bool = False,
    plan: str | None = "GRID",
) -> None:
    """架空の版のディレクトリ（記録票・結末記録・報告・時刻）。`verdict` が `None` で `finished` が
    あれば判定の出ないまま止まった版、どちらも `None` なら実行中の版。"""
    directory = repo / "runs" / "experiments" / name / f"v{version}"
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {
        "experiment_id": f"{version:x}" * 64,
        "experiment_name": name,
        "experiment_version": version,
        "git_commit": "0" * 40,
        "resolved_files": [
            {"role": "experiment", "text": _experiment_text(name, version, symbol, plan)},
            {"role": "strategy", "text": _DEMO_STRATEGY.format(name=name, symbol=symbol)},
        ],
    }
    (directory / "experiment_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if finished is None:
        return
    stamp = format_time(finished)
    (directory / "started_at_utc.txt").write_text(stamp + "\n", encoding="utf-8")
    (directory / "finished_at_utc.txt").write_text(stamp + "\n", encoding="utf-8")
    if verdict is None:
        (directory / "exit_code.txt").write_text("1\n", encoding="utf-8")
        return
    (directory / "exit_code.txt").write_text("0\n", encoding="utf-8")
    outcome = {"status": "COMPLETED", "search": {"combined": {"verdict": verdict, "split": split}}}
    (directory / "experiment_outcome.json").write_text(json.dumps(outcome), encoding="utf-8")
    label = research_viewer.VERDICT_NAMES.get(verdict, verdict)
    report = (
        f"# 実験レポート: {name} 版 {version}\n\n## 1. 判定\n\n"
        f"- 組の判定: {label}（見本用の架空の判定）\n\n## 2. 判定の理由\n\n"
        "- 見本用の架空の理由の文\n\n## 3. fold ごとの成績\n\n見本では表を出さない。\n"
    )
    (directory / "report.md").write_text(report, encoding="utf-8")


def _demo_script(card_id: str, raw: bytes) -> bytes:
    """架空のカード（`_card` の部品の組み合わせ）に合う規則の図の台本（値動きは架空）。"""
    script = {
        "schema_version": 1,
        "card": card_id,
        "card_sha256": card_sha256(raw),
        "figures": {
            "market_state": {"absent": "この戦略には市場の状態の条件が無い"},
            "entry": {
                "title": "短い EMA が長い EMA を上に抜けたら買う",
                "timeframe": "1h",
                "path": [[0, 62], [10, 48], [18, 30], [26, 38], [34, 58], [44, 72]],
                "marks": [
                    {"kind": "average", "period": 20, "method": "EMA", "label": "短い EMA"},
                    {"kind": "average", "period": 50, "method": "SMA"},
                    {"kind": "trough", "at": 18, "label": "谷1"},
                    {"kind": "entry", "at": 34, "value": 58},
                    {"kind": "number", "n": 1, "at": 26, "value": 38, "place": "below"},
                    {"kind": "number", "n": 2, "at": 34, "value": 58},
                ],
                "steps": [
                    {
                        "text": "1 時間足の短い EMA（期間 20）と長い EMA（期間 50 か 100）",
                        "components": ["fast_ema", "slow_ema"],
                    },
                    {
                        "text": "短い EMA が長い EMA を上に抜けたら成行で買う",
                        "components": ["entry_trigger", "entry_order"],
                    },
                ],
            },
            "exit": {
                "title": "直近の安値に損切り、R 倍に利確",
                "timeframe": "1h",
                "path": [[0, 40], [6, 28], [12, 44], [26, 66], [30, 62]],
                "marks": [
                    {"kind": "trough", "at": 6, "label": "安値"},
                    {"kind": "level", "value": 28, "start": 6, "end": 30, "style": "stop"},
                    {"kind": "level", "value": 68, "start": 12, "end": 30, "style": "target"},
                    {"kind": "exit", "at": 26, "value": 66},
                    {"kind": "number", "n": 1, "at": 6, "value": 28, "place": "center"},
                    {"kind": "number", "n": 2, "at": 21, "value": 68, "place": "above"},
                ],
                "steps": [
                    {
                        "text": "直近 20 本の安値を損切りにする",
                        "components": ["stop_level", "initial_stop"],
                    },
                    {
                        "text": "損切りの幅の 1.5 倍か 3.0 倍に利確を置く",
                        "components": ["take_profit"],
                    },
                ],
            },
        },
    }
    return yaml.safe_dump(script, allow_unicode=True, sort_keys=False).encode("utf-8")


def _demo_titles() -> list[tuple[str, str, str]]:
    """架空の終わった戦略 37 件（カードの識別子・口・通貨）。最後の 1 件は 1 件目と表示名が重なる
    （同じ題・同じ通貨で日付だけが違う。照合表 R11）。"""
    symbols = sorted(SYMBOLS)
    found: list[tuple[str, str, str]] = []
    for index in range(36):
        head, tail = _TITLE_HEADS[index // 6], _TITLE_TAILS[index % 6]
        day = date(2026, 10, 1) + timedelta(days=index * 2)
        mouth = ("human", "ai")[index % 2]
        card_id = f"{MOUTHS[mouth]}-{day:%Y%m%d}-{head}-{tail}"
        found.append((card_id, mouth, symbols[index % len(symbols)]))
    first_id, first_mouth, first_symbol = found[0]
    found.append(
        (f"{MOUTHS[first_mouth]}-20261130-{first_id.split('-', 2)[2]}", "human", first_symbol)
    )
    return found


#: 「診断」のタブの見本の状態を当てる、終わった戦略の並びの番号（`_demo_titles` の何件目か。0 から
#: 数える）と、その最新の版の状態（`demo_diagnostics.DEMO_STATES` の鍵）。
DIAGNOSTICS_DEMO: Final[dict[int, str]] = {
    1: "partial",
    2: "mixed",
    3: "unavailable",
    4: "unreadable",
    6: "tied",
    8: "spread_table",
    9: "spread_mixed",
    10: "spread_unknown",
    12: "standard_only",
}
#: 「診断」のタブの主な見本の戦略（版 2 = 両方の組に要点、版 1 = 候補の組の件数が少ない）。
DIAGNOSTICS_MAIN: Final = "c_a20261205_trend_reclaim_eurjpy"


def _versions_dir(repo: Path, name: str, version: int) -> Path:
    return repo / "runs" / "experiments" / name / f"v{version}"


def _results_world(repo: Path, now: datetime) -> None:
    """架空の戦略と結果（一覧の 45 件）を `repo` に足す: 終わった戦略 37 件・カードより前の実験
    3 件・見本のカード 4 枚の版・状態にだけあるカード 1 枚・動作確認の実験 2 件（一覧に出ない）。"""
    figures = repo / "runs" / "runner" / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    for index, (card_id, mouth, symbol) in enumerate(_demo_titles()):
        path = repo / "research" / "hypotheses" / "done" / f"{card_id}.yaml"
        raw = _card(card_id, mouth, symbol)
        path.write_bytes(raw)
        (figures / f"{card_id}.figure.yaml").write_bytes(_demo_script(card_id, raw))
        name = experiment_id_of(card_id, symbol)
        for version in range(1, 2 + index % 3):
            finished = now - timedelta(days=40 - index, hours=version)
            if index == 0:
                finished = datetime(2025, 12, 20, 3, tzinfo=UTC) + timedelta(hours=version)
            stopped = index == 7  # 判定の出ないまま止まった（結果なし）
            _write_version(
                repo,
                name,
                version,
                symbol,
                verdict=None if stopped else _DEMO_VERDICTS[(index + version) % 6],
                finished=finished,
                split=index == 5,  # 両組で判定が割れた（照合表 R12）
            )
    titles = _demo_titles()
    for index, shown in DIAGNOSTICS_DEMO.items():
        card_id, _, symbol = titles[index]
        name = experiment_id_of(card_id, symbol)
        demo_diagnostics.add_diagnostics(_versions_dir(repo, name, 1 + index % 3), shown)
    for name, symbol in _LEGACY_DEMO:
        for version in (1, 2):
            verdict = _DEMO_VERDICTS[(len(name) + version) % 6]
            moment = now - timedelta(days=50 + len(name) - version)
            _write_version(repo, name, version, symbol, verdict=verdict, finished=moment)
    for name, plan in _CHECK_DEMO:
        _write_version(repo, name, 1, "USDJPY", verdict=None, finished=now, plan=plan)
    # 見本のカード 4 枚の版（動いているカードは実行中の版 1、終わったカードは判定のある版）。
    _write_version(
        repo, "c_a20261210_ema_pullback_usdjpy", 1, "USDJPY", verdict=None, finished=None
    )
    for version in (1, 2):
        moment = now - timedelta(hours=3 - version)
        verdict = ("BELOW_STANDARD", "INSUFFICIENT_EVIDENCE")[version - 1]
        _write_version(
            repo,
            "c_a20261205_trend_reclaim_eurjpy",
            version,
            "EURJPY",
            verdict=verdict,
            finished=moment,
        )
    for version, shown in ((1, "few"), (2, "normal")):
        demo_diagnostics.add_diagnostics(_versions_dir(repo, DIAGNOSTICS_MAIN, version), shown)
    moment = now - timedelta(days=2)
    _write_version(
        repo,
        "c_h20261201_dow_fib_sample_audusd",
        1,
        "AUDUSD",
        verdict="MEETS_STANDARD",
        finished=moment,
    )
    for card_id, _, _, place in (*DEMO_CARDS, *_ONLY_FINISHED):
        if place == "queue":
            continue  # 待ちのカードの図はまだ無い（図の書き手は取り出しの後）
        raw = (repo / "research" / "hypotheses" / place / f"{card_id}.yaml").read_bytes()
        (figures / f"{card_id}.figure.yaml").write_bytes(_demo_script(card_id, raw))
    # 状態にだけあるカード（カードのファイルがまだメインの worktree に無い。照合表 S11）。
    store = StateStore(repo / "runs" / "runner" / "state")
    state = store.load_global()
    if state is not None:
        stamp = store.global_path.stat().st_mtime  # 最後に動いた時刻（ファイルの更新時刻）を保つ
        card_id, mouth, symbol = _NOT_HERE_CARD
        store.save_card(CardState(card_id=card_id, mouth=mouth, phase="C2", symbol=symbol))
        state.cards.append(card_id)
        store.save_global(state)
        os.utime(store.global_path, (stamp, stamp))


def _world(root: Path, now: datetime, **state: Any) -> Path:
    """架空のメインの worktree を `root` に作る（設定・カード・状態）。"""
    configs = root / "configs" / "runner"
    configs.mkdir(parents=True, exist_ok=True)
    workcopy = json.dumps(str(root / "workcopy-not-used"))  # YAML の文字列として書く
    (configs / "compute.yaml").write_text(
        _COMPUTE.replace("__WORKCOPY__", workcopy), encoding="utf-8"
    )
    _write_cards(root)
    _write_state(root, now, **state)
    save_record(root / style.VIEWER_DIR / "aws_bill.json", _bill(now))
    return root


def _progress(repo: Path, now: datetime, results: str | None, out: Path) -> None:
    snapshot, _ = collect(Paths(repo), now, None)
    page = progress_page.render(snapshot, results_href=results, issue_base=None)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")


def _results(
    repo: Path,
    out: Path,
    now: datetime,
    cards: Path,
    *,
    fetched: str | None = None,
    diagnostics_cache: DiagnosticsCache | None = None,
) -> list[Path]:
    """戦略と結果（`out/index.html` と `out/strategies/`）を本物のツールの関数で書く。詳しい説明の
    有無は `cards`（見本の `cards/`）で見る。`diagnostics_cache` は「診断」のタブの材料のキャッシュ
    （同じ架空の世界から 2 回書くときに、架空の診断のファイルを読み直さない）。"""
    out.mkdir(parents=True, exist_ok=True)
    screen = research_viewer.collect_screen(
        repo, repo, cards_dir=cards, diagnostics_cache=diagnostics_cache
    )
    index = out / style.SCREEN_PAGE
    research_viewer.write_screen(
        screen,
        index,
        figures_dir=repo / readback.FIGURES_DIR,
        generated_at=now.astimezone().strftime("%Y-%m-%d %H:%M"),
        now=now,
        fetched=fetched,
    )
    strategies = out / research_viewer.STRATEGIES_DIR
    return [index, *sorted(strategies.glob("*.html"))]


#: 図を作るのを諦めた場合に使う待ちのカード（台本が無い）と、架空の最後の試みの結果。
_GAVE_UP_CARD: Final = "h-20261212-range-breakout"


def _gave_up_page(repo: Path, out: Path, temp: Path) -> Path:
    """待ちのカードの詳しい説明のページを、架空の「諦めた」の記録（図の作成の記録を書く本物の
    書き手 `FigureStore.save`）だけを置いた台本の保存先から書く。"""
    figures = temp / "figures_gave_up"
    FigureStore(figures).save(
        FigureRecord(
            card=_GAVE_UP_CARD,
            state=GAVE_UP,
            attempts=MAX_ATTEMPTS,
            result=RESULT_CHECK_FAILED,
            updated_at="2026-12-14T00:00:00Z",
        )
    )
    card = repo / "research" / "hypotheses" / "queue" / f"{_GAVE_UP_CARD}.yaml"
    target = out / f"{_GAVE_UP_CARD}.html"
    arguments = [str(card), "--out", str(target), "--repo-root", str(repo)]
    code = readback.main([*arguments, "--figures-dir", str(figures)])
    if code != 0:
        raise RuntimeError(f"詳しい説明を作れなかった: {_GAVE_UP_CARD}（終了コード {code}）")
    return target


def _check_pages(variants: Path, temp: Path, now: datetime) -> list[Path]:
    """`--check` を付けた待ちのカードの詳しい説明のページを、2 つの架空の世界から書く（7 章の
    「機械の検査の結果」の言葉を見るため。D43 §9.2 の決定 18・19）。どちらも本物の検査を当てる。

    - `card_check_failed/`: 同じ識別子のカードを `done/` にも置いた世界。検査 1（書式）で不合格。
    - `card_check_unavailable/`: 見本の世界のまま（研究ポリシーの登録簿を置かない）。検査のツールが
      失敗して、検査を呼べない。
    """
    written: list[Path] = []
    relative = Path("research") / "hypotheses" / "queue" / f"{_GAVE_UP_CARD}.yaml"
    for name in ("card_check_failed", "card_check_unavailable"):
        repo = _world(temp / name, now)
        card = repo / relative
        if name == "card_check_failed":
            twin = repo / "research" / "hypotheses" / "done" / card.name
            twin.write_bytes(card.read_bytes())
        target = variants / name / f"{_GAVE_UP_CARD}.html"
        arguments = [str(card), "--check", "--out", str(target), "--repo-root", str(repo)]
        code = readback.main(arguments)
        if code != 0:
            raise RuntimeError(f"詳しい説明を作れなかった: {_GAVE_UP_CARD}（終了コード {code}）")
        written.append(target)
    return written


def build(out: Path, *, now: datetime | None = None) -> list[Path]:
    """見本の画面を `out` に書き、書いたファイルを返す。"""
    moment = now or datetime.now(UTC)
    out = out.resolve()
    written: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="odyssey-demo-") as temp:
        repo = _world(Path(temp) / "main", moment)
        _results_world(repo, moment)
        # 1. 進行状況の画面（「戦略と結果」は同じフォルダの index.html。この後に書く）。
        page = out / style.PROGRESS_PAGE
        _progress(repo, moment, style.SCREEN_PAGE, page)
        written.append(page)
        # 2. 詳しい説明のページ（本物のツールと同じ引数。上の帯は書いた先のフォルダから決まる）。
        cards = out / "cards"
        for path in sorted((repo / "research" / "hypotheses").glob("*/*.yaml")):
            target = cards / path.name.replace(".yaml", ".html")
            code = readback.main([str(path), "--out", str(target), "--repo-root", str(repo)])
            if code != 0:
                raise RuntimeError(f"詳しい説明を作れなかった: {path.name}（終了コード {code}）")
            written.append(target)
        # 2'. 図の書き手が図を作るのを諦めたときの詳しい説明のページ（D43 §9 の決定 16・17）。
        #     待ちのカードに、架空の「諦めた」の記録だけを置く（台本は置かない）。
        written.append(_gave_up_page(repo, out / "variants" / "figure_gave_up", Path(temp)))
        # 2''. `--check` を付けた詳しい説明のページ（7 章の機械の検査の結果。D43 §9.2 の
        #      決定 18・19）。
        written.extend(_check_pages(out / "variants", Path(temp), moment))
        # 3. 戦略と結果（一覧のページと戦略のページ。D43 §5）。
        cache = DiagnosticsCache(Path(temp) / "diagnostics_cache.json")
        written.extend(_results(repo, out, moment, cards, diagnostics_cache=cache))
        # 3'. 一覧の 2 つの場合: Voyager Research Engine の状態が読めない（照合表 R13）と、作業用の
        #     写しの取ってきた時刻が 2 時間前（照合表 R15。ページを開くと右端が橙になる）。
        variants = out / "variants"
        fallback = _world(Path(temp) / "results_fallback", moment)
        _results_world(fallback, moment)
        (fallback / "runs" / "runner" / "state" / "global.json").write_text("{", encoding="utf-8")
        written.extend(_results(fallback, variants / "results_fallback", moment, cards))
        stale = format_time(moment - timedelta(hours=2))
        written.extend(
            _results(
                repo,
                variants / "results_stale",
                moment,
                cards,
                fetched=stale,
                diagnostics_cache=cache,
            )
        )
        # 4. 見出しの 4 つの場合（P3）と、始めたカードの枚数の上限を置いたとき（P8）。
        cases: dict[str, dict[str, Any]] = {
            "runner_paused": {"reasons": [OpenReason(reason="HUMAN_PAUSE")]},
            "runner_stale": {"step_ago": timedelta(minutes=20)},
            # 止まりの理由の言葉（D43 §9 の決定 16・17）: 全体・AWS の起動・カードの 3 か所。
            "runner_reasons": {
                "reasons": [OpenReason(reason=item) for item in _DEMO_GLOBAL_REASONS],
                "stopped_reasons": _DEMO_CARD_REASONS,
            },
        }
        for name, state in cases.items():
            other = _world(Path(temp) / name, moment, **state)
            target = variants / f"{name}.html"
            _progress(other, moment, f"../{style.SCREEN_PAGE}", target)
            written.append(target)
        missing = Path(temp) / "runner_missing"
        _write_cards(missing)
        target = variants / "runner_missing.html"
        _progress(missing, moment, f"../{style.SCREEN_PAGE}", target)
        written.append(target)
        broken = _world(Path(temp) / "runner_unreadable", moment)
        (broken / "runs" / "runner" / "state" / "global.json").write_text("{", encoding="utf-8")
        target = variants / "runner_unreadable.html"
        _progress(broken, moment, f"../{style.SCREEN_PAGE}", target)
        written.append(target)
        capped = _world(Path(temp) / "intake_capped", moment)
        queued = capped / "research" / "hypotheses" / "queue" / f"{_CAPPED_AI_CARD}.yaml"
        queued.write_bytes(_card(_CAPPED_AI_CARD, "ai", "USDJPY"))
        (capped / "configs" / "runner" / "intake.yaml").write_text(
            "schema_version: 1\nmax_cards_per_mouth:\n  human: 3\n  ai: 2\n", encoding="utf-8"
        )
        target = variants / "intake_capped.html"
        _progress(capped, moment, f"../{style.SCREEN_PAGE}", target)
        written.append(target)
        # 5. 外の仕事の記録が読めないとき（D43 §7.2 の「数えられません（記録を読めない）」）。
        unreadable = _world(Path(temp) / "cost_unreadable", moment)
        jobs = unreadable / "runs" / "runner" / "state" / "cloud" / "jobs"
        (jobs / "broken.json").write_text("{", encoding="utf-8")
        target = variants / "cost_unreadable.html"
        _progress(unreadable, moment, f"../{style.SCREEN_PAGE}", target)
        written.append(target)
        # 6. 実際の請求が取れないときの 6 つの表示（D43 §7.1。架空の記録）。
        for name, record in _bill_cases(moment).items():
            world = _world(Path(temp) / name, moment)
            bill = world / style.VIEWER_DIR / "aws_bill.json"
            if record is None:
                bill.unlink()
            else:
                save_record(bill, record)
            target = variants / f"{name}.html"
            _progress(world, moment, f"../{style.SCREEN_PAGE}", target)
            written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.viewer.demo_screens",
        description="人工のデータの見本の画面を作る（D43 §11.3。すべて架空の材料）",
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="書く先のフォルダ（リポジトリの外）"
    )
    args = parser.parse_args(argv)
    written = build(args.out)
    print(f"見本の画面を書き出した: {args.out.resolve()}（{len(written)} ファイル）")
    print(f"まず開くもの: {(args.out / style.PROGRESS_PAGE).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
