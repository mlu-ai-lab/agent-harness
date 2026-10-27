#!/usr/bin/env bash
# Merge a ticket's PR, remove its worktree, update main. Run only after your own review.
# Usage: scripts/finish-ticket.sh <issue>
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
n=$1
wt=$(ls -d "$HOME/orca/workspaces/agent-harness/issue-$n-"* 2>/dev/null | head -1)
[[ -n $wt ]] || { echo "No worktree for issue $n"; exit 1; }
branch=$(git -C "$wt" branch --show-current)
pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
gh pr merge "$pr" --squash --delete-branch
orca worktree rm --worktree "path:$wt" --force --json >/dev/null
git checkout -q main && git pull -q
echo "Merged PR #$pr, removed $(basename "$wt"). Ready tickets:"
gh issue list --label M0 --state open --json number,title -q '.[] | "  #\(.number) \(.title)"'
