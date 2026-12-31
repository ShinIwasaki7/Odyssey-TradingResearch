"""ズレの測定のツールのコマンド（D29 §6.3.3、仮置き 59・73・74）。

使い方（リポジトリのルートディレクトリで）::

    uv run python -m tools.ops.swap_discrepancy fetch-bis --go <記録の節の参照> [--refetch]
    uv run python -m tools.ops.swap_discrepancy receive-tfx \\
        --file <2017 年の CSV> ... --file <2023 年の CSV> \\
        --saved-at <保存した日時。時差つきの ISO 8601> --url <CSV を保存したページの URL>
    uv run python -m tools.ops.swap_discrepancy check --source <bis|tfx> --fetch-date <取得日>
    uv run python -m tools.ops.swap_discrepancy measure --swap-table <値の版の識別子> \\
        --bis <入力の識別子> --tfx <入力の識別子> \\
        --snapshot <通貨ペア>=<snapshot の識別子> ...（8 通貨に 1 つずつ）

- `fetch-bis`: **外へ接続する唯一の段**。人間の go の後に 1 回だけ。BIS に要求を 1 本（終わりの日
  2023-12-31）送る。
- `receive-tfx`: 人間がブラウザで保存した 7 本を受け取る（接続しない。URL は文字列として
  記録するだけ）。
- `check`: 原ファイルを検査し、正規化した入力を書く。
- `measure`: 承認済みの値の版・正規化した入力・承認済みの価格の snapshot から差の統計を書く。

終了コード: 0 = 成功、1 = 検査で止まった・人間に問う、2 = 入力・ツールの誤り（何も送らない
・書かない）。
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from odyssey_fx.app.config.loader import ConfigError
from tools.ops.swap_discrepancy.config import DiscrepancyConfigError, load_config
from tools.ops.swap_discrepancy.prices import parse_snapshot_args
from tools.ops.swap_discrepancy.stages import (
    check,
    fetch_bis,
    measure_stage,
    receive_tfx,
    snapshot_prices_for,
)
from tools.ops.swap_discrepancy.store import Layout

__all__ = ["DEFAULT_CONFIG", "main"]

DEFAULT_CONFIG = "configs/swap/discrepancy_v1.yaml"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.swap_discrepancy")
    parser.add_argument(
        "--repo", type=Path, default=Path("."), help="リポジトリのルートディレクトリ"
    )
    parser.add_argument("--data-root", type=Path, default=None, help="既定は <repo>/data")
    parser.add_argument("--config", type=Path, default=None, help=f"既定は <repo>/{DEFAULT_CONFIG}")
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser(
        "fetch-bis", help="段 1: BIS の取得（外へ接続する。人間の go の後に 1 回）"
    )
    fetch.add_argument("--go", required=True, help="人間の go の記録の節の参照")
    fetch.add_argument("--refetch", action="store_true", help="人間の新しい go の下でだけ使う")
    rec = sub.add_parser("receive-tfx", help="段 2: くりっく 365 の 7 本の受け取り（接続しない）")
    rec.add_argument("--file", type=Path, action="append", required=True)
    rec.add_argument("--saved-at", required=True)
    rec.add_argument("--url", required=True)
    chk = sub.add_parser("check", help="段 3: 検査と正規化した入力")
    chk.add_argument("--source", choices=("bis", "tfx"), required=True)
    chk.add_argument("--fetch-date", required=True)
    mea = sub.add_parser("measure", help="段 4: 測定")
    mea.add_argument("--swap-table", required=True)
    mea.add_argument("--bis", required=True)
    mea.add_argument("--tfx", required=True)
    mea.add_argument("--snapshot", action="append", required=True, help="<通貨ペア>=<識別子>")
    args = parser.parse_args(argv)

    repo: Path = args.repo
    layout = Layout(repo=repo, data_root=args.data_root or repo / "data")
    config_path: Path = args.config or repo / DEFAULT_CONFIG
    try:
        config = load_config(config_path)
    except (DiscrepancyConfigError, ConfigError) as exc:
        print(f"設定のファイルの誤り: {exc}（何も送らない・書かない）")
        return 2
    now = datetime.now(UTC)
    if args.command == "fetch-bis":
        from tools.ops.swap_discrepancy.fetch import https_get  # 外へ接続する段だけが読み込む

        return fetch_bis(
            layout,
            config,
            go=args.go,
            refetch=args.refetch,
            now=now,
            transport=https_get,
            out=print,
        )
    if args.command == "receive-tfx":
        return receive_tfx(
            layout,
            config,
            files=args.file,
            saved_at=args.saved_at,
            url=args.url,
            now=now,
            out=print,
        )
    if args.command == "check":
        return check(layout, config, source=args.source, fetch_date=args.fetch_date, out=print)
    try:
        snapshots = parse_snapshot_args(args.snapshot, config.symbols)
    except ValueError as exc:
        print(str(exc))
        return 2
    return measure_stage(
        layout,
        config,
        swap_table=args.swap_table,
        bis_input=args.bis,
        tfx_input=args.tfx,
        snapshots=snapshots,
        prices_for=snapshot_prices_for(layout, config, snapshots),
        out=print,
    )
