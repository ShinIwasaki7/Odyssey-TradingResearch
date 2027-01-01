"""スワップの値の封印の部分の取り込み（D29 §3.9、実装 PR 2b-1）のテスト。人工データだけを使う。

第3.9.10節のテストの表との対応（2b-1 の分。W8・W9 は読む口の PR 2b-2）:

- W1 許可: 定義が無い・設定のダイジェストが合わない・原ファイルのハッシュが違う → 読み始めない
  （区分が研究履歴・保存先が外の要求は `tests/unit/evaluation/test_quality_permit_swap.py`）。
- W2 fail-closed: 開始の行を書けなければ読まない。終了の行を書けなければ結果を出さない。
- W3 元の版の照合: 承認前・原ファイルの SHA-256 が違う・封印の部分の行のハッシュが違う → 止まる。
- W5 識別子: 同じ入力なら同じ識別子、研究の期間の部分のダイジェストは元の版と同じ。
- W6 値を出さない: 目印の値・封印の行の日付・行番号が、標準出力・閲覧の記録・報告・manifest・例外の
  文のどれにも現れない。
- W7 研究の読む口: 後継の版を研究の run の読む口で読んでも `sealed/` を開かず、2024 年以後は引けな
  い。
- W11 承認: 既存の `approve` で 1 回だけ承認でき、識別子は変わらない。1 バイト変えると承認が失敗す
  る。
- W4（区切り）・検査の失敗・W10（通信）は `tests/unit/marketdata/test_swap_sealed_intake.py`。
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.quality_checks import QUALITY_CHECKS_DIRECTORY
from odyssey_fx.app.quality_check import QualityCheckRefused
from odyssey_fx.app.swap_sealed import (
    SWAP_SEALED_CALENDAR_PATH,
    SealedSwapAccepted,
    SwapSealedRefused,
    accept_sealed_swap,
    swap_sealed_config_digest,
)
from odyssey_fx.evaluation.domain.quality_permit import QualityPermitRefusal
from odyssey_fx.marketdata.adapters import swap_table_store
from odyssey_fx.marketdata.adapters.quality_access_log_store import QUALITY_ACCESS_LOCK_PATH
from odyssey_fx.marketdata.adapters.swap_table_store import load_swap_table
from odyssey_fx.marketdata.domain.errors import SealedSwapStop
from odyssey_fx.marketdata.domain.swap_table import (
    SEALED_INGESTED,
    SwapLookupMiss,
    SwapTable,
    SwapTableRef,
    version_id,
)
from tests.fixtures.swap_ingest import NOW, SEALED_MARKER
from tests.fixtures.swap_sealed import (
    FETCH_DATE,
    SEALED_FIRST,
    SEALED_LAST,
    SealedRepo,
    fixed_ids,
    fixed_now,
    sealed_csv_rows,
    sealed_repo,
)
from tools.ops.swap_ingest.stages import approve

REPO_ROOT = Path(__file__).resolve().parents[3]


def _accept(repo: SealedRepo, **kwargs: Any) -> Any:
    return accept_sealed_swap(
        repo_root=repo.root,
        base=kwargs.get("base", repo.base),
        fetch_date=kwargs.get("fetch_date", FETCH_DATE),
        now=fixed_now,
        new_id=fixed_ids(),
    )


def _versions(repo: SealedRepo) -> list[str]:
    return sorted(p.name for p in repo.tables.iterdir() if not p.name.startswith("_"))


def _all_text_under(directory: Path) -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(directory.rglob("*"))
        if path.is_file() and path.suffix in (".json", ".html")
    )


# --- 結果の形と W5 識別子 ---------------------------------------------------------------------


def test_the_successor_holds_the_sealed_part_and_keeps_the_research_digest(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    result = _accept(repo)
    assert isinstance(result, SealedSwapAccepted)
    manifest = repo.manifest(result.version_id)
    base = repo.manifest(repo.base)
    identity = manifest["identity"]
    assert manifest["id"] == result.version_id == version_id(identity)
    assert result.version_id != repo.base
    # 研究の期間の部分のダイジェストは元の版と同じ（仮置き 25・150【決定】）。
    assert manifest["research_part_digest"] == base["research_part_digest"]
    assert result.research_part_digest == base["research_part_digest"]
    assert manifest["base"] == {
        "id": repo.base,
        "research_part_digest": base["research_part_digest"],
    }
    # 識別の材料は封印の部分だけが違う（0 で埋めた行・表・規則は元の版のまま。仮置き 153）。
    assert {k: v for k, v in identity.items() if k != "sealed_part"} == {
        k: v for k, v in base["identity"].items() if k != "sealed_part"
    }
    sealed = identity["sealed_part"]
    assert sealed["status"] == SEALED_INGESTED
    assert sealed["calendar"] == {"id": "fx_ny17_oanda", "version": 2}
    # partition ごとの行の数は取引日の終わりの数 × 2（カレンダーだけから決まる）。
    assert all(rows % 2 == 0 for _, _, _, rows, _ in sealed["partitions"])
    assert {cls for _, cls, _, _, _ in sealed["partitions"]} == {
        "HOLDOUT_SINCE_2024",
        "FORWARD_HOLDOUT",
    }
    # 表は元の版と同じバイト列（研究の期間の行をそのまま引き継ぐ）。
    assert (repo.tables / result.version_id / "table.csv").read_bytes() == (
        repo.tables / repo.base / "table.csv"
    ).read_bytes()
    assert manifest["approval"] is None
    assert manifest["sealed_part"]["checks"] == {
        "1": "PASS",
        "2": "PASS",
        "3": "PASS",
        "7": "NO_WARNING",
        "9": "WARNING",  # 人工の目印の値は買い・売りとも正
        "10": "PASS",
    }


def test_the_same_inputs_give_the_same_successor_identifier(tmp_path: Path) -> None:
    first = _accept(sealed_repo(tmp_path / "a"))
    second = _accept(sealed_repo(tmp_path / "b"))
    assert isinstance(first, SealedSwapAccepted) and isinstance(second, SealedSwapAccepted)
    assert first.version_id == second.version_id


def test_a_different_sealed_value_gives_a_different_identifier(tmp_path: Path) -> None:
    from tests.fixtures.swap_sealed import sealed_csv_rows

    first = _accept(sealed_repo(tmp_path / "a"))
    second = _accept(sealed_repo(tmp_path / "b", sealed=sealed_csv_rows(value="987.654322")))
    assert isinstance(first, SealedSwapAccepted) and isinstance(second, SealedSwapAccepted)
    assert first.version_id != second.version_id
    assert first.research_part_digest == second.research_part_digest


def test_the_access_log_has_a_completed_start_and_end_row(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    result = _accept(repo)
    rows = [json.loads(line) for line in repo.access_log().splitlines()]
    assert [row["row_kind"] for row in rows] == ["START", "END"]
    assert rows[0]["tool"] == {"name": "oanda_swap_sealed_accept", "version": "1"}
    assert rows[0]["targets"][0]["location"] == (
        "data/raw/oanda_swap/2026-12-01/Tokyo-mt4-and-mt5swaps.csv"
    )
    assert rows[0]["targets"][0]["symbol"] is None
    assert rows[1]["result"] == "COMPLETED"
    assert result.access_id == rows[0]["access_id"]


# --- W1 許可 ------------------------------------------------------------------------------


def test_without_a_definition_nothing_is_read_or_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sealed_repo(tmp_path, with_definition=False)
    read: list[str] = []
    import odyssey_fx.app.swap_sealed as module

    def never(*args: Any, **kwargs: Any) -> bytes:
        read.append("x")
        return b""

    monkeypatch.setattr(module, "read_permitted_raw", never)
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.NO_DEFINITION
    assert read == []
    assert _versions(repo) == [repo.base]
    assert repo.access_log() == ""


def test_a_changed_config_file_no_longer_matches_the_definition(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    calendar = repo.root / SWAP_SEALED_CALENDAR_PATH
    calendar.write_text(calendar.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.DEFINITION_MISMATCH
    assert _versions(repo) == [repo.base]
    assert repo.access_log() == ""


def test_the_repository_definition_matches_the_repository_config_files() -> None:
    """版管理の許可の定義の設定のダイジェストが、今の 3 つの設定のファイルと一致する。"""
    text = (REPO_ROOT / QUALITY_CHECKS_DIRECTORY / "oanda_swap_sealed_accept.yaml").read_text(
        encoding="utf-8"
    )
    assert f"config_digest: {swap_sealed_config_digest(REPO_ROOT)}\n" in text


# --- W3 元の版の照合 ----------------------------------------------------------------------------


def test_an_unapproved_base_is_refused_before_reading(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path, approve_base=False)
    with pytest.raises(SwapSealedRefused, match="承認前"):
        _accept(repo)
    assert repo.access_log() == ""
    assert _versions(repo) == [repo.base]


def test_a_successor_cannot_be_the_base_of_another_successor(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    result = _accept(repo)
    out: list[str] = []
    assert (
        approve(
            repo.workspace.layout,
            version=result.version_id,
            by="tester",
            comment=None,
            now=NOW,
            out=out.append,
        )
        == 0
    )
    with pytest.raises(SwapSealedRefused, match="未取り込みでない"):
        _accept(repo, base=result.version_id)


def test_a_raw_file_that_differs_from_the_records_is_not_used(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    raw = repo.root / "data" / "raw" / "oanda_swap" / FETCH_DATE / "Tokyo-mt4-and-mt5swaps.csv"
    raw.write_bytes(raw.read_bytes() + b"\n")
    with pytest.raises(SealedSwapStop, match="does not match its recorded SHA-256"):
        _accept(repo)
    rows = [json.loads(line) for line in repo.access_log().splitlines()]
    assert [row.get("result") for row in rows] == [None, "STOPPED"]
    assert _versions(repo) == [repo.base]
    assert not any(p.name.startswith(".staging") for p in repo.tables.iterdir())


def test_a_fetch_record_with_another_hash_is_refused_before_reading(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    record = repo.root / "docs" / "data" / f"oanda_swap_fetch_{FETCH_DATE}" / "manifest.json"
    payload = json.loads(record.read_text(encoding="utf-8"))
    payload["sha256"] = "0" * 64
    record.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(SwapSealedRefused, match="SHA-256"):
        _accept(repo)
    assert repo.access_log() == ""


def test_a_sealed_row_hash_that_differs_from_the_base_record_stops(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    manifest = repo.manifest(repo.base)
    manifest["sealed_part"]["sha256"] = "0" * 64
    repo.write_manifest(repo.base, manifest)
    with pytest.raises(SealedSwapStop, match="仮置き 151"):
        _accept(repo)
    assert _versions(repo) == [repo.base]
    assert not any(p.name.startswith(".staging") for p in repo.tables.iterdir())


# --- W2 fail-closed ------------------------------------------------------------------------------


def test_without_a_start_row_nothing_is_read(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    (repo.root / QUALITY_ACCESS_LOCK_PATH).write_text("held\n")
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.RECORD_FAILED
    assert _versions(repo) == [repo.base]


def test_without_an_end_row_no_successor_is_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sealed_repo(tmp_path)
    real = swap_table_store.stage_sealed_successor

    def stage_then_lock(*args: Any, **kwargs: Any) -> Path:
        staging = real(*args, **kwargs)
        (repo.root / QUALITY_ACCESS_LOCK_PATH).write_text("held\n")
        return staging

    import odyssey_fx.app.swap_sealed as module

    monkeypatch.setattr(module, "stage_sealed_successor", stage_then_lock)
    with pytest.raises(QualityCheckRefused) as caught:
        _accept(repo)
    assert caught.value.refusal.kind is QualityPermitRefusal.RECORD_FAILED
    assert _versions(repo) == [repo.base]
    assert not any(p.name.startswith(".staging") for p in repo.tables.iterdir())
    assert len(repo.access_log().splitlines()) == 1  # 開始の行だけ


# --- W6 値を出さない ------------------------------------------------------------------------------


def _sealed_dates() -> list[str]:
    """封印の部分の行の日付のうち、日付の範囲（最初と最後）でないもの。"""
    from tests.fixtures.swap_ingest import research_days

    days = research_days(SEALED_FIRST, SEALED_LAST)
    return [d.isoformat() for d in days[1:-1]]


def test_no_output_carries_a_sealed_value_or_a_sealed_row_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = sealed_repo(tmp_path)
    code = main(
        ["swap", "accept-sealed", "--base", repo.base, "--fetch-date", FETCH_DATE]
        + ["--repo-root", str(repo.root)]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    (successor,) = [v for v in _versions(repo) if v != repo.base]
    texts = {
        "stdout": captured.out + captured.err,
        "access_log": repo.access_log(),
        "reports_and_manifest": _all_text_under(repo.tables / successor),
    }
    for where, text in texts.items():
        assert SEALED_MARKER not in text, where
        for day in _sealed_dates():
            assert day not in text, (where, day)
    assert "後継の版を作った" in captured.out


def test_a_one_side_blank_row_is_accepted_without_showing_its_day_or_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """片方だけが空欄の封印の行があっても後継の版を作り、0 にした日付と件数をどこにも出さない
    （D29 §3.3 の 2027-01-01 の注記と「封印の部分の報告の制限」）。"""
    shown = []
    for name, text in (("blank", ""), ("full", "-2.5")):
        rows = sealed_csv_rows()
        row = next(r for r in rows if r[:2] == ["2024-01-09", "EUR/USD"])
        row[2] = text
        repo = sealed_repo(tmp_path / name, sealed=rows)
        code = main(
            ["swap", "accept-sealed", "--base", repo.base, "--fetch-date", FETCH_DATE]
            + ["--repo-root", str(repo.root)]
        )
        captured = capsys.readouterr()
        assert code == 0, captured.out + captured.err
        (successor,) = [v for v in _versions(repo) if v != repo.base]
        output = captured.out + captured.err + repo.access_log()
        output += _all_text_under(repo.tables / successor)
        assert "2024-01-09" not in output
        # ハッシュ・識別子・時刻・保存先のほかは、空欄の無い CSV の出力と同じ。
        for path in (str(repo.root), repo.base, successor):
            output = output.replace(path, "X")
        shown.append(re.sub(r"[0-9a-f]{12,}|\d{4}-\d{2}-\d{2}T[0-9:.]+Z?", "X", output))
    assert shown[0] == shown[1]


def test_a_stop_after_reading_withholds_foreign_exception_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """封印の部分を読んだ後の、値を含みうる例外の文は出さない（仮置き 155）。"""
    repo = sealed_repo(tmp_path)
    import odyssey_fx.app.swap_sealed as module

    def leaky(*args: Any, **kwargs: Any) -> Any:
        raise ValueError(f"bad value {SEALED_MARKER} on 2024-01-10 at line 37")

    monkeypatch.setattr(module, "build_sealed_part", leaky)
    with pytest.raises(SealedSwapStop) as caught:
        _accept(repo)
    message = str(caught.value)
    assert SEALED_MARKER not in message
    assert "2024-01-10" not in message
    assert "37" not in message
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert "ValueError" in message


# --- W7 研究の読む口 -------------------------------------------------------------------------


def test_the_research_reader_never_opens_the_sealed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sealed_repo(tmp_path)
    result = _accept(repo)
    out: list[str] = []
    assert (
        approve(
            repo.workspace.layout,
            version=result.version_id,
            by="tester",
            comment=None,
            now=NOW,
            out=out.append,
        )
        == 0
    )
    real_read_bytes = Path.read_bytes
    real_read_text = Path.read_text
    real_open = Path.open

    def guard(path: Path) -> Path:
        if "sealed" in path.parts:
            raise AssertionError(f"the research reader opened {path}")
        return path

    def read_bytes(self: Path) -> bytes:
        return real_read_bytes(guard(self))

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        return real_read_text(guard(self), *args, **kwargs)

    def open_(self: Path, *args: Any, **kwargs: Any) -> Any:
        return real_open(guard(self), *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "open", open_)
    manifest = json.loads(
        real_read_text(repo.tables / result.version_id / "manifest.json", encoding="utf-8")
    )
    loaded = load_swap_table(
        repo.tables,
        SwapTableRef(
            version_id=result.version_id, research_part_digest=manifest["research_part_digest"]
        ),
    )
    assert isinstance(loaded, SwapTable)
    assert loaded.last_date <= date(2023, 12, 31)
    assert loaded.lookup(date(2024, 1, 10), "USDJPY", "LONG") is SwapLookupMiss.AFTER_LAST_DATE


# --- W11 承認 -------------------------------------------------------------------------------


def test_the_successor_is_approved_once_and_keeps_its_identifier(tmp_path: Path) -> None:
    repo = sealed_repo(tmp_path)
    result = _accept(repo)
    out: list[str] = []
    layout = repo.workspace.layout
    assert (
        approve(
            layout, version=result.version_id, by="tester", comment=None, now=NOW, out=out.append
        )
        == 0
    )
    manifest = repo.manifest(result.version_id)
    assert manifest["id"] == result.version_id == version_id(manifest["identity"])
    assert manifest["approval"]["by"] == "tester"
    assert (
        approve(
            layout, version=result.version_id, by="tester", comment=None, now=NOW, out=out.append
        )
        == 1
    )


@pytest.mark.parametrize("change", ["one_byte", "extra_file", "missing_file"])
def test_a_changed_sealed_file_fails_the_approval(tmp_path: Path, change: str) -> None:
    repo = sealed_repo(tmp_path)
    result = _accept(repo)
    sealed_dir = repo.tables / result.version_id / "sealed"
    first = sorted(p for p in sealed_dir.rglob("*.csv"))[0]
    if change == "one_byte":
        data = bytearray(first.read_bytes())
        data[-2] = (data[-2] + 1) % 256 or 1
        first.write_bytes(bytes(data))
    elif change == "extra_file":
        shutil.copyfile(first, first.with_name("19990101T0000Z.csv"))
    else:
        first.unlink()
    out: list[str] = []
    code = approve(
        repo.workspace.layout,
        version=result.version_id,
        by="tester",
        comment=None,
        now=NOW,
        out=out.append,
    )
    assert code == 1
    assert "封印の部分のファイルが記録と合わない" in "\n".join(out)
    assert repo.manifest(result.version_id)["approval"] is None


@pytest.mark.parametrize(
    ("raw_copy", "accepted"),
    [
        ("/somewhere/else/data/raw/oanda_swap/2026-12-01/Tokyo-mt4-and-mt5swaps.csv", True),
        ("data/raw/oanda_swap/2026-12-02/Tokyo-mt4-and-mt5swaps.csv", False),
        ("/x/data/raw/oanda_swapx/2026-12-01/Tokyo-mt4-and-mt5swaps.csv", False),
    ],
)
def test_the_recorded_raw_copy_may_be_absolute_but_must_name_the_place(
    tmp_path: Path, raw_copy: str, accepted: bool
) -> None:
    repo = sealed_repo(tmp_path)
    record = repo.root / "docs" / "data" / f"oanda_swap_fetch_{FETCH_DATE}" / "manifest.json"
    payload = json.loads(record.read_text(encoding="utf-8"))
    payload["raw_copy"] = raw_copy
    record.write_text(json.dumps(payload), encoding="utf-8")
    if accepted:
        assert isinstance(_accept(repo), SealedSwapAccepted)
    else:
        with pytest.raises(SwapSealedRefused, match="保存先"):
            _accept(repo)
