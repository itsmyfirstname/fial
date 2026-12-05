#!/usr/bin/env bash
# Install or uninstall the Fial plugin/skill across coding agents:
#   agy, claude, copilot, pi, opencode
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SKILL_SRC="${REPO_DIR}/skills/fial"

AGENTS=()
SCOPE="user"
TARGET_DIR=""
MODE="symlink"
UNINSTALL=0
WITH_CLI=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: scripts/install.sh [OPTIONS]

Install or uninstall the Fial plugin/skill for coding agents.

Options:
  --agent <name>     Target agent: agy | claude | copilot | pi | opencode | all
                     (may be passed multiple times; defaults to 'all')
  --scope <scope>    Installation scope: user (default) | project
  --target <dir>     Project directory when --scope project (defaults to $PWD)
  --copy             Copy files instead of creating symlinks
  --with-cli         Also install `fial` & `fiald` onto PATH via `uv tool install --editable`
  --uninstall        Remove installed plugin/skill links or directories
  --dry-run          Print actions without modifying files
  -h, --help         Show this help message

Examples:
  ./scripts/install.sh --agent agy --agent claude
  ./scripts/install.sh --agent all --with-cli
  ./scripts/install.sh --agent copilot --scope project --target ~/projects/my-app
  ./scripts/install.sh --agent all --uninstall
EOF
}

run_cmd() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

dest_for_agent() {
  local agent="$1"
  if [[ "$SCOPE" == "user" ]]; then
    case "$agent" in
      agy)      echo "${HOME}/.gemini/config/plugins/fial" ;;
      claude)   echo "${HOME}/.claude/skills/fial" ;;
      copilot)  echo "${HOME}/.copilot/skills/fial" ;;
      pi)       echo "${HOME}/.pi/agent/skills/fial" ;;
      opencode) echo "${HOME}/.config/opencode/skills/fial" ;;
      *)        echo "Unknown agent: $agent" >&2; exit 2 ;;
    esac
  else
    case "$agent" in
      agy)      echo "${TARGET_DIR}/.agents/plugins/fial" ;;
      claude)   echo "${TARGET_DIR}/.claude/skills/fial" ;;
      copilot)  echo "${TARGET_DIR}/.github/skills/fial" ;;
      pi)       echo "${TARGET_DIR}/.pi/skills/fial" ;;
      opencode) echo "${TARGET_DIR}/.opencode/skills/fial" ;;
      *)        echo "Unknown agent: $agent" >&2; exit 2 ;;
    esac
  fi
}

install_one() {
  local agent="$1"
  local dest
  dest="$(dest_for_agent "$agent")"
  local parent
  parent="$(dirname "$dest")"

  if [[ "$UNINSTALL" -eq 1 ]]; then
    if [[ -L "$dest" || -e "$dest" ]]; then
      echo "Removing ${agent} (${SCOPE}): ${dest}"
      run_cmd rm -rf "$dest"
    else
      echo "Already absent for ${agent} (${SCOPE}): ${dest}"
    fi
    return
  fi

  if [[ -L "$parent" && ! -d "$parent" ]]; then
    echo "Warning: skipping ${agent} (${SCOPE}): ${parent} is a broken symlink -> $(readlink "$parent")" >&2
    return
  fi

  if [[ ! -d "$parent" ]]; then
    run_cmd mkdir -p "$parent"
  fi
  if [[ -L "$dest" || -e "$dest" ]]; then
    run_cmd rm -rf "$dest"
  fi

  if [[ "$agent" == "agy" ]]; then
    if [[ "$MODE" == "symlink" ]]; then
      echo "Linking AGY plugin (${SCOPE}): ${dest} -> ${REPO_DIR}"
      run_cmd ln -s "$REPO_DIR" "$dest"
    else
      echo "Copying AGY plugin (${SCOPE}): ${dest}"
      run_cmd mkdir -p "$dest"
      run_cmd cp "${REPO_DIR}/plugin.json" "${dest}/plugin.json"
      run_cmd cp -R "${REPO_DIR}/rules" "${dest}/rules"
      run_cmd cp -R "${REPO_DIR}/skills" "${dest}/skills"
    fi
  else
    if [[ "$MODE" == "symlink" ]]; then
      echo "Linking ${agent} skill (${SCOPE}): ${dest} -> ${SKILL_SRC}"
      run_cmd ln -s "$SKILL_SRC" "$dest"
    else
      echo "Copying ${agent} skill (${SCOPE}): ${dest}"
      run_cmd cp -R "$SKILL_SRC" "$dest"
    fi
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --agent)
      [[ $# -ge 2 ]] || { echo "Missing value for --agent" >&2; exit 2; }
      AGENTS+=("$2")
      shift 2
      ;;
    --scope)
      [[ $# -ge 2 ]] || { echo "Missing value for --scope" >&2; exit 2; }
      SCOPE="$2"
      shift 2
      ;;
    --target)
      [[ $# -ge 2 ]] || { echo "Missing value for --target" >&2; exit 2; }
      TARGET_DIR="$2"
      shift 2
      ;;
    --copy)
      MODE="copy"
      shift
      ;;
    --with-cli)
      WITH_CLI=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$SCOPE" != "user" && "$SCOPE" != "project" ]]; then
  echo "Invalid --scope: ${SCOPE} (expected 'user' or 'project')" >&2
  exit 2
fi

if [[ "$SCOPE" == "project" ]]; then
  TARGET_DIR="${TARGET_DIR:-$PWD}"
fi

if [[ ${#AGENTS[@]} -eq 0 ]]; then
  AGENTS=(all)
fi

EXPANDED=()
for a in "${AGENTS[@]}"; do
  if [[ "$a" == "all" ]]; then
    EXPANDED+=(agy claude copilot pi opencode)
  else
    EXPANDED+=("$a")
  fi
done

for agent in "${EXPANDED[@]}"; do
  install_one "$agent"
done

if [[ "$WITH_CLI" -eq 1 ]]; then
  if ! command -v uv >/dev/null 2>&1; then
    echo "Error: 'uv' is required for --with-cli. Install from https://docs.astral.sh/uv/" >&2
    exit 1
  fi
  if [[ "$UNINSTALL" -eq 1 ]]; then
    echo "Uninstalling fial CLI tool via uv..."
    run_cmd uv tool uninstall fial
  else
    echo "Installing fial & fiald CLI tools via uv from ${REPO_DIR}..."
    run_cmd uv tool install --editable "$REPO_DIR"
  fi
fi

echo "Done."
