"""WhitelistConfig and edit_user_toml — pure logic, no network."""

from __future__ import annotations

import tomllib
from pathlib import Path

from bili_digest.config import WhitelistConfig


def test_whitelist_empty_default() -> None:
    w = WhitelistConfig()
    assert w.is_empty
    assert w.contains(123) is False


def test_whitelist_contains() -> None:
    w = WhitelistConfig(up_uids=[1, 2, 3])
    assert not w.is_empty
    assert w.contains(2)
    assert not w.contains(4)


def test_edit_user_toml_creates_file_when_missing(tmp_path: Path, monkeypatch) -> None:
    """edit_user_toml is keyed off HOME_DIR; we redirect to tmp_path."""
    from bili_digest import config as cfg_module

    monkeypatch.setattr(cfg_module, "HOME_DIR", tmp_path)
    target = tmp_path / "config.toml"
    assert not target.exists()

    def add_uid(data: dict) -> None:
        wl = data.setdefault("whitelist", {})
        wl.setdefault("up_uids", []).append(28321599)

    cfg_module.edit_user_toml(add_uid)

    assert target.exists()
    parsed = tomllib.loads(target.read_text())
    assert parsed["whitelist"]["up_uids"] == [28321599]


def test_edit_user_toml_preserves_other_sections(tmp_path: Path, monkeypatch) -> None:
    from bili_digest import config as cfg_module

    monkeypatch.setattr(cfg_module, "HOME_DIR", tmp_path)
    target = tmp_path / "config.toml"
    target.write_text(
        '[notify]\nchannel = "feishu_app"\n\n'
        "[whitelist]\nup_uids = [100]\n"
    )

    def append_uid(data: dict) -> None:
        data["whitelist"]["up_uids"].append(200)

    cfg_module.edit_user_toml(append_uid)

    parsed = tomllib.loads(target.read_text())
    assert parsed["notify"]["channel"] == "feishu_app"
    assert parsed["whitelist"]["up_uids"] == [100, 200]


def test_edit_user_toml_idempotent_remove(tmp_path: Path, monkeypatch) -> None:
    from bili_digest import config as cfg_module

    monkeypatch.setattr(cfg_module, "HOME_DIR", tmp_path)
    target = tmp_path / "config.toml"
    target.write_text("[whitelist]\nup_uids = [100, 200, 300]\n")

    def remove_uid(data: dict) -> None:
        wl = data.get("whitelist", {})
        ids = wl.get("up_uids", [])
        if 200 in ids:
            ids.remove(200)

    cfg_module.edit_user_toml(remove_uid)
    parsed = tomllib.loads(target.read_text())
    assert parsed["whitelist"]["up_uids"] == [100, 300]


def test_load_config_picks_up_whitelist(tmp_path: Path, monkeypatch) -> None:
    """End-to-end: write toml, load_config sees the whitelist."""
    from bili_digest import config as cfg_module

    # Redirect both HOME_DIR (where load_config looks) and project_toml lookup.
    monkeypatch.setattr(cfg_module, "HOME_DIR", tmp_path)
    monkeypatch.setattr(cfg_module, "PROJECT_ROOT", tmp_path / "project_root")
    (tmp_path / "config.toml").write_text(
        "[whitelist]\nup_uids = [42, 1337]\n"
    )

    cfg = cfg_module.load_config()
    assert cfg.whitelist.up_uids == [42, 1337]
    assert cfg.whitelist.contains(42)
    assert not cfg.whitelist.contains(99)
