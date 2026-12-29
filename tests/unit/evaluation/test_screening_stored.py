"""事前スクリーニングの結果の読み取り（D46 実装 PR 5。
`read_stored_screening`・`decode_screening`）。

人工の相場と人工の合図の成果物だけを使う。形の違うファイルで落ちず、決まった理由の文か
`KernelValueError` になることを確かめる。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.screening_artifact import (
    StoredScreening,
    decode_screening,
    read_stored_screening,
    screening_json_bytes,
    write_screening,
)
from odyssey_fx.evaluation.application.screening_stage import (
    ScreeningArtifact,
    screen_card,
    unavailable_screening,
)
from tests.fixtures.evaluation import screening_market as sm


@pytest.fixture(scope="module")
def card() -> ScreeningArtifact:
    return screen_card(
        sm.meta(),
        trials=(sm.trial_signals(0), sm.trial_signals(1, days=10)),
        rejected_trials=(2,),
        minute_source=sm.RecordingSource(sm.minute_bars()),
        hour_source=sm.RecordingSource(sm.hour_bars()),
        permutation_count=40,
    )


def _read(version: Path, card: ScreeningArtifact, **changed: Any) -> StoredScreening | str | None:
    wanted = {
        "experiment_name": card.experiment_name,
        "experiment_version": card.experiment_version,
        **changed,
    }
    return read_stored_screening(version, **wanted)


def test_a_decoded_result_is_the_same_result(card: ScreeningArtifact) -> None:
    found = decode_screening(screening_json_bytes(card))
    assert card.result is not None
    assert found.trials == card.result.trials
    assert (found.experiment_name, found.experiment_version) == (card.experiment_name, 1)
    empty = unavailable_screening(sm.meta(), rejected_trials=(), reason="r")
    assert decode_screening(screening_json_bytes(empty)).trials == ()


def _set(path: tuple[str | int, ...], value: object) -> Callable[[dict[str, Any]], object]:
    def change(data: dict[str, Any]) -> object:
        item: Any = data
        for key in path[:-1]:
            item = item[key]
        item[path[-1]] = value
        return data

    return change


def _drop(path: tuple[str | int, ...]) -> Callable[[dict[str, Any]], object]:
    def change(data: dict[str, Any]) -> object:
        item: Any = data
        for key in path[:-1]:
            item = item[key]
        del item[path[-1]]
        return data

    return change


@pytest.mark.parametrize(
    "change",
    [
        lambda data: [data],
        lambda data: None,
        _set(("schema",), "other/v1"),
        _set(("experiment_name",), 3),
        _set(("experiment_version",), True),
        _set(("experiment_version",), "1"),
        _set(("status",), "MAYBE"),
        _set(("status",), ["AVAILABLE"]),
        _set(("period",), "2017"),
        _set(("period", "end"), None),
        _drop(("period",)),
        _set(("trials",), []),
        _set(("trials",), {}),
        _set(("trials",), [1]),
        _drop(("trials",)),
        _drop(("trials", 0, "horizons")),
        _set(("trials", 0, "horizons"), []),
        _set(("trials", 0, "horizons", 0), "x"),
        _drop(("trials", 0, "horizons", 0, "rank_r")),
        _set(("trials", 0, "horizons", 0, "rank_r"), None),
        _set(("trials", 0, "horizons", 0, "rank_r"), 0.5),
        _set(("trials", 0, "horizons", 0, "rank_r"), "NaN"),
        _set(("trials", 0, "horizons", 0, "rank_r"), "1e5"),
        _set(("trials", 0, "horizons", 0, "rank_r"), "2"),
        _set(("trials", 0, "horizons", 0, "measured_count"), -1),
        _set(("trials", 0, "signal_count"), 1.5),
        _set(("trials", 0, "signal_count"), True),
        _set(("trials", 0, "seed"), 1),
        _set(("trials", 0, "seed"), "-1"),
        _set(("trials", 0, "status"), "UNKNOWN"),
        _set(("trials", 0, "status"), {}),
        _set(("trials", 0, "trial_index"), 1),
    ],
)
def test_a_malformed_result_is_one_kind_of_error(
    card: ScreeningArtifact, change: Callable[[dict[str, Any]], object]
) -> None:
    data = change(json.loads(screening_json_bytes(card)))
    with pytest.raises(KernelValueError):
        decode_screening(json.dumps(data).encode())


@pytest.mark.parametrize(
    "raw", [b"", b"\xff\xfe", b"{", pytest.param(b"[" * 200_000, id="nested"), b"NaN", b'"x"']
)
def test_unreadable_bytes_are_one_kind_of_error(raw: bytes) -> None:
    with pytest.raises(KernelValueError):
        decode_screening(raw)


def test_no_files_mean_no_section(card: ScreeningArtifact, tmp_path: Path) -> None:
    assert _read(tmp_path, card) is None
    # 失敗した試みの保存先だけが残る版も「結果が無い」。
    (tmp_path / "screening" / "attempts" / "1").mkdir(parents=True)
    assert _read(tmp_path, card) is None


def test_the_stored_result_carries_the_text_and_digests(
    card: ScreeningArtifact, tmp_path: Path
) -> None:
    data, markdown = write_screening(tmp_path / "screening", card)
    found = _read(tmp_path, card)
    assert isinstance(found, StoredScreening)
    assert found.markdown == markdown.read_text(encoding="utf-8")
    assert found.json_sha256 == hashlib.sha256(data.read_bytes()).hexdigest()
    assert found.markdown_sha256 == hashlib.sha256(markdown.read_bytes()).hexdigest()


def test_a_result_of_another_version_or_experiment_is_a_reason(
    card: ScreeningArtifact, tmp_path: Path
) -> None:
    write_screening(tmp_path / "screening", card)
    for changed in ({"experiment_name": "other"}, {"experiment_version": 2}):
        found = _read(tmp_path, card, **changed)
        assert isinstance(found, str) and "この版と違う" in found


@pytest.mark.parametrize(
    ("name", "body", "reason"),
    [
        ("screening.json", None, "`screening.json` が無い"),
        ("screening.md", None, "`screening.md` が無い"),
        ("screening.json", b"\xff", "`screening.json` の形が違う"),
        ("screening.json", b"[]", "`screening.json` の形が違う"),
        pytest.param("screening.json", b"[" * 200_000, "`screening.json` の形が違う", id="nested"),
        ("screening.md", b"\xff", "`screening.md` が UTF-8 でない"),
    ],
)
def test_a_broken_file_is_a_reason(
    card: ScreeningArtifact, tmp_path: Path, name: str, body: bytes | None, reason: str
) -> None:
    write_screening(tmp_path / "screening", card)
    target = tmp_path / "screening" / name
    target.unlink()
    if body is not None:
        target.write_bytes(body)
    assert _read(tmp_path, card) == reason


@pytest.mark.parametrize("name", ["screening.json", "screening.md"])
def test_a_link_or_a_directory_is_not_followed(
    card: ScreeningArtifact, tmp_path: Path, name: str
) -> None:
    write_screening(tmp_path / "screening", card)
    target = tmp_path / "screening" / name
    moved = tmp_path / "elsewhere"
    target.rename(moved)
    target.symlink_to(moved)
    assert _read(tmp_path, card) == f"`{name}` が普通のファイルでない"
    target.unlink()
    target.mkdir()
    assert _read(tmp_path, card) == f"`{name}` が普通のファイルでない"
