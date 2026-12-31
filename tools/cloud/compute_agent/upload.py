"""run の詳細とほかの成果物を研究の保存先に上げる（D37 §5.2 の手順 7、仮置き 12）。

**run の詳細の上書きをしない**（ADR-0006 の「存在すれば失敗」と同じ考え方）。run ごとに、まず
`jobs/<id>/staging/runs/<run_id>/` に全部を上げ、その後に置き先の `manifest.json` の有無を確かめる:

- (a) 無ければ、各ファイルを置き先へ写し、**`manifest.json` を最後に**写す（読む側は `manifest.json`
  の無い `runs/<run_id>/` を「無い」と扱う）。
- (b) 既にあり、結果のダイジェストが同じなら写さない。
- (c) 既にあり、結果のダイジェストが違う（か分からない）なら写さずに残し、食い違いの印
  （`RUN_ARTIFACT_CONFLICT`）を返す。置き換える経路は作らない。

評価の成果物は run 本体と分けて、`eval/<run_evaluation_id>/` ごとに同じ 3 つの場合を当てる（完成の
印は `evaluation.json`）。run 本体が (b) でも、新しい評価の識別子の成果物は (a) で写す。
run 本体が (c) なら、その run の評価の成果物は 1 つも写さない（置き先の本体は前の結果のままなので、
拒んだ結果から計算した評価を同じ `runs/<run_id>/eval/` に完成済みとして出さない。PR #324 の
Codex の 3 巡目の指摘）。

**結果のダイジェスト**（本 PR の仮置き。run の manifest には結果のダイジェストの項目が無い）:

- run 本体: `eval/` の外の全ファイルの名前と SHA-256 の並びのダイジェスト（`job.listing_digest`
  と同じ形）。ただし `manifest.json` は、コミットと worktree の汚れ（`git_commit`・`git_dirty`。
  run の識別子に入らない）を除いて、キーの順に並べた JSON にしてから SHA-256 を取る（同じ run の識別
  子でも、別のコミットで実行すると変わる値で食い違いにしないため）。
- 評価の成果物: `evaluation.json` の `result_digest`（D07 §9.2）。

計算した値は置き先の完成の印の付記（`x-amz-meta-odyssey-result-digest`）に持たせ、次に同じ run を
上げる仕事は付記を読んで比べる。付記の無い完成の印（移すツールが上げた Mac の run など）は
「分からない」として (c) に入れる（Mac と AWS の run の識別子は環境の要約値で必ず違うので、
ふつうは起きない）。

**手元の単位が書き終わっているかを先に確かめる**（PR #324 の Codex の 1 巡目の指摘）: 書き手
（`FileSystemResultWriter.write`）は run 本体の最後に `manifest.json` → `result.json` の順に
書くので、コマンドがその間で落ちると `manifest.json` だけがある。run 本体は `manifest.json` と
`result.json` の両方が JSON の対応表として読めるときだけ、評価の成果物は `evaluation.json` が読めて
`result_digest` を持つときだけ「書き終わった」とし、そうでなければ上げずに `incomplete` に残す
（不完全な単位に完成の印を付けると、次の正しい再実行が食い違いになって直せない）。

ほかの成果物（run の詳細でも版のディレクトリでもない、新しく書かれたファイル。再現の出力など）は、
物ごとに「無ければ作る」（`If-None-Match`）で上げる。既にあって SHA-256 が同じなら上げない、違えば
食い違いの印（本 PR の仮置き）。基準の実験の共有の写しの保存先（`runs/shared-baselines/`。D45
第18節）の下の物は、どの頭にも上げず、何も知らせずに飛ばす（`unsupported` にもしないので
`done.json` を失敗にしない。そこは Mac が一度だけ上げる保存先で、計算機は書かない。D45 第18節の
仮置き A3a-18 = B、人間の答え 2026-12-20）。run の詳細は `runs/<16 進 64 文字>/` だけを見るので、
そこに入らない。

**ふつうのファイルでない物（リンクなど）は、その単位だけを上げずに `unsupported` に残し、ほかの
単位の上げ込みは続ける**（D37 §5.2.1 の 16。正本との食い違いではないので `RUN_ARTIFACT_CONFLICT`
にしない）。単位は、run 本体（その run の評価の成果物も上げない）・評価の成果物 1 つ・ほかの成果物の
ファイル 1 つ。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from tools.cloud.compute_agent.job import SHARED_BASELINES_PREFIX, listing_digest
from tools.cloud.compute_agent.store import ObjectStore, file_sha256

__all__ = [
    "EVALUATION_MANIFEST",
    "RESULT_DIGEST_METADATA",
    "RUN_MANIFEST",
    "UploadResult",
    "evaluation_result_digest",
    "run_body_digest",
    "upload_other_outputs",
    "upload_runs",
]

RUN_MANIFEST: Final = "manifest.json"
#: run 本体の最後に書かれる物（`FileSystemResultWriter.write` が manifest の後に書く）。
RUN_RESULT: Final = "result.json"
EVALUATION_DIRECTORY: Final = "eval"
EVALUATION_MANIFEST: Final = "evaluation.json"
#: 完成の印の付記の名前（結果のダイジェスト）。
RESULT_DIGEST_METADATA: Final = "odyssey-result-digest"
#: run の manifest のうち、結果のダイジェストに入れない項目（上の説明）。
_NOT_RESULT_KEYS: Final = ("git_commit", "git_dirty")
#: 確定単位の検査に落ちた run の失敗診断（`fs_store.FAILED_UNIT_FILE` と同じ形。D06 §4.4）。
FAILED_UNIT: Final = re.compile(r"failed_unit\.\d{3,}\.json")
RUN_ID: Final = re.compile(r"[0-9a-f]{64}")
CONFLICT: Final = "RUN_ARTIFACT_CONFLICT"


@dataclass(slots=True)
class UploadResult:
    """上げた物の数と大きさ、食い違いの印、上げなかった不完全な run と非対応の物。"""

    objects: int = 0
    size: int = 0
    conflicts: list[dict[str, str]] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    #: 失敗診断（`runs/<run_id>/failed_unit.<NNN>.json` → 手元のファイル）。上げずに係へ渡す。
    failed_units: dict[str, Path] = field(default_factory=dict)
    #: ふつうのファイルでない物があって上げなかった単位（場所と説明）。
    unsupported: list[dict[str, str]] = field(default_factory=list)

    def add(self, other: UploadResult) -> None:
        self.objects += other.objects
        self.size += other.size
        self.conflicts.extend(other.conflicts)
        self.incomplete.extend(other.incomplete)
        self.failed_units.update(other.failed_units)
        self.unsupported.extend(other.unsupported)

    def refuse(self, path: str, exc: Exception) -> None:
        self.unsupported.append({"path": path, "detail": str(exc)})


def _files(directory: Path, *, exclude_dir: str | None = None) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(Path(directory).rglob("*")):
        name = path.relative_to(directory).as_posix()
        if exclude_dir is not None and (name == exclude_dir or name.startswith(exclude_dir + "/")):
            continue
        if path.is_symlink() or (not path.is_file() and not path.is_dir()):
            raise ValueError(f"run の詳細にふつうのファイルでない物がある: {path}")
        if path.is_file():
            files[name] = path
    return files


def _manifest_sha256(path: Path) -> str:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"run の manifest が JSON の対応表でない: {path}")
    kept = {key: value for key, value in payload.items() if key not in _NOT_RESULT_KEYS}
    text = json.dumps(kept, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run_body_digest(run_dir: Path) -> str:
    """run 本体の結果のダイジェスト（上の説明。失敗診断は run 本体に入れない）。"""
    entries: dict[str, str] = {}
    for name, path in _files(run_dir, exclude_dir=EVALUATION_DIRECTORY).items():
        if FAILED_UNIT.fullmatch(name):
            continue
        entries[name] = _manifest_sha256(path) if name == RUN_MANIFEST else file_sha256(path)
    return listing_digest(entries)


def evaluation_result_digest(eval_dir: Path) -> str:
    """評価の成果物の結果のダイジェスト（`evaluation.json` の `result_digest`）。"""
    payload = json.loads((Path(eval_dir) / EVALUATION_MANIFEST).read_text(encoding="utf-8"))
    value = payload.get("result_digest") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{eval_dir}/{EVALUATION_MANIFEST} に result_digest が無い")
    return value


def _json_object(path: Path) -> bool:
    """ファイルが JSON の対応表として最後まで読めるか（書きかけなら読めない）。"""
    try:
        return isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
    except (OSError, UnicodeDecodeError, ValueError):
        return False


def _run_body_complete(body: Mapping[str, Path]) -> bool:
    """run 本体が書き終わっているか（`manifest.json` と `result.json` が読める。上の説明）。"""
    return all(name in body and _json_object(body[name]) for name in (RUN_MANIFEST, RUN_RESULT))


def _evaluation_digest_or_none(files: Mapping[str, Path]) -> str | None:
    """評価の成果物が書き終わっていれば結果のダイジェスト、そうでなければ `None`。"""
    path = files.get(EVALUATION_MANIFEST)
    if path is None:
        return None
    try:
        return evaluation_result_digest(path.parent)
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _upload_unit(
    store: ObjectStore,
    *,
    files: Mapping[str, Path],
    marker: str,
    digest: str,
    remote_prefix: str,
    staging_prefix: str,
) -> UploadResult:
    """1 つの単位（run 本体か、評価の成果物 1 つ）に (a)〜(c) を当てる（上の説明）。"""
    result = UploadResult()
    sums = {name: file_sha256(path) for name, path in files.items()}
    for name, path in files.items():
        metadata = {RESULT_DIGEST_METADATA: digest} if name == marker else None
        store.put_file(staging_prefix + name, path, sums[name], metadata=metadata)
    head = store.head(remote_prefix + marker)
    if head is not None:
        if head.metadata.get(RESULT_DIGEST_METADATA) == digest:
            return result  # (b) 同じ中身が既にある。
        shown = head.metadata.get(RESULT_DIGEST_METADATA, "（付記なし）")
        result.conflicts.append(
            {
                "kind": CONFLICT,
                "path": remote_prefix,
                "detail": (
                    f"置き先に完成済みの成果物があり、結果のダイジェストが違う（置き先 {shown}、"
                    f"この仕事 {digest}）。写さずに残した（D37 §5.2 の手順 7 の (c)）"
                ),
            }
        )
        return result  # (c)
    for name, path in files.items():  # (a) 完成の印を最後に。
        if name == marker:
            continue
        store.copy(staging_prefix + name, remote_prefix + name)
        result.objects += 1
        result.size += path.stat().st_size
    store.copy(staging_prefix + marker, remote_prefix + marker)
    result.objects += 1
    result.size += files[marker].stat().st_size
    return result


def _unchanged(prefix: str, files: Mapping[str, Path], inputs: Mapping[str, str]) -> bool:
    """単位の全部のファイルが、取ってきた入力のまま（増えも変わりもしていない）か。"""
    return bool(files) and all(
        inputs.get(prefix + name) == file_sha256(path) for name, path in files.items()
    )


def upload_runs(
    store: ObjectStore,
    *,
    out_root: Path,
    output_prefix: str,
    staging_prefix: str,
    inputs: Mapping[str, str],
) -> UploadResult:
    """`<out_root>/runs/<run_id>/` を全部見て、新しい・変わった単位を上げる（上の説明）。

    `inputs` は取ってきた入力の物（`out_root` からの相対の名前と SHA-256）。入力のまま変わって
    いない単位は上げない。
    """
    result = UploadResult()
    runs_root = Path(out_root) / "runs"
    if not runs_root.is_dir():
        return result
    for run_dir in sorted(runs_root.iterdir()):
        if not RUN_ID.fullmatch(run_dir.name):
            continue
        relative = f"runs/{run_dir.name}/"
        if run_dir.is_symlink():
            result.refuse(relative, ValueError(f"run の詳細がリンク: {run_dir}"))
            continue
        if not run_dir.is_dir():
            continue
        try:
            body = _files(run_dir, exclude_dir=EVALUATION_DIRECTORY)
        except ValueError as exc:
            result.refuse(relative, exc)  # 本体を上げないので、その評価の成果物も上げない
            continue
        # 失敗診断は run の詳細ではない。前からある成果物と同居していても、run 本体（保存先・
        # ダイジェスト）から外して係へ渡す。
        diagnostics = {name: path for name, path in body.items() if FAILED_UNIT.fullmatch(name)}
        result.failed_units.update({relative + name: path for name, path in diagnostics.items()})
        body = {name: path for name, path in body.items() if name not in diagnostics}
        if diagnostics and not body and not (run_dir / EVALUATION_DIRECTORY).exists():
            # 失敗診断だけの run（コマンドは例外で終わっている）。書きかけの run に数えない
            # （「上げきれなかった」と取り違えない）。
            continue
        if not _run_body_complete(body):
            result.incomplete.append(relative)
            continue
        if not _unchanged(relative, body, inputs):
            body_result = _upload_unit(
                store,
                files=body,
                marker=RUN_MANIFEST,
                digest=run_body_digest(run_dir),
                remote_prefix=output_prefix + relative,
                staging_prefix=staging_prefix + relative,
            )
            result.add(body_result)
            if body_result.conflicts:
                continue  # (c) 本体が食い違った run の評価は公開しない
        eval_root = run_dir / EVALUATION_DIRECTORY
        if eval_root.is_symlink():
            result.refuse(relative + EVALUATION_DIRECTORY + "/", ValueError(f"リンク: {eval_root}"))
            continue
        if not eval_root.is_dir():
            continue
        for eval_dir in sorted(eval_root.iterdir()):
            eval_relative = f"{relative}{EVALUATION_DIRECTORY}/{eval_dir.name}/"
            if eval_dir.is_symlink():
                result.refuse(eval_relative, ValueError(f"評価の成果物がリンク: {eval_dir}"))
                continue
            if not eval_dir.is_dir():
                continue
            try:
                files = _files(eval_dir)
            except ValueError as exc:
                result.refuse(eval_relative, exc)
                continue
            digest = _evaluation_digest_or_none(files)
            if digest is None:
                result.incomplete.append(eval_relative)
                continue
            if _unchanged(eval_relative, files, inputs):
                continue
            result.add(
                _upload_unit(
                    store,
                    files=files,
                    marker=EVALUATION_MANIFEST,
                    digest=digest,
                    remote_prefix=output_prefix + eval_relative,
                    staging_prefix=staging_prefix + eval_relative,
                )
            )
    return result


def upload_other_outputs(
    store: ObjectStore,
    *,
    out_root: Path,
    output_prefix: str,
    inputs: Mapping[str, str],
    skip_prefixes: tuple[str, ...],
    exclude_names: frozenset[str],
) -> UploadResult:
    """run の詳細と版のディレクトリの外の、新しい・変わったファイルを「無ければ作る」で上げる。

    `skip_prefixes` は別に扱う接頭辞（版のディレクトリと `runs/<run_id>/`）。`exclude_names` は
    上げないファイルの名前（`console.log`）。
    """
    result = UploadResult()
    root = Path(out_root)
    if not root.is_dir():
        return result
    for path in sorted(root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        name = path.relative_to(root).as_posix()
        if path.name in exclude_names or any(name.startswith(p) for p in skip_prefixes):
            continue
        parts = name.split("/")
        if len(parts) >= 2 and parts[0] == "runs" and RUN_ID.fullmatch(parts[1]):
            continue
        if name.startswith(SHARED_BASELINES_PREFIX):
            # 基準の実験の共有の写しは Mac が一度だけ上げる保存先で、計算機は書かない（D45 第18節、
            # 人間の決定 2026-12-20）。コマンドがそこに書いても上げず、上げきれない物にもしないで
            # 黙って飛ばす（仮置き A3a-18 = B、人間の答え 2026-12-20）。リンクなども同じ。
            continue
        if path.is_symlink() or not path.is_file():
            result.refuse(name, ValueError(f"成果物にふつうのファイルでない物がある: {path}"))
            continue
        sha = file_sha256(path)
        if inputs.get(name) == sha:
            continue
        key = output_prefix + name
        if store.put_file(key, path, sha, if_none_match=True):
            result.objects += 1
            result.size += path.stat().st_size
            continue
        head = store.head(key)
        if head is not None and head.sha256 == sha:
            continue
        result.conflicts.append(
            {
                "kind": CONFLICT,
                "path": key,
                "detail": "置き先に違う中身の物が既にある。上書きせずに残した（本 PR の仮置き）",
            }
        )
    return result
