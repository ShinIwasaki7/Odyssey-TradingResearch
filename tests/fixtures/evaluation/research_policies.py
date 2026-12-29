"""テスト用の研究ポリシーと版の登録簿をテストの中のリポジトリのルートディレクトリに作る
（D09 §10.9・§13、D08 §2.3）。

テストは評価基準の値（D09 §17.3 の Q19〜Q32。未決定）に依存させず、テスト用の研究ポリシーと
登録簿を**テストの中のリポジトリのルートディレクトリ**に作って使う。
リポジトリの `registry.yaml` にはテスト用の版を載せない（D09 §10.9）。

- `policy_v3_text`: テスト用の版 3 以上の研究ポリシーの本文（評価基準の群を持つ形。値は人工
  データ向けの仮の値で、研究ポリシーではない）。キーごとに差し替えられる。版 4 以上は前提の記録と
  比較の前提を通貨ごとの形（D18 §3.4、仮置き 7）で書く（`TEST_BASIS_V4`・
  `TEST_COMPARISON_BASIS_V4`。USDJPY 1 通貨）。
  版 5 以上は、さらに損失の側の判定の 3 群（`validation.loss_concentration`・
  `validation.neighbor_floors`・`validation.deflated_downside_ratio`）と局面の値（`regimes`）を書く
  （研究ポリシー第 5 版の形。D24 §2.1・§8.1 の検査 E6。`TEST_VALIDATION_V5`・`TEST_REGIMES`）。
  版 6 以上は、比較の前提にスワップの値の版の参照（`swap`）を足し、手数料を 0 にする（研究ポリシー
  第 6 版の形。D34 §3.1・§4.1 の検査 E13。`TEST_COMPARISON_BASIS_V6`。値の版の識別子は人工の値）。
  版 7 以上は、通貨ごとの固定の幅の代わりに幅の表の版の参照（`spread_table`）を書く（研究ポリシー
  第 7 版の形。D50 v0.8 第6.1節の検査 E14: 全通貨が同じ 1 つの表の版。`TEST_COMPARISON_BASIS_V7`。
  表の版の識別子は人工の値）。
- `write_policy`: 作業場に研究ポリシーファイルを書く。版 4 以上では、テスト用の前提のファイル
  （`TEST_PREMISE_FILES`。読込が SHA-256 を実ファイルと照合する。D18 §3.4）も書く。
- `append_registry_entry`: 作業場の登録簿に1行足す（無ければ作る）。ダイジェストは作業場の
  研究ポリシーファイルを読込と同じ関数で読んで計算する。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.research_policy import (
    load_research_policy,
    research_policy_path,
    research_policy_registry_path,
)
from odyssey_fx.common.time import UtcTime

__all__ = [
    "DEFAULT_STANDARD_LINES",
    "TEST_BASIS",
    "TEST_BASIS_V4",
    "TEST_COMPARISON_BASIS",
    "TEST_COMPARISON_BASIS_V4",
    "TEST_COMPARISON_BASIS_V6",
    "TEST_COMPARISON_BASIS_V7",
    "TEST_PATH",
    "TEST_PREMISE_FILES",
    "TEST_REGIMES",
    "TEST_SPREAD_TABLE_RESEARCH_PART_DIGEST",
    "TEST_SPREAD_TABLE_VERSION_ID",
    "TEST_SWAP_RESEARCH_PART_DIGEST",
    "TEST_SWAP_VERSION_ID",
    "TEST_VALIDATION_V5",
    "TEST_VALIDATION_V5_GROUPS",
    "append_registry_entry",
    "meeting_lines",
    "policy_v3_text",
    "write_policy",
]

#: テスト用の評価基準の群の既定の行（`evaluation_standard:` の下。字下げ込み）。キー名で差し替える。
#: テスト用の前提の記録（研究ポリシー第 3 版の `basis`。2026-10-21 改訂。用途が機構の確認の版では
#: 実験の snapshot と照合しないので、値は形だけの仮の値）。
TEST_BASIS: Final = (
    "  basis:\n"
    "    snapshots:\n"
    f'      standard: "{"1" * 64}"\n'
    f'      candidate: "{"2" * 64}"\n'
    '    target_series: ["USDJPY/15m/bid", "USDJPY/1h/bid"]\n'
    "    premises:\n"
    + "\n".join(
        f'      - {{name: {name}, version: 1, path: "configs/premises/{name}.yaml",'
        f' sha256: "{"3" * 64}"}}'
        for name in (
            "time_rule_table",
            "approved_time_rule_tables",
            "calendar",
            "counting_rules",
            "fetch_manifest",
            "datasource",
            "timeframes",
        )
    )
)

#: 版 4 以上のテスト用の前提のファイル（作業場のルートディレクトリからの相対パス → 本文）。
#: 版 3 の 7 件・`verified_raw`・`symbol_USDJPY`（USDJPY の銘柄の設定。ファイル名は銘柄名。
#: D18 §3.1）。
TEST_PREMISE_FILES: Final[dict[str, str]] = {
    **{
        f"configs/premises/{name}.yaml": f"# テスト用の前提 {name}（研究ポリシーではない）\n"
        for name in (
            "time_rule_table",
            "approved_time_rule_tables",
            "calendar",
            "counting_rules",
            "fetch_manifest",
            "datasource",
            "timeframes",
            "verified_raw",
        )
    },
    "configs/premises/symbols/USDJPY.yaml": (
        "# テスト用の銘柄の設定（configs/symbols/USDJPY.yaml と同じ値）\n"
        "schema_version: 1\n"
        "symbol: USDJPY\n"
        "version: 1\n"
        'price_tick: "0.001"\n'
        'pip_size: "0.01"\n'
        'quantity_step: "1000"\n'
        'min_quantity: "1000"\n'
        'lot_size: "100000"\n'
    ),
}


def _premise_line(name: str, path: str) -> str:
    sha = hashlib.sha256(TEST_PREMISE_FILES[path].encode("utf-8")).hexdigest()
    return f'      - {{name: {name}, version: 1, path: "{path}", sha256: "{sha}"}}'


#: 版 4 以上のテスト用の前提の記録（通貨ごとの形。USDJPY 1 通貨。値は形だけの仮の値）。
TEST_BASIS_V4: Final = (
    "  basis:\n"
    "    symbols:\n"
    "      USDJPY:\n"
    f'        standard: "{"1" * 64}"\n'
    f'        candidate: "{"2" * 64}"\n'
    "    conversion_snapshots:\n"
    f'      standard: "{"1" * 64}"\n'
    f'      candidate: "{"2" * 64}"\n'
    '    target_series: ["USDJPY/15m/bid", "USDJPY/1h/bid"]\n'
    "    premises:\n"
    + "\n".join(
        _premise_line(
            name,
            "configs/premises/symbols/USDJPY.yaml"
            if name == "symbol_USDJPY"
            else f"configs/premises/{name}.yaml",
        )
        for name in (
            "time_rule_table",
            "approved_time_rule_tables",
            "calendar",
            "counting_rules",
            "fetch_manifest",
            "datasource",
            "timeframes",
            "verified_raw",
            "symbol_USDJPY",
        )
    )
)

#: 版 4 以上のテスト用の比較の前提（同梱の T02 の実験設定と同じ値。換算の上限も同じ 15 分）。
TEST_COMPARISON_BASIS_V4: Final = (
    "  comparison_basis:\n"
    '    account: {currency: "JPY", initial_balance: "1000000"}\n'
    '    risk_policy: {trial_risk_rate: "0.02", account_risk_cap: "0.20"}\n'
    '    commission_per_unit: "0.001"\n'
    "    entry_delay_bars: 0\n"
    '    conversion_policy: {pivot_currency: "USD", max_observation_skew: "PT15M"}\n'
    "    symbols:\n"
    '      USDJPY: {spread_offset: "0.02", entry_slippage: "0.01", close_slippage: "0.01",'
    ' adverse_fill_limit: "0.05"}'
)

#: 版 6 以上のテスト用のスワップの値の版の参照（人工の値。本物の値の版を指さない。D34 §12）。
TEST_SWAP_VERSION_ID: Final = "5" * 64
TEST_SWAP_RESEARCH_PART_DIGEST: Final = "6" * 64

#: 版 6 以上のテスト用の比較の前提（版 4 の形に `swap` を足し、手数料を 0 にする。D34 §3.1）。
TEST_COMPARISON_BASIS_V6: Final = (
    TEST_COMPARISON_BASIS_V4.replace('commission_per_unit: "0.001"', 'commission_per_unit: "0"')
    + "\n    swap:\n"
    + f'      version_id: "{TEST_SWAP_VERSION_ID}"\n'
    + f'      research_part_digest: "{TEST_SWAP_RESEARCH_PART_DIGEST}"\n'
    + "      early_period_method: R"
)

#: 版 7 以上のテスト用の幅の表の版の参照（人工の値。本物の表の版を指さない。D50 第6.1節）。
TEST_SPREAD_TABLE_VERSION_ID: Final = "3" * 64
TEST_SPREAD_TABLE_RESEARCH_PART_DIGEST: Final = "4" * 64

#: 版 7 以上のテスト用の比較の前提（版 6 の形の通貨ごとの固定の幅を、幅の表の版の参照にする。
#: 第 7 版の形は全通貨が同じ 1 つの表の版を指す。D50 v0.8 第6.1節の検査 E14）。
TEST_COMPARISON_BASIS_V7: Final = TEST_COMPARISON_BASIS_V6.replace(
    'spread_offset: "0.02",',
    f'spread_table: {{version_id: "{TEST_SPREAD_TABLE_VERSION_ID}",'
    f' research_part_digest: "{TEST_SPREAD_TABLE_RESEARCH_PART_DIGEST}"}},',
)

#: テスト用の比較の前提の固定（今の同梱の実験設定と同じ値）。
TEST_COMPARISON_BASIS: Final = (
    "  comparison_basis:\n"
    '    account: {currency: "JPY", initial_balance: "1000000"}\n'
    '    risk_policy: {trial_risk_rate: "0.02", account_risk_cap: "0.20"}\n'
    '    cost_model: {spread_offset: "0.02", commission_per_unit: "0.001",'
    ' entry_slippage: "0.01", close_slippage: "0.01"}\n'
    '    execution_policy: {entry_delay_bars: 0, adverse_fill_limits: {USDJPY: "0.05"}}'
)

#: テスト用の連続口座の検証経路の条件（指標集合 v2 の実験でも計れる純収益率だけで、必ず満たす
#: 水準。経路の最低条件は置かない。2026-10-21 改訂）。
TEST_PATH: Final = (
    "    path:\n"
    "      boundary: CARRY_IF_SAME_TRIAL\n"
    "      floors: []\n"
    "      aggregate:\n"
    '        - {metric: NET_RETURN_RATE, comparator: GE, threshold: "-1"}'
)

DEFAULT_STANDARD_LINES: Final[dict[str, str]] = {
    "purpose": "  purpose: MECHANISM_CHECK",
    "basis": TEST_BASIS,
    "comparison_basis": TEST_COMPARISON_BASIS,
    "split": (
        "  split:\n"
        '    range: {start: "2015-01-04T22:00:00Z", end: "2015-01-16T22:00:00Z"}\n'
        '    train_length: "4d"\n'
        '    validation_length: "2d"\n'
        "    window: ROLLING\n"
        '    purge: "0s"\n'
        "    partial_fold: AT_START\n"
        "    min_folds: 2"
    ),
    "selection": (
        "  selection:\n    metric: NET_RETURN_RATE\n    direction: MAXIMIZE\n    eligibility: []"
    ),
    "validation": (
        "  validation:\n"
        "    fold_floors:\n"
        '      - {metric: MAX_DRAWDOWN_MTM_RATE, comparator: LE, threshold: "0.2"}\n'
        "    aggregate:\n"
        '      - {metric: NET_RETURN_RATE, statistic: MEDIAN, comparator: GE, threshold: "0"}\n'
        + TEST_PATH
    ),
    "sufficiency": (
        "  sufficiency:\n"
        "    classes:\n"
        '      - {name: HIGH, min_train_trades_per_365d: "50",'
        " min_validation_trades_per_fold: 5, min_validation_trades_total: 20}\n"
        '      - {name: LOW, min_train_trades_per_365d: "0",'
        " min_validation_trades_per_fold: 1, min_validation_trades_total: 5}"
    ),
}


#: 版 5 以上のテスト用の損失の側の判定の 3 群（`validation:` の下。字下げ込み。値は D24 §7.1 の表の
#: 方針の値を写した仮の値で、研究ポリシーではない）。
TEST_VALIDATION_V5_GROUPS: Final = (
    "    loss_concentration:\n"
    "      worst_fold_metric: NET_RETURN_RATE_CLOSED_OUT\n"
    '      max_multiple_of_path_net: "1.0"\n'
    '      applies_when_path_net_return_at_least: "0.10"\n'
    "    neighbor_floors:\n"
    "      neighborhood: ONE_STEP_IN_WRITTEN_ORDER\n"
    "      interval: TRAIN\n"
    "      floors:\n"
    '        - {metric: MAX_DRAWDOWN_MTM_RATE_PEAK, comparator: LE, threshold: "0.30"}\n'
    '        - {metric: NET_RETURN_RATE_CLOSED_OUT, comparator: GE, threshold: "-0.30"}\n'
    "    deflated_downside_ratio:\n"
    "      method: DEFLATED_SHARPE_RATIO_FORM\n"
    '      downside_target: "0"\n'
    "      correlation: MEAN_PAIRWISE_PEARSON\n"
    '      min_probability: "0.95"'
)

#: 版 5 以上のテスト用の検証の条件（既定の版 3 の行に、区間末の評価を含む純収益率の fold の床と
#: 3 群を足したもの）。
TEST_VALIDATION_V5: Final = (
    "  validation:\n"
    "    fold_floors:\n"
    '      - {metric: MAX_DRAWDOWN_MTM_RATE, comparator: LE, threshold: "0.2"}\n'
    '      - {metric: NET_RETURN_RATE_CLOSED_OUT, comparator: GE, threshold: "-0.15"}\n'
    "    aggregate:\n"
    '      - {metric: NET_RETURN_RATE, statistic: MEDIAN, comparator: GE, threshold: "0"}\n'
    + TEST_PATH
    + "\n"
    + TEST_VALIDATION_V5_GROUPS
)

#: 版 5 以上のテスト用の局面の値（D23 §3.3 の値を写した仮の値。表示・分析用だけ）。
TEST_REGIMES: Final = (
    "  regimes:\n"
    "    role: DISPLAY_ONLY\n"
    '    timeframe: "1d"\n'
    "    direction: {ema_bars: 50, slope_bars: 20, atr_bars: 20,"
    ' dead_band_atr_multiple: "0.5"}\n'
    "    volatility: {atr_bars: 20, median_window_bars: 250}\n"
    "    label_at: LATEST_AVAILABLE_DAILY_BAR_AT_ENTRY"
)


def meeting_lines(version: int) -> dict[str, str]:
    """計算が全部終わった版なら必ず「満たす」になる、`policy_v3_text` の `replace` の値。

    標準の組が「満たす」の版だけが候補の組も計算する（D68 §3.1）ので、両組の記録を使うテストが
    指す。人工データの成績によらないように、条件の線と取引の件数の下限だけを緩める。
    """
    validation = TEST_VALIDATION_V5 if version >= 5 else DEFAULT_STANDARD_LINES["validation"]
    return {
        "validation": validation.replace(
            'statistic: MEDIAN, comparator: GE, threshold: "0"',
            'statistic: MEDIAN, comparator: GE, threshold: "-1"',
        ).replace('min_probability: "0.95"', 'min_probability: "0.01"'),
        "sufficiency": (
            "  sufficiency:\n    classes:\n"
            '      - {name: ALL, min_train_trades_per_365d: "0",'
            " min_validation_trades_per_fold: 0, min_validation_trades_total: 0}"
        ),
    }


def policy_v3_text(
    *,
    policy_id: str = "research_policy",
    version: int = 3,
    trials: int = 100,
    replace: dict[str, str | None] | None = None,
) -> str:
    """テスト用の版 3 以上の研究ポリシーの本文。

    `replace` はキー名（`purpose` / `split` / `selection` / `validation` / `sufficiency`、版 5
    以上は `regimes` も）から差し替える行への対応。`None` を渡すとそのキーを書かない（省略の拒否を
    確かめるため）。版 4 以上の既定の `basis`・`comparison_basis` は通貨ごとの形（D18 §3.4）。
    版 5 以上の既定の `validation` は損失の側の判定の 3 群を持ち、`regimes` を足す（D24 §2.1）。
    版 6 以上の既定の `comparison_basis` は `swap` を持ち、手数料が 0（D34 §3.1）。版 7 以上の既定は
    通貨ごとに幅の表の版を書く（D50 v0.8 第6.1節）。
    """
    lines = dict(DEFAULT_STANDARD_LINES)
    if version >= 4:
        lines["basis"] = TEST_BASIS_V4
        lines["comparison_basis"] = TEST_COMPARISON_BASIS_V4
    if version >= 5:
        lines["validation"] = TEST_VALIDATION_V5
        lines["regimes"] = TEST_REGIMES
    if version >= 6:
        lines["comparison_basis"] = TEST_COMPARISON_BASIS_V6
    if version >= 7:
        lines["comparison_basis"] = TEST_COMPARISON_BASIS_V7
    for key, value in (replace or {}).items():
        if value is None:
            lines.pop(key, None)
        else:
            lines[key] = value
    body = "\n".join(lines.values())
    return (
        "# テスト用。研究ポリシーではない（評価基準の値は人工データ向けの仮の値）。\n"
        "schema_version: 1\n"
        f"id: {policy_id}\n"
        f"version: {version}\n"
        "complexity_limits:\n"
        "  component_kinds: 30\n"
        "  instances: 36\n"
        "  parameters: 33\n"
        "  decision_outputs: 18\n"
        "search_limits:\n"
        f"  trials: {trials}\n"
        "evaluation_standard:\n"
        f"{body}\n"
    )


def write_policy(repo: Path, policy_id: str, version: int, text: str) -> Path:
    """作業場に研究ポリシーファイルを書く（保存先は `research_policy_path` と同じ規則）。

    版 4 以上では、テスト用の前提のファイル（`TEST_PREMISE_FILES`）も作業場に書く（読込が
    SHA-256 を実ファイルと照合する。D18 §3.4）。
    """
    if version >= 4:
        for relative, body in TEST_PREMISE_FILES.items():
            target = repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
    path = research_policy_path(repo, policy_id, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def append_registry_entry(
    repo: Path,
    policy_id: str,
    version: int,
    *,
    purpose: str | None = None,
    digest_hex: str | None = None,
    research_until: UtcTime | None = None,
) -> str:
    """作業場の登録簿に1行足し、足した行を返す（無ければ作る。D09 §10.9）。

    ダイジェストは作業場の研究ポリシーファイルから計算する（`digest_hex` で上書きできる）。
    `purpose` を省くと、評価基準の群を持つ版ではファイルの用途を写し、版 1・2 では書かない。
    `research_until` は計算のためにファイルを読むときの研究履歴の期間境界（省くと読込の既定）。
    評価範囲が既定の境界を超える版（読込が拒否する版。D09 §6.1 の検査6）を登録簿に載せるときに
    渡す（ダイジェストの入力に境界は入らない）。
    """
    registry = research_policy_registry_path(repo)
    registry.parent.mkdir(parents=True, exist_ok=True)
    path = research_policy_path(repo, policy_id, version)
    if research_until is None:
        policy = load_research_policy(path, policy_id=policy_id, version=version)
    else:
        policy = load_research_policy(
            path, policy_id=policy_id, version=version, research_until=research_until
        )
    digest = digest_hex or policy.digest.hex
    if purpose is None and policy.evaluation_standard is not None:
        purpose = policy.evaluation_standard.purpose.value
    fields = f"id: {policy_id}, version: {version}, digest: {digest!r}"
    if purpose is not None:
        fields += f", purpose: {purpose}"
    line = f"  - {{{fields}}}\n"
    if not registry.is_file():
        registry.write_text(
            "# テスト用の登録簿（テストの中のリポジトリの根に作る。D09 §10.9）\n"
            "schema_version: 1\nentries:\n",
            encoding="utf-8",
        )
    with registry.open("a", encoding="utf-8") as handle:
        handle.write(line)
    return line
