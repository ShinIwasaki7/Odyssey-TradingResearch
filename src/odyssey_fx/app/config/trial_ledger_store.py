"""試行台帳の保存先の宣言（D37 §5.4、仮置き 41・42・63）。

保存先は `configs/ledger/trial_ledger_store.yaml`（版管理。人間の PR の merge で変える）。
`experiment run` はこれを読んで試行台帳の保存先を選ぶ（コマンドの引数は足さない。仮置き 63）。

- `store: local`: 手元のファイル `<--repo-root>/research/trial_ledger.jsonl`（いまどおり。D09
  §10.12.1）。`s3` は書かない（`null`）。git のチェックアウトでは、正本を持つ実行用の worktree で
  なければ、行を書く前に断る（`app.composition.trial_ledger_place`。D71 §7.6）。
- `store: s3`: 台帳の保存先（S3。版の保持あり）の 1 つの物 `trial_ledger.jsonl`（D37 §4.3・§5.4）。
  `s3.bucket` に台帳の保存先のバケットの名前、`s3.profile` に名乗りのプロファイルの名前（`null`
  なら既定の名乗りの順。計算機の役割など）を書く。**この間、手元のファイルは読みも書きもしない**
  （仮置き 41。手元に書く経路が残ると鎖が 2 本に分かれる）。

切り替え（`local` → `s3`）は D37 §5.4.5 の手順で、探索の実行が 0 本のときに人間が行う
（仮置き 42）。読むだけのコマンド（`experiment report`・`ledger`・`reproduce`・`review`）は
宣言によらず worktree の台帳ファイル（git の写し）を読む（D37 §5.4.3 の最後）。

**宣言のファイルが無いときは `local` として扱う**（実装 PR 4 の仮置き。宣言のファイルはこの読込の
コードと同じコミットで入るので、無いのはテストの作業場だけ）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from odyssey_fx.app.config.models import StrictModel, require_schema_version, validate

__all__ = [
    "TRIAL_LEDGER_STORE_PATH",
    "S3TrialLedgerDeclaration",
    "TrialLedgerStoreDeclaration",
    "TrialLedgerStoreKind",
    "load_trial_ledger_store",
]

#: 宣言の保存先（リポジトリのルートディレクトリからの相対パス。D37 の仮置き 41）。
TRIAL_LEDGER_STORE_PATH: Final = Path("configs") / "ledger" / "trial_ledger_store.yaml"

#: この実装が読む宣言の形式版。
TRIAL_LEDGER_STORE_SCHEMA_VERSION: Final = 1

#: S3 のバケットの名前の規則（小文字・数字・`.`・`-`、3〜63 文字、先頭と末尾は英数字）。
_BUCKET_NAME: Final = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
#: プロファイルの名前（AWS の設定のファイルの節の名前に使える文字だけ）。
_PROFILE_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class TrialLedgerStoreKind(Enum):
    """試行台帳の保存先の種類。"""

    #: 手元のファイル `research/trial_ledger.jsonl`（D09 §10.12）。
    LOCAL = "local"
    #: 台帳の保存先（S3）の 1 つの物（D37 §5.4）。
    S3 = "s3"


class _S3Model(StrictModel):
    bucket: str
    profile: str | None


class _StoreModel(StrictModel):
    schema_version: int
    store: str
    s3: _S3Model | None


@dataclass(frozen=True, slots=True)
class S3TrialLedgerDeclaration:
    """台帳の保存先（S3）の宣言（D37 §4.3・§4.4）。"""

    bucket: str
    profile: str | None


@dataclass(frozen=True, slots=True)
class TrialLedgerStoreDeclaration:
    """試行台帳の保存先の宣言。`s3` は `kind` が `S3` のときだけ。"""

    kind: TrialLedgerStoreKind
    s3: S3TrialLedgerDeclaration | None

    def __post_init__(self) -> None:
        if (self.kind is TrialLedgerStoreKind.S3) != (self.s3 is not None):
            raise ConfigError("試行台帳の保存先の宣言: `s3` は store が s3 のときだけ書く")


#: 宣言のファイルが無いときの扱い（手元のファイル。上の注記）。
LOCAL: Final = TrialLedgerStoreDeclaration(kind=TrialLedgerStoreKind.LOCAL, s3=None)


def load_trial_ledger_store(repo_root: Path) -> TrialLedgerStoreDeclaration:
    """`<repo_root>/configs/ledger/trial_ledger_store.yaml` を読む（無ければ手元のファイル）。"""
    path = Path(repo_root) / TRIAL_LEDGER_STORE_PATH
    if not (path.exists() or path.is_symlink()):
        return LOCAL
    payload = load_yaml_mapping(path)
    model = validate(_StoreModel, payload, path)
    require_schema_version(model.schema_version, TRIAL_LEDGER_STORE_SCHEMA_VERSION, path)
    try:
        kind = TrialLedgerStoreKind(model.store)
    except ValueError:
        raise ConfigError(
            f"{path}: `store` は local か s3（{model.store!r} が与えられた。D37 の仮置き 41）"
        ) from None
    if kind is TrialLedgerStoreKind.LOCAL:
        if model.s3 is not None:
            raise ConfigError(f"{path}: store が local のとき `s3` は null にする")
        return LOCAL
    if model.s3 is None:
        raise ConfigError(f"{path}: store が s3 のときは `s3`（bucket・profile）を書く")
    if not _BUCKET_NAME.fullmatch(model.s3.bucket) or ".." in model.s3.bucket:
        raise ConfigError(
            f"{path}: `s3.bucket` が S3 のバケットの名前として成立しない（{model.s3.bucket!r}）"
        )
    profile = model.s3.profile
    if profile is not None and not _PROFILE_NAME.fullmatch(profile):
        raise ConfigError(
            f"{path}: `s3.profile` がプロファイルの名前として成立しない（{profile!r}）"
        )
    return TrialLedgerStoreDeclaration(
        kind=kind, s3=S3TrialLedgerDeclaration(bucket=model.s3.bucket, profile=profile)
    )
