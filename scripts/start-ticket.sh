#!/usr/bin/env bash
# Start a ticket in its own Orca worktree with the right agent and prompt.
# Usage: scripts/start-ticket.sh <issue> <slug>          # Pi implements
#        scripts/start-ticket.sh <issue> t0 codex        # Codex writes T0
set -euo pipefail
cd "$(git rev-parse --path-format=absolute --git-common-dir)/.."   # the main checkout, from anywhere
n=$1; slug=$2; agent=${3:-pi}; M=${M:-M0}
name="issue-$n-$slug"
git fetch -q origin main
if [[ $agent == codex ]]; then
  prompt=$(scripts/prompt.sh t0-codex n="$n" M="$M")
else
  # Pi invokes skills as /skill:<name> (a bare /name is a prompt template in Pi).
  [[ $agent == pi ]] && cmd="/skill:implement" || cmd="/implement"
  prompt="$cmd #$n. Follow AGENTS.md. Test first; open a PR (with \"Closes #$n\") when CI is green; don't merge. If a test owned by another ticket starts passing, remove its strict-xfail marker and say so in the PR description."
fi
orca worktree create --name "$name" --agent "$agent" --setup run --prompt "$prompt" --json >/dev/null
echo "Started $name with $agent."
if gh issue view "$n" --json body -q .body | grep -q "Model: gpt-6.1-sol"; then
  echo ">> Ticket needs Sol: in Orca, open $name and press Ctrl+P in Pi once (gpt-6.1-sol)."
fi
