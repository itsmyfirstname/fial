# Fial VFS Layout Options & Project Wiring Templates

Present these options concisely during the setup interview so the user can pick a starting point (or customize one) before writing `fial:///LEGEND.md`.

## Layout Options

### 1. Hybrid: Flat Roots + Composable Buckets (Recommended)
Flat top-level namespaces with composable sub-buckets only where needed, plus hybrid scratch space (`<namespace>/scratch/` for project WIP, `/scratch/` for cross-project dumps):

```text
/
├── LEGEND.md
├── scratch/                  # global disposable space
├── <project-a>/
│   ├── index.md              # entry point / map of buckets
│   ├── infra/                # IaC, deployed resources, endpoints, CLI auth
│   ├── repos/                # per-repo memories, architecture, gotchas
│   ├── lib/                  # reusable code snippets, scripts, templates
│   ├── features/             # active specs, tickets, WIP plans
│   ├── meetings/             # dated notes (YYYY-MM-DD-topic.md)
│   ├── decisions/            # ADRs & trade-offs
│   └── scratch/              # project-scoped disposable WIP & handoffs
├── <project-b>/
│   └── index.md
└── shared/
    └── preferences.md
```

### 2. Scope-First (`work/` vs `personal/` + `shared/`)
Hard top-level boundary between client/work data and personal projects—easy to archive, isolate, or sync to separate backends/prefixes:

```text
/
├── LEGEND.md
├── work/<client>/
├── personal/<project>/
└── shared/
```

### 3. Repo-Mirrored (`projects/<repo>/` + `global/`)
Mirrors `~/projects/` 1:1 so agents automatically resolve the current repo name to `fial:///projects/<repo>/`:

```text
/
├── LEGEND.md
├── projects/<repo-name>/
└── global/
```

### 4. Flat Knowledge-Type (`context/`, `playbooks/`, `decisions/`, `scratch/`)
Shallow 1–2 level layout organized by kind of knowledge rather than project:

```text
/
├── LEGEND.md
├── context/<project>.md
├── playbooks/
├── decisions/
└── scratch/
```

## Starter Bucket Vocabulary

| Bucket | What goes here |
| :--- | :--- |
| `index.md` | Short map / entry point for a top-level namespace |
| `infra/` | IaC, deployed resources, endpoints, auth/CLI how-tos |
| `repos/` | Per-repo memories, architecture notes, gotchas, build/test commands |
| `lib/` | Reusable code snippets, helper scripts, templates |
| `features/` | Active feature specs, tickets, WIP implementation plans |
| `meetings/` | Dated meeting notes & action items (`YYYY-MM-DD-topic.md`) |
| `decisions/` | ADRs and trade-offs (*why* a choice was made) |
| `scratch/` | Disposable WIP, logs, and agent handoffs |

## Project `AGENTS.md` / `CLAUDE.md` Section Template

Append or update this section in the target project's `AGENTS.md` (or `CLAUDE.md` if the repo uses that) so future agent sessions use Fial automatically without being prompted.

The section is usually committed, so it carries only what every developer shares: the **namespace**. Each developer runs their own `fiald` (per-user socket, their own backend and credentials), so the section points at `$FIAL_HOST` and never at `~/.fial/`, a bucket, or a prefix.

```markdown
## Fial Context

- **Namespace:** `fial:///<namespace>/`. Start with `fial read fial:///<namespace>/index.md`.
- **Daemon:** each developer runs their own `fiald`, reached through `$FIAL_HOST` (default `unix://~/.fial/fial.sock`). If `fial ping` fails, run `/fial` to set it up.
- **Legend:** read `fial:///LEGEND.md` before creating new paths so bucket names stay consistent.
- **When to read:** <triggers, e.g. at session start, before touching deployed infra, before an architecture change>.
- **When to write:** <triggers, e.g. ADRs to `decisions/`, session handoffs to `scratch/`, repo gotchas to `repos/`>.
```

**Optional, governed teams only:** when the whole team shares one backend and the user confirms its location may live in the repo (for example an internal repo with access governance), add:

```markdown
- **Backend:** `gcs`, bucket `<bucket>`, prefix `<prefix>`. Access is granted through IAM; ask <owner> for a scoped role.
```

For a real example, see the [Fial Context section in the Fial repo's own `AGENTS.md`](https://github.com/itsmyfirstname/fial/blob/main/AGENTS.md#fial-context).
