"""事前スクリーニング（D46）を Voyager Research Engine に組み込むための小さな部品（D46 §5.4・§8.2・
§9.1、実装 PR 4）。

- **設定**（決定 D46-P20）: `configs/runner/screening.yaml`。人間が PR の merge で変える（定型 PR
  では変えない）。Voyager Research Engine は**カードを取り出す時点（T1）**の `origin/main` の
  ファイルの保存先・コミット・SHA-256 をカードの状態に保存し（`config_record`）、版 1 の事前登録の
  注記に設定の写しを入れる（`prereg_copy`）。事前スクリーニングの対象かを決める時点（TS1）と結果を
  当てる時点（TS3）は、保存したコミットからファイルを読み直し、ダイジェストで照合して使う
  （`settings_at`。D46 §8.2 の「設定を固定する時点」）。取り出した後に設定が変わっても、
  そのカードには取り出しの時点の設定を当てる。
- **扱いの形**: いまは「表示だけ」（`display_only`）だけを受ける（決定 D46-1 (a)。線は置かない。
  `line` は `null` だけ）。線で落とす・人間に問う形は、線を入れる PR が足す（D46 §5.2）。ほかの値・
  知らないキー・壊れた YAML は `ToolFailure`（取り出しをしない。黙って無効に倒さない）。
- **試みの保存先**（D46 §8.2 の「試みごとの置き場」）: 試み 1 回ごとに別のディレクトリ
  （`attempts/<試みの番号>/`）。起動の記録 `launch.json` を排他に作れたときだけ事前スクリーニングを
  起動し（`create_launch_record`）、起動した包みのプロセスグループの先頭の識別子を記録に書き足す
  （`complete_launch_record`）。正常の終わり（es1）は、今の試みの終了コードが 0 で、同じ保存先の
  `screening.json` が読め、その試みの番号と起動の記録の識別子が今の試みと一致するときだけ当てる
  （`read_outcome`）。
- **司令塔が読む物に成績を入れない**（ADR-0041 第2項、D46 §9.1・§9.2）: 状態に写すのは、成果物の
  状態（出せた・出せない）・分類の名前・試行の数・コンパイルが拒否した試行の数・時間・
  最大メモリだけ。平均・順位・合図の件数は写さない。

本モジュールはファイルと文字列だけを扱い、実時計・プロセス・ネットワークに触れない。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure

__all__ = [
    "ARTIFACT_JSON",
    "ARTIFACT_MD",
    "ARTIFACT_SCHEMA",
    "ATTEMPTS_DIR",
    "LAUNCH_RECORD",
    "MODE_DISPLAY_ONLY",
    "SCREENING_CONFIG_PATH",
    "SCREENING_DIR",
    "VERDICT_DROP",
    "ScreeningOutcome",
    "ScreeningSettings",
    "complete_launch_record",
    "config_record",
    "create_launch_record",
    "is_dropped",
    "launch_record_id",
    "parse_settings",
    "prereg_copy",
    "read_launch_id",
    "read_launch_pid",
    "read_measure",
    "read_outcome",
    "settings_at",
]

#: 事前スクリーニングの設定（決定 D46-P20）。
SCREENING_CONFIG_PATH: Final = "configs/runner/screening.yaml"
#: 扱いの形「表示だけ」（決定 D46-1 (a)）。
MODE_DISPLAY_ONLY: Final = "display_only"
_KEYS: Final = frozenset({"schema_version", "enabled", "mode", "line", "screening_version"})
#: 版の保存先の下の事前スクリーニングのディレクトリの名前（`runs/experiments/<実験>/v1/screening/`。
#: 決定 D46-P17）。
SCREENING_DIR: Final = "screening"
#: 試みごとの保存先の親（`<事前スクリーニングの保存先>/attempts/<試みの番号>/`。D46 §8.2・§9.1）。
ATTEMPTS_DIR: Final = "attempts"
#: 試みの保存先の起動の記録（今の run の包みの `launch.json` と同じ名前。D46 §8.2）。
LAUNCH_RECORD: Final = "launch.json"
#: 事前スクリーニングのコマンドの成果物（`odyssey-fx experiment screen`。実装 PR 2）。
ARTIFACT_JSON: Final = "screening.json"
ARTIFACT_MD: Final = "screening.md"
#: `screening.json` の形の名前（`evaluation.application.screening_stage.SCREENING_ARTIFACT_SCHEMA`
#: と同じ値。Voyager Research Engine は評価の内側を import しないので値を写す。テストが同じ値を
#: 確かめる）。
ARTIFACT_SCHEMA: Final = "odyssey-fx/screening/v1"
#: カードの分類「落とす」（`evaluation.domain.screening.ScreeningVerdict.DROP` と同じ値。落とす線は
#: まだ無いので、いまこの分類は出ない。決定 D46-L8・D46-N8）。
VERDICT_DROP: Final = "DROP"
_STATUSES: Final = frozenset({"AVAILABLE", "UNAVAILABLE"})
#: 事前スクリーニングのコマンドが標準エラーに出す 1 行（`app.cli.screening_command`。
#: D46 §3.7 の測り方）。
_MEASURE: Final = re.compile(r"前さばきの時間: ([0-9]+(?:\.[0-9]+)?) 秒、最大メモリ: ([0-9]+) MiB")


@dataclass(frozen=True, slots=True)
class ScreeningSettings:
    """事前スクリーニングの設定の中身（D46 §15 の表 3 の 1 行目: 対象か・扱いの形・線・
    事前スクリーニングの版）。"""

    enabled: bool
    mode: str
    line: None
    screening_version: int

    def as_mapping(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "line": self.line,
            "screening_version": self.screening_version,
        }


def parse_settings(raw: bytes, *, where: str = SCREENING_CONFIG_PATH) -> ScreeningSettings:
    """設定のバイト列を読む。形が違えば `ToolFailure`（無効に倒さない）。"""
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ToolFailure(f"{where} を読めない: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolFailure(f"{where} の最上位が mapping でない")
    if set(data) != _KEYS:
        raise ToolFailure(f"{where} のキーが {sorted(_KEYS)} でない: {sorted(map(str, data))}")
    if data["schema_version"] != 1 or isinstance(data["schema_version"], bool):
        raise ToolFailure(f"{where} の schema_version は 1")
    enabled, mode, line, version = (
        data["enabled"],
        data["mode"],
        data["line"],
        data["screening_version"],
    )
    if not isinstance(enabled, bool):
        raise ToolFailure(f"{where} の enabled は true か false")
    if mode != MODE_DISPLAY_ONLY:
        raise ToolFailure(
            f"{where} の mode は {MODE_DISPLAY_ONLY} だけを受ける（線で落とす形は線を入れる PR が"
            f"足す。D46 §5.2）: {mode!r}"
        )
    if line is not None:
        raise ToolFailure(f"{where} の line は null（表示だけの間は線を置かない。決定 D46-1）")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ToolFailure(f"{where} の screening_version は 1 以上の整数")
    return ScreeningSettings(enabled, mode, None, version)


def config_record(view: RepoView, commit: str) -> dict[str, Any] | None:
    """取り出しの時点（T1）の設定の記録（保存先・コミット・SHA-256）。ファイルが無ければ `None`
    （事前スクリーニングの対象にしない）。形が違えば `ToolFailure`。"""
    raw = view.read(SCREENING_CONFIG_PATH)
    if raw is None:
        return None
    parse_settings(raw)
    return {
        "path": SCREENING_CONFIG_PATH,
        "commit": commit,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def settings_at(view: RepoView, record: Mapping[str, Any]) -> ScreeningSettings:
    """保存したコミットの設定を読み直し、ダイジェストで照合して返す（TS1・TS3。D46 §8.2）。
    読めない・照合が合わないときは `ToolFailure`（ツールの失敗）。`view` は記録のコミットの時点。"""
    path = str(record.get("path") or SCREENING_CONFIG_PATH)
    raw = view.read(path)
    if raw is None:
        raise ToolFailure(f"{path} が記録のコミット {record.get('commit')} に無い")
    if hashlib.sha256(raw).hexdigest() != record.get("sha256"):
        raise ToolFailure(f"{path} のダイジェストが取り出しの時点の記録と違う")
    return parse_settings(raw, where=path)


def prereg_copy(record: Mapping[str, Any], settings: ScreeningSettings) -> dict[str, Any]:
    """版 1 の事前登録の注記に入れる設定の写し（D46 §8.2。保存先・コミット・SHA-256・中身）。"""
    return {
        "path": str(record["path"]),
        "commit": str(record["commit"]),
        "sha256": str(record["sha256"]),
        "settings": settings.as_mapping(),
    }


def launch_record_id(card_id: str, attempt: int, at: str) -> str:
    """起動の記録の識別子（カード・試みの番号・起動の時刻から決まる 16 文字）。"""
    return hashlib.sha256(f"{card_id}\n{attempt}\n{at}\n".encode()).hexdigest()[:16]


def create_launch_record(directory: Path, data: Mapping[str, Any]) -> bool:
    """試みの保存先に起動の記録を**排他に**作る。作れたら `True`、既にあれば `False`
    （同じ試みの保存先で事前スクリーニングを 2 つ起こさない。D46 §8.2 の「起動の記録の約束」）。"""
    directory.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(directory / LAUNCH_RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(data), ensure_ascii=False, sort_keys=True) + "\n")
    return True


def complete_launch_record(directory: Path, pid: int) -> None:
    """起動した包みのプロセスグループの先頭の識別子を起動の記録に書き足す（今の run の
    `launch.json` と同じく、記録から起動済みのプロセスを引き取れるように。D46 §8.2）。"""
    path = directory / LAUNCH_RECORD
    data = _read_json(path) or {}
    data["pgid"] = pid
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_launch_pid(directory: Path) -> int | None:
    """起動の記録のプロセスグループの先頭の識別子（無い・読めなければ `None`）。"""
    data = _read_json(directory / LAUNCH_RECORD)
    value = None if data is None else data.get("pgid")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_launch_id(directory: Path) -> str | None:
    """試みの保存先の起動の記録の識別子（無い・読めなければ `None`）。"""
    data = _read_json(directory / LAUNCH_RECORD)
    value = None if data is None else data.get("launch_id")
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True, slots=True)
class ScreeningOutcome:
    """正常に終わった試みの成果物から読んだ要約（成績の数値は持たない）。"""

    status: str
    verdict: str | None
    trials: int
    rejected_trials: int

    def as_mapping(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "verdict": self.verdict,
            "trials": self.trials,
            "rejected_trials": self.rejected_trials,
        }


def read_outcome(directory: Path, *, attempt: int) -> tuple[ScreeningOutcome | None, str]:
    """試みの保存先の成果物を照合して読む（es1 の条件の後半。D46 §8.3）。

    成果物が読めない・形の名前が違う・試みの番号か起動の記録の識別子が今の試みと違う・項目の形が
    違うときは `(None, 理由)`（es2）。読むのは識別子・状態・分類の名前・試行の数だけ。
    """
    launch_id = read_launch_id(directory)
    if launch_id is None:
        return None, f"{LAUNCH_RECORD} が読めない"
    data = _read_json(directory / ARTIFACT_JSON)
    if data is None:
        return None, f"{ARTIFACT_JSON} が読めない"
    if data.get("schema") != ARTIFACT_SCHEMA:
        return None, f"{ARTIFACT_JSON} の形の名前が {ARTIFACT_SCHEMA} でない"
    if data.get("attempt") != attempt or isinstance(data.get("attempt"), bool):
        return None, f"{ARTIFACT_JSON} の試みの番号が今の試み（{attempt}）と違う"
    if data.get("launch_id") != launch_id:
        return None, f"{ARTIFACT_JSON} の起動の記録の識別子が今の試みと違う"
    status, verdict = data.get("status"), data.get("verdict")
    trials, rejected = data.get("trials"), data.get("rejected_trials")
    if (
        not isinstance(status, str)
        or status not in _STATUSES
        or (verdict is not None and not isinstance(verdict, str))
        or (status == "AVAILABLE") != (verdict is not None)
        or not isinstance(trials, list)
        or not isinstance(rejected, list)
    ):
        return None, f"{ARTIFACT_JSON} の状態・分類・試行の形が違う"
    return ScreeningOutcome(str(status), verdict, len(trials), len(rejected)), ""


def is_dropped(data: bytes | None, experiment: str) -> bool:
    """`screening.json` が、この実験の版 1 の「落とす」の結果か（決定 D46-N8）。

    無い・読めない・形が違う・ほかの実験の物なら `False`（落ちたと見なさない側）。読むのは識別と
    状態・分類の名前だけ。カードが終わったか・版 1 が実行中でないかは呼び出し側が見る。
    """
    if data is None:
        return False
    try:
        found = json.loads(data)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(found, dict)
        and found.get("schema") == ARTIFACT_SCHEMA
        and found.get("experiment_name") == experiment
        and found.get("experiment_version") == 1
        and not isinstance(found.get("experiment_version"), bool)
        and found.get("status") == "AVAILABLE"
        and found.get("verdict") == VERDICT_DROP
    )


def read_measure(directory: Path) -> tuple[float | None, int | None]:
    """事前スクリーニングのコマンドが出した所要時間（秒）と最大メモリ（バイト）。読めなければ `None`
    （D46 §3.7 の測り方 (2)、決定 D46-J1。包みの `output.log` の 1 行だけを読む）。"""
    try:
        text = (directory / "output.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    found = _MEASURE.findall(text)
    if not found:
        return None, None
    seconds, mib = found[-1]
    return float(seconds), int(mib) * (1 << 20)
