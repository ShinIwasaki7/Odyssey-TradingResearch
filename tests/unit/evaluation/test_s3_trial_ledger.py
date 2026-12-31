"""試行台帳の S3 の保存先（D37 §5.4・§10 の 1、仮置き 38〜41・59）。

AWS を呼ばない。要求の中身（物の名前・条件つきの書き込みの `IfMatch`・書くバイト）と応答の扱い
（ETag・412・404）は `botocore` の Stubber で、状態のある振る舞い（2 つの書き手の並び・応答が
分からない書き込み・削除の印）は偽物の S3（`tests/fixtures/evaluation/fake_s3.py`）で確かめる。

確かめること（D37 §10 の 1）:

- 同じバイトの台帳に対して、手元のファイルの保存先と S3 の保存先が、読込の結果・断る理由の種類・
  書いた後のバイトで一致する（同じ入力の表で両方に当てる）。
- 2 つの書き手が同じ末尾を読んでから書く順を入れ替えた全部の並びで、成功は 1 つだけで、もう 1 つは
  何も書かずに `TAIL_CHANGED`。
- 応答が分からない書き込み（書かずに時間切れ・書いた後に時間切れ・再試行が自分の書き込みの後の
  412 に当たる）で、読み直しの判定が W3 のとおり。
- 物が無い・最新が削除の印のときは `READ_FAILED`（`FILE_MISSING`）。
- 名乗りのプロファイルを指定すると、環境変数の認証より先にそのプロファイルが使われる（D37 §4.4）。
"""

from __future__ import annotations

import io
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import permutations
from pathlib import Path
from typing import Any

import botocore.session
import pytest
from botocore.exceptions import ClientError, ProfileNotFound
from botocore.response import StreamingBody
from botocore.stub import Stubber

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemExperimentStore,
    append_trial_ledger_file,
    ledger_line_bytes,
    read_trial_ledger_file,
)
from odyssey_fx.evaluation.adapters.s3_trial_ledger import (
    TRIAL_LEDGER_OBJECT_KEY,
    TRIAL_LEDGER_REGION,
    S3ObjectClient,
    S3TrialLedger,
    s3_client,
)
from odyssey_fx.evaluation.application.ports import (
    ExperimentStore,
    TrialLedgerAppendRefused,
    TrialLedgerContents,
    TrialLedgerReadFailure,
    TrialLedgerRefusal,
)
from odyssey_fx.evaluation.domain.search import (
    SearchVerdict,
    TrialLedgerDefect,
    TrialLedgerLine,
)
from tests.fixtures.evaluation.fake_s3 import (
    BUCKET,
    KEY,
    FakeLedgerObject,
    FakeS3Client,
    PutFault,
    Turnstile,
    client_error,
)
from tests.fixtures.evaluation.trial_ledger import (
    chain,
    finished,
    ledger_path,
    started,
    with_nonce,
    without_candidate,
    write_ledger,
)


@pytest.fixture(autouse=True)
def no_local_aws_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """手元の AWS の設定（`~/.aws/`）と環境変数の認証を読まない（テストは AWS を呼ばない）。"""
    for name in (
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "aws-config-absent"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "aws-credentials-absent"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    yield


def _ledger(target: FakeLedgerObject, client: FakeS3Client | None = None) -> S3TrialLedger:
    made = FakeS3Client(target) if client is None else client
    return S3TrialLedger(bucket=BUCKET, key=KEY, client_factory=lambda: made)


A, B = started("a"), started("b")
LINES = chain([A, finished(A), B])


# --- 手元のファイルと S3 の保存先が同じ入力で同じ結果になる（D37 §10 の 1）---------------------


@dataclass(frozen=True)
class Case:
    name: str
    #: 台帳のバイト（`None` は台帳が無い）。
    data: bytes | None
    #: 追記する行。
    line: TrialLedgerLine


def _bytes(lines: list[TrialLedgerLine]) -> bytes:
    return b"".join(ledger_line_bytes(line) for line in lines)


_NEXT = TrialLedgerLine.of(finished(B), LINES[-1].digest)
_FIRST = TrialLedgerLine.of(A, None)
_BROKEN = chain([A])[0], TrialLedgerLine.of(B, None)
#: 書くと、次の読込から台帳全体が読めなくなる行（「満たす」なのに候補の組の結果が無い）。
_UNREADABLE = TrialLedgerLine.of(
    without_candidate(finished(B, verdict=SearchVerdict.MET_IN_MECHANISM_CHECK)), LINES[-1].digest
)

CASES = (
    Case("空の台帳に最初の行", b"", _FIRST),
    Case("3 行の台帳に末尾が合う行", _bytes(LINES), _NEXT),
    Case("3 行の台帳に古い末尾の行（TAIL_CHANGED）", _bytes(LINES), TrialLedgerLine.of(B, None)),
    Case("末尾に書きかけ（切り詰めてから足す）", _bytes(LINES) + b'{"digest":"ab', _NEXT),
    Case("読込の検査に合わない行（LINE_INVALID）", _bytes(LINES), _UNREADABLE),
    Case("同じ、末尾に書きかけ（切り詰めもしない）", _bytes(LINES) + b'{"digest":"ab', _UNREADABLE),
    Case("壊れた行（LINE_CORRUPT）", _bytes(LINES[:1]) + b"garbage\n", _NEXT),
    Case("鎖が切れている（CHAIN_BROKEN）", _bytes(list(_BROKEN)), _NEXT),
    Case("台帳が無い（FILE_MISSING）", None, _FIRST),
)


def _shape(
    value: TrialLedgerContents
    | TrialLedgerReadFailure
    | TrialLedgerLine
    | TrialLedgerAppendRefused,
) -> object:
    """保存先によって変わる説明の文字を除いた結果の形。"""
    if isinstance(value, TrialLedgerReadFailure):
        return ("read failure", value.kind, value.line_number)
    if isinstance(value, TrialLedgerAppendRefused):
        failure = value.read_failure
        return (
            "refused",
            value.kind,
            None if failure is None else (failure.kind, failure.line_number),
        )
    return value


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_the_file_and_the_s3_ledger_agree_on_reads_refusals_and_bytes(
    case: Case, tmp_path: Path
) -> None:
    root = tmp_path / "repo"
    if case.data is not None:
        write_ledger(root, [case.data])
    file_read = read_trial_ledger_file(ledger_path(root))
    file_appended = append_trial_ledger_file(root, case.line)
    file_after = ledger_path(root).read_bytes() if case.data is not None else None

    target = FakeLedgerObject(case.data)
    ledger = _ledger(target)
    s3_read = ledger.read()
    s3_appended = ledger.append(case.line)

    assert _shape(s3_read) == _shape(file_read)
    assert _shape(s3_appended) == _shape(file_appended)
    assert target.data == file_after
    if isinstance(s3_appended, TrialLedgerAppendRefused):
        # 断ったときは何も書かない（版も増えない）。
        assert len(target.versions) == 1


def test_a_line_that_would_make_the_ledger_unreadable_is_refused_with_the_reason() -> None:
    """書いた行は後で消せないので、読込の検査に合わない行は、書く前に理由を出して断る。"""
    target = FakeLedgerObject(_bytes(LINES))
    refused = _ledger(target).append(_UNREADABLE)
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.LINE_INVALID and refused.read_failure is None
    assert "EVENT_SHAPE" in refused.detail and "the results of the candidate" in refused.detail
    assert target.data == _bytes(LINES)
    assert _ledger(target).append(_NEXT) == _NEXT


def test_the_s3_ledger_never_reports_locked() -> None:
    """S3 の台帳にはロックの物が無い（仮置き 40）。断る理由に `LOCKED` は現れない。"""
    for case in CASES:
        result = _ledger(FakeLedgerObject(case.data)).append(case.line)
        if isinstance(result, TrialLedgerAppendRefused):
            assert result.kind is not TrialLedgerRefusal.LOCKED


def test_a_line_whose_digest_does_not_match_is_an_implementation_error() -> None:
    """型の検査を迂回して作った行（ダイジェストが合わない）は書かずに例外（D01 §2.2 規則5）。"""
    line = TrialLedgerLine.of(A, None)
    forged = object.__new__(TrialLedgerLine)
    for name, value in (("entry", B), ("prev", None), ("digest", line.digest)):
        object.__setattr__(forged, name, value)
    target = FakeLedgerObject(b"")
    with pytest.raises(KernelValueError, match="digest does not match"):
        _ledger(target).append(forged)
    assert target.data == b""


# --- 2 つの書き手の全部の並び（D37 §10 の 1）--------------------------------------------------

_STEPS = ("A.get_object", "A.put_object", "B.get_object", "B.put_object")


def _orders() -> list[tuple[str, ...]]:
    """各書き手の中では読む → 書くの順を保つ、2 つの書き手の操作の全部の並び（6 通り）。"""
    found = []
    for order in permutations(_STEPS):
        if order.index("A.get_object") < order.index("A.put_object") and order.index(
            "B.get_object"
        ) < order.index("B.put_object"):
            found.append(order)
    return found


@pytest.mark.parametrize("order", _orders(), ids=lambda order: " ".join(order))
def test_two_writers_on_the_same_tail_one_wins_and_the_other_writes_nothing(
    order: tuple[str, ...],
) -> None:
    initial = _bytes(LINES)
    target = FakeLedgerObject(initial)
    gate = Turnstile(order)
    lines = {
        "A": TrialLedgerLine.of(with_nonce(started("c"), "1" * 32), LINES[-1].digest),
        "B": TrialLedgerLine.of(with_nonce(started("d"), "2" * 32), LINES[-1].digest),
    }
    results: dict[str, object] = {}

    def write(name: str) -> None:
        try:
            client = FakeS3Client(target, name=name, gate=gate)
            results[name] = _ledger(target, client).append(lines[name])
        finally:
            gate.skip(name)

    threads = [threading.Thread(target=write, args=(name,)) for name in ("A", "B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert set(results) == {"A", "B"}

    winners = [name for name, result in results.items() if isinstance(result, TrialLedgerLine)]
    assert len(winners) == 1, results
    (loser,) = {"A", "B"} - set(winners)
    refused = results[loser]
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.TAIL_CHANGED
    assert target.data == initial + ledger_line_bytes(lines[winners[0]])
    assert len(target.versions) == 2  # 書いたのは勝った 1 回だけ


# --- 応答が分からない書き込み（W3）---------------------------------------------------------------


def _one_writer(
    *faults: PutFault | ClientError,
) -> tuple[FakeLedgerObject, FakeS3Client, S3TrialLedger]:
    target = FakeLedgerObject(_bytes(LINES))
    client = FakeS3Client(target)
    client.put_faults.extend(faults)
    return target, client, _ledger(target, client)


def test_a_write_that_timed_out_before_arriving_is_write_failed_and_nothing_is_written() -> None:
    target, client, ledger = _one_writer("timeout_before")
    result = ledger.append(_NEXT)
    assert isinstance(result, TrialLedgerAppendRefused)
    assert result.kind is TrialLedgerRefusal.WRITE_FAILED
    assert target.data == _bytes(LINES)
    # 読み直してから判定した。
    assert [name for name, _ in client.calls] == ["get_object", "put_object", "get_object"]


def test_a_write_whose_response_was_lost_is_a_success_after_the_read_back() -> None:
    target, _, ledger = _one_writer("timeout_after")
    assert ledger.append(_NEXT) == _NEXT
    assert target.data == _bytes([*LINES, _NEXT])


def test_a_retry_that_hits_412_after_its_own_write_is_a_success() -> None:
    """botocore の再試行が、自分が先に書いた物の ETag に当たって 412 を返す場合。"""
    target, _, ledger = _one_writer("precondition_after")
    assert ledger.append(_NEXT) == _NEXT
    assert target.data == _bytes([*LINES, _NEXT])


def test_a_line_that_arrived_but_is_no_longer_the_tail_still_counts_as_written() -> None:
    """書けた後、読み直す前にほかの追記が入っても、自分の行が台帳にあれば成功（W3）。"""
    target = FakeLedgerObject(_bytes(LINES))
    other = TrialLedgerLine.of(with_nonce(started("z"), "9" * 32), _NEXT.digest)

    class _Then(FakeS3Client):
        def put_object(self, **kwargs: object) -> dict[str, object]:
            try:
                return dict(super().put_object(**kwargs))
            finally:
                target.store(bytes(target.data or b"") + ledger_line_bytes(other))

    client = _Then(target)
    client.put_faults.append("timeout_after")
    assert _ledger(target, client).append(_NEXT) == _NEXT


def test_a_write_whose_read_back_fails_is_write_failed() -> None:
    target, client, ledger = _one_writer("timeout_before")
    # 最初の読みは通し、書けなかった後の読み直しだけを失敗させる。
    client.get_faults.extend([None, client_error("InternalError", 500, "GetObject")])
    result = ledger.append(_NEXT)
    assert isinstance(result, TrialLedgerAppendRefused)
    assert result.kind is TrialLedgerRefusal.WRITE_FAILED
    assert "cannot be read again" in result.detail
    assert target.data == _bytes(LINES)


def test_a_refused_write_that_is_not_a_condition_failure_is_write_failed() -> None:
    target, _, ledger = _one_writer(client_error("AccessDenied", 403, "PutObject"))
    result = ledger.append(_NEXT)
    assert isinstance(result, TrialLedgerAppendRefused)
    assert result.kind is TrialLedgerRefusal.WRITE_FAILED
    assert target.data == _bytes(LINES)


def test_a_concurrent_conditional_write_conflict_is_tail_changed_when_the_tail_moved() -> None:
    """409（同時の条件つきの書き込みの衝突）は 412 と同じ扱い。末尾が動いていれば TAIL_CHANGED。"""
    target = FakeLedgerObject(_bytes(LINES))
    other = TrialLedgerLine.of(with_nonce(started("z"), "9" * 32), LINES[-1].digest)

    class _Conflict(FakeS3Client):
        def put_object(self, **kwargs: object) -> dict[str, object]:
            target.store(bytes(target.data or b"") + ledger_line_bytes(other))
            raise client_error("ConditionalRequestConflict", 409, "PutObject")

    result = _ledger(target, _Conflict(target)).append(_NEXT)
    assert isinstance(result, TrialLedgerAppendRefused)
    assert result.kind is TrialLedgerRefusal.TAIL_CHANGED


# --- 物が無い・削除の印・読めない ---------------------------------------------------------------


def test_a_delete_marker_reads_as_missing_and_an_append_writes_nothing() -> None:
    target = FakeLedgerObject(_bytes(LINES))
    target.delete()
    ledger = _ledger(target)

    read = ledger.read()
    assert isinstance(read, TrialLedgerReadFailure)
    assert read.kind is TrialLedgerDefect.FILE_MISSING
    appended = ledger.append(_NEXT)
    assert isinstance(appended, TrialLedgerAppendRefused)
    assert appended.kind is TrialLedgerRefusal.READ_FAILED
    assert appended.read_failure is not None
    assert appended.read_failure.kind is TrialLedgerDefect.FILE_MISSING
    assert target.data is None  # 追記で作らない（W2）


def test_a_read_that_is_denied_is_unreadable() -> None:
    target = FakeLedgerObject(_bytes(LINES))
    client = FakeS3Client(target)
    client.get_faults.append(client_error("AccessDenied", 403, "GetObject"))
    read = _ledger(target, client).read()
    assert isinstance(read, TrialLedgerReadFailure)
    assert read.kind is TrialLedgerDefect.FILE_UNREADABLE


def test_a_client_that_cannot_be_made_is_unreadable_and_nothing_is_written() -> None:
    def factory() -> S3ObjectClient:
        raise ProfileNotFound(profile="odyssey-runner")

    ledger = S3TrialLedger(bucket=BUCKET, key=KEY, client_factory=factory)
    appended = ledger.append(_FIRST)
    assert isinstance(appended, TrialLedgerAppendRefused)
    assert appended.kind is TrialLedgerRefusal.READ_FAILED
    assert appended.read_failure is not None
    assert appended.read_failure.kind is TrialLedgerDefect.FILE_UNREADABLE


# --- 保存（ExperimentStore）の台帳の操作が S3 の保存先へ向く -------------------------------------


def test_the_experiment_store_routes_only_the_ledger_to_the_s3_place(tmp_path: Path) -> None:
    """S3 の保存先を渡した保存は、手元の台帳のファイルを読みも書きもしない（仮置き 41）。"""
    repo = tmp_path / "repo"
    local = write_ledger(repo, [])
    target = FakeLedgerObject(b"")
    store = FileSystemExperimentStore(
        root=tmp_path / "out",
        experiment_name="exp",
        experiment_version=1,
        identity_of=lambda manifest: manifest.experiment_id,
        repo_root=repo,
        trial_ledger=_ledger(target),
    )
    assert isinstance(store, ExperimentStore)
    assert store.append_trial_ledger(_FIRST) == _FIRST
    contents = store.read_trial_ledger()
    assert isinstance(contents, TrialLedgerContents)
    assert contents.lines == (_FIRST,)
    assert target.data == ledger_line_bytes(_FIRST)
    assert local.read_bytes() == b""
    # 手元のファイルが無くても S3 の保存先で読み書きする。
    local.unlink()
    assert isinstance(store.read_trial_ledger(), TrialLedgerContents)


# --- botocore の Stubber で要求の中身を確かめる（仮置き 59）---------------------------------------


def _stubbed() -> tuple[Any, Stubber]:
    session = botocore.session.get_session()
    client = session.create_client(
        "s3",
        region_name=TRIAL_LEDGER_REGION,
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    return client, Stubber(client)


def _body(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


_KEYS = {"Bucket": BUCKET, "Key": TRIAL_LEDGER_OBJECT_KEY}


def test_stubbed_an_append_reads_then_writes_with_if_match_on_the_etag_it_read() -> None:
    client, stubber = _stubbed()
    data = _bytes(LINES)
    stubber.add_response("get_object", {"Body": _body(data), "ETag": '"e1"'}, dict(_KEYS))
    stubber.add_response(
        "put_object",
        {"ETag": '"e2"'},
        {**_KEYS, "Body": data + ledger_line_bytes(_NEXT), "IfMatch": '"e1"'},
    )
    with stubber:
        ledger = S3TrialLedger(bucket=BUCKET, client_factory=lambda: client)
        assert ledger.append(_NEXT) == _NEXT
    stubber.assert_no_pending_responses()


def test_stubbed_a_412_after_another_append_is_tail_changed() -> None:
    client, stubber = _stubbed()
    data = _bytes(LINES)
    other = TrialLedgerLine.of(with_nonce(started("z"), "9" * 32), LINES[-1].digest)
    stubber.add_response("get_object", {"Body": _body(data), "ETag": '"e1"'}, dict(_KEYS))
    stubber.add_client_error(
        "put_object",
        service_error_code="PreconditionFailed",
        http_status_code=412,
        expected_params={**_KEYS, "Body": data + ledger_line_bytes(_NEXT), "IfMatch": '"e1"'},
    )
    stubber.add_response(
        "get_object",
        {"Body": _body(data + ledger_line_bytes(other)), "ETag": '"e2"'},
        dict(_KEYS),
    )
    with stubber:
        ledger = S3TrialLedger(bucket=BUCKET, client_factory=lambda: client)
        result = ledger.append(_NEXT)
    assert isinstance(result, TrialLedgerAppendRefused)
    assert result.kind is TrialLedgerRefusal.TAIL_CHANGED
    stubber.assert_no_pending_responses()


def test_stubbed_a_missing_object_is_file_missing_and_no_write_is_attempted() -> None:
    client, stubber = _stubbed()
    stubber.add_client_error(
        "get_object", service_error_code="NoSuchKey", http_status_code=404, expected_params=_KEYS
    )
    with stubber:
        ledger = S3TrialLedger(bucket=BUCKET, client_factory=lambda: client)
        result = ledger.append(_FIRST)
    assert isinstance(result, TrialLedgerAppendRefused)
    assert result.kind is TrialLedgerRefusal.READ_FAILED
    stubber.assert_no_pending_responses()


def test_stubbed_a_torn_tail_is_cut_before_the_conditional_write() -> None:
    client, stubber = _stubbed()
    data = _bytes(LINES)
    stubber.add_response(
        "get_object", {"Body": _body(data + b'{"dig'), "ETag": '"e1"'}, dict(_KEYS)
    )
    stubber.add_response(
        "put_object",
        {"ETag": '"e2"'},
        {**_KEYS, "Body": data + ledger_line_bytes(_NEXT), "IfMatch": '"e1"'},
    )
    with stubber:
        ledger = S3TrialLedger(bucket=BUCKET, client_factory=lambda: client)
        assert ledger.append(_NEXT) == _NEXT
    stubber.assert_no_pending_responses()


# --- 名乗り（D37 §4.4）---------------------------------------------------------------------------


def test_the_named_profile_is_used_before_the_environment_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """プロファイルの名前を指定すると、環境変数の認証ではなくそのプロファイルで名乗る。

    D37 §4.4。
    """
    config = tmp_path / "config"
    config.write_text(
        "[profile ledger-test]\n"
        "aws_access_key_id = AKIDFROMPROFILE\n"
        "aws_secret_access_key = secret-from-profile\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDFROMENVIRONMENT")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-from-environment")

    client = s3_client(profile="ledger-test")

    credentials = client._request_signer._credentials  # type: ignore[attr-defined]
    assert credentials.access_key == "AKIDFROMPROFILE"
    assert client.meta.region_name == "ap-northeast-1"  # type: ignore[attr-defined]


def test_a_profile_that_does_not_exist_cannot_make_a_client() -> None:
    with pytest.raises(ProfileNotFound):
        s3_client(profile="no-such-profile")
