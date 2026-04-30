"""Feishu custom-app push (App ID/Secret + tenant_access_token + /im/v1/messages).

Compared to `feishu.py` (custom-bot webhook), this can send to any chat/user the
app has access to — but needs:
  - App created on open.feishu.cn (App ID + Secret)
  - Scope: `im:message` and/or `im:message:send_as_bot`
  - The app added to the target chat (for chat_id) OR the user has authorized the
    app (for user_id / open_id / email)

Token cached in-process (2h TTL).
"""

from __future__ import annotations

import json
import time
from typing import Literal

import httpx

from . import NotifyError
from ._markdown import markdownify_for_feishu

TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
MSG_URL = "https://open.feishu.cn/open-apis/im/v1/messages"

CHUNK_SIZE = 20000  # safe under Feishu's 30KB-per-message limit, with headroom

ReceiveIdType = Literal["chat_id", "user_id", "open_id", "email"]


class FeishuAppNotifier:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        receive_id: str,
        receive_id_type: ReceiveIdType = "chat_id",
        timeout: float = 15.0,
    ):
        self.app_id = app_id
        self.app_secret = app_secret
        self.receive_id = receive_id
        self.receive_id_type = receive_id_type
        self.timeout = timeout
        self._token: str | None = None
        self._token_expires_at: float = 0.0

    def push(self, *, title: str, markdown: str) -> None:
        feishu_md = markdownify_for_feishu(markdown)
        chunks = _chunk(feishu_md)
        for i, chunk in enumerate(chunks):
            t = title if len(chunks) == 1 else f"{title} ({i + 1}/{len(chunks)})"
            self._send_card(t, chunk)

    # ─── primitives ───────────────────────────────────────────────────────

    def _get_token(self) -> str:
        now = time.time()
        if self._token and now < self._token_expires_at - 60:
            return self._token
        try:
            r = httpx.post(
                TOKEN_URL,
                json={"app_id": self.app_id, "app_secret": self.app_secret},
                timeout=self.timeout,
            )
        except httpx.HTTPError as e:
            raise NotifyError(f"飞书 token 网络错误：{e!r}") from e
        if r.status_code != 200:
            raise NotifyError(f"飞书 token HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        if body.get("code") != 0:
            raise NotifyError(f"飞书 token 业务错误：{body}")
        self._token = body["tenant_access_token"]
        self._token_expires_at = now + int(body.get("expire", 7200))
        return self._token

    def _send_card(self, title: str, markdown: str) -> None:
        token = self._get_token()
        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "blue",
            },
            "elements": [
                {"tag": "markdown", "content": markdown},
            ],
        }
        payload = {
            "receive_id": self.receive_id,
            "msg_type": "interactive",
            # Feishu requires the card to be a JSON-serialized string, not a nested object.
            "content": json.dumps(card, ensure_ascii=False),
        }
        try:
            r = httpx.post(
                MSG_URL,
                params={"receive_id_type": self.receive_id_type},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                json=payload,
                timeout=self.timeout,
            )
        except httpx.HTTPError as e:
            raise NotifyError(f"飞书发消息网络错误：{e!r}") from e
        if r.status_code != 200:
            raise NotifyError(f"飞书发消息 HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        if body.get("code") != 0:
            # Common errors:
            #   230002 — App not added to chat (need to add bot to that chat)
            #   99991663 — App lacks im:message scope
            raise NotifyError(f"飞书发消息业务错误：{body}")


def _chunk(text: str) -> list[str]:
    """Same chunking as feishu.py — split on blank lines, stay under CHUNK_SIZE."""
    if len(text) <= CHUNK_SIZE:
        return [text]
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
