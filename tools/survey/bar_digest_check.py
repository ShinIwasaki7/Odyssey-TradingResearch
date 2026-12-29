"""研究期間の 1 分足の中身が、保存データの記録と同じかを確かめるだけのツール（D50 第5.5節）。

研究期間の幅の表を作る実行（D50 の実装 PR 5）の前と後に 1 回ずつ、人間の go の後に実行する
（人間の答え 2 = A。原文は D50 付録 AD）。幅の表のツール（``tools/survey/spread_table.py``）は、
読む 1 分足の中身を記録と照らさないので、その外側で照らす。表のツールは変えない。

- **読む物**: 表のツールが読むのと同じ、8 通貨の研究用 snapshot の 1 分足（bid・研究履歴）の
  partition を 1 個ずつ。通貨と snapshot の一覧・partition の選び方・守りは、表のツールの物を
  そのまま呼ぶ。終わりが 2024-01-01T00:00Z より後の partition と、研究履歴でない区分は、
  partition のファイルを開く前に止める（ADR-0037）。
- **照らし方**: 足から内容ダイジェストを計算し直し、足数・区間・ダイジェストを manifest の記録と
  比べる（バックテストの読み込みと承認が使う ``require_matching_partition_content``）。
- **出す物**: ツールのコミット、未コミットの直しの有無、snapshot の保存先と識別子、通貨ごとの合否、
  照らしたファイルの数だけ。**値は出さない**: ダイジェストの計算には価格とスプレッドの列も読むので、
  読む途中の例外の文（値を含みうる）は出さず、例外の型の名前だけを出す。読んでいる間に外部の部品が
  標準出力・標準エラーに直接書く文も捨てる（``_silenced``）。
- **終了コード**: 8 通貨すべてが記録と同じなら 0、1 つでも違う・読めない・止めたなら 1（引数の
  誤りは 2）。途中で外れても、残りの通貨を確かめてから終わる。外れた後にどうするかは人間に問う。

ファイルは書かない。ネットにつながない。

実行（worktree のルートディレクトリで。人間の go の後だけ）::

    nice -n 10 uv run --frozen python -m tools.survey.bar_digest_check \\
        --snapshots <snapshot のルートディレクトリ>
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import polars as pl

from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.quality_access_log import require_partition_read_allowed
from odyssey_fx.marketdata.application.snapshot_access import require_matching_partition_content
from odyssey_fx.marketdata.domain.errors import HoldoutAccessViolation, PartitionContentMismatch
from tools.survey import spread_table as st
from tools.survey import tick_time_table as tt

__all__ = ["PairCheck", "check_pair", "main"]

REPO_ROOT: Final = Path(__file__).resolve().parents[2]

#: 読む途中の失敗（polars の内部の停止は ``Exception`` の下に無い）。
_FAILURES: Final = (Exception, pl.exceptions.PanicException)


@dataclass(frozen=True, slots=True)
class PairCheck:
    """1 通貨の合否（値を持たない）。``problem`` が ``None`` なら記録と同じ。"""

    pair: str
    snapshot_id: str
    #: 中身を記録と照らし終えたか（違った場合も真。読めない・止めた場合は偽）。
    compared: bool
    problem: str | None
    #: snapshot のルートディレクトリからの partition のファイルのパス（選ぶ前に止まれば ``None``）。
    file: str | None


@contextmanager
def _silenced() -> Iterator[None]:
    """この間に標準出力・標準エラーへ書かれた物を、すべて捨てる。

    外部の部品（polars の Rust のコードなど）は、``sys.stderr`` を通さずに書くことがあるので、
    ``sys`` の 2 つのほかに、ファイル記述子 1 と 2 の行き先も替える。途中でプロセスごと落ちても、
    文は端末に出ない。
    """
    streams = (sys.stdout, sys.stderr)
    for stream in streams:
        stream.flush()
    saved = [(fd, os.dup(fd)) for fd in (1, 2)]
    try:
        with (
            open(os.devnull, "w", encoding="utf-8") as sink,
            redirect_stdout(sink),
            redirect_stderr(sink),
        ):
            for fd, _copy in saved:
                os.dup2(sink.fileno(), fd)
            yield
    finally:
        # 前からの書き口を直接持つ物（ログなど）がためた文も、行き先を戻す前に捨てる。
        for stream in streams:
            stream.flush()
        for fd, copy in saved:
            os.dup2(copy, fd)
            os.close(copy)


def check_pair(store: ParquetSnapshotStore, pair: str, mt5_table_sha256: str) -> PairCheck:
    """1 通貨の 1 分足の partition を記録と照らす。例外を外に出さない（文に値が入りうるため）。"""
    snapshot_id = st.MT5_SNAPSHOTS[pair]

    def failed(problem: str, file: str | None = None, *, compared: bool = False) -> PairCheck:
        return PairCheck(pair, snapshot_id, compared, problem, file)

    # ここから partition のファイルを開くまでの検査は、表のツールの読む口
    # （``spread_table.snapshot_bar_reader``）と同じ物を同じ順で行う。
    try:
        manifest = store.open_readable(snapshot_id).manifest
        mt5 = manifest.conversion.mt5
        if (
            mt5 is None
            or mt5.time_rule_table.variant.value != "standard"
            or mt5.time_rule_table.sha256 != mt5_table_sha256
        ):
            return failed("承認済みの MT5 の時刻の表の標準の組ではないので、開く前に止めた")
        record = st._minute_record(manifest, pair)
        tt.require_research_partition(record)
        require_partition_read_allowed(record.partition_id, None, snapshot_id)
        path = store.partition_file(snapshot_id, record.partition_id)
        file = str(path.relative_to(store.root.resolve()))
    except (st.ScanRefused, HoldoutAccessViolation) as error:
        return failed(
            "研究期間の 1 分足の partition をちょうど 1 個に決められないか、読んでよい期間・区分の"
            f"外なので、開く前に止めた（{type(error).__name__}）"
        )
    except _FAILURES as error:
        return failed(f"snapshot の記録が読めない（{type(error).__name__}）")
    try:
        bars = store.read_partition(snapshot_id, record.partition_id)
    except _FAILURES as error:
        return failed(f"1 分足のファイルが読めない（{type(error).__name__}）", file)
    try:
        require_matching_partition_content(manifest, record.partition_id, bars)
    except PartitionContentMismatch:
        return failed("1 分足の中身が記録と違う", file, compared=True)
    except _FAILURES as error:
        return failed(f"1 分足を照らせない（{type(error).__name__}）", file)
    return PairCheck(pair, snapshot_id, True, None, file)


def _line(result: PairCheck) -> str:
    if result.problem is None:
        return f"{result.pair}: 合格（snapshot {result.snapshot_id}）"
    where = f"snapshot {result.snapshot_id}" if result.file is None else result.file
    return f"{result.pair}: 不合格 — {result.problem}（{where}）"


def _run(snapshots_root: Path, log: Callable[[str], None]) -> bool:
    clue = st.built_from(REPO_ROOT)
    mt5_table = load_time_rule_table(REPO_ROOT / tt.MT5_TABLE, REPO_ROOT / tt.MT5_APPROVED)
    log(f"ツールのコミット: {clue['git_commit']}")
    log(f"未コミットの直し: {'あり' if clue['uncommitted_changes'] else 'なし'}")
    log(f"snapshot の保存先: {snapshots_root.resolve()}")
    store = ParquetSnapshotStore(root=snapshots_root)
    results: list[PairCheck] = []
    for pair in st.PAIRS:
        with _silenced():
            result = check_pair(store, pair, mt5_table.sha256)
        results.append(result)
        log(_line(results[-1]))
    passed = sum(1 for r in results if r.problem is None)
    log(f"照らしたファイル: {len(results)} 個のうち {sum(r.compared for r in results)} 個")
    ok = passed == len(results)
    log(
        f"結果: {'合格' if ok else '不合格'}（{len(results)} 通貨のうち {passed} 通貨が記録と同じ）"
    )
    return ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("--snapshots", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        ok = _run(args.snapshots, lambda text: print(text, flush=True))
    except _FAILURES as error:
        print(f"結果: 不合格（1 分足を読む前の準備で止まった: {type(error).__name__}）", flush=True)
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
