"""探索の実験の保存物と報告の全文を固定値と比べる（D35 §4.3 の PR 1-2。付録 A の TEST-02 の
(A)2・SWAP-4）。

リファクタリング（D35 の段階 2・3）の前後で「探索の実験が書く保存物と報告が同じ」ことを確かめる
ための守りである。T02 の人工データの作業場（`tests/fixtures/acceptance/t02_workspace.py`）で
`experiment run` を通し、場面ごとに次の 3 つを、リポジトリに書いた期待値
（`tests/golden/search/expected/`）と比べる。

- 実験の版のディレクトリ（`runs/experiments/<名前>/v1/`）の**全ファイル**の、相対パスごとの内容の
  ダイジェストの一覧（`search_<場面>.json` の `files`）。
- 試行台帳（`research/trial_ledger.jsonl`。前の行のハッシュを持つ鎖）のバイト列のダイジェスト
  （同じファイルの `trial_ledger`。場面ごとに空の台帳から始める）。
- 探索の報告 `report.md` の全文（`search_<場面>_report.md`。バイト列で比べる）。

場面は設計書の 6 つ（場面の名前は `SCENES` の鍵）:

1. `v3`: 研究ポリシーの版 3（機構の確認）の探索。何も無い成果物の基点から走らせる。
2. `v4`: 版 4（前提の記録と比較の前提が通貨ごとの形。試行数の上限 3）の探索。
3. `v5`: 版 5（共通基準の判定。損失の側の判定の 3 群と局面を持つ形）の探索。
4. `v6_swap`: 版 6 のスワップを計上する探索（手数料 0・実験設定に `swap_table`。人工の値の版）。
   あわせて `v6_swap_mixed`: その成果物の写しで、標準の組の fold 0 の検証区間の run の取引表から
   スワップの 3 列を外し（計上しない run の取引表と同じ形）、`experiment report` で報告を作り直す。
   計上する run と計上しない run が混ざるときの合計の注記の文（SWAP-4）を固定する。
5. 失敗した探索: `rejected`（事前検査で止めた。試行数の上限 3 の版 4 に 4 試行。終了コード 3）
   と `post_run_failed`（事後検査に合格でない単位がある。評価の規則の照合を合格でなくする。
   終了コード 4）。
6. `interrupted`: 途中で止めた探索（標準の組の fold 1 の選定区間の最初の単位の開始記録を書いた
   直後に、処理が例外で止まる）。止まった後の版のディレクトリに `experiment report` で報告を書く。

時間を抑えるため、試行は 1 軸 × 2 値（2 試行。`rejected` だけ 2 軸 × 2 値の 4 試行）にし、
`v3` だけが run を計算する。`v4`・`v5`・失敗・途中停止は `v3` が作った run と評価の成果物を写した
基点から走らせる（同じ設定の単位は既存の run を再利用する。D07 §19.6。試行記録の `run_reused` は
真になる）。
`v6_swap` は計上する run が別の識別子なので、何も無い基点から走らせる。

比べ方（PR 1-1 の `test_artifact_tree_identity.py` と同じ考え方）: parquet は列名・列の型・全行、
JSON は `JSON_AS_BYTES` で切り替える（既定は読んで項目の並びのまま書き直した文。PR 1-1 の仮置き 3
が決まったら合わせる）、Markdown と実行の印（`execution.lock`）はバイト列。それ以外の種類のファイル
が書かれたら落とす。

期待値の取り直し: 固定値が変わったら、失敗の文に出る観測値を期待値のファイルに写す。写してよいのは、
保存物か報告が変わることを設計で決めた変更のときだけである（D35 の段階 2・3 では写さない）。

人工データだけを使う（実価格・成績は読まない）。報告の全文には人工データの結果の数値が入るが、
試験は値の意味を見ず、全文の一致だけを見る。
"""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import secrets
import shutil
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

import polars as pl
import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_LOCK_PATH,
    FileSystemExperimentStore,
    evaluation_directory,
    read_unit_records,
)
from odyssey_fx.evaluation.application import run_experiment
from odyssey_fx.evaluation.application.manifest import TRADE_SWAP_COLUMNS, RunEvaluationId
from odyssey_fx.evaluation.domain import research_policy
from odyssey_fx.evaluation.domain.research_policy import PolicyCheckResult
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialStartRecord, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.acceptance.t02_workspace import (
    T02Workspace,
    build_workspace,
    install_candidate,
)
from tests.fixtures.backtest.harness import CODE_DIGEST, ENV_DIGEST, LOCK_DIGEST
from tests.fixtures.evaluation.research_policies import (
    TEST_BASIS_V4,
    TEST_COMPARISON_BASIS_V6,
    TEST_SWAP_RESEARCH_PART_DIGEST,
    TEST_SWAP_VERSION_ID,
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import (
    TWO_FOLD_SPLIT,
    install_policy_v3,
    write_search_experiment,
)
from tests.integration.app.test_policy_v6_swap_entry import write_swap_version

GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden/search/expected"

#: JSON の比べ方（モジュールの説明）。True = バイト列。False = 読んで項目の並びのまま詰めて
#: 書き直した文（空白・字下げ・エスケープの形だけを除く。項目の並び順と値は比べる）。切り替えたら
#: 期待値の `files` を取り直す（JSON のファイルのダイジェストだけが変わる）。
JSON_AS_BYTES: Final = False

#: 実行ごと・環境ごとに変わりうる値の扱い（D35 §4.3 の共通の規則。差し替えたもの）。
SUBSTITUTED: Final = (
    "コードの指紋 composition.code_digest → tests.fixtures.backtest.harness.CODE_DIGEST",
    "環境の指紋 composition.env_digest → tests.fixtures.backtest.harness.ENV_DIGEST",
    "uv.lock の指紋 composition.lock_digest → tests.fixtures.backtest.harness.LOCK_DIGEST",
    "snapshot の変換コード版 composition.code_version → FIXED_CODE_VERSION（作業場の受入れの間）",
    "試行台帳の実行の連番 secrets.token_hex → 固定の文字列（台帳の行の execution_nonce）",
    "スワップの値の版の承認の時刻 → 固定の文字列（write_swap_version）",
)
#: 比べる対象から外したもの（D35 §4.3 の共通の規則。外したものを列挙する）。
EXCLUDED: Final = (
    "標準出力と標準エラー（保存物ではない。成果物の基点の一時ディレクトリの絶対パスを含む）",
    "run と評価の成果物 runs/<run_id>/（設計書の PR 1-2 の対象は版のディレクトリ。run の全ファイル"
    "の固定は単一の実験の場面（PR 1-1）が持つ）",
    "試行台帳のロック research/trial_ledger.lock（実行の後に消える。時刻・ホスト名・PID を持つ）",
    "parquet のバイト列（圧縮の設定とライブラリの版で変わりうる。列名・列の型・全行は比べる）",
    "JSON の空白・字下げ・エスケープの形（JSON_AS_BYTES が偽のとき。項目の並び順と値は比べる）",
)

#: 作業場の snapshot の変換コード版の固定値（人工の値。`test_policy_v6_swap_entry.py` の PV6-5 と
#: 同じ考え方。snapshot の識別子は変換コード版を含むので、固定しないとどのコード変更でも変わる）。
FIXED_CODE_VERSION: Final = "c" * 64
#: 試行台帳の実行の連番の固定値の 1 バイト分（`secrets.token_hex(n)` は 2n 文字を返す）。
FIXED_NONCE_BYTE: Final = "ab"

#: 1 軸 × 2 値（2 試行。15分足 EMA の期間。どちらもコンパイルが通る）。
AXES_ONE: Final = "    - {instance: m15_ema, parameter: period, values: [10, 20]}"
#: 2 軸 × 2 値（4 試行。`rejected` だけが使う。試行数の上限 3 の版 4 の事前検査で止まる）。
AXES_TWO: Final = AXES_ONE + "\n    - {instance: stop_level, parameter: lookback, values: [10, 20]}"

_LEDGER: Final = Path("research/trial_ledger.jsonl")
_SWAP_TABLES: Final = "data/swap_tables"
_COMMISSION: Final = 'commission_per_unit: "0.001"'
#: 途中停止の場面で、開始記録を書いた直後に止まる単位（標準の組の fold 1 の選定区間の試行 0）。
STOP_AT: Final = TrialUnitKey(
    variant=Variant.STANDARD, fold_index=1, phase=TrialPhase.TRAIN, trial_index=0
)


@dataclass(frozen=True)
class _Scene:
    """場面の定義（実験の名前・研究ポリシーの版・試行の軸・`experiment run` の終了コード）。"""

    policy_version: int
    axes: str
    trials: int
    code: int | None  # None = 処理が例外で止まる（途中停止）
    seeded: bool  # `v3` の run と評価の成果物を写した基点から走らせるか


SCENES: Final[Mapping[str, _Scene]] = {
    "v3": _Scene(3, AXES_ONE, 2, 0, seeded=False),
    "v4": _Scene(4, AXES_ONE, 2, 0, seeded=True),
    "v5": _Scene(5, AXES_ONE, 2, 0, seeded=True),
    "v6_swap": _Scene(6, AXES_ONE, 2, 0, seeded=False),
    "rejected": _Scene(4, AXES_TWO, 4, 3, seeded=False),
    "post_run_failed": _Scene(3, AXES_ONE, 2, 4, seeded=True),
    "interrupted": _Scene(3, AXES_ONE, 2, None, seeded=True),
}
#: 固定する場面の名前（`SCENES` に、報告を作り直す `v6_swap_mixed` を足したもの）。
FIXED: Final = (*SCENES, "v6_swap_mixed")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    """1 ファイルの内容のダイジェスト（モジュールの説明の「比べ方」）。"""
    if path.suffix == ".parquet":
        frame = pl.read_parquet(path)
        payload = {
            "columns": frame.columns,
            "dtypes": [str(dtype) for dtype in frame.dtypes],
            "rows": frame.rows(),
        }
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return _sha256(text.encode("utf-8"))
    if path.suffix == ".json" and not JSON_AS_BYTES:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return _sha256(json.dumps(loaded, ensure_ascii=False, separators=(",", ":")).encode())
    if path.suffix in {".json", ".md", ".lock"}:
        return _sha256(path.read_bytes())
    raise AssertionError(f"比べ方の決まっていない種類のファイルが書かれた: {path}")


def artifact_tree(root: Path) -> dict[str, str]:
    """`root` の下の全ファイルの、相対パス（POSIX 区切り）から内容のダイジェストへの対応。"""
    return {
        path.relative_to(root).as_posix(): file_digest(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# --- 作業場と場面の実行 ----------------------------------------------------------------------


def _workspace(root: Path) -> T02Workspace:
    """T02 の作業場に、試験用の研究ポリシーの版 3〜6 と人工の値の版を足したもの。

    版 5・6 は用途が共通基準の判定で、前提の記録の snapshot を作業場の 2 つの snapshot にする
    （`test_policy_v6_swap_entry.build_setup` と同じ形）。版 6 の比較の前提の `swap` は作業場の
    置き場に書いた人工の値の版を指す。
    """
    patch = pytest.MonkeyPatch()
    patch.setattr(composition, "code_version", lambda: FIXED_CODE_VERSION)
    try:
        built = build_workspace(root / "workspace")
        candidate = install_candidate(built, root / "candidate")
    finally:
        patch.undo()
    install_policy_v3(built.repo)
    install_policy_v3(built.repo, version=4, trials=3)
    ref = write_swap_version(built.repo / _SWAP_TABLES, date(2014, 12, 1), date(2015, 2, 28))
    basis = TEST_BASIS_V4.replace("1" * 64, built.snapshot_id).replace("2" * 64, candidate)
    common = {"split": TWO_FOLD_SPLIT, "purpose": "  purpose: STANDARD", "basis": basis}
    write_policy(built.repo, "research_policy", 5, policy_v3_text(version=5, replace=dict(common)))
    append_registry_entry(built.repo, "research_policy", 5)
    comparison = TEST_COMPARISON_BASIS_V6.replace(TEST_SWAP_VERSION_ID, ref.version_id).replace(
        TEST_SWAP_RESEARCH_PART_DIGEST, ref.research_part_digest
    )
    v6 = policy_v3_text(version=6, replace={**common, "comparison_basis": comparison})
    write_policy(built.repo, "research_policy", 6, v6)
    append_registry_entry(built.repo, "research_policy", 6)
    swap = (
        f'\nswap_table:\n  version_id: "{ref.version_id}"\n'
        f'  research_part_digest: "{ref.research_part_digest}"\n'
    )
    for name, scene in SCENES.items():
        path = write_search_experiment(
            built.repo,
            f"{name}.yaml",
            experiment_id=name,
            axes=scene.axes,
            max_trials=scene.trials,
            policy_version=scene.policy_version,
        )
        if scene.policy_version == 6:
            text = path.read_text(encoding="utf-8")
            assert text.count(_COMMISSION) == 1
            path.write_text(
                text.replace(_COMMISSION, 'commission_per_unit: "0"') + swap, encoding="utf-8"
            )
    (built.repo / _LEDGER).parent.mkdir(parents=True, exist_ok=True)
    return built


def _cli(argv: list[str]) -> int:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    assert isinstance(code, int), out.getvalue() + err.getvalue()
    return code


def _experiment_run(workspace: T02Workspace, name: str, out: Path) -> int:
    return _cli(
        [
            "experiment",
            "run",
            "--experiment",
            str(workspace.repo / "configs/experiments" / f"{name}.yaml"),
            "--snapshots",
            str(workspace.repo / "data/snapshots"),
            "--out",
            str(out),
            "--repo-root",
            str(workspace.repo),
        ]
    )


def _experiment_report(workspace: T02Workspace, directory: Path) -> int:
    return _cli(
        [
            "experiment",
            "report",
            "--experiment-dir",
            str(directory),
            "--repo-root",
            str(workspace.repo),
        ]
    )


def _version(out: Path, name: str) -> Path:
    return out / "runs" / "experiments" / name / "v1"


def _seed(source: Path, out: Path) -> None:
    """`source` の run と評価の成果物だけを `out` に写す（実験の記録は写さない）。"""
    (out / "runs").mkdir(parents=True)
    for entry in sorted((source / "runs").iterdir()):
        if entry.name != "experiments":
            shutil.copytree(entry, out / "runs" / entry.name)


class _Stopped(RuntimeError):
    """途中停止の場面で、処理が止まったことを表す例外。"""


class _StoppingStore(FileSystemExperimentStore):
    """`STOP_AT` の開始記録を書いた直後に止まる保存役（処理が途中で落ちた形）。"""

    def write_trial_start(self, record: TrialStartRecord) -> None:
        super().write_trial_start(record)
        if record.unit == STOP_AT:
            raise _Stopped("the process stopped after the start record of the stop unit")


def _failing_rule(expected: int, observed: int) -> PolicyCheckResult:
    """評価の規則の照合を、観測した版を 1 つずらして合格でなくする（事後検査の失敗）。"""
    return research_policy.check_evaluation_rule(expected, observed + 1)


@dataclass(frozen=True)
class _Observed:
    directory: Path
    files: dict[str, str]
    ledger: bytes
    report: bytes

    def golden(self) -> dict[str, object]:
        return {"trial_ledger": _sha256(self.ledger), "files": self.files}


def _observe(workspace: T02Workspace, directory: Path) -> _Observed:
    return _Observed(
        directory=directory,
        files=artifact_tree(directory),
        ledger=(workspace.repo / _LEDGER).read_bytes(),
        report=(directory / "report.md").read_bytes(),
    )


def _reset_ledger(workspace: T02Workspace) -> None:
    (workspace.repo / _LEDGER).write_bytes(b"")
    (workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)


def _mixed(workspace: T02Workspace, v6_out: Path, root: Path) -> _Observed:
    """`v6_swap` の写しで、標準の組の fold 0 の検証区間の run を計上しない run の形にして
    報告を作り直す（モジュールの説明の場面 4）。"""
    out = root / "v6_swap_mixed"
    shutil.copytree(v6_out, out)
    directory = _version(out, "v6_swap")
    (directory / "report.md").unlink()
    records = read_unit_records(directory, Variant.STANDARD)[1]
    (record,) = (
        item
        for key, item in records.items()
        if key.fold_index == 0 and key.phase is TrialPhase.VALIDATION
    )
    trades = (
        evaluation_directory(out, record.run_id, RunEvaluationId(record.run_evaluation_id))
        / "TRADES.parquet"
    )
    frame = pl.read_parquet(trades)
    assert set(TRADE_SWAP_COLUMNS) <= set(frame.columns)
    frame.drop(TRADE_SWAP_COLUMNS).write_parquet(trades)
    assert _experiment_report(workspace, directory) == 0
    return _observe(workspace, directory)


def _observe_all(root: Path) -> dict[str, _Observed]:
    """作業場を作り、全場面を決まった順に通して観測する（場面ごとに空の試行台帳から始める）。"""
    workspace = _workspace(root)
    observed: dict[str, _Observed] = {}
    outs: dict[str, Path] = {}
    patch = pytest.MonkeyPatch()
    patch.setattr(composition, "code_digest", lambda: CODE_DIGEST)
    patch.setattr(composition, "env_digest", lambda: ENV_DIGEST)
    patch.setattr(composition, "lock_digest", lambda repo_root: LOCK_DIGEST)
    patch.setattr(secrets, "token_hex", lambda size: FIXED_NONCE_BYTE * size)
    try:
        for name, scene in SCENES.items():
            _reset_ledger(workspace)
            out = outs[name] = root / "out" / name
            if scene.seeded:
                _seed(outs["v3"], out)
            directory = _version(out, name)
            with pytest.MonkeyPatch.context() as local:
                if name == "post_run_failed":
                    local.setattr(run_experiment, "check_evaluation_rule", _failing_rule)
                if name == "interrupted":
                    local.setattr(composition, "FileSystemExperimentStore", _StoppingStore)
                    with pytest.raises(_Stopped):
                        _experiment_run(workspace, name, out)
                else:
                    assert _experiment_run(workspace, name, out) == scene.code, name
            if name == "interrupted":
                (workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)
                assert not (directory / "report.md").exists()
                assert _experiment_report(workspace, directory) == 0
            observed[name] = _observe(workspace, directory)
            if name == "v6_swap":
                observed["v6_swap_mixed"] = _mixed(workspace, out, root)
    finally:
        patch.undo()
        _reset_ledger(workspace)
    return observed


@pytest.fixture(scope="module")
def observed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, _Observed]:
    return _observe_all(tmp_path_factory.mktemp("search-artifacts"))


# --- 期待値との比較 -------------------------------------------------------------------------


def _expected_tree(name: str) -> dict[str, object]:
    loaded: dict[str, object] = json.loads(
        (GOLDEN / f"search_{name}.json").read_text(encoding="utf-8")
    )
    return loaded


def _tree_problems(observed: Mapping[str, object], expected: Mapping[str, object]) -> list[str]:
    lines: list[str] = []
    if observed["trial_ledger"] != expected.get("trial_ledger"):
        lines.append("  試行台帳のバイト列が違う")
    seen = observed["files"]
    wanted = expected.get("files")
    assert isinstance(seen, dict) and isinstance(wanted, dict)
    lines += [f"  無くなった: {path}" for path in sorted(wanted.keys() - seen.keys())]
    lines += [f"  増えた: {path}" for path in sorted(seen.keys() - wanted.keys())]
    lines += [
        f"  中身が違う: {path}"
        for path in sorted(wanted.keys() & seen.keys())
        if wanted[path] != seen[path]
    ]
    return lines


@pytest.mark.parametrize("name", FIXED)
def test_the_version_directory_and_the_ledger_match_the_golden(
    name: str, observed: dict[str, _Observed]
) -> None:
    """版のディレクトリの全ファイルと試行台帳が期待値（`search_<場面>.json`）と同じ。"""
    seen = observed[name].golden()
    expected = _expected_tree(name)
    if seen == expected:
        return
    lines = [f"探索の実験の保存物が期待値（search_{name}.json）と違う:"]
    lines += _tree_problems(seen, expected)
    lines.append("観測値:")
    lines.append(json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True))
    pytest.fail("\n".join(lines))


@pytest.mark.parametrize("name", FIXED)
def test_the_report_matches_the_golden_text(name: str, observed: dict[str, _Observed]) -> None:
    """探索の報告 `report.md` の全文が期待値（`search_<場面>_report.md`）とバイト列で同じ。"""
    seen = observed[name].report
    expected = (GOLDEN / f"search_{name}_report.md").read_bytes()
    if seen == expected:
        return
    diff = difflib.unified_diff(
        expected.decode("utf-8").splitlines(),
        seen.decode("utf-8").splitlines(),
        fromfile=f"search_{name}_report.md",
        tofile="observed",
        lineterm="",
    )
    pytest.fail("探索の報告の全文が期待値と違う:\n" + "\n".join(diff))


# --- 場面が言うとおりの場面であること（固定の対象が空でない・取り違えていない） ----------------


_POLICY_LINE: Final = "- 研究ポリシー: `research_policy` 版 {0}"
_SWAP_ROW: Final = "スワップの合計・付与の回数・仮定付きの付与の回数"
_MIXED_NOTE: Final = "計上しない run 1 本の取引"

#: 場面ごとに報告に必ず出る文（場面の取り違えと、固定の対象が空の場面を防ぐ。値は見ない）。
SCENE_MARKS: Final[Mapping[str, tuple[str, ...]]] = {
    "v3": (_POLICY_LINE.format(3), "用途: 機構の確認"),
    "v4": (_POLICY_LINE.format(4), "用途: 機構の確認"),
    "v5": (_POLICY_LINE.format(5), "用途: 共通基準の判定", "損失の集中（D24 §3.4）"),
    "v6_swap": (_POLICY_LINE.format(6), "用途: 共通基準の判定", _SWAP_ROW),
    "v6_swap_mixed": (_POLICY_LINE.format(6), _SWAP_ROW, _MIXED_NOTE),
    "rejected": (_POLICY_LINE.format(4), "**探索は行っていない（事前検査で止めた）**"),
    "post_run_failed": (
        _POLICY_LINE.format(3),
        "**記録の検査（事後検査）に合格でない単位がある**",
    ),
    "interrupted": (_POLICY_LINE.format(3), "- 判定: 未確定（途中で止まった）"),
}


@pytest.mark.parametrize("name", FIXED)
def test_each_scene_is_the_scene_it_names(name: str, observed: dict[str, _Observed]) -> None:
    """報告の文から、場面が名前どおりの場面であることを確かめる（値は見ない）。"""
    text = observed[name].report.decode("utf-8")
    assert [mark for mark in SCENE_MARKS[name] if mark not in text] == [], name
    # 混ざるときの注記は、計上しない run の形にした写しの報告にだけ出る。
    assert (_MIXED_NOTE in text) is (name == "v6_swap_mixed"), name


def test_the_ledger_has_the_lines_of_each_scene(observed: dict[str, _Observed]) -> None:
    """試行台帳の行の数（開始と結末の 2 行。事前検査で止めた探索は 0 行、途中停止は開始の 1 行）。

    台帳の行は固定した実行の連番を持つ（差し替えが効いている）。
    """
    counts = {name: len(item.ledger.splitlines()) for name, item in observed.items()}
    assert counts == {
        "v3": 2,
        "v4": 2,
        "v5": 2,
        "v6_swap": 2,
        "v6_swap_mixed": 2,
        "rejected": 0,
        "post_run_failed": 2,
        "interrupted": 1,
    }
    assert FIXED_NONCE_BYTE * 16 in observed["v3"].ledger.decode("utf-8")


def test_the_seeded_scenes_reuse_the_runs_and_the_others_do_not(
    observed: dict[str, _Observed],
) -> None:
    """`v3`・`v6_swap` は run を計算し、写した基点から走らせた場面はすべての単位で run を再利用する
    （試行記録の `run_reused`。固定値がどちらの経路を固定しているかの確かめ）。

    `v3`・`v6_swap` にも再利用の単位がある: fold 0 の検証区間と fold 1 の選定区間は同じ区間なので
    （`TWO_FOLD_SPLIT`）、同じ試行の単位は同じ実験の中で先の run を再利用する。
    """
    reused = {
        name: {
            record.run_reused
            for variant in Variant
            for record in read_unit_records(observed[name].directory, variant)[1].values()
        }
        for name in ("v3", "v4", "v5", "v6_swap", "post_run_failed")
    }
    assert reused == {
        "v3": {False, True},
        "v4": {True},
        "v5": {True},
        "v6_swap": {False, True},
        "post_run_failed": {True},
    }
