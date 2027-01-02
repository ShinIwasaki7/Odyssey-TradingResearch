"""試行台帳の保存先の宣言 `configs/ledger/trial_ledger_store.yaml`（D37 §5.4、仮置き 41・63）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.trial_ledger_store import (
    TRIAL_LEDGER_STORE_PATH,
    S3TrialLedgerDeclaration,
    TrialLedgerStoreDeclaration,
    TrialLedgerStoreKind,
    load_trial_ledger_store,
)
from odyssey_fx.evaluation.adapters.s3_trial_ledger import S3TrialLedger
from tests.fixtures.git_origin import git, isolate_git
from tools.ops.research_runner.adapters import LocalGit

REPO_ROOT = Path(__file__).resolve().parents[3]


def _declare(root: Path, text: str) -> Path:
    path = root / TRIAL_LEDGER_STORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return root


def test_the_real_declaration_is_the_s3_ledger_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """実の宣言は台帳の保存先（S3）を指す（D37 §5.4.5 の手順 4、§5.4.5.1 の L1・L2）。

    保存先の口を作るだけでは AWS を呼ばない（client は最初に使うときに作る）ことも確かめる。
    """
    declaration = load_trial_ledger_store(REPO_ROOT)
    assert declaration == TrialLedgerStoreDeclaration(
        kind=TrialLedgerStoreKind.S3,
        s3=S3TrialLedgerDeclaration(bucket="odyssey-ledger-bucket", profile="odyssey-runner"),
    )

    made: list[str | None] = []

    def no_aws_client(*, profile: str | None) -> object:
        made.append(profile)
        raise AssertionError("置き場の口を作るだけで AWS の client を作った")

    monkeypatch.setattr(composition, "s3_client", no_aws_client)
    place = composition.trial_ledger_place(REPO_ROOT)
    assert isinstance(place, S3TrialLedger)
    assert place.location == "s3://odyssey-ledger-bucket/trial_ledger.jsonl"
    assert made == []


def test_a_missing_declaration_is_the_local_file(tmp_path: Path) -> None:
    assert load_trial_ledger_store(tmp_path).kind is TrialLedgerStoreKind.LOCAL
    assert composition.trial_ledger_place(tmp_path) is None


def test_an_s3_declaration_names_the_bucket_and_the_profile(tmp_path: Path) -> None:
    root = _declare(
        tmp_path,
        "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger-test\n"
        "  profile: odyssey-runner\n",
    )
    assert load_trial_ledger_store(root) == TrialLedgerStoreDeclaration(
        kind=TrialLedgerStoreKind.S3,
        s3=S3TrialLedgerDeclaration(bucket="odyssey-ledger-test", profile="odyssey-runner"),
    )
    place = composition.trial_ledger_place(root)
    assert isinstance(place, S3TrialLedger)
    assert place.location == "s3://odyssey-ledger-test/trial_ledger.jsonl"


def test_an_s3_declaration_without_a_profile_uses_the_default_chain(tmp_path: Path) -> None:
    root = _declare(
        tmp_path,
        "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger-test\n  profile: null\n",
    )
    declaration = load_trial_ledger_store(root)
    assert declaration.s3 == S3TrialLedgerDeclaration(bucket="odyssey-ledger-test", profile=None)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("schema_version: 1\nstore: disk\ns3: null\n", "local か s3"),
        ("schema_version: 1\nstore: s3\ns3: null\n", "bucket・profile"),
        (
            "schema_version: 1\nstore: local\ns3:\n"
            "  bucket: odyssey-ledger-test\n  profile: null\n",
            "null にする",
        ),
        (
            "schema_version: 1\nstore: s3\ns3:\n  bucket: Odyssey_Ledger\n  profile: null\n",
            "バケットの名前",
        ),
        (
            "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger-test\n  profile: 'a b'\n",
            "プロファイルの名前",
        ),
        ("schema_version: 2\nstore: local\ns3: null\n", "schema_version"),
        ("schema_version: 1\nstore: local\n", "s3"),
        ("schema_version: 1\nstore: local\ns3: null\nregion: us-east-1\n", "region"),
    ],
)
def test_a_declaration_that_does_not_hold_is_a_configuration_error(
    tmp_path: Path, text: str, message: str
) -> None:
    root = _declare(tmp_path, text)
    with pytest.raises(ConfigError, match=message):
        load_trial_ledger_store(root)


# --- 正本でない手元の台帳を断る（D71 §7.6） -----------------------------------------------------

_LOCAL = "schema_version: 1\nstore: local\ns3: null\n"
_S3 = "schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger-test\n  profile: null\n"


@pytest.fixture
def checkouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """ふだんのフォルダ（main）・実行用の worktree・段の worktree（ブランチなし）。宣言は手元。"""
    isolate_git(monkeypatch, tmp_path / "home")
    repo = _declare(tmp_path / "repo", _LOCAL)
    git(repo, "init", "-q")
    git(repo, "checkout", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x")
    executing, stage = repo / ".claude/worktrees/runner-exec", repo / ".claude/worktrees/stage"
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    LocalGit(repo, executing).ensure_exec_worktree()  # Voyager Research Engine が作る物そのもの
    git(repo, "worktree", "add", "-q", "--detach", str(stage))
    return repo, executing, stage


def test_only_the_executing_worktree_holds_the_local_ledger(
    checkouts: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    repo, executing, stage = checkouts
    assert composition.trial_ledger_place(executing) is None
    link = tmp_path / "link"
    link.symlink_to(executing, target_is_directory=True)
    assert composition.trial_ledger_place(link) is None
    for other in (repo, stage):
        with pytest.raises(ConfigError, match="正本でない"):
            composition.trial_ledger_place(other)
        _declare(other, _S3)
        assert isinstance(composition.trial_ledger_place(other), S3TrialLedger)


def test_a_checkout_whose_branch_is_unknown_is_refused(tmp_path: Path) -> None:
    root = _declare(tmp_path, _LOCAL)
    (root / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="不明"):
        composition.trial_ledger_place(root)
