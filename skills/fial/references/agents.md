# Installing the Fial Plugin Across Coding Agents

Use `./scripts/install.sh` to install the Fial plugin/skill cleanly into any supported agent, or follow the manual paths below.

## Automated Installer

```bash
# Install for one agent (user scope by default)
./scripts/install.sh --agent agy
./scripts/install.sh --agent claude
./scripts/install.sh --agent copilot
./scripts/install.sh --agent pi
./scripts/install.sh --agent opencode

# Install for all five agents at once
./scripts/install.sh --agent all

# Project-scoped install into a specific repo
./scripts/install.sh --agent claude --scope project --target /path/to/repo

# Preview without changing files, or uninstall
./scripts/install.sh --agent all --dry-run
./scripts/install.sh --agent all --uninstall
```

Add `--copy` to copy files instead of symlinking, and `--with-cli` to also install `fial` and `fiald` via `uv tool install --editable .`.

## Agent-Specific Locations & Native Commands

### 1. AGY (Antigravity)
- **Plugin manifest:** `plugin.json` (plus `rules/AGENTS.md` and `skills/fial/SKILL.md`).
- **User path:** `~/.gemini/config/plugins/fial`
- **Project path:** `<repo>/.agents/plugins/fial`
- **Native CLI:**
  ```bash
  agy plugin install /path/to/fial
  ```

### 2. Claude Code
- **Plugin install (preferred):** in a Claude Code session, run `/plugin marketplace add itsmyfirstname/fial`, then `/plugin install fial@fial` (CLI: `claude plugin marketplace add itsmyfirstname/fial && claude plugin install fial@fial`). Manifests: `.claude-plugin/marketplace.json` and `.claude-plugin/plugin.json`.
- **Skill-only install:** `./scripts/install.sh --agent claude` links the skill instead. Use one or the other: with both, Claude Code loads the skill twice. To switch to the plugin, first run `./scripts/install.sh --agent claude --uninstall`.
- **User skill path:** `~/.claude/skills/fial`
- **Project skill path:** `<repo>/.claude/skills/fial`

### 3. GitHub Copilot
- **Skill layout:** `skills/fial/SKILL.md`
- **User skill path:** `~/.copilot/skills/fial`
- **Project skill path:** `<repo>/.github/skills/fial`

### 4. Pi Dev (`pi`)
- **Skill layout:** `skills/fial/SKILL.md`
- **User skill path:** `~/.pi/agent/skills/fial`
- **Project skill path:** `<repo>/.pi/skills/fial`

### 5. OpenCode
- **Skill layout:** `skills/fial/SKILL.md`
- **User skill path:** `~/.config/opencode/skills/fial`
- **Project skill path:** `<repo>/.opencode/skills/fial`
- *(OpenCode also discovers project skills placed in `<repo>/.agents/skills/fial`.)*
