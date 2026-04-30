"""IM notification dispatch.

Channel selected by config.notify.channel. Each channel implements push() with the
same signature so the caller is channel-agnostic.

Channels:
  - feishu          飞书自定义机器人 webhook (one-way, group-scoped, no auth)
  - feishu_app      飞书自定义应用 (App ID/Secret, can target any chat/user)
  - serverchan      Server酱 Turbo (个人微信)
"""

from __future__ import annotations

import os
from typing import Protocol

from ..config import Config


class Notifier(Protocol):
    def push(self, *, title: str, markdown: str) -> None: ...


class NotifyError(RuntimeError):
    pass


def get_notifier(cfg: Config) -> Notifier:
    """Build a notifier based on cfg.notify.channel."""
    channel = cfg.notify.channel
    if channel == "feishu":
        from .feishu import FeishuNotifier

        if not cfg.im_webhook_url:
            raise NotifyError(
                "IM_WEBHOOK_URL 未设置（在 .env 里填飞书自定义机器人的 webhook）。"
            )
        return FeishuNotifier(webhook_url=cfg.im_webhook_url)

    if channel == "feishu_app":
        from .feishu_app import FeishuAppNotifier

        app_id = os.environ.get("FEISHU_APP_ID")
        app_secret = os.environ.get("FEISHU_APP_SECRET")
        receive_id = os.environ.get("FEISHU_RECEIVE_ID")
        receive_id_type = os.environ.get("FEISHU_RECEIVE_ID_TYPE", "chat_id")
        missing = [
            k
            for k, v in [
                ("FEISHU_APP_ID", app_id),
                ("FEISHU_APP_SECRET", app_secret),
                ("FEISHU_RECEIVE_ID", receive_id),
            ]
            if not v
        ]
        if missing:
            raise NotifyError(f"飞书自定义应用变量缺失：{', '.join(missing)}（在 .env 里设置）")
        return FeishuAppNotifier(
            app_id=app_id,
            app_secret=app_secret,
            receive_id=receive_id,
            receive_id_type=receive_id_type,  # type: ignore[arg-type]
        )

    if channel == "serverchan":
        from .serverchan import ServerChanNotifier

        if not cfg.serverchan_sendkey:
            raise NotifyError("SERVERCHAN_SENDKEY 未设置。")
        return ServerChanNotifier(sendkey=cfg.serverchan_sendkey)

    raise NotifyError(f"未知 IM 渠道：{channel}")
