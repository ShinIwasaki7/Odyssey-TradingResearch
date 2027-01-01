"""今の Mac から Mac Studio への引っ越しのツール（D71 第3.6節・第4節、D70 第5節）。

- `plan`: 写す物と写さない物の一覧を作り、人間が実行する `rsync` の命令を出す（今の Mac）。
- `hash`: 写した後の一覧を作る（Mac Studio）。
- `compare`: 写す前と後の一覧を比べる。
- `preflight`: 写す前の検査（Mac Studio）。
- `postcheck`: 写した後の検査（Mac Studio）。

**読むだけで、写さない・消さない・登録しない。** 書くのは、`--out` のフォルダの一覧とレポートだけ。
ファイルの中身は、SHA-256 の計算のためにバイト列として読む（解釈しない）。認証の値は読まない。
手順書は `docs/runs/mac_studio_migration_runbook.md`。
"""
