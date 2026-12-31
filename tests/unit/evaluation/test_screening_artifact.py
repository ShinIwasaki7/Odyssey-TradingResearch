"""事前スクリーニングの成果物のファイル（D46 実装 PR 2。`evaluation.adapters.screening_artifact`
のテスト）。

人工の相場と人工の合図だけを使う。値はすべて架空で、成績の値は確かめない（形・件数・書き方だけ）。

- `screening.json`: 同じ中身なら同じバイト列・指数を使わない十進数・合図ごとの値を持たない
  （決定 D46-I10）・出せないときは理由だけ。
- `screening.md`: 見本の形の見出しと表・件数が少ない列の表示・出せないときの見出し。
- 書き方: 両方を新しく書く・既にあれば何も書かずに止める・一時のファイルを残さない。
"""

from __future__ import annotations

import json
from decimal import Inexact, localcontext
from pathlib import Path

import pytest

from odyssey_fx.evaluation.adapters.screening_artifact import (
    SCREENING_JSON_NAME,
    SCREENING_MARKDOWN_NAME,
    screening_json_bytes,
    screening_markdown,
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


def test_the_json_is_the_same_bytes_for_the_same_content(card: ScreeningArtifact) -> None:
    assert screening_json_bytes(card) == screening_json_bytes(card)
    data = json.loads(screening_json_bytes(card))
    assert data["schema"] == "odyssey-fx/screening/v1"
    assert data["status"] == "AVAILABLE" and data["unavailable_reason"] is None
    assert data["verdict"] == "DISPLAY_ONLY" and data["mode"] == "DISPLAY_ONLY"
    assert data["line"] is None
    assert data["attempt"] == 1 and data["launch_id"] == "launch-1"
    assert data["period"] == {"start": "2019-01-07T00:00:00Z", "end": "2019-02-02T00:00:00Z"}
    assert data["rejected_trials"] == [2]
    assert [item["entry_request_count"] for item in data["trials"]] == [32, 20]


def test_the_json_holds_counts_and_tables_but_no_value_per_signal(card: ScreeningArtifact) -> None:
    data = json.loads(screening_json_bytes(card))
    trial = data["trials"][0]
    assert len(trial["horizons"]) == 4
    keys = set(trial) | {key for horizon in trial["horizons"] for key in horizon}
    assert not any("decision_time" in key or key == "signals" for key in keys)
    # 十進数は指数を使わない文字列で書く。
    for horizon in trial["horizons"]:
        for key in ("signal_mean_r", "rank_r"):
            value = horizon[key]
            assert value is None or ("E" not in value and "e" not in value)


def test_an_unavailable_artifact_writes_only_its_reason() -> None:
    artifact = unavailable_screening(sm.meta(), rejected_trials=(), reason="1 分足を読めない: x")
    data = json.loads(screening_json_bytes(artifact))
    assert data["status"] == "UNAVAILABLE" and data["verdict"] is None
    assert data["unavailable_reason"] == "1 分足を読めない: x" and data["trials"] == []
    text = screening_markdown(artifact)
    assert "## 事前スクリーニングを出せなかった" in text and "理由: 1 分足を読めない: x" in text


def test_the_markdown_has_the_mockup_sections(card: ScreeningArtifact) -> None:
    text = screening_markdown(card)
    assert text.startswith("# 事前スクリーニング（判定に使わない）— 表示だけ（線はまだ無い）\n")
    for heading in (
        "## 試行ごと・時点ごとの比べ",
        "## 試行ごとのまとめ",
        "## 副の物差し: ATR の倍数での比べ（参考）",
        "## 読み方の注意",
    ):
        assert heading in text
    assert "- 期間: 2019-01-07〜2019-02-02（最初の選定区間。どの検証区間にも入らない）" in text
    assert "- コンパイルが通らず run を作らなかった試行: 2" in text
    # 20 件の試行は件数が少ない（30 件未満）と出て、分類は「判定できない（件数が少ない）」。
    assert "件数が少ない（30 件未満）" in text
    assert "判定できない（件数が少ない）" in text
    assert "| 試行 0（entry.window=20） | 32 |" in text
    assert "−0.00" not in text


def test_both_files_are_written_new_and_never_overwritten(
    card: ScreeningArtifact, tmp_path: Path
) -> None:
    json_path, markdown_path = write_screening(tmp_path / "attempt-1", card)
    assert json_path.read_bytes() == screening_json_bytes(card)
    assert markdown_path.read_text(encoding="utf-8") == screening_markdown(card)
    assert sorted(path.name for path in json_path.parent.iterdir()) == [
        SCREENING_JSON_NAME,
        SCREENING_MARKDOWN_NAME,
    ]
    other = unavailable_screening(sm.meta(), rejected_trials=(), reason="r")
    with pytest.raises(FileExistsError):
        write_screening(tmp_path / "attempt-1", other)
    assert json_path.read_bytes() == screening_json_bytes(card)


def test_the_display_does_not_depend_on_the_callers_decimal_context(
    card: ScreeningArtifact,
) -> None:
    expected = screening_markdown(card)
    with localcontext() as context:
        context.prec = 4
        context.traps[Inexact] = True
        assert screening_markdown(card) == expected
