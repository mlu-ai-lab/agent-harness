# Runbook: building the harness in Orca

Every step says exactly what to type (**Terminal** = your Mac terminal or an Orca terminal tab, in the repo root) or where to click (**Orca**). Where `docs/workflow.html` differs, this file wins.

Roles: **Pi** implements (Orca's default agent) · **Claude Code** grills, writes tickets, reviews, and (from M1) coordinates · **Codex** writes each milestone's acceptance tests (T0) · **OpenCode** gives kernel and contract PRs a second review on a third model family (OpenCode Go) · **you** own the spec and merge.

`scripts/prompt.sh` prints any prompt from `docs/prompts/` with its placeholders filled in; `| pbcopy` puts it on your clipboard to paste.

---

## Part A · One-time setup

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

## Part B · Start a milestone (repeat for M0, M1, M2, M3)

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

**B4. Apply spec changes yourself**
If the grilling lists spec changes: edit `prd.md` / `docs/test-plan.md` in your editor, then Terminal: `git commit -am "M0 spec updates" && git push`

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

## Part D · Each ticket (one at a time in M0)

**D1. Pick the next unblocked ticket**
Terminal: `gh issue list --label M0 --state open` → choose one whose blockers are all closed (`gh issue view <n>` shows them).

**Shortcut for all of Part D:** `scripts/start-ticket.sh <n> <slug>` (D2), `scripts/review.sh <n>` (D4 and D6), `scripts/finish-ticket.sh <n>` (D7).

**D2. Pi implements** (replace `12` and the slug). Pi invokes skills as `/skill:<name>`; a bare `/name` is a prompt template in Pi.
Terminal:
```bash
orca worktree create --name issue-12-batch-runner --agent pi --setup run \
  --prompt "/skill:implement #12. Follow AGENTS.md. Test first; open a PR when CI is green; don't merge." --json
```
If the ticket says **Model: gpt-6.1-sol** (kernel/contract tickets, or any ticket that failed review twice): once Pi starts, switch it to `gpt-6.1-sol` (Pi's `/model`, or check `pi --help`).

**D3. Wait for the PR**
Orca: the worktree shows Pi's progress and a CI chip once the PR is open. Terminal: `gh pr list` to get the PR number.

**D4. Claude Code reviews in the same worktree**
Orca: click **issue-12-batch-runner** → **Cmd-T** → agent picker → **Claude**.
Terminal: `scripts/prompt.sh review n=<pr-number> issue=12 | pbcopy` → paste into Claude Code. It posts one PR comment ending in "approve" or a list of blockers.

**D5. If there are blockers: send them to Pi**
Orca: in the worktree's diff view, add the blockers as notes on the lines → **Send Review Notes to Agent** → choose Pi's session. When Pi has pushed fixes, repeat D4.

**D6. Kernel or contract ticket: second review by OpenCode**
Orca: same worktree → **Cmd-T** → **OpenCode** → check `/models` shows DeepSeek V4 Pro, variant high (not GPT, not Claude) → paste the same review prompt.
If Pi is stuck on a ticket: same worktree → **Cmd-T** → **OpenCode** → `/models` → **GPT 6 Luna (OpenCode Go)**, variant medium → paste the `/implement` prompt from D2. Use Go, not ChatGPT: Pi and Codex share the ChatGPT limit. Before starting any ticket, glance at Orca's usage panel (Codex bar = Pi + Codex; Claude bar = reviews); Go usage is in the OpenCode Console.

**D7. Merge**
When the review approves and CI plus the crash suite are green:
Terminal: `gh pr merge <pr-number> --squash --delete-branch`
Then delete the worktree in Orca (right-click → delete). Back to D1.

---

## Part E · End of a milestone

**E1.** Orca: main worktree → Claude Code → `/retro`, then `/improve-codebase-architecture`.
**E2.** Apply agreed spec changes yourself (B4); record decisions as ADRs in `docs/adr/`.
**E3.** Check the milestone's "Done when" in `prd.md` section 9. Then Part B for the next milestone.

---

## Part F · From M1: a coordinator runs Part D for you

**F0.** Orca: **Orca → Settings** → **Experimental** → turn on **Orchestration**. Check with Terminal: `orca status --json`.
**F1.** Orca: main worktree → **Cmd-T** → **Claude**.
**F2.** Terminal: `scripts/prompt.sh coordinator M=M1 | pbcopy` → paste. It starts Pi workers for ready tickets, sends each PR to a Claude Code review, loops fixes up to twice, and opens decision gates for you.
**F3.** You still review and merge every PR (D7). Never run `orca orchestration reset` while it's running.

---

## When something goes wrong

| Problem | Do |
|---|---|
| A new worktree has no `.venv` or Doppler link | In it: `uv sync && doppler setup`; check `orca.yaml` is committed and A4 shows the `orca.yaml` script |
| Orca commands in a prompt don't exist | Orca renamed them; run `orca skills get orchestration --full` for this version's names |
| A crash-suite test fails | Claude Code in that worktree: `/diagnosing-bugs`; never weaken the test |
| An agent changed a protected test or the spec | Don't merge; CODEOWNERS should already require your review |
| A question the spec doesn't answer | Stop the ticket; decide, edit the spec (B4), then continue |
