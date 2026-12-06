# Agent pipeline

Claude Code works through Linear issues on its own, one issue per pull request:

```
Linear Todo + agent-ready (project "Tri Planner")
  → Tri Planner orchestrator (a long-lived session on worker, woken hourly and after every merge)
  → one dev session per issue, on worker or fear
  → pull request
  → Claude review workflow (sets the claude-review status)
  → dev session fixes review comments and CI failures
  → dev session squash-merges once every check is green
  → Linear moves the issue to Done; the dev session wakes the orchestrator
```

It works like Penny's pipeline (mfalicoff/penny, `docs/development/agents/`), without bundles, iOS or design cards, and with its own orchestrator.

| Part | Where it lives |
| --- | --- |
| Orchestrator | A long-lived Claude Code session named "Tri Planner orchestrator" on worker, woken by a scheduled task bound to it. See [orchestrator.md](orchestrator.md). |
| Dev worker | A Claude Code session on worker or fear, following [dev-worker.md](dev-worker.md) |
| Reviewer | [`.github/workflows/claude-review.yml`](../../../.github/workflows/claude-review.yml), following [reviewer.md](reviewer.md) |

## Using it

1. Write the issue in the **MAZ** team, in the **Tri Planner** project.
2. Add the Platform labels it touches: `backend` (`src/tri_planner` Python: planner, solver, storage, integrations, jobs), `web` (pages, templates, styles), `infra` (CI, the container image, deployment, these docs).
3. Move it to **Todo** and add **`agent-ready`**.

The orchestrator only picks up Todo issues labelled `agent-ready`. It skips issues labelled `needs-human`, issues blocked by an issue that is still open, and everything in Backlog. It goes by priority, then by the oldest issue first.

## Machines, shared with Penny

| Worker | Machine | Notes |
| --- | --- | --- |
| `worker:worker` | worker, Linux | always on; also runs both orchestrators |
| `worker:fear` | fear, a larger Linux desktop | not always online; gets the heavier issue when both are free |

Both machines also run Penny's dev sessions, started by Penny's own orchestrator. Tri Planner runs at most **3 dev sessions at once** across both machines. Its sessions are light (Python, tests in seconds), so Penny's sessions don't count against that limit. When fear is online it gets Tri Planner work first, so worker keeps room for Penny.

Load is read from Linear: a Tri Planner issue in **In Progress** or **In Review** with a `worker:*` label and without `needs-human`.

Dev sessions start in the machine's existing Remote Control environment, the one that serves Penny (`<machine>:penny:<id>`), and work in their own worktree of `~/source/tri-planner`, cloning it there first if the machine doesn't have it.

Two issues that change the same area never run at once: the same page or template, the scheduler's rules (`scheduler.py`), the season plan (`plan.py`), the settings model (`settings.py`), or the database schema (`store.py`).

## Designs

Every screen is designed before it is built. The designs live in `docs/design/` (static HTML per screen, rendered at phone and desktop width in light and dark), and the owner approves them by merging their pull request. Dev workers build screens to match, and never invent a screen no design covers: they hand the issue over instead. Issues that add or change screens are blocked by the design issue until it merges.

## Follow-ups

A dev worker does related work in its own pull request instead of leaving it for later. It posts a `Follow-up:` comment on its issue ([format](dev-worker.md#follow-ups)) only for what it can't do there. On its next pass the orchestrator adds each follow-up to an open Tri Planner issue that covers the same area, or skips it with a reason. It never creates an issue on its own: when nothing fits, it replies that the follow-up needs the owner, who decides whether to file one. Either way it replies under the follow-up (`Orchestrator: …`), so each one is handled once.

## When it stops

The pipeline adds `needs-human`, comments on the issue and stops when:

- the reviewer requests changes three times;
- CI keeps failing after three attempts to fix it;
- the change needs a human-only path (see [dev-worker.md](dev-worker.md#human-only-changes));
- the dev session ends without a merged pull request.

To retry, fix whatever stopped it, remove `needs-human` and the `worker:*` label, and move the issue back to Todo.

## Setup it needs

- The `CLAUDE_CODE_OAUTH_TOKEN` repository secret for the review workflow (`claude setup-token`, then `gh secret set CLAUDE_CODE_OAUTH_TOKEN -R mfalicoff/tri-planner`).
- The GitHub `agent` label. Only pull requests with it are reviewed.
- Remote Control running on worker and fear, as it already does for Penny. The orchestrator itself runs on worker.
