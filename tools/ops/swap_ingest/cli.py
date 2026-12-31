"""スワップの値の取り込みのツールのコマンド（D29 §3.8.3、仮置き 34・35・42【決定】）。

使い方（リポジトリのルートディレクトリで。どの段も業者のサイトに接続しない）::

    uv run python -m tools.ops.swap_ingest receive --file <保存したファイル> \\
        --saved-at <保存した日時。時差つきの ISO 8601> --url <CSV を保存したページの URL>
    uv run python -m tools.ops.swap_ingest ingest --fetch-date <取得日> --measure-only
    uv run python -m tools.ops.swap_ingest ingest --fetch-date <取得日>
    uv run python -m tools.ops.swap_ingest approve --id <値の版の識別子> --by <承認した人の名前>
    uv run python -m tools.ops.swap_ingest early-r --base <既存の値の版の識別子> \\
        --bis <BIS の整えた入力の識別子> --snapshot <通貨ペア>=<価格の版の識別子> ...（8 通貨）

- `receive`: 人間がブラウザで保存したファイルを `data/raw/oanda_swap/<取得日>/` へ写し、取得の記録
  の写し `docs/data/oanda_swap_fetch_<取得日>/manifest.json` を書く。取得日は `--saved-at` を日本時
  間に直した暦日。
- `ingest --measure-only`: 値の版を作らず、検査 8 の比と検査 7 の値の絶対値の散らばりを
  `data/swap_tables/_measure/<SHA-256>/measure.html` に書く（人間がブラウザで見る）。
- `ingest`: 検査 1〜10 → 値の版 `data/swap_tables/<識別子>/`（確定・未承認）。取り込みの規則の未設
  定の項目（通貨ペアの対応の表・検査 7 の上限・検査 8 の幅）があれば実行しない。
- `approve`: 人間の承認の発言の後に 1 回だけ実行する。
- `early-r`: 承認済みの既存の値の版に、2017-01〜2019-03 の R（政策金利の差から計算）の行を
  足した新しい値の版（確定・未承認）を書く（D29 §6.4。設定は
  `configs/swap/early_r_v1.yaml`）。承認は `approve`。

終了コード: 0 = 成功、1 = 検査で止まった・承認を拒んだ、2 = 入力・ツールの誤り（何も書かない）。
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from odyssey_fx.app.config.loader import ConfigError
from tools.ops.swap_ingest.early_r import DEFAULT_CONFIG as DEFAULT_EARLY_R_CONFIG
from tools.ops.swap_ingest.early_r import early_r
from tools.ops.swap_ingest.rules import RulesError
from tools.ops.swap_ingest.stages import approve, ingest, receive
from tools.ops.swap_ingest.store import Layout

__all__ = ["DEFAULT_RULES", "main"]

DEFAULT_RULES = "configs/swap/oanda_tokyo_v1.yaml"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ops.swap_ingest")
    parser.add_argument(
        "--repo", type=Path, default=Path("."), help="リポジトリのルートディレクトリ"
    )
    parser.add_argument("--data-root", type=Path, default=None, help="既定は <repo>/data")
    parser.add_argument("--rules", type=Path, default=None, help=f"既定は <repo>/{DEFAULT_RULES}")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("receive", help="段 1: 受け取り → 写し")
    rec.add_argument("--file", type=Path, required=True)
    rec.add_argument("--saved-at", required=True)
    rec.add_argument("--url", required=True)
    ing = sub.add_parser("ingest", help="段 2: 検査 → 確定・未承認（--measure-only は測るだけ）")
    ing.add_argument("--fetch-date", required=True)
    ing.add_argument("--measure-only", action="store_true")
    app = sub.add_parser("approve", help="段 3: 人間の承認")
    app.add_argument("--id", required=True)
    app.add_argument("--by", required=True)
    app.add_argument("--comment", default=None)
    early = sub.add_parser("early-r", help="段 2R: 2017-01〜2019-03 の R の行を足した値の版")
    early.add_argument("--base", required=True, help="承認済みの既存の値の版の識別子")
    early.add_argument("--bis", required=True, help="BIS の整えた入力の識別子")
    early.add_argument("--snapshot", action="append", required=True, help="<通貨ペア>=<識別子>")
    early.add_argument(
        "--config", type=Path, default=None, help=f"既定は <repo>/{DEFAULT_EARLY_R_CONFIG}"
    )
    args = parser.parse_args(argv)

    repo: Path = args.repo
    layout = Layout(repo=repo, data_root=args.data_root or repo / "data")
    rules_path: Path = args.rules or repo / DEFAULT_RULES
    now = datetime.now(UTC)
    try:
        if args.command == "receive":
            return receive(
                layout,
                rules_path,
                file=args.file,
                saved_at=args.saved_at,
                url=args.url,
                now=now,
                out=print,
            )
        if args.command == "ingest":
            return ingest(
                layout,
                rules_path,
                fetch_date=args.fetch_date,
                measure_only=args.measure_only,
                out=print,
            )
        if args.command == "early-r":
            return early_r(
                layout,
                config_path=args.config or repo / DEFAULT_EARLY_R_CONFIG,
                base=args.base,
                bis_input=args.bis,
                snapshot_args=args.snapshot,
                out=print,
            )
        return approve(
            layout, version=args.id, by=args.by, comment=args.comment, now=now, out=print
        )
    except (RulesError, ConfigError) as exc:
        print(f"規則のファイルの誤り: {exc}")
        return 2
