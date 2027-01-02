"""AWS の計算機を使う形の、計算の場所の設定（テスト用）。

リポジトリの `configs/runner/compute.yaml` は `place: mac` で、AWS の項目を持たない（D71 第3.1節）。
AWS の道のコードが残っている間、それを確かめるテストは、この設定を土台にする。中身は、AWS の項目を
消す前のリポジトリの設定と同じ値（D40 §8.2 の実装 PR 5 の形。数値は決定 11・12 と D37 §9）。
"""

from __future__ import annotations

from typing import Final

__all__ = ["AWS_COMPUTE"]

AWS_COMPUTE: Final = b"""\
schema_version: 1
place: auto
auto:
  rule: aws_first
aws:
  research_bucket: odyssey-research-bucket
  profile: odyssey-runner
  launch_template: odyssey-compute
  max_machines: 3
  max_reviews: 1
  monthly_budget_usd: 50
  prices_usd:
    instance_hour: 0.2604
    disk_gb_month: 0.096
    public_ip_hour: 0.005
    storage_month: 5
  workcopy_root: "~/.cache/odyssey-research-store"
  mirror_mac_results: true
"""
