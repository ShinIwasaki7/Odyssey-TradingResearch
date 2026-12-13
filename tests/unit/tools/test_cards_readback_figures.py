"""読み戻しに出す規則の模式図（D41 §4.6・表 2-2、仮置き 24。D41 実装 PR 4）の試験。

人工のカード（`tests.fixtures.hypothesis_cards` の既定のカード）と、描く道具の試験と同じ人工の
台本（`tests.unit.tools.test_card_figures._script`）だけを使う。台本の値動きは架空（足の番号と
0〜100 の目盛り）。本物のカード・台本・実行器の置き場は読まない。
"""

from __future__ import annotations

import copy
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

WAITING = "<p class='figure-reason'>図はまだ無い（作成を待っている）</p>"
MISMATCH = "<p class='figure-reason'>カードが台本の後に変わった。作り直しを待っている</p>"


def _card() -> bytes:
    return card_bytes(card_data())


def _stored(script: dict[str, Any] | None = None, card: bytes | None = None) -> bytes:
    """実行器が置いた形の台本（カードの SHA-256 が入っている）。"""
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
    assert "AI の作業役（図の書き手）が書いた台本" in section
    assert "figure-reason" not in section
    # 最初の章（ひとことで）の前、見出しの後。
    assert page.index("</header>") < page.index("<section id='figures'>")
    assert page.index("<section id='figures'>") < page.index("<section id='summary'>")
    # 図の見た目（描く道具の CSS）と、読み戻しの色の名前への当てはめがある。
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
    # 実行器が SHA-256 を入れていない台本（図の書き手の出力のまま）は不一致でなく不合格。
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
    """図の作成の記録の理由（実装 PR 3 の後に足す差し込み口）は、台本が無いときだけ出る。"""
    assert readback.figure_status_reason(tmp_path, CARD_ID) is None  # PR 3 の前は常に無い
    monkeypatch.setattr(readback, "figure_status_reason", lambda _dir, _card: "人工の理由")
    figure = readback.load_figure(tmp_path, CARD_ID)
    assert figure == FigureInput(status_reason="人工の理由")
    section = _section(build(_card(), figure=figure).html)
    assert section == "<h2>規則の図</h2><p class='figure-reason'>人工の理由</p>"
    (tmp_path / f"{CARD_ID}.figure.yaml").write_bytes(_stored())
    figure = readback.load_figure(tmp_path, CARD_ID)
    assert figure.status_reason is None
    assert "<div class='rule-figs'>" in _section(build(_card(), figure=figure).html)


def test_all_reads_scripts_from_the_default_place_under_the_repo_root(tmp_path: Path) -> None:
    """`--all` の既定の台本の置き場は `<repo-root>/runs/runner/figures`（D41 の仮置き 10・24）。"""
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
    # 一覧のページには図を出さない（図はカードのページだけ）。
    assert "<div class='rule-figs'>" not in (cards / "index.html").read_text(encoding="utf-8")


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
