"""BIS への 1 本の要求（D29 §6.3.4、仮置き 60・62）。
**このツールで外へ接続するのはこのモジュールだけ**。

- https だけ（ほかは送る前に拒む）。転送（リダイレクト）は追わずに失敗にする（転送先が
  https でない・別の場所である恐れがあるため。PR #248 の実装の仮置き）。
- 名乗り（User-Agent）はツールの名前だけで、個人の情報を含めない。
- 待ち時間の上限は設定の `bis.timeout_seconds`（60 秒以下）。自動の再試行はしない。
- 応答の中身はここでは解釈しない（2024-01-01 以後の行を捨てるのは `sources.split_bis`）。

テストはこのモジュールを使わず、`stages.fetch_bis` に偽物の `transport` を渡す（D29 仮置き 71）。
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from collections.abc import Mapping
from urllib.parse import urlsplit

from tools.ops.swap_discrepancy.sources import HttpResult

__all__ = ["USER_AGENT", "https_get"]

#: 名乗り（個人の情報を含めない。D29 仮置き 62）。
USER_AGENT = "odyssey-swap-discrepancy-tool/1"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """転送を追わない（3xx はそのまま HTTP の誤りとして返す）。"""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


def https_get(url: str, headers: Mapping[str, str], timeout: float) -> HttpResult:
    """`url` に GET を 1 回だけ送る。

    接続の失敗は `status=None` と失敗の種類で返す（例外にしない）。
    """
    if urlsplit(url).scheme != "https":
        raise ValueError(f"https 以外の URL は送らない: {url}")
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return HttpResult(status=int(response.status), body=response.read(), error=None)
    except urllib.error.HTTPError as exc:
        return HttpResult(status=int(exc.code), body=None, error="HTTP_ERROR")
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        # 応答の途中の切断（`IncompleteRead` など）も、本文を持たない失敗として返す
        return HttpResult(status=None, body=None, error=type(exc).__name__)
