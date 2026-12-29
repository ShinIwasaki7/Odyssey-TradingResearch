"""読み戻しに出す規則の模式図（D41 §4.6・表 2-2、仮置き 24。D41 実装 PR 4）のテスト。

人工のカード（`tests.fixtures.hypothesis_cards` の既定のカード）と、描くツールのテストと同じ人工の
台本（`tests.unit.tools.test_card_figures._script`）だけを使う。台本の値動きは架空（足の番号と
0〜100 の目盛り）。本物のカード・台本・Voyager Research Engine の保存先は読まない。
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.hypothesis_cards import card_bytes, card_data
from tests.unit.tools.test_card_figures import CARD_ID, _dump, _script
from tools.cards import readback
from tools.cards.figure_script import card_sha256
from tools.cards.figures import FIGURES_CSS
from tools.cards.readback import FigureInput, build, main
from tools.ops.research_runner.figure_store import (
    DONE,
    GAVE_UP,
    NEEDED,
    RESULT_BOUNDARY,
    RESULT_CHECK_FAILED,
    RESULT_LOST,
    RESULTS,
    RUNNING,
    FigureRecord,
    FigureStore,
)

WAITING = "<p class='figure-reason'>図はまだ無い（作成を待っている）</p>"
MISMATCH = "<p class='figure-reason'>カードが台本の後に変わった。作り直しを待っている</p>"
MAKING = "<p class='figure-reason'>図を作っている</p>"


#: 諦めた記録の結果の識別子ごとの画面の言葉（D43 §9 の決定 16・17）。
GAVE_UP_WORDS = {
    RESULT_CHECK_FAILED: "台本が機械の検査に落ちた",
    RESULT_LOST: "AI の図の書き手が結果を残さずに消えた（Voyager Research Engine の再起動など）",
    RESULT_BOUNDARY: "AI の図の書き手の後に、読むだけのはずの材料の写しが変わっていた",
}


def _gave_up(result: str) -> str:
    """諦めたときの 1 文（`result` は結果の識別子。言葉の無いものは「不明」）。"""
    reason = GAVE_UP_WORDS.get(result, "不明")
    return (
        f"<p class='figure-reason'>図を作るのを諦めた（理由: {reason}）。作り直すには、"
        "メインの worktree で次のコマンドを実行する: uv run python -m tools.ops.research_runner "
        f"figures-reset {CARD_ID}</p>"
    )


def test_the_gave_up_words_cover_every_result_and_show_no_identifier() -> None:
    """諦めた記録の結果の識別子は、すべて画面の言葉を持つ。言葉にも諦めたときの文にも、英字の
    識別子・設計書の番号・「実行器」を出さない（D43 §9 の決定 16・17。仮置き 18）。"""
    words = readback._GAVE_UP_WORDS
    assert set(words) == set(RESULTS)
    for result in RESULTS:
        text = readback.FIGURE_GAVE_UP.format(reason=words[result], card=CARD_ID)
        assert not re.search(r"[A-Z]{2,}_|\bD\d\d|§|実行器", text), text
    for result, word in GAVE_UP_WORDS.items():
        assert words[result] == word


def _card() -> bytes:
    return card_bytes(card_data())


def _stored(script: dict[str, Any] | None = None, card: bytes | None = None) -> bytes:
    """Voyager Research Engine が置いた形の台本（カードの SHA-256 が入っている）。"""
    data = copy.deepcopy(script if script is not None else _script())
    data["card_sha256"] = card_sha256(card if card is not None else _card())
    return _dump(data)


def _section(page: str) -> str:
    """規則の図の章（`#figures`）の中身。"""
    return page.split("<section id='figures'>", 1)[1].split("</section>", 1)[0]


def test_a_stored_script_that_passes_is_drawn_before_the_first_chapter() -> None:
    page = build(_card(), figure=FigureInput(script=_stored())).html
    section = _section(page)
    assert section.startswith("<h2>規則の図</h2>")
    assert "<div class='rule-figs'>" in section
    assert section.count("<svg ") == 2  # 入る合図と出口（市場の状態は無い）
    assert "この戦略には市場の状態の条件が無い" in section
    assert "AI のエージェント（図の書き手）が書いた台本" in section
    assert "figure-reason" not in section
    # 最初の章（ひとことで）の前、見出しの後。
    assert page.index("</header>") < page.index("<section id='figures'>")
    assert page.index("<section id='figures'>") < page.index("<section id='summary'>")
    # 図の見た目（描くツールの CSS）と、読み戻しの色の名前への当てはめがある。
    assert FIGURES_CSS.strip().splitlines()[0] in page
    assert "#figures { --sub: var(--muted); --rail: var(--line); }" in page


def test_the_same_card_and_script_give_the_same_bytes(tmp_path: Path) -> None:
    """R1 を保つ: 同じカードと同じ台本から同じバイト列。台本は書き換えない。"""
    figures = tmp_path / "figures"
    figures.mkdir()
    script = figures / f"{CARD_ID}.figure.yaml"
    script.write_bytes(_stored())
    before = script.read_bytes()
    card = tmp_path / f"{CARD_ID}.yaml"
    card.write_bytes(_card())
    first, second = tmp_path / "a.html", tmp_path / "b.html"
    for out in (first, second):
        assert main([str(card), "--figures-dir", str(figures), "--out", str(out)]) == 0
    assert first.read_bytes() == second.read_bytes()
    assert "<div class='rule-figs'>" in first.read_text(encoding="utf-8")
    assert script.read_bytes() == before
    assert sorted(path.name for path in figures.iterdir()) == [script.name]


def test_no_script_says_the_figure_is_waiting() -> None:
    for figure in (None, FigureInput()):
        section = _section(build(_card(), figure=figure).html)
        assert section == f"<h2>規則の図</h2>{WAITING}"


def test_a_card_changed_after_the_script_is_a_mismatch() -> None:
    """カードのバイト列が台本の後に変わった（凍結の前の直し）: 図を描かず不一致の 1 文。"""
    changed = _card() + b"# changed after the script\n"
    section = _section(build(changed, figure=FigureInput(script=_stored())).html)
    assert section == f"<h2>規則の図</h2>{MISMATCH}"


def test_a_changed_card_with_other_failures_still_says_mismatch() -> None:
    """カードが変わると網羅などにも落ちうる。理由は不一致の 1 つに絞る。"""
    script = _script()
    script["figures"]["entry"]["steps"][0]["components"] = ["fast_ema"]  # slow_ema が漏れる
    changed = _card() + b"# changed\n"
    section = _section(build(changed, figure=FigureInput(script=_stored(script))).html)
    assert MISMATCH in section


@pytest.mark.parametrize(
    ("change", "items"),
    [
        (lambda s: s["figures"]["entry"]["marks"].append({"kind": "arrow"}), "台本の形"),
        (lambda s: s["figures"]["entry"]["marks"].pop(), "番号の対応"),
        (
            lambda s: s["figures"]["entry"]["steps"][0].update(components=["fast_ema"]),
            "部品の網羅と役割",
        ),
        (
            lambda s: s["figures"]["exit"]["steps"][0].update(text="直近 37 本の安値を損切り"),
            "数の照らし合わせ",
        ),
        (lambda s: s["figures"]["entry"]["path"].append([50, 101]), "目盛り"),
    ],
)
def test_a_script_that_fails_the_check_names_the_failed_items(change: Any, items: str) -> None:
    script = _script()
    change(script)
    section = _section(build(_card(), figure=FigureInput(script=_stored(script))).html)
    assert section == (f"<h2>規則の図</h2><p class='figure-reason'>検査に落ちた: {items}</p>")
    assert "<svg" not in section


def test_several_failed_items_are_listed_once_in_the_check_order() -> None:
    script = _script()
    script["figures"]["entry"]["path"].append([50, 101])  # 目盛り
    script["figures"]["entry"]["marks"].pop()  # 番号の対応
    script["figures"]["exit"]["marks"].pop()  # 番号の対応（2 件目）
    section = _section(build(_card(), figure=FigureInput(script=_stored(script))).html)
    assert "検査に落ちた: 番号の対応・目盛り</p>" in section


def test_a_script_for_another_card_or_without_the_sha_fails_the_card_item() -> None:
    other = _script()
    other["card"] = "h-20261120-other-card"
    section = _section(build(_card(), figure=FigureInput(script=_stored(other))).html)
    assert "検査に落ちた: カードとの一致" in section
    # Voyager Research Engine が SHA-256 を入れていない台本（図の書き手の出力のまま）
    # は不一致でなく不合格。
    section = _section(build(_card(), figure=FigureInput(script=_dump(_script()))).html)
    assert "検査に落ちた:" in section and "カードとの一致" in section


def test_a_sha256_with_a_trailing_newline_is_not_a_mismatch() -> None:
    """形の正しい SHA-256 だけを不一致に数える（末尾の改行つきは「カードとの一致」の不合格）。"""
    data = _script()
    data["card_sha256"] = card_sha256(_card() + b"# changed\n") + "\n"
    section = _section(build(_card(), figure=FigureInput(script=_dump(data))).html)
    assert "検査に落ちた:" in section and "カードとの一致" in section
    assert MISMATCH not in section


def test_text_that_is_not_a_script_is_a_form_failure() -> None:
    section = _section(build(_card(), figure=FigureInput(script=b"- not\n- a script\n")).html)
    assert "検査に落ちた: 台本の形" in section


def test_a_script_place_that_is_not_a_plain_file_is_a_form_failure(tmp_path: Path) -> None:
    figures = tmp_path / "figures"
    (figures / f"{CARD_ID}.figure.yaml").mkdir(parents=True)
    assert readback.load_figure(figures, CARD_ID) == FigureInput(unreadable=True)
    real = tmp_path / "real.yaml"
    real.write_bytes(_stored())
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / f"{CARD_ID}.figure.yaml").symlink_to(real)
    assert readback.load_figure(linked, CARD_ID) == FigureInput(unreadable=True)
    section = _section(build(_card(), figure=FigureInput(unreadable=True)).html)
    assert "検査に落ちた: 台本の形" in section


def test_the_status_hook_is_used_only_when_there_is_no_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """図の作成の記録の理由（`figure_status_reason`）は、台本が無いときだけ出る。"""
    assert readback.figure_status_reason(tmp_path, CARD_ID) is None  # 記録が無い
    monkeypatch.setattr(readback, "figure_status_reason", lambda _dir, _card: "人工の理由")
    figure = readback.load_figure(tmp_path, CARD_ID)
    assert figure == FigureInput(status_reason="人工の理由")
    section = _section(build(_card(), figure=figure).html)
    assert section == "<h2>規則の図</h2><p class='figure-reason'>人工の理由</p>"
    (tmp_path / f"{CARD_ID}.figure.yaml").write_bytes(_stored())
    figure = readback.load_figure(tmp_path, CARD_ID)
    assert figure.status_reason is None
    assert "<div class='rule-figs'>" in _section(build(_card(), figure=figure).html)


# --- 図の作成の記録（実装 PR 3 の `figure_store`）による理由（D41 §4.6・表 2-2・表 2-4） ----------


def _record(figures: Path, state: str, *, attempts: int = 1, result: str | None = None) -> None:
    """Voyager Research Engine と同じ書き手（`FigureStore.save`）で人工の図の作成の記録を置く。"""
    FigureStore(figures).save(
        FigureRecord(
            card=CARD_ID,
            state=state,
            attempts=attempts,
            result=result,
            updated_at="2026-12-14T00:00:00Z",
        )
    )


def _status(figures: Path) -> Path:
    return figures / f"{CARD_ID}.status.json"


def _shown(figures: Path, card: bytes | None = None) -> str:
    figure = readback.load_figure(figures, CARD_ID)
    return _section(build(card if card is not None else _card(), figure=figure).html)


def test_a_running_record_without_a_script_says_the_figure_is_being_made(tmp_path: Path) -> None:
    _record(tmp_path, RUNNING)
    assert readback.figure_status_reason(tmp_path, CARD_ID) == "図を作っている"
    assert _shown(tmp_path) == f"<h2>規則の図</h2>{MAKING}"


@pytest.mark.parametrize("result", [RESULT_CHECK_FAILED, RESULT_LOST, RESULT_BOUNDARY])
def test_a_gave_up_record_without_a_script_names_the_result_and_the_reset(
    tmp_path: Path, result: str
) -> None:
    _record(tmp_path, GAVE_UP, attempts=2, result=result)
    assert _shown(tmp_path) == f"<h2>規則の図</h2>{_gave_up(result)}"


@pytest.mark.parametrize("result", [None, "SOMETHING_ELSE", "<b>x</b>"])
def test_a_gave_up_record_with_an_unknown_result_says_unknown(
    tmp_path: Path, result: str | None
) -> None:
    _record(tmp_path, GAVE_UP, attempts=2, result=result)
    assert _shown(tmp_path) == f"<h2>規則の図</h2>{_gave_up('不明')}"


def test_a_gave_up_record_whose_result_is_not_a_string_says_unknown(tmp_path: Path) -> None:
    _record(tmp_path, GAVE_UP, attempts=2, result=RESULT_CHECK_FAILED)
    data = json.loads(_status(tmp_path).read_text(encoding="utf-8"))
    data["result"] = ["FIGURE_CHECK_FAILED"]  # ハッシュできない値でも止まらない
    _status(tmp_path).write_text(json.dumps(data), encoding="utf-8")
    assert _shown(tmp_path) == f"<h2>規則の図</h2>{_gave_up('不明')}"


@pytest.mark.parametrize(("state", "attempts"), [(NEEDED, 0), (NEEDED, 1), (DONE, 1)])
def test_other_records_without_a_script_say_the_figure_is_waiting(
    tmp_path: Path, state: str, attempts: int
) -> None:
    """やり直しを待つ（要る・試み 0 と 1）と、できたのに台本が無い（Voyager Research Engine は
    「要る」とみなす）。"""
    _record(tmp_path, state, attempts=attempts)
    assert readback.figure_status_reason(tmp_path, CARD_ID) is None
    assert _shown(tmp_path) == f"<h2>規則の図</h2>{WAITING}"


@pytest.mark.parametrize(
    "broken",
    [
        b"{not json",
        b"[]",
        b'{"schema_version": 2, "card": "h-20261120-dual-ema", "state": "running"}',
        b'{"schema_version": 1, "card": "h-20261120-dual-ema", "state": "making"}',
        b'{"schema_version": 1, "card": "h-20261120-dual-ema", "state": ["running"]}',
        b'{"schema_version": 1, "card": "h-20261120-other-card", "state": "running"}',
        b'{"schema_version": 1, "card": "h-20261120-dual-ema", "state": "running", "attempts": 3}',
        b"\xff\xfe",
        b"[" * 100_000 + b"]" * 100_000,
    ],
)
def test_a_broken_record_says_the_figure_is_waiting(tmp_path: Path, broken: bytes) -> None:
    """読めない・形の違う記録で読み戻しを止めない（「まだ無い」を出す）。"""
    _status(tmp_path).write_bytes(broken)
    assert readback.figure_status_reason(tmp_path, CARD_ID) is None
    assert _shown(tmp_path) == f"<h2>規則の図</h2>{WAITING}"


def test_a_record_place_that_is_not_a_plain_file_says_the_figure_is_waiting(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    _record(source, RUNNING)
    linked = tmp_path / "linked"
    linked.mkdir()
    _status(linked).symlink_to(_status(source))  # リンクの記録は読まない
    assert _shown(linked) == f"<h2>規則の図</h2>{WAITING}"
    directory = tmp_path / "directory"
    _status(directory).mkdir(parents=True)
    assert _shown(directory) == f"<h2>規則の図</h2>{WAITING}"


def test_a_figures_place_that_is_not_a_plain_directory_has_no_status_reason(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    _record(real, RUNNING)
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    assert readback.figure_status_reason(linked, CARD_ID) is None
    a_file = tmp_path / "a-file"
    a_file.write_bytes(b"not a directory")
    assert readback.figure_status_reason(a_file, CARD_ID) is None
    assert readback.figure_status_reason(tmp_path / "missing", CARD_ID) is None


def test_a_card_id_that_is_not_a_place_name_has_no_status_reason(tmp_path: Path) -> None:
    for card_id in ("H-20261120-Upper", "../escape", ""):
        assert readback.figure_status_reason(tmp_path, card_id) is None


@pytest.mark.parametrize("state", [RUNNING, GAVE_UP])
def test_a_script_that_passes_wins_over_the_record(tmp_path: Path, state: str) -> None:
    """表 2-2: 台本があれば記録を見ない。検査に通る台本は記録によらず図を出す。"""
    _record(tmp_path, state, attempts=2, result=RESULT_CHECK_FAILED)
    (tmp_path / f"{CARD_ID}.figure.yaml").write_bytes(_stored())
    section = _shown(tmp_path)
    assert "<div class='rule-figs'>" in section
    assert "figure-reason" not in section


@pytest.mark.parametrize("state", [RUNNING, GAVE_UP])
def test_a_mismatched_script_says_mismatch_whatever_the_record(tmp_path: Path, state: str) -> None:
    """表 2-4 の最後の行: 前の台本は新しい台本を置くまで残り、読み戻しは「不一致」を出す。

    諦めた後も、表 2-2 の「不一致」の行どおり不一致の 1 文を出す（PR の仮置き）。
    """
    _record(tmp_path, state, attempts=2, result=RESULT_CHECK_FAILED)
    (tmp_path / f"{CARD_ID}.figure.yaml").write_bytes(_stored())
    changed = _card() + b"# changed after the script\n"
    assert _shown(tmp_path, changed) == f"<h2>規則の図</h2>{MISMATCH}"


def test_a_failing_script_says_the_failed_items_whatever_the_record(tmp_path: Path) -> None:
    _record(tmp_path, GAVE_UP, attempts=2, result=RESULT_CHECK_FAILED)
    script = _script()
    script["figures"]["entry"]["path"].append([50, 101])
    (tmp_path / f"{CARD_ID}.figure.yaml").write_bytes(_stored(script))
    section = _shown(tmp_path)
    assert section == "<h2>規則の図</h2><p class='figure-reason'>検査に落ちた: 目盛り</p>"


def test_the_command_reads_the_record_next_to_the_scripts(tmp_path: Path) -> None:
    """`--figures-dir` の記録を読み、記録は書き換えない。同じ入力から同じバイト列（R1）。"""
    figures = tmp_path / "figures"
    _record(figures, GAVE_UP, attempts=2, result=RESULT_LOST)
    before = _status(figures).read_bytes()
    card = tmp_path / f"{CARD_ID}.yaml"
    card.write_bytes(_card())
    first, second = tmp_path / "a.html", tmp_path / "b.html"
    for out in (first, second):
        assert main([str(card), "--figures-dir", str(figures), "--out", str(out)]) == 0
    assert first.read_bytes() == second.read_bytes()
    assert _gave_up(RESULT_LOST) in first.read_text(encoding="utf-8")
    assert _status(figures).read_bytes() == before
    assert sorted(path.name for path in figures.iterdir()) == [_status(figures).name]


def test_all_reads_scripts_from_the_default_place_under_the_repo_root(tmp_path: Path) -> None:
    """`--all` の既定の台本の保存先は `<repo-root>/runs/runner/figures`（D41 の仮置き 10・24）。"""
    queue = tmp_path / "research/hypotheses/queue"
    queue.mkdir(parents=True)
    (queue / f"{CARD_ID}.yaml").write_bytes(_card())
    other = card_data(title="other-card")
    (queue / "h-20261120-other-card.yaml").write_bytes(card_bytes(other))
    figures = tmp_path / "runs/runner/figures"
    figures.mkdir(parents=True)
    (figures / f"{CARD_ID}.figure.yaml").write_bytes(_stored())
    out = tmp_path / "out"
    assert main(["--all", "--repo-root", str(tmp_path), "--runs-root", str(out)]) == 0
    cards = out / "runs/viewer/cards"
    drawn = (cards / f"{CARD_ID}.html").read_text(encoding="utf-8")
    waiting = (cards / "h-20261120-other-card.html").read_text(encoding="utf-8")
    assert "<div class='rule-figs'>" in drawn
    assert WAITING in waiting
    # カードの一覧のページはやめた（D43 §6.2）。
    assert not (cards / "index.html").exists()


def test_figures_dir_overrides_the_default(tmp_path: Path) -> None:
    card = tmp_path / f"{CARD_ID}.yaml"
    card.write_bytes(_card())
    default = tmp_path / "runs/runner/figures"
    default.mkdir(parents=True)
    (default / f"{CARD_ID}.figure.yaml").write_bytes(_stored())
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = tmp_path / "page.html"
    args = [str(card), "--repo-root", str(tmp_path), "--out", str(out)]
    assert main([*args, "--figures-dir", str(elsewhere)]) == 0
    assert WAITING in out.read_text(encoding="utf-8")
    assert main(args) == 0
    assert "<div class='rule-figs'>" in out.read_text(encoding="utf-8")


def test_the_page_with_figures_does_not_reach_outside() -> None:
    page = build(_card(), figure=FigureInput(script=_stored())).html
    assert re.search(r"(?:src|href|action)=['\"]?(?:https?:)?//", page) is None
    assert "fetch(" not in page and "XMLHttpRequest" not in page
    assert "@import" not in page and "url(http" not in page
