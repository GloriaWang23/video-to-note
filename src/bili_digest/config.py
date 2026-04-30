"""Configuration loading: defaults + .env + ~/.bili-digest/config.toml.

Lookup priority (high → low):
1. CLI flag (handled per-command)
2. Environment variable (BILI_DIGEST_* or domain-specific like IM_WEBHOOK_URL)
3. Project ./bili_digest.toml
4. User ~/.bili-digest/config.toml
5. Built-in defaults below
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


HOME_DIR = Path.home() / ".bili-digest"
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_env_file(path: Path) -> None:
    """Minimal .env loader (no external deps). Skips lines starting with # or empty."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


# Auto-load project .env on import (idempotent).
_load_env_file(PROJECT_ROOT / ".env")


@dataclass
class RunConfig:
    window_hours: int = 24
    max_videos: int = 20
    # 默认 1h，因为白名单已经过滤了 UP 主，时长闸只是兜底防直播录像/超长教程。
    skip_duration_above: int = 3600
    skip_duration_below: int = 60
    # 成功生成 report.md 后清掉本地的字幕/音频/视频源文件（NotebookLM 已有副本，本地冗余）。
    # 失败时不清，方便排查。设为 false 可保留源文件（占盘大但便于校验 NLM 看到了什么）。
    cleanup_after_success: bool = True


@dataclass
class WhitelistConfig:
    """只处理这些 UP 主（uid）的视频。空时 `bili-digest run` 会拒绝处理并 IM 告警。"""

    up_uids: list[int] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return len(self.up_uids) == 0

    def contains(self, uid: int) -> bool:
        return uid in self.up_uids


@dataclass
class NotebookLMConfig:
    profile: str | None = None
    report_format: str = "briefing-doc"
    report_prompt: str = (
        "受众：技术读者；输出中文；段落式 + 关键要点 bullet；不超过 800 字。"
    )
    source_wait_timeout: int = 600
    artifact_wait_timeout: int = 900


@dataclass
class NotifyConfig:
    channel: str = "feishu"  # feishu | serverchan
    confirm_before_push: bool = False
    truncate_per_item: int = 600


@dataclass
class PathsConfig:
    storage_state: Path = field(default_factory=lambda: HOME_DIR / "storage_state.json")
    cookies_txt: Path = field(default_factory=lambda: HOME_DIR / "cookies.txt")
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")
    state_file: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "state.json")
    runs_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "runs")
    log_dir: Path = field(default_factory=lambda: HOME_DIR / "logs")


@dataclass
class Config:
    run: RunConfig = field(default_factory=RunConfig)
    whitelist: WhitelistConfig = field(default_factory=WhitelistConfig)
    notebooklm: NotebookLMConfig = field(default_factory=NotebookLMConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)

    # Secrets (env-only, never persisted to toml)
    @property
    def im_webhook_url(self) -> str | None:
        return os.environ.get("IM_WEBHOOK_URL")

    @property
    def serverchan_sendkey(self) -> str | None:
        return os.environ.get("SERVERCHAN_SENDKEY")


def _merge_toml(cfg: Config, data: dict[str, Any]) -> None:
    """Apply nested toml dict onto cfg in place. Unknown keys are silently ignored."""
    for section_name, target in [
        ("run", cfg.run),
        ("notebooklm", cfg.notebooklm),
        ("notify", cfg.notify),
        ("whitelist", cfg.whitelist),
    ]:
        section = data.get(section_name, {})
        for k, v in section.items():
            if hasattr(target, k):
                setattr(target, k, v)
    paths_section = data.get("paths", {})
    for k, v in paths_section.items():
        if hasattr(cfg.paths, k):
            setattr(cfg.paths, k, Path(v).expanduser())


def load_config() -> Config:
    cfg = Config()

    user_toml = HOME_DIR / "config.toml"
    project_toml = PROJECT_ROOT / "bili_digest.toml"
    for p in [user_toml, project_toml]:  # project overrides user
        if p.exists():
            _merge_toml(cfg, tomllib.loads(p.read_text()))

    # Ensure directories exist (cheap, idempotent).
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    cfg.paths.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.paths.runs_dir.mkdir(parents=True, exist_ok=True)
    cfg.paths.log_dir.mkdir(parents=True, exist_ok=True)

    return cfg


def edit_user_toml(mutate) -> Path:
    """Read ~/.bili-digest/config.toml, run `mutate(data)` (in-place), write back.

    Used by `whitelist add/remove`. Comments in the toml will be lost — this is
    acceptable for a config file managed by both humans and CLI commands.
    """
    import tomli_w

    path = HOME_DIR / "config.toml"
    if path.exists():
        data = tomllib.loads(path.read_text())
    else:
        data = {}
    mutate(data)
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data))
    return path
