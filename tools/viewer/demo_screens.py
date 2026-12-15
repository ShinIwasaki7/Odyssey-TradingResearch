"""人工のデータの見本の画面を作るコマンド（D43 §11.3、実装 PR 1。PR 2〜4 で足す）。

人間が見本（ゴール。`docs/design/D43_mockup/`）と実物を見比べる（D43 §11.2 の照合表）ために、
**すべて架空の材料**（カード 3 枚・研究の実行基盤の状態・場所の記録・出来事の記録・計算機の設定）
を一時のフォルダに作り、そこから本物の道具の関数で画面を書く。本物の `runs/`・作業用の写し・
`research/` は開かない（D43 §10）。カードの名前・通貨・時刻はすべて架空（成績・判定の値は無い）。

使い方::

    uv run python -m tools.viewer.demo_screens --out <リポジトリの外のフォルダ>

書くもの（`--out` の下。上の帯の行き先は同じフォルダの中で届く）:

- `progress.html`: 進行状況の画面（照合表の P1・P2・P5〜P7。費用の欄は実装 PR 3・4）。
- `index.html`: 戦略と結果（いまの研究の画面。上の帯だけを確かめる。一覧のページと戦略のページは
  実装 PR 2）。
- `cards/<カード>.html`: 詳しい説明のページ（照合表の D1・D2）。
- `variants/*.html`: 進行状況の画面の見出しの 4 つの場合（P3）と、始めたカードの枚数の上限を
  置いたとき（P8）。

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
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.state import (
    CardState,
    GlobalState,
    OpenReason,
    StateStore,
    format_time,
)
from tools.viewer import progress_page, research_viewer, style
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

_COMPUTE: Final = """schema_version: 1
place: mac
aws:
  research_bucket: null
  profile: null
  launch_template: demo-template
  max_machines: 3
  max_reviews: 1
  monthly_budget_usd: 50
  prices_usd:
    instance_hour: 0.1
    disk_gb_month: 0.1
    public_ip_hour: 0.1
    storage_month: 0
  workcopy_root: null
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


def _world(root: Path, now: datetime, **state: Any) -> Path:
    """架空の主の作業木を `root` に作る（設定・カード・状態）。"""
    configs = root / "configs" / "runner"
    configs.mkdir(parents=True, exist_ok=True)
    (configs / "compute.yaml").write_text(_COMPUTE, encoding="utf-8")
    _write_cards(root)
    _write_state(root, now, **state)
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
