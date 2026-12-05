"""S3 の条件つきの書き込みを、版の保持のある台帳の置き場で人工の物で確かめる（D37 の仮置き 39）。

試行台帳の S3 の置き場（`odyssey_fx.evaluation.adapters.s3_trial_ledger`。D37 §5.4）は、次の 3 つを
土台にしている。どれも【一般知識】で、実装 PR 4 の最初に本物の S3 で確かめる（D37 §10 の 7）。

1. 条件つきの書き込み: `If-Match`（ETag が同じなら書く。違えば 412）と `If-None-Match: *`
   （無ければ作る。あれば 412）。
2. 書いた直後に読めること（強い整合）: 書いた直後の読みが新しい中身と ETag を返す。
3. 版の保持のあるバケットでも 1 が使えること: 古い ETag での `If-Match` は、古い版が残っていても
   412 で断られる。上書きの前の中身は古い版として残る。

**この道具は人間の go の後に、人間の管理者が走らせる**（AWS の費用は数セント。D37 §10 の 7）。
`--execute` を付けなければ、計画を表示するだけで AWS を呼ばない。台帳の物
（`trial_ledger.jsonl`）には触れない: 書くのは `--prefix` の下の、実行ごとに乱数で名前を付けた
人工の物 1 つだけ（中身は価格でも成績でもない固定の文字列）。後片付け（`--cleanup`）は、この実行
で作った物の版だけを版の識別子を指定して消す（台帳の置き場では消すのは管理者だけ。D37 §4.4）。

手順（人間。実装 PR 1 の型板の配備の後）:

1. 計画を見る: `uv run python -m tools.survey.s3_conditional_write_check
   --bucket <台帳の置き場> --profile <管理者のプロファイル>`
2. 走らせる: 同じ引数に `--execute --cleanup --report <控えのパス>` を足す。
3. 結果の JSON の `passed` が `true` なら仮置き 39 は確かめ済み。`false` なら台帳の切り替え
   （D37 §5.4.5）に進まず、結果を設計役に渡す（D37 §15「条件つきの書き込みが思った通りに
   動かない」）。

結果の JSON には、バケットの名前・物の名前・各手順の合否と HTTP の状態だけを書く（鍵・アカウント
の番号・利用者の名前は書かない）。
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from odyssey_fx.evaluation.adapters.s3_trial_ledger import (
    TRIAL_LEDGER_OBJECT_KEY,
    TRIAL_LEDGER_REGION,
)

#: 人工の物を置く接頭辞の既定（台帳の物 `trial_ledger.jsonl` とは名前が重ならない）。
DEFAULT_PREFIX = "checks/conditional-write/"
#: 人工の物の中身（価格・成績を含まない固定の文字列）。
FIRST_BODY = b'{"check":"conditional-write","step":1}\n'
SECOND_BODY = FIRST_BODY + b'{"check":"conditional-write","step":2}\n'


@dataclass
class Step:
    """確かめの 1 手順の結果。"""

    name: str
    expected: str
    passed: bool
    observed: str


@dataclass
class Report:
    """確かめの結果（D37 の仮置き 39）。"""

    bucket: str
    key: str
    region: str
    executed: bool
    steps: list[Step] = field(default_factory=list)
    cleaned: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.executed and bool(self.steps) and all(step.passed for step in self.steps)

    def payload(self) -> dict[str, Any]:
        return {**asdict(self), "passed": self.passed}


def _status(error: ClientError) -> str:
    response = error.response or {}
    code = response.get("Error", {}).get("Code", "")
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return f"{status} {code}".strip()


def plan(bucket: str, key: str) -> list[str]:
    """`--execute` なしで表示する手順（AWS を呼ばない）。"""
    return [
        f"0. get_bucket_versioning {bucket}: 版の保持が Enabled であること",
        f"1. put_object {key} If-None-Match=* : 作れる（200）",
        f"2. put_object {key} If-None-Match=* : 既にあるので 412",
        f"3. get_object {key}: 1 の中身と ETag（書いた直後に読める）",
        f"4. put_object {key} If-Match=<3 の ETag>: 書ける（200）",
        f"5. put_object {key} If-Match=<3 の ETag>（古い ETag）: 412（古い版があっても断る）",
        f"6. get_object {key}: 4 の中身と新しい ETag（書いた直後に読める）",
        f"7. list_object_versions {key}: 版が 2 つ（上書きの前の中身が古い版として残る）",
        "8. （--cleanup のとき）この実行で作った版だけを版の識別子を指定して消す",
    ]


def check(client: Any, bucket: str, key: str, *, cleanup: bool) -> Report:
    """本物の S3（か Stubber）に当てて手順 0〜8 を行う。途中で失敗しても後片付けはする。"""
    report = Report(bucket=bucket, key=key, region=TRIAL_LEDGER_REGION, executed=True)

    def record(name: str, expected: str, observed: str, passed: bool) -> bool:
        report.steps.append(Step(name=name, expected=expected, passed=passed, observed=observed))
        return passed

    def call(operation: Callable[..., Any], **kwargs: Any) -> tuple[Any, str]:
        try:
            response = operation(**kwargs)
        except ClientError as exc:
            return None, _status(exc)
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode", 200)
        return response, str(status)

    try:
        versioning, observed = call(client.get_bucket_versioning, Bucket=bucket)
        enabled = versioning is not None and versioning.get("Status") == "Enabled"
        state = observed if versioning is None else str(versioning.get("Status"))
        if not record("0 versioning", "Enabled", state, enabled):
            return report
        _, observed = call(
            client.put_object, Bucket=bucket, Key=key, Body=FIRST_BODY, IfNoneMatch="*"
        )
        record("1 create if none", "200", observed, observed == "200")
        _, observed = call(
            client.put_object, Bucket=bucket, Key=key, Body=FIRST_BODY, IfNoneMatch="*"
        )
        record("2 create again", "412", observed, observed.startswith("412"))
        first, observed = call(client.get_object, Bucket=bucket, Key=key)
        first_body = b"" if first is None else first["Body"].read()
        first_etag = None if first is None else first.get("ETag")
        record(
            "3 read after create",
            "the body of 1 and an ETag",
            observed,
            first_body == FIRST_BODY and bool(first_etag),
        )
        if not first_etag:
            return report
        _, observed = call(
            client.put_object, Bucket=bucket, Key=key, Body=SECOND_BODY, IfMatch=first_etag
        )
        record("4 write if match", "200", observed, observed == "200")
        _, observed = call(
            client.put_object, Bucket=bucket, Key=key, Body=SECOND_BODY, IfMatch=first_etag
        )
        record("5 write on a stale ETag", "412", observed, observed.startswith("412"))
        second, observed = call(client.get_object, Bucket=bucket, Key=key)
        second_body = b"" if second is None else second["Body"].read()
        second_etag = None if second is None else second.get("ETag")
        record(
            "6 read after write",
            "the body of 4 and a new ETag",
            observed,
            second_body == SECOND_BODY and bool(second_etag) and second_etag != first_etag,
        )
        versions, observed = call(client.list_object_versions, Bucket=bucket, Prefix=key)
        found = (
            []
            if versions is None
            else [item for item in versions.get("Versions", []) if item.get("Key") == key]
        )
        record("7 old version kept", "2 versions", f"{len(found)} versions", len(found) == 2)
    finally:
        if cleanup:
            report.cleaned = _cleanup(client, bucket, key)
    return report


def _cleanup(client: Any, bucket: str, key: str) -> list[str]:
    """この実行で作った物（`key`）の版と削除の印だけを、版の識別子を指定して消す。"""
    removed: list[str] = []
    try:
        listed = client.list_object_versions(Bucket=bucket, Prefix=key)
    except (ClientError, BotoCoreError):
        return removed
    for group in ("Versions", "DeleteMarkers"):
        for item in listed.get(group, []):
            if item.get("Key") != key:
                continue
            client.delete_object(Bucket=bucket, Key=key, VersionId=item["VersionId"])
            removed.append(str(item["VersionId"]))
    return removed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", required=True, help="台帳の置き場のバケットの名前")
    parser.add_argument("--profile", required=True, help="人間の管理者のプロファイルの名前")
    parser.add_argument("--prefix", default=DEFAULT_PREFIX, help="人工の物を置く接頭辞")
    parser.add_argument("--execute", action="store_true", help="本物の S3 を呼ぶ（人間の go の後）")
    parser.add_argument("--cleanup", action="store_true", help="作った物の版を消す")
    parser.add_argument("--report", type=Path, help="結果の JSON を書くパス")
    return parser


def main(
    argv: Sequence[str] | None = None, *, make_client: Callable[[str], Any] | None = None
) -> int:
    args = _parser().parse_args(argv)
    prefix = args.prefix if args.prefix.endswith("/") else f"{args.prefix}/"
    key = f"{prefix}{secrets.token_hex(8)}.jsonl"
    if key == TRIAL_LEDGER_OBJECT_KEY or not prefix.strip("/"):
        print("台帳の物と同じ名前・接頭辞なしには書かない", file=sys.stderr)
        return 2
    if not args.execute:
        print("計画だけ（--execute を付けると本物の S3 を呼ぶ。人間の go の後）:")
        for line in plan(args.bucket, key):
            print(f"  {line}")
        return 0
    if make_client is None:
        from odyssey_fx.evaluation.adapters.s3_trial_ledger import s3_client

        client = s3_client(profile=args.profile)
    else:
        client = make_client(args.profile)
    report = check(client, args.bucket, key, cleanup=args.cleanup)
    text = json.dumps(report.payload(), ensure_ascii=False, indent=2)
    if args.report is not None:
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
