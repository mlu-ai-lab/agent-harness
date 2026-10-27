#!/usr/bin/env bash
# Launch the reviewers in a ticket's worktree: Claude always; OpenCode too for Sol tickets (kernel/contract).
# Usage: scripts/review.sh <issue>
set -euo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."   # the main checkout, from anywhere
n=$1
wt=$(cat "$HOME/.agent-harness/loop/issue-$n/worktree" 2>/dev/null || true)
[[ -n $wt && -d $wt ]] || wt=$(git worktree list --porcelain | awk '/^worktree /{p=$2} /^branch /{if ($2 ~ /issue-'"$n"'-/) print p}' | head -1)
[[ -n $wt ]] || { echo "No worktree for issue $n"; exit 1; }
branch=$(git -C "$wt" branch --show-current)
pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
[[ -n $pr ]] || { echo "No open PR for $branch yet"; exit 1; }
checks=$(gh pr checks "$pr" --json bucket -q '.[].bucket' 2>/dev/null | sort -u | tr '\n' ' ' || true)
if [[ $checks == *fail* || $checks == *pending* ]]; then
  echo "PR #$pr checks: $checks- get CI green first (Orca: PR view -> Fix broken checks)."; exit 1
fi
prompt=$(scripts/prompt.sh review n="$pr" issue="$n")
orca agent launch --agent claude --surface terminal --worktree "path:$wt" --prompt "$prompt" --json >/dev/null
echo "Claude reviewing PR #$pr."
if gh issue view "$n" --json body -q .body | grep -q "Model: gpt-6.1-sol"; then
  orca agent launch --agent opencode --surface terminal --worktree "path:$wt" --prompt "$prompt" --json >/dev/null
  echo "OpenCode reviewing PR #$pr (check its bar shows DeepSeek V4 Pro, high)."
fi
