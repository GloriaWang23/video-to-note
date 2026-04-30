"""Bilibili authentication via Playwright storage_state.

Login: open Chromium, user scans QR with mobile B站 app, save storage_state.
Check: reload storage_state, hit /x/web-interface/nav, parse isLogin.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import async_playwright


REAL_CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

LOGIN_URL = "https://passport.bilibili.com/login"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
HOME_URL = "https://www.bilibili.com/"

LOGIN_POLL_INTERVAL = 1.5
LOGIN_TIMEOUT_SECONDS = 300  # 5 minutes for the user to scan


@dataclass
class AuthStatus:
    is_login: bool
    uname: str | None = None
    mid: int | None = None
    error: str | None = None


def _has_login_cookie(cookies: list[dict]) -> bool:
    """B 站登录后会种 DedeUserID（数字 uid）。空字符串/0 不算登录。"""
    for c in cookies:
        if c.get("name") == "DedeUserID":
            v = (c.get("value") or "").strip()
            return bool(v) and v != "0"
    return False


async def login(storage_state_path: Path) -> AuthStatus:
    """Open browser, wait for QR scan, persist storage_state on success.

    Returns AuthStatus(is_login=True) on success; raises on timeout.
    """
    storage_state_path.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        try:
            ctx = await browser.new_context(user_agent=REAL_CHROME_UA)
            page = await ctx.new_page()
            await page.goto(LOGIN_URL, wait_until="domcontentloaded")

            print("→ 请在打开的浏览器里用 B 站 App 扫码登录…（5 分钟内）")

            elapsed = 0.0
            while elapsed < LOGIN_TIMEOUT_SECONDS:
                cookies = await ctx.cookies()
                if _has_login_cookie(cookies):
                    break
                await asyncio.sleep(LOGIN_POLL_INTERVAL)
                elapsed += LOGIN_POLL_INTERVAL
            else:
                raise TimeoutError("登录超时（5 分钟未检测到 DedeUserID cookie）。")

            # Cookie present — verify by hitting nav API in the same context.
            status = await _probe_nav(ctx)
            if not status.is_login:
                raise RuntimeError(
                    f"扫码后调 nav 接口仍显示未登录，可能 cookie 异常。错误：{status.error}"
                )

            await ctx.storage_state(path=str(storage_state_path))
            print(f"✓ 已保存登录态到 {storage_state_path}")
            print(f"✓ 当前账号：{status.uname} (uid={status.mid})")
            return status
        finally:
            await browser.close()


async def check(storage_state_path: Path) -> AuthStatus:
    """Headless probe; returns AuthStatus.is_login=False (not raise) if expired."""
    if not storage_state_path.exists():
        return AuthStatus(is_login=False, error=f"storage_state not found: {storage_state_path}")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            ctx = await browser.new_context(
                storage_state=str(storage_state_path),
                user_agent=REAL_CHROME_UA,
            )
            return await _probe_nav(ctx)
        finally:
            await browser.close()


async def _probe_nav(ctx) -> AuthStatus:
    """Hit /x/web-interface/nav via the context's request fixture (uses cookies/UA)."""
    try:
        resp = await ctx.request.get(
            NAV_URL,
            headers={"Referer": HOME_URL, "Origin": HOME_URL.rstrip("/")},
        )
    except Exception as e:  # noqa: BLE001 — surface any network error to caller
        return AuthStatus(is_login=False, error=f"network: {e!r}")

    if resp.status != 200:
        return AuthStatus(is_login=False, error=f"nav http {resp.status}")

    try:
        body = await resp.json()
    except json.JSONDecodeError as e:
        return AuthStatus(is_login=False, error=f"nav json decode: {e}")

    code = body.get("code")
    data = body.get("data") or {}
    if code != 0 or not data.get("isLogin"):
        return AuthStatus(
            is_login=False,
            error=f"code={code} message={body.get('message')}",
        )

    return AuthStatus(
        is_login=True,
        uname=data.get("uname"),
        mid=data.get("mid"),
    )
