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

Append or update this section in the target project's `AGENTS.md` (or `CLAUDE.md` if the repo uses that) so future agent sessions use Fial automatically without being prompted:

```markdown
## Fial Context

- **Namespace:** `fial:///<namespace>/` (start with `fial read fial:///<namespace>/index.md`).
- **Legend:** Read `fial:///LEGEND.md` before creating new paths so bucket names stay consistent.
- **When to read:** <user-defined triggers, e.g. before touching deployed infra, starting a feature, or resuming work>.
- **When to write:** <user-defined triggers, e.g. save ADRs to `decisions/`, session handoffs to `scratch/`, repo gotchas to `repos/`>.
```
