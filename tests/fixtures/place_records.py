"""カードの場所の記録（`runs/runner/state/cloud/places/<カード>.json`）の、過去の形を置く補助。

AWS で計算していた頃の記録（自動で場所を選んだときの監査の項目、正本を S3 に切り替えた印）は、
今の Voyager Research Engine は書かず、読むだけ（D71 の仮決定 139・§7.13）。テストは、その形を直接
ファイルに書く。値はすべて人工。
"""

from __future__ import annotations

import json
from typing import Any

from tools.ops.research_runner.compute import PlaceStore

__all__ = ["add_to_place", "switch_to_s3"]

AT = "2026-12-20T00:00:00Z"


def add_to_place(places: PlaceStore, card_id: str, **items: Any) -> None:
    """場所の記録に項目を足す（記録が無ければ、場所 `mac` の記録を作ってから）。"""
    places.fix(card_id, "mac", AT)
    path = places.root / "places" / f"{card_id}.json"
    data = {**json.loads(path.read_text(encoding="utf-8")), **items}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def switch_to_s3(places: PlaceStore, card_id: str) -> None:
    """版のディレクトリの正本を S3 に切り替えた Mac のカードの記録にする（D40 §4.2）。"""
    add_to_place(places, card_id, mirror_results=True, results_store="s3", results_switched_at=AT)
