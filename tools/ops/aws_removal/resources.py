"""消す資源の一覧（D71 §3.11.2 の写し）と、消さない物の見分け（同 §3.11.3）。

**一覧の正本は D71 §3.11.2**。ここの名前が正本と同じことは、テストが D71 の表を読んで確かめる。
名前は全部、完全一致で使う。名前の一部や前方一致で、消す物を選ばない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "DENY_LAUNCH",
    "INSIDE",
    "KINDS",
    "LEDGER_BUCKET",
    "LISTED",
    "MIGRATOR_USER",
    "PROBE",
    "PROBE_OPERATOR",
    "PROFILES",
    "PROJECT_TAG",
    "REGION",
    "RESEARCH_BUCKET",
    "RUNNER_USER",
    "S3_ENDPOINT",
    "STACK",
    "Found",
]

#: 型板の `Rules` の `TokyoOnly`（`tools/cloud/aws/odyssey_foundation.yaml`）。
REGION: Final = "ap-northeast-1"
#: `configs/runner/compute.yaml` の `research_bucket`。
RESEARCH_BUCKET: Final = "odyssey-research-bucket"
#: `configs/ledger/trial_ledger_store.yaml`（S3 を指していた時）と、D37 §5.4.5.1 の L2。
LEDGER_BUCKET: Final = "odyssey-ledger-bucket"
#: `tools/cloud/aws/README.md` の C の 11。
STACK: Final = "odyssey-foundation"
#: 同 B の 9。スタックの外で、人間が作った利用者。
RUNNER_USER: Final = "odyssey-runner"
#: 型板の `MigratorUser`。鍵だけは、人間がスタックの外で作る（同 G-2）。
MIGRATOR_USER: Final = "odyssey-migrator-user"
#: 型板の `DenyLaunchPolicy`。予算の動作が `RUNNER_USER` に付ける。
DENY_LAUNCH: Final = "odyssey-runner-deny-launch"
#: 計算機とディスクのタグ `Project` の値（型板の `RunnerPolicy`、README の E の 22）。
PROJECT_TAG: Final = "odyssey-compute"
#: 型板の `S3GatewayEndpoint`。名前が無いので、種類とサービスの名前で見る。
S3_ENDPOINT: Final = "S3GatewayEndpoint"
#: 今の Mac の `~/.aws/` から消すプロファイル（README の D・G-2。D71 §3.11.2 の (d)）。
PROFILES: Final = ("odyssey-runner", "odyssey-migrator", "odyssey-migrator-user")

#: 封印の取得用の物の名前に必ず入る文字列（`tools/survey/aws_mt5_probe/README.md`。消さない）。
PROBE: Final = "odyssey-mt5-probe"
#: 取得用の利用者（D12 付録 K-1 の 6）。見えれば、正しい口座を数えている。
PROBE_OPERATOR: Final = "odyssey-mt5-probe-operator"

#: 種類 → 人が読む名前。並びは、出力の並び。
KINDS: Final[dict[str, str]] = {
    "instance": "計算機（タグ Project の値で見る）",
    "volume": "計算機のディスク（タグ Project の値で見る）",
    "access-key": "鍵（利用者の名前で見る）",
    "bucket": "バケット（バケットの決まりも一緒に消える）",
    "stack": "スタック",
    "stack-resource": "スタックの中の物",
    "role": "ロール",
    "instance-profile": "インスタンスプロファイル",
    "policy": "管理ポリシー",
    "budget": "予算",
    "budget-action": "予算の動作（予算の名前で見る）",
    "security-group": "セキュリティグループ",
    "endpoint": "VPC エンドポイント（S3 のゲートウェイ型）",
    "launch-template": "計算機の起動の型板",
    "user": "利用者",
    "user-permission": "利用者に付いた権限",
}

#: 消す物の全部（D71 §3.11.2 の (a)〜(c)）。
LISTED: Final[dict[str, tuple[str, ...]]] = {
    "instance": (PROJECT_TAG,),
    "volume": (PROJECT_TAG,),
    "access-key": (RUNNER_USER, MIGRATOR_USER),
    "bucket": (RESEARCH_BUCKET, LEDGER_BUCKET),
    "stack": (STACK,),
    # 型板の `Resources` の 18 個。スタックを消すと全部が対象になるので、これ以外があれば止める。
    "stack-resource": (
        "ResearchBucket",
        "ResearchBucketPolicy",
        "LedgerBucket",
        "LedgerBucketPolicy",
        "ComputeRole",
        "ComputeInstanceProfile",
        "FinalReaderRole",
        "MigratorRole",
        "MigratorUser",
        "MigratorUserAssumeOnlyPolicy",
        "RunnerPolicy",
        "DenyLaunchPolicy",
        "BudgetActionRole",
        "MonthlyBudget",
        "MonthlyBudgetAction",
        "ComputeSecurityGroup",
        "S3GatewayEndpoint",
        "ComputeLaunchTemplate",
    ),
    "role": (
        "odyssey-compute-role",
        "odyssey-final-reader",
        "odyssey-migrator",
        "odyssey-budget-action-role",
    ),
    "instance-profile": ("odyssey-compute",),
    "policy": ("odyssey-migrator-user-assume-only", "odyssey-runner-policy", DENY_LAUNCH),
    "budget": ("odyssey-monthly",),
    "budget-action": ("odyssey-monthly",),
    "security-group": ("odyssey-compute",),
    "endpoint": (S3_ENDPOINT,),
    "launch-template": ("odyssey-compute",),
    "user": (RUNNER_USER, MIGRATOR_USER),
    "user-permission": (
        f"{RUNNER_USER}/odyssey-runner-policy",
        f"{RUNNER_USER}/{DENY_LAUNCH}",
        f"{MIGRATOR_USER}/odyssey-migrator-user-assume-only",
    ),
}

#: スタックか利用者と一緒に消える種類。一覧に無い物が中にあれば、人間が残すと決めても出さない。
INSIDE: Final = frozenset({"stack-resource", "user-permission"})


@dataclass(frozen=True, slots=True)
class Found:
    """数えた物 1 つ。`name` を一覧と比べ、`ident` を命令と画面に使う。"""

    kind: str
    name: str
    ident: str

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.ident}"

    @property
    def for_probe(self) -> bool:
        """封印の取得用の物か（消さない）。"""
        return PROBE in self.name or PROBE in self.ident

    @property
    def listed(self) -> bool:
        return not self.for_probe and self.name in LISTED[self.kind]

    @property
    def builtin(self) -> bool:
        """AWS が VPC ごとに必ず作り、消せない物。"""
        return self.kind == "security-group" and self.name == "default"
