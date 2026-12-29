"""比較の基準の実験をカードの run に渡すための小さな部品（D45 第18節、人間の決定 2026-12-19・
2026-12-20）。

Voyager Research Engine（`tools.ops.research_runner.runner`）と、Mac で実行された基準の実験を研究の
保存先の共有の写しへ上げる部品（`tools.ops.baselines.share`。Voyager Research Engine が 1 歩ごとに少
しずつ呼ぶ）が同じ決まりを使うために、ここにまとめる。仮置きの番号は D45 第18.3節と同じ:

- **仮置き A3a-1 共有の写しの保存先**（人間の決定 2026-12-20 = C）: `shared_baseline_prefix` の
  接頭辞（研究の保存先の `runs/shared-baselines/<基準の実験>/<一覧のダイジェスト>/`）の下に、
  `runs/experiments/<基準の実験>/v1/…`（手元の版のディレクトリの `console.log` を除く全部）と
  `runs/<run の識別子>/…`（経路の区間の run）を置き、最後に完了の印 `complete.json`
  （`experiment`・`listing_digest`・`runs`・`objects`・`finished_at_utc`）を書く。
  書くのは Voyager Research Engine の1 歩の上げる段だけで、誰も消さない。
- **仮置き A3a-4 手元の一覧のダイジェスト**: 手元の版のディレクトリの普通のファイル（リンク・
  ファイルでない物は飛ばし、名前が `console.log` の物は除く）の名前と SHA-256 から、計算機の係と
  同じ `listing_digest` で作る（`local_listing`）。
- **仮置き A3a-9 どの基準を渡すか**: カードの版の実験設定（origin の時点）の
  `baseline_definition`・`research_policy.version`・`snapshots`・`execution_series` の通貨から基準の
  鍵を作る（`card_baseline_key`）。`baseline_definition` が無ければ渡さない。

成績の数値を読まない・書かない（読むのは識別子・名前・SHA-256 だけ）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any, Final

import yaml

from tools.cloud.compute_agent.job import HEX64, shared_baseline_prefix
from tools.ops.baselines.prereg import BaselineKey
from tools.ops.research_runner.reflect import NEVER_REFLECTED
from tools.ops.research_runner.store import LocalStore, sha256_hex, version_prefix

__all__ = [
    "BASELINE_VERSION",
    "COMPLETE_FILE",
    "card_baseline_key",
    "complete_key",
    "complete_payload",
    "local_listing",
    "parse_complete",
]

#: 基準の実験の版（基準の実験は版 1 だけ。D45 §15.2 の通知 A2-N2）。
BASELINE_VERSION: Final = 1
#: 共有の写しの完了の印の名前（最後に書く。仮置き A3a-1）。
COMPLETE_FILE: Final = "complete.json"


def card_baseline_key(raw: bytes) -> BaselineKey | None:
    """カードの版の実験設定のバイト列から、比べる基準の鍵を作る（D45 第18節の仮置き A3a-9）。

    `baseline_definition` が無ければ `None`（事前登録の時点に基準の定義が無かった。渡さない）。
    項目が読めない・形が違うときは `ValueError`（呼び手は基準を渡さずに知らせの行を出す）。
    """
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValueError(f"実験設定を読めない: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValueError("実験設定が対応表でない")
    definition = data.get("baseline_definition")
    if definition is None:
        return None
    policy = data.get("research_policy")
    snapshots = data.get("snapshots")
    series = data.get("execution_series")
    if (
        not isinstance(definition, Mapping)
        or not isinstance(definition.get("definition"), str)
        or not _is_int(definition.get("definition_version"))
        or not isinstance(policy, Mapping)
        or not _is_int(policy.get("version"))
        or not isinstance(snapshots, Mapping)
        or not isinstance(snapshots.get("standard"), str)
        or not isinstance(snapshots.get("candidate"), str)
        or not isinstance(series, str)
        or not series.split("/")[0]
    ):
        raise ValueError(
            "実験設定の baseline_definition・research_policy・snapshots・execution_series の"
            "形でない"
        )
    return BaselineKey(
        symbol=series.split("/")[0],
        policy_version=int(policy["version"]),
        standard_snapshot=str(snapshots["standard"]),
        candidate_snapshot=str(snapshots["candidate"]),
        definition=str(definition["definition"]),
        definition_version=int(definition["definition_version"]),
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def local_listing(local: LocalStore, experiment: str) -> dict[str, str]:
    """手元の基準の実験の版のディレクトリの一覧（版のディレクトリからの相対の名前 → SHA-256）。

    `local` はリポジトリのルートディレクトリの手元の保存先。リンク・ファイルでない物は飛ばし
    （`LocalStore.list`）、名前が `console.log` の物は除く（反映しない物と同じ。
    D45 第18節の仮置き A3a-1・A3a-4）。版のディレクトリが無ければ空。
    """
    prefix = version_prefix(experiment, BASELINE_VERSION)
    found: dict[str, str] = {}
    for info in local.list(prefix):
        name = info.key[len(prefix) + 1 :]
        if PurePosixPath(name).name in NEVER_REFLECTED:
            continue
        data = local.read(info.key)
        if data is not None:
            found[name] = sha256_hex(data)
    return found


def complete_key(experiment: str, digest: str) -> str:
    """共有の写しの完了の印の保存先（仮置き A3a-1）。"""
    return f"{shared_baseline_prefix(experiment, digest)}{COMPLETE_FILE}"


def complete_payload(
    *, experiment: str, digest: str, runs: Sequence[str], objects: int, finished_at: str
) -> bytes:
    """完了の印の中身（仮置き A3a-1）。"""
    data: dict[str, Any] = {
        "experiment": experiment,
        "listing_digest": digest,
        "runs": list(runs),
        "objects": objects,
        "finished_at_utc": finished_at,
    }
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def parse_complete(raw: bytes, *, experiment: str, digest: str) -> tuple[str, ...] | None:
    """完了の印から run の識別子を読む（実験・ダイジェストが合わない・形が違えば `None`）。"""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    runs = data.get("runs")
    if (
        data.get("experiment") != experiment
        or data.get("listing_digest") != digest
        or not isinstance(runs, list)
        or not all(isinstance(run, str) and HEX64.fullmatch(run) for run in runs)
    ):
        return None
    return tuple(runs)
