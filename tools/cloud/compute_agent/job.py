"""仕事の書式 `jobs/<仕事の識別子>/job.json` と、仕事の置き場の中の名前（D37 §5.1 の 4）。

仕事の書式は Mac（実行器、または手で 1 本出す道具 `tools.cloud.one_job`）が書き、計算機の係が読む。
中身は、処理の種類・コミット・走らせるコマンドの引数・取ってくる物の一覧・時間の上限で、成績は
入らない。書式の版は 1（本 PR の仮置き）。知らない項目があれば読まない（書き手と読み手の食い違いを
黙って通さない）。

**引数の置き換え**: コマンドの引数の中の `{repo}`（計算機の上のリポジトリの取り出し）・`{out}`
（成果物の基点。この下に `runs/` を作る）・`{snapshots}`（snapshot の基点 `data/snapshots`）は、
計算機の上の作業用の写しのパスに置き換える（D37 §5.1 の 4「置き場のパスは計算機の上の作業用の写しの
パスに置き換える」）。台帳の置き場は宣言のファイルで決まるので引数に入れない（仮置き 63）。

**成果物の置き先**（本 PR の仮置き）: `output_prefix` が空なら研究の置き場の正本（`runs/…`）に
反映する。`jobs/<仕事の識別子>/out/` なら、その下に同じ形で置く（正本に触れない。本物のデータの
確かめ（D37 §8.2）のように、結果を Mac に取ってきて比べるだけの仕事に使う）。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.domain.experiment import require_experiment_name

__all__ = [
    "CHARTS_KINDS",
    "DONE_FILE",
    "JOB_FILE",
    "JOB_ID",
    "JOB_KINDS",
    "PLACEHOLDERS",
    "PREPARE_FAILED_FILE",
    "REFLECT_PLAN_FILE",
    "SCHEMA_VERSION",
    "STARTED_FILE",
    "JobError",
    "JobSpec",
    "VersionDirSpec",
    "job_key",
    "job_payload",
    "listing_digest",
    "out_prefix",
    "parse_job",
    "validate_spec",
]

#: この実装が読み書きする仕事の書式の版。
SCHEMA_VERSION: Final = 1

#: 仕事の識別子の形（起動の手順の `OdysseyJobId` の確かめと同じ。D37 の仮置き 16）。
JOB_ID: Final = re.compile(r"[A-Za-z0-9._-]{1,128}")
#: コミットの形（40 桁の 16 進。起動の手順の `OdysseyCommit` の確かめと同じ）。
COMMIT: Final = re.compile(r"[0-9a-f]{40}")
#: snapshot の識別子・run の識別子（16 進 64 文字）。
HEX64: Final = re.compile(r"[0-9a-f]{64}")
#: スワップの値の版の名前（`data/swap_tables/<値の版>/` のディレクトリの名前）。
SWAP_TABLE_VERSION: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

#: 処理の種類と、走らせる `odyssey-fx experiment` の部分命令（D37 §5.1 の 4）。
JOB_KINDS: Final[Mapping[str, str]] = {
    "run": "run",
    "reproduce": "reproduce",
    "review": "review",
    "report": "report",
}
#: 図の段（トレードの図）を走らせてよい処理の種類（探索の実行だけ。D37 §5.2 の手順 6）。図の段は
#: 止めた（D41 §5 の 3・4）: 実行器は `charts` に偽だけを書き、計算機の係は真でも図を作らない。
#: 項目と形の検査は、前に書いた仕事の書式との互換のために残す。
CHARTS_KINDS: Final = frozenset({"run"})

#: 引数の中で置き換える名前（上の説明）。
PLACEHOLDERS: Final = ("{repo}", "{out}", "{snapshots}")
_LEFTOVER: Final = re.compile(r"\{[A-Za-z_]+\}")

#: 時間の上限の秒数の範囲（1 分〜7 日。本 PR の仮置き。見積りの式の 2 倍がこの中に入る）。
_TIME_LIMIT_RANGE: Final = (60, 7 * 24 * 3600)
#: 計算機のディスクの大きさ（GiB。型板の 30 GB 〜 権限の上限 200 GB。D37 の仮置き 6）。
_DISK_RANGE: Final = (30, 200)

#: 仕事の置き場（`jobs/<id>/`）の中の物の名前（D37 §5.1・§5.2）。
JOB_FILE: Final = "job.json"
STARTED_FILE: Final = "started.json"
DONE_FILE: Final = "done.json"
PREPARE_FAILED_FILE: Final = "prepare_failed.json"
REFLECT_PLAN_FILE: Final = "reflect_plan.json"

_KEYS: Final = frozenset(
    {
        "schema_version",
        "job_id",
        "kind",
        "commit",
        "argv",
        "output_prefix",
        "version_dir",
        "inputs",
        "time_limit_seconds",
        "charts",
        "disk_gib",
    }
)
_INPUT_KEYS: Final = frozenset({"snapshots", "swap_tables", "runs", "experiment_bindings"})
_VERSION_DIR_KEYS: Final = frozenset({"experiment", "version", "listing_digest"})


class JobError(ValueError):
    """仕事の書式が読めない・成り立たない（計算機の係は `prepare_failed` で終わる）。"""


def job_key(job_id: str, name: str) -> str:
    """研究の置き場の中の `jobs/<仕事の識別子>/<名前>`。"""
    return f"jobs/{job_id}/{name}"


def out_prefix(job_id: str) -> str:
    """正本に触れない仕事の成果物の置き先（`jobs/<仕事の識別子>/out/`。上の説明）。"""
    return job_key(job_id, "out/")


def listing_digest(entries: Mapping[str, str]) -> str:
    """一覧のダイジェスト（物の名前と中身の SHA-256 の並び。D37 §5.3.3、仮置き 52）。

    名前は版のディレクトリからの相対の名前（`/` 区切り）。名前の順に並べた `[名前, SHA-256]` の
    並びを区切りの空白なしの JSON にして SHA-256（16 進 64 文字）。空の一覧にも値がある。
    """
    rows = [[name, entries[name]] for name in sorted(entries)]
    text = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class VersionDirSpec:
    """その仕事の版のディレクトリ（`runs/experiments/<実験>/v<版>/`）と、取ってくる時点の一覧の
    ダイジェスト（D37 §5.1 の 4、§5.2 の手順 4）。"""

    experiment: str
    version: int
    listing_digest: str

    @property
    def relative(self) -> PurePosixPath:
        """成果物の基点からの相対のパス。"""
        return PurePosixPath("runs", "experiments", self.experiment, f"v{self.version}")

    def remote_prefix(self, output_prefix: str) -> str:
        """研究の置き場の中の接頭辞（末尾は `/`）。"""
        return f"{output_prefix}{self.relative}/"


@dataclass(frozen=True, slots=True)
class JobSpec:
    """仕事の書式の中身（D37 §5.1 の 4）。"""

    job_id: str
    kind: str
    commit: str
    argv: tuple[str, ...]
    output_prefix: str
    version_dir: VersionDirSpec
    snapshots: tuple[str, ...]
    swap_tables: tuple[str, ...]
    runs: tuple[str, ...]
    experiment_bindings: bool
    time_limit_seconds: int
    charts: bool
    disk_gib: int

    def command_args(self, *, repo: str, out: str, snapshots: str) -> list[str]:
        """置き換えを済ませた `odyssey-fx` の引数（上の説明）。"""
        values = {"{repo}": repo, "{out}": out, "{snapshots}": snapshots}
        result = []
        for item in self.argv:
            for token, value in values.items():
                item = item.replace(token, value)
            result.append(item)
        return result


def _fail(message: str) -> JobError:
    return JobError(f"仕事の書式が成り立たない: {message}")


def _str_tuple(value: object, name: str, pattern: re.Pattern[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _fail(f"{name} は文字列の並び")
    items = tuple(value)
    for item in items:
        if not pattern.fullmatch(item):
            raise _fail(f"{name} の {item!r} が形に合わない")
    if len(set(items)) != len(items):
        raise _fail(f"{name} に同じ値が 2 つある")
    return items


def _int(value: object, name: str, bounds: tuple[int, int]) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise _fail(f"{name} は整数")
    low, high = bounds
    if not low <= value <= high:
        raise _fail(f"{name} は {low}〜{high}（{value} が与えられた）")
    return value


def _bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _fail(f"{name} は真偽")
    return value


def _argv(value: object, kind: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _fail("argv は文字列の並び")
    argv = tuple(value)
    if len(argv) < 2 or argv[0] != "experiment" or argv[1] != JOB_KINDS[kind]:
        raise _fail(f"argv は `experiment {JOB_KINDS[kind]} …` で始める（処理の種類 {kind}）")
    for item in argv:
        if "\x00" in item:
            raise _fail("argv に NUL を含めない")
        rest = item
        for token in PLACEHOLDERS:
            rest = rest.replace(token, "")
        if _LEFTOVER.search(rest):
            raise _fail(f"argv の {item!r} に知らない置き換えの名前がある")
    return argv


def _version_dir(value: object) -> VersionDirSpec:
    if not isinstance(value, dict) or set(value) != _VERSION_DIR_KEYS:
        raise _fail(f"version_dir の項目は {sorted(_VERSION_DIR_KEYS)}")
    experiment = value["experiment"]
    if not isinstance(experiment, str):
        raise _fail("version_dir.experiment は文字列")
    try:
        require_experiment_name(experiment)
    except KernelValueError as exc:
        raise _fail(f"version_dir.experiment がディレクトリの名前に使えない: {exc}") from exc
    version = _int(value["version"], "version_dir.version", (1, 10**6))
    digest = value["listing_digest"]
    if not isinstance(digest, str) or not HEX64.fullmatch(digest):
        raise _fail("version_dir.listing_digest は 16 進 64 文字")
    return VersionDirSpec(experiment=experiment, version=version, listing_digest=digest)


def parse_job(data: bytes, *, expected_job_id: str) -> JobSpec:
    """`job.json` のバイトを読み、形を確かめる（成り立たなければ `JobError`）。"""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _fail(f"JSON として読めない: {exc}") from exc
    if not isinstance(payload, dict):
        raise _fail("JSON の対応表でない")
    if set(payload) != _KEYS:
        raise _fail(f"項目は {sorted(_KEYS)}（{sorted(payload)} が与えられた）")
    if payload["schema_version"] != SCHEMA_VERSION:
        raise _fail(f"schema_version は {SCHEMA_VERSION}")
    job_id = payload["job_id"]
    if job_id != expected_job_id or not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
        raise _fail(f"job_id {job_id!r} が起動の目印の {expected_job_id!r} と違う")
    kind = payload["kind"]
    if not isinstance(kind, str) or kind not in JOB_KINDS:
        raise _fail(f"kind は {sorted(JOB_KINDS)} のどれか")
    commit = payload["commit"]
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise _fail("commit は 40 桁の 16 進")
    output = payload["output_prefix"]
    if output not in ("", out_prefix(job_id)):
        raise _fail(f"output_prefix は空（正本）か {out_prefix(job_id)!r}")
    inputs = payload["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != _INPUT_KEYS:
        raise _fail(f"inputs の項目は {sorted(_INPUT_KEYS)}")
    charts = _bool(payload["charts"], "charts")
    if charts and kind not in CHARTS_KINDS:
        raise _fail("図の段（charts）は探索の実行（kind run）だけ")
    return JobSpec(
        job_id=job_id,
        kind=kind,
        commit=commit,
        argv=_argv(payload["argv"], kind),
        output_prefix=output,
        version_dir=_version_dir(payload["version_dir"]),
        snapshots=_str_tuple(inputs["snapshots"], "inputs.snapshots", HEX64),
        swap_tables=_str_tuple(inputs["swap_tables"], "inputs.swap_tables", SWAP_TABLE_VERSION),
        runs=_str_tuple(inputs["runs"], "inputs.runs", HEX64),
        experiment_bindings=_bool(inputs["experiment_bindings"], "inputs.experiment_bindings"),
        time_limit_seconds=_int(
            payload["time_limit_seconds"], "time_limit_seconds", _TIME_LIMIT_RANGE
        ),
        charts=charts,
        disk_gib=_int(payload["disk_gib"], "disk_gib", _DISK_RANGE),
    )


def job_payload(spec: JobSpec) -> dict[str, Any]:
    """仕事の書式の JSON の中身（`parse_job` の逆。書き手が使う）。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": spec.job_id,
        "kind": spec.kind,
        "commit": spec.commit,
        "argv": list(spec.argv),
        "output_prefix": spec.output_prefix,
        "version_dir": {
            "experiment": spec.version_dir.experiment,
            "version": spec.version_dir.version,
            "listing_digest": spec.version_dir.listing_digest,
        },
        "inputs": {
            "snapshots": list(spec.snapshots),
            "swap_tables": list(spec.swap_tables),
            "runs": list(spec.runs),
            "experiment_bindings": spec.experiment_bindings,
        },
        "time_limit_seconds": spec.time_limit_seconds,
        "charts": spec.charts,
        "disk_gib": spec.disk_gib,
    }


def validate_spec(spec: JobSpec) -> JobSpec:
    """書き手が組み立てた仕事を、読み手と同じ確かめに通す（往復して同じものを返す）。"""
    data = json.dumps(job_payload(spec), ensure_ascii=False).encode("utf-8")
    return parse_job(data, expected_job_id=spec.job_id)
