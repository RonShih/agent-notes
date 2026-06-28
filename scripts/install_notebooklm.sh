#!/usr/bin/env bash
# Install the notebooklm-skill into this project's .claude/skills/ and log in once.
# Idempotent: re-running just refreshes the clone.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENDOR="$ROOT/.vendor/notebooklm-skill"
SKILL_DIR="$ROOT/.claude/skills/notebooklm"

mkdir -p "$ROOT/.vendor"
if [ -d "$VENDOR/.git" ]; then
  echo "==> updating existing clone"
  git -C "$VENDOR" pull --ff-only
else
  echo "==> cloning claude-world/notebooklm-skill"
  git clone https://github.com/claude-world/notebooklm-skill "$VENDOR"
fi

# Prefer the repo's own installer (sets up the symlink + python deps); fall back to symlink.
if [ -x "$VENDOR/install.sh" ]; then
  echo "==> running repo install.sh"
  ( cd "$VENDOR" && ./install.sh ) || true
fi
if [ ! -e "$SKILL_DIR" ]; then
  echo "==> symlinking skill into .claude/skills/notebooklm"
  mkdir -p "$ROOT/.claude/skills"
  ln -s "$VENDOR" "$SKILL_DIR"
fi

# Install the python client into THIS project's venv so the skill's scripts run here.
if [ -f "$VENDOR/requirements.txt" ]; then
  echo "==> installing notebooklm python deps into .venv"
  "$ROOT/.venv/bin/python" -m pip install -r "$VENDOR/requirements.txt"
fi
"$ROOT/.venv/bin/python" -m pip install playwright >/dev/null 2>&1 || true
"$ROOT/.venv/bin/python" -m playwright install chromium || true

cat <<'EOF'

==> NEXT (one-time, interactive): log into Google for NotebookLM
    .venv/bin/python -m notebooklm login
    # opens a browser; session is saved to ~/.notebooklm/storage_state.json (lasts weeks)

Verify the skill is visible to Claude:
    ls -l .claude/skills/notebooklm
EOF
