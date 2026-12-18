# Runbook: building the harness in Orca

Every step says exactly what to type (**Terminal** = your Mac terminal or an Orca terminal tab, in the repo root) or where to click (**Orca**). Where `docs/workflow.html` differs, this file wins.

Roles (from M1a, ADR 0030): a **coordinator** (Claude Code) starts a **worker** (Claude Code in poteto mode) per unblocked ticket, sends difficult tickets to an **arena** (Claude Opus and GPT-6.2-Sol build, Gemini 4 Neon judges) and merges code PRs when every check is green · **Claude Code** in the main workspace grills with you and writes the spec PR and tickets · **Codex** writes each milestone's acceptance tests (T0) · **you** merge every spec PR. `AGENTS.md` has the full table.

`scripts/prompt.sh` prints any prompt from `docs/prompts/` with its placeholders filled in; `| pbcopy` puts it on your clipboard to paste.

---

## Part A · One-time setup

A6–A9 also set up Pi and OpenCode, which M0 used. From M1a only the Claude and Codex rows matter.

**A1. Replace the CODEOWNERS placeholder**
Terminal:
```bash
sed -i '' 's/@OWNER/@mlu-ai/' .github/CODEOWNERS
git commit -am "Set code owner" && git push
```

**A2. Check Doppler is linked** (you've run `doppler setup` already)
Terminal:
```bash
doppler configure        # expect: project incubator, config dev
```

**A3. Add the repo to Orca** (skip if it's already in the sidebar)
Terminal: `orca repo add --path "$PWD" --json`
Orca: sidebar → **Add Repo** → choose the repo folder.

**A4. Make sure `orca.yaml` runs, not a GUI script**
Orca: menu **Orca → Settings** (Cmd-, has no default binding) → **Projects** → `agent-harness` → setup script. It should show the `orca.yaml` script; if it holds a different GUI script, clear it.

**A5. Test worktree setup once**
Terminal:
```bash
orca worktree create --name setup-check --setup run --json
```
Orca: click **setup-check** in the sidebar → **Cmd-T** (new terminal tab), then in that tab:
```bash
doppler configure        # expect incubator / dev
ls .venv                 # expect a folder listing
```
If either fails: run `uv sync && doppler setup` there and tell Claude what you saw. Then delete the **setup-check** worktree (right-click it in the sidebar).

**A6. Default agent and review shortcut**
Orca: **Orca → Settings** → **Agents** → default agent: **Pi**. (Default = the agent Orca starts when you don't pick one; planning and reviews pick **Claude** explicitly.)
Orca: **Orca → Settings** → **Shortcuts** → search "Send Review Notes to Agent" → **+** → press **Cmd-Shift-Enter**.

**A7. Install Pocock's skills for every agent**
Orca: main worktree → **Cmd-T** → in the agent picker choose **Claude**. In Claude Code:
```
/plugin
```
→ find **mattpocock-skills** (`mattpocock-skills@claude-plugins-official`) → install.
Terminal (for Pi and Codex; global, so every worktree sees them):
```bash
npx skills@latest add mattpocock/skills -g -a pi -a codex
```
OpenCode reads the shared copy in `~/.agents/skills`, so it needs no separate install. Cursor and Hermes have no role here.

**A8. Pi's agent name** is `pi` (confirmed in Orca → Settings → Agents).

**A9. Set each agent's model**
Orca: **Orca → Settings** → **Agents** → click **⌄** on a row → edit its command:
- Pi: already set in Orca: `pi --model openai-codex/gpt-6-luna --thinking medium --models openai-codex/gpt-6-luna,openai-codex/gpt-6.1-sol`
- Claude: `claude --dangerously-skip-permissions --model opus`, then set effort to high in Claude Code.
- Codex: at the start of the T0 session, `/model` → `gpt-6.1-sol`, reasoning medium.
- OpenCode: set inside OpenCode (Orca uses OpenCode's own settings). Run `opencode` → `/connect` → **OpenCode Go** (sign in via **OpenCode Console**) → `/models` → DeepSeek V4 Pro (OpenCode Go), variant high. Then **Agents → Refresh**.

Note: Orca's Permissions setting is **Full access**, so every agent runs commands without asking. Keep one agent per worktree and watch what's running.

**A10. Stick to one Orca version**
Update Orca only between milestones; it ships almost daily.

---

## Part B · Start a milestone (repeat for M0, M1a, M1b, M2, M3)

**B1. Open Claude Code in the main worktree**
Orca: sidebar → the **main** worktree of agent-harness → **Cmd-T** → agent picker → **Claude** (Pi is the default, so pick Claude on purpose).

**B2. First milestone only: set up the skills**
In Claude Code, paste:
```
/setup-matt-pocock-skills  Put its block in AGENTS.md, not CLAUDE.md (CLAUDE.md only imports AGENTS.md; Pi and Codex read AGENTS.md). Keep every existing rule in AGENTS.md.
```
Review the change, then Terminal: `git commit -am "Pocock skills setup" && git push`

**B3. Grill the spec**
Terminal: `scripts/prompt.sh milestone-start 1 M=M0 | pbcopy` → paste into Claude Code.
Answer its questions one at a time (each comes with a suggested answer). It ends with the public interfaces fixed.

**B4. Review and merge the spec PR**
The grilling ends with one spec PR (ADR 0028): `prd.md`, `docs/test-plan.md`, ADRs and glossary terms (`docs/glossary/`), with a plain-English line per decision on top. Read it, add notes in Orca's diff view if needed, then Terminal: `gh pr merge <pr-number> --squash --delete-branch`. Spec PRs are never auto-merged.

**B5. Create the tickets**
Terminal: `scripts/prompt.sh milestone-start 2 M=M0 | pbcopy` → paste into Claude Code.

**B6. Check the tickets**
Terminal:
```bash
gh issue list --label M0 --limit 100
```
Check: every M0 spec ID from `prd.md` section 9 is in a ticket; every M0 test ID from `docs/test-plan.md` is owned by exactly one ticket; T0 blocks all the others. Fix with Claude Code if not. Note the T0 issue number.

---

## Part C · T0: acceptance tests by Codex

**C1. Start Codex on the T0 issue** (replace `3` with the T0 issue number)
Terminal:
```bash
orca worktree create --name issue-3-t0 --agent codex --setup run \
  --prompt "$(scripts/prompt.sh t0-codex n=3 M=M0)" --json
```
In Codex: `/model` → `gpt-6.1-sol`, medium, before pasting.

**C2. Review the T0 pull request**
Orca: click **issue-3-t0** → open its PR/diff view. Check that every test fails for the right reason (a stub raising `NotImplementedError`, not an import error), and that CI is green with the tests reported as expected failures.
Notes for Codex: select lines in the diff → add a note → press your **Send Review Notes to Agent** shortcut.

**C3. Merge**
Terminal: `gh pr merge <pr-number> --squash --delete-branch`

---

## Part D · Each ticket: the coordinator runs it (from M1a)

**D0. Turn on orchestration** (once)
Orca: **Orca → Settings** → **Experimental** → turn on **Orchestration**. Check with Terminal: `orca status --json`.

**D1. Start the coordinator**
Orca: main workspace → **Cmd-T** → **Claude**. Terminal: `scripts/prompt.sh coordinator M=M1a | pbcopy` → paste.

**D2. What it does for each ticket**
1. It starts a worker as soon as every GitHub issue blocking the ticket is closed, several in parallel.
2. It reserves an ADR number for the worker at dispatch. A worker whose number is taken at rebase takes the next free one.
3. The worker is Claude Code in poteto mode, in its own Orca workspace `issue-<n>-<slug>`. It writes the failing test first, then the code, runs `just check`, `just verify` and `just formal`, and opens a PR that names the agent.
4. A difficult ticket goes to an arena: Claude Opus (Agent tool) and GPT-6.2-Sol (`codex -m gpt-6.2-sol`) each build it, and Gemini 4 Neon (XHigh) judges through `agy` (skill `arena-gemini-judge`). The winner's branch becomes the PR.
5. When every required check is green, it merges the code PR and deletes the workspace. The third-party "Graphify Formal Verification" check never blocks (ADR 0031).
6. Each open edge in a new ADR becomes a GitHub issue.

**D3. What you do**
Answer its decision gates (questions the spec doesn't settle). Merge spec PRs yourself. Never run `orca orchestration reset` while it's running.

---

## Part E · End of a milestone

**E1.** Orca: main workspace → Claude Code → `/retro`, then `/improve-codebase-architecture`. Both go in `docs/retro/<milestone>.md` (ADR 0029). M0's is in progress: `docs/retro/m0.md`.
**E2.** Agreed spec changes go in a spec PR (B4); decisions become ADRs in `docs/adr/`.
**E3.** Check the milestone's "Done when" in `prd.md` section 9. Then Part B for the next milestone.

---

## When something goes wrong

| Problem | Do |
|---|---|
| A new worktree has no `.venv` or Doppler link | In it: `uv sync && doppler setup`; check `orca.yaml` is committed and A4 shows the `orca.yaml` script |
| Orca commands in a prompt don't exist | Orca renamed them; run `orca skills get orchestration --full` for this version's names |
| A crash-suite test fails | Claude Code in that worktree: `/diagnosing-bugs`; never weaken the test |
| An agent changed a protected test without your approval on the ticket, or the spec outside a spec PR | Don't merge; CODEOWNERS should already require your review |
| A question the spec doesn't answer | Stop the ticket; decide, edit the spec (B4), then continue |
