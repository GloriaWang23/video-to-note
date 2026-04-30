"""Server酱 Turbo: https://sct.ftqq.com

Single-channel fallback for personal WeChat. Has a 32KB message limit and
modest rate limits, so used as fallback only.
"""

from __future__ import annotations

import httpx

from . import NotifyError

ENDPOINT_TPL = "https://sctapi.ftqq.com/{sendkey}.send"
MAX_DESP = 32 * 1024


class ServerChanNotifier:
    def __init__(self, sendkey: str, *, timeout: float = 15.0):
        self.sendkey = sendkey
        self.timeout = timeout

    def push(self, *, title: str, markdown: str) -> None:
        desp = markdown if len(markdown) <= MAX_DESP else markdown[:MAX_DESP]
        try:
            r = httpx.post(
                ENDPOINT_TPL.format(sendkey=self.sendkey),
                data={"title": title[:32], "desp": desp},
                timeout=self.timeout,
            )
        except httpx.HTTPError as e:
            raise NotifyError(f"Server酱网络错误：{e!r}") from e

        if r.status_code != 200:
            raise NotifyError(f"Server酱 HTTP {r.status_code}: {r.text[:300]}")

        body = r.json()
        if body.get("code") != 0:
            raise NotifyError(f"Server酱业务错误：{body}")
