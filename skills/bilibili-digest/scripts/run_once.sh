#!/usr/bin/env bash
# bili-digest one-shot runner — invoked by cron / launchd / OpenClaw.
#
# Behaviour:
#   - Locks via flock so overlapping runs are skipped (returns immediately).
#   - Logs everything to ~/.bili-digest/logs/<date>.log
#   - Always exits 0 from this wrapper (so cron doesn't spam mail); the underlying
#     bili-digest exit code is in the log.

set -uo pipefail

REPO_DIR="${BILI_DIGEST_REPO:-$HOME/Documents/workspace/video-to-note}"
LOG_DIR="$HOME/.bili-digest/logs"
LOCK_FILE="/tmp/bili-digest.lock"

mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/$(date +%F).log"

{
  echo "════════════════════════════════════════"
  echo "bili-digest run @ $(date -Iseconds)"
  echo "════════════════════════════════════════"

  cd "$REPO_DIR" || { echo "REPO_DIR not found: $REPO_DIR"; exit 1; }

  # flock -n: non-blocking; if another run is in progress, skip.
  flock -n "$LOCK_FILE" -c "uv run bili-digest run --window 7d --max 20 --no-confirm"
  rc=$?

  echo "── exit $rc @ $(date -Iseconds) ──"
} >> "$LOG_FILE" 2>&1

# Don't fail cron — log file has the truth.
exit 0
