"""Bilibili API access via Playwright APIRequestContext.

The context carries cookies + real Chromium UA, which sidesteps most anti-bot.
APIs we use:
  - GET /x/web-interface/view?bvid=...           (single-video, no wbi)
  - GET /x/polymer/web-dynamic/v1/feed/all       (followed-UPs feed, no wbi)

`find` (UP search + space video list, requires wbi) is Phase 3.
"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator

from playwright.async_api import BrowserContext, async_playwright

from .auth import HOME_URL, REAL_CHROME_UA


VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
DYNAMIC_FEED_URL = "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/all"
DYNAMIC_REFERER = "https://t.bilibili.com/"

BVID_RE = re.compile(r"(BV[a-zA-Z0-9]{10})")
AVID_RE = re.compile(r"av(\d+)", re.IGNORECASE)


class BilibiliError(RuntimeError):
    pass


@dataclass
class BiliVideo:
    bvid: str
    aid: int
    title: str
    up_name: str
    up_uid: int
    pub_ts: int
    duration: int  # seconds
    cover: str
    desc: str
    web_url: str
    is_charge_only: bool = False

    @property
    def short_title(self) -> str:
        t = self.title.strip()
        return (t[:30] + "…") if len(t) > 30 else t


def parse_video_id(s: str) -> tuple[str | None, int | None]:
    """Extract (bvid, aid) from a URL or bare id. At least one of the two will be set.

    Accepts:
      - https://www.bilibili.com/video/BVxxx[/?...]
      - https://m.bilibili.com/video/BVxxx
      - https://b23.tv/abcdef       (short link — caller should resolve via HTTP redirect first)
      - BVxxx
      - av12345 / AV12345
    Returns (bvid, aid). Either may be None; caller decides which to use.
    """
    s = s.strip()
    bvid = None
    aid = None

    m = BVID_RE.search(s)
    if m:
        bvid = m.group(1)
    m = AVID_RE.search(s)
    if m:
        aid = int(m.group(1))

    return bvid, aid


async def resolve_short_link(ctx: BrowserContext, url: str) -> str:
    """Follow b23.tv redirect to get the final www.bilibili.com URL."""
    resp = await ctx.request.get(url, max_redirects=5)
    return resp.url


@asynccontextmanager
async def bilibili_context(
    storage_state_path: Path,
    *,
    headless: bool = True,
) -> AsyncIterator["BilibiliClient"]:
    """Yield a BilibiliClient backed by a Playwright BrowserContext.

    storage_state_path must exist (run `bili-digest auth login` first).
    """
    if not storage_state_path.exists():
        raise BilibiliError(
            f"storage_state not found at {storage_state_path}. "
            "Run `bili-digest auth login` first."
        )

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        try:
            ctx = await browser.new_context(
                storage_state=str(storage_state_path),
                user_agent=REAL_CHROME_UA,
            )
            yield BilibiliClient(ctx)
            # Persist refreshed cookies back to storage_state on clean exit.
            await ctx.storage_state(path=str(storage_state_path))
        finally:
            await browser.close()


class BilibiliClient:
    """Thin wrapper that holds a Playwright BrowserContext.

    Don't instantiate directly — use `async with bilibili_context(...)`.
    """

    def __init__(self, ctx: BrowserContext):
        self._ctx = ctx

    async def by_url(self, url: str) -> BiliVideo:
        # Resolve b23.tv first so we can extract bvid from the canonical URL.
        if "b23.tv" in url:
            url = await resolve_short_link(self._ctx, url)

        bvid, aid = parse_video_id(url)
        if bvid:
            return await self.by_bvid(bvid)
        if aid:
            return await self._by_aid(aid)
        raise BilibiliError(f"无法从 URL 解析出 bvid 或 aid：{url}")

    async def by_bvid(self, bvid: str) -> BiliVideo:
        return await self._fetch_view(params={"bvid": bvid})

    async def _by_aid(self, aid: int) -> BiliVideo:
        return await self._fetch_view(params={"aid": str(aid)})

    async def _fetch_view(self, params: dict[str, str]) -> BiliVideo:
        resp = await self._ctx.request.get(
            VIEW_URL,
            params=params,
            headers={"Referer": HOME_URL, "Origin": HOME_URL.rstrip("/")},
        )
        if resp.status != 200:
            raise BilibiliError(f"view api http {resp.status}")

        body = await resp.json()
        if body.get("code") != 0:
            raise BilibiliError(
                f"view api code={body.get('code')} message={body.get('message')}"
            )

        d = body["data"]
        owner = d.get("owner") or {}
        rights = d.get("rights") or {}

        return BiliVideo(
            bvid=d["bvid"],
            aid=d["aid"],
            title=d["title"],
            up_name=owner.get("name", ""),
            up_uid=owner.get("mid", 0),
            pub_ts=d.get("pubdate", 0),
            duration=d.get("duration", 0),
            cover=d.get("pic", ""),
            desc=d.get("desc", ""),
            web_url=f"https://www.bilibili.com/video/{d['bvid']}",
            is_charge_only=bool(rights.get("pay") or rights.get("ugc_pay")),
        )

    # ─── dynamic feed (followed UPs) ──────────────────────────────────────

    async def fetch_followed_videos(
        self,
        *,
        window_seconds: int = 86400,
        max_videos: int = 100,
        page_sleep: float = 1.0,
    ) -> list[BiliVideo]:
        """Page through the followed-UPs dynamic feed and return UGC videos within window.

        Stops when:
          - oldest item on the page is outside the window (pub_ts < cutoff_ts), or
          - has_more is false, or
          - we've collected `max_videos` videos.

        Filters to type=DYNAMIC_TYPE_AV only (skips PGC/live/forwards).
        """
        cutoff_ts = int(time.time()) - window_seconds
        results: list[BiliVideo] = []
        offset: str | None = None
        page = 1
        seen: set[str] = set()

        while len(results) < max_videos:
            params: dict[str, str] = {"type": "video", "page": str(page)}
            if offset:
                params["offset"] = offset

            resp = await self._ctx.request.get(
                DYNAMIC_FEED_URL,
                params=params,
                headers={"Referer": DYNAMIC_REFERER, "Origin": "https://t.bilibili.com"},
            )
            if resp.status != 200:
                raise BilibiliError(f"dynamic feed http {resp.status}")

            body = await resp.json()
            if body.get("code") != 0:
                raise BilibiliError(
                    f"dynamic feed code={body.get('code')} message={body.get('message')}"
                )

            data = body.get("data") or {}
            items = data.get("items") or []
            if not items:
                break

            page_oldest_ts = None
            for it in items:
                v = _parse_dynamic_item(it)
                if v is None:
                    continue
                page_oldest_ts = (
                    v.pub_ts if page_oldest_ts is None else min(page_oldest_ts, v.pub_ts)
                )
                if v.pub_ts < cutoff_ts:
                    continue
                if v.bvid in seen:
                    continue
                seen.add(v.bvid)
                results.append(v)
                if len(results) >= max_videos:
                    break

            has_more = data.get("has_more", False)
            offset = data.get("offset") or None
            if not has_more or not offset:
                break
            if page_oldest_ts is not None and page_oldest_ts < cutoff_ts:
                # Whole page was older than window — no point paging further.
                break

            page += 1
            await asyncio.sleep(page_sleep)

        return results


def _parse_dynamic_item(item: dict) -> BiliVideo | None:
    """Extract a UGC video from a dynamic feed item; return None if not applicable.

    The dynamic feed wraps videos as type=DYNAMIC_TYPE_AV with a `modules` payload.
    Skips charge-only items.
    """
    if item.get("type") != "DYNAMIC_TYPE_AV":
        return None

    modules = item.get("modules") or {}
    author_mod = modules.get("module_author") or {}
    dyn_mod = modules.get("module_dynamic") or {}
    major = dyn_mod.get("major") or {}
    archive = major.get("archive") or {}

    if not archive:
        return None

    # Charge-only or paywalled videos: archive.badge.text often contains "充电专享" / "付费"
    badge = (archive.get("badge") or {}).get("text") or ""
    is_charge = "充电" in badge or "付费" in badge

    bvid = archive.get("bvid") or ""
    aid = int(archive.get("aid") or 0)
    if not bvid:
        return None

    duration_str = archive.get("duration_text") or ""  # e.g. "12:34" or "1:02:33"
    duration = _parse_duration(duration_str)

    return BiliVideo(
        bvid=bvid,
        aid=aid,
        title=archive.get("title") or "",
        up_name=author_mod.get("name") or "",
        up_uid=int(author_mod.get("mid") or 0),
        pub_ts=int(author_mod.get("pub_ts") or 0),
        duration=duration,
        cover=archive.get("cover") or "",
        desc=archive.get("desc") or "",
        web_url=f"https://www.bilibili.com/video/{bvid}",
        is_charge_only=is_charge,
    )


def _parse_duration(s: str) -> int:
    """'1:02:33' / '12:34' / '34' → seconds. Returns 0 on parse failure (we'll
    re-fetch via view api when actually processing — feed duration is informational)."""
    if not s:
        return 0
    parts = s.strip().split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 1:
        return nums[0]
    return 0
