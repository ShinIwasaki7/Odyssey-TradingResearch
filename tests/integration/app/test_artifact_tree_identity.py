"""単一の実験の保存物の全ファイルを固定値と比べる（D35 §4.3 の PR 1-1 の 1・3。付録 A の TEST-01・
TEST-02 の (A)1・SWAP-3）。

リファクタリング（D35 の段階 2・3）の前後で「書かれる保存物が同じ」ことを確かめるための守りである。
`test_mt5_run_identity.py` と同じ人工の作業場・同じ差し替えで `experiment run` を 1 回通し、
`--out` の下に書かれた**全ファイル**について、相対パスごとの内容のダイジェストの一覧を、
リポジトリに書いた期待値（`tests/golden/experiment/expected/` の JSON）と比べる。場面は 3 つ。

1. スワップを計上しない run（`test_mt5_run_identity.py` と同じ価格・区間・実験設定）。
2. スワップを計上する run（実験設定に `swap_table` を書く。人工の値の版は
   `test_policy_v6_swap_entry.py` の `write_swap_version` で作る）。場面 1 の人工の価格を 1 日前
   （木曜）へずらし、入った後の筋書き（無記録・再開・足内の競合）を 2 時間後ろへずらして、建玉が
   日替わり（NY 17:00 = 22:00 UTC）をまたぐようにした。計上の表 `SWAP_ACCRUALS` の行と、取引表の
   スワップの列の値が 0 でない run になる。
3. 幅の表を使う run（D50 第7.1節の 2 (b)。実装 PR 3 の確認ページの 2 回目の答え 仮置き 20 = B）。
   実験設定の最上位に `spread_table` を書き、費用の欄の固定の幅を外す。人工の承認済みの表の版は
   `tests/fixtures/spread_table.py` の `write_spread_version` で作る（どのマスも 0.02、入場の約定の
   分のマスだけ 0.03。値はすべて作り話）。表は研究期間（2017〜2023）だけを覆うので、場面 1 の筋書き
   をそのまま 157 週前（2023-01-20 の金曜。同じ曜日・同じ冬時間）へずらし、人工の時刻の規則の表の
   対象の期間も同じ週へ替えた。

比べ方（D35 §4.3 の PR 1-1 の 1）: parquet は列名・列の型・全行（`test_mt5_run_identity.py` の
`_trace_digest` と同じ考え方）、JSON と Markdown はバイト列（JSON の空白・字下げ・エスケープの
違いも検出する。PR 1-1 の仮置き 3 の決定）。それ以外の種類のファイルが書かれたら落とす。

期待値の取り直し: 固定値が変わったら、失敗の文に出る観測値の JSON を期待値のファイルに写す。写して
よいのは、保存物が変わることを設計で決めた変更のときだけである（D35 の段階 2・3 では写さない）。
場面 3（幅の表を使う run）の期待値は、D50 第11節の PR 4 の行が決めた評価の側の変更（仮定付きの印の
レポートの行・評価の記録の欄）で変わるときは写してよい（D50 の PR 3 の仮置き 22 = A）。そのときは
差分の種類を PR の本文と `tests/golden/README.md` の更新の記録に書き、その行に無い変化なら写さない。
3 場面の記録票 `manifest.json` と結果 `result.json`（計 6 つ）は、階層の検査の合格の記録を件数と
ハッシュ値に替えた変更（D65 の実装 PR 3。仮置き 14 = A）で写した。
D65 で写してよいのはこの 6 つだけ。

人工データだけを使う（実価格・成績は読まない。値の中身は比べず、ダイジェストと行数だけを見る）。
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import kind_of, trading_slot_of
from odyssey_fx.evaluation.adapters.fs_store import EXPERIMENT_OUTCOME_FILE
from tests.fixtures.backtest.harness import CODE_DIGEST, ENV_DIGEST
from tests.fixtures.mt5.workspace import Mt5Workspace, build_mt5_workspace
from tests.fixtures.spread_table import write_spread_version
from tests.integration.app.test_mt5_run_identity import DATA, RUN, _at, _prices
from tests.integration.app.test_policy_v6_swap_entry import write_swap_version

GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden/experiment/expected"
EXPERIMENT_DIRECTORY: Final = "runs/experiments/strategy_a_mt5_synthetic/v1"

#: 実行ごと・環境ごとに変わりうる値の扱い（D35 §4.3 の共通の規則。差し替えたもの）。
SUBSTITUTED: Final = (
    "コードの指紋 composition.code_digest → tests.fixtures.backtest.harness.CODE_DIGEST",
    "環境の指紋 composition.env_digest → tests.fixtures.backtest.harness.ENV_DIGEST",
    "uv.lock の指紋 → 作業場の固定の文面（tests.fixtures.mt5.workspace.FIXED_LOCK_TEXT）",
    "snapshot の変換コード版 → 作業場の固定値 synthetic（tests.fixtures.mt5.market.build_pending）",
    "スワップの値の版の承認の時刻 → 固定の文字列（write_swap_version）",
    "幅の表の版の承認の時刻 → 固定の文字列（write_spread_version）",
)
#: 比べる対象から外したもの（D35 §4.3 の共通の規則。外したものを列挙する）。
EXCLUDED: Final = (
    "標準出力と標準エラー（保存物ではない。作業場の一時ディレクトリの絶対パスを含む）",
    "parquet のバイト列（圧縮の設定とライブラリの版で変わりうる。列名・列の型・全行は比べる）",
)

#: 場面 2 の日（木曜）。場面 1 の金曜の 1 日前。
SWAP_DAY: Final = date(2026, 1, 22)
_ONE_DAY: Final = timedelta(days=1)
_LATER: Final = timedelta(hours=2)
#: 場面 1 の筋書きのうち、入った後の分（無記録と再開・足内の競合）。場面 2 では 2 時間後ろへずらす。
_AFTER_ENTRY: Final = _at("20:00")
PLAIN_UNRECORDED: Final = (
    Interval(start=_at("20:34"), end=_at("20:36")),
    Interval(start=_at("20:50"), end=_at("20:53")),
)


@dataclass(frozen=True)
class _Scenario:
    name: str
    data: Interval
    run: Interval
    unrecorded: tuple[Interval, ...]
    prices: Mapping[UtcTime, tuple[str, str, str, str]]
    swap: bool
    table: bool = False
    rule_coverage: tuple[str, str] | None = None


def _shifted(moment: UtcTime) -> UtcTime:
    """場面 2 の時刻: 1 日前へずらし、入った後の分はさらに 2 時間後ろへずらす。"""
    earlier = moment - _ONE_DAY
    return earlier + _LATER if moment > _AFTER_ENTRY else earlier


def _swap_scenario() -> _Scenario:
    prices = {_shifted(moment): values for moment, values in _prices().items()}
    unrecorded = tuple(
        Interval(start=_shifted(item.start), end=_shifted(item.end)) for item in PLAIN_UNRECORDED
    )
    start = RUN.start - _ONE_DAY
    return _Scenario(
        name="swap",
        data=Interval(start=DATA.start - _ONE_DAY, end=DATA.end),
        run=Interval(start=start, end=start + timedelta(hours=3)),
        unrecorded=unrecorded,
        prices=prices,
        swap=True,
    )


#: 場面 3 のずらし（157 週前。2026-01-23 の金曜 → 2023-01-20 の金曜）。
TABLE_SHIFT: Final = timedelta(weeks=157)


def _table_scenario() -> _Scenario:
    prices = {moment - TABLE_SHIFT: values for moment, values in _prices().items()}
    unrecorded = tuple(
        Interval(start=item.start - TABLE_SHIFT, end=item.end - TABLE_SHIFT)
        for item in PLAIN_UNRECORDED
    )
    return _Scenario(
        name="table",
        data=Interval(start=DATA.start - TABLE_SHIFT, end=DATA.end - TABLE_SHIFT),
        run=Interval(start=RUN.start - TABLE_SHIFT, end=RUN.end - TABLE_SHIFT),
        unrecorded=unrecorded,
        prices=prices,
        swap=False,
        table=True,
        rule_coverage=("2022-12-25", "2023-02-05"),
    )


PLAIN: Final = _Scenario(
    name="plain", data=DATA, run=RUN, unrecorded=PLAIN_UNRECORDED, prices=_prices(), swap=False
)
SWAP: Final = _swap_scenario()
TABLE: Final = _table_scenario()
#: 場面 3 の入場の約定の分（場面 1 の 20:00 を 157 週前へ）。この分のマスだけ幅を広くする。
TABLE_ENTRY: Final = _AFTER_ENTRY - TABLE_SHIFT


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_digest(path: Path) -> str:
    """1 ファイルの内容のダイジェスト（モジュールの説明の「比べ方」）。"""
    if path.suffix == ".parquet":
        frame = pl.read_parquet(path)
        payload = {
            "columns": frame.columns,
            "dtypes": [str(dtype) for dtype in frame.dtypes],
            "rows": frame.rows(),
        }
        return _sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))
    if path.suffix in (".json", ".md"):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    raise AssertionError(f"比べ方の決まっていない種類のファイルが書かれた: {path}")


def artifact_tree(root: Path) -> dict[str, str]:
    """`root` の下の全ファイルの、相対パス（POSIX 区切り）から内容のダイジェストへの対応。"""
    return {
        path.relative_to(root).as_posix(): file_digest(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _files_with_times(root: Path) -> dict[str, int]:
    return {
        path.relative_to(root).as_posix(): path.stat().st_mtime_ns
        for path in root.rglob("*")
        if path.is_file()
    }


@dataclass(frozen=True)
class _Ran:
    artifacts: Path
    outcome: dict[str, object]
    workspace_before: dict[str, int]
    workspace_after: dict[str, int]

    @property
    def run_directory(self) -> Path:
        return self.artifacts / "runs" / str(self.outcome["run_id"])


def _run(scenario: _Scenario, root: Path) -> _Ran:
    """作業場を作り、コードと環境の指紋を固定して `experiment run` を 1 回通す。"""
    workspace: Mt5Workspace = build_mt5_workspace(
        root / "workspace",
        data=scenario.data,
        run=scenario.run,
        unrecorded=scenario.unrecorded,
        prices=scenario.prices,
        rule_coverage=scenario.rule_coverage,
    )
    if scenario.table:
        # 保存先は既定（`--snapshots` の親の下の `spread_tables`）。値はすべて作り話。
        entry = trading_slot_of(TABLE_ENTRY)
        kind = kind_of("3", entry)
        assert kind is not None
        table_ref = write_spread_version(
            workspace.repo / "data/spread_tables", values={(kind, entry.slot): "0.03"}
        )
        text = workspace.experiment.read_text(encoding="utf-8")
        fixed = '  spread_offset: "0.02"\n'
        assert text.count(fixed) == 1
        workspace.experiment.write_text(
            text.replace(fixed, "")
            + "\nspread_table:\n"
            + f'  version_id: "{table_ref.version_id}"\n'
            + f'  research_part_digest: "{table_ref.research_part_digest}"\n',
            encoding="utf-8",
        )
    if scenario.swap:
        # 保存先は既定（`--snapshots` の親の下の `swap_tables`）。値はすべて 1（人工）。
        tables = workspace.repo / "data/swap_tables"
        ref = write_swap_version(tables, SWAP_DAY - timedelta(days=7), SWAP_DAY + timedelta(days=7))
        workspace.experiment.write_text(
            workspace.experiment.read_text(encoding="utf-8")
            + "\nswap_table:\n"
            + f'  version_id: "{ref.version_id}"\n'
            + f'  research_part_digest: "{ref.research_part_digest}"\n',
            encoding="utf-8",
        )
    artifacts = root / "artifacts"
    before = _files_with_times(workspace.repo)
    patch = pytest.MonkeyPatch()
    patch.setattr(composition, "code_digest", lambda: CODE_DIGEST)
    patch.setattr(composition, "env_digest", lambda: ENV_DIGEST)
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = main(workspace.run_argv(artifacts))
    finally:
        patch.undo()
    assert code == 0, out.getvalue() + err.getvalue()
    outcome: dict[str, object] = json.loads(
        (artifacts / EXPERIMENT_DIRECTORY / EXPERIMENT_OUTCOME_FILE).read_text(encoding="utf-8")
    )
    return _Ran(
        artifacts=artifacts,
        outcome=outcome,
        workspace_before=before,
        workspace_after=_files_with_times(workspace.repo),
    )


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(PLAIN, tmp_path_factory.mktemp("artifact-tree-plain"))


@pytest.fixture(scope="module")
def swap(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(SWAP, tmp_path_factory.mktemp("artifact-tree-swap"))


@pytest.fixture(scope="module")
def table(tmp_path_factory: pytest.TempPathFactory) -> _Ran:
    return _run(TABLE, tmp_path_factory.mktemp("artifact-tree-table"))


def _expected(name: str) -> dict[str, str]:
    loaded: dict[str, str] = json.loads(
        (GOLDEN / f"artifact_tree_{name}.json").read_text(encoding="utf-8")
    )
    return loaded


def _assert_tree(ran: _Ran, name: str) -> None:
    observed = artifact_tree(ran.artifacts)
    expected = _expected(name)
    if observed == expected:
        return
    lines = [f"保存物の全ファイルが期待値（artifact_tree_{name}.json）と違う:"]
    lines += [f"  無くなった: {path}" for path in sorted(expected.keys() - observed.keys())]
    lines += [f"  増えた: {path}" for path in sorted(observed.keys() - expected.keys())]
    lines += [
        f"  中身が違う: {path}"
        for path in sorted(expected.keys() & observed.keys())
        if expected[path] != observed[path]
    ]
    lines.append("観測値:")
    lines.append(json.dumps(observed, ensure_ascii=False, indent=2, sort_keys=True))
    pytest.fail("\n".join(lines))


# --- 場面 1: スワップを計上しない run -------------------------------------------------------------


def test_the_plain_run_writes_the_same_files_as_the_golden(plain: _Ran) -> None:
    _assert_tree(plain, "plain")


def test_the_plain_run_is_the_run_of_the_identity_test(plain: _Ran) -> None:
    """場面 1 は `test_mt5_run_identity.py` と同じ run である（識別子が同じ）。"""
    from tests.integration.app.test_mt5_run_identity import EXPECTED_RUN_ID

    assert plain.outcome["run_id"] == EXPECTED_RUN_ID
    assert not (plain.run_directory / "SWAP_ACCRUALS.parquet").exists()


# --- 場面 2: スワップを計上する run ---------------------------------------------------------------


def test_the_swap_run_writes_the_same_files_as_the_golden(swap: _Ran) -> None:
    _assert_tree(swap, "swap")


def test_the_swap_run_accrues_a_swap_on_a_closed_trade(swap: _Ran) -> None:
    """確認の対象が空でないこと（計上の行があり、取引表のスワップの付与の回数が 0 でない）。"""
    run_directory = swap.run_directory
    manifest = json.loads((run_directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["swap_modeled"] is True
    assert pl.read_parquet(run_directory / "SWAP_ACCRUALS.parquet").height > 0
    (trades,) = run_directory.glob("eval/*/TRADES.parquet")
    counts = pl.read_parquet(trades)["swap_accrual_count"].to_list()
    assert counts and all(count > 0 for count in counts)
    # 場面 1 の筋書き（足内の競合・無記録の後の再開）も通っている。
    assert pl.read_parquet(run_directory / "INTRABAR_RESOLUTIONS.parquet").height > 0
    assert pl.read_parquet(run_directory / "RESUMPTIONS.parquet").height > 0


# --- 場面 3: 幅の表を使う run --------------------------------------------------------------------


def test_the_table_run_writes_the_same_files_as_the_golden(table: _Ran) -> None:
    _assert_tree(table, "table")


def test_the_table_run_prices_with_the_table(table: _Ran) -> None:
    """確認の対象が空でないこと（run の設定に表の版の参照があり、表で幅を付けた約定がある）。"""
    run_directory = table.run_directory
    manifest_text = (run_directory / "manifest.json").read_text(encoding="utf-8")
    assert "spread_table_ref" in manifest_text
    result = json.loads((run_directory / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "COMPLETED"
    assert result["spread_table_fill_count"] > 0
    # 場面 1 の筋書き（足内の競合・無記録の後の再開）も通っている。
    assert pl.read_parquet(run_directory / "INTRABAR_RESOLUTIONS.parquet").height > 0
    assert pl.read_parquet(run_directory / "RESUMPTIONS.parquet").height > 0


# --- すべての場面に共通 --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["plain", "swap", "table"])
def test_the_fingerprints_are_the_substituted_values(
    name: str, request: pytest.FixtureRequest
) -> None:
    """差し替えが保存物に効いている（固定値が `src/` の変更に左右されない前提）。"""
    ran: _Ran = request.getfixturevalue(name)
    assert ran.outcome["code_digest"] == CODE_DIGEST.digest.hex
    assert ran.outcome["env_digest"] == ENV_DIGEST.digest.hex


@pytest.mark.parametrize("name", ["plain", "swap", "table"])
def test_the_run_writes_nothing_outside_the_out_directory(
    name: str, request: pytest.FixtureRequest
) -> None:
    """保存物は `--out` の下だけにある（作業場のファイルを足さず、書き換えない）。"""
    ran: _Ran = request.getfixturevalue(name)
    assert ran.workspace_after == ran.workspace_before
