#!/usr/bin/env bash
# Launch the reviewers in a ticket's worktree: Claude always; OpenCode too for Sol tickets (kernel/contract).
# Usage: scripts/review.sh <issue>
set -euo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."   # the main checkout, from anywhere
n=$1
wt=$(ls -d "$HOME/orca/workspaces/agent-harness/issue-$n-"* 2>/dev/null | head -1)
[[ -n $wt ]] || { echo "No worktree for issue $n"; exit 1; }
branch=$(git -C "$wt" branch --show-current)
pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
[[ -n $pr ]] || { echo "No open PR for $branch yet"; exit 1; }
checks=$(gh pr checks "$pr" --json bucket -q '.[].bucket' 2>/dev/null | sort -u | tr '\n' ' ' || true)
if [[ $checks == *fail* || $checks == *pending* ]]; then
  echo "PR #$pr checks: $checks- get CI green first (Orca: PR view -> Fix broken checks)."; exit 1
fi
prompt=$(scripts/prompt.sh review n="$pr" issue="$n")
orca agent launch --agent claude --worktree "path:$wt" --prompt "$prompt" --json >/dev/null
echo "Claude reviewing PR #$pr."
if gh issue view "$n" --json body -q .body | grep -q "Model: gpt-6.1-sol"; then
  orca agent launch --agent opencode --worktree "path:$wt" --prompt "$prompt" --json >/dev/null
  echo "OpenCode reviewing PR #$pr (check its bar shows DeepSeek V4 Pro, high)."
fi
