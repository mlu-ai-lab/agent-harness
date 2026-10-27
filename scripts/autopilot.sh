#!/usr/bin/env bash
# Overnight autopilot for M0: for each ticket in dependency order —
#   start Pi → wait for its PR → review/fix loop (OpenCode by default) → merge when approved and CI is green → next.
# Stops at the first ticket that needs a human, and leaves a notification and a log.
# Run:  caffeinate -dimsu scripts/autopilot.sh            (keeps the Mac awake; Orca must stay open)
# Log:  ~/.agent-harness/autopilot.log
set -uo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."
export REVIEWERS=${REVIEWERS:-opencode}
log="$HOME/.agent-harness/autopilot.log"; mkdir -p "$(dirname "$log")"
exec > >(tee -a "$log") 2>&1
say()  { echo "[$(date '+%H:%M')] $*"; }
stop() { say "STOP: $1"; osascript -e "display notification \"$1\" with title \"agent-harness autopilot\"" >/dev/null 2>&1 || true; exit 1; }

# Dependency order, one at a time (no pairs, so no rebases are needed overnight).
tickets=("2 kernel-loop" "3 pipeline" "4 ledger" "7 skills" "5 approvals" "6 subagents"
         "8 langgraph" "9 outbox" "10 observers" "11 toolloop" "12 crash-suite")

say "Autopilot start. Reviewers: $REVIEWERS"
for t in "${tickets[@]}"; do
  read -r n slug <<<"$t"
  [[ $(gh issue view "$n" --json state -q .state) == CLOSED ]] && { say "#$n already closed, skipping"; continue; }
  git checkout -q main && git pull -q
  state="$HOME/.agent-harness/loop/issue-$n"

  if [[ ! -f $state/implementer ]]; then
    say "#$n: starting Pi"
    scripts/start-ticket.sh "$n" "$slug" || stop "#$n: could not start Pi"
  else
    say "#$n: resuming (Pi already started)"
  fi
  impl=$(cat "$state/implementer"); wt=$(cat "$state/worktree")
  branch=$(git -C "$wt" branch --show-current)

  # Pi works without git; when it stops, the harness commits, pushes and opens the PR.
  pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
  if [[ -z $pr ]]; then
    sleep 20
    out=$(orca terminal wait --terminal "$impl" --for tui-idle --timeout-ms $((180*60000)) --json 2>&1 || true)
    grep -q '"timedOut": *true' <<<"$out" && stop "#$n: Pi still working after 3 h"
    grep -qi blocked <<<"$out" && stop "#$n: Pi is waiting for input (check its tab)"
    [[ -n $(git -C "$wt" status --porcelain) ]] || stop "#$n: Pi stopped without changing anything"
    title=$(gh issue view "$n" --json title -q .title)
    git -C "$wt" add -A && git -C "$wt" commit -q -m "$title (#$n)" && git -C "$wt" push -q -u origin HEAD \
      || stop "#$n: commit/push failed"
    gh pr create --head "$branch" --title "$title" \
      --body "Closes #$n. Written by Pi (implementer); committed and opened by the autopilot. See Pi's summary in its terminal for xfail markers removed." >/dev/null \
      || stop "#$n: could not open the PR"
  fi
  pr=""
  for attempt in 1 2 3; do
    pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
    [[ -n $pr ]] && break
    sleep 20
    out=$(orca terminal wait --terminal "$impl" --for tui-idle --timeout-ms $((180*60000)) --json 2>&1 || true)
    grep -q '"timedOut": *true' <<<"$out" && stop "#$n: Pi still working after 3 h"
    grep -qi blocked <<<"$out" && stop "#$n: Pi is waiting for input (check its tab)"
    pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
    [[ -n $pr ]] && break
    (( attempt < 3 )) || stop "#$n: Pi stopped without opening a PR"
    say "#$n: no PR yet, nudging Pi"
    orca terminal send --terminal "$impl" --enter --wait-submit 30 --json --text \
      "Continue ticket #$n until the issue's tests pass locally. Commit, push (git push origin HEAD, GIT_CONFIG_GLOBAL=/Users/milu/.config/git/agent.gitconfig prefix) and open the PR yourself; if git fails, leave changes uncommitted and the harness will. If something the spec doesn't settle blocks you, explain it in a comment on issue #$n and stop." >/dev/null
  done
  say "#$n: PR #$pr open, starting review loop"

  scripts/fix-loop.sh "$n" 2 || stop "#$n (PR #$pr): review loop needs you — see the PR comments"

  # fix-loop approved with CI green at review time; confirm CI once more, then merge.
  gh pr checks "$pr" --watch >/dev/null 2>&1 || true
  gh pr checks "$pr" --json bucket -q '.[].bucket' | grep -qE 'fail|cancel' && stop "#$n: CI turned red after approval"
  scripts/finish-ticket.sh "$n" || stop "#$n: merge failed"
  rm -rf "$state"
  say "#$n merged (PR #$pr)"
done
say "All M0 tickets merged."
osascript -e 'display notification "All M0 tickets merged" with title "agent-harness autopilot"' >/dev/null 2>&1 || true
