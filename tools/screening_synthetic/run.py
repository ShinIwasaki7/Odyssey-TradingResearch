"""事前スクリーニングの良し悪しの人工データでの検証を実行し、結果のファイルを書く（D46 §7.2）。

使い方（リポジトリのルートディレクトリで。数はすべて人工の値）::

    uv run python -m tools.screening_synthetic.run --lines <線 1> <線 2> ... --replicates <枚数>

- `--lines`（必須。既定値なし）: 候補の線（R の順位の境。0 より大きく 1 より小さい）。このツールは
  線を決めない・勧めない。渡された候補ごとに表を出すだけ（D46 §5.2）。
- `--replicates`（必須）: 組と合図の数の段ごとに作る人工のカードの数。
- `--trials-per-card`（既定 4）・`--permutations`（既定 1,000。事前スクリーニングと同じ）・`--seed`
  （既定 0）。
- `--groups`: 実行する組の種類（random・entry_edge・session_bias・exit_edge。既定は全部）。
  `--edge-levels`: 入場に優位性のある組の大きさ（R の倍数。既定 0.1・0.25・0.5）。
  `--count-levels`: 合図の数の段（yearly・monthly・weekly。既定は全部）。
- `--workers`（既定 1）: 繰り返しを並べるプロセスの数（結果は同じ）。
- `--out`: 出力先（既定は `checks/screening_synthetic/<UTC の日時>_<設定のハッシュ 8 文字>/`。
  版管理の外）。`runs/`・`research/`・`data/`・`docs/` の下は拒否する。既にあるファイルは
  上書きしない。

出力:

- `config.json`: 設定（人工のデータの母数・合図の組・候補の線・実行方法）
- `trials.jsonl`: 人工のカードの試行ごとの行（件数・時点ごとの順位など）
- `cards.jsonl`: 人工のカードごとの、候補の線ごとの分類
- `summary.json`: 組と段ごとの要約（2 つの誤りの割合）
- `summary.md`: 人間が読む表
- `provenance.json`: ツールのコミット・Python の版・時刻・繰り返しごとのかかった時間

本物の成績・台帳・相場の値は読まない・書かない。
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, TextIO

from tools.evaluation_checks.paths import is_within
from tools.screening_synthetic.config import (
    DEFAULT_COUNT_LEVELS,
    DEFAULT_EDGE_LEVELS_R,
    GroupKind,
    SignalGroup,
    SyntheticConfig,
    SyntheticConfigError,
    config_hash,
)
from tools.screening_synthetic.experiment import ReplicateResult, run_replicates
from tools.screening_synthetic.report import build_summary, render_markdown, trial_document

__all__ = [
    "FORBIDDEN_OUTPUT_ROOTS",
    "OUTPUT_ROOT",
    "OutputLocationError",
    "build_config",
    "check_output_dir",
    "execute",
    "main",
]

#: 既定の保存先（リポジトリのルートディレクトリからの相対。版管理の外。`.gitignore` の
#: `/checks/`）。
OUTPUT_ROOT: Final = Path("checks") / "screening_synthetic"

#: 書いてはいけない保存先（本物の実験の成果物・台帳・データ・文書）。
FORBIDDEN_OUTPUT_ROOTS: Final = (Path("runs"), Path("research"), Path("data"), Path("docs"))

_TOOL_PATH: Final = "tools/screening_synthetic"


class OutputLocationError(ValueError):
    """出力先が本物の保存先の下にあるか、既にファイルがある。"""


def check_output_dir(out: Path, repo_root: Path) -> Path:
    """出力先を解決し、本物の保存先の下なら止める。解決した道を返す。"""
    root = repo_root.resolve()
    resolved = (out if out.is_absolute() else root / out).resolve()
    for forbidden in FORBIDDEN_OUTPUT_ROOTS:
        if is_within(resolved, (root / forbidden).resolve()):
            raise OutputLocationError(
                f"出力先 {resolved} は {forbidden.as_posix()}/ の下にある。人工データの検証は"
                "本物の成果物・台帳・データ・文書の保存先に書かない（D46 §7.2 の 4）"
            )
    return resolved


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(f"not a decimal number: {text!r}") from error
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"not a finite number: {text!r}")
    return value


def build_config(args: argparse.Namespace) -> SyntheticConfig:
    """引数から設定を作る。"""
    kinds = [GroupKind(name) for name in args.groups]
    edges = tuple(args.edge_levels)
    groups: list[SignalGroup] = []
    for kind in GroupKind:
        if kind not in kinds:
            continue
        if kind is GroupKind.ENTRY_EDGE:
            groups.extend(SignalGroup(kind, edge) for edge in edges)
        else:
            groups.append(SignalGroup(kind))
    levels = tuple(level for level in DEFAULT_COUNT_LEVELS if level.name in args.count_levels)
    return SyntheticConfig(
        lines=tuple(args.lines),
        replicates=args.replicates,
        trials_per_card=args.trials_per_card,
        permutation_count=args.permutations,
        seed=args.seed,
        groups=tuple(groups),
        count_levels=levels,
    )


def _git(repo_root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo_root), *args], check=True, capture_output=True, text=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _card_document(config: SyntheticConfig, result: ReplicateResult) -> list[dict[str, Any]]:
    return [
        {
            "group": card.group,
            "level": card.level,
            "replicate": card.replicate,
            "lines": [
                {
                    "line": str(line),
                    "verdict": verdict.value,
                    "trial_hits": list(hits),
                }
                for line, verdict, hits in zip(
                    config.lines, card.verdicts, card.line_hits, strict=True
                )
            ],
        }
        for card in result.cards
    ]


def execute(
    config: SyntheticConfig,
    *,
    repo_root: Path,
    out: Path | None = None,
    workers: int = 1,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    progress: TextIO | None = None,
) -> Path:
    """実行して 6 つのファイルを書き、出力先を返す。

    出力先のディレクトリは、計算に入る前に排他に作る（既にあれば、空でも止まる）。同じ出力先を
    指した実行が並んでも、後から来た方は計算の前に止まり、先の結果を上書きしない。ファイルも
    排他に作る。計算の途中で止まったときは、空か書きかけのディレクトリが残る（やり直すときは
    別の出力先を使う）。
    """
    document = config.document()
    digest = config_hash(document)
    started = now()
    if out is None:
        stamp = started.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
        out = OUTPUT_ROOT / f"{stamp}_{digest[:8]}"
    target = check_output_dir(out, repo_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.mkdir()
    except FileExistsError as error:
        raise OutputLocationError(
            f"出力先 {target} は既にある。上書きしないので、別の出力先を指定する"
        ) from error

    def report(result: ReplicateResult) -> None:
        if progress is not None:
            progress.write(
                f"繰り返し {result.replicate + 1}/{config.replicates} 終わり"
                f"（{result.seconds:.1f} 秒）\n"
            )
            progress.flush()

    results = run_replicates(config, workers=workers, progress=report)
    summary = build_summary(config, results)
    finished = now()
    _write_new(
        target / "config.json",
        json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    _write_new(
        target / "trials.jsonl",
        "".join(_json(trial_document(row)) + "\n" for result in results for row in result.trials),
    )
    _write_new(
        target / "cards.jsonl",
        "".join(
            _json(item) + "\n" for result in results for item in _card_document(config, result)
        ),
    )
    _write_new(
        target / "summary.json",
        json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    _write_new(target / "summary.md", render_markdown(config, summary, config_digest=digest))
    status = _git(repo_root, "status", "--porcelain", "--", _TOOL_PATH)
    provenance = {
        "config_hash": digest,
        "tool_commit": _git(repo_root, "rev-parse", "HEAD"),
        "tool_dirty": None if status is None else bool(status),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "workers": workers,
        "started_at": started.astimezone(UTC).isoformat(),
        "finished_at": finished.astimezone(UTC).isoformat(),
        "replicate_seconds": [round(result.seconds, 3) for result in results],
    }
    _write_new(
        target / "provenance.json",
        json.dumps(provenance, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    return target


def _write_new(path: Path, text: str) -> None:
    """ファイルを排他に作って書く（既にあれば `OutputLocationError`。上書きしない）。"""
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError as error:
        raise OutputLocationError(f"{path} は既にある。上書きしない") from error


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.screening_synthetic.run",
        description="事前スクリーニングの良し悪しを人工のデータで測る（D46 §7.2。すべて人工の値）",
    )
    parser.add_argument(
        "--lines",
        type=_decimal,
        nargs="+",
        required=True,
        help="候補の線（R の順位の境。0〜1。既定値なし。このツールは線を決めない）",
    )
    parser.add_argument("--replicates", type=int, required=True, help="組と段ごとのカードの数")
    parser.add_argument("--trials-per-card", type=int, default=4)
    parser.add_argument("--permutations", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--groups",
        nargs="+",
        choices=[kind.value for kind in GroupKind],
        default=[kind.value for kind in GroupKind],
    )
    parser.add_argument(
        "--edge-levels", type=_decimal, nargs="+", default=list(DEFAULT_EDGE_LEVELS_R)
    )
    parser.add_argument(
        "--count-levels",
        nargs="+",
        choices=[level.name for level in DEFAULT_COUNT_LEVELS],
        default=[level.name for level in DEFAULT_COUNT_LEVELS],
    )
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        config = build_config(args)
        target = execute(
            config,
            repo_root=args.repo_root,
            out=args.out,
            workers=args.workers,
            progress=sys.stderr,
        )
    except (SyntheticConfigError, OutputLocationError, ValueError) as error:
        sys.stderr.write(f"止めた: {error}\n")
        return 2
    sys.stdout.write(f"{target}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
