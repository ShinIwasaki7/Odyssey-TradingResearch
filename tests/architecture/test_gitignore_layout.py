"""`.gitignore` のデータ配置規則と、鍵の規則の挙動検査（D01 §10.2・§13、ADR-0013、ADR-0014）。

規則そのものを読むのではなく `git check-ignore` に判定させる。再包含（`!`）は
「親ディレクトリを除外すると中身を復活できない」という順序依存があり、規則の
字面を見るだけでは正しさが分からないためである。

とくに `access_log.jsonl` は holdout の消費遷移の正本であり、追跡されていない
追記は「未記録」として扱われる（ADR-0014 の消費遷移の直列化）。誤って除外すると
消費記録が origin に到達せず、fail-closed のはずの holdout 公開が壊れる。

判定に終了コードだけを使わない理由: `git check-ignore` の終了コードは
「無視されるか」ではなく「規則に一致したか」を表す。再包含された
`manifest.json` は `!data/snapshots/*/manifest.json` に一致するため、
無視されないにもかかわらず終了コード 0 を返す。したがって `-v` で
最終的に一致した規則を読み、それが否定規則（`!` 始まり）かどうかで判定する。

`--no-index` を付ける理由: 既定の `git check-ignore` は追跡済みのパスを
「無視対象ではない」として規則の照合自体を省き、終了コード 1（一致なし）を返す。
本 PR は manifest.json と access_log.jsonl を実際に追跡するので、実データが
コミットされた時点で規則が正しいまま検査が失敗してしまう。ここで確かめたいのは
索引の状態ではなく規則そのものの挙動なので、索引を見ない `--no-index` を使う。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

#: 版管理の対象にする `data/` の保存先のフォルダ。ここに無いフォルダは、丸ごと git 管理外。
DATA_PLACES = {"raw", "snapshots", "spread_tables", "swap_discrepancy", "swap_tables"}

#: git 管理外であるべきパス。原データ・snapshot 実体・実行成果物。
IGNORED_PATHS = [
    "data/raw/market/x.csv",
    "data/snapshots/s1/part.parquet",
    "data/snapshots/s1/RESEARCH_HISTORY/x.parquet",
    "runs/r1/trace.parquet",
    # 暫定 snapshot（`_pending/` 配下）はすべて git 管理外（ADR-0013 2026-09-20 改訂）。
    "data/snapshots/_pending/p1/manifest.json",
    "data/snapshots/_pending/p1/integrity_report.json",
    "data/snapshots/_pending/p1/USDJPY_1h_bid/RESEARCH_HISTORY/bars.parquet",
    # 補充分（ADR-0013 2026-10-01 改訂、D03 §14.11）: 補充した足のファイル・tick の保管場所・
    # 作業ディレクトリ・保存先のフォルダの直下の迷い込んだファイルは git 管理外。
    f"data/raw/market/refill/{'a' * 64}/USDJPY_15m_refill.csv",
    f"data/raw/market/refill/{'a' * 64}/.tmp-refill_manifest.json-1-x",
    "data/raw/market/refill/_ticks/USDJPY/2020/11/30/00h/lock",
    f"data/raw/market/refill/_ticks/USDJPY/2020/11/30/00h/{'b' * 64}/{'c' * 64}.json",
    f"data/raw/market/refill/_work/{'d' * 64}/plan.json",
    f"data/raw/market/refill/_work/{'d' * 64}/journal.jsonl",
    "data/raw/market/refill/stray.txt",
    "data/raw/other/x.csv",
    # 試行台帳の追記のロック（D01 §10.4 v2.10、D09 v0.3 §10.12.1）。版管理しない。
    "research/trial_ledger.lock",
    # 品質確認の閲覧の記録の追記のロック（ADR-0035 第4項の 5 の 1）。版管理しない。
    "research/quality_access_log.lock",
    # 採用審査の審査台帳の追記のロック（D16 §10.2）。版管理しない。
    "research/adoption_reviews.lock",
    # スワップの値の版の表・止まった回と測るだけの回の保存先（D29 仮置き 38・43）。
    # 版管理しない。
    f"data/swap_tables/{'e' * 64}/table.csv",
    f"data/swap_tables/{'e' * 64}/check_report.html",
    f"data/swap_tables/_failed/{'e' * 64}/{'f' * 64}/check_report.json",
    f"data/swap_tables/_measure/{'e' * 64}/{'f' * 64}/measure.html",
    # スワップの値の版の封印の部分（通貨ペア × 区分 × 取引週）と組み立ての途中の保存先（D29 仮置き
    # 152・162【決定】）。`data/swap_tables/*/*` の規則で版管理の外。
    f"data/swap_tables/{'e' * 64}/sealed/USDJPY/HOLDOUT_SINCE_2024/20240101T0000Z.csv",
    f"data/swap_tables/{'e' * 64}/sealed/AUDUSD/FORWARD_HOLDOUT/20261101T2200Z.csv",
    f"data/swap_tables/.staging-{'e' * 64}-1/sealed/USDJPY/HOLDOUT_SINCE_2024/20240101T0000Z.csv",
    # 幅の表の版の値の表・補正の値・封印の部分の系列・組み立ての途中の保存先（D50 第6.1節・決定
    # P8・P9）。版管理しない。
    f"data/spread_tables/{'e' * 64}/table.csv",
    f"data/spread_tables/{'e' * 64}/correction.json",
    f"data/spread_tables/{'e' * 64}/sealed/USDJPY/HOLDOUT_SINCE_2024/20240101T0000Z.csv",
    f"data/spread_tables/.staging-{'e' * 64}/manifest.json",
    # スワップのズレの測定の正規化した入力の表・人間が見る結果のページ・組み立ての途中の保存先
    # （D29 仮置き 72、D29-18 (a)）。版管理しない。BIS・くりっく 365 の原ファイルも版管理しない。
    f"data/swap_discrepancy/inputs/bis/{'e' * 64}/table.csv",
    f"data/swap_discrepancy/measure/{'e' * 64}/report.html",
    f"data/swap_discrepancy/_staging/{'f' * 32}/report.json",
    "data/swap_discrepancy/stray.txt",
    "data/raw/bis_cbpol/2026-12-02/WS_CBPOL_D.csv",
    "data/raw/tfx_click365/2026-12-02/2017.csv",
    # 知らない保存先のフォルダと、`data/` の直下のファイル
    # （中身の名前が追跡するものと同じでも入れない）。
    "data/new_place/prices.csv",
    "data/new_place/v1/manifest.json",
    "data/prices.csv",
    "data/manifest.json",
]

#: 鍵・接続の情報。git 管理外であるべきパス。
SECRET_PATHS = [
    ".env",
    ".env.local",
    "tools/cloud/.env.production",
    "odyssey.pem",
    "tools/cloud/aws/odyssey.pem",
    "configs/odyssey.key",
    "odyssey.p12",
    "configs/odyssey.pfx",
    "tools/cloud/aws/odyssey.ppk",
    "id_rsa",
    "docs/id_rsa.pub",
    "id_ed25519",
    "docs/id_ed25519.pub",
    "id_ecdsa",
    "tools/cloud/id_ecdsa_sk",
    "id_dsa",
    "credentials.json",
    "configs/credentials_oanda.json",
    # 戻す規則（`!`）のある保存先のフォルダの中でも入れない。
    "docs/runs/credentials.json",
    f"data/spread_tables/{'e' * 64}/credentials.json",
]

#: スワップのズレの測定で追跡するファイル（値を含まない manifest と統計だけの report.json。
#: D29 仮置き 72、D29-18 (a)【決定】）。
SWAP_DISCREPANCY_TRACKED_PATHS = [
    f"data/swap_discrepancy/inputs/bis/{'e' * 64}/manifest.json",
    f"data/swap_discrepancy/inputs/tfx/{'e' * 64}/manifest.json",
    f"data/swap_discrepancy/measure/{'e' * 64}/manifest.json",
    f"data/swap_discrepancy/measure/{'e' * 64}/report.json",
]

#: スワップの値の版で追跡するファイル（値を含まない manifest と検査の報告。
#: D29 仮置き 9・38・43）。
SWAP_TABLE_TRACKED_PATHS = [
    f"data/swap_tables/{'e' * 64}/manifest.json",
    f"data/swap_tables/{'e' * 64}/check_report.json",
]

#: 幅の表の版で追跡するファイル（値を含まない manifest だけ。D50 第6.1節・決定 P8・P9）。
SPREAD_TABLE_TRACKED_PATHS = [
    f"data/spread_tables/{'e' * 64}/manifest.json",
]

#: 補充分で追跡するファイル（補充の manifest と検証記録。ADR-0013 2026-10-01 改訂）。
REFILL_TRACKED_PATHS = [
    f"data/raw/market/refill/{'a' * 64}/refill_manifest.json",
    f"data/raw/market/refill/{'a' * 64}/validation.json",
]

#: snapshot 配下で追跡するファイル（ADR-0013 改訂、ADR-0014）。検査報告2種は
#: ADR-0013 の 2026-09-20 改訂（D03 v1.7）で追加した。
TRACKED_PATHS = [
    "data/snapshots/s1/manifest.json",
    "data/snapshots/s1/integrity_report.json",
    "data/snapshots/s1/integrity_report_provisional.json",
    "data/snapshots/s1/access_log.jsonl",
]

#: 追跡してよい snapshot 配下のファイル名。
TRACKED_NAMES = {Path(path).name for path in TRACKED_PATHS}

pytestmark = [
    pytest.mark.skipif(
        shutil.which("git") is None or not (REPO_ROOT / ".git").exists(),
        reason="git が使えない環境では .gitignore の挙動を検査できない",
    ),
    # 存在の確認だけなので守りのフックは拾わない。手で申告する（D52 第4.4節）。
    pytest.mark.repo_inputs(
        "research/adoption_reviews.jsonl",
        "research/quality_access_log.jsonl",
        "research/trial_ledger.jsonl",
    ),
]


def _matched_pattern(path: str) -> str | None:
    """`path` に最終的に一致した .gitignore の規則。一致しなければ None。

    `git check-ignore -v` は `<source>:<line>:<pattern>\t<path>` を出力する。
    規則が `!` で始まる場合、そのパスは（一致はしたが）無視されない。

    `--no-index` は必須。これが無いと追跡済みのパスで一致なし（None）になる。
    """
    result = subprocess.run(
        ["git", "check-ignore", "-v", "--no-index", "--", path],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode == 1:
        return None
    assert result.returncode == 0, (
        f"git check-ignore failed for {path!r} (exit {result.returncode})\n"
        f"--- stderr ---\n{result.stderr}"
    )
    # `<source>:<line>:<pattern>\t<path>` の pattern 部分を取り出す。
    fields = result.stdout.split("\t", 1)[0].split(":")
    return fields[2]


def _is_ignored(path: str) -> bool:
    pattern = _matched_pattern(path)
    return pattern is not None and not pattern.startswith("!")


def _ls_files(*args: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return result.stdout.splitlines()


@pytest.mark.parametrize("path", IGNORED_PATHS)
def test_data_and_run_artifacts_are_ignored(path: str) -> None:
    """原データ・snapshot 実体・実行成果物は git 管理外（ADR-0013）。"""
    assert _is_ignored(path), f"{path} は git 管理外でなければならない"


@pytest.mark.parametrize("path", SECRET_PATHS)
def test_keys_are_ignored(path: str) -> None:
    assert _is_ignored(path), f"{path} は git 管理外でなければならない"


def _opens_another_data_place(rule: str) -> bool:
    """戻す規則（`!`）が、`data/` の下の、`DATA_PLACES` の外に届きうるか。

    途中に `/` の無い規則（`!new_place/`・`!*.csv`）と、最初の名前が決まらない規則（`!**/x/`）は、
    `data/` と書いていなくても、その下の名前に当たる。`data/` の外だけを指す規則は縛らない。
    """
    if not rule.startswith("!"):
        return False
    first, _, rest = rule[1:].removeprefix("/").partition("/")
    from_the_root = rule.startswith("!/") or rest != ""
    if from_the_root and re.fullmatch(r"[\w.-]+", first) and first.casefold() != "data":
        return False
    return first != "data" or rest.split("/")[0] not in DATA_PLACES


def test_only_the_known_data_places_can_be_tracked() -> None:
    """`data/` の下で戻す保存先のフォルダは `DATA_PLACES` だけで、追跡しているファイルも
    その中だけにある。"""
    rules = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/data/*" in rules
    assert {f"!/data/{place}/" for place in DATA_PLACES} <= set(rules)
    assert [rule for rule in rules if _opens_another_data_place(rule)] == []
    tracked = _ls_files("--", "data")
    assert {path.split("/")[1] for path in tracked} <= DATA_PLACES


@pytest.mark.parametrize(
    ("rule", "opens"),
    [
        ("!/data/new_place/", True),
        ("!/data/new-place/", True),
        ("!/data/v1.0/", True),
        ("!data/new_place/", True),
        ("!/data/new_place", True),
        ("!/data/list.csv", True),
        ("!/data/*/", True),
        ("!/data*/new_place/", True),
        ("!/Data/new_place/", True),
        ("!new_place/", True),
        ("!**/new_place/", True),
        ("!*.csv", True),
        ("!/new_place/", False),
        ("!docs/new_place/", False),
    ],
)
def test_a_rule_that_opens_another_data_place_is_found(
    tmp_path: Path, rule: str, opens: bool
) -> None:
    """戻す規則の書き方によらず、git が `data/` の下で見つけるようになる規則に、上の判定も気づく。

    `.gitignore` の複製に規則を 1 行足し、一時リポジトリで git 自身に列挙させて比べる。
    """
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    rules = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    (tmp_path / ".gitignore").write_text(f"{rules}{rule}\n", encoding="utf-8")
    for name in ("new_place/x.csv", "new-place/x.csv", "v1.0/x.csv", "list.csv"):
        probe = tmp_path / "data" / name
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.touch()
    # 大文字と小文字を分けない環境（macOS）だけで開く書き方も、どの環境でも確かめる。
    command = ["git", "-c", "core.ignorecase=true", "ls-files", "--others"]
    result = subprocess.run(
        [*command, "--exclude-per-directory=.gitignore", "--", "data"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (result.stdout != "") is opens
    assert _opens_another_data_place(rule) is opens


def test_no_tracked_file_is_ignored() -> None:
    """既に追跡しているファイルは、規則で 1 つも外れない（手元だけの除外の設定は見ない）。"""
    assert _ls_files("--cached", "--ignored", "--exclude-per-directory=.gitignore") == []


@pytest.mark.parametrize(
    "path",
    [
        *TRACKED_PATHS,
        *REFILL_TRACKED_PATHS,
        *SWAP_TABLE_TRACKED_PATHS,
        *SWAP_DISCREPANCY_TRACKED_PATHS,
        *SPREAD_TABLE_TRACKED_PATHS,
    ],
)
def test_snapshot_manifest_reports_and_access_log_are_not_ignored(path: str) -> None:
    """manifest.json・検査報告・access_log.jsonl は再包含される（ADR-0013 改訂、ADR-0014）。"""
    pattern = _matched_pattern(path)
    assert pattern is not None and pattern.startswith("!"), (
        f"{path} は追跡できなければならない（最終一致規則: {pattern!r}）。"
        "`data/snapshots/*/*` の後ろに `!` の再包含規則があるか確認すること"
    )


def test_the_trial_ledger_is_tracked_and_placed_empty() -> None:
    """試行台帳は版管理するファイルで、空のファイルで置く（D01 §10.4、D09 §10.12.1 の W2）。

    無ければ読込が `FILE_MISSING` で止まる（追記では作らない）ので、リポジトリに置いてあること
    自体を確かめる。ロック（`research/trial_ledger.lock`）だけが git 管理外である。
    """
    assert not _is_ignored("research/trial_ledger.jsonl")
    assert (REPO_ROOT / "research" / "trial_ledger.jsonl").is_file()


def test_the_adoption_review_ledger_is_tracked_and_placed_empty() -> None:
    """採用審査の審査台帳は版管理するファイルで、R3 の PR が空のファイルで置く（D16 §3.1 の順 0）。

    無ければ審査の入口の順 0 が読込の誤りで止まる（追記では作らない）。ロック
    （`research/adoption_reviews.lock`）だけが git 管理外である。
    """
    assert not _is_ignored("research/adoption_reviews.jsonl")
    assert (REPO_ROOT / "research" / "adoption_reviews.jsonl").is_file()


def test_the_quality_access_log_is_tracked_and_placed() -> None:
    """品質確認の閲覧の記録は版管理するファイルで、S3 が版管理で置く（ADR-0035 第4項の 5 の 5）。

    無ければ記録に失敗したとして読み取りを始めない（追記では作らない）。ロック
    （`research/quality_access_log.lock`）だけが git 管理外である。
    """
    assert not _is_ignored("research/quality_access_log.jsonl")
    assert (REPO_ROOT / "research" / "quality_access_log.jsonl").is_file()


def _is_spread_table_record(path: str) -> bool:
    """幅の表の版の記録（`data/spread_tables/<表の版の識別子>/manifest.json`）だけを通す。"""
    parts = Path(path).parts
    return (
        path.startswith("data/spread_tables/")
        and len(parts) == 4
        and re.fullmatch(r"[0-9a-f]{64}", parts[2]) is not None
        and parts[3] == "manifest.json"
    )


@pytest.mark.parametrize("path", SPREAD_TABLE_TRACKED_PATHS)
def test_the_spread_table_record_may_be_tracked(path: str) -> None:
    """幅の表の版の記録は、追跡されていてよい（D50 第6.1節・決定 P8）。"""
    assert _is_spread_table_record(path)


@pytest.mark.parametrize(
    "path",
    [
        *(path for path in IGNORED_PATHS if path.startswith("data/spread_tables/")),
        f"data/spread_tables/{'e' * 64}/other.json",
        f"data/spread_tables/{'e' * 64}/sealed/manifest.json",
        "data/spread_tables/manifest.json",
        "data/spread_tables/not-an-identifier/manifest.json",
    ],
)
def test_other_spread_table_files_must_not_be_tracked(path: str) -> None:
    """値のファイル・ほかの名前・ほかの深さは、強制追加されていればガードテストが落とす
    （決定 P9）。"""
    assert not _is_spread_table_record(path)


def test_no_ignored_data_artifact_is_actually_tracked() -> None:
    """除外対象が誤って追跡されていないことを実リポジトリの索引で確かめる。

    規則の判定（`--no-index`）は索引を見ないため、「規則では除外なのに過去に
    強制追加されて追跡されている」状態を検出できない。原データや snapshot 実体が
    追跡されると、容量だけでなく holdout の実体が共有先に流出しうるので別途見る。
    """
    result = subprocess.run(
        ["git", "ls-files", "--", "data", "runs"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line for line in result.stdout.splitlines() if line]
    refill_names = {Path(path).name for path in REFILL_TRACKED_PATHS}
    swap_table_names = {Path(path).name for path in SWAP_TABLE_TRACKED_PATHS}
    discrepancy_names = {Path(path).name for path in SWAP_DISCREPANCY_TRACKED_PATHS}
    unexpected = [
        path
        for path in tracked
        if not (
            path.startswith("data/snapshots/")
            and not path.startswith("data/snapshots/_pending/")
            and Path(path).name in TRACKED_NAMES
        )
        and not (
            path.startswith("data/raw/market/refill/")
            and len(Path(path).parts) == 6
            and not Path(path).parts[4].startswith("_")
            and Path(path).name in refill_names
        )
        and not (
            path.startswith("data/swap_tables/")
            and len(Path(path).parts) == 4
            and not Path(path).parts[2].startswith("_")
            and Path(path).name in swap_table_names
        )
        and not (
            (
                path.startswith("data/swap_discrepancy/inputs/")
                and len(Path(path).parts) == 6
                and Path(path).name == "manifest.json"
            )
            or (
                path.startswith("data/swap_discrepancy/measure/")
                and len(Path(path).parts) == 5
                and Path(path).name in discrepancy_names
            )
        )
        and not _is_spread_table_record(path)
    ]
    assert not unexpected, (
        f"data/ と runs/ で追跡してよいのは確定 snapshot の {sorted(TRACKED_NAMES)} だけ。"
        f"実際に追跡されている想定外のパス: {unexpected}"
    )


def test_snapshot_directory_lists_exactly_the_tracked_files(tmp_path: Path) -> None:
    """再包含の実効を git 自身の列挙で確かめる（規則の順序依存を含めた総合検査）。

    `git check-ignore` は1パスずつの判定なので、snapshot ディレクトリ全体で
    「追跡されるのは4ファイルだけ」（暫定 snapshot の配下は1つも追跡しない）を別途確かめる。

    検査は本物の `.gitignore` を複製した一時リポジトリの中で行い、実リポジトリの
    作業ツリーには一切触れない。実リポジトリに探索用ファイルを置くと、既存の
    manifest や未コミットの消費記録を後始末で消してしまう恐れがあるためである
    （消費記録の喪失は ADR-0014 の holdout 状態の正本を壊す）。
    """
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    shutil.copyfile(REPO_ROOT / ".gitignore", tmp_path / ".gitignore")

    probes = [
        *TRACKED_PATHS,
        "data/snapshots/s1/part.parquet",
        "data/snapshots/_pending/p1/manifest.json",
        "data/snapshots/_pending/p1/integrity_report.json",
    ]
    for rel in probes:
        probe = tmp_path / rel
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.touch()

    result = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "--", "data/snapshots"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    listed = sorted(line for line in result.stdout.splitlines() if line)
    assert listed == sorted(TRACKED_PATHS), (
        f"snapshot 配下で追跡されるのは {sorted(TRACKED_NAMES)} だけ。実際: {listed}"
    )


def test_refill_directory_lists_exactly_the_manifest_and_validation(tmp_path: Path) -> None:
    """補充の保存先で追跡されるのは補充分ごとの manifest と検証記録だけ（ADR-0013、D03 §14.11）。

    原データの 20 ファイル・補充した足のファイル・tick の保管場所・作業ディレクトリは追跡しない。
    実リポジトリには触れず、`.gitignore` を複製した一時リポジトリで git 自身に列挙させる。
    """
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    shutil.copyfile(REPO_ROOT / ".gitignore", tmp_path / ".gitignore")
    probes = [
        *REFILL_TRACKED_PATHS,
        *(path for path in IGNORED_PATHS if path.startswith("data/raw/")),
        "data/raw/market/USDJPY_15m_merged.csv",
    ]
    for rel in probes:
        probe = tmp_path / rel
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.touch()
    result = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "--", "data/raw"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    listed = sorted(line for line in result.stdout.splitlines() if line)
    assert listed == sorted(REFILL_TRACKED_PATHS), listed
