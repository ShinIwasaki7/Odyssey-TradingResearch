"""Mac で走った比較の基準の実験を、研究の置き場の共有の写しへ一度だけ上げる道具（D45 第18節）。

人間の決定 2026-12-19（問い 1 = D）: Mac で走った基準の実験は、基準 1 つにつき一度だけ研究の
置き場の正本でない共有の場所（名前に一覧のダイジェストを含む）へ上げ、後の AWS の仕事が使い回す。
研究の実行器が AWS のカードの仕事を作るときに、まだ写しが無ければ切り離して起動する（仮置き 2・3。
`tools.ops.research_runner.runner`）。人間が手で呼んでもよい::

    uv run --frozen python -m tools.ops.baselines.share \\
        --repo <リポジトリの根> --experiment <基準の実験> --bucket <研究の置き場> \\
        [--profile <名乗り>]

手順（仮置き 1。置き場の形は `tools.ops.baselines.delivery`）:

1. 手元の `<repo>/runs/experiments/<基準>/v1/` の一覧（`console.log` を除く）と一覧のダイジェストを
   作り、経路の区間の run の識別子（`baseline_path_run_ids`）を読む。版のディレクトリが無い・結末が
   完了でない（run の識別子が空）・run の詳細が手元に無いときは上げない（終了コード 2）。
2. 版のディレクトリの物を `<接頭辞>runs/experiments/<基準>/v1/<名前>` に、各 run の詳細の物を
   `<接頭辞>runs/<run_id>/<名前>` に上げる。置き場に同じ SHA-256 の物が既にあれば上げない（途中で
   止まった前の起動の続きから。仮置き 3）。
3. 手元の一覧のダイジェストを作り直し、上げ始めの値と違えば完了の印を書かずに終わる（終了
   コード 1）。
4. 最後に完了の印 `complete.json` を書く。

置き場に届かないときは終了コード 1（実行器は次に要るときに起動し直す。カードを止めない）。成績の
数値を読まない・出さない（出すのは識別子・物の数だけ）。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from odyssey_fx.common.errors import KernelValueError
from tools.cloud.compute_agent.job import JobError, listing_digest, shared_baseline_prefix
from tools.ops.baselines.delivery import (
    BASELINE_VERSION,
    complete_key,
    complete_payload,
    local_listing,
)
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.store import (
    LocalStore,
    ObjectStore,
    S3Store,
    research_store_client,
    sha256_hex,
    version_prefix,
)

__all__ = ["EXIT_CHANGED", "EXIT_REFUSED", "main", "research_store", "share"]

#: 上げない（版のディレクトリが無い・結末が完了でない・run の詳細が手元に無い）。
EXIT_REFUSED: Final = 2
#: 上げている間に手元が変わった・置き場に届かない（完了の印を書かない。次の起動でやり直す）。
EXIT_CHANGED: Final = 1


def research_store(bucket: str, profile: str | None) -> ObjectStore:
    """研究の置き場の口（実行器の `cloud_ports` と同じ作り方。作るだけでは AWS を呼ばない）。"""
    return S3Store(bucket=bucket, client_factory=lambda: research_store_client(profile=profile))


def _say(text: str) -> None:
    print(text, file=sys.stderr)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _put(store: ObjectStore, key: str, data: bytes) -> bool:
    """同じ SHA-256 の物が無ければ上げる（上げたら `True`）。"""
    found = store.info(key)
    if found is not None and found.sha256 == sha256_hex(data):
        return False
    store.write(key, data)
    return True


def share(repo: Path, experiment: str, store: ObjectStore, *, now: Callable[[], str] = _now) -> int:
    """手順 1〜4（上の説明）。終了コードを返す。"""
    from odyssey_fx.app.baseline_source import baseline_path_run_ids

    local = LocalStore(repo)
    prefix = version_prefix(experiment, BASELINE_VERSION)
    try:
        listing = local_listing(local, experiment)
        if not listing:
            print(f"上げない: 手元に {prefix}/ が無いか空", file=sys.stderr)
            return EXIT_REFUSED
        digest = listing_digest(listing)
        target = shared_baseline_prefix(experiment, digest)
        try:
            runs = baseline_path_run_ids(repo / prefix)
        except (KernelValueError, ValueError, OSError) as exc:
            print(f"上げない: 結末記録・経路の区間の記録を読めない: {exc}", file=sys.stderr)
            return EXIT_REFUSED
        if not runs:
            _say("上げない: 基準の実験の結末が完了でない（経路の区間の run が無い）")
            return EXIT_REFUSED
        run_files: dict[str, tuple[str, ...]] = {}
        for run_id in runs:
            keys = tuple(info.key for info in local.list(f"runs/{run_id}"))
            if not keys:
                _say(f"上げない: run の詳細 runs/{run_id}/ が手元に無い")
                return EXIT_REFUSED
            run_files[run_id] = keys
        uploaded = objects = 0
        for name, sha in sorted(listing.items()):
            data = local.read(f"{prefix}/{name}")
            if data is None or sha256_hex(data) != sha:
                _say(f"完了の印を書かない: {prefix}/{name} が上げている間に変わった")
                return EXIT_CHANGED
            uploaded += _put(store, f"{target}{prefix}/{name}", data)
            objects += 1
        for keys in run_files.values():
            for key in keys:
                data = local.read(key)
                if data is None:
                    print(f"完了の印を書かない: {key} が上げている間に消えた", file=sys.stderr)
                    return EXIT_CHANGED
                uploaded += _put(store, f"{target}{key}", data)
                objects += 1
        if listing_digest(local_listing(local, experiment)) != digest:
            _say("完了の印を書かない: 手元の版のディレクトリが上げている間に変わった")
            return EXIT_CHANGED
        store.write(
            complete_key(experiment, digest),
            complete_payload(
                experiment=experiment,
                digest=digest,
                runs=runs,
                objects=objects,
                finished_at=now(),
            ),
        )
    except ToolFailure as exc:  # 置き場に届かない（`StoreUnavailable`）・手元が読めない
        print(f"完了の印を書かない: {exc}", file=sys.stderr)
        return EXIT_CHANGED
    print(
        f"基準の実験 {experiment} の共有の写しを置いた: {target}"
        f"（物 {objects}・上げた {uploaded}・run {len(runs)}）"
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.baselines.share")
    parser.add_argument("--repo", type=Path, required=True, help="リポジトリの根（runs/ の親）")
    parser.add_argument("--experiment", required=True, help="基準の実験の識別子（baseline_…）")
    parser.add_argument("--bucket", required=True, help="研究の置き場（S3 のバケット）の名前")
    parser.add_argument("--profile", default=None, help="AWS の名乗りの名前（省くと既定の順）")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    store: Callable[[str, str | None], ObjectStore] = research_store,
) -> int:
    args = _parser().parse_args(argv)
    try:
        shared_baseline_prefix(args.experiment, "0" * 64)
    except JobError as exc:
        print(f"上げない: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    return share(args.repo.resolve(), args.experiment, store(args.bucket, args.profile))


if __name__ == "__main__":
    sys.exit(main())
