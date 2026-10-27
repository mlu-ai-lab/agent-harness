#!/usr/bin/env bash
# Merge a ticket's PR, remove its worktree, update main. Run only after your own review.
# Usage: scripts/finish-ticket.sh <issue>
set -euo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."   # the main checkout, from anywhere
n=$1
wt=$(cat "$HOME/.agent-harness/loop/issue-$n/worktree" 2>/dev/null || true)
[[ -n $wt && -d $wt ]] || wt=$(git worktree list --porcelain | awk '/^worktree /{p=$2} /^branch /{if ($2 ~ /issue-'"$n"'-/) print p}' | head -1)
[[ -n $wt ]] || { echo "No worktree for issue $n"; exit 1; }
branch=$(git -C "$wt" branch --show-current)
pr=$(gh pr list --head "$branch" --json number -q '.[0].number')
gh pr merge "$pr" --squash --delete-branch
orca worktree rm --worktree "path:$wt" --force --json >/dev/null
git checkout -q main && git pull -q
echo "Merged PR #$pr, removed $(basename "$wt"). Ready tickets:"
gh issue list --label M0 --state open --json number,title -q '.[] | "  #\(.number) \(.title)"'
