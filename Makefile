SHELL := /bin/bash

REPO_DIR := $(shell pwd)
SKILL_NAME := bilibili-digest
SKILL_SRC := $(REPO_DIR)/skills/$(SKILL_NAME)

CLAUDE_SKILL_DIR := $(HOME)/.claude/skills/$(SKILL_NAME)
AGENTS_SKILL_DIR := $(HOME)/.agents/skills/$(SKILL_NAME)

.PHONY: help install-skill uninstall-skill skill-status doctor

help:
	@echo "Targets:"
	@echo "  install-skill      Symlink skill into ~/.agents/skills + ~/.claude/skills"
	@echo "  uninstall-skill    Remove the symlinks"
	@echo "  skill-status       Show where the skill is currently installed"
	@echo "  doctor             Quick environment check"

install-skill:
	@mkdir -p "$(HOME)/.agents/skills" "$(HOME)/.claude/skills"
	@if [ -L "$(AGENTS_SKILL_DIR)" ] || [ -e "$(AGENTS_SKILL_DIR)" ]; then \
		echo "→ replacing $(AGENTS_SKILL_DIR)"; rm -rf "$(AGENTS_SKILL_DIR)"; \
	fi
	ln -s "$(SKILL_SRC)" "$(AGENTS_SKILL_DIR)"
	@if [ -L "$(CLAUDE_SKILL_DIR)" ] || [ -e "$(CLAUDE_SKILL_DIR)" ]; then \
		echo "→ replacing $(CLAUDE_SKILL_DIR)"; rm -rf "$(CLAUDE_SKILL_DIR)"; \
	fi
	ln -s "$(SKILL_SRC)" "$(CLAUDE_SKILL_DIR)"
	@echo "✓ installed:"
	@echo "  $(AGENTS_SKILL_DIR) -> $(SKILL_SRC)"
	@echo "  $(CLAUDE_SKILL_DIR) -> $(SKILL_SRC)"

uninstall-skill:
	rm -rf "$(AGENTS_SKILL_DIR)" "$(CLAUDE_SKILL_DIR)"
	@echo "✓ removed skill symlinks"

skill-status:
	@for d in "$(AGENTS_SKILL_DIR)" "$(CLAUDE_SKILL_DIR)"; do \
		if [ -L "$$d" ]; then \
			echo "✓ $$d -> $$(readlink $$d)"; \
		elif [ -e "$$d" ]; then \
			echo "? $$d  (exists but not a symlink)"; \
		else \
			echo "✗ $$d  (not installed)"; \
		fi; \
	done

doctor:
	@echo "── tooling ──"
	@command -v uv         >/dev/null && echo "✓ uv         $$(uv --version)" || echo "✗ uv missing"
	@command -v yt-dlp     >/dev/null && echo "✓ yt-dlp     $$(yt-dlp --version)" || echo "✗ yt-dlp missing"
	@test -x "$(REPO_DIR)/.venv/bin/notebooklm" && echo "✓ notebooklm (via uv)" || echo "✗ notebooklm — run: uv sync"
	@command -v openclaw   >/dev/null && echo "✓ openclaw   $$(openclaw --version 2>/dev/null || echo present)" || echo "✗ openclaw not found"
	@echo "── auth ──"
	@test -f "$(HOME)/.bili-digest/storage_state.json" && echo "✓ bili storage_state present" || echo "✗ bili storage_state missing — run: bili-digest auth login"
	@test -f "$(HOME)/.notebooklm/storage_state.json" && echo "✓ notebooklm storage_state present" || echo "✗ notebooklm storage_state missing — run: notebooklm login"
	@echo "── env ──"
	@grep -q "^IM_WEBHOOK_URL=" .env 2>/dev/null && echo "✓ IM_WEBHOOK_URL set in .env" || echo "✗ IM_WEBHOOK_URL not in .env"
