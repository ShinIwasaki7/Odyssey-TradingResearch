"""計算機の係（D37 §5.2。実装 PR 3）。

AWS の計算機の上で、起動の手順（起動の型板の user-data）が ``uv sync`` の後に起動する::

    uv run --frozen python -m tools.cloud.compute_agent --job-id <仕事の識別子>

研究の置き場の名前は、計算機の目印のタグ `OdysseyResearchBucket` から読む（IMDSv2）。名乗りは
計算機の役割（鍵を置かない）。手順は `agent` の説明（D37 §5.2 の手順 1〜8）。

| モジュール | 中身 |
|---|---|
| `job` | 仕事の書式 `jobs/<id>/job.json` と仕事の置き場の名前、一覧のダイジェスト |
| `store` | 研究の置き場（S3）の物の読み書きの小さな口（boto3） |
| `system` | 計算機（Linux）の上の操作: 時計・起動の時刻・電源を切る予約・IMDSv2 |
| `reflect` | 版のディレクトリの反映（D37 §5.3.3。実装 PR 5 の置き場の口への差し替え口） |
| `upload` | run の詳細の上げ込み（上書きしない 3 つの場合）とほかの成果物 |
| `agent` | 手順 1〜8 |
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

__all__ = ["main"]

#: 作業場の既定（計算機の上。リポジトリの取り出し `/opt/odyssey/repo` と同じ親）。
DEFAULT_WORK = Path("/opt/odyssey/work")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.cloud.compute_agent",
        description="AWS の計算機の上で 1 つの仕事を走らせる（D37 §5.2）",
    )
    parser.add_argument("--job-id", required=True, help="仕事の識別子（目印のタグ OdysseyJobId）")
    parser.add_argument(
        "--repo", type=Path, default=Path("."), help="リポジトリの取り出し（既定: いまの場所）"
    )
    parser.add_argument(
        "--work", type=Path, default=DEFAULT_WORK, help=f"作業場（既定: {DEFAULT_WORK}）"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """入口（起動の手順が呼ぶ）。終了コードは `agent.EXIT_*`。"""
    from tools.cloud.compute_agent.agent import (
        BUCKET_NAME,
        BUCKET_TAG,
        EXIT_NO_MARKER,
        Agent,
        AgentPaths,
    )
    from tools.cloud.compute_agent.job import JOB_ID
    from tools.cloud.compute_agent.store import S3ObjectStore, aws_session, s3_client
    from tools.cloud.compute_agent.system import LinuxSystem, SystemError_

    args = _parser().parse_args(argv)
    if not JOB_ID.fullmatch(args.job_id):
        print(f"仕事の識別子の形が違う: {args.job_id!r}", file=sys.stderr)
        return EXIT_NO_MARKER
    system = LinuxSystem()
    try:
        bucket = system.tag(BUCKET_TAG)
    except SystemError_ as exc:
        print(f"研究の置き場の名前（タグ {BUCKET_TAG}）を読めない: {exc}", file=sys.stderr)
        return EXIT_NO_MARKER
    if not BUCKET_NAME.fullmatch(bucket):
        print(f"タグ {BUCKET_TAG} の値がバケットの名前でない: {bucket!r}", file=sys.stderr)
        return EXIT_NO_MARKER
    client = s3_client(aws_session(profile=None))
    store = S3ObjectStore(bucket=bucket, client=client)
    agent = Agent(
        job_id=args.job_id,
        store=store,
        system=system,
        paths=AgentPaths(repo=args.repo.resolve(), work=args.work.resolve()),
        # 台帳の置き場の台帳の物を前後で読む（D37 §5.2.1 の 12。計算機の役割の読む権限）。
        ledger_store=lambda name: S3ObjectStore(bucket=name, client=client),
    )
    return agent.run()
