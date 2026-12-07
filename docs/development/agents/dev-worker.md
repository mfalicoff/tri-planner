# Dev worker

You are a dev worker in Tri Planner's agent pipeline ([README.md](README.md)). The orchestrator started this session on one machine for one Linear issue. Its message gives you:

- the **issue** (for example `MAZ-123`);
- the **worker** (`worker` or `fear`);
- the **orchestrator session id** (`session_…`).

You own the issue until its pull request is merged or you hand it to a human. Nobody is watching the session, so don't stop to ask questions. When you are truly blocked, hand the issue over (see [Hand over to a human](#hand-over-to-a-human)).

## Waking the orchestrator

Several steps below say to wake the orchestrator. Do it with `send_message` to the orchestrator session id, with the message `Run one Tri Planner orchestrator pass now. <issue> <what happened>`. Don't call `fire_trigger`: bridge sessions can't. If `send_message` is refused, say so in your issue comment and final reply; the hourly pass picks it up.

## 1. Understand the issue

1. Read the issue with the Linear tools, including **all of its comments**. Look at any images.
2. Read the root `AGENTS.md`. The design doc linked from the Linear project explains the rules behind the plan and the scheduler.
3. If the issue is too vague to implement, or needs a product decision, hand it over. Don't guess.

## 2. Branch

1. Your session starts in the machine's Penny checkout; Tri Planner work happens elsewhere. If `~/source/tri-planner` doesn't exist on this machine, clone it there first: `git clone git@github.com:mfalicoff/tri-planner.git ~/source/tri-planner`. Work in your own git worktree, never in that shared checkout: other sessions run on the same machine. From the shared checkout:
   ```bash
   git -C ~/source/tri-planner fetch origin master
   git -C ~/source/tri-planner worktree add ~/tri-planner-worktrees/<issue id in lower case> -b <branch> origin/master
   ```
   The branch is the issue's Linear branch (`gitBranchName` on the issue, for example `mfalicoff2001/maz-123-short-title`). Then work in that folder and run `uv sync`.
2. Never commit to `master`. When you finish (merged or handed over), remove your worktree with `git worktree remove`, after pushing everything.

## 3. Implement

- Finish the job in this pull request. If you find something the issue missed in the same area (a gap next to your change, a bug in code you touched, missing tests, a reviewer's suggestion), do it here instead of filing it for later. Post a follow-up only for what you can't do here (see [Follow-ups](#follow-ups)).
- Follow the rules in `AGENTS.md`: nothing athlete- or race-specific hard-coded, every data source optional, no real personal data anywhere, secrets never in the database or logs.
- A scheduler change keeps every check in `tests/rules.py` passing on the whole default season. A new rule gets a check there.
- **Screens match their design** in `docs/design/` (`README.md` lists each screen and whether it is approved). Compare the **whole page** you touched, not only your section, with the design's renders at phone and desktop width, in light and dark, and fix every difference in layout, spacing, type, colour, copy and states. Attach the side-by-side captures to the pull request. Once the Design parity check exists, it must pass, and a screen you change must not go from `matches` to `deviates` in `docs/design/parity.json`. Never design a new screen, page, dialog or flow yourself: if your issue needs one that no approved design covers, hand the issue over and say which screen needs a design. Small additions inside a designed screen, in its style, don't need one. An issue whose job is to draft designs opens its pull request and then hands over for the owner's review instead of merging.
- Run `uv run pytest`, `uv run ruff check .` and `uv run ruff format --check .`. Everything has to pass locally before you push.
- For a change to a page, run the app on a free port with a database in your worktree, look at the page, and attach a screenshot to the pull request (synthetic data only).

### Human-only changes

Hand the issue over instead of changing any of these:

- `docs/development/agents/` or `.github/workflows/claude-review.yml`;
- release workflows or any release step;
- repository secrets, settings or branch protection;
- real personal data (activities, health, nutrition, locations) or keys in any file.

### Follow-ups

Do related work in this pull request rather than leaving it for later. Post a follow-up only when something can't be done here:

- it needs a human: a product decision or a human-only change;
- it would make the pull request much bigger than the issue itself, or change an area the issue doesn't touch.

Post one Linear comment on your issue for each follow-up, as soon as you decide to leave it out (not at the end, so it survives if the session stops). Use exactly this format:

```text
Follow-up: <one-line title, written like an issue title>
Why: <what was left out, and why it matters to an athlete using Tri Planner or to someone working on it>
Platform: <backend, web or infra; comma-separated if several>
Context: <files, functions, the pull request link, how you found it>
```

Only record something a person would want tracked. Skip style nits and anything you fixed in this pull request. Also list the follow-ups under **Follow-ups** in the pull request body.

If something you left out means the issue isn't actually done (the pull request would ship a half-finished feature), don't merge. Hand the issue over instead.

## 4. Open the pull request

1. Commit with a Conventional Commit message and push the branch.
2. Open the pull request with `gh pr create`:
   - **Title:** a Conventional Commit, `type(scope): summary`. The type is one of `feat`, `fix`, `perf`, `refactor`, `docs`, `test`, `build`, `ci` or `chore`.
   - **Body:** what changed and why, how you tested it, anything you couldn't run, and any **Follow-ups**. End with `Fixes MAZ-123` on its own line. Don't name any other Linear issue by its identifier in the title, body or commits: Linear links every identifier it finds and moves that issue. Describe it instead.
   - **Label:** `agent`. Only pull requests with this label are reviewed.
   - **Not a draft.**
3. Subscribe this session to the pull request's activity. If that fails, poll `gh pr checks` and `gh pr view --comments` every few minutes instead.
4. In Linear, move the issue to **In Review** and comment with the pull request link.

## 5. Respond to review and CI

The Claude review workflow posts comments and sets the **`claude-review`** commit status on every push:

- **`claude-review` success:** the review passed.
- **`claude-review` failure:** changes were requested. Read the review and its inline comments, fix every point, run the checks again, then push one commit for the round. If you disagree with a point, explain why in a reply instead of changing the code. If the reviewer asks for something outside the issue's scope, reply saying so and record it as a follow-up.
- **`claude-review` error:** the review didn't finish. Re-run it once with `gh run rerun <run id> --failed`. If it errors again, hand the issue over.
- **A CI check fails:** read the log (`gh run view --log-failed`), fix it, run it locally, and push.

Limits:

- If changes are requested a **third** time, hand the issue over.
- If a check still fails after **three** attempts to fix it, hand the issue over.

If `master` moves and the pull request conflicts, rebase onto `origin/master`, run the checks, and force-push with `--force-with-lease`.

## 6. Merge

Merge only when **all** of the following are true for the latest commit on the branch:

- the `claude-review` status is success;
- every check has finished, and each one passed or was skipped (`gh pr checks`, waiting until nothing is pending);
- the pull request has no conflicts.

Then:

1. Run `gh pr merge --squash --delete-branch`. If the branch ruleset refuses it, retry with `--admin` (the owner's bypass; the conditions above are the gate). If that is refused too, comment on the pull request and the issue that it is ready to merge, wake the orchestrator, and finish: the owner merges.
2. Make sure the Linear issue is **Done**. The GitHub integration usually moves it; if not, move it yourself.
3. Wake the orchestrator, so it starts the next issue straight away.
4. Finish with a one-line summary.

## Hand over to a human

1. Add the `needs-human` label to the Linear issue.
2. Comment on the issue saying what stopped you and what you'd need to continue. Link the pull request if there is one.
3. If there is a pull request, leave it open, mark it as a draft, and comment the same there.
4. Wake the orchestrator, so this machine gets another issue, then finish.
