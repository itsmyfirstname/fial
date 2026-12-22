# Fial: contributor guide for agents

`rules/AGENTS.md` is plugin content shipped to Fial users. This file covers working on the Fial repo itself.

## Worktrees

Every change lives in its own git worktree on its own branch, created from `origin/main`. The main checkout stays on `main` and only ever fast-forwards.

### Branch names

`<type>/<kebab-case-summary>`, for example `bugfix/race-condition-on-persist` or `techdebt/remove-hardcoded-values`.

| Type | Use for | Commit types inside it |
| :--- | :--- | :--- |
| `feat` | New capability | `feat` (plus `test`, `docs` for its own tests and docs) |
| `bugfix` | Defect fix in the normal queue | `fix` |
| `hotfix` | Urgent defect fix that jumps the queue | `fix` |
| `docs` | Documentation only | `docs` |
| `techdebt` | Refactors, tests, tooling and performance work with no behaviour change | `refactor`, `test`, `perf`, `build`, `ci`, `chore` |

### Worktree location

Worktrees live beside the repo, and the path mirrors the branch name:

```text
../fial.worktrees/<type>/<kebab-case-summary>
```

### Steps

1. **Refresh.** `git fetch origin`. Done when `origin/main` matches GitHub.
2. **Create.**
   ```bash
   git worktree add ../fial.worktrees/bugfix/race-condition-on-persist \
     -b bugfix/race-condition-on-persist origin/main
   ```
   Done when `git worktree list` shows the new path on the new branch. Do every later step from inside that path.
3. **Change and verify.** Done when all three are green:
   ```bash
   python3 -m unittest discover -s tests
   ruff check fial tests
   ruff format --check fial tests
   ```
4. **Commit.** Stage files by path, keeping only the files that belong to this branch's change, and write a [Conventional Commit](#conventional-commits).
5. **Publish.** `git push -u origin <branch>`, then `gh pr create`. The PR title is a Conventional Commit header, and the body closes its issue with `Fixes #N`. Done when the PR link exists.
6. **Clean up after merge**, from the main checkout:
   ```bash
   git worktree remove ../fial.worktrees/<type>/<summary>
   git branch -d <type>/<summary>
   git worktree prune
   git pull --ff-only
   ```
   Done when `git worktree list` no longer shows the path and `main` contains the merge commit.

### Shared state between worktrees

- `fiald` defaults to `~/.fial/fial.sock`, which every worktree shares. Give each worktree's daemon its own socket: `python3 -m fial daemon --listen unix:///tmp/fial-<summary>.sock`, with `FIAL_HOST` set to the same URI.
- `uv tool install --editable .` points the `fial` and `fiald` on `PATH` at one checkout. Inside a worktree, run `python3 -m fial` so you exercise that worktree's code.

## Conventional Commits

```text
<type>(<scope>)<!>: <imperative summary, lower case, no full stop>

<body: why the change was needed and what it changes>

Fixes #N
```

- **Scope** names the module touched: `memory`, `local`, `nfs`, `smb`, `s3`, `gcs`, `server`, `client`, `cli`, `protocol`, `skill`, `scripts`. Leave it out when the change spans many modules.
- **Breaking changes** get `!` after the scope and a `BREAKING CHANGE: <what callers must do>` footer.
- **Footers** link issues: `Fixes #N` for the issue the change closes, `Refs #N` for related ones.

Example: `fix(local): keep metadata paths apart from user paths`

## Conventional Comments

Every comment on an issue or PR, including review comments, follows [Conventional Comments](https://conventionalcomments.org):

```text
<label> [(decorations)]: <subject>

[discussion: reasoning, evidence, a suggested patch]
```

- **Labels**: `praise`, `nitpick`, `suggestion`, `issue`, `todo`, `question`, `thought`, `chore`, `note`.
- **Decorations**: `(blocking)`, `(non-blocking)`, `(if-minor)`.

Examples:

```text
issue (blocking): concurrent writes can lose updates in MemoryProvider.write
suggestion (non-blocking): use os.replace for the metadata file as well
note: fixed in #16, closing
```

## Fial Context

This repo dogfoods Fial: agents working on it keep their notes in a Fial VFS. The section below is also the reference example of what the `fial` skill's guided setup writes into a project's instruction file.

- **Namespace:** `fial:///fial/`. Start with `fial read fial:///fial/index.md`.
- **Daemon:** each developer runs their own `fiald`, reached through `$FIAL_HOST` (default `unix://~/.fial/fial.sock`). If `fial ping` fails, run `/fial` to set it up. Where your VFS is stored is your own daemon's business and never belongs in this file.
- **Legend:** read `fial:///LEGEND.md` before creating new paths so bucket names stay consistent.
- **When to read:** at session start (`index.md`); `decisions/` before changing scope or architecture; `features/<issue>-*` when resuming work on an issue.
- **When to write:** scope and architecture decisions to `decisions/` as ADRs; plans for an issue to `features/<issue>-<summary>.md`; build, test, and tooling gotchas to `repos/`; end-of-session handoffs to `scratch/`.
- **Boundary:** the VFS holds a developer's private working notes. Anything other contributors need goes in GitHub issues, PRs, or this repo.
