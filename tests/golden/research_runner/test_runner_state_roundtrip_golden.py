"""Voyager Research Engine の状態ファイルの「読む → 書く」の往復の固定値（D35 §4.3 の PR 1-3 の 4。
付録 A の
OPS-11）。

Voyager Research Engine（`tools/ops/research_runner/`）は、
全体とカードごとの状態を JSON のまま `runs/runner/state/`
に置き、毎回の「1 歩」で読んで書き戻す（`StateStore`）。再開の互換（古い状態ファイルを読めること）と
書き戻しのバイト列を、2 つに分けて固定する。

- (i) 今の版: 今の項目をすべて持つ人工の状態（`state/current_*.json`）を読んで書き戻すと、入力と
  同じバイト列になる。
- (ii) 古い版: 最初の Voyager Research Engine（PR #193、
  2d15894）の `state.py` が書いた形の人工の状態
  （`state/old_*.json`。その後に足された項目が欠けている）を読むと、欠けた項目が既定値で補われて
  書き戻しに足される（例: `"merge_requests": {}`）。入力とのバイト列の一致は求めず、
  今の Voyager Research Engine が
  書き戻したバイト列（`state/old_*_rewritten.json`）を期待値とし、それをもう一度読んで書き戻すと
  同じバイト列になることを確かめる。

値はすべて人工のもの（識別子・時刻・件数・終了コード。成績の数値は状態に無い）。git・gh・エージェントは
使わない（`StateStore` はファイルの読み書きだけ）。
"""

from __future__ import annotations

import json
from dataclasses import MISSING, Field, fields
from pathlib import Path
from typing import Any

import pytest

from tools.ops.research_runner.state import CardState, GlobalState, OpenReason, StateStore

STATE_DIR = Path(__file__).parent / "state"

#: 状態ファイルに書かれるカードの識別子（人工）。
CARD_ID = "a-20261120-artificial-card"

#: 最初の Voyager Research Engine（2d15894）の後に足された項目。古い版の入力にはこれらが無い。
ADDED_GLOBAL_FIELDS = (
    "ci_failed_cards_prs",
    "merge_requests",
    "closed_seen_prs",
    "merge_checks",
    "notice_issue",
    "merge_stalled_prs",
    "main_ci",
    "waiting_since",
)
ADDED_REASON_FIELDS = ("hold", "variant")
#: カードの状態に後で足された項目（事前スクリーニングの記録。D46 実装 PR 4）。
ADDED_CARD_FIELDS = ("screening",)


def _names(cls: type[Any]) -> list[str]:
    return [item.name for item in fields(cls)]


def _default(item: Field[Any]) -> Any:
    if item.default is not MISSING:
        return item.default
    if item.default_factory is not MISSING:
        return item.default_factory()
    return MISSING


def _place(store: StateStore, kind: str) -> Path:
    return store.global_path if kind == "global" else store.card_path(CARD_ID)


def _roundtrip(tmp_path: Path, kind: str, data: bytes) -> bytes:
    """状態ファイルを置き、今の Voyager Research Engine で読んで書き戻したバイト列を返す。"""
    store = StateStore(tmp_path / "state")
    path = _place(store, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if kind == "global":
        loaded = store.load_global()
        assert loaded is not None
        store.save_global(loaded)
    else:
        store.save_card(store.load_card(CARD_ID))
    return path.read_bytes()


def _input(name: str) -> bytes:
    path = STATE_DIR / name
    assert path.is_file(), f"固定値のファイル {path} が無い。意図して作り直し、差分を読むこと"
    return path.read_bytes()


@pytest.mark.parametrize(("kind", "cls"), [("global", GlobalState), ("card", CardState)])
def test_the_current_state_file_reads_and_writes_back_to_the_same_bytes(
    tmp_path: Path, kind: str, cls: type[Any]
) -> None:
    data = _input(f"current_{kind}.json")
    payload = json.loads(data)
    # 入力は今の項目をすべて、既定でない値で持つ（どの項目の書き方も固定に入る）。書式の版
    # `schema_version` だけは今の版の値（= 既定値）。
    assert list(payload) == _names(cls)
    for item in fields(cls):
        if item.name != "schema_version":
            assert payload[item.name] != _default(item), item.name
    reasons = payload["reasons"]
    assert [list(reason) for reason in reasons] == [_names(OpenReason)] * len(reasons)
    for item in fields(OpenReason):
        if item.name != "reason":
            assert any(reason[item.name] != _default(item) for reason in reasons), item.name
    assert _roundtrip(tmp_path, kind, data) == data


@pytest.mark.parametrize("kind", ["global", "card"])
def test_an_old_state_file_gains_the_defaults_and_then_stays_the_same(
    tmp_path: Path, kind: str
) -> None:
    data = _input(f"old_{kind}.json")
    payload = json.loads(data)
    added = ADDED_GLOBAL_FIELDS if kind == "global" else ADDED_CARD_FIELDS
    cls = GlobalState if kind == "global" else CardState
    # 入力は古い版の形（後で足された項目だけが欠けている）。
    assert list(payload) == [name for name in _names(cls) if name not in added]
    expected_reason = [name for name in _names(OpenReason) if name not in ADDED_REASON_FIELDS]
    assert all(list(reason) == expected_reason for reason in payload["reasons"])
    rewritten = _roundtrip(tmp_path / "first", kind, data)
    assert rewritten != data
    assert rewritten == _input(f"old_{kind}_rewritten.json")
    assert _roundtrip(tmp_path / "second", kind, rewritten) == rewritten
