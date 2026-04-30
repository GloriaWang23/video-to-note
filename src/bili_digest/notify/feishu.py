"""飞书自定义机器人 webhook.

API: https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/bot-v2/use-custom-bots-in-a-group

We use the "interactive" message type with Markdown — the simplest path that still
renders nicely on mobile. For very long content (> ~30k chars) we split into a
header card + follow-up cards.
"""

from __future__ import annotations

import httpx

from . import NotifyError
from ._markdown import markdownify_for_feishu

CHUNK_SIZE = 20000  # safe under 飞书's 30KB-per-message limit, with headroom


class FeishuNotifier:
    def __init__(self, webhook_url: str, *, timeout: float = 15.0):
        self.webhook_url = webhook_url
        self.timeout = timeout

    def push(self, *, title: str, markdown: str) -> None:
        feishu_md = markdownify_for_feishu(markdown)
        chunks = self._chunk(feishu_md)
        for i, chunk in enumerate(chunks):
            chunk_title = title if len(chunks) == 1 else f"{title} ({i + 1}/{len(chunks)})"
            self._send_card(chunk_title, chunk)

    @staticmethod
    def _chunk(text: str) -> list[str]:
        if len(text) <= CHUNK_SIZE:
            return [text]
        # Prefer to split on blank lines to keep markdown intact.
        out: list[str] = []
        cur: list[str] = []
        cur_len = 0
        for para in text.split("\n\n"):
            block = para + "\n\n"
            if cur_len + len(block) > CHUNK_SIZE and cur:
                out.append("".join(cur).rstrip())
                cur = [block]
                cur_len = len(block)
            else:
                cur.append(block)
                cur_len += len(block)
        if cur:
            out.append("".join(cur).rstrip())
        return out

    def _send_card(self, title: str, markdown: str) -> None:
        payload = {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": "blue",
                },
                "elements": [
                    {"tag": "markdown", "content": markdown},
                ],
            },
        }
        try:
            r = httpx.post(self.webhook_url, json=payload, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise NotifyError(f"飞书 webhook 网络错误：{e!r}") from e

        if r.status_code != 200:
            raise NotifyError(f"飞书 webhook HTTP {r.status_code}: {r.text[:300]}")

        body = r.json()
        # 飞书成功响应：{"code":0,"msg":"success",...} 或 {"StatusCode":0,...}
        code = body.get("code", body.get("StatusCode"))
        if code not in (0, None):
            raise NotifyError(f"飞书 webhook 业务错误：{body}")
