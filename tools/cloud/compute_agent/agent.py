"""計算機の係の手順（D37 §5.2 の手順 1〜8。計算機の上。Python と boto3）。

起動の手順（起動の型板の user-data。bash）が、電源を切る予約・コードの取り出し・`uv sync` を
済ませた後に、リポジトリの取り出しの中で
``uv run --frozen python -m tools.cloud.compute_agent --job-id <id>`` で起動する（D37 §5.2 の
手順 0、仮置き 60）。終わったら起動の手順が電源を切る（止めたら消える）。

手順（時間の枠は 4 つ。仮置き 27）:

1. `jobs/<id>/started.json`（起動の時刻・型・像の ID・計算機の識別子・配布物の一覧の SHA-256）を
   上げる（準備ができた印）。
2. 仕事の書式を読み、取り出したコミットが仕事の書式のコミットと同じことを確かめる。違えば
   `prepare_failed.json` を上げて終わる。
4. 先に、取り出したコミットの実験設定が使う幅の表と仕事の書式の `inputs.spread_tables` が同じかを
   確かめる（違えば `prepare_failed`。D37 §6.5.2）。幅の表は、研究期間だけの版の 2 つのファイル
   だけを取ってくる（§6.5.1）。
   続けて、研究の保存先から、snapshot・スワップの値の版・版のディレクトリ（一覧のダイジェストが
   仕事の書式と同じことを確かめる）・元の run の詳細・（探索なら）全部の実験の版の束縛の記録を取って
   くる。前の版の run の詳細は取ってこない（仮置き 13）。起動から 1 時間（準備の枠）を超えたら
   `prepare_failed`。その後、仕事の書式（版 2）に基準の実験があれば、その版のディレクトリと run の
   詳細を作業場の仮置きの場所に取ってきて一覧のダイジェストを確かめ、そろえば成果物の基点の下に移す
   （D45 第18節、人間の決定 2026-12-19）。取ってこられない・ダイジェストが違う・run の詳細が欠ける・
   準備の枠を超えたときは**準備の失敗にせず**、基準の実験なしで進める（基準の実験の不具合でカードを
   止めない）。そのときは成果物の基点の下の基準の実験の版のディレクトリに理由のファイル
   （`baseline_source.NOT_DELIVERED_FILE`）を置き、カードの基準との比べが「出せない（理由）」に
   なるようにする（人間の決定 2026-12-20）。移した物と理由のファイルは取ってきた入力として扱い、
   手順 7 で上げない。
5. 電源を切る予約を「コマンドの起動 ＋ 上限 ＋ 図の段の枠 30 分 ＋ 上げ込み 1 時間 ＋ 10 分」に
   置き直す。置き直せなければコマンドを実行せず `prepare_failed` で終わる（起動の手順の最初の
   予約は起動から 70 分なので、長い仕事は結果ごと失われる。人間の決定 2026-12-07。D37 §5.2.1 の
   19）。置き直せたら、コマンドを新しいプロセスグループで起動する。上限は計算機の時計で数え、超えたら
   プロセスグループを終わらせる（`SIGTERM`、30 秒後に `SIGKILL`。終了コード 124。D37 §5.5）。
6. `exit_code.txt`・`finished_at_utc.txt`・`time.log` を書く。図の段（トレードの図）は止めた
   （D41 §5 の 3・4、D41-5 (a)。人間の指示 2026-12-13）。仕事の書式の `charts` は互換のために
   受け取るが、真でも図を作らない（Voyager Research Engine は偽だけを書く）。枠の長さの図の段の
   30 分は残す（D41 の仮置き 20。`CHARTS_WINDOW_SECONDS`）。`done.json` の `charts_exit_code`
   はいつも `null`。
7. 結果を研究の保存先に反映する: run の詳細（`upload.upload_runs`）、ほかの成果物（再現の出力
   など）、版のディレクトリ（`reflect.reflect_version_dir`。関門のレポートの仕事は何も反映しない。
   仮置き 64）、審査なら審査台帳の写し。**元の実験の再現の仕事は、版のディレクトリの反映（と
   記録との比べ）だけを飛ばす**。run の詳細とほかの成果物は今までどおり上げる（人間の決定
   2026-12-14。D37 §5.3.8 の決定 1。再現の間に Voyager Research Engine が同じ版へ分析メモを
   書いても、食い違いの止まり `VERSION_DIR_CONFLICT` にしない。作業用の写しは
   `jobs/<id>/version_dir/` にも上げず、`done.json` にだけ印 `version_dir_skipped` を書く）。時間の
   上限で終わったときは版のディレクトリだけ（仮置き 47。再現の仕事なら何も反映しない。人間の決定
   2026-12-14）。最後に `done.json`。上げきれない物（書き終わっていない run の詳細・ふつうの
   ファイルでない物）があれば、完成した物は反映したうえで `done.json` の `status` を `failed` にし、
   終了コード 6 で終わる（人間の決定 2026-12-07。D37 §5.2.1 の 16）。基準の実験のある仕事の
   `done.json` にだけ `baseline`（実験の名前・渡せたか `delivered`／`not_delivered`・渡せなかった
   理由）を書く（D45 第18節）。Voyager Research Engine（`parse_done`）は読まない。
8. 反映できなければ間隔を空けて、手順 7 の始まりから 1 時間までやり直す。

印を置く場所（本 PR の仮置き）: 探索の実行（`run`）の `started_at_utc.txt`・`exit_code.txt`・
`finished_at_utc.txt`・`time.log`・`console.log` は作業用の写しの版のディレクトリ（いまの包みと
同じ。`console.log` は上げない）。ほかの処理の種類では、版のディレクトリの正本の印を上書きしない
よう、仕事の記録の保存先 `jobs/<id>/records/` に置く。

試行台帳を汚していないことの記録（D37 §5.2.1 の 12）: コマンドの前後で、計算機の上の台帳
ファイルに加えて、宣言が S3 なら台帳の保存先の台帳の物の ETag も比べ、`done.json` の
`s3_trial_ledger` に書く（記録だけ。失敗にはしない。読めなければ「確かめられなかった」と書く）。

試行台帳の名乗り（本 PR の仮置き）: 台帳の保存先の宣言（`configs/ledger/trial_ledger_store.yaml`）は
Mac の Voyager Research Engine のプロファイルの名前を書く。計算機には鍵が無いので、宣言の名前の節を
「地域だけで鍵の無い」設定のファイルとして作業場に作り、コマンドにだけ `AWS_CONFIG_FILE` で渡す。
botocore は、名前の指定された節に鍵が無いとき、名乗りの順の最後の計算機の役割（IMDS）を使う。`src/`
は変えない。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any, Final

import yaml

from odyssey_fx.app.baseline_source import NOT_DELIVERED_FILE
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.trial_ledger_store import (
    TrialLedgerStoreDeclaration,
    TrialLedgerStoreKind,
    load_trial_ledger_store,
)
from odyssey_fx.evaluation.adapters.s3_trial_ledger import TRIAL_LEDGER_OBJECT_KEY
from odyssey_fx.marketdata.domain.spread_table import TABLE_FILE
from tools.cloud.compute_agent.job import (
    DONE_FILE,
    JOB_FILE,
    PREPARE_FAILED_FILE,
    REFLECT_PLAN_FILE,
    STARTED_FILE,
    BaselineSpec,
    JobError,
    JobSpec,
    job_key,
    listing_digest,
    parse_job,
)
from tools.cloud.compute_agent.reflect import Baseline, reflect_version_dir
from tools.cloud.compute_agent.store import (
    REGION,
    ObjectStore,
    StoreError,
    environ_without_aws_credentials,
    file_sha256,
    local_path,
)
from tools.cloud.compute_agent.system import System, SystemError_
from tools.cloud.compute_agent.upload import (
    EVALUATION_DIRECTORY,
    RUN_MANIFEST,
    RUN_RESULT,
    UploadResult,
    evaluation_result_digest,
    upload_other_outputs,
    upload_runs,
)
from tools.cloud.spread_transfer import (
    MANIFEST_FILE,
    SPREAD_TABLES_PREFIX,
    SpreadTransferRefused,
    experiment_spread_tables,
    require_transfer_names,
    transferable_table_sha256,
)
from tools.ops.hypothesis_cards.generate import experiment_path
from tools.ops.run_experiment import EXIT_NOT_STARTED, EXIT_TIMED_OUT

__all__ = [
    "BASELINE_DELIVERED",
    "BASELINE_NOT_DELIVERED",
    "BUCKET_TAG",
    "CHARTS_WINDOW_SECONDS",
    "EXIT_DONE",
    "EXIT_FAILED",
    "EXIT_PREPARE_FAILED",
    "EXIT_REFLECT_GAVE_UP",
    "EXIT_NO_MARKER",
    "PREPARE_SECONDS",
    "UPLOAD_SECONDS",
    "VERSION_DIR_SKIPPED",
    "Agent",
    "AgentPaths",
    "LedgerStoreFactory",
    "ledger_check",
    "shutdown_minutes",
]

#: 計算機の係の終了コード（起動の手順はどれでも電源を切る）。
EXIT_DONE: Final = 0
EXIT_PREPARE_FAILED: Final = 3
EXIT_REFLECT_GAVE_UP: Final = 4
#: 準備ができた印（`started.json`）も上げられなかった（Voyager Research Engine は e13 と電源の予約で
#: 知る）。
EXIT_NO_MARKER: Final = 5
#: 反映はしたが、上げきれない物があった（`done.json` の `status` が `failed`。D37 §5.2.1 の 16）。
EXIT_FAILED: Final = 6

#: `done.json` の `status`（計算機の係の結末。Voyager Research Engine はこれで成功と失敗を分ける）。
STATUS_OK: Final = "ok"
STATUS_FAILED: Final = "failed"
#: `done.json` の `failures` の種類（Voyager Research Engine の止まる理由の識別子ではない。
#: Voyager Research Engine は `status` が `failed` なら run の失敗として扱う）。
FAILURE_INCOMPLETE_RUN: Final = "incomplete_run"
FAILURE_UNSUPPORTED_FILE: Final = "unsupported_file"

#: `done.json` の `s3_trial_ledger` の `state`（D37 §5.2.1 の 12。記録だけで、失敗にはしない）。
LEDGER_LOCAL_STORE: Final = "local_store"
LEDGER_UNCHANGED: Final = "unchanged"
LEDGER_CHANGED: Final = "changed"
LEDGER_UNVERIFIED: Final = "unverified"

#: `done.json` の `baseline` の `state`（基準の実験を渡せたか。D45 第18節。記録だけで、失敗には
#: しない）。
BASELINE_DELIVERED: Final = "delivered"
BASELINE_NOT_DELIVERED: Final = "not_delivered"

#: 時間の枠（D37 の仮置き 27）。
PREPARE_SECONDS: Final = 3600
#: 図の段の枠（30 分。もとは包みの図の段の時間の上限と同じ値）。図の段は止めた（D41 §5 の 3・4）
#: が、枠の長さは変えない（D41 の仮置き 20: 枠の長さは上限の時刻で、短くしなくても動きは
#: 変わらない）。
CHARTS_WINDOW_SECONDS: Final = 30 * 60
UPLOAD_SECONDS: Final = 3600
SHUTDOWN_MARGIN_SECONDS: Final = 600
#: 時間の上限の `SIGTERM` から `SIGKILL` までの秒数（`detached.py` と同じ。D37 §5.5）。
TERMINATE_GRACE_SECONDS: Final = 30
#: コマンドの終わりを見る間隔（秒）。
POLL_SECONDS: Final = 5.0
#: 時間の上限の猶予の間に、プロセスグループが消えたかを見る間隔（秒）。
TERMINATE_POLL_SECONDS: Final = 1.0
#: 上げ込みのやり直しの間隔（秒。最後の値を繰り返す）。
RETRY_DELAYS: Final = (30, 60, 120, 300)

#: 研究の保存先の名前を持つ目印のタグ（Mac が起こすときに付ける。本 PR の仮置き）。
BUCKET_TAG: Final = "OdysseyResearchBucket"
BUCKET_NAME: Final = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")

#: 探索の束縛の記録（版のディレクトリと退避した世代。D37 の仮置き 43）。
_BINDING: Final = re.compile(
    r"runs/experiments/[^/]+/v[0-9]+/search(\.[1-9][0-9]*)?/ledger_execution\.json"
)
#: 実験設定のファイルを渡す引数（探索の実行だけが持つ）。
_EXPERIMENT_ARGUMENT: Final = "--experiment"
_CONSOLE_LOG: Final = "console.log"
_LOCAL_LEDGER: Final = Path("research") / "trial_ledger.jsonl"
_REVIEW_LEDGER: Final = Path("research") / "adoption_reviews.jsonl"
_STAGING: Final = "staging/"
#: run の詳細とほかの成果物は上げ、版のディレクトリだけを正本に反映しない処理の種類（元の実験の
#: 再現の仕事。人間の決定 2026-12-14。D37 §5.3.8 の決定 1）。関門のレポートの仕事は、これとは別に
#: 何も反映しない（仮置き 64）。
_NO_VERSION_DIR_REFLECTION: Final = frozenset({"reproduce"})
#: 上の処理の種類の `done.json` にだけ足す印（版のディレクトリへの反映を飛ばした。値は常に真。
#: 人間の決定 2026-12-14。D37 §5.3.8 (8) の点 6）。ほかの処理の種類の `done.json` には書かない。
#: Voyager Research Engine（`parse_done`）は読まない。
VERSION_DIR_SKIPPED: Final = "version_dir_skipped"
_PREPARE_OVER: Final = "準備の枠（起動から 1 時間）を超えた（D37 §5.2 の手順 4）"
#: 基準の実験を取ってくる仮置きの場所（作業場の下。成果物の基点の外）。
_BASELINE_STAGE: Final = "baseline_stage"


#: 台帳の保存先のバケットの名前から、その保存先を読む口を作る（計算機の上では計算機の役割）。
LedgerStoreFactory = Callable[[str], ObjectStore]


class PrepareFailed(Exception):
    """準備（手順 1〜4 と手順 5 の予約の置き直し）が成り立たない（`prepare_failed.json`）。"""


class _BaselineUnavailable(Exception):
    """基準の実験を渡せない（準備の失敗にしない。D45 第18節）。"""


@dataclass(frozen=True, slots=True)
class AgentPaths:
    """計算機の上の場所（リポジトリの取り出しと作業場）。"""

    repo: Path
    work: Path

    @property
    def out(self) -> Path:
        """成果物の基点（`{out}`。この下に `runs/`）。"""
        return self.work / "out"

    @property
    def snapshots(self) -> Path:
        """snapshot の基点（`{snapshots}`）。スワップの値の版は既定どおりその親の下。"""
        return self.work / "data" / "snapshots"

    @property
    def swap_tables(self) -> Path:
        return self.work / "data" / "swap_tables"

    @property
    def spread_tables(self) -> Path:
        """幅の表の版。コマンドの既定どおり、snapshot の基点の親の下（D50 第6.1節）。"""
        return self.work / "data" / "spread_tables"

    @property
    def records(self) -> Path:
        """仕事の記録（`jobs/<id>/records/` に上げる）。"""
        return self.work / "records"

    @property
    def aws(self) -> Path:
        return self.work / "aws"


def shutdown_minutes(time_limit_seconds: int) -> int:
    """コマンドを起動した時点から電源を切る予約までの分（D37 §5.2 の手順 5）。"""
    total = time_limit_seconds + CHARTS_WINDOW_SECONDS + UPLOAD_SECONDS + SHUTDOWN_MARGIN_SECONDS
    return math.ceil(total / 60)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def distributions_sha256() -> str:
    """配布物（名前と版）の一覧の SHA-256（`started.json` に書く）。"""
    rows = sorted(
        f"{dist.metadata['Name']}=={dist.version}" for dist in importlib_metadata.distributions()
    )
    return listing_digest({row: "" for row in rows})


def max_rss_bytes() -> int:
    """終わった子のプロセスの最大の常駐メモリ（Linux の `ru_maxrss` はキロバイト）。"""
    return int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss) * 1024


def _git_head(repo: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError:
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _signal_group(group: int, sig: signal.Signals) -> None:
    """プロセスグループに信号を送る（もう誰もいなければ何もしない）。"""
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        pass


def _planned_result(
    ran: _Ran, total: UploadResult, failures: Sequence[Mapping[str, str]]
) -> dict[str, Any]:
    """版のディレクトリの反映が済んだときの仕事の結果（`done.json` と同じ名前の項目。種類だけ）。

    run の詳細とほかの成果物は反映の前に上げ終えているので、反映の計画を書く時に決まっている
    （D37 §5.3.3 の 2027-01-01 の注記。`reflect` の説明）。
    """
    kinds = [item["kind"] for item in failures]
    kinds += [FAILURE_UNSUPPORTED_FILE for _ in total.unsupported]
    kinds += [FAILURE_INCOMPLETE_RUN for _ in total.incomplete]
    return {
        "status": STATUS_FAILED if kinds else STATUS_OK,
        "failures": [{"kind": kind} for kind in kinds],
        "exit_code": ran.exit_code,
        "timed_out": ran.timed_out,
        "conflicts": [{"kind": item["kind"]} for item in total.conflicts],
    }


def _group_alive(group: int) -> bool:
    """プロセスグループにまだ誰かいるか（信号 0 で確かめる）。"""
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _require_complete_run(run_dir: Path, shown: str) -> None:
    """基準の run の詳細が書き終わっているか（手順 7 の上げ込みと同じ見方。D45 第18節）。

    `manifest.json` と `result.json` が JSON の対応表として読め、評価の成果物ごとに
    `evaluation.json` の `result_digest` が読めること。欠けていれば `_BaselineUnavailable`
    （手順 7 が書きかけの run として `failures` に載せ、カードを失敗にしないため）。
    """
    if not (run_dir / RUN_MANIFEST).is_file():
        raise _BaselineUnavailable(f"基準の run の詳細 {shown} が無い（{RUN_MANIFEST} が無い）")
    for name in (RUN_MANIFEST, RUN_RESULT):
        try:
            payload = json.loads((run_dir / name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            raise _BaselineUnavailable(f"基準の run の詳細 {shown} の {name} が読めない")
    eval_root = run_dir / EVALUATION_DIRECTORY
    if eval_root.is_dir():
        for eval_dir in sorted(eval_root.iterdir()):
            try:
                evaluation_result_digest(eval_dir)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise _BaselineUnavailable(
                    f"基準の run の詳細 {shown} の評価の成果物が読めない: {exc}"
                ) from exc


def _first_missing_dir(root: Path, directory: Path) -> Path | None:
    """`root` から `directory` までのうち、まだ無い一番上のディレクトリ（全部あれば `None`）。"""
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        if not current.exists():
            return current
    return None


def _sha_or_none(path: Path) -> str | None:
    try:
        return file_sha256(path)
    except OSError:
        return None


@dataclass(slots=True)
class _Fetched:
    """取ってきた入力（成果物の基点からの相対の名前と SHA-256）と、版のディレクトリの記録。"""

    inputs: dict[str, str] = field(default_factory=dict)
    baseline: dict[str, Baseline] = field(default_factory=dict)
    #: 基準の実験を渡せたか（`done.json` の `baseline`。基準の実験の無い仕事では `None`）。
    #: 上の `baseline` はその仕事の版のディレクトリの記録で、基準の実験とは別。
    baseline_delivery: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class LedgerRead:
    """S3 の台帳の物の 1 回の読み（`etag` は物が無ければ空。読めなければ `error`）。"""

    etag: str = ""
    error: str | None = None


def ledger_check(
    declaration: TrialLedgerStoreDeclaration,
    before: LedgerRead | None,
    after: LedgerRead | None,
) -> dict[str, str]:
    """S3 の台帳の前後の比べ（`done.json` の `s3_trial_ledger`。D37 §5.2.1 の 12）。

    `None` は読む口が無いこと。読めなかったときは「確かめられなかった」（`unverified`）にし、
    「変化なし」と同じにしない。記録だけで、失敗にはしない。
    """
    if declaration.kind is not TrialLedgerStoreKind.S3:
        return {"state": LEDGER_LOCAL_STORE, "detail": "台帳の保存先の宣言が手元のファイル"}
    reads: list[tuple[str, LedgerRead]] = []
    for moment, read in (("前", before), ("後", after)):
        if read is None or read.error is not None:
            reason = "台帳の保存先を読む口が無い" if read is None else read.error
            return {
                "state": LEDGER_UNVERIFIED,
                "detail": f"コマンドの{moment}に S3 の台帳を読めなかった: {reason}",
            }
        reads.append((moment, read))
    if reads[0][1].etag == reads[1][1].etag:
        return {"state": LEDGER_UNCHANGED, "detail": ""}
    return {"state": LEDGER_CHANGED, "detail": "S3 の台帳の物の ETag が変わった"}


@dataclass(slots=True)
class _Ran:
    exit_code: int
    timed_out: bool


class Agent:
    """1 つの仕事を実行する計算機の係。"""

    def __init__(
        self,
        *,
        job_id: str,
        store: ObjectStore,
        system: System,
        paths: AgentPaths,
        odyssey: Sequence[str] = ("uv", "run", "--frozen", "odyssey-fx"),
        environ: Mapping[str, str] | None = None,
        rss: Callable[[], int] = max_rss_bytes,
        ledger_store: LedgerStoreFactory | None = None,
    ) -> None:
        self.job_id = job_id
        self.store = store
        self.system = system
        self.paths = paths
        self.odyssey = tuple(odyssey)
        self.environ = dict(os.environ if environ is None else environ)
        self.rss = rss
        self.ledger_store = ledger_store

    # --- 印 ---------------------------------------------------------------------------------

    def _key(self, name: str) -> str:
        return job_key(self.job_id, name)

    def _prepare_failed(self, reason: str) -> int:
        payload = {"job_id": self.job_id, "reason": reason, "at_utc": _iso(self.system.now())}
        try:
            self.store.put_bytes(self._key(PREPARE_FAILED_FILE), _json_bytes(payload))
        except StoreError as exc:
            print(f"prepare_failed を上げられない: {exc}", file=sys.stderr, flush=True)
        print(f"準備が成り立たない: {reason}", file=sys.stderr, flush=True)
        return EXIT_PREPARE_FAILED

    def _started(self, boot: datetime) -> None:
        facts = self.system.instance_facts()
        payload = {
            "job_id": self.job_id,
            "started_at_utc": _iso(self.system.now()),
            "boot_at_utc": _iso(boot),
            **facts,
            "distributions_sha256": distributions_sha256(),
        }
        self.store.put_bytes(self._key(STARTED_FILE), _json_bytes(payload))

    # --- 手順 ------------------------------------------------------------------------------

    def run(self) -> int:
        """手順 1〜8 を行い、終了コードを返す（起動の手順がその後に電源を切る）。"""
        try:
            boot = self.system.boot_time()
            self._started(boot)
        except (StoreError, SystemError_) as exc:
            print(f"準備ができた印を上げられない: {exc}", file=sys.stderr, flush=True)
            return EXIT_NO_MARKER
        try:
            job = self._read_job()
            fetched = self._fetch(job, deadline=boot + timedelta(seconds=PREPARE_SECONDS))
            declaration = self._ledger_declaration()
            environ = self._command_environ(declaration)
            self._reschedule_shutdown(job)
        except PrepareFailed as exc:
            return self._prepare_failed(str(exc))
        ledger_before = _sha_or_none(self.paths.repo / _LOCAL_LEDGER)
        s3_before = self._read_s3_ledger(declaration)
        ran = self._execute(job, environ)
        s3_ledger = ledger_check(declaration, s3_before, self._read_s3_ledger(declaration))
        return self._reflect_with_retries(job, fetched, ran, ledger_before, s3_ledger)

    def _read_job(self) -> JobSpec:
        try:
            data = self.store.read(self._key(JOB_FILE))
        except StoreError as exc:
            raise PrepareFailed(f"仕事の書式を読めない: {exc}") from exc
        if data is None:
            raise PrepareFailed(f"仕事の書式 {self._key(JOB_FILE)} が無い")
        try:
            job = parse_job(data, expected_job_id=self.job_id)
        except JobError as exc:
            raise PrepareFailed(str(exc)) from exc
        head = _git_head(self.paths.repo)
        if head != job.commit:
            raise PrepareFailed(
                f"取り出したコミット {head} が仕事の書式のコミット {job.commit} と違う"
                "（D37 §5.2 の手順 2）"
            )
        return job

    def _download_prefix(
        self,
        prefix: str,
        target: Path,
        *,
        deadline: datetime,
        record: Callable[[str, str, str], None] | None = None,
    ) -> int:
        """接頭辞の下の物を全部 `target` の下に取ってくる。取ってきた数を返す。"""
        count = 0
        for info in self.store.list(prefix):
            name = info.key[len(prefix) :]
            if not name or name.endswith("/"):
                continue
            sha = self.store.download(info.key, local_path(target, name))
            if record is not None:
                record(name, sha, info.etag)
            count += 1
            if self.system.now() > deadline:
                raise PrepareFailed(_PREPARE_OVER)
        return count

    def _require_same_spread_tables(self, job: JobSpec) -> None:
        """実験設定が使う幅の表と、仕事の書式の一覧が同じか（D37 §6.5.2）。

        書き手（Voyager Research Engine）が幅の表を知らない古い版でも、表なしで実行を始めないための
        検証。
        """
        name = experiment_path(job.version_dir.experiment, job.version_dir.version)
        if _EXPERIMENT_ARGUMENT in job.argv[:-1]:
            name = job.argv[job.argv.index(_EXPERIMENT_ARGUMENT) + 1]
        try:
            config = yaml.safe_load((self.paths.repo / name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise PrepareFailed(f"実験設定 {name} を読めない（{type(exc).__name__}）") from exc
        if not isinstance(config, dict):
            raise PrepareFailed(f"実験設定 {name} が対応表でない")
        if experiment_spread_tables(config) != job.spread_tables:
            raise PrepareFailed(
                f"実験設定 {name} が使う幅の表と、仕事の書式の一覧が違う（表なしでは実行しない。"
                "D37 §6.5.2）"
            )

    def _fetch_spread_table(self, version: str, *, deadline: datetime) -> None:
        """幅の表の版を取ってくる（D37 §6.5.1）。名前と記録を確かめてから値を取ってくる。"""
        prefix = f"{SPREAD_TABLES_PREFIX}{version}/"
        names = [info.key[len(prefix) :] for info in self.store.list(prefix)]
        require_transfer_names(version, names)
        data = self.store.read(prefix + MANIFEST_FILE)
        if data is None:
            raise PrepareFailed(f"幅の表の版 {version} の記録が研究の保存先に無い")
        expected = transferable_table_sha256(version, data)
        target = self.paths.spread_tables / version
        try:
            target.mkdir(parents=True, exist_ok=True)
            (target / MANIFEST_FILE).write_bytes(data)
            if self.store.download(prefix + TABLE_FILE, target / TABLE_FILE) != expected:
                raise PrepareFailed(f"幅の表の版 {version} の {TABLE_FILE} が記録の SHA-256 と違う")
            if self.system.now() > deadline:
                raise PrepareFailed(_PREPARE_OVER)
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise

    def _fetch(self, job: JobSpec, *, deadline: datetime) -> _Fetched:
        fetched = _Fetched()
        out = self.paths.out
        try:
            self._require_same_spread_tables(job)
            for table in job.spread_tables:
                self._fetch_spread_table(table, deadline=deadline)
            for snapshot in job.snapshots:
                if not self._download_prefix(
                    f"data/snapshots/{snapshot}/",
                    self.paths.snapshots / snapshot,
                    deadline=deadline,
                ):
                    raise PrepareFailed(f"snapshot {snapshot} が研究の保存先に無い")
            for table in job.swap_tables:
                if not self._download_prefix(
                    f"data/swap_tables/{table}/", self.paths.swap_tables / table, deadline=deadline
                ):
                    raise PrepareFailed(f"スワップの値の版 {table} が研究の保存先に無い")
            version_dir = job.version_dir
            relative = str(version_dir.relative)

            def keep(name: str, sha: str, etag: str) -> None:
                fetched.baseline[name] = Baseline(sha256=sha, etag=etag)
                fetched.inputs[f"{relative}/{name}"] = sha

            self._download_prefix(
                version_dir.remote_prefix(job.output_prefix),
                out / relative,
                deadline=deadline,
                record=keep,
            )
            (out / relative).mkdir(parents=True, exist_ok=True)
            listed = {name: entry.sha256 for name, entry in fetched.baseline.items()}
            if listing_digest(listed) != version_dir.listing_digest:
                raise PrepareFailed(
                    "版のディレクトリの一覧のダイジェストが仕事の書式と違う（D37 §5.2 の手順 4）"
                )
            for run_id in job.runs:
                prefix = f"runs/{run_id}/"

                def keep_run(name: str, sha: str, _etag: str, prefix: str = prefix) -> None:
                    fetched.inputs[prefix + name] = sha

                self._download_prefix(
                    prefix, out / "runs" / run_id, deadline=deadline, record=keep_run
                )
                if prefix + RUN_MANIFEST not in fetched.inputs:
                    raise PrepareFailed(f"元の run の詳細 {prefix} が無い（{RUN_MANIFEST} が無い）")
            if job.experiment_bindings:
                own = f"{relative}/"
                for info in self.store.list("runs/experiments/"):
                    if not _BINDING.fullmatch(info.key) or info.key.startswith(own):
                        continue
                    sha = self.store.download(info.key, local_path(out, info.key))
                    fetched.inputs[info.key] = sha
                    if self.system.now() > deadline:
                        raise PrepareFailed(_PREPARE_OVER)
        except SpreadTransferRefused as exc:
            raise PrepareFailed(str(exc)) from exc
        except (StoreError, ValueError, OSError) as exc:
            raise PrepareFailed(f"入力を取ってこられない: {exc}") from exc
        if job.baseline is not None:
            fetched.baseline_delivery = self._fetch_baseline(job.baseline, fetched, deadline)
        return fetched

    def _fetch_baseline(
        self, baseline: BaselineSpec, fetched: _Fetched, deadline: datetime
    ) -> dict[str, str]:
        """基準の実験を取ってくる（D45 第18節）。`done.json` の `baseline` の中身を返す。

        仮置きの場所に全部を取ってきて確かめてから、成果物の基点の下に移す。渡せないときは
        仮置きの場所を捨て、準備の失敗にせずに理由を返す（基準の実験なしでコマンドを実行する）。
        そのときは基準の実験の版のディレクトリに理由のファイルを置く（`_write_not_delivered`）。
        """
        stage = self.paths.work / _BASELINE_STAGE
        shutil.rmtree(stage, ignore_errors=True)
        try:
            staged = self._stage_baseline(baseline, stage, deadline)
            self._move_baseline(stage, staged, fetched)
        except (_BaselineUnavailable, StoreError, ValueError, OSError) as exc:
            reason = str(exc)
            if isinstance(exc, StoreError):
                reason = f"保存先から取ってこられない: {exc}"
            print(f"基準の実験を渡さない: {reason}", file=sys.stderr, flush=True)
            self._write_not_delivered(baseline, reason, fetched)
            return {
                "experiment": baseline.experiment,
                "state": BASELINE_NOT_DELIVERED,
                "detail": reason,
            }
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        return {"experiment": baseline.experiment, "state": BASELINE_DELIVERED, "detail": ""}

    def _write_not_delivered(self, baseline: BaselineSpec, reason: str, fetched: _Fetched) -> None:
        """基準の実験の版のディレクトリに理由のファイルを置き、取ってきた入力に足す。

        カードの基準との比べが「出せない（基準の実験を渡せなかった（理由））」になる
        （`baseline_source.FileSystemBaselineSource.lookup`。人間の決定 2026-12-20）。取ってきた
        入力に足すので、手順 7 ではどこにも上げない。置けなければ書きかけを消し、誤りを残して
        進める（比べは理由なしの「まだ無い」になるだけで、カードは止めない）。
        """
        name = f"{baseline.relative}/{NOT_DELIVERED_FILE}"
        payload = {"schema_version": 1, "experiment": baseline.experiment, "reason": reason}
        data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        target = local_path(self.paths.out, name)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            # 入力に足さない書きかけが手順 7 で正本に上がらないよう消す。
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
            print(f"基準の実験を渡せなかった理由を置けない: {exc}", file=sys.stderr, flush=True)
            return
        fetched.inputs[name] = hashlib.sha256(data).hexdigest()

    def _stage_one(self, key: str, stage: Path, name: str, deadline: datetime) -> str:
        if self.system.now() > deadline:
            raise _BaselineUnavailable("準備の枠（起動から 1 時間）を超えた")
        return self.store.download(key, local_path(stage, name))

    def _stage_baseline(
        self, baseline: BaselineSpec, stage: Path, deadline: datetime
    ) -> dict[str, str]:
        """仮置きの場所に取ってきて確かめる。成果物の基点からの相対の名前と SHA-256 を返す。"""
        staged: dict[str, str] = {}
        relative = str(baseline.relative)
        prefix = baseline.remote_prefix()
        listed: dict[str, str] = {}
        for info in self.store.list(prefix):
            name = info.key[len(prefix) :]
            if not name or name.endswith("/"):
                continue
            sha = self._stage_one(info.key, stage, f"{relative}/{name}", deadline)
            listed[name] = sha
            staged[f"{relative}/{name}"] = sha
        if not listed:
            raise _BaselineUnavailable("基準の実験の版のディレクトリが保存先に無い（一覧が空）")
        if listing_digest(listed) != baseline.listing_digest:
            raise _BaselineUnavailable("基準の実験の版のディレクトリの一覧のダイジェストが違う")
        for run_id in baseline.runs:
            run_prefix = baseline.run_prefix(run_id)
            local = f"runs/{run_id}/"
            for info in self.store.list(run_prefix):
                name = info.key[len(run_prefix) :]
                if not name or name.endswith("/"):
                    continue
                staged[local + name] = self._stage_one(info.key, stage, local + name, deadline)
            _require_complete_run(stage / "runs" / run_id, local)
        if self.system.now() > deadline:
            raise _BaselineUnavailable("準備の枠（起動から 1 時間）を超えた")
        return staged

    def _move_baseline(self, stage: Path, staged: Mapping[str, str], fetched: _Fetched) -> None:
        """確かめた物を成果物の基点の下に移し、取ってきた入力に足す（手順 7 で上げない）。

        同じ名前の物（探索の束縛の記録）は上書きする。途中で移せなくなったら、移した物のうち
        前から無かった物と、移すために作ったディレクトリを消して入力からも外す（中途半端な基準の
        実験をコマンドに見せず、空の run の詳細を手順 7 で書きかけの run にしない）。
        """
        out = self.paths.out
        moved: list[str] = []
        created: list[Path] = []
        try:
            for name, sha in sorted(staged.items()):
                target = local_path(out, name)
                existed = target.exists()
                missing = _first_missing_dir(out, target.parent)
                if missing is not None:
                    created.append(missing)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(local_path(stage, name), target)
                fetched.inputs[name] = sha
                if not existed:
                    moved.append(name)
        except OSError:
            for name in moved:
                local_path(out, name).unlink(missing_ok=True)
                fetched.inputs.pop(name, None)
            for directory in reversed(created):
                shutil.rmtree(directory, ignore_errors=True)
            raise

    def _ledger_declaration(self) -> TrialLedgerStoreDeclaration:
        try:
            return load_trial_ledger_store(self.paths.repo)
        except ConfigError as exc:
            raise PrepareFailed(f"台帳の保存先の宣言を読めない: {exc}") from exc

    def _read_s3_ledger(self, declaration: TrialLedgerStoreDeclaration) -> LedgerRead | None:
        """S3 の台帳の物の ETag を読む（宣言が手元のファイルなら読まない。上の説明）。

        読む口が無ければ `None`、読めなければ `error` つき（どちらも「確かめられなかった」）。
        """
        if declaration.kind is not TrialLedgerStoreKind.S3 or declaration.s3 is None:
            return LedgerRead()
        if self.ledger_store is None:
            return None
        try:
            head = self.ledger_store(declaration.s3.bucket).head(TRIAL_LEDGER_OBJECT_KEY)
        except StoreError as exc:
            return LedgerRead(error=str(exc))
        return LedgerRead(etag="" if head is None else head.etag)

    def _command_environ(self, declaration: TrialLedgerStoreDeclaration) -> dict[str, str]:
        """コマンドに渡す環境変数（試行台帳の名乗り。上の説明）。"""
        environ = environ_without_aws_credentials(self.environ)
        self.paths.aws.mkdir(parents=True, exist_ok=True)
        config = self.paths.aws / "config"
        credentials = self.paths.aws / "credentials"
        lines = []
        if declaration.kind is TrialLedgerStoreKind.S3 and declaration.s3 is not None:
            if declaration.s3.profile is not None:
                lines = [f"[profile {declaration.s3.profile}]", f"region = {REGION}"]
        config.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        credentials.write_text("", encoding="utf-8")
        environ["AWS_CONFIG_FILE"] = str(config)
        environ["AWS_SHARED_CREDENTIALS_FILE"] = str(credentials)
        environ["AWS_DEFAULT_REGION"] = REGION
        return environ

    def _markers_dir(self, job: JobSpec) -> Path:
        if job.kind == "run":
            return self.paths.out / str(job.version_dir.relative)
        return self.paths.records

    def _reschedule_shutdown(self, job: JobSpec) -> None:
        """手順 5 の電源を切る予約の置き直し。できなければ準備の失敗（D37 §5.2.1 の 19）。

        置き直せないまま実行すると、起動の手順の最初の予約（起動から 70 分）で、長い仕事は
        上げ込みの前に計算機ごと消える（結果も `done.json` も残らない）。
        """
        try:
            self.system.schedule_shutdown(shutdown_minutes(job.time_limit_seconds))
        except SystemError_ as exc:
            raise PrepareFailed(
                f"電源を切る予約を置き直せない（D37 §5.2 の手順 5）。コマンドを実行しない: {exc}"
            ) from exc

    def _execute(self, job: JobSpec, environ: Mapping[str, str]) -> _Ran:
        """手順 5・6（コマンドの起動・時間の上限・終了の記録）。予約は置き直し済み。

        図の段は実行しない（D41 §5 の 3・4）。`job.charts` が真でも読まない。
        """
        markers = self._markers_dir(job)
        markers.mkdir(parents=True, exist_ok=True)
        self.paths.records.mkdir(parents=True, exist_ok=True)
        (markers / "started_at_utc.txt").write_text(_iso(self.system.now()) + "\n", "utf-8")
        args = job.command_args(
            repo=str(self.paths.repo), out=str(self.paths.out), snapshots=str(self.paths.snapshots)
        )
        start = self.system.monotonic()
        timed_out = False
        with (markers / _CONSOLE_LOG).open("wb") as console:
            try:
                process = subprocess.Popen(
                    [*self.odyssey, *args],
                    cwd=self.paths.repo,
                    env=dict(environ),
                    stdin=subprocess.DEVNULL,
                    stdout=console,
                    stderr=subprocess.STDOUT,
                    process_group=0,
                )
            except OSError as exc:
                console.write(f"コマンドを起動できない: {exc}\n".encode())
                code = EXIT_NOT_STARTED
            else:
                code, timed_out = self._wait(process, start, job.time_limit_seconds)
        elapsed = self.system.monotonic() - start
        (markers / "time.log").write_text(
            f"{elapsed:.2f} real\n{self.rss()} maximum resident set size\n", encoding="utf-8"
        )
        (markers / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
        (markers / "finished_at_utc.txt").write_text(_iso(self.system.now()) + "\n", "utf-8")
        return _Ran(exit_code=code, timed_out=timed_out)

    def _wait(self, process: subprocess.Popen[bytes], start: float, limit: int) -> tuple[int, bool]:
        """終わるのを待つ。上限を超えたらプロセスグループを終わらせる（D37 §5.5）。"""
        while (code := process.poll()) is None:
            if self.system.monotonic() - start > limit:
                self._terminate(process)
                return EXIT_TIMED_OUT, True
            self.system.sleep(POLL_SECONDS)
        return code, False

    def _terminate(self, process: subprocess.Popen[bytes]) -> None:
        """プロセスグループに `SIGTERM`、猶予の後もグループに残る物があれば `SIGKILL`（D37 §5.5）。

        先頭のプロセスの終わりではなく、グループ全体が消えたかで猶予を打ち切る。先頭が `SIGTERM` で
        先に終わっても、`SIGTERM` を無視する子が残っていれば猶予の後にグループごと強制終了してから
        反映へ進む（PR #324 の Codex の 3 巡目の指摘）。
        """
        group = process.pid
        _signal_group(group, signal.SIGTERM)
        deadline = self.system.monotonic() + TERMINATE_GRACE_SECONDS
        while True:
            process.poll()  # 先頭を刈り取る（刈り取るまではグループに残って見える）
            if not _group_alive(group):
                break
            if self.system.monotonic() >= deadline:
                _signal_group(group, signal.SIGKILL)
                break
            self.system.sleep(TERMINATE_POLL_SECONDS)
        process.wait()

    # --- 手順 7・8 ----------------------------------------------------------------------------

    def _reflect_with_retries(
        self,
        job: JobSpec,
        fetched: _Fetched,
        ran: _Ran,
        ledger_before: str | None,
        s3_ledger: Mapping[str, str],
    ) -> int:
        deadline = self.system.monotonic() + UPLOAD_SECONDS
        attempt = 0
        while True:
            try:
                status = self._reflect(job, fetched, ran, ledger_before, s3_ledger)
            except (StoreError, OSError) as exc:
                delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
                attempt += 1
                print(f"反映できない（{attempt} 回目）: {exc}", file=sys.stderr, flush=True)
                if self.system.monotonic() + delay > deadline:
                    print("上げ込みの枠（1 時間）を超えるので打ち切る", file=sys.stderr, flush=True)
                    return EXIT_REFLECT_GAVE_UP
                self.system.sleep(delay)
                continue
            break
        self._cleanup_staging()
        return EXIT_FAILED if status == STATUS_FAILED else EXIT_DONE

    def _reflect(
        self,
        job: JobSpec,
        fetched: _Fetched,
        ran: _Ran,
        ledger_before: str | None,
        s3_ledger: Mapping[str, str],
    ) -> str:
        """手順 7（反映と `done.json`）。`done.json` の `status` を返す。

        上げきれない物があれば `failures` に書き、`status` を `failed` にする（D37 §5.2.1 の
        16）。完成した物の反映は、コマンドが失敗したときと同じく行う。
        """
        total = UploadResult()
        conflicts: list[dict[str, str]] = []
        failures: list[dict[str, str]] = []
        version_dir = job.version_dir
        relative = str(version_dir.relative)
        local_vd = self.paths.out / relative
        if job.kind != "report":  # 関門のレポートの仕事は正本に反映しない（仮置き 64）。
            if not ran.timed_out:  # 時間の上限のときは版のディレクトリだけ（仮置き 47）。
                staging = self._key(_STAGING)
                try:
                    total.add(
                        upload_runs(
                            self.store,
                            out_root=self.paths.out,
                            output_prefix=job.output_prefix,
                            staging_prefix=staging,
                            inputs=fetched.inputs,
                        )
                    )
                    total.add(
                        upload_other_outputs(
                            self.store,
                            out_root=self.paths.out,
                            output_prefix=job.output_prefix,
                            inputs=fetched.inputs,
                            skip_prefixes=(relative + "/",),
                            exclude_names=frozenset({_CONSOLE_LOG}),
                        )
                    )
                except ValueError as exc:  # pragma: no cover - 単位ごとに unsupported に残る
                    failures.append(
                        {"kind": FAILURE_UNSUPPORTED_FILE, "path": "", "detail": str(exc)}
                    )
            self._keep_failed_units(job, total.failed_units)
            # 元の実験の再現の仕事は、版のディレクトリの反映（と記録との比べ）だけを飛ばす。
            # 上の run の詳細とほかの成果物（再現の出力）は上げた（D37 §5.3.8 の決定 1）。
            if job.kind not in _NO_VERSION_DIR_REFLECTION:
                outcome = reflect_version_dir(
                    self.store,
                    local_dir=local_vd,
                    remote_prefix=version_dir.remote_prefix(job.output_prefix),
                    baseline=fetched.baseline,
                    plan_key=self._key(REFLECT_PLAN_FILE),
                    result=_planned_result(ran, total, failures),
                )
                if outcome.conflict is not None:
                    conflicts.append(
                        {
                            "kind": "VERSION_DIR_CONFLICT",
                            "path": relative,
                            "detail": outcome.conflict,
                        }
                    )
                if outcome.unsupported is not None:
                    failures.append(
                        {
                            "kind": FAILURE_UNSUPPORTED_FILE,
                            "path": relative,
                            "detail": outcome.unsupported,
                        }
                    )
                if outcome.conflict is not None or outcome.unsupported is not None:
                    self._put_tree(local_vd, self._key("version_dir/"))
                total.objects += outcome.objects
                total.size += outcome.size
        # ふつうのファイルでない物（リンクなど）は、その単位だけ上げずに残っている（ほかは上げた）。
        # 保存先の正本との食い違いではないので、食い違いの識別子にしない（D37 §5.2.1 の 16）。
        failures.extend(
            {"kind": FAILURE_UNSUPPORTED_FILE, "path": item["path"], "detail": item["detail"]}
            for item in total.unsupported
        )
        failures.extend(
            {
                "kind": FAILURE_INCOMPLETE_RUN,
                "path": path,
                "detail": "書き終わりの印がそろわないので上げていない（D37 §5.2.1 の 16）",
            }
            for path in total.incomplete
        )
        self._put_tree(self.paths.records, self._key("records/"))
        extra = self._extra_copies(job, ledger_before)
        status = STATUS_FAILED if failures else STATUS_OK
        payload = {
            "job_id": job.job_id,
            "kind": job.kind,
            "status": status,
            "failures": failures,
            "exit_code": ran.exit_code,
            "timed_out": ran.timed_out,
            "time_limit_seconds": job.time_limit_seconds,
            # 図の段は止めた（D41 §5 の 3・4）。項目は `done.json` の形の互換のために残す。
            "charts_exit_code": None,
            "reflected": {"objects": total.objects, "bytes": total.size},
            **({VERSION_DIR_SKIPPED: True} if job.kind in _NO_VERSION_DIR_REFLECTION else {}),
            "conflicts": [*total.conflicts, *conflicts],
            "incomplete_runs": total.incomplete,
            **(
                {} if fetched.baseline_delivery is None else {"baseline": fetched.baseline_delivery}
            ),
            **extra,
            "s3_trial_ledger": dict(s3_ledger),
            "finished_at_utc": _iso(self.system.now()),
        }
        self.store.put_bytes(self._key(DONE_FILE), _json_bytes(payload))
        return status

    def _keep_failed_units(self, job: JobSpec, failed_units: Mapping[str, Path]) -> None:
        """確定単位の検査に落ちた run の失敗診断（D06 §4.4）を、この仕事の保存先にだけ残す。

        画面の文が指す `runs/<run_id>/` は計算機と一緒に消えるので、本当の保存先を `time.log` に
        1 行書く（この後の反映で、版のディレクトリか `records/` と一緒に上がる）。
        """
        for name, path in sorted(failed_units.items()):
            key = self._key(f"failed_units/{name}")
            self.store.put_file(key, path, file_sha256(path))
            log = self._markers_dir(job) / "time.log"
            text = log.read_text(encoding="utf-8") if log.exists() else ""
            line = f"failed commit unit diagnostics: {key}\n"
            if line not in text:  # 反映のやり直しで 2 度書かない
                log.write_text(text + line, encoding="utf-8")

    def _put_tree(self, directory: Path, prefix: str) -> None:
        """ディレクトリの中身を仕事の保存先に上げる（`console.log` は上げない）。"""
        if not directory.is_dir():
            return
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or path.is_symlink() or path.name == _CONSOLE_LOG:
                continue
            name = path.relative_to(directory).as_posix()
            self.store.put_file(prefix + name, path, file_sha256(path))

    def _extra_copies(self, job: JobSpec, ledger_before: str | None) -> dict[str, bool]:
        """審査台帳の写し（審査の仕事）と、手元の試行台帳が変わったときの写し（本 PR の仮置き）。"""
        review = self.paths.repo / _REVIEW_LEDGER
        if job.kind == "review" and review.is_file():
            self.store.put_file(self._key("adoption_reviews.jsonl"), review, file_sha256(review))
        ledger = self.paths.repo / _LOCAL_LEDGER
        changed = _sha_or_none(ledger) != ledger_before
        if changed and ledger.is_file():
            self.store.put_file(self._key("local_trial_ledger.jsonl"), ledger, file_sha256(ledger))
        return {"local_trial_ledger_changed": changed}

    def _cleanup_staging(self) -> None:
        """`jobs/<id>/staging/` を消す（`done.json` の後。失敗しても仕事の結果は変えない）。"""
        try:
            for info in self.store.list(self._key(_STAGING)):
                self.store.delete(info.key)
        except StoreError as exc:
            print(f"staging を消せない（残る）: {exc}", file=sys.stderr, flush=True)
