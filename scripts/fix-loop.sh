#!/usr/bin/env bash
# Review → fix loop for one ticket. You only step in when it notifies you.
#   1. waits for CI; 2. launches the reviewers (Claude; plus OpenCode on Sol tickets) and waits for them;
#   3. all approve → notifies "ready for your review"; 4. blockers → sends them to the implementer,
#   waits for its push and CI, and reviews again. After <rounds> fix rounds (default 2) → notifies "needs you".
# Usage: scripts/fix-loop.sh <issue> [rounds]      (REVIEWERS="opencode" to override the reviewers)
set -euo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."
n=$1; rounds=${2:-2}
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)
state="$HOME/.agent-harness/loop/issue-$n"
impl=$(cat "$state/implementer" 2>/dev/null || true)
wt=$(cat "$HOME/.agent-harness/loop/issue-$n/worktree" 2>/dev/null || true)
[[ -n $wt && -d $wt ]] || wt=$(git worktree list --porcelain | awk '/^worktree /{p=$2} /^branch /{if ($2 ~ /issue-'"$n"'-/) print p}' | head -1)
[[ -n $wt ]] || { echo "No worktree for issue $n"; exit 1; }
branch=$(git -C "$wt" branch --show-current)
pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
[[ -n $pr ]] || { echo "No open PR for $branch yet"; exit 1; }

notify() {
  echo ">> $1"
  osascript -e "display notification \"$1\" with title \"agent-harness #$n\"" >/dev/null 2>&1 || true
  orca worktree set --worktree "path:$wt" --unread --json >/dev/null 2>&1 || true
}
handle_of() { python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["outcome"].get("handle",""))'; }
wait_idle() {   # $1 handle, $2 minutes, $3 label. tui-idle also settles when the agent is BLOCKED on a prompt.
  sleep 20      # let the prompt start before checking for idle
  local out
  out=$(orca terminal wait --terminal "$1" --for tui-idle --timeout-ms $(( $2 * 60000 )) --json 2>&1 || true)
  if grep -q '"timedOut": *true' <<<"$out"; then notify "PR #$pr: $3 still busy after $2 min — check its tab"; exit 1; fi
  if grep -qi 'blocked' <<<"$out"; then notify "PR #$pr: $3 is waiting for your input — answer it, then rerun fix-loop.sh $n"; exit 1; fi
}
commit_push() {   # the harness owns git: Pi works in a sandbox without git access
  if [[ -n $(git -C "$wt" status --porcelain) ]]; then
    git -C "$wt" add -A && git -C "$wt" commit -q -m "$1" && git -C "$wt" push -q || { notify "PR #$pr: commit/push failed"; exit 1; }
  fi
}
tell_impl() {
  [[ -n $impl ]] || { notify "PR #$pr: $1 — no implementer terminal recorded; handle it by hand"; exit 1; }
  orca terminal send --terminal "$impl" --text "$2" --enter --wait-submit 30 --json >/dev/null
  wait_idle "$impl" 90 implementer
  commit_push "Address review: $1 (round $((round+1)))"
}
ci_green() {
  gh pr checks "$pr" --watch >/dev/null 2>&1 || true
  ! gh pr checks "$pr" --json bucket -q '.[].bucket' 2>/dev/null | grep -qE 'fail|cancel'
}

# Reviewers: Claude, plus OpenCode on Sol tickets. Override, e.g. when Claude is out of quota:
#   REVIEWERS=opencode scripts/fix-loop.sh <issue>
if [[ -n ${REVIEWERS:-} ]]; then read -ra reviewers <<<"$REVIEWERS"
else
  reviewers=(claude)
  gh issue view "$n" --json body -q .body | grep -q "Model: gpt-6.1-sol" && reviewers+=(opencode)
fi

for (( round=0; round<=rounds; round++ )); do
  if ! ci_green; then
    (( round < rounds )) || { notify "PR #$pr: CI still red after $rounds fix rounds — needs you"; exit 1; }
    tell_impl "CI is red" "CI is failing on PR #$pr. The failing checks are visible with gh pr checks $pr. Fix the cause and run the tests locally. Then commit and push yourself (GIT_CONFIG_GLOBAL=/Users/milu/.config/git/agent.gitconfig prefix on every git command; git push origin HEAD, never -u). If git fails, leave the changes uncommitted; the harness commits them."
    continue
  fi
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  prompt=$(scripts/prompt.sh review n="$pr" issue="$n")
  handles=()
  for agent in "${reviewers[@]}"; do
    h=$(orca agent launch --agent "$agent" --surface terminal --worktree "path:$wt" --prompt "$prompt" --json | handle_of)
    [[ -n $h ]] || { notify "Could not launch $agent reviewer"; exit 1; }
    handles+=("$h"); echo "Round $round: $agent reviewing PR #$pr ($h)"
  done
  for h in "${handles[@]}"; do wait_idle "$h" 45 reviewer; done
  verdicts=$(gh api "repos/$repo/issues/$pr/comments" --paginate \
    --jq ".[] | select(.created_at >= \"$since\") | .body" | grep -oE 'VERDICT: (APPROVE|BLOCKERS)' || true)
  approves=$(grep -c APPROVE <<<"$verdicts" || true); blocks=$(grep -c BLOCKERS <<<"$verdicts" || true)
  if (( approves + blocks < ${#reviewers[@]} )); then
    notify "PR #$pr: a reviewer posted no VERDICT line — check the review tabs"; exit 1
  fi
  for h in "${handles[@]}"; do orca terminal close --terminal "$h" --json >/dev/null 2>&1 || true; done   # verdicts are on the PR
  if (( blocks == 0 )); then
    notify "PR #$pr approved by ${reviewers[*]} — ready for your review"; exit 0
  fi
  (( round < rounds )) || { notify "PR #$pr: still blocked after $rounds fix rounds — needs your decision"; exit 1; }
  tell_impl "blockers" "The reviewers found blockers on PR #$pr. Read the latest review comments (gh pr view $pr --comments) and fix every blocker. If a blocker needs a decision the spec doesn't settle, don't guess: say so in a PR comment and stop. Then commit and push yourself (GIT_CONFIG_GLOBAL=/Users/milu/.config/git/agent.gitconfig prefix on every git command; git push origin HEAD, never -u). If git fails, leave the changes uncommitted; the harness commits them."
done
