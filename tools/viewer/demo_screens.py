"""人工のデータの見本の画面を作るコマンド（D43 §11.3、実装 PR 1。PR 2〜4 で足す）。

人間が見本（ゴール。`docs/design/D43_mockup/`）と実物を見比べる（D43 §11.2 の照合表）ために、
**すべて架空の材料**（カード 3 枚・研究の実行基盤の状態・場所の記録・出来事の記録・外の仕事の
記録・計算機の設定・請求の記録）を一時のフォルダに作り、そこから本物の道具の関数で画面を書く。本物の
`runs/`・作業用の写し・`research/` は開かない（D43 §10）。カードの名前・通貨・時刻・金額は
すべて架空（成績・判定の値は無い）。

使い方::

    uv run python -m tools.viewer.demo_screens --out <リポジトリの外のフォルダ>

書くもの（`--out` の下。上の帯の行き先は同じフォルダの中で届く）:

- `progress.html`: 進行状況の画面（照合表の P1・P2・P4〜P7。P4 は 3 つの箱「実際の請求（M/D
  まで）」「月末の請求見込み」「実行基盤の計算（いま）」。請求は架空の記録から読み、AWS は
  呼ばない）。
- `index.html`: 戦略と結果（いまの研究の画面。上の帯だけを確かめる。一覧のページと戦略のページは
  実装 PR 2）。
- `cards/<カード>.html`: 詳しい説明のページ（照合表の D1・D2）。
- `variants/*.html`: 進行状況の画面の見出しの 4 つの場合（P3）と、始めたカードの枚数の上限を
  置いたとき（P8）と、外の仕事の記録が読めないとき（P4 の 3 つ目の箱の「数えられません」）と、
  実際の請求が取れないときの 6 つの表示（P4。`bill_*.html`。D43 §7.1 の表の行の順）。

`--out` のフォルダにある同じ名前のファイルは上書きする。ほかのファイルには触れない。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from tools.cards import readback
from tools.ops.hypothesis_cards.emit import dump_document
from tools.ops.research_runner.cloud import JobRecord, JobStore, job_id_for
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.viewer import progress_page, research_viewer, style
from tools.viewer.aws_bill import (
    ERROR_DENIED,
    ERROR_UNREACHABLE,
    FORECAST_UNAVAILABLE,
    BillRecord,
    save_record,
)
from tools.viewer.progress_data import Paths, collect

__all__ = ["DEMO_CARDS", "build", "main"]

#: 架空のカード（識別子・口・通貨・置き場）。名前は見本の形を示すための作り物。
DEMO_CARDS: Final = (
    ("a-20261210-ema-pullback", "ai", "USDJPY", "taken"),
    ("h-20261212-range-breakout", "human", "GBPJPY", "queue"),
    ("a-20261205-trend-reclaim", "ai", "EURJPY", "done"),
)
#: 出来事の記録だけにある架空の終わったカード（通貨は `done/` のカードから読む）。
_ONLY_FINISHED: Final = (("h-20261201-dow-fib-sample", "human", "AUDUSD", "done"),)
#: 上限を置いた場合（P8）だけに足す、上限で待っている架空の AI のカード。
_CAPPED_AI_CARD: Final = "a-20261213-session-break"

#: 架空の計算機の設定（D43 §7.2 の箱を出すため、架空の研究の置き場を書く）。単価は 1 時間
#: ちょうど 1 ドルになる架空の値（計算機 0.95 ＋ 公開の IP 0.05。ディスクは 0 GiB）で、置き場の
#: 月の見込みは 2 ドル。写しの根は一時のフォルダの中の、作らない場所（見本は写しを読まない）。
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

    - 動いている AWS のカード: 1 時間 12 分走っている run（使った分 1.20、残りの予約 1.80）。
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
) -> None:
    """架空の研究の実行基盤の状態（動いているカード 1 枚・終わったカード 1 枚）と場所の記録。"""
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


def _world(root: Path, now: datetime, **state: Any) -> Path:
    """架空の主の作業木を `root` に作る（設定・カード・状態）。"""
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


def build(out: Path, *, now: datetime | None = None) -> list[Path]:
    """見本の画面を `out` に書き、書いたファイルを返す。"""
    moment = now or datetime.now(UTC)
    out = out.resolve()
    written: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="odyssey-demo-") as temp:
        repo = _world(Path(temp) / "main", moment)
        # 1. 進行状況の画面（「戦略と結果」は同じフォルダの index.html。この後に書く）。
        page = out / style.PROGRESS_PAGE
        _progress(repo, moment, style.SCREEN_PAGE, page)
        written.append(page)
        # 2. 詳しい説明のページ（本物の道具と同じ引数。上の帯は書いた先のフォルダから決まる）。
        cards = out / "cards"
        for card_id, _, _, place in DEMO_CARDS:
            path = repo / "research" / "hypotheses" / place / f"{card_id}.yaml"
            target = cards / f"{card_id}.html"
            code = readback.main([str(path), "--out", str(target), "--repo-root", str(repo)])
            if code != 0:
                raise RuntimeError(f"詳しい説明を作れなかった: {card_id}（終了コード {code}）")
            written.append(target)
        # 3. 戦略と結果（いまの研究の画面。架空の版は実装 PR 2 で足す）。
        index = out / style.SCREEN_PAGE
        experiments = research_viewer.collect(repo, repo)
        generated = moment.astimezone().strftime("%Y-%m-%d %H:%M")
        index.write_text(research_viewer.render_page(experiments, generated, out), encoding="utf-8")
        written.append(index)
        # 4. 見出しの 4 つの場合（P3）と、始めたカードの枚数の上限を置いたとき（P8）。
        variants = out / "variants"
        cases: dict[str, dict[str, Any]] = {
            "runner_paused": {"reasons": [OpenReason(reason="HUMAN_PAUSE")]},
            "runner_stale": {"step_ago": timedelta(minutes=20)},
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
